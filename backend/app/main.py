import logging
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from authlib.integrations.base_client.errors import OAuthError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .analytics import detect_repeated_blockers, generate_client_summaries
from .database import Database
from .extraction import ExtractionService
from .auth import (
    DatabaseSessionMiddleware, SQLiteSessionStore, auth_mode, create_oidc_client,
    current_identity, production_configuration, require_authenticated, require_csrf,
)
from .schemas import (
    Batch, BatchClientSummaries, BatchInfo, BatchRepeatedBlockers,
    ManualCorrection, ManualCorrectionRequest, PasteRequest,
)

load_dotenv()
logger = logging.getLogger(__name__)


def split_updates(text: str, max_updates: int = 100) -> list[str]:
    separator = r"\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*"
    parts = [part for part in re.split(separator, text) if part.strip()]
    if not parts or len(parts) > max_updates or any(len(part.strip()) > 10_000 for part in parts):
        raise HTTPException(422, f"Provide 1-{max_updates} updates, each at most 10,000 characters.")
    return parts


def _production_allowed_hosts() -> list[str]:
    configured = os.getenv("EOD_ALLOWED_HOSTS", "").strip()
    if not configured:
        configured = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
    hosts = [host.strip().casefold().rstrip(".") for host in configured.split(",") if host.strip()]
    if not hosts:
        raise RuntimeError("Production requires EOD_ALLOWED_HOSTS or Render's RENDER_EXTERNAL_HOSTNAME.")
    if any(host == "*" or "/" in host or "://" in host or "@" in host for host in hosts):
        raise RuntimeError("Allowed hosts must be exact hostnames without schemes, paths, or wildcards.")
    return hosts


def _positive_limit(name: str, default: int, maximum: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer between 1 and {maximum}.") from exc
    if not 1 <= value <= maximum:
        raise RuntimeError(f"{name} must be an integer between 1 and {maximum}.")
    return value


class RequestBodyLimitMiddleware:
    """Bound request buffering, including requests without Content-Length."""

    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        content_length = headers.get(b"content-length")
        if content_length:
            try:
                declared_size = int(content_length)
            except ValueError:
                declared_size = 0
            if declared_size > self.max_bytes:
                await JSONResponse({"detail": "Request body is too large."}, status_code=413)(scope, receive, send)
                return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body.extend(message.get("body", b""))
            if len(body) > self.max_bytes:
                await JSONResponse({"detail": "Request body is too large."}, status_code=413)(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_body():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay_body, send)


def create_app(database: Database | None = None, extractor: ExtractionService | None = None, session_store=None):
    app_env = os.getenv("APP_ENV", "development").strip().lower()
    production = app_env == "production"
    hosted_markers = ("RENDER", "RAILWAY_ENVIRONMENT", "FLY_APP_NAME", "VERCEL", "K_SERVICE", "DYNO")
    if any(os.getenv(name) for name in hosted_markers) and not production:
        raise RuntimeError("Hosted deployments must set APP_ENV=production; refusing local authentication defaults.")

    mode = auth_mode()
    oidc_settings = production_configuration() if mode == "oidc" else None
    if production:
        if mode != "oidc":
            raise RuntimeError("Production requires EOD_AUTH_MODE=oidc; authentication cannot be disabled.")
        if os.getenv("EOD_EXTRACTION_MODE", "live").strip().lower() != "live":
            raise RuntimeError("Production requires EOD_EXTRACTION_MODE=live; mock extraction is test-only.")
        if os.getenv("EOD_LLM_PROVIDER", "").strip().lower() != "gemini":
            raise RuntimeError("Production requires EOD_LLM_PROVIDER=gemini; provider fallback is disabled.")
        if not os.getenv("GEMINI_API_KEY", "").strip():
            raise RuntimeError("Production requires the server-side GEMINI_API_KEY.")
        if not (os.getenv("EOD_LLM_MODEL", "").strip() or os.getenv("GEMINI_MODEL", "").strip()):
            raise RuntimeError("Production requires an explicit Gemini model in EOD_LLM_MODEL or GEMINI_MODEL.")
        if extractor is not None:
            raise RuntimeError("Production does not accept an injected extractor; mock providers are test-only.")
        if not os.getenv("EOD_DATABASE_URL", "").startswith(("postgres://", "postgresql://")):
            raise RuntimeError("Production requires EOD_DATABASE_URL to select persistent PostgreSQL.")
        allowed_hosts = _production_allowed_hosts()
        _, _, _, redirect_uri, _ = oidc_settings
        redirect = urlsplit(redirect_uri)
        if (redirect.scheme != "https" or redirect.hostname is None
                or redirect.hostname.casefold().rstrip(".") not in allowed_hosts
                or redirect.path != "/auth/callback" or redirect.username or redirect.password
                or redirect.query or redirect.fragment):
            raise RuntimeError("Production OIDC_REDIRECT_URI must be the exact HTTPS /auth/callback URL on an allowed host.")
        issuer = urlsplit(os.environ["OIDC_ISSUER"].strip())
        if issuer.scheme != "https" or not issuer.hostname:
            raise RuntimeError("Production OIDC_ISSUER must use HTTPS.")
    else:
        allowed_hosts = []

    max_updates = _positive_limit(
        "EOD_MAX_BATCH_UPDATES", 6 if production else 100, 6 if production else 100,
    )
    ingestion_concurrency = _positive_limit("EOD_INGESTION_CONCURRENCY", 1 if production else 4,
                                            1 if production else 16)
    ingestion_slots = BoundedSemaphore(ingestion_concurrency)

    app = FastAPI(title="EOD Digest")
    default_origins = "" if production else "http://localhost:5173,http://127.0.0.1:5173"
    origins = [origin.strip() for origin in os.getenv("EOD_CORS_ORIGINS", default_origins).split(",") if origin.strip()]
    if production:
        for origin in origins:
            parsed_origin = urlsplit(origin)
            if (parsed_origin.scheme != "https" or not parsed_origin.hostname
                    or parsed_origin.hostname.casefold().rstrip(".") not in allowed_hosts
                    or parsed_origin.path or parsed_origin.query or parsed_origin.fragment):
                raise RuntimeError("Production CORS origins must be exact HTTPS origins on allowed hosts.")
    app.add_middleware(CORSMiddleware, allow_origins=origins,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type", "X-CSRF-Token"],
                       allow_credentials=True)
    app.add_middleware(RequestBodyLimitMiddleware, max_bytes=120_000)
    skip_db_init = os.getenv("EOD_SKIP_DB_INIT") == "1"
    if database is not None:
        db = database
    elif os.getenv("EOD_DATABASE_URL"):
        from .postgres_database import PostgresDatabase
        # PostgreSQL DDL is always applied by the explicit owner-credential
        # migration command. The runtime role never receives migration privileges.
        db = PostgresDatabase(
            os.environ["EOD_DATABASE_URL"],
            ca_file=os.getenv("EOD_DATABASE_CA_FILE"),
            initialize=False,
        )
    else:
        db = Database(initialize=not skip_db_init, read_only=skip_db_init)
    service = extractor or ExtractionService()
    app.state.database = db
    app.state.auth_mode = mode
    if mode == "oidc":
        app.state.oidc = create_oidc_client()
        _, _, _, redirect_uri, _ = oidc_settings
        if session_store is None:
            from .postgres_database import PostgresDatabase
            session_store = db if isinstance(db, PostgresDatabase) else SQLiteSessionStore(
                os.getenv("EOD_SESSION_DATABASE", "eod-sessions.sqlite3")
            )
        app.state.session_store = session_store
        app.add_middleware(DatabaseSessionMiddleware, database=session_store,
                           secure=production or redirect_uri.startswith("https://"),
                           secret=os.environ["EOD_SESSION_SECRET"])
    if production:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.get("/healthz")
    def healthz():
        try:
            db.health_check()
        except Exception as exc:
            logger.error("Readiness check failed: %s", type(exc).__name__)
            raise HTTPException(503, "Database unavailable.") from exc
        return {"status": "ok"}

    @app.get("/auth/session")
    def auth_session(request: Request):
        if mode == "disabled":
            return {"auth_enabled": False, "authenticated": True, "csrf_token": None}
        identity = current_identity(request)
        if identity is None:
            return {"auth_enabled": True, "authenticated": False, "csrf_token": None}
        session = request.scope["session"]
        token = session.setdefault("csrf_token", secrets.token_urlsafe(32))
        return {"auth_enabled": True, "authenticated": True, "email": identity["email"], "csrf_token": token}

    @app.get("/auth/login")
    async def auth_login(request: Request):
        if mode != "oidc":
            raise HTTPException(404, "OIDC authentication is not enabled.")
        _, _, _, redirect_uri, _ = production_configuration()
        return await app.state.oidc.authorize_redirect(request, redirect_uri)

    @app.get("/auth/callback")
    async def auth_callback(request: Request):
        if mode != "oidc":
            raise HTTPException(404, "OIDC authentication is not enabled.")
        try:
            token = await app.state.oidc.authorize_access_token(request)
            userinfo = token.get("userinfo")
            if userinfo is None:
                raise ValueError("OIDC provider did not return validated ID-token claims.")
            _, _, _, _, allowed_emails = production_configuration()
            email = str(userinfo.get("email", "")).casefold()
            subject = userinfo.get("sub")
            if not subject or userinfo.get("email_verified") is not True or email not in allowed_emails:
                raise ValueError("OIDC identity is not on the verified email allowlist.")
        except Exception as exc:
            request.scope["session"].clear()
            request.scope["session_id"] = None
            if isinstance(exc, OAuthError):
                logger.warning("OIDC callback rejected: %s", type(exc).__name__)
                raise HTTPException(401, "OIDC callback validation failed.") from exc
            logger.warning("OIDC callback rejected: %s", type(exc).__name__)
            raise HTTPException(401, "OIDC identity validation failed.") from exc
        request.scope["session"].clear()
        request.scope["session"].update({"user": {"sub": str(subject), "email": email}, "csrf_token": secrets.token_urlsafe(32)})
        request.scope["session_id"] = None
        return RedirectResponse("/", status_code=303)

    @app.post("/auth/logout", dependencies=[Depends(require_authenticated), Depends(require_csrf)])
    def auth_logout(request: Request):
        request.scope["session"].clear()
        request.scope["session_id"] = None
        return {"status": "signed_out"}

    def ensure_writable():
        if skip_db_init:
            raise HTTPException(503, "Ingestion is disabled in read-only smoke mode.")

    def ingest(text: str) -> Batch:
        results = []
        for original in split_updates(text, max_updates=max_updates):
            received_at = datetime.now(timezone.utc).isoformat()
            usage_attempts = []
            try:
                if isinstance(service, ExtractionService):
                    result, failure_details, usage_attempts = service.extract_with_usage_details(original.strip())
                else:
                    result = service.extract(original.strip())
                    failure_details = {"category": "extractor_returned_no_result"} if result is None else None
            except Exception as exc:
                logger.warning("Extraction failed with %s", type(exc).__name__)
                result = None
                failure_details = {"category": "unexpected_error", "error_type": type(exc).__name__}
            processed_at = datetime.now(timezone.utc).isoformat()
            results.append((original, result, received_at, processed_at, failure_details, usage_attempts))
        return db.save(results)

    def guarded_ingest(text: str) -> Batch:
        if not ingestion_slots.acquire(blocking=False):
            raise HTTPException(429, "Another batch is being processed. Please try again shortly.",
                                headers={"Retry-After": "5"})
        try:
            return ingest(text)
        finally:
            ingestion_slots.release()

    @app.post("/api/batches", response_model=Batch, status_code=201,
              dependencies=[Depends(require_authenticated), Depends(require_csrf)])
    def paste(request: PasteRequest):
        ensure_writable()
        return guarded_ingest(request.text)

    @app.post("/api/batches/upload", response_model=Batch, status_code=201,
              dependencies=[Depends(require_authenticated), Depends(require_csrf)])
    def upload(file: UploadFile = File(...)):
        ensure_writable()
        if not (file.filename or "").lower().endswith(".txt"):
            raise HTTPException(422, "Upload a .txt file.")
        data = file.file.read(100_001)
        if len(data) > 100_000:
            raise HTTPException(413, "File is too large.")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(422, "File must be UTF-8.")
        return guarded_ingest(text)

    @app.get("/api/batches", response_model=list[BatchInfo], dependencies=[Depends(require_authenticated)])
    def list_batches():
        return db.list_batches()

    @app.get("/api/batches/{batch_id}", response_model=Batch, dependencies=[Depends(require_authenticated)])
    def get_batch(batch_id: str):
        batch = db.get(batch_id)
        if batch is None:
            raise HTTPException(404, "Batch not found.")
        return batch

    @app.get("/api/batches/{batch_id}/summaries", response_model=BatchClientSummaries,
             dependencies=[Depends(require_authenticated)])
    def client_summaries(batch_id: str):
        batch = db.get(batch_id)
        if batch is None:
            raise HTTPException(404, "Batch not found.")
        return generate_client_summaries(batch)

    @app.get("/api/batches/{batch_id}/repeated-blockers", response_model=BatchRepeatedBlockers,
             dependencies=[Depends(require_authenticated)])
    def repeated_blockers(batch_id: str):
        batch = db.get(batch_id)
        if batch is None:
            raise HTTPException(404, "Batch not found.")
        persisted_batches = [db.get(item.id) for item in db.list_batches()]
        return detect_repeated_blockers(batch, [item for item in persisted_batches if item is not None])

    @app.post("/api/updates/{update_id}/corrections", response_model=ManualCorrection, status_code=201,
              dependencies=[Depends(require_authenticated), Depends(require_csrf)])
    def add_correction(update_id: int, request: ManualCorrectionRequest):
        ensure_writable()
        try:
            correction = db.add_manual_correction(update_id, request.extraction, request.reviewer)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if correction is None:
            raise HTTPException(404, "Update not found.")
        return correction

    static_dir = Path(os.getenv(
        "EOD_STATIC_DIR", str(Path(__file__).resolve().parents[2] / "frontend" / "dist")
    )).resolve()
    index_path = static_dir / "index.html"
    if static_dir.is_dir() and index_path.is_file():
        asset_dir = static_dir / "assets"
        if asset_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=asset_dir), name="frontend-assets")

        @app.get("/", include_in_schema=False)
        def frontend_root():
            return FileResponse(index_path)

        @app.get("/{frontend_path:path}", include_in_schema=False)
        def frontend_fallback(frontend_path: str):
            first_segment = frontend_path.split("/", 1)[0].casefold()
            if first_segment in {"api", "auth", "healthz", "docs", "redoc", "openapi.json"}:
                raise HTTPException(404, "Not found.")
            candidate = (static_dir / frontend_path).resolve()
            if candidate.is_relative_to(static_dir) and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index_path)

    return app


app = create_app()

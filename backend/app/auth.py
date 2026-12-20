"""Provider-independent OIDC and opaque, database-backed browser sessions."""

import os
import hashlib
import hmac
import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie

from authlib.integrations.starlette_client import OAuth
from fastapi import HTTPException, Request

SESSION_COOKIE = "eod_session"
SESSION_SECONDS = 8 * 60 * 60


def sign_session_id(session_id: str, secret: str) -> str:
    signature = hmac.new(secret.encode("utf-8"), session_id.encode("ascii"), hashlib.sha256).hexdigest()
    return session_id + "." + signature


def auth_mode() -> str:
    mode = os.getenv("EOD_AUTH_MODE", "disabled").strip().lower()
    if mode not in {"disabled", "oidc"}:
        raise RuntimeError("EOD_AUTH_MODE must be 'disabled' or 'oidc'.")
    return mode


def production_configuration() -> tuple[str, str, str, str, set[str]]:
    issuer = os.getenv("OIDC_ISSUER", "").strip().rstrip("/")
    client_id = os.getenv("OIDC_CLIENT_ID", "").strip()
    client_secret = os.getenv("OIDC_CLIENT_SECRET", "")
    redirect_uri = os.getenv("OIDC_REDIRECT_URI", "").strip()
    session_secret = os.getenv("EOD_SESSION_SECRET", "")
    allowlist = {email.strip().casefold() for email in os.getenv("OIDC_ALLOWED_EMAILS", "").split(",") if email.strip()}
    missing = [name for name, value in (
        ("OIDC_ISSUER", issuer), ("OIDC_CLIENT_ID", client_id),
        ("OIDC_CLIENT_SECRET", client_secret), ("OIDC_REDIRECT_URI", redirect_uri),
        ("EOD_SESSION_SECRET", session_secret), ("OIDC_ALLOWED_EMAILS", allowlist),
    ) if not value]
    if missing:
        raise RuntimeError("OIDC mode requires: " + ", ".join(missing))
    if len(session_secret.encode("utf-8")) < 32:
        raise RuntimeError("EOD_SESSION_SECRET must contain at least 32 bytes.")
    return issuer, client_id, client_secret, redirect_uri, allowlist


class DatabaseSessionMiddleware:
    """Stores session payloads server-side; the browser receives only a random ID."""

    def __init__(self, app, database, *, secure: bool, secret: str):
        self.app = app
        self.database = database
        self.secure = secure
        self.secret = secret

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        cookie = SimpleCookie()
        try:
            cookie.load(headers.get(b"cookie", b"").decode("latin-1"))
        except Exception:
            cookie = SimpleCookie()
        morsel = cookie.get(SESSION_COOKIE)
        session_id = None
        if morsel:
            candidate, separator, signature = morsel.value.partition(".")
            expected = hmac.new(self.secret.encode("utf-8"), candidate.encode("ascii", "ignore"), hashlib.sha256).hexdigest()
            if separator and secrets.compare_digest(signature, expected):
                session_id = candidate
        now = datetime.now(timezone.utc)
        original = self.database.get_session(session_id, now.isoformat()) if session_id else None
        session = dict(original or {})
        scope["session"] = session
        scope["session_id"] = session_id

        async def send_with_session(message):
            if message["type"] == "http.response.start":
                changed = session != (original or {})
                headers_out = list(message.get("headers", []))
                current_sid = scope.get("session_id")
                if current_sid != session_id and session_id:
                    self.database.delete_session(session_id)
                if changed:
                    if not session:
                        value = f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"
                    else:
                        sid = current_sid or secrets.token_urlsafe(32)
                        self.database.save_session(sid, session, (now + timedelta(seconds=SESSION_SECONDS)).isoformat())
                        value = f"{SESSION_COOKIE}={sign_session_id(sid, self.secret)}; Path=/; Max-Age={SESSION_SECONDS}; HttpOnly; SameSite=Lax"
                        if self.secure:
                            value += "; Secure"
                    headers_out.append((b"set-cookie", value.encode("latin-1")))
                message = {**message, "headers": headers_out}
            await send(message)

        await self.app(scope, receive, send_with_session)


class SQLiteSessionStore:
    """OIDC sessions use a separate SQLite file, never the EOD update database."""

    def __init__(self, path: str):
        self.path = path
        with self.connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS eod_sessions (session_id TEXT PRIMARY KEY, data TEXT NOT NULL, expires_at TEXT NOT NULL)")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def get_session(self, session_id: str, now: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT data FROM eod_sessions WHERE session_id=? AND expires_at>?", (session_id, now)).fetchone()
            if row is None:
                db.execute("DELETE FROM eod_sessions WHERE session_id=?", (session_id,))
                return None
            return json.loads(row["data"])

    def save_session(self, session_id: str, data: dict, expires_at: str) -> None:
        with self.connection() as db:
            db.execute("INSERT INTO eod_sessions VALUES (?,?,?) ON CONFLICT(session_id) DO UPDATE SET data=excluded.data, expires_at=excluded.expires_at",
                       (session_id, json.dumps(data, separators=(",", ":")), expires_at))

    def delete_session(self, session_id: str) -> None:
        with self.connection() as db:
            db.execute("DELETE FROM eod_sessions WHERE session_id=?", (session_id,))


def create_oidc_client():
    issuer, client_id, client_secret, _, _ = production_configuration()
    oauth = OAuth()
    oauth.register(
        name="eod_oidc", client_id=client_id, client_secret=client_secret,
        server_metadata_url=issuer + "/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
    )
    return oauth.create_client("eod_oidc")


def current_identity(request: Request) -> dict | None:
    if auth_mode() == "disabled":
        return {"sub": "local-development", "email": "local-development"}
    user = request.scope.get("session", {}).get("user")
    if not isinstance(user, dict):
        return None
    return user


def require_authenticated(request: Request) -> dict:
    if auth_mode() == "disabled":
        return {"sub": "local-development", "email": "local-development"}
    identity = current_identity(request)
    if identity is None:
        raise HTTPException(401, "Authentication required.")
    return identity


def require_csrf(request: Request) -> None:
    if auth_mode() == "disabled":
        return
    session = request.scope.get("session", {})
    expected = session.get("csrf_token") if isinstance(session, dict) else None
    supplied = request.headers.get("x-csrf-token")
    if not expected or not supplied or not secrets.compare_digest(str(expected), supplied):
        raise HTTPException(403, "CSRF validation failed.")

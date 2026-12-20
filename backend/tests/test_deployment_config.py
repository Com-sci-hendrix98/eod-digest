from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.auth import SQLiteSessionStore, sign_session_id
from app.database import Database
from app.main import create_app, split_updates
from app.postgres_database import verified_tls_database_url
from app.schemas import Extraction, Status


def _production_environment(monkeypatch, static_dir):
    values = {
        "APP_ENV": "production",
        "EOD_AUTH_MODE": "oidc",
        "EOD_EXTRACTION_MODE": "live",
        "EOD_LLM_PROVIDER": "gemini",
        "GEMINI_MODEL": "gemini-test-model",
        "GEMINI_API_KEY": "synthetic-test-credential",
        "EOD_DATABASE_URL": "postgresql://deployment-user:deployment-secret@db.example.test:5432/eod",
        "EOD_ALLOWED_HOSTS": "eod.example.test",
        "EOD_CORS_ORIGINS": "",
        "OIDC_ISSUER": "https://identity.example.test",
        "OIDC_CLIENT_ID": "deployment-client",
        "OIDC_CLIENT_SECRET": "synthetic-client-secret",
        "OIDC_REDIRECT_URI": "https://eod.example.test/auth/callback",
        "OIDC_ALLOWED_EMAILS": "reviewer@example.test",
        "EOD_SESSION_SECRET": "s" * 40,
        "EOD_MAX_BATCH_UPDATES": "1",
        "EOD_INGESTION_CONCURRENCY": "1",
        "EOD_STATIC_DIR": str(static_dir),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("RENDER_EXTERNAL_HOSTNAME", raising=False)


def test_production_startup_requires_exact_https_host_and_oidc_callback(monkeypatch, tmp_path):
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    _production_environment(monkeypatch, static_dir)
    monkeypatch.delenv("EOD_ALLOWED_HOSTS")
    with pytest.raises(RuntimeError, match="EOD_ALLOWED_HOSTS"):
        create_app(database=Database(str(tmp_path / "missing-host.sqlite3")),
                   session_store=SQLiteSessionStore(str(tmp_path / "missing-host-sessions.sqlite3")))

    monkeypatch.setenv("EOD_ALLOWED_HOSTS", "*")
    with pytest.raises(RuntimeError, match="exact hostnames"):
        create_app(database=Database(str(tmp_path / "wildcard.sqlite3")),
                   session_store=SQLiteSessionStore(str(tmp_path / "wildcard-sessions.sqlite3")))

    monkeypatch.setenv("EOD_ALLOWED_HOSTS", "eod.example.test")
    monkeypatch.setenv("OIDC_REDIRECT_URI", "http://eod.example.test/auth/callback")
    with pytest.raises(RuntimeError, match="exact HTTPS /auth/callback"):
        create_app(database=Database(str(tmp_path / "http-callback.sqlite3")),
                   session_store=SQLiteSessionStore(str(tmp_path / "http-callback-sessions.sqlite3")))

    monkeypatch.setenv("OIDC_REDIRECT_URI", "https://eod.example.test/auth/callback")
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        create_app(database=Database(str(tmp_path / "missing-key.sqlite3")),
                   session_store=SQLiteSessionStore(str(tmp_path / "missing-key-sessions.sqlite3")))


def test_render_hostname_is_an_exact_host_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("EOD_AUTH_MODE", "oidc")
    monkeypatch.setenv("EOD_EXTRACTION_MODE", "live")
    monkeypatch.setenv("EOD_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-model")
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-test-credential")
    monkeypatch.setenv("EOD_DATABASE_URL", "postgresql://u:p@db.example.test/eod?sslmode=verify-full")
    monkeypatch.delenv("EOD_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "eod-digest.onrender.com")
    monkeypatch.setenv("OIDC_ISSUER", "https://identity.example.test")
    monkeypatch.setenv("OIDC_CLIENT_ID", "deployment-client")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "synthetic-client-secret")
    monkeypatch.setenv("OIDC_REDIRECT_URI", "https://eod-digest.onrender.com/auth/callback")
    monkeypatch.setenv("OIDC_ALLOWED_EMAILS", "reviewer@example.test")
    monkeypatch.setenv("EOD_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("EOD_CORS_ORIGINS", "")
    monkeypatch.setenv("EOD_MAX_BATCH_UPDATES", "6")
    monkeypatch.setenv("EOD_INGESTION_CONCURRENCY", "1")
    app = create_app(database=Database(str(tmp_path / "render-host.sqlite3")),
                     session_store=SQLiteSessionStore(str(tmp_path / "render-host-sessions.sqlite3")))
    with TestClient(app, base_url="https://eod-digest.onrender.com") as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/healthz", headers={"host": "attacker.example.test"}).status_code == 400


def test_static_assets_spa_fallback_and_reserved_routes(tmp_path, monkeypatch):
    static_dir = tmp_path / "dist"
    assets = static_dir / "assets"
    assets.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html>deployment frontend</html>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('app')", encoding="utf-8")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("EOD_AUTH_MODE", "disabled")
    monkeypatch.setenv("EOD_STATIC_DIR", str(static_dir))
    app = create_app(database=Database(str(tmp_path / "static.sqlite3")))

    with TestClient(app) as client:
        assert client.get("/").text == "<html>deployment frontend</html>"
        assert client.get("/manual/review/row-1").text == "<html>deployment frontend</html>"
        assert client.get("/assets/app.js").text == "console.log('app')"
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/api/not-a-route").status_code == 404
        assert client.get("/auth/not-a-route").status_code == 404


def test_production_session_cookie_is_secure_httponly_and_samesite(tmp_path, monkeypatch):
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    _production_environment(monkeypatch, static_dir)
    store = SQLiteSessionStore(str(tmp_path / "sessions.sqlite3"))
    expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    store.save_session("deployment-session", {"user": {"sub": "1", "email": "reviewer@example.test"}}, expires)
    app = create_app(database=Database(str(tmp_path / "app.sqlite3")), session_store=store)
    with TestClient(app, base_url="https://eod.example.test") as client:
        client.cookies.set("eod_session", sign_session_id("deployment-session", "s" * 40))
        response = client.get("/auth/session")
    cookie = response.headers["set-cookie"].casefold()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "secure" in cookie


def test_request_body_and_batch_limits_are_enforced(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("EOD_AUTH_MODE", "disabled")
    monkeypatch.setenv("EOD_MAX_BATCH_UPDATES", "1")
    app = create_app(database=Database(str(tmp_path / "limits.sqlite3")))
    with TestClient(app) as client:
        assert client.post("/api/batches", json={"text": "one\n\ntwo"}).status_code == 422
        assert client.post("/api/batches", content=b"x" * 120_001).status_code == 413
    assert split_updates("one\n\ntwo", max_updates=2) == ["one", "two"]


def test_concurrent_batch_ingestion_is_bounded(tmp_path, monkeypatch):
    started = Event()
    release = Event()

    class SlowExtractor:
        def extract(self, original):
            started.set()
            assert release.wait(timeout=5)
            return Extraction(contractor="Test", client="Client", hours=1, tasks=[original],
                              status=Status.on_track, blockers=[], timestamp=None)

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("EOD_AUTH_MODE", "disabled")
    monkeypatch.setenv("EOD_INGESTION_CONCURRENCY", "1")
    app = create_app(database=Database(str(tmp_path / "concurrency.sqlite3")), extractor=SlowExtractor())

    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, "/api/batches", json={"text": "first"})
        assert started.wait(timeout=5)
        second = client.post("/api/batches", json={"text": "second"})
        release.set()
        assert first.result(timeout=5).status_code == 201
        assert second.status_code == 429
        assert second.headers["retry-after"] == "5"


def test_postgres_url_requires_verified_tls_without_disclosing_credentials():
    secure = verified_tls_database_url("postgresql://user:private-value@db.example.test:5432/app")
    assert secure.endswith("?sslmode=verify-full")
    assert "private-value" in secure
    with pytest.raises(RuntimeError, match="sslmode=verify-full") as error:
        verified_tls_database_url("postgresql://user:private-value@db.example.test/app?sslmode=require")
    assert "private-value" not in str(error.value)


def test_repository_and_container_exclusions_cover_sensitive_artifacts():
    repo_root = Path(__file__).resolve().parents[2]
    gitignore = (repo_root / ".gitignore").read_text(encoding="utf-8")
    dockerignore = (repo_root / ".dockerignore").read_text(encoding="utf-8")
    for rules in (gitignore, dockerignore):
        assert ".env" in rules
        assert "*.sqlite3" in rules or "**/*.sqlite3" in rules
        assert "*.db" in rules or "**/*.db" in rules
        assert "node_modules" in rules
        assert "*.log" in rules or "**/*.log" in rules
        assert "*.pem" in rules or "**/*.pem" in rules
        assert "*.zip" in rules or "**/*.zip" in rules
        assert "vite.visual-demo-*.config.ts" in rules
    assert "backend/tests" in dockerignore
    assert "frontend/tests" in dockerignore
    assert "!.env.example" in gitignore
    assert "!**/.env.example" in dockerignore
    assert (repo_root / "backend" / ".env.example").is_file()
    assert not (repo_root / "backend" / ".env").exists()
    assert not (repo_root / "outputs").exists()


def test_render_blueprint_is_explicit_free_single_origin_live_gemini():
    repo_root = Path(__file__).resolve().parents[2]
    blueprint = yaml.safe_load((repo_root / "render.yaml").read_text(encoding="utf-8"))
    assert len(blueprint["services"]) == 1
    service = blueprint["services"][0]
    assert service["type"] == "web"
    assert service["runtime"] == "docker"
    assert service["plan"] == "free"
    assert service["healthCheckPath"] == "/healthz"
    assert service["autoDeployTrigger"] == "off"
    env = {entry["key"]: entry.get("value") for entry in service["envVars"]}
    assert env["APP_ENV"] == "production"
    assert env["EOD_AUTH_MODE"] == "oidc"
    assert env["EOD_EXTRACTION_MODE"] == "live"
    assert env["EOD_LLM_PROVIDER"] == "gemini"
    assert env["EOD_CORS_ORIGINS"] == ""
    for secret_name in ("EOD_DATABASE_URL", "GEMINI_API_KEY", "OIDC_CLIENT_SECRET", "EOD_SESSION_SECRET"):
        assert env[secret_name] is None
        assert next(entry for entry in service["envVars"] if entry["key"] == secret_name)["sync"] is False


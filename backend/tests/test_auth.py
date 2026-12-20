from datetime import datetime, timedelta, timezone
import time

import pytest
from fastapi.testclient import TestClient
from authlib.integrations.starlette_client import OAuth
from authlib.jose import JsonWebKey, jwt

from app.database import Database
from app.auth import sign_session_id
from app.main import create_app


@pytest.fixture
def protected_client(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("EOD_AUTH_MODE", "oidc")
    monkeypatch.setenv("OIDC_ISSUER", "https://issuer.invalid")
    monkeypatch.setenv("OIDC_CLIENT_ID", "test-client")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "test-secret-not-an-api-key")
    monkeypatch.setenv("OIDC_REDIRECT_URI", "http://testserver/auth/callback")
    monkeypatch.setenv("EOD_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("OIDC_ALLOWED_EMAILS", "reviewer@example.test")
    db = Database(str(tmp_path / "auth.sqlite3"))
    monkeypatch.setenv("EOD_SESSION_DATABASE", str(tmp_path / "sessions.sqlite3"))
    return TestClient(create_app(db)), db


def test_protected_api_rejects_unauthenticated_and_accepts_valid_session(protected_client):
    client, db = protected_client
    protected_reads = ["/api/batches", "/api/batches/nonexistent", "/api/batches/nonexistent/summaries",
                       "/api/batches/nonexistent/repeated-blockers"]
    assert all(client.get(path).status_code == 401 for path in protected_reads)
    assert client.post("/api/batches", json={"text": "Update"}).status_code == 401
    assert client.post("/api/batches/upload", files={"file": ("update.txt", b"Update", "text/plain")}).status_code == 401
    correction = {"reviewer": "local", "extraction": {
        "contractor": "A", "client": "B", "hours": 1, "tasks": [], "status": "on_track",
        "blockers": [], "timestamp": None,
    }}
    assert client.post("/api/updates/1/corrections", json=correction).status_code == 401

    session_id = "valid-test-session"
    csrf = "csrf-value-from-server-session"
    expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    store = client.app.state.session_store
    store.save_session(session_id, {"user": {"sub": "subject-1", "email": "reviewer@example.test"}, "csrf_token": csrf}, expires)
    client.cookies.set("eod_session", sign_session_id(session_id, "s" * 40))
    assert client.get("/api/batches").status_code == 200
    assert client.post("/api/batches", json={"text": "Test update"}).status_code == 403
    accepted = client.post("/api/batches", json={"text": "Test update"}, headers={"X-CSRF-Token": csrf})
    assert accepted.status_code == 201
    uploaded = client.post("/api/batches/upload", files={"file": ("update.txt", b"Uploaded", "text/plain")},
                           headers={"X-CSRF-Token": csrf})
    assert uploaded.status_code == 201


def test_expired_session_is_rejected(protected_client):
    client, db = protected_client
    session_id = "expired-test-session"
    store = client.app.state.session_store
    store.save_session(session_id, {"user": {"sub": "subject", "email": "reviewer@example.test"}},
                    (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    client.cookies.set("eod_session", sign_session_id(session_id, "s" * 40))
    assert client.get("/api/batches").status_code == 401
    assert store.get_session(session_id, datetime.now(timezone.utc).isoformat()) is None


def test_invalid_session_cookie_signature_is_rejected(protected_client):
    client, _ = protected_client
    client.cookies.set("eod_session", "attacker-selected-session.invalid-signature")
    assert client.get("/api/batches").status_code == 401


def test_oidc_callback_rejects_invalid_state_before_token_exchange(protected_client):
    client, _ = protected_client
    response = client.get("/auth/callback?code=not-real&state=wrong", follow_redirects=False)
    assert response.status_code == 401
    assert "callback validation failed" in response.json()["detail"]


def test_authlib_rejects_id_token_with_wrong_nonce_without_network():
    key = JsonWebKey.generate_key("RSA", 2048, {"kid": "local-test", "use": "sig"}, is_private=True)
    now = int(time.time())
    claims = {"iss": "https://issuer.invalid", "sub": "subject", "aud": "client",
              "iat": now, "exp": now + 300, "nonce": "expected-nonce"}
    encoded = jwt.encode({"alg": "RS256", "kid": "local-test"}, claims, key).decode("ascii")
    client = OAuth().register("local", client_id="client", client_secret="unused",
                              server_metadata_url="https://issuer.invalid/.well-known/openid-configuration")

    async def metadata():
        return {"issuer": "https://issuer.invalid", "id_token_signing_alg_values_supported": ["RS256"]}

    async def key_set():
        return {"keys": [key.as_dict(is_private=False)]}

    client.load_server_metadata = metadata
    client.fetch_jwk_set = key_set
    import asyncio
    with pytest.raises(Exception, match="nonce"):
        asyncio.run(client.parse_id_token({"id_token": encoded, "access_token": "test"}, "wrong-nonce"))


def test_production_refuses_auth_bypass_and_mock_mode(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("EOD_AUTH_MODE", "disabled")
    with pytest.raises(RuntimeError, match="requires EOD_AUTH_MODE=oidc"):
        create_app(Database(":memory:"))

    monkeypatch.setenv("EOD_AUTH_MODE", "oidc")
    monkeypatch.setenv("OIDC_ISSUER", "https://issuer.invalid")
    monkeypatch.setenv("OIDC_CLIENT_ID", "client")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "secret")
    monkeypatch.setenv("OIDC_REDIRECT_URI", "https://eod.invalid/auth/callback")
    monkeypatch.setenv("EOD_SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("OIDC_ALLOWED_EMAILS", "reviewer@example.test")
    monkeypatch.setenv("EOD_EXTRACTION_MODE", "mock")
    monkeypatch.setenv("EOD_DATABASE_URL", "postgresql://unusable-for-this-test")
    with pytest.raises(RuntimeError, match="EOD_EXTRACTION_MODE=live"):
        create_app(Database(":memory:"))

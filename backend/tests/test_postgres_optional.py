"""One-shot synthetic integration using only the restricted PostgreSQL runtime role.

Run through backend/deploy/run_postgres_runtime_integration.ps1. The test refuses
to write if application tables are not empty and deliberately retains one
synthetic batch/update/correction for operator inspection.
"""

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege

from app.main import create_app
from app.postgres_database import PostgresDatabase
from app.schemas import Extraction, Status

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from verify_postgres_runtime_role import _verify_runtime_login

URL = os.getenv("EOD_TEST_POSTGRES_URL")
CA_FILE = os.getenv("EOD_DATABASE_CA_FILE")
pytestmark = pytest.mark.skipif(
    not URL or not CA_FILE,
    reason="No one-shot runtime PostgreSQL URL and Supabase CA file configured",
)


class SyntheticExtractor:
    """Deterministic test double; this test never calls an LLM provider."""

    def __init__(self, result: Extraction):
        self.result = result
        self.calls = 0

    def extract(self, original: str) -> Extraction:
        self.calls += 1
        return self.result


def _counts(db):
    with db.connection() as conn:
        row = conn.execute("""SELECT
            (SELECT count(*) FROM public.batches) AS batches,
            (SELECT count(*) FROM public.updates) AS updates,
            (SELECT count(*) FROM public.manual_corrections) AS manual_corrections,
            (SELECT count(*) FROM public.eod_sessions) AS eod_sessions""").fetchone()
    return {name: row[name] for name in ("batches", "updates", "manual_corrections", "eod_sessions")}


def test_postgres_restricted_runtime_application_integration(monkeypatch):
    """Create one retained synthetic batch and exercise runtime-only operations."""
    assert URL and CA_FILE

    def migration_must_not_run(_self):
        pytest.fail("PostgreSQL runtime startup attempted a migration")

    monkeypatch.setattr(PostgresDatabase, "migrate", migration_must_not_run)
    db = PostgresDatabase(URL, ca_file=CA_FILE, initialize=False)

    # Verifies exact session-pooler target, verify-full CA, actual client TLS,
    # PostgreSQL identity, effective search_path, upstream TLS and all role ACLs.
    runtime = _verify_runtime_login(db)
    assert runtime["role"] == "eod_digest_runtime"
    assert runtime["client_tls"] == "verify-full"
    assert runtime["client_tls_active"] is True
    assert runtime["pooler_to_postgres_tls"] is True

    # Stop before any writes if the project is not still an empty test target.
    assert _counts(db) == {"batches": 0, "updates": 0, "manual_corrections": 0, "eod_sessions": 0}

    marker = "EOD_RUNTIME_PG_TEST::" + uuid4().hex
    source = marker + " original synthetic contractor update"
    extraction = Extraction(
        contractor="Synthetic PostgreSQL Runtime Test", client="Synthetic Test Client",
        hours=2.5, tasks=["synthetic integration task"], status=Status.on_track,
        blockers=[], timestamp=None,
    )
    extractor = SyntheticExtractor(extraction)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("EOD_AUTH_MODE", "disabled")
    monkeypatch.setenv("EOD_EXTRACTION_MODE", "mock")
    app = create_app(db, extractor)
    with TestClient(app) as client:
        response = client.post("/api/batches", json={"text": source})
        assert response.status_code == 201
        created = response.json()
        assert len(created["rows"]) == 1
        update = created["rows"][0]
        update_id = update["id"]
        batch_id = created["id"]
        assert update["original"] == source
        assert update["extraction"]["contractor"] == extraction.contractor
        assert extractor.calls == 1

        # Correct through the normal API; verify exact readback and history.
        corrected = extraction.model_copy(update={
            "contractor": "Synthetic PostgreSQL Reviewer Correction",
            "client": "Synthetic Corrected Client", "hours": 3.25,
            "tasks": ["synthetic corrected task alpha", "synthetic corrected task beta"],
            "status": Status.blocked, "blockers": ["synthetic integration blocker"],
        })
        correction_response = client.post(f"/api/updates/{update_id}/corrections", json={
            "reviewer": "Runtime Integration (local, unauthenticated)",
            "extraction": corrected.model_dump(mode="json"),
        })
        assert correction_response.status_code == 201
        correction = correction_response.json()
        assert correction["authenticated"] is False
        assert correction["attribution"] == "unauthenticated_local"
        readback = client.get(f"/api/batches/{batch_id}")
        assert readback.status_code == 200
        row = readback.json()["rows"][0]
        assert row["original"] == source
        assert row["extraction"] == corrected.model_dump(mode="json")
        assert len(row["manual_corrections"]) == 1
        assert row["manual_corrections"][0]["extraction"] == corrected.model_dump(mode="json")

    # Exercise the application's PostgreSQL session-table CRUD; the synthetic
    # session is deleted in finally so it does not remain in the final counts.
    session_id = "eod-runtime-pg-test-" + uuid4().hex
    now = datetime.now(timezone.utc)
    try:
        first = {"user": {"email": "synthetic@example.invalid"}, "csrf_token": "synthetic-csrf-1"}
        second = {"user": {"email": "synthetic@example.invalid"}, "csrf_token": "synthetic-csrf-2"}
        db.save_session(session_id, first, (now + timedelta(minutes=10)).isoformat())
        assert db.get_session(session_id, now.isoformat()) == first
        db.save_session(session_id, second, (now + timedelta(minutes=20)).isoformat())
        assert db.get_session(session_id, now.isoformat()) == second
    finally:
        db.delete_session(session_id)
    assert db.get_session(session_id, now.isoformat()) is None

    # Failed foreign-key insert must be rejected and rolled back.
    with pytest.raises(ForeignKeyViolation):
        with db.connection() as conn:
            conn.execute(
                "INSERT INTO public.manual_corrections (update_id,extraction,corrected_at,reviewer,attribution) "
                "VALUES (%s,%s,%s,%s,'unauthenticated_local')",
                (9_223_372_036_854_775_000, corrected.model_dump_json(), now.isoformat(), "synthetic reviewer"),
            )

    # These two attempts should fail at the runtime privilege layer (SQLSTATE
    # 42501), before the append-only triggers can execute.
    with pytest.raises(InsufficientPrivilege) as update_denied:
        with db.connection() as conn:
            conn.execute("UPDATE public.manual_corrections SET reviewer=%s WHERE id=%s",
                         ("synthetic prohibited update", correction["id"]))
    assert update_denied.value.sqlstate == "42501"
    with pytest.raises(InsufficientPrivilege) as delete_denied:
        with db.connection() as conn:
            conn.execute("DELETE FROM public.manual_corrections WHERE id=%s", (correction["id"],))
    assert delete_denied.value.sqlstate == "42501"

    # Metadata verifies trigger presence/enabled state; it does not claim those
    # denied UPDATE/DELETE statements reached or fired the triggers.
    with db.connection() as conn:
        guards = conn.execute("""SELECT t.tgname AS name, t.tgenabled AS enabled,
            n.nspname AS function_schema, p.proname AS function_name,
            pg_catalog.pg_get_function_identity_arguments(p.oid) AS arguments,
            pg_catalog.pg_get_function_result(p.oid) AS result_type, p.prosecdef AS security_definer
            FROM pg_catalog.pg_trigger AS t
            JOIN pg_catalog.pg_class AS c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace AS table_ns ON table_ns.oid=c.relnamespace
            JOIN pg_catalog.pg_proc AS p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace
            WHERE table_ns.nspname='public' AND c.relname='manual_corrections'
              AND t.tgname IN ('manual_corrections_no_update','manual_corrections_no_delete')
              AND NOT t.tgisinternal ORDER BY t.tgname""").fetchall()
        assert [row["name"] for row in guards] == ["manual_corrections_no_delete", "manual_corrections_no_update"]
        assert all(row["enabled"] == "O" and row["function_schema"] == "public"
                   and row["function_name"] == "eod_reject_correction_mutation"
                   and row["arguments"] == "" and row["result_type"] == "trigger"
                   and row["security_definer"] is False for row in guards)

    # Runtime cannot read migration metadata or create permanent schema objects.
    with pytest.raises(InsufficientPrivilege) as migration_denied:
        with db.connection() as conn:
            conn.execute("SELECT version FROM public.eod_schema_migrations")
    assert migration_denied.value.sqlstate == "42501"
    probe_name = "eod_runtime_forbidden_" + uuid4().hex
    with pytest.raises(InsufficientPrivilege) as schema_denied:
        with db.connection() as conn:
            conn.execute(f"CREATE TABLE public.{probe_name} (id integer)")
    assert schema_denied.value.sqlstate == "42501"
    with db.connection() as conn:
        assert conn.execute("SELECT pg_catalog.to_regclass(%s) AS relation", ("public." + probe_name,)).fetchone()["relation"] is None

    # Exactly one intentionally persistent batch, one update, one correction;
    # no session and no synthetic rows from failed permission/FK attempts.
    assert _counts(db) == {"batches": 1, "updates": 1, "manual_corrections": 1, "eod_sessions": 0}

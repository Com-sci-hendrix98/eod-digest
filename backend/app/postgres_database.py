"""Optional PostgreSQL adapter. It has the same public interface as Database."""

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from .schemas import Batch, BatchInfo, BatchUsage, Extraction, ManualCorrection, Row
from .usage import summarize_usage


def verified_tls_database_url(url: str, ca_file: str | None) -> str:
    """Require Supabase CA-backed hostname-verified TLS without logging secrets."""
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
    except ValueError:
        raise RuntimeError("EOD_DATABASE_URL must be a valid PostgreSQL URL.") from None
    if parsed.scheme not in {"postgres", "postgresql"} or not hostname:
        raise RuntimeError("EOD_DATABASE_URL must be a valid PostgreSQL URL.")
    if not ca_file:
        raise RuntimeError("EOD_DATABASE_CA_FILE must point to the Supabase root CA certificate.")
    certificate = Path(ca_file).expanduser()
    if not certificate.is_absolute() or not certificate.is_file():
        raise RuntimeError("EOD_DATABASE_CA_FILE must point to an accessible CA certificate file.")
    certificate = certificate.resolve()
    query = parse_qsl(parsed.query, keep_blank_values=True)
    modes = [value.casefold() for key, value in query if key.casefold() == "sslmode"]
    if len(modes) > 1 or (modes and modes[0] != "verify-full"):
        raise RuntimeError("PostgreSQL connections require sslmode=verify-full.")
    roots = [value for key, value in query if key.casefold() == "sslrootcert"]
    if len(roots) > 1:
        raise RuntimeError("PostgreSQL connections require exactly one configured CA certificate.")
    if roots:
        try:
            configured_certificate = Path(roots[0]).expanduser().resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            raise RuntimeError("The PostgreSQL CA certificate path is unavailable.") from None
        if configured_certificate != certificate:
            raise RuntimeError("The PostgreSQL CA certificate configuration is inconsistent.")
    query = [(key, value) for key, value in query if key.casefold() not in {"sslmode", "sslrootcert"}]
    query.append(("sslmode", "verify-full"))
    query.append(("sslrootcert", str(certificate)))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


class PostgresDatabase:
    def __init__(self, url: str, *, ca_file: str | None, initialize: bool = False):
        self.url = verified_tls_database_url(url, ca_file)
        if initialize:
            self.migrate()

    def connection(self):
        try:
            from psycopg import connect
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("PostgreSQL support requires installing the 'postgres' extra.") from exc
        try:
            return connect(self.url, row_factory=dict_row)
        except Exception:
            raise RuntimeError("PostgreSQL connection failed; connection details were redacted.") from None

    def migrate(self) -> None:
        # All DDL is transactional and idempotent. The correction table is append-only
        # in PostgreSQL as it is in SQLite, including protections below the API layer.
        with self.connection() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("eod_digest_schema_migration",))
            db.execute("""
                CREATE TABLE IF NOT EXISTS eod_schema_migrations (
                    version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                );
                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS updates (
                    id BIGSERIAL PRIMARY KEY,
                    batch_id TEXT NOT NULL REFERENCES batches(id),
                    original TEXT NOT NULL, extraction TEXT,
                    submitted_at TEXT, received_at TEXT, processed_at TEXT,
                    failure_details TEXT, usage_details TEXT
                );
                ALTER TABLE updates ADD COLUMN IF NOT EXISTS submitted_at TEXT;
                ALTER TABLE updates ADD COLUMN IF NOT EXISTS received_at TEXT;
                ALTER TABLE updates ADD COLUMN IF NOT EXISTS processed_at TEXT;
                ALTER TABLE updates ADD COLUMN IF NOT EXISTS failure_details TEXT;
                ALTER TABLE updates ADD COLUMN IF NOT EXISTS usage_details TEXT;
                CREATE INDEX IF NOT EXISTS updates_batch ON updates(batch_id);
                CREATE TABLE IF NOT EXISTS manual_corrections (
                    id BIGSERIAL PRIMARY KEY,
                    update_id BIGINT NOT NULL REFERENCES updates(id),
                    extraction TEXT NOT NULL, corrected_at TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    attribution TEXT NOT NULL CHECK (attribution = 'unauthenticated_local')
                );
                CREATE OR REPLACE FUNCTION eod_reject_correction_mutation() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'manual_corrections is append-only'; END;
                $$;
                DROP TRIGGER IF EXISTS manual_corrections_no_update ON manual_corrections;
                CREATE TRIGGER manual_corrections_no_update BEFORE UPDATE ON manual_corrections
                FOR EACH ROW EXECUTE FUNCTION eod_reject_correction_mutation();
                DROP TRIGGER IF EXISTS manual_corrections_no_delete ON manual_corrections;
                CREATE TRIGGER manual_corrections_no_delete BEFORE DELETE ON manual_corrections
                FOR EACH ROW EXECUTE FUNCTION eod_reject_correction_mutation();
                CREATE TABLE IF NOT EXISTS eod_sessions (
                    session_id TEXT PRIMARY KEY, data TEXT NOT NULL, expires_at TEXT NOT NULL
                );
            """)
            db.execute(
                "INSERT INTO eod_schema_migrations (version) VALUES (%s) ON CONFLICT (version) DO NOTHING",
                ("2026_12_initial_application_schema",),
            )

    def health_check(self) -> None:
        with self.connection() as db:
            db.execute("SELECT 1").fetchone()
            required = db.execute(
                "SELECT to_regclass('batches') AS batches, to_regclass('updates') AS updates, "
                "to_regclass('manual_corrections') AS corrections, "
                "to_regclass('eod_sessions') AS sessions, "
                "to_regclass('eod_schema_migrations') AS migrations"
            ).fetchone()
            if not all(required.values()):
                raise RuntimeError("PostgreSQL schema migrations have not been applied.")

    def save(self, updates: list[tuple]) -> Batch:
        batch_id = str(uuid4())
        created = datetime.now(timezone.utc).isoformat()
        with self.connection() as db:
            db.execute("INSERT INTO batches VALUES (%s, %s)", (batch_id, created))
            for item in updates:
                original, result, received_at, processed_at, failure_details = item[:5]
                usage_attempts = item[5] if len(item) > 5 else []
                db.execute(
                    "INSERT INTO updates (batch_id, original, extraction, submitted_at, received_at, processed_at, failure_details, usage_details) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (batch_id, original, result.model_dump_json() if result else None,
                     result.timestamp if result else None, received_at, processed_at,
                     json.dumps(failure_details) if failure_details else None,
                     json.dumps(usage_attempts, separators=(",", ":"))),
                )
        return self.get(batch_id)

    def get(self, batch_id: str) -> Batch | None:
        with self.connection() as db:
            batch = db.execute("SELECT * FROM batches WHERE id = %s", (batch_id,)).fetchone()
            if batch is None:
                return None
            rows = db.execute("SELECT * FROM updates WHERE batch_id = %s ORDER BY id", (batch_id,)).fetchall()
            corrections = db.execute(
                "SELECT c.* FROM manual_corrections c JOIN updates u ON u.id=c.update_id "
                "WHERE u.batch_id=%s ORDER BY c.id", (batch_id,),
            ).fetchall()
        grouped: dict[int, list[ManualCorrection]] = {}
        for item in corrections:
            grouped.setdefault(item["update_id"], []).append(ManualCorrection(
                id=item["id"], update_id=item["update_id"],
                extraction=Extraction.model_validate_json(item["extraction"]),
                corrected_at=item["corrected_at"], reviewer=item["reviewer"],
                attribution=item["attribution"], authenticated=False,
            ))
        parsed = []
        usage_attempts = []
        for item in rows:
            stored = Extraction.model_validate_json(item["extraction"]) if item["extraction"] else None
            failure_details = json.loads(item["failure_details"]) if item["failure_details"] else None
            raw_response = (failure_details.get("raw_model_response")
                            if failure_details and failure_details.get("category") == "status_normalized" else None)
            ai = Extraction.model_validate_json(raw_response) if raw_response else stored
            history = grouped.get(item["id"], [])
            effective = history[-1].extraction if history else stored
            client = effective.client if effective else None
            display = "Corvale" if client and client.casefold() in {"corvale", "corvale billing"} else client
            parsed.append(Row(
                id=item["id"], original=item["original"], extraction=effective, ai_extraction=ai,
                submitted_at=item["submitted_at"] if item["submitted_at"] is not None else (effective.timestamp if effective else None),
                received_at=item["received_at"], processed_at=item["processed_at"], display_client=display,
                failure_details=failure_details,
                manual_corrections=history,
                extraction_source="manual" if history else ("ai" if ai else "needs_review"),
                needs_review=effective is None,
            ))
            if item["usage_details"]:
                usage_attempts.extend(json.loads(item["usage_details"]))
        return Batch(id=batch["id"], created_at=batch["created_at"], rows=parsed,
                     usage=BatchUsage(**summarize_usage(usage_attempts)))

    def add_manual_correction(self, update_id: int, extraction: Extraction, reviewer: str) -> ManualCorrection | None:
        corrected_at = datetime.now(timezone.utc).isoformat()
        with self.connection() as db:
            row = db.execute("SELECT submitted_at, extraction FROM updates WHERE id=%s", (update_id,)).fetchone()
            if row is None:
                return None
            submitted = row["submitted_at"]
            if submitted is None and row["extraction"]:
                submitted = Extraction.model_validate_json(row["extraction"]).timestamp
            if extraction.timestamp != submitted:
                raise ValueError("Contractor submission timestamp cannot be changed by a manual correction.")
            result = db.execute(
                "INSERT INTO manual_corrections (update_id, extraction, corrected_at, reviewer, attribution) "
                "VALUES (%s, %s, %s, %s, 'unauthenticated_local') RETURNING id",
                (update_id, extraction.model_dump_json(), corrected_at, reviewer),
            ).fetchone()
        return ManualCorrection(id=result["id"], update_id=update_id, extraction=extraction,
                                corrected_at=corrected_at, reviewer=reviewer)

    def list_batches(self) -> list[BatchInfo]:
        with self.connection() as db:
            batches = db.execute(
                "SELECT b.id,b.created_at,COUNT(u.id) AS count FROM batches b "
                "LEFT JOIN updates u ON u.batch_id=b.id GROUP BY b.id ORDER BY b.created_at DESC"
            ).fetchall()
            result = []
            for batch in batches:
                rows = db.execute("SELECT usage_details FROM updates WHERE batch_id=%s ORDER BY id", (batch["id"],)).fetchall()
                attempts = [entry for row in rows if row["usage_details"] for entry in json.loads(row["usage_details"])]
                result.append(BatchInfo(id=batch["id"], created_at=batch["created_at"], count=batch["count"],
                                        usage=BatchUsage(**summarize_usage(attempts))))
        return result

    def get_session(self, session_id: str, now: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT data FROM eod_sessions WHERE session_id=%s AND expires_at>%s", (session_id, now)).fetchone()
            if row is None:
                db.execute("DELETE FROM eod_sessions WHERE session_id=%s", (session_id,))
                return None
            return json.loads(row["data"])

    def save_session(self, session_id: str, data: dict, expires_at: str) -> None:
        with self.connection() as db:
            db.execute(
                "INSERT INTO eod_sessions VALUES (%s,%s,%s) ON CONFLICT(session_id) DO UPDATE "
                "SET data=excluded.data,expires_at=excluded.expires_at",
                (session_id, json.dumps(data, separators=(",", ":")), expires_at),
            )

    def delete_session(self, session_id: str) -> None:
        with self.connection() as db:
            db.execute("DELETE FROM eod_sessions WHERE session_id=%s", (session_id,))

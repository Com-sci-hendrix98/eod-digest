import os
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .schemas import Batch, BatchInfo, BatchUsage, Extraction, ManualCorrection, Row
from .usage import summarize_usage


class Database:
    def __init__(self, path: str | None = None, *, initialize: bool = True, read_only: bool = False):
        self.path = path or os.getenv("EOD_DATABASE", "eod.sqlite3")
        if initialize and read_only:
            raise ValueError("A read-only database cannot be initialized.")
        self.read_only = read_only
        if initialize:
            with self.connection() as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS batches (
                        id TEXT PRIMARY KEY, created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS updates (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        batch_id TEXT NOT NULL REFERENCES batches(id),
                        original TEXT NOT NULL, extraction TEXT,
                        submitted_at TEXT, received_at TEXT, processed_at TEXT
                    );
                    CREATE INDEX IF NOT EXISTS updates_batch ON updates(batch_id);
                """)
                self._migrate_updates(db)

    @staticmethod
    def _migrate_updates(db: sqlite3.Connection) -> None:
        """Add traceability columns without replacing existing rows or extraction JSON."""
        columns = {row["name"] for row in db.execute("PRAGMA table_info(updates)")}
        for name in ("submitted_at", "received_at", "processed_at"):
            if name not in columns:
                db.execute(f"ALTER TABLE updates ADD COLUMN {name} TEXT")
        if "failure_details" not in columns:
            db.execute("ALTER TABLE updates ADD COLUMN failure_details TEXT")
        if "usage_details" not in columns:
            db.execute("ALTER TABLE updates ADD COLUMN usage_details TEXT")

        db.execute("""
            CREATE TABLE IF NOT EXISTS manual_corrections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                update_id INTEGER NOT NULL REFERENCES updates(id),
                extraction TEXT NOT NULL,
                corrected_at TEXT NOT NULL,
                reviewer TEXT NOT NULL,
                attribution TEXT NOT NULL CHECK (attribution = 'unauthenticated_local')
            )
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS manual_corrections_no_update
            BEFORE UPDATE ON manual_corrections
            BEGIN SELECT RAISE(ABORT, 'manual_corrections is append-only'); END
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS manual_corrections_no_delete
            BEFORE DELETE ON manual_corrections
            BEGIN SELECT RAISE(ABORT, 'manual_corrections is append-only'); END
        """)

        # Historical contractor timestamps can be recovered from extraction JSON;
        # system receipt/processing times did not exist and cannot be reconstructed.
        rows = db.execute(
            "SELECT id, extraction FROM updates WHERE submitted_at IS NULL AND extraction IS NOT NULL"
        ).fetchall()
        for row in rows:
            try:
                submitted_at = json.loads(row["extraction"]).get("timestamp")
            except (TypeError, ValueError, AttributeError):
                continue
            if isinstance(submitted_at, str):
                db.execute("UPDATE updates SET submitted_at = ? WHERE id = ?", (submitted_at, row["id"]))

    @contextmanager
    def connection(self):
        if self.read_only:
            uri = Path(self.path).resolve().as_uri() + "?mode=ro"
            db = sqlite3.connect(uri, uri=True, timeout=10)
        else:
            db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, updates: list[tuple]) -> Batch:
        batch_id = str(uuid4())
        created = datetime.now(timezone.utc).isoformat()
        with self.connection() as db:
            db.execute("INSERT INTO batches VALUES (?, ?)", (batch_id, created))
            for item in updates:
                original, result, received_at, processed_at, failure_details = item[:5]
                usage_attempts = item[5] if len(item) > 5 else []
                db.execute(
                    "INSERT INTO updates (batch_id, original, extraction, submitted_at, received_at, processed_at, failure_details, usage_details) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (batch_id, original, result.model_dump_json() if result else None,
                     result.timestamp if result else None, received_at, processed_at,
                     json.dumps(failure_details) if failure_details else None,
                     json.dumps(usage_attempts, separators=(",", ":"))),
                )
        return self.get(batch_id)

    def get(self, batch_id: str) -> Batch | None:
        with self.connection() as db:
            batch = db.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
            if batch is None:
                return None
            rows = db.execute(
                "SELECT * FROM updates WHERE batch_id = ? ORDER BY id", (batch_id,)
            ).fetchall()
            correction_rows = db.execute(
                "SELECT c.* FROM manual_corrections c JOIN updates u ON u.id = c.update_id "
                "WHERE u.batch_id = ? ORDER BY c.id", (batch_id,)
            ).fetchall()
        corrections_by_update: dict[int, list[ManualCorrection]] = {}
        for correction in correction_rows:
            corrections_by_update.setdefault(correction["update_id"], []).append(ManualCorrection(
                id=correction["id"], update_id=correction["update_id"],
                extraction=Extraction.model_validate_json(correction["extraction"]),
                corrected_at=correction["corrected_at"], reviewer=correction["reviewer"],
                attribution=correction["attribution"], authenticated=False,
            ))
        parsed_rows = []
        for row in rows:
            stored_result = Extraction.model_validate_json(row["extraction"]) if row["extraction"] else None
            failure_details = json.loads(row["failure_details"]) if row["failure_details"] else None
            raw_response = (failure_details.get("raw_model_response")
                            if failure_details and failure_details.get("category") == "status_normalized" else None)
            ai_result = Extraction.model_validate_json(raw_response) if raw_response else stored_result
            corrections = corrections_by_update.get(row["id"], [])
            result = corrections[-1].extraction if corrections else stored_result
            client = result.client if result else None
            display_client = "Corvale" if client and client.casefold() in {"corvale", "corvale billing"} else client
            parsed_rows.append(Row(
                id=row["id"], original=row["original"], extraction=result, ai_extraction=ai_result,
                submitted_at=row["submitted_at"] if row["submitted_at"] is not None else (result.timestamp if result else None),
                received_at=row["received_at"], processed_at=row["processed_at"],
                display_client=display_client,
                failure_details=failure_details,
                manual_corrections=corrections,
                extraction_source="manual" if corrections else ("ai" if ai_result else "needs_review"),
                needs_review=result is None,
            ))
        usage_attempts = []
        for row in rows:
            if row["usage_details"]:
                usage_attempts.extend(json.loads(row["usage_details"]))
        usage = BatchUsage(**summarize_usage(usage_attempts))
        return Batch(id=batch["id"], created_at=batch["created_at"], rows=parsed_rows, usage=usage)

    def add_manual_correction(self, update_id: int, extraction: Extraction, reviewer: str) -> ManualCorrection | None:
        corrected_at = datetime.now(timezone.utc).isoformat()
        with self.connection() as db:
            row = db.execute("SELECT submitted_at, extraction FROM updates WHERE id = ?", (update_id,)).fetchone()
            if row is None:
                return None
            submitted_at = row["submitted_at"]
            if submitted_at is None and row["extraction"]:
                submitted_at = Extraction.model_validate_json(row["extraction"]).timestamp
            if extraction.timestamp != submitted_at:
                raise ValueError("Contractor submission timestamp cannot be changed by a manual correction.")
            cursor = db.execute(
                "INSERT INTO manual_corrections (update_id, extraction, corrected_at, reviewer, attribution) "
                "VALUES (?, ?, ?, ?, 'unauthenticated_local')",
                (update_id, extraction.model_dump_json(), corrected_at, reviewer),
            )
            correction_id = cursor.lastrowid
        return ManualCorrection(
            id=correction_id, update_id=update_id, extraction=extraction,
            corrected_at=corrected_at, reviewer=reviewer,
        )

    def list_batches(self) -> list[BatchInfo]:
        with self.connection() as db:
            rows = db.execute("""
                SELECT b.id, b.created_at, COUNT(u.id) AS count
                FROM batches b LEFT JOIN updates u ON u.batch_id = b.id
                GROUP BY b.id ORDER BY b.created_at DESC
            """).fetchall()
        results = []
        for row in rows:
            with self.connection() as db:
                usage_rows = db.execute(
                    "SELECT usage_details FROM updates WHERE batch_id = ? ORDER BY id", (row["id"],)
                ).fetchall()
            attempts = []
            for usage_row in usage_rows:
                if usage_row["usage_details"]:
                    attempts.extend(json.loads(usage_row["usage_details"]))
            results.append(BatchInfo(
                id=row["id"], created_at=row["created_at"], count=row["count"],
                usage=BatchUsage(**summarize_usage(attempts)),
            ))
        return results

    def health_check(self) -> None:
        with self.connection() as db:
            db.execute("SELECT 1").fetchone()


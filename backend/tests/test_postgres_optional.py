"""Run against a disposable PostgreSQL database by setting EOD_TEST_POSTGRES_URL."""

import os

import pytest

from app.postgres_database import PostgresDatabase
from app.schemas import Extraction, Status

URL = os.getenv("EOD_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="No disposable PostgreSQL test URL configured")


def test_postgres_round_trip_migrations_and_append_only_history():
    db = PostgresDatabase(URL, initialize=True)
    db.migrate()  # the migration must be safe to apply more than once
    extraction = Extraction(contractor="PG Test", client="Test Client", hours=2,
                            tasks=["persisted task"], status=Status.blocked,
                            blockers=["persisted blocker"], timestamp=None)
    batch = db.save([("original source text", extraction, "2026-01-01T00:00:00+00:00",
                      "2026-01-01T00:00:01+00:00", None, [])])
    row = batch.rows[0]
    correction = db.add_manual_correction(row.id, extraction.model_copy(update={"hours": 3}), "local reviewer")
    assert correction is not None
    assert db.get(batch.id).rows[0].original == "original source text"
    assert db.get(batch.id).rows[0].extraction.hours == 3
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM manual_corrections WHERE update_id=%s", (row.id,)).fetchone()["n"] == 1
        with pytest.raises(Exception):
            conn.execute("DELETE FROM manual_corrections WHERE update_id=%s", (row.id,))
        with pytest.raises(Exception):
            conn.execute(
                "INSERT INTO manual_corrections (update_id,extraction,corrected_at,reviewer,attribution) "
                "VALUES (%s,%s,%s,%s,'unauthenticated_local')",
                (9_999_999_999, extraction.model_dump_json(), "2026-01-01T00:00:00+00:00", "reviewer"),
            )

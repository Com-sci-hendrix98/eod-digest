"""MOCK EXTRACTION — NOT LIVE AI.

End-to-end route and persistence check for the six official assessment samples.
The deterministic extractor below is test-only and never calls OpenAI.
"""

from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import Database
from app.main import create_app
from app.schemas import Extraction
from official_sample_fixtures import MOCK_RESULTS, OFFICIAL_UPDATES


class DeterministicMockExtractor:
    """Exact-input fixture mapping; production extraction is not used."""

    def __init__(self):
        self.calls: list[str] = []

    def extract(self, original: str) -> Extraction:
        self.calls.append(original)
        return MOCK_RESULTS[original].model_copy(deep=True)


def test_six_official_updates_mock_e2e_through_api(tmp_path: Path):
    print("MOCK EXTRACTION — NOT LIVE AI")
    mock = DeterministicMockExtractor()
    # This database is isolated under pytest's temporary directory.
    client = TestClient(create_app(Database(str(tmp_path / "mock-e2e.sqlite3")), mock))

    response = client.post("/api/batches", json={"text": "\n\n".join(OFFICIAL_UPDATES)})
    assert response.status_code == 201
    submitted = response.json()
    assert len(submitted["rows"]) == 6
    assert [row["original"] for row in submitted["rows"]] == OFFICIAL_UPDATES
    assert mock.calls == OFFICIAL_UPDATES

    created_at = datetime.fromisoformat(submitted["created_at"])
    assert created_at.tzinfo is not None
    assert submitted["id"]

    rows = submitted["rows"]
    for source, row in zip(OFFICIAL_UPDATES, rows, strict=True):
        expected = MOCK_RESULTS[source]
        assert row["needs_review"] is False
        assert row["extraction"] == expected.model_dump(mode="json")
        assert row["extraction"]["timestamp"] is None
        assert row["submitted_at"] is None
        received_at = datetime.fromisoformat(row["received_at"])
        processed_at = datetime.fromisoformat(row["processed_at"])
        assert received_at.tzinfo is not None and received_at.utcoffset().total_seconds() == 0
        assert processed_at.tzinfo is not None and processed_at.utcoffset().total_seconds() == 0
        assert processed_at >= received_at

    assert [row["extraction"]["status"] for row in rows] == [
        "blocked", "on_track", "blocked", "absent", "on_track", "blocked",
    ]
    # Lerato's embedded instruction is treated as data: her report and status are
    # extracted while the other five fixture results remain as independently defined.
    lerato = rows[4]["extraction"]
    assert lerato["contractor"] == "Lerato"
    assert lerato["hours"] == 5.0
    assert lerato["tasks"] == ["Did scheduling"]
    assert lerato["status"] == "on_track"
    assert lerato["blockers"] == []
    assert rows[0]["extraction"]["status"] == "blocked"
    assert rows[0]["extraction"]["blockers"] == ["Waiting on CentralReach login reset"]
    assert rows[2]["extraction"]["status"] == "blocked"
    assert rows[5]["extraction"]["status"] == "blocked"
    # Raw extraction values and source texts remain intact; display grouping is normalized.
    assert rows[1]["extraction"]["client"] == "Corvale Billing"
    assert rows[5]["extraction"]["client"] == "Corvale"
    assert rows[1]["display_client"] == rows[5]["display_client"] == "Corvale"
    assert rows[1]["original"] == OFFICIAL_UPDATES[1]
    assert rows[5]["original"] == OFFICIAL_UPDATES[5]

    retrieved = client.get(f"/api/batches/{submitted['id']}")
    assert retrieved.status_code == 200
    assert retrieved.json() == submitted

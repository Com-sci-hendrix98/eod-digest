"""Deterministic API server used only by the committed Playwright browser suite."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.extraction import ExtractionService
from app.main import create_app
from app.schemas import Extraction
from official_sample_fixtures import MOCK_RESULTS


def _extraction(contractor: str, client: str, tasks: list[str], *, status: str = "on_track",
                blockers: list[str] | None = None, hours: float | None = None) -> Extraction:
    return Extraction.model_validate_json(json.dumps({
        "contractor": contractor,
        "client": client,
        "hours": hours,
        "tasks": tasks,
        "status": status,
        "blockers": blockers or [],
        "timestamp": None,
    }))


FIXTURES = {
    "Paste Alpha: finished intake calls.": _extraction(
        "Paste Alpha", "Paste Client", ["Finished intake calls"],
    ),
    "Paste Blocked: waiting for client access.": _extraction(
        "Paste Blocked", "Paste Client", [], status="blocked",
        blockers=["Waiting for client access"],
    ),
    "Upload Alpha: prepared payer appeals.": _extraction(
        "Upload Alpha", "Upload Client", ["Prepared payer appeals"],
    ),
    "Recurring peer update": _extraction(
        "Recurring Peer", "Review Client", ["Reviewed intake"], status="blocked",
        blockers=["Cross-batch: wait for Mercury access cycle 47"],
    ),
    "Manual target update": _extraction(
        "Manual Target", "Review Client", ["Original AI task"], status="blocked",
        blockers=["Waiting for one-time handoff"],
    ),
    "Status sample: worked 6 hours and still waiting on payer reply.": _extraction(
        "Status Sample", "Status Client", ["Completed intake"],
        blockers=["Still waiting on payer reply"], hours=6,
    ),
    "Status peer: worked 4 hours.": _extraction(
        "Status Peer", "Status Client", ["Reviewed file"], hours=4,
    ),
}
FAILURE_TEXT = "Browser failure: preserve this source and show failure details."


class FakeResponses:
    def create(self, **request):
        source = request["input"][1]["content"]
        if source == FAILURE_TEXT:
            output_text = '{"contractor":"broken deterministic response"'
        elif source in MOCK_RESULTS:
            output_text = MOCK_RESULTS[source].model_dump_json()
        elif source in FIXTURES:
            output_text = FIXTURES[source].model_dump_json()
        else:
            output_text = _extraction("Upload Alpha", "Upload Client", ["Prepared payer appeals"]).model_dump_json()
        return SimpleNamespace(
            output_text=output_text,
            model="eod-browser-mock-v1",
            usage=SimpleNamespace(
                input_tokens=10,
                output_tokens=20,
                total_tokens=30,
                input_tokens_details=SimpleNamespace(cached_tokens=0),
            ),
        )


class FakeClient:
    def __init__(self):
        self.responses = FakeResponses()


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolated deterministic EOD Digest browser-test backend")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    db_path = Path(os.environ["EOD_DATABASE"]).resolve()
    forbidden_db = Path(__file__).resolve().parents[1] / "eod.sqlite3"
    if db_path == forbidden_db.resolve():
        raise SystemExit("Refusing to use backend/eod.sqlite3 for browser tests.")

    app = create_app(extractor=ExtractionService(FakeClient(), attempts=1, sleep=lambda _: None))
    import uvicorn

    class PortReportingServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                listening_socket = self.servers[0].sockets[0]
                address = listening_socket.getsockname()
                print(f"MOCK_SERVER_PID={os.getpid()}", flush=True)
                print(f"MOCK_SERVER_PARENT_PID={os.getppid()}", flush=True)
                print(f"MOCK_SERVER_EXECUTABLE={Path(sys.executable).resolve()}", flush=True)
                print(f"MOCK_SERVER_SOCKET_FD={listening_socket.fileno()}", flush=True)
                print(f"MOCK_SERVER_SOCKET_ADDRESS={address!r}", flush=True)
                print(f"MOCK_SERVER_SOCKET_ACCEPTING={listening_socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)}", flush=True)
                print(f"MOCK_SERVER_SOCKET_OPEN={listening_socket.fileno() != -1}", flush=True)
                print(f"MOCK_SERVER_BOUND_PORT={address[1]}", flush=True)
                print(f"MOCK_SERVER_DATABASE_PATH={db_path}", flush=True)

    config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning", reload=False, workers=1)
    PortReportingServer(config).run()


if __name__ == "__main__":
    main()

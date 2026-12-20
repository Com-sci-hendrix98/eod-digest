"""Temporary UI smoke server: deterministic fake model and disposable SQLite only."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import Database
from app.extraction import ExtractionService
from app.main import create_app


SUCCESS_TEXT = "AI success: keep this original text unchanged."
FAILURE_TEXT = "AI failure: keep this original text unchanged."


class FakeResponses:
    def create(self, **request):
        source = request["input"][1]["content"]
        if source == SUCCESS_TEXT:
            output = {
                "contractor": "AI Contractor", "client": "Test Client", "hours": 4.0,
                "tasks": ["Initial task"], "status": "on_track", "blockers": [], "timestamp": None,
            }
        else:
            output = '{"contractor":"Broken mock extraction"'
        return SimpleNamespace(output_text=json.dumps(output) if isinstance(output, dict) else output)


class FakeClient:
    def __init__(self):
        self.responses = FakeResponses()


def main():
    parser = argparse.ArgumentParser(description="Run isolated deterministic manual-review test server.")
    parser.add_argument("--port", type=int, default=8011)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="eod-manual-review-mock-") as directory:
        database = Database(str(Path(directory) / "temporary.sqlite3"))
        app = create_app(database, ExtractionService(FakeClient(), attempts=1, sleep=lambda _: None))
        import uvicorn

        class PortReportingServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    listening_socket = self.servers[0].sockets[0]
                    socket_address = listening_socket.getsockname()
                    socket_open = listening_socket.fileno() != -1
                    socket_accepting = listening_socket.getsockopt(
                        socket.SOL_SOCKET, socket.SO_ACCEPTCONN,
                    )
                    print(f"MOCK_SERVER_PID={os.getpid()}", flush=True)
                    print(f"MOCK_SERVER_SOCKET_FD={listening_socket.fileno()}", flush=True)
                    print(f"MOCK_SERVER_SOCKET_ADDRESS={socket_address!r}", flush=True)
                    print(f"MOCK_SERVER_SOCKET_ACCEPTING={socket_accepting}", flush=True)
                    print(f"MOCK_SERVER_SOCKET_OPEN={socket_open}", flush=True)
                    print(f"MOCK_SERVER_BOUND_PORT={socket_address[1]}", flush=True)

        config = uvicorn.Config(
            app, host="127.0.0.1", port=args.port, log_level="warning", reload=False, workers=1,
        )
        PortReportingServer(config).run()


if __name__ == "__main__":
    main()

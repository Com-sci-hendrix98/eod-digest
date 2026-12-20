"""Post-browser checks against the isolated Playwright database."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path


def main() -> None:
    database_path = Path(sys.argv[1]).resolve()
    marker = sys.argv[2]
    forbidden = Path(__file__).resolve().parents[1] / "eod.sqlite3"
    if database_path == forbidden.resolve():
        raise SystemExit("Refusing to inspect backend/eod.sqlite3.")

    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.row_factory = sqlite3.Row
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    foreign_errors = len(connection.execute("PRAGMA foreign_key_check").fetchall())
    rows = connection.execute("SELECT id, extraction FROM updates WHERE original = ?", (marker,)).fetchall()
    if len(rows) != 1:
        raise AssertionError("Expected one isolated manual-review target row.")
    row = rows[0]
    original_ai = json.loads(row["extraction"])
    corrections = connection.execute(
        "SELECT id, extraction, reviewer FROM manual_corrections WHERE update_id = ? ORDER BY id", (row["id"],)
    ).fetchall()
    if len(corrections) != 2:
        raise AssertionError("Expected exactly two append-only corrections for the browser test row.")

    update_blocked = delete_blocked = False
    try:
        connection.execute("UPDATE manual_corrections SET reviewer = ? WHERE id = ?", ("invalid", corrections[0]["id"]))
    except sqlite3.IntegrityError as error:
        update_blocked = "append-only" in str(error)
    try:
        connection.execute("DELETE FROM manual_corrections WHERE id = ?", (corrections[0]["id"],))
    except sqlite3.IntegrityError as error:
        delete_blocked = "append-only" in str(error)
    connection.rollback()

    first = json.loads(corrections[0]["extraction"])
    second = json.loads(corrections[1]["extraction"])
    result = {
        "integrity": integrity,
        "foreign_key_errors": foreign_errors,
        "matching_updates": len(rows),
        "correction_count": len(corrections),
        "correction_update_blocked": update_blocked,
        "correction_delete_blocked": delete_blocked,
        "original_ai_preserved": original_ai["tasks"] == ["Original AI task"],
        "latest_is_second": (
            first["tasks"] == ["First correction task"]
            and second["tasks"] == ["Second correction task"]
            and corrections[0]["reviewer"] == "Browser reviewer one (unauthenticated)"
            and corrections[1]["reviewer"] == "Browser reviewer two (unauthenticated)"
        ),
    }
    connection.close()
    if result["integrity"] != "ok" or result["foreign_key_errors"] != 0 or not all(
        result[key] for key in (
            "correction_update_blocked", "correction_delete_blocked", "original_ai_preserved", "latest_is_second",
        )
    ):
        raise AssertionError("One or more read-only SQLite checks failed.")
    print(json.dumps(result))


if __name__ == "__main__":
    main()

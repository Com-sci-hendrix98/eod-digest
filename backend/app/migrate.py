"""Explicit, idempotent migration command for a selected disposable/managed DB."""

import os

from dotenv import load_dotenv

load_dotenv()


def main() -> None:
    url = os.getenv("EOD_DATABASE_URL", "")
    if not url.startswith(("postgres://", "postgresql://")):
        raise SystemExit("Set EOD_DATABASE_URL to the intended PostgreSQL database; this command will not select SQLite implicitly.")
    from .postgres_database import PostgresDatabase

    PostgresDatabase(url, initialize=True)
    print("PostgreSQL migrations applied.")


if __name__ == "__main__":
    main()

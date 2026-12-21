"""Explicit, idempotent migration command for a selected disposable/managed DB."""

import os

from dotenv import load_dotenv

load_dotenv()


def main() -> None:
    url = os.getenv("EOD_MIGRATION_DATABASE_URL", "")
    if not url.startswith(("postgres://", "postgresql://")):
        raise SystemExit("Set EOD_MIGRATION_DATABASE_URL to the intended PostgreSQL database; SQLite is never selected implicitly.")
    from .postgres_database import PostgresDatabase

    try:
        PostgresDatabase(url, ca_file=os.getenv("EOD_DATABASE_CA_FILE"), initialize=True)
    except Exception:
        raise SystemExit("PostgreSQL migration failed; connection and database details were redacted.") from None
    print("PostgreSQL migrations applied.")


if __name__ == "__main__":
    main()

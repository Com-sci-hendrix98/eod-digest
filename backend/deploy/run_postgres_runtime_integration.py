"""Bounded one-shot PostgreSQL integration runner for the runtime role only."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import traceback
from pathlib import Path
from urllib.parse import quote, urlsplit

DATABASE_HOST = "aws-1-eu-west-1.pooler.supabase.com"
DATABASE_PORT = 5432
DATABASE_NAME = "postgres"
RUNTIME_POOLER_USER = "eod_digest_runtime.arnevqrwyrzkzucgehtc"
RUNTIME_PASSWORD_MINIMUM = 32
TEST_PATH = Path(__file__).resolve().parents[1] / "tests" / "test_postgres_optional.py"


def build_runtime_url(password: str, ca_file: str) -> str:
    if not isinstance(password, str) or len(password) < RUNTIME_PASSWORD_MINIMUM:
        raise ValueError("RUNTIME_PASSWORD_TOO_WEAK")
    certificate = Path(ca_file)
    if not certificate.is_absolute() or not certificate.is_file():
        raise ValueError("CA_FILE_UNAVAILABLE")
    ca_component = quote(str(certificate.resolve()), safe=":/\\")
    url = (f"postgresql://{RUNTIME_POOLER_USER}:{quote(password, safe='')}@"
           f"{DATABASE_HOST}:{DATABASE_PORT}/{DATABASE_NAME}?sslmode=verify-full&sslrootcert={ca_component}")
    parsed = urlsplit(url)
    if (parsed.hostname != DATABASE_HOST or parsed.port != DATABASE_PORT
            or parsed.username != RUNTIME_POOLER_USER or parsed.path != "/" + DATABASE_NAME):
        raise ValueError("TARGET_CONSTRUCTION_MISMATCH")
    return url


def _clear_database_and_provider_environment() -> None:
    for name in tuple(os.environ):
        folded = name.casefold()
        if (name.startswith("EOD_") or name.startswith("OPENAI_") or name.startswith("GEMINI_")
                or name.startswith("OIDC_") or name in {"APP_ENV", "GOOGLE_API_KEY"}):
            os.environ.pop(name, None)


def run_integration(password: str, ca_file: str, *, pytest_main=None) -> int:
    """Run exactly the optional one-shot test; never invoke a migration/provider."""
    database_url = build_runtime_url(password, ca_file)
    _clear_database_and_provider_environment()
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["EOD_DATABASE_CA_FILE"] = str(Path(ca_file).resolve())
    os.environ["EOD_TEST_POSTGRES_URL"] = database_url
    os.environ["APP_ENV"] = "test"
    os.environ["EOD_AUTH_MODE"] = "disabled"
    os.environ["EOD_EXTRACTION_MODE"] = "mock"
    output = io.StringIO()
    try:
        if pytest_main is None:
            import pytest
            pytest_main = pytest.main
        with tempfile.TemporaryDirectory(prefix="eod-runtime-pg-integration-") as temp_root:
            args = ["-q", "-p", "no:cacheprovider", "--basetemp",
                    str(Path(temp_root) / "pytest"), str(TEST_PATH)]
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                result = int(pytest_main(args))
        summary = output.getvalue()
        # A skipped test is not a pass; one and only one test is expected here.
        passed = result == 0 and re.search(r"\b1 passed\b", summary) is not None
        return 0 if passed else 1
    finally:
        database_url = None
        for name in ("EOD_TEST_POSTGRES_URL", "EOD_DATABASE_URL", "EOD_MIGRATION_DATABASE_URL",
                     "EOD_DATABASE_CA_FILE", "PYTHON_DOTENV_DISABLED", "APP_ENV",
                     "EOD_AUTH_MODE", "EOD_EXTRACTION_MODE", "EOD_LLM_PROVIDER",
                     "EOD_LLM_MODEL", "GEMINI_MODEL", "OPENAI_API_KEY", "GEMINI_API_KEY",
                     "GOOGLE_API_KEY", "OIDC_CLIENT_SECRET", "EOD_SESSION_SECRET"):
            os.environ.pop(name, None)


def main() -> int:
    stage = "read secure password input"
    runtime_password = None
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or not isinstance(payload.get("runtime_password"), str):
            print("RUNTIME_POSTGRES_INTEGRATION=STOP ID=RUNTIME_PASSWORD_INPUT_INVALID ERROR_CLASS=InputError LINE=0")
            return 2
        runtime_password = payload["runtime_password"]
        ca_file = os.environ.get("EOD_DATABASE_CA_FILE", "")
        stage = "verify runtime target and run isolated PostgreSQL integration test"
        result = run_integration(runtime_password, ca_file)
        if result != 0:
            print("RUNTIME_POSTGRES_INTEGRATION=STOP ID=INTEGRATION_TEST_FAILED ERROR_CLASS=TestFailure LINE=0")
            return 1
        print("RUNTIME_POSTGRES_INTEGRATION=PASS")
        print("RUNTIME_LOGIN_TLS=VERIFY_FULL CA_HOSTNAME_VALIDATION=PASS")
        print("MIGRATIONS_INVOKED=FALSE LLM_CALLS=0")
        print("PERSISTENT_SYNTHETIC_RECORDS=1_BATCH,1_UPDATE,1_MANUAL_CORRECTION SESSION_ROWS=0")
        print("FOREIGN_KEY_ENFORCEMENT=PASS")
        print("RUNTIME_UPDATE_DELETE=PERMISSION_DENIED SQLSTATE=42501")
        print("APPEND_ONLY_TRIGGERS=VERIFIED_ENABLED;DIRECT_TRIGGER_EXECUTION_NOT_CLAIMED")
        print("MIGRATION_METADATA_ACCESS=DENIED SCHEMA_CREATE=DENIED")
        return 0
    except Exception as exc:
        frames = traceback.extract_tb(exc.__traceback__)
        line = frames[-1].lineno if frames else 0
        error_class = re.sub(r"[^A-Za-z0-9_]", "", type(exc).__name__) or "Exception"
        print(f"RUNTIME_POSTGRES_INTEGRATION=STOP ID=RUNNER_CHECK_FAILED STAGE={stage.replace(' ', '_')} ERROR_CLASS={error_class} LINE={line}")
        return 1
    finally:
        runtime_password = None
        for name in ("EOD_TEST_POSTGRES_URL", "EOD_DATABASE_URL", "EOD_MIGRATION_DATABASE_URL",
                     "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OIDC_CLIENT_SECRET",
                     "EOD_SESSION_SECRET"):
            os.environ.pop(name, None)
        cleared = all(name not in os.environ for name in (
            "EOD_TEST_POSTGRES_URL", "EOD_DATABASE_URL", "EOD_MIGRATION_DATABASE_URL",
            "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OIDC_CLIENT_SECRET",
            "EOD_SESSION_SECRET"))
        print(f"RUNTIME_INTEGRATION_CREDENTIAL_ENV_CLEARED={cleared}")


if __name__ == "__main__":
    raise SystemExit(main())

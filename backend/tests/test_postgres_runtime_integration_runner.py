from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
sys.path.insert(0, str(DEPLOY))
import run_postgres_runtime_integration as integration_runner  # noqa: E402


def test_runtime_url_builder_uses_exact_target_verified_tls_and_encodes_password(tmp_path):
    ca = tmp_path / "supabase root ca.crt"
    ca.write_text("offline CA fixture", encoding="ascii")
    password = "synthetic /?#: password " + ("x" * 32)
    url = integration_runner.build_runtime_url(password, str(ca))
    parsed = urlsplit(url)
    assert parsed.scheme == "postgresql"
    assert parsed.hostname == "aws-1-eu-west-1.pooler.supabase.com"
    assert parsed.port == 5432 and parsed.path == "/postgres"
    assert parsed.username == "eod_digest_runtime.arnevqrwyrzkzucgehtc"
    assert unquote(parsed.password) == password
    assert password not in url
    assert "sslmode=verify-full" in parsed.query
    assert "sslrootcert=" in parsed.query


def test_runner_clears_inherited_credentials_and_ephemeral_url_on_success(monkeypatch, tmp_path):
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("offline CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))
    monkeypatch.setenv("EOD_TEST_POSTGRES_URL", "stale synthetic url")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key-must-not-survive")
    seen = {}

    def fake_pytest(args):
        seen["args"] = args
        seen["url"] = os.environ["EOD_TEST_POSTGRES_URL"]
        seen["dotenv"] = os.environ["PYTHON_DOTENV_DISABLED"]
        seen["llm_vars_absent"] = "OPENAI_API_KEY" not in os.environ and "GEMINI_API_KEY" not in os.environ
        print("1 passed in 0.01s")
        return 0

    assert integration_runner.run_integration("synthetic runtime passphrase" * 2, str(ca), pytest_main=fake_pytest) == 0
    parsed = urlsplit(seen["url"])
    assert parsed.username == "eod_digest_runtime.arnevqrwyrzkzucgehtc"
    assert seen["dotenv"] == "1" and seen["llm_vars_absent"] is True
    assert "--basetemp" in seen["args"]
    assert "EOD_TEST_POSTGRES_URL" not in os.environ
    assert "OPENAI_API_KEY" not in os.environ


def test_runner_rejects_skipped_or_failed_test_and_cleans_environment(monkeypatch, tmp_path):
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("offline CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))
    assert integration_runner.run_integration("synthetic runtime passphrase" * 2, str(ca),
                                               pytest_main=lambda _args: 1) == 1
    assert "EOD_TEST_POSTGRES_URL" not in os.environ
    assert "EOD_DATABASE_CA_FILE" not in os.environ


def test_optional_live_test_is_runtime_only_bounded_and_retains_one_correction():
    source = (Path(__file__).resolve().parent / "test_postgres_optional.py").read_text(encoding="utf-8")
    assert "initialize=False" in source
    assert "_verify_runtime_login(db)" in source
    assert 'client.post("/api/batches"' in source
    assert "client.post(f\"/api/updates/{update_id}/corrections\"" in source
    assert "assert _counts(db) == {\"batches\": 0, \"updates\": 0, \"manual_corrections\": 0, \"eod_sessions\": 0}" in source
    assert "assert _counts(db) == {\"batches\": 1, \"updates\": 1, \"manual_corrections\": 1, \"eod_sessions\": 0}" in source
    assert "def migration_must_not_run" in source
    assert source.count("DELETE FROM public.manual_corrections") == 1
    assert "with pytest.raises(InsufficientPrivilege) as delete_denied" in source
    assert "SyntheticExtractor" in source
    assert "MIGRATIONS_INVOKED=FALSE LLM_CALLS=0" in (DEPLOY / "run_postgres_runtime_integration.py").read_text(encoding="utf-8")


def test_powershell_runtime_integration_runner_offline_gate():
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell 5.1 is unavailable")
    runner = DEPLOY / "run_postgres_runtime_integration.ps1"
    command = ("$source=Get-Content -LiteralPath '" + str(runner) + "' -Raw; & "
               "([scriptblock]::Create($source)) -OfflineTest")
    result = subprocess.run([powershell, "-NoProfile", "-Command", command],
                            text=True, capture_output=True, timeout=20, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "POWERSHELL_RUNTIME_INTEGRATION_GATE=PASS CASES=3 LIVE_CALLS=0" in result.stdout

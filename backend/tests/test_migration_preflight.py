"""Offline tests for the persistent PostgreSQL migration verifier/tooling."""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
VERIFIER_PATH = ROOT / "backend" / "deploy" / "verify_postgres_migration.py"
PS_PATH = ROOT / "backend" / "deploy" / "run_postgres_migration.ps1"
spec = importlib.util.spec_from_file_location("verify_postgres_migration", VERIFIER_PATH)
verify = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(verify)


class Cursor:
    def __init__(self, db, sql):
        self.db, self.sql = db, sql

    def fetchone(self):
        s = self.sql
        if "current_database()" in s: return {"database": self.db.database, "role": self.db.role}
        if "pg_stat_ssl" in s: return {"ssl": self.db.upstream_tls}
        if "pg_catalog.pg_class AS rel" in s: return {"n": self.db.public_object_count}
        if "pg_get_functiondef" in s: return {"language": "plpgsql", "definition": "RAISE EXCEPTION 'manual_corrections is append-only'" if self.db.defect != "function" else "bad"}
        if "pg_get_serial_sequence" in s: return {"updates_seq": "wrong" if self.db.defect == "sequence_owner" else "public.updates_id_seq", "corrections_seq": "public.manual_corrections_id_seq"}
        if "eod_reject_correction_mutation" in s: return {"n": 0}
        if "count(*)" in s: return {"n": 1 if self.db.defect == "data" else 0}
        raise AssertionError("unhandled fetchone query")

    def fetchall(self):
        s = self.sql
        if "pg_tables" in s: return [{"name": x} for x in verify.TABLES - ({"batches"} if self.db.defect == "table" else set())]
        if "c.relname AS name" in s: return list(self.db.inventory_relations)
        if "p.proname AS name" in s: return list(self.db.inventory_functions)
        if "con.conname AS name" in s and "JOIN pg_class c ON c.oid=con.conrelid" in s: return list(self.db.inventory_constraints)
        if "t.tgname AS name" in s and "FROM pg_trigger t" in s: return list(self.db.inventory_triggers)
        if "pg_sequences" in s: return [{"name": x} for x in verify.SEQUENCES - ({"updates_id_seq"} if self.db.defect == "sequence" else set())]
        if "pg_indexes" in s:
            return [{"name": x, "table_name": "updates" if x == "updates_batch" else x.split("_pkey")[0],
                     "definition": ("CREATE INDEX updates_batch ON public.updates USING btree (wrong)" if self.db.defect == "indexdef" else "CREATE INDEX updates_batch ON public.updates USING btree (batch_id)") if x == "updates_batch" else "CREATE UNIQUE INDEX " + x + " ON public." + x.split("_pkey")[0] + " USING btree (id)"}
                    for x in verify.INDEXES - ({"updates_batch"} if self.db.defect == "index" else set())]
        if "pg_constraint" in s and "JOIN pg_class c ON c.oid=con.conrelid" not in s:
            constraints = dict(verify.CONSTRAINTS)
            if self.db.defect == "constraint": constraints.pop("updates_batch_id_fkey")
            definitions = {"updates_batch_id_fkey": "FOREIGN KEY (batch_id) REFERENCES wrong(id)" if self.db.defect == "constraintdef" else "FOREIGN KEY (batch_id) REFERENCES batches(id)",
                           "manual_corrections_update_id_fkey": "FOREIGN KEY (update_id) REFERENCES updates(id)",
                           "manual_corrections_attribution_check": "CHECK (attribution = 'unauthenticated_local')"}
            return [{"name": k, "kind": v, "definition": definitions.get(k, "PRIMARY KEY (id)")} for k, v in constraints.items()]
        if "information_schema.columns" in s:
            return [{"table_name": t, "column_name": c, "data_type": dt, "is_nullable": nullable}
                    for t, cols in verify.REQUIRED_COLUMNS.items() for c, (dt, nullable) in cols.items()
                    if not (self.db.defect == "column" and t == "updates" and c == "original")]
        if "pg_catalog.pg_trigger AS t" in s:
            triggers = [{"name": "manual_corrections_no_update", "enabled": "O", "definition": "CREATE TRIGGER manual_corrections_no_update BEFORE UPDATE ON public.manual_corrections"},
                        {"name": "manual_corrections_no_delete", "enabled": "O", "definition": "CREATE TRIGGER manual_corrections_no_delete BEFORE DELETE ON public.manual_corrections"}]
            if self.db.defect == "triggerdef": triggers[0]["definition"] = "CREATE TRIGGER wrong AFTER INSERT"
            return triggers[:1] if self.db.defect == "trigger" else triggers
        if "eod_schema_migrations" in s and "version" in s: return [{"version": "wrong" if self.db.defect == "version" else verify.MIGRATION_VERSION, "applied_at_utc": "2026-12-21T00:00:00.000000Z"}]
        raise AssertionError("unhandled fetchall query")


class FakeConnection:
    def __init__(self, db): self.db, self.pgconn = db, SimpleNamespace(ssl_in_use=db.client_tls)
    def __enter__(self): return self
    def __exit__(self, *_): return False
    def execute(self, sql, params=None):
        self.db.statements.append(sql)
        if self.db.fail_sql and self.db.fail_sql in sql:
            error_type = self.db.fail_type or RuntimeError
            raise error_type("SENTINEL_SQL_DETAILS")
        return Cursor(self.db, sql)


class FakeDatabase:
    def __init__(self, *, client_tls=True, upstream_tls=True, public_object_count=0, defect=None):
        self.client_tls, self.upstream_tls, self.public_object_count = client_tls, upstream_tls, public_object_count
        self.defect = defect
        self.statements = []
        self.fail_sql = None
        self.fail_type = None
        self.inventory_relations = []
        self.inventory_functions = []
        self.inventory_constraints = []
        self.inventory_triggers = []
        self.database, self.role = ("wrong", "postgres") if defect == "identity" else ("postgres", "wrong" if defect == "role" else "postgres")
        self.url = "postgresql://postgres.arnevqrwyrzkzucgehtc:offline@aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert=" + os.environ["EOD_DATABASE_CA_FILE"]
    def connection(self): return FakeConnection(self)


class MigrationVerifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="eod-migration-test-")
        self.ca = Path(self.tmp.name) / "supabase-ca-test.crt"
        self.ca.write_text("OFFLINE TEST FIXTURE; NEVER USED FOR TLS", encoding="ascii")
        self.env = patch.dict(os.environ, {"EOD_MIGRATION_DATABASE_URL": "mock-url", "EOD_DATABASE_CA_FILE": str(self.ca)}, clear=False)
        self.env.start()
        psycopg = ModuleType("psycopg"); conninfo = ModuleType("psycopg.conninfo")
        conninfo.conninfo_to_dict = lambda _: {"sslmode": "verify-full", "sslrootcert": str(self.ca)}
        self.modules = patch.dict(sys.modules, {"psycopg": psycopg, "psycopg.conninfo": conninfo})
        self.modules.start()

    def tearDown(self):
        self.modules.stop(); self.env.stop(); self.tmp.cleanup()

    def test_successful_read_only_preflight_and_entrypoint(self):
        self.assertEqual(verify.preflight(FakeDatabase()), "PREFLIGHT=PASS_EMPTY_SCHEMA")
        with patch.object(verify, "_connection", return_value=FakeDatabase()), patch("builtins.print") as output:
            self.assertEqual(verify.main(["preflight"]), 0)
            self.assertIn("PREFLIGHT=PASS_EMPTY_SCHEMA", output.call_args.args[0])

    def test_failed_security_checks_reject_before_empty_schema(self):
        for db, failure in [(FakeDatabase(client_tls=False), "CLIENT_TLS_NOT_ACTIVE"),
                            (FakeDatabase(upstream_tls=False), "UPSTREAM_TLS_NOT_ACTIVE"),
                            (FakeDatabase(public_object_count=1), "SCHEMA_NOT_EMPTY")]:
            with self.subTest(failure=failure), self.assertRaises(verify.CheckFailure) as error:
                verify.preflight(db)
            self.assertEqual(error.exception.code, failure)

    def test_target_and_identity_mismatches_are_rejected(self):
        wrong_target = FakeDatabase()
        wrong_target.url = wrong_target.url.replace("aws-1-eu-west-1", "wrong-host")
        for db, failure in ((wrong_target, "TARGET_MISMATCH"),
                            (FakeDatabase(defect="identity"), "DATABASE_IDENTITY_MISMATCH"),
                            (FakeDatabase(defect="role"), "DATABASE_IDENTITY_MISMATCH")):
            with self.subTest(failure=failure), self.assertRaises(verify.CheckFailure) as error:
                verify.preflight(db)
            self.assertEqual(error.exception.code, failure)

    def test_schema_inventory_classifies_empty_partial_and_unexpected_without_records(self):
        empty_db = FakeDatabase()
        empty = verify.schema_inventory(empty_db)
        self.assertEqual(empty["classification"], "EMPTY_SCHEMA")
        self.assertEqual(empty["preflight_blocking_objects"], [])
        self.assertEqual(set(empty["known_application_table_row_counts"].values()), {None})
        self.assertTrue(any(sql == "BEGIN READ ONLY" for sql in empty_db.statements))
        self.assertTrue(all(not sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP")) for sql in empty_db.statements))

        partial_db = FakeDatabase()
        partial_db.inventory_relations = [{"name": "batches", "kind": "r", "persistence": "p"}]
        partial = verify.schema_inventory(partial_db)
        self.assertEqual(partial["classification"], "PARTIALLY_MIGRATED_APPLICATION_SCHEMA")
        self.assertEqual(partial["known_application_table_row_counts"]["batches"], 0)

        unexpected_db = FakeDatabase()
        unexpected_db.inventory_relations = [{"name": "customer_data", "kind": "r", "persistence": "p"}]
        unexpected = verify.schema_inventory(unexpected_db)
        self.assertEqual(unexpected["classification"], "UNRELATED_OR_UNEXPECTED_SCHEMA_OBJECTS")
        self.assertEqual(unexpected["preflight_blocking_objects"], [{"name": "customer_data", "kind": "r"}])

        routine_db = FakeDatabase()
        routine_db.inventory_functions = [{"name": "custom_proc", "kind": "p", "language": "plpgsql"}]
        routine_inventory = verify.schema_inventory(routine_db)
        self.assertEqual(routine_inventory["preflight_blocking_objects"], [{"name": "custom_proc", "kind": "routine:p"}])

    def test_schema_inventory_recognizes_complete_schema_and_runs_read_only_postcheck(self):
        db = FakeDatabase()
        kinds = {name: "r" for name in verify.TABLES}
        kinds.update({name: "S" for name in verify.SEQUENCES})
        kinds.update({name: "i" for name in verify.INDEXES})
        db.inventory_relations = [{"name": name, "kind": kind, "persistence": "p"} for name, kind in kinds.items()]
        db.inventory_functions = [{"name": "eod_reject_correction_mutation", "kind": "f", "language": "plpgsql"}]
        db.inventory_constraints = [{"name": name, "kind": kind, "table_name": "updates", "definition": "definition"}
                                    for name, kind in verify.CONSTRAINTS.items()]
        db.inventory_triggers = [{"name": name, "table_name": "manual_corrections", "enabled": "O", "definition": "trigger"}
                                 for name in verify.TRIGGERS]
        inventory = verify.schema_inventory(db)
        self.assertEqual(inventory["classification"], "FULLY_MIGRATED_APPLICATION_SCHEMA")
        self.assertEqual(inventory["post_migration_verification"]["marker"], "POST_MIGRATION_SCHEMA=PASS")
        self.assertRegex(inventory["post_migration_verification"]["fingerprint"], r"^[0-9a-f]{64}$")
        self.assertRegex(inventory["post_migration_verification"]["migration_metadata_sha256"], r"^[0-9a-f]{64}$")

    def test_inventory_query_failure_has_unique_sanitized_identifier(self):
        db = FakeDatabase()
        db.fail_sql = "pg_get_constraintdef(con.oid)"
        db.fail_type = type("AmbiguousColumn", (Exception,), {})
        captured = StringIO()
        with redirect_stdout(captured):
            result = verify.run("inventory", db_factory=lambda *_: db)
        self.assertEqual(result, 1)
        output = captured.getvalue()
        self.assertIn("ID=INVENTORY_Q03_CONSTRAINTS_QUERY_FAILED", output)
        self.assertIn("ERROR_CLASS=AmbiguousColumn", output)
        self.assertNotIn("SENTINEL_SQL_DETAILS", output)

    def test_post_migration_constraint_query_has_its_own_failure_identifier(self):
        db = FakeDatabase()
        db.fail_sql = "pg_catalog.pg_get_constraintdef(con.oid)"
        db.fail_type = type("AmbiguousColumn", (Exception,), {})
        with self.assertRaises(verify.CheckFailure) as error:
            verify.post_migration(db)
        self.assertEqual(error.exception.code, "POST_Q04_CONSTRAINTS_QUERY_FAILED")
        self.assertEqual(error.exception.original_class, "AmbiguousColumn")

    def test_adapter_is_constructed_without_initialization(self):
        calls = []
        with patch.dict(sys.modules, {"app.postgres_database": SimpleNamespace(PostgresDatabase=lambda *a, **k: calls.append((a, k)) or object())}):
            verify._connection("url", str(self.ca))
        self.assertFalse(calls[0][1]["initialize"])

    def test_actual_postgres_migration_runs_offline_against_recording_connection(self):
        import app.postgres_database as adapter
        statements = []
        class RecordingConnection:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def execute(self, sql, params=None): statements.append((sql, params)); return self
        psycopg = ModuleType("psycopg"); psycopg.connect = lambda *a, **k: RecordingConnection()
        rows = ModuleType("psycopg.rows"); rows.dict_row = object()
        with patch.dict(sys.modules, {"psycopg": psycopg, "psycopg.rows": rows}):
            db = adapter.PostgresDatabase(
                "postgresql://postgres.arnevqrwyrzkzucgehtc:offline@aws-1-eu-west-1.pooler.supabase.com:5432/postgres",
                ca_file=str(self.ca), initialize=False)
            self.assertEqual(statements, [])
            db.migrate()
        all_sql = "\n".join(sql for sql, _ in statements)
        self.assertIn("pg_advisory_xact_lock", all_sql)
        self.assertIn("CREATE TABLE IF NOT EXISTS manual_corrections", all_sql)
        self.assertIn("CREATE TRIGGER manual_corrections_no_update", all_sql)
        self.assertIn("CREATE TRIGGER manual_corrections_no_delete", all_sql)
        self.assertTrue(any(params == ("2026_12_initial_application_schema",) for _, params in statements))

    def test_post_schema_and_stable_fingerprint(self):
        marker1, fp1, counts1, meta1 = verify.post_migration(FakeDatabase())
        marker2, fp2, counts2, meta2 = verify.post_migration(FakeDatabase())
        self.assertEqual(marker1, "POST_MIGRATION_SCHEMA=PASS")
        self.assertEqual((fp1, fp2), (fp2, fp1))
        self.assertEqual(counts1, {name: 0 for name in verify.APP_DATA_TABLES})
        self.assertEqual(counts2, counts1)
        self.assertEqual(meta1, meta2)
        self.assertRegex(fp1, r"^[0-9a-f]{64}$")

    def test_post_migration_rejects_each_schema_or_data_mismatch(self):
        expected = {"table": "TABLE_SET_MISMATCH", "sequence": "SEQUENCE_SET_MISMATCH",
                    "index": "INDEX_SET_MISMATCH", "constraint": "CONSTRAINT_SET_MISMATCH",
                    "trigger": "TRIGGER_SET_MISMATCH", "version": "MIGRATION_VERSION_MISMATCH",
                    "data": "APPLICATION_DATA_NOT_EMPTY", "column": "COLUMN_SCHEMA_MISMATCH",
                    "sequence_owner": "SEQUENCE_OWNERSHIP_MISMATCH", "indexdef": "INDEX_DEFINITION_MISMATCH",
                    "constraintdef": "CONSTRAINT_DEFINITION_MISMATCH", "triggerdef": "TRIGGER_DEFINITION_INVALID",
                    "function": "TRIGGER_FUNCTION_INVALID"}
        for defect, code in expected.items():
            with self.subTest(defect=defect), self.assertRaises(verify.CheckFailure) as error:
                verify.post_migration(FakeDatabase(defect=defect))
            self.assertEqual(error.exception.code, code)

    def test_actual_migration_cli_redacts_exception_output(self):
        import app.migrate as migration_cli
        fake = ModuleType("app.postgres_database")
        class ExplodingDatabase:
            def __init__(self, *args, **kwargs): raise RuntimeError("SENTINEL_PASSWORD_AND_URL")
        fake.PostgresDatabase = ExplodingDatabase
        with patch.dict(sys.modules, {"app.postgres_database": fake}), patch("builtins.print") as printed:
            with self.assertRaises(SystemExit) as error:
                with patch.dict(os.environ, {"EOD_MIGRATION_DATABASE_URL": "postgresql://nonsecret-placeholder"}):
                    migration_cli.main()
            self.assertNotIn("SENTINEL_PASSWORD_AND_URL", str(error.exception))
            self.assertEqual(printed.call_count, 0)

    def test_python_entrypoint_rejects_invalid_mode(self):
        with self.assertRaises(SystemExit) as error:
            verify.main(["wrong"])
        self.assertEqual(error.exception.code, 2)

    def test_python_failure_reports_safe_stage_id_class_line_and_exit(self):
        captured = StringIO()
        def fail_factory(*_): raise RuntimeError("SENTINEL_PASSWORD_AND_URL")
        with redirect_stdout(captured):
            result = verify.run("preflight", db_factory=fail_factory)
        self.assertEqual(result, 1)
        output = captured.getvalue()
        self.assertRegex(output, r"CHECK=FAIL STAGE=construct non-initializing adapter ID=CHECK_ERROR ERROR_CLASS=RuntimeError LINE=\d+")
        self.assertNotIn("SENTINEL_PASSWORD_AND_URL", output)

    @unittest.skipUnless(shutil.which("powershell.exe") or shutil.which("pwsh"), "PowerShell is unavailable")
    def test_exact_powershell_file_syntax_and_mock_orchestration(self):
        source = PS_PATH.read_text(encoding="utf-8-sig")
        self.assertLess(source.index("if ($PreflightOnly)"), source.index("$migrate = { & $python -m app.migrate"))
        self.assertLess(source.index("if ($SchemaInventoryOnly)"), source.index("$migrate = { & $python -m app.migrate"))
        inventory_branch = source[source.index("if ($SchemaInventoryOnly)"):source.index("if ($ExistingSchemaIdempotencyOnly)")]
        self.assertIn("$python $scriptPath inventory", inventory_branch)
        self.assertNotIn("app.migrate", inventory_branch)
        shell = shutil.which("powershell.exe") or shutil.which("pwsh")
        parse = subprocess.run([shell, "-NoProfile", "-Command", f"$e=$null; [System.Management.Automation.Language.Parser]::ParseFile('{PS_PATH}',[ref]$null,[ref]$e) | Out-Null; if($e.Count){{exit 1}}"], capture_output=True, text=True)
        self.assertEqual(parse.returncode, 0, parse.stderr)
        command = "$source=Get-Content -LiteralPath '" + str(PS_PATH) + "' -Raw; & ([scriptblock]::Create($source)) -OfflineTest"
        child_env = os.environ.copy()
        child_env.pop("EOD_MIGRATION_DATABASE_URL", None)
        test = subprocess.run([shell, "-NoProfile", "-Command", command], capture_output=True, text=True, env=child_env)
        self.assertEqual(test.returncode, 0, test.stdout + test.stderr)
        self.assertIn("POWERSHELL_ORCHESTRATION=PASS", test.stdout)
        self.assertIn("DIAGNOSTIC_ONLY=PASS MIGRATION_INVOKED=FALSE", test.stdout)
        self.assertIn("SCHEMA_INVENTORY_ONLY=PASS MIGRATION_INVOKED=FALSE", test.stdout)


if __name__ == "__main__":
    unittest.main()

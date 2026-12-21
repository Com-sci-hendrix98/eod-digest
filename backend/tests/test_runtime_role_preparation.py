from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
sys.path.insert(0, str(DEPLOY))
import verify_postgres_runtime_role as role_tool  # noqa: E402


class Cursor:
    def __init__(self, one=None, many=None):
        self.one = one
        self.many = many or []

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.many


class FakePgconn:
    ssl_in_use = True

    def __init__(self):
        self.password_change_calls = []

    def change_password(self, user, password):
        self.password_change_calls.append((user, password))


class FakePgError(Exception):
    def __init__(self, message_primary, sqlstate="P0001"):
        super().__init__("sensitive synthetic raw detail: password=SECRET url=postgresql://user:SECRET@host")
        self.diag = type("Diag", (), {"message_primary": message_primary, "sqlstate": sqlstate})()


class Connection:
    def __init__(self, *, role_exists=False, public_conflict=False, public_db_conflict=False,
                 public_object_conflict=False, table_overrides=None, membership=False,
                 ownership=False, database_overrides=None, schema_overrides=None,
                 sequence_overrides=None, inventory_role_exists=False, public_function_rows=None,
                 direct_database_privileges=None, public_database_rows=None, direct_function_rows=None,
                 fail_role_sql=False, fail_commit=False, fail_rollback=False,
                 ssl_in_use=True, identity_overrides=None, upstream_ssl=True):
        self.role_exists = role_exists
        self.public_conflict = public_conflict
        self.public_db_conflict = public_db_conflict
        self.public_object_conflict = public_object_conflict
        self.table_overrides = table_overrides or {}
        self.membership = membership
        self.ownership = ownership
        self.database_overrides = database_overrides or {}
        self.schema_overrides = schema_overrides or {}
        self.sequence_overrides = sequence_overrides or {}
        self.inventory_role_exists = inventory_role_exists
        self.public_function_rows = public_function_rows
        self.direct_database_privileges = direct_database_privileges or ["CONNECT"]
        self.public_database_rows = public_database_rows
        self.direct_function_rows = direct_function_rows or []
        self.fail_role_sql = fail_role_sql
        self.fail_commit = fail_commit
        self.fail_rollback = fail_rollback
        self.identity_overrides = identity_overrides or {}
        self.upstream_ssl = upstream_ssl
        self.executed = []
        self.commits = 0
        self.rollbacks = 0
        self.pgconn = FakePgconn()
        self.pgconn.ssl_in_use = ssl_in_use

    def execute(self, query, params=None, **kwargs):
        self.executed.append((query, params, kwargs))
        text = str(query)
        if "DO $role_setup$" in text and self.fail_role_sql:
            raise FakePgError(self.fail_role_sql)
        if text.strip() == "SHOW password_encryption":
            return Cursor({"password_encryption": "scram-sha-256"})
        if "current_database() AS database" in text:
            return Cursor({"database": "postgres", "role": "eod_digest_runtime",
                           "search_path": "pg_catalog, public, pg_temp", **self.identity_overrides})
        if "pg_stat_ssl" in text:
            return Cursor({"ssl": self.upstream_ssl})
        if "SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_roles" in text:
            return Cursor({"role_exists": self.role_exists})
        if "rolcanlogin AS can_login" in text:
            row = {"oid": 99, "name": "eod_digest_runtime", "can_login": True, "is_superuser": False,
                   "can_create_database": False, "can_create_role": False,
                   "can_replicate": False, "bypass_rls": False, "inherits": False,
                   "settings": ["search_path=pg_catalog, public, pg_temp"]}
            return Cursor(row, many=[row] if self.inventory_role_exists else [])
        if "pg_auth_members" in text:
            return Cursor(many=[{"granted_role": "unsafe_parent", "member_role": "eod_digest_runtime",
                                 "admin_option": False}] if self.membership else [])
        if "FROM (" in text and "object_kind" in text and "object_name" in text:
            return Cursor(many=[{"object_kind": "relation", "object_name": "public.batches"}] if self.ownership else [])
        if "has_database_privilege" in text:
            return Cursor({"can_connect": True, "can_create": False, "can_temp": True, **self.database_overrides})
        if "has_schema_privilege" in text:
            return Cursor({"can_use": True, "can_create": False, **self.schema_overrides})
        if "has_table_privilege" in text:
            table = params[1].split(".", 1)[1]
            allowed = self.table_overrides.get(table, role_tool.RUNTIME_TABLES[table])
            keys = ("can_select", "can_insert", "can_update", "can_delete", "can_truncate", "can_reference", "can_trigger")
            names = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
            return Cursor(dict(zip(keys, (name in allowed for name in names))))
        if "has_sequence_privilege" in text:
            sequence = params[1].split(".", 1)[1]
            allowed = self.sequence_overrides.get(sequence, role_tool.RUNTIME_SEQUENCES[sequence])
            names = ("USAGE", "SELECT", "UPDATE")
            return Cursor({"can_use": "USAGE" in allowed, "can_select": "SELECT" in allowed,
                           "can_update": "UPDATE" in allowed})
        if "pg_catalog.pg_database AS d CROSS JOIN LATERAL" in text:
            if "acl.grantee=%s" in text and "acl.grantee=0 OR" not in text:
                return Cursor(many=[{"privilege": privilege} for privilege in self.direct_database_privileges])
            if self.public_database_rows is not None:
                return Cursor(many=self.public_database_rows)
            rows = [{"grantee": "PUBLIC", "privilege": "TEMPORARY", "origin": "explicit_acl"},
                    {"grantee": "PUBLIC", "privilege": "CONNECT", "origin": "explicit_acl"}]
            if self.public_db_conflict:
                rows.append({"grantee": "PUBLIC", "privilege": "CREATE", "origin": "explicit_acl"})
            return Cursor(many=rows)
        if "pg_catalog.pg_namespace AS n CROSS JOIN LATERAL" in text:
            return Cursor(many=[{"grantee": "PUBLIC", "privilege": "CREATE", "origin": "explicit_acl"}]
                          if self.public_conflict else [])
        if "pg_catalog.pg_class AS c" in text and "aclexplode" in text:
            return Cursor(many=[{"object_name": "public.batches", "object_kind": "table", "grantee": "PUBLIC",
                                 "privilege": "SELECT", "origin": "explicit_acl"}]
                          if self.public_object_conflict else [])
        if "pg_catalog.pg_proc AS proc" in text and "aclexplode" in text:
            return Cursor(many=self.direct_function_rows)
        if "pg_catalog.pg_proc AS p " in text and "aclexplode" in text:
            default = [{"function_oid": 77, "function_name": "public.eod_reject_correction_mutation()",
                                 "identity_arguments": "", "result_type": "trigger",
                                 "source": "BEGIN RAISE EXCEPTION 'manual_corrections is append-only'; END;",
                                 "definition": "CREATE OR REPLACE FUNCTION public.eod_reject_correction_mutation() RETURNS trigger LANGUAGE plpgsql AS $function$ BEGIN RAISE EXCEPTION 'manual_corrections is append-only'; END; $function$",
                                 "security_definer": False, "language": "plpgsql", "grantee": "PUBLIC",
                                 "privilege": "EXECUTE", "origin": "explicit_acl"}]
            return Cursor(many=default if self.public_function_rows is None else self.public_function_rows)
        if "pg_catalog.pg_proc AS p " in text and "pg_get_functiondef" in text:
            return Cursor(many=[{"function_oid": 77, "function_name": "public.eod_reject_correction_mutation()",
                                 "identity_arguments": "", "result_type": "trigger",
                                 "source": "BEGIN RAISE EXCEPTION 'manual_corrections is append-only'; END;",
                                 "definition": "CREATE OR REPLACE FUNCTION public.eod_reject_correction_mutation() RETURNS trigger LANGUAGE plpgsql AS $function$ BEGIN RAISE EXCEPTION 'manual_corrections is append-only'; END; $function$",
                                 "security_definer": False, "language": "plpgsql"}])
        if "pg_catalog.pg_trigger AS trig" in text:
            rows = [
                {"table_name": "manual_corrections", "trigger_name": "manual_corrections_no_update", "enabled": "O",
                 "function_schema": "public", "function_name": "eod_reject_correction_mutation", "identity_arguments": "",
                 "definition": "CREATE TRIGGER manual_corrections_no_update BEFORE UPDATE ON public.manual_corrections FOR EACH ROW EXECUTE FUNCTION public.eod_reject_correction_mutation()"},
                {"table_name": "manual_corrections", "trigger_name": "manual_corrections_no_delete", "enabled": "O",
                 "function_schema": "public", "function_name": "eod_reject_correction_mutation", "identity_arguments": "",
                 "definition": "CREATE TRIGGER manual_corrections_no_delete BEFORE DELETE ON public.manual_corrections FOR EACH ROW EXECUTE FUNCTION public.eod_reject_correction_mutation()"},
            ]
            return Cursor(many=rows)
        if text.strip() == "BEGIN" or text.strip() == "BEGIN READ ONLY":
            return Cursor({})
        return Cursor({})

    def commit(self):
        if self.fail_commit:
            raise RuntimeError("synthetic commit transport failure")
        self.commits += 1

    def rollback(self):
        if self.fail_rollback:
            raise RuntimeError("synthetic rollback transport failure")
        self.rollbacks += 1


class Database:
    def __init__(self, conn, url=None):
        self.conn = conn
        self.url = url

    def connection(self):
        return Context(self.conn)


class Context:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *_):
        return False


def _install_schema_mocks(monkeypatch):
    marker = "POST_MIGRATION_SCHEMA=PASS"
    fingerprint = role_tool.EXPECTED_SCHEMA_SHA256
    metadata = role_tool.EXPECTED_METADATA_SHA256
    counts = {"batches": 0, "updates": 0, "manual_corrections": 0, "eod_sessions": 0}
    monkeypatch.setattr(role_tool, "verify_target_and_tls", lambda db: {"target": "PASS"})
    monkeypatch.setattr(role_tool, "post_migration", lambda db, require_empty=True: (marker, fingerprint, counts, metadata))


def test_adapter_uses_actual_noninitializing_postgres_constructor_and_tls(monkeypatch, tmp_path):
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("temporary CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))
    seen = {}

    class FakePostgresDatabase:
        def __init__(self, url, *, ca_file, initialize):
            seen.update(url=url, ca_file=ca_file, initialize=initialize)

    import app.postgres_database
    monkeypatch.setattr(app.postgres_database, "PostgresDatabase", FakePostgresDatabase)
    role_tool._adapter("synthetic owner password")
    assert seen["ca_file"] == str(ca)
    assert "sslmode=verify-full" in seen["url"]
    assert "%20" in seen["url"]
    assert "synthetic%20owner%20password" in seen["url"]
    assert seen["initialize"] is False


def test_read_only_preflight_passes_without_write_or_role_mutation(monkeypatch, capsys):
    _install_schema_mocks(monkeypatch)
    conn = Connection()
    rc = role_tool.run("preflight", db_factory=lambda _: Database(conn),
                       input_data={"owner_password": "synthetic"})
    output = capsys.readouterr().out
    assert rc == 0, output
    assert "RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE" in output
    assert not any("CREATE ROLE" in str(query).upper() or "ALTER ROLE" in str(query).upper() for query, _, _ in conn.executed)
    assert "synthetic" not in output


@pytest.mark.parametrize("role_exists,public_conflict,identifier", [
    (True, False, "RUNTIME_ROLE_ALREADY_EXISTS_STOP_MANUAL_REVIEW"),
    (False, True, "PUBLIC_SCHEMA_PRIVILEGE_CONFLICT"),
    (False, False, "PUBLIC_DATABASE_PRIVILEGE_CONFLICT"),
    (False, False, "PUBLIC_APPLICATION_OBJECT_PRIVILEGE_CONFLICT"),
])
def test_unsafe_read_only_preflight_stops_without_writes(monkeypatch, capsys, role_exists, public_conflict, identifier):
    _install_schema_mocks(monkeypatch)
    conn = Connection(role_exists=role_exists, public_conflict=public_conflict,
                      public_db_conflict=identifier == "PUBLIC_DATABASE_PRIVILEGE_CONFLICT",
                      public_object_conflict=identifier == "PUBLIC_APPLICATION_OBJECT_PRIVILEGE_CONFLICT")
    rc = role_tool.run("preflight", db_factory=lambda _: Database(conn), input_data={"owner_password": "hidden"})
    output = capsys.readouterr().out
    assert rc == 1
    assert f"ID={identifier}" in output
    if public_conflict:
        assert "SAFE_DETAIL=schema:public:CREATE" in output
    if identifier == "PUBLIC_DATABASE_PRIVILEGE_CONFLICT":
        assert "SAFE_DETAIL=database:postgres:CREATE" in output
    if identifier == "PUBLIC_APPLICATION_OBJECT_PRIVILEGE_CONFLICT":
        assert "SAFE_DETAIL=object:public.batches:SELECT" in output
    assert not any("CREATE ROLE" in str(query).upper() or "ALTER ROLE" in str(query).upper() for query, _, _ in conn.executed)
    assert "hidden" not in output


def test_create_mode_rechecks_preflight_and_commits_exact_role_setup_once(monkeypatch, capsys, tmp_path):
    _install_schema_mocks(monkeypatch)
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("temporary CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))
    conn = Connection()
    rc = role_tool.run("create", db_factory=lambda _: Database(conn),
                       runtime_db_factory=lambda _: _runtime_database(conn, ca),
                       input_data={"owner_password": "owner-secret", "runtime_password": "r" * 40})
    output = capsys.readouterr().out
    assert rc == 0
    assert "RUNTIME_ROLE_CREATION=PASS" in output
    assert "EFFECTIVE_PRIVILEGES=PASS" in output
    assert "RUNTIME_LOGIN=PASS TLS=VERIFY_FULL SEARCH_PATH=PASS" in output
    assert "PUBLIC_ACL=UNCHANGED" in output
    assert conn.commits == 1
    sql_text = [str(query) for query, _, _ in conn.executed]
    assert sum("CREATE ROLE eod_digest_runtime" in query for query in sql_text) == 1
    assert not any("PASSWORD" in query and ("owner-secret" in query or "r" * 40 in query) for query in sql_text)
    assert conn.pgconn.password_change_calls == [(b"eod_digest_runtime", b"r" * 40)]
    assert "owner-secret" not in output and "r" * 40 not in output


def test_password_assignment_uses_libpq_scram_and_never_builds_plaintext_sql():
    conn = Connection()
    role_tool._set_password_with_libpq(conn, "R" * 40)
    assert conn.pgconn.password_change_calls == [(b"eod_digest_runtime", b"R" * 40)]
    assert not any("ALTER ROLE" in str(query).upper() or "ALTER USER" in str(query).upper()
                   for query, _, _ in conn.executed)
    assert all("R" * 40 not in str(query) for query, _, _ in conn.executed)


def test_installed_psycopg_libpq_exposes_secure_password_api_without_connection():
    from psycopg import pq
    assert pq.version() >= 170000
    assert callable(getattr(pq.PGconn, "change_password", None))


@pytest.mark.parametrize("server_setting,identifier", [
    ("md5", "SERVER_PASSWORD_ENCRYPTION_NOT_SCRAM_SHA256"),
    ("", "SERVER_PASSWORD_ENCRYPTION_NOT_SCRAM_SHA256"),
])
def test_password_change_refuses_non_scram_server_configuration(monkeypatch, server_setting, identifier):
    conn = Connection()
    original = conn.execute
    def execute(query, params=None, **kwargs):
        if str(query).strip() == "SHOW password_encryption":
            return Cursor({"password_encryption": server_setting})
        return original(query, params, **kwargs)
    conn.execute = execute
    with pytest.raises(role_tool.CheckFailure, match=identifier):
        role_tool._set_password_with_libpq(conn, "R" * 40)
    assert conn.pgconn.password_change_calls == []


def _runtime_database(conn, ca_file):
    from urllib.parse import quote
    url = ("postgresql://eod_digest_runtime.arnevqrwyrzkzucgehtc:synthetic@"
           "aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert="
           + quote(str(ca_file), safe=":\\"))
    return Database(conn, url=url)


def test_runtime_login_and_effective_permissions_are_verified_read_only(monkeypatch, capsys, tmp_path):
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("temporary CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))
    conn = Connection(inventory_role_exists=True)
    output_start = len(conn.executed)
    rc = role_tool.run("verify", runtime_db_factory=lambda _: _runtime_database(conn, ca),
                       input_data={"runtime_password": "synthetic-runtime-password"})
    output = capsys.readouterr().out
    assert rc == 0, output
    assert "RUNTIME_ROLE_VERIFICATION=PASS READ_ONLY=TRUE" in output
    assert "RUNTIME_ROLE_VERIFICATION_WRITES=0 ROLE_MODIFIED=FALSE" in output
    statements = [str(query).strip().upper() for query, _, _ in conn.executed[output_start:]]
    assert all(statement == "BEGIN READ ONLY" or statement.startswith("SELECT") for statement in statements)
    assert conn.commits == 0
    assert "synthetic-runtime-password" not in output


@pytest.mark.parametrize("conn,identifier", [
    (Connection(ssl_in_use=False, inventory_role_exists=True), "RUNTIME_CLIENT_TLS_NOT_ACTIVE"),
    (Connection(identity_overrides={"role": "postgres"}, inventory_role_exists=True), "RUNTIME_LOGIN_IDENTITY_MISMATCH"),
    (Connection(identity_overrides={"search_path": "public, pg_catalog, pg_temp"}, inventory_role_exists=True), "RUNTIME_EFFECTIVE_SEARCH_PATH_UNSAFE"),
    (Connection(upstream_ssl=False, inventory_role_exists=True), "RUNTIME_UPSTREAM_TLS_NOT_ACTIVE"),
    (Connection(inventory_role_exists=True, schema_overrides={"can_create": True}), "RUNTIME_DATABASE_OR_SCHEMA_PRIVILEGES_UNSAFE"),
    (Connection(inventory_role_exists=True, table_overrides={"manual_corrections": {"SELECT", "INSERT", "UPDATE"}}), "RUNTIME_TABLE_PRIVILEGES_MISMATCH_MANUAL_CORRECTIONS"),
])
def test_runtime_login_fails_closed_for_tls_identity_search_path_and_privileges(monkeypatch, capsys, tmp_path, conn, identifier):
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("temporary CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))
    rc = role_tool.run("verify", runtime_db_factory=lambda _: _runtime_database(conn, ca),
                       input_data={"runtime_password": "synthetic-runtime-password"})
    output = capsys.readouterr().out
    assert rc == 1
    assert "ID=" + identifier in output
    assert "synthetic-runtime-password" not in output
    statements = [str(query).strip().upper() for query, _, _ in conn.executed]
    assert all(statement == "BEGIN READ ONLY" or statement.startswith("SELECT") for statement in statements)
    assert conn.commits == 0


@pytest.mark.parametrize("assertion_token,expected", sorted(role_tool.SQL_ASSERTION_CODES.items()))
def test_every_sql_assertion_maps_to_unique_sanitized_diagnostic(assertion_token, expected):
    failure = role_tool._map_role_sql_error(FakePgError(assertion_token))
    assert failure.code == "ROLE_SQL_ASSERTION_" + expected
    assert "SECRET" not in str(failure)
    assert "postgresql://" not in str(failure)


def test_sql_assertion_tokens_and_python_allowlist_match_exactly():
    sql = (DEPLOY / "postgres_runtime_role.sql").read_text(encoding="utf-8")
    tokens = set(re.findall(r"RAISE\s+EXCEPTION\s+'(EOD_RUNTIME_ROLE_ASSERTION_[A-Z_]+)'", sql, re.IGNORECASE))
    assert tokens == set(role_tool.SQL_ASSERTION_CODES)
    assert len(tokens) == len(role_tool.SQL_ASSERTION_CODES)


def test_unknown_sql_assertion_and_non_assertion_errors_are_sanitized():
    unknown = role_tool._map_role_sql_error(FakePgError("EOD_RUNTIME_ROLE_ASSERTION_SECRET_VALUE"))
    assert unknown.code == "ROLE_SQL_ASSERTION_UNMAPPED"
    ordinary = role_tool._map_role_sql_error(FakePgError("secret", sqlstate="42501"))
    assert ordinary.code == "ROLE_SETUP_SQL_FAILED"
    for failure in (unknown, ordinary):
        assert "SECRET" not in str(failure)
        assert "postgresql://" not in str(failure)


def test_create_confirms_rollback_and_reports_committed_runtime_failure(monkeypatch, capsys, tmp_path):
    _install_schema_mocks(monkeypatch)
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("temporary CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))

    rollback_conn = Connection(fail_role_sql="EOD_RUNTIME_ROLE_ASSERTION_GUARD_FUNCTION_DEFINITION")
    rc = role_tool.run("create", db_factory=lambda _: Database(rollback_conn),
        runtime_db_factory=lambda _: _runtime_database(rollback_conn, ca),
        input_data={"owner_password": "owner", "runtime_password": "R" * 40})
    output = capsys.readouterr().out
    assert rc == 1
    assert "ID=ROLE_SQL_ASSERTION_GUARD_FUNCTION_DEFINITION" in output
    assert "ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_ROLLBACK=CONFIRMED" in output
    assert rollback_conn.rollbacks == 1 and rollback_conn.commits == 0
    assert "SECRET" not in output and "postgresql://" not in output

    rollback_uncertain = Connection(fail_role_sql="EOD_RUNTIME_ROLE_ASSERTION_GUARD_FUNCTION_DEFINITION",
                                    fail_rollback=True)
    rc = role_tool.run("create", db_factory=lambda _: Database(rollback_uncertain),
        runtime_db_factory=lambda _: _runtime_database(rollback_uncertain, ca),
        input_data={"owner_password": "owner", "runtime_password": "R" * 40})
    output = capsys.readouterr().out
    assert rc == 1
    assert "ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_ROLLBACK=UNVERIFIED ROLE_MAY_EXIST=CHECK_REQUIRED" in output
    assert "ROLE_SQL_ASSERTION_GUARD_FUNCTION_DEFINITION" in output
    assert "synthetic rollback transport failure" not in output

    committed_conn = Connection()
    rc = role_tool.run("create", db_factory=lambda _: Database(committed_conn),
        runtime_db_factory=lambda _: (_ for _ in ()).throw(RuntimeError("synthetic auth failure")),
        input_data={"owner_password": "owner", "runtime_password": "R" * 40})
    output = capsys.readouterr().out
    assert rc == 1
    assert committed_conn.commits == 1
    assert "ROLE_CREATION_STATE=COMMITTED RUNTIME_VERIFICATION=FAILED ROLE_MAY_EXIST=TRUE NO_AUTOMATIC_RESET=TRUE" in output
    assert "synthetic auth failure" not in output


def test_commit_exception_is_reported_as_uncertain_and_not_retried(monkeypatch, capsys, tmp_path):
    _install_schema_mocks(monkeypatch)
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("temporary CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))
    conn = Connection(fail_commit=True)
    rc = role_tool.run("create", db_factory=lambda _: Database(conn),
        runtime_db_factory=lambda _: _runtime_database(conn, ca),
        input_data={"owner_password": "owner", "runtime_password": "R" * 40})
    output = capsys.readouterr().out
    assert rc == 1
    assert "ROLE_CREATION_STATE=COMMIT_OUTCOME_UNCERTAIN ROLE_MAY_EXIST=TRUE NO_AUTOMATIC_RESET=TRUE" in output
    assert conn.pgconn.password_change_calls


def test_precommit_integrity_mismatch_rolls_back_role_transaction(monkeypatch, capsys, tmp_path):
    _install_schema_mocks(monkeypatch)
    original_post = role_tool.post_migration
    calls = {"count": 0}
    def changed_during_create(db, require_empty=True):
        calls["count"] += 1
        marker, fingerprint, counts, metadata = original_post(db, require_empty=require_empty)
        if calls["count"] == 3:
            fingerprint = "f" * 64
        return marker, fingerprint, counts, metadata
    monkeypatch.setattr(role_tool, "post_migration", changed_during_create)
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("temporary CA fixture", encoding="ascii")
    monkeypatch.setenv("EOD_DATABASE_CA_FILE", str(ca))
    conn = Connection()
    rc = role_tool.run("create", db_factory=lambda _: Database(conn),
        runtime_db_factory=lambda _: _runtime_database(conn, ca),
        input_data={"owner_password": "owner", "runtime_password": "R" * 40})
    output = capsys.readouterr().out
    assert rc == 1
    assert "APPLICATION_SCHEMA_FINGERPRINT_MISMATCH" in output
    assert "ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_ROLLBACK=CONFIRMED" in output
    assert conn.rollbacks == 1 and conn.commits == 0


def test_privilege_inventory_reports_approved_exceptions_and_other_conflicts_read_only(monkeypatch, capsys):
    _install_schema_mocks(monkeypatch)
    conn = Connection(public_conflict=True, public_db_conflict=True, public_object_conflict=True)
    rc = role_tool.run("inventory", db_factory=lambda _: Database(conn), input_data={"owner_password": "hidden"})
    output = capsys.readouterr().out
    assert rc == 0, output
    assert "RUNTIME_PRIVILEGE_INVENTORY=COMPLETE READ_ONLY=TRUE" in output
    assert "RUNTIME_PRIVILEGE_INVENTORY_WRITES=0 ROLE_CREATION_INVOKED=FALSE" in output
    assert '"temporary_is_approved_public_exception": true' in output
    assert '"function": "public.eod_reject_correction_mutation()"' in output
    assert '"privilege": "EXECUTE"' in output
    assert "PUBLIC_DATABASE_TEMPORARY_STRICT_POLICY" not in output
    assert "PUBLIC_SCHEMA_CREATE" in output
    assert "PUBLIC_TABLE_BATCHES_SELECT" in output
    assert "explicit_acl" in output
    assert "hidden" not in output
    statements = [str(query).strip().upper() for query, _, _ in conn.executed]
    assert conn.commits == 0
    non_read = [statement[:100] for statement in statements
                if statement != "BEGIN READ ONLY" and not statement.startswith("SELECT")]
    assert not non_read, non_read
    assert not any(any(word in statement for word in ("INSERT ", "UPDATE ", "DELETE ", "CREATE ", "ALTER ", "GRANT ", "REVOKE ", "DROP "))
                   for statement in statements)


def test_privilege_inventory_reports_all_effective_role_conflicts_without_short_circuit(monkeypatch, capsys):
    _install_schema_mocks(monkeypatch)
    conn = Connection(inventory_role_exists=True, membership=True, ownership=True,
                      database_overrides={"can_temp": True},
                      table_overrides={"manual_corrections": {"SELECT", "INSERT", "UPDATE"}},
                      sequence_overrides={"updates_id_seq": {"USAGE", "UPDATE"}})
    rc = role_tool.run("inventory", db_factory=lambda _: Database(conn), input_data={"owner_password": "hidden"})
    output = capsys.readouterr().out
    assert rc == 0, output
    for marker in ("RUNTIME_ROLE_MEMBERSHIP_PRESENT", "RUNTIME_ROLE_OWNERSHIP_PRESENT",
                   "RUNTIME_TABLE_PRIVILEGE_MISMATCH_MANUAL_CORRECTIONS",
                   "RUNTIME_SEQUENCE_PRIVILEGE_MISMATCH_UPDATES_ID_SEQ"):
        assert marker in output
    assert '"temporary_is_approved_public_exception": true' in output
    assert "RUNTIME_DATABASE_TEMPORARY_EFFECTIVE" not in output
    assert "hidden" not in output


def test_exact_public_exceptions_are_accepted_but_direct_runtime_grants_are_not():
    conn = Connection(public_db_conflict=False)
    assert role_tool._public_grants(conn) == []
    wrong_temp_origin = Connection(public_database_rows=[
        {"object_name": "postgres", "privilege": "CONNECT", "origin": "explicit_acl"},
        {"object_name": "postgres", "privilege": "TEMPORARY", "origin": "catalog_default"},
    ])
    with pytest.raises(role_tool.CheckFailure, match="PUBLIC_DATABASE_PRIVILEGE_CONFLICT"):
        role_tool._public_grants(wrong_temp_origin)
    direct_temp = Connection(direct_database_privileges=["CONNECT", "TEMPORARY"])
    with pytest.raises(role_tool.CheckFailure, match="RUNTIME_DATABASE_OR_SCHEMA_PRIVILEGES_UNSAFE"):
        role_tool._role_snapshot(direct_temp)
    direct_function = Connection(direct_function_rows=[{"function_name": "eod_reject_correction_mutation", "privilege": "EXECUTE"}])
    with pytest.raises(role_tool.CheckFailure, match="RUNTIME_DIRECT_FUNCTION_PRIVILEGE_UNNECESSARY"):
        role_tool._role_snapshot(direct_function)


@pytest.mark.parametrize("function_row", [
    {"function_oid": 78, "function_name": "public.other_function()", "privilege": "EXECUTE", "origin": "explicit_acl"},
    {"function_oid": 78, "function_name": "public.eod_reject_correction_mutation(text)", "privilege": "EXECUTE", "origin": "explicit_acl"},
    {"function_oid": 78, "function_name": "public.eod_reject_correction_mutation()", "privilege": "UPDATE", "origin": "explicit_acl"},
])
def test_public_function_exception_rejects_any_other_function_or_privilege(function_row):
    conn = Connection(public_function_rows=[function_row])
    with pytest.raises(role_tool.CheckFailure, match="PUBLIC_FUNCTION_PRIVILEGE_CONFLICT"):
        role_tool._public_grants(conn)


def test_public_trigger_function_exception_requires_explicit_execute_acl():
    row = {"function_oid": 77, "function_name": "public.eod_reject_correction_mutation()",
           "privilege": "EXECUTE", "origin": "catalog_default"}
    with pytest.raises(role_tool.CheckFailure, match="PUBLIC_FUNCTION_PRIVILEGE_CONFLICT"):
        role_tool._public_grants(Connection(public_function_rows=[row]))


def test_correction_guard_requires_exact_invoker_function_and_two_enabled_triggers():
    function = {"function_oid": 77, "function_name": "public.eod_reject_correction_mutation()",
                "identity_arguments": "", "result_type": "trigger", "source": role_tool.APPEND_ONLY_FUNCTION_SOURCE,
                "definition": "CREATE FUNCTION public.eod_reject_correction_mutation() RETURNS trigger LANGUAGE plpgsql AS $function$ " + role_tool.APPEND_ONLY_FUNCTION_SOURCE + " $function$",
                "security_definer": False, "language": "plpgsql"}
    triggers = [
        {"table_name": "manual_corrections", "trigger_name": "manual_corrections_no_update", "enabled": "O",
         "function_schema": "public", "function_name": role_tool.APPEND_ONLY_FUNCTION, "identity_arguments": "",
         "definition": "CREATE TRIGGER manual_corrections_no_update BEFORE UPDATE ON public.manual_corrections"},
        {"table_name": "manual_corrections", "trigger_name": "manual_corrections_no_delete", "enabled": "O",
         "function_schema": "public", "function_name": role_tool.APPEND_ONLY_FUNCTION, "identity_arguments": "",
         "definition": "CREATE TRIGGER manual_corrections_no_delete BEFORE DELETE ON public.manual_corrections"},
    ]
    assert role_tool._guard_metadata_failures([function], triggers) == []
    for key, value in (("function_name", "public.eod_reject_correction_mutation(text)"),
                       ("result_type", "void"), ("language", "sql"),
                       ("security_definer", True), ("source", "begin return null; end;")):
        changed = dict(function, **{key: value})
        assert role_tool._guard_metadata_failures([changed], triggers)
    assert "TRIGGER_NOT_ENABLED_MANUAL_CORRECTIONS_NO_DELETE" in role_tool._guard_metadata_failures(
        [function], [triggers[0], dict(triggers[1], enabled="D")])
    assert "TRIGGER_TABLE_MISMATCH_MANUAL_CORRECTIONS_NO_UPDATE" in role_tool._guard_metadata_failures(
        [function], [dict(triggers[0], table_name="updates"), triggers[1]])
    assert "TRIGGER_NAME_SET_MISMATCH" in role_tool._guard_metadata_failures([function], triggers + [dict(triggers[0], trigger_name="extra")])


def test_guard_accepts_exact_live_catalog_source_with_outer_whitespace():
    # Exact prosrc text returned by the approved live read-only inventory.
    live_source = "\n                BEGIN RAISE EXCEPTION 'manual_corrections is append-only'; END;\n                "
    function = {"function_oid": 77, "function_name": "public.eod_reject_correction_mutation()",
                "identity_arguments": "", "result_type": "trigger", "source": live_source,
                "definition": "CREATE FUNCTION public.eod_reject_correction_mutation() RETURNS trigger LANGUAGE plpgsql AS $function$" + live_source + "$function$",
                "security_definer": False, "language": "plpgsql"}
    triggers = [
        {"table_name": "manual_corrections", "trigger_name": "manual_corrections_no_update", "enabled": "O",
         "function_schema": "public", "function_name": role_tool.APPEND_ONLY_FUNCTION, "identity_arguments": "",
         "definition": "CREATE TRIGGER manual_corrections_no_update BEFORE UPDATE ON public.manual_corrections"},
        {"table_name": "manual_corrections", "trigger_name": "manual_corrections_no_delete", "enabled": "O",
         "function_schema": "public", "function_name": role_tool.APPEND_ONLY_FUNCTION, "identity_arguments": "",
         "definition": "CREATE TRIGGER manual_corrections_no_delete BEFORE DELETE ON public.manual_corrections"},
    ]
    assert role_tool._normalize_guard_source(live_source) == role_tool.APPEND_ONLY_FUNCTION_SOURCE
    # This reproduces the old SQL ordering: btrim removed spaces only before
    # the regex collapsed newline/indentation into leading/trailing spaces.
    old_order = re.sub(r"\s+", " ", live_source.strip(" ")).lower()
    assert old_order != role_tool.APPEND_ONLY_FUNCTION_SOURCE
    assert role_tool._guard_metadata_failures([function], triggers) == []


@pytest.mark.parametrize("source", [
    "begin raise exception 'manual_corrections changed'; end;",
    "begin raise notice 'extra statement'; raise exception 'manual_corrections is append-only'; end;",
    "begin raise exception 'manual_corrections is append-only'; end; perform 1;",
    "begin return null; end;",
])
def test_guard_rejects_modified_or_additional_executable_function_source(source):
    function = {"function_oid": 77, "function_name": "public.eod_reject_correction_mutation()",
                "identity_arguments": "", "result_type": "trigger", "source": source,
                "definition": "CREATE FUNCTION public.eod_reject_correction_mutation() RETURNS trigger LANGUAGE plpgsql AS $function$ " + source + " $function$",
                "security_definer": False, "language": "plpgsql"}
    assert "FUNCTION_SOURCE_MISMATCH" in role_tool._guard_metadata_failures([function], [])


@pytest.mark.parametrize("field,value,expected_failure", [
    ("function_name", "public.eod_reject_correction_mutation(text)", "FUNCTION_NAME_OR_SCHEMA_MISMATCH"),
    ("identity_arguments", "text", "FUNCTION_SIGNATURE_MISMATCH"),
    ("result_type", "void", "FUNCTION_RETURN_TYPE_MISMATCH"),
    ("language", "sql", "FUNCTION_LANGUAGE_MISMATCH"),
    ("security_definer", True, "FUNCTION_SECURITY_DEFINER_NOT_ALLOWED"),
])
def test_guard_rejects_function_metadata_mismatches(field, value, expected_failure):
    function = {"function_oid": 77, "function_name": "public.eod_reject_correction_mutation()",
                "identity_arguments": "", "result_type": "trigger", "source": role_tool.APPEND_ONLY_FUNCTION_SOURCE,
                "definition": "CREATE FUNCTION public.eod_reject_correction_mutation() RETURNS trigger LANGUAGE plpgsql AS $function$ " + role_tool.APPEND_ONLY_FUNCTION_SOURCE + " $function$",
                "security_definer": False, "language": "plpgsql"}
    failures = role_tool._guard_metadata_failures([dict(function, **{field: value})], [])
    assert expected_failure in failures


@pytest.mark.parametrize("field,value,expected_failure", [
    ("table_name", "updates", "TRIGGER_TABLE_MISMATCH_MANUAL_CORRECTIONS_NO_UPDATE"),
    ("function_schema", "private", "TRIGGER_FUNCTION_MISMATCH_MANUAL_CORRECTIONS_NO_UPDATE"),
    ("function_name", "other_guard", "TRIGGER_FUNCTION_MISMATCH_MANUAL_CORRECTIONS_NO_UPDATE"),
    ("identity_arguments", "text", "TRIGGER_FUNCTION_SIGNATURE_MISMATCH_MANUAL_CORRECTIONS_NO_UPDATE"),
    ("enabled", "D", "TRIGGER_NOT_ENABLED_MANUAL_CORRECTIONS_NO_UPDATE"),
    ("definition", "CREATE TRIGGER manual_corrections_no_update AFTER UPDATE ON public.manual_corrections", "TRIGGER_OPERATION_MISMATCH_MANUAL_CORRECTIONS_NO_UPDATE"),
])
def test_guard_rejects_incorrect_trigger_association(field, value, expected_failure):
    function = {"function_oid": 77, "function_name": "public.eod_reject_correction_mutation()",
                "identity_arguments": "", "result_type": "trigger", "source": role_tool.APPEND_ONLY_FUNCTION_SOURCE,
                "definition": "CREATE FUNCTION public.eod_reject_correction_mutation() RETURNS trigger LANGUAGE plpgsql AS $function$ " + role_tool.APPEND_ONLY_FUNCTION_SOURCE + " $function$",
                "security_definer": False, "language": "plpgsql"}
    update = {"table_name": "manual_corrections", "trigger_name": "manual_corrections_no_update", "enabled": "O",
              "function_schema": "public", "function_name": role_tool.APPEND_ONLY_FUNCTION, "identity_arguments": "",
              "definition": "CREATE TRIGGER manual_corrections_no_update BEFORE UPDATE ON public.manual_corrections"}
    delete = {"table_name": "manual_corrections", "trigger_name": "manual_corrections_no_delete", "enabled": "O",
              "function_schema": "public", "function_name": role_tool.APPEND_ONLY_FUNCTION, "identity_arguments": "",
              "definition": "CREATE TRIGGER manual_corrections_no_delete BEFORE DELETE ON public.manual_corrections"}
    failures = role_tool._guard_metadata_failures([function], [dict(update, **{field: value}), delete])
    assert expected_failure in failures


def test_role_sql_uses_trim_after_posix_whitespace_collapse_for_guard_source():
    sql = (DEPLOY / "postgres_runtime_role.sql").read_text(encoding="utf-8")
    assert re.search(
        r"pg_catalog\.lower\(pg_catalog\.btrim\(\s*pg_catalog\.regexp_replace\(proc\.prosrc, "
        r"'\[\[:space:\]\]\+', ' ', 'g'\)\)\)", sql,
    )


def test_inventory_mode_is_not_accepted_as_creation_mode(monkeypatch, capsys):
    conn = Connection()
    rc = role_tool.run("invalid-write", db_factory=lambda _: Database(conn),
                       input_data={"owner_password": "hidden", "runtime_password": "not-used"})
    output = capsys.readouterr().out
    assert rc == 1
    assert "ID=INVALID_MODE" in output
    assert conn.commits == 0
    assert not any("CREATE ROLE" in str(query).upper() for query, _, _ in conn.executed)


@pytest.mark.parametrize("table,privileges", [
    ("manual_corrections", {"SELECT", "INSERT", "UPDATE"}),
    ("eod_sessions", {"SELECT", "INSERT"}),
])
def test_effective_privilege_verifier_rejects_too_many_or_missing_rights(monkeypatch, table, privileges):
    conn = Connection(table_overrides={table: privileges})
    with pytest.raises(role_tool.CheckFailure, match="RUNTIME_TABLE_PRIVILEGES_MISMATCH"):
        role_tool._role_snapshot(conn)


@pytest.mark.parametrize("conn,identifier", [
    (Connection(membership=True), "RUNTIME_ROLE_ATTRIBUTES_MEMBERSHIP_OR_OWNERSHIP_UNSAFE"),
    (Connection(ownership=True), "RUNTIME_ROLE_ATTRIBUTES_MEMBERSHIP_OR_OWNERSHIP_UNSAFE"),
    (Connection(direct_database_privileges=["CONNECT", "TEMPORARY"]), "RUNTIME_DATABASE_OR_SCHEMA_PRIVILEGES_UNSAFE"),
    (Connection(schema_overrides={"can_create": True}), "RUNTIME_DATABASE_OR_SCHEMA_PRIVILEGES_UNSAFE"),
    (Connection(sequence_overrides={"updates_id_seq": {"USAGE", "UPDATE"}}), "RUNTIME_SEQUENCE_PRIVILEGES_MISMATCH_UPDATES_ID_SEQ"),
])
def test_effective_privilege_guard_rejects_membership_ownership_and_excess_rights(conn, identifier):
    with pytest.raises(role_tool.CheckFailure, match=identifier) as error:
        role_tool._role_snapshot(conn)
    if conn.membership:
        assert "membership:unsafe_parent" in error.value.details


def test_sql_is_create_only_and_grants_minimum_application_operations():
    source = (DEPLOY / "postgres_runtime_role.sql").read_text(encoding="utf-8")
    assert "CREATE ROLE eod_digest_runtime LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS" in source
    assert "GRANT SELECT, INSERT ON public.batches, public.updates, public.manual_corrections" in source
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON public.eod_sessions" in source
    assert "GRANT USAGE ON SEQUENCE public.updates_id_seq, public.manual_corrections_id_seq" in source
    assert "ALTER ROLE eod_digest_runtime SET search_path = pg_catalog, public, pg_temp" in source
    assert "TEMPORARY must come only from the approved PUBLIC grant" in source
    assert "PUBLIC EXECUTE is allowed only on the verified append-only trigger function" in source
    assert "runtime role must not receive direct function privileges" in source
    assert "proc.prosecdef = FALSE" in source
    assert "DROP ROLE" not in source.upper()


def test_windows_powershell_runner_offline_gate_has_no_role_creation():
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell 5.1 is unavailable")
    runner = DEPLOY / "run_postgres_runtime_role.ps1"
    tool = str(DEPLOY)
    command = ("$source=Get-Content -LiteralPath '" + str(runner) + "' -Raw; & "
               "([scriptblock]::Create($source)) -ToolDirectory '" + tool + "' -OfflineTest")
    result = subprocess.run([powershell, "-NoProfile", "-Command", command],
                            text=True, capture_output=True, timeout=20, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "POWERSHELL_PREFLIGHT_GATE=PASS CASES=8 PUBLIC_EXCEPTIONS_REQUIRED=TRUE FAILED_PREFLIGHT_ROLE_CREATION=0" in result.stdout
    assert "POWERSHELL_INVENTORY_GATE=PASS CASES=3 ROLE_CREATION_INVOKED=FALSE" in result.stdout
    assert "POWERSHELL_RUNTIME_VERIFY_GATE=PASS READ_ONLY=TRUE" in result.stdout
    assert "POWERSHELL_DIAGNOSTICS=PASS COMMA_STAGE=SUPPORTED FALLBACK_ID=VERIFIER_DIAGNOSTIC_UNAVAILABLE" in result.stdout
    assert "POWERSHELL_CREATE_STATE_DIAGNOSTICS=PASS CASES=6 ROLLBACK_CONFIRMATION_DISTINGUISHED=TRUE" in result.stdout


def test_powershell_runner_has_explicit_credential_cleanup_for_every_mode():
    source = (DEPLOY / "run_postgres_runtime_role.ps1").read_text(encoding="utf-8")
    assert "[switch]$VerifyRuntimeOnly" in source
    assert "ZeroFreeBSTR($ownerBstr)" in source
    assert "ZeroFreeBSTR($runtimeBstr)" in source
    assert "$ownerPassword = $null; $runtimePassword = $null" in source
    assert "CREDENTIAL_ENV_CLEARED=$credentialVarsAbsent" in source
    assert "$env:EOD_MIGRATION_DATABASE_URL" not in source
    assert "$env:EOD_DATABASE_URL" not in source

"""Read-only preflight and guarded creation of the PostgreSQL app runtime role.

Secrets are accepted as a JSON object on stdin and are never echoed. Every
database connection is created with initialize=False and verify-full TLS.
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import sys
import traceback
from pathlib import Path
from urllib.parse import quote, urlsplit

from verify_postgres_migration import (
    CheckFailure,
    _connection,
    post_migration,
    verify_target_and_tls,
)

EXPECTED_SCHEMA_SHA256 = "04a75fccabf93a89f0d9fd96be2043fe119fccb357dccb03b3c6e6dff784796d"
EXPECTED_METADATA_SHA256 = "70e6d23ed6ba537e339376f74c47f3907e9ec43952b7ec26746497ca5d16a705"
RUNTIME_ROLE = "eod_digest_runtime"
RUNTIME_POOLER_USER = "eod_digest_runtime.arnevqrwyrzkzucgehtc"
DATABASE_HOST = "aws-1-eu-west-1.pooler.supabase.com"
DATABASE_PORT = 5432
DATABASE_NAME = "postgres"
APPEND_ONLY_FUNCTION = "eod_reject_correction_mutation"
APPEND_ONLY_FUNCTION_SOURCE = "begin raise exception 'manual_corrections is append-only'; end;"
SQL_ASSERTION_CODES = {
    "EOD_RUNTIME_ROLE_ASSERTION_ROLE_ALREADY_EXISTS": "ROLE_ALREADY_EXISTS",
    "EOD_RUNTIME_ROLE_ASSERTION_ROLE_MEMBERSHIP_PRESENT": "ROLE_MEMBERSHIP_PRESENT",
    "EOD_RUNTIME_ROLE_ASSERTION_ROLE_OWNERSHIP_PRESENT": "ROLE_OWNERSHIP_PRESENT",
    "EOD_RUNTIME_ROLE_ASSERTION_SCHEMA_CREATE_EFFECTIVE": "SCHEMA_CREATE_EFFECTIVE",
    "EOD_RUNTIME_ROLE_ASSERTION_DATABASE_CREATE_EFFECTIVE": "DATABASE_CREATE_EFFECTIVE",
    "EOD_RUNTIME_ROLE_ASSERTION_PUBLIC_TEMP_EFFECTIVE_MISSING": "PUBLIC_TEMP_EFFECTIVE_MISSING",
    "EOD_RUNTIME_ROLE_ASSERTION_DIRECT_RUNTIME_TEMPORARY": "DIRECT_RUNTIME_TEMPORARY",
    "EOD_RUNTIME_ROLE_ASSERTION_PUBLIC_TEMP_ACL_MISSING": "PUBLIC_TEMP_ACL_MISSING",
    "EOD_RUNTIME_ROLE_ASSERTION_DIRECT_RUNTIME_FUNCTION_PRIVILEGE": "DIRECT_RUNTIME_FUNCTION_PRIVILEGE",
    "EOD_RUNTIME_ROLE_ASSERTION_UNAPPROVED_PUBLIC_FUNCTION_EXECUTE": "UNAPPROVED_PUBLIC_FUNCTION_EXECUTE",
    "EOD_RUNTIME_ROLE_ASSERTION_GUARD_FUNCTION_DEFINITION": "GUARD_FUNCTION_DEFINITION",
    "EOD_RUNTIME_ROLE_ASSERTION_GUARD_TRIGGER_SET_OR_ASSOCIATION": "GUARD_TRIGGER_SET_OR_ASSOCIATION",
    "EOD_RUNTIME_ROLE_ASSERTION_UNEXPECTED_GUARD_TRIGGER_REFERENCE": "UNEXPECTED_GUARD_TRIGGER_REFERENCE",
    "EOD_RUNTIME_ROLE_ASSERTION_GUARD_FUNCTION_EXECUTE_MISSING": "GUARD_FUNCTION_EXECUTE_MISSING",
    "EOD_RUNTIME_ROLE_ASSERTION_CORRECTION_HISTORY_MUTATION_PRIVILEGE": "CORRECTION_HISTORY_MUTATION_PRIVILEGE",
}
RUNTIME_TABLES = {
    "batches": {"SELECT", "INSERT"},
    "updates": {"SELECT", "INSERT"},
    "manual_corrections": {"SELECT", "INSERT"},
    "eod_sessions": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    "eod_schema_migrations": set(),
}
RUNTIME_SEQUENCES = {
    "updates_id_seq": {"USAGE"},
    "manual_corrections_id_seq": {"USAGE"},
}


def _fail(code: str, *, details: str | None = None) -> None:
    failure = CheckFailure(code)
    failure.details = details
    raise failure


def _one(conn, query_id: str, sql: str, params=None):
    try:
        cursor = conn.execute(sql, params) if params is not None else conn.execute(sql)
        row = cursor.fetchone()
        if row is None:
            _fail(query_id + "_NO_ROW")
        return row
    except CheckFailure:
        raise
    except Exception as exc:
        raise CheckFailure(query_id + "_QUERY_FAILED", original_class=type(exc).__name__) from None


def _all(conn, query_id: str, sql: str, params=None):
    try:
        cursor = conn.execute(sql, params) if params is not None else conn.execute(sql)
        return cursor.fetchall()
    except Exception as exc:
        raise CheckFailure(query_id + "_QUERY_FAILED", original_class=type(exc).__name__) from None


def _target_url(password: str, *, user: str) -> str:
    if not password:
        _fail("DATABASE_PASSWORD_EMPTY")
    # Quote the credential only; fixed target components are never user input.
    return (f"postgresql://{user}:{quote(password, safe='')}@"
            "aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&"
            f"sslrootcert={quote(os.environ['EOD_DATABASE_CA_FILE'], safe=':/\\')}")


def _adapter(password: str, *, user: str = "postgres.arnevqrwyrzkzucgehtc"):
    ca_file = os.environ.get("EOD_DATABASE_CA_FILE", "")
    if not ca_file or not Path(ca_file).is_absolute() or not Path(ca_file).is_file():
        _fail("CA_FILE_UNAVAILABLE")
    url = _target_url(password, user=user)
    parsed = urlsplit(url)
    if (parsed.hostname != "aws-1-eu-west-1.pooler.supabase.com" or parsed.port != 5432
            or parsed.path != "/postgres" or parsed.username != user):
        _fail("TARGET_CONSTRUCTION_MISMATCH")
    try:
        return _connection(url, ca_file)
    except Exception as exc:
        raise CheckFailure("ADAPTER_CONSTRUCTION_FAILED", original_class=type(exc).__name__) from None


def _verify_runtime_login(db) -> dict:
    """Verify the new login through the exact verified-TLS session-pooler target."""
    try:
        from psycopg.conninfo import conninfo_to_dict
        params = conninfo_to_dict(db.url)
        parsed = urlsplit(db.url)
    except Exception as exc:
        raise CheckFailure("RUNTIME_TARGET_PARSE_FAILED", original_class=type(exc).__name__) from None
    ca_file = os.environ.get("EOD_DATABASE_CA_FILE", "")
    try:
        target_ok = (parsed.hostname == DATABASE_HOST and parsed.port == DATABASE_PORT
                     and parsed.path == "/" + DATABASE_NAME and parsed.username == RUNTIME_POOLER_USER)
        tls_ok = params.get("sslmode") == "verify-full" and bool(params.get("sslrootcert"))
        ca_ok = bool(ca_file and Path(params["sslrootcert"]).resolve() == Path(ca_file).resolve())
    except Exception:
        target_ok = tls_ok = ca_ok = False
    if not target_ok: _fail("RUNTIME_TARGET_MISMATCH")
    if not tls_ok: _fail("RUNTIME_CLIENT_TLS_CONFIGURATION_INVALID")
    if not ca_ok: _fail("RUNTIME_CA_PATH_MISMATCH")
    with db.connection() as conn:
        conn.execute("BEGIN READ ONLY")
        if not bool(conn.pgconn.ssl_in_use): _fail("RUNTIME_CLIENT_TLS_NOT_ACTIVE")
        identity = _one(conn, "RUNTIME_LOGIN_Q01_IDENTITY", """SELECT
            current_database() AS database, current_user AS role,
            current_setting('search_path') AS search_path""")
        if identity["database"] != DATABASE_NAME or identity["role"] != RUNTIME_ROLE:
            _fail("RUNTIME_LOGIN_IDENTITY_MISMATCH")
        normalized_path = str(identity["search_path"]).casefold().replace(" ", "")
        if normalized_path != "pg_catalog,public,pg_temp":
            _fail("RUNTIME_EFFECTIVE_SEARCH_PATH_UNSAFE")
        upstream = _one(conn, "RUNTIME_LOGIN_Q02_UPSTREAM_TLS", """SELECT stat.ssl AS ssl
            FROM pg_catalog.pg_stat_ssl AS stat WHERE stat.pid=pg_catalog.pg_backend_pid()""")
        if upstream["ssl"] is not True: _fail("RUNTIME_UPSTREAM_TLS_NOT_ACTIVE")
        effective = _role_snapshot(conn)
    return {"database": identity["database"], "role": identity["role"],
            "search_path": identity["search_path"], "client_tls": "verify-full",
            "ca_path_match": True, "client_tls_active": True,
            "pooler_to_postgres_tls": True, "effective": effective}


def _set_password_with_libpq(conn, runtime_password: str) -> None:
    """Use libpq PQchangePassword so the server never receives the cleartext password."""
    if not isinstance(runtime_password, str) or len(runtime_password) < 32:
        _fail("RUNTIME_PASSWORD_TOO_WEAK")
    encryption = _one(conn, "CREATE_Q02_PASSWORD_ENCRYPTION", "SHOW password_encryption")
    if str(encryption.get("password_encryption", "")).casefold() != "scram-sha-256":
        _fail("SERVER_PASSWORD_ENCRYPTION_NOT_SCRAM_SHA256")
    try:
        from psycopg import pq
        if pq.version() < 170000:
            _fail("LIBPQ_SECURE_PASSWORD_CHANGE_UNAVAILABLE")
    except CheckFailure:
        raise
    except Exception as exc:
        raise CheckFailure("LIBPQ_VERSION_CHECK_FAILED", original_class=type(exc).__name__) from None
    changer = getattr(getattr(conn, "pgconn", None), "change_password", None)
    if not callable(changer):
        _fail("LIBPQ_SECURE_PASSWORD_CHANGE_UNAVAILABLE")
    try:
        # libpq computes the SCRAM verifier locally. Its native password-change API
        # sends only the verifier in ALTER USER; no verifier is returned to Python.
        changer(RUNTIME_ROLE.encode("ascii"), runtime_password.encode("utf-8"))
    except Exception as exc:
        raise CheckFailure("ROLE_PASSWORD_SET_FAILED", original_class=type(exc).__name__) from None


def _map_role_sql_error(exc: Exception) -> CheckFailure:
    """Map only allowlisted SQL assertion identifiers; never return server text."""
    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None)
    if isinstance(primary, str) and primary in SQL_ASSERTION_CODES:
        code = "ROLE_SQL_ASSERTION_" + SQL_ASSERTION_CODES[primary]
    elif getattr(diag, "sqlstate", None) == "P0001":
        code = "ROLE_SQL_ASSERTION_UNMAPPED"
    else:
        code = "ROLE_SETUP_SQL_FAILED"
    return CheckFailure(code, original_class=type(exc).__name__)


def _verify_application_schema(db) -> dict:
    verify_target_and_tls(db)
    try:
        marker, fingerprint, counts, metadata = post_migration(db, require_empty=True)
    except CheckFailure:
        raise
    except Exception as exc:
        raise CheckFailure("APPLICATION_SCHEMA_VERIFICATION_FAILED", original_class=type(exc).__name__) from None
    if marker != "POST_MIGRATION_SCHEMA=PASS":
        _fail("APPLICATION_SCHEMA_MARKER_INVALID")
    if fingerprint != EXPECTED_SCHEMA_SHA256:
        _fail("APPLICATION_SCHEMA_FINGERPRINT_MISMATCH")
    if metadata != EXPECTED_METADATA_SHA256:
        _fail("MIGRATION_METADATA_FINGERPRINT_MISMATCH")
    if counts != {"batches": 0, "updates": 0, "manual_corrections": 0, "eod_sessions": 0}:
        _fail("APPLICATION_DATA_NOT_EMPTY")
    return {"schema": fingerprint, "metadata": metadata, "counts": counts}


def _role_snapshot(conn) -> dict:
    role = _one(conn, "ROLE_Q01_STATE", """SELECT r.oid AS oid, r.rolcanlogin AS can_login,
        r.rolsuper AS is_superuser, r.rolcreatedb AS can_create_database,
        r.rolcreaterole AS can_create_role, r.rolreplication AS can_replicate,
        r.rolbypassrls AS bypass_rls, r.rolinherit AS inherits, r.rolconfig AS settings
        FROM pg_catalog.pg_roles AS r WHERE r.rolname=%s""", (RUNTIME_ROLE,))
    memberships = _all(conn, "ROLE_Q02_MEMBERSHIPS", """SELECT granted.rolname AS granted_role,
        member_role.rolname AS member_role, membership.admin_option AS admin_option
        FROM pg_catalog.pg_auth_members AS membership
        JOIN pg_catalog.pg_roles AS granted ON granted.oid=membership.roleid
        JOIN pg_catalog.pg_roles AS member_role ON member_role.oid=membership.member
        WHERE membership.member=%s ORDER BY granted.rolname""", (role["oid"],))
    owners = _all(conn, "ROLE_Q03_OWNERSHIP", """SELECT owner.object_kind AS object_kind, owner.object_name AS object_name
        FROM (
          SELECT 'database'::text AS object_kind, d.datname AS object_name FROM pg_catalog.pg_database AS d WHERE d.datdba=%s
          UNION ALL SELECT 'schema', n.nspname FROM pg_catalog.pg_namespace AS n WHERE n.nspowner=%s
          UNION ALL SELECT CASE c.relkind WHEN 'S' THEN 'sequence' ELSE 'relation' END, n.nspname || '.' || c.relname
            FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace WHERE c.relowner=%s
          UNION ALL SELECT 'routine', n.nspname || '.' || p.proname FROM pg_catalog.pg_proc AS p
            JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace WHERE p.proowner=%s
          UNION ALL SELECT 'type', n.nspname || '.' || t.typname FROM pg_catalog.pg_type AS t
            JOIN pg_catalog.pg_namespace AS n ON n.oid=t.typnamespace WHERE t.typowner=%s
        ) AS owner ORDER BY owner.object_kind,owner.object_name""",
        (role["oid"],) * 5)
    if (not role["can_login"] or role["is_superuser"] or role["can_create_database"]
            or role["can_create_role"] or role["can_replicate"] or role["bypass_rls"]
            or role["inherits"] or memberships or owners):
        details = []
        if memberships:
            details.extend("membership:" + re.sub(r"[^A-Za-z0-9_.:-]", "_", str(row["granted_role"])) for row in memberships)
        if owners:
            details.extend("owner:" + re.sub(r"[^A-Za-z0-9_.:-]", "_", str(row["object_kind"])) + ":"
                           + re.sub(r"[^A-Za-z0-9_.:-]", "_", str(row["object_name"])) for row in owners)
        if not role["can_login"]: details.append("can_login=false")
        if role["is_superuser"]: details.append("superuser=true")
        if role["can_create_database"]: details.append("createdb=true")
        if role["can_create_role"]: details.append("createrole=true")
        if role["can_replicate"]: details.append("replication=true")
        if role["bypass_rls"]: details.append("bypassrls=true")
        if role["inherits"]: details.append("inherit=true")
        _fail("RUNTIME_ROLE_ATTRIBUTES_MEMBERSHIP_OR_OWNERSHIP_UNSAFE", details=",".join(details))
    search_path_settings = [str(setting).casefold().replace(" ", "") for setting in (role["settings"] or [])
                           if str(setting).casefold().startswith("search_path=")]
    if search_path_settings != ["search_path=pg_catalog,public,pg_temp"]:
        _fail("RUNTIME_SEARCH_PATH_UNSAFE", details="settings=" + ",".join(search_path_settings or ["missing"]))
    database = _one(conn, "ROLE_Q04_DATABASE_PRIVILEGES", """SELECT
        pg_catalog.has_database_privilege(%s,'postgres','CONNECT') AS can_connect,
        pg_catalog.has_database_privilege(%s,'postgres','CREATE') AS can_create,
        pg_catalog.has_database_privilege(%s,'postgres','TEMP') AS can_temp""",
        (RUNTIME_ROLE,) * 3)
    schema = _one(conn, "ROLE_Q05_SCHEMA_PRIVILEGES", """SELECT
        pg_catalog.has_schema_privilege(%s,'public','USAGE') AS can_use,
        pg_catalog.has_schema_privilege(%s,'public','CREATE') AS can_create""", (RUNTIME_ROLE,) * 2)
    direct_database = _all(conn, "ROLE_Q08_DIRECT_DATABASE_ACL", """SELECT acl.privilege_type AS privilege
        FROM pg_catalog.pg_database AS d CROSS JOIN LATERAL pg_catalog.aclexplode(
          COALESCE(d.datacl,pg_catalog.acldefault('d',d.datdba))) AS acl
        WHERE d.datname='postgres' AND acl.grantee=%s ORDER BY acl.privilege_type""", (role["oid"],))
    direct_database_privileges = {row["privilege"] for row in direct_database}
    if (not database["can_connect"] or database["can_create"] or not database["can_temp"]
            or direct_database_privileges != {"CONNECT"} or not schema["can_use"] or schema["can_create"]):
        _fail("RUNTIME_DATABASE_OR_SCHEMA_PRIVILEGES_UNSAFE", details=(
            f"db_connect={database['can_connect']},db_create={database['can_create']},"
            f"db_temp_effective={database['can_temp']},db_direct={','.join(sorted(direct_database_privileges))},"
            f"schema_usage={schema['can_use']},schema_create={schema['can_create']}"))
    table_privileges = {}
    for table, allowed in RUNTIME_TABLES.items():
        row = _one(conn, "ROLE_Q06_TABLE_" + table.upper(), """SELECT
            pg_catalog.has_table_privilege(%s,%s,'SELECT') AS can_select,
            pg_catalog.has_table_privilege(%s,%s,'INSERT') AS can_insert,
            pg_catalog.has_table_privilege(%s,%s,'UPDATE') AS can_update,
            pg_catalog.has_table_privilege(%s,%s,'DELETE') AS can_delete,
            pg_catalog.has_table_privilege(%s,%s,'TRUNCATE') AS can_truncate,
            pg_catalog.has_table_privilege(%s,%s,'REFERENCES') AS can_reference,
            pg_catalog.has_table_privilege(%s,%s,'TRIGGER') AS can_trigger""",
            tuple(x for _ in range(7) for x in (RUNTIME_ROLE, "public." + table)))
        all_privs = {"SELECT": row["can_select"], "INSERT": row["can_insert"], "UPDATE": row["can_update"],
                     "DELETE": row["can_delete"], "TRUNCATE": row["can_truncate"],
                     "REFERENCES": row["can_reference"], "TRIGGER": row["can_trigger"]}
        if {key for key, value in all_privs.items() if value} != allowed:
            actual = ",".join(sorted(key for key, value in all_privs.items() if value)) or "NONE"
            _fail("RUNTIME_TABLE_PRIVILEGES_MISMATCH_" + table.upper(), details=f"table={table},effective={actual}")
        table_privileges[table] = sorted(allowed)
    sequence_privileges = {}
    for sequence, allowed in RUNTIME_SEQUENCES.items():
        row = _one(conn, "ROLE_Q07_SEQUENCE_" + sequence.upper(), """SELECT
            pg_catalog.has_sequence_privilege(%s,%s,'USAGE') AS can_use,
            pg_catalog.has_sequence_privilege(%s,%s,'SELECT') AS can_select,
            pg_catalog.has_sequence_privilege(%s,%s,'UPDATE') AS can_update""",
            (RUNTIME_ROLE, "public." + sequence) * 3)
        all_privs = {"USAGE": row["can_use"], "SELECT": row["can_select"], "UPDATE": row["can_update"]}
        if {key for key, value in all_privs.items() if value} != allowed:
            actual = ",".join(sorted(key for key, value in all_privs.items() if value)) or "NONE"
            _fail("RUNTIME_SEQUENCE_PRIVILEGES_MISMATCH_" + sequence.upper(), details=f"sequence={sequence},effective={actual}")
        sequence_privileges[sequence] = sorted(allowed)
    direct_functions = _all(conn, "ROLE_Q09_DIRECT_FUNCTION_ACL", """SELECT proc.proname AS function_name,
        acl.privilege_type AS privilege FROM pg_catalog.pg_proc AS proc
        JOIN pg_catalog.pg_namespace AS ns ON ns.oid=proc.pronamespace
        CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(proc.proacl,
          pg_catalog.acldefault('f',proc.proowner))) AS acl
        WHERE ns.nspname='public' AND acl.grantee=%s ORDER BY proc.proname""", (role["oid"],))
    if direct_functions:
        _fail("RUNTIME_DIRECT_FUNCTION_PRIVILEGE_UNNECESSARY", details=",".join(
            str(row["function_name"]) + ":" + str(row["privilege"]) for row in direct_functions))
    return {"database": dict(database), "direct_database_privileges": sorted(direct_database_privileges), "schema": dict(schema), "tables": table_privileges,
            "sequences": sequence_privileges, "memberships": [], "ownership": []}


def _public_grants(conn) -> list[dict]:
    conflicts = []
    rows = _all(conn, "PUBLIC_Q01_DATABASE_ACL", """SELECT d.datname AS object_name, acl.privilege_type AS privilege,
        CASE WHEN d.datacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
        FROM pg_catalog.pg_database AS d CROSS JOIN LATERAL pg_catalog.aclexplode(
          COALESCE(d.datacl,pg_catalog.acldefault('d',d.datdba))) AS acl
        WHERE d.datname='postgres' AND acl.grantee=0 ORDER BY acl.privilege_type""")
    database = {row["privilege"] for row in rows}
    conflicts.extend("database:postgres:" + str(privilege)
                     for privilege in sorted(database - {"CONNECT", "TEMPORARY"}))
    conflicts.extend("database:postgres:TEMPORARY_ORIGIN_" + str(row["origin"])
                     for row in rows if row["privilege"] == "TEMPORARY" and row["origin"] != "explicit_acl")
    if "TEMPORARY" not in database:
        conflicts.append("database:postgres:TEMPORARY_APPROVED_PUBLIC_GRANT_MISSING")
    rows = _all(conn, "PUBLIC_Q02_SCHEMA_ACL", """SELECT n.nspname AS object_name, acl.privilege_type AS privilege
        FROM pg_catalog.pg_namespace AS n CROSS JOIN LATERAL pg_catalog.aclexplode(
          COALESCE(n.nspacl,pg_catalog.acldefault('n',n.nspowner))) AS acl
        WHERE n.nspname='public' AND acl.grantee=0 ORDER BY acl.privilege_type""")
    conflicts.extend("schema:public:" + str(row["privilege"]) for row in rows if row["privilege"] != "USAGE")
    rows = _all(conn, "PUBLIC_Q03_APPLICATION_OBJECT_ACL", """SELECT n.nspname || '.' || c.relname AS object_name,
        acl.privilege_type AS privilege FROM pg_catalog.pg_class AS c
        JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace
        CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(c.relacl,pg_catalog.acldefault(
          CASE WHEN c.relkind='S' THEN 'S'::"char" ELSE 'r'::"char" END,c.relowner))) AS acl
        WHERE n.nspname='public' AND c.relname IN
          ('batches','updates','manual_corrections','eod_sessions','eod_schema_migrations',
           'updates_id_seq','manual_corrections_id_seq') AND acl.grantee=0
        ORDER BY c.relname,acl.privilege_type""")
    conflicts.extend("object:" + re.sub(r"[^A-Za-z0-9_.:-]", "_", str(row["object_name"])) + ":" + str(row["privilege"])
                     for row in rows)
    rows = _all(conn, "PUBLIC_Q04_FUNCTION_ACL", """SELECT
        n.nspname || '.' || p.proname || '(' || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')' AS function_name,
        acl.privilege_type AS privilege, CASE WHEN p.proacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
        FROM pg_catalog.pg_proc AS p JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace
        CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) AS acl
        WHERE n.nspname='public' AND acl.grantee=0 ORDER BY p.proname,pg_catalog.pg_get_function_identity_arguments(p.oid)""")
    expected_function = f"public.{APPEND_ONLY_FUNCTION}()"
    for row in rows:
        if (row["function_name"] != expected_function or row["privilege"] != "EXECUTE"
                or row["origin"] != "explicit_acl"):
            conflicts.append("function:" + re.sub(r"[^A-Za-z0-9_.:-]", "_", str(row["function_name"])) + ":" + str(row["privilege"]))
    if not any(row["function_name"] == expected_function and row["privilege"] == "EXECUTE"
               and row["origin"] == "explicit_acl" for row in rows):
        conflicts.append("function:APPROVED_TRIGGER_EXECUTE_ACL_MISSING")
    if conflicts:
        first_kind = conflicts[0].split(":", 1)[0]
        code = {"database": "PUBLIC_DATABASE_PRIVILEGE_CONFLICT", "schema": "PUBLIC_SCHEMA_PRIVILEGE_CONFLICT",
                "object": "PUBLIC_APPLICATION_OBJECT_PRIVILEGE_CONFLICT",
                "function": "PUBLIC_FUNCTION_PRIVILEGE_CONFLICT"}[first_kind]
        _fail(code, details=";".join(conflicts))
    return conflicts


def _public_acl_fingerprint(conn) -> str:
    """Fingerprint the observed PUBLIC ACLs without returning ACL contents to logs."""
    queries = (
        ("PUBLIC_FP_Q01_DATABASE", """SELECT 'database' AS kind, d.datname AS object_name,
            acl.privilege_type AS privilege, CASE WHEN d.datacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
            FROM pg_catalog.pg_database AS d CROSS JOIN LATERAL pg_catalog.aclexplode(
              COALESCE(d.datacl,pg_catalog.acldefault('d',d.datdba))) AS acl
            WHERE d.datname='postgres' AND acl.grantee=0 ORDER BY acl.privilege_type"""),
        ("PUBLIC_FP_Q02_SCHEMA", """SELECT 'schema' AS kind, n.nspname AS object_name,
            acl.privilege_type AS privilege, CASE WHEN n.nspacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
            FROM pg_catalog.pg_namespace AS n CROSS JOIN LATERAL pg_catalog.aclexplode(
              COALESCE(n.nspacl,pg_catalog.acldefault('n',n.nspowner))) AS acl
            WHERE n.nspname='public' AND acl.grantee=0 ORDER BY acl.privilege_type"""),
        ("PUBLIC_FP_Q03_RELATIONS", """SELECT 'relation' AS kind, n.nspname || '.' || c.relname AS object_name,
            acl.privilege_type AS privilege, CASE WHEN c.relacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
            FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(c.relacl,pg_catalog.acldefault(
              CASE WHEN c.relkind='S' THEN 'S'::\"char\" ELSE 'r'::\"char\" END,c.relowner))) AS acl
            WHERE n.nspname='public' AND c.relkind IN ('r','p','S','v','m','f') AND acl.grantee=0
            ORDER BY c.relname,acl.privilege_type"""),
        ("PUBLIC_FP_Q04_FUNCTIONS", """SELECT 'function' AS kind,
            n.nspname || '.' || p.proname || '(' || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')' AS object_name,
            acl.privilege_type AS privilege, CASE WHEN p.proacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
            FROM pg_catalog.pg_proc AS p JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) AS acl
            WHERE n.nspname='public' AND acl.grantee=0
            ORDER BY p.proname,pg_catalog.pg_get_function_identity_arguments(p.oid),acl.privilege_type"""),
    )
    snapshot = []
    for query_id, sql_text in queries:
        snapshot.extend(dict(row) for row in _all(conn, query_id, sql_text))
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _guard_metadata_failures(functions: list[dict], triggers: list[dict]) -> list[str]:
    failures = []
    expected_name = f"public.{APPEND_ONLY_FUNCTION}()"
    functions = list({function.get("function_oid", function.get("function_name")): function for function in functions}.values())
    if len(functions) != 1:
        failures.append("FUNCTION_COUNT_MISMATCH")
    else:
        function = functions[0]
        source = _normalize_guard_source(function.get("source", ""))
        definition = _normalize_guard_source(function.get("definition", ""))
        if function.get("function_name") != expected_name: failures.append("FUNCTION_NAME_OR_SCHEMA_MISMATCH")
        if function.get("identity_arguments") != "": failures.append("FUNCTION_SIGNATURE_MISMATCH")
        if function.get("result_type") != "trigger": failures.append("FUNCTION_RETURN_TYPE_MISMATCH")
        if function.get("language") != "plpgsql": failures.append("FUNCTION_LANGUAGE_MISMATCH")
        if function.get("security_definer") is not False: failures.append("FUNCTION_SECURITY_DEFINER_NOT_ALLOWED")
        if source != APPEND_ONLY_FUNCTION_SOURCE: failures.append("FUNCTION_SOURCE_MISMATCH")
        if (f"function {expected_name} returns trigger" not in definition
                or "language plpgsql" not in definition
                or "security definer" in definition
                or APPEND_ONLY_FUNCTION_SOURCE not in definition):
            failures.append("FUNCTION_DEFINITION_MISMATCH")
    expected = {"manual_corrections_no_update": "UPDATE", "manual_corrections_no_delete": "DELETE"}
    if {str(row.get("trigger_name")) for row in triggers} != set(expected):
        failures.append("TRIGGER_NAME_SET_MISMATCH")
    for trigger in triggers:
        name = str(trigger.get("trigger_name"))
        if name not in expected:
            continue
        definition = str(trigger.get("definition", "")).upper()
        if trigger.get("table_name") != "manual_corrections": failures.append("TRIGGER_TABLE_MISMATCH_" + name.upper())
        if trigger.get("function_schema") != "public" or trigger.get("function_name") != APPEND_ONLY_FUNCTION:
            failures.append("TRIGGER_FUNCTION_MISMATCH_" + name.upper())
        if trigger.get("identity_arguments") != "": failures.append("TRIGGER_FUNCTION_SIGNATURE_MISMATCH_" + name.upper())
        if trigger.get("enabled") != "O": failures.append("TRIGGER_NOT_ENABLED_" + name.upper())
        if "BEFORE" not in definition or expected[name] not in definition:
            failures.append("TRIGGER_OPERATION_MISMATCH_" + name.upper())
    return failures


def _normalize_guard_source(value) -> str:
    """Match SQL's ASCII POSIX-whitespace collapse, outer trim and lowercase."""
    text = str(value)
    return re.sub(r"[ \t\n\r\f\v]+", " ", text).strip(" ").lower()


def _verify_correction_guard(conn) -> None:
    functions = _all(conn, "GUARD_Q01_FUNCTION", """SELECT
        n.nspname || '.' || p.proname || '(' || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')' AS function_name,
        pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        pg_catalog.pg_get_function_result(p.oid) AS result_type, p.prosecdef AS security_definer,
        lang.lanname AS language, p.prosrc AS source, pg_catalog.pg_get_functiondef(p.oid) AS definition
        FROM pg_catalog.pg_proc AS p JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace
        JOIN pg_catalog.pg_language AS lang ON lang.oid=p.prolang
        WHERE n.nspname='public' AND p.proname=%s ORDER BY pg_catalog.pg_get_function_identity_arguments(p.oid)""",
        (APPEND_ONLY_FUNCTION,))
    triggers = _all(conn, "GUARD_Q02_TRIGGERS", """SELECT rel.relname AS table_name, trig.tgname AS trigger_name,
        trig.tgenabled AS enabled, function_ns.nspname AS function_schema, proc.proname AS function_name,
        pg_catalog.pg_get_function_identity_arguments(proc.oid) AS identity_arguments,
        pg_catalog.pg_get_triggerdef(trig.oid) AS definition
        FROM pg_catalog.pg_trigger AS trig JOIN pg_catalog.pg_class AS rel ON rel.oid=trig.tgrelid
        JOIN pg_catalog.pg_namespace AS rel_ns ON rel_ns.oid=rel.relnamespace
        JOIN pg_catalog.pg_proc AS proc ON proc.oid=trig.tgfoid
        JOIN pg_catalog.pg_namespace AS function_ns ON function_ns.oid=proc.pronamespace
        WHERE rel_ns.nspname='public' AND NOT trig.tgisinternal ORDER BY rel.relname,trig.tgname""")
    failures = _guard_metadata_failures(functions, triggers)
    if failures:
        _fail("APPEND_ONLY_GUARD_FUNCTION_OR_TRIGGER_MISMATCH", details=",".join(failures))


def privilege_inventory(db) -> dict:
    """Read-only collection of every relevant effective and ACL grant."""
    schema = _verify_application_schema(db)
    with db.connection() as conn:
        conn.execute("BEGIN READ ONLY")
        role_rows = _all(conn, "INVENTORY_Q01_ROLE", """SELECT r.oid AS oid, r.rolname AS name,
            r.rolcanlogin AS can_login, r.rolsuper AS is_superuser,
            r.rolcreatedb AS can_create_database, r.rolcreaterole AS can_create_role,
            r.rolreplication AS can_replicate, r.rolbypassrls AS bypass_rls, r.rolinherit AS inherits,
            r.rolconfig AS settings
            FROM pg_catalog.pg_roles AS r WHERE r.rolname=%s""", (RUNTIME_ROLE,))
        role = role_rows[0] if role_rows else None
        role_oid = role["oid"] if role else 0
        memberships = _all(conn, "INVENTORY_Q02_MEMBERSHIPS", """SELECT
            CASE WHEN membership.member=%s THEN 'runtime_member_of' ELSE 'role_contains_runtime' END AS direction,
            granted.rolname AS granted_role, member_role.rolname AS member_role,
            membership.admin_option AS admin_option
            FROM pg_catalog.pg_auth_members AS membership
            JOIN pg_catalog.pg_roles AS granted ON granted.oid=membership.roleid
            JOIN pg_catalog.pg_roles AS member_role ON member_role.oid=membership.member
            WHERE membership.member=%s OR membership.roleid=%s
            ORDER BY membership.member,membership.roleid""", (role_oid, role_oid, role_oid)) if role else []
        owners = _all(conn, "INVENTORY_Q03_OWNERSHIP", """SELECT owner.object_kind AS object_kind, owner.object_name AS object_name
            FROM (
              SELECT 'database'::text AS object_kind, d.datname AS object_name FROM pg_catalog.pg_database AS d WHERE d.datdba=%s
              UNION ALL SELECT 'schema', n.nspname FROM pg_catalog.pg_namespace AS n WHERE n.nspowner=%s
              UNION ALL SELECT CASE c.relkind WHEN 'S' THEN 'sequence' ELSE 'relation' END, n.nspname || '.' || c.relname
                FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace WHERE c.relowner=%s
              UNION ALL SELECT 'routine', n.nspname || '.' || p.proname FROM pg_catalog.pg_proc AS p
                JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace WHERE p.proowner=%s
              UNION ALL SELECT 'type', n.nspname || '.' || t.typname FROM pg_catalog.pg_type AS t
                JOIN pg_catalog.pg_namespace AS n ON n.oid=t.typnamespace WHERE t.typowner=%s
            ) AS owner ORDER BY owner.object_kind,owner.object_name""", (role_oid,) * 5) if role else []
        database_acl = _all(conn, "INVENTORY_Q04_DATABASE_ACL", """SELECT
            COALESCE(grantee.rolname,'PUBLIC') AS grantee, acl.privilege_type AS privilege,
            CASE WHEN d.datacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
            FROM pg_catalog.pg_database AS d CROSS JOIN LATERAL pg_catalog.aclexplode(
              COALESCE(d.datacl,pg_catalog.acldefault('d',d.datdba))) AS acl
            LEFT JOIN pg_catalog.pg_roles AS grantee ON grantee.oid=acl.grantee
            WHERE d.datname='postgres' AND (acl.grantee=0 OR acl.grantee=%s)
            ORDER BY grantee,acl.privilege_type""", (role_oid,))
        schema_acl = _all(conn, "INVENTORY_Q05_SCHEMA_ACL", """SELECT
            COALESCE(grantee.rolname,'PUBLIC') AS grantee, acl.privilege_type AS privilege,
            CASE WHEN n.nspacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
            FROM pg_catalog.pg_namespace AS n CROSS JOIN LATERAL pg_catalog.aclexplode(
              COALESCE(n.nspacl,pg_catalog.acldefault('n',n.nspowner))) AS acl
            LEFT JOIN pg_catalog.pg_roles AS grantee ON grantee.oid=acl.grantee
            WHERE n.nspname='public' AND (acl.grantee=0 OR acl.grantee=%s)
            ORDER BY grantee,acl.privilege_type""", (role_oid,))
        object_acl = _all(conn, "INVENTORY_Q06_APPLICATION_OBJECT_ACL", """SELECT
            n.nspname || '.' || c.relname AS object_name,
            CASE WHEN c.relkind='S' THEN 'sequence' ELSE 'table' END AS object_kind,
            COALESCE(grantee.rolname,'PUBLIC') AS grantee, acl.privilege_type AS privilege,
            CASE WHEN c.relacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
            FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(c.relacl,pg_catalog.acldefault(
              CASE WHEN c.relkind='S' THEN 'S'::"char" ELSE 'r'::"char" END,c.relowner))) AS acl
            LEFT JOIN pg_catalog.pg_roles AS grantee ON grantee.oid=acl.grantee
            WHERE n.nspname='public' AND c.relkind IN ('r','p','S') AND c.relname IN
              ('batches','updates','manual_corrections','eod_sessions','eod_schema_migrations',
               'updates_id_seq','manual_corrections_id_seq') AND (acl.grantee=0 OR acl.grantee=%s)
            ORDER BY c.relname,grantee,acl.privilege_type""", (role_oid,))
        functions = _all(conn, "INVENTORY_Q07_FUNCTION_ACL", """SELECT
            p.oid AS function_oid, n.nspname || '.' || p.proname || '(' ||
              pg_catalog.pg_get_function_identity_arguments(p.oid) || ')' AS function_name,
            pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity_arguments,
            pg_catalog.pg_get_function_result(p.oid) AS result_type, p.prosrc AS source,
            pg_catalog.pg_get_functiondef(p.oid) AS definition,
            p.prosecdef AS security_definer, lang.lanname AS language,
            COALESCE(grantee.rolname,'PUBLIC') AS grantee, acl.privilege_type AS privilege,
            CASE WHEN p.proacl IS NULL THEN 'catalog_default' ELSE 'explicit_acl' END AS origin
            FROM pg_catalog.pg_proc AS p JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_language AS lang ON lang.oid=p.prolang
            CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) AS acl
            LEFT JOIN pg_catalog.pg_roles AS grantee ON grantee.oid=acl.grantee
            WHERE n.nspname='public' AND (acl.grantee=0 OR acl.grantee=%s)
            ORDER BY p.proname,pg_catalog.pg_get_function_identity_arguments(p.oid),grantee""", (role_oid,))
        triggers = _all(conn, "INVENTORY_Q08_TRIGGERS", """SELECT rel.relname AS table_name,
            trig.tgname AS trigger_name, trig.tgenabled AS enabled,
            function_ns.nspname AS function_schema, proc.proname AS function_name,
            pg_catalog.pg_get_function_identity_arguments(proc.oid) AS identity_arguments,
            pg_catalog.pg_get_triggerdef(trig.oid) AS definition
            FROM pg_catalog.pg_trigger AS trig JOIN pg_catalog.pg_class AS rel ON rel.oid=trig.tgrelid
            JOIN pg_catalog.pg_namespace AS ns ON ns.oid=rel.relnamespace
            JOIN pg_catalog.pg_proc AS proc ON proc.oid=trig.tgfoid
            JOIN pg_catalog.pg_namespace AS function_ns ON function_ns.oid=proc.pronamespace
            WHERE ns.nspname='public' AND NOT trig.tgisinternal ORDER BY rel.relname,trig.tgname""")
        effective = None
        if role:
            db_effective = _one(conn, "INVENTORY_Q09_DATABASE_EFFECTIVE", """SELECT
                pg_catalog.has_database_privilege(%s,'postgres','CONNECT') AS can_connect,
                pg_catalog.has_database_privilege(%s,'postgres','CREATE') AS can_create,
                pg_catalog.has_database_privilege(%s,'postgres','TEMP') AS can_temp""", (RUNTIME_ROLE,) * 3)
            schema_effective = _one(conn, "INVENTORY_Q10_SCHEMA_EFFECTIVE", """SELECT
                pg_catalog.has_schema_privilege(%s,'public','USAGE') AS can_use,
                pg_catalog.has_schema_privilege(%s,'public','CREATE') AS can_create""", (RUNTIME_ROLE,) * 2)
            table_effective = {}
            for table in RUNTIME_TABLES:
                row = _one(conn, "INVENTORY_Q11_TABLE_" + table.upper(), """SELECT
                    pg_catalog.has_table_privilege(%s,%s,'SELECT') AS can_select,
                    pg_catalog.has_table_privilege(%s,%s,'INSERT') AS can_insert,
                    pg_catalog.has_table_privilege(%s,%s,'UPDATE') AS can_update,
                    pg_catalog.has_table_privilege(%s,%s,'DELETE') AS can_delete,
                    pg_catalog.has_table_privilege(%s,%s,'TRUNCATE') AS can_truncate,
                    pg_catalog.has_table_privilege(%s,%s,'REFERENCES') AS can_reference,
                    pg_catalog.has_table_privilege(%s,%s,'TRIGGER') AS can_trigger""",
                    tuple(x for _ in range(7) for x in (RUNTIME_ROLE, "public." + table)))
                table_effective[table] = [key for key, value in {
                    "SELECT": row["can_select"], "INSERT": row["can_insert"], "UPDATE": row["can_update"],
                    "DELETE": row["can_delete"], "TRUNCATE": row["can_truncate"],
                    "REFERENCES": row["can_reference"], "TRIGGER": row["can_trigger"],
                }.items() if value]
            sequence_effective = {}
            for sequence in RUNTIME_SEQUENCES:
                row = _one(conn, "INVENTORY_Q12_SEQUENCE_" + sequence.upper(), """SELECT
                    pg_catalog.has_sequence_privilege(%s,%s,'USAGE') AS can_use,
                    pg_catalog.has_sequence_privilege(%s,%s,'SELECT') AS can_select,
                    pg_catalog.has_sequence_privilege(%s,%s,'UPDATE') AS can_update""",
                    (RUNTIME_ROLE, "public." + sequence) * 3)
                sequence_effective[sequence] = [key for key, value in {
                    "USAGE": row["can_use"], "SELECT": row["can_select"], "UPDATE": row["can_update"],
                }.items() if value]
            function_effective = _all(conn, "INVENTORY_Q13_FUNCTION_EFFECTIVE", """SELECT
                n.nspname || '.' || p.proname || '(' || pg_catalog.pg_get_function_identity_arguments(p.oid) || ')' AS function_name,
                pg_catalog.has_function_privilege(%s,p.oid,'EXECUTE') AS can_execute
                FROM pg_catalog.pg_proc AS p JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace
                WHERE n.nspname='public' ORDER BY p.proname,pg_catalog.pg_get_function_identity_arguments(p.oid)""", (RUNTIME_ROLE,))
            effective = {"database": dict(db_effective), "schema": dict(schema_effective),
                         "tables": table_effective, "sequences": sequence_effective,
                         "functions": [{"name": row["function_name"], "execute": bool(row["can_execute"])}
                                       for row in function_effective]}
    public_database = sorted(row["privilege"] for row in database_acl if row["grantee"] == "PUBLIC")
    public_schema = sorted(row["privilege"] for row in schema_acl if row["grantee"] == "PUBLIC")
    guard_functions = {}
    for function in functions:
        guard_functions.setdefault(function["function_oid"], function)
    guard_failures = _guard_metadata_failures(list(guard_functions.values()), triggers)
    approved_public_function_execute = [row for row in functions
        if row["grantee"] == "PUBLIC" and row["privilege"] == "EXECUTE"
        and row["function_name"] == f"public.{APPEND_ONLY_FUNCTION}()"]
    approved_public_temp = any(row["grantee"] == "PUBLIC" and row["privilege"] == "TEMPORARY"
                               for row in database_acl)
    strict_conflicts = []
    for privilege in public_database:
        if privilege not in {"CONNECT", "TEMPORARY"}:
            strict_conflicts.append("PUBLIC_DATABASE_" + privilege)
    if any(row["grantee"] == "PUBLIC" and row["privilege"] == "TEMPORARY" and row["origin"] != "explicit_acl"
           for row in database_acl):
        strict_conflicts.append("PUBLIC_DATABASE_TEMPORARY_ORIGIN_UNEXPECTED")
    for privilege in public_schema:
        if privilege != "USAGE": strict_conflicts.append("PUBLIC_SCHEMA_" + privilege)
    for row in object_acl:
        if row["grantee"] == "PUBLIC":
            strict_conflicts.append("PUBLIC_" + row["object_kind"].upper() + "_" + row["object_name"].replace("public.", "").upper() + "_" + row["privilege"])
    for row in functions:
        if row["grantee"] == "PUBLIC" and (row["function_name"] != f"public.{APPEND_ONLY_FUNCTION}()" or row["privilege"] != "EXECUTE"):
            strict_conflicts.append("PUBLIC_FUNCTION_EXECUTE_EXPLICIT_" + re.sub(r"[^A-Za-z0-9_]", "_", row["function_name"]).upper())
        if (row["grantee"] == "PUBLIC" and row["function_name"] == f"public.{APPEND_ONLY_FUNCTION}()"
                and (row["privilege"] != "EXECUTE" or row["origin"] != "explicit_acl")):
            strict_conflicts.append("PUBLIC_TRIGGER_FUNCTION_ACL_ORIGIN_OR_PRIVILEGE_UNEXPECTED")
        if role and row["grantee"] == RUNTIME_ROLE:
            strict_conflicts.append("RUNTIME_FUNCTION_EXECUTE_DIRECT_" + re.sub(r"[^A-Za-z0-9_]", "_", row["function_name"]).upper())
    if memberships: strict_conflicts.append("RUNTIME_ROLE_MEMBERSHIP_PRESENT")
    if owners: strict_conflicts.append("RUNTIME_ROLE_OWNERSHIP_PRESENT")
    if role:
        if not role["can_login"]: strict_conflicts.append("RUNTIME_ROLE_CANNOT_LOGIN")
        if role["is_superuser"]: strict_conflicts.append("RUNTIME_ROLE_SUPERUSER")
        if role["can_create_database"]: strict_conflicts.append("RUNTIME_ROLE_CREATEDB")
        if role["can_create_role"]: strict_conflicts.append("RUNTIME_ROLE_CREATEROLE")
        if role["can_replicate"]: strict_conflicts.append("RUNTIME_ROLE_REPLICATION")
        if role["bypass_rls"]: strict_conflicts.append("RUNTIME_ROLE_BYPASSRLS")
        if role["inherits"]: strict_conflicts.append("RUNTIME_ROLE_INHERIT_FLAG")
    if role and effective:
        if effective["database"]["can_create"]: strict_conflicts.append("RUNTIME_DATABASE_CREATE_EFFECTIVE")
        direct_db = {row["privilege"] for row in database_acl if row["grantee"] == RUNTIME_ROLE}
        if direct_db != {"CONNECT"}: strict_conflicts.append("RUNTIME_DIRECT_DATABASE_PRIVILEGE_MISMATCH")
        if effective["schema"]["can_create"]: strict_conflicts.append("RUNTIME_SCHEMA_CREATE_EFFECTIVE")
        for table, privileges in effective["tables"].items():
            if set(privileges) != RUNTIME_TABLES[table]: strict_conflicts.append("RUNTIME_TABLE_PRIVILEGE_MISMATCH_" + table.upper())
        for sequence, privileges in effective["sequences"].items():
            if set(privileges) != RUNTIME_SEQUENCES[sequence]: strict_conflicts.append("RUNTIME_SEQUENCE_PRIVILEGE_MISMATCH_" + sequence.upper())
        for setting in (role.get("settings") or []):
            if str(setting).casefold().replace(" ", "") == "search_path=pg_catalog,public,pg_temp":
                break
        else:
            strict_conflicts.append("RUNTIME_SEARCH_PATH_UNSAFE")
    strict_conflicts.extend("APPEND_ONLY_GUARD_" + failure for failure in guard_failures)
    if not approved_public_temp: strict_conflicts.append("PUBLIC_DATABASE_TEMPORARY_APPROVED_GRANT_MISSING")
    if not approved_public_function_execute: strict_conflicts.append("PUBLIC_TRIGGER_FUNCTION_EXECUTE_APPROVED_GRANT_MISSING")
    return {"application_schema": schema, "runtime_role": dict(role) if role else {"name": RUNTIME_ROLE, "exists": False},
            "memberships": memberships, "ownership": owners,
            "expected_runtime_privileges": {"database": ["CONNECT"], "schema": ["USAGE"],
                "tables": {name: sorted(privileges) for name, privileges in RUNTIME_TABLES.items()},
                "sequences": {name: sorted(privileges) for name, privileges in RUNTIME_SEQUENCES.items()},
                "disallowed_correction_history_privileges": ["UPDATE", "DELETE", "TRUNCATE", "TRIGGER"],
                "eod_schema_migrations_privileges": []},
            "database_acl": database_acl, "schema_acl": schema_acl,
            "application_object_acl": object_acl, "functions": functions, "triggers": triggers,
            "effective_runtime_privileges": effective,
            "approved_public_exceptions": {
                "database_temporary": {"database": "postgres", "grantee": "PUBLIC",
                    "privilege": "TEMPORARY", "present": approved_public_temp,
                    "origin": sorted({str(row["origin"]) for row in database_acl
                                      if row["grantee"] == "PUBLIC" and row["privilege"] == "TEMPORARY"}),
                    "direct_runtime_grant": False},
                "trigger_function_execute": {"function": f"public.{APPEND_ONLY_FUNCTION}()",
                    "grantee": "PUBLIC", "privilege": "EXECUTE",
                    "present": bool(approved_public_function_execute),
                    "origin": sorted({str(row["origin"]) for row in approved_public_function_execute})},
            },
            "expected_postgresql_default_public_function_execute": [row["function_name"] for row in functions
                if row["grantee"] == "PUBLIC" and row["privilege"] == "EXECUTE" and row["origin"] == "catalog_default"],
            "append_only_guard_validation": {"passed": not guard_failures, "failures": guard_failures,
                "expected_function": f"public.{APPEND_ONLY_FUNCTION}()", "expected_source": APPEND_ONLY_FUNCTION_SOURCE},
            "policy_notes": {
                "database_connect_and_schema_usage": "expected baseline access",
                "database_temporary": "approved existing PUBLIC ACL on postgres only; not granted directly to runtime role; creates session-local temporary objects and may consume temporary storage but does not grant permanent schema CREATE",
                "public_function_execute": "approved only on the exact verified invoker-security trigger function; trigger functions cannot be invoked as ordinary functions; runtime lacks TRIGGER/DDL privileges and function definition/trigger association is verified",
                "search_path": "runtime role is configured as pg_catalog,public,pg_temp so pg_temp does not precede public for unqualified relation lookup",
                "acl_origin": "catalog_default means the catalog ACL was NULL and PostgreSQL synthesized its built-in default; explicit_acl means an ACL was stored",
            },
            "strict_policy_conflicts": strict_conflicts,
            "temporary_is_postgresql_database_privilege": "TEMPORARY" in public_database,
            "temporary_is_approved_public_exception": approved_public_temp}


def preflight(db) -> dict:
    schema = _verify_application_schema(db)
    with db.connection() as conn:
        conn.execute("BEGIN READ ONLY")
        exists = _one(conn, "ROLE_Q00_EXISTENCE", "SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_roles AS r WHERE r.rolname=%s) AS role_exists", (RUNTIME_ROLE,))
        if exists["role_exists"]:
            try:
                _role_snapshot(conn)
                role_state = "effective_privileges_match_expected"
            except CheckFailure as state_failure:
                role_state = "unsafe:" + state_failure.code
                if getattr(state_failure, "details", None):
                    role_state += ";" + state_failure.details
            _fail("RUNTIME_ROLE_ALREADY_EXISTS_STOP_MANUAL_REVIEW", details="role_state=" + role_state)
        _verify_correction_guard(conn)
        public = _public_grants(conn)
        public_acl = _public_acl_fingerprint(conn)
    return {"schema": schema, "role_exists": False, "public_conflicts": public,
            "public_acl_sha256": public_acl}


def _run_create(db, runtime_password: str, *, runtime_db_factory=None) -> dict:
    if len(runtime_password) < 32:
        _fail("RUNTIME_PASSWORD_TOO_WEAK")
    # Recheck every precondition immediately before opening the write transaction.
    checked = preflight(db)
    schema_before = checked["schema"]
    public_acl_before = checked["public_acl_sha256"]
    transaction_started = False
    transaction_committed = False
    try:
        with db.connection() as conn:
            conn.execute("BEGIN")
            transaction_started = True
            try:
                exists = _one(conn, "CREATE_Q01_ROLE_RACE_CHECK", "SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_roles AS r WHERE r.rolname=%s) AS role_exists", (RUNTIME_ROLE,))
                if exists["role_exists"]:
                    _fail("RUNTIME_ROLE_APPEARED_AFTER_PREFLIGHT")
                # The SQL file contains no credentials and creates only the approved new role.
                role_sql = Path(__file__).with_name("postgres_runtime_role.sql").read_text(encoding="utf-8")
                try:
                    conn.execute(role_sql, prepare=False)
                except Exception as exc:
                    raise _map_role_sql_error(exc) from None
                _set_password_with_libpq(conn, runtime_password)
                effective = _role_snapshot(conn)
                _verify_correction_guard(conn)
                _public_grants(conn)
                public_acl_during = _public_acl_fingerprint(conn)
                if public_acl_during != public_acl_before:
                    _fail("PUBLIC_ACL_CHANGED_BEFORE_ROLE_COMMIT")
                # Recheck application structure/data using a separate owner connection
                # before commit; role DDL is uncommitted and the application schema is read-only.
                schema_during = _verify_application_schema(db)
                if schema_before != schema_during:
                    _fail("APPLICATION_SCHEMA_OR_DATA_CHANGED_BEFORE_ROLE_COMMIT")
                try:
                    conn.commit()
                except Exception as exc:
                    failure = CheckFailure("ROLE_SETUP_COMMIT_OUTCOME_UNCERTAIN", original_class=type(exc).__name__)
                    failure.create_state = "uncertain"
                    raise failure from None
                transaction_committed = True
            except Exception as exc:
                if getattr(exc, "create_state", None) != "uncertain" and transaction_started:
                    try:
                        conn.rollback()
                    except Exception:
                        try:
                            exc.create_state = "rollback_unverified"
                        except Exception:
                            pass
                    else:
                        try:
                            exc.create_state = "rollback_confirmed"
                        except Exception:
                            pass
                raise
    except Exception as exc:
        if not getattr(exc, "create_state", None):
            try:
                exc.create_state = "committed" if transaction_committed else (
                    "rollback_unverified" if transaction_started else "not_started")
            except Exception:
                pass
        raise
    try:
        runtime_db = (runtime_db_factory or (lambda password: _adapter(password, user=RUNTIME_POOLER_USER)))(runtime_password)
        runtime = _verify_runtime_login(runtime_db)
        schema_after = _verify_application_schema(db)
        if schema_before != schema_after:
            _fail("APPLICATION_SCHEMA_OR_DATA_CHANGED_DURING_ROLE_SETUP")
        with db.connection() as conn:
            conn.execute("BEGIN READ ONLY")
            _verify_correction_guard(conn)
            _public_grants(conn)
            if _public_acl_fingerprint(conn) != public_acl_before:
                _fail("PUBLIC_ACL_CHANGED_DURING_ROLE_SETUP")
    except Exception as exc:
        failure = CheckFailure("POST_COMMIT_RUNTIME_VERIFICATION_FAILED",
                               original_class=getattr(exc, "original_class", None) or type(exc).__name__)
        failure.create_state = "committed"
        failure.details = getattr(exc, "code", None) or "RUNTIME_OR_INTEGRITY_CHECK_FAILED"
        raise failure from None
    return {"schema": schema_after, "effective": effective, "runtime": runtime,
            "public_acl_sha256": public_acl_before}


def run(mode: str, *, db_factory=None, runtime_db_factory=None, input_data=None) -> int:
    stage = "read credential input"
    try:
        data = input_data if input_data is not None else json.load(sys.stdin)
        if not isinstance(data, dict):
            _fail("CREDENTIAL_INPUT_INVALID")
        if mode == "verify":
            runtime_password = data.get("runtime_password")
            if not isinstance(runtime_password, str): _fail("RUNTIME_PASSWORD_INPUT_MISSING")
            stage = "connect through runtime login and verify read-only effective privileges"
            runtime_factory = runtime_db_factory or (lambda password: _adapter(password, user=RUNTIME_POOLER_USER))
            result = _verify_runtime_login(runtime_factory(runtime_password))
            print("RUNTIME_ROLE_VERIFICATION=PASS READ_ONLY=TRUE")
            print("RUNTIME_LOGIN=PASS TLS=VERIFY_FULL SEARCH_PATH=PASS")
            print("RUNTIME_ROLE_VERIFICATION_WRITES=0 ROLE_MODIFIED=FALSE")
            return 0
        if not isinstance(data.get("owner_password"), str): _fail("OWNER_PASSWORD_INPUT_MISSING")
        owner_password = data["owner_password"]
        factory = db_factory or _adapter
        stage = "construct non-initializing verified-TLS adapter"
        db = factory(owner_password)
        if mode == "preflight":
            stage = "verify target, schema, data and runtime-role safety"
            result = preflight(db)
            print("RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE")
            print(f"SCHEMA_SHA256={result['schema']['schema']}")
            print(f"MIGRATION_METADATA_SHA256={result['schema']['metadata']}")
            print(f"PUBLIC_ACL_SHA256={result['public_acl_sha256']}")
            print("APPLICATION_ROWS=0")
            print("PUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE")
            print("PUBLIC_PRIVILEGE_CONFLICTS=0")
        elif mode == "create":
            stage = "recheck read-only preconditions and create restricted runtime role"
            runtime_password = data.get("runtime_password")
            if not isinstance(runtime_password, str):
                _fail("RUNTIME_PASSWORD_INPUT_MISSING")
            preflight(db)
            result = _run_create(db, runtime_password, runtime_db_factory=runtime_db_factory)
            print("RUNTIME_ROLE_CREATION=PASS")
            print("EFFECTIVE_PRIVILEGES=PASS")
            print("RUNTIME_LOGIN=PASS TLS=VERIFY_FULL SEARCH_PATH=PASS")
            print("PUBLIC_ACL=UNCHANGED")
            print(f"SCHEMA_SHA256={result['schema']['schema']}")
            print(f"MIGRATION_METADATA_SHA256={result['schema']['metadata']}")
            print("APPLICATION_ROWS=0")
        elif mode == "inventory":
            stage = "read-only runtime privilege inventory"
            inventory = privilege_inventory(db)
            print("RUNTIME_PRIVILEGE_INVENTORY=COMPLETE READ_ONLY=TRUE")
            print(json.dumps(inventory, sort_keys=True, indent=2, default=str))
            print("RUNTIME_PRIVILEGE_INVENTORY_WRITES=0 ROLE_CREATION_INVOKED=FALSE")
        else:
            _fail("INVALID_MODE")
        return 0
    except Exception as exc:
        tb = traceback.extract_tb(exc.__traceback__)
        line = tb[-1].lineno if tb else 0
        code = exc.code if isinstance(exc, CheckFailure) else "ROLE_CHECK_ERROR"
        error_class = getattr(exc, "original_class", None) or type(exc).__name__
        state = getattr(exc, "create_state", None)
        if state == "committed":
            print("ROLE_CREATION_STATE=COMMITTED RUNTIME_VERIFICATION=FAILED ROLE_MAY_EXIST=TRUE NO_AUTOMATIC_RESET=TRUE")
        elif state == "uncertain":
            print("ROLE_CREATION_STATE=COMMIT_OUTCOME_UNCERTAIN ROLE_MAY_EXIST=TRUE NO_AUTOMATIC_RESET=TRUE")
        elif state == "rollback_confirmed":
            print("ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_ROLLBACK=CONFIRMED")
        elif state == "rollback_unverified":
            print("ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_ROLLBACK=UNVERIFIED ROLE_MAY_EXIST=CHECK_REQUIRED")
        elif state == "not_started":
            print("ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_STARTED=FALSE")
        print(f"CHECK=FAIL STAGE={stage} ID={code} ERROR_CLASS={error_class} LINE={line}")
        details = getattr(exc, "details", None)
        if details:
            print("SAFE_DETAIL=" + re.sub(r"[^A-Za-z0-9_.,:;=-]", "_", details)[:900])
        return 1


def main(argv=None) -> int:
    if len(sys.argv if argv is None else argv) != (2 if argv is None else 1):
        print("CHECK=FAIL STAGE=argument validation ID=INVALID_ARGUMENTS ERROR_CLASS=ArgumentError LINE=0")
        return 2
    mode = sys.argv[1] if argv is None else argv[0]
    if mode not in {"preflight", "create", "inventory", "verify"}:
        print("CHECK=FAIL STAGE=argument validation ID=INVALID_MODE ERROR_CLASS=ArgumentError LINE=0")
        return 2
    return run(mode)


if __name__ == "__main__":
    raise SystemExit(main())

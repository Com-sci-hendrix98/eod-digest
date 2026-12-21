"""Read-only Supabase target/preflight and PostgreSQL migration verification."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import traceback
from pathlib import Path
from urllib.parse import urlsplit

TARGET_HOST = "aws-1-eu-west-1.pooler.supabase.com"
TARGET_PORT = 5432
TARGET_DB = "postgres"
POOLER_USER = "postgres.arnevqrwyrzkzucgehtc"
PG_ROLE = "postgres"
MIGRATION_VERSION = "2026_12_initial_application_schema"
TABLES = {"batches", "updates", "manual_corrections", "eod_sessions", "eod_schema_migrations"}
SEQUENCES = {"updates_id_seq", "manual_corrections_id_seq"}
INDEXES = {"updates_batch", "eod_schema_migrations_pkey", "batches_pkey", "updates_pkey",
           "manual_corrections_pkey", "eod_sessions_pkey"}
CONSTRAINTS = {
    "eod_schema_migrations_pkey": "p", "batches_pkey": "p", "updates_pkey": "p",
    "updates_batch_id_fkey": "f", "manual_corrections_pkey": "p",
    "manual_corrections_update_id_fkey": "f", "manual_corrections_attribution_check": "c",
    "eod_sessions_pkey": "p",
}
TRIGGERS = {"manual_corrections_no_update", "manual_corrections_no_delete"}
APP_DATA_TABLES = ("batches", "updates", "manual_corrections", "eod_sessions")
REQUIRED_COLUMNS = {
    "eod_schema_migrations": {"version": ("text", "NO"), "applied_at": ("timestamp with time zone", "NO")},
    "batches": {"id": ("text", "NO"), "created_at": ("text", "NO")},
    "updates": {"id": ("bigint", "NO"), "batch_id": ("text", "NO"), "original": ("text", "NO"),
                "extraction": ("text", "YES"), "submitted_at": ("text", "YES"), "received_at": ("text", "YES"),
                "processed_at": ("text", "YES"), "failure_details": ("text", "YES"), "usage_details": ("text", "YES")},
    "manual_corrections": {"id": ("bigint", "NO"), "update_id": ("bigint", "NO"), "extraction": ("text", "NO"),
                           "corrected_at": ("text", "NO"), "reviewer": ("text", "NO"), "attribution": ("text", "NO")},
    "eod_sessions": {"session_id": ("text", "NO"), "data": ("text", "NO"), "expires_at": ("text", "NO")},
}


class CheckFailure(RuntimeError):
    def __init__(self, code: str, *, original_class: str | None = None):
        self.code = code
        self.original_class = original_class
        super().__init__(code)


def _row(cursor):
    value = cursor.fetchone()
    if value is None:
        raise CheckFailure("EXPECTED_ROW_MISSING")
    return value


def _names(cursor, sql: str) -> set[str]:
    return {str(row["name"]) for row in cursor.execute(sql).fetchall()}


def _query(conn, diagnostic_id: str, sql: str, params=None):
    """Execute catalog/read-only SQL with a safe query-specific failure ID."""
    try:
        return conn.execute(sql) if params is None else conn.execute(sql, params)
    except Exception as exc:
        raise CheckFailure(diagnostic_id + "_QUERY_FAILED", original_class=type(exc).__name__) from None


def _connection(url: str, ca_file: str):
    # initialize=False is intentional: this verifier must never run DDL.
    from app.postgres_database import PostgresDatabase
    return PostgresDatabase(url, ca_file=ca_file, initialize=False)


def verify_target_and_tls(db, *, role: str = PG_ROLE) -> dict:
    from psycopg.conninfo import conninfo_to_dict
    params = conninfo_to_dict(db.url)
    parsed = urlsplit(db.url)
    if (parsed.hostname != TARGET_HOST or int(parsed.port or 0) != TARGET_PORT
            or parsed.path.lstrip("/") != TARGET_DB or parsed.username != POOLER_USER):
        raise CheckFailure("TARGET_MISMATCH")
    if params.get("sslmode") != "verify-full" or not params.get("sslrootcert"):
        raise CheckFailure("CLIENT_TLS_CONFIGURATION_INVALID")
    expected_ca = Path(os.environ["EOD_DATABASE_CA_FILE"]).resolve()
    if Path(params["sslrootcert"]).resolve() != expected_ca:
        raise CheckFailure("CLIENT_CA_PATH_MISMATCH")
    with db.connection() as conn:
        conn.execute("BEGIN READ ONLY")
        if not bool(conn.pgconn.ssl_in_use):
            raise CheckFailure("CLIENT_TLS_NOT_ACTIVE")
        identity = _row(conn.execute("SELECT current_database() AS database, current_user AS role"))
        if identity["database"] != TARGET_DB or identity["role"] != role:
            raise CheckFailure("DATABASE_IDENTITY_MISMATCH")
        # This is the pooler-to-PostgreSQL segment, distinct from client TLS above.
        upstream = _row(conn.execute("SELECT stat.ssl AS ssl FROM pg_catalog.pg_stat_ssl AS stat WHERE stat.pid = pg_backend_pid()"))
        if upstream["ssl"] is not True:
            raise CheckFailure("UPSTREAM_TLS_NOT_ACTIVE")
    return {"target": "PASS", "identity": "PASS", "client_tls": "PASS", "upstream_tls": "PASS"}


def verify_empty_schema(db) -> None:
    with db.connection() as conn:
        conn.execute("BEGIN READ ONLY")
        row = _row(conn.execute("""SELECT count(*) AS n FROM pg_catalog.pg_class AS rel
            JOIN pg_catalog.pg_namespace AS ns ON ns.oid=rel.relnamespace
            WHERE ns.nspname='public' AND rel.relkind IN ('r','p','v','m','S','f')"""))
        if int(row["n"]) != 0:
            raise CheckFailure("SCHEMA_NOT_EMPTY")
        row = _row(conn.execute("SELECT count(*) AS n FROM pg_catalog.pg_proc AS proc JOIN pg_catalog.pg_namespace AS ns ON ns.oid=proc.pronamespace WHERE ns.nspname='public' AND proc.proname='eod_reject_correction_mutation'"))
        if int(row["n"]) != 0:
            raise CheckFailure("MIGRATION_FUNCTION_ALREADY_EXISTS")
        row = _row(conn.execute("SELECT count(*) AS n FROM pg_catalog.pg_proc AS proc JOIN pg_catalog.pg_namespace AS ns ON ns.oid=proc.pronamespace WHERE ns.nspname='public' AND proc.prokind IN ('f','p')"))
        if int(row["n"]) != 0:
            raise CheckFailure("UNEXPECTED_PUBLIC_ROUTINE")


def schema_inventory(db) -> dict:
    """Read-only inventory; reports names/counts only, never application records."""
    verify_target_and_tls(db)
    with db.connection() as conn:
        conn.execute("BEGIN READ ONLY")
        relation_rows = _query(conn, "INVENTORY_Q01_RELATIONS", """SELECT c.relname AS name, c.relkind AS kind,
            CASE c.relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'partitioned_table'
                WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized_view' WHEN 'S' THEN 'sequence'
                WHEN 'i' THEN 'index' WHEN 'I' THEN 'partitioned_index' WHEN 'f' THEN 'foreign_table'
                WHEN 'c' THEN 'composite_type_relation' WHEN 't' THEN 'toast_table' ELSE 'other' END AS kind_label,
            c.relpersistence AS persistence FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace WHERE n.nspname='public'
            ORDER BY c.relkind,c.relname""").fetchall()
        function_rows = _query(conn, "INVENTORY_Q02_FUNCTIONS", """SELECT p.proname AS name, p.prokind AS kind, l.lanname AS language
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_language l ON l.oid=p.prolang WHERE n.nspname='public' ORDER BY p.proname""").fetchall()
        constraint_rows = _query(conn, "INVENTORY_Q03_CONSTRAINTS", """SELECT con.conname AS name, con.contype AS kind, c.relname AS table_name,
            pg_get_constraintdef(con.oid) AS definition FROM pg_constraint con
            JOIN pg_namespace n ON n.oid=con.connamespace JOIN pg_class c ON c.oid=con.conrelid
            WHERE n.nspname='public' ORDER BY c.relname,con.conname""").fetchall()
        trigger_rows = _query(conn, "INVENTORY_Q04_TRIGGERS", """SELECT t.tgname AS name,c.relname AS table_name,t.tgenabled AS enabled,
            pg_get_triggerdef(t.oid) AS definition FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND NOT t.tgisinternal
            ORDER BY c.relname,t.tgname""").fetchall()
        relation_names = {r["name"] for r in relation_rows}
        versions = []
        if "eod_schema_migrations" in relation_names:
            versions = [r["version"] for r in _query(conn, "INVENTORY_Q05_MIGRATION_VERSIONS",
                "SELECT m.version AS version FROM public.eod_schema_migrations AS m ORDER BY m.version").fetchall()]
        counts = {}
        for table in APP_DATA_TABLES:
            if table in relation_names:
                counts[table] = int(_row(_query(conn, "INVENTORY_Q06_COUNT_" + table.upper(),
                    f'SELECT count(*) AS n FROM public."{table}"'))["n"])
            else:
                counts[table] = None

    routine_names = {r["name"] for r in function_rows}
    constraint_names = {r["name"] for r in constraint_rows}
    trigger_names = {r["name"] for r in trigger_rows}
    expected_relations = TABLES | SEQUENCES | INDEXES
    preflight_blockers = [{"name": r["name"], "kind": r["kind"]} for r in relation_rows
                          if r["kind"] in {"r", "p", "v", "m", "S", "f"}]
    preflight_blockers.extend({"name": r["name"], "kind": "routine:" + r["kind"]}
                              for r in function_rows if r["kind"] in {"f", "p"})
    relation_complete = relation_names == expected_relations
    nominally_complete = (relation_complete and constraint_names == set(CONSTRAINTS)
                          and trigger_names == TRIGGERS and routine_names == {"eod_reject_correction_mutation"}
                          and set(versions) == {MIGRATION_VERSION})
    unexpected = ((relation_names - expected_relations) or (routine_names - {"eod_reject_correction_mutation"})
                  or (constraint_names - set(CONSTRAINTS)) or (trigger_names - TRIGGERS))
    result = {"relations": relation_rows, "functions": function_rows,
              "constraints": constraint_rows, "triggers": trigger_rows, "migration_versions": versions,
              "known_application_table_row_counts": counts,
              "preflight_blocking_objects": preflight_blockers}
    structurally_complete = False
    if nominally_complete:
        try:
            marker, fingerprint, verified_counts, metadata_fingerprint = post_migration(db, require_empty=False)
            structurally_complete = True
            result["post_migration_verification"] = {"marker": marker, "fingerprint": fingerprint,
                                                        "migration_metadata_sha256": metadata_fingerprint,
                                                        "application_row_counts": verified_counts}
        except CheckFailure as exc:
            result["post_migration_verification"] = {"status": "FAILED", "failure_id": exc.code}
    if not relation_rows and not function_rows:
        classification = "EMPTY_SCHEMA"
    elif structurally_complete:
        classification = "FULLY_MIGRATED_APPLICATION_SCHEMA"
    elif unexpected or not (relation_names & expected_relations or routine_names == {"eod_reject_correction_mutation"}):
        classification = "UNRELATED_OR_UNEXPECTED_SCHEMA_OBJECTS"
    else:
        classification = "PARTIALLY_MIGRATED_APPLICATION_SCHEMA"
    result["classification"] = classification
    return result


def preflight(db, *, role: str = PG_ROLE) -> str:
    verify_target_and_tls(db, role=role)
    verify_empty_schema(db)
    return "PREFLIGHT=PASS_EMPTY_SCHEMA"


def post_migration(db, *, role: str = PG_ROLE, require_empty: bool = True) -> tuple[str, str, dict[str, int], str]:
    verify_target_and_tls(db, role=role)
    with db.connection() as conn:
        conn.execute("BEGIN READ ONLY")
        tables = {str(r["name"]) for r in _query(conn, "POST_Q01_TABLES", "SELECT t.tablename AS name FROM pg_catalog.pg_tables AS t WHERE t.schemaname='public'").fetchall()}
        sequences = {str(r["name"]) for r in _query(conn, "POST_Q02_SEQUENCES", "SELECT s.sequencename AS name FROM pg_catalog.pg_sequences AS s WHERE s.schemaname='public'").fetchall()}
        index_rows = _query(conn, "POST_Q03_INDEXES", "SELECT i.indexname AS name, i.tablename AS table_name, i.indexdef AS definition FROM pg_catalog.pg_indexes AS i WHERE i.schemaname='public'").fetchall()
        indexes = {r["name"] for r in index_rows}
        constraints = {r["name"]: (r["kind"], r["definition"]) for r in _query(conn, "POST_Q04_CONSTRAINTS", """SELECT con.conname AS name, con.contype AS kind,
            pg_catalog.pg_get_constraintdef(con.oid) AS definition
            FROM pg_catalog.pg_constraint AS con JOIN pg_catalog.pg_namespace AS ns ON ns.oid=con.connamespace WHERE ns.nspname='public'""").fetchall()}
        columns = _query(conn, "POST_Q05_COLUMNS", """SELECT col.table_name AS table_name, col.column_name AS column_name,
            col.data_type AS data_type, col.is_nullable AS is_nullable FROM information_schema.columns AS col
            WHERE col.table_schema='public' ORDER BY col.table_name,col.ordinal_position""").fetchall()
        actual_columns = {}
        for col in columns:
            actual_columns.setdefault(col["table_name"], {})[col["column_name"]] = (col["data_type"], col["is_nullable"])
        sequence_owners = _row(_query(conn, "POST_Q06_SEQUENCE_OWNERSHIP", """SELECT pg_catalog.pg_get_serial_sequence('public.updates','id') AS updates_seq,
            pg_catalog.pg_get_serial_sequence('public.manual_corrections','id') AS corrections_seq"""))
        trigger_rows = _query(conn, "POST_Q07_TRIGGERS", """SELECT trig.tgname AS name, trig.tgenabled AS enabled,
            pg_catalog.pg_get_triggerdef(trig.oid) AS definition FROM pg_catalog.pg_trigger AS trig
            JOIN pg_catalog.pg_class AS rel ON rel.oid=trig.tgrelid JOIN pg_catalog.pg_namespace AS ns ON ns.oid=rel.relnamespace
            WHERE ns.nspname='public' AND NOT trig.tgisinternal""").fetchall()
        trigger_map = {r["name"]: r for r in trigger_rows}
        function = _row(_query(conn, "POST_Q08_TRIGGER_FUNCTION", """SELECT lang.lanname AS language, pg_catalog.pg_get_functiondef(proc.oid) AS definition
            FROM pg_catalog.pg_proc AS proc JOIN pg_catalog.pg_namespace AS ns ON ns.oid=proc.pronamespace
            JOIN pg_catalog.pg_language AS lang ON lang.oid=proc.prolang
            WHERE ns.nspname='public' AND proc.proname='eod_reject_correction_mutation'"""))
        version_rows = _query(conn, "POST_Q09_MIGRATION_VERSION", """SELECT m.version AS version,
            pg_catalog.to_char(m.applied_at AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') AS applied_at_utc
            FROM public.eod_schema_migrations AS m ORDER BY m.version""").fetchall()
        versions = {r["version"] for r in version_rows}
        counts = {}
        for table in APP_DATA_TABLES:
            counts[table] = int(_row(_query(conn, "POST_Q10_COUNT_" + table.upper(), f'SELECT count(*) AS n FROM public."{table}"'))["n"])

    constraint_kinds = {k: v[0] for k, v in constraints.items()}
    checks = [(tables == TABLES, "TABLE_SET_MISMATCH"), (sequences == SEQUENCES, "SEQUENCE_SET_MISMATCH"),
              (indexes == INDEXES, "INDEX_SET_MISMATCH"), (constraint_kinds == CONSTRAINTS, "CONSTRAINT_SET_MISMATCH"),
              (actual_columns == REQUIRED_COLUMNS, "COLUMN_SCHEMA_MISMATCH"),
              (sequence_owners["updates_seq"] == "public.updates_id_seq" and sequence_owners["corrections_seq"] == "public.manual_corrections_id_seq", "SEQUENCE_OWNERSHIP_MISMATCH"),
              (set(trigger_map) == TRIGGERS, "TRIGGER_SET_MISMATCH"),
              (versions == {MIGRATION_VERSION} and len(version_rows) == 1, "MIGRATION_VERSION_MISMATCH")]
    for passed, code in checks:
        if not passed:
            raise CheckFailure(code)
    batch_index = next((r for r in index_rows if r["name"] == "updates_batch"), None)
    if (batch_index is None or batch_index["table_name"] != "updates"
            or "(batch_id)" not in batch_index["definition"].replace(" ", "")):
        raise CheckFailure("INDEX_DEFINITION_MISMATCH")
    for name, definition in constraints.items():
        kind, text = definition
        if name == "updates_batch_id_fkey" and (kind != "f" or "REFERENCES batches(id)" not in text):
            raise CheckFailure("CONSTRAINT_DEFINITION_MISMATCH")
        if name == "manual_corrections_update_id_fkey" and (kind != "f" or "REFERENCES updates(id)" not in text):
            raise CheckFailure("CONSTRAINT_DEFINITION_MISMATCH")
        if name == "manual_corrections_attribution_check" and (kind != "c" or "unauthenticated_local" not in text):
            raise CheckFailure("CONSTRAINT_DEFINITION_MISMATCH")
    if function["language"] != "plpgsql" or "manual_corrections is append-only" not in function["definition"]:
        raise CheckFailure("TRIGGER_FUNCTION_INVALID")
    for name, operation in (("manual_corrections_no_update", "UPDATE"), ("manual_corrections_no_delete", "DELETE")):
        trigger = trigger_map[name]
        definition = trigger["definition"].upper()
        if trigger["enabled"] != "O" or operation not in definition or "BEFORE" not in definition or "MANUAL_CORRECTIONS" not in definition:
            raise CheckFailure("TRIGGER_DEFINITION_INVALID")
    if require_empty and not all(v == 0 for v in counts.values()):
        raise CheckFailure("APPLICATION_DATA_NOT_EMPTY")
    canonical = {"tables": sorted(tables), "sequences": sorted(sequences), "indexes": sorted(indexes),
                 "constraints": sorted((k, v[0], v[1]) for k, v in constraints.items()),
                 "columns": actual_columns, "index_definitions": sorted((r["name"], r["table_name"], r["definition"]) for r in index_rows),
                 "triggers": sorted((k, v["enabled"], v["definition"]) for k, v in trigger_map.items()),
                 "function": function["definition"], "versions": sorted(versions), "counts": counts}
    fingerprint = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    metadata = sorted((row["version"], row["applied_at_utc"]) for row in version_rows)
    metadata_fingerprint = hashlib.sha256(json.dumps(metadata, separators=(",", ":")).encode()).hexdigest()
    return "POST_MIGRATION_SCHEMA=PASS", fingerprint, counts, metadata_fingerprint


def run(mode: str, *, db_factory=None) -> int:
    stage = "read configuration"
    try:
        url = os.environ.get("EOD_MIGRATION_DATABASE_URL", "")
        ca = os.environ.get("EOD_DATABASE_CA_FILE", "")
        if not url or not ca:
            raise CheckFailure("CONFIGURATION_MISSING")
        factory = db_factory or _connection
        stage = "construct non-initializing adapter"
        db = factory(url, ca)
        if mode == "preflight":
            stage = "verify target identity and TLS"
            results = verify_target_and_tls(db)
            print("TARGET=PASS")
            print("DATABASE_IDENTITY=PASS DATABASE=postgres AUTHENTICATED_ROLE=postgres POOLER_USERNAME=postgres.arnevqrwyrzkzucgehtc")
            print("CLIENT_TLS=PASS MODE=verify-full CA_PATH_MATCH=True")
            print("POOLER_TO_POSTGRES_TLS=PASS")
            stage = "verify empty schema"
            verify_empty_schema(db)
            print("EMPTY_SCHEMA=PASS")
            print("PREFLIGHT=PASS_EMPTY_SCHEMA")
        elif mode == "post":
            stage = "verify post-migration schema and data"
            marker, fingerprint, counts, metadata_fingerprint = post_migration(db)
            print(marker)
            print(f"MIGRATION_VERSION={MIGRATION_VERSION}")
            print(f"MIGRATION_METADATA_ROWS={1}")
            print(f"MIGRATION_METADATA_SHA256={metadata_fingerprint}")
            for table, count in sorted(counts.items()):
                print(f"APPLICATION_ROWS_{table.upper()}={count}")
            print(f"SCHEMA_SHA256={fingerprint}")
        elif mode == "inventory":
            stage = "read-only schema inventory"
            inventory = schema_inventory(db)
            print("SCHEMA_INVENTORY=COMPLETE")
            print(json.dumps(inventory, sort_keys=True, indent=2))
        else:
            raise CheckFailure("INVALID_MODE")
        return 0
    except Exception as exc:
        tb = traceback.extract_tb(exc.__traceback__)
        line = tb[-1].lineno if tb else 0
        code = exc.code if isinstance(exc, CheckFailure) else "CHECK_ERROR"
        error_class = getattr(exc, "original_class", None) or type(exc).__name__
        print(f"CHECK=FAIL STAGE={stage} ID={code} ERROR_CLASS={error_class} LINE={line}")
        return 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("preflight", "post", "inventory"))
    args = parser.parse_args(argv)
    return run(args.mode)


if __name__ == "__main__":
    raise SystemExit(main())

-- Apply only through run_postgres_runtime_role.ps1 after the read-only preflight.
-- The runner binds the password in memory through psycopg SQL composition; never add a password here.
-- Supabase shared session pooler usernames append the project ref:
--   eod_digest_runtime.<project-ref>

DO $role_setup$
DECLARE
    runtime_oid OID;
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles AS existing WHERE existing.rolname = 'eod_digest_runtime') THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_ROLE_ALREADY_EXISTS';
    END IF;

    EXECUTE 'CREATE ROLE eod_digest_runtime LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS';

    SELECT role_entry.oid INTO runtime_oid FROM pg_catalog.pg_roles AS role_entry WHERE role_entry.rolname = 'eod_digest_runtime';

    IF EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members AS membership WHERE membership.member = runtime_oid) THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_ROLE_MEMBERSHIP_PRESENT';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_namespace AS namespace_entry WHERE namespace_entry.nspowner = runtime_oid)
       OR EXISTS (SELECT 1 FROM pg_catalog.pg_class AS relation_entry WHERE relation_entry.relowner = runtime_oid)
       OR EXISTS (SELECT 1 FROM pg_catalog.pg_proc AS procedure_entry WHERE procedure_entry.proowner = runtime_oid)
       OR EXISTS (SELECT 1 FROM pg_catalog.pg_type AS type_entry WHERE type_entry.typowner = runtime_oid)
       OR EXISTS (SELECT 1 FROM pg_catalog.pg_database AS database_entry WHERE database_entry.datdba = runtime_oid) THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_ROLE_OWNERSHIP_PRESENT';
    END IF;
END
$role_setup$;

GRANT CONNECT ON DATABASE postgres TO eod_digest_runtime;
REVOKE CREATE ON DATABASE postgres FROM eod_digest_runtime;
GRANT USAGE ON SCHEMA public TO eod_digest_runtime;
REVOKE CREATE ON SCHEMA public FROM eod_digest_runtime;

-- TEMPORARY must come only from the approved PUBLIC grant; never grant it directly.
-- PUBLIC EXECUTE is allowed only on the verified append-only trigger function.
-- The runtime role must not receive direct function privileges.
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM eod_digest_runtime;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM eod_digest_runtime;
GRANT SELECT, INSERT ON public.batches, public.updates, public.manual_corrections
    TO eod_digest_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.eod_sessions
    TO eod_digest_runtime;
GRANT USAGE ON SEQUENCE public.updates_id_seq, public.manual_corrections_id_seq
    TO eod_digest_runtime;

DO $permission_check$
BEGIN
    IF has_schema_privilege('eod_digest_runtime', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_SCHEMA_CREATE_EFFECTIVE';
    END IF;
    IF has_database_privilege('eod_digest_runtime', 'postgres', 'CREATE') THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_DATABASE_CREATE_EFFECTIVE';
    END IF;
    IF NOT has_database_privilege('eod_digest_runtime', 'postgres', 'TEMP') THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_PUBLIC_TEMP_EFFECTIVE_MISSING';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_database AS db
        CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(db.datacl, pg_catalog.acldefault('d', db.datdba))) AS acl
        WHERE db.datname = 'postgres' AND acl.grantee = (SELECT role_entry.oid FROM pg_catalog.pg_roles AS role_entry WHERE role_entry.rolname = 'eod_digest_runtime')
          AND acl.privilege_type = 'TEMPORARY'
    ) THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_DIRECT_RUNTIME_TEMPORARY';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_database AS db
        CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(db.datacl, pg_catalog.acldefault('d', db.datdba))) AS acl
        WHERE db.datname = 'postgres' AND acl.grantee = 0 AND acl.privilege_type = 'TEMPORARY'
    ) THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_PUBLIC_TEMP_ACL_MISSING';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_proc AS proc
        JOIN pg_catalog.pg_namespace AS namespace_entry ON namespace_entry.oid = proc.pronamespace
        CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(proc.proacl, pg_catalog.acldefault('f', proc.proowner))) AS acl
        WHERE namespace_entry.nspname = 'public' AND acl.grantee = (SELECT role_entry.oid FROM pg_catalog.pg_roles AS role_entry WHERE role_entry.rolname = 'eod_digest_runtime')
    ) THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_DIRECT_RUNTIME_FUNCTION_PRIVILEGE';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_proc AS proc
        JOIN pg_catalog.pg_namespace AS namespace_entry ON namespace_entry.oid = proc.pronamespace
        CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(proc.proacl, pg_catalog.acldefault('f', proc.proowner))) AS acl
        WHERE namespace_entry.nspname = 'public' AND acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
          AND NOT (proc.proname = 'eod_reject_correction_mutation' AND pg_catalog.pg_get_function_identity_arguments(proc.oid) = '')
    ) THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_UNAPPROVED_PUBLIC_FUNCTION_EXECUTE';
    END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_proc AS proc
        JOIN pg_catalog.pg_namespace AS namespace_entry ON namespace_entry.oid = proc.pronamespace
        JOIN pg_catalog.pg_language AS language_entry ON language_entry.oid = proc.prolang
        WHERE namespace_entry.nspname = 'public' AND proc.proname = 'eod_reject_correction_mutation'
          AND pg_catalog.pg_get_function_identity_arguments(proc.oid) = ''
          AND pg_catalog.pg_get_function_result(proc.oid) = 'trigger' AND proc.prosecdef = FALSE
          AND language_entry.lanname = 'plpgsql'
          AND pg_catalog.lower(pg_catalog.btrim(
                pg_catalog.regexp_replace(proc.prosrc, '[[:space:]]+', ' ', 'g')))
            = 'begin raise exception ''manual_corrections is append-only''; end;') <> 1 THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_GUARD_FUNCTION_DEFINITION';
    END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_trigger AS trigger_entry
        JOIN pg_catalog.pg_class AS relation_entry ON relation_entry.oid = trigger_entry.tgrelid
        JOIN pg_catalog.pg_namespace AS relation_namespace ON relation_namespace.oid = relation_entry.relnamespace
        JOIN pg_catalog.pg_proc AS procedure_entry ON procedure_entry.oid = trigger_entry.tgfoid
        JOIN pg_catalog.pg_namespace AS function_namespace ON function_namespace.oid = procedure_entry.pronamespace
        WHERE relation_namespace.nspname = 'public' AND relation_entry.relname = 'manual_corrections'
          AND function_namespace.nspname = 'public' AND procedure_entry.proname = 'eod_reject_correction_mutation'
          AND pg_catalog.pg_get_function_identity_arguments(procedure_entry.oid) = '' AND NOT trigger_entry.tgisinternal
          AND ((trigger_entry.tgname = 'manual_corrections_no_update' AND trigger_entry.tgenabled = 'O'
                AND pg_catalog.pg_get_triggerdef(trigger_entry.oid) ILIKE '%BEFORE UPDATE%')
            OR (trigger_entry.tgname = 'manual_corrections_no_delete' AND trigger_entry.tgenabled = 'O'
                AND pg_catalog.pg_get_triggerdef(trigger_entry.oid) ILIKE '%BEFORE DELETE%'))) <> 2 THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_GUARD_TRIGGER_SET_OR_ASSOCIATION';
    END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_trigger AS trigger_entry
        JOIN pg_catalog.pg_proc AS procedure_entry ON procedure_entry.oid = trigger_entry.tgfoid
        JOIN pg_catalog.pg_namespace AS function_namespace ON function_namespace.oid = procedure_entry.pronamespace
        WHERE function_namespace.nspname = 'public' AND procedure_entry.proname = 'eod_reject_correction_mutation'
          AND NOT trigger_entry.tgisinternal) <> 2 THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_UNEXPECTED_GUARD_TRIGGER_REFERENCE';
    END IF;
    IF NOT has_function_privilege('eod_digest_runtime', 'public.eod_reject_correction_mutation()', 'EXECUTE') THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_GUARD_FUNCTION_EXECUTE_MISSING';
    END IF;
    IF has_table_privilege('eod_digest_runtime', 'public.manual_corrections', 'UPDATE')
       OR has_table_privilege('eod_digest_runtime', 'public.manual_corrections', 'DELETE')
       OR has_table_privilege('eod_digest_runtime', 'public.manual_corrections', 'TRUNCATE')
       OR has_table_privilege('eod_digest_runtime', 'public.manual_corrections', 'TRIGGER') THEN
        RAISE EXCEPTION 'EOD_RUNTIME_ROLE_ASSERTION_CORRECTION_HISTORY_MUTATION_PRIVILEGE';
    END IF;
END
$permission_check$;

ALTER ROLE eod_digest_runtime SET search_path = pg_catalog, public, pg_temp;

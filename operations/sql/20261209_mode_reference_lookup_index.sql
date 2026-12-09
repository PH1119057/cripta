-- #642: dedicated additive PG16 migration; not a global installer step.
-- Apply only as approved postgres migration actor under exclusive migration/release ownership.
-- Fresh verified backup, restore/rollback, disk/WAL budget and writer stability gates required.
-- psql -X -v ON_ERROR_STOP=1, never wrap in BEGIN or -1. No data changes or new GRANT.
\set ON_ERROR_STOP on
SET search_path = pg_catalog;
SET lock_timeout = '3s';
SET statement_timeout = '120s';

DO $guard$
DECLARE
    target oid := to_regclass('runtime.account_state_generations');
    fn oid := to_regprocedure('runtime.position_mode_ref_values_v1(jsonb)');
    idx oid := to_regclass('runtime.ix_account_state_generations_mode_ref_values_v1');
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres'
       OR current_database() <> 'cripta'
       OR current_setting('server_version_num')::integer / 10000 <> 16
       OR NOT EXISTS (
           SELECT 1 FROM pg_class WHERE oid = target AND relkind = 'r'
             AND pg_get_userbyid(relowner) = 'postgres'
       )
       OR NOT EXISTS (
           SELECT 1 FROM pg_attribute WHERE attrelid = target
             AND attname = 'position_mode_refs' AND NOT attisdropped
             AND atttypid = 'jsonb'::regtype AND attnotnull
       )
       OR NOT EXISTS (
           SELECT 1 FROM pg_constraint WHERE conrelid = target
             AND contype = 'c' AND convalidated
             AND pg_get_constraintdef(oid) =
                 'CHECK ((jsonb_typeof(position_mode_refs) = ''object''::text))'
       ) THEN
        RAISE EXCEPTION 'MODE_REF_INDEX_ACTOR_OR_SCHEMA_UNVERIFIED';
    END IF;

    IF fn IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_language l ON l.oid = p.prolang
        WHERE p.oid = fn AND pg_get_userbyid(p.proowner) = 'postgres'
          AND p.prokind = 'f' AND l.lanname = 'sql'
          AND p.prorettype = 'text[]'::regtype AND NOT p.proretset
          AND p.proargnames = ARRAY['refs']::text[]
          AND p.provolatile = 'i' AND p.proparallel = 's' AND p.proisstrict
          AND NOT p.prosecdef AND NOT p.proleakproof
          AND p.proconfig = ARRAY['search_path=pg_catalog']::text[]
          AND p.proacl IS NULL
          AND p.prosrc = $body$SELECT ARRAY(SELECT v.value FROM pg_catalog.jsonb_each_text(refs) AS v WHERE v.value IS NOT NULL ORDER BY v.key COLLATE "C")$body$
    ) THEN
        RAISE EXCEPTION 'MODE_REF_INDEX_FUNCTION_DEFINITION_UNVERIFIED';
    END IF;

    IF idx IS NOT NULL AND (
        fn IS NULL OR NOT EXISTS (
            SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            WHERE i.indexrelid = idx AND i.indrelid = target AND NOT i.indisunique
              AND pg_get_userbyid(c.relowner) = 'postgres'
              AND pg_get_indexdef(i.indexrelid) = $definition$CREATE INDEX ix_account_state_generations_mode_ref_values_v1 ON runtime.account_state_generations USING gin (runtime.position_mode_ref_values_v1(position_mode_refs))$definition$
              AND i.indisvalid AND i.indisready AND i.indislive
        )
    ) THEN
        RAISE EXCEPTION 'MODE_REF_INDEX_DEFINITION_OR_STATE_UNVERIFIED';
    END IF;
    IF fn IS NULL THEN
        CREATE FUNCTION runtime.position_mode_ref_values_v1(refs jsonb)
        RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
        SET search_path = pg_catalog AS $body$SELECT ARRAY(SELECT v.value FROM pg_catalog.jsonb_each_text(refs) AS v WHERE v.value IS NOT NULL ORDER BY v.key COLLATE "C")$body$;
    END IF;
END
$guard$;

-- Full-heap rehearsal (#642): 396.823s; bound only the concurrent build.
SET statement_timeout = '900s';
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_account_state_generations_mode_ref_values_v1
    ON runtime.account_state_generations
    USING gin (runtime.position_mode_ref_values_v1(position_mode_refs));
SET statement_timeout = '120s';

DO $guard$
DECLARE
    target oid := to_regclass('runtime.account_state_generations');
    fn oid := to_regprocedure('runtime.position_mode_ref_values_v1(jsonb)');
    idx oid := to_regclass('runtime.ix_account_state_generations_mode_ref_values_v1');
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres'
       OR current_database() <> 'cripta'
       OR current_setting('server_version_num')::integer / 10000 <> 16
       OR NOT EXISTS (
           SELECT 1 FROM pg_class WHERE oid = target AND relkind = 'r'
             AND pg_get_userbyid(relowner) = 'postgres'
       )
       OR NOT EXISTS (
           SELECT 1 FROM pg_attribute WHERE attrelid = target
             AND attname = 'position_mode_refs' AND NOT attisdropped
             AND atttypid = 'jsonb'::regtype AND attnotnull
       )
       OR NOT EXISTS (
           SELECT 1 FROM pg_constraint WHERE conrelid = target
             AND contype = 'c' AND convalidated
             AND pg_get_constraintdef(oid) =
                 'CHECK ((jsonb_typeof(position_mode_refs) = ''object''::text))'
       ) THEN
        RAISE EXCEPTION 'MODE_REF_INDEX_ACTOR_OR_SCHEMA_UNVERIFIED';
    END IF;

    IF fn IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_language l ON l.oid = p.prolang
        WHERE p.oid = fn AND pg_get_userbyid(p.proowner) = 'postgres'
          AND p.prokind = 'f' AND l.lanname = 'sql'
          AND p.prorettype = 'text[]'::regtype AND NOT p.proretset
          AND p.proargnames = ARRAY['refs']::text[]
          AND p.provolatile = 'i' AND p.proparallel = 's' AND p.proisstrict
          AND NOT p.prosecdef AND NOT p.proleakproof
          AND p.proconfig = ARRAY['search_path=pg_catalog']::text[]
          AND p.proacl IS NULL
          AND p.prosrc = $body$SELECT ARRAY(SELECT v.value FROM pg_catalog.jsonb_each_text(refs) AS v WHERE v.value IS NOT NULL ORDER BY v.key COLLATE "C")$body$
    ) THEN
        RAISE EXCEPTION 'MODE_REF_INDEX_FUNCTION_DEFINITION_UNVERIFIED';
    END IF;

    IF idx IS NOT NULL AND (
        fn IS NULL OR NOT EXISTS (
            SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            WHERE i.indexrelid = idx AND i.indrelid = target AND NOT i.indisunique
              AND pg_get_userbyid(c.relowner) = 'postgres'
              AND pg_get_indexdef(i.indexrelid) = $definition$CREATE INDEX ix_account_state_generations_mode_ref_values_v1 ON runtime.account_state_generations USING gin (runtime.position_mode_ref_values_v1(position_mode_refs))$definition$
              AND i.indisvalid AND i.indisready AND i.indislive
        )
    ) THEN
        RAISE EXCEPTION 'MODE_REF_INDEX_DEFINITION_OR_STATE_UNVERIFIED';
    END IF;
    IF fn IS NULL OR idx IS NULL THEN
        RAISE EXCEPTION 'MODE_REF_INDEX_OBJECT_MISSING';
    END IF;
END
$guard$;


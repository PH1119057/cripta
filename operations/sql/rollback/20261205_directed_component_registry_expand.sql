-- Stage 2.1 only: reverse a fresh, empty registry before any backfill.
-- Invoke only under the reviewed controller's release lock, with its exact
-- post-install catalog/ACL receipt and proof that the two roles were absent.
-- No CASCADE, no data deletion, no runtime role provisioning/activation.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '20s';
DO $guard$
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres' THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_REVERSE_ACTOR';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_namespace WHERE nspname = 'component_registry'
          AND nspowner = 'postgres'::regrole
    ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_REVERSE_SCHEMA';
    END IF;
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN
           ('cripta_component_registry_writer', 'cripta_component_registry_reader')
           AND NOT (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole
                    OR rolinherit OR rolreplication OR rolbypassrls)
           AND rolconnlimit = -1 AND rolconfig IS NULL) <> 2
       OR EXISTS (
           SELECT 1 FROM pg_auth_members m JOIN pg_roles r
             ON r.oid IN (m.roleid, m.member)
           WHERE r.rolname IN
               ('cripta_component_registry_writer', 'cripta_component_registry_reader')
       ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_REVERSE_ROLE_DRIFT';
    END IF;
END
$guard$;
LOCK TABLE component_registry.component_release,
    component_registry.component_contract,
    component_registry.deployment_generation,
    component_registry.deployment_generation_component,
    component_registry.compatibility_resolution,
    component_registry.compatibility_event,
    component_registry.runtime_reader_binding IN ACCESS EXCLUSIVE MODE;
DO $empty$
DECLARE
    n oid := 'component_registry'::regnamespace;
BEGIN
    IF EXISTS (SELECT 1 FROM component_registry.component_release)
       OR EXISTS (SELECT 1 FROM component_registry.component_contract)
       OR EXISTS (SELECT 1 FROM component_registry.deployment_generation)
       OR EXISTS (SELECT 1 FROM component_registry.deployment_generation_component)
       OR EXISTS (SELECT 1 FROM component_registry.compatibility_resolution)
       OR EXISTS (SELECT 1 FROM component_registry.compatibility_event)
       OR EXISTS (SELECT 1 FROM component_registry.runtime_reader_binding) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_REVERSE_NOT_EMPTY';
    END IF;
    IF (SELECT array_agg(relname::text ORDER BY relname::text)
        FROM pg_class WHERE relnamespace = n AND relkind = 'r')
        IS DISTINCT FROM ARRAY['compatibility_event', 'compatibility_resolution',
            'component_contract', 'component_release', 'deployment_generation',
            'deployment_generation_component', 'runtime_reader_binding']
       OR (SELECT array_agg(relname::text ORDER BY relname::text)
           FROM pg_class WHERE relnamespace = n AND relkind = 'v')
           IS DISTINCT FROM ARRAY['runtime_selected_member']
       OR (SELECT count(*) FROM pg_class WHERE relnamespace = n AND relkind = 'i') <> 12
       OR EXISTS (SELECT 1 FROM pg_class WHERE relnamespace = n
           AND (relkind NOT IN ('r', 'v', 'i') OR relowner <> 'postgres'::regrole))
       OR (SELECT array_agg(proname::text ORDER BY proname::text)
           FROM pg_proc WHERE pronamespace = n)
           IS DISTINCT FROM ARRAY['check_generation_transition',
               'check_resolution_contract', 'provision_runtime_reader',
               'require_committed_active_graph', 'require_prepared_generation',
               'require_unsealed_contract_manifest']
       OR EXISTS (SELECT 1 FROM pg_proc WHERE pronamespace = n
                    AND proowner <> 'postgres'::regrole)
       OR (SELECT array_agg(tgname::text ORDER BY tgname::text)
           FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
           WHERE c.relnamespace = n AND NOT t.tgisinternal)
           IS DISTINCT FROM ARRAY['committed_active_graph_required',
               'contract_only_before_selection', 'deployment_member_only_prepared',
               'generation_transition', 'resolution_exact_contract', 'resolution_only_prepared']
    THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_REVERSE_OBJECT_DRIFT';
    END IF;
END
$empty$;
DROP VIEW component_registry.runtime_selected_member RESTRICT;
DROP TABLE component_registry.compatibility_event RESTRICT;
DROP TABLE component_registry.compatibility_resolution RESTRICT;
DROP TABLE component_registry.deployment_generation_component RESTRICT;
DROP TABLE component_registry.deployment_generation RESTRICT;
DROP TABLE component_registry.component_contract RESTRICT;
DROP TABLE component_registry.component_release RESTRICT;
DROP TABLE component_registry.runtime_reader_binding RESTRICT;
DROP FUNCTION component_registry.provision_runtime_reader(text) RESTRICT;
DROP FUNCTION component_registry.require_committed_active_graph() RESTRICT;
DROP FUNCTION component_registry.check_generation_transition() RESTRICT;
DROP FUNCTION component_registry.check_resolution_contract() RESTRICT;
DROP FUNCTION component_registry.require_unsealed_contract_manifest() RESTRICT;
DROP FUNCTION component_registry.require_prepared_generation() RESTRICT;
DROP SCHEMA component_registry RESTRICT;
DROP ROLE cripta_component_registry_writer, cripta_component_registry_reader;
COMMIT;

-- ARCH 50.1.1 / DEV 50.6.1: additive control-plane registry, PR A.
-- Migration actor: postgres. Runtime cripta has no registry DML or ownership.
-- The permanent Release Controller will use the dedicated NOLOGIN role through
-- the separately attested local migration/control rail. No runtime reader is
-- granted access until its exact scoped reader and receipt are implemented.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '20s';

DO $registry_role$
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres' THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_MIGRATION_ACTOR';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cripta_component_registry_writer') THEN
        CREATE ROLE cripta_component_registry_writer
            NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles r
        WHERE r.rolname = 'cripta_component_registry_writer'
          AND NOT (r.rolcanlogin OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                   OR r.rolinherit OR r.rolreplication OR r.rolbypassrls)
          AND NOT EXISTS (
              SELECT 1 FROM pg_auth_members m WHERE m.roleid = r.oid OR m.member = r.oid
          )
    ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_WRITER_IDENTITY';
    END IF;
END
$registry_role$;

-- Deliberately do not silently adopt an existing schema: exact readback must
-- reconcile any prior migration outcome before another attempt.
CREATE SCHEMA component_registry AUTHORIZATION postgres;
REVOKE ALL ON SCHEMA component_registry FROM PUBLIC, cripta;

CREATE TABLE component_registry.component_release (
    component_id text NOT NULL CHECK (component_id <> ''),
    release_id text NOT NULL CHECK (release_id <> ''),
    source_commit text NOT NULL CHECK (source_commit ~ '^[0-9a-f]{40}$'),
    artifact_digest text NOT NULL CHECK (artifact_digest ~ '^[0-9a-f]{64}$'),
    dependency_closure_digest text NOT NULL CHECK (dependency_closure_digest ~ '^[0-9a-f]{64}$'),
    contract_manifest_digest text NOT NULL CHECK (contract_manifest_digest ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata) = 'object'),
    PRIMARY KEY (component_id, release_id)
);

CREATE TABLE component_registry.component_contract (
    component_id text NOT NULL,
    release_id text NOT NULL,
    contract_key text NOT NULL CHECK (contract_key <> ''),
    direction text NOT NULL CHECK (direction IN ('PROVIDES', 'REQUIRES')),
    contract_id text NOT NULL CHECK (contract_id <> ''),
    contract_version text,
    minimum_version text,
    maximum_exclusive text,
    provider_component_id text,
    schema_behavior_digest text NOT NULL CHECK (schema_behavior_digest ~ '^[0-9a-f]{64}$'),
    optional boolean NOT NULL DEFAULT false,
    PRIMARY KEY (component_id, release_id, contract_key),
    UNIQUE (component_id, release_id, contract_key, direction),
    FOREIGN KEY (component_id, release_id)
        REFERENCES component_registry.component_release,
    CHECK (
        (direction = 'PROVIDES' AND contract_version IS NOT NULL
         AND contract_version ~ '^(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)$'
         AND minimum_version IS NULL AND maximum_exclusive IS NULL
         AND provider_component_id IS NULL AND NOT optional)
        OR
        (direction = 'REQUIRES' AND contract_version IS NULL
         AND minimum_version IS NOT NULL AND maximum_exclusive IS NOT NULL
         AND minimum_version ~ '^(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)$'
         AND maximum_exclusive ~ '^(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)$'
         AND string_to_array(minimum_version, '.')::numeric[]
             < string_to_array(maximum_exclusive, '.')::numeric[]
         AND provider_component_id IS NOT NULL AND provider_component_id <> '')
    )
);
CREATE UNIQUE INDEX component_contract_provided_version_unique
    ON component_registry.component_contract(component_id, release_id, contract_id, contract_version)
    WHERE direction = 'PROVIDES';

-- A generation is one selected graph; its immutable member rows identify exact releases.
CREATE TABLE component_registry.deployment_generation (
    generation_id text PRIMARY KEY CHECK (generation_id <> ''),
    state text NOT NULL CHECK (state IN ('PREPARED', 'ACTIVE', 'SUPERSEDED', 'ABORTED')),
    prepared_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    activated_at timestamptz,
    superseded_at timestamptz,
    aborted_at timestamptz,
    previous_generation_id text REFERENCES component_registry.deployment_generation,
    rollback_of text REFERENCES component_registry.deployment_generation,
    CHECK (previous_generation_id IS DISTINCT FROM generation_id
           AND rollback_of IS DISTINCT FROM generation_id),
    CHECK (
        (state = 'PREPARED' AND activated_at IS NULL AND superseded_at IS NULL AND aborted_at IS NULL)
        OR (state = 'ACTIVE' AND activated_at IS NOT NULL AND superseded_at IS NULL
            AND aborted_at IS NULL AND activated_at >= prepared_at)
        OR (state = 'SUPERSEDED' AND activated_at IS NOT NULL AND superseded_at IS NOT NULL
            AND aborted_at IS NULL AND superseded_at >= activated_at AND activated_at >= prepared_at)
        OR (state = 'ABORTED' AND activated_at IS NULL AND superseded_at IS NULL
            AND aborted_at IS NOT NULL AND aborted_at >= prepared_at)
    )
);
CREATE UNIQUE INDEX deployment_generation_single_active
    ON component_registry.deployment_generation(state) WHERE state = 'ACTIVE';

CREATE TABLE component_registry.deployment_generation_component (
    generation_id text NOT NULL REFERENCES component_registry.deployment_generation,
    component_id text NOT NULL,
    release_id text NOT NULL,
    installed_at timestamptz NOT NULL,
    receipt_digest text NOT NULL CHECK (receipt_digest ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (generation_id, component_id),
    UNIQUE (generation_id, component_id, release_id),
    FOREIGN KEY (component_id, release_id)
        REFERENCES component_registry.component_release
);

CREATE TABLE component_registry.compatibility_resolution (
    generation_id text NOT NULL,
    consumer_component_id text NOT NULL,
    consumer_release_id text NOT NULL,
    requirement_id text NOT NULL,
    requirement_direction text NOT NULL DEFAULT 'REQUIRES' CHECK (requirement_direction = 'REQUIRES'),
    provider_component_id text,
    provider_release_id text,
    provider_contract_key text,
    provider_direction text NOT NULL DEFAULT 'PROVIDES' CHECK (provider_direction = 'PROVIDES'),
    resolution text NOT NULL CHECK (resolution IN ('COMPATIBLE', 'DEGRADED', 'BLOCKED_INPUT_CONTRACT')),
    reason text NOT NULL CHECK (reason <> ''),
    checked_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (generation_id, consumer_component_id, requirement_id),
    FOREIGN KEY (generation_id, consumer_component_id, consumer_release_id)
        REFERENCES component_registry.deployment_generation_component
                   (generation_id, component_id, release_id),
    FOREIGN KEY (consumer_component_id, consumer_release_id, requirement_id, requirement_direction)
        REFERENCES component_registry.component_contract
                   (component_id, release_id, contract_key, direction),
    FOREIGN KEY (generation_id, provider_component_id, provider_release_id)
        REFERENCES component_registry.deployment_generation_component
                   (generation_id, component_id, release_id),
    FOREIGN KEY (provider_component_id, provider_release_id, provider_contract_key, provider_direction)
        REFERENCES component_registry.component_contract
                   (component_id, release_id, contract_key, direction),
    CHECK ((provider_component_id IS NULL) = (provider_release_id IS NULL)),
    CHECK (
        (resolution = 'COMPATIBLE' AND provider_component_id IS NOT NULL
         AND provider_contract_key IS NOT NULL)
        OR (resolution <> 'COMPATIBLE' AND provider_contract_key IS NULL)
    )
);

CREATE TABLE component_registry.compatibility_event (
    event_id text PRIMARY KEY CHECK (event_id <> ''),
    generation_id text NOT NULL REFERENCES component_registry.deployment_generation,
    event_kind text NOT NULL CHECK (event_kind IN ('PREPARE', 'ACTIVATE', 'ROLLBACK', 'RESOLVE', 'ABORT')),
    occurred_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object')
);

CREATE FUNCTION component_registry.require_prepared_generation()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, component_registry AS $body$
BEGIN
    PERFORM 1 FROM component_registry.deployment_generation
    WHERE generation_id = NEW.generation_id AND state = 'PREPARED' FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_GENERATION_NOT_PREPARED' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$body$;
CREATE TRIGGER deployment_member_only_prepared
    BEFORE INSERT ON component_registry.deployment_generation_component
    FOR EACH ROW EXECUTE FUNCTION component_registry.require_prepared_generation();
CREATE TRIGGER resolution_only_prepared
    BEFORE INSERT ON component_registry.compatibility_resolution
    FOR EACH ROW EXECUTE FUNCTION component_registry.require_prepared_generation();

CREATE FUNCTION component_registry.require_unsealed_contract_manifest()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, component_registry AS $body$
BEGIN
    IF EXISTS (
        SELECT 1 FROM component_registry.deployment_generation_component
        WHERE component_id = NEW.component_id AND release_id = NEW.release_id
    ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_RELEASE_ALREADY_SELECTED' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$body$;
CREATE TRIGGER contract_only_before_selection
    BEFORE INSERT ON component_registry.component_contract
    FOR EACH ROW EXECUTE FUNCTION component_registry.require_unsealed_contract_manifest();

CREATE FUNCTION component_registry.check_resolution_contract()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, component_registry AS $body$
DECLARE
    req component_registry.component_contract%ROWTYPE;
    prov component_registry.component_contract%ROWTYPE;
BEGIN
    SELECT * INTO req FROM component_registry.component_contract
    WHERE component_id = NEW.consumer_component_id AND release_id = NEW.consumer_release_id
      AND contract_key = NEW.requirement_id AND direction = 'REQUIRES';
    IF NOT FOUND OR (NEW.provider_component_id IS NOT NULL
                     AND NEW.provider_component_id <> req.provider_component_id) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_REQUIREMENT_IDENTITY' USING ERRCODE = '23514';
    END IF;
    IF NEW.resolution = 'COMPATIBLE' THEN
        SELECT * INTO prov FROM component_registry.component_contract
        WHERE component_id = NEW.provider_component_id AND release_id = NEW.provider_release_id
          AND contract_key = NEW.provider_contract_key AND direction = 'PROVIDES';
        IF NOT FOUND OR prov.contract_id <> req.contract_id
           OR prov.schema_behavior_digest <> req.schema_behavior_digest
           OR string_to_array(prov.contract_version, '.')::numeric[]
                < string_to_array(req.minimum_version, '.')::numeric[]
           OR string_to_array(prov.contract_version, '.')::numeric[]
                >= string_to_array(req.maximum_exclusive, '.')::numeric[] THEN
            RAISE EXCEPTION 'COMPONENT_REGISTRY_CONTRACT_MISMATCH' USING ERRCODE = '23514';
        END IF;
    ELSIF (NEW.resolution = 'DEGRADED') <> req.optional THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_OPTIONALITY_MISMATCH' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$body$;
CREATE TRIGGER resolution_exact_contract
    BEFORE INSERT ON component_registry.compatibility_resolution
    FOR EACH ROW EXECUTE FUNCTION component_registry.check_resolution_contract();

CREATE FUNCTION component_registry.check_generation_transition()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, component_registry AS $body$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'PREPARED' THEN
            RAISE EXCEPTION 'COMPONENT_REGISTRY_PREPARE_REQUIRED' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT ((OLD.state = 'PREPARED' AND NEW.state IN ('ACTIVE', 'ABORTED'))
            OR (OLD.state = 'ACTIVE' AND NEW.state = 'SUPERSEDED'
                AND OLD.activated_at = NEW.activated_at)) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_TRANSITION' USING ERRCODE = '23514';
    END IF;
    IF NEW.state = 'ACTIVE' THEN
        IF NOT EXISTS (
            SELECT 1 FROM component_registry.deployment_generation_component
            WHERE generation_id = NEW.generation_id
        ) OR EXISTS (
            SELECT 1
            FROM component_registry.deployment_generation_component m
            JOIN component_registry.component_contract r
              ON (r.component_id, r.release_id) = (m.component_id, m.release_id)
             AND r.direction = 'REQUIRES'
            LEFT JOIN component_registry.compatibility_resolution c
              ON (c.generation_id, c.consumer_component_id, c.requirement_id)
                 = (m.generation_id, m.component_id, r.contract_key)
            WHERE m.generation_id = NEW.generation_id
              AND (c.resolution IS NULL
                   OR (NOT r.optional AND c.resolution <> 'COMPATIBLE'))
        ) THEN
            RAISE EXCEPTION 'COMPONENT_REGISTRY_GRAPH_UNRESOLVED' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END
$body$;
CREATE TRIGGER generation_transition
    BEFORE INSERT OR UPDATE ON component_registry.deployment_generation
    FOR EACH ROW EXECUTE FUNCTION component_registry.check_generation_transition();

-- A fresh registry may have no active generation before first activation.
-- Once any activation has occurred, the transaction must end with one
-- ACTIVE graph. A supersede+activate pair is permitted within that transaction,
-- not as two independent commits. The partial unique index supplies at-most-one.
CREATE FUNCTION component_registry.require_committed_active_graph()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, component_registry AS $body$
BEGIN
    IF EXISTS (
        SELECT 1 FROM component_registry.deployment_generation
        WHERE activated_at IS NOT NULL
    ) AND NOT EXISTS (
        SELECT 1 FROM component_registry.deployment_generation WHERE state = 'ACTIVE'
    ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_ACTIVE_GRAPH_REQUIRED' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END
$body$;
CREATE CONSTRAINT TRIGGER committed_active_graph_required
    AFTER INSERT OR UPDATE ON component_registry.deployment_generation
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION component_registry.require_committed_active_graph();

REVOKE ALL ON ALL TABLES IN SCHEMA component_registry FROM PUBLIC, cripta;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA component_registry FROM PUBLIC, cripta;
GRANT USAGE ON SCHEMA component_registry TO cripta_component_registry_writer;
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA component_registry TO cripta_component_registry_writer;
GRANT UPDATE (state, activated_at, superseded_at, aborted_at)
    ON component_registry.deployment_generation TO cripta_component_registry_writer;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA component_registry TO cripta_component_registry_writer;


-- Runtime reader admission is independent of registry writer admission.
-- The migration actor owns this ACL configuration; no runtime or release
-- writer may bind itself. No login, role membership or component binding is
-- created here. Provisioning exact authenticated readers is a later gate.
DO $registry_reader$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cripta_component_registry_reader') THEN
        CREATE ROLE cripta_component_registry_reader
            NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles r
        WHERE r.rolname = 'cripta_component_registry_reader'
          AND NOT (r.rolcanlogin OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                   OR r.rolinherit OR r.rolreplication OR r.rolbypassrls)
          AND NOT EXISTS (
              SELECT 1 FROM pg_auth_members m WHERE m.roleid = r.oid OR m.member = r.oid
          )
    ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_READER_IDENTITY';
    END IF;
END
$registry_reader$;

CREATE TABLE component_registry.runtime_reader_binding (
    reader_role oid PRIMARY KEY,
    reader_name name NOT NULL UNIQUE CHECK (
        reader_name NOT IN ('cripta', 'postgres', 'cripta_component_registry_writer',
                            'cripta_component_registry_reader')
    ),
    component_id text NOT NULL CHECK (component_id <> '')
);

-- Bind by authenticated session role AND exact catalog identity. The view
-- has no component selector supplied by the caller and exposes no history,
-- provider/consumer inventory, metadata, or audit. A SET ROLE to the group
-- does not gain a binding. The receipt digest commits to the own resolutions.
-- The view owner is the migration actor; only the narrowly projected SELECT
-- is available to an admitted reader, never the underlying tables.
CREATE VIEW component_registry.runtime_selected_member
WITH (security_barrier = true) AS
SELECT g.generation_id, m.component_id, m.release_id, r.source_commit,
       r.artifact_digest, r.dependency_closure_digest, m.receipt_digest
FROM component_registry.runtime_reader_binding b
JOIN pg_catalog.pg_roles login
  ON login.oid = b.reader_role AND login.rolname = b.reader_name
JOIN component_registry.deployment_generation_component m
  ON m.component_id = b.component_id
JOIN component_registry.deployment_generation g
  ON g.generation_id = m.generation_id AND g.state = 'ACTIVE'
JOIN component_registry.component_release r
  ON (r.component_id, r.release_id) = (m.component_id, m.release_id)
WHERE login.rolname = session_user AND current_user = session_user
  AND login.rolcanlogin
  AND NOT (login.rolsuper OR login.rolcreatedb OR login.rolcreaterole
           OR login.rolreplication OR login.rolbypassrls);

REVOKE ALL ON TABLE component_registry.runtime_reader_binding,
    component_registry.runtime_selected_member
    FROM PUBLIC, cripta, cripta_component_registry_writer, cripta_component_registry_reader;
GRANT USAGE ON SCHEMA component_registry TO cripta_component_registry_reader;
GRANT SELECT ON component_registry.runtime_selected_member TO cripta_component_registry_reader;


-- Fixed scoped reader identity provisioning, invoked only by the reviewed
-- migration/control actor. NOLOGIN by default: authentication provisioning
-- through the approved secret/OS identity rail is a separate acceptance gate.
-- This function never generates passwords, changes pg_hba, enables LOGIN,
-- adopts an arbitrary existing role, or binds the shared runtime role.
CREATE FUNCTION component_registry.provision_runtime_reader(p_component text)
RETURNS name
LANGUAGE plpgsql
SET search_path = pg_catalog, component_registry
AS $provision$
DECLARE
    role_name name;
    role_oid oid;
    reader_oid oid;
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres' THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_READER_PROVISION_ACTOR';
    END IF;
    IF p_component IS NULL OR p_component NOT IN (
        'MARKET_SOURCE', 'ENTRY_OBSERVER', 'ENTRY_MAIN', 'ENTRY_SUB',
        'PRIVATE_RUNTIME', 'EXIT', 'GATEWAY', 'BYBIT_LATENCY', 'HEALTH_MONITOR',
        'M3_TRADE_ANALYST', 'DISPATCHER_V2', 'DISPATCHER_CONTEXT_CORRELATOR',
        'SAFETY_OBSERVER', 'SHADOW_COMMAND_WORKER', 'OPPORTUNITY_TRACKER',
        'ACCOUNT_POSITION_SUB', 'POSITION_SUPERVISOR', 'JOB_INTAKE', 'JOB_RUNNER',
        'UNIVERSAL_EXIT_SHADOW', 'LIFECYCLE_SUPERVISOR', 'ACCOUNT_LIFECYCLE_SUB',
        'RUNTIME_RECOVERY_SUPERVISOR'
    ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_READER_COMPONENT_SCOPE';
    END IF;
    -- Serialize provisioning under the same bounded database control lock
    -- namespace, independently of caller-supplied role names.
    PERFORM pg_advisory_xact_lock(190122, 20261205);
    role_name := ('cripta_registry_' || lower(p_component))::name;
    SELECT oid INTO role_oid FROM pg_roles WHERE rolname = role_name;
    SELECT oid INTO reader_oid FROM pg_roles
        WHERE rolname = 'cripta_component_registry_reader'
          AND NOT (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole
                   OR rolinherit OR rolreplication OR rolbypassrls);
    IF reader_oid IS NULL OR EXISTS (
        SELECT 1 FROM pg_auth_members WHERE member = reader_oid
    ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_READER_GROUP_DRIFT';
    END IF;
    IF role_oid IS NULL THEN
        IF EXISTS (
            SELECT 1 FROM component_registry.runtime_reader_binding
            WHERE reader_name = role_name OR component_id = p_component
        ) THEN
            RAISE EXCEPTION 'COMPONENT_REGISTRY_READER_BINDING_STALE';
        END IF;
        EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                       'INHERIT NOREPLICATION NOBYPASSRLS', role_name);
        EXECUTE format('GRANT cripta_component_registry_reader TO %I '
                       'WITH INHERIT TRUE, SET FALSE, ADMIN FALSE', role_name);
        SELECT oid INTO STRICT role_oid FROM pg_roles WHERE rolname = role_name;
        INSERT INTO component_registry.runtime_reader_binding
            (reader_role, reader_name, component_id)
        VALUES (role_oid, role_name, p_component);
    END IF;
    -- Existing exact bindings may be reconciled without replacing their
    -- authentication. Unexpected role or binding is never adopted/repaired.
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE oid = role_oid AND rolname = role_name
          AND rolinherit AND NOT (rolsuper OR rolcreatedb OR rolcreaterole
                                 OR rolreplication OR rolbypassrls)
    ) OR NOT EXISTS (
        SELECT 1 FROM component_registry.runtime_reader_binding
        WHERE reader_role = role_oid AND reader_name = role_name
          AND component_id = p_component
    ) OR (SELECT count(*) FROM component_registry.runtime_reader_binding
          WHERE component_id = p_component) <> 1
      OR (SELECT count(*) FROM pg_auth_members WHERE member = role_oid) <> 1
      OR EXISTS (SELECT 1 FROM pg_auth_members WHERE roleid = role_oid)
      OR NOT EXISTS (
          SELECT 1 FROM pg_auth_members WHERE roleid = reader_oid AND member = role_oid
              AND inherit_option AND NOT set_option AND NOT admin_option
      ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_READER_IDENTITY_DRIFT';
    END IF;
    IF NOT has_schema_privilege(role_oid, 'component_registry', 'USAGE')
       OR has_schema_privilege(role_oid, 'component_registry', 'CREATE')
       OR NOT has_table_privilege(
           role_oid, 'component_registry.runtime_selected_member', 'SELECT'
       ) OR EXISTS (
           SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'component_registry' AND c.relkind IN ('r', 'v')
             AND (has_table_privilege(role_oid, c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE')
                  OR (c.relname <> 'runtime_selected_member'
                      AND has_table_privilege(role_oid, c.oid, 'SELECT')))
       ) THEN
        RAISE EXCEPTION 'COMPONENT_REGISTRY_READER_ACL_DRIFT';
    END IF;
    RETURN role_name;
END
$provision$;

REVOKE ALL ON FUNCTION component_registry.provision_runtime_reader(text)
    FROM PUBLIC, cripta, cripta_component_registry_writer, cripta_component_registry_reader;

COMMIT;

-- SM-03: immutable causal checkpoints and candidate facts. No execution grants.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '20s';

CREATE TABLE IF NOT EXISTS strategy_monitor.compute_scopes (
    scope_id text PRIMARY KEY CHECK (scope_id ~ '^[0-9a-f]{64}$'),
    activation_id text NOT NULL,
    activation_event_id bigint NOT NULL,
    strategy_id text NOT NULL,
    strategy_version text NOT NULL,
    card_fingerprint text NOT NULL,
    entry_plan_fingerprint text NOT NULL,
    source_id text NOT NULL REFERENCES identity.market_sources(market_source_id),
    instrument_id text NOT NULL REFERENCES identity.instruments(instrument_id),
    symbol text NOT NULL CHECK (btrim(symbol) <> ''),
    UNIQUE (activation_id, activation_event_id, entry_plan_fingerprint, source_id, instrument_id),
    FOREIGN KEY (activation_id, activation_event_id)
        REFERENCES strategy_monitor.demand_manifests(activation_id, activation_event_id),
    FOREIGN KEY (activation_id, strategy_id, strategy_version, card_fingerprint)
        REFERENCES strategy_entry.strategy_activations(
            activation_id, strategy_id, strategy_version, strategy_config_fingerprint
        ),
    FOREIGN KEY (entry_plan_fingerprint, strategy_id, strategy_version, card_fingerprint)
        REFERENCES strategy_entry.entry_plans(
            entry_plan_fingerprint, strategy_id, strategy_version, strategy_config_fingerprint
        )
);

CREATE TABLE IF NOT EXISTS strategy_monitor.compute_checkpoints (
    scope_id text NOT NULL REFERENCES strategy_monitor.compute_scopes(scope_id),
    publication_id bigint NOT NULL REFERENCES analytics.market_publications(publication_id),
    event_index integer NOT NULL DEFAULT 0 CHECK (event_index >= 0),
    previous_publication_id bigint,
    previous_event_index integer CHECK (previous_event_index >= 0),
    source_event_id text NOT NULL CHECK (btrim(source_event_id) <> ''),
    event_at timestamptz NOT NULL,
    input_digest text NOT NULL CHECK (input_digest ~ '^[0-9a-f]{64}$'),
    algorithm_state jsonb NOT NULL CHECK (jsonb_typeof(algorithm_state) = 'object'),
    candidate_count integer NOT NULL CHECK (candidate_count BETWEEN 0 AND 2),
    committed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, publication_id, event_index),
    UNIQUE (scope_id, source_event_id),
    UNIQUE NULLS NOT DISTINCT (scope_id, previous_publication_id, previous_event_index),
    CHECK (
        (previous_publication_id IS NULL AND previous_event_index IS NULL AND event_index=0)
        OR (previous_publication_id IS NOT NULL AND previous_event_index IS NOT NULL AND (
            (previous_publication_id=publication_id AND event_index=previous_event_index+1)
            OR (previous_publication_id<publication_id AND event_index=0)
        ))
    ),
    FOREIGN KEY (scope_id, previous_publication_id, previous_event_index)
        REFERENCES strategy_monitor.compute_checkpoints(scope_id, publication_id, event_index)
);

CREATE TABLE IF NOT EXISTS strategy_monitor.entry_candidate_facts (
    candidate_id text PRIMARY KEY CHECK (candidate_id ~ '^[0-9a-f]{64}$'),
    scope_id text NOT NULL,
    publication_id bigint NOT NULL,
    event_index integer NOT NULL DEFAULT 0 CHECK (event_index >= 0),
    direction text NOT NULL CHECK (direction IN ('LONG', 'SHORT')),
    reference_price numeric NOT NULL CHECK (
        reference_price > 0 AND reference_price < 'Infinity'::numeric
    ),
    event_at timestamptz NOT NULL,
    valid_until timestamptz NOT NULL CHECK (valid_until > event_at),
    details jsonb NOT NULL CHECK (jsonb_typeof(details) = 'object'),
    UNIQUE (scope_id, publication_id, event_index, direction),
    FOREIGN KEY (scope_id, publication_id, event_index)
        REFERENCES strategy_monitor.compute_checkpoints(scope_id, publication_id, event_index)
);

CREATE TABLE IF NOT EXISTS strategy_monitor.compute_state (
    scope_id text PRIMARY KEY REFERENCES strategy_monitor.compute_scopes(scope_id),
    input_ok boolean,
    output_ok boolean,
    publication_id bigint,
    event_index integer CHECK (event_index >= 0),
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    observed_at timestamptz NOT NULL,
    CHECK ((output_ok IS TRUE) = (publication_id IS NOT NULL)),
    CHECK ((publication_id IS NULL) = (event_index IS NULL)),
    FOREIGN KEY (scope_id, publication_id, event_index)
        REFERENCES strategy_monitor.compute_checkpoints(scope_id, publication_id, event_index)
);

CREATE TABLE IF NOT EXISTS strategy_monitor.activation_state (
    activation_id text NOT NULL REFERENCES strategy_entry.strategy_activations(activation_id),
    activation_event_id bigint NOT NULL
        REFERENCES strategy_entry.strategy_activation_events(activation_event_id),
    config_ok boolean NOT NULL,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (activation_id, activation_event_id)
);

CREATE OR REPLACE VIEW strategy_monitor.current_entry_candidates AS
SELECT f.candidate_id, s.activation_id, s.activation_event_id, s.strategy_id,
       s.strategy_version, s.card_fingerprint, s.entry_plan_fingerprint,
       s.source_id, s.instrument_id, s.symbol, f.publication_id, p.source_event_id,
       f.direction, f.reference_price, f.event_at, f.valid_until, f.details, f.event_index
FROM strategy_monitor.entry_candidate_facts f
JOIN strategy_monitor.compute_checkpoints p USING (scope_id, publication_id, event_index)
JOIN strategy_monitor.compute_scopes s USING (scope_id)
JOIN strategy_monitor.compute_state h USING (scope_id)
JOIN strategy_monitor.activation_state a
  ON a.activation_id=s.activation_id AND a.activation_event_id=s.activation_event_id
WHERE a.config_ok
  AND h.input_ok IS TRUE AND h.output_ok IS TRUE
  AND (p.publication_id,p.event_index) <= (h.publication_id,h.event_index)
  AND h.observed_at <= clock_timestamp()
  AND extract(epoch FROM clock_timestamp() - h.observed_at) < (
      SELECT min(d.freshness_seconds) FROM strategy_monitor.current_data_demands d
      WHERE d.activation_id=s.activation_id AND d.activation_event_id=s.activation_event_id
        AND d.symbol=s.symbol
  )
  AND f.valid_until > clock_timestamp()
  AND f.event_at = p.event_at
  AND EXISTS (
      SELECT 1 FROM strategy_monitor.current_data_demands d
      WHERE d.activation_id=s.activation_id AND d.activation_event_id=s.activation_event_id
        AND d.source_id=s.source_id AND d.instrument_id=s.instrument_id AND d.symbol=s.symbol
  )
  AND p.candidate_count = (
      SELECT count(*) FROM strategy_monitor.entry_candidate_facts x
      WHERE x.scope_id=p.scope_id AND x.publication_id=p.publication_id AND x.event_index=p.event_index
  );

DO $immutable$
DECLARE target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['compute_scopes', 'compute_checkpoints', 'entry_candidate_facts']
    LOOP
        EXECUTE format(
            'DROP TRIGGER IF EXISTS %I ON strategy_monitor.%I', target || '_immutable', target
        );
        EXECUTE format(
            'CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON strategy_monitor.%I '
            'FOR EACH ROW EXECUTE FUNCTION strategy_entry.reject_immutable_change()',
            target || '_immutable', target
        );
    END LOOP;
END
$immutable$;

REVOKE ALL ON strategy_monitor.compute_scopes, strategy_monitor.compute_checkpoints,
    strategy_monitor.entry_candidate_facts, strategy_monitor.compute_state,
    strategy_monitor.activation_state, strategy_monitor.current_entry_candidates FROM PUBLIC, cripta;
GRANT SELECT, INSERT ON strategy_monitor.compute_scopes, strategy_monitor.compute_checkpoints,
    strategy_monitor.entry_candidate_facts TO cripta;
GRANT SELECT, INSERT, UPDATE ON strategy_monitor.compute_state,
    strategy_monitor.activation_state TO cripta;
GRANT SELECT ON strategy_monitor.current_entry_candidates TO cripta;
COMMIT;

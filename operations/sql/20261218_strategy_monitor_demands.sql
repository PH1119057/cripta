-- SM-02: additive, immutable market demand contract. No trading or runtime cutover.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '20s';

CREATE SCHEMA IF NOT EXISTS strategy_monitor AUTHORIZATION postgres;
REVOKE ALL ON SCHEMA strategy_monitor FROM PUBLIC;
GRANT USAGE ON SCHEMA strategy_monitor TO cripta;

CREATE TABLE IF NOT EXISTS strategy_monitor.data_type_grains (
    data_type_id text NOT NULL CHECK (btrim(data_type_id) <> ''),
    grain text NOT NULL CHECK (btrim(grain) <> ''),
    description text NOT NULL CHECK (btrim(description) <> ''),
    PRIMARY KEY (data_type_id, grain)
);

-- Describe data semantics, not strategy parameters or a promise of availability.
INSERT INTO strategy_monitor.data_type_grains(data_type_id, grain, description)
VALUES
    ('closed_candle.v1', '5m', 'Confirmed closed five-minute candle'),
    ('closed_candle.v1', '15m', 'Confirmed closed fifteen-minute candle'),
    ('public_trade.v1', 'event', 'Original public trade event')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS strategy_monitor.demand_manifests (
    activation_id text NOT NULL,
    activation_event_id bigint NOT NULL
        REFERENCES strategy_entry.strategy_activation_events(activation_event_id),
    strategy_id text NOT NULL,
    strategy_version text NOT NULL,
    card_fingerprint text NOT NULL,
    algorithm_id text NOT NULL CHECK (btrim(algorithm_id) <> ''),
    demand_count integer NOT NULL CHECK (demand_count > 0),
    published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (activation_id, activation_event_id),
    UNIQUE (activation_id, activation_event_id, demand_count),
    FOREIGN KEY (activation_id, strategy_id, strategy_version, card_fingerprint)
        REFERENCES strategy_entry.strategy_activations(
            activation_id, strategy_id, strategy_version, strategy_config_fingerprint
        )
);

CREATE TABLE IF NOT EXISTS strategy_monitor.data_demands (
    activation_id text NOT NULL,
    activation_event_id bigint NOT NULL,
    demand_count integer NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal >= 1 AND ordinal <= demand_count),
    data_type_id text NOT NULL,
    grain text NOT NULL,
    source_id text NOT NULL REFERENCES identity.market_sources(market_source_id),
    instrument_id text NOT NULL REFERENCES identity.instruments(instrument_id),
    symbol text NOT NULL CHECK (btrim(symbol) <> ''),
    history_units bigint NOT NULL CHECK (history_units >= 0),
    freshness_seconds bigint NOT NULL CHECK (freshness_seconds > 0),
    causal_anchor text NOT NULL CHECK (btrim(causal_anchor) <> ''),
    provenance text NOT NULL CHECK (btrim(provenance) <> ''),
    PRIMARY KEY (activation_id, activation_event_id, ordinal),
    UNIQUE (
        activation_id, activation_event_id, data_type_id, grain, source_id, instrument_id
    ),
    FOREIGN KEY (activation_id, activation_event_id, demand_count)
        REFERENCES strategy_monitor.demand_manifests(
            activation_id, activation_event_id, demand_count
        ),
    FOREIGN KEY (data_type_id, grain)
        REFERENCES strategy_monitor.data_type_grains(data_type_id, grain)
);

-- The append-only activation journal is the generation fence: no demand from
-- an earlier enable event can reappear on re-enable, even with the same card.
CREATE OR REPLACE VIEW strategy_monitor.current_data_demands AS
SELECT d.activation_id, d.activation_event_id, m.strategy_id, m.strategy_version,
       m.card_fingerprint, m.algorithm_id, d.data_type_id, d.grain,
       d.source_id, d.instrument_id, d.symbol, d.history_units,
       d.freshness_seconds, d.causal_anchor, d.provenance
FROM strategy_monitor.demand_manifests m
JOIN strategy_entry.strategy_activations a USING (activation_id)
JOIN LATERAL (
    SELECT e.activation_event_id, e.enabled
    FROM strategy_entry.strategy_activation_events e
    WHERE e.activation_id = a.activation_id
    ORDER BY e.activation_event_id DESC LIMIT 1
) e ON e.activation_event_id = m.activation_event_id AND e.enabled
JOIN strategy_monitor.data_demands d
    ON d.activation_id = m.activation_id
   AND d.activation_event_id = m.activation_event_id
WHERE a.enabled
  AND (
    SELECT count(*)
    FROM strategy_monitor.data_demands x
    JOIN identity.market_sources s ON s.market_source_id = x.source_id
    JOIN identity.instruments i ON i.instrument_id = x.instrument_id
    WHERE x.activation_id = m.activation_id
      AND x.activation_event_id = m.activation_event_id
      AND s.status = 'ACTIVE' AND i.status = 'ACTIVE'
      AND s.venue_id = i.venue_id AND i.external_symbol = x.symbol
  ) = m.demand_count;

DO $immutable$
DECLARE target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['data_type_grains', 'demand_manifests', 'data_demands']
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

REVOKE ALL ON strategy_monitor.data_type_grains,
    strategy_monitor.demand_manifests, strategy_monitor.data_demands,
    strategy_monitor.current_data_demands FROM PUBLIC, cripta;
GRANT SELECT ON strategy_monitor.data_type_grains, strategy_monitor.current_data_demands TO cripta;
GRANT SELECT, INSERT ON strategy_monitor.demand_manifests, strategy_monitor.data_demands TO cripta;
COMMIT;

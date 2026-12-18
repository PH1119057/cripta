-- SM-04: shared market demand read model and outstanding Exit pins.
-- No changes to positions, execution, raw market history or active producers.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '20s';

CREATE SCHEMA IF NOT EXISTS market_source AUTHORIZATION postgres;
REVOKE ALL ON SCHEMA market_source FROM PUBLIC;
GRANT USAGE ON SCHEMA market_source TO cripta;

INSERT INTO strategy_monitor.data_type_grains(data_type_id,grain,description)
VALUES
    ('closed_candle.v1','1m','Confirmed closed one-minute candle'),
    ('closed_candle.v1','60m','Confirmed closed sixty-minute candle'),
    ('ticker.v1','event','Original public ticker observation')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS market_source.position_demand_manifests (
    position_id text PRIMARY KEY REFERENCES runtime.position_ownership(position_id),
    exit_plan_fingerprint text NOT NULL REFERENCES strategy_entry.exit_plans(exit_plan_fingerprint),
    demand_count integer NOT NULL CHECK (demand_count > 0),
    published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(position_id,demand_count)
);

CREATE TABLE IF NOT EXISTS market_source.position_demands (
    position_id text NOT NULL,
    demand_count integer NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND demand_count),
    data_type_id text NOT NULL,
    grain text NOT NULL,
    source_id text NOT NULL REFERENCES identity.market_sources(market_source_id),
    instrument_id text NOT NULL REFERENCES identity.instruments(instrument_id),
    symbol text NOT NULL CHECK (btrim(symbol) <> ''),
    history_units bigint NOT NULL CHECK (history_units >= 0),
    freshness_seconds bigint NOT NULL CHECK (freshness_seconds > 0),
    causal_anchor text NOT NULL CHECK (btrim(causal_anchor) <> ''),
    provenance text NOT NULL CHECK (btrim(provenance) <> ''),
    PRIMARY KEY(position_id,ordinal),
    UNIQUE(position_id,data_type_id,grain,source_id,instrument_id),
    FOREIGN KEY(position_id,demand_count)
        REFERENCES market_source.position_demand_manifests(position_id,demand_count),
    FOREIGN KEY(data_type_id,grain)
        REFERENCES strategy_monitor.data_type_grains(data_type_id,grain)
);

-- Signed close/reconciliation stays with the existing position owner. A
-- position in reconciliation is outstanding, regardless of activation state.
CREATE OR REPLACE VIEW market_source.current_position_demands AS
SELECT d.position_id,m.exit_plan_fingerprint,d.data_type_id,d.grain,d.source_id,
       d.instrument_id,d.symbol,d.history_units,d.freshness_seconds,d.causal_anchor,d.provenance
FROM market_source.position_demand_manifests m
JOIN runtime.position_ownership p USING(position_id)
JOIN market_source.position_demands d USING(position_id)
WHERE p.state IN ('OPEN','RECONCILIATION_REQUIRED')
  AND p.exit_plan_fingerprint=m.exit_plan_fingerprint
  AND EXISTS (
      SELECT 1 FROM market_source.position_demands a
      WHERE a.position_id=m.position_id AND a.symbol=p.symbol
  )
  AND m.demand_count=(
      SELECT count(*) FROM market_source.position_demands x
      JOIN identity.market_sources s ON s.market_source_id=x.source_id
      JOIN identity.instruments i ON i.instrument_id=x.instrument_id
      WHERE x.position_id=m.position_id
        AND s.status='ACTIVE' AND i.status='ACTIVE'
        AND s.venue_id=i.venue_id AND i.external_symbol=x.symbol
  );

CREATE OR REPLACE VIEW market_source.current_demands AS
SELECT 'STRATEGY'::text AS owner_kind,d.activation_id AS owner_id,
       d.activation_event_id::text AS revision,d.data_type_id,d.grain,d.source_id,
       d.instrument_id,d.symbol,i.product_category AS product,d.history_units,
       d.freshness_seconds,d.causal_anchor,d.provenance
FROM strategy_monitor.current_data_demands d
JOIN identity.instruments i ON i.instrument_id=d.instrument_id
UNION ALL
SELECT 'POSITION'::text,d.position_id,d.exit_plan_fingerprint,d.data_type_id,d.grain,
       d.source_id,d.instrument_id,d.symbol,i.product_category,d.history_units,
       d.freshness_seconds,d.causal_anchor,d.provenance
FROM market_source.current_position_demands d
JOIN identity.instruments i ON i.instrument_id=d.instrument_id;

-- An absent manifest is NOT evidence of absent obligation. Until the exact
-- active/OPEN demand inventory is complete, collection cannot be reduced.
CREATE OR REPLACE VIEW market_source.demand_inventory_blockers AS
SELECT 'STRATEGY'::text AS owner_kind,a.activation_id AS owner_id
FROM strategy_entry.strategy_activations a
WHERE a.enabled AND NOT EXISTS (
    SELECT 1 FROM strategy_monitor.current_data_demands d WHERE d.activation_id=a.activation_id
)
UNION ALL
SELECT 'POSITION'::text,p.position_id
FROM runtime.position_ownership p
WHERE p.state IN ('OPEN','RECONCILIATION_REQUIRED') AND NOT EXISTS (
    SELECT 1 FROM market_source.current_position_demands d WHERE d.position_id=p.position_id
);

DO $immutable$
DECLARE target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['position_demand_manifests','position_demands']
    LOOP
        EXECUTE format(
            'DROP TRIGGER IF EXISTS %I ON market_source.%I', target || '_immutable', target
        );
        EXECUTE format(
            'CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON market_source.%I '
            'FOR EACH ROW EXECUTE FUNCTION strategy_entry.reject_immutable_change()',
            target || '_immutable', target
        );
    END LOOP;
END
$immutable$;

REVOKE ALL ON market_source.position_demand_manifests,market_source.position_demands,
    market_source.current_position_demands,market_source.current_demands,
    market_source.demand_inventory_blockers FROM PUBLIC,cripta;
GRANT SELECT,INSERT ON market_source.position_demand_manifests,
    market_source.position_demands TO cripta;
GRANT SELECT ON market_source.current_position_demands,market_source.current_demands,
    market_source.demand_inventory_blockers TO cripta;
COMMIT;

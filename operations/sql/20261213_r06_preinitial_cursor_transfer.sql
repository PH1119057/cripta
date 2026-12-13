-- CORE #865: artifact-only bootstrap audit; no registry generation.
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='20s';
DO $actor$
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres' THEN
        RAISE EXCEPTION 'R06_PREINITIAL_TRANSFER_MIGRATION_ACTOR';
    END IF;
END $actor$;
CREATE TABLE strategy_entry.p90_r06_preinitial_cursor_transfers (
    request_sha256 text NOT NULL CHECK(request_sha256 ~ '^[0-9a-f]{64}$'),
    direction text NOT NULL CHECK(direction IN ('FORWARD','ROLLBACK')),
    previous_manifest_sha256 text NOT NULL CHECK(previous_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    target_manifest_sha256 text NOT NULL CHECK(target_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    observation_sha256 text NOT NULL CHECK(observation_sha256 ~ '^[0-9a-f]{64}$'),
    prepare_receipt_sha256 text NOT NULL CHECK(prepare_receipt_sha256 ~ '^[0-9a-f]{64}$'),
    previous_release text NOT NULL CHECK(previous_release ~ '^[0-9a-f]{40}$'),
    target_release text NOT NULL CHECK(target_release ~ '^[0-9a-f]{40}$'),
    source_session_id text NOT NULL REFERENCES
        analytics.native_public_trade_source_sessions(source_session_id),
    producer_release_commit text NOT NULL CHECK(producer_release_commit ~ '^[0-9a-f]{40}$'),
    before_cursors jsonb NOT NULL CHECK(
        jsonb_typeof(before_cursors) = 'array' AND jsonb_array_length(before_cursors) = 2),
    transferred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(request_sha256,direction),
    CHECK(previous_release <> target_release AND previous_manifest_sha256 <> target_manifest_sha256)
);
REVOKE ALL ON strategy_entry.p90_r06_preinitial_cursor_transfers FROM PUBLIC, cripta;
GRANT SELECT,INSERT ON strategy_entry.p90_r06_preinitial_cursor_transfers TO cripta;
COMMIT;

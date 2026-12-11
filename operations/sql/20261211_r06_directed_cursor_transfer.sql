-- CORE #865: append-only data-plane cursor handoff receipts.
-- The Release Controller is still the sole compatibility registry writer.
-- Existing R06 actor cripta may update its two existing checkpoints and append
-- this audit only; no registry ACL, financial grant, historical bridge rewrite.
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='20s';

DO $actor$
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres' THEN
        RAISE EXCEPTION 'R06_DIRECTED_TRANSFER_MIGRATION_ACTOR';
    END IF;
END $actor$;

CREATE TABLE strategy_entry.p90_r06_directed_cursor_transfers (
    request_sha256 text NOT NULL CHECK(request_sha256 ~ '^[0-9a-f]{64}$'),
    direction text NOT NULL CHECK(direction IN ('FORWARD','ROLLBACK')),
    previous_generation text NOT NULL CHECK(length(previous_generation) BETWEEN 1 AND 128),
    target_generation text NOT NULL CHECK(length(target_generation) BETWEEN 1 AND 128),
    previous_receipt_sha256 text NOT NULL CHECK(previous_receipt_sha256 ~ '^[0-9a-f]{64}$'),
    target_receipt_sha256 text NOT NULL CHECK(target_receipt_sha256 ~ '^[0-9a-f]{64}$'),
    previous_release text NOT NULL CHECK(previous_release ~ '^[0-9a-f]{40}$'),
    target_release text NOT NULL CHECK(target_release ~ '^[0-9a-f]{40}$'),
    source_session_id text NOT NULL REFERENCES
        analytics.native_public_trade_source_sessions(source_session_id),
    producer_release_commit text NOT NULL CHECK(producer_release_commit ~ '^[0-9a-f]{40}$'),
    before_cursors jsonb NOT NULL CHECK(
        jsonb_typeof(before_cursors) = 'array' AND jsonb_array_length(before_cursors) = 2),
    transferred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(request_sha256,direction),
    CHECK(previous_release <> target_release AND previous_generation <> target_generation)
);
REVOKE ALL ON strategy_entry.p90_r06_directed_cursor_transfers FROM PUBLIC, cripta;
GRANT SELECT,INSERT ON strategy_entry.p90_r06_directed_cursor_transfers TO cripta;
COMMIT;

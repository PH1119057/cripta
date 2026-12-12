-- CORE #865: reverse only the fresh, empty directed cursor audit expansion.
-- The fixed Release Controller must additionally prove the reviewed catalog,
-- exact backup and operation journal. Never discard committed transfer receipts.
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='20s';
SET LOCAL search_path=pg_catalog;
DO $actor$
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres' THEN
        RAISE EXCEPTION 'R06_DIRECTED_TRANSFER_REVERSE_ACTOR';
    END IF;
END $actor$;
LOCK TABLE strategy_entry.p90_r06_directed_cursor_transfers IN ACCESS EXCLUSIVE MODE;
DO $guard$
DECLARE
    target oid := 'strategy_entry.p90_r06_directed_cursor_transfers'::regclass;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_class WHERE oid=target AND relowner='postgres'::regrole
          AND relkind='r' AND relpersistence='p' AND NOT relispartition
          AND NOT relrowsecurity AND NOT relforcerowsecurity
    ) OR EXISTS (SELECT 1 FROM pg_inherits WHERE inhrelid=target OR inhparent=target)
      OR EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid=target AND NOT tgisinternal)
      OR EXISTS (SELECT 1 FROM pg_policy WHERE polrelid=target)
      OR EXISTS (SELECT 1 FROM pg_rewrite WHERE ev_class=target)
      OR (SELECT array_agg(attname::text ORDER BY attnum) FROM pg_attribute
          WHERE attrelid=target AND attnum>0 AND NOT attisdropped)
         IS DISTINCT FROM ARRAY['request_sha256','direction','previous_generation',
             'target_generation','previous_receipt_sha256','target_receipt_sha256',
             'previous_release','target_release','source_session_id',
             'producer_release_commit','before_cursors','transferred_at']
      OR (SELECT count(*) FROM pg_attribute WHERE attrelid=target AND attnum>0
          AND NOT attisdropped AND attnotnull AND attidentity='' AND attgenerated='') <> 12
      OR (SELECT count(*) FROM pg_constraint WHERE conrelid=target AND contype='c') <> 11
      OR (SELECT count(*) FROM pg_constraint WHERE conrelid=target) <> 13
      OR NOT EXISTS (
          SELECT 1 FROM pg_constraint WHERE conrelid=target AND contype='p'
            AND conkey=ARRAY[1,2]::smallint[] AND convalidated
      ) OR NOT EXISTS (
          SELECT 1 FROM pg_constraint WHERE conrelid=target AND contype='f'
            AND confrelid='analytics.native_public_trade_source_sessions'::regclass
            AND conkey=ARRAY[9]::smallint[] AND convalidated
            AND confkey=ARRAY[(SELECT attnum FROM pg_attribute
                WHERE attrelid=confrelid AND attname='source_session_id'
                  AND NOT attisdropped)]::smallint[]
      ) THEN
        RAISE EXCEPTION 'R06_DIRECTED_TRANSFER_REVERSE_OBJECT_DRIFT';
    END IF;
    IF EXISTS (SELECT 1 FROM strategy_entry.p90_r06_directed_cursor_transfers) THEN
        RAISE EXCEPTION 'R06_DIRECTED_TRANSFER_REVERSE_NOT_EMPTY';
    END IF;
END $guard$;
DROP TABLE strategy_entry.p90_r06_directed_cursor_transfers RESTRICT;
COMMIT;

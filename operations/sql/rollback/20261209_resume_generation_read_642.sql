-- #642 owner-approved exact column read; no row or trading mutation.
-- Run as the approved PostgreSQL migration actor in one transaction.
SET LOCAL search_path = pg_catalog;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';
DO $acl$
BEGIN
  IF current_user <> 'postgres' OR session_user <> 'postgres'
     OR current_database() <> 'cripta' OR pg_is_in_recovery()
     OR current_setting('server_version_num')::integer NOT BETWEEN 160000 AND 169999
     OR (SELECT pg_get_userbyid(relowner) FROM pg_class
         WHERE oid = 'runtime.account_ws_technical_resume_events'::regclass) <> 'postgres'
     OR has_table_privilege('cripta', 'runtime.account_ws_technical_resume_events',
                            'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
     OR has_column_privilege('cripta', 'runtime.account_ws_technical_resume_events',
                             'generation_id', 'SELECT') IS DISTINCT FROM true
     OR EXISTS (
       SELECT 1 FROM pg_attribute
       WHERE attrelid = 'runtime.account_ws_technical_resume_events'::regclass
         AND attnum > 0 AND NOT attisdropped
         AND (has_column_privilege('cripta', attrelid, attnum, 'INSERT,UPDATE,REFERENCES')
              OR (attname <> 'generation_id'
                  AND has_column_privilege('cripta', attrelid, attnum, 'SELECT'))
              OR has_column_privilege('cripta', attrelid, attnum,
                                      'SELECT WITH GRANT OPTION'))
     )
  THEN
    RAISE EXCEPTION 'RESUME_GENERATION_READ_ACL_DRIFT';
  END IF;
  REVOKE SELECT (generation_id) ON runtime.account_ws_technical_resume_events FROM cripta RESTRICT;
  IF current_user <> 'postgres' OR session_user <> 'postgres'
     OR current_database() <> 'cripta' OR pg_is_in_recovery()
     OR current_setting('server_version_num')::integer NOT BETWEEN 160000 AND 169999
     OR (SELECT pg_get_userbyid(relowner) FROM pg_class
         WHERE oid = 'runtime.account_ws_technical_resume_events'::regclass) <> 'postgres'
     OR has_table_privilege('cripta', 'runtime.account_ws_technical_resume_events',
                            'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
     OR has_column_privilege('cripta', 'runtime.account_ws_technical_resume_events',
                             'generation_id', 'SELECT') IS DISTINCT FROM false
     OR EXISTS (
       SELECT 1 FROM pg_attribute
       WHERE attrelid = 'runtime.account_ws_technical_resume_events'::regclass
         AND attnum > 0 AND NOT attisdropped
         AND (has_column_privilege('cripta', attrelid, attnum, 'INSERT,UPDATE,REFERENCES')
              OR (attname <> 'generation_id'
                  AND has_column_privilege('cripta', attrelid, attnum, 'SELECT'))
              OR has_column_privilege('cripta', attrelid, attnum,
                                      'SELECT WITH GRANT OPTION'))
     )
  THEN
    RAISE EXCEPTION 'RESUME_GENERATION_READ_ACL_DRIFT';
  END IF;
END;
$acl$;

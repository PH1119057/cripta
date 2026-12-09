"""Shared state retention: fixed SQL and actual disposable PG16 tests."""
from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest

from operations.maintenance.storage_retention import state_retention as M


def test_fixed_families_and_bounds():
    t = datetime.now(UTC)
    for family in M.SPECS:
        params = M.parameters(family, t, t, 100, "LTCUSDT" if family == "mode" else None)
        assert params["limit"] == 100
        sql = M.page_sql(family)
        assert "WITH page AS MATERIALIZED" in sql
        assert "DELETE" not in sql
        assert "identity_status='PROVEN'" in sql
    with pytest.raises(RuntimeError, match="BOUNDS"):
        M.parameters("not_a_table", t, t, 100, None)


class FixtureGate:
    def __init__(self, fail_after=False):
        self.fail_after = fail_after
        self.attempts = []
        self.phases = []

    def acquire_pin_locks(self, connection, batch):
        assert connection.info.transaction_status == 2
        if batch.family == "generation":
            assert connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() "
                "AND relation='runtime.account_ws_technical_resume_events'::regclass "
                "AND mode='ShareLock' AND granted)"
            ).fetchone() == (True,)

    def lock_retry_deadline(self, batch):
        return None

    def verify(self, batch, *, phase):
        self.phases.append(phase)
        if self.fail_after and phase == "after":
            raise RuntimeError("FIXTURE_DENIED_AFTER")

    def record_attempt(self, batch):
        self.attempts.append(batch)


def test_postgres_parent_and_direct_pin_selection():
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    import psycopg

    with (
        psycopg.connect(dsn, autocommit=True) as conn,
        pytest.raises(RuntimeError, match="ROLLBACK_FIXTURE"),
        conn.transaction(),
    ):
        assert conn.execute("SELECT current_database()").fetchone() == ("cripta",)
        scopes = {
            "runtime", "strategy_entry", "strategy_exit", "research_context",
            "dispatcher_v2", "analytics", "control",
        }
        for schema in scopes:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        # Existing CI fixture tables are restored by rollback.
        refs: dict[str, dict[str, str]] = {}
        for name, column in M.GENERATION_REFERENCES + M.MODE_REFERENCES:
            refs.setdefault(name, {})[column] = "text"
        for name, column in M.GENERATION_JSON_REFERENCES:
            refs.setdefault(name, {})[column] = "jsonb"
        for name, columns in refs.items():
            conn.execute(f"DROP TABLE IF EXISTS {name} CASCADE")
            fields = ",".join(f"{column} {kind}" for column, kind in sorted(columns.items()))
            conn.execute(f"CREATE TABLE {name} ({fields})")
        for spec in M.SPECS.values():
            conn.execute(f"DROP TABLE IF EXISTS {spec.table} CASCADE")
        common = ("trading_account_id text,account_connector_id text,identity_status text")
        conn.execute("CREATE TABLE runtime.account_state_generations("
                     "generation_id text PRIMARY KEY,started_at timestamptz,"
                     "completed_at timestamptz,account_ref text,state text,reason text,"
                     "error text,positions_count int,active_orders_count int,"
                     "position_mode_refs jsonb NOT NULL "
                     "CHECK(jsonb_typeof(position_mode_refs)='object')," + common + ")")
        conn.execute("CREATE TABLE dispatcher_v2.trading_capacity_snapshots("
                     "capacity_snapshot_id text PRIMARY KEY,observed_at timestamptz,"
                     "created_at timestamptz,source_account_ref text,data_quality text,"
                     "freshness_status text,trading_effect text,open_positions_count int,"
                     "active_orders_count int," + common + ")")
        conn.execute("CREATE TABLE runtime.position_mode_states("
                     "position_mode_state_ref text PRIMARY KEY,observed_at timestamptz,"
                     "fresh_until timestamptz,account_ref text,product_category text,"
                     "instrument text,instrument_id text,position_mode text,position_idx int,"
                     + common + ")")
        generations = {i: f"acctgen-{i:032x}" for i in range(1, 7)}
        for i in range(1, 7):
            t = datetime.fromtimestamp(i * 100, UTC)
            conn.execute(
                "INSERT INTO runtime.account_state_generations VALUES("
                "%s,%s,%s,'BYBIT:UNIFIED','COMPLETE','periodic','',0,0,%s::jsonb,"
                "'a','c','PROVEN')", (generations[i], t, t, '{"LTCUSDT":"m3"}'))
            conn.execute(
                "INSERT INTO dispatcher_v2.trading_capacity_snapshots VALUES("
                "%s,%s,%s,'BYBIT:UNIFIED','HIGH','FRESH','NONE',0,0,'a','c','PROVEN')",
                (f"c{i}", t, t))
            conn.execute(
                "INSERT INTO runtime.position_mode_states VALUES("
                "%s,%s,%s,'BYBIT:UNIFIED','LINEAR','LTCUSDT','i','ONE_WAY',0,"
                "'a','c','PROVEN')", (f"m{i}", t, t))
        conn.execute("INSERT INTO runtime.capital_reservations VALUES(%s),('c3')",
                     (generations[3],))
        # Two different non-FK owners pin generation IDs, even without identity fields.
        conn.execute("INSERT INTO runtime.position_lifecycle_events(exact_ids) "
                     "VALUES(jsonb_build_object('account_generation_id',%s::text))",
                     (generations[4],))
        conn.execute("INSERT INTO runtime.lifecycle_faults(payload) "
                     "VALUES(jsonb_build_object('recovery_generation_id',%s::text))",
                     (generations[5],))
        # The prefilter is only a necessary literal prefix, never a replacement
        # for regex extraction of exact tokens in any of the known JSON sources.
        conn.execute("INSERT INTO strategy_exit.exit_observations(attributes,source_refs) "
                     "VALUES (jsonb_build_object('nested',%s::text),NULL),"
                     "(NULL,jsonb_build_array(%s::text)),('{}','[]')",
                     ('prefix ' + generations[3] + ' / ' + generations[4], 'bad acctgen-xyz'))
        params = M.parameters("generation", datetime.fromtimestamp(700, UTC),
                              datetime.fromtimestamp(700, UTC), 100, None)
        optimized = M.page_sql("generation")
        start = optimized.index(" UNION SELECT match[1] FROM")
        end = optimized.index("),\n      scopes AS MATERIALIZED", start)
        original_pins = "".join(
            f" UNION SELECT match[1] FROM {table} b "
            f"CROSS JOIN LATERAL regexp_matches(b.{column}::text,"
            f"'({M.GENERATION_ID_PATTERN})','g') AS match"
            for table, column in M.GENERATION_JSON_REFERENCES
        )
        original = optimized[:start] + original_pins + optimized[end:]
        assert original != optimized
        assert conn.execute(optimized, params).fetchall() == conn.execute(
            original, params).fetchall()
        conn.execute("INSERT INTO strategy_entry.entry_decisions(position_mode_state_ref) "
                     "VALUES('m4')")
        conn.execute(M.CAPACITY_TRIGGER_FUNCTION)
        conn.execute(M.CAPACITY_TRIGGER_DEF)
        conn.execute(
            "ALTER TABLE research_context.dispatcher_v2_event_links "
            "ADD FOREIGN KEY(capacity_snapshot_id) "
            "REFERENCES dispatcher_v2.trading_capacity_snapshots(capacity_snapshot_id)")
        for name, column in (M.MODE_REFERENCES[i] for i in (0, 1, 3, 5)):
            conn.execute(f"ALTER TABLE {name} ADD FOREIGN KEY({column}) "
                         "REFERENCES runtime.position_mode_states(position_mode_state_ref)")
        for family in M.SPECS:
            M.schema_guard(conn, family)
        # A changed trigger is not a candidate for blanket suppression.
        with pytest.raises(RuntimeError, match="TRIGGER_CONTRACT"), conn.transaction():
            conn.execute("ALTER TABLE dispatcher_v2.trading_capacity_snapshots "
                         "DISABLE TRIGGER trading_capacity_snapshots_immutable")
            M.schema_guard(conn, "capacity")
        M.schema_guard(conn, "capacity")
        cutoff = datetime.fromtimestamp(700, UTC)
        # Keyset must traverse all equal-time rows; legacy first page unchanged.
        with pytest.raises(RuntimeError, match="ROLLBACK_TIE_FIXTURE"), conn.transaction():
            for key in ("c7", "c8"):
                at = datetime.fromtimestamp(400, UTC)
                conn.execute(
                    "INSERT INTO dispatcher_v2.trading_capacity_snapshots VALUES("
                    "%s,%s,%s,'BYBIT:UNIFIED','HIGH','FRESH','NONE',0,0,'a','c','PROVEN')",
                    (key, at, at))
            before, before_id = cutoff, None
            found = []
            for _ in range(3):
                batch, rows = M.make_batch(conn, "capacity", cutoff=cutoff, before=before,
                                           limit=3, before_id=before_id)
                assert batch.before_id == before_id
                found.extend(row[0] for row in rows)
                before, before_id = rows[-1][1], rows[-1][0]
            assert found == ["c6", "c5", "c8", "c7", "c4", "c3", "c2", "c1"]
            raise RuntimeError("ROLLBACK_TIE_FIXTURE")
        # Generation keyset uses the same exact predicate with an additional
        # necessary time bound for the existing account/started index.
        # Compare complete rows (including candidate flags) to the original
        # query at every page, and cross a timestamp tie on a page boundary.
        with pytest.raises(RuntimeError, match="ROLLBACK_GENERATION_TIE"), conn.transaction():
            extra = {i: f"acctgen-{i:032x}" for i in (7, 8)}
            at = datetime.fromtimestamp(400, UTC)
            for key in extra.values():
                conn.execute(
                    "INSERT INTO runtime.account_state_generations VALUES("
                    "%s,%s,%s,'BYBIT:UNIFIED','COMPLETE','periodic','',0,0,%s::jsonb,"
                    "'a','c','PROVEN')", (key, at, at, '{"LTCUSDT":"m3"}'))
            before, before_id = cutoff, None
            found = []
            for _ in range(3):
                query = M.page_sql("generation", keyset=before_id is not None)
                baseline = query.replace("x.started_at<=%(before)s AND ", "", 1)
                if before_id is not None:
                    assert baseline != query
                args = M.parameters("generation", cutoff, before, 3, None, before_id)
                assert conn.execute(query, args).fetchall() == conn.execute(
                    baseline, args).fetchall()
                batch, rows = M.make_batch(
                    conn, "generation", cutoff=cutoff, before=before,
                    limit=3, before_id=before_id)
                assert batch.before_id == before_id
                found.extend(row[0] for row in rows)
                before, before_id = rows[-1][1], rows[-1][0]
            assert found == [
                generations[6], generations[5], extra[8], extra[7],
                generations[4], generations[3], generations[2], generations[1],
            ]
            raise RuntimeError("ROLLBACK_GENERATION_TIE")
        # Test the complete Mode query and existing locked-delete path,
        # not just the isolated array lookup. Neither missing nor malformed
        # index dependencies may silently omit a protected reference.
        mode_params = M.parameters("mode", cutoff, cutoff, 100, "LTCUSDT")
        assert not M.mode_reference_index(conn)
        old_mode = conn.execute(M.page_sql("mode"), mode_params).fetchall()
        conn.execute(M.MODE_REF_FUNCTION_DDL)
        with pytest.raises(RuntimeError, match="STATE_RETENTION_MODE_INDEX_DRIFT"):
            M.mode_reference_index(conn)
        conn.execute(M.MODE_REF_INDEX_DEF)
        assert M.mode_reference_index(conn)
        assert conn.execute(M.page_sql("mode", indexed_mode=True),
                            mode_params).fetchall() == old_mode
        with pytest.raises(RuntimeError, match="ROLLBACK_LEGACY_PARENT"), conn.transaction():
            at = datetime.fromtimestamp(300, UTC)
            conn.execute(
                "INSERT INTO runtime.account_state_generations VALUES("
                "%s,%s,%s,'OTHER','FAILED','legacy','',0,0,%s::jsonb,"
                "NULL,NULL,'LEGACY_UNKNOWN')",
                ('legacy-parent', at, at, '{"UNRELATED_KEY":"m2"}'))
            legacy = conn.execute(M.page_sql("mode"), mode_params).fetchall()
            assert conn.execute(M.page_sql("mode", indexed_mode=True),
                                mode_params).fetchall() == legacy
            assert next(r[3] for r in legacy if r[0] == "m2") is False
            batch, _ = M.make_batch(conn, "mode", cutoff=cutoff, before=cutoff,
                                    limit=100, instrument="LTCUSDT")
            assert "m2" not in batch.candidate_ids
            raise RuntimeError("ROLLBACK_LEGACY_PARENT")
        # A durable SUB technical resume receipt is an exact generation pin,
        # even without a foreign key or a current account position.
        with pytest.raises(RuntimeError, match="ROLLBACK_RESUME_PIN"), conn.transaction():
            conn.execute("INSERT INTO runtime.account_ws_technical_resume_events(generation_id) "
                         "VALUES(%s)", (generations[2],))
            batch, rows = M.make_batch(conn, "generation", cutoff=cutoff,
                                       before=cutoff, limit=100, instrument=None)
            assert len(rows) == 6 and not batch.candidate_ids
            raise RuntimeError("ROLLBACK_RESUME_PIN")
        for family, expected in (("generation", (generations[2],)),
                                 ("capacity", ("c2", "c4", "c5")),
                                 ("mode", ("m2", "m5"))):
            batch, rows = M.make_batch(
                conn, family, cutoff=cutoff, before=cutoff, limit=100,
                instrument="LTCUSDT" if family == "mode" else None)
            assert len(rows) == 6
            assert batch.candidate_ids == expected
            spec = M.SPECS[family]
            get_ids = f"SELECT {spec.key} FROM {spec.table} ORDER BY {spec.key}"
            original = conn.execute(get_ids).fetchall()
            # A post-write denial rolls back the exact DELETE and trigger change.
            gate = FixtureGate(fail_after=True)
            with pytest.raises(RuntimeError, match="FIXTURE_DENIED_AFTER"), conn.transaction():
                M._apply_locked(conn, batch, gate)
            assert conn.execute(get_ids).fetchall() == original
            M.schema_guard(conn, family)
            assert gate.attempts == [batch]
            gate = FixtureGate()
            with conn.transaction():
                assert M._apply_locked(conn, batch, gate) == len(expected)
            assert conn.execute(get_ids).fetchall() == [
                r for r in original if r[0] not in expected
            ]
            assert gate.phases == ["locked", "after"] and gate.attempts == [batch]
            M.schema_guard(conn, family)
        raise RuntimeError("ROLLBACK_FIXTURE")


def test_postgres_nowait_retry_releases_partial_locks(monkeypatch):
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    from uuid import uuid4

    import psycopg
    from psycopg import sql
    from psycopg.errors import LockNotAvailable

    suffix = uuid4().hex
    a = sql.Identifier("public", "retention_lock_a_" + suffix)
    b = sql.Identifier("public", "retention_lock_b_" + suffix)
    with (
        psycopg.connect(dsn, autocommit=True) as conn,
        psycopg.connect(dsn, autocommit=True) as observer,
        psycopg.connect(dsn, autocommit=True) as blocker,
    ):
        for name in (a, b):
            conn.execute(sql.SQL("CREATE TABLE {} (id int)").format(name))
        try:
            blocker.execute("BEGIN")
            blocker.execute(sql.SQL("LOCK TABLE {} IN ROW EXCLUSIVE MODE").format(b))
            attempts = []
            waits = []

            def acquire():
                attempts.append(1)
                for name in (a, b):
                    conn.execute(sql.SQL("LOCK TABLE {} IN SHARE MODE NOWAIT").format(name))

            def release_and_check(seconds):
                waits.append(seconds)
                with observer.transaction():
                    observer.execute(sql.SQL(
                        "LOCK TABLE {} IN ROW EXCLUSIVE MODE NOWAIT").format(a))
                blocker.execute("ROLLBACK")

            monkeypatch.setattr(M.time, "sleep", release_and_check)
            with conn.transaction():
                M._acquire_lock_set(conn, acquire)
                assert len(attempts) == 2 and len(waits) == 1
                for name in (a, b):
                    with pytest.raises(LockNotAvailable), observer.transaction():
                        observer.execute(sql.SQL(
                            "LOCK TABLE {} IN ROW EXCLUSIVE MODE NOWAIT").format(name))

            # A receipt-bounded longer window can survive more than the old
            # eight attempts without keeping partially acquired table locks.
            blocker.execute("BEGIN")
            blocker.execute(sql.SQL("LOCK TABLE {} IN ROW EXCLUSIVE MODE").format(b))
            attempts.clear()
            waits.clear()

            def release_later(seconds):
                waits.append(seconds)
                with observer.transaction():
                    observer.execute(sql.SQL(
                        "LOCK TABLE {} IN ROW EXCLUSIVE MODE NOWAIT").format(a))
                if len(waits) == 10:
                    blocker.execute("ROLLBACK")

            monkeypatch.setattr(M.time, "sleep", release_later)
            with conn.transaction():
                M._acquire_lock_set(conn, acquire,
                                    signed_deadline=M.time.monotonic()+4.0)
                assert len(attempts) == 11 and len(waits) == 10

            attempts.clear()
            with (
                pytest.raises(RuntimeError, match="STATE_RETENTION_LOCK_WINDOW_EXHAUSTED"),
                conn.transaction(),
            ):
                M._acquire_lock_set(conn, acquire,
                                    signed_deadline=M.time.monotonic()-1)
            assert not attempts

            blocker.execute("BEGIN")
            blocker.execute(sql.SQL("LOCK TABLE {} IN ROW EXCLUSIVE MODE").format(b))
            monkeypatch.setattr(M, "LOCK_ATTEMPTS", 2)
            monkeypatch.setattr(M.time, "sleep", lambda _: None)
            attempts.clear()
            with pytest.raises(LockNotAvailable), conn.transaction():
                M._acquire_lock_set(conn, acquire)
            assert len(attempts) == 2
            with observer.transaction():
                observer.execute(sql.SQL(
                    "LOCK TABLE {} IN ROW EXCLUSIVE MODE NOWAIT").format(a))
        finally:
            if blocker.info.transaction_status != 0:
                blocker.execute("ROLLBACK")
            for name in (a, b):
                conn.execute(sql.SQL("DROP TABLE {}").format(name))


def test_postgres_mode_reference_gin_proof(capsys):
    """Test-only proposal: no production DDL, no changed retention classification."""
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    import json
    from time import monotonic

    import psycopg

    with (
        psycopg.connect(dsn, autocommit=True) as conn,
        pytest.raises(RuntimeError, match="ROLLBACK_MODE_INDEX_PROOF"),
        conn.transaction(),
    ):
        assert conn.execute("SELECT current_database(), current_user, "
                            "current_setting('server_version_num')::int").fetchone()[:2] == (
            "cripta", "postgres")
        version = conn.execute("SHOW server_version_num").fetchone()[0]
        assert 160000 <= int(version) < 170000
        # Private test objects exist only in this disposable CI transaction.
        conn.execute("SET LOCAL statement_timeout='90s'")
        conn.execute("SET LOCAL lock_timeout='3s'")
        conn.execute("SET LOCAL jit=off")
        conn.execute("CREATE SCHEMA retention_mode_index_fixture")
        conn.execute("""
            CREATE FUNCTION retention_mode_index_fixture.exact_ref_values(refs jsonb)
            RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
            SET search_path=pg_catalog AS $func$
              SELECT ARRAY(SELECT v.value
                           FROM pg_catalog.jsonb_each_text(refs) v
                           WHERE v.value IS NOT NULL
                           ORDER BY v.key COLLATE "C")
            $func$
        """)
        fn = "retention_mode_index_fixture.exact_ref_values"
        table = "retention_mode_index_fixture.parents"
        conn.execute(f"""CREATE TABLE {table} (
            id bigint PRIMARY KEY, refs jsonb NOT NULL
            CHECK (jsonb_typeof(refs)='object'), padding text NOT NULL)""")
        # Approximate reference cardinality, not a copy of production rows.
        def insert_batch(start, end):
            conn.execute(f"""
                INSERT INTO {table}
                SELECT n, jsonb_build_object('LTC', 'mode-'||md5(n::text),
                    'wrong_key', 'mode-'||md5((n+1000000)::text),
                    'third', 'mode-'||md5((n+2000000)::text)),
                    repeat('x',512)
                FROM generate_series(%s,%s) n
            """, (start, end))

        def generation_batch(start, end):
            # Production's COLLECTING -> COMPLETE shape: insert an empty object,
            # then publish the exact refs by UPDATE in a separate statement.
            conn.execute(f"""
                INSERT INTO {table}
                SELECT n, '{{}}'::jsonb, repeat('x',512)
                FROM generate_series(%s,%s) n
            """, (start, end))
            conn.execute(f"""
                UPDATE {table}
                   SET refs=jsonb_build_object('LTC', 'mode-'||md5(id::text),
                       'wrong_key', 'mode-'||md5((id+1000000)::text),
                       'third', 'mode-'||md5((id+2000000)::text))
                 WHERE id BETWEEN %s AND %s
            """, (start, end))

        insert_batch(1, 300000)
        fixture = [
            {"arbitrary": "keep", "duplicate": "keep", "null": None},
            {"number": 42, "bool": True, "array": [1, 2], "object": {"x": 3}},
            {"escaped": 'a"b', "empty": "", "literal_null": "null"},
            {},
        ]
        for i, obj in enumerate(fixture):
            conn.execute(f"INSERT INTO {table} VALUES (%s,%s::jsonb,'')",
                         (-i-1, json.dumps(obj)))
        conn.execute(f"ANALYZE {table}")
        wanted = ["keep", "42", "true", "[1, 2]", '{"x": 3}', 'a"b',
                  "", "null", "absent", None]
        wanted.extend(row[0] for row in conn.execute(
            "SELECT 'mode-'||md5(n::text) FROM generate_series(100,123) n"
        ).fetchall())
        old = f"""SELECT DISTINCT v.value FROM {table} g
            CROSS JOIN LATERAL jsonb_each_text(g.refs) v
            WHERE v.value=ANY(%s::text[]) ORDER BY 1"""
        new = f"""SELECT DISTINCT v.value FROM {table} g
            CROSS JOIN LATERAL jsonb_each_text(g.refs) v
            WHERE {fn}(g.refs) && %s::text[]
            AND v.value=ANY(%s::text[]) ORDER BY 1"""

        def measured(sql, args):
            start = monotonic()
            result = conn.execute(sql, args).fetchall()
            return result, monotonic()-start

        original, old_s = measured(old, (wanted,))
        assert len(original) == 32
        assert ("absent",) not in original and (None,) not in original

        start = monotonic()
        generation_batch(300001, 310000)
        plain_insert = monotonic()-start
        start = monotonic()
        conn.execute(f"CREATE INDEX mode_refs_gin ON {table} USING gin ({fn}(refs))")
        build_s = monotonic()-start
        conn.execute(f"ANALYZE {table}")
        indexed, new_s = measured(new, (wanted, wanted))
        assert indexed == original
        explain = conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "+new,
                               (wanted, wanted)).fetchone()[0][0]

        def uses_index(node):
            return (node.get("Index Name") == "mode_refs_gin"
                    or any(uses_index(p) for p in node.get("Plans", [])))

        assert uses_index(explain["Plan"])
        start = monotonic()
        generation_batch(310001, 320000)
        indexed_insert = monotonic()-start
        post_write_rows, post_write_s = measured(new, (wanted, wanted))
        assert post_write_rows == original
        # Real indexed writes and rollbacks must not create false negatives.
        conn.execute(f"INSERT INTO {table} VALUES (-10,'{{\"x\":\"new_ref\"}}','')")
        extra = wanted+["new_ref"]
        assert conn.execute(new, (extra, extra)).fetchall() == conn.execute(
            old, (extra,)).fetchall()
        assert ("new_ref",) in conn.execute(new, (extra, extra)).fetchall()
        conn.execute(f"UPDATE {table} SET refs='{{\"x\":\"replacement\"}}' WHERE id=-10")
        extra.append("replacement")
        assert conn.execute(new, (extra, extra)).fetchall() == conn.execute(
            old, (extra,)).fetchall()
        assert ("new_ref",) not in conn.execute(new, (extra, extra)).fetchall()
        assert ("replacement",) in conn.execute(new, (extra, extra)).fetchall()
        with pytest.raises(RuntimeError, match="ROLLBACK_PARENT"), conn.transaction():
            conn.execute(f"DELETE FROM {table} WHERE id=-10")
            assert ("replacement",) not in conn.execute(new, (extra, extra)).fetchall()
            raise RuntimeError("ROLLBACK_PARENT")
        assert ("replacement",) in conn.execute(new, (extra, extra)).fetchall()
        conn.execute(f"DELETE FROM {table} WHERE id=-10")
        assert conn.execute(new, (extra, extra)).fetchall() == conn.execute(
            old, (extra,)).fetchall()
        index_bytes, heap_bytes = conn.execute(
            "SELECT pg_relation_size('retention_mode_index_fixture.mode_refs_gin'),"
            "pg_relation_size('retention_mode_index_fixture.parents')"
        ).fetchone()
        with capsys.disabled():
            print("MODE_GIN_PROOF", json.dumps({
                "server_version": version, "synthetic_parents": 320004,
                "matches": len(original), "full_scan_seconds": round(old_s, 6),
                "indexed_seconds": round(new_s, 6), "index_build_seconds": round(build_s, 6),
                "plain_begin_complete_10000_seconds": round(plain_insert, 6),
                "indexed_begin_complete_10000_seconds": round(indexed_insert, 6),
                "indexed_after_write_seconds": round(post_write_s, 6),
                "heap_bytes": heap_bytes, "index_bytes": index_bytes,
                "index_used": True, "exact_equal": True,
            }), flush=True)
        raise RuntimeError("ROLLBACK_MODE_INDEX_PROOF")


def test_postgres_mode_index_concurrent_build_and_rollback(capsys):
    """Actual online index lifecycle with a non-owner fixture writer."""
    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    import json
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    import psycopg

    schema = "retention_mode_online_fixture"
    table = schema+".parents"
    fn = schema+".exact_ref_values"
    index = schema+".mode_refs_gin"
    role = "retention_mode_ci_writer"
    with (
        psycopg.connect(dsn, autocommit=True) as admin,
        psycopg.connect(dsn, autocommit=True) as writer,
        psycopg.connect(dsn, autocommit=True) as observer,
    ):
        assert admin.execute("SELECT current_database(),current_user").fetchone() == (
            "cripta", "postgres")
        assert 160000 <= int(admin.execute("SHOW server_version_num").fetchone()[0]) < 170000
        admin.execute("CREATE SCHEMA "+schema)
        admin.execute("CREATE ROLE "+role+" NOLOGIN NOSUPERUSER")
        try:
            admin.execute(f"""
                CREATE TABLE {table}(id bigint PRIMARY KEY, refs jsonb NOT NULL
                    CHECK(jsonb_typeof(refs)='object'))
            """)
            admin.execute(f"""
                CREATE FUNCTION {fn}(refs jsonb)
                RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
                SET search_path=pg_catalog AS $func$
                    SELECT ARRAY(SELECT v.value FROM pg_catalog.jsonb_each_text(refs) v
                                 WHERE v.value IS NOT NULL ORDER BY v.key COLLATE "C")
                $func$
            """)
            admin.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
            admin.execute(f"GRANT SELECT,INSERT,UPDATE ON {table} TO {role}")
            admin.execute(f"INSERT INTO {table} SELECT n,jsonb_build_object('x',md5(n::text)) "
                          "FROM generate_series(1,10000) n")
            writer.execute("SET ROLE "+role)
            assert writer.execute("SELECT current_user").fetchone() == (role,)
            assert writer.execute(f"SELECT has_table_privilege(current_user,'{table}',"
                                  "'DELETE')").fetchone() == (False,)
            writer.execute("SET statement_timeout='10s'")
            writer.execute("BEGIN")
            writer.execute(f"INSERT INTO {table} VALUES(10001,'{{}}')")
            # Index builds must not require a stop of ordinary writers.
            def build():
                with psycopg.connect(dsn, autocommit=True) as builder:
                    builder.execute("SET application_name='retention_mode_ci_builder'")
                    builder.execute("SET statement_timeout='25s'")
                    builder.execute("SET lock_timeout='15s'")
                    builder.execute(
                        f"CREATE INDEX CONCURRENTLY mode_refs_gin ON {table} "
                        f"USING gin ({fn}(refs))")
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(build)
                try:
                    deadline = monotonic()+8
                    while monotonic()<deadline:
                        progress = observer.execute(
                            "SELECT EXISTS(SELECT 1 FROM pg_stat_progress_create_index "
                            "WHERE relid=%s::regclass)", (table,)).fetchone()[0]
                        if progress:
                            break
                        if future.done():
                            future.result()
                            raise AssertionError("build did not overlap writer")
                        sleep(.05)
                    else:
                        raise AssertionError("concurrent build not observed")
                    # Writer is still in its original transaction. A completing
                    # UPDATE must work while the concurrent index build waits.
                    start = monotonic()
                    writer.execute(f"UPDATE {table} SET refs=jsonb_build_object("
                                   "'arbitrary_key','during_build') WHERE id=10001")
                    writer.execute("COMMIT")
                    writer_s = monotonic()-start
                finally:
                    if writer.info.transaction_status != 0:
                        writer.execute("ROLLBACK")
                future.result(timeout=30)
            assert admin.execute(
                "SELECT indisvalid,indisready,indislive FROM pg_index "
                "WHERE indexrelid=%s::regclass", (index,)).fetchone() == (True,True,True)
            writer.execute(f"INSERT INTO {table} VALUES(10002,'{{}}')")
            writer.execute(f"UPDATE {table} SET refs=jsonb_build_object('x','after_build') "
                           "WHERE id=10002")
            # Execute exactly as non-owner after migration.
            rows = writer.execute(f"SELECT id FROM {table} WHERE {fn}(refs) "
                                  "&& ARRAY['during_build','after_build'] ORDER BY id").fetchall()
            assert rows == [(10001,), (10002,)]
            before = admin.execute(f"SELECT count(*) FROM {table}").fetchone()
            admin.execute("SET lock_timeout='3s'")
            admin.execute("SET statement_timeout='25s'")
            admin.execute("DROP INDEX CONCURRENTLY "+index)
            assert admin.execute("SELECT to_regclass(%s)", (index,)).fetchone() == (None,)
            admin.execute("DROP FUNCTION "+fn+"(jsonb)")
            assert admin.execute(f"SELECT count(*) FROM {table}").fetchone() == before
            writer.execute(f"INSERT INTO {table} VALUES(10003,'{{}}')")
            writer.execute(f"UPDATE {table} SET refs=jsonb_build_object('x','after_rollback') "
                           "WHERE id=10003")
            assert admin.execute(f"SELECT refs FROM {table} WHERE id=10003").fetchone() == (
                {"x":"after_rollback"},)
            with capsys.disabled():
                print("MODE_GIN_ONLINE_PROOF", json.dumps({
                    "concurrent_create": True, "writer_during_build": True,
                    "writer_complete_commit_seconds": round(writer_s,6),
                    "index_valid_ready_live": True, "restricted_writer": True,
                    "concurrent_drop": True, "rows_preserved": before[0],
                    "writer_after_rollback": True,
                }), flush=True)
        finally:
            if writer.info.transaction_status != 0:
                writer.execute("ROLLBACK")
            writer.execute("RESET ROLE")
            admin.execute(f"DROP TABLE IF EXISTS {table}")
            admin.execute(f"DROP FUNCTION IF EXISTS {fn}(jsonb)")
            admin.execute("DROP SCHEMA "+schema)
            admin.execute("DROP ROLE "+role)


def test_resume_generation_column_grant_and_rollback():
    from pathlib import Path

    dsn = os.environ.get("CRIPTA_RETENTION_INTEGRATION_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL CI required")
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    import psycopg

    root = Path(__file__).resolve().parents[3] / "operations/sql"
    name = "20261209_resume_generation_read_642.sql"
    apply = (root / name).read_text(encoding="utf-8")
    rollback = (root / "rollback" / name).read_text(encoding="utf-8")
    table = "runtime.account_ws_technical_resume_events"
    with (
        psycopg.connect(dsn, autocommit=True) as conn,
        pytest.raises(RuntimeError, match="ROLLBACK_ACL_FIXTURE"),
        conn.transaction(),
    ):
        assert conn.execute("SELECT current_user,current_database()").fetchone() == (
            "postgres", "cripta")
        conn.execute("CREATE SCHEMA IF NOT EXISTS runtime")
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='cripta'").fetchone():
            conn.execute("CREATE ROLE cripta NOLOGIN")
        conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
        conn.execute(f"CREATE TABLE {table}(generation_id text NOT NULL, private_proof text)")
        conn.execute(f"REVOKE ALL ON {table} FROM PUBLIC, cripta")
        conn.execute(f"INSERT INTO {table} VALUES('pinned','protected')")
        conn.execute("GRANT USAGE ON SCHEMA runtime TO cripta")
        conn.execute(apply)
        conn.execute("SET LOCAL ROLE cripta")
        assert conn.execute(f"SELECT generation_id FROM {table}").fetchall() == [("pinned",)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(f"SELECT private_proof FROM {table}")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(f"DELETE FROM {table}")
        conn.execute("RESET ROLE")
        with pytest.raises(psycopg.errors.RaiseException, match="ACL_DRIFT"), conn.transaction():
            conn.execute(apply)
        conn.execute(rollback)
        assert not conn.execute(
            "SELECT has_column_privilege('cripta',%s,'generation_id','SELECT')", (table,)
        ).fetchone()[0]
        assert conn.execute(f"SELECT * FROM {table}").fetchall() == [("pinned", "protected")]
        raise RuntimeError("ROLLBACK_ACL_FIXTURE")

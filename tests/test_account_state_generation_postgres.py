from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from bybit_workbench.account_state_generation import (
    AccountStateGenerationUnavailable,
    current_complete_account_state_generation,
)

DSN = os.environ.get("CRIPTA_TRADE_LIFECYCLE_TEST_DSN")
pytestmark = pytest.mark.skipif(
    not DSN,
    reason="set CRIPTA_TRADE_LIFECYCLE_TEST_DSN to an explicitly disposable PostgreSQL DB",
)


def _insert_generation(
    connection: psycopg.Connection,
    *,
    generation_id: str,
    account_ref: str,
    state: str,
    started_at: datetime,
    completed_at: datetime | None,
) -> None:
    if state == "COMPLETE":
        connection.execute(
            """INSERT INTO runtime.account_state_generations(
                   generation_id,account_ref,reason,state,started_at,completed_at,
                   account_type,total_equity,wallet_balance,available_balance,
                   positions_count,active_orders_count,position_mode_refs,wallet_payload,error)
               VALUES(%s,%s,'test','COMPLETE',%s,%s,'UNIFIED',100,100,80,0,0,
                      '{}'::jsonb,'{}'::jsonb,'')""",
            (generation_id, account_ref, started_at, completed_at),
        )
    elif state == "COLLECTING":
        connection.execute(
            """INSERT INTO runtime.account_state_generations(
                   generation_id,account_ref,reason,state,started_at,position_mode_refs,error)
               VALUES(%s,%s,'test','COLLECTING',%s,'{}'::jsonb,'')""",
            (generation_id, account_ref, started_at),
        )
    elif state == "FAILED":
        connection.execute(
            """INSERT INTO runtime.account_state_generations(
                   generation_id,account_ref,reason,state,started_at,completed_at,
                   position_mode_refs,error)
               VALUES(%s,%s,'test','FAILED',%s,%s,'{}'::jsonb,'test failure')""",
            (generation_id, account_ref, started_at, completed_at),
        )
    else:
        raise AssertionError(state)


def test_collecting_generation_does_not_invalidate_previous_complete() -> None:
    assert DSN is not None
    token = uuid4().hex
    account_ref = f"test-account-{token}"
    now = datetime(2026, 10, 6, 8, 0, tzinfo=UTC)
    with psycopg.connect(DSN) as connection:
        _insert_generation(
            connection,
            generation_id=f"complete-{token}",
            account_ref=account_ref,
            state="COMPLETE",
            started_at=now,
            completed_at=now + timedelta(seconds=1),
        )
        _insert_generation(
            connection,
            generation_id=f"collecting-{token}",
            account_ref=account_ref,
            state="COLLECTING",
            started_at=now + timedelta(seconds=2),
            completed_at=None,
        )
        generation = current_complete_account_state_generation(
            connection,
            account_ref=account_ref,
        )
    assert generation.generation_id == f"complete-{token}"
    assert generation.available_balance == 80


def test_latest_failed_generation_blocks_until_next_complete() -> None:
    assert DSN is not None
    token = uuid4().hex
    account_ref = f"test-account-{token}"
    now = datetime(2026, 10, 6, 8, 0, tzinfo=UTC)
    with psycopg.connect(DSN) as connection:
        _insert_generation(
            connection,
            generation_id=f"complete-{token}",
            account_ref=account_ref,
            state="COMPLETE",
            started_at=now,
            completed_at=now + timedelta(seconds=1),
        )
        _insert_generation(
            connection,
            generation_id=f"failed-{token}",
            account_ref=account_ref,
            state="FAILED",
            started_at=now + timedelta(seconds=2),
            completed_at=now + timedelta(seconds=3),
        )
        with pytest.raises(AccountStateGenerationUnavailable, match="FAILED"):
            current_complete_account_state_generation(
                connection,
                account_ref=account_ref,
            )


def test_dict_row_runtime_consumer_loads_complete_and_rejects_failed() -> None:
    assert DSN is not None
    token = uuid4().hex
    account_ref = f"dict-account-{token}"
    now = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)
    with psycopg.connect(DSN, row_factory=dict_row) as connection:
        _insert_generation(
            connection,
            generation_id=f"dict-complete-{token}",
            account_ref=account_ref,
            state="COMPLETE",
            started_at=now,
            completed_at=now + timedelta(seconds=1),
        )
        generation = current_complete_account_state_generation(
            connection, account_ref=account_ref,
        )
        assert generation.generation_id == f"dict-complete-{token}"
        _insert_generation(
            connection,
            generation_id=f"dict-failed-{token}",
            account_ref=account_ref,
            state="FAILED",
            started_at=now + timedelta(seconds=2),
            completed_at=now + timedelta(seconds=3),
        )
        with pytest.raises(AccountStateGenerationUnavailable, match="FAILED"):
            current_complete_account_state_generation(
                connection, account_ref=account_ref,
            )


def test_mode_reference_index_exact_migration_and_rollback() -> None:
    """Only on the existing disposable lifecycle CI; use actual psql artifacts."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("exact production-name DB fixture requires disposable GitHub CI")
    import json
    import subprocess
    from pathlib import Path

    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    assert DSN is not None
    assert conninfo_to_dict(DSN)["dbname"] == "cripta_integration"
    root = Path(__file__).resolve().parents[1]
    migration = root / "operations/sql/20261209_mode_reference_lookup_index.sql"
    rollback = root / "operations/sql/rollback/20261209_mode_reference_lookup_index.sql"
    # Keep the extended budget strictly scoped to the online index build.
    forward_sql = migration.read_text(encoding="utf-8")
    assert "SET lock_timeout = '3s';" in forward_sql
    assert forward_sql.count("SET statement_timeout = '120s';") == 2
    assert forward_sql.count("SET statement_timeout = '900s';") == 1
    assert (
        "SET statement_timeout = '900s';\n"
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_account_state_generations_mode_ref_values_v1\n"
        "    ON runtime.account_state_generations\n"
        "    USING gin (runtime.position_mode_ref_values_v1(position_mode_refs));\n"
        "SET statement_timeout = '120s';"
    ) in forward_sql
    dsn = make_conninfo(DSN, dbname="cripta")
    table = "runtime.account_state_generations"
    idx = "runtime.ix_account_state_generations_mode_ref_values_v1"
    fn = "runtime.position_mode_ref_values_v1"
    with psycopg.connect(DSN, autocommit=True) as admin:
        assert admin.execute("SELECT current_user").fetchone() == ("postgres",)
        assert admin.execute(
            "SELECT count(*) FROM pg_database WHERE datname='cripta'"
        ).fetchone() == (0,)
        admin.execute("CREATE DATABASE cripta")
        try:
            def apply(path, error=None):
                result = subprocess.run(
                    ["psql", "-X", "-v", "ON_ERROR_STOP=1", "--dbname", dsn,
                     "-f", str(path)],
                    capture_output=True, text=True, timeout=150, check=False,
                )
                if error:
                    assert result.returncode != 0 and error in result.stderr, result.stderr
                else:
                    assert result.returncode == 0, result.stderr

            with psycopg.connect(dsn, autocommit=True) as conn:
                conn.execute("CREATE SCHEMA runtime")
                conn.execute(f"""
                    CREATE TABLE {table}(id bigint PRIMARY KEY,
                    position_mode_refs jsonb NOT NULL DEFAULT '{{}}'
                    CHECK(jsonb_typeof(position_mode_refs)='object'))
                """)
                conn.execute("GRANT USAGE ON SCHEMA runtime TO cripta")
                conn.execute(f"GRANT SELECT,INSERT,UPDATE ON {table} TO cripta")
                fixture = [
                    {"arbitrary": "keep", "duplicate": "keep", "null": None},
                    {"number": 42, "bool": True, "array": [1, 2], "object": {"x": 3}},
                    {"empty": "", "literal_null": "null", "escaped": 'a"b'},
                    {},
                ]
                for i, obj in enumerate(fixture, start=1):
                    conn.execute(f"INSERT INTO {table} VALUES (%s,%s::jsonb)",
                                 (i, json.dumps(obj)))

                # Neither the forward nor rollback script may touch a foreign
                # same-name index or function. No helper is created on index conflict.
                conn.execute(f"CREATE INDEX {idx.split('.')[-1]} ON {table}(id)")
                for script in (migration, rollback):
                    apply(script, "MODE_REF_INDEX_DEFINITION_OR_STATE_UNVERIFIED")
                assert conn.execute("SELECT to_regprocedure(%s)", (fn+"(jsonb)",)
                                    ).fetchone() == (None,)
                conn.execute(f"DROP INDEX {idx}")
                conn.execute(f"CREATE FUNCTION {fn}(refs jsonb) RETURNS text[] "
                             "LANGUAGE sql AS $$SELECT ARRAY[]::text[]$$")
                for script in (migration, rollback):
                    apply(script, "MODE_REF_INDEX_FUNCTION_DEFINITION_UNVERIFIED")
                conn.execute(f"DROP FUNCTION {fn}(jsonb)")

                # Force an actual interrupted concurrent build on this
                # disposable table. Reapply must fail closed until rollback.
                with psycopg.connect(dsn, autocommit=True) as blocker:
                    blocker.execute("BEGIN")
                    blocker.execute(f"INSERT INTO {table} VALUES(99,'{{}}')")
                    try:
                        apply(migration, "lock timeout")
                    finally:
                        blocker.execute("ROLLBACK")
                invalid = conn.execute(
                    "SELECT indisvalid FROM pg_index WHERE indexrelid=to_regclass(%s)",
                    (idx,),
                ).fetchone()
                assert invalid == (False,)
                apply(migration, "MODE_REF_INDEX_DEFINITION_OR_STATE_UNVERIFIED")
                apply(rollback)
                assert conn.execute("SELECT to_regclass(%s),to_regprocedure(%s)",
                                    (idx, fn+"(jsonb)")).fetchone() == (None, None)

                apply(migration)
                apply(migration)
                assert conn.execute(
                    "SELECT indisvalid,indisready,indislive FROM pg_index "
                    "WHERE indexrelid=%s::regclass", (idx,)
                ).fetchone() == (True, True, True)
                before_acl = conn.execute("SELECT relacl::text FROM pg_class "
                                          "WHERE oid=%s::regclass", (table,)).fetchone()
                conn.execute("SET ROLE cripta")
                try:
                    assert conn.execute("SELECT current_user").fetchone() == ("cripta",)
                    conn.execute(f"INSERT INTO {table}(id) VALUES(5)")
                    conn.execute(f"UPDATE {table} SET position_mode_refs="
                                 "jsonb_build_object('arbitrary_key','new') WHERE id=5")
                    ids = ["keep", "42", "true", "[1, 2]", '{"x": 3}', "", "null",
                           'a"b', "new", None, "absent"]
                    old = f"""SELECT DISTINCT v.value FROM {table} g
                        CROSS JOIN LATERAL jsonb_each_text(g.position_mode_refs) v
                        WHERE v.value=ANY(%s::text[]) ORDER BY 1"""
                    new = f"""SELECT DISTINCT v.value FROM {table} g
                        CROSS JOIN LATERAL jsonb_each_text(g.position_mode_refs) v
                        WHERE {fn}(g.position_mode_refs) && %s::text[]
                        AND v.value=ANY(%s::text[]) ORDER BY 1"""
                    expected = conn.execute(old, (ids,)).fetchall()
                    assert len(expected) == 9
                    assert conn.execute(new, (ids, ids)).fetchall() == expected
                finally:
                    conn.execute("RESET ROLE")
                before = conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                apply(rollback)
                apply(rollback)
                assert conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall() == before
                assert conn.execute("SELECT relacl::text FROM pg_class "
                                    "WHERE oid=%s::regclass", (table,)).fetchone() == before_acl
                assert conn.execute("SELECT to_regclass(%s),to_regprocedure(%s)",
                                    (idx, fn+"(jsonb)")).fetchone() == (None, None)
                print("MODE_REFERENCE_MIGRATION_ROLLBACK=PASS")
        finally:
            admin.execute("DROP DATABASE cripta")

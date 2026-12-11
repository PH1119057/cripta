"""Disposable PostgreSQL contract for an atomic SUB WS technical clear.

Requires CRIPTA_TRADE_LIFECYCLE_TEST_DSN and exactly cripta_integration.
Never touches production, live Exchange, gate authorization or owner arms.
"""
from __future__ import annotations

import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

DSN = os.environ.get("CRIPTA_TRADE_LIFECYCLE_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="disposable PostgreSQL only")
SUB = "ta-853ac5fcd58185697396d33cd57459fa"
SUB_CONNECTOR = "ac-ec57819f875f1bfd929a382d6dc8a125"
MAIN = "ta-2122c81ecff14f3b85b102db605212f7"
MAIN_CONNECTOR = "ac-ed73de20410548d6841aeafa5f196f70"
RELEASE = "a" * 40


def _db() -> psycopg.Connection:
    if not DSN:
        pytest.skip("disposable PostgreSQL required")
    conn = psycopg.connect(DSN, autocommit=True)
    dbname = conn.execute("SELECT current_database()").fetchone()[0]
    if dbname != "cripta_integration":
        conn.close()
        pytest.skip("never use a non-disposable database")
    return conn


def _seed(conn: psycopg.Connection, *, flat: bool = True) -> tuple[datetime, int, str]:
    uid = "123456789"
    for account, kind, parent in ((MAIN, "MAIN", None), (SUB, "SUB", MAIN)):
        conn.execute(
            """INSERT INTO identity.trading_accounts(
                 trading_account_id,venue_id,account_kind,account_type,
                 environment,status,external_account_ref,parent_trading_account_id)
               VALUES(%s,'venue-bybit',%s,'UNIFIED','MAINNET','ACTIVE',%s,%s)
               ON CONFLICT(trading_account_id) DO NOTHING""",
            (account, kind, "123456788" if kind == "MAIN" else uid, parent),
        )
    conn.execute(
        """INSERT INTO identity.account_connectors(
             account_connector_id,trading_account_id,connector_kind,
             adapter_id,credential_ref,status)
           VALUES(%s,%s,'CEX_PRIVATE_RUNTIME','BYBIT_V5_PRIVATE',
                  'DISPOSABLE_CI_ONLY','ACTIVE')
           ON CONFLICT(account_connector_id) DO NOTHING""",
        (SUB_CONNECTOR, SUB),
    )
    conn.execute(
        """INSERT INTO runtime.account_entry_safety_blocks(
             trading_account_id,account_connector_id,reason)
           VALUES(%s,%s,'PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN')
           ON CONFLICT DO NOTHING""",
        (SUB, SUB_CONNECTOR),
    )
    blocked_at = conn.execute(
        """SELECT blocked_at FROM runtime.account_entry_safety_blocks
           WHERE trading_account_id=%s AND account_connector_id=%s""",
        (SUB, SUB_CONNECTOR),
    ).fetchone()[0]
    now = datetime.now(UTC)
    conn.execute(
        """INSERT INTO runtime.entry_consumer_health(
             trading_account_id,account_connector_id,release_commit,
             state,detail,observed_at)
           VALUES(%s,%s,%s,'BLOCKED','ACCOUNT_ENTRY_SAFETY_BLOCKED',%s)
           ON CONFLICT(trading_account_id) DO UPDATE
           SET account_connector_id=excluded.account_connector_id,
               release_commit=excluded.release_commit,
               state=excluded.state,
               detail=excluded.detail,
               observed_at=excluded.observed_at""",
        (SUB, SUB_CONNECTOR, RELEASE, now),
    )
    generation = "generation-" + uuid4().hex[:15]
    conn.execute(
        """INSERT INTO runtime.account_state_generations(
             generation_id,account_ref,reason,state,started_at,completed_at,
             position_mode_refs,error,trading_account_id,
             account_connector_id,identity_status,positions_count,
             active_orders_count,account_type,total_equity,
             wallet_balance,available_balance)
           VALUES(%s,'BYBIT:UNIFIED','reconnect','COMPLETE',%s,%s,
                  '{}'::jsonb,'',%s,%s,'PROVEN',%s,0,
                  'UNIFIED',100,100,100)""",
        (
            generation, now - timedelta(milliseconds=50), now,
            SUB, SUB_CONNECTOR, 0 if flat else 1,
        ),
    )
    conn.execute(
        """INSERT INTO runtime.connection_events(
             at_epoch_ms,channel,event,details_json,trading_account_id,
             account_connector_id,identity_status)
           VALUES(%s,'private','subscriptions_confirmed','{}',%s,%s,'PROVEN')""",
        (int(now.timestamp() * 1000), SUB, SUB_CONNECTOR),
    )
    event = conn.execute(
        """INSERT INTO runtime.connection_events(
             at_epoch_ms,channel,event,details_json,trading_account_id,
             account_connector_id,identity_status)
           VALUES(%s,'private','reconnect_verified','{}',%s,%s,'PROVEN')
           RETURNING id""",
        (int(now.timestamp() * 1000) + 1, SUB, SUB_CONNECTOR),
    ).fetchone()[0]
    return blocked_at, event, generation


@pytest.fixture
def disposable():
    conn = _db()
    conn.execute("BEGIN ISOLATION LEVEL SERIALIZABLE")
    try:
        yield conn
    finally:
        conn.execute("ROLLBACK")
        conn.close()


def test_repeat_transient_latch_refreshes_epoch_and_hard_fault_cannot_downgrade(
    disposable: psycopg.Connection,
) -> None:
    blocked, _, _ = _seed(disposable)
    time.sleep(0.02)
    insert = """INSERT INTO runtime.account_entry_safety_blocks(
                trading_account_id,account_connector_id,reason)
              VALUES(%s,%s,%s) ON CONFLICT DO NOTHING"""
    disposable.execute(
        insert, (SUB, SUB_CONNECTOR, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"),
    )
    newer, reason = disposable.execute(
        """SELECT blocked_at,reason FROM runtime.account_entry_safety_blocks
           WHERE trading_account_id=%s""", (SUB,),
    ).fetchone()
    assert newer > blocked and reason == "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"
    disposable.execute(
        insert, (SUB, SUB_CONNECTOR, "PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED"),
    )
    disposable.execute(
        insert, (SUB, SUB_CONNECTOR, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"),
    )
    assert disposable.execute(
        "SELECT reason FROM runtime.account_entry_safety_blocks WHERE trading_account_id=%s",
        (SUB,),
    ).fetchone()[0] == "PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED"


def test_runtime_role_does_not_gain_update_delete_or_owner_arm_permissions(
    disposable: psycopg.Connection,
) -> None:
    assert disposable.execute(
        """SELECT has_column_privilege('cripta',
                       'runtime.account_entry_safety_blocks','reason','INSERT'),
                  has_table_privilege('cripta',
                       'runtime.account_entry_safety_blocks','UPDATE'),
                  has_table_privilege('cripta',
                       'runtime.account_entry_safety_blocks','DELETE')"""
    ).fetchone() == (True, False, False)
    migration = Path(
        "operations/sql/20261104_sub_ws_technical_resume.sql"
    ).read_text(encoding="utf-8")
    assert "SECURITY DEFINER" in migration
    assert "FOR UPDATE" in migration
    assert "PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED" not in (
        migration.split("CREATE OR REPLACE FUNCTION control.clear_sub_ws_transient_latch", 1)[1]
    )
    assert "UPDATE control.execution_gates" not in migration
    assert "UPDATE control.live_arm_sessions" not in migration
    assert "UPDATE control.account_live_arm_sessions" not in migration
    assert "GRANT UPDATE ON runtime.account_entry_safety_blocks TO cripta" not in migration


def test_stale_epoch_rejected_before_delete_with_serializable_cripta_actor(
    disposable: psycopg.Connection,
) -> None:
    blocked, event_id, generation = _seed(disposable)
    disposable.execute(
        """INSERT INTO runtime.account_entry_safety_blocks(
             trading_account_id,account_connector_id,reason)
           VALUES(%s,%s,'PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN')
           ON CONFLICT DO NOTHING""",
        (SUB, SUB_CONNECTOR),
    )
    proof_time = datetime.now(UTC)
    disposable.execute("SET SESSION AUTHORIZATION cripta")
    with pytest.raises(psycopg.Error):
        disposable.execute(
            """SELECT control.clear_sub_ws_transient_latch(
                 %s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                SUB, SUB_CONNECTOR, RELEASE, generation, "123456789",
                event_id, blocked, proof_time,
            ),
        )


def test_complete_flat_reconnect_can_clear_only_technical_block(
    disposable: psycopg.Connection,
) -> None:
    blocked, event_id, generation = _seed(disposable)
    proof_time = datetime.now(UTC)
    before = disposable.execute(
        "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
    ).fetchone()[0]
    if before != 0:
        pytest.skip("CI gate is not in safely disarmed fixture state")
    disposable.execute("SET SESSION AUTHORIZATION cripta")
    result = disposable.execute(
        "SELECT control.clear_sub_ws_transient_latch(%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            SUB, SUB_CONNECTOR, RELEASE, generation, "123456789",
            event_id, blocked, proof_time,
        ),
    ).fetchone()
    assert result == (SUB,)
    disposable.execute("RESET SESSION AUTHORIZATION")
    assert disposable.execute(
        "SELECT count(*) FROM runtime.account_entry_safety_blocks WHERE trading_account_id=%s",
        (SUB,),
    ).fetchone()[0] == 0
    assert disposable.execute(
        "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
    ).fetchone()[0] == before
    assert disposable.execute(
        """SELECT count(*) FROM runtime.account_ws_technical_resume_events
           WHERE trading_account_id=%s""",
        (SUB,),
    ).fetchone()[0] == 1


def test_exact_definer_can_read_only_referenced_slot_columns(
    disposable: psycopg.Connection,
) -> None:
    # Real role ACL, not a postgres/superuser query or mock of the definer.
    columns = (
        "exchange_position_slot_claim_id", "trading_account_id", "identity_status",
        "strategy_position_id", "claim_state", "exchange_position_key",
    )
    for column in columns:
        assert disposable.execute(
            "SELECT has_column_privilege(%s,%s,%s,'SELECT')",
            ("cripta_account_entry_safety_recovery",
             "runtime.exchange_position_slot_claims", column),
        ).fetchone() == (True,)
    assert disposable.execute(
        """SELECT rolcanlogin FROM pg_roles
            WHERE rolname='cripta_account_entry_safety_recovery'"""
    ).fetchone() == (False,)
    disposable.execute("SET LOCAL ROLE cripta_account_entry_safety_recovery")
    disposable.execute(
        """SELECT exchange_position_slot_claim_id,trading_account_id,identity_status,
                  strategy_position_id,claim_state,exchange_position_key
             FROM runtime.exchange_position_slot_claims LIMIT 0"""
    )
    disposable.execute("RESET ROLE")
    assert disposable.execute(
        "SELECT has_table_privilege('cripta','runtime.account_entry_safety_blocks','DELETE')"
    ).fetchone() == (False,)


def test_scoped_schema_successor_roundtrip_preserves_control_and_history(
    disposable: psycopg.Connection,
) -> None:
    """Apply/reverse on real PG16, never replay the old migration batch."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
    try:
        from component_dependency_prepare import (  # noqa: PLC0415
            _WS_SQL_GRANT,
            _WS_SQL_NEW_TTL,
            _WS_SQL_OLD_TTL,
            _WS_SQL_PATH,
            _ws_schema_programs,
            ws_recovery_schema_successor,
        )
    finally:
        sys.path.pop(0)
    target = Path(_WS_SQL_PATH).read_text(encoding="utf-8")
    predecessor = target.replace(_WS_SQL_GRANT, "", 1).replace(
        _WS_SQL_NEW_TTL, _WS_SQL_OLD_TTL, 1,
    )
    up, down = ws_recovery_schema_successor(predecessor.encode(), target.encode())
    programs = _ws_schema_programs(predecessor.encode(), target.encode())
    assert (programs["apply"], programs["reverse"]) == (up, down)
    signature = (
        "control.clear_sub_ws_transient_latch(text,text,text,text,text,"
        "bigint,timestamptz,timestamptz)"
    )

    def snapshot():
        return disposable.execute(
            """SELECT p.oid,p.proowner,p.proacl::text,p.proconfig,p.prosrc,
                      (SELECT count(*) FROM runtime.account_entry_safety_blocks),
                      (SELECT count(*) FROM runtime.account_ws_technical_resume_events),
                      (SELECT enabled FROM control.execution_gates WHERE mode='mainnet')
                 FROM pg_proc p WHERE oid=to_regprocedure(%s)""",
            (signature,),
        ).fetchone()

    # Test-only fixture: _db() admits exactly cripta_integration, and the
    # enclosing SERIALIZABLE transaction is always rolled back. First prove
    # the enabled-gate rejection, then establish the disarmed test case.
    assert disposable.execute("SELECT current_database()").fetchone() == (
        "cripta_integration",
    )
    disposable.execute("UPDATE control.execution_gates SET enabled=1 WHERE mode='mainnet'")
    with (
        pytest.raises(psycopg.Error, match="WS_SCHEMA_MIGRATION_FINANCIAL_STATE"),
        disposable.transaction(),
    ):
        disposable.execute(down)
    disposable.execute("UPDATE control.execution_gates SET enabled=0 WHERE mode='mainnet'")
    # Other lifecycle tests deliberately leave enabled permissions and ACTIVE
    # arms in the shared disposable database. Normalize all fixture controls
    # inside this rollback-only test transaction, preserving their history.
    disposable.execute(
        """UPDATE strategy_entry.execution_permissions
              SET enabled=false, disabled_at=clock_timestamp(),
                  change_reason='DISPOSABLE_SCHEMA_SUCCESSOR_TEST'
            WHERE enabled=true"""
    )
    disposable.execute(
        """UPDATE control.live_arm_sessions
              SET state='CLOSED', deactivated_at=clock_timestamp(),
                  updated_at=clock_timestamp()
            WHERE state='ACTIVE'"""
    )
    disposable.execute(
        """UPDATE control.account_live_arm_sessions
              SET state='DISARMED', deactivated_at=clock_timestamp()
            WHERE state='ACTIVE'"""
    )
    assert disposable.execute(
        """SELECT (SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled),
                  (SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'),
                  (SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE')"""
    ).fetchone() == (0, 0, 0)
    initial = snapshot()
    assert initial is not None and initial[-1] == 0
    disposable.execute(programs["check_target"])
    assert snapshot() == initial
    with (
        pytest.raises(psycopg.Error, match="WS_SCHEMA_MIGRATION_FUNCTION_DRIFT"),
        disposable.transaction(),
    ):
        disposable.execute(programs["check_prior"])
    assert snapshot() == initial
    # CI bootstrap has the current migration already installed. Prove a
    # complete down/up roundtrip and preservation of existing rows and OID.
    disposable.execute(down)
    old = snapshot()
    assert old is not None and old[:4] == initial[:4] and old[5:] == initial[5:]
    assert _WS_SQL_OLD_TTL in old[4]
    disposable.execute(programs["check_prior"])
    assert snapshot() == old
    with (
        pytest.raises(psycopg.Error, match="WS_SCHEMA_MIGRATION_FUNCTION_DRIFT"),
        disposable.transaction(),
    ):
        disposable.execute(programs["check_target"])
    assert snapshot() == old
    disposable.execute(up)
    disposable.execute(programs["check_target"])
    assert snapshot() == initial
    with (
        pytest.raises(psycopg.Error, match="WS_SCHEMA_MIGRATION_FUNCTION_DRIFT"),
        disposable.transaction(),
    ):
        disposable.execute(up)
    assert snapshot() == initial


def test_file_only_schema_guard_reads_real_pg16_without_mutation() -> None:
    """The unchanged-schema check has no DDL or financial activation authority."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
    try:
        from component_dependency_prepare import (  # noqa: PLC0415
            _WS_SQL_GRANT,
            _WS_SQL_NEW_TTL,
            _WS_SQL_OLD_TTL,
            _WS_SQL_PATH,
            _ws_unchanged_schema_program,
        )
    finally:
        sys.path.pop(0)
    target = Path(_WS_SQL_PATH).read_bytes()
    predecessor = target.replace(_WS_SQL_GRANT.encode(), b"", 1).replace(
        _WS_SQL_NEW_TTL.encode(), _WS_SQL_OLD_TTL.encode(), 1,
    )
    conn = _db()
    conn.execute("BEGIN ISOLATION LEVEL SERIALIZABLE READ ONLY")
    try:
        assert conn.execute(
            "SELECT current_user, current_setting('transaction_read_only'),"
            "current_setting('transaction_isolation'), current_database()",
        ).fetchone() == ("postgres", "on", "serializable", "cripta_integration")

        def snapshot():
            return conn.execute(
                """SELECT p.oid,p.prosrc,p.proacl::text,p.proowner,p.proconfig,
                          (SELECT count(*) FROM runtime.account_entry_safety_blocks),
                          (SELECT count(*) FROM runtime.account_ws_technical_resume_events),
                          (SELECT enabled FROM control.execution_gates WHERE mode='mainnet')
                     FROM pg_proc p WHERE oid=to_regprocedure(
                         'control.clear_sub_ws_transient_latch(text,text,text,text,text,'
                         'bigint,timestamptz,timestamptz)')""",
            ).fetchone()

        initial = snapshot()
        assert initial is not None
        conn.execute(_ws_unchanged_schema_program(target))
        assert snapshot() == initial
        with (
            pytest.raises(psycopg.Error, match="WS_SCHEMA_MIGRATION_FUNCTION_DRIFT"),
            conn.transaction(),
        ):
            conn.execute(_ws_unchanged_schema_program(predecessor))
        assert snapshot() == initial
    finally:
        conn.execute("ROLLBACK")
        conn.close()


def test_retention_resume_generation_column_grant_and_rollback(
    disposable: psycopg.Connection,
) -> None:
    """Exact production column ACL, on isolated CI PostgreSQL only."""
    assert disposable.execute("SELECT current_database()").fetchone() == (
        "cripta_integration",
    )
    table = "runtime.account_ws_technical_resume_events"
    root = Path(__file__).resolve().parents[1] / "operations/sql"
    name = "20261209_resume_generation_read_642.sql"

    def program(path: Path) -> str:
        source = path.read_text(encoding="utf-8")
        # The original bytes were also exercised in isolated cripta PG16.
        # This existing lifecycle fixture uses a different database name.
        guard = "current_database() <> 'cripta'"
        assert source.count(guard) == 2
        return source.replace(guard, "current_database() <> 'cripta_integration'")

    apply = program(root / name)
    rollback = program(root / "rollback" / name)
    # Production has no table-wide grants. Model that exact prior ACL in
    # the rollback-only transaction, without changing the shared fixture.
    disposable.execute(f"REVOKE ALL ON {table} FROM PUBLIC, cripta")
    disposable.execute(
        f"INSERT INTO {table}(trading_account_id,account_connector_id,release_commit,"
        "generation_id,reconnect_event_id,blocked_at,proof_observed_at) "
        "VALUES(%s,%s,%s,'retention-pinned',1,clock_timestamp(),clock_timestamp())",
        (SUB, SUB_CONNECTOR, RELEASE),
    )
    initial = disposable.execute(f"SELECT * FROM {table} ORDER BY event_id").fetchall()
    disposable.execute(apply)
    disposable.execute("SET LOCAL ROLE cripta")
    assert disposable.execute(
        f"SELECT generation_id FROM {table} WHERE generation_id='retention-pinned'"
    ).fetchall() == [("retention-pinned",)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege), disposable.transaction():
        disposable.execute(f"SELECT release_commit FROM {table}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), disposable.transaction():
        disposable.execute(f"DELETE FROM {table}")
    disposable.execute("RESET ROLE")
    with pytest.raises(psycopg.errors.RaiseException, match="ACL_DRIFT"), disposable.transaction():
        disposable.execute(apply)
    disposable.execute(rollback)
    assert not disposable.execute(
        "SELECT has_column_privilege('cripta',%s,'generation_id','SELECT')", (table,)
    ).fetchone()[0]
    assert disposable.execute(f"SELECT * FROM {table} ORDER BY event_id").fetchall() == initial

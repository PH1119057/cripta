"""Actual PG16 ACL and all-or-nothing R06 release adoption."""
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from operations.monitoring import p90l90_real_source_bootstrap as private
from operations.monitoring import r06_entry_resume as mod

DSN = os.environ.get("CRIPTA_R06_RECOVERY_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN or "r06_recovery_ci" not in DSN, reason="explicit disposable R06 PG16 only",
)
TARGET, PRODUCER, SESSION = "b"*40, "c"*40, "d"*32
IDS = (mod.MAIN_ID, mod.SUB_ID)
STATE = {"version": 1, "by_symbol": {"LTCUSDT": {"geometry_at": "2026-11-12T05:30:00+00:00"}}}


@pytest.fixture
def db(monkeypatch):
    admin = psycopg.connect(DSN, autocommit=True)
    assert admin.info.dbname == "r06_recovery_ci"
    for schema in ("strategy_entry", "analytics", "strategy_exit", "runtime", "control"):
        admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        admin.execute(f"CREATE SCHEMA {schema}")
    admin.execute("DO $$ BEGIN CREATE ROLE cripta; "
                  "EXCEPTION WHEN duplicate_object THEN NULL; END $$")
    admin.execute("GRANT USAGE ON SCHEMA analytics,strategy_entry TO cripta")
    admin.execute("CREATE TABLE analytics.native_public_trade_source_sessions "
                  "(source_session_id text PRIMARY KEY,state text,producer_release_commit text)")
    admin.execute("CREATE TABLE analytics.market_publications "
                  "(publication_id bigint PRIMARY KEY,source_session_id text,"
                  "producer_release_commit text)")
    admin.execute("CREATE TABLE strategy_entry.p90_scoped_native_consumer_checkpoints ("
                  "strategy_id text,strategy_version text,entry_plan_fingerprint text,"
                  "exit_plan_fingerprint text,source_session_id text,producer_release_commit text,"
                  "consumer_release_commit text,frame_number bigint,frame_index int,"
                  "last_exec_id text,"
                  "bootstrap_publication_id bigint,last_publication_id bigint,"
                  "bootstrap_source_at timestamptz,causal_state jsonb,"
                  "PRIMARY KEY(strategy_id,strategy_version,source_session_id))")
    admin.execute("GRANT SELECT,UPDATE ON analytics.native_public_trade_source_sessions TO cripta")
    admin.execute("GRANT SELECT ON analytics.market_publications TO cripta")
    admin.execute("GRANT SELECT,INSERT,UPDATE ON "
                  "strategy_entry.p90_scoped_native_consumer_checkpoints TO cripta")
    # Existing release adoption is NO-ORDER and may coexist with an ordinary
    # protected OPEN position. Uncertain ownership / new Entry rights are still
    # separate fail-closed barriers; this fixture uses real runtime SELECT ACL.
    admin.execute("CREATE TABLE control.execution_gates (mode text PRIMARY KEY,enabled boolean)")
    admin.execute("INSERT INTO control.execution_gates VALUES ('mainnet',false)")
    admin.execute("CREATE TABLE control.live_arm_sessions (state text)")
    admin.execute("CREATE TABLE control.account_live_arm_sessions (state text)")
    admin.execute("CREATE TABLE runtime.position_ownership (strategy_id text,state text)")
    admin.execute("CREATE TABLE strategy_entry.execution_permissions "
                  "(enabled boolean,enabled_at timestamptz)")
    for schema in ("strategy_entry", "strategy_exit"):
        admin.execute(f"CREATE TABLE {schema}.execution_requests "
                      "(execution_request_id text,strategy_id text)")
        admin.execute(f"CREATE TABLE {schema}.execution_dispatches "
                      "(execution_request_id text)")
    admin.execute("GRANT USAGE ON SCHEMA control,runtime,strategy_exit TO cripta")
    for schema in ("control", "runtime", "strategy_entry", "strategy_exit"):
        admin.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO cripta")
    migration = Path(__file__).resolve().parents[1] / (
        "operations/sql/20261112_r06_checkpoint_release_bridge.sql"
    )
    admin.execute(migration.read_text(encoding="utf-8"))
    admin.execute("INSERT INTO analytics.native_public_trade_source_sessions VALUES (%s,%s,%s)",
                  (SESSION, "ACTIVE", PRODUCER))
    admin.execute("INSERT INTO analytics.market_publications VALUES (10,%s,%s),(20,%s,%s)",
                  (SESSION, PRODUCER, SESSION, PRODUCER))
    for name in IDS:
        admin.execute("INSERT INTO strategy_entry.p90_scoped_native_consumer_checkpoints "
                      "VALUES (%s,%s,%s,%s,%s,%s,%s,100,2,%s,10,20,%s,%s::jsonb)",
                      (name, "v3", "e"*64, "f"*64, SESSION, PRODUCER, mod.APPROVED_BASELINE,
                       "exec-100-2", datetime(2026, 11, 12, tzinfo=UTC), json.dumps(STATE)))
    runtime = psycopg.connect(DSN, autocommit=True)
    runtime.execute("SET ROLE cripta")
    assert runtime.execute("SELECT current_user").fetchone() == ("cripta",)
    signed = []
    def flat_not_allowed(*_a, **_k):
        signed.append("FLAT_CALLED")
        raise AssertionError("EXISTING_R06_CHECKPOINT_MUST_NOT_REQUIRE_FLAT")
    monkeypatch.setattr(private, "preflight_p90_real_private_flat_source",
                        flat_not_allowed)
    monkeypatch.setattr(
        mod, "_approved_release_set",
        lambda *_a, **_k: frozenset({mod.APPROVED_BASELINE, TARGET}),
    )
    try:
        yield admin, runtime, signed
    finally:
        runtime.close()
        admin.close()


def adopt(connection):
    bundles = tuple(SimpleNamespace(
        card=SimpleNamespace(strategy_id=name, strategy_version="v3"),
        entry_plan=SimpleNamespace(entry_plan_fingerprint="e"*64),
        exit_plan=SimpleNamespace(exit_plan_fingerprint="f"*64),
    ) for name in IDS)
    mod.bridge_checkpoint_release(
        connection, bundles=bundles, session=SESSION, producer=PRODUCER,
        target=TARGET, source_checkout=Path("/unused"),
    )


def snapshot(connection):
    return connection.execute(
        "SELECT strategy_id,strategy_version,entry_plan_fingerprint,exit_plan_fingerprint,"
        "source_session_id,producer_release_commit,frame_number,frame_index,last_exec_id,"
        "bootstrap_publication_id,last_publication_id,bootstrap_source_at,causal_state "
        "FROM strategy_entry.p90_scoped_native_consumer_checkpoints ORDER BY strategy_id"
    ).fetchall()


def releases(connection):
    return connection.execute("SELECT DISTINCT consumer_release_commit FROM "
                              "strategy_entry.p90_scoped_native_consumer_checkpoints").fetchall()


def audit_count(connection):
    return connection.execute(
        "SELECT count(*) FROM strategy_entry.p90_r06_checkpoint_release_bridges"
    ).fetchone()


def test_runtime_role_preserves_every_causal_field_and_audits_both(db):
    _admin, runtime, signed = db
    before = snapshot(runtime)
    adopt(runtime)
    assert snapshot(runtime) == before
    assert signed == []
    assert releases(runtime) == [(TARGET,)]
    assert audit_count(runtime) == (2,)
    for table in ("analytics.market_publications",
                  "strategy_entry.p90_r06_checkpoint_release_bridges"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            runtime.execute(f"DELETE FROM {table}")


@pytest.mark.parametrize("state", ("OPEN", "CLOSED"))
def test_release_bridge_with_existing_open_position_is_not_flat_bootstrap(db, state):
    admin, runtime, signed = db
    admin.execute("INSERT INTO runtime.position_ownership VALUES (%s,%s)",
                  (mod.MAIN_ID, state))
    before = snapshot(runtime)
    adopt(runtime)
    assert snapshot(runtime) == before
    assert releases(runtime) == [(TARGET,)]
    assert audit_count(runtime) == (2,)
    assert signed == []
    assert admin.execute("SELECT state FROM runtime.position_ownership").fetchone() == (state,)


def test_release_bridge_preserves_enabled_permissions_and_old_account_arms(db):
    admin, runtime, signed = db
    admin.execute("INSERT INTO runtime.position_ownership VALUES (%s,'OPEN')",
                  (mod.MAIN_ID,))
    admin.execute("INSERT INTO strategy_entry.execution_permissions "
                  "VALUES (true,now()),(true,now())")
    for _ in range(5):
        admin.execute("INSERT INTO control.account_live_arm_sessions VALUES ('ACTIVE')")
    before = snapshot(runtime)
    adopt(runtime)
    assert snapshot(runtime) == before
    assert releases(runtime) == [(TARGET,)]
    assert audit_count(runtime) == (2,)
    assert signed == []
    assert admin.execute("SELECT count(*) FROM runtime.position_ownership "
                         "WHERE state='OPEN'").fetchone() == (1,)
    assert admin.execute("SELECT count(*) FROM strategy_entry.execution_permissions "
                         "WHERE enabled=true").fetchone() == (2,)
    assert admin.execute("SELECT count(*) FROM control.account_live_arm_sessions "
                         "WHERE state='ACTIVE'").fetchone() == (5,)


@pytest.mark.parametrize("unsafe", (
    "gate", "global_arm", "pending_entry", "reconciliation_required",
))
def test_release_bridge_rejects_new_entry_authority_or_uncertain_state(db, unsafe):
    admin, runtime, signed = db
    if unsafe == "gate":
        admin.execute("UPDATE control.execution_gates SET enabled=true")
    elif unsafe == "global_arm":
        admin.execute("INSERT INTO control.live_arm_sessions VALUES ('ACTIVE')")
    elif unsafe == "pending_entry":
        admin.execute("INSERT INTO strategy_entry.execution_requests VALUES ('request-1',%s)",
                      (mod.MAIN_ID,))
    else:
        admin.execute("INSERT INTO runtime.position_ownership VALUES (%s,%s)",
                      (mod.MAIN_ID, "RECONCILIATION_REQUIRED"))
    before = snapshot(runtime)
    with pytest.raises(mod.R06ResumeBlocked, match="R06_RESUME_RELEASE_GATE_NOT_SAFE"):
        adopt(runtime)
    assert snapshot(runtime) == before
    assert releases(runtime) == [(mod.APPROVED_BASELINE,)]
    assert audit_count(runtime) == (0,)
    assert signed == []


def test_attested_nonbaseline_previous_release_can_bridge(db, monkeypatch):
    admin, runtime, _ = db
    previous = "a" * 40
    admin.execute(
        "UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints "
        "SET consumer_release_commit=%s",
        (previous,),
    )
    monkeypatch.setattr(
        mod, "_approved_release_set",
        lambda *_a, **_k: frozenset({previous, TARGET}),
    )
    adopt(runtime)
    assert releases(runtime) == [(TARGET,)]
    saved = runtime.execute(
        "SELECT DISTINCT previous_release,consumer_release_commit "
        "FROM strategy_entry.p90_r06_checkpoint_release_bridges"
    ).fetchall()
    assert saved == [(previous, TARGET)]


def test_second_audit_failure_rolls_back_first_adoption_and_audit(db):
    admin, runtime, _ = db
    before = snapshot(runtime)
    admin.execute("ALTER TABLE strategy_entry.p90_r06_checkpoint_release_bridges "
                  "ADD CHECK(strategy_id <> 'p90l90_legacy_sub_dot_arb_apt')")
    with pytest.raises(psycopg.errors.CheckViolation):
        adopt(runtime)
    assert snapshot(runtime) == before
    assert releases(runtime) == [(mod.APPROVED_BASELINE,)]
    assert audit_count(runtime) == (0,)


@pytest.mark.parametrize("defect", ["plan", "release", "epoch", "publication"])
def test_identity_drift_never_changes_a_cursor(db, defect):
    admin, runtime, _ = db
    if defect == "plan":
        admin.execute("UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints "
                      "SET entry_plan_fingerprint='wrong'")
    elif defect == "release":
        admin.execute("UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints "
                      "SET consumer_release_commit=%s", ("a"*40,))
    elif defect == "epoch":
        admin.execute("UPDATE analytics.native_public_trade_source_sessions SET state='ENDED'")
    else:
        admin.execute("DELETE FROM analytics.market_publications WHERE publication_id=20")
    before = snapshot(runtime)
    with pytest.raises(mod.R06ResumeBlocked):
        adopt(runtime)
    assert snapshot(runtime) == before
    assert audit_count(runtime) == (0,)

# Fresh epoch is an explicit no-order bootstrap, not cursor transplantation.
NEW_SESSION = '9'*32


def prepare_epoch(admin):
    admin.execute('ALTER TABLE analytics.native_public_trade_source_sessions '
                  'ADD ended_at timestamptz')
    admin.execute("UPDATE analytics.native_public_trade_source_sessions "
                  "SET state='GAP',ended_at=%s",
                  (datetime(2026, 11, 12, 1, tzinfo=UTC),))
    admin.execute('INSERT INTO analytics.native_public_trade_source_sessions '
                  'VALUES (%s,%s,%s,NULL)',
                  (NEW_SESSION, 'ACTIVE', PRODUCER))
    admin.execute('INSERT INTO analytics.market_publications VALUES (30,%s,%s)',
                  (NEW_SESSION, PRODUCER))
    admin.execute((Path(__file__).resolve().parents[1] /
                   'operations/sql/20261112_r06_fresh_epoch_transition.sql').read_text())
    return SimpleNamespace(
        new_epoch_only=True, legacy_detached_at=datetime(2026, 11, 12, 2, tzinfo=UTC),
        closed_5m_at=datetime(2026, 11, 12, 2, 5, tzinfo=UTC),
        pin=SimpleNamespace(source_session_id=NEW_SESSION, publication_id=30),
    )


def fresh_epoch(runtime, proof):
    from operations.monitoring.r06_entry_epoch import record_fresh_epoch

    with runtime.transaction():
        record_fresh_epoch(runtime, proof=proof, consumer_release=TARGET,
                           strategies=tuple((n, 'v3', 'e'*64, 'f'*64) for n in IDS))
        # Same transaction boundary as production's two future cursor INSERTs.
        runtime.execute(
            'INSERT INTO strategy_entry.p90_scoped_native_consumer_checkpoints '
            'SELECT strategy_id,strategy_version,entry_plan_fingerprint,exit_plan_fingerprint,'
            '%s,producer_release_commit,%s,0,0,NULL,30,30,%s,%s::jsonb '
            'FROM strategy_entry.p90_scoped_native_consumer_checkpoints WHERE source_session_id=%s',
            (NEW_SESSION, TARGET, proof.closed_5m_at, json.dumps({'version': 1}), SESSION),
        )


def epoch_audits(runtime):
    return runtime.execute(
        'SELECT count(*) FROM strategy_entry.p90_r06_fresh_epoch_transitions',
    ).fetchone()


def test_fresh_epoch_preserves_old_history_and_append_only_audit(db):
    admin, runtime, _ = db
    proof = prepare_epoch(admin)
    before = snapshot(runtime)
    fresh_epoch(runtime, proof)
    old = [r for r in snapshot(runtime) if r[4] == SESSION]
    assert old == before
    assert epoch_audits(runtime) == (2,)
    assert len(snapshot(runtime)) == 4
    for verb in ('DELETE FROM', "UPDATE"):
        sql = (f'{verb} strategy_entry.p90_r06_fresh_epoch_transitions' +
               (" SET consumer_release_commit='wrong'" if verb == 'UPDATE' else ''))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            runtime.execute(sql)


def test_second_epoch_audit_failure_is_atomic(db):
    admin, runtime, _ = db
    proof = prepare_epoch(admin)
    admin.execute('ALTER TABLE strategy_entry.p90_r06_fresh_epoch_transitions '
                  "ADD CHECK(strategy_id <> 'p90l90_legacy_sub_dot_arb_apt')")
    before = snapshot(runtime)
    with pytest.raises(psycopg.errors.CheckViolation):
        fresh_epoch(runtime, proof)
    assert snapshot(runtime) == before
    assert epoch_audits(runtime) == (0,)


@pytest.mark.parametrize('defect', ['active', 'mixed', 'fence', 'plan', 'ended'])
def test_new_epoch_rejects_invalid_lineage_without_mutation(db, defect):
    from operations.monitoring.r06_entry_epoch import R06EpochTransitionBlocked

    admin, runtime, _ = db
    proof = prepare_epoch(admin)
    if defect == 'active':
        admin.execute("UPDATE analytics.native_public_trade_source_sessions SET state='ACTIVE' "
                      'WHERE source_session_id=%s', (SESSION,))
    elif defect == 'mixed':
        admin.execute('UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints '
                      'SET source_session_id=%s WHERE strategy_id=%s', (NEW_SESSION, IDS[0]))
    elif defect == 'fence':
        proof.closed_5m_at = proof.legacy_detached_at
    elif defect == 'plan':
        admin.execute("UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints "
                      "SET entry_plan_fingerprint='wrong'")
    else:
        admin.execute('UPDATE analytics.native_public_trade_source_sessions SET ended_at=%s '
                      'WHERE source_session_id=%s', (proof.closed_5m_at, SESSION))
    before = snapshot(runtime)
    with pytest.raises(R06EpochTransitionBlocked):
        fresh_epoch(runtime, proof)
    assert snapshot(runtime) == before
    assert epoch_audits(runtime) == (0,)


def test_real_pg_quiet_scope_waits_at_exact_global_bootstrap_fence(db):
    admin, runtime, _ = db
    admin.execute('ALTER TABLE analytics.market_publications ADD native_watermarks jsonb')
    watermarks = {'LTCUSDT': {'frame_number': 99, 'frame_index': 0},
                  'INJUSDT': {'frame_number': 98, 'frame_index': 0},
                  'APTUSDT': {'frame_number': 100, 'frame_index': 2},
                  'ARBUSDT': {'frame_number': 97, 'frame_index': 0},
                  'DOTUSDT': {'frame_number': 96, 'frame_index': 0},
                  # R11 reference symbols may be ahead but are not R06 Entry.
                  'BTCUSDT': {'frame_number': 105, 'frame_index': 4},
                  'ETHUSDT': {'frame_number': 104, 'frame_index': 1}}
    admin.execute('UPDATE analytics.market_publications SET native_watermarks=%s::jsonb',
                  (json.dumps(watermarks),))
    admin.execute('UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints '
                  'SET causal_state=%s::jsonb', (json.dumps({'version': 1, 'by_symbol': {}}),))
    pin = SimpleNamespace(source_session_id=SESSION, producer_release_commit=PRODUCER,
                          publication_id=20, native_watermarks=watermarks)
    before = snapshot(runtime)
    kwargs = dict(pin=pin, strategy=IDS[0], version='v3', symbols=('LTCUSDT', 'INJUSDT'))
    assert mod.scope_waits_at_bootstrap(runtime, **kwargs)
    assert snapshot(runtime) == before
    # A next real scope trade releases only this wait; no cursor transplant.
    watermarks['LTCUSDT'] = {'frame_number': 101, 'frame_index': 0}
    assert not mod.scope_waits_at_bootstrap(runtime, **kwargs)
    assert snapshot(runtime) == before
    watermarks['LTCUSDT'] = {'frame_number': 99, 'frame_index': 0}
    # An unexplained cursor above the authenticated original fence is blocked.
    admin.execute('UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints '
                  'SET frame_number=101 WHERE strategy_id=%s', (IDS[0],))
    with pytest.raises(mod.R06ResumeBlocked, match='FENCE_UNVERIFIED'):
        mod.scope_waits_at_bootstrap(runtime, **kwargs)


def test_empty_bootstrap_backlog_history_is_scoped_and_preserved(db):
    admin, runtime, _ = db
    admin.execute('UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints '
                  'SET causal_state=%s::jsonb', (json.dumps({'version': 1, 'by_symbol': {}}),))
    # An unrelated scope with an ancient bootstrap must not block MAIN.
    admin.execute('UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints '
                  'SET bootstrap_source_at=%s WHERE strategy_id=%s',
                  (datetime(2026, 11, 1, tzinfo=UTC), IDS[1]))
    before = snapshot(runtime)
    assert mod.recovery_counts(
        runtime, session=SESSION, symbol='LTCUSDT',
        closed_at=datetime(2026, 11, 12, 0, 15, tzinfo=UTC),
        counts={'5': 2600, '15': 1000},
    ) == {'5': 2603, '15': 1001}
    assert snapshot(runtime) == before


def test_real_pg_confirmed_seed_first_second_and_future_rows(db):
    from bybit_workbench.market_data.candle_warmup import load_verified_r03_native_closed_seed
    from bybit_workbench.market_data.entry_publication_reader import EntryPublicationPin
    from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID, bybit_instrument_id
    from operations.monitoring.r06_pinned_seed import read_pinned_closed_seed

    admin, runtime, _ = db
    admin.execute('DROP SCHEMA IF EXISTS identity CASCADE')
    admin.execute('CREATE SCHEMA identity')
    admin.execute('CREATE TABLE identity.market_sources '
                  '(market_source_id text,venue_id text,source_kind text,status text)')
    admin.execute('CREATE TABLE identity.instruments '
                  '(venue_id text,instrument_id text,external_symbol text,product_category text)')
    source = BYBIT_PUBLIC_MARKET_SOURCE_ID
    instrument = bybit_instrument_id('linear', 'LTCUSDT')
    admin.execute('INSERT INTO identity.market_sources VALUES (%s,%s,%s,%s)',
                  (source, 'venue-bybit', 'DIRECT_PUBLIC_COMPOSITE', 'ACTIVE'))
    admin.execute('INSERT INTO identity.instruments VALUES (%s,%s,%s,%s)',
                  ('venue-bybit', instrument, 'LTCUSDT', 'LINEAR'))
    admin.execute('CREATE TABLE analytics.closed_candles_effective '
                  '(market_source_id text,instrument_id text,timeframe text,opened_at timestamptz,'
                  'closed_at timestamptz,open numeric,high numeric,low numeric,close numeric,'
                  'volume numeric)')
    admin.execute('GRANT USAGE ON SCHEMA identity TO cripta')
    admin.execute('GRANT SELECT ON ALL TABLES IN SCHEMA identity TO cripta')
    admin.execute('GRANT SELECT ON analytics.closed_candles_effective TO cripta')
    from datetime import timedelta
    at = datetime(2026, 11, 12, 16, tzinfo=UTC)
    for tf in ('5', '15'):
        for k in (-2, -1, 0, 1):
            close = at+timedelta(minutes=int(tf)*k)
            admin.execute('INSERT INTO analytics.closed_candles_effective '
                          'VALUES (%s,%s,%s,%s,%s,100,101,99,100,1)',
                          (source, instrument, tf, close-timedelta(minutes=int(tf)), close))
    pin = EntryPublicationPin(30, SESSION, PRODUCER, at+timedelta(seconds=1), {},
                               {'LTCUSDT': {tf: at.isoformat() for tf in ('5', '15')}})
    for counts in ({'5': 2}, {'15': 2}, {'5': 2, '15': 2}):
        old = load_verified_r03_native_closed_seed(
            runtime, symbol='LTCUSDT', required_counts=counts, observed_at=pin.as_of_second)
        assert all(bars[-1].closed_at < at for bars in old.values())
        actual = read_pinned_closed_seed(runtime, pin=pin, symbol='LTCUSDT',
                                         required_counts=counts)
        assert all(len(bars) == 2 and bars[-1].closed_at == at for bars in actual.values())
    admin.execute('DELETE FROM analytics.closed_candles_effective '
                  'WHERE timeframe=%s AND closed_at=%s', ('5', at-timedelta(minutes=5)))
    with pytest.raises(RuntimeError, match='GAP'):
        read_pinned_closed_seed(runtime, pin=pin, symbol='LTCUSDT', required_counts={'5': 2})


@pytest.mark.parametrize("fail_second_bridge", (False, True))
def test_sealed_missing_predecessor_and_dual_bridge_share_one_pg_transaction(
    db, monkeypatch, tmp_path, fail_second_bridge,
):
    """Actual PG16 rollback of registration+bridge; fixture models legacy registrar."""
    import ast
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
    import component_release_observer as adapter

    admin, runtime, _ = db
    old = "a"*40
    root = tmp_path / TARGET
    root.mkdir()
    (tmp_path / old).mkdir()
    admin.execute("UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints "
                  "SET consumer_release_commit=%s", (old,))
    admin.execute("CREATE TABLE strategy_entry.test_release_attestations "
                  "(release text PRIMARY KEY, digest text NOT NULL)")
    admin.execute("INSERT INTO strategy_entry.test_release_attestations VALUES (%s,%s)",
                  (PRODUCER, adapter.retained.DIGEST))
    admin.execute("GRANT SELECT,INSERT ON strategy_entry.test_release_attestations TO cripta")

    def registered(connection):
        return frozenset(r[0] for r in connection.execute(
            "SELECT release FROM strategy_entry.test_release_attestations"
        ).fetchall())

    def inspect(connection, *, loaded_commit, **_kw):
        approved = registered(connection)
        assert loaded_commit in approved
        return SimpleNamespace(approved_producers=approved)

    def register(connection, *, loaded_commit, current_root, **_kw):
        assert current_root.name == loaded_commit
        assert connection.execute("SHOW transaction_isolation").fetchone() == ("serializable",)
        connection.execute("INSERT INTO strategy_entry.test_release_attestations VALUES (%s,%s)",
                           (loaded_commit, adapter.retained.DIGEST))

    # Execute the exact generated child's predecessor-registration function,
    # while substituting fixture attestations (not a claim of full legacy replay).
    node = next(n for n in ast.parse(adapter._ADOPTION_BODY).body
                if isinstance(n, ast.FunctionDef) and n.name == "_register_missing_predecessor")
    namespace = {
        "sys": SimpleNamespace(flags=SimpleNamespace(no_site=True, safe_path=True)),
        "Path": Path, "consumer_contract_digest": lambda _: adapter.retained.DIGEST,
        "inspect_real_source_identity": inspect, "register_real_source_compatibility": register,
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), "<sealed-predecessor>", "exec"),
         namespace)
    recover = namespace["_register_missing_predecessor"]
    plan = {"schema_version": 4, "register_missing_prior": True, "baseline": old,
            "payload": TARGET, "producer": PRODUCER, "digest": adapter.retained.DIGEST}
    cursors = [{"consumer_release_commit": old}, {"consumer_release_commit": old}]
    monkeypatch.setattr(mod, "_approved_release_set",
                        lambda connection, **_kw: registered(connection))
    before = snapshot(runtime)

    if fail_second_bridge:
        admin.execute("ALTER TABLE strategy_entry.p90_r06_checkpoint_release_bridges "
                      "ADD CHECK(strategy_id <> 'p90l90_legacy_sub_dot_arb_apt')")

    def operation():
        with runtime.transaction():
            runtime.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ WRITE")
            recover(runtime, plan, root, (), "epoch", cursors)
            register(runtime, loaded_commit=TARGET, current_root=root)
            adopt(runtime)

    if fail_second_bridge:
        with pytest.raises(psycopg.errors.CheckViolation):
            operation()
        assert registered(runtime) == frozenset({PRODUCER})
        assert releases(runtime) == [(old,)]
        assert audit_count(runtime) == (0,)
    else:
        operation()
        assert registered(runtime) == frozenset({PRODUCER, old, TARGET})
        assert releases(runtime) == [(TARGET,)]
        assert audit_count(runtime) == (2,)
    assert snapshot(runtime) == before

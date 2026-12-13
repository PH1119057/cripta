"""Actual operator registration and source generation on disposable PG only."""
from __future__ import annotations

import os
import shutil
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_p90_real_source_release_compatibility import (
    AT,
    EPOCH,
    LOADED,
    ORIGIN,
    SYMBOLS,
    bundles,
    checkpoints,
)

from bybit_workbench.domain.models import Candle
from bybit_workbench.market_data.shared_closed_candles import (
    MarketCandleKey,
    SharedClosedCandleStore,
)
from bybit_workbench.universal_entry import p90l90_real_source_compatibility as compat
from bybit_workbench.universal_entry.contracts import FrozenPolicy, MarketFactEnvelope
from bybit_workbench.universal_entry.fingerprint import canonical_json
from bybit_workbench.universal_entry.p90l90_atomic_real_epoch_checkpoint import (
    P90L90AtomicRealEpochCheckpointStore,
)
from bybit_workbench.universal_entry.p90l90_causal_fact_codec import encode_p90l90_fact
from bybit_workbench.universal_entry.p90l90_durable_paper_processor import (
    P90L90DurablePaperProcessor,
)
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import VERSION
from bybit_workbench.universal_entry.p90l90_real_open_restart import (
    inspect_p90_real_open_restart_epoch,
)
from bybit_workbench.universal_entry.p90l90_real_shared_candle_ledger import (
    P90RealSharedCandleLedger,
)
from bybit_workbench.universal_entry.transport_continuity import TradeCursor

DSN = os.environ.get("CRIPTA_TRADE_LIFECYCLE_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="explicit disposable PostgreSQL only")
TABLE = "strategy_entry.p90l90_real_source_release_compatibility"


def roots(tmp_path):
    package = Path("src/bybit_workbench")
    for sha in (ORIGIN, LOADED):
        root = tmp_path / sha
        for folder in ("universal_entry", "universal_exit"):
            shutil.copytree(
                package / folder,
                root / package / folder,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        for name in (
            "strategy_position.py", "exchange_position_identity.py",
            "domain/models.py", "market_data/shared_closed_candles.py",
        ):
            target = root / package / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(package / name, target)
        (root / "INSTALLED_COMMIT").write_text(sha)

    origin = tmp_path / ORIGIN / package
    for relative in compat.REVIEWED_BUGFIX_CONSUMER_SHA256:
        target = origin / relative
        if relative.endswith("p90l90_native_sequence_id_journal.py"):
            target.unlink()
        else:
            target.write_text(
                "# retained origin fixture: intentionally differs from reviewed bugfix\n"
            )
    return tmp_path / LOADED, tmp_path / ORIGIN


@pytest.fixture
def pg():
    psycopg = pytest.importorskip("psycopg")
    assert DSN is not None
    c = psycopg.connect(DSN)
    assert c.info.dbname != "cripta", "production forbidden"
    try:
        c.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        # The minimal CI bootstrap creates these pre-existing runtime tables
        # without production reader ACL or a gate row. Supply only the exact
        # SELECT rights needed by this real actor; all changes roll back.
        c.execute("GRANT SELECT ON control.execution_gates,"
                  "strategy_entry.execution_requests,strategy_entry.execution_dispatches,"
                  "strategy_exit.execution_requests,strategy_exit.execution_dispatches TO cripta")
        c.execute("INSERT INTO control.execution_gates VALUES('mainnet',0,'FIXTURE_OFF',0) "
                  "ON CONFLICT(mode) DO UPDATE SET enabled=0")
        for symbol in SYMBOLS:
            c.execute(
                """INSERT INTO identity.instruments(
                      instrument_id,venue_id,product_category,external_symbol)
                   VALUES(%s,'venue-bybit','LINEAR',%s)
                   ON CONFLICT(instrument_id) DO NOTHING""",
                ("inst-bybit-linear-" + symbol.lower(), symbol),
            )
        c.execute(
            """INSERT INTO strategy_entry.p90l90_real_source_epochs(
                   epoch_id,source_commit,market_source_id,opened_at,
                   source_ws_ready_at,native_mirror_ready_at)
               VALUES(%s,%s,'ms-bybit-mainnet-public-v1',%s,%s,%s)""",
            (EPOCH, ORIGIN, AT, AT, AT),
        )
        for symbol, snapshot, entry, origin, generation, writer in checkpoints():
            c.execute(
                """INSERT INTO strategy_entry.p90l90_real_causal_checkpoints(
                      epoch_id,symbol,checkpoint_json,entry_checkpoint_json,
                      source_commit,generation,writer_release_commit)
                   VALUES(%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s)""",
                (EPOCH, symbol, canonical_json(snapshot), canonical_json(entry),
                 origin, generation, writer),
            )
        # This temp projection supplies only the startup selector's position
        # inventory. All source/checkpoint/compatibility SQL uses real tables.
        c.execute("CREATE TEMP TABLE compat_positions(position_id text,state text,"
                  "strategy_id text,symbol text,trading_account_id text,strategy_version text)")
        c.execute("GRANT SELECT,INSERT ON compat_positions TO cripta")
        c.execute("SET SESSION AUTHORIZATION cripta")
        assert c.execute("SELECT session_user,current_user").fetchone() == ("cripta", "cripta")
        for symbol in SYMBOLS:
            for tf in ("5", "15"):
                key = MarketCandleKey("ms-bybit-mainnet-public-v1", "venue-bybit",
                                      "inst-bybit-linear-" + symbol.lower(), symbol, "LINEAR", tf)
                candle = Candle(symbol, tf, AT - timedelta(minutes=int(tf)), AT,
                                Decimal("100"), Decimal("101"), Decimal("99"),
                                Decimal("100"), Decimal("1"))
                SharedClosedCandleStore(c, key).ingest(
                    (candle,), producer_release_commit=ORIGIN,
                    transport="BYBIT_REST_KLINE", observed_at=AT,
                )
        yield c
    finally:
        c.rollback()
        c.close()


def register(c, pair):
    compat.register_real_source_compatibility(
        c, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
        current_root=pair[0], origin_root=pair[1],
    )


def test_actual_pg_registration_preserves_origin_and_records_new_writer(pg, tmp_path):
    pair = roots(tmp_path)
    before = pg.execute(
        "SELECT source_commit,generation,checkpoint_json FROM "
        "strategy_entry.p90l90_real_causal_checkpoints ORDER BY symbol",
    ).fetchall()
    register(pg, pair)
    identity = compat.inspect_real_source_identity(
        pg, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
    )
    assert identity.origin_commit == ORIGIN and identity.loaded_commit == LOADED
    assert pg.execute("SELECT source_commit,generation,checkpoint_json FROM "
                      "strategy_entry.p90l90_real_causal_checkpoints ORDER BY symbol"
                      ).fetchall() == before
    assert pg.execute(f"SELECT count(*) FROM {TABLE} WHERE epoch_id=%s", (EPOCH,)
                      ).fetchone() == (1,)
    normal_actions = []
    observations = []
    processor = P90L90DurablePaperProcessor(
        pg, source_commit=ORIGIN,
        atomic_checkpoint_store=P90L90AtomicRealEpochCheckpointStore(
            pg, source_commit=ORIGIN, epoch_id=EPOCH, writer_release_commit=LOADED,
        ),
        bar_ledger=P90RealSharedCandleLedger(pg, epoch_id=EPOCH, source_commit=ORIGIN),
        on_native_exit=lambda *_: normal_actions.append("EXIT"),
        on_closed_candle=lambda *_: normal_actions.append("CANDLE"),
    )
    processor.recover(symbol="LTCUSDT")
    at = AT + timedelta(seconds=1)
    fact = MarketFactEnvelope(
        fact_id="trade-new-release-101", event_kind="PUBLIC_TRADE", symbol="LTCUSDT",
        event_at=at, observed_at=at, received_at=at,
        source_refs=("bybit:publicTrade:LTCUSDT:new-release-101",),
        attributes=FrozenPolicy.from_mapping({"price": "100.1", "size": "0.1",
                                             "taker_side": "Buy"}),
    )
    processor.accept_recovery(
        encode_p90l90_fact(fact, cursor=TradeCursor("LTCUSDT", "new-release-101", 101, at)),
        on_recovered_native=lambda fact, cursor: observations.append((fact.fact_id, cursor.seq)),
    )
    assert normal_actions == [] and observations == [(fact.fact_id, 101)]
    assert pg.execute(
        "SELECT source_commit,writer_release_commit,generation FROM "
        "strategy_entry.p90l90_real_causal_checkpoints WHERE epoch_id=%s AND symbol=%s",
        (EPOCH, "LTCUSDT"),
    ).fetchone() == (ORIGIN, LOADED, 4)
    # Registration is idempotent AFTER generation advance; original proof is
    # retained rather than overwritten with a later current-state snapshot.
    checksum = pg.execute(f"SELECT checkpoint_digest FROM {TABLE} WHERE epoch_id=%s", (EPOCH,)
                          ).fetchone()
    register(pg, pair)
    assert pg.execute(f"SELECT checkpoint_digest FROM {TABLE} WHERE epoch_id=%s", (EPOCH,)
                      ).fetchone() == checksum


@pytest.mark.parametrize("count", [1, 60])
def test_actual_pg_open_inventory_selector_uses_registered_release(pg, tmp_path, count):
    register(pg, roots(tmp_path))
    for i in range(count):
        pg.execute("INSERT INTO compat_positions VALUES(%s,%s,%s,%s,%s,%s)",
                   ("pos-" + str(i), "OPEN", MAIN_ID, "LTCUSDT", "account-" + str(i), VERSION))

    class ScopedInventory:
        def execute(self, sql, params=()):
            return pg.execute(sql.replace("runtime.position_ownership", "compat_positions"), params)

    assert inspect_p90_real_open_restart_epoch(
        ScopedInventory(), source_commit=LOADED, bundles=bundles(),
    ) == EPOCH


def test_actual_pg_append_only_acl_and_changed_consumer_block(pg, tmp_path):
    psycopg = pytest.importorskip("psycopg")
    pair = roots(tmp_path)
    changed = pair[0] / "src/bybit_workbench/universal_exit/p90l90_real_mfe.py"
    changed.write_bytes(changed.read_bytes() + b"\n# incompatible consumer bytes\n")
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified,
                       match="REVIEWED_BUGFIX_CONTENT_DRIFT"):
        register(pg, pair)
    assert pg.execute(f"SELECT count(*) FROM {TABLE} WHERE epoch_id=%s", (EPOCH,)
                      ).fetchone() == (0,)

    pair = roots(tmp_path / "extra")
    extra = pair[0] / "src/bybit_workbench/universal_exit/engine.py"
    extra.write_bytes(extra.read_bytes() + b"\n# unreviewed consumer delta\n")
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        register(pg, pair)
    assert pg.execute(f"SELECT count(*) FROM {TABLE} WHERE epoch_id=%s", (EPOCH,)
                      ).fetchone() == (0,)

    assert pg.execute("SELECT has_table_privilege(current_user,%s,%s),"
                      "has_table_privilege(current_user,%s,%s),"
                      "has_table_privilege(current_user,%s,%s)",
                      (TABLE, "SELECT,INSERT", TABLE, "UPDATE", TABLE, "DELETE")
                      ).fetchone() == (True, False, False)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), pg.transaction():
        pg.execute(f"DELETE FROM {TABLE}")


def _check_r06_audit_schema_roundtrip(admin, runtime):
    """Execute the exact reviewed migration pair on the dedicated PG16 clone."""
    import psycopg

    root = Path(__file__).resolve().parents[1] / "operations/sql"
    forward = (root / "20261211_r06_directed_cursor_transfer.sql").read_text()
    reverse = (root / "rollback/20261211_r06_directed_cursor_transfer.sql").read_text()
    audit = "strategy_entry.p90_r06_directed_cursor_transfers"
    assert admin.info.dbname == runtime.info.dbname == "cripta_adoption_ci"
    assert admin.info.server_version // 10000 == 16
    assert admin.execute("SELECT current_user,session_user").fetchone() == (
        "postgres", "postgres",
    )

    def catalog():
        return admin.execute(
            """SELECT jsonb_build_object(
                'relation',jsonb_build_array(relkind,pg_get_userbyid(relowner),relacl::text),
                'columns',(SELECT jsonb_agg(jsonb_build_array(
                    attname,format_type(atttypid,atttypmod),attnotnull,
                    pg_get_expr(adbin,adrelid)) ORDER BY attnum)
                    FROM pg_attribute LEFT JOIN pg_attrdef
                      ON adrelid=attrelid AND adnum=attnum
                    WHERE attrelid=c.oid AND attnum>0 AND NOT attisdropped),
                'constraints',(SELECT jsonb_agg(jsonb_build_array(
                    conname,pg_get_constraintdef(oid),convalidated) ORDER BY conname)
                    FROM pg_constraint WHERE conrelid=c.oid),
                'indexes',(SELECT jsonb_agg(pg_get_indexdef(indexrelid) ORDER BY indexrelid)
                    FROM pg_index WHERE indrelid=c.oid))
                FROM pg_class c WHERE oid=to_regclass(%s)""",
            (audit,),
        ).fetchone()

    def parents():
        return admin.execute(
            "SELECT to_regclass('strategy_entry.p90_scoped_native_consumer_checkpoints')::oid,"
            "to_regclass('analytics.native_public_trade_source_sessions')::oid",
        ).fetchone()

    before = catalog()
    parent_identity = parents()
    assert before and all(parent_identity)
    assert admin.execute("SELECT count(*) FROM " + audit).fetchone() == (0,)
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="REVERSE_ACTOR"):
            runtime.execute(reverse, prepare=False)
    finally:
        runtime.execute("ROLLBACK")
    assert catalog() == before
    admin.execute(reverse, prepare=False)
    assert catalog() is None and parents() == parent_identity
    admin.execute(forward, prepare=False)
    assert catalog() == before and parents() == parent_identity
    assert admin.execute("SELECT count(*) FROM " + audit).fetchone() == (0,)
    privileges = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
    assert tuple(runtime.execute(
        "SELECT has_table_privilege(current_user,%s,%s)", (audit, privilege),
    ).fetchone()[0] for privilege in privileges) == (True, True, False, False, False, False, False)
    print("R06_DIRECTED_SCHEMA_EMPTY_ROUNDTRIP_AND_ACTOR_ACL=PASS", flush=True)


@pytest.mark.skipif(
    not DSN or "/cripta_adoption_ci" not in DSN,
    reason="requires dedicated disposable adoption database, never the shared lifecycle fixture",
)
def test_actual_pg_concurrent_source_registration_and_dual_adoption(pg, tmp_path, monkeypatch):
    """Real registration + real bridge + real producer frame commits, one outer tx."""
    import hashlib

    import psycopg

    from bybit_workbench.market_data.native_public_trade_journal import NativeTradeEvidence
    from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID, bybit_instrument_id
    from operations.monitoring import native_public_trade_source as source
    from operations.monitoring import r06_entry_resume as resume
    from operations.monitoring.r06_fresh_entry_boundary import _require_no_exposure_or_requests

    assert pg.info.dbname == "cripta_adoption_ci"
    assert pg.info.server_version // 10000 == 16
    pair = roots(tmp_path)
    plans = bundles()
    for plan in plans:
        name = plan.card.strategy_id
        plan.entry_plan.entry_plan_fingerprint = hashlib.sha256(
            ("entry:" + name).encode(),
        ).hexdigest()
        plan.exit_plan.exit_plan_fingerprint = hashlib.sha256(("exit:" + name).encode()).hexdigest()
    # The existing fixture normally rolls back. This case alone runs on a
    # separately cloned disposable DB so a second backend sees the exact seed.
    pg.commit()
    pg.autocommit = True
    session = "d" * 32
    monkeypatch.setattr(source, "RELEASE", ORIGIN)
    assert DSN is not None
    with psycopg.connect(DSN, autocommit=True) as admin, psycopg.connect(
        DSN, autocommit=True,
    ) as writer:
        assert admin.info.dbname == writer.info.dbname == "cripta_adoption_ci"
        admin.execute("GRANT SELECT ON control.live_arm_sessions,"
                      "control.account_live_arm_sessions,strategy_entry.execution_permissions,"
                      "runtime.position_ownership,runtime.trade_commands TO cripta")
        writer.execute("SET SESSION AUTHORIZATION cripta")
        assert writer.execute("SELECT session_user,current_user").fetchone() == ("cripta", "cripta")
        writer.execute("SET statement_timeout='7s'")
        writer.execute("SET lock_timeout='3s'")
        _check_r06_audit_schema_roundtrip(admin, writer)
        source._acquire_exclusive_producer(writer)
        source._session_start(writer, session)

        def frame(number):
            facts = tuple(NativeTradeEvidence(
                market_source_id=BYBIT_PUBLIC_MARKET_SOURCE_ID,
                instrument_id=bybit_instrument_id("linear", symbol),
                external_symbol=symbol, exchange_sequence=100 + number,
                exec_id=f"adoption-ci-{number}-{symbol}",
                event_at=AT + timedelta(seconds=number),
                price=Decimal("100"), quantity=Decimal("1"), taker_side="Buy",
                source_transport="BYBIT_WS_PUBLIC_TRADE", producer_release_commit=ORIGIN,
            ) for symbol in ("LTCUSDT", "APTUSDT"))
            source._persist_frame(writer, session=session, frame_number=number, facts=facts)
            assert writer.execute(
                "SELECT count(*) FROM analytics.native_public_trade_source_events "
                "WHERE source_session_id=%s AND frame_number=%s", (session, number),
            ).fetchone() == (2,)

        frame(1)
        publications = []
        for seconds in (1, 2):
            publications.append(admin.execute(
                "INSERT INTO analytics.market_publications "
                "(market_source_id,source_session_id,producer_release_commit,as_of_second,"
                "native_watermarks,closed_candle_watermarks,field_coverage,publication_status) "
                "VALUES (%s,%s,%s,%s,'{}','{}','{}','WATERMARKS_ONLY') RETURNING publication_id",
                (BYBIT_PUBLIC_MARKET_SOURCE_ID, session, ORIGIN, AT + timedelta(seconds=seconds)),
            ).fetchone()[0])
        for plan in plans:
            name = plan.card.strategy_id
            symbol, index = ("LTCUSDT", 0) if name == MAIN_ID else ("APTUSDT", 1)
            admin.execute(
                "INSERT INTO strategy_entry.p90_scoped_native_consumer_checkpoints "
                "(strategy_id,strategy_version,entry_plan_fingerprint,exit_plan_fingerprint,"
                "source_session_id,producer_release_commit,consumer_release_commit,frame_number,"
                "frame_index,last_exec_id,bootstrap_publication_id,last_publication_id,"
                "bootstrap_source_at,causal_state) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s,%s,"
                "'{\"version\":1,\"by_symbol\":{}}')",
                (name, plan.card.strategy_version, plan.entry_plan.entry_plan_fingerprint,
                 plan.exit_plan.exit_plan_fingerprint, session, ORIGIN, ORIGIN, index,
                 f"adoption-ci-1-{symbol}", *publications, AT),
            )
        def rows():
            return pg.execute(
                "SELECT to_jsonb(c)-'consumer_release_commit' FROM "
                "strategy_entry.p90_scoped_native_consumer_checkpoints c "
                "WHERE source_session_id=%s ORDER BY strategy_id", (session,),
            ).fetchall()

        def result():
            return (
                pg.execute(f"SELECT count(*) FROM {TABLE} WHERE epoch_id=%s", (EPOCH,)).fetchone(),
                pg.execute("SELECT count(*) FROM strategy_entry.p90_r06_checkpoint_release_bridges "
                           "WHERE source_session_id=%s", (session,)).fetchone(),
                pg.execute("SELECT DISTINCT consumer_release_commit FROM "
                           "strategy_entry.p90_scoped_native_consumer_checkpoints "
                           "WHERE source_session_id=%s", (session,)).fetchall(),
            )

        def finance():
            _require_no_exposure_or_requests(pg)
            for sql in ("SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'",
                        "SELECT count(*) FROM control.account_live_arm_sessions "
                        "WHERE state='ACTIVE'",
                        "SELECT count(*) FROM strategy_entry.execution_permissions "
                        "WHERE enabled=true",
                        "SELECT count(*) FROM runtime.trade_commands "
                        "WHERE state IN ('queued','running')"):
                assert pg.execute(sql).fetchone() == (0,)

        def register_actual():
            compat.register_real_source_compatibility(
                pg, epoch_id=EPOCH, loaded_commit=LOADED, bundles=plans,
                current_root=pair[0], origin_root=pair[1],
            )

        def bridge(guard=None):
            resume.bridge_checkpoint_release(
                pg, bundles=plans, session=session, producer=ORIGIN, target=LOADED,
                source_checkout=Path("/unused"), source_epoch_guard=guard,
            )

        before = rows()
        assert len(before) == 2
        assert result() == ((0,), (0,), [(ORIGIN,)])
        # The real old path: commit a producer frame after registration's
        # snapshot, before the old FOR SHARE. Prove atomic rollback of the
        # actual registration and both cursors (not just a toy SQL example).
        with pytest.raises(psycopg.errors.SerializationFailure) as caught, pg.transaction():
            pg.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ WRITE")
            pg.execute("SET LOCAL TIME ZONE 'UTC'")
            finance()
            register_actual()
            frame(2)
            bridge()
        assert caught.value.sqlstate == "40001"
        assert result() == ((0,), (0,), [(ORIGIN,)])
        assert rows() == before
        print("OLD_ACTUAL_REGISTRATION_BRIDGE_40001_ATOMIC_ROLLBACK=PASS", flush=True)

        # Missing/disabled provider-side fence must never become a permit.
        admin.execute("ALTER TABLE analytics.native_public_trade_source_sessions "
                      "DISABLE TRIGGER r07_source_epoch_guard_v1")
        try:
            with (pytest.raises(RuntimeError, match="GUARD_MISSING_OR_DISABLED"),
                  resume.guarded_adoption_transaction(pg, session=session, producer=ORIGIN)):
                pytest.fail("disabled guard admitted adoption")
        finally:
            admin.execute("ALTER TABLE analytics.native_public_trade_source_sessions "
                          "ENABLE TRIGGER r07_source_epoch_guard_v1")
        with (pytest.raises(resume.R06ResumeBlocked, match="SOURCE_EPOCH_CHANGED"),
              resume.guarded_adoption_transaction(pg, session="e" * 32, producer=ORIGIN)):
            pytest.fail("wrong source admitted adoption")
        assert result() == ((0,), (0,), [(ORIGIN,)])
        # Run the actual production child body, not a parallel imitation.
        # Rebind only external test inputs (DB endpoint, Git origin fixture,
        # installed path and two plan fixtures); retain real SQL and commit.
        import importlib
        import json
        import sys

        from operations.monitoring import r06_pg_only_entry

        monkeypatch.syspath_prepend(str(
            Path(__file__).resolve().parents[1] / "operations/infrastructure",
        ))
        adapter = importlib.import_module("component_release_observer")
        pg.execute("SET TIME ZONE 'UTC'")
        child_rows = [r[0] for r in pg.execute(
            "SELECT to_jsonb(c) FROM strategy_entry.p90_scoped_native_consumer_checkpoints c "
            "WHERE source_session_id=%s ORDER BY strategy_id", (session,),
        ).fetchall()]
        for row in child_rows:
            row["causal_state_sha256"] = hashlib.sha256(json.dumps(
                row.pop("causal_state"), sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
        child_plan = {
            "schema_version": 3, "payload": LOADED, "baseline": ORIGIN,
            "producer": ORIGIN, "source_session": session,
            "digest": compat.consumer_contract_digest(pair[0]),
        }
        real_connect = psycopg.connect
        real_register = compat.register_real_source_compatibility
        real_bridge = resume.bridge_checkpoint_release

        def connect_disposable(conninfo, **kwargs):
            assert conninfo == (
                "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5"
            )
            assert DSN is not None and "/cripta_adoption_ci" in DSN
            connection = real_connect(DSN, **kwargs)
            assert connection.info.dbname == "cripta_adoption_ci"
            connection.execute("SET SESSION AUTHORIZATION cripta")
            return connection

        def register_then_source(connection, **kwargs):
            assert kwargs.pop("origin_git_checkout") == Path("/srv/cripta/source_checkout")
            assert kwargs["current_root"] == pair[0]
            real_register(connection, **kwargs, origin_root=pair[1])
            frame(3)

        def bridge_then_source(connection, **kwargs):
            assert kwargs["source_epoch_guard"].connection is connection
            real_bridge(connection, **kwargs)
            frame(4)
            with pytest.raises(psycopg.errors.LockNotAvailable):
                source._session_gap(writer, session, "ADOPTION_TEST_FENCE")

        with monkeypatch.context() as mp:
            mp.setattr(psycopg, "connect", connect_disposable)
            mp.setattr(compat, "register_real_source_compatibility", register_then_source)
            mp.setattr(resume, "bridge_checkpoint_release", bridge_then_source)
            mp.setattr(r06_pg_only_entry, "_bundles", lambda _connection: plans)
            mp.setattr(sys, "prefix", str(pair[0] / ".venv"))
            mp.setattr(sys, "argv", ["adoption", json.dumps(child_plan), json.dumps(child_rows)])
            exec(compile(adapter._ADOPTION_BODY, "<actual-adoption-child>", "exec"), {})
        print("ACTUAL_RELEASE_ADOPTION_CHILD_COMMIT=PASS", flush=True)
        assert result() == ((1,), (2,), [(LOADED,)])
        assert rows() == before
        assert writer.execute(
            "SELECT state,producer_release_commit FROM "
            "analytics.native_public_trade_source_sessions WHERE source_session_id=%s",
            (session,),
        ).fetchone() == ("ACTIVE", ORIGIN)
        assert writer.execute(
            "SELECT count(*) FROM analytics.native_public_trade_source_events "
            "WHERE source_session_id=%s", (session,),
        ).fetchone() == (8,)
        finance()
        # Directed successor and rollback use the existing R06 actor and
        # real cursor/epoch tables, with synthetic controller receipts.
        # Preserve the legacy bridge (whose primary key cannot be reused).
        from dataclasses import replace

        def snapshot():
            values = [r[0] for r in pg.execute(
                "SELECT to_jsonb(c) FROM strategy_entry.p90_scoped_native_consumer_checkpoints c "
                "WHERE source_session_id=%s ORDER BY strategy_id", (session,),
            ).fetchall()]
            for item in values:
                item["causal_state_sha256"] = hashlib.sha256(json.dumps(
                    item.pop("causal_state"), sort_keys=True, separators=(",", ":"),
                ).encode()).hexdigest()
            return values

        audit = "strategy_entry.p90_r06_directed_cursor_transfers"
        assert pg.execute(
            "SELECT has_table_privilege(current_user,%s,'SELECT'),"
            "has_table_privilege(current_user,%s,'INSERT'),"
            "has_table_privilege(current_user,%s,'UPDATE'),"
            "has_table_privilege(current_user,%s,'DELETE'),"
            "has_table_privilege(current_user,%s,'TRUNCATE')", (audit,)*5,
        ).fetchone() == (True, True, False, False, False)
        calls = []

        def admit(transfer):
            calls.append(transfer.identity())

        def transfer(spec, expected):
            resume.transfer_directed_cursors(
                pg, transfer=spec, expected=expected, bundles=plans, verify_admission=admit,
            )

        def reconcile(spec, expected):
            resume.reconcile_directed_cursors(
                pg, transfer=spec, expected=expected, bundles=plans,
            )

        legacy = pg.execute(
            "SELECT to_jsonb(b) FROM strategy_entry.p90_r06_checkpoint_release_bridges b "
            "ORDER BY strategy_id",
        ).fetchall()
        start = snapshot()
        forward = resume.DirectedCursorTransfer(
            "1"*64, "FORWARD", "prior", "candidate", "2"*64, "3"*64,
            LOADED, "e"*40, session, ORIGIN,
        )
        reverse = replace(forward, direction="ROLLBACK", previous_generation="candidate",
                          target_generation="restored", previous_receipt_sha256="3"*64,
                          target_receipt_sha256="4"*64, previous="e"*40, target=LOADED)
        with pytest.raises(resume.R06ResumeBlocked, match="EVENT_UNVERIFIED"):
            reconcile(forward, start)
        with pytest.raises(resume.R06ResumeBlocked, match="ROLLBACK_LINEAGE"):
            transfer(replace(reverse, previous=LOADED, target="e"*40), start)
        assert writer.execute(
            "SELECT pg_try_advisory_lock(hashtext('R06_P90_PG_ONLY_ENTRY_DECISION_OWNER'))",
        ).fetchone() == (True,)
        try:
            with pytest.raises(resume.R06ResumeBlocked, match="OWNER_BUSY"):
                transfer(forward, start)
        finally:
            writer.execute(
                "SELECT pg_advisory_unlock(hashtext('R06_P90_PG_ONLY_ENTRY_DECISION_OWNER'))",
            )
        corrupted = json.loads(json.dumps(start))
        corrupted[1]["frame_index"] += 1
        with pytest.raises(resume.R06ResumeBlocked, match="CURSOR_DRIFT"):
            transfer(forward, corrupted)
        assert snapshot() == start
        assert pg.execute("SELECT count(*) FROM " + audit).fetchone() == (0,)
        frame(5)
        transfer(forward, start)
        reconcile(forward, start)
        assert rows() == before
        with pytest.raises(resume.R06ResumeBlocked, match="RECONCILE_REQUIRED"):
            transfer(forward, start)
        next_rows = snapshot()
        assert next_rows == [{**r, "consumer_release_commit": "e"*40} for r in start]
        with pytest.raises(resume.R06ResumeBlocked, match="ROLLBACK_LINEAGE"):
            transfer(replace(reverse, previous_receipt_sha256="5"*64), next_rows)
        transfer(reverse, next_rows)
        reconcile(reverse, next_rows)
        assert snapshot() == start
        # A new transaction can move to the same release and return again.
        second = replace(forward, request_sha256="6"*64, previous_generation="restored",
                         target_generation="candidate-2", previous_receipt_sha256="4"*64,
                         target_receipt_sha256="7"*64)
        second_reverse = replace(reverse, request_sha256="6"*64,
                                 previous_generation="candidate-2",
                                 target_generation="restored-2",
                                 previous_receipt_sha256="7"*64, target_receipt_sha256="8"*64)
        transfer(second, start)
        next_rows = snapshot()
        transfer(second_reverse, next_rows)
        reconcile(second_reverse, next_rows)
        assert snapshot() == start and rows() == before
        assert pg.execute("SELECT count(*) FROM " + audit).fetchone() == (4,)
        assert pg.execute(
            "SELECT to_jsonb(b) FROM strategy_entry.p90_r06_checkpoint_release_bridges b "
            "ORDER BY strategy_id",
        ).fetchall() == legacy
        assert result() == ((1,), (2,), [(LOADED,)])
        finance()
        # The DDL rollback may never discard actual committed transfer receipts,
        # even though both consumer cursors have returned to the prior release.
        reverse_sql = (
            Path(__file__).resolve().parents[1]
            / "operations/sql/rollback/20261211_r06_directed_cursor_transfer.sql"
        ).read_text()
        retained = admin.execute(
            "SELECT to_jsonb(t) FROM " + audit + " t ORDER BY request_sha256,direction",
        ).fetchall()
        try:
            with pytest.raises(psycopg.errors.RaiseException, match="REVERSE_NOT_EMPTY"):
                admin.execute(reverse_sql, prepare=False)
        finally:
            admin.execute("ROLLBACK")
        assert admin.execute(
            "SELECT to_jsonb(t) FROM " + audit + " t ORDER BY request_sha256,direction",
        ).fetchall() == retained
        assert snapshot() == start and rows() == before
        finance()
        print("R06_DIRECTED_SCHEMA_NONEMPTY_REVERSE_REFUSED=PASS", flush=True)
        print("DIRECTED_DUAL_CURSOR_FORWARD_REVERSE_REPEAT_RECONCILE_PG16=PASS", flush=True)
        # Separate artifact audit must not alter the existing generation audit.
        sql_root = Path(__file__).resolve().parents[1] / "operations/sql"
        pre_forward = (sql_root / "20261213_r06_preinitial_cursor_transfer.sql").read_text()
        pre_reverse = (
            sql_root / "rollback/20261213_r06_preinitial_cursor_transfer.sql"
        ).read_text()
        pre_audit = "strategy_entry.p90_r06_preinitial_cursor_transfers"
        assert admin.execute("SELECT to_regclass(%s)", (pre_audit,)).fetchone() == (None,)
        admin.execute(pre_forward, prepare=False)
        privileges = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
        assert tuple(pg.execute(
            "SELECT has_table_privilege(current_user,%s,%s)", (pre_audit, privilege),
        ).fetchone()[0] for privilege in privileges) == (
            True, True, False, False, False, False, False,
        )
        try:
            with pytest.raises(psycopg.errors.RaiseException, match="REVERSE_ACTOR"):
                pg.execute(pre_reverse, prepare=False)
        finally:
            pg.execute("ROLLBACK")
        admin.execute(pre_reverse, prepare=False)
        assert admin.execute("SELECT to_regclass(%s)", (pre_audit,)).fetchone() == (None,)
        admin.execute(pre_forward, prepare=False)
        artifact = resume.PreinitialCursorTransfer(
            "9"*64, "FORWARD", "a"*64, "b"*64, "c"*64, "d"*64,
            LOADED, "f"*40, session, ORIGIN,
        )
        artifact_reverse = replace(
            artifact, direction="ROLLBACK", previous_manifest_sha256="b"*64,
            target_manifest_sha256="a"*64, previous="f"*40, target=LOADED,
        )

        def pre_transfer(spec, expected):
            resume.transfer_preinitial_cursors(
                pg, transfer=spec, expected=expected, bundles=plans, verify_admission=admit,
            )

        def pre_reconcile(spec, expected):
            resume.reconcile_preinitial_cursors(
                pg, transfer=spec, expected=expected, bundles=plans,
            )

        with pytest.raises(resume.R06ResumeBlocked, match="PREINITIAL_TRANSFER_IDENTITY"):
            pre_transfer(forward, start)
        with pytest.raises(resume.R06ResumeBlocked, match="DIRECTED_TRANSFER_IDENTITY"):
            transfer(artifact, start)
        with pytest.raises(resume.R06ResumeBlocked, match="PREINITIAL_TRANSFER_DIRECTED_REQUEST"):
            pre_transfer(replace(artifact, request_sha256=forward.request_sha256), start)
        with pytest.raises(resume.R06ResumeBlocked, match="EVENT_UNVERIFIED"):
            pre_reconcile(artifact, start)
        with pytest.raises(resume.R06ResumeBlocked, match="ROLLBACK_LINEAGE"):
            pre_transfer(replace(artifact_reverse, previous=LOADED, target="f"*40), start)
        with pytest.raises(resume.R06ResumeBlocked, match="CURSOR_DRIFT"):
            pre_transfer(artifact, corrupted)
        assert snapshot() == start
        assert pg.execute("SELECT count(*) FROM " + pre_audit).fetchone() == (0,)
        pre_transfer(artifact, start)
        pre_reconcile(artifact, start)
        assert rows() == before
        with pytest.raises(resume.R06ResumeBlocked, match="RECONCILE_REQUIRED"):
            pre_transfer(artifact, start)
        moved = snapshot()
        assert moved == [{**r, "consumer_release_commit": "f"*40} for r in start]
        with pytest.raises(resume.R06ResumeBlocked, match="ROLLBACK_LINEAGE"):
            pre_transfer(replace(artifact_reverse, observation_sha256="e"*64), moved)
        pre_transfer(artifact_reverse, moved)
        pre_reconcile(artifact_reverse, moved)
        assert snapshot() == start and rows() == before
        assert pg.execute("SELECT count(*) FROM " + pre_audit).fetchone() == (2,)
        assert admin.execute(
            "SELECT to_jsonb(t) FROM " + audit + " t ORDER BY request_sha256,direction",
        ).fetchall() == retained
        try:
            with pytest.raises(psycopg.errors.RaiseException, match="REVERSE_NOT_EMPTY"):
                admin.execute(pre_reverse, prepare=False)
        finally:
            admin.execute("ROLLBACK")
        assert pg.execute("SELECT count(*) FROM " + pre_audit).fetchone() == (2,)
        finance()
        print("R06_PREINITIAL_ARTIFACT_DUAL_CURSOR_ROUNDTRIP_PG16=PASS", flush=True)
        # After commit, the original producer can transition normally.
        source._session_gap(writer, session, "ADOPTION_TEST_COMPLETE")
        assert writer.execute(
            "SELECT state FROM analytics.native_public_trade_source_sessions "
            "WHERE source_session_id=%s",
            (session,),
        ).fetchone() == ("GAP",)
        print("GUARDED_ACTUAL_REGISTER_DUAL_BRIDGE_COMMIT_SOURCE_CONTINUITY=PASS", flush=True)

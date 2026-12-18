"""Integration proof against an explicitly disposable PostgreSQL 16 clone."""
from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from bybit_workbench.strategy_monitor.checkpoint_store import PostgresCheckpointStore
from bybit_workbench.strategy_monitor.demands import ContractError, compile_demands
from bybit_workbench.strategy_monitor.engine import (
    AlgorithmResult,
    CandidateDraft,
    InputFact,
    MarketFrame,
    ScopeStatus,
    calculate,
    run_scope,
)
from bybit_workbench.strategy_monitor.native_publication import load_native_delta
from bybit_workbench.strategy_monitor.postgres import (
    load_active_card_rows,
    load_catalogue,
    publish_demands,
)
from bybit_workbench.strategy_monitor.scopes import discover_scopes
from bybit_workbench.universal_entry.contracts import (
    FrozenPolicy,
    StrategyActivation,
    StrategyCard,
    TouchPolicy,
    TradeDirection,
)
from bybit_workbench.universal_entry.fingerprint import canonical_json
from bybit_workbench.universal_entry.materializer import materialize_plans

DSN = os.environ.get("CRIPTA_SM02_DISPOSABLE_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires isolated SM-02 PG16 CI clone")


def test_publish_reconcile_and_withdraw() -> None:
    import psycopg

    assert DSN is not None
    prefix = "sm02-" + uuid4().hex
    source = prefix + "-source"
    instrument = prefix + "-instrument"
    activation_id = prefix + "-activation"
    policy = FrozenPolicy.from_mapping({
        "entry_plan_version": "1",
        "predicate": {"op": "COMPARE", "params": {
            "path": "fact.price", "comparator": "GT", "value": "0",
        }},
        "watch_policy": {"enabled": False},
        "monitor": {
            "candidate_validity_seconds": 30,
            "anchor": {"data_type_id": "closed_candle.v1", "source_id": source, "grain": "5m"},
            "contract_version": 1, "algorithm_id": "test.v1", "parameters": {},
            "requirements": [{
                "data_type_id": "closed_candle.v1", "source_id": source,
                "instruments": {"AAA": instrument}, "grain": "5m",
                "history_units": 48, "freshness_seconds": 60,
                "causal_anchor": "closed_event", "provenance": "original",
            }],
        },
    })
    empty = FrozenPolicy.from_mapping()
    card = StrategyCard.build(
        strategy_id=prefix, strategy_version="1", name="Test",
        description="", scope=empty, symbols=("AAA",),
        direction_policy=(TradeDirection.LONG,), entry_policy=policy,
        exit_policy=empty, capital_policy=empty, protection_policy=empty,
        lifecycle_policy=FrozenPolicy.from_mapping({
            "post_signal_outcome_policy": {"enabled": False},
        }), touch_policy=TouchPolicy(),
    )
    active = StrategyActivation(
        activation_id, card.strategy_id, card.strategy_version,
        card.strategy_config_fingerprint, True, datetime.now(UTC),
    )
    with psycopg.connect(DSN, autocommit=True) as admin:
        assert admin.execute("SELECT current_database()").fetchone() == ("cripta_sm02_ci",)
        admin.execute("""
            INSERT INTO identity.venues(venue_id, venue_kind, display_name)
            VALUES (%s,'CEX','SM02 disposable')
        """, (prefix,))
        admin.execute("""
            INSERT INTO identity.market_sources(market_source_id,venue_id,source_kind)
            VALUES (%s,%s,'DIRECT_PUBLIC_COMPOSITE')
        """, (source, prefix))
        admin.execute("""
            INSERT INTO identity.instruments(instrument_id,venue_id,external_symbol)
            VALUES (%s,%s,'AAA')
        """, (instrument, prefix))
        admin.execute("""
            INSERT INTO strategy_entry.strategy_cards(
                strategy_id,strategy_version,strategy_config_fingerprint,name,
                description,card_json,approved_at,approved_source
            ) VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s)
        """, (card.strategy_id, card.strategy_version, card.strategy_config_fingerprint,
              card.name, card.description, canonical_json(card),
              card.approved_at, card.approved_source))
        for aid in (activation_id, prefix + "-second", prefix + "-incomplete"):
            admin.execute("""
                INSERT INTO strategy_entry.strategy_activations(
                    activation_id,strategy_id,strategy_version,strategy_config_fingerprint,
                    enabled,enabled_at,operator,source
                ) VALUES (%s,%s,%s,%s,true,%s,'test','disposable')
            """, (aid, card.strategy_id, card.strategy_version,
                  card.strategy_config_fingerprint, active.enabled_at))
        with psycopg.connect(DSN, autocommit=True) as runtime:
            runtime.execute("SET ROLE cripta")
            catalogue = load_catalogue(runtime)
            compiled = compile_demands(card, active, catalogue, frozenset({"test.v1"}))
            loaded = {row.activation_id: row for row in load_active_card_rows(runtime)}
            event = loaded[activation_id].event_id
            second = loaded[prefix + "-second"].event_id
            incomplete = loaded[prefix + "-incomplete"].event_id
            assert event is not None and second is not None and incomplete is not None
            # A scope failure must roll back its manifest and preserve others.
            bad = replace(compiled, demands=(replace(
                compiled.demands[0], instrument_id="not-registered",
            ),))
            with pytest.raises(ContractError):
                publish_demands(runtime, event, bad)
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.demand_manifests
                WHERE activation_id=%s
            """, (activation_id,)).fetchone() == (0,)
            assert publish_demands(runtime, event, compiled)
            assert publish_demands(runtime, event, compiled)
            with pytest.raises(ContractError):
                publish_demands(runtime, event, replace(compiled, demands=(replace(
                    compiled.demands[0], history_units=99,
                ),)))
            assert publish_demands(runtime, second, replace(
                compiled, activation_id=prefix + "-second",
            ))
            # Even an accidentally committed incomplete manifest cannot be consumed.
            runtime.execute("""
                INSERT INTO strategy_monitor.demand_manifests(
                    activation_id,activation_event_id,strategy_id,strategy_version,
                    card_fingerprint,algorithm_id,demand_count
                ) VALUES (%s,%s,%s,%s,%s,'test.v1',1)
            """, (prefix + "-incomplete", incomplete, card.strategy_id,
                  card.strategy_version, card.strategy_config_fingerprint))
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_data_demands
                WHERE strategy_id=%s
            """, (prefix,)).fetchone() == (2,)
            admin.execute("""
                UPDATE strategy_entry.strategy_activations
                SET enabled=false,disabled_at=clock_timestamp() WHERE activation_id=%s
            """, (activation_id,))
            assert not publish_demands(runtime, event, compiled)
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_data_demands
                WHERE strategy_id=%s
            """, (prefix,)).fetchone() == (1,)
            admin.execute("""
                UPDATE strategy_entry.strategy_activations
                SET enabled=true,disabled_at=NULL,enabled_at=clock_timestamp()
                WHERE activation_id=%s
            """, (activation_id,))
            assert not publish_demands(runtime, event, compiled)
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_data_demands
                WHERE activation_id=%s
            """, (activation_id,)).fetchone() == (0,)
            current = {row.activation_id: row for row in load_active_card_rows(runtime)}
            new_event = current[activation_id].event_id
            assert new_event is not None and new_event != event
            assert publish_demands(runtime, new_event, compiled)
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_data_demands
                WHERE strategy_id=%s
            """, (prefix,)).fetchone() == (2,)
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.demand_manifests
                WHERE activation_id=%s
            """, (activation_id,)).fetchone() == (2,)
            assert runtime.execute("""
                SELECT has_table_privilege(current_user,
                    'strategy_monitor.demand_manifests','UPDATE'),
                       has_table_privilege(current_user,
                    'strategy_monitor.data_type_grains','INSERT')
            """).fetchone() == (False, False)

            # SM-04 inventory retains independent owners and blocks withdrawal
            # when an active manifest is incomplete.
            assert runtime.execute("""
                SELECT owner_kind,owner_id FROM market_source.current_demands
                WHERE owner_id LIKE %s ORDER BY owner_id
            """, (prefix + "%",)).fetchall() == [
                ("STRATEGY", activation_id), ("STRATEGY", prefix + "-second"),
            ]
            assert runtime.execute("""
                SELECT owner_kind,owner_id FROM market_source.demand_inventory_blockers
                WHERE owner_id LIKE %s
            """, (prefix + "%",)).fetchall() == [("STRATEGY", prefix + "-incomplete")]
            assert runtime.execute("""
                SELECT has_table_privilege(current_user,
                    'market_source.position_demands','UPDATE')
            """).fetchone() == (False,)

            # SM-03 uses the same scoped demand contract. Synthetic public
            # publications and deterministic test algorithm; no Exchange.
            plan, _ = materialize_plans(card, active)
            admin.execute("""
                INSERT INTO strategy_entry.entry_plans(
                    entry_plan_fingerprint,strategy_id,strategy_version,
                    strategy_config_fingerprint,entry_plan_version,plan_json
                ) VALUES (%s,%s,%s,%s,'test',%s::jsonb)
            """, (plan.entry_plan_fingerprint, card.strategy_id, card.strategy_version,
                  card.strategy_config_fingerprint, canonical_json(plan)))
            session = uuid4().hex
            now = datetime.now(UTC).replace(microsecond=0)
            old_at = now - timedelta(minutes=2)
            admin.execute("""
                INSERT INTO analytics.native_public_trade_source_sessions(
                    source_session_id,market_source_id,producer_release_commit,state,subscribed_at
                ) VALUES (%s,%s,%s,'ACTIVE',%s)
            """, (session, source, "a"*40, old_at))
            # Real source-journal shape, synthetic values on disposable PG only.
            for index, traded_at in enumerate((old_at, now, now)):
                ident = prefix + f"-native-{index}"
                admin.execute("""
                    INSERT INTO analytics.native_public_trade_events(
                        market_source_id,instrument_id,external_symbol,exchange_sequence,
                        exec_id,event_at,price,quantity,taker_side,source_transport,
                        producer_release_commit
                    ) VALUES (%s,%s,'AAA',10,%s,%s,42.5,1,'Buy',
                              'BYBIT_WS_PUBLIC_TRADE',%s)
                """, (source, instrument, ident, traded_at, "a"*40))
                admin.execute("""
                    INSERT INTO analytics.native_public_trade_source_events(
                        source_session_id,frame_number,frame_index,market_source_id,
                        instrument_id,external_symbol,exchange_sequence,exec_id,event_at,accepted_at
                    ) VALUES (%s,1,%s,%s,%s,'AAA',10,%s,%s,%s)
                """, (session, index, source, instrument, ident, traded_at, traded_at))
            publications: list[int] = []
            for index, event_at in ((0, old_at), (2, now)):
                refs = canonical_json({"AAA": {
                    "instrument_id": instrument, "frame_number": 1, "frame_index": index,
                    "exchange_sequence": 10, "exec_id": prefix + f"-native-{index}",
                    "event_at": event_at.isoformat(),
                    "accepted_at": (event_at + timedelta(microseconds=5)).isoformat(),
                }})
                publication = admin.execute("""
                    INSERT INTO analytics.market_publications(
                        market_source_id,source_session_id,producer_release_commit,as_of_second,
                        native_watermarks,closed_candle_watermarks,field_coverage,publication_status
                    ) VALUES (%s,%s,%s,%s,%s::jsonb,'{}','{}','WATERMARKS_ONLY')
                    RETURNING publication_id
                """, (source, session, "a"*40, event_at, refs)).fetchone()
                assert publication is not None
                publications.append(publication[0])
            def algorithm(
                parameters: FrozenPolicy, previous: FrozenPolicy | None, frame: MarketFrame,
            ) -> AlgorithmResult:
                return AlgorithmResult(empty, (
                    CandidateDraft(TradeDirection.LONG, Decimal("42.5"), empty),
                ))

            discovery = discover_scopes(runtime, {"test.v1": algorithm})
            discovered = {item.key.activation_id: item for item in discovery.scopes}
            assert activation_id in discovered and prefix + "-second" in discovered
            assert prefix + "-incomplete" in discovery.blocked_activations
            scope = discovered[activation_id]
            key = scope.key
            native_pub, native_trades = load_native_delta(
                runtime, key, publication_id=publications[1],
                accepted_commits=frozenset({"a"*40}),
            )
            assert native_pub.publication_id == publications[1]
            assert [t.mark.exec_id for t in native_trades] == [
                prefix + "-native-1", prefix + "-native-2",
            ]
            assert native_trades[0].event_id != native_trades[1].event_id
            store = PostgresCheckpointStore(runtime)
            first = MarketFrame(source, instrument, publications[0], None, "old-event",
                                old_at, True, (InputFact(compiled.demands[0], old_at,
                                                       48, True, empty),))
            checkpoint = calculate(scope, None, first, algorithm, now)
            assert store.commit(checkpoint)
            assert store.commit(checkpoint)
            assert store.read_checkpoint(key) == checkpoint
            store.record_status(key, ScopeStatus(True, True, "COMPUTED", publications[0]), now)
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_entry_candidates
                WHERE activation_id=%s
            """, (activation_id,)).fetchone() == (0,)
            second_frame = MarketFrame(
                source, instrument, publications[1], publications[0], "new-event",
                now, False, (InputFact(compiled.demands[0], now, 48, True, empty),),
            )
            result = run_scope(scope, store, lambda *_: second_frame, {"test.v1": algorithm}, now)
            assert result.output_ok is True
            result = run_scope(scope, store, lambda *_: second_frame, {"test.v1": algorithm}, now)
            assert result.reason == "EXACT_REPLAY"
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_entry_candidates
                WHERE activation_id=%s
            """, (activation_id,)).fetchone() == (1,)
            # Two original events in one publication must have distinct immutable
            # checkpoints/candidates, with an exact predecessor and retry fence.
            third_frame = replace(
                second_frame, previous_publication_id=publications[1],
                previous_event_index=0, event_index=1, source_event_id="new-event-2",
            )
            status = run_scope(scope, store, lambda *_: third_frame, {"test.v1": algorithm}, now)
            assert status.output_ok is True and status.event_index == 1
            latest = store.read_checkpoint(key)
            assert latest is not None and latest.event_index == 1
            assert store.commit(latest)
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_entry_candidates
                WHERE activation_id=%s
            """, (activation_id,)).fetchone() == (2,)
            assert run_scope(
                scope, store, lambda *_: third_frame, {"test.v1": algorithm}, now,
            ).reason == "EXACT_REPLAY"
            store.record_status(key, ScopeStatus(False, None, "INPUT_GAP"), datetime.now(UTC))
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_entry_candidates
                WHERE activation_id=%s
            """, (activation_id,)).fetchone() == (0,)
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.entry_candidate_facts f
                JOIN strategy_monitor.compute_scopes s USING(scope_id)
                WHERE s.activation_id=%s
            """, (activation_id,)).fetchone() == (3,)
            restored = run_scope(
                scope, store, lambda *_: third_frame, {"test.v1": algorithm}, datetime.now(UTC),
            )
            assert restored.output_ok is True
            admin.execute("""
                UPDATE strategy_entry.strategy_activations
                SET enabled=false,disabled_at=clock_timestamp() WHERE activation_id=%s
            """, (activation_id,))
            assert runtime.execute("""
                SELECT count(*) FROM strategy_monitor.current_entry_candidates
                WHERE activation_id=%s
            """, (activation_id,)).fetchone() == (0,)
            assert runtime.execute("""
                SELECT has_table_privilege(current_user,
                    'strategy_monitor.compute_checkpoints','UPDATE'),
                       has_table_privilege(current_user,
                    'strategy_monitor.entry_candidate_facts','DELETE')
            """).fetchone() == (False, False)

"""Integration proof against an explicitly disposable PostgreSQL 16 clone."""
from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from bybit_workbench.strategy_monitor.demands import ContractError, compile_demands
from bybit_workbench.strategy_monitor.postgres import (
    load_active_card_rows,
    load_catalogue,
    publish_demands,
)
from bybit_workbench.universal_entry.contracts import (
    FrozenPolicy,
    StrategyActivation,
    StrategyCard,
    TouchPolicy,
    TradeDirection,
)
from bybit_workbench.universal_entry.fingerprint import canonical_json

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
        "monitor": {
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
        lifecycle_policy=empty, touch_policy=TouchPolicy(),
    )
    active = StrategyActivation(
        activation_id, card.strategy_id, card.strategy_version,
        card.strategy_config_fingerprint, True, datetime.now(UTC),
    )
    with psycopg.connect(DSN, autocommit=True) as admin:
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

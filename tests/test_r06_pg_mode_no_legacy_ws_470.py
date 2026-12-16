"""R06 guard against still-connected legacy WebSocket in the PG-only route."""

import ast
import inspect

from operations.monitoring import universal_entry_shadow


def test_r06_mode_short_circuits_all_old_entry_network_bootstrap():
    source=inspect.getsource(universal_entry_shadow.main)
    route=source.index('os.environ.get("CRIPTA_R06_PG_ONLY"')
    pg=source.index("run_pg_only(",route)
    legacy=source.index("_run_multi_strategy_observer()",pg)
    assert route < pg < legacy
    assert "CRYPTA_R06" not in source  # fail closed on misspelled operator gate


def test_r06_pg_only_status_reports_shared_market_source(monkeypatch):
    captured = {}

    def capture(_path, payload):
        captured.update(payload)

    monkeypatch.setattr(universal_entry_shadow, "_atomic_json", capture)
    universal_entry_shadow._observer_status(
        state="BLOCKED",
        epoch_id=None,
        active_bundles=(),
        symbols=(),
        fact_source_id="ms-bybit-mainnet-public-v1",
    )
    assert captured["fact_source_id"] == "ms-bybit-mainnet-public-v1"

    from operations.monitoring import r06_pg_only_entry

    pg_source = inspect.getsource(r06_pg_only_entry._run_pg_only_cycle)
    assert '"fact_source_id":_SOURCE' in pg_source
    # Verify status semantics rather than a fragile literal occurrence count.
    # Every direct transition must carry the same shared MarketSource identity.
    calls = [
        node for node in ast.walk(ast.parse(pg_source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "write_status" and any(k.arg == "state" for k in node.keywords)
    ]
    transitions = {}
    for call in calls:
        fields = {kw.arg: kw.value for kw in call.keywords}
        assert ast.unparse(fields["fact_source_id"]) == "_SOURCE"
        reason = fields["reason"]
        key = reason.value if isinstance(reason, ast.Constant) else "dispatch-retry"
        if not isinstance(reason, ast.Constant):
            assert isinstance(reason, ast.Name) and reason.id == "reason"
        assert key not in transitions
        transitions[key] = ast.unparse(fields["state"])
    assert transitions == {
        "R06_SOURCE_EPOCH_RECOVERY_PENDING": "'R06_PG_NO_ORDER_DEGRADED'",
        "R06_PUBLICATION_AGE_WAIT": "'R06_PG_NO_ORDER_DEGRADED'",
        "dispatch-retry": "'R06_PG_NO_ORDER_DEGRADED'",
        "R06_CLOSED_REF_TEMPORARILY_UNAVAILABLE": "'DEGRADED_WAITING_CLOSED_REF'",
        "verified PG-only; NO financial Entry/Exit permissions":
            "_published_r06_observer_state(blocked, tuple((b.card.strategy_id for b in bundles)))",
    }
    # Both exception routes now share the same terminal serializer.
    for route in (r06_pg_only_entry.run_pg_only, r06_pg_only_entry._run_pg_only_cycle):
        tree = ast.parse(inspect.getsource(route))
        terminal_calls = [
            n for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id == "_terminate_worker"
        ]
        assert terminal_calls
    import pytest

    with pytest.raises(SystemExit) as stopped:
        r06_pg_only_entry._terminate_worker(
            r06_pg_only_entry.R06PublishedEntryBlocked("R06_DISPATCH_PIN_WAIT_EXPIRED"),
            stage="PROCESS_PUBLICATION", write_status=universal_entry_shadow._observer_status,
        )
    assert stopped.value.code == 43
    assert captured["fact_source_id"] == r06_pg_only_entry._SOURCE
    assert captured["state"] == "BLOCKED"
    assert captured["observer_ready"] is False
    assert captured["trading_effect"] == "NONE"
    assert captured["sensor_status"]["financial_ready"] is False
    # Actual serializer, not a fabricated ready flag in a mock callback.
    universal_entry_shadow._observer_status(
        state="R06_PG_NO_ORDER_DEGRADED", epoch_id="epoch",
        active_bundles=(), symbols=(), fact_source_id=r06_pg_only_entry._SOURCE,
        reason="R06_PUBLICATION_AGE_WAIT",
        sensor_status={"financial_ready": False, "last_accepted_publication_id": 17,
                       "publication_age_wait": {
                           "publication_as_of": "2026-12-02T12:08:25+00:00",
                           "observed_at": "2026-12-02T12:08:31+00:00",
                           "age_seconds": 6}},
    )
    assert captured["state"] == "R06_PG_NO_ORDER_DEGRADED"
    assert captured["reason"] == "R06_PUBLICATION_AGE_WAIT"
    assert captured["fact_source_id"] == "ms-bybit-mainnet-public-v1"
    assert captured["observer_ready"] is False
    assert captured["sensor_status"]["financial_ready"] is False
    assert captured["sensor_status"]["last_accepted_publication_id"] == 17
    assert captured["sensor_status"]["publication_age_wait"]["age_seconds"] == 6

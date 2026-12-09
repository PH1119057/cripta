"""Gateway must use selected Entry writers, not its own executable commit."""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from bybit_workbench import p90_registry_gateway_input as gateway
from bybit_workbench.component_compatibility_registry import ActiveSelection, ComponentRelease
from bybit_workbench.component_registry_runtime import (
    RuntimeReceiptReader,
    RuntimeRegistryBlocked,
    RuntimeSelection,
)
from bybit_workbench.p90_component_contracts import declared_provisions, declared_requirements
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
from component_registry_writer import build_plan  # noqa: E402


def setup_inputs(*, offline=False, missing=False):
    names = ("GATEWAY", "ENTRY_OBSERVER", "ENTRY_MAIN", "ENTRY_SUB", "PRIVATE_RUNTIME", "EXIT")
    releases = tuple(ComponentRelease(name, name+"-release", str(i+1)*40,
                                     "a"*64, "b"*64) for i, name in enumerate(names))
    consumer = releases[0]
    requirements = declared_requirements(consumer)
    plan = build_plan(
        generation_id="g", previous_generation=None,
        selected=tuple(ActiveSelection("g", r, "g", r) for r in releases),
        provided=tuple(p for r in releases for p in declared_provisions(r)),
        required=requirements[:-1] if missing else requirements,
        installed_at={r.component_id: datetime(2026, 12, 9, tzinfo=UTC) for r in releases},
    )
    raw = dict(plan.receipts)["GATEWAY"]
    selected = RuntimeSelection(consumer, raw, "DEGRADED_DB_UNAVAILABLE" if offline
                                else "VERIFIED_DB_SELECTION", not offline)
    reader = Mock(spec=RuntimeReceiptReader)
    reader.read_authenticated_local.return_value = selected
    return gateway.GatewayInputs(identity=lambda: consumer, reader=reader,
                                 password=lambda role: pytest.fail(role)), reader, selected


@pytest.mark.parametrize(("strategy", "commit"), [(MAIN_ID, "3"*40), (SUB_ID, "4"*40)])
def test_gateway_exact_selected_baseline(monkeypatch, strategy, commit):
    adapter, reader, selected = setup_inputs()
    adapter.refresh()
    assert adapter.entry_provider(strategy).source_commit == commit
    called = []
    bundle = Mock()
    bundle.card.strategy_id = strategy

    def checkpoint(db, *, bundle, directed, lock, gateway):
        assert directed.consumer == selected.release and gateway and not lock
        assert directed.provider(strategy_id=strategy, gateway=True).source_commit == "2"*40
        return ("session", 1, 2, 3)

    def baseline(db, *, trading_account_id, loaded_release_commit, now, checkpoint_reader):
        assert loaded_release_commit == commit != selected.release.source_commit
        assert checkpoint_reader(db, bundle=bundle, loaded_release_commit=commit,
                                 lock=False) == ("session", 1, 2, 3)
        called.append(trading_account_id)
        return {"strategy_id": strategy, "trading_account_id": trading_account_id}

    monkeypatch.setattr(gateway, "read_directed_checkpoint", checkpoint)
    monkeypatch.setattr(gateway, "require_disarmed_baseline", baseline)
    assert adapter.read_baseline(object(), strategy_id=strategy, trading_account_id="account",
                                 now=datetime.now(UTC))["strategy_id"] == strategy
    assert called == ["account"]
    assert reader.read_authenticated_local.call_count == 1
    reader.assert_current.side_effect = RuntimeRegistryBlocked("SELECTED_DRIFT")
    with pytest.raises(RuntimeRegistryBlocked, match="SELECTED_DRIFT"):
        adapter.read_baseline(object(), strategy_id=strategy, trading_account_id="account",
                              now=datetime.now(UTC))
    assert called == ["account"]


@pytest.mark.parametrize("option", ["offline", "missing"])
def test_gateway_does_not_admit_unverified_graph(option):
    adapter, _, _ = setup_inputs(**{option: True})
    with pytest.raises(RuntimeRegistryBlocked):
        adapter.refresh()
    with pytest.raises(RuntimeRegistryBlocked, match="SELECTION_REQUIRED"):
        adapter.entry_provider(MAIN_ID)


def test_gateway_rejects_wrong_role_unit():
    from bybit_workbench.p90_registry_entry_input import service_password

    with pytest.raises(RuntimeRegistryBlocked, match="SECRET_ROLE"):
        service_password("cripta-dashboard.service", "cripta_registry_entry_main")
    with pytest.raises(RuntimeRegistryBlocked, match="SECRET_ROLE"):
        service_password("cripta-universal-entry-consumer.service", "cripta_registry_gateway")


def test_gateway_rejects_split_provider():
    adapter, reader, selected = setup_inputs()
    body = json.loads(selected.receipt_bytes)
    for row in body["resolutions"]:
        if row["requirement"]["requirement_id"] == "entry-main-health":
            row["provider"]["source_commit"] = "f"*40
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")
    reader.read_authenticated_local.return_value = RuntimeSelection(
        selected.release, raw, "VERIFIED_DB_SELECTION", True,
    )
    with pytest.raises(RuntimeRegistryBlocked, match="ENTRY_PROVIDER_SPLIT"):
        adapter.refresh()
    with pytest.raises(RuntimeRegistryBlocked, match="SELECTION_REQUIRED"):
        adapter.entry_provider(MAIN_ID)

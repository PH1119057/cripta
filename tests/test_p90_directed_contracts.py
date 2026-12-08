"""P90 declared interfaces and actual R06 consumer guard."""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from bybit_workbench.component_compatibility_registry import (
    ActiveSelection,
    ComponentRelease,
    ResolutionState,
    resolve_required_inputs,
)
from bybit_workbench.p90_component_contracts import (
    R06_CHECKPOINT,
    declared_provisions,
    declared_requirements,
    r06_checkpoint_requirement,
)
from bybit_workbench.universal_entry import r06_financial_promotion as promotion
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import VERSION
from bybit_workbench.universal_entry.r06_directed_input import DirectedCheckpointInput

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
from component_registry_r06_shadow import compare_r06_checkpoint  # noqa: E402
from component_registry_writer import build_plan  # noqa: E402

G = "reviewed-test-graph"
SESSION = "a"*32
PRODUCER = "b"*40
OBSERVER = "c"*40
ENTRY = "d"*40


def release(component, sha=ENTRY, artifact="e"*64):
    return ComponentRelease(component, component+"-fixture", sha, artifact, "f"*64)


def bundle(strategy=MAIN_ID):
    return SimpleNamespace(
        card=SimpleNamespace(strategy_id=strategy, strategy_version=VERSION),
        entry_plan=SimpleNamespace(entry_plan_fingerprint="entry-plan"),
        exit_plan=SimpleNamespace(exit_plan_fingerprint="exit-plan"),
    )


def selection(component="ENTRY_MAIN", *, provider=None, supplied=None):
    consumer = release(component)
    provider = provider or release("ENTRY_OBSERVER", OBSERVER)
    plan = build_plan(
        generation_id=G, previous_generation=None,
        selected=tuple(ActiveSelection(G, r, G, r) for r in (consumer, provider)),
        provided=(R06_CHECKPOINT.provides(provider) if supplied is None else supplied,),
        required=(r06_checkpoint_requirement(consumer),),
        installed_at={r.component_id: datetime(2026, 12, 8, tzinfo=UTC)
                      for r in (consumer, provider)},
    )
    return DirectedCheckpointInput(consumer, json.loads(dict(plan.receipts)[component]))


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class DB:
    def __init__(self, *, writer=OBSERVER, entry="entry-plan", producer=PRODUCER,
                 read_only=True):
        self.row = (SESSION, 100, 2, 45, entry, "exit-plan", writer)
        self.publication = (SESSION, producer, PRODUCER, "WATERMARKS_ONLY")
        self.queries = []
        self.read_only = read_only

    def execute(self, sql, params=()):
        self.queries.append(sql)
        if sql == "SHOW transaction_isolation":
            return Result([("repeatable read",)])
        if sql == "SHOW transaction_read_only":
            return Result([("on" if self.read_only else "off",)])
        if "p90_scoped_native_consumer_checkpoints" in sql:
            return Result([self.row])
        if "analytics.market_publications" in sql:
            assert params[:2] == (45, SESSION)
            return Result([self.publication])
        pytest.fail(sql)


def test_catalog_directed_scopes_and_semantic_digest():
    components = ("MARKET_SOURCE", "ENTRY_OBSERVER", "ENTRY_MAIN", "ENTRY_SUB",
                  "PRIVATE_RUNTIME", "EXIT", "GATEWAY")
    releases = tuple(release(c) for c in components)
    provided = tuple(p for r in releases for p in declared_provisions(r))
    required = tuple(q for r in releases for q in declared_requirements(r))
    selected = tuple(ActiveSelection(G, r, G, r) for r in releases)
    assert len(required) == 20
    assert len(provided) == 12
    for r in releases:
        decisions = resolve_required_inputs(generation_id=G, consumer=r,
                                           requirements=required, selected=selected,
                                           provided=provided)
        assert all(d.state is ResolutionState.COMPATIBLE for d in decisions)
        if r.component_id == "MARKET_SOURCE":
            assert decisions == ()
    observer = releases[1]
    replacement = replace(observer, source_commit="1"*40, artifact_digest="2"*64,
                          release_id="different-implementation")
    assert declared_provisions(observer)[0].schema_behavior_digest == (
        declared_provisions(replacement)[0].schema_behavior_digest
    )
    assert declared_provisions(observer)[0].release_id != (
        declared_provisions(replacement)[0].release_id
    )


@pytest.mark.parametrize(("component", "strategy"), [
    ("ENTRY_MAIN", MAIN_ID), ("ENTRY_SUB", SUB_ID),
])
def test_directed_checkpoint_accepts_selected_writer_preserves_lock(
    monkeypatch, component, strategy,
):
    def forbidden(*args, **kwargs):
        pytest.fail("legacy cohort must not be consulted in directed mode")

    monkeypatch.setattr(promotion, "_compatible_checkpoint_writers", forbidden)
    db = DB()
    assert promotion._r06_checkpoint(
        db, bundle=bundle(strategy), loaded_release_commit=ENTRY, lock=True,
        directed_checkpoint=selection(component),
    ) == (SESSION, 100, 2, 45)
    assert "FOR SHARE OF cp" in db.queries[0]
    assert all(q.lstrip().startswith("SELECT") for q in db.queries)


@pytest.mark.parametrize(("db", "component", "strategy", "reason"), [
    (DB(writer=ENTRY), "ENTRY_MAIN", MAIN_ID, "R06_CHECKPOINT_PROVIDER_IDENTITY"),
    (DB(producer="9"*40), "ENTRY_MAIN", MAIN_ID, "R06_PUBLICATION_LINEAGE"),
    (DB(entry="wrong"), "ENTRY_MAIN", MAIN_ID, "CHECKPOINT_IDENTITY_DRIFT"),
    (DB(), "ENTRY_MAIN", SUB_ID, "R06_CONSUMER_SCOPE"),
    (DB(), "GATEWAY", MAIN_ID, "R06_CONSUMER_SCOPE"),
])
def test_directed_invalid_input_never_falls_back(monkeypatch, db, component, strategy, reason):
    def forbidden(*args, **kwargs):
        pytest.fail("must not fallback")

    monkeypatch.setattr(promotion, "_compatible_checkpoint_writers", forbidden)
    with pytest.raises(promotion.R06FinancialPromotionBlocked, match=reason):
        promotion._r06_checkpoint(
            db, bundle=bundle(strategy), loaded_release_commit=ENTRY, lock=False,
            directed_checkpoint=selection(component),
        )


def test_gateway_read_only_scope_and_incompatible_contract():
    db = DB()
    assert promotion._r06_checkpoint(
        db, bundle=bundle(), loaded_release_commit=ENTRY, lock=False,
        directed_checkpoint=selection("GATEWAY"), gateway=True,
    ) == (SESSION, 100, 2, 45)
    provider = release("ENTRY_OBSERVER", OBSERVER)
    wrong = replace(R06_CHECKPOINT.provides(provider), schema_behavior_digest="0"*64)
    with pytest.raises(promotion.R06FinancialPromotionBlocked, match="CONTRACT_DIGEST_MISMATCH"):
        promotion._r06_checkpoint(
            db, bundle=bundle(), loaded_release_commit=ENTRY, lock=False,
            directed_checkpoint=selection(provider=provider, supplied=wrong),
        )


def test_receipt_requirement_drift_rejected():
    proof = selection()
    proof.receipt["resolutions"][0]["requirement"]["schema_behavior_digest"] = "0"*64
    with pytest.raises(promotion.R06FinancialPromotionBlocked, match="REQUIREMENT_DRIFT"):
        promotion._r06_checkpoint(
            DB(), bundle=bundle(), loaded_release_commit=ENTRY, lock=False,
            directed_checkpoint=proof,
        )


def test_shadow_legacy_equality_refusal_is_not_activation():
    class LegacyBlocked(RuntimeError):
        pass

    def legacy_reader(db, *, bundle, loaded_release_commit, lock):
        assert lock is False
        if db.row[6] != loaded_release_commit:
            raise LegacyBlocked("R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT")
        return db.row[:4]

    result = compare_r06_checkpoint(
        DB(), bundle=bundle(), loaded_release_commit=ENTRY, directed=selection(),
        legacy_reader=legacy_reader, legacy_blocked=LegacyBlocked,
    )
    assert result["legacy_state"] == "BLOCKED_INPUT_CONTRACT"
    assert result["directed_state"] == "COMPATIBLE"
    assert result["parity"] is False
    assert result["activation_authority"] is False
    assert result["trading_effect"] == "NONE"
    with pytest.raises(RuntimeError, match="ATOMIC_READ_ONLY"):
        compare_r06_checkpoint(
            DB(read_only=False), bundle=bundle(), loaded_release_commit=ENTRY,
            directed=selection(), legacy_reader=legacy_reader, legacy_blocked=LegacyBlocked,
        )

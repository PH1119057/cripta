"""Read-only lifecycle health shadow preserves the exact installed predicates."""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bybit_workbench.component_compatibility_registry import ComponentRelease
from bybit_workbench.p90_component_contracts import EXIT_STATUS, OBSERVER_STATUS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_health_shadow as health  # noqa: E402

NOW = datetime(2026, 12, 9, tzinfo=UTC)
COHORT = "a"*40
CONSUMER = ComponentRelease("LIFECYCLE_SUPERVISOR", "supervisor", COHORT, "a"*64, "b"*64)
OBSERVER = ComponentRelease("ENTRY_OBSERVER", "observer", "c"*40, "c"*64, "b"*64)
EXIT = ComponentRelease("EXIT", "exit", "d"*40, "d"*64, "b"*64)


def fixture():
    raw = (Path(__file__).resolve().parents[1]
           / "operations/monitoring/lifecycle_supervisor_runtime.py").read_bytes()
    provider = {"ENTRY_OBSERVER": OBSERVER, "EXIT": EXIT}
    resolutions = []
    for lane, release, spec in (("observer-status", OBSERVER, OBSERVER_STATUS),
                                ("exit-status", EXIT, EXIT_STATUS)):
        resolutions.append({
            "requirement": asdict(spec.requires(CONSUMER, lane, release.component_id)),
            "state": "COMPATIBLE", "reason": "CONTRACT_MATCH", "provider": asdict(release),
            "provider_contract": asdict(spec.provides(release)),
        })
    receipt = health._canonical({
        "schema": 1, "generation_id": "shadow", "release": asdict(CONSUMER),
        "resolutions": resolutions,
    })
    snapshots = {
        health._OBSERVER_PATH: health._canonical({
            "updated_at": NOW.isoformat(), "state": "R06_PG_NO_ORDER_SOURCE_ONLY",
            "reason": "SOURCE_ONLY", "observer_ready": True, "trading_effect": "NONE",
            "sensor_status": {"financial_ready": False}, "source_commit": OBSERVER.source_commit,
        }),
        health._EXIT_PATH: health._canonical({
            "observed_at": NOW.isoformat(), "service": "p90_r06_exit_owner",
            "state": "P90_R06_EXIT_OWNER_READY_FLAT", "release_commit": COHORT,
            "p90_r06_exit_owner": "ENABLED", "generic_consumer": "DISABLED", "error": None,
        }),
    }
    return dict(consumer=CONSUMER, providers=provider, receipt=receipt,
                legacy_cohort=COHORT, verified_exit_cohort=COHORT,
                installed_reader=raw, reviewed_reader=raw, snapshots=snapshots, observed_at=NOW)


def test_exact_health_shadow_preserves_source_only_and_distinct_exit_cohort():
    rows = health.attest_lifecycle_owner_health(**fixture())
    assert len(rows) == 2
    observer, exit_row = rows
    assert observer["legacy_ready"] is False and observer["directed_ready"] is True
    assert exit_row["legacy_ready"] is True and exit_row["directed_ready"] is True
    assert exit_row["verified_status_commit"] == COHORT != EXIT.source_commit
    assert all(row["activation_authority"] is False for row in rows)


@pytest.mark.parametrize(("path", "change", "code"), [
    (health._OBSERVER_PATH, {"source_commit": "0"*40}, "SOURCE_ONLY"),
    (health._OBSERVER_PATH, {"sensor_status": {"financial_ready": True}}, "SOURCE_ONLY"),
    (health._OBSERVER_PATH, {"updated_at": (NOW-timedelta(seconds=16)).isoformat()}, "NOT_READY"),
    (health._OBSERVER_PATH, {"observer_ready": False}, "NOT_READY"),
    (health._EXIT_PATH, {"release_commit": EXIT.source_commit}, "LEGACY_BINDING"),
    (health._EXIT_PATH, {"observed_at": (NOW-timedelta(seconds=6)).isoformat()}, "LEGACY_BINDING"),
    (health._EXIT_PATH, {"error": "blocked"}, "LEGACY_BINDING"),
])
def test_shadow_rejects_stale_wrong_identity_and_financial_status(path, change, code):
    kwargs = fixture()
    snapshots = kwargs["snapshots"]
    snapshots[path] = health._canonical({**json.loads(snapshots[path]), **change})
    with pytest.raises(health.HealthShadowBlocked, match=code):
        health.attest_lifecycle_owner_health(**kwargs)


def test_shadow_rejects_unreviewed_reader_and_wrong_provider():
    kwargs = fixture()
    altered = kwargs["installed_reader"] + b"\n"
    with pytest.raises(health.HealthShadowBlocked, match="READER_IDENTITY"):
        health.attest_lifecycle_owner_health(
            **{**kwargs, "installed_reader": altered, "reviewed_reader": altered},
        )
    providers = {**kwargs["providers"], "EXIT": replace(EXIT, source_commit="f"*40)}
    with pytest.raises(health.HealthShadowBlocked, match="PROVIDER_SELECTION"):
        health.attest_lifecycle_owner_health(**{**kwargs, "providers": providers})
    with pytest.raises(health.HealthShadowBlocked, match="LEGACY_BINDING"):
        health.attest_lifecycle_owner_health(**{**kwargs, "verified_exit_cohort": "0"*40})


def test_initial_graph_admits_only_exact_health_disposition(tmp_path):
    import os

    import component_registry_backfill as backfill
    from component_registry_receipts import ReceiptDirectory
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection

    members = tuple(
        backfill.PhysicalMember(
            r.component_id, r.source_commit, r.artifact_digest, r.dependency_closure_digest,
            NOW, "e"*64, (backfill.ProcessIdentity(r.component_id, i+100, "1000"),),
        )
        for i, r in enumerate((CONSUMER, OBSERVER, EXIT))
    )
    releases = {m.component: m.release() for m in members}
    consumer = releases["LIFECYCLE_SUPERVISOR"]
    providers = {name: releases[name] for name in ("ENTRY_OBSERVER", "EXIT")}
    specs = (("observer-status", OBSERVER_STATUS, "ENTRY_OBSERVER"),
             ("exit-status", EXIT_STATUS, "EXIT"))
    provided = tuple(spec.provides(providers[name]) for _, spec, name in specs)
    required = tuple(spec.requires(consumer, lane, name) for lane, spec, name in specs)
    g = "health-initial"
    plan = build_plan(
        generation_id=g, previous_generation=None,
        selected=tuple(ActiveSelection(g, r, g, r) for r in releases.values()),
        provided=provided, required=required,
        installed_at={m.component: m.accepted_at for m in members},
    )
    rows = health.attest_lifecycle_owner_health(**{
        **fixture(), "consumer": consumer, "providers": providers,
        "receipt": dict(plan.receipts)[consumer.component_id],
    })
    lanes = frozenset((consumer.component_id, lane) for lane, _, _ in specs)
    legacy = {(consumer.component_id, "observer-status"): "BLOCKED_INPUT_CONTRACT",
              (consumer.component_id, "exit-status"): "COMPATIBLE"}
    kwargs = dict(generation_id=g, inventory=members, provided=provided,
                  required=required, reviewed_lanes=lanes, legacy=legacy)
    with pytest.raises(backfill.BackfillBlocked, match="HEALTH_SHADOW_COVERAGE"):
        backfill.build_initial_plan(**kwargs)
    assert backfill.build_initial_plan(**kwargs, health_shadow=rows) == plan
    for field, value in (
        ("generation_id", "other"), ("receipt_sha256", "0"*64),
        ("reader_sha256", "0"*64), ("provider_release", asdict(consumer)),
        ("legacy_detail", "OTHER"), ("legacy_ready", True),
        ("status_observed_at", (NOW-timedelta(seconds=16)).isoformat()),
        ("verified_status_commit", COHORT), ("activation_authority", True),
    ):
        with pytest.raises(backfill.BackfillBlocked, match="HEALTH_SHADOW"):
            backfill.build_initial_plan(
                **kwargs, health_shadow=({**rows[0], field: value}, rows[1]),
            )
    for bad in (rows[:1], rows + (rows[0],),
                (rows[0], {**rows[1], "verified_status_commit": EXIT.source_commit}),
                (rows[0], {**rows[1], "legacy_ready": False}),
                (rows[0], {**rows[1], "status_observed_at":
                           (NOW-timedelta(seconds=6)).isoformat()})):
        with pytest.raises(backfill.BackfillBlocked, match="HEALTH_SHADOW"):
            backfill.build_initial_plan(**kwargs, health_shadow=bad)
    store = ReceiptDirectory(tmp_path, owner_uid=os.geteuid())
    key = store.record_initial_shadow(
        plan.index, inventory_sha256=backfill.inventory_digest(members),
        physical_inventory=backfill.inventory_snapshot(members),
        legacy=tuple((c, lane, legacy[(c, lane)]) for c, lane in sorted(lanes)),
        r06_equality=(), health_shadow=rows,
    )
    raw = (tmp_path / ("initial-shadow-" + key + ".json")).read_bytes()
    assert backfill.digest(raw) == key
    assert json.loads(raw)["health_shadow"] == list(rows)
    assert store.pending() is None and store.active() is None

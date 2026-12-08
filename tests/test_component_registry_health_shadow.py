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

"""Synthetic regression of the retained Observer's signed stability controller."""

from __future__ import annotations

import importlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
rail = importlib.import_module("observer_signed_stability_865")

IDENTITY = {"pid": 17, "start_ticks": 123, "commit": "candidate"}
BASE = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def fixture(t):
    at = BASE + timedelta(seconds=t)
    proof = dict(state="FLAT", positions=0, orders=0, commands=0, observed_at=at.isoformat())
    return dict(
        identity=dict(IDENTITY),
        owner_count=1,
        owners=[dict(IDENTITY)],
        financial=dict.fromkeys(
            ("mainnet", "permissions", "arms", "account_arms", "queued", "running"), 0
        ),
        observer_ready=True,
        signed={"MAIN": proof, "SUB": dict(proof)},
    )


def blocked():
    return dict(
        state="UNVERIFIED",
        positions=None,
        orders=None,
        commands=None,
        error_type=rail.TRANSIENT_TYPE,
        error_code=rail.TRANSIENT_CODE,
    )


def observe(window, t, *, sample=None, progress=True, boundaries=None):
    at = BASE + timedelta(seconds=t)
    bounds = {
        tf: (
            at.replace(second=0, microsecond=0) - timedelta(minutes=at.minute % int(tf))
        ).isoformat()
        for tf in ("5", "15")
    }
    return window.observe(
        fixture(t) if sample is None else sample,
        monotonic_at=t,
        observed_at=at,
        closed_boundaries=bounds if boundaries is None else boundaries,
        progressed=progress,
    )


def test_normal_acceptance_needs_1800_seconds_and_new_boundaries():
    w = rail.SignedStabilityWindow(0, IDENTITY)
    for t in range(0, 1800, 10):
        assert observe(w, t) == "STABILITY_READY"
    assert observe(w, 1800) == "STABILITY_ACCEPTED"
    assert w.receipt()["stability_seconds"] == 1800
    assert len(w.receipt()["boundaries"]["5"]) == 7
    assert len(w.receipt()["boundaries"]["15"]) == 3


def test_transient_refusal_requires_full_new_contiguous_window():
    w = rail.SignedStabilityWindow(0, IDENTITY)
    for t in range(0, 600, 10):
        observe(w, t)
    d = fixture(600)
    d["signed"]["MAIN"] = blocked()
    assert observe(w, 600, sample=d) == "WAIT_SIGNED_RECONCILIATION"
    assert w.window_started is None and w.samples == 0 and not w.boundaries["5"]
    d = fixture(630)
    d["signed"]["SUB"] = blocked()
    assert observe(w, 630, sample=d) == "WAIT_SIGNED_RECONCILIATION"
    d = fixture(650)
    d["signed"]["SUB"] = blocked()
    assert observe(w, 650, sample=d) == "WAIT_SIGNED_RECONCILIATION"
    assert observe(w, 660) == "STABILITY_READY"
    for t in range(670, 2460, 10):
        assert observe(w, t) == "STABILITY_READY"
    assert observe(w, 2460) == "STABILITY_ACCEPTED"
    assert w.receipt()["stability_seconds"] == 1800
    assert w.receipt()["signed_interruptions"] == 1
    assert min(w.receipt()["boundaries"]["5"]) >= (BASE + timedelta(minutes=10)).isoformat()


@pytest.mark.parametrize("at", [90, 91])
def test_expired_wait_never_accepts_even_if_fresh_proof_returns(at):
    w = rail.SignedStabilityWindow(0, IDENTITY)
    d = fixture(0)
    d["signed"]["MAIN"] = blocked()
    observe(w, 0, sample=d)
    for t in (30, 60):
        current = fixture(t)
        current["signed"]["MAIN"] = blocked()
        observe(w, t, sample=current)
    with pytest.raises(rail.SignedStabilityBlocked, match="WAIT_EXPIRED"):
        observe(w, at)


@pytest.mark.parametrize(
    "kind",
    [
        "unknown",
        "ws",
        "eof",
        "nonzero",
        "stale",
        "badtype",
        "wrongshape",
        "source_process",
        "owner",
        "financial",
        "progress",
        "boundary",
    ],
)
def test_one_transient_cannot_hide_other_unsafe_state(kind):
    w = rail.SignedStabilityWindow(0, IDENTITY)
    d = fixture(0)
    d["signed"]["MAIN"] = blocked()
    p = d["signed"]["SUB"]
    bounds = None
    progress = True
    if kind == "unknown":
        p.update(blocked(), error_code="UNKNOWN")
        p.pop("observed_at")
    elif kind == "ws":
        d["signed"]["MAIN"]["error_code"] = "P90_REAL_FLAT_PRIVATE_WS_UNVERIFIED"
    elif kind == "eof":
        d["signed"]["MAIN"]["error_code"] = "P90_PRIVATE_IPC_INCOMPLETE_FRAME"
    elif kind == "nonzero":
        p["orders"] = 1
    elif kind == "stale":
        p["observed_at"] = (BASE - timedelta(seconds=16)).isoformat()
    elif kind == "badtype":
        p["positions"] = False
    elif kind == "wrongshape":
        p["extra"] = "unknown"
    elif kind == "source_process":
        d["identity"]["pid"] = 19
    elif kind == "owner":
        d["owners"] = []
    elif kind == "financial":
        d["financial"]["permissions"] = 1
    elif kind == "progress":
        progress = False
    elif kind == "boundary":
        bounds = {"5": BASE.isoformat(), "15": (BASE + timedelta(minutes=15)).isoformat()}
    with pytest.raises(rail.SignedStabilityBlocked):
        observe(w, 0, sample=d, progress=progress, boundaries=bounds)


def test_absolute_budget_cannot_be_extended_by_repeated_transient():
    w = rail.SignedStabilityWindow(0, IDENTITY)
    for t in range(0, 3300, 20):
        d = fixture(t)
        if t % 100 == 0:
            d["signed"]["MAIN"] = blocked()
        observe(w, t, sample=d)
    with pytest.raises(rail.SignedStabilityBlocked, match="ABSOLUTE_TIMEOUT"):
        observe(w, 3300)


def test_recovery_must_observe_ready_before_starting_new_window():
    w = rail.SignedStabilityWindow(0, IDENTITY)
    d = fixture(0)
    d["signed"]["MAIN"] = blocked()
    observe(w, 0, sample=d)
    d = fixture(10)
    d["observer_ready"] = False
    assert observe(w, 10, sample=d) == "WAIT_OBSERVER_READY"
    assert w.window_started is None
    assert observe(w, 20) == "STABILITY_READY"
    assert w.window_started == 20
    with pytest.raises(rail.SignedStabilityBlocked, match="NOT_ACCEPTED"):
        w.receipt()


def test_unobserved_gap_is_not_continuous_stability():
    w = rail.SignedStabilityWindow(0, IDENTITY)
    observe(w, 0)
    with pytest.raises(rail.SignedStabilityBlocked, match="SAMPLE_GAP_UNVERIFIED"):
        observe(w, 46)


def recovery(t):
    return {
        "state": "SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY",
        "observed_at": (BASE + timedelta(seconds=t)).isoformat(),
        "account_position_counts": {"MAIN": 0, "SUB": 0},
        "account_position_identity_and_protection_sha256": {"MAIN": "a" * 64, "SUB": "b" * 64},
        "immutable_exit_plan_lineage_checked": True,
        "release_authorized": False,
        "rollback_ready": False,
        "runtime_behavior_verified": False,
        "financial_mutation_authorized": False,
    }


def test_recovery_comparison_refreshes_over_entire_30_minute_window():
    rolling = rail.RollingSignedRecovery(recovery(0), observed_at=BASE)
    for t in range(180, 1801, 180):
        rolling.refresh(recovery(t), observed_at=BASE + timedelta(seconds=t))
    receipt = rolling.receipt()
    assert receipt["refreshes"] == 10
    assert receipt["max_refresh_gap_seconds"] == 180
    assert receipt["final_observed_at"] == (BASE + timedelta(seconds=1800)).isoformat()


def test_rolling_recovery_rejects_gap_replay_and_original_identity_drift():
    for t in (0, 181):
        rolling = rail.RollingSignedRecovery(recovery(0), observed_at=BASE)
        with pytest.raises(rail.SignedStabilityBlocked, match="RECOVERY_REFRESH_GAP_OR_REPLAY"):
            rolling.refresh(recovery(t), observed_at=BASE + timedelta(seconds=t))
    rolling = rail.RollingSignedRecovery(recovery(0), observed_at=BASE)
    changed = recovery(30)
    changed["account_position_identity_and_protection_sha256"]["MAIN"] = "c" * 64
    with pytest.raises(ValueError, match="RECOVERY_POSITION_OR_EXCHANGE_PROTECTION_DRIFT"):
        rolling.refresh(changed, observed_at=BASE + timedelta(seconds=30))
    with pytest.raises(rail.SignedStabilityBlocked, match="RECOVERY_REFRESH_GAP_EXPIRED"):
        rolling.require_coverage(observed_at=BASE + timedelta(seconds=181))


def test_reviewed_release_timing_profiles_preserve_required_windows():
    import json

    path = Path(__file__).resolve().parents[1] / "operations/infrastructure"
    raw = (path / "component_release_timing.json").read_bytes()
    private = rail.parse_release_timing(raw, "PRIVATE_RUNTIME")
    observer = rail.parse_release_timing(raw, "ENTRY_OBSERVER")
    assert private == rail.ReleaseTiming()
    assert observer == rail.ReleaseTiming(startup_seconds=660)
    for field, value in (("stability_seconds", 1799), ("sample_seconds", True),
                         ("max_sample_gap_seconds", 46), ("transient_seconds", 91),
                         ("total_seconds", 3301)):
        bad = json.loads(raw)
        bad["profiles"]["PRIVATE_RUNTIME"][field] = value
        with pytest.raises(ValueError, match="COMPONENT_RELEASE_TIMING_INVALID"):
            rail.parse_release_timing(json.dumps(bad).encode(), "PRIVATE_RUNTIME")

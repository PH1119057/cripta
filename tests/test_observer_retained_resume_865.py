"""Integration tests for retained epoch and signed stability; no live ports."""

from __future__ import annotations

import copy
import importlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
resume = importlib.import_module("observer_retained_resume_865")
gap = importlib.import_module("observer_gap_acceptance_865")
signed = importlib.import_module("observer_signed_stability_865")
BASE = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
SESSION = "new"
IDENTITY = {"pid": 17, "start_ticks": 123, "commit": resume.PAYLOAD}


def initial():
    prior, rows, transitions = [], [], []
    fence = (BASE - timedelta(minutes=5)).isoformat()
    cutover = BASE - timedelta(minutes=6)
    for scope in sorted(gap.SCOPES):
        p = dict(
            strategy_id=scope,
            strategy_version="v",
            entry_plan_fingerprint="e",
            exit_plan_fingerprint="x",
            source_session_id="old",
            source_state="GAP",
            ended_at=(BASE - timedelta(minutes=7)).isoformat(),
            producer_release_commit=resume.PRODUCER,
            consumer_release_commit=resume.PREVIOUS,
            frame_number=383707,
            frame_index=3,
            last_exec_id="old",
            bootstrap_publication_id=100,
            last_publication_id=200,
            causal_state_sha256="old",
        )
        prior.append(p)
        r = {
            k: p[k]
            for k in (
                "strategy_id",
                "strategy_version",
                "entry_plan_fingerprint",
                "exit_plan_fingerprint",
            )
        }
        r.update(
            source_session_id=SESSION,
            producer_release_commit=resume.PRODUCER,
            consumer_release_commit=resume.PAYLOAD,
            bootstrap_publication_id=300,
            last_publication_id=400,
            bootstrap_source_at=fence,
            checked_at=BASE.isoformat(),
            frame_number=10,
            frame_index=0,
            last_exec_id="new",
            causal_state_sha256="new",
        )
        rows.append(r)
        transitions.append(
            dict(
                strategy_id=scope,
                strategy_version="v",
                previous_source_session_id="old",
                source_session_id=SESSION,
                previous_consumer_release=resume.PREVIOUS,
                consumer_release_commit=resume.PAYLOAD,
                previous_frame_number=383707,
                previous_frame_index=3,
                previous_last_exec_id="old",
                previous_bootstrap_publication_id=100,
                previous_last_publication_id=200,
                previous_causal_state_sha256="old",
                bootstrap_publication_id=300,
                bootstrap_source_at=fence,
                recorded_at=fence,
                transition_kind="NO_ORDER_FRESH_EPOCH_AFTER_GAP",
            )
        )
    d = dict(
        source=[SESSION, resume.PRODUCER, "ACTIVE"],
        prior=prior,
        rows=rows,
        transitions=transitions,
        history=dict(checkpoints="a", transitions="b", bridges="c"),
        counts=dict.fromkeys(gap.COUNTS, 12),
        financial=dict.fromkeys(gap.FINANCIAL, 0),
        owner_count=0,
        observer_locks=0,
        registrations=[[resume.PREVIOUS, resume.DIGEST, "a"], [resume.PAYLOAD, resume.DIGEST, "b"]],
    )
    e = resume.RetainedEvidence(SESSION, cutover, d["history"], rows, transitions, d["counts"])
    return d, e


def recovery(at):
    return {
        "state": "SIGNED_EXIT_POSITION_SNAPSHOT_READ_ONLY",
        "observed_at": at.isoformat(),
        "account_position_counts": {"MAIN": 0, "SUB": 0},
        "account_position_identity_and_protection_sha256": {"MAIN": "a" * 64, "SUB": "b" * 64},
        "immutable_exit_plan_lineage_checked": True,
        "release_authorized": False,
        "rollback_ready": False,
        "runtime_behavior_verified": False,
        "financial_mutation_authorized": False,
    }


def acceptance(d, e):
    at = BASE - timedelta(seconds=1)
    return resume.RetainedResumeAcceptance(
        d, e, IDENTITY, 0, initial_recovery=recovery(at), initial_observed_at=at
    )


def sample(d, t, *, blocked=False):
    db = copy.deepcopy(d)
    at = BASE + timedelta(seconds=t)
    db["owner_count"] = db["observer_locks"] = 1
    db["boundaries"] = {
        tf: (
            at.replace(second=0, microsecond=0) - timedelta(minutes=at.minute % int(tf))
        ).isoformat()
        for tf in ("5", "15")
    }
    for r in db["rows"]:
        r.update(last_publication_id=401 + t, checked_at=at.isoformat())
    proof = dict(state="FLAT", positions=0, orders=0, commands=0, observed_at=at.isoformat())
    s = dict(
        identity=dict(IDENTITY),
        owner_count=1,
        owners=[dict(IDENTITY)],
        financial=db["financial"],
        financial_counts=db["counts"],
        observer_ready=True,
        signed={"MAIN": dict(proof), "SUB": dict(proof)},
        recovery_snapshot=recovery(at),
    )
    if blocked:
        s.pop("recovery_snapshot")
        s["signed"]["MAIN"] = dict(
            state="UNVERIFIED",
            positions=None,
            orders=None,
            commands=None,
            error_type=signed.TRANSIENT_TYPE,
            error_code=signed.TRANSIENT_CODE,
        )
    return s, db, at


def observe(c, d, t, *, blocked=False):
    s, db, at = sample(d, t, blocked=blocked)
    return c.observe(s, db, monotonic_at=t, observed_at=at)


def test_retained_resume_validates_every_sample_and_resets_signed_window():
    d, e = initial()
    c = acceptance(d, e)
    for t in range(0, 300, 10):
        observe(c, d, t)
    assert observe(c, d, 300, blocked=True) == "WAIT_SIGNED_RECONCILIATION"
    assert observe(c, d, 330) == "STABILITY_READY"
    for t in range(340, 2130, 10):
        assert observe(c, d, t) == "STABILITY_READY"
    assert observe(c, d, 2130) == "STABILITY_ACCEPTED"
    receipt = c.receipt()
    assert receipt["stability_seconds"] == 1800
    assert receipt["registration"] == "RETAINED_UNCHANGED"
    assert receipt["retained_checkpoints"] == d["rows"]
    assert receipt["transitions"] == d["transitions"]
    assert receipt["signed_recovery"]["max_refresh_gap_seconds"] == 40
    assert receipt["signed_recovery"]["refreshes"] > 180


@pytest.mark.parametrize(
    "field", ["rows", "transitions", "history", "registrations", "counts", "source"]
)
def test_prestart_refuses_changed_retained_baseline(field):
    d, e = initial()
    bad = copy.deepcopy(d)
    if field == "rows":
        bad["rows"].pop()
    elif field == "transitions":
        bad["transitions"].pop()
    elif field == "history":
        bad["history"]["bridges"] = "changed"
    elif field == "registrations":
        bad["registrations"].pop()
    elif field == "counts":
        bad["counts"][gap.COUNTS[0]] += 1
    elif field == "source":
        bad["source"][0] = "foreign"
    with pytest.raises(gap.GapEvidenceBlocked):
        resume.validate_retained(bad, e)


def test_signed_wait_cannot_hide_checkpoint_or_registration_drift():
    d, e = initial()
    c = acceptance(d, e)
    observe(c, d, 0)
    s, db, at = sample(d, 10, blocked=True)
    db["rows"][0]["last_publication_id"] = 399
    with pytest.raises(gap.GapEvidenceBlocked, match="CURRENT_CURSOR_REGRESSION"):
        c.observe(s, db, monotonic_at=10, observed_at=at)
    with pytest.raises(gap.GapEvidenceBlocked, match="RETAINED_TERMINAL"):
        observe(c, d, 20)
    c = acceptance(d, e)
    observe(c, d, 0)
    s, db, at = sample(d, 20, blocked=True)
    db["registrations"].pop()
    with pytest.raises(gap.GapEvidenceBlocked, match="REGISTRATION_DRIFT"):
        c.observe(s, db, monotonic_at=20, observed_at=at)


def test_rejects_unverified_journal():
    with pytest.raises(gap.GapEvidenceBlocked, match="JOURNAL_HASH_DRIFT"):
        resume.journal_evidence(b"fake")


def test_no_acceptance_receipt_after_postwindow_cursor_failure():
    d, e = initial()
    c = acceptance(d, e)
    for t in range(0, 1801, 10):
        s, db, at = sample(d, t)
        for r in db["rows"]:
            r["last_publication_id"] = 401
        if t < 1800:
            c.observe(s, db, monotonic_at=t, observed_at=at)
        else:
            with pytest.raises(gap.GapEvidenceBlocked, match="WINDOW_CHECKPOINTS_DID_NOT_PROGRESS"):
                c.observe(s, db, monotonic_at=t, observed_at=at)
    with pytest.raises(gap.GapEvidenceBlocked, match="RETAINED_NOT_ACCEPTED"):
        c.receipt()


@pytest.mark.parametrize("bad", ["missing", "identity", "stale", "replay"])
def test_retained_acceptance_requires_rolling_recovery_evidence(bad):
    d, e = initial()
    c = acceptance(d, e)
    observe(c, d, 0)
    s, db, at = sample(d, 10)
    if bad == "missing":
        s.pop("recovery_snapshot")
    elif bad == "identity":
        s["recovery_snapshot"]["account_position_identity_and_protection_sha256"]["SUB"] = "c" * 64
    elif bad == "stale":
        s["recovery_snapshot"]["observed_at"] = (at - timedelta(seconds=16)).isoformat()
    else:
        s["recovery_snapshot"]["observed_at"] = BASE.isoformat()
    with pytest.raises((signed.SignedStabilityBlocked, ValueError)):
        c.observe(s, db, monotonic_at=10, observed_at=at)
    with pytest.raises(gap.GapEvidenceBlocked, match="RETAINED_TERMINAL"):
        observe(c, d, 20)


def test_executable_retained_acceptance_uses_both_collectors_and_no_registration():
    d, e = initial()
    cursor = [0.0]
    records = []
    calls = []

    def structural():
        calls.append("structural")
        s, db, _at = sample(d, int(cursor[0]))
        s.pop("signed")
        s.pop("recovery_snapshot")
        return s, db

    def signed_read():
        calls.append("signed")
        s, db, at = sample(d, int(cursor[0]), blocked=cursor[0] == 100)
        return {
            "signed": s["signed"], "recovery_snapshot": s.get("recovery_snapshot"),
            "financial": db["financial"], "observed_at": at.isoformat(),
        }

    at = BASE - timedelta(seconds=1)
    baseline = recovery(at)
    proof = dict(state="FLAT", positions=0, orders=0, commands=0, observed_at=at.isoformat())
    result = resume.run_retained_acceptance(
        d, e, IDENTITY,
        {"signed": {"MAIN": dict(proof), "SUB": dict(proof)}, "recovery_snapshot": baseline,
         "financial": d["financial"], "observed_at": at.isoformat()},
        collect=structural, collect_signed=signed_read, monotonic=lambda: cursor[0],
        sleep=lambda seconds: cursor.__setitem__(0, cursor[0] + seconds),
        record=lambda phase, receipt: records.append((phase, receipt)),
    )
    assert result["stability_seconds"] == 1800
    assert result["signed_interruptions"] == 1
    assert result["registration"] == "RETAINED_UNCHANGED"
    assert calls[::2] == ["structural"] * (len(calls) // 2)
    assert calls[1::2] == ["signed"] * (len(calls) // 2)
    assert records[-1][0] == "RETAINED_STABILITY_ACCEPTED"
    assert cursor[0] == 1905.0


def test_verified_stopped_rollback_preserves_advanced_rows(monkeypatch):
    adapter = importlib.import_module("component_release_observer")
    from types import SimpleNamespace

    monkeypatch.setattr(adapter, "datetime", SimpleNamespace(now=lambda tz: BASE))
    d, e = initial()
    d["boundaries"] = {"5": BASE.isoformat(), "15": BASE.isoformat()}
    current = copy.deepcopy(d)
    for row in current["rows"]:
        row["last_publication_id"] += 1
        row["frame_number"] += 1
    adapter._reconcile_advanced_checkpoint(d, current, e)
    advanced = adapter.replace(e, rows=current["rows"])
    resume.validate_retained(current, advanced)
    assert e.rows != advanced.rows
    bad = copy.deepcopy(current)
    bad["rows"][0]["last_publication_id"] = 399
    with pytest.raises(gap.GapEvidenceBlocked, match="CURRENT_CURSOR_REGRESSION"):
        adapter._reconcile_advanced_checkpoint(d, bad, e)
    bad = copy.deepcopy(current)
    bad["registrations"].pop()
    with pytest.raises(RuntimeError, match="ADVANCED_CHECKPOINT_OTHER_DRIFT"):
        adapter._reconcile_advanced_checkpoint(d, bad, e)
    bad = copy.deepcopy(current)
    bad["owner_count"] = 1
    with pytest.raises(RuntimeError, match="ADVANCED_CHECKPOINT_OTHER_DRIFT"):
        adapter._reconcile_advanced_checkpoint(d, bad, e)


def test_successor_adoption_preserves_original_epoch_and_history():
    adapter = importlib.import_module("component_release_observer")
    before, evidence = initial()
    target = "f" * 40
    before["bridge_rows"] = [{"consumer_release_commit": resume.PREVIOUS}]
    after = copy.deepcopy(before)
    for row in after["rows"]:
        row["consumer_release_commit"] = target
    after["registrations"].append([target, resume.DIGEST, "new"])
    after["history"]["bridges"] = "new"
    for row in before["rows"]:
        after["bridge_rows"].append({
            **row, "consumer_release_commit": target,
            "previous_release": resume.PAYLOAD, "bridged_at": BASE.isoformat(),
        })
    adapter._validate_successor_adoption(before, after, resume.PAYLOAD, target)
    adopted = adapter.replace(evidence, payload=target, rows=after["rows"],
                              history=after["history"])
    resume.validate_retained(after, adopted)
    for field in ("rows", "registrations", "bridge_rows", "transitions", "counts"):
        bad = copy.deepcopy(after)
        if field == "rows":
            bad[field][0]["frame_number"] -= 1
        elif field == "registrations":
            bad[field][0][2] = "modified"
        elif field == "bridge_rows":
            bad[field].pop()
        elif field == "transitions":
            bad[field][0]["consumer_release_commit"] = target
        else:
            bad[field][gap.COUNTS[0]] += 1
        with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR"):
            adapter._validate_successor_adoption(before, bad, resume.PAYLOAD, target)

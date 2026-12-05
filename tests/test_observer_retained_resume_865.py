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


@pytest.fixture
def adopted_rollback(tmp_path, monkeypatch):
    import json

    adapter = importlib.import_module("component_release_observer")
    monkeypatch.setattr(adapter, "_protected", lambda *args, **kwargs: None)
    before, evidence = initial()
    target = "f" * 40
    before["bridge_rows"] = [{"consumer_release_commit": resume.PREVIOUS}]
    before["boundaries"] = {"5": BASE.isoformat(), "15": BASE.isoformat()}
    before["owner_pids"] = []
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
    current = copy.deepcopy(after)
    for row in current["rows"]:
        row["last_publication_id"] += 10
        row["frame_number"] += 10
        row["last_exec_id"] = "advanced"
    plan = {"payload": target, "baseline": resume.PAYLOAD,
            "retained_journal_sha256": resume.JOURNAL_SHA256}
    request, original, main = "a" * 64, "b" * 40, "c" * 40
    old, new, neighbors = b"old", b"new", {"units": {}, "global": "same"}
    sha = adapter._hash(adapter._json(after))
    phases = [
        "ADMISSION", "SUCCESSOR_ADOPTION_INTENT", "SUCCESSOR_ADOPTED",
        "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT",
        "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
        "DEPLOY_SIGNED_VERIFIED", "COMPONENT_RUNTIME_ACCEPTANCE_PENDING",
        "OBSERVER_STARTUP_SAMPLE", "RETAINED_STABILITY_SAMPLE",
        "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_CRIPTA_READ_UNVERIFIED",
        "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
        "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT", "ROLLBACK_IDENTITY_VERIFIED",
        "ROLLBACK_SIGNED_VERIFIED", "COMPONENT_ROLLBACK_VERIFIED",
    ]
    events = [{"phase": p} for p in phases]
    events[0].update(main=original, request_sha256=request)
    events[1]["baseline_sha256"] = adapter._hash(adapter._json(before))
    events[2]["adopted_sha256"] = sha
    journal = tmp_path / "journal"

    def write_history():
        journal.write_bytes(b"".join(adapter._json(row) + b"\n" for row in events))

    write_history()
    backup = adapter._observer_backup(tmp_path, request, 1)
    backup.mkdir()
    (backup / "prior.service").write_bytes(old)
    saved = {
        "main": original, "prior_unit_sha256": adapter._hash(old),
        "candidate_unit_sha256": adapter._hash(new),
        "retained_journal_sha256": resume.JOURNAL_SHA256,
        "initial": before, "neighbors": neighbors,
    }
    (backup / "manifest.json").write_text(json.dumps(saved))
    (backup / "adopted.json").write_bytes(adapter._json(after))
    calls = []

    def git_bytes(*args):
        calls.append(args)
        assert args[0] == "merge-base"
        return b""

    args = (plan, journal, tmp_path, request, main, git_bytes, old, new,
            neighbors, current, evidence)
    return adapter, args, before, after, sha, events, write_history, calls


def test_committed_adoption_rollback_retains_exact_registration_and_advanced_rows(adopted_rollback):
    adapter, args, before, after, sha, _, _, calls = adopted_rollback
    original_journal = args[1].read_bytes()
    attempt, original, evidence, receipt = adapter._reconcile_adopted_rollback(*args)
    assert attempt == 2 and original == before and receipt == sha
    assert evidence.payload == args[0]["payload"]
    assert evidence.bootstrap_payload == resume.PAYLOAD
    assert evidence.rows == args[-2]["rows"] != after["rows"]
    resume.validate_retained(args[-2], evidence)
    assert args[1].read_bytes() == original_journal
    assert calls == [("merge-base", "--is-ancestor", "b" * 40, "c" * 40)]


@pytest.mark.parametrize("field", ["registrations", "bridge_rows", "source", "financial", "rows"])
def test_committed_adoption_rollback_rejects_any_non_monotone_state(adopted_rollback, field):
    adapter, args, _, _, _, _, _, _ = adopted_rollback
    bad = copy.deepcopy(args[-2])
    if field in ("registrations", "bridge_rows"):
        bad[field].pop()
    elif field == "source":
        bad[field][0] = "foreign"
    elif field == "financial":
        bad[field]["mainnet"] = 1
    else:
        bad[field][0]["last_publication_id"] = 399
    with pytest.raises(RuntimeError):
        adapter._reconcile_adopted_rollback(*args[:-2], bad, args[-1])


def test_committed_adoption_requires_exact_verified_rollback_and_receipt(adopted_rollback):
    adapter, args, _, _, _, events, write_history, _ = adopted_rollback
    events[-1]["phase"] = "COMPONENT_ROLLBACK_CAUSE:UNKNOWN"
    write_history()
    with pytest.raises(RuntimeError, match="ADOPTED_ROLLBACK_HISTORY"):
        adapter._reconcile_adopted_rollback(*args)
    events[-1]["phase"] = "COMPONENT_ROLLBACK_VERIFIED"
    events[2]["adopted_sha256"] = "1" * 64
    write_history()
    with pytest.raises(RuntimeError, match="ADOPTED_RECEIPT_DRIFT"):
        adapter._reconcile_adopted_rollback(*args)


def test_adopted_resume_reuses_same_payload_and_never_replays_adoption():
    import ast

    adapter = importlib.import_module("component_release_observer")
    tree = ast.parse(Path(adapter.__file__).read_text())
    entry = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name == "run_observer_release")
    branch = next(node for node in entry.body if isinstance(node, ast.If)
                  and ast.unparse(node.test) == "adopted_resume"
                  and isinstance(node.orelse[0] if node.orelse else None, ast.If)
                  and ast.unparse(node.orelse[0].test) == "successor")
    assert "SUCCESSOR_ADOPTION_RETAINED" in ast.unparse(branch.body)
    assert "_adopt_successor_with_retry" not in ast.unparse(branch.body)
    assert "_adopt_successor_with_retry" in ast.unparse(branch.orelse)


@pytest.mark.parametrize("drift", [None, "inventory", "owner", "financial", "cursor"])
def test_retained_no_order_acceptance_does_not_depend_on_signed_collector(drift):
    d, e = initial()
    cursor = [0.0]
    records = []

    def collect():
        s, db, _at = sample(d, int(cursor[0]))
        s.pop("signed")
        s.pop("recovery_snapshot")
        if drift == "owner":
            s["owners"] = []
        elif drift == "financial":
            db["financial"]["mainnet"] = -1
        elif drift == "inventory":
            db["financial"]["queued"] = 1
            db["financial"]["running"] = 2
            db["counts"]["runtime.trade_commands"] += int(cursor[0])
        elif drift == "cursor":
            db["rows"][0]["last_publication_id"] = 399
        return s, db

    def run():
        return resume.run_retained_acceptance(
            d, e, IDENTITY, None,
            collect=collect, collect_signed=None, monotonic=lambda: cursor[0],
            sleep=lambda seconds: cursor.__setitem__(0, cursor[0] + seconds),
            record=lambda phase, fields: records.append((phase, fields)),
            verification_scope="NO_ORDER_RETAINED",
            clock=lambda: BASE + timedelta(seconds=cursor[0]),
        )
    if drift not in (None, "inventory"):
        with pytest.raises(RuntimeError):
            run()
        assert all(phase != "RETAINED_STABILITY_ACCEPTED" for phase, _ in records)
    else:
        result = run()
        assert result["stability_seconds"] == 1800
        assert result["signed_recovery"] is None
        assert result["signed_interruptions"] is None
        assert records[-1][0] == "RETAINED_STABILITY_ACCEPTED"
        assert all("signed" not in fields.get("sample", {}) for _, fields in records)


def test_adopted_same_main_retry_only_after_typed_verified_rollback(adopted_rollback):
    adapter, args, _, _, _, events, write_history, _ = adopted_rollback
    args = (*args[:4], events[0]["main"], *args[5:])
    with pytest.raises(RuntimeError, match="RETRY_REQUIRES_REPAIRED_SOURCE"):
        adapter._reconcile_adopted_rollback(*args)
    failure = next(row for row in events if row["phase"].startswith("COMPONENT_FAILURE_CAUSE:"))
    failure["phase"] = "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_OBSERVER_DB_READ_TIMEOUT"
    for row in events:
        if row["phase"] == "DEPLOY_SIGNED_VERIFIED":
            row["phase"] = "DEPLOY_SCOPE_VERIFIED"
        elif row["phase"] == "ROLLBACK_SIGNED_VERIFIED":
            row["phase"] = "ROLLBACK_SCOPE_VERIFIED"
    write_history()
    assert adapter._reconcile_adopted_rollback(*args)[0] == 2
    events[-1]["phase"] = "COMPONENT_ROLLBACK_CAUSE:UNKNOWN"
    write_history()
    with pytest.raises(RuntimeError, match="RETRY_REQUIRES_REPAIRED_SOURCE"):
        adapter._reconcile_adopted_rollback(*args)


def test_no_order_resume_historical_inventory_can_progress(adopted_rollback):
    adapter, args, _, _, _, _, _, _ = adopted_rollback
    current = copy.deepcopy(args[-2])
    current["financial"]["queued"] = 4
    current["counts"]["strategy_exit.execution_requests"] += 2
    current["counts"]["runtime.trade_commands"] += 3
    result = adapter._reconcile_adopted_rollback(
        *args[:-2], current, args[-1], technical_retained=True,
    )
    assert result[0] == 2
    assert result[2].rows == current["rows"]
    current["rows"][0]["last_publication_id"] = 1
    with pytest.raises(RuntimeError):
        adapter._reconcile_adopted_rollback(
            *args[:-2], current, args[-1], technical_retained=True,
        )



def test_terminal_checkpoint_is_historical_only():
    observer = importlib.import_module("component_release_observer")
    before, evidence = initial()
    before["boundaries"] = {"5": BASE.isoformat(), "15": BASE.isoformat()}
    current = copy.deepcopy(before)
    current["source"][-1] = "GAP"
    observer._reconcile_advanced_checkpoint(
        before, current, evidence, technical_retained=True, terminal_history=True,
    )
    with pytest.raises(RuntimeError, match="OTHER_DRIFT"):
        observer._reconcile_advanced_checkpoint(before, current, evidence, technical_retained=True)
    with pytest.raises(gap.GapEvidenceBlocked, match="SOURCE_IDENTITY_DRIFT"):
        resume.validate_retained(current, evidence, technical_retained=True)
    for mutation in ("owner", "history", "cursor"):
        invalid = copy.deepcopy(current)
        if mutation == "owner":
            invalid["observer_locks"] = invalid["owner_count"] = 1
        elif mutation == "history":
            invalid["history"]["bridges"] = "changed"
        else:
            invalid["rows"][0]["last_publication_id"] -= 1
        with pytest.raises(RuntimeError):
            observer._reconcile_advanced_checkpoint(
                before, invalid, evidence, technical_retained=True, terminal_history=True,
            )



def test_stopped_rollback_history_does_not_require_live_producer():
    observer = importlib.import_module("component_release_observer")
    before, evidence = initial()
    before["boundaries"] = {"5": BASE.isoformat(), "15": BASE.isoformat()}
    previous = copy.deepcopy(before)
    previous["owner_count"] = previous["observer_locks"] = 1
    current = copy.deepcopy(before)
    current["source"][-1] = "GAP"
    observer._verify_stopped_rollback_history(
        before, previous, current, evidence, resume.PRODUCER,
    )
    # The same stopped GAP is not an accepted live sample.
    with pytest.raises(gap.GapEvidenceBlocked, match="SOURCE_IDENTITY_DRIFT"):
        resume.validate_retained(current, evidence, technical_retained=True)
    for mutation in ("owner", "wrong_source", "regressed_cursor", "bridge", "history"):
        invalid = copy.deepcopy(current)
        if mutation == "owner":
            invalid["owner_count"] = invalid["observer_locks"] = 1
        elif mutation == "wrong_source":
            invalid["source"][0] = "another"
        elif mutation == "regressed_cursor":
            invalid["rows"][0]["last_publication_id"] -= 1
        elif mutation == "bridge":
            invalid["bridge_rows"] = ["changed"]
        else:
            invalid["history"]["bridges"] = "changed"
        with pytest.raises(RuntimeError):
            observer._verify_stopped_rollback_history(
                before, previous, invalid, evidence, resume.PRODUCER,
            )

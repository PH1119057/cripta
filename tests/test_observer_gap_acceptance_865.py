"""Fresh GAP acceptance: no production actor, services or private IPC."""

from __future__ import annotations

import copy
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import observer_gap_acceptance_865 as gap

T = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
SESSION, OLD, PROD, PREV, NEW = "new", "old", "producer", "previous", "candidate"


def baseline():
    prior = []
    for scope in sorted(gap.SCOPES):
        prior.append(
            dict(
                strategy_id=scope,
                strategy_version="v",
                entry_plan_fingerprint="e",
                exit_plan_fingerprint="x",
                source_session_id=OLD,
                source_state="GAP",
                ended_at=(T - timedelta(seconds=1)).isoformat(),
                producer_release_commit=PROD,
                consumer_release_commit=PREV,
                frame_number=383707,
                frame_index=3,
                last_exec_id="old-exec",
                bootstrap_publication_id=908633,
                last_publication_id=1086314,
                causal_state_sha256="old-hash",
            )
        )
    return dict(
        source=[SESSION, PROD, "ACTIVE"],
        owner_count=0,
        rows=[],
        transitions=[],
        prior=prior,
        history={"checkpoints": "a", "transitions": "b", "bridges": "c"},
        registrations=[PREV, NEW],
        financial=dict.fromkeys(gap.FINANCIAL, 0),
        counts=dict.fromkeys(gap.COUNTS, 12),
    )


def new_rows(initial):
    result = copy.deepcopy(initial)
    result["owner_count"] = 1
    fence = (T + timedelta(minutes=5)).isoformat()
    for p in initial["prior"]:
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
            producer_release_commit=PROD,
            consumer_release_commit=NEW,
            bootstrap_publication_id=1200000,
            last_publication_id=1200001,
            bootstrap_source_at=fence,
            checked_at=fence,
            frame_number=10,
            frame_index=0,
            last_exec_id="new-exec",
            causal_state_sha256="new-hash",
        )
        tr = dict(
            strategy_id=r["strategy_id"],
            strategy_version=r["strategy_version"],
            previous_source_session_id=OLD,
            source_session_id=SESSION,
            previous_consumer_release=PREV,
            consumer_release_commit=NEW,
            previous_frame_number=p["frame_number"],
            previous_frame_index=p["frame_index"],
            previous_last_exec_id=p["last_exec_id"],
            previous_bootstrap_publication_id=p["bootstrap_publication_id"],
            previous_last_publication_id=p["last_publication_id"],
            previous_causal_state_sha256=p["causal_state_sha256"],
            bootstrap_publication_id=r["bootstrap_publication_id"],
            bootstrap_source_at=fence,
            recorded_at=fence,
            transition_kind="NO_ORDER_FRESH_EPOCH_AFTER_GAP",
        )
        result["rows"].append(r)
        result["transitions"].append(tr)
    return result


def validate_initial(d):
    gap.validate_baseline(d, session=SESSION, producer=PROD, previous_release=PREV)


def sample(d, initial, prev=None, startup=True):
    return gap.validate_sample(
        d,
        initial,
        initial if prev is None else prev,
        session=SESSION,
        producer=PROD,
        payload=NEW,
        cutover=T,
        startup=startup,
    )


def test_empty_fresh_epoch_is_valid_only_during_startup():
    initial = baseline()
    validate_initial(initial)
    assert not sample(initial, initial)
    with pytest.raises(gap.GapEvidenceBlocked):
        sample(initial, initial, startup=False)


def test_new_epoch_can_have_smaller_frame_number_but_must_prove_lineage():
    initial = baseline()
    current = new_rows(initial)
    assert sample(current, initial)
    assert current["rows"][0]["frame_number"] < initial["prior"][0]["frame_number"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_state", "ACTIVE"),
        ("source_session_id", SESSION),
        ("consumer_release_commit", "other"),
        ("ended_at", "not-a-date"),
        ("frame_number", -1),
        ("bootstrap_publication_id", 9999999),
    ],
)
def test_bad_prior_rejected(field, value):
    d = baseline()
    d["prior"][0][field] = value
    with pytest.raises(gap.GapEvidenceBlocked):
        validate_initial(d)


@pytest.mark.parametrize(
    "field,value",
    [
        ("previous_source_session_id", "foreign"),
        ("previous_causal_state_sha256", "tampered"),
        ("previous_frame_number", 2),
        ("transition_kind", "SAME_SESSION"),
        ("previous_last_publication_id", 0),
        ("recorded_at", T.isoformat()),
    ],
)
def test_transition_tamper_rejected(field, value):
    initial = baseline()
    current = new_rows(initial)
    current["transitions"][0][field] = value
    with pytest.raises(gap.GapEvidenceBlocked):
        sample(current, initial)


@pytest.mark.parametrize(
    "change",
    [
        "partial",
        "historical",
        "counts",
        "financial",
        "owner",
        "commit",
        "plan",
        "registration",
        "source",
        "fence",
        "atomic",
    ],
)
def test_preservation_and_bootstrap_gates(change):
    initial = baseline()
    d = new_rows(initial)
    if change == "partial":
        d["rows"].pop()
    elif change == "historical":
        d["history"]["bridges"] = "changed"
    elif change == "counts":
        d["counts"][gap.COUNTS[0]] += 1
    elif change == "financial":
        d["financial"]["arms"] = 1
    elif change == "owner":
        d["owner_count"] = 2
    elif change == "commit":
        d["rows"][0]["consumer_release_commit"] = "foreign"
    elif change == "plan":
        d["rows"][0]["exit_plan_fingerprint"] = "tampered"
    elif change == "registration":
        d["registrations"].pop()
    elif change == "source":
        d["source"][0] = "foreign"
    elif change == "fence":
        d["rows"][0]["bootstrap_source_at"] = T.isoformat()
        d["transitions"][0]["bootstrap_source_at"] = T.isoformat()
    elif change == "atomic":
        d["rows"][0]["bootstrap_publication_id"] -= 1
        d["transitions"][0]["bootstrap_publication_id"] -= 1
    with pytest.raises(gap.GapEvidenceBlocked):
        sample(d, initial)


def test_current_cursor_progress_and_no_reset():
    initial = baseline()
    prev = new_rows(initial)
    d = copy.deepcopy(prev)
    d["rows"][0]["last_publication_id"] += 1
    assert sample(d, initial, prev, startup=False)
    d["rows"][0]["frame_number"] -= 1
    with pytest.raises(gap.GapEvidenceBlocked):
        sample(d, initial, prev, startup=False)
    with pytest.raises(gap.GapEvidenceBlocked):
        sample(initial, initial, prev)


def test_no_fake_progress_at_bootstrap():
    initial = baseline()
    d = new_rows(initial)
    for r in d["rows"]:
        r["last_publication_id"] = r["bootstrap_publication_id"]
    assert not sample(d, initial)


def age_status():
    return dict(
        source_commit=NEW,
        observer_epoch_id=SESSION,
        active_strategies=2,
        symbols=sorted(gap.SYMBOLS),
        trading_effect="NONE",
        observer_ready=False,
        state="R06_PG_NO_ORDER_DEGRADED",
        reason="R06_PUBLICATION_AGE_WAIT",
        updated_at=T.isoformat(),
        sensor_status={
            "financial_ready": False,
            "last_accepted_publication_id": 100,
            "publication_age_wait": {
                "publication_id": 101,
                "source_session_id": SESSION,
                "producer_release_commit": PROD,
                "publication_as_of": (T - timedelta(seconds=6)).isoformat(),
                "observed_at": T.isoformat(),
                "age_seconds": 6,
                "max_age_seconds": 5,
                "wait_elapsed_seconds": 2,
            },
        },
    )


def validate_age(d):
    return gap.publication_age_wait(d, session=SESSION, producer=PROD, payload=NEW, now=T)


def test_typed_age_wait_returns_rejected_pin_not_ready():
    assert validate_age(age_status()) == 101


@pytest.mark.parametrize(
    "field,value",
    [
        ("wait_elapsed_seconds", 30),
        ("wait_elapsed_seconds", float("nan")),
        ("age_seconds", 5),
        ("age_seconds", 7),
        ("max_age_seconds", 6),
        ("source_session_id", "foreign"),
        ("producer_release_commit", "foreign"),
        ("publication_id", 99),
        ("publication_id", True),
    ],
)
def test_age_wait_invalid(field, value):
    d = age_status()
    d["sensor_status"]["publication_age_wait"][field] = value
    with pytest.raises(gap.GapEvidenceBlocked):
        validate_age(d)


def test_contained_rows_preserved_without_active_owner():
    initial = baseline()
    prev = new_rows(initial)
    d = copy.deepcopy(prev)
    d["owner_count"] = 0
    assert gap.validate_sample(
        d,
        initial,
        prev,
        session=SESSION,
        producer=PROD,
        payload=NEW,
        cutover=T,
        startup=True,
        contained=True,
    )
    d["owner_count"] = 1
    with pytest.raises(gap.GapEvidenceBlocked, match="OWNER_COUNT_DRIFT"):
        gap.validate_sample(
            d,
            initial,
            prev,
            session=SESSION,
            producer=PROD,
            payload=NEW,
            cutover=T,
            startup=True,
            contained=True,
        )


@pytest.fixture
def stopped_predecessor():
    initial = baseline()
    initial.update(observer_locks=0, owner_pids=[], bridge_rows=[])
    accepted = new_rows(initial)
    accepted_at = T + timedelta(minutes=36)
    receipt = {
        "state": "OBSERVER_FRESH_GENERATION_PASS",
        "selected_commit": NEW, "loaded_commit": NEW,
        "source_session": SESSION, "producer": PROD,
        "neighbors_unchanged": True, "financial_mutation": False,
        "identity": {"commit": NEW, "pid": 42, "start_ticks": 100},
        "stability_seconds": 1800, "cutover": T.isoformat(),
        "history": copy.deepcopy(initial["history"]),
        "last_checkpoints": copy.deepcopy(accepted["rows"]),
        "transitions": copy.deepcopy(accepted["transitions"]),
    }
    snapshot = copy.deepcopy(accepted)
    snapshot["owner_count"] = 0
    status = {
        "state": "BLOCKED", "observer_ready": False, "source_commit": NEW,
        "observer_epoch_id": SESSION, "trading_effect": "NONE",
        "updated_at": (accepted_at + timedelta(seconds=1)).isoformat(),
    }
    return snapshot, initial, receipt, status, accepted_at


def check_stopped_predecessor(evidence):
    snapshot, initial, receipt, status, accepted_at = evidence
    gap.validate_stopped_predecessor(
        snapshot, initial, receipt, status, session=SESSION, producer=PROD,
        payload=NEW, accepted_at=accepted_at,
    )


def test_stopped_accepted_predecessor_preserves_state(stopped_predecessor):
    before = copy.deepcopy(stopped_predecessor)
    check_stopped_predecessor(stopped_predecessor)
    assert stopped_predecessor == before
    snapshot = stopped_predecessor[0]
    snapshot["rows"][0]["last_publication_id"] += 1
    check_stopped_predecessor(stopped_predecessor)


@pytest.mark.parametrize("fault", [
    "receipt_commit", "receipt_pid", "short_stability", "clock", "stale_status",
    "status_ready", "source", "owner", "lock", "socket", "bridge",
    "history", "cursor", "same_pub_hash", "transition", "missing_scope",
])
def test_stopped_predecessor_refuses_identity_or_lineage_drift(stopped_predecessor, fault):
    snapshot, initial, receipt, status, _ = stopped_predecessor
    if fault == "receipt_commit":
        receipt["loaded_commit"] = "unrelated"
    elif fault == "receipt_pid":
        receipt["identity"]["pid"] = 0
    elif fault == "short_stability":
        receipt["stability_seconds"] = 1799
    elif fault == "clock":
        receipt["cutover"] = (T + timedelta(hours=1)).isoformat()
    elif fault == "stale_status":
        status["updated_at"] = T.isoformat()
    elif fault == "status_ready":
        status["observer_ready"] = True
    elif fault == "source":
        snapshot["source"][0] = "foreign"
    elif fault == "owner":
        snapshot["owner_count"] = 1
    elif fault == "lock":
        snapshot["observer_locks"] = 1
    elif fault == "socket":
        snapshot["owner_pids"] = [42]
    elif fault == "bridge":
        snapshot["bridge_rows"] = ["unexpected"]
    elif fault == "history":
        snapshot["history"]["bridges"] = "changed"
    elif fault == "cursor":
        snapshot["rows"][0]["last_publication_id"] -= 1
    elif fault == "same_pub_hash":
        snapshot["rows"][0]["causal_state_sha256"] = "tampered"
    elif fault == "transition":
        snapshot["transitions"][0]["recorded_at"] = T.isoformat()
    elif fault == "missing_scope":
        snapshot["rows"].pop()
    assert initial["owner_count"] == 0
    with pytest.raises(gap.GapEvidenceBlocked):
        check_stopped_predecessor(stopped_predecessor)

def terminal_seed_status(status):
    status.update({
        "observer_epoch_id": None,
        "reason": "R06_PG_ONLY_BLOCKED:R06ResumeBlocked:R06_GEOMETRY_EXACT_SEED_MISSING",
        "fact_source_id": "ms-bybit-mainnet-public-v1",
        "active_strategies": 0,
        "symbols": sorted(gap.SYMBOLS),
        "native_pg_delivery_scope": "R06_BLOCKED_NO_ORDERS",
    })


def test_stopped_predecessor_accepts_actual_terminal_seed_status(stopped_predecessor):
    terminal_seed_status(stopped_predecessor[3])
    before = copy.deepcopy(stopped_predecessor)
    check_stopped_predecessor(stopped_predecessor)
    assert stopped_predecessor == before
    assert stopped_predecessor[3]["observer_epoch_id"] is None


@pytest.mark.parametrize("field,value", [
    ("observer_epoch_id", "different-session"),
    ("reason", "unrelated"),
    ("reason", None),
    ("fact_source_id", "foreign"),
    ("active_strategies", 1),
    ("active_strategies", False),
    ("symbols", ["LTCUSDT"]),
    ("symbols", [["LTCUSDT"]]),
    ("native_pg_delivery_scope", "unknown"),
    ("observer_ready", True),
    ("trading_effect", "ORDERS"),
    ("source_commit", "wrong"),
    ("updated_at", T.isoformat()),
])
def test_null_epoch_status_requires_exact_terminal_fault(stopped_predecessor, field, value):
    status = stopped_predecessor[3]
    terminal_seed_status(status)
    status[field] = value
    with pytest.raises(gap.GapEvidenceBlocked, match="SUCCESSOR_PREDECESSOR_STATUS"):
        check_stopped_predecessor(stopped_predecessor)


@pytest.mark.parametrize("fault", ["source", "owner", "cursor", "missing_epoch"])
def test_null_epoch_never_replaces_durable_lineage(stopped_predecessor, fault):
    snapshot, _, _, status, _ = stopped_predecessor
    terminal_seed_status(status)
    if fault == "source":
        snapshot["source"][0] = "wrong"
    elif fault == "owner":
        snapshot["owner_count"] = 1
    elif fault == "cursor":
        snapshot["rows"][0]["last_publication_id"] -= 1
    else:
        del status["observer_epoch_id"]
    with pytest.raises(gap.GapEvidenceBlocked):
        check_stopped_predecessor(stopped_predecessor)


def test_stopped_predecessor_accepts_actual_terminal_dispatch_expiry(stopped_predecessor):
    status = stopped_predecessor[3]
    terminal_seed_status(status)
    status["reason"] = ("R06_PG_ONLY_BLOCKED:P90ScopedConsumerBlocked:"
                        "P90_SCOPED_PUBLICATION_STALE_BEFORE_DECISION")
    check_stopped_predecessor(stopped_predecessor)


def test_repeated_retained_successor_keeps_original_bootstrap(stopped_predecessor):
    snapshot, initial, receipt, status, accepted_at = stopped_predecessor
    newer = "f" * 40
    for row in snapshot["rows"]:
        row["consumer_release_commit"] = newer
    receipt.update(
        state="OBSERVER_RETAINED_RESUME_PASS", installed_commit=newer,
        loaded_commit=newer, session=SESSION, original_cutover=T.isoformat(),
        identity={"commit": newer, "pid": 43, "start_ticks": 200},
        last_checkpoints=copy.deepcopy(snapshot["rows"]),
    )
    status["source_commit"] = newer
    initial["rows"] = copy.deepcopy(snapshot["rows"])
    initial["transitions"] = copy.deepcopy(snapshot["transitions"])
    args = dict(session=SESSION, producer=PROD, payload=newer, accepted_at=accepted_at,
                bootstrap_payload=NEW, start_intent_at=(T + timedelta(minutes=1)).isoformat())
    gap.validate_stopped_predecessor(snapshot, initial, receipt, status, **args)
    with pytest.raises(gap.GapEvidenceBlocked, match="FRESH_TRANSITION_LINEAGE_DRIFT"):
        gap.validate_stopped_predecessor(snapshot, initial, receipt, status,
                                        **{**args, "bootstrap_payload": newer})


def test_terminal_gap_predecessor_is_history_only(stopped_predecessor):
    snapshot, initial, receipt, status, accepted_at = stopped_predecessor
    snapshot["source"][2] = "GAP"
    terminal_seed_status(status)
    status["reason"] = "R06_PG_ONLY_BLOCKED:RuntimeError:R06_UNCLASSIFIED_RUNTIME_EXCEPTION"
    args = dict(session=SESSION, producer=PROD, payload=NEW, accepted_at=accepted_at)
    before = copy.deepcopy(stopped_predecessor)
    gap.validate_stopped_predecessor(snapshot, initial, receipt, status,
                                    **args, historical_terminal=True)
    assert stopped_predecessor == before
    with pytest.raises(gap.GapEvidenceBlocked):
        gap.validate_stopped_predecessor(snapshot, initial, receipt, status, **args)


@pytest.mark.parametrize("fault", ["active", "owner", "cursor", "history", "status", "scope"])
def test_terminal_history_does_not_weaken_predecessor_proof(stopped_predecessor, fault):
    snapshot, initial, receipt, status, accepted_at = stopped_predecessor
    snapshot["source"][2] = "GAP"
    terminal_seed_status(status)
    status["reason"] = "R06_PG_ONLY_BLOCKED:RuntimeError:R06_UNCLASSIFIED_RUNTIME_EXCEPTION"
    if fault == "active":
        snapshot["source"][2] = "ACTIVE"
    elif fault == "owner":
        snapshot["owner_count"] = 1
    elif fault == "cursor":
        snapshot["rows"][0]["last_publication_id"] -= 1
    elif fault == "history":
        snapshot["history"]["bridges"] = "changed"
    elif fault == "status":
        status["reason"] = "unrelated"
    else:
        status["symbols"] = []
    with pytest.raises(gap.GapEvidenceBlocked):
        gap.validate_stopped_predecessor(
            snapshot, initial, receipt, status, session=SESSION, producer=PROD,
            payload=NEW, accepted_at=accepted_at, historical_terminal=True,
        )

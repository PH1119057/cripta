"""Read-only evidence contract for #865 Observer fresh epoch after GAP.

This is not an installer, a signed attestor or authority to start a service.
The successor controller must retain all existing signed and rollback gates.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timedelta
from typing import Any

SCOPES = frozenset(("p90l90_legacy_main_ltc_inj", "p90l90_legacy_sub_dot_arb_apt"))
SYMBOLS = frozenset(("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"))
FINANCIAL = ("mainnet", "permissions", "arms", "account_arms", "queued", "running")
COUNTS = (
    "strategy_entry.execution_requests", "strategy_entry.execution_dispatches",
    "strategy_exit.execution_requests", "strategy_exit.execution_dispatches",
    "runtime.trade_commands",
)


class GapEvidenceBlocked(RuntimeError):
    pass


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise GapEvidenceBlocked("ENTRY_OBSERVER_865_GAP_" + reason)


def stamp(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise GapEvidenceBlocked("ENTRY_OBSERVER_865_GAP_TIMESTAMP_INVALID") from None
    require(result.utcoffset() == timedelta(0), "TIMESTAMP_NOT_UTC")
    return result


def digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def rows_by_scope(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result = {row["strategy_id"]: row for row in rows}
    require(len(rows) == 2 and set(result) == SCOPES, "DUAL_SCOPE_REQUIRED")
    return result


def financial_observation(snapshot: dict[str, Any]) -> None:
    """Type-check observed facts, without requiring zero trading inventory."""
    gates = snapshot["financial"]
    require(set(gates) == set(FINANCIAL) and all(
        type(gates[key]) is int and gates[key] >= 0 for key in FINANCIAL
    ), "FINANCIAL_GATE_FORMAT")
    require(set(snapshot["counts"]) == set(COUNTS) and all(
        type(v) is int and v >= 0 for v in snapshot["counts"].values()
    ), "FINANCIAL_COUNTS_INVALID")


def financial_off(snapshot: dict[str, Any]) -> None:
    financial_observation(snapshot)
    require(all(snapshot["financial"][key] == 0 for key in FINANCIAL),
            "FINANCIAL_GATE_DRIFT")


def retained_db_matches(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Compare only the Observer-owned/required state; preserve actual observations."""
    financial_observation(before)
    financial_observation(after)
    return ({k: v for k, v in before.items() if k not in ("financial", "counts")}
            == {k: v for k, v in after.items() if k not in ("financial", "counts")})


def validate_baseline(snapshot: dict[str, Any], *, session: str,
                      producer: str, previous_release: str,
                      technical_retained: bool = False) -> None:
    if technical_retained:
        financial_observation(snapshot)
    else:
        financial_off(snapshot)
    require(snapshot["source"] == [session, producer, "ACTIVE"], "SOURCE_IDENTITY_DRIFT")
    require(snapshot["owner_count"] == 0, "PRESTART_OWNER_PRESENT")
    require(not snapshot["rows"] and not snapshot["transitions"], "NEW_EPOCH_ALREADY_EXISTS")
    prior = rows_by_scope(snapshot["prior"])
    sessions = {row["source_session_id"] for row in prior.values()}
    require(len(sessions) == 1 and session not in sessions, "PREVIOUS_EPOCH_IDENTITY")
    for row in prior.values():
        require(row["source_state"] == "GAP" and row["consumer_release_commit"] == previous_release
                and row["producer_release_commit"] == producer, "PREVIOUS_EPOCH_NOT_TERMINAL_GAP")
        stamp(row["ended_at"])
        require(type(row["frame_number"]) is int and row["frame_number"] >= 0
                and type(row["frame_index"]) is int and row["frame_index"] >= 0
                and type(row["bootstrap_publication_id"]) is int
                and type(row["last_publication_id"]) is int
                and 0 < row["bootstrap_publication_id"] <= row["last_publication_id"],
                "PREVIOUS_CURSOR_INVALID")
    require(set(snapshot["history"]) == {"checkpoints", "transitions", "bridges"},
            "HISTORY_INVENTORY")


def validate_fresh_generation_baseline(
    snapshot: dict[str, Any], retained: dict[str, Any], *,
    session: str, previous_session: str, producer: str, payload: str,
) -> None:
    """Bind a new empty epoch to the exact reconciled terminal checkpoints.

    This is technical evidence only, not authorization to create cursors.
    The runtime still owns the existing future-boundary and signed gates.
    Neither source row nor historical checkpoint is changed by this verifier.
    """
    validate_baseline(snapshot, session=session, producer=producer,
                      previous_release=payload, technical_retained=True)
    financial_observation(retained)
    require(session != previous_session and retained["source"] ==
            [previous_session, producer, "GAP"], "FRESH_RETAINED_EPOCH_IDENTITY")
    require(retained["owner_count"] == retained["observer_locks"] ==
            snapshot["observer_locks"] == 0, "FRESH_RETAINED_OWNER_PRESENT")
    old = rows_by_scope(retained["rows"])
    prior = rows_by_scope(snapshot["prior"])
    for scope, row in prior.items():
        require(row["source_session_id"] == previous_session
                and {k: v for k, v in row.items() if k not in ("source_state", "ended_at")}
                == old[scope], "FRESH_RETAINED_CHECKPOINT_DRIFT")
        require(stamp(row["checked_at"]) <= stamp(row["ended_at"]),
                "FRESH_RETAINED_CHECKPOINT_AFTER_GAP")
    require(snapshot["registrations"] == retained["registrations"]
            and snapshot["history"]["bridges"] == retained["history"]["bridges"]
            and snapshot["bridge_rows"] == retained["bridge_rows"],
            "FRESH_RETAINED_REGISTRATION_OR_BRIDGE_DRIFT")


def validate_sample(snapshot: dict[str, Any], initial: dict[str, Any],
                    previous: dict[str, Any], *, session: str, producer: str,
                    payload: str, cutover: datetime, startup: bool,
                    contained: bool = False, bootstrap_payload: str | None = None,
                    technical_retained: bool = False,
                    historical_terminal: bool = False) -> bool:
    """Validate lineage; terminal history is never runtime readiness.

    Only a stopped, technical rollback reconciliation may examine a GAP
    snapshot. Normal startup and live acceptance still require ACTIVE.
    """
    if technical_retained:
        financial_observation(snapshot)
    else:
        financial_off(snapshot)
        require(snapshot["counts"] == initial["counts"], "FINANCIAL_COUNTS_DRIFT")
    if historical_terminal:
        require(technical_retained and startup and contained
                and snapshot["owner_count"] == 0
                and initial["source"] == previous["source"] == [session, producer, "ACTIVE"],
                "TERMINAL_HISTORY_SCOPE")
    require(snapshot["source"] == [session, producer, "GAP" if historical_terminal else "ACTIVE"],
            "SOURCE_IDENTITY_DRIFT")
    require(snapshot["history"] == initial["history"] and snapshot["prior"] == initial["prior"],
            "HISTORICAL_ROWS_DRIFT")
    require(snapshot["registrations"] == initial["registrations"], "REGISTRATION_DRIFT")
    require(type(snapshot["owner_count"]) is int and snapshot["owner_count"] in (0, 1)
            and (startup or snapshot["owner_count"] == 1)
            and (not contained or (startup and snapshot["owner_count"] == 0)),
            "OWNER_COUNT_DRIFT")
    if not snapshot["rows"]:
        require(startup and not previous["rows"] and not snapshot["transitions"],
                "BOOTSTRAP_MISSING_OR_REGRESSED")
        return False
    require(contained or snapshot["owner_count"] == 1, "BOOTSTRAP_WITHOUT_OWNER")
    return _validate_checkpoint_lineage(
        snapshot, initial, previous, session=session, producer=producer,
        payload=payload, cutover=cutover, bootstrap_payload=bootstrap_payload,
    )


def _validate_checkpoint_lineage(
    snapshot: dict[str, Any], initial: dict[str, Any], previous: dict[str, Any],
    *, session: str, producer: str, payload: str, cutover: datetime,
    bootstrap_payload: str | None = None,
) -> bool:
    """Cursor/transition evidence only, never a live owner/readiness claim."""
    rows = rows_by_scope(snapshot["rows"])
    transitions = rows_by_scope(snapshot["transitions"])
    old = rows_by_scope(initial["prior"])
    before = rows_by_scope(previous["rows"]) if previous["rows"] else {}
    require(not before or snapshot["transitions"] == previous["transitions"], "TRANSITION_DRIFT")
    for scope, row in rows.items():
        p, tr = old[scope], transitions[scope]
        require(row["source_session_id"] == session and row["producer_release_commit"] == producer
                and row["consumer_release_commit"] == payload, "CURSOR_IDENTITY_DRIFT")
        require(all(row[k] == p[k] for k in (
            "strategy_version", "entry_plan_fingerprint", "exit_plan_fingerprint"
        )), "PLAN_IDENTITY_DRIFT")
        expected = {
            "strategy_id": scope, "strategy_version": p["strategy_version"],
            "previous_source_session_id": p["source_session_id"], "source_session_id": session,
            "previous_consumer_release": p["consumer_release_commit"],
            "consumer_release_commit": bootstrap_payload or payload,
            "previous_frame_number": p["frame_number"],
            "previous_frame_index": p["frame_index"], "previous_last_exec_id": p["last_exec_id"],
            "previous_bootstrap_publication_id": p["bootstrap_publication_id"],
            "previous_last_publication_id": p["last_publication_id"],
            "previous_causal_state_sha256": p["causal_state_sha256"],
            "bootstrap_publication_id": row["bootstrap_publication_id"],
            "bootstrap_source_at": row["bootstrap_source_at"],
            "transition_kind": "NO_ORDER_FRESH_EPOCH_AFTER_GAP",
        }
        require(all(tr.get(k) == v for k, v in expected.items()), "FRESH_TRANSITION_LINEAGE_DRIFT")
        fence = stamp(row["bootstrap_source_at"])
        require(stamp(p["ended_at"]) <= cutover < fence <= stamp(tr["recorded_at"])
                and stamp(row["checked_at"]) >= fence, "FUTURE_FENCE_INVALID")
        require(type(row["bootstrap_publication_id"]) is int
                and type(row["last_publication_id"]) is int
                and 0 < row["bootstrap_publication_id"] <= row["last_publication_id"]
                and type(row["frame_number"]) is int and row["frame_number"] >= 0
                and type(row["frame_index"]) is int and row["frame_index"] >= 0,
                "CURSOR_INVALID")
        if scope in before:
            b = before[scope]
            require(row["bootstrap_publication_id"] == b["bootstrap_publication_id"]
                    and row["bootstrap_source_at"] == b["bootstrap_source_at"]
                    and row["last_publication_id"] >= b["last_publication_id"]
                    and (row["frame_number"], row["frame_index"]) >=
                        (b["frame_number"], b["frame_index"])
                    and stamp(row["checked_at"]) >= stamp(b["checked_at"]),
                    "CURRENT_CURSOR_REGRESSION")
            if (row["frame_number"], row["frame_index"]) == (b["frame_number"], b["frame_index"]):
                require(row["last_exec_id"] == b["last_exec_id"], "IDLE_CURSOR_EXEC_DRIFT")
            if row["last_publication_id"] == b["last_publication_id"]:
                require(all(row[k] == b[k] for k in (
                    "frame_number", "frame_index", "last_exec_id", "causal_state_sha256"
                )), "SAME_PUBLICATION_CURSOR_DRIFT")
    require(len({r["bootstrap_publication_id"] for r in rows.values()}) == 1
            and len({r["bootstrap_source_at"] for r in rows.values()}) == 1,
            "ATOMIC_BOOTSTRAP_IDENTITY_DRIFT")
    return all(r["last_publication_id"] > r["bootstrap_publication_id"] for r in rows.values())



def validate_epoch_recovery(
    snapshot: dict[str, Any], initial: dict[str, Any], previous: dict[str, Any],
    *, producer: str, payload: str, cutover: datetime, restarted_at: datetime,
) -> datetime:
    """Check old terminal cursor lineage and a new ACTIVE epoch in one snapshot."""
    old_session = initial["source"][0]
    new_session = snapshot["source"][0]
    old = snapshot["recovery"]
    require(new_session != old_session
            and snapshot["source"] == [new_session, producer, "ACTIVE"]
            and old["source"] == [old_session, producer, "GAP"]
            and initial["source"] == previous["source"] == [old_session, producer, "ACTIVE"],
            "RECOVERY_EPOCH_IDENTITY")
    ended = stamp(old["ended_at"])
    require(ended >= cutover and old["history"] == initial["history"]
            and snapshot["registrations"] == initial["registrations"]
            and snapshot["history"]["bridges"] == initial["history"]["bridges"]
            and snapshot["bridge_rows"] == initial["bridge_rows"],
            "RECOVERY_HISTORICAL_DRIFT")
    financial_observation(snapshot)
    require(snapshot["owner_count"] == snapshot["observer_locks"] == 1,
            "RECOVERY_OWNER_UNVERIFIED")
    if old["rows"]:
        _validate_checkpoint_lineage(
            old, initial, previous, session=old_session, producer=producer,
            payload=payload, cutover=cutover,
        )
        require(all(stamp(row["checked_at"]) <= ended for row in old["rows"]),
                "RECOVERY_CHECKPOINT_AFTER_GAP")
        expected = [
            {**row, "source_state": "GAP", "ended_at": old["ended_at"]}
            for row in old["rows"]
        ]
        require(rows_by_scope(snapshot["prior"]) == rows_by_scope(expected),
                "RECOVERY_PRIOR_CURSOR_DRIFT")
    else:
        require(not previous["rows"] and not old["transitions"]
                and snapshot["prior"] == initial["prior"]
                and snapshot["history"] == initial["history"],
                "RECOVERY_EMPTY_EPOCH_DRIFT")
    new_cutover = max(ended, restarted_at)
    require(validate_sample(
        snapshot, snapshot, snapshot, session=new_session, producer=producer,
        payload=payload, cutover=new_cutover, startup=False, technical_retained=True,
    ), "RECOVERY_NEW_CHECKPOINT_NOT_ADVANCED")
    return new_cutover


def publication_age_wait(status: dict[str, Any], *, session: str, producer: str,
                         payload: str, now: datetime) -> int:
    """Return the rejected pin, never interpret a stale pin as READY."""
    require(status.get("source_commit") == payload and status.get("observer_epoch_id") == session
            and status.get("active_strategies") == 2 and set(status.get("symbols", ())) == SYMBOLS
            and status.get("trading_effect") == "NONE" and status.get("observer_ready") is False
            and status.get("state") == "R06_PG_NO_ORDER_DEGRADED"
            and status.get("reason") == "R06_PUBLICATION_AGE_WAIT", "AGE_STATUS_IDENTITY")
    require(timedelta(0) <= now - stamp(status["updated_at"]) <= timedelta(seconds=20),
            "STATUS_STALE")
    sensor = status["sensor_status"]
    evidence = sensor["publication_age_wait"]
    pin, accepted = evidence.get("publication_id"), sensor.get("last_accepted_publication_id")
    wait, age = evidence.get("wait_elapsed_seconds"), evidence.get("age_seconds")
    require(sensor.get("financial_ready") is False
            and evidence.get("source_session_id") == session
            and evidence.get("producer_release_commit") == producer
            and type(pin) is int and type(accepted) is int and 0 < accepted <= pin
            and evidence.get("max_age_seconds") == 5
            and type(wait) in (float, int) and math.isfinite(wait) and 0 <= wait < 30
            and type(age) in (float, int) and math.isfinite(age) and age > 5,
            "AGE_WAIT_EVIDENCE_INVALID")
    asof, observed = stamp(evidence["publication_as_of"]), stamp(evidence["observed_at"])
    require((observed - asof).total_seconds() == age and observed <= now,
            "AGE_WAIT_TIMESTAMP_DRIFT")
    assert isinstance(pin, int)
    return pin


def validate_stopped_predecessor(
    snapshot: dict[str, Any], initial: dict[str, Any], receipt: dict[str, Any],
    status: dict[str, Any], *, session: str, producer: str, payload: str,
    accepted_at: datetime, bootstrap_payload: str | None = None,
    start_intent_at: str | None = None, historical_terminal: bool = False,
) -> None:
    """Historical acceptance plus current stopped-owner evidence, not READY.

    The controller supplies the terminal receipt from its protected journal,
    exact installed/selected identity, and current repeatable-read snapshot.
    Only a successor within the same active source epoch is admitted here.
    Do not re-bootstrap, reset a cursor or treat financial observations as an
    authorization. A changed source epoch needs its own existing proof.
    """
    identity = receipt.get("identity")
    seconds = receipt.get("stability_seconds")
    repeated = bootstrap_payload is not None
    require((receipt.get("state") == "OBSERVER_RETAINED_RESUME_PASS"
             and receipt.get("installed_commit") == receipt.get("loaded_commit") == payload
             and receipt.get("session") == session
             if repeated else receipt.get("state") == "OBSERVER_FRESH_GENERATION_PASS"
             and receipt.get("selected_commit") == receipt.get("loaded_commit") == payload
             and receipt.get("source_session") == session)
            and receipt.get("producer") == producer
            and receipt.get("neighbors_unchanged") is True
            and receipt.get("financial_mutation") is False
            and isinstance(identity, dict) and identity.get("commit") == payload
            and type(identity.get("pid")) is int and identity["pid"] > 0
            and type(identity.get("start_ticks")) is int and identity["start_ticks"] > 0
            and type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 1800,
            "SUCCESSOR_PREDECESSOR_RECEIPT")
    cutover = stamp(receipt["original_cutover"] if repeated else receipt["cutover"])
    require(not repeated or isinstance(start_intent_at, str), "SUCCESSOR_PREDECESSOR_CLOCK")
    start = stamp(start_intent_at) if start_intent_at is not None else cutover
    require(accepted_at.utcoffset() == timedelta(0)
            and start >= cutover and accepted_at >= start + timedelta(seconds=seconds),
            "SUCCESSOR_PREDECESSOR_CLOCK")
    require(initial["source"] == [session, producer, "ACTIVE"]
            and receipt["history"] == initial["history"]
            and snapshot["bridge_rows"] == initial["bridge_rows"],
            "SUCCESSOR_PREDECESSOR_HISTORY")
    require(snapshot["owner_count"] == snapshot["observer_locks"] == 0
            and not snapshot["owner_pids"], "SUCCESSOR_PREDECESSOR_OWNER")
    # An exact historical GAP is NOT an accepted current source. Only the
    # separate fresh-generation route may use it to validate a stopped owner.
    require(snapshot["source"] == [session, producer, "GAP" if historical_terminal else "ACTIVE"],
            "SUCCESSOR_PREDECESSOR_SOURCE")
    # The terminal R06 exact-seed failure deliberately publishes epoch_id=None,
    # zero active strategies and the explicit no-order fault scope. It does
    # not establish session identity; the protected receipt and current
    # repeatable-read lineage below do. Never accept arbitrary null status.
    symbols = status.get("symbols")
    terminal_seed_fault = (
        "observer_epoch_id" in status and status["observer_epoch_id"] is None
        and (
            status.get("reason") in (
                "R06_PG_ONLY_BLOCKED:R06ResumeBlocked:R06_GEOMETRY_EXACT_SEED_MISSING",
                "R06_PG_ONLY_BLOCKED:P90ScopedConsumerBlocked:"
                "P90_SCOPED_PUBLICATION_STALE_BEFORE_DECISION",
            )
            or historical_terminal and status.get("reason") ==
            "R06_PG_ONLY_BLOCKED:RuntimeError:R06_UNCLASSIFIED_RUNTIME_EXCEPTION"
        )
        and status.get("fact_source_id") == "ms-bybit-mainnet-public-v1"
        and type(status.get("active_strategies")) is int and status["active_strategies"] == 0
        and isinstance(symbols, list) and len(symbols) == len(SYMBOLS)
        and all(isinstance(symbol, str) for symbol in symbols) and set(symbols) == SYMBOLS
        and status.get("native_pg_delivery_scope") == "R06_BLOCKED_NO_ORDERS"
    )
    require(status.get("state") == "BLOCKED" and status.get("observer_ready") is False
            and status.get("source_commit") == payload
            and (status.get("observer_epoch_id") == session or terminal_seed_fault)
            and status.get("trading_effect") == "NONE"
            and stamp(status["updated_at"]) >= accepted_at,
            "SUCCESSOR_PREDECESSOR_STATUS")
    previous = {**initial, "rows": receipt["last_checkpoints"],
                "transitions": receipt["transitions"]}
    rows_by_scope(previous["rows"])
    rows_by_scope(previous["transitions"])
    require(validate_sample(
        snapshot, initial, previous, session=session, producer=producer, payload=payload,
        cutover=cutover, startup=True, contained=True, technical_retained=True,
        bootstrap_payload=bootstrap_payload, historical_terminal=historical_terminal,
    ), "SUCCESSOR_PREDECESSOR_PROGRESS")

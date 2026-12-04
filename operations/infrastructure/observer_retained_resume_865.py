"""Retained-checkpoint acceptance integration for #865.

No registration, bootstrap, systemd or private IPC implementation here.
The scoped release owner supplies its canonical, identity-checked samples;
this integration applies retained lineage plus signed stability on every sample.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import observer_gap_acceptance_865 as gap
from observer_signed_stability_865 import (
    ReleaseTiming,
    RollingSignedRecovery,
    SignedStabilityWindow,
    signed_sample_decision,
)

PAYLOAD = "778cf8c58ffef71e1870f0b845f586cf0c5af37c"
PRODUCER = "b41a00ebd84d1b9d46a8d35e8766c90600192992"
PREVIOUS = "bcfeb2860e88deb38e0fa113ef136901459b8f4a"
JOURNAL_SHA256 = "694e0fddd77621883aaede7c6ea8eb30d9c1f3ee01e8d7e82bd4e5ec4c978e7a"
DIGEST = "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"


@dataclass(frozen=True)
class RetainedEvidence:
    session: str
    original_cutover: datetime
    history: dict[str, str]
    rows: list[dict[str, Any]]
    transitions: list[dict[str, Any]]
    counts: dict[str, int]
    payload: str = PAYLOAD
    bootstrap_payload: str = PAYLOAD


def _one(events: list[dict[str, Any]], phase: str) -> dict[str, Any]:
    matching = [row for row in events if row["phase"] == phase]
    gap.require(len(matching) == 1, "RETAINED_JOURNAL_PHASE_" + phase)
    return matching[0]


def journal_evidence(raw: bytes) -> RetainedEvidence:
    """Only the exact consumed journal, never a fabricated fresh bootstrap."""
    gap.require(hashlib.sha256(raw).hexdigest() == JOURNAL_SHA256, "RETAINED_JOURNAL_HASH_DRIFT")
    events = [json.loads(line) for line in raw.splitlines()]
    gap.require(bool(events), "RETAINED_JOURNAL_EMPTY")
    phases = [row["phase"] for row in events]
    ordered = (
        "PREPARATION_INTENT",
        "REGISTRATION_VERIFIED",
        "START_REQUESTED",
        "RUNTIME_FIRST_CHECKPOINT",
        "FAILURE",
        "ROLLED_BACK_INACTIVE",
        "ROLLBACK_ACCEPTANCE_FAILED",
    )
    for phase in ordered:
        _one(events, phase)
    indices = [phases.index(phase) for phase in ordered]
    gap.require(
        indices == sorted(indices) and phases[-1] == ordered[-1] and "ACCEPTED" not in phases,
        "RETAINED_JOURNAL_OUTCOME_DRIFT",
    )
    preparation = _one(events, "PREPARATION_INTENT")
    registration = _one(events, "REGISTRATION_VERIFIED")["registration"]
    gap.require(
        registration
        == {
            "financial_mutation": False,
            "previous": PREVIOUS,
            "state": "OBSERVER_GAP_NEW_RELEASE_COMPATIBILITY_VERIFIED",
            "target": PAYLOAD,
        },
        "RETAINED_REGISTRATION_PROOF",
    )
    failure = _one(events, "FAILURE")
    gap.require(
        failure["failure_code"] == "ENTRY_OBSERVER_865_SIGNED_MAIN_UNVERIFIED",
        "RETAINED_FAILURE_CLASS_DRIFT",
    )
    samples = [row for row in events if row["phase"] == "STABILITY_SAMPLE"]
    gap.require(
        bool(samples) and samples[-1]["predicate"] == "SIGNED_MAIN_UNVERIFIED",
        "RETAINED_FAILURE_SAMPLE_DRIFT",
    )
    last = samples[-1]["sample"]
    gap.financial_off({"financial": last["financial"], "counts": last["financial_counts"]})
    gap.require(last["observer_ready"] is True, "RETAINED_OBSERVER_WAS_NOT_READY")
    retained = _one(events, "ROLLED_BACK_INACTIVE")
    rows = retained["retained_checkpoints"]
    transitions = retained["retained_transitions"]
    gap.rows_by_scope(rows)
    gap.rows_by_scope(transitions)
    gap.require(retained["history"] == preparation["history"], "RETAINED_HISTORY_DRIFT")
    gap.require(
        transitions == _one(events, "RUNTIME_FIRST_CHECKPOINT")["transitions"],
        "RETAINED_TRANSITION_DRIFT",
    )
    return RetainedEvidence(
        preparation["source_session"],
        gap.stamp(_one(events, "START_REQUESTED")["cutover"]),
        retained["history"],
        rows,
        transitions,
        last["financial_counts"],
    )


def validate_retained(
    snapshot: dict[str, Any], evidence: RetainedEvidence, *, technical_retained: bool = False,
) -> None:
    """Exact retained Observer lineage; trading inventory is not technical admission."""
    gap.require(
        snapshot["rows"] == evidence.rows
        and snapshot["transitions"] == evidence.transitions
        and snapshot["history"] == evidence.history
        and (technical_retained or snapshot["counts"] == evidence.counts),
        "RETAINED_BASELINE_DRIFT",
    )
    gap.require(
        snapshot["owner_count"] == snapshot["observer_locks"] == 0, "RETAINED_OWNER_PRESENT"
    )
    gap.require(
        all(len([r for r in snapshot["registrations"] if r[:2] == [commit, DIGEST]]) == 1
            for commit in {evidence.payload, evidence.bootstrap_payload, PREVIOUS}),
        "RETAINED_REGISTRATION_MISSING",
    )
    gap.require(
        gap.validate_sample(
            snapshot,
            snapshot,
            snapshot,
            session=evidence.session,
            producer=PRODUCER,
            payload=evidence.payload,
            bootstrap_payload=evidence.bootstrap_payload,
            cutover=evidence.original_cutover,
            startup=True,
            contained=True, technical_retained=technical_retained,
        ),
        "RETAINED_PROGRESS_MISSING",
    )


class RetainedResumeAcceptance:
    """Called after the scoped release's actual loaded/startup owner proof.

    The prior journal's original cutover is used for historical bootstrap
    validation, not a newly invented boundary. Each current sample must prove
    the same session, current checkpoints and immutable registration.
    """

    def __init__(
        self,
        initial: dict[str, Any],
        evidence: RetainedEvidence,
        identity: dict[str, Any],
        started: float,
        *,
        initial_recovery: dict[str, Any] | None,
        initial_observed_at: datetime,
        verification_scope: str = "SIGNED",
        timing: ReleaseTiming | None = None,
    ) -> None:
        import copy

        validate_retained(initial, evidence,
                          technical_retained=verification_scope == "NO_ORDER_RETAINED")
        gap.require(identity["commit"] == evidence.payload, "RETAINED_LOADED_IDENTITY")
        self.initial = copy.deepcopy(initial)
        self.previous = copy.deepcopy(initial)
        self.evidence = copy.deepcopy(evidence)
        self.window = SignedStabilityWindow(
            started, dict(identity), verification_scope=verification_scope,
            timing=timing or ReleaseTiming(),
        )
        self.recovery: RollingSignedRecovery | None
        if verification_scope == "SIGNED":
            gap.require(initial_recovery is not None, "RETAINED_INITIAL_RECOVERY_MISSING")
            assert initial_recovery is not None
            self.recovery = RollingSignedRecovery(initial_recovery, observed_at=initial_observed_at)
        else:
            gap.require(verification_scope == "NO_ORDER_RETAINED" and initial_recovery is None,
                        "RETAINED_VERIFICATION_SCOPE")
            self.recovery = None
        self.window_rows: list[dict[str, Any]] | None = None
        self.accepted = False
        self.failed = False

    def observe(
        self,
        sample: dict[str, Any],
        db: dict[str, Any],
        *,
        monotonic_at: float,
        observed_at: datetime,
    ) -> str:
        gap.require(not self.failed and not self.accepted, "RETAINED_TERMINAL")
        try:
            return self._observe(sample, db, monotonic_at=monotonic_at, observed_at=observed_at)
        except Exception:
            self.failed = True
            raise

    def _observe(
        self,
        sample: dict[str, Any],
        db: dict[str, Any],
        *,
        monotonic_at: float,
        observed_at: datetime,
    ) -> str:
        import copy

        gap.require(
            sample["financial"] == db["financial"]
            and sample["financial_counts"] == db["counts"]
            and sample["owner_count"] == db["owner_count"] == db["observer_locks"],
            "RETAINED_SAMPLE_DB_PARITY",
        )
        progressed = gap.validate_sample(
            db,
            self.initial,
            self.previous,
            session=self.evidence.session,
            producer=PRODUCER,
            payload=self.evidence.payload,
            bootstrap_payload=self.evidence.bootstrap_payload,
            cutover=self.evidence.original_cutover,
            startup=False,
            technical_retained=self.window.verification_scope == "NO_ORDER_RETAINED",
        )
        if self.recovery is not None:
            signed = signed_sample_decision(sample["signed"], observed_at=observed_at)
            if signed == "SIGNED_FLAT":
                self.recovery.refresh(sample.get("recovery_snapshot"), observed_at=observed_at)
            else:
                self.recovery.require_coverage(observed_at=observed_at)
        before = self.window.window_started
        result = self.window.observe(
            sample,
            monotonic_at=monotonic_at,
            observed_at=observed_at,
            closed_boundaries=db["boundaries"],
            progressed=progressed,
        )
        if self.window.window_started is None:
            self.window_rows = None
        elif before is None:
            self.window_rows = copy.deepcopy(db["rows"])
        if result == "STABILITY_ACCEPTED":
            gap.require(self.window_rows is not None, "RETAINED_WINDOW_BASELINE_MISSING")
            assert self.window_rows is not None
            first = gap.rows_by_scope(self.window_rows)
            last = gap.rows_by_scope(db["rows"])
            gap.require(
                all(
                    last[k]["last_publication_id"] > first[k]["last_publication_id"] for k in first
                ),
                "RETAINED_WINDOW_CHECKPOINTS_DID_NOT_PROGRESS",
            )
        self.previous = copy.deepcopy(db)
        self.accepted = result == "STABILITY_ACCEPTED"
        return result

    def receipt(self) -> dict[str, Any]:
        gap.require(self.accepted and not self.failed, "RETAINED_NOT_ACCEPTED")
        return {
            **self.window.receipt(),
            "signed_recovery": self.recovery.receipt() if self.recovery is not None else None,
            "session": self.evidence.session,
            "payload": self.evidence.payload,
            "producer": PRODUCER,
            "original_cutover": self.evidence.original_cutover.isoformat(),
            "retained_checkpoints": self.evidence.rows,
            "last_checkpoints": self.previous["rows"],
            "transitions": self.evidence.transitions,
            "history": self.evidence.history,
            "registration": ("RETAINED_UNCHANGED" if self.evidence.payload == PAYLOAD
                             else "SUCCESSOR_APPEND_ONLY"),
            "financial_mutation": False,
        }


def run_retained_acceptance(
    initial: dict[str, Any],
    evidence: RetainedEvidence,
    identity: dict[str, Any],
    initial_signed: dict[str, Any] | None,
    *,
    collect: Callable[[], tuple[dict[str, Any], dict[str, Any]]],
    collect_signed: Callable[[], dict[str, Any]] | None,
    monotonic: Callable[[], float],
    sleep: Callable[[float], None],
    record: Callable[[str, dict[str, Any]], None],
    verification_scope: str = "SIGNED",
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    timing: ReleaseTiming | None = None,
) -> dict[str, Any]:
    """Execute one bounded retained acceptance, never register or move cursors.

    The component transition owner supplies its actual verified structural
    collector (loaded PID, DB, source and neighbors). SIGNED mode retains
    the independent proof collector. NO_ORDER_RETAINED is only for existing
    no-order checkpoints: Exchange readiness is not asserted or sampled.
    """
    timing = timing or ReleaseTiming()
    if verification_scope == "SIGNED":
        gap.require(initial_signed is not None and collect_signed is not None,
                    "RETAINED_INITIAL_SIGNED_UNVERIFIED")
        assert initial_signed is not None
        initial_at = gap.stamp(initial_signed["observed_at"])
        gap.require(
            initial_signed["financial"] == initial["financial"]
            and signed_sample_decision(initial_signed["signed"], observed_at=initial_at)
            == "SIGNED_FLAT",
            "RETAINED_INITIAL_SIGNED_UNVERIFIED",
        )
        initial_recovery = initial_signed["recovery_snapshot"]
    else:
        gap.require(verification_scope == "NO_ORDER_RETAINED"
                    and initial_signed is None and collect_signed is None,
                    "RETAINED_VERIFICATION_SCOPE")
        initial_at = clock()
        initial_recovery = None
    acceptance = RetainedResumeAcceptance(
        initial, evidence, identity, monotonic(),
        initial_recovery=initial_recovery,
        initial_observed_at=initial_at, verification_scope=verification_scope, timing=timing,
    )
    while True:
        sample, db = collect()
        if collect_signed is not None:
            current = collect_signed()
            gap.require(
                current["financial"] == db["financial"] == sample["financial"],
                "RETAINED_SIGNED_FINANCIAL_PARITY",
            )
            sample = {
                **sample,
                "signed": current["signed"],
                "recovery_snapshot": current["recovery_snapshot"],
            }
            at = gap.stamp(current["observed_at"])
        else:
            at = clock()
        state = acceptance.observe(
            sample, db, monotonic_at=monotonic(), observed_at=at,
        )
        record("RETAINED_STABILITY_SAMPLE", {"state": state, "sample": sample})
        if state == "STABILITY_ACCEPTED":
            result = acceptance.receipt()
            record("RETAINED_STABILITY_ACCEPTED", result)
            return result
        sleep(float(timing.sample_seconds))

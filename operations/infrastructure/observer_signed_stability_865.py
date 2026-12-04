"""Bounded signed-evidence acceptance for the retained Observer resume (#865).

This is a deterministic acceptance controller, not a private caller, installer
or financial authority. Its collector must prove process/DB/source/owner,
neighbor parity and signed facts through the existing canonical rail. No
unverified interval may contribute to the continuous stability window.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NoReturn

from component_release_exit_signed_preflight import _compare_recovery_snapshots

TRANSIENT_CODE = "P90_PRIVATE_IPC_FLAT_BLOCKED_P90_REAL_FLAT_RECONCILIATION_READ_UNAVAILABLE"
TRANSIENT_TYPE = "P90PrivateFlatBlocked"
ACCOUNTS = ("MAIN", "SUB")
COUNTS = ("positions", "orders", "commands")
STABILITY_SECONDS = 1800.0
TRANSIENT_SECONDS = 90.0
TOTAL_SECONDS = 3300.0
MAX_SAMPLE_GAP_SECONDS = 45.0
MAX_RECOVERY_GAP_SECONDS = 180.0


@dataclass(frozen=True)
class ReleaseTiming:
    """Reviewed release timing only; never changes financial evidence freshness."""

    startup_seconds: int = 120
    startup_poll_seconds: int = 2
    sample_seconds: int = 5
    stability_seconds: int = 1800
    total_seconds: int = 3300
    max_sample_gap_seconds: int = 45
    transient_seconds: int = 90

    def __post_init__(self) -> None:
        values = vars(self)
        if (any(type(v) is not int for v in values.values())
                or not 0 < self.startup_poll_seconds < self.startup_seconds <= 660
                or not 0 < self.sample_seconds <= self.max_sample_gap_seconds <= 45
                or not 0 < self.transient_seconds <= 90
                or not 1800 <= self.stability_seconds < self.total_seconds <= 3300
                or self.stability_seconds + self.max_sample_gap_seconds > self.total_seconds):
            raise ValueError("COMPONENT_RELEASE_TIMING_INVALID")

    def receipt(self) -> dict[str, int]:
        return dict(vars(self))


def parse_release_timing(raw: bytes, component: str) -> ReleaseTiming:
    import json

    data = json.loads(raw)
    if (not isinstance(data, dict) or set(data) != {"schema_version", "profiles"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["profiles"], dict)
            or set(data["profiles"]) != {"PRIVATE_RUNTIME", "ENTRY_OBSERVER"}
            or component not in data["profiles"]):
        raise ValueError("COMPONENT_RELEASE_TIMING_SCOPE")
    profiles = {}
    for name, profile in data["profiles"].items():
        if not isinstance(profile, dict) or set(profile) != set(vars(ReleaseTiming())):
            raise ValueError("COMPONENT_RELEASE_TIMING_FIELDS")
        item = ReleaseTiming(**profile)
        if name == "PRIVATE_RUNTIME" and item.startup_seconds > 120:
            raise ValueError("COMPONENT_RELEASE_TIMING_INVALID")
        profiles[name] = item
    return profiles[component]


class SignedStabilityBlocked(RuntimeError):
    """Any unclassified/unsafe condition, exhausted wait or structural drift."""


def _deny(code: str) -> NoReturn:
    raise SignedStabilityBlocked("ENTRY_OBSERVER_865_" + code)


def _utc(value: object) -> datetime:
    if not isinstance(value, str):
        raise SignedStabilityBlocked("ENTRY_OBSERVER_865_INVALID_TIMESTAMP")
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        raise SignedStabilityBlocked("ENTRY_OBSERVER_865_INVALID_TIMESTAMP") from None
    if at.utcoffset() != timedelta(0):
        _deny("INVALID_TIMESTAMP")
    return at


def signed_sample_decision(
    signed: dict[str, Any],
    *,
    observed_at: datetime,
) -> str:
    """Check BOTH accounts before classifying a retry. Never accept a refusal."""
    if set(signed) != set(ACCOUNTS) or observed_at.utcoffset() != timedelta(0):
        _deny("SIGNED_SAMPLE_IDENTITY_UNVERIFIED")
    transient = False
    for label in ACCOUNTS:
        proof = signed[label]
        if not isinstance(proof, dict):
            _deny("SIGNED_" + label + "_UNVERIFIED")
        for count_key in COUNTS:
            value = proof.get(count_key)
            if type(value) is int and value != 0:
                _deny("SIGNED_" + label + "_" + count_key.upper() + "_NONZERO")
        if (
            proof.get("state") == "FLAT"
            and set(proof) == {"state", *COUNTS, "observed_at"}
            and all(type(proof.get(k)) is int and proof[k] == 0 for k in COUNTS)
        ):
            age = observed_at - _utc(proof["observed_at"])
            if not timedelta(0) <= age <= timedelta(seconds=15):
                _deny("SIGNED_" + label + "_STALE")
            continue
        if (
            proof.get("state") == "UNVERIFIED"
            and set(proof) == {"state", *COUNTS, "error_code", "error_type"}
            and all(proof.get(k) is None for k in COUNTS)
            and proof["error_type"] == TRANSIENT_TYPE
            and proof["error_code"] == TRANSIENT_CODE
        ):
            transient = True
            continue
        _deny("SIGNED_" + label + "_UNVERIFIED")
    return "WAIT_SIGNED_RECONCILIATION" if transient else "SIGNED_FLAT"


class RollingSignedRecovery:
    """Keep the canonical 180s pair comparison, not a 30-minute snapshot TTL.

    Each independently collected recovery snapshot must be fresh, flat and
    causally newer. A transient refusal never advances the proof cursor.
    The original account/protection digests remain immutable for the whole
    attempt, including across a reset of the Observer stability window.
    """

    def __init__(self, initial: dict[str, Any], *, observed_at: datetime) -> None:
        self._validate(initial, observed_at)
        _compare_recovery_snapshots(before=initial, after=initial)
        self.initial = copy.deepcopy(initial)
        self.previous = copy.deepcopy(initial)
        self.refreshes = 0
        self.max_gap_seconds = 0.0

    @staticmethod
    def _validate(snapshot: dict[str, Any], observed_at: datetime) -> datetime:
        if not isinstance(snapshot, dict) or observed_at.utcoffset() != timedelta(0):
            _deny("RECOVERY_SNAPSHOT_UNVERIFIED")
        at = _utc(snapshot.get("observed_at"))
        if not timedelta(0) <= observed_at - at <= timedelta(seconds=15):
            _deny("RECOVERY_SNAPSHOT_STALE")
        counts = snapshot.get("account_position_counts")
        if (
            not isinstance(counts, dict)
            or set(counts) != set(ACCOUNTS)
            or any(type(v) is not int or v != 0 for v in counts.values())
        ):
            _deny("RECOVERY_SNAPSHOT_NOT_FLAT")
        return at

    def require_coverage(self, *, observed_at: datetime) -> None:
        if observed_at.utcoffset() != timedelta(0):
            _deny("RECOVERY_TIMESTAMP_INVALID")
        age = (observed_at - _utc(self.previous["observed_at"])).total_seconds()
        if not 0 <= age <= MAX_RECOVERY_GAP_SECONDS:
            _deny("RECOVERY_REFRESH_GAP_EXPIRED")

    def refresh(self, snapshot: dict[str, Any], *, observed_at: datetime) -> None:
        at = self._validate(snapshot, observed_at)
        gap = (at - _utc(self.previous["observed_at"])).total_seconds()
        if not 0 < gap <= MAX_RECOVERY_GAP_SECONDS:
            _deny("RECOVERY_REFRESH_GAP_OR_REPLAY")
        _compare_recovery_snapshots(before=self.previous, after=snapshot)
        key = "account_position_identity_and_protection_sha256"
        if snapshot[key] != self.initial[key]:
            _deny("RECOVERY_ACCOUNT_IDENTITY_DRIFT")
        self.previous = copy.deepcopy(snapshot)
        self.refreshes += 1
        self.max_gap_seconds = max(self.max_gap_seconds, gap)

    def receipt(self) -> dict[str, Any]:
        if self.refreshes == 0:
            _deny("RECOVERY_REFRESH_NOT_PROVEN")
        return {
            "initial_observed_at": self.initial["observed_at"],
            "final_observed_at": self.previous["observed_at"],
            "refreshes": self.refreshes,
            "max_refresh_gap_seconds": self.max_gap_seconds,
            "account_position_identity_and_protection_sha256": copy.deepcopy(
                self.initial["account_position_identity_and_protection_sha256"]
            ),
        }


def structural_decision(
    sample: dict[str, Any],
    identity: dict[str, Any],
    *,
    progressed: bool,
    technical_retained: bool = False,
) -> str:
    """All non-signed sample predicates remain mandatory even during a wait.

    The collector must additionally check durable DB lineage/financial counts,
    neighbors, pinned source, package/loaded identity and degraded-publication
    fence on EVERY sample before calling this controller.
    """
    if sample.get("identity") != identity:
        _deny("STABILITY_PROCESS_IDENTITY_DRIFT")
    owners = sample["owners"]
    if (
        type(sample.get("owner_count")) is not int
        or sample["owner_count"] != 1
        or len(owners) != 1
        or any(owners[0].get(k) != identity[k] for k in ("pid", "start_ticks", "commit"))
    ):
        _deny("STABILITY_ADVISORY_OWNER_DRIFT")
    financial = sample["financial"]
    if set(financial) != {
        "mainnet",
        "permissions",
        "arms",
        "account_arms",
        "queued",
        "running",
    } or any(type(v) is not int or v < 0 or (not technical_retained and v != 0)
             for v in financial.values()):
        _deny("STABILITY_FINANCIAL_GATE_DRIFT")
    if not progressed:
        _deny("CHECKPOINT_PROGRESS_UNVERIFIED")
    ready = sample.get("observer_ready")
    if type(ready) is not bool:
        _deny("STABILITY_STATUS_UNVERIFIED")
    return "STABILITY_READY" if ready else "STABILITY_DEGRADED"


@dataclass
class SignedStabilityWindow:
    """A fresh contiguous window after every transient signed refusal.

    No retries of unknown IPC/EOF, nonflat inventory or structural errors.
    The absolute deadline is never extended. The 90s refusal budget begins
    with the first typed blocked sample and includes the recovery sample.
    """

    started: float
    identity: dict[str, Any]
    last_sample: float | None = None
    blocked_since: float | None = None
    window_started: float | None = None
    boundaries: dict[str, set[datetime]] = field(default_factory=lambda: {"5": set(), "15": set()})
    last_boundaries: dict[str, datetime] = field(default_factory=dict)
    samples: int = 0
    interruptions: int = 0
    accepted: bool = False
    verification_scope: str = "SIGNED"
    timing: ReleaseTiming = field(default_factory=ReleaseTiming)

    def observe(
        self,
        sample: dict[str, Any],
        *,
        monotonic_at: float,
        observed_at: datetime,
        closed_boundaries: dict[str, str],
        progressed: bool,
    ) -> str:
        if self.accepted:
            _deny("STABILITY_ALREADY_ACCEPTED")
        if (
            not math.isfinite(self.started)
            or not math.isfinite(monotonic_at)
            or monotonic_at < self.started
            or (self.last_sample is not None and monotonic_at <= self.last_sample)
        ):
            _deny("STABILITY_CLOCK_INVALID")
        if monotonic_at - self.started >= self.timing.total_seconds:
            _deny("SIGNED_STABILITY_ABSOLUTE_TIMEOUT")
        if (
            self.last_sample is not None
            and monotonic_at - self.last_sample > self.timing.max_sample_gap_seconds
        ):
            _deny("STABILITY_SAMPLE_GAP_UNVERIFIED")
        self.last_sample = monotonic_at
        state = structural_decision(
            sample, self.identity, progressed=progressed,
            technical_retained=self.verification_scope == "NO_ORDER_RETAINED",
        )
        if self.verification_scope == "SIGNED":
            signed = signed_sample_decision(sample["signed"], observed_at=observed_at)
        elif self.verification_scope == "NO_ORDER_RETAINED":
            if "signed" in sample or "recovery_snapshot" in sample:
                _deny("SCOPE_EVIDENCE_MIXED")
            signed = "NOT_CHECKED"
        else:
            _deny("STABILITY_VERIFICATION_SCOPE")
        if set(closed_boundaries) != {"5", "15"}:
            _deny("CLOSED_BOUNDARY_IDENTITY_INVALID")
        current = {tf: _utc(v) for tf, v in closed_boundaries.items()}
        for tf, value in current.items():
            if (
                value.second != 0
                or value.microsecond != 0
                or value.minute % int(tf)
                or value > observed_at
                or (tf in self.last_boundaries and value < self.last_boundaries[tf])
            ):
                _deny("CLOSED_BOUNDARY_REGRESSION_OR_INVALID")
        self.last_boundaries = current
        if (
            self.blocked_since is not None
            and monotonic_at - self.blocked_since >= self.timing.transient_seconds
        ):
            _deny("SIGNED_RECONCILIATION_WAIT_EXPIRED")
        if signed == "WAIT_SIGNED_RECONCILIATION":
            if self.blocked_since is None:
                self.blocked_since = monotonic_at
                self.interruptions += 1
            # No old elapsed time, boundaries or samples survive the interruption.
            self.window_started = None
            self.boundaries = {"5": set(), "15": set()}
            self.samples = 0
            return signed
        if self.blocked_since is not None:
            self.blocked_since = None
        if self.window_started is None:
            # A source-degraded sample is not a new READY baseline.
            if state != "STABILITY_READY":
                return "WAIT_OBSERVER_READY"
            self.window_started = monotonic_at
        for tf, value in current.items():
            self.boundaries[tf].add(value)
        self.samples += 1
        if (
            monotonic_at - self.window_started >= self.timing.stability_seconds
            and state == "STABILITY_READY"
            and len(self.boundaries["5"]) >= 7
            and len(self.boundaries["15"]) >= 3
        ):
            self.accepted = True
            return "STABILITY_ACCEPTED"
        return state

    def receipt(self) -> dict[str, Any]:
        if not self.accepted or self.window_started is None or self.last_sample is None:
            _deny("STABILITY_NOT_ACCEPTED")
        assert self.window_started is not None and self.last_sample is not None
        return {
            "stability_seconds": self.last_sample - self.window_started,
            "stability_samples": self.samples,
            "timing": self.timing.receipt(),
            "signed_interruptions": (self.interruptions
                                     if self.verification_scope == "SIGNED" else None),
            "boundaries": {
                tf: sorted(v.isoformat() for v in values) for tf, values in self.boundaries.items()
            },
        }

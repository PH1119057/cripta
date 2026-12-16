"""R06 PG-only, NO-ORDER published Entry consumer for exactly five P90 symbols.

No Bybit public socket or REST is opened. No EntryExecutionRequest, Exchange
mutation, PAPER proxy or financial permission is created. The old Observer
process must be physically stopped by the release rail before this gated mode
can run. Never run both market decision readers simultaneously.
"""
from __future__ import annotations

import errno
import json
import os
import re
import signal
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

import psycopg

from bybit_workbench.market_data.entry_publication_reader import (
    ClosedRefDiagnostic,
    ClosedRefStructuralError,
    ClosedRefTemporarilyUnavailable,
    EntryPublicationPin,
    EntryPublicationUnavailable,
    ObserverPublicationPending,
    read_entry_publication_pin,
)
from bybit_workbench.market_data.shared_closed_candles import (
    CandleSourceConflict,
    CandleWarmupEndNotProven,
)
from bybit_workbench.universal_entry.engine import UniversalEntryEngine
from bybit_workbench.universal_entry.p90_r06_no_order_state import (
    R06NoOrderStateBlocked,
    advance_symbol,
    dump_symbol,
    restore_symbol,
)
from bybit_workbench.universal_entry.r06_financial_promotion import encode_candidate_fact
from bybit_workbench.universal_entry.p90l90_crossing_fact import p90l90_crossing_fact
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import ALLOWED_SYMBOLS, VERSION
from bybit_workbench.universal_entry.p90l90_scoped_native_codec import original_native_fact
from bybit_workbench.universal_entry.p90l90_scoped_native_dispatch import (
    P90ScopedConsumerBlocked,
    consume_pinned_entry_native_batch,
)
from bybit_workbench.universal_entry.p90l90_scoped_native_source import (
    NativeSourceEvidence,
    NativeSourceProofUnavailable,
    read_scoped_native_source,
    verify_native_producer_code_compatibility,
)
from bybit_workbench.universal_entry.registry import ActivePlanRegistry
from bybit_workbench.universal_entry.runtime_loader import load_active_strategy_bundles
from operations.monitoring.r06_entry_publication_shadow_probe import (
    EXISTING_P90_COLD_COUNTS,
    FIVE,
    verify_current_entry_plan_scope,
)
from operations.monitoring.r06_entry_epoch import R06EpochTransitionBlocked
from operations.monitoring.r06_entry_resume import (
    R06ResumeBlocked,
    bridge_checkpoint_release,
    entry_native_ttls,
    geometry_seed_counts,
    recovery_counts,
    slice_geometry_seed,
)
from operations.monitoring.r06_fresh_entry_boundary import (
    R06FreshCutoverBlocked,
    _require_no_exposure_or_requests,
    bootstrap_future_entry_checkpoints,
    verify_r06_fresh_publication,
)
from operations.monitoring.r06_pinned_seed import (
    R06PinnedSeedBlocked,
    read_pinned_closed_seed,
    scope_geometry_ready,
)

_SOURCE_CHECKOUT = Path("/srv/cripta/source_checkout")
_STRATEGIES = (MAIN_ID, SUB_ID)
_SOURCE = "ms-bybit-mainnet-public-v1"
_FRESH = timedelta(seconds=5)
_MAX_LATE_SIGNAL = timedelta(seconds=5)
_CLOSED_REF_WAIT_SECONDS = 30.0
_DISPATCH_PIN_WAIT_SECONDS = 30.0
_PUBLICATION_AGE_WAIT_SECONDS = 30.0
# Same bounded recovery frequency as the existing systemd unit (300s/3).
_EPOCH_RECOVERY_WINDOW_SECONDS = 300.0
_EPOCH_RECOVERY_LIMIT = 3
_DATETIME_TYPE = datetime

class R06PublishedEntryBlocked(RuntimeError):
    """A no-order PG-only Entry consumer has no verified current contract."""


def _require_publication_wait_budget(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise R06PublishedEntryBlocked("R06_PUBLICATION_AGE_WAIT_EXPIRED")


class _PublicationWaitDB:
    """Keep each SQL statement inside the remaining absolute read budget.

    PostgreSQL 16 statement_timeout is per statement, not per transaction.
    Recompute it before every query in the existing read/decision transaction,
    including nested dispatcher checkpoint updates. No change outside recovery.
    Unrelated cancellations/errors retain their original classification.
    """

    def __init__(self, connection: Any, deadline: float):
        self.connection = connection
        self.deadline = deadline

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        _require_publication_wait_budget(self.deadline)
        remaining_ms = int((self.deadline-time.monotonic())*1000)
        if remaining_ms < 1:
            raise R06PublishedEntryBlocked("R06_PUBLICATION_AGE_WAIT_EXPIRED")
        budget = min(20000, remaining_ms)
        try:
            self.connection.execute(f"SET LOCAL statement_timeout={budget}")
            _require_publication_wait_budget(self.deadline)
            result = self.connection.execute(sql, *args, **kwargs)
        except psycopg.errors.QueryCanceled as exc:
            # SQLSTATE 57014 also covers user cancellation, so do not
            # classify every QueryCanceled as a wait-budget expiration.
            message = exc.diag.message_primary or str(exc)
            if (message == "canceling statement due to statement timeout"
                    and (budget < 20000 or time.monotonic() >= self.deadline)):
                raise R06PublishedEntryBlocked("R06_PUBLICATION_AGE_WAIT_EXPIRED") from exc
            raise
        _require_publication_wait_budget(self.deadline)
        return result

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        _require_publication_wait_budget(self.deadline)
        with self.connection.transaction():
            yield self
            _require_publication_wait_budget(self.deadline)


@contextmanager
def _publication_wait_lookup(connection: Any, deadline: float | None) -> Iterator[Any]:
    """Bound recovery-only SELECTs on the checkpoint owner's connection."""
    if deadline is None:
        yield connection
        return
    _require_publication_wait_budget(deadline)
    with connection.transaction():
        yield _PublicationWaitDB(connection, deadline)
        _require_publication_wait_budget(deadline)
    _require_publication_wait_budget(deadline)


class DispatchPinExpired(R06PublishedEntryBlocked):
    """A previously valid pin expired before the atomic dispatch."""
    def __init__(self, evidence: dict[str, object]):
        super().__init__("R06_DISPATCH_PIN_EXPIRED")
        self.evidence = evidence


class DispatchSourceStale(R06PublishedEntryBlocked):
    """A valid locked source exceeded its existing dispatch freshness bound."""

    def __init__(self, evidence: dict[str, object]):
        super().__init__("R06_DISPATCH_SOURCE_TIMESTAMP_NOT_CURRENT")
        self.evidence = evidence


def _require_current_dispatch_pin(
    pin: EntryPublicationPin, *, source: NativeSourceEvidence, at: datetime,
) -> None:
    # Do not reclassify identity, clock or source changes as an age retry.
    if (not isinstance(pin, EntryPublicationPin)
            or type(pin.publication_id) is not int or pin.publication_id < 1
            or not isinstance(pin.as_of_second, _DATETIME_TYPE)
            or pin.as_of_second.utcoffset() != timedelta(0)
            or at.utcoffset() != timedelta(0)
            or source.session_id != pin.source_session_id
            or source.producer_release_commit != pin.producer_release_commit):
        raise R06PublishedEntryBlocked("R06_DISPATCH_PIN_IDENTITY_INVALID")
    age = at - pin.as_of_second
    if age < timedelta(0):
        raise R06PublishedEntryBlocked("R06_DISPATCH_PIN_CLOCK_INVALID")
    if age > _FRESH:
        raise DispatchPinExpired({
            "publication_id": pin.publication_id,
            "source_session_id": pin.source_session_id,
            "producer_release_commit": pin.producer_release_commit,
            "as_of_second": pin.as_of_second.isoformat(),
            "observed_at": at.isoformat(),
            "age_seconds": age.total_seconds(),
            "max_age_seconds": _FRESH.total_seconds(),
        })


class ClosedRefWaitExpired(R06PublishedEntryBlocked):
    def __init__(self, diagnostics: dict[str, object]):
        super().__init__("R06_CLOSED_REF_WAIT_EXPIRED")
        self.diagnostics = diagnostics


class ClosedRefWait:
    """Process-local wait; never owns, advances or recreates a DB checkpoint."""

    def __init__(self) -> None:
        self.started: float | None = None
        self.started_at: datetime | None = None
        self.first_publication_id: int | None = None
        self.last: ClosedRefDiagnostic | None = None
        self.first_scopes: tuple[ClosedRefDiagnostic, ...] = ()
        self.last_scopes: tuple[ClosedRefDiagnostic, ...] = ()

    def evidence(self, now: float) -> dict[str, object]:
        assert self.started is not None and self.started_at is not None
        assert self.last is not None
        return {
            **asdict(self.last),
            "first_publication_id": self.first_publication_id,
            "wait_started_at": self.started_at.isoformat(),
            "wait_elapsed_seconds": round(max(0.0, now-self.started), 3),
            "first_missing_scopes": [asdict(d) for d in self.first_scopes],
            "last_missing_scopes": [asdict(d) for d in self.last_scopes],
        }

    def record(self, exc: ClosedRefTemporarilyUnavailable, *,
               epoch: str, now: float, at: datetime) -> dict[str, object]:
        first = exc.diagnostics[0]
        if first.source_session_id != epoch or any(
            d.source_session_id != epoch or d.publication_id != first.publication_id
            for d in exc.diagnostics
        ):
            raise R06PublishedEntryBlocked("R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT")
        if self.started is None:
            publication_at = datetime.fromisoformat(first.publication_as_of)
            age = (at-publication_at).total_seconds()
            if age < 0:
                raise R06PublishedEntryBlocked("R06_CLOSED_REF_WAIT_CLOCK_INVALID")
            self.started = now-age
            self.started_at = publication_at
            self.first_publication_id = first.publication_id
            self.first_scopes = exc.diagnostics
        elif self.last is not None and first.publication_id < self.last.publication_id:
            raise R06PublishedEntryBlocked("R06_CLOSED_REF_PUBLICATION_REGRESSION")
        self.last = first
        self.last_scopes = exc.diagnostics
        evidence = self.evidence(now)
        if now-self.started >= _CLOSED_REF_WAIT_SECONDS:
            raise ClosedRefWaitExpired(evidence)
        return evidence

    def recovered(self, pin: EntryPublicationPin, *, now: float) -> dict[str, object] | None:
        if self.started is None:
            return None
        assert self.last is not None
        if pin.source_session_id != self.last.source_session_id:
            raise R06PublishedEntryBlocked("R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT")
        if pin.publication_id <= self.last.publication_id:
            raise R06PublishedEntryBlocked("R06_CLOSED_REF_PUBLICATION_REGRESSION")
        evidence = self.evidence(now)
        if now-self.started >= _CLOSED_REF_WAIT_SECONDS:
            raise ClosedRefWaitExpired(evidence)
        self.started = None
        self.started_at = None
        self.first_publication_id = None
        self.last = None
        self.first_scopes = ()
        self.last_scopes = ()
        return evidence


def _log_closed_ref(event: str, evidence: dict[str, object]) -> None:
    # All fields originate from validated identifiers, fixed predicates
    # and timestamps. No DB/provider payload or credentials.
    print("R06_CLOSED_REF_EVENT " + json.dumps(
        {"event": event, **evidence}, sort_keys=True,
    ), flush=True)


_UNKNOWN_FAILURE = "R06_UNCLASSIFIED_RUNTIME_EXCEPTION"
# A typed proof rejection is a known BLOCKED condition, not an unknown crash.
# Only the narrower retry table below may authorize a process restart.
_PROOF_FAILURE_TYPES = (
    R06PublishedEntryBlocked, EntryPublicationUnavailable, R06FreshCutoverBlocked,
    R06ResumeBlocked, R06PinnedSeedBlocked, R06NoOrderStateBlocked, R06EpochTransitionBlocked,
    P90ScopedConsumerBlocked,
)
# The unchanged engine exposes these exact structural refusals as RuntimeError.
# They are known terminal reasons, NEVER retryable based on the message.
_KNOWN_ENGINE_RUNTIME_REASONS = frozenset({
    "P90L90_PRECOMPUTED_CANDIDATE_FINGERPRINT_INVALID",
    "P90L90_PRECOMPUTED_CAUSAL_TIME_INVALID",
    "P90L90_PRECOMPUTED_EXACT_ONE_STRATEGY_REQUIRED",
    "P90L90_PRECOMPUTED_NATIVE_PROVENANCE_INVALID",
    "P90L90_PRECOMPUTED_REAL_ADMISSION_FORBIDDEN",
    "P90L90_PRECOMPUTED_SOURCE_OR_PLAN_INVALID",
    "P90L90_PRECOMPUTED_STATE_TIME_MISSING",
    "P90L90_REAL_NATIVE_ADMISSION_NOT_VERIFIED",
    "P90L90_REAL_NATIVE_CURSOR_REQUIRED",
    "P90L90_REAL_NATIVE_TP_FACT_INVALID",
    "P90L90_REAL_NATIVE_TP_FACT_MISSING",
    "P90L90_SOURCE_ONLY_FINANCIAL_INPUT_FORBIDDEN",
    "P90L90_SOURCE_ONLY_NATIVE_CURSOR_REQUIRED",
    "P90L90_SOURCE_ONLY_SCOPE_OR_ADMISSION_INVALID",
})
_RETRYABLE_WORKER_REASONS = frozenset({
    "R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT",
    "R06_SOURCE_EPOCH_UNAVAILABLE",
    "R06_DISPATCH_PIN_WAIT_EXPIRED",
    "R06_PUBLICATION_AGE_WAIT_EXPIRED",
    "R06_NEW_5M_BOOTSTRAP_TIMEOUT",
})
_CONNECT_RETRY_SQLSTATES = frozenset({
    "08001", "08003", "08006", "53300", "57P01", "57P02", "57P03",
})


def _worker_block_code(exc: BaseException) -> str:
    """Sanitized typed reason; arbitrary exception text cannot grant recovery."""
    if isinstance(exc, psycopg.errors.SerializationFailure):
        return "R06_PG_SERIALIZATION_CONFLICT"
    if isinstance(exc, psycopg.errors.DeadlockDetected):
        return "R06_PG_DEADLOCK"
    if isinstance(exc, psycopg.Error):
        state = exc.sqlstate
        if isinstance(state, str) and re.fullmatch(r"[A-Z0-9]{5}", state):
            return "R06_PG_SQLSTATE_" + state
        return _UNKNOWN_FAILURE
    if isinstance(exc, NativeSourceProofUnavailable):
        return "R06_NATIVE_SOURCE_CONTRACT_UNVERIFIED"
    if isinstance(exc, CandleSourceConflict):
        return "R06_CANDLE_SOURCE_CONFLICT"
    if isinstance(exc, CandleWarmupEndNotProven):
        return "R06_CANDLE_WARMUP_END_NOT_PROVEN"
    if isinstance(exc, OSError) and isinstance(exc.errno, int) and exc.errno in errno.errorcode:
        return "R06_OS_" + errno.errorcode[exc.errno]
    if isinstance(exc, TimeoutError):
        return "R06_RUNTIME_TIMEOUT"
    if type(exc) is RuntimeError and str(exc) in _KNOWN_ENGINE_RUNTIME_REASONS:
        return str(exc)
    if isinstance(exc, _PROOF_FAILURE_TYPES):
        code = str(exc).split(":", 1)[0]
        if re.fullmatch(r"(?:R06|P90|P90L90)_[A-Z0-9_]{1,100}", code):
            return code
    return _UNKNOWN_FAILURE


def _bootstrap_transient_retryable(
    exc: BaseException, *, detached_at: datetime, observed_at: datetime,
) -> bool:
    """Wait only for fresh evidence BEFORE the first no-order decision cursor.

    The existing 10-minute future-5m bootstrap budget is reused. No stale
    publication is accepted, no H9/ATR defaults change, and no financial
    action or new source reader is introduced.
    """
    if not timedelta(0) <= observed_at-detached_at <= timedelta(minutes=10):
        return False
    if isinstance(exc, ClosedRefStructuralError):
        return False
    if isinstance(exc, (EntryPublicationUnavailable, psycopg.errors.SerializationFailure)):
        return True
    if (
        isinstance(exc, R06PublishedEntryBlocked)
        and str(exc) == "R06_SOURCE_EPOCH_UNAVAILABLE"
    ):
        return True
    return (
        isinstance(exc, R06FreshCutoverBlocked)
        and str(exc) in {
            "R06_NEW_PUBLICATION_UNVERIFIED",
            "R06_START_PUBLICATION_STALE_OR_CHANGED",
            "R06_FUTURE_CLOSED_BOUNDARY_NOT_REACHED",
            "R06_5M_CLOSED_BOUNDARY_NOT_COMMON",
        }
    )

def _worker_exit_status(
    exc: BaseException, *, rollback_proven: bool = False, before_owner: bool = False,
) -> int:
    """42 unknown; 43 bounded safe retry; 44 known blocked/reconcile.

    A known reason is not permission to restart. In particular a DB connection
    loss after acquiring the owner may have an unknown transaction outcome.
    A fresh process must reprove all existing ownership and cursor gates.
    """
    code = _worker_block_code(exc)
    if isinstance(exc, ClosedRefWaitExpired):
        return 43
    if (isinstance(exc, R06PublishedEntryBlocked)
            and code in _RETRYABLE_WORKER_REASONS):
        return 43
    if (isinstance(exc, (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected))
            and rollback_proven):
        return 43
    if (isinstance(exc, psycopg.Error) and before_owner
            and exc.sqlstate in _CONNECT_RETRY_SQLSTATES):
        return 43
    return 42 if code == _UNKNOWN_FAILURE else 44


def _connections_idle(*connections: Any) -> bool:
    return all(getattr(getattr(c, "info", None), "transaction_status", None)
               == psycopg.pq.TransactionStatus.IDLE for c in connections)



def _bundles(connection: Any) -> tuple[Any, ...]:
    rows = tuple(
        b for b in load_active_strategy_bundles(connection)
        if b.card.scope.to_dict().get("kind") != "OWNER_FULL_CONTOUR_DIAGNOSTIC"
    )
    if (
        len(rows) != 2
        or {b.card.strategy_id for b in rows} != set(_STRATEGIES)
        or any(
            b.card.strategy_version != VERSION
            or frozenset(b.card.symbols) != ALLOWED_SYMBOLS[b.card.strategy_id]
            or frozenset(b.entry_plan.symbols) != ALLOWED_SYMBOLS[b.card.strategy_id]
            for b in rows
        )
    ):
        raise R06PublishedEntryBlocked("R06_PG_ONLY_LEGACY_OR_ORDINARY_OWNER_PRESENT")
    return tuple(sorted(rows, key=lambda b: b.card.strategy_id))

def _exact_scope_identity(bundle: Any) -> tuple[object, ...]:
    return (
        bundle.card.strategy_id,
        bundle.card.strategy_version,
        bundle.card.strategy_config_fingerprint,
        bundle.entry_plan.entry_plan_fingerprint,
        bundle.exit_plan.exit_plan_fingerprint,
        bundle.activation.activation_id,
        bundle.activation.enabled,
        bundle.activation.enabled_at,
    )


def _engines(bundles: tuple[Any, ...]) -> dict[str, UniversalEntryEngine]:
    engines = {}
    for b in bundles:
        registry = ActivePlanRegistry()
        registry.register_card(b.card)
        if registry.activate(b.activation) != b.entry_plan:
            raise R06PublishedEntryBlocked("R06_P90_ENTRY_PLAN_REBUILD_DRIFT")
        engines[b.card.strategy_id] = UniversalEntryEngine(registry)
    return engines

def _one_pin(readonly: Any, *, at: datetime, loaded: str,
             publication_wait_deadline: float | None = None,
             expected_session: str | None = None,
             expected_producer: str | None = None) -> tuple[
    EntryPublicationPin, dict[str, dict[str, tuple[Any, ...]]], frozenset[str],
]:
    _require_publication_wait_budget(publication_wait_deadline)
    with readonly.transaction():
        readonly.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        readonly.execute("SET LOCAL statement_timeout=20000")
        db = (readonly if publication_wait_deadline is None else
              _PublicationWaitDB(readonly, publication_wait_deadline))
        if verify_current_entry_plan_scope(db) != FIVE:
            raise R06PublishedEntryBlocked("R06_PLAN_SCOPE_UNVERIFIED")
        sessions = db.execute(
            "SELECT source_session_id,producer_release_commit "
            "FROM analytics.native_public_trade_source_sessions "
            "WHERE market_source_id=%s AND state='ACTIVE' "
            "ORDER BY subscribed_at DESC LIMIT 2",
            (_SOURCE,),
        ).fetchall()
        if not sessions:
            raise R06PublishedEntryBlocked("R06_SOURCE_EPOCH_UNAVAILABLE")
        if len(sessions) != 1:
            raise R06PublishedEntryBlocked("R06_SOURCE_EPOCH_AMBIGUOUS")
        if publication_wait_deadline is not None and (
            sessions[0][0] != expected_session or sessions[0][1] != expected_producer
        ):
            raise R06PublishedEntryBlocked("R06_PUBLICATION_AGE_RECOVERY_IDENTITY_INVALID")
        accepted = verify_native_producer_code_compatibility(
            source_checkout=_SOURCE_CHECKOUT,
            claimed_producer_commit=sessions[0][1],
            loaded_consumer_commit=loaded,
        )
        pin = read_entry_publication_pin(
            db, observed_at=at, accepted_producer_commits=accepted,
            max_publication_age=_FRESH, symbols=FIVE, intervals=("5", "15"),
            observer_closed_ref_wait=True,
        )
        if pin.source_session_id != sessions[0][0]:
            raise R06PublishedEntryBlocked("R06_MIXED_SOURCE_EPOCH")
        history = {
            sym: read_pinned_closed_seed(
                db, pin=pin, symbol=sym,
                required_counts=recovery_counts(
                    db, session=pin.source_session_id, symbol=sym,
                    closed_at=datetime.fromisoformat(pin.closed_refs[sym]["5"]),
                    counts=dict(EXISTING_P90_COLD_COUNTS),
                    closed_refs=pin.closed_refs[sym],
                ),
            ) for sym in FIVE
        }
    _require_publication_wait_budget(publication_wait_deadline)
    return pin, history, accepted

def _checkpoints(
    writer: Any, *, pin: EntryPublicationPin, allow_new_epoch: bool = False,
) -> tuple[Any, ...]:
    rows = writer.execute(
        "SELECT strategy_id,strategy_version,source_session_id,"
        "consumer_release_commit,bootstrap_publication_id,causal_state "
        "FROM strategy_entry.p90_scoped_native_consumer_checkpoints "
        "WHERE source_session_id=%s ORDER BY strategy_id",
        (pin.source_session_id,),
    ).fetchall()
    if not rows:
        historical = writer.execute(
            "SELECT count(*) FROM strategy_entry.p90_scoped_native_consumer_checkpoints"
        ).fetchone()
        if historical != (0,):
            if not allow_new_epoch:
                raise R06PublishedEntryBlocked("R06_OLD_ENTRY_EPOCH_REQUIRES_EXPLICIT_BRIDGE")
            from operations.monitoring.r06_entry_epoch import prior_epoch

            prior_epoch(writer, pin.source_session_id)
        return ()
    if (
        len(rows) != 2 or {r[0] for r in rows} != set(_STRATEGIES)
        or any(r[1] != VERSION or r[2] != pin.source_session_id
               or not isinstance(r[4], int) or not isinstance(r[5], dict)
               or r[5].get("version") != 1 for r in rows)
    ):
        raise R06PublishedEntryBlocked("R06_EXISTING_DECISION_EPOCH_MISMATCH")
    return tuple(rows)

def _operator_geometry_projection(automata: dict[str, Any]) -> dict[str, dict[str, object]]:
    """Exact existing causal state projected for UI; no decision computation.

    This representation is bound to the same fingerprint as by_symbol and is
    committed together with the source-only automaton, never by Dashboard.
    """
    projection: dict[str, dict[str, object]] = {}
    fields = (
        "l53_low_raw", "l53_high_raw",
        "h9_5m_low_raw", "h9_5m_high_raw",
        "h9_15m_low_raw", "h9_15m_high_raw",
        "working_width_pct", "previous_seven_day_median",
        "long_depth_pct", "short_depth_pct",
    )
    for symbol, automaton in automata.items():
        causal = automaton.state
        if causal is None or automaton.previous_price is None:
            continue
        projection[symbol] = {
            "effective_at": causal.effective_at.isoformat(),
            "geometry_fingerprint": dump_symbol(automaton)["geometry_fingerprint"],
            **{
                field: None if getattr(causal, field) is None
                else str(getattr(causal, field))
                for field in fields
            },
        }
    return projection


def _locked_dispatch_at(
    writer: Any, *, pin: EntryPublicationPin, source: NativeSourceEvidence,
    at: datetime,
) -> datetime:
    """Freeze the existing source row before sampling the dispatch clock.

    This observer-only fix preserves the shared consumer ABI and the
    existing lock order (checkpoint, then source row). The outer writer
    transaction owns this lock through both scopes' commit or rollback.
    """
    source_lock_started = time.monotonic()
    row = writer.execute(
        "SELECT state,producer_release_commit,ended_at,last_accepted_at "
        "FROM analytics.native_public_trade_source_sessions "
        "WHERE source_session_id=%s AND market_source_id=%s FOR SHARE",
        (source.session_id, source.market_source_id),
    ).fetchone()
    if row is None or row[:3] != ("ACTIVE", source.producer_release_commit, None):
        raise R06PublishedEntryBlocked("R06_DISPATCH_SOURCE_IDENTITY_CHANGED")
    clock = writer.execute("SELECT clock_timestamp()").fetchone()
    if (clock is None or not isinstance(clock[0], _DATETIME_TYPE)
            or clock[0].utcoffset() != timedelta(0) or clock[0] < at):
        raise R06PublishedEntryBlocked("R06_DISPATCH_SOURCE_CLOCK_INVALID")
    observed = clock[0]
    if not isinstance(row[3], _DATETIME_TYPE) or row[3].utcoffset() is None:
        raise R06PublishedEntryBlocked("R06_DISPATCH_SOURCE_TIMESTAMP_NOT_CURRENT")
    accepted_at = row[3].astimezone(UTC)
    source_age = observed - accepted_at
    if source_age < timedelta(seconds=-2):
        raise R06PublishedEntryBlocked("R06_DISPATCH_SOURCE_TIMESTAMP_NOT_CURRENT")
    if source_age > timedelta(seconds=30):
        # A structurally valid, locked source can age between readiness and
        # dispatch. Do not admit this pin, advance either cursor or extend TTL.
        # The existing bounded dispatch recovery must re-read a newer pin.
        raise DispatchSourceStale({
            "publication_id": pin.publication_id,
            "source_session_id": pin.source_session_id,
            "producer_release_commit": pin.producer_release_commit,
            "as_of_second": pin.as_of_second.isoformat(),
            "observed_at": observed.isoformat(),
            "last_accepted_at": accepted_at.isoformat(),
            "age_seconds": (observed - pin.as_of_second).total_seconds(),
            "source_age_seconds": source_age.total_seconds(),
            "max_source_age_seconds": 30,
            "source_lock_and_clock_ms": round((time.monotonic()-source_lock_started)*1000, 3),
        })
    try:
        _require_current_dispatch_pin(pin, source=source, at=observed)
    except DispatchPinExpired:
        print("R06_DISPATCH_SOURCE_LOCK_TIMING " + json.dumps({
            "publication_id": pin.publication_id,
            "source_session_id": pin.source_session_id,
            "source_lock_and_clock_ms": round((time.monotonic()-source_lock_started)*1000, 3),
        }, sort_keys=True), flush=True)
        raise
    return observed


def _observe_one(
    writer: Any, *, pin: EntryPublicationPin, history: dict[str, dict[str, tuple[Any, ...]]],
    source: Any, bundle: Any, engine: UniversalEntryEngine,
    loaded: str, at: datetime, publication_wait_deadline: float | None = None,
) -> int:
    _require_publication_wait_budget(publication_wait_deadline)
    name = bundle.card.strategy_id
    checkpoint_lock_started = time.monotonic()
    saved = writer.execute(
        "SELECT causal_state,last_publication_id,bootstrap_source_at FROM "
        "strategy_entry.p90_scoped_native_consumer_checkpoints "
        "WHERE strategy_id=%s AND strategy_version=%s AND source_session_id=%s FOR UPDATE",
        (name, VERSION, pin.source_session_id),
    ).fetchone()
    checkpoint_lock_ms = round((time.monotonic()-checkpoint_lock_started)*1000, 3)
    if saved is None or not isinstance(saved[0], dict):
        raise R06PublishedEntryBlocked("R06_DURABLE_ENTRY_CAUSAL_STATE_MISSING")
    stored = saved[0]
    if stored.get("version") != 1 or not isinstance(stored.get("by_symbol"), dict):
        raise R06PublishedEntryBlocked("R06_DURABLE_ENTRY_CAUSAL_SCHEMA_DRIFT")
    original = stored["by_symbol"]
    if not set(original) <= set(ALLOWED_SYMBOLS[name]):
        raise R06PublishedEntryBlocked("R06_DURABLE_ENTRY_CAUSAL_SYMBOL_DRIFT")
    automata: dict[str, Any] = {}
    seed_counts = {}
    for sym in ALLOWED_SYMBOLS[name]:
        raw = original.get(sym)
        seed_counts[sym] = geometry_seed_counts(stored, sym, saved[2])
        exact = history[sym] if raw is None else slice_geometry_seed(
            history[sym], at=datetime.fromisoformat(raw["geometry_at"]),
            counts=seed_counts[sym],
        )
        automata[sym] = restore_symbol(
            raw, five=exact["5"], fifteen=exact["15"],
            published_closed_at=datetime.fromisoformat(pin.closed_refs[sym]["5"]),
        )
    new_count = 0
    fresh = at
    seed_windows: dict[tuple[str, datetime], dict[str, tuple[Any, ...]]] = {}
    def evaluate(event: Any, publication_id: int) -> None:
        nonlocal new_count
        _require_publication_wait_budget(publication_wait_deadline)
        sym = event.symbol
        if sym not in automata or publication_id != pin.publication_id:
            raise R06PublishedEntryBlocked("R06_PUBLICATION_SYMBOL_OR_ID_MISMATCH")
        closed_at = datetime.fromisoformat(pin.closed_refs[sym]["5"])
        fact, cursor = original_native_fact(event)
        boundary = event.event_at.replace(
            minute=event.event_at.minute//5*5, second=0, microsecond=0,
        )
        previous_geometry = automata[sym].state
        window_key = (sym, boundary)
        if window_key not in seed_windows:
            seed_windows[window_key] = slice_geometry_seed(
                history[sym], at=boundary, counts=dict(EXISTING_P90_COLD_COUNTS),
            )
        exact = seed_windows[window_key]
        crossing = advance_symbol(
            automata[sym], price=event.price, event_at=event.event_at,
            five=exact["5"], fifteen=exact["15"],
            published_closed_at=closed_at,
        )
        if previous_geometry is not automata[sym].state:
            seed_counts[sym] = dict(EXISTING_P90_COLD_COUNTS)
        # Late original events are used ONLY to reconstruct the immutable
        # causal automaton. Never backdate any EntrySignal/decision.
        if not timedelta(0) <= fresh-event.event_at <= _MAX_LATE_SIGNAL:
            return
        for candidate in crossing:
            geometry = automata[sym].state
            if geometry is None:
                raise R06PublishedEntryBlocked("R06_CANDIDATE_GEOMETRY_MISSING")
            signal_fact = p90l90_crossing_fact(
                entry_plan_fingerprint=bundle.entry_plan.entry_plan_fingerprint,
                source_fact=fact, crossing=candidate, geometry=geometry,
            )
            evaluations = engine.process(
                signal_fact, proven_p90_native_cursor=cursor,
                p90_source_only_candidate=True,
                allow_new_signals=True, account_ref="BYBIT:UNIFIED",
            )
            for item in evaluations:
                if (
                    item.decision is not None or item.execution_request is not None
                    or item.notifications or item.account_outcomes
                    or item.signal.strategy_id != name
                    or item.signal.entry_plan_fingerprint
                       != bundle.entry_plan.entry_plan_fingerprint
                ):
                    raise R06PublishedEntryBlocked("R06_FINANCIAL_OR_CROSS_PLAN_EFFECT_FORBIDDEN")
                _require_publication_wait_budget(publication_wait_deadline)
                writer.execute(
                    "INSERT INTO strategy_entry.p90_r06_publication_observations "
                    "(strategy_id,strategy_version,source_session_id,"
                    "frame_number,frame_index,native_exec_id,publication_id,"
                    "signal_id,symbol,direction,event_at,candidate_fact) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb) "
                    "ON CONFLICT DO NOTHING",
                    (name, VERSION, pin.source_session_id,
                     event.frame_number,event.frame_index,event.exec_id,
                     publication_id,item.signal.signal_id,sym,
                     item.signal.direction.value,event.event_at,
                     encode_candidate_fact(signal_fact)),
                )
                new_count += 1
    _require_publication_wait_budget(publication_wait_deadline)
    # Sample time only after the row is locked; the existing dispatcher
    # re-locks the same row and checks the original TTLs and exact lineage.
    try:
        dispatch_at = _locked_dispatch_at(writer, pin=pin, source=source, at=at)
    except DispatchPinExpired:
        print("R06_DISPATCH_SCOPE_TIMING " + json.dumps({
            "publication_id": pin.publication_id, "strategy_id": name,
            "checkpoint_lock_ms": checkpoint_lock_ms,
            "pre_dispatch_scope_ms": round((time.monotonic()-checkpoint_lock_started)*1000, 3),
        }, sort_keys=True), flush=True)
        raise
    fresh = dispatch_at
    _require_publication_wait_budget(publication_wait_deadline)
    try:
        consumed = consume_pinned_entry_native_batch(
            writer, publication_pin=pin, max_publication_age=_FRESH, source=source,
            strategy_id=name, strategy_version=VERSION,
            entry_plan_fingerprint=bundle.entry_plan.entry_plan_fingerprint,
            exit_plan_fingerprint=bundle.exit_plan.exit_plan_fingerprint,
            consumer_release_commit=loaded, observed_at=dispatch_at,
            max_evidence_age=timedelta(seconds=30),
            on_publication_trade=evaluate,
        )
    except P90ScopedConsumerBlocked as exc:
        # The shared dispatcher refused BEFORE its first callback and rolled
        # back its savepoint. Keep its bytes and cohort digest unchanged.
        # Only the exact age/clock refusal can be reconsidered; independently
        # prove the SAME pin is expired using a new valid database clock.
        # No decision is accepted here. The outer transaction must roll back
        # both scopes before the existing bounded retry obtains a newer pin.
        if str(exc) != "P90_SCOPED_PUBLICATION_STALE_BEFORE_DECISION":
            raise
        _require_publication_wait_budget(publication_wait_deadline)
        clock = writer.execute("SELECT clock_timestamp()").fetchone()
        if (clock is None or not isinstance(clock[0], _DATETIME_TYPE)
                or clock[0].utcoffset() != timedelta(0)
                or clock[0] < dispatch_at):
            raise
        _require_current_dispatch_pin(pin, source=source, at=clock[0])
        # A fresh pin or unproved clock cannot be reclassified as expiry.
        raise
    # A sibling projection preserves version=1 by_symbol recovery semantics.
    operator_geometry = _operator_geometry_projection(automata)
    serialized = {
        "operator_geometry": operator_geometry,
        "version": 1,
        "seed_counts_by_symbol": {sym: seed_counts[sym] for sym, state in automata.items()
                                  if state.previous_price is not None},
        "by_symbol": {sym: dump_symbol(state) for sym, state in automata.items()
                      if state.previous_price is not None},
    }
    # Even an idle publication is an explicitly processed immutable view.
    # Advancing its ID without moving native cursor is safe ONLY after the
    # pinned dispatcher proved there were no published native rows to commit.
    expected_id = pin.publication_id if consumed else saved[1]
    _require_publication_wait_budget(publication_wait_deadline)
    result = writer.execute(
        "UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints "
        "SET causal_state=%s::jsonb,last_publication_id=%s,checked_at=clock_timestamp() "
        "WHERE strategy_id=%s AND strategy_version=%s AND source_session_id=%s "
        "AND last_publication_id=%s",
        (json.dumps(serialized,sort_keys=True),pin.publication_id,
         name,VERSION,pin.source_session_id,expected_id),
    )
    if result.rowcount != 1:
        raise R06PublishedEntryBlocked("R06_ENTRY_ATOMIC_CAUSAL_STATE_CAS_FAILED")
    return new_count

def _process_publication(
    writer: Any, *, pin: EntryPublicationPin,
    history: dict[str, dict[str, tuple[Any, ...]]], bundles: tuple[Any, ...],
    engines: dict[str, Any], commits: frozenset[str], loaded: str,
    ttls: dict[str, timedelta], publication_wait_deadline: float | None = None,
) -> tuple[int, dict[str, str]]:
    """Keep quiet/stale scopes stationary; never kill an unrelated scope.

    Native freshness is source-readiness, not the independent 5s publication
    or new-signal gate. Identity/epoch/journal failures remain hard failures.
    """
    signals = 0
    blocked: dict[str, str] = {}
    _require_publication_wait_budget(publication_wait_deadline)
    with writer.transaction():
        db = (writer if publication_wait_deadline is None else
              _PublicationWaitDB(writer, publication_wait_deadline))
        # R06 remains SOURCE_ONLY/NO-ORDER, but after its future-only cursor is
        # established it must coexist with the separate Universal Entry
        # financial owner. The no-arm/no-exposure requirement is a cutover
        # gate, not a permanent prohibition on downstream Entry lifecycle.
        for bundle in bundles:
            _require_publication_wait_budget(publication_wait_deadline)
            name = bundle.card.strategy_id
            symbols = tuple(sorted(ALLOWED_SYMBOLS[name]))
            at = datetime.now(UTC)
            source = read_scoped_native_source(
                db, symbols=symbols, accepted_producer_commits=commits,
                observed_at=at, max_lag=min(ttls[sym] for sym in symbols),
            )
            if not source.ready:
                failures = {e.reason for e in source.by_symbol.values() if not e.ready}
                if failures == {"NATIVE_SOURCE_CURSOR_NOT_FRESH"}:
                    blocked[name] = "NATIVE_SOURCE_CURSOR_NOT_FRESH"
                    continue
                raise R06PublishedEntryBlocked("R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT:"+name)
            from operations.monitoring.r06_entry_resume import scope_waits_at_bootstrap

            if scope_waits_at_bootstrap(
                db, pin=pin, strategy=name, version=VERSION, symbols=symbols,
            ):
                blocked[name] = "R06_SCOPE_AWAITING_POST_BOOTSTRAP_NATIVE_EVENT"
                continue
            if not scope_geometry_ready(pin, symbols):
                blocked[name] = "R06_SCOPE_AWAITING_CONFIRMED_CANDLE"
                continue
            _require_publication_wait_budget(publication_wait_deadline)
            _require_current_dispatch_pin(pin, source=source, at=at)
            signals += _observe_one(
                db, pin=pin, history=history, source=source, bundle=bundle,
                engine=engines[name], loaded=loaded, at=at,
                **({"publication_wait_deadline": publication_wait_deadline}
                   if publication_wait_deadline is not None else {}),
            )
        # Both strategy updates are in this transaction. An expired wait
        # rolls back the whole batch instead of advancing either cursor.
        _require_publication_wait_budget(publication_wait_deadline)
    return signals, blocked


def _published_r06_observer_state(
    blocked: dict[str, str], strategy_ids: tuple[str, ...],
) -> str:
    """A stopped *strategy* is not a stopped shared R06 publisher.

    _process_publication has already suppressed every affected candidate;
    no synthetic trade or stale Entry is admitted. Keep other strategies
    running while at least one is causally current. An unavailable/ambiguous
    global source or every strategy blocked remains not-ready.
    """
    expected = set(strategy_ids)
    benign = {
        "NATIVE_SOURCE_CURSOR_NOT_FRESH",
        "R06_SCOPE_AWAITING_POST_BOOTSTRAP_NATIVE_EVENT",
        "R06_SCOPE_AWAITING_CONFIRMED_CANDLE",
    }
    if (
        not expected or len(expected) != len(strategy_ids)
        or not set(blocked).issubset(expected)
        or not set(blocked.values()).issubset(benign)
    ):
        return "R06_PG_NO_ORDER_DEGRADED"
    # All strategies can be locally waiting during a quiet market. This
    # state is ONLY reached after a current immutable MarketPublication pin;
    # no stale candidate is emitted, and independent FLAT/OPEN Exit proofs
    # remain mandatory for the financial gate.
    return "R06_PG_NO_ORDER_SOURCE_ONLY"


def _has_durable_decision_checkpoint(writer: Any) -> bool:
    row = writer.execute(
        "SELECT count(*) FROM strategy_entry.p90_scoped_native_consumer_checkpoints "
        "WHERE strategy_id=ANY(%s) AND strategy_version=%s",
        (list(_STRATEGIES), VERSION),
    ).fetchone()
    if (
        row is None
        or type(row[0]) is not int
        or row[0] < 0
    ):
        raise R06PublishedEntryBlocked("R06_DECISION_CHECKPOINT_EXISTENCE_UNVERIFIED")
    return row[0] > 0


def _existing_closed_ref_wait_checkpoint(writer: Any, epoch: str) -> int | None:
    """Recognize two existing durable cursors, without adopting or moving them.

    A process restart must not turn a post-checkpoint closed-ref outage into
    the ten-minute NEW-epoch bootstrap wait. No old epoch can satisfy this
    same-session read.
    """
    rows = writer.execute(
        "SELECT strategy_id,strategy_version,source_session_id,"
        "bootstrap_publication_id,last_publication_id,causal_state "
        "FROM strategy_entry.p90_scoped_native_consumer_checkpoints "
        "WHERE source_session_id=%s ORDER BY strategy_id", (epoch,),
    ).fetchall()
    if not rows:
        return None
    if (len(rows) != 2 or {r[0] for r in rows} != set(_STRATEGIES)
            or any(r[1] != VERSION or r[2] != epoch
                   or type(r[3]) is not int or type(r[4]) is not int
                   or not 0 < r[3] <= r[4]
                   or not isinstance(r[5], dict) or r[5].get("version") != 1
                   for r in rows)):
        raise R06PublishedEntryBlocked("R06_EXISTING_DECISION_EPOCH_MISMATCH")
    return max(r[4] for r in rows)


def _runtime_actor_verified() -> bool:
    """Verify the pinned component actor, or the unchanged legacy owner."""
    component_root = os.environ.get("CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT")
    try:
        if component_root is None:
            return os.geteuid() == os.stat("/srv/cripta/runtime/current").st_uid
        import pwd
        import stat

        loaded = os.environ.get("CRIPTA_RELEASE_COMMIT", "")
        root = Path(component_root)
        expected = Path("/srv/cripta/components/entry_observer/releases") / loaded
        marker = root / "COMPONENT_INSTALLED_COMMIT"
        st = root.lstat()
        ms = marker.lstat()
        actor = pwd.getpwnam("cripta")
        return (
            re.fullmatch(r"[0-9a-f]{40}", loaded) is not None
            and root == expected and root.resolve() == root
            and Path(__file__).resolve() == root / "operations/monitoring/r06_pg_only_entry.py"
            and Path.cwd() == root and os.geteuid() == actor.pw_uid
            and stat.S_ISDIR(st.st_mode) and st.st_uid == 0
            and st.st_gid == actor.pw_gid and stat.S_IMODE(st.st_mode) == 0o550
            and stat.S_ISREG(ms.st_mode) and ms.st_uid == 0
            and ms.st_gid == actor.pw_gid and stat.S_IMODE(ms.st_mode) == 0o440
            and marker.read_text(encoding="ascii").strip() == loaded
        )
    except (OSError, AttributeError, KeyError, ImportError, ValueError):
        return False


def _require_exclusive_systemd_owner() -> None:
    """Only the SAME unit that owned old WS can replace its Entry reader.

    The service manager waits for old unit cgroup teardown before launching
    the new ExecStart. Running this script from a shell is not a cutover.
    """
    try:
        scope = Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError as exc:
        raise R06PublishedEntryBlocked("R06_SINGLE_UNIT_IDENTITY_UNAVAILABLE") from exc
    if (
        not _runtime_actor_verified()
        or not os.environ.get("INVOCATION_ID")
        or "/system.slice/cripta-universal-entry-observer.service" not in scope
    ):
        raise R06PublishedEntryBlocked("R06_OLD_ENTRY_SERVICE_EXCLUSIVITY_NOT_PROVEN")


def _failure_origin(exc: BaseException) -> list[dict[str, object]]:
    """Only trusted source coordinates; never log exception arguments or locals."""
    root = Path(__file__).resolve().parents[2]
    frames: list[dict[str, object]] = []
    tb = exc.__traceback__
    while tb is not None:
        code = tb.tb_frame.f_code
        path = Path(code.co_filename)
        if path.is_absolute() and path.is_relative_to(root):
            relative = path.relative_to(root).as_posix()
            if (
                re.fullmatch(r"(?:operations|src/bybit_workbench)/[A-Za-z0-9_./]+\.py", relative)
                and re.fullmatch(r"[A-Za-z0-9_<>]+", code.co_name)
            ):
                frames.append({"file":relative, "function":code.co_name, "line":tb.tb_lineno})
        tb = tb.tb_next
    return frames[-8:]



def _terminate_worker(
    exc: BaseException, *, stage: str, write_status: Callable[..., None] | None,
    rollback_proven: bool = False, before_owner: bool = False,
    evidence: dict[str, object] | None = None,
) -> NoReturn:
    """Always leave a durable journal reason, even if status publication fails."""
    code = _worker_block_code(exc)
    status = _worker_exit_status(exc, rollback_proven=rollback_proven, before_owner=before_owner)
    disposition = {42: "UNKNOWN", 43: "BOUNDED_RESTART", 44: "KNOWN_BLOCKED"}[status]
    detail = {
        "reason_code": code, "exception_type": type(exc).__name__,
        "failure_stage": stage, "failure_origin": _failure_origin(exc),
        "exit_status": status, "recovery_disposition": disposition,
        "rollback_proven": rollback_proven, "before_owner": before_owner,
        "financial_ready": False,
    }
    print("R06_WORKER_FAILURE " + json.dumps(detail, sort_keys=True), flush=True)
    if write_status is not None:
        try:
            write_status(
                state="BLOCKED", epoch_id=None, active_bundles=(), symbols=FIVE,
                fact_source_id=_SOURCE,
                reason="R06_PG_ONLY_BLOCKED:"+type(exc).__name__+":"+code,
                sensor_status={"native_pg_delivery_scope": "R06_BLOCKED_NO_ORDERS",
                               **(evidence or {}), **detail},
            )
        except Exception as status_error:
            # Never let a status I/O exception erase the original reason or
            # turn a known blocker into an unbounded process restart.
            status = 42 if status == 42 else 44
            print("R06_WORKER_STATUS_WRITE_FAILED " + json.dumps({
                "reason_code": _worker_block_code(status_error),
                "exception_type": type(status_error).__name__,
                "original_reason_code": code, "failure_stage": stage,
                "exit_status": status,
            }, sort_keys=True), flush=True)
    raise SystemExit(status) from exc


def _confirmed_terminal_gap(reader: Any, session: str, producer: str) -> bool:
    """Only a proved immutable old GAP can reset the local decision epoch.

    A current/ambiguous/unknown source, changed producer identity or failed
    read is not evidence for a new epoch. No new writer or DB grant is used.
    """
    if not re.fullmatch(r"[a-f0-9]{32}", session) or not re.fullmatch(r"[a-f0-9]{40}", producer):
        return False
    with reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        reader.execute("SET LOCAL statement_timeout=7000")
        old = reader.execute(
            "SELECT state,producer_release_commit,ended_at "
            "FROM analytics.native_public_trade_source_sessions "
            "WHERE market_source_id=%s AND source_session_id=%s",
            (_SOURCE, session),
        ).fetchone()
        active = reader.execute(
            "SELECT source_session_id FROM analytics.native_public_trade_source_sessions "
            "WHERE market_source_id=%s AND state='ACTIVE' LIMIT 2",
            (_SOURCE,),
        ).fetchall()
    return (
        isinstance(old, (tuple, list)) and len(old) == 3
        and old[:2] == ("GAP", producer)
        and isinstance(old[2], _DATETIME_TYPE)
        and old[2].utcoffset() == timedelta(0)
        and old[2] <= datetime.now(UTC)
        and len(active) <= 1
        and (not active or (
            len(active[0]) == 1 and isinstance(active[0][0], str)
            and re.fullmatch(r"[a-f0-9]{32}", active[0][0]) is not None
            and active[0][0] != session
        ))
    )


def run_pg_only(
    *, loaded_commit: str, dsn: str,
    write_status: Callable[..., None],
) -> None:
    """Explicitly gated same-unit replacement; no worker/Exchange network."""
    try:
        if (
            os.environ.get("CRIPTA_R06_PG_ONLY") != "ENABLED"
            or not isinstance(loaded_commit,str) or len(loaded_commit) != 40
            or any(c not in "0123456789abcdef" for c in loaded_commit)
        ):
            raise R06PublishedEntryBlocked("R06_PG_ONLY_OPERATOR_GATE_OR_RELEASE_INVALID")
        _require_exclusive_systemd_owner()
    except Exception as exc:
        # Unverified actor must not write the authorized owner's status.
        _terminate_worker(exc, stage="OWNER_IDENTITY", write_status=None)
    stopping = False
    def stop(_sig: int, _frame: Any) -> None:
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    recoveries: list[float] = []

    def recovery_allowed() -> bool:
        now = time.monotonic()
        recoveries[:] = [at for at in recoveries if now-at < _EPOCH_RECOVERY_WINDOW_SECONDS]
        if len(recoveries) >= _EPOCH_RECOVERY_LIMIT:
            return False
        recoveries.append(now)
        return True

    owner_attempted = False
    try:
        with psycopg.connect(dsn,autocommit=True,connect_timeout=5) as writer, \
             psycopg.connect(dsn,autocommit=True,connect_timeout=5) as reader:
            owner_attempted = True
            if writer.execute(
                "SELECT pg_try_advisory_lock(hashtext('R06_P90_PG_ONLY_ENTRY_DECISION_OWNER'))"
            ).fetchone() != (True,):
                raise R06PublishedEntryBlocked("R06_PG_ONLY_DECISION_OWNER_ALREADY_RUNNING")
            while not stopping:
                if not _run_pg_only_cycle(
                    writer, reader, loaded_commit=loaded_commit, write_status=write_status,
                    detached_at=datetime.now(UTC), should_stop=lambda: stopping,
                    recovery_allowed=recovery_allowed,
                ):
                    return
    except Exception as exc:
        _terminate_worker(
            exc, stage="OWNER_CONNECTION_OR_EPOCH_RECOVERY", write_status=write_status,
            before_owner=not owner_attempted,
        )


def _run_pg_only_cycle(
    writer: Any, reader: Any, *, loaded_commit: str,
    write_status: Callable[..., None], detached_at: datetime,
    should_stop: Callable[[], bool], recovery_allowed: Callable[[], bool],
) -> bool:
    """One causal decision epoch under the existing worker's PG owner lock."""
    status = {
        "state":"R06_PG_NO_ORDER_PREPARING", "epoch_id":None,
        "active_bundles":(), "symbols":FIVE,
        "fact_source_id":_SOURCE,
        "reason":"R06 PG-only SOURCE_ONLY; financial and observer READY forbidden",
        "sensor_status":{"native_pg_delivery_scope":"R06_NO_ORDER_ENTRY_DECISION_ONLY"},
    }
    write_status(**status)
    closed_wait = ClosedRefWait()
    publication_wait_started: float | None = None
    publication_wait_deadline: float | None = None
    publication_wait_id = 0
    publication_wait_evidence: dict[str, object] | None = None
    accepted_epoch: str | None = None
    accepted_producer: str | None = None
    expired_pin: dict[str, object] | None = None
    stage = "PLAN_SCOPE"
    try:
        stage = "PLAN_SCOPE"
        bundles = _bundles(writer)
        engines = _engines(bundles)
        original_scope = tuple(_exact_scope_identity(b) for b in bundles)
        ttls = entry_native_ttls(
            Path(__file__).with_name("required_public_feeds.json"), FIVE,
        )
        prior_pub = 0
        pin_retry_started: float | None = None
        last_status = 0.0
        first_cursor_accepted = False
        last_closed_recovery: dict[str, object] | None = None
        bootstrap_requires_safety = not _has_durable_decision_checkpoint(writer)
        while not should_stop():
            at = datetime.now(UTC)
            _require_publication_wait_budget(publication_wait_deadline)
            if (pin_retry_started is not None
                    and time.monotonic()-pin_retry_started >= _DISPATCH_PIN_WAIT_SECONDS):
                raise R06PublishedEntryBlocked("R06_DISPATCH_PIN_WAIT_EXPIRED")
            if closed_wait.started is not None and time.monotonic()-closed_wait.started >= _CLOSED_REF_WAIT_SECONDS:
                raise ClosedRefWaitExpired(closed_wait.evidence(time.monotonic()))
            stage = "BOOTSTRAP_SAFETY"
            if not first_cursor_accepted and bootstrap_requires_safety:
                _require_no_exposure_or_requests(writer)
            stage = "PLAN_SCOPE"
            with _publication_wait_lookup(writer, publication_wait_deadline) as db:
                if tuple(_exact_scope_identity(b) for b in _bundles(db)) != original_scope:
                    raise R06PublishedEntryBlocked("R06_ACTIVATION_OR_PLAN_IDENTITY_DRIFT")
            stage = "SOURCE_PIN"
            pin_read_started = time.monotonic()
            try:
                _require_publication_wait_budget(publication_wait_deadline)
                pin, history, commits = _one_pin(
                    reader, at=at, loaded=loaded_commit,
                    **({
                        "publication_wait_deadline": publication_wait_deadline,
                        "expected_session": accepted_epoch,
                        "expected_producer": accepted_producer,
                    } if publication_wait_deadline is not None else {}),
                )
                _require_publication_wait_budget(publication_wait_deadline)
                if publication_wait_deadline is not None:
                    # A fresh-at-read-start pin may have aged during the
                    # snapshot. Never accept it using the older wall clock.
                    observed = datetime.now(UTC)
                    if observed < pin.as_of_second:
                        raise R06PublishedEntryBlocked("R06_PUBLICATION_RECOVERY_CLOCK_INVALID")
                    if observed - pin.as_of_second > _FRESH:
                        raise ObserverPublicationPending(
                            pin.publication_id, pin.source_session_id,
                            producer_release_commit=pin.producer_release_commit,
                            publication_as_of=pin.as_of_second, observed_at=observed,
                            max_age=_FRESH,
                        )
            except (ClosedRefTemporarilyUnavailable, ObserverPublicationPending) as exc:
                _require_publication_wait_budget(publication_wait_deadline)
                if (publication_wait_deadline is not None
                        and isinstance(exc, ObserverPublicationPending)
                        and (exc.source_session_id != accepted_epoch
                             or exc.producer_release_commit != accepted_producer)):
                    raise
                if (isinstance(exc, ObserverPublicationPending)
                        and expired_pin is not None and pin_retry_started is not None
                        and exc.source_session_id == accepted_epoch
                        and exc.publication_id == expired_pin["publication_id"]):
                    time.sleep(0.15)
                    continue
                if (not first_cursor_accepted
                        and not bootstrap_requires_safety
                        and isinstance(exc, ClosedRefTemporarilyUnavailable)):
                    epoch = exc.diagnostics[0].source_session_id
                    saved_pub = _existing_closed_ref_wait_checkpoint(writer, epoch)
                    if saved_pub is not None:
                        first_cursor_accepted = True
                        accepted_epoch = epoch
                        prior_pub = saved_pub
                if not first_cursor_accepted or accepted_epoch is None:
                    if not _bootstrap_transient_retryable(
                        exc, detached_at=detached_at, observed_at=datetime.now(UTC),
                    ):
                        raise
                    time.sleep(1.0)
                    continue
                if (isinstance(exc, ObserverPublicationPending)
                        and closed_wait.last is None and expired_pin is None
                        and prior_pub > 0 and accepted_producer is not None):
                    # A committed cursor is not permission to consume stale
                    # market evidence. Hold both cursors and the same owner
                    # while a bounded new-publication wait is in progress.
                    # Only the reader's typed age rejection is eligible;
                    # structural/foreign/regressing evidence remains fatal.
                    as_of = exc.publication_as_of
                    observed = exc.observed_at
                    if (
                        exc.source_session_id != accepted_epoch
                        or exc.producer_release_commit != accepted_producer
                        or type(exc.publication_id) is not int
                        or exc.publication_id < max(prior_pub, publication_wait_id)
                        or as_of is None or observed is None or exc.max_age != _FRESH
                        or as_of.utcoffset() != timedelta(0)
                        or observed.utcoffset() != timedelta(0)
                        or observed - as_of <= _FRESH
                    ):
                        raise
                    if publication_wait_started is None:
                        publication_wait_started = time.monotonic()
                        publication_wait_deadline = (
                            publication_wait_started + _PUBLICATION_AGE_WAIT_SECONDS
                        )
                    publication_wait_id = exc.publication_id
                    publication_wait_evidence = {
                        "publication_id": publication_wait_id,
                        "source_session_id": accepted_epoch,
                        "producer_release_commit": accepted_producer,
                        "publication_as_of": as_of.isoformat(),
                        "observed_at": observed.isoformat(),
                        "age_seconds": (observed-as_of).total_seconds(),
                        "max_age_seconds": _FRESH.total_seconds(),
                        "wait_elapsed_seconds": time.monotonic()-publication_wait_started,
                    }
                    _require_publication_wait_budget(publication_wait_deadline)
                    write_status(
                        state="R06_PG_NO_ORDER_DEGRADED", epoch_id=accepted_epoch,
                        active_bundles=bundles, symbols=FIVE, fact_source_id=_SOURCE,
                        reason="R06_PUBLICATION_AGE_WAIT",
                        sensor_status={
                            "native_pg_delivery_scope":"R06_NO_ORDER_ENTRY_DECISION_ONLY",
                            "financial_ready":False,
                            "publication_age_wait":publication_wait_evidence,
                            "last_accepted_publication_id":prior_pub,
                        },
                    )
                    time.sleep(0.15)
                    continue
                if isinstance(exc, ObserverPublicationPending):
                    # No fresh publication has replaced the EXACT already
                    # rejected pin. Do not restart/extend the wait budget
                    # or treat an arbitrary stale publication as benign.
                    previous = closed_wait.last
                    if (previous is None
                            or exc.source_session_id != accepted_epoch
                            or exc.publication_id != previous.publication_id):
                        raise
                    evidence = closed_wait.evidence(time.monotonic())
                    assert closed_wait.started is not None
                    if time.monotonic()-closed_wait.started >= _CLOSED_REF_WAIT_SECONDS:
                        raise ClosedRefWaitExpired(evidence)
                else:
                    new_wait = closed_wait.started is None
                    evidence = closed_wait.record(
                        exc, epoch=accepted_epoch, now=time.monotonic(), at=datetime.now(UTC),
                    )
                    if new_wait:
                        _log_closed_ref("WAIT_STARTED", evidence)
                write_status(
                    state="DEGRADED_WAITING_CLOSED_REF", epoch_id=accepted_epoch,
                    active_bundles=bundles, symbols=FIVE, fact_source_id=_SOURCE,
                    reason="R06_CLOSED_REF_TEMPORARILY_UNAVAILABLE",
                    sensor_status={
                        "native_pg_delivery_scope":"R06_NO_ORDER_ENTRY_DECISION_ONLY",
                        "financial_ready":False, "closed_ref_wait":evidence,
                        "last_accepted_publication_id":prior_pub,
                    },
                )
                time.sleep(0.15)
                continue
            except (
                EntryPublicationUnavailable, R06PublishedEntryBlocked,
                psycopg.errors.SerializationFailure,
            ) as exc:
                # Do not turn an unrelated identity, epoch, SQL or
                # structural error into a closed-ref wait.
                if (
                    first_cursor_accepted
                    or not _bootstrap_transient_retryable(
                        exc,detached_at=detached_at,
                        observed_at=datetime.now(UTC),
                    )
                ):
                    raise
                time.sleep(1.0)
                continue
            _require_publication_wait_budget(publication_wait_deadline)
            if publication_wait_deadline is not None and (
                pin.source_session_id != accepted_epoch
                or pin.producer_release_commit != accepted_producer
                or pin.publication_id <= publication_wait_id
            ):
                raise R06PublishedEntryBlocked(
                    "R06_PUBLICATION_AGE_RECOVERY_IDENTITY_INVALID"
                )
            if first_cursor_accepted and accepted_epoch is not None and pin.source_session_id != accepted_epoch:
                raise R06PublishedEntryBlocked("R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT")
            pin_read_ms = round((time.monotonic() - pin_read_started) * 1000, 3)
            recovered = closed_wait.recovered(pin, now=time.monotonic())
            if recovered is not None:
                last_closed_recovery = {
                    **recovered, "recovery_publication_id": pin.publication_id,
                }
                _log_closed_ref("WAIT_RECOVERED", last_closed_recovery)
            stage = "CHECKPOINT_READ"
            checkpoint_read_started = time.monotonic()
            with _publication_wait_lookup(writer, publication_wait_deadline) as db:
                checkpoints = _checkpoints(
                    db,pin=pin,allow_new_epoch=not first_cursor_accepted,
                )
            checkpoint_read_ms = round((time.monotonic() - checkpoint_read_started) * 1000, 3)
            _require_publication_wait_budget(publication_wait_deadline)
            if publication_wait_deadline is not None and (
                not checkpoints or any(r[3] != loaded_commit for r in checkpoints)
            ):
                raise R06PublishedEntryBlocked("R06_PUBLICATION_AGE_RECOVERY_CHECKPOINT_DRIFT")
            if not checkpoints:
                # The no-arm/no-exposure gate is required only when a new
                # future-only R06 decision epoch is being bootstrapped.
                # An existing durable checkpoint survives process restarts
                # and may coexist with downstream financial lifecycle.
                if not bootstrap_requires_safety:
                    bootstrap_requires_safety = True
                    _require_no_exposure_or_requests(writer)
                # A single owner process replaces old WS/REST after the
                # service manager stopped its preceding ExecStart; the
                # NEXT fully closed 5m after process start is mandatory.
                if any(
                    datetime.fromisoformat(pin.closed_refs[s]["5"]) <= detached_at
                    for s in FIVE
                ):
                    if at-detached_at > timedelta(minutes=10):
                        raise R06PublishedEntryBlocked("R06_NEW_5M_BOOTSTRAP_TIMEOUT")
                    time.sleep(0.25)
                    continue
                stage = "FRESH_PUBLICATION_PROOF"
                try:
                    with reader.transaction():
                        reader.execute(
                            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                        )
                        proof = verify_r06_fresh_publication(
                            reader,legacy_detached_at=detached_at,
                            observed_at=at,source_checkout=_SOURCE_CHECKOUT,
                            installed_consumer_commit=loaded_commit,
                        )
                except (
                    R06FreshCutoverBlocked, psycopg.errors.SerializationFailure,
                ) as exc:
                    if not _bootstrap_transient_retryable(
                        exc,detached_at=detached_at,
                        observed_at=datetime.now(UTC),
                    ):
                        raise
                    time.sleep(1.0)
                    continue
                identities=tuple(
                    (b.card.strategy_id,b.card.strategy_version,
                     b.entry_plan.entry_plan_fingerprint,
                     b.exit_plan.exit_plan_fingerprint)
                    for b in bundles
                )
                stage = "ATOMIC_BOOTSTRAP"
                try:
                    bootstrap_future_entry_checkpoints(
                        writer,readonly_connection=reader,
                        proof=proof,strategies=identities,
                        consumer_release_commit=loaded_commit,
                        active_p90_bundles=bundles,
                    )
                except (
                    R06FreshCutoverBlocked, psycopg.errors.SerializationFailure,
                ) as exc:
                    if not _bootstrap_transient_retryable(
                        exc,detached_at=detached_at,
                        observed_at=datetime.now(UTC),
                    ):
                        raise
                    time.sleep(1.0)
                    continue
                # The two new decision checkpoints were committed
                # together. From here on ANY serialization/source fault
                # fails closed; the pre-cursor retry budget is unavailable.
                first_cursor_accepted = True
                accepted_epoch = pin.source_session_id
                prior_pub=0
                continue
            first_cursor_accepted = True
            accepted_epoch = pin.source_session_id
            if any(r[3] != loaded_commit for r in checkpoints):
                bridge_checkpoint_release(
                    writer, bundles=bundles, session=pin.source_session_id,
                    producer=pin.producer_release_commit, target=loaded_commit,
                    source_checkout=_SOURCE_CHECKOUT,
                )
                # Re-pin and read back after signed, audited adoption.
                continue
            if pin.publication_id <= prior_pub:
                time.sleep(0.15)
                continue
            # All five originals/closed seeds are tied to ONE verified
            # publication; the two strategy checkpoints commit together.
            if expired_pin is not None and pin.publication_id <= int(
                str(expired_pin["publication_id"])
            ):
                time.sleep(0.15)
                continue
            stage = "PROCESS_PUBLICATION"
            dispatch_started = time.monotonic()
            try:
                _require_publication_wait_budget(publication_wait_deadline)
                signals, blocked = _process_publication(
                    writer, pin=pin, history=history, bundles=bundles,
                    engines=engines, commits=commits, loaded=loaded_commit, ttls=ttls,
                    **({"publication_wait_deadline": publication_wait_deadline}
                       if publication_wait_deadline is not None else {}),
                )
            except (DispatchPinExpired, DispatchSourceStale) as exc:
                _require_publication_wait_budget(publication_wait_deadline)
                # The outer writer.transaction() has rolled back both
                # strategy scopes, including source-only observations.
                # Restore process-local engines from the unchanged plans.
                # The next dispatch restores causal state from durable cursors.
                engines = _engines(bundles)
                if pin_retry_started is None:
                    pin_retry_started = time.monotonic()
                expired_pin = exc.evidence
                reason = str(exc)
                print(reason + " " + json.dumps(
                    exc.evidence, sort_keys=True), flush=True)
                print("R06_DISPATCH_TIMING " + json.dumps({
                    "publication_id": pin.publication_id,
                    "source_session_id": pin.source_session_id,
                    "pin_read_ms": pin_read_ms, "checkpoint_read_ms": checkpoint_read_ms,
                    "dispatch_rollback_ms": round((time.monotonic()-dispatch_started)*1000, 3),
                    "publication_age_seconds": exc.evidence["age_seconds"],
                    "trading_effect": "NONE",
                }, sort_keys=True), flush=True)
                write_status(
                    state="R06_PG_NO_ORDER_DEGRADED", epoch_id=accepted_epoch,
                    active_bundles=bundles, symbols=FIVE, fact_source_id=_SOURCE,
                    reason=reason,
                    sensor_status={
                        "native_pg_delivery_scope":"R06_NO_ORDER_ENTRY_DECISION_ONLY",
                        "financial_ready":False, "expired_pin":exc.evidence,
                        "last_accepted_publication_id":prior_pub,
                    },
                )
                time.sleep(0.15)
                continue
            _require_publication_wait_budget(publication_wait_deadline)
            pin_retry_started = None
            expired_pin = None
            prior_pub = pin.publication_id
            accepted_producer = pin.producer_release_commit
            first_cursor_accepted = True
            if (publication_wait_deadline is not None or recovered is not None
                    or time.monotonic()-last_status > 2.0):
                _require_publication_wait_budget(publication_wait_deadline)
                write_status(
                    state=_published_r06_observer_state(
                        blocked, tuple(b.card.strategy_id for b in bundles),
                    ),
                    epoch_id=pin.source_session_id,
                    active_bundles=bundles,symbols=FIVE,signals=signals,
                    fact_source_id=_SOURCE,
                    reason="verified PG-only; NO financial Entry/Exit permissions",
                    sensor_status={
                        "publication_id":pin.publication_id,
                        "native_pg_delivery_scope":"R06_NO_ORDER_ENTRY_DECISION_ONLY",
                        "financial_ready":False,
                        "observer_market_ws":"DETACHED_BY_R06_MODE",
                        "blocked_strategy_scopes":blocked,
                        "last_closed_ref_recovery":last_closed_recovery,
                    },
                )
                last_status=time.monotonic()
            if publication_wait_started is not None:
                print("R06_PUBLICATION_AGE_RECOVERED " + json.dumps({
                    "last_rejected": publication_wait_evidence,
                    "recovery_publication_id": pin.publication_id,
                    "wait_elapsed_seconds": time.monotonic()-publication_wait_started,
                }, sort_keys=True), flush=True)
                publication_wait_started = None
                publication_wait_deadline = None
                publication_wait_id = 0
                publication_wait_evidence = None
            time.sleep(0.15)
    except Exception as exc:
        # This status is a service/runtime log sink, not a secret store.
        # Preserve only a fixed R06/P90 failure CODE, never raw provider,
        # database or signed account exception text.
        code = _worker_block_code(exc)
        if (
            not should_stop()
            and isinstance(exc, R06PublishedEntryBlocked)
            and code in {"R06_PUBLISHED_NATIVE_SOURCE_NOT_CURRENT", "R06_SOURCE_EPOCH_UNAVAILABLE"}
            and accepted_epoch is not None and accepted_producer is not None
            and writer.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            and reader.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            and _confirmed_terminal_gap(reader, accepted_epoch, accepted_producer)
        ):
            if not recovery_allowed():
                exc = R06PublishedEntryBlocked("R06_SOURCE_EPOCH_RECOVERY_BUDGET_EXHAUSTED")
                code = _worker_block_code(exc)
            else:
                # Keep the same physical owner and advisory lock. All decision
                # engines, pending pins and wait clocks are discarded; the next
                # cycle must prove a NEW future-only boundary and signed safety.
                write_status(
                    state="R06_PG_NO_ORDER_DEGRADED", epoch_id=accepted_epoch,
                    active_bundles=(), symbols=FIVE, fact_source_id=_SOURCE,
                    reason="R06_SOURCE_EPOCH_RECOVERY_PENDING",
                    sensor_status={
                        "native_pg_delivery_scope":"R06_BLOCKED_NO_ORDERS",
                        "financial_ready":False, "previous_source_session_id":accepted_epoch,
                        "producer_release_commit":accepted_producer,
                        "last_accepted_publication_id":prior_pub,
                    },
                )
                return True
        diagnostic: dict[str, object] | None = None
        if isinstance(exc, ClosedRefStructuralError):
            diagnostic = {
                **asdict(exc.diagnostic), "wait_started_at": None,
                "wait_elapsed_seconds": 0.0,
            }
            if closed_wait.started is not None:
                timing = closed_wait.evidence(time.monotonic())
                diagnostic["wait_started_at"] = timing["wait_started_at"]
                diagnostic["wait_elapsed_seconds"] = timing["wait_elapsed_seconds"]
        elif isinstance(exc, ClosedRefWaitExpired):
            diagnostic = exc.diagnostics
        if diagnostic is not None:
            _log_closed_ref("WAIT_EXPIRED" if isinstance(exc, ClosedRefWaitExpired)
                            else "STRUCTURAL_FAULT", diagnostic)
        _terminate_worker(
            exc, stage=stage, write_status=write_status,
            rollback_proven=_connections_idle(writer, reader),
            evidence={"closed_ref_diagnostic": diagnostic,
                      "publication_age_wait": publication_wait_evidence,
                      "expired_pin": expired_pin},
        )
    return False

"""Bounded R06 recovery and audited no-order checkpoint release adoption.

Actor: the exclusive systemd Entry worker, Unix/DB cripta. No filesystem
writes. The reviewed installer/postgres creates the append-only bridge table.
This module never resets a cursor or creates an execution request.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID
from bybit_workbench.market_data.source_required_feed_manifest import RequiredPublicFeed
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import ALLOWED_SYMBOLS
from bybit_workbench.universal_entry.p90l90_real_source_compatibility import (
    P90RealSourceCompatibilityUnverified,
    inspect_real_source_identity,
)
from bybit_workbench.universal_entry.r07_publication_provenance import (
    _EPOCH_GUARD_LOCK_PREFIX,
    require_r07_dispatch_epoch_guard,
)
from operations.monitoring.r06_entry_publication_shadow_probe import (
    EXISTING_P90_COLD_COUNTS,
    FIVE,
)

APPROVED_BASELINE = "b47aa43d9333083fb83bb16f191e16e1ff97bd33"
_SEMANTIC_PATHS = (
    "src/bybit_workbench/universal_entry",
    "src/bybit_workbench/domain",
    "src/bybit_workbench/market_data",
    "src/bybit_workbench/market_identity.py",
    "operations/monitoring/r06_fresh_entry_boundary.py",
    "operations/monitoring/required_public_feeds.json",
)


class R06ResumeBlocked(RuntimeError):
    """No exact no-order compatibility or bounded original history proof."""


def entry_native_ttls(path: Path, symbols: tuple[str, ...]) -> dict[str, timedelta]:
    """Use only the checked-in ENTRY_P90 manifest, never a guessed TTL."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        requirements = tuple(RequiredPublicFeed(**item) for item in payload)
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise R06ResumeBlocked("R06_ENTRY_SOURCE_MANIFEST_INVALID") from exc
    wanted = [r for r in requirements if r.consumer_id == "ENTRY_P90"
              and r.dataset == "PUBLIC_TRADE" and r.product == "LINEAR"]
    if (len(wanted) != len(symbols) or {r.symbol for r in wanted} != set(symbols)
            or any(not r.required or r.freshness_seconds > 300 for r in wanted)):
        raise R06ResumeBlocked("R06_ENTRY_SOURCE_MANIFEST_SCOPE_DRIFT")
    return {r.symbol: timedelta(seconds=r.freshness_seconds) for r in wanted}


def geometry_seed_counts(state: dict, symbol: str, bootstrap: datetime) -> dict[str, int]:
    """Recover the exact recorded Wilder seed; legacy seed starts at bootstrap.

    A fingerprint is never waived. Legacy expanded seeds are reconstructed
    exactly, then future geometry uses the approved fixed cold counts and
    records those counts alongside the causal state.
    """
    base = dict(EXISTING_P90_COLD_COUNTS)
    recorded = state.get("seed_counts_by_symbol", {})
    if not isinstance(recorded, dict):
        raise R06ResumeBlocked("R06_GEOMETRY_SEED_METADATA_INVALID")
    if symbol in recorded:
        counts = recorded[symbol]
        if (not isinstance(counts, dict) or counts.keys() != base.keys()
                or any(type(counts[tf]) is not int or not base[tf] <= counts[tf] <= 10000
                       for tf in base)):
            raise R06ResumeBlocked("R06_GEOMETRY_SEED_METADATA_INVALID")
        return dict(counts)
    raw = state.get("by_symbol", {}).get(symbol)
    if raw is None:
        return base
    try:
        at = datetime.fromisoformat(raw["geometry_at"])
        if (bootstrap.utcoffset() != timedelta(0) or at.utcoffset() != timedelta(0)
                or not timedelta(0) <= at-bootstrap <= timedelta(days=1)):
            raise ValueError("invalid seed anchor")
    except (AttributeError, TypeError, KeyError, ValueError) as exc:
        raise R06ResumeBlocked("R06_GEOMETRY_SEED_ANCHOR_INVALID") from exc
    return {tf: n + int((_tf_boundary(at, tf)-_tf_boundary(bootstrap, tf)).total_seconds())
            // (int(tf)*60) for tf, n in base.items()}


def _tf_boundary(at: datetime, tf: str) -> datetime:
    minutes = int(tf)
    return at.replace(minute=at.minute//minutes*minutes, second=0, microsecond=0)


def slice_geometry_seed(
    history: dict[str, tuple[Any, ...]], *, at: datetime, counts: dict[str, int],
) -> dict[str, tuple[Any, ...]]:
    out = {}
    for tf, count in counts.items():
        bars = tuple(c for c in history[tf] if c.closed_at <= at)
        if len(bars) < count:
            raise R06ResumeBlocked("R06_GEOMETRY_EXACT_SEED_MISSING")
        out[tf] = bars[-count:]
    return out


def recovery_counts(
    connection: Any, *, session: str, symbol: str, closed_at: datetime,
    counts: dict[str, int],
    closed_refs: dict[str, str] | None = None,
) -> dict[str, int]:
    """Extra closed history for the persisted state, bounded to one day.

    The causal point is unchanged. Older native events rebuild state only;
    the independent five-second no-late-signal gate remains in the worker.
    The live caller supplies both independently pinned closed references;
    closed_at remains the common-boundary input for existing callers.
    """
    ends = {tf: _tf_boundary(closed_at, tf) for tf in counts}
    if closed_refs is not None:
        try:
            if set(closed_refs) != set(counts):
                raise ValueError("seed scope")
            ends = {tf: datetime.fromisoformat(closed_refs[tf]) for tf in counts}
            if (ends.get("5") != closed_at or any(
                end.utcoffset() != timedelta(0) or end != _tf_boundary(end, tf)
                for tf, end in ends.items()
            )):
                raise ValueError("seed boundary")
        except (TypeError, ValueError, KeyError) as exc:
            raise R06ResumeBlocked("R06_RESUME_GEOMETRY_TIME_INVALID") from exc
    rows = connection.execute(
        "SELECT bootstrap_source_at,causal_state FROM "
        "strategy_entry.p90_scoped_native_consumer_checkpoints "
        "WHERE source_session_id=%s AND strategy_id=%s ORDER BY strategy_id",
        (session, next(name for name, symbols in ALLOWED_SYMBOLS.items() if symbol in symbols)),
    ).fetchall()
    required = dict(counts)
    for bootstrap, state in rows:
        if not isinstance(state, dict) or not isinstance(state.get("by_symbol"), dict):
            raise R06ResumeBlocked("R06_RESUME_CAUSAL_STATE_INVALID")
        saved = state["by_symbol"].get(symbol)
        try:
            # An audited bootstrap may have committed before the first batch.
            # Its unread originals still need geometry at the bootstrap bar.
            at = bootstrap if saved is None else datetime.fromisoformat(saved["geometry_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise R06ResumeBlocked("R06_RESUME_GEOMETRY_TIME_INVALID") from exc
        if at.utcoffset() != timedelta(0) or at > closed_at:
            raise R06ResumeBlocked("R06_RESUME_GEOMETRY_TIME_INVALID")
        if closed_at-at > timedelta(days=1):
            raise R06ResumeBlocked("R06_RESUME_HISTORY_BOUND_EXCEEDED")
        seed = geometry_seed_counts(state, symbol, bootstrap)
        for tf in counts:
            span = ends[tf] - _tf_boundary(at, tf)
            if span < timedelta(0):
                raise R06ResumeBlocked("R06_RESUME_GEOMETRY_TIME_INVALID")
            if span > timedelta(days=1):
                raise R06ResumeBlocked("R06_RESUME_HISTORY_BOUND_EXCEEDED")
            extra = int(span.total_seconds())
            required[tf] = max(required[tf], seed[tf] + extra//(int(tf)*60))
    return required


def verify_semantic_compatibility(source: Path, previous: str, target: str) -> None:
    """One explicitly approved baseline; unchanged Engine/Plan/codec trees."""
    if (previous != APPROVED_BASELINE or len(target) != 40
            or any(ch not in "0123456789abcdef" for ch in target)):
        raise R06ResumeBlocked("R06_RESUME_RELEASE_NOT_APPROVED")
    for path in _SEMANTIC_PATHS:
        values = []
        for sha in (previous, target):
            try:
                value = subprocess.check_output(
                    ["git", "-C", str(source), "rev-parse", f"{sha}:{path}"],
                    stderr=subprocess.DEVNULL, timeout=5,
                ).strip()
            except (OSError, subprocess.SubprocessError) as exc:
                raise R06ResumeBlocked("R06_RESUME_SEMANTIC_PROOF_UNAVAILABLE") from exc
            if len(value) != 40:
                raise R06ResumeBlocked("R06_RESUME_SEMANTIC_PROOF_UNAVAILABLE")
            values.append(value)
        if values[0] != values[1]:
            raise R06ResumeBlocked("R06_RESUME_ENTRY_SEMANTICS_CHANGED")


def _approved_release_set(
    connection: Any, *, bundles: tuple[Any, ...], target: str,
) -> frozenset[str]:
    """Require the existing append-only exact source/release attestation.

    This is SELECT-only.  Registration remains the separate operator/release
    preparation rail; R06 cannot create compatibility evidence for itself.
    """
    rows = connection.execute(
        "SELECT epoch_id FROM strategy_entry.p90l90_real_source_epochs "
        "WHERE status='ACTIVE' ORDER BY opened_at,epoch_id FOR SHARE"
    ).fetchall()
    if (
        len(rows) != 1
        or not isinstance(rows[0], (tuple, list))
        or len(rows[0]) != 1
        or not isinstance(rows[0][0], str)
    ):
        raise R06ResumeBlocked("R06_RESUME_COMPATIBILITY_EPOCH_UNVERIFIED")
    try:
        identity = inspect_real_source_identity(
            connection,
            epoch_id=rows[0][0],
            loaded_commit=target,
            bundles=bundles,
        )
    except P90RealSourceCompatibilityUnverified as exc:
        raise R06ResumeBlocked(
            "R06_RESUME_RELEASE_COMPATIBILITY_UNVERIFIED"
        ) from exc
    if (
        identity.loaded_commit != target
        or target not in identity.approved_producers
    ):
        raise R06ResumeBlocked("R06_RESUME_RELEASE_COMPATIBILITY_UNVERIFIED")
    return identity.approved_producers


def _require_safe_existing_checkpoint_bridge(connection: Any) -> None:
    """No fresh epoch or order: release adoption needs DISARM, not FLAT.

    An existing protected OPEN position and its outstanding Exit requests are
    owned by the private/Exit lifecycle, not by the R06 no-order decision
    cursor. Require zero *effective new Entry authority*: mainnet gate OFF
    and no ACTIVE global owner-arm; no undelivered older Entry request and no
    uncertain owned position. DEV §44–46 require a verified ordinary installer
    to preserve enabled permissions and old account ARM rows, so their mere
    existence cannot veto adoption of this NO_ORDER observer-only checkpoint.
    Neither this bridge nor the installer writes gates/permissions/ARM/Exchange.
    Fresh-epoch creation still uses the independent signed MAIN/SUB FLAT
    preflight and exposure gate.
    """
    gate = connection.execute(
        "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
    ).fetchone()
    global_arms = connection.execute(
        "SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'"
    ).fetchone()
    pending_entry = connection.execute(
        """SELECT count(*) FROM strategy_entry.execution_requests r
           WHERE r.strategy_id=ANY(%s) AND NOT EXISTS (
             SELECT 1 FROM strategy_entry.execution_dispatches d
              WHERE d.execution_request_id=r.execution_request_id)""",
        ([MAIN_ID, SUB_ID],),
    ).fetchone()
    uncertain = connection.execute(
        """SELECT count(*) FROM runtime.position_ownership
            WHERE strategy_id=ANY(%s) AND state='RECONCILIATION_REQUIRED'""",
        ([MAIN_ID, SUB_ID],),
    ).fetchone()
    if (
        gate != (False,) or global_arms != (0,)
        or pending_entry != (0,) or uncertain != (0,)
    ):
        raise R06ResumeBlocked("R06_RESUME_RELEASE_GATE_NOT_SAFE")


@dataclass
class _AdoptionEpochGuard:
    connection: Any
    session: str
    producer: str
    active: bool = True


@contextmanager
def guarded_adoption_transaction(
    connection: Any, *, session: str, producer: str,
) -> Iterator[_AdoptionEpochGuard]:
    """Pin epoch identity before the SERIALIZABLE snapshot; allow native DML.

    The existing R07 trigger fences epoch changes, not last_accepted_at.
    Take its matching session-level shared lock on this SAME backend before
    BEGIN; a transaction-level lock taken after the snapshot would permit a
    stale ACTIVE proof. R07's table/trigger and xact-lock checks then protect
    against DDL and epoch changes through COMMIT. No lifetime producer lock.
    """
    if (not connection.autocommit
            or connection.info.transaction_status.name != "IDLE"):
        raise R06ResumeBlocked("R06_ADOPTION_IDLE_CONNECTION_REQUIRED")
    lock_key = _EPOCH_GUARD_LOCK_PREFIX + BYBIT_PUBLIC_MARKET_SOURCE_ID
    acquired = connection.execute(
        "SELECT pg_catalog.pg_try_advisory_lock_shared(pg_catalog.hashtextextended(%s,0))",
        (lock_key,),
    ).fetchone()
    if acquired != (True,):
        raise R06ResumeBlocked("R06_ADOPTION_SOURCE_EPOCH_LOCK_UNAVAILABLE")
    try:
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ WRITE")
            connection.execute("SET LOCAL TIME ZONE 'UTC'")
            # This canonical guard locks the table before its first SELECT,
            # verifies the deployed trigger and takes the same xact lock.
            with connection.cursor(row_factory=dict_row) as cursor:
                require_r07_dispatch_epoch_guard(cursor, {"strategy_id": MAIN_ID})
            source = connection.execute(
                "SELECT source_session_id,producer_release_commit FROM "
                "analytics.native_public_trade_source_sessions "
                "WHERE market_source_id=%s AND state='ACTIVE'",
                (BYBIT_PUBLIC_MARKET_SOURCE_ID,),
            ).fetchall()
            if source != [(session, producer)]:
                raise R06ResumeBlocked("R06_RESUME_SOURCE_EPOCH_CHANGED")
            proof = _AdoptionEpochGuard(connection, session, producer)
            try:
                yield proof
            finally:
                proof.active = False
    finally:
        if connection.execute(
            "SELECT pg_catalog.pg_advisory_unlock_shared(pg_catalog.hashtextextended(%s,0))",
            (lock_key,),
        ).fetchone() != (True,):
            raise R06ResumeBlocked("R06_ADOPTION_SOURCE_EPOCH_UNLOCK_UNVERIFIED")


def bridge_checkpoint_release(
    connection: Any, *, bundles: tuple[Any, ...], session: str,
    producer: str, target: str, source_checkout: Path,
    source_epoch_guard: _AdoptionEpochGuard | None = None,
) -> None:
    """Attested atomic adoption of two EXISTING cursors, with durable audit.

    The exclusive same-unit R06 no-order worker may retain an already-protected
    OPEN position on a release restart. The signed FLAT preflight is only for
    creating a NEW source/decision epoch, not adopting the release SHA of two
    already persisted cursors. Do not alter source epoch, causal state or cursor.
    """
    if len(bundles) != 2 or {b.card.strategy_id for b in bundles} != {MAIN_ID, SUB_ID}:
        raise R06ResumeBlocked("R06_RESUME_PLAN_SCOPE_INVALID")
    with connection.transaction():
        _require_safe_existing_checkpoint_bridge(connection)
        approved_releases = _approved_release_set(
            connection, bundles=bundles, target=target,
        )
        # Ordinary legacy worker startup keeps its existing lock contract.
        # The release owner can use the verified pre-snapshot epoch fence:
        # KEY SHARE permits HOT heartbeat updates, while the R07 lock protects
        # state and producer identity until the outer registration commits.
        lock = "FOR SHARE"
        if source_epoch_guard is not None:
            if (not source_epoch_guard.active or source_epoch_guard.connection is not connection
                    or source_epoch_guard.session != session
                    or source_epoch_guard.producer != producer):
                raise R06ResumeBlocked("R06_ADOPTION_SOURCE_EPOCH_PROOF_INVALID")
            lock = "FOR KEY SHARE"
        source = connection.execute(
            "SELECT state,producer_release_commit FROM "
            "analytics.native_public_trade_source_sessions "
            "WHERE source_session_id=%s " + lock, (session,),
        ).fetchone()
        if source != ("ACTIVE", producer):
            raise R06ResumeBlocked("R06_RESUME_SOURCE_EPOCH_CHANGED")
        rows = connection.execute(
            "SELECT strategy_id,strategy_version,entry_plan_fingerprint,"
            "exit_plan_fingerprint,consumer_release_commit,frame_number,frame_index,"
            "last_exec_id,bootstrap_publication_id,last_publication_id,"
            "bootstrap_source_at,causal_state,producer_release_commit "
            "FROM strategy_entry.p90_scoped_native_consumer_checkpoints "
            "WHERE source_session_id=%s ORDER BY strategy_id FOR UPDATE", (session,),
        ).fetchall()
        if len(rows) != 2 or {r[0] for r in rows} != {MAIN_ID, SUB_ID}:
            raise R06ResumeBlocked("R06_RESUME_DUAL_CURSOR_REQUIRED")
        for row in rows:
            (name, version, entry, exit_, previous, frame, index, last_exec,
             boot, last, at, state, prod) = row
            bundle = next(b for b in bundles if b.card.strategy_id == name)
            if (previous not in approved_releases or prod != producer
                    or version != bundle.card.strategy_version
                    or entry != bundle.entry_plan.entry_plan_fingerprint
                    or exit_ != bundle.exit_plan.exit_plan_fingerprint
                    or type(frame) is not int or frame < 0
                    or type(index) is not int or index < 0
                    or type(boot) is not int or type(last) is not int or last < boot
                    or not isinstance(at, datetime) or at.utcoffset() != timedelta(0)
                    or not isinstance(state, dict) or state.get("version") != 1
                    or not isinstance(state.get("by_symbol"), dict)):
                raise R06ResumeBlocked("R06_RESUME_CURSOR_IDENTITY_DRIFT")
            publications = connection.execute(
                "SELECT publication_id FROM analytics.market_publications "
                "WHERE publication_id=ANY(%s) AND source_session_id=%s "
                "AND producer_release_commit=%s", ([boot, last], session, producer),
            ).fetchall()
            if {r[0] for r in publications} != {boot, last}:
                raise R06ResumeBlocked("R06_RESUME_PUBLICATION_LINEAGE_INVALID")
            digest = hashlib.sha256(json.dumps(
                state, sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            connection.execute(
                "INSERT INTO strategy_entry.p90_r06_checkpoint_release_bridges "
                "(strategy_id,strategy_version,source_session_id,previous_release,"
                "consumer_release_commit,frame_number,frame_index,last_exec_id,"
                "bootstrap_publication_id,last_publication_id,causal_state_sha256) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (name, version, session, previous, target, frame, index, last_exec,
                 boot, last, digest),
            )
            changed = connection.execute(
                "UPDATE strategy_entry.p90_scoped_native_consumer_checkpoints "
                "SET consumer_release_commit=%s WHERE strategy_id=%s "
                "AND strategy_version=%s AND source_session_id=%s "
                "AND consumer_release_commit=%s AND frame_number=%s "
                "AND frame_index=%s AND last_publication_id=%s",
                (target, name, version, session, previous, frame, index, last),
            )
            if changed.rowcount != 1:
                raise R06ResumeBlocked("R06_RESUME_CURSOR_COMPARE_AND_SWAP_FAILED")




_DIRECTED_TRANSFERS = "strategy_entry.p90_r06_directed_cursor_transfers"
_CURSOR_TABLE = "strategy_entry.p90_scoped_native_consumer_checkpoints"


@dataclass(frozen=True, slots=True)
class DirectedCursorTransfer:
    """Evidence identity supplied by the reviewed Release Controller.

    This is data-plane audit, not a compatibility registry or a runtime
    admission token. The controller independently verifies both generations,
    receipts and loaded artifacts before invoking the existing R06 actor.
    """
    request_sha256: str
    direction: str
    previous_generation: str
    target_generation: str
    previous_receipt_sha256: str
    target_receipt_sha256: str
    previous: str
    target: str
    session: str
    producer: str

    def validate(self) -> None:
        valid = (
            self.direction in ("FORWARD", "ROLLBACK")
            and self.previous != self.target
            and self.previous_generation != self.target_generation
            and all(isinstance(x, str) and re.fullmatch(r"[a-f0-9]{64}", x) is not None
                    for x in (self.request_sha256, self.previous_receipt_sha256,
                              self.target_receipt_sha256))
            and all(isinstance(x, str) and re.fullmatch(r"[a-f0-9]{40}", x) is not None
                    for x in (self.previous, self.target, self.producer))
            and isinstance(self.session, str)
            and re.fullmatch(r"[a-f0-9]{32}", self.session) is not None
            and all(isinstance(x, str) and 0 < len(x) <= 128
                    and not any(c.isspace() or ord(c) < 32 for c in x)
                    for x in (self.previous_generation, self.target_generation))
        )
        if not valid:
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_IDENTITY")

    def identity(self) -> tuple:
        self.validate()
        return (self.request_sha256, self.direction, self.previous_generation,
                self.target_generation, self.previous_receipt_sha256,
                self.target_receipt_sha256, self.previous, self.target, self.session, self.producer)


_PREINITIAL_TRANSFERS = "strategy_entry.p90_r06_preinitial_cursor_transfers"


@dataclass(frozen=True, slots=True)
class PreinitialCursorTransfer:
    """Controller-attested artifact lineage before any ACTIVE registry generation."""

    request_sha256: str
    direction: str
    previous_manifest_sha256: str
    target_manifest_sha256: str
    observation_sha256: str
    prepare_receipt_sha256: str
    previous: str
    target: str
    session: str
    producer: str

    def validate(self) -> None:
        if not (
            self.direction in ("FORWARD", "ROLLBACK")
            and self.previous != self.target
            and self.previous_manifest_sha256 != self.target_manifest_sha256
            and all(isinstance(x, str) and re.fullmatch(r"[a-f0-9]{64}", x) is not None
                    for x in (self.request_sha256, self.previous_manifest_sha256,
                              self.target_manifest_sha256, self.observation_sha256,
                              self.prepare_receipt_sha256))
            and all(isinstance(x, str) and re.fullmatch(r"[a-f0-9]{40}", x) is not None
                    for x in (self.previous, self.target, self.producer))
            and isinstance(self.session, str)
            and re.fullmatch(r"[a-f0-9]{32}", self.session) is not None
        ):
            raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_IDENTITY")

    def identity(self) -> tuple:
        self.validate()
        return (self.request_sha256, self.direction, self.previous_manifest_sha256,
                self.target_manifest_sha256, self.observation_sha256,
                self.prepare_receipt_sha256, self.previous, self.target, self.session,
                self.producer)


_CursorTransfer = DirectedCursorTransfer | PreinitialCursorTransfer


def _directed_cursor_rows(connection: Any, transfer: _CursorTransfer) -> list[dict]:
    rows = connection.execute(
        "SELECT to_jsonb(c) FROM " + _CURSOR_TABLE +
        " c WHERE source_session_id=%s ORDER BY strategy_id FOR UPDATE", (transfer.session,),
    ).fetchall()
    result = []
    for (raw,) in rows:
        state = raw.pop("causal_state")
        if (not isinstance(state, dict) or state.get("version") != 1
                or not isinstance(state.get("by_symbol"), dict)):
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_CAUSAL_STATE")
        raw["causal_state_sha256"] = hashlib.sha256(json.dumps(
            state, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        result.append(raw)
    if len(result) != 2 or {r["strategy_id"] for r in result} != {MAIN_ID, SUB_ID}:
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_DUAL_CURSOR")
    return result


def _directed_expected(
    transfer: _CursorTransfer, expected: list[dict], bundles: tuple[Any, ...],
) -> list[dict]:
    transfer.validate()
    if len(bundles) != 2 or {b.card.strategy_id for b in bundles} != {MAIN_ID, SUB_ID}:
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_PLAN_SCOPE")
    if len(expected) != 2 or {r.get("strategy_id") for r in expected} != {MAIN_ID, SUB_ID}:
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_DUAL_CURSOR")
    rows = sorted(expected, key=lambda r: r["strategy_id"])
    for row in rows:
        bundle = next(b for b in bundles if b.card.strategy_id == row["strategy_id"])
        if (row.get("strategy_version") != bundle.card.strategy_version
                or row.get("entry_plan_fingerprint") != bundle.entry_plan.entry_plan_fingerprint
                or row.get("exit_plan_fingerprint") != bundle.exit_plan.exit_plan_fingerprint
                or row.get("source_session_id") != transfer.session
                or row.get("producer_release_commit") != transfer.producer
                or row.get("consumer_release_commit") != transfer.previous
                or any(type(row.get(k)) is not int or row[k] < 0 for k in (
                    "frame_number", "frame_index", "bootstrap_publication_id",
                    "last_publication_id",
                ))
                or row["bootstrap_publication_id"] <= 0
                or row["last_publication_id"] < row["bootstrap_publication_id"]
                or not isinstance(row.get("causal_state_sha256"), str)
                or re.fullmatch(r"[a-f0-9]{64}", row["causal_state_sha256"]) is None):
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_EXPECTED_CURSOR")
    # Copy the exact JSON snapshot so the caller cannot mutate our CAS input.
    return json.loads(json.dumps(rows, sort_keys=True, allow_nan=False))


def _directed_event(connection: Any, transfer: _CursorTransfer, direction: str) -> Any:
    return connection.execute(
        "SELECT previous_generation,target_generation,previous_receipt_sha256,"
        "target_receipt_sha256,previous_release,target_release,source_session_id,"
        "producer_release_commit,before_cursors FROM " + _DIRECTED_TRANSFERS +
        " WHERE request_sha256=%s AND direction=%s",
        (transfer.request_sha256, direction),
    ).fetchone()


def _directed_actor_lock(connection: Any) -> None:
    if connection.execute("SELECT current_user,session_user").fetchone() != ("cripta", "cripta"):
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_ACTOR")
    if connection.execute(
        "SELECT pg_try_advisory_xact_lock(hashtext('R06_P90_PG_ONLY_ENTRY_DECISION_OWNER'))",
    ).fetchone() != (True,):
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_OWNER_BUSY")


def _cas_cursor_transfer(
    connection: Any, transfer: _CursorTransfer, before: list[dict],
) -> None:
    """Existing exact dual-cursor CAS shared by the two typed audit paths."""
    if _directed_cursor_rows(connection, transfer) != before:
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_CURSOR_DRIFT")
    for row in before:
        ids = {row["bootstrap_publication_id"], row["last_publication_id"]}
        found = connection.execute(
            "SELECT publication_id FROM analytics.market_publications "
            "WHERE publication_id=ANY(%s) AND source_session_id=%s "
            "AND producer_release_commit=%s AND publication_status='WATERMARKS_ONLY'",
            (sorted(ids), transfer.session, transfer.producer),
        ).fetchall()
        if {r[0] for r in found} != ids:
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_PUBLICATION_LINEAGE")
        changed = connection.execute(
            "UPDATE " + _CURSOR_TABLE + " SET consumer_release_commit=%s "
            "WHERE strategy_id=%s AND strategy_version=%s AND source_session_id=%s "
            "AND consumer_release_commit=%s AND frame_number=%s AND frame_index=%s "
            "AND last_publication_id=%s",
            (transfer.target, row["strategy_id"], row["strategy_version"], transfer.session,
             transfer.previous, row["frame_number"], row["frame_index"],
             row["last_publication_id"]),
        )
        if changed.rowcount != 1:
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_CAS")
    after = [{**row, "consumer_release_commit": transfer.target} for row in before]
    if _directed_cursor_rows(connection, transfer) != after:
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_POSTCONDITION")


def transfer_directed_cursors(
    connection: Any, *, transfer: DirectedCursorTransfer, expected: list[dict],
    bundles: tuple[Any, ...], verify_admission: Callable[[DirectedCursorTransfer], None],
) -> None:
    """Same-epoch atomic CAS of both stopped cursors; never call legacy registrar.

    The fixed controller child supplies independently attested directed graph
    evidence. This operation must run on the existing dedicated idle cripta
    backend, with the reviewed release lock and both source artifacts verified
    by the controller. A durable existing event is reconciliation, not replay.
    """
    if not isinstance(transfer, DirectedCursorTransfer):
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_IDENTITY")
    before = _directed_expected(transfer, expected, bundles)
    verify_admission(transfer)
    with guarded_adoption_transaction(connection, session=transfer.session,
                                      producer=transfer.producer):
        _directed_actor_lock(connection)
        _require_safe_existing_checkpoint_bridge(connection)
        if _directed_event(connection, transfer, transfer.direction) is not None:
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_RECONCILE_REQUIRED")
        if transfer.direction == "ROLLBACK":
            forward = _directed_event(connection, transfer, "FORWARD")
            # The rollback may select a fresh rollback generation of the same
            # predecessor artifact, not reactivate the superseded generation.
            if (forward is None or forward[1] != transfer.previous_generation
                    or forward[3] != transfer.previous_receipt_sha256
                    or forward[4:8] != (transfer.target, transfer.previous,
                                       transfer.session, transfer.producer)):
                raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_ROLLBACK_LINEAGE")
        elif _directed_event(connection, transfer, "ROLLBACK") is not None:
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_RECONCILE_REQUIRED")
        _cas_cursor_transfer(connection, transfer, before)
        connection.execute(
            "INSERT INTO " + _DIRECTED_TRANSFERS +
            " (request_sha256,direction,previous_generation,target_generation,"
            "previous_receipt_sha256,target_receipt_sha256,previous_release,target_release,"
            "source_session_id,producer_release_commit,before_cursors) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (*transfer.identity(), Jsonb(before)),
        )


def reconcile_directed_cursors(
    connection: Any, *, transfer: DirectedCursorTransfer, expected: list[dict],
    bundles: tuple[Any, ...],
) -> None:
    """Read back an uncertain COMMIT; never write or repeat the transfer.

    Only while the stopped owner is fenced, before any next cursor progress.
    A missing event or different cursor is not permission to reissue DML.
    """
    if not isinstance(transfer, DirectedCursorTransfer):
        raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_IDENTITY")
    before = _directed_expected(transfer, expected, bundles)
    with guarded_adoption_transaction(connection, session=transfer.session,
                                      producer=transfer.producer):
        _directed_actor_lock(connection)
        event = _directed_event(connection, transfer, transfer.direction)
        if event != (*transfer.identity()[2:], before):
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_EVENT_UNVERIFIED")
        after = [{**row, "consumer_release_commit": transfer.target} for row in before]
        if _directed_cursor_rows(connection, transfer) != after:
            raise R06ResumeBlocked("R06_DIRECTED_TRANSFER_CURSOR_DRIFT")


def _preinitial_event(connection: Any, transfer: PreinitialCursorTransfer, direction: str) -> Any:
    return connection.execute(
        "SELECT previous_manifest_sha256,target_manifest_sha256,observation_sha256,"
        "prepare_receipt_sha256,previous_release,target_release,source_session_id,"
        "producer_release_commit,before_cursors FROM " + _PREINITIAL_TRANSFERS +
        " WHERE request_sha256=%s AND direction=%s",
        (transfer.request_sha256, direction),
    ).fetchone()


def _preinitial_transfer_scope(connection: Any, transfer: PreinitialCursorTransfer) -> None:
    if any(_directed_event(connection, transfer, direction) is not None
           for direction in ("FORWARD", "ROLLBACK")):
        raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_DIRECTED_REQUEST")


def transfer_preinitial_cursors(
    connection: Any, *, transfer: PreinitialCursorTransfer, expected: list[dict],
    bundles: tuple[Any, ...], verify_admission: Callable[[PreinitialCursorTransfer], None],
) -> None:
    """Artifact-only bootstrap CAS; caller supplies fixed reviewed admission."""
    if not isinstance(transfer, PreinitialCursorTransfer):
        raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_IDENTITY")
    before = _directed_expected(transfer, expected, bundles)
    verify_admission(transfer)
    with guarded_adoption_transaction(connection, session=transfer.session,
                                      producer=transfer.producer):
        _directed_actor_lock(connection)
        _require_safe_existing_checkpoint_bridge(connection)
        _preinitial_transfer_scope(connection, transfer)
        if _preinitial_event(connection, transfer, transfer.direction) is not None:
            raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_RECONCILE_REQUIRED")
        if transfer.direction == "ROLLBACK":
            forward = _preinitial_event(connection, transfer, "FORWARD")
            reciprocal = (
                transfer.target_manifest_sha256, transfer.previous_manifest_sha256,
                transfer.observation_sha256, transfer.prepare_receipt_sha256,
                transfer.target, transfer.previous, transfer.session, transfer.producer,
            )
            if forward is None or forward[:8] != reciprocal:
                raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_ROLLBACK_LINEAGE")
        elif _preinitial_event(connection, transfer, "ROLLBACK") is not None:
            raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_RECONCILE_REQUIRED")
        _cas_cursor_transfer(connection, transfer, before)
        connection.execute(
            "INSERT INTO " + _PREINITIAL_TRANSFERS +
            " (request_sha256,direction,previous_manifest_sha256,target_manifest_sha256,"
            "observation_sha256,prepare_receipt_sha256,previous_release,target_release,"
            "source_session_id,producer_release_commit,before_cursors) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (*transfer.identity(), Jsonb(before)),
        )


def reconcile_preinitial_cursors(
    connection: Any, *, transfer: PreinitialCursorTransfer, expected: list[dict],
    bundles: tuple[Any, ...],
) -> None:
    """Reconcile the exact artifact event and both cursors, never repeat DML."""
    if not isinstance(transfer, PreinitialCursorTransfer):
        raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_IDENTITY")
    before = _directed_expected(transfer, expected, bundles)
    with guarded_adoption_transaction(connection, session=transfer.session,
                                      producer=transfer.producer):
        _directed_actor_lock(connection)
        _preinitial_transfer_scope(connection, transfer)
        event = _preinitial_event(connection, transfer, transfer.direction)
        if event != (*transfer.identity()[2:], before):
            raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_EVENT_UNVERIFIED")
        after = [{**row, "consumer_release_commit": transfer.target} for row in before]
        if _directed_cursor_rows(connection, transfer) != after:
            raise R06ResumeBlocked("R06_PREINITIAL_TRANSFER_CURSOR_DRIFT")


def scope_waits_at_bootstrap(connection: Any, *, pin: Any, strategy: str,
                             version: str, symbols: tuple[str, ...]) -> bool:
    """A global bootstrap fence can precede the next trade of a quiet scope.

    Never move the cursor or waive the dispatcher's ahead-of-publication guard.
    Only an untouched, exactly attested global bootstrap fence may wait.
    """
    saved = connection.execute(
        "SELECT frame_number,frame_index,bootstrap_publication_id,causal_state "
        "FROM strategy_entry.p90_scoped_native_consumer_checkpoints "
        "WHERE strategy_id=%s AND strategy_version=%s AND source_session_id=%s",
        (strategy, version, pin.source_session_id),
    ).fetchone()
    if saved is None:
        raise R06ResumeBlocked("R06_SCOPE_CHECKPOINT_MISSING")
    frame, index, bootstrap_id, state = saved
    cursor = (frame, index)
    def maximum(watermarks: dict, scope: tuple[str, ...]) -> tuple[int, int]:
        return max((watermarks[s]["frame_number"], watermarks[s]["frame_index"])
                   for s in scope)
    if cursor <= maximum(pin.native_watermarks, symbols):
        return False
    if state != {"version": 1, "by_symbol": {}}:
        # A real accepted decision cursor ahead of publication still fails.
        return False
    bootstrap = connection.execute(
        "SELECT source_session_id,producer_release_commit,native_watermarks "
        "FROM analytics.market_publications WHERE publication_id=%s", (bootstrap_id,),
    ).fetchone()
    bootstrap_watermarks = bootstrap[2] if bootstrap is not None else None
    if (bootstrap is None or bootstrap[:2] != (pin.source_session_id,
                                              pin.producer_release_commit)
            or pin.publication_id < bootstrap_id
            or not isinstance(bootstrap_watermarks, dict)
            or not set(FIVE) <= set(bootstrap_watermarks)
            or not set(FIVE) <= set(pin.native_watermarks)
            or cursor != maximum(bootstrap_watermarks, FIVE)
            or cursor > maximum(pin.native_watermarks, FIVE)):
        raise R06ResumeBlocked("R06_BOOTSTRAP_SCOPE_FENCE_UNVERIFIED")
    return True

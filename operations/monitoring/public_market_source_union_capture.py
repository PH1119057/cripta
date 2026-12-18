"""Optional two-transport source capture INSIDE the existing Native MarketSource.

This is not a service or independently owned source. Both Bybit public WS
transports live inside one process holding the native producer's PostgreSQL
advisory lock. All upstream topics come from an exact reviewed consumer
manifest and are subscribed once per product. PublicTrade of P90 instruments
continues through the original durable native journal before cursor advance.
Non-P90 market facts currently emit *compact* second-level rows, not raw tape.
No consumer cutover, Strategy, account, Exchange, private API or LIVE right.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import psycopg
import websocket

from bybit_workbench.domain.models import Candle
from bybit_workbench.market_data.demand_epoch import epoch_symbols
from bybit_workbench.market_data.demand_history import (
    commit_demand_pages,
    demand_candle_key,
    missing_pages,
)
from bybit_workbench.market_data.demand_union import CapturePlan, PhysicalDemand
from bybit_workbench.market_data.market_publication import (
    publish_market_source_second,
)
from bybit_workbench.market_data.public_closed_kline_gap_repair import (
    ClosedGapPage,
    ClosedGapRepairUnavailable,
    commit_verified_closed_gap_pages,
    fetch_verified_bybit_closed_page,
    plan_missing_closed_pages,
)
from bybit_workbench.market_data.market_source_public_candles import (
    ClosedKlineSourceInvalid,
)
from bybit_workbench.market_data.public_forming_minute_source import (
    persist_forming_minute_fact,
)
from bybit_workbench.market_data.public_market_rest_source import (
    Dataset as RestDataset,
    PublicMarketRestFact,
    PublicMarketRestInvalid,
    fetch_public_market_rest,
)
from bybit_workbench.market_data.public_rest_observations import (
    persist_public_rest_fact,
)
from bybit_workbench.market_data.public_source_event_codec import (
    PublicSourceFrameInvalid,
    decode_bybit_public_frame,
)
from bybit_workbench.market_data.r11_optional_original_frame_journal import (
    R11OriginalFrameUnavailable,
    R11OriginalPublicFrame,
    append_r11_original_optional_frames,
    make_r11_original_optional_frame,
    r11_original_storage_headroom_ok,
)
from bybit_workbench.market_data.public_source_quality import (
    PublicSourceQualityEvent,
    Quality,
    persist_public_source_quality_events,
)
from bybit_workbench.market_data.public_source_second_store import (
    COMPACT_PROJECTION_ONLY_REASONS,
    PublicSecondAccumulator,
    PublicSourceSecondUnavailable,
    persist_compact_source_seconds,
)
from bybit_workbench.market_data.shared_closed_candles import MarketCandleKey
from bybit_workbench.market_data.source_required_feed_manifest import (
    PublicFeedUnion,
    RequiredPublicFeed,
    SourceManifestInvalid,
    union_public_feed_requirements,
)
from bybit_workbench.market_data.source_stall_diagnostics import (
    SourceStallDiagnostics,
    diagnostic_event,
    start_source_stall_diagnostics,
)
from bybit_workbench.market_identity import (
    BYBIT_PUBLIC_MARKET_SOURCE_ID,
    bybit_instrument_id,
)

_PUBLIC_WS = {
    "SPOT": "wss://stream.bybit.kz/v5/public/spot",
    "LINEAR": "wss://stream.bybit.kz/v5/public/linear",
}
_MAX_QUEUE = 8192
# Admission fence uses the existing required-queue wait budget. One-second
# immutable publication may need a successor boundary; never wait forever.
_SCOPED_FENCE_WAIT_SECONDS = 0.25
_SCOPED_LOSS_PUBLICATION_WAIT_SECONDS = 3.0
_SCOPED_WRITER_STOP_WAIT_SECONDS = 3.0
_SCOPED_FAIL_STOP_EXIT = 70
_SCOPED_TIMEOUT_CODES = frozenset({
    "PUBLIC_SCOPED_PUBLICATION_FENCE_TIMEOUT",
    "PUBLIC_SCOPED_LOSS_PUBLICATION_TIMEOUT",
})
_R11_ORIGINAL_BATCH_MAX = 64
_REPAIR_PAGES_PER_WINDOW = 20
_REPAIR_RESCAN_SECONDS = 900
_REPAIR_PROVIDER_SPACING_SECONDS = 0.30
_REPAIR_PROVIDER_SETTLE_SECONDS = 10


_SourceFrame = tuple[str, str, dict[str, object], datetime]


def _linear_transport_failure_reason(exc: Exception) -> str:
    """Stable public-only evidence for a fatal required LINEAR reader exit."""
    message = str(exc).strip()
    if (
        3 <= len(message) <= 96
        and message.upper() == message
        and message.replace("_", "").isalnum()
    ):
        suffix = message
    else:
        suffix = type(exc).__name__.upper()
    return ("PUBLIC_LINEAR_TRANSPORT_FATAL_" + suffix)[:127]



_RECOVERABLE_REQUIRED_LINEAR_CODES = frozenset({
    "FULL",
    "WEBSOCKETCONNECTIONCLOSEDEXCEPTION",
    "PUBLIC_FEED_STREAM_CLOSED",
    "PUBLIC_FEED_TRANSPORT_HEARTBEAT_LOST",
    "CONNECTIONRESETERROR",
    "BROKENPIPEERROR",
    "TIMEOUTERROR",
    "OSERROR",
    *_SCOPED_TIMEOUT_CODES,
})
_REQUIRED_LINEAR_FAILED = (
    "PUBLIC_FEED_TRANSPORT_FAILED:PUBLIC_LINEAR_TRANSPORT_FATAL_"
)


def _recoverable_required_linear_transport_gap(exc: Exception) -> bool:
    """Only a durable native session GAP from an exact transient transport.

    The one-writer native main loop already retries NativeSourceInputUnverified
    after 2 seconds. This adapter must not extend that retry permission to
    malformed provider data, PostgreSQL, unknown/mixed errors or failed GAP
    persistence. A new successful subscription gets a NEW source_session_id.
    """
    code = str(exc)
    return (
        type(exc) is PublicSourceSecondUnavailable
        and code.startswith(_REQUIRED_LINEAR_FAILED)
        and code[len(_REQUIRED_LINEAR_FAILED):]
        in _RECOVERABLE_REQUIRED_LINEAR_CODES
    )



@dataclass(frozen=True, slots=True)
class _ScopedStateLoss:
    epoch: str
    at: datetime
    # None means the discarded frames do not prove field-level continuity.
    ticker_fields: frozenset[str] | None = None
    publication_ready: threading.Event = field(
        default_factory=threading.Event, compare=False, repr=False,
    )


class _ScopedPublicationRetry(RuntimeError):
    """An uncommitted publication raced a scoped loss; retry without GAP."""


class _ScopedPublicationTimeout(TimeoutError):
    """Publication continuity cannot be proved within the bounded handoff."""


def _await_scoped_writer_stop(writer_finished: threading.Event) -> None:
    """A stuck outer COMMIT must not leave this producer alive forever.

    The network worker has already set done and recorded the typed failure.
    Give the sole writer a bounded chance to commit GAP. If even that cannot
    finish, terminate ONLY this process; systemd's existing on-failure restart
    and native _session_start close the unclean epoch under the producer lock.
    No cancellation API, second SQL writer, or same-epoch unknown-commit retry.
    """
    if not writer_finished.wait(_SCOPED_WRITER_STOP_WAIT_SECONDS):
        os._exit(_SCOPED_FAIL_STOP_EXIT)


class _ScopedStatePipe:
    """P90_MINIMAL current-state buffer; never owns native trade frames.

    Uses the existing optional queue budget, partitioned by physical topic.
    Overflow discards only the affected topic and records a loss fence that
    the sole PG writer must consume before publishing its next current view.
    """

    def __init__(self, topics: frozenset[tuple[str, str]], capacity: int) -> None:
        self.topics = topics
        self._limit = capacity // len(topics)
        if self._limit < 1:
            raise ValueError("SCOPED_STATE_QUEUE_CAPACITY")
        self._lock = threading.Lock()
        # Only actual loss transitions and final publication COMMIT share
        # this gate. Ordinary queue admission never waits on PG reads/INSERT.
        self._publication_lock = threading.Lock()
        self._frames: deque[_SourceFrame] = deque()
        self._counts = dict.fromkeys(topics, 0)
        self._losses: dict[tuple[str, str], _ScopedStateLoss] = {}
        self._awaiting_publication: dict[tuple[str, str], _ScopedStateLoss] = {}
        self._book_snapshot_required: set[tuple[str, str]] = set()

    @staticmethod
    def key(frame: _SourceFrame) -> tuple[str, str]:
        return frame[0], str(frame[2].get("topic") or "")

    @staticmethod
    def _lost_ticker_fields(frame: _SourceFrame) -> frozenset[str] | None:
        msg = frame[2]
        data = msg.get("data")
        if (msg.get("type") != "delta" or not isinstance(data, dict)
                or data.get("symbol") != str(msg.get("topic")).rsplit(".", 1)[-1]
                or not all(isinstance(k, str) for k in data)):
            return None
        return frozenset(k for k in data if k != "symbol")

    def _admit_if_room_locked(self, frame: _SourceFrame) -> bool:
        key = self.key(frame)
        if (key in self._book_snapshot_required
                and frame[2].get("type") != "snapshot"):
            # Deltas are already invalid until a new original snapshot.
            return True
        if self._counts[key] >= self._limit:
            return False
        self._book_snapshot_required.discard(key)
        self._frames.append(frame)
        self._counts[key] += 1
        return True

    def put_nowait(self, frame: _SourceFrame) -> _ScopedStateLoss | None:
        """Stage admission/loss; the network enqueue must await loss receipt."""
        key = self.key(frame)
        if key not in self.topics:
            raise queue.Full
        with self._lock:
            if self._admit_if_room_locked(frame):
                return None
        # Full does not yet mean loss. Retain the incoming frame until the
        # discard can linearize; don't hold the queue lock while waiting.
        if not self._publication_lock.acquire(timeout=_SCOPED_FENCE_WAIT_SECONDS):
            raise _ScopedPublicationTimeout("PUBLIC_SCOPED_PUBLICATION_FENCE_TIMEOUT")
        try:
            with self._lock:
                if self._admit_if_room_locked(frame):
                    return None
                retained: deque[_SourceFrame] = deque()
                lost_fields = (
                    self._lost_ticker_fields(frame)
                    if key[1].startswith("tickers.") else None
                )
                for queued in self._frames:
                    if self.key(queued) != key:
                        retained.append(queued)
                    elif lost_fields is not None:
                        fields = self._lost_ticker_fields(queued)
                        lost_fields = None if fields is None else lost_fields | fields
                prior = self._losses.get(key)
                if prior is not None and prior.epoch == frame[1]:
                    if prior.ticker_fields is None or lost_fields is None:
                        lost_fields = None
                    else:
                        lost_fields = lost_fields | prior.ticker_fields
                self._frames = retained
                self._counts[key] = 0
                at = frame[3]
                if prior is not None and prior.epoch == frame[1]:
                    at = max(at, prior.at)
                waiting = self._awaiting_publication.get(key)
                if waiting is not None and waiting.epoch == frame[1]:
                    at = max(at, waiting.at)
                    receipt = waiting.publication_ready
                else:
                    receipt = threading.Event()
                loss = _ScopedStateLoss(frame[1], at, lost_fields, receipt)
                self._losses[key] = loss
                self._awaiting_publication[key] = loss
                if key[1].startswith("orderbook.50."):
                    self._book_snapshot_required.add(key)
                # The overflow frame itself is not a recovery observation.
                return loss
        finally:
            self._publication_lock.release()

    def confirm_publication(
        self, publication_id: int, second: datetime,
        refs: dict[str, dict[str, dict[str, object]]],
    ) -> None:
        """Called ONLY after a newly inserted outer COMMIT returned success.

        A pre-loss immutable publication can still be the latest row when
        COMMIT won the loss race. A successful overflow enqueue is not
        acknowledged until its later, committed affected ref is absent or
        proven newer than the loss. The existing read-path remains unchanged.
        """
        if type(publication_id) is not int or publication_id <= 0:
            return
        with self._lock:
            for key, loss in tuple(self._awaiting_publication.items()):
                cutoff = loss.at.replace(microsecond=0)
                if key in self._losses or second <= cutoff:
                    continue
                product, topic = key
                instrument = bybit_instrument_id(product.lower(), topic.rsplit(".", 1)[-1])
                dataset = "ORDERBOOK_50" if topic.startswith("orderbook.50.") else "TICKER"
                ref = refs.get(instrument, {}).get(dataset)
                if ref is not None:
                    stamp = ref.get("observed_second")
                    if not isinstance(stamp, str):
                        continue
                    if ref.get("source_session_id") != loss.epoch:
                        continue
                    try:
                        observed = datetime.fromisoformat(stamp)
                    except ValueError:
                        continue
                    if observed.utcoffset() != timedelta(0) or not cutoff < observed < second:
                        continue
                loss.publication_ready.set()
                del self._awaiting_publication[key]

    @contextmanager
    def publication_commit_guard(
        self, refs: dict[str, dict[str, dict[str, object]]],
    ) -> Iterator[None]:
        """Hold the loss gate only through the actual outer transaction exit.

        The one writer consumes losses before building refs. A new loss
        recorded during the SQL work is still pending here. Abort only if
        that dataset is referenced; already omitted datasets cannot make
        unrelated native/compact evidence unsafe. A reader reaching capacity
        while COMMIT is in flight retains its frame until the gate releases.
        """
        if not self._publication_lock.acquire(timeout=_SCOPED_FENCE_WAIT_SECONDS):
            raise _ScopedPublicationTimeout("PUBLIC_SCOPED_PUBLICATION_FENCE_TIMEOUT")
        try:
            with self._lock:
                for product, topic in self._losses:
                    instrument = bybit_instrument_id(
                        product.lower(), topic.rsplit(".", 1)[-1],
                    )
                    dataset = "ORDERBOOK_50" if topic.startswith("orderbook.50.") else "TICKER"
                    if dataset in refs.get(instrument, {}):
                        raise _ScopedPublicationRetry("PUBLIC_SCOPED_PUBLICATION_LOSS_RACE")
            yield
        finally:
            self._publication_lock.release()

    def get_nowait(self) -> _SourceFrame:
        with self._lock:
            if not self._frames:
                raise queue.Empty
            frame = self._frames.popleft()
            self._counts[self.key(frame)] -= 1
            return frame

    def take_losses(self) -> dict[tuple[str, str], _ScopedStateLoss]:
        with self._lock:
            losses, self._losses = self._losses, {}
            return losses


def _discard_scoped_stale_frame(
    frame: _SourceFrame, *,
    scoped_loss_after: dict[tuple[str, str], datetime],
    aggregate: PublicSecondAccumulator,
) -> bool:
    frame_key = _ScopedStatePipe.key(frame)
    cutoff = scoped_loss_after.get(frame_key)
    if cutoff is None or frame[3] > cutoff:
        return False
    # A frame popped just before a concurrent overflow is another discarded
    # delta; its changed fields are unknown too.
    if frame_key[1].startswith("tickers."):
        instrument = bybit_instrument_id(
            frame_key[0].lower(), frame_key[1].rsplit(".", 1)[-1],
        )
        fields = _ScopedStatePipe._lost_ticker_fields(frame)
        aggregate.invalidate_scoped_pending(
            instrument, dataset="TICKER", fields=fields,
        )
        aggregate.invalidate_ticker_fields(instrument, fields)
    return True


def _p90_scoped_state_topics(
    union: PublicFeedUnion, *, closed_only: bool, r11_original_enabled: bool,
    publish_seconds: bool, p90_symbols: tuple[str, ...],
) -> frozenset[tuple[str, str]]:
    # Preserve other profiles (especially R11 original replay) verbatim.
    expected = {
        ("LINEAR", prefix + symbol)
        for symbol in p90_symbols
        for prefix in ("kline.1.", "kline.5.", "kline.15.",
                       "orderbook.50.", "tickers.", "publicTrade.")
    }
    actual = {(x.product, x.dataset_topic) for x in union.websocket_topics}
    if (closed_only or r11_original_enabled or not publish_seconds
            or set(p90_symbols) != {"APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"}
            or actual != expected or union.rest_inputs
            or union.consumer_requirements != 55
            or {x.consumer_id for x in union.requirements}
            != {"ENTRY_P90", "EXIT_P90", "EXECUTION_P90", "POSITION"}
            or not all(x.required for x in union.websocket_topics)):
        return frozenset()
    return frozenset(k for k in actual if k[1].startswith(("orderbook.50.", "tickers.")))


def _enqueue_source_frame(
    required_pipe: queue.Queue[_SourceFrame],
    optional_pipe: queue.Queue[_SourceFrame] | _ScopedStatePipe,
    frame: _SourceFrame,
    *,
    required: bool,
) -> bool:
    """Keep optional backpressure from consuming required zero-drop capacity."""
    if required:
        required_pipe.put(frame, timeout=0.25)
        return True
    try:
        if isinstance(optional_pipe, _ScopedStatePipe):
            loss = optional_pipe.put_nowait(frame)
            if loss is not None and not loss.publication_ready.wait(
                _SCOPED_LOSS_PUBLICATION_WAIT_SECONDS,
            ):
                raise _ScopedPublicationTimeout("PUBLIC_SCOPED_LOSS_PUBLICATION_TIMEOUT")
        else:
            optional_pipe.put_nowait(frame)
    except queue.Full:
        return False
    return True


def _next_source_frame(
    required_pipe: queue.Queue[_SourceFrame],
    optional_pipe: queue.Queue[_SourceFrame] | _ScopedStatePipe,
) -> _SourceFrame | None:
    """Prefer required causal input; optional telemetry uses spare writer capacity."""
    try:
        return required_pipe.get_nowait()
    except queue.Empty:
        pass
    try:
        return optional_pipe.get_nowait()
    except queue.Empty:
        pass
    try:
        return required_pipe.get(timeout=0.05)
    except queue.Empty:
        pass
    try:
        return optional_pipe.get_nowait()
    except queue.Empty:
        return None


def r11_optional_original_frames_enabled() -> bool:
    """Explicit code-first R11 flag; source installation never auto-enables."""
    value = os.environ.get("CRIPTA_R11_OPTIONAL_ORIGINAL_FRAMES", "0").strip()
    if value not in {"0", "1"}:
        raise SourceManifestInvalid("R11_ORIGINAL_FRAME_FLAG_INVALID")
    return value == "1"


def r11_original_optional_kind(product: str, kind: str) -> bool:
    """No duplicate LINEAR publicTrade or optional cross-product topic."""
    return (
        (product == "SPOT" and kind in ("TRADE", "BOOK"))
        or (product == "LINEAR" and kind in (
            "BOOK", "TICKER", "LIQUIDATION",
        ))
    )


def _r11_optional_frame_preflight(
    connection: psycopg.Connection[Any],
) -> None:
    """Exact migration/SELECT+INSERT but no UPDATE/DELETE, before any WS."""
    table = "analytics.public_source_original_event_frames"
    found = connection.execute(
        "SELECT to_regclass(%s)", (table,),
    ).fetchone()
    if found is None or found[0] is None:
        raise SourceManifestInvalid("R11_ORIGINAL_FRAME_SCHEMA_NOT_INSTALLED")
    rights = connection.execute(
        """SELECT has_table_privilege(current_user,%s,'SELECT'),
                  has_table_privilege(current_user,%s,'INSERT'),
                  has_table_privilege(current_user,%s,'UPDATE'),
                  has_table_privilege(current_user,%s,'DELETE')""",
        (table, table, table, table),
    ).fetchone()
    if rights != (True, True, False, False):
        raise SourceManifestInvalid("R11_ORIGINAL_FRAME_ROLE_GRANTS_INVALID")


_R11_REFERENCE_ANCHORS = ("BTCUSDT", "ETHUSDT")
_R11_MAYAK_REQUIREMENTS = frozenset((
    ("SPOT", "PUBLIC_TRADE"), ("SPOT", "ORDERBOOK_50"),
    ("SPOT", "INSTRUMENT_INFO"),
    ("LINEAR", "PUBLIC_TRADE"), ("LINEAR", "ORDERBOOK_50"),
    ("LINEAR", "TICKER"), ("LINEAR", "LIQUIDATION"),
    ("LINEAR", "ACCOUNT_RATIO"), ("LINEAR", "INSTRUMENT_INFO"),
))


def parse_explicit_source_manifest(
    manifest: str, *, native_symbols: tuple[str, ...],
    mayak_reference_symbols: tuple[str, ...] = (),
) -> PublicFeedUnion:
    """No guessed topic list; the operator must publish exact source consumers."""
    if not manifest or len(manifest) > 300000:
        raise SourceManifestInvalid("SOURCE_UNION_MANIFEST_MISSING")
    try:
        payload = json.loads(manifest)
        if not isinstance(payload, list) or not 1 <= len(payload) <= 5000:
            raise ValueError("list required")
        required = tuple(
            RequiredPublicFeed(**item) for item in payload
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise SourceManifestInvalid(
            "SOURCE_UNION_MANIFEST_PARSE_INVALID"
        ) from exc
    # Current capture activation cannot expand beyond the independently
    # reviewed native producer symbol set. Different SPOT/LINEAR products
    # of the SAME symbol remain valid; no new symbol can be silently
    # subscribed or REST-polled by an optional consumer requirement.
    # The two explicit MAYAK anchors are NOT trading symbols. This exact
    # opt-in keeps R01-R10 native/Entry/Exit/Execution consumers five-only.
    if mayak_reference_symbols not in ((), _R11_REFERENCE_ANCHORS):
        raise SourceManifestInvalid("R11_MAYAK_ANCHOR_UNIVERSE_INVALID")
    approved_native = frozenset(native_symbols)
    anchor_set = frozenset(mayak_reference_symbols)
    if (not approved_native or len(approved_native) != len(native_symbols)
            or approved_native & anchor_set):
        raise SourceManifestInvalid("SOURCE_NATIVE_SYMBOL_SCOPE_INVALID")
    approved = approved_native | anchor_set
    if any(item.symbol not in approved for item in required):
        raise SourceManifestInvalid("SOURCE_OUTSIDE_APPROVED_UNIVERSE")
    reference_rows = [
        item for item in required if item.symbol in anchor_set
    ]
    if any(
        item.consumer_id == "MAYAK_REFERENCE"
        and item.symbol not in anchor_set
        for item in required
    ):
        raise SourceManifestInvalid(
            "R11_MAYAK_REFERENCE_CONSUMER_SCOPE_INVALID"
        )
    if mayak_reference_symbols:
        if (
            len(reference_rows) != 18
            or any(item.consumer_id != "MAYAK_REFERENCE" or item.required
                   or item.timeframe or item.lookback_bars
                   for item in reference_rows)
            or any(
                frozenset((item.product, item.dataset)
                          for item in reference_rows
                          if item.symbol == symbol)
                != _R11_MAYAK_REQUIREMENTS
                or len([item for item in reference_rows
                        if item.symbol == symbol]) != 9
                for symbol in mayak_reference_symbols
            )
        ):
            raise SourceManifestInvalid(
                "R11_MAYAK_ANCHOR_REQUIRED_FEEDS_INVALID"
            )
    elif any(item.consumer_id == "MAYAK_REFERENCE" for item in required):
        raise SourceManifestInvalid("R11_MAYAK_ANCHORS_NOT_ENABLED")
    feeds = union_public_feed_requirements(required)
    # Only the explicitly validated LINEAR one-minute forming adapter is
    # implemented. Confirmed SPOT closed bars use the *same canonical*
    # closed-candle store as LINEAR, never this forming adapter.
    if any(
        item.dataset == "FORMING_KLINE"
        and (item.product != "LINEAR" or item.timeframe != "1")
        for item in required
    ):
        raise SourceManifestInvalid("SOURCE_REQUIRED_FORMING_SCOPE_UNSUPPORTED")
    linear = {
        entry.dataset_topic
        for entry in feeds.websocket_topics if entry.product == "LINEAR"
    }
    for symbol in native_symbols:
        if f"publicTrade.{symbol}" not in linear:
            raise SourceManifestInvalid("SOURCE_P90_NATIVE_TOPIC_MISSING")
    # The five current P90 source consumers require exact confirmed LINEAR
    # 5m/15m close boundaries. A PUBLIC_TRADE or forming kline topic is not
    # a replacement, and an optional feed cannot claim a required window.
    # This only validates the declared feed contract: lookback/ATR/gap
    # readiness must still be proven by PostgreSQL at consumption time.
    confirmed = {
        (item.symbol, item.timeframe)
        for item in required
        if item.dataset == "CLOSED_KLINE"
        and item.product == "LINEAR" and item.required
    }
    if any(
        (symbol, timeframe) not in confirmed
        for symbol in native_symbols for timeframe in ("5", "15")
    ):
        raise SourceManifestInvalid("SOURCE_P90_REQUIRED_CLOSED_KLINE_MISSING")
    # P90_MINIMAL is LINEAR-only. SPOT is mandatory only in the explicit
    # R11 observational anchor profile, never as an implicit source topic.
    if mayak_reference_symbols and not feeds.websocket_batches("SPOT"):
        raise SourceManifestInvalid("SOURCE_SPOT_TRANSPORT_MISSING")
    return feeds


def r03_closed_only_feed_union(
    approved: PublicFeedUnion, *, native_symbols: tuple[str, ...],
) -> PublicFeedUnion:
    """R03 stage: only native LINEAR original trades and confirmed 1/5/15.

    R04 spot/ticker/book/liquidation/REST and R05 publication remain inert.
    The exact input still comes from the full reviewed R01 operator contract.
    """
    if len(native_symbols) != 5 or len(set(native_symbols)) != 5:
        raise SourceManifestInvalid("R03_EXACT_FIVE_SYMBOL_SCOPE_REQUIRED")
    selected = tuple(
        item for item in approved.requirements
        if item.product == "LINEAR"
        and item.symbol in native_symbols
        and item.dataset in ("PUBLIC_TRADE", "CLOSED_KLINE")
    )
    physical = union_public_feed_requirements(selected)
    expected = {
        (symbol, dataset, timeframe)
        for symbol in native_symbols
        for dataset, timeframe in (
            ("PUBLIC_TRADE", ""), ("CLOSED_KLINE", "1"),
            ("CLOSED_KLINE", "5"), ("CLOSED_KLINE", "15"),
        )
    }
    actual = {
        (item.symbol, item.dataset, item.timeframe)
        for item in selected if item.required
    }
    if (
        not expected <= actual
        or physical.rest_inputs
        or physical.websocket_batches("SPOT")
        or len(physical.websocket_topics) != 20
    ):
        raise SourceManifestInvalid("R03_EXACT_CLOSED_ONLY_FEEDS_INVALID")
    return physical


def _connect_subscribe(
    *, product: str,
    union: PublicFeedUnion,
) -> tuple[Any, list[dict[str, object]]]:
    """Every subscription must be ACKED; buffer early original source frames."""
    if product not in _PUBLIC_WS:
        raise SourceManifestInvalid("SOURCE_CATEGORY_UNAUTHORIZED")
    batches = union.websocket_batches(product)
    if not batches:
        raise SourceManifestInvalid("SOURCE_EMPTY_TRANSPORT_UNAUTHORIZED")
    sock = websocket.create_connection(_PUBLIC_WS[product], timeout=10.0)
    sock.settimeout(1.0)
    pending: set[str] = set()
    for i, batch in enumerate(batches):
        request_id = f"cripta-source-{product.lower()}-{i}"
        sock.send(json.dumps({
            "op": "subscribe", "req_id": request_id,
            "args": list(batch),
        }, separators=(",", ":")))
        pending.add(request_id)
    buffered: list[dict[str, object]] = []
    expected_topics = {
        item for batch in batches for item in batch
    }
    deadline = time.monotonic() + 15
    try:
        while pending and time.monotonic() < deadline:
            try:
                raw = sock.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if not raw:
                raise PublicSourceSecondUnavailable(
                    "PUBLIC_FEED_SUBSCRIBE_CLOSED"
                )
            msg = json.loads(raw)
            if not isinstance(msg, dict):
                continue
            if msg.get("op") == "subscribe":
                request_id = msg.get("req_id")
                if (
                    request_id not in pending
                    or msg.get("success") is not True
                    or msg.get("retCode") not in (None, 0)
                ):
                    raise PublicSourceSecondUnavailable(
                        "PUBLIC_FEED_SUBSCRIBE_REJECTED"
                    )
                pending.remove(request_id)
            elif msg.get("topic") in expected_topics:
                buffered.append(msg)
                if len(buffered) > _MAX_QUEUE:
                    raise PublicSourceSecondUnavailable(
                        "PUBLIC_FEED_EARLY_FRAME_OVERFLOW"
                    )
        if pending:
            raise PublicSourceSecondUnavailable(
                "PUBLIC_FEED_SUBSCRIBE_TIMEOUT"
            )
        return sock, buffered
    except Exception:
        sock.close()
        raise




def _scoped_quality_reason(exc: Exception, fallback: str) -> str:
    """Only validated typed codes may enter append-only quality evidence."""
    reason = str(exc)
    if (
        reason.startswith("PUBLIC_")
        and 3 <= len(reason) <= 128
        and all(ch == "_" or ch.isdigit() or "A" <= ch <= "Z"
                for ch in reason)
    ):
        return reason
    return fallback


def _requires_source_recovery(exc: Exception) -> bool:
    """A PG compact-second admission fault is NOT a Bybit book GAP."""
    return not (
        isinstance(exc, PublicSourceSecondUnavailable)
        and str(exc) in COMPACT_PROJECTION_ONLY_REASONS
    )


def _invalidate_scoped_market(
    aggregate: PublicSecondAccumulator, *, topic: str, instrument_id: str,
) -> None:
    """No unrelated data-family reset from a scoped decoder/accumulator fault."""
    if topic.startswith("orderbook.50."):
        aggregate.invalidate_book(instrument_id)
    elif topic.startswith("tickers."):
        aggregate.invalidate_ticker(instrument_id)
    # publicTrade, kline, and liquidation have no derived book/ticker rights.


@dataclass(slots=True)
class _BookResubscribe:
    """One topic-only provider unsubscribe/subscribe with exact ACK fencing.

    No LINEAR transport reconnect and no second MarketSource writer. A
    successful subscribe ACK is NOT a snapshot/READY proof.
    """
    topic: str
    req_id: str
    phase: str
    deadline: float

    @classmethod
    def start(cls, topic: str, now: float) -> _BookResubscribe:
        if not topic.startswith("orderbook.50."):
            raise SourceManifestInvalid("PUBLIC_BOOK_RESUBSCRIBE_SCOPE_INVALID")
        return cls(
            topic=topic, req_id="cripta-book-off-" + uuid4().hex,
            phase="UNSUBSCRIBE", deadline=now + 12.0,
        )

    def command(self) -> str:
        return json.dumps({
            "op": ("unsubscribe" if self.phase == "UNSUBSCRIBE"
                   else "subscribe"),
            "args": [self.topic], "req_id": self.req_id,
        }, separators=(",", ":"))

    def on_ack(self, message: dict[str, object], now: float) -> str | None:
        if message.get("req_id") != self.req_id:
            return None
        if message.get("op") != (
            "unsubscribe" if self.phase == "UNSUBSCRIBE" else "subscribe"
        ) or message.get("success") is not True or message.get("retCode") not in (
            None, 0,
        ):
            raise PublicSourceSecondUnavailable(
                "PUBLIC_BOOK_RESUBSCRIBE_ACK_REJECTED"
            )
        if self.phase == "UNSUBSCRIBE":
            self.phase = "SUBSCRIBE"
            self.req_id = "cripta-book-on-" + uuid4().hex
            self.deadline = now + 12.0
            return self.command()
        if self.phase == "SUBSCRIBE":
            self.phase = "SNAPSHOT"
            self.deadline = now + 12.0
        return None

    def allows(self, message: dict[str, object]) -> bool:
        return (
            self.phase == "SNAPSHOT"
            and message.get("topic") == self.topic
            and message.get("type") == "snapshot"
        )


@dataclass(frozen=True, slots=True)
class _ClosedRepairWindow:
    key: MarketCandleKey
    required: int
    demand: PhysicalDemand | None = None


@dataclass(frozen=True, slots=True)
class _ClosedRepairTask:
    window: _ClosedRepairWindow
    through: datetime
    pages: tuple[ClosedGapPage, ...]


def _closed_repair_windows(
    union: PublicFeedUnion, *, native_symbols: tuple[str, ...],
) -> tuple[_ClosedRepairWindow, ...]:
    """One real repair horizon per product/instrument/timeframe, not per consumer.

    The horizon must be explicit in each required consumer manifest. It is
    NEVER guessed from a Strategy name; optional-only feeds remain optional.
    """
    horizons: dict[tuple[str, str, str], int] = {}
    for item in union.requirements:
        if item.dataset != "CLOSED_KLINE" or not item.required:
            continue
        if (
            item.symbol not in native_symbols
            or not 1 <= item.lookback_bars <= 3000
        ):
            raise SourceManifestInvalid("SOURCE_REPAIR_WINDOW_NOT_DECLARED")
        k = (item.product, item.symbol, item.timeframe)
        horizons[k] = max(horizons.get(k, 0), item.lookback_bars)
    return tuple(
        _ClosedRepairWindow(
            key=MarketCandleKey(
                market_source_id=BYBIT_PUBLIC_MARKET_SOURCE_ID,
                venue_id="venue-bybit",
                instrument_id=bybit_instrument_id(product.lower(), symbol),
                external_symbol=symbol,
                product_category=product,
                timeframe=interval,
            ),
            required=required,
        )
        for (product, symbol, interval), required in sorted(horizons.items())
    )


def _last_settled_close(now: datetime, timeframe: str) -> datetime:
    """Avoid pretending a candle at a just-reached boundary is provider-ready."""
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ClosedGapRepairUnavailable("CLOSED_REPAIR_CLOCK_UNVERIFIED")
    step_seconds = int(timeframe) * 60
    settled = int((now - timedelta(seconds=_REPAIR_PROVIDER_SETTLE_SECONDS)).timestamp())
    return datetime.fromtimestamp(
        settled - settled % step_seconds, UTC,
    )


def _fetch_repair_task(
    task: _ClosedRepairTask, *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    fetch_page: Callable[..., tuple[Candle, ...]] = fetch_verified_bybit_closed_page,
    between_pages: Callable[[float], bool] = lambda _duration: False,
) -> tuple[tuple[Candle, ...], ...]:
    """Network-only: no PostgreSQL connection, service, Strategy or financial API."""
    result: list[tuple[Candle, ...]] = []
    for page in task.pages:
        if between_pages(0.0):
            raise ClosedGapRepairUnavailable("CLOSED_REPAIR_SOURCE_STOPPED")
        result.append(fetch_page(task.window.key, page, received_at=clock()))
        if between_pages(_REPAIR_PROVIDER_SPACING_SECONDS):
            raise ClosedGapRepairUnavailable("CLOSED_REPAIR_SOURCE_STOPPED")
    return tuple(result)


def run_source_union(
    connection: psycopg.Connection[Any], *,
    p90_symbols: tuple[str, ...],
    union: PublicFeedUnion,
    producer_release_commit: str,
    publish_seconds: bool,
    closed_only: bool = False,
    should_stop: Callable[[], bool] | None = None,
    demand_plan: CapturePlan | None = None,
    demand_reconfigure: Callable[[], bool] | None = None,
) -> None:
    """Exact stage-scoped source; all PG writes remain in one native process."""
    r11_original_enabled = r11_optional_original_frames_enabled()
    if (demand_plan is None) != (demand_reconfigure is None):
        raise SourceManifestInvalid("DB_DEMAND_REFRESH_CONTRACT_INVALID")
    if demand_plan is not None and (
        closed_only or r11_original_enabled or not publish_seconds
        or demand_plan.blockers or union != demand_plan.upstream
        or p90_symbols != epoch_symbols(demand_plan)
        or not union.websocket_batches("LINEAR") or union.websocket_batches("SPOT")
        or demand_reconfigure is None
    ):
        raise SourceManifestInvalid("DB_DEMAND_EPOCH_UNVERIFIED")
    r11_anchor_symbols = (
        () if closed_only else tuple(sorted({
            item.symbol for item in union.requirements
            if item.consumer_id == "MAYAK_REFERENCE"
        }))
    )
    if r11_anchor_symbols and (
        r11_anchor_symbols != _R11_REFERENCE_ANCHORS
        or not r11_original_enabled or not publish_seconds or closed_only
        or any(
            item.symbol in r11_anchor_symbols
            and (item.consumer_id != "MAYAK_REFERENCE" or item.required)
            for item in union.requirements
        )
    ):
        raise SourceManifestInvalid(
            "R11_ANCHOR_REQUIREMENTS_OR_CAPTURE_UNVERIFIED"
        )
    if r11_original_enabled:
        if closed_only:
            raise SourceManifestInvalid(
                "R11_ORIGINAL_FRAME_REQUIRES_OPTIONAL_SOURCE_UNION"
            )
        # R11 provider continuity requires the original optional SPOT
        # transport. P90_MINIMAL must turn this capture mode off explicitly.
        if not union.websocket_batches("SPOT"):
            raise SourceManifestInvalid("R11_ORIGINAL_FRAME_SPOT_REQUIRED")
        _r11_optional_frame_preflight(connection)
    if closed_only and (
        publish_seconds
        or any(
            item.product != "LINEAR"
            or item.dataset not in ("PUBLIC_TRADE", "CLOSED_KLINE")
            for item in union.requirements
        )
        or union.rest_inputs
        or union.websocket_batches("SPOT")
    ):
        raise SourceManifestInvalid("R03_CLOSED_ONLY_SOURCE_SCOPE_DRIFT")
    # Open only explicitly required transports. The single native owner and
    # LINEAR journal remain unchanged; no empty SPOT socket or phantom data.
    products = (
        ("SPOT", "LINEAR")
        if not closed_only and union.websocket_batches("SPOT")
        else ("LINEAR",)
    )
    # Avoid a second producer: the native module already owns the PostgreSQL
    # exclusive session lock. The only caller is its main() branch.
    from operations.monitoring import native_public_trade_source as native

    # The physical producer is launched as __main__ by systemd; importing
    # it as a package creates a separate (inert) module stopping variable.
    # The active signal owner must be consulted before an explicit GAP.
    source_stopping = should_stop or (lambda: native.stopping)
    symbols = {
        product: frozenset(
            item.dataset_topic.rsplit(".", 1)[-1]
            for item in union.websocket_topics
            if item.product == product
        )
        for product in products
    }
    intervals = tuple(sorted({
        item.dataset_topic.split(".")[1]
        for item in union.websocket_topics
        if item.product == "LINEAR"
        and item.dataset_topic.startswith("kline.")
    }, key=int))
    spot_intervals = tuple(sorted({
        item.dataset_topic.split(".")[1]
        for item in union.websocket_topics
        if item.product == "SPOT"
        and item.dataset_topic.startswith("kline.")
    }, key=int))
    # Fail closed on an incomplete source/consumer horizon BEFORE opening
    # either public socket or creating an ACTIVE producer source epoch.
    repair_windows = (
        tuple(_ClosedRepairWindow(
            demand_candle_key(need), max(1, need.history_units), need,
        ) for need in demand_plan.physical if need.key.data_type_id == "closed_candle.v1")
        if demand_plan is not None
        else _closed_repair_windows(union, native_symbols=p90_symbols)
    )
    # R04: a required SPOT/REST feed cannot silently use optional isolation.
    if not closed_only and any(
        item.required and (
            item.product == "SPOT"
            or item.dataset in ("ACCOUNT_RATIO", "INSTRUMENT_INFO")
        )
        for item in union.requirements
    ):
        raise SourceManifestInvalid("R04_REQUIRED_OPTIONAL_TRANSPORT_UNSUPPORTED")
    sock: dict[str, Any] = {}
    buffer: dict[str, list[dict[str, object]]] = {}
    # The required LINEAR socket must be ready before the native session.
    # Optional SPOT connect/retry happens on its own worker after LINEAR start.
    sock["LINEAR"], buffer["LINEAR"] = _connect_subscribe(
        product="LINEAR", union=union,
    )
    r09_mirror = (
        None if demand_plan is not None else native._new_r09_postfill_mirror(p90_symbols)
    )
    if r09_mirror is not None:
        r09_mirror.start_epoch(datetime.now(UTC))
    session = native.uuid4().hex
    native._session_start(connection, session)
    native._status("ACTIVE", session=session)
    r09_broker_owner: tuple[threading.Event, threading.Thread] | None = None
    done = threading.Event()
    writer_finished = threading.Event()
    failures: list[str] = []  # Required LINEAR transport only.
    optional_faults: queue.Queue[PublicSourceQualityEvent] = queue.Queue(
        maxsize=128,
    )
    optional_audit_overflow = threading.Event()
    # A scoped book fault must never tear down LINEAR native publicTrade.
    # Only the existing owning network reader sends topic control messages.
    book_requests: dict[str, queue.Queue[str]] = {
        product: queue.Queue(maxsize=max(5, len(symbols[product])))
        for product in products
    }
    book_request_after: dict[tuple[str, str], float] = {}
    book_waiting_snapshot: dict[tuple[str, str], datetime] = {}

    def request_book_snapshot(
        product: str, topic: str, *, received_at: datetime,
    ) -> None:
        key = (product, topic)
        if key not in book_waiting_snapshot:
            book_waiting_snapshot[key] = received_at
        now = time.monotonic()
        if now < book_request_after.get(key, -1.0):
            return
        # Coalesce up to 50 book deltas/sec into ONE bounded repair attempt.
        book_request_after[key] = now + 45.0
        try:
            book_requests[product].put_nowait(topic)
        except queue.Full:
            note_quality(
                product=product, topic=topic,
                symbol=topic.rsplit(".", 1)[-1], quality="UNKNOWN",
                reason="PUBLIC_BOOK_RESUBSCRIBE_QUEUE_FULL",
            )

    transport_epochs: dict[str, str] = {"LINEAR": session}
    fault_seen: dict[tuple[str, str, str, str, str, str], float] = {}
    fault_lock = threading.Lock()

    def note_quality(
        *, product: str, topic: str, symbol: str = "",
        quality: str, reason: str, epoch: str | None = None,
    ) -> None:
        # Network/REST workers enqueue immutable evidence; ONLY the native
        # advisory-lock owner is authorized to persist it in PostgreSQL.
        transport_epoch = epoch or transport_epochs.get(product, session)
        key = (product, topic, symbol, quality, reason, transport_epoch)
        now = time.monotonic()
        with fault_lock:
            if now - fault_seen.get(key, -100000.0) < 60.0:
                return
            if len(fault_seen) >= 512:
                fault_seen.clear()
            fault_seen[key] = now
        event = PublicSourceQualityEvent.create(
            source_session_id=session, transport_epoch_id=transport_epoch,
            product=product, topic=topic, symbol=symbol,
            quality=cast(Quality, quality), reason=reason,
            observed_at=datetime.now(UTC),
        )
        try:
            optional_faults.put_nowait(event)
        except queue.Full:
            # Explicitly signal missing quality audit, not a false healthy
            # status or unrelated LINEAR transport GAP.
            optional_audit_overflow.set()

    # _connect_subscribe() returned only after every declared topic batch was
    # ACKed by the provider.  Persist that exact epoch boundary as RECOVERING,
    # never READY: a later physical frame is still required before a consumer
    # may prove current transport continuity.
    note_quality(
        product="LINEAR", topic="*", quality="RECOVERING",
        reason="PUBLIC_LINEAR_SUBSCRIPTIONS_ACKED",
    )

    required_pipe: queue.Queue[_SourceFrame] = queue.Queue(maxsize=_MAX_QUEUE)
    scoped_topics = _p90_scoped_state_topics(
        union, closed_only=closed_only, r11_original_enabled=r11_original_enabled,
        publish_seconds=publish_seconds, p90_symbols=p90_symbols,
    )
    optional_pipe: queue.Queue[_SourceFrame] | _ScopedStatePipe = (
        _ScopedStatePipe(scoped_topics, _MAX_QUEUE) if scoped_topics
        else queue.Queue(maxsize=_MAX_QUEUE)
    )
    required_topics = frozenset(
        (item.product, item.dataset_topic)
        for item in union.websocket_topics
        if item.required
    )
    # Network workers cannot write PG, so the source session/PG advisory lock
    # remains the single writer across public WS and REST.
    rest_pipe: queue.Queue[PublicMarketRestFact] = queue.Queue(maxsize=256)
    rest_needs = tuple(sorted({
        (item.product, item.symbol, item.dataset)
        for item in union.requirements
        if item.dataset in ("ACCOUNT_RATIO", "INSTRUMENT_INFO")
    }))
    rest_freshness = {
        feed: min(
            item.freshness_seconds for item in union.requirements
            if (item.product, item.symbol, item.dataset) == feed
        )
        for feed in rest_needs
    }
    forming_needs = frozenset({
        (item.product, item.symbol, item.timeframe)
        for item in union.requirements
        if item.dataset == "FORMING_KLINE"
    })
    last_received = {k: time.monotonic() for k in sock}
    # R03: bounded restoration uses a separate network-only worker. All PG
    # planning, original trade journaling and candle writes stay on THIS
    # advisory-lock-owning source thread. Work/results each have one slot.
    repair_jobs: queue.Queue[_ClosedRepairTask] = queue.Queue(maxsize=1)
    repair_results: queue.Queue[
        tuple[_ClosedRepairTask, tuple[tuple[Candle, ...], ...], str]
    ] = queue.Queue(maxsize=1)

    diagnostics: SourceStallDiagnostics | None = None

    def read(product: str) -> None:
        pending = list(buffer.get(product, []))
        last_ping = time.monotonic()
        book_states: dict[str, _BookResubscribe] = {}
        known_books = frozenset(
            item.dataset_topic for item in union.websocket_topics
            if item.product == product
            and item.dataset_topic.startswith("orderbook.50.")
        )
        while not done.is_set() and not source_stopping():
            diagnostic_event(diagnostics, "stage", product, "READER_LOOP")
            try:
                if product not in sock:
                    # Every reconnect is a NEW, independent transport epoch;
                    # it never repairs source gaps from a previous epoch.
                    next_epoch = uuid4().hex
                    transport_epochs[product] = next_epoch
                    current_sock, early = _connect_subscribe(
                        product=product, union=union,
                    )
                    sock[product] = current_sock
                    pending.extend(early)
                    last_ping = time.monotonic()
                    last_received[product] = last_ping
                    if product == "SPOT":
                        note_quality(
                            product=product, topic="*", quality="RECOVERING",
                            reason="PUBLIC_SPOT_SUBSCRIPTIONS_ACKED",
                        )
                # Do not stop/reconnect the native LINEAR reader when a
                # derived book loses a snapshot: resubscribe ONLY its topic.
                try:
                    requested_topic = book_requests[product].get_nowait()
                except queue.Empty:
                    requested_topic = ""
                if requested_topic and requested_topic in known_books:
                    if requested_topic not in book_states:
                        state = _BookResubscribe.start(
                            requested_topic, time.monotonic(),
                        )
                        try:
                            sock[product].send(state.command())
                            book_states[requested_topic] = state
                        except (OSError, websocket.WebSocketException):
                            note_quality(
                                product=product, topic=requested_topic,
                                symbol=requested_topic.rsplit(".", 1)[-1],
                                quality="UNKNOWN",
                                reason="PUBLIC_BOOK_RESUBSCRIBE_SEND_FAILED",
                            )
                for stale_topic, state in tuple(book_states.items()):
                    if time.monotonic() > state.deadline:
                        note_quality(
                            product=product, topic=stale_topic,
                            symbol=stale_topic.rsplit(".", 1)[-1],
                            quality="UNKNOWN",
                            reason="PUBLIC_BOOK_RESUBSCRIBE_TIMEOUT",
                        )
                        del book_states[stale_topic]
                if pending:
                    diagnostic_event(diagnostics, "stage", product, "BUFFERED_FRAME")
                    item = pending.pop(0)
                else:
                    diagnostic_event(diagnostics, "stage", product, "WS_RECEIVE")
                    try:
                        raw = sock[product].recv()
                    except websocket.WebSocketTimeoutException:
                        raw = None
                    if raw == "":
                        raise PublicSourceSecondUnavailable(
                            "PUBLIC_FEED_STREAM_CLOSED"
                        )
                    diagnostic_event(diagnostics, "stage", product, "WS_JSON_DECODE")
                    item = json.loads(raw) if raw is not None else None
                diagnostic_event(diagnostics, "receive", product, item)
                diagnostic_event(diagnostics, "stage", product, "READER_LOOP")
                now = time.monotonic()
                if isinstance(item, dict):
                    if item.get("op") == "pong" or item.get("ret_msg") == "pong":
                        last_received[product] = now
                    elif item.get("op") in ("unsubscribe", "subscribe"):
                        last_received[product] = now
                        for topic, state in tuple(book_states.items()):
                            if item.get("req_id") != state.req_id:
                                continue
                            try:
                                next_command = state.on_ack(item, now)
                                if next_command:
                                    sock[product].send(next_command)
                            except (
                                PublicSourceSecondUnavailable, OSError,
                                websocket.WebSocketException,
                            ):
                                note_quality(
                                    product=product, topic=topic,
                                    symbol=topic.rsplit(".", 1)[-1],
                                    quality="UNKNOWN",
                                    reason="PUBLIC_BOOK_RESUBSCRIBE_ACK_INVALID",
                                )
                                del book_states[topic]
                            break
                    elif item.get("topic"):
                        last_received[product] = now
                        topic = str(item["topic"])
                        recovery = book_states.get(topic)
                        if recovery is not None and not recovery.allows(item):
                            # No stale book delta/old socket frame may satisfy
                            # a new snapshot requirement.
                            continue
                        frame = (
                            product, transport_epochs[product],
                            item, datetime.now(UTC),
                        )
                        frame_required = (
                            (product, topic) in required_topics
                            and (product, topic) not in scoped_topics
                        )
                        diagnostic_event(diagnostics, "stage", product, "ENQUEUE")
                        diagnostic_event(diagnostics, "enqueue", frame)
                        accepted = _enqueue_source_frame(
                            required_pipe, optional_pipe, frame,
                            required=frame_required,
                        )
                        diagnostic_event(diagnostics, "stage", product, "READER_LOOP")
                        if not accepted:
                            note_quality(
                                product=product, topic=topic,
                                symbol=topic.rsplit(".", 1)[-1],
                                quality="UNKNOWN",
                                reason="PUBLIC_OPTIONAL_QUEUE_BACKPRESSURE",
                                epoch=transport_epochs[product],
                            )
                            continue
                        if recovery is not None:
                            # Only the source writer may assert verified
                            # snapshot after decoding + applying this frame.
                            del book_states[topic]
                if now - last_ping > 20:
                    sock[product].send('{"op":"ping"}')
                    last_ping = now
                if now - last_received[product] > 65:
                    raise PublicSourceSecondUnavailable(
                        "PUBLIC_FEED_TRANSPORT_HEARTBEAT_LOST"
                    )
            except Exception as exc:
                if product == "LINEAR":
                    reason = _linear_transport_failure_reason(exc)
                    failures.append(reason)
                    note_quality(
                        product="LINEAR", topic="*", quality="GAP",
                        reason=reason,
                    )
                    done.set()
                    if isinstance(exc, _ScopedPublicationTimeout):
                        _await_scoped_writer_stop(writer_finished)
                    return
                # Only SPOT is optional in the exact approved R01 manifest.
                # Never GAP the original LINEAR journal for its outage.
                prior_epoch = transport_epochs.get(product, session)
                was_connected = product in sock
                # Invalidate queued frames IMMEDIATELY on disconnect.
                # Even while retry is waiting, the previous epoch must not
                # be accepted into the current compact market source.
                transport_epochs[product] = uuid4().hex
                note_quality(
                    product="SPOT", topic="*",
                    quality=("GAP" if was_connected else "NO_DATA"),
                    reason="PUBLIC_SPOT_TRANSPORT_UNAVAILABLE",
                    epoch=prior_epoch,
                )
                previous = sock.pop(product, None)
                if previous is not None:
                    try:
                        previous.close()
                    except Exception:
                        note_quality(
                            product="SPOT", topic="*", quality="UNKNOWN",
                            reason="PUBLIC_SPOT_SOCKET_CLOSE_UNVERIFIED",
                            epoch=prior_epoch,
                        )
                pending.clear()
                book_states.clear()
                if done.wait(5.0):
                    return

    workers = [
        threading.Thread(target=read, args=(product,), daemon=True)
        for product in products
    ]

    def read_rest() -> None:
        # No implicit burst retry: one source-owned bounded poll cadence per
        # explicit physical REST feed. A failure leaves missing/stale evidence
        # in the shared publication. The original WS reader is uninterrupted.
        due = {feed: 0.0 for feed in rest_needs}
        last_received_rest: dict[tuple[str, str, str], float] = {}
        while not done.is_set() and not source_stopping():
            for product, symbol, dataset in rest_needs:
                if done.is_set() or source_stopping():
                    return
                key = (product, symbol, dataset)
                now = time.monotonic()
                if now < due[key]:
                    continue
                due[key] = now + (
                    300.0 if dataset == "ACCOUNT_RATIO" else 900.0
                )
                try:
                    fact = fetch_public_market_rest(
                        dataset=cast(RestDataset, dataset),
                        product=product, symbol=symbol,
                    )
                    rest_pipe.put(fact, timeout=0.25)
                    last_received_rest[key] = time.monotonic()
                except PublicMarketRestInvalid:
                    # No false healthy response, no silence on optional REST.
                    note_quality(
                        product=product, symbol=symbol,
                        topic=("REST:market/account-ratio:" + symbol
                               if dataset == "ACCOUNT_RATIO"
                               else "REST:market/instruments-info:" + symbol),
                        quality=(
                            "STALE"
                            if key in last_received_rest and (
                                now - last_received_rest[key]
                                > rest_freshness[key]
                            )
                            else "NO_DATA"
                        ),
                        reason="PUBLIC_REST_UNVERIFIED",
                    )
                    continue
                except (OSError, TimeoutError):
                    note_quality(
                        product=product, symbol=symbol,
                        topic=("REST:market/account-ratio:" + symbol
                               if dataset == "ACCOUNT_RATIO"
                               else "REST:market/instruments-info:" + symbol),
                        quality=(
                            "STALE"
                            if key in last_received_rest and (
                                now - last_received_rest[key]
                                > rest_freshness[key]
                            )
                            else "NO_DATA"
                        ),
                        reason="PUBLIC_REST_UNAVAILABLE",
                    )
                    continue
                except queue.Full:
                    note_quality(
                        product=product, symbol=symbol,
                        topic=("REST:market/account-ratio:" + symbol
                               if dataset == "ACCOUNT_RATIO"
                               else "REST:market/instruments-info:" + symbol),
                        quality="UNKNOWN", reason="PUBLIC_REST_PIPE_OVERFLOW",
                    )
                    continue
            done.wait(0.20)

    if rest_needs:
        workers.append(threading.Thread(target=read_rest, daemon=True))

    def read_closed_gap_repair() -> None:
        # Strictly no DB session/connection in network workers. A failed
        # provider page is a scoped R03 repair fault, not a reason to stop
        # original native publicTrade.
        while not done.is_set() and not source_stopping():
            try:
                task = repair_jobs.get(timeout=0.20)
            except queue.Empty:
                continue
            try:
                batches = _fetch_repair_task(
                    task, between_pages=done.wait,
                )
                reason = ""
            except (ClosedGapRepairUnavailable, OSError, ValueError) as exc:
                batches, reason = (), str(exc)
            except Exception:
                batches, reason = (), "CLOSED_REPAIR_PROVIDER_UNVERIFIED"
            while not done.is_set() and not source_stopping():
                try:
                    repair_results.put((task, batches, reason), timeout=0.20)
                    break
                except queue.Full:
                    continue

    if repair_windows:
        workers.append(threading.Thread(
            target=read_closed_gap_repair, daemon=True,
        ))
    for worker in workers:
        worker.start()

    aggregate = PublicSecondAccumulator(session=session)
    # R05 publication keeps per-consumer TTL but one physical feed/ref;
    # native P90 original publicTrade remains the separate exact journal.
    public_requirements = tuple(
        item for item in union.requirements if item.dataset in (
            "PUBLIC_TRADE", "TICKER", "ORDERBOOK_50", "LIQUIDATION",
            "ACCOUNT_RATIO", "INSTRUMENT_INFO", "FORMING_KLINE",
            "CLOSED_KLINE",
        )
    )
    def flush_quality() -> None:
        # Durable scoped quality audit, written only by the one native
        # PostgreSQL owner, never by network workers or REST threads.
        quality_batch: list[PublicSourceQualityEvent] = []
        for _ in range(32):
            try:
                quality_batch.append(optional_faults.get_nowait())
            except queue.Empty:
                break
        if optional_audit_overflow.is_set():
            quality_batch.append(PublicSourceQualityEvent.create(
                source_session_id=session,
                transport_epoch_id=transport_epochs.get("SPOT", session),
                product="SPOT", topic="*", quality="UNKNOWN",
                reason="PUBLIC_OPTIONAL_QUALITY_QUEUE_OVERFLOW",
                observed_at=datetime.now(UTC),
            ))
            optional_audit_overflow.clear()
        if quality_batch:
            persist_public_source_quality_events(
                connection, events=tuple(quality_batch),
                producer_release_commit=producer_release_commit,
            )
            for fault in quality_batch:
                if fault.product == "SPOT" and fault.topic == "*":
                    for symbol in symbols.get("SPOT", ()):
                        aggregate.invalidate_market(
                            bybit_instrument_id("spot", symbol)
                        )
                native._status(
                    "ACTIVE", session=session,
                    reason=(
                        "R04_OPTIONAL:" + fault.product + ":"
                        + fault.quality + ":" + fault.reason
                    )[:160],
                )

    # These fences are scoped to one instrument/data family and never
    # invalidate native trades, closed candles or the transport epoch.
    scoped_loss_after: dict[tuple[str, str], datetime] = {}
    scoped_invalidated_after: dict[tuple[str, str], datetime] = {}

    def consume_scoped_losses() -> None:
        if not isinstance(optional_pipe, _ScopedStatePipe):
            return
        for (product, topic), loss in optional_pipe.take_losses().items():
            epoch, at = loss.epoch, loss.at
            if epoch != transport_epochs.get(product):
                continue
            symbol = topic.rsplit(".", 1)[-1]
            instrument = bybit_instrument_id(product.lower(), symbol)
            dataset = "ORDERBOOK_50" if topic.startswith("orderbook.50.") else "TICKER"
            at = max(at, scoped_loss_after.get((product, topic), at))
            scoped_loss_after[(product, topic)] = at
            scoped_invalidated_after[(instrument, dataset)] = at
            aggregate.invalidate_scoped_pending(
                instrument, dataset=dataset, fields=loss.ticker_fields,
            )
            if dataset == "TICKER":
                aggregate.invalidate_ticker_fields(instrument, loss.ticker_fields)
            else:
                aggregate.invalidate_book(instrument)
            if dataset == "ORDERBOOK_50":
                book_waiting_snapshot[(product, topic)] = at
                request_book_snapshot(product, topic, received_at=at)
            note_quality(
                product=product, topic=topic, symbol=symbol, quality="UNKNOWN",
                reason="PUBLIC_SCOPED_STATE_QUEUE_OVERFLOW", epoch=epoch,
            )

    frame_index = 0
    r11_optional_frame_index = 0
    r11_original_batch: list[R11OriginalPublicFrame] = []
    r11_original_storage_blocked = False

    def flush_r11_original_batch() -> None:
        nonlocal r11_original_storage_blocked
        if not r11_original_batch:
            return
        batch = tuple(r11_original_batch)
        r11_original_batch.clear()
        if r11_original_storage_blocked:
            return
        if not r11_original_storage_headroom_ok():
            # One bounded diagnostic only. Compact current-state publication
            # continues, but raw optional replay becomes fail-closed until the
            # next source epoch; never fill the System SSD for orderbook tape.
            r11_original_storage_blocked = True
            frame = batch[0]
            note_quality(
                product=frame.product_category,
                topic=frame.source_topic,
                symbol=frame.external_symbol,
                quality="UNKNOWN",
                reason="R11_ORIGINAL_FRAME_ROOT_HEADROOM_BLOCKED",
                epoch=frame.transport_epoch_id,
            )
            return
        try:
            append_r11_original_optional_frames(connection, batch)
        except (R11OriginalFrameUnavailable, psycopg.Error):
            # Preserve the old per-frame failure boundary: no false durable
            # frame claim, and no unrelated mandatory native trade GAP.
            for frame in batch:
                note_quality(
                    product=frame.product_category,
                    topic=frame.source_topic,
                    symbol=frame.external_symbol,
                    quality="UNKNOWN",
                    reason="R11_ORIGINAL_FRAME_APPEND_UNVERIFIED",
                    epoch=frame.transport_epoch_id,
                )

    last_published_second: datetime | None = None
    repair_index = 0
    next_repair_scan_at = 0.0
    # A worker can consume its queued job before posting its result; both
    # queue.empty() values then appear true. The owner thread must retain
    # a separate causal inflight gate until that precise result is handled.
    repair_inflight = False
    demand_changed = False
    next_demand_scan = time.monotonic() + 10.0
    if publish_seconds and not closed_only:
        diagnostics = start_source_stall_diagnostics(
            root=native.STATE_ROOT, session=session, release=producer_release_commit,
            connection=connection, dsn=native.DATABASE_DSN,
            required_queue=required_pipe, optional_queue=optional_pipe,
        )
    try:
        r09_broker_owner = native._start_r09_postfill_broker(r09_mirror)
        while not done.is_set() and not source_stopping():
            diagnostic_event(diagnostics, "stage", "WRITER", "LOOP_MAINTENANCE")
            # Only the writer thread reads DB demand contracts. Network
            # workers never execute SQL, and a new topology gets a new epoch.
            if demand_reconfigure is not None and time.monotonic() >= next_demand_scan:
                next_demand_scan = time.monotonic() + 10.0
                if demand_reconfigure():
                    demand_changed = True
                    break
            # Retry a bounded topic-only snapshot request even when the
            # provider sends only deltas (which are intentionally ignored
            # until a fresh snapshot). Never wait for another decoder fault.
            for (book_product, book_topic), since in tuple(
                book_waiting_snapshot.items()
            ):
                if time.monotonic() >= book_request_after.get(
                    (book_product, book_topic), -1.0,
                ):
                    request_book_snapshot(
                        book_product, book_topic, received_at=since,
                    )
            consume_scoped_losses()
            diagnostic_event(diagnostics, "stage", "WRITER", "DEQUEUE")
            frame = _next_source_frame(required_pipe, optional_pipe)
            diagnostic_event(diagnostics, "dequeue", frame)
            diagnostic_event(diagnostics, "stage", "WRITER", "FRAME_ROUTE")
            consume_scoped_losses()
            if frame is not None and _discard_scoped_stale_frame(
                frame, scoped_loss_after=scoped_loss_after, aggregate=aggregate,
            ):
                frame = None
            if frame is None:
                product, frame_epoch, item, received = (
                    "", "", {}, datetime.now(UTC),
                )
            else:
                product, frame_epoch, item, received = frame
            if product:
                # Buffered frames from an already disconnected SPOT epoch
                # cannot populate the new transport's current read-model.
                if (
                    product == "SPOT"
                    and frame_epoch != transport_epochs.get("SPOT")
                ):
                    continue
                topic = str(item.get("topic") or "")
                if product == "LINEAR" and topic.startswith("publicTrade."):
                    symbol = topic.split(".", 1)[1]
                    # The canonical LINEAR original tape may also hold
                    # BTC/ETH observational anchor trades; actual trading
                    # consumers still request only the P90 five symbols.
                    native_scope = frozenset((*p90_symbols, *r11_anchor_symbols))
                    if symbol in native_scope:
                        frame_index += 1
                        diagnostic_event(diagnostics, "stage", "WRITER", "NATIVE_DECODE")
                        facts = native.decode_native_trades(
                            item, symbols=native_scope,
                            release=producer_release_commit,
                        )
                        diagnostic_event(diagnostics, "native_decoded", facts)
                        native._persist_frame(
                            connection, session=session,
                            frame_number=frame_index, facts=facts,
                            **({"diagnostics": diagnostics} if diagnostics is not None else {}),
                        )
                        diagnostic_event(diagnostics, "stage", "WRITER", "R09_MIRROR")
                        native._record_r09_postfill_message(
                            r09_mirror, item, received_at=received,
                        )
                key = (product, topic)
                if key in book_waiting_snapshot and (
                    received < book_waiting_snapshot[key]
                    or item.get("type") != "snapshot"
                ):
                    # Ignore only the stale book frame. Do not skip the
                    # source loop's REST/quality/compact/repair maintenance.
                    item = {}
                    topic = ""
                if topic.startswith("kline.") and product in (
                    "LINEAR", "SPOT",
                ):
                    diagnostic_event(diagnostics, "stage", "WRITER", "CLOSED_KLINE_WRITE")
                    try:
                        native._persist_closed_kline_frame(
                            connection, message=item,
                            symbols=tuple(sorted(symbols[product])),
                            intervals=(
                                intervals if product == "LINEAR"
                                else spot_intervals
                            ),
                            product=product,
                        )
                    except ClosedKlineSourceInvalid:
                        if product != "SPOT":
                            raise
                        note_quality(
                            product="SPOT", topic=topic,
                            symbol=topic.rsplit(".", 1)[-1],
                            quality="UNKNOWN",
                            reason="PUBLIC_SPOT_CLOSED_KLINE_UNVERIFIED",
                            epoch=frame_epoch,
                        )
                        continue
                # Physical required=True belongs to one specific consumer.
                # A compact/ticker/book decoder fault blocks that dataset,
                # not the already committed original LINEAR trade journal.
                scoped_topic = any(
                    feed.product == product and feed.dataset_topic == topic
                    for feed in union.websocket_topics
                )
                diagnostic_event(diagnostics, "stage", "WRITER", "COMPACT_DECODE")
                try:
                    events = (() if closed_only else decode_bybit_public_frame(
                        item, product=product,
                        allowed_symbols=symbols[product],
                        received_at=received,
                    ))
                except PublicSourceFrameInvalid as exc:
                    if not scoped_topic:
                        raise
                    instrument = bybit_instrument_id(
                        product.lower(), topic.rsplit(".", 1)[-1],
                    )
                    _invalidate_scoped_market(
                        aggregate, topic=topic, instrument_id=instrument,
                    )
                    if topic.startswith("orderbook.50."):
                        request_book_snapshot(
                            product, topic, received_at=received,
                        )
                    # A stale/malformed FORMING_KLINE can NEVER destroy an
                    # unrelated valid book, ticker or original native trade.
                    reason = _scoped_quality_reason(
                        exc, "PUBLIC_TOPIC_FRAME_UNVERIFIED",
                    )
                    note_quality(
                        product=product, topic=topic,
                        symbol=topic.rsplit(".", 1)[-1],
                        quality="UNKNOWN",
                        reason=reason,
                        epoch=frame_epoch,
                    )
                    events = ()
                # R11 raw optional events are attached to the EXISTING
                # advisory-lock-owned producer, never a new socket/service.
                # P90 LINEAR publicTrade stays in its original native tape.
                # The R11 feature is default OFF, no physical migration yet.
                if (
                    r11_original_enabled
                    and not r11_original_storage_blocked
                    and events
                    and r11_original_optional_kind(
                        product, events[0].kind,
                    )
                ):
                    r11_optional_frame_index += 1
                    try:
                        original = make_r11_original_optional_frame(
                            source_session_id=session,
                            transport_epoch_id=frame_epoch,
                            producer_release_commit=producer_release_commit,
                            product=product,
                            source_frame_number=r11_optional_frame_index,
                            message=item, facts=events,
                            received_at=received,
                        )
                        r11_original_batch.append(original)
                        if len(r11_original_batch) >= _R11_ORIGINAL_BATCH_MAX:
                            flush_r11_original_batch()
                    except R11OriginalFrameUnavailable:
                        # Explicitly degrade only the affected original
                        # optional topic. Never falsify continuity or stop
                        # unrelated mandatory LINEAR native publicTrade.
                        note_quality(
                            product=product, topic=topic,
                            symbol=events[0].symbol,
                            quality="UNKNOWN",
                            reason="R11_ORIGINAL_FRAME_APPEND_UNVERIFIED",
                            epoch=frame_epoch,
                        )
                diagnostic_event(diagnostics, "stage", "WRITER", "COMPACT_APPLY")
                for event in events:
                    if event.kind == "FORMING_KLINE":
                        if (
                            event.product, event.symbol,
                            event.payload["timeframe"],
                        ) in forming_needs:
                            persist_forming_minute_fact(
                                connection, source_session_id=session,
                                producer_release_commit=producer_release_commit,
                                fact=event, received_at=received,
                            )
                    else:
                        try:
                            compact_projection_fault = aggregate.accept(
                                event, received_at=received,
                            )
                        except (PublicSourceFrameInvalid,
                                PublicSourceSecondUnavailable) as exc:
                            if not scoped_topic:
                                raise
                            # A missed immutable second is not evidence of
                            # source-sequence or snapshot discontinuity. In
                            # particular NEVER unsubscribe a valid LINEAR book
                            # just because PostgreSQL already flushed a row.
                            if _requires_source_recovery(exc):
                                _invalidate_scoped_market(
                                    aggregate, topic=topic,
                                    instrument_id=event.instrument_id,
                                )
                                if event.kind == "BOOK":
                                    request_book_snapshot(
                                        product, topic, received_at=received,
                                    )
                            # No fabricated compact row, no silent dropped
                            # projection and no false market-source READY.
                            reason = _scoped_quality_reason(
                                exc, "PUBLIC_TOPIC_ACCUMULATOR_UNVERIFIED",
                            )
                            note_quality(
                                product=product, topic=topic,
                                symbol=event.symbol, quality="UNKNOWN",
                                reason=reason,
                                epoch=frame_epoch,
                            )
                        else:
                            if compact_projection_fault is not None:
                                # The valid BOOK delta advanced the native
                                # in-memory ladder without changing a frozen
                                # compact second; flag absent second quality.
                                note_quality(
                                    product=product, topic=topic,
                                    symbol=event.symbol, quality="UNKNOWN",
                                    reason=compact_projection_fault,
                                    epoch=frame_epoch,
                                )
                            if (
                                event.kind == "BOOK"
                                and event.frame_type == "snapshot"
                                and key in book_waiting_snapshot
                            ):
                                del book_waiting_snapshot[key]
                                note_quality(
                                    product=product, topic=topic,
                                    symbol=event.symbol, quality="RECOVERING",
                                    reason="PUBLIC_BOOK_SNAPSHOT_RESTORED",
                                    epoch=frame_epoch,
                                )
            diagnostic_event(diagnostics, "stage", "WRITER", "QUALITY_FLUSH")
            flush_quality()
            # Handle bounded REST receipts only on the one PG source writer.
            # Never insert the REST fact directly from its network worker.
            diagnostic_event(diagnostics, "stage", "WRITER", "REST_WRITE")
            for _ in range(8):
                try:
                    rest_fact = rest_pipe.get_nowait()
                except queue.Empty:
                    break
                persist_public_rest_fact(
                    connection, source_session_id=session,
                    producer_release_commit=producer_release_commit,
                    fact=rest_fact,
                )
                dataset_topic = (
                    "REST:market/account-ratio:" + rest_fact.symbol
                    if rest_fact.dataset == "ACCOUNT_RATIO"
                    else "REST:market/instruments-info:" + rest_fact.symbol
                )
                is_not_listed = rest_fact.values.get("status") == "NOT_LISTED"
                # A committed REST fact permits *scoped* causal recovery
                # evidence. RECOVERING is intentionally not global READY;
                # publication must still verify each consumer freshness TTL.
                persist_public_source_quality_events(
                    connection,
                    events=(PublicSourceQualityEvent.create(
                        source_session_id=session,
                        transport_epoch_id=session,
                        product=rest_fact.product, topic=dataset_topic,
                        symbol=rest_fact.symbol,
                        quality=("NOT_LISTED" if is_not_listed
                                 else "RECOVERING"),
                        reason=("PUBLIC_INSTRUMENT_NOT_LISTED"
                                if is_not_listed
                                else "PUBLIC_REST_FACT_COMMITTED"),
                        observed_at=rest_fact.received_at,
                    ),),
                    producer_release_commit=producer_release_commit,
                )
            # Preserve original native WS priority: only after processing
            # its frame and REST receipts can one complete gap result commit.
            if repair_windows:
                try:
                    task, batches, repair_reason = repair_results.get_nowait()
                except queue.Empty:
                    pass
                else:
                    repair_inflight = False
                    if repair_reason:
                        native._status(
                            "ACTIVE", session=session,
                            reason="CLOSED_REPAIR_BLOCKED:" + repair_reason[:120],
                        )
                    else:
                        diagnostic_event(diagnostics, "stage", "WRITER", "CLOSED_REPAIR_COMMIT")
                        try:
                            if task.window.demand is not None:
                                complete = commit_demand_pages(
                                    connection, task.window.demand,
                                    source_session_id=session,
                                    producer_release_commit=producer_release_commit,
                                    through=task.through, pages=task.pages, batches=batches,
                                    observed_at=datetime.now(UTC),
                                )
                                if not complete:
                                    next_repair_scan_at = min(
                                        next_repair_scan_at, time.monotonic() + 5.0,
                                    )
                            else:
                                commit_verified_closed_gap_pages(
                                    connection, key=task.window.key,
                                    native_symbols=p90_symbols,
                                    source_session_id=session,
                                    producer_release_commit=producer_release_commit,
                                    through=task.through,
                                    required=task.window.required,
                                    pages=task.pages, batches=batches,
                                    observed_at=datetime.now(UTC),
                                )
                        except (ClosedGapRepairUnavailable, RuntimeError) as exc:
                            # Not a false green history claim, and never a
                            # global trading/MarketSource shutdown for a
                            # scoped closed-bar source-quality fault.
                            native._status(
                                "ACTIVE", session=session,
                                reason=(
                                    "CLOSED_REPAIR_BLOCKED:"
                                    + str(exc)[:120]
                                ),
                            )
            # Schedule at most one PG-only gap plan per loop iteration.
            # Upstream REST is always asynchronous and finite.
            if (
                repair_windows
                and time.monotonic() >= next_repair_scan_at
                and not repair_inflight
                and repair_jobs.empty() and repair_results.empty()
            ):
                window = repair_windows[repair_index]
                repair_index += 1
                if repair_index == len(repair_windows):
                    repair_index = 0
                    next_repair_scan_at = (
                        time.monotonic() + _REPAIR_RESCAN_SECONDS
                    )
                current_utc = datetime.now(UTC)
                through = _last_settled_close(
                    current_utc, window.key.timeframe,
                )
                diagnostic_event(diagnostics, "stage", "WRITER", "CLOSED_REPAIR_PLAN")
                try:
                    pages = (
                        missing_pages(connection, window.demand, through)[:_REPAIR_PAGES_PER_WINDOW]
                        if window.demand is not None
                        else plan_missing_closed_pages(
                            connection, key=window.key, native_symbols=p90_symbols,
                            through=through, required=window.required, observed_at=current_utc,
                        )
                    )
                    if len(pages) > _REPAIR_PAGES_PER_WINDOW:
                        raise ClosedGapRepairUnavailable(
                            "CLOSED_REPAIR_PAGE_BUDGET_EXCEEDED"
                        )
                    if pages:
                        repair_jobs.put_nowait(
                            _ClosedRepairTask(window, through, pages)
                        )
                        repair_inflight = True
                except (ClosedGapRepairUnavailable, queue.Full) as exc:
                    native._status(
                        "ACTIVE", session=session,
                        reason="CLOSED_REPAIR_BLOCKED:" + str(exc)[:120],
                    )
            # Commit only completed seconds and their source provenance.
            consume_scoped_losses()
            diagnostic_event(diagnostics, "stage", "WRITER", "COMPACT_BUILD")
            current = datetime.now(UTC)
            ready = aggregate.ready_seconds(before=current)
            if ready:
                diagnostic_event(diagnostics, "stage", "WRITER", "COMPACT_WRITE")
                persist_compact_source_seconds(
                    connection, rows=ready,
                    producer_release_commit=producer_release_commit,
                )
                aggregate.mark_committed(ready)
            consume_scoped_losses()
            try:
                if publish_seconds:
                    # A single immutable publication per UTC second; not a
                    # redundant DB scan/ON CONFLICT every 100ms of idle polling.
                    current_second = current.replace(microsecond=0)
                else:
                    continue
                if current_second != last_published_second:
                    diagnostic_event(diagnostics, "stage", "WRITER", "OPTIONAL_ORIGINAL_FLUSH")
                if current_second != last_published_second:
                    # Durable original optional rows must never trail the
                    # immutable publication that pins their exact refs.
                    flush_r11_original_batch()
                    publish_market_source_second(
                        connection, source_session_id=session,
                        producer_release_commit=producer_release_commit,
                        symbols=tuple((*p90_symbols, *r11_anchor_symbols)),
                        timeframes=intervals or ("1", "5", "15"),
                        public_requirements=public_requirements,
                        original_optional_transport_epochs=(
                            dict(transport_epochs) if r11_original_enabled
                            else None
                        ),
                        observed_at=current,
                        **({"diagnostics": diagnostics} if diagnostics is not None else {}),
                        **({"scoped_invalidated_after": scoped_invalidated_after}
                           if scoped_invalidated_after else {}),
                        **({
                            "publication_commit_guard": optional_pipe.publication_commit_guard,
                            "publication_committed": optional_pipe.confirm_publication,
                        } if isinstance(optional_pipe, _ScopedStatePipe) else {}),
                    )
                    last_published_second = current_second
            except _ScopedPublicationRetry:
                diagnostic_event(diagnostics, "publication_candidate", None)
                # No publication committed, no native GAP, no advancing
                # the one-per-second marker. Apply scoped loss and retry
                # on the next normal writer iteration (native stays first).
                consume_scoped_losses()
                continue
        diagnostic_event(diagnostics, "stage", "WRITER", "TERMINAL_CLEANUP")
        # A clean owner stop must durably flush frames already accepted by
        # the source loop before the epoch is closed.
        flush_r11_original_batch()
        # Drain source-quality events before the native epoch turns GAP.
        # A clean owner stop cannot erase the final optional failure.
        flush_quality()
        if failures:
            raise PublicSourceSecondUnavailable(
                "PUBLIC_FEED_TRANSPORT_FAILED:" + ",".join(failures[:2])
            )
        native._session_gap(
            connection, session,
            "DB_DEMAND_RECONFIGURATION" if demand_changed else "OWNER_CONTROLLED_STOP",
        )
        native._status("RECONNECTING" if demand_changed else "STOPPED", session=session)
    except Exception as exc:
        gap_reason = type(exc).__name__
        if failures and failures[0] in {
            "PUBLIC_LINEAR_TRANSPORT_FATAL_" + code for code in _SCOPED_TIMEOUT_CODES
        }:
            gap_reason = failures[0]
        native._session_gap(connection, session, gap_reason)
        native._status(
            "RECONNECTING", session=session, reason=type(exc).__name__,
        )
        if _recoverable_required_linear_transport_gap(exc):
            # The GAP is committed before this typed handoff. The single
            # native main() advisory-lock owner already retries this exact
            # exception class without changing producer ABI, trading/arm,
            # provider seq, original refs or source-session identity.
            raise native.NativeSourceInputUnverified(
                "NATIVE_SOURCE_REQUIRED_LINEAR_RECONNECT_AFTER_GAP"
            ) from exc
        raise
    finally:
        done.set()
        writer_finished.set()
        diagnostic_event(diagnostics, "finish")
        native._stop_r09_postfill_broker(
            r09_mirror, r09_broker_owner,
        )
        for s in sock.values():
            s.close()
        for worker in workers:
            worker.join(timeout=2)

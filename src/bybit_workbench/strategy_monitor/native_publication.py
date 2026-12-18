"""Bounded original-trade delta between immutable MarketSource publications.

No strategy parameters, coin allowlist, network calls or source writer.
A delta is evidence of published order, not evidence of uninterrupted transport.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from bybit_workbench.universal_entry.fingerprint import fingerprint

from .engine import InputUnavailable, ScopeKey
from .postgres import Connection


def _time(value: object) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise InputUnavailable("NATIVE_TIME_INVALID") from exc
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise InputUnavailable("NATIVE_TIME_INVALID")
    return value


def _decimal(value: object) -> Decimal:
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise InputUnavailable("NATIVE_NUMBER_INVALID") from exc
    if not result.is_finite() or result <= 0:
        raise InputUnavailable("NATIVE_NUMBER_INVALID")
    return result


@dataclass(frozen=True, slots=True)
class NativeMark:
    frame: int
    index: int
    sequence: int
    exec_id: str
    event_at: datetime
    accepted_at: datetime

    @property
    def position(self) -> tuple[int, int]:
        return self.frame, self.index


@dataclass(frozen=True, slots=True)
class NativePublication:
    publication_id: int
    source_session_id: str
    producer_commit: str
    as_of: datetime
    published_at: datetime
    mark: NativeMark


@dataclass(frozen=True, slots=True)
class NativeTrade:
    mark: NativeMark
    event_id: str
    price: Decimal
    quantity: Decimal
    taker_side: str


def _mark(refs: object, key: ScopeKey) -> NativeMark:
    ref = refs.get(key.symbol) if isinstance(refs, dict) else None
    if not isinstance(ref, dict) or ref.get("instrument_id") != key.instrument_id:
        raise InputUnavailable("NATIVE_MARK_IDENTITY_MISSING")
    frame, index, seq, exec_id = (
        ref.get("frame_number"), ref.get("frame_index"), ref.get("exchange_sequence"),
        ref.get("exec_id"),
    )
    if (
        type(frame) is not int or frame <= 0 or type(index) is not int or index < 0
        or type(seq) is not int or seq < 0 or not isinstance(exec_id, str) or not exec_id
    ):
        raise InputUnavailable("NATIVE_MARK_INVALID")
    return NativeMark(frame, index, seq, exec_id, _time(ref.get("event_at")),
                      _time(ref.get("accepted_at")))


def decode_publication(
    row: tuple[object, ...], key: ScopeKey, accepted_commits: frozenset[str],
) -> NativePublication:
    """Decode exact source-pinned immutable publication reader row."""
    pid, source, session, commit, as_of, published, refs, status = row
    if (
        type(pid) is not int or pid <= 0 or source != key.source_id
        or not isinstance(session, str) or not session
        or not isinstance(commit, str) or commit not in accepted_commits
        or status != "WATERMARKS_ONLY"
    ):
        raise InputUnavailable("NATIVE_PUBLICATION_IDENTITY_INVALID")
    at, committed_at = _time(as_of), _time(published)
    mark = _mark(refs, key)
    if (
        at > committed_at or mark.event_at >= at + timedelta(seconds=1)
        or mark.accepted_at > committed_at
        or mark.accepted_at < mark.event_at - timedelta(seconds=2)
    ):
        raise InputUnavailable("NATIVE_PUBLICATION_TIME_INVALID")
    return NativePublication(pid, session, commit, at, committed_at, mark)


def _matches_cursor(event: NativeMark, cursor: NativeMark) -> bool:
    # _persist_frame writes ordered event then advances source cursor with a
    # separate clock_timestamp(). The latter cannot precede the former.
    return (
        (event.position, event.sequence, event.exec_id, event.event_at)
        == (cursor.position, cursor.sequence, cursor.exec_id, cursor.event_at)
        and event.accepted_at <= cursor.accepted_at
    )


def read_native_delta(
    connection: Connection, key: ScopeKey, *, before: NativePublication,
    after: NativePublication, max_events: int = 512,
) -> tuple[NativeTrade, ...]:
    """Read exactly one publication delta inside caller's read-only snapshot.

    Explicit lower mark REQUIRED; no inferred startup seed or new-epoch
    stitching. A too-large window is an unavailable input, never truncated.
    """
    if (
        type(max_events) is not int or not 1 <= max_events <= 4096
        or before.publication_id >= after.publication_id
        or before.as_of >= after.as_of
        or before.source_session_id != after.source_session_id
        or before.producer_commit != after.producer_commit
        or before.mark.position > after.mark.position
    ):
        raise InputUnavailable("NATIVE_DELTA_BOUNDARY_INVALID")
    if (
        connection.execute("SHOW transaction_isolation").fetchone() != ("repeatable read",)
        or connection.execute("SHOW transaction_read_only").fetchone() != ("on",)
    ):
        raise InputUnavailable("NATIVE_ATOMIC_SNAPSHOT_REQUIRED")
    # Verify the original source boundary, not a caller-fabricated positional
    # watermark. A left join exposes missing original journal rows.
    rows = connection.execute("""
        SELECT e.frame_number,e.frame_index,e.exchange_sequence,e.exec_id,
               e.event_at,e.accepted_at,n.event_at,n.price,n.quantity,n.taker_side,
               n.source_transport,n.producer_release_commit
        FROM analytics.native_public_trade_source_events e
        LEFT JOIN analytics.native_public_trade_events n
          ON n.market_source_id=e.market_source_id AND n.instrument_id=e.instrument_id
         AND n.exchange_sequence=e.exchange_sequence AND n.exec_id=e.exec_id
        WHERE e.source_session_id=%s AND e.market_source_id=%s
          AND e.instrument_id=%s AND e.external_symbol=%s
          AND (e.frame_number,e.frame_index)>=(%s,%s)
          AND (e.frame_number,e.frame_index)<=(%s,%s)
        ORDER BY e.frame_number,e.frame_index LIMIT %s
    """, (after.source_session_id, key.source_id, key.instrument_id, key.symbol,
          *before.mark.position, *after.mark.position, max_events+2)).fetchall()
    if not rows or len(rows) > max_events+1:
        raise InputUnavailable("NATIVE_DELTA_WINDOW_UNAVAILABLE")
    out: list[NativeTrade] = []
    previous: NativeMark | None = None
    ids: set[str] = set()
    for row in rows:
        frame, index, seq, exec_id, event, accepted, journal, price, qty, side, mode, commit = row
        if (
            type(frame) is not int or frame <= 0 or type(index) is not int or index < 0
            or type(seq) is not int or seq < 0 or not isinstance(exec_id, str) or not exec_id
            or side not in ("Buy", "Sell") or mode != "BYBIT_WS_PUBLIC_TRADE"
            or commit != after.producer_commit
        ):
            raise InputUnavailable("NATIVE_ORIGINAL_IDENTITY_INVALID")
        mark = NativeMark(frame, index, seq, exec_id, _time(event), _time(accepted))
        if (
            mark.event_at != _time(journal) or mark.accepted_at > after.published_at
            or mark.accepted_at < mark.event_at - timedelta(seconds=2)
            or mark.event_at >= after.as_of + timedelta(seconds=1)
            or (previous is not None and (
                mark.position <= previous.position or mark.sequence < previous.sequence
                or mark.event_at < previous.event_at
            ))
            or exec_id in ids
        ):
            raise InputUnavailable("NATIVE_ORIGINAL_ORDER_INVALID")
        if previous is None and not _matches_cursor(mark, before.mark):
            raise InputUnavailable("NATIVE_LOWER_MARK_MISMATCH")
        trade = NativeTrade(
            mark, fingerprint({"source_id": key.source_id, "instrument_id": key.instrument_id,
                               "sequence": seq, "exec_id": exec_id}),
            _decimal(price), _decimal(qty), str(side),
        )
        if previous is not None:
            out.append(trade)
        previous = mark
        ids.add(exec_id)
    if previous is None or not _matches_cursor(previous, after.mark):
        raise InputUnavailable("NATIVE_UPPER_MARK_MISMATCH")
    return tuple(out)


def load_native_delta(
    connection: Connection, key: ScopeKey, *, publication_id: int,
    accepted_commits: frozenset[str], max_events: int = 512,
) -> tuple[NativePublication, tuple[NativeTrade, ...]]:
    """Read an immutable publication pair and its exact original event suffix.

    The outer monitor must additionally establish live source continuity and
    a valid algorithm seed before passing these events to compute.
    """
    if not connection.autocommit or type(publication_id) is not int or publication_id <= 0:
        raise InputUnavailable("NATIVE_PUBLICATION_READ_CONTRACT_INVALID")
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        rows = connection.execute("""
            SELECT publication_id,market_source_id,source_session_id,producer_release_commit,
                   as_of_second,published_at,native_watermarks,publication_status
            FROM analytics.market_publications
            WHERE market_source_id=%s AND publication_id<=%s
            ORDER BY publication_id DESC LIMIT 2
        """, (key.source_id, publication_id)).fetchall()
        if len(rows) != 2 or rows[0][0] != publication_id:
            raise InputUnavailable("NATIVE_PUBLICATION_PAIR_MISSING")
        after, before = (decode_publication(row, key, accepted_commits) for row in rows)
        return after, read_native_delta(
            connection, key, before=before, after=after, max_events=max_events,
        )

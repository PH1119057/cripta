"""Read-only causal adapter for confirmed-candle anchored strategies.

Original native trade event anchors are deliberately unsupported here: one
publication can contain many trades and must never be reduced to one sample.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from bybit_workbench.universal_entry.contracts import FrozenPolicy
from bybit_workbench.universal_entry.fingerprint import fingerprint

from .demands import DataDemand
from .engine import Checkpoint, InputFact, InputUnavailable, MarketFrame, Scope
from .postgres import Connection

_GRAINS = {"1m": "1", "5m": "5", "15m": "15", "60m": "60"}


def _utc(value: object) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise InputUnavailable("CLOSED_FRAME_TIME_INVALID") from exc
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise InputUnavailable("CLOSED_FRAME_TIME_INVALID")
    return value


def _ref(refs: object, demand: DataDemand) -> datetime:
    if not isinstance(refs, dict):
        raise InputUnavailable("CLOSED_FRAME_REFERENCE_MISSING")
    instrument = refs.get(demand.instrument_id)
    tf = _GRAINS[demand.grain]
    value = instrument.get(tf) if isinstance(instrument, dict) else None
    if not isinstance(value, dict) or (
        value.get("market_source_id"), value.get("instrument_id"),
        value.get("external_symbol"), value.get("timeframe"),
    ) != (demand.source_id, demand.instrument_id, demand.symbol, tf):
        raise InputUnavailable("CLOSED_FRAME_REFERENCE_IDENTITY_INVALID")
    return _utc(value.get("closed_at"))


def _fact(
    connection: Connection, demand: DataDemand, refs: object,
    event_at: datetime, published_at: datetime,
) -> InputFact:
    if (
        demand.data_type_id != "closed_candle.v1" or demand.grain not in _GRAINS
        or demand.causal_anchor != "closed_event"
        or demand.provenance not in ("original", "confirmed_effective")
        or not 0 <= demand.history_units <= 10000
    ):
        raise InputUnavailable("CLOSED_FRAME_DEMAND_UNSUPPORTED")
    through = _ref(refs, demand)
    if through > event_at or event_at - through > timedelta(seconds=demand.freshness_seconds):
        raise InputUnavailable("CLOSED_FRAME_FUTURE_OR_STALE")
    count = max(1, demand.history_units)
    tf = _GRAINS[demand.grain]
    step = timedelta(minutes=int(tf))
    if through.microsecond or int(through.timestamp()) % int(step.total_seconds()):
        raise InputUnavailable("CLOSED_FRAME_BOUNDARY_INVALID")
    first = through - step * (count - 1)
    # Only bytes available when this immutable publication was committed.
    # A later correction or late history ingestion must not alter past replay.
    rows = connection.execute("""
        SELECT c.opened_at,c.closed_at,c.open,c.high,c.low,c.close,c.volume,
               c.source_transport,r.correction_id,
               r.open,r.high,r.low,r.close,r.volume
        FROM analytics.closed_candles c
        LEFT JOIN analytics.closed_candle_corrections r
          ON (r.market_source_id,r.instrument_id,r.timeframe,r.closed_at)=
             (c.market_source_id,c.instrument_id,c.timeframe,c.closed_at)
         AND r.created_at<=%s
        WHERE c.market_source_id=%s AND c.instrument_id=%s AND c.timeframe=%s
          AND c.external_symbol=%s AND c.closed_at BETWEEN %s AND %s
          AND c.created_at<=%s AND c.observed_at<=%s
        ORDER BY c.closed_at
    """, (published_at, demand.source_id, demand.instrument_id, tf, demand.symbol,
          first, through, published_at, published_at)).fetchall()
    if len(rows) != count:
        raise InputUnavailable("CLOSED_FRAME_HISTORY_INCOMPLETE")
    bars: list[dict[str, object]] = []
    for index, row in enumerate(rows):
        closed = _utc(row[1])
        opened = _utc(row[0])
        if (
            closed != first + index * step or opened + step != closed
            or row[7] not in ("BYBIT_WS_KLINE", "BYBIT_REST_KLINE")
            or (demand.provenance == "original" and row[8] is not None)
        ):
            raise InputUnavailable("CLOSED_FRAME_HISTORY_GAP_OR_PROVENANCE")
        values = row[9:14] if row[8] is not None else row[2:7]
        bars.append({
            "opened_at": opened.isoformat(), "closed_at": closed.isoformat(),
            "open": str(values[0]), "high": str(values[1]), "low": str(values[2]),
            "close": str(values[3]), "volume": str(values[4]),
            "transport": str(row[7]), "correction_id": row[8],
        })
    return InputFact(demand, through, count, True, FrozenPolicy.from_mapping({"bars": bars}))


class ClosedFrameReader:
    """An internal monitor port using PostgreSQL only and reviewed producer identities."""

    def __init__(
        self, connection: Connection, accepted_commits: frozenset[str],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not connection.autocommit or not accepted_commits:
            raise InputUnavailable("CLOSED_FRAME_READER_CONTRACT_INVALID")
        self.connection = connection
        self.accepted_commits = accepted_commits
        self.clock = clock

    def __call__(self, scope: Scope, previous: Checkpoint | None) -> MarketFrame:
        if scope.anchor_data_type_id != "closed_candle.v1" or scope.anchor_grain not in _GRAINS:
            raise InputUnavailable("NATIVE_OR_OTHER_ANCHOR_READER_NOT_IMPLEMENTED")
        anchors = [d for d in scope.demands if (
            d.source_id == scope.key.source_id and d.instrument_id == scope.key.instrument_id
            and d.data_type_id == scope.anchor_data_type_id and d.grain == scope.anchor_grain
        )]
        if len(anchors) != 1 or any(d.source_id != scope.key.source_id for d in scope.demands):
            raise InputUnavailable("CLOSED_FRAME_ANCHOR_AMBIGUOUS")
        anchor = anchors[0]
        with self.connection.transaction():
            self.connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            active = self.connection.execute("""
                SELECT source_session_id,producer_release_commit
                FROM analytics.native_public_trade_source_sessions
                WHERE market_source_id=%s AND state='ACTIVE' LIMIT 2
            """, (scope.key.source_id,)).fetchall()
            if len(active) != 1 or str(active[0][1]) not in self.accepted_commits:
                raise InputUnavailable("CLOSED_FRAME_SOURCE_NOT_PROVEN")
            tf = _GRAINS[anchor.grain]
            latest = self.connection.execute("""
                SELECT publication_id,as_of_second,published_at,closed_instrument_refs,
                       producer_release_commit FROM analytics.market_publications
                WHERE market_source_id=%s AND source_session_id=%s
                ORDER BY publication_id DESC LIMIT 1
            """, (scope.key.source_id, active[0][0])).fetchone()
            now = _utc(self.clock())
            if (
                latest is None or str(latest[4]) not in self.accepted_commits
                or not timedelta(0) <= now - _utc(latest[1]) <= timedelta(
                    seconds=min(d.freshness_seconds for d in scope.demands),
                )
            ):
                raise InputUnavailable("CLOSED_FRAME_SOURCE_PUBLICATION_STALE")
            row: tuple[object, ...] | None
            if previous is None:
                row = latest
            else:
                row = self.connection.execute("""
                    SELECT publication_id,as_of_second,published_at,closed_instrument_refs,
                           producer_release_commit FROM analytics.market_publications
                    WHERE market_source_id=%s AND publication_id>%s
                      AND (closed_instrument_refs->%s::text->%s::text->>'closed_at')::timestamptz>%s
                    ORDER BY (closed_instrument_refs->%s::text->%s::text
                              ->>'closed_at')::timestamptz, publication_id DESC LIMIT 1
                """, (scope.key.source_id, previous.publication_id, anchor.instrument_id,
                      tf, previous.event_at, anchor.instrument_id, tf)).fetchone()
                if row is None:
                    # Nothing new: reproduce the exact prior frame from immutable bytes.
                    row = self.connection.execute("""
                        SELECT publication_id,as_of_second,published_at,closed_instrument_refs,
                               producer_release_commit FROM analytics.market_publications
                        WHERE market_source_id=%s AND publication_id=%s
                    """, (scope.key.source_id, previous.publication_id)).fetchone()
            if row is None or str(row[4]) not in self.accepted_commits:
                raise InputUnavailable("CLOSED_FRAME_PUBLICATION_NOT_PROVEN")
            publication_id = int(str(row[0]))
            as_of, published = _utc(row[1]), _utc(row[2])
            event_at = _ref(row[3], anchor)
            if event_at > as_of or as_of > published:
                raise InputUnavailable("CLOSED_FRAME_PUBLICATION_TIME_INVALID")
            replay = previous is not None and publication_id == previous.publication_id
            predecessor = (
                None if previous is None else
                previous.previous_publication_id if replay else previous.publication_id
            )
            if (
                previous and not replay
                and event_at != previous.event_at + timedelta(minutes=int(tf))
            ):
                raise InputUnavailable("CLOSED_FRAME_ANCHOR_GAP")
            facts = tuple(_fact(self.connection, d, row[3], event_at, published)
                          for d in scope.demands)
            return MarketFrame(
                scope.key.source_id, scope.key.instrument_id, publication_id, predecessor,
                fingerprint({"key": (anchor.source_id, anchor.instrument_id, tf),
                             "closed_at": event_at}), event_at,
                predecessor is None, facts,
            )

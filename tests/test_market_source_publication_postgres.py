"""R03/R05: real PostgreSQL 16 producer publication on a DISPOSABLE DB only.

No test may point to production; all writes must be confined to exactly
cripta_integration and have no Exchange/Strategy/Entry/Exit mutation.
"""
from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest

from bybit_workbench.market_data.market_publication import (
    MarketPublicationUnavailable,
    publish_market_source_second,
)
from bybit_workbench.market_data.native_public_trade_journal import (
    NativeTradeEvidence,
)
from bybit_workbench.market_data.public_source_event_codec import decode_bybit_public_frame
from bybit_workbench.market_data.public_source_second_store import (
    PublicSecondAccumulator,
    persist_compact_source_seconds,
)
from bybit_workbench.market_data.source_required_feed_manifest import RequiredPublicFeed
from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID, bybit_instrument_id
from operations.monitoring import native_public_trade_source as source
from operations.monitoring.public_market_source_union_capture import (
    _ScopedPublicationRetry,
    _ScopedStatePipe,
)

DSN = os.environ.get("CRIPTA_TRADE_LIFECYCLE_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="disposable PostgreSQL only")
RELEASE = "a" * 40
START = 1794221700000
END = START + 300000 - 1
OBSERVED = datetime(2026, 11, 9, 11, 0, 1, tzinfo=UTC)


def _db() -> psycopg.Connection:
    if not DSN:
        pytest.skip("not disposable")
    conn = psycopg.connect(DSN, autocommit=True)
    if conn.execute("SELECT current_database()").fetchone() != (
        "cripta_integration",
    ):
        conn.close()
        pytest.skip("live database is forbidden")
    return conn


@pytest.mark.parametrize("legacy", [False, True])
def test_one_producer_publishes_exact_source_reference_not_second_tape(
    monkeypatch: pytest.MonkeyPatch, legacy: bool,
) -> None:
    from test_component_registry_remaining_endpoints import legacy_market_module

    publisher = publish_market_source_second
    if legacy:
        module = legacy_market_module(monkeypatch, "market_publication")
        publisher = module.publish_market_source_second
    monkeypatch.setattr(source, "RELEASE", RELEASE)
    session = uuid4().hex
    evidence = NativeTradeEvidence(
        market_source_id="ms-bybit-mainnet-public-v1",
        instrument_id="inst-bybit-linear-ltcusdt",
        external_symbol="LTCUSDT",
        exchange_sequence=123456,
        exec_id="publication-ci-" + uuid4().hex,
        event_at=datetime(2026, 11, 9, 10, 59, tzinfo=UTC),
        price=Decimal("55.5"), quantity=Decimal("0.10"),
        taker_side="Buy", source_transport="BYBIT_WS_PUBLIC_TRADE",
        producer_release_commit=RELEASE,
    )
    kline = {
        "topic": "kline.5.LTCUSDT", "type": "snapshot",
        "ts": START + 300000 + 300,
        "data": [{
            "start": START, "end": END, "interval": "5",
            "open": "55.0", "high": "56.0",
            "low": "54.0", "close": "55.5",
            "volume": "150.0", "confirm": True,
        }],
    }

    with _db() as conn:
        # Disposable test bootstrap intentionally does not register every
        # instrument: source/candle validation requires exact registry ID.
        conn.execute(
            """INSERT INTO identity.instruments
                 (instrument_id,venue_id,product_category,external_symbol)
               VALUES ('inst-bybit-linear-ltcusdt','venue-bybit',
                       'LINEAR','LTCUSDT')
               ON CONFLICT (instrument_id) DO NOTHING"""
        )
        source._session_start(conn, session)
        source._persist_frame(
            conn, session=session, frame_number=1, facts=(evidence,),
        )
        # This is the SAME source process and the SAME canonical closed-bar
        # table that Entry/Exit will later read. No per-consumer kline stream.
        source._persist_closed_kline_frame(
            conn, message=kline, symbols=("LTCUSDT",),
            intervals=("5",),
        )

        # The immutable publication clock must be AFTER the actual PG commit;
        # the historical closed bar is permitted but a future accepted cursor
        # is correctly forbidden, even in disposable integration tests.
        publish_at = datetime.now(UTC)
        publication = publisher(
            conn, source_session_id=session,
            producer_release_commit=RELEASE,
            symbols=("LTCUSDT",), timeframes=("5",),
            observed_at=publish_at,
        )
        assert isinstance(publication, int)
        assert publisher(
            conn, source_session_id=session,
            producer_release_commit=RELEASE,
            symbols=("LTCUSDT",), timeframes=("5",),
            observed_at=publish_at,
        ) is None

        row = conn.execute(
            """SELECT source_session_id,as_of_second,native_watermarks,
                      closed_candle_watermarks,field_coverage,publication_status
               FROM analytics.market_publications
               WHERE publication_id=%s""", (publication,),
        ).fetchone()
        assert row is not None
        assert row[0] == session and row[1] == publish_at.replace(microsecond=0)
        assert row[2]["LTCUSDT"]["exec_id"] == evidence.exec_id
        assert row[2]["LTCUSDT"]["exchange_sequence"] == 123456
        assert row[3]["LTCUSDT"]["5"] == "2026-11-09T11:00:00+00:00"
        assert row[4]["LTCUSDT"]["native"] == "PRESENT_IN_SOURCE_EPOCH"
        assert row[5] == "WATERMARKS_ONLY"
        assert conn.execute(
            """SELECT count(*) FROM analytics.market_publications
               WHERE market_source_id='ms-bybit-mainnet-public-v1'
                 AND source_session_id=%s""", (session,),
        ).fetchone() == (1,)
        assert conn.execute(
            """SELECT count(*) FROM analytics.native_public_trade_source_events
               WHERE source_session_id=%s""", (session,),
        ).fetchone() == (1,)
        assert conn.execute(
            """SELECT close FROM analytics.closed_candles_effective
               WHERE market_source_id='ms-bybit-mainnet-public-v1'
                 AND external_symbol='LTCUSDT' AND timeframe='5'
                 AND closed_at='2026-11-09T11:00:00Z'""",
        ).fetchone()[0] == Decimal("55.5")


def test_pg16_same_second_native_cursor_and_true_future_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(source, "RELEASE", RELEASE)
    session = uuid4().hex
    with _db() as conn:
        assert conn.info.server_version // 10000 == 16
        conn.execute(
            """INSERT INTO identity.instruments
                 (instrument_id,venue_id,product_category,external_symbol)
               VALUES ('inst-bybit-linear-ltcusdt','venue-bybit',
                       'LINEAR','LTCUSDT')
               ON CONFLICT (instrument_id) DO NOTHING"""
        )
        source._session_start(conn, session)
        # A deterministic sub-second fixture, not production evidence.
        second = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=1)
        event_at = second + timedelta(microseconds=430000)
        evidence = NativeTradeEvidence(
            market_source_id=BYBIT_PUBLIC_MARKET_SOURCE_ID,
            instrument_id=bybit_instrument_id("linear", "LTCUSDT"),
            external_symbol="LTCUSDT", exchange_sequence=123457,
            exec_id="publication-microsecond-ci-" + uuid4().hex,
            event_at=event_at, price=Decimal("55.5"), quantity=Decimal("0.10"),
            taker_side="Buy", source_transport="BYBIT_WS_PUBLIC_TRADE",
            producer_release_commit=RELEASE,
        )
        source._persist_frame(conn, session=session, frame_number=1, facts=(evidence,))
        args = dict(
            source_session_id=session, producer_release_commit=RELEASE,
            symbols=("LTCUSDT",), timeframes=("5",),
        )
        for wrong_clock in (second, event_at - timedelta(microseconds=1)):
            with pytest.raises(MarketPublicationUnavailable,
                               match="MARKET_PUBLICATION_FUTURE_NATIVE_CURSOR"):
                publish_market_source_second(conn, observed_at=wrong_clock, **args)
            assert conn.execute(
                "SELECT count(*) FROM analytics.market_publications "
                "WHERE source_session_id=%s", (session,),
            ).fetchone() == (0,)
        observed_at = second + timedelta(microseconds=710000)
        pid = publish_market_source_second(conn, observed_at=observed_at, **args)
        assert isinstance(pid, int)
        row = conn.execute(
            "SELECT as_of_second,native_watermarks FROM analytics.market_publications "
            "WHERE publication_id=%s", (pid,),
        ).fetchone()
        assert row is not None and row[0] == second
        assert row[1]["LTCUSDT"]["event_at"] == event_at.isoformat()
        assert row[1]["LTCUSDT"]["exec_id"] == evidence.exec_id
        assert row[1]["LTCUSDT"]["exchange_sequence"] == evidence.exchange_sequence
        assert publish_market_source_second(conn, observed_at=observed_at, **args) is None


def test_pg16_bounded_latest_candle_lookup_preserves_physical_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compare both real publication queries to the old complete-history oracle."""
    monkeypatch.setattr(source, "RELEASE", RELEASE)
    session = uuid4().hex
    boundary = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
    symbols = ("APTUSDT", "LTCUSDT")
    timeframes = ("5", "15")
    instruments = tuple(
        (product, symbol, bybit_instrument_id(product.lower(), symbol))
        for product, symbol in (("LINEAR", "APTUSDT"), ("LINEAR", "LTCUSDT"),
                                ("SPOT", "LTCUSDT"))
    )
    needs = tuple(
        RequiredPublicFeed(
            "POSITION", BYBIT_PUBLIC_MARKET_SOURCE_ID, inst, product, symbol,
            "CLOSED_KLINE", 3600, timeframe=tf, lookback_bars=30,
        )
        for product, symbol, inst in instruments for tf in timeframes
    )
    with _db() as conn:
        assert conn.info.server_version // 10000 == 16
        for product, symbol, inst in instruments:
            conn.execute(
                """INSERT INTO identity.instruments
                   (instrument_id,venue_id,product_category,external_symbol)
                   VALUES (%s,'venue-bybit',%s,%s)
                   ON CONFLICT (instrument_id) DO NOTHING""",
                (inst, product, symbol),
            )
            for tf in timeframes:
                # Older, exact-boundary and future-relative-to-boundary rows.
                for offset in (-2, -1, 0, 1):
                    closed = boundary + timedelta(minutes=int(tf) * offset)
                    conn.execute(
                        """INSERT INTO analytics.closed_candles
                           (market_source_id,venue_id,instrument_id,external_symbol,
                            product_category,timeframe,opened_at,closed_at,
                            open,high,low,close,volume,source_transport,
                            producer_release_commit,observed_at)
                           VALUES (%s,'venue-bybit',%s,%s,%s,%s,%s,%s,
                                   100,101,99,100,1,'BYBIT_WS_KLINE',%s,%s)
                           ON CONFLICT DO NOTHING""",
                        (BYBIT_PUBLIC_MARKET_SOURCE_ID, inst, symbol, product,
                         tf, closed-timedelta(minutes=int(tf)), closed,
                         RELEASE, closed+timedelta(seconds=1)),
                    )
        conn.execute("SET ROLE cripta")
        source._session_start(conn, session)
        expected_linear = conn.execute(
            """SELECT DISTINCT ON (instrument_id,timeframe)
                      external_symbol,timeframe,closed_at
                 FROM analytics.closed_candles_effective
                WHERE market_source_id=%s AND product_category='LINEAR'
                  AND external_symbol=ANY(%s) AND timeframe=ANY(%s)
                  AND closed_at<=%s
                ORDER BY instrument_id,timeframe,closed_at DESC""",
            (BYBIT_PUBLIC_MARKET_SOURCE_ID, list(symbols), list(timeframes), boundary),
        ).fetchall()
        expected_all = conn.execute(
            """SELECT DISTINCT ON (instrument_id,timeframe)
                      instrument_id,product_category,external_symbol,timeframe,closed_at
                 FROM analytics.closed_candles_effective
                WHERE market_source_id=%s AND instrument_id=ANY(%s)
                  AND timeframe=ANY(%s) AND closed_at<=%s
                ORDER BY instrument_id,timeframe,closed_at DESC""",
            (BYBIT_PUBLIC_MARKET_SOURCE_ID, [x[2] for x in instruments],
             list(timeframes), boundary),
        ).fetchall()
        pid = publish_market_source_second(
            conn, source_session_id=session, producer_release_commit=RELEASE,
            symbols=symbols, timeframes=timeframes, public_requirements=needs,
            observed_at=boundary,
        )
        row = conn.execute(
            """SELECT closed_candle_watermarks,closed_instrument_refs,
                      closed_instrument_coverage
                 FROM analytics.market_publications WHERE publication_id=%s""",
            (pid,),
        ).fetchone()
        assert row is not None
        linear, refs, quality = row
        assert len(expected_linear) == 4 and len(expected_all) == 6
        assert {(sym, tf, stamp) for sym, frames in linear.items()
                for tf, stamp in frames.items()} == {
                    (sym, tf, close.isoformat()) for sym, tf, close in expected_linear
                }
        assert {(inst, r["product_category"], r["external_symbol"], tf, r["closed_at"])
                for inst, frames in refs.items() for tf, r in frames.items()} == {
                    (inst, product, sym, tf, close.isoformat())
                    for inst, product, sym, tf, close in expected_all
                }
        assert all(r["closed_at"] == boundary.isoformat()
                   for frames in refs.values() for r in frames.values())
        assert all(q["history_window"] == "NOT_VERIFIED"
                   for frames in quality.values() for q in frames.values())


def test_publication_schema_allows_read_and_insert_but_not_market_deletion() -> None:
    with _db() as conn:
        assert conn.execute(
            "SELECT has_table_privilege('cripta',"
            "'analytics.market_publications','SELECT')"
        ).fetchone() == (True,)
        assert conn.execute(
            "SELECT has_table_privilege('cripta',"
            "'analytics.market_publications','INSERT')"
        ).fetchone() == (True,)
        assert conn.execute(
            "SELECT has_table_privilege('cripta',"
            "'analytics.market_publications','DELETE')"
        ).fetchone() == (False,)
        assert conn.execute(
            "SELECT has_sequence_privilege('cripta',"
            "'analytics.market_publications_publication_id_seq','USAGE')"
        ).fetchone() == (True,)


@pytest.mark.parametrize("dataset,topic", [
    ("ORDERBOOK_50", "orderbook.50.APTUSDT"),
    ("TICKER", "tickers.APTUSDT"),
])
def test_pg16_scoped_loss_after_insert_rolls_back_before_reader_can_see_it(
    monkeypatch: pytest.MonkeyPatch, dataset: str, topic: str,
) -> None:
    """Real INSERT, concurrent loss, actual rollback, independent reader."""
    monkeypatch.setattr(source, "RELEASE", RELEASE)
    session = uuid4().hex
    at = (datetime.now(UTC) - timedelta(seconds=3)).replace(microsecond=0)
    stamp = int(at.timestamp() * 1000)
    symbols = ("APTUSDT", "LTCUSDT")
    apt = bybit_instrument_id("linear", "APTUSDT")
    ltc = bybit_instrument_id("linear", "LTCUSDT")
    aggregate = PublicSecondAccumulator(session=session)
    for symbol in symbols:
        messages = [
            {"topic": f"tickers.{symbol}", "type": "snapshot", "ts": stamp,
             "data": {"symbol": symbol, "lastPrice": "100", "bid1Price": "99",
                      "ask1Price": "101", "markPrice": "100"}},
        ]
        if symbol == "APTUSDT":
            messages.append({
                "topic": f"orderbook.50.{symbol}", "type": "snapshot", "ts": stamp,
                "data": {"s": symbol, "u": 1, "seq": 1,
                         "b": [["99", "2"]], "a": [["101", "2"]]},
            })
        for message in messages:
            for fact in decode_bybit_public_frame(
                message, product="LINEAR", allowed_symbols=frozenset(symbols),
                received_at=at,
            ):
                aggregate.accept(fact, received_at=at)
    needs = tuple(
        RequiredPublicFeed("POSITION", BYBIT_PUBLIC_MARKET_SOURCE_ID, instrument,
                           "LINEAR", symbol, field, 10)
        for instrument, symbol, field in (
            (apt, "APTUSDT", "ORDERBOOK_50"),
            (apt, "APTUSDT", "TICKER"),
            (ltc, "LTCUSDT", "TICKER"),
        )
    )
    pipe = _ScopedStatePipe(frozenset({("LINEAR", topic)}), 1)
    loss_at = datetime.now(UTC)
    first = ("LINEAR", session, {"topic": topic, "type": "snapshot"}, loss_at)
    pipe.put_nowait(first)
    evidence = NativeTradeEvidence(
        market_source_id=BYBIT_PUBLIC_MARKET_SOURCE_ID,
        instrument_id=apt, external_symbol="APTUSDT", exchange_sequence=42,
        exec_id="scoped-loss-ci-" + session, event_at=at,
        price=Decimal("100"), quantity=Decimal("1"), taker_side="Buy",
        source_transport="BYBIT_WS_PUBLIC_TRADE", producer_release_commit=RELEASE,
    )

    with _db() as writer, _db() as reader:
        for symbol in symbols:
            writer.execute(
                """INSERT INTO identity.instruments
                   (instrument_id,venue_id,product_category,external_symbol)
                   VALUES (%s,'venue-bybit','LINEAR',%s)
                   ON CONFLICT (instrument_id) DO NOTHING""",
                (bybit_instrument_id("linear", symbol), symbol),
            )
        writer.execute("SET ROLE cripta")
        reader.execute("SET ROLE cripta")
        source._session_start(writer, session)
        source._persist_frame(writer, session=session, frame_number=1, facts=(evidence,))
        initial_rows = aggregate.ready_seconds(before=at + timedelta(seconds=1))
        assert persist_compact_source_seconds(
            writer, rows=initial_rows, producer_release_commit=RELEASE,
        ) == 2
        aggregate.mark_committed(initial_rows)
        observed_at = datetime.now(UTC)
        assert not pipe.take_losses()
        errors: list[BaseException] = []
        finished = threading.Event()

        def lose() -> None:
            try:
                pipe.put_nowait(("LINEAR", session, {"topic": topic, "type": "delta"},
                                  loss_at + timedelta(milliseconds=1)))
            except BaseException as exc:
                errors.append(exc)
            finally:
                finished.set()

        def count_publications() -> int:
            row = reader.execute(
                "SELECT count(*) FROM analytics.market_publications WHERE source_session_id=%s",
                (session,),
            ).fetchone()
            assert row is not None
            return int(row[0])

        class AtInsert:
            autocommit = writer.autocommit

            @property
            def info(self):
                return writer.info

            def transaction(self):
                return writer.transaction()

            def execute(self, query, args=()):
                cursor = writer.execute(query, args)
                if "INSERT INTO analytics.market_publications" in query:
                    worker = threading.Thread(target=lose, daemon=True)
                    worker.start()
                    assert finished.wait(5)
                    worker.join(5)
                    assert not errors
                    # The real INSERT is present only in the uncommitted tx.
                    assert count_publications() == 0
                return cursor

        args = dict(
            source_session_id=session, producer_release_commit=RELEASE,
            symbols=symbols, timeframes=("5",), public_requirements=needs,
            observed_at=observed_at, publication_commit_guard=pipe.publication_commit_guard,
        )
        with pytest.raises(_ScopedPublicationRetry, match="LOSS_RACE"):
            publish_market_source_second(AtInsert(), **args)
        assert count_publications() == 0
        assert writer.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        loss = pipe.take_losses()[("LINEAR", topic)]
        pid = publish_market_source_second(
            writer, scoped_invalidated_after={(apt, dataset): loss.at}, **args,
        )
        assert pid is not None and count_publications() == 1
        row = reader.execute(
            """SELECT native_watermarks,compact_second_refs,compact_field_coverage
               FROM analytics.market_publications WHERE publication_id=%s""",
            (pid,),
        ).fetchone()
        assert row is not None
        native, refs, quality = row
        assert native["APTUSDT"]["exec_id"] == evidence.exec_id
        assert native["APTUSDT"]["exchange_sequence"] == 42
        assert dataset not in refs[apt]
        assert quality[apt][dataset]["status"] == "MISSING_OR_STALE"
        assert refs[apt]["TICKER" if dataset == "ORDERBOOK_50" else "ORDERBOOK_50"]
        assert refs[ltc]["TICKER"]
        assert reader.execute(
            "SELECT count(*) FROM analytics.native_public_trade_source_events "
            "WHERE source_session_id=%s",
            (session,),
        ).fetchone() == (1,)
        assert reader.execute(
            "SELECT count(*) FROM analytics.public_market_source_seconds "
            "WHERE source_session_id=%s",
            (session,),
        ).fetchone() == (2,)

        # Keep the loss fence permanently for this epoch. Recovery is from a
        # real decoded post-loss observation, never from removing the cutoff.
        recovery_at = loss.at.replace(microsecond=0) + timedelta(seconds=1)
        recovery_stamp = int(recovery_at.timestamp() * 1000)
        aggregate.invalidate_scoped_pending(apt, dataset=dataset, fields=loss.ticker_fields)
        if dataset == "ORDERBOOK_50":
            aggregate.invalidate_book(apt)
            message = {
                "topic": topic, "type": "snapshot", "ts": recovery_stamp,
                "data": {"s": "APTUSDT", "u": 2, "seq": 2,
                         "b": [["98", "3"]], "a": [["102", "4"]]},
            }
        else:
            aggregate.invalidate_ticker_fields(apt, loss.ticker_fields)
            message = {
                "topic": topic, "type": "snapshot", "ts": recovery_stamp,
                "data": {"symbol": "APTUSDT", "lastPrice": "100", "bid1Price": "98",
                         "ask1Price": "102", "markPrice": "100"},
            }
        recovered_frame = ("LINEAR", session, message, recovery_at)
        pipe.put_nowait(recovered_frame)
        assert pipe.get_nowait() is recovered_frame
        assert not pipe.take_losses()
        for fact in decode_bybit_public_frame(
            message, product="LINEAR", allowed_symbols=frozenset(symbols),
            received_at=recovery_at,
        ):
            aggregate.accept(fact, received_at=recovery_at)
        recovery_boundary = recovery_at + timedelta(seconds=1)
        rows = aggregate.ready_seconds(before=recovery_boundary)
        assert persist_compact_source_seconds(
            writer, rows=rows, producer_release_commit=RELEASE,
        ) == 1
        aggregate.mark_committed(rows)
        args["observed_at"] = recovery_boundary
        recovered = publish_market_source_second(
            writer, scoped_invalidated_after={(apt, dataset): loss.at}, **args,
        )
        assert recovered is not None and count_publications() == 2
        row = reader.execute(
            """SELECT native_watermarks,compact_second_refs,compact_field_coverage
               FROM analytics.market_publications WHERE publication_id=%s""",
            (recovered,),
        ).fetchone()
        assert row is not None
        native, refs, quality = row
        assert native["APTUSDT"]["exec_id"] == evidence.exec_id
        assert refs[apt][dataset]["observed_second"] == recovery_at.isoformat()
        assert quality[apt][dataset]["status"] == "OBSERVED"
        if dataset == "TICKER":
            assert quality[apt][dataset]["fields"] == dict.fromkeys(
                ("lastPrice", "bid1Price", "ask1Price", "markPrice"), "FRESH",
            )
        assert not pipe.take_losses()

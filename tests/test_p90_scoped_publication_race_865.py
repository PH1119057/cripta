"""Exact publisher regression with a deterministic network overflow at INSERT."""
from __future__ import annotations

import queue
import subprocess
import sys
import threading
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from psycopg.pq import TransactionStatus

from bybit_workbench.market_data import market_publication as publication
from bybit_workbench.market_data.public_source_second_store import PublicSecondAccumulator
from bybit_workbench.market_data.source_required_feed_manifest import RequiredPublicFeed
from operations.monitoring import public_market_source_union_capture as source

AT = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)
BOOK = ("LINEAR", "orderbook.50.APTUSDT")
TICKER = ("LINEAR", "tickers.APTUSDT")
OTHER = ("LINEAR", "tickers.LTCUSDT")
INST = "inst-bybit-linear-aptusdt"
OTHER_INST = "inst-bybit-linear-ltcusdt"
SESSION = "a" * 32
RELEASE = "d" * 40
SOURCE = "ms-bybit-mainnet-public-v1"


def frame(key, i, *, epoch=SESSION, kind="delta"):
    return (key[0], epoch, {"topic": key[1], "type": kind,
            "data": {"symbol": key[1].rsplit(".", 1)[-1], "bid1Price": "99"}},
            AT + timedelta(milliseconds=i))


class DB:
    """Transaction boundary modeled, real publication/compact SELECT code."""
    autocommit = True
    info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)

    def __init__(self, *, before_commit=None, on_insert=None):
        self.before_commit = before_commit
        self.on_insert = on_insert
        self.staged = None
        self.committed = []
        self.rollbacks = 0
        self.second = AT - timedelta(seconds=1)

    @contextmanager
    def transaction(self):
        try:
            yield
            if self.before_commit is not None:
                self.before_commit()
        except BaseException:
            self.rollbacks += 1
            self.staged = None
            raise
        else:
            self.committed.append(self.staged)
            self.staged = None

    def execute(self, query, args=()):
        ret = Mock()
        if "FROM analytics.native_public_trade_source_sessions" in query:
            ret.fetchone.return_value = ("ACTIVE", SOURCE, RELEASE)
        elif "FROM analytics.native_public_trade_source_cursors" in query:
            ret.fetchall.return_value = [
                ("APTUSDT", INST, 1, 0, 42, "native-original", self.second, self.second),
            ]
        elif "FROM analytics.closed_candles_effective" in query:
            ret.fetchall.return_value = []
        elif "FROM analytics.public_market_source_seconds" in query:
            features = {"ticker": {"bid1Price": "99"},
                        "ticker_field_times": {"bid1Price": self.second.isoformat()},
                        "book": {"best_bid": "99", "best_ask": "101"}}
            rows = [(INST, "LINEAR", "APTUSDT", self.second, self.second, features),
                    (OTHER_INST, "LINEAR", "LTCUSDT", self.second, self.second, features)]
            ret.fetchall.return_value = rows[:1] if "'book'" in query else rows
        elif "INSERT INTO analytics.market_publications" in query:
            self.staged = (args[4].obj, args[7].obj, args[8].obj)
            if self.on_insert is not None:
                self.on_insert()
            ret.fetchone.return_value = (1,)
        else:
            raise AssertionError(query)
        return ret


def publish(db, **kwargs):
    needs = (
        RequiredPublicFeed("POSITION", SOURCE, INST, "LINEAR", "APTUSDT", "ORDERBOOK_50", 5),
        RequiredPublicFeed("POSITION", SOURCE, INST, "LINEAR", "APTUSDT", "TICKER", 5),
        RequiredPublicFeed("POSITION", SOURCE, OTHER_INST, "LINEAR", "LTCUSDT", "TICKER", 5),
    )
    with (
        patch.object(publication, "collect_public_rest_references", return_value=({}, {})),
        patch.object(publication, "collect_forming_minute_references", return_value=({}, {})),
        patch.object(publication, "collect_instrument_closed_candle_references",
                     return_value=({}, {})),
    ):
        return publication.publish_market_source_second(
            db, source_session_id=SESSION, producer_release_commit=RELEASE,
            symbols=("APTUSDT", "LTCUSDT"), public_requirements=needs,
            observed_at=AT + timedelta(seconds=1), **kwargs,
        )


def overflow_on_thread(pipe, key):
    done = threading.Event()

    def worker():
        pipe.put_nowait(frame(key, 2))
        done.set()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    assert done.wait(3), "overflow did not finish"
    t.join(3)


class PublicationRaceTests(unittest.TestCase):
    def test_overflow_after_precheck_does_not_commit_stale_ref(self):
        for key, dataset in ((BOOK, "ORDERBOOK_50"), (TICKER, "TICKER")):
            with self.subTest(dataset=dataset):
                pipe = source._ScopedStatePipe(frozenset({key}), 1)
                pipe.put_nowait(frame(key, 1, kind="snapshot"))
                assert not pipe.take_losses()
                db = DB(on_insert=lambda pipe=pipe, key=key: overflow_on_thread(pipe, key))
                with self.assertRaises(source._ScopedPublicationRetry):
                    publish(db, publication_commit_guard=pipe.publication_commit_guard)
                assert not db.committed and db.rollbacks == 1
                loss = pipe.take_losses()[key]
                db.on_insert = None
                cutoff = {(INST, dataset): loss.at}
                publish(db, scoped_invalidated_after=cutoff,
                        publication_commit_guard=pipe.publication_commit_guard)
                native, refs, quality = db.committed[-1]
                assert native["APTUSDT"]["exec_id"] == "native-original"
                assert native["APTUSDT"]["exchange_sequence"] == 42
                assert dataset not in refs[INST]
                assert quality[INST][dataset]["status"] == "MISSING_OR_STALE"
                assert refs[OTHER_INST]["TICKER"]
                assert refs[INST]["TICKER" if dataset == "ORDERBOOK_50" else "ORDERBOOK_50"]
                assert not pipe.take_losses()
                # An original row from the next second, after the loss,
                # may recover even though the previous fence is retained.
                db.second = AT + timedelta(seconds=1)
                with (
                    patch.object(publication, "collect_public_rest_references",
                                 return_value=({}, {})),
                    patch.object(publication, "collect_forming_minute_references",
                                 return_value=({}, {})),
                    patch.object(publication, "collect_instrument_closed_candle_references",
                                 return_value=({}, {})),
                ):
                    needs = (RequiredPublicFeed(
                        "POSITION", SOURCE, INST, "LINEAR", "APTUSDT", dataset, 5,
                    ),)
                    publication.publish_market_source_second(
                        db, source_session_id=SESSION, producer_release_commit=RELEASE,
                        symbols=("APTUSDT",), public_requirements=needs,
                        observed_at=AT + timedelta(seconds=2),
                        scoped_invalidated_after=cutoff,
                        publication_commit_guard=pipe.publication_commit_guard,
                    )
                assert db.committed[-1][1][INST][dataset]

    def test_loss_during_commit_serializes_discard_not_normal_admission(self):
        pipe = source._ScopedStatePipe(frozenset({BOOK, OTHER}), 2)
        pipe.put_nowait(frame(BOOK, 1, kind="snapshot"))
        attempted = threading.Event()
        finished = threading.Event()
        normal_finished = threading.Event()
        errors = []
        lock = pipe._publication_lock

        class ObservedLock:
            def acquire(self, *, timeout):
                if threading.current_thread() is overflow:
                    attempted.set()
                return lock.acquire(timeout=timeout)

            def release(self):
                lock.release()

        def overflow_worker():
            try:
                pipe.put_nowait(frame(BOOK, 2))
            except BaseException as exc:
                errors.append(exc)
            finally:
                finished.set()

        def normal_worker():
            try:
                pipe.put_nowait(frame(OTHER, 3))
            except BaseException as exc:
                errors.append(exc)
            finally:
                normal_finished.set()

        overflow = threading.Thread(target=overflow_worker, daemon=True)
        normal = threading.Thread(target=normal_worker, daemon=True)
        pipe._publication_lock = ObservedLock()

        def during_commit():
            overflow.start()
            assert attempted.wait(3)
            assert not finished.is_set()
            # The old frame has not been discarded, and the other topic
            # may still enqueue while the DB transaction is committing.
            with pipe._lock:
                assert not pipe._losses
                assert pipe._counts[BOOK] == 1
            normal.start()
            assert normal_finished.wait(3)
            assert not finished.is_set()

        db = DB(before_commit=during_commit)
        with patch.object(source, "_SCOPED_FENCE_WAIT_SECONDS", 3.0):
            publish(db, publication_commit_guard=pipe.publication_commit_guard)
        assert finished.wait(3)
        overflow.join(3)
        normal.join(3)
        assert not errors
        assert len(db.committed) == 1
        assert db.committed[0][1][INST]["ORDERBOOK_50"]
        assert set(pipe.take_losses()) == {BOOK}
        assert pipe.get_nowait()[2]["topic"] == OTHER[1]

    def test_pending_loss_for_already_omitted_family_does_not_abort_unrelated(self):
        pipe = source._ScopedStatePipe(frozenset({BOOK}), 1)
        pipe.put_nowait(frame(BOOK, 1, kind="snapshot"))
        pipe.put_nowait(frame(BOOK, 2))
        db = DB()
        # A repeated loss while already BLOCKED must not starve native
        # publication and other unaffected symbol/dataset evidence.
        publish(db, scoped_invalidated_after={(INST, "ORDERBOOK_50"): AT},
                publication_commit_guard=pipe.publication_commit_guard)
        native, refs, quality = db.committed[-1]
        assert native["APTUSDT"]["exec_id"] == "native-original"
        assert "ORDERBOOK_50" not in refs[INST]
        assert quality[INST]["ORDERBOOK_50"]["status"] == "MISSING_OR_STALE"
        assert refs[INST]["TICKER"] and refs[OTHER_INST]["TICKER"]
        assert set(pipe.take_losses()) == {BOOK}

    def test_overflow_after_dequeue_and_repeated_book_snapshot_loss(self):
        pipe = source._ScopedStatePipe(frozenset({BOOK}), 1)
        pipe.put_nowait(frame(BOOK, 1, kind="snapshot"))
        in_flight = pipe.get_nowait()
        pipe.put_nowait(frame(BOOK, 2))
        overflow_on_thread(pipe, BOOK)
        first = pipe.take_losses()[BOOK]
        assert source._discard_scoped_stale_frame(
            in_flight, scoped_loss_after={BOOK: first.at},
            aggregate=PublicSecondAccumulator(session=SESSION),
        )
        pipe.put_nowait(frame(BOOK, 3))  # no snapshot yet
        with self.assertRaises(queue.Empty):
            pipe.get_nowait()
        pipe.put_nowait(frame(BOOK, 4, kind="snapshot"))
        pipe.put_nowait(frame(BOOK, 5))  # snapshot itself now lost
        second = pipe.take_losses()[BOOK]
        assert second.at > first.at
        pipe.put_nowait(frame(BOOK, 6))
        with self.assertRaises(queue.Empty):
            pipe.get_nowait()
        snapshot = frame(BOOK, 7, kind="snapshot")
        pipe.put_nowait(snapshot)
        assert pipe.get_nowait() is snapshot
        assert not pipe.take_losses()
        # A new LINEAR source epoch constructs its own pipe and fence map.
        fresh = source._ScopedStatePipe(frozenset({BOOK}), 1)
        new_epoch = frame(BOOK, 1, epoch="b" * 32, kind="snapshot")
        fresh.put_nowait(new_epoch)
        assert fresh.get_nowait() is new_epoch
        assert not fresh.take_losses()

    def test_guard_rejects_nested_savepoint(self):
        db = DB()
        db.info = SimpleNamespace(transaction_status=TransactionStatus.INTRANS)
        pipe = source._ScopedStatePipe(frozenset({BOOK}), 1)
        with self.assertRaisesRegex(
            publication.MarketPublicationUnavailable, "OUTER_COMMIT_UNVERIFIED",
        ):
            publish(db, publication_commit_guard=pipe.publication_commit_guard)
        assert not db.committed and db.rollbacks == 0

    def test_commit_failure_releases_gate_and_is_not_retry(self):
        pipe = source._ScopedStatePipe(frozenset({BOOK}), 1)
        pipe.put_nowait(frame(BOOK, 1, kind="snapshot"))
        def fail():
            raise RuntimeError("unknown commit outcome")
        db = DB(before_commit=fail)
        with self.assertRaisesRegex(RuntimeError, "unknown commit outcome"):
            publish(db, publication_commit_guard=pipe.publication_commit_guard)
        assert not db.committed
        overflow_on_thread(pipe, BOOK)
        assert set(pipe.take_losses()) == {BOOK}

    def test_ticker_dequeued_before_loss_invalidates_its_own_changed_fields(self):
        pipe = source._ScopedStatePipe(frozenset({TICKER}), 1)
        old = frame(TICKER, 1)
        old[2]["data"] = {"symbol": "APTUSDT", "lastPrice": "105"}
        pipe.put_nowait(old)
        in_flight = pipe.get_nowait()
        pipe.put_nowait(frame(TICKER, 2))
        overflow_on_thread(pipe, TICKER)
        loss = pipe.take_losses()[TICKER]
        assert loss.ticker_fields == {"bid1Price"}
        aggregate = Mock(spec=PublicSecondAccumulator)
        assert source._discard_scoped_stale_frame(
            in_flight, scoped_loss_after={TICKER: loss.at}, aggregate=aggregate,
        )
        aggregate.invalidate_scoped_pending.assert_called_once_with(
            INST, dataset="TICKER", fields=frozenset({"lastPrice"}),
        )
        aggregate.invalidate_ticker_fields.assert_called_once_with(
            INST, frozenset({"lastPrice"}),
        )
        assert not source._discard_scoped_stale_frame(
            frame(TICKER, 3), scoped_loss_after={TICKER: loss.at}, aggregate=aggregate,
        )
        assert not source._discard_scoped_stale_frame(
            frame(OTHER, 1), scoped_loss_after={TICKER: loss.at}, aggregate=aggregate,
        )

    def test_successful_overflow_waits_for_new_committed_publication(self):
        pipe = source._ScopedStatePipe(frozenset({BOOK}), 1)
        pipe.put_nowait(frame(BOOK, 1, kind="snapshot"))
        staged = threading.Event()
        returned = threading.Event()
        errors = []
        real_put = pipe.put_nowait

        def observe_put(item):
            loss = real_put(item)
            if loss is not None:
                staged.set()
            return loss

        def reader():
            try:
                assert source._enqueue_source_frame(
                    queue.Queue(1), pipe, frame(BOOK, 2), required=False,
                )
            except BaseException as exc:
                errors.append(exc)
            finally:
                returned.set()

        with patch.object(pipe, "put_nowait", side_effect=observe_put):
            worker = threading.Thread(target=reader, daemon=True)
            worker.start()
            assert staged.wait(2)
            loss = pipe.take_losses()[BOOK]
            assert not returned.is_set()
            pipe.confirm_publication(0, AT + timedelta(seconds=1), {})
            pipe.confirm_publication(1, AT, {})
            pipe.confirm_publication(1, AT + timedelta(seconds=1), {
                INST: {"ORDERBOOK_50": {
                    "observed_second": (AT - timedelta(seconds=1)).isoformat(),
                    "source_session_id": SESSION,
                }},
            })
            assert not loss.publication_ready.is_set() and not returned.is_set()
            db = DB()
            publish(
                db, scoped_invalidated_after={(INST, "ORDERBOOK_50"): loss.at},
                publication_commit_guard=pipe.publication_commit_guard,
                publication_committed=pipe.confirm_publication,
            )
            assert returned.wait(2)
            worker.join(2)
        assert not errors
        assert db.committed[-1][0]["APTUSDT"]["exec_id"] == "native-original"
        assert "ORDERBOOK_50" not in db.committed[-1][1][INST]

    def test_full_topic_commit_fence_wait_is_bounded(self):
        pipe = source._ScopedStatePipe(frozenset({BOOK}), 1)
        pipe.put_nowait(frame(BOOK, 1, kind="snapshot"))
        with (
            pipe._publication_lock,
            self.assertRaisesRegex(
                source._ScopedPublicationTimeout, "PUBLICATION_FENCE_TIMEOUT",
            ),
        ):
            source._enqueue_source_frame(
                queue.Queue(1), pipe, frame(BOOK, 2), required=False,
            )
        assert pipe._counts[BOOK] == 1
        assert not pipe.take_losses()

    def test_unpublished_loss_cannot_return_success(self):
        pipe = source._ScopedStatePipe(frozenset({TICKER}), 1)
        pipe.put_nowait(frame(TICKER, 1))
        with (
            patch.object(source, "_SCOPED_LOSS_PUBLICATION_WAIT_SECONDS", 0.02),
            self.assertRaisesRegex(
                source._ScopedPublicationTimeout, "LOSS_PUBLICATION_TIMEOUT",
            ),
        ):
            source._enqueue_source_frame(
                queue.Queue(1), pipe, frame(TICKER, 2), required=False,
            )
        loss = pipe.take_losses()[TICKER]
        assert not loss.publication_ready.is_set()

    def test_writer_stop_watchdog_exits_only_if_writer_cannot_finish(self):
        finished = threading.Event()
        finished.set()
        with patch.object(source.os, "_exit") as stop:
            source._await_scoped_writer_stop(finished)
            stop.assert_not_called()
        # Real isolated process, never kill the test runner or live source.
        child = subprocess.run(
            [sys.executable, "-c",
             "import threading; "
             "from operations.monitoring import public_market_source_union_capture as s; "
             "s._SCOPED_WRITER_STOP_WAIT_SECONDS=0.02; "
             "s._await_scoped_writer_stop(threading.Event())"],
            timeout=10, capture_output=True, check=False,
        )
        assert child.returncode == source._SCOPED_FAIL_STOP_EXIT

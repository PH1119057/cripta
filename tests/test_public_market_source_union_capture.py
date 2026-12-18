"""R04: existing independent MarketSource owns one exact spot/linear topic union.

No real connections are made in the test; no consumer is rewired or LIVE arm.
"""
from __future__ import annotations

import json
import queue
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import websocket

from bybit_workbench.market_data.demand_union import Demand, Inventory, PhysicalKey
from bybit_workbench.market_data.public_market_rest_source import (
    PublicMarketRestInvalid,
)
from bybit_workbench.market_data.public_source_second_store import (
    PublicSourceSecondUnavailable,
)
from bybit_workbench.market_data.source_required_feed_manifest import (
    SourceManifestInvalid,
)
from bybit_workbench.market_identity import (
    BYBIT_PUBLIC_MARKET_SOURCE_ID,
    bybit_instrument_id,
)
from operations.monitoring import native_public_trade_source as native
from operations.monitoring import public_market_source_union_capture as source
from operations.monitoring.public_market_source_union_capture import (
    _closed_repair_windows,
    _ClosedRepairTask,
    _connect_subscribe,
    _enqueue_source_frame,
    _fetch_repair_task,
    _last_settled_close,
    _next_source_frame,
    parse_explicit_source_manifest,
)

P90 = ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")


def test_required_and_optional_source_queues_are_physically_isolated() -> None:
    required: queue.Queue[tuple[str, str, dict[str, object], datetime]] = (
        queue.Queue(maxsize=1)
    )
    optional: queue.Queue[tuple[str, str, dict[str, object], datetime]] = (
        queue.Queue(maxsize=1)
    )
    now = datetime.now(UTC)
    required_frame = ("LINEAR", "required", {"topic": "publicTrade.APTUSDT"}, now)
    optional_frame = ("LINEAR", "optional", {"topic": "orderbook.50.BTCUSDT"}, now)

    assert _enqueue_source_frame(
        required, optional, optional_frame, required=False,
    )
    assert not _enqueue_source_frame(
        required, optional, optional_frame, required=False,
    )
    assert required.empty()

    assert _enqueue_source_frame(
        required, optional, required_frame, required=True,
    )
    assert _next_source_frame(required, optional) == required_frame
    assert _next_source_frame(required, optional) == optional_frame


def test_required_source_queue_overflow_remains_fatal() -> None:
    required: queue.Queue[tuple[str, str, dict[str, object], datetime]] = (
        queue.Queue(maxsize=1)
    )
    optional: queue.Queue[tuple[str, str, dict[str, object], datetime]] = (
        queue.Queue(maxsize=1)
    )
    now = datetime.now(UTC)
    frame = ("LINEAR", "required", {"topic": "publicTrade.APTUSDT"}, now)
    required.put_nowait(frame)

    with pytest.raises(queue.Full):
        _enqueue_source_frame(required, optional, frame, required=True)


def test_required_linear_transport_failure_reason_is_bounded_and_machine_safe() -> None:
    assert source._linear_transport_failure_reason(queue.Full()) == (
        "PUBLIC_LINEAR_TRANSPORT_FATAL_FULL"
    )
    assert source._linear_transport_failure_reason(
        PublicSourceSecondUnavailable("PUBLIC_FEED_STREAM_CLOSED")
    ) == "PUBLIC_LINEAR_TRANSPORT_FATAL_PUBLIC_FEED_STREAM_CLOSED"
    # Provider/library free-form text is never copied into durable evidence.
    assert source._linear_transport_failure_reason(
        ValueError("bad payload / arbitrary detail")
    ) == "PUBLIC_LINEAR_TRANSPORT_FATAL_VALUEERROR"



def _required(
    consumer: str, product: str, symbol: str, dataset: str,
    *, interval: str = "5",
) -> dict[str, object]:
    return {
        "consumer_id": consumer,
        "market_source_id": BYBIT_PUBLIC_MARKET_SOURCE_ID,
        "instrument_id": bybit_instrument_id(product.lower(), symbol),
        "product": product,
        "symbol": symbol,
        "dataset": dataset,
        "timeframe": interval if dataset in ("CLOSED_KLINE", "FORMING_KLINE") else "",
        "lookback_bars": 2600 if dataset == "CLOSED_KLINE" else 0,
        "freshness_seconds": 15,
    }


def _manifest() -> str:
    requirements = [
        _required("MAYAK", "SPOT", "APTUSDT", "PUBLIC_TRADE"),
        _required("MAYAK", "SPOT", "APTUSDT", "ORDERBOOK_50"),
        _required("MAYAK", "LINEAR", "APTUSDT", "TICKER"),
        _required("MAYAK", "LINEAR", "APTUSDT", "LIQUIDATION"),
    ]
    for s in P90:
        requirements.extend((
            _required("ENTRY", "LINEAR", s, "PUBLIC_TRADE"),
            _required("EXIT", "LINEAR", s, "PUBLIC_TRADE"),
            _required("ENTRY", "LINEAR", s, "CLOSED_KLINE", interval="5"),
            _required("ENTRY", "LINEAR", s, "CLOSED_KLINE", interval="15"),
            _required("EXIT", "LINEAR", s, "CLOSED_KLINE", interval="5"),
            _required("EXIT", "LINEAR", s, "CLOSED_KLINE", interval="15"),
        ))
    return json.dumps(requirements)


def test_required_manifest_subscribes_one_topic_per_product() -> None:
    union = parse_explicit_source_manifest(
        _manifest(), native_symbols=P90,
    )
    spot_topics = {
        x.dataset_topic for x in union.websocket_topics if x.product == "SPOT"
    }
    linear_topics = {
        x.dataset_topic for x in union.websocket_topics if x.product == "LINEAR"
    }
    assert spot_topics == {
        "publicTrade.APTUSDT", "orderbook.50.APTUSDT",
    }
    assert "allLiquidation.APTUSDT" in linear_topics
    assert "tickers.APTUSDT" in linear_topics
    assert "kline.5.LTCUSDT" in linear_topics
    assert all(
        sum(x.dataset_topic == f"publicTrade.{s}"
            for x in union.websocket_topics if x.product == "LINEAR") == 1
        for s in P90
    )


@pytest.mark.parametrize("addition,reason", [
    (
        _required("POSITION", "SPOT", "APTUSDT",
                  "FORMING_KLINE", interval="1"),
        "FORMING_SCOPE_UNSUPPORTED",
    ),
    (
        _required("POSITION", "LINEAR", "APTUSDT",
                  "FORMING_KLINE", interval="5"),
        "FORMING_SCOPE_UNSUPPORTED",
    ),
])
def test_missing_required_physical_adapter_blocks_source_activation(
    addition: dict[str, object], reason: str,
) -> None:
    manifest = json.loads(_manifest())
    manifest.append(addition)
    with pytest.raises(SourceManifestInvalid, match=reason):
        parse_explicit_source_manifest(json.dumps(manifest), native_symbols=P90)


def test_spot_closed_kline_subscribes_once_in_same_source_process() -> None:
    requirements = json.loads(_manifest())
    requirements.extend((
        _required("MAYAK", "SPOT", "APTUSDT", "CLOSED_KLINE", interval="1"),
        _required("POSITION", "SPOT", "APTUSDT", "CLOSED_KLINE", interval="1"),
        _required("MAYAK", "LINEAR", "APTUSDT", "CLOSED_KLINE", interval="1"),
    ))
    union = parse_explicit_source_manifest(
        json.dumps(requirements), native_symbols=P90,
    )
    assert sum(
        x.product == "SPOT" and x.dataset_topic == "kline.1.APTUSDT"
        for x in union.websocket_topics
    ) == 1
    assert sum(
        x.product == "LINEAR" and x.dataset_topic == "kline.1.APTUSDT"
        for x in union.websocket_topics
    ) == 1


def test_public_rest_feeds_are_deduplicated_without_new_websocket_topics() -> None:
    requirements = json.loads(_manifest())
    requirements.extend((
        _required("MAYAK", "LINEAR", "LTCUSDT", "ACCOUNT_RATIO"),
        _required("ENTRY", "LINEAR", "LTCUSDT", "ACCOUNT_RATIO"),
        _required("MAYAK", "SPOT", "APTUSDT", "INSTRUMENT_INFO"),
    ))
    union = parse_explicit_source_manifest(
        json.dumps(requirements), native_symbols=P90,
    )
    assert len(union.rest_inputs) == 2
    assert {
        tuple(sorted(x.consumers)): x.dataset_topic for x in union.rest_inputs
    } == {
        ("ENTRY", "MAYAK"): "REST:market/account-ratio:LTCUSDT",
        ("MAYAK",): "REST:market/instruments-info:APTUSDT",
    }
    assert all(
        "REST:" not in item.dataset_topic for item in union.websocket_topics
    )


def test_exact_linear_one_minute_forming_shares_existing_physical_kline_topic() -> None:
    requirements = json.loads(_manifest())
    requirements.extend((
        _required("ENTRY", "LINEAR", "LTCUSDT", "FORMING_KLINE", interval="1"),
        _required("EXIT", "LINEAR", "LTCUSDT", "FORMING_KLINE", interval="1"),
        _required("ENTRY", "LINEAR", "LTCUSDT", "CLOSED_KLINE", interval="1"),
    ))
    union = parse_explicit_source_manifest(
        json.dumps(requirements), native_symbols=P90,
    )
    assert sum(
        1 for topic in union.websocket_topics
        if topic.product == "LINEAR"
        and topic.dataset_topic == "kline.1.LTCUSDT"
    ) == 1
    assert sum(
        1 for fact in union.requirements if fact.dataset == "FORMING_KLINE"
    ) == 2


def test_five_symbol_native_manifest_has_mandatory_5m_15m_closes() -> None:
    union = parse_explicit_source_manifest(_manifest(), native_symbols=P90)
    assert {
        (topic.product, topic.dataset_topic)
        for topic in union.websocket_topics
        if topic.dataset_topic.startswith("kline.")
    } >= {
        ("LINEAR", f"kline.{timeframe}.{symbol}")
        for symbol in P90 for timeframe in ("5", "15")
    }
    assert sum(
        topic.dataset_topic == "kline.5.LTCUSDT"
        for topic in union.websocket_topics if topic.product == "LINEAR"
    ) == 1


@pytest.mark.parametrize("symbol,timeframe", [
    ("APTUSDT", "5"),
    ("DOTUSDT", "15"),
    ("LTCUSDT", "5"),
])
def test_missing_one_required_closed_source_blocks_activation(
    symbol: str, timeframe: str,
) -> None:
    manifest = [
        row for row in json.loads(_manifest())
        if not (
            row["product"] == "LINEAR"
            and row["dataset"] == "CLOSED_KLINE"
            and row["symbol"] == symbol
            and row["timeframe"] == timeframe
        )
    ]
    with pytest.raises(
        SourceManifestInvalid, match="SOURCE_P90_REQUIRED_CLOSED_KLINE_MISSING",
    ):
        parse_explicit_source_manifest(json.dumps(manifest), native_symbols=P90)


def test_optional_only_close_does_not_satisfy_required_p90_feed() -> None:
    manifest = json.loads(_manifest())
    for row in manifest:
        if (
            row["product"] == "LINEAR"
            and row["dataset"] == "CLOSED_KLINE"
            and row["symbol"] == "INJUSDT"
            and row["timeframe"] == "15"
        ):
            row["required"] = False
    with pytest.raises(
        SourceManifestInvalid, match="SOURCE_P90_REQUIRED_CLOSED_KLINE_MISSING",
    ):
        parse_explicit_source_manifest(json.dumps(manifest), native_symbols=P90)


def test_missing_original_p90_native_subscription_fails_closed() -> None:
    manifest = [
        row for row in json.loads(_manifest())
        if not (
            row["dataset"] == "PUBLIC_TRADE"
            and row["symbol"] == "APTUSDT"
        )
    ]
    with pytest.raises(SourceManifestInvalid, match="P90_NATIVE_TOPIC_MISSING"):
        parse_explicit_source_manifest(json.dumps(manifest), native_symbols=P90)


@pytest.mark.parametrize("product,dataset", [
    ("SPOT", "ORDERBOOK_50"),
    ("LINEAR", "TICKER"),
    ("LINEAR", "ACCOUNT_RATIO"),
])
def test_extra_unapproved_symbol_never_enters_source_capture(
    product: str, dataset: str,
) -> None:
    rows = json.loads(_manifest())
    extra = _required("MAYAK", product, "BTCUSDT", dataset)
    extra["required"] = False  # Optional still must not subscribe/poll.
    rows.append(extra)
    with pytest.raises(
        SourceManifestInvalid, match="SOURCE_OUTSIDE_APPROVED_UNIVERSE",
    ):
        parse_explicit_source_manifest(json.dumps(rows), native_symbols=P90)


def test_invalid_native_scope_fails_before_subscribing() -> None:
    with pytest.raises(
        SourceManifestInvalid, match="SOURCE_NATIVE_SYMBOL_SCOPE_INVALID",
    ):
        parse_explicit_source_manifest(_manifest(), native_symbols=())
    with pytest.raises(
        SourceManifestInvalid, match="SOURCE_NATIVE_SYMBOL_SCOPE_INVALID",
    ):
        parse_explicit_source_manifest(
            _manifest(), native_symbols=P90 + ("LTCUSDT",),
        )


def test_existing_source_remains_default_off_and_legacy_is_unmodified() -> None:
    path = Path("operations/monitoring/native_public_trade_source.py")
    script = path.read_text(encoding="utf-8")
    assert 'os.environ.get("CRIPTA_SOURCE_UNION_CAPTURE", "0")' in script
    assert "_run_stream(connection, symbols)" in script
    assert "run_source_union(" in script
    assert "cripta-private-runtime" not in script
    assert native._source_feature_enabled("0") is False


def test_single_websocket_per_category_batches_and_acks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    union = parse_explicit_source_manifest(_manifest(), native_symbols=P90)
    sent: list[dict[str, object]] = []
    sockets: list[object] = []

    class Socket:
        def settimeout(self, _value: float) -> None:
            pass

        def send(self, raw: str) -> None:
            sent.append(json.loads(raw))

        def recv(self) -> str:
            if not sent:
                return ""
            command = sent.pop(0)
            return json.dumps({
                "op": "subscribe", "req_id": command["req_id"],
                "success": True, "retCode": 0,
            })

        def close(self) -> None:
            pass

    def connect(*_args: object, **_kw: object) -> Socket:
        sock = Socket()
        sockets.append(sock)
        return sock

    from operations.monitoring import public_market_source_union_capture as source

    monkeypatch.setattr(source.websocket, "create_connection", connect)
    socket, early = _connect_subscribe(product="SPOT", union=union)
    assert socket in sockets
    assert early == []
    assert len(sockets) == 1



def test_r03_repair_windows_reuse_exact_consumer_horizons_and_product() -> None:
    manifest = json.loads(_manifest())
    manifest.extend((
        _required("MAYAK", "SPOT", "DOTUSDT", "CLOSED_KLINE", interval="1"),
        _required("POSITION", "SPOT", "DOTUSDT", "CLOSED_KLINE", interval="1"),
    ))
    union = parse_explicit_source_manifest(
        json.dumps(manifest), native_symbols=P90,
    )
    windows = _closed_repair_windows(union, native_symbols=P90)
    assert len(windows) == 11  # 5 symbols × LINEAR 5m/15m + one SPOT 1m.
    assert len({(w.key.instrument_id, w.key.timeframe) for w in windows}) == 11
    assert all(w.required == 2600 for w in windows)
    assert any(
        w.key.product_category == "SPOT"
        and w.key.external_symbol == "DOTUSDT"
        for w in windows
    )


def test_missing_explicit_required_history_horizon_never_guessed() -> None:
    rows = json.loads(_manifest())
    for row in rows:
        if (
            row["dataset"] == "CLOSED_KLINE"
            and row["symbol"] == "APTUSDT"
            and row["timeframe"] == "15"
        ):
            row["lookback_bars"] = 0
    union = parse_explicit_source_manifest(
        json.dumps(rows), native_symbols=P90,
    )
    with pytest.raises(SourceManifestInvalid, match="REPAIR_WINDOW_NOT_DECLARED"):
        _closed_repair_windows(union, native_symbols=P90)


def test_settled_close_never_claims_a_just_finished_provider_bar() -> None:
    at = datetime(2026, 11, 10, 18, 25, 4, tzinfo=UTC)
    assert _last_settled_close(at, "5") == at.replace(
        minute=20, second=0,
    )
    assert _last_settled_close(at + timedelta(seconds=10), "5") == at.replace(
        second=0,
    )


def test_r03_network_worker_never_receives_a_postgres_connection() -> None:
    now = datetime(2026, 11, 10, 18, 30, tzinfo=UTC)
    union = parse_explicit_source_manifest(
        _manifest(), native_symbols=P90,
    )
    window = _closed_repair_windows(union, native_symbols=P90)[0]
    from bybit_workbench.market_data.public_closed_kline_gap_repair import (
        ClosedGapPage,
    )

    boundary = _last_settled_close(now, window.key.timeframe)
    page = ClosedGapPage(boundary, boundary, 1)
    task = _ClosedRepairTask(window, boundary, (page,))
    calls: list[tuple[object, object]] = []

    def verified_page(source_key: object, requested: object, *, received_at: datetime):
        calls.append((source_key, requested))
        return (Mock(closed_at=boundary),)

    result = _fetch_repair_task(
        task, clock=lambda: now,
        fetch_page=verified_page,
        between_pages=lambda _delay: False,
    )
    assert len(result) == 1
    assert calls == [(window.key, page)]
    assert result[0][0].closed_at == boundary



def test_native_producer_release_identity_exposes_r03_capability_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Old/native-only mode stays INERT; no switch silently activates repair."""
    monkeypatch.setattr(native, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(native, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(native, "_UNION_CAPTURE_FLAG", "0")
    native._status("ACTIVE", session="a" * 32)
    inert = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert inert["closed_gap_repair_mode"] == "INERT"
    assert inert["trading_effect"] == "NONE"

    monkeypatch.setattr(native, "_UNION_CAPTURE_FLAG", "1")
    native._status("ACTIVE", session="a" * 32)
    visible = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert visible["closed_gap_repair_mode"] == (
        "ASYNC_SOURCE_NETWORK_ONLY_ONE_PG_WRITER"
    )
    assert visible["closed_klines_enabled"] is True
    assert visible["trading_effect"] == "NONE"



def test_invalid_r03_horizon_never_starts_socket_or_pg_epoch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import operations.monitoring.public_market_source_union_capture as source

    rows = json.loads(_manifest())
    for row in rows:
        if row["dataset"] == "CLOSED_KLINE" and row["symbol"] == "LTCUSDT":
            row["lookback_bars"] = 0
    union = parse_explicit_source_manifest(
        json.dumps(rows), native_symbols=P90,
    )
    opened: list[str] = []

    def should_never_connect(*_args: object, **_kw: object) -> None:
        opened.append("socket")
        raise AssertionError("source must fail before any socket")

    monkeypatch.setattr(source, "_connect_subscribe", should_never_connect)
    with pytest.raises(SourceManifestInvalid, match="REPAIR_WINDOW_NOT_DECLARED"):
        source.run_source_union(
            Mock(), p90_symbols=P90, union=union,
            producer_release_commit="a" * 40, publish_seconds=False,
        )
    assert not opened

@pytest.mark.parametrize(
    "failure_mode",
    ("subscribe_reject", "disconnect", "bad_book", "bad_linear_book",
     "bad_spot_kline", "rest_absent"),
)
def test_r04_optional_spot_failure_does_not_gap_required_linear(
    failure_mode: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R04 negative: the optional SPOT source cannot end LINEAR original epoch."""
    manifest = json.loads(_manifest())
    for row in manifest:
        if row["product"] == "SPOT":
            row["required"] = False
    if failure_mode == "bad_linear_book":
        # Position requires this LINEAR topic; Entry original publicTrade
        # and R03 closed source must still remain independently live.
        manifest.append(_required(
            "POSITION", "LINEAR", "APTUSDT", "ORDERBOOK_50",
        ))
    if failure_mode == "bad_spot_kline":
        spot_bar = _required(
            "MAYAK", "SPOT", "APTUSDT", "CLOSED_KLINE", interval="1",
        )
        spot_bar["required"] = False
        manifest.append(spot_bar)
    if failure_mode == "rest_absent":
        spot_info = _required(
            "MAYAK", "SPOT", "APTUSDT", "INSTRUMENT_INFO",
        )
        spot_info["required"] = False
        manifest.append(spot_info)
    union = parse_explicit_source_manifest(
        json.dumps(manifest), native_symbols=P90,
    )
    monkeypatch.setattr(
        source, "_closed_repair_windows",
        lambda _union, *, native_symbols: (),
    )
    connect_order: list[str] = []
    progress: list[tuple[str, str]] = []
    gaps: list[str] = []
    quality_rows: list[object] = []
    writer_threads: list[int] = []

    def persist_quality(_conn: object, *, events: tuple, **_kw: object) -> int:
        import threading

        writer_threads.append(threading.get_ident())
        quality_rows.extend(events)
        return len(events)

    monkeypatch.setattr(source, "persist_public_source_quality_events",
                        persist_quality)

    class Socket:
        def __init__(self, product: str) -> None:
            self.product = product
            self.once = False

        def recv(self) -> str:
            if not self.once and (
                self.product == "SPOT"
                or (self.product == "LINEAR" and failure_mode == "bad_linear_book")
            ):
                self.once = True
                if self.product == "SPOT" and failure_mode == "disconnect":
                    return ""
                if failure_mode in ("bad_book", "bad_linear_book"):
                    return json.dumps({
                        "topic": "orderbook.50.APTUSDT",
                        "ts": int(datetime.now(UTC).timestamp() * 1000),
                        "type": "delta",
                        "data": "not a provider orderbook",
                    })
                if failure_mode == "bad_spot_kline":
                    return json.dumps({
                        "topic": "kline.1.APTUSDT",
                        "type": "snapshot",
                        "ts": int(datetime.now(UTC).timestamp() * 1000),
                        "data": "invalid close",
                    })
            time.sleep(0.01)
            raise websocket.WebSocketTimeoutException("test timeout")

        def send(self, _raw: str) -> None:
            pass

        def close(self) -> None:
            pass

    def connect(*, product: str, union: object) -> tuple[Socket, list[dict]]:
        connect_order.append(product)
        if product == "SPOT" and failure_mode == "subscribe_reject":
            raise PublicSourceSecondUnavailable("PUBLIC_FEED_SUBSCRIBE_REJECTED")
        return Socket(product), []

    monkeypatch.setattr(source, "_connect_subscribe", connect)
    if failure_mode == "rest_absent":
        def unavailable_rest(**_kw: object) -> None:
            raise PublicMarketRestInvalid("PUBLIC_REST_UNAVAILABLE")
        monkeypatch.setattr(source, "fetch_public_market_rest",
                            unavailable_rest)
    monkeypatch.setattr(native, "uuid4", lambda: SimpleNamespace(hex="a" * 32))
    monkeypatch.setattr(
        native, "_session_start",
        lambda _conn, session: progress.append(("START", session)),
    )
    monkeypatch.setattr(
        native, "_session_gap",
        lambda _conn, _session, reason: gaps.append(reason),
    )
    monkeypatch.setattr(
        native, "_status",
        lambda state, **kw: progress.append((state, str(kw.get("reason", "")))),
    )
    start = time.monotonic()
    source.run_source_union(
        Mock(), p90_symbols=P90, union=union,
        producer_release_commit="a" * 40, publish_seconds=False,
        should_stop=lambda: time.monotonic() - start >= 0.40,
    )
    assert connect_order[0] == "LINEAR"
    assert "SPOT" in connect_order
    assert any(item[0] == "START" for item in progress)
    assert gaps == ["OWNER_CONTROLLED_STOP"]
    assert any(
        state == "ACTIVE" and reason.startswith("R04_OPTIONAL:")
        for state, reason in progress
    )
    assert quality_rows
    assert all(
        event.product == "SPOT"
        or event.reason == "PUBLIC_LINEAR_SUBSCRIPTIONS_ACKED"
        or failure_mode == "bad_linear_book"
        for event in quality_rows
    )
    linear_ack = tuple(
        event for event in quality_rows
        if event.reason == "PUBLIC_LINEAR_SUBSCRIPTIONS_ACKED"
    )
    assert len(linear_ack) == 1
    assert linear_ack[0].quality == "RECOVERING"
    assert any(
        event.quality in ("GAP", "NO_DATA", "UNKNOWN")
        for event in quality_rows
    )
    # No network worker is a PostgreSQL writer.
    import threading

    assert writer_threads and set(writer_threads) == {threading.get_ident()}


def test_r04_cannot_isolate_a_required_spot_as_optional(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A future required SPOT declaration needs new owner-approved recovery."""
    union = parse_explicit_source_manifest(_manifest(), native_symbols=P90)
    monkeypatch.setattr(
        source, "_closed_repair_windows",
        lambda _union, *, native_symbols: (),
    )
    touched: list[str] = []

    def cannot_connect(**kw: object) -> None:
        touched.append(str(kw.get("product")))
        raise AssertionError("required SPOT must be refused before any network")

    monkeypatch.setattr(source, "_connect_subscribe", cannot_connect)
    with pytest.raises(
        SourceManifestInvalid, match="R04_REQUIRED_OPTIONAL_TRANSPORT_UNSUPPORTED",
    ):
        source.run_source_union(
            Mock(), p90_symbols=P90, union=union,
            producer_release_commit="a" * 40, publish_seconds=False,
        )
    assert touched == []


def _p90_minimal_manifest() -> str:
    """Exact approved current P90/Position consumers, not synthetic test feeds."""
    path = (
        Path(__file__).resolve().parents[1]
        / "operations/monitoring/required_public_feeds.json"
    )
    full = json.loads(path.read_text(encoding="utf-8"))
    owners = {"ENTRY_P90", "EXIT_P90", "EXECUTION_P90", "POSITION"}
    return json.dumps([item for item in full if item["consumer_id"] in owners])


def test_p90_minimal_manifest_has_no_spot_and_preserves_five_symbol_facts() -> None:
    """RED on main: Source incorrectly requires an unconditional SPOT transport."""
    manifest = _p90_minimal_manifest()
    rows = json.loads(manifest)
    assert len(rows) == 55
    assert len({
        (item["product"], item["symbol"], item["dataset"], item["timeframe"])
        for item in rows
    }) == 35
    assert {item["symbol"] for item in rows} == set(P90)
    assert {item["product"] for item in rows} == {"LINEAR"}
    union = parse_explicit_source_manifest(
        manifest, native_symbols=P90, mayak_reference_symbols=(),
    )
    assert union.websocket_batches("LINEAR")
    assert not union.websocket_batches("SPOT")
    assert not union.rest_inputs
    assert len({
        (item.symbol, item.timeframe)
        for item in union.requirements
        if item.dataset == "CLOSED_KLINE" and item.required
        and item.timeframe in {"5", "15"}
    }) == 10


def test_p90_minimal_source_does_not_open_spot_or_make_fictitious_quality(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One native producer, LINEAR-only sockets and durable GAP on stop."""
    monkeypatch.setenv("CRIPTA_R11_OPTIONAL_ORIGINAL_FRAMES", "0")
    union = parse_explicit_source_manifest(
        _p90_minimal_manifest(), native_symbols=P90,
    )
    monkeypatch.setattr(
        source, "_closed_repair_windows",
        lambda _union, *, native_symbols: (),
    )
    opened: list[str] = []
    sessions: list[tuple[str, str]] = []

    class Socket:
        def recv(self) -> str:
            raise websocket.WebSocketTimeoutException("offline test")

        def send(self, _raw: str) -> None:
            pass

        def close(self) -> None:
            pass

    def connect(*, product: str, union: object) -> tuple[Socket, list[dict]]:
        opened.append(product)
        assert product == "LINEAR", "P90_MINIMAL must not open SPOT"
        return Socket(), []

    monkeypatch.setattr(source, "_connect_subscribe", connect)
    monkeypatch.setattr(native, "uuid4", lambda: SimpleNamespace(hex="c" * 32))
    monkeypatch.setattr(
        native, "_session_start",
        lambda _conn, session: sessions.append(("START", session)),
    )
    monkeypatch.setattr(
        native, "_session_gap",
        lambda _conn, session, reason: sessions.append(("GAP", reason)),
    )
    monkeypatch.setattr(native, "_status", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        source, "persist_public_source_quality_events",
        lambda _conn, **_kw: 0,
    )
    source.run_source_union(
        Mock(), p90_symbols=P90, union=union,
        producer_release_commit="d" * 40, publish_seconds=False,
        should_stop=lambda: True,
    )
    assert opened == ["LINEAR"]
    assert sessions == [("START", "c" * 32), ("GAP", "OWNER_CONTROLLED_STOP")]


def test_r11_original_capture_cannot_claim_continuity_without_spot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An R11 physical-original flag cannot run in a LINEAR-only scope."""
    monkeypatch.setenv("CRIPTA_R11_OPTIONAL_ORIGINAL_FRAMES", "1")
    union = parse_explicit_source_manifest(
        _p90_minimal_manifest(), native_symbols=P90,
    )
    with pytest.raises(SourceManifestInvalid, match="R11_ORIGINAL_FRAME_SPOT_REQUIRED"):
        source.run_source_union(
            Mock(), p90_symbols=P90, union=union,
            producer_release_commit="e" * 40, publish_seconds=True,
        )


@pytest.mark.parametrize(("fault", "recover"), [
    (queue.Full(), True),
    (websocket.WebSocketConnectionClosedException("source disconnect"), True),
    (ValueError("bad provider frame"), False),
])
def test_required_linear_epoch_gap_reconnect_is_typed_for_existing_owner(
    monkeypatch: pytest.MonkeyPatch, fault: Exception, recover: bool,
) -> None:
    """The actual union owner must write GAP before outer native retry.

    There is no second writer, invented provider cursor, DB connection,
    real socket, Entry/Exit or financial action in this fixture.
    """
    union = parse_explicit_source_manifest(
        _p90_minimal_manifest(), native_symbols=P90,
    )
    monkeypatch.setattr(
        source, "_closed_repair_windows",
        lambda _union, *, native_symbols: (),
    )
    monkeypatch.setattr(
        source, "r11_optional_original_frames_enabled", lambda: False,
    )
    previous: list[str] = []
    states: list[str] = []

    class FailedSocket:
        def recv(self) -> str:
            raise fault

        def send(self, _raw: str) -> None:
            raise AssertionError("no outbound producer action in this fixture")

        def close(self) -> None:
            previous.append("SOCKET_CLOSED")

    monkeypatch.setattr(
        source, "_connect_subscribe",
        lambda *, product, union: (FailedSocket(), []),
    )
    monkeypatch.setattr(native, "uuid4", lambda: SimpleNamespace(hex="a" * 32))
    monkeypatch.setattr(native, "_new_r09_postfill_mirror", lambda _symbols: None)
    monkeypatch.setattr(native, "_session_start",
                        lambda _db, session: previous.append("START:" + session))
    monkeypatch.setattr(native, "_session_gap",
                        lambda _db, session, reason: previous.append("GAP:" + reason))
    monkeypatch.setattr(native, "_status",
                        lambda state, **_kw: states.append(state))
    monkeypatch.setattr(
        source, "persist_public_source_quality_events",
        lambda _db, **_kw: 0,
    )
    if recover:
        with pytest.raises(
            native.NativeSourceInputUnverified,
            match="NATIVE_SOURCE_REQUIRED_LINEAR_RECONNECT_AFTER_GAP",
        ):
            source.run_source_union(
                Mock(), p90_symbols=P90, union=union,
                producer_release_commit="a" * 40, publish_seconds=False,
            )
    else:
        with pytest.raises(
            PublicSourceSecondUnavailable,
            match="PUBLIC_FEED_TRANSPORT_FAILED:"
                  "PUBLIC_LINEAR_TRANSPORT_FATAL_VALUEERROR",
        ):
            source.run_source_union(
                Mock(), p90_symbols=P90, union=union,
                producer_release_commit="a" * 40, publish_seconds=False,
            )
    assert previous.count("GAP:PublicSourceSecondUnavailable") == 1
    assert previous[0] == "START:" + "a" * 32
    assert previous[-1] == "SOCKET_CLOSED"
    assert states[-1] == "RECONNECTING"


def test_required_linear_reconnect_never_whitelists_unknown_or_mixed_errors() -> None:
    from operations.monitoring.public_market_source_union_capture import (
        _recoverable_required_linear_transport_gap,
    )
    known = (
        "PUBLIC_FEED_TRANSPORT_FAILED:PUBLIC_LINEAR_TRANSPORT_FATAL_FULL"
    )
    assert _recoverable_required_linear_transport_gap(
        PublicSourceSecondUnavailable(known)
    )
    for bad in (
        "PUBLIC_FEED_TRANSPORT_FAILED:PUBLIC_LINEAR_TRANSPORT_FATAL_VALUEERROR",
        known + ",PUBLIC_LINEAR_TRANSPORT_FATAL_OSERROR",
        "PUBLIC_FEED_TRANSPORT_FAILED:PUBLIC_LINEAR_TRANSPORT_FATAL_TYPEERROR",
        "PUBLIC_FEED_EPOCH_INVALID",
    ):
        assert not _recoverable_required_linear_transport_gap(
            PublicSourceSecondUnavailable(bad)
        )



def test_db_demand_owner_reuses_lock_and_changes_epoch_without_static_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = MagicMock()
    connection.__enter__.return_value = connection
    monkeypatch.setattr(native.psycopg, "connect", lambda *_a, **_kw: connection)
    lock = Mock()
    monkeypatch.setattr(native, "_acquire_exclusive_producer", lock)
    monkeypatch.setattr(native, "_enable_source_union_autocommit", Mock())
    monkeypatch.setattr(native, "_status", Mock())
    monkeypatch.setattr(native.signal, "signal", Mock())
    monkeypatch.setattr(native.os, "umask", Mock())
    monkeypatch.setattr(native, "RELEASE", "a" * 40)
    monkeypatch.setattr(native, "stopping", False)
    monkeypatch.setattr(native, "_DB_DEMAND_FLAG", "1")
    monkeypatch.setattr(native, "_KLINE_CAPTURE_FLAG", "0")
    monkeypatch.setattr(native, "_UNION_CAPTURE_FLAG", "0")
    monkeypatch.setattr(native, "_PUBLICATION_FLAG", "1")
    monkeypatch.setattr(native, "_R11_MAYAK_ANCHORS_FLAG", "0")
    monkeypatch.setattr(native, "_R09_POSTFILL_BROKER_FLAG", "DISABLED")
    monkeypatch.setattr(native, "_UNION_MANIFEST_FILE", "/not/a/manifest")

    def demand(symbol: str) -> Demand:
        return Demand(
            "STRATEGY", symbol, "1", PhysicalKey(
                BYBIT_PUBLIC_MARKET_SOURCE_ID, bybit_instrument_id("linear", symbol),
                "public_trade.v1", "event",
            ), symbol, "LINEAR", 0, 15, "native_event", "original",
        )

    first, second = Inventory((demand("BTCUSDT"),), ()), Inventory((demand("ETHUSDT"),), ())
    snapshots = iter((first, second, second))
    monkeypatch.setattr(native, "load_inventory", lambda _: next(snapshots))
    received: list[tuple[str, ...]] = []

    def capture(_connection: object, **kwargs: object) -> None:
        symbols = kwargs["p90_symbols"]
        assert isinstance(symbols, tuple)
        received.append(symbols)
        refresh = kwargs["demand_reconfigure"]
        assert callable(refresh)
        if len(received) == 1:
            assert refresh()
        else:
            native.stopping = True

    monkeypatch.setattr(source, "run_source_union", capture)
    assert native.main() == 0
    assert received == [("BTCUSDT",), ("ETHUSDT",)]
    lock.assert_called_once_with(connection)

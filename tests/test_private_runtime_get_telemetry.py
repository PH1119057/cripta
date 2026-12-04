"""Execute actual Private Runtime GET and telemetry code, without live credentials."""
from __future__ import annotations

import ast
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from typing import ParamSpec, TypeVar

import pytest

from bybit_workbench.universal_exit.p90l90_real_recovery_account import (
    P90RealRecoveryAccountUnverified,
)

SOURCE = Path("operations/connectivity/private_runtime.py")


class FakeResponse:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, *_args):
        return json.dumps(self.payload).encode()


@pytest.fixture
def worker(monkeypatch):
    tree = ast.parse(SOURCE.read_text())
    names = {
        "_private_read_error", "_private_read_emit", "_private_read_operation",
        "_private_get_result", "api_get", "_complete_exchange_inventory",
        "ExchangeReadUnavailable",
    }
    body = [
        ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
    ]
    for node in tree.body:
        if (
            (isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names)
            or (
                isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id in {"_ReadP", "_ReadR"}
                    for target in node.targets
                )
            )
            or (
                isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                and node.target.id.startswith("_READ_TRACE_")
            )
        ):
            body.append(node)
    scope = {
        "__name__": "private_get_fixture", "hashlib": hashlib, "hmac": hmac,
        "json": json, "os": os, "re": re, "time": time, "urllib": urllib,
        "ContextVar": ContextVar, "wraps": wraps, "Callable": Callable,
        "ParamSpec": ParamSpec, "TypeVar": TypeVar,
        "TRADING_ACCOUNT_ID": "ta-" + "a" * 32,
        "_is_sub_private_worker": lambda: False,
        "SIGNED_READ_RECV_WINDOW": "10000", "SIGNED_READ_TIMEOUT_SECONDS": 5.0,
        "REST_URL": "https://fixture.invalid",
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])),
                 str(SOURCE), "exec"), scope)
    events = []

    def emit(event, **fields):
        events.append({"event": event, **fields})

    scope["_actual_emit"] = scope["_private_read_emit"]
    monkeypatch.setitem(scope, "_private_read_emit", emit)
    return scope, events


def test_exact_get_completion_and_each_pagination_request(worker, monkeypatch):
    scope, events = worker
    payloads = iter([
        {"retCode": 0, "result": {"list": [{"x": 1}], "nextPageCursor": "PRIVATE_CURSOR"}},
        {"retCode": 0, "result": {"list": [{"x": 2}], "nextPageCursor": ""}},
    ])
    calls = []

    def open_url(request, timeout):
        calls.append((request.full_url, timeout))
        return FakeResponse(next(payloads))

    monkeypatch.setattr(urllib.request, "urlopen", open_url)
    result = scope["_complete_exchange_inventory"](
        "/v5/position/list", {"category": "linear"}, "PRIVATE_KEY", "PRIVATE_SECRET",
    )
    assert result == [{"x": 1}, {"x": 2}]
    gets = [e for e in events if e["event"] == "BYBIT_GET_COMPLETE"]
    assert [e["page"] for e in gets] == [1, 2]
    assert [e["cursor_present"] for e in gets] == [False, True]
    assert [e["attempts"][0]["has_more"] for e in gets] == [True, False]
    assert len({e["request_id"] for e in gets}) == 2
    assert all(e["elapsed_ms"] >= 0 and e["attempts"][0]["elapsed_ms"] >= 0 for e in gets)
    assert all(e["attempts"][0]["ret_code"] == 0 for e in gets)
    assert len(calls) == 2 and all(t == 5.0 for _, t in calls)
    assert "PRIVATE_" not in json.dumps(events)


def test_signed_retry_records_both_attempts_and_keeps_existing_policy(worker, monkeypatch):
    scope, events = worker
    payloads = iter([{"retCode": 10002}, {"retCode": 0, "result": {"list": []}}])
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: FakeResponse(next(payloads)))
    monkeypatch.setitem(scope, "fresh_bybit_time_calibration",
                        lambda: SimpleNamespace(now_ms=lambda: int(time.time() * 1000)))
    result, elapsed = scope["api_get"]("/v5/order/realtime", {}, "k", "s")
    assert result["retCode"] == 0 and elapsed >= 0
    entry = events[-1]
    assert entry["event"] == "BYBIT_GET_COMPLETE"
    assert [a["ret_code"] for a in entry["attempts"]] == [10002, 0]
    assert [a["outcome"] for a in entry["attempts"]] == ["TIMESTAMP_RETRY", "OK"]
    assert entry["calibration_ms"] >= 0


@pytest.mark.parametrize("failure", [
    TimeoutError("PRIVATE_MESSAGE"),
    urllib.error.URLError(TimeoutError("PRIVATE_MESSAGE")),
    urllib.error.HTTPError("https://fixture.invalid/PRIVATE_URL", 429,
                           "PRIVATE_MESSAGE", {}, None),
])
def test_transport_failure_is_logged_without_changing_exception(worker, monkeypatch, failure):
    scope, events = worker
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise failure

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(scope["ExchangeReadUnavailable"]) as caught:
        scope["api_get"]("/v5/order/realtime", {}, "PRIVATE_KEY", "PRIVATE_SECRET")
    assert caught.value.__cause__ is failure and len(calls) == 1
    event = events[-1]
    assert event["outcome"] == "ERROR"
    assert event["attempts"][0]["error"]["class"] == type(failure).__name__
    if isinstance(failure, urllib.error.HTTPError):
        assert event["attempts"][0]["error"]["http_status"] == 429
    assert "PRIVATE_" not in json.dumps(events)


def test_non_timestamp_rejection_is_not_retried(worker, monkeypatch):
    scope, events = worker
    calls = []

    def open_url(*args, **kwargs):
        calls.append(1)
        return FakeResponse({"retCode": 10006, "retMsg": "PRIVATE_MESSAGE"})

    monkeypatch.setattr(urllib.request, "urlopen", open_url)
    payload, _ = scope["api_get"]("/v5/position/list", {}, "k", "s")
    assert payload["retCode"] == 10006 and len(calls) == 1
    assert events[-1]["outcome"] == "REJECTED"
    assert events[-1]["attempts"][0]["ret_code"] == 10006
    assert "PRIVATE_MESSAGE" not in json.dumps(events)


def test_proof_failure_preserves_exact_allowlisted_reason_and_correlation(worker, monkeypatch):
    scope, events = worker
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: FakeResponse({"retCode": 0}))
    code = "P90_REAL_RECOVERY_ACCOUNT_GENERATION_UNVERIFIED"

    @scope["_private_read_operation"]("RECOVERY")
    def proof():
        scope["api_get"]("/v5/position/list", {}, "k", "s")
        raise P90RealRecoveryAccountUnverified(code)

    with pytest.raises(P90RealRecoveryAccountUnverified, match=code):
        proof()
    get, operation = events
    assert operation["event"] == "PRIVATE_READ_OPERATION_COMPLETE"
    assert operation["error"]["code"] == code
    assert operation["operation_id"] == get["operation_id"]
    scope["api_get"]("/v5/position/list", {}, "k", "s")
    assert events[-1]["operation_id"] is None


def test_repeated_cursor_has_explicit_terminal_reason(worker, monkeypatch):
    scope, events = worker
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: FakeResponse(
        {"retCode": 0, "result": {"list": [], "nextPageCursor": "PRIVATE_CURSOR"}},
    ))
    with pytest.raises(scope["ExchangeReadUnavailable"], match="repeated pagination"):
        scope["_complete_exchange_inventory"]("/v5/position/list", {}, "k", "s")
    assert events[-1]["event"] == "BYBIT_INVENTORY_REFUSED"
    assert events[-1]["code"] == "REPEATED_CURSOR"
    assert events[-1]["page"] == 2
    assert "PRIVATE_CURSOR" not in json.dumps(events)


def test_recovery_pages_are_numbered_and_calibration_has_parent(worker, monkeypatch):
    scope, events = worker
    payloads = iter([
        {"retCode": 0, "result": {"nextPageCursor": "PRIVATE_CURSOR"}},
        {"retCode": 10002},
        {"retCode": 0},
    ])
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: FakeResponse(next(payloads)))
    monkeypatch.setitem(scope, "safety_api_get",
                        lambda *a, **k: ({"retCode": 0}, 1.0))

    def calibrate():
        scope["api_get"]("/v5/market/time", {})
        return SimpleNamespace(now_ms=lambda: int(time.time() * 1000))

    monkeypatch.setitem(scope, "fresh_bybit_time_calibration", calibrate)

    @scope["_private_read_operation"]("RECOVERY")
    def proof():
        scope["api_get"]("/v5/position/list", {}, "k", "s")
        scope["api_get"]("/v5/position/list", {"cursor": "PRIVATE_CURSOR"}, "k", "s")

    proof()
    first, clock, second, operation = events
    assert first["page"] == 1 and second["page"] == 2
    assert clock["page"] is None and clock["parent_request_id"] == second["request_id"]
    assert first["operation_id"] == second["operation_id"] == operation["operation_id"]
    assert "PRIVATE_CURSOR" not in json.dumps(events)


def test_actual_journal_record_includes_elapsed_delay_and_survives_sink_error(worker, monkeypatch):
    scope, _ = worker
    writes = []

    def write(fd, raw):
        assert fd == 2
        writes.append(raw)
        return len(raw)

    monkeypatch.setitem(scope, "os", SimpleNamespace(getpid=lambda: 42, write=write))
    monkeypatch.setitem(scope, "_private_read_emit", scope["_actual_emit"])

    def open_url(*args, **kwargs):
        time.sleep(0.02)
        return FakeResponse({"retCode": 0, "retMsg": "PRIVATE_MESSAGE"})

    monkeypatch.setattr(urllib.request, "urlopen", open_url)
    result, elapsed = scope["api_get"]("/v5/position/list", {}, "PRIVATE_KEY", "PRIVATE_SECRET")
    assert result["retCode"] == 0 and elapsed >= 20
    assert len(writes) == 1 and writes[0].endswith(b"\n")
    data = json.loads(writes[0])
    assert data["event"] == "BYBIT_GET_COMPLETE" and data["account"] == "MAIN"
    assert data["elapsed_ms"] >= 20 and data["attempts"][0]["elapsed_ms"] >= 20
    assert data["pid"] == 42 and data["started_at_ms"] <= data["at_ms"]
    assert b"PRIVATE_" not in writes[0]

    def broken_write(*args):
        raise OSError("journal unavailable")

    monkeypatch.setitem(scope, "os", SimpleNamespace(getpid=lambda: 42, write=broken_write))
    result, _ = scope["api_get"]("/v5/position/list", {}, "k", "s")
    assert result["retCode"] == 0

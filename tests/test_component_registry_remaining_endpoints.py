"""Synthetic cross-endpoint replay for the remaining directed P90 lanes.

The historical snapshots are exact Git blobs, not reconstructed implementations.
No production socket, account, database or Exchange request is used here.
"""
from __future__ import annotations

import ast
import hashlib
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from test_p90l90_real_exit_execution import ACCOUNT_MAIN, ACCOUNT_SUB, _sink
from test_p90l90_real_observation import _scope
from test_p90l90_real_postfill_source_broker import EPOCH, SHA, _market
from test_r06_entry_publication_reader_470 import OBSERVED, RELEASE, FakePG

from bybit_workbench.exchange_position_identity import exchange_position_key
from bybit_workbench.market_data import entry_publication_reader
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from bybit_workbench.universal_exit.p90l90_exchange_safety import (
    P90RealExchangeSafetyBlock,
    p90_real_exchange_position_key,
)
from bybit_workbench.universal_exit.p90l90_real_position_provider import (
    P90RealPositionOwnershipUnverified,
    P90RealPositionProvider,
)
from operations.connectivity import (
    p90_r06_exit_owner,
    p90l90_real_postfill_source_client,
    universal_entry_consumer,
)
from operations.monitoring import p90l90_real_postfill_source_broker

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "operations/connectivity/private_runtime.py"
ENTRY = ROOT / "operations/connectivity/universal_entry_consumer.py"
_FIXTURES = {
    "entry_consumer": "bd3c02b0fdcd2592ea0b38a1c8f91fda876d8ea2",
    "entry_publication": "5761520f0aa965192a4f03576e1d57d19b85862f",
    "market_publication": "56a7717cc0a4742bc3a6f5f30d6afa2ae4dbd0cd",
}


def legacy_bytes(name):
    raw = (ROOT / "tests/fixtures" / f"p90_remaining_{name}_legacy.py.txt").read_bytes()
    header = f"blob {len(raw)}\0".encode()
    assert hashlib.sha1(header + raw).hexdigest() == _FIXTURES[name]
    return raw


def legacy_market_module(monkeypatch, name):
    assert name in {"entry_publication", "market_publication"}
    module_name = "bybit_workbench.market_data._registry_legacy_" + name
    module = ModuleType(module_name)
    module.__package__ = "bybit_workbench.market_data"
    monkeypatch.setitem(sys.modules, module_name, module)
    exec(compile(legacy_bytes(name), module_name, "exec"), module.__dict__)
    return module


def _definition(raw, name):
    matches = [node for node in ast.parse(raw).body
               if isinstance(node, ast.FunctionDef) and node.name == name]
    assert len(matches) == 1
    return matches[0]


def _load_function(raw, name, namespace):
    future = ast.parse("from __future__ import annotations").body[0]
    code = ast.Module(body=[future, _definition(raw, name)], type_ignores=[])
    env = dict(namespace)
    exec(compile(ast.fix_missing_locations(code), "<exact-endpoint-test>", "exec"), env)
    return env[name]


def legacy_entry_publish():
    return _load_function(legacy_bytes("entry_consumer"), "_publish_command",
                          vars(universal_entry_consumer))


def private_queue_sql():
    worker = _definition(PRIVATE.read_bytes(), "command_worker_loop")
    matches = [
        node.args[0].value for node in ast.walk(worker)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute" and node.args
        and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
        and "SELECT command_id,command_type,symbol,payload_json" in node.args[0].value
        and "WHERE state='queued'" in node.args[0].value
    ]
    assert len(matches) == 1
    return matches[0]


def test_entry_both_workers_use_the_actual_reviewed_publisher_and_queue():
    old, new = legacy_bytes("entry_consumer"), ENTRY.read_bytes()
    for name in ("_publish_command", "_publish_command_after_r07_recheck"):
        assert ast.dump(_definition(old, name)) == ast.dump(_definition(new, name))
    query = private_queue_sql()
    assert "trading_account_id=%s" in query and "identity_status='PROVEN'" in query
    assert "state='queued'" in query


@pytest.mark.parametrize("sub", [False, True])
@pytest.mark.parametrize("fault", ["none", "account", "decision", "observation", "expiry", "flat"])
def test_exit_publisher_payload_reaches_actual_private_reader(monkeypatch, sub, fault):
    sink, _, _, position, plan, evaluation = _sink(monkeypatch, sub=sub)
    prepared = sink(evaluation, position, plan)
    assert prepared is not None
    payload = dict(prepared.payload)
    account = position.trading_account_id
    assert account == (ACCOUNT_SUB if sub else ACCOUNT_MAIN)
    owner = (
        position.strategy_position_id, position.account_ref, position.exchange_position_key,
        position.position_idx, position.strategy_id, position.strategy_version,
        position.strategy_config_fingerprint, position.exit_plan_fingerprint,
        position.symbol, "Buy", "OPEN",
    )
    decision = evaluation.decision
    assert decision is not None
    observation = evaluation.observation.observation_id

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return decision.decided_at + timedelta(milliseconds=20)

    class DB:
        def execute(self, sql, params):
            if "FROM runtime.position_ownership" in sql:
                assert params == (position.strategy_position_id, account)
                result = owner
            elif "FROM strategy_exit.exit_decisions" in sql:
                assert params == (position.strategy_position_id,)
                result = ("foreign" if fault == "decision" else decision.exit_decision_id,
                          observation)
            else:
                assert "FROM strategy_exit.exit_observations" in sql
                assert params == (position.strategy_position_id,)
                result = ("foreign" if fault == "observation" else observation,)
            return SimpleNamespace(fetchone=lambda: result)

    raw_position = {"positionIdx": 0, "side": "Buy", "size": str(position.actual_qty)}
    signed = {"result": {"list": [] if fault == "flat" else [raw_position]}}
    if fault == "account":
        payload["trading_account_id"] = ACCOUNT_MAIN if sub else ACCOUNT_SUB
    if fault == "expiry":
        payload["expires_at"] = (decision.decided_at - timedelta(seconds=1)).isoformat()
    read = _load_function(PRIVATE.read_bytes(), "_universal_exit_position", {
        "datetime": Clock, "UTC": UTC, "Decimal": Decimal,
        "TRADING_ACCOUNT_ID": account,
        "p90_real_exchange_position_key": p90_real_exchange_position_key,
    })
    kwargs = dict(payload=payload, symbol=position.symbol, positions_payload=signed)
    if fault == "none":
        assert read(DB(), **kwargs) == raw_position
    elif fault == "account":
        with pytest.raises(P90RealExchangeSafetyBlock, match="EXACT_ACCOUNT"):
            read(DB(), **kwargs)
    else:
        reasons = {"decision": "DECISION_SUPERSEDED", "observation": "OBSERVATION_SUPERSEDED",
                   "expiry": "REQUEST_EXPIRED", "flat": "EXCHANGE_POSITION_NOT_FOUND"}
        with pytest.raises(RuntimeError, match=reasons[fault]):
            read(DB(), **kwargs)


@pytest.mark.parametrize("sub", [False, True])
@pytest.mark.parametrize("protected", [True, False])
def test_position_provider_reads_real_loader_and_immutable_plan(sub, protected):
    position, plan, *_ = _scope(sub=sub)
    fields = (
        "account_ref", "exchange_position_key", "position_idx", "strategy_id",
        "strategy_version", "strategy_config_fingerprint", "strategy_activation_id",
        "signal_id", "strategy_attempt_id", "entry_decision_id", "entry_execution_request_id",
        "entry_plan_fingerprint", "exit_plan_fingerprint", "entry_command_id", "symbol",
        "actual_avg_fill", "actual_qty", "fill_at", "strategy_execution_binding_id",
        "execution_leg", "trading_account_id", "identity_status",
    )
    row = {key: getattr(position, key) for key in fields}
    row.update({
        "position_id": position.strategy_position_id, "state": "OPEN", "side": "Buy",
        "initial_protection_confirmed_at": (
            position.initial_protection_confirmed_at if protected else None
        ),
        "exit_plan_version": plan.exit_plan_version, "current_position_payload": None,
        "plan_json": {
            "strategy_id": plan.strategy_id, "strategy_version": plan.strategy_version,
            "strategy_config_fingerprint": plan.strategy_config_fingerprint,
            "exit_plan_fingerprint": plan.exit_plan_fingerprint,
            "exit_policy": plan.exit_policy.to_dict(),
            "protection_policy": plan.protection_policy.to_dict(),
            "emergency_policy": plan.emergency_policy.to_dict(),
        },
    })

    class DB:
        def execute(self, sql, params):
            if "JOIN strategy_entry.exit_plans" in sql:
                assert params == (position.strategy_position_id,)
                return SimpleNamespace(fetchone=lambda: row)
            assert "FROM runtime.position_ownership" in sql
            assert params == (position.symbol, position.trading_account_id)
            return SimpleNamespace(fetchall=lambda: [row])

    provider = P90RealPositionProvider(DB(), account_by_strategy={
        MAIN_ID: "ta-main", SUB_ID: "ta-sub",
    })
    if protected:
        assert provider(position.symbol) == ((position, plan),)
    else:
        with pytest.raises(P90RealPositionOwnershipUnverified, match="PROTECTION"):
            provider(position.symbol)


@pytest.mark.parametrize("fault", ["none", "nonce", "account", "epoch", "stale", "gap", "blocked"])
def test_postfill_actual_provider_window_and_consumer_frame(monkeypatch, fault):
    mirror, position, now = _market()
    position = replace(
        position, trading_account_id=ACCOUNT_MAIN,
        exchange_position_key=exchange_position_key(ACCOUNT_MAIN, position.symbol, 0),
    )
    broker = p90l90_real_postfill_source_broker
    client = p90l90_real_postfill_source_client
    window = broker.build_source_window(
        mirror=mirror, position=position, source_commit=SHA,
        source_epoch_id=EPOCH, evidence_epoch_id=EPOCH, at=now,
    )

    class Stream:
        data = b""

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def settimeout(self, _timeout):
            pass

        def connect(self, address):
            assert address == broker._ADDRESS

        def sendall(self, frame):
            request = json.loads(frame)
            position_id, account, symbol, nonce = broker.checked_request(
                request, source_epoch_id=EPOCH,
            )
            assert (position_id, account, symbol) == (
                position.strategy_position_id, ACCOUNT_MAIN, position.symbol,
            )
            body = {"version": 1, "status": "VERIFIED", "nonce": nonce,
                    "position_id": position_id, "trading_account_id": account,
                    "source_epoch_id": EPOCH, "window": broker.window_to_wire(window)}
            if fault == "nonce":
                body["nonce"] = "0" * 32
            elif fault == "account":
                body["trading_account_id"] = ACCOUNT_SUB
            elif fault == "epoch":
                body["source_epoch_id"] = "p90-real-epoch-" + "c" * 40
            elif fault == "stale":
                body["window"]["covered_through"] = (now - timedelta(seconds=10)).isoformat()
            elif fault == "gap":
                body["window"]["complete_native_window"] = False
            elif fault == "blocked":
                body.pop("window")
                body.update(status="BLOCKED", reason_code="P90_REAL_MARKET_SOURCE_UNVERIFIED")
            self.data = broker._frame(body)

        def recv(self, size):
            result, self.data = self.data[:size], self.data[size:]
            return result

    monkeypatch.setattr(client, "socket", SimpleNamespace(AF_UNIX=1, SOCK_STREAM=1,
                                                          socket=lambda *_: Stream()))
    monkeypatch.setattr(client, "peer_same_runtime_uid", lambda _: True)
    kwargs = dict(position=position, source_epoch_id=EPOCH, source_commit=SHA)
    if fault == "none":
        assert client.read_real_postfill_source_window(**kwargs) == window
    else:
        with pytest.raises(client.P90RealPostfillSourceClientUnverified):
            client.read_real_postfill_source_window(**kwargs)


@pytest.mark.parametrize("legacy", [False, True])
def test_native_closed_consumer_exact_installed_reader(monkeypatch, legacy):
    reader = (legacy_market_module(monkeypatch, "entry_publication")
              if legacy else entry_publication_reader)
    args = dict(observed_at=OBSERVED, accepted_producer_commits=frozenset({RELEASE}),
                max_publication_age=timedelta(seconds=5), symbols=("LTCUSDT",), intervals=("5",))
    pin = reader.read_entry_publication_pin(FakePG(), **args)
    assert pin.publication_id == 1234 and pin.producer_release_commit == RELEASE
    assert pin.native_watermarks["LTCUSDT"]["exec_id"] == "provider-row-LTCUSDT"
    assert set(pin.closed_refs["LTCUSDT"]) == {"5"}
    db = FakePG()
    db.original_matches = 0
    with pytest.raises(reader.EntryPublicationUnavailable):
        reader.read_entry_publication_pin(db, **args)
    boundary = datetime.fromisoformat(pin.closed_refs["LTCUSDT"]["5"])
    for age in (0, 14, 15):
        point = replace(pin, as_of_second=boundary + timedelta(seconds=age))
        assert p90_r06_exit_owner._pinned_closed_5m_is_settling(point, "LTCUSDT") == (age < 15)

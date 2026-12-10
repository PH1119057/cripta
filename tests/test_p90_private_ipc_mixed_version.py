"""Mixed-version synthetic IPC checks; no signed Bybit or production proof."""
from __future__ import annotations

import hashlib
import socket
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import pytest
from test_p90l90_real_private_ipc import _scope_for_account

from bybit_workbench.universal_entry.p90l90_real_source_epoch_start import (
    P90RealSignedFlatAccount,
)
from bybit_workbench.universal_exit import p90l90_real_flat_account as flat
from bybit_workbench.universal_exit import p90l90_real_private_ipc as current
from bybit_workbench.universal_exit.p90l90_real_recovery_account import (
    P90RealRecoveryAccountUnverified,
    P90RealSignedRecoveryAccount,
)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux abstract AF_UNIX")
LEGACY_BLOB = "0749dc60de8f7609a2307e1fa55121d9875f618b"
CONNECTOR = "synthetic-mixed-version"
SAFE_CODE = "P90_REAL_FLAT_PRIVATE_WS_UNVERIFIED"


@pytest.fixture(scope="module")
def legacy():
    path = Path(__file__).with_name("fixtures") / "p90_private_ipc_legacy.py.txt"
    raw = path.read_bytes()
    assert hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest() == (
        LEGACY_BLOB
    )
    module = ModuleType("bybit_workbench.universal_exit._historical_private_ipc")
    module.__package__ = "bybit_workbench.universal_exit"
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def evidence(account):
    return P90RealSignedFlatAccount(
        trading_account_id=account, signed_uid="12345678",
        private_generation_id="synthetic-generation",
        source_ref="bybit:signed-flat-linear-usdt:exact-account",
        observed_at=datetime.now(UTC), open_positions=0, open_orders=0, pending_commands=0,
    )


@pytest.mark.parametrize("version", ["legacy", "current"])
@pytest.mark.parametrize("failure,code", [
    ("typed", SAFE_CODE),
    ("internal", "P90_REAL_FLAT_INTERNAL_UNVERIFIED"),
    ("foreign", "P90_REAL_FLAT_PRODUCER_ACCOUNT_MISMATCH"),
])
def test_mixed_client_provider_refusal_then_success(legacy, version, failure, code):
    """The actual new provider never returns positive evidence for its refusals."""
    account = "ta-" + uuid4().hex
    ready, running = threading.Event(), threading.Event()
    running.set()
    calls = []
    errors = []

    def handler():
        calls.append(1)
        if len(calls) == 2:
            if failure == "typed":
                raise flat.P90RealFlatAccountUnverified(code)
            if failure == "internal":
                raise RuntimeError("synthetic sensitive message")
            return evidence("ta-" + uuid4().hex)
        return evidence(account)

    def wrong_kind(_request):
        raise AssertionError("unexpected non-FLAT request")

    def serve():
        try:
            current.serve_private_proof(
                account=account, connector=CONNECTOR, handler=wrong_kind,
                flat_handler=handler, ready=ready.set, running=running.is_set,
            )
        except Exception as exc:
            errors.append(type(exc).__name__)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    module = legacy if version == "legacy" else current
    try:
        assert ready.wait(3), errors
        client = module.P90PrivateProofClient(
            account=account, connector=CONNECTOR, timeout_seconds=3,
        )
        assert client.read_flat_account().trading_account_id == account
        with pytest.raises(module.P90PrivateIpcUnverified) as error:
            client.read_flat_account()
        if version == "legacy":
            assert str(error.value) == "P90_PRIVATE_IPC_FLAT_RESPONSE_UNVERIFIED"
        else:
            assert isinstance(error.value, current.P90PrivateFlatBlocked)
            assert error.value.flat_code == code
        assert "synthetic sensitive message" not in str(error.value)
        assert client.read_flat_account().trading_account_id == account
        assert len(calls) == 3
    finally:
        running.clear()
        worker.join(timeout=4)
    assert not worker.is_alive() and not errors


@pytest.mark.parametrize("version", ["legacy", "current"])
@pytest.mark.parametrize("scenario", [
    "valid", "contradictory", "nonce", "account", "connector", "version",
    "stale", "future", "position", "order", "pending", "source", "blocked",
    "unknown-blocked", "extra-evidence", "missing-flat",
])
def test_mixed_client_envelope_matrix(legacy, version, scenario):
    """A local synthetic peer exercises both original client parsers."""
    account = "ta-" + uuid4().hex
    module = legacy if version == "legacy" else current
    errors = []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(current.private_ipc_address(account))
        server.listen(1)
        server.settimeout(4)

        def serve():
            try:
                stream, _ = server.accept()
                with stream:
                    stream.settimeout(3)
                    assert current.peer_same_runtime_uid(stream)
                    request = current._receive(stream)
                    nonce = current.checked_flat_request(
                        request, expected_account=account, expected_connector=CONNECTOR,
                    )
                    body = {
                        "version": 1, "nonce": nonce, "status": "VERIFIED",
                        "account": account, "connector": CONNECTOR,
                        "flat": current.flat_to_wire(evidence(account)),
                    }
                    changes = {
                        "nonce": {"nonce": "0" * 32 if nonce != "0" * 32 else "1" * 32},
                        "account": {"account": "ta-" + uuid4().hex},
                        "connector": {"connector": "foreign"}, "version": {"version": 2},
                        "contradictory": {"flat_error": SAFE_CODE},
                        "extra-evidence": {"evidence": {}},
                    }
                    body.update(changes.get(scenario, {}))
                    now = datetime.now(UTC)
                    nested = {
                        "stale": {"observed_at": (now - timedelta(minutes=1)).isoformat()},
                        "future": {"observed_at": (now + timedelta(minutes=1)).isoformat()},
                        "position": {"open_positions": 1}, "order": {"open_orders": 1},
                        "pending": {"pending_commands": 1}, "source": {"source_ref": "synthetic"},
                    }
                    if scenario in nested:
                        body["flat"].update(nested[scenario])
                    if scenario in ("blocked", "unknown-blocked", "missing-flat"):
                        body.pop("flat")
                    if scenario in ("blocked", "unknown-blocked"):
                        body.update(status="BLOCKED", flat_error=(
                            SAFE_CODE if scenario == "blocked" else "UNREVIEWED_CODE"
                        ))
                    stream.sendall(current._frame(body))
            except Exception as exc:
                errors.append(type(exc).__name__)

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        try:
            client = module.P90PrivateProofClient(
                account=account, connector=CONNECTOR, timeout_seconds=3,
            )
            # This is historical divergence evidence, NOT acceptance of a bad
            # frame by the target contract. The current client must refuse it.
            if scenario == "valid" or (version == "legacy" and scenario == "contradictory"):
                assert client.read_flat_account().trading_account_id == account
            else:
                with pytest.raises(module.P90PrivateIpcUnverified) as error:
                    client.read_flat_account()
                if version == "current" and scenario == "blocked":
                    assert error.value.flat_code == SAFE_CODE
                else:
                    assert not isinstance(error.value, current.P90PrivateFlatBlocked)
        finally:
            worker.join(timeout=5)
        assert not worker.is_alive() and not errors


@pytest.mark.parametrize("version", ["legacy", "current"])
@pytest.mark.parametrize("kind", ["TRADE", "CLOSED", "RECOVERY_POSITION", "RECOVERY"])
@pytest.mark.parametrize("failure", ["typed", "internal", "foreign", "stale"])
def test_mixed_position_and_recovery_provider(legacy, version, kind, failure):
    """Exercise the actual provider's other branches, not a FLAT substitute."""
    account = "ta-" + uuid4().hex
    position, cursor, scoped = _scope_for_account(account)
    connector = scoped.connector_id
    ready, running = threading.Event(), threading.Event()
    running.set()
    calls = []
    errors = []
    position_code = "P90_PRIVATE_IPC_POSITION_NOT_CURRENTLY_OPEN"
    recovery_code = "P90_REAL_RECOVERY_PRIVATE_WS_UNVERIFIED"

    def position_handler(request):
        assert kind != "RECOVERY" and request["kind"] == kind
        calls.append(kind)
        if len(calls) == 2:
            if failure == "typed":
                raise current.P90PrivateIpcUnverified(position_code)
            if failure == "internal":
                raise RuntimeError("synthetic sensitive position")
            if failure == "foreign":
                return replace(scoped, trading_account_id="ta-" + uuid4().hex)
            return replace(scoped, observed_at=datetime.now(UTC) - timedelta(minutes=1))
        return replace(scoped, observed_at=datetime.now(UTC))

    def recovery_handler():
        assert kind == "RECOVERY"
        calls.append(kind)
        if len(calls) == 2 and failure == "typed":
            raise P90RealRecoveryAccountUnverified(recovery_code)
        if len(calls) == 2 and failure == "internal":
            raise RuntimeError("synthetic sensitive recovery")
        result_account = (
            "ta-" + uuid4().hex if len(calls) == 2 and failure == "foreign" else account
        )
        observed = datetime.now(UTC)
        if len(calls) == 2 and failure == "stale":
            observed -= timedelta(minutes=1)
        return P90RealSignedRecoveryAccount(
            trading_account_id=result_account, signed_uid="12345678",
            private_generation_id="synthetic-recovery-generation",
            source_ref="bybit:signed-recovery-linear-usdt:exact-account",
            observed_at=observed,
            positions=({
                "symbol": position.symbol, "side": "Buy", "positionIdx": 0,
                "size": "0.1", "avgPrice": "100", "stopLoss": "90", "takeProfit": "105",
                "trailingStop": "0", "markPrice": "101",
            },),
            open_orders=0, pending_commands=0,
        )

    def serve():
        try:
            current.serve_private_proof(
                account=account, connector=connector, handler=position_handler,
                recovery_handler=recovery_handler, ready=ready.set, running=running.is_set,
            )
        except Exception as exc:
            errors.append(type(exc).__name__)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    module = legacy if version == "legacy" else current
    try:
        assert ready.wait(3), errors
        client = module.P90PrivateProofClient(
            account=account, connector=connector, timeout_seconds=3,
        )

        def read():
            if kind == "RECOVERY":
                return client.read_recovery_account()
            if kind == "TRADE":
                return client(position, replace(cursor, traded_at=datetime.now(UTC)))
            if kind == "CLOSED":
                return client.for_closed_boundary(position, datetime.now(UTC))
            return client.for_restart_recovery(position, datetime.now(UTC))

        first = read()
        assert first.trading_account_id == account
        if kind == "RECOVERY":
            assert len(first.positions) == 1
        else:
            assert first.exchange_position_key == position.exchange_position_key
            assert first.strategy_execution_binding_id == position.strategy_execution_binding_id
        with pytest.raises(module.P90PrivateIpcUnverified) as error:
            read()
        if failure == "typed":
            expected = recovery_code if kind == "RECOVERY" else position_code
            assert expected in str(error.value)
        elif failure == "internal":
            expected = (
                "P90_REAL_RECOVERY_INTERNAL_ERROR" if kind == "RECOVERY"
                else "P90_PRIVATE_IPC_POSITION_INTERNAL_UNVERIFIED"
            )
            assert expected in str(error.value)
        elif failure == "foreign":
            assert "INCOMPLETE_FRAME" in str(error.value)
        else:
            assert "STALE" in str(error.value)
        assert "synthetic sensitive" not in str(error.value)
        assert read().trading_account_id == account
        assert calls == [kind, kind, kind]
    finally:
        running.clear()
        worker.join(timeout=4)
    assert not worker.is_alive() and not errors

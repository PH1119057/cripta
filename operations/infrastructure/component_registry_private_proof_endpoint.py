"""Initial Private proof endpoint compatibility, not live financial readiness.

Run the exact byte-verified client and provider over an in-memory transport.
Independently read the two actual Linux listener owners; never connect to them.
The controller supplies its already verified immutable physical inventory.
"""
from __future__ import annotations

import inspect
import json
import os
import re
import socket
import struct
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import component_registry_private_proof_shadow as source

_KIND = "PRIVATE_PROOF_ENDPOINT_CONTRACT_SHADOW"
_ROUTES = {
    "cripta-private-runtime.service": "ta-2122c81ecff14f3b85b102db605212f7",
    "cripta-private-runtime@ta-853ac5fcd58185697396d33cd57459fa.service":
        "ta-853ac5fcd58185697396d33cd57459fa",
}
_UNITS = {
    "ENTRY_OBSERVER": "cripta-universal-entry-observer.service",
    "EXIT": "cripta-universal-exit-consumer.service",
    "GATEWAY": "cripta-dashboard.service",
}
_ACCOUNT = "ta-" + "e" * 32
_CONNECTOR = "synthetic-private-proof"
_POSITION_KINDS = ("TRADE", "CLOSED", "RECOVERY_POSITION")


def _need(ok: bool, reason: str) -> None:
    source._need(ok, "ENDPOINT_" + reason)


def _members(inventory, name):
    by = {m.component: m for m in inventory}
    _need(name in _UNITS and name in by and "PRIVATE_RUNTIME" in by, "MEMBERS")
    consumer, provider = by[name], by["PRIVATE_RUNTIME"]
    _need(len(consumer.processes) == 1 and consumer.processes[0].unit == _UNITS[name],
          "CONSUMER_PROCESS")
    _need(len(provider.processes) == 2
          and {p.unit for p in provider.processes} == set(_ROUTES), "WORKER_PROCESSES")
    return consumer, provider


def _process_point(proc: Path, process, uid: int) -> str:
    p = proc / str(process.pid)
    _need(p.stat().st_uid == uid, "PROCESS_UID")
    ticks = (p / "stat").read_text().rsplit(")", 1)[1].split()[19]
    _need(ticks == process.start_ticks, "PROCESS_REUSED")
    ns = os.readlink(p / "ns/net")
    _need(re.fullmatch(r"net:\[\d+\]", ns) is not None, "NETWORK_NAMESPACE")
    return ns


def _collect_listeners(proc: Path, inventory, name: str, uid: int) -> dict[str, Any]:
    consumer, provider = _members(inventory, name)
    cp = consumer.processes[0]
    try:
        ns = _process_point(proc, cp, uid)
        workers = {}
        for p in provider.processes:
            _need(_process_point(proc, p, uid) == ns, "NETWORK_NAMESPACE")
            root = proc / str(p.pid)
            address = "@cripta-p90-private-v1-" + _ROUTES[p.unit]
            rows = [line.split() for line in (root / "net/unix").read_text().splitlines()[1:]]
            matches = [r for r in rows if len(r) == 8 and r[7] == address
                       and r[3:6] == ["00010000", "0001", "01"]]
            _need(len(matches) == 1 and matches[0][6].isdigit(), "LISTENER")
            inode = matches[0][6]
            owns = False
            for fd in (root / "fd").iterdir():
                try:
                    owns |= os.readlink(fd) == "socket:[" + inode + "]"
                except FileNotFoundError:
                    continue
            _need(owns and _process_point(proc, p, uid) == ns, "LISTENER_OWNER")
            workers[p.unit] = {"pid": p.pid, "start_ticks": p.start_ticks, "inode": inode}
        _need(len({r["inode"] for r in workers.values()}) == 2
              and _process_point(proc, cp, uid) == ns, "LISTENER_SPLIT")
        return {"consumer_pid": cp.pid, "consumer_start_ticks": cp.start_ticks,
                "network_namespace": ns, "runtime_uid": uid, "workers": workers}
    except (OSError, ValueError, IndexError) as exc:
        raise source.PrivateProofShadowBlocked("PRIVATE_PROOF_SHADOW_ENDPOINT_PROC") from exc


def collect_listeners(inventory, name: str) -> dict[str, Any]:
    import pwd

    try:
        uid = pwd.getpwnam("cripta").pw_uid
    except KeyError as exc:
        raise source.PrivateProofShadowBlocked("PRIVATE_PROOF_SHADOW_ENDPOINT_ACTOR") from exc
    return _collect_listeners(Path("/proc"), inventory, name, uid)


def _load(raw: bytes, expected: str, suffix: str) -> ModuleType:
    # Only exact reviewed IPC modules, not arbitrary installed source or requests.
    _need(expected in (source._LEGACY, source._PROVIDER)
          and source._blob(raw) == expected, "IPC_BYTES")
    module = ModuleType("bybit_workbench.universal_exit._private_shadow_" + suffix)
    module.__package__ = "bybit_workbench.universal_exit"
    exec(compile(raw, "<reviewed-private-proof-" + suffix + ">", "exec"), module.__dict__)
    dependencies = {
        "StrategyPosition": "src/bybit_workbench/strategy_position.py",
        "TradeCursor": "src/bybit_workbench/universal_entry/transport_continuity.py",
        "P90RealSignedFlatAccount":
            "src/bybit_workbench/universal_entry/p90l90_real_source_epoch_start.py",
        "ScopedPrivatePositionEvidence":
            "src/bybit_workbench/universal_exit/p90l90_real_observation.py",
        "P90RealSignedRecoveryAccount": source._RECOVERY,
    }
    if expected == source._PROVIDER:
        dependencies["P90RealFlatAccountUnverified"] = source._FLAT
    for name, path in dependencies.items():
        loaded = inspect.getsourcefile(getattr(module, name))
        _need(loaded is not None and source._blob(Path(loaded).read_bytes())
              == source._PROVIDER_FILES[path], "PROBE_DEPENDENCY")
    return module


class _Stream:
    family = socket.AF_UNIX

    def __init__(self, payload: bytes = b"", send=None, *, wrong_peer=False):
        self.payload = payload
        self.sent = b""
        self.send = send
        self.wrong_peer = wrong_peer

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def settimeout(self, _):
        pass

    def connect(self, address):
        _need(address == "\0cripta-p90-private-v1-" + _ACCOUNT, "SYNTHETIC_ADDRESS")

    def getsockopt(self, level, option, size):
        _need((level, option, size) == (socket.SOL_SOCKET, socket.SO_PEERCRED, 12),
              "SYNTHETIC_PEER_REQUEST")
        uid = os.geteuid() + int(self.wrong_peer)
        return struct.pack("3i", 2, uid, os.getegid())

    def recv(self, size):
        result, self.payload = self.payload[:size], self.payload[size:]
        return result

    def sendall(self, data):
        self.sent += data
        if self.send is not None:
            self.payload = self.send(data)


class _Server(_Stream):
    def __init__(self, stream):
        super().__init__()
        self.stream = stream
        self.accepted = False

    def bind(self, address):
        self.connect(address)

    def listen(self, _):
        pass

    def accept(self):
        _need(not self.accepted, "SYNTHETIC_REPEAT")
        self.accepted = True
        return self.stream, ""


def _socket_for(instance):
    # Replace only the globals of two fresh, byte-verified modules. No actual
    # bind, connect, listener, Exchange or production process is exercised.
    def create(family, kind):
        _need((family, kind) == (socket.AF_UNIX, socket.SOCK_STREAM), "SYNTHETIC_FAMILY")
        return instance

    return SimpleNamespace(
        AF_UNIX=socket.AF_UNIX, SOCK_STREAM=socket.SOCK_STREAM,
        SOL_SOCKET=socket.SOL_SOCKET, SO_PEERCRED=socket.SO_PEERCRED, socket=create,
    )


def _cases(kind):
    common = ("valid", "typed", "internal", "foreign", "stale", "nonce",
              "connector", "account", "pending", "source", "wrong-peer")
    return (*common, "contradictory") if kind == "FLAT" else common


def _one(client, provider, kind, scenario):
    now = datetime.now(UTC)
    position = SimpleNamespace(
        trading_account_id=_ACCOUNT, strategy_position_id="synthetic-position",
        strategy_execution_binding_id="synthetic-binding", symbol="LTCUSDT",
        exchange_position_key="synthetic-key", position_idx=0,
        fill_at=now - timedelta(seconds=1),
    )
    cursor = client.TradeCursor(symbol=position.symbol, seq=1, exec_id="synthetic", traded_at=now)
    provider_calls = []
    typed = {
        "FLAT": "P90_REAL_FLAT_PRIVATE_WS_UNVERIFIED",
        "RECOVERY": "P90_REAL_RECOVERY_PRIVATE_WS_UNVERIFIED",
    }.get(kind, "P90_PRIVATE_IPC_POSITION_NOT_CURRENTLY_OPEN")
    errors = {
        "FLAT": provider.P90RealFlatAccountUnverified,
        "RECOVERY": provider.P90RealRecoveryAccountUnverified,
    }
    raw_position = {
        "symbol": position.symbol, "side": "Buy", "positionIdx": 0, "size": "0.1",
        "avgPrice": "100", "stopLoss": "90", "takeProfit": "105",
        "trailingStop": "0", "markPrice": "101",
    }

    def produce(actual_kind):
        _need(actual_kind == kind, "SYNTHETIC_KIND")
        provider_calls.append(actual_kind)
        if scenario == "typed":
            raise errors.get(kind, provider.P90PrivateIpcUnverified)(typed)
        if scenario == "internal":
            raise RuntimeError("synthetic-private-body")
        account = "ta-" + "f" * 32 if scenario == "foreign" else _ACCOUNT
        observed = datetime.now(UTC)
        if scenario == "stale":
            observed -= timedelta(minutes=1)
        if kind == "FLAT":
            return provider.P90RealSignedFlatAccount(
                trading_account_id=account, signed_uid="123", private_generation_id="synthetic",
                source_ref="bybit:signed-flat-linear-usdt:exact-account", observed_at=observed,
                open_positions=0, open_orders=0, pending_commands=0,
            )
        if kind == "RECOVERY":
            return provider.P90RealSignedRecoveryAccount(
                trading_account_id=account, signed_uid="123", private_generation_id="synthetic",
                source_ref="bybit:signed-recovery-linear-usdt:exact-account", observed_at=observed,
                positions=(raw_position,), open_orders=0, pending_commands=0,
            )
        return provider.ScopedPrivatePositionEvidence(
            trading_account_id=account, strategy_execution_binding_id="synthetic-binding",
            connector_id=_CONNECTOR, signed_provider_uid="123", generation_id="synthetic",
            exchange_position_key="synthetic-key", symbol=position.symbol, position_idx=0,
            observed_at=observed, source_ref="bybit:signed-position-list:exact-account",
            position=raw_position, tick_size=Decimal("0.01"), pending_exit_mutation=False,
        )

    def exchange(request):
        incoming = _Stream(request)
        server = _Server(incoming)
        provider.socket = _socket_for(server)
        provider.serve_private_proof(
            account=_ACCOUNT, connector=_CONNECTOR,
            handler=lambda req: produce(req["kind"]), running=lambda: not server.accepted,
            flat_handler=lambda: produce("FLAT"), recovery_handler=lambda: produce("RECOVERY"),
        )
        _need(provider_calls == [kind], "SYNTHETIC_PROVIDER_CALL")
        if not incoming.sent:
            _need(scenario == "foreign" and kind != "FLAT", "SYNTHETIC_EMPTY_RESPONSE")
            return b""
        body = json.loads(incoming.sent)
        result_key = {"FLAT": "flat", "RECOVERY": "recovery"}.get(kind, "evidence")
        error_key = {"FLAT": "flat_error", "RECOVERY": "recovery_error"}.get(kind, "proof_error")
        shared = {"version", "account", "connector", "nonce", "status"}
        if scenario in ("typed", "internal", "foreign"):
            _need(body["status"] == "BLOCKED" and set(body) == shared | {error_key},
                  "SYNTHETIC_PROVIDER_REFUSAL")
        else:
            _need(body["status"] == "VERIFIED" and set(body) == shared | {result_key},
                  "SYNTHETIC_PROVIDER_POSITIVE")
        if scenario == "nonce":
            body["nonce"] = "0" * 32 if body["nonce"] != "0" * 32 else "1" * 32
        if scenario == "connector":
            body["connector"] = "foreign"
        if scenario == "account":
            body["account"] = "foreign"
        if scenario == "pending":
            body[result_key]["pending_exit_mutation" if kind in _POSITION_KINDS
                             else "pending_commands"] = True
        if scenario == "source":
            body[result_key]["source_ref"] = "unverified"
        if scenario == "contradictory":
            body[error_key] = typed
        return provider._frame(body)

    stream = _Stream(send=exchange, wrong_peer=scenario == "wrong-peer")
    client.socket = _socket_for(stream)
    reader = client.P90PrivateProofClient(account=_ACCOUNT, connector=_CONNECTOR, timeout_seconds=3)
    try:
        if kind == "FLAT":
            result = reader.read_flat_account()
        elif kind == "RECOVERY":
            result = reader.read_recovery_account()
        elif kind == "TRADE":
            result = reader(position, cursor)
        elif kind == "CLOSED":
            result = reader.for_closed_boundary(position, now)
        else:
            result = reader.for_restart_recovery(position, now)
    except client.P90PrivateIpcUnverified as exc:
        _need(scenario != "valid" and "synthetic-private-body" not in str(exc),
              "SYNTHETIC_REFUSAL")
        if scenario == "typed":
            _need(typed in str(exc), "SYNTHETIC_TYPED_REFUSAL")
        if scenario == "wrong-peer":
            _need(not provider_calls and "PEER_NOT_VERIFIED" in str(exc), "SYNTHETIC_PEER")
        return "REFUSED"
    _need(scenario == "valid" and result.trading_account_id == _ACCOUNT,
          "SYNTHETIC_UNEXPECTED_ACCEPT")
    if kind == "FLAT":
        _need(result.open_positions == result.open_orders == result.pending_commands == 0,
              "SYNTHETIC_FLAT")
    elif kind == "RECOVERY":
        _need(result.positions == (raw_position,), "SYNTHETIC_RECOVERY")
    else:
        _need(result.exchange_position_key == position.exchange_position_key
              and result.strategy_execution_binding_id == position.strategy_execution_binding_id,
              "SYNTHETIC_POSITION")
    return "VERIFIED_FIXTURE"


def _expected_probe(name):
    return {kind: {case: "VERIFIED_FIXTURE" if case == "valid" else "REFUSED"
                   for case in _cases(kind)} for kind in source._KINDS[name]}


def _probe(name, client_raw, provider_raw, client_blob):
    _need("FLAT" not in source._KINDS[name] or client_blob == source._PROVIDER,
          "LEGACY_FLAT_PARSER_GAP")
    client = _load(client_raw, client_blob, "client")
    provider = _load(provider_raw, source._PROVIDER, "provider")
    return {kind: {case: _one(client, provider, kind, case) for case in _cases(kind)}
            for kind in source._KINDS[name]}


def attest_private_proof_endpoint(
    *, inventory, consumer, provider, receipt: bytes, installed_sources,
    reviewed_sources, observed_at: datetime, probe_runner=None,
) -> dict[str, Any]:
    from component_registry_backfill import inventory_digest

    diagnostic = source.attest_private_proof_sources(
        consumer=consumer, provider=provider, receipt=receipt,
        installed_sources=installed_sources, reviewed_sources=reviewed_sources,
        observed_at=observed_at,
    )
    name = consumer.component_id
    cp, pp = _members(inventory, name)
    _need(cp.release() == consumer and pp.release() == provider, "PHYSICAL_RELEASE")
    # The known gap is not a parity waiver. A hardened consumer is required.
    _need("FLAT" not in source._KINDS[name] or diagnostic["client_blob"] == source._PROVIDER,
          "LEGACY_FLAT_PARSER_GAP")
    before = collect_listeners(inventory, name)
    # The permanent controller supplies its fixed non-root sealed runner.
    # Direct in-process execution remains available for isolated tests only.
    if probe_runner is None:
        probe_runner = _probe
    result = probe_runner(
        name, installed_sources[(name, source._IPC)],
        installed_sources[(source._WORKERS[0], source._IPC)], diagnostic["client_blob"],
    )
    _need(result == _expected_probe(name), "PROBE")
    _need(collect_listeners(inventory, name) == before, "LISTENER_DRIFT")
    return {
        "evidence_kind": _KIND, "source": diagnostic,
        "inventory_sha256": inventory_digest(inventory),
        "listener": before, "probe": result, "probe_kind": "EXACT_CODE_SYNTHETIC_IN_MEMORY",
        "legacy_state": "COMPATIBLE", "directed_state": "COMPATIBLE",
        "signed_exchange_proof": "NOT_CHECKED_HERE", "trading_effect": "NONE",
        "activation_authority": False,
    }


def verify_private_proof_endpoints(plan, legacy, reviewed_lanes, evidence, inventory):
    from component_registry_backfill import inventory_digest

    scope = source.private_proof_lanes() & reviewed_lanes
    _need(not scope or bool(inventory), "INVENTORY")
    diagnostics = []
    seen = set()
    for row in evidence:
        _need(isinstance(row, Mapping) and isinstance(row.get("source"), Mapping), "FORMAT")
        diagnostic = row["source"]
        name = diagnostic.get("consumer")
        _need(isinstance(name, str) and (name, "private-proof") in scope
              and name not in seen, "SCOPE")
        _need("FLAT" not in source._KINDS[name]
              or diagnostic.get("client_blob") == source._PROVIDER, "LEGACY_FLAT_PARSER_GAP")
        _need(row.get("evidence_kind") == _KIND
              and row.get("inventory_sha256") == inventory_digest(inventory)
              and row.get("probe") == _expected_probe(name)
              and row.get("probe_kind") == "EXACT_CODE_SYNTHETIC_IN_MEMORY"
              and row.get("legacy_state") == row.get("directed_state")
              == legacy[(name, "private-proof")] == "COMPATIBLE"
              and row.get("signed_exchange_proof") == "NOT_CHECKED_HERE"
              and row.get("activation_authority") is False
              and row.get("trading_effect") == "NONE", "EVIDENCE")
        _need(row.get("listener") == collect_listeners(inventory, name), "LISTENER_DRIFT")
        diagnostics.append(diagnostic)
        seen.add(name)
    _need(seen == {name for name, _ in scope}, "ATTESTATION_COVERAGE")
    source.verify_private_proof_source_audit(plan, reviewed_lanes, tuple(diagnostics))

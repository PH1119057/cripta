"""Fixed independent read-only evidence for the remaining registry contracts.

Contract admission is not live order/fill acceptance. SQL is fixed, the child
uses the existing cripta peer actor, and no socket request reaches MarketSource
or Private Runtime. A dormant lane is reported separately from behavior proof.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

from component_registry_remaining_sources import (
    RemainingSourceBlocked,
    _SCOPE,
    _canonical,
    _read_source_bytes,
    require_synthetic_replay,
)

_ACCOUNTS = (
    ("MAIN", "p90l90_legacy_main_ltc_inj", "ta-2122c81ecff14f3b85b102db605212f7"),
    ("SUB", "p90l90_legacy_sub_dot_arb_apt", "ta-853ac5fcd58185697396d33cd57459fa"),
)
_SYMBOLS = ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")
_PIN = "src/bybit_workbench/market_data/entry_publication_reader.py"
_LOADER = "src/bybit_workbench/universal_exit/loader.py"
_POSITION = "src/bybit_workbench/universal_exit/p90l90_real_position_provider.py"
_SOURCES = "operations/infrastructure/component_registry_remaining_sources.py"
_MODULE = "operations/infrastructure/component_registry_remaining_live.py"
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_TABLES = {
    "runtime.trade_commands": (
        "command_id command_type symbol payload_json state requested_at_epoch_ms "
        "strategy_execution_binding_id execution_leg trading_account_id identity_status"
    ),
    "strategy_entry.execution_dispatches": (
        "execution_request_id command_id signal_id strategy_id strategy_version "
        "strategy_config_fingerprint entry_plan_fingerprint exit_plan_fingerprint "
        "capital_reservation_id exchange_position_slot_claim_id position_mode_state_ref payload"
    ),
    "runtime.capital_reservations": "reservation_id state pre_dispatch_expires_at",
    "runtime.position_ownership": (
        "position_id account_ref exchange_position_key trading_account_id "
        "strategy_execution_binding_id identity_status state actual_avg_fill actual_qty "
        "position_idx exit_plan_fingerprint initial_protection_evidence "
        "initial_protection_confirmed_at"
    ),
    "strategy_entry.exit_plans": "exit_plan_fingerprint plan_json",
    "runtime.effective_protection_evidence": (
        "strategy_position_id account_ref exchange_position_key position_idx "
        "evidence_source evidence"
    ),
    "strategy_exit.exit_decisions": (
        "exit_decision_id strategy_position_id observation_id exit_plan_fingerprint action_kind"
    ),
    "strategy_exit.execution_requests": (
        "execution_request_id exit_decision_id strategy_position_id trading_account_id "
        "requested_mutation expires_at identity_status"
    ),
    "strategy_exit.execution_dispatches": "execution_request_id command_id payload",
    "strategy_exit.exit_observations": "observation_id strategy_position_id",
    "analytics.market_publications": (
        "publication_id source_session_id producer_release_commit as_of_second native_watermarks "
        "closed_candle_watermarks closed_instrument_refs closed_instrument_coverage"
    ),
    "analytics.native_public_trade_source_events": (
        "source_session_id market_source_id instrument_id external_symbol frame_number "
        "frame_index exchange_sequence exec_id event_at"
    ),
    "analytics.native_public_trade_source_sessions": "source_session_id producer_release_commit",
    "analytics.closed_candles_effective": (
        "market_source_id instrument_id external_symbol product_category timeframe closed_at"
    ),
}


def _need(ok, reason):
    if not ok:
        raise RemainingSourceBlocked("REMAINING_LIVE_" + reason)


def inspect_schema(connection):
    """Check exact physical relation/column names, SELECT and idempotency keys."""
    result = {}
    for relation, columns in sorted(_TABLES.items()):
        found = connection.execute(
            """SELECT attname,format_type(atttypid,atttypmod),attnotnull
                 FROM pg_attribute WHERE attrelid=to_regclass(%s)
                  AND attnum>0 AND NOT attisdropped ORDER BY attname""", (relation,),
        ).fetchall()
        available = {row[0] for row in found}
        _need(set(columns.split()) <= available, "SCHEMA:" + relation)
        _need(connection.execute(
            "SELECT has_table_privilege(current_user,to_regclass(%s),'SELECT')",
            (relation,),
        ).fetchone() == (True,), "ACL:" + relation)
        result[relation] = hashlib.sha256(_canonical(found)).hexdigest()
    keys = {}
    for relation, required in (
        ("runtime.trade_commands", (("command_id",),)),
        ("strategy_entry.execution_dispatches", (("command_id",), ("execution_request_id",))),
    ):
        rows = connection.execute(
            """SELECT array_agg(a.attname::text ORDER BY k.ordinality)
                 FROM pg_constraint c
                 CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY k(attnum,ordinality)
                 JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum
                WHERE c.conrelid=to_regclass(%s) AND c.contype IN ('p','u')
                  AND c.convalidated GROUP BY c.oid""", (relation,),
        ).fetchall()
        actual = {tuple(row[0]) for row in rows}
        _need(set(required) <= actual, "KEY:" + relation)
        keys[relation] = [list(item) for item in required]
    return {"relations": result, "unique_keys": keys}


_ENTRY_SQL = """SELECT d.payload,c.payload_json,c.trading_account_id,
       c.strategy_execution_binding_id,c.execution_leg,d.execution_request_id,
       d.strategy_id,d.strategy_version,d.strategy_config_fingerprint,
       d.entry_plan_fingerprint,d.exit_plan_fingerprint,d.capital_reservation_id,
       d.exchange_position_slot_claim_id,d.position_mode_state_ref
  FROM strategy_entry.execution_dispatches d
  JOIN runtime.trade_commands c ON c.command_id=d.command_id
 WHERE d.strategy_id=%s AND c.identity_status='PROVEN' AND c.command_type='entry'
 ORDER BY d.created_at DESC LIMIT 20"""
_ENTRY_KEYS = (
    "trading_account_id", "strategy_execution_binding_id", "execution_leg",
    "execution_request_id", "strategy_id", "strategy_version", "strategy_config_fingerprint",
    "entry_plan_fingerprint", "exit_plan_fingerprint", "capital_reservation_id",
    "exchange_position_slot_claim_id", "position_mode_state_ref",
)
_EXIT_SQL = """SELECT d.payload,c.payload_json,c.trading_account_id,
       r.trading_account_id,r.strategy_execution_binding_id,r.execution_leg,
       r.execution_request_id,r.exit_decision_id,r.strategy_position_id,
       r.strategy_id,r.strategy_version,r.strategy_config_fingerprint,r.exit_plan_fingerprint
  FROM strategy_exit.execution_dispatches d
  JOIN strategy_exit.execution_requests r ON r.execution_request_id=d.execution_request_id
  JOIN runtime.trade_commands c ON c.command_id=d.command_id
 WHERE r.strategy_id=%s AND r.identity_status='PROVEN'
   AND c.identity_status='PROVEN' AND c.command_type='strategy_exit'
 ORDER BY r.requested_at DESC LIMIT 20"""
_EXIT_KEYS = (
    "trading_account_id", "strategy_execution_binding_id", "execution_leg",
    "exit_execution_request_id", "exit_decision_id", "strategy_position_id",
    "strategy_id", "strategy_version", "strategy_config_fingerprint", "exit_plan_fingerprint",
)


def _sample(connection, strategy, account):
    entry = connection.execute(_ENTRY_SQL, (strategy,)).fetchall()
    for row in entry:
        payload = json.loads(row[1])
        _need(row[2] == account and payload == row[0] and isinstance(payload, dict)
              and all(payload.get(k) == v for k, v in zip(_ENTRY_KEYS, row[2:], strict=True)),
              "ENTRY_LINEAGE")
    exit_rows = connection.execute(_EXIT_SQL, (strategy,)).fetchall()
    for row in exit_rows:
        payload = json.loads(row[1])
        _need(row[2] == row[3] == account and payload == row[0] and isinstance(payload, dict)
              and all(payload.get(k) == v for k, v in zip(_EXIT_KEYS, row[3:], strict=True)),
              "EXIT_LINEAGE")
    # No trade is created to manufacture a sample. This observation alone
    # cannot attest fill, protection, or signed exchange FLAT.
    opened = connection.execute(
        """SELECT count(*) FROM runtime.position_ownership
            WHERE strategy_id=%s AND state IN ('OPEN','RECONCILIATION_REQUIRED')""",
        (strategy,),
    ).fetchone()
    _need(opened is not None and type(opened[0]) is int and opened[0] >= 0, "POSITION_COUNT")
    return {"entry_samples": len(entry), "exit_samples": len(exit_rows),
            "open_or_reconcile": opened[0]}


def _load(raw, name, package="bybit_workbench.market_data"):
    import sys

    qualified = package + "._remaining_" + name
    _need(qualified not in sys.modules, "PIN_IMPORT")
    module = ModuleType(qualified)
    module.__package__ = package
    module.__file__ = "<verified:" + qualified + ">"
    sys.modules[qualified] = module
    exec(compile(raw, module.__file__, "exec"), module.__dict__)
    return module


def observe(
    connection, source_commit, legacy_pin, directed_pin, legacy_position, directed_position,
):
    """Exactly one read-only snapshot; no order, broker or private IPC call."""
    identity = connection.execute(
        """SELECT current_user,session_user,current_database(),
                  current_setting('transaction_read_only'),
                  current_setting('transaction_isolation'),
                  current_setting('server_version_num'),inet_server_addr()""",
    ).fetchone()
    _need(identity[:5] == ("cripta", "cripta", "cripta", "on", "repeatable read")
          and 160000 <= int(identity[5]) < 170000 and identity[6] is None, "DB_ACTOR")
    schema = inspect_schema(connection)
    accounts = {name: _sample(connection, strategy, account)
                for name, strategy, account in _ACCOUNTS}
    from psycopg.rows import dict_row

    class DictConnection:
        def execute(self, sql, params=()):
            return connection.cursor(row_factory=dict_row).execute(sql, params)

    mapping = {strategy: account for _, strategy, account in _ACCOUNTS}
    old_position = legacy_position.P90RealPositionProvider(
        DictConnection(), account_by_strategy=mapping,
    )
    new_position = directed_position.P90RealPositionProvider(
        DictConnection(), account_by_strategy=mapping,
    )
    position_counts = dict.fromkeys(mapping, 0)
    for symbol in _SYMBOLS:
        before = old_position(symbol)
        after = new_position(symbol)
        _need(before == after, "POSITION_SHADOW_DIVERGENCE")
        for position, plan in before:
            _need(plan.exit_plan_fingerprint == position.exit_plan_fingerprint, "POSITION_PLAN")
            position_counts[position.strategy_id] += 1
    for name, strategy, _ in _ACCOUNTS:
        _need(accounts[name]["open_or_reconcile"] == position_counts[strategy],
              "POSITION_COVERAGE")
        accounts[name]["position_reader_matches"] = position_counts[strategy]
    now = connection.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(UTC)
    args = dict(observed_at=now, accepted_producer_commits=frozenset({source_commit}),
                max_publication_age=timedelta(seconds=5), symbols=_SYMBOLS, intervals=("5",))
    old = legacy_pin.read_entry_publication_pin(connection, **args)
    new = directed_pin.read_entry_publication_pin(connection, **args)
    _need(asdict(old) == asdict(new), "NATIVE_SHADOW_DIVERGENCE")
    _need(set(old.native_watermarks) == set(old.closed_refs) == set(_SYMBOLS)
          and all(set(v) == {"5"} for v in old.closed_refs.values()), "NATIVE_SCOPE")
    return {
        "db_identity": list(identity), "schema": schema, "accounts": accounts,
        "native": {"publication_id": old.publication_id,
                   "source_session_id": old.source_session_id,
                   "source_commit": old.producer_release_commit,
                   "observed_at": now.isoformat(), "as_of_second": old.as_of_second.isoformat(),
                   "symbols": list(_SYMBOLS), "same_reader_result": True,
                   "pin_sha256": hashlib.sha256(
                       _canonical({**asdict(old), "as_of_second": old.as_of_second.isoformat()})
                   ).hexdigest()},
    }


def collect_postfill_listener(inventory, proc=Path("/proc"), uid=None):
    import pwd

    from component_registry_private_proof_endpoint import _process_point

    uid = pwd.getpwnam("cripta").pw_uid if uid is None else uid
    members = {m.component: m for m in inventory}
    exit_processes, market_processes = members["EXIT"].processes, members["MARKET_SOURCE"].processes
    _need(len(exit_processes) == len(market_processes) == 1, "LISTENER_SCOPE")
    consumer, provider = exit_processes[0], market_processes[0]
    _need(consumer.unit == "cripta-universal-exit-consumer.service"
          and provider.unit == "cripta-native-public-trade-source.service", "LISTENER_UNITS")
    ns = _process_point(proc, consumer, uid)
    _need(_process_point(proc, provider, uid) == ns, "LISTENER_NAMESPACE")
    base = proc / str(provider.pid)
    rows = [line.split() for line in (base / "net/unix").read_text().splitlines()[1:]]
    matches = [r for r in rows if len(r) == 8 and r[7] == "@cripta-p90-real-postfill-source-v1"
               and r[3:6] == ["00010000", "0001", "01"]]
    _need(len(matches) == 1 and matches[0][6].isdigit(), "LISTENER_MISSING")
    inode = matches[0][6]
    owners = []
    for process in (consumer, provider):
        owns = False
        for fd in (proc / str(process.pid) / "fd").iterdir():
            try:
                owns |= os.readlink(fd) == "socket:[" + inode + "]"
            except FileNotFoundError:
                continue
        owners.append(owns)
        _need(_process_point(proc, process, uid) == ns, "LISTENER_DRIFT")
    _need(owners == [False, True], "LISTENER_OWNER")
    return {"consumer_pid": consumer.pid, "consumer_ticks": consumer.start_ticks,
            "provider_pid": provider.pid, "provider_ticks": provider.start_ticks,
            "inode": inode, "namespace": ns, "uid": uid}


def _validate_snapshot(snapshot, source_commit):
    _need(isinstance(snapshot, dict) and set(snapshot) ==
          {"db_identity", "schema", "accounts", "native"}, "SNAPSHOT_SCOPE")
    identity = snapshot["db_identity"]
    _need(isinstance(identity, list) and len(identity) == 7 and
          identity[:5] == ["cripta", "cripta", "cripta", "on", "repeatable read"]
          and isinstance(identity[5], str) and re.fullmatch(r"16[0-9]{4}", identity[5]) is not None
          and identity[6] is None, "SNAPSHOT_ACTOR")
    schema = snapshot["schema"]
    _need(isinstance(schema, dict) and set(schema) == {"relations", "unique_keys"}
          and isinstance(schema["relations"], dict), "SCHEMA_SCOPE")
    _need(set(schema["relations"]) == set(_TABLES) and all(
        isinstance(v, str) and _HEX.fullmatch(v) for v in schema["relations"].values()
    ) and schema["unique_keys"] == {
        "runtime.trade_commands": [["command_id"]],
        "strategy_entry.execution_dispatches": [["command_id"], ["execution_request_id"]],
    }, "SNAPSHOT_SCHEMA")
    accounts = snapshot["accounts"]
    _need(set(accounts) == {"MAIN", "SUB"}, "ACCOUNT_SCOPE")
    for values in accounts.values():
        _need(set(values) == {"entry_samples", "exit_samples", "open_or_reconcile",
                              "position_reader_matches"}
              and all(type(n) is int and n >= 0 for n in values.values())
              and max(values["entry_samples"], values["exit_samples"]) <= 20, "ACCOUNT_COUNTS")
        _need(values["open_or_reconcile"] == values["position_reader_matches"],
              "LIVE_POSITION_PROOF_REQUIRED")
    native = snapshot["native"]
    _need(isinstance(native, dict) and set(native) == {
        "publication_id", "source_session_id", "source_commit", "observed_at",
        "as_of_second", "symbols", "same_reader_result", "pin_sha256",
    }, "NATIVE_SCOPE")
    observed = datetime.fromisoformat(native["observed_at"])
    at = datetime.fromisoformat(native["as_of_second"])
    _need(observed.utcoffset() == timedelta(0) and at.utcoffset() == timedelta(0)
          and timedelta(0) <= observed - at <= timedelta(seconds=5)
          and native["source_commit"] == source_commit
          and type(native["publication_id"]) is int and native["publication_id"] > 0
          and re.fullmatch(r"[0-9a-f]{32}", native["source_session_id"]) is not None
          and native["symbols"] == list(_SYMBOLS) and native["same_reader_result"] is True
          and _HEX.fullmatch(native["pin_sha256"]) is not None, "NATIVE_EVIDENCE")


def bind_endpoint_evidence(plan, inventory, replay, snapshot, listener):
    from component_registry_backfill import inventory_digest
    from component_registry_receipts import parse

    require_synthetic_replay(replay)
    index = parse(plan.index)
    source_commit = index["members"]["MARKET_SOURCE"]["release"]["source_commit"]
    _validate_snapshot(snapshot, source_commit)
    _need(listener == collect_postfill_listener(inventory), "LISTENER_DRIFT")
    return tuple({
        **row, "evidence_kind": "REMAINING_ENDPOINT_CONTRACT_SHADOW",
        "endpoint_attestation": "VERIFIED_CONTRACT_ONLY",
        "legacy_state": "COMPATIBLE", "directed_state": "COMPATIBLE",
        "inventory_sha256": inventory_digest(inventory),
        "snapshot": snapshot, "postfill_listener": listener,
        "runtime_behavior": "NOT_EXERCISED",
    } for row in replay)


def verify_endpoint_evidence(plan, inventory, reviewed_lanes, legacy, evidence):
    from component_registry_backfill import inventory_digest
    from component_registry_receipts import parse

    scope = set(_SCOPE) & reviewed_lanes
    if not scope:
        _need(not evidence, "UNEXPECTED_EVIDENCE")
        return
    _need(scope == set(_SCOPE) and len(evidence) == len(scope)
          and all(isinstance(row, dict) for row in evidence), "COVERAGE")
    index = parse(plan.index)
    seen = set()
    snapshot = evidence[0]["snapshot"]
    listener = evidence[0]["postfill_listener"]
    _validate_snapshot(snapshot, index["members"]["MARKET_SOURCE"]["release"]["source_commit"])
    _need(listener == collect_postfill_listener(inventory), "LISTENER_DRIFT")
    for row in evidence:
        key = (row.get("consumer"), row.get("lane"))
        _need(key in scope and key not in seen, "LANE")
        provider, contract, inputs, outputs = _SCOPE[key]
        member, upstream = index["members"][key[0]], index["members"][provider]
        selected = [d for d in parse(dict(plan.receipts)[key[0]])["resolutions"]
                    if d["requirement"]["requirement_id"] == key[1]]
        _need(len(selected) == 1 and selected[0]["state"] == "COMPATIBLE"
              and selected[0]["provider"] == upstream["release"]
              and selected[0]["requirement"]["contract_id"] == contract
              and selected[0]["requirement"]["provider_component_id"] == provider,
              "RESOLUTION")
        _need(row.get("evidence_kind") == "REMAINING_ENDPOINT_CONTRACT_SHADOW"
              and row.get("endpoint_attestation") == "VERIFIED_CONTRACT_ONLY"
              and row.get("synthetic_replay") == "PASS_SYNTHETIC"
              and row.get("synthetic_replay_kind") == "EXACT_INSTALLED_SOURCE_NO_IO"
              and row.get("legacy_state") == row.get("directed_state")
              == legacy[key] == "COMPATIBLE"
              and row.get("generation_id") == plan.generation_id
              and row.get("inventory_sha256") == inventory_digest(inventory)
              and row.get("receipt_sha256") == member["receipt_digest"]
              and hashlib.sha256(dict(plan.receipts)[key[0]]).hexdigest()
              == member["receipt_digest"]
              and row.get("contract_id") == contract
              and row.get("consumer_release") == member["release"]
              and row.get("provider_release") == upstream["release"]
              and row.get("snapshot") == snapshot and row.get("postfill_listener") == listener
              and row.get("runtime_behavior") == "NOT_EXERCISED"
              and row.get("signed_exchange_proof") == "NOT_CHECKED_HERE"
              and row.get("activation_authority") is False
              and row.get("trading_effect") == "NONE", "EVIDENCE")
        for field, files in (("consumer_sources", inputs), ("provider_sources", outputs)):
            _need(set(row[field]) == set(files) and all(
                isinstance(v, str) and _HEX.fullmatch(v) for v in row[field].values()
            ), "SOURCE_SCOPE")
        seen.add(key)
    _need(seen == scope, "COVERAGE")

# A separate fixed read-only child is necessary: the synthetic replay's audit
# policy deliberately denies every socket, including the local PostgreSQL one.
# This program permits only a fixed peer connection from the fixed observe()
# function. No SQL, DSN, command, destination or credentials in the protocol.
_PROGRAM = """
import hashlib,json,os,sys,types
raw=sys.stdin.buffer.read(4194305)
if not 0<len(raw)<=4194304: raise RuntimeError('LIVE_PROBE_BOUNDS')
req=json.loads(raw)
def audit(event,args):
    if event.startswith('socket.') or event in (
        'subprocess.Popen','os.system','os.exec','os.posix_spawn','os.fork',
        'os.forkpty','os.remove','os.rename','os.mkdir','os.rmdir','os.chmod',
        'os.chown','os.link','os.symlink','os.truncate'):
        raise RuntimeError('LIVE_PROBE_IO_DENIED')
    if event=='open' and len(args)>2 and isinstance(args[2],int) and (
        args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)):
        raise RuntimeError('LIVE_PROBE_WRITE_DENIED')
sys.addaudithook(audit)
if set(req)!= {'uid','nonce','source_commit','dependency_digest','modules','old','new'}:
    raise RuntimeError('LIVE_PROBE_SCOPE')
if os.geteuid()!=req['uid'] or os.geteuid()==0 or not __debug__:
    raise RuntimeError('LIVE_PROBE_ACTOR')
names=('component_registry_remaining_sources','component_registry_remaining_live')
if tuple(x[0] for x in req['modules'])!=names: raise RuntimeError('LIVE_PROBE_MODULES')
for name,encoded in req['modules']:
    if name in sys.modules: raise RuntimeError('LIVE_PROBE_IMPORT')
    m=types.ModuleType(name)
    m.__file__='<verified-remaining-live:'+name+'>'
    sys.modules[name]=m
    exec(compile(bytes.fromhex(encoded),m.__file__,'exec'),m.__dict__)
live=sys.modules[names[-1]]
live.import_sealed_psycopg(req['dependency_digest'])
result=live.serve_snapshot(req)
out={'schema':1,'uid':os.geteuid(),'request_sha256':hashlib.sha256(raw).hexdigest(),
     'snapshot':result}
sys.stdout.buffer.write(json.dumps(out,sort_keys=True,separators=(',',':')).encode('ascii'))
"""


def _fixed_library_import(libraries):
    """Resolve only the two reviewed SONAMEs, without ldconfig or subprocess."""
    import ctypes.util
    import importlib
    import sys

    _need(set(libraries) == {"c", "pq"} and "psycopg" not in sys.modules,
          "LIBPQ_IMPORT_SCOPE")
    original = ctypes.util.find_library
    try:
        ctypes.util.find_library = libraries.get
        return importlib.import_module("psycopg")
    finally:
        ctypes.util.find_library = original


def import_sealed_psycopg(dependency_digest):
    """The controller already verified every bundle byte before launching us.

    Python psycopg's ctypes loader normally executes ldconfig to discover
    libpq/libc. Resolve their exact protected sealed paths instead, under the
    unchanged audit hook. Do not import from a host venv or relax subprocess,
    socket, or filesystem-write denial for dependency discovery.
    """
    import stat

    _need(isinstance(dependency_digest, str)
          and _HEX.fullmatch(dependency_digest) is not None, "DEPENDENCY_DIGEST")
    dependency = Path("/srv/cripta/components/dependencies") / dependency_digest
    lib = dependency / "usr/lib/x86_64-linux-gnu"
    loader = lib / "ld-linux-x86-64.so.2"
    _need(Path("/proc/self/exe").resolve(strict=True) == loader, "DEPENDENCY_LOADER")
    files = {"c": lib / "libc.so.6", "pq": lib / "libpq.so.5"}
    site = dependency / "usr/lib/python3.12/site-packages"
    for path in (*files.values(), site / "psycopg/__init__.py"):
        info = path.lstat()
        _need(stat.S_ISREG(info.st_mode) and info.st_uid == 0
              and not info.st_mode & 0o222 and path.resolve() == path, "DEPENDENCY_FILE")
    module = _fixed_library_import({name: str(path) for name, path in files.items()})
    _need(Path(module.__file__).resolve() == site / "psycopg/__init__.py"
          and module.pq.__impl__ == "python" and module.pq.version() > 0,
          "DEPENDENCY_PSYCO_PQ")
    from psycopg.pq import _pq_ctypes

    _need(_pq_ctypes.pq._name == str(files["pq"])
          and _pq_ctypes.libc._name == str(files["c"]), "DEPENDENCY_PQ_LOADED")
    mapped = {line.split()[-1] for line in Path("/proc/self/maps").read_text().splitlines()
              if line.split() and ("/libpq.so." in line or "/libc.so." in line)}
    _need(mapped == {str(path) for path in files.values()}, "DEPENDENCY_PQ_MAPS")
    return module


def serve_snapshot(request):
    import psycopg
    from psycopg import IsolationLevel

    _need(_SHA.fullmatch(request["source_commit"]) is not None, "PRODUCER")
    modules = []
    for side in ("old", "new"):
        payload = request[side]
        _need(len(payload) == 3 and all(
            isinstance(v, str) and 0 < len(v) <= 2 * 1024 * 1024 for v in payload
        ), "SOURCE_BOUNDS")
        pin = _load(bytes.fromhex(payload[0]), side + "_pin")
        loader = _load(bytes.fromhex(payload[1]), side + "_loader",
                       "bybit_workbench.universal_exit")
        position = _load(bytes.fromhex(payload[2]), side + "_position",
                         "bybit_workbench.universal_exit")
        position.load_exit_binding = loader.load_exit_binding
        modules.append((pin, position))
    with psycopg.connect(
        host="/var/run/postgresql", port=5432, dbname="cripta", user="cripta",
        connect_timeout=5, requirepeer="postgres",
        options=("-c default_transaction_read_only=on "
                 "-c statement_timeout=5000 -c lock_timeout=1000"),
    ) as connection:
        connection.isolation_level = IsolationLevel.REPEATABLE_READ
        connection.read_only = True
        try:
            return observe(connection, request["source_commit"],
                           modules[0][0], modules[1][0], modules[0][1], modules[1][1])
        finally:
            connection.rollback()


def collect_remaining_live(
    *, components, reviewed_main, git_bytes, source_check, inventory, plan, replay,
):
    """Controller-owned live snapshot, bound to the verified physical cohort."""
    import pwd
    import sys

    from component_dependency_closure import verify_bundle
    from component_registry_backfill import inventory_digest

    _need(os.geteuid() == 0 and sys.platform == "linux"
          and _SHA.fullmatch(reviewed_main) is not None, "CONTROLLER_ACTOR")
    require_synthetic_replay(replay)
    before = inventory_digest(inventory)
    members = {m.component: m for m in inventory}
    source_commit = members["MARKET_SOURCE"].source_commit
    member = members["EXIT"]
    root = components / "exit" / "releases" / member.source_commit
    dependency = verify_bundle(components / "dependencies", member.dependency_digest)
    installed, reviewed = _read_source_bytes(
        components=components, git_bytes=git_bytes, source_check=source_check, inventory=inventory,
    )
    # Source diagnostics and actual snapshot must describe the same installed bytes.
    for row in replay:
        consumer, lane = row["consumer"], row["lane"]
        provider = _SCOPE[consumer, lane][0]
        for component, field in ((consumer, "consumer_sources"), (provider, "provider_sources")):
            _need(all(hashlib.sha256(installed[component, path]).hexdigest() == digest
                      for path, digest in row[field].items()), "REPLAY_SOURCE_DRIFT")
    listener = collect_postfill_listener(inventory)
    uid = pwd.getpwnam("cripta").pw_uid
    payload = _canonical({
        "uid": uid, "nonce": secrets.token_hex(16), "source_commit": source_commit,
        "dependency_digest": member.dependency_digest,
        "modules": [[name, git_bytes("show", reviewed_main + ":" + path).hex()]
                    for name, path in (("component_registry_remaining_sources", _SOURCES),
                                       ("component_registry_remaining_live", _MODULE))],
        "old": [installed["EXIT", path].hex() for path in (_PIN, _LOADER, _POSITION)],
        "new": [git_bytes("show", reviewed_main + ":" + path).hex()
                for path in (_PIN, _LOADER, _POSITION)],
    })
    _need(0 < len(payload) <= 4 * 1024 * 1024, "REQUEST_BOUNDS")
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONPATH": str(root / "src") + ":"
           + str(dependency / "usr/lib/python3.12/site-packages")}
    source_check()
    try:
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", "cripta", "--", str(dependency / "usr/bin/python"),
             "-B", "-S", "-P", "-c", _PROGRAM],
            input=payload, capture_output=True, cwd="/", env=env, timeout=45, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RemainingSourceBlocked("REMAINING_LIVE_CHILD_UNVERIFIED") from exc
    _need(result.returncode == 0 and 0 < len(result.stdout) <= 65536, "CHILD_REFUSED")
    row = json.loads(result.stdout)
    _need(set(row) == {"schema", "uid", "request_sha256", "snapshot"}
          and row["schema"] == 1 and row["uid"] == uid
          and row["request_sha256"] == hashlib.sha256(payload).hexdigest()
          and _canonical(row) == result.stdout, "CHILD_IDENTITY")
    after, again = _read_source_bytes(
        components=components, git_bytes=git_bytes, source_check=source_check, inventory=inventory,
    )
    _need(after == installed and again == reviewed and inventory_digest(inventory) == before,
          "INVENTORY_DRIFT")
    source_check()
    return bind_endpoint_evidence(plan, inventory, replay, row["snapshot"], listener)

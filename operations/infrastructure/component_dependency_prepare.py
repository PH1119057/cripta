"""Additive common dependency preparation under the permanent release lock.

Exact reviewed Git manifests and archive hashes are authoritative. No package
install scripts, registry/DB writes, unit switching or financial operations.
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import grp
import importlib
import json
import os
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import component_dependency_closure as dep

_REQUEST = "operations/infrastructure/component_release_request.json"
_MANIFEST = "operations/infrastructure/component_dependency_manifest.json"
_RECIPE = "operations/infrastructure/component_dependency_recipe.json"
_CANDIDATES = Path("/data/cripta/research/testenvs/component_release_849")
_COMPONENTS = Path("/srv/cripta/components")
_FIELDS = {"schema_version", "operation", "manifest_sha256", "recipe_sha256",
           "candidate_work", "candidate_receipt_sha256", "candidate_source_commit"}


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("COMPONENT_DEPENDENCY_PREPARE_" + reason)


_EXIT_LINEAGE_REPAIR: ContextVar[tuple[str, str, str, str, str | None, str | None] | None] = ContextVar(
    "exit_lineage_repair", default=None,
)


@contextmanager
def _pinned_exit_lineage_repair(
    *, raw_sha256: str, baseline_commit: str,
    requested_prior_manifest_sha256: str,
    verified_prior_manifest_sha256: str,
    verified_prior_successor_main: str | None = None,
    verified_prior_successor_request_sha256: str | None = None,
):
    """Bind one attested legacy request to its physical predecessor lineage."""
    values = (raw_sha256, baseline_commit, requested_prior_manifest_sha256,
              verified_prior_manifest_sha256, verified_prior_successor_main,
              verified_prior_successor_request_sha256)
    _need(all(isinstance(value, str) for value in values[:4]), "LINEAGE_REPAIR_TYPES")
    successor_values = values[4:]
    _need((all(value is None for value in successor_values)
           or (isinstance(verified_prior_successor_main, str)
               and isinstance(verified_prior_successor_request_sha256, str)
               and re.fullmatch(r"[a-f0-9]{40}", verified_prior_successor_main) is not None
               and re.fullmatch(r"[a-f0-9]{64}", verified_prior_successor_request_sha256) is not None)),
          "LINEAGE_REPAIR_SUCCESSOR_IDENTITY")
    _need(re.fullmatch(r"[a-f0-9]{64}", raw_sha256) is not None
          and re.fullmatch(r"[a-f0-9]{40}", baseline_commit) is not None
          and re.fullmatch(r"[a-f0-9]{64}", requested_prior_manifest_sha256) is not None
          and re.fullmatch(r"[a-f0-9]{64}", verified_prior_manifest_sha256) is not None
          and requested_prior_manifest_sha256 != verified_prior_manifest_sha256,
          "LINEAGE_REPAIR_IDENTITY")
    _need(_EXIT_LINEAGE_REPAIR.get() is None, "LINEAGE_REPAIR_REENTRY")
    token = _EXIT_LINEAGE_REPAIR.set(values)
    try:
        yield
    finally:
        _EXIT_LINEAGE_REPAIR.reset(token)


def _reviewed_request_bytes(
    main: str, request_sha256: str, git_bytes: Callable[..., bytes],
) -> bytes:
    from component_release_host import _reviewed_request_bytes as read

    return read(main, request_sha256, git_bytes)


def parse_request(raw: bytes) -> dict[str, Any]:
    row = json.loads(raw)
    _need(len(raw) <= 16384 and isinstance(row, dict) and set(row) == _FIELDS
          and type(row["schema_version"]) is int and row["schema_version"] == 5
          and row["operation"] == "PREPARE_DEPENDENCY_BUNDLE", "REQUEST")
    _need(all(isinstance(row[k], str) and re.fullmatch(r"[a-f0-9]{64}", row[k])
              is not None for k in ("manifest_sha256", "recipe_sha256",
                                    "candidate_receipt_sha256"))
          and isinstance(row["candidate_source_commit"], str)
          and re.fullmatch(r"[a-f0-9]{40}", row["candidate_source_commit"]) is not None
          and isinstance(row["candidate_work"], str)
          and re.fullmatch(r"common-dependency-candidate-[a-z0-9_]{8}",
                           row["candidate_work"]) is not None, "REQUEST_IDENTITY")
    return row


def _owned_file(directory: int, name: str, uid: int, maximum: int):
    _need(re.fullmatch(r"[A-Za-z0-9_.+-]+", name) is not None, "INPUT_NAME")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        _need(stat.S_ISREG(info.st_mode) and info.st_uid == uid
              and info.st_nlink == 1 and not info.st_mode & 0o022
              and 0 < info.st_size <= maximum, "INPUT_OWNER_MODE")
        return os.fdopen(fd, "rb"), info
    except BaseException:
        os.close(fd)
        raise


def _open_child(parent: int, name: str, uid: int) -> int:
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        _need(info.st_uid == uid and not info.st_mode & 0o022, "INPUT_DIRECTORY")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _copy_inputs(plan: dict[str, Any], inputs: dict[str, str], target: Path,
                 uid: int, count: int) -> dict[str, Any]:
    _need(_CANDIDATES.resolve() == _CANDIDATES, "INPUT_PARENT")
    parent = os.open(_CANDIDATES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        work = _open_child(parent, plan["candidate_work"], uid)
        try:
            handle, info = _owned_file(work, "receipt.json", uid, 65536)
            with handle:
                receipt = handle.read(65537)
            _need(len(receipt) == info.st_size
                  and dep.digest(receipt) == plan["candidate_receipt_sha256"], "RECEIPT")
            evidence = json.loads(receipt)
            _need(evidence["state"] == "CANDIDATE_PACKAGE_SMOKE_PASS"
                  and evidence["source_commit"] == plan["candidate_source_commit"]
                  and evidence["dependency_digest"] == plan["manifest_sha256"]
                  and evidence["recipe_digest"] == plan["recipe_sha256"]
                  and evidence["files"] == count and evidence["production_effect"] == "NONE",
                  "RECEIPT_IDENTITY")
            cache = _open_child(work, "packages", uid)
            try:
                for name, expected in sorted(inputs.items()):
                    handle, info = _owned_file(cache, name, uid, dep._LIMIT)
                    with handle, (target / name).open("xb") as out:
                        dep._copy_exact(handle, out, info.st_size, expected, "INPUT_BYTES")
                        _need(os.fstat(handle.fileno()) == info, "INPUT_DRIFT")
                        os.fchmod(out.fileno(), 0o600)
            finally:
                os.close(cache)
        finally:
            os.close(work)
    finally:
        os.close(parent)
    return evidence


def _installed_smoke(root: Path, uid: int, expected: dict[str, Any]) -> dict[str, Any]:
    # Fixed, transient, read-only import probe under the actual runtime actor.
    code = """
import json,os,stat,sys,ssl,sqlite3,psycopg,pydantic,sqlalchemy,websocket,greenlet
from pathlib import Path
root=Path(sys.argv[1])
assert os.geteuid()==int(sys.argv[2])
assert Path(sys.prefix).resolve()==root/"usr"
assert os.readlink("/proc/self/exe")==str(root/"usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")
mapped=set()
for line in Path("/proc/self/maps").read_text().splitlines():
    fields=line.split(maxsplit=5)
    if len(fields)!=6 or not fields[5].startswith("/") or fields[4]=="0":
        continue
    assert not fields[5].endswith(" (deleted)")
    path=Path(fields[5])
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as handle:
        st=os.fstat(handle.fileno())
        major,minor=(int(n,16) for n in fields[3].split(":"))
        assert stat.S_ISREG(st.st_mode) and (os.major(st.st_dev),os.minor(st.st_dev),st.st_ino)==(major,minor,int(fields[4]))
        if handle.read(4)==b"\\x7fELF":
            assert path.is_relative_to(root) and path.resolve()==path
            mapped.add(path)
assert {root/"usr/bin/python3.12",root/"usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"}<=mapped
assert sqlite3.connect(":memory:").execute("SELECT 1").fetchone()==(1,)
print(json.dumps({"python":sys.version,"prefix":sys.prefix,"openssl":ssl.OPENSSL_VERSION,
 "sqlite":sqlite3.sqlite_version,"libpq":psycopg.pq.version(),"psycopg":psycopg.__version__,
 "pydantic":pydantic.__version__,"sqlalchemy":sqlalchemy.__version__,
 "websocket":websocket.__version__,"greenlet":greenlet.__version__}))
"""
    proc = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=40",
        "/usr/bin/env", "PYTHONPATH=" + str(root / "usr/lib/python3.12/site-packages"),
        str(root / "usr/bin/python"), "-B", "-S", "-P", "-c", code, str(root), str(uid),
    ], capture_output=True, text=True, timeout=45,
       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"})
    _need(proc.returncode == 0 and 0 < len(proc.stdout) <= 16384, "INSTALLED_SMOKE")
    result = json.loads(proc.stdout)
    _need(result == {**expected, "prefix": str(root / "usr")}, "INSTALLED_SMOKE_IDENTITY")
    return result


def prepare(raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
            source_check: Callable[[], None], state_root: Path, lock_path: Path) -> str:
    from component_release_host import _dir, _protected, _syncdir, _write

    plan = parse_request(raw)
    _need(os.geteuid() == 0, "ROOT_ACTOR")
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source_check()
        _need(git_bytes("show", reviewed_main + ":" + _REQUEST) == raw, "REQUEST_DRIFT")
        manifest = git_bytes("show", reviewed_main + ":" + _MANIFEST)
        recipe = git_bytes("show", reviewed_main + ":" + _RECIPE)
        files = dep._records(manifest, plan["manifest_sha256"])
        _need(dep.digest(recipe) == plan["recipe_sha256"], "RECIPE_DIGEST")
        inputs = json.loads(manifest)["inputs"]
        uid, gid = pwd.getpwnam("cripta").pw_uid, grp.getgrnam("cripta").gr_gid
        _need(uid != 0 and gid != 0, "RUNTIME_ACTOR")
        with tempfile.TemporaryDirectory(prefix="dependency-inputs-", dir=state_root) as tmp:
            cache = Path(tmp)
            evidence = _copy_inputs(plan, inputs, cache, uid, len(files))
            source_check()
            _protected(_COMPONENTS, directory=True)
            parent = _COMPONENTS / "dependencies"
            _dir(parent, gid)
            root = dep.materialize_packages(cache, parent, manifest, plan["manifest_sha256"],
                                            recipe, plan["recipe_sha256"], owner_uid=0)
        _need(dep.verify_bundle(parent, plan["manifest_sha256"], owner_uid=0) == root,
              "INSTALLED_READBACK")
        smoke = _installed_smoke(root, uid, evidence["smoke"])
        source_check()
        receipt = dep.canonical({
            "schema": 1, "state": "DEPENDENCY_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
            "reviewed_main": reviewed_main, "request_sha256": dep.digest(raw),
            "dependency_digest": plan["manifest_sha256"], "recipe_digest": plan["recipe_sha256"],
            "candidate_receipt_sha256": plan["candidate_receipt_sha256"],
            "installed_root": str(root), "files": len(files), "smoke": smoke,
            "units_changed": False, "database_changed": False, "financial_changed": False,
        })
        path = state_root / ("dependency-" + plan["manifest_sha256"] + ".json")
        if path.exists() or path.is_symlink():
            _protected(path)
            saved = json.loads(path.read_bytes())
            original = saved["reviewed_main"]
            git_bytes("merge-base", "--is-ancestor", original, reviewed_main)
            _need(saved == {**json.loads(receipt), "reviewed_main": original},
                  "INSTALLED_RECEIPT_DRIFT")
        else:
            _write(path, receipt, 0, 0o400)
            _syncdir(state_root)
        return "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    finally:
        os.close(fd)


# First non-financial owner on the shared dependency activation rail. A new
# owner requires a reviewed exact binding and its own behavior/rollback proof.
_LATENCY = "cripta-bybit-latency.service"
_LATENCY_UNIT = Path("/etc/systemd/system") / _LATENCY
_LATENCY_PRIOR = "operations/infrastructure/component_dependency_latency_prior.service"
_LATENCY_ENTRY = "research/server/connectivity/latency_probe.py"
_LATENCY_STATUS = Path("/var/lib/cripta/connectivity/status.json")
_LEGACY_RUNTIME = Path("/srv/cripta/runtime")
_STOP_EDGES = ("BoundBy", "ConsistsOf", "RequiredBy", "RequisiteOf",
               "PropagatesStopTo", "StopPropagatedFrom", "PartOf", "BindsTo")
_LATENCY_NEIGHBORS = (
    "cripta-native-public-trade-source.service",
    "cripta-universal-entry-observer.service",
    "cripta-private-runtime.service",
    "cripta-private-runtime@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-universal-entry-consumer.service",
    "cripta-universal-entry-consumer@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-universal-exit-consumer.service",
    "cripta-dashboard.service",
)


@dataclass(frozen=True)
class BindingOwner:
    component: str
    unit: str
    root_name: str
    entry: str
    prior_fixture: str
    status: Path | None
    argv: tuple[str, ...] = ()
    local_sources: tuple[str, ...] = ()
    prior_pythonpath: bool = False
    prior_fragment: str | None = None
    nested_entry: bool = False
    legacy_root: Path = _LEGACY_RUNTIME
    legacy_python: str = ".venv/bin/python"
    prior_cwd: bool = False
    prior_readonly: bool = False
    prior_pythonpath_exact: str | None = None
    entry_imports: bool = False
    entry_reader_delivery: bool = False

    def python_at(self, root: Path) -> Path:
        return root / self.legacy_python

    @property
    def unit_path(self) -> Path:
        return Path("/etc/systemd/system") / self.unit

    @property
    def prior_unit_path(self) -> Path:
        return self.unit_path.parent / self.prior_fragment if self.prior_fragment else self.unit_path

    @property
    def script_name(self) -> str:
        return self.entry if self.nested_entry else Path(self.entry).name


_SAFETY_DROPIN = Path(
    "/etc/systemd/system/cripta-safety-observer.service.d/10-dns-safety.conf"
)
_SAFETY_DROPIN_SHA256 = "c7c353266beb420af0d7bdd5d3e1d6fa4baa2ef7d77793ade64fe97714b5ca2c"


_OWNERS = {
    "BYBIT_LATENCY": BindingOwner(
        "BYBIT_LATENCY", _LATENCY, "bybit_latency", _LATENCY_ENTRY,
        _LATENCY_PRIOR, _LATENCY_STATUS,
    ),
    "HEALTH_MONITOR": BindingOwner(
        "HEALTH_MONITOR", "cripta-health-monitor.service", "health_monitor",
        "research/server/monitoring/health_monitor.py",
        "operations/infrastructure/component_dependency_health_prior.service",
        Path("/var/lib/cripta/health/status.json"),
    ),
    "DISPATCHER_CONTEXT_CORRELATOR": BindingOwner(
        "DISPATCHER_CONTEXT_CORRELATOR", "cripta-dispatcher-v2-context-correlator.service",
        "dispatcher_v2_context_correlator", "operations/monitoring/dispatcher_v2_context_correlator.py",
        "operations/infrastructure/component_dependency_correlator_prior.service",
        Path("/var/lib/cripta/dispatcher_v2/context_correlator_status.json"),
        ("--poll-seconds", "10", "--batch-limit", "1000"),
        ("src/bybit_workbench/__init__.py", "src/bybit_workbench/market_identity.py"),
    ),
    "M3_TRADE_ANALYST": BindingOwner(
        "M3_TRADE_ANALYST", "cripta-m3-trade-analyst.service", "m3_trade_analyst",
        "operations/monitoring/m3_trade_analyst.py",
        "operations/infrastructure/component_dependency_m3_prior.service",
        None, prior_pythonpath=True,
    ),
    "SAFETY_OBSERVER": BindingOwner(
        "SAFETY_OBSERVER", "cripta-safety-observer.service", "safety_observer",
        "research/server/connectivity/safety_observer.py",
        "operations/infrastructure/component_dependency_safety_prior.service",
        Path("/var/lib/cripta/safety/latest.json"),
        local_sources=(
            "src/bybit_workbench/__init__.py",
            "src/bybit_workbench/app/__init__.py",
            "src/bybit_workbench/app/config.py",
            "src/bybit_workbench/app/credentials.py",
            "src/bybit_workbench/app/live_readiness.py",
            "src/bybit_workbench/app/state_machine.py",
            "src/bybit_workbench/domain/__init__.py",
            "src/bybit_workbench/domain/intents.py",
            "src/bybit_workbench/domain/models.py",
            "src/bybit_workbench/domain/types.py",
            "src/bybit_workbench/exchange/__init__.py",
            "src/bybit_workbench/exchange/bybit/__init__.py",
            "src/bybit_workbench/exchange/bybit/acceptance.py",
            "src/bybit_workbench/exchange/bybit/access_diagnostics.py",
            "src/bybit_workbench/exchange/bybit/connection.py",
            "src/bybit_workbench/exchange/bybit/direct_ws.py",
            "src/bybit_workbench/exchange/bybit/errors.py",
            "src/bybit_workbench/exchange/bybit/health.py",
            "src/bybit_workbench/exchange/bybit/mainnet_connection_test.py",
            "src/bybit_workbench/exchange/bybit/mappers.py",
            "src/bybit_workbench/exchange/bybit/models.py",
            "src/bybit_workbench/exchange/bybit/pybit_ws.py",
            "src/bybit_workbench/exchange/bybit/rate_limit.py",
            "src/bybit_workbench/exchange/bybit/recovery.py",
            "src/bybit_workbench/exchange/bybit/rest.py",
            "src/bybit_workbench/exchange/bybit/streams.py",
            "src/bybit_workbench/exchange/bybit/synchronizer.py",
            "src/bybit_workbench/exchange/bybit/testnet_execution.py",
            "src/bybit_workbench/exchange/bybit/time_calibration.py",
            "src/bybit_workbench/exchange/bybit/transport.py",
            "src/bybit_workbench/exchange/bybit/write_transport.py",
            "src/bybit_workbench/execution/__init__.py",
            "src/bybit_workbench/execution/commands.py",
            "src/bybit_workbench/execution/execution_ledger.py",
            "src/bybit_workbench/execution/order_tracker.py",
            "src/bybit_workbench/historical/__init__.py",
            "src/bybit_workbench/historical/gate.py",
            "src/bybit_workbench/historical/importers.py",
            "src/bybit_workbench/historical/market_data.py",
            "src/bybit_workbench/historical/quality.py",
            "src/bybit_workbench/historical/reporting.py",
            "src/bybit_workbench/historical/runner.py",
            "src/bybit_workbench/historical/stress.py",
            "src/bybit_workbench/historical/validation.py",
            "src/bybit_workbench/persistence/__init__.py",
            "src/bybit_workbench/persistence/database.py",
            "src/bybit_workbench/persistence/event_journal.py",
            "src/bybit_workbench/persistence/reconciliation.py",
            "src/bybit_workbench/persistence/trading_journal.py",
            "src/bybit_workbench/replay/__init__.py",
            "src/bybit_workbench/replay/engine.py",
            "src/bybit_workbench/replay/models.py",
            "src/bybit_workbench/risk/__init__.py",
            "src/bybit_workbench/risk/engine.py",
            "src/bybit_workbench/risk/models.py",
            "src/bybit_workbench/risk/profiles.py",
            "src/bybit_workbench/stops/__init__.py",
            "src/bybit_workbench/stops/policies.py",
            "src/bybit_workbench/strategies/__init__.py",
            "src/bybit_workbench/strategies/arming.py",
            "src/bybit_workbench/strategies/base.py",
            "src/bybit_workbench/strategies/indicators.py",
            "src/bybit_workbench/strategies/manual.py",
            "src/bybit_workbench/strategies/power_channel.py",
            "src/bybit_workbench/strategies/registry.py",
            "src/bybit_workbench/strategies/runtime.py",
            "src/bybit_workbench/strategies/state.py",
            "src/bybit_workbench/strategies/trend_breakout.py",
        ),
        nested_entry=True,
    ),
    "SHADOW_COMMAND_WORKER": BindingOwner(
        "SHADOW_COMMAND_WORKER", "cripta-shadow-command-worker.service", "shadow_command_worker",
        "research/server/control/shadow_command_worker.py",
        "operations/infrastructure/component_dependency_shadow_command_prior.service",
        None,
    ),
    "OPPORTUNITY_TRACKER": BindingOwner(
        "OPPORTUNITY_TRACKER", "cripta-opportunity-tracker.service", "opportunity_tracker",
        "research/server/monitoring/opportunity_tracker.py",
        "operations/infrastructure/component_dependency_opportunity_prior.service",
        None, local_sources=(
            "src/bybit_workbench/__init__.py",
            "src/bybit_workbench/market_data/__init__.py",
            "src/bybit_workbench/market_data/r13_analytics_source.py",
            "src/bybit_workbench/market_identity.py",
        ),
    ),
    "ACCOUNT_POSITION_SUB": BindingOwner(
        "ACCOUNT_POSITION_SUB",
        "cripta-account-position@ta-853ac5fcd58185697396d33cd57459fa.service",
        "account_position_sub", "operations/monitoring/account_position_runtime.py",
        "operations/infrastructure/component_dependency_account_position_prior.service",
        Path("/var/lib/cripta/account_position/account-ta-853ac5fcd58185697396d33cd57459fa/status.json"),
        local_sources=("src/bybit_workbench/__init__.py",
                       "src/bybit_workbench/account_position_observer.py"),
        prior_fragment="cripta-account-position@.service",
    ),
    "POSITION_SUPERVISOR": BindingOwner(
        "POSITION_SUPERVISOR", "cripta-position-supervisor.service", "position_supervisor",
        "operations/monitoring/position_supervisor.py",
        "operations/infrastructure/component_dependency_position_prior.service",
        Path("/run/cripta-position-supervisor/status.json"),
        local_sources=(
            "src/bybit_workbench/__init__.py",
            "src/bybit_workbench/domain/__init__.py",
            "src/bybit_workbench/domain/intents.py",
            "src/bybit_workbench/domain/models.py",
            "src/bybit_workbench/domain/types.py",
            "src/bybit_workbench/market_data/__init__.py",
            "src/bybit_workbench/market_data/r12_position_publication.py",
            "src/bybit_workbench/market_data/shared_closed_candles.py",
            "src/bybit_workbench/market_identity.py",
            "src/bybit_workbench/position_supervisor/__init__.py",
            "src/bybit_workbench/position_supervisor/adapters.py",
            "src/bybit_workbench/position_supervisor/engine.py",
            "src/bybit_workbench/position_supervisor/models.py",
            "src/bybit_workbench/position_supervisor/registry.py",
        ),
    ),
    "DISPATCHER_V2": BindingOwner(
        "DISPATCHER_V2", "cripta-dispatcher-v2.service", "dispatcher_v2",
        "operations/monitoring/dispatcher_v2.py",
        "operations/infrastructure/component_dependency_dispatcher_prior.service",
        Path("/var/lib/cripta/dispatcher_v2/status.json"),
        ("--poll-seconds", "2"),
        ("src/bybit_workbench/__init__.py",
         "src/bybit_workbench/dispatcher_v2/__init__.py",
         "src/bybit_workbench/dispatcher_v2/builders.py",
         "src/bybit_workbench/dispatcher_v2/contracts.py",
         "src/bybit_workbench/dispatcher_v2/serialization.py"),
    ),
}


# Exact predecessor closure from 8bd45e9874d6ce811d7261ee152fc2c43729e1b9.
# Deduplication here is only in source declarations, not shared mutable files.
_NEXT_COMMON_LOCAL = (
    "src/bybit_workbench/__init__.py",
    "src/bybit_workbench/account_state_generation.py",
    "src/bybit_workbench/app/__init__.py",
    "src/bybit_workbench/app/config.py",
    "src/bybit_workbench/app/live_readiness.py",
    "src/bybit_workbench/app/state_machine.py",
    "src/bybit_workbench/capital_reservation.py",
    "src/bybit_workbench/domain/__init__.py",
    "src/bybit_workbench/domain/intents.py",
    "src/bybit_workbench/domain/models.py",
    "src/bybit_workbench/domain/types.py",
    "src/bybit_workbench/entry_admission.py",
    "src/bybit_workbench/entry_bot/__init__.py",
    "src/bybit_workbench/entry_bot/config.py",
    "src/bybit_workbench/entry_bot/engine.py",
    "src/bybit_workbench/entry_bot/models.py",
    "src/bybit_workbench/exchange_position_identity.py",
    "src/bybit_workbench/historical/__init__.py",
    "src/bybit_workbench/historical/gate.py",
    "src/bybit_workbench/historical/importers.py",
    "src/bybit_workbench/historical/market_data.py",
    "src/bybit_workbench/historical/quality.py",
    "src/bybit_workbench/historical/reporting.py",
    "src/bybit_workbench/historical/runner.py",
    "src/bybit_workbench/historical/stress.py",
    "src/bybit_workbench/historical/validation.py",
    "src/bybit_workbench/replay/__init__.py",
    "src/bybit_workbench/replay/engine.py",
    "src/bybit_workbench/replay/models.py",
    "src/bybit_workbench/risk/__init__.py",
    "src/bybit_workbench/risk/engine.py",
    "src/bybit_workbench/risk/models.py",
    "src/bybit_workbench/risk/profiles.py",
    "src/bybit_workbench/stops/__init__.py",
    "src/bybit_workbench/stops/policies.py",
    "src/bybit_workbench/strategies/__init__.py",
    "src/bybit_workbench/strategies/arming.py",
    "src/bybit_workbench/strategies/base.py",
    "src/bybit_workbench/strategies/indicators.py",
    "src/bybit_workbench/strategies/manual.py",
    "src/bybit_workbench/strategies/power_channel.py",
    "src/bybit_workbench/strategies/registry.py",
    "src/bybit_workbench/strategies/runtime.py",
    "src/bybit_workbench/strategies/state.py",
    "src/bybit_workbench/strategies/trend_breakout.py",
    "src/bybit_workbench/strategy_execution_binding_policy.py",
    "src/bybit_workbench/universal_entry/__init__.py",
    "src/bybit_workbench/universal_entry/context_features.py",
    "src/bybit_workbench/universal_entry/contracts.py",
    "src/bybit_workbench/universal_entry/dashboard_control.py",
    "src/bybit_workbench/universal_entry/dsl.py",
    "src/bybit_workbench/universal_entry/engine.py",
    "src/bybit_workbench/universal_entry/fingerprint.py",
    "src/bybit_workbench/universal_entry/lifecycle.py",
    "src/bybit_workbench/universal_entry/market_watch.py",
    "src/bybit_workbench/universal_entry/materializer.py",
    "src/bybit_workbench/universal_entry/p90l90_causal.py",
    "src/bybit_workbench/universal_entry/p90l90_crossing_fact.py",
    "src/bybit_workbench/universal_entry/p90l90_legacy_strategy.py",
    "src/bybit_workbench/universal_entry/p90l90_real_contract_v3.py",
    "src/bybit_workbench/universal_entry/p90l90_strategy_embargo.py",
    "src/bybit_workbench/universal_entry/p90l90_strategy_v2.py",
    "src/bybit_workbench/universal_entry/parity.py",
    "src/bybit_workbench/universal_entry/readiness.py",
    "src/bybit_workbench/universal_entry/references.py",
    "src/bybit_workbench/universal_entry/registry.py",
    "src/bybit_workbench/universal_entry/shadow_runtime.py",
    "src/bybit_workbench/universal_entry/storage.py",
    "src/bybit_workbench/universal_entry/transport_continuity.py",
    "src/bybit_workbench/universal_entry/v1_compat.py",
)
_NEXT_EXIT_LOCAL = _NEXT_COMMON_LOCAL + (
    "src/bybit_workbench/entry_cycle_recovery.py",
    "src/bybit_workbench/lifecycle_ack.py",
    "src/bybit_workbench/market_data/__init__.py",
    "src/bybit_workbench/market_data/exit_publication_reader.py",
    "src/bybit_workbench/market_data/shared_closed_candles.py",
    "src/bybit_workbench/market_identity.py",
    "src/bybit_workbench/strategy_position.py",
    "src/bybit_workbench/universal_entry/owner_full_contour_diagnostic.py",
    "src/bybit_workbench/universal_exit/__init__.py",
    "src/bybit_workbench/universal_exit/contracts.py",
    "src/bybit_workbench/universal_exit/engine.py",
    "src/bybit_workbench/universal_exit/loader.py",
    "src/bybit_workbench/universal_exit/p90l90_real_v3.py",
    "src/bybit_workbench/universal_exit/storage.py",
)

_NEXT_LIFECYCLE_LOCAL = _NEXT_COMMON_LOCAL + (
    "src/bybit_workbench/account_uid_registration_gate.py",
    "src/bybit_workbench/app/credentials.py",
    "src/bybit_workbench/entry_pre_dispatch_recovery.py",
    "src/bybit_workbench/exchange/__init__.py",
    "src/bybit_workbench/exchange/bybit/__init__.py",
    "src/bybit_workbench/exchange/bybit/acceptance.py",
    "src/bybit_workbench/exchange/bybit/access_diagnostics.py",
    "src/bybit_workbench/exchange/bybit/account_position_inventory.py",
    "src/bybit_workbench/exchange/bybit/connection.py",
    "src/bybit_workbench/exchange/bybit/direct_ws.py",
    "src/bybit_workbench/exchange/bybit/errors.py",
    "src/bybit_workbench/exchange/bybit/exposure_audit.py",
    "src/bybit_workbench/exchange/bybit/health.py",
    "src/bybit_workbench/exchange/bybit/mainnet_connection_test.py",
    "src/bybit_workbench/exchange/bybit/mappers.py",
    "src/bybit_workbench/exchange/bybit/models.py",
    "src/bybit_workbench/exchange/bybit/protection_evidence.py",
    "src/bybit_workbench/exchange/bybit/protection_intent.py",
    "src/bybit_workbench/exchange/bybit/protection_probe.py",
    "src/bybit_workbench/exchange/bybit/protection_supervisor_bridge.py",
    "src/bybit_workbench/exchange/bybit/pybit_ws.py",
    "src/bybit_workbench/exchange/bybit/rate_limit.py",
    "src/bybit_workbench/exchange/bybit/recovery.py",
    "src/bybit_workbench/exchange/bybit/rest.py",
    "src/bybit_workbench/exchange/bybit/streams.py",
    "src/bybit_workbench/exchange/bybit/synchronizer.py",
    "src/bybit_workbench/exchange/bybit/testnet_execution.py",
    "src/bybit_workbench/exchange/bybit/transport.py",
    "src/bybit_workbench/exchange/bybit/write_transport.py",
    "src/bybit_workbench/execution/__init__.py",
    "src/bybit_workbench/execution/commands.py",
    "src/bybit_workbench/execution/execution_ledger.py",
    "src/bybit_workbench/execution/mainnet_safety.py",
    "src/bybit_workbench/execution/mainnet_state.py",
    "src/bybit_workbench/execution/order_tracker.py",
    "src/bybit_workbench/fault_delivery.py",
    "src/bybit_workbench/lifecycle_exposure_bridge.py",
    "src/bybit_workbench/lifecycle_supervisor.py",
    "src/bybit_workbench/persistence/__init__.py",
    "src/bybit_workbench/persistence/database.py",
    "src/bybit_workbench/persistence/event_journal.py",
    "src/bybit_workbench/persistence/reconciliation.py",
    "src/bybit_workbench/persistence/trading_journal.py",
    "src/bybit_workbench/release_arm_safety.py",
    "src/bybit_workbench/stale_arm_retirement.py",
)

_NEXT_ACCOUNT_LOCAL = _NEXT_COMMON_LOCAL + (
    "src/bybit_workbench/account_uid_registration_gate.py",
    "src/bybit_workbench/app/credentials.py",
    "src/bybit_workbench/exchange/__init__.py",
    "src/bybit_workbench/exchange/bybit/__init__.py",
    "src/bybit_workbench/exchange/bybit/acceptance.py",
    "src/bybit_workbench/exchange/bybit/access_diagnostics.py",
    "src/bybit_workbench/exchange/bybit/account_position_inventory.py",
    "src/bybit_workbench/exchange/bybit/account_safety_reader.py",
    "src/bybit_workbench/exchange/bybit/connection.py",
    "src/bybit_workbench/exchange/bybit/direct_ws.py",
    "src/bybit_workbench/exchange/bybit/errors.py",
    "src/bybit_workbench/exchange/bybit/exposure_audit.py",
    "src/bybit_workbench/exchange/bybit/health.py",
    "src/bybit_workbench/exchange/bybit/mainnet_connection_test.py",
    "src/bybit_workbench/exchange/bybit/mappers.py",
    "src/bybit_workbench/exchange/bybit/models.py",
    "src/bybit_workbench/exchange/bybit/protection_evidence.py",
    "src/bybit_workbench/exchange/bybit/protection_intent.py",
    "src/bybit_workbench/exchange/bybit/protection_probe.py",
    "src/bybit_workbench/exchange/bybit/protection_supervisor_bridge.py",
    "src/bybit_workbench/exchange/bybit/pybit_ws.py",
    "src/bybit_workbench/exchange/bybit/rate_limit.py",
    "src/bybit_workbench/exchange/bybit/recovery.py",
    "src/bybit_workbench/exchange/bybit/rest.py",
    "src/bybit_workbench/exchange/bybit/streams.py",
    "src/bybit_workbench/exchange/bybit/synchronizer.py",
    "src/bybit_workbench/exchange/bybit/testnet_execution.py",
    "src/bybit_workbench/exchange/bybit/transport.py",
    "src/bybit_workbench/exchange/bybit/write_transport.py",
    "src/bybit_workbench/execution/__init__.py",
    "src/bybit_workbench/execution/commands.py",
    "src/bybit_workbench/execution/execution_ledger.py",
    "src/bybit_workbench/execution/mainnet_safety.py",
    "src/bybit_workbench/execution/mainnet_state.py",
    "src/bybit_workbench/execution/order_tracker.py",
    "src/bybit_workbench/lifecycle_exposure_bridge.py",
    "src/bybit_workbench/lifecycle_supervisor.py",
    "src/bybit_workbench/persistence/__init__.py",
    "src/bybit_workbench/persistence/database.py",
    "src/bybit_workbench/persistence/event_journal.py",
    "src/bybit_workbench/persistence/reconciliation.py",
    "src/bybit_workbench/persistence/trading_journal.py",
)

_NEXT_RECOVERY_LOCAL = _NEXT_COMMON_LOCAL + (
    "operations/monitoring/sub_ws_technical_recovery_adapter.py",
    "src/bybit_workbench/account_uid_registration_gate.py",
    "src/bybit_workbench/account_ws_technical_recovery.py",
    "src/bybit_workbench/app/credentials.py",
    "src/bybit_workbench/exchange/__init__.py",
    "src/bybit_workbench/exchange/bybit/__init__.py",
    "src/bybit_workbench/exchange/bybit/acceptance.py",
    "src/bybit_workbench/exchange/bybit/access_diagnostics.py",
    "src/bybit_workbench/exchange/bybit/account_connector_attestation.py",
    "src/bybit_workbench/exchange/bybit/account_identity_snapshot.py",
    "src/bybit_workbench/exchange/bybit/connection.py",
    "src/bybit_workbench/exchange/bybit/direct_ws.py",
    "src/bybit_workbench/exchange/bybit/errors.py",
    "src/bybit_workbench/exchange/bybit/health.py",
    "src/bybit_workbench/exchange/bybit/mainnet_connection_test.py",
    "src/bybit_workbench/exchange/bybit/mappers.py",
    "src/bybit_workbench/exchange/bybit/models.py",
    "src/bybit_workbench/exchange/bybit/pybit_ws.py",
    "src/bybit_workbench/exchange/bybit/rate_limit.py",
    "src/bybit_workbench/exchange/bybit/recovery.py",
    "src/bybit_workbench/exchange/bybit/rest.py",
    "src/bybit_workbench/exchange/bybit/streams.py",
    "src/bybit_workbench/exchange/bybit/synchronizer.py",
    "src/bybit_workbench/exchange/bybit/testnet_execution.py",
    "src/bybit_workbench/exchange/bybit/transport.py",
    "src/bybit_workbench/exchange/bybit/write_transport.py",
    "src/bybit_workbench/execution/__init__.py",
    "src/bybit_workbench/execution/commands.py",
    "src/bybit_workbench/execution/execution_ledger.py",
    "src/bybit_workbench/execution/mainnet_safety.py",
    "src/bybit_workbench/execution/mainnet_state.py",
    "src/bybit_workbench/execution/order_tracker.py",
    "src/bybit_workbench/market_data/__init__.py",
    "src/bybit_workbench/market_data/shared_closed_candles.py",
    "src/bybit_workbench/persistence/__init__.py",
    "src/bybit_workbench/persistence/database.py",
    "src/bybit_workbench/persistence/event_journal.py",
    "src/bybit_workbench/persistence/reconciliation.py",
    "src/bybit_workbench/persistence/trading_journal.py",
    "src/bybit_workbench/real_service_profiles.py",
    "src/bybit_workbench/real_service_readiness.py",
    "src/bybit_workbench/runtime_recovery_policy.py",
    "src/bybit_workbench/runtime_recovery_supervisor.py",
    "src/bybit_workbench/strategy_position.py",
    "src/bybit_workbench/universal_entry/p90l90_atomic_real_epoch_checkpoint.py",
    "src/bybit_workbench/universal_entry/p90l90_causal_fact_codec.py",
    "src/bybit_workbench/universal_entry/p90l90_causal_transport_join.py",
    "src/bybit_workbench/universal_entry/p90l90_entry_restart_checkpoint.py",
    "src/bybit_workbench/universal_entry/p90l90_native_sequence_id_journal.py",
    "src/bybit_workbench/universal_entry/p90l90_real_source_epoch_start.py",
    "src/bybit_workbench/universal_exit/__init__.py",
    "src/bybit_workbench/universal_exit/contracts.py",
    "src/bybit_workbench/universal_exit/engine.py",
    "src/bybit_workbench/universal_exit/p90l90_real_mfe.py",
    "src/bybit_workbench/universal_exit/p90l90_real_observation.py",
    "src/bybit_workbench/universal_exit/p90l90_real_private_ipc.py",
    "src/bybit_workbench/universal_exit/p90l90_real_recovery_account.py",
    "src/bybit_workbench/universal_exit/p90l90_real_v3.py",
)

# Reviewed next-group scope. Eligibility is registered below only for owners
# with the corresponding behavior and rollback probes.
_NEXT_OWNERS = {
    "JOB_INTAKE": BindingOwner(
        "JOB_INTAKE", "cripta-job-intake.service", "job_intake",
        "research/server/jobs/intake.py",
        "research/server/jobs/cripta-job-intake.service", None,
        legacy_root=Path("/data/cripta/research/tooling"),
        legacy_python="/usr/bin/python3",
    ),
    "JOB_RUNNER": BindingOwner(
        "JOB_RUNNER", "cripta-job-runner.service", "job_runner",
        "research/server/jobs/runner.py",
        "research/server/jobs/cripta-job-runner.service", None,
        legacy_root=Path("/data/cripta/research/tooling"),
        legacy_python="/usr/bin/python3",
    ),
    "UNIVERSAL_EXIT_SHADOW": BindingOwner(
        "UNIVERSAL_EXIT_SHADOW", "cripta-universal-exit-shadow.service", "universal_exit_shadow",
        "operations/monitoring/universal_exit_shadow_runtime.py",
        "operations/systemd/cripta-universal-exit-shadow.service",
        Path("/var/lib/cripta/universal_exit_shadow/status.json"),
        local_sources=_NEXT_EXIT_LOCAL, prior_cwd=True, prior_readonly=True,
        prior_pythonpath_exact=(
            "/srv/cripta/runtime/current/src:"
            "/srv/cripta/runtime/current/.venv/lib/python3.12/site-packages"
        ),
    ),
    "LIFECYCLE_SUPERVISOR": BindingOwner(
        "LIFECYCLE_SUPERVISOR", "cripta-lifecycle-supervisor.service", "lifecycle_supervisor",
        "operations/monitoring/lifecycle_supervisor_runtime.py",
        "operations/systemd/cripta-lifecycle-supervisor.service",
        Path("/var/lib/cripta/lifecycle_supervisor/status.json"),
        local_sources=_NEXT_LIFECYCLE_LOCAL, prior_cwd=True, prior_readonly=True,
        prior_pythonpath_exact=(
            "/srv/cripta/runtime/current/src:"
            "/srv/cripta/runtime/current/.venv/lib/python3.12/site-packages"
        ),
    ),
    "ACCOUNT_LIFECYCLE_SUB": BindingOwner(
        "ACCOUNT_LIFECYCLE_SUB",
        "cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service",
        "account_lifecycle_sub", "operations/monitoring/account_lifecycle_worker.py",
        "operations/systemd/cripta-lifecycle-account@.service",
        Path("/var/lib/cripta/lifecycle_account/"
             "account-ta-853ac5fcd58185697396d33cd57459fa/status.json"),
        local_sources=_NEXT_ACCOUNT_LOCAL, prior_fragment="cripta-lifecycle-account@.service",
        prior_cwd=True, prior_readonly=True,
        prior_pythonpath_exact="/srv/cripta/runtime/current/src",
    ),
    "RUNTIME_RECOVERY_SUPERVISOR": BindingOwner(
        "RUNTIME_RECOVERY_SUPERVISOR", "cripta-runtime-recovery-supervisor.service",
        "runtime_recovery_supervisor", "operations/monitoring/runtime_recovery_supervisor.py",
        "operations/systemd/cripta-runtime-recovery-supervisor.service",
        Path("/var/lib/cripta-runtime-recovery/observations.json"),
        local_sources=_NEXT_RECOVERY_LOCAL, prior_cwd=True, prior_readonly=True,
        prior_pythonpath_exact="/srv/cripta/runtime/current/src",
        nested_entry=True, entry_imports=True,
    ),
}


_TRADING_SUB = "ta-853ac5fcd58185697396d33cd57459fa"
_TRADING_MAIN = "ta-2122c81ecff14f3b85b102db605212f7"
_TRADING_ENTRY = "operations/connectivity/universal_entry_consumer.py"
_TRADING_PRIVATE = "operations/connectivity/private_runtime.py"
_ENTRY_READER_SOURCE = "src/bybit_workbench/p90_registry_entry_input.py"
_ENTRY_READER_DELIVERY = b'ENTRY_READER_CREDENTIAL_DELIVERY = "SYSTEMD_ENCRYPTED_ROLE_V1"'
_ENTRY_READER_ROLES = {
    "ENTRY_MAIN": "cripta_registry_entry_main",
    "ENTRY_SUB": "cripta_registry_entry_sub",
}
_ENTRY_READER_CREDENTIAL_PATHS = {
    "ENTRY_MAIN": "/etc/cripta/credentials/registry-entry-main.cred",
    "ENTRY_SUB": "/etc/cripta/credentials/registry-entry-sub.cred",
}
_TRADING_ENTRY_OWNERS = {
    "ENTRY_MAIN": BindingOwner(
        "ENTRY_MAIN", "cripta-universal-entry-consumer.service", "entry_main",
        _TRADING_ENTRY, "operations/systemd/cripta-universal-entry-consumer.service",
        None, nested_entry=True, prior_cwd=True,
    ),
    "ENTRY_SUB": BindingOwner(
        "ENTRY_SUB", "cripta-universal-entry-consumer@" + _TRADING_SUB + ".service",
        "entry_sub", _TRADING_ENTRY, "operations/systemd/cripta-universal-entry-consumer@.service",
        None, argv=("--sub-account=" + _TRADING_SUB,), nested_entry=True,
        prior_cwd=True, prior_fragment="cripta-universal-entry-consumer@.service",
    ),
}
_OWNERS.update(_TRADING_ENTRY_OWNERS)

_EXIT_OWNER = BindingOwner(
    "EXIT", "cripta-universal-exit-consumer.service", "exit",
    "operations/connectivity/universal_exit_consumer.py", "",
    Path("/var/lib/cripta-p90-r06-exit/status.json"), nested_entry=True,
)


class _BindJournalUnavailable(RuntimeError):
    pass


def parse_binding_request(raw: bytes) -> dict[str, Any]:
    row = json.loads(raw)
    if isinstance(row, dict) and row.get("operation") == "BIND_SEALED_DEPENDENCY_PRIVATE":
        return _parse_private_dependency_request(row, raw)
    if isinstance(row, dict) and row.get("operation") == "BIND_SEALED_DEPENDENCY_EXIT":
        return _parse_exit_dependency_request(row, raw)
    if isinstance(row, dict) and row.get("operation") == "BIND_SEALED_DEPENDENCY_MARKET_SOURCE":
        return _parse_native_dependency_request(raw)
    if isinstance(row, dict) and row.get("operation") == "BIND_SEALED_DEPENDENCY_OBSERVER":
        fields = {"source_commit": 40, "producer_commit": 40, "source_sha256": 64,
                  "dependency_digest": 64, "manifest_sha256": 64,
                  "prior_unit_sha256": 64, "dependency_lock_sha256": 64,
                  "restart_python_sha256": 64}
        _need(len(raw) <= 4096 and set(row) == {
            "schema_version", "operation", "component", *fields,
        } and type(row["schema_version"]) is int and row["schema_version"] == 6
              and row["component"] == "ENTRY_OBSERVER", "BIND_OBSERVER_REQUEST")
        for name, length in fields.items():
            _need(isinstance(row[name], str)
                  and re.fullmatch("[a-f0-9]{" + str(length) + "}", row[name]) is not None,
                  "BIND_OBSERVER_REQUEST_IDENTITY")
        return row
    if isinstance(row, dict) and row.get("operation") == "BIND_SEALED_DEPENDENCY_GATEWAY":
        fields = {"source_commit": 40, "prior_commit": 40, "cohort": 40,
                  "source_sha256": 64, "dependency_digest": 64, "manifest_sha256": 64,
                  "prior_unit_sha256": 64, "prior_prearm_unit_sha256": 64,
                  "prior_operator_sha256": 64, "prior_deploy_sha256": 64,
                  "restart_python_sha256": 64}
        _need(len(raw) <= 4096 and set(row) == {
            "schema_version", "operation", "component", *fields,
        } and type(row["schema_version"]) is int and row["schema_version"] == 6
              and row["component"] == "GATEWAY", "BIND_GATEWAY_REQUEST")
        for name, length in fields.items():
            _need(isinstance(row[name], str)
                  and re.fullmatch("[a-f0-9]{" + str(length) + "}", row[name]) is not None,
                  "BIND_GATEWAY_REQUEST_IDENTITY")
        _need(row["source_commit"] != row["prior_commit"], "BIND_GATEWAY_SUCCESSOR")
        return row
    required = {
        "schema_version", "operation", "component", "dependency_digest",
        "source_commit", "source_sha256",
    }
    _need(len(raw) <= 4096 and isinstance(row, dict)
          and set(row) - {"baseline_commit", "research_idle_digest"} == required
          and type(row["schema_version"]) is int and row["schema_version"] == 6
          and row["operation"] == "BIND_SEALED_DEPENDENCY"
          and isinstance(row["component"], str) and row["component"] in _OWNERS,
          "BIND_REQUEST")
    for key, length in (("dependency_digest", 64), ("source_sha256", 64),
                        ("source_commit", 40)):
        _need(isinstance(row[key], str) and
              re.fullmatch("[a-f0-9]{" + str(length) + "}", row[key]) is not None,
              "BIND_REQUEST_IDENTITY")
    baseline = row.get("baseline_commit", row["source_commit"])
    _need(isinstance(baseline, str) and re.fullmatch("[a-f0-9]{40}", baseline) is not None,
          "BIND_REQUEST_IDENTITY")
    if row["component"] in _TRADING_ENTRY_OWNERS:
        _need(baseline == row["source_commit"], "BIND_ENTRY_UNCHANGED_SOURCE")
    if row["component"] in _RESEARCH_OWNERS:
        _need(isinstance(row.get("research_idle_digest"), str)
              and re.fullmatch(r"[a-f0-9]{64}", row["research_idle_digest"]) is not None,
              "BIND_RESEARCH_INVENTORY_REQUEST")
    else:
        _need("research_idle_digest" not in row, "BIND_REQUEST")
    return {**row, "baseline_commit": baseline}


def _parse_private_dependency_request(row: dict[str, Any], raw: bytes) -> dict[str, Any]:
    required = {"schema_version", "operation", "component", "dependency_digest",
                "source_commit", "source_sha256", "prior_request_main",
                "prior_request_sha256", "entry_sub_request_sha256"}
    _need(len(raw) <= 4096 and set(row) == required
          and type(row["schema_version"]) is int and row["schema_version"] == 6
          and row["component"] == "PRIVATE_RUNTIME", "BIND_PRIVATE_REQUEST")
    for key, length in (("dependency_digest", 64), ("source_commit", 40),
                        ("source_sha256", 64), ("prior_request_main", 40),
                        ("prior_request_sha256", 64), ("entry_sub_request_sha256", 64)):
        _need(isinstance(row[key], str)
              and re.fullmatch("[a-f0-9]{" + str(length) + "}", row[key]) is not None,
              "BIND_PRIVATE_REQUEST_IDENTITY")
    return row


def _parse_exit_dependency_request(row: dict[str, Any], raw: bytes) -> dict[str, Any]:
    identities = {
        "source_commit": 40, "source_compatibility_commit": 40,
        "source_sha256": 64, "dependency_digest": 64, "prior_unit_sha256": 64,
        "archive_sha256": 64, "manifest_sha256": 64, "payload_sha256": 64,
        "dependency_lock_sha256": 64, "restart_python_sha256": 64,
    }
    _need(len(raw) <= 4096 and set(row) == {
        "schema_version", "operation", "component", *identities,
    } and type(row["schema_version"]) is int and row["schema_version"] == 6
          and row["component"] == "EXIT"
          and row["operation"] == "BIND_SEALED_DEPENDENCY_EXIT", "BIND_EXIT_REQUEST")
    for name, length in identities.items():
        _need(isinstance(row[name], str)
              and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", row[name]) is not None,
              "BIND_EXIT_REQUEST_IDENTITY")
    return row


def _load_exit_binding(reviewed_main: str, git_bytes: Callable[..., bytes],
                       state_root: Path) -> Any:
    """Only this owner loads the additional fixed reviewed readback modules."""
    from component_release_host import _component_closure_matches, _protected, _write

    closure = Path(__file__).resolve().parent
    _need(_component_closure_matches(closure, state_root), "BIND_EXIT_MANAGEMENT_CLOSURE")
    _protected(closure, directory=True)
    names = (
        "component_release_exit_rollback_attestation",
        "component_release_exit_owner_preflight",
        "component_release_exit_unit_spec",
        "component_release_exit_new_install",
        "component_release_exit_process_readback",
        "component_dependency_exit",
    )
    for name in names:
        path = closure / (name + ".py")
        data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
        _need(0 < len(data) <= 1024 * 1024, "BIND_EXIT_MODULE_BOUNDS")
        compile(data, name, "exec")
        if path.exists():
            _protected(path)
            _need(path.read_bytes() == data, "BIND_EXIT_MODULE_DRIFT")
        else:
            _need(name not in sys.modules, "BIND_EXIT_MODULE_PREEXISTING")
            _write(path, data, 0, 0o400)
    for name in names:
        module = importlib.import_module(name)
        _need(Path(module.__file__).resolve() == closure / (name + ".py"),
              "BIND_EXIT_MODULE_IDENTITY")
    return sys.modules[names[-1]]


def _candidate_pythonpath(owner: BindingOwner, root: Path, dependency: Path) -> str:
    paths = [str(dependency / "usr/lib/python3.12/site-packages")]
    if owner.local_sources:
        paths.insert(0, str(root / "src"))
    if owner.entry_imports:
        parent = Path(owner.entry).parent
        _need(owner.nested_entry and any(Path(name).parent == parent
                                        for name in owner.local_sources), "BIND_ENTRY_IMPORT_SCOPE")
        paths.insert(0, str(root / parent))
    return ":".join(paths)


def owner_binding(owner: BindingOwner, old: bytes, root: Path, dependency: Path) -> bytes:
    """Only the reviewed owner's exact previous command may be replaced."""
    if owner.component in _TRADING_ENTRY_OWNERS:
        _need(root == _COMPONENTS / owner.root_name / "releases" / root.name,
              "BIND_ENTRY_ROOT")
        binding = trading_dependency_binding(
            component="ENTRY", unit=owner.unit, sub=_TRADING_SUB, prior=old,
            source_commit=root.name, dependency_digest=dependency.name,
        )
        return _entry_reader_unit(owner, binding)
    suffix = (" " + " ".join(owner.argv)) if owner.argv else ""
    current = owner.legacy_root / "current"
    prior = (f"ExecStart={owner.python_at(current)} {current / owner.entry}"
             + suffix + "\n").encode("ascii")
    prior_pythonpath = owner.prior_pythonpath_exact
    if prior_pythonpath is None and (
        (owner.local_sources and not owner.nested_entry) or owner.prior_pythonpath
    ):
        prior_pythonpath = str(current / "src")
    if prior_pythonpath is not None:
        prior_path = ("Environment=PYTHONPATH=" + prior_pythonpath + "\n").encode("ascii")
        _need(old.count(prior_path) == 1, "BIND_PRIOR_PYTHONPATH")
        old = old.replace(prior_path, b"", 1)
    layout_error = "BIND_PRIOR_TEMPLATE_PATHS" if owner.prior_fragment else "BIND_PRIOR_LAYOUT"
    if owner.prior_cwd or owner.prior_fragment:
        old_cwd = ("WorkingDirectory=" + str(current) + "\n").encode("ascii")
        _need(old.count(old_cwd) == 1, layout_error)
        old = old.replace(old_cwd, b"", 1)
    if owner.prior_readonly or owner.prior_fragment:
        old_read = ("ReadOnlyPaths=" + str(current) + "\n").encode("ascii")
        _need(old.count(old_read) == 1, layout_error)
        old = old.replace(
            old_read, ("ReadOnlyPaths=" + str(root) + "\n").encode("ascii"), 1,
        )
    _need(old.count(prior) == 1 and old.count(b"ExecStart=") == 1
          and b"WorkingDirectory=" not in old and b"PYTHONPATH=" not in old,
          "BIND_PRIOR_COMMAND")
    pythonpath = _candidate_pythonpath(owner, root, dependency)
    new = (
        "WorkingDirectory=" + str(root) + "\n"
        "Environment=PYTHONPATH=" + pythonpath + "\n"
        "ExecStart=" + str(dependency / dep._LAUNCHER) + " -B -S -P "
        + str(root / owner.script_name) + suffix + "\n"
    ).encode("ascii")
    return old.replace(prior, new, 1)


def _entry_reader_unit(owner: BindingOwner, binding: bytes) -> bytes:
    """Render the proposed unit contract without reading or provisioning secrets.

    Approved credential delivery and actual SCRAM authentication are
    separate prerequisites. Historical artifacts retain exact unit bytes.
    """
    if not owner.entry_reader_delivery:
        return binding
    _need(owner.component in _ENTRY_READER_ROLES
          and owner.unit == _TRADING_ENTRY_OWNERS[owner.component].unit
          and _ENTRY_READER_SOURCE in owner.local_sources, "ENTRY_READER_UNIT_SCOPE")
    _need(binding.count(b"[Service]\n") == 1 and not re.search(
        rb"(?m)^\s*(?:LoadCredential(?:Encrypted)?|SetCredential(?:Encrypted)?|ImportCredential)\s*=",
        binding,
    ), "ENTRY_READER_UNIT_CREDENTIAL_DRIFT")
    line = ("LoadCredentialEncrypted=registry-reader-password:"
            + _ENTRY_READER_CREDENTIAL_PATHS[owner.component] + "\n").encode("ascii")
    return binding.replace(b"[Service]\n", b"[Service]\n" + line, 1)


def _entry_registry_preflight(
    *, candidate: dict[str, str], prior: dict[str, str], generation_id: str,
) -> None:
    """Prove actual scoped SCRAM and candidate identity before the registry fence.

    The same named encrypted credential delivery is exercised in a fixed
    disposable unit. No secret is passed through argv, stdout or controller
    environment. No baseline writes, service switch or activation authority.
    """
    fields = {"component_id", "release_id", "source_commit", "artifact_digest",
              "dependency_closure_digest"}
    _need(set(candidate) == set(prior) == fields
          and candidate["component_id"] == prior["component_id"]
          and candidate["component_id"] in _ENTRY_READER_ROLES
          and candidate["dependency_closure_digest"] == prior["dependency_closure_digest"]
          and candidate["source_commit"] != prior["source_commit"]
          and isinstance(generation_id, str)
          and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", generation_id) is not None,
          "ENTRY_PREFLIGHT_SCOPE")
    for release in (prior, candidate):
        _need(re.fullmatch(r"[a-f0-9]{40}", release["source_commit"]) is not None
              and all(re.fullmatch(r"[a-f0-9]{64}", release[key]) is not None
                      for key in ("artifact_digest", "dependency_closure_digest")),
              "ENTRY_PREFLIGHT_IDENTITY")
    component = candidate["component_id"]
    owner = _TRADING_ENTRY_OWNERS[component]
    root = _COMPONENTS / owner.root_name / "releases" / candidate["source_commit"]
    dependency = _COMPONENTS / "dependencies" / candidate["dependency_closure_digest"]
    unit = "cripta-entry-registry-preflight-" + component.removeprefix("ENTRY_").lower()
    payload = dep.canonical({"candidate": candidate, "prior": prior,
                             "generation_id": generation_id}).decode("ascii")
    # Read only the *current* selected member via the actual independently
    # authenticated role. A candidate cannot read a future selection as if
    # it were already active. Endpoint rehearsal is a separate required gate.
    program = """
import grp,json,sys
from pathlib import Path
import psycopg
from bybit_workbench.component_compatibility_registry import ComponentRelease, ResolutionState
from bybit_workbench.component_registry_runtime import RuntimeReceiptReader
from bybit_workbench.p90_component_contracts import declared_requirements
from bybit_workbench.p90_registry_entry_input import (
    ENTRY_READER_CREDENTIAL_DELIVERY, loaded_entry_release, preflight_password,
)
req=json.loads(sys.argv[1])
candidate=ComponentRelease(**req['candidate'])
prior=ComponentRelease(**req['prior'])
component=candidate.component_id
gid=grp.getgrnam('cripta').gr_gid
if ENTRY_READER_CREDENTIAL_DELIVERY!='SYSTEMD_ENCRYPTED_ROLE_V1':
    raise RuntimeError('ENTRY_PREFLIGHT_DELIVERY')
loaded=loaded_entry_release(component,Path.cwd()/'operations/connectivity/universal_entry_consumer.py',gid=gid)
if loaded!=candidate:
    raise RuntimeError('ENTRY_PREFLIGHT_LOADED')
reader=RuntimeReceiptReader.production(reader_gid=gid)
selected=reader.read_authenticated_local(prior,approved_password=lambda role:preflight_password(component,role))
if (selected.release!=prior or not selected.database_verified
        or selected.control_plane!='VERIFIED_DB_SELECTION'
        or selected.receipt().get('generation_id')!=req['generation_id']):
    raise RuntimeError('ENTRY_PREFLIGHT_SELECTION')
requirements=declared_requirements(prior)
if len(requirements)!=2 or any(
    (decision:=selected.resolve(required)).state!=ResolutionState.COMPATIBLE
    or decision.provider is None or decision.generation_id!=req['generation_id']
    for required in requirements
):
    raise RuntimeError('ENTRY_PREFLIGHT_INPUT')
reader.assert_current(selected)
print('ENTRY_REGISTRY_AUTH_PREFLIGHT=PASS')
"""
    command = [
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--unit=" + unit, "--property=Type=oneshot",
        "--property=User=cripta", "--property=Group=cripta",
        "--property=WorkingDirectory=" + str(root),
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=PrivateTmp=yes",
        "--property=RestrictAddressFamilies=AF_UNIX", "--property=TimeoutStartSec=25",
        "--property=LoadCredentialEncrypted=registry-reader-password:"
        + _ENTRY_READER_CREDENTIAL_PATHS[component],
        "/usr/bin/env", "CRIPTA_RELEASE_COMMIT=" + candidate["source_commit"],
        "PYTHONPATH=" + str(root / "src") + ":" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", program, payload,
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=35, check=False,
                                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("ENTRY_REGISTRY_AUTH_PREFLIGHT_UNVERIFIED") from None
    # Never echo child stderr, credential content or driver diagnostics.
    _need(result.returncode == 0
          and result.stdout == b"ENTRY_REGISTRY_AUTH_PREFLIGHT=PASS\n",
          "ENTRY_REGISTRY_AUTH_PREFLIGHT_UNVERIFIED")


def trading_dependency_binding(
    *, component: str, unit: str, sub: str, prior: bytes, source_commit: str,
    dependency_digest: str,
) -> bytes:
    """Pure reviewed binding renderer; no activation or service authority.

    Preserve account settings and the real SUB BindsTo edge. Explicit exec
    environment overrides the legacy EnvironmentFile identity and Python path.
    """
    from component_release_runtime import pinned_binding

    _need(re.fullmatch(r"ta-[a-f0-9]{32}", sub) is not None
          and re.fullmatch(r"[a-f0-9]{40}", source_commit) is not None
          and re.fullmatch(r"[a-f0-9]{64}", dependency_digest) is not None,
          "BIND_TRADING_IDENTITY")
    units = {
        "PRIVATE_RUNTIME": ("cripta-private-runtime.service",
                            f"cripta-private-runtime@{sub}.service"),
        "ENTRY": ("cripta-universal-entry-consumer.service",
                  f"cripta-universal-entry-consumer@{sub}.service"),
    }
    _need(component in units and unit in units[component], "BIND_TRADING_OWNER")
    is_sub = unit == units[component][1]
    private = component == "PRIVATE_RUNTIME"
    root_name = "private_runtime" if private else ("entry_sub" if is_sub else "entry_main")
    root = _COMPONENTS / root_name / "releases" / source_commit
    dependency = _COMPONENTS / "dependencies" / dependency_digest
    entry = ("operations/connectivity/private_runtime.py" if private
             else "operations/connectivity/universal_entry_consumer.py")
    paths = [root / "src"]
    if private:
        paths.extend((root / "operations/connectivity", root / "research/server/connectivity"))
    paths.append(dependency / "usr/lib/python3.12/site-packages")
    pythonpath = ":".join(map(str, paths))
    suffix = " --sub-account=" + sub if private and is_sub else (
        " --sub-account=%i" if is_sub else "")
    command = (
        f"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT={source_commit} "
        f"PYTHONPATH={pythonpath} {dependency / dep._LAUNCHER} "
        f"-B -S -P {root / entry}{suffix}\n"
    ).encode("ascii")
    if private:
        _need(prior == pinned_binding(component, unit, source_commit),
              "BIND_TRADING_PRIVATE_PRIOR")
        old = f"ExecStart={root / '.venv/bin/python'} -B {root / entry}{suffix}\n"
        _need(prior.count(old.encode()) == 1, "BIND_TRADING_PRIVATE_COMMAND")
        return prior.replace(old.encode(), command, 1)
    current = _LEGACY_RUNTIME / "current"
    old = f"ExecStart={current / '.venv/bin/python'} {current / entry}{suffix}\n"
    cwd = f"WorkingDirectory={current}\n".encode()
    oldpath = (
        f"Environment=PYTHONPATH={current / 'src'}:"
        f"{current / '.venv/lib/python3.12/site-packages'}\n"
    ).encode()
    expected_edge = b"BindsTo=cripta-private-runtime@%i.service\n"
    _need(len(prior) <= 16384 and prior.count(old.encode()) == prior.count(cwd)
          == prior.count(oldpath) == prior.count(b"ExecStart=") == 1
          and prior.count(b"BindsTo=") == int(is_sub)
          and prior.count(expected_edge) == int(is_sub), "BIND_TRADING_ENTRY_PRIOR")
    result = prior.replace(old.encode(), command, 1).replace(
        cwd, f"WorkingDirectory={root}\n".encode(), 1,
    ).replace(oldpath, f"Environment=PYTHONPATH={pythonpath}\n".encode(), 1)
    _need(str(current).encode() not in result, "BIND_TRADING_LEGACY_PATH")
    return result


def latency_binding(old: bytes, root: Path, dependency: Path) -> bytes:
    return owner_binding(_OWNERS["BYBIT_LATENCY"], old, root, dependency)


def _binding_stop_scope(owner: BindingOwner, fields: dict[str, str]) -> bool:
    if owner.component == "ENTRY_SUB":
        return (not fields["DropInPaths"]
                and fields["BindsTo"] == "cripta-private-runtime@" + _TRADING_SUB + ".service"
                and all(not fields[k] for k in _STOP_EDGES if k != "BindsTo"))
    if owner.component == "SAFETY_OBSERVER":
        return (fields["DropInPaths"] == str(_SAFETY_DROPIN)
                and fields["PartOf"] == "cripta-dns-override.service"
                and all(not fields[key] for key in _STOP_EDGES if key != "PartOf"))
    return not fields["DropInPaths"] and all(not fields[key] for key in _STOP_EDGES)


def _binding_unit(owner: BindingOwner) -> dict[str, str]:
    from component_release_host import _ctl

    keys = ("Id", "MainPID", "NRestarts", "ActiveState", "SubState",
            "NeedDaemonReload", "FragmentPath", "DropInPaths", "User", "Group",
            "ExecStart", *_STOP_EDGES)
    args = ["show", owner.unit]
    for key in keys:
        args.extend(("-p", key))
    fields = dict(line.split("=", 1) for line in _ctl(*args).splitlines() if "=" in line)
    _need(set(fields) == set(keys) and fields["Id"] == owner.unit
          and fields["User"] == fields["Group"] == "cripta"
          and fields["FragmentPath"] in (str(owner.unit_path), str(owner.prior_unit_path))
          and _binding_stop_scope(owner, fields)
          and fields["MainPID"].isdigit() and fields["NRestarts"].isdigit(), "BIND_UNIT_SCOPE")
    if owner.component == "SAFETY_OBSERVER":
        _need(dep.digest(_unit_file(_SAFETY_DROPIN)) == _SAFETY_DROPIN_SHA256,
              "BIND_SAFETY_DNS_DROPIN")
    return fields


def _unit_file(path: Path) -> bytes:
    from component_release_host import _protected

    info = _protected(path)
    _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o644, "BIND_UNIT_MODE")
    return path.read_bytes()


def _unit_bytes(owner: BindingOwner, prior: bytes) -> bytes:
    """An instance specialization must leave the shared template byte-identical."""
    if owner.prior_fragment:
        _need(_unit_file(owner.prior_unit_path) == prior, "BIND_TEMPLATE_DRIFT")
        if not os.path.lexists(owner.unit_path):
            return prior
        actual = _unit_file(owner.unit_path)
        _need(actual != prior, "BIND_INSTANCE_AMBIGUOUS")
        return actual
    return _unit_file(owner.unit_path)


def _binding_status(owner: BindingOwner) -> dict[str, Any]:
    _need(owner.status is not None, "BIND_STATUS_PATH")
    assert owner.status is not None
    try:
        row = json.loads(owner.status.read_bytes())
    except (OSError, ValueError) as exc:
        raise RuntimeError("BIND_STATUS_UNAVAILABLE") from exc
    _need(isinstance(row, dict), "BIND_STATUS")
    return row


def _public_sample(row: dict[str, Any], *, started: float, previous: int) -> int:
    """A live public stream must advance; active systemd alone is insufficient."""
    _need(row.get("state") == "connected" and type(row.get("messages")) is int
          and row["messages"] > previous and type(row.get("connected_since_epoch")) is int
          and row["connected_since_epoch"] >= int(started) - 1
          and type(row.get("updated_at_epoch")) is int
          and 0 <= time.time() - row["updated_at_epoch"] <= 5
          and type(row.get("last_message_epoch_ms")) is int
          and 0 <= time.time() - row["last_message_epoch_ms"] / 1000 <= 5,
          "BIND_PUBLIC_PROGRESS")
    return int(row["messages"])


def _health_sample(row: dict[str, Any], *, started: float, previous: int) -> int:
    """A monitor must report fresh observations, not artificially become green."""
    stamp = row.get("checked_at_epoch")
    _need(type(stamp) is int and stamp >= int(started) - 1
          and 0 <= time.time() - stamp <= 22 and stamp >= previous
          and row.get("state") in ("green", "yellow", "red")
          and isinstance(row.get("issues"), list)
          and all(isinstance(i, dict) and i.get("severity") in ("red", "yellow")
                  and isinstance(i.get("code"), str) for i in row["issues"]),
          "BIND_HEALTH_PROGRESS")
    return int(stamp)


def _correlator_sample(row: dict[str, Any], *, started: float, previous: int,
                       provenance: str) -> int:
    """Require a completed causal observation cycle, even if no new event arrived."""
    try:
        stamp = datetime.fromisoformat(row["updated_at"])
        _need(stamp.tzinfo is not None, "BIND_CORRELATOR_TIME")
        epoch = stamp.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("BIND_CORRELATOR_TIME") from exc
    value = int(epoch * 1000)
    _need(epoch >= started - 1 and 0 <= time.time() - epoch <= 22 and value >= previous
          and row.get("status") == "RUNNING"
          and row.get("source_commit") == provenance
          and row.get("correlator_version") == "dispatcher-v2-context-correlator-v2"
          and row.get("trading_effect") == "NONE"
          and row.get("observed_context") == "YES" and row.get("consumed_context") == "NO"
          and type(row.get("linked_total")) is int and row["linked_total"] >= 0
          and type(row.get("cycle_inserted")) is int and row["cycle_inserted"] >= 0,
          "BIND_CORRELATOR_PROGRESS")
    return value


def _dispatcher_sample(row: dict[str, Any], *, started: float, previous: int,
                       provenance: str) -> int:
    """A passive Dispatcher must finish a real cycle, even with MAYAK paused."""
    try:
        stamp = datetime.fromisoformat(row["updated_at"])
        _need(stamp.tzinfo is not None, "BIND_DISPATCHER_TIME")
        epoch = stamp.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("BIND_DISPATCHER_TIME") from exc
    value = int(epoch * 1000)
    cycle = row.get("cycle")
    _need(epoch >= started - 1 and 0 <= time.time() - epoch <= 22 and value >= previous
          and row.get("status") == "RUNNING"
          and row.get("source_commit") == provenance
          and row.get("dispatcher_version") == "dispatcher-v2.2"
          and row.get("trading_effect") == "NONE"
          and row.get("coin_market_rating") == "NOT_IMPLEMENTED"
          and row.get("legacy_profile_runtime") == "DISABLED"
          and type(row.get("stored_coin_contexts")) is int and row["stored_coin_contexts"] >= 0
          and isinstance(cycle, dict)
          and set(cycle) == {"global_contexts_published", "coin_contexts_published",
                             "capacity_snapshots_published"}
          and all(type(n) is int and n >= 0 for n in cycle.values())
          and isinstance(row.get("latest_global_context_id"), str)
          and row["latest_global_context_id"].startswith("DGC-")
          and isinstance(row.get("latest_capacity_snapshot_id"), str)
          and row["latest_capacity_snapshot_id"].startswith("DTC-"),
          "BIND_DISPATCHER_PROGRESS")
    return value


_POSITION_ACCOUNT = "ta-2122c81ecff14f3b85b102db605212f7"


def _position_sample(row: dict[str, Any], *, started: float, previous: int) -> int:
    """Observe committed information-only cycles without manufacturing positions."""
    try:
        stamp = datetime.fromisoformat(row["observed_at"])
        _need(stamp.tzinfo is not None, "BIND_POSITION_TIME")
        epoch = stamp.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("BIND_POSITION_TIME") from exc
    value = int(epoch * 1000)
    _need(epoch >= started - 1 and 0 <= time.time() - epoch <= 10 and value >= previous
          and row.get("service") == "position_supervisor"
          and row.get("state") == "RUNNING"
          and row.get("trading_account_id") == _POSITION_ACCOUNT
          and row.get("trading_rights") == "NONE"
          and row.get("authority") == "POSITION_SUPERVISOR_INFORMATION_ONLY_V36"
          and type(row.get("open_positions")) is int and row["open_positions"] >= 0,
          "BIND_POSITION_PROGRESS")
    return value


_ACCOUNT_POSITION_SUB = "ta-853ac5fcd58185697396d33cd57459fa"


def _account_position_sample(row: dict[str, Any], *, started: float, previous: int) -> int:
    try:
        stamp = datetime.fromisoformat(row["observed_at"])
        _need(stamp.tzinfo is not None, "BIND_ACCOUNT_POSITION_TIME")
        epoch = stamp.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("BIND_ACCOUNT_POSITION_TIME") from exc
    value = int(epoch * 1000)
    _need(epoch >= started - 1 and 0 <= time.time() - epoch <= 40 and value >= previous
          and row.get("state") == "SAMPLED_PARTIAL"
          and row.get("trading_rights") == "NONE"
          and type(row.get("sampled")) is int and row["sampled"] >= 0,
          "BIND_ACCOUNT_POSITION_PROGRESS")
    return value


def _next_import_code(owner: BindingOwner) -> str:
    """Import only: guard project module origin and never invoke a worker loop."""
    registered = _NEXT_OWNERS.get(owner.component)
    _need(registered == owner or (registered is not None
          and owner.component in _SUCCESSOR_ADDITIONAL_SOURCES
          and _successor_owner(registered) == owner), "BIND_NEXT_OWNER_SCOPE")
    exports = {
        "JOB_INTAKE": ("main", "accept"),
        "JOB_RUNNER": ("main", "next_job", "execute"),
    }.get(owner.component, ("main",))
    return f"""
import runpy,sys,socket
from pathlib import Path
def blocked(*args,**kwargs):
    raise RuntimeError('BIND_IMPORT_SIDE_EFFECT')
socket.socket.connect=blocked
socket.create_connection=blocked
root=Path(sys.argv[2]).parent.resolve()
allowed=set({owner.local_sources!r})
if allowed:
    import psycopg
    psycopg.connect=blocked
    psycopg.Connection.connect=blocked
m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe')
assert all(callable(m[name]) for name in {exports!r})
if {owner.entry_imports!r}:
    import sub_ws_technical_recovery_adapter as adapter
    assert callable(adapter.run_once)
loaded=set()
for name,module in tuple(sys.modules.items()):
    if name.startswith('bybit_workbench') or name=='sub_ws_technical_recovery_adapter':
        path=Path(module.__file__).resolve()
        assert path.is_relative_to(root), name
        loaded.add(str(path.relative_to(root)))
assert loaded <= allowed
assert bool(loaded)==bool(allowed)
print('BIND_IMPORT_PASS')
"""


# These owners publish after an actual completed worker cycle, not on startup.
_NEXT_MONITORS = frozenset({
    "UNIVERSAL_EXIT_SHADOW", "LIFECYCLE_SUPERVISOR", "ACCOUNT_LIFECYCLE_SUB",
    "RUNTIME_RECOVERY_SUPERVISOR",
})
_RECOVERY_JOURNAL = Path("/var/lib/cripta-runtime-recovery/ws_technical.json")
_RESEARCH_OWNERS = frozenset({"JOB_INTAKE", "JOB_RUNNER"})
_OWNERS.update({key: _NEXT_OWNERS[key] for key in _NEXT_MONITORS | _RESEARCH_OWNERS})
_RESEARCH_JOB_ROOT = Path("/data/cripta/jobs")
_RESEARCH_INCOMING = Path("/srv/cripta-share/incoming/jobs")


def _research_inventory() -> dict[str, Any]:
    """Never delete/reclassify old running or staging entries."""
    result: dict[str, Any] = {}
    for key, root in (("running", _RESEARCH_JOB_ROOT / "running"),
                      ("staging", _RESEARCH_JOB_ROOT / "intake/staging")):
        _need(root.is_dir() and not root.is_symlink(), "BIND_RESEARCH_QUEUE_SCOPE")
        rows = []
        for path in sorted(root.iterdir(), key=lambda item: item.name):
            st = path.lstat()
            _need(stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode),
                  "BIND_RESEARCH_INVENTORY_TYPE")
            rows.append([path.name, st.st_ino, st.st_ctime_ns, st.st_mode])
        result[key] = rows
    return result


def _research_idle_inventory(expected: str) -> None:
    queued = _RESEARCH_JOB_ROOT / "queued"
    _need(queued.is_dir() and not queued.is_symlink()
          and _RESEARCH_INCOMING.is_dir() and not _RESEARCH_INCOMING.is_symlink(),
          "BIND_RESEARCH_QUEUE_SCOPE")
    _need(not any(queued.iterdir()) and not any(_RESEARCH_INCOMING.glob("*.zip")),
          "BIND_RESEARCH_QUEUE_BUSY")
    _need(dep.digest(dep.canonical(_research_inventory())) == expected,
          "BIND_RESEARCH_INVENTORY_DRIFT")


def _research_process(owner: BindingOwner, pid: int, *, paused: bool) -> tuple[str, int]:
    """Exact singleton cgroup; the predecessor has default SIGTERM semantics."""
    _need(owner.component in _RESEARCH_OWNERS and pid > 0, "BIND_RESEARCH_PROCESS_SCOPE")
    proc = Path("/proc") / str(pid)
    group = "/system.slice/" + owner.unit
    cg = Path("/sys/fs/cgroup") / group.lstrip("/")
    try:
        ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
        fields = dict(line.split(":", 1) for line in
                      (proc / "status").read_text().splitlines() if ":" in line)
        term_bit = 1 << (signal.SIGTERM - 1)
        _need((proc / "cgroup").read_text().strip() == "0::" + group
              and (cg / "cgroup.procs").read_text().split() == [str(pid)]
              and not any(p.is_dir() for p in cg.iterdir())
              and fields["Threads"].strip() == "1"
              and not any(int(fields[k], 16) & term_bit for k in ("SigBlk", "SigCgt", "SigIgn"))
              and not (proc / "task" / str(pid) / "children").read_text().strip(),
              "BIND_RESEARCH_PROCESS_BUSY")
        state = fields["State"].strip().split()[0]
        if paused:
            _need(state == "T", "BIND_RESEARCH_NOT_PAUSED")
        else:
            _need(state == "S" and (proc / "wchan").read_text().strip() == "hrtimer_nanosleep",
                  "BIND_RESEARCH_NOT_IDLE")
        _need((proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == ticks,
              "BIND_RESEARCH_PID_DRIFT")
        return ticks, int(fields["voluntary_ctxt_switches"])
    except (OSError, KeyError, ValueError, IndexError) as exc:
        raise RuntimeError("BIND_RESEARCH_PROCESS_UNVERIFIED") from exc


def _research_successor_source(owner: BindingOwner, source: bytes) -> None:
    """Preserve the reviewed child-interpreter contract of the job runner."""
    _need(owner.component in _RESEARCH_OWNERS and bool(source),
          "SUCCESSOR_RESEARCH_SOURCE")
    tree = ast.parse(source)
    if owner.component == "JOB_RUNNER":
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == "run"
                 and isinstance(node.func.value, ast.Name)
                 and node.func.value.id == "subprocess"]
        _need(len(calls) == 1 and bool(calls[0].args), "SUCCESSOR_RESEARCH_CHILD")
        argv = calls[0].args[0]
        _need(isinstance(argv, ast.List) and len(argv.elts) >= 3
              and all(isinstance(node, ast.Constant) and node.value == expected
                      for node, expected in zip(
                          argv.elts[:2], ("/usr/bin/python3", "-I"), strict=True,
                      )), "SUCCESSOR_RESEARCH_CHILD")


def _research_idle_sample(owner: BindingOwner, pid: int, expected: str) -> int:
    _research_idle_inventory(expected)
    _, cycles = _research_process(owner, pid, paused=False)
    return cycles


def _research_stop(owner: BindingOwner, pid: int, expected: str,
                   stop: Callable[[], None], no_pending_job: Callable[[], bool],
                   record: Callable[..., None]) -> None:
    """Pause the exact PID, prove no in-flight job, then use normal systemd stop.

    systemd sends SIGCONT after KillSignal=SIGTERM. The unchanged worker
    uses default SIGTERM handling. On admission refusal resume the same PID.
    No signal is sent to a research child or a reused numeric PID.
    """
    from component_release_host import _ctl

    fields = dict(line.split("=", 1) for line in _ctl(
        "show", "--all", owner.unit, "-p", "KillMode", "-p", "KillSignal",
        "-p", "ExecStop", "-p", "ExecStopPost", "-p", "SendSIGHUP",
    ).splitlines() if "=" in line)
    _need(fields.get("KillMode") == "control-group" and fields.get("KillSignal") == "15"
          and fields.get("SendSIGHUP") == "no"
          and not fields.get("ExecStop") and not fields.get("ExecStopPost")
          and set(fields) <= {"KillMode", "KillSignal", "SendSIGHUP", "ExecStop", "ExecStopPost"},
          "BIND_RESEARCH_STOP_CONTRACT")
    _research_idle_inventory(expected)
    ticks, _ = _research_process(owner, pid, paused=False)
    fd = os.pidfd_open(pid)
    paused = False
    stop_started = False
    try:
        _need(_research_process(owner, pid, paused=False)[0] == ticks
              and no_pending_job(), "BIND_RESEARCH_PID_DRIFT")
        record("RESEARCH_QUIESCE_INTENT", pid=pid, start_ticks=ticks,
               idle_inventory_sha256=expected)
        signal.pidfd_send_signal(fd, signal.SIGSTOP)
        paused = True
        deadline = time.monotonic() + 2
        while True:
            try:
                observed, _ = _research_process(owner, pid, paused=True)
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
                continue
            break
        _need(observed == ticks and no_pending_job(), "BIND_RESEARCH_PID_DRIFT")
        _research_idle_inventory(expected)
        record("RESEARCH_QUIESCENT", pid=pid, start_ticks=ticks,
               idle_inventory_sha256=expected)
        stop_started = True
        stop()
    finally:
        try:
            # If systemd has a pending stop, it owns TERM/CONT ordering.
            if paused and (not stop_started or no_pending_job()):
                try:
                    signal.pidfd_send_signal(fd, signal.SIGCONT)
                except ProcessLookupError:
                    pass
        finally:
            os.close(fd)



def _research_pause_intent(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    # A controller interruption before a proved stop may leave its exact
    # previous process suspended. Reconcile only that process, never replay stop.
    if not events or events[-1].get("phase") not in {
        "RESEARCH_QUIESCE_INTENT", "RESEARCH_QUIESCENT",
        "DEPLOY_STOP_INTENT", "ROLLBACK_STOP_INTENT",
    }:
        return None
    for event in reversed(events):
        if event.get("phase") == "RESEARCH_QUIESCE_INTENT":
            return event
        if event.get("phase") not in {
            "RESEARCH_QUIESCENT", "DEPLOY_STOP_INTENT", "ROLLBACK_STOP_INTENT",
        }:
            break
    return None


def _research_reconcile_pause(owner: BindingOwner, event: dict[str, Any],
                              prior: bytes, candidate: bytes, expected: str) -> int:
    from component_release_host import _ctl

    _need(owner.component in _RESEARCH_OWNERS
          and event.get("idle_inventory_sha256") == expected
          and type(event.get("pid")) is int and event["pid"] > 0
          and isinstance(event.get("start_ticks"), str)
          and event["start_ticks"].isdigit(), "BIND_RESEARCH_RECONCILE_INTENT")
    pid, ticks = event["pid"], event["start_ticks"]
    current = _binding_unit(owner)
    actual = _unit_bytes(owner, prior)
    _need(actual in (prior, candidate) and current["ActiveState"] == "active"
          and current["SubState"] == "running" and current["MainPID"] == str(pid)
          and current["NRestarts"] == "0" and current["NeedDaemonReload"] == "no",
          "BIND_RESEARCH_RECONCILE_STATE")
    _need(not any(owner.unit in line.split()
                  for line in _ctl("list-jobs", "--no-legend", "--plain").splitlines()),
          "BIND_RESEARCH_RECONCILE_PENDING")
    proc = Path("/proc") / str(pid)
    _need((proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == ticks,
          "BIND_RESEARCH_RECONCILE_PID")
    fd = os.pidfd_open(pid)
    try:
        _need((proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == ticks,
              "BIND_RESEARCH_RECONCILE_PID")
        fields = dict(line.split(":", 1) for line in
                      (proc / "status").read_text().splitlines() if ":" in line)
        state = fields["State"].strip().split()[0]
        _need(state in ("T", "S", "R", "D"), "BIND_RESEARCH_RECONCILE_STATE")
        if state == "T":
            _need(_research_process(owner, pid, paused=True)[0] == ticks,
                  "BIND_RESEARCH_RECONCILE_PID")
            signal.pidfd_send_signal(fd, signal.SIGCONT)
        deadline = time.monotonic() + 2
        while True:
            fields = dict(line.split(":", 1) for line in
                          (proc / "status").read_text().splitlines() if ":" in line)
            if fields["State"].strip().split()[0] in ("S", "R", "D"):
                break
            _need(time.monotonic() < deadline, "BIND_RESEARCH_RECONCILE_RESUME")
            time.sleep(0.02)
        _need(_binding_unit(owner) == current and _unit_bytes(owner, prior) == actual
              and (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == ticks,
              "BIND_RESEARCH_RECONCILE_DRIFT")
        return pid
    finally:
        os.close(fd)


def registered_component_scope() -> dict[str, tuple[str, tuple[str, ...]]]:
    """One fixed inventory for release scope, preservation and registry.

    This is physical ownership, not authorization to update every member.
    The two job services are inventory members only; their own idle and
    workstream gates still apply. The management broker is not a package.
    """
    special = {
        "MARKET_SOURCE": ("market_source", ("cripta-native-public-trade-source.service",)),
        "ENTRY_OBSERVER": ("entry_observer", ("cripta-universal-entry-observer.service",)),
        "EXIT": ("exit", ("cripta-universal-exit-consumer.service",)),
        "GATEWAY": ("gateway", ("cripta-dashboard.service",)),
        "PRIVATE_RUNTIME": ("private_runtime", (
            "cripta-private-runtime.service",
            "cripta-private-runtime@" + _TRADING_SUB + ".service",
        )),
    }
    _need(not (set(_OWNERS) & set(special))
          and all(key == owner.component for key, owner in _OWNERS.items()),
          "REGISTERED_OWNER_IDENTITY")
    scope = {key: (owner.root_name, (owner.unit,)) for key, owner in _OWNERS.items()}
    scope.update(special)
    roots = [root for root, _ in scope.values()]
    units = [unit for _, members in scope.values() for unit in members]
    _need(len(scope) == len(set(roots)) == 23
          and len(units) == len(set(units)) == 24
          and all(re.fullmatch(r"[a-z0-9_]+", root) is not None for root in roots)
          and all(unit.endswith(".service")
                  and re.fullmatch(r"cripta-[a-z0-9@-]+", unit.removesuffix(".service")) is not None
                  for unit in units),
          "REGISTERED_OWNER_SCOPE")
    return scope


def _next_monitor_neighbors(owner: BindingOwner) -> tuple[str, ...]:
    # Derive from the same exact ownership graph as the registry collector.
    # The broker is independently protected, not a registered package.
    scope = registered_component_scope()
    _need(scope.get(owner.component) == (owner.root_name, (owner.unit,)),
          "BIND_NEXT_NEIGHBOR_OWNER")
    units = {unit for _, members in scope.values() for unit in members}
    units.add("cripta-real-service-broker.service")
    units.remove(owner.unit)
    _need(len(units) == 24, "BIND_NEXT_NEIGHBOR_SCOPE")
    return tuple(sorted(units))


def _next_monitor_status(owner: BindingOwner) -> dict[str, Any]:
    assert owner.status is not None
    try:
        with owner.status.open("rb") as stream:
            row = json.load(stream)
            stamp = os.fstat(stream.fileno()).st_mtime_ns // 1_000_000
        _need(isinstance(row, dict), "BIND_NEXT_STATUS")
        if owner.component == "RUNTIME_RECOVERY_SUPERVISOR":
            row = {**row, "journal_sha256": dep.digest(_RECOVERY_JOURNAL.read_bytes())}
        return {**row, "file_mtime_ms": stamp}
    except (OSError, ValueError) as exc:
        raise RuntimeError("BIND_NEXT_STATUS_UNAVAILABLE") from exc


def _next_monitor_sample(component: str, row: dict[str, Any], *, started: float,
                         previous: int, baseline: dict[str, Any]) -> int:
    _need(component in _NEXT_MONITORS, "BIND_NEXT_MONITOR_SCOPE")
    stamp = row.get("file_mtime_ms")
    ttl = 45 if component == "ACCOUNT_LIFECYCLE_SUB" else 25
    _need(type(stamp) is int and stamp >= int(started * 1000) - 1000
          and stamp >= previous and 0 <= time.time() - stamp / 1000 <= ttl,
          "BIND_NEXT_FRESHNESS")
    if component == "RUNTIME_RECOVERY_SUPERVISOR":
        evidence = row.get("evidence")
        old = baseline.get("evidence")
        _need(isinstance(evidence, dict) and isinstance(old, dict)
              and evidence.get("status") == "OBSERVE_ONLY"
              and evidence.get("release") == row.get("release") == baseline.get("release")
              and isinstance(row.get("release"), str)
              and re.fullmatch(r"[a-f0-9]{40}", row["release"]) is not None,
              "BIND_RECOVERY_IDENTITY")
        units = evidence.get("units")
        assert isinstance(old, dict)
        _need(isinstance(units, dict) and len(units) == 10
              and set(units) == set(old.get("units", {}))
              and all(isinstance(u, dict) and u.get("dispatch") is False
                      for u in units.values()), "BIND_RECOVERY_DISPATCH")
        technical = evidence.get("sub_ws_technical")
        _need(isinstance(technical, dict) and technical.get("state") == "BLOCKED"
              and technical.get("reason") == "RECOVERY_ATTEMPT_BUDGET_EXHAUSTED"
              and all(technical.get(k) is False for k in (
                  "exchange_mutation", "gate_change", "owner_arm_change"))
              and isinstance(row.get("journal_sha256"), str)
              and re.fullmatch(r"[a-f0-9]{64}", row["journal_sha256"]) is not None
              and row["journal_sha256"] == baseline.get("journal_sha256"),
              "BIND_RECOVERY_JOURNAL")
        return int(stamp)
    try:
        observed = datetime.fromisoformat(row["observed_at"])
        _need(observed.tzinfo is not None and observed.utcoffset() is not None,
              "BIND_NEXT_TIMESTAMP")
        observed_ms = int(observed.timestamp() * 1000)
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("BIND_NEXT_TIMESTAMP") from exc
    _need(observed_ms >= int(started * 1000) - 1000
          and 0 <= stamp - observed_ms <= ttl * 1000, "BIND_NEXT_TIMESTAMP")

    def counts(*keys: str) -> bool:
        return all(type(row.get(key)) is int and row[key] >= 0 for key in keys)

    if component == "UNIVERSAL_EXIT_SHADOW":
        _need(row.get("service") == "universal_exit_shadow" and row.get("state") == "RUNNING"
              and row.get("engine") == "UniversalExitEngine"
              and row.get("execution_rights") == "NONE"
              and row.get("consumer_instance_id") == baseline.get("consumer_instance_id")
              and bool(row.get("consumer_instance_id"))
              and counts("claimed_count", "blocked_count", "evaluations_recorded")
              and isinstance(row.get("claimed_positions"), list)
              and isinstance(row.get("blocked_positions"), list)
              and len(row["claimed_positions"]) == row["claimed_count"]
              and len(row["blocked_positions"]) == row["blocked_count"],
              "BIND_EXIT_SHADOW_CYCLE")
    elif component == "LIFECYCLE_SUPERVISOR":
        _need(row.get("service") == "lifecycle_supervisor" and row.get("state") == "RUNNING"
              and row.get("trading_rights") == "NONE"
              and counts("projected_events", "opened_faults", "resolved_faults")
              and isinstance(row.get("active_fault_codes"), list)
              and isinstance(row.get("critical_delivery"), dict)
              and isinstance(row.get("exposure_audit"), dict)
              and isinstance(row.get("protection_audit"), dict)
              and row.get("exchange_state_max_age_seconds") ==
              baseline.get("exchange_state_max_age_seconds")
              and row.get("exit_owner_max_age_seconds") ==
              baseline.get("exit_owner_max_age_seconds"), "BIND_LIFECYCLE_CYCLE")
        exposure, protection = row["exposure_audit"], row["protection_audit"]
        _need(isinstance(exposure.get("state"), str)
              and isinstance(exposure.get("reasons"), list)
              and type(exposure.get("unknown_open_count")) is int
              and type(protection.get("account_read_complete")) is bool
              and type(protection.get("account_identity_present")) is bool
              and type(protection.get("positions_checked")) is int
              and isinstance(protection.get("states"), dict)
              and len(protection["states"]) == protection["positions_checked"],
              "BIND_LIFECYCLE_AUDIT")
    else:
        # A complete DB scan can legitimately report UNKNOWN exposure.
        # Do not use missing signed financial evidence as a technical gate.
        verified = (row.get("state") == "VERIFIED_ACCOUNT_SCAN"
                    and counts("positions_seen", "exchange_positions_seen",
                               "opened_faults", "resolved_faults")
                    and isinstance(row.get("protection_states"), dict))
        degraded = (row.get("state") == "UNKNOWN" and counts("positions_seen")
                    and isinstance(row.get("reasons"), list) and bool(row["reasons"])
                    and all(isinstance(reason, str) for reason in row["reasons"]))
        _need(row.get("trading_rights") == "NONE" and (verified or degraded),
              "BIND_SUB_LIFECYCLE_CYCLE")
    return int(stamp)


def _next_monitor_db(dependency: Path, component: str) -> dict[str, Any]:
    """Read committed evidence as the existing runtime actor; no writer or grant."""
    _need(component in _NEXT_MONITORS, "BIND_NEXT_MONITOR_SCOPE")
    if component == "RUNTIME_RECOVERY_SUPERVISOR":
        return {}
    code = """
import json,sys,psycopg
component,account,connector=sys.argv[1:]
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')"
        ).fetchone()==("cripta","on")
    out={}
    if component in ('LIFECYCLE_SUPERVISOR','ACCOUNT_LIFECYCLE_SUB'):
        out['events']=conn.execute(
            "SELECT count(*) FROM runtime.trade_lifecycle_events").fetchone()[0]
        out['faults']=conn.execute("SELECT count(*) FROM runtime.lifecycle_faults").fetchone()[0]
    if component=='UNIVERSAL_EXIT_SHADOW':
        out['observations']=conn.execute(
            "SELECT count(*) FROM strategy_exit.exit_observations").fetchone()[0]
        out['decisions']=conn.execute(
            "SELECT count(*) FROM strategy_exit.exit_decisions").fetchone()[0]
    if component=='ACCOUNT_LIFECYCLE_SUB':
        row=conn.execute(
            "SELECT s.id,extract(epoch from s.observed_at),s.open_positions,"
            "s.protection_checked_count,s.protection_verified_count "
            "FROM safety.account_exchange_snapshots s "
            "JOIN identity.trading_accounts a ON a.trading_account_id=s.trading_account_id "
            "JOIN identity.account_connectors c ON c.account_connector_id=s.account_connector_id "
            "AND c.trading_account_id=s.trading_account_id "
            "WHERE s.trading_account_id=%s AND s.account_connector_id=%s "
            "AND a.status='ACTIVE' AND c.status='ACTIVE' AND c.retired_at IS NULL "
            "AND s.source='SIGNED_BYBIT_ACCOUNT_GET' AND s.evidence_status='VERIFIED' "
            "ORDER BY s.observed_at DESC LIMIT 1",(account,connector)).fetchone()
        out['signed']=None if row is None else [row[0],int(row[1]*1000),*row[2:]]
    print(json.dumps(out))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code,
        component, _ACCOUNT_POSITION_SUB, "ac-ec57819f875f1bfd929a382d6dc8a125",
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_NEXT_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict), "BIND_NEXT_DB")
    return value


def _next_monitor_accept(component: str, row: dict[str, Any], db: dict[str, Any],
                         baseline: dict[str, Any], *, started: float) -> dict[str, Any]:
    keys = {
        "UNIVERSAL_EXIT_SHADOW": ("observations", "decisions"),
        "LIFECYCLE_SUPERVISOR": ("events", "faults"),
        "ACCOUNT_LIFECYCLE_SUB": ("events", "faults"),
        "RUNTIME_RECOVERY_SUPERVISOR": (),
    }[component]
    _need(all(type(db.get(k)) is int and type(baseline.get(k)) is int
              and db[k] >= baseline[k] >= 0 for k in keys), "BIND_NEXT_HISTORY")
    evidence = {k: db[k] for k in keys}
    if component == "ACCOUNT_LIFECYCLE_SUB":
        signed, old = db.get("signed"), baseline.get("signed")
        _need(old is None or (isinstance(old, list) and len(old) == 5
                              and isinstance(signed, list) and len(signed) == 5
                              and signed[0] >= old[0]), "BIND_SUB_LIFECYCLE_HISTORY")
        if row["state"] == "VERIFIED_ACCOUNT_SCAN":
            _need(isinstance(signed, list) and len(signed) == 5
                  and all(type(v) is int and v >= 0 for v in signed)
                  and signed[0] > (old[0] if old is not None else 0)
                  and signed[1] >= int(started * 1000) - 1000
                  and 0 <= time.time() - signed[1] / 1000 <= 45
                  and signed[2] == row["exchange_positions_seen"]
                  and signed[3] == len(row["protection_states"])
                  and signed[4] <= signed[3], "BIND_SUB_LIFECYCLE_SIGNED_READ")
            evidence["signed_snapshot_id"] = signed[0]
        else:
            evidence["signed_read"] = "DEGRADED_NOT_VERIFIED"
    return {"db": evidence, "state": row.get("state", row.get("evidence", {}).get("status")),
            "open_position_processing": "NOT_CLAIMED_HERE",
            "financial_readiness": "NOT_CHECKED_HERE"}


def _binding_import(owner: BindingOwner, python: Path, entry: Path,
                    dependency: Path | None) -> None:
    # The exact reviewed entrypoints have __main__ guards; this imports only.
    command = ["/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
               "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
               "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
               "--property=ProtectHome=yes", "--property=PrivateTmp=yes",
               "--property=TimeoutStartSec=25", "/usr/bin/env"]
    root = entry.parents[len(Path(owner.entry).parts) - 1] if owner.nested_entry else entry.parent
    local = (root / "src" if dependency is not None
             else owner.legacy_root / "current" / "src").resolve()
    if dependency is not None:
        pythonpath = _candidate_pythonpath(owner, root.resolve(), dependency)
        command.extend(["PYTHONPATH=" + pythonpath, str(python), "-B", "-S", "-P"])
    else:
        if owner.local_sources:
            paths = [str(local)]
            if owner.entry_imports:
                paths.insert(0, str(entry.parent.resolve()))
            command.append("PYTHONPATH=" + ":".join(paths))
        command.extend(["PYTHONNOUSERSITE=1", str(python), "-B"])
    if owner.component == "BYBIT_LATENCY":
        code = (
            "import runpy,sys,ssl,websocket;"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['run']) and m['percentile']([1.0,2.0],0.5)==1.0;"
            "print('BIND_IMPORT_PASS')"
        )
    elif owner.component == "DISPATCHER_CONTEXT_CORRELATOR":
        code = (
            "import runpy,sys,psycopg;"
            "from pathlib import Path;"
            "import bybit_workbench as pkg;"
            "from bybit_workbench import market_identity as mi;"
            "assert Path(pkg.__file__).resolve()==Path(sys.argv[2])/'bybit_workbench/__init__.py';"
            "assert Path(mi.__file__).resolve()==Path(sys.argv[2])/'bybit_workbench/market_identity.py';"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['correlate']) and callable(m['status_snapshot']);"
            "print('BIND_IMPORT_PASS')"
        )
    elif owner.component == "DISPATCHER_V2":
        code = (
            "import runpy,sys,psycopg;"
            "from pathlib import Path;"
            "import bybit_workbench as pkg;"
            "from bybit_workbench import dispatcher_v2 as d;"
            "from bybit_workbench.dispatcher_v2 import builders,contracts,serialization;"
            "assert Path(pkg.__file__).resolve()==Path(sys.argv[2])/'bybit_workbench/__init__.py';"
            "assert all(Path(x.__file__).resolve().parent==Path(sys.argv[2])/'bybit_workbench/dispatcher_v2'"
            " for x in (d,builders,contracts,serialization));"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['run_once']) and d.DISPATCHER_VERSION=='dispatcher-v2.2';"
            "print('BIND_IMPORT_PASS')"
        )
    elif owner.component == "SAFETY_OBSERVER":
        code = (
            "import runpy,sys,psycopg;"
            "from pathlib import Path;"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['collect']) and callable(m['api_get']);"
            "assert m['_SOURCE_ROOT'].resolve()==Path(sys.argv[2]);"
            "assert {str(Path(x.__file__).resolve().relative_to(Path(sys.argv[2]).parent))"
            " for k,x in sys.modules.items() if k.startswith('bybit_workbench')"
            " and getattr(x,'__file__',None)}==set("
            + repr(owner.local_sources) + ");"
            "print('BIND_IMPORT_PASS')"
        )
    elif owner.component == "SHADOW_COMMAND_WORKER":
        code = (
            "import runpy,sys,psycopg;"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['main']);"
            "print('BIND_IMPORT_PASS')"
        )
    elif owner.component == "OPPORTUNITY_TRACKER":
        code = (
            "import runpy,sys,psycopg;"
            "from pathlib import Path;"
            "from bybit_workbench.market_data import r13_analytics_source as source;"
            "assert Path(source.__file__).resolve()=="
            "Path(sys.argv[2])/'bybit_workbench/market_data/r13_analytics_source.py';"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['consume_available']) and callable(m['load_active']);"
            "assert callable(m['finalize_expired']);"
            "print('BIND_IMPORT_PASS')"
        )
    elif owner.component == "ACCOUNT_POSITION_SUB":
        code = (
            "import runpy,sys,psycopg;"
            "from pathlib import Path;"
            "from bybit_workbench import account_position_observer as observer;"
            "assert Path(observer.__file__).resolve()=="
            "Path(sys.argv[2])/'bybit_workbench/account_position_observer.py';"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['collect_once']) and callable(m['main']);"
            "print('BIND_IMPORT_PASS')"
        )
    elif owner.component == "POSITION_SUPERVISOR":
        code = (
            "import runpy,sys,psycopg;"
            "from pathlib import Path;"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['exchange_positions']) and callable(m['main']);"
            "assert all(Path(x.__file__).resolve().is_relative_to(Path(sys.argv[2]))"
            " for k,x in sys.modules.items() if k.startswith('bybit_workbench'));"
            "print('BIND_IMPORT_PASS')"
        )
    elif owner.component in _TRADING_ENTRY_OWNERS:
        code = """
import runpy,sys,socket,psycopg
from pathlib import Path
def blocked(*args,**kwargs):
    raise RuntimeError('BIND_IMPORT_SIDE_EFFECT')
socket.socket.connect=blocked
socket.create_connection=blocked
psycopg.connect=blocked
psycopg.Connection.connect=blocked
m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe')
assert callable(m['main']) and callable(m['run_once'])
local=Path(sys.argv[2])
assert all(Path(x.__file__).resolve().is_relative_to(local)
           for k,x in sys.modules.items() if k.startswith('bybit_workbench'))
print('BIND_IMPORT_PASS')
"""
    elif owner.component in _NEXT_OWNERS:
        code = _next_import_code(owner)
    elif owner.component == "M3_TRADE_ANALYST":
        code = (
            "import runpy,sys,psycopg;"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['initialize']) and callable(m['refresh']);"
            "print('BIND_IMPORT_PASS')"
        )
    else:
        code = (
            "import runpy,sys,psycopg;"
            "m=runpy.run_path(sys.argv[1],run_name='dependency_import_probe');"
            "assert callable(m['main']) and callable(m['evaluate']);"
            "print('BIND_IMPORT_PASS')"
        )
    result = subprocess.run([*command, "-c", code, str(entry), str(local)], capture_output=True,
                            text=True, timeout=30, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0 and result.stdout.strip() == "BIND_IMPORT_PASS",
          "BIND_RESTART_IMPORT")


def _entry_db(dependency: Path, account: str) -> dict[str, Any]:
    """Read the account-owned durable health cycle without enabling Entry."""
    _need(account in (_TRADING_MAIN, _TRADING_SUB), "BIND_ENTRY_ACCOUNT")
    code = """
import json,sys,psycopg
from psycopg.rows import dict_row
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    options="-c default_transaction_read_only=on -c statement_timeout=5000",
    row_factory=dict_row) as db:
    actor=db.execute("SELECT current_user,current_setting('transaction_read_only') AS ro")
    assert actor.fetchone()=={'current_user':'cripta','ro':'on'}
    row=db.execute(
        "SELECT trading_account_id,account_connector_id,release_commit,state,detail,"
        "extract(epoch FROM observed_at)::double precision AS observed,"
        "extract(epoch FROM updated_at)::double precision AS updated "
        "FROM runtime.entry_consumer_health WHERE trading_account_id=%s",
        (sys.argv[1],)).fetchone()
    assert row is not None
    print(json.dumps(row))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code, account,
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0 and len(result.stdout) <= 8192, "BIND_ENTRY_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict), "BIND_ENTRY_DB")
    return value


def _entry_health_sample(row: dict[str, Any], *, account: str, connector: str,
                         commit: str, started: float, previous: int) -> int:
    """Fresh durable health cycles prove processing, not financial readiness."""
    _need(row.get("trading_account_id") == account
          and row.get("account_connector_id") == connector
          and re.fullmatch(r"ac-[a-f0-9]{32}", connector) is not None
          and row.get("release_commit") == commit, "BIND_ENTRY_HEALTH_IDENTITY")
    observed, updated = row.get("observed"), row.get("updated")
    now = time.time()
    _need(type(observed) in (float, int) and type(updated) in (float, int)
          and started - 1 <= observed <= updated <= now
          and 0 <= now - observed <= 10, "BIND_ENTRY_HEALTH_FRESHNESS")
    _need(row.get("state") in ("READY", "BLOCKED")
          and isinstance(row.get("detail"), str) and bool(row["detail"])
          and (row["state"] == "READY") == (row["detail"] == "READY"),
          "BIND_ENTRY_HEALTH_STATE")
    value = int(updated * 1000)
    _need(value >= previous, "BIND_ENTRY_HEALTH_REGRESSION")
    return value


def _entry_successor_health(
    owner: BindingOwner, root: Path, dependency: Path, pid: int, *,
    expected_connector: str | None = None,
) -> str:
    """Fresh account-local technical proof; never financial readiness or ARM."""
    _need(owner.component in _TRADING_ENTRY_OWNERS, "SUCCESSOR_ENTRY_OWNER")
    account = _TRADING_SUB if owner.component == "ENTRY_SUB" else _TRADING_MAIN
    row = _entry_db(dependency, account)
    connector = row.get("account_connector_id", "")
    _need(expected_connector is None or connector == expected_connector,
          "SUCCESSOR_ENTRY_CONNECTOR_DRIFT")
    _entry_health_sample(row, account=account, connector=connector, commit=root.name,
                         started=time.time() - 10, previous=0)
    _entry_loaded(owner, pid, root, root.name, connector, dependency=dependency)
    return connector


def _entry_loaded(owner: BindingOwner, pid: int, root: Path, commit: str,
                  connector: str, *, dependency: Path | None) -> None:
    from component_release_host import _loaded

    loaded = _loaded(owner.unit, root, owner.entry, commit=commit)
    _need(loaded["pid"] == pid, "BIND_ENTRY_PROCESS_DRIFT")
    env = (Path("/proc") / str(pid) / "environ").read_bytes().split(b"\0")
    account = _TRADING_SUB if owner.component == "ENTRY_SUB" else _TRADING_MAIN
    _need([v for v in env if v.startswith(b"CRIPTA_TRADING_ACCOUNT_ID=")]
          == [b"CRIPTA_TRADING_ACCOUNT_ID=" + account.encode()]
          and [v for v in env if v.startswith(b"CRIPTA_ACCOUNT_CONNECTOR_ID=")]
          == [b"CRIPTA_ACCOUNT_CONNECTOR_ID=" + connector.encode()],
          "BIND_ENTRY_PROCESS_ACCOUNT")
    if dependency is not None:
        expected = (str(root / "src") + ":" +
                    str(dependency / "usr/lib/python3.12/site-packages")).encode()
        _need([v for v in env if v.startswith(b"PYTHONPATH=")]
              == [b"PYTHONPATH=" + expected], "BIND_ENTRY_PROCESS_IMPORT_PATH")


def _health_db(dependency: Path) -> dict[str, Any]:
    """Read the existing monitoring relation as runtime UID; no migration or grant."""
    code = """
import json,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    row=conn.execute("SELECT id,at_epoch_ms,state,issues_json FROM monitoring.health_events ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None and isinstance(json.loads(row[3]),list)
    print(json.dumps({"id":row[0],"at_epoch_ms":row[1],"state":row[2]}))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code,
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_HEALTH_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict) and type(value.get("id")) is int
          and type(value.get("at_epoch_ms")) is int
          and value.get("state") in ("green", "yellow", "red"), "BIND_HEALTH_DB")
    return value


def _correlator_db(dependency: Path) -> dict[str, Any]:
    """Use actual runtime credentials and a read-only PostgreSQL transaction."""
    code = """
import json,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    count, unsafe = conn.execute("SELECT count(*),count(*) FILTER (WHERE trading_effect IS DISTINCT FROM 'NONE') FROM research_context.dispatcher_v2_event_links").fetchone()
    assert unsafe == 0
    assert conn.execute("SELECT has_table_privilege(current_user,'research_context.dispatcher_v2_event_links','INSERT')").fetchone()==(True,)
    print(json.dumps({"linked_total":count,"non_none_trading_effect":unsafe}))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code,
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_CORRELATOR_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict) and type(value.get("linked_total")) is int
          and value["linked_total"] >= 0 and value.get("non_none_trading_effect") == 0,
          "BIND_CORRELATOR_DB")
    return value


def _dispatcher_db(dependency: Path, row: dict[str, Any]) -> dict[str, Any]:
    """Read actual selected observation records, not trade commands or synthetic input."""
    code = """
import json,sys,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    count,unsafe=conn.execute(
        "SELECT count(*),count(*) FILTER (WHERE trading_effect IS DISTINCT FROM 'NONE') "
        "FROM dispatcher_v2.coin_market_contexts").fetchone()
    global_rows=conn.execute(
        "SELECT count(*) FROM dispatcher_v2.global_market_contexts "
        "WHERE global_context_id=%s AND trading_effect='NONE'",(sys.argv[1],)).fetchone()[0]
    capacity_rows=conn.execute(
        "SELECT count(*) FROM dispatcher_v2.trading_capacity_snapshots "
        "WHERE capacity_snapshot_id=%s AND trading_effect='NONE' AND identity_status='PROVEN'",
        (sys.argv[2],)).fetchone()[0]
    print(json.dumps(dict(stored_coin_contexts=count,non_none_trading_effect=unsafe,
                          global_rows=global_rows,capacity_rows=capacity_rows)))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code,
        row["latest_global_context_id"], row["latest_capacity_snapshot_id"],
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_DISPATCHER_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict) and value.get("non_none_trading_effect") == 0
          and value.get("global_rows") == value.get("capacity_rows") == 1
          and value.get("stored_coin_contexts") == row["stored_coin_contexts"],
          "BIND_DISPATCHER_DB")
    return value


def _position_db(dependency: Path, entry: Path, local: Path,
                 row: dict[str, Any], started: float) -> dict[str, Any]:
    """Exact source read-only position identity and durable observation evidence."""
    code = """
import json,os,runpy,sys,psycopg
os.environ["CRIPTA_TRADING_ACCOUNT_ID"]=sys.argv[2]
module=runpy.run_path(sys.argv[1],run_name="dependency_position_readback")
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    positions=module["exchange_positions"](conn)
    ids=[p.position_id for p,_ in positions]
    count=conn.execute("SELECT count(*) FROM supervisor.snapshots").fetchone()[0]
    transitions=conn.execute("SELECT count(*) FROM supervisor.transitions").fetchone()[0]
    recent=conn.execute(
        "SELECT count(DISTINCT position_id) FROM supervisor.snapshots "
        "WHERE position_id=ANY(%s) AND observed_at_epoch_ms >= %s",
        (ids,int(sys.argv[3]))).fetchone()[0]
    tables=conn.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_schema='supervisor' "
        "AND table_name IN ('snapshots','transitions','dispatcher_hold_context',"
        "'position_structure_handoff','exit_economics_snapshots','exit_decisions')").fetchone()[0]
    index=conn.execute("SELECT to_regclass('supervisor.supervisor_snapshots_position_time') IS NOT NULL").fetchone()[0]
    print(json.dumps(dict(open_positions=len(ids),recent_positions=recent,
        snapshots=count,transitions=transitions,existing_tables=tables,index_exists=index)))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(local) + ":" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code,
        str(entry), _POSITION_ACCOUNT, str(int(started * 1000) - 1000),
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_POSITION_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict) and value.get("existing_tables") == 6
          and value.get("index_exists") is True
          and value.get("open_positions") == row["open_positions"]
          and all(type(value.get(key)) is int and value[key] >= 0
                  for key in ("open_positions", "recent_positions", "snapshots", "transitions")),
          "BIND_POSITION_DB")
    return value


def _position_accept(db: dict[str, Any], baseline: dict[str, Any]) -> str:
    _need(db["snapshots"] >= baseline["snapshots"]
          and db["transitions"] >= baseline["transitions"], "BIND_POSITION_HISTORY")
    _need(db["recent_positions"] == db["open_positions"], "BIND_POSITION_OBSERVATION")
    return "OBSERVED" if db["open_positions"] else "NOT_EXERCISED"


def _account_position_db(dependency: Path, row: dict[str, Any],
                         started: float) -> dict[str, Any]:
    """Account-scoped readback; never insert observations or repeat a full generation scan."""
    code = """
import json,sys,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    ids=[r[0] for r in conn.execute(
        "SELECT position_id FROM runtime.position_ownership WHERE trading_account_id=%s "
        "AND identity_status='PROVEN' AND state='OPEN'",(sys.argv[1],)).fetchall()]
    count=conn.execute("SELECT count(*) FROM supervisor.account_position_snapshots "
        "WHERE trading_account_id=%s",(sys.argv[1],)).fetchone()[0]
    recent=conn.execute(
        "SELECT count(DISTINCT position_id) FROM supervisor.account_position_snapshots "
        "WHERE trading_account_id=%s AND position_id=ANY(%s) AND observed_at>=to_timestamp(%s)",
        (sys.argv[1],ids,float(sys.argv[2]))).fetchone()[0]
    print(json.dumps(dict(open_positions=len(ids),recent_positions=recent,snapshots=count)))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code,
        _ACCOUNT_POSITION_SUB, str(started - 1),
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_ACCOUNT_POSITION_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict) and value.get("open_positions") == row["sampled"]
          and all(type(value.get(key)) is int and value[key] >= 0
                  for key in ("open_positions", "recent_positions", "snapshots")),
          "BIND_ACCOUNT_POSITION_DB")
    return value


def _account_position_accept(db: dict[str, Any], baseline: dict[str, Any]) -> str:
    _need(db["snapshots"] >= baseline["snapshots"], "BIND_ACCOUNT_POSITION_HISTORY")
    _need(db["recent_positions"] == db["open_positions"], "BIND_ACCOUNT_POSITION_OBSERVATION")
    return "OBSERVED" if db["open_positions"] else "NOT_EXERCISED"


def _m3_backend_from_ss(output: str, pid: int) -> int:
    """Identify the actual PostgreSQL peer of this systemd MainPID."""
    rows = [line.split(maxsplit=8) for line in output.splitlines()]
    rows = [r for r in rows if len(r) == 9 and r[:2] == ["u_str", "ESTAB"]]
    peers = set()
    for client in rows:
        if not re.search(r"\bpid=" + str(pid) + r",", client[8]):
            continue
        for server in rows:
            if (server[4] == "/var/run/postgresql/.s.PGSQL.5432"
                    and server[5] == client[7] and server[7] == client[5]):
                found = re.findall(r"\bpid=(\d+),", server[8])
                _need(len(found) == 1, "BIND_M3_BACKEND_PEER")
                peers.add(int(found[0]))
    _need(len(peers) == 1, "BIND_M3_BACKEND_PEER")
    return peers.pop()


def _m3_db(dependency: Path, pid: int) -> dict[str, Any]:
    """Observe completed refresh transactions without injecting analyst inputs."""
    sockets = subprocess.run(
        ["/usr/bin/ss", "-xnpH"], capture_output=True, text=True, timeout=10,
        check=True, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    backend = _m3_backend_from_ss(sockets.stdout, pid)
    code = """
import json,sys,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    row=conn.execute(
        "SELECT pid,extract(epoch from backend_start),extract(epoch from state_change),"
        "state='idle' AND query='COMMIT' FROM pg_stat_activity WHERE pid=%s AND usename=current_user",
        (int(sys.argv[1]),)).fetchone()
    assert row is not None and row[1] is not None and row[2] is not None
    count,stamp=conn.execute("SELECT count(*),max(updated_at)::text FROM analyst.trade_lifecycles").fetchone()
    events=conn.execute("SELECT count(*) FROM analyst.lifecycle_events").fetchone()[0]
    eligible=conn.execute(
        "SELECT count(*) FROM runtime.trade_commands WHERE command_type='entry' "
        "AND payload_json::jsonb->>'entry_policy'='m3_full_live_v1' "
        "AND identity_status='PROVEN' AND trading_account_id IS NOT NULL").fetchone()[0]
    columns=conn.execute(
        "SELECT count(*) FROM information_schema.columns WHERE table_schema='analyst' "
        "AND table_name='trade_lifecycles' AND column_name IN "
        "('actual_net_without_funding','bot_instance_id','entry_command_id','geometry_handoff_id')"
    ).fetchone()[0]
    print(json.dumps(dict(backend_pid=row[0],backend_start_ms=int(row[1]*1000),
        completed_ms=int(row[2]*1000),committed=row[3],lifecycles=count,
        last_update=stamp,events=events,eligible=eligible,existing_columns=columns)))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code, str(backend),
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_M3_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict) and value.get("backend_pid") == backend
          and value.get("existing_columns") == 4
          and all(type(value.get(key)) is int and value[key] >= 0 for key in
                  ("backend_start_ms", "completed_ms", "lifecycles", "events", "eligible")),
          "BIND_M3_DB")
    return value


def _m3_sample(row: dict[str, Any], *, started: float, previous: int,
               baseline: dict[str, Any]) -> int:
    """Zero eligible inputs still require fresh, completed DB refresh cycles."""
    stamp = row["completed_ms"]
    _need(row["committed"] is True and stamp >= int(started * 1000) - 1000
          and 0 <= time.time() - stamp / 1000 <= 22 and stamp >= previous,
          "BIND_M3_PROGRESS")
    _need(row["eligible"] == baseline["eligible"] == 0
          and all(row[key] == baseline[key] for key in ("lifecycles", "events", "last_update")),
          "BIND_M3_HISTORICAL_DRIFT")
    return stamp


def _opportunity_db(dependency: Path, pid: int) -> dict[str, Any]:
    """Read actual worker SQL cycles and the existing upstream epoch, without inputs."""
    sockets = subprocess.run(
        ["/usr/bin/ss", "-xnpH"], capture_output=True, text=True, timeout=10,
        check=True, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    backend = _m3_backend_from_ss(sockets.stdout, pid)
    code = """
import json,sys,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    row=conn.execute(
        "SELECT pid,extract(epoch from backend_start),extract(epoch from xact_start),"
        "extract(epoch from state_change),state,query "
        "FROM pg_stat_activity WHERE pid=%s AND usename=current_user "
        "AND application_name='cripta-opportunity-tracker'",(int(sys.argv[1]),)).fetchone()
    assert row is not None
    expected=("SELECT source_session_id,producer_release_commit, subscribed_at,last_accepted_at "
        "FROM analytics.native_public_trade_source_sessions "
        "WHERE market_source_id=$1 AND state='ACTIVE' ORDER BY subscribed_at DESC LIMIT 2")
    epochs=conn.execute(
        "SELECT source_session_id,producer_release_commit,extract(epoch from last_accepted_at) "
        "FROM analytics.native_public_trade_source_sessions "
        "WHERE market_source_id='ms-bybit-mainnet-public-v1' AND state='ACTIVE'").fetchall()
    assert len(epochs)==1 and epochs[0][2] is not None
    total,tracking=conn.execute(
        "SELECT count(*),count(*) FILTER(WHERE state='tracking') FROM monitoring.opportunities"
    ).fetchone()
    checkpoints=conn.execute("SELECT count(*) FROM monitoring.opportunity_source_checkpoints").fetchone()[0]
    events=conn.execute("SELECT count(*) FROM monitoring.opportunity_events").fetchone()[0]
    print(json.dumps(dict(backend_pid=row[0],backend_start_ms=int(row[1]*1000),
        xact_ms=None if row[2] is None else int(row[2]*1000),
        completed_ms=int(row[3]*1000),
        completed_read=row[4]=='idle in transaction' and ' '.join(row[5].split())==expected,
        source_session=epochs[0][0],producer_commit=epochs[0][1],
        last_accepted_ms=int(epochs[0][2]*1000),opportunities=total,tracking=tracking,
        checkpoints=checkpoints,events=events)))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code, str(backend),
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_OPPORTUNITY_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict) and value.get("backend_pid") == backend
          and all(type(value.get(key)) is int and value[key] >= 0 for key in (
              "backend_start_ms", "completed_ms", "last_accepted_ms",
              "opportunities", "tracking", "checkpoints", "events")),
          "BIND_OPPORTUNITY_DB")
    return value


def _opportunity_sample(row: dict[str, Any], *, started: float, previous: int,
                        baseline: dict[str, Any]) -> int:
    """An advancing transaction epoch proves the refresh loop, not an idle PID."""
    stamp = row.get("xact_ms")
    _need(type(stamp) is int and row["completed_read"] is True
          and stamp >= int(started * 1000) - 1000 and stamp >= previous
          and stamp <= row["completed_ms"]
          and 0 <= time.time() - row["completed_ms"] / 1000 <= 10
          and 0 <= time.time() - row["last_accepted_ms"] / 1000 <= 15,
          "BIND_OPPORTUNITY_PROGRESS")
    _need(row["source_session"] == baseline["source_session"]
          and row["producer_commit"] == baseline["producer_commit"],
          "BIND_OPPORTUNITY_SOURCE_DRIFT")
    # Current empty-input scenario; no fabricated events or silent full E2E claim.
    _need(row["tracking"] == baseline["tracking"] == 0
          and all(row[k] == baseline[k] for k in ("opportunities", "checkpoints", "events")),
          "BIND_OPPORTUNITY_INPUT_CHANGED")
    return int(stamp)


def _shadow_command_db(dependency: Path, pid: int) -> dict[str, Any]:
    """Observe the exact worker peer, without making or replaying any commands."""
    sockets = subprocess.run(
        ["/usr/bin/ss", "-xnpH"], capture_output=True, text=True, timeout=10,
        check=True, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    backend = _m3_backend_from_ss(sockets.stdout, pid)
    code = """
import json,sys,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    row=conn.execute(
        "SELECT pid,extract(epoch from backend_start),extract(epoch from state_change),"
        "state='idle' AND query='COMMIT' FROM pg_stat_activity WHERE pid=%s AND usename=current_user",
        (int(sys.argv[1]),)).fetchone()
    assert row is not None and row[1] is not None and row[2] is not None
    commands=conn.execute(
        "SELECT id,mode,state,claimed_at_epoch_ms,completed_at_epoch_ms "
        "FROM control.command_requests ORDER BY id LIMIT 10001").fetchall()
    assert len(commands)<=10000
    # Only metadata, never payloads, results, or credentials.
    terminal={str(r[0]):list(r[1:]) for r in commands if r[2] in ('completed','rejected','failed')}
    running={str(r[0]):r[3] for r in commands if r[2]=='running'}
    timings=conn.execute(
        "SELECT command_id,claimed_at_epoch_ns FROM control.command_timings "
        "ORDER BY command_id LIMIT 10001").fetchall()
    assert len(timings)<=10000
    print(json.dumps(dict(backend_pid=row[0],backend_start_ms=int(row[1]*1000),
        completed_ms=int(row[2]*1000),committed=row[3],terminal=terminal,running=running,
        total=len(commands),queued=sum(r[2]=='queued' for r in commands),
        timings={str(r[0]):r[1] for r in timings if str(r[0]) in terminal})))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code, str(backend),
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_SHADOW_COMMAND_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict) and value.get("backend_pid") == backend
          and all(type(value.get(key)) is int and value[key] >= 0 for key in (
              "backend_start_ms", "completed_ms", "total", "queued"))
          and all(isinstance(value.get(key), dict) for key in ("terminal", "running", "timings")),
          "BIND_SHADOW_COMMAND_DB")
    return value


def _shadow_command_sample(row: dict[str, Any], *, started: float, previous: int,
                           baseline: dict[str, Any]) -> int:
    stamp = row["completed_ms"]
    _need(row["committed"] is True and stamp >= int(started * 1000) - 1000
          and stamp >= previous and 0 <= time.time() - stamp / 1000 <= 10,
          "BIND_SHADOW_COMMAND_PROGRESS")
    _need(row["total"] >= baseline["total"]
          and all(row["terminal"].get(k) == v for k, v in baseline["terminal"].items())
          and all(row["timings"].get(k) == v for k, v in baseline["timings"].items()),
          "BIND_SHADOW_COMMAND_HISTORY")
    return int(stamp)


def _shadow_command_accept(row: dict[str, Any], *, started: float,
                           baseline: dict[str, Any]) -> dict[str, Any]:
    # Existing queued/running work never gates technical admission.
    # Detect a claim stranded across this particular restart, not historical backlog.
    _need(not any(k not in baseline["running"] and
                  (claimed is None or claimed <= int(started * 1000))
                  for k, claimed in row["running"].items()),
          "BIND_SHADOW_COMMAND_INTERRUPTED_CLAIM")
    new_terminal = {k: v for k, v in row["terminal"].items() if k not in baseline["terminal"]}
    _need(all(v[1] != "completed" or v[0] == "shadow" for v in new_terminal.values()),
          "BIND_SHADOW_COMMAND_NONSHADOW_COMPLETED")
    return {"terminal_total": len(row["terminal"]), "queued": row["queued"],
            "running": len(row["running"]), "new_terminal": len(new_terminal),
            "new_input_processing": "OBSERVED" if new_terminal else "NOT_EXERCISED"}


def _safety_db(dependency: Path, pid: int, preserved_id: int) -> dict[str, Any]:
    """Use only the observer's durable read outcome metadata, never credentials/payloads."""
    code = """
import json,sys,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql",
    options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
    assert conn.execute("SELECT current_user,current_setting('transaction_read_only')").fetchone()==("cripta","on")
    snap=conn.execute("SELECT id,at_epoch_ms,ok FROM safety.exchange_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    startup=conn.execute(
        "SELECT id,at_epoch_ms,details_json::jsonb->>'pid' FROM safety.system_events "
        "WHERE event='observer_startup' ORDER BY id DESC LIMIT 1").fetchone()
    old=conn.execute("SELECT id,at_epoch_ms,ok FROM safety.exchange_snapshots WHERE id=%s",
        (int(sys.argv[2]),)).fetchone()
    assert snap is not None and startup is not None
    print(json.dumps(dict(id=snap[0],at_ms=snap[1],ok=snap[2],startup_id=startup[0],
        startup_ms=startup[1],pid_matches=startup[2]==sys.argv[1],preserved=old)))
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code,
        str(pid), str(preserved_id),
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_SAFETY_DB")
    row = json.loads(result.stdout)
    _need(isinstance(row, dict)
          and all(type(row.get(k)) is int and row[k] >= 0 for k in
                  ("id", "at_ms", "ok", "startup_id", "startup_ms"))
          and row["ok"] in (0, 1) and row["pid_matches"] is True,
          "BIND_SAFETY_DB")
    return row


def _safety_sample(status: dict[str, Any], row: dict[str, Any], *, started: float,
                   previous: int, baseline: dict[str, Any] | None) -> int:
    stamp = status.get("checked_at_epoch")
    _need(type(stamp) is int and stamp >= int(started) - 1
          and 0 <= time.time() - stamp <= 45
          and row["pid_matches"] is True and row["id"] >= previous
          and row["at_ms"] // 1000 == stamp
          and status.get("state") == ("healthy" if row["ok"] == 1 else "error"),
          "BIND_SAFETY_PROGRESS")
    if baseline is not None:
        _need(row["startup_id"] > baseline["startup_id"]
              and row["startup_ms"] >= int(started * 1000) - 1000
              and row["id"] > baseline["id"]
              and row["preserved"] == [baseline[k] for k in ("id", "at_ms", "ok")],
              "BIND_SAFETY_LINEAGE")
    return int(row["id"])


def _binding_replace(owner: BindingOwner, expected: bytes, desired: bytes,
                     *, prior_template: bytes | None = None) -> None:
    from component_release_host import _protected, _syncdir, _write

    if owner.prior_fragment:
        _need(prior_template is not None and expected != desired, "BIND_TEMPLATE_SCOPE")
        assert prior_template is not None
        _need(_unit_bytes(owner, prior_template) == expected, "BIND_UNIT_DRIFT")
        if expected == prior_template:
            _need(not os.path.lexists(owner.unit_path), "BIND_INSTANCE_EXISTS")
            with tempfile.TemporaryDirectory(
                prefix=".cripta-instance-", dir=owner.unit_path.parent,
            ) as tmp:
                target = Path(tmp) / owner.unit
                _write(target, desired, 0, 0o644)
                # Atomic no-overwrite publish; rollback removes only this exact instance.
                _need(_unit_bytes(owner, prior_template) == expected, "BIND_TEMPLATE_DRIFT")
                os.link(target, owner.unit_path, follow_symlinks=False)
                target.unlink()
                _syncdir(owner.unit_path.parent)
        else:
            _need(desired == prior_template and _unit_bytes(owner, prior_template) == expected,
                  "BIND_INSTANCE_ROLLBACK_SCOPE")
            owner.unit_path.unlink()
            _syncdir(owner.unit_path.parent)
        _need(_unit_bytes(owner, prior_template) == desired, "BIND_UNIT_READBACK")
        return
    _need(prior_template is None, "BIND_TEMPLATE_SCOPE")
    info = _protected(owner.unit_path)
    _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o644
          and owner.unit_path.read_bytes() == expected, "BIND_UNIT_DRIFT")
    with tempfile.TemporaryDirectory(prefix=".cripta-dependency-", dir=owner.unit_path.parent) as tmp:
        target = Path(tmp) / owner.unit
        _write(target, desired, 0, 0o644)
        _need(owner.unit_path.read_bytes() == expected, "BIND_UNIT_DRIFT")
        os.replace(target, owner.unit_path)
        _syncdir(owner.unit_path.parent)
    _need(owner.unit_path.read_bytes() == desired, "BIND_UNIT_READBACK")


def _sealed_successor_unit_replace(
    owner: BindingOwner, expected: bytes, desired: bytes, *, template: bytes,
    research_idle_digest: str | None = None,
) -> None:
    """Replace only an already specialized, fixed ordinary owner unit.

    Unlike first adoption, rollback to a sealed predecessor must not remove
    an instance or fall back to the legacy shared template. The caller owns
    the reviewed source, prepared receipt, release lock and stopped-unit gate.
    """
    registered = _OWNERS.get(owner.component)
    _need(registered is not None, "SUCCESSOR_UNIT_OWNER")
    assert registered is not None
    if owner.component in _RESEARCH_OWNERS:
        _need(isinstance(research_idle_digest, str)
              and re.fullmatch(r"[a-f0-9]{64}", research_idle_digest) is not None,
              "SUCCESSOR_RESEARCH_INVENTORY")
        assert research_idle_digest is not None
        _research_idle_inventory(research_idle_digest)
        state = _binding_unit(owner)
        _need(state["MainPID"] == "0" and state["ActiveState"] == "inactive"
              and state["SubState"] == "dead", "SUCCESSOR_RESEARCH_STOP_UNVERIFIED")
    else:
        _need(research_idle_digest is None, "SUCCESSOR_UNIT_OWNER")
    candidate_owner = (_successor_owner(registered)
                       if owner.component in _SUCCESSOR_ADDITIONAL_SOURCES else registered)
    _need(owner in (registered, candidate_owner)
          or (owner.component in _TRADING_ENTRY_OWNERS and _file_successor_owner_matches(owner)),
          "SUCCESSOR_UNIT_OWNER")
    _need(expected != desired and bool(expected) and bool(desired), "SUCCESSOR_UNIT_DELTA")
    if registered.prior_fragment:
        _need(expected != template and desired != template
              and os.path.lexists(registered.unit_path), "SUCCESSOR_INSTANCE_SCOPE")
        _need(_unit_bytes(registered, template) == expected, "SUCCESSOR_INSTANCE_DRIFT")
        # Use the same atomic replacement as ordinary whole units, never the
        # first-adoption branch that publishes/removes the specialized file.
        _binding_replace(replace(registered, prior_fragment=None), expected, desired)
        _need(_unit_bytes(registered, template) == desired, "SUCCESSOR_INSTANCE_READBACK")
    else:
        _binding_replace(registered, expected, desired)


def _binding_members(raw: bytes) -> tuple[bytes, ...]:
    """Preserve every child request byte, including existing journal identity."""
    row = json.loads(raw)
    if isinstance(row, dict) and row.get("operation") == "BIND_SEALED_DEPENDENCY_BATCH":
        _need(len(raw) <= 32768 and set(row) == {"schema_version", "operation", "members"}
              and type(row["schema_version"]) is int and row["schema_version"] == 6
              and isinstance(row["members"], list) and 2 <= len(row["members"]) <= 6
              and all(isinstance(x, str) and x.isascii() for x in row["members"]),
              "BIND_BATCH_REQUEST")
        members = tuple(x.encode("ascii") for x in row["members"])
    else:
        members = (raw,)
    plans = [parse_binding_request(member) for member in members]
    _need(len({plan["component"] for plan in plans}) == len(plans)
          and len({plan["dependency_digest"] for plan in plans}) == 1,
          "BIND_BATCH_SCOPE")
    if any(plan["component"] == "EXIT" for plan in plans):
        _need(len(plans) == 1, "BIND_EXIT_INDEPENDENT_SCOPE")
    if any(plan["component"] == "MARKET_SOURCE" for plan in plans):
        _need(len(plans) == 1, "BIND_NATIVE_INDEPENDENT_SCOPE")
    if any(plan["component"] == "ENTRY_OBSERVER" for plan in plans):
        _need(len(plans) == 1, "BIND_OBSERVER_INDEPENDENT_SCOPE")
    if any(plan["component"] == "GATEWAY" for plan in plans):
        _need(len(plans) == 1, "BIND_GATEWAY_INDEPENDENT_SCOPE")
    if any(plan["component"] == "PRIVATE_RUNTIME" for plan in plans):
        _need(tuple(plan["component"] for plan in plans)
              == ("ENTRY_MAIN", "ENTRY_SUB", "PRIVATE_RUNTIME")
              and plans[0]["source_commit"] == plans[1]["source_commit"]
              and plans[2]["entry_sub_request_sha256"] == dep.digest(members[1]),
              "BIND_TRADING_GROUP_SCOPE")
    return members


def _verify_binding_dependency(state_root: Path, digest: str) -> Path:
    from component_release_host import _protected, _read_evidence

    dependency = dep.verify_bundle(_COMPONENTS / "dependencies", digest, owner_uid=0)
    installed = state_root / ("dependency-" + digest + ".json")
    _protected(installed)
    receipt = json.loads(_read_evidence(installed))
    _need(receipt["state"] == "DEPENDENCY_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
          and receipt["dependency_digest"] == digest
          and receipt["installed_root"] == str(dependency), "BIND_PACKAGE_RECEIPT")
    return dependency


def _binding_batch_receipt(state_root: Path, raw: bytes, results: list[dict[str, str]]) -> None:
    from component_release_host import _protected, _syncdir, _write

    path = state_root / ("dependency-batch-" + dep.digest(raw) + ".json")
    # The aggregate receipt is deterministic; child journals are the authority.
    # A replay after all children were accepted must not rewrite the receipt.
    data = dep.canonical({
        "schema_version": 1, "request_sha256": dep.digest(raw),
        "members": [{"component": x["component"], "request_sha256": x["request_sha256"]}
                    for x in results],
        "state": "COMPONENT_RUNTIME_ACCEPTED",
    })
    if not path.exists():
        _write(path, data, 0, 0o600)
        _syncdir(state_root)
    _protected(path)
    _need(path.read_bytes() == data, "BIND_BATCH_RECEIPT_DRIFT")


# Source successors reuse the sealed dependency and exact existing owner binding.
# This preparation path cannot start/stop a service or apply SQL. Register each
# owner's reviewed additional import closure explicitly; never copy an arbitrary
# path supplied in a release request.
_SUCCESSOR_ADDITIONAL_SOURCES = {
    "RUNTIME_RECOVERY_SUPERVISOR": (
        "src/bybit_workbench/universal_exit/p90l90_real_flat_account.py",
        "src/bybit_workbench/private_ws_epoch.py",
        "src/bybit_workbench/private_ws_subscriptions.py",
    ),
}


def _successor_owner(owner: BindingOwner) -> BindingOwner:
    _need(_NEXT_OWNERS.get(owner.component) == owner
          and owner.component in _SUCCESSOR_ADDITIONAL_SOURCES, "SUCCESSOR_OWNER")
    return replace(owner, local_sources=tuple(sorted(
        set(owner.local_sources) | set(_SUCCESSOR_ADDITIONAL_SOURCES[owner.component])
    )))


def _successor_request(
    raw: bytes, *, allow_legacy_exit_preinitial: bool = False,
) -> dict[str, Any]:
    row = json.loads(raw)
    if isinstance(row, dict) and _file_successor_plan(row):
        return _file_successor_request(raw)
    fields = {"source_commit": 40, "baseline_commit": 40,
              "dependency_digest": 64, "prior_manifest_sha256": 64,
              "prior_unit_sha256": 64}
    special = isinstance(row, dict) and row.get("component") in (
        "ENTRY_OBSERVER", "EXIT", "MARKET_SOURCE", "GATEWAY", "PRIVATE_RUNTIME",
    )
    if special:
        fields.update(prior_binding_main=40, prior_binding_request_sha256=64)
    prior_successor = {"prior_successor_main", "prior_successor_request_sha256"}
    if isinstance(row, dict) and prior_successor & row.keys():
        _need(row.get("component") == "EXIT" and prior_successor <= row.keys(),
              "SUCCESSOR_PRIOR_SUCCESSOR_SCOPE")
        fields.update(prior_successor_main=40, prior_successor_request_sha256=64)
    market = {"preinitial_market_observation_sha256": 64,
              "preinitial_market_source_commit": 40,
              "preinitial_market_artifact_digest": 64,
              "preinitial_market_dependency_digest": 64}
    if isinstance(row, dict) and row.get("component") == "EXIT":
        # Exit's runtime loader consumes the controller-sealed upstream proof
        # from COMPONENT_MANIFEST.json.  Treating it as optional lets a
        # technically valid package start with an identity contract that can
        # never resolve, producing a permanent runtime BLOCKED loop.
        supplied = market.keys() & row.keys()
        _need((market.keys() <= row.keys())
              or (allow_legacy_exit_preinitial and not supplied),
              "SUCCESSOR_EXIT_PREINITIAL_SCOPE")
        if market.keys() <= row.keys():
            fields.update(market)
    elif isinstance(row, dict) and market.keys() & row.keys():
        _need(False, "SUCCESSOR_EXIT_PREINITIAL_SCOPE")
    mode = {"observer_successor_mode"} if isinstance(row, dict) and (
        "observer_successor_mode" in row
    ) else set()
    _need(not mode or (row.get("component") == "ENTRY_OBSERVER"
                       and row["observer_successor_mode"] == "RUNNING"),
          "SUCCESSOR_OBSERVER_MODE")
    if isinstance(row, dict) and "preparation_nonce" in row:
        _need(row.get("component") == "GATEWAY", "SUCCESSOR_PREPARATION_NONCE_SCOPE")
        fields["preparation_nonce"] = 64
    _need(len(raw) <= 4096 and isinstance(row, dict)
          and set(row) == {"schema_version", "operation", "component", *fields, *mode}
          and type(row["schema_version"]) is int and row["schema_version"] == 6
          and row["operation"] == "PREPARE_SEALED_SUCCESSOR"
          and isinstance(row["component"], str)
          and (special or row["component"] in _SUCCESSOR_ADDITIONAL_SOURCES),
          "SUCCESSOR_REQUEST")
    for key, length in fields.items():
        _need(isinstance(row[key], str)
              and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", row[key]) is not None,
              "SUCCESSOR_IDENTITY")
    _need(row["source_commit"] != row["baseline_commit"], "SUCCESSOR_SAME_SOURCE")
    repair = _EXIT_LINEAGE_REPAIR.get()
    if repair is not None and row.get("component") == "EXIT" and dep.digest(raw) == repair[0]:
        _need(row.get("baseline_commit") == repair[1]
              and row.get("prior_manifest_sha256") == repair[2],
              "LINEAGE_REPAIR_REQUEST")
        row = {**row, "prior_manifest_sha256": repair[3]}
        if len(repair) == 6 and repair[4] is not None:
            row["prior_successor_main"] = repair[4]
            row["prior_successor_request_sha256"] = repair[5]
    return row


def _entry_successor_sources(
    owner: BindingOwner, commit: str, git_bytes: Callable[..., bytes],
) -> tuple[BindingOwner, dict[str, bytes]]:
    from component_release_host import archive_files

    _need(_TRADING_ENTRY_OWNERS.get(owner.component) == owner,
          "SUCCESSOR_ENTRY_OWNER")
    sources = archive_files(git_bytes("archive", "--format=tar", commit, "--", "src"))
    _need(all(name.startswith("src/") for name in sources)
          and "src/bybit_workbench/__init__.py" in sources, "SUCCESSOR_ENTRY_SOURCE_CLOSURE")
    delivery = _ENTRY_READER_DELIVERY in sources.get(_ENTRY_READER_SOURCE, b"").splitlines()
    return replace(owner, local_sources=tuple(sorted(sources)),
                   entry_reader_delivery=delivery), sources


def _ordinary_successor_predecessor(
    plan: dict[str, Any], *, reviewed_main: str, git_bytes: Callable[..., bytes],
    prior_manifest: bytes, dependency: Path,
) -> tuple[BindingOwner, Path, dict[str, bytes], bytes]:
    """Derive exact installed file layout and prior unit from reviewed Git.

    Pure verification; no selector or activation authority. The caller
    must independently attest protected files and the loaded process.
    """
    component = plan.get("component")
    _need(isinstance(component, str) and component in _OWNERS,
          "SUCCESSOR_ORDINARY_OWNER")
    owner = _OWNERS[component]
    if owner.component in _RESEARCH_OWNERS:
        _need(isinstance(plan.get("research_idle_digest"), str)
              and re.fullmatch(r"[a-f0-9]{64}", plan["research_idle_digest"]) is not None,
              "SUCCESSOR_RESEARCH_INVENTORY")
    for name, size in (("baseline_commit", 40), ("source_commit", 40),
                       ("dependency_digest", 64), ("prior_manifest_sha256", 64),
                       ("prior_unit_sha256", 64)):
        _need(isinstance(plan.get(name), str) and
              re.fullmatch(r"[a-f0-9]{" + str(size) + "}", plan[name]) is not None,
              "SUCCESSOR_IDENTITY")
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    _need(baseline != commit and re.fullmatch(r"[a-f0-9]{40}", reviewed_main) is not None,
          "SUCCESSOR_SOURCE_IDENTITY")
    git_bytes("merge-base", "--is-ancestor", baseline, commit)
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    _need(dependency == _COMPONENTS / "dependencies" / plan["dependency_digest"],
          "SUCCESSOR_DEPENDENCY")
    prior_root = _COMPONENTS / owner.root_name / "releases" / baseline
    old = json.loads(prior_manifest)
    _need(isinstance(old, dict) and old.get("component") == owner.component,
          "SUCCESSOR_PRIOR_MANIFEST")
    local = old.get("local_sources", {})
    candidate_owner = (_successor_owner(owner)
                       if component in _SUCCESSOR_ADDITIONAL_SOURCES else owner)
    repeated = old.get("rollback") == "SEALED_PREDECESSOR"
    prior_owner = candidate_owner if repeated else owner
    entry_sources: dict[str, bytes] | None = None
    if component in _TRADING_ENTRY_OWNERS:
        prior_owner, entry_sources = _entry_successor_sources(owner, baseline, git_bytes)
    _need(dep.digest(prior_manifest) == plan["prior_manifest_sha256"]
          and type(old.get("schema")) is int and old["schema"] == 1
          and old.get("component") == owner.component
          and old.get("source_commit") == baseline
          and old.get("dependency_digest") == dependency.name
          and old.get("entrypoint") == str(prior_root / owner.script_name)
          and old.get("unit_sha256") == plan["prior_unit_sha256"]
          and isinstance(local, dict) and set(local) == set(prior_owner.local_sources),
          "SUCCESSOR_PRIOR_MANIFEST")
    if repeated:
        _need(isinstance(old.get("prior_manifest_sha256"), str)
              and re.fullmatch(r"[a-f0-9]{64}", old["prior_manifest_sha256"]) is not None,
              "SUCCESSOR_PRIOR_LINEAGE")
    prior_entry = git_bytes("show", baseline + ":" + owner.entry)
    _need(dep.digest(prior_entry) == old.get("source_sha256"), "SUCCESSOR_PRIOR_ENTRY")
    sources = (entry_sources if entry_sources is not None else
               {name: git_bytes("show", baseline + ":" + name)
                for name in prior_owner.local_sources})
    _need(all(dep.digest(data) == local[name] for name, data in sources.items())
          and owner.script_name not in sources, "SUCCESSOR_PRIOR_SOURCE")
    # The management unit fixture belongs to the reviewed controller, not
    # the independently pinned executable source. Initial binding fixtures
    # may have been added after the installed worker's source commit.
    template = git_bytes("show", reviewed_main + ":" + owner.prior_fixture)
    unit = owner_binding(prior_owner, template, prior_root, dependency)
    _need((repeated or dep.digest(template) == old.get("prior_unit_sha256"))
          and dep.digest(unit) == plan["prior_unit_sha256"], "SUCCESSOR_UNIT_CONTRACT")
    return prior_owner, prior_root, {
        owner.script_name: prior_entry, **sources, "COMPONENT_MANIFEST.json": prior_manifest,
        **({"INSTALLED_COMMIT": (baseline + "\n").encode("ascii")}
           if component in _TRADING_ENTRY_OWNERS else {}),
    }, unit


def _ordinary_successor_source_plan(
    plan: dict[str, Any], *, reviewed_main: str, git_bytes: Callable[..., bytes],
    prior_manifest: bytes, prior_unit: bytes, dependency: Path,
) -> tuple[BindingOwner, Path, dict[str, bytes], bytes]:
    """Pure common source plan; no new selector or activation authority."""
    _need(dep.digest(prior_unit) == plan.get("prior_unit_sha256"), "SUCCESSOR_PRIOR_MANIFEST")
    prior_owner, prior_root, prior_files, expected_unit = _ordinary_successor_predecessor(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        prior_manifest=prior_manifest, dependency=dependency,
    )
    _need(prior_unit == expected_unit, "SUCCESSOR_UNIT_CONTRACT")
    owner = _OWNERS[prior_owner.component]
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    if owner.component == "RUNTIME_RECOVERY_SUPERVISOR" and _file_successor_plan(plan):
        _ws_unchanged_schema_source(plan, git_bytes)
    root = prior_root.parent / commit
    local = json.loads(prior_manifest).get("local_sources", {})
    prior_entry = prior_files[owner.script_name]
    candidate_owner = (_successor_owner(owner)
                       if owner.component in _SUCCESSOR_ADDITIONAL_SOURCES else owner)
    template = git_bytes("show", reviewed_main + ":" + owner.prior_fixture)
    entry = git_bytes("show", commit + ":" + owner.entry)
    if owner.component in _RESEARCH_OWNERS:
        _research_successor_source(owner, prior_entry)
        _research_successor_source(owner, entry)
    is_entry = owner.component in _TRADING_ENTRY_OWNERS
    if is_entry:
        candidate_owner, sources = _entry_successor_sources(owner, commit, git_bytes)
        _need(not prior_owner.entry_reader_delivery or candidate_owner.entry_reader_delivery,
              "SUCCESSOR_ENTRY_READER_DELIVERY_REMOVED")
    else:
        sources = {name: git_bytes("show", commit + ":" + name)
                   for name in candidate_owner.local_sources}
    _need(bool(entry) and (is_entry or all(sources.values()))
          and owner.script_name not in sources, "SUCCESSOR_EMPTY_SOURCE")
    files = {owner.script_name: entry, **sources}
    if is_entry:
        files["INSTALLED_COMMIT"] = (commit + "\n").encode("ascii")
    candidate_unit = owner_binding(candidate_owner, template, root, dependency)
    changed = sorted({name for name, data in sources.items()
                      if local.get(name) != dep.digest(data)} | (set(local) - set(sources)))
    if entry != prior_entry:
        changed = sorted([owner.entry, *changed])
    _need(bool(changed), "SUCCESSOR_NO_EXECUTABLE_DELTA")
    files["COMPONENT_MANIFEST.json"] = dep.canonical({
        "schema": 1, "component": owner.component, "source_commit": commit,
        "baseline_commit": baseline, "entrypoint": str(root / owner.script_name),
        "source_sha256": dep.digest(entry),
        "dependency_digest": dependency.name, "unit_sha256": dep.digest(candidate_unit),
        "prior_unit_sha256": plan["prior_unit_sha256"],
        "prior_manifest_sha256": plan["prior_manifest_sha256"],
        "rollback": "SEALED_PREDECESSOR", "changed_sources": changed,
        "local_sources": {name: dep.digest(data) for name, data in sources.items()},
    })
    return candidate_owner, root, files, candidate_unit


def sealed_successor_plan(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    prior_manifest: bytes, prior_unit: bytes, dependency: Path,
) -> tuple[BindingOwner, Path, dict[str, bytes], bytes]:
    """Derive a fixed ordinary or recovery successor without host mutation."""
    plan = _successor_request(raw)
    _need(plan["component"] in _SUCCESSOR_ADDITIONAL_SOURCES
          or _file_successor_admission_owner(plan["component"]), "SUCCESSOR_OWNER")
    return _ordinary_successor_source_plan(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        prior_manifest=prior_manifest, prior_unit=prior_unit, dependency=dependency,
    )


# A scoped schema successor is derived from the *reviewed* predecessor and
# target SQL rather than replaying the whole historical migration. The
# transaction is supplied by the migration actor; this planner executes no SQL.
_WS_SQL_PATH = "operations/sql/20261104_sub_ws_technical_resume.sql"
_WS_SQL_OLD_TTL = "       AND observed_at >= clock_timestamp() - interval '8 seconds'"
_WS_SQL_NEW_TTL = (
    "       -- Technical heartbeat only; signed generation/proof stays 15s.\n"
    "       AND observed_at >= clock_timestamp() - interval '60 seconds'"
)
_WS_SQL_GRANT = """-- #511: the existing definer joins the slot table even on a signed FLAT
-- account. Grant exactly the referenced columns to its NOLOGIN owner;
-- no new access for runtime cripta and no table-wide SELECT/UPDATE/DELETE.
GRANT SELECT (
    exchange_position_slot_claim_id, trading_account_id, identity_status,
    strategy_position_id, claim_state, exchange_position_key
) ON runtime.exchange_position_slot_claims
TO cripta_account_entry_safety_recovery;
"""
_WS_SQL_FUNCTION = (
    "control.clear_sub_ws_transient_latch(text,text,text,text,text,"
    "bigint,timestamptz,timestamptz)"
)
_WS_SQL_COLUMNS = (
    "exchange_position_slot_claim_id", "trading_account_id", "identity_status",
    "strategy_position_id", "claim_state", "exchange_position_key",
)


def _ws_sql_guard(body: str, *, granted: bool, financial_state: bool = True) -> str:
    _need("$ws_expected$" not in body and "$ws_guard$" not in body,
          "SUCCESSOR_SQL_DELIMITER")
    columns = ",".join("'" + c + "'" for c in _WS_SQL_COLUMNS)
    expected = "TRUE" if granted else "FALSE"
    financial_guard = """
  IF NOT EXISTS (SELECT 1 FROM control.execution_gates
                   WHERE mode='mainnet' AND enabled=0)
     OR EXISTS (SELECT 1 FROM strategy_entry.execution_permissions WHERE enabled=true)
     OR EXISTS (SELECT 1 FROM control.live_arm_sessions WHERE state='ACTIVE')
     OR EXISTS (SELECT 1 FROM control.account_live_arm_sessions WHERE state='ACTIVE')
  THEN
    RAISE EXCEPTION 'WS_SCHEMA_MIGRATION_FINANCIAL_STATE';
  END IF;""" if financial_state else ""
    return f"""
DO $ws_guard$
DECLARE f pg_catalog.pg_proc%ROWTYPE;
BEGIN
  IF session_user <> 'postgres' OR current_user <> 'postgres'
     OR current_setting('transaction_isolation') <> 'serializable'
     OR current_setting('server_version_num')::int NOT BETWEEN 160000 AND 169999
  THEN
    RAISE EXCEPTION 'WS_SCHEMA_MIGRATION_ACTOR';
  END IF;
  SELECT * INTO f FROM pg_catalog.pg_proc
    WHERE oid=to_regprocedure('{_WS_SQL_FUNCTION}');
  IF NOT FOUND OR pg_get_userbyid(f.proowner) <> 'cripta_account_entry_safety_recovery'
     OR NOT f.prosecdef OR f.proconfig IS DISTINCT FROM ARRAY['search_path=pg_catalog, pg_temp']
     OR f.prosrc IS DISTINCT FROM $ws_expected${body}$ws_expected$
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE oid=f.proowner AND NOT rolcanlogin)
     OR NOT has_function_privilege('cripta',f.oid,'EXECUTE')
     OR EXISTS (SELECT 1 FROM aclexplode(coalesce(f.proacl,acldefault('f',f.proowner))) a
          WHERE a.grantee NOT IN (f.proowner, (SELECT oid FROM pg_roles WHERE rolname='cripta'))
             OR a.privilege_type <> 'EXECUTE' OR (a.grantee <> f.proowner AND a.is_grantable))
  THEN
    RAISE EXCEPTION 'WS_SCHEMA_MIGRATION_FUNCTION_DRIFT';
  END IF;
  IF has_table_privilege('cripta_account_entry_safety_recovery',
                         'runtime.exchange_position_slot_claims','SELECT')
     OR has_table_privilege('cripta_account_entry_safety_recovery',
                            'runtime.exchange_position_slot_claims','UPDATE,DELETE')
     OR has_table_privilege('cripta','runtime.account_entry_safety_blocks','DELETE')
     OR EXISTS (SELECT 1 FROM unnest(ARRAY[{columns}]) AS cols(c)
          WHERE has_column_privilege('cripta_account_entry_safety_recovery',
                    'runtime.exchange_position_slot_claims',c,'SELECT')
                    IS DISTINCT FROM {expected})
  THEN
    RAISE EXCEPTION 'WS_SCHEMA_MIGRATION_ACL_DRIFT';
  END IF;
{financial_guard.lstrip(chr(10))}
END;
$ws_guard$;
"""


def _ws_schema_programs(prior: bytes, target: bytes) -> dict[str, bytes]:
    """Exact additive forward/reverse DDL, never the original migration batch.

    Refuse drift in any other SQL statement, or any change to the signed
    evidence TTL, protection predicate, owner/connector scope or latch logic.
    Caller must use the existing exclusive release lock, fresh verified
    backup, postgres actor and durable transaction/rollback evidence.
    """
    old = prior.decode("utf-8")
    new = target.decode("utf-8")
    marker = "GRANT INSERT ON runtime.account_ws_technical_resume_events\n"
    _need(old.count(_WS_SQL_OLD_TTL) == old.count(marker) == 1
          and _WS_SQL_GRANT not in old
          and new == old.replace(_WS_SQL_OLD_TTL, _WS_SQL_NEW_TTL, 1).replace(
              marker, _WS_SQL_GRANT + marker, 1), "SUCCESSOR_SQL_DELTA")
    start = "CREATE OR REPLACE FUNCTION control.clear_sub_ws_transient_latch("
    def function_and_body(source: str) -> tuple[str, str]:
        _need(source.count(start) == source.count("AS $resume$") == 1
              and source.count("$resume$;") == 1, "SUCCESSOR_SQL_FUNCTION")
        function = start + source.split(start, 1)[1].split("$resume$;", 1)[0] + "$resume$;\n"
        return function, function.split("AS $resume$", 1)[1].split("$resume$;", 1)[0]
    old_function, old_body = function_and_body(old)
    new_function, new_body = function_and_body(new)
    revoke = _WS_SQL_GRANT[_WS_SQL_GRANT.index("GRANT SELECT"):].replace(
        "GRANT SELECT", "REVOKE SELECT", 1,
    ).replace("TO cripta_account_entry_safety_recovery;", "FROM cripta_account_entry_safety_recovery;")
    prefix = "SET LOCAL lock_timeout = '3s';\nSET LOCAL statement_timeout = '20s';\n"
    up = (prefix + _ws_sql_guard(old_body, granted=False) + _WS_SQL_GRANT
          + new_function + _ws_sql_guard(new_body, granted=True))
    down = (prefix + _ws_sql_guard(new_body, granted=True) + old_function
            + revoke + _ws_sql_guard(old_body, granted=False))
    return {
        "apply": up.encode(), "reverse": down.encode(),
        "check_prior": (prefix + _ws_sql_guard(old_body, granted=False)).encode(),
        "check_target": (prefix + _ws_sql_guard(new_body, granted=True)).encode(),
    }


def ws_recovery_schema_successor(prior: bytes, target: bytes) -> tuple[bytes, bytes]:
    programs = _ws_schema_programs(prior, target)
    return programs["apply"], programs["reverse"]


def _successor_activation_request(raw: bytes) -> dict[str, Any]:
    """Only a reviewed exact preparation request and immutable receipt are selectable."""
    row = json.loads(raw)
    fields = {"prepare_commit": 40, "prepare_request_sha256": 64,
              "prepare_receipt_sha256": 64}
    if isinstance(row, dict) and "preinitial_observation_sha256" in row:
        _need(row.get("component") in ("ENTRY_OBSERVER", "GATEWAY"),
              "SUCCESSOR_ACTIVATION_PREINITIAL_SCOPE")
        fields["preinitial_observation_sha256"] = 64
    _need(len(raw) <= 4096 and isinstance(row, dict)
          and set(row) == {"schema_version", "operation", "component", *fields}
          and type(row["schema_version"]) is int and row["schema_version"] == 6
          and row["operation"] == "ACTIVATE_SEALED_SUCCESSOR"
          and isinstance(row["component"], str)
          and (row["component"] in (
               "ENTRY_OBSERVER", "EXIT", "MARKET_SOURCE", "GATEWAY", "PRIVATE_RUNTIME",
               )
               or row["component"] in _SUCCESSOR_ADDITIONAL_SOURCES
               or _file_successor_admission_owner(row["component"])),
          "SUCCESSOR_ACTIVATION_REQUEST")
    for key, length in fields.items():
        _need(isinstance(row[key], str)
              and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", row[key]) is not None,
              "SUCCESSOR_ACTIVATION_IDENTITY")
    return row


def _selected_successor_preparation(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    allow_legacy_exit_preinitial: bool = False,
) -> tuple[dict[str, Any], bytes]:
    selection = _successor_activation_request(raw)
    commit = selection["prepare_commit"]
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    prepared = _reviewed_request_bytes(commit, selection["prepare_request_sha256"], git_bytes)
    plan = _successor_request(
        prepared, allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
    )
    _need(dep.digest(prepared) == selection["prepare_request_sha256"]
          and plan["component"] == selection["component"], "SUCCESSOR_PREPARATION_DRIFT")
    return selection, prepared


def _successor_prepared_receipt(
    prepared: bytes, *, manifest: bytes, candidate_unit: bytes, prior_pid: int,
    prior_pids: dict[str, int] | None = None,
    prior_manifest_sha256: str | None = None,
    allow_legacy_exit_preinitial: bool = False,
) -> bytes:
    plan = _successor_request(
        prepared, allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
    )
    stopped_observer = (plan["component"] == "ENTRY_OBSERVER"
                        and plan.get("observer_successor_mode") != "RUNNING")
    _need(type(prior_pid) is int and (prior_pid == 0 if stopped_observer else prior_pid > 0),
          "SUCCESSOR_PRIOR_PID")
    if plan["component"] == "PRIVATE_RUNTIME":
        _need(isinstance(prior_pids, dict) and set(prior_pids) == set(_private_units())
              and all(type(pid) is int and pid > 0 for pid in prior_pids.values())
              and prior_pids[_private_units()[0]] == prior_pid
              and len(set(prior_pids.values())) == 2, "SUCCESSOR_PRIVATE_PRIOR_PIDS")
    else:
        _need(prior_pids is None, "SUCCESSOR_PRIOR_PID_SCOPE")
    if prior_manifest_sha256 is not None:
        _need(allow_legacy_exit_preinitial
              and isinstance(prior_manifest_sha256, str)
              and re.fullmatch(r"[a-f0-9]{64}", prior_manifest_sha256) is not None,
              "SUCCESSOR_PRIOR_MANIFEST_SCOPE")
    return dep.canonical({
        "state": "SEALED_SUCCESSOR_PREPARED", "request_sha256": dep.digest(prepared),
        "component": plan["component"], "source_commit": plan["source_commit"],
        "manifest_sha256": dep.digest(manifest),
        "candidate_unit_sha256": dep.digest(candidate_unit),
        "prior_pid": prior_pid,
        "prior_manifest_sha256": (
            plan["prior_manifest_sha256"] if prior_manifest_sha256 is None
            else prior_manifest_sha256
        ),
        **({"prior_pids": prior_pids} if prior_pids is not None else {}),
        "dependency_digest": plan["dependency_digest"], "activation_authority": False,
        "sql_applied": False, "runtime_behavior_verified": False,
    })


def _verify_successor_prepared_receipt(
    selection: dict[str, Any], prepared: bytes, receipt: bytes, *,
    manifest: bytes, candidate_unit: bytes, prior_pid: int,
    prior_pids: dict[str, int] | None = None,
    prior_manifest_sha256: str | None = None,
    allow_legacy_exit_preinitial: bool = False,
) -> None:
    _need(dep.digest(receipt) == selection["prepare_receipt_sha256"]
          and receipt == _successor_prepared_receipt(
              prepared, manifest=manifest, candidate_unit=candidate_unit, prior_pid=prior_pid,
              prior_pids=prior_pids,
              prior_manifest_sha256=prior_manifest_sha256,
              allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
          ), "SUCCESSOR_ACTIVATION_RECEIPT_DRIFT")


def _ws_schema_client_failure(stderr: bytes | None) -> str:
    # Never emit raw libpq/server diagnostics or arbitrary SQL parameters.
    error = (stderr or b"").decode("utf-8", errors="replace").lower()
    if any(value in error for value in (
        "permission denied", "operation not permitted", "authentication failed",
        "not allowed", "access denied", "account is locked",
    )):
        return "SCHEMA_ACTOR_OR_POLICY_DENIED"
    for reason in ("ACTOR", "FUNCTION_DRIFT", "ACL_DRIFT", "FINANCIAL_STATE"):
        if "ws_schema_migration_" + reason.lower() in error:
            return "WS_SCHEMA_MIGRATION_" + reason
    if "connection to server" in error or "could not connect" in error:
        return "SCHEMA_CLIENT_CONNECTION_FAILED"
    if "no such file or directory" in error or "could not execute" in error:
        return "SCHEMA_CLIENT_EXECUTABLE_UNAVAILABLE"
    return "SCHEMA_CLIENT_UNCLASSIFIED"


def _ws_file_observation(
    row: dict[str, Any], baseline: dict[str, Any], *, started: float, previous: int,
) -> int:
    """Observe the exact unchanged recovery contract, not a synthetic latch clear."""
    old = baseline.get("evidence")
    new = row.get("evidence")
    _need(isinstance(old, dict) and isinstance(new, dict)
          and isinstance(old.get("units"), dict) and len(old["units"]) == 10,
          "WS_FILE_OBSERVATION_SCOPE")
    old_technical = old.get("sub_ws_technical")
    new_technical = new.get("sub_ws_technical")
    # The exact no-latch producer returns only state and release, before
    # entering any recovery path. Do not require fictional mutation flags
    # or default missing flags to false for an actual recovery outcome.
    def unchanged_technical(value: Any) -> bool:
        if not isinstance(value, dict):
            return False
        if value.get("state") == "NO_LATCH":
            return (set(value) == {"state", "release"}
                    and value["release"] == baseline.get("release"))
        return (value.get("state") in ("BLOCKED", "RECOVERED")
                and all(value.get(key) is False for key in (
                    "exchange_mutation", "gate_change", "owner_arm_change",
                )))

    _need(isinstance(old_technical, dict) and isinstance(new_technical, dict)
          and unchanged_technical(old_technical) and unchanged_technical(new_technical)
          and new_technical.get("state") == old_technical.get("state")
          and new_technical.get("reason") == old_technical.get("reason")
          and isinstance(baseline.get("journal_sha256"), str)
          and re.fullmatch(r"[a-f0-9]{64}", baseline["journal_sha256"]) is not None
          and row.get("journal_sha256") == baseline["journal_sha256"],
          "WS_FILE_OBSERVATION_DRIFT")
    release = baseline.get("release")
    _need(isinstance(release, str) and re.fullmatch(r"[a-f0-9]{40}", release) is not None,
          "WS_FILE_OBSERVATION_RELEASE")
    ttl = old.get("technical_heartbeat_max_age_seconds")
    _need(new.get("technical_heartbeat_max_age_seconds") == ttl,
          "WS_FILE_OBSERVATION_CONTRACT")
    old_liveness, new_liveness = old.get("sub_ws_liveness"), new.get("sub_ws_liveness")
    if old_liveness is not None:
        _need(isinstance(old_liveness, dict) and isinstance(new_liveness, dict)
              and new_liveness.get("max_age_seconds") == old_liveness.get("max_age_seconds")
              and old_liveness.get("activation_authority") is False
              and new_liveness.get("activation_authority") is False,
              "WS_FILE_OBSERVATION_CONTRACT")
    else:
        _need(new_liveness is None, "WS_FILE_OBSERVATION_CONTRACT")
    return _successor_observation(
        row, release=release, expected_units=set(old["units"]), started=started,
        previous=previous, new=ttl == 60,
    )


def _ws_unchanged_schema_source(
    plan: dict[str, Any], git_bytes: Callable[..., bytes],
) -> bytes:
    """Bind the file-only request to one exact reviewed SQL source on both sides."""
    _need(plan.get("component") == "RUNTIME_RECOVERY_SUPERVISOR"
          and _file_successor_plan(plan), "WS_FILE_SUCCESSOR_SCOPE")
    prior = git_bytes("show", plan["baseline_commit"] + ":" + _WS_SQL_PATH)
    target = git_bytes("show", plan["source_commit"] + ":" + _WS_SQL_PATH)
    _need(bool(prior) and prior == target, "WS_FILE_SCHEMA_DELTA")
    # Validate the unchanged source against the same fixed schema family
    # used by the migration adapter. Arbitrary SQL cannot be passed through.
    _ws_unchanged_schema_program(prior)
    return prior


def _ws_unchanged_schema_program(source: bytes) -> bytes:
    old_ttl, new_ttl = _WS_SQL_OLD_TTL.encode(), _WS_SQL_NEW_TTL.encode()
    grant = _WS_SQL_GRANT.encode()
    marker = b"GRANT INSERT ON runtime.account_ws_technical_resume_events\n"
    if source.count(new_ttl) == source.count(grant) == 1:
        prior = source.replace(new_ttl, old_ttl, 1).replace(grant, b"", 1)
        _ws_schema_programs(prior, source)
        granted = True
    else:
        _need(source.count(old_ttl) == source.count(marker) == 1
              and new_ttl not in source and grant not in source, "WS_FILE_SCHEMA_FAMILY")
        target = source.replace(old_ttl, new_ttl, 1).replace(marker, grant + marker, 1)
        _ws_schema_programs(source, target)
        granted = False
    text = source.decode("utf-8")
    body = text.split("AS $resume$", 1)[1].split("$resume$;", 1)[0]
    return ("SET LOCAL lock_timeout = '3s';\nSET LOCAL statement_timeout = '20s';\n"
            + _ws_sql_guard(body, granted=granted, financial_state=False)).encode()


def _run_ws_schema_program(
    prior: bytes, target: bytes, operation: str, *,
    record: Callable[..., None],
) -> str:
    """Run only a reviewed, derived SQL program under the actual migration actor.

    A failed or lost psql response is not evidence of rollback. Mutation intents
    are recorded before execution; only an observed successful transaction is
    recorded as committed. The caller must own the release lock, fresh backup,
    service quiescence and independent state readback. No retry is performed here.
    """
    _need(os.geteuid() == 0, "SUCCESSOR_SQL_ROOT_ACTOR")
    if operation == "check_unchanged":
        _need(prior == target, "WS_FILE_SCHEMA_DELTA")
        programs = {"check_unchanged": _ws_unchanged_schema_program(prior)}
    else:
        programs = _ws_schema_programs(prior, target)
    _need(operation in programs, "SUCCESSOR_SQL_OPERATION")
    is_read = operation in ("check_prior", "check_target", "check_unchanged")
    prefix = b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\n"
    if is_read:
        prefix += b"SET TRANSACTION READ ONLY;\n"
    sql = prefix + programs[operation]
    digest = dep.digest(sql)
    _require_ws_migration_capabilities()
    record("SCHEMA_READ_INTENT" if is_read else "SCHEMA_MUTATION_INTENT",
           operation=operation, sql_sha256=digest, actor="postgres")
    try:
        result = subprocess.run(
            # Pin the actual PG16 client, not Debian's environment-dependent
            # pg_wrapper. Keep the same runuser/PAM actor and peer socket.
            ["/usr/sbin/runuser", "-u", "postgres", "--",
             "/usr/lib/postgresql/16/bin/psql",
             "-X", "-w", "-h", "/var/run/postgresql", "-p", "5432",
             "-U", "postgres", "-d", "cripta", "-v", "ON_ERROR_STOP=1",
             "-v", "VERBOSITY=verbose", "--single-transaction", "--file=-"],
            input=sql, capture_output=True, check=False, timeout=45, cwd="/",
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PGCONNECT_TIMEOUT": "5"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        record("SCHEMA_READ_FAILED" if is_read else "SCHEMA_OUTCOME_UNKNOWN",
               operation=operation, sql_sha256=digest, reason=type(exc).__name__)
        raise RuntimeError("SUCCESSOR_SQL_READ_FAILED" if is_read
                           else "SUCCESSOR_SQL_OUTCOME_UNKNOWN") from None
    if result.returncode != 0:
        record("SCHEMA_READ_FAILED" if is_read else "SCHEMA_OUTCOME_UNKNOWN",
               operation=operation, sql_sha256=digest, returncode=result.returncode,
               reason=_ws_schema_client_failure(result.stderr))
        raise RuntimeError("SUCCESSOR_SQL_READ_FAILED" if is_read
                           else "SUCCESSOR_SQL_OUTCOME_UNKNOWN")
    record("SCHEMA_READ_VERIFIED" if is_read else "SCHEMA_TRANSACTION_COMMITTED",
           operation=operation, sql_sha256=digest, actor="postgres")
    return digest


def _stage_sealed_successor_files(root: Path, files: dict[str, bytes]) -> None:
    """Shared immutable staging for reviewed sealed source successors."""
    from component_release_host import _dir, _protected, _syncdir, _write

    gid = grp.getgrnam("cripta").gr_gid
    for directory in (root.parent.parent, root.parent, root):
        _dir(directory, gid)
    paths = {root / name: data for name, data in files.items()}
    directories = {parent for path in paths for parent in path.parents
                   if parent != root and parent.is_relative_to(root)}
    for directory in sorted(directories, key=lambda path: len(path.parts)):
        _dir(directory, gid)
    for path, data in paths.items():
        if not path.exists():
            _write(path, data, gid)
        info = _protected(path)
        _need(path.read_bytes() == data and info.st_gid == gid
              and stat.S_IMODE(info.st_mode) == 0o440, "SUCCESSOR_ARTIFACT_DRIFT")
    _need(set(root.rglob("*")) == set(paths) | directories, "SUCCESSOR_ARTIFACT_SET")
    for directory in sorted(directories, key=lambda path: -len(path.parts)):
        _syncdir(directory)
    _syncdir(root)
    _sealed_successor_files(root, files)


def _quarantine_stale_exit_preinitial_candidate(
    root: Path, files: dict[str, bytes], *, prior_unit: bytes,
) -> None:
    """Move one inactive failed EXIT prepare candidate out of the way.

    An earlier EXIT prepare could stage the source tree and then fail while
    checking the optional preinitial market proof. A later ordinary prepare
    has the same source directory but a different manifest (without that
    optional proof), so immutable staging correctly reports artifact drift.
    This narrow recovery keeps immutability: it only quarantines a candidate
    whose manifest differs by exactly that obsolete field, and only while the
    live predecessor unit is still the pinned prior unit.
    """
    from component_release_host import _protected, _syncdir

    if not root.exists():
        return
    manifest_path = root / "COMPONENT_MANIFEST.json"
    if not manifest_path.exists():
        return
    _protected(root, directory=True)
    manifest_info = _protected(manifest_path)
    _need(0 < manifest_info.st_size <= 1024 * 1024,
          "SUCCESSOR_STALE_MANIFEST_BOUNDS")
    expected = json.loads(files["COMPONENT_MANIFEST.json"])
    existing = json.loads(manifest_path.read_bytes())
    _need(
        isinstance(expected, dict) and isinstance(existing, dict)
        and "preinitial_market" not in expected
        and "preinitial_market" in existing,
        "SUCCESSOR_STALE_CANDIDATE_KIND",
    )
    existing.pop("preinitial_market")
    _need(existing == expected, "SUCCESSOR_STALE_CANDIDATE_IDENTITY")
    _need(str(root).encode() not in prior_unit,
          "SUCCESSOR_STALE_CANDIDATE_ACTIVE")
    quarantine = root.with_name(
        root.name + ".stale-preinitial-"
        + dep.digest(manifest_path.read_bytes())[:16]
    )
    _need(not quarantine.exists(), "SUCCESSOR_STALE_QUARANTINE_COLLISION")
    root.rename(quarantine)
    _syncdir(root.parent)
    _need(not root.exists(), "SUCCESSOR_STALE_QUARANTINE")


def _persist_successor_preparation(
    state_root: Path, raw: bytes, *, manifest: bytes, candidate_unit: bytes, prior_pid: int,
    prior_pids: dict[str, int] | None = None,
) -> str:
    from component_release_host import _notify_job_preparation, _protected, _syncdir, _write

    receipt = _successor_prepared_receipt(
        raw, manifest=manifest, candidate_unit=candidate_unit, prior_pid=prior_pid,
        prior_pids=prior_pids,
    )
    path = state_root / ("successor-" + dep.digest(raw) + ".json")
    if not path.exists():
        _write(path, receipt, 0, 0o600)
        _syncdir(state_root)
    _protected(path)
    _need(path.read_bytes() == receipt, "SUCCESSOR_RECEIPT_DRIFT")
    _notify_job_preparation(path, raw, receipt)
    return "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"


def _load_exit_successor_history(
    reviewed_main: str, git_bytes: Callable[..., bytes], state_root: Path,
) -> Any:
    """Load the same fixed read-only journal verifier in the locked closure."""
    from component_release_host import _component_closure_matches, _protected, _write

    closure = Path(__file__).resolve().parent
    _need(_component_closure_matches(closure, state_root), "SUCCESSOR_EXIT_HISTORY_CLOSURE")
    _protected(closure, directory=True)
    name = "component_registry_backfill"
    path = closure / (name + ".py")
    data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
    _need(0 < len(data) <= 1024 * 1024, "SUCCESSOR_EXIT_HISTORY_BOUNDS")
    if path.exists():
        _protected(path)
        _need(path.read_bytes() == data, "SUCCESSOR_EXIT_HISTORY_DRIFT")
    else:
        _need(name not in sys.modules, "SUCCESSOR_EXIT_HISTORY_PREEXISTING")
        compile(data, name, "exec")
        _write(path, data, 0, 0o400)
    module = importlib.import_module(name)
    _need(Path(module.__file__).resolve() == path, "SUCCESSOR_EXIT_HISTORY_IDENTITY")
    return module


def _load_exit_market_replay_sources(
    reviewed_main: str, git_bytes: Callable[..., bytes], state_root: Path,
) -> Any:
    """Load fixed candidate replay dispatcher in the locked closure."""
    from component_release_host import _component_closure_matches, _protected, _write

    closure = Path(__file__).resolve().parent
    _need(_component_closure_matches(closure, state_root), "SUCCESSOR_EXIT_HISTORY_CLOSURE")
    _protected(closure, directory=True)
    name = "component_registry_remaining_sources"
    path = closure / (name + ".py")
    data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
    _need(0 < len(data) <= 1024 * 1024, "SUCCESSOR_EXIT_HISTORY_BOUNDS")
    if path.exists():
        _protected(path)
        _need(path.read_bytes() == data, "SUCCESSOR_EXIT_HISTORY_DRIFT")
    else:
        _need(name not in sys.modules, "SUCCESSOR_EXIT_HISTORY_PREEXISTING")
        compile(data, name, "exec")
        _write(path, data, 0, 0o400)
    module = importlib.import_module(name)
    _need(Path(module.__file__).resolve() == path, "SUCCESSOR_EXIT_HISTORY_IDENTITY")
    return module


def _verify_exit_predecessor(
    adapter: Any, prior_plan: dict[str, Any], root: Path, dependency: Path,
    git_bytes: Callable[..., bytes], reviewed_main: str, state_root: Path,
) -> None:
    from component_release_host import _protected, _read_evidence

    if prior_plan.get("sealed_successor") is not True:
        adapter.verify_artifact(prior_plan, root, dependency, git_bytes, reviewed_main)
        return
    _need(root == _COMPONENTS / "exit" / "releases" / prior_plan["source_commit"]
          and dependency.name == prior_plan["dependency_digest"],
          "SUCCESSOR_EXIT_PRIOR_SEALED_IDENTITY")
    files = prior_plan["sealed_files"]
    _need(dep.digest(files["COMPONENT_MANIFEST.json"]) == prior_plan["manifest_sha256"],
          "SUCCESSOR_EXIT_PRIOR_SEALED_MANIFEST")
    _sealed_successor_files(root, files)
    pins = prior_plan.get("selected_lineage_journals", {
        prior_plan["selected_request_sha256"]: prior_plan["selected_journal_sha256"],
    })
    for key, checksum in pins.items():
        path = state_root / ("exit-successor-" + key + ".jsonl")
        info = _protected(path)
        _need(0 < info.st_size <= 1024 * 1024, "SUCCESSOR_EXIT_PRIOR_JOURNAL_BOUNDS")
        _need(dep.digest(_read_evidence(path, 1024 * 1024, expected=info))
              == checksum, "SUCCESSOR_EXIT_PRIOR_JOURNAL_DRIFT")


def _exit_successor_inputs(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, dependency: Path,
    allow_legacy_exit_preinitial: bool = False,
) -> tuple[Any, dict[str, Any], Path, bytes, Path, dict[str, bytes], bytes]:
    """Rebuild the historical predecessor and candidate without staging or switching."""
    from component_release_host import _protected, _read_evidence

    plan = _successor_request(raw)
    _need(plan["component"] == "EXIT", "SUCCESSOR_EXIT_SCOPE")
    if "prior_successor_main" in plan:
        # Only an exact, durably selected successor may be a predecessor.
        # Pending behavior is a repair/rollback input, never registry acceptance.
        history = _load_exit_successor_history(reviewed_main, git_bytes, state_root)
        with history._pinned_exit_history(state_root, backup_root):
            requested_key = plan["prior_successor_request_sha256"]
            bridge = None
            bridge_finder = getattr(history, "_historical_predecessor_bridge", None)
            if (getattr(history, "__name__", None) == "component_registry_backfill"
                    and callable(bridge_finder)):
                bridge = bridge_finder(
                    sys.modules[__name__], requested_key, plan,
                    (plan["baseline_commit"], plan["dependency_digest"]),
                    reviewed_main, git_bytes, state_root,
                )
            key = bridge["request_sha256"] if bridge is not None else requested_key
            path = state_root / ("exit-successor-" + key + ".jsonl")
            info = _protected(path)
            _need(0 < info.st_size <= 1024 * 1024, "SUCCESSOR_EXIT_PRIOR_JOURNAL_BOUNDS")
            body = _read_evidence(path, 1024 * 1024, expected=info)
            selected = history.exit_successor_selection(
                sys.modules[__name__], key, body,
                expected=(plan["baseline_commit"], plan["dependency_digest"]),
                reviewed_main=reviewed_main, git_bytes=git_bytes, backup_root=backup_root,
                observation_only=True, state_root=state_root,
                historical_successor=_EXIT_LINEAGE_REPAIR.get() is None,
            )
            effective_plan = plan
            if bridge is not None:
                effective_plan = {
                    **plan,
                    "prior_successor_main": selected.reviewed_main,
                    "prior_successor_request_sha256": selected.request_digest,
                }
            _need(selected.reviewed_main == effective_plan["prior_successor_main"]
                  and selected.plan["prior_binding_main"] == plan["prior_binding_main"]
                  and selected.plan["prior_binding_request_sha256"]
                  == plan["prior_binding_request_sha256"], "SUCCESSOR_EXIT_PRIOR_LINEAGE")
            adapter, ancestor, old_root, old_files, prior_unit = (
                history._exit_successor_sealed_evidence(
                    sys.modules[__name__], dependency, selected, state_root,
                    backup_root, reviewed_main, git_bytes,
                    allow_legacy_exit_preinitial=True,
                )
            )
            marker = old_files["COMPONENT_MANIFEST.json"]
            physical_prior_manifest = dep.digest(marker)
            _need(old_root.name == plan["baseline_commit"]
                  and (physical_prior_manifest == plan["prior_manifest_sha256"]
                       or bridge is not None)
                  and dep.digest(prior_unit) == plan["prior_unit_sha256"],
                  "SUCCESSOR_EXIT_PRIOR_PINS")
            if bridge is not None:
                effective_plan["prior_manifest_sha256"] = physical_prior_manifest
            lineage_pins = {key: selected.journal_digest}
            if requested_key != key:
                lineage_pins[requested_key] = dep.digest(body)
            ancestor_selection = getattr(selected, "artifact_selection", None)
            while ancestor_selection is not None:
                lineage_pins[ancestor_selection.request_digest] = ancestor_selection.journal_digest
                ancestor_selection = ancestor_selection.artifact_selection
            prior_plan = {
                **ancestor, "source_commit": old_root.name,
                "selected_lineage_journals": lineage_pins,
                "source_sha256": json.loads(marker)["source_sha256"],
                "manifest_sha256": dep.digest(marker), "sealed_successor": True,
                "original_binding_plan": ancestor.get("original_binding_plan", ancestor),
                "sealed_files": old_files, "selected_process": selected.process,
                "selected_journal_sha256": selected.journal_digest,
                "selected_request_sha256": key, "selected_reviewed_main": selected.reviewed_main,
            }
        root, files, unit = adapter.successor_source_plan(
            effective_plan, prior_plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
            prior_manifest=marker, prior_unit=prior_unit, dependency=dependency,
            allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
        )
        return adapter, prior_plan, old_root, prior_unit, root, files, unit

    old_main, key = plan["prior_binding_main"], plan["prior_binding_request_sha256"]
    git_bytes("merge-base", "--is-ancestor", old_main, reviewed_main)
    matches = tuple(child for child in _binding_members(git_bytes("show", old_main + ":" + _REQUEST))
                    if dep.digest(child) == key)
    _need(len(matches) == 1, "SUCCESSOR_EXIT_PRIOR_REQUEST")
    prior_plan = parse_binding_request(matches[0])
    _need(prior_plan["component"] == "EXIT"
          and prior_plan["source_commit"] == plan["baseline_commit"]
          and prior_plan["dependency_digest"] == plan["dependency_digest"],
          "SUCCESSOR_EXIT_PRIOR_IDENTITY")
    journal = state_root / ("dependency-bind-" + key + ".jsonl")
    backup = backup_root / ("dependency-bind-" + key)
    info = _protected(journal)
    _protected(backup, directory=True)
    _need(0 < info.st_size <= 16 * 1024 * 1024, "SUCCESSOR_EXIT_JOURNAL_BOUNDS")
    body = _read_evidence(journal, 16 * 1024 * 1024, expected=info)
    _need(body.endswith(b"\n"), "SUCCESSOR_EXIT_JOURNAL_INCOMPLETE")
    events = [json.loads(line) for line in body.splitlines()]
    _need(len(events) >= 2 and all(isinstance(event, dict) for event in events),
          "SUCCESSOR_EXIT_JOURNAL")
    first, last = events[0], events[-1]
    _need(first.get("phase") == "ADMISSION" and first.get("reviewed_main") == old_main
          and first.get("request_sha256") == key and first.get("backup") == str(backup)
          and last.get("phase") == "COMPONENT_RUNTIME_ACCEPTED"
          and last.get("source_commit") == prior_plan["source_commit"]
          and last.get("dependency_digest") == dependency.name,
          "SUCCESSOR_EXIT_PRIOR_ACCEPTANCE")
    for name in ("prior.service", "candidate.service", "manifest.json"):
        info = _protected(backup / name)
        _need(0 < info.st_size <= 16384, "SUCCESSOR_EXIT_BACKUP_BOUNDS")
    proof = _read_evidence(backup / "manifest.json", 16384)
    meta = json.loads(proof)
    _need(dep.digest(proof) == first.get("manifest_sha256")
          and meta.get("component") == "EXIT"
          and meta.get("source_commit") == prior_plan["source_commit"]
          and meta.get("dependency_digest") == dependency.name
          and meta.get("retained_artifact_sha256") == prior_plan["payload_sha256"]
          and meta.get("retained_manifest_sha256") == prior_plan["manifest_sha256"],
          "SUCCESSOR_EXIT_BACKUP_IDENTITY")
    adapter = _load_exit_binding(reviewed_main, git_bytes, state_root)
    prior_unit = _read_evidence(backup / "candidate.service", 16384)
    _need(adapter.binding(prior_plan, _read_evidence(backup / "prior.service", 16384)) == prior_unit
          and dep.digest(prior_unit) == meta.get("unit_sha256"),
          "SUCCESSOR_EXIT_PRIOR_UNIT")
    old_root = _COMPONENTS / "exit" / "releases" / plan["baseline_commit"]
    adapter.verify_artifact(prior_plan, old_root, dependency, git_bytes, reviewed_main)
    marker = old_root / "EXIT_COMPONENT_PREPARED.json"
    _protected(marker)
    _need(0 < marker.stat().st_size <= 1024 * 1024, "SUCCESSOR_EXIT_MANIFEST_BOUNDS")
    root, files, candidate = adapter.successor_source_plan(
        plan, prior_plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        prior_manifest=marker.read_bytes(), prior_unit=prior_unit, dependency=dependency,
    )
    return adapter, prior_plan, old_root, prior_unit, root, files, candidate


def _exit_prior_process_revalidation(
    current: dict[str, Any], historical: dict[str, Any],
) -> dict[str, Any] | None:
    """Allow one exact old-release restart during successor preparation only.

    The historical successor journal is immutable evidence and must not be
    rewritten.  A known predecessor restart can, however, replace its PID
    before a read-only candidate preparation.  The live readback has already
    proved the exact old release, dependency and unit; this helper additionally
    requires the sole expected restart increment and byte-for-byte equality for
    every non-invocation field.  Activation still binds to the fresh PID in the
    preparation receipt.
    """
    if current == historical:
        return None
    invocation = frozenset(("pid", "pid_start_ticks", "n_restarts"))
    _need(
        isinstance(historical, dict)
        and set(current) == set(historical)
        and invocation <= current.keys()
        and type(historical.get("pid")) is int and historical["pid"] > 0
        and type(current.get("pid")) is int and current["pid"] > 0
        and current["pid"] != historical["pid"]
        and str(historical.get("pid_start_ticks", "")).isdigit()
        and str(current.get("pid_start_ticks", "")).isdigit()
        and current["pid_start_ticks"] != historical["pid_start_ticks"]
        and type(historical.get("n_restarts")) is int
        and historical["n_restarts"] >= 0
        and type(current.get("n_restarts")) is int
        and current["n_restarts"] == historical["n_restarts"] + 1
        and all(current[key] == historical[key] for key in current.keys() - invocation),
        "SUCCESSOR_EXIT_PRIOR_PID",
    )
    return {
        "kind": "SAME_RELEASE_REATTESTED",
        "historical_pid": historical["pid"],
        "historical_start_ticks": historical["pid_start_ticks"],
        "historical_n_restarts": historical["n_restarts"],
        "observed_pid": current["pid"],
        "observed_start_ticks": current["pid_start_ticks"],
        "observed_n_restarts": current["n_restarts"],
    }


def _exit_activation_prior_process(
    current: dict[str, Any], historical: dict[str, Any] | None, *, receipt_pid: int,
) -> None:
    """Bind activation to the prepared PID while allowing its one re-attestation.

    Preparation may have accepted one exact restart of the old release. The
    historical successor journal still contains the older process identity,
    so activation must reuse the same bounded revalidation instead of
    requiring that stale identity byte-for-byte.
    """
    if historical is not None and current != historical:
        _exit_prior_process_revalidation(current, historical)
    _need(current.get("pid") == receipt_pid, "SUCCESSOR_EXIT_PRIOR_PID")


def _prepare_exit_successor_locked(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path,
    dependency: Path,
) -> str:
    adapter, prior_plan, old_root, prior_unit, root, files, candidate = _exit_successor_inputs(
        raw, reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
        backup_root=backup_root, dependency=dependency,
    )
    initial = _binding_unit(_EXIT_OWNER)
    _need(_unit_file(_EXIT_OWNER.unit_path) == prior_unit
          and initial["ActiveState"] == "active" and initial["SubState"] == "running"
          and initial["NeedDaemonReload"] == "no"
          and initial["FragmentPath"] == str(_EXIT_OWNER.unit_path)
          and int(initial["MainPID"]) > 0, "SUCCESSOR_EXIT_PRIOR_PROCESS")
    pid = int(initial["MainPID"])
    loaded = adapter.loaded(prior_plan, dependency, new=True,
                            expected_restarts=int(initial["NRestarts"]))
    selected_process = prior_plan.get("selected_process")
    if selected_process is None:
        _need(int(str(loaded["pid"])) == pid, "SUCCESSOR_EXIT_PRIOR_PID")
    else:
        _exit_prior_process_revalidation(loaded, selected_process)
    plan = _successor_request(raw)
    _need("preinitial_market_observation_sha256" in plan,
          "SUCCESSOR_EXIT_PREINITIAL_REQUIRED")
    _stage_sealed_successor_files(root, files)
    history = _load_exit_successor_history(reviewed_main, git_bytes, state_root)
    history.verify_exit_preinitial_market(
        sys.modules[__name__], plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        state_root=state_root, backup_root=backup_root, source_check=source_check,
        candidate_root=root, candidate_dependency=dependency,
    )
    adapter.import_parity(prior_plan, old_root, dependency, successor_root=root)
    source_check()
    _need(_binding_unit(_EXIT_OWNER) == initial
          and _unit_file(_EXIT_OWNER.unit_path) == prior_unit,
          "SUCCESSOR_EXIT_PRIOR_DRIFT")
    _need(adapter.loaded(prior_plan, dependency, new=True,
                         expected_restarts=int(initial["NRestarts"])) == loaded,
          "SUCCESSOR_EXIT_LOADED_DRIFT")
    _sealed_successor_files(root, files)
    return _persist_successor_preparation(
        state_root, raw, manifest=files["COMPONENT_MANIFEST.json"],
        candidate_unit=candidate, prior_pid=pid,
    )


def prepare_sealed_successor(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, lock_path: Path,
    backup_root: Path | None = None,
) -> str:
    """Seal and import-probe a successor without changing any live binding."""
    from component_release_host import _protected

    plan = _successor_request(raw)
    _need(os.geteuid() == 0, "SUCCESSOR_ROOT_ACTOR")
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source_check()
        _need(_reviewed_request_bytes(reviewed_main, dep.digest(raw), git_bytes) == raw,
              "SUCCESSOR_REQUEST_DRIFT")
        dependency = _verify_binding_dependency(state_root, plan["dependency_digest"])
        if plan["component"] == "ENTRY_OBSERVER":
            _need(backup_root is not None, "SUCCESSOR_OBSERVER_BACKUP_ROOT")
            assert backup_root is not None
            adapter = _load_observer_dependency(reviewed_main, git_bytes, state_root)
            prepare = (adapter.prepare_running_locked
                       if plan.get("observer_successor_mode") == "RUNNING"
                       else adapter.prepare_recovery_locked)
            return str(prepare(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root, backup_root=backup_root,
                dependency=dependency,
            ))
        if plan["component"] == "EXIT":
            _need(backup_root is not None, "SUCCESSOR_EXIT_BACKUP_ROOT")
            assert backup_root is not None
            return _prepare_exit_successor_locked(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root, backup_root=backup_root,
                dependency=dependency,
            )
        if plan["component"] == "PRIVATE_RUNTIME":
            _need(backup_root is not None, "SUCCESSOR_PRIVATE_BACKUP_ROOT")
            assert backup_root is not None
            return _prepare_private_successor_locked(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
                state_root=state_root, backup_root=backup_root, dependency=dependency,
            )
        if plan["component"] == "GATEWAY":
            _need(backup_root is not None, "SUCCESSOR_GATEWAY_BACKUP_ROOT")
            assert backup_root is not None
            adapter = _load_gateway_dependency(reviewed_main, git_bytes, state_root)
            return str(adapter.prepare_successor_locked(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
                state_root=state_root, backup_root=backup_root, dependency=dependency,
            ))
        if plan["component"] == "MARKET_SOURCE":
            _need(backup_root is not None, "SUCCESSOR_NATIVE_BACKUP_ROOT")
            assert backup_root is not None
            return _prepare_native_successor_locked(
                raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=source_check, state_root=state_root, backup_root=backup_root,
                dependency=dependency,
            )
        old_owner = _OWNERS[plan["component"]]
        old_root = _COMPONENTS / old_owner.root_name / "releases" / plan["baseline_commit"]
        _protected(old_root, directory=True)
        old_manifest_path = old_root / "COMPONENT_MANIFEST.json"
        _protected(old_manifest_path)
        prior_manifest = old_manifest_path.read_bytes()
        prior_unit = _unit_file(old_owner.unit_path)
        owner, root, files, candidate_unit = sealed_successor_plan(
            raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
            prior_manifest=prior_manifest, prior_unit=prior_unit, dependency=dependency,
        )
        prior_owner, prior_root, prior_files, expected_unit = _ordinary_successor_predecessor(
            plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
            prior_manifest=prior_manifest, dependency=dependency,
        )
        _need(prior_root == old_root and expected_unit == prior_unit,
              "SUCCESSOR_PREDECESSOR_DRIFT")
        _sealed_successor_files(old_root, prior_files)
        if _file_successor_plan(plan):
            _need(backup_root is not None, "SUCCESSOR_ORDINARY_BACKUP_ROOT")
            assert backup_root is not None
            _ordinary_successor_prior_acceptance(
                plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
                state_root=state_root, backup_root=backup_root,
                prior_manifest=prior_manifest, prior_unit=prior_unit,
            )
            template = git_bytes("show", reviewed_main + ":" + old_owner.prior_fixture)
            _need(_unit_bytes(old_owner, template) == prior_unit, "SUCCESSOR_PRIOR_UNIT")
        initial = _binding_unit(old_owner)
        pid = int(initial["MainPID"])
        _need(pid > 0 and initial["ActiveState"] == "active"
              and initial["SubState"] == "running" and initial["NeedDaemonReload"] == "no"
              and initial["NRestarts"] == "0"
              and initial["FragmentPath"] == str(old_owner.unit_path),
              "SUCCESSOR_PRIOR_PROCESS")
        proc = Path("/proc") / str(pid)
        _need(_loaded_entry_matches((proc / "cmdline").read_bytes(),
                                    old_root / old_owner.script_name, old_owner.argv)
              and (proc / "cwd").resolve() == old_root, "SUCCESSOR_PRIOR_LOADED")
        dep.verify_loaded(dependency, pid)
        connector = (_entry_successor_health(prior_owner, old_root, dependency, pid)
                     if old_owner.component in _TRADING_ENTRY_OWNERS else None)
        if old_owner.component in _RESEARCH_OWNERS:
            _research_idle_sample(old_owner, pid, plan["research_idle_digest"])
        _stage_sealed_successor_files(root, files)
        _binding_import(prior_owner, dependency / dep._LAUNCHER,
                        old_root / prior_owner.script_name, dependency)
        _binding_import(owner, dependency / dep._LAUNCHER, root / owner.script_name, dependency)
        source_check()
        _need(_binding_unit(old_owner) == initial
              and _unit_file(old_owner.unit_path) == prior_unit,
              "SUCCESSOR_PRIOR_DRIFT")
        dep.verify_loaded(dependency, pid)
        if connector is not None:
            _entry_successor_health(prior_owner, old_root, dependency, pid,
                                    expected_connector=connector)
        if old_owner.component in _RESEARCH_OWNERS:
            _research_idle_sample(old_owner, pid, plan["research_idle_digest"])
        return _persist_successor_preparation(
            state_root, raw, manifest=files["COMPONENT_MANIFEST.json"],
            candidate_unit=candidate_unit, prior_pid=pid,
        )
    finally:
        os.close(fd)



def _sealed_successor_files(root: Path, files: dict[str, bytes]) -> None:
    from component_release_host import _protected

    _protected(root, directory=True)
    gid = grp.getgrnam("cripta").gr_gid
    paths = {root / name: data for name, data in files.items()}
    directories = {parent for path in paths for parent in path.parents
                   if parent != root and parent.is_relative_to(root)}
    _need(set(root.rglob("*")) == set(paths) | directories, "SUCCESSOR_ARTIFACT_SET")
    for directory in directories | {root}:
        info = _protected(directory, directory=True)
        _need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o750,
              "SUCCESSOR_DIRECTORY_MODE")
    for path, data in paths.items():
        info = _protected(path)
        _need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o440
              and path.read_bytes() == data, "SUCCESSOR_ARTIFACT_DRIFT")


def _successor_observation(
    row: dict[str, Any], *, release: str, expected_units: set[str],
    started: float, previous: int, new: bool,
) -> int:
    stamp = row.get("file_mtime_ms")
    evidence = row.get("evidence")
    _need(type(stamp) is int and stamp >= int(started * 1000) - 1000
          and stamp >= previous and 0 <= time.time() - stamp / 1000 <= 25
          and isinstance(evidence, dict) and evidence.get("status") == "OBSERVE_ONLY"
          and evidence.get("release") == row.get("release") == release,
          "SUCCESSOR_OBSERVATION_IDENTITY")
    units = evidence.get("units")
    _need(isinstance(units, dict) and set(units) == expected_units
          and all(isinstance(u, dict) and u.get("dispatch") is False
                  for u in units.values()), "SUCCESSOR_OBSERVATION_DISPATCH")
    technical = evidence.get("sub_ws_technical")
    _need(isinstance(technical, dict)
          and technical.get("state") in ("BLOCKED", "NO_LATCH", "RECOVERED")
          and all(technical.get(k, False) is False for k in (
              "exchange_mutation", "gate_change", "owner_arm_change",
          )), "SUCCESSOR_OBSERVATION_SCOPE")
    if new:
        liveness = evidence.get("sub_ws_liveness")
        _need(evidence.get("technical_heartbeat_max_age_seconds") == 60
              and isinstance(liveness, dict) and liveness.get("max_age_seconds") == 60
              and liveness.get("activation_authority") is False,
              "SUCCESSOR_OBSERVATION_CONTRACT")
    return int(stamp)


def _switch_prepared_successor(
    *, record: Callable[..., None], verify_admission: Callable[[], None],
    stop: Callable[[], None], verify_stopped: Callable[[], None],
    schema: Callable[[str], str] | None, select: Callable[[bool], None],
    reload: Callable[[], None], start: Callable[[], None],
    accept: Callable[[bool], dict[str, Any]], reconcile: Callable[[], None],
    strict_systemd: bool = False,
) -> str:
    """Switch one sealed owner and an optional reviewed schema delta, under one lock.

    The caller owns the immutable backup and journal. Unknown SQL outcome or
    unavailable journal is not a rollback permit. Reconcile physical unit/job
    state before rolling back a known transition. Never replay a request.
    """
    verify_admission()
    if schema is not None:
        schema("check_prior")
    stop_attempted = False
    stop_proven = False
    start_attempted = False
    start_returned = False
    schema_mutation_attempted = False
    schema_committed = False
    binding_attempted = False
    try:
        record("SUCCESSOR_STOP_INTENT")
        stop_attempted = True
        stop()
        verify_stopped()
        stop_proven = True
        if schema is not None:
            schema_mutation_attempted = True
            schema("apply")
            schema_committed = True
            schema("check_target")
        record("SUCCESSOR_BINDING_INTENT")
        binding_attempted = True
        select(True)
        record("SUCCESSOR_RELOAD_INTENT")
        reload()
        record("SUCCESSOR_START_INTENT")
        start_attempted = True
        start()
        start_returned = True
        evidence = accept(True)
        if schema is None and evidence.get("runtime_behavior_verified") is True:
            record("COMPONENT_RUNTIME_ACCEPTED", evidence=evidence)
            return "COMPONENT_RUNTIME_ACCEPTED"
        # Liveness/loaded identity is NOT the account recovery acceptance.
        record("SUCCESSOR_SELECTED_BEHAVIOR_PENDING", evidence=evidence,
               runtime_behavior_verified=False)
        return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    except _BindJournalUnavailable:
        raise
    except Exception as exc:
        record("SUCCESSOR_FORWARD_FAILED", reason=type(exc).__name__)
        if not stop_attempted:
            raise
        # A lost systemd response is not rollback authority. The schema-bearing
        # owner must reconcile the original transition before another command.
        if (schema is not None or strict_systemd) and (
            not stop_proven or (start_attempted and not start_returned)
        ):
            reason = "STOP_OUTCOME_UNKNOWN" if not stop_proven else "START_OUTCOME_UNKNOWN"
            record("SUCCESSOR_RECONCILIATION_REQUIRED", reason=reason)
            raise RuntimeError("SUCCESSOR_RECONCILIATION_REQUIRED") from exc
        if schema_mutation_attempted and not schema_committed:
            record("SUCCESSOR_RECONCILIATION_REQUIRED", reason="SCHEMA_OUTCOME_UNKNOWN")
            raise RuntimeError("SUCCESSOR_RECONCILIATION_REQUIRED") from exc
        # This callback proves no pending manager job and exact known unit bytes.
        reconcile()
        if schema is not None:
            schema("check_target" if schema_committed else "check_prior")
        record("SUCCESSOR_ROLLBACK_STOP_INTENT")
        stop()
        verify_stopped()
        if binding_attempted:
            record("SUCCESSOR_ROLLBACK_BINDING_INTENT")
            select(False)
        if schema_committed:
            assert schema is not None
            schema("reverse")
            schema("check_prior")
        record("SUCCESSOR_ROLLBACK_RELOAD_INTENT")
        reload()
        record("SUCCESSOR_ROLLBACK_START_INTENT")
        start()
        evidence = accept(False)
        if schema is None and evidence.get("runtime_behavior_verified") is not True:
            record("SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING", evidence=evidence)
            raise RuntimeError("SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING") from exc
        record("SUCCESSOR_ROLLBACK_VERIFIED", evidence=evidence)
        raise RuntimeError("SUCCESSOR_ROLLED_BACK") from exc


def _successor_writer_state(
    unit_fields: dict[str, str], *, journal: Path, uid: int, gid: int,
) -> bytes:
    """Verify the existing writer's own namespace contract, not controller -w.

    The controller intentionally has a read-only view of this runtime state.
    Do not grant it write access merely to perform an admission check.
    """
    directory = journal.parent
    _need(unit_fields == {
        "User": "cripta", "Group": "cripta", "ProtectSystem": "strict",
        "ReadWritePaths": str(directory),
    }, "SUCCESSOR_STATE_WRITER_SCOPE")
    info = directory.lstat()
    _need(directory.resolve() == directory and stat.S_ISDIR(info.st_mode)
          and info.st_uid == uid and info.st_gid == gid
          and stat.S_IMODE(info.st_mode) == 0o750, "SUCCESSOR_STATE_DIRECTORY")
    fd = os.open(journal, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        _need(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_gid == gid
              and info.st_nlink == 1 and not info.st_mode & 0o022
              and 0 < info.st_size <= 4096, "SUCCESSOR_STATE_JOURNAL")
        data = stream.read(4097)
    _need(len(data) == info.st_size and isinstance(json.loads(data), dict),
          "SUCCESSOR_STATE_JOURNAL")
    return data


def _successor_pre_mutation_retry(
    events: list[dict[str, Any]], *, request_sha: str, prepare_sha: str,
    manifest_sha: str, prior_pid: int, backup: Path, check_sha: str,
    reviewed_main: str, git_bytes: Callable[..., bytes],
) -> bool:
    """One reviewed repair of the legacy client failure before ANY mutation.

    Only the old three-record format with no typed denial and return code 1
    is eligible. A typed denial, guard rejection, extra phase, unknown SQL
    outcome or any stop intent stays fenced. The old journal is retained.
    """
    if [event.get("phase") for event in events] != [
        "SUCCESSOR_ADMISSION", "SCHEMA_READ_INTENT", "SCHEMA_READ_FAILED",
    ]:
        return False
    admission, intent, failure = events
    previous = admission.get("reviewed_main")
    _need(isinstance(previous, str) and re.fullmatch(r"[a-f0-9]{40}", previous) is not None
          and previous != reviewed_main
          and admission == {
              "phase": "SUCCESSOR_ADMISSION", "reviewed_main": previous,
              "request_sha256": request_sha, "prepare_request_sha256": prepare_sha,
              "manifest_sha256": manifest_sha, "prior_pid": prior_pid, "backup": str(backup),
          }
          and intent == {"phase": "SCHEMA_READ_INTENT", "at": intent.get("at"),
                         "actor": "postgres", "operation": "check_prior",
                         "sql_sha256": check_sha}
          and failure == {"phase": "SCHEMA_READ_FAILED", "at": failure.get("at"),
                          "operation": "check_prior", "sql_sha256": check_sha,
                          "returncode": 1}
          and isinstance(intent.get("at"), str) and isinstance(failure.get("at"), str),
          "SUCCESSOR_PRE_MUTATION_RETRY_EVIDENCE")
    git_bytes("merge-base", "--is-ancestor", previous, reviewed_main)
    module = ":operations/infrastructure/component_dependency_prepare.py"
    _need(git_bytes("show", previous + module) != git_bytes("show", reviewed_main + module),
          "SUCCESSOR_RETRY_WITHOUT_REPAIR")
    return True


def _ws_migration_capability_evidence() -> dict[str, Any]:
    """Read actual process authority, never infer it from root or unit bounds."""
    try:
        status = dict(
            line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
            if ":" in line
        )
        caps = {key: int(status[key].strip(), 16) for key in ("CapEff", "CapPrm", "CapBnd")}
        evidence: dict[str, Any] = {
            "controller_euid": os.geteuid(),
            "no_new_privs": int(status["NoNewPrivs"].strip()),
            "seccomp": int(status["Seccomp"].strip()),
        }
        for name, bit in (("setgid", 6), ("setuid", 7)):
            for key, suffix in (("CapEff", ""), ("CapPrm", "_permitted"),
                                ("CapBnd", "_bounding")):
                evidence["cap_" + name + suffix] = bool(caps[key] & (1 << bit))
    except (OSError, KeyError, ValueError) as exc:
        raise RuntimeError("SUCCESSOR_ACTOR_STATUS_UNVERIFIED") from exc
    return evidence


def _ws_migration_capabilities_proven(evidence: dict[str, Any]) -> bool:
    return evidence["controller_euid"] == 0 and all(
        evidence.get("cap_" + name + suffix) is True
        for name in ("setuid", "setgid")
        for suffix in ("", "_permitted", "_bounding")
    )


def _require_ws_migration_capabilities() -> None:
    evidence = _ws_migration_capability_evidence()
    if not _ws_migration_capabilities_proven(evidence):
        print("SUCCESSOR_MIGRATION_ACTOR_PREFLIGHT=" + dep.canonical({
            **evidence, "result": "CONTROLLER_ACTOR_CAPABILITY_MISSING",
            "sql_executed": False, "activation_authority": False,
        }).decode("ascii"), flush=True)
        raise RuntimeError("CONTROLLER_ACTOR_CAPABILITY_MISSING")


def _ws_actor_identity_diagnostic() -> dict[str, Any]:
    """Diagnose identity only, within the controller's actual sandbox.

    Never execute psql with SQL, open a database connection, retry a denied
    schema program, change policy, or use a different actor/transport.
    """
    evidence = _ws_migration_capability_evidence()
    if not _ws_migration_capabilities_proven(evidence):
        return {**evidence, "result": "CONTROLLER_ACTOR_CAPABILITY_MISSING"}
    expected = str(pwd.getpwnam("postgres").pw_uid).encode("ascii")
    # This is an independent identity query, not a replay of the rejected SQL.
    try:
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", "postgres", "--", "/usr/bin/id", "-u"],
            stdin=subprocess.DEVNULL, capture_output=True, check=False, timeout=10,
            cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                          "PGCONNECT_TIMEOUT": "5"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {**evidence, "result": "IDENTITY_PROBE_FAILED",
                "exception": type(exc).__name__,
                "errno": getattr(exc, "errno", None)}
    evidence["returncode"] = result.returncode
    if result.returncode == 0:
        return {**evidence, "result": (
            "POSTGRES_UID_PROVEN" if result.stdout.strip() == expected
            else "POSTGRES_UID_MISMATCH"
        )}
    error = (result.stderr or b"").decode("utf-8", errors="replace").lower()
    for needle, reason in (
        ("cannot set groups", "RUNUSER_SETGROUPS_FAILED"),
        ("cannot set group id", "RUNUSER_SETGID_FAILED"),
        ("cannot set user id", "RUNUSER_SETUID_FAILED"),
        ("cannot set uid", "RUNUSER_SETUID_FAILED"),
        ("cannot set gid", "RUNUSER_SETGID_FAILED"),
        ("cannot open session", "RUNUSER_PAM_SESSION_FAILED"),
        ("failed to execute", "RUNUSER_EXEC_FAILED"),
        ("authentication failure", "RUNUSER_PAM_AUTH_FAILED"),
        ("permission denied", "RUNUSER_PERMISSION_DENIED"),
        ("operation not permitted", "RUNUSER_OPERATION_NOT_PERMITTED"),
    ):
        if needle in error:
            return {**evidence, "result": reason}
    return {**evidence, "result": "RUNUSER_FAILURE_UNCLASSIFIED"}


def _ws_denied_identity_diagnostic_allowed(
    events: list[dict[str, Any]], *, request_sha: str, prepare_sha: str,
    manifest_sha: str, prior_pid: int, backup: Path, retry_of: str | None,
    check_sha: str,
) -> bool:
    if retry_of is None or [event.get("phase") for event in events] != [
        "SUCCESSOR_ADMISSION", "SCHEMA_READ_INTENT", "SCHEMA_READ_FAILED",
    ]:
        return False
    admission, intent, failure = events
    return (
        admission.get("request_sha256") == request_sha
        and admission.get("prepare_request_sha256") == prepare_sha
        and admission.get("manifest_sha256") == manifest_sha
        and admission.get("prior_pid") == prior_pid
        and admission.get("backup") == str(backup)
        and admission.get("prior_read_failure_journal_sha256") == retry_of
        and intent.get("actor") == "postgres"
        and intent.get("operation") == failure.get("operation") == "check_prior"
        and intent.get("sql_sha256") == failure.get("sql_sha256") == check_sha
        and failure.get("returncode") == 1
        and failure.get("reason") == "SCHEMA_ACTOR_OR_POLICY_DENIED"
    )


# Owner-approved, exact historical pre-mutation denial reconciliation.
# Issue #511 decision 2026-12-09, installed management receipt independently
# verified after the V4 promotion. This is NOT an arbitrary denial override.
_WS_ACTOR_REPAIR = {
    "denial_sha256": "784aa755c013928971187656f4790948bf060f4b3a776cbcc60ca803b7cb45a9",
    "first_failure_sha256": "4b502d81345a56bb5f3ecadd7de256490acb8e153e221bcbdda3adc9eb854541",
    "request_sha256": "97f4c6a3ca4179114d94b7ee62aca9c0283abc63465b006a392ad73059f2b58f",
    "management_commit": "4998d7d151361c320210766f620eb7204a25684b",
    "management_seal": "53ee305e3113a84acf83baaba5c6b9c56ae0af682aac73840d84c7055da8ad64",
    "unit_sha256": "6bb1385e2f73c432099d1720c1a50f6e577d4dd3a5326bf45447e20d06bf1646",
    "recovery_journal_sha256": "90766af813fde315d9c5ee16a7b439edec5c3f3b8e8aa0cd46b87b9d1b4b783c",
}
_WS_MANAGEMENT_MARKER = Path("/var/lib/cripta/release/MANAGEMENT_CONTROLLER_DEPLOY.json")
_WS_MANAGEMENT_UNIT = Path("/etc/systemd/system/cripta-release-controller.service")


def _ws_actor_repair_receipt(
    denied: bytes, diagnostic: dict[str, Any], marker: dict[str, Any],
) -> dict[str, str]:
    proof = _WS_ACTOR_REPAIR
    _need(dep.digest(denied) == proof["denial_sha256"], "SUCCESSOR_REPAIR_DENIAL_IDENTITY")
    _need(diagnostic == {
        "activation_authority": False, "cap_setgid": True, "cap_setuid": False,
        "controller_euid": 0, "denial_sha256": proof["denial_sha256"],
        "no_new_privs": 1, "result": "CONTROLLER_ACTOR_CAPABILITY_MISSING",
        "reviewed_main": "eb047103eebbf0e387976b6a3c987b483ef08b56",
        "seccomp": 2, "sql_executed": False,
    }, "SUCCESSOR_REPAIR_DIAGNOSTIC_IDENTITY")
    body = {k: v for k, v in marker.items() if k != "seal_sha256"}
    _need(marker.get("schema_version") == 2
          and marker.get("seal_sha256") == proof["management_seal"] == dep.digest(
              dep.canonical(body)
          )
          and marker.get("management_controller_commit") == proof["management_commit"]
          and marker.get("sealing", {}).get("result") == "PASS"
          and marker.get("effective_systemd", {}).get("AmbientCapabilities") == ["cap_setuid"]
          and marker.get("effective_systemd", {}).get("NoNewPrivileges") == "yes",
          "SUCCESSOR_REPAIR_MANAGEMENT_ATTESTATION")
    return dict(proof)


def _ws_actor_repair_loaded_unit(
    row: dict[str, str], marker: dict[str, Any], *, pid: int,
) -> None:
    protected = {
        "User": "root", "Group": "root", "ProtectSystem": "strict",
        "NoNewPrivileges": "yes", "PrivateDevices": "yes", "PrivateTmp": "yes",
        "ProtectHome": "yes", "ProtectKernelTunables": "yes", "ProtectKernelModules": "yes",
        "ProtectControlGroups": "yes", "RestrictSUIDSGID": "yes", "LockPersonality": "yes",
        "AmbientCapabilities": "cap_setuid", "NeedDaemonReload": "no",
        "FragmentPath": str(_WS_MANAGEMENT_UNIT), "DropInPaths": "",
        "MainPID": str(pid), "ActiveState": "activating",
    }
    _need(all(row.get(k) == v for k, v in protected.items()),
          "SUCCESSOR_REPAIR_LOADED_MANAGEMENT_UNIT")
    effective = marker["effective_systemd"]
    rw = [v[1:] if v == "-/srv/cripta/components" else v
          for v in row.get("ReadWritePaths", "").split()]
    _need(sorted(rw) == effective["ReadWritePaths"]
          and sorted(row.get("RestrictAddressFamilies", "").split())
              == effective["RestrictAddressFamilies"],
          "SUCCESSOR_REPAIR_LOADED_SANDBOX_DRIFT")


def _ws_actor_repair_evidence(
    denied: bytes, *, state_root: Path, reviewed_main: str,
    git_bytes: Callable[..., bytes], ctl: Callable[..., str],
) -> dict[str, str]:
    from component_release_host import _protected

    diagnostic = state_root / ("successor-actor-diagnostic-" + dep.digest(denied) + ".json")
    _protected(diagnostic)
    info = _protected(_WS_MANAGEMENT_MARKER)
    _need(stat.S_IMODE(info.st_mode) == 0o640, "SUCCESSOR_REPAIR_MARKER_MODE")
    marker = json.loads(_WS_MANAGEMENT_MARKER.read_bytes())
    proof = _ws_actor_repair_receipt(denied, json.loads(diagnostic.read_bytes()), marker)
    commit = proof["management_commit"]
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    _need(git_bytes("rev-parse", commit + "^{tree}").decode().strip()
          == marker["source_tree"], "SUCCESSOR_REPAIR_MANAGEMENT_TREE")
    installed = Path("/usr/local/libexec/cripta-release-controller")
    closure = {
        "operations/infrastructure/cripta-release-controller":
            (installed / "cripta-release-controller", 0o755),
        "operations/infrastructure/release_controller_gate.py":
            (installed / "release_controller_gate.py", 0o644),
        "operations/infrastructure/release_controller_github.py":
            (installed / "release_controller_github.py", 0o644),
        "operations/systemd/cripta-release-controller.service": (_WS_MANAGEMENT_UNIT, 0o644),
    }
    _need(set(marker["objects"]) == set(closure), "SUCCESSOR_REPAIR_CLOSURE_SET")
    for source, (path, mode) in closure.items():
        info = _protected(path)
        raw = path.read_bytes()
        meta = marker["objects"][source]
        _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == mode
              and meta["installed_path"] == str(path)
              and meta["source_commit"] == commit
              and meta["installed_sha256"] == dep.digest(raw)
              and raw == git_bytes("show", commit + ":" + source),
              "SUCCESSOR_REPAIR_CLOSURE_DRIFT")
        if path == _WS_MANAGEMENT_UNIT:
            _need(dep.digest(raw) == proof["unit_sha256"], "SUCCESSOR_REPAIR_UNIT_IDENTITY")
    fields = (
        "User", "Group", "ProtectSystem", "NoNewPrivileges", "PrivateDevices",
        "PrivateTmp", "ProtectHome", "ProtectKernelTunables", "ProtectKernelModules",
        "ProtectControlGroups", "RestrictSUIDSGID", "LockPersonality", "AmbientCapabilities",
        "NeedDaemonReload", "FragmentPath", "DropInPaths", "MainPID", "ActiveState",
        "ReadWritePaths", "RestrictAddressFamilies",
    )
    row = dict(line.split("=", 1) for line in ctl(
        "show", "cripta-release-controller.service", *["--property=" + k for k in fields],
    ).splitlines() if "=" in line)
    _ws_actor_repair_loaded_unit(row, marker, pid=os.getpid())
    return proof




_EXIT_WINDOW_STEPS = (
    "STOP_INTENT", "STOP_COMMAND_INTENT", "STOP_PROVEN", "BINDING_INTENT",
    "RELOAD_INTENT", "START_INTENT", "START_PROVEN",
)


def _exit_window_prefix(new: bool) -> str:
    return "SUCCESSOR_" if new else "SUCCESSOR_ROLLBACK_"


def _exit_window(
    rows: list[dict[str, Any]], *, new: bool, prior: bytes, candidate: bytes,
) -> tuple[dict[str, Any], list[str]]:
    """Exact durable transition prefix; a recorded command is never reissued."""
    prefix = _exit_window_prefix(new)
    _need(bool(rows) and rows[0]["phase"] == prefix + "STOP_INTENT",
          "SUCCESSOR_EXIT_WINDOW")
    snapshot = rows[0].get("snapshot")
    _need(isinstance(snapshot, dict) and set(snapshot) == {"process", "binding_sha256"}
          and snapshot["binding_sha256"] in (dep.digest(prior), dep.digest(candidate)),
          "SUCCESSOR_EXIT_SNAPSHOT")
    process = snapshot["process"]
    _need((process is None and not new) or (
        isinstance(process, dict) and type(process.get("pid")) is int and process["pid"] > 0
        and snapshot["binding_sha256"] == dep.digest(prior if new else candidate)
    ), "SUCCESSOR_EXIT_SNAPSHOT_PROCESS")
    expected = [prefix + step for step in _EXIT_WINDOW_STEPS
                if step != "STOP_COMMAND_INTENT" or process is not None]
    phases = [row["phase"] for row in rows]
    _need(phases[:len(expected)] == expected[:len(phases)], "SUCCESSOR_EXIT_WINDOW_ORDER")
    tail = phases[len(expected):]
    pending = ("SUCCESSOR_SELECTED_BEHAVIOR_PENDING" if new
               else "SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING")
    terminal = "COMPONENT_RUNTIME_ACCEPTED" if new else "SUCCESSOR_ROLLBACK_VERIFIED"
    _need(not tail or (all(p == pending for p in tail[:-1])
                       and tail[-1] in (pending, terminal)), "SUCCESSOR_EXIT_WINDOW_TAIL")
    if prefix + "START_PROVEN" in phases:
        identity = rows[phases.index(prefix + "START_PROVEN")].get("process")
        _need(isinstance(identity, dict) and type(identity.get("pid")) is int
              and identity["pid"] > 0 and identity != process, "SUCCESSOR_EXIT_START_PROOF")
        _need(all(row.get("evidence", {}).get("process") == identity
                  for row in rows[len(expected):]), "SUCCESSOR_EXIT_EVIDENCE_DRIFT")
    return snapshot, phases


def _exit_window_binding(
    rows: list[dict[str, Any]], *, new: bool, prior: bytes, candidate: bytes, disk: bytes,
) -> None:
    snapshot, phases = _exit_window(rows, new=new, prior=prior, candidate=candidate)
    prefix = _exit_window_prefix(new)
    chosen = candidate if new else prior
    allowed = {snapshot["binding_sha256"]}
    if prefix + "BINDING_INTENT" in phases:
        allowed.add(dep.digest(chosen))
    if prefix + "RELOAD_INTENT" in phases:
        allowed = {dep.digest(chosen)}
    _need(disk in (prior, candidate) and dep.digest(disk) in allowed,
          "SUCCESSOR_EXIT_WINDOW_BINDING")


def _exit_continue_window(
    rows: list[dict[str, Any]], *, new: bool, prior: bytes, candidate: bytes,
    guard: Callable[[], None], disk: Callable[[], bytes],
    running: Callable[[bool], dict[str, Any]], stopped: Callable[[], None],
    stop: Callable[[], None], switch: Callable[[bytes, bytes], None],
    reload_needed: Callable[[], bool], reload: Callable[[], None],
    manager: Callable[[bool], None], start: Callable[[], None],
    record: Callable[..., None],
) -> dict[str, Any]:
    snapshot, phases = _exit_window(rows, new=new, prior=prior, candidate=candidate)
    prefix = _exit_window_prefix(new)
    selected = candidate if new else prior
    guard()
    _exit_window_binding(rows, new=new, prior=prior, candidate=candidate, disk=disk())
    if prefix + "START_INTENT" not in phases:
        if snapshot["process"] is not None and prefix + "STOP_COMMAND_INTENT" not in phases:
            _need(running(not new) == snapshot["process"], "SUCCESSOR_EXIT_STOP_PROCESS_DRIFT")
            manager(not new)
            record(prefix + "STOP_COMMAND_INTENT")
            stop()
        stopped()
        if prefix + "STOP_PROVEN" not in phases:
            record(prefix + "STOP_PROVEN")
        if prefix + "BINDING_INTENT" not in phases:
            record(prefix + "BINDING_INTENT")
        stopped()
        before = disk()
        _need(before in (prior, candidate) and (
            prefix + "RELOAD_INTENT" not in phases or before == selected
        ) and dep.digest(before) in (snapshot["binding_sha256"], dep.digest(selected)),
              "SUCCESSOR_EXIT_WINDOW_BINDING")
        if before != selected:
            switch(before, selected)
        _need(disk() == selected, "SUCCESSOR_EXIT_WINDOW_BINDING")
        if prefix + "RELOAD_INTENT" not in phases:
            record(prefix + "RELOAD_INTENT")
        stopped()
        if reload_needed():
            reload()
        stopped()
        manager(new)
        record(prefix + "START_INTENT")
        stopped()
        manager(new)
        start()
    # START_INTENT without readback is reconciled only by the selected live
    # process. If it is absent or unknown, no repeat of START is permitted.
    guard()
    manager(new)
    identity = running(new)
    _need(identity != snapshot["process"], "SUCCESSOR_EXIT_START_PROCESS_DRIFT")
    if prefix + "START_PROVEN" in phases:
        _need(rows[phases.index(prefix + "START_PROVEN")]["process"] == identity,
              "SUCCESSOR_EXIT_START_PROCESS_DRIFT")
    else:
        record(prefix + "START_PROVEN", process=identity)
    return identity


def _exit_recovery_route(
    events: list[dict[str, Any]], *, prior: bytes, candidate: bytes,
    prior_identity: dict[str, Any],
) -> tuple[bool, list[dict[str, Any]], dict[str, Any]]:
    """A rollback snapshot belongs to exactly one proved forward prefix."""
    _need(bool(events) and events[0]["phase"] == "SUCCESSOR_ADMISSION",
          "SUCCESSOR_EXIT_WINDOW_ADMISSION")
    initial = {"process": prior_identity, "binding_sha256": dep.digest(prior)}
    failures = [i for i, row in enumerate(events) if row["phase"] == "SUCCESSOR_FORWARD_FAILED"]
    _need(len(failures) <= 1, "SUCCESSOR_EXIT_WINDOW_FAILURE")
    cut = failures[0] if failures else len(events)
    forward = events[1:cut]
    if forward:
        snapshot, phases = _exit_window(forward, new=True, prior=prior, candidate=candidate)
        _need(snapshot == initial, "SUCCESSOR_EXIT_PRIOR_SNAPSHOT")
    else:
        phases = []
    if not failures:
        return True, forward, initial
    failure = events[cut]
    rollback = failure.get("rollback_snapshot")
    _need(isinstance(rollback, dict) and "SUCCESSOR_STOP_PROVEN" in phases
          and "COMPONENT_RUNTIME_ACCEPTED" not in phases, "SUCCESSOR_EXIT_ROLLBACK_HISTORY")
    if "SUCCESSOR_START_INTENT" in phases:
        _need("SUCCESSOR_START_PROVEN" in phases and rollback == {
            "process": forward[phases.index("SUCCESSOR_START_PROVEN")]["process"],
            "binding_sha256": dep.digest(candidate),
        }, "SUCCESSOR_EXIT_ROLLBACK_PROCESS")
    else:
        _need(rollback.get("process") is None, "SUCCESSOR_EXIT_ROLLBACK_PROCESS")
        disk = next((raw for raw in (prior, candidate)
                     if dep.digest(raw) == rollback.get("binding_sha256")), None)
        _need(disk is not None, "SUCCESSOR_EXIT_ROLLBACK_BINDING")
        assert disk is not None
        _exit_window_binding(forward, new=True, prior=prior, candidate=candidate, disk=disk)
    tail = events[cut+1:]
    if tail:
        snapshot, _ = _exit_window(tail, new=False, prior=prior, candidate=candidate)
        _need(snapshot == rollback, "SUCCESSOR_EXIT_ROLLBACK_SNAPSHOT")
    return False, tail, rollback


def _activate_exit_successor_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, *,
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, dependency: Path,
) -> str:
    """Receipt-bound source-only activation on the existing successor actuator."""
    from component_release_host import (
        _ctl, _fresh_backup, _neighbor_unit, _neighbors, _protected, _record, _syncdir, _write,
    )

    adapter, prior_plan, old_root, prior, root, files, candidate = _exit_successor_inputs(
        prepared, reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
        backup_root=backup_root, dependency=dependency,
    )
    owner = _EXIT_OWNER
    manifest = files["COMPONENT_MANIFEST.json"]
    target = {**prior_plan, "source_commit": root.name,
              "source_sha256": json.loads(manifest)["source_sha256"]}
    _sealed_successor_files(root, files)
    receipt_path = state_root / ("successor-" + dep.digest(prepared) + ".json")
    _protected(receipt_path)
    _need(0 < receipt_path.stat().st_size <= 4096, "SUCCESSOR_RECEIPT_BOUNDS")
    receipt = receipt_path.read_bytes()
    receipt_pid = json.loads(receipt)["prior_pid"]
    _verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=manifest, candidate_unit=candidate,
        prior_pid=receipt_pid,
    )
    key = dep.digest(raw)
    journal = state_root / ("exit-successor-" + key + ".jsonl")
    backup = backup_root / ("exit-successor-" + key)
    saved = {"prior.service": prior, "candidate.service": candidate,
             "manifest.json": manifest, "preparation.json": receipt}

    # This exact source-only successor has no release-owned SQL mutation.
    # The historical accepted binding and immutable predecessor are the
    # rollback artifact, not a fresh full-system disaster-recovery dump.
    reference = {
        "mode": "COMPONENT_IMMUTABLE_REFERENCE", "component": "EXIT",
        "prior_commit": old_root.name, "prior_root": str(old_root),
        "prior_manifest_sha256": prior_plan["manifest_sha256"],
        **({
            "prior_successor_request_sha256": prior_plan["selected_request_sha256"],
            "prior_successor_journal_sha256": prior_plan["selected_journal_sha256"],
        } if prior_plan.get("sealed_successor") is True else {
            "prior_payload_sha256": prior_plan["payload_sha256"],
            "prior_archive_sha256": prior_plan["archive_sha256"],
        }),
        "prior_unit_sha256": dep.digest(prior),
        "dependency_digest": dependency.name,
        "dependency_lock_sha256": prior_plan["dependency_lock_sha256"],
        "db_scope": "NONE",
    }

    def local_rollback() -> dict[str, Any]:
        _need(_verify_binding_dependency(state_root, dependency.name) == dependency,
              "SUCCESSOR_EXIT_ROLLBACK_DEPENDENCY")
        _verify_exit_predecessor(
            adapter, prior_plan, old_root, dependency, git_bytes, reviewed_main, state_root,
        )
        return reference

    def neighbors() -> dict[str, Any]:
        return {"trading": _neighbors(_TRADING_SUB, (owner.unit,)),
                "cohort": {unit: _neighbor_unit(unit) for unit in _next_monitor_neighbors(owner)}}

    def reconcile() -> None:
        current = _binding_unit(owner)
        _need(current["ActiveState"] in ("active", "inactive", "failed")
              and _unit_file(owner.unit_path) in (prior, candidate)
              and not any(owner.unit in line.split() for line in
                          _ctl("list-jobs", "--no-legend", "--plain").splitlines()),
              "SUCCESSOR_EXIT_OUTCOME_UNKNOWN")

    def stopped() -> None:
        reconcile()
        current = _binding_unit(owner)
        _need(current["MainPID"] == "0" and current["ActiveState"] == "inactive",
              "SUCCESSOR_EXIT_STOP_UNVERIFIED")

    events: list[dict[str, Any]] = []

    def record(phase: str, **details: object) -> None:
        if phase in ("COMPONENT_RUNTIME_ACCEPTED", "SUCCESSOR_SELECTED_BEHAVIOR_PENDING",
                     "SUCCESSOR_ROLLBACK_VERIFIED", "SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING"):
            selected = old_root if phase.startswith("SUCCESSOR_ROLLBACK") else root
            details.update(source_commit=selected.name, dependency_digest=dependency.name,
                           neighbors_unchanged=True, trading_effect="NONE")
        try:
            _record(journal, phase, **details)
            events.append({"phase": phase, **details})
        except Exception as exc:
            raise _BindJournalUnavailable("SUCCESSOR_EXIT_JOURNAL_UNAVAILABLE") from exc

    def check_neighbors() -> None:
        _need(neighbors() == original_neighbors, "SUCCESSOR_EXIT_NEIGHBOR_DRIFT")

    def accept(new: bool) -> dict[str, Any]:
        expected = candidate if new else prior
        selected = target if new else prior_plan
        initial_identity = adapter.loaded(selected, dependency, new=True)
        evidence = adapter.accept(
            selected, dependency, new=True, started=started,
            check_unit=lambda: _unit_file(owner.unit_path) == expected,
            check_neighbors=check_neighbors,
        )
        identity = adapter.loaded(selected, dependency, new=True)
        _need(identity == initial_identity and evidence["pid"] == identity["pid"]
              and identity["pid"] != receipt_pid, "SUCCESSOR_EXIT_ACCEPTANCE_PID")
        check_neighbors()
        return {**evidence, "process": identity}


    def manager_policy() -> dict[str, str]:
        raw = _ctl("show", owner.unit, "-p", "LoadState", "-p", "UnitFileState", "-p", "Job")
        fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        _need(set(fields) == {"LoadState", "UnitFileState", "Job"}
              and fields["LoadState"] == "loaded" and fields["Job"] in ("", "0")
              and fields["UnitFileState"] in ("enabled", "enabled-runtime", "disabled"),
              "SUCCESSOR_EXIT_MANAGER_POLICY")
        return {"UnitFileState": fields["UnitFileState"]}

    def verify_manager(new: bool) -> None:
        from component_release_host import _unit
        from component_release_runtime import _full_unit_manager_matches

        current = _binding_unit(owner)
        desired = candidate if new else prior
        _need(current["NeedDaemonReload"] == "no"
              and current["FragmentPath"] == str(owner.unit_path)
              and _unit_file(owner.unit_path) == desired
              and _full_unit_manager_matches(_unit(owner.unit), desired),
              "SUCCESSOR_EXIT_MANAGER_DRIFT")

    def run_window(proof: dict[str, Any], snapshot_files: dict[str, bytes], *,
                   fresh_checked: bool = False) -> str:
        nonlocal original_neighbors, started
        original_neighbors = proof["neighbors"]
        prior_identity = proof["prior_identity"]
        rollback_reference = proof["backup"]
        local = rollback_reference == reference
        # Preserve the original contract for an already recorded legacy window.
        _need(local or (isinstance(rollback_reference, dict)
                        and "mode" not in rollback_reference
                        and rollback_reference.get("state") == "verified"),
              "SUCCESSOR_EXIT_ROLLBACK_REFERENCE")

        def verify_rollback() -> None:
            if local:
                local_rollback()
            else:
                _fresh_backup()

        _need(proof["prior_commit"] == old_root.name and prior_identity["pid"] == receipt_pid
              and proof["binding_sha256"] == {
                  name: dep.digest(data) for name, data in saved.items()
              }, "SUCCESSOR_EXIT_CHECKPOINT_IDENTITY")

        def guard() -> None:
            source_check()
            reconcile()
            _need(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == proof["boot_id"]
                  and manager_policy() == proof["manager_policy"], "SUCCESSOR_EXIT_BOOT_DRIFT")
            for name, data in snapshot_files.items():
                info = _protected(backup / name)
                _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600
                      and (backup / name).read_bytes() == data, "SUCCESSOR_EXIT_CHECKPOINT_DRIFT")
            _sealed_successor_files(root, files)
            _verify_exit_predecessor(
                adapter, prior_plan, old_root, dependency, git_bytes, reviewed_main, state_root,
            )
            check_neighbors()

        def running(new: bool) -> dict[str, Any]:
            guard()
            verify_manager(new)
            # Only the exact original running predecessor can retain its
            # historical restart count. A newly selected generation must be 0.
            restarts = int(prior_identity["n_restarts"]) if (
                not new and _binding_unit(owner)["MainPID"] == str(receipt_pid)
            ) else 0
            return adapter.loaded(target if new else prior_plan, dependency, new=True,
                                  expected_restarts=restarts)

        def verify_stopped() -> None:
            guard()
            stopped()
            _need(_binding_unit(owner)["SubState"] == "dead", "SUCCESSOR_EXIT_STOP_UNVERIFIED")

        def finish(new: bool, identity: dict[str, Any]) -> str:
            nonlocal started
            _need(identity["pid"] != receipt_pid, "SUCCESSOR_EXIT_START_PROCESS_DRIFT")
            started = time.time()
            evidence = accept(new)
            _need(evidence["process"] == identity and running(new) == identity,
                  "SUCCESSOR_EXIT_ACCEPTANCE_PID")
            if evidence["runtime_behavior_verified"] is True:
                record("COMPONENT_RUNTIME_ACCEPTED" if new else "SUCCESSOR_ROLLBACK_VERIFIED",
                       evidence=evidence)
                return "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_GENERATION_ROLLED_BACK"
            record("SUCCESSOR_SELECTED_BEHAVIOR_PENDING" if new
                   else "SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING", evidence=evidence,
                   runtime_behavior_verified=False)
            return ("COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED" if new
                    else "SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING")

        def step(new: bool, rows: list[dict[str, Any]], snapshot: dict[str, Any]) -> str:
            if not rows:
                guard()
                record(_exit_window_prefix(new) + "STOP_INTENT", snapshot=snapshot)
                rows = [events[-1]]
            identity = _exit_continue_window(
                rows, new=new, prior=prior, candidate=candidate, guard=guard,
                disk=lambda: _unit_file(owner.unit_path), running=running,
                stopped=verify_stopped, stop=lambda: _ctl("stop", owner.unit),
                switch=lambda before, after: _binding_replace(owner, before, after),
                reload_needed=lambda: _binding_unit(owner)["NeedDaemonReload"] == "yes",
                reload=lambda: _ctl("daemon-reload"), manager=verify_manager,
                start=lambda: _ctl("start", owner.unit), record=record,
            )
            return finish(new, identity)

        new, rows, snapshot = _exit_recovery_route(
            events, prior=prior, candidate=candidate, prior_identity=prior_identity,
        )
        last = events[-1]
        if last["phase"] in ("COMPONENT_RUNTIME_ACCEPTED", "SUCCESSOR_ROLLBACK_VERIFIED"):
            # Historical terminal evidence does not freeze future neighbor
            # generations, but the selected artifact and live identity must match.
            selected = target if new else prior_plan
            reconcile()
            verify_manager(new)
            identity = adapter.loaded(selected, dependency, new=True)
            _need(last.get("source_commit") == selected["source_commit"]
                  and last.get("dependency_digest") == dependency.name
                  and last.get("evidence", {}).get("process") == identity,
                  "SUCCESSOR_EXIT_SELECTED_PROCESS_DRIFT")
            return "COMPONENT_ALREADY_ACCEPTED" if new else "COMPONENT_GENERATION_ROLLED_BACK"

        # Reprove the original scoped rollback before new commands. Legacy
        # windows retain their previous system-backup contract.
        if not fresh_checked and _exit_window_prefix(new) + "START_INTENT" not in [
            row["phase"] for row in rows
        ]:
            verify_rollback()
        try:
            return step(new, rows, snapshot)
        except _BindJournalUnavailable:
            raise
        except Exception as exc:
            if not new:
                raise
            forward = events[1:]
            if not forward:
                raise
            _, phases = _exit_window(forward, new=True, prior=prior, candidate=candidate)
            # A lost STOP/START result is not rollback authorization. A
            # subsequent invocation can reconcile the recorded command by
            # readback, without repeating it.
            if "SUCCESSOR_STOP_PROVEN" not in phases or (
                "SUCCESSOR_START_INTENT" in phases and "SUCCESSOR_START_PROVEN" not in phases
            ):
                raise
            guard()
            disk = _unit_file(owner.unit_path)
            _exit_window_binding(forward, new=True, prior=prior, candidate=candidate, disk=disk)
            process = None
            if "SUCCESSOR_START_PROVEN" in phases:
                process = forward[phases.index("SUCCESSOR_START_PROVEN")]["process"]
                _need(running(True) == process, "SUCCESSOR_EXIT_ROLLBACK_PROCESS")
            else:
                verify_stopped()
            rollback = {"process": process, "binding_sha256": dep.digest(disk)}
            verify_rollback()
            record("SUCCESSOR_FORWARD_FAILED", reason=type(exc).__name__,
                   rollback_snapshot=rollback)
            result = step(False, [], rollback)
            if result == "COMPONENT_GENERATION_ROLLED_BACK":
                raise RuntimeError("SUCCESSOR_ROLLED_BACK") from exc
            raise RuntimeError("SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING") from exc

    if os.path.lexists(journal):
        _protected(journal)
        _protected(backup, directory=True)
        _need(0 < journal.stat().st_size <= 1024 * 1024, "SUCCESSOR_EXIT_JOURNAL_BOUNDS")
        body = journal.read_bytes()
        _need(body.endswith(b"\n"), "SUCCESSOR_EXIT_JOURNAL_INCOMPLETE")
        events = [json.loads(line) for line in body.splitlines()]
        _need(bool(events) and all(isinstance(row, dict) for row in events),
              "SUCCESSOR_EXIT_JOURNAL")
        first, last = events[0], events[-1]
        _need(first.get("phase") == "SUCCESSOR_ADMISSION"
              and first.get("request_sha256") == key and first.get("backup") == str(backup)
              and first.get("prepare_request_sha256") == dep.digest(prepared)
              and first.get("manifest_sha256") == dep.digest(manifest)
              and first.get("prior_pid") == receipt_pid,
              "SUCCESSOR_EXIT_ADMISSION_DRIFT")
        git_bytes("merge-base", "--is-ancestor", first["reviewed_main"], reviewed_main)
        _need(_reviewed_request_bytes(first["reviewed_main"], dep.digest(raw), git_bytes) == raw,
              "SUCCESSOR_EXIT_REQUEST_DRIFT")
        if first.get("exit_early_protocol") == 1:
            checkpoint = backup / "checkpoint.json"
            info = _protected(checkpoint)
            _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600
                  and 0 < info.st_size <= 8 * 1024 * 1024, "SUCCESSOR_EXIT_CHECKPOINT_MODE")
            proof_raw = checkpoint.read_bytes()
            _need(dep.digest(proof_raw) == first.get("checkpoint_sha256"),
                  "SUCCESSOR_EXIT_CHECKPOINT_IDENTITY")
            proof = json.loads(proof_raw)
            snapshot_files = {**saved, "checkpoint.json": proof_raw,
                              "backup.json": dep.canonical(proof["backup"]),
                              "neighbors.json": dep.canonical(proof["neighbors"])}
            for name, data in snapshot_files.items():
                info = _protected(backup / name)
                _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600
                      and (backup / name).read_bytes() == data, "SUCCESSOR_EXIT_CHECKPOINT_DRIFT")
            started = time.time()
            return run_window(proof, snapshot_files)
        phases = [row["phase"] for row in events]
        _need(phases[:5] == ["SUCCESSOR_ADMISSION", "SUCCESSOR_STOP_INTENT",
                            "SUCCESSOR_BINDING_INTENT", "SUCCESSOR_RELOAD_INTENT",
                            "SUCCESSOR_START_INTENT"]
              and all(p == "SUCCESSOR_SELECTED_BEHAVIOR_PENDING" for p in phases[5:-1])
              and phases[-1] in ("SUCCESSOR_SELECTED_BEHAVIOR_PENDING", "COMPONENT_RUNTIME_ACCEPTED"),
              "SUCCESSOR_EXIT_RECONCILIATION_REQUIRED")
        for name, data in saved.items():
            _protected(backup / name)
            _need((backup / name).read_bytes() == data, "SUCCESSOR_EXIT_CHECKPOINT_DRIFT")
        reconcile()
        _need(_unit_file(owner.unit_path) == candidate, "SUCCESSOR_EXIT_SELECTED_DRIFT")
        identity = adapter.loaded(target, dependency, new=True)
        _need(last.get("source_commit") == root.name
              and last.get("dependency_digest") == dependency.name
              and last.get("evidence", {}).get("process") == identity,
              "SUCCESSOR_EXIT_SELECTED_PROCESS_DRIFT")
        if phases[-1] == "COMPONENT_RUNTIME_ACCEPTED":
            return "COMPONENT_ALREADY_ACCEPTED"
        # A pending external-read result can be observed again, never restarted.
        _protected(backup / "neighbors.json")
        original_neighbors = json.loads((backup / "neighbors.json").read_bytes())
        check_neighbors()
        started = time.time()
        source_check()
        evidence = accept(True)
        if evidence["runtime_behavior_verified"] is True:
            record("COMPONENT_RUNTIME_ACCEPTED", evidence=evidence)
            return "COMPONENT_RUNTIME_ACCEPTED"
        record("SUCCESSOR_SELECTED_BEHAVIOR_PENDING", evidence=evidence,
               runtime_behavior_verified=False)
        return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"

    plan = _successor_request(prepared)
    if "preinitial_market_observation_sha256" in plan:
        history = _load_exit_successor_history(reviewed_main, git_bytes, state_root)
        history.verify_exit_preinitial_market(
            sys.modules[__name__], plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
            state_root=state_root, backup_root=backup_root, source_check=source_check,
            candidate_root=root, candidate_dependency=dependency,
        )
    initial = _binding_unit(owner)
    _need(int(initial["MainPID"]) == receipt_pid
          and _unit_file(owner.unit_path) == prior, "SUCCESSOR_EXIT_PRIOR_DRIFT")
    prior_identity = adapter.loaded(prior_plan, dependency, new=True,
                                    expected_restarts=int(initial["NRestarts"]))
    _exit_activation_prior_process(
        prior_identity, prior_plan.get("selected_process"), receipt_pid=receipt_pid,
    )
    adapter.sample(prior_plan, adapter.read_status(), started=time.time() - 30, previous=0)
    adapter.import_parity(prior_plan, old_root, dependency, successor_root=root)
    fresh = local_rollback()
    original_neighbors = neighbors()
    verify_manager(False)
    proof = {
        "prior_identity": prior_identity, "prior_commit": old_root.name,
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "manager_policy": manager_policy(), "neighbors": original_neighbors, "backup": fresh,
        "binding_sha256": {name: dep.digest(data) for name, data in saved.items()},
    }
    proof_raw = dep.canonical(proof)
    snapshot_files = {**saved, "checkpoint.json": proof_raw, "backup.json": dep.canonical(fresh),
                      "neighbors.json": dep.canonical(original_neighbors)}
    backup.mkdir(mode=0o700)
    _syncdir(backup_root)
    for name, data in snapshot_files.items():
        _write(backup / name, data, 0, 0o600)
    _syncdir(backup)
    first = {
        "phase": "SUCCESSOR_ADMISSION", "reviewed_main": reviewed_main,
        "request_sha256": key, "prepare_request_sha256": dep.digest(prepared),
        "manifest_sha256": dep.digest(manifest), "prior_pid": receipt_pid, "backup": str(backup),
        "exit_early_protocol": 1, "checkpoint_sha256": dep.digest(proof_raw),
    }
    _write(journal, dep.canonical(first) + b"\n", 0, 0o600)
    _syncdir(state_root)
    events.append(first)
    started = time.time()
    return run_window(proof, snapshot_files, fresh_checked=True)



def _ws_resume_phases(
    events: list[dict[str, Any]], *, prior_sha: str, apply_sha: str, target_sha: str,
) -> list[str]:
    """Admit only the original forward SQL intent and its ordered physical prefix."""
    _need(len(events) >= 5 and events[0].get("phase") == "SUCCESSOR_ADMISSION"
          and events[0].get("ws_resume_protocol") == 1, "WS_RESUME_ADMISSION")
    prefix = (
        ("SCHEMA_READ_INTENT", "check_prior", prior_sha),
        ("SCHEMA_READ_VERIFIED", "check_prior", prior_sha),
        ("SUCCESSOR_STOP_INTENT", None, None),
        ("SCHEMA_MUTATION_INTENT", "apply", apply_sha),
    )
    for row, (phase, operation, sha) in zip(events[1:5], prefix, strict=True):
        _need(row.get("phase") == phase and (operation is None or (
            row.get("operation") == operation and row.get("sql_sha256") == sha
            and row.get("actor") == "postgres"
        )), "WS_RESUME_SQL_HISTORY")
    tail = events[5:]
    committed = bool(tail and tail[0].get("phase") == "SCHEMA_TRANSACTION_COMMITTED")
    if committed:
        row = tail.pop(0)
        _need(row.get("operation") == "apply" and row.get("sql_sha256") == apply_sha
              and row.get("actor") == "postgres", "WS_RESUME_SQL_HISTORY")
    elif tail and tail[0].get("phase") == "SCHEMA_OUTCOME_UNKNOWN":
        row = tail.pop(0)
        _need(row.get("operation") == "apply" and row.get("sql_sha256") == apply_sha
              and row.get("reason") in ("TimeoutExpired", "OSError",
                                        "SCHEMA_CLIENT_CONNECTION_FAILED"),
              "WS_RESUME_SQL_DENIAL_FENCED")
    if not committed and tail and tail[0].get("phase") == "SUCCESSOR_FORWARD_FAILED":
        tail.pop(0)
        if tail and tail[0].get("phase") == "SUCCESSOR_RECONCILIATION_REQUIRED":
            _need(tail.pop(0).get("reason") == "SCHEMA_OUTCOME_UNKNOWN",
                  "WS_RESUME_SQL_HISTORY")
    # The old actuator records a two-row fence when START's response is lost.
    # Recognize only that exact fence after START, never a rollback prefix.
    failure_indexes = [i for i, row in enumerate(tail)
                       if row.get("phase") == "SUCCESSOR_FORWARD_FAILED"]
    if failure_indexes:
        _need(len(failure_indexes) == 1, "WS_RESUME_FORWARD_HISTORY")
        index = failure_indexes[0]
        _need(index > 0 and tail[index - 1].get("phase") == "SUCCESSOR_START_INTENT"
              and index + 1 < len(tail)
              and tail[index + 1].get("phase") == "SUCCESSOR_RECONCILIATION_REQUIRED"
              and tail[index + 1].get("reason") == "START_OUTCOME_UNKNOWN",
              "WS_RESUME_FORWARD_HISTORY")
        tail = tail[:index] + tail[index + 2:]
    physical: list[str] = []
    pending_read = False
    target_verified = False
    for row in tail:
        phase = row.get("phase")
        if phase in ("SCHEMA_READ_INTENT", "SCHEMA_READ_VERIFIED"):
            _need(row.get("operation") == "check_target"
                  and row.get("sql_sha256") == target_sha and row.get("actor") == "postgres",
                  "WS_RESUME_TARGET_READ")
            if phase == "SCHEMA_READ_VERIFIED":
                _need(pending_read, "WS_RESUME_TARGET_READ")
                pending_read, target_verified = False, True
            else:
                pending_read, target_verified = True, False
            continue
        _need(target_verified and not pending_read and isinstance(phase, str),
              "WS_RESUME_TARGET_READ")
        physical.append(phase)
    route = ["SUCCESSOR_BINDING_INTENT", "SUCCESSOR_RELOAD_INTENT", "SUCCESSOR_START_INTENT"]
    _need(physical == route[:len(physical)], "WS_RESUME_FORWARD_HISTORY")
    return physical


def _ws_continue_forward(
    phases: list[str], *, prior: bytes, candidate: bytes,
    guard: Callable[[], None], verify_target: Callable[[], None],
    stopped: Callable[[], None], disk: Callable[[], bytes],
    switch: Callable[[bytes, bytes], None], reload_needed: Callable[[], bool],
    reload: Callable[[], None], manager: Callable[[], None],
    start: Callable[[], None], running: Callable[[], int],
    fresh_backup: Callable[[], Any], record: Callable[..., None],
) -> int:
    """No STOP, apply, reverse or repeated START is available in this continuation."""
    guard()
    if "SUCCESSOR_START_INTENT" not in phases:
        stopped()
    verify_target()
    guard()
    if "SUCCESSOR_START_INTENT" not in phases:
        fresh_backup()
        stopped()
        actual = disk()
        _need(actual in (prior, candidate) and (
            "SUCCESSOR_BINDING_INTENT" in phases or actual == prior
        ) and ("SUCCESSOR_RELOAD_INTENT" not in phases or actual == candidate),
              "WS_RESUME_BINDING_DRIFT")
        if "SUCCESSOR_BINDING_INTENT" not in phases:
            record("SUCCESSOR_BINDING_INTENT")
        if actual != candidate:
            stopped()
            switch(prior, candidate)
        _need(disk() == candidate, "WS_RESUME_BINDING_DRIFT")
        if "SUCCESSOR_RELOAD_INTENT" not in phases:
            record("SUCCESSOR_RELOAD_INTENT")
        stopped()
        if reload_needed():
            reload()
        stopped()
        manager()
        record("SUCCESSOR_START_INTENT")
        stopped()
        manager()
        start()
    guard()
    manager()
    return running()



@dataclass(frozen=True)
class _WSPriorResume:
    early: bool
    stop_intent: bool
    binding_intent: bool = False
    reverse_intent: bool = False
    reload_intent: bool = False
    start_intent: bool = False
    terminal: bool = False
    restore_intent: bool = False
    binding_required: bool = False
    terminal_pid: int | None = None
    terminal_invocation: str | None = None


def _ws_prior_resume_phases(
    events: list[dict[str, Any]], *, prior_sha: str, apply_sha: str,
    target_sha: str, reverse_sha: str,
) -> _WSPriorResume | None:
    """Recognize only a versioned pre-apply or authorized rollback window.

    A failed SQL read, policy denial, foreign mutation or out-of-order intent
    is never authority to select the predecessor. No legacy journal is admitted.
    """
    _need(bool(events) and events[0].get("phase") == "SUCCESSOR_ADMISSION"
          and events[0].get("ws_resume_protocol") == 1, "WS_PRIOR_ADMISSION")
    rows = events[1:]
    i = 0

    def phase() -> object:
        return rows[i].get("phase") if i < len(rows) else None

    def take(name: str) -> dict[str, Any]:
        nonlocal i
        _need(phase() == name, "WS_PRIOR_HISTORY")
        row = rows[i]
        i += 1
        return row

    def sql(name: str, operation: str, digest: str) -> None:
        row = take(name)
        _need(row.get("operation") == operation and row.get("sql_sha256") == digest
              and row.get("actor") == "postgres", "WS_PRIOR_SQL_HISTORY")

    def reads(operation: str, digest: str) -> bool:
        # A read can be interrupted before its result is appended. A subsequent
        # read must be the same reviewed program, not a different operation.
        verified = False
        while phase() == "SCHEMA_READ_INTENT":
            sql("SCHEMA_READ_INTENT", operation, digest)
            verified = False
            if phase() == "SCHEMA_READ_VERIFIED":
                sql("SCHEMA_READ_VERIFIED", operation, digest)
                verified = True
        return verified

    def optional(name: str) -> bool:
        if phase() != name:
            return False
        take(name)
        return True

    def terminal_identity() -> tuple[int, str | None]:
        row = take("SUCCESSOR_ROLLBACK_VERIFIED")
        evidence = row.get("evidence")
        _need(isinstance(evidence, dict) and type(evidence.get("pid")) is int
              and evidence["pid"] > 0 and evidence.get("runtime_liveness_verified") is True,
              "WS_PRIOR_TERMINAL_IDENTITY")
        invocation = evidence.get("invocation_id")
        _need(invocation is None or (isinstance(invocation, str)
              and re.fullmatch(r"[0-9a-f]{32}", invocation) is not None
              and invocation != "0" * 32), "WS_PRIOR_TERMINAL_INVOCATION")
        return int(evidence["pid"]), invocation

    apply_indexes = [j for j, row in enumerate(rows)
                     if row.get("phase") == "SCHEMA_MUTATION_INTENT"
                     and row.get("operation") == "apply"]
    if not apply_indexes:
        prior_verified = reads("check_prior", prior_sha)
        stop_intent = optional("SUCCESSOR_STOP_INTENT")
        _need(not stop_intent or prior_verified, "WS_PRIOR_STOP_WITHOUT_READ")
        if optional("SUCCESSOR_FORWARD_FAILED"):
            _need(stop_intent and take("SUCCESSOR_RECONCILIATION_REQUIRED").get("reason")
                  == "STOP_OUTCOME_UNKNOWN", "WS_PRIOR_STOP_FENCE")
        restore = optional("WS_EARLY_PRIOR_RESTORE_INTENT")
        reload_intent = start_intent = terminal = False
        terminal_pid, terminal_invocation = None, None
        if restore:
            verified = reads("check_prior", prior_sha)
            reload_intent = optional("SUCCESSOR_ROLLBACK_RELOAD_INTENT")
            if reload_intent:
                _need(verified and stop_intent, "WS_PRIOR_RELOAD_WITHOUT_READ")
                verified = reads("check_prior", prior_sha) or verified
            start_intent = optional("SUCCESSOR_ROLLBACK_START_INTENT")
            if start_intent:
                _need(reload_intent and verified, "WS_PRIOR_START_WITHOUT_READ")
                verified = reads("check_prior", prior_sha) or verified
            terminal = phase() == "SUCCESSOR_ROLLBACK_VERIFIED"
            _need(not terminal or verified, "WS_PRIOR_TERMINAL_WITHOUT_READ")
            if terminal:
                terminal_pid, terminal_invocation = terminal_identity()
                reads("check_prior", prior_sha)
        _need(i == len(rows), "WS_PRIOR_EARLY_HISTORY")
        return _WSPriorResume(True, stop_intent, reload_intent=reload_intent,
                              start_intent=start_intent, terminal=terminal,
                              restore_intent=restore, terminal_pid=terminal_pid,
                              terminal_invocation=terminal_invocation)

    if not any(row.get("phase") == "SUCCESSOR_ROLLBACK_STOP_INTENT" for row in rows):
        return None
    _need(apply_indexes == [3], "WS_PRIOR_APPLY_HISTORY")
    failure = next((j for j, row in enumerate(rows)
                    if row.get("phase") == "SUCCESSOR_FORWARD_FAILED"), -1)
    _need(failure > 4 and rows[4].get("phase") == "SCHEMA_TRANSACTION_COMMITTED",
          "WS_PRIOR_FORWARD_COMMIT")
    forward = _ws_resume_phases(events[:failure + 1], prior_sha=prior_sha,
                                apply_sha=apply_sha, target_sha=target_sha)
    # The original actuator must have authorized rollback after a known
    # forward commit. Unknown START/STOP or SQL fences are not rollback grants.
    i = failure + 1
    _need(reads("check_target", target_sha), "WS_PRIOR_ROLLBACK_TARGET")
    take("SUCCESSOR_ROLLBACK_STOP_INTENT")
    binding_required = "SUCCESSOR_BINDING_INTENT" in forward
    # A fresh target read precedes any resumed binding CAS. The original
    # rollback path instead recorded the binding intent before reverse.
    reads("check_target", target_sha)
    binding = optional("SUCCESSOR_ROLLBACK_BINDING_INTENT")
    _need(not binding or binding_required, "WS_PRIOR_ROLLBACK_BINDING")
    reads("check_target", target_sha)
    reverse = phase() == "SCHEMA_MUTATION_INTENT"
    if reverse:
        _need(binding or not binding_required, "WS_PRIOR_REVERSE_BINDING")
        sql("SCHEMA_MUTATION_INTENT", "reverse", reverse_sha)
        if phase() == "SCHEMA_TRANSACTION_COMMITTED":
            sql("SCHEMA_TRANSACTION_COMMITTED", "reverse", reverse_sha)
        elif phase() == "SCHEMA_OUTCOME_UNKNOWN":
            row = take("SCHEMA_OUTCOME_UNKNOWN")
            _need(row.get("operation") == "reverse" and row.get("sql_sha256") == reverse_sha
                  and row.get("reason") in ("TimeoutExpired", "OSError",
                                            "SCHEMA_CLIENT_CONNECTION_FAILED"),
                  "WS_PRIOR_REVERSE_DENIAL")
    verified = reads("check_prior", prior_sha) if reverse else False
    reload_intent = optional("SUCCESSOR_ROLLBACK_RELOAD_INTENT")
    if reload_intent:
        _need(verified, "WS_PRIOR_RELOAD_WITHOUT_READ")
        verified = reads("check_prior", prior_sha) or verified
    start_intent = optional("SUCCESSOR_ROLLBACK_START_INTENT")
    if start_intent:
        _need(reload_intent and verified, "WS_PRIOR_START_WITHOUT_READ")
        verified = reads("check_prior", prior_sha) or verified
    terminal = phase() == "SUCCESSOR_ROLLBACK_VERIFIED"
    terminal_pid, terminal_invocation = None, None
    if terminal:
        _need(start_intent and verified, "WS_PRIOR_TERMINAL_WITHOUT_READ")
        terminal_pid, terminal_invocation = terminal_identity()
        reads("check_prior", prior_sha)
    _need(i == len(rows), "WS_PRIOR_ROLLBACK_HISTORY")
    return _WSPriorResume(False, True, binding, reverse, reload_intent, start_intent, terminal,
                          binding_required=binding_required, terminal_pid=terminal_pid,
                          terminal_invocation=terminal_invocation)


def _ws_continue_prior(
    state: _WSPriorResume, *, prior: bytes, candidate: bytes,
    guard: Callable[[], None], stopped: Callable[[], None], original_running: Callable[[], bool],
    disk: Callable[[], bytes], switch: Callable[[bytes, bytes], None],
    schema: Callable[[str], None], reload_needed: Callable[[], bool],
    reload: Callable[[], None], manager: Callable[[], None], start: Callable[[], None],
    running: Callable[[], int], fresh_backup: Callable[[], Any], record: Callable[..., None],
) -> int:
    """Restore the prior binding without replaying an unknown reverse or START."""
    guard()
    if state.early and not state.restore_intent:
        record("WS_EARLY_PRIOR_RESTORE_INTENT")
    if state.terminal or state.start_intent:
        schema("check_prior")
        guard()
        manager()
        return running()
    if state.early and original_running():
        schema("check_prior")
        guard()
        manager()
        return running()
    _need(state.stop_intent, "WS_PRIOR_NO_STOP_AUTHORITY")
    stopped()
    if not state.early and not state.reverse_intent:
        fresh_backup()
        stopped()
        schema("check_target")
        stopped()
        actual = disk()
        _need(actual == prior or (actual == candidate and state.binding_required),
              "WS_PRIOR_BINDING_DRIFT")
        if state.binding_required and not state.binding_intent:
            record("SUCCESSOR_ROLLBACK_BINDING_INTENT")
        if actual == candidate:
            stopped()
            switch(candidate, prior)
        _need(disk() == prior, "WS_PRIOR_BINDING_DRIFT")
        stopped()
        schema("reverse")
    schema("check_prior")
    guard()
    stopped()
    _need(disk() == prior, "WS_PRIOR_BINDING_DRIFT")
    fresh_backup()
    stopped()
    if not state.reload_intent:
        record("SUCCESSOR_ROLLBACK_RELOAD_INTENT")
    if reload_needed():
        reload()
    stopped()
    manager()
    record("SUCCESSOR_ROLLBACK_START_INTENT")
    stopped()
    manager()
    start()
    guard()
    manager()
    return running()


def _resume_ws_successor_locked(
    events: list[dict[str, Any]], *, backup: Path, checkpoint: dict[str, bytes],
    owner: BindingOwner, root: Path, old_owner: BindingOwner, old_root: Path,
    prior_unit: bytes, candidate_unit: bytes, dependency: Path, prior_pid: int,
    old_sql: bytes, new_sql: bytes, reviewed_check: Callable[[], None],
    template: bytes, record: Callable[..., None],
) -> str:
    from component_release_host import (
        _ctl, _fresh_backup, _neighbor_unit, _neighbors, _protected, _unit,
    )
    from component_release_runtime import _full_unit_manager_matches

    sealed = events[0].get("checkpoint_sha256")
    required = set(checkpoint) | {"backup.json", "neighbors.json", "prior_observation.json",
                                  "prior_recovery_journal.json", "resume_context.json"}
    _protected(backup, directory=True)
    _need(isinstance(sealed, dict) and set(sealed) == required
          and set(path.name for path in backup.iterdir()) == required, "WS_RESUME_CHECKPOINT_SET")
    saved: dict[str, bytes] = {}
    for name in required:
        info = _protected(backup / name)
        _need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600
              and 0 < info.st_size <= 8 * 1024 * 1024, "WS_RESUME_CHECKPOINT_MODE")
        data = (backup / name).read_bytes()
        _need(dep.digest(data) == sealed[name]
              and (name not in checkpoint or data == checkpoint[name]), "WS_RESUME_CHECKPOINT_DRIFT")
        saved[name] = data
    context = json.loads(saved["resume_context.json"])
    neighbors = json.loads(saved["neighbors.json"])
    observation = json.loads(saved["prior_observation.json"])
    _need(context.get("prior_pid") == prior_pid
          and isinstance(context.get("invocation_id"), str)
          and re.fullmatch(r"[0-9a-f]{32}", context["invocation_id"]) is not None
          and context["invocation_id"] != "0" * 32
          and observation.get("journal_sha256") == dep.digest(saved["prior_recovery_journal.json"]),
          "WS_RESUME_ORIGINAL_IDENTITY")
    programs = _ws_schema_programs(old_sql, new_sql)
    prefix = b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\n"
    read_prefix = prefix + b"SET TRANSACTION READ ONLY;\n"
    prior_sha = dep.digest(read_prefix + programs["check_prior"])
    apply_sha = dep.digest(prefix + programs["apply"])
    target_sha = dep.digest(read_prefix + programs["check_target"])
    prior_state = _ws_prior_resume_phases(
        events, prior_sha=prior_sha, apply_sha=apply_sha, target_sha=target_sha,
        reverse_sha=dep.digest(prefix + programs["reverse"]),
    )
    phases = (_ws_resume_phases(events, prior_sha=prior_sha, apply_sha=apply_sha,
                                target_sha=target_sha) if prior_state is None else [])
    selected_unit = candidate_unit if prior_state is None else prior_unit
    selected_root = root if prior_state is None else old_root
    selected_owner = owner if prior_state is None else old_owner

    def guard() -> None:
        reviewed_check()
        _need(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == context["boot_id"]
              and not any(owner.unit in line.split() for line in
                          _ctl("list-jobs", "--no-legend", "--plain").splitlines()),
              "WS_RESUME_MANAGER_DRIFT")
        _need(_ctl("show", owner.unit, "-p", "UnitFileState", "--value").strip()
              == context["unit_file_state"], "WS_RESUME_MANAGER_POLICY")
        _need({"trading": _neighbors(_TRADING_SUB, (owner.unit,)),
               "component_cohort": {unit: _neighbor_unit(unit)
                                    for unit in _next_monitor_neighbors(owner)}} == neighbors,
              "SUCCESSOR_NEIGHBOR_DRIFT")
        for name, data in saved.items():
            _protected(backup / name)
            _need((backup / name).read_bytes() == data, "WS_RESUME_CHECKPOINT_DRIFT")

    def stopped() -> None:
        guard()
        current = _binding_unit(owner)
        _need(current["MainPID"] == "0" and current["ActiveState"] == "inactive"
              and current["SubState"] == "dead" and current["NRestarts"] == "0",
              "WS_RESUME_STOP_UNKNOWN")
        fields = dict(line.split("=", 1) for line in _ctl(
            "show", owner.unit, "-p", "User", "-p", "Group",
            "-p", "ProtectSystem", "-p", "ReadWritePaths",
        ).splitlines() if "=" in line)
        _need(_successor_writer_state(fields, journal=_RECOVERY_JOURNAL,
              uid=pwd.getpwnam("cripta").pw_uid, gid=grp.getgrnam("cripta").gr_gid)
              == saved["prior_recovery_journal.json"], "SUCCESSOR_RECOVERY_JOURNAL_CHANGED_RECONCILE")

    def manager() -> None:
        guard()
        current = _binding_unit(owner)
        _need(current["NeedDaemonReload"] == "no"
              and current["FragmentPath"] == str(owner.unit_path)
              and _unit_file(owner.unit_path) == selected_unit
              and _full_unit_manager_matches(_unit(owner.unit), selected_unit),
              "WS_RESUME_MANAGER_BINDING")

    def original_running() -> bool:
        guard()
        current = _binding_unit(old_owner)
        if current["ActiveState"] == "inactive" and current["MainPID"] == "0":
            return False
        _need(current["ActiveState"] == "active" and current["SubState"] == "running"
              and int(current["MainPID"]) == prior_pid and current["NRestarts"] == "0"
              and _ctl("show", owner.unit, "-p", "InvocationID", "--value").strip()
              == context["invocation_id"], "WS_PRIOR_ORIGINAL_DRIFT")
        return True

    selected_invocation: str | None = None
    start_issued = False

    def start_selected() -> None:
        nonlocal start_issued
        start_issued = True
        _ctl("start", owner.unit)

    def running() -> int:
        nonlocal selected_invocation
        manager()
        current = _binding_unit(owner)
        pid = int(current["MainPID"])
        invocation = _ctl("show", owner.unit, "-p", "InvocationID", "--value").strip()
        original_required = (prior_state is not None and prior_state.early
                             and not prior_state.start_intent and not start_issued)
        identity_matches = ((invocation == context["invocation_id"] and pid == prior_pid)
                            if original_required else
                            (pid != prior_pid and invocation != context["invocation_id"]))
        _need(current["ActiveState"] == "active" and current["SubState"] == "running"
              and current["NRestarts"] == "0" and pid > 0
              and re.fullmatch(r"[0-9a-f]{32}", invocation) is not None
              and invocation != "0" * 32
              and identity_matches and selected_invocation in (None, invocation),
              "WS_RESUME_START_UNKNOWN")
        if prior_state is not None and prior_state.terminal:
            _need(pid == prior_state.terminal_pid
                  and prior_state.terminal_invocation in (None, invocation),
                  "WS_PRIOR_TERMINAL_DRIFT")
        selected_invocation = invocation
        proc = Path("/proc") / str(pid)
        _need(_loaded_entry_matches((proc / "cmdline").read_bytes(),
                                    selected_root / selected_owner.script_name, selected_owner.argv)
              and (proc / "cwd").resolve() == selected_root, "WS_RESUME_LOADED_DRIFT")
        dep.verify_loaded(dependency, pid)
        return pid

    def verify_target() -> None:
        _run_ws_schema_program(old_sql, new_sql, "check_target", record=record)

    def schema(operation: str) -> None:
        if operation == "reverse":
            stopped()
        _run_ws_schema_program(old_sql, new_sql, operation, record=record)

    def switch(before: bytes, after: bytes) -> None:
        _sealed_successor_unit_replace(owner, before, after, template=template)

    if prior_state is None:
        pid = _ws_continue_forward(
            phases, prior=prior_unit, candidate=candidate_unit, guard=guard,
            verify_target=verify_target, stopped=stopped, disk=lambda: _unit_file(owner.unit_path),
            switch=switch, reload_needed=lambda: _binding_unit(owner)["NeedDaemonReload"] == "yes",
            reload=lambda: _ctl("daemon-reload"), manager=manager,
            start=start_selected, running=running,
            fresh_backup=_fresh_backup, record=record,
        )
    else:
        pid = _ws_continue_prior(
            prior_state, prior=prior_unit, candidate=candidate_unit, guard=guard,
            stopped=stopped, original_running=original_running, schema=schema,
            disk=lambda: _unit_file(owner.unit_path), switch=switch,
            reload_needed=lambda: _binding_unit(owner)["NeedDaemonReload"] == "yes",
            reload=lambda: _ctl("daemon-reload"), manager=manager,
            start=start_selected, running=running,
            fresh_backup=_fresh_backup, record=record,
        )
    started = time.time() - 1
    deadline = time.monotonic() + 120
    window: float | None = None
    last, samples = 0, 0
    while time.monotonic() < deadline:
        time.sleep(2)
        _need(running() == pid, "WS_RESUME_PID_DRIFT")
        try:
            stamp = _successor_observation(
                _next_monitor_status(selected_owner), release=observation["release"],
                expected_units=set(observation["evidence"]["units"]),
                started=started, previous=last, new=prior_state is None,
            )
        except RuntimeError:
            window, samples = None, 0
            continue
        if stamp > last:
            samples += 1
            last = stamp
        now = time.monotonic()
        if window is None:
            window = now
        if now - window >= 30 and samples >= 3:
            evidence = {"pid": pid, "samples": samples, "seconds": now - window,
                        "source_commit": selected_root.name, "runtime_liveness_verified": True,
                        "runtime_behavior_verified": False, "invocation_id": selected_invocation}
            if prior_state is not None:
                if not prior_state.terminal:
                    record("SUCCESSOR_ROLLBACK_VERIFIED", evidence=evidence)
                raise RuntimeError("SUCCESSOR_ROLLED_BACK")
            record("SUCCESSOR_SELECTED_BEHAVIOR_PENDING", evidence=evidence,
                   runtime_behavior_verified=False)
            return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    raise RuntimeError("SUCCESSOR_RUNTIME_OBSERVATION_TIMEOUT")


def _job_activation_exit_terminal_receipt(
    raw: bytes, prepared: bytes, plan: dict[str, Any], *, result: str,
    reviewed_main: str, dependency: Path, state_root: Path, backup_root: Path,
) -> str:
    """Bind the existing EXIT terminal journal as the job's protected receipt.

    Ordinary activation keeps its guard: only the source-only EXIT route has a
    job receipt adapter here.  The adapter reads the already durable actuator
    journal after the actuator returns; it never treats the worker return value
    as proof and it cannot authorize a second mutation.
    """
    from component_release_host import _protected

    _need(result in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ALREADY_ACCEPTED",
                     "COMPONENT_GENERATION_ROLLED_BACK"), "JOB_ACTIVATION_RESULT")
    key = dep.digest(raw)
    journal = state_root / ("exit-successor-" + key + ".jsonl")
    info = _protected(journal)
    _need(info.st_size <= 1024 * 1024, "JOB_ACTIVATION_RECEIPT_BOUNDS")
    body = journal.read_bytes()
    _need(body.endswith(b"\n"), "JOB_ACTIVATION_RECEIPT_INCOMPLETE")
    rows = [json.loads(line) for line in body.splitlines()]
    _need(bool(rows) and all(isinstance(row, dict) for row in rows),
          "JOB_ACTIVATION_RECEIPT_ROWS")
    first, last = rows[0], rows[-1]
    backup = backup_root / ("exit-successor-" + key)
    _protected(backup, directory=True)
    manifest = backup / "manifest.json"
    manifest_info = _protected(manifest)
    _need(0 < manifest_info.st_size <= 1024 * 1024,
          "JOB_ACTIVATION_RECEIPT_MANIFEST_BOUNDS")
    accepted = result != "COMPONENT_GENERATION_ROLLED_BACK"
    terminal = "COMPONENT_RUNTIME_ACCEPTED" if accepted else "SUCCESSOR_ROLLBACK_VERIFIED"
    selected = plan["source_commit"] if accepted else plan["baseline_commit"]
    evidence = last.get("evidence")
    _need(
        first.get("phase") == "SUCCESSOR_ADMISSION"
        and first.get("reviewed_main") == reviewed_main
        and first.get("request_sha256") == key
        and first.get("prepare_request_sha256") == dep.digest(prepared)
        and first.get("backup") == str(backup)
        and first.get("manifest_sha256") == dep.digest(manifest.read_bytes())
        and last.get("phase") == terminal
        and last.get("source_commit") == selected
        and dependency.name == plan["dependency_digest"]
        and last.get("dependency_digest") == dependency.name
        and last.get("neighbors_unchanged") is True
        and last.get("trading_effect") == "NONE"
        and isinstance(evidence, dict)
        and evidence.get("runtime_behavior_verified") is True,
        "JOB_ACTIVATION_RECEIPT_IDENTITY",
    )
    return dep.digest(body)


def activate_sealed_successor(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path,
    backup_root: Path, lock_path: Path,
    ordinary_compatibility: Callable[[str, str, str], None] | None = None,
    observer_admission: Callable[..., dict[str, str]] | None = None,
    registry_evidence: Callable[..., Any] | None = None,
) -> str:
    """Activate a receipt-bound sealed successor without a global cutover.

    Preparation and activation have different reviewed selectors. This path
    never creates a candidate, writes a recovery journal or clears a latch.
    """
    from component_release_host import (
        _JOB_ACTIVATION_RECEIPT, _JOB_ACTIVATION_REQUEST_REVIEWED_MAIN, _protected,
        _registry_successor_evidence,
        _registry_transition_required, _run_preinitial_successor_locked,
        _run_registry_successor_locked,
    )

    _need(os.geteuid() == 0, "SUCCESSOR_ROOT_ACTOR")
    request_reviewed_main = _JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.get() or reviewed_main
    for directory in (state_root, backup_root):
        _protected(directory, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def reviewed_check() -> None:
            source_check()
            _need(_reviewed_request_bytes(request_reviewed_main, dep.digest(raw), git_bytes) == raw,
                  "SUCCESSOR_ACTIVATION_REQUEST_DRIFT")

        reviewed_check()
        selection, prepared = _selected_successor_preparation(
            raw, reviewed_main=request_reviewed_main, git_bytes=git_bytes,
        )
        plan = _successor_request(prepared)
        dependency = _verify_binding_dependency(state_root, plan["dependency_digest"])
        def actuate(
            compatibility: Callable[[str, str, str], None] | None,
            admission: Callable[..., dict[str, str]] | None, *, preinitial: bool = False,
        ) -> str:
            return _activate_sealed_successor_locked(
                raw, selection, prepared, plan, dependency=dependency, reviewed_main=reviewed_main,
                request_reviewed_main=request_reviewed_main,
                git_bytes=git_bytes, reviewed_check=reviewed_check, state_root=state_root,
                backup_root=backup_root, ordinary_compatibility=compatibility,
                observer_admission=admission,
                **({"preinitial": True} if preinitial else {}),
            )

        if "preinitial_observation_sha256" in selection:
            _need(registry_evidence is None and ordinary_compatibility is None
                  and observer_admission is None
                  and not _registry_transition_required(state_root, raw),
                  "SUCCESSOR_PREINITIAL_AUTHORITY_SCOPE")
            return _run_preinitial_successor_locked(
                raw, selection, prepared, plan, reviewed_main=reviewed_main,
                request_reviewed_main=request_reviewed_main, git_bytes=git_bytes,
                source_check=reviewed_check, state_root=state_root, backup_root=backup_root,
                lock_path=lock_path, lock_fd=fd, actuate=actuate,
            )
        if registry_evidence is None and _registry_transition_required(state_root, raw):
            registry_evidence = _registry_successor_evidence
        if registry_evidence is not None:
            _need(ordinary_compatibility is None and observer_admission is None,
                  "SUCCESSOR_REGISTRY_AUTHORITY_SCOPE")
            _need(not (plan["component"] == "ENTRY_OBSERVER"
                       and plan.get("observer_successor_mode") != "RUNNING")
                  and (plan["component"] not in _SUCCESSOR_ADDITIONAL_SOURCES
                       or _file_successor_plan(plan)), "SUCCESSOR_REGISTRY_LEGACY_SCOPE")
            return _run_registry_successor_locked(
                raw, selection, prepared, plan, reviewed_main=reviewed_main,
                request_reviewed_main=request_reviewed_main, git_bytes=git_bytes,
                source_check=reviewed_check, state_root=state_root, backup_root=backup_root,
                lock_path=lock_path, lock_fd=fd, evidence=registry_evidence, actuate=actuate,
            )
        capture = _JOB_ACTIVATION_RECEIPT.get()
        if capture is None:
            return actuate(ordinary_compatibility, observer_admission)
        # The receipt route is deliberately narrow.  Unsupported ordinary
        # adapters remain fail-closed instead of silently accepting a worker
        # return value without a protected terminal journal.
        _need(plan["component"] == "EXIT", "JOB_ACTIVATION_RECEIPT_ROUTE_REQUIRED")
        result = actuate(ordinary_compatibility, observer_admission)
        capture(raw, result, _job_activation_exit_terminal_receipt(
            raw, prepared, plan, result=result, reviewed_main=request_reviewed_main,
            dependency=dependency, state_root=state_root, backup_root=backup_root,
        ))
        return result
    finally:
        os.close(fd)


def _activate_sealed_successor_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, plan: dict[str, Any], *,
    dependency: Path, reviewed_main: str, request_reviewed_main: str | None = None,
    git_bytes: Callable[..., bytes],
    reviewed_check: Callable[[], None], state_root: Path, backup_root: Path,
    ordinary_compatibility: Callable[[str, str, str], None] | None,
    observer_admission: Callable[..., dict[str, str]] | None,
    preinitial: bool = False,
) -> str:
    """Existing mechanical dispatch; caller already owns the release lock."""
    from component_release_host import (
        _ctl, _fresh_backup, _neighbor_unit, _neighbors, _protected, _record, _syncdir, _write,
    )

    _need(not preinitial or (
        plan["component"] == "GATEWAY" or (plan["component"] == "ENTRY_OBSERVER"
                                           and plan.get("observer_successor_mode") == "RUNNING")
    ), "SUCCESSOR_PREINITIAL_MECHANICAL_SCOPE")
    if plan["component"] == "ENTRY_OBSERVER":
        adapter = _load_observer_dependency(reviewed_main, git_bytes, state_root)
        if plan.get("observer_successor_mode") == "RUNNING":
            _need(observer_admission is not None,
                  "SUCCESSOR_OBSERVER_DIRECTED_HANDOFF_REQUIRED")
            assert observer_admission is not None
            return str(adapter.activate_running_locked(
                raw, selection, prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
                source_check=reviewed_check, state_root=state_root, backup_root=backup_root,
                dependency=dependency, admit=observer_admission,
                **({"preinitial": True} if preinitial else {}),
            ))
        return str(adapter.activate_recovery_locked(
            raw, selection, prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=reviewed_check, state_root=state_root, backup_root=backup_root,
            dependency=dependency,
        ))
    if plan["component"] == "EXIT":
        return _activate_exit_successor_locked(
            raw, selection, prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=reviewed_check, state_root=state_root, backup_root=backup_root,
            dependency=dependency,
        )
    if plan["component"] == "PRIVATE_RUNTIME":
        _need(ordinary_compatibility is not None, "SUCCESSOR_COMPATIBILITY_ADMISSION_REQUIRED")
        assert ordinary_compatibility is not None
        return _activate_private_successor_locked(
            raw, selection, prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=reviewed_check, state_root=state_root, backup_root=backup_root,
            dependency=dependency, compatibility_check=ordinary_compatibility,
        )
    if plan["component"] == "GATEWAY":
        _need(ordinary_compatibility is not None, "SUCCESSOR_COMPATIBILITY_ADMISSION_REQUIRED")
        assert ordinary_compatibility is not None
        adapter = _load_gateway_dependency(reviewed_main, git_bytes, state_root)
        return str(adapter.activate_successor_locked(
            raw, selection, prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
            request_reviewed_main=request_reviewed_main,
            source_check=reviewed_check, state_root=state_root, backup_root=backup_root,
            dependency=dependency, compatibility_check=ordinary_compatibility,
        ))
    if plan["component"] == "MARKET_SOURCE":
        return _activate_native_successor_locked(
            raw, selection, prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=reviewed_check, state_root=state_root, backup_root=backup_root,
            dependency=dependency,
        )
    old_owner = _OWNERS[plan["component"]]
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    old_root = _COMPONENTS / old_owner.root_name / "releases" / baseline
    _protected(old_root, directory=True)
    old_manifest_path = old_root / "COMPONENT_MANIFEST.json"
    _protected(old_manifest_path)
    prior_manifest = old_manifest_path.read_bytes()
    prior_owner, prior_root, prior_files, prior_unit = _ordinary_successor_predecessor(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        prior_manifest=prior_manifest, dependency=dependency,
    )
    _need(prior_root == old_root, "SUCCESSOR_PREDECESSOR_DRIFT")
    owner, root, files, candidate_unit = sealed_successor_plan(
        prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
        prior_manifest=prior_manifest, prior_unit=prior_unit, dependency=dependency,
    )
    _sealed_successor_files(old_root, prior_files)
    _sealed_successor_files(root, files)
    receipt_path = state_root / ("successor-" + dep.digest(prepared) + ".json")
    _protected(receipt_path)
    receipt = receipt_path.read_bytes()
    _need(0 < len(receipt) <= 4096, "SUCCESSOR_RECEIPT_BOUNDS")
    receipt_pid = json.loads(receipt)["prior_pid"]
    _verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=files["COMPONENT_MANIFEST.json"],
        candidate_unit=candidate_unit, prior_pid=receipt_pid,
    )
    if _file_successor_plan(plan):
        # The permanent controller must supply the compatibility proof,
        # not a request-provided flag or an unverified registry default.
        _need(ordinary_compatibility is not None, "SUCCESSOR_COMPATIBILITY_ADMISSION_REQUIRED")
        assert ordinary_compatibility is not None
        return _ordinary_successor_activate_locked(
            raw, prepared, receipt, plan=plan, owner=owner, old_root=old_root,
            root=root, prior_files=prior_files, files=files,
            prior_unit=prior_unit, candidate_unit=candidate_unit,
            prior_pid=receipt_pid, dependency=dependency, reviewed_main=reviewed_main,
            git_bytes=git_bytes, source_check=reviewed_check, state_root=state_root,
            backup_root=backup_root, compatibility_check=ordinary_compatibility,
            prior_owner=prior_owner,
        )
    _need(plan["component"] in _SUCCESSOR_ADDITIONAL_SOURCES, "SUCCESSOR_SCHEMA_OWNER")
    old_sql = git_bytes("show", baseline + ":" + _WS_SQL_PATH)
    new_sql = git_bytes("show", commit + ":" + _WS_SQL_PATH)
    up, down = ws_recovery_schema_successor(old_sql, new_sql)
    key = dep.digest(raw)
    journal = state_root / ("successor-activation-" + key + ".jsonl")
    backup = backup_root / ("successor-activation-" + key)
    # A proven read-only client failure is not an uncertain mutation.
    # Preserve that attempt and permit one reviewed repaired admission.
    # All later attempts (including any mutation intent) remain fenced.
    retry_of: str | None = None
    if journal.exists():
        _protected(journal)
        _need(0 < journal.stat().st_size <= 1024 * 1024, "SUCCESSOR_JOURNAL_BOUNDS")
        original = journal.read_bytes()
        old_events = [json.loads(line) for line in original.splitlines()]
        check_sha = dep.digest(
            b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\n"
            b"SET TRANSACTION READ ONLY;\n"
            + _ws_schema_programs(old_sql, new_sql)["check_prior"]
        )
        _need(bool(old_events) and all(isinstance(row, dict) for row in old_events),
              "SUCCESSOR_JOURNAL_ROWS")
        if old_events[0].get("ws_resume_protocol") != 1 and _successor_pre_mutation_retry(
            old_events, request_sha=key, prepare_sha=dep.digest(prepared),
            manifest_sha=dep.digest(files["COMPONENT_MANIFEST.json"]),
            prior_pid=receipt_pid, backup=backup, check_sha=check_sha,
            reviewed_main=reviewed_main, git_bytes=git_bytes,
        ):
            _protected(backup, directory=True)
            for name, data in (("prior.service", prior_unit),
                               ("candidate.service", candidate_unit),
                               ("manifest.json", files["COMPONENT_MANIFEST.json"]),
                               ("preparation.json", receipt), ("forward.sql", up),
                               ("reverse.sql", down)):
                _protected(backup / name)
                _need((backup / name).read_bytes() == data, "SUCCESSOR_CHECKPOINT_DRIFT")
            retry_of = dep.digest(original)
            journal = state_root / ("successor-activation-" + key + ".retry-1.jsonl")
            backup = backup_root / ("successor-activation-" + key + ".retry-1")
    # A new, owner-approved management contract is now independently
    # attested on the actual host. Admit only the exact historical
    # pre-mutation denial into a new single-attempt journal. Never edit or
    # remove either old journal or admit any different rejected operation.
    actor_repair: dict[str, str] | None = None
    if retry_of is not None and journal.exists():
        _protected(journal)
        _need(0 < journal.stat().st_size <= 1024 * 1024, "SUCCESSOR_JOURNAL_BOUNDS")
        denied = journal.read_bytes()
        if dep.digest(denied) == _WS_ACTOR_REPAIR["denial_sha256"]:
            events = [json.loads(line) for line in denied.splitlines()]
            _need(retry_of == _WS_ACTOR_REPAIR["first_failure_sha256"]
                  and key == _WS_ACTOR_REPAIR["request_sha256"]
                  and _ws_denied_identity_diagnostic_allowed(
                      events, request_sha=key, prepare_sha=dep.digest(prepared),
                      manifest_sha=dep.digest(files["COMPONENT_MANIFEST.json"]),
                      prior_pid=receipt_pid, backup=backup, retry_of=retry_of,
                      check_sha=check_sha,
                  ), "SUCCESSOR_REPAIR_PREMUTATION_EVIDENCE")
            _protected(backup, directory=True)
            for name, data in (("prior.service", prior_unit),
                               ("candidate.service", candidate_unit),
                               ("manifest.json", files["COMPONENT_MANIFEST.json"]),
                               ("preparation.json", receipt), ("forward.sql", up),
                               ("reverse.sql", down)):
                _protected(backup / name)
                _need((backup / name).read_bytes() == data,
                      "SUCCESSOR_REPAIR_PRIOR_CHECKPOINT_DRIFT")
            _protected(backup / "prior_recovery_journal.json")
            _need(dep.digest((backup / "prior_recovery_journal.json").read_bytes())
                  == _WS_ACTOR_REPAIR["recovery_journal_sha256"],
                  "SUCCESSOR_REPAIR_PRIOR_RECOVERY_DRIFT")
            actor_repair = _ws_actor_repair_evidence(
                denied, state_root=state_root, reviewed_main=reviewed_main,
                git_bytes=git_bytes, ctl=_ctl,
            )
            journal = state_root / ("successor-activation-" + key + ".actor-repair-1.jsonl")
            backup = backup_root / ("successor-activation-" + key + ".actor-repair-1")
    # Never repeat an uncertain or failed mutation. A selected generation
    # may only be read back, not executed a second time.
    if journal.exists():
        _protected(journal)
        _need(0 < journal.stat().st_size <= 1024 * 1024, "SUCCESSOR_JOURNAL_BOUNDS")
        denied_bytes = journal.read_bytes()
        events = [json.loads(line) for line in denied_bytes.splitlines()]
        if actor_repair is None and retry_of is not None and _ws_denied_identity_diagnostic_allowed(
            events, request_sha=key, prepare_sha=dep.digest(prepared),
            manifest_sha=dep.digest(files["COMPONENT_MANIFEST.json"]),
            prior_pid=receipt_pid, backup=backup, retry_of=retry_of,
            check_sha=dep.digest(
                b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\n"
                b"SET TRANSACTION READ ONLY;\n"
                + _ws_schema_programs(old_sql, new_sql)["check_prior"]
            ),
        ):
            # Only read-only evidence after an explicit denial. This branch
            # always stops below; no SQL or unit selection is reachable.
            current = _binding_unit(old_owner)
            _need(int(current["MainPID"]) == receipt_pid
                  and current["ActiveState"] == "active"
                  and current["SubState"] == "running"
                  and _unit_file(old_owner.unit_path) == prior_unit,
                  "SUCCESSOR_DIAGNOSTIC_PRIOR_DRIFT")
            reviewed_check()
            diagnostic = state_root / (
                "successor-actor-diagnostic-" + dep.digest(denied_bytes) + ".json"
            )
            if not diagnostic.exists():
                # Record a one-shot intent before even the identity probe.
                intent_path = diagnostic.with_suffix(".intent")
                _need(not os.path.lexists(intent_path), "SUCCESSOR_DIAGNOSTIC_ALREADY_ATTEMPTED")
                _write(intent_path, dep.canonical({
                    "reviewed_main": reviewed_main, "denial_sha256": dep.digest(denied_bytes),
                    "operation": "IDENTITY_ONLY", "sql_executed": False,
                }), 0, 0o600)
                _syncdir(state_root)
                result = _ws_actor_identity_diagnostic()
                _write(diagnostic, dep.canonical({
                    **result, "reviewed_main": reviewed_main,
                    "denial_sha256": dep.digest(denied_bytes),
                    "sql_executed": False, "activation_authority": False,
                }), 0, 0o600)
                _syncdir(state_root)
            _protected(diagnostic)
            print("SUCCESSOR_ACTOR_DIAGNOSTIC=" + diagnostic.read_text(), flush=True)
        _need(bool(events) and all(isinstance(row, dict) for row in events),
              "SUCCESSOR_JOURNAL_ROWS")
        if (events[0].get("ws_resume_protocol") == 1
                and events[-1]["phase"] != "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"):
            first = events[0]
            _need(denied_bytes.endswith(b"\n") and first.get("request_sha256") == key
                  and first.get("prepare_request_sha256") == dep.digest(prepared)
                  and first.get("manifest_sha256") == dep.digest(files["COMPONENT_MANIFEST.json"])
                  and first.get("prior_pid") == receipt_pid and first.get("backup") == str(backup)
                  and retry_of is None and actor_repair is None, "WS_RESUME_ADMISSION")
            git_bytes("merge-base", "--is-ancestor", first["reviewed_main"], reviewed_main)
            _need(_reviewed_request_bytes(first["reviewed_main"], dep.digest(raw), git_bytes)
                  == raw, "WS_RESUME_REQUEST_DRIFT")

            def resume_record(phase: str, **kw: object) -> None:
                try:
                    _record(journal, phase, **kw)
                except Exception as exc:
                    raise _BindJournalUnavailable("SUCCESSOR_JOURNAL_UNAVAILABLE") from exc

            return _resume_ws_successor_locked(
                events, backup=backup, checkpoint={
                    "prior.service": prior_unit, "candidate.service": candidate_unit,
                    "manifest.json": files["COMPONENT_MANIFEST.json"], "preparation.json": receipt,
                    "forward.sql": up, "reverse.sql": down,
                }, owner=owner, root=root, old_owner=old_owner, old_root=old_root,
                prior_unit=prior_unit, candidate_unit=candidate_unit,
                dependency=dependency, prior_pid=receipt_pid,
                old_sql=old_sql, new_sql=new_sql, reviewed_check=reviewed_check,
                template=git_bytes("show", reviewed_main + ":" + old_owner.prior_fixture),
                record=resume_record,
            )
        _need(events[-1]["phase"] == "SUCCESSOR_SELECTED_BEHAVIOR_PENDING",
              "SUCCESSOR_RECONCILIATION_REQUIRED")
        _protected(backup, directory=True)
        for name, data in (("prior.service", prior_unit),
                           ("candidate.service", candidate_unit),
                           ("manifest.json", files["COMPONENT_MANIFEST.json"]),
                           ("preparation.json", receipt), ("forward.sql", up),
                           ("reverse.sql", down)):
            _protected(backup / name)
            _need((backup / name).read_bytes() == data, "SUCCESSOR_CHECKPOINT_DRIFT")
        current = _binding_unit(owner)
        pid = int(current["MainPID"])
        _need(pid > 0 and current["ActiveState"] == "active"
              and current["SubState"] == "running" and current["NeedDaemonReload"] == "no"
              and current["NRestarts"] == "0"
              and _unit_file(owner.unit_path) == candidate_unit,
              "SUCCESSOR_SELECTED_RUNTIME_DRIFT")
        proc = Path("/proc") / str(pid)
        _need(_loaded_entry_matches((proc / "cmdline").read_bytes(),
                                    root / owner.script_name, owner.argv)
              and (proc / "cwd").resolve() == root, "SUCCESSOR_SELECTED_LOADED_DRIFT")
        dep.verify_loaded(dependency, pid)
        _run_ws_schema_program(old_sql, new_sql, "check_target",
                               record=lambda phase, **kw: None)
        return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"

    # Fresh admission: actual UID/GID capability and identity must be
    # proved before import probes, backup admission, or any stop intent.
    # Existing denial journals are handled above and never unlocked here.
    identity = _ws_actor_identity_diagnostic()
    print("SUCCESSOR_MIGRATION_ACTOR_PREFLIGHT=" + dep.canonical({
        **identity, "sql_executed": False, "activation_authority": False,
    }).decode("ascii"), flush=True)
    _need(identity["result"] == "POSTGRES_UID_PROVEN",
          "SUCCESSOR_MIGRATION_ACTOR_PREFLIGHT_FAILED")
    if actor_repair is not None:
        _need(identity.get("no_new_privs") == 1 and identity.get("seccomp") == 2
              and _ws_migration_capabilities_proven(identity),
              "SUCCESSOR_REPAIR_ACTUAL_ACTOR_OR_SANDBOX")
    initial = _binding_unit(old_owner)
    pid = int(initial["MainPID"])
    _need(pid == receipt_pid and initial["ActiveState"] == "active"
          and initial["SubState"] == "running" and initial["NeedDaemonReload"] == "no"
          and initial["NRestarts"] == "0"
          and initial["FragmentPath"] == str(old_owner.unit_path)
          and _unit_file(old_owner.unit_path) == prior_unit,
          "SUCCESSOR_PRIOR_PROCESS_DRIFT")
    proc = Path("/proc") / str(pid)
    _need(_loaded_entry_matches((proc / "cmdline").read_bytes(),
                                old_root / old_owner.script_name, old_owner.argv)
          and (proc / "cwd").resolve() == old_root, "SUCCESSOR_PRIOR_LOADED")
    dep.verify_loaded(dependency, pid)
    _binding_import(prior_owner, dependency / dep._LAUNCHER,
                    old_root / prior_owner.script_name, dependency)
    _binding_import(owner, dependency / dep._LAUNCHER, root / owner.script_name, dependency)
    prior_status = _next_monitor_status(old_owner)
    release = prior_status.get("release")
    evidence = prior_status.get("evidence")
    _need(isinstance(release, str) and re.fullmatch(r"[a-f0-9]{40}", release) is not None
          and isinstance(evidence, dict) and isinstance(evidence.get("units"), dict)
          and len(evidence["units"]) == 10, "SUCCESSOR_PRIOR_OBSERVATION")
    expected_units = set(evidence["units"])
    _successor_observation(prior_status, release=release, expected_units=expected_units,
                           started=time.time() - 25, previous=0, new=False)
    writer_fields = dict(line.split("=", 1) for line in _ctl(
        "show", owner.unit, "-p", "User", "-p", "Group",
        "-p", "ProtectSystem", "-p", "ReadWritePaths",
    ).splitlines() if "=" in line)
    original_journal = _successor_writer_state(
        writer_fields, journal=_RECOVERY_JOURNAL, uid=pwd.getpwnam("cripta").pw_uid,
        gid=grp.getgrnam("cripta").gr_gid,
    )
    _need(dep.digest(original_journal) == prior_status["journal_sha256"],
          "SUCCESSOR_STATE_JOURNAL_DRIFT")
    if actor_repair is not None:
        _need(dep.digest(original_journal) == actor_repair["recovery_journal_sha256"],
              "SUCCESSOR_REPAIR_RECOVERY_EPOCH_DRIFT")
    fresh = _fresh_backup()

    def snapshot_neighbors() -> dict[str, Any]:
        return {
            "trading": _neighbors(_TRADING_SUB, (owner.unit,)),
            "component_cohort": {unit: _neighbor_unit(unit)
                                 for unit in _next_monitor_neighbors(owner)},
        }

    neighbors = snapshot_neighbors()
    backup.mkdir(mode=0o700)
    _syncdir(backup_root)
    for name, data in (
        ("prior.service", prior_unit), ("candidate.service", candidate_unit),
        ("manifest.json", files["COMPONENT_MANIFEST.json"]), ("preparation.json", receipt),
        ("forward.sql", up), ("reverse.sql", down),
        ("backup.json", dep.canonical(fresh)), ("neighbors.json", dep.canonical(neighbors)),
        ("prior_observation.json", dep.canonical(prior_status)),
        ("prior_recovery_journal.json", original_journal),
    ):
        _write(backup / name, data, 0, 0o600)
    if actor_repair is not None:
        _write(backup / "migration_actor_repair.json", dep.canonical({
            **actor_repair, "actual_identity": identity, "reviewed_main": reviewed_main,
            "sql_executed": False, "activation_authority": False,
        }), 0, 0o600)
    resume_header: dict[str, Any] = {}
    if retry_of is None and actor_repair is None:
        invocation = _ctl("show", owner.unit, "-p", "InvocationID", "--value").strip()
        policy = _ctl("show", owner.unit, "-p", "UnitFileState", "--value").strip()
        _need(re.fullmatch(r"[0-9a-f]{32}", invocation) is not None
              and invocation != "0" * 32 and policy in ("enabled", "enabled-runtime", "disabled")
              and _binding_unit(old_owner) == initial, "WS_RESUME_INITIAL_IDENTITY")
        _write(backup / "resume_context.json", dep.canonical({
            "prior_pid": pid, "invocation_id": invocation, "unit_file_state": policy,
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        }), 0, 0o600)
        resume_header = {"ws_resume_protocol": 1, "checkpoint_sha256": {
            path.name: dep.digest(path.read_bytes()) for path in backup.iterdir()
        }}
    _syncdir(backup)
    _write(journal, dep.canonical({
        "phase": "SUCCESSOR_ADMISSION", "reviewed_main": reviewed_main,
        "request_sha256": key, "prepare_request_sha256": dep.digest(prepared),
        "manifest_sha256": dep.digest(files["COMPONENT_MANIFEST.json"]),
        "prior_pid": pid, "backup": str(backup), **resume_header,
        **({"prior_read_failure_journal_sha256": retry_of} if retry_of else {}),
        **({"prior_actor_denial_sha256": actor_repair["denial_sha256"],
            "management_receipt_seal_sha256": actor_repair["management_seal"]}
           if actor_repair else {}),
    }) + b"\n", 0, 0o600)
    _syncdir(state_root)

    def record(phase: str, **kw: object) -> None:
        try:
            _record(journal, phase, **kw)
        except Exception as exc:
            raise _BindJournalUnavailable("SUCCESSOR_JOURNAL_UNAVAILABLE") from exc

    def check_neighbors() -> None:
        _need(snapshot_neighbors() == neighbors, "SUCCESSOR_NEIGHBOR_DRIFT")

    def reconcile() -> None:
        current = _binding_unit(owner)
        _need(current["ActiveState"] in ("active", "inactive", "failed")
              and _unit_file(owner.unit_path) in (prior_unit, candidate_unit)
              and not any(owner.unit in line.split()
                          for line in _ctl("list-jobs", "--no-legend", "--plain").splitlines()),
              "SUCCESSOR_RECONCILIATION_REQUIRED")
        # The candidate can reconcile/clear a technical latch independently.
        # Do not automatically reverse a schema/binding across an unknown
        # changed runtime journal. Preserve the original backup and reconcile.
        _need(_RECOVERY_JOURNAL.read_bytes() == original_journal,
              "SUCCESSOR_RECOVERY_JOURNAL_CHANGED_RECONCILE")

    def admission() -> None:
        reviewed_check()
        reconcile()
        _need(_binding_unit(old_owner) == initial
              and _unit_file(old_owner.unit_path) == prior_unit,
              "SUCCESSOR_ADMISSION_DRIFT")
        dep.verify_loaded(dependency, pid)
        check_neighbors()

    def stopped() -> None:
        reconcile()
        current = _binding_unit(owner)
        _need(current["MainPID"] == "0" and current["ActiveState"] == "inactive",
              "SUCCESSOR_STOP_UNVERIFIED")

    def select(new: bool) -> None:
        stopped()
        desired, expected = ((candidate_unit, prior_unit) if new
                             else (prior_unit, candidate_unit))
        actual = _unit_file(owner.unit_path)
        if not new and actual == desired:
            return  # Already proven predecessor binding; no second write.
        _sealed_successor_unit_replace(
            owner, expected, desired,
            template=git_bytes("show", reviewed_main + ":" + old_owner.prior_fixture),
        )

    def schema(operation: str) -> str:
        if operation in ("apply", "reverse"):
            stopped()
            if operation == "apply":
                reviewed_check()
                check_neighbors()
        return _run_ws_schema_program(old_sql, new_sql, operation, record=record)

    def accept(new: bool) -> dict[str, Any]:
        expected = candidate_unit if new else prior_unit
        selected_root = root if new else old_root
        selected_owner = owner if new else old_owner
        started = time.time() - 1
        deadline = time.monotonic() + 120
        window: float | None = None
        selected_pid = 0
        last, samples = 0, 0
        while time.monotonic() < deadline:
            time.sleep(2)
            current = _binding_unit(selected_owner)
            _need(current["NRestarts"] == "0" and current["NeedDaemonReload"] == "no"
                  and current["FragmentPath"] == str(selected_owner.unit_path)
                  and _unit_file(selected_owner.unit_path) == expected,
                  "SUCCESSOR_RUNTIME_DRIFT")
            if current["ActiveState"] != "active" or current["SubState"] != "running":
                continue
            observed = int(current["MainPID"])
            _need(observed > 0 and selected_pid in (0, observed), "SUCCESSOR_PID_DRIFT")
            selected_pid = observed
            process = Path("/proc") / str(observed)
            _need(_loaded_entry_matches((process / "cmdline").read_bytes(),
                                        selected_root / selected_owner.script_name,
                                        selected_owner.argv)
                  and (process / "cwd").resolve() == selected_root,
                  "SUCCESSOR_RUNTIME_LOADED")
            dep.verify_loaded(dependency, observed)
            check_neighbors()
            try:
                stamp = _successor_observation(
                    _next_monitor_status(selected_owner), release=release,
                    expected_units=expected_units, started=started, previous=last, new=new,
                )
            except RuntimeError:
                window, samples = None, 0
                continue
            if stamp > last:
                samples += 1
                last = stamp
            now = time.monotonic()
            if window is None:
                window = now
            if now - window >= 30 and samples >= 3:
                return {"pid": observed, "samples": samples, "seconds": now - window,
                        "source_commit": commit if new else baseline,
                        "runtime_liveness_verified": True,
                        "runtime_behavior_verified": False}
        raise RuntimeError("SUCCESSOR_RUNTIME_OBSERVATION_TIMEOUT")

    return _switch_prepared_successor(
        record=record, verify_admission=admission, stop=lambda: _ctl("stop", owner.unit),
        verify_stopped=stopped, schema=schema, select=select,
        reload=lambda: _ctl("daemon-reload"), start=lambda: _ctl("start", owner.unit),
        accept=accept, reconcile=reconcile,
    )



def _component_status_request(raw: bytes) -> dict[str, Any]:
    row = json.loads(raw)
    fields = {"schema_version", "operation", "component", "request_commit", "request_sha256"}
    _need(len(raw) <= 4096 and isinstance(row, dict) and set(row) == fields
          and type(row["schema_version"]) is int and row["schema_version"] == 6
          and row["operation"] == "STATUS_SEALED_COMPONENT"
          and isinstance(row["component"], str)
          and row["component"] in registered_component_scope(), "COMPONENT_STATUS_REQUEST")
    for key, size in (("request_commit", 40), ("request_sha256", 64)):
        _need(isinstance(row[key], str)
              and re.fullmatch("[a-f0-9]{" + str(size) + "}", row[key]) is not None,
              "COMPONENT_STATUS_REQUEST_IDENTITY")
    return row


def _ws_status_attempt_chain(
    *, raw: bytes, prepared: bytes, selection: dict[str, Any], plan: dict[str, Any],
    reviewed_main: str, git_bytes: Callable[..., bytes], state_root: Path,
    backup_root: Path, manifest_sha: str | None,
) -> list[dict[str, Any]]:
    """Read fixed historical attempts, without acquiring any repair authority."""
    from component_release_host import _protected

    key = dep.digest(raw)
    prepare_sha = dep.digest(prepared)
    base = "successor-activation-" + key
    attempts: list[dict[str, Any]] = []
    histories: list[list[dict[str, Any]]] = []

    def protected_bytes(path: Path, limit: int) -> bytes:
        info = _protected(path)
        _need(0 < info.st_size <= limit, "COMPONENT_STATUS_ATTEMPT_BOUNDS")
        return path.read_bytes()

    for index, suffix in enumerate(("", ".retry-1", ".actor-repair-1")):
        journal = state_root / (base + suffix + ".jsonl")
        backup = backup_root / (base + suffix)
        if not os.path.lexists(journal):
            _need(not os.path.lexists(backup), "COMPONENT_STATUS_ORPHAN_BACKUP")
            continue
        _need(len(attempts) == index, "COMPONENT_STATUS_ATTEMPT_GAP")
        data = protected_bytes(journal, 1024 * 1024)
        rows = [json.loads(line) for line in data.splitlines()]
        _need(data.endswith(b"\n") and bool(rows)
              and all(isinstance(row, dict) and isinstance(row.get("phase"), str)
                      for row in rows), "COMPONENT_STATUS_ATTEMPT_JOURNAL")
        first = rows[0]
        main = first.get("reviewed_main")
        pid = first.get("prior_pid")
        _need(isinstance(main, str) and re.fullmatch(r"[a-f0-9]{40}", main) is not None
              and first.get("phase") == "SUCCESSOR_ADMISSION"
              and first.get("request_sha256") == key
              and first.get("prepare_request_sha256") == prepare_sha
              and manifest_sha is not None and first.get("manifest_sha256") == manifest_sha
              and first.get("backup") == str(backup)
              and type(pid) is int and pid > 0, "COMPONENT_STATUS_ATTEMPT_IDENTITY")
        assert isinstance(main, str) and isinstance(pid, int) and manifest_sha is not None
        git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
        git_bytes("merge-base", "--is-ancestor", selection["prepare_commit"], main)
        _need(_reviewed_request_bytes(main, dep.digest(raw), git_bytes) == raw,
              "COMPONENT_STATUS_ATTEMPT_SOURCE")
        _protected(backup, directory=True)
        manifest = protected_bytes(backup / "manifest.json", 8 * 1024 * 1024)
        unit = protected_bytes(backup / "candidate.service", 64 * 1024)
        receipt = protected_bytes(backup / "preparation.json", 4096)
        _need(dep.digest(manifest) == manifest_sha
              and dep.digest(protected_bytes(backup / "prior.service", 64 * 1024))
              == plan["prior_unit_sha256"], "COMPONENT_STATUS_ATTEMPT_BACKUP")
        _verify_successor_prepared_receipt(
            selection, prepared, receipt, manifest=manifest, candidate_unit=unit, prior_pid=pid,
        )
        if index:
            previous = attempts[-1]
            git_bytes("merge-base", "--is-ancestor", previous["reviewed_main"], main)
            _need(first.get("prior_read_failure_journal_sha256")
                  == attempts[0]["journal_sha256"]
                  and first.get("ws_resume_protocol") is None,
                  "COMPONENT_STATUS_ATTEMPT_LINK")
            old_sql = git_bytes("show", plan["baseline_commit"] + ":" + _WS_SQL_PATH)
            new_sql = git_bytes("show", plan["source_commit"] + ":" + _WS_SQL_PATH)
            check_sha = dep.digest(
                b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\n"
                b"SET TRANSACTION READ ONLY;\n"
                + _ws_schema_programs(old_sql, new_sql)["check_prior"]
            )
            if index == 1:
                _need(_successor_pre_mutation_retry(
                    histories[0], request_sha=key, prepare_sha=prepare_sha,
                    manifest_sha=manifest_sha, prior_pid=pid, backup=backup_root / base,
                    check_sha=check_sha, reviewed_main=main, git_bytes=git_bytes,
                ) and "prior_actor_denial_sha256" not in first
                    and "management_receipt_seal_sha256" not in first,
                    "COMPONENT_STATUS_RETRY_LINEAGE")
            else:
                proof = _WS_ACTOR_REPAIR
                _need(key == proof["request_sha256"]
                      and attempts[0]["journal_sha256"] == proof["first_failure_sha256"]
                      and previous["journal_sha256"] == proof["denial_sha256"]
                      and first.get("prior_actor_denial_sha256") == proof["denial_sha256"]
                      and first.get("management_receipt_seal_sha256") == proof["management_seal"]
                      and _ws_denied_identity_diagnostic_allowed(
                          histories[1], request_sha=key, prepare_sha=prepare_sha,
                          manifest_sha=manifest_sha, prior_pid=pid,
                          backup=backup_root / (base + ".retry-1"),
                          retry_of=attempts[0]["journal_sha256"], check_sha=check_sha,
                      ), "COMPONENT_STATUS_ACTOR_REPAIR_LINEAGE")
                actor = json.loads(protected_bytes(
                    backup / "migration_actor_repair.json", 64 * 1024,
                ))
                _need(isinstance(actor, dict)
                      and all(actor.get(k) == v for k, v in proof.items())
                      and actor.get("reviewed_main") == main
                      and actor.get("sql_executed") is False
                      and actor.get("activation_authority") is False
                      and dep.digest(protected_bytes(
                          backup / "prior_recovery_journal.json", 1024 * 1024,
                      )) == proof["recovery_journal_sha256"],
                      "COMPONENT_STATUS_ACTOR_REPAIR_RECEIPT")
        else:
            _need(not any(name in first for name in (
                "prior_read_failure_journal_sha256", "prior_actor_denial_sha256",
                "management_receipt_seal_sha256",
            )), "COMPONENT_STATUS_ATTEMPT_LINK")
        histories.append(rows)
        attempts.append({
            "attempt": suffix.lstrip(".") or "initial",
            "reviewed_main": main, "journal_sha256": dep.digest(data),
            "recorded_phase": rows[-1]["phase"], "backup_present": True,
        })
    return attempts


def _component_status_locked(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, source_check: Callable[[], None],
) -> dict[str, Any]:
    """Observation only. A historical acceptance is never a new readiness proof."""
    from component_release_host import _ctl, _protected, _unit

    request = _component_status_request(raw)
    component = request["component"]
    revision, key = request["request_commit"], request["request_sha256"]
    source_check()
    _need(_reviewed_request_bytes(reviewed_main, dep.digest(raw), git_bytes) == raw,
          "COMPONENT_STATUS_SOURCE_DRIFT")
    git_bytes("merge-base", "--is-ancestor", revision, reviewed_main)
    prior = _reviewed_request_bytes(revision, key, git_bytes)
    operation = json.loads(prior).get("operation")
    selection: dict[str, Any] | None = None
    prepared: bytes | None = None
    if operation == "ACTIVATE_SEALED_SUCCESSOR":
        _need(dep.digest(prior) == key, "COMPONENT_STATUS_REQUEST_DIGEST")
        selection, prepared = _selected_successor_preparation(
            prior, reviewed_main=revision, git_bytes=git_bytes,
        )
        plan = _successor_request(prepared)
        prefix = {"EXIT": "exit-successor-",
                  "ENTRY_OBSERVER": ("observer-successor-"
                                     if plan.get("observer_successor_mode") == "RUNNING"
                                     else "observer-recovery-")}.get(
                      plan["component"], "successor-activation-",
                  )
    elif operation == "PREPARE_SEALED_SUCCESSOR":
        _need(dep.digest(prior) == key, "COMPONENT_STATUS_REQUEST_DIGEST")
        plan = _successor_request(prior)
        prefix = "successor-prepare-"
    else:
        members = [part for part in _binding_members(prior) if dep.digest(part) == key]
        _need(len(members) == 1, "COMPONENT_STATUS_REQUEST_DIGEST")
        plan = parse_binding_request(members[0])
        prefix = "dependency-bind-"
    _need(plan["component"] == component, "COMPONENT_STATUS_OWNER")
    root_name, units = registered_component_scope()[component]
    root = _COMPONENTS / root_name / "releases" / plan["source_commit"]
    manifest_name = {
        "MARKET_SOURCE": _NATIVE_MANIFEST,
        "GATEWAY": "GATEWAY_COMPONENT_MANIFEST.json",
    }.get(component, "COMPONENT_MANIFEST.json")
    manifest_path = root / manifest_name
    manifest_sha = None
    if os.path.lexists(manifest_path):
        _protected(root, directory=True)
        _protected(manifest_path)
        _need(manifest_path.stat().st_size <= 8 * 1024 * 1024,
              "COMPONENT_STATUS_MANIFEST_BOUNDS")
        manifest_sha = dep.digest(manifest_path.read_bytes())
    phase = "NOT_STARTED"
    journal_sha = None
    backup_present = False
    attempts: list[dict[str, Any]] | None = None
    if (component == "RUNTIME_RECOVERY_SUPERVISOR" and selection is not None
            and prepared is not None and not _file_successor_plan(plan)):
        attempts = _ws_status_attempt_chain(
            raw=prior, prepared=prepared, selection=selection, plan=plan,
            reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
            backup_root=backup_root, manifest_sha=manifest_sha,
        )
        if attempts:
            effective = attempts[-1]
            phase = effective["recorded_phase"]
            journal_sha = effective["journal_sha256"]
            backup_present = effective["backup_present"]
    elif prefix == "successor-prepare-":
        receipt = state_root / ("successor-" + key + ".json")
        if os.path.lexists(receipt):
            _protected(receipt)
            _need(0 < receipt.stat().st_size <= 4096, "COMPONENT_STATUS_RECEIPT_BOUNDS")
            data = receipt.read_bytes()
            row = json.loads(data)
            _need(row.get("state") == "SEALED_SUCCESSOR_PREPARED"
                  and row.get("request_sha256") == key
                  and row.get("component") == component
                  and row.get("source_commit") == plan["source_commit"]
                  and row.get("manifest_sha256") == manifest_sha, "COMPONENT_STATUS_RECEIPT")
            phase, journal_sha = row["state"], dep.digest(data)
    else:
        journal = state_root / (prefix + key + ".jsonl")
        backup = backup_root / (prefix + key)
        if os.path.lexists(journal):
            _protected(journal)
            _need(0 < journal.stat().st_size <= 8 * 1024 * 1024,
                  "COMPONENT_STATUS_JOURNAL_BOUNDS")
            data = journal.read_bytes()
            rows = [json.loads(line) for line in data.splitlines()]
            _need(data.endswith(b"\n") and bool(rows)
                  and all(isinstance(row, dict) for row in rows)
                  and rows[0].get("request_sha256") == key
                  and rows[0].get("reviewed_main") == revision
                  and isinstance(rows[-1].get("phase"), str),
                  "COMPONENT_STATUS_JOURNAL")
            phase, journal_sha = rows[-1]["phase"], dep.digest(data)
            if os.path.lexists(backup):
                _protected(backup, directory=True)
                backup_present = True
    # Do not disclose raw ExecStart, environment, account or journal payloads.
    observed = {}
    for unit in units:
        state = _unit(unit)
        pid = int(state["MainPID"])
        running = state["ActiveState"] == "active" and state["SubState"] == "running"
        root_matches = False
        if running and pid > 0:
            try:
                root_matches = (Path("/proc") / str(pid) / "cwd").resolve(strict=True) == root
            except OSError:
                root_matches = False
        _need(_unit(unit) == state, "COMPONENT_STATUS_PROCESS_DRIFT")
        observed[unit] = {
            "active_state": state["ActiveState"], "sub_state": state["SubState"],
            "pid": pid, "restarts": int(state["NRestarts"]),
            "requested_root_matches": root_matches,
        }
    pending = any(set(line.split()) & set(units)
                  for line in _ctl("list-jobs", "--no-legend", "--plain").splitlines())
    source_check()
    return {
        "component": component, "source_commit": plan["source_commit"],
        "request_commit": revision, "request_sha256": key,
        "manifest_sha256": manifest_sha, "journal_sha256": journal_sha,
        "recorded_phase": phase, "backup_present": backup_present,
        "manager_job_pending": pending, "units": observed,
        **({"attempts": attempts, "effective_attempt": (
            attempts[-1]["attempt"] if attempts else None
        )} if attempts is not None else {}),
        "runtime_behavior": "NOT_CHECKED_HERE", "activation_authority": False,
    }


def component_status(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path,
    lock_path: Path,
) -> str:
    from component_release_host import _protected

    _component_status_request(raw)
    _need(os.geteuid() == 0, "COMPONENT_STATUS_ACTOR")
    _protected(state_root, directory=True)
    _protected(backup_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        row = _component_status_locked(
            raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, state_root=state_root, backup_root=backup_root,
        )
        print("COMPONENT_STATUS=" + dep.canonical(row).decode("ascii"))
        return "COMPONENT_STATUS_OBSERVED"
    finally:
        os.close(fd)



def bind_dependency(raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
                    source_check: Callable[[], None], state_root: Path,
                    backup_root: Path, lock_path: Path,
                    compatibility_check: Callable[[str, str, str], None] | None = None,
                    observer_admission: Callable[..., dict[str, str]] | None = None,
                    registry_evidence: Callable[..., Any] | None = None) -> str:
    """One reviewed group, one lock and immutable dependency proof.

    Child scopes remain separate transactions. On interruption, the existing
    child journal decides whether a child is already accepted or needs
    reconciliation. No restart/retry of an uncertain or rolled-back child.
    """
    from component_release_host import _protected

    selection = json.loads(raw)
    _need(registry_evidence is None or (
        isinstance(selection, dict) and selection.get("operation") == "ACTIVATE_SEALED_SUCCESSOR"
    ), "BIND_REGISTRY_OPERATION_SCOPE")
    if isinstance(selection, dict) and selection.get("operation") == "STATUS_SEALED_COMPONENT":
        return component_status(
            raw, reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
            state_root=state_root, backup_root=backup_root, lock_path=lock_path,
        )
    if isinstance(selection, dict) and selection.get("operation") == "PREPARE_SEALED_SUCCESSOR":
        return prepare_sealed_successor(
            raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, state_root=state_root, lock_path=lock_path,
            backup_root=backup_root,
        )
    if isinstance(selection, dict) and selection.get("operation") == "ACTIVATE_SEALED_SUCCESSOR":
        return activate_sealed_successor(
            raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, state_root=state_root,
            backup_root=backup_root, lock_path=lock_path,
            **({"ordinary_compatibility": compatibility_check} if compatibility_check else {}),
            **({"observer_admission": observer_admission} if observer_admission else {}),
            **({"registry_evidence": registry_evidence} if registry_evidence else {}),
        )
    members = _binding_members(raw)
    _need(os.geteuid() == 0, "BIND_ROOT_ACTOR")
    _protected(state_root, directory=True)
    _protected(backup_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def reviewed_check() -> None:
            source_check()
            _need(git_bytes("show", reviewed_main + ":" + _REQUEST) == raw,
                  "BIND_REQUEST_DRIFT")

        reviewed_check()
        digest = parse_binding_request(members[0])["dependency_digest"]
        dependency = _verify_binding_dependency(state_root, digest)
        results: list[dict[str, str]] = []
        for member in members:
            if parse_binding_request(member)["component"] == "PRIVATE_RUNTIME":
                status = _bind_private_dependency_locked(
                    member, entry_sub_raw=members[1], reviewed_main=reviewed_main,
                    git_bytes=git_bytes, source_check=reviewed_check, state_root=state_root,
                    backup_root=backup_root, dependency=dependency,
                )
            elif parse_binding_request(member)["component"] == "MARKET_SOURCE":
                status = _bind_native_dependency_locked(
                    member, reviewed_main=reviewed_main, git_bytes=git_bytes,
                    source_check=reviewed_check, state_root=state_root,
                    backup_root=backup_root, dependency=dependency,
                )
            elif parse_binding_request(member)["component"] == "ENTRY_OBSERVER":
                observer = _load_observer_dependency(reviewed_main, git_bytes, state_root)
                status = observer.bind_locked(
                    member, reviewed_main=reviewed_main, git_bytes=git_bytes,
                    source_check=reviewed_check, state_root=state_root,
                    backup_root=backup_root, dependency=dependency,
                )
            elif parse_binding_request(member)["component"] == "GATEWAY":
                gateway = _load_gateway_dependency(reviewed_main, git_bytes, state_root)
                status = gateway.bind_locked(
                    member, reviewed_main=reviewed_main, git_bytes=git_bytes,
                    source_check=reviewed_check, state_root=state_root,
                    backup_root=backup_root, dependency=dependency,
                )
            else:
                status = _bind_dependency_locked(
                    member, reviewed_main=reviewed_main, git_bytes=git_bytes,
                    source_check=reviewed_check, state_root=state_root,
                    backup_root=backup_root, dependency=dependency,
                )
            if (status == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
                    and len(members) == 1 and parse_binding_request(member)["component"] == "EXIT"):
                return status
            _need(status in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ALREADY_ACCEPTED"),
                  "BIND_BATCH_CHILD_NOT_ACCEPTED")
            results.append({"component": parse_binding_request(member)["component"],
                            "request_sha256": dep.digest(member), "status": status})
        if len(members) > 1:
            reviewed_check()
            _binding_batch_receipt(state_root, raw, results)
        if any(x["status"] == "COMPONENT_RUNTIME_ACCEPTED" for x in results):
            return "COMPONENT_RUNTIME_ACCEPTED"
        return "COMPONENT_ALREADY_ACCEPTED"
    finally:
        os.close(fd)


def _load_observer_dependency(reviewed_main: str, git_bytes: Callable[..., bytes],
                              state_root: Path) -> Any:
    from component_release_host import _component_closure_matches, _protected, _write

    closure = Path(__file__).resolve().parent
    _need(_component_closure_matches(closure, state_root), "BIND_OBSERVER_MANAGEMENT_CLOSURE")
    _protected(closure, directory=True)
    name = "component_dependency_observer"
    path = closure / (name + ".py")
    data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
    _need(0 < len(data) <= 1024 * 1024, "BIND_OBSERVER_MODULE_IDENTITY")
    if name in sys.modules:
        module = sys.modules[name]
        _protected(path)
        _need(Path(module.__file__).resolve() == path and path.read_bytes() == data,
              "BIND_OBSERVER_MODULE_IDENTITY")
        return module
    compile(data, name, "exec")
    _write(path, data, 0, 0o400)
    module = importlib.import_module(name)
    _need(Path(module.__file__).resolve() == path, "BIND_OBSERVER_MODULE_ORIGIN")
    return module


def _load_gateway_dependency(reviewed_main: str, git_bytes: Callable[..., bytes],
                             state_root: Path) -> Any:
    from component_release_host import _component_closure_matches, _protected, _write

    closure = Path(__file__).resolve().parent
    _need(_component_closure_matches(closure, state_root), "BIND_GATEWAY_MANAGEMENT_CLOSURE")
    _protected(closure, directory=True)
    name = "component_dependency_gateway"
    path = closure / (name + ".py")
    data = git_bytes("show", reviewed_main + ":operations/infrastructure/" + name + ".py")
    _need(0 < len(data) <= 1024 * 1024, "BIND_GATEWAY_MODULE_IDENTITY")
    if name in sys.modules:
        module = sys.modules[name]
        _protected(path)
        _need(Path(module.__file__).resolve() == path and path.read_bytes() == data,
              "BIND_GATEWAY_MODULE_IDENTITY")
        return module
    compile(data, name, "exec")
    _write(path, data, 0, 0o400)
    module = importlib.import_module(name)
    _need(Path(module.__file__).resolve() == path, "BIND_GATEWAY_MODULE_ORIGIN")
    return module


def _loaded_entry_matches(raw: bytes, script: Path, argv: tuple[str, ...]) -> bool:
    """Linux procfs cmdline is NUL-separated, including the final terminator."""
    args = raw.split(b"\0")
    tail = [str(script).encode(), *(arg.encode("ascii") for arg in argv), b""]
    return args[-len(tail):] == tail


# Native MarketSource: keep the accepted mixed source/venv artifact intact.
# These verifiers are read-only; no session creation, repair, or release admission.
_NATIVE_UNIT = "cripta-native-public-trade-source.service"
_NATIVE_ENTRY = "operations/monitoring/native_public_trade_source.py"
_NATIVE_SYMBOLS = frozenset({"APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"})
_NATIVE_MANIFEST = "COMPONENT_SOURCE_MANIFEST.json"
_NATIVE_ID = "ms-bybit-mainnet-public-v1"


def _parse_native_dependency_request(raw: bytes) -> dict[str, Any]:
    """Fixed same-source native request; no caller-selected paths or units."""
    row = json.loads(raw)
    required = {
        "schema_version", "operation", "component", "dependency_digest",
        "source_commit", "source_sha256", "source_manifest_sha256",
        "source_tree_sha256", "source_entry_count", "prior_unit_sha256",
    }
    _need(len(raw) <= 4096 and isinstance(row, dict)
          and set(row) in (required, required | {"retry_of", "retry_reviewed_main"})
          and type(row["schema_version"]) is int and row["schema_version"] == 6
          and row["operation"] == "BIND_SEALED_DEPENDENCY_MARKET_SOURCE"
          and row["component"] == "MARKET_SOURCE"
          and type(row["source_entry_count"]) is int
          and row["source_entry_count"] > 0, "BIND_NATIVE_REQUEST")
    for key, length in (
        ("source_commit", 40), ("source_sha256", 64), ("dependency_digest", 64),
        ("source_manifest_sha256", 64), ("source_tree_sha256", 64),
        ("prior_unit_sha256", 64),
    ):
        _need(isinstance(row[key], str)
              and re.fullmatch("[a-f0-9]{" + str(length) + "}", row[key]) is not None,
              "BIND_NATIVE_REQUEST_IDENTITY")
    if "retry_of" in row:
        for key, length in (("retry_of", 64), ("retry_reviewed_main", 40)):
            _need(isinstance(row[key], str)
                  and re.fullmatch("[a-f0-9]{" + str(length) + "}", row[key]) is not None,
                  "BIND_NATIVE_RETRY_IDENTITY")
    return row


def _native_tree(root: Path, *, uid: int, gid: int) -> tuple[str, int]:
    """Reproduce the recovery-v2 physical digest, including old venv bytes."""
    import hashlib

    def sealed(path: Path, info: os.stat_result) -> None:
        mode = stat.S_IMODE(info.st_mode)
        _need(info.st_uid == uid and info.st_gid == gid
              and (stat.S_ISLNK(info.st_mode) or (
                  stat.S_ISDIR(info.st_mode) and mode == 0o550
              ) or (stat.S_ISREG(info.st_mode) and mode in (0o440, 0o550)
                    and info.st_nlink == 1)), "BIND_NATIVE_TREE_OWNER:" + path.name)

    _need(root.resolve() == root, "BIND_NATIVE_ROOT_PATH")
    root_info = root.lstat()
    _need(stat.S_ISDIR(root_info.st_mode), "BIND_NATIVE_ROOT_TYPE")
    sealed(root, root_info)
    h = hashlib.sha256()
    total = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        files.sort()
        for name in dirs + files:
            p = Path(directory) / name
            rel = p.relative_to(root).as_posix()
            info = p.lstat()
            sealed(p, info)
            if rel == _NATIVE_MANIFEST:
                _need(stat.S_ISREG(info.st_mode), "BIND_NATIVE_MANIFEST_TYPE")
                continue
            if stat.S_ISDIR(info.st_mode):
                kind, detail = "D", ""
            elif stat.S_ISREG(info.st_mode):
                kind, detail = "F", dep._file_digest(p)
            elif stat.S_ISLNK(info.st_mode):
                kind, detail = "L", os.readlink(p)
                _need(rel.startswith(".venv/") and (
                    detail == "/usr/bin/python3" or (
                        not Path(detail).is_absolute()
                        and (p.parent / detail).absolute().is_relative_to(root)
                        and ".." not in Path(detail).parts
                    )), "BIND_NATIVE_TREE_LINK")
            else:
                raise RuntimeError("BIND_NATIVE_TREE_SPECIAL")
            h.update(json.dumps(
                [rel, kind, stat.S_IMODE(info.st_mode),
                 info.st_size if kind == "F" else 0, detail],
                separators=(",", ":"), ensure_ascii=True,
            ).encode("utf-8") + b"\n")
            total += 1
    return h.hexdigest(), total


def _native_artifact(root: Path, plan: dict[str, Any], *, uid: int = 0,
                     gid: int | None = None) -> tuple[bytes, bytes]:
    """Bind the full historical mixed artifact, never reconstruct from HEAD."""
    if gid is None:
        gid = grp.getgrnam("cripta").gr_gid
    info = (root / _NATIVE_MANIFEST).lstat()
    _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
          and info.st_uid == uid and info.st_gid == gid
          and stat.S_IMODE(info.st_mode) == 0o440
          and 0 < info.st_size <= 16384, "BIND_NATIVE_MANIFEST_IDENTITY")
    raw = (root / _NATIVE_MANIFEST).read_bytes()
    _need(dep.digest(raw) == plan["source_manifest_sha256"], "BIND_NATIVE_MANIFEST_DIGEST")
    manifest = json.loads(raw)
    _need(manifest["schema"] == "MARKET_SOURCE_COMPONENT_865_RECOVERY_V2"
          and manifest["source_commit"] == plan["source_commit"]
          and manifest["content_tree_sha256"] == plan["source_tree_sha256"]
          and type(manifest["content_entry_count"]) is int
          and manifest["content_entry_count"] == plan["source_entry_count"],
          "BIND_NATIVE_MANIFEST_SCOPE")
    _need(_native_tree(root, uid=uid, gid=gid) == (
        plan["source_tree_sha256"], plan["source_entry_count"],
    ), "BIND_NATIVE_TREE_DIGEST")
    _need((root / "INSTALLED_COMMIT").read_text().strip() == plan["source_commit"]
          and dep._file_digest(root / _NATIVE_ENTRY) == plan["source_sha256"],
          "BIND_NATIVE_SOURCE_IDENTITY")
    prior = (root / "pinned-market-source.service").read_bytes()
    _need(dep.digest(prior) == manifest["candidate_unit_sha256"]
          == plan["prior_unit_sha256"], "BIND_NATIVE_UNIT_DIGEST")
    return raw, prior


_NATIVE_DB_PROBE = r'''
import json,sys,psycopg
previous=sys.argv[1] or None
previous_publication_id=int(sys.argv[2]) if sys.argv[2] else None
with psycopg.connect(
    "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    options="-c default_transaction_read_only=on -c statement_timeout=7000",
) as db:
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    assert db.execute("SELECT current_user,current_database(),"
        "current_setting('transaction_read_only')").fetchone()==("cripta","cripta","on")
    source="ms-bybit-mainnet-public-v1"
    key="cripta:market-source:native-public-trade:one-producer:v1"
    sessions=db.execute("""SELECT source_session_id,producer_release_commit,state,
        subscribed_at,last_accepted_at,ended_at FROM analytics.native_public_trade_source_sessions
        WHERE market_source_id=%s AND state='ACTIVE' LIMIT 2""",(source,)).fetchall()
    locks=db.execute("""SELECT count(*) FROM pg_locks WHERE locktype='advisory'
        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND classid=((hashtextextended(%s,0)>>32)&4294967295)::oid
        AND objid=(hashtextextended(%s,0)&4294967295)::oid AND objsubid=1
        AND mode='ExclusiveLock' AND granted""",(key,key)).fetchone()[0]
    def session(row):
        if row is None:
            return None
        return dict(zip(("session","commit","state","opened","last","ended"),row))
    def cursors(epoch):
        return {r[0]:list(r[1:]) for r in db.execute("""SELECT external_symbol,
            frame_number,frame_index,exchange_sequence,exec_id,accepted_at
            FROM analytics.native_public_trade_source_cursors
            WHERE source_session_id=%s AND market_source_id=%s""",(epoch,source)).fetchall()}
    def publication(epoch, exact_id=None):
        query="""SELECT publication_id,producer_release_commit,as_of_second,
            publication_status FROM analytics.market_publications
            WHERE market_source_id=%s AND source_session_id=%s"""
        if exact_id is None:
            row=db.execute(query+" ORDER BY as_of_second DESC LIMIT 1",(source,epoch)).fetchone()
        else:
            row=db.execute(query+" AND publication_id=%s",(source,epoch,exact_id)).fetchone()
        return dict(zip(("id","commit","at","status"),row)) if row else None
    active=session(sessions[0]) if len(sessions)==1 else None
    old=session(db.execute("""SELECT source_session_id,producer_release_commit,state,
        subscribed_at,last_accepted_at,ended_at FROM analytics.native_public_trade_source_sessions
        WHERE market_source_id=%s AND source_session_id=%s""",(source,previous)).fetchone()
        ) if previous else None
    print(json.dumps({"active_count":len(sessions),"locks":locks,"active":active,
        "cursors":cursors(active["session"]) if active else {},
        "publication":publication(active["session"]) if active else None,
        "previous":old,"previous_cursors":cursors(previous) if old else {},
        "previous_publication":publication(previous,previous_publication_id) if old else None},
        default=lambda v:v.isoformat(),sort_keys=True))
'''


def _native_db(dependency: Path, previous: str | None = None, *,
               previous_publication_id: int | None = None) -> dict[str, Any]:
    _need(previous is None or re.fullmatch(r"[0-9a-f]{32}", previous) is not None,
          "BIND_NATIVE_SESSION_ID")
    _need(previous_publication_id is None or (previous is not None
          and type(previous_publication_id) is int and previous_publication_id > 0),
          "BIND_NATIVE_PUBLICATION_ID")
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=20", "/usr/bin/env",
        "PYTHONPATH=" + str(dependency / "usr/lib/python3.12/site-packages"),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", _NATIVE_DB_PROBE,
        previous or "", str(previous_publication_id) if previous_publication_id is not None else "",
    ], capture_output=True, text=True, timeout=25,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0, "BIND_NATIVE_DB")
    value = json.loads(result.stdout)
    _need(isinstance(value, dict), "BIND_NATIVE_DB")
    return value


def _native_time(value: Any) -> float:
    from datetime import timedelta

    _need(isinstance(value, str), "BIND_NATIVE_TIME")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise RuntimeError("BIND_NATIVE_TIME") from None
    _need(parsed.utcoffset() == timedelta(0), "BIND_NATIVE_TIME")
    return parsed.timestamp()


def _native_sample(row: dict[str, Any], *, commit: str, now: float,
                   session: str | None = None) -> dict[str, Any]:
    """Proof of one current producer and its own five-symbol publication.

    WATERMARKS_ONLY is a source fact, not a consumer or financial READY claim.
    """
    active = row.get("active")
    _need(row.get("active_count") == row.get("locks") == 1
          and isinstance(active, dict) and active.get("state") == "ACTIVE"
          and active.get("commit") == commit and active.get("ended") is None
          and isinstance(active.get("session"), str)
          and re.fullmatch(r"[0-9a-f]{32}", active["session"]) is not None
          and (session is None or active["session"] == session), "BIND_NATIVE_OWNER")
    opened = _native_time(active["opened"])
    _need("last" in active, "BIND_NATIVE_TIME")
    if active["last"] is None:
        # _session_start commits ACTIVE before the first accepted native frame.
        # This is pending only at startup, never a successful runtime sample.
        _need(row.get("cursors") == {}, "BIND_NATIVE_FIRST_EVENT_INCONSISTENT")
        raise RuntimeError("COMPONENT_DEPENDENCY_PREPARE_BIND_NATIVE_FIRST_EVENT_PENDING")
    latest = _native_time(active["last"])
    _need(opened <= latest and -2 <= now - latest < 90, "BIND_NATIVE_FRESHNESS")
    cursors = row.get("cursors")
    _need(isinstance(cursors, dict) and set(cursors) == _NATIVE_SYMBOLS,
          "BIND_NATIVE_CURSOR_SET")
    for cursor in cursors.values():
        _need(isinstance(cursor, list) and len(cursor) == 5
              and all(type(x) is int for x in cursor[:3])
              and cursor[0] > 0 and cursor[1] >= 0 and cursor[2] >= 0
              and isinstance(cursor[3], str) and bool(cursor[3]), "BIND_NATIVE_CURSOR")
        accepted = _native_time(cursor[4])
        _need(opened <= accepted <= latest and -2 <= now - accepted < 90,
              "BIND_NATIVE_CURSOR_FRESHNESS")
    pub = row.get("publication")
    _need(isinstance(pub, dict) and type(pub.get("id")) is int and pub["id"] > 0
          and pub.get("commit") == commit and pub.get("status") == "WATERMARKS_ONLY",
          "BIND_NATIVE_PUBLICATION")
    published = _native_time(pub["at"])
    _need(opened <= published <= now + 2 and now - published < 90,
          "BIND_NATIVE_PUBLICATION_FRESHNESS")
    return {"session": active["session"], "opened": opened,
            "last": latest, "cursors": cursors, "publication": pub}


def _native_progress(before: dict[str, Any], after: dict[str, Any],
                     *, require_progress: bool = False) -> None:
    _need(before["session"] == after["session"]
          and before["opened"] == after["opened"]
          and after["last"] >= before["last"], "BIND_NATIVE_SESSION_DRIFT")
    for symbol in _NATIVE_SYMBOLS:
        old, new = before["cursors"][symbol], after["cursors"][symbol]
        _need(tuple(new[:2]) >= tuple(old[:2])
              and _native_time(new[4]) >= _native_time(old[4])
              and (tuple(new[:2]) != tuple(old[:2]) or new == old),
              "BIND_NATIVE_CURSOR_REGRESSION")
        if require_progress:
            _need(tuple(new[:2]) > tuple(old[:2]), "BIND_NATIVE_CURSOR_NO_PROGRESS")
    old, new = before["publication"], after["publication"]
    _need(new["id"] >= old["id"]
          and _native_time(new["at"]) >= _native_time(old["at"])
          and (new["id"] != old["id"] or new == old), "BIND_NATIVE_PUBLICATION_REGRESSION")
    if require_progress:
        _need(new["id"] > old["id"], "BIND_NATIVE_PUBLICATION_NO_PROGRESS")


def _native_gap(row: dict[str, Any], before: dict[str, Any], *, commit: str,
                require_stopped: bool) -> dict[str, Any]:
    """Terminal prior epoch with retained evidence, never an inferred GAP."""
    old = row.get("previous")
    _need(isinstance(old, dict) and old.get("session") == before["session"]
          and old.get("commit") == commit and old.get("state") == "GAP"
          and _native_time(old["opened"]) == before["opened"]
          and _native_time(old["ended"]) >= _native_time(old["last"]) >= before["last"],
          "BIND_NATIVE_TERMINAL_GAP")
    terminal = {"session": old["session"], "opened": before["opened"],
                "last": _native_time(old["last"]), "cursors": row["previous_cursors"],
                "publication": row["previous_publication"]}
    _need(set(terminal["cursors"]) == _NATIVE_SYMBOLS
          and isinstance(terminal["publication"], dict)
          and terminal["publication"]["commit"] == commit, "BIND_NATIVE_HISTORY")
    _native_progress(before, terminal)
    if require_stopped:
        _need(row.get("active_count") == row.get("locks") == 0
              and row.get("active") is None, "BIND_NATIVE_WRITER_NOT_STOPPED")
    return terminal


def _native_successor(
    row: dict[str, Any], terminal: dict[str, Any], *, commit: str, now: float,
    prior_commit: str | None = None,
) -> dict[str, Any]:
    """A source transition creates a new epoch, not synthetic continuity.

    Compare against the durable stopped snapshot, not a pre-stop cursor that
    could have advanced while systemd was shutting down. Use the same check
    when restarting the old binding after a failed candidate.
    """
    preserved = _native_gap(
        row, terminal, commit=prior_commit if prior_commit is not None else commit,
        require_stopped=False,
    )
    _need(preserved == terminal, "BIND_NATIVE_TERMINAL_HISTORY_DRIFT")
    current = _native_sample(row, commit=commit, now=now)
    ended = _native_time(row["previous"]["ended"])
    _need(current["session"] != terminal["session"]
          and current["opened"] >= ended, "BIND_NATIVE_SUCCESSOR_EPOCH")
    _need(current["publication"]["id"] > terminal["publication"]["id"]
          and _native_time(current["publication"]["at"]) >=
              _native_time(terminal["publication"]["at"]),
          "BIND_NATIVE_SUCCESSOR_PUBLICATION")
    return current



def _native_stability_sample(
    row: dict[str, Any], terminal: dict[str, Any], previous: dict[str, Any], *,
    terminal_ended: str, commit: str, now: float, prior_commit: str | None = None,
) -> dict[str, Any]:
    """After strict successor admission, retain the durable old publication proof.

    The existing hot retention deletes unpinned publications after 15 minutes.
    A 30-minute acceptance must not require the old publication to stay hot.
    This does not relax initial successor admission or terminal cursor identity,
    and does not authorize deletion or infer that retention actually ran.
    """
    old = row.get("previous")
    _need(isinstance(old, dict) and old.get("session") == terminal["session"]
          and old.get("commit") == (prior_commit if prior_commit is not None else commit)
          and old.get("state") == "GAP"
          and _native_time(old["opened"]) == terminal["opened"]
          and _native_time(old["last"]) == terminal["last"]
          and old.get("ended") == terminal_ended
          and _native_time(terminal_ended) >= terminal["last"]
          and row.get("previous_cursors") == terminal["cursors"],
          "BIND_NATIVE_TERMINAL_HISTORY_DRIFT")
    old_pub = row.get("previous_publication")
    if old_pub is None:
        # The sealed stopped snapshot and strict successor receipt already
        # proved this row. Absence before its existing retention horizon is
        # unexpected. Never manufacture a live publication from this receipt.
        _need(now - _native_time(terminal["publication"]["at"]) > 15 * 60,
              "BIND_NATIVE_TERMINAL_PUBLICATION_MISSING_EARLY")
    else:
        _need(old_pub == terminal["publication"], "BIND_NATIVE_TERMINAL_HISTORY_DRIFT")
    current = _native_sample(row, commit=commit, now=now, session=previous["session"])
    _need(current["session"] != terminal["session"]
          and current["opened"] >= _native_time(terminal_ended)
          and current["publication"]["id"] > terminal["publication"]["id"],
          "BIND_NATIVE_SUCCESSOR_EPOCH")
    _native_progress(previous, current)
    return current



_NATIVE_RETENTION_TIMER = "cripta-market-hot-retention.timer"
_NATIVE_RETENTION_SERVICE = "cripta-market-hot-retention.service"


def _native_retention_scope(source: dict[str, str], timer: dict[str, str],
                            job: dict[str, str]) -> None:
    """Read-only admission of the existing physical stop/start relationship.

    This is not authorization to stop the timer or the running maintenance
    job. No timer is admitted as an ordinary process restart dependent.
    The enclosing transition must coordinate and journal the exact timer
    drain/restore separately before it can switch the producer binding.
    """
    _need(source.get("Id") == _NATIVE_UNIT
          and source.get("ConsistsOf", "").split() == [_NATIVE_RETENTION_TIMER]
          and _NATIVE_RETENTION_TIMER in source.get("Wants", "").split()
          and timer.get("Id") == _NATIVE_RETENTION_TIMER
          and timer.get("PartOf", "").split() == [_NATIVE_UNIT]
          and timer.get("Triggers", "").split() == [_NATIVE_RETENTION_SERVICE]
          and timer.get("UnitFileState") == "disabled"
          and job.get("Id") == _NATIVE_RETENTION_SERVICE
          and job.get("UnitFileState") == "disabled",
          "BIND_NATIVE_RETENTION_SCOPE")
    _need(timer.get("ActiveState") == "active"
          and timer.get("SubState") in ("waiting", "running", "elapsed")
          and timer.get("Job") in ("", "0"), "BIND_NATIVE_RETENTION_TIMER_STATE")
    _need(job.get("ActiveState") == "inactive"
          and job.get("SubState") == "dead"
          and job.get("Job") in ("", "0"), "BIND_NATIVE_RETENTION_JOB_ACTIVE")


def _native_retention_drained(timer: dict[str, str], job: dict[str, str]) -> None:
    """Prove drain; absence of a running timer alone is not sufficient."""
    _need(timer.get("Id") == _NATIVE_RETENTION_TIMER
          and timer.get("ActiveState") == "inactive"
          and timer.get("SubState") == "dead"
          and timer.get("UnitFileState") == "disabled"
          and timer.get("Job") in ("", "0")
          and job.get("Id") == _NATIVE_RETENTION_SERVICE
          and job.get("ActiveState") == "inactive"
          and job.get("SubState") == "dead"
          and job.get("UnitFileState") == "disabled"
          and job.get("Job") in ("", "0"), "BIND_NATIVE_RETENTION_DRAIN_UNVERIFIED")



def _native_retention_topology(source: dict[str, str], timer: dict[str, str],
                               job: dict[str, str]) -> None:
    """Only the exact disabled timer may be drained; never stop its worker."""
    for fields, unit, edges in (
        (source, _NATIVE_UNIT, {"ConsistsOf": _NATIVE_RETENTION_TIMER}),
        (timer, _NATIVE_RETENTION_TIMER, {"PartOf": _NATIVE_UNIT}),
        (job, _NATIVE_RETENTION_SERVICE, {}),
    ):
        _need(fields.get("Id") == unit
              and all(fields.get(key) == edges.get(key, "") for key in _STOP_EDGES),
              "BIND_NATIVE_RETENTION_STOP_GRAPH")
    _need(_NATIVE_RETENTION_TIMER in source.get("Wants", "").split()
          and timer.get("Triggers", "").split() == [_NATIVE_RETENTION_SERVICE]
          and timer.get("UnitFileState") == job.get("UnitFileState") == "disabled"
          and job.get("ActiveState") in ("inactive", "activating", "active", "deactivating")
          and source.get("Job") in ("", "0")
          and timer.get("Job") in ("", "0")
          and timer.get("ActiveState") in ("active", "inactive"),
          "BIND_NATIVE_RETENTION_SCOPE")


def _native_retention_read() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    from component_release_host import _ctl

    def read(unit: str) -> dict[str, str]:
        keys = ("Id", "Wants", "Triggers", "ActiveState", "SubState", "Job",
                "UnitFileState", *_STOP_EDGES)
        raw = _ctl("show", unit, *(part for key in keys for part in ("-p", key)))
        fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        _need(set(fields) == set(keys), "BIND_NATIVE_RETENTION_READ")
        return fields

    source, timer, job = (read(unit) for unit in (
        _NATIVE_UNIT, _NATIVE_RETENTION_TIMER, _NATIVE_RETENTION_SERVICE,
    ))
    _native_retention_topology(source, timer, job)
    return source, timer, job


def _native_retention_drain(
    record: Callable[..., None], *, deadline: float, expected_active: bool | None = None,
) -> None:
    from component_release_host import _ctl

    _, timer, _ = _native_retention_read()
    if expected_active is not None:
        _need((timer["ActiveState"] == "active") is expected_active,
              "SUCCESSOR_NATIVE_EARLY_TIMER_UNKNOWN")
    if timer["ActiveState"] == "active":
        record("NATIVE_RETENTION_TIMER_STOP_INTENT")
        _ctl("stop", _NATIVE_RETENTION_TIMER)
    while True:
        _, timer, job = _native_retention_read()
        _need(timer["ActiveState"] == "inactive" and timer["SubState"] == "dead",
              "BIND_NATIVE_RETENTION_TIMER_NOT_STOPPED")
        if job["ActiveState"] == "inactive" and job["Job"] in ("", "0"):
            _native_retention_drained(timer, job)
            record("NATIVE_RETENTION_DRAINED")
            return
        _need(time.monotonic() < deadline, "BIND_NATIVE_RETENTION_DRAIN_TIMEOUT")
        time.sleep(2)


def _native_retention_restored() -> None:
    _, timer, _ = _native_retention_read()
    _need(timer["ActiveState"] == "active"
          and timer["SubState"] in ("waiting", "running", "elapsed"),
          "BIND_NATIVE_RETENTION_RESTORE")


_NATIVE_IMPORT = r"""
import json,runpy,socket,sys
from pathlib import Path
import psycopg,websocket
def blocked(*args,**kwargs):
    raise RuntimeError('NATIVE_IMPORT_SIDE_EFFECT')
socket.socket.connect=blocked
socket.create_connection=blocked
psycopg.connect=blocked
psycopg.Connection.connect=blocked
root,site=map(Path,sys.argv[1:3])
for mod in (psycopg,websocket):
    assert Path(mod.__file__).resolve() == site / mod.__name__ / "__init__.py"
m=runpy.run_path(str(root/'operations/monitoring/native_public_trade_source.py'),
                 run_name='dependency_import_probe')
assert callable(m['main']) and callable(m['_persist_frame'])
for name,mod in tuple(sys.modules.items()):
    if name.startswith('bybit_workbench') and getattr(mod,'__file__',None):
        assert Path(mod.__file__).resolve().is_relative_to(root/'src')
print(json.dumps({'python':list(sys.version_info[:3]),'pq':psycopg.pq.version(),
                  'psycopg':psycopg.__version__,'websocket':websocket.__version__}))
"""


def _native_import_parity(root: Path, dependency: Path, commit: str) -> None:
    _need(dep._file_digest(root / ".venv/bin/python") ==
          dep._file_digest(dependency / dep._PYTHON), "BIND_NATIVE_RESTART_PYTHON")
    # The retained P90_MINIMAL artifact uses a system-site-packages venv.
    # psycopg/websocket are distro packages, not private wheel copies.
    # This exception is only the reviewed predecessor import origin; the
    # selected dependency closure must still load both from its sealed site.
    cfg = (root / ".venv/pyvenv.cfg").read_text().splitlines()
    _need([line for line in cfg if line.startswith("include-system-site-packages")] ==
          ["include-system-site-packages = true"], "BIND_NATIVE_PRIOR_VENV_MODE")
    _need(_native_import_snapshot(root, dependency, commit, candidate=False) ==
          _native_import_snapshot(root, dependency, commit, candidate=True),
          "BIND_NATIVE_IMPORT_ABI_PARITY")


def _native_import_snapshot(
    root: Path, dependency: Path, commit: str, *, candidate: bool,
) -> dict[str, Any]:
    site = (dependency / "usr/lib/python3.12/site-packages" if candidate
            else Path("/usr/lib/python3/dist-packages"))
    python = dependency / dep._LAUNCHER if candidate else root / ".venv/bin/python"
    paths = [str(root / "src"), str(root)]
    if candidate:
        paths.append(str(site))
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=PrivateTmp=yes",
        "--property=PrivateNetwork=yes", "--property=TimeoutStartSec=25",
        "--property=WorkingDirectory=" + str(root), "/usr/bin/env",
        "PYTHONPATH=" + ":".join(paths), "PYTHONNOUSERSITE=1",
        "CRIPTA_RELEASE_COMMIT=" + commit, str(python), "-B",
        *(["-S", "-P"] if candidate else []), "-c", _NATIVE_IMPORT,
        str(root), str(site),
    ], capture_output=True, text=True, timeout=30,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    stage = "CANDIDATE" if candidate else "PRIOR"
    _need(result.returncode == 0 and len(result.stdout) <= 8192,
          "BIND_NATIVE_IMPORT_" + stage)
    row = json.loads(result.stdout)
    _need(isinstance(row, dict) and set(row) == {"python", "pq", "psycopg", "websocket"}
          and row["python"][:2] == [3, 12] and type(row["pq"]) is int
          and row["pq"] > 0, "BIND_NATIVE_IMPORT_RESULT")
    return row


def _native_loaded(root: Path, dependency: Path, commit: str, *, candidate: bool,
                   predecessor_pid: int | None = None,
                   expected_restarts: str = "0") -> dict[str, Any]:
    from component_release_host import _ctl, _loaded

    raw = _ctl("show", _NATIVE_UNIT, "-p", "User", "-p", "Group", "-p", "FragmentPath",
               "-p", "DropInPaths", "-p", "NeedDaemonReload")
    fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    _need(fields == {"User": "cripta", "Group": "cripta",
                     "FragmentPath": "/etc/systemd/system/" + _NATIVE_UNIT,
                     "DropInPaths": "", "NeedDaemonReload": "no"}, "BIND_NATIVE_UNIT_IDENTITY")
    identity = _loaded(_NATIVE_UNIT, root, _NATIVE_ENTRY, commit=commit)
    proc = Path("/proc") / str(identity["pid"])
    _need(_loaded_entry_matches((proc / "cmdline").read_bytes(), root / _NATIVE_ENTRY, ())
          and expected_restarts.isdigit() and identity["restarts"] == expected_restarts,
          "BIND_NATIVE_PROCESS")
    env = (proc / "environ").read_bytes().split(b"\0")
    paths = f"{root}/src:{root}"
    if candidate:
        paths += ":" + str(dependency / "usr/lib/python3.12/site-packages")
        dep.verify_loaded(dependency, identity["pid"])
    else:
        _need((proc / "cmdline").read_bytes().split(b"\0") == [
            os.fsencode(root / ".venv/bin/python"), os.fsencode(root / _NATIVE_ENTRY), b"",
        ], "BIND_NATIVE_PRIOR_ENTRY")
        exe = os.readlink(proc / "exe")
        # A surviving deleted predecessor is not a rollback artifact. The
        # on-disk restart interpreter was verified independently before stop.
        if exe.endswith(" (deleted)"):
            _need(identity["pid"] == predecessor_pid and exe == "/usr/bin/python3.12 (deleted)",
                  "BIND_NATIVE_DELETED_PREDECESSOR")
        else:
            _need(dep._file_digest(proc / "exe") == dep._file_digest(root / ".venv/bin/python"),
                  "BIND_NATIVE_ROLLBACK_PYTHON")
    _need([v for v in env if v.startswith(b"PYTHONPATH=")] == [
        b"PYTHONPATH=" + paths.encode(),
    ] and [v for v in env if v.startswith(b"CRIPTA_SOURCE_PROFILE=")] == [
        b"CRIPTA_SOURCE_PROFILE=P90_MINIMAL",
    ], "BIND_NATIVE_IMPORT_PATH")
    _need(_loaded(_NATIVE_UNIT, root, _NATIVE_ENTRY, commit=commit) == identity,
          "BIND_NATIVE_PROCESS_CHANGED")
    return identity


_NATIVE_STARTUP_PENDING = frozenset({
    "COMPONENT_DEPENDENCY_PREPARE_BIND_NATIVE_OWNER",
    "COMPONENT_DEPENDENCY_PREPARE_BIND_NATIVE_CURSOR_SET",
    "COMPONENT_DEPENDENCY_PREPARE_BIND_NATIVE_PUBLICATION",
    "COMPONENT_DEPENDENCY_PREPARE_BIND_NATIVE_FRESHNESS",
    "COMPONENT_DEPENDENCY_PREPARE_BIND_NATIVE_CURSOR_FRESHNESS",
    "COMPONENT_DEPENDENCY_PREPARE_BIND_NATIVE_PUBLICATION_FRESHNESS",
    "COMPONENT_DEPENDENCY_PREPARE_BIND_NATIVE_FIRST_EVENT_PENDING",
})


def _native_retry_checkpoint(
    plan: dict[str, Any], *, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, prior: bytes, candidate: bytes,
) -> str | None:
    """A new reviewed request may follow only the exact durable verified rollback."""
    import component_release_host as host

    if "retry_of" not in plan:
        return None
    old_key = plan["retry_of"]
    old_main = plan["retry_reviewed_main"]
    git_bytes("merge-base", "--is-ancestor", old_main, reviewed_main)
    old_raw = git_bytes("show", old_main + ":operations/infrastructure/component_release_request.json")
    _need(dep.digest(old_raw) == old_key, "BIND_NATIVE_RETRY_REQUEST_DIGEST")
    old_plan = _parse_native_dependency_request(old_raw)
    _need({k: v for k, v in old_plan.items() if k not in ("retry_of", "retry_reviewed_main")}
          == {k: v for k, v in plan.items() if k not in ("retry_of", "retry_reviewed_main")},
          "BIND_NATIVE_RETRY_SCOPE")
    old_journal = state_root / ("dependency-bind-" + old_key + ".jsonl")
    host._protected(old_journal)
    journal_raw = old_journal.read_bytes()
    events = [json.loads(line) for line in journal_raw.splitlines()]
    _need(bool(events) and events[0].get("phase") == "ADMISSION"
          and events[0].get("request_sha256") == old_key
          and events[0].get("reviewed_main") == old_main
          and events[-1].get("phase") == "COMPONENT_ROLLBACK_VERIFIED",
          "BIND_NATIVE_RETRY_ROLLBACK")
    old_backup = backup_root / ("dependency-bind-" + old_key)
    host._protected(old_backup, directory=True)
    host._protected(old_backup / "manifest.json")
    manifest = (old_backup / "manifest.json").read_bytes()
    _need(dep.digest(manifest) == events[0].get("manifest_sha256"),
          "BIND_NATIVE_RETRY_BACKUP")
    host._verify_rollback_checkpoint(old_backup, manifest,
                                     {"prior.service": prior, "candidate.service": candidate})
    return dep.digest(journal_raw)



_NATIVE_SOURCE_ROOTS = (
    "src", "operations/monitoring", "operations/runtime/runtime_requirements.lock",
    "operations/systemd/cripta-native-public-trade-source.service",
)
_NATIVE_SUCCESSOR_SCHEMA = "MARKET_SOURCE_SEALED_SUCCESSOR_V1"


@dataclass(frozen=True)
class _NativeSuccessor:
    prior_root: Path
    root: Path
    prior_manifest: bytes
    manifest: bytes
    prior_unit: bytes
    candidate_unit: bytes
    files: dict[str, bytes]
    verify_prior: Callable[[], None]


def _native_source_archive(commit: str, git_bytes: Callable[..., bytes]) -> dict[str, bytes]:
    from component_release_host import archive_files

    files = archive_files(git_bytes("archive", "--format=tar", commit, "--", *_NATIVE_SOURCE_ROOTS))
    _need(all(p.startswith(("src/", "operations/monitoring/")) or p in _NATIVE_SOURCE_ROOTS[2:]
              for p in files) and set(_NATIVE_SOURCE_ROOTS[2:]) <= set(files)
          and _NATIVE_ENTRY in files and "src/bybit_workbench/__init__.py" in files,
          "SUCCESSOR_NATIVE_SOURCE_CLOSURE")
    return files


def _native_successor_files(
    plan: dict[str, Any], prior_manifest: bytes, prior_unit: bytes,
    *, dependency: Path, git_bytes: Callable[..., bytes], prior_sources: dict[str, bytes],
) -> tuple[dict[str, bytes], bytes]:
    from component_release_runtime import market_source_sealed_successor_binding

    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    candidate = market_source_sealed_successor_binding(
        prior_unit, baseline, commit, dependency.name,
    )
    sources = _native_source_archive(commit, git_bytes)
    _need(all(prior_sources.get(name) == sources[name] for name in _NATIVE_SOURCE_ROOTS[2:]),
          "SUCCESSOR_NATIVE_DEPENDENCY_OR_UNIT_CHANGE")
    changed = sorted(name for name in set(sources) | set(prior_sources)
                     if sources.get(name) != prior_sources.get(name))
    _need(bool(changed), "SUCCESSOR_NO_EXECUTABLE_DELTA")
    files = {**sources, "INSTALLED_COMMIT": (commit + "\n").encode("ascii"),
             "pinned-market-source.service": candidate}
    files[_NATIVE_MANIFEST] = dep.canonical({
        "schema": _NATIVE_SUCCESSOR_SCHEMA, "component": "MARKET_SOURCE",
        "source_commit": commit, "baseline_commit": baseline,
        "dependency_digest": dependency.name, "prior_manifest_sha256": dep.digest(prior_manifest),
        "prior_unit_sha256": dep.digest(prior_unit), "candidate_unit_sha256": dep.digest(candidate),
        "files": {name: dep.digest(data) for name, data in files.items()},
        "changed_sources": changed,
    })
    return files, candidate


def _native_successor_inputs(
    plan: dict[str, Any], *, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, dependency: Path,
) -> _NativeSuccessor:
    """Attest prior accepted mixed or sealed source without relabelling its bytes."""
    import component_release_host as host
    from component_release_runtime import market_source_dependency_binding

    _need(plan["component"] == "MARKET_SOURCE", "SUCCESSOR_NATIVE_SCOPE")
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    main, key = plan["prior_binding_main"], plan["prior_binding_request_sha256"]
    git_bytes("merge-base", "--is-ancestor", baseline, commit)
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    _need(dependency == _COMPONENTS / "dependencies" / plan["dependency_digest"],
          "SUCCESSOR_NATIVE_DEPENDENCY")
    prior_root = _COMPONENTS / "market_source" / "releases" / baseline
    root = prior_root.parent / commit
    host._protected(prior_root, directory=True)
    host._protected(prior_root / _NATIVE_MANIFEST)
    prior_manifest = (prior_root / _NATIVE_MANIFEST).read_bytes()
    _need(dep.digest(prior_manifest) == plan["prior_manifest_sha256"],
          "SUCCESSOR_NATIVE_PRIOR_MANIFEST")
    meta = json.loads(prior_manifest)
    prior_raw = _reviewed_request_bytes(main, key, git_bytes)
    repeated = meta.get("schema") == _NATIVE_SUCCESSOR_SCHEMA
    if repeated:
        selection, prepared = _selected_successor_preparation(
            prior_raw, reviewed_main=main, git_bytes=git_bytes,
        )
        old = _successor_request(prepared)
        _need(dep.digest(prior_raw) == key, "SUCCESSOR_NATIVE_PRIOR_REQUEST")
        prefix = "successor-activation-"
    else:
        members = [r for r in _binding_members(prior_raw) if dep.digest(r) == key]
        _need(len(members) == 1, "SUCCESSOR_NATIVE_PRIOR_REQUEST")
        old = parse_binding_request(members[0])
        prefix = "dependency-bind-"
    _need(old["component"] == "MARKET_SOURCE" and old["source_commit"] == baseline
          and old["dependency_digest"] == dependency.name, "SUCCESSOR_NATIVE_PRIOR_SCOPE")
    journal, backup = state_root / (prefix + key + ".jsonl"), backup_root / (prefix + key)
    info = host._protected(journal)
    _need(0 < info.st_size <= 8 * 1024 * 1024, "SUCCESSOR_NATIVE_JOURNAL")
    journal_raw = host._read_evidence(journal, 8 * 1024 * 1024, expected=info)
    events = [json.loads(line) for line in journal_raw.splitlines()]
    _need(journal_raw.endswith(b"\n") and len(events) >= 2
          and events[0].get("phase") == "ADMISSION"
          and events[0].get("request_sha256") == key
          and events[0].get("reviewed_main") == main
          and events[-1].get("phase") == "COMPONENT_RUNTIME_ACCEPTED"
          and events[-1].get("source_commit") == baseline
          and events[-1].get("dependency_digest") == dependency.name
          and events[-1].get("neighbors_unchanged") is True, "SUCCESSOR_NATIVE_PRIOR_ACCEPTANCE")
    host._protected(backup, directory=True)
    for name in ("manifest.json", "prior.service", "candidate.service"):
        host._protected(backup / name)
    proof = host._read_evidence(backup / "manifest.json")
    proof_meta = json.loads(proof)
    prior_unit = host._read_evidence(backup / "candidate.service")
    _need(dep.digest(proof) == events[0].get("manifest_sha256")
          and proof_meta.get("artifact_sha256") == dep.digest(prior_manifest)
          and dep.digest(prior_unit) == plan["prior_unit_sha256"],
          "SUCCESSOR_NATIVE_PRIOR_CHECKPOINT")
    previous_bindings = {name: host._read_evidence(backup / name)
                         for name in ("prior.service", "candidate.service")}
    if repeated:
        host._protected(backup / "preparation.json")
        previous_bindings["preparation.json"] = host._read_evidence(backup / "preparation.json")
        _verify_successor_prepared_receipt(
            selection, prepared, previous_bindings["preparation.json"], manifest=prior_manifest,
            candidate_unit=prior_unit,
            prior_pid=json.loads(previous_bindings["preparation.json"])["prior_pid"],
        )
        prior_sources = _native_source_archive(baseline, git_bytes)
        prior_files = {**prior_sources, "INSTALLED_COMMIT": (baseline + "\n").encode("ascii"),
                       "pinned-market-source.service": prior_unit}
        _need(meta.get("component") == "MARKET_SOURCE" and meta.get("source_commit") == baseline
              and meta.get("dependency_digest") == dependency.name
              and meta.get("candidate_unit_sha256") == dep.digest(prior_unit)
              and meta.get("files") == {p: dep.digest(data) for p, data in prior_files.items()},
              "SUCCESSOR_NATIVE_PRIOR_SOURCE")
        prior_files[_NATIVE_MANIFEST] = prior_manifest

        def artifact_check() -> None:
            _sealed_successor_files(prior_root, prior_files)
    else:
        artifact, legacy = _native_artifact(prior_root, old)
        _need(artifact == prior_manifest
              and market_source_dependency_binding(legacy, baseline, dependency.name)
              == prior_unit, "SUCCESSOR_NATIVE_PRIOR_SOURCE")
        prior_sources = {
            p.relative_to(prior_root).as_posix(): p.read_bytes()
            for prefix in _NATIVE_SOURCE_ROOTS[:2]
            for p in (prior_root / prefix).rglob("*") if p.is_file()
        }
        prior_sources.update({p: (prior_root / p).read_bytes() for p in _NATIVE_SOURCE_ROOTS[2:]})

        def artifact_check() -> None:
            _need(_native_artifact(prior_root, old) == (artifact, legacy),
                  "SUCCESSOR_NATIVE_PRIOR_ARTIFACT_DRIFT")

    def verify_prior() -> None:
        _need(host._read_evidence(journal, 8 * 1024 * 1024) == journal_raw, "SUCCESSOR_NATIVE_PRIOR_JOURNAL_DRIFT")
        host._verify_rollback_checkpoint(backup, proof, previous_bindings)
        artifact_check()

    verify_prior()
    files, candidate = _native_successor_files(
        plan, prior_manifest, prior_unit, dependency=dependency, git_bytes=git_bytes,
        prior_sources=prior_sources,
    )
    return _NativeSuccessor(
        prior_root, root, prior_manifest, files[_NATIVE_MANIFEST],
        prior_unit, candidate, files, verify_prior,
    )


def _prepare_native_successor_locked(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, dependency: Path,
) -> str:
    plan = _successor_request(raw)
    package = _native_successor_inputs(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        state_root=state_root, backup_root=backup_root, dependency=dependency,
    )
    source_check()
    _need(_unit_file(Path("/etc/systemd/system") / _NATIVE_UNIT) == package.prior_unit,
          "SUCCESSOR_NATIVE_PRIOR_UNIT")
    prior = _native_loaded(package.prior_root, dependency, plan["baseline_commit"], candidate=True)
    initial = _native_sample(
        _native_db(dependency), commit=plan["baseline_commit"], now=time.time(),
    )
    _stage_sealed_successor_files(package.root, package.files)
    _need(_native_import_snapshot(package.prior_root, dependency, plan["baseline_commit"],
                                  candidate=True) ==
          _native_import_snapshot(package.root, dependency, plan["source_commit"], candidate=True),
          "SUCCESSOR_NATIVE_IMPORT_PARITY")
    source_check()
    package.verify_prior()
    _need(_native_loaded(package.prior_root, dependency, plan["baseline_commit"], candidate=True)
          == prior and _unit_file(Path("/etc/systemd/system") / _NATIVE_UNIT) == package.prior_unit,
          "SUCCESSOR_NATIVE_PRIOR_DRIFT")
    _native_progress(initial, _native_sample(
        _native_db(dependency), commit=plan["baseline_commit"], now=time.time(),
    ))
    return _persist_successor_preparation(
        state_root, raw, manifest=package.manifest, candidate_unit=package.candidate_unit,
        prior_pid=prior["pid"],
    )


def _activate_native_successor_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, *,
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, dependency: Path,
) -> str:
    from component_release_host import _protected

    plan = _successor_request(prepared)
    package = _native_successor_inputs(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        state_root=state_root, backup_root=backup_root, dependency=dependency,
    )
    _sealed_successor_files(package.root, package.files)
    receipt_path = state_root / ("successor-" + dep.digest(prepared) + ".json")
    _protected(receipt_path)
    receipt = receipt_path.read_bytes()
    _need(0 < len(receipt) <= 4096, "SUCCESSOR_RECEIPT_BOUNDS")
    pid = json.loads(receipt)["prior_pid"]
    _verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=package.manifest,
        candidate_unit=package.candidate_unit, prior_pid=pid,
    )
    return _bind_native_dependency_locked(
        raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
        source_check=source_check, state_root=state_root, backup_root=backup_root,
        dependency=dependency, successor=package, prepared_receipt=receipt, prepared_pid=pid,
    )



def _native_resume_epoch(
    events: list[dict[str, Any]], *, baseline: str, commit: str,
) -> tuple[bool, dict[str, Any], str, str, dict[str, Any] | None]:
    """Require the exact terminal epoch for the recorded physical start."""
    from component_release_runtime import scope_resume_direction

    new = scope_resume_direction(events, supplementary=frozenset({
        "NATIVE_RETENTION_TIMER_STOP_INTENT", "NATIVE_RETENTION_DRAINED",
        "NATIVE_EPOCH_STOP_INTENT", "NATIVE_TERMINAL_GAP_PROVEN",
        "NATIVE_SUCCESSOR_PROVEN", "NATIVE_SUCCESSOR_WAIT",
        "NATIVE_DEPENDENCY_STABILITY_PROVEN", "NATIVE_RETENTION_TIMER_RESTORE_INTENT",
        "NATIVE_STABILITY_FAILURE", "NATIVE_SUCCESSOR_FAILURE", "NATIVE_SUCCESSOR_TIMEOUT",
    }))
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    indices = [i for i, row in enumerate(events) if row["phase"] == prefix + "START_INTENT"]
    _need(len(indices) == 1, "SUCCESSOR_NATIVE_RESUME_START")
    start = indices[0]
    stops = [i for i, row in enumerate(events[:start])
             if row["phase"] == "NATIVE_EPOCH_STOP_INTENT"]
    _need(bool(stops), "SUCCESSOR_NATIVE_RESUME_STOP")
    stop = stops[-1]
    gaps = [row for row in events[stop+1:start]
            if row["phase"] == "NATIVE_TERMINAL_GAP_PROVEN"]
    _need(len(gaps) == 1, "SUCCESSOR_NATIVE_RESUME_GAP")
    before = events[stop]["epoch"]
    terminal, ended = gaps[0]["epoch"], gaps[0]["ended"]
    prior_commit = terminal["publication"]["commit"]
    _need(prior_commit in (baseline, commit)
          and (not new or prior_commit == baseline)
          and before["publication"]["commit"] == prior_commit
          and _native_time(ended) >= terminal["last"],
          "SUCCESSOR_NATIVE_RESUME_EPOCH")
    _native_progress(before, terminal)
    first_rows = [row["epoch"] for row in events[start+1:]
                  if row["phase"] == "NATIVE_SUCCESSOR_PROVEN"]
    _need(len(first_rows) <= 1, "SUCCESSOR_NATIVE_RESUME_FIRST")
    first = first_rows[0] if first_rows else None
    if first is not None:
        _need(first["session"] != terminal["session"]
              and first["opened"] >= _native_time(ended)
              and first["publication"]["id"] > terminal["publication"]["id"]
              and first["publication"]["commit"] == (commit if new else baseline),
              "SUCCESSOR_NATIVE_RESUME_FIRST")
    return new, terminal, ended, prior_commit, first



_NATIVE_EARLY_ACTIONS = (
    "NATIVE_RETENTION_TIMER_STOP_INTENT", "NATIVE_RETENTION_DRAINED",
    "NATIVE_EPOCH_STOP_INTENT", "NATIVE_TERMINAL_GAP_PROVEN",
)


def _native_early_route(
    events: list[dict[str, Any]], *, baseline: str, commit: str,
) -> tuple[bool, list[dict[str, Any]]] | None:
    """Recognize exact pre-START prefixes, not arbitrary sets of journal phases."""
    phases = [row["phase"] for row in events]

    def prefix(direction: str) -> list[str]:
        return [direction + "STOP_INTENT", *_NATIVE_EARLY_ACTIONS,
                direction + "BINDING_INTENT", direction + "RELOAD_INTENT"]

    forward = ["ADMISSION", "COMPONENT_PREPARED", *prefix("DEPLOY_")]
    if phases and phases == forward[:len(phases)]:
        return True, events[2:]
    failures = [i for i, phase in enumerate(phases) if phase.startswith("COMPONENT_FAILURE_CAUSE:")]
    if len(failures) != 1:
        return None
    cut = failures[0]
    tail = phases[cut+1:]
    rollback = ["COMPONENT_FAILURE_RECONCILED", *prefix("ROLLBACK_")]
    if len(tail) < 2 or tail[:2] != rollback[:2]:
        return None
    snapshot = events[cut+2].get("rollback_snapshot")
    if isinstance(snapshot, dict) and snapshot.get("kind") == "STOPPED":
        # Reuse the exact forward terminal GAP when failure occurred before
        # START. Rollback does not issue another STOP against this predecessor.
        reused = [*rollback[:2], "ROLLBACK_BINDING_INTENT", "ROLLBACK_RELOAD_INTENT"]
        if tail != reused[:len(tail)]:
            return None
        _need(7 <= cut <= len(forward) and phases[:cut] == forward[:cut],
              "SUCCESSOR_NATIVE_EARLY_ROLLBACK_HISTORY")
        return False, events[cut+2:]
    if tail != rollback[:len(tail)]:
        return None
    new, _, _, _, first = _native_resume_epoch(events[:cut], baseline=baseline, commit=commit)
    if isinstance(snapshot, dict) and snapshot.get("kind") == "RUNNING":
        _need(new, "SUCCESSOR_NATIVE_EARLY_ROLLBACK_HISTORY")
        return False, events[cut+2:]
    # Older staged journals lack a rollback snapshot. Only their exact
    # recorded stopped epoch may be reconciled, never a missing STOP.
    if len(tail) < 5:
        return None
    _need(new and first is not None, "SUCCESSOR_NATIVE_EARLY_ROLLBACK_HISTORY")
    return False, events[cut+2:]


def _native_continue_early(
    rows: list[dict[str, Any]], *, new: bool, guard: Callable[[], None],
    running: Callable[[], tuple[dict[str, Any], dict[str, Any]]],
    timer_active: Callable[[], bool], drain: Callable[[bool], None],
    verify_drained: Callable[[], None], stop: Callable[[], None],
    prove_gap: Callable[[dict[str, Any]], tuple[dict[str, Any], str]],
    read_binding: Callable[[], bytes], chosen: bytes, other: bytes,
    switch: Callable[[], None], reload_needed: Callable[[], bool],
    reload: Callable[[], None], verify_manager: Callable[[], None],
    start: Callable[[], None], record: Callable[..., None],
    initial_binding: bytes | None = None,
) -> None:
    """Continue only unissued actions; physical readback resolves recorded ones."""
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    expected = [prefix + "STOP_INTENT", *_NATIVE_EARLY_ACTIONS,
                prefix + "BINDING_INTENT", prefix + "RELOAD_INTENT"]
    phases = [row["phase"] for row in rows]
    _need(bool(phases) and phases == expected[:len(phases)], "SUCCESSOR_NATIVE_EARLY_JOURNAL")
    saved = {row["phase"]: row for row in rows}
    timer_intent, drained, stop_intent, gap = _NATIVE_EARLY_ACTIONS

    guard()
    if stop_intent not in saved:
        _need(read_binding() == other, "SUCCESSOR_NATIVE_EARLY_PRESTOP_BINDING")
        running()
        if drained not in saved:
            # An active timer with a recorded STOP intent is an unknown
            # outcome, never authorization to issue a second STOP.
            _need(timer_active() == (timer_intent not in saved),
                  "SUCCESSOR_NATIVE_EARLY_TIMER_UNKNOWN")
            drain(timer_intent not in saved)
        verify_drained()
        guard()
        identity, epoch = running()
        record(stop_intent, epoch=epoch, process=str(identity["pid"]))
        stop()
    else:
        verify_drained()
        epoch = saved[stop_intent]["epoch"]
    # Never retry a source STOP from a journaled intent. The callback must
    # prove both systemd stopped and the retained terminal epoch/zero writer.
    guard()
    terminal, ended = prove_gap(epoch)
    if gap in saved:
        _need(saved[gap]["epoch"] == terminal and saved[gap]["ended"] == ended,
              "SUCCESSOR_NATIVE_EARLY_GAP_DRIFT")
    else:
        record(gap, epoch=terminal, ended=ended)

    def stopped() -> None:
        guard()
        verify_drained()
        _need(prove_gap(epoch) == (terminal, ended), "SUCCESSOR_NATIVE_EARLY_GAP_DRIFT")

    stopped()
    disk = read_binding()
    _need(disk in (chosen, other), "SUCCESSOR_NATIVE_EARLY_BINDING_DRIFT")
    binding, reload_phase = prefix + "BINDING_INTENT", prefix + "RELOAD_INTENT"
    if binding not in saved:
        _need(disk == (other if initial_binding is None else initial_binding),
              "SUCCESSOR_NATIVE_EARLY_UNRECORDED_BINDING")
        record(binding)
    if reload_phase not in saved:
        if disk != chosen:
            stopped()
            switch()
        _need(read_binding() == chosen, "SUCCESSOR_NATIVE_EARLY_BINDING_DRIFT")
        record(reload_phase)
    else:
        _need(disk == chosen, "SUCCESSOR_NATIVE_EARLY_BINDING_DRIFT")
    stopped()
    if reload_needed():
        reload()
    stopped()
    verify_manager()
    record(prefix + "START_INTENT")
    start()


def _resume_native_early(
    *, events: list[dict[str, Any]], proof: dict[str, Any], new: bool,
    rows: list[dict[str, Any]], baseline: str, commit: str, dependency: Path,
    prior: bytes, candidate: bytes, owner: BindingOwner,
    loaded_binding: Callable[..., dict[str, Any]], verify_checkpoint: Callable[[], None],
    journal: Path, timing: Any,
) -> None:
    """Use the existing sealed full-unit actuator, never mutate retention policy."""
    import component_release_host as host
    from component_release_runtime import FullUnitComponentBindings, _full_unit_manager_matches

    expected_neighbors = set(_next_monitor_neighbors(owner))
    _need(proof.get("native_early_protocol") == 1 and proof.get("migrations") == "NONE"
          and set(proof["neighbors"]) == expected_neighbors and proof["timing"] == timing.receipt(),
          "SUCCESSOR_NATIVE_EARLY_SCOPE")
    selected, other = (candidate, prior) if new else (prior, candidate)
    stopped_commit = baseline if new else commit
    expected_process = proof["prior_process"] if new else None
    expected_epoch = proof["prior_epoch"] if new else None
    initial_binding: bytes | None = None
    reused_stop = False
    if not new:
        cut = next(i for i, row in enumerate(events)
                   if row["phase"].startswith("COMPONENT_FAILURE_CAUSE:"))
        forward = events[:cut]
        snapshot = rows[0].get("rollback_snapshot")
        if isinstance(snapshot, dict) and snapshot.get("kind") == "STOPPED":
            _need(set(snapshot) == {"kind", "binding_sha256", "epoch", "ended"},
                  "SUCCESSOR_NATIVE_EARLY_ROLLBACK_SNAPSHOT")
            matching = [raw for raw in (prior, candidate)
                        if dep.digest(raw) == snapshot["binding_sha256"]]
            _need(len(matching) == 1, "SUCCESSOR_NATIVE_EARLY_ROLLBACK_BINDING")
            initial_binding = matching[0]
            history = [row for row in forward if row["phase"] in _NATIVE_EARLY_ACTIONS]
            _need([row["phase"] for row in history] == list(_NATIVE_EARLY_ACTIONS)
                  and history[-1]["epoch"] == snapshot["epoch"]
                  and history[-1]["ended"] == snapshot["ended"],
                  "SUCCESSOR_NATIVE_EARLY_ROLLBACK_GAP")
            # Local view only: original STOP/GAP rows retain their exact
            # physical meaning and are not appended to the rollback journal.
            rows = [rows[0], *history, *rows[1:]]
            reused_stop = True
            stopped_commit = baseline
            expected_epoch = proof["prior_epoch"]
        elif isinstance(snapshot, dict) and snapshot.get("kind") == "RUNNING":
            _need(set(snapshot) == {"kind", "binding_sha256", "process", "epoch"}
                  and snapshot["binding_sha256"] == dep.digest(candidate),
                  "SUCCESSOR_NATIVE_EARLY_ROLLBACK_SNAPSHOT")
            expected_process, expected_epoch = snapshot["process"], snapshot["epoch"]
            _need(isinstance(expected_process, dict) and type(expected_process.get("pid")) is int
                  and expected_process["pid"] > 0
                  and expected_process["pid"] != proof["prior_process"]["pid"]
                  and expected_process.get("commit") == commit,
                  "SUCCESSOR_NATIVE_EARLY_ROLLBACK_PROCESS")
            _, terminal, ended, _, first = _native_resume_epoch(
                forward, baseline=baseline, commit=commit,
            )
            _need(expected_epoch["session"] != terminal["session"]
                  and expected_epoch["opened"] >= _native_time(ended)
                  and expected_epoch["publication"]["id"] > terminal["publication"]["id"]
                  and expected_epoch["publication"]["commit"] == commit,
                  "SUCCESSOR_NATIVE_EARLY_ROLLBACK_EPOCH")
            if first is not None:
                _native_progress(first, expected_epoch)

    def record(phase: str, **fields: Any) -> None:
        host._record(journal, phase, **fields)
        events.append({"phase": phase, **fields})

    def guard() -> None:
        verify_checkpoint()
        _need(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == proof["boot_id"]
              and {u: host._neighbor_unit(u) for u in expected_neighbors} == proof["neighbors"]
              and not any(set(line.split()) & {_NATIVE_UNIT, _NATIVE_RETENTION_TIMER}
                          for line in host._ctl("list-jobs", "--no-legend", "--plain").splitlines()),
              "SUCCESSOR_NATIVE_EARLY_GUARD")
        _native_retention_read()

    def binding() -> bytes:
        raw_unit = _unit_file(owner.unit_path)
        _need(raw_unit in (prior, candidate), "SUCCESSOR_NATIVE_EARLY_BINDING_DRIFT")
        return raw_unit

    def running() -> tuple[dict[str, Any], dict[str, Any]]:
        guard()
        _need(expected_process is not None and expected_epoch is not None and binding() == other,
              "SUCCESSOR_NATIVE_EARLY_RUNNING_SCOPE")
        identity = loaded_binding(not new)
        _need(identity == expected_process, "SUCCESSOR_NATIVE_EARLY_PROCESS_DRIFT")
        assert expected_epoch is not None
        epoch = _native_sample(_native_db(dependency), commit=stopped_commit, now=time.time(),
                               session=expected_epoch["session"])
        _native_progress(expected_epoch, epoch)
        _need(loaded_binding(not new) == identity, "SUCCESSOR_NATIVE_EARLY_PROCESS_DRIFT")
        return identity, epoch

    def verify_drained() -> None:
        _, timer, job = _native_retention_read()
        _native_retention_drained(timer, job)

    def timer_active() -> bool:
        _, timer, _ = _native_retention_read()
        return timer["ActiveState"] == "active"

    if not rows:
        guard()
        running()
        _native_retention_restored()
        if len(events) == 1:
            record("COMPONENT_PREPARED")
        record("DEPLOY_STOP_INTENT")
        rows = [events[-1]]

    stop_phase = "NATIVE_EPOCH_STOP_INTENT"
    stop_rows = [row for row in rows if row["phase"] == stop_phase]
    if stop_rows:
        intent = stop_rows[0]
        _need(isinstance(intent.get("process"), str) and intent["process"].isdigit()
              and int(intent["process"]) > 0
              and (int(intent["process"]) == proof["prior_process"]["pid"]) is (new or reused_stop)
              and intent["epoch"]["publication"]["commit"] == stopped_commit,
              "SUCCESSOR_NATIVE_EARLY_STOP_IDENTITY")
        if expected_process is not None:
            _need(int(intent["process"]) == expected_process["pid"],
                  "SUCCESSOR_NATIVE_EARLY_STOP_IDENTITY")
        if expected_epoch is not None:
            _native_progress(expected_epoch, intent["epoch"])
        else:
            cut = next(i for i, row in enumerate(events)
                       if row["phase"].startswith("COMPONENT_FAILURE_CAUSE:"))
            _, _, _, _, first = _native_resume_epoch(events[:cut], baseline=baseline, commit=commit)
            assert first is not None
            _native_progress(first, intent["epoch"])

    def prove_gap(epoch: dict[str, Any]) -> tuple[dict[str, Any], str]:
        guard()
        fields = host._unit(_NATIVE_UNIT)
        _need(fields["ActiveState"] == "inactive" and fields["SubState"] == "dead"
              and fields["MainPID"] == "0", "SUCCESSOR_NATIVE_EARLY_STOP_UNKNOWN")
        verify_drained()
        row = _native_db(dependency, epoch["session"])
        terminal = _native_gap(row, epoch, commit=stopped_commit, require_stopped=True)
        _need(host._unit(_NATIVE_UNIT)["MainPID"] == "0", "SUCCESSOR_NATIVE_EARLY_STOP_DRIFT")
        return terminal, row["previous"]["ended"]

    def stopped_check() -> None:
        stop = [row for row in events if row["phase"] == stop_phase][-1]
        gap = [row for row in events if row["phase"] == "NATIVE_TERMINAL_GAP_PROVEN"][-1]
        _need(prove_gap(stop["epoch"]) == (gap["epoch"], gap["ended"]),
              "SUCCESSOR_NATIVE_EARLY_GAP_DRIFT")

    def check_loaded(unit: str, target: bool) -> None:
        _need(unit == _NATIVE_UNIT, "SUCCESSOR_NATIVE_EARLY_UNIT")
        try:
            identity = loaded_binding(target)
        except dep.DependencyClosureBlocked as exc:
            if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                raise
            raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
        stopped_pid = next(row["process"] for row in reversed(events)
                           if row["phase"] == stop_phase)
        _need(identity["pid"] != proof["prior_process"]["pid"]
              and identity["pid"] != int(stopped_pid), "SUCCESSOR_NATIVE_EARLY_START_IDENTITY")

    io = FullUnitComponentBindings(
        component="MARKET_SOURCE", commit=commit, prior_commit=baseline,
        old=prior, new=candidate, previous_running=True, preflight=guard,
        loaded_check=check_loaded, signed_check=None, neighbor_check=lambda _: guard(),
        scope_check=_native_retention_restored, stopped_check=stopped_check,
        dependency_digest=dependency.name, before_stop_check=guard, sealed_successor=True,
    )

    def reload_needed() -> bool:
        value = host._ctl("show", _NATIVE_UNIT, "-p", "NeedDaemonReload", "--value").strip()
        _need(value in ("yes", "no"), "SUCCESSOR_NATIVE_EARLY_MANAGER")
        return value == "yes"

    def verify_manager() -> None:
        fields = host._unit(_NATIVE_UNIT)
        raw = host._ctl("show", _NATIVE_UNIT, "-p", "User", "-p", "Group", "-p", "LoadState")
        actor = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        _need(binding() == selected and not reload_needed()
              and fields["FragmentPath"] == str(owner.unit_path) and not fields["DropInPaths"]
              and actor == {"User": "cripta", "Group": "cripta", "LoadState": "loaded"}
              and _full_unit_manager_matches(fields, selected), "SUCCESSOR_NATIVE_EARLY_MANAGER")

    def stop_source() -> None:
        identity, epoch = running()
        intent = events[-1]
        _need(intent["phase"] == stop_phase and str(identity["pid"]) == intent["process"],
              "SUCCESSOR_NATIVE_EARLY_STOP_IDENTITY")
        _native_progress(intent["epoch"], epoch)
        verify_drained()
        host._ctl("stop", _NATIVE_UNIT)

    def drain_timer(expected_active: bool) -> None:
        _native_retention_drain(record, deadline=time.monotonic() + timing.startup_seconds,
                                expected_active=expected_active)

    _native_continue_early(
        rows, new=new, guard=guard, running=running, timer_active=timer_active,
        drain=drain_timer,
        verify_drained=verify_drained, stop=stop_source, prove_gap=prove_gap,
        read_binding=binding, chosen=selected, other=other,
        switch=lambda: io.switch(to_candidate=new), reload_needed=reload_needed,
        reload=io.reload, verify_manager=verify_manager,
        start=lambda: io.start_owned(candidate=new), record=record,
        initial_binding=initial_binding,
    )


def _resume_native_successor(
    *, events: list[dict[str, Any]], proof: dict[str, Any], baseline: str, commit: str,
    dependency: Path, prior: bytes, candidate: bytes, owner: BindingOwner,
    loaded_binding: Callable[..., dict[str, Any]], verify_checkpoint: Callable[[], None],
    journal: Path, timing: Any,
) -> str:
    """Resume evidence acquisition, not a service command or timer mutation."""
    import component_release_host as host

    accepted = events[-1]["phase"] == "COMPONENT_RUNTIME_ACCEPTED"
    rolled_back = events[-1]["phase"] == "COMPONENT_ROLLBACK_VERIFIED"
    if accepted or rolled_back:
        new = accepted
        _need(events[-1].get("source_commit") == (commit if new else baseline)
              and events[-1].get("dependency_digest") == dependency.name
              and events[-1].get("neighbors_unchanged") is True,
              "SUCCESSOR_NATIVE_TERMINAL_RECEIPT")
    else:
        new, terminal, ended, prior_commit, first = _native_resume_epoch(
            events, baseline=baseline, commit=commit,
        )
    selected = commit if new else baseline
    expected_neighbors = set(_next_monitor_neighbors(owner))
    _need(set(proof["neighbors"]) == expected_neighbors
          and proof["timing"] == timing.receipt(), "SUCCESSOR_NATIVE_RESUME_SCOPE")

    def verify() -> dict[str, Any]:
        verify_checkpoint()
        _need(not any(set(line.split()) & {_NATIVE_UNIT, _NATIVE_RETENTION_TIMER}
                      for line in host._ctl("list-jobs", "--no-legend", "--plain").splitlines()),
              "SUCCESSOR_NATIVE_RESUME_MANAGER")
        _need(_unit_file(owner.unit_path) == (candidate if new else prior),
              "SUCCESSOR_NATIVE_RESUME_BINDING")
        _native_retention_restored()
        if not (accepted or rolled_back):
            _need({u: host._neighbor_unit(u) for u in expected_neighbors} == proof["neighbors"],
                  "SUCCESSOR_NATIVE_RESUME_NEIGHBORS")
        return loaded_binding(new)

    process = verify()
    if accepted or rolled_back:
        _native_sample(_native_db(dependency), commit=selected, now=time.time())
        return "COMPONENT_ALREADY_ACCEPTED" if accepted else "COMPONENT_GENERATION_ROLLED_BACK"
    _need(process["pid"] != proof["prior_process"]["pid"],
          "SUCCESSOR_NATIVE_RESUME_PROCESS")
    if proof.get("native_early_protocol") == 1:
        stop_pid = next(row["process"] for row in reversed(events)
                        if row["phase"] == "NATIVE_EPOCH_STOP_INTENT")
        _need(isinstance(stop_pid, str) and stop_pid.isdigit()
              and process["pid"] != int(stop_pid)
              and Path("/proc/sys/kernel/random/boot_id").read_text().strip() == proof["boot_id"],
              "SUCCESSOR_NATIVE_RESUME_PROCESS")
    # A previous publication may have aged out only after a recorded strict
    # successor proof. Otherwise require the original live terminal row.
    if first is None:
        deadline = time.monotonic() + timing.startup_seconds
        while time.monotonic() < deadline:
            _need(verify() == process, "SUCCESSOR_NATIVE_RESUME_PROCESS_DRIFT")
            try:
                first = _native_successor(
                    _native_db(dependency, terminal["session"]), terminal,
                    commit=selected, prior_commit=prior_commit, now=time.time(),
                )
                host._record(journal, "NATIVE_SUCCESSOR_PROVEN", epoch=first)
                break
            except RuntimeError as exc:
                if str(exc) not in _NATIVE_STARTUP_PENDING:
                    raise
                time.sleep(timing.startup_poll_seconds)
        _need(first is not None, "BIND_NATIVE_STARTUP_TIMEOUT")
    assert first is not None
    current = first
    start = last = time.monotonic()
    samples = 0
    while time.monotonic() - start < timing.total_seconds:
        time.sleep(timing.sample_seconds)
        _need(verify() == process, "SUCCESSOR_NATIVE_RESUME_PROCESS_DRIFT")
        current = _native_stability_sample(
            _native_db(dependency, terminal["session"],
                       previous_publication_id=terminal["publication"]["id"]),
            terminal, current, terminal_ended=ended, commit=selected,
            prior_commit=prior_commit, now=time.time(),
        )
        now = time.monotonic()
        _need(now - last <= timing.max_sample_gap_seconds, "BIND_NATIVE_SAMPLE_GAP")
        last = now
        samples += 1
        if now - start >= timing.stability_seconds:
            _native_progress(first, current, require_progress=True)
            host._record(journal, "NATIVE_DEPENDENCY_STABILITY_PROVEN",
                         seconds=now-start, samples=samples, process=process, epoch=current,
                         retained_terminal=terminal, financial_readiness="NOT_CHECKED_HERE",
                         resumed_without_restart=True)
            _need(verify() == process, "SUCCESSOR_NATIVE_RESUME_PROCESS_DRIFT")
            host._record(
                journal, "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_ROLLBACK_VERIFIED",
                source_commit=selected, dependency_digest=dependency.name,
                neighbors_unchanged=True, resumed_without_restart=True,
                registry_processes={_NATIVE_UNIT: process},
            )
            return "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_GENERATION_ROLLED_BACK"
    raise RuntimeError("BIND_NATIVE_STABILITY_TIMEOUT")


def _bind_native_dependency_locked(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path,
    dependency: Path, successor: _NativeSuccessor | None = None,
    prepared_receipt: bytes | None = None, prepared_pid: int | None = None,
) -> str:
    """One locked actuator for first binding and repeated sealed source transitions."""
    import component_release_host as host
    from component_release_runtime import (
        FullUnitComponentBindings, _JournalUnavailable, market_source_dependency_binding,
        transition_component,
    )
    from observer_signed_stability_865 import ReleaseTiming

    source_check()
    if successor is None:
        plan = parse_binding_request(raw)
        commit = baseline = plan["source_commit"]
        git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
        root = _COMPONENTS / "market_source" / "releases" / commit
        for parent in (Path("/srv"), Path("/srv/cripta"), _COMPONENTS,
                       root.parent.parent, root.parent, root):
            host._protected(parent, directory=True)
        artifact, prior = _native_artifact(root, plan)
        _need(git_bytes("show", commit + ":" + _NATIVE_ENTRY)
              == (root / _NATIVE_ENTRY).read_bytes(), "BIND_NATIVE_GIT_ENTRY")
        candidate = market_source_dependency_binding(prior, commit, dependency.name)
        prior_root = root
        prefix = "dependency-bind-"
    else:
        root, prior_root = successor.root, successor.prior_root
        commit, baseline = root.name, prior_root.name
        artifact, prior = successor.manifest, successor.prior_unit
        candidate = successor.candidate_unit
        _need(prepared_receipt is not None and type(prepared_pid) is int and prepared_pid > 0,
              "SUCCESSOR_NATIVE_PREPARATION")
        prefix = "successor-activation-"

    def verify_artifacts() -> None:
        if successor is None:
            _need(_native_artifact(root, plan) == (artifact, prior), "BIND_NATIVE_ARTIFACT_DRIFT")
        else:
            successor.verify_prior()
            _sealed_successor_files(root, successor.files)

    def loaded_binding(new: bool, *, pid: int | None = None) -> dict[str, Any]:
        return _native_loaded(
            root if new else prior_root, dependency, commit if new else baseline,
            candidate=new or successor is not None, predecessor_pid=pid,
        )

    owner = BindingOwner("MARKET_SOURCE", _NATIVE_UNIT, "market_source", _NATIVE_ENTRY, "", None)
    key = dep.digest(raw)
    journal = state_root / (prefix + key + ".jsonl")
    backup = backup_root / (prefix + key)
    timing = ReleaseTiming()
    if journal.exists() or journal.is_symlink():
        host._protected(journal)
        _need(0 < journal.stat().st_size <= 8 * 1024 * 1024, "SUCCESSOR_NATIVE_JOURNAL")
        journal_raw = journal.read_bytes()
        events = [json.loads(line) for line in journal_raw.splitlines()]
        _need(journal_raw.endswith(b"\n") and bool(events)
              and events[0]["request_sha256"] == key
              and events[0]["reviewed_main"] == reviewed_main,
              "BIND_NATIVE_RECONCILIATION_REQUIRED")
        if successor is not None:
            verify_artifacts()
            host._protected(backup, directory=True)
            host._protected(backup / "manifest.json")
            saved_proof = (backup / "manifest.json").read_bytes()
            saved_row = json.loads(saved_proof)
            _need(dep.digest(saved_proof) == events[0].get("manifest_sha256")
                  and saved_row.get("artifact_sha256") == dep.digest(artifact)
                  and saved_row.get("request_sha256") == key
                  and saved_row.get("source_commit") == commit
                  and saved_row.get("prior_commit") == baseline
                  and saved_row.get("dependency_digest") == dependency.name,
                  "SUCCESSOR_NATIVE_ACCEPTED_RECEIPT")
            assert prepared_receipt is not None
            saved_bindings = {"prior.service": prior, "candidate.service": candidate,
                              "preparation.json": prepared_receipt}

            def verify_checkpoint() -> None:
                source_check()
                verify_artifacts()
                host._verify_rollback_checkpoint(backup, saved_proof, saved_bindings)

            if saved_row.get("native_early_protocol") == 1:
                _need(saved_row.get("prior_manifest_sha256") == dep.digest(successor.prior_manifest)
                      and saved_row.get("bindings_sha256") == {
                          name: dep.digest(value) for name, value in saved_bindings.items()
                      } and saved_row.get("prior_process", {}).get("pid") == prepared_pid,
                      "SUCCESSOR_NATIVE_EARLY_CHECKPOINT")
                route = _native_early_route(events, baseline=baseline, commit=commit)
                if route is not None:
                    new, rows = route
                    _resume_native_early(
                        events=events, proof=saved_row, new=new, rows=rows, baseline=baseline,
                        commit=commit, dependency=dependency, prior=prior, candidate=candidate,
                        owner=owner, loaded_binding=loaded_binding, verify_checkpoint=verify_checkpoint,
                        journal=journal, timing=timing,
                    )
            return _resume_native_successor(
                events=events, proof=saved_row, baseline=baseline, commit=commit,
                dependency=dependency, prior=prior, candidate=candidate, owner=owner,
                loaded_binding=loaded_binding, verify_checkpoint=verify_checkpoint,
                journal=journal, timing=timing,
            )
        _need(events[-1]["phase"] == "COMPONENT_RUNTIME_ACCEPTED",
              "BIND_NATIVE_RECONCILIATION_REQUIRED")
        _need(_unit_file(owner.unit_path) == candidate, "BIND_NATIVE_ACCEPTED_BINDING")
        _native_loaded(root, dependency, commit, candidate=True)
        _native_retention_restored()
        _native_sample(_native_db(dependency), commit=commit, now=time.time())
        return "COMPONENT_ALREADY_ACCEPTED"

    _need(_unit_file(owner.unit_path) == prior, "BIND_NATIVE_PRIOR_BINDING")
    verify_artifacts()
    if successor is None:
        retry_journal = _native_retry_checkpoint(
            plan, reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
            backup_root=backup_root, prior=prior, candidate=candidate,
        )
        _native_import_parity(root, dependency, commit)
    else:
        retry_journal = None
        _need(_native_import_snapshot(prior_root, dependency, baseline, candidate=True) ==
              _native_import_snapshot(root, dependency, commit, candidate=True),
              "SUCCESSOR_NATIVE_IMPORT_PARITY")
    _native_retention_restored()
    pid = int(host._unit(_NATIVE_UNIT)["MainPID"])
    _need(successor is None or pid == prepared_pid, "SUCCESSOR_NATIVE_PREPARED_PID_DRIFT")
    identity = loaded_binding(False, pid=pid)
    initial = _native_sample(_native_db(dependency), commit=baseline, now=time.time())
    neighbors = {unit: host._neighbor_unit(unit) for unit in _next_monitor_neighbors(owner)}
    backup.mkdir(mode=0o700)
    host._syncdir(backup_root)
    bindings = {"prior.service": prior, "candidate.service": candidate}
    if successor is not None:
        assert prepared_receipt is not None
        bindings["preparation.json"] = prepared_receipt
    proof = dep.canonical({
        "request_sha256": key, "reviewed_main": reviewed_main, "source_commit": commit,
        "artifact_sha256": dep.digest(artifact), "dependency_digest": dependency.name,
        "prior_process": identity, "prior_epoch": initial, "neighbors": neighbors,
        "retry_journal_sha256": retry_journal,
        "timing": timing.receipt(), "migrations": "NONE",
        **({"prior_manifest_sha256": dep.digest(successor.prior_manifest),
            "prior_commit": baseline, "native_early_protocol": 1,
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "bindings_sha256": {
                name: dep.digest(data) for name, data in bindings.items()
            }} if successor is not None else {}),
    })
    for name, data in {**bindings, "manifest.json": proof}.items():
        host._write(backup / name, data, 0, 0o600)
    host._syncdir(backup)
    host._verify_rollback_checkpoint(backup, proof, bindings)
    host._write(journal, dep.canonical({
        "phase": "ADMISSION", "request_sha256": key, "reviewed_main": reviewed_main,
        "manifest_sha256": dep.digest(proof),
    }) + b"\n", 0, 0o600)
    host._syncdir(state_root)

    def record(phase: str, **details: Any) -> None:
        try:
            host._record(journal, phase, **details)
        except Exception:
            raise _JournalUnavailable("COMPONENT_JOURNAL_UNVERIFIED") from None

    def neighbors_check(previous: object) -> None:
        _need({unit: host._neighbor_unit(unit) for unit in neighbors} == previous,
              "BIND_NATIVE_NEIGHBOR_DRIFT")

    def preflight() -> object:
        source_check()
        host._verify_rollback_checkpoint(backup, proof, bindings)
        verify_artifacts()
        _need(loaded_binding(False, pid=pid) == identity, "BIND_NATIVE_PRIOR_PROCESS_DRIFT")
        neighbors_check(neighbors)
        return neighbors

    before: dict[str, Any] | None = None
    terminal: dict[str, Any] | None = None
    terminal_ended = ""
    first: dict[str, Any] | None = None
    current: dict[str, Any] | None = None
    stop_attempted = False
    start_pending = False
    started_identity: dict[str, Any] | None = None
    rollback_snapshot: dict[str, Any] | None = None
    stopped_commit = baseline

    def check_loaded(unit: str, new: bool) -> None:
        _need(unit == _NATIVE_UNIT, "BIND_NATIVE_UNIT_SCOPE")
        loaded_binding(new, pid=pid)

    def before_stop() -> None:
        nonlocal before, terminal, terminal_ended, first, current, stop_attempted, stopped_commit
        fields = host._unit(_NATIVE_UNIT)
        if successor is not None and fields["ActiveState"] == "active":
            expected = identity if rollback_snapshot is None else rollback_snapshot["process"]
            _need(loaded_binding(rollback_snapshot is not None) == expected,
                  "SUCCESSOR_NATIVE_STOP_PROCESS_DRIFT")
        expected_active = (True if successor is not None and fields["ActiveState"] == "active"
                           else None)
        _native_retention_drain(record, deadline=time.monotonic() + timing.startup_seconds,
                                expected_active=expected_active)
        if fields["ActiveState"] in ("inactive", "failed"):
            _need(fields["MainPID"] == "0" and terminal is not None and before is not None,
                  "BIND_NATIVE_STOPPED_PREDECESSOR_UNKNOWN")
            return
        disk = _unit_file(owner.unit_path)
        _need(disk in (prior, candidate), "BIND_NATIVE_STOP_BINDING")
        observed = loaded_binding(disk == candidate, pid=pid)
        if successor is not None:
            _need(str(observed["pid"]) == fields["MainPID"]
                  and (stop_attempted or observed == identity), "SUCCESSOR_NATIVE_STOP_PROCESS_DRIFT")
            if rollback_snapshot is not None:
                _need(rollback_snapshot["kind"] == "RUNNING"
                      and observed == rollback_snapshot["process"]
                      and dep.digest(disk) == rollback_snapshot["binding_sha256"],
                      "SUCCESSOR_NATIVE_ROLLBACK_PROCESS_DRIFT")
        stopped_commit = commit if disk == candidate else baseline
        before = _native_sample(_native_db(dependency), commit=stopped_commit, now=time.time())
        if not stop_attempted:
            _native_progress(initial, before)
        if rollback_snapshot is not None:
            _native_progress(rollback_snapshot["epoch"], before)
        terminal = first = current = None
        terminal_ended = ""
        record("NATIVE_EPOCH_STOP_INTENT", epoch=before, process=fields["MainPID"])
        stop_attempted = True

    def stopped() -> None:
        nonlocal terminal, terminal_ended
        _need(before is not None, "BIND_NATIVE_STOP_INTENT_MISSING")
        assert before is not None
        _, timer, job = _native_retention_read()
        _native_retention_drained(timer, job)
        row = _native_db(dependency, before["session"])
        proof_epoch = _native_gap(row, before, commit=stopped_commit, require_stopped=True)
        ended = row["previous"]["ended"]
        if terminal is None:
            record("NATIVE_TERMINAL_GAP_PROVEN", epoch=proof_epoch, ended=ended)
            terminal, terminal_ended = proof_epoch, ended
        else:
            _need(terminal == proof_epoch and terminal_ended == ended,
                  "BIND_NATIVE_STOPPED_EPOCH_DRIFT")

    def scope_check() -> None:
        nonlocal first, current
        _native_retention_restored()
        disk = _unit_file(owner.unit_path)
        _need(disk in (prior, candidate), "BIND_NATIVE_SCOPE_BINDING")
        active_commit = commit if disk == candidate else baseline
        if terminal is None:
            _need(not stop_attempted, "BIND_NATIVE_TERMINAL_MISSING")
            _native_progress(initial, _native_sample(
                _native_db(dependency), commit=baseline, now=time.time(),
            ))
            return
        if first is not None:
            assert current is not None
            try:
                current = _native_stability_sample(
                    _native_db(dependency, terminal["session"],
                               previous_publication_id=terminal["publication"]["id"]),
                    terminal, current, terminal_ended=terminal_ended, commit=active_commit,
                    prior_commit=stopped_commit, now=time.time(),
                )
            except RuntimeError as exc:
                code = str(exc)
                if re.fullmatch(r"(?:COMPONENT_DEPENDENCY_PREPARE_)?BIND_NATIVE_[A-Z0-9_]{1,80}",
                                code):
                    record("NATIVE_STABILITY_FAILURE", code=code)
                raise
            return
        deadline = time.monotonic() + timing.startup_seconds
        pending_codes: set[str] = set()
        while time.monotonic() < deadline:
            try:
                first = _native_successor(
                    _native_db(dependency, terminal["session"]), terminal,
                    commit=active_commit, prior_commit=stopped_commit, now=time.time(),
                )
                current = first
                record("NATIVE_SUCCESSOR_PROVEN", epoch=first)
                return
            except RuntimeError as exc:
                code = str(exc)
                if code not in _NATIVE_STARTUP_PENDING:
                    if re.fullmatch(
                        r"(?:COMPONENT_DEPENDENCY_PREPARE_)?BIND_NATIVE_[A-Z0-9_]{1,80}", code,
                    ):
                        record("NATIVE_SUCCESSOR_FAILURE", code=code)
                    raise
                if code not in pending_codes:
                    record("NATIVE_SUCCESSOR_WAIT", code=code)
                    pending_codes.add(code)
                time.sleep(timing.startup_poll_seconds)
        record("NATIVE_SUCCESSOR_TIMEOUT", pending_codes=sorted(pending_codes))
        raise RuntimeError("BIND_NATIVE_STARTUP_TIMEOUT")

    class NativeDependencyBindings(FullUnitComponentBindings):
        def _verify_stop_scope(self) -> None:
            # Only the exact timer edge is coordinated. Its worker is never
            # stopped, enabled, edited or started by this transition.
            _, timer, job = _native_retention_read()
            if timer["ActiveState"] == "inactive":
                _native_retention_drained(timer, job)

        def _await_started(self, unit, check):
            def same_pid_check():
                try:
                    check()
                except dep.DependencyClosureBlocked as exc:
                    if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                        "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                        raise
                    raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
            super()._await_started(unit, same_pid_check)

        def stop_owned(self) -> None:
            # A proven stopped predecessor does not require a second STOP.
            if successor is not None and self._state(_NATIVE_UNIT)["ActiveState"] == "inactive":
                self.prove_stopped()
                if rollback_snapshot is not None:
                    _need(rollback_snapshot["kind"] == "STOPPED"
                          and dep.digest(_unit_file(owner.unit_path)) ==
                          rollback_snapshot["binding_sha256"], "SUCCESSOR_NATIVE_ROLLBACK_STOP_DRIFT")
                return
            super().stop_owned()

        def start_owned(self, *, candidate: bool) -> None:
            nonlocal start_pending, started_identity
            start_pending = True
            super().start_owned(candidate=candidate)
            if successor is not None:
                started_identity = loaded_binding(candidate)
            start_pending = False

        def reconcile(self) -> bool:
            if successor is not None and (start_pending or (stop_attempted and terminal is None)):
                return False
            # A failed drain before the source stop must not restart the
            # unchanged producer just to exercise rollback.
            if not stop_attempted:
                try:
                    _need(_unit_file(owner.unit_path) == prior
                          and loaded_binding(False, pid=pid) == identity,
                          "BIND_NATIVE_PRESTOP_PROCESS_DRIFT")
                    _, timer, _ = _native_retention_read()
                    if timer["ActiveState"] == "inactive":
                        record("NATIVE_RETENTION_TIMER_RESTORE_INTENT")
                        host._ctl("start", _NATIVE_RETENTION_TIMER)
                    _native_retention_restored()
                    neighbors_check(neighbors)
                    record("NATIVE_PRESTOP_ABORT_RESTORED")
                except _JournalUnavailable:
                    raise
                except Exception:
                    return False
                return False
            return super().reconcile()

    actuator = NativeDependencyBindings(
        component="MARKET_SOURCE", commit=commit, prior_commit=baseline,
        old=prior, new=candidate, previous_running=True, preflight=preflight,
        loaded_check=check_loaded, signed_check=None, neighbor_check=neighbors_check,
        scope_check=scope_check, stopped_check=stopped,
        dependency_digest=dependency.name, before_stop_check=before_stop,
        sealed_successor=successor is not None,
    )

    def accept() -> None:
        scope_check()
        assert first is not None and current is not None
        loaded = _native_loaded(root, dependency, commit, candidate=True)
        start = last = time.monotonic()
        samples = 0
        while time.monotonic() - start < timing.total_seconds:
            time.sleep(timing.sample_seconds)
            actuator.verify(candidate=True)
            neighbors_check(neighbors)
            _need(_native_loaded(root, dependency, commit, candidate=True) == loaded,
                  "BIND_NATIVE_STABILITY_PROCESS")
            scope_check()
            now = time.monotonic()
            _need(now - last <= timing.max_sample_gap_seconds, "BIND_NATIVE_SAMPLE_GAP")
            last = now
            samples += 1
            if now - start >= timing.stability_seconds:
                _native_progress(first, current, require_progress=True)
                record("NATIVE_DEPENDENCY_STABILITY_PROVEN", seconds=now-start,
                       samples=samples, process=loaded, epoch=current,
                       retained_terminal=terminal, financial_readiness="NOT_CHECKED_HERE")
                return
        raise RuntimeError("BIND_NATIVE_STABILITY_TIMEOUT")

    def phase_record(phase: str) -> None:
        nonlocal rollback_snapshot
        if successor is not None and phase == "ROLLBACK_STOP_INTENT":
            source_check()
            host._verify_rollback_checkpoint(backup, proof, bindings)
            verify_artifacts()
            neighbors_check(neighbors)
            disk = _unit_file(owner.unit_path)
            _need(disk in (prior, candidate), "SUCCESSOR_NATIVE_ROLLBACK_BINDING")
            fields = host._unit(_NATIVE_UNIT)
            if fields["ActiveState"] == "active":
                _need(disk == candidate and started_identity is not None
                      and loaded_binding(True) == started_identity and terminal is not None,
                      "SUCCESSOR_NATIVE_ROLLBACK_PROCESS_DRIFT")
                _native_retention_restored()
                assert terminal is not None
                if first is None:
                    epoch = _native_successor(
                        _native_db(dependency, terminal["session"]), terminal,
                        commit=commit, prior_commit=stopped_commit, now=time.time(),
                    )
                else:
                    epoch = _native_sample(_native_db(dependency), commit=commit, now=time.time(),
                                           session=first["session"])
                    _native_progress(first, epoch)
                _need(loaded_binding(True) == started_identity,
                      "SUCCESSOR_NATIVE_ROLLBACK_PROCESS_DRIFT")
                rollback_snapshot = {"kind": "RUNNING", "binding_sha256": dep.digest(disk),
                                     "process": started_identity, "epoch": epoch}
            else:
                _need(fields["ActiveState"] == "inactive" and fields["SubState"] == "dead"
                      and fields["MainPID"] == "0" and terminal is not None and not start_pending
                      and started_identity is None, "SUCCESSOR_NATIVE_ROLLBACK_STOP_UNKNOWN")
                stopped()
                rollback_snapshot = {"kind": "STOPPED", "binding_sha256": dep.digest(disk),
                                     "epoch": terminal, "ended": terminal_ended}
            record(phase, rollback_snapshot=rollback_snapshot)
            return
        record(phase, **({
            "dependency_digest": dependency.name,
            "source_commit": commit if phase == "COMPONENT_RUNTIME_ACCEPTED" else baseline,
            "neighbors_unchanged": True,
            **({"registry_processes": {_NATIVE_UNIT: loaded_binding(
                phase == "COMPONENT_RUNTIME_ACCEPTED",
            )}} if successor is not None else {}),
        } if phase in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ROLLBACK_VERIFIED") else {}))

    return transition_component(actuator, record=phase_record, accept=accept,
                                exercise_rollback=False, scope_only=True)


def _private_dependency_pythonpath(root: Path, dependency: Path) -> str:
    return ":".join(map(str, (
        root / "src", root / "operations/connectivity", root / "research/server/connectivity",
        dependency / "usr/lib/python3.12/site-packages",
    )))


def _private_dependency_import(root: Path, dependency: Path) -> None:
    """Same source and schema contract; actual sealed Python, no Exchange call."""
    code = """
import json,sys,socket
from pathlib import Path
def blocked(*args,**kwargs):
    raise RuntimeError('BIND_PRIVATE_IMPORT_SIDE_EFFECT')
socket.socket.connect=blocked
socket.create_connection=blocked
import psycopg,websocket,private_runtime,runtime_schema
root=Path(sys.argv[1])
dep=Path(sys.argv[2])
assert all(Path(m.__file__).resolve().is_relative_to(root)
           for m in (private_runtime,runtime_schema))
assert all(Path(m.__file__).resolve().is_relative_to(dep)
           for m in (psycopg,websocket))
assert callable(private_runtime.main)
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    options="-c default_transaction_read_only=on -c statement_timeout=7000") as db:
    assert db.execute("SELECT current_user,current_database(),"
                      "current_setting('transaction_read_only')").fetchone()==(
                          "cripta","cripta","on")
    runtime_schema.validate_runtime_schema_contract(db)
print('BIND_PRIVATE_IMPORT_PASS')
"""
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=25", "/usr/bin/env",
        "PYTHONPATH=" + _private_dependency_pythonpath(root, dependency),
        str(dependency / dep._LAUNCHER), "-B", "-S", "-P", "-c", code,
        str(root), str(dependency),
    ], capture_output=True, text=True, timeout=30,
       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    _need(result.returncode == 0 and result.stdout.strip() == "BIND_PRIVATE_IMPORT_PASS",
          "BIND_PRIVATE_IMPORT_SCHEMA")


def _private_dependency_loaded(unit: str, root: Path, commit: str,
                               dependency: Path, *, candidate: bool) -> dict[str, Any]:
    from component_release_host import _loaded

    identity = _loaded(unit, root, _TRADING_PRIVATE, commit=commit)
    proc = Path("/proc") / str(identity["pid"])
    suffix = ("--sub-account=" + _TRADING_SUB,) if "@" in unit else ()
    _need(_loaded_entry_matches((proc / "cmdline").read_bytes(), root / _TRADING_PRIVATE,
                                suffix), "BIND_PRIVATE_ENTRY")
    if candidate:
        dep.verify_loaded(dependency, identity["pid"])
        env = (proc / "environ").read_bytes().split(b"\0")
        expected = _private_dependency_pythonpath(root, dependency).encode()
        _need([v for v in env if v.startswith(b"PYTHONPATH=")]
              == [b"PYTHONPATH=" + expected], "BIND_PRIVATE_IMPORT_PATH")
    else:
        expected_args = [str(root / ".venv/bin/python").encode(), b"-B",
                         str(root / _TRADING_PRIVATE).encode(),
                         *(arg.encode() for arg in suffix), b""]
        _need((proc / "cmdline").read_bytes().split(b"\0") == expected_args
              and dep._file_digest(proc / "exe") == dep._file_digest(dependency / dep._PYTHON),
              "BIND_PRIVATE_PRIOR_EXECUTABLE")
    return identity



_PRIVATE_SUCCESSOR_SCHEMA = "PRIVATE_RUNTIME_SEALED_SUCCESSOR_V1"


def _private_units() -> tuple[str, str]:
    return "cripta-private-runtime.service", "cripta-private-runtime@" + _TRADING_SUB + ".service"


def _private_sealed_bindings(commit: str, dependency: Path) -> dict[str, bytes]:
    from component_release_runtime import pinned_binding

    return {unit: trading_dependency_binding(
        component="PRIVATE_RUNTIME", unit=unit, sub=_TRADING_SUB,
        prior=pinned_binding("PRIVATE_RUNTIME", unit, commit),
        source_commit=commit, dependency_digest=dependency.name,
    ) for unit in _private_units()}


def _private_pair_bytes(bindings: dict[str, bytes]) -> bytes:
    _need(set(bindings) == set(_private_units()), "SUCCESSOR_PRIVATE_UNIT_SET")
    return dep.canonical({unit: dep.digest(raw) for unit, raw in bindings.items()})


def _private_source_archive(commit: str, git_bytes: Callable[..., bytes]) -> dict[str, bytes]:
    from component_release_host import _PRIVATE_FILES, archive_files

    files = archive_files(git_bytes("archive", "--format=tar", commit, "--", *_PRIVATE_FILES))
    _need(set(_PRIVATE_FILES[1:]) <= set(files)
          and "src/bybit_workbench/__init__.py" in files
          and all(p.startswith("src/") or p in _PRIVATE_FILES[1:] for p in files),
          "SUCCESSOR_PRIVATE_SOURCE_SET")
    return files


@dataclass(frozen=True)
class _PrivateSuccessor:
    old: Path
    root: Path
    manifest: bytes
    prior_manifest: bytes
    files: dict[str, bytes]
    previous: dict[str, bytes]
    candidate: dict[str, bytes]
    verify_prior: Callable[[], None]


def _private_successor_files(
    plan: dict[str, Any], prior_files: dict[str, bytes], prior_manifest: bytes,
    dependency: Path, git_bytes: Callable[..., bytes],
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    root = _COMPONENTS / "private_runtime" / "releases" / commit
    sources = _private_source_archive(commit, git_bytes)
    unchanged = ("operations/runtime/runtime_requirements.lock", "pyproject.toml", "uv.lock")
    _need(all(sources[name] == prior_files.get(name) for name in unchanged),
          "SUCCESSOR_PRIVATE_DEPENDENCY_CHANGE")
    prior_sources = {p: data for p, data in prior_files.items()
                     if p not in ("release.env", "INSTALLED_COMMIT", "COMPONENT_MANIFEST.json")
                     and not p.startswith("signed-client/")}
    _need(prior_sources != sources, "SUCCESSOR_NO_EXECUTABLE_DELTA")
    client = {p: data for p, data in prior_files.items() if p.startswith("signed-client/")}
    _need(bool(client), "SUCCESSOR_PRIVATE_SIGNED_CLIENT")
    files = {**sources, **client}
    paths = ":".join(str(root / p) for p in (
        "src", "operations/connectivity", "research/server/connectivity",
    ))
    files["release.env"] = (
        "CRIPTA_RELEASE_COMMIT=" + commit + "\nPYTHONPATH=" + paths + "\n"
    ).encode("ascii")
    files["INSTALLED_COMMIT"] = (commit + "\n").encode("ascii")
    bindings = _private_sealed_bindings(commit, dependency)
    files["COMPONENT_MANIFEST.json"] = dep.canonical({
        "schema": _PRIVATE_SUCCESSOR_SCHEMA, "component": "PRIVATE_RUNTIME",
        "payload_commit": commit, "baseline_commit": baseline,
        "dependency_digest": dependency.name, "prior_manifest_sha256": dep.digest(prior_manifest),
        "unit_sha256": dep.digest(_private_pair_bytes(bindings)),
        "files": {name: dep.digest(data) for name, data in files.items()},
        "signed_client": {name: dep.digest(data) for name, data in client.items()},
        "changed_sources": sorted(p for p in set(sources) | set(prior_sources)
                                  if sources.get(p) != prior_sources.get(p)),
    })
    return files, bindings


def _private_successor_inputs(
    plan: dict[str, Any], *, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, dependency: Path,
) -> _PrivateSuccessor:
    import component_release_host as host

    _need(plan["component"] == "PRIVATE_RUNTIME"
          and dependency.name == plan["dependency_digest"], "SUCCESSOR_PRIVATE_SCOPE")
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    main, key = plan["prior_binding_main"], plan["prior_binding_request_sha256"]
    git_bytes("merge-base", "--is-ancestor", baseline, commit)
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    old = _COMPONENTS / "private_runtime" / "releases" / baseline
    root = old.parent / commit
    host._protected(old, directory=True)
    host._protected(old / "COMPONENT_MANIFEST.json")
    prior_manifest = (old / "COMPONENT_MANIFEST.json").read_bytes()
    _need(dep.digest(prior_manifest) == plan["prior_manifest_sha256"],
          "SUCCESSOR_PRIVATE_PRIOR_MANIFEST")
    meta = json.loads(prior_manifest)
    reviewed = _reviewed_request_bytes(main, key, git_bytes)
    repeated = meta.get("schema") == _PRIVATE_SUCCESSOR_SCHEMA
    if repeated:
        selection, prepared = _selected_successor_preparation(
            reviewed, reviewed_main=main, git_bytes=git_bytes,
        )
        old_plan = _successor_request(prepared)
        _need(dep.digest(reviewed) == key, "SUCCESSOR_PRIVATE_PRIOR_REQUEST")
        prefix = "successor-activation-"
    else:
        members = [r for r in _binding_members(reviewed) if dep.digest(r) == key]
        _need(len(members) == 1, "SUCCESSOR_PRIVATE_PRIOR_REQUEST")
        old_plan = parse_binding_request(members[0])
        prefix = "dependency-bind-"
    _need(old_plan["component"] == "PRIVATE_RUNTIME" and old_plan["source_commit"] == baseline
          and old_plan["dependency_digest"] == dependency.name, "SUCCESSOR_PRIVATE_PRIOR_SCOPE")
    journal, backup = state_root / (prefix + key + ".jsonl"), backup_root / (prefix + key)
    info = host._protected(journal)
    _need(0 < info.st_size <= 8 * 1024 * 1024, "SUCCESSOR_PRIVATE_JOURNAL")
    journal_raw = host._read_evidence(journal, 8 * 1024 * 1024, expected=info)
    events = [json.loads(line) for line in journal_raw.splitlines()]
    _need(journal_raw.endswith(b"\n") and len(events) >= 2
          and events[0].get("phase") == "ADMISSION"
          and events[0].get("request_sha256") == key
          and events[0].get("reviewed_main") == main
          and events[-1].get("phase") == "COMPONENT_RUNTIME_ACCEPTED"
          and events[-1].get("source_commit") == baseline
          and events[-1].get("dependency_digest") == dependency.name
          and events[-1].get("neighbors_unchanged") is True, "SUCCESSOR_PRIVATE_PRIOR_ACCEPTANCE")
    host._protected(backup, directory=True)
    host._protected(backup / "manifest.json")
    proof = host._read_evidence(backup / "manifest.json")
    _need(dep.digest(proof) == events[0].get("manifest_sha256")
          and json.loads(proof).get("source_manifest_sha256") == dep.digest(prior_manifest),
          "SUCCESSOR_PRIVATE_PRIOR_CHECKPOINT")
    previous = _private_sealed_bindings(baseline, dependency)
    _need(dep.digest(_private_pair_bytes(previous)) == plan["prior_unit_sha256"],
          "SUCCESSOR_PRIVATE_PRIOR_UNIT")
    bindings = {}
    for unit, expected in previous.items():
        for suffix in (".prior", ".candidate"):
            name = unit + suffix
            host._protected(backup / name)
            bindings[name] = host._read_evidence(backup / name)
        _need(bindings[unit + ".candidate"] == expected, "SUCCESSOR_PRIVATE_PRIOR_BINDING")
    if repeated:
        host._protected(backup / "preparation.json")
        receipt = host._read_evidence(backup / "preparation.json")
        bindings["preparation.json"] = receipt
        pids = json.loads(receipt)["prior_pids"]
        _verify_successor_prepared_receipt(
            selection, prepared, receipt, manifest=prior_manifest,
            candidate_unit=_private_pair_bytes(previous), prior_pid=pids[_private_units()[0]],
            prior_pids=pids,
        )
        prior_files = _private_source_archive(baseline, git_bytes)
        for name, digest in meta["signed_client"].items():
            _need(name.startswith("signed-client/") and ".." not in Path(name).parts,
                  "SUCCESSOR_PRIVATE_CLIENT_SCOPE")
            host._protected(old / name)
            data = (old / name).read_bytes()
            _need(dep.digest(data) == digest, "SUCCESSOR_PRIVATE_CLIENT_DRIFT")
            prior_files[name] = data
        for name in ("release.env", "INSTALLED_COMMIT"):
            host._protected(old / name)
            prior_files[name] = (old / name).read_bytes()
        _need(meta.get("payload_commit") == baseline and meta.get("component") == "PRIVATE_RUNTIME"
              and meta.get("dependency_digest") == dependency.name
              and meta.get("unit_sha256") == dep.digest(_private_pair_bytes(previous))
              and meta.get("files") == {p: dep.digest(data) for p, data in prior_files.items()}
              and prior_files["INSTALLED_COMMIT"] == (baseline + "\n").encode("ascii"),
              "SUCCESSOR_PRIVATE_PRIOR_SOURCE")
        prior_files["COMPONENT_MANIFEST.json"] = prior_manifest

        def artifact_check() -> None:
            _sealed_successor_files(old, prior_files)
    else:
        prior_main = old_plan["prior_request_main"]
        git_bytes("merge-base", "--is-ancestor", prior_main, reviewed_main)
        prior_raw = host._private_request_at(prior_main, git_bytes)
        prior_plan = host.parse_request(prior_raw)
        _need(dep.digest(prior_raw) == old_plan["prior_request_sha256"]
              and prior_plan["payload"] == baseline and prior_plan["sub_account"] == _TRADING_SUB,
              "SUCCESSOR_PRIVATE_ORIGINAL_REQUEST")
        prior_files = host._candidate_files(
            prior_plan, prior_plan.get("helper_commit", prior_main), git_bytes, old,
        )

        def artifact_check() -> None:
            host._verify_artifact(old, prior_files, prior_plan["dependency_fingerprint"],
                                  prior_manifest)

    def verify_prior() -> None:
        _need(host._read_evidence(journal, 8 * 1024 * 1024) == journal_raw, "SUCCESSOR_PRIVATE_PRIOR_JOURNAL_DRIFT")
        host._verify_rollback_checkpoint(backup, proof, bindings)
        artifact_check()

    verify_prior()
    files, candidate = _private_successor_files(plan, prior_files, prior_manifest,
                                                 dependency, git_bytes)
    return _PrivateSuccessor(old, root, files["COMPONENT_MANIFEST.json"], prior_manifest,
                             files, previous, candidate, verify_prior)


def _private_entry_artifact(
    dependency: Path, commit: str, *, reviewed_main: str, git_bytes: Callable[..., bytes],
) -> bytes:
    """Verify the fixed SUB artifact even while its process is stopped."""
    from component_release_host import _protected

    owner = _TRADING_ENTRY_OWNERS["ENTRY_SUB"]
    _need(isinstance(commit, str) and re.fullmatch(r"[a-f0-9]{40}", commit) is not None,
          "SUCCESSOR_PRIVATE_DEPENDENT_COMMIT")
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    root = _COMPONENTS / owner.root_name / "releases" / commit
    _protected(root / "COMPONENT_MANIFEST.json")
    manifest = (root / "COMPONENT_MANIFEST.json").read_bytes()
    meta = json.loads(manifest)
    selected, files = _entry_successor_sources(owner, commit, git_bytes)
    entry = git_bytes("show", commit + ":" + owner.entry)
    unit = owner_binding(
        selected, git_bytes("show", reviewed_main + ":" + owner.prior_fixture), root, dependency,
    )
    _need(meta.get("component") == owner.component and meta.get("source_commit") == commit
          and meta.get("dependency_digest") == dependency.name
          and meta.get("source_sha256") == dep.digest(entry)
          and meta.get("unit_sha256") == dep.digest(unit)
          and meta.get("local_sources") == {p: dep.digest(data) for p, data in files.items()}
          and _unit_file(owner.unit_path) == unit, "SUCCESSOR_PRIVATE_DEPENDENT_ARTIFACT")
    _sealed_successor_files(root, {**files, owner.entry: entry,
                                  "COMPONENT_MANIFEST.json": manifest,
                                  "INSTALLED_COMMIT": (commit + "\n").encode("ascii")})
    return unit


def _private_selected_entry(
    dependency: Path, account: str, connector: str, *, reviewed_main: str,
    git_bytes: Callable[..., bytes],
) -> str:
    from component_release_host import _unit

    _need(account == _TRADING_SUB, "SUCCESSOR_PRIVATE_DEPENDENT_SCOPE")
    owner = _TRADING_ENTRY_OWNERS["ENTRY_SUB"]
    row = _entry_db(dependency, account)
    commit = row.get("release_commit")
    _need(isinstance(commit, str), "SUCCESSOR_PRIVATE_DEPENDENT_COMMIT")
    _private_entry_artifact(dependency, commit, reviewed_main=reviewed_main, git_bytes=git_bytes)
    root = _COMPONENTS / owner.root_name / "releases" / commit
    pid = int(_unit(owner.unit)["MainPID"])
    _need(pid > 0, "SUCCESSOR_PRIVATE_DEPENDENT_PROCESS")
    dep.verify_loaded(dependency, pid)
    _entry_successor_health(owner, root, dependency, pid, expected_connector=connector)
    return commit


def _prepare_private_successor_locked(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, dependency: Path,
) -> str:
    import component_release_host as host
    from component_release_runtime import SystemdComponentBindings

    plan = _successor_request(raw)
    package = _private_successor_inputs(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        state_root=state_root, backup_root=backup_root, dependency=dependency,
    )
    marker = package.old.parent.parent / "COMPONENT_INSTALLED_COMMIT"

    def read_prior() -> dict[str, int]:
        host._protected(marker)
        _need(marker.read_bytes() == (package.old.name + "\n").encode("ascii"),
              "SUCCESSOR_PRIVATE_MARKER")
        pids = {}
        for unit, binding in package.previous.items():
            _need(SystemdComponentBindings._read(SystemdComponentBindings._path(unit)) == binding,
                  "SUCCESSOR_PRIVATE_PRIOR_UNIT")
            pids[unit] = _private_dependency_loaded(
                unit, package.old, package.old.name, dependency, candidate=True,
            )["pid"]
        return pids

    source_check()
    before = read_prior()
    _stage_sealed_successor_files(package.root, package.files)
    _private_dependency_import(package.old, dependency)
    _private_dependency_import(package.root, dependency)
    source_check()
    package.verify_prior()
    _need(read_prior() == before, "SUCCESSOR_PRIVATE_PRIOR_DRIFT")
    return _persist_successor_preparation(
        state_root, raw, manifest=package.manifest,
        candidate_unit=_private_pair_bytes(package.candidate),
        prior_pid=before[_private_units()[0]], prior_pids=before,
    )


def _activate_private_successor_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, *,
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, dependency: Path,
    compatibility_check: Callable[[str, str, str], None],
) -> str:
    from component_release_host import _protected

    plan = _successor_request(prepared)
    package = _private_successor_inputs(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        state_root=state_root, backup_root=backup_root, dependency=dependency,
    )
    _sealed_successor_files(package.root, package.files)
    receipt_path = state_root / ("successor-" + dep.digest(prepared) + ".json")
    _protected(receipt_path)
    receipt = receipt_path.read_bytes()
    _need(0 < len(receipt) <= 4096, "SUCCESSOR_RECEIPT_BOUNDS")
    pids = json.loads(receipt)["prior_pids"]
    _verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=package.manifest,
        candidate_unit=_private_pair_bytes(package.candidate),
        prior_pid=pids[_private_units()[0]], prior_pids=pids,
    )
    return _bind_private_dependency_locked(
        raw, entry_sub_raw=b"", reviewed_main=reviewed_main, git_bytes=git_bytes,
        source_check=source_check, state_root=state_root, backup_root=backup_root,
        dependency=dependency, successor=package, preparation=receipt, prepared_pids=pids,
        compatibility_check=compatibility_check,
    )


_PRIVATE_STOP_PHASES = frozenset({"PRIVATE_MEMBER_STOP_INTENT",
                                  "PRIVATE_MEMBER_STOP_VERIFIED"})
_PRIVATE_START_PHASES = frozenset({"PRIVATE_MEMBER_START_INTENT",
                                   "PRIVATE_MEMBER_START_VERIFIED"})
_PRIVATE_MEMBER_PHASES = _PRIVATE_STOP_PHASES | _PRIVATE_START_PHASES


def _private_stop_progress(
    events: list[dict[str, Any]], *, new: bool, members: tuple[str, ...],
    initial: dict[str, dict[str, Any] | None],
) -> tuple[int, str | None]:
    _need(set(initial) == set(members) and all(
        value is None or (isinstance(value, dict) and type(value.get("pid")) is int
                          and (value["pid"] > 0 or (value["pid"] == 0
                                                   and value.get("failed") is True)))
        for value in initial.values()), "SUCCESSOR_PRIVATE_STOP_BASELINE")
    complete = 0
    pending: str | None = None
    for row in events:
        _need(complete < len(members), "SUCCESSOR_PRIVATE_STOP_JOURNAL")
        unit = members[complete]
        _need(row.get("unit") == unit and row.get("candidate") is new,
              "SUCCESSOR_PRIVATE_STOP_JOURNAL")
        if pending is None and initial[unit] is not None:
            _need(row.get("phase") == "PRIVATE_MEMBER_STOP_INTENT"
                  and row.get("identity") == initial[unit], "SUCCESSOR_PRIVATE_STOP_JOURNAL")
            pending = unit
        else:
            _need(row.get("phase") == "PRIVATE_MEMBER_STOP_VERIFIED"
                  and row.get("already_stopped") is (initial[unit] is None),
                  "SUCCESSOR_PRIVATE_STOP_JOURNAL")
            complete += 1
            pending = None
    return complete, pending


def _private_stop_members(
    events: list[dict[str, Any]], *, new: bool, members: tuple[str, ...],
    initial: dict[str, dict[str, Any] | None],
    observe: Callable[[str], dict[str, Any] | None], guard: Callable[[], None],
    stop: Callable[[str], None], record: Callable[..., None],
) -> None:
    """Continue a dependent-first stop prefix; never replay an uncertain command."""
    _need(members == (_TRADING_ENTRY_OWNERS["ENTRY_SUB"].unit, *_private_units()),
          "SUCCESSOR_PRIVATE_STOP_SCOPE")
    complete, pending = _private_stop_progress(events, new=new, members=members, initial=initial)

    def snapshot() -> None:
        guard()
        states = {unit: observe(unit) for unit in members}
        guard()
        _need(all(states[u] is None for u in members[:complete]),
              "SUCCESSOR_PRIVATE_STOP_COMPLETED_DRIFT")
        _need(pending is None or states[pending] is None,
              "SUCCESSOR_PRIVATE_MEMBER_STOP_UNKNOWN")
        _need(all(states[u] == initial[u] for u in members[complete:] if u != pending),
              "SUCCESSOR_PRIVATE_STOP_UNRECORDED_DRIFT")

    snapshot()
    if pending is not None:
        record("PRIVATE_MEMBER_STOP_VERIFIED", unit=pending, candidate=new, already_stopped=False)
        complete += 1
        pending = None
    for unit in members[complete:]:
        snapshot()
        if initial[unit] is None:
            record("PRIVATE_MEMBER_STOP_VERIFIED", unit=unit, candidate=new, already_stopped=True)
        else:
            record("PRIVATE_MEMBER_STOP_INTENT", unit=unit, candidate=new, identity=initial[unit])
            stop(unit)
            pending = unit
            snapshot()
            record("PRIVATE_MEMBER_STOP_VERIFIED", unit=unit, candidate=new, already_stopped=False)
            pending = None
        complete += 1
    snapshot()


def _private_stop_windows(
    events: list[dict[str, Any]], *, protocol: bool, members: tuple[str, ...],
) -> dict[bool, tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Validate every STOP window, including completed predecessors of rollback."""
    windows: dict[bool, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    active: bool | None = None
    for row in events:
        phase = row["phase"]
        if phase in _PRIVATE_STOP_PHASES:
            _need(protocol and active is not None, "SUCCESSOR_PRIVATE_STOP_JOURNAL")
            assert active is not None
            windows[active][1].append(row)
            continue
        if active is not None:
            initial, records = windows[active]
            _need(_private_stop_progress(records, new=active, members=members,
                                         initial=initial["identities"]) == (len(members), None),
                  "SUCCESSOR_PRIVATE_STOP_INCOMPLETE")
            active = None
        if protocol and phase in ("DEPLOY_STOP_INTENT", "ROLLBACK_STOP_INTENT"):
            active = phase == "DEPLOY_STOP_INTENT"
            saved = row.get("stop_snapshot")
            _need(active not in windows and isinstance(saved, dict)
                  and set(saved) == {"boot_id", "bindings", "identities"}
                  and isinstance(saved["identities"], dict)
                  and isinstance(saved["bindings"], dict)
                  and isinstance(saved["boot_id"], str),
                  "SUCCESSOR_PRIVATE_STOP_SNAPSHOT")
            windows[active] = (saved, [])
    if active is not None:
        initial, records = windows[active]
        _private_stop_progress(records, new=active, members=members, initial=initial["identities"])
    return windows


def _private_start_members(
    events: list[dict[str, Any]], *, new: bool, members: tuple[str, ...],
    observe: Callable[[str], dict[str, Any] | None], guard: Callable[[], None],
    start: Callable[[str], None], record: Callable[..., None],
) -> None:
    """Resume a strict member prefix; an uncertain start is NEVER reissued."""
    _need(members == (*_private_units(), _TRADING_ENTRY_OWNERS["ENTRY_SUB"].unit),
          "SUCCESSOR_PRIVATE_MEMBER_SCOPE")
    complete: dict[str, dict[str, Any]] = {}
    pending: str | None = None
    for row in events:
        _need(len(complete) < len(members), "SUCCESSOR_PRIVATE_MEMBER_JOURNAL")
        unit = members[len(complete)]
        _need(row.get("unit") == unit and row.get("candidate") is new,
              "SUCCESSOR_PRIVATE_MEMBER_JOURNAL")
        if pending is None:
            _need(row.get("phase") == "PRIVATE_MEMBER_START_INTENT",
                  "SUCCESSOR_PRIVATE_MEMBER_JOURNAL")
            pending = unit
        else:
            identity = row.get("identity")
            _need(row.get("phase") == "PRIVATE_MEMBER_START_VERIFIED"
                  and isinstance(identity, dict) and type(identity.get("pid")) is int
                  and identity["pid"] > 0, "SUCCESSOR_PRIVATE_MEMBER_JOURNAL")
            complete[unit] = identity
            pending = None

    def snapshot() -> dict[str, dict[str, Any] | None]:
        guard()
        states = {unit: observe(unit) for unit in members}
        _need(all(states[unit] == identity for unit, identity in complete.items()),
              "SUCCESSOR_PRIVATE_MEMBER_IDENTITY_DRIFT")
        _need(pending is None or states[pending] is not None,
              "SUCCESSOR_PRIVATE_MEMBER_START_UNKNOWN")
        _need(all(states[unit] is None for unit in members
                  if unit not in complete and unit != pending),
              "SUCCESSOR_PRIVATE_MEMBER_UNRECORDED_START")
        return states

    initial = snapshot()
    if pending is not None:
        identity = initial[pending]
        assert identity is not None
        record("PRIVATE_MEMBER_START_VERIFIED", unit=pending, candidate=new, identity=identity)
        complete[pending] = identity
        pending = None
    for unit in members[len(complete):]:
        snapshot()
        record("PRIVATE_MEMBER_START_INTENT", unit=unit, candidate=new)
        start(unit)
        guard()
        identity = observe(unit)
        _need(identity is not None, "SUCCESSOR_PRIVATE_MEMBER_START_UNKNOWN")
        assert identity is not None
        record("PRIVATE_MEMBER_START_VERIFIED", unit=unit, candidate=new, identity=identity)
        complete[unit] = identity
    snapshot()


def _private_resume_start_route(events: list[dict[str, Any]]) -> tuple[bool, str] | None:
    """Select only the exact early transaction prefix, never an unknown failure."""
    # Member records belong strictly to their direction and action window.
    active: bool | None = None
    allowed: frozenset[str] = frozenset()
    for row in events:
        phase = row["phase"]
        if phase in _PRIVATE_MEMBER_PHASES:
            _need(active is not None and row.get("candidate") is active and phase in allowed,
                  "SUCCESSOR_PRIVATE_MEMBER_JOURNAL")
        elif phase in ("DEPLOY_START_INTENT", "ROLLBACK_START_INTENT",
                       "DEPLOY_STOP_INTENT", "ROLLBACK_STOP_INTENT"):
            active = phase.startswith("DEPLOY_")
            allowed = _PRIVATE_STOP_PHASES if phase.endswith("STOP_INTENT") else _PRIVATE_START_PHASES
        else:
            active = None
            allowed = frozenset()
    common = [row["phase"] for row in events if row["phase"] not in _PRIVATE_MEMBER_PHASES]
    forward = ["ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT",
               "DEPLOY_BINDING_INTENT", "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT"]
    if 3 <= len(common) <= len(forward) and common == forward[:len(common)]:
        return True, common[-1]
    failures = [i for i, phase in enumerate(common) if phase.startswith("COMPONENT_FAILURE_CAUSE:")]
    if len(failures) == 1:
        cut = failures[0]
        tail = ["COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT",
                "ROLLBACK_BINDING_INTENT", "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT"]
        prefix = forward + ["DEPLOY_IDENTITY_VERIFIED", "DEPLOY_SCOPE_VERIFIED",
                            "COMPONENT_RUNTIME_ACCEPTANCE_PENDING"]
        suffix = common[cut+1:]
        if (3 <= cut <= len(prefix) and common[:cut] == prefix[:cut]
                and 2 <= len(suffix) <= len(tail) and suffix == tail[:len(suffix)]):
            return False, common[-1]
    return None


def _private_member_configs() -> dict[str, Any]:
    """Seal every unchanged base unit/config; only two reviewed drop-ins may change."""
    import component_release_host as host
    from component_release_runtime import SystemdComponentBindings

    units = _private_units()
    dependent = _TRADING_ENTRY_OWNERS["ENTRY_SUB"].unit
    configs = {}
    for unit in (*units, dependent):
        row = host._neighbor_unit(unit)
        hashes = dict(row["config_sha256"])
        if unit in units:
            path = str(SystemdComponentBindings._path(unit))
            _need(path in hashes, "SUCCESSOR_PRIVATE_MEMBER_CONFIG")
            del hashes[path]
        configs[unit] = {"fragment": row["FragmentPath"], "dropins": row["DropInPaths"],
                         "hashes": hashes}
    return configs


def _private_manager_command(raw: bytes, fields: dict[str, str]) -> bool:
    """Check selected stopped-manager argv and cwd before issuing a start."""
    lines = raw.decode("ascii").splitlines()
    commands = [line[10:] for line in lines if line.startswith("ExecStart=") and line[10:]]
    roots = [line[17:] for line in lines if line.startswith("WorkingDirectory=")]
    argv = re.findall(r"argv\[\]=(.*?) ;", fields["ExecStart"])
    return (len(commands) == len(roots) == 1
            and argv == [commands[0].replace("%i", _TRADING_SUB)]
            and fields["WorkingDirectory"] == roots[0])


def _private_continue_stopped(
    *, phase: str, new: bool, stopped: Callable[[], None],
    guard: Callable[[], None], read_bindings: Callable[[], dict[str, bytes | None]],
    chosen: dict[str, bytes], other: dict[str, bytes],
    switch: Callable[[], None], reload_needed: Callable[[], bool],
    reload: Callable[[], None], verify_manager: Callable[[], None], record: Callable[..., None],
) -> None:
    """All three members must already be stopped; never repeat a stop command."""
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    _need(phase in (prefix + "STOP_INTENT", prefix + "BINDING_INTENT",
                    prefix + "RELOAD_INTENT"), "SUCCESSOR_PRIVATE_EARLY_PHASE")
    guard()
    stopped()
    current = read_bindings()
    _need(set(current) == set(chosen) == set(other)
          and all(current[u] in (chosen[u], other[u]) for u in chosen),
          "SUCCESSOR_PRIVATE_EARLY_BINDING_DRIFT")
    if phase == prefix + "STOP_INTENT":
        _need(not new or current == other, "SUCCESSOR_PRIVATE_UNRECORDED_BINDING")
        record(prefix + "BINDING_INTENT")
    if phase != prefix + "RELOAD_INTENT":
        if current != chosen:
            guard()
            stopped()
            switch()
        _need(read_bindings() == chosen, "SUCCESSOR_PRIVATE_EARLY_BINDING_DRIFT")
        record(prefix + "RELOAD_INTENT")
    else:
        _need(current == chosen, "SUCCESSOR_PRIVATE_EARLY_BINDING_DRIFT")
    guard()
    stopped()
    if reload_needed():
        reload()
    guard()
    stopped()
    verify_manager()
    record(prefix + "START_INTENT")


def _private_resume_marker(
    events: list[dict[str, Any]], *, baseline: str, commit: str, marker: str, new: bool,
) -> tuple[bool, bool]:
    """A durable marker intent is reconciled, not repeated blindly."""
    marker_phases = ("PRIVATE_MARKER_SWITCH_INTENT", "PRIVATE_MARKER_SWITCH_VERIFIED")
    rows = [(i, row) for i, row in enumerate(events) if row.get("phase") in marker_phases]
    _need(marker in (baseline, commit), "SUCCESSOR_PRIVATE_MARKER_DRIFT")
    if not rows:
        _need(marker == baseline, "SUCCESSOR_PRIVATE_UNRECORDED_MARKER")
        return False, False
    _need(new and len(rows) in (1, 2), "SUCCESSOR_PRIVATE_MARKER_PHASE")
    index, intent = rows[0]
    _need(intent.get("phase") == "PRIVATE_MARKER_SWITCH_INTENT"
          and intent.get("previous") == baseline and intent.get("installed") == commit
          and any(row.get("phase") in ("PRIVATE_DEPENDENCY_STABILITY_PROVEN",
                                       "PRIVATE_RESUME_STABILITY_PROVEN")
                  for row in events[:index]), "SUCCESSOR_PRIVATE_MARKER_INTENT")
    if len(rows) == 2:
        _, verified = rows[1]
        _need(verified.get("phase") == "PRIVATE_MARKER_SWITCH_VERIFIED"
              and verified.get("installed") == commit and marker == commit,
              "SUCCESSOR_PRIVATE_MARKER_VERIFIED")
    return True, len(rows) == 2


def _private_dependency_scope_check(
    accounts: tuple[tuple[str, str], ...], timing: Any,
    current_health: Callable[[tuple[tuple[str, str], ...]], dict[str, Any]],
) -> None:
    import component_release_host as host

    host._wait_private_technical(_TRADING_SUB, timing, accounts)
    deadline = time.monotonic() + timing.startup_seconds
    while time.monotonic() < deadline:
        try:
            current_health(accounts)
            return
        except RuntimeError as exc:
            if str(exc) not in (
                "COMPONENT_DEPENDENCY_PREPARE_BIND_ENTRY_HEALTH_FRESHNESS",
                "COMPONENT_DEPENDENCY_PREPARE_BIND_ENTRY_DB",
            ):
                raise
            time.sleep(timing.startup_poll_seconds)
    raise RuntimeError("BIND_PRIVATE_DEPENDENT_HEALTH_TIMEOUT")


def _private_dependency_stability(
    *, root: Path, sealed_dependency: Path | None, accounts: tuple[tuple[str, str], ...],
    timing: Any, verify: Callable[[], dict[str, Any]],
    current_health: Callable[[tuple[tuple[str, str], ...]], dict[str, Any]],
) -> dict[str, Any]:
    """One technical observation window for both original and resumed acceptance."""
    import component_release_host as host

    _private_dependency_scope_check(accounts, timing, current_health)
    generation = host._private_generation(_TRADING_SUB)
    identities = verify()
    start = time.monotonic()
    window: float | None = start
    last = start
    while time.monotonic() - start < timing.total_seconds:
        time.sleep(timing.sample_seconds)
        _need(verify() == identities and host._private_generation(_TRADING_SUB) == generation,
              "BIND_PRIVATE_PROCESS_DRIFT")
        now = time.monotonic()
        _need(now - last <= timing.max_sample_gap_seconds, "BIND_PRIVATE_SAMPLE_GAP")
        last = now
        sample = host._private_technical_sample(_TRADING_SUB, generation)
        if sample is None:
            window = None
            continue
        _need(sample == accounts, "BIND_PRIVATE_ACCOUNT_DRIFT")
        try:
            health = current_health(accounts)
        except RuntimeError as exc:
            if str(exc) not in (
                "COMPONENT_DEPENDENCY_PREPARE_BIND_ENTRY_HEALTH_FRESHNESS",
                "COMPONENT_DEPENDENCY_PREPARE_BIND_ENTRY_DB",
            ):
                raise
            window = None
            continue
        if window is None:
            window = now
        if now - window >= timing.stability_seconds:
            recovery = host._private_recovery_observation(
                root, accounts, generation, sealed_dependency=sealed_dependency,
            )
            _need(verify() == identities and host._private_generation(_TRADING_SUB) == generation,
                  "BIND_PRIVATE_PROCESS_DRIFT")
            return {"seconds": now-window, "processes": identities, "dependent_health": health,
                    "recovery": recovery, "financial_readiness": "NOT_CHECKED_HERE"}
    raise RuntimeError("BIND_PRIVATE_STABILITY_TIMEOUT")


def _resume_private_successor(
    *, events: list[dict[str, Any]], proof: dict[str, Any], prior_root: Path, root: Path,
    dependency: Path, previous: dict[str, bytes], candidate: dict[str, bytes],
    prepared_pids: dict[str, int], marker: Path, timing: Any, dependent: str,
    dependent_identity: Callable[[str], str],
    current_health: Callable[[tuple[tuple[str, str], ...]], dict[str, Any]],
    verify_checkpoint: Callable[[], None], journal: Path, gid: int,
) -> str:
    """Re-attest a fully running pair after START_INTENT; never start any unit here."""
    import component_release_host as host
    from component_release_runtime import SystemdComponentBindings, scope_resume_direction

    units = _private_units()
    baseline, commit = prior_root.name, root.name
    terminal = events[-1]["phase"] == "COMPONENT_ROLLBACK_VERIFIED"
    history = events[:-1] if terminal else events
    extra = _PRIVATE_MEMBER_PHASES | frozenset({
        "PRIVATE_DEPENDENCY_STABILITY_PROVEN", "PRIVATE_RESUME_STABILITY_PROVEN",
        "PRIVATE_MARKER_SWITCH_INTENT", "PRIVATE_MARKER_SWITCH_VERIFIED",
    })
    new = scope_resume_direction(history, supplementary=extra)
    _need(not terminal or not new, "SUCCESSOR_PRIVATE_ROLLBACK_DIRECTION")
    selected, selected_commit = (root, commit) if new else (prior_root, baseline)
    chosen = candidate if new else previous
    account_rows = proof["accounts"]
    _need(isinstance(account_rows, list) and len(account_rows) == 2
          and all(isinstance(row, list) and len(row) == 2
                  and all(isinstance(value, str) and bool(value) for value in row)
                  for row in account_rows)
          and [row[0] for row in account_rows] == [_TRADING_MAIN, _TRADING_SUB]
          and account_rows[0][1] != account_rows[1][1], "SUCCESSOR_PRIVATE_ACCOUNT_SCOPE")
    accounts = tuple((row[0], row[1]) for row in account_rows)
    neighbors = set(_next_monitor_neighbors(_TRADING_ENTRY_OWNERS["ENTRY_SUB"])) - set(units)
    _need(set(proof["neighbors"]) == neighbors and proof["timing"] == timing.receipt()
          and set(prepared_pids) == set(units)
          and all(type(pid) is int and pid > 0 for pid in prepared_pids.values())
          and dependent == _TRADING_ENTRY_OWNERS["ENTRY_SUB"].unit,
          "SUCCESSOR_PRIVATE_RESUME_SCOPE")

    def read_marker() -> str:
        info = host._protected(marker)
        _need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o440,
              "SUCCESSOR_PRIVATE_MARKER_MODE")
        raw = marker.read_bytes()
        _need(raw in ((baseline + "\n").encode("ascii"), (commit + "\n").encode("ascii")),
              "SUCCESSOR_PRIVATE_MARKER_DRIFT")
        return raw.decode("ascii").strip()

    def verify() -> dict[str, Any]:
        verify_checkpoint()
        _need(not any(set(line.split()) & {*units, dependent}
                      for line in host._ctl("list-jobs", "--no-legend", "--plain").splitlines()),
              "SUCCESSOR_PRIVATE_RESUME_MANAGER")
        _need({u: host._neighbor_unit(u) for u in neighbors} == proof["neighbors"],
              "SUCCESSOR_PRIVATE_RESUME_NEIGHBORS")
        identities = {}
        for unit in units:
            path = SystemdComponentBindings._path(unit)
            _need(SystemdComponentBindings._read(path) == chosen[unit],
                  "SUCCESSOR_PRIVATE_RESUME_BINDING")
            identity = _private_dependency_loaded(
                unit, selected, selected_commit, dependency, candidate=True,
            )
            _need(identity["restarts"] == "0" and identity["pid"] != prepared_pids[unit],
                  "SUCCESSOR_PRIVATE_RESUME_PROCESS")
            identities[unit] = identity
        dependent_state = host._unit(dependent)
        _need(dependent_state["ActiveState"] == "active"
              and dependent_state["SubState"] == "running"
              and int(dependent_state["MainPID"]) > 0 and dependent_state["NRestarts"] == "0"
              and dependent_identity(dependent) == proof["dependent_identity"],
              "SUCCESSOR_PRIVATE_RESUME_DEPENDENT")
        identities[dependent] = {"pid": int(dependent_state["MainPID"]),
                                 "restarts": dependent_state["NRestarts"]}
        return identities

    marker_before = read_marker()
    intent, verified = _private_resume_marker(
        history, baseline=baseline, commit=commit, marker=marker_before, new=new,
    )
    phases = [row["phase"] for row in history if row["phase"] not in extra]
    if intent:
        _need(phases[-1] == "COMPONENT_RUNTIME_ACCEPTANCE_PENDING",
              "SUCCESSOR_PRIVATE_MARKER_PHASE")
    initial = verify()
    _private_dependency_scope_check(accounts, timing, current_health)
    _need(verify() == initial and read_marker() == marker_before,
          "SUCCESSOR_PRIVATE_RESUME_DRIFT")
    if terminal:
        return "COMPONENT_GENERATION_ROLLED_BACK"
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    for phase in (prefix + "IDENTITY_VERIFIED", prefix + "SCOPE_VERIFIED"):
        if phase not in phases:
            host._record(journal, phase)
    if new and "COMPONENT_RUNTIME_ACCEPTANCE_PENDING" not in phases:
        host._record(journal, "COMPONENT_RUNTIME_ACCEPTANCE_PENDING")
    result = _private_dependency_stability(
        root=selected, sealed_dependency=dependency, accounts=accounts, timing=timing,
        verify=verify, current_health=current_health,
    )
    _need(verify() == initial and result["processes"] == initial and read_marker() == marker_before,
          "SUCCESSOR_PRIVATE_RESUME_DRIFT")
    host._record(journal, "PRIVATE_RESUME_STABILITY_PROVEN",
                 **result, resumed_without_restart=True)
    if new:
        if not intent:
            host._record(journal, "PRIVATE_MARKER_SWITCH_INTENT",
                         previous=baseline, installed=commit)
        if marker_before == baseline:
            _need(verify() == initial and read_marker() == baseline,
                  "SUCCESSOR_PRIVATE_RESUME_DRIFT")
            host._advance_component_marker(marker, baseline, commit, gid)
        _need(read_marker() == commit, "SUCCESSOR_PRIVATE_MARKER_READBACK")
        if not verified:
            host._record(journal, "PRIVATE_MARKER_SWITCH_VERIFIED", installed=commit)
    _need(verify() == initial and read_marker() == selected_commit,
          "SUCCESSOR_PRIVATE_RESUME_DRIFT")
    host._record(journal, "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_ROLLBACK_VERIFIED",
                 source_commit=selected_commit, dependency_digest=dependency.name,
                 units=units, neighbors_unchanged=True, resumed_without_restart=True,
                 registry_processes={unit: initial[unit] for unit in units})
    return "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_GENERATION_ROLLED_BACK"


def _bind_private_dependency_locked(
    raw: bytes, *, entry_sub_raw: bytes, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, dependency: Path,
    successor: _PrivateSuccessor | None = None, preparation: bytes | None = None,
    prepared_pids: dict[str, int] | None = None,
    compatibility_check: Callable[[str, str, str], None] | None = None,
) -> str:
    """Use the already accepted Private artifact and permanent component actuator.

    Source/contract identity is unchanged. The exact existing SUB Entry reverse
    stop edge is an explicit dependent restart, not a new software deployment.
    Its dependency binding was accepted earlier in this same reviewed batch.
    """
    import component_release_host as host
    from component_release_runtime import (
        SystemdComponentBindings, UnitBinding, _JournalUnavailable, transition_component,
    )

    source_check()
    units = _private_units()
    entry_owner = _TRADING_ENTRY_OWNERS["ENTRY_SUB"]
    dependent = entry_owner.unit
    if successor is None:
        plan = parse_binding_request(raw)
        commit = plan["source_commit"]
        prior_main = plan["prior_request_main"]
        for ref in (commit, prior_main):
            git_bytes("merge-base", "--is-ancestor", ref, reviewed_main)
        prior_raw = host._private_request_at(prior_main, git_bytes)
        prior_plan = host.parse_request(prior_raw)
        _need(dep.digest(prior_raw) == plan["prior_request_sha256"]
              and prior_plan["payload"] == commit and prior_plan["sub_account"] == _TRADING_SUB,
              "BIND_PRIVATE_PREDECESSOR_REQUEST")
        prior_journal = state_root / ("component-" + dep.digest(prior_raw) + ".jsonl")
        host._protected(prior_journal)
        old_events = [json.loads(line) for line in prior_journal.read_bytes().splitlines()]
        _need(bool(old_events) and old_events[-1]["phase"] == "COMPONENT_RELEASE_COMMITTED"
              and old_events[-1]["reviewed_main"] == prior_main
              and old_events[-1]["installed"] == commit
              and old_events[0]["request_sha256"] == dep.digest(prior_raw),
              "BIND_PRIVATE_PREDECESSOR_RECEIPT")
        root = _COMPONENTS / "private_runtime" / "releases" / commit
        manifest = (root / "COMPONENT_MANIFEST.json").read_bytes()
        _need(dep.digest(manifest) == old_events[-1]["artifact_sha256"],
              "BIND_PRIVATE_PREDECESSOR_MANIFEST")
        files = host._candidate_files(prior_plan, prior_plan.get("helper_commit", prior_main),
                                      git_bytes, root)
        host._verify_artifact(root, files, prior_plan["dependency_fingerprint"], manifest)
        marker = root.parent.parent / "COMPONENT_INSTALLED_COMMIT"
        host._protected(marker)
        _need(marker.read_bytes() == (commit + "\n").encode("ascii")
              and dep.digest(files[_TRADING_PRIVATE]) == plan["source_sha256"]
              and dep._file_digest(root / ".venv/bin/python") ==
                  dep._file_digest(dependency / dep._PYTHON), "BIND_PRIVATE_SOURCE")
        units = ("cripta-private-runtime.service",
                 "cripta-private-runtime@" + _TRADING_SUB + ".service")
        entry_owner = _TRADING_ENTRY_OWNERS["ENTRY_SUB"]
        dependent = entry_owner.unit
        entry_plan = parse_binding_request(entry_sub_raw)
        entry_commit = entry_plan["source_commit"]
        entry_root = _COMPONENTS / entry_owner.root_name / "releases" / entry_commit
        entry_journal = state_root / ("dependency-bind-" + dep.digest(entry_sub_raw) + ".jsonl")
        host._protected(entry_journal)
        entry_events = [json.loads(line) for line in entry_journal.read_bytes().splitlines()]
        _need(dep.digest(entry_sub_raw) == plan["entry_sub_request_sha256"]
              and entry_plan["component"] == "ENTRY_SUB" and bool(entry_events)
              and entry_events[-1]["phase"] == "COMPONENT_RUNTIME_ACCEPTED"
              and entry_events[-1]["source_commit"] == entry_commit
              and entry_events[-1]["dependency_digest"] == dependency.name,
              "BIND_PRIVATE_DEPENDENT_ACCEPTANCE")
        key = dep.digest(raw)
        journal = state_root / ("dependency-bind-" + key + ".jsonl")
        backup = backup_root / ("dependency-bind-" + key)
        previous = {unit: host.pinned_binding("PRIVATE_RUNTIME", unit, commit) for unit in units}
        candidate = {unit: trading_dependency_binding(
            component="PRIVATE_RUNTIME", unit=unit, sub=_TRADING_SUB, prior=previous[unit],
            source_commit=commit, dependency_digest=dependency.name,
        ) for unit in units}

        baseline = commit
        prior_root = root
    else:
        _need(preparation is not None and prepared_pids is not None
              and compatibility_check is not None, "SUCCESSOR_PRIVATE_ADMISSION")
        assert compatibility_check is not None
        prior_root, root = successor.old, successor.root
        baseline, commit = prior_root.name, root.name
        manifest = successor.manifest
        marker = root.parent.parent / "COMPONENT_INSTALLED_COMMIT"
        compatibility_check("PRIVATE_RUNTIME", baseline, commit)
        successor.verify_prior()
        _sealed_successor_files(root, successor.files)
        key = dep.digest(raw)
        journal = state_root / ("successor-activation-" + key + ".jsonl")
        backup = backup_root / ("successor-activation-" + key)
        previous, candidate = successor.previous, successor.candidate
        # On replay the SUB process may be stopped. Reuse only its sealed
        # artifact; current health is re-attested after the member starts.
        if os.path.lexists(journal):
            host._protected(journal)
            _need(0 < journal.stat().st_size <= 8 * 1024 * 1024,
                  "SUCCESSOR_PRIVATE_JOURNAL")
            journal_raw = journal.read_bytes()
            first = json.loads(journal_raw.splitlines()[0])
            host._protected(backup / "manifest.json")
            checkpoint_raw = (backup / "manifest.json").read_bytes()
            _need(journal_raw.endswith(b"\n") and first.get("phase") == "ADMISSION"
                  and first.get("request_sha256") == key
                  and first.get("reviewed_main") == reviewed_main
                  and first.get("manifest_sha256") == dep.digest(checkpoint_raw),
                  "SUCCESSOR_PRIVATE_RESUME_CHECKPOINT")
            entry_commit = json.loads(checkpoint_raw)["dependent_commit"]
        else:
            health = _entry_db(dependency, _TRADING_SUB)
            entry_commit = _private_selected_entry(
                dependency, _TRADING_SUB, health["account_connector_id"],
                reviewed_main=reviewed_main, git_bytes=git_bytes,
            )
        entry_unit = _private_entry_artifact(
            dependency, entry_commit, reviewed_main=reviewed_main, git_bytes=git_bytes,
        )
        entry_root = _COMPONENTS / entry_owner.root_name / "releases" / entry_commit
    timing = host._release_timing(reviewed_main, git_bytes, "PRIVATE_RUNTIME")

    def dependent_identity(unit: str) -> str:
        identity = host._loaded(unit, entry_root, _TRADING_ENTRY, commit=entry_commit)
        dep.verify_loaded(dependency, identity["pid"])
        return host._dependent_identity(unit, entry_root, entry_commit)

    def current_health(accounts: tuple[tuple[str, str], ...]) -> dict[str, Any]:
        boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                    if line.startswith("btime "))
        observed = {}
        selected = tuple(zip(("ENTRY_MAIN", "ENTRY_SUB"), accounts, strict=True))
        for component, (account, connector) in (selected if successor is None else selected[1:]):
            owner = _TRADING_ENTRY_OWNERS[component]
            entry_path = _COMPONENTS / owner.root_name / "releases" / entry_commit
            identity = host._loaded(owner.unit, entry_path, _TRADING_ENTRY, commit=entry_commit)
            started = boot + int(identity["ticks"]) / os.sysconf("SC_CLK_TCK")
            health = _entry_db(dependency, account)
            _entry_health_sample(health, account=account, connector=connector,
                                 commit=entry_commit, started=started, previous=0)
            _entry_loaded(owner, identity["pid"], entry_path, entry_commit,
                          connector, dependency=dependency)
            dep.verify_loaded(dependency, identity["pid"])
            observed[component] = health
        return observed

    member_start_callback: Callable[[bool], None] | None = None
    member_stop_callback: Callable[[], None] | None = None
    stop_snapshot_callback: Callable[[bool], dict[str, Any]] | None = None
    stop_incomplete = False

    class PrivateDependencyBindings(SystemdComponentBindings):
        def stop_owned(self) -> None:
            nonlocal stop_incomplete
            if member_stop_callback is None:
                super().stop_owned()
            else:
                stop_incomplete = True
                member_stop_callback()
                stop_incomplete = False

        def reconcile(self) -> bool:
            # A lost STOP outcome is not authorization to issue rollback STOPs.
            return not stop_incomplete and super().reconcile()

        def start_owned(self, *, candidate: bool) -> None:
            if member_start_callback is None:
                super().start_owned(candidate=candidate)
            else:
                member_start_callback(candidate)

        def _build_bindings(self, component, selected, prior):
            _need(component == "PRIVATE_RUNTIME" and selected == commit and prior == previous,
                  "BIND_PRIVATE_ACTUATOR_SCOPE")
            return tuple(UnitBinding(unit, previous[unit], candidate[unit]) for unit in units)

        def _await_started(self, unit, check):
            # The sealed launcher execs the loader on the same PID. Only
            # not-yet-loaded mapping evidence may be refreshed during startup.
            def same_pid_check():
                try:
                    check()
                except dep.DependencyClosureBlocked as exc:
                    if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                        "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                        raise
                    raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
            super()._await_started(unit, same_pid_check)

    def check_loaded(unit: str, new: bool) -> None:
        _private_dependency_loaded(
            unit, root if new else prior_root, commit if new else baseline,
            dependency, candidate=new or successor is not None,
        )

    def member_operations(
        saved: dict[str, Any], *, new: bool, actuator: SystemdComponentBindings,
        verify_checkpoint: Callable[[], None], record: Callable[..., None],
    ) -> tuple[Callable[[], None], Callable[[], None], Callable[[], bool],
               Callable[[list[dict[str, Any]]], None]]:
        assert successor is not None and prepared_pids is not None
        chosen = candidate if new else previous
        members = (*units, dependent)
        expected_pids = {**prepared_pids, dependent: saved["dependent_prior_pid"]}
        _need(saved.get("member_start_protocol") == 1
              and set(expected_pids) == set(members)
              and all(type(pid) is int and pid > 0 for pid in expected_pids.values()),
              "SUCCESSOR_PRIVATE_MEMBER_PROTOCOL")

        account_rows = saved["accounts"]
        _need(isinstance(account_rows, list) and len(account_rows) == 2
              and all(isinstance(row, list) and len(row) == 2
                      and all(isinstance(v, str) and bool(v) for v in row)
                      for row in account_rows)
              and [row[0] for row in account_rows] == [_TRADING_MAIN, _TRADING_SUB]
              and account_rows[0][1] != account_rows[1][1]
              and saved["migrations"] == "NONE", "SUCCESSOR_PRIVATE_ACCOUNT_SCOPE")

        def guard() -> None:
            verify_checkpoint()
            marker_stat = host._protected(marker)
            _need(marker_stat.st_gid == grp.getgrnam("cripta").gr_gid
                  and stat.S_IMODE(marker_stat.st_mode) == 0o440,
                  "SUCCESSOR_PRIVATE_MARKER_MODE")
            _need(_private_entry_artifact(
                dependency, entry_commit, reviewed_main=reviewed_main, git_bytes=git_bytes,
            ) == entry_unit, "SUCCESSOR_PRIVATE_DEPENDENT_ARTIFACT")
            _need(not any(set(line.split()) & set(members)
                          for line in host._ctl("list-jobs", "--no-legend", "--plain").splitlines())
                  and {u: host._neighbor_unit(u) for u in saved["neighbors"]} == saved["neighbors"]
                  and marker.read_bytes() == (baseline + "\n").encode("ascii"),
                  "SUCCESSOR_PRIVATE_MEMBER_SCOPE_DRIFT")
            actuator._verify_stop_scope()
            _need(_private_member_configs() == saved["member_configs"],
                  "SUCCESSOR_PRIVATE_MEMBER_CONFIG_DRIFT")
            _binding_unit(entry_owner)

        def reload_needed() -> bool:
            states = [host._ctl("show", unit, "-p", "NeedDaemonReload", "--value").strip()
                      for unit in members]
            _need(all(state in ("yes", "no") for state in states),
                  "SUCCESSOR_PRIVATE_MEMBER_MANAGER")
            return "yes" in states

        def verify_manager() -> None:
            _need(not reload_needed(), "SUCCESSOR_PRIVATE_MEMBER_MANAGER")
            for unit in members:
                raw_unit = entry_unit if unit == dependent else chosen[unit]
                if unit != dependent:
                    _need(actuator._read(actuator._path(unit)) == raw_unit,
                          "SUCCESSOR_PRIVATE_MEMBER_BINDING")
                _need(_private_manager_command(raw_unit, host._unit(unit)),
                      "SUCCESSOR_PRIVATE_MEMBER_MANAGER")

        def observe(unit: str) -> dict[str, Any] | None:
            state = actuator._state(unit)
            _need(state["NRestarts"] == "0", "SUCCESSOR_PRIVATE_MEMBER_RESTART")
            if (state["ActiveState"] == "inactive" and state["SubState"] == "dead"
                    and state["MainPID"] == "0"):
                return None
            _need(state["ActiveState"] == "active" and state["SubState"] == "running"
                  and int(state["MainPID"]) > 0, "SUCCESSOR_PRIVATE_MEMBER_STATE")
            if unit == dependent:
                actuator._check_dependent(unit)
                identity = host._loaded(unit, entry_root, _TRADING_ENTRY, commit=entry_commit)
            else:
                identity = _private_dependency_loaded(
                    unit, root if new else prior_root, commit if new else baseline,
                    dependency, candidate=True,
                )
            _need(identity["pid"] == int(state["MainPID"])
                  and identity["pid"] != expected_pids[unit],
                  "SUCCESSOR_PRIVATE_MEMBER_PROCESS")
            return identity

        def start(unit: str) -> None:
            actuator._ctl("start", unit)
            actuator._await_started(unit, lambda: (
                actuator._check_dependent(unit) if unit == dependent else check_loaded(unit, new)
            ))

        def start_members(events: list[dict[str, Any]]) -> None:
            def check() -> None:
                guard()
                verify_manager()
            _private_start_members(
                events, new=new, members=members, observe=observe, guard=check,
                start=start, record=record,
            )

        return guard, verify_manager, reload_needed, start_members

    def stop_operations(
        saved: dict[str, Any], *, new: bool, actuator: SystemdComponentBindings,
        guard: Callable[[], None], record: Callable[..., None],
        snapshot: dict[str, Any] | None = None, events: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        members = (dependent, *units)

        def boot_id() -> str:
            return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

        def read_bindings() -> dict[str, bytes]:
            observed: dict[str, bytes] = {}
            for unit in units:
                raw_unit = actuator._read(actuator._path(unit))
                _need(raw_unit in (previous[unit], candidate[unit]),
                      "SUCCESSOR_PRIVATE_STOP_BINDING")
                assert raw_unit is not None
                observed[unit] = raw_unit
            _need(not new or observed == previous, "SUCCESSOR_PRIVATE_STOP_BINDING")
            return observed

        guard()
        disk = read_bindings()
        boot = boot_id()
        _need(saved.get("member_stop_protocol") == 1
              and boot == saved["stop_boot_id"], "SUCCESSOR_PRIVATE_STOP_BOOT")

        def check() -> None:
            guard()
            _need(boot_id() == boot and read_bindings() == disk,
                  "SUCCESSOR_PRIVATE_STOP_SCOPE_DRIFT")

        def observe(unit: str) -> dict[str, Any] | None:
            state = actuator._state(unit)
            pid = int(state["MainPID"])
            if state["ActiveState"] == "inactive" and state["SubState"] == "dead" and pid == 0:
                return None
            if not new and state["ActiveState"] == "failed" and pid == 0:
                return {"pid": 0, "failed": True, "state": state}
            _need(state["ActiveState"] == "active" and state["SubState"] == "running"
                  and pid > 0, "SUCCESSOR_PRIVATE_STOP_STATE")
            raw_unit = entry_unit if unit == dependent else disk[unit]
            _need(_private_manager_command(raw_unit, host._unit(unit)),
                  "SUCCESSOR_PRIVATE_STOP_MANAGER")
            if unit == dependent:
                actuator._check_dependent(unit)
                identity = host._loaded(unit, entry_root, _TRADING_ENTRY, commit=entry_commit)
            else:
                is_candidate = disk[unit] == candidate[unit]
                identity = _private_dependency_loaded(
                    unit, root if is_candidate else prior_root, commit if is_candidate else baseline,
                    dependency, candidate=True,
                )
            _need(identity["pid"] == pid and actuator._state(unit) == state,
                  "SUCCESSOR_PRIVATE_STOP_IDENTITY")
            return identity

        hashes = {unit: dep.digest(raw_unit) for unit, raw_unit in disk.items()}
        if snapshot is None:
            initial = {unit: observe(unit) for unit in members}
            check()
            _need(not new or initial == saved["stop_prior_identities"],
                  "SUCCESSOR_PRIVATE_STOP_PRIOR_DRIFT")
            return {"boot_id": boot, "bindings": hashes, "identities": initial}
        _need(snapshot["boot_id"] == boot and snapshot["bindings"] == hashes
              and (not new or snapshot["identities"] == saved["stop_prior_identities"]),
              "SUCCESSOR_PRIVATE_STOP_SNAPSHOT_DRIFT")
        assert events is not None

        def stop_unit(unit: str) -> None:
            actuator._ctl("stop", unit)

        _private_stop_members(
            events, new=new, members=members, initial=snapshot["identities"],
            observe=observe, guard=check, stop=stop_unit, record=record,
        )
        return snapshot

    if journal.exists() or journal.is_symlink():
        host._protected(journal)
        _need(0 < journal.stat().st_size <= 8 * 1024 * 1024, "SUCCESSOR_PRIVATE_JOURNAL")
        journal_raw = journal.read_bytes()
        events = [json.loads(line) for line in journal_raw.splitlines()]
        _need(journal_raw.endswith(b"\n") and bool(events)
              and all(isinstance(row, dict) for row in events)
              and events[0]["request_sha256"] == key
              and events[0]["reviewed_main"] == reviewed_main,
              "BIND_PRIVATE_RECONCILIATION_REQUIRED")
        if successor is not None:
            host._protected(backup / "manifest.json")
            proof = (backup / "manifest.json").read_bytes()
            saved = json.loads(proof)
            assert preparation is not None and prepared_pids is not None
            binding_files = {unit + ".prior": previous[unit] for unit in units}
            binding_files.update({unit + ".candidate": candidate[unit] for unit in units})
            binding_files["preparation.json"] = preparation
            _need(dep.digest(proof) == events[0].get("manifest_sha256")
                  and saved.get("source_manifest_sha256") == dep.digest(manifest)
                  and saved.get("prior_manifest_sha256") == dep.digest(successor.prior_manifest)
                  and saved.get("source_commit") == commit and saved.get("prior_commit") == baseline
                  and saved.get("dependent_commit") == entry_commit
                  and saved.get("request_sha256") == key
                  and saved.get("reviewed_main") == reviewed_main
                  and saved.get("dependency_digest") == dependency.name
                  and saved.get("bindings_sha256") == {
                      k: dep.digest(v) for k, v in binding_files.items()
                  }, "SUCCESSOR_PRIVATE_ACCEPTED_RECEIPT")

            def verify_checkpoint() -> None:
                source_check()
                assert compatibility_check is not None
                compatibility_check("PRIVATE_RUNTIME", baseline, commit)
                successor.verify_prior()
                _sealed_successor_files(root, successor.files)
                host._verify_rollback_checkpoint(backup, proof, binding_files)

            verify_checkpoint()
            # Aggregate-only historical START intents keep their original
            # verification-only path. Only the new sealed member protocol
            # authorizes a missing action, based on exact physical evidence.
            stop_protocol = saved.get("member_stop_protocol") == 1
            windows = _private_stop_windows(events, protocol=stop_protocol,
                                            members=(dependent, *units))
            route = _private_resume_start_route(events)
            if route is not None and saved.get("member_start_protocol") == 1:
                new, phase = route
                _need(set(saved["neighbors"]) ==
                      set(_next_monitor_neighbors(entry_owner)) - set(units)
                      and saved.get("timing") == timing.receipt(),
                      "SUCCESSOR_PRIVATE_RESUME_SCOPE")
                resume_actuator = PrivateDependencyBindings(
                    component="PRIVATE_RUNTIME", units=units, commit=commit, previous=previous,
                    previous_running=dict.fromkeys(units, True), preflight=verify_checkpoint,
                    loaded_check=check_loaded, signed_check=None,
                    scope_check=lambda: _private_dependency_scope_check(
                        tuple((row[0], row[1]) for row in saved["accounts"]),
                        timing, current_health,
                    ),
                    neighbor_check=lambda prior: verify_checkpoint(),
                    restart_dependents=(dependent,), dependent_identity=dependent_identity,
                )
                resume_actuator._dependent_baseline[dependent] = saved["dependent_identity"]

                def record_resume(phase: str, **fields: Any) -> None:
                    host._record(journal, phase, **fields)
                    events.append({"phase": phase, **fields})

                guard, verify_manager, reload_needed, start_members = member_operations(
                    saved, new=new, actuator=resume_actuator,
                    verify_checkpoint=verify_checkpoint, record=record_resume,
                )
                start_phase = ("DEPLOY_" if new else "ROLLBACK_") + "START_INTENT"
                if phase != start_phase:
                    if stop_protocol and phase == ("DEPLOY_" if new else "ROLLBACK_") + "STOP_INTENT":
                        snapshot, records = windows[new]
                        stop_operations(saved, new=new, actuator=resume_actuator, guard=guard,
                                        record=record_resume, snapshot=snapshot, events=records)

                    def stopped() -> None:
                        for unit in (*units, dependent):
                            state = resume_actuator._state(unit)
                            _need(state["MainPID"] == "0" and state["ActiveState"] == "inactive"
                                  and state["SubState"] == "dead", "SUCCESSOR_PRIVATE_STOP_UNKNOWN")

                    _private_continue_stopped(
                        phase=phase, new=new, stopped=stopped, guard=guard,
                        read_bindings=lambda: {u: resume_actuator._read(resume_actuator._path(u))
                                               for u in units},
                        chosen=candidate if new else previous, other=previous if new else candidate,
                        switch=lambda: resume_actuator.switch(to_candidate=new),
                        reload_needed=reload_needed, reload=resume_actuator.reload,
                        verify_manager=verify_manager, record=record_resume,
                    )
                indices = [i for i, row in enumerate(events) if row["phase"] == start_phase]
                _need(len(indices) == 1, "SUCCESSOR_PRIVATE_MEMBER_START_PHASE")
                start_members(events[indices[0]+1:])
            if events[-1]["phase"] != "COMPONENT_RUNTIME_ACCEPTED":
                return _resume_private_successor(
                    events=events, proof=saved, prior_root=prior_root, root=root,
                    dependency=dependency, previous=previous, candidate=candidate,
                    prepared_pids=prepared_pids, marker=marker, timing=timing,
                    dependent=dependent, dependent_identity=dependent_identity,
                    current_health=current_health, verify_checkpoint=verify_checkpoint,
                    journal=journal, gid=grp.getgrnam("cripta").gr_gid,
                )
            _need(events[-1].get("source_commit") == commit
                  and events[-1].get("dependency_digest") == dependency.name
                  and events[-1].get("neighbors_unchanged") is True,
                  "SUCCESSOR_PRIVATE_ACCEPTED_RECEIPT")
            host._protected(marker)
            _need(marker.read_bytes() == (commit + "\n").encode("ascii"),
                  "SUCCESSOR_PRIVATE_ACCEPTED_MARKER")
        else:
            _need(events[-1]["phase"] == "COMPONENT_RUNTIME_ACCEPTED",
                  "BIND_PRIVATE_RECONCILIATION_REQUIRED")
        for unit in units:
            _need(SystemdComponentBindings._read(SystemdComponentBindings._path(unit))
                  == candidate[unit], "BIND_PRIVATE_ACCEPTED_BINDING")
            _private_dependency_loaded(unit, root, commit, dependency, candidate=True)
        accounts = host._wait_private_technical(_TRADING_SUB, timing)
        current_health(accounts)
        return "COMPONENT_ALREADY_ACCEPTED"

    if successor is None:
        host._accepted_private_root(
            prior_raw, prior_plan, old_events, reviewed_main, git_bytes, units,
        )
        host._candidate_import(root)
    else:
        host._protected(marker)
        _need(marker.read_bytes() == (baseline + "\n").encode("ascii"),
              "SUCCESSOR_PRIVATE_MARKER")
        _need({unit: _private_dependency_loaded(
            unit, prior_root, baseline, dependency, candidate=True,
        )["pid"] for unit in units} == prepared_pids, "SUCCESSOR_PRIVATE_PREPARED_PID_DRIFT")
        _private_dependency_import(prior_root, dependency)
    _private_dependency_import(root, dependency)
    accounts = host._wait_private_technical(_TRADING_SUB, timing)
    _need(accounts[0][0] == _TRADING_MAIN and accounts[1][0] == _TRADING_SUB,
          "BIND_PRIVATE_ACCOUNT_SCOPE")
    # Capture the existing direct dependent; BindsTo is preserved and never
    # removed to make an apparently independent Private stop succeed.
    before_dependent = dependent_identity(dependent)
    current_health(accounts)
    stop_prior: dict[str, Any] = {}
    if successor is not None:
        assert prepared_pids is not None
        stop_prior = {
            unit: _private_dependency_loaded(unit, prior_root, baseline, dependency, candidate=True)
            for unit in units
        }
        _need({unit: row["pid"] for unit, row in stop_prior.items()} == prepared_pids,
              "SUCCESSOR_PRIVATE_STOP_PRIOR_DRIFT")
        stop_prior[dependent] = host._loaded(
            dependent, entry_root, _TRADING_ENTRY, commit=entry_commit,
        )
        _need(dependent_identity(dependent) == before_dependent,
              "SUCCESSOR_PRIVATE_STOP_PRIOR_DRIFT")
    neighbors = {unit: host._neighbor_unit(unit)
                 for unit in _next_monitor_neighbors(entry_owner) if unit not in units}
    _need(len(neighbors) == 22, "BIND_PRIVATE_NEIGHBOR_SCOPE")
    backup.mkdir(mode=0o700)
    host._syncdir(backup_root)
    bindings = {unit + ".prior": previous[unit] for unit in units}
    bindings.update({unit + ".candidate": candidate[unit] for unit in units})
    if successor is not None:
        assert preparation is not None
        bindings["preparation.json"] = preparation
    proof = dep.canonical({
        "request_sha256": key, "reviewed_main": reviewed_main,
        "source_commit": commit, "source_manifest_sha256": dep.digest(manifest),
        "prior_journal_sha256": (dep.digest(prior_journal.read_bytes())
                                 if successor is None else None),
        **({"prior_manifest_sha256": dep.digest(successor.prior_manifest),
            "prior_commit": baseline, "dependent_commit": entry_commit,
            "member_start_protocol": 1, "member_configs": _private_member_configs(),
            "member_stop_protocol": 1,
            "stop_boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "stop_prior_identities": stop_prior,
            "dependent_prior_pid": stop_prior[dependent]["pid"],
            "bindings_sha256": {name: dep.digest(data) for name, data in bindings.items()}}
           if successor is not None else {}),
        "dependency_digest": dependency.name, "neighbors": neighbors,
        "dependent_identity": before_dependent, "accounts": accounts,
        "migrations": "NONE", "timing": timing.receipt(),
    })
    for name, data in {**bindings, "manifest.json": proof}.items():
        host._write(backup / name, data, 0, 0o600)
    host._syncdir(backup)
    host._verify_rollback_checkpoint(backup, proof, bindings)
    host._write(journal, dep.canonical({
        "phase": "ADMISSION", "request_sha256": key, "reviewed_main": reviewed_main,
        "manifest_sha256": dep.digest(proof),
    }) + b"\n", 0, 0o600)
    host._syncdir(state_root)

    def neighbors_check(prior: object) -> None:
        _need({unit: host._neighbor_unit(unit) for unit in neighbors} == prior,
              "BIND_PRIVATE_NEIGHBOR_DRIFT")

    def preflight() -> object:
        source_check()
        host._verify_rollback_checkpoint(backup, proof, bindings)
        if successor is None:
            host._verify_artifact(root, files, prior_plan["dependency_fingerprint"], manifest)
        else:
            assert compatibility_check is not None
            compatibility_check("PRIVATE_RUNTIME", baseline, commit)
            successor.verify_prior()
            _sealed_successor_files(root, successor.files)
            _need(marker.read_bytes() == (baseline + "\n").encode("ascii"),
                  "SUCCESSOR_PRIVATE_MARKER")
        _need(dependent_identity(dependent) == before_dependent,
              "BIND_PRIVATE_DEPENDENT_DRIFT")
        neighbors_check(neighbors)
        return neighbors

    def scope_check() -> None:
        _private_dependency_scope_check(accounts, timing, current_health)

    actuator = PrivateDependencyBindings(
        component="PRIVATE_RUNTIME", units=units, commit=commit, previous=previous,
        previous_running=dict.fromkeys(units, True), preflight=preflight,
        loaded_check=check_loaded,
        signed_check=None, scope_check=scope_check, neighbor_check=neighbors_check,
        restart_dependents=(dependent,), dependent_identity=dependent_identity,
    )

    if successor is not None:
        # Normal and resumed starts share the same per-member ledger.
        def verify_start_checkpoint() -> None:
            source_check()
            assert successor is not None and compatibility_check is not None
            compatibility_check("PRIVATE_RUNTIME", baseline, commit)
            successor.verify_prior()
            _sealed_successor_files(root, successor.files)
            host._verify_rollback_checkpoint(backup, proof, bindings)

        def record_member(phase: str, **fields: Any) -> None:
            try:
                host._record(journal, phase, **fields)
            except Exception:
                raise _JournalUnavailable("COMPONENT_JOURNAL_UNVERIFIED") from None

        def start_with_ledger(new: bool) -> None:
            _, _, _, start_members = member_operations(
                json.loads(proof), new=new, actuator=actuator,
                verify_checkpoint=verify_start_checkpoint, record=record_member,
            )
            start_members([])

        def stop_snapshot(new: bool) -> dict[str, Any]:
            saved = json.loads(proof)
            guard, _, _, _ = member_operations(
                saved, new=new, actuator=actuator,
                verify_checkpoint=verify_start_checkpoint, record=record_member,
            )
            return stop_operations(saved, new=new, actuator=actuator, guard=guard,
                                   record=record_member)

        def stop_with_ledger() -> None:
            host._protected(journal)
            raw_events = journal.read_bytes()
            _need(raw_events.endswith(b"\n"), "SUCCESSOR_PRIVATE_STOP_JOURNAL")
            events = [json.loads(line) for line in raw_events.splitlines()]
            _need(events[-1]["phase"] in ("DEPLOY_STOP_INTENT", "ROLLBACK_STOP_INTENT"),
                  "SUCCESSOR_PRIVATE_STOP_JOURNAL")
            new = events[-1]["phase"] == "DEPLOY_STOP_INTENT"
            windows = _private_stop_windows(events, protocol=True, members=(dependent, *units))
            snapshot, records = windows[new]
            saved = json.loads(proof)
            guard, _, _, _ = member_operations(
                saved, new=new, actuator=actuator,
                verify_checkpoint=verify_start_checkpoint, record=record_member,
            )
            stop_operations(saved, new=new, actuator=actuator, guard=guard,
                            record=record_member, snapshot=snapshot, events=records)

        member_start_callback = start_with_ledger
        member_stop_callback = stop_with_ledger
        stop_snapshot_callback = stop_snapshot

    def accept() -> None:
        def verify() -> dict[str, Any]:
            actuator.verify(candidate=True)
            neighbors_check(neighbors)
            return {unit: _private_dependency_loaded(
                unit, root, commit, dependency, candidate=True,
            ) for unit in units}

        result = _private_dependency_stability(
            root=root, sealed_dependency=dependency if successor is not None else None,
            accounts=accounts, timing=timing, verify=verify, current_health=current_health,
        )
        host._record(journal, "PRIVATE_DEPENDENCY_STABILITY_PROVEN", **result)

    def record(phase: str) -> None:
        if stop_snapshot_callback is not None and phase in ("DEPLOY_STOP_INTENT", "ROLLBACK_STOP_INTENT"):
            host._record(journal, phase, stop_snapshot=stop_snapshot_callback(phase == "DEPLOY_STOP_INTENT"))
            return
        if phase == "COMPONENT_RUNTIME_ACCEPTED" and successor is not None:
            # Marker update belongs to the accepted pair, never a half-switch.
            # transition_component treats a failed journal callback as unknown,
            # not as authorization to perform another physical switch.
            host._record(journal, "PRIVATE_MARKER_SWITCH_INTENT", previous=baseline,
                         installed=commit)
            host._advance_component_marker(marker, baseline, commit, grp.getgrnam("cripta").gr_gid)
            host._record(journal, "PRIVATE_MARKER_SWITCH_VERIFIED", installed=commit)
        terminal = phase in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ROLLBACK_VERIFIED")
        new = phase == "COMPONENT_RUNTIME_ACCEPTED"
        fields: dict[str, Any] = {}
        if new or (terminal and successor is not None):
            selected = root if new else prior_root
            fields = {"dependency_digest": dependency.name, "source_commit": selected.name,
                      "units": units, "neighbors_unchanged": True}
            if successor is not None:
                fields["registry_processes"] = {
                    unit: _private_dependency_loaded(
                        unit, selected, selected.name, dependency, candidate=True,
                    ) for unit in units
                }
        host._record(journal, phase, **fields)

    return transition_component(actuator, record=record, accept=accept,
                                exercise_rollback=False, scope_only=True)


@dataclass(frozen=True)
class _BindingBehavior:
    prior_status: dict[str, Any]
    entry_account: str
    entry_connector: str
    research_idle: str | None
    baseline_files: dict[str, bytes]
    accept: Callable[[bool, float, Callable[[], int], Callable[[], None]], dict[str, Any]]


def _capture_binding_behavior(
    owner: BindingOwner, *, dependency: Path, prior_pid: int, root: Path,
    legacy: Path, commit: str, plan: dict[str, Any], exit_binding: Any = None,
    sealed_prior_root: Path | None = None,
    saved_baselines: dict[str, bytes] | None = None,
) -> _BindingBehavior:
    """Reuse existing component-local probes across binding generations.

    Physical runtime and neighbor checks remain mandatory callbacks.
    For sealed rollback, probe the selected predecessor's own closure.
    This factory performs no service or SQL mutations.
    """
    is_exit = owner.component == "EXIT"
    prior_status = (
        json.loads(saved_baselines["prior_status.json"]) if saved_baselines is not None
        else _next_monitor_status(owner) if owner.component in _NEXT_MONITORS
        else _binding_status(owner) if owner.status is not None else {}
    )
    _need(isinstance(prior_status, dict), "BIND_BEHAVIOR_BASELINE")
    health_before: dict[str, Any] | None = None
    correlator_before: dict[str, Any] | None = None
    m3_before: dict[str, Any] | None = None
    dispatcher_before: dict[str, Any] | None = None
    position_before: dict[str, Any] | None = None
    account_position_before: dict[str, Any] | None = None
    opportunity_before: dict[str, Any] | None = None
    shadow_command_before: dict[str, Any] | None = None
    safety_before: dict[str, Any] | None = None
    provenance = ""
    next_before: dict[str, Any] | None = None
    entry_before: dict[str, Any] | None = None
    entry_connector = ""
    entry_account = _TRADING_SUB if owner.component == "ENTRY_SUB" else _TRADING_MAIN
    research_idle = plan.get("research_idle_digest")
    if saved_baselines is not None:
        # Only a sealed ordinary transaction can resume from its original
        # baseline. Never replace pre-cutover history by a fresh candidate read.
        _need(sealed_prior_root is not None
              and _file_successor_admission_owner(owner.component),
              "BIND_BEHAVIOR_RESUME_OWNER")

        def saved(name: str) -> dict[str, Any]:
            row = json.loads(saved_baselines[name])
            _need(isinstance(row, dict), "BIND_BEHAVIOR_BASELINE")
            return row

        if owner.component in _TRADING_ENTRY_OWNERS:
            entry_before = saved("entry_health_baseline.json")
            entry_connector = entry_before["account_connector_id"]
            _need(entry_before.get("trading_account_id") == entry_account
                  and entry_before.get("release_commit") == sealed_prior_root.name,
                  "BIND_ENTRY_HEALTH_IDENTITY")
        elif owner.component == "HEALTH_MONITOR":
            health_before = saved("health_baseline.json")
        elif owner.component == "DISPATCHER_CONTEXT_CORRELATOR":
            correlator_before = saved("correlator_baseline.json")
            provenance = prior_status["source_commit"]
        elif owner.component == "DISPATCHER_V2":
            dispatcher_before = saved("dispatcher_baseline.json")
            provenance = prior_status["source_commit"]
        elif owner.component == "M3_TRADE_ANALYST":
            m3_before = saved("m3_baseline.json")
        elif owner.component == "POSITION_SUPERVISOR":
            position_before = saved("position_baseline.json")
        elif owner.component == "ACCOUNT_POSITION_SUB":
            account_position_before = saved("account_position_baseline.json")
        elif owner.component == "OPPORTUNITY_TRACKER":
            opportunity_before = saved("opportunity_baseline.json")
        elif owner.component == "SHADOW_COMMAND_WORKER":
            shadow_command_before = saved("shadow_command_baseline.json")
        elif owner.component == "SAFETY_OBSERVER":
            safety_before = saved("safety_baseline.json")
        elif owner.component in _RESEARCH_OWNERS:
            research = saved("research_idle_baseline.json")
            _need(isinstance(research_idle, str)
                  and research.get("sha256") == research_idle
                  and dep.digest(dep.canonical(research.get("inventory"))) == research_idle
                  and research.get("child_interpreter") == "/usr/bin/python3 -I",
                  "SUCCESSOR_RESEARCH_BASELINE")
        elif owner.component in _NEXT_MONITORS:
            previous = saved("next_monitor_baseline.json")
            _need(previous["status"] == prior_status
                  and isinstance(previous["db"], dict), "BIND_BEHAVIOR_BASELINE")
            next_before = previous["db"]
        else:
            _need(owner.component == "BYBIT_LATENCY", "BIND_BEHAVIOR_RESUME_OWNER")
    else:
        if is_exit:
            assert exit_binding is not None
            exit_binding.sample(plan, exit_binding.read_status(), started=time.time() - 30, previous=0)
        elif owner.component in _TRADING_ENTRY_OWNERS:
            entry_before = _entry_db(dependency, entry_account)
            entry_connector = entry_before.get("account_connector_id", "")
            prior_commit = sealed_prior_root.name if sealed_prior_root is not None else commit
            _entry_health_sample(entry_before, account=entry_account, connector=entry_connector,
                                 commit=prior_commit, started=time.time() - 10, previous=0)
            _entry_loaded(owner, prior_pid, legacy, prior_commit, entry_connector,
                          dependency=dependency if sealed_prior_root is not None else None)
        elif owner.component in _RESEARCH_OWNERS:
            _research_idle_sample(owner, prior_pid, research_idle)
        elif owner.component in _NEXT_MONITORS:
            if owner.component == "RUNTIME_RECOVERY_SUPERVISOR" and sealed_prior_root is not None:
                _ws_file_observation(
                    prior_status, prior_status, started=time.time() - 45, previous=0,
                )
            else:
                _next_monitor_sample(owner.component, prior_status, started=time.time() - 45,
                                     previous=0, baseline=prior_status)
            next_before = _next_monitor_db(dependency, owner.component)
        elif owner.component == "BYBIT_LATENCY":
            _need(prior_status.get("state") == "connected" and
                  0 <= time.time() - prior_status["updated_at_epoch"] <= 5, "BIND_PRIOR_HEALTH")
        elif owner.component == "DISPATCHER_CONTEXT_CORRELATOR":
            provenance = prior_status.get("source_commit", "")
            _need(isinstance(provenance, str) and re.fullmatch(r"[a-f0-9]{40}", provenance) is not None,
                  "BIND_CORRELATOR_PROVENANCE")
            _correlator_sample(prior_status, started=time.time() - 22, previous=0,
                               provenance=provenance)
            correlator_before = _correlator_db(dependency)
        elif owner.component == "DISPATCHER_V2":
            provenance = prior_status.get("source_commit", "")
            _need(isinstance(provenance, str) and re.fullmatch(r"[a-f0-9]{40}", provenance) is not None,
                  "BIND_DISPATCHER_PROVENANCE")
            _dispatcher_sample(prior_status, started=time.time() - 22, previous=0,
                               provenance=provenance)
            dispatcher_before = _dispatcher_db(dependency, prior_status)
        elif owner.component == "ACCOUNT_POSITION_SUB":
            _account_position_sample(prior_status, started=time.time() - 40, previous=0)
            account_position_before = _account_position_db(dependency, prior_status, 0)
        elif owner.component == "POSITION_SUPERVISOR":
            _position_sample(prior_status, started=time.time() - 10, previous=0)
            probe_root = sealed_prior_root if sealed_prior_root is not None else root
            position_before = _position_db(
                dependency, probe_root / owner.script_name, probe_root / "src", prior_status, 0,
            )
        elif owner.component == "SAFETY_OBSERVER":
            for _ in range(3):
                row = _safety_db(dependency, prior_pid, 0)
                try:
                    _safety_sample(_binding_status(owner), row, started=time.time() - 45,
                                   previous=0, baseline=None)
                except RuntimeError:
                    time.sleep(1)
                    continue
                safety_before = row
                break
            _need(safety_before is not None, "BIND_SAFETY_PRIOR_PROGRESS")
        elif owner.component == "SHADOW_COMMAND_WORKER":
            for _ in range(3):
                row = _shadow_command_db(dependency, prior_pid)
                if row["committed"] is True:
                    shadow_command_before = row
                    break
                time.sleep(1)
            _need(shadow_command_before is not None, "BIND_SHADOW_COMMAND_PRIOR_PROGRESS")
            assert shadow_command_before is not None
            _shadow_command_sample(shadow_command_before, started=time.time() - 10,
                                   previous=0, baseline=shadow_command_before)
        elif owner.component == "OPPORTUNITY_TRACKER":
            for _ in range(3):
                row = _opportunity_db(dependency, prior_pid)
                if row["completed_read"] is True:
                    opportunity_before = row
                    break
                time.sleep(1)
            _need(opportunity_before is not None, "BIND_OPPORTUNITY_PRIOR_PROGRESS")
            assert opportunity_before is not None
            _opportunity_sample(opportunity_before, started=time.time() - 10,
                                previous=0, baseline=opportunity_before)
        elif owner.component == "M3_TRADE_ANALYST":
            m3_before = _m3_db(dependency, prior_pid)
            _m3_sample(m3_before, started=time.time() - 22, previous=0, baseline=m3_before)
        else:
            _health_sample(prior_status, started=time.time() - 22, previous=0)
            health_before = _health_db(dependency)
    
    baseline_files = {"health_baseline.json": dep.canonical(health_before)}
    if correlator_before is not None:
        baseline_files["correlator_baseline.json"] = dep.canonical(correlator_before)
    if m3_before is not None:
        baseline_files["m3_baseline.json"] = dep.canonical(m3_before)
    if dispatcher_before is not None:
        baseline_files["dispatcher_baseline.json"] = dep.canonical(dispatcher_before)
    if position_before is not None:
        baseline_files["position_baseline.json"] = dep.canonical(position_before)
    if account_position_before is not None:
        baseline_files["account_position_baseline.json"] = dep.canonical(account_position_before)
    if opportunity_before is not None:
        baseline_files["opportunity_baseline.json"] = dep.canonical(opportunity_before)
    if shadow_command_before is not None:
        baseline_files["shadow_command_baseline.json"] = dep.canonical(shadow_command_before)
    if safety_before is not None:
        baseline_files["safety_baseline.json"] = dep.canonical(safety_before)
        baseline_files["preserved_dns_dropin.conf"] = _unit_file(_SAFETY_DROPIN)
    if owner.component in _RESEARCH_OWNERS:
        if saved_baselines is not None:
            baseline_files["research_idle_baseline.json"] = saved_baselines[
                "research_idle_baseline.json"
            ]
        else:
            inventory = _research_inventory()
            _need(dep.digest(dep.canonical(inventory)) == research_idle,
                  "SUCCESSOR_RESEARCH_BASELINE")
            baseline_files["research_idle_baseline.json"] = dep.canonical({
                "inventory": inventory, "sha256": research_idle,
                "child_interpreter": "/usr/bin/python3 -I",
            })
    if next_before is not None:
        baseline_files["next_monitor_baseline.json"] = dep.canonical({
            "status": prior_status, "db": next_before,
        })
    if entry_before is not None:
        baseline_files["entry_health_baseline.json"] = dep.canonical(entry_before)
    if sealed_prior_root is not None:
        baseline_files["prior_status.json"] = dep.canonical(prior_status)
    if saved_baselines is not None:
        _need(baseline_files == saved_baselines, "BIND_BEHAVIOR_BASELINE_DRIFT")

    def accept(new: bool, started: float, runtime: Callable[[], int],
               check_neighbors: Callable[[], None]) -> dict[str, Any]:
        _need(not is_exit, "BIND_BEHAVIOR_SPECIAL_EXIT")
        count, samples, pid = -1, 0, 0
        signed_success_samples = 0
        m3_backend: tuple[int, int] | None = None
        opportunity_backend: tuple[int, int] | None = None
        shadow_command_backend: tuple[int, int] | None = None
        window: float | None = None
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            time.sleep(2)
            observed = runtime()
            if observed == 0:
                continue
            _need(observed > 0 and (pid == 0 or pid == observed), "BIND_PID_DRIFT")
            pid = observed
            check_neighbors()
            try:
                if owner.component == "M3_TRADE_ANALYST":
                    assert m3_before is not None
                    row = _m3_db(dependency, pid)
                    identity = (row["backend_pid"], row["backend_start_ms"])
                    _need(m3_backend is None or m3_backend == identity, "BIND_M3_BACKEND_DRIFT")
                    m3_backend = identity
                    if row["committed"] is not True:
                        continue
                    value = _m3_sample(row, started=started, previous=count, baseline=m3_before)
                elif owner.component == "SAFETY_OBSERVER":
                    assert safety_before is not None
                    row = _safety_db(dependency, pid, safety_before["id"])
                    value = _safety_sample(_binding_status(owner), row, started=started,
                                           previous=count, baseline=safety_before)
                elif owner.component == "SHADOW_COMMAND_WORKER":
                    assert shadow_command_before is not None
                    row = _shadow_command_db(dependency, pid)
                    identity = (row["backend_pid"], row["backend_start_ms"])
                    _need(shadow_command_backend is None or shadow_command_backend == identity,
                          "BIND_SHADOW_COMMAND_BACKEND_DRIFT")
                    shadow_command_backend = identity
                    if row["committed"] is not True:
                        continue
                    value = _shadow_command_sample(row, started=started, previous=count,
                                                   baseline=shadow_command_before)
                elif owner.component == "OPPORTUNITY_TRACKER":
                    assert opportunity_before is not None
                    row = _opportunity_db(dependency, pid)
                    identity = (row["backend_pid"], row["backend_start_ms"])
                    _need(opportunity_backend is None or opportunity_backend == identity,
                          "BIND_OPPORTUNITY_BACKEND_DRIFT")
                    opportunity_backend = identity
                    if row["completed_read"] is not True:
                        continue
                    value = _opportunity_sample(row, started=started, previous=count,
                                                baseline=opportunity_before)
                elif owner.component in _TRADING_ENTRY_OWNERS:
                    row = _entry_db(dependency, entry_account)
                    value = _entry_health_sample(
                        row, account=entry_account, connector=entry_connector,
                        commit=(sealed_prior_root.name if not new and sealed_prior_root is not None
                                else commit), started=started, previous=count,
                    )
                elif owner.component in _RESEARCH_OWNERS:
                    row = {}
                    value = _research_idle_sample(owner, pid, research_idle)
                elif owner.component in _NEXT_MONITORS:
                    row = _next_monitor_status(owner)
                    if owner.component == "RUNTIME_RECOVERY_SUPERVISOR" and sealed_prior_root is not None:
                        value = _ws_file_observation(
                            row, prior_status, started=started, previous=count,
                        )
                    else:
                        value = _next_monitor_sample(owner.component, row, started=started,
                                                     previous=count, baseline=prior_status)
                else:
                    row = _binding_status(owner)
                if owner.component == "BYBIT_LATENCY":
                    value = _public_sample(row, started=started, previous=count)
                elif owner.component == "DISPATCHER_CONTEXT_CORRELATOR":
                    value = _correlator_sample(row, started=started, previous=count,
                                               provenance=provenance)
                elif owner.component == "DISPATCHER_V2":
                    value = _dispatcher_sample(row, started=started, previous=count,
                                               provenance=provenance)
                elif owner.component == "ACCOUNT_POSITION_SUB":
                    value = _account_position_sample(row, started=started, previous=count)
                elif owner.component == "POSITION_SUPERVISOR":
                    value = _position_sample(row, started=started, previous=count)
                elif owner.component not in (
                    _NEXT_MONITORS | _RESEARCH_OWNERS | _TRADING_ENTRY_OWNERS.keys()
                ) and (
                    owner.component not in (
                    "M3_TRADE_ANALYST", "OPPORTUNITY_TRACKER", "SHADOW_COMMAND_WORKER",
                    "SAFETY_OBSERVER",
                    )
                ):
                    value = _health_sample(row, started=started, previous=count)
            except RuntimeError:
                window = None
                samples = 0
                continue
            if value > count:
                samples += 1
                if owner.component == "SAFETY_OBSERVER" and row["ok"] == 1:
                    signed_success_samples += 1
            count = value
            now = time.monotonic()
            if window is None:
                window = now
            if now - window >= 30 and samples >= 3:
                evidence = {"pid": pid, "samples": samples, "seconds": now - window}
                if owner.component == "BYBIT_LATENCY":
                    return {**evidence, "messages": count}
                if owner.component == "DISPATCHER_CONTEXT_CORRELATOR":
                    db = _correlator_db(dependency)
                    _need(db["linked_total"] == row["linked_total"], "BIND_CORRELATOR_DB_COUNT")
                    return {**evidence, "updated_at_epoch_ms": count,
                            "source_commit": provenance, "db": db,
                            "cycle_inserted": row["cycle_inserted"]}
                if owner.component == "DISPATCHER_V2":
                    db = _dispatcher_db(dependency, row)
                    return {**evidence, "updated_at_epoch_ms": count, "source_commit": provenance,
                            "db": db, "cycle": row["cycle"]}
                if owner.component == "M3_TRADE_ANALYST":
                    return {**evidence, "db": row, "completed_ms": count,
                            "new_input_processing": "NOT_EXERCISED"}
                if owner.component == "SAFETY_OBSERVER":
                    return {**evidence, "snapshot_id": count, "snapshot": row,
                            "signed_read_success_samples": signed_success_samples,
                            "exchange_read_state": "HEALTHY" if row["ok"] else "DEGRADED",
                            "financial_readiness": "NOT_CHECKED_HERE"}
                if owner.component == "SHADOW_COMMAND_WORKER":
                    assert shadow_command_before is not None
                    observed = _shadow_command_accept(row, started=started,
                                                      baseline=shadow_command_before)
                    return {**evidence, "completed_ms": count,
                            "backend_pid": row["backend_pid"], **observed}
                if owner.component == "OPPORTUNITY_TRACKER":
                    return {**evidence, "xact_ms": count, "db": row,
                            "new_input_processing": "NOT_EXERCISED"}
                if owner.component == "ACCOUNT_POSITION_SUB":
                    assert account_position_before is not None
                    db = _account_position_db(dependency, row, started)
                    observed = _account_position_accept(db, account_position_before)
                    return {**evidence, "observed_at_epoch_ms": count, "db": db,
                            "open_position_processing": observed}
                if owner.component == "POSITION_SUPERVISOR":
                    assert position_before is not None
                    probe_root = (sealed_prior_root if not new and sealed_prior_root is not None
                                  else root)
                    db = _position_db(
                        dependency, probe_root / owner.script_name, probe_root / "src", row, started,
                    )
                    observed = _position_accept(db, position_before)
                    return {**evidence, "observed_at_epoch_ms": count, "db": db,
                            "open_position_processing": observed}
                if owner.component in _TRADING_ENTRY_OWNERS:
                    return {**evidence, "health": row, "health_updated_ms": count,
                            "financial_readiness": "NOT_CHECKED_HERE",
                            "real_entry_dispatch": "NOT_EXERCISED"}
                if owner.component in _RESEARCH_OWNERS:
                    _research_idle_inventory(research_idle)
                    return {**evidence, "idle_cycle_counter": count,
                            "idle_inventory_sha256": research_idle,
                            "new_production_job": "NOT_EXERCISED",
                            "child_interpreter": "/usr/bin/python3 -I"}
                if owner.component in _NEXT_MONITORS:
                    assert next_before is not None
                    db = _next_monitor_db(dependency, owner.component)
                    verified = _next_monitor_accept(owner.component, row, db, next_before,
                                                    started=started)
                    return {**evidence, **verified, "completed_ms": count}
                assert health_before is not None
                db = _health_db(dependency)
                _need(db["id"] > health_before["id"]
                      and db["at_epoch_ms"] >= int(started * 1000) - 1000,
                      "BIND_HEALTH_DB_PROGRESS")
                return {**evidence, "checked_at_epoch": count,
                        "health_event": db, "reported_state": row["state"]}
        raise RuntimeError("COMPONENT_DEPENDENCY_BIND_PUBLIC_TIMEOUT")

    return _BindingBehavior(
        prior_status, entry_account, entry_connector, research_idle, baseline_files, accept,
    )




def _ordinary_successor_admission_owner(component: object) -> bool:
    return (isinstance(component, str) and component in _OWNERS
            and component not in _TRADING_ENTRY_OWNERS
            and component not in _RESEARCH_OWNERS
            and component not in _SUCCESSOR_ADDITIONAL_SOURCES)


def _file_successor_admission_owner(component: object) -> bool:
    return (_ordinary_successor_admission_owner(component)
            or component == "RUNTIME_RECOVERY_SUPERVISOR"
            or (isinstance(component, str)
                and component in (_TRADING_ENTRY_OWNERS.keys() | _RESEARCH_OWNERS)))


def _file_successor_plan(plan: dict[str, Any]) -> bool:
    component = plan.get("component")
    # Historical schema migration selectors lack the predecessor journal
    # fields. Never reinterpret them as authority for a file-only successor.
    if component == "RUNTIME_RECOVERY_SUPERVISOR":
        return "prior_binding_main" in plan or "prior_binding_request_sha256" in plan
    return _file_successor_admission_owner(component)


def _file_successor_owner_matches(owner: BindingOwner) -> bool:
    registered = _OWNERS.get(owner.component)
    if registered is None:
        return False
    if owner.component == "RUNTIME_RECOVERY_SUPERVISOR":
        return owner in (registered, _successor_owner(registered))
    if owner.component in _TRADING_ENTRY_OWNERS:
        return (owner == replace(registered, local_sources=owner.local_sources,
                                 entry_reader_delivery=owner.entry_reader_delivery)
                and (not owner.entry_reader_delivery or _ENTRY_READER_SOURCE in owner.local_sources)
                and tuple(sorted(set(owner.local_sources))) == owner.local_sources
                and all(name.startswith("src/") for name in owner.local_sources)
                and "src/bybit_workbench/__init__.py" in owner.local_sources)
    return owner == registered


def _ordinary_successor_request(raw: bytes) -> dict[str, Any]:
    row = _file_successor_request(raw)
    _need(_ordinary_successor_admission_owner(row["component"]),
          "SUCCESSOR_ORDINARY_REQUEST")
    return row


def _file_successor_request(raw: bytes) -> dict[str, Any]:
    """Typed fixed file-package request; no arbitrary target, path or adapter."""
    row = json.loads(raw)
    fields = {"source_commit": 40, "baseline_commit": 40,
              "dependency_digest": 64, "prior_manifest_sha256": 64,
              "prior_unit_sha256": 64, "prior_binding_main": 40,
              "prior_binding_request_sha256": 64}
    if (isinstance(row, dict) and isinstance(row.get("component"), str)
            and row["component"] in _RESEARCH_OWNERS):
        fields["research_idle_digest"] = 64
    _need(len(raw) <= 4096 and isinstance(row, dict)
          and set(row) == {"schema_version", "operation", "component", *fields}
          and type(row["schema_version"]) is int and row["schema_version"] == 6
          and row["operation"] == "PREPARE_SEALED_SUCCESSOR"
          and _file_successor_admission_owner(row["component"]),
          "SUCCESSOR_ORDINARY_REQUEST")
    for key, length in fields.items():
        _need(isinstance(row[key], str)
              and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", row[key]) is not None,
              "SUCCESSOR_IDENTITY")
    _need(row["source_commit"] != row["baseline_commit"], "SUCCESSOR_SAME_SOURCE")
    return row


def _ordinary_successor_prior_acceptance(
    plan: dict[str, Any], *, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, prior_manifest: bytes, prior_unit: bytes,
) -> dict[str, Any]:
    """Attest the predecessor's accepted root-owned ledger and rollback bytes.

    Only exact reviewed requests and fixed journal locations are selectable.
    A prepared or interrupted generation is never a rollback predecessor.
    """
    from component_release_host import _protected, _read_evidence

    main, key = plan["prior_binding_main"], plan["prior_binding_request_sha256"]
    _need(_file_successor_admission_owner(plan["component"])
          and re.fullmatch(r"[a-f0-9]{40}", main) is not None
          and re.fullmatch(r"[a-f0-9]{64}", key) is not None
          and dep.digest(prior_manifest) == plan["prior_manifest_sha256"]
          and dep.digest(prior_unit) == plan["prior_unit_sha256"],
          "SUCCESSOR_PRIOR_ACCEPTANCE_IDENTITY")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    raw = _reviewed_request_bytes(main, key, git_bytes)
    manifest = json.loads(prior_manifest)
    mode = manifest.get("rollback")
    _need(mode in ("CURRENT_SYSTEM_RESTART", "SEALED_PREDECESSOR"),
          "SUCCESSOR_PRIOR_ACCEPTANCE_MODE")
    if mode == "CURRENT_SYSTEM_RESTART":
        members = [member for member in _binding_members(raw) if dep.digest(member) == key]
        _need(len(members) == 1, "SUCCESSOR_PRIOR_REQUEST_IDENTITY")
        old = parse_binding_request(members[0])
        prefix, phase = "dependency-bind-", "ADMISSION"
    else:
        # The ordinary successor activation selector is the same fixed schema
        # and binds the exact earlier preparation request and receipt.
        selection = json.loads(raw)
        _need(dep.digest(raw) == key and isinstance(selection, dict)
              and set(selection) == {"schema_version", "operation", "component",
                                    "prepare_commit", "prepare_request_sha256",
                                    "prepare_receipt_sha256"}
              and type(selection["schema_version"]) is int and selection["schema_version"] == 6
              and selection["operation"] == "ACTIVATE_SEALED_SUCCESSOR"
              and selection["component"] == plan["component"], "SUCCESSOR_PRIOR_REQUEST_IDENTITY")
        for name, length in (("prepare_commit", 40), ("prepare_request_sha256", 64),
                             ("prepare_receipt_sha256", 64)):
            _need(isinstance(selection[name], str)
                  and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", selection[name]) is not None,
                  "SUCCESSOR_PRIOR_REQUEST_IDENTITY")
        prepare_commit = selection["prepare_commit"]
        git_bytes("merge-base", "--is-ancestor", prepare_commit, main)
        prepared = _reviewed_request_bytes(
            prepare_commit, selection["prepare_request_sha256"], git_bytes,
        )
        _need(dep.digest(prepared) == selection["prepare_request_sha256"],
              "SUCCESSOR_PRIOR_REQUEST_IDENTITY")
        old = (_successor_request(prepared) if plan["component"] == "RUNTIME_RECOVERY_SUPERVISOR"
               else _file_successor_request(prepared))
        prefix, phase = "successor-activation-", "SUCCESSOR_ADMISSION"
    _need(old["component"] == plan["component"]
          and old["source_commit"] == plan["baseline_commit"]
          and old["dependency_digest"] == plan["dependency_digest"],
          "SUCCESSOR_PRIOR_REQUEST_SCOPE")
    journal = state_root / (prefix + key + ".jsonl")
    backup = backup_root / (prefix + key)
    info = _protected(journal)
    _protected(backup, directory=True)
    _need(0 < info.st_size <= 1024 * 1024, "SUCCESSOR_PRIOR_JOURNAL_BOUNDS")
    raw_journal = _read_evidence(journal, 1024 * 1024, expected=info)
    events = [json.loads(line) for line in raw_journal.splitlines()]
    _need(raw_journal.endswith(b"\n") and len(events) >= 2
          and all(isinstance(row, dict) for row in events), "SUCCESSOR_PRIOR_JOURNAL")
    first, last = events[0], events[-1]
    _need(first.get("phase") == phase and first.get("reviewed_main") == main
          and first.get("request_sha256") == key
          and first.get("manifest_sha256") == dep.digest(prior_manifest)
          and first.get("backup") == str(backup)
          and last.get("phase") == "COMPONENT_RUNTIME_ACCEPTED",
          "SUCCESSOR_PRIOR_NOT_ACCEPTED")
    for name, data in (("manifest.json", prior_manifest), ("candidate.service", prior_unit)):
        _protected(backup / name)
        _need(_read_evidence(backup / name) == data, "SUCCESSOR_PRIOR_BACKUP_DRIFT")
    if mode == "SEALED_PREDECESSOR":
        _need(first.get("prepare_request_sha256") == selection["prepare_request_sha256"],
              "SUCCESSOR_PRIOR_PREPARATION_DRIFT")
        receipt = backup / "preparation.json"
        _protected(receipt)
        _need(dep.digest(_read_evidence(receipt)) == selection["prepare_receipt_sha256"],
              "SUCCESSOR_PRIOR_PREPARATION_DRIFT")
        evidence = last.get("evidence", {})
        _need(isinstance(evidence, dict) and evidence.get("runtime_behavior_verified") is True
              and evidence.get("neighbors_unchanged") is True, "SUCCESSOR_PRIOR_NOT_ACCEPTED")
    else:
        evidence = last
        _need(last.get("neighbors_unchanged") is True, "SUCCESSOR_PRIOR_NOT_ACCEPTED")
    _need(evidence.get("source_commit") == plan["baseline_commit"]
          and evidence.get("dependency_digest") == plan["dependency_digest"],
          "SUCCESSOR_PRIOR_ACCEPTED_SCOPE")
    return {"mode": "COMPONENT_IMMUTABLE_REFERENCE", "component": plan["component"],
            "prior_commit": plan["baseline_commit"],
            "prior_manifest_sha256": dep.digest(prior_manifest),
            "prior_unit_sha256": dep.digest(prior_unit),
            "prior_request_sha256": key, "prior_journal_sha256": dep.digest(raw_journal)}


def _ordinary_successor_live(
    owner: BindingOwner, root: Path, dependency: Path, expected: bytes, template: bytes,
) -> int:
    """Independently verify the selected sealed owner, not a legacy runtime."""
    current = _binding_unit(owner)
    _need(current["NRestarts"] == "0" and current["NeedDaemonReload"] == "no"
          and current["FragmentPath"] == str(owner.unit_path)
          and _unit_bytes(owner, template) == expected, "SUCCESSOR_RUNTIME_DRIFT")
    if current["ActiveState"] != "active" or current["SubState"] != "running":
        return 0
    pid = int(current["MainPID"])
    _need(pid > 0, "SUCCESSOR_PID_DRIFT")
    proc = Path("/proc") / str(pid)
    _need(_loaded_entry_matches((proc / "cmdline").read_bytes(),
                                root / owner.script_name, owner.argv)
          and (proc / "cwd").resolve() == root, "SUCCESSOR_RUNTIME_LOADED")
    dep.verify_loaded(dependency, pid)
    return pid


def _ordinary_successor_behavior(
    owner: BindingOwner, *, old_root: Path, root: Path, dependency: Path,
    prior_pid: int, prior_unit: bytes, candidate_unit: bytes, template: bytes,
    commit: str, baseline: str, check_neighbors: Callable[[], None],
    saved_baselines: dict[str, bytes] | None = None,
    research_idle_digest: str | None = None,
) -> tuple[dict[str, bytes], Callable[..., dict[str, Any]]]:
    """Bind the existing behavioral adapter to the two immutable generations.

    No schema mutation, no legacy rollback and no general owner selection.
    The outer release transaction still owns admission, durable backup,
    compatibility, reconciliation and the physical stop/switch/start gate.
    """
    _need(_file_successor_admission_owner(owner.component)
          and _file_successor_owner_matches(owner), "SUCCESSOR_BEHAVIOR_OWNER")
    _need(old_root == _COMPONENTS / owner.root_name / "releases" / baseline
          and root == old_root.parent / commit and root != old_root,
          "SUCCESSOR_BEHAVIOR_ROOT")
    if saved_baselines is None:
        _need(_ordinary_successor_live(owner, old_root, dependency, prior_unit, template)
              == prior_pid and prior_pid > 0, "SUCCESSOR_PRIOR_PROCESS")
    behavior = _capture_binding_behavior(
        owner, dependency=dependency, prior_pid=prior_pid, root=root,
        legacy=old_root, commit=commit,
        plan=({"research_idle_digest": research_idle_digest}
              if research_idle_digest is not None else {}),
        sealed_prior_root=old_root, saved_baselines=saved_baselines,
    )

    def accept(new: bool, *, started_at: float | None = None) -> dict[str, Any]:
        selected_root, selected_unit, selected_commit = (
            (root, candidate_unit, commit) if new else (old_root, prior_unit, baseline)
        )
        def runtime() -> int:
            pid = _ordinary_successor_live(
                owner, selected_root, dependency, selected_unit, template,
            )
            if pid and owner.component in _TRADING_ENTRY_OWNERS:
                _entry_loaded(owner, pid, selected_root, selected_commit,
                              behavior.entry_connector, dependency=dependency)
            return pid

        evidence = behavior.accept(
            new, time.time() if started_at is None else started_at, runtime, check_neighbors,
        )
        _need(type(evidence.get("pid")) is int and evidence["pid"] > 0
              and runtime() == evidence["pid"], "SUCCESSOR_BEHAVIOR_PID_DRIFT")
        check_neighbors()
        # These are the existing per-owner technical acceptance predicates.
        # NOT_EXERCISED financial/position/event scenarios remain in evidence.
        return {**evidence, "source_commit": selected_commit,
                "dependency_digest": dependency.name,
                "runtime_behavior_verified": True, "neighbors_unchanged": True,
                **({"technical_recovery": "NOT_EXERCISED"}
                   if owner.component == "RUNTIME_RECOVERY_SUPERVISOR" else {})}

    return behavior.baseline_files, accept



def _ws_file_reconciled_history(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only normalize a recorded lost systemd response, never a policy denial."""
    indexes = [i for i, row in enumerate(events)
               if row.get("phase") == "SUCCESSOR_RECONCILIATION_REQUIRED"]
    if not indexes:
        return events
    _need(len(indexes) == 1, "WS_FILE_RECONCILIATION_HISTORY")
    i = indexes[0]
    _need(i >= 2 and events[i - 1].get("phase") == "SUCCESSOR_FORWARD_FAILED"
          and (events[i - 2].get("phase"), events[i].get("reason")) in (
              ("SUCCESSOR_STOP_INTENT", "STOP_OUTCOME_UNKNOWN"),
              ("SUCCESSOR_START_INTENT", "START_OUTCOME_UNKNOWN"),
          ), "WS_FILE_RECONCILIATION_HISTORY")
    return events[:i - 1] + events[i + 1:]


@dataclass(frozen=True)
class _ResearchSuccessorStop:
    phase: str
    intent: dict[str, Any] | None
    proven: bool


def _research_successor_history(
    events: list[dict[str, Any]], *, digest: str, prior_pid: int,
) -> tuple[list[dict[str, Any]], _ResearchSuccessorStop | None]:
    """Check the exact quiesce receipt and strip only its auxiliary phases."""
    stop_phases = ("SUCCESSOR_STOP_INTENT", "SUCCESSOR_ROLLBACK_STOP_INTENT")
    normal: list[dict[str, Any]] = []
    stops: dict[str, _ResearchSuccessorStop] = {}
    for row in events:
        phase = row.get("phase")
        if phase in ("RESEARCH_QUIESCE_INTENT", "RESEARCH_QUIESCENT",
                     "RESEARCH_STOP_ALREADY_INACTIVE"):
            _need(bool(normal) and normal[-1].get("phase") in stop_phases,
                  "SUCCESSOR_RESEARCH_HISTORY")
            direction = normal[-1]["phase"]
            evidence = stops[direction]
            _need(row.get("idle_inventory_sha256") == digest and not evidence.proven,
                  "SUCCESSOR_RESEARCH_HISTORY")
            if phase == "RESEARCH_STOP_ALREADY_INACTIVE":
                _need(direction == stop_phases[1] and evidence.intent is None,
                      "SUCCESSOR_RESEARCH_HISTORY")
                stops[direction] = _ResearchSuccessorStop(direction, None, True)
                continue
            _need(type(row.get("pid")) is int and row["pid"] > 0
                  and isinstance(row.get("start_ticks"), str) and row["start_ticks"].isdigit()
                  and (direction != stop_phases[0] or row["pid"] == prior_pid),
                  "SUCCESSOR_RESEARCH_HISTORY")
            if phase == "RESEARCH_QUIESCE_INTENT":
                _need(evidence.intent is None, "SUCCESSOR_RESEARCH_HISTORY")
                stops[direction] = _ResearchSuccessorStop(direction, row, False)
            else:
                intent = evidence.intent
                _need(intent is not None and row["pid"] == intent["pid"]
                      and row["start_ticks"] == intent["start_ticks"],
                      "SUCCESSOR_RESEARCH_HISTORY")
                stops[direction] = _ResearchSuccessorStop(direction, intent, True)
            continue
        if phase in stop_phases:
            assert isinstance(phase, str)
            _need(phase not in stops, "SUCCESSOR_RESEARCH_HISTORY")
            stops[phase] = _ResearchSuccessorStop(phase, None, False)
        normal.append(row)
    normal = _ws_file_reconciled_history(normal)
    pending = None
    for i, row in enumerate(normal):
        phase = row.get("phase")
        if phase in stop_phases:
            assert isinstance(phase, str)
            evidence = stops[phase]
            if i == len(normal) - 1:
                pending = evidence
            else:
                _need(evidence.proven, "SUCCESSOR_RESEARCH_QUIESCE_UNPROVEN")
    return normal, pending


def _ordinary_successor_activate_locked(
    raw: bytes, prepared: bytes, receipt: bytes, *, plan: dict[str, Any],
    owner: BindingOwner, old_root: Path, root: Path,
    prior_files: dict[str, bytes], files: dict[str, bytes],
    prior_unit: bytes, candidate_unit: bytes, prior_pid: int, dependency: Path,
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, compatibility_check: Callable[[str, str, str], None],
    prior_owner: BindingOwner | None = None,
) -> str:
    """Fixed file-package successor transaction under the existing controller lock.

    The caller has verified the typed reviewed selection and preparation
    receipt. No schema adapter is selected and no free-form service exists.
    The compatibility proof is a controller-owned dependency, never a field
    in the reviewed request. Unknown journal outcomes are not replayed.
    """
    from component_release_host import _ctl, _neighbor_unit, _neighbors, _protected
    from component_release_host import _record, _syncdir, _write

    _need(_file_successor_admission_owner(owner.component)
          and _file_successor_owner_matches(owner) and plan["component"] == owner.component,
          "SUCCESSOR_ORDINARY_OWNER")
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    _need(old_root == _COMPONENTS / owner.root_name / "releases" / baseline
          and root == old_root.parent / commit and root != old_root,
          "SUCCESSOR_BEHAVIOR_ROOT")
    template = git_bytes("show", reviewed_main + ":" + owner.prior_fixture)
    reference = _ordinary_successor_prior_acceptance(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        state_root=state_root, backup_root=backup_root,
        prior_manifest=prior_files["COMPONENT_MANIFEST.json"], prior_unit=prior_unit,
    )
    recovery_sql = (_ws_unchanged_schema_source(plan, git_bytes)
                    if owner.component == "RUNTIME_RECOVERY_SUPERVISOR" else None)
    research_idle = plan.get("research_idle_digest") if owner.component in _RESEARCH_OWNERS else None
    if owner.component in _RESEARCH_OWNERS:
        _need(isinstance(research_idle, str) and re.fullmatch(r"[a-f0-9]{64}", research_idle)
              is not None, "SUCCESSOR_RESEARCH_INVENTORY")

    def verify_research_idle() -> None:
        if research_idle is not None:
            _research_idle_inventory(research_idle)

    def verify_recovery_schema() -> None:
        if recovery_sql is not None:
            _run_ws_schema_program(
                recovery_sql, recovery_sql, "check_unchanged",
                record=lambda phase, **fields: print(
                    "WS_FILE_SCHEMA_READ=" + dep.canonical(
                        {"phase": phase, **fields},
                    ).decode("ascii"),
                    flush=True,
                ),
            )

    def verify_recovery_writer(expected: dict[str, bytes]) -> None:
        if recovery_sql is None:
            return
        prior_status = json.loads(expected["prior_status.json"])
        fields = dict(line.split("=", 1) for line in _ctl(
            "show", owner.unit, "-p", "User", "-p", "Group",
            "-p", "ProtectSystem", "-p", "ReadWritePaths",
        ).splitlines() if "=" in line)
        current = _successor_writer_state(
            fields, journal=_RECOVERY_JOURNAL, uid=pwd.getpwnam("cripta").pw_uid,
            gid=grp.getgrnam("cripta").gr_gid,
        )
        _need(dep.digest(current) == prior_status.get("journal_sha256"),
              "SUCCESSOR_RECOVERY_JOURNAL_CHANGED_RECONCILE")

    key = dep.digest(raw)
    journal = state_root / ("successor-activation-" + key + ".jsonl")
    backup = backup_root / ("successor-activation-" + key)
    checkpoint = {
        **({"unchanged_schema.json": dep.canonical({"sql_sha256": dep.digest(recovery_sql),
                                                    "operation": "check_unchanged"})}
           if recovery_sql is not None else {}),
        "prior.service": prior_unit, "candidate.service": candidate_unit,
        "prior_manifest.json": prior_files["COMPONENT_MANIFEST.json"],
        "manifest.json": files["COMPONENT_MANIFEST.json"], "preparation.json": receipt,
        "rollback_reference.json": dep.canonical(reference),
    }
    header = {
        "phase": "SUCCESSOR_ADMISSION", "reviewed_main": reviewed_main,
        "request_sha256": key, "prepare_request_sha256": dep.digest(prepared),
        "manifest_sha256": dep.digest(files["COMPONENT_MANIFEST.json"]),
        "prior_pid": prior_pid, "backup": str(backup),
    }

    def verify_checkpoint() -> None:
        _protected(backup, directory=True)
        _need(set(path.name for path in backup.iterdir()) == set(checkpoint),
              "SUCCESSOR_CHECKPOINT_FILE_SET")
        for name, data in checkpoint.items():
            _protected(backup / name)
            _need((backup / name).read_bytes() == data, "SUCCESSOR_CHECKPOINT_DRIFT")
        _sealed_successor_files(old_root, prior_files)
        _sealed_successor_files(root, files)

    def read_checkpoint(sealed: object) -> dict[str, bytes]:
        _need(isinstance(sealed, dict) and set(checkpoint) <= set(sealed)
              and all(isinstance(name, str) and re.fullmatch(r"[a-z_]+\.(?:json|service|conf)", name)
                      and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
                      for name, digest in sealed.items()), "SUCCESSOR_CHECKPOINT_SEAL")
        assert isinstance(sealed, dict)
        _protected(backup, directory=True)
        _need(set(path.name for path in backup.iterdir()) == set(sealed),
              "SUCCESSOR_CHECKPOINT_FILE_SET")
        saved: dict[str, bytes] = {}
        for name, digest in sealed.items():
            path = backup / name
            _protected(path)
            data = path.read_bytes()
            _need(dep.digest(data) == digest, "SUCCESSOR_CHECKPOINT_DRIFT")
            saved[name] = data
        _need(all(saved[name] == data for name, data in checkpoint.items()),
              "SUCCESSOR_CHECKPOINT_DRIFT")
        return saved

    def manager_idle() -> bool:
        return not any(owner.unit in line.split()
                       for line in _ctl("list-jobs", "--no-legend", "--plain").splitlines())

    def replace_unit(before: bytes, after: bytes) -> None:
        if research_idle is not None:
            _sealed_successor_unit_replace(
                owner, before, after, template=template, research_idle_digest=research_idle,
            )
        else:
            _sealed_successor_unit_replace(owner, before, after, template=template)

    def stop_selected(phase: str, record_stop: Callable[..., None]) -> None:
        if research_idle is None:
            _ctl("stop", owner.unit)
            return
        verify_research_idle()
        state = _binding_unit(owner)
        _need(manager_idle(), "SUCCESSOR_RESEARCH_MANAGER_BUSY")
        if state["MainPID"] == "0" and state["ActiveState"] == "inactive":
            _need(phase == "SUCCESSOR_ROLLBACK_STOP_INTENT" and state["SubState"] == "dead",
                  "SUCCESSOR_RESEARCH_STOP_UNVERIFIED")
            record_stop("RESEARCH_STOP_ALREADY_INACTIVE", idle_inventory_sha256=research_idle)
            return
        selected = _unit_bytes(owner, template)
        _need(selected in (prior_unit, candidate_unit), "SUCCESSOR_RESEARCH_BINDING_DRIFT")
        selected_root = old_root if selected == prior_unit else root
        pid = _ordinary_successor_live(owner, selected_root, dependency, selected, template)
        _need(pid > 0 and (phase != "SUCCESSOR_STOP_INTENT"
              or (pid == prior_pid and selected == prior_unit)), "SUCCESSOR_RESEARCH_PID_DRIFT")
        _research_stop(owner, pid, research_idle, lambda: _ctl("stop", owner.unit),
                       manager_idle, record_stop)

    def start_selected() -> None:
        verify_research_idle()
        _ctl("start", owner.unit)

    neighbors_to_preserve = _next_monitor_neighbors(owner)
    if owner.component == "SAFETY_OBSERVER":
        neighbors_to_preserve += ("cripta-dns-override.service", "systemd-resolved.service")

    def snapshot_neighbors() -> dict[str, Any]:
        return {
            "units": {unit: _neighbor_unit(unit) for unit in neighbors_to_preserve},
            "trading": _neighbors(_TRADING_SUB, (owner.unit,)),
        }

    def record(phase: str, **fields: object) -> None:
        try:
            _record(journal, phase, **fields)
        except Exception as exc:
            raise _BindJournalUnavailable("SUCCESSOR_JOURNAL_UNAVAILABLE") from exc

    source_check()
    verify_recovery_schema()
    _sealed_successor_files(old_root, prior_files)
    _sealed_successor_files(root, files)
    if os.path.lexists(journal):
        _protected(journal)
        _need(0 < journal.stat().st_size <= 1024 * 1024, "SUCCESSOR_JOURNAL_BOUNDS")
        journal_bytes = journal.read_bytes()
        _need(journal_bytes.endswith(b"\n"), "SUCCESSOR_JOURNAL_TRUNCATED")
        events = [json.loads(line) for line in journal_bytes.splitlines()]
        _need(bool(events) and all(isinstance(row, dict) for row in events)
              and all(events[0].get(k) == v for k, v in header.items()),
              "SUCCESSOR_JOURNAL_IDENTITY")
        saved = read_checkpoint(events[0].get("checkpoint_sha256"))
        baseline_files = {name: data for name, data in saved.items()
                          if name not in checkpoint and name != "neighbors.json"}
        saved_neighbors = json.loads(saved["neighbors.json"])
        checkpoint.update(saved)
        verify_checkpoint()
        last = events[-1]
        _need(manager_idle(), "SUCCESSOR_RECONCILIATION_REQUIRED")
        if research_idle is not None and last.get("phase") == "RESEARCH_PAUSE_RECONCILED":
            raise RuntimeError("SUCCESSOR_RESEARCH_PAUSE_RECONCILED_REVIEW_REQUIRED")
        if last.get("phase") in ("COMPONENT_RUNTIME_ACCEPTED", "SUCCESSOR_ROLLBACK_VERIFIED"):
            accepted = last["phase"] == "COMPONENT_RUNTIME_ACCEPTED"
            selected_root, selected_unit, selected_commit = (
                (root, candidate_unit, commit) if accepted else (old_root, prior_unit, baseline)
            )
            evidence = last.get("evidence", {})
            _need(isinstance(evidence, dict) and evidence.get("runtime_behavior_verified") is True
                  and evidence.get("neighbors_unchanged") is True
                  and evidence.get("source_commit") == selected_commit
                  and evidence.get("dependency_digest") == dependency.name,
                  "SUCCESSOR_ACCEPTED_RECEIPT")
            pid = _ordinary_successor_live(
                owner, selected_root, dependency, selected_unit, template,
            )
            _need(pid > 0, "SUCCESSOR_ACCEPTED_RUNTIME_DRIFT")
            if owner.component in _TRADING_ENTRY_OWNERS:
                health = json.loads(baseline_files["entry_health_baseline.json"])
                _entry_successor_health(owner, selected_root, dependency, pid,
                                        expected_connector=health["account_connector_id"])
            if recovery_sql is not None:
                verify_recovery_writer(saved)
                _ws_file_observation(
                    _next_monitor_status(owner), json.loads(saved["prior_status.json"]),
                    started=time.time() - 25, previous=0,
                )
                _need(evidence.get("technical_recovery") == "NOT_EXERCISED",
                      "WS_FILE_ACCEPTANCE_SCOPE")
            if accepted:
                return "COMPONENT_ALREADY_ACCEPTED"
            raise RuntimeError("SUCCESSOR_ROLLED_BACK")
        # Resume only a strict prefix of the original transaction. An intent
        # is not completion: every physical step is independently reconciled.
        phase = last.get("phase")
        phases = [event.get("phase") for event in events]
        pending: _ResearchSuccessorStop | None = None
        if research_idle is not None:
            events, pending = _research_successor_history(
                events, digest=research_idle, prior_pid=prior_pid,
            )
            phase = events[-1].get("phase")
            last = events[-1]
            phases = [event.get("phase") for event in events]
        elif recovery_sql is not None:
            events = _ws_file_reconciled_history(events)
            phase = events[-1].get("phase")
            last = events[-1]
            phases = [event.get("phase") for event in events]
        forward = ["SUCCESSOR_ADMISSION", "SUCCESSOR_STOP_INTENT",
                   "SUCCESSOR_BINDING_INTENT", "SUCCESSOR_RELOAD_INTENT",
                   "SUCCESSOR_START_INTENT"]
        if phases == forward[:len(phases)]:
            new = True
            route = forward
        else:
            _need(phases.count("SUCCESSOR_FORWARD_FAILED") == 1,
                  "SUCCESSOR_RECONCILIATION_REQUIRED")
            split = phases.index("SUCCESSOR_FORWARD_FAILED")
            _need(2 <= split <= len(forward) and phases[:split] == forward[:split],
                  "SUCCESSOR_RECONCILIATION_REQUIRED")
            route = forward[:split] + ["SUCCESSOR_FORWARD_FAILED", "SUCCESSOR_ROLLBACK_STOP_INTENT"]
            if split >= 3:
                route.append("SUCCESSOR_ROLLBACK_BINDING_INTENT")
            route.extend(("SUCCESSOR_ROLLBACK_RELOAD_INTENT", "SUCCESSOR_ROLLBACK_START_INTENT"))
            _need(phases == route[:len(phases)], "SUCCESSOR_RECONCILIATION_REQUIRED")
            new = False
        if pending is not None:
            current = _binding_unit(owner)
            if current["ActiveState"] == "active":
                _need(pending.intent is not None, "SUCCESSOR_STOP_OUTCOME_UNKNOWN")
                assert pending.intent is not None
                actual = _unit_bytes(owner, template)
                _need(actual in (prior_unit, candidate_unit)
                      and (pending.phase != "SUCCESSOR_STOP_INTENT" or actual == prior_unit),
                      "SUCCESSOR_RESEARCH_BINDING_DRIFT")
                selected_root = old_root if actual == prior_unit else root
                pid = _ordinary_successor_live(
                    owner, selected_root, dependency, actual, template,
                )
                _need(pid == pending.intent["pid"], "SUCCESSOR_RESEARCH_PID_DRIFT")
                resumed = _research_reconcile_pause(
                    owner, pending.intent, prior_unit, candidate_unit, research_idle,
                )
                record("RESEARCH_PAUSE_RECONCILED", pid=resumed, restart_performed=False)
                raise RuntimeError("SUCCESSOR_RESEARCH_PAUSE_RECONCILED_REVIEW_REQUIRED")
            _need(pending.proven and current["MainPID"] == "0"
                  and current["ActiveState"] == "inactive"
                  and current["SubState"] == "dead", "SUCCESSOR_RESEARCH_QUIESCE_UNPROVEN")
        selected_root, selected_unit = (root, candidate_unit) if new else (old_root, prior_unit)

        def check_saved_neighbors() -> None:
            _need(snapshot_neighbors() == saved_neighbors, "SUCCESSOR_NEIGHBOR_DRIFT")

        def resume_guard() -> dict[str, str]:
            source_check()
            verify_checkpoint()
            check_saved_neighbors()
            verify_recovery_writer(saved)
            verify_research_idle()
            if new:
                compatibility_check(owner.component, baseline, commit)
            _need(manager_idle(), "SUCCESSOR_RECONCILIATION_REQUIRED")
            state = _binding_unit(owner)
            _need(state["NRestarts"] == "0" and state["NeedDaemonReload"] in ("yes", "no"),
                  "SUCCESSOR_RESUME_MANAGER_STATE")
            return state

        if phase == route[-1]:
            # A recorded start is never replayed, even if the unit is inactive.
            started_at = last.get("started_at_epoch")
        else:
            prefix = "SUCCESSOR_" if new else "SUCCESSOR_ROLLBACK_"
            stop_phase, bind_phase, reload_phase = (
                prefix + "STOP_INTENT", prefix + "BINDING_INTENT", prefix + "RELOAD_INTENT",
            )

            def stopped_state() -> dict[str, str]:
                state = resume_guard()
                _need(state["MainPID"] == "0" and state["ActiveState"] == "inactive"
                      and state["SubState"] == "dead", "SUCCESSOR_STOP_OUTCOME_UNKNOWN")
                return state

            if stop_phase not in phases:
                # No stop intent exists for this direction. Verify the exact
                # running generation, or an already stopped rollback target.
                current = resume_guard()
                current_unit = _unit_bytes(owner, template)
                _need(current_unit == prior_unit
                      or (not new and bind_phase in route and current_unit == candidate_unit),
                      "SUCCESSOR_RESUME_BINDING_DRIFT")
                if current["ActiveState"] == "active":
                    current_root = old_root if current_unit == prior_unit else root
                    pid = _ordinary_successor_live(
                        owner, current_root, dependency, current_unit, template,
                    )
                    _need(pid > 0 and (not new or pid == prior_pid),
                          "SUCCESSOR_RESUME_PRIOR_DRIFT")
                    record(stop_phase)
                    stop_selected(stop_phase, record)
                else:
                    _need(not new, "SUCCESSOR_RESUME_PRIOR_DRIFT")
                    stopped_state()
                    record(stop_phase)
                    if research_idle is not None:
                        stop_selected(stop_phase, record)
                phases.append(stop_phase)
            # A stop intent with a still-running/failed or ambiguous unit is
            # unknown, not permission for a second stop.
            stopped_state()
            actual_unit = _unit_bytes(owner, template)
            other_unit = prior_unit if new else candidate_unit
            if bind_phase in route and reload_phase not in phases:
                if bind_phase not in phases:
                    _need(actual_unit == other_unit or (not new and actual_unit == selected_unit),
                          "SUCCESSOR_RESUME_BINDING_DRIFT")
                    record(bind_phase)
                    phases.append(bind_phase)
                _need(actual_unit in (other_unit, selected_unit), "SUCCESSOR_RESUME_BINDING_DRIFT")
                if actual_unit != selected_unit:
                    stopped_state()
                    replace_unit(other_unit, selected_unit)
            _need(_unit_bytes(owner, template) == selected_unit, "SUCCESSOR_RESUME_BINDING_DRIFT")
            state = stopped_state()
            if reload_phase not in phases:
                record(reload_phase)
            # A stale manager needs the already-approved reload. A manager
            # that has loaded the exact selected binding must not reload twice.
            if state["NeedDaemonReload"] == "yes":
                _ctl("daemon-reload")
            ready = stopped_state()
            _need(ready["NeedDaemonReload"] == "no"
                  and str(selected_root / owner.script_name) in ready["ExecStart"].split()
                  and _ordinary_successor_live(
                      owner, selected_root, dependency, selected_unit, template,
                  ) == 0, "SUCCESSOR_RESUME_RELOAD_UNVERIFIED")
            started_at = time.time()
            record(route[-1], started_at_epoch=started_at)
            start_selected()

        _need(type(started_at) in (int, float) and 0 < started_at <= time.time(),
              "SUCCESSOR_START_INTENT_CLOCK")
        if new:
            compatibility_check(owner.component, baseline, commit)
        selected_pid = _ordinary_successor_live(
            owner, selected_root, dependency, selected_unit, template,
        )
        _need(selected_pid > 0 and selected_pid != prior_pid,
              "SUCCESSOR_START_OUTCOME_UNKNOWN")
        check_saved_neighbors()
        _, resume_accept = _ordinary_successor_behavior(
            owner, old_root=old_root, root=root, dependency=dependency, prior_pid=prior_pid,
            prior_unit=prior_unit, candidate_unit=candidate_unit, template=template,
            commit=commit, baseline=baseline, check_neighbors=check_saved_neighbors,
            saved_baselines=baseline_files, research_idle_digest=research_idle,
        )
        evidence = resume_accept(new, started_at=started_at)
        _need(evidence.get("runtime_behavior_verified") is True
              and evidence.get("pid") == selected_pid
              and evidence.get("neighbors_unchanged") is True,
              "SUCCESSOR_RESUME_BEHAVIOR_UNVERIFIED")
        verify_checkpoint()
        check_saved_neighbors()
        _need(manager_idle() and _ordinary_successor_live(
            owner, selected_root, dependency, selected_unit, template,
        ) == selected_pid, "SUCCESSOR_RESUME_RUNTIME_DRIFT")
        if new:
            record("COMPONENT_RUNTIME_ACCEPTED", evidence=evidence, resumed_without_restart=True)
            return "COMPONENT_RUNTIME_ACCEPTED"
        record("SUCCESSOR_ROLLBACK_VERIFIED", evidence=evidence, resumed_without_restart=True)
        raise RuntimeError("SUCCESSOR_ROLLED_BACK")

    # A source/proof defect must stop BEFORE the first durable mutation intent.
    compatibility_check(owner.component, baseline, commit)
    verify_research_idle()
    initial = _binding_unit(owner)
    _need(manager_idle() and _ordinary_successor_live(
        owner, old_root, dependency, prior_unit, template,
    ) == prior_pid and prior_pid > 0, "SUCCESSOR_PRIOR_PROCESS_DRIFT")
    predecessor = prior_owner if prior_owner is not None else owner
    _need(predecessor.component == owner.component and _file_successor_owner_matches(predecessor),
          "SUCCESSOR_PREDECESSOR_OWNER")
    _binding_import(predecessor, dependency / dep._LAUNCHER,
                    old_root / predecessor.script_name, dependency)
    _binding_import(owner, dependency / dep._LAUNCHER, root / owner.script_name, dependency)
    neighbors = snapshot_neighbors()

    def check_neighbors() -> None:
        _need(snapshot_neighbors() == neighbors, "SUCCESSOR_NEIGHBOR_DRIFT")

    baseline_files, accept = _ordinary_successor_behavior(
        owner, old_root=old_root, root=root, dependency=dependency, prior_pid=prior_pid,
        prior_unit=prior_unit, candidate_unit=candidate_unit, template=template,
        commit=commit, baseline=baseline, check_neighbors=check_neighbors,
        research_idle_digest=research_idle,
    )
    verify_recovery_writer(baseline_files)
    verify_research_idle()
    backup.mkdir(mode=0o700)
    _syncdir(backup_root)
    checkpoint["neighbors.json"] = dep.canonical(neighbors)
    _need(not (set(checkpoint) & set(baseline_files)), "SUCCESSOR_CHECKPOINT_COLLISION")
    checkpoint.update(baseline_files)
    header["checkpoint_sha256"] = {name: dep.digest(data) for name, data in checkpoint.items()}
    for name, data in checkpoint.items():
        _write(backup / name, data, 0, 0o600)
    _syncdir(backup)
    _write(journal, dep.canonical(header) + b"\n", 0, 0o600)
    _syncdir(state_root)
    verify_checkpoint()
    started_at: float | None = None
    stop_phase = "SUCCESSOR_STOP_INTENT"

    def record_switch(phase: str, **fields: object) -> None:
        nonlocal started_at, stop_phase
        if phase in ("SUCCESSOR_STOP_INTENT", "SUCCESSOR_ROLLBACK_STOP_INTENT"):
            stop_phase = phase
        if phase in ("SUCCESSOR_START_INTENT", "SUCCESSOR_ROLLBACK_START_INTENT"):
            started_at = time.time()
            fields["started_at_epoch"] = started_at
        record(phase, **fields)

    def accept_selected(new: bool) -> dict[str, Any]:
        _need(started_at is not None, "SUCCESSOR_START_INTENT_CLOCK")
        return accept(new, started_at=started_at)

    def reconcile() -> None:
        current = _binding_unit(owner)
        _need(manager_idle() and current["ActiveState"] in ("active", "inactive", "failed")
              and _unit_bytes(owner, template) in (prior_unit, candidate_unit),
              "SUCCESSOR_RECONCILIATION_REQUIRED")
        verify_checkpoint()
        verify_recovery_writer(checkpoint)
        verify_research_idle()

    def admission() -> None:
        source_check()
        compatibility_check(owner.component, baseline, commit)
        reconcile()
        _need(_binding_unit(owner) == initial and _ordinary_successor_live(
            owner, old_root, dependency, prior_unit, template,
        ) == prior_pid, "SUCCESSOR_ADMISSION_DRIFT")
        check_neighbors()

    def stopped() -> None:
        reconcile()
        current = _binding_unit(owner)
        _need(current["MainPID"] == "0" and current["ActiveState"] == "inactive",
              "SUCCESSOR_STOP_UNVERIFIED")

    def stop() -> None:
        reconcile()
        stop_selected(stop_phase, record_switch)

    def select(new: bool) -> None:
        stopped()
        if new:
            source_check()
            compatibility_check(owner.component, baseline, commit)
            check_neighbors()
        desired, expected = ((candidate_unit, prior_unit) if new
                             else (prior_unit, candidate_unit))
        if not new and _unit_bytes(owner, template) == desired:
            return
        replace_unit(expected, desired)

    return _switch_prepared_successor(
        record=record_switch, verify_admission=admission, stop=stop, verify_stopped=stopped,
        schema=None, select=select, reload=lambda: _ctl("daemon-reload"),
        start=start_selected, accept=accept_selected, reconcile=reconcile,
        strict_systemd=recovery_sql is not None or research_idle is not None,
    )


def _bind_dependency_locked(raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
                            source_check: Callable[[], None], state_root: Path,
                            backup_root: Path, dependency: Path) -> str:
    """Scoped non-financial owner activation on the existing root controller.

    Original executable source and original service bytes are retained. The
    rollback is a *current-system* restart of the previous binding, proven by
    exact source/import checks; deleted pre-update ELF bytes cannot be revived.
    No financial, permission, migration, package-manager or global runtime change.
    """
    from component_release_host import _ctl, _dir, _neighbor_unit, _protected, _record
    from component_release_host import _syncdir, _write

    plan = parse_binding_request(raw)
    is_exit = plan["component"] == "EXIT"
    owner = _EXIT_OWNER if is_exit else _OWNERS[plan["component"]]
    exit_binding: Any = None
    if is_exit:
        exit_binding = _load_exit_binding(reviewed_main, git_bytes, state_root)
    neighbors_to_preserve = _LATENCY_NEIGHBORS + ((_LATENCY,) if owner.component != "BYBIT_LATENCY" else ())
    if owner.component in ("DISPATCHER_CONTEXT_CORRELATOR", "M3_TRADE_ANALYST"):
        neighbors_to_preserve += ("cripta-health-monitor.service", "cripta-dispatcher-v2.service")
    if owner.component == "M3_TRADE_ANALYST":
        neighbors_to_preserve += ("cripta-dispatcher-v2-context-correlator.service",)
    if owner.component == "DISPATCHER_V2":
        neighbors_to_preserve += ("cripta-health-monitor.service",
                                  "cripta-dispatcher-v2-context-correlator.service",
                                  "cripta-m3-trade-analyst.service")
    if owner.component == "POSITION_SUPERVISOR":
        neighbors_to_preserve += (
            "cripta-health-monitor.service", "cripta-dispatcher-v2-context-correlator.service",
            "cripta-m3-trade-analyst.service", "cripta-dispatcher-v2.service",
            "cripta-lifecycle-supervisor.service", "cripta-universal-exit-shadow.service",
        )
    if owner.component == "ACCOUNT_POSITION_SUB":
        neighbors_to_preserve += (
            "cripta-health-monitor.service", "cripta-dispatcher-v2-context-correlator.service",
            "cripta-m3-trade-analyst.service", "cripta-dispatcher-v2.service",
            "cripta-position-supervisor.service", "cripta-lifecycle-supervisor.service",
            "cripta-universal-exit-shadow.service",
            "cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service",
        )
    if owner.component == "OPPORTUNITY_TRACKER":
        neighbors_to_preserve += (
            "cripta-health-monitor.service", "cripta-dispatcher-v2-context-correlator.service",
            "cripta-m3-trade-analyst.service", "cripta-dispatcher-v2.service",
            "cripta-position-supervisor.service",
            "cripta-account-position@ta-853ac5fcd58185697396d33cd57459fa.service",
            "cripta-lifecycle-supervisor.service", "cripta-universal-exit-shadow.service",
            "cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service",
        )
    if owner.component == "SHADOW_COMMAND_WORKER":
        neighbors_to_preserve += (
            "cripta-health-monitor.service", "cripta-dispatcher-v2-context-correlator.service",
            "cripta-m3-trade-analyst.service", "cripta-dispatcher-v2.service",
            "cripta-position-supervisor.service", "cripta-opportunity-tracker.service",
            "cripta-account-position@ta-853ac5fcd58185697396d33cd57459fa.service",
            "cripta-lifecycle-supervisor.service", "cripta-universal-exit-shadow.service",
            "cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service",
        )
    if owner.component == "SAFETY_OBSERVER":
        neighbors_to_preserve += (
            "cripta-health-monitor.service", "cripta-dispatcher-v2-context-correlator.service",
            "cripta-m3-trade-analyst.service", "cripta-dispatcher-v2.service",
            "cripta-position-supervisor.service", "cripta-opportunity-tracker.service",
            "cripta-shadow-command-worker.service",
            "cripta-account-position@ta-853ac5fcd58185697396d33cd57459fa.service",
            "cripta-lifecycle-supervisor.service", "cripta-universal-exit-shadow.service",
            "cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service",
            "cripta-runtime-recovery-supervisor.service",
            "cripta-dns-override.service", "systemd-resolved.service",
        )
    if owner.component in _NEXT_MONITORS | _RESEARCH_OWNERS | _TRADING_ENTRY_OWNERS.keys() or is_exit:
        neighbors_to_preserve = _next_monitor_neighbors(owner)
    source_check()
    digest = plan["dependency_digest"]
    _need(dependency == _COMPONENTS / "dependencies" / digest, "BIND_PACKAGE_SCOPE")
    commit = plan["source_commit"]
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    entry = git_bytes("show", commit + ":" + owner.entry)
    _need(dep.digest(entry) == plan["source_sha256"], "BIND_SOURCE_IDENTITY")
    root = _COMPONENTS / owner.root_name / "releases" / commit
    key = dep.digest(raw)
    journal = state_root / ("dependency-bind-" + key + ".jsonl")
    backup = backup_root / ("dependency-bind-" + key)
    if is_exit:
        assert exit_binding is not None
        baseline = commit
        legacy = root
        exit_binding.verify_artifact(plan, root, dependency, git_bytes, reviewed_main)
        _protected(owner.unit_path.parent, directory=True)
        if journal.exists():
            _protected(backup, directory=True)
            _protected(backup / "prior.service")
            prior = (backup / "prior.service").read_bytes()
        else:
            prior = _unit_file(owner.unit_path)
        candidate = exit_binding.binding(plan, prior)
        local_files: dict[str, bytes] = {}
    else:
        baseline = plan["baseline_commit"]
        git_bytes("merge-base", "--is-ancestor", baseline, commit)
        legacy = owner.legacy_root / "releases" / baseline
        _need((owner.legacy_root / "current").resolve() == legacy
              and (legacy / owner.entry).read_bytes() == entry
              and git_bytes("show", baseline + ":" + owner.entry) == entry,
              "BIND_LEGACY_SOURCE")
        _need(dep._file_digest(owner.python_at(legacy)) ==
              dep._file_digest(dependency / dep._PYTHON), "BIND_RESTART_PYTHON")
        prior = git_bytes("show", reviewed_main + ":" + owner.prior_fixture)
    if owner.component in _TRADING_ENTRY_OWNERS:
        from component_release_host import archive_files

        _need(baseline == commit, "BIND_ENTRY_UNCHANGED_SOURCE")
        local_files = archive_files(git_bytes("archive", "--format=tar", commit, "--", "src"))
        _need(bool(local_files) and all(name.startswith("src/") for name in local_files)
              and "src/bybit_workbench/__init__.py" in local_files, "BIND_ENTRY_SOURCE_CLOSURE")
        owner = replace(owner, local_sources=tuple(sorted(local_files)))
        for name, data in local_files.items():
            _need((legacy / name).read_bytes() == data, "BIND_LEGACY_LOCAL_SOURCE")
    elif not is_exit:
        local_files = {name: git_bytes("show", commit + ":" + name)
                       for name in owner.local_sources}
        for name, data in local_files.items():
            _need((legacy / name).read_bytes() == data
                  and git_bytes("show", baseline + ":" + name) == data,
                  "BIND_LEGACY_LOCAL_SOURCE")
    if not is_exit:
        candidate = owner_binding(owner, prior, root, dependency)
    # Verify exact predecessor before creating any immutable candidate bytes.
    if not journal.exists():
        initial = _binding_unit(owner)
        _need(_unit_bytes(owner, prior) == prior
              and initial["FragmentPath"] == str(owner.prior_unit_path)
              and initial["ActiveState"] == "active" and initial["SubState"] == "running"
              and initial["NeedDaemonReload"] == "no" and initial["NRestarts"] == "0"
              and int(initial["MainPID"]) > 0, "BIND_PRIOR_RUNTIME")
    gid = grp.getgrnam("cripta").gr_gid
    if not is_exit:
        for directory in (root.parent.parent, root.parent, root):
            _dir(directory, gid)
    script = root / owner.script_name
    manifest = dep.canonical({
        "schema": 1, "component": owner.component, "source_commit": commit,
        **({"baseline_commit": baseline} if baseline != commit else {}),
        "source_sha256": dep.digest(entry), "dependency_digest": digest,
        "unit_sha256": dep.digest(candidate), "entrypoint": str(script),
        "prior_unit_sha256": dep.digest(prior), "rollback": "CURRENT_SYSTEM_RESTART",
        **({"source_compatibility_commit": plan["source_compatibility_commit"],
            "retained_artifact_sha256": plan["payload_sha256"],
            "retained_manifest_sha256": plan["manifest_sha256"]} if is_exit else {}),
        **({"preserved_dropin_sha256": _SAFETY_DROPIN_SHA256}
           if owner.component == "SAFETY_OBSERVER" else {}),
        **({"prior_template": str(owner.prior_unit_path), "instance_prior_absent": True}
           if owner.prior_fragment else {}),
        **({"local_sources": {name: dep.digest(data) for name, data in local_files.items()}}
           if local_files else {}),
    })
    if not is_exit:
        files = {script: entry, root / "COMPONENT_MANIFEST.json": manifest,
                 **{root / name: data for name, data in local_files.items()}}
        if owner.component in _TRADING_ENTRY_OWNERS:
            files[root / "INSTALLED_COMMIT"] = (commit + "\n").encode("ascii")
        directories = {parent for path in files for parent in path.parents
                       if parent != root and parent.is_relative_to(root)}
        for directory in sorted(directories, key=lambda path: len(path.parts)):
            _dir(directory, gid)
        for path, data in files.items():
            if not path.exists():
                _write(path, data, gid, 0o440)
            _protected(path)
            _need(path.read_bytes() == data and stat.S_IMODE(path.stat().st_mode) == 0o440,
                  "BIND_ARTIFACT_DRIFT")
        _need(set(root.rglob("*")) == set(files) | directories, "BIND_ARTIFACT_SET")
        for directory in sorted(directories, key=lambda path: -len(path.parts)):
            _syncdir(directory)
        _syncdir(root)
    if journal.exists():
        _protected(journal)
        events = [json.loads(line) for line in journal.read_bytes().splitlines()]
        if owner.component in _RESEARCH_OWNERS:
            intent = _research_pause_intent(events)
            if intent is not None:
                resumed = _research_reconcile_pause(
                    owner, intent, prior, candidate, plan["research_idle_digest"],
                )
                _record(journal, "RESEARCH_PAUSE_RECONCILED", pid=resumed,
                        restart_performed=False)
                raise RuntimeError("BIND_RESEARCH_PAUSE_RECONCILED_REVIEW_REQUIRED")
        terminal = events[-1]["phase"] if events else ""
        _need(terminal == "COMPONENT_RUNTIME_ACCEPTED"
              or (is_exit and terminal == "COMPONENT_RUNTIME_BEHAVIOR_PENDING"),
              "BIND_RECONCILIATION_REQUIRED")
        _need(_unit_bytes(owner, prior) == candidate, "BIND_RECONCILIATION_REQUIRED")
        current = _binding_unit(owner)
        _need(current["ActiveState"] == "active" and current["SubState"] == "running"
              and current["NRestarts"] == "0" and current["NeedDaemonReload"] == "no"
              and current["FragmentPath"] == str(owner.unit_path),
              "BIND_ACCEPTED_RUNTIME_DRIFT")
        pid = int(current["MainPID"])
        _need(pid > 0, "BIND_ACCEPTED_PID")
        _need(_loaded_entry_matches((Path("/proc") / str(pid) / "cmdline").read_bytes(),
                                    script, owner.argv), "BIND_ACCEPTED_ENTRY_DRIFT")
        dep.verify_loaded(dependency, pid)
        if is_exit:
            assert exit_binding is not None
            exit_binding.loaded(plan, dependency, new=True)
            _protected(backup / "manifest.json")
            _need((backup / "manifest.json").read_bytes() == manifest,
                  "BIND_EXIT_RECEIPT_DRIFT")
            if terminal == "COMPONENT_RUNTIME_BEHAVIOR_PENDING":
                # Re-evaluate behavior on the already selected generation.
                # Do not issue another stop/start for an external read delay.
                source_check()
                from component_release_host import _neighbors
                fresh_neighbors = _neighbors(_TRADING_SUB, (owner.unit,))

                def check_resumed_neighbors() -> None:
                    _need(_neighbors(_TRADING_SUB, (owner.unit,)) == fresh_neighbors,
                          "BIND_EXIT_RESUME_NEIGHBOR_DRIFT")

                evidence = exit_binding.accept(
                    plan, dependency, new=True, started=time.time(),
                    check_unit=lambda: _unit_bytes(owner, prior) == candidate,
                    check_neighbors=check_resumed_neighbors,
                )
                if not evidence["runtime_behavior_verified"]:
                    return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
                _record(journal, "COMPONENT_RUNTIME_ACCEPTED", dependency_digest=digest,
                        source_commit=commit, evidence=evidence, resumed_without_restart=True)
                return "COMPONENT_RUNTIME_ACCEPTED"
        if owner.component in _TRADING_ENTRY_OWNERS:
            prior_health_path = backup / "entry_health_baseline.json"
            _protected(prior_health_path)
            saved_health = json.loads(prior_health_path.read_bytes())
            account = _TRADING_SUB if owner.component == "ENTRY_SUB" else _TRADING_MAIN
            connector = saved_health["account_connector_id"]
            _entry_health_sample(_entry_db(dependency, account), account=account,
                                 connector=connector, commit=commit,
                                 started=time.time() - 10, previous=0)
            _entry_loaded(owner, pid, root, commit, connector, dependency=dependency)
        return "COMPONENT_ALREADY_ACCEPTED"
    initial = _binding_unit(owner)
    _need(_unit_bytes(owner, prior) == prior
          and initial["FragmentPath"] == str(owner.prior_unit_path)
          and initial["ActiveState"] == "active" and initial["SubState"] == "running"
          and initial["NeedDaemonReload"] == "no" and initial["NRestarts"] == "0"
          and int(initial["MainPID"]) > 0, "BIND_PRIOR_RUNTIME")
    prior_pid = int(initial["MainPID"])
    prior_args = (Path("/proc") / str(prior_pid) / "cmdline").read_bytes().split(b"\0")
    if is_exit:
        assert exit_binding is not None
        exit_binding.loaded(plan, dependency, new=False, allow_deleted=True)
        exit_binding.import_parity(plan, root, dependency)
    else:
        _need(prior_args == [
            str(owner.python_at(owner.legacy_root / "current")).encode("ascii"),
            str(owner.legacy_root / "current" / owner.entry).encode("ascii"),
            *(arg.encode("ascii") for arg in owner.argv), b"",
        ], "BIND_PRIOR_ARGV")
        _binding_import(owner, owner.python_at(legacy), legacy / owner.entry, None)
        _binding_import(owner, dependency / dep._LAUNCHER, script, dependency)
    behavior = _capture_binding_behavior(
        owner, dependency=dependency, prior_pid=prior_pid, root=root, legacy=legacy,
        commit=commit, plan=plan, exit_binding=exit_binding,
    )
    prior_status, entry_account, entry_connector, research_idle = (
        behavior.prior_status, behavior.entry_account, behavior.entry_connector,
        behavior.research_idle,
    )
    neighbors = {unit: _neighbor_unit(unit) for unit in neighbors_to_preserve}
    if is_exit:
        from component_release_host import _neighbors
        neighbors["exit_protected_scope"] = _neighbors(_TRADING_SUB, (owner.unit,))
    backup.mkdir(mode=0o700)
    _syncdir(backup_root)
    for name, data in (("prior.service", prior), ("candidate.service", candidate),
                       ("manifest.json", manifest), ("neighbors.json", dep.canonical(neighbors))):
        _write(backup / name, data, 0, 0o600)
    for name, data in behavior.baseline_files.items():
        _write(backup / name, data, 0, 0o600)
    _syncdir(backup)
    _write(journal, dep.canonical({
        "phase": "ADMISSION", "reviewed_main": reviewed_main, "request_sha256": key,
        "backup": str(backup), "prior_pid": prior_pid, "manifest_sha256": dep.digest(manifest),
    }) + b"\n", 0, 0o600)
    _syncdir(state_root)

    def record(phase: str, **details: object) -> None:
        try:
            _record(journal, phase, **details)
        except Exception as exc:
            raise _BindJournalUnavailable("BIND_JOURNAL_UNAVAILABLE") from exc

    def check_neighbors() -> None:
        current_neighbors = {u: _neighbor_unit(u) for u in neighbors_to_preserve}
        if is_exit:
            from component_release_host import _neighbors
            current_neighbors["exit_protected_scope"] = _neighbors(_TRADING_SUB, (owner.unit,))
        _need(current_neighbors == neighbors, "BIND_NEIGHBOR_DRIFT")

    def check_entry_rollback_source() -> None:
        if is_exit:
            assert exit_binding is not None
            exit_binding.verify_artifact(
                plan, root, dependency, git_bytes, reviewed_main, rollback_only=True,
            )
            exit_binding.import_parity(plan, root, dependency, rollback_only=True)
        elif owner.component in _TRADING_ENTRY_OWNERS:
            _need((owner.legacy_root / "current").resolve() == legacy
                  and (legacy / owner.entry).read_bytes() == entry
                  and all((legacy / name).read_bytes() == data
                          for name, data in local_files.items())
                  and dep._file_digest(owner.python_at(legacy)) ==
                      dep._file_digest(dependency / dep._PYTHON),
                  "BIND_ENTRY_ROLLBACK_SOURCE_DRIFT")

    def accept(*, new: bool, started: float) -> dict[str, Any]:
        expected = candidate if new else prior
        if is_exit:
            assert exit_binding is not None
            return exit_binding.accept(
                plan, dependency, new=new, started=started,
                check_unit=lambda: _unit_bytes(owner, prior) == expected,
                check_neighbors=check_neighbors,
            )

        def runtime() -> int:
            current = _binding_unit(owner)
            _need(current["NRestarts"] == "0" and current["NeedDaemonReload"] == "no"
                  and _unit_bytes(owner, prior) == expected
                  and current["FragmentPath"] == str(
                      owner.unit_path if new else owner.prior_unit_path),
                  "BIND_RUNTIME_DRIFT")
            if current["ActiveState"] != "active" or current["SubState"] != "running":
                return 0
            observed = int(current["MainPID"])
            _need(observed > 0, "BIND_PID_DRIFT")
            proc = Path("/proc") / str(observed)
            cmdline = (proc / "cmdline").read_bytes()
            if new:
                _need(_loaded_entry_matches(cmdline, script, owner.argv), "BIND_LOADED_ENTRY")
                dep.verify_loaded(dependency, observed)
            else:
                _need(cmdline.split(b"\0") == prior_args and dep._file_digest(proc / "exe") ==
                      dep._file_digest(dependency / dep._PYTHON), "BIND_ROLLBACK_LOADED")
            if owner.component in _TRADING_ENTRY_OWNERS:
                _entry_loaded(owner, observed, root if new else legacy, commit, entry_connector,
                              dependency=dependency if new else None)
            return observed

        return behavior.accept(new, started, runtime, check_neighbors)

    def no_pending_job() -> bool:
        return not any(owner.unit in line.split()
                       for line in _ctl("list-jobs", "--no-legend", "--plain").splitlines())

    source_check()
    _need(_binding_unit(owner) == initial and no_pending_job()
          and _unit_bytes(owner, prior) == prior
          and (backup / "prior.service").read_bytes() == prior, "BIND_ADMISSION_DRIFT")
    check_neighbors()
    if is_exit:
        assert exit_binding is not None
        exit_binding.loaded(plan, dependency, new=False, allow_deleted=True)
        exit_binding.verify_artifact(plan, root, dependency, git_bytes, reviewed_main)
    if owner.component in _TRADING_ENTRY_OWNERS:
        check_entry_rollback_source()
        _entry_health_sample(_entry_db(dependency, entry_account), account=entry_account,
                             connector=entry_connector, commit=commit,
                             started=time.time() - 10, previous=0)
        _entry_loaded(owner, prior_pid, legacy, commit, entry_connector, dependency=None)
    if owner.component in _NEXT_MONITORS:
        _next_monitor_sample(owner.component, _next_monitor_status(owner),
                             started=time.time() - 45, previous=0, baseline=prior_status)
    stop_attempted = False

    def stop_for_deploy() -> None:
        nonlocal stop_attempted
        record("DEPLOY_STOP_INTENT")
        stop_attempted = True
        _ctl("stop", owner.unit)

    try:
        if owner.component in _RESEARCH_OWNERS:
            _research_stop(owner, prior_pid, research_idle, stop_for_deploy,
                           no_pending_job, record)
        else:
            stop_for_deploy()
        stopped = _binding_unit(owner)
        _need(stopped["MainPID"] == "0" and stopped["ActiveState"] == "inactive",
              "BIND_STOP_UNVERIFIED")
        record("DEPLOY_BINDING_INTENT")
        _binding_replace(owner, prior, candidate,
                         prior_template=prior if owner.prior_fragment else None)
        record("DEPLOY_RELOAD_INTENT")
        _ctl("daemon-reload")
        started = time.time()
        record("DEPLOY_START_INTENT")
        _ctl("start", owner.unit)
        evidence = accept(new=True, started=started)
        check_neighbors()
        if is_exit and not evidence["runtime_behavior_verified"]:
            record("COMPONENT_RUNTIME_BEHAVIOR_PENDING", dependency_digest=digest,
                   source_commit=commit, evidence=evidence, neighbors_unchanged=True)
            return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        record("COMPONENT_RUNTIME_ACCEPTED", dependency_digest=digest,
               source_commit=commit, evidence=evidence, neighbors_unchanged=True)
        return "COMPONENT_RUNTIME_ACCEPTED"
    except _BindJournalUnavailable:
        raise
    except Exception as exc:
        if not stop_attempted:
            record("DEPLOY_ADMISSION_REJECTED", reason=type(exc).__name__)
            raise
        reason = type(exc).__name__
        if is_exit and re.fullmatch(r"(?:COMPONENT_DEPENDENCY_|EXIT_PROCESS_)[A-Z0-9_]{1,140}",
                                    str(exc)):
            reason = str(exc)
        record("DEPLOY_FAILED", reason=reason)
        # Unknown process/manager state is not permission to replay a stop.
        actual = _unit_bytes(owner, prior)
        _need(actual in (prior, candidate) and no_pending_job(), "BIND_OUTCOME_UNKNOWN")
        current = _binding_unit(owner)
        _need(current["ActiveState"] in ("active", "inactive", "failed"),
              "BIND_OUTCOME_UNKNOWN")
        if is_exit and actual == prior and current == initial:
            assert exit_binding is not None
            exit_binding.loaded(plan, dependency, new=False, allow_deleted=True)
            check_neighbors()
            record("DEPLOY_ABORTED_PRIOR_UNCHANGED", reason=reason, prior_pid=prior_pid)
            raise RuntimeError("COMPONENT_DEPENDENCY_EXIT_PRIOR_UNCHANGED") from exc
        def stop_for_rollback() -> None:
            record("ROLLBACK_STOP_INTENT")
            _ctl("stop", owner.unit)

        if owner.component in _RESEARCH_OWNERS and int(current["MainPID"]) > 0:
            _research_stop(owner, int(current["MainPID"]), research_idle, stop_for_rollback,
                           no_pending_job, record)
        else:
            stop_for_rollback()
        stopped = _binding_unit(owner)
        _need(stopped["MainPID"] == "0" and stopped["ActiveState"] == "inactive",
              "BIND_ROLLBACK_STOP")
        if actual == candidate:
            record("ROLLBACK_BINDING_INTENT")
            _binding_replace(owner, candidate, prior,
                             prior_template=prior if owner.prior_fragment else None)
        check_entry_rollback_source()
        record("ROLLBACK_RELOAD_INTENT")
        _ctl("daemon-reload")
        started = time.time()
        record("ROLLBACK_START_INTENT")
        _ctl("start", owner.unit)
        evidence = accept(new=False, started=started)
        if is_exit and not evidence["runtime_behavior_verified"]:
            record("COMPONENT_ROLLBACK_BEHAVIOR_PENDING", evidence=evidence,
                   rollback_scope="CURRENT_SYSTEM_RESTART")
            raise RuntimeError("COMPONENT_DEPENDENCY_BIND_ROLLBACK_BEHAVIOR_PENDING") from exc
        record("COMPONENT_ROLLBACK_VERIFIED", evidence=evidence,
               rollback_scope="CURRENT_SYSTEM_RESTART")
        raise RuntimeError("COMPONENT_DEPENDENCY_BIND_FAILED_ROLLBACK_VERIFIED") from exc

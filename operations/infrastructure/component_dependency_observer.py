"""Same-source Observer dependency binding under the permanent release lock."""
from __future__ import annotations

import grp
import json
import os
import re
import socket
import stat
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import component_dependency_closure as dep
import component_dependency_prepare as stage
import component_release_host as host
from component_release_runtime import (
    FullUnitComponentBindings,
    _JournalUnavailable,
    observer_dependency_binding,
    observer_sealed_successor_binding,
    transition_component,
)
from observer_signed_stability_865 import ReleaseTiming

_UNIT = "cripta-universal-entry-observer.service"
_ENTRY = "operations/monitoring/universal_entry_shadow.py"
_LOCK = "operations/infrastructure/observer_component_requirements.lock"
_STATUS = Path("/var/lib/cripta/universal_entry_observer/status.json")
_SCOPES = {"p90l90_legacy_main_ltc_inj", "p90l90_legacy_sub_dot_arb_apt"}
_SYMBOLS = {"APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"}
_OWNER = stage.BindingOwner("ENTRY_OBSERVER", _UNIT, "entry_observer", _ENTRY, "", _STATUS)


def need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_" + reason)


def artifact(plan: dict[str, Any], root: Path, dependency: Path,
             git_bytes: Callable[..., bytes], main: str) -> bytes:
    for path in (Path("/srv"), Path("/srv/cripta"), stage._COMPONENTS,
                 root.parent.parent, root.parent, root):
        host._protected(path, directory=True)
    commit = plan["source_commit"]
    for sha in (commit, plan["producer_commit"]):
        git_bytes("merge-base", "--is-ancestor", sha, main)
    raw = (root / "COMPONENT_MANIFEST.json").read_bytes()
    need(dep.digest(raw) == plan["manifest_sha256"], "MANIFEST")
    meta = json.loads(raw)
    need(meta["schema"] == "ENTRY_OBSERVER_COMPONENT_SUCCESSOR_V2"
         and meta["component"] == "ENTRY_OBSERVER" and meta["source_commit"] == commit
         and meta["producer_commit"] == plan["producer_commit"]
         and meta["migrations"] == "NONE" and meta["unit_sha256"] == plan["prior_unit_sha256"]
         and meta["dependency_lock_sha256"] == plan["dependency_lock_sha256"], "MANIFEST_SCOPE")
    inventory = meta["source_sha256"]
    need(isinstance(inventory, dict) and 0 < len(inventory) <= 5000
         and inventory.get(_ENTRY) == plan["source_sha256"]
         and inventory.get(_LOCK) == plan["dependency_lock_sha256"], "INVENTORY")
    files = host.archive_files(git_bytes(
        "archive", "--format=tar", commit, "--", *sorted(inventory),
    ))
    need(set(files) == set(inventory), "SOURCE_SET")
    gid = grp.getgrnam("cripta").gr_gid
    expected = set(files) | {"COMPONENT_MANIFEST.json", "pinned_observer.service",
                             "INSTALLED_COMMIT", "COMPONENT_INSTALLED_COMMIT"}
    actual = set()
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if rel.parts[0] == ".venv":
            continue
        info = host._protected(path, directory=path.is_dir())
        need(info.st_gid == gid and stat.S_IMODE(info.st_mode) ==
             (0o550 if path.is_dir() else 0o440), "ARTIFACT_OWNER")
        if not path.is_dir():
            actual.add(rel.as_posix())
    need(actual == expected, "ARTIFACT_SET")
    for name, data in files.items():
        need(dep.digest(data) == inventory[name] and (root / name).read_bytes() == data,
             "SOURCE_BYTES")
    for marker in ("INSTALLED_COMMIT", "COMPONENT_INSTALLED_COMMIT"):
        need((root / marker).read_bytes() == (commit + "\n").encode("ascii"), "MARKER")
    host._verify_venv(root / ".venv", meta["venv_fingerprint"])
    need(dep._file_digest(root / ".venv/bin/python") == plan["restart_python_sha256"]
         == dep._file_digest(dependency / dep._PYTHON), "RESTART_PYTHON")
    prior = (root / "pinned_observer.service").read_bytes()
    need(dep.digest(prior) == plan["prior_unit_sha256"], "UNIT")
    return prior


_IMPORT = r'''
import importlib.metadata as md,json,runpy,socket,sys
from pathlib import Path
import psycopg
def blocked(*args,**kwargs):
    raise RuntimeError("OBSERVER_IMPORT_SIDE_EFFECT")
socket.socket.connect=blocked
socket.create_connection=blocked
psycopg.connect=blocked
psycopg.Connection.connect=blocked
root,site=map(Path,sys.argv[1:3])
versions=json.loads(sys.argv[3])
found={}
for d in md.distributions(path=[str(site)]):
    n=d.metadata["Name"].lower().replace("_","-")
    if n in versions:
        assert n not in found
        found[n]=d.version
assert found==versions
import websocket,pydantic,pydantic_core,typing_extensions,typing_inspection,annotated_types
import greenlet,sqlalchemy
for m in (psycopg,websocket,pydantic,pydantic_core,typing_extensions,typing_inspection,
          annotated_types,greenlet,sqlalchemy):
    assert Path(m.__file__).resolve().is_relative_to(site)
m=runpy.run_path(str(root/"operations/monitoring/universal_entry_shadow.py"),
                 run_name="dependency_import_probe")
assert callable(m["main"])
import operations.monitoring.r06_pg_only_entry
for name,mod in tuple(sys.modules.items()):
    if name.startswith(("bybit_workbench","operations.monitoring")) and getattr(mod,"__file__",None):
        assert Path(mod.__file__).resolve().is_relative_to(root)
print(json.dumps({"python":list(sys.version_info[:3]),"pq":psycopg.pq.version(),"versions":found}))
'''


# The running-owner successor must include the exact child entrypoints before
# the preparation receipt can be issued. This does not exercise SQL, transfer
# cursors, or require the active registry. The predecessor needs only its
# existing ABI; the new candidate must additionally support the handoff.
_DIRECTED_IMPORTS = r'''
from operations.monitoring import r06_entry_resume as resume
from operations.monitoring.r06_pg_only_entry import _bundles
from operations.monitoring.r06_entry_resume import (
    DirectedCursorTransfer, transfer_directed_cursors, reconcile_directed_cursors,
    _require_safe_existing_checkpoint_bridge,
)
assert Path(resume.__file__).resolve() == root/"operations/monitoring/r06_entry_resume.py"
assert all(callable(value) for value in (
    _bundles, DirectedCursorTransfer, transfer_directed_cursors,
    reconcile_directed_cursors, _require_safe_existing_checkpoint_bridge,
))
'''
_RUNNING_IMPORT = _IMPORT.replace(
    "import operations.monitoring.r06_pg_only_entry\n",
    "import operations.monitoring.r06_pg_only_entry\n" + _DIRECTED_IMPORTS,
)


def run_probe(dependency: Path, root: Path, program: str, *, candidate: bool = True,
              isolated: bool = False, args: tuple[str, ...] = ()) -> dict[str, Any]:
    site = (dependency / "usr/lib/python3.12/site-packages" if candidate
            else root / ".venv/lib/python3.12/site-packages")
    python = dependency / dep._LAUNCHER if candidate else root / ".venv/bin/python"
    paths = f"{root}/src:{root}" + (":" + str(site) if candidate else "")
    cmd = [
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=25",
        "--property=WorkingDirectory=" + str(root),
        *(["--property=PrivateNetwork=yes", "--property=PrivateTmp=yes"] if isolated else []),
        "/usr/bin/env", "PYTHONPATH=" + paths, "PYTHONNOUSERSITE=1",
        "CRIPTA_RELEASE_COMMIT=" + root.name, str(python), "-B",
        *(["-S", "-P"] if candidate else []), "-c", program, *args,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    need(result.returncode == 0 and len(result.stdout) <= 2 * 1024 * 1024, "READ_PROBE")
    row = json.loads(result.stdout)
    need(isinstance(row, dict), "READ_PROBE_FORMAT")
    return row


def import_parity(root: Path, dependency: Path) -> None:
    versions = {}
    for line in (root / _LOCK).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-z0-9-]+)==([0-9.]+) --hash=sha256:[a-f0-9]{64}", line)
        need(match is not None, "LOCK_FORMAT")
        assert match is not None
        name, version = match.groups()
        need(name not in versions, "LOCK_DUPLICATE")
        versions[name] = version
    need(len(versions) == 9, "LOCK_CLOSURE")
    results = []
    for new in (False, True):
        site = (dependency / "usr/lib/python3.12/site-packages" if new
                else root / ".venv/lib/python3.12/site-packages")
        row = run_probe(dependency, root, _IMPORT, candidate=new, isolated=True,
                        args=(str(root), str(site), json.dumps(versions, sort_keys=True)))
        need(row.get("versions") == versions and row.get("python", [])[:2] == [3, 12]
             and type(row.get("pq")) is int and row["pq"] > 0, "IMPORT_RESULT")
        results.append(row)
    need(results[0] == results[1], "IMPORT_ABI_PARITY")


_DB = r'''
import hashlib,json,psycopg
from psycopg.rows import dict_row
def digest(x):
    return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(",",":")).encode()).hexdigest()
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
        options="-c default_transaction_read_only=on -c statement_timeout=7000",
        row_factory=dict_row) as db:
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    db.execute("SET LOCAL TIME ZONE 'UTC'")
    def docs(sql, params=()):
        return [next(iter(r.values())) for r in db.execute(sql,params).fetchall()]
    def lock(key,hashfn):
        return docs("SELECT pid FROM pg_locks WHERE locktype='advisory' "
          "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
          "AND classid=(("+hashfn+" >> 32)&4294967295)::oid "
          "AND objid=("+hashfn+"&4294967295)::oid AND objsubid=1 "
          "AND mode='ExclusiveLock' AND granted ORDER BY pid",(key,key))
    assert docs("SELECT current_user")==["cripta"]
    assert docs("SHOW transaction_read_only")==["on"]
    active=docs("""SELECT to_jsonb(s) FROM analytics.native_public_trade_source_sessions s
        WHERE market_source_id='ms-bybit-mainnet-public-v1' AND state='ACTIVE'""")
    source=active[0] if len(active)==1 else None
    cursors=docs("""SELECT to_jsonb(c) FROM analytics.native_public_trade_source_cursors c
        WHERE source_session_id=%s ORDER BY external_symbol""",
        (source["source_session_id"],)) if source else []
    rows=docs("""SELECT to_jsonb(c) FROM strategy_entry.p90_scoped_native_consumer_checkpoints c
        ORDER BY source_session_id,strategy_id""")
    for row in rows:
        row["causal_state_sha256"]=digest(row.pop("causal_state"))
    sessions=docs("""SELECT to_jsonb(s) FROM analytics.native_public_trade_source_sessions s
        WHERE source_session_id IN (SELECT source_session_id FROM
            strategy_entry.p90_scoped_native_consumer_checkpoints) ORDER BY source_session_id""")
    transitions=docs("""SELECT to_jsonb(t) FROM strategy_entry.p90_r06_fresh_epoch_transitions t
        ORDER BY source_session_id,strategy_id""")
    bridges=docs("""SELECT to_jsonb(b) FROM strategy_entry.p90_r06_checkpoint_release_bridges b
        ORDER BY to_jsonb(b)::text""")
    regs=docs("""SELECT to_jsonb(r) FROM strategy_entry.p90l90_real_source_release_compatibility r
        WHERE epoch_id IN (SELECT epoch_id FROM strategy_entry.p90l90_real_source_epochs
                           WHERE status='ACTIVE') ORDER BY loaded_commit""")
    owners=lock("R06_P90_PG_ONLY_ENTRY_DECISION_OWNER","hashtext(%s)::bigint")
    source_owners=lock("cripta:market-source:native-public-trade:one-producer:v1",
                       "hashtextextended(%s,0)")
    print(json.dumps({"source":source,"source_count":len(active),"source_owners":source_owners,
        "cursors":cursors,
        "owners":owners,"rows":rows,"sessions":sessions,"transitions":transitions,
        "bridges":digest(bridges),"registrations":digest(regs)},sort_keys=True))
'''


def stamp(value: Any) -> float:
    need(isinstance(value, str), "TIME")
    parsed = datetime.fromisoformat(value)
    need(parsed.tzinfo is not None, "TIMEZONE")
    return parsed.timestamp()


def keyed(rows: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    result = {(r["source_session_id"], r["strategy_id"]): r for r in rows}
    need(len(result) == len(rows), "DUPLICATE_CHECKPOINT")
    return result


def checkpoint_progress(old: dict[str, Any], new: dict[str, Any]) -> None:
    for key in ("strategy_id", "strategy_version", "entry_plan_fingerprint",
                "exit_plan_fingerprint", "source_session_id", "producer_release_commit",
                "consumer_release_commit", "bootstrap_publication_id", "bootstrap_source_at"):
        need(old[key] == new[key], "CHECKPOINT_IDENTITY")
    before = (old["frame_number"], old["frame_index"])
    after = (new["frame_number"], new["frame_index"])
    need(after >= before and new["last_publication_id"] >= old["last_publication_id"]
         and stamp(new["checked_at"]) >= stamp(old["checked_at"]), "CHECKPOINT_REGRESSION")
    if after == before:
        need(old["last_exec_id"] == new["last_exec_id"], "CHECKPOINT_EXEC_DRIFT")
    if new["last_publication_id"] == old["last_publication_id"]:
        need(after == before and new["causal_state_sha256"] == old["causal_state_sha256"],
             "CHECKPOINT_CAUSAL_DRIFT")


def preserve(before: dict[str, Any], after: dict[str, Any]) -> None:
    """Existing history stays byte-identical; only the previously active rows may advance."""
    old, new = keyed(before["rows"]), keyed(after["rows"])
    need(old.keys() <= new.keys() and before["bridges"] == after["bridges"]
         and before["registrations"] == after["registrations"], "HISTORY_DRIFT")
    old_session = before["source"]["source_session_id"]
    new_session = after["source"]["source_session_id"]
    for key, row in old.items():
        if key[0] == old_session:
            checkpoint_progress(row, new[key])
        else:
            need(row == new[key], "HISTORICAL_CHECKPOINT_DRIFT")
    old_trans = keyed(before["transitions"])
    new_trans = keyed(after["transitions"])
    need(all(new_trans.get(k) == v for k, v in old_trans.items()), "TRANSITION_HISTORY_DRIFT")
    if new_session == old_session:
        need(old.keys() == new.keys() and old_trans == new_trans, "UNEXPECTED_BOOTSTRAP")
        return
    # Natural upstream GAP recovery, not a controller-created epoch or bridge.
    terminal = [s for s in after["sessions"] if s["source_session_id"] == old_session]
    need(len(terminal) == 1 and terminal[0]["state"] == "GAP"
         and terminal[0]["ended_at"] is not None, "UPSTREAM_GAP_UNVERIFIED")
    expected = {(new_session, scope) for scope in _SCOPES}
    need(set(new) - set(old) == expected and set(new_trans) - set(old_trans) == expected,
         "RECOVERY_SCOPE")
    for scope in _SCOPES:
        prior = new[(old_session, scope)]
        row = new[(new_session, scope)]
        tr = new_trans[(new_session, scope)]
        required = {
            "strategy_id": scope, "strategy_version": prior["strategy_version"],
            "previous_source_session_id": old_session, "source_session_id": new_session,
            "previous_consumer_release": prior["consumer_release_commit"],
            "consumer_release_commit": row["consumer_release_commit"],
            "previous_frame_number": prior["frame_number"],
            "previous_frame_index": prior["frame_index"],
            "previous_last_exec_id": prior["last_exec_id"],
            "previous_bootstrap_publication_id": prior["bootstrap_publication_id"],
            "previous_last_publication_id": prior["last_publication_id"],
            "previous_causal_state_sha256": prior["causal_state_sha256"],
            "bootstrap_publication_id": row["bootstrap_publication_id"],
            "bootstrap_source_at": row["bootstrap_source_at"],
            "transition_kind": "NO_ORDER_FRESH_EPOCH_AFTER_GAP",
        }
        need(all(tr.get(k) == v for k, v in required.items())
             and stamp(prior["checked_at"]) <= stamp(terminal[0]["ended_at"])
             < stamp(row["bootstrap_source_at"]) <= stamp(tr["recorded_at"]), "RECOVERY_LINEAGE")
        need(all(row[k] == prior[k] for k in (
            "strategy_version", "entry_plan_fingerprint", "exit_plan_fingerprint",
            "producer_release_commit", "consumer_release_commit",
        )), "RECOVERY_PLAN_DRIFT")


def retained_baseline(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Stopping Observer never requires it to bootstrap a new upstream epoch.

    If the producer has a genuine GAP while Observer is stopping, retain
    the last verified epoch's exact checkpoints as the reference. The next
    live sample must prove the actual fresh transition, not invent one.
    """
    source = after["source"]
    old_session = before["source"]["source_session_id"]
    old_keys = keyed(before["rows"]).keys()
    new_keys = keyed(after["rows"]).keys()
    if source is not None and (
        source["source_session_id"] == old_session or new_keys != old_keys
    ):
        preserve(before, after)
        return after
    terminal = [r for r in after["sessions"] if r["source_session_id"] == old_session]
    need(after["source_count"] <= 1 and len(terminal) == 1
         and terminal[0]["state"] == "GAP" and terminal[0]["ended_at"] is not None,
         "STOPPED_UPSTREAM_GAP_UNVERIFIED")
    retained = {**after, "source": before["source"]}
    preserve(before, retained)
    need(all(stamp(r["checked_at"]) <= stamp(terminal[0]["ended_at"])
             for r in retained["rows"] if r["source_session_id"] == old_session),
         "STOPPED_UPSTREAM_CHECKPOINT_AFTER_GAP")
    return retained


def socket_table() -> dict[str, tuple[str, str, list[int]]]:
    result = subprocess.run(["/usr/bin/ss", "-xnpH"], capture_output=True, text=True, timeout=5)
    need(result.returncode == 0 and not result.stderr.strip(), "SOCKET_DIAGNOSTICS")
    sockets = {}
    for line in result.stdout.splitlines():
        fields = line.split(None, 8)
        if len(fields) == 9 and fields[1] == "ESTAB":
            inode = fields[5]
            need(inode not in sockets, "SOCKET_AMBIGUOUS")
            sockets[inode] = (fields[4], fields[7],
                              [int(p) for p in re.findall(r"pid=(\d+)", fields[8])])
    return sockets


def socket_preflight() -> None:
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        a, b = str(os.fstat(left.fileno()).st_ino), str(os.fstat(right.fileno()).st_ino)
        sockets = socket_table()
        need(a in sockets and b in sockets and sockets[a][1] == b and sockets[b][1] == a
             and os.getpid() in sockets[a][2] and os.getpid() in sockets[b][2], "SOCKET_PREFLIGHT")


def prove_owner(backend: int, pid: int) -> None:
    sockets = socket_table()
    peers = {client for inode, (path, peer, pids) in sockets.items()
             if path == "/var/run/postgresql/.s.PGSQL.5432" and backend in pids
             and peer in sockets and sockets[peer][1] == inode for client in sockets[peer][2]}
    need(peers == {pid}, "ADVISORY_OWNER_PID")


def loaded(plan: dict[str, Any], root: Path, dependency: Path, *,
           candidate: bool, expected_restarts: str = "0") -> dict[str, Any]:
    fields = stage._binding_unit(_OWNER)
    need(fields["NeedDaemonReload"] == "no" and expected_restarts.isdigit()
         and fields["NRestarts"] == expected_restarts, "UNIT_IDENTITY")
    identity = host._loaded(_UNIT, root, _ENTRY, commit=root.name)
    proc = Path("/proc") / str(identity["pid"])
    argv = (proc / "cmdline").read_bytes().split(b"\0")
    need(stage._loaded_entry_matches(b"\0".join(argv), root / _ENTRY, ()), "ENTRYPOINT")
    path = f"{root}/src:{root}"
    if candidate:
        path += ":" + str(dependency / "usr/lib/python3.12/site-packages")
        dep.verify_loaded(dependency, identity["pid"])
    else:
        need(argv == [os.fsencode(root / ".venv/bin/python"), b"-B",
                      os.fsencode(root / _ENTRY), b""]
             and dep._file_digest(proc / "exe") == plan["restart_python_sha256"], "PRIOR_PYTHON")
    env = (proc / "environ").read_bytes().split(b"\0")
    need([v for v in env if v.startswith(b"PYTHONPATH=")] == [b"PYTHONPATH=" + path.encode()]
         and b"CRIPTA_R06_PG_ONLY=ENABLED" in env
         and b"CRIPTA_NATIVE_SOURCE_EXTERNAL=ENABLED" in env, "IMPORT_PATH")
    need(host._loaded(_UNIT, root, _ENTRY, commit=root.name) == identity, "PROCESS_CHANGED")
    return identity


def active_rows(plan: dict[str, Any], snapshot: dict[str, Any], *, now: float,
                owner: bool) -> dict[str, dict[str, Any]]:
    source = snapshot.get("source")
    if snapshot["source_count"] == 0:
        raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_UPSTREAM_PENDING")
    need(snapshot["source_count"] == 1 and isinstance(source, dict)
         and source["state"] == "ACTIVE"
         and source["producer_release_commit"] == plan["producer_commit"], "UPSTREAM")
    if not snapshot["source_owners"]:
        raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_UPSTREAM_PENDING")
    need(len(snapshot["source_owners"]) == 1, "UPSTREAM")
    if owner and not snapshot["owners"]:
        raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_OWNER_PENDING")
    need(len(snapshot["owners"]) == int(owner), "OWNER_COUNT")
    session = source["source_session_id"]
    rows = {r["strategy_id"]: r for r in snapshot["rows"] if r["source_session_id"] == session}
    need(set(rows) == _SCOPES, "CHECKPOINT_SET")
    for row in rows.values():
        need(row["consumer_release_commit"] == plan["source_commit"]
             and row["producer_release_commit"] == plan["producer_commit"]
             and 0 < row["bootstrap_publication_id"] <= row["last_publication_id"],
             "CHECKPOINT_SCOPE")
    if owner:
        need({c["external_symbol"] for c in snapshot["cursors"]} == _SYMBOLS
             and all(-2 <= now - stamp(c["accepted_at"]) < 90 for c in snapshot["cursors"]),
             "UPSTREAM_FRESHNESS")
    return rows


def sample(plan: dict[str, Any], snapshot: dict[str, Any], status: dict[str, Any],
           *, started: float, now: float) -> int:
    rows = active_rows(plan, snapshot, now=now, owner=True)
    at = stamp(status["updated_at"])
    sensor = status["sensor_status"]
    publication = sensor.get("publication_id")
    need(status.get("service") == _UNIT and status.get("source_commit") == plan["source_commit"]
         and status.get("observer_epoch_id") == snapshot["source"]["source_session_id"]
         and status.get("observer_ready") is True
         and status.get("state") == "R06_PG_NO_ORDER_SOURCE_ONLY"
         and status.get("trading_effect") == "NONE" and status.get("active_strategies") == 2
         and set(status.get("symbols", [])) == _SYMBOLS
         and sensor.get("native_pg_delivery_scope") == "R06_NO_ORDER_ENTRY_DECISION_ONLY"
         and type(publication) is int and at >= started and -2 <= now - at < 30
         and all(r["last_publication_id"] >= publication
                 and -2 <= now - stamp(r["checked_at"]) < 30 for r in rows.values()),
         "READY_PENDING")
    return publication


def bind_locked(raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
                source_check: Callable[[], None], state_root: Path, backup_root: Path,
                dependency: Path) -> str:
    plan = stage.parse_binding_request(raw)
    need(plan["component"] == "ENTRY_OBSERVER", "SCOPE")
    root = stage._COMPONENTS / "entry_observer/releases" / plan["source_commit"]
    source_check()
    prior = artifact(plan, root, dependency, git_bytes, reviewed_main)
    candidate = observer_dependency_binding(prior, root.name, dependency.name)
    key = dep.digest(raw)
    journal = state_root / ("dependency-bind-" + key + ".jsonl")
    backup = backup_root / ("dependency-bind-" + key)
    timing = ReleaseTiming()
    if journal.exists() or journal.is_symlink():
        host._protected(journal)
        events = [json.loads(line) for line in journal.read_bytes().splitlines()]
        need(events[0]["request_sha256"] == key
             and events[-1]["phase"] == "COMPONENT_RUNTIME_ACCEPTED", "RECONCILE_REQUIRED")
        need(stage._unit_file(_OWNER.unit_path) == candidate, "ACCEPTED_BINDING")
        identity = loaded(plan, root, dependency, candidate=True)
        status = stage._binding_status(_OWNER)
        row = run_probe(dependency, root, _DB)
        sample(plan, row, status, started=time.time()-30, now=time.time())
        prove_owner(row["owners"][0], identity["pid"])
        return "COMPONENT_ALREADY_ACCEPTED"
    need(stage._unit_file(_OWNER.unit_path) == prior, "PRIOR_BINDING")
    identity = loaded(plan, root, dependency, candidate=False)
    import_parity(root, dependency)
    socket_preflight()
    status = stage._binding_status(_OWNER)
    initial = run_probe(dependency, root, _DB)
    sample(plan, initial, status, started=time.time()-30, now=time.time())
    prove_owner(initial["owners"][0], identity["pid"])
    neighbors = {unit: host._neighbor_unit(unit) for unit in stage._next_monitor_neighbors(_OWNER)}
    neighbors["cripta-gateway-prearm@evidence.service"] = host._neighbor_unit(
        "cripta-gateway-prearm@evidence.service")
    backup.mkdir(mode=0o700)
    host._syncdir(backup_root)
    bindings = {"prior.service": prior, "candidate.service": candidate}
    proof = dep.canonical({"request_sha256": key, "reviewed_main": reviewed_main,
                           "source_commit": root.name, "manifest_sha256": plan["manifest_sha256"],
                           "dependency_digest": dependency.name, "prior_process": identity,
                           "initial": initial, "neighbors": neighbors, "timing": timing.receipt()})
    for name, data in {**bindings, "manifest.json": proof}.items():
        host._write(backup / name, data, 0, 0o600)
    host._syncdir(backup)
    host._verify_rollback_checkpoint(backup, proof, bindings)
    host._write(journal, dep.canonical({"phase": "ADMISSION", "request_sha256": key,
                "reviewed_main": reviewed_main, "manifest_sha256": dep.digest(proof)}) + b"\n",
                0, 0o600)
    host._syncdir(state_root)

    def record(phase: str, **details: Any) -> None:
        try:
            host._record(journal, phase, **details)
        except Exception:
            raise _JournalUnavailable("COMPONENT_JOURNAL_UNVERIFIED") from None

    def neighbor_check(previous: object) -> None:
        need({unit: host._neighbor_unit(unit) for unit in neighbors} == previous, "NEIGHBOR_DRIFT")

    def preflight() -> object:
        source_check()
        host._verify_rollback_checkpoint(backup, proof, bindings)
        need(artifact(plan, root, dependency, git_bytes, reviewed_main) == prior, "ARTIFACT_DRIFT")
        need(loaded(plan, root, dependency, candidate=False) == identity, "PRIOR_PROCESS_DRIFT")
        neighbor_check(neighbors)
        return neighbors

    before = initial
    stopped_snapshot: dict[str, Any] | None = None
    last = initial
    started = time.time()-30
    new = False
    stopped_done = False
    in_transition = False

    def check_loaded(unit: str, candidate_mode: bool) -> None:
        nonlocal new
        need(unit == _UNIT, "UNIT_SCOPE")
        loaded(plan, root, dependency, candidate=candidate_mode)
        new = candidate_mode

    def before_stop() -> None:
        nonlocal before, stopped_snapshot, stopped_done, in_transition
        neighbor_check(neighbors)
        actual = run_probe(dependency, root, _DB)
        before = retained_baseline(last, actual)
        # A candidate that failed before obtaining the advisory lock may be
        # rolled back, but a second owner or foreign owner is never stopped.
        fields = stage._binding_unit(_OWNER)
        need(len(before["owners"]) <= 1, "OWNER_COUNT")
        if before["owners"]:
            prove_owner(before["owners"][0], int(fields["MainPID"]))
        elif not in_transition:
            need(False, "PRIOR_OWNER_MISSING")
        record("OBSERVER_STOP_CHECKPOINT", snapshot=actual, pid=fields["MainPID"])
        stopped_snapshot = None
        stopped_done = False
        in_transition = True

    def stopped() -> None:
        nonlocal stopped_snapshot, stopped_done, last
        row = run_probe(dependency, root, _DB)
        need(row["owners"] == [], "STOP_OWNER_RETAINED")
        retained = retained_baseline(before, row)
        if stopped_done:
            need(stopped_snapshot is not None and row["rows"] == stopped_snapshot["rows"],
                 "STOPPED_CHECKPOINT_DRIFT")
        else:
            stopped_snapshot = row
            last = retained
            record("OBSERVER_STOPPED_CHECKPOINT", snapshot=row)
            stopped_done = True

    def scope_check() -> None:
        nonlocal last, started
        deadline = time.monotonic() + timing.startup_seconds
        if not in_transition:
            deadline = time.monotonic() + 1
        while True:
            status = stage._binding_status(_OWNER)
            row = run_probe(dependency, root, _DB)
            try:
                sample(plan, row, status, started=started, now=time.time())
                current = loaded(plan, root, dependency, candidate=new)
                prove_owner(row["owners"][0], current["pid"])
                preserve(last, row)
                last = row
                return
            except RuntimeError as exc:
                if str(exc) not in {
                    "COMPONENT_DEPENDENCY_OBSERVER_READY_PENDING",
                    "COMPONENT_DEPENDENCY_OBSERVER_OWNER_PENDING",
                    "COMPONENT_DEPENDENCY_OBSERVER_UPSTREAM_PENDING",
                    "COMPONENT_DEPENDENCY_OBSERVER_CHECKPOINT_SET",
                    "COMPONENT_DEPENDENCY_OBSERVER_UPSTREAM_FRESHNESS",
                } or time.monotonic() >= deadline:
                    raise
                time.sleep(timing.startup_poll_seconds)

    class ObserverDependencyBindings(FullUnitComponentBindings):
        def reconcile(self) -> bool:
            if not in_transition:
                # Failed pre-stop proof: no service command was issued.
                need(stage._unit_file(_OWNER.unit_path) == prior
                     and loaded(plan, root, dependency, candidate=False) == identity,
                     "PRESTOP_PROCESS_DRIFT")
                neighbor_check(neighbors)
                record("OBSERVER_PRESTOP_ABORT_PRIOR_UNCHANGED")
                return False
            return super().reconcile()

        def _await_started(self, unit, check):
            def same_pid():
                try:
                    check()
                except dep.DependencyClosureBlocked as exc:
                    if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                        "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                        raise
                    raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
            super()._await_started(unit, same_pid)

        def start_owned(self, *, candidate: bool) -> None:
            nonlocal started
            started = time.time()
            super().start_owned(candidate=candidate)

    actuator = ObserverDependencyBindings(
        component="ENTRY_OBSERVER", commit=root.name, prior_commit=root.name,
        old=prior, new=candidate, previous_running=True, preflight=preflight,
        loaded_check=check_loaded, signed_check=None, neighbor_check=neighbor_check,
        scope_check=scope_check, stopped_check=stopped, dependency_digest=dependency.name,
        before_stop_check=before_stop,
    )

    def accept() -> None:
        scope_check()
        first = last
        process = loaded(plan, root, dependency, candidate=True)
        start = previous = time.monotonic()
        samples = 0
        while time.monotonic() - start < timing.total_seconds:
            time.sleep(timing.sample_seconds)
            actuator.verify(candidate=True)
            neighbor_check(neighbors)
            need(loaded(plan, root, dependency, candidate=True) == process, "STABILITY_PROCESS")
            scope_check()
            now = time.monotonic()
            need(now - previous <= timing.max_sample_gap_seconds, "SAMPLE_GAP")
            previous = now
            samples += 1
            if now - start >= timing.stability_seconds:
                a = {r["strategy_id"]: r for r in first["rows"]
                     if r["source_session_id"] == first["source"]["source_session_id"]}
                b = active_rows(plan, last, now=time.time(), owner=True)
                need(all(b[k]["last_publication_id"] > a[k]["last_publication_id"]
                         for k in _SCOPES), "NO_PROGRESS")
                record("OBSERVER_DEPENDENCY_STABILITY_PROVEN", seconds=now-start, samples=samples,
                       process=process, snapshot=last, financial_readiness="NOT_CHECKED_HERE")
                return
        raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_STABILITY_TIMEOUT")

    def phase(phase_name: str) -> None:
        record(phase_name, **({"dependency_digest": dependency.name, "source_commit": root.name,
                              "neighbors_unchanged": True}
                             if phase_name == "COMPONENT_RUNTIME_ACCEPTED" else {}))

    return transition_component(actuator, record=phase, accept=accept,
                                exercise_rollback=False, scope_only=True)

def recovery_prior_receipt(
    plan: dict[str, Any], prior_raw: bytes, *, journal_raw: bytes, backup_raw: bytes,
    pinned: bytes, bound: bytes, reviewed_main: str, git_bytes: Callable[..., bytes],
) -> dict[str, Any]:
    """Re-attest the accepted dependency transition, not an old live PID."""
    previous = stage.parse_binding_request(prior_raw)
    key = dep.digest(prior_raw)
    need(previous["component"] == "ENTRY_OBSERVER"
         and previous["source_commit"] == plan["baseline_commit"]
         and previous["dependency_digest"] == plan["dependency_digest"]
         and previous["manifest_sha256"] == plan["prior_manifest_sha256"]
         and previous["prior_unit_sha256"] == dep.digest(pinned)
         and plan["prior_unit_sha256"] == dep.digest(bound)
         and key == plan["prior_binding_request_sha256"]
         and observer_dependency_binding(pinned, previous["source_commit"],
                                         previous["dependency_digest"]) == bound,
         "RECOVERY_PRIOR_REQUEST")
    need(0 < len(journal_raw) <= 16 * 1024 * 1024 and 0 < len(backup_raw) <= 4 * 1024 * 1024,
         "RECOVERY_PRIOR_RECEIPT_BOUNDS")
    events = [json.loads(line) for line in journal_raw.splitlines()]
    proof = json.loads(backup_raw)
    phases = [event["phase"] for event in events]
    need(bool(events) and phases[0] == "ADMISSION" and phases.count("ADMISSION") == 1
         and phases[-1] == "COMPONENT_RUNTIME_ACCEPTED"
         and phases.count("COMPONENT_RUNTIME_ACCEPTED") == 1
         and phases.count("OBSERVER_DEPENDENCY_STABILITY_PROVEN") == 1
         and not any(phase.startswith(("ROLLBACK_", "COMPONENT_FAILURE")) for phase in phases),
         "RECOVERY_PRIOR_TERMINAL_RECEIPT")
    accepted = events[-1]
    stable = events[phases.index("OBSERVER_DEPENDENCY_STABILITY_PROVEN")]
    need(events[0]["request_sha256"] == key
         and events[0]["manifest_sha256"] == dep.digest(backup_raw)
         and events[0]["reviewed_main"] == proof["reviewed_main"]
         and proof["request_sha256"] == key
         and proof["source_commit"] == previous["source_commit"]
         and proof["dependency_digest"] == previous["dependency_digest"]
         and proof["manifest_sha256"] == previous["manifest_sha256"]
         and accepted["source_commit"] == previous["source_commit"]
         and accepted["dependency_digest"] == previous["dependency_digest"]
         and accepted["neighbors_unchanged"] is True
         and type(stable["seconds"]) in (int, float) and stable["seconds"] >= 1800
         and type(stable["samples"]) is int and stable["samples"] > 0
         and stable["process"]["commit"] == previous["source_commit"]
         and int(stable["process"]["pid"]) > 0, "RECOVERY_PRIOR_ACCEPTANCE")
    git_bytes("merge-base", "--is-ancestor", proof["reviewed_main"], reviewed_main)
    need(host._reviewed_request_bytes(proof["reviewed_main"], dep.digest(prior_raw), git_bytes)
         == prior_raw,
         "RECOVERY_PRIOR_REVIEWED_REQUEST")
    return stable["snapshot"]


def stopped_recovery_manager(bound: bytes, *, exit_status: str = "42") -> dict[str, str]:
    from component_release_runtime import observer_recovery_manager_matches

    need(exit_status in ("42", "44"), "RECOVERY_PRIOR_EXIT_SCOPE")
    keys = ("Id", "LoadState", "ActiveState", "SubState", "MainPID", "ExecMainStatus",
            "ExecMainCode", "ExecMainPID", "InvocationID", "ExecMainStartTimestamp",
            "ExecMainExitTimestamp", "ExecMainStartTimestampMonotonic",
            "ExecMainExitTimestampMonotonic", "Job", "FragmentPath", "DropInPaths", "NeedDaemonReload",
            "WorkingDirectory", "ExecStart", "Restart", "RestartPreventExitStatus",
            "RestartUSec", "StartLimitIntervalUSec", "StartLimitBurst")
    args = ["show", _UNIT]
    for key in keys:
        args.extend(("-p", key))
    fields = dict(line.split("=", 1) for line in host._ctl(*args).splitlines() if "=" in line)
    need(set(fields) == set(keys) and fields["Id"] == _UNIT
         and fields["LoadState"] == "loaded" and fields["FragmentPath"] == str(_OWNER.unit_path)
         and fields["ActiveState"] == fields["SubState"] == "failed"
         and fields["MainPID"] == "0" and fields["ExecMainStatus"] == exit_status
         and fields["ExecMainCode"] == "1" and fields["Job"] in ("", "0")
         and fields["ExecMainPID"].isdigit() and int(fields["ExecMainPID"]) > 0
         and re.fullmatch(r"[a-f0-9]{32}", fields["InvocationID"]) is not None
         and fields["InvocationID"] != "0"*32
         and all(fields[key].isdigit() for key in ("ExecMainStartTimestampMonotonic",
                                                   "ExecMainExitTimestampMonotonic"))
         and 0 < int(fields["ExecMainStartTimestampMonotonic"]) <=
         int(fields["ExecMainExitTimestampMonotonic"])
         and observer_recovery_manager_matches(fields, bound)
         and stage._unit_file(_OWNER.unit_path) == bound, "RECOVERY_PRIOR_MANAGER")
    return fields


def _recovery_admission(
    raw: bytes, *, prepare_main: str, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, dependency: Path,
    already_adopted: bool = False, retained_bound: bytes | None = None,
) -> dict[str, Any]:
    """Read-only prior/target admission under the existing release lock.

    A retained cutover reconstructs the original binding from its sealed
    backup, not from the currently selected unit. Live admission is then
    performed by the versioned cutover reader, never by the adoption child.
    """
    plan = stage._successor_request(raw)
    need(plan["component"] == "ENTRY_OBSERVER"
         and plan.get("observer_successor_mode") is None
         and os.geteuid() == 0, "RECOVERY_SCOPE")
    source_check()
    git_bytes("merge-base", "--is-ancestor", prepare_main, reviewed_main)
    need(host._reviewed_request_bytes(prepare_main, dep.digest(raw), git_bytes) == raw,
         "RECOVERY_REQUEST_DRIFT")
    prior_main = plan["prior_binding_main"]
    git_bytes("merge-base", "--is-ancestor", prior_main, reviewed_main)
    prior_raw = host._reviewed_request_bytes(prior_main, plan["prior_binding_request_sha256"],
                                            git_bytes)
    previous = stage.parse_binding_request(prior_raw)
    key = plan["prior_binding_request_sha256"]
    need(dep.digest(prior_raw) == key, "RECOVERY_PRIOR_REQUEST")
    prior = stage._COMPONENTS / "entry_observer/releases" / plan["baseline_commit"]
    root = prior.parent / plan["source_commit"]
    pinned = artifact(previous, prior, dependency, git_bytes, reviewed_main)
    bound = stage._unit_file(_OWNER.unit_path) if retained_bound is None else retained_bound
    journal = state_root / ("dependency-bind-" + key + ".jsonl")
    backup = backup_root / ("dependency-bind-" + key)
    info = host._protected(journal)
    need(0 < info.st_size <= 16 * 1024 * 1024, "RECOVERY_PRIOR_JOURNAL_BOUNDS")
    host._protected(backup, directory=True)
    info = host._protected(backup / "manifest.json")
    need(0 < info.st_size <= 4 * 1024 * 1024, "RECOVERY_PRIOR_BACKUP_BOUNDS")
    journal_raw, backup_raw = journal.read_bytes(), (backup / "manifest.json").read_bytes()
    host._verify_rollback_checkpoint(
        backup, backup_raw, {"prior.service": pinned, "candidate.service": bound},
    )
    accepted = recovery_prior_receipt(
        plan, prior_raw, journal_raw=journal_raw, backup_raw=backup_raw,
        pinned=pinned, bound=bound, reviewed_main=reviewed_main, git_bytes=git_bytes,
    )
    manager, initial = None, None
    if retained_bound is None:
        manager = stopped_recovery_manager(bound, exit_status="44" if already_adopted else "42")
        initial = run_probe(dependency, prior, _DB)
        active_rows({**previous, "source_commit": root.name} if already_adopted else previous,
                    initial, now=time.time(), owner=False)
        if not already_adopted:
            preserve(accepted, initial)
        need(initial["owners"] == [], "RECOVERY_PRIOR_OWNER")
    else:
        need(already_adopted, "RECOVERY_RETAINED_ADMISSION_SCOPE")
    # The controller's fixed reviewed Observer adapter owns source planning
    # and exact archive rehearsal evidence. No second release controller.
    adapter = host._load_observer_adapter(reviewed_main, git_bytes, state_root)
    files, unit = adapter.plan_sealed_recovery_successor(
        baseline=prior.name, payload=root.name, dependency_digest=dependency.name,
        reviewed_main=prepare_main, prior_manifest_sha256=plan["prior_manifest_sha256"],
        prior_bound_unit_sha256=plan["prior_unit_sha256"],
        manifest=(prior / "COMPONENT_MANIFEST.json").read_bytes(),
        pinned_unit=pinned, bound_unit=bound, git_bytes=git_bytes,
    )
    proof_sha = adapter._successor_rehearsal({"payload": root.name}, reviewed_main, git_bytes)
    manifest = json.loads(files["COMPONENT_MANIFEST.json"])
    manifest["candidate_receipt_sha256"] = proof_sha
    manifest["prior_binding_request_sha256"] = key
    files["COMPONENT_MANIFEST.json"] = host._json(manifest) + b"\n"
    need(all(git_bytes("show", reviewed_main + ":" + name) == files[name]
             for name in adapter._RECOVERY_SOURCE_DELTA), "RECOVERY_REVIEWED_SOURCE_DRIFT")
    return dict(plan=plan, previous=previous, prior=prior, root=root, pinned=pinned,
                bound=bound, journal=journal, journal_raw=journal_raw, manager=manager,
                initial=initial, files=files, unit=unit, adapter=adapter)


def _verify_recovery_artifact(
    root: Path, files: dict[str, bytes], *, directory_mode: int = 0o550,
) -> None:
    need(directory_mode in (0o550, 0o750), "RECOVERY_ARTIFACT_MODE_SCOPE")
    gid = grp.getgrnam("cripta").gr_gid
    host._protected(root, directory=True)
    expected = {root / name for name in files}
    directories = {parent for path in expected for parent in path.parents
                   if parent != root and parent.is_relative_to(root)}
    need(set(root.rglob("*")) == expected | directories, "RECOVERY_ARTIFACT_SET")
    for path in (root, *directories):
        info = host._protected(path, directory=True)
        need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == directory_mode,
             "RECOVERY_ARTIFACT_DIRECTORY")
    for name, data in files.items():
        path = root / name
        info = host._protected(path)
        need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o440
             and path.read_bytes() == data, "RECOVERY_ARTIFACT_BYTES")


def _seal_recovery_artifact(root: Path, files: dict[str, bytes]) -> None:
    """Seal only the exact preverified artifact directories; never change file bytes."""
    _verify_recovery_artifact(root, files, directory_mode=0o750)
    directories = {p for name in files for p in (root / name).parents
                   if p.is_relative_to(root)}
    for path in sorted(directories, key=lambda p: (-len(p.parts), str(p))):
        info = host._protected(path, directory=True)
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            opened = os.fstat(fd)
            need((opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino)
                 and opened.st_uid == 0 and opened.st_gid == grp.getgrnam("cripta").gr_gid
                 and stat.S_IMODE(opened.st_mode) == 0o750, "RECOVERY_SEAL_IDENTITY")
            os.fchmod(fd, 0o550)
            os.fsync(fd)
        finally:
            os.close(fd)
    _verify_recovery_artifact(root, files)


_ACTOR_PROBE = r'''
import json,os,socket,sys
from pathlib import Path
import psycopg
def blocked(*args,**kwargs):
    raise RuntimeError("RECOVERY_ACTOR_PROBE_SIDE_EFFECT")
socket.socket.connect=blocked
socket.create_connection=blocked
psycopg.connect=blocked
psycopg.Connection.connect=blocked
root=Path(sys.argv[1])
assert root.resolve()==root and Path.cwd()==root
assert os.environ["CRIPTA_RELEASE_COMMIT"]==root.name
os.environ["CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT"]=str(root)
from operations.monitoring.r06_pg_only_entry import _runtime_actor_verified
assert _runtime_actor_verified()
print(json.dumps({"actor_identity":"PASS","source_commit":root.name}))
'''


def _recovery_actor_preflight(dependency: Path, root: Path) -> None:
    # Actual cripta UID, sealed Python, exact cwd/marker/permissions, no DB or
    # network. The real service invocation/cgroup remains a runtime gate.
    need(run_probe(dependency, root, _ACTOR_PROBE, isolated=True, args=(str(root),))
         == {"actor_identity": "PASS", "source_commit": root.name},
         "RECOVERY_ACTOR_CONTRACT")


def prepare_recovery_locked(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, dependency: Path,
) -> str:
    """Prepare only, without owner adoption, registration or service start."""
    admitted = _recovery_admission(
        raw, prepare_main=reviewed_main, reviewed_main=reviewed_main, git_bytes=git_bytes,
        source_check=source_check, state_root=state_root, backup_root=backup_root,
        dependency=dependency,
    )
    prior, root = admitted["prior"], admitted["root"]
    files, unit = admitted["files"], admitted["unit"]
    bound, journal, journal_raw = admitted["bound"], admitted["journal"], admitted["journal_raw"]
    manager, initial, previous = admitted["manager"], admitted["initial"], admitted["previous"]
    gid = grp.getgrnam("cripta").gr_gid
    for directory in (root.parent.parent, root.parent):
        host._protected(directory, directory=True)
    pending = root.with_name(".pending-" + root.name)
    need(not pending.exists() and not pending.is_symlink(), "RECOVERY_PENDING_STAGE_UNKNOWN")
    if not root.exists():
        host._dir(pending, gid)
        destinations = {pending / name: data for name, data in files.items()}
        directories = {parent for path in destinations for parent in path.parents
                       if parent != pending and parent.is_relative_to(pending)}
        for directory in sorted(directories, key=lambda p: len(p.parts)):
            host._dir(directory, gid)
        for path, data in destinations.items():
            host._write(path, data, gid)
        for directory in sorted(directories, key=lambda p: -len(p.parts)):
            host._syncdir(directory)
        host._syncdir(pending)
        _seal_recovery_artifact(pending, files)
        pending.rename(root)
        host._syncdir(root.parent)
    _verify_recovery_artifact(root, files)
    _recovery_actor_preflight(dependency, root)
    # Compare the exact new executable with the installed sealed ABI, not the
    # retired local interpreter. The import probe denies network and DB access.
    versions = {}
    for line in (root / _LOCK).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-z0-9-]+)==([0-9.]+) --hash=sha256:[a-f0-9]{64}", line)
        need(match is not None, "RECOVERY_LOCK_FORMAT")
        assert match is not None
        name, version = match.groups()
        need(name not in versions, "RECOVERY_LOCK_DUPLICATE")
        versions[name] = version
    need(len(versions) == 9, "RECOVERY_LOCK_CLOSURE")
    site = str(dependency / "usr/lib/python3.12/site-packages")
    probes = [
        run_probe(dependency, candidate, _IMPORT, isolated=True,
                  args=(str(candidate), site, json.dumps(versions, sort_keys=True)))
        for candidate in (prior, root)
    ]
    need(probes[0] == probes[1] and probes[1].get("versions") == versions
         and probes[1].get("python", [])[:2] == [3, 12]
         and type(probes[1].get("pq")) is int and probes[1]["pq"] > 0, "RECOVERY_IMPORT_ABI")
    source_check()
    need(stopped_recovery_manager(bound) == manager
         and journal.read_bytes() == journal_raw, "RECOVERY_PRIOR_DRIFT")
    current = run_probe(dependency, prior, _DB)
    active_rows(previous, current, now=time.time(), owner=False)
    need(current["rows"] == initial["rows"] and current["bridges"] == initial["bridges"]
         and current["registrations"] == initial["registrations"] and current["owners"] == [],
         "RECOVERY_STOPPED_CHECKPOINT_DRIFT")
    receipt = stage._successor_prepared_receipt(
        raw, manifest=files["COMPONENT_MANIFEST.json"], candidate_unit=unit, prior_pid=0,
    )
    path = state_root / ("successor-" + dep.digest(raw) + ".json")
    if not path.exists():
        host._write(path, receipt, 0, 0o600)
        host._syncdir(state_root)
    host._protected(path)
    need(path.read_bytes() == receipt, "RECOVERY_PREPARE_RECEIPT_DRIFT")
    host._notify_job_preparation(path, raw, receipt)
    return "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"

_RUNNING_SCHEMA = "ENTRY_OBSERVER_COMPONENT_SEALED_SUCCESSOR_V1"
_UNIT_SOURCE = "operations/systemd/cripta-universal-entry-observer.service"


def running_successor_files(
    plan: dict[str, Any], prior_manifest: bytes, prior_unit: bytes, *,
    dependency: Path, reviewed_main: str, git_bytes: Callable[..., bytes],
) -> tuple[dict[str, bytes], bytes]:
    """Derive a component-local artifact, not cursor adoption authority."""
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    need(plan["component"] == "ENTRY_OBSERVER" and plan.get("observer_successor_mode") == "RUNNING"
         and baseline != commit and dependency.name == plan["dependency_digest"],
         "RUNNING_SCOPE")
    git_bytes("merge-base", "--is-ancestor", baseline, commit)
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    meta = json.loads(prior_manifest)
    need(dep.digest(prior_manifest) == plan["prior_manifest_sha256"]
         and dep.digest(prior_unit) == plan["prior_unit_sha256"]
         and meta["component"] == "ENTRY_OBSERVER" and meta["source_commit"] == baseline
         and meta["schema"] in ("ENTRY_OBSERVER_COMPONENT_SUCCESSOR_V2",
                                "ENTRY_OBSERVER_COMPONENT_SEALED_RECOVERY_V1", _RUNNING_SCHEMA)
         and meta["migrations"] == "NONE", "RUNNING_PRIOR_MANIFEST")
    inventory = meta["source_sha256"]
    need(isinstance(inventory, dict) and 0 < len(inventory) <= 5000
         and {_ENTRY, _LOCK, _UNIT_SOURCE, "src/bybit_workbench/__init__.py"} <= set(inventory)
         and all(isinstance(p, str) and Path(p).as_posix() == p
                 and not Path(p).is_absolute() and ".." not in Path(p).parts
                 and ".venv" not in Path(p).parts
                 and isinstance(d, str) and re.fullmatch(r"[a-f0-9]{64}", d)
                 for p, d in inventory.items()), "RUNNING_SOURCE_INVENTORY")
    prior = host.archive_files(git_bytes(
        "archive", "--format=tar", baseline, "--", *sorted(inventory),
    ))
    need(set(prior) == set(inventory)
         and all(dep.digest(data) == inventory[p] for p, data in prior.items()),
         "RUNNING_PRIOR_GIT_BYTES")
    fixed = {p for p in inventory if not p.startswith("src/")}
    files = host.archive_files(git_bytes(
        "archive", "--format=tar", commit, "--", "src", *sorted(fixed),
    ))
    need({p for p in files if not p.startswith("src/")} == fixed
         and "src/bybit_workbench/__init__.py" in files
         and files[_LOCK] == prior[_LOCK]
         and dep.digest(files[_LOCK]) == meta["dependency_lock_sha256"],
         "RUNNING_SOURCE_CLOSURE")
    changed = sorted(p for p in set(prior) | set(files) if prior.get(p) != files.get(p))
    need(any(p not in (_LOCK, _UNIT_SOURCE) for p in changed), "RUNNING_NO_EXECUTABLE_DELTA")
    unit = observer_sealed_successor_binding(prior_unit, baseline, commit, dependency.name)
    manifest = {
        "schema": _RUNNING_SCHEMA, "component": "ENTRY_OBSERVER", "source_commit": commit,
        "previous_component_commit": baseline, "controller_commit": reviewed_main,
        "previous_manifest_sha256": dep.digest(prior_manifest),
        "rollback_unit_sha256": dep.digest(prior_unit), "unit_sha256": dep.digest(unit),
        "dependency_digest": dependency.name,
        "dependency_lock_sha256": meta["dependency_lock_sha256"],
        "producer_commit": meta["producer_commit"], "migrations": "NONE",
        "source_sha256": {p: dep.digest(data) for p, data in files.items()},
        "changed_sources": changed,
    }
    return {**files, "COMPONENT_MANIFEST.json": dep.canonical(manifest) + b"\n",
            "pinned_observer.service": unit, "INSTALLED_COMMIT": (commit + "\n").encode(),
            "COMPONENT_INSTALLED_COMMIT": (commit + "\n").encode()}, unit


def _running_successor_inputs(
    raw: bytes, *, prepare_main: str, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, dependency: Path,
) -> dict[str, Any]:
    """Re-attest terminal predecessor evidence, not its historical PID."""
    plan = stage._successor_request(raw)
    need(plan.get("observer_successor_mode") == "RUNNING"
         and plan["component"] == "ENTRY_OBSERVER", "RUNNING_SCOPE")
    git_bytes("merge-base", "--is-ancestor", prepare_main, reviewed_main)
    need(host._reviewed_request_bytes(prepare_main, dep.digest(raw), git_bytes) == raw,
         "RUNNING_REQUEST")
    main, key = plan["prior_binding_main"], plan["prior_binding_request_sha256"]
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    previous_raw = host._reviewed_request_bytes(main, key, git_bytes)
    need(dep.digest(previous_raw) == key, "RUNNING_PRIOR_REQUEST")
    old = stage._COMPONENTS / "entry_observer/releases" / plan["baseline_commit"]
    root = old.parent / plan["source_commit"]
    for path in (Path("/srv"), Path("/srv/cripta"), stage._COMPONENTS,
                 old.parent.parent, old.parent, old):
        host._protected(path, directory=True)
    manifest_path = old / "COMPONENT_MANIFEST.json"
    info = host._protected(manifest_path)
    need(0 < info.st_size <= 4 * 1024 * 1024, "RUNNING_MANIFEST_BOUNDS")
    manifest = manifest_path.read_bytes()
    meta = json.loads(manifest)
    need(dep.digest(manifest) == plan["prior_manifest_sha256"], "RUNNING_PRIOR_MANIFEST")
    selection = None
    prepared = None
    if json.loads(previous_raw).get("operation") == "ACTIVATE_SEALED_SUCCESSOR":
        selection, prepared = stage._selected_successor_preparation(
            previous_raw, reviewed_main=main, git_bytes=git_bytes,
        )
        previous = stage._successor_request(prepared)
        prefix = ("observer-successor-" if previous.get("observer_successor_mode") == "RUNNING"
                  else "observer-recovery-")
    else:
        previous = stage.parse_binding_request(previous_raw)
        prefix = "dependency-bind-"
    need(previous["component"] == "ENTRY_OBSERVER"
         and previous["source_commit"] == old.name
         and previous["dependency_digest"] == dependency.name, "RUNNING_PRIOR_SCOPE")
    journal, backup = state_root / (prefix + key + ".jsonl"), backup_root / (prefix + key)
    info = host._protected(journal)
    need(0 < info.st_size <= 16 * 1024 * 1024, "RUNNING_PRIOR_JOURNAL_BOUNDS")
    journal_raw = host._read_evidence(journal, 16 * 1024 * 1024, expected=info)
    events = [json.loads(line) for line in journal_raw.splitlines()]
    need(journal_raw.endswith(b"\n") and len(events) >= 2
         and events[0].get("phase") == "ADMISSION"
         and events[0].get("request_sha256") == key
         and events[0].get("reviewed_main") == main
         and events[-1].get("phase") == "COMPONENT_RUNTIME_ACCEPTED"
         and events[-1].get("source_commit") == old.name
         and events[-1].get("dependency_digest") == dependency.name
         and events[-1].get("neighbors_unchanged") is True
         and sum(e.get("phase") == "COMPONENT_RUNTIME_ACCEPTED" for e in events) == 1,
         "RUNNING_PRIOR_TERMINAL")
    host._protected(backup, directory=True)
    for name in ("manifest.json", "prior.service", "candidate.service"):
        host._protected(backup / name)
    proof = host._read_evidence(backup / "manifest.json")
    bindings = {name: host._read_evidence(backup / name)
                for name in ("prior.service", "candidate.service")}
    bound = bindings["candidate.service"]
    need(dep.digest(proof) == events[0].get("manifest_sha256")
         and dep.digest(bound) == plan["prior_unit_sha256"], "RUNNING_PRIOR_CHECKPOINT")
    if selection is None:
        pinned = artifact(previous, old, dependency, git_bytes, reviewed_main)
        recovery_prior_receipt(
            plan, previous_raw, journal_raw=journal_raw, backup_raw=proof, pinned=pinned,
            bound=bound, reviewed_main=reviewed_main, git_bytes=git_bytes,
        )

        def verify_artifact() -> None:
            need(artifact(previous, old, dependency, git_bytes, reviewed_main) == pinned,
                 "RUNNING_PRIOR_ARTIFACT")
    else:
        assert prepared is not None
        host._protected(backup / "preparation.json")
        receipt = host._read_evidence(backup / "preparation.json")
        bindings["preparation.json"] = receipt
        stage._verify_successor_prepared_receipt(
            selection, prepared, receipt, manifest=manifest, candidate_unit=bound,
            prior_pid=json.loads(receipt)["prior_pid"],
        )
        stable = [e for e in events if e.get("phase") in (
            "OBSERVER_RECOVERY_STABILITY_PROVEN", "OBSERVER_RUNNING_STABILITY_PROVEN",
        )]
        need(len(stable) == 1 and type(stable[0].get("seconds")) in (int, float)
             and stable[0]["seconds"] >= 1800 and type(stable[0].get("samples")) is int
             and stable[0]["samples"] > 0 and stable[0]["process"]["commit"] == old.name
             and stable[0]["process"]["pid"] > 0
             and meta.get("dependency_digest") == dependency.name
             and meta.get("unit_sha256") == dep.digest(bound), "RUNNING_PRIOR_STABILITY")
        sources = host.archive_files(git_bytes(
            "archive", "--format=tar", old.name, "--", *sorted(meta["source_sha256"]),
        ))
        need({p: dep.digest(v) for p, v in sources.items()} == meta["source_sha256"],
             "RUNNING_PRIOR_SOURCE")
        previous_files = {
            **sources, "COMPONENT_MANIFEST.json": manifest, "pinned_observer.service": bound,
            "INSTALLED_COMMIT": (old.name + "\n").encode(),
            "COMPONENT_INSTALLED_COMMIT": (old.name + "\n").encode(),
        }

        def verify_artifact() -> None:
            _verify_recovery_artifact(old, previous_files)

    def verify_prior() -> None:
        need(host._read_evidence(journal) == journal_raw, "RUNNING_PRIOR_JOURNAL_DRIFT")
        host._verify_rollback_checkpoint(backup, proof, bindings)
        verify_artifact()

    verify_prior()
    files, unit = running_successor_files(
        plan, manifest, bound, dependency=dependency, reviewed_main=prepare_main,
        git_bytes=git_bytes,
    )
    return dict(plan=plan, old=old, root=root, files=files, unit=unit, bound=bound,
                previous_manifest=manifest, producer_commit=meta["producer_commit"],
                verify_prior=verify_prior)


def _stage_running_artifact(root: Path, files: dict[str, bytes]) -> None:
    gid = grp.getgrnam("cripta").gr_gid
    for directory in (root.parent.parent, root.parent):
        host._protected(directory, directory=True)
    pending = root.with_name(".pending-" + root.name)
    need(not os.path.lexists(pending), "RUNNING_PENDING_STAGE_UNKNOWN")
    if not os.path.lexists(root):
        host._dir(pending, gid)
        destinations = {pending / name: data for name, data in files.items()}
        directories = {parent for path in destinations for parent in path.parents
                       if parent != pending and parent.is_relative_to(pending)}
        for directory in sorted(directories, key=lambda p: len(p.parts)):
            host._dir(directory, gid)
        for path, data in destinations.items():
            host._write(path, data, gid)
        for directory in sorted(directories, key=lambda p: -len(p.parts)):
            host._syncdir(directory)
        host._syncdir(pending)
        _seal_recovery_artifact(pending, files)
        pending.rename(root)
        host._syncdir(root.parent)
    _verify_recovery_artifact(root, files)


def _read_running_predecessor(
    package: dict[str, Any], dependency: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The existing physical preparation gate, also used for a fresh observation."""
    old = package["old"]
    plan = {"source_commit": old.name, "producer_commit": package["producer_commit"]}
    fields = stage._binding_unit(_OWNER)
    need(stage._unit_file(_OWNER.unit_path) == package["bound"]
         and fields["ActiveState"] == "active" and fields["SubState"] == "running"
         and not any(_UNIT in line.split() for line in
                     host._ctl("list-jobs", "--no-legend", "--plain").splitlines()),
         "RUNNING_PRIOR_UNIT")
    identity = loaded(plan, old, dependency, candidate=True,
                      expected_restarts=fields["NRestarts"])
    # The file is published after the checkpoint commit. Pin it before the
    # DB read so a newer publication cannot be compared to an older snapshot.
    status = stage._binding_status(_OWNER)
    snapshot = run_probe(dependency, old, _DB)
    sample(plan, snapshot, status,
           started=time.time()-30, now=time.time())
    prove_owner(snapshot["owners"][0], identity["pid"])
    need(stage._binding_unit(_OWNER) == fields, "RUNNING_PRIOR_PROCESS_DRIFT")
    return {**identity, "restarts": fields["NRestarts"]}, snapshot


def revalidate_running_predecessor(
    package: dict[str, Any], dependency: Path,
) -> dict[str, Any]:
    """Read-only repeat of the original predecessor gate for unchanged bytes."""
    identity, before = _read_running_predecessor(package, dependency)
    package["verify_prior"]()
    current, after = _read_running_predecessor(package, dependency)
    need(current == identity, "RUNNING_PRIOR_PROCESS_DRIFT")
    preserve(before, after)
    return current


def prepare_running_locked(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, dependency: Path,
) -> str:
    """Prepare a running-owner successor without stopping or writing any cursor."""
    need(os.geteuid() == 0, "RUNNING_ACTOR")
    source_check()
    package = _running_successor_inputs(
        raw, prepare_main=host._job_preparation_publication(raw, reviewed_main),
        reviewed_main=reviewed_main, git_bytes=git_bytes,
        state_root=state_root, backup_root=backup_root, dependency=dependency,
    )
    old, root = package["old"], package["root"]
    identity, before = _read_running_predecessor(package, dependency)
    _stage_running_artifact(root, package["files"])
    _recovery_actor_preflight(dependency, root)
    versions = {}
    for line in (root / _LOCK).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-z0-9-]+)==([0-9.]+) --hash=sha256:[a-f0-9]{64}", line)
        need(match is not None, "RUNNING_LOCK_FORMAT")
        assert match is not None
        name, version = match.groups()
        need(name not in versions, "RUNNING_LOCK_DUPLICATE")
        versions[name] = version
    need(len(versions) == 9, "RUNNING_LOCK_CLOSURE")
    site = str(dependency / "usr/lib/python3.12/site-packages")
    probes = [run_probe(dependency, location, program, isolated=True,
                        args=(str(location), site, json.dumps(versions, sort_keys=True)))
              for location, program in ((old, _IMPORT), (root, _RUNNING_IMPORT))]
    need(probes[0] == probes[1] and probes[1].get("versions") == versions
         and probes[1].get("python", [])[:2] == [3, 12]
         and type(probes[1].get("pq")) is int and probes[1]["pq"] > 0,
         "RUNNING_IMPORT_ABI")
    source_check()
    package["verify_prior"]()
    current, after = _read_running_predecessor(package, dependency)
    need(current == identity, "RUNNING_PRIOR_PROCESS_DRIFT")
    preserve(before, after)
    return stage._persist_successor_preparation(
        state_root, raw, manifest=package["files"]["COMPONENT_MANIFEST.json"],
        candidate_unit=package["unit"], prior_pid=identity["pid"],
    )



# Fixed child under the existing cripta actor. The controller verifies both
# receipt identities; the child cannot write the compatibility registry.
_DIRECTED_CHILD = r'''
import json,sys,psycopg
from operations.monitoring.r06_pg_only_entry import _bundles
from operations.monitoring.r06_entry_resume import (
    DirectedCursorTransfer, transfer_directed_cursors, reconcile_directed_cursors,
    _require_safe_existing_checkpoint_bridge,
)
mode,raw,rows=sys.argv[1:]
spec=DirectedCursorTransfer(**json.loads(raw))
spec.validate()
expected=json.loads(rows)
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    autocommit=True,options="-c statement_timeout=20000 -c lock_timeout=3000") as db:
    if mode=="PREFLIGHT":
        with db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            assert db.execute("SELECT current_user,session_user").fetchone()==("cripta","cripta")
            relation="strategy_entry.p90_r06_directed_cursor_transfers"
            privileges=db.execute(
                "SELECT has_table_privilege(current_user,%s,'SELECT'),"
                "has_table_privilege(current_user,%s,'INSERT'),"
                "has_table_privilege(current_user,%s,'UPDATE'),"
                "has_table_privilege(current_user,%s,'DELETE'),"
                "has_table_privilege(current_user,%s,'TRUNCATE')",(relation,)*5).fetchone()
            assert privileges==(True,True,False,False,False)
            _require_safe_existing_checkpoint_bridge(db)
    else:
        bundles=_bundles(db)
        if mode=="TRANSFER":
            def attest(value):
                assert value==spec
            transfer_directed_cursors(db,transfer=spec,expected=expected,bundles=bundles,
                                      verify_admission=attest)
        elif mode=="RECONCILE":
            reconcile_directed_cursors(db,transfer=spec,expected=expected,bundles=bundles)
        else:
            raise RuntimeError("R06_DIRECTED_TRANSFER_MODE")
print(json.dumps({"state":mode,"request_sha256":spec.request_sha256,
                  "direction":spec.direction},sort_keys=True))
'''

# Separate fixed child; no reinterpretation of generation fields.
_PREINITIAL_CHILD = r'''
import json,sys,psycopg
from operations.monitoring.r06_pg_only_entry import _bundles
from operations.monitoring.r06_entry_resume import (
    PreinitialCursorTransfer, transfer_preinitial_cursors, reconcile_preinitial_cursors,
    _require_safe_existing_checkpoint_bridge,
)
mode,raw,rows=sys.argv[1:]
spec=PreinitialCursorTransfer(**json.loads(raw))
spec.validate()
expected=json.loads(rows)
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    autocommit=True,options="-c statement_timeout=20000 -c lock_timeout=3000") as db:
    if mode=="PREFLIGHT":
        with db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            assert db.execute("SELECT current_user,session_user").fetchone()==("cripta","cripta")
            relation="strategy_entry.p90_r06_preinitial_cursor_transfers"
            privileges=db.execute(
                "SELECT has_table_privilege(current_user,%s,'SELECT'),"
                "has_table_privilege(current_user,%s,'INSERT'),"
                "has_table_privilege(current_user,%s,'UPDATE'),"
                "has_table_privilege(current_user,%s,'DELETE'),"
                "has_table_privilege(current_user,%s,'TRUNCATE')",(relation,)*5).fetchone()
            assert privileges==(True,True,False,False,False)
            _require_safe_existing_checkpoint_bridge(db)
    else:
        bundles=_bundles(db)
        if mode=="TRANSFER":
            def attest(value):
                assert value==spec
            transfer_preinitial_cursors(db,transfer=spec,expected=expected,bundles=bundles,
                                      verify_admission=attest)
        elif mode=="RECONCILE":
            reconcile_preinitial_cursors(db,transfer=spec,expected=expected,bundles=bundles)
        else:
            raise RuntimeError("R06_PREINITIAL_TRANSFER_MODE")
print(json.dumps({"state":mode,"request_sha256":spec.request_sha256,
                  "direction":spec.direction},sort_keys=True))
'''
# Independent source publication proof, read in the same transaction as cursors.
_RUNNING_DB = _DB.replace(
    '    print(json.dumps({"source":source,',
    '''    publications=docs("""SELECT to_jsonb(p) FROM (
        SELECT publication_id,source_session_id,producer_release_commit,as_of_second
        FROM analytics.market_publications WHERE source_session_id=%s
        AND producer_release_commit=%s AND publication_status='WATERMARKS_ONLY'
        ORDER BY publication_id DESC LIMIT 1) p""",
        (source["source_session_id"],source["producer_release_commit"])) if source else []
    print(json.dumps({"publication_head":publications[0] if publications else None,
        "source":source,''',
)
_START_FIELDS = (
    "Id", "ActiveState", "SubState", "MainPID", "NRestarts", "Job",
    "InvocationID", "ExecMainPID", "ExecMainCode", "ExecMainStatus",
    "ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic",
)


def _running_start_fields() -> dict[str, str]:
    args = ["show", _UNIT]
    for key in _START_FIELDS:
        args.extend(("-p", key))
    values = dict(line.split("=", 1) for line in host._ctl(*args).splitlines() if "=" in line)
    need(set(values) == set(_START_FIELDS) and values["Id"] == _UNIT, "RUNNING_START_FIELDS")
    return values


def known_running_start_failure(
    intent: dict[str, Any], fields: dict[str, str], *, now_us: int,
) -> bool:
    """Require a new terminal non-restarting invocation, not a lost reply."""
    numbers = ("ExecMainPID", "ExecMainStartTimestampMonotonic",
               "ExecMainExitTimestampMonotonic")
    if (set(fields) != set(_START_FIELDS) or fields["Id"] != _UNIT
            or fields["ActiveState"] != "failed" or fields["SubState"] != "failed"
            or fields["MainPID"] != "0" or fields["NRestarts"] != "0"
            or fields["Job"] not in ("", "0") or fields["ExecMainCode"] != "1"
            or fields["ExecMainStatus"] not in ("42", "44")
            or re.fullmatch(r"[a-f0-9]{32}", fields["InvocationID"]) is None
            or fields["InvocationID"] in ("0"*32, intent.get("invocation"))
            or not all(fields[key].isdigit() for key in numbers)
            or type(intent.get("started_us")) is not int):
        return False
    return (int(fields["ExecMainPID"]) > 0
            and 0 < intent["started_us"] <= int(fields["ExecMainStartTimestampMonotonic"])
            <= int(fields["ExecMainExitTimestampMonotonic"]) <= now_us)


class _RunningStartFailed(RuntimeError):
    def __init__(self, fields: dict[str, str], snapshot: dict[str, Any]):
        super().__init__("COMPONENT_DEPENDENCY_OBSERVER_RUNNING_START_FAILED")
        self.fields = fields
        self.snapshot = snapshot


def running_progress(initial: dict[str, Any], current: dict[str, Any], *, now: float) -> None:
    session = initial["source"]["source_session_id"]
    rows, active = keyed(initial["rows"]), keyed(current["rows"])
    need(current["source"]["source_session_id"] == session, "RUNNING_PROGRESS_EPOCH")
    if all(active[(session, s)]["last_publication_id"] >
           rows[(session, s)]["last_publication_id"] for s in _SCOPES):
        return
    before, after = initial.get("publication_head"), current.get("publication_head")
    need(isinstance(before, dict) and isinstance(after, dict)
         and before["source_session_id"] == after["source_session_id"] == session
         and before["producer_release_commit"] == after["producer_release_commit"]
         == initial["source"]["producer_release_commit"]
         and type(before["publication_id"]) is int and type(after["publication_id"]) is int
         and after["publication_id"] > before["publication_id"]
         and -2 <= now - stamp(after["as_of_second"]) < 5,
         "RUNNING_UPSTREAM_PROGRESS_UNVERIFIED")
    need(False, "RUNNING_NO_PROGRESS")


_RUNNING_STEPS = (
    "STOP_INTENT", "STOP_PROVEN", "CURSOR_INTENT", "CURSOR_PROVEN", "BINDING_INTENT",
    "BINDING_PROVEN", "RELOAD_INTENT", "RELOAD_PROVEN", "START_INTENT", "START_PROVEN",
)


def verify_running_handoff(before: dict[str, Any], after: dict[str, Any], *,
                           previous: str, target: str) -> None:
    """Only the two active cursor identities change; historical rows remain."""
    source = before["source"]
    session = source["source_session_id"]
    need(before["owners"] == after["owners"] == []
         and before["source_count"] == after["source_count"] == 1
         and before["source_owners"] == after["source_owners"]
         and len(before["source_owners"]) == 1
         and after["source"]["source_session_id"] == session
         and after["source"]["producer_release_commit"] == source["producer_release_commit"]
         and source["state"] == after["source"]["state"] == "ACTIVE"
         and before["registrations"] == after["registrations"]
         and before["bridges"] == after["bridges"]
         and before["transitions"] == after["transitions"], "RUNNING_HANDOFF_SCOPE")
    old, new = keyed(before["rows"]), keyed(after["rows"])
    active = {k for k in old if k[0] == session}
    need(old.keys() == new.keys() and active == {(session, s) for s in _SCOPES}
         and previous != target, "RUNNING_HANDOFF_CHECKPOINTS")
    for key, row in old.items():
        if key in active:
            need(row["consumer_release_commit"] == previous, "RUNNING_HANDOFF_PREVIOUS")
            expected = {**row, "consumer_release_commit": target}
        else:
            expected = row
        need(new[key] == expected, "RUNNING_HANDOFF_CURSOR_DRIFT")


def _continue_running_switch(
    rows: list[dict[str, Any]], *, prefix: str, previous: str, target: str,
    reference: dict[str, Any], prior_process: dict[str, Any], prior_unit: bytes, target_unit: bytes,
    guard: Callable[[], None], capture: Callable[[str], tuple[dict[str, Any], dict[str, Any]]],
    stopped: Callable[[], dict[str, Any]], stop: Callable[[], None],
    transfer: Callable[[dict[str, Any]], None],
    reconcile: Callable[[dict[str, Any]], None], disk: Callable[[], bytes],
    switch: Callable[[], None], reload_needed: Callable[[], bool], reload: Callable[[], None],
    manager: Callable[[], None], start: Callable[[], None], record: Callable[..., None],
    start_marker: Callable[[], dict[str, Any]] | None = None,
    failed_start: Callable[[dict[str, Any]], _RunningStartFailed | None] | None = None,
    stopped_prior: Callable[[], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Continue a durable prefix. Unknown STOP, cursor DML and START never replay."""
    rows = list(rows)
    phases = [row["phase"] for row in rows]
    expected = [prefix + phase for phase in _RUNNING_STEPS]
    need(phases == expected[:len(phases)], "RUNNING_JOURNAL_ORDER")

    def mark(phase: str, **details: Any) -> None:
        record(prefix + phase, **details)
        rows.append({"phase": prefix + phase, **details})

    guard()
    if not rows:
        if stopped_prior is None:
            identity, snapshot = capture(previous)
            need(identity == prior_process, "RUNNING_STOP_IDENTITY")
        else:
            identity, snapshot = prior_process, stopped_prior()
        need(disk() == prior_unit, "RUNNING_STOP_IDENTITY")
        manager()
        preserve(reference, snapshot)
        mark("STOP_INTENT", process=identity, snapshot=snapshot,
             already_stopped=stopped_prior is not None)
        guard()
        if stopped_prior is None:
            need(capture(previous)[0] == identity, "RUNNING_PRESTOP_PROCESS_DRIFT")
            stop()
    need(rows[0]["process"] == prior_process
         and rows[0].get("already_stopped", False) == (stopped_prior is not None),
         "RUNNING_STOP_RECEIPT")
    if len(rows) == 1:
        current = stopped_prior() if stopped_prior is not None else stopped()
        need(disk() == prior_unit, "RUNNING_STOP_BINDING")
        preserve(rows[0]["snapshot"], current)
        need(current["source"]["source_session_id"] ==
             rows[0]["snapshot"]["source"]["source_session_id"], "RUNNING_STOP_EPOCH")
        mark("STOP_PROVEN", snapshot=current)
    before = rows[1]["snapshot"]
    if len(rows) == 2:
        need(disk() == prior_unit, "RUNNING_CURSOR_PRIOR_BINDING")
        current = stopped()
        preserve(before, current)
        need(current["rows"] == before["rows"], "RUNNING_STOPPED_DRIFT")
        mark("CURSOR_INTENT", snapshot_sha256=dep.digest(dep.canonical(before)))
        guard()
        transfer(before)
    need(rows[2]["snapshot_sha256"] == dep.digest(dep.canonical(before)),
         "RUNNING_CURSOR_INTENT")
    if len(rows) == 3:
        need(disk() == prior_unit, "RUNNING_CURSOR_BINDING")
        stopped()
        reconcile(before)
        current = stopped()
        verify_running_handoff(before, current, previous=previous, target=target)
        mark("CURSOR_PROVEN", snapshot=current)
    adopted = rows[3]["snapshot"]
    verify_running_handoff(before, adopted, previous=previous, target=target)
    if len(rows) < 9:
        current = stopped()
        preserve(adopted, current)
        need(current["rows"] == adopted["rows"], "RUNNING_ADOPTED_CURSOR_DRIFT")
        reconcile(before)
        if len(rows) == 4:
            need(disk() == prior_unit, "RUNNING_PRIOR_BINDING")
            mark("BINDING_INTENT")
        if len(rows) == 5:
            if disk() != target_unit:
                need(disk() == prior_unit, "RUNNING_BINDING_UNKNOWN")
                guard()
                switch()
            need(disk() == target_unit, "RUNNING_BINDING_READBACK")
            mark("BINDING_PROVEN")
        need(disk() == target_unit, "RUNNING_SELECTED_BINDING")
        if len(rows) == 6:
            mark("RELOAD_INTENT")
        if len(rows) == 7:
            if reload_needed():
                guard()
                reload()
            manager()
            mark("RELOAD_PROVEN")
        manager()
        need(not reload_needed(), "RUNNING_MANAGER_DRIFT")
        mark("START_INTENT", marker=start_marker() if start_marker else {})
        guard()
        try:
            start()
        except (RuntimeError, OSError):
            if failed_start is not None:
                failure = failed_start(rows[8]["marker"])
                if failure is not None:
                    preserve(adopted, failure.snapshot)
                    raise failure
            raise
    guard()
    manager()
    need(disk() == target_unit and not reload_needed(), "RUNNING_START_BINDING")
    if len(rows) == 9 and failed_start is not None:
        failure = failed_start(rows[8]["marker"])
        if failure is not None:
            preserve(adopted, failure.snapshot)
            raise failure
    try:
        identity, snapshot = capture(target)
    except (RuntimeError, OSError):
        # The service can exit between systemd's initial successful START
        # readback and acquisition of the PostgreSQL decision-owner lock.
        if len(rows) == 9 and failed_start is not None:
            failure = failed_start(rows[8]["marker"])
            if failure is not None:
                preserve(adopted, failure.snapshot)
                raise failure
        raise
    need(identity["pid"] != rows[0]["process"]["pid"], "RUNNING_START_PID")
    preserve(adopted, snapshot)
    if len(rows) == 9:
        mark("START_PROVEN", process=identity, snapshot=snapshot)
    else:
        need(rows[9]["process"] == identity, "RUNNING_START_PROCESS_DRIFT")
        preserve(rows[9]["snapshot"], snapshot)
    return identity, snapshot


def _directed_specs(
    *, admit: Callable[..., dict[str, str]], key: str, old: str, target: str,
    manifests: dict[str, bytes], session: str, producer: str,
) -> dict[str, dict[str, str]]:
    """Require controller-supplied admission of both directions before STOP."""
    result = {}
    fields = {"previous_generation", "target_generation",
              "previous_receipt_sha256", "target_receipt_sha256"}
    for direction, previous, selected in (
        ("FORWARD", old, target), ("ROLLBACK", target, old),
    ):
        proof = admit(
            component="ENTRY_OBSERVER", request_sha256=key, direction=direction,
            previous=previous, target=selected,
            previous_manifest_sha256=dep.digest(manifests[previous]),
            target_manifest_sha256=dep.digest(manifests[selected]),
        )
        need(isinstance(proof, dict) and set(proof) == fields
             and all(isinstance(proof[k], str) and 0 < len(proof[k]) <= 128
                     and not any(c.isspace() or ord(c) < 32 for c in proof[k])
                     for k in fields)
             and all(re.fullmatch(r"[a-f0-9]{64}", proof[k]) for k in
                     ("previous_receipt_sha256", "target_receipt_sha256"))
             and proof["previous_generation"] != proof["target_generation"],
             "RUNNING_DIRECTED_ADMISSION")
        result[direction] = {
            **proof, "request_sha256": key, "direction": direction, "previous": previous,
            "target": selected, "session": session, "producer": producer,
        }
    forward, rollback = result["FORWARD"], result["ROLLBACK"]
    need(forward["target_generation"] == rollback["previous_generation"]
         and forward["target_receipt_sha256"] == rollback["previous_receipt_sha256"],
         "RUNNING_DIRECTED_ROLLBACK_LINEAGE")
    return result


def _preinitial_specs(
    *, admit: Callable[..., dict[str, str]], key: str, old: str, target: str,
    manifests: dict[str, bytes], session: str, producer: str,
) -> dict[str, dict[str, str]]:
    """Separate artifact-lineage admission; both directions fixed before STOP."""
    fields = {"previous_manifest_sha256", "target_manifest_sha256",
              "observation_sha256", "prepare_receipt_sha256"}
    result = {}
    for direction, previous, selected in (
        ("FORWARD", old, target), ("ROLLBACK", target, old),
    ):
        prior_digest, target_digest = (dep.digest(manifests[name])
                                       for name in (previous, selected))
        proof = admit(
            component="ENTRY_OBSERVER", request_sha256=key, direction=direction,
            previous=previous, target=selected, previous_manifest_sha256=prior_digest,
            target_manifest_sha256=target_digest,
        )
        need(isinstance(proof, dict) and set(proof) == fields
             and all(isinstance(proof[k], str) and re.fullmatch(r"[a-f0-9]{64}", proof[k])
                     for k in fields)
             and proof["previous_manifest_sha256"] == prior_digest
             and proof["target_manifest_sha256"] == target_digest
             and prior_digest != target_digest, "RUNNING_PREINITIAL_ADMISSION")
        result[direction] = {
            **proof, "request_sha256": key, "direction": direction, "previous": previous,
            "target": selected, "session": session, "producer": producer,
        }
    forward, rollback = result["FORWARD"], result["ROLLBACK"]
    need(all(forward[k] == rollback[k] for k in ("observation_sha256", "prepare_receipt_sha256")),
         "RUNNING_PREINITIAL_ROLLBACK_LINEAGE")
    return result


def activate_running_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, *,
    reviewed_main: str, git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, dependency: Path,
    admit: Callable[..., dict[str, str]], preinitial: bool = False,
) -> str:
    """Reuse the physical actuator with an explicitly selected typed handoff."""
    need(os.geteuid() == 0, "RUNNING_ACTOR")
    source_check()
    package = _running_successor_inputs(
        prepared, prepare_main=selection["prepare_commit"], reviewed_main=reviewed_main,
        git_bytes=git_bytes, state_root=state_root, backup_root=backup_root, dependency=dependency,
    )
    old, root, files = package["old"], package["root"], package["files"]
    bound, unit = package["bound"], package["unit"]
    _verify_recovery_artifact(root, files)
    key = dep.digest(raw)
    receipt_path = state_root / ("successor-" + dep.digest(prepared) + ".json")
    info = host._protected(receipt_path)
    need(0 < info.st_size <= 4096, "RUNNING_RECEIPT_BOUNDS")
    receipt = receipt_path.read_bytes()
    prepared_pid = json.loads(receipt)["prior_pid"]
    stage._verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=files["COMPONENT_MANIFEST.json"],
        candidate_unit=unit, prior_pid=prepared_pid,
    )
    pid, prior_ticks = prepared_pid, None
    if preinitial:
        # The receipt seals historical preparation. The actual predecessor is
        # bound by the separately protected, freshly verified observation.
        pid, prior_ticks = host._verified_preinitial_observer_process(
            selection, package["plan"], prepared_pid, reviewed_main=reviewed_main,
            git_bytes=git_bytes, state_root=state_root,
            boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        )
    journal = state_root / ("observer-successor-" + key + ".jsonl")
    backup = backup_root / ("observer-successor-" + key)
    bindings = {"prior.service": bound, "candidate.service": unit, "preparation.json": receipt}
    names = set(stage._next_monitor_neighbors(_OWNER)) | {"cripta-gateway-prearm@evidence.service"}
    timing = ReleaseTiming()
    boot = Path("/proc/sys/kernel/random/boot_id")
    manifests = {
        old.name: package["previous_manifest"], root.name: files["COMPONENT_MANIFEST.json"],
    }

    def neighbors() -> dict[str, Any]:
        return {name: host._neighbor_unit(name) for name in names}

    def idle() -> None:
        need(not any(_UNIT in line.split() for line in
                     host._ctl("list-jobs", "--no-legend", "--plain").splitlines()),
             "RUNNING_MANAGER_BUSY")

    def disk() -> bytes:
        return stage._unit_file(_OWNER.unit_path)

    def probe() -> dict[str, Any]:
        return run_probe(dependency, root, _RUNNING_DB)

    def observed_plan(commit: str) -> dict[str, Any]:
        return {"source_commit": commit, "producer_commit": package["producer_commit"]}

    def identity(commit: str) -> dict[str, Any]:
        fields = stage._binding_unit(_OWNER)
        location = root if commit == root.name else old
        result = loaded(observed_plan(commit), location, dependency, candidate=True,
                        expected_restarts=fields["NRestarts"])
        need(stage._binding_unit(_OWNER) == fields, "RUNNING_PROCESS_DRIFT")
        return result

    def capture(commit: str) -> tuple[dict[str, Any], dict[str, Any]]:
        idle()
        process = identity(commit)
        deadline = time.monotonic() + timing.startup_seconds
        while True:
            snapshot = probe()
            need(identity(commit) == process, "RUNNING_PROCESS_DRIFT")
            try:
                active_rows(observed_plan(commit), snapshot, now=time.time(), owner=True)
                prove_owner(snapshot["owners"][0], process["pid"])
                return process, snapshot
            except RuntimeError as exc:
                if str(exc) != "COMPONENT_DEPENDENCY_OBSERVER_OWNER_PENDING":
                    raise
                need(time.monotonic() < deadline, "RUNNING_OWNER_TIMEOUT")
                time.sleep(timing.startup_poll_seconds)

    def capture_ready_pair(commit: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        # Read the status watermark before capturing its DB checkpoint evidence.
        status = stage._binding_status(_OWNER)
        process, snapshot = capture(commit)
        return process, snapshot, status

    def healthy(commit: str, snapshot: dict[str, Any], status: dict[str, Any]) -> None:
        sample(observed_plan(commit), snapshot, status,
               started=time.time()-30, now=time.time())

    def specs(session: str) -> dict[str, dict[str, str]]:
        return (_preinitial_specs if preinitial else _directed_specs)(
            admit=admit, key=key, old=old.name, target=root.name, manifests=manifests,
            session=session, producer=package["producer_commit"],
        )

    def child(mode: str, spec: dict[str, str], snapshot: dict[str, Any]) -> None:
        expected = [r for r in snapshot["rows"] if r["source_session_id"] == spec["session"]]
        need(len(expected) == 2, "RUNNING_CHILD_SCOPE")
        result = run_probe(
            dependency, root, _PREINITIAL_CHILD if preinitial else _DIRECTED_CHILD, isolated=True,
            args=(mode, dep.canonical(spec).decode(), dep.canonical(expected).decode()),
        )
        need(result == {"state": mode, "request_sha256": key, "direction": spec["direction"]},
             "RUNNING_CHILD_RECEIPT")

    retry = os.path.lexists(journal) or os.path.lexists(backup)
    need(not retry or (os.path.lexists(journal) and os.path.lexists(backup)),
         "RUNNING_OUTCOME_RECONCILE_FIRST")
    if retry:
        info = host._protected(journal)
        need(0 < info.st_size <= 16 * 1024 * 1024, "RUNNING_JOURNAL_BOUNDS")
        data = journal.read_bytes()
        events = [json.loads(line) for line in data.splitlines()]
        host._protected(backup, directory=True)
        info = host._protected(backup / "manifest.json")
        need(0 < info.st_size <= 4 * 1024 * 1024, "RUNNING_BACKUP_BOUNDS")
        proof_raw = (backup / "manifest.json").read_bytes()
        proof = json.loads(proof_raw)
        need(data.endswith(b"\n") and bool(events)
             and events[0].get("phase") == "ADMISSION"
             and events[0].get("manifest_sha256") == dep.digest(proof_raw)
             and events[0].get("request_sha256") == proof["request_sha256"] == key
             and events[0].get("reviewed_main") == proof["reviewed_main"]
             and proof["receipt_sha256"] == dep.digest(receipt)
             and proof["prepared_sha256"] == dep.digest(prepared)
             and proof["prior_process"]["pid"] == pid
             and (prior_ticks is None or proof["prior_process"]["ticks"] == prior_ticks),
             "RUNNING_JOURNAL_IDENTITY")
        git_bytes("merge-base", "--is-ancestor", proof["reviewed_main"], reviewed_main)
        need(host._reviewed_request_bytes(proof["reviewed_main"], dep.digest(raw), git_bytes)
             == raw, "RUNNING_JOURNAL_SOURCE")
    else:
        need(disk() == bound, "RUNNING_PRIOR_BINDING")
        process, initial, status = capture_ready_pair(old.name)
        need(process["pid"] == pid and (prior_ticks is None or process["ticks"] == prior_ticks),
             "RUNNING_PREPARED_PID")
        healthy(old.name, initial, status)
        _recovery_actor_preflight(dependency, root)
        socket_preflight()
        directed = specs(initial["source"]["source_session_id"])
        child("PREFLIGHT", directed["FORWARD"], initial)
        proof = {"request_sha256": key, "reviewed_main": reviewed_main,
                 "receipt_sha256": dep.digest(receipt), "prepared_sha256": dep.digest(prepared),
                 "prior_process": process, "initial": initial, "neighbors": neighbors(),
                 "directed": directed, "boot_id": boot.read_text().strip(),
                 "boot_policy": host._ctl("show", _UNIT, "--value", "-p", "UnitFileState").strip(),
                 "rollback_reference": host._release_backup(
                     "ENTRY_OBSERVER", old.name,
                     prior_manifest_sha256=package["plan"]["prior_manifest_sha256"]),
                 "timing": timing.receipt()}
        proof_raw = dep.canonical(proof)
        backup.mkdir(mode=0o700)
        host._syncdir(backup_root)
        for name, data in {**bindings, "manifest.json": proof_raw}.items():
            host._write(backup / name, data, 0, 0o600)
        host._syncdir(backup)
        first = {"phase": "ADMISSION", "request_sha256": key, "reviewed_main": reviewed_main,
                 "manifest_sha256": dep.digest(proof_raw)}
        host._write(journal, dep.canonical(first) + b"\n", 0, 0o600)
        host._syncdir(state_root)
        events = [first]

    boot_policies = ("enabled", "enabled-runtime", "disabled", "static", "indirect")
    need(set(proof["neighbors"]) == names and proof["timing"] == timing.receipt()
         and proof["boot_policy"] in boot_policies, "RUNNING_BACKUP_SCOPE")
    session = proof["initial"]["source"]["source_session_id"]

    def record(phase: str, **details: Any) -> None:
        try:
            host._record(journal, phase, **details)
            events.append({"phase": phase, **details})
        except Exception:
            raise _JournalUnavailable("COMPONENT_JOURNAL_UNVERIFIED") from None

    def immutable() -> None:
        source_check()
        package["verify_prior"]()
        host._verify_rollback_checkpoint(backup, proof_raw, bindings)
        _verify_recovery_artifact(root, files)
        need(receipt_path.read_bytes() == receipt, "RUNNING_RECEIPT_DRIFT")

    def guard() -> None:
        immutable()
        need(specs(session) == proof["directed"], "RUNNING_DIRECTED_ADMISSION_DRIFT")
        need(boot.read_text().strip() == proof["boot_id"]
             and host._ctl("show", _UNIT, "--value", "-p", "UnitFileState").strip()
             == proof["boot_policy"] and neighbors() == proof["neighbors"],
             "RUNNING_NEIGHBOR_OR_BOOT_DRIFT")
        idle()

    def stopped() -> dict[str, Any]:
        guard()
        fields = stage._binding_unit(_OWNER)
        need(fields["MainPID"] == "0" and fields["ActiveState"] in ("inactive", "failed"),
             "RUNNING_STOP_OUTCOME_UNKNOWN")
        row = probe()
        need(row["owners"] == [] and row["source_count"] == 1
             and row["source"]["source_session_id"] == session, "RUNNING_STOP_OWNER_OR_EPOCH")
        return row

    def scope() -> None:
        selected = root.name if disk() == unit else old.name
        _, snapshot, status = capture_ready_pair(selected)
        healthy(selected, snapshot, status)

    class RunningBindings(FullUnitComponentBindings):
        def _await_started(self, unit, check):
            def same_pid():
                try:
                    check()
                except dep.DependencyClosureBlocked as exc:
                    if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                        "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                        raise
                    raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
            super()._await_started(unit, same_pid)

    io = RunningBindings(
        component="ENTRY_OBSERVER", commit=root.name, prior_commit=old.name,
        old=bound, new=unit, previous_running=True, dependency_digest=dependency.name,
        preflight=lambda: proof["neighbors"],
        loaded_check=lambda _, candidate: identity(root.name if candidate else old.name),
        signed_check=None, neighbor_check=lambda _: guard(), scope_check=scope,
        stopped_check=stopped, before_stop_check=guard, sealed_successor=True,
    )

    def start_marker() -> dict[str, Any]:
        fields = _running_start_fields()
        need(fields["MainPID"] == "0" and fields["ActiveState"] in ("inactive", "failed")
             and fields["Job"] in ("", "0"), "RUNNING_START_PRESTATE")
        return {"invocation": fields["InvocationID"], "started_us": time.monotonic_ns() // 1000}

    def failed_start(marker: dict[str, Any]) -> _RunningStartFailed | None:
        guard()
        fields = _running_start_fields()
        if not known_running_start_failure(marker, fields, now_us=time.monotonic_ns() // 1000):
            return None
        need(disk() == unit, "RUNNING_FAILED_START_BINDING")
        io._verify_observer_recovery_manager()
        snapshot = stopped()
        need(_running_start_fields() == fields, "RUNNING_FAILED_INVOCATION_DRIFT")
        active_rows(observed_plan(root.name), snapshot, now=time.time(), owner=False)
        return _RunningStartFailed(fields, snapshot)

    def direction(new: bool, rows: list[dict[str, Any]], reference: dict[str, Any],
                  process: dict[str, Any], *, start_failure: dict[str, Any] | None = None,
                  ) -> tuple[dict[str, Any], dict[str, Any]]:
        previous, target = (old.name, root.name) if new else (root.name, old.name)
        spec = proof["directed"]["FORWARD" if new else "ROLLBACK"]
        io._verify_stop_scope()

        def failed_prior() -> dict[str, Any]:
            assert start_failure is not None
            found = failed_start(start_failure["marker"])
            need(found is not None and found.fields == start_failure["fields"],
                 "RUNNING_FAILED_PRIOR_DRIFT")
            assert found is not None
            need(found.snapshot["rows"] == reference["rows"], "RUNNING_FAILED_PRIOR_CURSOR")
            return found.snapshot

        return _continue_running_switch(
            rows, prefix="RUNNING_" if new else "RUNNING_ROLLBACK_",
            previous=previous, target=target, reference=reference, prior_process=process,
            prior_unit=bound if new else unit, target_unit=unit if new else bound,
            guard=guard, capture=capture, stopped=stopped, stop=io.stop_owned,
            transfer=lambda before: child("TRANSFER", spec, before),
            reconcile=lambda before: child("RECONCILE", spec, before),
            disk=disk, switch=lambda: io.switch(to_candidate=new),
            reload_needed=lambda: stage._binding_unit(_OWNER)["NeedDaemonReload"] == "yes",
            reload=io.reload, manager=io._verify_observer_recovery_manager,
            start=lambda: io.start_owned(candidate=new), record=record,
            start_marker=start_marker, failed_start=failed_start if new else None,
            stopped_prior=failed_prior if start_failure is not None else None,
        )

    def stability(commit: str, process: dict[str, Any], initial: dict[str, Any]) -> dict[str, Any]:
        begin = previous = time.monotonic()
        deadline = begin + timing.total_seconds
        last = initial
        samples = 0
        while time.monotonic() < deadline:
            guard()
            current, row, status = capture_ready_pair(commit)
            need(current == process and current["restarts"] == "0", "RUNNING_STABILITY_PROCESS")
            try:
                healthy(commit, row, status)
            except RuntimeError as exc:
                if str(exc) != "COMPONENT_DEPENDENCY_OBSERVER_READY_PENDING":
                    raise
                need(samples == 0 and time.monotonic() - begin < timing.startup_seconds,
                     "RUNNING_READY_TIMEOUT")
                time.sleep(timing.sample_seconds)
                continue
            preserve(last, row)
            last = row
            now = time.monotonic()
            need(samples == 0 or now - previous <= timing.max_sample_gap_seconds,
                 "RUNNING_SAMPLE_GAP")
            if samples == 0:
                begin = now
            previous = now
            samples += 1
            if now-begin >= timing.stability_seconds:
                running_progress(initial, row, now=time.time())
                return {"seconds": now-begin, "samples": samples,
                        "process": process, "snapshot": row}
            time.sleep(timing.sample_seconds)
        raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_RUNNING_STABILITY_TIMEOUT")

    rows = events[1:]
    failed = [i for i, event in enumerate(rows) if event["phase"] == "RUNNING_FAILURE"]
    need(len(failed) <= 1, "RUNNING_JOURNAL_FAILURE")
    terminal = rows[-1]["phase"] if rows else ""
    start_failure = None
    if failed:
        cut = failed[0]
        failure = rows[cut]
        start_failure = failure.get("start_failure")
        forward = ["RUNNING_" + step for step in _RUNNING_STEPS]
        need([event["phase"] for event in rows[:cut]] ==
             (forward[:-1] if start_failure is not None else forward),
             "RUNNING_ROLLBACK_PREFIX")
        if start_failure is not None:
            need(start_failure["marker"] == rows[8]["marker"]
                 and known_running_start_failure(
                     start_failure["marker"], start_failure["fields"],
                     now_us=time.monotonic_ns() // 1000),
                 "RUNNING_FAILED_START_RECEIPT")
            preserve(rows[3]["snapshot"], failure["snapshot"])
        new, window = False, rows[cut+1:]
        reference, process = failure["snapshot"], failure["process"]
    else:
        new, window = True, rows
        reference, process = proof["initial"], proof["prior_process"]
    selected = root.name if new else old.name
    stable_phase = ("OBSERVER_RUNNING_STABILITY_PROVEN" if new
                    else "OBSERVER_ROLLBACK_STABILITY_PROVEN")
    terminal_phase = "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_ROLLBACK_VERIFIED"
    if terminal == terminal_phase:
        stable = window[-2]
        prefix = "RUNNING_" if new else "RUNNING_ROLLBACK_"
        need([r["phase"] for r in window[:-2]] == [prefix + s for s in _RUNNING_STEPS]
             and stable["phase"] == stable_phase and stable["seconds"] >= timing.stability_seconds
             and rows[-1]["source_commit"] == selected
             and rows[-1]["dependency_digest"] == dependency.name
             and rows[-1]["neighbors_unchanged"] is True, "RUNNING_TERMINAL_RECEIPT")
        immutable()
        current, row, status = capture_ready_pair(selected)
        healthy(selected, row, status)
        io._verify_observer_recovery_manager()
        need(current["pid"] > 0 and disk() == (unit if new else bound),
             "RUNNING_TERMINAL_IDENTITY")
        return "COMPONENT_ALREADY_ACCEPTED" if new else "COMPONENT_GENERATION_ROLLED_BACK"
    stable = window[-1] if window and window[-1]["phase"] == stable_phase else None
    if stable is not None:
        window = window[:-1]
    try:
        current, initial = direction(new, window, reference, process, start_failure=start_failure)
    except _RunningStartFailed as exc:
        # Candidate already stopped; reverse the verified cursor before restoring
        # the predecessor. Never repeat START or issue another STOP.
        need(new and stable is None, "RUNNING_FAILED_START_SCOPE")
        forward = events[1:]
        need([r["phase"] for r in forward] ==
             ["RUNNING_" + s for s in _RUNNING_STEPS[:-1]], "RUNNING_FAILED_START_PREFIX")
        marker = forward[-1]["marker"]
        need(known_running_start_failure(marker, exc.fields, now_us=time.monotonic_ns() // 1000),
             "RUNNING_FAILED_START_RECEIPT")
        checked = {"pid": int(exc.fields["ExecMainPID"]), "invocation": exc.fields["InvocationID"]}
        start_failure = {"marker": marker, "fields": exc.fields}
        record("RUNNING_FAILURE", process=checked, snapshot=exc.snapshot,
               reason=str(exc), start_failure=start_failure)
        restored, baseline = direction(
            False, [], exc.snapshot, checked, start_failure=start_failure,
        )
        record("OBSERVER_ROLLBACK_STABILITY_PROVEN", **stability(old.name, restored, baseline))
        guard()
        record("COMPONENT_ROLLBACK_VERIFIED", source_commit=old.name,
               dependency_digest=dependency.name, neighbors_unchanged=True)
        raise RuntimeError("COMPONENT_DEPLOY_FAILED_ROLLBACK_VERIFIED") from exc
    try:
        if stable is None:
            record(stable_phase, **stability(selected, current, initial))
        else:
            need(stable["process"] == current and stable["seconds"] >= timing.stability_seconds,
                 "RUNNING_STABILITY_RECEIPT")
            preserve(stable["snapshot"], initial)
            checked, observed, status = capture_ready_pair(selected)
            need(checked == current, "RUNNING_STABILITY_PROCESS")
            preserve(initial, observed)
            healthy(selected, observed, status)
        guard()
    except _JournalUnavailable:
        raise
    except RuntimeError as exc:
        # Only known no-progress with healthy source and exact owner is reversible.
        # Unknown commands, external read refusals and foreign owners stay fenced.
        if not new or stable is not None or str(exc) != (
            "COMPONENT_DEPENDENCY_OBSERVER_RUNNING_NO_PROGRESS"
        ):
            raise
        checked, snapshot = capture(root.name)
        need(checked == current, "RUNNING_ROLLBACK_PROCESS_DRIFT")
        preserve(initial, snapshot)
        record("RUNNING_FAILURE", process=checked, snapshot=snapshot, reason=str(exc))
        restored, baseline = direction(False, [], snapshot, checked)
        record("OBSERVER_ROLLBACK_STABILITY_PROVEN", **stability(old.name, restored, baseline))
        record("COMPONENT_ROLLBACK_VERIFIED", source_commit=old.name,
               dependency_digest=dependency.name, neighbors_unchanged=True)
        raise RuntimeError("COMPONENT_DEPLOY_FAILED_ROLLBACK_VERIFIED") from exc
    record(terminal_phase, source_commit=selected,
           dependency_digest=dependency.name, neighbors_unchanged=True)
    return "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_GENERATION_ROLLED_BACK"


_RECOVERABLE_PRIOR_REASONS = {
    "R06_PG_ONLY_BLOCKED:R06PublishedEntryBlocked:R06_DISPATCH_PIN_WAIT_EXPIRED",
    "R06_PG_ONLY_BLOCKED:R06PublishedEntryBlocked:R06_PUBLICATION_AGE_WAIT_EXPIRED",
    "R06_PG_ONLY_BLOCKED:R06PublishedEntryBlocked:R06_NEW_5M_BOOTSTRAP_TIMEOUT",
}


def recovery_stopped_reason(status: dict[str, Any], baseline: str) -> str:
    """Do not infer a known old RC42 reason from nearby log timestamps."""
    reason = status.get("reason")
    sensors = status.get("sensor_status")
    need(isinstance(reason, str) and reason in _RECOVERABLE_PRIOR_REASONS
         and status.get("source_commit") == baseline and status.get("state") == "BLOCKED"
         and status.get("observer_ready") is False and status.get("trading_effect") == "NONE"
         and status.get("observer_epoch_id") is None
         and status.get("fact_source_id") == "ms-bybit-mainnet-public-v1"
         and status.get("active_strategies") == 0
         and set(status.get("symbols", [])) == _SYMBOLS
         and isinstance(sensors, dict)
         and sensors.get("native_pg_delivery_scope") == "R06_BLOCKED_NO_ORDERS",
         "RECOVERY_TERMINAL_REASON_UNVERIFIED")
    assert isinstance(reason, str)
    need(0 <= time.time() - stamp(status["updated_at"]), "RECOVERY_STATUS_CLOCK")
    return reason


def verify_recovery_status_invocation(status: dict[str, Any], manager: dict[str, str]) -> None:
    """The status must belong to the actual last failed invocation."""
    try:
        start = datetime.strptime(manager["ExecMainStartTimestamp"],
                                  "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=UTC).timestamp()
        end = datetime.strptime(manager["ExecMainExitTimestamp"],
                                "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=UTC).timestamp()
    except (KeyError, ValueError) as exc:
        raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_RECOVERY_STATUS_CLOCK") from exc
    need(0 < start <= stamp(status["updated_at"]) < end + 1,
         "RECOVERY_STATUS_INVOCATION")


_MISSING_PREDECESSOR_FAILURE = (
    "COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC=1:"
    "BASELINE_COMPATIBILITY:P90RealSourceCompatibilityUnverified:NONE:"
    "P90_REAL_SOURCE_COMPATIBILITY_RELEASE_NOT_REGISTERED"
)


def recovery_retry_evidence(
    journal_raw: bytes, saved_raw: bytes, current_raw: bytes, audit_raw: bytes,
    *, raw: bytes, reviewed_main: str, git_bytes: Callable[..., bytes],
) -> dict[str, Any]:
    """Reconcile exactly one old pre-registration failure, never an unknown commit."""
    need(0 < len(journal_raw) <= 65536 and 0 < len(saved_raw) <= 4 * 1024 * 1024
         and 0 < len(audit_raw) <= 16 * 1024 * 1024, "RECOVERY_RETRY_BOUNDS")
    events = [json.loads(line) for line in journal_raw.splitlines()]
    need([r.get("phase") for r in events] == ["ADMISSION", "SUCCESSOR_ADOPTION_INTENT"],
         "RECOVERY_OUTCOME_RECONCILE_FIRST")
    admission, intent = events
    saved = json.loads(saved_raw)
    current = json.loads(current_raw)
    previous_main = saved["reviewed_main"]
    need(isinstance(previous_main, str) and re.fullmatch(r"[a-f0-9]{40}", previous_main)
         is not None and previous_main != reviewed_main
         and admission == {"phase": "ADMISSION", "request_sha256": dep.digest(raw),
                           "manifest_sha256": dep.digest(saved_raw),
                           "reviewed_main": previous_main}
         and saved["request_sha256"] == dep.digest(raw)
         and current == {**saved, "reviewed_main": reviewed_main}
         and intent == {"phase": "SUCCESSOR_ADOPTION_INTENT", "at": intent.get("at"),
                        "baseline_sha256": dep.digest(dep.canonical(saved["baseline"]))},
         "RECOVERY_RETRY_BASELINE_DRIFT")
    git_bytes("merge-base", "--is-ancestor", previous_main, reviewed_main)
    need(git_bytes("show", previous_main + ":" + stage._REQUEST) == raw
         and git_bytes("show", reviewed_main + ":" + stage._REQUEST) == raw,
         "RECOVERY_RETRY_REQUEST_DRIFT")
    for name in ("component_dependency_observer.py", "component_release_observer.py"):
        path = ":operations/infrastructure/" + name
        need(git_bytes("show", previous_main + path)
             != git_bytes("show", reviewed_main + path), "RECOVERY_RETRY_WITHOUT_REPAIR")
    at = datetime.fromisoformat(intent["at"])
    need(at.utcoffset() is not None, "RECOVERY_RETRY_TIME")
    audit = [json.loads(line) for line in audit_raw.splitlines()]
    later = [r for r in audit if datetime.fromisoformat(r["time"]) >= at]
    need(bool(later), "RECOVERY_RETRY_FAILURE_MISSING")
    failure = later[0]
    need(failure.get("status") == "BLOCKED_OR_FAILED"
         and failure.get("reason") == _MISSING_PREDECESSOR_FAILURE
         and 0 <= (datetime.fromisoformat(failure["time"]) - at).total_seconds() <= 120,
         "RECOVERY_RETRY_FAILURE_UNVERIFIED")
    return {"prior_journal_sha256": dep.digest(journal_raw),
            "manifest_sha256": dep.digest(saved_raw),
            "baseline_sha256": intent["baseline_sha256"],
            "failure_sha256": dep.digest(dep.canonical(failure)),
            "previous_main": previous_main, "reviewed_main": reviewed_main}


_ADOPTED_FAILURE_PHASES = (
    "ADMISSION", "SUCCESSOR_ADOPTION_INTENT", "RECOVERY_ADOPTION_RETRY_RECONCILED",
    "SUCCESSOR_ADOPTION_INTENT", "SUCCESSOR_ADOPTED", "COMPONENT_PREPARED",
    "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT", "DEPLOY_RELOAD_INTENT",
    "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
    "COMPONENT_FAILURE_CAUSE:COMPONENT_DEPENDENCY_OBSERVER_OWNER_PENDING",
    "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
    "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT",
    "COMPONENT_ROLLBACK_CAUSE:COMPONENT_TRANSITION_PRIOR_INACTIVE_STATE_DRIFT",
)


def _candidate_actor_failure(manager: dict[str, str], journal_raw: bytes,
                             events: list[dict[str, Any]], uid: str) -> dict[str, Any]:
    """Require the exact failed systemd invocation; stale status is insufficient."""
    need(0 < len(journal_raw) <= 1024 * 1024, "RECOVERY_CANDIDATE_LOG_BOUNDS")
    matches = []
    for line in journal_raw.splitlines():
        row = json.loads(line)
        message = row.get("MESSAGE")
        if (row.get("_SYSTEMD_UNIT") == _UNIT
                and row.get("_SYSTEMD_INVOCATION_ID") == manager["InvocationID"]
                and row.get("_PID") == manager["ExecMainPID"] and row.get("_UID") == uid
                and isinstance(message, str) and message.startswith("R06_WORKER_FAILURE ")):
            matches.append(row)
    need(len(matches) == 1, "RECOVERY_CANDIDATE_FAILURE_MISSING")
    row = matches[0]
    detail = json.loads(row["MESSAGE"].removeprefix("R06_WORKER_FAILURE "))
    need(detail.get("failure_stage") == "OWNER_IDENTITY"
         and detail.get("reason_code") == "R06_OLD_ENTRY_SERVICE_EXCLUSIVITY_NOT_PROVEN"
         and detail.get("exception_type") == "R06PublishedEntryBlocked"
         and detail.get("exit_status") == 44 and detail.get("financial_ready") is False
         and detail.get("rollback_proven") is False
         and detail.get("recovery_disposition") == "KNOWN_BLOCKED"
         and detail.get("failure_origin") == [
             {"file": "operations/monitoring/r06_pg_only_entry.py", "function": "run_pg_only",
              "line": 1066},
             {"file": "operations/monitoring/r06_pg_only_entry.py",
              "function": "_require_exclusive_systemd_owner", "line": 955},
         ], "RECOVERY_CANDIDATE_FAILURE_REASON")
    start = datetime.strptime(manager["ExecMainStartTimestamp"],
                              "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=UTC).timestamp()
    end = datetime.strptime(manager["ExecMainExitTimestamp"],
                            "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=UTC).timestamp()
    at = int(row["__REALTIME_TIMESTAMP"]) / 1_000_000
    intent = datetime.fromisoformat(events[9]["at"]).timestamp()
    failed = datetime.fromisoformat(events[11]["at"]).timestamp()
    need(intent - 1 <= start <= at < end + 1 and at <= failed
         and end < failed + 1 and manager["ExecMainStatus"] == "44",
         "RECOVERY_CANDIDATE_FAILURE_TIME")
    return {"invocation": manager["InvocationID"], "pid": manager["ExecMainPID"],
            "failure_sha256": dep.digest(dep.canonical(detail)), "journal_at": row["__REALTIME_TIMESTAMP"]}


def _read_candidate_actor_failure(manager: dict[str, str]) -> bytes:
    need(re.fullmatch(r"[a-f0-9]{32}", manager["InvocationID"]) is not None,
         "RECOVERY_CANDIDATE_INVOCATION")
    result = subprocess.run(
        ["/usr/bin/journalctl", "--no-pager", "-o", "json",
         "_SYSTEMD_INVOCATION_ID=" + manager["InvocationID"]],
        capture_output=True, timeout=8, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    need(result.returncode == 0 and len(result.stdout) <= 1024 * 1024,
         "RECOVERY_CANDIDATE_JOURNAL")
    return result.stdout


def recovery_adopted_evidence(
    journal_raw: bytes, saved_raw: bytes, adopted_raw: bytes, current_raw: bytes,
    audit_raw: bytes, candidate_log: bytes, *, raw: bytes, reviewed_main: str,
    git_bytes: Callable[..., bytes], uid: str,
) -> dict[str, Any]:
    """Only the exact stopped, already-adopted, failed-owner repair may continue.

    No unknown COMMIT, live owner, new checkpoint or different rollback is
    admitted. All original append-only evidence stays untouched.
    """
    need(0 < len(journal_raw) <= 65536 and 0 < len(saved_raw) <= 4 * 1024 * 1024
         and 0 < len(adopted_raw) <= 4 * 1024 * 1024
         and 0 < len(audit_raw) <= 16 * 1024 * 1024, "RECOVERY_ADOPTED_BOUNDS")
    lines = journal_raw.splitlines(keepends=True)
    events = [json.loads(line) for line in lines]
    need(tuple(r.get("phase") for r in events) == _ADOPTED_FAILURE_PHASES,
         "RECOVERY_ADOPTED_OUTCOME_RECONCILE_FIRST")
    saved, adopted, current = map(json.loads, (saved_raw, adopted_raw, current_raw))
    attempt_main = events[2]["reviewed_main"]
    old = recovery_retry_evidence(
        b"".join(lines[:2]), saved_raw,
        dep.canonical({**saved, "reviewed_main": attempt_main}), audit_raw,
        raw=raw, reviewed_main=attempt_main, git_bytes=git_bytes,
    )
    need(events[2] == {"phase": "RECOVERY_ADOPTION_RETRY_RECONCILED",
                       "at": events[2]["at"], **old}
         and events[3] == {"phase": "SUCCESSOR_ADOPTION_INTENT", "at": events[3]["at"],
                           "baseline_sha256": old["baseline_sha256"]}
         and events[4] == {"phase": "SUCCESSOR_ADOPTED", "at": events[4]["at"],
                           "adopted_sha256": dep.digest(adopted_raw)}
         and adopted_raw == dep.canonical(adopted), "RECOVERY_ADOPTED_RECEIPT_DRIFT")
    manager = current["manager"]
    need(current == {**saved, "reviewed_main": reviewed_main, "baseline": adopted,
                     "manager": manager}
         and manager["MainPID"] == "0" and manager["ActiveState"] == manager["SubState"] == "failed"
         and manager["ExecMainStatus"] == "44" and manager["Job"] in ("", "0")
         and manager["InvocationID"] != saved["manager"]["InvocationID"]
         and adopted["owner_count"] == adopted["observer_locks"] == 0
         and adopted["owner_pids"] == []
         and all(v == 0 for v in adopted["financial"].values()),
         "RECOVERY_ADOPTED_STATE_DRIFT")
    times = [datetime.fromisoformat(e["at"]) for e in events[1:]]
    need(all(t.utcoffset() is not None for t in times)
         and times == sorted(times) and reviewed_main != attempt_main,
         "RECOVERY_ADOPTED_ATTEMPT_TIME")
    git_bytes("merge-base", "--is-ancestor", attempt_main, reviewed_main)
    module = ":operations/infrastructure/component_dependency_observer.py"
    need(git_bytes("show", attempt_main + ":" + stage._REQUEST) == raw
         and git_bytes("show", reviewed_main + ":" + stage._REQUEST) == raw
         and git_bytes("show", attempt_main + module) != git_bytes("show", reviewed_main + module),
         "RECOVERY_ADOPTED_REPAIR_IDENTITY")
    audit = [json.loads(line) for line in audit_raw.splitlines()]
    terminal = times[-1]
    later = [row for row in audit if datetime.fromisoformat(row["time"]) >= terminal]
    need(bool(later) and later[0].get("status") == "BLOCKED_OR_FAILED"
         and later[0].get("reason") == "COMPONENT_ROLLBACK_NOT_VERIFIED"
         and 0 <= (datetime.fromisoformat(later[0]["time"]) - terminal).total_seconds() <= 120,
         "RECOVERY_ADOPTED_ROLLBACK_AUDIT")
    failure = _candidate_actor_failure(manager, candidate_log, events, uid)
    return {"prior_journal_sha256": dep.digest(journal_raw),
            "manifest_sha256": dep.digest(saved_raw), "adopted_sha256": dep.digest(adopted_raw),
            "rollback_audit_sha256": dep.digest(dep.canonical(later[0])),
            "previous_main": attempt_main, "reviewed_main": reviewed_main,
            "candidate_failure": failure}



_CUTOVER_FORWARD = (
    "RECOVERY_CUTOVER_ADMITTED", "RECOVERY_BINDING_INTENT", "RECOVERY_RELOAD_INTENT",
    "RECOVERY_START_INTENT", "RECOVERY_START_PROVEN", "OBSERVER_RECOVERY_STABILITY_PROVEN",
    "COMPONENT_RUNTIME_ACCEPTED",
)
_CUTOVER_ROLLBACK = (
    "RECOVERY_CUTOVER_FAILED", "RECOVERY_ROLLBACK_STOP_INTENT",
    "RECOVERY_ROLLBACK_STOP_PROVEN", "RECOVERY_ROLLBACK_BINDING_INTENT",
    "RECOVERY_ROLLBACK_RELOAD_INTENT", "RECOVERY_ROLLBACK_ADOPTION_RETAINED",
    "COMPONENT_ROLLBACK_VERIFIED",
)


def _retained_cutover_prefix(
    events: list[dict[str, Any]], *, proof_raw: bytes, adopted_raw: bytes,
    request_sha: str, prepared_sha: str, receipt_sha: str,
) -> list[dict[str, Any]]:
    """Only a durable, independently validated adoption can select this rail."""
    proof = json.loads(proof_raw)
    need(bool(events) and events[0].get("phase") == "ADMISSION"
         and events[0].get("retained_cutover_protocol") == 1
         and events[0].get("manifest_sha256") == dep.digest(proof_raw)
         and events[0].get("request_sha256") == proof["request_sha256"] == request_sha
         and events[0].get("reviewed_main") == proof["reviewed_main"]
         and proof["prepared_sha256"] == prepared_sha and proof["receipt_sha256"] == receipt_sha
         and dep.canonical(json.loads(adopted_raw)) == adopted_raw, "RETAINED_RECEIPT")
    need(len(events) >= 2 and events[1].get("phase") == "SUCCESSOR_ADOPTION_INTENT"
         and events[1].get("baseline_sha256") == dep.digest(dep.canonical(proof["baseline"])),
         "RETAINED_ADOPTION_INTENT")
    index = 2
    while (index < len(events)
           and events[index]["phase"] == "SUCCESSOR_ADOPTION_SERIALIZATION_RETRY"):
        need(index <= 4 and events[index].get("retry_number") == index - 1
             and re.fullmatch(
                 r"COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC=1:"
                 r"(?:TRANSACTION|OWNER_LOCK|FINANCIAL_GATE|CURSOR_COMPARE|EPOCH|"
                 r"BASELINE_COMPATIBILITY|REGISTER_BASELINE|REGISTER|BRIDGE|COMMIT):"
                 r"SerializationFailure:40001:NONE", str(events[index].get("reason")),
             ) is not None, "RETAINED_ADOPTION_RETRY")
        index += 1
    if index == len(events):
        return []  # adopted.json is durable; independently prove DB before recording receipt
    need(events[index]["phase"] == "SUCCESSOR_ADOPTED"
         and events[index].get("adopted_sha256") == dep.digest(adopted_raw),
         "RETAINED_ADOPTION_RECEIPT")
    return events[index+1:]


def _retained_cutover_route(rows: list[dict[str, Any]]) -> tuple[bool, list[dict[str, Any]]]:
    phases = [row["phase"] for row in rows]
    failures = [i for i, phase in enumerate(phases) if phase == _CUTOVER_ROLLBACK[0]]
    need(len(failures) <= 1, "RETAINED_WINDOW_FAILURE")
    cut = failures[0] if failures else len(rows)
    forward = phases[:cut]
    need(forward == list(_CUTOVER_FORWARD[:cut]), "RETAINED_WINDOW_ORDER")
    if not failures:
        return True, rows
    need(forward == list(_CUTOVER_FORWARD[:5])
         and rows[cut].get("process") == rows[4].get("process"),
         "RETAINED_ROLLBACK_PROCESS")
    rollback = phases[cut:]
    need(rollback == list(_CUTOVER_ROLLBACK[:len(rollback)]), "RETAINED_ROLLBACK_ORDER")
    return False, rows[cut:]


def _continue_retained_cutover(
    rows: list[dict[str, Any]], *, new: bool, prior: bytes, candidate: bytes,
    guard: Callable[[], None], disk: Callable[[], bytes],
    stopped: Callable[[], None], running: Callable[[], dict[str, Any]],
    stop: Callable[[], None], switch: Callable[[bool], None],
    reload_needed: Callable[[], bool], reload: Callable[[], None],
    manager: Callable[[], None], start: Callable[[], None], record: Callable[..., None],
) -> dict[str, Any] | None:
    """No adoption callback and no start of the predecessor exist on this rail."""
    phases = [row["phase"] for row in rows]
    if new:
        need(bool(rows) and phases == list(_CUTOVER_FORWARD[:len(phases)]),
             "RETAINED_WINDOW_ORDER")
        allowed = (prior,) if len(rows) == 1 else (
            (prior, candidate) if len(rows) == 2 else (candidate,)
        )
    else:
        need(bool(rows) and phases == list(_CUTOVER_ROLLBACK[:len(phases)]),
             "RETAINED_ROLLBACK_ORDER")
        allowed = (candidate,) if len(rows) <= 3 else (
            (prior, candidate) if len(rows) == 4 else (prior,)
        )
    guard()
    need(disk() in allowed, "RETAINED_BINDING_DRIFT")
    if new:
        if "RECOVERY_START_INTENT" not in phases:
            stopped()
            if "RECOVERY_BINDING_INTENT" not in phases:
                record("RECOVERY_BINDING_INTENT")
            stopped()
            if disk() != candidate:
                need("RECOVERY_RELOAD_INTENT" not in phases and disk() == prior,
                     "RETAINED_BINDING_DRIFT")
                switch(True)
            need(disk() == candidate, "RETAINED_BINDING_DRIFT")
            if "RECOVERY_RELOAD_INTENT" not in phases:
                record("RECOVERY_RELOAD_INTENT")
            stopped()
            if reload_needed():
                reload()
            stopped()
            manager()
            record("RECOVERY_START_INTENT")
            stopped()
            manager()
            start()
        guard()
        manager()
        identity = running()
        if "RECOVERY_START_PROVEN" in phases:
            need(rows[4].get("process") == identity, "RETAINED_START_PROCESS_DRIFT")
        else:
            record("RECOVERY_START_PROVEN", process=identity)
        return identity
    if "RECOVERY_ROLLBACK_STOP_INTENT" not in phases:
        need(running() == rows[0]["process"], "RETAINED_ROLLBACK_PROCESS")
        record("RECOVERY_ROLLBACK_STOP_INTENT")
        stop()
    stopped()  # unknown STOP is never issued again
    if "RECOVERY_ROLLBACK_STOP_PROVEN" not in phases:
        record("RECOVERY_ROLLBACK_STOP_PROVEN")
    if "RECOVERY_ROLLBACK_BINDING_INTENT" not in phases:
        record("RECOVERY_ROLLBACK_BINDING_INTENT")
    stopped()
    if disk() != prior:
        need("RECOVERY_ROLLBACK_RELOAD_INTENT" not in phases and disk() == candidate,
             "RETAINED_BINDING_DRIFT")
        switch(False)
    need(disk() == prior, "RETAINED_BINDING_DRIFT")
    if "RECOVERY_ROLLBACK_RELOAD_INTENT" not in phases:
        record("RECOVERY_ROLLBACK_RELOAD_INTENT")
    stopped()
    if reload_needed():
        need("RECOVERY_ROLLBACK_ADOPTION_RETAINED" not in phases, "RETAINED_TERMINAL_DRIFT")
        reload()
    stopped()
    manager()
    return None


def _retained_cutover_locked(
    *, raw: bytes, prepared: bytes, selection: dict[str, Any], reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None], state_root: Path,
    backup_root: Path, dependency: Path, journal: Path, backup: Path,
    admitted: dict[str, Any] | None = None,
) -> str:
    """Continue physical selection from the original, immutable adoption evidence."""
    def protected_bytes(path: Path, limit: int) -> bytes:
        info = host._protected(path)
        need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600
             and 0 < info.st_size <= limit, "RETAINED_CHECKPOINT_MODE")
        return path.read_bytes()

    host._protected(backup, directory=True)
    journal_raw = protected_bytes(journal, 8 * 1024 * 1024)
    need(journal_raw.endswith(b"\n"), "RETAINED_JOURNAL_INCOMPLETE")
    events = [json.loads(line) for line in journal_raw.splitlines()]
    need(all(isinstance(row, dict) for row in events), "RETAINED_JOURNAL")
    proof_raw = protected_bytes(backup / "manifest.json", 4 * 1024 * 1024)
    adopted_raw = protected_bytes(backup / "adopted.json", 4 * 1024 * 1024)
    proof, adopted = map(json.loads, (proof_raw, adopted_raw))
    receipt = protected_bytes(backup / "preparation.json", 4096)
    key = dep.digest(raw)
    rows = _retained_cutover_prefix(
        events, proof_raw=proof_raw, adopted_raw=adopted_raw, request_sha=key,
        prepared_sha=dep.digest(prepared), receipt_sha=dep.digest(receipt),
    )
    git_bytes("merge-base", "--is-ancestor", proof["reviewed_main"], reviewed_main)
    need(host._reviewed_request_bytes(proof["reviewed_main"], dep.digest(raw), git_bytes)
         == raw,
         "RETAINED_REQUEST_DRIFT")
    prior_unit = protected_bytes(backup / "prior.service", 16384)
    if admitted is None:
        admitted = _recovery_admission(
            prepared, prepare_main=selection["prepare_commit"], reviewed_main=reviewed_main,
            git_bytes=git_bytes, source_check=source_check, state_root=state_root,
            backup_root=backup_root, dependency=dependency, already_adopted=True,
            retained_bound=prior_unit,
        )
    previous, prior, root = admitted["previous"], admitted["prior"], admitted["root"]
    bound, unit, files, adapter = (
        admitted["bound"], admitted["unit"], admitted["files"], admitted["adapter"],
    )
    bindings = {"prior.service": bound, "candidate.service": unit, "preparation.json": receipt}
    need(bound == prior_unit, "RETAINED_PRIOR_BINDING")
    receipt_path = state_root / ("successor-" + dep.digest(prepared) + ".json")
    host._protected(receipt_path)
    need(receipt_path.read_bytes() == receipt, "RETAINED_PREPARATION_DRIFT")
    stage._verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=files["COMPONENT_MANIFEST.json"],
        candidate_unit=unit, prior_pid=0,
    )
    adapter._validate_successor_adoption(
        proof["baseline"], adopted, prior.name, root.name, technical_retained=True,
        registered_predecessor=prior.name not in {r[0] for r in proof["baseline"]["registrations"]},
    )
    need(adopted["owner_count"] == adopted["observer_locks"] == 0
         and adopted["owner_pids"] == [] and all(v == 0 for v in adopted["financial"].values()),
         "RETAINED_ADOPTED_OWNER")
    session, producer, state = adopted["source"]
    need(producer == previous["producer_commit"] and state == "ACTIVE", "RETAINED_SOURCE")
    plan = {**previous, "source_commit": root.name}
    expected_neighbors = set(stage._next_monitor_neighbors(_OWNER))
    expected_neighbors.add("cripta-gateway-prearm@evidence.service")
    need(set(proof["neighbors"]) == expected_neighbors, "RETAINED_NEIGHBOR_SCOPE")
    timing = ReleaseTiming()
    cutover_files: dict[str, bytes] = {}

    def record(phase: str, **details: Any) -> None:
        try:
            host._record(journal, phase, **details)
            events.append({"phase": phase, **details})
        except Exception:
            raise _JournalUnavailable("COMPONENT_JOURNAL_UNVERIFIED") from None

    def guard() -> None:
        source_check()
        host._verify_rollback_checkpoint(backup, proof_raw, {**bindings, **cutover_files})
        for name, data in {**bindings, **cutover_files}.items():
            need(protected_bytes(backup / name, 4 * 1024 * 1024) == data,
                 "RETAINED_CHECKPOINT_DRIFT")
        need(protected_bytes(backup / "adopted.json", 4 * 1024 * 1024) == adopted_raw
             and receipt_path.read_bytes() == receipt, "RETAINED_CHECKPOINT_DRIFT")
        _verify_recovery_artifact(root, files)
        need(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == proof["boot_id"]
             and host._ctl("show", _UNIT, "--value", "-p", "UnitFileState").strip()
                 == proof["boot_policy"]
             and {name: host._neighbor_unit(name) for name in expected_neighbors}
                 == proof["neighbors"], "RETAINED_NEIGHBOR_OR_BOOT_DRIFT")
        need(not any(_UNIT in line.split() for line in
                     host._ctl("list-jobs", "--no-legend", "--plain").splitlines()),
             "RETAINED_MANAGER_BUSY")
        fields = stage._binding_unit(_OWNER)
        need(fields["FragmentPath"] == str(_OWNER.unit_path)
             and stage._unit_file(_OWNER.unit_path) in (bound, unit), "RETAINED_UNIT_SCOPE")

    def read_adopted() -> dict[str, Any]:
        return adapter._db(
            root, session, include_bridges=True,
            probe=lambda location, program: run_probe(dependency, location, program),
        )

    def initial_stopped() -> dict[str, Any]:
        guard()
        need(stopped_recovery_manager(bound) == proof["manager"]
             and stage._binding_status(_OWNER) == proof["prior_status"],
             "RETAINED_PRIOR_INVOCATION")
        need(read_adopted() == adopted, "RETAINED_ADOPTED_DB_DRIFT")
        row = run_probe(dependency, root, _DB)
        current = active_rows(plan, row, now=time.time(), owner=False)
        need(sorted(current.values(), key=lambda r: r["strategy_id"]) == adopted["rows"],
             "RETAINED_ADOPTED_READBACK")
        return row

    new, window = _retained_cutover_route(rows)
    if not rows:
        first_sample = initial_stopped()
        # The file can outlive a crash before its digest is journaled. Verify
        # its exact stopped checkpoints against the independently read DB.
        path = backup / "cutover.json"
        if os.path.lexists(path):
            sample_raw = protected_bytes(path, 4 * 1024 * 1024)
            saved_sample = json.loads(sample_raw)
            need(saved_sample["owners"] == [] and saved_sample["rows"] == first_sample["rows"],
                 "RETAINED_CUTOVER_BASELINE")
            preserve(saved_sample, first_sample)
        else:
            sample_raw = dep.canonical(first_sample)
            host._write(path, sample_raw, 0, 0o600)
            host._syncdir(backup)
        if not any(row["phase"] == "SUCCESSOR_ADOPTED" for row in events):
            record("SUCCESSOR_ADOPTED", adopted_sha256=dep.digest(adopted_raw))
        record("RECOVERY_CUTOVER_ADMITTED", snapshot_sha256=dep.digest(sample_raw))
        rows = window = [events[-1]]
    sample_raw = protected_bytes(backup / "cutover.json", 4 * 1024 * 1024)
    need(rows[0].get("snapshot_sha256") == dep.digest(sample_raw), "RETAINED_CUTOVER_RECEIPT")
    cutover_files["cutover.json"] = sample_raw
    first_sample = json.loads(sample_raw)
    need(first_sample["owners"] == [] and first_sample["source"]["source_session_id"] == session
         and sorted(active_rows(plan, first_sample, now=time.time(), owner=False).values(),
                    key=lambda r: r["strategy_id"]) == adopted["rows"],
         "RETAINED_CUTOVER_BASELINE")
    last = first_sample
    if not new:
        failure = window[0]
        rollback_raw = protected_bytes(backup / "rollback.json", 4 * 1024 * 1024)
        need(failure.get("snapshot_sha256") == dep.digest(rollback_raw),
             "RETAINED_ROLLBACK_RECEIPT")
        cutover_files["rollback.json"] = rollback_raw
        last = json.loads(rollback_raw)
        preserve(first_sample, last)

    def read_live() -> dict[str, Any]:
        nonlocal last
        guard()
        identity = loaded(plan, root, dependency, candidate=True)
        row = run_probe(dependency, root, _DB)
        current = active_rows(plan, row, now=time.time(), owner=True)
        need(set(current) == _SCOPES, "RETAINED_OWNER_SCOPE")
        prove_owner(row["owners"][0], identity["pid"])
        preserve(last, row)
        last = row
        return identity

    def stopped() -> None:
        guard()
        fields = stage._binding_unit(_OWNER)
        need(fields["MainPID"] == "0" and fields["ActiveState"] in ("inactive", "failed"),
             "RETAINED_STOP_UNKNOWN")
        if new:
            raw = host._ctl("show", _UNIT, "-p", "InvocationID", "-p", "ExecMainPID")
            invocation = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
            need(invocation == {k: proof["manager"][k] for k in ("InvocationID", "ExecMainPID")},
                 "RETAINED_PRIOR_INVOCATION")
        row = run_probe(dependency, root, _DB)
        need(row["owners"] == [], "RETAINED_STOP_OWNER")
        if new:
            need(read_adopted() == adopted and row["rows"] == first_sample["rows"],
                 "RETAINED_ADOPTED_DB_DRIFT")
            preserve(first_sample, row)
        else:
            retained_baseline(last, row)

    def check_loaded(name: str, candidate: bool) -> None:
        need(name == _UNIT and candidate, "RETAINED_LOADED_SCOPE")
        try:
            loaded(plan, root, dependency, candidate=True)
        except dep.DependencyClosureBlocked as exc:
            if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                raise
            raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc

    io = FullUnitComponentBindings(
        component="ENTRY_OBSERVER", commit=root.name, prior_commit=prior.name,
        old=bound, new=unit, previous_running=False, preflight=guard, loaded_check=check_loaded,
        signed_check=None, neighbor_check=lambda _: guard(), scope_check=guard,
        dependency_digest=dependency.name, observer_recovery=True,
    )

    def manager() -> None:
        guard()
        io._verify_observer_recovery_manager()

    def start() -> None:
        stopped()
        io.start_owned(candidate=True)

    def stop() -> None:
        need(read_live() == window[0]["process"], "RETAINED_ROLLBACK_PROCESS")
        io.stop_owned()

    def running() -> dict[str, Any]:
        # The loaded process can precede its DB advisory owner. Wait only
        # on this same process; never restart on a pending observation.
        identity = loaded(plan, root, dependency, candidate=True)
        deadline = time.monotonic() + timing.startup_seconds
        while True:
            need(loaded(plan, root, dependency, candidate=True) == identity,
                 "RETAINED_START_PROCESS_DRIFT")
            try:
                need(read_live() == identity, "RETAINED_START_PROCESS_DRIFT")
                return identity
            except RuntimeError as exc:
                if str(exc) not in {
                    "COMPONENT_DEPENDENCY_OBSERVER_OWNER_PENDING",
                    "COMPONENT_DEPENDENCY_OBSERVER_UPSTREAM_PENDING",
                    "COMPONENT_DEPENDENCY_OBSERVER_UPSTREAM_FRESHNESS",
                } or time.monotonic() >= deadline:
                    raise
                time.sleep(timing.startup_poll_seconds)

    def continue_window() -> dict[str, Any] | None:
        io._verify_stop_scope()
        if new and not any(row["phase"] == "RECOVERY_START_INTENT" for row in window):
            stopped()
            _recovery_actor_preflight(dependency, root)
            socket_preflight()
        return _continue_retained_cutover(
            window, new=new, prior=bound, candidate=unit, guard=guard,
            disk=lambda: stage._unit_file(_OWNER.unit_path), stopped=stopped,
            running=running, stop=stop,
            switch=lambda candidate: io.switch(to_candidate=candidate),
            reload_needed=lambda: stage._binding_unit(_OWNER)["NeedDaemonReload"] == "yes",
            reload=io.reload, manager=manager, start=start, record=record,
        )

    if rows[-1]["phase"] == "COMPONENT_RUNTIME_ACCEPTED":
        # No restart of an accepted owner. Identity and fresh source-only
        # behavior are still independently checked, not inherited from CI.
        status = stage._binding_status(_OWNER)
        identity = read_live()
        manager()
        need(rows[-1].get("source_commit") == root.name
             and rows[-1].get("dependency_digest") == dependency.name
             and rows[4]["process"] == identity, "RETAINED_TERMINAL_IDENTITY")
        sample(plan, last, status, started=time.time()-30, now=time.time())
        return "COMPONENT_ALREADY_ACCEPTED"

    def rollback_finish() -> str:
        retained = [row for row in window if row["phase"] == "RECOVERY_ROLLBACK_ADOPTION_RETAINED"]
        if retained:
            need(retained[0].get("adopted_sha256") == dep.digest(adopted_raw),
                 "RETAINED_ROLLBACK_RECEIPT")
        else:
            record("RECOVERY_ROLLBACK_ADOPTION_RETAINED", adopted_sha256=dep.digest(adopted_raw))
        if window[-1]["phase"] == "COMPONENT_ROLLBACK_VERIFIED":
            need(window[-1].get("source_commit") == prior.name
                 and window[-1].get("dependency_digest") == dependency.name
                 and window[-1].get("old_writer_started") is False, "RETAINED_ROLLBACK_RECEIPT")
        else:
            record("COMPONENT_ROLLBACK_VERIFIED", source_commit=prior.name,
                   dependency_digest=dependency.name, old_writer_started=False)
        return "COMPONENT_GENERATION_ROLLED_BACK"

    if not new:
        continue_window()
        return rollback_finish()
    identity = continue_window()
    assert identity is not None
    try:
        # A durable stability receipt can survive a crash before terminal
        # acceptance. Recheck its process and current history before closing.
        suffix = [row for row in events if row["phase"] == "OBSERVER_RECOVERY_STABILITY_PROVEN"]
        if suffix:
            need(len(suffix) == 1 and suffix[0]["process"] == identity,
                 "RETAINED_STABILITY_RECEIPT")
            status = stage._binding_status(_OWNER)
            need(read_live() == identity, "RETAINED_STABILITY_PROCESS")
            preserve(suffix[0]["snapshot"], last)
            sample(plan, last, status,
                   started=time.time()-30, now=time.time())
        else:
            begin = prev = time.monotonic()
            started = time.time()
            samples = 0
            while time.monotonic() - begin < timing.total_seconds:
                time.sleep(timing.sample_seconds)
                manager()
                status = stage._binding_status(_OWNER)
                need(read_live() == identity, "RETAINED_STABILITY_PROCESS")
                try:
                    sample(plan, last, status,
                           started=started, now=time.time())
                except RuntimeError as exc:
                    if str(exc) not in {
                        "COMPONENT_DEPENDENCY_OBSERVER_READY_PENDING",
                        "COMPONENT_DEPENDENCY_OBSERVER_STATUS_STALE",
                    }:
                        raise
                    continue
                now = time.monotonic()
                need(now-prev <= timing.max_sample_gap_seconds, "SAMPLE_GAP")
                prev = now
                samples += 1
                if now-begin >= timing.stability_seconds:
                    before = keyed(first_sample["rows"])
                    current = active_rows(plan, last, now=time.time(), owner=True)
                    need(last["source"]["source_session_id"] == session
                         and all(current[k]["last_publication_id"] >
                                 before[(session, k)]["last_publication_id"] for k in _SCOPES),
                         "RECOVERY_NO_PROGRESS")
                    record("OBSERVER_RECOVERY_STABILITY_PROVEN", seconds=now-begin, samples=samples,
                           process=identity, snapshot=last, financial_readiness="NOT_CHECKED_HERE")
                    break
            else:
                raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_RECOVERY_STABILITY_TIMEOUT")
        need(read_live() == identity, "RETAINED_FINAL_PROCESS")
        record("COMPONENT_RUNTIME_ACCEPTED", source_commit=root.name,
               dependency_digest=dependency.name, neighbors_unchanged=True, trading_effect="NONE")
        return "COMPONENT_RUNTIME_ACCEPTED"
    except _JournalUnavailable:
        raise
    except Exception as exc:
        # A proved candidate, not an uncertain START, may be stopped.
        # Do not roll back a recorded stability proof or a foreign owner.
        if any(row["phase"] == "OBSERVER_RECOVERY_STABILITY_PROVEN" for row in events):
            raise
        need(read_live() == identity, "RETAINED_ROLLBACK_PROCESS")
        rollback_raw = dep.canonical(last)
        rollback_path = backup / "rollback.json"
        if os.path.lexists(rollback_path):
            need(protected_bytes(rollback_path, 4 * 1024 * 1024) == rollback_raw,
                 "RETAINED_ROLLBACK_CHECKPOINT_DRIFT")
        else:
            host._write(rollback_path, rollback_raw, 0, 0o600)
            host._syncdir(backup)
        cutover_files["rollback.json"] = rollback_raw
        record("RECOVERY_CUTOVER_FAILED", process=identity, reason=type(exc).__name__,
               snapshot_sha256=dep.digest(rollback_raw))
        new, window = False, [events[-1]]
        continue_window()
        rollback_finish()
        raise RuntimeError("COMPONENT_DEPLOY_FAILED_ROLLBACK_VERIFIED") from exc


def activate_recovery_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, *, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, dependency: Path,
) -> str:
    """Adopt both retained cursors once, then switch only the stopped Observer.

    The permanent controller holds the release lock. No repeat of a
    recorded adoption or uncertain service switch is reachable here.
    The stopped prior unit is rollback evidence, not a fallback writer.
    """
    plan = stage._successor_request(prepared)
    need(plan["component"] == "ENTRY_OBSERVER"
         and plan.get("observer_successor_mode") is None
         and os.geteuid() == 0, "RECOVERY_SCOPE")
    key = dep.digest(raw)
    journal = state_root / ("observer-recovery-" + key + ".jsonl")
    backup = backup_root / ("observer-recovery-" + key)
    source_check()
    retry = os.path.lexists(journal) or os.path.lexists(backup)
    need(not retry or (os.path.lexists(journal) and os.path.lexists(backup)),
         "RECOVERY_OUTCOME_RECONCILE_FIRST")
    if retry:
        host._protected(journal)
        need(0 < journal.stat().st_size <= 8 * 1024 * 1024, "RECOVERY_JOURNAL_BOUNDS")
        first = json.loads(journal.read_bytes().splitlines()[0])
        if first.get("retained_cutover_protocol") == 1:
            # Unknown adoption outcome without a durable receipt is fenced.
            need(os.path.lexists(backup / "adopted.json"), "RECOVERY_ADOPTION_OUTCOME_UNKNOWN")
            return _retained_cutover_locked(
                raw=raw, prepared=prepared, selection=selection, reviewed_main=reviewed_main,
                git_bytes=git_bytes, source_check=source_check, state_root=state_root,
                backup_root=backup_root, dependency=dependency, journal=journal, backup=backup,
            )
    resume = retry and os.path.lexists(backup / "adopted.json")
    admitted = _recovery_admission(
        prepared, prepare_main=selection["prepare_commit"], reviewed_main=reviewed_main,
        git_bytes=git_bytes, source_check=source_check, state_root=state_root,
        backup_root=backup_root, dependency=dependency, already_adopted=resume,
    )
    previous, prior, root = admitted["previous"], admitted["prior"], admitted["root"]
    bound, unit, files = admitted["bound"], admitted["unit"], admitted["files"]
    adapter, initial, manager = admitted["adapter"], admitted["initial"], admitted["manager"]
    _verify_recovery_artifact(root, files, directory_mode=0o750 if resume else 0o550)
    receipt_path = state_root / ("successor-" + dep.digest(prepared) + ".json")
    host._protected(receipt_path)
    receipt = receipt_path.read_bytes()
    stage._verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=files["COMPONENT_MANIFEST.json"],
        candidate_unit=unit, prior_pid=0,
    )
    old_status = stage._binding_status(_OWNER)
    reason = recovery_stopped_reason(old_status, prior.name)
    if not resume:
        verify_recovery_status_invocation(old_status, manager)
    session = initial["source"]["source_session_id"]
    producer = previous["producer_commit"]
    candidate_plan = {**previous, "source_commit": root.name}
    adoption_plan = {"schema_version": 4, "baseline": prior.name, "payload": root.name,
                     "source_session": session, "producer": producer}
    timing = ReleaseTiming()
    reference = host._release_backup("ENTRY_OBSERVER", prior.name,
                                      prior_manifest_sha256=plan["prior_manifest_sha256"])
    socket_preflight()

    def read_adoption_db() -> dict[str, Any]:
        return adapter._db(
            root, session, include_bridges=True,
            probe=lambda location, program: run_probe(dependency, location, program),
        )

    baseline = read_adoption_db()
    need(baseline["source"] == [session, producer, "ACTIVE"]
         and baseline["owner_count"] == baseline["observer_locks"] == 0
         and baseline["owner_pids"] == []
         and baseline["rows"] == sorted(
             active_rows(candidate_plan if resume else previous, initial,
                         now=time.time(), owner=False).values(),
             key=lambda r: r["strategy_id"],
         ), "RECOVERY_ADOPTION_BASELINE")
    # Existing guarded adoption child repeats the full financial gate in
    # SERIALIZABLE. Do not mistake this read-only check for its authorization.
    need(all(value == 0 for value in baseline["financial"].values()), "RECOVERY_FINANCIAL_GATE")
    registrations = {r[0]: r[1] for r in baseline["registrations"]}
    need(len(registrations) == len(baseline["registrations"])
         and (root.name in registrations) == resume, "RECOVERY_REGISTRATION_BASELINE")
    register_missing_prior = prior.name not in registrations
    if resume:
        need(not register_missing_prior and registrations[root.name] == adapter.retained.DIGEST
             and registrations[prior.name] == adapter.retained.DIGEST,
             "RECOVERY_ADOPTED_COHORT")
    if register_missing_prior:
        need(registrations.get(producer) == adapter.retained.DIGEST,
             "RECOVERY_PREDECESSOR_COHORT")
    adoption_plan["register_missing_prior"] = register_missing_prior
    neighbors = {name: host._neighbor_unit(name) for name in stage._next_monitor_neighbors(_OWNER)}
    neighbors["cripta-gateway-prearm@evidence.service"] = host._neighbor_unit(
        "cripta-gateway-prearm@evidence.service")

    def neighbor_check(expected: object) -> None:
        need({name: host._neighbor_unit(name) for name in neighbors} == expected, "NEIGHBOR_DRIFT")

    bindings = {"prior.service": bound, "candidate.service": unit}
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip() if not retry else ""
    proof = dep.canonical({"request_sha256": key, "prepared_sha256": dep.digest(prepared),
                           "reviewed_main": reviewed_main, "receipt_sha256": dep.digest(receipt),
                           "baseline": baseline, "neighbors": neighbors, "reason": reason,
                           "manager": manager, "rollback_reference": reference,
                           **({"boot_id": boot_id,
                               "boot_policy": host._ctl(
                                   "show", _UNIT, "--value", "-p", "UnitFileState",
                               ).strip(), "prior_status": old_status} if not retry else {})})
    if not retry:
        need(json.loads(proof)["boot_policy"] in (
            "enabled", "enabled-runtime", "disabled", "static", "indirect",
        ), "RECOVERY_BOOT_POLICY")
    retry_evidence = None
    adopted_evidence = None
    if resume:
        import pwd

        for path in (journal, backup / "manifest.json", backup / "adopted.json",
                     state_root / "audit.jsonl"):
            host._protected(path)
        host._protected(backup, directory=True)
        saved = (backup / "manifest.json").read_bytes()
        adopted_raw = (backup / "adopted.json").read_bytes()
        saved_proof = json.loads(saved)
        verify_recovery_status_invocation(old_status, saved_proof["manager"])
        adapter._validate_successor_adoption(
            saved_proof["baseline"], json.loads(adopted_raw), prior.name, root.name,
            technical_retained=True, registered_predecessor=True,
        )
        adopted_evidence = recovery_adopted_evidence(
            journal.read_bytes(), saved, adopted_raw, proof, (state_root / "audit.jsonl").read_bytes(),
            _read_candidate_actor_failure(manager), raw=raw, reviewed_main=reviewed_main,
            git_bytes=git_bytes, uid=str(pwd.getpwnam("cripta").pw_uid),
        )
        proof = saved
        host._verify_rollback_checkpoint(backup, proof, {**bindings, "preparation.json": receipt})
    elif retry:
        need(register_missing_prior and not os.path.lexists(backup / "adopted.json"),
             "RECOVERY_OUTCOME_RECONCILE_FIRST")
        host._protected(journal)
        host._protected(backup, directory=True)
        host._protected(backup / "manifest.json")
        audit_path = state_root / "audit.jsonl"
        host._protected(audit_path)
        saved = (backup / "manifest.json").read_bytes()
        retry_evidence = recovery_retry_evidence(
            journal.read_bytes(), saved, proof, audit_path.read_bytes(),
            raw=raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
        )
        proof = saved
        host._verify_rollback_checkpoint(backup, proof, {**bindings, "preparation.json": receipt})
    else:
        backup.mkdir(mode=0o700)
        host._syncdir(backup_root)
        for name, data in {**bindings, "manifest.json": proof, "preparation.json": receipt}.items():
            host._write(backup / name, data, 0, 0o600)
        host._syncdir(backup)
        host._verify_rollback_checkpoint(backup, proof, {**bindings, "preparation.json": receipt})
        host._write(journal, dep.canonical({"phase": "ADMISSION", "request_sha256": key,
                    "manifest_sha256": dep.digest(proof), "reviewed_main": reviewed_main,
                    "retained_cutover_protocol": 1}) + b"\n", 0, 0o600)
        host._syncdir(state_root)

    def record(phase: str, **details: Any) -> None:
        try:
            host._record(journal, phase, **details)
        except Exception:
            raise _JournalUnavailable("COMPONENT_JOURNAL_UNVERIFIED") from None

    def recheck(*, directory_mode: int = 0o550) -> None:
        source_check()
        if not retry:
            need(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == boot_id,
                 "RECOVERY_BOOT_DRIFT")
        actuator._verify_stop_scope()
        need(stopped_recovery_manager(bound, exit_status="44" if resume else "42") == manager
             and stage._binding_status(_OWNER) == old_status, "RECOVERY_PRIOR_DRIFT")
        host._verify_rollback_checkpoint(backup, proof, {**bindings, "preparation.json": receipt})
        _verify_recovery_artifact(root, files, directory_mode=directory_mode)
        need(receipt_path.read_bytes() == receipt, "RECOVERY_PREPARATION_DRIFT")
        neighbor_check(neighbors)
        need(read_adoption_db() == baseline, "RECOVERY_PREADOPTION_DRIFT")
        if resume:
            need((backup / "adopted.json").read_bytes() == dep.canonical(baseline),
                 "RECOVERY_ADOPTED_RECEIPT_DRIFT")

    # Construct the fixed actuator before adoption. Its stopped-owner and
    # stop-graph preflight must succeed BEFORE the first append-only write.
    adopted = baseline
    last = initial
    first_adopted = initial
    started = time.time()

    def preflight() -> object:
        source_check()
        _verify_recovery_artifact(root, files)
        host._verify_rollback_checkpoint(backup, proof, {**bindings, "preparation.json": receipt})
        need(stopped_recovery_manager(bound, exit_status="44" if resume else "42") == manager
             and read_adoption_db() == adopted, "RECOVERY_STOPPED_ADOPTION_DRIFT")
        neighbor_check(neighbors)
        return neighbors

    def check_loaded(name: str, candidate: bool) -> None:
        need(name == _UNIT and candidate, "RECOVERY_LOADED_SCOPE")
        loaded(candidate_plan, root, dependency, candidate=True)

    def scope_check() -> None:
        nonlocal last
        fields = stage._binding_unit(_OWNER)
        if stage._unit_file(_OWNER.unit_path) == bound:
            need(fields["MainPID"] == "0" and read_adoption_db() == adopted,
                 "RECOVERY_STOPPED_ADOPTION_DRIFT")
            return
        need(stage._unit_file(_OWNER.unit_path) == unit, "RECOVERY_CANDIDATE_UNIT")
        deadline = time.monotonic() + timing.startup_seconds
        while True:
            status = stage._binding_status(_OWNER)
            row = run_probe(dependency, root, _DB)
            try:
                sample(candidate_plan, row, status,
                       started=started, now=time.time())
                identity = loaded(candidate_plan, root, dependency, candidate=True)
                prove_owner(row["owners"][0], identity["pid"])
                preserve(last, row)
                last = row
                return
            except RuntimeError as exc:
                if str(exc) not in {
                    "COMPONENT_DEPENDENCY_OBSERVER_READY_PENDING",
                    "COMPONENT_DEPENDENCY_OBSERVER_OWNER_PENDING",
                    "COMPONENT_DEPENDENCY_OBSERVER_UPSTREAM_PENDING",
                    "COMPONENT_DEPENDENCY_OBSERVER_CHECKPOINT_SET",
                    "COMPONENT_DEPENDENCY_OBSERVER_UPSTREAM_FRESHNESS",
                } or time.monotonic() >= deadline:
                    raise
                time.sleep(timing.startup_poll_seconds)

    class RecoveryBindings(FullUnitComponentBindings):
        def _verify_service_state(self, name, state, *, candidate, initial=False):
            if not candidate and state["ActiveState"] == state["SubState"] == "failed":
                # The stopped prior owner was already failed on admission.
                # systemd may retain the candidate's exit result after restoring
                # the old unit; verify the exact old binding and no owner in
                # verify_rollback_scope, never start the old writer.
                need(name == _UNIT and state["MainPID"] == "0"
                     and stage._unit_file(_OWNER.unit_path) == bound, "RECOVERY_PRIOR_PID")
                return
            super()._verify_service_state(name, state, candidate=candidate, initial=initial)

        def _await_started(self, name, check):
            def same_pid():
                try:
                    check()
                except dep.DependencyClosureBlocked as exc:
                    if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                        "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                        raise
                    raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
            super()._await_started(name, same_pid)

        def stop_owned(self) -> None:
            # In rollback, never stop a foreign or ambiguous advisory owner.
            self._verify_stop_scope()
            row = run_probe(dependency, root, _DB)
            retained_baseline(last, row)
            need(len(row["owners"]) <= 1, "RECOVERY_OWNER_COUNT")
            if row["owners"]:
                identity = loaded(candidate_plan, root, dependency, candidate=True)
                prove_owner(row["owners"][0], identity["pid"])
            super().stop_owned()

        def start_owned(self, *, candidate: bool) -> None:
            nonlocal started
            if candidate:
                started = time.time()
            super().start_owned(candidate=candidate)

        def verify_rollback_scope(self) -> None:
            # Restore exact old stopped binding, retain committed append-only
            # adoption. Starting the old consumer against new cursors is forbidden.
            self.prove_stopped()
            row = run_probe(dependency, root, _DB)
            need(row["owners"] == [], "RECOVERY_ROLLBACK_OWNER")
            retained_baseline(last, row)
            record("RECOVERY_ROLLBACK_ADOPTION_RETAINED",
                   adopted_sha256=dep.digest(dep.canonical(adopted)))

    actuator = RecoveryBindings(
        component="ENTRY_OBSERVER", commit=root.name, prior_commit=prior.name,
        old=bound, new=unit, previous_running=False, preflight=preflight,
        loaded_check=check_loaded, signed_check=None, neighbor_check=neighbor_check,
        scope_check=scope_check, dependency_digest=dependency.name, observer_recovery=True,
    )

    if resume:
        assert adopted_evidence is not None
        recheck(directory_mode=0o750)
        record("RECOVERY_RETAINED_ADOPTION_RECONCILED", **adopted_evidence)
        record("RECOVERY_DIRECTORY_SEAL_INTENT", source_commit=root.name,
               manifest_sha256=dep.digest(files["COMPONENT_MANIFEST.json"]))
        _seal_recovery_artifact(root, files)
        record("RECOVERY_DIRECTORY_SEALED", source_commit=root.name, directory_mode="0550")
    _recovery_actor_preflight(dependency, root)
    recheck()
    actuator.before()
    if resume:
        # The immutable adoption receipt and exact current DB snapshot have
        # already been reconciled. This branch has no DB-writing child call.
        record("RECOVERY_ADOPTION_REUSED", adopted_sha256=dep.digest(dep.canonical(adopted)))
    else:
        if retry_evidence is not None:
            record("RECOVERY_ADOPTION_RETRY_RECONCILED", **retry_evidence)
        # Journal intent precedes the existing guarded atomic registration.
        record("SUCCESSOR_ADOPTION_INTENT", baseline_sha256=dep.digest(dep.canonical(baseline)))
        try:
            adapter._adopt_successor_with_retry(
                root, adoption_plan, baseline, dependency=dependency, recheck=recheck,
                record_retry=lambda number, why: record(
                    "SUCCESSOR_ADOPTION_SERIALIZATION_RETRY", retry_number=number, reason=why,
                ),
            )
        except RuntimeError as exc:
            if str(exc).startswith("COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC="):
                record("SUCCESSOR_ADOPTION_FAILED", reason=str(exc))
            raise
        adopted = read_adoption_db()
        adapter._validate_successor_adoption(
            baseline, adopted, prior.name, root.name, technical_retained=True,
            registered_predecessor=register_missing_prior,
        )
        host._write(backup / "adopted.json", dep.canonical(adopted), 0, 0o600)
        host._syncdir(backup)
        record("SUCCESSOR_ADOPTED", adopted_sha256=dep.digest(dep.canonical(adopted)))
    if not retry:
        return _retained_cutover_locked(
            raw=raw, prepared=prepared, selection=selection, reviewed_main=reviewed_main,
            git_bytes=git_bytes, source_check=source_check, state_root=state_root,
            backup_root=backup_root, dependency=dependency, journal=journal, backup=backup,
            admitted=admitted,
        )
    last = run_probe(dependency, root, _DB)
    current = active_rows(candidate_plan, last, now=time.time(), owner=False)
    need(list(sorted(current.values(), key=lambda r: r["strategy_id"])) == adopted["rows"],
         "RECOVERY_ADOPTED_READBACK")
    first_adopted = last

    def accept() -> None:
        scope_check()
        identity = loaded(candidate_plan, root, dependency, candidate=True)
        start = prev = time.monotonic()
        samples = 0
        while time.monotonic() - start < timing.total_seconds:
            time.sleep(timing.sample_seconds)
            actuator.verify(candidate=True)
            neighbor_check(neighbors)
            need(loaded(candidate_plan, root, dependency, candidate=True) == identity,
                 "RECOVERY_STABILITY_PROCESS")
            scope_check()
            now = time.monotonic()
            need(now - prev <= timing.max_sample_gap_seconds, "SAMPLE_GAP")
            prev = now
            samples += 1
            if now - start >= timing.stability_seconds:
                before = keyed(first_adopted["rows"])
                current_rows = active_rows(candidate_plan, last, now=time.time(), owner=True)
                need(last["source"]["source_session_id"] == session
                     and all(current_rows[k]["last_publication_id"] >
                             before[(session, k)]["last_publication_id"] for k in _SCOPES),
                     "RECOVERY_NO_PROGRESS")
                record("OBSERVER_RECOVERY_STABILITY_PROVEN", seconds=now-start, samples=samples,
                       process=identity, snapshot=last, financial_readiness="NOT_CHECKED_HERE")
                return
        raise RuntimeError("COMPONENT_DEPENDENCY_OBSERVER_RECOVERY_STABILITY_TIMEOUT")

    def phase(name: str) -> None:
        record(name, **({"source_commit": root.name, "dependency_digest": dependency.name,
                         "neighbors_unchanged": True, "trading_effect": "NONE"}
                        if name == "COMPONENT_RUNTIME_ACCEPTED" else {}))

    return transition_component(actuator, record=phase, accept=accept,
                                exercise_rollback=False, scope_only=True)

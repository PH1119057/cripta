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
from datetime import datetime
from pathlib import Path
from typing import Any

import component_dependency_closure as dep
import component_dependency_prepare as stage
import component_release_host as host
from component_release_runtime import (
    FullUnitComponentBindings,
    _JournalUnavailable,
    observer_dependency_binding,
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
        row = run_probe(dependency, root, _DB)
        sample(plan, row, stage._binding_status(_OWNER), started=time.time()-30, now=time.time())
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

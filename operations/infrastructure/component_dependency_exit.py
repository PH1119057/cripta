"""Exit-only adapter to the existing locked dependency binder (#849).

No CLI, new privilege, registry write, financial operation or trading-code
change. Preserve the installed source artifact and its independent cohort
identity. The existing binder owns unit replacement, lock, backup and journal.
"""
from __future__ import annotations

import grp
import json
import os
import pwd
import re
import stat
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import component_dependency_closure as dep
from component_release_exit_new_install import verify_exit_dependency_artifact
from component_release_exit_process_readback import collect_exit_process_readback
from component_release_exit_unit_spec import build_exit_dependency_binding

_UNIT = "cripta-universal-exit-consumer.service"
_PARENT = Path("/srv/cripta/components/exit/releases")
_ENTRY = "operations/connectivity/universal_exit_consumer.py"
_LOCK = "operations/infrastructure/exit_component_requirements.lock"
_STATUS = Path("/var/lib/cripta-p90-r06-exit/status.json")
_SHOW = ("Id", "ActiveState", "SubState", "MainPID", "NRestarts",
         "NeedDaemonReload", "WorkingDirectory")
_EXTERNAL_READ = frozenset({
    "P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE",
    "P90_PRIVATE_IPC_RECOVERY_BLOCKED:P90_REAL_RECOVERY_SIGNED_GET_UNAVAILABLE",
    "P90_REAL_FLAT_PRIVATE_WS_UNVERIFIED",
    "P90_REAL_RECOVERY_SIGNED_GET_UNAVAILABLE",
})
_READY = "P90_R06_EXIT_OWNER_READY_FLAT"
_RUNNING = "P90_R06_EXIT_OWNER_RUNNING"
_BLOCKED = "P90_R06_EXIT_OWNER_BLOCKED"


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("COMPONENT_DEPENDENCY_EXIT_" + reason)


def binding(plan: dict[str, Any], prior: bytes) -> bytes:
    return build_exit_dependency_binding(
        prior=prior, prior_unit_sha256=plan["prior_unit_sha256"],
        component_commit=plan["source_commit"],
        source_compatibility_commit=plan["source_compatibility_commit"],
        dependency_digest=plan["dependency_digest"],
    )


def verify_artifact(plan: dict[str, Any], root: Path, dependency: Path,
                    git_bytes: Callable[..., bytes], reviewed_main: str, *,
                    rollback_only: bool = False) -> None:
    from component_release_host import _protected

    commit = plan["source_commit"]
    _need(root == _PARENT / commit
          and dependency == _PARENT.parent.parent / "dependencies" / plan["dependency_digest"],
          "ARTIFACT_SCOPE")
    for parent in (Path("/srv"), Path("/srv/cripta"), _PARENT.parent.parent,
                   _PARENT.parent, _PARENT, root):
        _protected(parent, directory=True)
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    git_bytes("merge-base", "--is-ancestor", plan["source_compatibility_commit"], commit)
    verify_exit_dependency_artifact(
        candidate_root=root, owner_uid=0, service_gid=grp.getgrnam("cripta").gr_gid,
        expected_commit=commit, expected_archive_sha256=plan["archive_sha256"],
        expected_manifest_sha256=plan["manifest_sha256"],
        expected_payload_sha256=plan["payload_sha256"],
        expected_entry_sha256=plan["source_sha256"],
    )
    lock = (root / _LOCK).read_bytes()
    _need(dep.digest(lock) == plan["dependency_lock_sha256"]
          and git_bytes("show", commit + ":" + _LOCK) == lock
          and git_bytes("show", commit + ":" + _ENTRY) == (root / _ENTRY).read_bytes(),
          "SOURCE_OR_LOCK_DRIFT")
    _need(dep._file_digest(root / ".venv/bin/python") == plan["restart_python_sha256"],
          "RESTART_PYTHON")
    if not rollback_only:
        _need(dep._file_digest(dependency / dep._PYTHON) == plan["restart_python_sha256"],
              "CANDIDATE_PYTHON")


def locked_versions(raw: bytes) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in raw.decode("ascii").splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(
            r"([a-z0-9-]+)==([0-9.]+) --hash=sha256:[0-9a-f]{64}", line,
        )
        _need(match is not None, "LOCK_FORMAT")
        assert match is not None
        name, version = match.groups()
        _need(name not in rows, "LOCK_DUPLICATE")
        rows[name] = version
    _need(len(rows) == 9, "LOCK_CLOSURE")
    return rows


_IMPORT = """
import importlib,json,runpy,socket,sys
from pathlib import Path
import importlib.metadata as md
import psycopg
def blocked(*args,**kwargs):
    raise RuntimeError('EXIT_IMPORT_SIDE_EFFECT')
socket.socket.connect=blocked
socket.create_connection=blocked
psycopg.connect=blocked
psycopg.Connection.connect=blocked
root,site=map(Path,sys.argv[1:3])
versions=json.loads(sys.argv[3])
found={}
for d in md.distributions(path=[str(site)]):
    name=d.metadata['Name'].lower().replace('_','-')
    if name in versions:
        assert name not in found
        found[name]=d.version
assert found==versions
import pydantic,pydantic_core,typing_extensions,typing_inspection,annotated_types
import greenlet,sqlalchemy,websocket
for mod in (psycopg,pydantic,pydantic_core,typing_extensions,typing_inspection,
            annotated_types,greenlet,sqlalchemy,websocket):
    assert Path(mod.__file__).resolve().is_relative_to(site)
m=runpy.run_path(str(root/'operations/connectivity/universal_exit_consumer.py'),
                 run_name='dependency_import_probe')
assert callable(m['main']) and callable(m['run_once'])
for sibling in ('p90_real_independent_exit','p90_real_persistent_trail',
                'p90_r06_exit_owner','p90l90_real_postfill_source_client'):
    mod=importlib.import_module(sibling)
    assert Path(mod.__file__).resolve().parent==root/'operations/connectivity'
for name,mod in tuple(sys.modules.items()):
    if name.startswith('bybit_workbench') and getattr(mod,'__file__',None):
        assert Path(mod.__file__).resolve().is_relative_to(root/'src')
print(json.dumps({'python':list(sys.version_info[:3]),'pq':psycopg.pq.version(),
                  'versions':found},sort_keys=True))
"""


def import_parity(plan: dict[str, Any], root: Path, dependency: Path, *,
                  rollback_only: bool = False) -> None:
    versions = locked_versions((root / _LOCK).read_bytes())
    results = []
    for new in ((False,) if rollback_only else (False, True)):
        site = (dependency / "usr/lib/python3.12/site-packages" if new
                else root / ".venv/lib/python3.12/site-packages")
        python = dependency / dep._LAUNCHER if new else root / ".venv/bin/python"
        paths = [str(root / "src"), str(root / "operations/connectivity")]
        if new:
            paths.append(str(site))
        cmd = [
            "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
            "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
            "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
            "--property=ProtectHome=yes", "--property=PrivateTmp=yes",
            "--property=PrivateNetwork=yes", "--property=TimeoutStartSec=25",
            "--property=WorkingDirectory=" + str(root),
            "/usr/bin/env", "PYTHONPATH=" + ":".join(paths), "PYTHONNOUSERSITE=1",
            "CRIPTA_RELEASE_COMMIT=" + plan["source_compatibility_commit"],
            str(python), "-B", *(["-S", "-P"] if new else []),
            "-c", _IMPORT, str(root), str(site), json.dumps(versions, sort_keys=True),
        ]
        probe = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                               env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        _need(probe.returncode == 0 and len(probe.stdout) <= 8192, "IMPORT")
        try:
            row = json.loads(probe.stdout)
        except ValueError:
            raise RuntimeError("COMPONENT_DEPENDENCY_EXIT_IMPORT_RESULT") from None
        _need(isinstance(row, dict) and set(row) == {"python", "pq", "versions"}
              and row["versions"] == versions and row["python"][:2] == [3, 12]
              and type(row["pq"]) is int and row["pq"] > 0, "IMPORT_RESULT")
        results.append(row)
    if not rollback_only:
        _need(results[0] == results[1], "IMPORT_ABI_PARITY")


def loaded(plan: dict[str, Any], dependency: Path, *, new: bool,
           allow_deleted: bool = False, expected_restarts: int = 0) -> dict[str, object]:
    from component_release_host import _ctl

    args = ["show", _UNIT]
    for prop in _SHOW:
        args.extend(("-p", prop))
    raw = _ctl(*args)
    identity = collect_exit_process_readback(
        systemd_show=raw, expected_commit=plan["source_commit"],
        expected_source_commit=plan["source_compatibility_commit"],
        expected_dependency_digest=plan["dependency_digest"] if new else None,
        allow_deleted_predecessor=allow_deleted,
    )
    pid = int(str(identity["pid"]))
    _need(type(expected_restarts) is int and expected_restarts >= 0
          and identity["n_restarts"] == expected_restarts, "RESTART_DRIFT")
    if new:
        dep.verify_loaded(dependency, pid)
    elif not allow_deleted:
        _need(dep._file_digest(Path("/proc") / str(pid) / "exe") ==
              plan["restart_python_sha256"], "ROLLBACK_PYTHON")
    _need(_ctl(*args) == raw, "PROCESS_DRIFT")
    return identity


def read_status() -> dict[str, Any]:
    uid = pwd.getpwnam("cripta").pw_uid
    gid = grp.getgrnam("cripta").gr_gid
    parent = _STATUS.parent.lstat()
    _need(stat.S_ISDIR(parent.st_mode) and not _STATUS.parent.is_symlink()
          and (parent.st_uid, parent.st_gid, stat.S_IMODE(parent.st_mode)) ==
          (uid, gid, 0o750), "STATUS_PARENT")
    fd = os.open(_STATUS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
              and (info.st_uid, info.st_gid) == (uid, gid)
              and not info.st_mode & 0o022 and 0 < info.st_size <= 4096, "STATUS_FILE")
        raw = handle.read(4097)
    _need(len(raw) == info.st_size, "STATUS_CHANGED")
    row = json.loads(raw)
    _need(isinstance(row, dict), "STATUS_FORMAT")
    return row


def sample(plan: dict[str, Any], row: dict[str, Any], *, started: float,
           previous: int) -> tuple[int, str]:
    """A fresh completed Exit cycle, not a signed position inventory."""
    required = {"service", "state", "result", "release_commit", "p90_r06_exit_owner",
                "generic_consumer", "observed_at", "error"}
    _need(required <= set(row) <= required | {"recovery_result"}
          and row["service"] == "p90_r06_exit_owner"
          and row["release_commit"] == plan["source_compatibility_commit"]
          and row["p90_r06_exit_owner"] == "ENABLED"
          and row["generic_consumer"] == "DISABLED"
          and isinstance(row["result"], str) and bool(row["result"]),
          "STATUS_IDENTITY")
    try:
        at = datetime.fromisoformat(row["observed_at"])
        _need(at.tzinfo is not None and at.utcoffset() is not None, "STATUS_TIMEZONE")
        seconds = at.astimezone(UTC).timestamp()
    except (ValueError, TypeError):
        raise RuntimeError("COMPONENT_DEPENDENCY_EXIT_STATUS_TIME") from None
    stamp = int(seconds * 1000)
    _need(0 <= time.time() - seconds <= 20 and seconds >= started
          and stamp >= previous, "STATUS_STALE")
    result = row["result"]
    error = row["error"]
    if row["state"] == _BLOCKED and isinstance(error, str):
        if error in _EXTERNAL_READ:
            return stamp, "DEPENDENT_READ_UNAVAILABLE"
        if re.fullmatch(r"(?:P90|R06|R09)_[A-Z0-9_]+(?::(?:P90|R06|R09)_[A-Z0-9_]+){0,2}",
                        error):
            # Existing scoped trading/safety refusal is not a technical
            # install veto. Keep it explicitly unverified, never call it READY.
            return stamp, "SCOPED_BEHAVIOR_UNVERIFIED"
    if error is None and row["state"] == _READY and result == _READY:
        return stamp, "CYCLE_COMPLETED"
    if error is None and row["state"] in (_READY, _RUNNING):
        if "BLOCKED" in result or "UNVERIFIED" in result:
            return stamp, "SCOPED_BEHAVIOR_UNVERIFIED"
        if row["state"] == _RUNNING and (
            result == "P90_TRAIL_RECOVERY_REQUEST_PUBLISHED"
            or (result.startswith(("RECOVERY=", "P90_EXIT_TRAIL035_REQUEST_PUBLISHED|"))
                and "P90_R06_EXIT_OWNER_RUNNING|" in result)
        ):
            return stamp, "CYCLE_COMPLETED"
    raise RuntimeError("COMPONENT_DEPENDENCY_EXIT_STATUS_BLOCKED")


def accept(plan: dict[str, Any], dependency: Path, *, new: bool, started: float,
           check_unit: Callable[[], bool], check_neighbors: Callable[[], None]) -> dict[str, Any]:
    """Bounded stability; no FLAT requirement and no invented trading proof."""
    deadline = time.monotonic() + 120
    previous, samples, pid = 0, 0, None
    ticks = None
    window: float | None = None
    completed_window: float | None = None
    pending_kind: str | None = None
    completed_samples = 0
    while time.monotonic() < deadline:
        time.sleep(2)
        _need(check_unit(), "UNIT_DRIFT")
        current = loaded(plan, dependency, new=new)
        _need(pid is None or (pid == current["pid"] and ticks == current["pid_start_ticks"]),
              "PID_DRIFT")
        pid, ticks = current["pid"], current["pid_start_ticks"]
        check_neighbors()
        try:
            stamp, kind = sample(plan, read_status(), started=started, previous=previous)
        except RuntimeError as exc:
            if str(exc) != "COMPONENT_DEPENDENCY_EXIT_STATUS_STALE":
                raise
            window = completed_window = None
            samples = completed_samples = 0
            pending_kind = None
            continue
        now = time.monotonic()
        fresh = stamp > previous
        if fresh:
            samples += 1
        previous = stamp
        window = now if window is None else window
        if kind == "CYCLE_COMPLETED":
            completed_window = now if completed_window is None else completed_window
            completed_samples += int(fresh)
            pending_kind = None
        else:
            completed_window = None
            completed_samples = 0
            pending_kind = kind
        if (completed_window is not None and now - completed_window >= 30
                and completed_samples >= 3):
            return {"pid": pid, "samples": completed_samples, "seconds": now - completed_window,
                    "runtime_behavior_verified": True, "financial_readiness": "NOT_CHECKED_HERE",
                    "real_position_exit": "NOT_EXERCISED"}
    if pending_kind and window is not None and time.monotonic() - window >= 30 and samples >= 3:
        return {"pid": pid, "samples": samples, "seconds": time.monotonic() - window,
                "runtime_behavior_verified": False, "financial_readiness": "NOT_VERIFIED",
                "reason": pending_kind}
    raise RuntimeError("COMPONENT_DEPENDENCY_EXIT_STABILITY_TIMEOUT")

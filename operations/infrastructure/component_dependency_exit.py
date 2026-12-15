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
from component_release_exit_new_install import (
    _RUNTIME_ASSETS, _SIBLINGS, verify_exit_dependency_artifact,
)
from component_release_exit_process_readback import collect_exit_process_readback
from component_release_exit_unit_spec import (
    build_exit_dependency_binding, build_exit_successor_unit,
)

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



def successor_source_plan(
    plan: dict[str, Any], prior_plan: dict[str, Any], *,
    reviewed_main: str, git_bytes: Callable[..., bytes],
    prior_manifest: bytes, prior_unit: bytes, dependency: Path,
    allow_legacy_exit_preinitial: bool = False,
) -> tuple[Path, dict[str, bytes], bytes]:
    """Pure preparation plan from a verified historical archive predecessor.

    Reuse the original Exit source closure (all Git src, fixed local siblings
    and runtime assets), not the old component venv. The locked caller must
    independently verify the historical journal, artifact and live binding.
    """
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    _need(prior_plan["component"] == "EXIT"
          and prior_plan["source_commit"] == baseline and baseline != commit
          and prior_plan["dependency_digest"] == plan["dependency_digest"]
          and dependency == _PARENT.parent.parent / "dependencies" / plan["dependency_digest"],
          "SUCCESSOR_IDENTITY")
    git_bytes("merge-base", "--is-ancestor", baseline, commit)
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    _need(dep.digest(prior_manifest) == plan["prior_manifest_sha256"]
          == prior_plan["manifest_sha256"]
          and dep.digest(prior_unit) == plan["prior_unit_sha256"],
          "SUCCESSOR_PRIOR_PINS")
    old = json.loads(prior_manifest)
    repeated = prior_plan.get("sealed_successor") is True
    _need(repeated == ("prior_successor_main" in plan)
          and repeated == ("prior_successor_request_sha256" in plan),
          "SUCCESSOR_PRIOR_LINEAGE")
    if repeated:
        # The controller has independently reconstructed the preceding
        # successor's sealed bytes and journal. A physically selected
        # predecessor need not have completed its behavior gate to be
        # retained for rollback of a causal repair.
        _need(isinstance(old, dict) and old.get("schema") == 1
              and old.get("component") == "EXIT" and old.get("source_commit") == baseline
              and old.get("entrypoint") == str(_PARENT / baseline / _ENTRY)
              and old.get("dependency_digest") == dependency.name
              and old.get("source_compatibility_commit") == prior_plan["source_compatibility_commit"]
              and old.get("unit_sha256") == dep.digest(prior_unit)
              and old.get("rollback") == "SEALED_PREDECESSOR"
              and plan["prior_successor_main"] == prior_plan["selected_reviewed_main"]
              and plan["prior_successor_request_sha256"] == prior_plan["selected_request_sha256"],
              "SUCCESSOR_PRIOR_MANIFEST")
    else:
        _need(isinstance(old, dict) and old.get("state") == "IMMUTABLE_EXIT_CANDIDATE_PREPARED"
              and old.get("component_id") == "EXIT" and old.get("source_commit") == baseline
              and old.get("archive_sha256") == prior_plan["archive_sha256"]
              and old.get("payload_sha256") == prior_plan["payload_sha256"]
              and old.get("cutover_authorized") is False
              and old.get("financial_mutation_authorized") is False,
              "SUCCESSOR_PRIOR_MANIFEST")
    previous = _exit_source_closure(baseline, git_bytes)
    hashes = {name: dep.digest(data) for name, data in previous.items()}
    if repeated:
        _need(old.get("local_sources") == {name: value for name, value in hashes.items()
                                          if name != _ENTRY}
              and old.get("source_sha256") == hashes[_ENTRY],
              "SUCCESSOR_PRIOR_GIT_CLOSURE")
    else:
        _need(old.get("blob_sha256") == hashes, "SUCCESSOR_PRIOR_GIT_CLOSURE")
    _need(hashes[_ENTRY] == prior_plan["source_sha256"]
          and hashes[_LOCK] == prior_plan["dependency_lock_sha256"],
          "SUCCESSOR_PRIOR_GIT_CLOSURE")
    return _derive_exit_successor_package(
        plan, prior_plan, git_bytes=git_bytes, previous=previous,
        prior_unit=prior_unit, dependency=dependency,
        allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
    )


def _exit_source_closure(source: str, git_bytes: Callable[..., bytes]) -> dict[str, bytes]:
    from component_release_host import archive_files

    fixed = (_ENTRY, _LOCK, *_SIBLINGS, *_RUNTIME_ASSETS)
    files = archive_files(git_bytes("archive", "--format=tar", source, "--", "src", *fixed))
    _need(set(fixed) <= set(files)
          and "src/bybit_workbench/__init__.py" in files
          and all(name in fixed or name.startswith("src/") for name in files),
          "SUCCESSOR_CLOSURE")
    return files


def historical_successor_source_plan(
    plan: dict[str, Any], original: dict[str, Any], *,
    reviewed_main: str, git_bytes: Callable[..., bytes],
    prior_unit: bytes, dependency: Path,
    allow_legacy_exit_preinitial: bool = False,
) -> tuple[Path, dict[str, bytes], bytes]:
    """Reconstruct an already journaled artifact from immutable Git.

    This is historical readback only, never preparation or activation
    authority. The caller must verify the protected selection journal,
    preparation receipt, backup and the selected physical artifact. Older
    no-longer-selected release directories need not be retained forever.
    """
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    _need(plan["component"] == original["component"] == "EXIT"
          and plan["dependency_digest"] == original["dependency_digest"]
          and dependency == _PARENT.parent.parent / "dependencies" / plan["dependency_digest"]
          and baseline != commit
          and (baseline != original["source_commit"]) == ("prior_successor_main" in plan)
          and dep.digest(prior_unit) == plan["prior_unit_sha256"],
          "SUCCESSOR_HISTORICAL_IDENTITY")
    git_bytes("merge-base", "--is-ancestor", original["source_commit"], baseline)
    git_bytes("merge-base", "--is-ancestor", baseline, commit)
    git_bytes("merge-base", "--is-ancestor", commit, reviewed_main)
    previous = _exit_source_closure(baseline, git_bytes)
    _need(dep.digest(previous[_LOCK]) == original["dependency_lock_sha256"],
          "SUCCESSOR_HISTORICAL_LOCK")
    return _derive_exit_successor_package(
        plan, original, git_bytes=git_bytes, previous=previous,
        prior_unit=prior_unit, dependency=dependency,
        allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
    )


def _derive_exit_successor_package(
    plan: dict[str, Any], prior_plan: dict[str, Any], *,
    git_bytes: Callable[..., bytes], previous: dict[str, bytes],
    prior_unit: bytes, dependency: Path,
    allow_legacy_exit_preinitial: bool = False,
) -> tuple[Path, dict[str, bytes], bytes]:
    baseline, commit = plan["baseline_commit"], plan["source_commit"]
    repeated = "prior_successor_main" in plan
    preinitial_fields = {
        "preinitial_market_observation_sha256",
        "preinitial_market_source_commit",
        "preinitial_market_artifact_digest",
        "preinitial_market_dependency_digest",
    }
    supplied = preinitial_fields & plan.keys()
    _need((preinitial_fields <= plan.keys())
          or (allow_legacy_exit_preinitial and not supplied),
          "SUCCESSOR_PREINITIAL_REQUIRED")
    files = _exit_source_closure(commit, git_bytes)
    _need(files[_LOCK] == previous[_LOCK], "SUCCESSOR_DEPENDENCY_LOCK")
    template_path = "operations/systemd/cripta-universal-exit-consumer.service"
    template = git_bytes("show", baseline + ":" + template_path)
    _need(git_bytes("show", commit + ":" + template_path) == template,
          "SUCCESSOR_UNIT_TEMPLATE")
    candidate = build_exit_successor_unit(
        source_unit=template.decode("utf-8"), prior=prior_unit,
        prior_unit_sha256=plan["prior_unit_sha256"], baseline_commit=baseline,
        component_commit=commit, component_lock_sha256=prior_plan["dependency_lock_sha256"],
        source_compatibility_commit=prior_plan["source_compatibility_commit"],
        dependency_digest=plan["dependency_digest"],
    )
    changed = sorted(name for name in set(previous) | set(files)
                     if previous.get(name) != files.get(name))
    _need(bool(changed), "SUCCESSOR_NO_SOURCE_DELTA")
    root = _PARENT / commit
    manifest = {
        "schema": 1, "component": "EXIT", "source_commit": commit,
        "baseline_commit": baseline, "entrypoint": str(root / _ENTRY),
        "source_sha256": dep.digest(files[_ENTRY]),
        "dependency_digest": dependency.name, "unit_sha256": dep.digest(candidate),
        "prior_unit_sha256": plan["prior_unit_sha256"],
        "prior_manifest_sha256": plan["prior_manifest_sha256"],
        "prior_binding_main": plan["prior_binding_main"],
        "prior_binding_request_sha256": plan["prior_binding_request_sha256"],
        **({key: plan[key] for key in (
            "prior_successor_main", "prior_successor_request_sha256",
        )} if repeated else {}),
        "source_compatibility_commit": prior_plan["source_compatibility_commit"],
        "rollback": "SEALED_PREDECESSOR", "changed_sources": changed,
        "local_sources": {name: dep.digest(data) for name, data in files.items() if name != _ENTRY},
    }
    if preinitial_fields <= plan.keys():
        manifest["preinitial_market"] = {
            "observation_sha256": plan["preinitial_market_observation_sha256"],
            "market_source_commit": plan["preinitial_market_source_commit"],
            "market_artifact_digest": plan["preinitial_market_artifact_digest"],
            "market_dependency_digest": plan["preinitial_market_dependency_digest"],
            "catalogue_sha256": dep.digest(files["src/bybit_workbench/p90_component_contracts.py"]),
        }
    files["COMPONENT_MANIFEST.json"] = dep.canonical(manifest)
    return root, files, candidate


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
                  rollback_only: bool = False, successor_root: Path | None = None) -> None:
    versions = locked_versions((root / _LOCK).read_bytes())
    results = []
    if successor_root is not None:
        _need(not rollback_only and successor_root != root, "SUCCESSOR_IMPORT_SCOPE")
        probes = ((root, True), (successor_root, True))
    else:
        probes = ((root, False),) if rollback_only else ((root, False), (root, True))
    for probe_root, new in probes:
        _need(locked_versions((probe_root / _LOCK).read_bytes()) == versions,
              "SUCCESSOR_IMPORT_LOCK")
        site = (dependency / "usr/lib/python3.12/site-packages" if new
                else probe_root / ".venv/lib/python3.12/site-packages")
        python = dependency / dep._LAUNCHER if new else probe_root / ".venv/bin/python"
        paths = [str(probe_root / "src"), str(probe_root / "operations/connectivity")]
        if new:
            paths.append(str(site))
        cmd = [
            "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
            "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
            "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
            "--property=ProtectHome=yes", "--property=PrivateTmp=yes",
            "--property=PrivateNetwork=yes", "--property=TimeoutStartSec=25",
            "--property=WorkingDirectory=" + str(probe_root),
            "/usr/bin/env", "PYTHONPATH=" + ":".join(paths), "PYTHONNOUSERSITE=1",
            "CRIPTA_RELEASE_COMMIT=" + plan["source_compatibility_commit"],
            str(python), "-B", *(["-S", "-P"] if new else []),
            "-c", _IMPORT, str(probe_root), str(site), json.dumps(versions, sort_keys=True),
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
    optional = {"recovery_result", "component_commit", "source_identity_mode"}
    _need(required <= set(row) <= required | optional
          and row["service"] == "p90_r06_exit_owner"
          and row["release_commit"] == plan["source_compatibility_commit"]
          and row["p90_r06_exit_owner"] == "ENABLED"
          and row["generic_consumer"] == "DISABLED"
          and isinstance(row["result"], str) and bool(row["result"]),
          "STATUS_IDENTITY")
    if "component_commit" in row or "source_identity_mode" in row:
        _need(row.get("component_commit") == plan.get("source_commit")
              and row.get("source_identity_mode") == "PREINITIAL_SEALED",
              "STATUS_SOURCE_IDENTITY")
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

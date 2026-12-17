#!/usr/bin/env python3
"""Persistent, bounded DEV/TEST runner for the robot.

The launcher is installed root-owned and is the only trusted entry point.
Test snapshots are treated as data until the fixed profile has been checked.
The tested process is always UID 107 (``cripta``) inside a systemd sandbox;
production paths, network, credentials and systemd control are not exposed.

This rail is deliberately separate from the production Release Controller and
from the CODEX-002 production/archive evidence.  Its receipts are labelled
DEV_TEST and are never release evidence.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

_SANDBOX_SOURCE = Path("/data/cripta/devtest-001")
_TESTENVS = _SANDBOX_SOURCE / "testenvs"
_HOST_ROOT = _SANDBOX_SOURCE / "devtest/dev-env-001"
_SANDBOX_ROOT = os.environ.get("DEV_TEST_SANDBOX_ROOT")
ROOT = Path(_SANDBOX_ROOT) if _SANDBOX_ROOT else _HOST_ROOT
STAGING = ROOT / "staging"
RUNS = ROOT / "runs"
if _SANDBOX_ROOT:
    PGROOT = Path(os.environ["DEV_TEST_SANDBOX_PGROOT"])
    CANDIDATE_PARENT = Path(os.environ["DEV_TEST_SANDBOX_CANDIDATE"])
    WHEELHOUSE = Path(os.environ["DEV_TEST_SANDBOX_WHEELHOUSE"])
else:
    PGROOT = _TESTENVS / "p90_causal_pg16"
    CANDIDATE_PARENT = _TESTENVS / "p90_causal_candidate_865"
    WHEELHOUSE = ROOT / "wheelhouse"
LOCK = ROOT / ".runner.lock"
TRUSTED = Path("/usr/local/libexec/cripta-devtest-launcher")
ACTOR = 107
GROUP = 109
SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA64 = re.compile(r"^[0-9a-f]{64}$")
RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}$")
OWNER_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
FAILURE_CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,127}$")
HISTORICAL = "9a4ab718ef4e94ca3df5cb3554744085d88c2122"
REVIEWED_MAIN = "17badef179e3f06ff07cfb031d1a8b994bcbf8c0"
PRIOR_RECEIPT = "7c975ff5050862fe8d2fa81ee978beeff9e0bf141abd05263bc315115c855692"
SUBJECT_NAME = (
    "directed-subject-859d0b1080ba2ca8f535c2210fa405f50a28b794d286b054b4a0d295f7d03260.json"
)
PROD_CANDIDATE = Path("/data/cripta/research/testenvs/p90_causal_candidate_865")
PROD_PG = Path("/data/cripta/research/testenvs/p90_causal_pg16")
REVIEWED_SOURCE = Path("/srv/cripta/source_checkout")

PROFILES = {
    "codex002-baseline": {
        "kind": "candidate_archive",
        "expected_failure": "CANDIDATE_PRIOR_RECEIPT_IDENTITY",
        "progress_tokens": [],
        "progress_failure_must_differ_from": None,
        "source": "main",
    },
    "codex002-fix": {
        "kind": "candidate_archive",
        "expected_failure": None,
        "progress_tokens": [],
        "progress_failure_must_differ_from": "CANDIDATE_PRIOR_RECEIPT_IDENTITY",
        "source": "ef1ba4b1",
    },
    "codex002-c2": {
        "kind": "pg16",
        "expected_failure": None,
        "progress_tokens": [],
        "progress_failure_must_differ_from": None,
        "source": "ef1ba4b1",
    },
    "compile": {"kind": "source_profile", "command": ["-m", "compileall", "-q", "."],
                 "source": "snapshot"},
    "ruff": {"kind": "source_profile", "command": ["-m", "ruff", "check",
                                                        "operations/infrastructure", "tests"],
              "source": "snapshot"},
    "mypy": {"kind": "source_profile", "command": ["-m", "mypy", "operations/infrastructure"],
              "source": "snapshot"},
    "pytest-targeted": {"kind": "source_profile", "command": ["-m", "pytest", "-q",
                                                                  "tests/test_dev_test_runner.py"],
                         "source": "snapshot"},
    "linux": {"kind": "source_profile", "command": ["-c", (
        "import os,sys; assert sys.platform == 'linux'; assert os.name == 'posix'"
    )],
               "source": "snapshot"},
    "ipc": {"kind": "source_profile", "command": ["-c", (
        "import socket; s=socket.socket(socket.AF_UNIX); s.close()"
    )],
            "source": "snapshot"},
    "release-regression": {
        "kind": "source_profile",
        "command": ["-m", "pytest", "-q", "tests/test_dev_test_runner.py",
                    "-k", "'not live'"],
                            "source": "snapshot"},
}

MIN_DISK_FREE_BYTES = 1 * 1024 * 1024 * 1024
MIN_MEMORY_AVAILABLE_BYTES = 256 * 1024 * 1024
TERMINAL_STATES = {"CONTROL_PASS", "PASS", "FAIL", "CANCELLED", "LAUNCH_FAILED", "TIMEOUT"}


class RunnerBlocked(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_blob_sha(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


def _json(path: Path, value: object, *, mode: int = 0o640) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise RunnerBlocked("JSON_INVALID:" + path.name) from exc
    if not isinstance(value, dict):
        raise RunnerBlocked("JSON_OBJECT_REQUIRED:" + path.name)
    return value


def _owner_id(value: str | None = None) -> str:
    candidate = value or os.environ.get("SUDO_UID") or ("uid:" + str(os.geteuid()))
    if not OWNER_ID.fullmatch(candidate):
        raise RunnerBlocked("OWNER_ID_INVALID")
    return candidate


def _resource_gate() -> dict[str, int]:
    usage = shutil.disk_usage(Path("/data/cripta"))
    if usage.free < MIN_DISK_FREE_BYTES:
        raise RunnerBlocked("RESOURCE_DISK_FREE_LOW")
    available = 0
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                available = int(line.split()[1]) * 1024
                break
    except (OSError, ValueError, IndexError):
        raise RunnerBlocked("RESOURCE_MEMORY_UNKNOWN") from None
    if available < MIN_MEMORY_AVAILABLE_BYTES:
        raise RunnerBlocked("RESOURCE_MEMORY_LOW")
    return {"disk_free_bytes": usage.free, "disk_used_bytes": usage.used,
            "memory_available_bytes": available}


def _lock_payload(run_id: str) -> dict | None:
    if not LOCK.exists():
        return None
    try:
        value = _read_json(LOCK)
    except RunnerBlocked:
        raise RunnerBlocked("RUN_LOCK_CORRUPT") from None
    if value.get("run_id") != run_id:
        return value
    return value


def _acquire_lock(run_id: str, owner_id: str) -> None:
    LOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = {"schema": 1, "run_id": run_id, "owner_id": owner_id,
               "pid": os.getpid(), "created_at_utc": _now()}
    try:
        fd = os.open(LOCK, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        holder = _lock_payload(run_id)
        if holder and holder.get("run_id") != run_id:
            raise RunnerBlocked("RUN_LOCK_HELD:" + str(holder.get("run_id"))) from None
        raise RunnerBlocked("RUN_LOCK_HELD") from None
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, sort_keys=True)
        stream.write("\n")
    os.chown(LOCK, ACTOR, GROUP)


def _release_lock(run_id: str) -> None:
    if not LOCK.exists():
        return
    holder = _lock_payload(run_id)
    if holder is not None and holder.get("run_id") == run_id:
        LOCK.unlink()


def _failure_evidence(output: str) -> str | None:
    lines = [line.strip() for line in output.splitlines()
             if line.startswith("CANDIDATE_OFFLINE_END_TO_END=")]
    if any(line == "CANDIDATE_OFFLINE_END_TO_END=PASS" for line in lines):
        raise RunnerBlocked("CONTROL_EVIDENCE_CONTRADICTORY")
    failures = [line.removeprefix("CANDIDATE_OFFLINE_END_TO_END=FAIL:")
                for line in lines if line.startswith("CANDIDATE_OFFLINE_END_TO_END=FAIL:")]
    if len(failures) > 1:
        raise RunnerBlocked("CONTROL_EVIDENCE_DUPLICATE")
    if not failures:
        return None
    if not FAILURE_CODE.fullmatch(failures[0]):
        raise RunnerBlocked("CONTROL_EVIDENCE_CORRUPT")
    return failures[0]


def _classify_control(profile: str, returncode: int, output: str) -> tuple[str, str | None, str]:
    try:
        actual_failure = _failure_evidence(output)
    except RunnerBlocked as exc:
        return "FAIL", None, str(exc)
    config = PROFILES[profile]
    if config.get("expected_failure") is not None:
        if returncode == 2 and actual_failure == config["expected_failure"]:
            return "CONTROL_PASS", actual_failure, "EXPECTED_NEGATIVE_CONTROL"
        return "FAIL", actual_failure, "EXPECTED_NEGATIVE_CONTROL_NOT_PROVEN"
    required_previous = config.get("progress_failure_must_differ_from")
    if required_previous is not None:
        if returncode == 2 and actual_failure is not None and actual_failure != required_previous:
            return "CONTROL_PASS", actual_failure, "PROVEN_PROGRESS_TO_NEXT_FAILURE"
        return "FAIL", actual_failure, "PROGRESS_CONTROL_NOT_PROVEN"
    return (("PASS", actual_failure, "COMMAND_PASS") if returncode == 0
            else ("FAIL", actual_failure, "COMMAND_FAIL"))


def _root_only() -> None:
    if os.geteuid() != 0:
        raise RunnerBlocked("TRUSTED_LAUNCHER_ROOT_REQUIRED")


def _actor_only() -> None:
    if os.geteuid() != ACTOR:
        raise RunnerBlocked("DEV_TEST_ACTOR_MISMATCH")


def _safe_run_id(value: str) -> None:
    if not RUN_ID.fullmatch(value):
        raise RunnerBlocked("RUN_ID_INVALID")


def _private_dir(path: Path, *, create: bool = True) -> None:
    if path.is_symlink():
        raise RunnerBlocked("SYMLINK_PATH:" + str(path))
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir():
        raise RunnerBlocked("DIRECTORY_REQUIRED:" + str(path))
    os.chmod(path, 0o700)


def _ensure_root() -> None:
    _root_only()
    for path in (
        _SANDBOX_SOURCE, _TESTENVS, ROOT, STAGING, RUNS, PGROOT, CANDIDATE_PARENT,
        WHEELHOUSE,
    ):
        _private_dir(path)
        os.chown(path, ACTOR, GROUP)


def _relative_member(name: str) -> str:
    if not name.startswith("payload/"):
        raise RunnerBlocked("SNAPSHOT_MEMBER_SCOPE")
    rel = name.removeprefix("payload/")
    candidate = Path(rel)
    if not rel or candidate.is_absolute() or ".." in candidate.parts:
        raise RunnerBlocked("SNAPSHOT_MEMBER_TRAVERSAL")
    return rel


def _validate_manifest(manifest: dict) -> None:
    if manifest.get("schema") != 1:
        raise RunnerBlocked("SNAPSHOT_SCHEMA_UNKNOWN")
    for key in ("source_commit", "source_tree", "package_sha256"):
        value = manifest.get(key)
        regex = SHA40 if key != "package_sha256" else SHA64
        if not isinstance(value, str) or not regex.fullmatch(value):
            raise RunnerBlocked("SNAPSHOT_" + key.upper() + "_INVALID")
    files = manifest.get("files")
    if not isinstance(files, list) or not files or len(files) > 10000:
        raise RunnerBlocked("SNAPSHOT_FILE_INVENTORY_INVALID")
    seen: set[str] = set()
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise RunnerBlocked("SNAPSHOT_FILE_ENTRY_INVALID")
        item_path = item["path"]
        path_obj = Path(item_path)
        if (
            not item_path
            or item_path.startswith(("/", "\\"))
            or "\\" in item_path
            or path_obj.is_absolute()
            or ".." in path_obj.parts
        ):
            raise RunnerBlocked("SNAPSHOT_FILE_ENTRY_PATH_INVALID")
        rel = _relative_member("payload/" + item_path)
        if rel in seen or not SHA40.fullmatch(str(item.get("blob", ""))):
            raise RunnerBlocked("SNAPSHOT_FILE_ENTRY_DUPLICATE_OR_HASH_INVALID")
        seen.add(rel)


def _extract_safe(archive: Path, manifest: dict, destination: Path) -> None:
    expected = {str(item["path"]): item["blob"] for item in manifest["files"]}
    destination.mkdir(mode=0o700)
    payload = destination / "payload"
    payload.mkdir(mode=0o555)
    with tarfile.open(archive, mode="r:") as tar:
        members = tar.getmembers()
        actual: set[str] = set()
        for member in members:
            if member.name in {"payload", "payload/"}:
                continue
            rel = _relative_member(member.name)
            if member.isdir():
                if rel:
                    (payload / rel).mkdir(mode=0o555, parents=True, exist_ok=True)
                continue
            if not member.isfile() or member.issym() or member.islnk() or member.isdev():
                raise RunnerBlocked("SNAPSHOT_SPECIAL_FILE_DENIED")
            if rel in actual or rel not in expected:
                raise RunnerBlocked("SNAPSHOT_FILE_SET_MISMATCH")
            target = payload / rel
            target.parent.mkdir(mode=0o555, parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise RunnerBlocked("SNAPSHOT_FILE_READ_FAILED")
            data = source.read()
            target.write_bytes(data)
            os.chmod(target, 0o444)
            if _git_blob_sha(data) != expected[rel]:
                raise RunnerBlocked("SNAPSHOT_FILE_HASH_MISMATCH")
            actual.add(rel)
        if actual != set(expected):
            raise RunnerBlocked("SNAPSHOT_FILE_INVENTORY_MISMATCH")
    metadata = dict(manifest)
    metadata["staged_at_utc"] = _now()
    _json(destination / "snapshot.json", metadata, mode=0o444)
    for path in destination.rglob("*"):
        if path.is_dir():
            os.chmod(path, 0o555 if path != destination else 0o700)
        else:
            os.chmod(path, 0o444)
    os.chmod(destination, 0o555)
    os.chown(destination, 0, 0)
    for path in destination.rglob("*"):
        os.chown(path, 0, 0)


def stage(archive_arg: str, manifest_arg: str) -> str:
    _ensure_root()
    archive = Path(archive_arg)
    manifest_path = Path(manifest_arg)
    if archive.is_symlink() or not archive.is_file() or archive.stat().st_size > 500 * 1024 * 1024:
        raise RunnerBlocked("SNAPSHOT_ARCHIVE_IDENTITY")
    manifest = _read_json(manifest_path)
    _validate_manifest(manifest)
    if _sha256(archive) != manifest["package_sha256"]:
        raise RunnerBlocked("SNAPSHOT_PACKAGE_HASH_MISMATCH")
    destination = STAGING / manifest["source_commit"]
    if destination.exists():
        existing = _read_json(destination / "snapshot.json")
        if existing.get("package_sha256") != manifest["package_sha256"]:
            raise RunnerBlocked("SNAPSHOT_COMMIT_ALREADY_STAGED_DIFFERENT_BYTES")
        return str(destination)
    temporary = STAGING / (manifest["source_commit"] + ".tmp-" + uuid4().hex[:10])
    try:
        _extract_safe(archive, manifest, temporary)
        temporary.rename(destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return str(destination)


def _copy_tree_without_venv(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_dir():
        raise RunnerBlocked("FIXTURE_SOURCE_INVALID")
    for item in source.iterdir():
        if item.name == ".venv":
            continue
        target = destination / item.name
        if item.is_symlink():
            raise RunnerBlocked("FIXTURE_SOURCE_SYMLINK")
        if item.is_dir():
            target.mkdir(mode=0o700)
            _copy_tree_without_venv(item, target)
        elif item.is_file():
            shutil.copyfile(item, target)
            os.chmod(target, 0o600)
        else:
            raise RunnerBlocked("FIXTURE_SOURCE_SPECIAL_FILE")


def _chown_tree(path: Path) -> None:
    os.chown(path, ACTOR, GROUP)
    for child in path.rglob("*"):
        os.chown(child, ACTOR, GROUP)


def prepare_fixture() -> str:
    """Make a disposable fixture copy; never mutate registered P90 paths."""
    _ensure_root()
    destination = CANDIDATE_PARENT
    marker = destination / HISTORICAL / "INSTALLED_COMMIT"
    if marker.exists():
        return str(destination)
    source = PROD_CANDIDATE / HISTORICAL
    receipt = PROD_CANDIDATE / "runs" / "20261217T061915Z_4a057d7e33.json"
    log = receipt.with_suffix(".preflight.log")
    subject = PROD_CANDIDATE / "runs" / SUBJECT_NAME
    for path in (source, receipt, log, subject):
        if path.is_symlink() or not path.exists():
            raise RunnerBlocked("FIXTURE_SOURCE_MISSING_OR_SYMLINK")
    candidate = destination / HISTORICAL
    candidate.mkdir(mode=0o700)
    _copy_tree_without_venv(source, candidate)
    (candidate / ".venv").mkdir(mode=0o700)
    runs = destination / "runs"
    runs.mkdir(mode=0o700)
    for source_file in (receipt, log, subject):
        target = runs / source_file.name
        shutil.copyfile(source_file, target)
        os.chmod(target, 0o600 if source_file == subject else 0o640)
    _chown_tree(destination)
    if _sha256(runs / receipt.name) != PRIOR_RECEIPT:
        raise RunnerBlocked("FIXTURE_RECEIPT_HASH_MISMATCH")
    metadata = {
        "schema": 1, "kind": "DEV_TEST_FIXTURE", "candidate": HISTORICAL,
        "receipt_sha256": _sha256(runs / receipt.name),
        "log_sha256": _sha256(runs / log.name),
        "subject_sha256": _sha256(runs / subject.name),
        "source_candidate": str(source),
        "created_at_utc": _now(),
    }
    _json(destination / "fixture.json", metadata)
    _chown_tree(destination)
    return str(destination)


def _resources() -> dict[str, int]:
    usage = shutil.disk_usage(Path("/data/cripta"))
    return {"disk_free_bytes": usage.free, "disk_used_bytes": usage.used}


def _isolation_probe(run_dir: Path, payload: Path) -> dict:
    result: dict[str, object] = {"uid": os.geteuid(), "gid": os.getegid()}
    if os.geteuid() != ACTOR:
        raise RunnerBlocked("ISOLATION_UID_MISMATCH")
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    except OSError as exc:
        result["external_network_socket_blocked"] = True
        result["external_network_errno"] = exc.errno
    else:
        sock.close()
        raise RunnerBlocked("ISOLATION_EXTERNAL_NETWORK_SOCKET_ALLOWED")
    try:
        with (payload / "pyproject.toml").open("ab"):
            pass
    except OSError:
        result["snapshot_write_blocked"] = True
    else:
        raise RunnerBlocked("ISOLATION_SNAPSHOT_WRITE_ALLOWED")
    try:
        list(Path("/srv/cripta/runtime").iterdir())
    except OSError as exc:
        result["production_runtime_blocked"] = True
        result["production_runtime_errno"] = exc.errno
    else:
        raise RunnerBlocked("ISOLATION_PRODUCTION_RUNTIME_VISIBLE")
    forbidden = [
        key for key in os.environ
        if any(token in key.upper() for token in ("SECRET", "TOKEN", "PASSWORD"))
    ]
    if forbidden:
        raise RunnerBlocked("ISOLATION_SECRET_ENV_PRESENT")
    result["clean_environment"] = True
    result["run_dir"] = str(run_dir)
    return result


def _systemd_properties(run_dir: Path) -> list[str]:
    sandbox_root = Path("/data/cripta/research/devtest/dev-env-001")
    sandbox_run = sandbox_root / "runs" / run_dir.name
    return [
        "NoNewPrivileges=yes", "PrivateTmp=yes", "PrivateNetwork=yes",
        "ProtectSystem=strict", "ProtectHome=yes", "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes", "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes", "LockPersonality=yes", "RestrictNamespaces=yes",
        "RestrictAddressFamilies=AF_UNIX", "CapabilityBoundingSet=",
        "AmbientCapabilities=", "ProtectProc=invisible", "MemoryMax=1G",
        "CPUQuota=100%", "TasksMax=256", "LimitNOFILE=1024",
        "TimeoutStartSec=900", "TimeoutStopSec=30", "UMask=0077",
        "WorkingDirectory=" + str(sandbox_run),
        "BindPaths=" + str(_SANDBOX_SOURCE) + ":/data/cripta/research",
        "ReadOnlyPaths=" + str(sandbox_run / "payload"),
        "InaccessiblePaths=" + " ".join((
            "/var/lib/cripta", "/srv/cripta/runtime", "/var/lib/postgresql",
            "/etc/ssh", "/home", "/root",
        )),
    ]


def launch(profile: str, snapshot: str, owner_id: str | None = None) -> str:
    _ensure_root()
    if profile not in PROFILES:
        raise RunnerBlocked("PROFILE_NOT_ALLOWLISTED")
    if not SHA40.fullmatch(snapshot):
        raise RunnerBlocked("SNAPSHOT_COMMIT_INVALID")
    staged = STAGING / snapshot
    metadata = _read_json(staged / "snapshot.json")
    if metadata.get("source_commit") != snapshot:
        raise RunnerBlocked("STAGED_SNAPSHOT_IDENTITY")
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:10]
    run_dir = RUNS / run_id
    unit = "cripta-devtest-" + run_id
    owner = _owner_id(owner_id)
    _acquire_lock(run_id, owner)
    try:
        resources = _resource_gate()
        prepare_fixture()
        run_dir.mkdir(mode=0o700)
        (run_dir / "payload").mkdir(mode=0o700)
        (run_dir / "tmp").mkdir(mode=0o700)
        shutil.copytree(staged / "payload", run_dir / "payload", dirs_exist_ok=True)
        for path in (run_dir / "payload").rglob("*"):
            if path.is_dir():
                os.chmod(path, 0o555)
            else:
                os.chmod(path, 0o444)
    except BaseException:
        _release_lock(run_id)
        if run_dir.exists():
            shutil.rmtree(run_dir)
        raise
    manifest = {
        "schema": 1, "kind": "DEV_TEST", "state": "LAUNCHING",
        "run_id": run_id, "profile": profile, "source_commit": snapshot,
        "source_tree": metadata["source_tree"],
        "actor": {"uid": ACTOR, "gid": GROUP}, "hostname": os.uname().nodename,
        "started_at_utc": _now(), "owner_id": owner, "expected_candidate": HISTORICAL,
        "reviewed_main": REVIEWED_MAIN, "prior_receipt_sha256": PRIOR_RECEIPT,
        "systemd_unit": unit,
        "resource_before": resources, "paths": {
            "run": str(run_dir), "payload": str(run_dir / "payload"),
            "candidate_fixture": str(CANDIDATE_PARENT), "pg16": str(PGROOT),
            "wheelhouse": str(WHEELHOUSE),
        },
        "limits": {"cpu_quota": "100%", "memory_max": "1G", "timeout_seconds": 900},
        "tooling": {"name": "cripta-devtest-launcher", "schema": 1,
                    "runner": "operations/infrastructure/dev_test_runner.py",
                    "snapshot_manifest_sha256": _sha256(staged / "snapshot.json")},
    }
    _json(run_dir / "manifest.json", manifest)
    _chown_tree(run_dir)
    command = [
        "systemd-run", "--system", "--no-block", "--collect", "--unit=" + unit,
        "--uid=" + str(ACTOR), "--gid=" + str(GROUP),
    ]
    for prop in _systemd_properties(run_dir):
        command.append("--property=" + prop)
    command.extend((
        "--setenv=DEV_TEST_SANDBOX_ROOT=/data/cripta/research/devtest/dev-env-001",
        "--setenv=DEV_TEST_SANDBOX_PGROOT=" + str(PROD_PG),
        "--setenv=DEV_TEST_SANDBOX_CANDIDATE=" + str(PROD_CANDIDATE),
        "--setenv=DEV_TEST_SANDBOX_WHEELHOUSE=/data/cripta/research/devtest/dev-env-001/wheelhouse",
    ))
    command.extend((str(TRUSTED), "child", "--run-id", run_id))
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
    if result.returncode:
        manifest["state"] = "LAUNCH_FAILED"
        manifest["launch_output"] = (result.stdout + result.stderr)[-2000:]
        _json(run_dir / "manifest.json", manifest)
        _release_lock(run_id)
        raise RunnerBlocked("SYSTEMD_LAUNCH_FAILED")
    return run_id


def _candidate_command(payload: Path, profile: str) -> list[str]:
    if PROFILES[profile]["kind"] == "pg16":
        candidate = PROD_CANDIDATE / HISTORICAL
        return [
            str(candidate / ".venv/bin/python"),
            str(candidate / "operations/infrastructure/p90_causal_pg16_testenv.py"),
            "--candidate-archive", "--expected-commit", HISTORICAL,
        ]
    if PROFILES[profile]["kind"] == "source_profile":
        return ["/usr/bin/python3", *PROFILES[profile]["command"]]
    return [
        "/usr/bin/python3",
        str(payload / "operations/infrastructure/p90_causal_candidate_archive_865.py"),
        "--expected-commit", HISTORICAL, "--reviewed-main", REVIEWED_MAIN,
        "--existing-receipt", PRIOR_RECEIPT,
        "--directed-subject", str(PROD_CANDIDATE / "runs" / SUBJECT_NAME),
    ]


def child(run_id: str) -> int:
    _actor_only()
    _safe_run_id(run_id)
    run_dir = RUNS / run_id
    manifest_path = run_dir / "manifest.json"
    manifest = _read_json(manifest_path)
    profile = manifest.get("profile")
    if profile not in PROFILES:
        raise RunnerBlocked("PROFILE_NOT_ALLOWLISTED")
    payload = run_dir / "payload"
    _private_dir(run_dir, create=False)
    probe = _isolation_probe(run_dir, payload)
    _json(run_dir / "isolation.json", probe)
    started = _now()
    log = run_dir / "runner.log"
    command = _candidate_command(payload, profile)
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(run_dir / "home"),
        "TMPDIR": str(run_dir / "tmp"), "LANG": "C", "LC_ALL": "C",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_OPTIONAL_LOCKS": "0", "PIP_NO_INDEX": "1",
        "PIP_FIND_LINKS": str(WHEELHOUSE), "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PYTHONPATH": os.pathsep.join((str(payload), str(payload / "src"),
                                        str(payload / "operations" / "infrastructure"))),
    }
    (run_dir / "home").mkdir(mode=0o700, exist_ok=True)
    manifest["state"] = "RUNNING"
    manifest["pythonpath"] = [item for item in env["PYTHONPATH"].split(os.pathsep)]
    _json(manifest_path, manifest)
    timed_out = False
    try:
        with log.open("wb") as stream:
            result = subprocess.run(
                command, cwd=run_dir, env=env, stdout=stream, stderr=subprocess.STDOUT,
                check=False, timeout=900,
            )
    except subprocess.TimeoutExpired:
        timed_out = True
        result = subprocess.CompletedProcess(command, 124)
        log.open("ab").write(b"DEV_TEST_TIMEOUT=FAIL:RUNNER_TIMEOUT\n")
    output = log.read_text(encoding="utf-8", errors="replace")
    reason = "RUNNER_TIMEOUT" if timed_out else ""
    if timed_out:
        state, actual_failure = "TIMEOUT", None
    else:
        try:
            state, actual_failure, reason = _classify_control(profile, result.returncode, output)
        except RunnerBlocked as exc:
            state, actual_failure, reason = "FAIL", None, str(exc)
    receipt = {
        "schema": 1, "kind": "DEV_TEST_RECEIPT", "state": state,
        "run_id": run_id, "profile": profile, "source_commit": manifest["source_commit"],
        "source_tree": manifest["source_tree"], "candidate_commit": HISTORICAL,
        "reviewed_main": REVIEWED_MAIN, "actor": {"uid": ACTOR, "gid": GROUP},
        "hostname": manifest["hostname"], "started_at_utc": started,
        "finished_at_utc": _now(), "exit_code": result.returncode,
        "actual_failure": actual_failure,
        "expected_failure": PROFILES[profile].get("expected_failure"),
        "reason": reason,
        "progress_tokens": PROFILES[profile].get("progress_tokens", []),
        "progress_failure_must_differ_from": (
            PROFILES[profile].get("progress_failure_must_differ_from")
        ),
        "command": command, "cwd": str(run_dir), "environment_keys": sorted(env),
        "pythonpath": manifest["pythonpath"], "isolation": probe, "log": str(log),
        "log_sha256": _sha256(log), "resource_after": _resources(),
        "production_mutation": False, "release_evidence": False,
    }
    _json(run_dir / "receipt.json", receipt)
    manifest.update({
        "state": state,
        "finished_at_utc": receipt["finished_at_utc"],
        "exit_code": result.returncode,
        "receipt_sha256": _sha256(run_dir / "receipt.json"),
    })
    _json(manifest_path, manifest)
    _release_lock(run_id)
    return 0 if state in {"CONTROL_PASS", "PASS"} else 2


def status(run_id: str) -> dict:
    _safe_run_id(run_id)
    run_dir = RUNS / run_id
    result = {"run_id": run_id, "path": str(run_dir)}
    for name in ("manifest.json", "isolation.json", "receipt.json"):
        path = run_dir / name
        if path.is_file():
            result[name.removesuffix(".json")] = _read_json(path)
    manifest = result.get("manifest")
    if isinstance(manifest, dict):
        unit = manifest.get("systemd_unit")
        if isinstance(unit, str) and re.fullmatch(r"[a-z0-9:@._-]{1,128}", unit):
            try:
                probe = subprocess.run(
                    ["systemctl", "show", unit,
                     "--property=ActiveState,SubState,Result", "--value"],
                    capture_output=True, text=True, check=False, timeout=5,
                )
                result["unit_status"] = {
                    "returncode": probe.returncode,
                    "output": probe.stdout[-500:] if probe.returncode == 0 else "UNKNOWN",
                }
            except (OSError, subprocess.SubprocessError):
                result["unit_status"] = {"returncode": None, "output": "UNKNOWN"}
        result["reconciliation"] = (
            "TERMINAL_RECEIPT_PRESENT" if "receipt" in result else "RECONCILE_BEFORE_RETRY"
        )
    return result


def _owned_manifest(run_id: str, owner_id: str) -> tuple[Path, dict]:
    _root_only()
    _safe_run_id(run_id)
    owner = _owner_id(owner_id)
    run_dir = RUNS / run_id
    if run_dir.is_symlink() or not run_dir.is_dir():
        raise RunnerBlocked("RUN_NOT_FOUND")
    manifest = _read_json(run_dir / "manifest.json")
    if manifest.get("run_id") != run_id or manifest.get("owner_id") != owner:
        raise RunnerBlocked("RUN_OWNER_MISMATCH")
    return run_dir, manifest


def cancel(run_id: str, owner_id: str) -> None:
    run_dir, manifest = _owned_manifest(run_id, owner_id)
    if manifest.get("state") in TERMINAL_STATES:
        return
    unit = manifest.get("systemd_unit")
    if not isinstance(unit, str) or not re.fullmatch(r"[a-z0-9:@._-]{1,128}", unit):
        raise RunnerBlocked("RUN_UNIT_INVALID")
    result = subprocess.run(["systemctl", "stop", unit], capture_output=True,
                            text=True, check=False, timeout=30)
    if result.returncode:
        raise RunnerBlocked("RUN_CANCEL_FAILED")
    manifest.update({"state": "CANCELLED", "cancelled_at_utc": _now(),
                     "cancel_exit_code": result.returncode})
    _json(run_dir / "manifest.json", manifest)
    _release_lock(run_id)


def cleanup(run_id: str, owner_id: str) -> None:
    run_dir, manifest = _owned_manifest(run_id, owner_id)
    if manifest.get("state") not in TERMINAL_STATES:
        raise RunnerBlocked("RUN_NOT_TERMINAL")
    if (run_dir / "receipt.json").is_file() is False and manifest.get("state") != "CANCELLED":
        raise RunnerBlocked("RUN_RECEIPT_REQUIRED")
    _release_lock(run_id)
    if LOCK.exists():
        raise RunnerBlocked("RUN_LOCK_HELD")
    shutil.rmtree(run_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    stage_parser = sub.add_parser("stage")
    stage_parser.add_argument("--archive", required=True)
    stage_parser.add_argument("--manifest", required=True)
    sub.add_parser("prepare-fixture")
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--profile", choices=sorted(PROFILES), required=True)
    run_parser.add_argument("--snapshot", required=True)
    child_parser = sub.add_parser("child")
    child_parser.add_argument("--run-id", required=True)
    status_parser = sub.add_parser("status")
    status_parser.add_argument("--run-id", required=True)
    cancel_parser = sub.add_parser("cancel")
    cancel_parser.add_argument("--run-id", required=True)
    cancel_parser.add_argument("--owner-id", required=True)
    cleanup_parser = sub.add_parser("cleanup")
    cleanup_parser.add_argument("--run-id", required=True)
    cleanup_parser.add_argument("--owner-id", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "stage":
            print("STAGED=" + stage(args.archive, args.manifest), flush=True)
        elif args.command == "prepare-fixture":
            print("FIXTURE=" + prepare_fixture(), flush=True)
        elif args.command == "run":
            print("RUN_ID=" + launch(args.profile, args.snapshot), flush=True)
        elif args.command == "child":
            return child(args.run_id)
        elif args.command == "status":
            print(json.dumps(status(args.run_id), ensure_ascii=True, sort_keys=True), flush=True)
        elif args.command == "cancel":
            cancel(args.run_id, args.owner_id)
            print("CANCELLED=" + args.run_id, flush=True)
        elif args.command == "cleanup":
            cleanup(args.run_id, args.owner_id)
            print("CLEANED=" + args.run_id, flush=True)
        return 0
    except (RunnerBlocked, OSError, subprocess.SubprocessError) as exc:
        if args.command == "child":
            with contextlib.suppress(OSError, RunnerBlocked):
                _release_lock(args.run_id)
        print("DEV_TEST=FAIL:" + (str(exc) or type(exc).__name__), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

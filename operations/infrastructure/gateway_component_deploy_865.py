#!/usr/bin/python3
"""#865 scoped ENTRY_R06/Gateway installer, exact reviewed main.
Only the two account Consumers and Dashboard are coordinated cutover targets.
No global release, Strategy, gate, schema or Exchange mutation.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SOURCE = Path("/srv/cripta/source_checkout")
BASE = Path("/srv/cripta/components/gateway")
STATE = Path("/var/lib/cripta/release")
MARKER = STATE / "GATEWAY_COMPONENT_DEPLOY.json"
MANIFEST = "GATEWAY_COMPONENT_MANIFEST.json"
OPERATOR = Path("/usr/local/libexec/cripta-gateway-prearm")
UNIT = Path("/etc/systemd/system/cripta-dashboard.service")
PREARM_UNIT = Path("/etc/systemd/system/cripta-gateway-prearm@.service")
LOCK = Path("/run/lock/cripta-install-verified-release.lock")
BACKUP_ROOT = Path("/data/cripta/script_archive/release_backups")
GLOBAL = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
OBSERVER = Path("/srv/cripta/components/entry_observer/releases/"
                "bcfeb2860e88deb38e0fa113ef136901459b8f4a")
FINGERPRINT = "a669bcdde8ec24410e4efe98d65b0405a221203ff46215503f8051909cde31e3"
OLD_UNIT = "1f4b5d6c1c2f907b537ad8f76491cadd89b1672597500a8cf74b29f5db8e5d1f"
PATHS = (
    "src", "operations/dashboard",
    "operations/implementation/control_p90l90_real_v3_prearm.py",
    "operations/infrastructure/component_release_plan.py",
    "operations/infrastructure/gateway_component_deploy_865.py",
    "operations/infrastructure/gateway_prearm_operator.py",
    "operations/systemd/cripta-gateway-dashboard.service.in",
    "operations/systemd/cripta-gateway-prearm@.service.in",
)
UNITS = (
    "cripta-native-public-trade-source.service", "cripta-universal-entry-observer.service",
    "cripta-universal-exit-consumer.service", "cripta-universal-entry-consumer.service",
    "cripta-universal-entry-consumer@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-release-controller.service",
)


def need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError(reason)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def git(*args: str) -> bytes:
    return subprocess.check_output(["runuser", "-u", "cripta", "--", "git", "-C",
                                    str(SOURCE), *args], timeout=40)


def ctl(*args: str) -> bytes:
    return subprocess.check_output(["systemctl", *args], timeout=30)


def protected() -> dict[str, str]:
    return {unit: ctl("show", unit, "-p", "MainPID", "-p", "NRestarts",
                      "-p", "ExecMainStartTimestampMonotonic", "-p", "ActiveState",
                      "-p", "SubState").decode()
            for unit in UNITS} | {
        "global_root": str(Path("/srv/cripta/runtime/current").resolve()),
        "global_marker": digest((STATE / "INSTALLED_COMMIT").read_bytes()),
        "release_env": digest(Path("/etc/cripta/release.env").read_bytes()),
        "management_marker": digest((STATE / "MANAGEMENT_CONTROLLER_DEPLOY.json").read_bytes()),
    }


def sealed(row: dict[str, Any]) -> bytes:
    raw = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return json.dumps({**row, "seal_sha256": digest(raw)}, sort_keys=True).encode() + b"\n"


def fsync_parent(path: Path) -> None:
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path: Path, raw: bytes, gid: int, mode: int) -> None:
    pending = path.with_name(path.name + ".gateway-pending")
    with pending.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.chown(pending, 0, gid)
    pending.chmod(mode)
    pending.replace(path)
    fsync_parent(path)


def fingerprint(root: Path) -> str:
    records = []
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = Path(parent) / name
            s = p.lstat()
            rel = p.relative_to(root).as_posix()
            if stat.S_ISDIR(s.st_mode):
                kind, value = "D", ""
            elif stat.S_ISLNK(s.st_mode):
                kind, value = "L", os.readlink(p)
                need({"bin/python": "python3", "bin/python3": "/usr/bin/python3",
                      "bin/python3.12": "python3", "lib64": "lib"}.get(rel) == value,
                     "DEPENDENCY_LINK")
            else:
                need(stat.S_ISREG(s.st_mode), "DEPENDENCY_SPECIAL_FILE")
                kind, value = "F", digest(p.read_bytes())
            records.append((rel, kind, stat.S_IMODE(s.st_mode),
                            0 if kind == "D" else s.st_size, value))
    h = hashlib.sha256()
    for rel, kind, mode, size, value in sorted(records):
        h.update(f"{kind}\0{rel}\0{mode:o}\0{size}\0{value}\n".encode())
    return h.hexdigest()


def prepare(commit: str, tree: str, gid: int) -> tuple[Path, str]:
    root = BASE / "releases" / commit
    need(not root.exists(), "GATEWAY_RELEASE_ALREADY_EXISTS")
    for directory in (BASE, BASE / "releases"):
        directory.mkdir(exist_ok=True)
        os.chown(directory, 0, gid)
        directory.chmod(0o550)
    root.mkdir(mode=0o700)
    source_files = {}
    with tarfile.open(fileobj=io.BytesIO(git("archive", commit, *PATHS))) as archive:
        for member in archive:
            if member.isdir():
                continue
            need(member.isfile() and not member.name.startswith("/")
                 and ".." not in Path(member.name).parts, "GATEWAY_ARCHIVE_MEMBER")
            stream = archive.extractfile(member)
            need(stream is not None, "GATEWAY_ARCHIVE_READ")
            assert stream is not None
            raw = stream.read()
            blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
            need(git("rev-parse", commit + ":" + member.name).decode().strip() == blob,
                 "GATEWAY_ARCHIVE_GIT_BYTES")
            target = root / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            source_files[member.name] = digest(raw)
    need(fingerprint(OBSERVER / ".venv") == FINGERPRINT, "DEPENDENCY_ORIGIN_DRIFT")
    shutil.copytree(OBSERVER / ".venv", root / ".venv", symlinks=True)
    need(fingerprint(root / ".venv") == FINGERPRINT, "DEPENDENCY_COPY_DRIFT")
    for p in [root, *root.rglob("*")]:
        os.chown(p, 0, gid, follow_symlinks=False)
        if not p.is_symlink():
            p.chmod(0o550 if p.is_dir() or p.stat().st_mode & 0o111 else 0o440)
    # Use the actual pinned Python/closure, under the ordinary cripta actor.
    env = ["runuser", "-u", "cripta", "--", "env",
           "PYTHONPATH=" + str(root / "src") + ":" + str(root), "PYTHONNOUSERSITE=1",
           str(root / ".venv/bin/python"), "-B", "-c"]
    probe = (
        "import json,sys,importlib; from pathlib import Path; "
        "from bybit_workbench.gateway_live_components import tree_digest; "
        "r=Path(sys.argv[1]); "
        "importlib.import_module('operations.dashboard.app'); "
        "importlib.import_module('bybit_workbench.p90l90_real_prearm_evidence'); "
        "print(json.dumps(tree_digest(r,skip='GATEWAY_COMPONENT_MANIFEST.json')))"
    )
    tree_hash, count = json.loads(subprocess.check_output(
        [*env, probe, str(root)], cwd=root, timeout=45))
    manifest = sealed({
        "schema": "CRIPTA_GATEWAY_COMPONENT_V1", "source_commit": commit,
        "source_tree": tree, "global_cohort": GLOBAL, "source_files": source_files,
        "tree_sha256": tree_hash, "tree_entries": count,
        "dependency_origin": str(OBSERVER), "dependency_fingerprint": FINGERPRINT,
        "python_sha256": digest(Path("/usr/bin/python3").resolve().read_bytes()),
    })
    write(root / MANIFEST, manifest, gid, 0o440)
    subprocess.run([*env,
        "from pathlib import Path; from bybit_workbench.gateway_component_manifest "
        "import verify_manifest; import sys; "
        "verify_manifest(Path(sys.argv[1]),Path('/srv/cripta/source_checkout'))",
        str(root)], cwd=root, timeout=60, check=True)
    return root, digest(manifest)


ENTRY_POLICY_COMMIT = "bf5016070468c524246ac132fbc8fc8bafeada58"
ENTRY_POLICY_BASE = Path("/srv/cripta/components/entry_r06")
ENTRY_POLICY_ROOT = ENTRY_POLICY_BASE / "releases" / ENTRY_POLICY_COMMIT
ENTRY_POLICY_MANIFEST = "ENTRY_R06_POLICY_MANIFEST.json"
ENTRY_WORKER = "operations/connectivity/entry_r06_component_worker.py"
ENTRY_SCRIPT = "operations/connectivity/universal_entry_consumer.py"
ENTRY_SOURCE_PATHS = ("src", ENTRY_WORKER, ENTRY_SCRIPT)
ENTRY_UNITS = ("cripta-universal-entry-consumer.service",
               "cripta-universal-entry-consumer@ta-853ac5fcd58185697396d33cd57459fa.service")
ENTRY_UNIT_FILES = (Path("/etc/systemd/system/cripta-universal-entry-consumer.service"),
                    Path("/etc/systemd/system/cripta-universal-entry-consumer@.service"))
ENTRY_OLD_UNIT_SHA = ("abc734aedaf8184797be6da6ad66b19034fdc51679b9dc8b4f1a01bbdd3f975a",
                      "88254f8ee4cdfa00b2974b4b4dfe5be1200390ca7ce1fc8f957b95315b8de9df")


def prepare_entry_policy(gid: int, *, verifier_root: Path) -> Path:
    """Build the independent policy closure from exact Git objects only.

    Preparation never updates a live marker, global runtime or a loaded worker.
    A retained candidate is not activated merely because this function returns.
    """
    root = ENTRY_POLICY_ROOT
    need(not root.exists() and not root.is_symlink(), "R06_POLICY_RELEASE_ALREADY_EXISTS")
    for directory in (ENTRY_POLICY_BASE, ENTRY_POLICY_BASE / "releases"):
        directory.mkdir(exist_ok=True)
        need(directory.resolve() == directory and directory.is_dir(),
             "R06_POLICY_RELEASE_PARENT")
        os.chown(directory, 0, gid)
        directory.chmod(0o550)
    root.mkdir(mode=0o700)
    files: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(git("archive", ENTRY_POLICY_COMMIT, *ENTRY_SOURCE_PATHS))) as archive:
        for member in archive:
            if member.isdir():
                continue
            name = Path(member.name)
            need(member.isfile() and (name.parts[0] == "src" or member.name in ENTRY_SOURCE_PATHS)
                 and not name.is_absolute() and ".." not in name.parts and member.name not in files,
                 "R06_POLICY_ARCHIVE_MEMBER")
            stream = archive.extractfile(member)
            need(stream is not None, "R06_POLICY_ARCHIVE_READ")
            assert stream is not None
            raw = stream.read()
            blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
            need(git("rev-parse", ENTRY_POLICY_COMMIT + ":" + member.name).decode().strip()
                 == blob, "R06_POLICY_ARCHIVE_GIT_BYTES")
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            files[member.name] = digest(raw)
    need(fingerprint(OBSERVER / ".venv") == FINGERPRINT, "ENTRY_DEPENDENCY_ORIGIN_DRIFT")
    shutil.copytree(OBSERVER / ".venv", root / ".venv", symlinks=True)
    need(fingerprint(root / ".venv") == FINGERPRINT, "ENTRY_DEPENDENCY_COPY_DRIFT")
    for item in [root, *root.rglob("*")]:
        need(not item.is_symlink() or ".venv" in item.relative_to(root).parts,
             "R06_POLICY_UNEXPECTED_LINK")
        os.chown(item, 0, gid, follow_symlinks=False)
        if not item.is_symlink():
            item.chmod(0o550 if item.is_dir() or item.stat().st_mode & 0o111 else 0o440)
    code = (
        "import json,sys; from pathlib import Path; "
        "from bybit_workbench.gateway_live_components import tree_digest; "
        "print(json.dumps(tree_digest(Path(sys.argv[1]),skip=sys.argv[2])))"
    )
    tree_hash, count = json.loads(subprocess.check_output([
        "runuser", "-u", "cripta", "--", "env",
        "PYTHONPATH=" + str(verifier_root / "src"), "PYTHONNOUSERSITE=1",
        str(verifier_root / ".venv/bin/python"), "-B", "-c", code,
        str(root), ENTRY_POLICY_MANIFEST,
    ], cwd=verifier_root, timeout=60))
    write(root / ENTRY_POLICY_MANIFEST, sealed({
        "schema": "CRIPTA_ENTRY_R06_POLICY_V1", "source_commit": ENTRY_POLICY_COMMIT,
        "source_tree": git("rev-parse", ENTRY_POLICY_COMMIT + "^{tree}").decode().strip(),
        "consumer_cohort": GLOBAL, "owner": "ENTRY_R06", "financial_authority": False,
        "source_files": files, "tree_sha256": tree_hash, "tree_entries": count,
    }), gid, 0o440)
    return root


def candidate_probe(root: Path, expression: str, *, imports: str = "") -> dict[str, Any]:
    program = ("import json; from pathlib import Path; "
               "from bybit_workbench.gateway_release_probe import "
               "safety_snapshot, compatibility_snapshot; "
               "from bybit_workbench.gateway_component_manifest import effective_units; "
               + imports + "print(json.dumps(" + expression + ",sort_keys=True))")
    raw = subprocess.check_output(["runuser", "-u", "cripta", "--", "env",
        "PYTHONPATH=" + str(root / "src") + ":" + str(root), "PYTHONNOUSERSITE=1",
        str(root / ".venv/bin/python"), "-B", "-c", program], cwd=root, timeout=80)
    return dict(json.loads(raw))


def safety_equal(before: dict[str, Any], after: dict[str, Any]) -> None:
    # Every snapshot independently checks freshness. Only timestamps advance.
    def stable(row: dict[str, Any]) -> dict[str, Any]:
        return {k: ({label: {a: b for a, b in v.items() if a != "observed_at"}
                     for label, v in value.items()}
                    if k in ("signed", "consumers", "status") else value)
                for k, value in row.items() if k != "checked_at"}
    need(stable(before) == stable(after), "GATEWAY_FINANCIAL_STATE_DRIFT")


def old_dashboard_loaded() -> None:
    """Wait for real post-restart exec/health, not systemd's Type=simple start ack."""
    current = Path("/srv/cripta/runtime/current")
    expected = [str(current / ".venv/bin/python"), str(current / "operations/dashboard/app.py")]
    need(digest(UNIT.read_bytes()) == OLD_UNIT, "ROLLBACK_DASHBOARD_UNIT_BYTES")
    need(not any(p.exists() or p.is_symlink() for p in (MARKER, OPERATOR, PREARM_UNIT)),
         "ROLLBACK_NEW_ENTRYPOINT_REMAINS")

    def properties() -> dict[str, str]:
        return dict(line.split("=", 1) for line in ctl(
            "show", "cripta-dashboard.service", "-p", "MainPID", "-p", "ActiveState",
            "-p", "SubState", "-p", "NeedDaemonReload", "-p", "ExecStart", "-p", "NRestarts"
        ).decode().splitlines() if "=" in line)

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 20
    while True:
        props = properties()
        need(props["NeedDaemonReload"] == "no" and
             "argv[]=" + " ".join(expected) + " ;" in props["ExecStart"],
             "ROLLBACK_DASHBOARD_UNIT_IDENTITY")
        need(props["NRestarts"] == "0", "ROLLBACK_DASHBOARD_RESTART_LOOP")
        pid = int(props["MainPID"])
        if pid > 0 and props["ActiveState"] == "active" and props["SubState"] == "running":
            try:
                proc = Path("/proc") / str(pid)
                start = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
                actual = (proc / "cmdline").read_bytes().split(b"\0")
                if ([s.decode() for s in actual if s] == expected
                        and (proc / "cwd").resolve() == current.resolve()):
                    with opener.open("http://127.0.0.1:8765/healthz", timeout=2) as response:
                        healthy = response.status == 200 and json.loads(
                            response.read(4096)) == {"status": "ok"}
                    if (healthy and properties() == props and
                            (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == start):
                        need(digest(UNIT.read_bytes()) == OLD_UNIT,
                             "ROLLBACK_DASHBOARD_UNIT_BYTES")
                        need(not any(p.exists() or p.is_symlink()
                                     for p in (MARKER, OPERATOR, PREARM_UNIT)),
                             "ROLLBACK_NEW_ENTRYPOINT_REMAINS")
                        return
            except (OSError, ValueError, IndexError):
                # A just-started Type=simple process may not have exec'd Python yet.
                # No relaxed predicate, extra restart, or fabricated readiness.
                pass
        need(time.monotonic() < deadline, "ROLLBACK_DASHBOARD_IDENTITY_OR_HEALTH")
        time.sleep(0.25)


# Prepare and verify both candidates before touching any active binding.
# Once the first activation is attempted, even a partial failure must enter
# the reverse recovery sequence. Never report the original error as success.
UPDATE_PREPARE = (
    "PRECHECK", "PREPARE_ENTRY", "PREPARE_GATEWAY", "VERIFY_BOTH_CANDIDATES",
)
UPDATE_ACTIVATE = (
    "ACTIVATE_ENTRY", "ACTIVATE_GATEWAY", "DAEMON_RELOAD", "RESTORE_SERVICE_STATE",
    "VERIFY_INSTALLED_IDENTITIES", "VERIFY_LOADED_IDENTITIES", "VERIFY_GATEWAY",
    "COMMIT_RELEASE",
)
UPDATE_ROLLBACK = (
    "ROLLBACK_GATEWAY", "ROLLBACK_ENTRY", "RESTORE_UNITS_MARKERS_OPERATOR",
    "DAEMON_RELOAD", "RESTORE_SERVICE_STATE", "VERIFY_PREVIOUS_IDENTITIES",
)


def durable_update_record(journal: Path, event: str) -> None:
    """Append a bounded release-stage record, durable before moving forward."""
    need(event in {
        prefix + name + ":" + state
        for prefix, names in (("", UPDATE_PREPARE + UPDATE_ACTIVATE),
                              ("RECOVERY:", UPDATE_ROLLBACK))
        for name in names for state in ("BEGIN", "PASS", "FAIL")
    }, "GATEWAY_UPDATE_JOURNAL_EVENT")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
    fd = os.open(journal, flags, 0o600)
    with os.fdopen(fd, "ab") as handle:
        info = os.fstat(handle.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600,
             "GATEWAY_UPDATE_JOURNAL_METADATA")
        handle.write(json.dumps({"at": datetime.now(UTC).isoformat(),
                                 "event": event}, sort_keys=True).encode() + b"\n")
        handle.flush()
        os.fsync(handle.fileno())
    directory_fd = os.open(journal.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def coordinated_update(
    *, forward: dict[str, Callable[[], None]],
    reverse: dict[str, Callable[[], None]],
    record: Callable[[str], None],
) -> None:
    """Transaction ordering for the scoped update adapter.

    The adapter owns immutable artifact verification, a durable journal and
    real identity/safety probes. The coordinator has no financial operation.
    A rollback failure is distinct from the original activation failure.
    """
    need(set(forward) == set(UPDATE_PREPARE + UPDATE_ACTIVATE)
         and set(reverse) == set(UPDATE_ROLLBACK), "GATEWAY_UPDATE_STEP_SET")

    def run(name: str, callback: Callable[[], None], prefix: str) -> None:
        record(prefix + name + ":BEGIN")
        try:
            callback()
            record(prefix + name + ":PASS")
        except BaseException as exc:
            try:
                record(prefix + name + ":FAIL")
            except BaseException as journal_error:
                raise BaseExceptionGroup("GATEWAY_UPDATE_JOURNAL_FAILED",
                                         [exc, journal_error]) from exc
            raise

    for name in UPDATE_PREPARE:
        run(name, forward[name], "")
    try:
        for name in UPDATE_ACTIVATE:
            run(name, forward[name], "")
    except BaseException as original:
        errors: list[BaseException] = [original]
        # All restoration steps are attempted even if an earlier one fails.
        for name in UPDATE_ROLLBACK:
            # A failed journal must never suppress an actual recovery action.
            prefix = "RECOVERY:" + name + ":"
            try:
                record(prefix + "BEGIN")
            except BaseException as recovery:
                recovery.add_note("GATEWAY_UPDATE_ROLLBACK:" + name + ":JOURNAL_BEGIN")
                errors.append(recovery)
            outcome = "PASS"
            try:
                reverse[name]()
            except BaseException as recovery:
                recovery.add_note("GATEWAY_UPDATE_ROLLBACK:" + name + ":ACTION")
                errors.append(recovery)
                outcome = "FAIL"
            try:
                record(prefix + outcome)
            except BaseException as recovery:
                recovery.add_note("GATEWAY_UPDATE_ROLLBACK:" + name + ":JOURNAL_" + outcome)
                errors.append(recovery)
        if len(errors) > 1:
            raise BaseExceptionGroup("GATEWAY_UPDATE_ROLLBACK_UNVERIFIED", errors) from original
        raise


ENTRY_POLICY_ACTIVE = ENTRY_POLICY_BASE / "current"
ENTRY_POLICY_DEPLOY = STATE / "ENTRY_R06_POLICY_DEPLOY.json"
PAIR_IMPORTS = (
    "from bybit_workbench.gateway_live_components import "
    "build_r06_pair_receipt, observe_components; "
    "from bybit_workbench.gateway_component_manifest import verify_manifest, inspect_gateway; "
    "from bybit_workbench.gateway_release_probe import "
    "r06_baseline_snapshot, r06_candidate_source_snapshot, r06_preservation_snapshot; "
)


def read_prior_binding(path: Path, gid: int, mode: int) -> bytes:
    info = path.lstat()
    need(path.resolve() == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
         and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, gid, mode),
         "GATEWAY_UPDATE_PRIOR_METADATA:" + str(path))
    return path.read_bytes()


def verify_existing_gateway(root: Path) -> dict[str, Any]:
    """Verify prior closure and effective/loaded identities, not new main parity."""
    imports = (
        "from bybit_workbench.gateway_component_manifest import "
        "verify_manifest, checked_seal, validate_deploy; "
        "from bybit_workbench.gateway_live_components import check_loaded; "
    )
    expression = (
        "(lambda row, vm: (validate_deploy(row,Path(" + repr(str(root)) + "),vm[1]),"
        "check_loaded(unit='cripta-dashboard.service',root=Path(" + repr(str(root)) + "),"
        "script='operations/dashboard/app.py',cohort=" + repr(GLOBAL) + ",component=None,"
        "pythonpath=" + repr(str(root / "src") + ":" + str(root)) + ","
        "argv_prefix=" + repr([str(root / ".venv/bin/python"), "-B",
                              str(root / "operations/dashboard/app.py")]) + ","
        "command_prefix=" + repr([str(root / ".venv/bin/python"), "-B",
                                 str(root / "operations/dashboard/app.py")]) + "))[1])"
        "(checked_seal(Path(" + repr(str(MARKER)) + ").read_bytes()),"
        "verify_manifest(Path(" + repr(str(root)) + "),Path(" + repr(str(SOURCE)) + ")))"
    )
    return candidate_probe(root, expression, imports=imports)


def wait_gateway_binding(root: Path) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while True:
        try:
            loaded = verify_existing_gateway(root)
            with opener.open("http://127.0.0.1:8765/healthz", timeout=2) as response:
                need(response.status == 200 and json.loads(response.read(4096))
                     == {"status": "ok"}, "GATEWAY_UPDATE_HEALTH")
            need(verify_existing_gateway(root) == loaded, "GATEWAY_UPDATE_PROCESS_CHANGED")
            return loaded
        except (OSError, subprocess.CalledProcessError, RuntimeError, ValueError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def prearm_idle() -> None:
    for action in ("check", "evidence"):
        unit = "cripta-gateway-prearm@" + action + ".service"
        properties = dict(line.split("=", 1) for line in ctl(
            "show", unit, "-p", "ActiveState", "-p", "MainPID").decode().splitlines())
        need(properties.get("ActiveState") in ("inactive", "failed")
             and properties.get("MainPID") == "0", "GATEWAY_UPDATE_PREARM_BUSY:" + unit)


def pair_receipt(root: Path, *, candidate: bool = False,
                 receipts: dict[str, Any] | None = None) -> dict[str, Any]:
    identities = ("None" if candidate else "observe_components()" if receipts is None else
                  "observe_components(entry_receipts=json.loads(" + repr(json.dumps(receipts)) + "))")
    expression = (
        "(lambda vm: build_r06_pair_receipt(source=Path(" + repr(str(SOURCE)) + "),"
        "gateway_root=Path(" + repr(str(root)) + "),gateway_files=vm[0]['source_files'],"
        "gateway_manifest_sha256=vm[1],consumers=" + identities + ","
        "contract=json.loads((Path(" + repr(str(root)) + ")/"
        "'src/bybit_workbench/gateway_compatibility_865.json').read_text())"
        "['entry_r06_policy']))(verify_manifest(Path(" + repr(str(root)) + "),"
        "Path(" + repr(str(SOURCE)) + ")))"
    )
    return candidate_probe(root, expression, imports=PAIR_IMPORTS)


def entry_unit_candidate(old: bytes, index: int) -> bytes:
    """Only the pinned executable root/import path changes, not account scope."""
    need(digest(old) == ENTRY_OLD_UNIT_SHA[index], "ENTRY_PREVIOUS_UNIT_DRIFT")
    text = old.decode()
    legacy = "/srv/cripta/runtime/current"
    root = str(ENTRY_POLICY_ROOT)
    pairs = {
        "WorkingDirectory=" + legacy: "WorkingDirectory=" + root,
        "Environment=PYTHONPATH=" + legacy + "/src:" + legacy +
        "/.venv/lib/python3.12/site-packages":
            "Environment=PYTHONPATH=" + root + "/src:" + root +
            "\nEnvironment=PYTHONDONTWRITEBYTECODE=1\nEnvironment=PYTHONNOUSERSITE=1",
        "ExecStart=" + legacy + "/.venv/bin/python " + legacy + "/" + ENTRY_SCRIPT:
            "ExecStart=" + root + "/.venv/bin/python -B " + root + "/" + ENTRY_WORKER,
    }
    for source, target in pairs.items():
        need(text.count(source) == 1, "ENTRY_UNIT_TEMPLATE_DRIFT")
        text = text.replace(source, target, 1)
    need(legacy not in text, "ENTRY_UNIT_LEGACY_PATH_REMAINS")
    return text.encode()


def _unit_state(unit: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in ctl(
        "show", unit, "-p", "MainPID", "-p", "ActiveState", "-p", "SubState",
        "-p", "NRestarts").decode().splitlines())


def _stop_entry_pair() -> None:
    errors: list[BaseException] = []
    for unit in ENTRY_UNITS:
        try:
            state = _unit_state(unit)
            if state.get("MainPID") != "0" or state.get("ActiveState") != "inactive":
                ctl("stop", unit)
            stopped = _unit_state(unit)
            need(stopped.get("MainPID") == "0" and stopped.get("ActiveState") == "inactive",
                 "ENTRY_PAIR_STOP_UNVERIFIED:" + unit)
        except BaseException as exc:
            errors.append(exc)
    if errors:
        raise BaseExceptionGroup("ENTRY_PAIR_STOP_FAILED", errors)


def collect_entry_receipts() -> dict[str, Any]:
    """Journal is the real process's evidence, joined to current PID/start ticks.

    Root reads journal metadata; Gateway only reads the later root-owned seal.
    No access-group or service privilege expansion is necessary.
    """
    deadline = time.monotonic() + 30
    result: dict[str, Any] = {}
    for owner, unit in zip(("MAIN_CONSUMER", "SUB_CONSUMER"), ENTRY_UNITS, strict=True):
        while True:
            state = _unit_state(unit)
            pid = int(state.get("MainPID", "0"))
            need(state.get("ActiveState") == "active" and state.get("SubState") == "running"
                 and state.get("NRestarts") == "0" and pid > 0,
                 "ENTRY_PAIR_PROCESS_NOT_RUNNING:" + unit)
            ticks = int((Path("/proc") / str(pid) / "stat").read_text()
                        .rsplit(")", 1)[1].split()[19])
            raw = subprocess.check_output(["journalctl", "-b", "-u", unit,
                "_PID=" + str(pid), "--no-pager", "-o", "json",
                "--output-fields=MESSAGE,_PID,_UID,_SYSTEMD_UNIT"], timeout=5)
            matches = []
            for line in raw.splitlines():
                row = json.loads(line)
                message = row.get("MESSAGE")
                if (row.get("_PID") != str(pid) or row.get("_UID") != "107"
                        or row.get("_SYSTEMD_UNIT") != unit or not isinstance(message, str)
                        or not message.startswith("ENTRY_R06_LOADED ")):
                    continue
                proof = json.loads(message.removeprefix("ENTRY_R06_LOADED "))
                if proof.get("pid") == pid and proof.get("start_ticks") == ticks:
                    matches.append(proof)
            if matches:
                need(len(matches) == 1 and _unit_state(unit) == state,
                     "ENTRY_PAIR_PROCESS_RECEIPT_AMBIGUOUS:" + unit)
                result[owner] = matches[0]
                break
            need(time.monotonic() < deadline, "ENTRY_PAIR_LOAD_RECEIPT_TIMEOUT:" + unit)
            time.sleep(0.25)
    return result


def legacy_entry_identity(root: Path) -> dict[str, Any]:
    """Observe the original exact systemd/root/argv plus fresh import resolution.

    Old executables have no in-process receipt; do not relabel this legacy
    proof as a new loaded policy. Both original units and code must be retained.
    """
    global_root = Path("/srv/cripta/runtime/releases") / GLOBAL
    current = Path("/srv/cripta/runtime/current")
    need(current.resolve() == global_root, "ENTRY_LEGACY_GLOBAL_ROOT")
    imports = "from bybit_workbench.gateway_live_components import check_loaded; "
    expressions = {}
    for owner, unit in zip(("MAIN_CONSUMER", "SUB_CONSUMER"), ENTRY_UNITS, strict=True):
        argv = [str(current / ".venv/bin/python"), str(current / ENTRY_SCRIPT)]
        if owner == "SUB_CONSUMER":
            argv.append("--sub-account=ta-853ac5fcd58185697396d33cd57459fa")
        expressions[owner] = ("check_loaded(unit=" + repr(unit) +
            ",root=Path(" + repr(str(global_root)) + "),script=" + repr(ENTRY_SCRIPT) +
            ",cohort=" + repr(GLOBAL) + ",component=None,pythonpath=" +
            repr(str(current / "src") + ":" +
                 str(current / ".venv/lib/python3.12/site-packages")) +
            ",argv_prefix=" + repr(argv) + ",command_prefix=" + repr(argv) + ")")
    expression = "{" + ",".join(repr(k) + ":" + v for k,v in expressions.items()) + "}"
    live = candidate_probe(root, expression, imports=imports)
    paths = (
        "src/bybit_workbench/universal_entry/r06_financial_promotion.py",
        "src/bybit_workbench/universal_entry/p90l90_real_source_compatibility.py",
        ENTRY_SCRIPT,
    )
    files = {}
    for name in paths:
        raw = git("show", GLOBAL + ":" + name)
        need((global_root / name).read_bytes() == raw, "ENTRY_LEGACY_BYTES:" + name)
        files[name] = digest(raw)
    program = """import hashlib,json
from pathlib import Path
from bybit_workbench.universal_entry import r06_financial_promotion as p
from bybit_workbench.universal_entry import p90l90_real_source_compatibility as c
print(json.dumps({Path(m.__file__).resolve().as_posix():
                  hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest() for m in (p,c)}))
"""
    actual = json.loads(subprocess.check_output(["runuser", "-u", "cripta", "--", "env",
        "PYTHONPATH=" + str(current / "src") + ":" +
        str(current / ".venv/lib/python3.12/site-packages"), "PYTHONNOUSERSITE=1",
        str(current / ".venv/bin/python"), "-B", "-c", program], cwd=global_root, timeout=20))
    need(actual == {str(global_root / path): files[path] for path in paths[:2]},
         "ENTRY_LEGACY_IMPORT_RESOLUTION")
    return {"processes": live, "source_files": files, "module_resolution": actual,
            "proof_kind": "LEGACY_PINNED_PROCESS_AND_FRESH_IMPORT_RESOLUTION"}


def untouched_snapshot() -> dict[str, str]:
    result = {k: v for k,v in protected().items() if k not in ENTRY_UNITS}
    for unit in ("cripta-private-runtime.service",
                 "cripta-private-runtime@ta-853ac5fcd58185697396d33cd57459fa.service",
                 "cripta-lifecycle-supervisor.service", "cripta-position-supervisor.service",
                 "cripta-safety-observer.service", "cripta-universal-exit-shadow.service"):
        result[unit] = ctl("show", unit, "-p", "MainPID", "-p", "NRestarts",
                           "-p", "ExecMainStartTimestampMonotonic", "-p", "ActiveState",
                           "-p", "SubState").decode()
    return result


def verify_fresh_pair_backup() -> None:
    path = Path("/srv/cripta/components/market_source/.owner-controller-865-v2/"
                "component_release_market_source_transition.py")
    need(path.resolve() == path and digest(path.read_bytes()) ==
         "43fec5ea0344138719aa1a117da73d155627bba7330ef957bc81ba8f33be3779",
         "ENTRY_GATEWAY_BACKUP_HELPER_DRIFT")
    import sys
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(path.parent))
    try:
        rail = importlib.import_module("component_release_market_source_transition")
    finally:
        sys.path.pop(0)
    need(Path(rail.__file__).resolve() == path, "ENTRY_GATEWAY_BACKUP_HELPER_IMPORT")
    rail._verify_fresh_backup()


def verify_entry_candidate_imports() -> dict[str, Any]:
    """Import-only test of both policy call bindings under the staged interpreter."""
    program = (
        "import json; from pathlib import Path; "
        "from operations.connectivity import entry_r06_component_worker as adapter,"
        "universal_entry_consumer as worker; "
        "from bybit_workbench.universal_entry import "
        "r06_financial_promotion as promotion,p90l90_real_source_compatibility as compatibility; "
        "print(json.dumps(adapter.loaded_receipt(Path(" + repr(str(ENTRY_POLICY_ROOT)) +
        "),worker,promotion,compatibility),sort_keys=True))"
    )
    raw = subprocess.check_output(["runuser", "-u", "cripta", "--", "env",
        "CRIPTA_RELEASE_COMMIT=" + GLOBAL,
        "PYTHONPATH=" + str(ENTRY_POLICY_ROOT / "src") + ":" + str(ENTRY_POLICY_ROOT),
        "PYTHONNOUSERSITE=1", str(ENTRY_POLICY_ROOT / ".venv/bin/python"),
        "-B", "-c", program], cwd=ENTRY_POLICY_ROOT, timeout=30)
    result = dict(json.loads(raw))
    need(result.get("root") == str(ENTRY_POLICY_ROOT)
         and result.get("component_commit") == ENTRY_POLICY_COMMIT
         and result.get("cohort") == GLOBAL, "ENTRY_CANDIDATE_IMPORT_IDENTITY")
    return result


def validate_preservation(before: dict[str, Any], after: dict[str, Any]) -> None:
    for key in ("session", "bridges", "registrations", "counts", "gates"):
        need(before[key] == after[key], "ENTRY_PRESERVATION_DRIFT:" + key)
    need(len(before["observer"]) == len(after["observer"]) == 2,
         "ENTRY_PRESERVATION_OBSERVER_COUNT")
    for old, new in zip(before["observer"], after["observer"], strict=True):
        need(old[:9] == new[:9] and tuple(new[9:11]) >= tuple(old[9:11])
             and new[11] >= old[11], "ENTRY_PRESERVATION_OBSERVER_CURSOR")
        if tuple(new[9:11]) == tuple(old[9:11]):
            need(new[12] == old[12], "ENTRY_PRESERVATION_OBSERVER_EXEC_ID")
    need(len(before["promotion"]) == len(after["promotion"]) == 2,
         "ENTRY_PRESERVATION_PROMOTION_COUNT")
    for old, new in zip(before["promotion"], after["promotion"], strict=True):
        need(old[:5] == new[:5] and old[9] == new[9] == GLOBAL
             and new[10] == "DISARMED_BASELINE", "ENTRY_PRESERVATION_PROMOTION_IDENTITY")
        if new[5] == old[5]:
            need(tuple(new[6:8]) >= tuple(old[6:8]) and new[8] >= old[8],
                 "ENTRY_PRESERVATION_PROMOTION_CURSOR")
        else:
            need(new[5] == after["session"] and old[5] != before["session"],
                 "ENTRY_PRESERVATION_PROMOTION_SESSION")


def update_existing_pair(commit: str, tree: str, gid: int) -> None:
    """First independent R06 policy binding + existing Gateway update.

    The global source cohort is retained while both account consumers load
    the independently sealed policy. Only their normal disarmed loops may
    advance financial promotion baselines. No financial enable is performed.
    """
    gateway_targets = {UNIT: (0, 0o644), PREARM_UNIT: (0, 0o644),
                       OPERATOR: (0, 0o755), MARKER: (gid, 0o640)}
    entry_targets = {path: (0, 0o644) for path in ENTRY_UNIT_FILES}
    targets = {**gateway_targets, **entry_targets}
    state: dict[str, Any] = {}
    backup = BACKUP_ROOT / ("gateway-pair-865-" + commit)
    root = BASE / "releases" / commit

    def precheck() -> None:
        # This task's previous ENTRY owner is the existing global runtime;
        # a subsequent independent policy upgrade needs its own prior contract.
        need(not any(path.exists() or path.is_symlink()
                     for path in (ENTRY_POLICY_ACTIVE, ENTRY_POLICY_DEPLOY)),
             "GATEWAY_UPDATE_ENTRY_ALREADY_BOUND")
        need(not root.exists() and not ENTRY_POLICY_ROOT.exists(),
             "GATEWAY_UPDATE_CANDIDATE_ALREADY_EXISTS")
        originals = {path: read_prior_binding(path, owner_gid, mode)
                     for path, (owner_gid, mode) in targets.items()}
        previous = json.loads(originals[MARKER])
        previous_root = Path(previous["loaded_path"])
        need(previous.get("schema") == "CRIPTA_GATEWAY_DEPLOY_V2"
             and previous_root.parent == BASE / "releases"
             and re.fullmatch(r"[0-9a-f]{40}", previous_root.name) is not None
             and previous_root.name == previous.get("component_commit")
             and previous_root.name != commit and previous_root.resolve() == previous_root,
             "GATEWAY_UPDATE_PRIOR_IDENTITY")
        need(previous.get("seal_sha256") == json.loads(sealed({
            k: v for k, v in previous.items() if k != "seal_sha256"
        }))["seal_sha256"], "GATEWAY_UPDATE_PRIOR_SEAL")
        for path, key in ((UNIT, "dashboard_unit_sha256"),
                          (PREARM_UNIT, "prearm_unit_sha256"),
                          (OPERATOR, "operator_sha256")):
            need(digest(originals[path]) == previous[key], "GATEWAY_UPDATE_PRIOR_BYTES")
        prearm_idle()
        state["previous_loaded"] = wait_gateway_binding(previous_root)
        state["previous_root"] = previous_root
        state["originals"] = originals
        state["before"] = protected()
        need(state["before"]["global_root"].endswith("/" + GLOBAL)
             and "ActiveState=inactive" in state["before"]["cripta-release-controller.service"]
             and "MainPID=0" in state["before"]["cripta-release-controller.service"],
             "GATEWAY_UPDATE_PROTECTED_BASELINE")
        state["untouched"] = untouched_snapshot()
        state["legacy"] = legacy_entry_identity(previous_root)
        state["entry_units"] = {path: entry_unit_candidate(originals[path], i)
                                for i, path in enumerate(ENTRY_UNIT_FILES)}
        instances = ctl("list-units", "--all", "--plain", "--no-legend",
                        "cripta-universal-entry-consumer@*.service").decode()
        need({line.split()[0] for line in instances.splitlines() if line.strip()}
             == {ENTRY_UNITS[1]}, "ENTRY_UNEXPECTED_TEMPLATE_INSTANCE")
        for path, raw in originals.items():
            saved = backup / ("prior-" + path.name)
            write(saved, raw, 0, 0o600)
            need(saved.read_bytes() == raw, "GATEWAY_UPDATE_BACKUP_BYTES")
        write(backup / "prior.json", sealed({
            "files": {str(path): digest(raw) for path, raw in originals.items()},
            "entry_previous": GLOBAL, "gateway_previous": str(previous_root),
            "gateway_loaded": state["previous_loaded"], "protected": state["before"],
        }), 0, 0o600)
        write(backup / "entry-legacy.json", sealed(state["legacy"]), 0, 0o600)

    def prepare_entry() -> None:
        need(prepare_entry_policy(gid, verifier_root=state["previous_root"])
             == ENTRY_POLICY_ROOT, "R06_POLICY_PREPARED_ROOT")

    def prepare_gateway() -> None:
        prepared, state["manifest"] = prepare(commit, tree, gid)
        need(prepared == root, "GATEWAY_UPDATE_PREPARED_ROOT")
        state["dashboard"] = (root / "operations/systemd/cripta-gateway-dashboard.service.in"
                              ).read_text().replace("@GATEWAY_ROOT@", str(root)).encode()
        state["prearm"] = (root / "operations/systemd/cripta-gateway-prearm@.service.in"
                           ).read_text().replace("@GATEWAY_ROOT@", str(root)).encode()
        state["operator"] = (root / "operations/infrastructure/gateway_prearm_operator.py"
                             ).read_bytes()


    def verify_baseline(baseline: dict[str, Any]) -> None:
        need(baseline["read_only"] is True and baseline["consumer_cohort"] == GLOBAL
             and set(baseline["baselines"]) == {"MAIN", "SUB"}
             and baseline["policy_root"] == str(ENTRY_POLICY_ROOT)
             and baseline["gateway_policy_root"] == str(root)
             and baseline["policy_files"] == state["pair"]["compatibility"]["files"]
             and baseline["consumers"] == state["entry_receipts"]
             and all(row["source_session_id"] == state["durable_before"]["session"]
                     and datetime.fromisoformat(row["updated_at"]) >= state["started_at"]
                     for row in baseline["baselines"].values()),
             "GATEWAY_UPDATE_R06_BASELINE")

    def verify_candidates() -> None:
        state["candidate"] = pair_receipt(root, candidate=True)
        import_test = verify_entry_candidate_imports()
        need(import_test["manifest_sha256"] == state["candidate"]["entry_manifest_sha256"]
             and all(import_test["modules"][path]["sha256"] == sha
                     for path, sha in state["candidate"]["compatibility"]["files"].items()),
             "ENTRY_CANDIDATE_IMPORT_POLICY")
        write(backup / "entry-import-only.json", sealed(import_test), 0, 0o600)
        need(state["candidate"]["gateway_manifest_sha256"] == state["manifest"],
             "GATEWAY_UPDATE_PAIR_MANIFEST")
        source = candidate_probe(root, "r06_candidate_source_snapshot()", imports=PAIR_IMPORTS)
        need(source["read_only"] is True and source["consumer_cohort"] == GLOBAL
             and source["policy_files"] == state["candidate"]["compatibility"]["files"]
             and set(source["scopes"]) == {"MAIN", "SUB"}, "ENTRY_CANDIDATE_SOURCE")
        state["durable_before"] = candidate_probe(
            root, "r06_preservation_snapshot()", imports=PAIR_IMPORTS)
        need(all(row["source_session_id"] == state["durable_before"]["session"]
                 for row in source["scopes"].values()), "ENTRY_CANDIDATE_SESSION")
        state["safety"] = candidate_probe(root, "safety_snapshot()")
        write(backup / "pair-candidate.json", sealed(state["candidate"]), 0, 0o600)
        write(backup / "source-before.json", sealed(source), 0, 0o600)
        write(backup / "preservation-before.json", sealed(state["durable_before"]), 0, 0o600)
        unit_dir = backup / "candidate-units"
        unit_dir.mkdir(mode=0o700)
        write(unit_dir / UNIT.name, state["dashboard"], 0, 0o600)
        write(unit_dir / PREARM_UNIT.name, state["prearm"], 0, 0o600)
        for path, raw in state["entry_units"].items():
            write(unit_dir / path.name, raw, 0, 0o600)
        subprocess.run(["systemd-analyze", "verify", str(unit_dir / UNIT.name),
                        str(unit_dir / PREARM_UNIT.name),
                        *(str(unit_dir / p.name) for p in ENTRY_UNIT_FILES)],
                       check=True, timeout=30)
        verify_fresh_pair_backup()
        latest_safety = candidate_probe(root, "safety_snapshot()")
        safety_equal(state["safety"], latest_safety)
        state["safety"] = latest_safety
        write(backup / "safety-preactivation.json", sealed(latest_safety), 0, 0o600)
        need(protected() == state["before"], "GATEWAY_UPDATE_PROTECTED_DRIFT")
        prearm_idle()
        need(all(read_prior_binding(path, *targets[path]) == raw
                 and (backup / ("prior-" + path.name)).read_bytes() == raw
                 for path, raw in state["originals"].items()), "GATEWAY_UPDATE_PRIOR_DRIFT")

    def activate_entry() -> None:
        need(not any(path.exists() or path.is_symlink() for path in
                     (ENTRY_POLICY_ACTIVE, ENTRY_POLICY_DEPLOY)),
             "GATEWAY_UPDATE_ENTRY_RACE")
        state["entry_touched"] = True
        _stop_entry_pair()
        for path, raw in state["entry_units"].items():
            write(path, raw, 0, 0o644)
        pending = ENTRY_POLICY_ACTIVE.with_name("current.gateway-pending")
        pending.symlink_to(ENTRY_POLICY_ROOT)
        pending.replace(ENTRY_POLICY_ACTIVE)
        fsync_parent(ENTRY_POLICY_ACTIVE)

    def activate_gateway() -> None:
        state["gateway_touched"] = True
        prearm_idle()
        write(UNIT, state["dashboard"], 0, 0o644)
        write(PREARM_UNIT, state["prearm"], 0, 0o644)
        write(OPERATOR, state["operator"], 0, 0o755)

    def reload_manager() -> None:
        if state.get("gateway_touched") or state.get("entry_touched"):
            ctl("daemon-reload")

    def restore_service() -> None:
        if state.get("entry_touched"):
            state["started_at"] = datetime.now(UTC)
            for unit in ENTRY_UNITS:
                need(_unit_state(unit).get("MainPID") == "0", "ENTRY_START_DUPLICATE:" + unit)
                ctl("start", unit)
            if not state.get("rolling_back"):
                state["entry_receipts"] = collect_entry_receipts()
        if state.get("gateway_touched"):
            ctl("restart", "cripta-dashboard.service")

    def verify_installed() -> None:
        state["pair"] = pair_receipt(root, receipts=state["entry_receipts"])
        need(all(state["pair"][key] == state["candidate"][key] for key in
                 ("entry_manifest_sha256", "gateway_manifest_sha256", "compatibility")),
             "ENTRY_CANDIDATE_LOADED_DRIFT")
        need(state["pair"]["consumers"] == state["entry_receipts"], "ENTRY_RECEIPT_DRIFT")
        write(ENTRY_POLICY_DEPLOY, sealed(state["pair"]), gid, 0o640)
        need(all(p.read_bytes() == raw for p, raw in state["entry_units"].items()),
             "ENTRY_UNIT_DRIFT")
        need(UNIT.read_bytes() == state["dashboard"] and PREARM_UNIT.read_bytes() == state["prearm"]
             and OPERATOR.read_bytes() == state["operator"]
             and ENTRY_POLICY_ACTIVE.resolve() == ENTRY_POLICY_ROOT
             and ENTRY_POLICY_DEPLOY.read_bytes() == sealed(state["pair"])
             and pair_receipt(root) == state["pair"], "GATEWAY_UPDATE_INSTALLED_PAIR")
        compatibility = candidate_probe(root, "compatibility_snapshot()")
        stamp = datetime.fromisoformat(compatibility["checked_at"])
        effective = candidate_probe(root, "effective_units(Path(" + repr(str(root)) + "))")
        need(0 <= (datetime.now(UTC) - stamp).total_seconds() <= 30,
             "GATEWAY_UPDATE_COMPATIBILITY_STALE")
        write(MARKER, sealed({
            "schema": "CRIPTA_GATEWAY_DEPLOY_V2", "deployed_at": datetime.now(UTC).isoformat(),
            "effective_units": effective, "compatibility_receipt": compatibility,
            "safety_preflight": state["safety"],
            "release_env_sha256": state["before"]["release_env"],
            "component_commit": commit, "loaded_path": str(root),
            "manifest_sha256": state["manifest"], "operator_sha256": digest(state["operator"]),
            "dashboard_unit_sha256": digest(state["dashboard"]),
            "prearm_unit_sha256": digest(state["prearm"]),
            "backup": str(backup), "global_cohort": GLOBAL,
        }), gid, 0o640)

    def verify_loaded() -> None:
        state["loaded"] = wait_gateway_binding(root)
        result = candidate_probe(root, "(lambda r: {'unknown':r['unknown'],"
            "'gateway_loaded':r['gateway_loaded'],'gateway_commit':r['gateway_commit']})"
            "(inspect_gateway(source=Path(" + repr(str(SOURCE)) + "),head=" + repr(commit)
            + ",cohort=" + repr(GLOBAL) + "))", imports=PAIR_IMPORTS)
        need(not result["unknown"] and result["gateway_commit"] == commit
             and result["gateway_loaded"] == state["loaded"],
             "GATEWAY_UPDATE_LOADED_PAIR")
        need(untouched_snapshot() == state["untouched"], "GATEWAY_UPDATE_UNTOUCHED_DRIFT")

    def verify_gateway() -> None:
        prearm_idle()
        # B4 is a separate owner-authorized service gate after acceptance.
        state["after"] = candidate_probe(root, "safety_snapshot()")
        safety_equal(state["safety"], state["after"])
        state["baseline_after"] = candidate_probe(
            root, "r06_baseline_snapshot()", imports=PAIR_IMPORTS)
        verify_baseline(state["baseline_after"])
        state["durable_after"] = candidate_probe(root, "r06_preservation_snapshot()",
                                                 imports=PAIR_IMPORTS)
        validate_preservation(state["durable_before"], state["durable_after"])
        need(untouched_snapshot() == state["untouched"], "GATEWAY_UPDATE_PROTECTED_DRIFT")

    def commit_release() -> None:
        write(backup / "installed.json", MARKER.read_bytes(), 0, 0o600)
        write(backup / "entry-installed.json", ENTRY_POLICY_DEPLOY.read_bytes(), 0, 0o600)
        write(backup / "safety-after.json", sealed(state["after"]), 0, 0o600)
        write(backup / "baseline-after.json", sealed(state["baseline_after"]), 0, 0o600)
        write(backup / "loaded.json", sealed(state["loaded"]), 0, 0o600)
        write(backup / "entry-loaded.json", sealed(state["entry_receipts"]), 0, 0o600)
        write(backup / "preservation-after.json", sealed(state["durable_after"]), 0, 0o600)

    def rollback_gateway() -> None:
        state["rolling_back"] = True
        errors: list[BaseException] = []
        if state.get("gateway_touched"):
            for path, (owner_gid, mode) in gateway_targets.items():
                try:
                    path.with_name(path.name + ".gateway-pending").unlink(missing_ok=True)
                    raw = (backup / ("prior-" + path.name)).read_bytes()
                    need(raw == state["originals"][path], "GATEWAY_UPDATE_ROLLBACK_BACKUP")
                    write(path, raw, owner_gid, mode)
                except BaseException as exc:
                    exc.add_note("GATEWAY_UPDATE_RESTORE:" + str(path))
                    errors.append(exc)
        if errors:
            raise BaseExceptionGroup("GATEWAY_UPDATE_RESTORE_FILES", errors)

    def rollback_entry() -> None:
        if state.get("entry_touched"):
            _stop_entry_pair()
            for path in entry_targets:
                raw = (backup / ("prior-" + path.name)).read_bytes()
                need(raw == state["originals"][path], "ENTRY_ROLLBACK_BACKUP_DRIFT")
                path.with_name(path.name + ".gateway-pending").unlink(missing_ok=True)
                write(path, raw, 0, 0o644)
        if ENTRY_POLICY_ACTIVE.is_symlink():
            need(os.readlink(ENTRY_POLICY_ACTIVE) == str(ENTRY_POLICY_ROOT),
                 "GATEWAY_UPDATE_ROLLBACK_ENTRY_LINK")
            ENTRY_POLICY_ACTIVE.unlink()
            fsync_parent(ENTRY_POLICY_ACTIVE)
        need(not ENTRY_POLICY_ACTIVE.exists(), "GATEWAY_UPDATE_ROLLBACK_ENTRY_PATH")
        if ENTRY_POLICY_DEPLOY.exists():
            need(ENTRY_POLICY_DEPLOY.read_bytes() == sealed(state["pair"]),
                 "GATEWAY_UPDATE_ROLLBACK_ENTRY_MARKER")
            ENTRY_POLICY_DEPLOY.unlink()
            fsync_parent(ENTRY_POLICY_DEPLOY)
        ENTRY_POLICY_ACTIVE.with_name("current.gateway-pending").unlink(missing_ok=True)
        ENTRY_POLICY_DEPLOY.with_name(
            ENTRY_POLICY_DEPLOY.name + ".gateway-pending").unlink(missing_ok=True)

    def restore_bindings() -> None:
        need(all(read_prior_binding(path, *targets[path]) == raw
                 for path, raw in state["originals"].items()),
             "GATEWAY_UPDATE_ROLLBACK_BINDINGS")
        need(not any(path.exists() or path.is_symlink()
                     for path in (ENTRY_POLICY_ACTIVE, ENTRY_POLICY_DEPLOY)),
             "GATEWAY_UPDATE_ROLLBACK_ENTRY_REMAINS")

    def verify_previous() -> None:
        previous = state["previous_root"]
        loaded = wait_gateway_binding(previous)
        need(loaded["root"] == state["previous_loaded"]["root"]
             and loaded["cohort"] == GLOBAL, "GATEWAY_UPDATE_ROLLBACK_IDENTITY")
        restore_bindings()
        legacy = legacy_entry_identity(previous)
        need(legacy["source_files"] == state["legacy"]["source_files"]
             and legacy["module_resolution"] == state["legacy"]["module_resolution"],
             "ENTRY_ROLLBACK_LEGACY_BYTES")
        safety_equal(state["safety"], candidate_probe(root, "safety_snapshot()"))
        validate_preservation(state["durable_before"], candidate_probe(
            root, "r06_preservation_snapshot()", imports=PAIR_IMPORTS))
        need(untouched_snapshot() == state["untouched"], "GATEWAY_UPDATE_ROLLBACK_PROTECTED")
        write(backup / "entry-rollback-loaded.json", sealed(legacy), 0, 0o600)
        write(backup / "rollback-loaded.json", sealed(loaded), 0, 0o600)

    # Creating the audit directory does not alter any active binding.
    need(not backup.exists(), "GATEWAY_UPDATE_BACKUP_EXISTS")
    backup.mkdir(mode=0o700)
    forward = {
        "PRECHECK": precheck, "PREPARE_ENTRY": prepare_entry,
        "PREPARE_GATEWAY": prepare_gateway, "VERIFY_BOTH_CANDIDATES": verify_candidates,
        "ACTIVATE_ENTRY": activate_entry, "ACTIVATE_GATEWAY": activate_gateway,
        "DAEMON_RELOAD": reload_manager, "RESTORE_SERVICE_STATE": restore_service,
        "VERIFY_INSTALLED_IDENTITIES": verify_installed, "VERIFY_LOADED_IDENTITIES": verify_loaded,
        "VERIFY_GATEWAY": verify_gateway, "COMMIT_RELEASE": commit_release,
    }
    reverse = {
        "ROLLBACK_GATEWAY": rollback_gateway, "ROLLBACK_ENTRY": rollback_entry,
        "RESTORE_UNITS_MARKERS_OPERATOR": restore_bindings, "DAEMON_RELOAD": reload_manager,
        "RESTORE_SERVICE_STATE": restore_service, "VERIFY_PREVIOUS_IDENTITIES": verify_previous,
    }
    coordinated_update(forward=forward, reverse=reverse,
                       record=lambda event: durable_update_record(backup / "journal.jsonl", event))
    print("GATEWAY_PAIR_UPDATE_PASS", commit, state["manifest"], flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--update", action="store_true", help="update an existing Gateway pair")
    args = parser.parse_args()
    need(os.geteuid() == 0, "ROOT_ACTOR")
    need(all(re.fullmatch(r"[0-9a-f]{40}", x) for x in (args.commit, args.tree)),
         "GATEWAY_COMMIT_FORMAT")
    gid = int(importlib.import_module("grp").getgrnam("cripta").gr_gid)
    with LOCK.open("r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        need(git("rev-parse", "HEAD").decode().strip() == args.commit
             and git("rev-parse", args.commit + "^{tree}").decode().strip() == args.tree
             and git("ls-remote", "origin", "refs/heads/main").decode().split()[0] == args.commit
             and not git("status", "--porcelain=v1", "--untracked-files=all"),
             "GATEWAY_SOURCE_IDENTITY")
        if args.update:
            update_existing_pair(args.commit, args.tree, gid)
            return
        need(not any(p.exists() or p.is_symlink() for p in (MARKER, OPERATOR, PREARM_UNIT)),
             "GATEWAY_EXISTING_DEPLOYMENT")
        old = UNIT.read_bytes()
        need(digest(old) == OLD_UNIT, "DASHBOARD_OLD_UNIT_DRIFT")
        before = protected()
        for unit in UNITS[:-1]:
            fields = dict(line.split("=", 1) for line in before[unit].splitlines())
            need(fields["ActiveState"] == "active" and fields["SubState"] == "running"
                 and fields["NRestarts"] == "0" and int(fields["MainPID"]) > 0,
                 "GATEWAY_PROTECTED_WORKER:" + unit)
        need("ActiveState=inactive" in before["cripta-release-controller.service"]
             and "MainPID=0" in before["cripta-release-controller.service"]
             and before["global_root"].endswith("/" + GLOBAL), "PROTECTED_BASELINE")
        backup = Path("/data/cripta/script_archive/release_backups") / (
            "gateway-865-" + args.commit)
        backup.mkdir(mode=0o700)
        write(backup / "cripta-dashboard.service", old, 0, 0o600)
        write(backup / "before.json", json.dumps(before, sort_keys=True).encode(), 0, 0o600)
        root, manifest_hash = prepare(args.commit, args.tree, gid)
        dashboard = (root / "operations/systemd/cripta-gateway-dashboard.service.in").read_text()
        prearm = (root / "operations/systemd/cripta-gateway-prearm@.service.in").read_text()
        dashboard_raw = dashboard.replace("@GATEWAY_ROOT@", str(root)).encode()
        prearm_raw = prearm.replace("@GATEWAY_ROOT@", str(root)).encode()
        operator_raw = (root / "operations/infrastructure/gateway_prearm_operator.py").read_bytes()
        write(backup / "candidate-dashboard.service", dashboard_raw, 0, 0o600)
        write(backup / "candidate-prearm.service", prearm_raw, 0, 0o600)
        safety = candidate_probe(root, "safety_snapshot()")
        write(backup / "safety-before.json", sealed(safety), 0, 0o600)
        need(protected() == before, "PROTECTED_DRIFT_BEFORE_CUTOVER")
        cutover(root=root, commit=args.commit, gid=gid, old=old, backup=backup,
                manifest_hash=manifest_hash, dashboard_raw=dashboard_raw, prearm_raw=prearm_raw,
                operator_raw=operator_raw, before=before, safety=safety)


def cutover(*, root: Path, commit: str, gid: int, old: bytes, backup: Path,
            manifest_hash: str, dashboard_raw: bytes, prearm_raw: bytes, operator_raw: bytes,
            before: dict[str, str], safety: dict[str, Any],
            prior_files: dict[Path, bytes] | None = None,
            verify_prior: Callable[[], None] | None = None) -> None:
    # A caller updating an existing component must supply its complete,
    # independently verified rollback closure. Initial install is unchanged.
    targets = {UNIT: (0, 0o644), PREARM_UNIT: (0, 0o644),
               OPERATOR: (0, 0o755), MARKER: (gid, 0o640)}
    if prior_files is not None or verify_prior is not None:
        need(prior_files is not None and verify_prior is not None
             and set(prior_files) == set(targets), "GATEWAY_UPDATE_ROLLBACK_CONTRACT")
        assert prior_files is not None
        need(prior_files[UNIT] == old and all(
            path.is_file() and not path.is_symlink() and path.read_bytes() == raw
            for path, raw in prior_files.items()), "GATEWAY_UPDATE_BASELINE_DRIFT")
        for path, raw in prior_files.items():
            saved = backup / ("prior-" + path.name)
            write(saved, raw, 0, 0o600)
            need(digest(saved.read_bytes()) == digest(raw), "GATEWAY_UPDATE_BACKUP_DRIFT")
        write(backup / "prior-checksums.json", sealed({
            str(path): digest(raw) for path, raw in prior_files.items()
        }), 0, 0o600)
    try:
        write(UNIT, dashboard_raw, 0, 0o644)
        write(PREARM_UNIT, prearm_raw, 0, 0o644)
        write(OPERATOR, operator_raw, 0, 0o755)
        subprocess.run(["systemd-analyze", "verify", str(UNIT), str(PREARM_UNIT)],
                       check=True, timeout=30)
        ctl("daemon-reload")
        ctl("restart", "cripta-dashboard.service")
        compatibility = candidate_probe(root, "compatibility_snapshot()")
        stamp = datetime.fromisoformat(compatibility["checked_at"])
        need(0 <= (datetime.now(UTC) - stamp).total_seconds() <= 30,
             "GATEWAY_COMPATIBILITY_NOT_FRESH")
        effective = candidate_probe(root, "effective_units(Path(" + repr(str(root)) + "))")
        need(UNIT.read_bytes() == dashboard_raw and PREARM_UNIT.read_bytes() == prearm_raw,
             "GATEWAY_UNIT_BYTES_DRIFT")
        need(0 <= (datetime.now(UTC) - stamp).total_seconds() <= 30,
             "GATEWAY_COMPATIBILITY_EXPIRED_BEFORE_MARKER")
        write(MARKER, sealed({
            "schema": "CRIPTA_GATEWAY_DEPLOY_V2", "deployed_at": datetime.now(UTC).isoformat(),
            "effective_units": effective, "compatibility_receipt": compatibility,
            "safety_preflight": safety, "release_env_sha256": before["release_env"],
            "component_commit": commit,
            "loaded_path": str(root), "manifest_sha256": manifest_hash,
            "operator_sha256": digest(operator_raw),
            "dashboard_unit_sha256": digest(dashboard_raw),
            "prearm_unit_sha256": digest(prearm_raw),
            "backup": str(backup), "global_cohort": GLOBAL,
        }), gid, 0o640)
        subprocess.run(["runuser", "-u", "cripta", "--", str(OPERATOR), "check"],
                       timeout=90, check=True)
        after = candidate_probe(root, "safety_snapshot()")
        safety_equal(safety, after)
        write(backup / "safety-after.json", sealed(after), 0, 0o600)
        need(protected() == before, "PROTECTED_DRIFT_AFTER_CUTOVER")
        write(backup / "installed.json", MARKER.read_bytes(), 0, 0o600)
        print("GATEWAY_INSTALL_CHECK_PASS", commit, manifest_hash, flush=True)
    except BaseException:
        # The new component is retained as immutable forensic evidence.
        for path in targets:
            path.with_name(path.name + ".gateway-pending").unlink(missing_ok=True)
        if prior_files is None:
            write(UNIT, old, 0, 0o644)
            for path in (MARKER, OPERATOR, PREARM_UNIT):
                path.unlink(missing_ok=True)
        else:
            # Restore the previous immutable release, not the legacy baseline.
            # Publish its marker last, after the previous bindings are restored.
            for path, (owner_gid, mode) in targets.items():
                saved = backup / ("prior-" + path.name)
                need(saved.read_bytes() == prior_files[path], "GATEWAY_UPDATE_BACKUP_DRIFT")
                write(path, saved.read_bytes(), owner_gid, mode)
            need(all(path.read_bytes() == raw for path, raw in prior_files.items()),
                 "GATEWAY_UPDATE_ROLLBACK_BYTES")
        ctl("daemon-reload")
        ctl("restart", "cripta-dashboard.service")
        if prior_files is None:
            old_dashboard_loaded()
        else:
            assert verify_prior is not None
            verify_prior()
        safety_equal(safety, candidate_probe(root, "safety_snapshot()"))
        need(protected() == before, "ROLLBACK_PROTECTED_DRIFT")
        print("GATEWAY_ROLLBACK_VERIFIED", backup, flush=True)
        raise


if __name__ == "__main__":
    main()

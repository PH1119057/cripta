#!/usr/bin/python3
"""#865 scoped Gateway installer. Explicit root actor, exact reviewed main.
No global, management controller, trading worker, gate or financial mutation.
Rollback affects only the Dashboard unit and new Gateway entrypoints.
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
GLOBAL = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
OBSERVER = Path("/srv/cripta/components/entry_observer/releases/"
                "f77943c3695f4d297d11c2053f4a720ffad33522")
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


def write(path: Path, raw: bytes, gid: int, mode: int) -> None:
    pending = path.with_name(path.name + ".gateway-pending")
    with pending.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.chown(pending, 0, gid)
    pending.chmod(mode)
    pending.replace(path)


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


ENTRY_POLICY_COMMIT = "8928e599d8b778ea8223e1119bda27b828017b01"
ENTRY_POLICY_BASE = Path("/srv/cripta/components/entry_r06")
ENTRY_POLICY_ROOT = ENTRY_POLICY_BASE / "releases" / ENTRY_POLICY_COMMIT
ENTRY_POLICY_MANIFEST = "ENTRY_R06_POLICY_MANIFEST.json"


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
    with tarfile.open(fileobj=io.BytesIO(git("archive", ENTRY_POLICY_COMMIT, "src"))) as archive:
        for member in archive:
            if member.isdir():
                continue
            name = Path(member.name)
            need(member.isfile() and name.parts[0] == "src" and not name.is_absolute()
                 and ".." not in name.parts and member.name not in files,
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
    for item in [root, *root.rglob("*")]:
        need(not item.is_symlink(), "R06_POLICY_UNEXPECTED_LINK")
        os.chown(item, 0, gid)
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


def candidate_probe(root: Path, expression: str) -> dict[str, Any]:
    program = ("import json; from pathlib import Path; "
               "from bybit_workbench.gateway_release_probe import "
               "safety_snapshot, compatibility_snapshot; "
               "from bybit_workbench.gateway_component_manifest import effective_units; "
               "print(json.dumps(" + expression + ",sort_keys=True))")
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
        callback()
        record(prefix + name + ":PASS")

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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", required=True)
    parser.add_argument("--tree", required=True)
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

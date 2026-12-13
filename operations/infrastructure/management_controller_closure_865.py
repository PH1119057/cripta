#!/usr/bin/env python3
"""#865 B1: deploy and attest the four-file management closure, not a release.

No arguments. Root OS actor; Git reads as cripta. No DB access.
Read: sealed launcher manifest, immutable Git objects, old controller/unit,
systemd manager, technical neighbor snapshot. Write/create/rename/delete only:
controller dir and same-parent staging/rollback dirs, exact controller unit
and its atomic staging file, release marker, root-only backup/receipt.
No service starts/stops/restarts, no DB writes or trading/runtime changes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

SERVICE = "cripta-release-controller.service"
DIR = Path("/usr/local/libexec/cripta-release-controller")
UNIT = Path("/etc/systemd/system") / SERVICE
STATE = Path("/var/lib/cripta/release")
MARKER = STATE / "MANAGEMENT_CONTROLLER_DEPLOY.json"
SOURCE = Path("/srv/cripta/source_checkout")
BACKUPS = Path("/data/cripta/script_archive/release_backups")
LOCK = Path("/run/lock/cripta-install-verified-release.lock")
LAUNCH = Path("/usr/local/libexec/cripta-management-closure-v2-865")
# Fixed same-parent staging generation, not a second permanent controller.
# After atomic promotion this directory retains the complete legacy launcher.
LAUNCH_STAGE = LAUNCH.with_name(".cripta-management-closure-v3-stage")
# Retain the original v2 predecessor at LAUNCH_STAGE. V4 promotion has its
# own fixed staging path and journal; never overwrite a retained generation.
LAUNCH_STAGE_V4 = LAUNCH.with_name(".cripta-management-closure-v4-stage")
# DEV 50.7.3: one exact successor to the sealed V4 installer. Preserve V2/V3/V4
# histories; no new permanent controller or runtime permission.
LAUNCH_STAGE_V5 = LAUNCH.with_name(".cripta-management-closure-v5-stage")
_MIGRATION_ACTOR_PRIOR_UNIT_SHA256 = (
    "d37fabb215d771403bc6de0277c1937dac93d58c2e92b55ebee6ed250fb7ee48"
)
_MIGRATION_ACTOR_DELTA = (
    b"NoNewPrivileges=yes\n"
    b"# Preserve the approved migration actor on systemd 255 (owner decision #511).\n"
    b"AmbientCapabilities=CAP_SETUID\n"
)
SELF = "operations/infrastructure/management_controller_closure_865.py"
FILES = (
    ("operations/infrastructure/cripta-release-controller", DIR / "cripta-release-controller", 0o755),
    ("operations/infrastructure/release_controller_gate.py", DIR / "release_controller_gate.py", 0o644),
    ("operations/infrastructure/release_controller_github.py", DIR / "release_controller_github.py", 0o644),
    ("operations/systemd/" + SERVICE, UNIT, 0o644),
)
NAMES = frozenset(path.name for _, path, _ in FILES if path != UNIT)
RW = frozenset((
    "/srv/cripta/source_checkout", "/srv/cripta/runtime", "/srv/cripta/components",
    "/srv/cripta/dashboard-ui", "/data/cripta/research/tooling",
    "/data/cripta/script_archive/release_backups",
    "/data/cripta/datasets/raw/bybit_public_trades_daily_v1", STATE.as_posix(),
    "/var/lib/cripta/release-controller", "/etc/cripta", "/etc/systemd/system",
    "/usr/local/sbin", DIR.as_posix(), "/run/lock",
))
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
UNIT_FIELDS = (
    "Id", "ExecStart", "User", "Group", "ProtectSystem", "ReadWritePaths",
    "NoNewPrivileges", "WorkingDirectory", "ActiveState", "MainPID", "NRestarts",
    "FragmentPath", "DropInPaths", "NeedDaemonReload", "Environment", "Type",
    "RestrictAddressFamilies", "Job", "AmbientCapabilities", "CapabilityBoundingSet",
    "PrivateTmp", "PrivateDevices", "ProtectHome", "ProtectKernelTunables",
    "ProtectKernelModules", "ProtectControlGroups", "RestrictSUIDSGID",
    "LockPersonality",
)
NEIGHBORS = (
    "cripta-native-public-trade-source.service", "cripta-universal-entry-observer.service",
    "cripta-universal-entry-consumer.service",
    "cripta-universal-entry-consumer@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-universal-exit-consumer.service", "cripta-private-runtime.service",
    "cripta-private-runtime@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-account-position@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-lifecycle-supervisor.service", "cripta-position-supervisor.service",
    "cripta-safety-observer.service", "cripta-runtime-recovery-supervisor.service",
    "cripta-dashboard.service", "postgresql@16-main.service",
)



class Blocked(RuntimeError):
    pass


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise Blocked(reason)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def blob(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def canonical(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def run(args: list[str], *, data: bytes | None = None, timeout: int = 20) -> bytes:
    result = subprocess.run(args, input=data, capture_output=True, check=False,
                            cwd="/", env=ENV, timeout=timeout)
    require(result.returncode == 0, "COMMAND_FAILED:" + Path(args[0]).name)
    return result.stdout


def git(*args: str) -> bytes:
    return run(["/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
                "GIT_OPTIONAL_LOCKS=0", "/usr/bin/git", "-C", str(SOURCE), *args])


def read_exact(path: Path, uid: int, gid: int, mode: int) -> bytes:
    require(path.resolve() == path, "PATH_DRIFT:" + str(path))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        s = os.fstat(stream.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and 0 < s.st_size <= 1048576
                and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (uid, gid, mode),
                "METADATA_DRIFT:" + str(path))
        raw = stream.read()
        require(len(raw) == s.st_size, "FILE_SIZE_DRIFT")
        return raw


def directory(path: Path, uid: int, gid: int, mode: int) -> None:
    s = path.lstat()
    require(path.resolve() == path and stat.S_ISDIR(s.st_mode)
            and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (uid, gid, mode),
            "DIRECTORY_DRIFT:" + str(path))


def show(unit: str, fields: tuple[str, ...]) -> dict[str, str]:
    raw = run(["/usr/bin/systemctl", "show", "--no-pager",
               *["--property=" + f for f in fields], unit])
    return dict(line.split("=", 1) for line in raw.decode().splitlines() if "=" in line)


def normalize_unit(row: dict[str, str]) -> dict:
    fixed = {"Id": SERVICE, "User": "root", "Group": "root", "ProtectSystem": "strict",
             "NoNewPrivileges": "yes", "WorkingDirectory": "",
             "MainPID": "0", "NRestarts": "0", "FragmentPath": UNIT.as_posix(),
             "DropInPaths": "", "NeedDaemonReload": "no", "Type": "oneshot"}
    require(all(row.get(k) == v for k, v in fixed.items()), "MANAGEMENT_UNIT_PROPERTIES")
    active = row.get("ActiveState")
    require(active in ("inactive", "failed")
            and row.get("Job", "" if active == "inactive" else None) in ("", "0"),
            "MANAGEMENT_UNIT_NOT_QUIESCENT")
    fixed["ActiveState"] = active
    argv = ["/usr/bin/python3", (DIR / "cripta-release-controller").as_posix()]
    prefix = "{ path=" + argv[0] + " ; argv[]=" + " ".join(argv) + " ; ignore_errors=no ;"
    require(row.get("ExecStart", "").startswith(prefix)
            and row["ExecStart"].count("argv[]=") == 1, "MANAGEMENT_EXECSTART")
    paths = shlex.split(row.get("ReadWritePaths", ""))
    paths = [v[1:] if v == "-/srv/cripta/components" else v for v in paths]
    require(len(paths) == len(RW) and set(paths) == RW, "MANAGEMENT_RW_PATHS")
    env = shlex.split(row.get("Environment", ""))
    require(set(env) == {"PYTHONPATH=", "PYTHONNOUSERSITE=1", "PYTHONDONTWRITEBYTECODE=1",
                         "PATH=/usr/sbin:/usr/bin:/sbin:/bin"}
            and len(env) == 4, "MANAGEMENT_ENVIRONMENT")
    return {**fixed, "ExecStart": argv, "ReadWritePaths": sorted(paths), "Environment": sorted(env)}


def source_material(commit: str, tree: str, blobs: dict[str, str]) -> dict[str, bytes]:
    require(re.fullmatch("[0-9a-f]{40}", commit) is not None
            and re.fullmatch("[0-9a-f]{40}", tree) is not None
            and set(blobs) == {p for p, _, _ in FILES}, "SOURCE_MANIFEST_FIELDS")
    require(git("rev-parse", commit + "^{tree}").decode().strip() == tree, "SOURCE_TREE")
    material = {}
    for path, _, _ in FILES:
        raw = git("show", commit + ":" + path)
        require(blob(raw) == blobs[path], "SOURCE_BLOB:" + path)
        material[path] = raw
    return material


def record(commit: str, tree: str, reviewed_head: str, material: dict[str, bytes],
           live: dict[str, bytes], properties: dict[str, str]) -> dict:
    require(set(material) == set(live) == {p for p, _, _ in FILES}, "CLOSURE_FILE_SET")
    objects = {}
    for source, installed, mode in FILES:
        require(material[source] == live[source], "INSTALLED_BYTES_DRIFT:" + source)
        objects[source] = {
            "source_commit": commit, "source_blob": blob(material[source]),
            "installed_sha256": digest(live[source]), "installed_path": installed.as_posix(),
            "owner": "root", "group": "root", "uid": 0, "gid": 0, "mode": f"{mode:04o}",
        }
    effective = normalize_unit(properties)
    if b"RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK\n" in material[_unit_source()]:
        families = properties.get("RestrictAddressFamilies", "").split()
        require(len(families) == 4 and set(families) == {
            "AF_UNIX", "AF_INET", "AF_INET6", "AF_NETLINK",
        }, "MANAGEMENT_SOCKET_DIAGNOSTICS_SANDBOX")
        effective["RestrictAddressFamilies"] = sorted(families)
    unit = material[_unit_source()]
    if b"AmbientCapabilities=CAP_SETUID\n" in unit:
        require(unit.count(b"AmbientCapabilities=") == 1
                and properties.get("AmbientCapabilities", "").split() == ["cap_setuid"]
                and {"cap_setuid", "cap_setgid"} <= set(
                    properties.get("CapabilityBoundingSet", "").split()
                ), "MANAGEMENT_MIGRATION_ACTOR_CAPABILITY")
        security = {
            "PrivateTmp": "yes", "PrivateDevices": "yes", "ProtectHome": "yes",
            "ProtectKernelTunables": "yes", "ProtectKernelModules": "yes",
            "ProtectControlGroups": "yes", "RestrictSUIDSGID": "yes",
            "LockPersonality": "yes",
        }
        require(all(properties.get(k) == v for k, v in security.items()),
                "MANAGEMENT_MIGRATION_ACTOR_SANDBOX")
        effective.update(security)
        effective["AmbientCapabilities"] = ["cap_setuid"]
        # Loaded unit declarations are not process-level capability proof.
        # Actual identity is checked inside the release process before SQL.
    else:
        require(not properties.get("AmbientCapabilities", "").split(),
                "MANAGEMENT_UNEXPECTED_AMBIENT_CAPABILITIES")
    proof = {"schema_version": 2, "management_controller_commit": commit,
             "source_tree": tree, "reviewed_head": reviewed_head, "objects": objects,
             "effective_systemd": effective,
             "sealing": {"result": "PASS", "directory": DIR.as_posix(), "directory_mode": "0755",
                         "bytecode_cache": "ABSENT_AND_DISABLED",
                         "controller_started": False}}
    return {**proof, "seal_sha256": digest(canonical(proof))}


def check_record(actual: object, expected: dict) -> None:
    require(isinstance(actual, dict) and canonical(actual) == canonical(expected),
            "MANAGEMENT_CONTROLLER_DEPLOY_V2_INVALID")


def check_installed_record(actual: object, expected: dict) -> None:
    """Historical installed identity is not a current service-success assertion.

    The only volatile difference permitted here is a verified quiescent
    inactive/failed state. Preserve the original sealed receipt verbatim;
    compare every static property and byte identity without relabeling it.
    """
    require(isinstance(actual, dict) and isinstance(actual.get("effective_systemd"), dict),
            "MANAGEMENT_CONTROLLER_DEPLOY_V2_INVALID")
    if canonical(actual) == canonical(expected):
        return
    old_state = actual["effective_systemd"].get("ActiveState")
    new_state = expected["effective_systemd"].get("ActiveState")
    require(old_state in ("inactive", "failed") and new_state in ("inactive", "failed"),
            "MANAGEMENT_UNIT_NOT_QUIESCENT")
    historical = {**expected, "effective_systemd": {
        **expected["effective_systemd"], "ActiveState": old_state,
    }}
    historical.pop("seal_sha256")
    historical["seal_sha256"] = digest(canonical(historical))
    check_record(actual, historical)


def inspect(commit: str, tree: str, reviewed: str, material: dict[str, bytes]) -> dict:
    directory(DIR, 0, 0, 0o755)
    require({p.name for p in DIR.iterdir()} == NAMES, "UNEXPECTED_CONTROLLER_FILE")
    live = {source: read_exact(path, 0, 0, mode) for source, path, mode in FILES}
    return record(commit, tree, reviewed, material, live, show(SERVICE, UNIT_FIELDS))


def syncdir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path: Path, raw: bytes, mode: int, gid: int = 0) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        os.fchown(stream.fileno(), 0, gid)
        os.fchmod(stream.fileno(), mode)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    syncdir(path.parent)


def publish_marker(raw: bytes, gid: int) -> None:
    fd, name = tempfile.mkstemp(prefix=".management-proof-865-", dir=STATE)
    linked = False
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchown(stream.fileno(), 0, gid)
            os.fchmod(stream.fileno(), 0o640)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(name, MARKER, follow_symlinks=False)
        linked = True
        os.unlink(name)
        syncdir(STATE)
    except BaseException:
        if linked:
            MARKER.unlink()
            syncdir(STATE)
        raise
    finally:
        if os.path.exists(name):
            os.unlink(name)


def sync_backup(root: Path) -> None:
    for path in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            syncdir(path)
        else:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    syncdir(root)
    syncdir(root.parent)


def replace_file(path: Path, raw: bytes, mode: int) -> None:
    fd, name = tempfile.mkstemp(prefix=".management-865-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchown(stream.fileno(), 0, 0)
            os.fchmod(stream.fileno(), mode)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        syncdir(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def snapshot() -> dict:
    fields = ("MainPID", "NRestarts", "ActiveState", "ExecMainStartTimestampMonotonic",
              "NeedDaemonReload")
    units = {u: show(u, fields) for u in NEIGHBORS}
    require(all(r.get("NeedDaemonReload") == "no" for r in units.values()),
            "NEIGHBOR_UNIT_PENDING_RELOAD")
    # A code-only management update has no DB or Exchange write authority.
    # Natural inventory/command changes must not veto its install or rollback
    # (DEV 44.1). Preserve actual software identity and neighbor unit state.
    return {"units": units, "global_commit": (STATE / "INSTALLED_COMMIT").read_text()}


def inactive() -> None:
    # A failed oneshot is quiescent if there is no process or pending job.
    # Never reset-failed, start or stop a service merely to update its bytes.
    row = show(SERVICE, ("ActiveState", "MainPID", "NRestarts", "DropInPaths",
                         "NeedDaemonReload", "Job"))
    require(all(row.get(k) == v for k, v in {
        "MainPID": "0", "NRestarts": "0", "DropInPaths": "", "NeedDaemonReload": "no",
    }.items()) and row.get("ActiveState") in ("inactive", "failed")
            and row.get("Job") in ("", "0"), "CONTROLLER_NOT_INACTIVE")


def inventory(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        s = p.lstat()
        require(s.st_uid == s.st_gid == 0 and not p.is_symlink(), "OLD_CLOSURE_UNSAFE")
        if stat.S_ISDIR(s.st_mode):
            require(p == root / "__pycache__" and stat.S_IMODE(s.st_mode) == 0o700,
                    "OLD_DIRECTORY_UNEXPECTED")
            out[p.relative_to(root).as_posix()] = {"mode": "0700", "directory": True}
        else:
            mode = 0o755 if p.name == "cripta-release-controller" else (
                0o644 if p.parent == root else 0o600)
            require((p.parent == root and p.name in NAMES) or
                    (p.parent == root / "__pycache__" and
                     re.fullmatch(r"release_controller_(gate|github)\.cpython-[0-9]+\.pyc", p.name)
                     is not None), "OLD_FILE_UNEXPECTED")
            out[p.relative_to(root).as_posix()] = {
                "mode": f"{mode:04o}", "sha256": digest(read_exact(p, 0, 0, mode))}
    require(NAMES <= set(out), "OLD_CLOSURE_INCOMPLETE")
    return out




# Existing v2 installations are updated as one directory generation.
# Legacy code-only updates still cannot replace the security gate or unit.
UPDATE_FILES = frozenset({
    "operations/infrastructure/cripta-release-controller",
    "operations/infrastructure/release_controller_github.py",
})


COMPONENT_UPDATE_FILES = frozenset({
    "operations/infrastructure/cripta-release-controller",
    "operations/systemd/cripta-release-controller.service",
})


# DEV §50.7.3: the one reviewed aggregate-job closure changes all three
# code files and only the exact controller deadline, not sandbox/actor/paths.
JOB_UPDATE_FILES = frozenset(source for source, _, _ in FILES)


def _unit_source() -> str:
    return next(source for source, target, _ in FILES if target == UNIT)


def _code_only(material: dict[str, bytes]) -> dict[str, bytes]:
    return {source: raw for source, raw in material.items() if source != _unit_source()}


def _update_scope(old: dict[str, bytes], material: dict[str, bytes]) -> frozenset[str]:
    expected = {source for source, _, _ in FILES}
    require(set(old) == set(material) == expected, "UPDATE_CLOSURE_FILE_SET")
    changed = frozenset(p for p in material if material[p] != old[p])
    unit = _unit_source()
    if changed == frozenset({unit}):
        # Exact owner-approved one-time repair of the attested unit. This
        # is not permission for arbitrary capability or sandbox deltas.
        require(digest(old[unit]) == _MIGRATION_ACTOR_PRIOR_UNIT_SHA256
                and old[unit].count(b"NoNewPrivileges=yes\n") == 1
                and old[unit].replace(b"NoNewPrivileges=yes\n",
                                      _MIGRATION_ACTOR_DELTA) == material[unit],
                "UPDATE_MIGRATION_ACTOR_EXACT_UNIT_SCOPE")
    elif changed == JOB_UPDATE_FILES:
        require(old[unit].count(b"TimeoutStartSec=5400\n") == 1
                and old[unit].replace(b"TimeoutStartSec=5400\n",
                                      b"TimeoutStartSec=21600\n") == material[unit],
                "UPDATE_JOB_EXACT_UNIT_SCOPE")
    elif changed == COMPONENT_UPDATE_FILES:
        timeout = (old[unit].count(b"TimeoutStartSec=1800\n") == 1
                   and old[unit].replace(b"TimeoutStartSec=1800\n", b"TimeoutStartSec=5400\n")
                   == material[unit])
        old_family = b"RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\n"
        new_family = (b"# UNIX_DIAG socket ownership proof in the management controller only.\n"
                      b"RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK\n")
        diagnostics = (old[unit].count(old_family) == 1
                       and old[unit].replace(old_family, new_family) == material[unit])
        require(timeout or diagnostics, "UPDATE_UNIT_TIMEOUT_SCOPE")
    else:
        # One reviewed controller/helper file is sufficient. An unchanged
        # file must not be edited just to satisfy a historical two-file shape.
        require(bool(changed) and changed <= UPDATE_FILES, "UPDATE_CODE_SCOPE")
    return changed


def _inactive_reconcile() -> None:
    """During a journaled unit update only, allow the pending daemon reload."""
    row = show(SERVICE, ("ActiveState", "MainPID", "NRestarts", "DropInPaths",
                         "NeedDaemonReload", "Job"))
    require(all(row.get(k) == v for k, v in {
        "MainPID": "0", "NRestarts": "0", "DropInPaths": "",
    }.items()) and row.get("NeedDaemonReload") in ("yes", "no")
            and row.get("ActiveState") in ("inactive", "failed")
            and row.get("Job") in ("", "0"), "CONTROLLER_RECONCILE_NOT_INACTIVE")


def exchange_directories(left: Path, right: Path) -> None:
    """Linux RENAME_EXCHANGE: both names always designate whole directories."""
    import ctypes

    require(sys.platform == "linux" and left.parent == right.parent,
            "ATOMIC_EXCHANGE_UNSUPPORTED")
    require(left.is_dir() and right.is_dir() and not left.is_symlink()
            and not right.is_symlink(), "EXCHANGE_DIRECTORY_INVALID")
    libc = ctypes.CDLL(None, use_errno=True)
    exchange = getattr(libc, "renameat2", None)
    require(exchange is not None, "ATOMIC_EXCHANGE_UNSUPPORTED")
    exchange.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                         ctypes.c_char_p, ctypes.c_uint]
    exchange.restype = ctypes.c_int
    if exchange(-100, os.fsencode(left), -100, os.fsencode(right), 2) != 0:
        raise OSError(ctypes.get_errno(), "ATOMIC_EXCHANGE_FAILED")
    syncdir(left.parent)


def replace_marker(path: Path, raw: bytes, mode: int, gid: int = 0) -> None:
    """Fsynced replacement for an already attested, existing marker."""
    fd, name = tempfile.mkstemp(prefix=".management-update-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchown(stream.fileno(), 0, gid)
            os.fchmod(stream.fileno(), mode)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        syncdir(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def journal_event(backup: Path, event: str, **detail: object) -> None:
    existing = sorted(backup.glob("event-*.json"))
    target = backup / f"event-{len(existing):06d}.json"
    require(not target.exists(), "UPDATE_JOURNAL_SEQUENCE")
    replace_marker(target, canonical({"event": event, **detail}), 0o600)


def last_event(backup: Path) -> str | None:
    existing = sorted(backup.glob("event-*.json"))
    if not existing:
        return None
    return json.loads(read_exact(existing[-1], 0, 0, 0o600))["event"]


def closure_material(root: Path) -> dict[str, bytes]:
    directory(root, 0, 0, 0o755)
    require({p.name for p in root.iterdir()} == NAMES, "UPDATE_CLOSURE_FILE_SET")
    return {source: read_exact(UNIT if target == UNIT else root / target.name, 0, 0, mode)
            for source, target, mode in FILES}


def verify_controller_imports(material: dict[str, bytes]) -> None:
    """Verify isolated loaded module identities without executing controller main.

    The service is intentionally inactive; this is import/entrypoint identity
    and systemd configuration proof, not running controller behavior.
    """
    expected = {target.name: digest(material[source])
                for source, target, _ in FILES if target != UNIT}
    probe = """import hashlib, json, pathlib, runpy, sys
root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root))
import release_controller_gate, release_controller_github
entry = root / 'cripta-release-controller'
runpy.run_path(str(entry), run_name='cripta_management_identity_probe')
paths = [entry, pathlib.Path(release_controller_gate.__file__),
         pathlib.Path(release_controller_github.__file__)]
assert all(p.parent == root and p.resolve() == p for p in paths)
print(json.dumps({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}))
"""
    actual = json.loads(run(["/usr/bin/python3", "-I", "-B", "-c", probe, str(DIR)]))
    require(actual == expected, "LOADED_IDENTITY_DRIFT")
    inactive()


def prior_material(marker: dict) -> dict[str, bytes]:
    commit = marker.get("management_controller_commit")
    require(isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit) is not None,
            "UPDATE_PRIOR_COMMIT_INVALID")
    return {source: git("show", commit + ":" + source) for source, _, _ in FILES}


def verify_prior(marker: dict, material: dict[str, bytes], live: dict[str, bytes]) -> None:
    check_installed_record(marker, record(
        marker["management_controller_commit"], marker["source_tree"],
        marker["reviewed_head"], material, live, show(SERVICE, UNIT_FIELDS),
    ))


def update_existing(commit: str, tree: str, reviewed: str, material: dict[str, bytes],
                    gid: int, *, fault=None, admission_check=None) -> dict:
    """Exact reviewed management update under the existing exclusive release lock.

    The code directory switches atomically. The only permitted separate unit
    delta is the bounded component-acceptance timeout; the journal reconciles
    either exact unit generation before any retry. No worker restart.
    """
    inject = fault if fault is not None else lambda point: None
    directory(STATE, 0, gid, 0o750)
    directory(BACKUPS, 0, 0, 0o700)
    require(re.fullmatch("[0-9a-f]{40}", commit) is not None, "UPDATE_COMMIT_INVALID")
    backup = BACKUPS / ("management-closure-update-865-" + commit)
    stage = DIR.parent / (".management-865-update-" + commit)
    intent_path = backup / "intent.json"
    unit_source = _unit_source()
    if backup.exists() and any(value in material[unit_source] for value in (
        b"TimeoutStartSec=5400\n", b"TimeoutStartSec=21600\n",
    )):
        directory(backup, 0, 0, 0o700)
        _inactive_reconcile()
    else:
        inactive()
    before = snapshot()

    def restore(old_marker: dict, old: dict[str, bytes]) -> None:
        unit_changed = unit_source in _update_scope(old, material)
        if unit_changed:
            _inactive_reconcile()
        else:
            inactive()
        current = closure_material(DIR)
        require(current[unit_source] in (old[unit_source], material[unit_source]),
                "ROLLBACK_UNIT_GENERATION_DRIFT")
        if _code_only(current) == _code_only(material):
            require(_code_only(closure_material(stage)) == _code_only(old),
                    "ROLLBACK_GENERATION_DRIFT")
            inject("rollback_before_exchange")
            exchange_directories(DIR, stage)
            inject("rollback_after_exchange")
        else:
            require(_code_only(current) == _code_only(old), "ROLLBACK_MIXED_GENERATION")
        if unit_changed:
            if current[unit_source] != old[unit_source]:
                replace_file(UNIT, old[unit_source], 0o644)
            run(["/usr/bin/systemctl", "daemon-reload"], timeout=30)
            inactive()
        verify_prior(old_marker, old, closure_material(DIR))
        replace_marker(MARKER, canonical(old_marker), 0o640, gid)
        check_record(json.loads(read_exact(MARKER, 0, gid, 0o640)), old_marker)
        inactive()
        require(snapshot() == before, "ROLLBACK_PROTECTED_SURFACE_DRIFT")
        journal_event(backup, "ROLLED_BACK")

    if backup.exists() or backup.is_symlink():
        directory(backup, 0, 0, 0o700)
        # A missing intent means there was no authorized directory exchange.
        require(intent_path.exists(), "UPDATE_INCOMPLETE_BACKUP_NO_SWITCH")
        intent = json.loads(read_exact(intent_path, 0, 0, 0o600))
        old_marker = json.loads(read_exact(backup / "prior-marker.json", 0, 0, 0o600))
        old = prior_material(old_marker)
        require(intent == {
            "commit": commit, "tree": tree, "reviewed": reviewed,
            "prior_marker_sha256": digest(canonical(old_marker)),
            "old_sha256": {k: digest(v) for k, v in old.items()},
            "new_sha256": {k: digest(v) for k, v in material.items()},
        }, "UPDATE_INTENT_DRIFT")
        for source, target, mode in FILES:
            require(read_exact(backup / target.name, 0, 0, 0o600) == old[source],
                    "UPDATE_BACKUP_DRIFT")
        state = last_event(backup)
        if state == "COMMITTED":
            proof = inspect(commit, tree, reviewed, material)
            saved = json.loads(read_exact(MARKER, 0, gid, 0o640))
            check_installed_record(saved, proof)
            verify_controller_imports(material)
            return saved
        if state == "ROLLED_BACK":
            verify_prior(old_marker, old, closure_material(DIR))
            check_record(json.loads(read_exact(MARKER, 0, gid, 0o640)), old_marker)
            raise Blocked("UPDATE_RECOVERED_REVIEW_REQUIRED")
        journal_event(backup, "RECOVERY_STARTED")
        try:
            restore(old_marker, old)
        except Exception as rollback:
            journal_event(backup, "ROLLBACK_FAILED", error=type(rollback).__name__)
            raise Blocked("UPDATE_ROLLBACK_UNVERIFIED") from rollback
        raise Blocked("UPDATE_RECOVERED_REVIEW_REQUIRED")

    if admission_check is not None:
        admission_check()
    old_marker = json.loads(read_exact(MARKER, 0, gid, 0o640))
    old = prior_material(old_marker)
    verify_prior(old_marker, old, closure_material(DIR))
    changes = _update_scope(old, material)
    unit_changed = unit_source in changes
    for source in changes:
        if source != unit_source:
            compile(material[source], source, "exec")
    if unit_changed:
        run(["/usr/bin/systemd-analyze", "verify", str(SOURCE / unit_source)])
    require(not stage.exists() and not stage.is_symlink(), "UPDATE_STAGE_EXISTS")
    backup.mkdir(mode=0o700)
    syncdir(backup.parent)
    write(backup / "prior-marker.json", canonical(old_marker), 0o600)
    for source, target, mode in FILES:
        write(backup / target.name, old[source], 0o600)
        require(read_exact(backup / target.name, 0, 0, 0o600) == old[source],
                "UPDATE_BACKUP_DRIFT")
    intent = {
        "commit": commit, "tree": tree, "reviewed": reviewed,
        "prior_marker_sha256": digest(canonical(old_marker)),
        "old_sha256": {k: digest(v) for k, v in old.items()},
        "new_sha256": {k: digest(v) for k, v in material.items()},
    }
    replace_marker(intent_path, canonical(intent), 0o600)
    journal_event(backup, "PREPARED")
    try:
        inject("before_stage")
        stage.mkdir(mode=0o755)
        stage.chmod(0o755)
        syncdir(stage.parent)
        changed = 0
        for source, target, mode in FILES:
            if target == UNIT:
                continue
            write(stage / target.name, material[source], mode)
            if source in changes:
                changed += 1
                inject("after_first_file" if changed == 1 else "after_second_file")
        require(_code_only(closure_material(stage)) == _code_only(material),
                "UPDATE_CANDIDATE_DRIFT")
        syncdir(stage)
        inactive()
        verify_prior(old_marker, old, closure_material(DIR))
        check_record(json.loads(read_exact(MARKER, 0, gid, 0o640)), old_marker)
        if admission_check is not None:
            admission_check()
        journal_event(backup, "EXCHANGE_INTENT")
        inject("before_exchange")
        exchange_directories(DIR, stage)
        inject("after_exchange")
        journal_event(backup, "EXCHANGED")
        if unit_changed:
            require(read_exact(UNIT, 0, 0, 0o644) == old[unit_source], "UNIT_COMPARE_AND_SWAP")
            journal_event(backup, "UNIT_REPLACE_INTENT")
            inject("before_unit_replace")
            replace_file(UNIT, material[unit_source], 0o644)
            inject("after_unit_replace")
            run(["/usr/bin/systemctl", "daemon-reload"], timeout=30)
            inject("after_unit_reload")
            inactive()
            expected_timeout = ("6h" if b"TimeoutStartSec=21600\n" in material[unit_source]
                                else "1h 30min")
            require(show(SERVICE, ("TimeoutStartUSec",)).get("TimeoutStartUSec")
                    == expected_timeout, "COMPONENT_MANAGEMENT_TIMEOUT_NOT_LOADED")
            journal_event(backup, "UNIT_RELOADED")
        inject("before_identity")
        proof = inspect(commit, tree, reviewed, material)
        verify_controller_imports(material)
        require(snapshot() == before, "UPDATE_PROTECTED_SURFACE_DRIFT")
        replace_marker(MARKER, canonical(proof), 0o640, gid)
        inject("after_marker")
        check_record(json.loads(read_exact(MARKER, 0, gid, 0o640)),
                     inspect(commit, tree, reviewed, material))
        require(snapshot() == before, "UPDATE_FINAL_PROTECTED_SURFACE_DRIFT")
        journal_event(backup, "COMMITTED", seal_sha256=proof["seal_sha256"])
        return proof
    except Exception as exc:
        journal_event(backup, "FAILED", error=type(exc).__name__,
                      reason=str(exc) if isinstance(exc, Blocked) else type(exc).__name__)
        try:
            restore(old_marker, old)
        except Exception as rollback:
            journal_event(backup, "ROLLBACK_FAILED", error=type(rollback).__name__,
                          reason=str(rollback) if isinstance(rollback, Blocked)
                          else type(rollback).__name__)
            raise Blocked("UPDATE_ROLLBACK_UNVERIFIED") from rollback
        raise


def deploy(commit: str, tree: str, reviewed: str, material: dict[str, bytes], gid: int) -> dict:
    if MARKER.exists() or MARKER.is_symlink():
        return update_existing(commit, tree, reviewed, material, gid)
    inactive()
    directory(DIR, 0, 0, 0o755)
    directory(STATE, 0, gid, 0o750)
    directory(BACKUPS, 0, 0, 0o700)
    require(not MARKER.exists() and not MARKER.is_symlink(), "EXISTING_MARKER_RECONCILE")
    old = inventory(DIR)
    old_unit = read_exact(UNIT, 0, 0, 0o644)
    expected_old = {
        "cripta-release-controller":
            "b566407b2affb8a10e007db48f053bb4947408a96b7d3a7994e1bc7c7bfa9b60",
        "release_controller_gate.py":
            "8e662bceefea3aeb46e1b737c464db91a65a14872d6f044b087e08ff72912fcc",
        "release_controller_github.py":
            "69e824d07591ede066abf5f52f5e3f48e6ba3ad3037d5595da14dda3e0c3158d",
    }
    require(all(old.get(n, {}).get("sha256") == h for n, h in expected_old.items())
            and digest(old_unit) ==
            "967bcb28c5b17bd77c92334e857ca64d11ebf6ddcd7a3f04c6100806361e6ff0",
            "REVIEWED_OLD_CLOSURE_DRIFT")
    before = snapshot()
    for source, _, _ in FILES:
        if not source.endswith(".service"):
            compile(material[source], source, "exec")
    run(["/usr/bin/systemd-analyze", "verify", str(SOURCE / FILES[-1][0])])
    backup = BACKUPS / ("management-closure-v2-865-" + commit)
    backup.mkdir(mode=0o700)
    shutil.copytree(DIR, backup / "controller", copy_function=shutil.copy2)
    require(inventory(backup / "controller") == old, "BACKUP_CLOSURE_DRIFT")
    sync_backup(backup / "controller")
    write(backup / SERVICE, old_unit, 0o600)
    write(backup / "intent.json", canonical({"commit": commit, "tree": tree,
          "reviewed_head": reviewed, "old": old, "old_unit_sha256": digest(old_unit),
          "before": before}), 0o600)
    stage = Path(tempfile.mkdtemp(prefix=".management-865-new-", dir=DIR.parent))
    stage.chmod(0o755)
    retained = DIR.parent / (".management-865-old-" + commit)
    require(not retained.exists() and not retained.is_symlink(), "ROLLBACK_PATH_EXISTS")
    moved = False
    marker_written = False
    try:
        for source, target, mode in FILES[:-1]:
            write(stage / target.name, material[source], mode)
        inactive()
        require(inventory(DIR) == old and read_exact(UNIT, 0, 0, 0o644) == old_unit,
                "PRE_SWITCH_DRIFT")
        os.rename(DIR, retained)
        moved = True
        os.rename(stage, DIR)
        syncdir(DIR.parent)
        replace_file(UNIT, material[FILES[-1][0]], 0o644)
        run(["/usr/bin/systemctl", "daemon-reload"], timeout=30)
        proof = inspect(commit, tree, reviewed, material)
        require(snapshot() == before, "PROTECTED_SURFACE_DRIFT")
        publish_marker(canonical(proof), gid)
        marker_written = True
        check_record(json.loads(read_exact(MARKER, 0, gid, 0o640)),
                     inspect(commit, tree, reviewed, material))
        after = snapshot()
        require(after == before, "FINAL_PROTECTED_SURFACE_DRIFT")
        write(backup / "receipt.json", canonical({"state": "MANAGEMENT_CLOSURE_V2_PASS",
              "marker": proof, "before": before, "after": after}), 0o600)
        # Keep exact original bytes and metadata under both root-owned backup
        # and retained original directory until separately authorized cleanup.
        return proof
    except BaseException as exc:
        if marker_written:
            MARKER.unlink()
            syncdir(STATE)
        if moved:
            if DIR.exists():
                os.rename(DIR, stage)
            os.rename(retained, DIR)
            replace_file(UNIT, old_unit, 0o644)
            run(["/usr/bin/systemctl", "daemon-reload"], timeout=30)
            require(inventory(DIR) == old and read_exact(UNIT, 0, 0, 0o644) == old_unit,
                    "ROLLBACK_UNVERIFIED")
        write(backup / "blocked.json", canonical({"state": "RECONCILE_BEFORE_RETRY",
              "reason": str(exc) if isinstance(exc, Blocked) else type(exc).__name__,
              "rollback_files_restored": True, "neighbors_preserved": snapshot() == before}), 0o600)
        raise
    finally:
        if stage.exists():
            shutil.rmtree(stage)
            syncdir(DIR.parent)


def preflight_args() -> list[str]:
    args = ["/usr/local/sbin/cripta-permission-preflight", "--actor", "root"]
    for path in (DIR.parent, UNIT.parent, STATE, BACKUPS):
        args.extend(("--check", "create-child:" + str(path)))
    return args


def _verify_source_head(commit: str, tree: str) -> None:
    require(re.fullmatch("[0-9a-f]{40}", commit) is not None
            and re.fullmatch("[0-9a-f]{40}", tree) is not None,
            "MANAGEMENT_TARGET_IDENTITY")
    require(git("rev-parse", "HEAD").decode().strip() == commit
            and git("status", "--porcelain=v1", "--untracked-files=all") == b""
            and git("ls-remote", "origin", "refs/heads/main").decode().split()
                == [commit, "refs/heads/main"]
            and git("rev-parse", commit + "^{tree}").decode().strip() == tree,
            "EXACT_SOURCE_NOT_READY")


def _verified_main_evidence(bootstrap: dict[str, bytes]) -> dict:
    """Use only the GitHub reader from the sealed bootstrap, not mutable checkout.

    A stable, reviewed no-argument launcher never interprets user-supplied
    targets or executes arbitrary modules from a candidate worktree.
    """
    path = "operations/infrastructure/release_controller_github.py"
    with tempfile.TemporaryDirectory(prefix="cripta-management-evidence-") as tmp:
        root = Path(tmp)
        write(root / "release_controller_github.py", bootstrap[path], 0o400)
        program = """import json, sys
sys.path.insert(0, sys.argv[1])
from release_controller_github import current_main, release_evidence
head, tree = current_main()
evidence = release_evidence(head)
print(json.dumps({"commit": evidence.remote_main, "tree": evidence.target_tree,
                  "reviewed": evidence.merged_pr_head, "checks": evidence.required_checks,
                  "pr": evidence.merged_pr_number, "observed": [head, tree]}))
"""
        return json.loads(run(
            ["/usr/bin/python3", "-I", "-B", "-c", program, str(root)], timeout=120,
        ))


def _current_management_target(
    seal: dict, bootstrap: dict[str, bytes],
) -> tuple[str, str, str, dict[str, bytes]]:
    evidence = _verified_main_evidence(bootstrap)
    commit, tree, reviewed = (evidence.get(k) for k in ("commit", "tree", "reviewed"))
    require(all(isinstance(v, str) and re.fullmatch("[0-9a-f]{40}", v) is not None
                for v in (commit, tree, reviewed))
            and evidence.get("observed") == [commit, tree]
            and type(evidence.get("pr")) is int and evidence["pr"] > 0,
            "MANAGEMENT_REVIEW_IDENTITY")
    checks = evidence.get("checks")
    require(isinstance(checks, dict) and checks.get("scope") == "success"
            and checks.get("quality") == "success"
            and all(v == "success" for v in checks.values()), "REQUIRED_CI_NOT_PASS")
    _verify_source_head(commit, tree)
    git("merge-base", "--is-ancestor", seal["commit"], commit)
    # Only these four fixed objects can be selected by the permanent launcher.
    blobs = {}
    for path, _, mode in FILES:
        listing = git("ls-tree", commit, "--", path).decode().rstrip("\n")
        expected_mode = "100755" if mode & 0o111 else "100644"
        match = re.fullmatch(expected_mode + r" blob ([0-9a-f]{40})\t" + re.escape(path),
                             listing)
        require(match is not None, "MANAGEMENT_TARGET_BLOB:" + path)
        blobs[path] = match.group(1)
    return commit, tree, reviewed, source_material(commit, tree, blobs)


def _unresolved_management_updates(target: str) -> None:
    """Do not begin a different generation while a prior exchange is unknown."""
    prefix = "management-closure-update-865-"
    for path in BACKUPS.glob(prefix + "*"):
        require(re.fullmatch("[0-9a-f]{40}", path.name.removeprefix(prefix)) is not None,
                "MANAGEMENT_JOURNAL_NAME")
        directory(path, 0, 0, 0o700)
        if path.name != prefix + target:
            require(last_event(path) in ("COMMITTED", "ROLLED_BACK"),
                    "MANAGEMENT_PRIOR_OUTCOME_RECONCILE_FIRST")


def _permanent_update(seal: dict, bootstrap: dict[str, bytes], gid: int) -> dict:
    """Independent management-only invocation; never executes a component request."""
    commit, tree, reviewed, material = _current_management_target(seal, bootstrap)
    _unresolved_management_updates(commit)
    backup = BACKUPS / ("management-closure-update-865-" + commit)
    if not backup.exists() and not backup.is_symlink():
        old_marker = json.loads(read_exact(MARKER, 0, gid, 0o640))
        old = prior_material(old_marker)
        verify_prior(old_marker, old, closure_material(DIR))
        git("merge-base", "--is-ancestor", old_marker["management_controller_commit"], commit)
        if old == material:
            # Do not relabel the installed generation for source-only commits.
            verify_controller_imports(old)
            return old_marker
    _verify_source_head(commit, tree)
    return update_existing(commit, tree, reviewed, material, gid,
                           admission_check=lambda: _verify_source_head(commit, tree))


def _launcher_material(path: Path) -> tuple[dict, bytes, bytes]:
    directory(path, 0, 0, 0o700)
    require({p.name for p in path.iterdir()} == {"controller.py", "SOURCE_MANIFEST.json"},
            "LAUNCH_FILE_SET")
    raw = read_exact(path / "controller.py", 0, 0, 0o400)
    manifest = read_exact(path / "SOURCE_MANIFEST.json", 0, 0, 0o400)
    seal = json.loads(manifest)
    fields = {"commit", "tree", "reviewed_head", "blobs", "installer_blob", "ci_pass"}
    require(isinstance(seal, dict)
            and (set(seal) == fields
                 or (set(seal) == fields | {"schema_version"}
                     and seal["schema_version"] in (3, 4, 5)))
            and seal["ci_pass"] is True and blob(raw) == seal["installer_blob"]
            and all(isinstance(seal[k], str) and re.fullmatch("[0-9a-f]{40}", seal[k])
                    is not None for k in ("commit", "tree", "reviewed_head")),
            "LAUNCH_SEAL")
    require(git("show", seal["commit"] + ":" + SELF) == raw, "LAUNCH_SOURCE_DRIFT")
    return seal, raw, manifest


def _launcher_promotion_intent(old: tuple[dict, bytes, bytes],
                               new: tuple[dict, bytes, bytes]) -> dict:
    require((old[0].get("schema_version"), new[0].get("schema_version"))
            in ((None, 3), (3, 4), (4, 5)), "LAUNCH_PROMOTION_GENERATIONS")
    return {
        "schema": "MANAGEMENT_LAUNCHER_PROMOTION_V1",
        "old_commit": old[0]["commit"], "new_commit": new[0]["commit"],
        "old_installer_sha256": digest(old[1]), "old_manifest_sha256": digest(old[2]),
        "new_installer_sha256": digest(new[1]), "new_manifest_sha256": digest(new[2]),
    }


def _promotion_backup(commit: str) -> Path:
    require(re.fullmatch("[0-9a-f]{40}", commit) is not None, "LAUNCH_PROMOTION_COMMIT")
    return BACKUPS / ("management-launcher-promotion-" + commit)


def _stage_version(stage: Path) -> int:
    versions = {LAUNCH_STAGE: 3, LAUNCH_STAGE_V4: 4, LAUNCH_STAGE_V5: 5}
    require(stage in versions, "LAUNCH_PROMOTION_STAGE_PATH")
    return versions[stage]


def _promote_permanent_launcher(gid: int, *, fault=None, stage: Path | None = None) -> dict:
    """One-time verified bootstrap using the existing management actor/lock.

    Both complete generations are root-sealed. The caller is the fixed staged
    no-argument file. Never install workers, reset systemd or touch a database.
    """
    inject = fault if fault is not None else lambda point: None
    stage = LAUNCH_STAGE if stage is None else stage
    version = _stage_version(stage)
    inactive()
    old, new = _launcher_material(LAUNCH), _launcher_material(stage)
    require(new[0].get("schema_version") == version,
            "LAUNCH_PROMOTION_STAGE_GENERATION")
    intent = _launcher_promotion_intent(old, new)
    bootstrap = source_material(old[0]["commit"], old[0]["tree"], old[0]["blobs"])
    commit, tree, reviewed, material = _current_management_target(old[0], bootstrap)
    require((commit, tree, reviewed) == (
        new[0]["commit"], new[0]["tree"], new[0]["reviewed_head"],
    ), "LAUNCH_PROMOTION_REVIEW_DRIFT")
    require(source_material(commit, tree, new[0]["blobs"]) == material,
            "LAUNCH_PROMOTION_CLOSURE_DRIFT")
    _unresolved_management_updates(commit)
    directory(BACKUPS, 0, 0, 0o700)
    backup = _promotion_backup(commit)
    old_marker = json.loads(read_exact(MARKER, 0, gid, 0o640))
    prior = prior_material(old_marker)
    verify_prior(old_marker, prior, closure_material(DIR))
    if stage == LAUNCH_STAGE_V4:
        # V4 is authorized only for this exact management unit correction,
        # with the former permanent launcher and closure fully retained.
        require(_update_scope(prior, material) == frozenset({_unit_source()}),
                "LAUNCH_V4_MANAGEMENT_SCOPE")
    if stage == LAUNCH_STAGE_V5:
        # The redesign updates exactly the three management code files and
        # the reviewed deadline only; V4 retains the prior complete closure.
        require(_update_scope(prior, material) == JOB_UPDATE_FILES,
                "LAUNCH_V5_MANAGEMENT_SCOPE")
    before = snapshot()
    record = {**intent, "before": before}
    if backup.exists() or backup.is_symlink():
        directory(backup, 0, 0, 0o700)
        require(json.loads(read_exact(backup / "intent.json", 0, 0, 0o600)) == record
                and last_event(backup) in ("PREPARED", "EXCHANGE_INTENT"),
                "LAUNCH_PROMOTION_PRIOR_OUTCOME")
    else:
        backup.mkdir(mode=0o700)
        syncdir(BACKUPS)
        write(backup / "intent.json", canonical(record), 0o600)
        journal_event(backup, "PREPARED")
    _verify_source_head(commit, tree)
    inactive()
    require(_launcher_material(LAUNCH) == old and _launcher_material(stage) == new,
            "LAUNCH_PROMOTION_COMPARE_AND_SWAP")
    journal_event(backup, "EXCHANGE_INTENT")
    inject("before_exchange")
    exchange_directories(LAUNCH, stage)
    inject("after_exchange")
    try:
        require(_launcher_material(LAUNCH) == new and _launcher_material(stage) == old,
                "LAUNCH_PROMOTION_READBACK")
        require(snapshot() == before, "LAUNCH_PROMOTION_NEIGHBOR_DRIFT")
        journal_event(backup, "COMMITTED")
    except Exception:
        # Only an exactly identified complete generation may be exchanged back.
        require(_launcher_material(LAUNCH) == new and _launcher_material(stage) == old,
                "LAUNCH_PROMOTION_UNKNOWN")
        exchange_directories(LAUNCH, stage)
        require(_launcher_material(LAUNCH) == old and _launcher_material(stage) == new,
                "LAUNCH_PROMOTION_ROLLBACK_UNKNOWN")
        journal_event(backup, "ROLLED_BACK")
        raise
    return {"state": "MANAGEMENT_LAUNCHER_PROMOTED", **intent,
            "controller_updated": False, "worker_restarted": False}


def _reconcile_launcher_promotion(gid: int, *, stage: Path | None = None) -> None:
    """Recover only the exact atomic exchange; never replay an unknown write."""
    stage = LAUNCH_STAGE if stage is None else stage
    version = _stage_version(stage)
    if not stage.exists() and not stage.is_symlink():
        # A separately sealed initial v3 installation has no legacy stage.
        require(stage == LAUNCH_STAGE, "LAUNCH_PREDECESSOR_MISSING")
        return
    inactive()
    new, old = _launcher_material(LAUNCH), _launcher_material(stage)
    require(new[0].get("schema_version") == version, "LAUNCH_RECONCILE_STAGE_GENERATION")
    intent = _launcher_promotion_intent(old, new)
    backup = _promotion_backup(new[0]["commit"])
    directory(backup, 0, 0, 0o700)
    saved = json.loads(read_exact(backup / "intent.json", 0, 0, 0o600))
    require(set(saved) == set(intent) | {"before"}
            and all(saved[k] == v for k, v in intent.items()),
            "LAUNCH_PROMOTION_INTENT_DRIFT")
    state = last_event(backup)
    if state == "COMMITTED":
        return
    require(state == "EXCHANGE_INTENT", "LAUNCH_PROMOTION_UNKNOWN")
    old_marker = json.loads(read_exact(MARKER, 0, gid, 0o640))
    verify_prior(old_marker, prior_material(old_marker), closure_material(DIR))
    require(snapshot() == saved["before"], "LAUNCH_PROMOTION_NEIGHBOR_DRIFT")
    journal_event(backup, "COMMITTED")


def main() -> int:
    import fcntl
    import grp

    launch_path = Path(__file__).parent
    require(sys.platform == "linux" and os.geteuid() == 0 and len(sys.argv) == 1
            and launch_path in (LAUNCH, LAUNCH_STAGE, LAUNCH_STAGE_V4, LAUNCH_STAGE_V5)
            and Path(__file__) == launch_path / "controller.py",
            "SEALED_ROOT_NOARG_REQUIRED")
    seal, _raw, _manifest = _launcher_material(launch_path)
    version = seal.get("schema_version")
    permanent = version in (3, 4, 5)
    promoting = launch_path in (LAUNCH_STAGE, LAUNCH_STAGE_V4, LAUNCH_STAGE_V5)
    require(not promoting or version == _stage_version(launch_path),
            "LAUNCH_PROMOTION_STAGE_REQUIRED")
    commit, tree = seal["commit"], seal["tree"]
    material = source_material(commit, tree, seal["blobs"])
    if not permanent:
        _verify_source_head(commit, tree)
        require((SOURCE / FILES[-1][0]).read_bytes() == material[FILES[-1][0]],
                "UNIT_SOURCE_DRIFT")
    fd = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
    try:
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == s.st_gid == 0
                and stat.S_IMODE(s.st_mode) == 0o600, "RELEASE_LOCK_IDENTITY")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(preflight_args())
        gid = grp.getgrnam("cripta").gr_gid
        if promoting:
            if launch_path == LAUNCH_STAGE_V4:
                _reconcile_launcher_promotion(gid)
            elif launch_path == LAUNCH_STAGE_V5:
                _reconcile_launcher_promotion(gid, stage=LAUNCH_STAGE_V4)
            proof = _promote_permanent_launcher(gid, stage=launch_path)
        elif permanent:
            stage = {3: LAUNCH_STAGE, 4: LAUNCH_STAGE_V4, 5: LAUNCH_STAGE_V5}[version]
            _reconcile_launcher_promotion(gid, stage=stage)
            proof = _permanent_update(seal, material, gid)
        else:
            _verify_source_head(commit, tree)
            proof = deploy(commit, tree, seal["reviewed_head"], material, gid)
        print(json.dumps(proof, sort_keys=True))
        return 0
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print("MANAGEMENT_CLOSURE_BLOCKED:" + (str(exc) if isinstance(exc, Blocked)
                                               else type(exc).__name__), file=sys.stderr)
        raise SystemExit(2) from None

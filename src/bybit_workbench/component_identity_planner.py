"""#865 shared ownership planner and unprivileged management closure proof.

Candidate path ownership is never a release grant. Actual runtime deltas need
verified source blob, installed identity and, if bytes differ, ABI evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import stat
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
Ownership = Literal["GLOBAL_RUNTIME_OWNED", "COMPONENT_OWNED",
                    "MANAGEMENT_CLOSURE_OWNED", "NON_RUNTIME_EXACT", "UNKNOWN"]
NON_RUNTIME_EXACT = frozenset({
    "README.md", "AGENTS.md", "operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt",
})
MANAGEMENT_OBJECTS = {
    "operations/infrastructure/cripta-release-controller":
        ("/usr/local/libexec/cripta-release-controller/cripta-release-controller", "0755"),
    "operations/infrastructure/release_controller_gate.py":
        ("/usr/local/libexec/cripta-release-controller/release_controller_gate.py", "0644"),
    "operations/infrastructure/release_controller_github.py":
        ("/usr/local/libexec/cripta-release-controller/release_controller_github.py", "0644"),
    "operations/systemd/cripta-release-controller.service":
        ("/etc/systemd/system/cripta-release-controller.service", "0644"),
}
MANAGEMENT_UNIT = "cripta-release-controller.service"
MANAGEMENT_RW = frozenset({
    "/srv/cripta/source_checkout", "/srv/cripta/runtime", "/srv/cripta/components",
    "/srv/cripta/dashboard-ui", "/data/cripta/research/tooling",
    "/data/cripta/script_archive/release_backups",
    "/data/cripta/datasets/raw/bybit_public_trades_daily_v1", "/var/lib/cripta/release",
    "/var/lib/cripta/release-controller", "/etc/cripta", "/etc/systemd/system",
    "/usr/local/sbin", "/usr/local/libexec/cripta-release-controller", "/run/lock",
})
MANAGEMENT_ENV = frozenset({
    "PYTHONPATH=", "PYTHONNOUSERSITE=1", "PYTHONDONTWRITEBYTECODE=1",
    "PATH=/usr/sbin:/usr/bin:/sbin:/bin",
})
FIXED_UNIT = {
    "Id": MANAGEMENT_UNIT, "User": "root", "Group": "root",
    "ProtectSystem": "strict", "NoNewPrivileges": "yes", "WorkingDirectory": "",
    "ActiveState": "inactive", "MainPID": "0", "NRestarts": "0",
    "FragmentPath": MANAGEMENT_OBJECTS["operations/systemd/cripta-release-controller.service"][0],
    "DropInPaths": "", "NeedDaemonReload": "no", "Type": "oneshot",
}
MANAGEMENT_FIELDS = tuple(FIXED_UNIT) + ("ExecStart", "ReadWritePaths", "Environment")


class IdentityBlocked(ValueError):
    """Missing, unknown, forged or inconsistent evidence."""


def require(condition: bool, predicate: str) -> None:
    if not condition:
        raise IdentityBlocked(predicate)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def git_blob(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def valid_path(path: str) -> bool:
    return bool(path and not path.startswith("/") and "\\" not in path
                and not any(c in path for c in ("\0", "\r", "\n"))
                and all(part not in ("", ".", "..") for part in path.split("/")))


def is_non_runtime_exact(path: str) -> bool:
    """Candidate review class; proven runtime dependency overrides this class."""
    return valid_path(path) and (
        path in NON_RUNTIME_EXACT
        or (path.startswith("docs/") and path.endswith(".md"))
        or path.startswith(("research/", "scripts/research/", "tests/research/"))
        or (path.startswith("tests/test_") and path.endswith(".py") and path.count("/") == 1)
    )


@dataclass(frozen=True, slots=True)
class PathObservation:
    """Already independently verified observations, not caller authorization."""
    source_blob: str
    owner: str
    owner_class: Ownership
    source_sha256: str
    installed_sha256: str
    attestation_sha256: str
    compatibility_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class DeltaPath:
    path: str
    ownership: Ownership
    owner: str | None
    blocker: str | None


def classify_path(path: str, *, source_blob: str,
                  observation: PathObservation | None = None,
                  runtime_dependency: bool = False,
                  reviewed_source_only_blob: str | None = None) -> DeltaPath:
    if not valid_path(path) or SHA.fullmatch(source_blob) is None:
        return DeltaPath(path, "UNKNOWN", None, "INVALID_PATH_OR_GIT_BLOB")
    if observation is None:
        if (is_non_runtime_exact(path) or reviewed_source_only_blob == source_blob) \
                and not runtime_dependency:
            return DeltaPath(path, "NON_RUNTIME_EXACT", None, None)
        return DeltaPath(path, "UNKNOWN", None, "TRADING_OR_UNKNOWN_SOURCE_DELTA")
    o = observation
    if (o.source_blob != source_blob or not o.owner
            or o.owner_class not in {"GLOBAL_RUNTIME_OWNED", "COMPONENT_OWNED",
                                     "MANAGEMENT_CLOSURE_OWNED"}
            or any(DIGEST.fullmatch(v) is None for v in
                   (o.source_sha256, o.installed_sha256, o.attestation_sha256))
            or (o.owner_class == "MANAGEMENT_CLOSURE_OWNED"
                and (path not in MANAGEMENT_OBJECTS or o.owner != "MANAGEMENT_CONTROLLER"))
            or (path in MANAGEMENT_OBJECTS and o.owner_class != "MANAGEMENT_CLOSURE_OWNED")
            or (o.source_sha256 != o.installed_sha256 and
                (o.owner_class == "MANAGEMENT_CLOSURE_OWNED"
                 or o.compatibility_sha256 is None
                 or DIGEST.fullmatch(o.compatibility_sha256) is None))):
        return DeltaPath(path, "UNKNOWN", None, "COMPONENT_PATH_PROOF_INVALID")
    return DeltaPath(path, o.owner_class, o.owner, None)


def plan_verified_delta(changed: Mapping[str, str], *,
                        observations: Mapping[str, PathObservation],
                        runtime_dependencies: frozenset[str] = frozenset(),
                        reviewed_source_only: Mapping[str, str] | None = None,
                        ) -> tuple[DeltaPath, ...]:
    require(set(observations) <= set(changed), "EXTRANEOUS_DELTA_OBSERVATION")
    return tuple(classify_path(path, source_blob=blob,
                               observation=observations.get(path),
                               runtime_dependency=path in runtime_dependencies,
                               reviewed_source_only_blob=(reviewed_source_only or {}).get(path))
                 for path, blob in sorted(changed.items()))


def normalize_management_unit(properties: Mapping[str, str]) -> dict[str, object]:
    require(all(properties.get(k) == v for k, v in FIXED_UNIT.items()),
            "MANAGEMENT_UNIT_PROPERTIES")
    argv = ["/usr/bin/python3", MANAGEMENT_OBJECTS[
        "operations/infrastructure/cripta-release-controller"][0]]
    prefix = "{ path=" + argv[0] + " ; argv[]=" + " ".join(argv) + " ; ignore_errors=no ;"
    command = properties.get("ExecStart", "")
    require(command.startswith(prefix) and command.count("argv[]=") == 1,
            "MANAGEMENT_EXECSTART")
    paths = shlex.split(properties.get("ReadWritePaths", ""))
    paths = [v[1:] if v == "-/srv/cripta/components" else v for v in paths]
    require(len(paths) == len(MANAGEMENT_RW) and set(paths) == MANAGEMENT_RW,
            "MANAGEMENT_RW_PATHS")
    env = shlex.split(properties.get("Environment", ""))
    require(len(env) == len(MANAGEMENT_ENV) and set(env) == MANAGEMENT_ENV,
            "MANAGEMENT_ENVIRONMENT")
    return {**FIXED_UNIT, "ExecStart": argv, "ReadWritePaths": sorted(paths),
            "Environment": sorted(env)}


def read_root_file(path: Path, *, gid: int, mode: int) -> bytes:
    import os

    require(path.resolve() == path, "ATTESTATION_PATH_DRIFT:" + str(path))
    flags = os.O_RDONLY
    for flag in ("O_NOFOLLOW", "O_NONBLOCK"):
        flags |= getattr(os, flag)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1
                and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (0, gid, mode)
                and 0 < s.st_size <= 16 * 1024 * 1024,
                "ATTESTATION_METADATA_DRIFT:" + str(path))
        data = f.read()
        require(len(data) == s.st_size, "ATTESTATION_FILE_SIZE_DRIFT:" + str(path))
        return data


def git_read(source: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(source), *args],
                                   stderr=subprocess.DEVNULL, timeout=20)


def management_unit_properties() -> dict[str, str]:
    raw = subprocess.check_output(
        ["systemctl", "show", "--no-pager",
         *["--property=" + k for k in MANAGEMENT_FIELDS], MANAGEMENT_UNIT],
        text=True, stderr=subprocess.DEVNULL, timeout=5)
    return dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)


def validate_management_record(record: object, *, source: Path, head: str,
                               properties: Mapping[str, str],
                               live_files: Mapping[str, bytes]) -> dict[str, PathObservation]:
    """Root-attested reviewed tree + exact Git/bytes + current manager state.

    The reviewed PR SHA is historical attestation metadata: a squash merge
    need not retain the PR head locally. The merged source tree must match
    the root-generated seal. Never open the protected unit file as cripta.
    """
    require(isinstance(record, dict), "MANAGEMENT_MARKER_MISSING_OR_INVALID")
    assert isinstance(record, dict)
    require(set(record) == {"schema_version", "management_controller_commit",
                            "source_tree", "reviewed_head", "objects",
                            "effective_systemd", "sealing", "seal_sha256"}
            and record.get("schema_version") == 2, "MANAGEMENT_MARKER_SCHEMA")
    payload = {k: v for k, v in record.items() if k != "seal_sha256"}
    require(record.get("seal_sha256") == digest(canonical(payload)), "MANAGEMENT_SEAL")
    commit = record.get("management_controller_commit")
    tree = record.get("source_tree")
    reviewed = record.get("reviewed_head")
    require(all(isinstance(x, str) and SHA.fullmatch(x) is not None
                for x in (head, commit, tree, reviewed)), "MANAGEMENT_COMMIT_FORMAT")
    assert isinstance(commit, str)
    require(git_read(source, "rev-parse", commit + "^{tree}").decode().strip() == tree,
            "MANAGEMENT_SOURCE_TREE")
    git_read(source, "merge-base", "--is-ancestor", commit, head)
    require(record.get("effective_systemd") == normalize_management_unit(properties),
            "MANAGEMENT_EFFECTIVE_UNIT_DRIFT")
    require(record.get("sealing") == {
        "result": "PASS", "directory": "/usr/local/libexec/cripta-release-controller",
        "directory_mode": "0755", "bytecode_cache": "ABSENT_AND_DISABLED",
        "controller_started": False,
    }, "MANAGEMENT_SEALING_CONTRACT")
    objects = record.get("objects")
    require(isinstance(objects, dict) and set(objects) == set(MANAGEMENT_OBJECTS),
            "MANAGEMENT_CLOSURE_FILE_SET")
    assert isinstance(objects, dict)
    require(set(live_files) == {p for p in MANAGEMENT_OBJECTS if not p.endswith(".service")},
            "MANAGEMENT_LIVE_OBJECT_SET")
    result = {}
    for path, (installed, mode) in MANAGEMENT_OBJECTS.items():
        raw = git_read(source, "show", commit + ":" + path)
        require(raw == git_read(source, "show", head + ":" + path),
                "MANAGEMENT_SOURCE_DELTA:" + path)
        expected = {"source_commit": commit, "source_blob": git_blob(raw),
                    "installed_sha256": digest(raw), "installed_path": installed,
                    "owner": "root", "group": "root", "uid": 0, "gid": 0, "mode": mode}
        require(objects[path] == expected, "MANAGEMENT_OBJECT_DRIFT:" + path)
        if path in live_files:
            require(live_files[path] == raw, "MANAGEMENT_INSTALLED_BYTES_DRIFT:" + path)
        result[path] = PathObservation(git_blob(raw), "MANAGEMENT_CONTROLLER",
                                       "MANAGEMENT_CLOSURE_OWNED", digest(raw), digest(raw),
                                       str(record["seal_sha256"]))
    return result


def observe_management_closure(*, source: Path, head: str,
                               release_state: Path) -> tuple[str, dict[str, PathObservation]]:
    import importlib

    gid = int(importlib.import_module("grp").getgrnam("cripta").gr_gid)
    s = release_state.lstat()
    require(release_state.resolve() == release_state
            and stat.S_ISDIR(s.st_mode) and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode))
            == (0, gid, 0o750), "MANAGEMENT_STATE_DIRECTORY")
    marker = read_root_file(release_state / "MANAGEMENT_CONTROLLER_DEPLOY.json",
                            gid=gid, mode=0o640)
    record = json.loads(marker)
    directory = Path("/usr/local/libexec/cripta-release-controller")
    s = directory.lstat()
    require(directory.resolve() == directory and stat.S_ISDIR(s.st_mode)
            and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (0, 0, 0o755),
            "MANAGEMENT_DIRECTORY_DRIFT")
    expected_names = {Path(v[0]).name for p, v in MANAGEMENT_OBJECTS.items()
                      if not p.endswith(".service")}
    require({p.name for p in directory.iterdir()} == expected_names,
            "MANAGEMENT_UNEXPECTED_FILE_OR_CACHE")
    live = {p: read_root_file(Path(v[0]), gid=0, mode=int(v[1], 8))
            for p, v in MANAGEMENT_OBJECTS.items() if not p.endswith(".service")}
    result = validate_management_record(record, source=source, head=head,
                                        properties=management_unit_properties(),
                                        live_files=live)
    return str(record["management_controller_commit"]), result

"""Read-only Gateway consumer proof of separately sealed dependencies."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

from bybit_workbench.component_identity_planner import digest, require

BUNDLE_PARENT = Path("/srv/cripta/components/dependencies")
RELEASES = Path("/srv/cripta/components/gateway/releases")
MANIFEST = "GATEWAY_COMPONENT_MANIFEST.json"
RETAINED_DEPLOY = "GATEWAY_RETAINED_DEPLOY.json"
SITE = "usr/lib/python3.12/site-packages"
LAUNCHER = "usr/bin/python"
PYTHON = "usr/bin/python3.12"
LOADER = "usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
DEPLOY_SCHEMA = "CRIPTA_GATEWAY_DEPENDENCY_DEPLOY_V3"


def bundle_path(value: str) -> Path:
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None,
            "GATEWAY_DEPENDENCY_DIGEST")
    return BUNDLE_PARENT / value


def _directory(path: Path, mode: int | None = None) -> None:
    info = path.lstat()
    require(path.resolve() == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == 0 and not info.st_mode & 0o022
            and (mode is None or stat.S_IMODE(info.st_mode) == mode),
            "GATEWAY_DEPENDENCY_DIRECTORY")


def _file(path: Path, mode: int) -> os.stat_result:
    info = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(info.st_mode)
            and info.st_uid == 0 and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == mode, "GATEWAY_DEPENDENCY_FILE")
    return info


def _file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dependency_records(value: str) -> tuple[Path, dict[str, Any]]:
    root = bundle_path(value)
    _directory(root.parent)
    _directory(root, 0o555)
    path = root / "DEPENDENCY_MANIFEST.json"
    info = _file(path, 0o444)
    require(0 < info.st_size <= 8 * 1024**2, "GATEWAY_DEPENDENCY_MANIFEST_SIZE")
    raw = path.read_bytes()
    require(digest(raw) == value, "GATEWAY_DEPENDENCY_MANIFEST")
    record = json.loads(raw)
    require(isinstance(record, dict) and set(record) == {"schema", "inputs", "files"}
            and type(record["schema"]) is int and record["schema"] == 1,
            "GATEWAY_DEPENDENCY_SCHEMA")
    files = record["files"]
    require(isinstance(files, dict) and 0 < len(files) <= 20000
            and {LAUNCHER, PYTHON, LOADER} <= files.keys(), "GATEWAY_DEPENDENCY_INVENTORY")
    for relative in (LAUNCHER, PYTHON, LOADER):
        check_dependency_file(root, files, relative, executable=True)
    return root, files


def check_dependency_file(root: Path, files: dict[str, Any], name: str, *,
                          executable: bool = False) -> None:
    row = files.get(name)
    require(isinstance(row, dict) and set(row) == {"sha256", "size", "mode"}
            and type(row["mode"]) is int and row["mode"] in (0o444, 0o555)
            and (not executable or row["mode"] == 0o555),
            "GATEWAY_DEPENDENCY_FILE_RECORD")
    assert isinstance(row, dict)
    path = root / name
    require(path.is_relative_to(root) and path.resolve() == path,
            "GATEWAY_DEPENDENCY_FILE_PATH")
    info = _file(path, row["mode"])
    require(info.st_size == row["size"] and _file_hash(path) == row["sha256"],
            "GATEWAY_DEPENDENCY_FILE_BYTES")


def pythonpath(root: Path, dependency: Path | None = None) -> str:
    result = str(root / "src") + ":" + str(root)
    return result if dependency is None else result + ":" + str(dependency / SITE)


def dashboard_command(root: Path, dependency: Path | None = None) -> list[str]:
    entry = str(root / "operations/dashboard/app.py")
    if dependency is None:
        return [str(root / ".venv/bin/python"), "-B", entry]
    return [str(dependency / LAUNCHER), "-B", "-S", "-P", entry]


def operator_command(root: Path, dependency: Path | None, action: str) -> list[str]:
    if dependency is None:
        return ["/usr/local/libexec/cripta-gateway-prearm", action]
    return [str(dependency / LAUNCHER), "-B", "-S", "-P",
            str(root / "operations/infrastructure/gateway_prearm_operator.py"), action]


def loader_argv(dependency: Path, command: list[str]) -> list[str]:
    launcher = str(dependency / LAUNCHER)
    require(len(command) >= 5 and command[:4] == [launcher, "-B", "-S", "-P"],
            "GATEWAY_DEPENDENCY_COMMAND")
    base = str(dependency / "usr/bin") + "/../lib/x86_64-linux-gnu"
    return [base + "/ld-linux-x86-64.so.2", "--inhibit-cache", "--library-path", base,
            "--argv0", launcher, str(dependency / PYTHON), *command[1:]]


def unit_bytes(template: bytes, root: Path, dependency: Path | None, *,
               dashboard: bool) -> bytes:
    """Render the historical template; change only root and dependency."""
    require(root.parent == RELEASES and re.fullmatch(r"[a-f0-9]{40}", root.name) is not None,
            "GATEWAY_DEPENDENCY_SOURCE_ROOT")
    require(len(template) <= 16384 and b"@GATEWAY_ROOT@" in template,
            "GATEWAY_DEPENDENCY_UNIT_TEMPLATE")
    raw = template.replace(b"@GATEWAY_ROOT@", os.fsencode(root))
    if dependency is None:
        return raw
    if not dashboard:
        prior = ("ExecStart=" + " ".join(operator_command(root, None, "%i")) + "\n").encode()
        selected = (
            "ExecStart=" + " ".join(operator_command(root, dependency, "%i")) + "\n"
        ).encode()
        require(raw.count(prior) == 1
                and [x for x in raw.splitlines() if x.startswith(b"ExecStart=")] == [prior[:-1]],
                "GATEWAY_DEPENDENCY_OPERATOR_SCOPE")
        result = raw.replace(prior, selected)
        require(result.replace(selected, prior) == raw, "GATEWAY_DEPENDENCY_OPERATOR_DELTA")
        return result
    prior = ("ExecStart=" + " ".join(dashboard_command(root)) + "\n").encode()
    selected = ("ExecStart=" + " ".join(dashboard_command(root, dependency)) + "\n").encode()
    old_env = ("Environment=PYTHONPATH=" + pythonpath(root) + "\n").encode()
    new_env = ("Environment=PYTHONPATH=" + pythonpath(root, dependency) + "\n").encode()
    require(raw.count(prior) == raw.count(old_env) == 1
            and [x for x in raw.splitlines() if x.startswith(b"ExecStart=")] == [prior[:-1]]
            and [x for x in raw.splitlines() if x.startswith(b"Environment=PYTHONPATH=")]
            == [old_env[:-1]], "GATEWAY_DEPENDENCY_UNIT_SCOPE")
    result = raw.replace(prior, selected).replace(old_env, new_env)
    require(result.replace(selected, prior).replace(new_env, old_env) == raw,
            "GATEWAY_DEPENDENCY_UNIT_DELTA")
    return result


def _ticks(proc: Path) -> str:
    return (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


def verify_loaded(value: str, pid: int) -> None:
    """Read the actual mapped executable closure, not just sys.prefix."""
    dependency, files = dependency_records(value)
    require(type(pid) is int and pid > 0, "GATEWAY_DEPENDENCY_PID")
    proc = Path("/proc") / str(pid)
    before = _ticks(proc)
    require(os.readlink(proc / "exe") == str(dependency / LOADER),
            "GATEWAY_DEPENDENCY_LOADER")
    mapped: set[str] = set()
    for line in (proc / "maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) != 6 or not fields[5].startswith("/") or fields[4] == "0":
            continue
        require(not fields[5].endswith(" (deleted)"), "GATEWAY_DEPENDENCY_DELETED")
        path = Path(fields[5])
        major, minor = (int(n, 16) for n in fields[3].split(":"))
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            require(stat.S_ISREG(info.st_mode) and
                    (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
                    == (major, minor, int(fields[4])), "GATEWAY_DEPENDENCY_MAPPED_INODE")
            if handle.read(4) == b"\x7fELF":
                require(path.is_relative_to(dependency) and path.resolve() == path,
                        "GATEWAY_DEPENDENCY_EXTERNAL_ELF")
                name = path.relative_to(dependency).as_posix()
                if name not in mapped:
                    check_dependency_file(dependency, files, name)
                mapped.add(name)
    require({LOADER, PYTHON} <= mapped and _ticks(proc) == before,
            "GATEWAY_DEPENDENCY_LOADED_IDENTITY")


def verify_interpreter(root: Path, manifest: dict[str, Any] | None = None) -> Path | None:
    if manifest is None:
        from bybit_workbench.gateway_component_manifest import checked_seal
        from bybit_workbench.gateway_live_components import gid
        from bybit_workbench.component_identity_planner import read_root_file

        manifest = checked_seal(read_root_file(root / MANIFEST, gid=gid(), mode=0o440))
    value = manifest.get("dependency_digest")
    if value is None:
        require(Path(sys.prefix).resolve() == root / ".venv", "GATEWAY_INTERPRETER")
        return None
    dependency, _ = dependency_records(value)
    require(Path(sys.prefix).resolve() == Path(sys.base_prefix).resolve() == dependency / "usr"
            and Path(sys.executable) == dependency / LAUNCHER
            and bool(sys.flags.no_site and sys.flags.safe_path and sys.flags.dont_write_bytecode)
            and os.environ.get("PYTHONPATH") == pythonpath(root, dependency)
            and all(Path(p).is_absolute() and (
                Path(p).is_relative_to(root) or Path(p).is_relative_to(dependency)
            ) for p in sys.path)
            and str(dependency / SITE) in sys.path, "GATEWAY_DEPENDENCY_INTERPRETER")
    verify_loaded(value, os.getpid())
    return dependency

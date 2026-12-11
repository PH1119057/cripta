"""Offline common dependency candidate; never installs packages or starts production.

The checked-out Git input lock binds package versions and archive hashes.
The resulting manifest/recipe are candidate evidence for independent review;
only the existing controller may later materialize and activate root seals.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import select
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import component_dependency_closure as dep

_STDLIB = "usr/lib/python3.12/"
_LIB = "usr/lib/x86_64-linux-gnu/"
_SITE = _STDLIB + "site-packages/"
_PYTHON = "usr/bin/python3.12"
_PARENT = Path("/data/cripta/research/testenvs/component_release_849")
_LOCK = "operations/infrastructure/component_dependency_inputs.json"
_PIP = Path("/srv/cripta/components/entry_observer/releases/3ca8a06eb1781a35d527e5d7763e84009ca3ead9/.venv/bin/python")


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("DEPENDENCY_CANDIDATE_" + reason)


def _os_target(name: str) -> str | None:
    name = name.removeprefix("./")
    if name.startswith("lib/x86_64-linux-gnu/"):
        name = "usr/" + name
    if not (name == _PYTHON or name.startswith((_LIB, _STDLIB))):
        return None
    if "__pycache__" in name.split("/") or name.endswith((".pyc", ".pyo")):
        return None
    # -S disables sitecustomize and implicit distribution site handling.
    if name == _STDLIB + "sitecustomize.py":
        return None
    _need(dep._valid_path(name), "OS_MEMBER_PATH")
    return name


def _wheel_target(name: str) -> str | None:
    _need(dep._valid_path(name), "WHEEL_MEMBER_PATH")
    parts = name.split("/")
    if parts[0].endswith(".data"):
        if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
            return None
        name = "/".join(parts[2:])
    if name.endswith((".pyc", ".pyo")) or "__pycache__" in parts:
        return None
    return _SITE + name


def _row(raw: bytes, mode: int) -> dict[str, Any]:
    return {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw),
            "mode": 0o555 if mode & 0o111 or raw.startswith(b"\x7fELF") else 0o444}


def _alias_target(name: str, link: str, hard: bool) -> str:
    target = (link.lstrip("/") if link.startswith("/") or hard else
              posixpath.normpath(posixpath.join(posixpath.dirname(name), link)))
    result = _os_target(posixpath.normpath(target))
    _need(result is not None, "EXTERNAL_ALIAS")
    assert result is not None
    return result


def derive(cache: Path, inputs: dict[str, str]) -> tuple[bytes, bytes]:
    """Derive a reviewable file recipe from exact archives, without extracting links."""
    files: dict[str, Any] = {}
    recipe: dict[str, list[str]] = {}
    aliases: dict[str, str] = {}

    def add(target: str, row: dict[str, Any], package: str, member: str) -> None:
        _need(target not in aliases and (target not in files or files[target] == row),
              "DUPLICATE_FILE")
        if target not in files:
            files[target] = row
            recipe[target] = [package, member]

    for name, expected in sorted(inputs.items()):
        path = cache / name
        _need(dep._valid_path(name) and path.parent == cache
              and path.is_file() and not path.is_symlink()
              and dep._file_digest(path) == expected, "PACKAGE_HASH")
        if name.endswith(".deb"):
            with tempfile.TemporaryFile(dir=cache) as data:
                dep._deb_payload(path, data)
                with tarfile.open(fileobj=data, mode="r:") as archive:
                    for i, member in enumerate(archive):
                        _need(i < 50000, "PACKAGE_MEMBER_LIMIT")
                        if member.isdir():
                            continue
                        original = member.name.removeprefix("./")
                        target = _os_target(original)
                        if target is None:
                            continue
                        if member.issym() or member.islnk():
                            alias = _alias_target(target, member.linkname, member.islnk())
                            _need(target not in files and aliases.get(target, alias) == alias,
                                  "ALIAS_CONFLICT")
                            aliases[target] = alias
                            continue
                        _need(member.isfile() and 0 <= member.size <= 64 * 1024**2,
                              "OS_MEMBER")
                        stream = archive.extractfile(member)
                        assert stream is not None
                        with stream:
                            raw = stream.read()
                        add(target, _row(raw, member.mode), name, original)
        elif name.endswith(".whl"):
            with zipfile.ZipFile(path) as wheel:
                _need(len(wheel.infolist()) <= 50000, "WHEEL_MEMBER_LIMIT")
                for entry in wheel.infolist():
                    if entry.is_dir():
                        continue
                    target = _wheel_target(entry.filename)
                    if target is None:
                        continue
                    mode = entry.external_attr >> 16
                    _need(stat.S_IFMT(mode) in (0, stat.S_IFREG)
                          and not entry.flag_bits & 1 and entry.file_size <= 64 * 1024**2,
                          "WHEEL_MEMBER")
                    add(target, _row(wheel.read(entry), mode), name, entry.filename)
        else:
            raise RuntimeError("DEPENDENCY_CANDIDATE_PACKAGE_FORMAT")

    def resolve(alias: str) -> str:
        seen = {alias}
        target = aliases[alias]
        while target in aliases:
            _need(target not in seen, "ALIAS_CYCLE")
            seen.add(target)
            target = aliases[target]
        _need(target in files, "ALIAS_TARGET_MISSING:" + alias)
        return target

    for alias in sorted(aliases):
        target = resolve(alias)
        files[alias] = files[target]
        recipe[alias] = recipe[target]
    files[dep._LAUNCHER] = _row(dep.LAUNCHER, 0o755)
    used = {row[0] for row in recipe.values()}
    raw = dep.canonical({"schema": 1, "inputs": {k: inputs[k] for k in sorted(used)},
                         "files": files})
    mapping = dep.canonical(recipe)
    dep._records(raw, dep.digest(raw))
    return raw, mapping


def _run(args: list[str], *, cwd: Path, timeout: int, env: dict[str, str]) -> None:
    subprocess.run(args, cwd=cwd, env=env, check=True, timeout=timeout,
                   stdin=subprocess.DEVNULL)


def _secure_input(path: Path, expected: str, size: int | None = None) -> None:
    """Repair only a hash-verified archive owned by the current scratch actor."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        _need(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
              and info.st_nlink == 1 and 0 < info.st_size <= dep._LIMIT
              and (size is None or info.st_size == size)
              and hashlib.file_digest(handle, "sha256").hexdigest() == expected,
              "CACHE_ARCHIVE_IDENTITY")
        os.fchmod(handle.fileno(), 0o600)
        actual = path.lstat()
        _need((actual.st_dev, actual.st_ino, actual.st_uid, actual.st_nlink)
              == (info.st_dev, info.st_ino, info.st_uid, 1)
              and stat.S_IMODE(actual.st_mode) == 0o600, "CACHE_ARCHIVE_DRIFT")


def _cached_inputs(repo: Path, cache: Path) -> dict[str, str]:
    dep._directory(cache, os.geteuid())
    lock = json.loads((repo / _LOCK).read_bytes())
    inputs = {}
    for package in lock["packages"]:
        name = package["package"] + ".deb"
        _secure_input(cache / name, package["sha256"], package["size"])
        inputs[name] = package["sha256"]
    wheel_lock = repo / lock["wheel_lock"]
    allowed = set(re.findall(r"--hash=sha256:([a-f0-9]{64})", wheel_lock.read_text()))
    found = set()
    for wheel in sorted(cache.glob("*.whl")):
        expected = dep._file_digest(wheel)
        _need(expected in allowed and expected not in found, "WHEEL_HASH")
        _secure_input(wheel, expected)
        found.add(expected)
        inputs[wheel.name] = expected
    _need(found == allowed and set(p.name for p in cache.iterdir())
          == set(inputs) | {"debs", "wheels"}, "CACHE_INPUT_SET")
    return inputs


def _download(repo: Path, cache: Path, env: dict[str, str]) -> dict[str, str]:
    lock = json.loads((repo / _LOCK).read_bytes())
    _need(lock["schema"] == 1 and lock["platform"] == "ubuntu-24.04-amd64",
          "PLATFORM")
    packages = lock["packages"]
    _need(len(packages) == len({p["package"] for p in packages}), "PACKAGE_SET")
    debs = cache / "debs"
    wheels = cache / "wheels"
    debs.mkdir(mode=0o700)
    wheels.mkdir(mode=0o700)
    _run(["/usr/bin/apt-get", "download", *[
        p["package"] + ":" + p["architecture"] + "=" + p["version"] for p in packages
    ]], cwd=debs, timeout=180, env=env)
    by_hash = {dep._file_digest(p): p for p in debs.glob("*.deb")}
    inputs: dict[str, str] = {}
    for package in packages:
        expected = package["sha256"]
        _need(expected in by_hash and by_hash[expected].stat().st_size == package["size"],
              "DEB_HASH")
        name = package["package"] + ".deb"
        by_hash[expected].rename(cache / name)
        inputs[name] = expected
    _need(len(by_hash) == len(packages), "DEB_SET")
    wheel_lock = repo / lock["wheel_lock"]
    _run([str(_PIP), "-B", "-m", "pip", "--isolated", "download",
          "--disable-pip-version-check", "--no-cache-dir", "--only-binary=:all:",
          "--no-deps", "--require-hashes", "-r", str(wheel_lock), "--dest", str(wheels)],
         cwd=cache, timeout=180, env=env)
    allowed = set(re.findall(r"--hash=sha256:([a-f0-9]{64})", wheel_lock.read_text()))
    found = set()
    for wheel in sorted(wheels.glob("*.whl")):
        digest = dep._file_digest(wheel)
        _need(digest in allowed and digest not in found, "WHEEL_HASH")
        found.add(digest)
        wheel.rename(cache / wheel.name)
        inputs[wheel.name] = digest
    _need(found == allowed, "WHEEL_SET")
    verified = _cached_inputs(repo, cache)
    _need(verified == inputs, "CACHE_INPUT_DRIFT")
    return verified


def _smoke(root: Path, env: dict[str, str]) -> dict[str, Any]:
    program = """import json,sys,ssl,sqlite3,psycopg,pydantic,sqlalchemy,websocket,greenlet
assert sqlite3.connect(":memory:").execute("SELECT 1").fetchone() == (1,)
print(json.dumps({"python":sys.version,"prefix":sys.prefix,"openssl":ssl.OPENSSL_VERSION,
 "sqlite":sqlite3.sqlite_version,"libpq":psycopg.pq.version(),"psycopg":psycopg.__version__,
 "pydantic":pydantic.__version__,"sqlalchemy":sqlalchemy.__version__,
 "websocket":websocket.__version__,"greenlet":greenlet.__version__}),flush=True)
sys.stdin.readline()
"""
    with subprocess.Popen([str(root / dep._LAUNCHER), "-B", "-S", "-P", "-c", program],
                          env={**env, "PYTHONPATH": str(root / _SITE)},
                          cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True) as process:
        try:
            assert process.stdout is not None and process.stdin is not None
            _need(bool(select.select([process.stdout], [], [], 30)[0]), "IMPORT_TIMEOUT")
            line = process.stdout.readline()
            result = json.loads(line)
            _need(Path(result["prefix"]).resolve() == root / "usr", "PYTHON_PREFIX")
            dep.verify_loaded(root, process.pid)
            process.stdin.write("\n")
            process.stdin.flush()
            _need(process.wait(timeout=10) == 0, "IMPORT_EXIT")
            return result
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def _write_receipt(path: Path, result: dict[str, Any]) -> None:
    """Persist exact candidate evidence with restrictive mode despite default ACL."""
    raw = dep.canonical(result)
    with path.open("xb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--resume-work", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    repo = Path(__file__).resolve().parents[2]
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0",
           "PYTHONDONTWRITEBYTECODE": "1"}
    _need(os.geteuid() == 107 and re.fullmatch(r"[a-f0-9]{40}", args.expected_commit)
          is not None, "ACTOR_SOURCE")
    head = subprocess.check_output(["/usr/bin/git", "-C", str(repo), "rev-parse", "HEAD"],
                                   env=env, text=True).strip()
    dirty = subprocess.check_output(["/usr/bin/git", "-C", str(repo), "status",
                                     "--porcelain=v1"], env=env, text=True)
    _need(head == args.expected_commit and not dirty, "SOURCE_DRIFT")
    if args.resume_work is None:
        work = Path(tempfile.mkdtemp(prefix="common-dependency-candidate-", dir=_PARENT))
    else:
        work = args.resume_work
        _need(work.parent == _PARENT and work.name.startswith("common-dependency-candidate-")
              and work.resolve() == work and not (work / "receipt.json").exists(),
              "RESUME_SCOPE")
        dep._directory(work, os.geteuid())
    print("CANDIDATE_WORK=" + str(work), flush=True)
    cache = work / "packages"
    parent = work / "bundles"
    env["HOME"] = str(work)
    if args.resume_work is None:
        cache.mkdir(mode=0o700)
        parent.mkdir(mode=0o700)
        inputs = _download(repo, cache, env)
    else:
        dep._directory(parent, os.geteuid())
        inputs = _cached_inputs(repo, cache)
    raw, recipe = derive(cache, inputs)
    for name, data in (("DEPENDENCY_MANIFEST.json", raw), ("DEPENDENCY_RECIPE.json", recipe)):
        file = work / name
        if args.resume_work is None:
            with file.open("xb") as handle:
                handle.write(data)
        else:
            _need(not file.is_symlink() and file.read_bytes() == data, "RESUME_RECIPE_DRIFT")
    digest = dep.digest(raw)
    root = dep.materialize_packages(cache, parent, raw, digest, recipe, dep.digest(recipe),
                                    owner_uid=os.geteuid())
    smoke = _smoke(root, env)
    result = {"state": "CANDIDATE_PACKAGE_SMOKE_PASS", "source_commit": head,
              "dependency_digest": digest, "recipe_digest": dep.digest(recipe),
              "candidate_root": str(root), "files": len(json.loads(raw)["files"]),
              "smoke": smoke, "production_effect": "NONE"}
    _write_receipt(work / "receipt.json", result)
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()

"""Immutable dependency bundles, owned by the existing release controller.

The controller holds the release lock and admits the package inputs, staging
directory and dependency parent. No system package, service or DB writes here.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import selectors
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO

if TYPE_CHECKING:
    from component_release_runtime import SealedDependencyProof

_MANIFEST = "DEPENDENCY_MANIFEST.json"
_PYTHON = "usr/bin/python3.12"
_LOADER = "usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
_LAUNCHER = "usr/bin/python"
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_NAME = re.compile(r"[A-Za-z0-9_.+@-]+\Z")
_LIMIT = 1024**3
LAUNCHER = b"""#!/bin/sh
set -eu
case "$0" in /*) ;; *) exit 126 ;; esac
bin=${0%/*}
unset LD_PRELOAD LD_AUDIT LD_LIBRARY_PATH PYTHONHOME
exec "$bin/../lib/x86_64-linux-gnu/ld-linux-x86-64.so.2" --inhibit-cache \
    --library-path "$bin/../lib/x86_64-linux-gnu" --argv0 "$0" "$bin/python3.12" "$@"
"""


class DependencyClosureBlocked(RuntimeError):
    pass


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise DependencyClosureBlocked("COMPONENT_DEPENDENCY_" + reason)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _file_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _valid_path(name: str) -> bool:
    p = PurePosixPath(name)
    return (not p.is_absolute() and p.as_posix() == name and bool(p.parts)
            and all(x not in (".", "..") and _NAME.fullmatch(x) for x in p.parts)
            and name != _MANIFEST)


def _records(raw: bytes, expected: str) -> dict[str, Any]:
    _need(_SHA.fullmatch(expected) is not None and 0 < len(raw) <= 8 * 1024**2
          and digest(raw) == expected, "MANIFEST_DIGEST")
    data = json.loads(raw)
    _need(isinstance(data, dict) and set(data) == {"schema", "inputs", "files"}
          and type(data["schema"]) is int and data["schema"] == 1
          and canonical(data) == raw, "MANIFEST_SCHEMA")
    inputs = data["inputs"]
    _need(isinstance(inputs, dict) and bool(inputs) and all(
        _NAME.fullmatch(k) and isinstance(v, str) and _SHA.fullmatch(v)
        for k, v in inputs.items()
    ), "INPUT_IDENTITY")
    files = data["files"]
    _need(isinstance(files, dict) and 0 < len(files) <= 20000
          and {_PYTHON, _LOADER, _LAUNCHER} <= files.keys(), "FILE_SET")
    for name, row in files.items():
        _need(_valid_path(name) and isinstance(row, dict)
              and set(row) == {"sha256", "size", "mode"}, "FILE_RECORD")
        _need(isinstance(row["sha256"], str) and _SHA.fullmatch(row["sha256"]) is not None
              and type(row["size"]) is int and 0 <= row["size"] <= _LIMIT
              and type(row["mode"]) is int and row["mode"] in (0o444, 0o555), "FILE_RECORD")
    _need(sum(r["size"] for r in files.values()) <= _LIMIT, "SIZE_LIMIT")
    _need(all(files[p]["mode"] == 0o555 for p in (_PYTHON, _LOADER, _LAUNCHER))
          and files[_LAUNCHER]["sha256"] == digest(LAUNCHER), "LAUNCHER_IDENTITY")
    return files


def _directory(path: Path, uid: int, *, sealed: bool = False) -> None:
    st = path.lstat()
    _need(path.is_absolute() and path.resolve() == path and stat.S_ISDIR(st.st_mode)
          and st.st_uid == uid and not st.st_mode & 0o022, "DIRECTORY")
    if sealed:
        _need(stat.S_IMODE(st.st_mode) == 0o555, "DIRECTORY_MODE")


def _tree(root: Path, files: Mapping[str, Any], uid: int, *, sealed: bool) -> None:
    _directory(root, uid, sealed=sealed)
    found: set[str] = set()
    expected_dirs = {p.as_posix() for name in files for p in PurePosixPath(name).parents
                     if p.as_posix() != "."}
    seen_dirs: set[str] = set()
    for base, dirs, names in os.walk(root, followlinks=False):
        for name in dirs:
            path = Path(base) / name
            _directory(path, uid, sealed=sealed)
            seen_dirs.add(path.relative_to(root).as_posix())
        for name in names:
            path = Path(base) / name
            rel = path.relative_to(root).as_posix()
            st = path.lstat()
            _need(stat.S_ISREG(st.st_mode) and st.st_uid == uid and st.st_nlink == 1
                  and not st.st_mode & 0o022, "FILE_TYPE_OWNER")
            if sealed and rel == _MANIFEST:
                _need(stat.S_IMODE(st.st_mode) == 0o444, "MANIFEST_MODE")
                continue
            _need(rel in files and rel not in found, "UNEXPECTED_FILE")
            row = files[rel]
            _need(st.st_size == row["size"] and _file_digest(path) == row["sha256"], "FILE_BYTES")
            if sealed:
                _need(stat.S_IMODE(st.st_mode) == row["mode"], "FILE_MODE")
            found.add(rel)
    _need(found == set(files) and seen_dirs == expected_dirs, "TREE_INCOMPLETE")


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_bundle(parent: Path, expected: str, *, owner_uid: int = 0) -> Path:
    _need(_SHA.fullmatch(expected) is not None, "DIGEST")
    _directory(parent, owner_uid)
    root = parent / expected
    _directory(root, owner_uid, sealed=True)
    path = root / _MANIFEST
    st = path.lstat()
    _need(stat.S_ISREG(st.st_mode) and st.st_uid == owner_uid and st.st_nlink == 1
          and stat.S_IMODE(st.st_mode) == 0o444 and st.st_size <= 8 * 1024**2, "MANIFEST_FILE")
    _tree(root, _records(path.read_bytes(), expected), owner_uid, sealed=True)
    return root


def prepare_bundle(
    source: Path, parent: Path, raw: bytes, expected: str, *, owner_uid: int = 0,
) -> Path:
    """Seal a reviewed materialized input; existing bundles are never edited."""
    _need(os.geteuid() == owner_uid, "WRITER_ACTOR")
    _directory(parent, owner_uid)
    files = _records(raw, expected)
    _tree(source, files, owner_uid, sealed=False)
    target = parent / expected
    if target.exists() or target.is_symlink():
        return verify_bundle(parent, expected, owner_uid=owner_uid)
    stage = Path(tempfile.mkdtemp(prefix=".dependency-", dir=parent))
    try:
        for name, row in sorted(files.items()):
            path = stage / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (source / name).open("rb") as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fchmod(dst.fileno(), row["mode"])
                os.fsync(dst.fileno())
        with (stage / _MANIFEST).open("xb") as dst:
            dst.write(raw)
            dst.flush()
            os.fchmod(dst.fileno(), 0o444)
            os.fsync(dst.fileno())
        dirs = sorted((p for p in stage.rglob("*") if p.is_dir()),
                      key=lambda p: len(p.parts), reverse=True)
        for path in [*dirs, stage]:
            path.chmod(0o555)
            _sync(path)
        _tree(stage, files, owner_uid, sealed=True)
        _need(not target.exists() and not target.is_symlink(), "PUBLISH_RACE")
        os.rename(stage, target)
        _sync(parent)
        return verify_bundle(parent, expected, owner_uid=owner_uid)
    finally:
        if stage.exists():
            stage.chmod(0o700)
            for path in stage.rglob("*"):
                if path.is_dir():
                    path.chmod(0o700)
            shutil.rmtree(stage)


def _copy_exact(source: BinaryIO, target: BinaryIO, size: int, expected: str, reason: str) -> None:
    hashed = hashlib.sha256()
    remaining = size
    while remaining:
        block = source.read(min(1024**2, remaining))
        _need(bool(block), reason)
        target.write(block)
        hashed.update(block)
        remaining -= len(block)
    _need(not source.read(1) and hashed.hexdigest() == expected, reason)


def _snapshot_package(source: Path, target: Path, expected: str, uid: int) -> None:
    info = source.lstat()
    _need(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
          and not info.st_mode & 0o022 and 0 < info.st_size <= _LIMIT, "PACKAGE_FILE")
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src, target.open("xb") as dst:
        actual = os.fstat(src.fileno())
        _need(actual == info, "PACKAGE_FILE")
        _copy_exact(src, dst, info.st_size, expected, "PACKAGE_BYTES")
        os.fchmod(dst.fileno(), 0o600)


def _deb_payload(package: Path, target: BinaryIO) -> None:
    """Read only the package data stream; never install or run maintainer scripts."""
    deadline = time.monotonic() + 120
    total = 0
    with subprocess.Popen(
        ["/usr/bin/dpkg-deb", "--fsys-tarfile", str(package)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    ) as process:
        assert process.stdout is not None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    left = deadline - time.monotonic()
                    _need(left > 0 and bool(selector.select(left)), "PACKAGE_TIMEOUT")
                    block = os.read(process.stdout.fileno(), 1024**2)
                    if not block:
                        break
                    total += len(block)
                    _need(total <= _LIMIT, "PACKAGE_EXPANSION_LIMIT")
                    target.write(block)
            _need(process.wait(timeout=max(0.1, deadline - time.monotonic())) == 0,
                  "PACKAGE_DECODE")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    target.seek(0)


def _output(source: BinaryIO, root: Path, name: str, row: Mapping[str, Any]) -> None:
    target = root / name
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Inherited ACL/umask must not make a staging parent writable by other actors.
    for directory in target.parents:
        if directory == root:
            break
        directory.chmod(0o700)
    with target.open("xb") as dst:
        _copy_exact(source, dst, row["size"], row["sha256"], "PACKAGE_OUTPUT_BYTES")
        os.fchmod(dst.fileno(), 0o600)


def _extract_selected(
    package: Path, root: Path, selections: Mapping[str, str], files: Mapping[str, Any],
    scratch: Path,
) -> None:
    # A reviewed alias may select the same regular source member twice. Never
    # follow an archive link, use archive-supplied target paths, or extractall.
    outputs: dict[str, list[str]] = {}
    for target, member_name in selections.items():
        outputs.setdefault(member_name, []).append(target)
    names = set(outputs)
    found: set[str] = set()
    if package.suffix == ".deb":
        with tempfile.TemporaryFile(dir=scratch) as expanded:
            _deb_payload(package, expanded)
            with tarfile.open(fileobj=expanded, mode="r:") as archive:
                for index, member in enumerate(archive):
                    _need(index < 50000, "PACKAGE_MEMBER_LIMIT")
                    name = member.name.removeprefix("./")
                    if name not in names:
                        continue
                    _need(name not in found and member.type in (tarfile.REGTYPE, tarfile.AREGTYPE),
                          "PACKAGE_MEMBER")
                    found.add(name)
                    for output in outputs[name]:
                        _need(member.size == files[output]["size"], "PACKAGE_OUTPUT_BYTES")
                        data = archive.extractfile(member)
                        _need(data is not None, "PACKAGE_MEMBER")
                        assert data is not None
                        with data:
                            _output(data, root, output, files[output])
    else:
        _need(package.suffix == ".whl", "PACKAGE_FORMAT")
        with zipfile.ZipFile(package) as wheel:
            _need(len(wheel.infolist()) <= 50000, "PACKAGE_MEMBER_LIMIT")
            for entry in wheel.infolist():
                name = entry.filename
                if name not in names:
                    continue
                kind = stat.S_IFMT(entry.external_attr >> 16)
                _need(name not in found and not entry.is_dir() and not entry.flag_bits & 1
                      and kind in (0, stat.S_IFREG), "PACKAGE_MEMBER")
                found.add(name)
                for output in outputs[name]:
                    _need(entry.file_size == files[output]["size"], "PACKAGE_OUTPUT_BYTES")
                    with wheel.open(entry) as data:
                        _output(data, root, output, files[output])
    _need(found == names, "PACKAGE_MEMBER_MISSING")


def materialize_packages(
    cache: Path, parent: Path, raw: bytes, expected: str, recipe_raw: bytes,
    recipe_digest: str, *, owner_uid: int = 0,
) -> Path:
    """Build the exact reviewed closure from hash-pinned DEBs and wheels.

    The existing controller must independently admit the Git manifest, recipe,
    upstream package provenance, cache path and release lock. This verifies
    the reviewed bytes, not upstream repository signatures. No system install,
    downloads, package code execution, or production activation takes place.
    """
    _need(os.geteuid() == owner_uid, "WRITER_ACTOR")
    _directory(cache, owner_uid)
    _directory(parent, owner_uid)
    files = _records(raw, expected)
    inputs = json.loads(raw)["inputs"]
    _need(0 < len(recipe_raw) <= 8 * 1024**2 and digest(recipe_raw) == recipe_digest,
          "RECIPE_DIGEST")
    recipe = json.loads(recipe_raw)
    _need(isinstance(recipe, dict) and canonical(recipe) == recipe_raw
          and set(recipe) == set(files) - {_LAUNCHER}, "RECIPE_FILE_SET")
    groups: dict[str, dict[str, str]] = {}
    for target, row in recipe.items():
        _need(isinstance(row, list) and len(row) == 2 and all(isinstance(x, str) for x in row)
              and row[0] in inputs and Path(row[0]).suffix in (".deb", ".whl")
              and _valid_path(row[1]), "RECIPE_MEMBER")
        groups.setdefault(row[0], {})[target] = row[1]
    _need(set(groups) == set(inputs), "RECIPE_INPUT_SET")
    if (parent / expected).exists() or (parent / expected).is_symlink():
        return verify_bundle(parent, expected, owner_uid=owner_uid)
    with tempfile.TemporaryDirectory(prefix=".materialize-", dir=parent) as work:
        scratch = Path(work)
        scratch.chmod(0o700)
        payload = scratch / "payload"
        payload.mkdir(mode=0o700)
        payload.chmod(0o700)
        for package, members in sorted(groups.items()):
            snapshot = scratch / package
            _need((cache / package).is_file(), "PACKAGE_FILE")
            _snapshot_package(cache / package, snapshot, inputs[package], owner_uid)
            try:
                _extract_selected(snapshot, payload, members, files, scratch)
            except subprocess.TimeoutExpired:
                raise DependencyClosureBlocked("COMPONENT_DEPENDENCY_PACKAGE_TIMEOUT") from None
            except (tarfile.TarError, zipfile.BadZipFile, EOFError):
                raise DependencyClosureBlocked("COMPONENT_DEPENDENCY_PACKAGE_DECODE") from None
            snapshot.unlink()
        with io.BytesIO(LAUNCHER) as launcher:
            _output(launcher, payload, _LAUNCHER, files[_LAUNCHER])
        return prepare_bundle(payload, parent, raw, expected, owner_uid=owner_uid)


def _ticks(proc: Path) -> str:
    return (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


_DELETED_GLIBC_DATA = {
    "/usr/lib/locale/locale-archive (deleted)": ("r--p", b"\x09\x01\x02\xde"),
    "/usr/lib/x86_64-linux-gnu/gconv/gconv-modules.cache (deleted)": (
        "r--s", b"\x24\x03\x01\x20"),
}


def _verify_deleted_glibc_mapping(proc: Path, fields: list[str]) -> None:
    """Prove the original non-executable system data inode, never its replacement.

    Only the existing privileged controller can read the kernel's map_files
    handle. An unavailable handle, changed identity or unknown file stays
    blocked. These two data formats are not part of the sealed ELF closure.
    """
    expected = _DELETED_GLIBC_DATA.get(fields[5])
    _need(os.geteuid() == 0 and expected is not None
          and fields[1] == expected[0] and fields[2] == "00000000"
          and re.fullmatch(r"[0-9a-f]+-[0-9a-f]+", fields[0]) is not None,
          "DELETED_MAPPING")
    assert expected is not None
    mapping = proc / "map_files" / fields[0]
    try:
        major, minor = (int(n, 16) for n in fields[3].split(":"))
        _need(os.readlink(mapping) == fields[5], "DELETED_MAPPING")
        # map_files is a kernel-generated magic link to the mapped inode.
        # O_NOFOLLOW would reject it; do not open the ordinary pathname.
        fd = os.open(mapping, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            _need(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                  and info.st_nlink == 0 and not info.st_mode & 0o133
                  and (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
                  == (major, minor, int(fields[4]))
                  and handle.read(4) == expected[1], "DELETED_MAPPING")
        _need(os.readlink(mapping) == fields[5], "DELETED_MAPPING")
    except (OSError, ValueError):
        raise DependencyClosureBlocked("COMPONENT_DEPENDENCY_DELETED_MAPPING") from None


def verify_loaded(root: Path, pid: int) -> None:
    """ELF mapping readback; the controller independently verifies PID scope."""
    _need(type(pid) is int and pid > 0, "PID")
    proc = Path("/proc") / str(pid)
    ticks = _ticks(proc)
    _need(os.readlink(proc / "exe") == str(root / _LOADER), "LOADER")
    mapped: set[Path] = set()
    deleted_data: set[str] = set()
    for line in (proc / "maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) != 6 or not fields[5].startswith("/") or fields[4] == "0":
            continue
        if fields[5].endswith(" (deleted)"):
            _verify_deleted_glibc_mapping(proc, fields)
            deleted_data.add(line)
            continue
        path = Path(fields[5])
        major, minor = (int(n, 16) for n in fields[3].split(":"))
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            _need(stat.S_ISREG(st.st_mode) and
                  (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino)
                  == (major, minor, int(fields[4])), "MAPPING_IDENTITY")
            if handle.read(4) == b"\x7fELF":
                _need(path.is_relative_to(root) and path.resolve() == path, "EXTERNAL_ELF")
                mapped.add(path)
    if deleted_data:
        _need(deleted_data <= set((proc / "maps").read_text().splitlines()),
              "DELETED_MAPPING")
    _need({root / _LOADER, root / _PYTHON} <= mapped
          and _ticks(proc) == ticks, "LOADED_IDENTITY")


class DependencyRegistryWriter:
    """Controller admission around the existing registry writer, no new DB actor."""

    def __init__(self, writer: Any, parent: Path, *, owner_uid: int = 0):
        self._writer = writer
        self.parent = parent
        self.owner_uid = owner_uid

    def prepare_dependency(self, source: Path, raw: bytes, expected: str) -> Path:
        return prepare_bundle(source, self.parent, raw, expected, owner_uid=self.owner_uid)

    def prepare_reviewed_packages(
        self, cache: Path, raw: bytes, expected: str, recipe_raw: bytes, recipe_digest: str,
    ) -> Path:
        return materialize_packages(
            cache, self.parent, raw, expected, recipe_raw, recipe_digest,
            owner_uid=self.owner_uid,
        )

    def binding_proof(self, expected: str) -> SealedDependencyProof:
        """Bind an exact reviewed bundle to the existing mechanical actuator."""
        from component_release_runtime import SealedDependencyProof, dependency_bundle_root

        root = dependency_bundle_root(expected)
        _need(self.parent == root.parent, "BINDING_PARENT")

        def artifact() -> None:
            _need(verify_bundle(self.parent, expected, owner_uid=self.owner_uid) == root,
                  "BINDING_ROOT")

        def process(pid: int) -> None:
            verify_loaded(root, pid)

        artifact()
        return SealedDependencyProof(expected, root, artifact, process)

    def _roots(self, index: bytes | None) -> dict[str, Path]:
        if index is None:
            return {}
        # Verify each immutable dependency bundle once per readback, never cache
        # across calls. Every process still receives its own loaded mapping check.
        verified: dict[str, Path] = {}
        roots: dict[str, Path] = {}
        for component, member in json.loads(index)["members"].items():
            key = member["release"]["dependency_closure_digest"]
            if key not in verified:
                verified[key] = verify_bundle(self.parent, key, owner_uid=self.owner_uid)
            roots[component] = verified[key]
        return roots

    def _loaded(self, index: bytes | None, pids: Mapping[str, tuple[int, ...]]) -> None:
        roots = self._roots(index)
        flat = [pid for group in pids.values() for pid in group]
        _need(set(pids) == set(roots) and all(pids.values()) and len(flat) == len(set(flat)),
              "PROCESS_SCOPE")
        for component, root in roots.items():
            for pid in pids[component]:
                verify_loaded(root, pid)

    def prepare(self, plan: Any) -> str:
        self._roots(plan.index)
        return self._writer.prepare(plan)

    def begin_activation(self, plan: Any) -> bytes:
        self._roots(plan.index)
        return self._writer.begin_activation(plan)

    def activate(
        self, plan: Any, *, verified_physical_index: bytes,
        loaded_pids: Mapping[str, tuple[int, ...]],
    ) -> str:
        _need(plan.index == verified_physical_index, "PHYSICAL_INDEX")
        self._loaded(verified_physical_index, loaded_pids)
        return self._writer.activate(plan, verified_physical_index=verified_physical_index)

    def reconcile(
        self, *, verified_physical_index: bytes | None,
        loaded_pids: Mapping[str, tuple[int, ...]],
    ) -> str:
        self._loaded(verified_physical_index, loaded_pids)
        return self._writer.reconcile(verified_physical_index=verified_physical_index)

    def reconcile_initial(
        self, *, verified_physical_index: bytes,
        loaded_pids: Mapping[str, tuple[int, ...]],
    ) -> str:
        self._loaded(verified_physical_index, loaded_pids)
        return self._writer.reconcile_initial(
            verified_physical_index=verified_physical_index,
        )

    def saved_transition(
        self, request_sha256: str, scope: Mapping[str, str],
    ) -> tuple[Any, bytes] | None:
        """Recover the exact reviewed plan, not a new plan from current state."""
        from component_registry_peer import decode_plan, wire_plan
        from component_registry_receipts import canonical, digest, parse

        store = self._writer.receipts
        raw = store.transition_phase(request_sha256, "intent")
        if raw is None:
            return None
        intent = parse(raw)
        _need(set(intent) == {"schema", "request_sha256", "scope", "plan_sha256",
                             "prior", "plan"}
              and intent["schema"] == 1 and intent["request_sha256"] == request_sha256
              and intent["scope"] == dict(scope), "TRANSITION_INTENT")
        plan = decode_plan(intent["plan"])
        _need(digest(canonical(wire_plan(plan))) == intent["plan_sha256"]
              and plan.previous_generation is not None and plan.rollback_of is None,
              "TRANSITION_SAVED_PLAN")
        prior = canonical(intent["prior"])
        _need(parse(prior)["generation_id"] == plan.previous_generation,
              "TRANSITION_PRIOR")
        store.verify_index(prior)
        return plan, prior

    def transition_activation(
        self, plan: Any, readback: Callable[[], tuple[bytes, Mapping[str, tuple[int, ...]]]],
    ) -> RegistryActivation:
        return RegistryActivation(self, plan, readback)


class RegistryActivation:
    """Bind the existing registry writer to the existing mechanical transaction.

    The trusted controller holds the release lock and supplies independent
    physical readback (artifact, units, loaded process identity and index).
    Only an already attested pinned prior graph is supported here. Legacy
    backfill and runtime receipt distribution remain separate prerequisites.
    """

    def __init__(
        self, adapter: DependencyRegistryWriter, plan: Any,
        readback: Callable[[], tuple[bytes, Mapping[str, tuple[int, ...]]]],
    ):
        self.adapter = adapter
        self.plan = plan
        self.readback = readback
        self.prior: bytes | None = None

    def prove_unstarted(self, request_sha256: str) -> bool:
        """Prove that this request never reached the registry actuator.

        Recovery normally requires the immutable intent journal.  A worker may
        nevertheless fail before that journal is written (for example while
        reading the reviewed Git tree).  In that narrow case the controller may
        continue only when every transition phase is absent and the independent
        readback still proves the exact predecessor is selected with no pending
        database candidate or activation evidence.  This is a read-only proof;
        it does not create a journal, claim, or registry mutation.
        """
        _need(_SHA.fullmatch(request_sha256) is not None, "TRANSITION_REQUEST")
        store = self.adapter._writer.receipts
        if any(store.transition_phase(request_sha256, phase) is not None
               for phase in ("intent", "fenced", "physical", "commit-intent", "terminal")):
            return False
        prior, pids = self.readback()
        observed = self.adapter._writer.database.observe(self.plan.generation_id)
        if not (
            prior == observed.active == store.active()
            and json.loads(prior)["generation_id"] == self.plan.previous_generation
            and store.pending() is None
            and observed.candidate is None
            and not observed.activation_evidence
        ):
            return False
        store.verify_index(prior)
        self.adapter._loaded(prior, pids)
        return True

    def begin(self) -> None:
        _need(self.prior is None, "TRANSITION_ALREADY_BEGUN")
        prior, pids = self.readback()
        _need(prior == self.adapter._writer.receipts.active()
              and json.loads(prior)["generation_id"] == self.plan.previous_generation,
              "TRANSITION_PRIOR")
        self.adapter._loaded(prior, pids)
        self.prior = prior
        self.adapter.prepare(self.plan)
        self.adapter.begin_activation(self.plan)

    def observer_admission(self, request_sha256: str) -> Callable[..., dict[str, str]]:
        """Bind the actuator to the already prepared controller transaction."""
        _need(self.prior is not None, "TRANSITION_NOT_BEGUN")
        _need(_SHA.fullmatch(request_sha256) is not None, "OBSERVER_REQUEST_IDENTITY")

        def admit(**fields: Any) -> dict[str, str]:
            _need(self.prior is not None and self.adapter._writer.receipts.active() == self.prior,
                  "TRANSITION_PRIOR")
            return self.adapter._writer.observer_cutover_admission(
                self.plan, expected_request_sha256=request_sha256, **fields,
            )

        return admit

    def commit(self) -> None:
        _need(self.prior is not None, "TRANSITION_NOT_BEGUN")
        index, pids = self.readback()
        _need(index == self.plan.index, "TRANSITION_CANDIDATE")
        try:
            result = self.adapter.activate(
                self.plan, verified_physical_index=index, loaded_pids=pids,
            )
        except Exception:
            # A lost response is not evidence of a failed database commit.
            # Re-read physical selection and reconcile; never replay activation.
            index, pids = self.readback()
            _need(index == self.plan.index, "TRANSITION_CANDIDATE")
            result = self.adapter.reconcile(verified_physical_index=index, loaded_pids=pids)
        _need(result == "ACTIVATED", "TRANSITION_ACTIVATION_UNVERIFIED")

    def rollback(self) -> None:
        _need(self.prior is not None, "TRANSITION_NOT_BEGUN")
        index, pids = self.readback()
        _need(index == self.prior, "TRANSITION_ROLLBACK_PHYSICAL")
        result = self.adapter.reconcile(verified_physical_index=index, loaded_pids=pids)
        _need(result == "NOT_ACTIVATED", "TRANSITION_ROLLBACK_UNVERIFIED")

    def scoped_compatibility(self, scope: Mapping[str, str]) -> Callable[[str, str, str], None]:
        """Recheck the exact fenced graph at each mechanical admission."""
        from component_registry_receipts import canonical, digest

        def check(component: str, previous: str, target: str) -> None:
            _need((component, previous, target) ==
                  (scope["component"], scope["baseline_commit"], scope["source_commit"]),
                  "TRANSITION_COMPATIBILITY_SCOPE")
            prior = self.prior
            _need(prior is not None, "TRANSITION_NOT_BEGUN")
            assert prior is not None
            writer = self.adapter._writer
            marker = canonical({
                "schema": 1, "previous_generation": self.plan.previous_generation,
                "previous_index_digest": digest(prior),
                "candidate_generation": self.plan.generation_id,
                "candidate_index_digest": digest(self.plan.index),
            })
            _need(writer.receipts.active() == prior and writer.receipts.pending() == marker,
                  "TRANSITION_COMPATIBILITY_FENCE")
            writer.receipts.verify_index(self.plan.index)
            writer.receipts.verify_delivery_fence(prior, self.plan.index)
            writer.database.verify_candidate(self.plan, prior)

        return check

    def _verify_scope(self, prior: bytes, scope: Mapping[str, str]) -> None:
        from component_registry_receipts import parse

        fields = {"component", "baseline_commit", "source_commit", "prior_manifest_sha256",
                  "manifest_sha256", "dependency_digest"}
        _need(set(scope) == fields
              and all(isinstance(v, str) and bool(v) for v in scope.values())
              and all(_SHA.fullmatch(scope[k]) is not None for k in (
                  "prior_manifest_sha256", "manifest_sha256", "dependency_digest",
              ))
              and all(re.fullmatch(r"[a-f0-9]{40}", scope[k]) is not None for k in (
                  "baseline_commit", "source_commit",
              ))
              and scope["baseline_commit"] != scope["source_commit"], "TRANSITION_SCOPE")
        old, new = parse(prior), parse(self.plan.index)
        a, b = old["members"], new["members"]
        component = scope["component"]
        _need(a.keys() == b.keys() and component in a
              and all(a[k]["release"] == b[k]["release"] for k in a if k != component),
              "TRANSITION_RELEASE_SCOPE")
        for member, commit, manifest in (
            (a[component], scope["baseline_commit"], scope["prior_manifest_sha256"]),
            (b[component], scope["source_commit"], scope["manifest_sha256"]),
        ):
            release = member["release"]
            _need(release["component_id"] == component and release["source_commit"] == commit
                  and release["artifact_digest"] == manifest
                  and release["dependency_closure_digest"] == scope["dependency_digest"],
                  "TRANSITION_ARTIFACT_SCOPE")
        store = self.adapter._writer.receipts
        receipts = dict(self.plan.receipts)
        for other in a.keys() - {component}:
            saved = store._pending_member(old, other, a[other]["release"])
            candidate = parse(receipts[other])
            _need(all(saved[k] == candidate[k] for k in (
                "release", "installed_at", "contract_manifest_digest",
            )), "TRANSITION_UNCHANGED_RECEIPT")

    def run(
        self, *, request_sha256: str, scope: Mapping[str, str], source_check: Callable[[], None],
        actuate: Callable[[RegistryActivation], str],
    ) -> str:
        """Durable scoped registry transaction under the existing release lock.

        The trusted controller supplies a reviewed plan and independent physical
        readback, never request-provided graph/identity. The actuator owns its
        own durable journal and reconciles an interrupted physical operation.
        Once COMMIT intent exists, only readback/reconciliation is allowed.
        """
        from component_registry_peer import wire_plan
        from component_registry_receipts import canonical, digest, parse

        _need(_SHA.fullmatch(request_sha256) is not None, "TRANSITION_REQUEST")
        store = self.adapter._writer.receipts
        db = self.adapter._writer.database
        plan = self.plan
        _need(plan.previous_generation is not None and plan.rollback_of is None,
              "TRANSITION_PLAN_SCOPE")
        source_check()
        identity = {"schema": 1, "request_sha256": request_sha256,
                    "scope": dict(scope), "plan_sha256": digest(canonical(wire_plan(plan)))}

        def get(phase: str) -> dict[str, Any] | None:
            raw = store.transition_phase(request_sha256, phase)
            if raw is None:
                return None
            value = parse(raw)
            _need(all(value.get(k) == v for k, v in identity.items()),
                  "TRANSITION_JOURNAL_IDENTITY")
            return value

        def put(phase: str, **fields: Any) -> None:
            source_check()
            store.record_transition_phase(request_sha256, phase, canonical({**identity, **fields}))

        phases = ("intent", "fenced", "physical", "commit-intent", "terminal")
        saved = {phase: get(phase) for phase in phases}
        intent = saved["intent"]
        if intent is None:
            _need(all(v is None for v in saved.values()) and store.pending() is None,
                  "TRANSITION_RECONCILE_FIRST")
            prior, pids = self.readback()
            observed = db.observe(plan.generation_id)
            _need(prior == observed.active == store.active()
                  and parse(prior)["generation_id"] == plan.previous_generation
                  and observed.candidate is None, "TRANSITION_PRIOR")
            self.adapter._loaded(prior, pids)
            store.verify_index(prior)
            self._verify_scope(prior, scope)
            put("intent", prior=parse(prior), plan=wire_plan(plan))
        else:
            saved_transition = self.adapter.saved_transition(request_sha256, scope)
            _need(saved_transition is not None, "TRANSITION_INTENT")
            assert saved_transition is not None
            saved_plan, prior = saved_transition
            _need(saved_plan == plan, "TRANSITION_SAVED_PLAN")
            self._verify_scope(prior, scope)
        self.prior = prior
        fence = canonical({
            "schema": 1, "previous_generation": plan.previous_generation,
            "previous_index_digest": digest(prior), "candidate_generation": plan.generation_id,
            "candidate_index_digest": digest(plan.index),
        })
        fenced, physical, commit_intent, terminal = (saved[p] for p in phases[1:])
        _need((fenced is None or fenced == {**identity, "fence_sha256": digest(fence)})
              and (physical is None or (fenced is not None
                   and physical in ({**identity, "selection": "CANDIDATE"},
                                    {**identity, "selection": "PRIOR"})))
              and (commit_intent is None or (
                  physical == {**identity, "selection": "CANDIDATE"}
                  and commit_intent == identity))
              and (terminal is None or (
                  (physical == {**identity, "selection": "CANDIDATE"}
                   and commit_intent is not None
                   and terminal == {**identity, "result": "ACTIVATED"})
                  or (physical == {**identity, "selection": "PRIOR"}
                      and commit_intent is None
                      and terminal == {**identity, "result": "NOT_ACTIVATED"})
              )), "TRANSITION_JOURNAL_ORDER")

        def verify_physical(expected: bytes) -> Mapping[str, tuple[int, ...]]:
            source_check()
            index, pids = self.readback()
            _need(index == expected, "TRANSITION_PHYSICAL")
            self.adapter._loaded(index, pids)
            source_check()
            return pids

        def verify_terminal(result: str) -> str:
            selected = plan.index if result == "ACTIVATED" else prior
            verify_physical(selected)
            observed = db.observe(plan.generation_id)
            _need(store.pending() is None and observed.active == store.active() == selected,
                  "TRANSITION_TERMINAL_SELECTION")
            if result == "ACTIVATED":
                _need(commit_intent is not None
                      and observed.candidate == ("ACTIVE", plan.previous_generation, None)
                      and observed.activation_evidence == ({
                          "index_digest": digest(plan.index), "previous": plan.previous_generation,
                          "rollback_of": None,
                      },), "TRANSITION_TERMINAL_EVENT")
            else:
                _need(commit_intent is None
                      and observed.candidate == ("PREPARED", plan.previous_generation, None)
                      and not observed.activation_evidence, "TRANSITION_TERMINAL_EVENT")
            store.verify_index(selected)
            return result

        if terminal is not None:
            return verify_terminal(terminal["result"])

        if fenced is None:
            verify_physical(prior)
            observed = db.observe(plan.generation_id)
            _need(observed.active == store.active() == prior
                  and observed.candidate in (None, ("PREPARED", plan.previous_generation, None))
                  and not observed.activation_evidence, "TRANSITION_PREPARE_OUTCOME")
            pending = store.pending()
            if pending is None:
                if observed.candidate is None:
                    self.adapter.prepare(plan)
                else:
                    # Exact PREPARE already committed. Do not replay its DML.
                    store.verify_index(plan.index)
                    db.verify_candidate(plan, prior)
                self.adapter.begin_activation(plan)
            else:
                _need(pending == fence, "TRANSITION_FENCE_IDENTITY")
                store.verify_index(plan.index)
                db.verify_candidate(plan, prior)
                store.resume_begin(prior, plan.index)
            _need(store.pending() == fence, "TRANSITION_FENCE_IDENTITY")
            store.verify_delivery_fence(prior, plan.index)
            put("fenced", fence_sha256=digest(fence))

        if physical is None:
            _need(store.pending() == fence and store.active() == prior,
                  "TRANSITION_FENCE_IDENTITY")
            store.verify_index(plan.index)
            store.verify_delivery_fence(prior, plan.index)
            db.verify_candidate(plan, prior)
            source_check()
            result = actuate(self)
            # Only the existing actuator's terminal, independently read-back
            # selection can finish this phase. No action on unknown exceptions.
            if result in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ALREADY_ACCEPTED"):
                verify_physical(plan.index)
                selection = "CANDIDATE"
            else:
                _need(result == "COMPONENT_GENERATION_ROLLED_BACK",
                      "TRANSITION_ACTUATOR_NOT_TERMINAL")
                verify_physical(prior)
                selection = "PRIOR"
            put("physical", selection=selection)
            physical = {**identity, "selection": selection}

        if physical["selection"] == "PRIOR":
            pids = verify_physical(prior)
            if store.pending() is not None:
                _need(store.pending() == fence, "TRANSITION_FENCE_IDENTITY")
                _need(self.adapter.reconcile(verified_physical_index=prior, loaded_pids=pids)
                      == "NOT_ACTIVATED", "TRANSITION_ROLLBACK_UNVERIFIED")
            result = verify_terminal("NOT_ACTIVATED")
        else:
            pids = verify_physical(plan.index)
            if commit_intent is None:
                _need(store.pending() == fence, "TRANSITION_FENCE_IDENTITY")
                store.verify_delivery_fence(prior, plan.index)
                db.verify_candidate(plan, prior)
                put("commit-intent")
                commit_intent = identity
                self.commit()
            elif store.pending() is not None:
                _need(store.pending() == fence, "TRANSITION_FENCE_IDENTITY")
                observed = db.observe(plan.generation_id)
                if (observed.active == store.active() == prior
                        and observed.candidate == ("PREPARED", plan.previous_generation, None)
                        and not observed.activation_evidence):
                    # A durable COMMIT intent is not proof that COMMIT occurred.
                    # The exact DB transaction is known NOT to have committed.
                    # Re-admit its sealed plan; never repeat the physical actuator.
                    store.verify_delivery_fence(prior, plan.index)
                    db.verify_candidate(plan, prior)
                    source_check()
                    self.commit()
                else:
                    _need(self.adapter.reconcile(
                        verified_physical_index=plan.index, loaded_pids=pids,
                    ) == "ACTIVATED", "TRANSITION_ACTIVATION_UNVERIFIED")
            result = verify_terminal("ACTIVATED")
        put("terminal", result=result)
        return result

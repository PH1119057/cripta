"""#865 / #849: prepare immutable independent MarketSource component (no cutover).

One reviewed exact source SHA; legacy runtime and foreign unit remain untouched.
No DB, Exchange, systemd, source checkout or global runtime mutations here.
The separate authenticated no-argument unit-transition owner is the only actor
that may later change the installed unit. Root execution requires sealed source.
"""
from __future__ import annotations

import grp
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

SOURCE_SHA = "b6fdfcfa1fde70caee1c24dd84533ad433eb5431"
LEGACY_SHA = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
OLD_UNIT_SHA = "e571e42798a9d35e1d951c8e7e42ace9aab21a8a6b7823a054ad49048e88452a"
NEW_ADAPTER_SHA = "819905821da3690562c1c4c7cf1bec54626b6fd5ac4c1e35cc4f29fd1ab0f824"
OLD_ADAPTER_SHA = "71e0561b0c237c0b5251d409205f6093f64a02f79f46c58fb773a4484d667a74"
_BASE = Path("/srv/cripta/runtime/releases") / LEGACY_SHA
_SOURCE = Path("/srv/cripta/source_checkout")
_OWNER = Path("/srv/cripta/components/market_source")
_ROOT = _OWNER / "releases" / SOURCE_SHA
_UNIT_PATH = Path("/etc/systemd/system/cripta-native-public-trade-source.service")
_ADAPTER = "operations/monitoring/public_market_source_union_capture.py"
_MANIFEST = "COMPONENT_SOURCE_MANIFEST.json"
_CONTROLLER_ROOT = _OWNER / ".owner-controller-865-v2"
_CONTROLLER_FILES = frozenset({
    "component_release_market_source_stage.py",
    "component_release_market_source_transition.py",
})
_CONTROLLER_MANIFEST = "SOURCE_MANIFEST.json"
_OLD_MARKER = "INSTALLED_COMMIT"
_SHA40 = re.compile(r"[a-f0-9]{40}\Z")
# Exact verified four-module producer delta. The audit helper is unrelated
# research code, not imported by the producer; retain its legacy bytes.
_OVERLAYS = {
    _ADAPTER: (OLD_ADAPTER_SHA, NEW_ADAPTER_SHA),
    "src/bybit_workbench/market_data/market_publication.py": (
        "c92bfc630bf6b04d93e5dd8d8a8801b11e433b0a342f72c15d4afcf5dc0c1a1e",
        "5b10706f7a4370acfbb6b8ae307d3c6bf641e6e59537b53e7f5266f0c5790c94",
    ),
    "src/bybit_workbench/market_data/public_source_second_store.py": (
        "ee70ec4bb85d5d1232bee45da0c52b9859195a31ba018eec7fe3dfe70acecf4b",
        "4e2f223c7d36ac0e150f5cf97714feaf4d3d33ba1a2fd3f40d0d66f6db7df0c7",
    ),
    "src/bybit_workbench/market_data/publication_compact_refs.py": (
        "43356810507cfac4382ee9f92e0818c8155fdb532551abf0f37576588f7488d5",
        "87e1356c587a7e4e9bd6df7a4c5065f32f0bed4e94a0e2543e976f036afb2d0f",
    ),
}
_UNRELATED_AUDIT = "src/bybit_workbench/market_data/bybit_daily_price_archive_audit.py"
_DEPENDENCY_LOCK = "operations/runtime/runtime_requirements.lock"
_DEPENDENCY_SHA = "67578b30e48fb074d81d85d33a85ee2c9737b631c138654600d34d4fc6397484"
_CLOSURE_ROOTS = (
    "src", "operations/monitoring", _DEPENDENCY_LOCK,
    "operations/systemd/cripta-native-public-trade-source.service",
)
_RECEIPT = Path(
    "/data/cripta/research/testenvs/p90_causal_candidate_865/runs/"
    "20261129T114913Z_7df2e0a38e.json"
)
_RECEIPT_SHA = "11b05b16f2d9fb2b851ef6e4deb2ac08c89cc093a4d0cde464674334ce454828"
_ARCHIVE = _RECEIPT.parent.parent / SOURCE_SHA


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _deny(code: str) -> None:
    raise RuntimeError("MARKET_SOURCE_COMPONENT_" + code)


def _expected_dir(path: Path, *, uid: int, gid: int, mode: int) -> None:
    st = path.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != uid
            or st.st_gid != gid or stat.S_IMODE(st.st_mode) != mode):
        _deny("PARENT_OWNER_OR_MODE_DRIFT")


def _old_unit() -> bytes:
    raw = _UNIT_PATH.read_bytes()
    if _digest(raw) != OLD_UNIT_SHA:
        _deny("OLD_UNIT_DRIFT")
    return raw


def pinned_market_source_unit(original: bytes, *, root: Path = _ROOT) -> bytes:
    """Pure exact unit rewrite; no global release.env/ExecStart shell."""
    if _digest(original) != OLD_UNIT_SHA or not root.is_absolute():
        _deny("UNIT_TEMPLATE_UNVERIFIED")
    old = "/srv/cripta/runtime/current"
    text = original.decode("utf-8")
    required = (
        "Environment=PYTHONPATH=" + old + "/src:" + old,
        "WorkingDirectory=" + old,
        "ExecStart=" + old + "/.venv/bin/python " + old
        + "/operations/monitoring/native_public_trade_source.py",
        "ReadOnlyPaths=" + old,
    )
    if any(text.count(line) != 1 for line in required):
        _deny("UNIT_OWNERSHIP_SCOPE_DRIFT")
    # Use the exact component-local Python and source closure. The old global
    # release.env is preserved unchanged for other units and private settings.
    # EnvironmentFile overrides Environment, therefore ExecStart's fixed env
    # assignment is the only safe source-commit override for this process.
    text = text.replace(
        required[2],
        "ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT=" + SOURCE_SHA
        + " " + str(root) + "/.venv/bin/python "
        + str(root) + "/operations/monitoring/native_public_trade_source.py",
    )
    text = text.replace(required[0], "Environment=PYTHONPATH="
                        + str(root) + "/src:" + str(root))
    text = text.replace(required[1], "WorkingDirectory=" + str(root))
    text = text.replace(required[3], "ReadOnlyPaths=" + str(root))
    if old in text or "EnvironmentFile=/etc/cripta/release.env" not in text:
        _deny("UNIT_UNEXPECTED_GLOBAL_RUNTIME_REFERENCE")
    return text.encode("utf-8")


def _git_read(*args: str) -> bytes:
    result = subprocess.run(
        ["/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
         "GIT_OPTIONAL_LOCKS=0", "/usr/bin/git", "-C", str(_SOURCE), *args],
        capture_output=True, timeout=20,
    )
    if result.returncode:
        _deny("SOURCE_GIT_EVIDENCE_UNAVAILABLE")
    return result.stdout


def _git_inventory(commit: str) -> dict[str, tuple[str, str]]:
    if _SHA40.fullmatch(commit) is None:
        _deny("SOURCE_COMMIT_INVALID")
    entries = {}
    for item in _git_read("ls-tree", "-r", "-z", commit, "--", *_CLOSURE_ROOTS).split(b"\0"):
        if not item:
            continue
        meta, raw = item.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        relative = raw.decode("utf-8")
        if (kind != "blob" or mode not in ("100644", "100755")
                or _SHA40.fullmatch(oid) is None
                or relative.startswith("/") or ".." in Path(relative).parts
                or relative in entries):
            _deny("SOURCE_CLOSURE_GIT_MANIFEST_INVALID")
        entries[relative] = (mode, oid)
    if not entries or not set(_OVERLAYS) <= set(entries):
        _deny("SOURCE_CLOSURE_INCOMPLETE")
    return entries


def _closure_inventories():
    old = _git_inventory(LEGACY_SHA)
    new = _git_inventory(SOURCE_SHA)
    changed = {p for p in old.keys() | new.keys() if old.get(p) != new.get(p)}
    if old.keys() != new.keys() or changed != set(_OVERLAYS) | {_UNRELATED_AUDIT}:
        _deny("UNREVIEWED_SOURCE_CLOSURE_DELTA")
    mixed = dict(old)
    mixed.update({p: new[p] for p in _OVERLAYS})
    return old, new, mixed


def _verify_closure(root: Path, expected: dict[str, tuple[str, str]]) -> None:
    # Check the whole importable source inventory, not just four patch files.
    # Existing legacy bytecode caches are NOT copied to the candidate.
    actual = set()
    for prefix in _CLOSURE_ROOTS[:2]:
        directory = root / prefix
        if directory.resolve() != directory or not directory.is_dir():
            _deny("SOURCE_CLOSURE_PATH_INVALID")
        for parent, dirs, files in os.walk(directory, followlinks=False):
            for name in tuple(dirs):
                child = Path(parent) / name
                if child.is_symlink():
                    _deny("SOURCE_CLOSURE_SYMLINK")
                if name == "__pycache__":
                    dirs.remove(name)
            for name in files:
                child = Path(parent) / name
                if child.is_symlink() or child.suffix == ".pyc":
                    _deny("SOURCE_CLOSURE_UNEXPECTED_FILE")
                actual.add(child.relative_to(root).as_posix())
    actual.update(_CLOSURE_ROOTS[2:])
    if actual != set(expected):
        _deny("SOURCE_CLOSURE_FILE_SET_DRIFT")
    for relative, (mode, oid) in expected.items():
        p = root / relative
        if p.resolve() != p or not p.is_file():
            _deny("SOURCE_CLOSURE_FILE_INVALID")
        data = p.read_bytes()
        git_blob = hashlib.sha1(
            b"blob " + str(len(data)).encode("ascii") + b"\0" + data,
            usedforsecurity=False,
        ).hexdigest()
        if git_blob != oid or bool(p.stat().st_mode & 0o111) != (mode == "100755"):
            _deny("SOURCE_CLOSURE_GIT_BLOB_DRIFT")
    if _digest((root / _DEPENDENCY_LOCK).read_bytes()) != _DEPENDENCY_SHA:
        _deny("SOURCE_DEPENDENCY_LOCK_DRIFT")


def _verify_server_candidate_receipt() -> None:
    if _RECEIPT.resolve() != _RECEIPT or not _RECEIPT.is_file():
        _deny("SERVER_CANDIDATE_RECEIPT_MISSING")
    raw = _RECEIPT.read_bytes()
    if _digest(raw) != _RECEIPT_SHA:
        _deny("SERVER_CANDIDATE_RECEIPT_DRIFT")
    receipt = json.loads(raw)
    if (receipt.get("expected_commit") != SOURCE_SHA
            or receipt.get("state") != "PASS"
            or receipt.get("candidate_root") != str(_ARCHIVE)
            or receipt.get("mode") != "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL"
            or any(receipt.get(flag) is not False for flag in (
                "prod_db_changed", "prod_services_changed", "prod_symlink_changed",
                "exchange_mutation",
            ))):
        _deny("SERVER_CANDIDATE_RECEIPT_INVALID")
    if (_ARCHIVE.resolve() != _ARCHIVE or not _ARCHIVE.is_dir()
            or _ARCHIVE.stat().st_uid != 107
            or stat.S_IMODE(_ARCHIVE.stat().st_mode) not in (0o700, 0o2700)
            or (_ARCHIVE / _OLD_MARKER).read_text().strip() != SOURCE_SHA):
        _deny("SERVER_CANDIDATE_ARCHIVE_IDENTITY_INVALID")


def _source_exact() -> dict[str, bytes]:
    _verify_server_candidate_receipt()
    head = _git_read("rev-parse", "HEAD").decode("ascii").strip()
    if _SHA40.fullmatch(head) is None:
        _deny("SOURCE_MAIN_SHA_INVALID")
    _git_read("merge-base", "--is-ancestor", SOURCE_SHA, head)
    if _git_read("diff", "--name-only", SOURCE_SHA, head, "--", *_CLOSURE_ROOTS).strip():
        _deny("SOURCE_EXECUTABLE_TREE_CHANGED_AFTER_PIN")
    if _git_read("status", "--porcelain=v1").strip():
        _deny("SOURCE_MIRROR_DIRTY")
    if (_BASE / _OLD_MARKER).read_text(encoding="utf-8").strip() != LEGACY_SHA:
        _deny("LEGACY_INSTALLED_IDENTITY_DRIFT")
    old, new, _mixed = _closure_inventories()
    _verify_closure(_BASE, old)
    # The clean source mirror may contain Git checkout EOL conversions.
    # Use only the exact Git-archive bytes already rehearsed on this host.
    _verify_closure(_ARCHIVE, new)
    updated = {}
    for relative, (old_sha, new_sha) in _OVERLAYS.items():
        latest = (_ARCHIVE / relative).read_bytes()
        if (_digest(latest) != new_sha
                or _digest((_BASE / relative).read_bytes()) != old_sha):
            _deny("EXACT_OVERLAY_BYTES_DRIFT")
        updated[relative] = latest
    return updated


def _verify_staged_closure(root: Path) -> None:
    _old, _new, mixed = _closure_inventories()
    _verify_closure(root, mixed)
    for relative, (_old_sha, new_sha) in _OVERLAYS.items():
        if _digest((root / relative).read_bytes()) != new_sha:
            _deny("STAGED_OVERLAY_BYTES_DRIFT")


def _walk_digest(root: Path) -> tuple[str, int]:
    """Full physical code+venv closure, rejects external moving symlinks."""
    h = hashlib.sha256()
    total = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        files.sort()
        for name in dirs + files:
            p = Path(directory) / name
            rel = p.relative_to(root).as_posix()
            if rel == _MANIFEST:
                continue
            st = p.lstat()
            mode = stat.S_IMODE(st.st_mode)
            if stat.S_ISDIR(st.st_mode):
                kind, detail = "D", ""
            elif stat.S_ISREG(st.st_mode):
                kind, detail = "F", _digest(p.read_bytes())
            elif stat.S_ISLNK(st.st_mode):
                kind = "L"
                detail = os.readlink(p)
                # Only the copied Python venv may link to its own contents
                # or a fixed system interpreter.
                if not rel.startswith(".venv/") or (
                    detail.startswith("/") and detail != "/usr/bin/python3"
                ):
                    _deny("SOURCE_SYMLINK_OUTSIDE_DEPENDENCY_CLOSURE")
            else:
                _deny("SOURCE_SPECIAL_FILE_UNSUPPORTED")
            h.update(json.dumps(
                [rel, kind, mode, st.st_size if kind == "F" else 0, detail],
                separators=(",", ":"), ensure_ascii=True,
            ).encode("utf-8") + b"\n")
            total += 1
    return h.hexdigest(), total


def _seal_tree(root: Path, *, gid: int) -> None:
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = Path(directory) / name
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode):
                os.lchown(p, 0, gid)
            else:
                os.chown(p, 0, gid)
                new_mode = 0o550 if stat.S_ISDIR(st.st_mode) else (
                    0o550 if st.st_mode & 0o111 else 0o440
                )
                os.chmod(p, new_mode)
    os.chown(root, 0, gid)
    os.chmod(root, 0o550)


def inspect_prepared_market_source() -> dict[str, object]:
    if not _ROOT.is_dir() or _ROOT.is_symlink():
        _deny("CANDIDATE_NOT_PREPARED")
    manifest_file = _ROOT / _MANIFEST
    meta = json.loads(manifest_file.read_text(encoding="utf-8"))
    if (set(meta) != {
        "schema", "source_commit", "legacy_dependency_commit", "overlay_sha256",
        "dependency_lock_sha256", "candidate_receipt_sha256",
        "old_unit_sha256", "candidate_unit_sha256", "content_tree_sha256",
        "content_entry_count", "status",
    } or meta["schema"] != "MARKET_SOURCE_COMPONENT_865_V2"
        or meta["source_commit"] != SOURCE_SHA
        or meta["legacy_dependency_commit"] != LEGACY_SHA
        or meta["overlay_sha256"] != {p: pair[1] for p, pair in _OVERLAYS.items()}
        or meta["dependency_lock_sha256"] != _DEPENDENCY_SHA
        or meta["candidate_receipt_sha256"] != _RECEIPT_SHA
        or meta["old_unit_sha256"] != OLD_UNIT_SHA
        or meta["status"] != "STAGED_ONLY_NOT_ACTIVATED"
        or (_ROOT / "INSTALLED_COMMIT").read_text(encoding="utf-8").strip()
            != SOURCE_SHA
        or type(meta["content_entry_count"]) is not int
        or meta["content_entry_count"] < 100):
        _deny("CANDIDATE_MANIFEST_INVALID")
    _verify_server_candidate_receipt()
    _verify_staged_closure(_ROOT)
    actual, count = _walk_digest(_ROOT)
    if actual != meta["content_tree_sha256"] or count != meta["content_entry_count"]:
        _deny("CANDIDATE_PHYSICAL_TREE_HASH_DRIFT")
    if _digest((_ROOT / "pinned-market-source.service").read_bytes()) != meta["candidate_unit_sha256"]:
        _deny("CANDIDATE_UNIT_HASH_DRIFT")
    st = _ROOT.lstat()
    if st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o550:
        _deny("CANDIDATE_ROOT_OWNER_DRIFT")
    return {"state":"MARKET_SOURCE_CANDIDATE_STAGED_VERIFIED",
            "source_commit":SOURCE_SHA,"tree_sha256":actual,"file_entries":count,
            "unit_sha256":meta["candidate_unit_sha256"],"cutover_authorized":False}


def verify_sealed_market_source_controller() -> None:
    """Controller imports must be from exact root-owned Git-authored bytes."""
    import sys
    sys.dont_write_bytecode = True
    gid = grp.getgrnam("cripta").gr_gid
    _expected_dir(_CONTROLLER_ROOT, uid=0, gid=gid, mode=0o550)
    names = {p.name for p in _CONTROLLER_ROOT.iterdir()}
    if names != _CONTROLLER_FILES | {_CONTROLLER_MANIFEST}:
        _deny("ROOT_CONTROLLER_FILE_SET_DRIFT")
    manifest_file = _CONTROLLER_ROOT / _CONTROLLER_MANIFEST
    st = manifest_file.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0
            or st.st_gid != 0 or stat.S_IMODE(st.st_mode) != 0o400):
        _deny("ROOT_CONTROLLER_MANIFEST_OWNER_DRIFT")
    m = json.loads(manifest_file.read_text(encoding="utf-8"))
    if (set(m) != {"schema", "source_commit", "files"}
            or m["schema"] != "MARKET_SOURCE_ROOT_CONTROLLER_865_V2"
            or m["source_commit"] != SOURCE_SHA
            or not isinstance(m["files"],dict)
            or set(m["files"]) != _CONTROLLER_FILES):
        _deny("ROOT_CONTROLLER_MANIFEST_INVALID")
    for name, expected in m["files"].items():
        p = _CONTROLLER_ROOT / name
        z = p.lstat()
        if (not stat.S_ISREG(z.st_mode) or z.st_uid != 0
                or z.st_gid != gid or stat.S_IMODE(z.st_mode) != 0o440
                or not isinstance(expected,str) or len(expected) != 64
                or _digest(p.read_bytes()) != expected):
            _deny("ROOT_CONTROLLER_SOURCE_HASH_DRIFT")


def stage_market_source_component_once() -> dict[str, object]:
    """Root-only, bounded staging; NO systemd, DB, Exchange or live service."""
    if os.geteuid() != 0:
        _deny("ROOT_REQUIRED")
    verify_sealed_market_source_controller()
    gid = grp.getgrnam("cripta").gr_gid
    _expected_dir(Path("/srv/cripta"),uid=0,gid=0,mode=0o755)
    _expected_dir(Path("/srv/cripta/components"),uid=0,gid=gid,mode=0o750)
    updated = _source_exact()
    unit = pinned_market_source_unit(_old_unit())
    if _ROOT.exists() or _ROOT.is_symlink():
        return inspect_prepared_market_source()
    # New parent children only. Never mutate /srv/cripta/runtime/current.
    for folder in (_OWNER, _OWNER / "releases", _OWNER / "journal",
                   _OWNER / "rollback"):
        if folder.exists() or folder.is_symlink():
            _expected_dir(folder,uid=0,gid=gid,mode=0o750)
        else:
            folder.mkdir(mode=0o750)
            os.chown(folder,0,gid)
    scratch = _ROOT.with_name(".pending-" + SOURCE_SHA)
    if scratch.exists() or scratch.is_symlink():
        _deny("PREVIOUS_UNKNOWN_STAGING_OUTCOME")
    scratch.mkdir(mode=0o750)
    os.chown(scratch,0,gid)
    try:
        for dirname in ("operations", "src", ".venv"):
            ignore = None if dirname == ".venv" else shutil.ignore_patterns("__pycache__", "*.pyc")
            shutil.copytree(_BASE / dirname, scratch / dirname, symlinks=True, ignore=ignore)
        # The legacy Dashboard presentation symlink is an UNRELATED mutable
        # external owner. It cannot enter the MarketSource code closure.
        external = scratch / "operations/dashboard/index.html"
        if not external.is_symlink() or os.readlink(external) != (
            "/srv/cripta/dashboard-ui/current/index.html"
        ):
            _deny("LEGACY_DASHBOARD_SYMLINK_DRIFT")
        external.unlink()
        for relative, data in updated.items():
            (scratch / relative).write_bytes(data)
        _verify_staged_closure(scratch)
        (scratch / "pinned-market-source.service").write_bytes(unit)
        # The immutable candidate identity is required by the canonical
        # append-only source compatibility attestor. Manifest status still
        # says STAGED_ONLY_NOT_ACTIVATED: this is NOT loaded runtime evidence.
        (scratch / "INSTALLED_COMMIT").write_text(
            SOURCE_SHA+"\n", encoding="utf-8"
        )
        _seal_tree(scratch,gid=gid)
        digest, count = _walk_digest(scratch)
        meta = {
            "schema":"MARKET_SOURCE_COMPONENT_865_V2",
            "source_commit":SOURCE_SHA,
            "legacy_dependency_commit":LEGACY_SHA,
            "overlay_sha256": {p: pair[1] for p, pair in _OVERLAYS.items()},
            "dependency_lock_sha256": _DEPENDENCY_SHA,
            "candidate_receipt_sha256": _RECEIPT_SHA,
            "old_unit_sha256":OLD_UNIT_SHA,
            "candidate_unit_sha256":_digest(unit),
            "content_tree_sha256":digest,
            "content_entry_count":count,
            "status":"STAGED_ONLY_NOT_ACTIVATED",
        }
        manifest = scratch / _MANIFEST
        manifest.write_text(
            json.dumps(meta,sort_keys=True,separators=(",",":"))+"\n",
            encoding="utf-8",
        )
        os.chown(manifest,0,gid)
        os.chmod(manifest,0o440)
        scratch.rename(_ROOT)
        dirfd = os.open(_OWNER / "releases",os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(dirfd)
        finally:os.close(dirfd)
    except BaseException:
        # Unknown partial state is not retried automatically. Preserve its
        # exact .pending path for owned forensic reconciliation.
        raise
    return inspect_prepared_market_source()


if __name__ == "__main__":
    import sys
    sys.dont_write_bytecode = True
    if (len(sys.argv)!=1 or Path(sys.argv[0]) != (
        _CONTROLLER_ROOT / "component_release_market_source_stage.py"
    )):
        raise SystemExit("MARKET_SOURCE_STAGER_SEALED_NO_ARGUMENTS_ONLY")
    print(json.dumps(stage_market_source_component_once(),sort_keys=True))

"""Additive common dependency preparation under the permanent release lock.

Exact reviewed Git manifests and archive hashes are authoritative. No package
install scripts, registry/DB writes, unit switching or financial operations.
"""
from __future__ import annotations

import fcntl
import grp
import json
import os
import pwd
import re
import stat
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import component_dependency_closure as dep

_REQUEST = "operations/infrastructure/component_release_request.json"
_MANIFEST = "operations/infrastructure/component_dependency_manifest.json"
_RECIPE = "operations/infrastructure/component_dependency_recipe.json"
_CANDIDATES = Path("/data/cripta/research/testenvs/component_release_849")
_COMPONENTS = Path("/srv/cripta/components")
_FIELDS = {"schema_version", "operation", "manifest_sha256", "recipe_sha256",
           "candidate_work", "candidate_receipt_sha256", "candidate_source_commit"}


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("COMPONENT_DEPENDENCY_PREPARE_" + reason)


def parse_request(raw: bytes) -> dict[str, Any]:
    row = json.loads(raw)
    _need(len(raw) <= 16384 and isinstance(row, dict) and set(row) == _FIELDS
          and type(row["schema_version"]) is int and row["schema_version"] == 5
          and row["operation"] == "PREPARE_DEPENDENCY_BUNDLE", "REQUEST")
    _need(all(isinstance(row[k], str) and re.fullmatch(r"[a-f0-9]{64}", row[k])
              is not None for k in ("manifest_sha256", "recipe_sha256",
                                    "candidate_receipt_sha256"))
          and isinstance(row["candidate_source_commit"], str)
          and re.fullmatch(r"[a-f0-9]{40}", row["candidate_source_commit"]) is not None
          and isinstance(row["candidate_work"], str)
          and re.fullmatch(r"common-dependency-candidate-[a-z0-9_]{8}",
                           row["candidate_work"]) is not None, "REQUEST_IDENTITY")
    return row


def _owned_file(directory: int, name: str, uid: int, maximum: int):
    _need(re.fullmatch(r"[A-Za-z0-9_.+-]+", name) is not None, "INPUT_NAME")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        _need(stat.S_ISREG(info.st_mode) and info.st_uid == uid
              and info.st_nlink == 1 and not info.st_mode & 0o022
              and 0 < info.st_size <= maximum, "INPUT_OWNER_MODE")
        return os.fdopen(fd, "rb"), info
    except BaseException:
        os.close(fd)
        raise


def _open_child(parent: int, name: str, uid: int) -> int:
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        _need(info.st_uid == uid and not info.st_mode & 0o022, "INPUT_DIRECTORY")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _copy_inputs(plan: dict[str, Any], inputs: dict[str, str], target: Path,
                 uid: int, count: int) -> dict[str, Any]:
    _need(_CANDIDATES.resolve() == _CANDIDATES, "INPUT_PARENT")
    parent = os.open(_CANDIDATES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        work = _open_child(parent, plan["candidate_work"], uid)
        try:
            handle, info = _owned_file(work, "receipt.json", uid, 65536)
            with handle:
                receipt = handle.read(65537)
            _need(len(receipt) == info.st_size
                  and dep.digest(receipt) == plan["candidate_receipt_sha256"], "RECEIPT")
            evidence = json.loads(receipt)
            _need(evidence["state"] == "CANDIDATE_PACKAGE_SMOKE_PASS"
                  and evidence["source_commit"] == plan["candidate_source_commit"]
                  and evidence["dependency_digest"] == plan["manifest_sha256"]
                  and evidence["recipe_digest"] == plan["recipe_sha256"]
                  and evidence["files"] == count and evidence["production_effect"] == "NONE",
                  "RECEIPT_IDENTITY")
            cache = _open_child(work, "packages", uid)
            try:
                for name, expected in sorted(inputs.items()):
                    handle, info = _owned_file(cache, name, uid, dep._LIMIT)
                    with handle, (target / name).open("xb") as out:
                        dep._copy_exact(handle, out, info.st_size, expected, "INPUT_BYTES")
                        _need(os.fstat(handle.fileno()) == info, "INPUT_DRIFT")
                        os.fchmod(out.fileno(), 0o600)
            finally:
                os.close(cache)
        finally:
            os.close(work)
    finally:
        os.close(parent)
    return evidence


def _installed_smoke(root: Path, uid: int, expected: dict[str, Any]) -> dict[str, Any]:
    # Fixed, transient, read-only import probe under the actual runtime actor.
    code = """
import json,os,stat,sys,ssl,sqlite3,psycopg,pydantic,sqlalchemy,websocket,greenlet
from pathlib import Path
root=Path(sys.argv[1])
assert os.geteuid()==int(sys.argv[2])
assert Path(sys.prefix).resolve()==root/"usr"
assert os.readlink("/proc/self/exe")==str(root/"usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")
mapped=set()
for line in Path("/proc/self/maps").read_text().splitlines():
    fields=line.split(maxsplit=5)
    if len(fields)!=6 or not fields[5].startswith("/") or fields[4]=="0":
        continue
    assert not fields[5].endswith(" (deleted)")
    path=Path(fields[5])
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as handle:
        st=os.fstat(handle.fileno())
        major,minor=(int(n,16) for n in fields[3].split(":"))
        assert stat.S_ISREG(st.st_mode) and (os.major(st.st_dev),os.minor(st.st_dev),st.st_ino)==(major,minor,int(fields[4]))
        if handle.read(4)==b"\\x7fELF":
            assert path.is_relative_to(root) and path.resolve()==path
            mapped.add(path)
assert {root/"usr/bin/python3.12",root/"usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"}<=mapped
assert sqlite3.connect(":memory:").execute("SELECT 1").fetchone()==(1,)
print(json.dumps({"python":sys.version,"prefix":sys.prefix,"openssl":ssl.OPENSSL_VERSION,
 "sqlite":sqlite3.sqlite_version,"libpq":psycopg.pq.version(),"psycopg":psycopg.__version__,
 "pydantic":pydantic.__version__,"sqlalchemy":sqlalchemy.__version__,
 "websocket":websocket.__version__,"greenlet":greenlet.__version__}))
"""
    proc = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=40",
        "/usr/bin/env", "PYTHONPATH=" + str(root / "usr/lib/python3.12/site-packages"),
        str(root / "usr/bin/python"), "-B", "-S", "-P", "-c", code, str(root), str(uid),
    ], capture_output=True, text=True, timeout=45,
       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"})
    _need(proc.returncode == 0 and 0 < len(proc.stdout) <= 16384, "INSTALLED_SMOKE")
    result = json.loads(proc.stdout)
    _need(result == {**expected, "prefix": str(root / "usr")}, "INSTALLED_SMOKE_IDENTITY")
    return result


def prepare(raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
            source_check: Callable[[], None], state_root: Path, lock_path: Path) -> str:
    from component_release_host import _dir, _protected, _syncdir, _write

    plan = parse_request(raw)
    _need(os.geteuid() == 0, "ROOT_ACTOR")
    _protected(state_root, directory=True)
    _protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source_check()
        _need(git_bytes("show", reviewed_main + ":" + _REQUEST) == raw, "REQUEST_DRIFT")
        manifest = git_bytes("show", reviewed_main + ":" + _MANIFEST)
        recipe = git_bytes("show", reviewed_main + ":" + _RECIPE)
        files = dep._records(manifest, plan["manifest_sha256"])
        _need(dep.digest(recipe) == plan["recipe_sha256"], "RECIPE_DIGEST")
        inputs = json.loads(manifest)["inputs"]
        uid, gid = pwd.getpwnam("cripta").pw_uid, grp.getgrnam("cripta").gr_gid
        _need(uid != 0 and gid != 0, "RUNTIME_ACTOR")
        with tempfile.TemporaryDirectory(prefix="dependency-inputs-", dir=state_root) as tmp:
            cache = Path(tmp)
            evidence = _copy_inputs(plan, inputs, cache, uid, len(files))
            source_check()
            _protected(_COMPONENTS, directory=True)
            parent = _COMPONENTS / "dependencies"
            _dir(parent, gid)
            root = dep.materialize_packages(cache, parent, manifest, plan["manifest_sha256"],
                                            recipe, plan["recipe_sha256"], owner_uid=0)
        _need(dep.verify_bundle(parent, plan["manifest_sha256"], owner_uid=0) == root,
              "INSTALLED_READBACK")
        smoke = _installed_smoke(root, uid, evidence["smoke"])
        source_check()
        receipt = dep.canonical({
            "schema": 1, "state": "DEPENDENCY_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
            "reviewed_main": reviewed_main, "request_sha256": dep.digest(raw),
            "dependency_digest": plan["manifest_sha256"], "recipe_digest": plan["recipe_sha256"],
            "candidate_receipt_sha256": plan["candidate_receipt_sha256"],
            "installed_root": str(root), "files": len(files), "smoke": smoke,
            "units_changed": False, "database_changed": False, "financial_changed": False,
        })
        path = state_root / ("dependency-" + plan["manifest_sha256"] + ".json")
        if path.exists() or path.is_symlink():
            _protected(path)
            saved = json.loads(path.read_bytes())
            original = saved["reviewed_main"]
            git_bytes("merge-base", "--is-ancestor", original, reviewed_main)
            _need(saved == {**json.loads(receipt), "reviewed_main": original},
                  "INSTALLED_RECEIPT_DRIFT")
        else:
            _write(path, receipt, 0, 0o400)
            _syncdir(state_root)
        return "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    finally:
        os.close(fd)

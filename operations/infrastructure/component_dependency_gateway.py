"""Final Gateway component dependency successor under the existing release lock.

No PREARM invocation, signed-account admission, financial writes or other
service restarts. Historical deployment evidence is retained, never relabelled.
"""
from __future__ import annotations

import grp
import hashlib
import http.client
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import component_dependency_closure as dep
import component_dependency_prepare as stage
import component_release_host as host
from component_release_runtime import (
    FullUnitComponentBindings,
    _JournalUnavailable,
    gateway_dependency_binding,
    gateway_sealed_successor_binding,
    scope_resume_direction,
    transition_component,
)

_UNIT = "cripta-dashboard.service"
_ENTRY = "operations/dashboard/app.py"
_WRAPPER = "operations/infrastructure/gateway_prearm_operator.py"
_PREARM = "operations/implementation/control_p90l90_real_v3_prearm.py"
_HELPER = "src/bybit_workbench/gateway_dependency_binding.py"
_VERIFIER = "src/bybit_workbench/gateway_component_manifest.py"
_DELTA = frozenset({_WRAPPER, _PREARM, _HELPER, _VERIFIER})
_MANIFEST = "GATEWAY_COMPONENT_MANIFEST.json"
_RETAINED = "GATEWAY_RETAINED_DEPLOY.json"
_MARKER = Path("/var/lib/cripta/release/GATEWAY_COMPONENT_DEPLOY.json")
_OLD_OPERATOR = Path("/usr/local/libexec/cripta-gateway-prearm")
_PREARM_UNIT = Path("/etc/systemd/system/cripta-gateway-prearm@.service")
_PREARM_INSTANCES = ("cripta-gateway-prearm@check.service",
                     "cripta-gateway-prearm@evidence.service")
_DASH_TEMPLATE = "operations/systemd/cripta-gateway-dashboard.service.in"
_PREARM_TEMPLATE = "operations/systemd/cripta-gateway-prearm@.service.in"
_OWNER = stage.BindingOwner("GATEWAY", _UNIT, "gateway", _ENTRY, "", None)
_SITE = "usr/lib/python3.12/site-packages"


def need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("COMPONENT_DEPENDENCY_GATEWAY_" + reason)


def read_file(path: Path, gid: int, mode: int, expected: str | None = None) -> bytes:
    info = host._protected(path)
    need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == mode
         and info.st_size <= 8 * 1024**2, "FILE_METADATA")
    raw = host._read_evidence(path, 8 * 1024**2, expected=info)
    need(expected is None or dep.digest(raw) == expected, "FILE_DIGEST")
    return raw


def seal(row: dict[str, Any]) -> bytes:
    return dep.canonical({**row, "seal_sha256": dep.digest(dep.canonical(row))})


def unseal(raw: bytes) -> dict[str, Any]:
    row = json.loads(raw)
    need(isinstance(row, dict) and row.get("seal_sha256") == dep.digest(dep.canonical(
        {k: v for k, v in row.items() if k != "seal_sha256"})), "SEAL")
    return dict(row)


def tree(root: Path, gid: int) -> tuple[str, int]:
    info = host._protected(root, directory=True)
    need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o550, "ROOT_MODE")
    h = hashlib.sha256()
    count = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        files.sort()
        for name in dirs + files:
            path = Path(base) / name
            rel = path.relative_to(root).as_posix()
            if rel == _MANIFEST:
                continue
            s = path.lstat()
            mode = stat.S_IMODE(s.st_mode)
            need(s.st_uid == 0 and s.st_gid == gid, "TREE_OWNER")
            if stat.S_ISDIR(s.st_mode):
                need(mode == 0o550, "TREE_DIRECTORY")
                kind, detail = "D", ""
            elif stat.S_ISREG(s.st_mode):
                need(mode in (0o440, 0o550) and s.st_nlink == 1, "TREE_FILE")
                kind, detail = "F", dep._file_digest(path)
            elif stat.S_ISLNK(s.st_mode):
                kind, detail = "L", os.readlink(path)
                need(rel.startswith(".venv/") and (
                    not detail.startswith("/") or detail == "/usr/bin/python3")
                    and (path.resolve().is_relative_to(root)
                         or path.resolve() == Path("/usr/bin/python3").resolve()), "TREE_LINK")
            else:
                raise RuntimeError("COMPONENT_DEPENDENCY_GATEWAY_TREE_SPECIAL")
            h.update(json.dumps([rel, kind, mode, s.st_size if kind == "F" else 0, detail],
                                separators=(",", ":"), ensure_ascii=True).encode() + b"\n")
            count += 1
    return h.hexdigest(), count


def prepare_artifact(plan: dict[str, Any], old: Path, root: Path, dependency: Path,
                     historical: bytes, git_bytes: Callable[..., bytes],
                     main: str, *, repeated: bool = False,
                     allow_stage: bool = True) -> tuple[bytes, dict[str, Any]]:
    gid = grp.getgrnam("cripta").gr_gid
    for path in (old.parent.parent, old.parent, old):
        host._protected(path, directory=True)
    prior = unseal(read_file(old / _MANIFEST, gid, 0o440, plan["manifest_sha256"]))
    history = unseal(historical)
    if repeated:
        need(prior["schema"] == "CRIPTA_GATEWAY_COMPONENT_V1"
             and prior["source_commit"] == old.name and prior["global_cohort"] == plan["cohort"]
             and prior["dependency_digest"] == dependency.name
             and prior["python_sha256"] == dep._file_digest(dependency / dep._PYTHON)
             and history["schema"] == "CRIPTA_GATEWAY_DEPLOY_V2"
             and history["component_commit"] == prior["prior_component_commit"]
             and history["manifest_sha256"] == prior["retained_manifest_sha256"]
             and dep.digest(historical) == prior["retained_deploy_sha256"],
             "SUCCESSOR_PRIOR_MANIFEST")
        need(tree(old, gid) == (prior["tree_sha256"], prior["tree_entries"]), "PRIOR_TREE")
        git_bytes("merge-base", "--is-ancestor", old.name, root.name)
        git_bytes("merge-base", "--is-ancestor", root.name, main)
        inventory = prior["source_files"]
        before = gateway_source_archive(old.name, git_bytes)
        files = gateway_source_archive(root.name, git_bytes)
        need(inventory == {name: dep.digest(data) for name, data in before.items()}
             and all((old / name).read_bytes() == data for name, data in before.items()),
             "SUCCESSOR_PRIOR_SOURCE")
        need(all(before[name] == files[name] for name in (_DASH_TEMPLATE, _PREARM_TEMPLATE)),
             "SUCCESSOR_TEMPLATE_CHANGE")
        need(before != files, "SUCCESSOR_NO_EXECUTABLE_DELTA")
    else:
        need(prior["schema"] == "CRIPTA_GATEWAY_COMPONENT_V1"
             and prior["source_commit"] == old.name and prior["global_cohort"] == plan["cohort"]
             and "dependency_digest" not in prior and history["component_commit"] == old.name
             and history["manifest_sha256"] == plan["manifest_sha256"]
             and history["schema"] == "CRIPTA_GATEWAY_DEPLOY_V2"
             and dep.digest(historical) == plan["prior_deploy_sha256"], "PRIOR_MANIFEST")
        need(tree(old, gid) == (prior["tree_sha256"], prior["tree_entries"]), "PRIOR_TREE")
        need(dep._file_digest(old / ".venv/bin/python") == plan["restart_python_sha256"]
             == dep._file_digest(dependency / dep._PYTHON), "RESTART_PYTHON")
        git_bytes("merge-base", "--is-ancestor", old.name, root.name)
        git_bytes("merge-base", "--is-ancestor", root.name, main)
        changed = set(git_bytes("diff", "--no-renames", "--name-only", "-z",
                                old.name, root.name, "--").decode().split("\0")) - {""}
        need(changed == _DELTA, "SOURCE_DELTA")
        inventory = prior["source_files"]
        need(isinstance(inventory, dict) and 0 < len(inventory) <= 5000
             and inventory.get(_ENTRY) == plan["source_sha256"] and _HELPER not in inventory,
             "SOURCE_INVENTORY")
        before = host.archive_files(git_bytes("archive", "--format=tar", old.name,
                                              "--", *sorted(inventory)))
        files = host.archive_files(git_bytes("archive", "--format=tar", root.name,
                                             "--", *sorted(set(inventory) | {_HELPER})))
        need(set(before) == set(inventory) and set(files) == set(inventory) | {_HELPER},
             "SOURCE_SET")
        need({p for p in before if before[p] != files[p]} == _DELTA - {_HELPER},
             "RETAINED_SOURCE_DELTA")
        for name, data in before.items():
            need(dep.digest(data) == inventory[name] and (old / name).read_bytes() == data,
                 "PRIOR_SOURCE_BYTES")
        for name in _DELTA:
            need(git_bytes("show", main + ":" + name) == files[name], "REVIEWED_SOURCE_BYTES")
    files[_RETAINED] = historical
    expected = set(files)
    dirs = {Path(p).parent for p in files}
    all_dirs = {a for d in dirs for a in (d, *d.parents) if a != Path(".")}
    modes = {p: stat.S_IMODE((old / p).stat().st_mode) if p in inventory else 0o440
             for p in files}
    pending = root.with_name(".pending-" + root.name)
    need(not os.path.lexists(pending), "PENDING_RECONCILE")
    staged = not root.exists()
    if staged:
        need(allow_stage, "SUCCESSOR_PACKAGE_NOT_PREPARED")
        need(not os.path.lexists(root), "ROOT_SYMLINK")
        pending.mkdir(mode=0o700)
        os.chown(pending, 0, gid)
        for directory in sorted(all_dirs, key=lambda x: len(x.parts)):
            target = pending / directory
            target.mkdir(mode=0o750)
            os.chown(target, 0, gid)
        for name, data in files.items():
            host._write(pending / name, data, gid, modes[name])
        for directory in sorted(all_dirs, key=lambda x: -len(x.parts)):
            (pending / directory).chmod(0o550)
            host._syncdir(pending / directory)
        pending.chmod(0o550)
    target = pending if staged else root
    actual = {p.relative_to(target).as_posix() for p in target.rglob("*") if not p.is_dir()}
    need(actual == expected | (set() if staged else {_MANIFEST}), "ARTIFACT_FILE_SET")
    need({p.relative_to(target) for p in target.rglob("*") if p.is_dir()} == all_dirs,
         "ARTIFACT_DIRECTORY_SET")
    for name, data in files.items():
        need(read_file(target / name, gid, modes[name]) == data, "CANDIDATE_BYTES")
    tree_sha, entries = tree(target, gid)
    meta = {
        "schema": "CRIPTA_GATEWAY_COMPONENT_V1", "source_commit": root.name,
        "source_tree": git_bytes("rev-parse", root.name + "^{tree}").decode().strip(),
        "global_cohort": plan["cohort"], "source_files": {
            p: dep.digest(files[p]) for p in sorted(expected - {_RETAINED})
        }, "tree_sha256": tree_sha, "tree_entries": entries,
        "dependency_origin": str(dependency), "dependency_fingerprint": dependency.name,
        "python_sha256": plan["restart_python_sha256"], "dependency_digest": dependency.name,
        "prior_component_commit": prior["prior_component_commit"] if repeated else old.name,
        "retained_manifest_sha256": (prior["retained_manifest_sha256"]
                                     if repeated else plan["manifest_sha256"]),
        "retained_deploy_sha256": (prior["retained_deploy_sha256"]
                                   if repeated else plan["prior_deploy_sha256"]),
    }
    manifest = seal(meta)
    if staged:
        host._write(pending / _MANIFEST, manifest, gid, 0o440)
        host._syncdir(pending)
        pending.rename(root)
        host._syncdir(root.parent)
    need(read_file(root / _MANIFEST, gid, 0o440) == manifest
         and tree(root, gid) == (tree_sha, entries), "ARTIFACT_READBACK")
    return manifest, prior


def prearm_binding(old: bytes, prior: Path, root: Path, dependency: Path) -> bytes:
    before = b"ExecStart=/usr/local/libexec/cripta-gateway-prearm %i\n"
    command = (f"ExecStart={dependency}/usr/bin/python -B -S -P "
               f"{root}/{_WRAPPER} %i\n").encode()
    need(old.count(os.fsencode(prior)) == 3 and old.count(before) == 1
         and len([l for l in old.splitlines() if l.startswith(b"ExecStart=")]) == 1,
         "PREARM_UNIT_SCOPE")
    result = old.replace(os.fsencode(prior), os.fsencode(root)).replace(before, command)
    need(result.replace(command, before).replace(os.fsencode(root), os.fsencode(prior)) == old,
         "PREARM_UNIT_DELTA")
    return result


def prearm_state() -> dict[str, dict[str, str]]:
    keys = ("Id", "ActiveState", "SubState", "MainPID", "NRestarts", "Job", "DropInPaths")
    result = {}
    for unit in _PREARM_INSTANCES:
        raw = host._ctl("show", unit, *[f"--property={k}" for k in keys])
        fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        need(set(fields) == set(keys) and fields["Id"] == unit
             and fields["ActiveState"] in ("inactive", "failed")
             and fields["MainPID"] == "0" and fields["Job"] in ("", "0")
             and fields["DropInPaths"] == "", "PREARM_ACTIVE")
        result[unit] = fields
    listing = host._ctl("list-units", "--all", "--plain", "--no-legend",
                        "cripta-gateway-prearm@*.service")
    need(all(line.split()[0] in _PREARM_INSTANCES for line in listing.splitlines()
             if line.strip()), "PREARM_EXTRA_INSTANCE")
    return result


def command(root: Path, dependency: Path | None) -> list[str]:
    if dependency is None:
        return [str(root / ".venv/bin/python"), "-B", str(root / _ENTRY)]
    return [str(dependency / dep._LAUNCHER), "-B", "-S", "-P", str(root / _ENTRY)]


def loaded(plan: dict[str, Any], root: Path, dependency: Path | None,
           *, old_python: str, expected_restarts: str = "0") -> dict[str, Any]:
    fields = stage._binding_unit(_OWNER)
    need(fields["NeedDaemonReload"] == "no" and expected_restarts.isdigit()
         and fields["NRestarts"] == expected_restarts, "UNIT_IDENTITY")
    identity = host._loaded(_UNIT, root, _ENTRY, commit=plan["cohort"])
    proc = Path("/proc") / str(identity["pid"])
    args = [os.fsdecode(a) for a in (proc / "cmdline").read_bytes().split(b"\0") if a]
    expected = command(root, dependency)
    paths = str(root / "src") + ":" + str(root)
    if dependency is not None:
        lib = str(dependency / "usr/bin") + "/../lib/x86_64-linux-gnu"
        expected = [lib + "/ld-linux-x86-64.so.2", "--inhibit-cache", "--library-path",
                    lib, "--argv0", expected[0], str(dependency / dep._PYTHON), *expected[1:]]
        dep.verify_loaded(dependency, identity["pid"])
        paths += ":" + str(dependency / _SITE)
    else:
        need(dep._file_digest(proc / "exe") in (old_python, plan["restart_python_sha256"]),
             "PRIOR_LOADED_PYTHON")
    need(args == expected and [a for a in (proc / "environ").read_bytes().split(b"\0")
         if a.startswith(b"PYTHONPATH=")] == [b"PYTHONPATH=" + paths.encode()],
         "PROCESS_BINDING")
    need(host._loaded(_UNIT, root, _ENTRY, commit=plan["cohort"]) == identity,
         "PROCESS_CHANGED")
    return identity


_IMPORT = r'''
import hashlib,importlib.metadata as md,json,os,socket,sys
from pathlib import Path
import psycopg
def blocked(*args,**kwargs):
    raise RuntimeError("GATEWAY_IMPORT_SIDE_EFFECT")
socket.socket.connect=blocked
socket.create_connection=blocked
psycopg.connect=blocked
psycopg.Connection.connect=blocked
from operations.dashboard import app
from operations.implementation import control_p90l90_real_v3_prearm as prearm
from bybit_workbench.universal_entry.p90l90_real_source_compatibility import consumer_contract_digest
root=Path(sys.argv[1])
site=Path(sys.argv[2])
assert Path(app.__file__).resolve()==root/"operations/dashboard/app.py"
assert Path(prearm.__file__).resolve()==root/"operations/implementation/control_p90l90_real_v3_prearm.py"
assert callable(app.Handler.do_GET) and callable(prearm.installed_identity)
names={"annotated-types","greenlet","psycopg","pydantic","pydantic-core","sqlalchemy",
       "typing-extensions","typing-inspection","websocket-client"}
versions={d.metadata["Name"].lower().replace("_","-"):d.version
          for d in md.distributions(path=[str(site)])
          if d.metadata["Name"].lower().replace("_","-") in names}
assert set(versions)==names
for name in ("annotated_types","greenlet","psycopg","pydantic","pydantic_core","sqlalchemy",
             "typing_extensions","typing_inspection","websocket"):
    module=__import__(name)
    assert Path(module.__file__).resolve().is_relative_to(site)
for name,mod in tuple(sys.modules.items()):
    if name.startswith(("bybit_workbench","operations.dashboard","operations.implementation")) and getattr(mod,"__file__",None):
        assert Path(mod.__file__).resolve().is_relative_to(root)
print(json.dumps({"python":list(sys.version_info[:3]),"pq":psycopg.pq.version(),
                  "versions":versions,"consumer_digest":consumer_contract_digest(root)}))
'''

_SELF = r'''
import json,sys
from pathlib import Path
from bybit_workbench.gateway_component_manifest import (
    verify_manifest, checked_seal, _validate_deploy_history, validate_deploy,
    DEPLOY, MANIFEST, RETAINED_DEPLOY,
)
from bybit_workbench.gateway_dependency_binding import verify_interpreter
root=Path(sys.argv[1])
meta,digest=verify_manifest(root,Path("/srv/cripta/source_checkout"))
assert verify_interpreter(root,meta) is not None
old=root.parent/meta["prior_component_commit"]
retained=checked_seal((root/RETAINED_DEPLOY).read_bytes())
_validate_deploy_history(retained,old,meta["retained_manifest_sha256"])
if sys.argv[3]=="loaded":
    row=checked_seal(DEPLOY.read_bytes())
    validate_deploy(row,root,digest,meta)
print(json.dumps({"manifest_sha256":digest,"dependency_digest":meta["dependency_digest"],
                  "historical_deploy":"VERIFIED","mode":sys.argv[3]}))
'''

_DB = r'''
import json,sys
import psycopg
from operations.dashboard.app import opportunity_state
connect=psycopg.connect
def readonly(*args,**kwargs):
    options=kwargs.get("options","")
    kwargs["options"]=options+" -c default_transaction_read_only=on -c statement_timeout=8000"
    return connect(*args,**kwargs)
psycopg.connect=readonly
result=opportunity_state()
assert isinstance(result,dict) and "counts" in result and "items" in result
assert isinstance(result["counts"],dict) and isinstance(result["items"],list)
print(json.dumps({"read_model":"PASS","count_keys":sorted(result["counts"]),
                  "items":len(result["items"])}))
'''


def probe(root: Path, dependency: Path | None, program: str, cohort: str,
          *, isolated: bool, mode: str = "import") -> dict[str, Any]:
    site = (root / ".venv/lib/python3.12/site-packages" if dependency is None
            else dependency / _SITE)
    paths = str(root / "src") + ":" + str(root)
    if dependency is not None:
        paths += ":" + str(site)
    argv = command(root, dependency)[:-1]
    result = subprocess.run([
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes", "--property=TimeoutStartSec=40",
        "--property=WorkingDirectory=" + str(root),
        *(["--property=PrivateNetwork=yes", "--property=PrivateTmp=yes"] if isolated else []),
        "/usr/bin/env", "PYTHONPATH=" + paths, "PYTHONNOUSERSITE=1",
        "CRIPTA_RELEASE_COMMIT=" + cohort, *argv, "-c", program,
        str(root), str(site), mode,
    ], capture_output=True, text=True, timeout=45, env=host._ENV)
    need(result.returncode == 0 and 0 < len(result.stdout) <= 16384, "PROBE_" + mode.upper())
    row = json.loads(result.stdout)
    need(isinstance(row, dict), "PROBE_FORMAT")
    return row


def _verify_import_abi(prior: dict[str, Any], candidate: dict[str, Any], *,
                       source_successor: bool) -> None:
    """Separate interpreter/dependency ABI from a reviewed source identity.

    The initial dependency-only binding must retain its legacy consumer hash.
    A sealed source successor has independently checked source/manifest bytes;
    its changed consumer hash is not an ABI failure or compatibility admission.
    The existing controller admission is still mandatory before activation.
    """
    fields = {"python", "pq", "versions", "consumer_digest"}
    need(set(prior) == set(candidate) == fields
         and all(isinstance(row["consumer_digest"], str)
                 and re.fullmatch(r"[a-f0-9]{64}", row["consumer_digest"]) is not None
                 for row in (prior, candidate)), "IMPORT_PROOF_FORMAT")
    need(all(prior[key] == candidate[key] for key in fields - {"consumer_digest"}),
         "IMPORT_ABI_PARITY")
    need(source_successor or prior["consumer_digest"] == candidate["consumer_digest"],
         "IMPORT_ABI_PARITY")


def http_sample() -> dict[str, Any]:
    result = {}
    for route, code in (("/healthz", 200), ("/login", 200), ("/api/status", 401)):
        connection = http.client.HTTPConnection("127.0.0.1", 8765, timeout=5)
        try:
            connection.request("GET", route)
            reply = connection.getresponse()
            raw = reply.read(1048577)
            need(reply.status == code and 0 < len(raw) <= 1048576, "HTTP_STATUS")
            if route == "/healthz":
                need(json.loads(raw) == {"status": "ok"}, "HEALTHZ")
            elif route == "/api/status":
                need(json.loads(raw).get("error") == "AUTH_REQUIRED", "AUTH_BOUNDARY")
            result[route] = {"status": code, "sha256": dep.digest(raw)}
        finally:
            connection.close()
    return result


def replace(path: Path, prior: bytes, candidate: bytes, *, gid: int, mode: int) -> None:
    current = read_file(path, gid, mode)
    need(current in (prior, candidate), "AUXILIARY_OUTCOME_UNKNOWN")
    if current == candidate:
        return
    with tempfile.TemporaryDirectory(prefix=".gateway-dependency-", dir=path.parent) as tmp:
        target = Path(tmp) / path.name
        host._write(target, candidate, gid, mode)
        need(read_file(path, gid, mode) == current, "AUXILIARY_CAS")
        os.replace(target, path)
        host._syncdir(path.parent)
    need(read_file(path, gid, mode) == candidate, "AUXILIARY_READBACK")



_GATEWAY_SOURCE_ROOTS = (
    "src", "operations/dashboard", _PREARM,
    "operations/infrastructure/component_release_plan.py",
    "operations/infrastructure/gateway_component_deploy_865.py",
    _WRAPPER, _DASH_TEMPLATE, _PREARM_TEMPLATE,
)


def gateway_source_archive(commit: str, git_bytes: Callable[..., bytes]) -> dict[str, bytes]:
    files = host.archive_files(git_bytes("archive", "--format=tar", commit,
                                         "--", *_GATEWAY_SOURCE_ROOTS))
    need(set(_GATEWAY_SOURCE_ROOTS[2:]) <= set(files)
         and {_ENTRY, _HELPER, _VERIFIER} <= set(files)
         and all(name.startswith(("src/", "operations/dashboard/"))
                 or name in _GATEWAY_SOURCE_ROOTS[2:] for name in files), "SUCCESSOR_SOURCE_SET")
    return files


def sealed_prearm_successor(old: bytes, prior: Path, root: Path, dependency: Path) -> bytes:
    cmd = (f"ExecStart={dependency}/usr/bin/python -B -S -P {prior}/{_WRAPPER} %i\n").encode()
    legacy = b"ExecStart=/usr/local/libexec/cripta-gateway-prearm %i\n"
    need(old.count(cmd) == 1 and root != prior, "SUCCESSOR_PREARM_COMMAND")
    original = old.replace(cmd, legacy, 1)
    temporary = original.replace(os.fsencode(prior), os.fsencode(root))
    need(prearm_binding(temporary, root, prior, dependency) == old, "SUCCESSOR_PREARM_PRIOR")
    return prearm_binding(original, prior, root, dependency)


def _prior_operator_binding(
    backup: Path, *, allow_stage: bool, expected_sha256: str | None = None,
) -> bytes:
    path = backup / "prior.operator"
    if path.exists() or path.is_symlink():
        return read_file(path, 0, 0o600)
    if expected_sha256 is not None:
        # Older sealed Gateway bind checkpoints predate the operator member.
        # Re-attestation may derive that member from the protected installed
        # operator only when the reviewed request seals its exact digest.  A
        # non-staging path must remain read-only; it must never materialize a
        # missing historical member during activation or inventory readback.
        installed = read_file(_OLD_OPERATOR, 0, 0o755, expected_sha256)
        if allow_stage:
            host._write(path, installed, 0, 0o600)
            host._syncdir(backup)
            return read_file(path, 0, 0o600, expected_sha256)
        return installed
    need(allow_stage, "LEGACY_PRIOR_OPERATOR_REPAIR_SCOPE")
    installed = read_file(_OLD_OPERATOR, 0, 0o755)
    host._write(path, installed, 0, 0o600)
    host._syncdir(backup)
    return read_file(path, 0, 0o600, dep.digest(installed))


def _verify_gateway_rollback_checkpoint(
    root: Path, manifest: bytes, bindings: dict[str, bytes],
    *, legacy_missing_member: str | None = None,
    legacy_missing_sha256: str | None = None,
) -> None:
    """Verify a legacy checkpoint without materializing an omitted member."""
    missing = tuple(
        name for name in bindings
        if not ((root / name).exists() or (root / name).is_symlink())
    )
    if not missing:
        host._verify_rollback_checkpoint(root, manifest, bindings)
        return
    need(missing == (legacy_missing_member,) and legacy_missing_sha256 is not None,
         "LEGACY_OPERATOR_CHECKPOINT_SCOPE")
    assert legacy_missing_member is not None
    need(dep.digest(bindings[legacy_missing_member]) == legacy_missing_sha256,
         "LEGACY_OPERATOR_CHECKPOINT_DIGEST")
    retained = {name: value for name, value in bindings.items() if name not in missing}
    host._verify_rollback_checkpoint(root, manifest, retained)


def _gateway_registry_members(
    current: dict[str, bytes], selected: dict[str, bytes], *,
    legacy_prior_operator_sha256: str | None,
    legacy_candidate_operator_missing: bool,
) -> dict[str, bytes]:
    """Re-attest an old successor whose checkpoint predates operator binding."""
    need(set(current) == set(selected), "REGISTRY_GATEWAY_MEMBER_SCOPE")
    if current == selected:
        return selected
    need(legacy_candidate_operator_missing, "REGISTRY_GATEWAY_OPERATOR_SCOPE")
    need(all(current[name] == selected[name] for name in _GATEWAY_MEMBERS
             if name != "operator"), "REGISTRY_GATEWAY_MEMBER_DRIFT")
    need(legacy_prior_operator_sha256 is not None
         and dep.digest(current["operator"]) == legacy_prior_operator_sha256,
         "REGISTRY_GATEWAY_PRIOR_OPERATOR_DIGEST")
    return {**selected, "operator": current["operator"]}


@dataclass(frozen=True)
class GatewaySuccessor:
    plan: dict[str, Any]
    old: Path
    root: Path
    manifest: bytes
    prior_meta: dict[str, Any]
    bindings: dict[str, bytes]
    legacy_prior_operator_sha256: str | None
    verify_prior: Callable[[], None]


def successor_inputs(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, dependency: Path, allow_stage: bool,
) -> GatewaySuccessor:
    request = stage._successor_request(raw)
    need(request["component"] == "GATEWAY" and request["dependency_digest"] == dependency.name,
         "SUCCESSOR_SCOPE")
    baseline, commit = request["baseline_commit"], request["source_commit"]
    main, key = request["prior_binding_main"], request["prior_binding_request_sha256"]
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    releases = stage._COMPONENTS / "gateway/releases"
    old, root = releases / baseline, releases / commit
    gid = grp.getgrnam("cripta").gr_gid
    prior_manifest = read_file(old / _MANIFEST, gid, 0o440, request["prior_manifest_sha256"])
    meta = unseal(prior_manifest)
    reviewed = host._reviewed_request_bytes(main, key, git_bytes)
    if json.loads(reviewed).get("operation") == "ACTIVATE_SEALED_SUCCESSOR":
        selection, previous = stage._selected_successor_preparation(
            reviewed, reviewed_main=main, git_bytes=git_bytes,
        )
        prior_plan = stage._successor_request(previous)
        need(dep.digest(reviewed) == key, "SUCCESSOR_PRIOR_REQUEST")
        prefix = "successor-activation-"
    else:
        members = [r for r in stage._binding_members(reviewed) if dep.digest(r) == key]
        need(len(members) == 1, "SUCCESSOR_PRIOR_REQUEST")
        prior_plan = stage.parse_binding_request(members[0])
        prefix = "dependency-bind-"
    need(prior_plan["component"] == "GATEWAY" and prior_plan["source_commit"] == baseline
         and prior_plan["dependency_digest"] == dependency.name, "SUCCESSOR_PRIOR_SCOPE")
    journal, backup = state_root / (prefix + key + ".jsonl"), backup_root / (prefix + key)
    info = host._protected(journal)
    need(0 < info.st_size <= 8 * 1024 * 1024, "SUCCESSOR_JOURNAL")
    journal_raw = host._read_evidence(journal, 8 * 1024 * 1024, expected=info)
    events = [json.loads(line) for line in journal_raw.splitlines()]
    need(journal_raw.endswith(b"\n") and len(events) >= 2
         and events[0].get("phase") == "ADMISSION"
         and events[0].get("request_sha256") == key and events[0].get("reviewed_main") == main
         and events[-1].get("phase") == "COMPONENT_RUNTIME_ACCEPTED"
         and events[-1].get("source_commit") == baseline
         and events[-1].get("dependency_digest") == dependency.name
         and any(e.get("phase") == "GATEWAY_DEPENDENCY_STABILITY_PROVEN" for e in events),
         "SUCCESSOR_PRIOR_ACCEPTANCE")
    host._protected(backup, directory=True)
    proof = read_file(backup / "manifest.json", 0, 0o600, events[0]["manifest_sha256"])
    need(json.loads(proof)["manifest_sha256"] == dep.digest(prior_manifest),
         "SUCCESSOR_PRIOR_MANIFEST")
    old_bindings = {name: read_file(backup / name, 0, 0o600) for name in (
        "prior.service", "candidate.service", "prior.prearm", "candidate.prearm",
        "prior.deploy", "candidate.deploy",
    )}
    prior = old_bindings["candidate.service"]
    prior_prearm = old_bindings["candidate.prearm"]
    prior_deploy = old_bindings["candidate.deploy"]
    old_bindings["prior.operator"] = _prior_operator_binding(
        backup, allow_stage=allow_stage,
        expected_sha256=prior_plan.get("prior_operator_sha256"),
    )
    prior_marker = unseal(prior_deploy)
    need(dep.digest(prior) == request["prior_unit_sha256"]
         and prior_marker["schema"] == "CRIPTA_GATEWAY_DEPENDENCY_DEPLOY_V3"
         and prior_marker["component_commit"] == baseline
         and prior_marker["manifest_sha256"] == dep.digest(prior_manifest)
         and prior_marker["dashboard_unit_sha256"] == dep.digest(prior)
         and prior_marker["prearm_unit_sha256"] == dep.digest(prior_prearm)
         and prior_marker["dependency_digest"] == dependency.name, "SUCCESSOR_PRIOR_BINDING")
    if prefix == "successor-activation-":
        receipt = read_file(backup / "preparation.json", 0, 0o600)
        old_bindings["preparation.json"] = receipt
        stage._verify_successor_prepared_receipt(
            selection, previous, receipt, manifest=prior_manifest, candidate_unit=prior,
            prior_pid=json.loads(receipt)["prior_pid"],
        )
    historical = read_file(old / _RETAINED, gid, 0o440, meta["retained_deploy_sha256"])
    plan = {"component": "GATEWAY", "source_commit": commit, "prior_commit": baseline,
            "cohort": meta["global_cohort"], "manifest_sha256": dep.digest(prior_manifest),
            "restart_python_sha256": meta["python_sha256"]}

    legacy_prior_operator_sha256 = prior_plan.get("prior_operator_sha256")

    def verify_prior() -> None:
        need(host._read_evidence(journal, 8 * 1024 * 1024) == journal_raw
             and read_file(old / _MANIFEST, gid, 0o440) == prior_manifest
             and read_file(old / _RETAINED, gid, 0o440) == historical
             and tree(old, gid) == (meta["tree_sha256"], meta["tree_entries"]),
             "SUCCESSOR_PRIOR_DRIFT")
        _verify_gateway_rollback_checkpoint(
            backup, proof, old_bindings,
            legacy_missing_member="prior.operator",
            legacy_missing_sha256=legacy_prior_operator_sha256,
        )

    verify_prior()
    manifest, _ = prepare_artifact(
        plan, old, root, dependency, historical, git_bytes, reviewed_main,
        repeated=True, allow_stage=allow_stage,
    )
    candidate = gateway_sealed_successor_binding(prior, baseline, commit, dependency.name)
    candidate_prearm = sealed_prearm_successor(prior_prearm, old, root, dependency)
    marker = seal({"schema": "CRIPTA_GATEWAY_DEPENDENCY_DEPLOY_V3",
        "component_commit": root.name, "loaded_path": str(root),
        "manifest_sha256": dep.digest(manifest), "global_cohort": plan["cohort"],
        "operator_sha256": dep._file_digest(root / _WRAPPER),
        "dashboard_unit_sha256": dep.digest(candidate),
        "prearm_unit_sha256": dep.digest(candidate_prearm),
        "dependency_digest": dependency.name, "retained_deploy_sha256": dep.digest(historical)})
    return GatewaySuccessor(plan, old, root, manifest, meta, {
        "prior.service": prior, "candidate.service": candidate,
        "prior.prearm": prior_prearm, "candidate.prearm": candidate_prearm,
        "prior.operator": read_file(_OLD_OPERATOR, 0, 0o755),
        "candidate.operator": (root / _WRAPPER).read_bytes(),
        "prior.deploy": prior_deploy, "candidate.deploy": marker,
    }, legacy_prior_operator_sha256, verify_prior)


def prepare_successor_locked(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, dependency: Path,
) -> str:
    source_check()
    package = successor_inputs(
        raw, reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
        backup_root=backup_root, dependency=dependency, allow_stage=True,
    )
    plan, old, root, bindings = package.plan, package.old, package.root, package.bindings
    gid = grp.getgrnam("cripta").gr_gid

    def read_prior() -> dict[str, Any]:
        need(stage._unit_file(_OWNER.unit_path) == bindings["prior.service"]
             and read_file(_PREARM_UNIT, 0, 0o644) == bindings["prior.prearm"]
             and read_file(_MARKER, gid, 0o640) == bindings["prior.deploy"], "SUCCESSOR_PRIOR_LIVE")
        prearm_state()
        return loaded(plan, old, dependency, old_python=package.prior_meta["python_sha256"])

    prior = read_prior()
    _verify_import_abi(
        probe(old, dependency, _IMPORT, plan["cohort"], isolated=True),
        probe(root, dependency, _IMPORT, plan["cohort"], isolated=True),
        source_successor=True,
    )
    probe(root, dependency, _SELF, plan["cohort"], isolated=True, mode="prepared")
    source_check()
    package.verify_prior()
    need(read_prior() == prior, "SUCCESSOR_PRIOR_DRIFT")
    return stage._persist_successor_preparation(
        state_root, raw, manifest=package.manifest, candidate_unit=bindings["candidate.service"],
        prior_pid=prior["pid"],
    )


def activate_successor_locked(
    raw: bytes, selection: dict[str, Any], prepared: bytes, *,
    reviewed_main: str, request_reviewed_main: str | None = None,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, dependency: Path,
    compatibility_check: Callable[[str, str, str], None],
) -> str:
    package = successor_inputs(
        prepared, reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
        backup_root=backup_root, dependency=dependency, allow_stage=False,
    )
    receipt = read_file(state_root / ("successor-" + dep.digest(prepared) + ".json"), 0, 0o600)
    pid = json.loads(receipt)["prior_pid"]
    stage._verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=package.manifest,
        candidate_unit=package.bindings["candidate.service"], prior_pid=pid,
    )
    return bind_locked(
        raw, reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
        request_reviewed_main=request_reviewed_main,
        state_root=state_root, backup_root=backup_root, dependency=dependency,
        successor=package, preparation=receipt, prepared_pid=pid,
        compatibility_check=compatibility_check,
    )



# The protected operator is part of the Gateway identity, not an incidental
# helper. The V3 marker already seals its digest; keep the physical file in
# the same CAS/rollback window as the unit, prearm unit and deploy marker.
_GATEWAY_MEMBERS = ("service", "prearm", "operator", "deploy")
_GATEWAY_STOP_COMMAND = "GATEWAY_STOP_COMMAND_INTENT"
_GATEWAY_STOP_VERIFIED = "GATEWAY_STOP_VERIFIED"
_GATEWAY_MEMBER_INTENT = "GATEWAY_MEMBER_INTENT"
_GATEWAY_MEMBER_VERIFIED = "GATEWAY_MEMBER_VERIFIED"
_GATEWAY_EARLY_PHASES = frozenset({
    _GATEWAY_STOP_COMMAND, _GATEWAY_STOP_VERIFIED, _GATEWAY_MEMBER_INTENT,
    _GATEWAY_MEMBER_VERIFIED,
})


def _gateway_binding_hashes(bindings: dict[str, bytes]) -> dict[str, dict[str, str]]:
    return {side: {member: dep.digest(bindings[f"{side}.{member}"])
                   for member in _GATEWAY_MEMBERS}
            for side in ("prior", "candidate")}


def _gateway_read_members(gid: int) -> dict[str, bytes]:
    return {"service": stage._unit_file(_OWNER.unit_path),
            "prearm": read_file(_PREARM_UNIT, 0, 0o644),
            "operator": read_file(_OLD_OPERATOR, 0, 0o755),
            "deploy": read_file(_MARKER, gid, 0o640)}


def _gateway_manager_policy() -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    keys = ("Id", "LoadState", "User", "Group", "FragmentPath", "DropInPaths",
            "UnitFileState", "NeedDaemonReload", "WorkingDirectory", "ExecStart", "Job")
    policy, fields_by_unit = {}, {}
    for unit in (_UNIT, *_PREARM_INSTANCES):
        raw = host._ctl("show", unit, *[f"--property={key}" for key in keys])
        fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        need(set(fields) == set(keys) and fields["Id"] == unit
             and fields["LoadState"] == "loaded" and fields["User"] == fields["Group"] == "cripta"
             and fields["FragmentPath"] == str(_OWNER.unit_path if unit == _UNIT else _PREARM_UNIT)
             and fields["DropInPaths"] == "" and fields["Job"] in ("", "0")
             and fields["NeedDaemonReload"] in ("yes", "no")
             and fields["UnitFileState"] in (
                 ("enabled", "enabled-runtime", "disabled") if unit == _UNIT else ("static",)
             ), "EARLY_MANAGER_SCOPE")
        policy[unit] = fields["UnitFileState"]
        fields_by_unit[unit] = fields
    return policy, fields_by_unit


def _gateway_manager_matches(
    fields: dict[str, dict[str, str]], selected: dict[str, bytes],
) -> None:
    from component_release_runtime import _full_unit_manager_matches

    for unit in (_UNIT, *_PREARM_INSTANCES):
        raw = selected["service"] if unit == _UNIT else selected["prearm"].replace(
            b"%i", unit.split("@", 1)[1].removesuffix(".service").encode("ascii"),
        )
        need(fields[unit]["NeedDaemonReload"] == "no"
             and _full_unit_manager_matches(fields[unit], raw), "EARLY_MANAGER_DRIFT")


def _gateway_window(
    rows: list[dict[str, Any]], *, new: bool, hashes: dict[str, dict[str, str]],
) -> tuple[dict[str, Any], list[tuple[str, str | None]]]:
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    need(bool(rows) and rows[0]["phase"] == prefix + "STOP_INTENT", "EARLY_WINDOW")
    snapshot = rows[0].get("stop_snapshot")
    need(isinstance(snapshot, dict) and set(snapshot) == {"kind", "process", "members"}
         and snapshot["kind"] in ("RUNNING", "STOPPED")
         and isinstance(snapshot["members"], dict)
         and set(snapshot["members"]) == set(_GATEWAY_MEMBERS), "EARLY_SNAPSHOT")
    initial = hashes["prior" if new else "candidate"]
    target = hashes["candidate" if new else "prior"]
    need(all(snapshot["members"][m] in (initial[m], target[m]) for m in _GATEWAY_MEMBERS)
         and (not new or snapshot["kind"] == "RUNNING"), "EARLY_SNAPSHOT_MEMBERS")
    if snapshot["kind"] == "RUNNING":
        process = snapshot["process"]
        need(snapshot["members"] == initial and isinstance(process, dict)
             and type(process.get("pid")) is int and process["pid"] > 0, "EARLY_SNAPSHOT_PROCESS")
    else:
        need(snapshot["process"] is None, "EARLY_SNAPSHOT_PROCESS")
    expected: list[tuple[str, str | None]] = []
    if snapshot["kind"] == "RUNNING":
        expected.append((_GATEWAY_STOP_COMMAND, None))
    expected += [(_GATEWAY_STOP_VERIFIED, None), (prefix + "BINDING_INTENT", None)]
    for member in _GATEWAY_MEMBERS:
        expected.extend([(_GATEWAY_MEMBER_INTENT, member), (_GATEWAY_MEMBER_VERIFIED, member)])
    expected.extend([(prefix + "RELOAD_INTENT", None), (prefix + "START_INTENT", None)])
    observed = [(row["phase"], row.get("member")) for row in rows[1:]]
    need(observed == expected[:len(observed)]
         and all(row.get("candidate") is new for row in rows[1:]
                 if row["phase"] in (_GATEWAY_MEMBER_INTENT, _GATEWAY_MEMBER_VERIFIED)),
         "EARLY_WINDOW_ORDER")
    return snapshot, expected


def _gateway_member_state(
    rows: list[dict[str, Any]], *, initial: dict[str, str],
    target: dict[str, str], actual: dict[str, str],
) -> None:
    need(set(initial) == set(target) == set(actual) == set(_GATEWAY_MEMBERS),
         "EARLY_MEMBER_SET")
    intents = [row["member"] for row in rows if row["phase"] == _GATEWAY_MEMBER_INTENT]
    verified = [row["member"] for row in rows if row["phase"] == _GATEWAY_MEMBER_VERIFIED]
    need(intents == list(_GATEWAY_MEMBERS[:len(intents)])
         and verified == list(_GATEWAY_MEMBERS[:len(verified)])
         and len(intents) - len(verified) in (0, 1), "EARLY_MEMBER_ORDER")
    for member in _GATEWAY_MEMBERS:
        permitted = ((target[member],) if member in verified else
                     (initial[member], target[member]) if member in intents else
                     (initial[member],))
        need(actual[member] in permitted, "EARLY_MEMBER_DRIFT:" + member)


def _gateway_continue_members(
    rows: list[dict[str, Any]], *, new: bool, initial: dict[str, str],
    selected: dict[str, bytes], read: Callable[[], dict[str, bytes]],
    stopped: Callable[[], None], write: Callable[[str], None],
    record: Callable[..., None],
) -> None:
    """Three fixed members: reconcile the last durable CAS, never guess drift."""
    target = {m: dep.digest(selected[m]) for m in _GATEWAY_MEMBERS}
    ledger = list(rows)

    def verify() -> dict[str, bytes]:
        stopped()
        values = read()
        _gateway_member_state(ledger, initial=initial, target=target,
                              actual={m: dep.digest(v) for m, v in values.items()})
        return values

    def append(phase: str, member: str) -> None:
        record(phase, member=member, candidate=new)
        ledger.append({"phase": phase, "member": member, "candidate": new})

    verify()
    for member in _GATEWAY_MEMBERS:
        if any(row["phase"] == _GATEWAY_MEMBER_VERIFIED and row["member"] == member
               for row in ledger):
            continue
        if not any(row["phase"] == _GATEWAY_MEMBER_INTENT and row["member"] == member
                   for row in ledger):
            verify()
            append(_GATEWAY_MEMBER_INTENT, member)
        if verify()[member] != selected[member]:
            write(member)
        need(verify()[member] == selected[member], "EARLY_MEMBER_READBACK:" + member)
        append(_GATEWAY_MEMBER_VERIFIED, member)
    need(verify() == selected, "EARLY_MEMBERS_FINAL")


def _gateway_early_route(
    events: list[dict[str, Any]], *, hashes: dict[str, dict[str, str]],
) -> tuple[bool, list[dict[str, Any]]] | None:
    phases = [row["phase"] for row in events]
    need(phases[:min(2, len(phases))] == ["ADMISSION", "COMPONENT_PREPARED"][:len(phases)],
         "EARLY_ADMISSION")
    if len(events) <= 2:
        return True, []
    failures = [i for i, phase in enumerate(phases) if phase.startswith("COMPONENT_FAILURE_CAUSE:")]
    cut = failures[0] if failures else len(events)
    need(len(failures) <= 1, "EARLY_FAILURE_COUNT")
    forward = events[2:cut]

    def validate(rows: list[dict[str, Any]], new: bool) -> bool:
        prefix = "DEPLOY_" if new else "ROLLBACK_"
        starts = [i for i, row in enumerate(rows) if row["phase"] == prefix + "START_INTENT"]
        need(len(starts) <= 1, "EARLY_START_COUNT")
        window = rows[:starts[0]+1] if starts else rows
        _, expected = _gateway_window(window, new=new, hashes=hashes)
        if starts:
            need(len(window) == len(expected) + 1
                 and not any(row["phase"] in _GATEWAY_EARLY_PHASES for row in rows[len(window):]),
                 "EARLY_START_WINDOW")
        return bool(starts)

    started = validate(forward, True)
    if not failures:
        return None if started else (True, forward)
    if len(events) <= cut + 2:
        return None  # no recorded rollback authorization
    need(phases[cut+1] == "COMPONENT_FAILURE_RECONCILED", "EARLY_ROLLBACK_RECONCILIATION")
    rollback = events[cut+2:]
    rollback_started = validate(rollback, False)
    snapshot = rollback[0]["stop_snapshot"]
    # Snapshot for a stopped rollback may be a partially switched forward set.
    if snapshot["kind"] == "STOPPED":
        need(not started and any(row["phase"] == _GATEWAY_STOP_VERIFIED for row in forward),
             "EARLY_ROLLBACK_STOP_HISTORY")
        _gateway_member_state(forward, initial=hashes["prior"], target=hashes["candidate"],
                              actual=snapshot["members"])
    else:
        need(started and snapshot["members"] == hashes["candidate"], "EARLY_ROLLBACK_RUN_HISTORY")
    return None if rollback_started else (False, rollback)


def _gateway_continue_early(
    *, rows: list[dict[str, Any]], new: bool, hashes: dict[str, dict[str, str]],
    selected: dict[str, bytes], read: Callable[[], dict[str, bytes]],
    guard: Callable[[], None], running: Callable[[], dict[str, Any]],
    stopped: Callable[[], None], stop: Callable[[], None],
    write: Callable[[str], None], reload_needed: Callable[[], bool],
    reload: Callable[[], None], manager: Callable[[], None], start: Callable[[], None],
    record: Callable[..., None],
) -> None:
    snapshot, _ = _gateway_window(rows, new=new, hashes=hashes)
    phases = [row["phase"] for row in rows]
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    need(prefix + "START_INTENT" not in phases, "EARLY_START_ALREADY_ISSUED")
    guard()
    _gateway_member_state(rows, initial=snapshot["members"],
                          target=hashes["candidate" if new else "prior"],
                          actual={m: dep.digest(v) for m, v in read().items()})
    if snapshot["kind"] == "RUNNING" and _GATEWAY_STOP_COMMAND not in phases:
        need(running() == snapshot["process"], "EARLY_PROCESS_DRIFT")
        record(_GATEWAY_STOP_COMMAND)
        stop()
    # Recorded STOP is reconciled by readback, not by repeating it.
    stopped()
    if _GATEWAY_STOP_VERIFIED not in phases:
        record(_GATEWAY_STOP_VERIFIED)
    if prefix + "BINDING_INTENT" not in phases:
        record(prefix + "BINDING_INTENT")
    _gateway_continue_members(rows, new=new, initial=snapshot["members"],
                              selected=selected, read=read, stopped=stopped,
                              write=write, record=record)
    if prefix + "RELOAD_INTENT" not in phases:
        record(prefix + "RELOAD_INTENT")
    stopped()
    if reload_needed():
        reload()
    stopped()
    manager()
    record(prefix + "START_INTENT")
    start()


def _resume_gateway_early(
    *, events: list[dict[str, Any]], proof: dict[str, Any], plan: dict[str, Any],
    root: Path, old: Path, dependency: Path, prior_python: str,
    bindings: dict[str, bytes], gid: int, journal: Path, verify_checkpoint: Callable[[], None],
    new: bool, rows: list[dict[str, Any]],
) -> None:
    hashes = _gateway_binding_hashes(bindings)
    target = "candidate" if new else "prior"
    selected = {m: bindings[f"{target}.{m}"] for m in _GATEWAY_MEMBERS}
    expected_units = set(stage._next_monitor_neighbors(_OWNER))
    need(proof["binding_hashes"] == hashes and proof["migrations"] == "NONE"
         and set(proof["neighbors"]) == expected_units, "EARLY_CHECKPOINT_SCOPE")

    def record(phase: str, **details: Any) -> None:
        host._record(journal, phase, **details)
        events.append({"phase": phase, **details})

    def guard() -> None:
        verify_checkpoint()
        need(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == proof["boot_id"]
             and prearm_state() == proof["prearm"]
             and {u: host._neighbor_unit(u) for u in expected_units} == proof["neighbors"]
             and not any(set(line.split()) & {_UNIT, *_PREARM_INSTANCES}
                         for line in host._ctl("list-jobs", "--no-legend", "--plain").splitlines()),
             "EARLY_SCOPE_DRIFT")
        need(_gateway_manager_policy()[0] == proof["manager_policy"], "EARLY_BOOT_POLICY_DRIFT")

    def running() -> dict[str, Any]:
        guard()
        values = _gateway_read_members(gid)
        _gateway_manager_matches(_gateway_manager_policy()[1], values)
        return loaded(plan, old if new else root, dependency, old_python=prior_python)

    def stopped() -> None:
        guard()
        fields = host._unit(_UNIT)
        need(fields["ActiveState"] == "inactive" and fields["SubState"] == "dead"
             and fields["MainPID"] == "0", "EARLY_STOP_UNKNOWN")

    if not rows:
        guard()
        prior_members = {m: bindings[f"prior.{m}"] for m in _GATEWAY_MEMBERS}
        need(running() == proof["prior_process"] and _gateway_read_members(gid) == prior_members,
             "EARLY_ADMISSION_DRIFT")
        _gateway_manager_matches(_gateway_manager_policy()[1], _gateway_read_members(gid))
        if len(events) == 1:
            record("COMPONENT_PREPARED")
        record("DEPLOY_STOP_INTENT", stop_snapshot={"kind": "RUNNING",
               "process": proof["prior_process"], "members": hashes["prior"]})
        rows = [events[-1]]

    snapshot, _ = _gateway_window(rows, new=new, hashes=hashes)
    if new:
        need(snapshot["process"] == proof["prior_process"], "EARLY_PRIOR_PROCESS")
    elif snapshot["kind"] == "RUNNING":
        need(snapshot["process"]["pid"] != proof["prior_process"]["pid"]
             and snapshot["process"].get("cwd") == str(root), "EARLY_ROLLBACK_PROCESS")

    def check_loaded(unit: str, candidate_mode: bool) -> None:
        need(unit == _UNIT, "EARLY_UNIT_SCOPE")
        try:
            identity = loaded(plan, root if candidate_mode else old, dependency,
                              old_python=prior_python)
        except dep.DependencyClosureBlocked as exc:
            if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                raise
            raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
        except RuntimeError as exc:
            if str(exc) != "COMPONENT_DEPENDENCY_GATEWAY_PROCESS_BINDING":
                raise
            raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
        need(identity["pid"] != proof["prior_process"]["pid"]
             and (snapshot["process"] is None or identity["pid"] != snapshot["process"]["pid"]),
             "EARLY_START_PROCESS")

    io = FullUnitComponentBindings(
        component="GATEWAY", commit=root.name, prior_commit=old.name,
        old=bindings["prior.service"], new=bindings["candidate.service"], previous_running=True,
        preflight=guard, loaded_check=check_loaded, signed_check=None,
        neighbor_check=lambda _: guard(), scope_check=guard, stopped_check=stopped,
        dependency_digest=dependency.name, before_stop_check=guard, sealed_successor=True,
    )

    def stop() -> None:
        need(running() == snapshot["process"], "EARLY_PROCESS_DRIFT")
        io.stop_owned()

    def write(member: str) -> None:
        stopped()
        if member == "service":
            io.switch(to_candidate=new)
        else:
            need(member in ("prearm", "operator", "deploy"), "EARLY_MEMBER")
            other = "prior" if new else "candidate"
            path, group, mode = (
                (_PREARM_UNIT, 0, 0o644) if member == "prearm" else
                (_OLD_OPERATOR, 0, 0o755) if member == "operator" else
                (_MARKER, gid, 0o640)
            )
            replace(path, bindings[f"{other}.{member}"], selected[member], gid=group, mode=mode)

    def manager() -> None:
        guard()
        need(_gateway_read_members(gid) == selected, "EARLY_MEMBERS_FINAL")
        _gateway_manager_matches(_gateway_manager_policy()[1], selected)

    def start() -> None:
        manager()
        io.start_owned(candidate=new)

    io._verify_stop_scope()
    _gateway_continue_early(
        rows=rows, new=new, hashes=hashes, selected=selected,
        read=lambda: _gateway_read_members(gid), guard=guard, running=running,
        stopped=stopped, stop=stop, write=write,
        reload_needed=lambda: any(v["NeedDaemonReload"] == "yes"
                                  for v in _gateway_manager_policy()[1].values()),
        reload=io.reload, manager=manager, start=start, record=record,
    )


def _resume_gateway(
    *, events: list[dict[str, Any]], proof: dict[str, Any], plan: dict[str, Any],
    root: Path, old: Path, dependency: Path, prior_python: str,
    bindings: dict[str, bytes], gid: int, journal: Path,
    verify_checkpoint: Callable[[], None],
) -> str:
    """Resume verification only; no unit replacement, restart or PREARM call."""
    accepted = events[-1]["phase"] == "COMPONENT_RUNTIME_ACCEPTED"
    rolled_back = events[-1]["phase"] == "COMPONENT_ROLLBACK_VERIFIED"
    if accepted or rolled_back:
        new = accepted
    else:
        new = scope_resume_direction(events, supplementary=frozenset({
            "GATEWAY_AUXILIARY_INTENT", "GATEWAY_AUXILIARY_VERIFIED",
            "GATEWAY_DEPENDENCY_STABILITY_PROVEN", *_GATEWAY_EARLY_PHASES,
        }))
    selected, prefix = (root, "candidate") if new else (old, "prior")
    if accepted or (rolled_back and proof.get("gateway_early_protocol") == 1):
        need(events[-1].get("source_commit") == selected.name
             and events[-1].get("dependency_digest") == dependency.name, "SUCCESSOR_RECEIPT")
    expected_units = set(stage._next_monitor_neighbors(_OWNER))
    need(set(proof["neighbors"]) == expected_units, "SUCCESSOR_NEIGHBOR_SCOPE")

    def verify() -> dict[str, Any]:
        verify_checkpoint()
        need(not any(set(line.split()) & {_UNIT, *_PREARM_INSTANCES}
                     for line in host._ctl("list-jobs", "--no-legend", "--plain").splitlines()),
             "RESUME_MANAGER_BUSY")
        need(stage._unit_file(_OWNER.unit_path) == bindings[prefix + ".service"]
             and read_file(_PREARM_UNIT, 0, 0o644) == bindings[prefix + ".prearm"]
             and read_file(_OLD_OPERATOR, 0, 0o755) == bindings[prefix + ".operator"]
             and read_file(_MARKER, gid, 0o640) == bindings[prefix + ".deploy"],
             "RESUME_AUXILIARY_DRIFT")
        if not (accepted or rolled_back):
            need(prearm_state() == proof["prearm"]
                 and {u: host._neighbor_unit(u) for u in expected_units} == proof["neighbors"],
                 "RESUME_NEIGHBOR_DRIFT")
        else:
            prearm_state()
        if proof.get("gateway_early_protocol") == 1:
            policy, manager = _gateway_manager_policy()
            need(policy == proof["manager_policy"], "EARLY_BOOT_POLICY_DRIFT")
            _gateway_manager_matches(manager, _gateway_read_members(gid))
            if not (accepted or rolled_back):
                boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
                need(boot_id == proof["boot_id"], "EARLY_BOOT_DRIFT")
        return loaded(plan, selected, dependency, old_python=prior_python)

    process = verify()
    probe(selected, dependency, _SELF, plan["cohort"], isolated=True, mode="loaded")
    if accepted or rolled_back:
        http_sample()
        return "COMPONENT_ALREADY_ACCEPTED" if accepted else "COMPONENT_GENERATION_ROLLED_BACK"
    need(process["pid"] != proof["prior_process"]["pid"], "RESUME_PROCESS_NOT_SWITCHED")
    if proof.get("gateway_early_protocol") == 1:
        snapshot = next(row["stop_snapshot"] for row in reversed(events)
                        if row["phase"] in ("DEPLOY_STOP_INTENT", "ROLLBACK_STOP_INTENT"))
        need(snapshot["process"] is None or process["pid"] != snapshot["process"]["pid"],
             "RESUME_PROCESS_NOT_SWITCHED")
    start = time.monotonic()
    samples = 0
    while time.monotonic() - start < 30 or samples < 3:
        need(verify() == process and http_sample() == proof["http"], "RESUME_STABILITY")
        samples += 1
        time.sleep(4)
    read_model = probe(selected, dependency, _DB, plan["cohort"],
                       isolated=False, mode="read_model")
    need(verify() == process, "RESUME_FINAL_DRIFT")
    host._record(journal, "GATEWAY_DEPENDENCY_STABILITY_PROVEN", seconds=time.monotonic()-start,
                 samples=samples, process=process, http=proof["http"], read_model=read_model,
                 authenticated_browser="NOT_EXERCISED", financial_prearm="NOT_EXERCISED",
                 historical_receipts="PRESERVED", resumed_without_restart=True)
    host._record(journal, "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_ROLLBACK_VERIFIED",
                 source_commit=selected.name, dependency_digest=dependency.name,
                 neighbors_unchanged=True, resumed_without_restart=True,
                 registry_processes={_UNIT: process})
    return "COMPONENT_RUNTIME_ACCEPTED" if new else "COMPONENT_GENERATION_ROLLED_BACK"



def bind_locked(raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
                request_reviewed_main: str | None = None,
                source_check: Callable[[], None], state_root: Path, backup_root: Path,
                dependency: Path, successor: GatewaySuccessor | None = None,
                preparation: bytes | None = None, prepared_pid: int | None = None,
                compatibility_check: Callable[[str, str, str], None] | None = None) -> str:
    plan = stage.parse_binding_request(raw) if successor is None else successor.plan
    need(plan["component"] == "GATEWAY", "SCOPE")
    gid = grp.getgrnam("cripta").gr_gid
    releases = stage._COMPONENTS / "gateway/releases"
    old, root = releases / plan["prior_commit"], releases / plan["source_commit"]
    key = dep.digest(raw)
    request_main = request_reviewed_main or reviewed_main
    prefix = "dependency-bind-" if successor is None else "successor-activation-"
    journal = state_root / (prefix + key + ".jsonl")
    backup = backup_root / (prefix + key)
    source_check()
    replay = journal.exists()
    prior_dependency = None if successor is None else dependency
    if successor is not None:
        need(preparation is not None and prepared_pid is not None
             and compatibility_check is not None, "SUCCESSOR_ADMISSION_REQUIRED")
        assert compatibility_check is not None
        compatibility_check("GATEWAY", old.name, root.name)
        successor.verify_prior()
        manifest, prior_meta = successor.manifest, successor.prior_meta
        bindings = successor.bindings
        prior, candidate = bindings["prior.service"], bindings["candidate.service"]
        prior_prearm, candidate_prearm = bindings["prior.prearm"], bindings["candidate.prearm"]
        prior_operator = bindings["prior.operator"]
        historical, marker = bindings["prior.deploy"], bindings["candidate.deploy"]
        if replay:
            host._protected(journal)
            need(0 < journal.stat().st_size <= 8 * 1024 * 1024, "RESUME_JOURNAL_BOUNDS")
            journal_raw = journal.read_bytes()
            events = [json.loads(line) for line in journal_raw.splitlines()]
            need(journal_raw.endswith(b"\n") and bool(events)
                 and events[0]["request_sha256"] == key
                 and events[0]["reviewed_main"] == request_main, "RECONCILE_REQUIRED")
            proof = read_file(backup / "manifest.json", 0, 0o600, events[0]["manifest_sha256"])
            proof_row = json.loads(proof)
            need(proof_row["manifest_sha256"] == dep.digest(manifest)
                 and proof_row["request_sha256"] == key
                 and proof_row["source_commit"] == root.name
                 and proof_row["dependency_digest"] == dependency.name, "SUCCESSOR_RECEIPT")
            assert preparation is not None
            saved_bindings = {**bindings, "preparation.json": preparation}

            def verify_checkpoint() -> None:
                source_check()
                assert compatibility_check is not None
                compatibility_check("GATEWAY", old.name, root.name)
                successor.verify_prior()
                host._verify_rollback_checkpoint(backup, proof, saved_bindings)
                need(read_file(root / _MANIFEST, gid, 0o440) == manifest
                     and tree(root, gid) == (unseal(manifest)["tree_sha256"],
                                             unseal(manifest)["tree_entries"]),
                     "RESUME_ARTIFACT_DRIFT")

            if proof_row.get("gateway_early_protocol") == 1:
                need(proof_row["binding_hashes"] == _gateway_binding_hashes(bindings)
                     and proof_row["prior_process"]["pid"] == prepared_pid
                     and proof_row["prior_commit"] == old.name, "EARLY_CHECKPOINT_SCOPE")
                if events[-1]["phase"] not in ("COMPONENT_RUNTIME_ACCEPTED",
                                               "COMPONENT_ROLLBACK_VERIFIED"):
                    route = _gateway_early_route(events, hashes=proof_row["binding_hashes"])
                    if route is not None:
                        new, rows = route
                        _resume_gateway_early(
                            events=events, proof=proof_row, plan=plan, root=root, old=old,
                            dependency=dependency, prior_python=prior_meta["python_sha256"],
                            bindings=bindings, gid=gid, journal=journal,
                            verify_checkpoint=verify_checkpoint, new=new, rows=rows,
                        )
            return _resume_gateway(
                events=events, proof=proof_row, plan=plan, root=root, old=old,
                dependency=dependency, prior_python=prior_meta["python_sha256"],
                bindings=bindings, gid=gid, journal=journal, verify_checkpoint=verify_checkpoint,
            )
    else:
        if replay:
            host._protected(journal)
            events = [json.loads(line) for line in journal.read_bytes().splitlines()]
            need(bool(events) and events[0]["request_sha256"] == key
                 and events[-1]["phase"] == "COMPONENT_RUNTIME_ACCEPTED", "RECONCILE_REQUIRED")
            historical = read_file(backup / "prior.deploy", 0, 0o600, plan["prior_deploy_sha256"])
        else:
            historical = read_file(_MARKER, gid, 0o640, plan["prior_deploy_sha256"])
        manifest, prior_meta = prepare_artifact(plan, old, root, dependency,
                                                historical, git_bytes, reviewed_main)
        prior = (old / _DASH_TEMPLATE).read_bytes().replace(b"@GATEWAY_ROOT@", os.fsencode(old))
        prior_prearm = (old / _PREARM_TEMPLATE).read_bytes().replace(
            b"@GATEWAY_ROOT@", os.fsencode(old))
        need(dep.digest(prior) == plan["prior_unit_sha256"]
             and dep.digest(prior_prearm) == plan["prior_prearm_unit_sha256"]
             and read_file(_OLD_OPERATOR, 0, 0o755, plan["prior_operator_sha256"])
                 == (old / _WRAPPER).read_bytes(), "PRIOR_BINDINGS")
        candidate = gateway_dependency_binding(prior, old.name, root.name, dependency.name)
        candidate_prearm = prearm_binding(prior_prearm, old, root, dependency)
        marker = seal({"schema": "CRIPTA_GATEWAY_DEPENDENCY_DEPLOY_V3",
            "component_commit": root.name, "loaded_path": str(root),
            "manifest_sha256": dep.digest(manifest), "global_cohort": plan["cohort"],
            "operator_sha256": dep._file_digest(root / _WRAPPER),
            "dashboard_unit_sha256": dep.digest(candidate),
            "prearm_unit_sha256": dep.digest(candidate_prearm),
            "dependency_digest": dependency.name, "retained_deploy_sha256": dep.digest(historical)})
        bindings = {
            "prior.service": prior, "candidate.service": candidate,
            "prior.prearm": prior_prearm, "candidate.prearm": candidate_prearm,
            "prior.operator": read_file(_OLD_OPERATOR, 0, 0o755),
            "candidate.operator": (root / _WRAPPER).read_bytes(),
            "prior.deploy": historical, "candidate.deploy": marker,
        }
    prior_python = prior_meta["python_sha256"]
    if replay:
        need(stage._unit_file(_OWNER.unit_path) == candidate
             and read_file(_PREARM_UNIT, 0, 0o644) == candidate_prearm
             and read_file(_OLD_OPERATOR, 0, 0o755) == bindings["candidate.operator"]
             and read_file(_MARKER, gid, 0o640) == marker, "ACCEPTED_BINDINGS")
        loaded(plan, root, dependency, old_python=prior_python)
        probe(root, dependency, _SELF, plan["cohort"], isolated=True, mode="loaded")
        http_sample()
        return "COMPONENT_ALREADY_ACCEPTED"
    need(stage._unit_file(_OWNER.unit_path) == prior
         and read_file(_PREARM_UNIT, 0, 0o644) == prior_prearm
         and read_file(_OLD_OPERATOR, 0, 0o755) == bindings["prior.operator"], "PRIOR_UNIT")
    initial = loaded(plan, old, prior_dependency, old_python=prior_python)
    need(successor is None or initial["pid"] == prepared_pid, "SUCCESSOR_PREPARED_PID_DRIFT")
    prior_imports = probe(old, prior_dependency, _IMPORT, plan["cohort"], isolated=True)
    candidate_imports = probe(root, dependency, _IMPORT, plan["cohort"], isolated=True)
    _verify_import_abi(prior_imports, candidate_imports, source_successor=successor is not None)
    probe(root, dependency, _SELF, plan["cohort"], isolated=True, mode="prepared")
    probe(old, prior_dependency, _DB, plan["cohort"], isolated=False, mode="read_model")
    probe(root, dependency, _DB, plan["cohort"], isolated=False, mode="read_model")
    prior_http = http_sample()
    prearm = prearm_state()
    neighbors = {u: host._neighbor_unit(u) for u in stage._next_monitor_neighbors(_OWNER)}
    backup.mkdir(mode=0o700)
    host._syncdir(backup_root)
    bindings = {"prior.service": prior, "candidate.service": candidate,
                "prior.prearm": prior_prearm, "candidate.prearm": candidate_prearm,
                "prior.operator": read_file(_OLD_OPERATOR, 0, 0o755),
                "candidate.operator": (root / _WRAPPER).read_bytes(),
                "prior.deploy": historical, "candidate.deploy": marker}
    prior_operator = bindings["prior.operator"]
    candidate_operator = bindings["candidate.operator"]
    if successor is not None:
        assert preparation is not None
        bindings["preparation.json"] = preparation
    manager_policy: dict[str, str] = {}
    boot_id = ""
    if successor is not None:
        manager_policy, fields = _gateway_manager_policy()
        _gateway_manager_matches(fields, _gateway_read_members(gid))
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    hashes = _gateway_binding_hashes(bindings)
    proof = dep.canonical({"request_sha256": key, "reviewed_main": request_main,
        "prior_process": initial, "source_commit": root.name, "dependency_digest": dependency.name,
        "manifest_sha256": dep.digest(manifest), "imports": prior_imports,
        "http": prior_http, "prearm": prearm, "neighbors": neighbors, "migrations": "NONE",
        **({"gateway_early_protocol": 1, "binding_hashes": hashes, "boot_id": boot_id,
            "candidate_imports": candidate_imports,
            "prior_commit": old.name, "manager_policy": manager_policy}
           if successor is not None else {})})
    for name, data in {**bindings, "manifest.json": proof}.items():
        host._write(backup / name, data, 0, 0o600)
    host._syncdir(backup)
    host._verify_rollback_checkpoint(backup, proof, bindings)
    host._write(journal, dep.canonical({"phase": "ADMISSION", "request_sha256": key,
        "reviewed_main": request_main, "manifest_sha256": dep.digest(proof)}) + b"\n", 0, 0o600)
    host._syncdir(state_root)

    ledger: list[dict[str, Any]] = [{"phase": "ADMISSION"}]

    def record(phase: str, **details: Any) -> None:
        try:
            host._record(journal, phase, **details)
            ledger.append({"phase": phase, **details})
        except Exception:
            raise _JournalUnavailable("COMPONENT_JOURNAL_UNVERIFIED") from None

    def neighbor_check(previous: object) -> None:
        need({u: host._neighbor_unit(u) for u in neighbors} == previous
             and prearm_state() == prearm, "NEIGHBOR_DRIFT")

    def preflight() -> object:
        source_check()
        host._verify_rollback_checkpoint(backup, proof, bindings)
        if successor is not None:
            assert compatibility_check is not None
            compatibility_check("GATEWAY", old.name, root.name)
            successor.verify_prior()
        need(loaded(plan, old, prior_dependency, old_python=prior_python) == initial,
             "PRIOR_PROCESS_DRIFT")
        need(read_file(_MARKER, gid, 0o640) == historical
             and read_file(_PREARM_UNIT, 0, 0o644) == prior_prearm
             and read_file(_OLD_OPERATOR, 0, 0o755) == prior_operator,
             "PRIOR_AUXILIARY")
        neighbor_check(neighbors)
        return neighbors

    selected = False
    stop_attempted = False
    stop_verified = False
    start_pending = False
    started_identity: dict[str, Any] | None = None
    stop_snapshot: dict[str, Any] | None = None

    def guard() -> None:
        source_check()
        host._verify_rollback_checkpoint(backup, proof, bindings)
        if successor is not None:
            assert compatibility_check is not None
            compatibility_check("GATEWAY", old.name, root.name)
            successor.verify_prior()
            need(read_file(root / _MANIFEST, gid, 0o440) == manifest
                 and tree(root, gid) == (unseal(manifest)["tree_sha256"],
                                         unseal(manifest)["tree_entries"]), "EARLY_ARTIFACT_DRIFT")
            jobs = host._ctl("list-jobs", "--no-legend", "--plain").splitlines()
            need(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == boot_id
                 and _gateway_manager_policy()[0] == manager_policy
                 and not any(set(line.split()) & {_UNIT, *_PREARM_INSTANCES} for line in jobs),
                 "EARLY_SCOPE_DRIFT")
        neighbor_check(neighbors)

    def member_hashes() -> dict[str, str]:
        return {m: dep.digest(v) for m, v in _gateway_read_members(gid).items()}

    def check_loaded(unit: str, candidate_mode: bool) -> None:
        nonlocal selected
        need(unit == _UNIT, "UNIT_SCOPE")
        loaded(plan, root if candidate_mode else old,
               dependency if candidate_mode else prior_dependency, old_python=prior_python)
        selected = candidate_mode

    def stopped() -> None:
        need(prearm_state() == prearm, "PREARM_ACTIVE")
        if successor is not None:
            guard()
            fields = host._unit(_UNIT)
            need(fields["ActiveState"] == "inactive" and fields["SubState"] == "dead"
                 and fields["MainPID"] == "0", "EARLY_STOP_UNKNOWN")

    def before_stop() -> None:
        nonlocal stop_attempted
        neighbor_check(neighbors)
        stop_attempted = True

    def scope_check() -> None:
        neighbor_check(neighbors)
        need(read_file(_PREARM_UNIT, 0, 0o644) == (
                candidate_prearm if selected else prior_prearm)
             and read_file(_OLD_OPERATOR, 0, 0o755) == (
                 candidate_operator if selected else prior_operator)
             and read_file(_MARKER, gid, 0o640) == (marker if selected else historical),
             "AUXILIARY_SCOPE")
        deadline = time.monotonic() + 15
        while True:
            try:
                need(http_sample() == prior_http, "HTTP_PARITY")
                break
            except (OSError, http.client.HTTPException):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)
        if selected or successor is not None:
            probe(root if selected else old, dependency, _SELF, plan["cohort"],
                  isolated=True, mode="loaded")

    class GatewayDependencyBindings(FullUnitComponentBindings):
        def _await_started(self, unit, check):
            def same_pid():
                try:
                    check()
                except dep.DependencyClosureBlocked as exc:
                    if str(exc) not in ("COMPONENT_DEPENDENCY_LOADER",
                                        "COMPONENT_DEPENDENCY_LOADED_IDENTITY"):
                        raise
                    raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
                except RuntimeError as exc:
                    if str(exc) != "COMPONENT_DEPENDENCY_GATEWAY_PROCESS_BINDING":
                        raise
                    raise RuntimeError("COMPONENT_HOST_PROCESS_ENTRYPOINT") from exc
            super()._await_started(unit, same_pid)

        def stop_owned(self) -> None:
            nonlocal stop_verified
            if successor is None:
                super().stop_owned()
                return
            guard()
            assert stop_snapshot is not None
            need(member_hashes() == stop_snapshot["members"], "EARLY_SNAPSHOT_MEMBERS")
            if stop_snapshot["kind"] == "RUNNING":
                _gateway_manager_matches(_gateway_manager_policy()[1], _gateway_read_members(gid))
                current = loaded(plan, root if stop_snapshot["process"] != initial else old,
                                 dependency, old_python=prior_python)
                need(current == stop_snapshot["process"], "EARLY_PROCESS_DRIFT")
                record(_GATEWAY_STOP_COMMAND)
                super().stop_owned()
            self.prove_stopped()
            record(_GATEWAY_STOP_VERIFIED)
            stop_verified = True

        def start_owned(self, *, candidate: bool) -> None:
            nonlocal start_pending, started_identity
            if successor is not None:
                guard()
                target = "candidate" if candidate else "prior"
                members = {m: bindings[f"{target}.{m}"] for m in _GATEWAY_MEMBERS}
                need(_gateway_read_members(gid) == members, "EARLY_MEMBERS_FINAL")
                _gateway_manager_matches(_gateway_manager_policy()[1], members)
            start_pending = True
            super().start_owned(candidate=candidate)
            if successor is not None:
                started_identity = loaded(plan, root if candidate else old,
                                          dependency, old_python=prior_python)
            start_pending = False

        def reconcile(self) -> bool:
            if successor is not None and (start_pending or not stop_verified):
                return False
            if not stop_attempted:
                need(loaded(plan, old, prior_dependency, old_python=prior_python) == initial,
                     "PRESTOP_PROCESS_DRIFT")
                neighbor_check(neighbors)
                record("GATEWAY_PRESTOP_ABORT_PRIOR_UNCHANGED")
                return False
            need(read_file(_PREARM_UNIT, 0, 0o644) in (prior_prearm, candidate_prearm)
                 and read_file(_MARKER, gid, 0o640) in (historical, marker)
                 and prearm_state() == prearm, "AUXILIARY_RECONCILE")
            return super().reconcile()

        def switch(self, *, to_candidate: bool) -> None:
            if successor is not None:
                assert stop_snapshot is not None
                side = "candidate" if to_candidate else "prior"
                other = "prior" if to_candidate else "candidate"
                members = {m: bindings[f"{side}.{m}"] for m in _GATEWAY_MEMBERS}

                def write(member: str) -> None:
                    if member == "service":
                        super(GatewayDependencyBindings, self).switch(to_candidate=to_candidate)
                    else:
                        path, group, mode = (
                            (_PREARM_UNIT, 0, 0o644) if member == "prearm" else
                            (_OLD_OPERATOR, 0, 0o755) if member == "operator" else
                            (_MARKER, gid, 0o640)
                        )
                        replace(path, bindings[f"{other}.{member}"],
                                members[member], gid=group, mode=mode)

                _gateway_continue_members(
                    [], new=to_candidate, initial=stop_snapshot["members"], selected=members,
                    read=lambda: _gateway_read_members(gid), stopped=self.prove_stopped,
                    write=write, record=record,
                )
                return
            super().switch(to_candidate=to_candidate)
            stopped()
            for name, path, before, after, group, mode in (
                ("PREARM", _PREARM_UNIT, prior_prearm, candidate_prearm, 0, 0o644),
                ("OPERATOR", _OLD_OPERATOR, prior_operator, candidate_operator, 0, 0o755),
                ("DEPLOY", _MARKER, historical, marker, gid, 0o640),
            ):
                record("GATEWAY_AUXILIARY_INTENT", member=name, candidate=to_candidate)
                replace(path, before if to_candidate else after,
                        after if to_candidate else before, gid=group, mode=mode)
                record("GATEWAY_AUXILIARY_VERIFIED", member=name, candidate=to_candidate)

    actuator = GatewayDependencyBindings(
        component="GATEWAY", commit=root.name, prior_commit=old.name,
        old=prior, new=candidate, previous_running=True, preflight=preflight,
        loaded_check=check_loaded, signed_check=None, neighbor_check=neighbor_check,
        scope_check=scope_check, stopped_check=stopped, dependency_digest=dependency.name,
        before_stop_check=before_stop, sealed_successor=successor is not None,
    )

    def accept() -> None:
        process = loaded(plan, root, dependency, old_python=prior_python)
        start = time.monotonic()
        samples = 0
        while time.monotonic() - start < 30 or samples < 3:
            actuator.verify(candidate=True)
            neighbor_check(neighbors)
            need(loaded(plan, root, dependency, old_python=prior_python) == process,
                 "STABILITY_PROCESS")
            need(http_sample() == prior_http, "HTTP_PARITY")
            samples += 1
            time.sleep(4)
        scope_check()
        read_model = probe(root, dependency, _DB, plan["cohort"], isolated=False, mode="read_model")
        record("GATEWAY_DEPENDENCY_STABILITY_PROVEN", seconds=time.monotonic()-start,
               samples=samples, process=process, http=prior_http, read_model=read_model,
               authenticated_browser="NOT_EXERCISED", financial_prearm="NOT_EXERCISED",
               historical_receipts="PRESERVED")

    def phase_record(phase: str) -> None:
        nonlocal stop_snapshot, stop_verified
        if successor is not None and phase in ("DEPLOY_STOP_INTENT", "ROLLBACK_STOP_INTENT"):
            guard()
            members = member_hashes()
            fields = host._unit(_UNIT)
            if phase == "DEPLOY_STOP_INTENT":
                need(loaded(plan, old, dependency, old_python=prior_python) == initial
                     and members == hashes["prior"], "EARLY_ADMISSION_DRIFT")
                stop_snapshot = {"kind": "RUNNING", "process": initial, "members": members}
            elif fields["ActiveState"] == "active":
                current = loaded(plan, root, dependency, old_python=prior_python)
                need(started_identity is not None and members == hashes["candidate"]
                     and current == started_identity, "EARLY_ROLLBACK_PROCESS")
                stop_snapshot = {"kind": "RUNNING", "process": started_identity, "members": members}
            else:
                need(stop_verified and not start_pending and started_identity is None,
                     "EARLY_ROLLBACK_STOP_UNKNOWN")
                stopped()
                _gateway_member_state(ledger, initial=hashes["prior"], target=hashes["candidate"],
                                      actual=members)
                stop_snapshot = {"kind": "STOPPED", "process": None, "members": members}
            record(phase, stop_snapshot=stop_snapshot)
            stop_verified = False
            return
        terminal = phase in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ROLLBACK_VERIFIED")
        new = phase == "COMPONENT_RUNTIME_ACCEPTED"
        fields: dict[str, Any] = {}
        if new or (terminal and successor is not None):
            selected = root if new else old
            fields = {"source_commit": selected.name, "dependency_digest": dependency.name}
            if successor is not None:
                fields.update(neighbors_unchanged=True, registry_processes={
                    _UNIT: loaded(plan, selected, dependency, old_python=prior_python),
                })
        record(phase, **fields)

    return transition_component(actuator, record=phase_record,
                                accept=accept, exercise_rollback=False, scope_only=True)

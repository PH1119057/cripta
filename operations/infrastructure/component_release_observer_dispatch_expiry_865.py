"""#865 dispatch-pin expiry recovery: one immutable Observer replacement, no ARM.

Preserve existing dual causal checkpoints and the previously failed component
as exact inactive rollback. No other service is a cutover target.
"""
from __future__ import annotations

import errno
import grp
import hashlib
import importlib
import io
import json
import os
import re
import select
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
PAYLOAD = "bcfeb2860e88deb38e0fa113ef136901459b8f4a"
PREVIOUS = "f77943c3695f4d297d11c2053f4a720ffad33522"
PREVIOUS_MANIFEST_SHA = "a6799127cc3fc7200a5703a1b78ce06646c58998155192482a7064578b64be7f"
PREVIOUS_LAST_PUBLICATION = 1021228
PRODUCER = "b41a00ebd84d1b9d46a8d35e8766c90600192992"
SOURCE_SESSION = "61ec467bc258440a85b7e71ade05155f"
SOURCE_PID = 760
_EXEC_WAIT_SECONDS = 10.0
_EXEC_POLL_SECONDS = 0.075
LEGACY = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
OLD_UNIT_SHA = "9b6d124d91d01e788cb021d8a9e152d00619e632ae50d1ae9f2b810c75b056a3"
_OWNER = Path("/srv/cripta/components/entry_observer")
_ROOT = _OWNER / "releases" / PAYLOAD
_CONTROL = _OWNER / ".owner-controller-865-dispatch-expiry-v2"
_PREVIOUS_ROOT = _OWNER / "releases" / PREVIOUS
_REGISTRATION_ROOT = _OWNER / "registration" / PREVIOUS
_FILE = "component_release_observer_dispatch_expiry_865.py"
_REPO_FILE = "operations/infrastructure/" + _FILE
_SEAL = "SOURCE_MANIFEST.json"
_MANIFEST = "COMPONENT_MANIFEST.json"
_UNIT = "cripta-universal-entry-observer.service"
_UNIT_PATH = Path("/etc/systemd/system") / _UNIT
_ENTRY = "operations/monitoring/universal_entry_shadow.py"
_LOCK = "operations/infrastructure/observer_component_requirements.lock"
_UNIT_SOURCE = "operations/systemd/" + _UNIT
_DEPENDENCY = Path("/srv/cripta/components/exit/releases/e5339f15cce5f24ab0dc7ee8fdfac3afec8c5869")
_DEP_FINGERPRINT = "a669bcdde8ec24410e4efe98d65b0405a221203ff46215503f8051909cde31e3"
_DEP_LOCK_SHA = "eb9a7aea12c9be5836b32c2c18570adf395f0512d3c3f1bff10a1853d3ef6c15"
_HELPERS = Path("/srv/cripta/components/market_source/.owner-controller-865-v2")
_EXIT_HELPERS = Path("/srv/cripta/components/exit/releases/.owner-controller-849-v3")
_ROLLBACK = _OWNER / "rollback" / ("old-unit-" + OLD_UNIT_SHA + ".service")
_JOURNAL = _OWNER / "journal" / (PAYLOAD + ".jsonl")
_LOADED = _OWNER / "journal" / (PAYLOAD + ".loaded.json")
_STATUS = Path("/var/lib/cripta/universal_entry_observer/status.json")
_GLOBAL = Path("/var/lib/cripta/release/INSTALLED_COMMIT")
_GLOBAL_ENV = Path("/etc/cripta/release.env")
_OLD_ENV = Path("/etc/cripta/universal_entry_observer.env")
_LEGACY_ROOT = Path("/srv/cripta/runtime/releases") / LEGACY
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_SYMBOLS = {"APTUSDT","ARBUSDT","DOTUSDT","INJUSDT","LTCUSDT"}
_STRATEGIES = {"p90l90_legacy_main_ltc_inj","p90l90_legacy_sub_dot_arb_apt"}
_REQUIRED = (
    _ENTRY,
    "operations/monitoring/observer_preparation.py",
    "operations/monitoring/p90l90_real_live_source_ports.py",
    "operations/monitoring/r03_observer_closed_seed.py",
    "operations/monitoring/p90l90_real_source_bootstrap.py",
    "operations/monitoring/p90l90_real_account_mutation_safety.py",
    "operations/monitoring/p90l90_real_postfill_source_broker.py",
    "operations/monitoring/native_public_trade_observer_delivery.py",
    "operations/monitoring/r06_pg_only_entry.py",
    "operations/monitoring/r06_entry_publication_shadow_probe.py",
    "operations/monitoring/r06_entry_resume.py",
    "operations/monitoring/r06_fresh_entry_boundary.py",
    "operations/monitoring/r06_pinned_seed.py",
    "operations/monitoring/r06_entry_epoch.py",
    "operations/connectivity/p90l90_real_command_epoch_proof.py",
    "operations/monitoring/required_public_feeds.json",
    _LOCK,
)
_ABI = (
    "operations/monitoring/native_public_trade_source.py",
    "src/bybit_workbench/market_data/native_public_trade_journal.py",
    "src/bybit_workbench/market_identity.py",
    "operations/systemd/cripta-native-public-trade-source.service",
)
_HELPER_HASHES = {
    "component_release_market_source_stage.py":
        "eac20964a316d1ee66f2377377e24065145faab2be48d1638d9f5ad5a4dbc660",
    "component_release_market_source_transition.py":
        "43fec5ea0344138719aa1a117da73d155627bba7330ef957bc81ba8f33be3779",
}


def _deny(code: str) -> None:
    raise RuntimeError("ENTRY_OBSERVER_865_" + code)


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _regular(path: Path, uid: int, gid: int, mode: int) -> bytes:
    st = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(st.st_mode)
            or (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (uid, gid, mode)):
        _deny("FILE_IDENTITY_DRIFT")
    return path.read_bytes()


def _directory(path: Path, gid: int, mode: int) -> None:
    st = path.lstat()
    if (path.resolve() != path or not stat.S_ISDIR(st.st_mode)
            or (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (0, gid, mode)):
        _deny("DIRECTORY_IDENTITY_DRIFT")


# Keep the exact previously reviewed independent component differences.
# The Observer payload retains its registered source ABI. Gateway files
# must match the independently deployed #924 source, not arbitrary main.
_GATEWAY_SOURCE = "a0a9eca0b68fd62c63fe2fae72674cd5052cab1a"
_GATEWAY_PATHS = {
    "src/bybit_workbench/component_identity_planner.py",
    "src/bybit_workbench/gateway_compatibility_865.json",
    "src/bybit_workbench/gateway_component_manifest.py",
    "src/bybit_workbench/gateway_delta_865.py",
    "src/bybit_workbench/gateway_live_components.py",
    "src/bybit_workbench/gateway_release_probe.py",
    "src/bybit_workbench/p90l90_real_prearm_evidence.py",
    "src/bybit_workbench/source_live_identity.py",
}
_GATEWAY_ROOT = Path("/srv/cripta/components/gateway/releases") / _GATEWAY_SOURCE
_GATEWAY_MANIFEST_SHA = "0f85263a13c8bc883b0b2b13ba482e51b1f0d068d587c6cb19152dc453c979e4"
_R06_POLICY_SOURCE = "8928e599d8b778ea8223e1119bda27b828017b01"
_R06_POLICY_PATHS = {
    "src/bybit_workbench/universal_entry/r06_financial_promotion.py",
    "src/bybit_workbench/universal_entry/p90l90_real_source_compatibility.py",
}


def verify_payload_delta(stage: Any, head: str) -> None:
    changed = set(stage._git_read(
        "diff", "--name-only", PAYLOAD, head, "--", "src", *_REQUIRED, _UNIT_SOURCE
    ).decode().splitlines())
    if changed != _R06_POLICY_PATHS | _GATEWAY_PATHS:
        _deny("UNREVIEWED_OBSERVER_CLOSURE_DELTA")
    for path in sorted(_R06_POLICY_PATHS):
        if (stage._git_read("show", head+":"+path)
                != stage._git_read("show", _R06_POLICY_SOURCE+":"+path)
                or stage._git_read("show", PAYLOAD+":"+path)
                != stage._git_read("show", PREVIOUS+":"+path)):
            _deny("R06_POLICY_INDEPENDENT_BYTE_DRIFT")
    for path in sorted(_GATEWAY_PATHS):
        # ls-tree preserves mode, blob identity and exact absence of paths
        # which did not exist in the earlier Observer payload.
        current = stage._git_read("ls-tree", head, "--", path)
        reviewed = stage._git_read("ls-tree", _GATEWAY_SOURCE, "--", path)
        retained = stage._git_read("ls-tree", PAYLOAD, "--", path)
        previous = stage._git_read("ls-tree", PREVIOUS, "--", path)
        if not reviewed or current != reviewed or retained != previous:
            _deny("GATEWAY_INDEPENDENT_BYTE_DRIFT")


def verify_gateway_independent_bytes(stage: Any) -> None:
    gid = grp.getgrnam("cripta").gr_gid
    _directory(_GATEWAY_ROOT, gid, 0o550)
    raw = _regular(_GATEWAY_ROOT / "GATEWAY_COMPONENT_MANIFEST.json", 0, gid, 0o440)
    if _hash(raw) != _GATEWAY_MANIFEST_SHA:
        _deny("GATEWAY_INDEPENDENT_MANIFEST_DRIFT")
    manifest = json.loads(raw)
    if (manifest.get("schema") != "CRIPTA_GATEWAY_COMPONENT_V1"
            or manifest.get("source_commit") != _GATEWAY_SOURCE
            or manifest.get("global_cohort") != LEGACY):
        _deny("GATEWAY_INDEPENDENT_MANIFEST_IDENTITY")
    for path in sorted(_GATEWAY_PATHS):
        data = _regular(_GATEWAY_ROOT / path, 0, gid, 0o440)
        if (data != stage._git_read("show", _GATEWAY_SOURCE+":"+path)
                or manifest["source_files"].get(path) != _hash(data)):
            _deny("GATEWAY_INDEPENDENT_INSTALLED_BYTES_DRIFT")


def _context() -> tuple[Any, Any, Any, dict[str, Any]]:
    if sys.platform != "linux" or os.geteuid() != 0:
        _deny("ROOT_LINUX_REQUIRED")
    gid = grp.getgrnam("cripta").gr_gid
    for p in (_OWNER, _OWNER / "releases", _OWNER / "journal", _OWNER / "rollback"):
        _directory(p, gid, 0o750)
    _directory(_CONTROL, gid, 0o550)
    if {p.name for p in _CONTROL.iterdir()} != {_FILE, _SEAL}:
        _deny("CONTROLLER_CLOSURE_DRIFT")
    raw = _regular(_CONTROL / _FILE, 0, gid, 0o440)
    seal = json.loads(_regular(_CONTROL / _SEAL, 0, 0, 0o400))
    if (set(seal) != {"schema", "payload", "reviewed_head", "main",
                      "controller_sha256", "ci_pass", "candidate_receipt",
                      "candidate_receipt_sha256"}
            or seal["schema"] != "ENTRY_OBSERVER_DISPATCH_EXPIRY_CONTROLLER_865_V2"
            or seal["payload"] != PAYLOAD or seal["controller_sha256"] != _hash(raw)
            or any(not _SHA.fullmatch(str(seal[k])) for k in ("reviewed_head","main"))
            or type(seal["ci_pass"]) is not int or seal["ci_pass"] < 9
            or not _SHA256.fullmatch(str(seal["candidate_receipt_sha256"]))
            or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}\.json",
                                str(seal["candidate_receipt"]))):
        _deny("CONTROLLER_SEAL_UNVERIFIED")
    for name, digest in _HELPER_HASHES.items():
        if _hash(_regular(_HELPERS / name, 0, gid, 0o440)) != digest:
            _deny("READ_ONLY_HELPER_BYTES_DRIFT")
    sys.path.insert(0,str(_HELPERS))
    try:
        stage = importlib.import_module("component_release_market_source_stage")
        rail = importlib.import_module("component_release_market_source_transition")
    finally:
        sys.path.pop(0)
    stage.verify_sealed_market_source_controller()
    sys.path.insert(0,str(_EXIT_HELPERS))
    try:
        exit_rail = importlib.import_module("component_release_exit_transition")
        exit_rail._check_sealed_controller_root()
        deps = importlib.import_module("component_release_exit_legacy_prepare")
    finally:
        sys.path.pop(0)
    if (Path(stage.__file__).resolve() != _HELPERS / "component_release_market_source_stage.py"
            or Path(rail.__file__).resolve() != _HELPERS / "component_release_market_source_transition.py"
            or Path(deps.__file__).resolve() != _EXIT_HELPERS / "component_release_exit_legacy_prepare.py"):
        _deny("HELPER_IMPORT_DRIFT")
    head = stage._git_read("rev-parse","HEAD").decode("ascii").strip()
    if head != seal["main"] or stage._git_read("status","--porcelain=v1").strip():
        _deny("EXACT_CLEAN_MAIN_REQUIRED")
    for commit in (PREVIOUS,PAYLOAD,seal["reviewed_head"]):
        stage._git_read("merge-base","--is-ancestor",commit,head)
    if (stage._git_read("show",head+":"+_REPO_FILE) != raw
            or stage._git_read("show",seal["reviewed_head"]+":"+_REPO_FILE) != raw):
        _deny("REVIEWED_CONTROLLER_OR_CLOSURE_DRIFT")
    verify_payload_delta(stage, head)
    verify_gateway_independent_bytes(stage)
    receipt_path = (Path("/data/cripta/research/testenvs/p90_causal_candidate_865/runs")
                    / seal["candidate_receipt"])
    rr = receipt_path.read_bytes()
    receipt = json.loads(rr)
    if (receipt_path.resolve() != receipt_path or receipt_path.stat().st_uid != 107
            or _hash(rr) != seal["candidate_receipt_sha256"]
            or receipt.get("expected_commit") != PAYLOAD or receipt.get("state") != "PASS"
            or receipt.get("mode") != "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL"
            or any(receipt.get(k) is not False for k in ("prod_db_changed",
                "prod_services_changed","prod_symlink_changed","exchange_mutation"))):
        _deny("OFFLINE_CANDIDATE_RECEIPT_UNVERIFIED")
    return stage,rail,deps,seal


def build_unit(old: bytes, *, root: Path = _ROOT) -> bytes:
    if _hash(old) != OLD_UNIT_SHA or root != _ROOT:
        _deny("UNIT_TEMPLATE_DRIFT")
    text = old.decode("utf-8")
    previous = str(_PREVIOUS_ROOT)
    edits = {
        "Environment=CRIPTA_RELEASE_COMMIT="+PREVIOUS:
            "Environment=CRIPTA_RELEASE_COMMIT="+PAYLOAD,
        "Environment=CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT="+previous:
            "Environment=CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT="+str(root),
        "Environment=CRIPTA_U5_SOURCE_ROOT="+previous:
            "Environment=CRIPTA_U5_SOURCE_ROOT="+str(root),
        "Environment=PYTHONPATH="+previous+"/src:"+previous:
            "Environment=PYTHONPATH="+str(root/"src")+":"+str(root),
        "WorkingDirectory="+previous: "WorkingDirectory="+str(root),
        "ExecStart="+previous+"/.venv/bin/python -B "+previous+"/"+_ENTRY:
            "ExecStart="+str(root/".venv/bin/python")+" -B "+str(root/_ENTRY),
        "ReadOnlyPaths="+previous+" /srv/cripta/source_checkout":
            "ReadOnlyPaths="+str(root)+" /srv/cripta/source_checkout",
    }
    for before,after in edits.items():
        if text.splitlines().count(before) != 1:
            _deny("UNIT_SCOPE_DRIFT")
        text = text.replace(before,after,1)
    if PREVIOUS in text or "runtime/current" in text or "EnvironmentFile=" in text:
        _deny("GLOBAL_OR_PREVIOUS_RUNTIME_DEPENDENCY")
    return text.encode("utf-8")


def _inventory(stage: Any, commit: str = PAYLOAD) -> dict[str, tuple[str,str]]:
    entries = {}
    for item in stage._git_read("ls-tree","-r","-z",commit,"--","src",
                                *_REQUIRED,_UNIT_SOURCE).split(b"\0"):
        if not item:
            continue
        meta,name = item.split(b"\t",1)
        mode,kind,oid = meta.decode("ascii").split()
        rel = name.decode("utf-8")
        if (mode not in ("100644","100755") or kind != "blob"
                or not _SHA.fullmatch(oid) or rel.startswith("/") or ".." in Path(rel).parts
                or rel in entries or not (rel.startswith("src/") or rel in (*_REQUIRED,_UNIT_SOURCE))):
            _deny("SOURCE_INVENTORY_INVALID")
        entries[rel] = (mode,oid)
    if not set((*_REQUIRED,_UNIT_SOURCE)) <= set(entries) or not any(
        p.startswith("src/") for p in entries
    ):
        _deny("SOURCE_CLOSURE_MISSING")
    return entries


def _git_blob(data: bytes) -> str:
    return hashlib.sha1(b"blob "+str(len(data)).encode("ascii")+b"\0"+data).hexdigest()


def _source_blobs(stage: Any, inventory: dict[str,tuple[str,str]],
                  commit: str = PAYLOAD) -> dict[str,bytes]:
    data = stage._git_read("archive","--format=tar",commit,"--","src",*_REQUIRED,_UNIT_SOURCE)
    if len(data)>64*1024*1024:
        _deny("ARCHIVE_BOUNDS")
    blobs = {}
    with tarfile.open(fileobj=io.BytesIO(data),mode="r:") as archive:
        for member in archive:
            if member.isdir():
                continue
            if (not member.isfile() or member.name not in inventory
                    or member.name in blobs or member.size>16*1024*1024):
                _deny("ARCHIVE_MEMBER_INVALID")
            f=archive.extractfile(member)
            if f is None:
                _deny("ARCHIVE_MEMBER_MISSING")
            raw=f.read()
            if _git_blob(raw)!=inventory[member.name][1]:
                _deny("ARCHIVE_GIT_BYTES_DRIFT")
            blobs[member.name]=raw
    if set(blobs)!=set(inventory):
        _deny("ARCHIVE_CLOSURE_MISSING")
    return blobs


def _locked_rows(raw: bytes) -> list[str]:
    return [s.strip() for s in raw.decode("ascii").splitlines()
            if s.strip() and not s.startswith("#")]


def _dependency(deps: Any, raw: bytes, root: Path) -> None:
    old=(_DEPENDENCY/"operations/infrastructure/exit_component_requirements.lock").read_bytes()
    if (_hash(old)!=_DEP_LOCK_SHA or _locked_rows(old)!=_locked_rows(raw)
            or deps._fingerprint_venv(root)["fingerprint"]!=_DEP_FINGERPRINT):
        _deny("DEPENDENCY_ATTESTATION_DRIFT")


def _secure_tree(root: Path, gid: int) -> None:
    for p in root.rglob("*"):
        st=p.lstat()
        if (st.st_uid!=0 or st.st_gid!=gid
                or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)
                        or (stat.S_ISLNK(st.st_mode) and ".venv" in p.relative_to(root).parts))
                or (not stat.S_ISLNK(st.st_mode) and st.st_mode&0o022)):
            _deny("ARTIFACT_WRITABLE_OR_WRONG_OWNER")


def _previous(stage: Any, deps: Any, old: bytes) -> dict[str,bytes]:
    gid=grp.getgrnam("cripta").gr_gid
    _directory(_PREVIOUS_ROOT,gid,0o550)
    _secure_tree(_PREVIOUS_ROOT,gid)
    raw=_regular(_PREVIOUS_ROOT/_MANIFEST,0,gid,0o440)
    if _hash(raw)!=PREVIOUS_MANIFEST_SHA:
        _deny("PREVIOUS_MANIFEST_DRIFT")
    meta=json.loads(raw)
    blobs=_source_blobs(stage,_inventory(stage,PREVIOUS),PREVIOUS)
    if (meta.get("source_commit")!=PREVIOUS or meta.get("producer_commit")!=PRODUCER
            or meta.get("source_sha256")!={p:_hash(b) for p,b in blobs.items()}
            or meta.get("unit_sha256")!=OLD_UNIT_SHA
            or _regular(_PREVIOUS_ROOT/"pinned_observer.service",0,gid,0o440)!=old
            or _regular(_PREVIOUS_ROOT/"COMPONENT_INSTALLED_COMMIT",0,gid,0o440).strip()!=PREVIOUS.encode()
            or _regular(_PREVIOUS_ROOT/"INSTALLED_COMMIT",0,gid,0o440).strip()!=PREVIOUS.encode()
            or any(_regular(_PREVIOUS_ROOT/p,0,gid,0o440)!=b for p,b in blobs.items())):
        _deny("PREVIOUS_COMPONENT_BYTES_DRIFT")
    actual={p.relative_to(_PREVIOUS_ROOT).as_posix() for p in _PREVIOUS_ROOT.rglob("*")
            if (p.is_file() or p.is_symlink()) and ".venv" not in p.relative_to(_PREVIOUS_ROOT).parts}
    if actual!=set(blobs)|{_MANIFEST,"COMPONENT_INSTALLED_COMMIT","INSTALLED_COMMIT",
                           "pinned_observer.service"}:
        _deny("PREVIOUS_COMPONENT_CLOSURE_DRIFT")
    _dependency(deps,blobs[_LOCK],_PREVIOUS_ROOT/".venv")
    return blobs


def _registration_view(blobs: dict[str,bytes], gid: int) -> None:
    # Canonical compatibility registration consumes an exact Git-named
    # immutable src inventory with its own INSTALLED_COMMIT. The previous
    # component is never edited; this view is not a runtime or a global marker.
    parent=_REGISTRATION_ROOT.parent
    if not parent.exists():
        parent.mkdir(mode=0o750)
        os.chown(parent,0,gid)
    _directory(parent,gid,0o750)
    expected={p:b for p,b in blobs.items() if p.startswith("src/")}
    expected["INSTALLED_COMMIT"]=(PREVIOUS+"\n").encode("ascii")
    pending=parent/(".pending-"+PREVIOUS)
    if pending.exists() or pending.is_symlink() or _REGISTRATION_ROOT.is_symlink():
        _deny("REGISTRATION_VIEW_OUTCOME_UNKNOWN")
    if not _REGISTRATION_ROOT.exists():
        pending.mkdir(mode=0o750)
        for rel,raw in expected.items():
            p=pending/rel
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(raw)
        for p in (pending,*pending.rglob("*")):
            os.chown(p,0,gid,follow_symlinks=False)
            os.chmod(p,0o550 if p.is_dir() else 0o440)
        pending.rename(_REGISTRATION_ROOT)
    _directory(_REGISTRATION_ROOT,gid,0o550)
    _secure_tree(_REGISTRATION_ROOT,gid)
    actual={p.relative_to(_REGISTRATION_ROOT).as_posix() for p in _REGISTRATION_ROOT.rglob("*")
            if p.is_file() or p.is_symlink()}
    if actual!=set(expected) or any(
        _regular(_REGISTRATION_ROOT/p,0,gid,0o440)!=b for p,b in expected.items()
    ):
        _deny("REGISTRATION_VIEW_DRIFT")


def _stage(stage: Any, deps: Any, seal: dict[str,Any], old: bytes) -> dict[str,Any]:
    gid=grp.getgrnam("cripta").gr_gid
    previous=_previous(stage,deps,old)
    _registration_view(previous,gid)
    expected=_inventory(stage)
    blobs=_source_blobs(stage,expected)
    for path in _ABI:
        if stage._git_read("show",PRODUCER+":"+path)!=stage._git_read("show",PAYLOAD+":"+path):
            _deny("PRODUCER_ABI_DRIFT")
    if blobs[_UNIT_SOURCE]!=previous[_UNIT_SOURCE]:
        _deny("SOURCE_UNIT_BYTES_DRIFT")
    delta={p for p in set(previous)|set(blobs) if previous.get(p)!=blobs.get(p)}
    if delta!={"operations/monitoring/r06_pg_only_entry.py"}:
        _deny("OBSERVER_EXECUTABLE_SCOPE_DRIFT")
    unit=build_unit(old)
    _dependency(deps,blobs[_LOCK],_DEPENDENCY/".venv")
    meta={"schema":"ENTRY_OBSERVER_CLOSED_REF_COMPONENT_865_V2","component":"ENTRY_OBSERVER",
          "previous_component_commit":PREVIOUS,"previous_manifest_sha256":PREVIOUS_MANIFEST_SHA,
          "source_commit":PAYLOAD,"producer_commit":PRODUCER,"controller_commit":seal["main"],
          "candidate_receipt_sha256":seal["candidate_receipt_sha256"],
          "source_sha256":{p:_hash(b) for p,b in blobs.items()},
          "dependency_lock_sha256":_hash(blobs[_LOCK]),
          "venv_fingerprint":_DEP_FINGERPRINT,"unit_sha256":_hash(unit),
          "rollback_unit_sha256":OLD_UNIT_SHA,"migrations":"NONE"}
    pending=_ROOT.with_name(".pending-"+PAYLOAD)
    if pending.exists() or pending.is_symlink():
        _deny("PREVIOUS_STAGING_OUTCOME_UNKNOWN")
    if _ROOT.is_symlink():
        _deny("ARTIFACT_ROOT_SYMLINK")
    if not _ROOT.exists():
        pending.mkdir(mode=0o750)
        for rel,raw in blobs.items():
            p=pending/rel
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(raw)
        (pending/"COMPONENT_INSTALLED_COMMIT").write_text(PAYLOAD+"\n",encoding="ascii")
        (pending/"INSTALLED_COMMIT").write_text(PAYLOAD+"\n",encoding="ascii")
        (pending/"pinned_observer.service").write_bytes(unit)
        (pending/_MANIFEST).write_text(json.dumps(meta,sort_keys=True)+"\n")
        shutil.copytree(_DEPENDENCY/".venv",pending/".venv",symlinks=True)
        for p in (pending,*pending.rglob("*")):
            os.chown(p,0,gid,follow_symlinks=False)
            if not p.is_symlink() and ".venv" not in p.relative_to(pending).parts:
                os.chmod(p,0o550 if p.is_dir() else 0o440)
        _dependency(deps,blobs[_LOCK],pending/".venv")
        _secure_tree(pending,gid)
        pending.rename(_ROOT)
        fd=os.open(_ROOT.parent,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
    _directory(_ROOT,gid,0o550)
    _secure_tree(_ROOT,gid)
    actual={p.relative_to(_ROOT).as_posix() for p in _ROOT.rglob("*")
            if (p.is_file() or p.is_symlink()) and ".venv" not in p.relative_to(_ROOT).parts}
    if actual!=set(blobs)|{_MANIFEST,"COMPONENT_INSTALLED_COMMIT","INSTALLED_COMMIT","pinned_observer.service"}:
        _deny("STAGED_CLOSURE_DRIFT")
    if (json.loads((_ROOT/_MANIFEST).read_bytes())!=meta
            or any((_ROOT/p).read_bytes()!=raw for p,raw in blobs.items())
            or (_ROOT/"pinned_observer.service").read_bytes()!=unit
            or (_ROOT/"COMPONENT_INSTALLED_COMMIT").read_text().strip()!=PAYLOAD
            or (_ROOT/"INSTALLED_COMMIT").read_text().strip()!=PAYLOAD):
        _deny("STAGED_BYTES_DRIFT")
    _dependency(deps,blobs[_LOCK],_ROOT/".venv")
    return meta


def _probe(rail: Any, program: str, *, candidate: bool = False) -> dict[str,Any]:
    root=_ROOT if candidate else _LEGACY_ROOT
    try:
        proc=subprocess.run(("/usr/sbin/runuser","-u","cripta","--","/usr/bin/env",
        "PYTHONDONTWRITEBYTECODE=1","PYTHONPATH="+str(root/"src")+":"+str(root),
        str(root/".venv/bin/python"),"-B","-c",program),capture_output=True,
        text=True,timeout=45,env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LANG":"C.UTF-8"})
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ENTRY_OBSERVER_865_READ_ONLY_PROBE_TIMEOUT") from exc
    if proc.returncode:
        # Preserve typed, sanitized code only; no raw database/credentials.
        codes=re.findall(r"(?:R06|P90|NATIVE_SOURCE|ENTRY_PUBLICATION)_[A-Z0-9_]{3,120}",
                         proc.stderr)
        _deny("READ_ONLY_PROBE_FAILED:"+ (codes[-1] if codes else "UNCLASSIFIED"))
    result=json.loads(proc.stdout)
    if not isinstance(result,dict):
        _deny("PG_PROBE_INVALID")
    return result


_CANDIDATE_PROBE = r'''
import json,sys,importlib
from pathlib import Path
from datetime import datetime,UTC
import psycopg,websocket
from operations.monitoring import universal_entry_shadow,r06_pg_only_entry
from operations.monitoring.r06_fresh_entry_boundary import _require_no_exposure_or_requests
from bybit_workbench.universal_entry.p90l90_scoped_native_source import verify_native_producer_code_compatibility
root=Path(sys.prefix).parent
for module in (psycopg,websocket,universal_entry_shadow,r06_pg_only_entry):
    if not Path(module.__file__).resolve().is_relative_to(root): raise RuntimeError("IMPORT_ROOT_DRIFT")
loaded=(root/"COMPONENT_INSTALLED_COMMIT").read_text().strip()
producer="b41a00ebd84d1b9d46a8d35e8766c90600192992"
assert verify_native_producer_code_compatibility(source_checkout=Path("/srv/cripta/source_checkout"),
    claimed_producer_commit=producer,loaded_consumer_commit=loaded)==frozenset((producer,))
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
        autocommit=True,options="-c default_transaction_read_only=on -c statement_timeout=20000") as c:
    _require_no_exposure_or_requests(c)
    bundles=r06_pg_only_entry._bundles(c)
    pin,history,accepted=r06_pg_only_entry._one_pin(c,at=datetime.now(UTC),loaded=loaded)
    assert len(bundles)==2 and len(history)==5 and producer in accepted
    print(json.dumps({"source_commit":loaded,"producer":producer,"session":pin.source_session_id,
        "publication":pin.publication_id,"bundles":len(bundles),"symbols":sorted(history),"libpq":psycopg.pq.version()}))
'''
_DB_PROBE = r'''
import json,psycopg
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    options="-c default_transaction_read_only=on -c statement_timeout=7000") as c:
    c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    import hashlib
    rows=c.execute("SELECT strategy_id,source_session_id,producer_release_commit,consumer_release_commit,bootstrap_publication_id,last_publication_id,bootstrap_source_at,checked_at,frame_number,frame_index,last_exec_id,causal_state FROM strategy_entry.p90_scoped_native_consumer_checkpoints WHERE source_session_id=%s ORDER BY strategy_id",("61ec467bc258440a85b7e71ade05155f",)).fetchall()
    counts={}
    for table in ("strategy_entry.execution_requests","strategy_entry.execution_dispatches",
            "strategy_exit.execution_requests","strategy_exit.execution_dispatches",
            "runtime.trade_commands"):
        counts[table]=c.execute("SELECT count(*) FROM "+table).fetchone()[0]
    locks=c.execute("""SELECT count(*) FROM pg_locks WHERE locktype='advisory'
        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND classid=((hashtext('R06_P90_PG_ONLY_ENTRY_DECISION_OWNER')::bigint>>32)&4294967295)::oid
        AND objid=(hashtext('R06_P90_PG_ONLY_ENTRY_DECISION_OWNER')::bigint&4294967295)::oid
        AND objsubid=1 AND mode='ExclusiveLock' AND granted""").fetchone()[0]
    pending=c.execute("SELECT count(*) FROM runtime.trade_commands WHERE state IN ('queued','running')").fetchone()[0]
    bridges=c.execute("""SELECT strategy_id,previous_release,consumer_release_commit,
        frame_number,frame_index,last_exec_id,bootstrap_publication_id,last_publication_id,
        causal_state_sha256,bridged_at
        FROM strategy_entry.p90_r06_checkpoint_release_bridges
        WHERE source_session_id=%s AND consumer_release_commit=%s ORDER BY strategy_id""",
        ("61ec467bc258440a85b7e71ade05155f","bcfeb2860e88deb38e0fa113ef136901459b8f4a")).fetchall()
    scopes={"p90l90_legacy_main_ltc_inj":("LTCUSDT","INJUSDT"),
            "p90l90_legacy_sub_dot_arb_apt":("DOTUSDT","ARBUSDT","APTUSDT")}
    boundaries={"5":[],"15":[]}
    for r in rows:
        p=c.execute("""SELECT closed_instrument_refs,closed_instrument_coverage
            FROM analytics.market_publications WHERE publication_id=%s
            AND source_session_id=%s AND producer_release_commit=%s""",
            (r[5],r[1],r[2])).fetchone()
        if p is None: raise RuntimeError("R06_CHECKPOINT_PUBLICATION_UNAVAILABLE")
        for sym in scopes[r[0]]:
            inst="inst-bybit-linear-"+sym.lower()
            for tf in boundaries:
                ref=p[0][inst][tf]; q=p[1][inst][tf]
                if (ref["instrument_id"]!=inst or ref["external_symbol"]!=sym
                        or ref["product_category"]!="LINEAR" or ref["timeframe"]!=tf
                        or ref["market_source_id"]!="ms-bybit-mainnet-public-v1"
                        or q["status"] not in ("LAST_CLOSED_OBSERVED_WINDOW_UNVERIFIED","READY")):
                    raise RuntimeError("R06_CHECKPOINT_CLOSED_REF_UNVERIFIED")
                boundaries[tf].append(ref["closed_at"])
    print(json.dumps({"rows":[list(r[:6])+[r[6].isoformat(),r[7].isoformat(),*r[8:11],
        hashlib.sha256(json.dumps(r[11],sort_keys=True,separators=(",",":")).encode()).hexdigest()]
        for r in rows],"counts":counts,"observer_locks":locks,"pending_commands":pending,
        "bridges":[list(r[:9])+[r[9].isoformat()] for r in bridges],
        "boundaries":{tf:min(v) for tf,v in boundaries.items() if len(v)==5}}))
'''


_REGISTRATION_PROGRAM = r'''
import json
from pathlib import Path
import psycopg
from operations.monitoring.r06_pg_only_entry import _bundles
from operations.monitoring.r06_fresh_entry_boundary import _require_no_exposure_or_requests
from bybit_workbench.universal_entry.p90l90_real_source_compatibility import (
    P90RealSourceCompatibilityUnverified,inspect_real_source_identity,
    register_real_source_compatibility,
)
owner=Path("/srv/cripta/components/entry_observer")
old="f77943c3695f4d297d11c2053f4a720ffad33522"
new="bcfeb2860e88deb38e0fa113ef136901459b8f4a"
targets=((old,owner/"registration"/old),(new,owner/"releases"/new))
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
        options="-c statement_timeout=20000 -c lock_timeout=3000") as c:
    with c.transaction():
        c.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ WRITE")
        _require_no_exposure_or_requests(c)
        for sql in ("SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'",
                    "SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'",
                    "SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled=true",
                    "SELECT count(*) FROM runtime.trade_commands WHERE state IN ('queued','running')"):
            if c.execute(sql).fetchone()!=(0,): raise RuntimeError("R06_REGISTRATION_GATE_DRIFT")
        rows=c.execute("SELECT epoch_id FROM strategy_entry.p90l90_real_source_epochs WHERE status='ACTIVE'").fetchall()
        if len(rows)!=1: raise RuntimeError("R06_REGISTRATION_EPOCH_UNVERIFIED")
        epoch=rows[0][0]
        bundles=_bundles(c)
        for commit,root in targets:
            try:
                identity=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=commit,bundles=bundles)
            except P90RealSourceCompatibilityUnverified as exc:
                if str(exc)!="P90_REAL_SOURCE_COMPATIBILITY_RELEASE_NOT_REGISTERED": raise
                register_real_source_compatibility(c,epoch_id=epoch,loaded_commit=commit,
                    bundles=bundles,current_root=root,
                    origin_git_checkout=Path("/srv/cripta/source_checkout"))
                identity=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=commit,bundles=bundles)
            if commit not in identity.approved_producers: raise RuntimeError("R06_REGISTRATION_NOT_APPROVED")
        identity=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=new,bundles=bundles)
        if old not in identity.approved_producers: raise RuntimeError("R06_REGISTRATION_PREVIOUS_NOT_APPROVED")
print(json.dumps({"state":"OBSERVER_DUAL_RELEASE_COMPATIBILITY_VERIFIED","previous":old,
                  "target":new,"financial_mutation":False}))
'''


def _register() -> dict[str,Any]:
    proc=subprocess.run(("/usr/sbin/runuser","-u","cripta","--","/usr/bin/env",
        "PYTHONDONTWRITEBYTECODE=1","PYTHONPATH="+str(_ROOT/"src")+":"+str(_ROOT),
        str(_ROOT/".venv/bin/python"),"-B","-c",_REGISTRATION_PROGRAM),capture_output=True,
        text=True,timeout=120,env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LANG":"C.UTF-8"})
    if proc.returncode:
        codes=re.findall(r"(?:R06|P90)_[A-Z0-9_]{3,120}",proc.stderr)
        _deny("REGISTRATION_FAILED:"+(codes[-1] if codes else "UNCLASSIFIED"))
    result=json.loads(proc.stdout)
    if result!={"state":"OBSERVER_DUAL_RELEASE_COMPATIBILITY_VERIFIED","previous":PREVIOUS,
                "target":PAYLOAD,"financial_mutation":False}:
        _deny("REGISTRATION_READBACK_UNVERIFIED")
    return result


def _candidate_ready(rail: Any) -> dict[str,Any]:
    deadline=time.monotonic()+30
    while True:
        try:
            return _probe(rail,_CANDIDATE_PROBE,candidate=True)
        except RuntimeError as exc:
            if (str(exc)!="ENTRY_OBSERVER_865_READ_ONLY_PROBE_FAILED:R06_CLOSED_REF_TEMPORARILY_UNAVAILABLE"
                    or time.monotonic()>=deadline):
                raise
            time.sleep(1)


def _source(rail: Any) -> dict[str,Any]:
    state=_probe(rail,rail._SOURCE_PROBE)
    unit=rail._systemd_state("cripta-native-public-trade-source.service")
    if (unit!={"pid":SOURCE_PID,"restarts":0,"active":"active","sub":"running"}
            or state.get("state")!="ACTIVE" or state.get("session")!=SOURCE_SESSION
            or not rail._five_cursors_ready(state,{"session":SOURCE_SESSION},PRODUCER,datetime.now(UTC))
            or any(state.get(k)!=0 for k in ("gate","permissions","arms","account_arms"))):
        _deny("MARKETSOURCE_OR_FINANCIAL_GATES_DRIFT")
    return state


def _neighbors(rail: Any) -> dict[str,Any]:
    return {name:state for name,state in rail._neighbors().items() if name!=_UNIT}


def _signed(rail: Any) -> dict[str,Any]:
    signed=rail._signed_snapshot()
    rail._verify_signed_equal(signed,signed)
    if signed.get("account_position_counts")!={"MAIN":0,"SUB":0}:
        _deny("SIGNED_EXPOSURE_NOT_FLAT")
    return signed


def _global() -> dict[str,str]:
    if _GLOBAL.read_text().strip()!=LEGACY or Path("/srv/cripta/runtime/current").resolve()!=_LEGACY_ROOT:
        _deny("LEGACY_GLOBAL_IDENTITY_DRIFT")
    return {str(p):_hash(p.read_bytes()) for p in (_GLOBAL,_GLOBAL_ENV,_OLD_ENV)}


def _event(phase: str, **data: Any) -> None:
    fd=os.open(_JOURNAL,os.O_WRONLY|os.O_APPEND|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o600:
            _deny("JOURNAL_OWNER_DRIFT")
        os.write(fd,(json.dumps({"phase":phase,"at":datetime.now(UTC).isoformat(),**data},sort_keys=True)+"\n").encode())
        os.fsync(fd)
    finally: os.close(fd)


def _replace_unit(new: bytes) -> None:
    temporary=_UNIT_PATH.with_name(".entry-observer-865-"+PAYLOAD+".tmp")
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
    try:
        os.write(fd,new)
        os.fchown(fd,0,0)
        os.fchmod(fd,0o644)
        os.fsync(fd)
    finally: os.close(fd)
    os.replace(temporary,_UNIT_PATH)
    fd=os.open(_UNIT_PATH.parent,os.O_RDONLY|os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def _process_ticks(pid: int) -> int:
    fields=(Path("/proc")/str(pid)/"stat").read_text().rsplit(")",1)[1].split()
    if fields[0] in {"Z","X","x"}:
        _deny("OBSERVER_PROCESS_EXITED")
    return int(fields[19])


def _startup_unit_state(rail: Any, deadline: float) -> dict[str,Any]:
    remaining=deadline-time.monotonic()
    if remaining<=0:
        _deny("OBSERVER_EXEC_IDENTITY_TIMEOUT")
    try:
        raw=rail._command("/usr/bin/systemctl","show",_UNIT,
            "-p","MainPID","-p","NRestarts","-p","ActiveState","-p","SubState",
            timeout=remaining)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ENTRY_OBSERVER_865_OBSERVER_EXEC_IDENTITY_TIMEOUT") from exc
    fields=dict(line.split("=",1) for line in raw.splitlines() if "=" in line)
    try:
        return {"pid":int(fields["MainPID"]),"restarts":int(fields["NRestarts"]),
                "active":fields["ActiveState"],"sub":fields["SubState"]}
    except (ValueError,KeyError) as exc:
        raise RuntimeError("ENTRY_OBSERVER_865_OBSERVER_SYSTEMD_IDENTITY_INVALID") from exc


def _unit_pid(rail: Any, deadline: float | None = None) -> int:
    state=rail._systemd_state(_UNIT) if deadline is None else _startup_unit_state(rail,deadline)
    if (state["active"]!="active" or state["sub"]!="running"
            or state["restarts"]!=0 or state["pid"]<=0):
        _event("EXEC_IDENTITY_REJECTED",predicate="unit_active_running_zero_restarts",
               pid=state["pid"],restarts=state["restarts"],
               active=state["active"],sub=state["sub"])
        _deny("OBSERVER_PROCESS_NOT_STABLE")
    return int(state["pid"])


def _pidfd(pid: int) -> int | None:
    if not hasattr(os,"pidfd_open"):
        return None
    try:
        return os.pidfd_open(pid,0)
    except OSError as exc:
        if exc.errno in (errno.ENOSYS,errno.EINVAL):
            return None
        raise


def _check_process(rail: Any, pid: int, ticks: int, fd: int | None,
                   deadline: float | None = None) -> None:
    current=_unit_pid(rail,deadline)
    if current!=pid:
        _event("EXEC_IDENTITY_REJECTED",predicate="pid",pid=pid,start_ticks=ticks,observed_pid=current)
        _deny("OBSERVER_PID_CHANGED")
    try:
        if fd is not None:
            poller=select.poll()
            poller.register(fd,select.POLLIN)
            if poller.poll(0):
                _deny("OBSERVER_PROCESS_EXITED")
        observed=_process_ticks(pid)
    except (OSError,RuntimeError) as exc:
        _event("EXEC_IDENTITY_REJECTED",predicate="process_alive",pid=pid,start_ticks=ticks)
        raise RuntimeError("ENTRY_OBSERVER_865_OBSERVER_PROCESS_EXITED") from exc
    if observed!=ticks:
        _event("EXEC_IDENTITY_REJECTED",predicate="start_ticks",pid=pid,start_ticks=ticks,
               observed_start_ticks=observed)
        _deny("OBSERVER_START_TICKS_CHANGED")


def _identity_sample(pid: int, ticks: int, elapsed: float) -> dict[str,Any]:
    proc=Path("/proc")/str(pid)
    expected_argv=[str(_ROOT/".venv/bin/python").encode(),b"-B",str(_ROOT/_ENTRY).encode()]
    expected_env={b"CRIPTA_RELEASE_COMMIT":PAYLOAD.encode(),
                  b"CRIPTA_R06_PG_ONLY":b"ENABLED",
                  b"CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT":str(_ROOT).encode()}
    sample: dict[str,Any]={"pid":pid,"start_ticks":ticks,
                           "elapsed_ms":round(elapsed*1000,3),"cwd":None,"exe":None,
                           "cmdline_sha256":None,"argv_match":False,
                           "argv_elements_present":[False]*3,
                           "expected_environment":{k.decode():False for k in expected_env}}
    try:
        sample["cwd"]=os.readlink(proc/"cwd")
        sample["exe"]=os.readlink(proc/"exe")
        raw=(proc/"cmdline").read_bytes()
        argv=raw.rstrip(b"\0").split(b"\0")
        sample["cmdline_sha256"]=_hash(raw)
        sample["argv_match"]=argv==expected_argv
        sample["argv_elements_present"]=[arg in argv for arg in expected_argv]
        env=(proc/"environ").read_bytes().split(b"\0")
        for key,value in expected_env.items():
            matches=[x for x in env if x.startswith(key+b"=")]
            sample["expected_environment"][key.decode()]=matches==[key+b"="+value]
    except OSError as exc:
        # A transient pre-exec procfs read failure does not authenticate
        # anything; the surrounding PID/start-time checks still fail closed.
        sample["proc_read_errno"]=exc.errno
    sample["verified"]=(sample["cwd"]==str(_ROOT)
        and sample["exe"]==str((_ROOT/".venv/bin/python").resolve())
        and sample["argv_match"] and all(sample["expected_environment"].values())
        and "proc_read_errno" not in sample)
    return sample


def _converge(rail: Any) -> tuple[int,int,int|None]:
    started=time.monotonic()
    deadline=started+_EXEC_WAIT_SECONDS
    sample: dict[str,Any]={"pid":None,"start_ticks":None,"cwd":None,"exe":None,
                           "cmdline_sha256":None,"argv_elements_present":[False]*3,
                           "expected_environment":{}}
    fd=None
    accepted=False
    consecutive=0
    try:
        pid=_unit_pid(rail,deadline)
        sample["pid"]=pid
        ticks=_process_ticks(pid)
        sample["start_ticks"]=ticks
        fd=_pidfd(pid)
        while True:
            _check_process(rail,pid,ticks,fd,deadline)
            sample=_identity_sample(pid,ticks,time.monotonic()-started)
            _check_process(rail,pid,ticks,fd,deadline)
            elapsed=time.monotonic()-started
            sample["elapsed_ms"]=round(elapsed*1000,3)
            if time.monotonic()>=deadline:
                _deny("OBSERVER_EXEC_IDENTITY_TIMEOUT")
            if sample["verified"]:
                consecutive+=1
                if consecutive==2:
                    _event("EXEC_IDENTITY_VERIFIED",**sample,pidfd_held=fd is not None)
                    accepted=True
                    return pid,ticks,fd
            else:
                consecutive=0
                _event("WAITING_FOR_EXEC_IDENTITY",**sample)
            time.sleep(min(_EXEC_POLL_SECONDS,max(0,deadline-time.monotonic())))
    except Exception as exc:
        sample["elapsed_ms"]=round((time.monotonic()-started)*1000,3)
        timed_out=str(exc)=="ENTRY_OBSERVER_865_OBSERVER_EXEC_IDENTITY_TIMEOUT"
        code=str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__
        if not re.fullmatch(r"(?:ENTRY_OBSERVER_865_[A-Z0-9_]+|[A-Za-z]+Error)",code):
            code="UNCLASSIFIED"
        _event("EXEC_IDENTITY_TIMEOUT" if timed_out else "EXEC_HANDSHAKE_FAILED",
               **sample,failure_code=code)
        raise
    finally:
        if not accepted and fd is not None:
            os.close(fd)


def _loaded(rail: Any, identity: tuple[int,int,int|None]) -> int:
    pid,ticks,fd=identity
    _check_process(rail,pid,ticks,fd)
    sample=_identity_sample(pid,ticks,0)
    _check_process(rail,pid,ticks,fd)
    if not sample["verified"]:
        _event("EXEC_IDENTITY_REJECTED",**sample)
        _deny("OBSERVER_LOADED_IDENTITY_DRIFT")
    return pid


def _baseline(db: dict[str,Any]) -> None:
    rows=db["rows"]
    expected = {
        "p90l90_legacy_main_ltc_inj": (283765,5,
            "c75dccbf68c44e9debc0c7f9caa1b496cb0c7788c15463ee728ed497dff55653"),
        "p90l90_legacy_sub_dot_arb_apt": (283767,1,
            "4dcc73146fdfc1fc17f7b6b1c7468c20d017b3e560a18fd5870ec2bbf06c059d"),
    }
    if (len(rows)!=2 or {r[0] for r in rows}!=_STRATEGIES
            or any(r[1:4]!=[SOURCE_SESSION,PRODUCER,PREVIOUS]
                   or r[5]!=PREVIOUS_LAST_PUBLICATION or r[5]<r[4]
                   or (r[8],r[9],r[11])!=expected[r[0]] for r in rows)
            or db["observer_locks"]!=0 or db["pending_commands"]!=0
            or db["bridges"]):
        _deny("PREVIOUS_DUAL_CHECKPOINT_BASELINE_DRIFT")


def _checked_rows(db: dict[str,Any], initial: dict[str,Any], cutover: datetime) -> bool:
    rows=db["rows"]
    if (len(rows)!=2 or {r[0] for r in rows}!=_STRATEGIES or db["observer_locks"]!=1
            or db["counts"]!=initial["counts"] or db["pending_commands"]!=0):
        _deny("DUAL_OWNER_OR_FINANCIAL_DRIFT")
    if rows==initial["rows"] and not db["bridges"]:
        return False
    for r,old in zip(rows,initial["rows"]):
        if (r[0]!=old[0] or r[1:4]!=[SOURCE_SESSION,PRODUCER,PAYLOAD]
                or r[4]!=old[4] or r[6]!=old[6] or r[5]<old[5]
                or tuple(r[8:10])<tuple(old[8:10])):
            _deny("CHECKPOINT_LINEAGE_DRIFT")
    expected=[[old[0],PREVIOUS,PAYLOAD,*old[8:11],old[4],old[5],old[11]]
              for old in initial["rows"]]
    if (len(db["bridges"])!=2 or [r[:9] for r in db["bridges"]]!=expected
            or any(datetime.fromisoformat(r[9])<cutover for r in db["bridges"])):
        _deny("ATOMIC_BRIDGE_EVIDENCE_DRIFT")
    return all(r[5]>old[5] and datetime.fromisoformat(r[7])>=cutover
               for r,old in zip(rows,initial["rows"]))


def _ready_status(status: dict[str,Any]) -> bool:
    if (status.get("source_commit")!=PAYLOAD or status.get("observer_epoch_id")!=SOURCE_SESSION
            or status.get("active_strategies")!=2 or set(status.get("symbols",[]))!=_SYMBOLS
            or status.get("trading_effect")!="NONE"):
        _deny("OBSERVER_STATUS_IDENTITY_DRIFT")
    stamp=datetime.fromisoformat(status["updated_at"])
    if not timedelta(0)<=datetime.now(UTC)-stamp<=timedelta(seconds=20):
        _deny("OBSERVER_STATUS_STALE")
    state=status.get("state")
    if state=="R06_PG_NO_ORDER_SOURCE_ONLY" and status.get("observer_ready") is True:
        return True
    if state=="DEGRADED_WAITING_CLOSED_REF" and status.get("observer_ready") is False:
        sensor=status.get("sensor_status",{})
        evidence=sensor.get("closed_ref_wait",{})
        if (sensor.get("financial_ready") is not False
                or evidence.get("source_session_id")!=SOURCE_SESSION
                or evidence.get("coverage_status") not in ("STALE","MISSING_OR_STALE")
                or evidence.get("predicate") not in ("confirmed_closed_ref_stale","confirmed_closed_ref_missing")
                or not 0<=evidence.get("wait_elapsed_seconds",999)<30
                or not 0<evidence.get("first_publication_id",0)<=evidence.get("publication_id",0)):
            _deny("CLOSED_REF_DEGRADED_EVIDENCE_INVALID")
        return False
    if (state=="R06_PG_NO_ORDER_DEGRADED" and status.get("observer_ready") is False
            and status.get("reason")=="R06_DISPATCH_PIN_EXPIRED"):
        sensor=status.get("sensor_status",{})
        evidence=sensor.get("expired_pin",{})
        if (sensor.get("financial_ready") is not False
                or evidence.get("source_session_id")!=SOURCE_SESSION
                or evidence.get("producer_release_commit")!=PRODUCER
                or type(evidence.get("publication_id")) is not int
                or evidence["publication_id"]<1
                or evidence.get("max_age_seconds")!=5
                or not isinstance(evidence.get("age_seconds"),(float,int))
                or evidence["age_seconds"]<=5):
            _deny("DISPATCH_PIN_DEGRADED_EVIDENCE_INVALID")
        observed=datetime.fromisoformat(evidence["observed_at"])
        pinned=datetime.fromisoformat(evidence["as_of_second"])
        if (observed.utcoffset()!=timedelta(0) or pinned.utcoffset()!=timedelta(0)
                or (observed-pinned).total_seconds()!=evidence["age_seconds"]):
            _deny("DISPATCH_PIN_DEGRADED_AGE_INVALID")
        return False
    _deny("OBSERVER_TERMINAL_OR_UNKNOWN_STATUS")
    return False


def _closed_ref_events(log: str) -> dict[str,Any]:
    waiting: dict[int,dict[str,Any]]={}
    recovered=[]
    for line in log.splitlines():
        if "R06_CLOSED_REF_EVENT " not in line:
            continue
        e=json.loads(line.split("R06_CLOSED_REF_EVENT ",1)[1])
        if e.get("event") not in ("WAIT_STARTED","WAIT_RECOVERED"):
            _deny("CLOSED_REF_TERMINAL_EVENT")
        identity=e["first_publication_id"]
        if e.get("source_session_id")!=SOURCE_SESSION:
            _deny("CLOSED_REF_EVENT_EPOCH_DRIFT")
        if e["event"]=="WAIT_STARTED":
            if identity in waiting: _deny("DUPLICATE_CLOSED_REF_WAIT")
            waiting[identity]=e
        elif e["event"]=="WAIT_RECOVERED":
            if (identity not in waiting or not 0<=e["wait_elapsed_seconds"]<30
                    or e["recovery_publication_id"]<=e["publication_id"]):
                _deny("CLOSED_REF_RECOVERY_EVENT_INVALID")
            waiting.pop(identity)
            recovered.append({"first_publication_id":identity,
                "recovery_publication_id":e["recovery_publication_id"],
                "seconds":e["wait_elapsed_seconds"]})
        else:
            _deny("CLOSED_REF_TERMINAL_EVENT")
    if waiting:
        _deny("CLOSED_REF_WAIT_STILL_PENDING")
    return {"natural_recoveries":recovered,
            "natural_recovery_path":"PASS" if recovered else "NOT_EXERCISED"}


def run_once() -> dict[str,Any]:
    stage,rail,deps,seal=_context()
    with rail._exclusive_root_lock():
        if _JOURNAL.exists() or _JOURNAL.is_symlink():
            _deny("PREVIOUS_OUTCOME_RECONCILE_FIRST")
        if _UNIT_PATH.resolve()!=_UNIT_PATH:
            _deny("UNIT_SYMLINK")
        old=_UNIT_PATH.read_bytes()
        if _hash(old)!=OLD_UNIT_SHA:
            _deny("OLD_UNIT_DRIFT")
        state=rail._systemd_state(_UNIT)
        if state["active"] not in ("failed","inactive") or state["pid"]!=0:
            _deny("OLD_OBSERVER_NOT_CONTAINED")
        meta=_stage(stage,deps,seal,old)
        _source(rail)
        proof=_candidate_ready(rail)
        if (proof.get("source_commit")!=PAYLOAD or proof.get("producer")!=PRODUCER
                or proof.get("session")!=SOURCE_SESSION or proof.get("bundles")!=2
                or set(proof.get("symbols",[]))!=_SYMBOLS):
            _deny("CANDIDATE_CONSUMER_PROOF_FAILED")
        if not _ROLLBACK.exists():
            rail._write_file_exact(_ROLLBACK,old,0o440)
        if _regular(_ROLLBACK,0,0,0o440)!=old:
            _deny("ROLLBACK_UNIT_DRIFT")
        rail._verify_fresh_backup()
        global_before=_global()
        neighbors=_neighbors(rail)
        initial=_probe(rail,_DB_PROBE)
        _baseline(initial)
        signed_before=_signed(rail)
        _source(rail)
        if (_neighbors(rail)!=neighbors or _global()!=global_before
                or rail._systemd_state(_UNIT)!=state or _UNIT_PATH.read_bytes()!=old):
            _deny("BASELINE_DRIFT")
        new=(_ROOT/"pinned_observer.service").read_bytes()
        _event("PREPARED",candidate=meta,preflight=proof,previous_checkpoints=initial["rows"])
        _event("REGISTRATION_REQUESTED")
        try:
            registration=_register()
        except subprocess.TimeoutExpired:
            _event("REGISTRATION_OUTCOME_UNKNOWN")
            _deny("REGISTRATION_OUTCOME_UNKNOWN_RECONCILE_FIRST")
        _event("REGISTRATION_VERIFIED",registration=registration)
        if (_probe(rail,_DB_PROBE)!=initial or _neighbors(rail)!=neighbors
                or _global()!=global_before or rail._systemd_state(_UNIT)!=state):
            _deny("POST_REGISTRATION_BASELINE_DRIFT")
        _source(rail)
        signed_now=_signed(rail)
        for k in ("account_position_counts","account_position_identity_and_protection_sha256"):
            if signed_now[k]!=signed_before[k]: _deny("PRE_CUTOVER_SIGNED_DRIFT")
        identity=None
        try:
            _event("REPLACE_REQUESTED")
            _replace_unit(new)
            rail._command("/usr/bin/systemctl","daemon-reload",timeout=20)
            cutover=datetime.now(UTC)
            _event("START_REQUESTED",cutover=cutover.isoformat())
            rail._command("/usr/bin/systemctl","start",_UNIT,timeout=30)
            identity=_converge(rail)
            pid=identity[0]
            deadline=time.monotonic()+660
            first=None
            while time.monotonic()<deadline:
                if (_loaded(rail,identity)!=pid or _neighbors(rail)!=neighbors or _global()!=global_before):
                    _deny("OWNER_DRIFT")
                _source(rail)
                db=_probe(rail,_DB_PROBE)
                if db["counts"]!=initial["counts"]:
                    _deny("FINANCIAL_TABLE_MUTATION")
                if _checked_rows(db,initial,cutover):
                    status=json.loads(_STATUS.read_bytes())
                    if _ready_status(status):
                        first=db
                        break
                time.sleep(5)
            if first is None:
                _deny("EXISTING_CHECKPOINT_BRIDGE_TIMEOUT")
            _event("RUNTIME_FIRST_CHECKPOINT",pid=pid,start_ticks=identity[1],rows=first["rows"])
            start=time.monotonic()
            last=first
            boundaries={tf:{first["boundaries"][tf]} for tf in ("5","15")}
            samples=0
            while True:
                time.sleep(5)
                if (_loaded(rail,identity)!=pid or _neighbors(rail)!=neighbors or _global()!=global_before):
                    _deny("STABILITY_OWNER_DRIFT")
                _source(rail)
                db=_probe(rail,_DB_PROBE)
                status=json.loads(_STATUS.read_bytes())
                if (not _checked_rows(db,initial,cutover)
                        or any(a[5]>b[5] for a,b in zip(last["rows"],db["rows"]))):
                    _deny("STABILITY_CHECKPOINT_OR_FINANCIAL_DRIFT")
                ready=_ready_status(status)
                if not ready:
                    # DB read precedes the status read. Recheck once if a
                    # valid recovery committed immediately before status write.
                    sensor=status["sensor_status"]
                    first_missing=(sensor["expired_pin"]["publication_id"]
                                   if status["reason"]=="R06_DISPATCH_PIN_EXPIRED"
                                   else sensor["closed_ref_wait"]["first_publication_id"])
                    if any(r[5]>=first_missing for r in db["rows"]):
                        time.sleep(0.25)
                        if not _ready_status(json.loads(_STATUS.read_bytes())):
                            _deny("CHECKPOINT_ADVANCED_DURING_INCOMPLETE_PROOF")
                for tf in boundaries:
                    value=db["boundaries"][tf]
                    if value<max(boundaries[tf]):
                        _deny("CLOSED_BOUNDARY_REGRESSION")
                    boundaries[tf].add(value)
                last=db
                samples+=1
                elapsed=time.monotonic()-start
                if (elapsed>=1800 and ready and len(boundaries["5"])>=7
                        and len(boundaries["15"])>=3):
                    break
                if elapsed>=2100:
                    _deny("CLOSED_REF_STABILITY_BOUNDARIES_NOT_PROVEN")
            if not all(a[5]<b[5] for a,b in zip(first["rows"],last["rows"])):
                _deny("CHECKPOINTS_DID_NOT_PROGRESS")
            signed_after=_signed(rail)
            for k in ("account_position_counts","account_position_identity_and_protection_sha256"):
                if signed_before[k]!=signed_after[k]:
                    _deny("SIGNED_PROTECTION_DRIFT")
            _source(rail)
            if _loaded(rail,identity)!=pid or _neighbors(rail)!=neighbors or _global()!=global_before:
                _deny("FINAL_OWNER_DRIFT")
            log=rail._command("/usr/bin/journalctl","-b","-u",_UNIT,"--since",
                              cutover.strftime("%Y-%m-%d %H:%M:%S UTC"),"--no-pager",timeout=20)
            if re.search(r"NativeSourceProofUnavailable|status=4[23]|Main process exited|Traceback|R06_PG_ONLY_BLOCKED",log):
                _deny("TERMINAL_RUNTIME_FAULT")
            events=_closed_ref_events(log)
            result={"state":"OBSERVER_DISPATCH_EXPIRY_RECOVERY_PASS","component":"ENTRY_OBSERVER",
                    "installed_commit":PAYLOAD,"loaded_commit":PAYLOAD,"pid":pid,
                    "process_start_ticks":identity[1],
                    "producer":PRODUCER,"session":SOURCE_SESSION,
                    "first_checkpoints":first["rows"],"last_checkpoints":last["rows"],
                    "stability_seconds":round(time.monotonic()-start,2),
                    "stability_samples":samples,"boundaries":{tf:sorted(v) for tf,v in boundaries.items()},
                    "checkpoint_bridge":last["bridges"],"closed_ref_events":events,
                    "dispatch_pin_expiries":sum("R06_DISPATCH_PIN_EXPIRED " in line
                                               for line in log.splitlines()),
                    "financial_counts_unchanged":True,"neighbors_unchanged":True,
                    "signed_identities_unchanged":True,"financial_mutation":False}
            rail._write_file_exact(_LOADED,(json.dumps(result,sort_keys=True)+"\n").encode(),0o440)
            _event("ACCEPTED",**result)
            return result
        except subprocess.TimeoutExpired:
            _event("OUTCOME_UNKNOWN")
            _deny("OUTCOME_UNKNOWN_RECONCILE_FIRST")
        except Exception as exc:
            # Known failure only: preserve all committed evidence and restore
            # the exact formerly failed unit, without starting it again.
            code=str(exc) if isinstance(exc,RuntimeError) else ""
            safe_code=code if re.fullmatch(r"ENTRY_OBSERVER_865_[A-Z0-9_:]{1,160}",code) else "UNCLASSIFIED"
            _event("FAILURE",failure_type=type(exc).__name__,failure_code=safe_code)
            try:
                fresh=_signed(rail)
                for k in ("account_position_counts","account_position_identity_and_protection_sha256"):
                    if fresh[k]!=signed_before[k]: _deny("ROLLBACK_PROTECTION_DRIFT")
                _source(rail)
                if _UNIT_PATH.read_bytes() not in (old,new):
                    _deny("ROLLBACK_UNIT_UNKNOWN")
                rail._command("/usr/bin/systemctl","stop",_UNIT,timeout=30)
                if rail._systemd_state(_UNIT)["pid"]!=0:
                    _deny("ROLLBACK_STOP_UNKNOWN")
                if _regular(_ROLLBACK,0,0,0o440)!=old:
                    _deny("ROLLBACK_ARTIFACT_DRIFT")
                _previous(stage,deps,old)
                if _UNIT_PATH.read_bytes()!=old:
                    _replace_unit(old)
                rail._command("/usr/bin/systemctl","daemon-reload",timeout=20)
                _source(rail)
                if (_neighbors(rail)!=neighbors or _global()!=global_before
                        or rail._systemd_state(_UNIT)["pid"]!=0 or _UNIT_PATH.read_bytes()!=old
                        or _probe(rail,_DB_PROBE)["observer_locks"]!=0):
                    _deny("ROLLBACK_PARITY_DRIFT")
                _event("ROLLED_BACK_INACTIVE")
            except Exception:
                _event("ROLLBACK_UNKNOWN")
                _deny("ROLLBACK_UNKNOWN_RECONCILE_FIRST")
            raise RuntimeError("ENTRY_OBSERVER_865_FAILED_ROLLED_BACK_INACTIVE:"+safe_code) from exc
        finally:
            if identity is not None and identity[2] is not None:
                os.close(identity[2])
    raise AssertionError("unreachable")


if __name__=="__main__":
    if len(sys.argv)!=1 or Path(sys.argv[0])!=_CONTROL/_FILE:
        raise SystemExit("ENTRY_OBSERVER_865_SEALED_NO_ARGUMENT_ROUTE_REQUIRED")
    print(json.dumps(run_once(),sort_keys=True))

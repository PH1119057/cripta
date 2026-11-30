"""#865 independent ENTRY_OBSERVER release; fixed target, no financial changes.

The only service this controller can stop/start is the Observer. The already
failed legacy unit is restored inactive on a known failed candidate.
"""
from __future__ import annotations

import grp
import hashlib
import importlib
import io
import json
import os
import re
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
PAYLOAD = "ff9b48f9d81b321fa231bffde3dcb25982105024"
PRODUCER = "b41a00ebd84d1b9d46a8d35e8766c90600192992"
SOURCE_SESSION = "61ec467bc258440a85b7e71ade05155f"
SOURCE_PID = 760
LEGACY = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
OLD_UNIT_SHA = "21b7fac594a8d46777605bf3924d6f8c34bd880f948cc1d784eaed65d421f26e"
_OWNER = Path("/srv/cripta/components/entry_observer")
_ROOT = _OWNER / "releases" / PAYLOAD
_CONTROL = _OWNER / ".owner-controller-865-v1"
_FILE = "component_release_observer_865.py"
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
            or seal["schema"] != "ENTRY_OBSERVER_CONTROLLER_865_V1"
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
    for commit in (PAYLOAD,seal["reviewed_head"]):
        stage._git_read("merge-base","--is-ancestor",commit,head)
    if (stage._git_read("show",head+":"+_REPO_FILE) != raw
            or stage._git_read("show",seal["reviewed_head"]+":"+_REPO_FILE) != raw
            or stage._git_read("diff","--name-only",PAYLOAD,head,"--",
                               "src",*_REQUIRED,_UNIT_SOURCE).strip()):
        _deny("REVIEWED_CONTROLLER_OR_CLOSURE_DRIFT")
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
    legacy = "/srv/cripta/runtime/current"
    edits = {
        "EnvironmentFile=-/etc/cripta/release.env": "",
        "EnvironmentFile=/etc/cripta/universal_entry_observer.env":
            "Environment=CRIPTA_R06_PG_ONLY=ENABLED\n"
            "Environment=CRIPTA_RELEASE_COMMIT="+PAYLOAD+"\n"
            "Environment=CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT="+str(root)+"\n"
            "Environment=CRIPTA_U5_SOURCE_ROOT="+str(root)+"\n"
            "Environment=PYTHONDONTWRITEBYTECODE=1",
        "Environment=PYTHONPATH="+legacy+"/src:"+legacy+"/.venv/lib/python3.12/site-packages:"+legacy:
            "Environment=PYTHONPATH="+str(root/"src")+":"+str(root),
        "WorkingDirectory="+legacy: "WorkingDirectory="+str(root),
        "ExecStart="+legacy+"/.venv/bin/python "+legacy+"/"+_ENTRY:
            "ExecStart="+str(root/".venv/bin/python")+" -B "+str(root/_ENTRY),
        "ReadOnlyPaths="+legacy: "ReadOnlyPaths="+str(root)+" /srv/cripta/source_checkout",
    }
    for before,after in edits.items():
        if text.splitlines().count(before) != 1:
            _deny("UNIT_SCOPE_DRIFT")
        text = text.replace(before,after,1)
    if "runtime/current" in text or "EnvironmentFile=" in text:
        _deny("GLOBAL_RUNTIME_DEPENDENCY")
    return text.encode("utf-8")


def _inventory(stage: Any) -> dict[str, tuple[str,str]]:
    entries = {}
    for item in stage._git_read("ls-tree","-r","-z",PAYLOAD,"--","src",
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


def _source_blobs(stage: Any, inventory: dict[str,tuple[str,str]]) -> dict[str,bytes]:
    data = stage._git_read("archive","--format=tar",PAYLOAD,"--","src",*_REQUIRED,_UNIT_SOURCE)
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


def _stage(stage: Any, deps: Any, seal: dict[str,Any], old: bytes) -> dict[str,Any]:
    gid=grp.getgrnam("cripta").gr_gid
    expected=_inventory(stage)
    blobs=_source_blobs(stage,expected)
    for path in _ABI:
        if stage._git_read("show",PRODUCER+":"+path)!=stage._git_read("show",PAYLOAD+":"+path):
            _deny("PRODUCER_ABI_DRIFT")
    if blobs[_UNIT_SOURCE]!=old:
        _deny("SOURCE_UNIT_BYTES_DRIFT")
    unit=build_unit(old)
    _dependency(deps,blobs[_LOCK],_DEPENDENCY/".venv")
    meta={"schema":"ENTRY_OBSERVER_COMPONENT_865_V1","component":"ENTRY_OBSERVER",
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
    if actual!=set(blobs)|{_MANIFEST,"COMPONENT_INSTALLED_COMMIT","pinned_observer.service"}:
        _deny("STAGED_CLOSURE_DRIFT")
    if (json.loads((_ROOT/_MANIFEST).read_bytes())!=meta
            or any((_ROOT/p).read_bytes()!=raw for p,raw in blobs.items())
            or (_ROOT/"pinned_observer.service").read_bytes()!=unit
            or (_ROOT/"COMPONENT_INSTALLED_COMMIT").read_text().strip()!=PAYLOAD):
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
    rows=c.execute("SELECT strategy_id,source_session_id,producer_release_commit,consumer_release_commit,bootstrap_publication_id,last_publication_id,bootstrap_source_at,checked_at FROM strategy_entry.p90_scoped_native_consumer_checkpoints WHERE source_session_id=%s ORDER BY strategy_id",("61ec467bc258440a85b7e71ade05155f",)).fetchall()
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
    print(json.dumps({"rows":[list(r[:6])+[r[6].isoformat(),r[7].isoformat()] for r in rows],"counts":counts,"observer_locks":locks}))
'''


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


def _loaded(rail: Any) -> int:
    state=rail._systemd_state(_UNIT)
    if state["active"]!="active" or state["sub"]!="running" or state["restarts"]!=0 or state["pid"]<=0:
        _deny("OBSERVER_PROCESS_NOT_STABLE")
    pid=int(state["pid"])
    proc=Path("/proc")/str(pid)
    if ((proc/"cwd").resolve()!=_ROOT
            or str(_ROOT/_ENTRY).encode() not in (proc/"cmdline").read_bytes().split(b"\0")):
        _deny("OBSERVER_LOADED_PATH_DRIFT")
    env=dict(part.split(b"=",1) for part in (proc/"environ").read_bytes().split(b"\0") if b"=" in part)
    if (env.get(b"CRIPTA_RELEASE_COMMIT")!=PAYLOAD.encode()
            or env.get(b"CRIPTA_R06_PG_ONLY")!=b"ENABLED"
            or env.get(b"CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT")!=str(_ROOT).encode()):
        _deny("OBSERVER_LOADED_IDENTITY_DRIFT")
    return pid


def _checked_rows(db: dict[str,Any], cutover: datetime) -> bool:
    rows=db["rows"]
    if not rows:
        return False
    if db["observer_locks"]!=1:
        _deny("OBSERVER_DECISION_OWNER_LOCK_DRIFT")
    if (len(rows)!=2 or {r[0] for r in rows}!=_STRATEGIES
            or any(r[1:4]!=[SOURCE_SESSION,PRODUCER,PAYLOAD] or r[5]<r[4]
                   or datetime.fromisoformat(r[6])<=cutover for r in rows)):
        _deny("CHECKPOINT_NOT_FUTURE_ONLY")
    return True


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
        proof=_probe(rail,_CANDIDATE_PROBE,candidate=True)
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
        if initial["rows"] or initial["observer_locks"]!=0:
            _deny("EXISTING_CURRENT_EPOCH_OR_SECOND_OBSERVER")
        signed_before=_signed(rail)
        _source(rail)
        if (_neighbors(rail)!=neighbors or _global()!=global_before
                or rail._systemd_state(_UNIT)!=state or _UNIT_PATH.read_bytes()!=old):
            _deny("BASELINE_DRIFT")
        new=(_ROOT/"pinned_observer.service").read_bytes()
        _event("PREPARED",candidate=meta,preflight=proof)
        try:
            _event("REPLACE_REQUESTED")
            _replace_unit(new)
            rail._command("/usr/bin/systemctl","daemon-reload",timeout=20)
            cutover=datetime.now(UTC)
            _event("START_REQUESTED",cutover=cutover.isoformat())
            rail._command("/usr/bin/systemctl","start",_UNIT,timeout=30)
            pid=_loaded(rail)
            deadline=time.monotonic()+660
            first=None
            while time.monotonic()<deadline:
                if (_loaded(rail)!=pid or _neighbors(rail)!=neighbors or _global()!=global_before):
                    _deny("OWNER_DRIFT")
                _source(rail)
                db=_probe(rail,_DB_PROBE)
                if db["counts"]!=initial["counts"]:
                    _deny("FINANCIAL_TABLE_MUTATION")
                if _checked_rows(db,cutover):
                    status=json.loads(_STATUS.read_bytes())
                    if (status.get("source_commit")==PAYLOAD and status.get("observer_epoch_id")==SOURCE_SESSION
                            and status.get("state")=="R06_PG_NO_ORDER_SOURCE_ONLY"
                            and status.get("active_strategies")==2 and set(status.get("symbols",[]))==_SYMBOLS
                            and status.get("trading_effect")=="NONE"):
                        first=db
                        break
                time.sleep(5)
            if first is None:
                _deny("FUTURE_CHECKPOINT_BOOTSTRAP_TIMEOUT")
            _event("RUNTIME_FIRST_CHECKPOINT",pid=pid,rows=first["rows"])
            start=time.monotonic()
            last=first
            while time.monotonic()-start<900:
                time.sleep(min(10,max(0,900-(time.monotonic()-start))))
                if (_loaded(rail)!=pid or _neighbors(rail)!=neighbors or _global()!=global_before):
                    _deny("STABILITY_OWNER_DRIFT")
                _source(rail)
                db=_probe(rail,_DB_PROBE)
                status=json.loads(_STATUS.read_bytes())
                if (db["counts"]!=initial["counts"] or not _checked_rows(db,cutover)
                        or status.get("source_commit")!=PAYLOAD
                        or status.get("observer_epoch_id")!=SOURCE_SESSION
                        or status.get("state")!="R06_PG_NO_ORDER_SOURCE_ONLY"
                        or status.get("trading_effect")!="NONE"
                        or status.get("active_strategies")!=2
                        or set(status.get("symbols",[]))!=_SYMBOLS
                        or any(a[5]>b[5] for a,b in zip(last["rows"],db["rows"]))):
                    _deny("STABILITY_CHECKPOINT_OR_FINANCIAL_DRIFT")
                last=db
            if not all(a[5]<b[5] for a,b in zip(first["rows"],last["rows"])):
                _deny("CHECKPOINTS_DID_NOT_PROGRESS")
            signed_after=_signed(rail)
            for k in ("account_position_counts","account_position_identity_and_protection_sha256"):
                if signed_before[k]!=signed_after[k]:
                    _deny("SIGNED_PROTECTION_DRIFT")
            _source(rail)
            if _loaded(rail)!=pid or _neighbors(rail)!=neighbors or _global()!=global_before:
                _deny("FINAL_OWNER_DRIFT")
            log=rail._command("/usr/bin/journalctl","-b","-u",_UNIT,"--since",
                              cutover.strftime("%Y-%m-%d %H:%M:%S UTC"),"--no-pager",timeout=20)
            if re.search(r"NativeSourceProofUnavailable|status=42|Main process exited|Traceback|R06_PG_ONLY_BLOCKED",log):
                _deny("TERMINAL_RUNTIME_FAULT")
            result={"state":"OBSERVER_RESTORED_PASS","component":"ENTRY_OBSERVER",
                    "installed_commit":PAYLOAD,"loaded_commit":PAYLOAD,"pid":pid,
                    "producer":PRODUCER,"session":SOURCE_SESSION,
                    "first_checkpoints":first["rows"],"last_checkpoints":last["rows"],
                    "stability_seconds":round(time.monotonic()-start,2),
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
                if _UNIT_PATH.read_bytes()!=old:
                    _replace_unit(old)
                rail._command("/usr/bin/systemctl","daemon-reload",timeout=20)
                _source(rail)
                if (_neighbors(rail)!=neighbors or _global()!=global_before
                        or rail._systemd_state(_UNIT)["pid"]!=0 or _UNIT_PATH.read_bytes()!=old):
                    _deny("ROLLBACK_PARITY_DRIFT")
                _event("ROLLED_BACK_INACTIVE")
            except Exception:
                _event("ROLLBACK_UNKNOWN")
                _deny("ROLLBACK_UNKNOWN_RECONCILE_FIRST")
            raise RuntimeError("ENTRY_OBSERVER_865_FAILED_ROLLED_BACK_INACTIVE:"+safe_code) from exc
    raise AssertionError("unreachable")


if __name__=="__main__":
    if len(sys.argv)!=1 or Path(sys.argv[0])!=_CONTROL/_FILE:
        raise SystemExit("ENTRY_OBSERVER_865_SEALED_NO_ARGUMENT_ROUTE_REQUIRED")
    print(json.dumps(run_once(),sort_keys=True))

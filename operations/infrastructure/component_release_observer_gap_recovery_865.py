"""#865 immutable Observer GAP successor, based on dispatch-expiry V3.

No other component or financial gate is a mutation target. Existing signed
proofs are retained; this is not an alternative signed transport.
"""

from __future__ import annotations

import errno
import grp
import hashlib
import importlib
import importlib.util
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
from typing import Any, NoReturn

sys.dont_write_bytecode = True
PAYLOAD = "778cf8c58ffef71e1870f0b845f586cf0c5af37c"
PREVIOUS = "bcfeb2860e88deb38e0fa113ef136901459b8f4a"
PREVIOUS_MANIFEST_SHA = "77360f8461b8503e1ac0ec1c41e39b971758c1ae90e215aff34175a5fe79c4f7"
PRODUCER = "b41a00ebd84d1b9d46a8d35e8766c90600192992"
SOURCE_SESSION = ""
_PRIOR_SESSION = "61ec467bc258440a85b7e71ade05155f"
SOURCE_PID = 760
_EXEC_WAIT_SECONDS = 10.0
_EXEC_POLL_SECONDS = 0.075
LEGACY = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
OLD_UNIT_SHA = "3050b4e81ab87c543eaf35a323cb033248d8e18f449cc30cc677d764cd6bcf60"
_OWNER = Path("/srv/cripta/components/entry_observer")
_ROOT = _OWNER / "releases" / PAYLOAD
_CONTROL = _OWNER / ".owner-controller-865-gap-recovery-v1"
_PREVIOUS_ROOT = _OWNER / "releases" / PREVIOUS
_FILE = "component_release_observer_gap_recovery_865.py"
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
_PRIOR_JOURNAL = _OWNER / "journal" / (PREVIOUS + ".resume-v3.jsonl")
_PRIOR_JOURNAL_SHA = "686dbda8764e79f8b6678199c0f198d7955576c6d33aaeb224eff94a5af2b5a5"
_PRIOR_LOADED_SHA = "b01a9931513e6fd72f6619b3408125e9a5c7a8374236134b1172be24e09640ae"
_JOURNAL = _OWNER / "journal" / (PAYLOAD + ".gap-v1.jsonl")
_LOADED = _OWNER / "journal" / (PAYLOAD + ".loaded.json")
_STATUS = Path("/var/lib/cripta/universal_entry_observer/status.json")
_GLOBAL = Path("/var/lib/cripta/release/INSTALLED_COMMIT")
_GLOBAL_ENV = Path("/etc/cripta/release.env")
_OLD_ENV = Path("/etc/cripta/universal_entry_observer.env")
_LEGACY_ROOT = Path("/srv/cripta/runtime/releases") / LEGACY
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_SYMBOLS = {"APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"}
_STRATEGIES = {"p90l90_legacy_main_ltc_inj", "p90l90_legacy_sub_dot_arb_apt"}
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
    "component_release_market_source_stage.py": (
        "eac20964a316d1ee66f2377377e24065145faab2be48d1638d9f5ad5a4dbc660"
    ),
    "component_release_market_source_transition.py": (
        "43fec5ea0344138719aa1a117da73d155627bba7330ef957bc81ba8f33be3779"
    ),
}


def _deny(code: str) -> NoReturn:
    raise RuntimeError("ENTRY_OBSERVER_865_" + code)


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _regular(path: Path, uid: int, gid: int, mode: int) -> bytes:
    st = path.lstat()
    if (
        path.resolve() != path
        or not stat.S_ISREG(st.st_mode)
        or (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (uid, gid, mode)
    ):
        _deny("FILE_IDENTITY_DRIFT")
    return path.read_bytes()


def _directory(path: Path, gid: int, mode: int) -> None:
    st = path.lstat()
    if (
        path.resolve() != path
        or not stat.S_ISDIR(st.st_mode)
        or (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (0, gid, mode)
    ):
        _deny("DIRECTORY_IDENTITY_DRIFT")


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

# The component payload is an ancestor of main. Only these separately
# owned source bytes differ; no unknown delta is accepted.
_INDEPENDENT = {
    "src/bybit_workbench/component_identity_planner.py": "55f8ceeb4f05313c0bf4aa482e961174dcba495c",
    "src/bybit_workbench/gateway_compatibility_865.json": (
        "a434b11c55fecba701045294f7b43f1813c62cde"
    ),
    "src/bybit_workbench/gateway_component_manifest.py": "f989315ba6a0f6afa48fb5aa0a051d15d366b1ce",
    "src/bybit_workbench/gateway_delta_865.py": "d6a80b47a21ec0c9b7bac6a30787954e37e4b2a1",
    "src/bybit_workbench/gateway_live_components.py": "c050b802de24586ae668eb1e29d584b4c47f9f77",
    "src/bybit_workbench/gateway_release_probe.py": "64e369686215fdb0e2b2259df7eec84d851d40bc",
    "src/bybit_workbench/market_data/market_publication.py": (
        "4afdd254a8d5d90f6a035a1d4f92a27ebe887bf8"
    ),
    "src/bybit_workbench/market_data/source_stall_diagnostics.py": (
        "e7dad2efb00867de041fef7036e96d854c1c296b"
    ),
    "src/bybit_workbench/p90l90_real_prearm_evidence.py": (
        "dc9ecddf5eaaee2b0e01dd757e54700b809455aa"
    ),
    "src/bybit_workbench/source_live_identity.py": "4a9cdfc05366f1acf30e0fe3e8235a0c81620eb2",
    "src/bybit_workbench/universal_entry/p90l90_real_source_compatibility.py": (
        "f0eb8b4caf5a17d37cca8d5304ca1519f13f857c"
    ),
    "src/bybit_workbench/universal_entry/r06_financial_promotion.py": (
        "4460b9293733224712734bc3fbdaa5c6aeacb64a"
    ),
}
_GAP: Any = None
_HELPER_FILE = "observer_gap_acceptance_865.py"
_RECEIPT = "20261203T101920Z_8747a31a79.json"
_RECEIPT_SHA = "74207a0edcbd66ff08313971d6cb3a7ac79adcc42b8167dea5929cf2697d105e"
_INVENTORY_SHA = "81e8979d9352b965adf5cb3c5de40155ff2e4d773f1e2f7e5553db836c8024d5"
_HISTORY = {
    "checkpoints": "18cc0b67cbbd4fc665175688eb00f482a65e5162cf14c0d135311394ca6f4135",
    "transitions": "b23e38c62ca85be0b0e8deb7479c0bf95a913e6a71c296ec3d53a51e92958e7a",
    "bridges": "75e9b03de5a485880c3bd9aa4b59649f672b24d28f76714903db6e96b1afae3e",
}
_DIGEST = "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"


def verify_payload_delta(stage: Any, head: str) -> None:
    changed = set(
        stage._git_read("diff", "--name-only", PAYLOAD, head, "--", "src", *_REQUIRED, _UNIT_SOURCE)
        .decode()
        .splitlines()
    )
    if changed != set(_INDEPENDENT):
        _deny("UNREVIEWED_OBSERVER_CLOSURE_DELTA")
    for path, blob in _INDEPENDENT.items():
        entry = stage._git_read("ls-tree", head, "--", path).decode().strip()
        if entry != "100644 blob " + blob + "\t" + path:
            _deny("INDEPENDENT_COMPONENT_BYTE_DRIFT")
        if stage._git_read("ls-tree", PAYLOAD, "--", path) != stage._git_read(
            "ls-tree", PREVIOUS, "--", path
        ):
            _deny("INDEPENDENT_COMPONENT_PAYLOAD_DRIFT")


def _verify_receipt(stage: Any, seal: dict[str, Any]) -> None:
    path = Path("/data/cripta/research/testenvs/p90_causal_candidate_865/runs") / _RECEIPT
    raw = path.read_bytes()
    receipt = json.loads(raw)
    if (
        path.resolve() != path
        or path.stat().st_uid != 107
        or _hash(raw) != _RECEIPT_SHA
        or seal["candidate_receipt"] != _RECEIPT
        or seal["candidate_receipt_sha256"] != _RECEIPT_SHA
        or receipt.get("expected_commit") != PAYLOAD
        or receipt.get("state") != "PASS"
        or receipt.get("mode") != "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL"
        or receipt.get("github_tree_inventory_sha256") != _INVENTORY_SHA
        or receipt.get("test_cluster_stopped") is not True
        or any(
            receipt.get(k) is not False
            for k in (
                "prod_db_changed",
                "prod_services_changed",
                "prod_symlink_changed",
                "exchange_mutation",
            )
        )
    ):
        _deny("OFFLINE_CANDIDATE_RECEIPT_UNVERIFIED")
    roots = (
        "src",
        "operations",
        "config",
        "research/server/backup",
        "research/server/connectivity",
        "research/server/monitoring",
        "research/server/control",
        "pyproject.toml",
        "tests/test_p90_causal_release_preflight_865.py",
        "tests/test_p90_causal_pg16_865.py",
        "tests/postgres_trade_lifecycle_bootstrap.sql",
        ".github/workflows/trade-lifecycle-postgres.yml",
    )
    rows = []
    for item in stage._git_read("ls-tree", "-r", "-z", PAYLOAD, "--", *roots).split(b"\0"):
        if item:
            meta, name = item.split(b"\t", 1)
            mode, kind, oid = meta.decode().split()
            if kind != "blob" or mode not in ("100644", "100755"):
                _deny("CANDIDATE_INVENTORY_TYPE")
            rows.append((name.decode(), mode, oid))
    if (
        len(rows) != 796
        or _hash("".join("\t".join(r) + "\n" for r in sorted(rows)).encode()) != _INVENTORY_SHA
    ):
        _deny("CANDIDATE_GIT_REBIND_DRIFT")


def verify_gateway_independent_bytes(stage: Any) -> None:
    gid = grp.getgrnam("cripta").gr_gid
    _directory(_GATEWAY_ROOT, gid, 0o550)
    raw = _regular(_GATEWAY_ROOT / "GATEWAY_COMPONENT_MANIFEST.json", 0, gid, 0o440)
    if _hash(raw) != _GATEWAY_MANIFEST_SHA:
        _deny("GATEWAY_INDEPENDENT_MANIFEST_DRIFT")
    manifest = json.loads(raw)
    if (
        manifest.get("schema") != "CRIPTA_GATEWAY_COMPONENT_V1"
        or manifest.get("source_commit") != _GATEWAY_SOURCE
        or manifest.get("global_cohort") != LEGACY
    ):
        _deny("GATEWAY_INDEPENDENT_MANIFEST_IDENTITY")
    for path in sorted(_GATEWAY_PATHS):
        data = _regular(_GATEWAY_ROOT / path, 0, gid, 0o440)
        if data != stage._git_read("show", _GATEWAY_SOURCE + ":" + path) or manifest[
            "source_files"
        ].get(path) != _hash(data):
            _deny("GATEWAY_INDEPENDENT_INSTALLED_BYTES_DRIFT")


def _context() -> tuple[Any, Any, Any, dict[str, Any]]:
    global _GAP
    if sys.platform != "linux" or os.geteuid() != 0:
        _deny("ROOT_LINUX_REQUIRED")
    gid = grp.getgrnam("cripta").gr_gid
    for p in (_OWNER, _OWNER / "releases", _OWNER / "journal", _OWNER / "rollback"):
        _directory(p, gid, 0o750)
    _directory(_CONTROL, gid, 0o550)
    if {p.name for p in _CONTROL.iterdir()} != {_FILE, _SEAL, _HELPER_FILE}:
        _deny("CONTROLLER_CLOSURE_DRIFT")
    raw = _regular(_CONTROL / _FILE, 0, gid, 0o440)
    helper_raw = _regular(_CONTROL / _HELPER_FILE, 0, gid, 0o440)
    seal = json.loads(_regular(_CONTROL / _SEAL, 0, 0, 0o400))
    if (
        set(seal)
        != {
            "schema",
            "payload",
            "reviewed_head",
            "main",
            "controller_sha256",
            "helper_sha256",
            "ci_pass",
            "candidate_receipt",
            "candidate_receipt_sha256",
        }
        or seal["schema"] != "ENTRY_OBSERVER_GAP_CONTROLLER_865_V1"
        or seal["payload"] != PAYLOAD
        or seal["controller_sha256"] != _hash(raw)
        or seal["helper_sha256"] != _hash(helper_raw)
        or any(not _SHA.fullmatch(str(seal[k])) for k in ("reviewed_head", "main"))
        or type(seal["ci_pass"]) is not int
        or seal["ci_pass"] < 9
        or not _SHA256.fullmatch(str(seal["candidate_receipt_sha256"]))
        or not re.fullmatch(
            r"[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}\.json", str(seal["candidate_receipt"])
        )
    ):
        _deny("CONTROLLER_SEAL_UNVERIFIED")
    for name, digest in _HELPER_HASHES.items():
        if _hash(_regular(_HELPERS / name, 0, gid, 0o440)) != digest:
            _deny("READ_ONLY_HELPER_BYTES_DRIFT")
    sys.path.insert(0, str(_HELPERS))
    try:
        stage = importlib.import_module("component_release_market_source_stage")
        rail = importlib.import_module("component_release_market_source_transition")
    finally:
        sys.path.pop(0)
    stage.verify_sealed_market_source_controller()
    sys.path.insert(0, str(_EXIT_HELPERS))
    try:
        exit_rail = importlib.import_module("component_release_exit_transition")
        exit_rail._check_sealed_controller_root()
        deps = importlib.import_module("component_release_exit_legacy_prepare")
    finally:
        sys.path.pop(0)
    if (
        Path(stage.__file__ or "").resolve()
        != _HELPERS / "component_release_market_source_stage.py"
        or Path(rail.__file__ or "").resolve()
        != _HELPERS / "component_release_market_source_transition.py"
        or Path(deps.__file__ or "").resolve()
        != _EXIT_HELPERS / "component_release_exit_legacy_prepare.py"
    ):
        _deny("HELPER_IMPORT_DRIFT")
    head = stage._git_read("rev-parse", "HEAD").decode("ascii").strip()
    if (
        head != seal["main"]
        or stage._git_read("status", "--porcelain=v1").strip()
        or stage._git_read("ls-remote", "origin", "refs/heads/main").decode().split()[0] != head
    ):
        _deny("EXACT_CLEAN_MAIN_REQUIRED")
    for commit in (PREVIOUS, PAYLOAD, seal["reviewed_head"]):
        stage._git_read("merge-base", "--is-ancestor", commit, head)
    if (
        stage._git_read("show", head + ":" + _REPO_FILE) != raw
        or stage._git_read("show", seal["reviewed_head"] + ":" + _REPO_FILE) != raw
    ):
        _deny("REVIEWED_CONTROLLER_OR_CLOSURE_DRIFT")
    verify_payload_delta(stage, head)
    verify_gateway_independent_bytes(stage)
    helper_path = "operations/infrastructure/" + _HELPER_FILE
    if any(
        stage._git_read("show", commit + ":" + helper_path) != helper_raw
        for commit in (head, seal["reviewed_head"])
    ):
        _deny("GAP_HELPER_SOURCE_DRIFT")
    spec = importlib.util.spec_from_file_location(
        "observer_gap_acceptance_865", _CONTROL / _HELPER_FILE
    )
    if spec is None or spec.loader is None:
        _deny("GAP_HELPER_IMPORT_UNVERIFIED")
    assert spec is not None and spec.loader is not None
    _GAP = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(_GAP)
    if Path(_GAP.__file__).resolve() != _CONTROL / _HELPER_FILE:
        _deny("GAP_HELPER_IMPORT_DRIFT")
    _verify_receipt(stage, seal)
    return stage, rail, deps, seal


def build_unit(old: bytes, *, root: Path = _ROOT) -> bytes:
    if _hash(old) != OLD_UNIT_SHA or root != _ROOT:
        _deny("UNIT_TEMPLATE_DRIFT")
    text = old.decode("utf-8")
    previous = str(_PREVIOUS_ROOT)
    edits = {
        "Environment=CRIPTA_RELEASE_COMMIT=" + PREVIOUS: "Environment=CRIPTA_RELEASE_COMMIT="
        + PAYLOAD,
        "Environment=CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT="
        + previous: "Environment=CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT=" + str(root),
        "Environment=CRIPTA_U5_SOURCE_ROOT=" + previous: "Environment=CRIPTA_U5_SOURCE_ROOT="
        + str(root),
        "Environment=PYTHONPATH=" + previous + "/src:" + previous: "Environment=PYTHONPATH="
        + str(root / "src")
        + ":"
        + str(root),
        "WorkingDirectory=" + previous: "WorkingDirectory=" + str(root),
        "ExecStart=" + previous + "/.venv/bin/python -B " + previous + "/" + _ENTRY: "ExecStart="
        + str(root / ".venv/bin/python")
        + " -B "
        + str(root / _ENTRY),
        "ReadOnlyPaths=" + previous + " /srv/cripta/source_checkout": "ReadOnlyPaths="
        + str(root)
        + " /srv/cripta/source_checkout",
    }
    for before, after in edits.items():
        if text.splitlines().count(before) != 1:
            _deny("UNIT_SCOPE_DRIFT")
        text = text.replace(before, after, 1)
    if PREVIOUS in text or "runtime/current" in text or "EnvironmentFile=" in text:
        _deny("GLOBAL_OR_PREVIOUS_RUNTIME_DEPENDENCY")
    return text.encode("utf-8")


def _inventory(stage: Any, commit: str = PAYLOAD) -> dict[str, tuple[str, str]]:
    entries = {}
    for item in stage._git_read(
        "ls-tree", "-r", "-z", commit, "--", "src", *_REQUIRED, _UNIT_SOURCE
    ).split(b"\0"):
        if not item:
            continue
        meta, name = item.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        rel = name.decode("utf-8")
        if (
            mode not in ("100644", "100755")
            or kind != "blob"
            or not _SHA.fullmatch(oid)
            or rel.startswith("/")
            or ".." in Path(rel).parts
            or rel in entries
            or not (rel.startswith("src/") or rel in (*_REQUIRED, _UNIT_SOURCE))
        ):
            _deny("SOURCE_INVENTORY_INVALID")
        entries[rel] = (mode, oid)
    if not set((*_REQUIRED, _UNIT_SOURCE)) <= set(entries) or not any(
        p.startswith("src/") for p in entries
    ):
        _deny("SOURCE_CLOSURE_MISSING")
    return entries


def _git_blob(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def _source_blobs(
    stage: Any, inventory: dict[str, tuple[str, str]], commit: str = PAYLOAD
) -> dict[str, bytes]:
    data = stage._git_read("archive", "--format=tar", commit, "--", "src", *_REQUIRED, _UNIT_SOURCE)
    if len(data) > 64 * 1024 * 1024:
        _deny("ARCHIVE_BOUNDS")
    blobs = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for member in archive:
            if member.isdir():
                continue
            if (
                not member.isfile()
                or member.name not in inventory
                or member.name in blobs
                or member.size > 16 * 1024 * 1024
            ):
                _deny("ARCHIVE_MEMBER_INVALID")
            f = archive.extractfile(member)
            if f is None:
                _deny("ARCHIVE_MEMBER_MISSING")
            raw = f.read()
            if _git_blob(raw) != inventory[member.name][1]:
                _deny("ARCHIVE_GIT_BYTES_DRIFT")
            blobs[member.name] = raw
    if set(blobs) != set(inventory):
        _deny("ARCHIVE_CLOSURE_MISSING")
    return blobs


def _locked_rows(raw: bytes) -> list[str]:
    return [
        s.strip() for s in raw.decode("ascii").splitlines() if s.strip() and not s.startswith("#")
    ]


def _dependency(deps: Any, raw: bytes, root: Path) -> None:
    if (root / "bin/python").resolve() != Path("/usr/bin/python3.12"):
        _deny("DEPENDENCY_INTERPRETER_DRIFT")
    old = (_DEPENDENCY / "operations/infrastructure/exit_component_requirements.lock").read_bytes()
    if (
        _hash(old) != _DEP_LOCK_SHA
        or _locked_rows(old) != _locked_rows(raw)
        or deps._fingerprint_venv(root)["fingerprint"] != _DEP_FINGERPRINT
    ):
        _deny("DEPENDENCY_ATTESTATION_DRIFT")


def _secure_tree(root: Path, gid: int) -> None:
    for p in root.rglob("*"):
        st = p.lstat()
        if (
            st.st_uid != 0
            or st.st_gid != gid
            or not (
                stat.S_ISREG(st.st_mode)
                or stat.S_ISDIR(st.st_mode)
                or (stat.S_ISLNK(st.st_mode) and ".venv" in p.relative_to(root).parts)
            )
            or (not stat.S_ISLNK(st.st_mode) and st.st_mode & 0o022)
        ):
            _deny("ARTIFACT_WRITABLE_OR_WRONG_OWNER")


def _previous(stage: Any, deps: Any, old: bytes) -> dict[str, bytes]:
    gid = grp.getgrnam("cripta").gr_gid
    _directory(_PREVIOUS_ROOT, gid, 0o550)
    _secure_tree(_PREVIOUS_ROOT, gid)
    raw = _regular(_PREVIOUS_ROOT / _MANIFEST, 0, gid, 0o440)
    if _hash(raw) != PREVIOUS_MANIFEST_SHA:
        _deny("PREVIOUS_MANIFEST_DRIFT")
    meta = json.loads(raw)
    blobs = _source_blobs(stage, _inventory(stage, PREVIOUS), PREVIOUS)
    if (
        meta.get("source_commit") != PREVIOUS
        or meta.get("producer_commit") != PRODUCER
        or meta.get("source_sha256") != {p: _hash(b) for p, b in blobs.items()}
        or meta.get("unit_sha256") != OLD_UNIT_SHA
        or _regular(_PREVIOUS_ROOT / "pinned_observer.service", 0, gid, 0o440) != old
        or _regular(_PREVIOUS_ROOT / "COMPONENT_INSTALLED_COMMIT", 0, gid, 0o440).strip()
        != PREVIOUS.encode()
        or _regular(_PREVIOUS_ROOT / "INSTALLED_COMMIT", 0, gid, 0o440).strip() != PREVIOUS.encode()
        or any(_regular(_PREVIOUS_ROOT / p, 0, gid, 0o440) != b for p, b in blobs.items())
    ):
        _deny("PREVIOUS_COMPONENT_BYTES_DRIFT")
    actual = {
        p.relative_to(_PREVIOUS_ROOT).as_posix()
        for p in _PREVIOUS_ROOT.rglob("*")
        if (p.is_file() or p.is_symlink()) and ".venv" not in p.relative_to(_PREVIOUS_ROOT).parts
    }
    if actual != set(blobs) | {
        _MANIFEST,
        "COMPONENT_INSTALLED_COMMIT",
        "INSTALLED_COMMIT",
        "pinned_observer.service",
    }:
        _deny("PREVIOUS_COMPONENT_CLOSURE_DRIFT")
    _dependency(deps, blobs[_LOCK], _PREVIOUS_ROOT / ".venv")
    return blobs


def _stage(stage: Any, deps: Any, seal: dict[str, Any], old: bytes) -> dict[str, Any]:
    gid = grp.getgrnam("cripta").gr_gid
    previous = _previous(stage, deps, old)
    expected = _inventory(stage)
    blobs = _source_blobs(stage, expected)
    for path in _ABI:
        if stage._git_read("show", PRODUCER + ":" + path) != stage._git_read(
            "show", PAYLOAD + ":" + path
        ):
            _deny("PRODUCER_ABI_DRIFT")
    if blobs[_UNIT_SOURCE] != previous[_UNIT_SOURCE]:
        _deny("SOURCE_UNIT_BYTES_DRIFT")
    delta = {p for p in set(previous) | set(blobs) if previous.get(p) != blobs.get(p)}
    if delta != {
        "operations/monitoring/r06_pg_only_entry.py",
        "src/bybit_workbench/market_data/entry_publication_reader.py",
    }:
        _deny("OBSERVER_EXECUTABLE_SCOPE_DRIFT")
    unit = build_unit(old)
    _dependency(deps, blobs[_LOCK], _DEPENDENCY / ".venv")
    meta = {
        "schema": "ENTRY_OBSERVER_GAP_COMPONENT_865_V1",
        "component": "ENTRY_OBSERVER",
        "previous_component_commit": PREVIOUS,
        "previous_manifest_sha256": PREVIOUS_MANIFEST_SHA,
        "source_commit": PAYLOAD,
        "producer_commit": PRODUCER,
        "controller_commit": seal["main"],
        "candidate_receipt_sha256": seal["candidate_receipt_sha256"],
        "source_sha256": {p: _hash(b) for p, b in blobs.items()},
        "dependency_lock_sha256": _hash(blobs[_LOCK]),
        "venv_fingerprint": _DEP_FINGERPRINT,
        "unit_sha256": _hash(unit),
        "rollback_unit_sha256": OLD_UNIT_SHA,
        "migrations": "NONE",
    }
    pending = _ROOT.with_name(".pending-" + PAYLOAD)
    if pending.exists() or pending.is_symlink():
        _deny("PREVIOUS_STAGING_OUTCOME_UNKNOWN")
    if _ROOT.is_symlink():
        _deny("ARTIFACT_ROOT_SYMLINK")
    if not _ROOT.exists():
        pending.mkdir(mode=0o750)
        for rel, raw in blobs.items():
            p = pending / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)
        (pending / "COMPONENT_INSTALLED_COMMIT").write_text(PAYLOAD + "\n", encoding="ascii")
        (pending / "INSTALLED_COMMIT").write_text(PAYLOAD + "\n", encoding="ascii")
        (pending / "pinned_observer.service").write_bytes(unit)
        (pending / _MANIFEST).write_text(json.dumps(meta, sort_keys=True) + "\n")
        shutil.copytree(_DEPENDENCY / ".venv", pending / ".venv", symlinks=True)
        for p in (pending, *pending.rglob("*")):
            os.chown(p, 0, gid, follow_symlinks=False)
            if not p.is_symlink() and ".venv" not in p.relative_to(pending).parts:
                os.chmod(p, 0o550 if p.is_dir() else 0o440)
        _dependency(deps, blobs[_LOCK], pending / ".venv")
        _secure_tree(pending, gid)
        pending.rename(_ROOT)
        fd = os.open(_ROOT.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    _directory(_ROOT, gid, 0o550)
    _secure_tree(_ROOT, gid)
    actual = {
        p.relative_to(_ROOT).as_posix()
        for p in _ROOT.rglob("*")
        if (p.is_file() or p.is_symlink()) and ".venv" not in p.relative_to(_ROOT).parts
    }
    if actual != set(blobs) | {
        _MANIFEST,
        "COMPONENT_INSTALLED_COMMIT",
        "INSTALLED_COMMIT",
        "pinned_observer.service",
    }:
        _deny("STAGED_CLOSURE_DRIFT")
    if (
        json.loads((_ROOT / _MANIFEST).read_bytes()) != meta
        or any((_ROOT / p).read_bytes() != raw for p, raw in blobs.items())
        or (_ROOT / "pinned_observer.service").read_bytes() != unit
        or (_ROOT / "COMPONENT_INSTALLED_COMMIT").read_text().strip() != PAYLOAD
        or (_ROOT / "INSTALLED_COMMIT").read_text().strip() != PAYLOAD
    ):
        _deny("STAGED_BYTES_DRIFT")
    _dependency(deps, blobs[_LOCK], _ROOT / ".venv")
    return meta


def _probe(rail: Any, program: str, *, candidate: bool = False) -> dict[str, Any]:
    root = _ROOT if candidate else _LEGACY_ROOT
    try:
        proc = subprocess.run(
            (
                "/usr/sbin/runuser",
                "-u",
                "cripta",
                "--",
                "/usr/bin/env",
                "PYTHONDONTWRITEBYTECODE=1",
                "PYTHONPATH=" + str(root / "src") + ":" + str(root),
                str(root / ".venv/bin/python"),
                "-B",
                "-c",
                program,
            ),
            capture_output=True,
            text=True,
            timeout=45,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ENTRY_OBSERVER_865_READ_ONLY_PROBE_TIMEOUT") from exc
    if proc.returncode:
        # Preserve typed, sanitized code only; no raw database/credentials.
        codes = re.findall(
            r"(?:R06|P90|NATIVE_SOURCE|ENTRY_PUBLICATION)_[A-Z0-9_]{3,120}", proc.stderr
        )
        _deny("READ_ONLY_PROBE_FAILED:" + (codes[-1] if codes else "UNCLASSIFIED"))
    result = json.loads(proc.stdout)
    if not isinstance(result, dict):
        _deny("PG_PROBE_INVALID")
    return result


_CANDIDATE_PROBE = r"""
import json,sys,time
from pathlib import Path
from datetime import datetime,UTC,timedelta
import psycopg,websocket
from operations.monitoring import universal_entry_shadow,r06_pg_only_entry
from operations.monitoring.r06_fresh_entry_boundary import _require_no_exposure_or_requests
from bybit_workbench.market_data.entry_publication_reader import (
    ObserverPublicationPending,ClosedRefTemporarilyUnavailable,
)
from bybit_workbench.universal_entry.p90l90_scoped_native_source import (
    verify_native_producer_code_compatibility,
)
root=Path(sys.prefix).parent
for module in (psycopg,websocket,universal_entry_shadow,r06_pg_only_entry):
    if not Path(module.__file__).resolve().is_relative_to(root):
        raise RuntimeError("IMPORT_ROOT_DRIFT")
loaded=(root/"COMPONENT_INSTALLED_COMMIT").read_text().strip()
producer="b41a00ebd84d1b9d46a8d35e8766c90600192992"
session=__PINNED_SOURCE_SESSION__
assert verify_native_producer_code_compatibility(
    source_checkout=Path("/srv/cripta/source_checkout"),
    claimed_producer_commit=producer,loaded_consumer_commit=loaded)==frozenset((producer,))
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
        autocommit=True,
        options="-c default_transaction_read_only=on -c statement_timeout=20000") as c:
    _require_no_exposure_or_requests(c)
    bundles=r06_pg_only_entry._bundles(c)
    deadline=time.monotonic()+30
    rejected=0
    while time.monotonic()<deadline:
        try:
            pin,history,accepted=r06_pg_only_entry._one_pin(
                c,at=datetime.now(UTC),loaded=loaded,publication_wait_deadline=deadline,
                expected_session=session,expected_producer=producer)
            now=datetime.now(UTC)
            if now-pin.as_of_second>timedelta(seconds=5):
                raise ObserverPublicationPending(
                    pin.publication_id,pin.source_session_id,
                    producer_release_commit=pin.producer_release_commit,
                    publication_as_of=pin.as_of_second,observed_at=now,max_age=timedelta(seconds=5))
        except ObserverPublicationPending as exc:
            if (exc.source_session_id!=session or exc.producer_release_commit!=producer
                    or type(exc.publication_id) is not int or exc.publication_id<max(1,rejected)
                    or exc.max_age!=timedelta(seconds=5) or exc.publication_as_of is None
                    or exc.observed_at is None
                    or exc.observed_at-exc.publication_as_of<=timedelta(seconds=5)):
                raise
            rejected=exc.publication_id
        except ClosedRefTemporarilyUnavailable as exc:
            if not exc.diagnostics or any(d.source_session_id!=session for d in exc.diagnostics):
                raise
            rejected=max(rejected,*(d.publication_id for d in exc.diagnostics))
        else:
            if (pin.source_session_id!=session or pin.producer_release_commit!=producer
                    or not timedelta(0)<=now-pin.as_of_second<=timedelta(seconds=5)):
                raise RuntimeError("R06_CANDIDATE_PUBLICATION_IDENTITY")
            if pin.publication_id>rejected and time.monotonic()<deadline:
                break
        time.sleep(min(0.25,max(0,deadline-time.monotonic())))
    else:
        raise RuntimeError("R06_CANDIDATE_PUBLICATION_WAIT_EXPIRED")
    assert len(bundles)==2 and len(history)==5 and producer in accepted
    print(json.dumps({"source_commit":loaded,"producer":producer,"session":pin.source_session_id,
        "publication":pin.publication_id,"bundles":len(bundles),"symbols":sorted(history),"libpq":psycopg.pq.version()}))
"""
_DB_PROBE = r'''
import hashlib,json,psycopg
from psycopg.rows import dict_row
def digest(x):
    return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(",",":")).encode()).hexdigest()
session=__PINNED_SOURCE_SESSION__
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    options="-c default_transaction_read_only=on -c statement_timeout=7000",
    row_factory=dict_row) as c:
    c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    c.execute("SET LOCAL TIME ZONE 'UTC'")
    def scalar(sql, params=()):
        return next(iter(c.execute(sql,params).fetchone().values()))
    def docs(sql, params=()):
        return [next(iter(r.values())) for r in c.execute(sql,params).fetchall()]
    def cursors(items):
        for row in items:
            row["causal_state_sha256"]=digest(row.pop("causal_state"))
        return items
    assert scalar("SELECT current_user")=="cripta" and scalar("SHOW transaction_read_only")=="on"
    source=c.execute("""SELECT source_session_id,producer_release_commit,state
        FROM analytics.native_public_trade_source_sessions
        WHERE market_source_id='ms-bybit-mainnet-public-v1' AND state='ACTIVE'""").fetchall()
    if len(source)!=1: raise RuntimeError("R06_ACTIVE_SOURCE_UNVERIFIED")
    prior=cursors(docs("""SELECT DISTINCT ON (c.strategy_id)
        to_jsonb(c)||jsonb_build_object('source_state',s.state,'ended_at',s.ended_at) AS row
        FROM strategy_entry.p90_scoped_native_consumer_checkpoints c
        JOIN analytics.native_public_trade_source_sessions s
            ON s.source_session_id=c.source_session_id
        WHERE c.source_session_id<>%s
        ORDER BY c.strategy_id,c.bootstrap_source_at DESC,c.last_publication_id DESC""",(session,)))
    rows=cursors(docs("""SELECT to_jsonb(c)
        FROM strategy_entry.p90_scoped_native_consumer_checkpoints c
        WHERE source_session_id=%s ORDER BY strategy_id""",(session,)))
    transitions=docs("""SELECT to_jsonb(t) FROM strategy_entry.p90_r06_fresh_epoch_transitions t
        WHERE source_session_id=%s ORDER BY strategy_id""",(session,))
    history={}
    for label,table in (("checkpoints","p90_scoped_native_consumer_checkpoints"),
                        ("transitions","p90_r06_fresh_epoch_transitions"),
                        ("bridges","p90_r06_checkpoint_release_bridges")):
        sql=("SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text)::text,'[]') "
             "FROM strategy_entry."+table+" t")
        args=()
        if label!="bridges": sql+=" WHERE source_session_id<>%s"; args=(session,)
        history[label]=hashlib.sha256(scalar(sql,args).encode()).hexdigest()
    counts={t:scalar("SELECT count(*) FROM "+t) for t in (
        "strategy_entry.execution_requests","strategy_entry.execution_dispatches",
        "strategy_exit.execution_requests","strategy_exit.execution_dispatches","runtime.trade_commands")}
    gate=scalar("SELECT enabled FROM control.execution_gates WHERE mode='mainnet'")
    if type(gate) not in (bool,int) or gate not in (0,1): raise RuntimeError("R06_GATE_INVALID")
    financial={"mainnet":int(gate)}
    for key,sql in (
        ("permissions","SELECT count(*) FROM strategy_entry.execution_permissions "
         "WHERE enabled=true"),
        ("arms","SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'"),
        ("account_arms","SELECT count(*) FROM control.account_live_arm_sessions "
         "WHERE state='ACTIVE'"),
        ("queued","SELECT count(*) FROM runtime.trade_commands WHERE state='queued'"),
        ("running","SELECT count(*) FROM runtime.trade_commands WHERE state='running'")):
        financial[key]=scalar(sql)
    owners=docs("""SELECT pid FROM pg_locks WHERE locktype='advisory'
        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND classid=((hashtext('R06_P90_PG_ONLY_ENTRY_DECISION_OWNER')::bigint>>32)&4294967295)::oid
        AND objid=(hashtext('R06_P90_PG_ONLY_ENTRY_DECISION_OWNER')::bigint&4294967295)::oid
        AND objsubid=1 AND mode='ExclusiveLock' AND granted ORDER BY pid""")
    regs=docs("""SELECT to_jsonb(r) FROM strategy_entry.p90l90_real_source_release_compatibility r
        WHERE epoch_id IN (SELECT epoch_id FROM strategy_entry.p90l90_real_source_epochs
                           WHERE status='ACTIVE')
        ORDER BY loaded_commit""")
    registrations=[[r["loaded_commit"],r["consumer_digest"],digest(r)] for r in regs]
    scopes={"p90l90_legacy_main_ltc_inj":("LTCUSDT","INJUSDT"),
            "p90l90_legacy_sub_dot_arb_apt":("DOTUSDT","ARBUSDT","APTUSDT")}
    boundaries={"5":[],"15":[]}
    for row in rows:
        ref=c.execute("""SELECT closed_instrument_refs,closed_instrument_coverage
            FROM analytics.market_publications WHERE publication_id=%s
            AND source_session_id=%s AND producer_release_commit=%s""",
            (row["last_publication_id"],row["source_session_id"],row["producer_release_commit"])).fetchone()
        if ref is None: raise RuntimeError("R06_CHECKPOINT_PUBLICATION_UNAVAILABLE")
        for sym in scopes[row["strategy_id"]]:
            inst="inst-bybit-linear-"+sym.lower()
            for tf in boundaries:
                r=ref["closed_instrument_refs"][inst][tf]
                q=ref["closed_instrument_coverage"][inst][tf]
                if (r["instrument_id"]!=inst or r["external_symbol"]!=sym
                        or r["product_category"]!="LINEAR"
                        or r["timeframe"]!=tf or r["market_source_id"]!="ms-bybit-mainnet-public-v1"
                        or q["status"] not in ("LAST_CLOSED_OBSERVED_WINDOW_UNVERIFIED","READY")):
                    raise RuntimeError("R06_CHECKPOINT_CLOSED_REF_UNVERIFIED")
                boundaries[tf].append(r["closed_at"])
    print(json.dumps({"source":list(source[0].values()),"prior":prior,"rows":rows,
        "transitions":transitions,"history":history,"registrations":registrations,
        "counts":counts,"financial":financial,"owner_count":len(owners),"observer_locks":len(owners),
        "owner_pids":owners,"boundaries":{tf:min(v) for tf,v in boundaries.items() if len(v)==5}}))
'''


_REGISTRATION_PROGRAM = r"""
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
old="bcfeb2860e88deb38e0fa113ef136901459b8f4a"
new="778cf8c58ffef71e1870f0b845f586cf0c5af37c"
targets=((new,owner/"releases"/new),)
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
        options="-c statement_timeout=20000 -c lock_timeout=3000") as c:
    with c.transaction():
        c.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ WRITE")
        _require_no_exposure_or_requests(c)
        for sql in ("SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'",
                    "SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'",
                    "SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled=true",
                    "SELECT count(*) FROM runtime.trade_commands "
                    "WHERE state IN ('queued','running')"):
            if c.execute(sql).fetchone()!=(0,): raise RuntimeError("R06_REGISTRATION_GATE_DRIFT")
        rows=c.execute("SELECT epoch_id FROM strategy_entry.p90l90_real_source_epochs "
                       "WHERE status='ACTIVE'").fetchall()
        if len(rows)!=1: raise RuntimeError("R06_REGISTRATION_EPOCH_UNVERIFIED")
        epoch=rows[0][0]
        bundles=_bundles(c)
        previous=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=old,bundles=bundles)
        if old not in previous.approved_producers:
            raise RuntimeError("R06_PREVIOUS_REGISTRATION_UNVERIFIED")
        for commit,root in targets:
            try:
                identity=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=commit,bundles=bundles)
            except P90RealSourceCompatibilityUnverified as exc:
                if str(exc)!="P90_REAL_SOURCE_COMPATIBILITY_RELEASE_NOT_REGISTERED": raise
                register_real_source_compatibility(c,epoch_id=epoch,loaded_commit=commit,
                    bundles=bundles,current_root=root,
                    origin_git_checkout=Path("/srv/cripta/source_checkout"))
                identity=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=commit,bundles=bundles)
            else:
                raise RuntimeError("R06_NEW_REGISTRATION_ALREADY_EXISTS")
            if commit not in identity.approved_producers:
                raise RuntimeError("R06_REGISTRATION_NOT_APPROVED")
        identity=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=new,bundles=bundles)
        if old not in identity.approved_producers:
            raise RuntimeError("R06_REGISTRATION_PREVIOUS_NOT_APPROVED")
print(json.dumps({"state":"OBSERVER_GAP_NEW_RELEASE_COMPATIBILITY_VERIFIED","previous":old,
                  "target":new,"financial_mutation":False}))
"""


def _register() -> dict[str, Any]:
    proc = subprocess.run(
        (
            "/usr/sbin/runuser",
            "-u",
            "cripta",
            "--",
            "/usr/bin/env",
            "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONPATH=" + str(_ROOT / "src") + ":" + str(_ROOT),
            str(_ROOT / ".venv/bin/python"),
            "-B",
            "-c",
            _REGISTRATION_PROGRAM,
        ),
        capture_output=True,
        text=True,
        timeout=120,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
    )
    if proc.returncode:
        codes = re.findall(r"(?:R06|P90)_[A-Z0-9_]{3,120}", proc.stderr)
        _deny("REGISTRATION_FAILED:" + (codes[-1] if codes else "UNCLASSIFIED"))
    result = json.loads(proc.stdout)
    if result != {
        "state": "OBSERVER_GAP_NEW_RELEASE_COMPATIBILITY_VERIFIED",
        "previous": PREVIOUS,
        "target": PAYLOAD,
        "financial_mutation": False,
    }:
        _deny("REGISTRATION_READBACK_UNVERIFIED")
    return dict(result)


def _candidate_ready(rail: Any) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", SOURCE_SESSION):
        _deny("SOURCE_PIN_MISSING")
    program = _CANDIDATE_PROBE.replace("__PINNED_SOURCE_SESSION__", json.dumps(SOURCE_SESSION))
    return _probe(rail, program, candidate=True)


def _source(rail: Any) -> dict[str, Any]:
    state = _probe(rail, rail._SOURCE_PROBE)
    unit = rail._systemd_state("cripta-native-public-trade-source.service")
    if (
        unit != {"pid": SOURCE_PID, "restarts": 0, "active": "active", "sub": "running"}
        or state.get("state") != "ACTIVE"
        or state.get("session") != SOURCE_SESSION
        or not rail._five_cursors_ready(
            state, {"session": SOURCE_SESSION}, PRODUCER, datetime.now(UTC)
        )
        or any(state.get(k) != 0 for k in ("gate", "permissions", "arms", "account_arms"))
    ):
        _deny("MARKETSOURCE_OR_FINANCIAL_GATES_DRIFT")
    return state


def _neighbors(rail: Any) -> dict[str, Any]:
    states = {name: state for name, state in rail._neighbors().items() if name != _UNIT}
    for name in (
        "cripta-dashboard.service",
        "cripta-lifecycle-account@ta-853ac5fcd58185697396d33cd57459fa.service",
        "cripta-account-position@ta-853ac5fcd58185697396d33cd57459fa.service",
        "cripta-runtime-recovery-supervisor.service",
    ):
        states[name] = rail._systemd_state(name)
    return states


def _signed(rail: Any) -> dict[str, Any]:
    signed = rail._signed_snapshot()
    rail._verify_signed_equal(signed, signed)
    if signed.get("account_position_counts") != {"MAIN": 0, "SUB": 0}:
        _deny("SIGNED_EXPOSURE_NOT_FLAT")
    return dict(signed)


def _global() -> dict[str, str]:
    if (
        _GLOBAL.read_text().strip() != LEGACY
        or Path("/srv/cripta/runtime/current").resolve() != _LEGACY_ROOT
    ):
        _deny("LEGACY_GLOBAL_IDENTITY_DRIFT")
    return {str(p): _hash(p.read_bytes()) for p in (_GLOBAL, _GLOBAL_ENV, _OLD_ENV)}


def _event(phase: str, **data: Any) -> None:
    fd = os.open(_JOURNAL, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o600:
            _deny("JOURNAL_OWNER_DRIFT")
        os.write(
            fd,
            (
                json.dumps(
                    {"phase": phase, "at": datetime.now(UTC).isoformat(), **data}, sort_keys=True
                )
                + "\n"
            ).encode(),
        )
        os.fsync(fd)
    finally:
        os.close(fd)


def _replace_unit(new: bytes) -> None:
    temporary = _UNIT_PATH.with_name(".entry-observer-865-" + PAYLOAD + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        os.write(fd, new)
        os.fchown(fd, 0, 0)
        os.fchmod(fd, 0o644)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(temporary, _UNIT_PATH)
    fd = os.open(_UNIT_PATH.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _process_ticks(pid: int) -> int:
    fields = (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    if fields[0] in {"Z", "X", "x"}:
        _deny("OBSERVER_PROCESS_EXITED")
    return int(fields[19])


def _startup_unit_state(rail: Any, deadline: float) -> dict[str, Any]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        _deny("OBSERVER_EXEC_IDENTITY_TIMEOUT")
    try:
        raw = rail._command(
            "/usr/bin/systemctl",
            "show",
            _UNIT,
            "-p",
            "MainPID",
            "-p",
            "NRestarts",
            "-p",
            "ActiveState",
            "-p",
            "SubState",
            timeout=remaining,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ENTRY_OBSERVER_865_OBSERVER_EXEC_IDENTITY_TIMEOUT") from exc
    fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    try:
        return {
            "pid": int(fields["MainPID"]),
            "restarts": int(fields["NRestarts"]),
            "active": fields["ActiveState"],
            "sub": fields["SubState"],
        }
    except (ValueError, KeyError) as exc:
        raise RuntimeError("ENTRY_OBSERVER_865_OBSERVER_SYSTEMD_IDENTITY_INVALID") from exc


def _unit_pid(rail: Any, deadline: float | None = None) -> int:
    state = rail._systemd_state(_UNIT) if deadline is None else _startup_unit_state(rail, deadline)
    if (
        state["active"] != "active"
        or state["sub"] != "running"
        or state["restarts"] != 0
        or state["pid"] <= 0
    ):
        _event(
            "EXEC_IDENTITY_REJECTED",
            predicate="unit_active_running_zero_restarts",
            pid=state["pid"],
            restarts=state["restarts"],
            active=state["active"],
            sub=state["sub"],
        )
        _deny("OBSERVER_PROCESS_NOT_STABLE")
    return int(state["pid"])


def _pidfd(pid: int) -> int | None:
    if not hasattr(os, "pidfd_open"):
        return None
    try:
        return os.pidfd_open(pid, 0)
    except OSError as exc:
        if exc.errno in (errno.ENOSYS, errno.EINVAL):
            return None
        raise


def _check_process(
    rail: Any, pid: int, ticks: int, fd: int | None, deadline: float | None = None
) -> None:
    current = _unit_pid(rail, deadline)
    if current != pid:
        _event(
            "EXEC_IDENTITY_REJECTED",
            predicate="pid",
            pid=pid,
            start_ticks=ticks,
            observed_pid=current,
        )
        _deny("OBSERVER_PID_CHANGED")
    try:
        if fd is not None:
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            if poller.poll(0):
                _deny("OBSERVER_PROCESS_EXITED")
        observed = _process_ticks(pid)
    except (OSError, RuntimeError) as exc:
        _event("EXEC_IDENTITY_REJECTED", predicate="process_alive", pid=pid, start_ticks=ticks)
        raise RuntimeError("ENTRY_OBSERVER_865_OBSERVER_PROCESS_EXITED") from exc
    if observed != ticks:
        _event(
            "EXEC_IDENTITY_REJECTED",
            predicate="start_ticks",
            pid=pid,
            start_ticks=ticks,
            observed_start_ticks=observed,
        )
        _deny("OBSERVER_START_TICKS_CHANGED")


def _identity_sample(pid: int, ticks: int, elapsed: float) -> dict[str, Any]:
    proc = Path("/proc") / str(pid)
    expected_argv = [str(_ROOT / ".venv/bin/python").encode(), b"-B", str(_ROOT / _ENTRY).encode()]
    expected_env = {
        b"CRIPTA_RELEASE_COMMIT": PAYLOAD.encode(),
        b"CRIPTA_R06_PG_ONLY": b"ENABLED",
        b"CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT": str(_ROOT).encode(),
    }
    sample: dict[str, Any] = {
        "pid": pid,
        "start_ticks": ticks,
        "elapsed_ms": round(elapsed * 1000, 3),
        "cwd": None,
        "exe": None,
        "cmdline_sha256": None,
        "argv_match": False,
        "argv_elements_present": [False] * 3,
        "expected_environment": {k.decode(): False for k in expected_env},
    }
    try:
        sample["cwd"] = os.readlink(proc / "cwd")
        sample["exe"] = os.readlink(proc / "exe")
        raw = (proc / "cmdline").read_bytes()
        argv = raw.rstrip(b"\0").split(b"\0")
        sample["cmdline_sha256"] = _hash(raw)
        sample["argv_match"] = argv == expected_argv
        sample["argv_elements_present"] = [arg in argv for arg in expected_argv]
        env = (proc / "environ").read_bytes().split(b"\0")
        for key, value in expected_env.items():
            matches = [x for x in env if x.startswith(key + b"=")]
            sample["expected_environment"][key.decode()] = matches == [key + b"=" + value]
    except OSError as exc:
        # A transient pre-exec procfs read failure does not authenticate
        # anything; the surrounding PID/start-time checks still fail closed.
        sample["proc_read_errno"] = exc.errno
    sample["verified"] = (
        sample["cwd"] == str(_ROOT)
        and sample["exe"] == str((_ROOT / ".venv/bin/python").resolve())
        and sample["argv_match"]
        and all(sample["expected_environment"].values())
        and "proc_read_errno" not in sample
    )
    return sample


def _converge(rail: Any) -> tuple[int, int, int | None]:
    started = time.monotonic()
    deadline = started + _EXEC_WAIT_SECONDS
    sample: dict[str, Any] = {
        "pid": None,
        "start_ticks": None,
        "cwd": None,
        "exe": None,
        "cmdline_sha256": None,
        "argv_elements_present": [False] * 3,
        "expected_environment": {},
    }
    fd = None
    accepted = False
    consecutive = 0
    try:
        pid = _unit_pid(rail, deadline)
        sample["pid"] = pid
        ticks = _process_ticks(pid)
        sample["start_ticks"] = ticks
        fd = _pidfd(pid)
        while True:
            _check_process(rail, pid, ticks, fd, deadline)
            sample = _identity_sample(pid, ticks, time.monotonic() - started)
            _check_process(rail, pid, ticks, fd, deadline)
            elapsed = time.monotonic() - started
            sample["elapsed_ms"] = round(elapsed * 1000, 3)
            if time.monotonic() >= deadline:
                _deny("OBSERVER_EXEC_IDENTITY_TIMEOUT")
            if sample["verified"]:
                consecutive += 1
                if consecutive == 2:
                    _event("EXEC_IDENTITY_VERIFIED", **sample, pidfd_held=fd is not None)
                    accepted = True
                    return pid, ticks, fd
            else:
                consecutive = 0
                _event("WAITING_FOR_EXEC_IDENTITY", **sample)
            time.sleep(min(_EXEC_POLL_SECONDS, max(0, deadline - time.monotonic())))
    except Exception as exc:
        sample["elapsed_ms"] = round((time.monotonic() - started) * 1000, 3)
        timed_out = str(exc) == "ENTRY_OBSERVER_865_OBSERVER_EXEC_IDENTITY_TIMEOUT"
        code = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        if not re.fullmatch(r"(?:ENTRY_OBSERVER_865_[A-Z0-9_]+|[A-Za-z]+Error)", code):
            code = "UNCLASSIFIED"
        _event(
            "EXEC_IDENTITY_TIMEOUT" if timed_out else "EXEC_HANDSHAKE_FAILED",
            **sample,
            failure_code=code,
        )
        raise
    finally:
        if not accepted and fd is not None:
            os.close(fd)


def _loaded(rail: Any, identity: tuple[int, int, int | None]) -> int:
    pid, ticks, fd = identity
    _check_process(rail, pid, ticks, fd)
    sample = _identity_sample(pid, ticks, 0)
    _check_process(rail, pid, ticks, fd)
    if not sample["verified"]:
        _event("EXEC_IDENTITY_REJECTED", **sample)
        _deny("OBSERVER_LOADED_IDENTITY_DRIFT")
    return pid


def _ready_status(status: dict[str, Any]) -> bool:
    if (
        status.get("source_commit") != PAYLOAD
        or status.get("observer_epoch_id") != SOURCE_SESSION
        or status.get("active_strategies") != 2
        or set(status.get("symbols", [])) != _SYMBOLS
        or status.get("trading_effect") != "NONE"
    ):
        _deny("OBSERVER_STATUS_IDENTITY_DRIFT")
    stamp = datetime.fromisoformat(status["updated_at"])
    if not timedelta(0) <= datetime.now(UTC) - stamp <= timedelta(seconds=20):
        _deny("OBSERVER_STATUS_STALE")
    state = status.get("state")
    if status.get("reason") == "R06_PUBLICATION_AGE_WAIT":
        _GAP.publication_age_wait(
            status,
            session=SOURCE_SESSION,
            producer=PRODUCER,
            payload=PAYLOAD,
            now=datetime.now(UTC),
        )
        return False
    if state == "R06_PG_NO_ORDER_SOURCE_ONLY" and status.get("observer_ready") is True:
        return True
    if state == "DEGRADED_WAITING_CLOSED_REF" and status.get("observer_ready") is False:
        sensor = status.get("sensor_status", {})
        evidence = sensor.get("closed_ref_wait", {})
        if (
            sensor.get("financial_ready") is not False
            or evidence.get("source_session_id") != SOURCE_SESSION
            or evidence.get("coverage_status") not in ("STALE", "MISSING_OR_STALE")
            or evidence.get("predicate")
            not in ("confirmed_closed_ref_stale", "confirmed_closed_ref_missing")
            or not 0 <= evidence.get("wait_elapsed_seconds", 999) < 30
            or not 0 < evidence.get("first_publication_id", 0) <= evidence.get("publication_id", 0)
        ):
            _deny("CLOSED_REF_DEGRADED_EVIDENCE_INVALID")
        return False
    if (
        state == "R06_PG_NO_ORDER_DEGRADED"
        and status.get("observer_ready") is False
        and status.get("reason") == "R06_DISPATCH_PIN_EXPIRED"
    ):
        sensor = status.get("sensor_status", {})
        evidence = sensor.get("expired_pin", {})
        if (
            sensor.get("financial_ready") is not False
            or evidence.get("source_session_id") != SOURCE_SESSION
            or evidence.get("producer_release_commit") != PRODUCER
            or type(evidence.get("publication_id")) is not int
            or evidence["publication_id"] < 1
            or evidence.get("max_age_seconds") != 5
            or not isinstance(evidence.get("age_seconds"), (float, int))
            or evidence["age_seconds"] <= 5
        ):
            _deny("DISPATCH_PIN_DEGRADED_EVIDENCE_INVALID")
        observed = datetime.fromisoformat(evidence["observed_at"])
        pinned = datetime.fromisoformat(evidence["as_of_second"])
        if (
            observed.utcoffset() != timedelta(0)
            or pinned.utcoffset() != timedelta(0)
            or (observed - pinned).total_seconds() != evidence["age_seconds"]
        ):
            _deny("DISPATCH_PIN_DEGRADED_AGE_INVALID")
        return False
    _deny("OBSERVER_TERMINAL_OR_UNKNOWN_STATUS")
    return False


def _closed_ref_events(log: str) -> dict[str, Any]:
    waiting: dict[int, dict[str, Any]] = {}
    recovered = []
    for line in log.splitlines():
        if "R06_CLOSED_REF_EVENT " not in line:
            continue
        e = json.loads(line.split("R06_CLOSED_REF_EVENT ", 1)[1])
        if e.get("event") not in ("WAIT_STARTED", "WAIT_RECOVERED"):
            _deny("CLOSED_REF_TERMINAL_EVENT")
        identity = e["first_publication_id"]
        if e.get("source_session_id") != SOURCE_SESSION:
            _deny("CLOSED_REF_EVENT_EPOCH_DRIFT")
        if e["event"] == "WAIT_STARTED":
            if identity in waiting:
                _deny("DUPLICATE_CLOSED_REF_WAIT")
            waiting[identity] = e
        elif e["event"] == "WAIT_RECOVERED":
            if (
                identity not in waiting
                or not 0 <= e["wait_elapsed_seconds"] < 30
                or e["recovery_publication_id"] <= e["publication_id"]
            ):
                _deny("CLOSED_REF_RECOVERY_EVENT_INVALID")
            waiting.pop(identity)
            recovered.append(
                {
                    "first_publication_id": identity,
                    "recovery_publication_id": e["recovery_publication_id"],
                    "seconds": e["wait_elapsed_seconds"],
                }
            )
        else:
            _deny("CLOSED_REF_TERMINAL_EVENT")
    if waiting:
        _deny("CLOSED_REF_WAIT_STILL_PENDING")
    return {
        "natural_recoveries": recovered,
        "natural_recovery_path": "PASS" if recovered else "NOT_EXERCISED",
    }


def _check_financial(financial: dict[str, Any]) -> str | None:
    if type(financial.get("mainnet")) is not int or financial["mainnet"] != 0:
        return "FINANCIAL_MAINNET"
    for key in ("permissions", "arms", "account_arms", "queued", "running"):
        if type(financial.get(key)) is not int or financial[key] != 0:
            return "FINANCIAL_" + key.upper()
    return None


def _advisory_process_identity(pid: int) -> dict[str, Any]:
    proc = Path("/proc") / str(pid)
    try:
        ticks = _process_ticks(pid)
        cwd = Path(os.readlink(proc / "cwd"))
        argv = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        env = (proc / "environ").read_bytes().split(b"\0")
        claimed = [
            item.split(b"=", 1)[1] for item in env if item.startswith(b"CRIPTA_RELEASE_COMMIT=")
        ]
        root = cwd if cwd.parent.name == "releases" and _SHA.fullmatch(cwd.name) else None
        verified = (
            root is not None
            and root.parent == _OWNER / "releases"
            and argv
            == [str(root / ".venv/bin/python").encode(), b"-B", str(root / _ENTRY).encode()]
            and claimed == [root.name.encode()]
            and [item for item in env if item.startswith(b"CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT=")]
            == [b"CRIPTA_ENTRY_OBSERVER_COMPONENT_ROOT=" + str(root).encode()]
            and os.readlink(proc / "exe") == str((root / ".venv/bin/python").resolve())
            and _process_ticks(pid) == ticks
        )
        return {
            "pid": pid,
            "start_ticks": ticks,
            "commit": root.name if verified and root is not None else None,
        }
    except (OSError, RuntimeError, ValueError, IndexError):
        return {"pid": pid, "start_ticks": None, "commit": None}


def _socket_owners(backend_pids: list[int]) -> list[dict[str, Any]]:
    # Bind the actual PostgreSQL backend to its reciprocal UNIX socket peer.
    if not backend_pids:
        return []
    raw = subprocess.check_output(["/usr/bin/ss", "-xnpH"], text=True, timeout=5)
    sockets: dict[str, tuple[str, str, list[int]]] = {}
    for line in raw.splitlines():
        fields = line.split(None, 8)
        if len(fields) == 9 and fields[1] == "ESTAB":
            sockets[fields[5]] = (
                fields[4],
                fields[7],
                [int(p) for p in re.findall(r"pid=(\d+)", fields[8])],
            )
    owners = []
    for backend in backend_pids:
        peers = {
            client
            for inode, (path, peer, pids) in sockets.items()
            if path == "/var/run/postgresql/.s.PGSQL.5432"
            and backend in pids
            and peer in sockets
            and sockets[peer][1] == inode
            for client in sockets[peer][2]
        }
        process = (
            _advisory_process_identity(next(iter(peers)))
            if len(peers) == 1
            else {"pid": None, "start_ticks": None, "commit": None}
        )
        owners.append({"backend_pid": backend, **process})
    return owners


_SIGNED_FLAT_PROGRAM = r"""
import json
from datetime import datetime,UTC
from bybit_workbench.gateway_release_probe import ACCOUNTS
from bybit_workbench.universal_exit.p90l90_real_private_ipc import P90PrivateProofClient
result={}
for label,(account,connector) in ACCOUNTS.items():
    try:
        p=P90PrivateProofClient(account=account,connector=connector).read_flat_account()
        fresh=0 <= (datetime.now(UTC)-p.observed_at).total_seconds() <= 15
        verified=(p.trading_account_id==account
                  and p.source_ref=="bybit:signed-flat-linear-usdt:exact-account" and fresh)
        result[label]={"state":"FLAT" if verified and
                       p.open_positions==p.open_orders==p.pending_commands==0
                              else "UNVERIFIED_OR_EXPOSED",
                       "positions":p.open_positions,"orders":p.open_orders,
                       "commands":p.pending_commands,"observed_at":p.observed_at.isoformat()}
    except Exception as exc:
        code=str(exc)
        result[label]={"state":"UNVERIFIED","positions":None,"orders":None,"commands":None,
                       "error_type":type(exc).__name__,
                       "error_code":code if code.startswith("P90_PRIVATE_IPC_")
                           and code.replace("_","").isalnum() and len(code)<120 else "UNVERIFIED"}
print(json.dumps(result))
"""


def _signed_flat() -> dict[str, Any]:
    proc = subprocess.run(
        (
            "/usr/sbin/runuser",
            "-u",
            "cripta",
            "--",
            "/usr/bin/env",
            "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONPATH=" + str(_GATEWAY_ROOT / "src") + ":" + str(_GATEWAY_ROOT),
            str(_GATEWAY_ROOT / ".venv/bin/python"),
            "-B",
            "-c",
            _SIGNED_FLAT_PROGRAM,
        ),
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
    )
    if proc.returncode:
        return {"probe_error": "SIGNED_PRIVATE_READ_FAILED"}
    result = dict(json.loads(proc.stdout))
    now = datetime.now(UTC)
    for label in ("MAIN", "SUB"):
        proof = result.get(label, {})
        if (
            proof.get("state") == "FLAT"
            and not 0 <= (now - datetime.fromisoformat(proof["observed_at"])).total_seconds() <= 15
        ):
            proof["state"] = "UNVERIFIED_STALE"
    return result


def _status_for_startup(cutover: datetime) -> tuple[bool, dict[str, Any]]:
    try:
        row = json.loads(_STATUS.read_bytes())
    except FileNotFoundError:
        return False, {"state": "ABSENT"}
    stamp = datetime.fromisoformat(row["updated_at"])
    if stamp < cutover:
        return False, dict(row)
    if (
        row.get("state") == "R06_PG_NO_ORDER_PREPARING"
        and row.get("source_commit") == PAYLOAD
        and row.get("observer_epoch_id") is None
        and row.get("active_strategies") == 0
        and row.get("observer_ready") is False
        and row.get("trading_effect") == "NONE"
        and set(row.get("symbols", [])) == _SYMBOLS
        and stamp <= datetime.now(UTC)
    ):
        return False, dict(row)
    if row.get("source_commit") != PAYLOAD or row.get("observer_epoch_id") != SOURCE_SESSION:
        _deny("STARTUP_STATUS_IDENTITY_DRIFT")
    if row.get("state") == "BLOCKED":
        _deny("STARTUP_STATUS_TERMINAL")
    if row.get("observer_ready") is not True:
        return False, dict(row)
    return _ready_status(row), dict(row)


def _sample(
    rail: Any, identity: tuple[int, int, int | None], cutover: datetime, *, startup: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    sample: dict[str, Any] = {"monotonic_ns": time.monotonic_ns()}
    try:
        pid = _loaded(rail, identity)
        sample["identity"] = {"pid": pid, "start_ticks": _process_ticks(pid), "commit": PAYLOAD}
        db = _db_probe(rail)
        sample["db_monotonic_ns"] = time.monotonic_ns()
        sample["owner_count"] = db["observer_locks"]
        sample["owners"] = _socket_owners(db["owner_pids"])
        sample["owners_monotonic_ns"] = time.monotonic_ns()
        sample["financial"] = db["financial"]
        sample["financial_counts"] = db["counts"]
        sample["signed"] = _signed_flat()
        sample["signed_monotonic_ns"] = time.monotonic_ns()
        if startup:
            ready, status = _status_for_startup(cutover)
        else:
            status = json.loads(_STATUS.read_bytes())
            ready = _ready_status(status)
        sample["observer_ready"] = ready
        sample["status_monotonic_ns"] = time.monotonic_ns()
        sample["status"] = {
            k: status.get(k)
            for k in (
                "state",
                "reason",
                "updated_at",
                "observer_ready",
                "source_commit",
                "observer_epoch_id",
            )
        }
        sample["finished_monotonic_ns"] = time.monotonic_ns()
        _loaded(rail, identity)
        if db["observer_locks"] != len(sample["owners"]):
            _deny("ADVISORY_OWNER_COUNT_INCONSISTENT")
    except Exception as exc:
        _event(
            "ACCEPTANCE_SAMPLE_REJECTED",
            sample=sample,
            predicate=str(exc)
            if isinstance(exc, RuntimeError) and str(exc).startswith("ENTRY_OBSERVER_865_")
            else type(exc).__name__,
        )
        raise
    return sample, db


def _sample_predicate(
    sample: dict[str, Any],
    identity: tuple[int, int, int | None],
    progressed: bool,
    *,
    startup: bool,
) -> str:
    if sample.get("identity") != {
        "pid": identity[0],
        "start_ticks": identity[1],
        "commit": PAYLOAD,
    }:
        return "STARTUP_PROCESS_IDENTITY_DRIFT"
    owners = sample["owners"]
    if sample.get("owner_count") != len(owners):
        return "ADVISORY_OWNER_COUNT_INCONSISTENT"
    if len(owners) > 1:
        return "ADVISORY_MULTIPLE_OWNERS"
    if owners and any(
        owners[0].get(k) != sample["identity"][k] for k in ("pid", "start_ticks", "commit")
    ):
        return "ADVISORY_OWNER_IDENTITY_MISMATCH"
    failure = _check_financial(sample["financial"])
    if failure:
        return failure
    for label in ("MAIN", "SUB"):
        signed = sample["signed"].get(label, {})
        for field in ("positions", "orders", "commands"):
            value = signed.get(field)
            if type(value) is int and value != 0:
                return "SIGNED_" + label + "_" + field.upper() + "_NONZERO"
        if signed.get("state") != "FLAT" or any(
            type(signed.get(k)) is not int or signed[k] != 0
            for k in ("positions", "orders", "commands")
        ):
            return "SIGNED_" + label + "_UNVERIFIED"
    if not owners:
        return "WAIT_ADVISORY_OWNER" if startup else "ADVISORY_OWNER_LOST"
    if not sample["observer_ready"]:
        return "WAIT_OBSERVER_READY" if startup else "STABILITY_DEGRADED"
    if not progressed:
        return "WAIT_CHECKPOINT_PROGRESS" if startup else "CHECKPOINT_PROGRESS_UNVERIFIED"
    return "STARTUP_READY" if startup else "STABILITY_READY"


def _wait_startup(
    collect: Any, identity: tuple[int, int, int | None], timeout: float
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    seen_owner = False
    while True:
        sample, progressed = collect()
        predicate = _sample_predicate(sample, identity, progressed, startup=True)
        if predicate == "WAIT_ADVISORY_OWNER" and seen_owner:
            predicate = "STARTUP_ADVISORY_OWNER_LOST"
        if predicate in ("WAIT_OBSERVER_READY", "WAIT_CHECKPOINT_PROGRESS", "STARTUP_READY"):
            seen_owner = True
        if time.monotonic() >= deadline and (
            predicate.startswith("WAIT_") or predicate == "STARTUP_READY"
        ):
            predicate = "STARTUP_TIMEOUT_" + (
                predicate[5:] if predicate.startswith("WAIT_") else "DEADLINE"
            )
        _event("STARTUP_SAMPLE", sample=sample, predicate=predicate)
        if predicate == "STARTUP_READY":
            return dict(sample)
        if not predicate.startswith("WAIT_"):
            _deny(predicate)
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def _pin_source(rail: Any) -> None:
    global SOURCE_SESSION
    if SOURCE_SESSION:
        _deny("SOURCE_ALREADY_PINNED")
    state = _probe(rail, rail._SOURCE_PROBE)
    session = state.get("session")
    if (
        not isinstance(session, str)
        or not re.fullmatch(r"[0-9a-f]{32}", session)
        or session == _PRIOR_SESSION
        or state.get("state") != "ACTIVE"
        or state.get("source_commit") != PRODUCER
    ):
        _deny("ACTIVE_SOURCE_PIN_UNVERIFIED")
    SOURCE_SESSION = session
    _source(rail)


def _db_probe(rail: Any) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", SOURCE_SESSION):
        _deny("SOURCE_PIN_MISSING")
    return _probe(rail, _DB_PROBE.replace("__PINNED_SOURCE_SESSION__", json.dumps(SOURCE_SESSION)))


def _prior_evidence() -> None:
    raw = _regular(_PRIOR_JOURNAL, 0, 0, 0o600)
    if _hash(raw) != _PRIOR_JOURNAL_SHA:
        _deny("PRIOR_ACCEPTANCE_JOURNAL_DRIFT")
    events = [json.loads(line) for line in raw.splitlines()]
    p = _OWNER / "journal" / (PREVIOUS + ".loaded.json")
    receipt = _regular(p, 0, 0, 0o440)
    d = json.loads(receipt)
    if (
        _hash(receipt) != _PRIOR_LOADED_SHA
        or events[-1]["phase"] != "ACCEPTED"
        or d.get("state") != "OBSERVER_DISPATCH_EXPIRY_RECOVERY_PASS"
        or d.get("loaded_commit") != PREVIOUS
        or d.get("session") != _PRIOR_SESSION
        or d.get("stability_seconds", 0) < 1800
        or d.get("financial_mutation") is not False
    ):
        _deny("PRIOR_ACCEPTANCE_OUTCOME_UNVERIFIED")


def _packaged_python(rail: Any) -> dict[str, str]:
    path = Path("/usr/bin/python3.12")
    for p in (path, Path("/usr/bin/dpkg"), Path("/usr/bin/dpkg-query")):
        st = p.stat()
        if p.resolve() != p or not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            _deny("PYTHON_PACKAGE_FILE_IDENTITY")
    before = _hash(path.read_bytes())
    pkg = "python3.12-minimal"
    shown = rail._command("/usr/bin/dpkg-query", "--show", pkg, timeout=5).split("\t")
    if (
        len(shown) != 2
        or shown[0] != pkg
        or not re.fullmatch(r"3\.12\.[0-9]+[-+0-9A-Za-z.~:]*", shown[1])
        or rail._command("/usr/bin/dpkg-query", "--search", str(path), timeout=5)
        != pkg + ": " + str(path)
        or rail._command("/usr/bin/dpkg", "--verify", pkg, timeout=5) != ""
        or _hash(path.read_bytes()) != before
    ):
        _deny("PYTHON_PACKAGE_ATTESTATION")
    return {"sha256": before, "package_version": shown[1], "verification": "DPKG_VERIFY_CLEAN"}


def _baseline(db: dict[str, Any]) -> None:
    _GAP.validate_baseline(db, session=SOURCE_SESSION, producer=PRODUCER, previous_release=PREVIOUS)
    if (
        db["history"] != _HISTORY
        or any(r["source_session_id"] != _PRIOR_SESSION for r in db["prior"])
        or len([r for r in db["registrations"] if r[:2] == [PREVIOUS, _DIGEST]]) != 1
        or any(r[0] == PAYLOAD for r in db["registrations"])
    ):
        _deny("GAP_PRESTART_BASELINE_DRIFT")


def _registration_parity(before: dict[str, Any], after: dict[str, Any]) -> None:
    rows = after["registrations"]
    new = [r for r in rows if r[0] == PAYLOAD]
    if (
        len(new) != 1
        or new[0][1] != _DIGEST
        or [r for r in rows if r[0] != PAYLOAD] != before["registrations"]
        or any(after[k] != before[k] for k in before if k != "registrations")
    ):
        _deny("GAP_REGISTRATION_PARITY_DRIFT")


def _progress(
    db: dict[str, Any],
    initial: dict[str, Any],
    previous: dict[str, Any],
    cutover: datetime,
    *,
    startup: bool,
    contained: bool = False,
) -> bool:
    return bool(
        _GAP.validate_sample(
            db,
            initial,
            previous,
            session=SOURCE_SESSION,
            producer=PRODUCER,
            payload=PAYLOAD,
            cutover=cutover,
            startup=startup,
            contained=contained,
        )
    )


def _age_events(log: str) -> dict[str, Any]:
    found = []
    for line in log.splitlines():
        if "R06_PUBLICATION_AGE_RECOVERED " not in line:
            continue
        e = json.loads(line.split("R06_PUBLICATION_AGE_RECOVERED ", 1)[1])
        pin = e["last_rejected"]
        if (
            pin["source_session_id"] != SOURCE_SESSION
            or pin["producer_release_commit"] != PRODUCER
            or type(e["recovery_publication_id"]) is not int
            or e["recovery_publication_id"] <= pin["publication_id"]
            or not 0 <= e["wait_elapsed_seconds"] < 30
            or pin["max_age_seconds"] != 5
            or pin["age_seconds"] <= 5
            or (
                _GAP.stamp(pin["observed_at"]) - _GAP.stamp(pin["publication_as_of"])
            ).total_seconds()
            != pin["age_seconds"]
        ):
            _deny("PUBLICATION_AGE_RECOVERY_EVIDENCE_INVALID")
        found.append(e)
    return {
        "natural_recoveries": found,
        "natural_recovery_path": "PASS" if found else "NOT_EXERCISED",
    }


def _assert_degraded_fence(db: dict[str, Any], status: dict[str, Any]) -> None:
    if _ready_status(status):
        return
    sensor = status["sensor_status"]
    reason = status["reason"]
    if reason == "R06_PUBLICATION_AGE_WAIT":
        _GAP.publication_age_wait(
            status,
            session=SOURCE_SESSION,
            producer=PRODUCER,
            payload=PAYLOAD,
            now=datetime.now(UTC),
        )
        advanced = any(
            r["last_publication_id"] > sensor["last_accepted_publication_id"] for r in db["rows"]
        )
    else:
        first = (
            sensor["expired_pin"]["publication_id"]
            if reason == "R06_DISPATCH_PIN_EXPIRED"
            else sensor["closed_ref_wait"]["first_publication_id"]
        )
        advanced = any(r["last_publication_id"] >= first for r in db["rows"])
    if advanced:
        time.sleep(0.25)
        if not _ready_status(json.loads(_STATUS.read_bytes())):
            _deny("CHECKPOINT_ADVANCED_DURING_INCOMPLETE_PROOF")


def _flat_check(flat: dict[str, Any]) -> None:
    for label in ("MAIN", "SUB"):
        proof = flat.get(label, {})
        if proof.get("state") != "FLAT" or any(
            type(proof.get(k)) is not int or proof[k] != 0
            for k in ("positions", "orders", "commands")
        ):
            _deny("SIGNED_FLAT_NOT_VERIFIED")


def run_once() -> dict[str, Any]:
    # Same root-owned single-use component release rail; actual signed gates
    # are mandatory and cannot be supplied by a caller or substituted by SQL.
    stage, rail, deps, seal = _context()
    with rail._exclusive_root_lock():
        if _JOURNAL.exists() or _JOURNAL.is_symlink():
            _deny("PREVIOUS_OUTCOME_RECONCILE_FIRST")
        if _UNIT_PATH.resolve() != _UNIT_PATH:
            _deny("UNIT_SYMLINK")
        old = _UNIT_PATH.read_bytes()
        state = rail._systemd_state(_UNIT)
        if (
            _hash(old) != OLD_UNIT_SHA
            or state["active"] not in ("failed", "inactive")
            or state["pid"] != 0
        ):
            _deny("OLD_OBSERVER_NOT_CONTAINED")
        _prior_evidence()
        _previous(stage, deps, old)
        _pin_source(rail)
        rail._verify_fresh_backup()
        package = _packaged_python(rail)
        baseline = _db_probe(rail)
        _baseline(baseline)
        neighbors, global_before = _neighbors(rail), _global()
        signed_before = _signed(rail)
        _flat_check(_signed_flat())
        if (
            _db_probe(rail) != baseline
            or _neighbors(rail) != neighbors
            or _global() != global_before
            or rail._systemd_state(_UNIT) != state
            or _UNIT_PATH.read_bytes() != old
        ):
            _deny("PRE_STAGE_BASELINE_DRIFT")
        _event(
            "PREPARATION_INTENT",
            history=baseline["history"],
            package=package,
            source_session=SOURCE_SESSION,
        )
        identity = None
        mutation = False
        initial = baseline
        observed = baseline
        cutover = None
        new = None
        try:
            meta = _stage(stage, deps, seal, old)
            proof = _candidate_ready(rail)
            if (
                proof.get("source_commit") != PAYLOAD
                or proof.get("producer") != PRODUCER
                or proof.get("session") != SOURCE_SESSION
                or proof.get("bundles") != 2
                or set(proof.get("symbols", [])) != _SYMBOLS
            ):
                _deny("CANDIDATE_CONSUMER_PROOF_FAILED")
            if not _ROLLBACK.exists():
                rail._write_file_exact(_ROLLBACK, old, 0o440)
            if _regular(_ROLLBACK, 0, 0, 0o440) != old:
                _deny("ROLLBACK_UNIT_DRIFT")
            _event("REGISTRATION_INTENT", target=PAYLOAD)
            reg = _register()
            initial = _db_probe(rail)
            _registration_parity(baseline, initial)
            observed = initial
            _event("REGISTRATION_VERIFIED", registration=reg)
            _source(rail)
            _flat_check(_signed_flat())
            if (
                _db_probe(rail) != initial
                or _neighbors(rail) != neighbors
                or _global() != global_before
                or rail._systemd_state(_UNIT) != state
                or _UNIT_PATH.read_bytes() != old
                or _packaged_python(rail) != package
            ):
                _deny("FINAL_PRE_CUTOVER_BASELINE_DRIFT")
            new = (_ROOT / "pinned_observer.service").read_bytes()
            _event("PREPARED", candidate=meta, preflight=proof, history=initial["history"])
            _event("REPLACE_REQUESTED")
            mutation = True
            _replace_unit(new)
            rail._command("/usr/bin/systemctl", "daemon-reload", timeout=20)
            cutover = datetime.now(UTC)
            _event("START_REQUESTED", cutover=cutover.isoformat())
            rail._command("/usr/bin/systemctl", "start", _UNIT, timeout=30)
            identity = _converge(rail)
            pid = identity[0]

            def collect_startup() -> tuple[dict[str, Any], bool]:
                nonlocal observed
                sample, db = _sample(rail, identity, cutover, startup=True)
                progress = _progress(db, initial, observed, cutover, startup=True)
                _source(rail)
                if _neighbors(rail) != neighbors or _global() != global_before:
                    _deny("STARTUP_NEIGHBOR_IDENTITY_DRIFT")
                observed = db
                return sample, progress

            startup = _wait_startup(collect_startup, identity, 660)
            first = observed
            _event(
                "RUNTIME_FIRST_CHECKPOINT",
                pid=pid,
                rows=first["rows"],
                transitions=first["transitions"],
            )
            start = time.monotonic()
            boundaries = {tf: {first["boundaries"][tf]} for tf in ("5", "15")}
            samples = 0
            while True:
                time.sleep(5)
                sample, db = _sample(rail, identity, cutover, startup=False)
                progressed = _progress(db, initial, observed, cutover, startup=False)
                predicate = _sample_predicate(sample, identity, progressed, startup=False)
                _event("STABILITY_SAMPLE", sample=sample, predicate=predicate)
                if predicate not in ("STABILITY_READY", "STABILITY_DEGRADED"):
                    _deny(predicate)
                if _neighbors(rail) != neighbors or _global() != global_before:
                    _deny("STABILITY_NEIGHBOR_IDENTITY_DRIFT")
                _source(rail)
                status = json.loads(_STATUS.read_bytes())
                ready = _ready_status(status)
                if not ready:
                    _assert_degraded_fence(db, status)
                for tf in boundaries:
                    v = db["boundaries"][tf]
                    if v < max(boundaries[tf]):
                        _deny("CLOSED_BOUNDARY_REGRESSION")
                    boundaries[tf].add(v)
                observed = db
                samples += 1
                elapsed = time.monotonic() - start
                if (
                    elapsed >= 1800
                    and ready
                    and len(boundaries["5"]) >= 7
                    and len(boundaries["15"]) >= 3
                ):
                    break
                if elapsed >= 2100:
                    _deny("GAP_STABILITY_BOUNDARIES_NOT_PROVEN")
            if not all(
                a["last_publication_id"] < b["last_publication_id"]
                for a, b in zip(first["rows"], observed["rows"], strict=True)
            ):
                _deny("CHECKPOINTS_DID_NOT_PROGRESS")
            signed_after = _signed(rail)
            rail._verify_signed_equal(signed_before, signed_after)
            _flat_check(_signed_flat())
            _source(rail)
            final = _db_probe(rail)
            if not _progress(final, initial, observed, cutover, startup=False):
                _deny("FINAL_CHECKPOINT_PROGRESS")
            if (
                _loaded(rail, identity) != pid
                or _neighbors(rail) != neighbors
                or _global() != global_before
                or _packaged_python(rail) != package
                or not _ready_status(json.loads(_STATUS.read_bytes()))
            ):
                _deny("FINAL_OWNER_DRIFT")
            _prior_evidence()
            log = rail._command(
                "/usr/bin/journalctl",
                "-b",
                "-u",
                _UNIT,
                "--since",
                cutover.strftime("%Y-%m-%d %H:%M:%S UTC"),
                "--no-pager",
                timeout=20,
            )
            if re.search(
                r"NativeSourceProofUnavailable|status=4[23]|Main process exited|"
                r"Traceback|R06_PG_ONLY_BLOCKED",
                log,
            ):
                _deny("TERMINAL_RUNTIME_FAULT")
            result = {
                "state": "OBSERVER_GAP_RECOVERY_PASS",
                "component": "ENTRY_OBSERVER",
                "installed_commit": PAYLOAD,
                "loaded_commit": PAYLOAD,
                "pid": pid,
                "process_start_ticks": identity[1],
                "producer": PRODUCER,
                "session": SOURCE_SESSION,
                "prior_session": _PRIOR_SESSION,
                "historical_rows": final["history"],
                "fresh_transitions": final["transitions"],
                "first_checkpoints": first["rows"],
                "last_checkpoints": final["rows"],
                "stability_seconds": round(time.monotonic() - start, 2),
                "stability_samples": samples,
                "boundaries": {tf: sorted(v) for tf, v in boundaries.items()},
                "closed_ref_events": _closed_ref_events(log),
                "publication_age_events": _age_events(log),
                "startup_sample": startup,
                "registration": "EXACT_NEW_ONLY",
                "financial_counts_unchanged": True,
                "neighbors_unchanged": True,
                "signed_identities_unchanged": True,
                "financial_mutation": False,
            }
            rail._write_file_exact(
                _LOADED, (json.dumps(result, sort_keys=True) + "\n").encode(), 0o440
            )
            _event("ACCEPTED", **result)
            return result
        except subprocess.TimeoutExpired:
            _event("OUTCOME_UNKNOWN")
            _deny("OUTCOME_UNKNOWN_RECONCILE_FIRST")
        except Exception as exc:
            code = str(exc) if isinstance(exc, RuntimeError) else ""
            safe = (
                code
                if re.fullmatch(r"ENTRY_OBSERVER_865_[A-Z0-9_:]{1,160}", code)
                else "UNCLASSIFIED"
            )
            _event("FAILURE", failure_type=type(exc).__name__, failure_code=safe)
            if not mutation:
                _event("PRE_CUTOVER_FAILED_RECONCILE_REGISTRATION")
                raise
            try:
                if _UNIT_PATH.read_bytes() not in (old, new):
                    _deny("ROLLBACK_UNIT_UNKNOWN")
                rail._command("/usr/bin/systemctl", "stop", _UNIT, timeout=30)
                stopped = rail._systemd_state(_UNIT)
                if stopped["pid"] != 0 or stopped["active"] != "inactive":
                    _deny("ROLLBACK_STOP_UNKNOWN")
                if _regular(_ROLLBACK, 0, 0, 0o440) != old:
                    _deny("ROLLBACK_ARTIFACT_DRIFT")
                _previous(stage, deps, old)
                if _UNIT_PATH.read_bytes() != old:
                    _replace_unit(old)
                rail._command("/usr/bin/systemctl", "daemon-reload", timeout=20)
                retained = _db_probe(rail)
                if cutover is None:
                    if retained != initial:
                        _deny("ROLLBACK_PRESTART_DB_DRIFT")
                else:
                    _progress(retained, initial, observed, cutover, startup=True, contained=True)
                if (
                    rail._systemd_state(_UNIT)["pid"] != 0
                    or _UNIT_PATH.read_bytes() != old
                    or retained["observer_locks"] != 0
                    or _neighbors(rail) != neighbors
                    or _global() != global_before
                ):
                    _deny("ROLLBACK_PARITY_DRIFT")
                _event(
                    "ROLLED_BACK_INACTIVE",
                    retained_checkpoints=retained["rows"],
                    retained_transitions=retained["transitions"],
                    history=retained["history"],
                )
                _flat_check(_signed_flat())
                rail._verify_signed_equal(signed_before, _signed(rail))
                _event("ROLLBACK_SAFETY_VERIFIED")
            except Exception:
                _event("ROLLBACK_ACCEPTANCE_FAILED")
                _deny("ROLLBACK_UNKNOWN_RECONCILE_FIRST")
            raise RuntimeError("ENTRY_OBSERVER_865_FAILED_ROLLED_BACK_INACTIVE:" + safe) from exc
        finally:
            if identity is not None and identity[2] is not None:
                os.close(identity[2])
    raise AssertionError("unreachable")


if __name__ == "__main__":
    if len(sys.argv) != 1 or Path(sys.argv[0]) != _CONTROL / _FILE:
        raise SystemExit("ENTRY_OBSERVER_865_SEALED_NO_ARGUMENT_ROUTE_REQUIRED")
    print(json.dumps(run_once(), sort_keys=True))

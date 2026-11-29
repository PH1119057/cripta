"""#865 exact stopped-component recovery after the scoped receipt timeout.

The old controllers/artifacts remain sealed. Stage only the three reviewed
publication/reconnect files from fe807bfa. A failure restores that unit
INACTIVE, never a legacy producer or a global runtime restart.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

HISTORICAL_SHA = "b6fdfcfa1fde70caee1c24dd84533ad433eb5431"
BASE_SHA = "fe807bfa9cd3e6f11fd9df2ee7dc57d21f49db7d"
PAYLOAD_SHA = "17f8ebba0f415311b18ac019794dcd821479cd34"
CONTAINED_SESSION = "89318c603db44a7c985a23479421bbce"
BASE_UNIT_SHA = "91cba7a1e57cb484303a0177dd9f85fad2fc5b37d2c807d7a5877dc4f3f9e290"
BASE_TREE_SHA = "c8b29807e5b49d961b1fc49a72d8821911673ad683dad05421fbc792e523226c"
BASE_MANIFEST_SHA = "84e740279864cd3a268e17fa219ab59ea60b6331e0c79ed97800ecc8838e4942"
_OWNER = Path("/srv/cripta/components/market_source")
_BASE = _OWNER / "releases" / BASE_SHA
_ROOT = _OWNER / "releases" / PAYLOAD_SHA
_V2 = _OWNER / ".owner-controller-865-v2"
_CONTROLLER = _OWNER / ".owner-controller-865-recovery-v2"
_FILE = "component_release_market_source_recovery_v2_865.py"
_REPO_FILE = "operations/infrastructure/" + _FILE
_SEAL = "RECOVERY_MANIFEST.json"
_MANIFEST = "COMPONENT_SOURCE_MANIFEST.json"
_ARCHIVES = Path("/data/cripta/research/testenvs/p90_causal_candidate_865")
_ADAPTER = "operations/monitoring/public_market_source_union_capture.py"
_OVERLAYS = {
    "src/bybit_workbench/market_data/market_publication.py":
        "56a7717cc0a4742bc3a6f5f30d6afa2ae4dbd0cd",
    "src/bybit_workbench/market_data/public_closed_candle_refs.py":
        "181c18c0f0e450350da1149174afd85c69509a5c",
    "operations/monitoring/native_public_trade_source.py":
        "c5da085817d2588252932bb5857835ed8ce7cb7a",
}
_ROLLBACK = _OWNER / "rollback" / ("old-unit-" + BASE_UNIT_SHA + ".service")
_JOURNAL = _OWNER / "journal" / ("market-source-recovery-" + PAYLOAD_SHA + ".jsonl")
_V2_HASHES = {
    "component_release_market_source_stage.py":
        "eac20964a316d1ee66f2377377e24065145faab2be48d1638d9f5ad5a4dbc660",
    "component_release_market_source_transition.py":
        "43fec5ea0344138719aa1a117da73d155627bba7330ef957bc81ba8f33be3779",
}
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_FLAGS = ("gate", "permissions", "arms", "account_arms")


def _deny(code: str) -> None:
    raise RuntimeError("MARKET_SOURCE_RECOVERY_865_" + code)


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _regular(path: Path, uid: int, gid: int, mode: int) -> bytes:
    st = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(st.st_mode)
            or (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (uid, gid, mode)):
        _deny("SEALED_FILE_IDENTITY_DRIFT")
    return path.read_bytes()


def _context() -> tuple[Any, Any, dict[str, Any]]:
    if sys.platform != "linux" or os.geteuid() != 0:
        _deny("ROOT_LINUX_REQUIRED")
    import grp

    gid = grp.getgrnam("cripta").gr_gid
    st = _CONTROLLER.lstat()
    if (_CONTROLLER.resolve() != _CONTROLLER or not stat.S_ISDIR(st.st_mode)
            or (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (0, gid, 0o550)
            or {p.name for p in _CONTROLLER.iterdir()} != {_FILE, _SEAL}):
        _deny("CONTROLLER_ROOT_DRIFT")
    seal = json.loads(_regular(_CONTROLLER / _SEAL, 0, 0, 0o400))
    if (set(seal) != {"schema", "payload_commit", "controller_commit",
                      "controller_sha256", "receipt_name", "receipt_sha256"}
            or seal["schema"] != "MARKET_SOURCE_RECOVERY_CONTROLLER_865_V2"
            or seal["payload_commit"] != PAYLOAD_SHA
            or not _SHA.fullmatch(str(seal["controller_commit"]))
            or not _SHA256.fullmatch(str(seal["receipt_sha256"]))
            or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}\.json",
                                str(seal["receipt_name"]))):
        _deny("CONTROLLER_MANIFEST_INVALID")
    raw = _regular(_CONTROLLER / _FILE, 0, gid, 0o440)
    if _hash(raw) != seal["controller_sha256"]:
        _deny("CONTROLLER_BYTES_DRIFT")
    for name, digest in _V2_HASHES.items():
        if _hash(_regular(_V2 / name, 0, gid, 0o440)) != digest:
            _deny("V2_HELPER_BYTES_DRIFT")
    sys.path.insert(0, str(_V2))
    try:
        stage = importlib.import_module("component_release_market_source_stage")
        rail = importlib.import_module("component_release_market_source_transition")
    finally:
        sys.path.pop(0)
    for module, name in ((stage, "component_release_market_source_stage.py"),
                         (rail, "component_release_market_source_transition.py")):
        if Path(module.__file__).resolve() != _V2 / name:
            _deny("V2_HELPER_IMPORT_DRIFT")
    stage.verify_sealed_market_source_controller()
    for directory in (_OWNER, _OWNER / "releases", _OWNER / "journal",
                      _OWNER / "rollback"):
        stage._expected_dir(directory, uid=0, gid=gid, mode=0o750)
        if directory.resolve() != directory:
            _deny("COMPONENT_PARENT_DRIFT")
    if stage.SOURCE_SHA != HISTORICAL_SHA or stage._ROOT != _OWNER / 'releases' / HISTORICAL_SHA:
        _deny("BASE_IDENTITY_DRIFT")
    head = stage._git_read("rev-parse", "HEAD").decode("ascii").strip()
    if not _SHA.fullmatch(head) or stage._git_read("status", "--porcelain=v1").strip():
        _deny("SOURCE_MIRROR_UNVERIFIED")
    stage._git_read("merge-base", "--is-ancestor", seal["controller_commit"], head)
    stage._git_read("merge-base", "--is-ancestor", PAYLOAD_SHA, head)
    if (stage._git_read("show", seal["controller_commit"] + ":" + _REPO_FILE) != raw
            or stage._git_read("diff", "--name-only", PAYLOAD_SHA, head, "--",
                               *stage._CLOSURE_ROOTS).strip()):
        _deny("REMOTE_CONTROLLER_OR_PAYLOAD_DRIFT")
    return stage, rail, seal


def _checked_delta(
    prior: dict[str, Any], new: dict[str, Any], mixed: dict[str, Any],
) -> dict[str, Any]:
    changed = {p for p in prior.keys() | new.keys() if prior.get(p) != new.get(p)}
    if (prior.keys() != new.keys() or changed != set(_OVERLAYS)
            or any(new[p] != ("100644", oid) for p, oid in _OVERLAYS.items())):
        _deny("UNREVIEWED_CLOSURE_DELTA")
    return {**mixed, **{p: new[p] for p in _OVERLAYS}}


def _pinned_unit(old: bytes) -> bytes:
    if _hash(old) != BASE_UNIT_SHA or old.count(BASE_SHA.encode()) != 7:
        _deny("BASE_UNIT_BYTES_DRIFT")
    return old.replace(BASE_SHA.encode(), PAYLOAD_SHA.encode())


def _evidence(stage: Any, seal: dict[str, Any]) -> tuple[dict[str, Any], dict[str, bytes], bytes]:
    import grp

    gid = grp.getgrnam("cripta").gr_gid
    stage._expected_dir(_BASE, uid=0, gid=gid, mode=0o550)
    if (_BASE.resolve() != _BASE
            or _hash(_regular(_BASE / _MANIFEST, 0, gid, 0o440)) != BASE_MANIFEST_SHA
            or stage._walk_digest(_BASE) != (BASE_TREE_SHA, 2926)
            or (_BASE / "INSTALLED_COMMIT").read_text().strip() != BASE_SHA):
        _deny("BASE_COMPONENT_DRIFT")
    receipt_path = _ARCHIVES / "runs" / seal["receipt_name"]
    if (receipt_path.resolve() != receipt_path or not receipt_path.is_file()
            or receipt_path.stat().st_uid != 107):
        _deny("RECEIPT_PATH_DRIFT")
    receipt_raw = receipt_path.read_bytes()
    if _hash(receipt_raw) != seal["receipt_sha256"]:
        _deny("RECEIPT_HASH_DRIFT")
    receipt = json.loads(receipt_raw)
    archive = _ARCHIVES / PAYLOAD_SHA
    if (receipt.get("expected_commit") != PAYLOAD_SHA or receipt.get("state") != "PASS"
            or receipt.get("candidate_root") != str(archive)
            or receipt.get("mode") != "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL"
            or any(receipt.get(flag) is not False for flag in (
                "prod_db_changed", "prod_services_changed", "prod_symlink_changed",
                "exchange_mutation",
            ))
            or archive.resolve() != archive or archive.stat().st_uid != 107
            or stat.S_IMODE(archive.stat().st_mode) not in (0o700, 0o2700)
            or (archive / "INSTALLED_COMMIT").read_text().strip() != PAYLOAD_SHA):
        _deny("EXACT_OFFLINE_RECEIPT_UNVERIFIED")
    _legacy, historical, mixed = stage._closure_inventories()
    prior = stage._git_inventory(BASE_SHA)
    changed = {p for p in historical.keys() | prior.keys() if historical.get(p) != prior.get(p)}
    if historical.keys() != prior.keys() or changed != {_ADAPTER}:
        _deny("PREVIOUS_CLOCK_DELTA_DRIFT")
    mixed[_ADAPTER] = prior[_ADAPTER]
    stage._verify_closure(_BASE, mixed)
    new = stage._git_inventory(PAYLOAD_SHA)
    expected = _checked_delta(prior, new, mixed)
    stage._verify_closure(archive, new)
    overlays = {p: (archive / p).read_bytes() for p in _OVERLAYS}
    return expected, overlays, _pinned_unit((_BASE / "pinned-market-source.service").read_bytes())


def _manifest_fields(
    seal: dict[str, Any], overlays: dict[str, bytes], unit: bytes
) -> dict[str, Any]:
    return {
        "schema": "MARKET_SOURCE_COMPONENT_865_RECOVERY_V2",
        "source_commit": PAYLOAD_SHA, "rollback_source_commit": BASE_SHA,
        "controller_commit": seal["controller_commit"],
        "candidate_receipt_sha256": seal["receipt_sha256"],
        "overlay_sha256": {p: _hash(data) for p, data in overlays.items()},
        "candidate_unit_sha256": _hash(unit),
        "status": "STAGED_ONLY_NOT_ACTIVATED",
    }


def _inspect(
    stage: Any, seal: dict[str, Any],
    evidence: tuple[dict[str, Any], dict[str, bytes], bytes]
             ) -> dict[str, Any]:
    import grp

    gid = grp.getgrnam("cripta").gr_gid
    stage._expected_dir(_ROOT, uid=0, gid=gid, mode=0o550)
    if _ROOT.resolve() != _ROOT:
        _deny("CANDIDATE_ROOT_DRIFT")
    expected, overlays, unit = evidence
    meta = json.loads(_regular(_ROOT / _MANIFEST, 0, gid, 0o440))
    fields = _manifest_fields(seal, overlays, unit)
    if set(meta) != set(fields) | {"content_tree_sha256", "content_entry_count"}:
        _deny("CANDIDATE_MANIFEST_KEYS_DRIFT")
    if any(meta[k] != v for k, v in fields.items()):
        _deny("CANDIDATE_MANIFEST_DRIFT")
    stage._verify_closure(_ROOT, expected)
    digest, count = stage._walk_digest(_ROOT)
    if (digest != meta["content_tree_sha256"] or count != meta["content_entry_count"]
            or count != 2926
            or (_ROOT / "INSTALLED_COMMIT").read_text().strip() != PAYLOAD_SHA
            or (_ROOT / "pinned-market-source.service").read_bytes() != unit):
        _deny("CANDIDATE_CONTENT_DRIFT")
    return {"state": "RECOVERY_CANDIDATE_STAGED_VERIFIED", "source_commit": PAYLOAD_SHA,
            "tree_sha256": digest, "file_entries": count, "cutover_authorized": False}


def stage_once() -> dict[str, Any]:
    import grp

    stage, rail, seal = _context()
    gid = grp.getgrnam("cripta").gr_gid
    with rail._exclusive_root_lock():
        evidence = _evidence(stage, seal)
        if _ROOT.exists() or _ROOT.is_symlink():
            return _inspect(stage, seal, evidence)
        expected, overlays, unit = evidence
        pending = _ROOT.with_name(".pending-" + PAYLOAD_SHA)
        if pending.exists() or pending.is_symlink():
            _deny("PREVIOUS_UNKNOWN_STAGING_OUTCOME")
        stage._expected_dir(_ROOT.parent, uid=0, gid=gid, mode=0o750)
        shutil.copytree(_BASE, pending, symlinks=True)
        (pending / _MANIFEST).unlink()
        for relative, data in overlays.items():
            (pending / relative).write_bytes(data)
        (pending / "pinned-market-source.service").write_bytes(unit)
        (pending / "INSTALLED_COMMIT").write_text(PAYLOAD_SHA + "\n")
        stage._verify_closure(pending, expected)
        stage._seal_tree(pending, gid=gid)
        digest, count = stage._walk_digest(pending)
        meta = _manifest_fields(seal, overlays, unit)
        meta.update(content_tree_sha256=digest, content_entry_count=count)
        p = pending / _MANIFEST
        rail._write_file_exact(p, (json.dumps(meta, sort_keys=True) + "\n").encode(), 0o440)
        os.chown(p, 0, gid)
        pending.rename(_ROOT)
        fd = os.open(_ROOT.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return _inspect(stage, seal, evidence)


_STOPPED_PROBE = r'''
import json,psycopg
with psycopg.connect(
    "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5 "
    "options='-c default_transaction_read_only=on -c statement_timeout=7000'",
) as c:
    c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    latest=c.execute("""SELECT source_session_id,producer_release_commit,state,ended_at
        FROM analytics.native_public_trade_source_sessions
        WHERE market_source_id='ms-bybit-mainnet-public-v1'
        ORDER BY subscribed_at DESC LIMIT 1""").fetchone()
    gate=c.execute("SELECT enabled FROM control.execution_gates WHERE mode='mainnet'").fetchone()
    perms=c.execute("SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled=true").fetchone()
    arms=c.execute("SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'").fetchone()
    account=c.execute("SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'").fetchone()
    print(json.dumps({"latest":list(latest[:3])+[latest[3].isoformat() if latest[3] else None] if latest else None,
        "gate":gate[0] if gate else None,"permissions":perms[0],"arms":arms[0],"account_arms":account[0]}))
'''


def _probe(rail: Any, program: str) -> dict[str, Any]:
    result = json.loads(rail._command(
        "/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
        "PYTHONDONTWRITEBYTECODE=1", str(rail._OLD_CODE / ".venv/bin/python"),
        "-B", "-c", program, timeout=20,
    ))
    if not isinstance(result, dict):
        _deny("PG_PROBE_UNVERIFIED")
    return result


def _off(state: dict[str, Any]) -> None:
    if any(state.get(key) != 0 for key in _FLAGS):
        _deny("FINANCIAL_GATE_NOT_OFF")


def _stopped(rail: Any, *, initial: bool) -> dict[str, Any]:
    unit = rail._systemd_state(rail._UNIT)
    if unit["active"] != "inactive" or unit["pid"] != 0:
        _deny("CONTAINED_UNIT_NOT_INACTIVE")
    rail._prove_no_active_native_writer()
    state = _probe(rail, _STOPPED_PROBE)
    _off(state)
    latest = state.get("latest")
    if (not isinstance(latest, list) or len(latest) != 4
            or not re.fullmatch(r"[a-f0-9]{32}", str(latest[0]))
            or latest[2] != "GAP" or not isinstance(latest[3], str)
            or latest[1] not in (BASE_SHA, PAYLOAD_SHA)
            or (initial and latest[:2] != [CONTAINED_SESSION, BASE_SHA])):
        _deny("CONTAINED_GAP_NOT_PROVEN")
    rail._prove_old_source_gap(CONTAINED_SESSION)
    rail._prove_old_source_gap(latest[0])
    return {"unit": unit, "latest": latest, **{key: state[key] for key in _FLAGS}}


def _flat(rail: Any) -> dict[str, Any]:
    signed = rail._signed_snapshot()
    rail._verify_signed_equal(signed, signed)
    if signed.get("account_position_counts") != {"MAIN": 0, "SUB": 0}:
        _deny("SIGNED_MAIN_SUB_NOT_FLAT")
    return signed


def _register(rail: Any) -> None:
    prior = 'source_commit="' + HISTORICAL_SHA + '"'
    program = rail._SOURCE_COMPATIBILITY_PREPARATION
    if program.count(prior) != 1:
        _deny("COMPATIBILITY_PROGRAM_DRIFT")
    program = program.replace(prior, 'source_commit="' + PAYLOAD_SHA + '"', 1)
    result = json.loads(rail._command(
        "/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
        "PYTHONDONTWRITEBYTECODE=1", "PYTHONPATH=" + str(_ROOT / "src") + ":" + str(_ROOT),
        str(_ROOT / ".venv/bin/python"), "-B", "-c", program, timeout=40,
    ))
    if result != {
        "state": "P90_SOURCE_PRODUCER_COMPATIBILITY_VERIFIED",
        "producer": PAYLOAD_SHA, "financial_arm_changed": False,
        "exchange_requests": 0, "strategy_mutations": 0,
    }:
        _deny("COMPATIBILITY_UNVERIFIED")


def _loaded(rail: Any) -> dict[str, Any]:
    unit = rail._systemd_state(rail._UNIT)
    if unit["restarts"] != 0 or unit["active"] != "active" or unit["pid"] <= 0:
        _deny("RECOVERY_PRODUCER_PROCESS_DRIFT")
    status = json.loads(rail._STATUS.read_bytes())
    if (status.get("state") != "ACTIVE" or status.get("source_commit") != PAYLOAD_SHA
            or not re.fullmatch(r"[a-f0-9]{32}", str(status.get("session") or ""))
            or status["session"] == CONTAINED_SESSION):
        _deny("RECOVERY_STATUS_NOT_READY")
    proc = Path("/proc") / str(unit["pid"])
    if ((proc / "cwd").resolve() != _ROOT
            or str(_ROOT / "operations/monitoring/native_public_trade_source.py").encode()
            not in (proc / "cmdline").read_bytes().split(b"\x00")):
        _deny("RECOVERY_LOADED_IDENTITY_DRIFT")
    return {"pid": unit["pid"], "session": status["session"]}


def _ready(rail: Any) -> dict[str, Any]:
    deadline = time.monotonic() + 180
    first_pid = None
    while time.monotonic() < deadline:
        unit = rail._systemd_state(rail._UNIT)
        if unit["restarts"] != 0 or unit["active"] != "active" or unit["pid"] <= 0:
            _deny("RECOVERY_PRODUCER_PROCESS_DRIFT")
        if first_pid is None:
            first_pid = unit["pid"]
        if first_pid != unit["pid"]:
            _deny("RECOVERY_PRODUCER_PID_CHANGED")
        try:
            loaded = _loaded(rail)
            state = _probe(rail, rail._SOURCE_PROBE)
        except (OSError, KeyError, ValueError, subprocess.TimeoutExpired):
            time.sleep(1)
            continue
        except RuntimeError as exc:
            if str(exc) not in (
                "MARKET_SOURCE_RECOVERY_865_RECOVERY_STATUS_NOT_READY",
                "MARKET_SOURCE_COMPONENT_MANAGEMENT_COMMAND_FAILED",
            ):
                raise
            time.sleep(1)
            continue
        _off(state)
        if (state.get("state") == "ACTIVE"
                and rail._five_cursors_ready(state, loaded, PAYLOAD_SHA, datetime.now(UTC))
                and _loaded(rail) == loaded):
            return loaded
        time.sleep(1)
    _deny("FIVE_REAL_CURSORS_NOT_READY")
    raise AssertionError("unreachable")


def _journal(phase: str, **fields: Any) -> None:
    fd = os.open(_JOURNAL, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o600:
            _deny("JOURNAL_IDENTITY_DRIFT")
        row = {"phase": phase, "at": datetime.now(UTC).isoformat(),
               "component": PAYLOAD_SHA, **fields}
        os.write(fd, (json.dumps(row, sort_keys=True) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def _rollback_inactive(rail: Any, old: bytes, new: bytes, signed: dict[str, Any],
                       neighbors: dict[str, Any]) -> None:
    current_signed = _flat(rail)
    if (current_signed["account_position_identity_and_protection_sha256"]
            != signed["account_position_identity_and_protection_sha256"]):
        _deny("ROLLBACK_SIGNED_IDENTITY_DRIFT")
    _off(_probe(rail, _STOPPED_PROBE))
    if rail._UNIT_PATH.read_bytes() not in (old, new):
        _deny("ROLLBACK_UNIT_IDENTITY_UNKNOWN")
    unit = rail._systemd_state(rail._UNIT)
    if unit["active"] == "active":
        # Contain the exact current epoch, never a stale PID/session.
        source = _probe(rail, rail._SOURCE_PROBE)
        _off(source)
        if (source.get("state") != "ACTIVE" or source.get("source_commit") != PAYLOAD_SHA
                or source.get("advisory_owner_count") != 1
                or rail._systemd_state(rail._UNIT) != unit
                or _probe(rail, rail._SOURCE_PROBE).get("session") != source.get("session")):
            _deny("ROLLBACK_BASELINE_CHANGED_BEFORE_STOP")
        _journal("ROLLBACK_STOP_REQUESTED")
        rail._command("/usr/bin/systemctl", "stop", rail._UNIT, timeout=30)
        rail._prove_old_source_gap(source["session"])
    elif unit["active"] != "inactive" or unit["pid"] != 0:
        # A known failed unit can be stopped without starting a writer.
        if unit["active"] != "failed" or unit["pid"] != 0:
            _deny("ROLLBACK_PROCESS_OUTCOME_UNKNOWN")
        rail._prove_no_active_native_writer()
        _journal("ROLLBACK_FAILED_UNIT_STOP_REQUESTED")
        rail._command("/usr/bin/systemctl", "stop", rail._UNIT, timeout=30)
    _stopped(rail, initial=False)
    if _hash(old) != BASE_UNIT_SHA or _ROLLBACK.read_bytes() != old:
        _deny("ROLLBACK_BASE_ARTIFACT_DRIFT")
    if rail._UNIT_PATH.read_bytes() != old:
        rail._unit_atomic_replace(old)
    rail._command("/usr/bin/systemctl", "daemon-reload", timeout=20)
    _stopped(rail, initial=False)
    rail._verify_signed_equal(current_signed, _flat(rail))
    if rail._neighbors() != neighbors or rail._UNIT_PATH.read_bytes() != old:
        _deny("ROLLBACK_PARITY_DRIFT")
    _journal("ROLLBACK_BASE_RESTORED_INACTIVE")


def recover_once() -> dict[str, Any]:
    stage, rail, seal = _context()
    with rail._exclusive_root_lock():
        if _JOURNAL.exists() or _JOURNAL.is_symlink():
            _deny("PREVIOUS_RECOVERY_OUTCOME_RECONCILE_FIRST")
        evidence = _evidence(stage, seal)
        _inspect(stage, seal, evidence)
        rail._verify_fresh_backup()
        baseline = _stopped(rail, initial=True)
        neighbors = rail._neighbors()
        signed = _flat(rail)
        old = rail._UNIT_PATH.read_bytes()
        if _pinned_unit(old) != evidence[2]:
            _deny("BASE_UNIT_NOT_INSTALLED")
        if not _ROLLBACK.exists():
            rail._write_file_exact(_ROLLBACK, old, 0o440)
        if _regular(_ROLLBACK, 0, 0, 0o440) != old:
            _deny("ROLLBACK_ARTIFACT_DRIFT")
        _journal("COMPATIBILITY_REQUESTED")
        try:
            _register(rail)
        except subprocess.TimeoutExpired:
            _journal("COMPATIBILITY_OUTCOME_UNKNOWN")
            _deny("COMPATIBILITY_OUTCOME_UNKNOWN_RECONCILE_FIRST")
        _journal("COMPATIBILITY_VERIFIED")
        fresh_signed = _flat(rail)
        rail._verify_signed_equal(signed, fresh_signed)
        if (_stopped(rail, initial=True) != baseline or rail._neighbors() != neighbors
                or rail._UNIT_PATH.read_bytes() != old):
            _deny("CONTAINMENT_BASELINE_CHANGED")
        _journal("CONTAINED_BASELINE", old_session=CONTAINED_SESSION)
        try:
            _journal("UNIT_REPLACEMENT_REQUESTED")
            rail._unit_atomic_replace(evidence[2])
            rail._command("/usr/bin/systemctl", "daemon-reload", timeout=20)
            _journal("NEW_START_REQUESTED")
            rail._command("/usr/bin/systemctl", "start", rail._UNIT, timeout=30)
            loaded = _ready(rail)
            rail._verify_signed_equal(fresh_signed, _flat(rail))
            state = _probe(rail, rail._SOURCE_PROBE)
            _off(state)
            if (state.get("state") != "ACTIVE"
                    or not rail._five_cursors_ready(state, loaded, PAYLOAD_SHA, datetime.now(UTC))
                    or _loaded(rail) != loaded or rail._neighbors() != neighbors
                    or rail._UNIT_PATH.read_bytes() != evidence[2]):
                _deny("RECOVERY_ACCEPTANCE_DRIFT")
            rail._prove_old_source_gap(CONTAINED_SESSION)
            _journal("ACCEPTED", new_pid=loaded["pid"], new_session=loaded["session"])
            return {"state": "RECOVERY_CUTOVER_ACCEPTED", "source_commit": PAYLOAD_SHA,
                    **loaded, "runtime_behavior_verified": False}
        except subprocess.TimeoutExpired:
            _journal("MUTATION_OUTCOME_UNKNOWN")
            _deny("MUTATION_OUTCOME_UNKNOWN_RECONCILE_FIRST")
        except Exception:
            try:
                _rollback_inactive(rail, old, evidence[2], fresh_signed, neighbors)
            except Exception:
                _journal("ROLLBACK_UNKNOWN")
                _deny("ROLLBACK_UNKNOWN_RECONCILE_FIRST")
            _deny("RECOVERY_FAILED_BASE_RESTORED_INACTIVE")
    raise AssertionError("unreachable")


if __name__ == "__main__":
    if (Path(sys.argv[0]) != _CONTROLLER / _FILE or len(sys.argv) != 2
            or sys.argv[1] not in ("--stage", "--recover")):
        raise SystemExit("MARKET_SOURCE_RECOVERY_SEALED_EXACT_ACTION_REQUIRED")
    print(json.dumps(stage_once() if sys.argv[1] == "--stage" else recover_once(),
                     sort_keys=True))

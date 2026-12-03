"""ENTRY_OBSERVER adapter for the existing component release transaction.

The old consumed GAP controller is not executed or resealed. Only its existing
read-only evidence functions and exact prepared unit are reused. The generic
SystemdComponentBindings owns all stop/start/rollback operations. Retained
registration and cursor history are never written by this adapter.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import component_release_observer_gap_recovery_865 as historical
import observer_gap_acceptance_865 as gap
import observer_retained_resume_865 as retained
from component_release_host import (
    _cripta_read,
    _fresh_backup,
    _hash,
    _json,
    _loaded,
    _need,
    _neighbor_prior_matches,
    _neighbor_unit,
    _neighbors,
    _protected,
    _ready_signed,
    _record,
    _signed,
    _signed_state,
    _syncdir,
    _unit,
    _verify_venv,
    _write,
    archive_files,
)
from component_release_runtime import (
    SystemdComponentBindings,
    UnitBinding,
    component_release_root,
    transition_component,
)
from observer_signed_stability_865 import RollingSignedRecovery

_UNIT = "cripta-universal-entry-observer.service"
_ENTRY = "operations/monitoring/universal_entry_shadow.py"
_SYMBOLS = frozenset({"APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"})
_REQUEST_FIELDS = {
    "schema_version", "component", "payload", "baseline", "manifest_sha256",
    "retained_journal_sha256", "producer", "source_session",
}
_SOURCE_PROBE = r'''
import json
from datetime import UTC,datetime,timedelta
import psycopg
with psycopg.connect(
    "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5 "
    "options='-c default_transaction_read_only=on'",
) as c:
    c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    c.execute("SET LOCAL statement_timeout='7000ms'")
    r=c.execute("""SELECT source_session_id,producer_release_commit,state,
                          subscribed_at,last_accepted_at
                   FROM analytics.native_public_trade_source_sessions
                   WHERE market_source_id='ms-bybit-mainnet-public-v1'
                     AND state='ACTIVE'""").fetchall()
    if len(r)!=1:raise RuntimeError("MARKET_SOURCE_ACTIVE_EPOCH_UNVERIFIED")
    session,commit,state,opened,last=r[0]
    symbols=c.execute("""SELECT external_symbol,accepted_at
        FROM analytics.native_public_trade_source_cursors
        WHERE source_session_id=%s
        ORDER BY external_symbol""",(session,)).fetchall()
    gate=c.execute("""SELECT enabled FROM control.execution_gates
                       WHERE mode='mainnet'""").fetchone()
    permissions=c.execute("""SELECT count(*) FROM
                 strategy_entry.execution_permissions WHERE enabled=true""").fetchone()
    arms=c.execute("""SELECT count(*) FROM control.live_arm_sessions
                       WHERE state='ACTIVE'""").fetchone()
    account_arms=c.execute("""SELECT count(*) FROM
                control.account_live_arm_sessions WHERE state='ACTIVE'""").fetchone()
    locks=c.execute("""SELECT count(*) FROM pg_locks WHERE locktype='advisory'
       AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
       AND classid=((hashtextextended(%s,0)>>32)&4294967295)::oid
       AND objid=(hashtextextended(%s,0)&4294967295)::oid AND objsubid=1
       AND mode='ExclusiveLock' AND granted""",
       ("cripta:market-source:native-public-trade:one-producer:v1",)*2).fetchone()
    print(json.dumps({
       "advisory_owner_count":locks[0],
       "session":session,"source_commit":commit,"state":state,
       "opened_at":opened.isoformat(),"last_accepted_at":(
           last.isoformat() if last is not None else None),
       "symbol_accepted":{s:(t.isoformat() if t else None) for s,t in symbols},
       "gate":gate[0] if gate else None,
       "permissions":permissions[0] if permissions else None,
       "arms":arms[0] if arms else None,
       "account_arms":account_arms[0] if account_arms else None,
    },sort_keys=True))
'''


def _five_cursors_ready(
    state: dict[str, object], loaded: dict[str, object],
    expected_commit: str, now: datetime,
) -> bool:
    if (state.get("session") != loaded.get("session")
            or state.get("source_commit") != expected_commit
            or state.get("advisory_owner_count") != 1):
        return False
    cursors = state.get("symbol_accepted")
    if not isinstance(cursors, dict) or set(cursors) != _SYMBOLS:
        return False
    try:
        opened = datetime.fromisoformat(str(state["opened_at"]))
        latest = datetime.fromisoformat(str(state["last_accepted_at"]))
        times = tuple(datetime.fromisoformat(value) for value in cursors.values())
    except (KeyError, TypeError, ValueError):
        return False
    # No cursor is fabricated or inferred from subscribe ACK. Every one
    # must be an actual accepted original in the NEW epoch. A quiet symbol
    # may take longer to trade; this does not relax downstream TTLs.
    return (
        all(t.utcoffset() == timedelta(0) for t in (opened, latest, *times))
        and timedelta(seconds=-2) <= now - latest < timedelta(seconds=100)
        and opened <= latest <= now + timedelta(seconds=2)
        and all(opened <= t <= latest for t in times)
    )


def parse_observer_request(raw: bytes) -> dict[str, Any]:
    _need(len(raw) <= 16384, "OBSERVER_REQUEST_BOUNDS")
    plan = json.loads(raw)
    _need(isinstance(plan, dict) and set(plan) == _REQUEST_FIELDS
          and type(plan["schema_version"]) is int and plan["schema_version"] == 1
          and plan["component"] == "ENTRY_OBSERVER", "OBSERVER_REQUEST_FIELDS")
    _need(plan["payload"] == retained.PAYLOAD and plan["baseline"] == retained.PREVIOUS
          and plan["producer"] == retained.PRODUCER
          and plan["retained_journal_sha256"] == retained.JOURNAL_SHA256,
          "OBSERVER_RETAINED_SCOPE")
    _need(isinstance(plan["source_session"], str)
          and re.fullmatch(r"[a-f0-9]{32}", plan["source_session"]) is not None
          and isinstance(plan["manifest_sha256"], str)
          and re.fullmatch(r"[a-f0-9]{64}", plan["manifest_sha256"]) is not None,
          "OBSERVER_REQUEST_IDENTITY")
    return plan


class ObserverUnitBindings(SystemdComponentBindings):
    """The prepared Observer has a complete pinned unit, not a legacy drop-in."""

    @staticmethod
    def _path(unit: str) -> Path:
        _need(unit == _UNIT, "OBSERVER_UNIT_SCOPE")
        return Path("/etc/systemd/system") / _UNIT

    def __init__(
        self, *, commit: str, old: bytes, new: bytes,
        preflight: Callable[[], object], loaded_check: Callable[[str, bool], None],
        signed_check: Callable[[], None], neighbor_check: Callable[[object], None],
    ) -> None:
        _need(new == historical.build_unit(old), "OBSERVER_UNIT_DELTA")
        super().__init__(
            component="ENTRY_OBSERVER", units=(_UNIT,), commit=commit,
            previous={_UNIT: old}, previous_running={_UNIT: False},
            preflight=preflight, loaded_check=loaded_check, signed_check=signed_check,
            neighbor_check=neighbor_check,
        )
        self.bindings = (UnitBinding(_UNIT, old, new),)


def _read_probe(root: Path, program: str) -> dict[str, Any]:
    value = json.loads(_cripta_read(
        root, str(root / "src") + ":" + str(root), ["-c", program],
        output_limit=131072,
    ))
    _need(isinstance(value, dict), "OBSERVER_PROBE_FORMAT")
    return value


def _db(root: Path, session: str) -> dict[str, Any]:
    return _read_probe(root, historical._DB_PROBE.replace(
        "__PINNED_SOURCE_SESSION__", json.dumps(session),
    ))


def _verify_candidate(
    plan: dict[str, Any], main: str, git_bytes: Callable[..., bytes],
    root: Path, old: bytes,
) -> bytes:
    for commit in (plan["payload"], plan["baseline"], plan["producer"]):
        git_bytes("merge-base", "--is-ancestor", commit, main)
    _protected(root, directory=True)
    manifest_file = root / "COMPONENT_MANIFEST.json"
    _protected(manifest_file)
    raw = manifest_file.read_bytes()
    _need(_hash(raw) == plan["manifest_sha256"], "OBSERVER_MANIFEST_DIGEST")
    meta = json.loads(raw)
    _need(meta["component"] == "ENTRY_OBSERVER" and meta["source_commit"] == plan["payload"]
          and meta["previous_component_commit"] == plan["baseline"]
          and meta["producer_commit"] == plan["producer"] and meta["migrations"] == "NONE",
          "OBSERVER_MANIFEST_SCOPE")
    previous = root.parent / plan["baseline"] / "COMPONENT_MANIFEST.json"
    _protected(previous)
    _need(_hash(previous.read_bytes()) == meta["previous_manifest_sha256"],
          "OBSERVER_PRIOR_MANIFEST")
    paths = meta["source_sha256"]
    _need(isinstance(paths, dict) and _ENTRY in paths and len(paths) <= 5000,
          "OBSERVER_MANIFEST_FILES")
    files = archive_files(git_bytes("archive", "--format=tar", plan["payload"], "--",
                                    *sorted(paths)))
    _need(set(files) == set(paths), "OBSERVER_SOURCE_FILE_SET")
    for name, data in files.items():
        path = root / name
        _protected(path)
        _need(_hash(data) == paths[name] and path.read_bytes() == data,
              "OBSERVER_SOURCE_BYTES")
    expected = set(paths) | {"COMPONENT_MANIFEST.json", "pinned_observer.service",
                             "INSTALLED_COMMIT", "COMPONENT_INSTALLED_COMMIT"}
    actual = set()
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if relative.parts[0] == ".venv":
            continue
        _protected(path, directory=path.is_dir())
        if not path.is_dir():
            actual.add(relative.as_posix())
    _need(actual == expected, "OBSERVER_ARTIFACT_FILE_SET")
    _verify_venv(root / ".venv", meta["venv_fingerprint"])
    _need(_hash((root / historical._LOCK).read_bytes()) == meta["dependency_lock_sha256"],
          "OBSERVER_DEPENDENCY_LOCK")
    historical._verify_receipt(
        SimpleNamespace(_git_read=git_bytes),
        {"candidate_receipt": historical._RECEIPT,
         "candidate_receipt_sha256": meta["candidate_receipt_sha256"]},
    )
    for marker in ("INSTALLED_COMMIT", "COMPONENT_INSTALLED_COMMIT"):
        _need((root / marker).read_text().strip() == plan["payload"], "OBSERVER_PACKAGE_COMMIT")
    new = (root / "pinned_observer.service").read_bytes()
    _need(_hash(old) == meta["rollback_unit_sha256"]
          and _hash(new) == meta["unit_sha256"]
          and new == historical.build_unit(old), "OBSERVER_UNIT_BYTES")
    return new


def _identity(root: Path) -> dict[str, Any]:
    state = _loaded(_UNIT, root, _ENTRY, commit=root.name)
    proof = historical._advisory_process_identity(state["pid"])
    _need(proof == {"pid": state["pid"], "start_ticks": int(state["ticks"]),
                    "commit": root.name} and state["restarts"] == "0",
          "OBSERVER_LOADED_IDENTITY")
    return dict(proof)


def _check_source(root: Path, session: str, producer: str) -> None:
    source = _read_probe(root, _SOURCE_PROBE)
    _need(source.get("state") == "ACTIVE"
          and all(source.get(k) == 0 for k in ("gate", "permissions", "arms", "account_arms"))
          and _five_cursors_ready(source, {"session": session}, producer, datetime.now(UTC)),
          "OBSERVER_MARKETSOURCE_DRIFT")


def _protected_neighbors(sub: str) -> dict[str, Any]:
    snapshot = _neighbors(sub, (_UNIT,))
    for unit in ("cripta-gateway-prearm@evidence.service", "cripta-real-service-broker.service"):
        snapshot["units"][unit] = _neighbor_unit(unit)
    return snapshot


def _socket_table() -> dict[str, tuple[str, str, list[int]]]:
    """Require real UNIX_DIAG data, including stderr even when ss returns zero."""
    result = subprocess.run(
        ["/usr/bin/ss", "-xnpH"], capture_output=True, text=True, timeout=5,
    )
    _need(result.returncode == 0 and not result.stderr.strip(),
          "OBSERVER_SOCKET_DIAGNOSTICS_UNAVAILABLE")
    sockets: dict[str, tuple[str, str, list[int]]] = {}
    for line in result.stdout.splitlines():
        fields = line.split(None, 8)
        if len(fields) == 9 and fields[1] == "ESTAB":
            inode = fields[5]
            _need(inode not in sockets, "OBSERVER_SOCKET_INODE_AMBIGUOUS")
            sockets[inode] = (
                fields[4], fields[7], [int(p) for p in re.findall(r"pid=(\d+)", fields[8])],
            )
    return sockets


def _socket_preflight() -> None:
    """Prove reciprocal socket inodes/PIDs inside the actual release sandbox."""
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        a, b = str(os.fstat(left.fileno()).st_ino), str(os.fstat(right.fileno()).st_ino)
        sockets = _socket_table()
        _need(a in sockets and b in sockets and sockets[a][1] == b and sockets[b][1] == a
              and os.getpid() in sockets[a][2] and os.getpid() in sockets[b][2],
              "OBSERVER_SOCKET_PREFLIGHT_UNVERIFIED")


def _observer_socket_owners(backend_pids: list[int]) -> list[dict[str, Any]]:
    if not backend_pids:
        return []
    sockets = _socket_table()
    owners = []
    for backend in backend_pids:
        peers = {
            client
            for inode, (path, peer, pids) in sockets.items()
            if path == "/var/run/postgresql/.s.PGSQL.5432" and backend in pids
            and peer in sockets and sockets[peer][1] == inode
            for client in sockets[peer][2]
        }
        process = (
            historical._advisory_process_identity(next(iter(peers))) if len(peers) == 1
            else {"pid": None, "start_ticks": None, "commit": None}
        )
        owners.append({"backend_pid": backend, **process})
    return owners


def _reconcile_advanced_checkpoint(
    saved: dict[str, Any], current: dict[str, Any], evidence: retained.RetainedEvidence,
) -> None:
    """A verified stopped rollback may have durably advanced, never rewind it."""
    retained.validate_retained(saved, evidence)
    _need(set(saved) == set(current) and all(
        saved[k] == current[k] for k in saved if k not in ("rows", "boundaries")
    ), "OBSERVER_ADVANCED_CHECKPOINT_OTHER_DRIFT")
    _need(gap.validate_sample(
        current, saved, saved, session=evidence.session, producer=retained.PRODUCER,
        payload=retained.PAYLOAD, cutover=evidence.original_cutover,
        startup=True, contained=True,
    ), "OBSERVER_ADVANCED_CHECKPOINT_LINEAGE")
    _need(set(current["boundaries"]) == set(saved["boundaries"]) == {"5", "15"}
          and all(gap.stamp(saved["boundaries"][tf]) <= gap.stamp(value) <= datetime.now(UTC)
                  for tf, value in current["boundaries"].items()),
          "OBSERVER_ADVANCED_BOUNDARY_DRIFT")


def _observer_backup(root: Path, request_sha: str, attempt: int) -> Path:
    _need(attempt >= 1, "OBSERVER_ATTEMPT_NUMBER")
    suffix = "" if attempt == 1 else ".attempt-" + str(attempt)
    return root / ("observer-component-" + request_sha + suffix)


def _reconcile_observer_attempt(
    journal: Path, backup_root: Path, request_sha: str, main: str,
    old: bytes, new: bytes, neighbors: dict[str, Any], initial: dict[str, Any],
    retained_sha: str, evidence: retained.RetainedEvidence | None = None,
) -> int:
    """Retry only a reconciled exact rollback, never an unknown owner."""
    _protected(journal)
    events = [json.loads(line) for line in journal.read_bytes().splitlines()]
    admissions = [i for i, row in enumerate(events) if row["phase"] == "ADMISSION"]
    _need(bool(admissions) and all(events[i]["request_sha256"] == request_sha
                                  for i in admissions), "OBSERVER_ADMISSION_IDENTITY")
    prior = events[admissions[-1]]
    _need(prior["main"] != main and re.fullmatch(r"[0-9a-f]{40}", prior["main"]) is not None,
          "OBSERVER_RETRY_REQUIRES_REPAIRED_SOURCE")
    phases = [row["phase"] for row in events[admissions[-1]:]]
    expected = [
        "ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT",
        "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
        "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_OBSERVER_NEIGHBOR_DRIFT",
        "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
        "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT", "ROLLBACK_IDENTITY_VERIFIED",
        "COMPONENT_ROLLBACK_CAUSE:COMPONENT_HOST_OBSERVER_NEIGHBOR_DRIFT",
    ]
    advanced = [
        *expected[:7], "DEPLOY_SIGNED_VERIFIED", "COMPONENT_RUNTIME_ACCEPTANCE_PENDING",
        "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_OBSERVER_SOCKET_OWNER_DRIFT",
        *expected[8:-1], "ROLLBACK_SIGNED_VERIFIED", "COMPONENT_ROLLBACK_VERIFIED",
    ]
    _need(phases in (expected, advanced), "OBSERVER_PRIOR_OUTCOME_UNKNOWN")
    backup = _observer_backup(backup_root, request_sha, len(admissions))
    _protected(backup, directory=True)
    _protected(backup / "manifest.json")
    _protected(backup / "prior.service")
    saved = json.loads((backup / "manifest.json").read_bytes())
    _need(saved["main"] == prior["main"] and saved["prior_unit_sha256"] == _hash(old)
          and saved["candidate_unit_sha256"] == _hash(new)
          and (backup / "prior.service").read_bytes() == old
          and saved["retained_journal_sha256"] == retained_sha
          and _neighbor_prior_matches(saved["neighbors"], neighbors),
          "OBSERVER_PRIOR_ROLLBACK_DRIFT")
    if phases == advanced:
        _need(evidence is not None, "OBSERVER_ADVANCED_EVIDENCE_MISSING")
        assert evidence is not None
        _reconcile_advanced_checkpoint(saved["initial"], initial, evidence)
    else:
        _need(saved["initial"] == initial, "OBSERVER_PRIOR_ROLLBACK_DRIFT")
    return len(admissions) + 1


def run_observer_release(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path,
    private_root: Path, sub: str,
) -> str:
    """Called only under the existing release lock AFTER private acceptance."""
    plan = parse_observer_request(raw)
    source_check()
    root = component_release_root("ENTRY_OBSERVER", plan["payload"])
    owner = root.parent.parent
    consumed = owner / "journal" / (root.name + ".gap-v1.jsonl")
    _protected(consumed)
    evidence = retained.journal_evidence(consumed.read_bytes())
    _need(evidence.session == plan["source_session"], "OBSERVER_RETAINED_SESSION")
    historical.SOURCE_SESSION = evidence.session
    historical._GAP = gap
    journal = state_root / ("observer-component-" + _hash(raw) + ".jsonl")
    loaded_marker = owner / "journal" / (root.name + ".loaded.json")
    if journal.exists():
        _protected(journal)
        last = json.loads(journal.read_bytes().splitlines()[-1])
        if last["phase"] == "OBSERVER_RELEASE_COMMITTED":
            _protected(loaded_marker)
            receipt = json.loads(loaded_marker.read_bytes())
            _need(receipt["loaded_commit"] == root.name and receipt["identity"] == _identity(root),
                  "OBSERVER_ACCEPTED_IDENTITY_DRIFT")
            _ready_signed(private_root, sub)
            return "COMPONENT_ALREADY_ACCEPTED"
    _need(not loaded_marker.exists() and not loaded_marker.is_symlink(),
          "OBSERVER_PRIOR_RECEIPT_PRESENT")
    unit_path = ObserverUnitBindings._path(_UNIT)
    old = ObserverUnitBindings._read(unit_path)
    _need(old is not None, "OBSERVER_PRIOR_UNIT")
    assert old is not None
    state = _unit(_UNIT)
    _need(state["ActiveState"] == "inactive" and state["MainPID"] == "0"
          and not state["DropInPaths"] and state["FragmentPath"] == str(unit_path)
          and state["WorkingDirectory"] == str(root.parent / plan["baseline"]),
          "OBSERVER_PRIOR_INACTIVE_IDENTITY")
    new = _verify_candidate(plan, reviewed_main, git_bytes, root, old)
    backup = _fresh_backup()
    _socket_preflight()
    initial = _db(root, evidence.session)
    original_retained_rows = evidence.rows
    _check_source(root, evidence.session, plan["producer"])
    preflight = _read_probe(root, historical._CANDIDATE_PROBE.replace(
        "__PINNED_SOURCE_SESSION__", json.dumps(evidence.session),
    ))
    _need(preflight["source_commit"] == root.name and preflight["session"] == evidence.session
          and preflight["producer"] == plan["producer"] and preflight["bundles"] == 2
          and set(preflight["symbols"]) == _SYMBOLS, "OBSERVER_CANDIDATE_PREFLIGHT")
    neighbors = _protected_neighbors(sub)
    signed_before = _ready_signed(private_root, sub)
    _, at = _signed_state(signed_before)
    rolling = RollingSignedRecovery(signed_before["recovery_snapshot"], observed_at=at)
    previous = initial
    cutover: datetime | None = None
    accepted: dict[str, Any] = {}
    identity: dict[str, Any] = {}
    request_sha = _hash(raw)
    _protected(backup_root, directory=True)
    attempt = 1
    if journal.exists():
        attempt = _reconcile_observer_attempt(
            journal, backup_root, request_sha, reviewed_main, old, new, neighbors,
            initial, plan["retained_journal_sha256"], evidence,
        )
        # The consumed receipt remains immutable; only a reconciled new
        # stopped checkpoint is the baseline for the next acceptance window.
        evidence = replace(evidence, rows=initial["rows"])
    retained.validate_retained(initial, evidence)
    backup_dir = _observer_backup(backup_root, request_sha, attempt)
    backup_dir.mkdir(mode=0o700)
    _write(backup_dir / "prior.service", old, 0, 0o400)
    _write(backup_dir / "manifest.json", _json({
        "main": reviewed_main, "backup": backup, "prior_unit_sha256": _hash(old),
        "candidate_unit_sha256": _hash(new), "neighbors": neighbors,
        "retained_journal_sha256": plan["retained_journal_sha256"],
        "initial": initial,
    }), 0, 0o600)
    _syncdir(backup_dir)
    _syncdir(backup_root)
    if attempt == 1:
        _write(journal, _json({"phase": "ADMISSION", "main": reviewed_main,
                               "request_sha256": request_sha}) + b"\n", 0, 0o600)
        _syncdir(state_root)
    else:
        _record(journal, "ADMISSION", main=reviewed_main, request_sha256=request_sha,
                attempt=attempt, prior_outcome="EXACT_ROLLBACK_RECONCILED",
                prior_journal_sha256=_hash(journal.read_bytes()))

    def record(phase: str) -> None:
        nonlocal cutover
        if phase == "DEPLOY_START_INTENT":
            cutover = datetime.now(UTC)
        _record(journal, phase)

    def check_neighbors(prior: object) -> None:
        _need(_protected_neighbors(sub) == prior, "OBSERVER_NEIGHBOR_DRIFT")

    def before() -> object:
        source_check()
        check_neighbors(neighbors)
        _need(_db(root, evidence.session) == initial, "OBSERVER_PRESTART_DB_DRIFT")
        retained.validate_retained(initial, evidence)
        _socket_preflight()
        _need(ObserverUnitBindings._read(unit_path) == old, "OBSERVER_PRIOR_UNIT_DRIFT")
        _need(_hash((root / "COMPONENT_MANIFEST.json").read_bytes())
              == plan["manifest_sha256"], "OBSERVER_PREPARED_MANIFEST_DRIFT")
        return neighbors

    def loaded_check(unit: str, candidate: bool) -> None:
        _need(unit == _UNIT and candidate, "OBSERVER_LOADED_SCOPE")
        _identity(root)

    def signed_check() -> None:
        nonlocal previous
        check_neighbors(neighbors)
        current = _ready_signed(private_root, sub)
        _, observed_at = _signed_state(current)
        rolling.refresh(current["recovery_snapshot"], observed_at=observed_at)
        if _unit(_UNIT)["MainPID"] == "0":
            db = _db(root, evidence.session)
            gap.validate_sample(
                db, initial, previous, session=evidence.session,
                producer=plan["producer"], payload=root.name,
                cutover=evidence.original_cutover, startup=True, contained=True,
            )
            _need(db["observer_locks"] == 0, "OBSERVER_ROLLBACK_OWNER_PRESENT")
            previous = db

    binding = ObserverUnitBindings(
        commit=root.name, old=old, new=new, preflight=before, loaded_check=loaded_check,
        signed_check=signed_check, neighbor_check=check_neighbors,
    )

    def sample_signed() -> dict[str, Any]:
        proof = _signed(private_root)
        decision, observed_at = _signed_state(proof)
        if decision == "SIGNED_FLAT":
            rolling.refresh(proof["recovery_snapshot"], observed_at=observed_at)
        else:
            rolling.require_coverage(observed_at=observed_at)
        return proof

    def collect(*, startup: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        nonlocal previous
        binding.verify(candidate=True)
        _need(_identity(root) == identity, "OBSERVER_PROCESS_DRIFT")
        check_neighbors(neighbors)
        _check_source(root, evidence.session, plan["producer"])
        db = _db(root, evidence.session)
        _need(db["owner_count"] == db["observer_locks"], "OBSERVER_OWNER_PARITY")
        owners = _observer_socket_owners(db["owner_pids"])
        _need(len(owners) == db["observer_locks"], "OBSERVER_SOCKET_OWNER_COUNT")
        if not all(all(row.get(k) == identity[k] for k in identity) for row in owners):
            _record(journal, "OBSERVER_SOCKET_OWNER_REJECTED", expected=identity, owners=owners)
            raise RuntimeError("COMPONENT_HOST_OBSERVER_SOCKET_OWNER_DRIFT")
        if startup and db["owner_count"] == 0:
            retained.validate_retained(db, evidence)
            ready, status = False, {}
        else:
            gap.validate_sample(
                db, initial, previous, session=evidence.session, producer=plan["producer"],
                payload=root.name, cutover=evidence.original_cutover, startup=startup,
            )
            assert cutover is not None
            if startup:
                ready, status = historical._status_for_startup(cutover)
            else:
                status = json.loads(historical._STATUS.read_bytes())
                ready = historical._ready_status(status)
            fresh = (
                "updated_at" in status and gap.stamp(status["updated_at"]) >= cutover
            )
            if fresh and (status.get("reason") in (
                "R06_PUBLICATION_AGE_WAIT", "R06_DISPATCH_PIN_EXPIRED",
            ) or status.get("state") == "DEGRADED_WAITING_CLOSED_REF"):
                historical._assert_degraded_fence(db, status)
        _need(_identity(root) == identity, "OBSERVER_PROCESS_DRIFT")
        previous = db
        return {
            "identity": dict(identity), "owner_count": db["owner_count"], "owners": owners,
            "financial": db["financial"], "financial_counts": db["counts"],
            "observer_ready": ready,
        }, db

    def accept() -> None:
        nonlocal identity, accepted
        identity = _identity(root)
        deadline = time.monotonic() + 660
        seen_owner = False
        while time.monotonic() < deadline:
            sample, db = collect(startup=True)
            if seen_owner:
                _need(db["owner_count"] == 1, "OBSERVER_STARTUP_OWNER_LOST")
            seen_owner = seen_owner or db["owner_count"] == 1
            proof = sample_signed()
            decision, _ = _signed_state(proof)
            _record(journal, "OBSERVER_STARTUP_SAMPLE", sample=sample)
            prior_rows = gap.rows_by_scope(initial["rows"])
            rows = gap.rows_by_scope(db["rows"])
            if (sample["observer_ready"] and seen_owner and decision == "SIGNED_FLAT"
                    and all(rows[k]["last_publication_id"] > prior_rows[k]["last_publication_id"]
                            for k in prior_rows)):
                break
            time.sleep(2)
        else:
            raise RuntimeError("COMPONENT_HOST_OBSERVER_STARTUP_TIMEOUT")
        accepted = retained.run_retained_acceptance(
            initial, evidence, identity, proof, collect=collect, collect_signed=sample_signed,
            monotonic=time.monotonic, sleep=time.sleep,
            record=lambda phase, fields: _record(journal, phase, **fields),
        )
        assert cutover is not None
        log = subprocess.run([
            "/usr/bin/journalctl", "-b", "-u", _UNIT, "--since",
            cutover.strftime("%Y-%m-%d %H:%M:%S UTC"), "--no-pager",
        ], capture_output=True, text=True, timeout=20)
        _need(log.returncode == 0 and not re.search(
            r"NativeSourceProofUnavailable|status=4[23]|Main process exited|"
            r"Traceback|R06_PG_ONLY_BLOCKED", log.stdout,
        ), "OBSERVER_TERMINAL_RUNTIME_FAULT")
        accepted["closed_ref_events"] = historical._closed_ref_events(log.stdout)
        accepted["publication_age_events"] = historical._age_events(log.stdout)
        sample, _ = collect()
        _need(sample["observer_ready"], "OBSERVER_FINAL_NOT_READY")
        _need(_hash(consumed.read_bytes()) == plan["retained_journal_sha256"],
              "OBSERVER_CONSUMED_JOURNAL_DRIFT")

    # Exact prior full unit was already physically restored by the consumed
    # run, now re-attested with the retained DB state and fresh signed FLAT.
    # Avoid a deliberate second Observer start that would advance checkpoints
    # before the retained-resume acceptance. The generic rollback remains live.
    result = transition_component(binding, record=record, exercise_rollback=False, accept=accept)
    _need(result == "COMPONENT_RUNTIME_ACCEPTED" and bool(accepted), "OBSERVER_ACCEPTANCE")
    receipt = {
        **accepted, "state": "OBSERVER_RETAINED_RESUME_PASS", "component": "ENTRY_OBSERVER",
        "installed_commit": root.name, "loaded_commit": root.name, "identity": identity,
        "pid": identity["pid"], "process_start_ticks": identity["start_ticks"],
        "financial_mutation": False, "neighbors_unchanged": True,
        "financial_counts_unchanged": True, "signed_identities_unchanged": True,
        "registration": "RETAINED_UNCHANGED",
        "original_retained_checkpoints": original_retained_rows,
        "resume_baseline_sha256": _hash(_json(initial)),
    }
    _write(loaded_marker, _json(receipt) + b"\n", 0, 0o440)
    _syncdir(loaded_marker.parent)
    _record(journal, "OBSERVER_RELEASE_COMMITTED", receipt_sha256=_hash(_json(receipt)),
            loaded_commit=root.name)
    return result

"""ENTRY_OBSERVER adapter for the existing component release transaction.

The old consumed GAP controller is not executed or resealed. Only its existing
read-only evidence functions and exact prepared unit are reused. The generic
SystemdComponentBindings owns all stop/start/rollback operations. Retained
registrations and historical cursors remain immutable; a successor adopts its\nrelease identity through the canonical append-only bridge transaction.
"""
from __future__ import annotations

import grp
import hashlib
import json
import os
import re
import shutil
import socket
import stat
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
    ComponentGenerationJournal,
    _ENV,
    _cripta_read,
    _release_backup,
    _hash,
    _json,
    _loaded,
    _need,
    _neighbor_prior_matches,
    _neighbor_unit,
    _neighbors,
    _protected,
    _record,
    _syncdir,
    _unit,
    _verify_rollback_checkpoint,
    _verify_venv,
    _write,
    archive_files,
    record_deferred_activation,
)
from component_release_runtime import (
    FullUnitComponentBindings,
    activate_component_generation,
    component_release_root,
    generation_progress,
    observer_dependency_binding,
    observer_recovery_successor_binding,
    prove_automatic_restart,
    read_component_generation,
    resume_component_generation_rollback,
    retryable_verified_rollback,
    rollback_component_generation,
    select_component_generation,
    transition_component,
)

from observer_signed_stability_865 import ReleaseTiming, SignedStabilityWindow

HistoricalNeighborMatcher = Callable[[dict[str, Any], dict[str, Any]], bool]

_UNIT = "cripta-universal-entry-observer.service"
_ENTRY = "operations/monitoring/universal_entry_shadow.py"
_SYMBOLS = frozenset({"APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"})
_REQUEST_FIELDS = {
    "schema_version", "component", "payload", "baseline", "manifest_sha256",
    "retained_journal_sha256", "producer", "source_session",
}
_SUCCESSOR_FIELDS = (_REQUEST_FIELDS - {"manifest_sha256"}) | {
    "baseline_manifest_sha256", "prior_receipt_sha256", "prior_request_sha256",
}
_GUARDED_SUCCESSOR_FIELDS = _SUCCESSOR_FIELDS | {"superseded_request_sha256"}
_GENERATION_SUCCESSOR_FIELDS = {
    "schema_version", "component", "payload", "baseline", "producer",
    "source_session", "baseline_manifest_sha256", "prior_request_sha256",
    "prior_request_main",
}
_RESUME = "operations/monitoring/r06_entry_resume.py"
_REQUEST = "operations/infrastructure/component_release_observer_request.json"
_WORKER = "operations/monitoring/r06_pg_only_entry.py"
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


# A historical GAP is not an ABI error or an active epoch. This bounded
# read-only query distinguishes the known terminal prerequisite from an
# unknown/mismatched source. It never rebinds the historical request.
_RETAINED_SOURCE_PROBE = r'''
import json
import psycopg
with psycopg.connect(
    "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5 "
    "options='-c default_transaction_read_only=on -c statement_timeout=7000'",
) as c:
    c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    rows=c.execute("""SELECT source_session_id,producer_release_commit,state,ended_at
        FROM analytics.native_public_trade_source_sessions
        WHERE market_source_id='ms-bybit-mainnet-public-v1'
          AND (source_session_id=%s OR state='ACTIVE') ORDER BY source_session_id""",
        (__PINNED_SOURCE_SESSION__,)).fetchall()
    locks=c.execute("""SELECT count(*) FROM pg_locks WHERE locktype='advisory'
       AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
       AND classid=((hashtextextended(%s,0)>>32)&4294967295)::oid
       AND objid=(hashtextextended(%s,0)&4294967295)::oid AND objsubid=1
       AND mode='ExclusiveLock' AND granted""",
       ("cripta:market-source:native-public-trade:one-producer:v1",)*2).fetchone()
    print(json.dumps({"rows":[[s,p,state,end is not None] for s,p,state,end in rows],
                      "owners":locks[0]}))
'''


def _retained_source_terminal_gap(
    proof: dict[str, Any], session: str, producer: str,
) -> bool:
    rows = proof.get("rows")
    _need(isinstance(rows, list) and all(
        isinstance(row, list) and len(row) == 4 and type(row[3]) is bool
        for row in rows
    ), "OBSERVER_SOURCE_PROOF_FORMAT")
    pinned = [row for row in rows if row[0] == session]
    active = [row for row in rows if row[2] == "ACTIVE"]
    _need(len(pinned) == 1 and pinned[0][1] == producer
          and len(active) == 1 and active[0][1] == producer
          and not active[0][3] and type(proof.get("owners")) is int
          and proof["owners"] == 1, "OBSERVER_MARKETSOURCE_DRIFT")
    if pinned[0][2:] == ["GAP", True]:
        _need(len(rows) == 2 and active[0][0] != session,
              "OBSERVER_MARKETSOURCE_DRIFT")
        return True
    _need(len(rows) == 1 and pinned[0] == active[0], "OBSERVER_MARKETSOURCE_DRIFT")
    return False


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
    _need(isinstance(plan, dict) and type(plan.get("schema_version")) is int
          and plan.get("component") == "ENTRY_OBSERVER", "OBSERVER_REQUEST_FIELDS")
    # Schema 5 requests a new future-only generation from a terminal GAP;
    # schema 4 remains the existing same-ACTIVE-epoch bridge.
    if plan["schema_version"] in (4, 5):
        _need(set(plan) == _GENERATION_SUCCESSOR_FIELDS
              and all(isinstance(plan[k], str) and re.fullmatch(r"[a-f0-9]{40}", plan[k])
                      for k in ("payload", "baseline", "producer", "prior_request_main"))
              and plan["payload"] != plan["baseline"]
              and all(isinstance(plan[k], str) and re.fullmatch(r"[a-f0-9]{64}", plan[k])
                      for k in ("baseline_manifest_sha256", "prior_request_sha256"))
              and isinstance(plan["source_session"], str)
              and re.fullmatch(r"[a-f0-9]{32}", plan["source_session"]),
              "OBSERVER_GENERATION_SUCCESSOR_REQUEST")
        return plan
    if plan["schema_version"] in (2, 3):
        guarded = plan["schema_version"] == 3
        fields = _GUARDED_SUCCESSOR_FIELDS if guarded else _SUCCESSOR_FIELDS
        _need(set(plan) == fields
              and all(isinstance(plan[k], str) and re.fullmatch(r"[a-f0-9]{40}", plan[k])
                      for k in ("payload", "baseline", "producer"))
              and plan["baseline"] == retained.PAYLOAD
              and plan["payload"] != plan["baseline"] and plan["producer"] == retained.PRODUCER
              and plan["retained_journal_sha256"] == retained.JOURNAL_SHA256
              and all(isinstance(plan[k], str) and re.fullmatch(r"[a-f0-9]{64}", plan[k])
                      for k in ("baseline_manifest_sha256", "prior_receipt_sha256",
                                "prior_request_sha256"))
              and isinstance(plan["source_session"], str)
              and re.fullmatch(r"[a-f0-9]{32}", plan["source_session"]),
              "OBSERVER_SUCCESSOR_REQUEST")
        if guarded:
            _need(isinstance(plan["superseded_request_sha256"], str)
                  and re.fullmatch(r"[a-f0-9]{64}", plan["superseded_request_sha256"]),
                  "OBSERVER_SUPERSEDED_REQUEST_IDENTITY")
        return plan
    _need(set(plan) == _REQUEST_FIELDS and plan["schema_version"] == 1,
          "OBSERVER_REQUEST_FIELDS")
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


class ObserverUnitBindings(FullUnitComponentBindings):
    """The prepared Observer has a complete pinned unit, not a legacy drop-in."""

    @staticmethod
    def _path(unit: str) -> Path:
        _need(unit == _UNIT, "OBSERVER_UNIT_SCOPE")
        return Path("/etc/systemd/system") / _UNIT

    def __init__(
        self, *, commit: str, old: bytes, new: bytes,
        preflight: Callable[[], object], loaded_check: Callable[[str, bool], None],
        signed_check: Callable[[], None] | None, neighbor_check: Callable[[object], None],
        prior_commit: str | None = None, scope_check: Callable[[], None] | None = None,
        rollback_scope_check: Callable[[], None] | None = None,
        generation_check: Callable[[dict[str, str]], None] | None = None,
    ) -> None:
        _need(rollback_scope_check is None or (scope_check is not None and signed_check is None),
              "OBSERVER_ROLLBACK_PROOF_SCOPE")
        self._rollback_scope_check = rollback_scope_check
        self._generation_check = generation_check
        self.prior_commit = prior_commit
        expected = (historical.build_unit(old) if prior_commit is None
                    else _successor_unit(old, prior_commit, commit))
        _need(new == expected, "OBSERVER_UNIT_DELTA")
        super().__init__(
            component="ENTRY_OBSERVER", commit=commit, prior_commit=prior_commit,
            old=old, new=new, previous_running=False,
            preflight=preflight, loaded_check=loaded_check, signed_check=signed_check,
            neighbor_check=neighbor_check, scope_check=scope_check,
        )

    def _verify_generation_running(self, unit: str, state: dict[str, str]) -> None:
        if self._generation_check is None:
            super()._verify_generation_running(unit, state)
        else:
            _need(unit == _UNIT, "OBSERVER_GENERATION_LOADED_SCOPE")
            self._generation_check(state)

    def _verify_service_state(
        self, unit: str, state: dict[str, str], *, candidate: bool, initial: bool = False,
    ) -> None:
        if (self.prior_commit is not None and initial and not candidate
                and state["ActiveState"] == "failed" and state["SubState"] == "failed"
                and state["MainPID"] == "0"):
            return
        if candidate and self._generation_check is not None:
            _need(state["ActiveState"] == "active" and state["SubState"] == "running"
                  and int(state["MainPID"]) > 0, "OBSERVER_GENERATION_LIVENESS")
            self._verify_generation_running(unit, state)
            return
        super()._verify_service_state(unit, state, candidate=candidate, initial=initial)


    def verify_rollback_scope(self) -> None:
        if self._rollback_scope_check is None:
            super().verify_rollback_scope()
        else:
            self.prove_stopped()
            self._rollback_scope_check()


def _read_probe(root: Path, program: str) -> dict[str, Any]:
    try:
        value = json.loads(_cripta_read(
            root, str(root / "src") + ":" + str(root), ["-c", program],
            output_limit=131072,
        ))
    except subprocess.TimeoutExpired:
        raise RuntimeError("COMPONENT_HOST_OBSERVER_DB_READ_TIMEOUT") from None
    _need(isinstance(value, dict), "OBSERVER_PROBE_FORMAT")
    return value


def _db(root: Path, session: str, *, include_bridges: bool = False,
        terminal_history: bool = False, rollback_history: bool = False,
        probe: Callable[[Path, str], dict[str, Any]] | None = None) -> dict[str, Any]:
    program = historical._DB_PROBE.replace("__PINNED_SOURCE_SESSION__", json.dumps(session))
    _need(not (terminal_history and rollback_history), "OBSERVER_TERMINAL_HISTORY_SCOPE")
    if terminal_history or rollback_history:
        _need(rollback_history or include_bridges, "OBSERVER_TERMINAL_HISTORY_SCOPE")
        # The historical session's actual terminal state, not the unrelated
        # current producer epoch. Prove the retained cursor did not advance
        # after termination, in the SAME repeatable-read transaction.
        token = """WHERE market_source_id='ms-bybit-mainnet-public-v1' AND state='ACTIVE'"""
        _need(program.count(token) == 1, "OBSERVER_TERMINAL_PROBE_SCOPE")
        program = program.replace(token, """WHERE market_source_id='ms-bybit-mainnet-public-v1'
          AND source_session_id=%s AND state='GAP' AND ended_at IS NOT NULL
          AND NOT EXISTS (
            SELECT 1 FROM strategy_entry.p90_scoped_native_consumer_checkpoints cp
            WHERE cp.source_session_id=analytics.native_public_trade_source_sessions.source_session_id
              AND cp.checked_at>analytics.native_public_trade_source_sessions.ended_at
          )""", 1)
        token = '          )""").fetchall()'
        _need(program.count(token) == 1, "OBSERVER_TERMINAL_PROBE_SCOPE")
        program = program.replace(token, '          )""",(session,)).fetchall()', 1)
        if rollback_history:
            token = "AND source_session_id=%s AND state='GAP' AND ended_at IS NOT NULL"
            _need(program.count(token) == 1, "OBSERVER_TERMINAL_PROBE_SCOPE")
            program = program.replace(token, """AND source_session_id=%s
              AND ((state='ACTIVE' AND ended_at IS NULL)
                   OR (state='GAP' AND ended_at IS NOT NULL))""", 1)
        program = program.replace("R06_ACTIVE_SOURCE_UNVERIFIED",
                                  "R06_TERMINAL_SOURCE_UNVERIFIED", 1)
    if include_bridges:
        token = '    print(json.dumps({"source":'
        _need(program.count(token) == 1, "OBSERVER_BRIDGE_PROBE_SCOPE")
        program = program.replace(token, '''
    bridge_rows=docs("SELECT to_jsonb(b) FROM strategy_entry.p90_r06_checkpoint_release_bridges b "
                     "ORDER BY to_jsonb(b)::text")
    print(json.dumps({"bridge_rows":bridge_rows,"source":''', 1)
    return (probe or _read_probe)(root, program)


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


def _identity(root: Path, *, expected_restarts: int = 0) -> dict[str, Any]:
    state = _loaded(_UNIT, root, _ENTRY, commit=root.name)
    proof = historical._advisory_process_identity(state["pid"])
    _need(proof == {"pid": state["pid"], "start_ticks": int(state["ticks"]),
                    "commit": root.name} and state["restarts"] == str(expected_restarts),
          "OBSERVER_LOADED_IDENTITY")
    return dict(proof)


def _check_source(root: Path, session: str, producer: str) -> None:
    source = _read_probe(root, _SOURCE_PROBE)
    _need(source.get("state") == "ACTIVE"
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


def _verify_stopped_rollback_history(
    initial: dict[str, Any], previous: dict[str, Any], current: dict[str, Any],
    evidence: retained.RetainedEvidence, producer: str,
) -> None:
    """A restored stopped unit does not depend on a new upstream epoch.

    The read-only pinned snapshot proves the original source and retained
    lineage. It cannot authorize startup or establish live readiness.
    """
    _need(current["owner_count"] == current["observer_locks"] == 0
          and current.get("owner_pids", []) == [], "OBSERVER_ROLLBACK_OWNER_PRESENT")
    terminal = current["source"] == [evidence.session, producer, "GAP"]
    _need(current["source"] == [evidence.session, producer, "GAP" if terminal else "ACTIVE"],
          "OBSERVER_ROLLBACK_SOURCE_IDENTITY")
    _need(current.get("bridge_rows") == initial.get("bridge_rows"),
          "OBSERVER_ROLLBACK_BRIDGE_DRIFT")
    _need(gap.validate_sample(
        current, initial, previous, session=evidence.session, producer=producer,
        payload=evidence.payload, cutover=evidence.original_cutover,
        startup=True, contained=True, bootstrap_payload=evidence.bootstrap_payload,
        technical_retained=True, historical_terminal=terminal,
    ), "OBSERVER_ROLLBACK_CHECKPOINT_LINEAGE")
    _need(set(current["boundaries"]) == set(previous["boundaries"]) == {"5", "15"}
          and all(gap.stamp(previous["boundaries"][tf]) <= gap.stamp(value) <= datetime.now(UTC)
                  for tf, value in current["boundaries"].items()),
          "OBSERVER_ROLLBACK_BOUNDARY_DRIFT")


def _reconcile_advanced_checkpoint(
    saved: dict[str, Any], current: dict[str, Any], evidence: retained.RetainedEvidence,
    *, technical_retained: bool = False, terminal_history: bool = False,
) -> None:
    """A verified stopped rollback may have durably advanced, never rewind it."""
    retained.validate_retained(saved, evidence, technical_retained=technical_retained)
    allowed = {"rows", "boundaries"}
    if terminal_history:
        _need(technical_retained and current["source"] ==
              [evidence.session, retained.PRODUCER, "GAP"]
              and current["observer_locks"] == current["owner_count"] == 0,
              "OBSERVER_TERMINAL_HISTORY_SCOPE")
        allowed.add("source")
    if technical_retained:
        allowed.update(("financial", "counts"))
        gap.financial_observation(current)
    _need(set(saved) == set(current) and all(
        saved[k] == current[k] for k in saved if k not in allowed
    ), "OBSERVER_ADVANCED_CHECKPOINT_OTHER_DRIFT")
    _need(gap.validate_sample(
        current, saved, saved, session=evidence.session, producer=retained.PRODUCER,
        payload=evidence.payload, bootstrap_payload=evidence.bootstrap_payload,
        cutover=evidence.original_cutover, startup=True, contained=True,
        technical_retained=technical_retained, historical_terminal=terminal_history,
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


# Only PostgreSQL's explicit transaction-abort result permits automatic
# retry. A timeout, launch failure, unknown COMMIT result or other SQLSTATE
# never enters this loop. Each invocation starts a fresh child/transaction.
_ADOPTION_RETRY_DELAYS = (0.25, 0.75, 1.5)
_ADOPTION_SERIALIZATION_FAILURE = re.compile(
    r"COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC=1:"
    r"(?:TRANSACTION|OWNER_LOCK|FINANCIAL_GATE|CURSOR_COMPARE|EPOCH|"
    r"BASELINE_COMPATIBILITY|REGISTER_BASELINE|REGISTER|BRIDGE|COMMIT):"
    r"SerializationFailure:40001:NONE"
)


def _successor_retry_history(
    journal: Path, request_sha: str, main: str, git_bytes: Callable[..., bytes],
) -> tuple[str, list[dict[str, Any]]]:
    """Only a pre-cutover intent is eligible; never discard earlier attempts."""
    _protected(journal)
    raw_lines = journal.read_bytes().splitlines(keepends=True)
    events = [json.loads(line) for line in raw_lines]
    admissions = [i for i, row in enumerate(events) if row["phase"] == "ADMISSION"]
    _need(bool(admissions) and admissions[0] == 0, "OBSERVER_SUCCESSOR_ADMISSION_IDENTITY")
    prior_mains: set[str] = set()
    for attempt, index in enumerate(admissions, start=1):
        end = admissions[attempt] if attempt < len(admissions) else len(events)
        admission = events[index]
        prior_main = admission.get("main", "")
        _need(admission.get("request_sha256") == request_sha
              and re.fullmatch(r"[0-9a-f]{40}", prior_main) is not None
              and prior_main != main and prior_main not in prior_mains,
              "OBSERVER_SUCCESSOR_RETRY_REQUIRES_REPAIRED_SOURCE")
        git_bytes("merge-base", "--is-ancestor", prior_main, main)
        prior_mains.add(prior_main)
        if attempt > 1:
            _need(admission.get("attempt") == attempt
                  and admission.get("prior_outcome") == "EXACT_ADOPTION_RECONCILED"
                  and admission.get("prior_journal_sha256") == _hash(b"".join(raw_lines[:index])),
                  "OBSERVER_SUCCESSOR_RETRY_HISTORY")
        segment = events[index:end]
        phases = [row["phase"] for row in segment]
        _need(phases[:2] == ["ADMISSION", "SUCCESSOR_ADOPTION_INTENT"],
              "OBSERVER_SUCCESSOR_PRIOR_OUTCOME_UNKNOWN")
        retries = segment[2:-1] if phases[-1] == "SUCCESSOR_ADOPTION_FAILED" else segment[2:]
        _need(len(retries) <= len(_ADOPTION_RETRY_DELAYS) and all(
            row["phase"] == "SUCCESSOR_ADOPTION_SERIALIZATION_RETRY"
            and row.get("retry_number") == number
            and _ADOPTION_SERIALIZATION_FAILURE.fullmatch(str(row.get("reason", "")))
            is not None
            for number, row in enumerate(retries, start=1)
        ), "OBSERVER_SUCCESSOR_PRIOR_OUTCOME_UNKNOWN")
    return events[0]["main"], events


def _reconcile_successor_attempt(
    journal: Path, backup_root: Path, request_sha: str, main: str,
    old: bytes, new: bytes, neighbors: dict[str, Any], initial: dict[str, Any],
    retained_sha: str, git_bytes: Callable[..., bytes], *,
    historical_neighbors: HistoricalNeighborMatcher = _neighbor_prior_matches,
    technical_retained: bool = False,
) -> int:
    """Require the exact original stopped state before retrying adoption."""
    _, events = _successor_retry_history(journal, request_sha, main, git_bytes)
    admissions = [row for row in events if row["phase"] == "ADMISSION"]
    attempt = len(admissions)
    backup = _observer_backup(backup_root, request_sha, attempt)
    _protected(backup, directory=True)
    _protected(backup / "manifest.json")
    _protected(backup / "prior.service")
    saved = json.loads((backup / "manifest.json").read_bytes())
    intent = next(row for row in reversed(events) if row["phase"] == "SUCCESSOR_ADOPTION_INTENT")
    _need(saved["main"] == admissions[-1]["main"]
          and saved["prior_unit_sha256"] == _hash(old)
          and saved["candidate_unit_sha256"] == _hash(new)
          and (backup / "prior.service").read_bytes() == old
          and saved["retained_journal_sha256"] == retained_sha
          and historical_neighbors(saved["neighbors"], neighbors)
          and intent.get("baseline_sha256") == _hash(_json(saved["initial"]))
          and (gap.retained_db_matches(saved["initial"], initial) if technical_retained
               else saved["initial"] == initial)
          and initial["observer_locks"] == initial["owner_count"] == 0
          and not (backup / "adopted.json").exists()
          and not (backup / "adopted.json").is_symlink(),
          "OBSERVER_SUCCESSOR_PRIOR_ADOPTION_DRIFT")
    return attempt + 1


def _adopted_rollback_history(
    journal: Path, request_sha: str, main: str, git_bytes: Callable[..., bytes],
) -> tuple[list[dict[str, Any]], list[int]]:
    """Reconcile a committed adoption followed by a verified service rollback.

    Registration and bridges are permanent. Re-entry is allowed only on a
    reviewed repaired main, after exact rollback, never by replaying adoption.
    """
    _protected(journal)
    raw = journal.read_bytes().splitlines(keepends=True)
    events = [json.loads(line) for line in raw]
    starts = [i for i, row in enumerate(events) if row["phase"] == "ADMISSION"]
    _need(bool(starts) and starts[0] == 0, "OBSERVER_ADOPTED_ADMISSION")
    mains: set[str] = set()
    previous_main: str | None = None
    previous_retryable = False
    adopted_sha = ""
    deploy = [
        "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT",
        "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
        "DEPLOY_SIGNED_VERIFIED", "COMPONENT_RUNTIME_ACCEPTANCE_PENDING",
    ]
    rollback = [
        "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT",
        "ROLLBACK_BINDING_INTENT", "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT",
        "ROLLBACK_IDENTITY_VERIFIED", "ROLLBACK_SIGNED_VERIFIED",
        "COMPONENT_ROLLBACK_VERIFIED",
    ]
    for number, start in enumerate(starts, 1):
        end = starts[number] if number < len(starts) else len(events)
        segment = events[start:end]
        admission = segment[0]
        prior_main = admission.get("main", "")
        phases = [row["phase"] for row in segment]
        retryable = retryable_verified_rollback(phases)
        _need(admission.get("request_sha256") == request_sha
              and re.fullmatch(r"[0-9a-f]{40}", prior_main) is not None
              and (prior_main not in mains
                   or (prior_main == previous_main and previous_retryable))
              and (number < len(starts) or prior_main != main or retryable),
              "OBSERVER_ADOPTED_RETRY_REQUIRES_REPAIRED_SOURCE")
        git_bytes("merge-base", "--is-ancestor", prior_main, main)
        mains.add(prior_main)
        previous_main = prior_main
        previous_retryable = retryable
        if number == 1:
            _need(phases[1:3] == ["SUCCESSOR_ADOPTION_INTENT", "SUCCESSOR_ADOPTED"],
                  "OBSERVER_ADOPTED_INTENT_HISTORY")
            adopted_sha = segment[2].get("adopted_sha256", "")
            _need(re.fullmatch(r"[0-9a-f]{64}", adopted_sha) is not None,
                  "OBSERVER_ADOPTED_RECEIPT_HASH")
            offset = 3
        else:
            _need(admission.get("attempt") == number
                  and admission.get("prior_outcome") == "EXACT_ADOPTED_ROLLBACK_RECONCILED"
                  and admission.get("prior_journal_sha256") == _hash(b"".join(raw[:start]))
                  and phases[1:2] == ["SUCCESSOR_ADOPTION_RETAINED"]
                  and segment[1].get("adopted_sha256") == adopted_sha,
                  "OBSERVER_ADOPTED_RETRY_HISTORY")
            offset = 2
        # The older rail conflated physical rollback with a later unrelated
        # signed read. Preserve the failure; current exact stopped/DB state
        # and admission are still independently required by the caller.
        physical_only = (*rollback[:-2],
                         "COMPONENT_ROLLBACK_CAUSE:ENTRY_OBSERVER_865_SIGNED_MAIN_UNVERIFIED")
        suffix = (rollback if phases[-len(rollback):] == rollback
                  else list(physical_only))
        scope_deploy = ["DEPLOY_SCOPE_VERIFIED" if p == "DEPLOY_SIGNED_VERIFIED" else p
                        for p in deploy]
        scope_rollback = ["ROLLBACK_SCOPE_VERIFIED" if p == "ROLLBACK_SIGNED_VERIFIED" else p
                          for p in rollback]
        if phases[-len(scope_rollback):] == scope_rollback:
            suffix = scope_rollback
        deploy_history = phases[offset:offset + len(deploy)]
        _need(deploy_history in (deploy, scope_deploy)
              and phases[-len(suffix):] == suffix
              and (deploy_history == scope_deploy) == (suffix == scope_rollback),
              "OBSERVER_ADOPTED_ROLLBACK_HISTORY")
        middle = phases[offset + len(deploy):-len(suffix)]
        _need(bool(middle) and middle[-1].startswith("COMPONENT_FAILURE_CAUSE:")
              and all(p in {"OBSERVER_STARTUP_SAMPLE", "RETAINED_STABILITY_SAMPLE"}
                      for p in middle[:-1]), "OBSERVER_ADOPTED_ACCEPTANCE_HISTORY")
    return events, starts


def _reconcile_adopted_rollback(
    plan: dict[str, Any], journal: Path, backup_root: Path, request_sha: str,
    main: str, git_bytes: Callable[..., bytes], old: bytes, new: bytes,
    neighbors: dict[str, Any], current: dict[str, Any], evidence: retained.RetainedEvidence,
    *, historical_neighbors: HistoricalNeighborMatcher = _neighbor_prior_matches,
    technical_retained: bool = False, terminal_history: bool = False,
) -> tuple[int, dict[str, Any], retained.RetainedEvidence, str]:
    events, starts = _adopted_rollback_history(journal, request_sha, main, git_bytes)
    saved_rows = []
    for number, start in enumerate(starts, 1):
        backup = _observer_backup(backup_root, request_sha, number)
        _protected(backup, directory=True)
        _protected(backup / "manifest.json")
        _protected(backup / "prior.service")
        saved = json.loads((backup / "manifest.json").read_bytes())
        _need(saved["main"] == events[start]["main"]
              and saved["prior_unit_sha256"] == _hash(old)
              and saved["candidate_unit_sha256"] == _hash(new)
              and (backup / "prior.service").read_bytes() == old
              and saved["retained_journal_sha256"] == plan["retained_journal_sha256"]
              and historical_neighbors(saved["neighbors"], neighbors),
              "OBSERVER_ADOPTED_ROLLBACK_DRIFT")
        saved_rows.append(saved["initial"])
        adopted_path = backup / "adopted.json"
        if number == 1:
            _protected(adopted_path)
            adopted = json.loads(adopted_path.read_bytes())
            adopted_sha = _hash(_json(adopted))
            _need(events[1]["baseline_sha256"] == _hash(_json(saved["initial"]))
                  and events[2]["adopted_sha256"] == adopted_sha,
                  "OBSERVER_ADOPTED_RECEIPT_DRIFT")
            _validate_successor_adoption(saved["initial"], adopted,
                                         plan["baseline"], plan["payload"],
                                         technical_retained=plan.get("schema_version") == 4)
        else:
            _need(not adopted_path.exists() and not adopted_path.is_symlink(),
                  "OBSERVER_ADOPTED_DUPLICATE_RECEIPT")
    assert saved_rows
    proof = replace(evidence, rows=adopted["rows"], history=adopted["history"],
                    payload=plan["payload"])
    previous = adopted
    snapshots = [*saved_rows[1:], current]
    for index, snapshot in enumerate(snapshots):
        _reconcile_advanced_checkpoint(
            previous, snapshot, replace(proof, rows=previous["rows"]),
            technical_retained=technical_retained,
            terminal_history=terminal_history and index == len(snapshots) - 1,
        )
        previous = snapshot
    return len(starts) + 1, saved_rows[0], replace(proof, rows=current["rows"]), adopted_sha


def _successor_unit(old: bytes, previous: str, payload: str) -> bytes:
    oldroot = str(component_release_root("ENTRY_OBSERVER", previous)).encode()
    newroot = str(component_release_root("ENTRY_OBSERVER", payload)).encode()
    release = b"Environment=CRIPTA_RELEASE_COMMIT=" + previous.encode() + b"\n"
    _need(old.count(oldroot) == 8 and old.count(release) == 1,
          "OBSERVER_SUCCESSOR_UNIT_SCOPE")
    result = old.replace(oldroot, newroot).replace(
        release, b"Environment=CRIPTA_RELEASE_COMMIT=" + payload.encode() + b"\n", 1,
    )
    _need(previous.encode() not in result and result.count(newroot) == 8,
          "OBSERVER_SUCCESSOR_UNIT_DRIFT")
    return result


_RECOVERY_UNIT_TEMPLATE = "operations/systemd/cripta-universal-entry-observer.service"
_RECOVERY_SOURCE_DELTA = frozenset({_WORKER, _RECOVERY_UNIT_TEMPLATE})


def plan_sealed_recovery_successor(
    *, baseline: str, payload: str, dependency_digest: str, reviewed_main: str,
    prior_manifest_sha256: str, prior_bound_unit_sha256: str,
    manifest: bytes, pinned_unit: bytes, bound_unit: bytes,
    git_bytes: Callable[..., bytes],
) -> tuple[dict[str, bytes], bytes]:
    """Pure recovery package admission, not permission to install or adopt.

    Keep the deployed Observer consumer closure byte-for-byte except for the
    reviewed worker and restart policy. The dependency binding is the accepted
    physical unit, not the old manifest's historical unbound pinned unit.
    No legacy .venv is copied and no runtime fallback is generated.
    """
    _need(all(isinstance(x, str) and re.fullmatch(r"[a-f0-9]{40}", x)
              for x in (baseline, payload, reviewed_main)) and baseline != payload
          and all(isinstance(x, str) and re.fullmatch(r"[a-f0-9]{64}", x)
                  for x in (dependency_digest, prior_manifest_sha256, prior_bound_unit_sha256)),
          "OBSERVER_RECOVERY_PLAN_IDENTITY")
    git_bytes("merge-base", "--is-ancestor", baseline, payload)
    git_bytes("merge-base", "--is-ancestor", payload, reviewed_main)
    meta = json.loads(manifest)
    _need(_hash(manifest) == prior_manifest_sha256 and isinstance(meta, dict)
          and meta.get("component") == "ENTRY_OBSERVER"
          and meta.get("schema") == "ENTRY_OBSERVER_COMPONENT_SUCCESSOR_V2"
          and meta.get("source_commit") == baseline and meta.get("migrations") == "NONE"
          and meta.get("unit_sha256") == _hash(pinned_unit)
          and _hash(bound_unit) == prior_bound_unit_sha256
          and observer_dependency_binding(pinned_unit, baseline, dependency_digest) == bound_unit,
          "OBSERVER_RECOVERY_PRIOR_BINDING")
    inventory = meta.get("source_sha256")
    _need(isinstance(inventory, dict) and 0 < len(inventory) <= 5000
          and {_ENTRY, *_RECOVERY_SOURCE_DELTA} <= inventory.keys()
          and all(isinstance(k, str) and Path(k).as_posix() == k
                  and not Path(k).is_absolute() and ".." not in Path(k).parts
                  and ".venv" not in Path(k).parts
                  and isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v)
                  for k, v in inventory.items()), "OBSERVER_RECOVERY_INVENTORY")
    delta = set(git_bytes("diff", "--no-renames", "--name-only", baseline, payload, "--")
                .decode().splitlines())
    _need(delta == _RECOVERY_SOURCE_DELTA, "OBSERVER_RECOVERY_SOURCE_DELTA")
    before = archive_files(git_bytes("archive", "--format=tar", baseline, "--", *sorted(inventory)))
    files = archive_files(git_bytes("archive", "--format=tar", payload, "--", *sorted(inventory)))
    _need(set(before) == set(files) == set(inventory)
          and all(_hash(before[k]) == inventory[k] for k in before)
          and {k for k in files if files[k] != before[k]} == _RECOVERY_SOURCE_DELTA
          and all(git_bytes("show", reviewed_main + ":" + k) == files[k]
                  for k in _RECOVERY_SOURCE_DELTA), "OBSERVER_RECOVERY_SOURCE_BYTES")
    # The reviewed template itself must contain the matching exact policy.
    template = files[_RECOVERY_UNIT_TEMPLATE].splitlines()
    _need([line for line in template if line.startswith(b"RestartPreventExitStatus=")]
          == [b"RestartPreventExitStatus=42 44"], "OBSERVER_RECOVERY_TEMPLATE_POLICY")
    unit = observer_recovery_successor_binding(bound_unit, baseline, payload, dependency_digest)
    prepared = {
        "schema": "ENTRY_OBSERVER_COMPONENT_SEALED_RECOVERY_V1",
        "component": "ENTRY_OBSERVER", "source_commit": payload,
        "previous_component_commit": baseline, "controller_commit": reviewed_main,
        "previous_manifest_sha256": prior_manifest_sha256,
        "previous_pinned_unit_sha256": _hash(pinned_unit),
        "rollback_unit_sha256": prior_bound_unit_sha256, "unit_sha256": _hash(unit),
        "dependency_digest": dependency_digest,
        "dependency_lock_sha256": meta["dependency_lock_sha256"],
        "producer_commit": meta["producer_commit"], "migrations": "NONE",
        "source_sha256": {k: _hash(v) for k, v in files.items()},
    }
    return {
        **files, "COMPONENT_MANIFEST.json": _json(prepared) + b"\n",
        "pinned_observer.service": unit,
        "INSTALLED_COMMIT": (payload + "\n").encode(),
        "COMPONENT_INSTALLED_COMMIT": (payload + "\n").encode(),
    }, unit


def _rehearsal_reviewed_anchor(
    receipt: dict[str, Any], payload: str, main: str, git_bytes: Callable[..., bytes],
) -> None:
    """Both existing rehearsal modes require exact payload ancestry in reviewed main."""
    mode = receipt.get("mode")
    if mode == "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL":
        # The runner checked a clean worktree at the payload itself. It does
        # not record reviewed_main in this mode. The controller must prove
        # the payload's inclusion independently, never manufacture a receipt.
        _need("reviewed_main" not in receipt, "OBSERVER_SUCCESSOR_REHEARSAL_MAIN")
        reviewed = payload
    elif mode == "OFFLINE_EXACT_EXISTING_ARCHIVE_FRESH_REHEARSAL":
        reviewed = receipt.get("reviewed_main") or receipt.get("runner_commit")
        _need(("reviewed_main" in receipt) ^ ("runner_commit" in receipt)
              and isinstance(receipt.get("prior_receipt_sha256"), str)
              and re.fullmatch(r"[a-f0-9]{64}", receipt["prior_receipt_sha256"]) is not None,
              "OBSERVER_SUCCESSOR_REHEARSAL_PRIOR")
    else:
        _need(mode == "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL",
              "OBSERVER_SUCCESSOR_REHEARSAL_STATE")
        reviewed = receipt.get("reviewed_main")
    _need(isinstance(reviewed, str) and re.fullmatch(r"[a-f0-9]{40}", reviewed) is not None,
          "OBSERVER_SUCCESSOR_REHEARSAL_MAIN")
    git_bytes("merge-base", "--is-ancestor", reviewed, main)
    git_bytes("merge-base", "--is-ancestor", payload, reviewed)


def _successor_rehearsal(plan: dict[str, Any], main: str,
                         git_bytes: Callable[..., bytes]) -> str:
    parent = Path("/data/cripta/research/testenvs/p90_causal_candidate_865")
    runs = parent / "runs"
    roots = (
        "src", "operations", "config", "research/server/backup",
        "research/server/connectivity", "research/server/monitoring",
        "research/server/control", "pyproject.toml",
        "tests/test_p90_causal_release_preflight_865.py", "tests/test_p90_causal_pg16_865.py",
        "tests/postgres_trade_lifecycle_bootstrap.sql", ".github/workflows/trade-lifecycle-postgres.yml",
    )
    rows = []
    for item in git_bytes("ls-tree", "-r", "-z", plan["payload"], "--", *roots).split(b"\0"):
        if item:
            meta, name = item.split(b"\t", 1)
            mode, kind, oid = meta.decode().split()
            _need(kind == "blob" and mode in ("100644", "100755"),
                  "OBSERVER_SUCCESSOR_REHEARSAL_INVENTORY")
            rows.append((name.decode(), mode, oid))
    candidate = parent / plan["payload"]
    _need(candidate.resolve() == candidate and candidate.is_dir()
          and candidate.stat().st_uid == 107 and bool(rows),
          "OBSERVER_SUCCESSOR_REHEARSAL_CANDIDATE")
    for name, mode, oid in rows:
        file = candidate / name
        info = file.lstat()
        _need(file.resolve() == file and stat.S_ISREG(info.st_mode)
              and info.st_uid == 107 and not info.st_mode & 0o022
              and bool(info.st_mode & 0o111) == (mode == "100755"),
              "OBSERVER_SUCCESSOR_REHEARSAL_FILE")
        data = file.read_bytes()
        blob = b"blob " + str(len(data)).encode() + bytes(1) + data
        _need(hashlib.sha1(blob).hexdigest() == oid, "OBSERVER_SUCCESSOR_REHEARSAL_BYTES")
    inventory = _hash("".join("\t".join(row) + "\n" for row in sorted(rows)).encode())
    _need(runs.resolve() == runs and runs.stat().st_uid == 107,
          "OBSERVER_SUCCESSOR_REHEARSAL_DIRECTORY")
    matches = []
    legacy: set[str] = set()
    referenced: set[str] = set()
    for path in sorted(runs.glob("*.json"))[-100:]:
        info = path.lstat()
        if (path.resolve() != path or info.st_uid != 107 or not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o022 or info.st_size > 65536):
            continue
        raw = path.read_bytes()
        receipt = json.loads(raw)
        if receipt.get("expected_commit") != plan["payload"] or receipt.get("state") != "PASS":
            continue
        # An old successful run without a seal is not admission evidence.
        # Only a new full run bound to its exact bytes may supersede it.
        if set(receipt) == {
            "id", "expected_commit", "started_utc", "finished_utc", "state", "mode",
            "prod_symlink_changed", "prod_services_changed", "prod_db_changed",
            "exchange_mutation", "candidate_root", "preflight_log",
        } and receipt.get("mode") == "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL":
            _need(receipt.get("candidate_root") == str(candidate)
                  and receipt.get("id") == path.stem
                  and receipt.get("preflight_log") == str(path.with_suffix(".preflight.log"))
                  and all(receipt.get(k) is False for k in (
                      "prod_db_changed", "prod_services_changed", "prod_symlink_changed",
                      "exchange_mutation",
                  )), "OBSERVER_SUCCESSOR_REHEARSAL_PRIOR")
            legacy.add(_hash(raw))
            continue
        prior_rehearsal = (
            receipt.get("mode")
            == "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL"
        )
        if receipt.get("mode") == "OFFLINE_EXACT_EXISTING_ARCHIVE_FRESH_REHEARSAL":
            prior = receipt.get("prior_receipt_sha256")
            _need(isinstance(prior, str) and prior in legacy,
                  "OBSERVER_SUCCESSOR_REHEARSAL_PRIOR")
            referenced.add(prior)
        _need(receipt.get("github_tree_inventory_sha256") == inventory
              and receipt.get("candidate_root") == str(parent / plan["payload"])
              and receipt.get("test_cluster_stopped") is True
              and all(receipt.get(k) is False for k in (
                  "prod_db_changed", "prod_services_changed", "prod_symlink_changed",
                  "exchange_mutation",
              )), "OBSERVER_SUCCESSOR_REHEARSAL_STATE")
        _rehearsal_reviewed_anchor(receipt, plan["payload"], main, git_bytes)
        log = path.with_suffix(".preflight.log")
        z = log.lstat()
        _need(log.resolve() == log and z.st_uid == 107 and stat.S_ISREG(z.st_mode)
              and not z.st_mode & 0o022 and z.st_size <= 1024 * 1024
              and receipt.get("preflight_log") == str(log),
              "OBSERVER_SUCCESSOR_REHEARSAL_LOG")
        data = log.read_bytes()
        _need(_hash(data) == receipt.get("preflight_log_sha256") and all(t in data for t in (
            b"C0_CANDIDATE_GRAPH=PASS", b"C1_CAUSAL_SIMULATED=PASS",
            b"C2_PG16_SOURCE_LOCK_ROLE=PASS", b"C2_REAL_AF_UNIX_SYNTHETIC_PRIVATE_IPC=PASS",
            b"C2_FULL_SCHEMA_CI_67=PASS", b"C3_SIGNED_REAL_EXCHANGE=NOT_EXERCISED",
        )), "OBSERVER_SUCCESSOR_REHEARSAL_LEVELS")
        if prior_rehearsal:
            legacy.add(_hash(raw))
        else:
            matches.append(_hash(raw))
    _need(len(matches) == 1 and legacy == referenced,
          "OBSERVER_SUCCESSOR_REHEARSAL_MISSING_OR_AMBIGUOUS")
    return matches[0]


def _existing_stage_main(
    root: Path, raw: bytes, main: str, git_bytes: Callable[..., bytes],
) -> str | None:
    """Re-attest a prior immutable stage without inventing a new seal."""
    if not root.exists() and not root.is_symlink():
        return None
    _protected(root, directory=True)
    manifest = root / "COMPONENT_MANIFEST.json"
    _protected(manifest)
    staged = json.loads(manifest.read_bytes()).get("controller_commit")
    _need(isinstance(staged, str) and re.fullmatch(r"[a-f0-9]{40}", staged) is not None,
          "OBSERVER_EXISTING_STAGE_MAIN")
    git_bytes("merge-base", "--is-ancestor", staged, main)
    _need(git_bytes("show", staged + ":" + _REQUEST) == raw,
          "OBSERVER_EXISTING_STAGE_REQUEST_DRIFT")
    # _prepare_successor still verifies the complete exact prior and candidate
    # inventories, dependencies, rehearsal, manifest and pinned unit bytes.
    return staged


def _successor_source_scope(
    plan: dict[str, Any], main: str, git_bytes: Callable[..., bytes],
) -> set[str]:
    """Exact reviewed Observer closure; never import unrelated main changes."""
    delta = set(git_bytes("diff", "--no-renames", "--name-only",
                         plan["baseline"], plan["payload"], "--").decode().splitlines())
    if plan["schema_version"] == 5:
        reviewed = {
            _WORKER, "tests/test_r06_pg_only_entry_runtime_470.py",
            "tests/test_r06_financial_promotion_642.py",
            "tests/test_r06_observer_closed_ref_recovery_865.py",
            "tests/test_r06_pg_mode_no_legacy_ws_470.py",
        }
        _need(delta == reviewed and all(
            git_bytes("show", plan["payload"] + ":" + p)
            == git_bytes("show", main + ":" + p) for p in reviewed
        ), "OBSERVER_SUCCESSOR_SOURCE_SCOPE")
        return {_WORKER}
    current = plan["schema_version"] == 4
    closure_delta = {_WORKER, _RESUME} if plan["schema_version"] in (3, 4) else {_WORKER}
    test = ("tests/test_r06_scoped_resume_470.py" if current
            else "tests/test_r06_pg_only_entry_runtime_470.py")
    if current and delta == {_WORKER, "tests/test_r06_pg_only_entry_runtime_470.py"}:
        prior = parse_observer_request(git_bytes(
            "show", plan["prior_request_main"] + ":" + _REQUEST,
        ))
        _need(prior["schema_version"] == 4 and prior["payload"] == plan["baseline"],
              "OBSERVER_SUCCESSOR_SOURCE_SCOPE")
        closure_delta = {_WORKER}
        test = "tests/test_r06_pg_only_entry_runtime_470.py"
    reviewed = closure_delta | {test} if current else closure_delta
    _need(delta == closure_delta | {test}
          and all(git_bytes("show", plan["payload"] + ":" + p)
                  == git_bytes("show", main + ":" + p) for p in reviewed),
          "OBSERVER_SUCCESSOR_SOURCE_SCOPE")
    return closure_delta


def _prepare_successor(plan: dict[str, Any], main: str, git_bytes: Callable[..., bytes],
                       root: Path, old: bytes, *, staged_main: str | None = None) -> bytes:
    """Stage or re-attest the exact Observer closure, never reseal an old stage."""
    if staged_main is not None:
        _need(root.is_dir() and not root.is_symlink(), "OBSERVER_SUCCESSOR_RETRY_STAGE_MISSING")
        git_bytes("merge-base", "--is-ancestor", staged_main, main)
    for commit in (plan["baseline"], plan["payload"], plan["producer"]):
        git_bytes("merge-base", "--is-ancestor", commit, main)
    closure_delta = _successor_source_scope(plan, main, git_bytes)
    prior = root.parent / plan["baseline"]
    gid = grp.getgrnam("cripta").gr_gid
    historical._directory(prior, gid, 0o550)
    historical._secure_tree(prior, gid)
    raw = historical._regular(prior / "COMPONENT_MANIFEST.json", 0, gid, 0o440)
    meta = json.loads(raw)
    _need(_hash(raw) == plan["baseline_manifest_sha256"]
          and meta["source_commit"] == plan["baseline"]
          and meta["producer_commit"] == plan["producer"]
          and meta["unit_sha256"] == _hash(old)
          and (prior / "pinned_observer.service").read_bytes() == old,
          "OBSERVER_SUCCESSOR_PRIOR_MANIFEST")
    paths = meta["source_sha256"]
    _need(isinstance(paths, dict) and _WORKER in paths and _ENTRY in paths
          and len(paths) <= 5000, "OBSERVER_SUCCESSOR_INVENTORY")
    before = archive_files(git_bytes("archive", "--format=tar", plan["baseline"], "--",
                                     *sorted(paths)))
    files = archive_files(git_bytes("archive", "--format=tar", plan["payload"], "--",
                                    *sorted(paths)))
    _need(set(before) == set(files) == set(paths)
          and {p for p in files if files[p] != before[p]} == closure_delta,
          "OBSERVER_SUCCESSOR_CLOSURE_DELTA")
    for p, data in before.items():
        _need(_hash(data) == paths[p] and (prior / p).read_bytes() == data,
              "OBSERVER_SUCCESSOR_PRIOR_BYTES")
    _verify_venv(prior / ".venv", meta["venv_fingerprint"])
    proof_sha = _successor_rehearsal(plan, main, git_bytes)
    new = _successor_unit(old, plan["baseline"], plan["payload"])
    prepared = {
        **meta, "schema": "ENTRY_OBSERVER_COMPONENT_SUCCESSOR_V2",
        "source_commit": plan["payload"], "previous_component_commit": plan["baseline"],
        "previous_manifest_sha256": _hash(raw), "controller_commit": staged_main or main,
        "candidate_receipt_sha256": proof_sha, "source_sha256": {
            p: _hash(data) for p, data in files.items()
        }, "unit_sha256": _hash(new), "rollback_unit_sha256": _hash(old),
    }
    manifest = _json(prepared) + b"\n"
    expected = {
        **files, "COMPONENT_MANIFEST.json": manifest, "pinned_observer.service": new,
        "INSTALLED_COMMIT": (root.name + "\n").encode(),
        "COMPONENT_INSTALLED_COMMIT": (root.name + "\n").encode(),
    }
    pending = root.with_name(".pending-" + root.name)
    _need(not pending.exists() and not pending.is_symlink(), "OBSERVER_SUCCESSOR_STAGE_UNKNOWN")
    _protected(root.parent, directory=True)
    if not root.exists():
        pending.mkdir(mode=0o750)
        for name, data in expected.items():
            path = pending / name
            path.parent.mkdir(parents=True, exist_ok=True)
            _write(path, data, gid, 0o440)
        shutil.copytree(prior / ".venv", pending / ".venv", symlinks=True)
        for path in (pending, *pending.rglob("*")):
            os.chown(path, 0, gid, follow_symlinks=False)
            if path.is_dir() and not path.is_symlink() and ".venv" not in path.relative_to(pending).parts:
                path.chmod(0o550)
        historical._secure_tree(pending, gid)
        _verify_venv(pending / ".venv", meta["venv_fingerprint"])
        _syncdir(pending)
        pending.rename(root)
        _syncdir(root.parent)
    historical._directory(root, gid, 0o550)
    historical._secure_tree(root, gid)
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*")
              if not p.is_dir() and ".venv" not in p.relative_to(root).parts}
    _need(actual == set(expected), "OBSERVER_SUCCESSOR_ARTIFACT_INVENTORY")
    for name, data in expected.items():
        _need(historical._regular(root / name, 0, gid, 0o440) == data,
              "OBSERVER_SUCCESSOR_ARTIFACT_BYTES")
    _verify_venv(root / ".venv", meta["venv_fingerprint"])
    return new


def _reconcile_superseded_adoption(
    plan: dict[str, Any], root: Path, state_root: Path, backup_root: Path,
    main: str, git_bytes: Callable[..., bytes], old: bytes,
    neighbors: dict[str, Any], initial: dict[str, Any], *,
    historical_neighbors: HistoricalNeighborMatcher = _neighbor_prior_matches,
) -> str:
    """Bind the new immutable payload to the abandoned, unchanged attempt."""
    request_sha = plan["superseded_request_sha256"]
    journal = state_root / ("observer-component-" + request_sha + ".jsonl")
    first_main, events = _successor_retry_history(journal, request_sha, main, git_bytes)
    raw = git_bytes("show", first_main + ":" + _REQUEST)
    _need(_hash(raw) == request_sha, "OBSERVER_SUPERSEDED_REQUEST_BYTES")
    prior = parse_observer_request(raw)
    _need(prior["schema_version"] == 2 and prior["payload"] != plan["payload"]
          and all(prior[k] == plan[k] for k in _SUCCESSOR_FIELDS
                  if k not in {"schema_version", "payload"}),
          "OBSERVER_SUPERSEDED_REQUEST_SCOPE")
    git_bytes("merge-base", "--is-ancestor", prior["payload"], plan["payload"])
    delta = set(git_bytes("diff", "--name-only", prior["payload"], plan["payload"], "--")
                .decode().splitlines())
    _need(delta == {_RESUME}, "OBSERVER_SUPERSEDED_PAYLOAD_DELTA")
    prior_root = root.parent / prior["payload"]
    loaded = root.parent.parent / "journal" / (prior_root.name + ".loaded.json")
    _need(not loaded.exists() and not loaded.is_symlink(),
          "OBSERVER_SUPERSEDED_ALREADY_ACCEPTED")
    # Re-attest the sealed original stage, not just a SHA in a journal.
    prior_unit = _prepare_successor(prior, main, git_bytes, prior_root, old,
                                    staged_main=first_main)
    _reconcile_successor_attempt(journal, backup_root, request_sha, main, old,
                                 prior_unit, neighbors, initial,
                                 plan["retained_journal_sha256"], git_bytes,
                                 historical_neighbors=historical_neighbors)
    _need(bool(events), "OBSERVER_SUPERSEDED_HISTORY_MISSING")
    return _hash(journal.read_bytes())


def _prior_accepted(plan: dict[str, Any], root: Path, journal_root: Path,
                    backup_root: Path, current: dict[str, Any],
                    evidence: retained.RetainedEvidence) -> None:
    marker = root.parent.parent / "journal" / (plan["baseline"] + ".loaded.json")
    previous = journal_root / ("observer-component-" + plan["prior_request_sha256"] + ".jsonl")
    _protected(marker)
    _protected(previous)
    raw = marker.read_bytes()
    receipt = json.loads(raw)
    events = [json.loads(line) for line in previous.read_bytes().splitlines()]
    _need(_hash(raw) == plan["prior_receipt_sha256"] and bool(events)
          and events[-1]["phase"] == "OBSERVER_RELEASE_COMMITTED"
          and events[-1]["loaded_commit"] == plan["baseline"]
          and events[-1]["receipt_sha256"] == _hash(_json(receipt))
          and receipt["loaded_commit"] == plan["baseline"]
          and receipt["session"] == evidence.session
          and receipt["stability_seconds"] >= 1800
          and receipt["financial_mutation"] is False, "OBSERVER_SUCCESSOR_PRIOR_RECEIPT")
    attempt = sum(row["phase"] == "ADMISSION" for row in events)
    saved_file = _observer_backup(backup_root, plan["prior_request_sha256"], attempt) / "manifest.json"
    _protected(saved_file)
    saved = json.loads(saved_file.read_bytes())["initial"]
    _need(_hash(_json(saved)) == receipt["resume_baseline_sha256"],
          "OBSERVER_SUCCESSOR_PRIOR_BASELINE")
    prior = {**saved, "rows": receipt["last_checkpoints"], "transitions": receipt["transitions"]}
    gap.validate_sample(current, saved, prior, session=evidence.session, producer=plan["producer"],
                        payload=plan["baseline"], cutover=evidence.original_cutover,
                        startup=True, contained=True, technical_retained=True)
    retained.validate_retained(current, replace(evidence, rows=current["rows"]),
                               technical_retained=True)


def _validate_successor_adoption(before: dict[str, Any], after: dict[str, Any],
                                 previous: str, payload: str, *,
                                 technical_retained: bool = False,
                                 registered_predecessor: bool = False) -> None:
    """Only exact same-cohort attestations + two exact cursor-release bridges."""
    allowed = {"rows", "registrations", "history", "bridge_rows"}
    if technical_retained:
        gap.financial_observation(before)
        gap.financial_observation(after)
        allowed.update(("financial", "counts"))
    _need(set(before) == set(after) and all(
        before[k] == after[k] for k in before if k not in allowed
    ), "OBSERVER_SUCCESSOR_OTHER_DB_DRIFT")
    expected = [{**r, "consumer_release_commit": payload} for r in before["rows"]]
    _need(len(expected) == 2 and all(r["consumer_release_commit"] == previous for r in before["rows"])
          and after["rows"] == expected, "OBSERVER_SUCCESSOR_CURSOR_ADOPTION")
    _need(type(registered_predecessor) is bool and previous != payload,
          "OBSERVER_SUCCESSOR_REGISTRATION_SCOPE")
    expected_releases = {previous, payload} if registered_predecessor else {payload}
    old_releases = {r[0] for r in before["registrations"]}
    new = [r for r in after["registrations"] if r[0] in expected_releases]
    _need(not (expected_releases & old_releases)
          and len(new) == len(expected_releases)
          and {r[0] for r in new} == expected_releases
          and all(r[1] == retained.DIGEST for r in new)
          and [r for r in after["registrations"] if r[0] not in expected_releases]
          == before["registrations"], "OBSERVER_SUCCESSOR_REGISTRATION_DELTA")
    bridges = [r for r in after["bridge_rows"] if r["consumer_release_commit"] == payload]
    _need(len(bridges) == 2 and [r for r in after["bridge_rows"]
                               if r["consumer_release_commit"] != payload] == before["bridge_rows"],
          "OBSERVER_SUCCESSOR_BRIDGE_DELTA")
    by_scope = gap.rows_by_scope(bridges)
    for row in before["rows"]:
        bridge = by_scope[row["strategy_id"]]
        _need(bridge["previous_release"] == previous
              and all(bridge[k] == row[k] for k in (
                  "strategy_id", "strategy_version", "source_session_id", "frame_number",
                  "frame_index", "last_exec_id", "bootstrap_publication_id",
                  "last_publication_id", "causal_state_sha256",
              )), "OBSERVER_SUCCESSOR_BRIDGE_IDENTITY")
        gap.stamp(bridge["bridged_at"])
    _need(after["history"]["bridges"] != before["history"]["bridges"]
          and all(after["history"][k] == before["history"][k]
                  for k in ("checkpoints", "transitions")), "OBSERVER_SUCCESSOR_HISTORY_DELTA")


_ADOPTION_BODY = r'''
import hashlib,json,sys
from pathlib import Path
import psycopg
from operations.monitoring.r06_pg_only_entry import _bundles
from operations.monitoring.r06_entry_resume import (
    bridge_checkpoint_release,_require_safe_existing_checkpoint_bridge,
)
from bybit_workbench.universal_entry.p90l90_real_source_compatibility import (
    consumer_contract_digest,inspect_real_source_identity,register_real_source_compatibility,
)

def _register_missing_predecessor(c, plan, root, bundles, epoch, before):
    # Only the independently attested, stopped sealed Observer may need an
    # omitted predecessor identity. The existing registrar still verifies
    # origin bytes, plans and all five legacy causal checkpoints. No new
    # digest, synthetic attestation, or relaxed producer approval is allowed.
    assert plan["schema_version"]==4 and plan["register_missing_prior"] is True
    assert sys.flags.no_site and sys.flags.safe_path
    prior=root.parent/plan["baseline"]
    assert prior.parent==root.parent and prior.name==plan["baseline"] and prior!=root
    assert prior.resolve()==prior and prior.is_dir()
    assert len(before)==2 and all(r["consumer_release_commit"]==prior.name for r in before)
    assert consumer_contract_digest(prior)==consumer_contract_digest(root)==plan["digest"]
    identity=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=plan["producer"],
                                          bundles=bundles)
    assert plan["producer"] in identity.approved_producers
    assert prior.name not in identity.approved_producers
    assert root.name not in identity.approved_producers
    register_real_source_compatibility(c,epoch_id=epoch,loaded_commit=prior.name,
        bundles=bundles,current_root=prior,origin_git_checkout=Path("/srv/cripta/source_checkout"))

stage="INPUT"
plan=json.loads(sys.argv[1])
before=json.loads(sys.argv[2])
root=Path(sys.prefix).parent
stage="IDENTITY"
assert root.name==plan["payload"] and consumer_contract_digest(root)==plan["digest"]
stage="CONNECT"
with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    autocommit=True,options="-c statement_timeout=20000 -c lock_timeout=3000") as c:
    stage="TRANSACTION"
    guarded=plan["schema_version"] in (3,4)
    if guarded:
        from operations.monitoring.r06_entry_resume import guarded_adoption_transaction
        boundary=guarded_adoption_transaction(c,session=plan["source_session"],producer=plan["producer"])
    else:
        boundary=c.transaction()
    with boundary as proof:
        if not guarded:
            c.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ WRITE")
            c.execute("SET LOCAL TIME ZONE 'UTC'")
        stage="OWNER_LOCK"
        assert c.execute("SELECT pg_try_advisory_xact_lock(hashtext("
                         "'R06_P90_PG_ONLY_ENTRY_DECISION_OWNER'))").fetchone()==(True,)
        stage="FINANCIAL_GATE"
        # This is the existing product's scoped DB bridge gate, not FLAT.
        # It runs in the same transaction as the actual registration/bridge.
        _require_safe_existing_checkpoint_bridge(c)
        stage="CURSOR_COMPARE"
        rows=[r[0] for r in c.execute("SELECT to_jsonb(c) FROM "
            "strategy_entry.p90_scoped_native_consumer_checkpoints c WHERE source_session_id=%s "
            "ORDER BY strategy_id FOR UPDATE",(plan["source_session"],)).fetchall()]
        for row in rows:
            row["causal_state_sha256"]=hashlib.sha256(json.dumps(row.pop("causal_state"),
                sort_keys=True,separators=(",",":")).encode()).hexdigest()
        assert rows==before
        stage="EPOCH"
        epochs=c.execute("SELECT epoch_id FROM strategy_entry.p90l90_real_source_epochs "
                         "WHERE status='ACTIVE' FOR SHARE").fetchall()
        assert len(epochs)==1
        epoch=epochs[0][0]
        stage="BASELINE_COMPATIBILITY"
        bundles=_bundles(c)
        if plan.get("register_missing_prior",False):
            assert guarded
            stage="REGISTER_BASELINE"
            _register_missing_predecessor(c,plan,root,bundles,epoch,before)
            stage="BASELINE_COMPATIBILITY"
        identity=inspect_real_source_identity(c,epoch_id=epoch,loaded_commit=plan["baseline"],
                                               bundles=bundles)
        assert plan["baseline"] in identity.approved_producers
        assert plan["payload"] not in identity.approved_producers
        stage="REGISTER"
        register_real_source_compatibility(c,epoch_id=epoch,loaded_commit=plan["payload"],
            bundles=bundles,current_root=root,origin_git_checkout=Path("/srv/cripta/source_checkout"))
        stage="BRIDGE"
        bridge_checkpoint_release(c,bundles=bundles,session=plan["source_session"],
            producer=plan["producer"],target=plan["payload"],
            source_checkout=Path("/srv/cripta/source_checkout"),
            **({"source_epoch_guard":proof} if guarded else {}))
        stage="COMMIT"
stage="READBACK"
print(json.dumps({"state":"OBSERVER_SUCCESSOR_ADOPTED","target":plan["payload"]}))
'''


# Child reports only a fixed phase, exception class, SQLSTATE and a canonical
# token. Raw exception messages, traceback, SQL values and credentials never
# cross into the durable management journal.
_ADOPTION = (
    "import sys,re\nprint('ADOPTION_CHILD_STARTED',file=sys.stderr,flush=True)\n"
    "stage='IMPORTS'\ntry:\n"
    + "".join("    " + line + "\n" for line in _ADOPTION_BODY.splitlines())
    + """except Exception as exc:
    kind=type(exc).__name__
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}",kind): kind="UNKNOWN"
    sqlstate=getattr(exc,"sqlstate",None)
    if not isinstance(sqlstate,str) or not re.fullmatch(r"[A-Z0-9]{5}",sqlstate): sqlstate="NONE"
    token=str(exc)
    if not re.fullmatch(r"(?:R06|P90)_[A-Z0-9_]{3,120}",token): token="NONE"
    print("ADOPTION_FAILURE="+stage+":"+kind+":"+sqlstate+":"+token,file=sys.stderr,flush=True)
    raise SystemExit(1)
"""
)


def _adoption_failure(returncode: int, stderr: str) -> str:
    phases = ("IMPORTS|INPUT|IDENTITY|CONNECT|TRANSACTION|OWNER_LOCK|FINANCIAL_GATE|"
              "CURSOR_COMPARE|EPOCH|BASELINE_COMPATIBILITY|REGISTER_BASELINE|"
              "REGISTER|BRIDGE|COMMIT|READBACK")
    pattern = (r"ADOPTION_FAILURE=((?:" + phases + r"):[A-Za-z][A-Za-z0-9_]{0,63}:"
               r"(?:[A-Z0-9]{5}|NONE):(?:(?:R06|P90)_[A-Z0-9_]{3,120}|NONE))")
    matches = [match.group(1) for line in stderr.splitlines()
               if (match := re.fullmatch(pattern, line))]
    if len(matches) == 1:
        detail = matches[0]
    elif "ADOPTION_CHILD_STARTED" in stderr.splitlines():
        detail = "CHILD_UNCLASSIFIED"
    else:
        detail = "CHILD_START_NOT_CONFIRMED"
    return "OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC=" + str(returncode) + ":" + detail


def _sealed_adoption_program() -> str:
    """Same transaction body, with an explicit immutable root instead of sys.prefix."""
    token = "root=Path(sys.prefix).parent"
    _need(_ADOPTION.count(token) == 1, "OBSERVER_SEALED_ADOPTION_BODY")
    replacement = (
        "root=Path(sys.argv[3])\n    "
        "assert root.resolve()==root and Path(sys.argv[4]).resolve()==Path(sys.argv[4])\n    "
        "assert sys.flags.no_site and sys.flags.safe_path and sys.dont_write_bytecode\n    "
        "assert Path(psycopg.__file__).resolve().is_relative_to(Path(sys.argv[4]))"
    )
    return _ADOPTION.replace(token, replacement, 1)


def _adopt_successor(
    root: Path, plan: dict[str, Any], initial: dict[str, Any], *,
    dependency: Path | None = None,
) -> None:
    # Same systemd actor launch as the existing _cripta_read management rail.
    # The child needs only immutable filesystem reads and local PostgreSQL IPC;
    # all financial, identity and transaction gates remain in _ADOPTION_BODY.
    if dependency is None:
        _need(not plan.get("register_missing_prior", False), "OBSERVER_SEALED_ADOPTION_SCOPE")
        python = root / ".venv/bin/python"
        paths = str(root / "src") + ":" + str(root)
        flags = ["-B"]
        program = _ADOPTION
        extra: list[str] = []
    else:
        # Sealed recovery must use the guarded source-epoch transaction.
        _need(plan.get("schema_version") == 4 and plan.get("payload") == root.name
              and type(plan.get("register_missing_prior", False)) is bool
              and re.fullmatch(r"[a-f0-9]{64}", dependency.name) is not None
              and dependency == Path("/srv/cripta/components/dependencies") / dependency.name
              and root == component_release_root("ENTRY_OBSERVER", root.name),
              "OBSERVER_SEALED_ADOPTION_SCOPE")
        python = dependency / "usr/bin/python"
        site = dependency / "usr/lib/python3.12/site-packages"
        paths = str(root / "src") + ":" + str(root) + ":" + str(site)
        flags = ["-B", "-S", "-P"]
        program = _sealed_adoption_program()
        extra = [str(root), str(site)]
    try:
        result = subprocess.run([
            "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
            "--expand-environment=no",
            "--property=Type=oneshot", "--property=User=cripta", "--property=Group=cripta",
            "--property=NoNewPrivileges=yes", "--property=ProtectHome=yes",
            "--property=ProtectSystem=strict", "--property=PrivateTmp=yes",
            "--property=PrivateDevices=yes", "--property=ProtectKernelTunables=yes",
            "--property=ProtectKernelModules=yes", "--property=ProtectControlGroups=yes",
            "--property=RestrictSUIDSGID=yes", "--property=LockPersonality=yes",
            "--property=RestrictAddressFamilies=AF_UNIX", "--property=UMask=0077",
            "--property=WorkingDirectory=/", "--property=TimeoutStartSec=110",
            "--property=TimeoutStopSec=5",
            "/usr/bin/env", "PYTHONDONTWRITEBYTECODE=1", "PYTHONNOUSERSITE=1",
            "PYTHONPATH=" + paths,
            str(python), *flags, "-c", program,
            json.dumps({**plan, "digest": retained.DIGEST}), json.dumps(initial["rows"]),
            *extra,
        ], capture_output=True, text=True, timeout=120, env=_ENV)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC=TIMEOUT:OUTCOME_UNKNOWN"
        ) from exc
    if result.returncode != 0:
        raise RuntimeError("COMPONENT_HOST_" + _adoption_failure(result.returncode, result.stderr))
    _need("ADOPTION_CHILD_STARTED" in result.stderr.splitlines()
          and json.loads(result.stdout) == {
              "state": "OBSERVER_SUCCESSOR_ADOPTED", "target": plan["payload"],
          }, "OBSERVER_SUCCESSOR_ADOPTION_READBACK")


def _adopt_successor_with_retry(
    root: Path, plan: dict[str, Any], initial: dict[str, Any], *,
    recheck: Callable[[], None], record_retry: Callable[[int, str], None],
    dependency: Path | None = None,
) -> None:
    """Retry a proven aborted transaction, never an uncertain child outcome."""
    for attempt in range(len(_ADOPTION_RETRY_DELAYS) + 1):
        try:
            if dependency is None:
                _adopt_successor(root, plan, initial)
            else:
                _adopt_successor(root, plan, initial, dependency=dependency)
            return
        except RuntimeError as exc:
            if (attempt == len(_ADOPTION_RETRY_DELAYS)
                    or _ADOPTION_SERIALIZATION_FAILURE.fullmatch(str(exc)) is None):
                raise
            record_retry(attempt + 1, str(exc))
            time.sleep(_ADOPTION_RETRY_DELAYS[attempt])
            # Re-prove the complete stopped baseline and fresh signed safety
            # before the next child opens its own SERIALIZABLE transaction.
            recheck()


def _generation_boot_state() -> str:
    value = ObserverUnitBindings._ctl("show", _UNIT, "--value", "-p", "UnitFileState").strip()
    _need(value in {"enabled", "enabled-runtime", "disabled", "static", "indirect"},
          "OBSERVER_GENERATION_BOOT_POLICY")
    return value


def _generation_history_paths(root: Path, state_root: Path, request: str) -> dict[str, Path]:
    return {
        "historical_journal": state_root / ("observer-component-" + request + ".jsonl"),
        "deferred_receipt": state_root / ("component-" + request + ".deferred.json"),
        "consumed_journal": root.parent.parent / "journal" / (retained.PAYLOAD + ".gap-v1.jsonl"),
    }


def _generation_history_hashes(paths: dict[str, Path]) -> dict[str, str]:
    result = {}
    for key, path in paths.items():
        info = _protected(path)
        _need(0 < info.st_size <= 16 * 1024 * 1024, "OBSERVER_GENERATION_HISTORY_BOUNDS")
        result[key] = _hash(path.read_bytes())
    return result


def _generation_snapshot_hash(db: dict[str, Any]) -> str:
    return _hash(_json({k: v for k, v in db.items() if k not in ("counts", "financial")}))


class _GenerationUpstreamDeferred(RuntimeError):
    """Known dependency/read failure, never a candidate regression."""


def _stopped_fault_identity(
    root: Path, cutover: datetime,
) -> tuple[str, dict[str, str]] | None:
    """Read actual stopped invocation; no claim about cause or readiness."""
    raw = ObserverUnitBindings._ctl(
        "show", _UNIT, "-p", "Id", "-p", "ActiveState", "-p", "SubState",
        "-p", "MainPID", "-p", "ExecMainCode", "-p", "ExecMainStatus", "-p", "ExecMainPID",
        "-p", "ExecMainStartTimestampMonotonic", "-p", "ExecMainExitTimestampMonotonic",
        "-p", "InvocationID",
    )
    state = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    monotonic = ("ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic")
    if not (state.get("Id") == _UNIT and state.get("MainPID") == "0"
            and state.get("ActiveState") == state.get("SubState") == "failed"
            and state.get("ExecMainCode") == "1" and state.get("ExecMainStatus") == "42"
            and re.fullmatch(r"[0-9a-f]{32}", state.get("InvocationID", "")) is not None
            and state["InvocationID"] != "0"*32
            and all(state.get(k, "").isdigit() for k in (*monotonic, "ExecMainPID"))
            and 0 < int(state[monotonic[0]]) <= int(state[monotonic[1]])
            and int(state["ExecMainPID"]) > 0):
        return None
    try:
        status = json.loads(historical._STATUS.read_bytes())
    except FileNotFoundError:
        return None
    if not (status.get("source_commit") == root.name and status.get("state") == "BLOCKED"
            and status.get("observer_ready") is False and status.get("trading_effect") == "NONE"
            and cutover <= gap.stamp(status["updated_at"]) <= datetime.now(UTC)):
        return None
    code = str(status.get("reason", "")).rsplit(":", 1)[-1]
    if re.fullmatch(r"[A-Z][A-Z0-9_]{2,139}", code) is None:
        return None
    return code, state


def _generation_failure_deferral(
    root: Path, cutover: datetime,
) -> tuple[str, dict[str, str]] | None:
    """Only a proved stopped worker's typed functional refusal is deferred."""
    observed = _stopped_fault_identity(root, cutover)
    if observed is None:
        return None
    code, _state = observed
    return observed if code in {
        "R06_OPEN_OR_PENDING_OR_ARMED_CANNOT_CUTOVER",
        "R06_NEW_5M_BOOTSTRAP_TIMEOUT",
        "R06_NEW_PUBLICATION_UNVERIFIED",
        "R06_START_PUBLICATION_STALE_OR_CHANGED",
        "R06_SOURCE_EPOCH_UNAVAILABLE",
        "P90_PRIVATE_IPC_FLAT_BLOCKED_P90_REAL_FLAT_RECONCILIATION_READ_UNAVAILABLE",
        "P90_REAL_FLAT_RECONCILIATION_READ_UNAVAILABLE",
    } else None



def _generation_invocation(root: Path) -> dict[str, Any] | None:
    """Capture exact process and manager identity without altering a service."""
    props = ("Id", "ActiveState", "SubState", "MainPID", "NRestarts", "Job",
             "InvocationID", "ExecMainPID", "ExecMainStartTimestampMonotonic")
    args = ["show", _UNIT]
    for key in props:
        args.extend(("-p", key))

    def read() -> dict[str, str]:
        return dict(line.split("=", 1) for line in
                    ObserverUnitBindings._ctl(*args).splitlines() if "=" in line)

    state = read()
    _need(set(state) == set(props) and state["Id"] == _UNIT
          and state["MainPID"].isdigit() and state["NRestarts"].isdigit(),
          "OBSERVER_GENERATION_INVOCATION_FORMAT")
    if state["ActiveState"] != "active":
        _need(state["MainPID"] == "0" and state["Job"] in {"", "0"}
              and (state["ActiveState"], state["SubState"]) in
              {("inactive", "dead"), ("failed", "failed")},
              "OBSERVER_GENERATION_INVOCATION_PENDING")
        return None
    _need(state["SubState"] == "running" and state["Job"] in {"", "0"}
          and state["ExecMainPID"] == state["MainPID"]
          and int(state["MainPID"]) > 0
          and re.fullmatch(r"[0-9a-f]{32}", state["InvocationID"]) is not None
          and state["InvocationID"] != "0"*32
          and state["ExecMainStartTimestampMonotonic"].isdigit()
          and int(state["ExecMainStartTimestampMonotonic"]) > 0,
          "OBSERVER_GENERATION_INVOCATION_IDENTITY")
    count = int(state["NRestarts"])
    identity = _identity(root, expected_restarts=count)
    _need(identity["pid"] == int(state["MainPID"]) and read() == state,
          "OBSERVER_GENERATION_INVOCATION_DRIFT")
    return {
        "identity": identity, "restarts": count,
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", ""),
        "invocation_id": state["InvocationID"],
        "started_us": int(state["ExecMainStartTimestampMonotonic"]),
    }


def _generation_restart_proof(
    prior: dict[str, Any], current: dict[str, Any], observed_at: datetime,
) -> dict[str, Any]:
    """Require the actual PID1 exit/restart/start chain, not NRestarts alone."""
    fields = ("MESSAGE_ID,_PID,_BOOT_ID,__MONOTONIC_TIMESTAMP,__REALTIME_TIMESTAMP,"
              "UNIT,INVOCATION_ID,_SYSTEMD_INVOCATION_ID,EXIT_CODE,EXIT_STATUS,N_RESTARTS")
    base = ["/usr/bin/journalctl", "-b", "-u", _UNIT, "--no-pager", "-o", "json",
            "--output-fields=" + fields,
            "--since", observed_at.strftime("%Y-%m-%d %H:%M:%S.%f UTC")]

    def read(args: list[str]) -> list[dict[str, Any]]:
        result = subprocess.run([*base, *args], capture_output=True, text=True, timeout=20)
        _need(result.returncode == 0 and len(result.stdout) <= 131072,
              "OBSERVER_GENERATION_RESTART_JOURNAL")
        return [json.loads(line) for line in result.stdout.splitlines() if line]

    rows = read(["_PID=1", "--lines=129", "--grep",
                 "Main process exited|Scheduled restart job|Started |Stopped |Stopping |Starting "])
    if prior.get("invocation_id") is None:
        rows += read(["_PID=" + str(prior["identity"]["pid"]), "--lines=1"])
    return prove_automatic_restart(
        unit=_UNIT, prior=prior, current=current,
        observed_us=int(observed_at.timestamp()*1_000_000), records=rows, allowed_exit=43,
    )


def _generation_recovery_db(root: Path, session: str, old_session: str) -> dict[str, Any]:
    """One repeatable-read snapshot includes both epochs and untouched history."""
    program = historical._DB_PROBE.replace("__PINNED_SOURCE_SESSION__", json.dumps(session))
    token = '    print(json.dumps({"source":'
    _need(program.count(token) == 1, "OBSERVER_GENERATION_RECOVERY_PROBE_SCOPE")
    body = r'''
    bridge_rows=docs("SELECT to_jsonb(b) FROM strategy_entry.p90_r06_checkpoint_release_bridges b "
                     "ORDER BY to_jsonb(b)::text")
    old_session=__OLD_SESSION__
    old_source=docs("""SELECT jsonb_build_array(source_session_id,producer_release_commit,state,
                         to_jsonb(s)->>'ended_at')
        FROM analytics.native_public_trade_source_sessions s
        WHERE source_session_id=%s AND market_source_id='ms-bybit-mainnet-public-v1'
        AND state='GAP' AND ended_at IS NOT NULL""",(old_session,))
    if len(old_source)!=1: raise RuntimeError("R06_RECOVERY_TERMINAL_SOURCE_UNVERIFIED")
    old_rows=cursors(docs("""SELECT to_jsonb(c)
        FROM strategy_entry.p90_scoped_native_consumer_checkpoints c
        WHERE source_session_id=%s ORDER BY strategy_id""",(old_session,)))
    old_transitions=docs("""SELECT to_jsonb(t)
        FROM strategy_entry.p90_r06_fresh_epoch_transitions t
        WHERE source_session_id=%s ORDER BY strategy_id""",(old_session,))
    old_history={"bridges":history["bridges"]}
    for label,table in (("checkpoints","p90_scoped_native_consumer_checkpoints"),
                        ("transitions","p90_r06_fresh_epoch_transitions")):
        sql=("SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text)::text,'[]') "
             "FROM strategy_entry."+table+" t WHERE source_session_id NOT IN (%s,%s)")
        old_history[label]=hashlib.sha256(scalar(sql,(old_session,session)).encode()).hexdigest()
    recovery={"source":old_source[0][:3],"ended_at":old_source[0][3],
              "rows":old_rows,"transitions":old_transitions,"history":old_history}
    print(json.dumps({"bridge_rows":bridge_rows,"recovery":recovery,"source":'''
    return _read_probe(root, program.replace(token, body.replace(
        "__OLD_SESSION__", json.dumps(old_session),
    ), 1))



def _accepted_generation_evidence(
    ledger: ComponentGenerationJournal, *, baseline: str, producer: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], datetime]:
    """Use the last terminal acceptance, never the last observed PID as authority."""
    saved, events = ledger.read()
    progress = generation_progress([row["phase"] for row in events])
    _need(progress.accepted and not progress.rollback_started
          and events[-1]["phase"] == "GENERATION_RUNTIME_ACCEPTED"
          and saved.get("component") == "ENTRY_OBSERVER"
          and saved.get("package_commit") == baseline,
          "OBSERVER_PREDECESSOR_NOT_ACCEPTED")
    receipt = events[-1]["evidence"]["receipt"]
    initial = saved["initial"]
    for event in events[:-1]:
        if event["phase"] == "GENERATION_EPOCH_REPINNED":
            initial = event["evidence"]["initial"]
        elif event["phase"] == "GENERATION_RECOVERY_VERIFIED":
            snapshot = event["evidence"]["snapshot"]
            if snapshot["source"][0] != initial["source"][0]:
                initial = {k: v for k, v in snapshot.items() if k != "recovery"}
    _need(receipt.get("source_session") == initial["source"][0]
          and initial["source"][1] == producer
          and receipt.get("producer") == producer
          and receipt.get("selected_commit") == receipt.get("loaded_commit") == baseline,
          "OBSERVER_PREDECESSOR_IDENTITY")
    return saved, initial, receipt, gap.stamp(events[-1]["at"])


def _stopped_predecessor_binding(
    *, baseline: str, previous: str, old: bytes, unit: bytes,
) -> ObserverUnitBindings:
    """A stopped predecessor is read back, never a transition authority."""
    def unexpected_running(_unit_name: str, _candidate: bool) -> None:
        raise RuntimeError("COMPONENT_HOST_OBSERVER_PREDECESSOR_RUNNING")

    def refuse_transition() -> None:
        raise RuntimeError("COMPONENT_HOST_OBSERVER_PREDECESSOR_READ_ONLY")

    # The shared actuator requires exactly one verification owner, even
    # for readback. Supply a fail-closed callback, not a fake readiness proof.
    # read_component_generation only inspects the stopped binding.
    return ObserverUnitBindings(
        commit=baseline, old=old, new=unit, preflight=refuse_transition,
        loaded_check=unexpected_running, signed_check=None, neighbor_check=lambda _: None,
        prior_commit=previous, scope_check=refuse_transition,
    )


def _stopped_predecessor_status(raw: dict[str, Any]) -> dict[str, Any]:
    """Preserve the actual terminal fault fields; do not invent an epoch."""
    status = {k: raw[k] for k in (
        "state", "observer_ready", "source_commit", "observer_epoch_id",
        "trading_effect", "updated_at",
    )}
    if status["observer_epoch_id"] is None:
        status.update({k: raw.get(k) for k in (
            "reason", "fact_source_id", "active_strategies", "symbols",
        )})
        sensors = raw.get("sensor_status")
        status["native_pg_delivery_scope"] = (
            sensors.get("native_pg_delivery_scope") if isinstance(sensors, dict) else None
        )
    return status


def _accepted_retained_predecessor(
    raw: bytes, plan: dict[str, Any], *, main: str, state_root: Path,
    backup_root: Path, git_bytes: Callable[..., bytes], manifest_sha: str,
) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any], datetime]:
    """Re-attest a terminal retained successor, including its original fence.

    The adopted snapshot is the acceptance baseline, not the pre-adoption
    manifest. The original generation journal supplies the boot policy.
    No receipt is rewritten or treated as current readiness.
    """
    key = _hash(raw)
    journal = state_root / ("observer-component-" + key + ".jsonl")
    _protected(journal)
    events = [json.loads(line) for line in journal.read_bytes().splitlines()]
    phases = [row["phase"] for row in events]
    _need(phases[:3] == ["ADMISSION", "SUCCESSOR_ADOPTION_INTENT", "SUCCESSOR_ADOPTED"]
          and phases[-3:] == ["RETAINED_STABILITY_ACCEPTED", "COMPONENT_RUNTIME_ACCEPTED",
                              "OBSERVER_RELEASE_COMMITTED"]
          and phases.count("ADMISSION") == 1 and phases.count("SUCCESSOR_ADOPTED") == 1
          and phases.count("DEPLOY_START_INTENT") == 1
          and events[0]["request_sha256"] == key,
          "OBSERVER_RETAINED_PREDECESSOR_TERMINAL")
    accepted_main = events[0]["main"]
    git_bytes("merge-base", "--is-ancestor", accepted_main, main)
    _need(git_bytes("show", accepted_main + ":" + _REQUEST) == raw,
          "OBSERVER_PREDECESSOR_REQUEST_DRIFT")
    backup = _observer_backup(backup_root, key, 1)
    _protected(backup, directory=True)
    for name in ("manifest.json", "adopted.json", "prior.service"):
        _protected(backup / name)
    saved = json.loads((backup / "manifest.json").read_bytes())
    previous = saved["predecessor"]
    initial = json.loads((backup / "adopted.json").read_bytes())
    _need(saved["main"] == accepted_main
          and _hash(_json(previous)) == events[0]["predecessor_sha256"]
          and previous["baseline"] == plan["baseline"]
          and previous["manifest_sha256"] == plan["baseline_manifest_sha256"]
          and previous["prior_request_sha256"] == plan["prior_request_sha256"]
          and previous["source_session"] == plan["source_session"]
          and previous["producer"] == plan["producer"]
          and saved["retained_journal_sha256"] == previous["prior_journal_sha256"]
          and gap.retained_db_matches(saved["initial"], previous["snapshot"])
          and _hash(_json(initial)) == events[2]["adopted_sha256"],
          "OBSERVER_RETAINED_PREDECESSOR_BACKUP")
    _validate_successor_adoption(saved["initial"], initial, plan["baseline"],
                                 plan["payload"], technical_retained=True)
    root = component_release_root("ENTRY_OBSERVER", plan["payload"])
    marker = root.parent.parent / "journal" / (root.name + ".loaded.json")
    _protected(marker)
    receipt = json.loads(marker.read_bytes())
    _need(events[-1]["loaded_commit"] == plan["payload"]
          and events[-1]["receipt_sha256"] == _hash(_json(receipt))
          and receipt["resume_baseline_sha256"] == _hash(_json(initial))
          and receipt["retained_checkpoints"] == initial["rows"]
          and receipt["original_cutover"] == previous["original_cutover"],
          "OBSERVER_RETAINED_PREDECESSOR_RECEIPT")
    # Follow immutable reviewed predecessor requests back to the original
    # generation. The bootstrap commit and boot policy must not drift.
    cursor = plan
    for _ in range(32):
        parent_main = cursor["prior_request_main"]
        git_bytes("merge-base", "--is-ancestor", parent_main, main)
        parent_raw = git_bytes("show", parent_main + ":" + _REQUEST)
        _need(_hash(parent_raw) == cursor["prior_request_sha256"],
              "OBSERVER_RETAINED_PREDECESSOR_PARENT")
        parent = parse_observer_request(parent_raw)
        _need(parent["payload"] == cursor["baseline"]
              and parent["producer"] == plan["producer"],
              "OBSERVER_RETAINED_PREDECESSOR_PARENT")
        if parent["schema_version"] != 4:
            generation = ComponentGenerationJournal(state_root, parent_raw)
            origin, _, original_receipt, _ = _accepted_generation_evidence(
                generation, baseline=parent["payload"], producer=plan["producer"],
            )
            _need(original_receipt["source_session"] == plan["source_session"]
                  and original_receipt["cutover"] == receipt["original_cutover"],
                  "OBSERVER_RETAINED_PREDECESSOR_FENCE")
            break
        cursor = parent
    else:
        raise RuntimeError("OBSERVER_RETAINED_PREDECESSOR_CHAIN_LIMIT")
    bootstrap = parent["payload"]
    _need(all(row["consumer_release_commit"] == bootstrap
              for row in initial["transitions"]), "OBSERVER_RETAINED_PREDECESSOR_FENCE")
    meta = {
        "reviewed_main": accepted_main, "artifact_sha256": manifest_sha,
        "candidate_unit_sha256": saved["candidate_unit_sha256"],
        "prior_unit_sha256": saved["prior_unit_sha256"], "boot_state": origin["boot_state"],
        "bootstrap_payload": bootstrap,
        "start_intent_at": next(row["at"] for row in events
                                if row["phase"] == "DEPLOY_START_INTENT"),
    }
    return journal, meta, initial, receipt, gap.stamp(events[-1]["at"])


def admit_stopped_generation_predecessor(
    *, baseline: str, prior_request_main: str, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None], state_root: Path,
    retained_admission: dict[str, Any] | None = None,
    backup_root: Path | None = None, manifest_sha: str | None = None,
    terminal_history: bool = False,
) -> dict[str, Any]:
    """Read-only successor admission, under the existing controller release lock.

    Reuse protected history, exact installed bytes and actual manager state.
    This is not activation, registration, or a permission to reset a cursor.
    The historical request and acceptance journal are never rewritten.
    """
    _need(all(re.fullmatch(r"[0-9a-f]{40}", sha) is not None
              for sha in (baseline, prior_request_main, reviewed_main)),
          "OBSERVER_PREDECESSOR_SHA")
    source_check()
    git_bytes("merge-base", "--is-ancestor", prior_request_main, reviewed_main)
    git_bytes("merge-base", "--is-ancestor", baseline, reviewed_main)
    raw = git_bytes("show", prior_request_main + ":" + _REQUEST)
    plan = parse_observer_request(raw)
    _need(plan["payload"] == baseline, "OBSERVER_PREDECESSOR_REQUEST")
    repeated = plan["schema_version"] == 4
    def read_evidence() -> tuple[
        Path, dict[str, Any], dict[str, Any], dict[str, Any], datetime,
    ]:
        if repeated:
            _need(backup_root is not None and isinstance(manifest_sha, str),
                  "OBSERVER_RETAINED_PREDECESSOR_REQUEST")
            assert backup_root is not None and manifest_sha is not None
            return _accepted_retained_predecessor(
                raw, plan, main=reviewed_main, state_root=state_root,
                backup_root=backup_root, git_bytes=git_bytes, manifest_sha=manifest_sha,
            )
        ledger = ComponentGenerationJournal(state_root, raw)
        return (ledger.path, *_accepted_generation_evidence(
            ledger, baseline=baseline, producer=plan["producer"],
        ))
    journal_path, saved, initial, receipt, accepted_at = read_evidence()
    prior_journal_sha = _hash(journal_path.read_bytes())
    accepted_main = saved["reviewed_main"]
    git_bytes("merge-base", "--is-ancestor", accepted_main, reviewed_main)
    _need(git_bytes("show", accepted_main + ":" + _REQUEST) == raw,
          "OBSERVER_PREDECESSOR_REQUEST_DRIFT")
    root = component_release_root("ENTRY_OBSERVER", baseline)
    gid = grp.getgrnam("cripta").gr_gid
    historical._directory(root, gid, 0o550)
    historical._secure_tree(root, gid)
    manifest = historical._regular(root / "COMPONENT_MANIFEST.json", 0, gid, 0o440)
    meta = json.loads(manifest)
    _need(_hash(manifest) == saved["artifact_sha256"]
          and meta["component"] == "ENTRY_OBSERVER" and meta["source_commit"] == baseline
          and meta["producer_commit"] == plan["producer"]
          and meta["previous_component_commit"] == plan["baseline"]
          and meta["migrations"] == "NONE", "OBSERVER_PREDECESSOR_ARTIFACT")
    if repeated:
        _need(meta["controller_commit"] == accepted_main
              and meta["previous_manifest_sha256"] == plan["baseline_manifest_sha256"],
              "OBSERVER_RETAINED_PREDECESSOR_MANIFEST")
    paths = meta["source_sha256"]
    _need(isinstance(paths, dict) and _ENTRY in paths and _WORKER in paths
          and _RESUME in paths and len(paths) <= 5000, "OBSERVER_PREDECESSOR_INVENTORY")
    files = archive_files(git_bytes("archive", "--format=tar", baseline, "--", *sorted(paths)))
    _need(set(files) == set(paths), "OBSERVER_PREDECESSOR_INVENTORY")
    for name, data in files.items():
        _need(_hash(data) == paths[name]
              and historical._regular(root / name, 0, gid, 0o440) == data,
              "OBSERVER_PREDECESSOR_SOURCE_BYTES")
    expected = set(paths) | {"COMPONENT_MANIFEST.json", "pinned_observer.service",
                             "INSTALLED_COMMIT", "COMPONENT_INSTALLED_COMMIT"}
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*")
              if not p.is_dir() and ".venv" not in p.relative_to(root).parts}
    _need(actual == expected, "OBSERVER_PREDECESSOR_ARTIFACT_INVENTORY")
    for name in ("INSTALLED_COMMIT", "COMPONENT_INSTALLED_COMMIT"):
        _need(historical._regular(root / name, 0, gid, 0o440) == (baseline + "\n").encode(),
              "OBSERVER_PREDECESSOR_MARKER")
    _verify_venv(root / ".venv", meta["venv_fingerprint"])
    _need(_hash((root / historical._LOCK).read_bytes()) == meta["dependency_lock_sha256"],
          "OBSERVER_PREDECESSOR_DEPENDENCY_LOCK")
    unit = historical._regular(root / "pinned_observer.service", 0, gid, 0o440)
    old = historical._regular(
        root.parent / plan["baseline"] / "pinned_observer.service", 0, gid, 0o440,
    )
    _need(_hash(unit) == meta["unit_sha256"] == saved["candidate_unit_sha256"]
          and _hash(old) == meta["rollback_unit_sha256"] == saved["prior_unit_sha256"],
          "OBSERVER_PREDECESSOR_UNIT")

    binding = _stopped_predecessor_binding(
        baseline=baseline, previous=plan["baseline"], old=old, unit=unit,
    )

    def stopped() -> None:
        actual_state = read_component_generation(binding, boot_state=saved["boot_state"])
        _need(actual_state.disk == actual_state.manager == "CANDIDATE"
              and not actual_state.reload_required and not actual_state.running,
              "OBSERVER_PREDECESSOR_SELECTION")

    stopped()
    session = receipt["session"] if repeated else receipt["source_session"]
    terminal_fault = None
    if terminal_history:
        terminal_fault = _stopped_fault_identity(root, accepted_at)
        _need(terminal_fault is not None, "OBSERVER_TERMINAL_PREDECESSOR_EXIT")
        source = _read_probe(root, _RETAINED_SOURCE_PROBE.replace(
            "__PINNED_SOURCE_SESSION__", json.dumps(session),
        ))
        _need(_retained_source_terminal_gap(source, session, plan["producer"]),
              "OBSERVER_TERMINAL_PREDECESSOR_GAP")
    observed = _db(root, session, include_bridges=True,
                   **({"terminal_history": True} if terminal_history else {}))
    extra = ({"bootstrap_payload": saved["bootstrap_payload"],
              "start_intent_at": saved["start_intent_at"]} if repeated else {})
    if terminal_history:
        extra["historical_terminal"] = True
    # An earlier admission may be reused only from the protected backup
    # bound to this successor's journal. Actual stopped ownership and exact
    # predecessor bytes still have to be proved. The caller separately
    # reconciles any committed adoption against its immutable before/after.
    if retained_admission is None:
        snapshot = observed
        status = _stopped_predecessor_status(json.loads(historical._STATUS.read_bytes()))
    else:
        snapshot = retained_admission["snapshot"]
        status = retained_admission["status"]
    gap.validate_stopped_predecessor(
        snapshot, initial, receipt, status, session=session, producer=plan["producer"],
        payload=baseline, accepted_at=accepted_at, **extra,
    )
    source_check()
    stopped()
    confirmed = _db(root, session, include_bridges=True,
                    **({"terminal_history": True} if terminal_history else {}))
    if terminal_history:
        _need(_stopped_fault_identity(root, accepted_at) == terminal_fault,
              "OBSERVER_TERMINAL_PREDECESSOR_EXIT_DRIFT")
    for actual in (observed, confirmed):
        _need(actual["source"] == [session, plan["producer"],
                                   "GAP" if terminal_history else "ACTIVE"]
              and actual["owner_count"] == actual["observer_locks"] == 0
              and not actual["owner_pids"], "OBSERVER_PREDECESSOR_CURRENT_OWNER")
    if retained_admission is None:
        gap.validate_stopped_predecessor(
            confirmed, initial, receipt, status, session=session, producer=plan["producer"],
            payload=baseline, accepted_at=accepted_at, **extra,
        )
        snapshot = confirmed
    _need(gap.retained_db_matches(confirmed, observed)
          and _hash(journal_path.read_bytes()) == prior_journal_sha
          and read_evidence() == (journal_path, saved, initial, receipt, accepted_at),
          "OBSERVER_PREDECESSOR_READBACK_DRIFT")
    stopped()
    proof = {"baseline": baseline, "prior_request_sha256": _hash(raw),
             "manifest_sha256": _hash(manifest), "unit_sha256": _hash(unit),
             "accepted_receipt_sha256": _hash(_json(receipt)),
             "prior_journal_sha256": prior_journal_sha,
             "source_session": session, "producer": plan["producer"], "snapshot": snapshot,
             "status": status,
             "original_cutover": receipt["original_cutover"] if repeated else receipt["cutover"]}
    if repeated:
        proof.update(predecessor_kind="RETAINED", bootstrap_payload=saved["bootstrap_payload"])
    if terminal_history:
        assert terminal_fault is not None
        proof.update(terminal_exit={"code": terminal_fault[0], "identity": terminal_fault[1]},
                     accepted_at=accepted_at.isoformat())
    _need(retained_admission is None or proof == retained_admission,
          "OBSERVER_PREDECESSOR_SAVED_ADMISSION_DRIFT")
    return proof



def _terminal_generation_prior_path(
    plan: dict[str, Any], *, state_root: Path, git_bytes: Callable[..., bytes],
) -> Path:
    raw = git_bytes("show", plan["prior_request_main"] + ":" + _REQUEST)
    prior = parse_observer_request(raw)
    _need(_hash(raw) == plan["prior_request_sha256"] and prior["payload"] == plan["baseline"]
          and prior["producer"] == plan["producer"], "OBSERVER_TERMINAL_PRIOR_REQUEST")
    if prior["schema_version"] == 4:
        return state_root / ("observer-component-" + _hash(raw) + ".jsonl")
    return ComponentGenerationJournal(state_root, raw).path


def _terminal_generation_initial(
    plan: dict[str, Any], *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path, sub: str,
) -> dict[str, Any]:
    """Before staging: prove accepted old owner, terminal lineage and a fresh empty epoch."""
    proof = admit_stopped_generation_predecessor(
        baseline=plan["baseline"], prior_request_main=plan["prior_request_main"],
        reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
        state_root=state_root, backup_root=backup_root,
        manifest_sha=plan["baseline_manifest_sha256"], terminal_history=True,
    )
    _need(all(proof[key] == plan[key] for key in (
        "baseline", "prior_request_sha256", "producer", "source_session",
    )) and proof["manifest_sha256"] == plan["baseline_manifest_sha256"],
          "OBSERVER_TERMINAL_PREDECESSOR_SCOPE")
    prior_path = _terminal_generation_prior_path(plan, state_root=state_root, git_bytes=git_bytes)
    _protected(prior_path)
    _need(_hash(prior_path.read_bytes()) == proof["prior_journal_sha256"],
          "OBSERVER_TERMINAL_PRIOR_JOURNAL")
    prior = component_release_root("ENTRY_OBSERVER", plan["baseline"])
    old = plan["source_session"]
    source = _read_probe(prior, _RETAINED_SOURCE_PROBE.replace(
        "__PINNED_SOURCE_SESSION__", json.dumps(old),
    ))
    _need(_retained_source_terminal_gap(source, old, plan["producer"]),
          "OBSERVER_TERMINAL_PREDECESSOR_GAP")
    target = next(row[0] for row in source["rows"] if row[2] == "ACTIVE")
    _need(re.fullmatch(r"[a-f0-9]{32}", target) is not None,
          "OBSERVER_TERMINAL_SUCCESSOR_SESSION")
    # Both generations in ONE repeatable-read snapshot. Do not infer old
    # history from a current publication or use its old causal state as seed.
    fresh = _generation_recovery_db(prior, target, old)
    historical_epoch = fresh.pop("recovery")
    terminal = proof["snapshot"]
    _need(all(historical_epoch[key] == terminal[key] for key in (
        "source", "rows", "transitions", "history",
    )) and all(gap.stamp(row["checked_at"]) <= gap.stamp(historical_epoch["ended_at"])
               for row in terminal["rows"]), "OBSERVER_TERMINAL_CHECKPOINT_DRIFT")
    gap.validate_fresh_generation_baseline(
        fresh, terminal, session=target, previous_session=old,
        producer=plan["producer"], payload=plan["baseline"],
    )
    _need(not fresh["owner_pids"] and not terminal["owner_pids"],
          "OBSERVER_TERMINAL_OWNER_PRESENT")
    _socket_preflight()
    neighbors = _protected_neighbors(sub)
    source_check()
    return {"retained": terminal, "initial": fresh, "neighbors": neighbors,
            "predecessor": proof}


def _run_fresh_observer_generation(
    ledger: ComponentGenerationJournal, *, raw: bytes, plan: dict[str, Any],
    root: Path, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, sub: str,
    timing: ReleaseTiming, admission: dict[str, Any] | None = None,
) -> str:
    """Same permanent rail, new epoch evidence; never replays historical adoption."""
    terminal_successor = plan["schema_version"] == 5
    paths = ({"consumed_journal": _terminal_generation_prior_path(
        plan, state_root=state_root, git_bytes=git_bytes,
    )} if terminal_successor else _generation_history_paths(root, state_root, _hash(raw)))
    prior_root = root.parent / plan["baseline"]
    old = (prior_root / "pinned_observer.service").read_bytes()
    staged_main = _existing_stage_main(root, raw, reviewed_main, git_bytes)
    new = _prepare_successor(plan, reviewed_main, git_bytes, root, old, staged_main=staged_main)
    artifact = _hash((root / "COMPONENT_MANIFEST.json").read_bytes())
    backup = _release_backup(
        "ENTRY_OBSERVER", plan["baseline"], prior_manifest_sha256=plan["baseline_manifest_sha256"],
    )
    history = _generation_history_hashes(paths)
    deferred = {} if terminal_successor else json.loads(paths["deferred_receipt"].read_bytes())
    if not terminal_successor:
        _need(deferred["schema"] == "COMPONENT_ACTIVATION_DEFERRED_V2"
          and deferred["request_sha256"] == _hash(raw)
          and deferred["package_commit"] == root.name
          and deferred["selected_commit"] == plan["baseline"]
          and deferred["package_manifest_sha256"] == artifact
          and deferred["prior_unit_sha256"] == _hash(old)
          and deferred["rollback_journal_sha256"] == history["historical_journal"]
          and history["consumed_journal"] == plan["retained_journal_sha256"],
          "OBSERVER_GENERATION_HISTORICAL_RECEIPT")
    immutable = {
        "component": "ENTRY_OBSERVER", "package_commit": root.name,
        "baseline": plan["baseline"], "artifact_sha256": artifact,
        "prior_unit_sha256": _hash(old), "candidate_unit_sha256": _hash(new),
        "backup": backup, "history": history,
    }
    if admission is not None:
        _need(not ledger.exists(), "OBSERVER_GENERATION_DUPLICATE_ADMISSION")
        if not terminal_successor:
            _need(deferred["retained_checkpoint_sha256"] ==
                  _generation_snapshot_hash(admission["retained"]), "OBSERVER_GENERATION_RETAINED_HASH")
        ledger.create({**immutable, **admission, "reviewed_main": reviewed_main,
                       "boot_state": _generation_boot_state(),
                       "cutover": datetime.now(UTC).isoformat()})
    saved, events = ledger.read()
    _need(all(saved[k] == v for k, v in immutable.items()), "OBSERVER_GENERATION_ADMISSION_DRIFT")
    if terminal_successor:
        proof = saved["predecessor"]
        _need(all(proof[key] == plan[key] for key in (
            "baseline", "prior_request_sha256", "producer", "source_session",
        )) and proof["manifest_sha256"] == plan["baseline_manifest_sha256"]
              and proof["prior_journal_sha256"] == history["consumed_journal"]
              and proof["snapshot"] == saved["retained"]
              and isinstance(proof.get("terminal_exit"), dict),
              "OBSERVER_TERMINAL_GENERATION_ADMISSION_DRIFT")
    else:
        _need(deferred["retained_checkpoint_sha256"] ==
              _generation_snapshot_hash(saved["retained"]), "OBSERVER_GENERATION_ADMISSION_DRIFT")
    git_bytes("merge-base", "--is-ancestor", saved["reviewed_main"], reviewed_main)
    _need(git_bytes("show", saved["reviewed_main"] + ":" + _REQUEST) == raw,
          "OBSERVER_GENERATION_REQUEST_DRIFT")
    initial = saved["initial"]
    producer = plan["producer"]
    cutover = gap.stamp(saved["cutover"])
    neighbors = saved["neighbors"]
    boot_state = saved["boot_state"]
    progress = generation_progress([row["phase"] for row in events])
    previous_release = plan["baseline"] if terminal_successor else root.name

    def validate_repin(candidate: dict[str, Any], prior: dict[str, Any]) -> None:
        gap.validate_fresh_generation_baseline(
            candidate, saved["retained"], session=candidate["source"][0],
            previous_session=plan["source_session"], producer=producer, payload=previous_release,
        )
        _need(candidate["history"] == prior["history"] and candidate["prior"] == prior["prior"],
              "OBSERVER_GENERATION_REPIN_HISTORY_DRIFT")

    gap.validate_fresh_generation_baseline(
        initial, saved["retained"], session=initial["source"][0],
        previous_session=plan["source_session"], producer=producer, payload=previous_release,
    )
    previous = initial
    invocation_cutover = cutover
    anchor: dict[str, Any] | None = None
    anchor_at = cutover
    for event in events:
        if event["phase"] == "GENERATION_EPOCH_REPINNED":
            candidate = event["evidence"]["initial"]
            _need(not previous["rows"], "OBSERVER_GENERATION_REPIN_AFTER_BOOTSTRAP")
            validate_repin(candidate, initial)
            initial = previous = candidate
        elif event["phase"] == "GENERATION_RECOVERY_VERIFIED":
            evidence = event["evidence"]
            recovered = evidence["snapshot"]
            if recovered["source"][0] != initial["source"][0]:
                cutover = gap.validate_epoch_recovery(
                    recovered, initial, previous, producer=producer, payload=root.name,
                    cutover=cutover, restarted_at=gap.stamp(evidence["restarted_at"]),
                )
                initial = {k: v for k, v in recovered.items() if k != "recovery"}
            else:
                gap.validate_sample(
                    recovered, initial, previous, session=initial["source"][0],
                    producer=producer, payload=root.name, cutover=cutover,
                    startup=False, technical_retained=True,
                )
            previous = {k: v for k, v in recovered.items() if k != "recovery"}
            invocation_cutover = gap.stamp(evidence["restarted_at"])
        elif event["phase"] in {"GENERATION_STARTUP_SAMPLE", "GENERATION_STABILITY_SAMPLE"}:
            previous = {**initial, **event["evidence"]["checkpoint"]}
        evidence = event["evidence"]
        if event["phase"] == "GENERATION_RUNTIME_ACCEPTED":
            receipt = evidence["receipt"]
            anchor = receipt.get("invocation") or {"identity": receipt["identity"], "restarts": 0}
            anchor_at = gap.stamp(event["at"])
        elif "invocation" in evidence:
            anchor = evidence["invocation"]
            anchor_at = gap.stamp(event["at"])
        elif event["phase"] in {"GENERATION_STARTUP_SAMPLE", "GENERATION_STABILITY_SAMPLE"}:
            anchor = {"identity": evidence["sample"]["identity"], "restarts": 0}
            anchor_at = gap.stamp(event["at"])
        elif event["phase"].startswith("GENERATION_START_RECONCILED:"):
            anchor = None
    session = initial["source"][0]
    historical.SOURCE_SESSION = session
    historical.PAYLOAD = root.name
    historical._GAP = gap

    def check_neighbors(prior: object) -> None:
        _need(_protected_neighbors(sub) == prior, "OBSERVER_GENERATION_NEIGHBOR_DRIFT")

    def preflight() -> object:
        source_check()
        _need(_generation_history_hashes(paths) == history
              and _hash((root / "COMPONENT_MANIFEST.json").read_bytes()) == artifact
              and _release_backup(
                  "ENTRY_OBSERVER", plan["baseline"],
                  prior_manifest_sha256=plan["baseline_manifest_sha256"],
              ) == backup, "OBSERVER_GENERATION_IMMUTABLE_DRIFT")
        check_neighbors(neighbors)
        return neighbors

    expected_run: dict[str, Any] | None = None

    def generation_check(state: dict[str, str]) -> None:
        nonlocal expected_run
        current = _generation_invocation(root)
        _need(current is not None, "OBSERVER_GENERATION_PROCESS_ABSENT")
        assert current is not None
        _need(current["identity"]["pid"] == int(state["MainPID"])
              and current["restarts"] == int(state["NRestarts"]),
              "OBSERVER_GENERATION_MANAGER_PROCESS_DRIFT")
        if expected_run is None:
            _need(current["restarts"] == 0, "OBSERVER_GENERATION_UNATTESTED_RESTART")
            expected_run = current
        elif current != expected_run:
            _generation_restart_proof(expected_run, current, anchor_at)
            raise _GenerationUpstreamDeferred("AUTOMATIC_RESTART_OBSERVED")

    def loaded_check(unit: str, candidate: bool) -> None:
        _need(unit == _UNIT and candidate, "OBSERVER_GENERATION_LOADED_SCOPE")
        _identity(root, expected_restarts=expected_run["restarts"] if expected_run else 0)

    def read_db(*, rollback: bool = False) -> dict[str, Any]:
        return _db(root, session, include_bridges=True, rollback_history=rollback)

    def validate_db(db: dict[str, Any], *, startup: bool, contained: bool = False) -> bool:
        nonlocal previous
        progressed = gap.validate_sample(
            db, initial, previous, session=session, producer=producer, payload=root.name,
            cutover=cutover, startup=startup, contained=contained, technical_retained=True,
            historical_terminal=contained and db["source"] == [session, producer, "GAP"],
        )
        _need(db["owner_count"] == db["observer_locks"]
              and db["bridge_rows"] == initial["bridge_rows"], "OBSERVER_GENERATION_DB_PARITY")
        previous = db
        return progressed

    def source_admission() -> str | None:
        try:
            source = _read_probe(root, _SOURCE_PROBE)
        except RuntimeError as exc:
            if str(exc) == "COMPONENT_HOST_OBSERVER_DB_READ_TIMEOUT":
                return "UPSTREAM_READ_TIMEOUT"
            raise
        if source.get("session") != session:
            return "UPSTREAM_EPOCH_CHANGED"
        _need(source.get("state") == "ACTIVE" and source.get("source_commit") == producer
              and source.get("advisory_owner_count") == 1, "OBSERVER_GENERATION_SOURCE_IDENTITY")
        if not _five_cursors_ready(source, {"session": session}, producer, datetime.now(UTC)):
            return "UPSTREAM_CURSORS_NOT_READY"
        return None

    def scope_check() -> None:
        reason = source_admission()
        if reason is not None:
            raise _GenerationUpstreamDeferred(reason)

    def rollback_scope() -> None:
        validate_db(read_db(rollback=True), startup=True, contained=True)

    binding = ObserverUnitBindings(
        commit=root.name, old=old, new=new, preflight=preflight, loaded_check=loaded_check,
        signed_check=None, neighbor_check=check_neighbors, prior_commit=plan["baseline"],
        scope_check=scope_check, rollback_scope_check=rollback_scope,
        generation_check=generation_check,
    )

    def record(phase: str) -> None:
        nonlocal anchor, anchor_at
        if phase == "GENERATION_LOADED":
            current = _generation_invocation(root)
            _need(current is not None and current == expected_run,
                  "OBSERVER_GENERATION_LOAD_RECEIPT")
            ledger.record(phase, invocation=current)
            anchor = current
            anchor_at = datetime.now(UTC)
        else:
            ledger.record(phase)

    preflight()
    if progress.rollback_started:
        resume_component_generation_rollback(
            binding, boot_state=boot_state, record=record,
            phases=[row["phase"] for row in events],
        )
        return "COMPONENT_GENERATION_ROLLED_BACK"
    # Do not accept a new PID until its exact automatic restart is proved.
    # This is read-only, under the same release lock, before any actuator call.
    current = _generation_invocation(root) if progress.selected_committed else None
    restart = None
    if current is not None and anchor is not None:
        if current["identity"] != anchor["identity"]:
            restart = _generation_restart_proof(anchor, current, anchor_at)
        else:
            _need(current["restarts"] == anchor["restarts"]
                  and (anchor.get("invocation_id") is None or current == anchor),
                  "OBSERVER_GENERATION_INVOCATION_DRIFT")
    elif current is not None:
        _need(current["restarts"] == 0 and not progress.accepted,
              "OBSERVER_GENERATION_UNATTESTED_RESTART")
    expected_run = current
    def verify_failed_prior() -> None:
        # The manager's exact failed invocation must match the saved immutable
        # admission. A different failure is not permission to stop it.
        proof = saved["predecessor"]
        fault = _stopped_fault_identity(prior_root, gap.stamp(proof["accepted_at"]))
        _need(fault is not None and {"code": fault[0], "identity": fault[1]} == proof["terminal_exit"],
              "OBSERVER_TERMINAL_PREDECESSOR_EXIT_DRIFT")
        actual = _db(prior_root, plan["source_session"], include_bridges=True, terminal_history=True)
        _need(gap.retained_db_matches(actual, saved["retained"]),
              "OBSERVER_TERMINAL_PREDECESSOR_CHECKPOINT_DRIFT")

    selected = select_component_generation(
        binding, boot_state=boot_state, record=record,
        intent_exists=progress.intent_exists, selected_committed=progress.selected_committed,
        **({"verify_failed_prior": verify_failed_prior,
            "prior_stop_intent_exists": progress.prior_stop_intent_exists,
            "prior_reset_intent_exists": progress.prior_reset_intent_exists}
           if terminal_successor else {}),
    )
    if progress.failed_start_reconciled and not selected.running:
        reconciled = next(row for row in reversed(events)
                          if row["phase"].startswith("GENERATION_START_RECONCILED:"))
        observed = _generation_failure_deferral(root, cutover)
        _need(observed is not None and selected.failed
              and reconciled["phase"] == "GENERATION_START_RECONCILED:" + observed[0]
              and reconciled["evidence"]["exit_identity"] == observed[1],
              "OBSERVER_GENERATION_RECONCILED_INVOCATION_DRIFT")
    # The new worker can recover a decision epoch without a systemd restart.
    # On a resumed release, prove the SAME invocation and the new terminal
    # lineage, instead of requiring an artificial PID change.
    in_process = False
    current_source: dict[str, Any] | None = None
    if (terminal_successor and restart is None and current is not None
            and current == anchor and progress.loaded_observed):
        current_source = _read_probe(root, _SOURCE_PROBE)
        in_process = current_source.get("session") != session
    if restart is not None or in_process:
        assert current is not None
        restarted_at = (datetime.fromtimestamp(restart["started_us"]/1_000_000, tz=UTC)
                        if restart is not None else invocation_cutover)
        source = current_source if current_source is not None else _read_probe(root, _SOURCE_PROBE)
        target = source["session"]
        _need(source["source_commit"] == producer and source["state"] == "ACTIVE"
              and source["advisory_owner_count"] == 1, "OBSERVER_GENERATION_RECOVERY_SOURCE")
        if not _five_cursors_ready(source, {"session": target}, producer, datetime.now(UTC)):
            if not progress.accepted:
                ledger.record("GENERATION_BEHAVIOR_DEFERRED:UPSTREAM_CURSORS_NOT_READY")
            return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        recovered = (read_db() if target == session else
                     _generation_recovery_db(root, target, session))
        # A fresh worker may still be waiting for its mandatory future boundary.
        # Incomplete evidence is not a technical rollback or permission to start.
        if not recovered["rows"] or recovered["owner_count"] == 0:
            if not progress.accepted:
                ledger.record("GENERATION_BEHAVIOR_DEFERRED:RECOVERY_BOOTSTRAP_PENDING")
            return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        if target != session:
            recovered_cutover = gap.validate_epoch_recovery(
                recovered, initial, previous, producer=producer, payload=root.name,
                cutover=cutover, restarted_at=restarted_at,
            )
        else:
            recovered_cutover = cutover
            gap.validate_sample(
                recovered, initial, previous, session=session, producer=producer,
                payload=root.name, cutover=cutover, startup=False, technical_retained=True,
            )
        owners = _observer_socket_owners(recovered["owner_pids"])
        _need(len(owners) == recovered["owner_count"] == recovered["observer_locks"] == 1
              and all(all(row.get(k) == current["identity"][k] for k in current["identity"])
                      for row in owners)
              and recovered["bridge_rows"] == initial["bridge_rows"]
              and _generation_invocation(root) == current,
              "OBSERVER_GENERATION_RECOVERY_OWNER")
        historical.SOURCE_SESSION = target
        ready, _ = historical._status_for_startup(restarted_at)
        if not ready:
            if not progress.accepted:
                ledger.record("GENERATION_BEHAVIOR_DEFERRED:RECOVERY_NOT_READY")
            return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        preflight()
        if not progress.accepted:
            ledger.record("GENERATION_RECOVERY_VERIFIED", snapshot=recovered,
                          invocation=current, restart=restart,
                          recovery_kind="SAME_PROCESS_EPOCH" if in_process else "AUTOMATIC_RESTART",
                          restarted_at=restarted_at.isoformat())
        if target != session:
            initial = {k: v for k, v in recovered.items() if k != "recovery"}
        previous = {k: v for k, v in recovered.items() if k != "recovery"}
        session, cutover, invocation_cutover = target, recovered_cutover, restarted_at
        anchor, anchor_at = current, datetime.now(UTC)

    if progress.accepted:
        _need(selected.running and current is not None, "OBSERVER_GENERATION_ACCEPTED_PROCESS_ABSENT")
        scope_check()
        db = read_db()
        validate_db(db, startup=False)
        _need(_generation_invocation(root) == current, "OBSERVER_GENERATION_ACCEPTED_IDENTITY")
        # Historical acceptance is not rewritten. Current proof is separate.
        return "COMPONENT_ALREADY_ACCEPTED"

    # A source may have ended while software was selected but not started.
    # Re-pin only before ANY current-epoch checkpoint or unresolved start.
    # The original GAP and all previous epoch rows remain immutable.
    if not selected.running and not progress.start_intent_exists and not progress.loaded_observed:
        reason = source_admission()
        if reason == "UPSTREAM_EPOCH_CHANGED":
            proof = _read_probe(root, _RETAINED_SOURCE_PROBE.replace(
                "__PINNED_SOURCE_SESSION__", json.dumps(plan["source_session"]),
            ))
            _need(_retained_source_terminal_gap(proof, plan["source_session"], producer),
                  "OBSERVER_GENERATION_REPIN_SOURCE")
            current = next(row[0] for row in proof["rows"] if row[2] == "ACTIVE")
            candidate = _db(root, current, include_bridges=True)
            _need(not previous["rows"], "OBSERVER_GENERATION_REPIN_AFTER_BOOTSTRAP")
            validate_repin(candidate, initial)
            ledger.record("GENERATION_EPOCH_REPINNED", initial=candidate)
            initial = previous = candidate
            session = current
            historical.SOURCE_SESSION = session

    def admit() -> str | None:
        reason = source_admission()
        if reason is not None:
            return reason
        db = read_db()
        validate_db(db, startup=True, contained=True)
        _need(not db["rows"], "OBSERVER_GENERATION_UNEXPECTED_PRESTART_CURSOR")
        return None

    def deferred_failure() -> bool:
        actual = read_component_generation(binding, boot_state=boot_state)
        if not actual.failed:
            return False
        _, rows = ledger.read()
        attempts = [gap.stamp(row["at"]) for row in rows
                    if row["phase"] in {"GENERATION_START_INTENT", "GENERATION_LOADED"}]
        # A previous invocation's status is not a current exit receipt.
        observed = _generation_failure_deferral(root, max([cutover, *attempts]))
        if observed is None:
            return False
        reason, exit_identity = observed
        _need(actual.disk == actual.manager == "CANDIDATE"
              and not actual.reload_required and not actual.running,
              "OBSERVER_GENERATION_DEFERRED_IDENTITY")
        db = read_db(rollback=True)
        validate_db(db, startup=True, contained=True)
        _need(not db["rows"], "OBSERVER_GENERATION_DEFERRED_CURSOR_PRESENT")
        _need(_generation_failure_deferral(root, max([cutover, *attempts])) == observed,
              "OBSERVER_GENERATION_EXIT_IDENTITY_DRIFT")
        ledger.record("GENERATION_START_RECONCILED:" + reason, exit_identity=exit_identity,
                      checkpoint_sha256=_generation_snapshot_hash(db))
        return True

    try:
        result = activate_component_generation(
            binding, boot_state=boot_state, record=record, admit=admit,
            start_intent_exists=progress.start_intent_exists or progress.loaded_observed,
            failed_start_reconciled=progress.failed_start_reconciled,
        )
    except RuntimeError as exc:
        if str(exc) == "COMPONENT_TRANSITION_GENERATION_JOURNAL_UNVERIFIED":
            raise
        _, latest = ledger.read()
        pending = generation_progress([row["phase"] for row in latest])
        if pending.start_intent_exists or pending.loaded_observed:
            if deferred_failure():
                return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        raise
    if result == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED":
        return result
    assert expected_run is not None
    identity = expected_run["identity"]

    def collect(*, startup: bool) -> tuple[dict[str, Any], dict[str, Any], bool]:
        nonlocal anchor_at
        current_run = _generation_invocation(root)
        _need(current_run is not None, "OBSERVER_GENERATION_PROCESS_ABSENT")
        assert current_run is not None
        if current_run != expected_run:
            assert expected_run is not None
            _generation_restart_proof(expected_run, current_run, anchor_at)
            raise _GenerationUpstreamDeferred("AUTOMATIC_RESTART_OBSERVED")
        binding.verify(candidate=True)
        check_neighbors(neighbors)
        scope_check()
        db = read_db()
        owners = _observer_socket_owners(db["owner_pids"])
        _need(len(owners) == db["owner_count"] == db["observer_locks"]
              and all(all(row.get(k) == identity[k] for k in identity) for row in owners),
              "OBSERVER_GENERATION_SOCKET_OWNER_DRIFT")
        progressed = validate_db(db, startup=startup)
        ready, status = historical._status_for_startup(invocation_cutover) if startup else (
            False, json.loads(historical._STATUS.read_bytes())
        )
        if not startup:
            ready = historical._ready_status(status)
        if status.get("reason") in ("R06_PUBLICATION_AGE_WAIT", "R06_DISPATCH_PIN_EXPIRED") or (
            status.get("state") == "DEGRADED_WAITING_CLOSED_REF"
        ):
            historical._assert_degraded_fence(db, status)
        _need(_generation_invocation(root) == expected_run, "OBSERVER_GENERATION_PROCESS_DRIFT")
        sample = {
            "identity": identity, "owners": owners, "owner_count": db["owner_count"],
            "financial": db["financial"], "financial_counts": db["counts"],
            "observer_ready": ready,
        }
        ledger.record("GENERATION_STARTUP_SAMPLE" if startup else "GENERATION_STABILITY_SAMPLE",
                      sample=sample, invocation=expected_run, checkpoint={k: db[k] for k in (
                          "rows", "transitions", "boundaries",
                      )})
        anchor_at = datetime.now(UTC)
        return sample, db, progressed

    try:
        deadline = time.monotonic() + timing.startup_seconds
        seen_owner = False
        while time.monotonic() < deadline:
            sample, db, advanced = collect(startup=True)
            _need(not seen_owner or db["owner_count"] == 1, "OBSERVER_GENERATION_OWNER_LOST")
            seen_owner = seen_owner or db["owner_count"] == 1
            if sample["observer_ready"] and seen_owner and advanced:
                break
            time.sleep(timing.startup_poll_seconds)
        else:
            ledger.record("GENERATION_BEHAVIOR_DEFERRED:OBSERVER_STARTUP_NOT_READY")
            return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        first: dict[str, dict[str, Any]] | None = None
        window = SignedStabilityWindow(
            time.monotonic(), identity, verification_scope="NO_ORDER_RETAINED", timing=timing,
        )
        while True:
            sample, db, advanced = collect(startup=False)
            before = window.window_started
            result = window.observe(sample, monotonic_at=time.monotonic(),
                                    observed_at=datetime.now(UTC),
                                    closed_boundaries=db["boundaries"], progressed=advanced)
            if window.window_started is None:
                first = None
            elif before is None:
                first = gap.rows_by_scope(db["rows"])
            if result == "STABILITY_ACCEPTED":
                final = gap.rows_by_scope(db["rows"])
                gap.require(first is not None and all(
                    final[k]["last_publication_id"] > first[k]["last_publication_id"]
                    for k in first
                ), "GENERATION_NO_WINDOW_PROGRESS")
                break
            time.sleep(timing.sample_seconds)
        log = subprocess.run([
            "/usr/bin/journalctl", "-b", "-u", _UNIT, "_PID=" + str(identity["pid"]),
            "--since", invocation_cutover.strftime("%Y-%m-%d %H:%M:%S UTC"), "--no-pager",
        ], capture_output=True, text=True, timeout=20)
        _need(log.returncode == 0 and not re.search(
            r"NativeSourceProofUnavailable|status=4[23]|Main process exited|"
            r"Traceback|R06_PG_ONLY_BLOCKED", log.stdout,
        ), "OBSERVER_GENERATION_TERMINAL_RUNTIME_FAULT")
        recovery = {
            "closed_ref_events": historical._closed_ref_events(log.stdout),
            "publication_age_events": historical._age_events(log.stdout),
        }
        sample, db, _ = collect(startup=False)
        _need(sample["observer_ready"], "OBSERVER_GENERATION_FINAL_NOT_READY")
        preflight()
        ledger.record("GENERATION_RUNTIME_ACCEPTED", receipt={
            **window.receipt(), **recovery, "state": "OBSERVER_FRESH_GENERATION_PASS",
            "selected_commit": root.name, "loaded_commit": root.name, "identity": identity,
            "invocation": expected_run, "source_session": session, "producer": producer,
            "historical_session": plan["source_session"], "cutover": cutover.isoformat(),
            "last_checkpoints": db["rows"], "transitions": db["transitions"],
            "history": db["history"], "neighbors_unchanged": True,
            "financial_mutation": False, "exchange_readiness": "NOT_CHECKED",
        })
        return "COMPONENT_RUNTIME_ACCEPTED"
    except _GenerationUpstreamDeferred as exc:
        ledger.record("GENERATION_BEHAVIOR_DEFERRED:" + str(exc))
        return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    except gap.GapEvidenceBlocked as exc:
        # A proven lineage/provenance failure is a technical failure, not
        # an Exchange gate. The generic rail restores the exact prior unit.
        rollback_component_generation(
            binding, boot_state=boot_state, record=record, cause=str(exc),
        )
        return "COMPONENT_GENERATION_ROLLED_BACK"
    except RuntimeError as exc:
        if str(exc) != "COMPONENT_TRANSITION_GENERATION_JOURNAL_UNVERIFIED" and deferred_failure():
            return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        raise



def _generation_predecessor_context(
    plan: dict[str, Any], *, raw: bytes, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, journal: Path,
) -> tuple[retained.RetainedEvidence, Path, dict[str, Any]]:
    """Bind exact reviewed request to a stopped accepted predecessor."""
    saved = None
    if journal.exists() or journal.is_symlink():
        _protected(journal)
        events = [json.loads(line) for line in journal.read_bytes().splitlines()]
        _need(bool(events) and events[0]["phase"] == "ADMISSION"
              and events[0]["request_sha256"] == _hash(raw),
              "OBSERVER_GENERATION_SUCCESSOR_ADMISSION")
        first = _observer_backup(backup_root, _hash(raw), 1)
        _protected(first, directory=True)
        _protected(first / "manifest.json")
        manifest = json.loads((first / "manifest.json").read_bytes())
        saved = manifest["predecessor"]
        _need(events[0].get("predecessor_sha256") == _hash(_json(saved))
              and manifest["main"] == events[0]["main"]
              and gap.retained_db_matches(manifest["initial"], saved["snapshot"]),
              "OBSERVER_GENERATION_SUCCESSOR_BACKUP")
    proof = admit_stopped_generation_predecessor(
        baseline=plan["baseline"], prior_request_main=plan["prior_request_main"],
        reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
        state_root=state_root, retained_admission=saved, backup_root=backup_root,
        manifest_sha=plan["baseline_manifest_sha256"],
    )
    _need(proof["baseline"] == plan["baseline"]
          and proof["prior_request_sha256"] == plan["prior_request_sha256"]
          and proof["manifest_sha256"] == plan["baseline_manifest_sha256"]
          and proof["producer"] == plan["producer"]
          and proof["source_session"] == plan["source_session"],
          "OBSERVER_GENERATION_SUCCESSOR_PREDECESSOR")
    prior_raw = git_bytes("show", plan["prior_request_main"] + ":" + _REQUEST)
    _need(_hash(prior_raw) == plan["prior_request_sha256"],
          "OBSERVER_GENERATION_SUCCESSOR_REQUEST_DRIFT")
    consumed = (state_root / ("observer-component-" + _hash(prior_raw) + ".jsonl")
                if proof.get("predecessor_kind") == "RETAINED"
                else ComponentGenerationJournal(state_root, prior_raw).path)
    _protected(consumed)
    _need(_hash(consumed.read_bytes()) == proof["prior_journal_sha256"],
          "OBSERVER_GENERATION_SUCCESSOR_JOURNAL_DRIFT")
    snapshot = proof["snapshot"]
    evidence = retained.RetainedEvidence(
        session=plan["source_session"], original_cutover=gap.stamp(proof["original_cutover"]),
        history=snapshot["history"], rows=snapshot["rows"], transitions=snapshot["transitions"],
        counts=snapshot["counts"], payload=plan["baseline"],
        bootstrap_payload=proof.get("bootstrap_payload", plan["baseline"]),
    )
    retained.validate_retained(snapshot, evidence, technical_retained=True)
    return evidence, consumed, proof


def run_observer_release(
    raw: bytes, *, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path,
    sub: str,
    historical_neighbors: HistoricalNeighborMatcher = _neighbor_prior_matches,
    timing: ReleaseTiming | None = None,
) -> str:
    """Existing no-order retained epoch; never creates a new financial epoch."""
    timing = timing or ReleaseTiming(startup_seconds=660)
    plan = parse_observer_request(raw)
    current_successor = plan["schema_version"] == 4
    successor = plan["schema_version"] in (2, 3, 4)
    source_check()
    root = component_release_root("ENTRY_OBSERVER", plan["payload"])
    generation = ComponentGenerationJournal(state_root, raw)
    if generation.exists():
        _need(plan["schema_version"] in (2, 3, 5), "OBSERVER_GENERATION_REQUEST_SCOPE")
        return _run_fresh_observer_generation(
            generation, raw=raw, plan=plan, root=root, reviewed_main=reviewed_main,
            git_bytes=git_bytes, source_check=source_check, state_root=state_root,
            sub=sub, timing=timing,
        )
    if plan["schema_version"] == 5:
        admission = _terminal_generation_initial(
            plan, reviewed_main=reviewed_main, git_bytes=git_bytes, source_check=source_check,
            state_root=state_root, backup_root=backup_root, sub=sub,
        )
        return _run_fresh_observer_generation(
            generation, raw=raw, plan=plan, root=root, reviewed_main=reviewed_main,
            git_bytes=git_bytes, source_check=source_check, state_root=state_root,
            sub=sub, timing=timing, admission=admission,
        )
    owner = root.parent.parent
    journal = state_root / ("observer-component-" + _hash(raw) + ".jsonl")
    loaded_marker = owner / "journal" / (root.name + ".loaded.json")
    predecessor = None
    if current_successor:
        if journal.exists() or journal.is_symlink():
            _protected(journal)
            current_history = [json.loads(line) for line in journal.read_bytes().splitlines()]
            _need(bool(current_history), "OBSERVER_GENERATION_SUCCESSOR_ADMISSION")
            if current_history[-1]["phase"] == "OBSERVER_RELEASE_COMMITTED":
                _protected(loaded_marker)
                receipt = json.loads(loaded_marker.read_bytes())
                _need(receipt["loaded_commit"] == root.name
                      and receipt["identity"] == _identity(root)
                      and current_history[-1]["receipt_sha256"] == _hash(_json(receipt)),
                      "OBSERVER_ACCEPTED_IDENTITY_DRIFT")
                return "COMPONENT_ALREADY_ACCEPTED"
        evidence, consumed, predecessor = _generation_predecessor_context(
            plan, raw=raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
            source_check=source_check, state_root=state_root, backup_root=backup_root,
            journal=journal,
        )
        # The request remains immutable. Bind its independently verified
        # protected history in the existing backup/adoption transaction.
        plan = {**plan, "retained_journal_sha256": predecessor["prior_journal_sha256"]}
    else:
        consumed = owner / "journal" / (retained.PAYLOAD + ".gap-v1.jsonl")
        _protected(consumed)
        evidence = retained.journal_evidence(consumed.read_bytes())
    _need(evidence.session == plan["source_session"], "OBSERVER_RETAINED_SESSION")
    historical.SOURCE_SESSION = evidence.session
    historical._GAP = gap
    if successor:
        historical.PAYLOAD = plan["payload"]

    def read_db() -> dict[str, Any]:
        if successor:
            return _db(root, evidence.session, include_bridges=True)
        return _db(root, evidence.session)
    def verify_prior(current: dict[str, Any]) -> None:
        if predecessor is None:
            _prior_accepted(plan, root, state_root, backup_root, current, evidence)
        else:
            _need(gap.retained_db_matches(current, predecessor["snapshot"])
                  and _hash(consumed.read_bytes()) == plan["retained_journal_sha256"],
                  "OBSERVER_GENERATION_SUCCESSOR_BASELINE_DRIFT")

    adopted_resume = False
    if journal.exists():
        _protected(journal)
        history = [json.loads(line) for line in journal.read_bytes().splitlines()]
        last = history[-1]
        adopted_resume = successor and any(row["phase"] == "SUCCESSOR_ADOPTED"
                                           for row in history)
        if last["phase"] == "OBSERVER_RELEASE_COMMITTED":
            _protected(loaded_marker)
            receipt = json.loads(loaded_marker.read_bytes())
            _need(receipt["loaded_commit"] == root.name and receipt["identity"] == _identity(root),
                  "OBSERVER_ACCEPTED_IDENTITY_DRIFT")
            return "COMPONENT_ALREADY_ACCEPTED"
    _need(not loaded_marker.exists() and not loaded_marker.is_symlink(),
          "OBSERVER_PRIOR_RECEIPT_PRESENT")
    unit_path = ObserverUnitBindings._path(_UNIT)
    old = ObserverUnitBindings._read(unit_path)
    _need(old is not None, "OBSERVER_PRIOR_UNIT")
    assert old is not None
    state = _unit(_UNIT)
    _need(state["ActiveState"] in (("inactive", "failed") if successor else ("inactive",))
          and state["MainPID"] == "0" and not state["DropInPaths"]
          and state["FragmentPath"] == str(unit_path)
          and state["WorkingDirectory"] == str(root.parent / plan["baseline"]),
          "OBSERVER_PRIOR_INACTIVE_IDENTITY")
    staged_main = None
    if successor:
        if adopted_resume:
            history, _ = _adopted_rollback_history(journal, _hash(raw), reviewed_main, git_bytes)
            staged_main = history[0]["main"]
        elif journal.exists():
            staged_main, _ = _successor_retry_history(journal, _hash(raw), reviewed_main, git_bytes)
        else:
            staged_main = _existing_stage_main(root, raw, reviewed_main, git_bytes)
        status = json.loads(historical._STATUS.read_bytes())
        if adopted_resume:
            # This is a historical stopped-generation status, NOT current
            # readiness. Actual PID=0 and old binding were verified above.
            _need(status["source_commit"] == plan["payload"]
                  and status["observer_epoch_id"] == evidence.session
                  and status["trading_effect"] == "NONE", "OBSERVER_ADOPTED_PRIOR_STATUS")
        else:
            _need(status["source_commit"] == plan["baseline"] and status["observer_ready"] is False
                  and status["trading_effect"] == "NONE" and status["state"] == "BLOCKED",
                  "OBSERVER_SUCCESSOR_PRIOR_STATUS")
        new = _prepare_successor(plan, reviewed_main, git_bytes, root, old, staged_main=staged_main)
    else:
        new = _verify_candidate(plan, reviewed_main, git_bytes, root, old)
    candidate_manifest_sha = _hash((root / "COMPONENT_MANIFEST.json").read_bytes())
    prior_manifest_sha256 = plan["baseline_manifest_sha256"] if successor else None
    backup = _release_backup(
        "ENTRY_OBSERVER", plan["baseline"], prior_manifest_sha256=prior_manifest_sha256,
    )
    _socket_preflight()
    # No new activation intent or adoption against a terminal retained epoch.
    # A previous adoption must be reconciled from its immutable journals,
    # backup bindings and actual stopped historical checkpoints first.
    if successor and not current_successor and (adopted_resume or
                      (not journal.exists() and not journal.is_symlink())):
        proof = _read_probe(root, _RETAINED_SOURCE_PROBE.replace(
            "__PINNED_SOURCE_SESSION__", json.dumps(evidence.session),
        ))
        if _retained_source_terminal_gap(proof, evidence.session, plan["producer"]):
            historical_receipt: dict[str, str] = {}
            if adopted_resume:
                journal_sha = _hash(journal.read_bytes())
                stopped = _db(root, evidence.session, include_bridges=True,
                              terminal_history=True)
                neighbors = _protected_neighbors(sub)
                _, preadoption, _, _ = _reconcile_adopted_rollback(
                    plan, journal, backup_root, _hash(raw), reviewed_main, git_bytes,
                    old, new, neighbors, stopped, evidence,
                    historical_neighbors=historical_neighbors, technical_retained=True,
                    terminal_history=True,
                )
                _prior_accepted(plan, root, state_root, backup_root, preadoption, evidence)
                if plan["schema_version"] == 3:
                    superseded_sha = _reconcile_superseded_adoption(
                        plan, root, state_root, backup_root, reviewed_main, git_bytes,
                        old, neighbors, preadoption, historical_neighbors=historical_neighbors,
                    )
                    first = json.loads(journal.read_bytes().splitlines()[0])
                    _need(first.get("superseded_journal_sha256") == superseded_sha,
                          "OBSERVER_SUPERSEDED_JOURNAL_DRIFT")
                _need(_hash(journal.read_bytes()) == journal_sha
                      and _protected_neighbors(sub) == neighbors,
                      "OBSERVER_TERMINAL_RECONCILIATION_DRIFT")
                historical_receipt = {
                    "rollback_journal_sha256": journal_sha,
                    "retained_checkpoint_sha256": _hash(_json({
                        k: v for k, v in stopped.items() if k not in ("counts", "financial")
                    })),
                }
            source_check()
            _need(_unit(_UNIT) == state and ObserverUnitBindings._read(unit_path) == old,
                  "OBSERVER_PRIOR_UNIT_DRIFT")
            deferred = record_deferred_activation(
                state_root, raw, component="ENTRY_OBSERVER", payload=plan["payload"],
                baseline=plan["baseline"], artifact_sha256=candidate_manifest_sha,
                prior_unit_sha256=_hash(old), reason="UPSTREAM_RETAINED_SESSION_TERMINAL_GAP",
                **historical_receipt,
            )
            if not adopted_resume:
                return deferred
            session = next(row[0] for row in proof["rows"] if row[2] == "ACTIVE")
            fresh = _db(root, session, include_bridges=True)
            gap.validate_fresh_generation_baseline(
                fresh, stopped, session=session, previous_session=evidence.session,
                producer=plan["producer"], payload=root.name,
            )
            return _run_fresh_observer_generation(
                generation, raw=raw, plan=plan, root=root, reviewed_main=reviewed_main,
                git_bytes=git_bytes, source_check=source_check, state_root=state_root,
                sub=sub, timing=timing, admission={
                    "retained": stopped, "initial": fresh, "neighbors": neighbors,
                },
            )
    initial = read_db()
    if successor and not adopted_resume:
        verify_prior(initial)
        evidence = replace(evidence, rows=initial["rows"])
    original_retained_rows = evidence.rows
    _check_source(root, evidence.session, plan["producer"])
    candidate_probe = historical._CANDIDATE_PROBE
    if current_successor:
        # This is existing same-epoch no-order adoption, not fresh epoch
        # creation. The guarded bridge still verifies effective Entry safety.
        exposure = "    _require_no_exposure_or_requests(c)\n"
        _need(candidate_probe.count(exposure) == 1, "OBSERVER_GENERATION_PROBE_SCOPE")
        candidate_probe = candidate_probe.replace(exposure, "", 1)
    preflight = _read_probe(root, candidate_probe.replace(
        "__PINNED_SOURCE_SESSION__", json.dumps(evidence.session),
    ))
    _need(preflight["source_commit"] == root.name and preflight["session"] == evidence.session
          and preflight["producer"] == plan["producer"] and preflight["bundles"] == 2
          and set(preflight["symbols"]) == _SYMBOLS, "OBSERVER_CANDIDATE_PREFLIGHT")
    neighbors = _protected_neighbors(sub)
    previous = initial
    cutover: datetime | None = None
    accepted: dict[str, Any] = {}
    identity: dict[str, Any] = {}
    request_sha = _hash(raw)
    _protected(backup_root, directory=True)
    attempt = 1
    superseded_sha = None
    adopted_sha = None
    preadoption = initial
    if adopted_resume:
        attempt, preadoption, resumed_evidence, adopted_sha = _reconcile_adopted_rollback(
            plan, journal, backup_root, request_sha, reviewed_main, git_bytes, old, new,
            neighbors, initial, evidence, historical_neighbors=historical_neighbors,
            technical_retained=True,
        )
        verify_prior(preadoption)
        original_retained_rows = preadoption["rows"]
        evidence = resumed_evidence
    if plan["schema_version"] == 3:
        superseded_sha = _reconcile_superseded_adoption(
            plan, root, state_root, backup_root, reviewed_main, git_bytes, old, neighbors,
            preadoption, historical_neighbors=historical_neighbors,
        )
    if journal.exists():
        if superseded_sha is not None:
            first = json.loads(journal.read_bytes().splitlines()[0])
            _need(first.get("superseded_journal_sha256") == superseded_sha,
                  "OBSERVER_SUPERSEDED_JOURNAL_DRIFT")
        if adopted_resume:
            # Exact adopted receipt and monotone stopped state already proved.
            pass
        elif successor:
            attempt = _reconcile_successor_attempt(
                journal, backup_root, request_sha, reviewed_main, old, new, neighbors,
                initial, plan["retained_journal_sha256"], git_bytes,
                historical_neighbors=historical_neighbors, technical_retained=True,
            )
        else:
            attempt = _reconcile_observer_attempt(
                journal, backup_root, request_sha, reviewed_main, old, new, neighbors,
                initial, plan["retained_journal_sha256"], evidence,
            )
        # The consumed receipt remains immutable; only a reconciled new
        # stopped checkpoint is the baseline for the next acceptance window.
        evidence = replace(evidence, rows=initial["rows"])
    retained.validate_retained(initial, evidence, technical_retained=True)
    backup_dir = _observer_backup(backup_root, request_sha, attempt)
    backup_dir.mkdir(mode=0o700)
    prior_bindings = {"prior.service": old}
    _write(backup_dir / "prior.service", old, 0, 0o400)
    backup_manifest = _json({
        "main": reviewed_main, "backup": backup, "prior_unit_sha256": _hash(old),
        "candidate_unit_sha256": _hash(new), "neighbors": neighbors,
        "retained_journal_sha256": plan["retained_journal_sha256"],
        "initial": initial,
        **({"predecessor": predecessor} if predecessor is not None else {}),
    })
    _write(backup_dir / "manifest.json", backup_manifest, 0, 0o600)
    _syncdir(backup_dir)
    _syncdir(backup_root)
    _verify_rollback_checkpoint(backup_dir, backup_manifest, prior_bindings)
    if attempt == 1:
        admission = {"phase": "ADMISSION", "main": reviewed_main, "request_sha256": request_sha}
        if predecessor is not None:
            admission["predecessor_sha256"] = _hash(_json(predecessor))
        if superseded_sha is not None:
            admission["superseded_journal_sha256"] = superseded_sha
        _write(journal, _json(admission) + b"\n", 0, 0o600)
        _syncdir(state_root)
    else:
        _record(journal, "ADMISSION", main=reviewed_main, request_sha256=request_sha,
                attempt=attempt, prior_outcome=(
                    "EXACT_ADOPTED_ROLLBACK_RECONCILED" if adopted_resume else
                    "EXACT_ADOPTION_RECONCILED" if successor else "EXACT_ROLLBACK_RECONCILED"
                ),
                prior_journal_sha256=_hash(journal.read_bytes()))

    rollback_history_proof: dict[str, Any] = {}

    def record(phase: str) -> None:
        nonlocal cutover
        if phase == "DEPLOY_START_INTENT":
            cutover = datetime.now(UTC)
        _record(journal, phase, **(rollback_history_proof if phase == "ROLLBACK_SCOPE_VERIFIED"
                                  else {}))

    def check_neighbors(prior: object) -> None:
        _need(_protected_neighbors(sub) == prior, "OBSERVER_NEIGHBOR_DRIFT")

    def before() -> object:
        source_check()
        _verify_rollback_checkpoint(backup_dir, backup_manifest, prior_bindings)
        if predecessor is not None:
            _need(_hash(consumed.read_bytes()) == plan["retained_journal_sha256"],
                  "OBSERVER_GENERATION_SUCCESSOR_JOURNAL_DRIFT")
        if successor:
            _need(_release_backup(
                "ENTRY_OBSERVER", plan["baseline"],
                prior_manifest_sha256=prior_manifest_sha256,
            ) == backup, "OBSERVER_ROLLBACK_REFERENCE_DRIFT")
        check_neighbors(neighbors)
        _need(gap.retained_db_matches(read_db(), initial), "OBSERVER_PRESTART_DB_DRIFT")
        retained.validate_retained(initial, evidence, technical_retained=True)
        _socket_preflight()
        _need(ObserverUnitBindings._read(unit_path) == old, "OBSERVER_PRIOR_UNIT_DRIFT")
        _need(_hash((root / "COMPONENT_MANIFEST.json").read_bytes())
              == candidate_manifest_sha, "OBSERVER_PREPARED_MANIFEST_DRIFT")
        return neighbors

    def loaded_check(unit: str, candidate: bool) -> None:
        _need(unit == _UNIT and candidate, "OBSERVER_LOADED_SCOPE")
        _identity(root)

    def scope_check() -> None:
        nonlocal previous
        check_neighbors(neighbors)
        _check_source(root, evidence.session, plan["producer"])
        db = read_db()
        gap.financial_observation(db)
        if _unit(_UNIT)["MainPID"] == "0":
            gap.validate_sample(
                db, initial, previous, session=evidence.session,
                producer=plan["producer"], payload=evidence.payload,
                cutover=evidence.original_cutover, startup=True, contained=True,
                bootstrap_payload=evidence.bootstrap_payload, technical_retained=True,
            )
            _need(db["observer_locks"] == 0, "OBSERVER_ROLLBACK_OWNER_PRESENT")
            previous = db

    def rollback_scope_check() -> None:
        nonlocal previous
        check_neighbors(neighbors)
        # The adapter has already re-attested the restored unit and PID=0.
        # Do not require a currently ready producer to prove stopped rollback.
        db = _db(root, evidence.session, include_bridges=successor, rollback_history=True)
        _verify_stopped_rollback_history(initial, previous, db, evidence, plan["producer"])
        rollback_history_proof.update(
            source=db["source"], checkpoint_sha256=_hash(_json(db["rows"])),
            behavior="NOT_VERIFIED",
        )
        previous = db

    binding = ObserverUnitBindings(
        commit=root.name, old=old, new=new, preflight=before, loaded_check=loaded_check,
        signed_check=None, scope_check=scope_check, neighbor_check=check_neighbors,
        prior_commit=plan["baseline"] if successor else None,
        rollback_scope_check=rollback_scope_check,
    )

    if adopted_resume:
        _need(adopted_sha is not None, "OBSERVER_ADOPTED_RECEIPT_MISSING")
        _record(journal, "SUCCESSOR_ADOPTION_RETAINED", adopted_sha256=adopted_sha)
    elif successor:
        # Prove the complete physical stop graph, prior binding, signed
        # safety, and exact candidate before append-only DB adoption.
        def recheck_adoption() -> None:
            binding.before()
            source_check()
            _need(gap.retained_db_matches(read_db(), initial)
                  and _protected_neighbors(sub) == neighbors,
                  "OBSERVER_SUCCESSOR_PREADOPTION_DRIFT")
            # binding.before() rechecked the exact scoped rollback checkpoint.

        recheck_adoption()
        _record(journal, "SUCCESSOR_ADOPTION_INTENT", baseline_sha256=_hash(_json(initial)))
        try:
            _adopt_successor_with_retry(
                root, plan, initial, recheck=recheck_adoption,
                record_retry=lambda number, reason: _record(
                    journal, "SUCCESSOR_ADOPTION_SERIALIZATION_RETRY",
                    retry_number=number, reason=reason,
                ),
            )
        except RuntimeError as exc:
            if str(exc).startswith("COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC="):
                _record(journal, "SUCCESSOR_ADOPTION_FAILED", reason=str(exc))
            raise
        adopted = read_db()
        _validate_successor_adoption(initial, adopted, plan["baseline"], plan["payload"],
                                     technical_retained=current_successor)
        _write(backup_dir / "adopted.json", _json(adopted), 0, 0o600)
        _record(journal, "SUCCESSOR_ADOPTED", adopted_sha256=_hash(_json(adopted)))
        initial = adopted
        previous = initial
        evidence = replace(evidence, rows=initial["rows"], history=initial["history"],
                           payload=plan["payload"])
        retained.validate_retained(initial, evidence, technical_retained=True)

    def collect(*, startup: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        nonlocal previous
        binding.verify(candidate=True)
        _need(_identity(root) == identity, "OBSERVER_PROCESS_DRIFT")
        check_neighbors(neighbors)
        _check_source(root, evidence.session, plan["producer"])
        db = read_db()
        _need(db["owner_count"] == db["observer_locks"], "OBSERVER_OWNER_PARITY")
        owners = _observer_socket_owners(db["owner_pids"])
        _need(len(owners) == db["observer_locks"], "OBSERVER_SOCKET_OWNER_COUNT")
        if not all(all(row.get(k) == identity[k] for k in identity) for row in owners):
            _record(journal, "OBSERVER_SOCKET_OWNER_REJECTED", expected=identity, owners=owners)
            raise RuntimeError("COMPONENT_HOST_OBSERVER_SOCKET_OWNER_DRIFT")
        if startup and db["owner_count"] == 0:
            retained.validate_retained(db, evidence, technical_retained=True)
            ready, status = False, {}
        else:
            gap.validate_sample(
                db, initial, previous, session=evidence.session, producer=plan["producer"],
                payload=root.name, cutover=evidence.original_cutover, startup=startup,
                bootstrap_payload=evidence.bootstrap_payload, technical_retained=True,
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
        deadline = time.monotonic() + timing.startup_seconds
        seen_owner = False
        while time.monotonic() < deadline:
            sample, db = collect(startup=True)
            if seen_owner:
                _need(db["owner_count"] == 1, "OBSERVER_STARTUP_OWNER_LOST")
            seen_owner = seen_owner or db["owner_count"] == 1
            _record(journal, "OBSERVER_STARTUP_SAMPLE", sample=sample)
            prior_rows = gap.rows_by_scope(initial["rows"])
            rows = gap.rows_by_scope(db["rows"])
            if (sample["observer_ready"] and seen_owner
                    and all(rows[k]["last_publication_id"] > prior_rows[k]["last_publication_id"]
                            for k in prior_rows)):
                break
            time.sleep(timing.startup_poll_seconds)
        else:
            raise RuntimeError("COMPONENT_HOST_OBSERVER_STARTUP_TIMEOUT")
        accepted = retained.run_retained_acceptance(
            initial, evidence, identity, None, collect=collect, collect_signed=None,
            verification_scope="NO_ORDER_RETAINED", timing=timing,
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

    # Exact stopped unit and retained DB state are independently re-attested.
    # This no-order component does not own Exchange/financial readiness.
    # The generic rollback and the complete behavior window remain required.
    result = transition_component(
        binding, record=record, exercise_rollback=False, accept=accept, scope_only=True,
    )
    _need(result == "COMPONENT_RUNTIME_ACCEPTED" and bool(accepted), "OBSERVER_ACCEPTANCE")
    receipt = {
        **accepted, "state": "OBSERVER_RETAINED_RESUME_PASS", "component": "ENTRY_OBSERVER",
        "installed_commit": root.name, "loaded_commit": root.name, "identity": identity,
        "pid": identity["pid"], "process_start_ticks": identity["start_ticks"],
        "financial_mutation": False, "neighbors_unchanged": True,
        "financial_counts_unchanged": previous["counts"] == initial["counts"],
        "signed_identities_unchanged": None,
        "exchange_readiness": "NOT_CHECKED_NO_ORDER_RETAINED",
        "registration": ("SUCCESSOR_APPEND_ONLY" if successor else "RETAINED_UNCHANGED"),
        "original_retained_checkpoints": original_retained_rows,
        "resume_baseline_sha256": _hash(_json(initial)),
    }
    _write(loaded_marker, _json(receipt) + b"\n", 0, 0o440)
    _syncdir(loaded_marker.parent)
    _record(journal, "OBSERVER_RELEASE_COMMITTED", receipt_sha256=_hash(_json(receipt)),
            loaded_commit=root.name)
    return result

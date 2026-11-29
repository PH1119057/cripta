"""#865 independent MarketSource ONE UNIT cutover; no Entry/Exit/ARM writes.

Root-only sealed no-argument management action. Package staging is separate.
The old source session must remain a real GAP, not be joined to the new one.
Expected old/live release, exact artifact and root ACL are immutable evidence.
"""
from __future__ import annotations

import contextlib
import fcntl
import grp
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

# The owned root controller and the read-only signed Exit helper are sealed
# against unexpected file-set changes; imports must not create __pycache__.
sys.dont_write_bytecode = True

from component_release_market_source_stage import (
    LEGACY_SHA, OLD_UNIT_SHA, SOURCE_SHA, _CONTROLLER_ROOT, _OWNER, _ROOT, _UNIT_PATH,
    _digest, _deny, _expected_dir, _old_unit, _source_exact,
    inspect_prepared_market_source, pinned_market_source_unit,
    verify_sealed_market_source_controller,
)

_CONTROLLER = _CONTROLLER_ROOT
_JOURNAL = _OWNER / "journal" / ("market-source-" + SOURCE_SHA + ".jsonl")
_ROLLBACK = _OWNER / "rollback" / ("old-unit-" + OLD_UNIT_SHA + ".service")
_LOCK = Path("/run/lock/cripta-install-verified-release.lock")
_UNIT = "cripta-native-public-trade-source.service"
_STATUS = Path("/var/lib/cripta/native_public_trade_source/status.json")
_OLD_CODE = Path("/srv/cripta/runtime/releases") / LEGACY_SHA
_SIGNED_OWNER = Path("/srv/cripta/components/exit/releases/.owner-controller-849-v3")
_NEIGHBORS = (
    "cripta-universal-entry-observer.service",
    "cripta-universal-entry-consumer.service",
    "cripta-universal-exit-consumer.service",
    "cripta-private-runtime.service",
    "cripta-private-runtime@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-universal-entry-consumer@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-lifecycle-supervisor.service",
    "cripta-position-supervisor.service",
    "cripta-safety-observer.service",
    "cripta-universal-exit-shadow.service",
)
_READY_WAIT_SECONDS = 180
_SYMBOLS = frozenset({"APTUSDT","ARBUSDT","DOTUSDT","INJUSDT","LTCUSDT"})
_BACKUP_MARKER = Path("/var/lib/cripta/backup/latest.json")
_BACKUP_ROOT = Path("/data/cripta/backups/system")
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
def _command(*args: str, timeout: int = 30) -> str:
    result = subprocess.run(
        args, capture_output=True, text=True, timeout=timeout,
        env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin",
             "LANG":"C", "LC_ALL":"C"},
    )
    if result.returncode:
        _deny("MANAGEMENT_COMMAND_FAILED")
    return result.stdout.strip()


_SOURCE_COMPATIBILITY_PREPARATION = r'''
"""Single-use exact P90 producer compatibility attestation; no trades."""
import json
from pathlib import Path
import psycopg
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID,SUB_ID
from bybit_workbench.universal_entry.p90l90_real_source_compatibility import (
    P90RealSourceCompatibilityUnverified,
    inspect_real_source_identity,
    register_real_source_compatibility,
)
from bybit_workbench.universal_entry.runtime_loader import load_active_strategy_bundles

source_commit="b6fdfcfa1fde70caee1c24dd84533ad433eb5431"
root=Path("/srv/cripta/components/market_source/releases")/source_commit
if root.resolve()!=root or not (root/"INSTALLED_COMMIT").is_file():
    raise RuntimeError("P90_SOURCE_COMPATIBILITY_STAGED_ROOT_INVALID")
if (root/"INSTALLED_COMMIT").read_text().strip()!=source_commit:
    raise RuntimeError("P90_SOURCE_COMPATIBILITY_COMPONENT_IDENTITY_INVALID")
with psycopg.connect(
    "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
    options="-c statement_timeout=15000 -c lock_timeout=3000",
) as conn:
    with conn.transaction():
        conn.execute(
            "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, READ WRITE"
        )
        epochs=conn.execute(
            "SELECT epoch_id FROM strategy_entry.p90l90_real_source_epochs "
            "WHERE status='ACTIVE' ORDER BY opened_at,epoch_id",
        ).fetchall()
        if len(epochs)!=1 or not isinstance(epochs[0][0],str):
            raise RuntimeError("P90_SOURCE_COMPATIBILITY_ACTIVE_EPOCH_INVALID")
        epoch=epochs[0][0]
        bundles=tuple(
            b for b in load_active_strategy_bundles(conn)
            if b.card.strategy_id in (MAIN_ID,SUB_ID)
        )
        try:
            identity=inspect_real_source_identity(
                conn,epoch_id=epoch,loaded_commit=source_commit,bundles=bundles,
            )
        except P90RealSourceCompatibilityUnverified as exc:
            if str(exc)!="P90_REAL_SOURCE_COMPATIBILITY_RELEASE_NOT_REGISTERED":
                raise
            gate=conn.execute(
                "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
            ).fetchone()
            if gate!=(0,):
                raise RuntimeError("P90_SOURCE_COMPATIBILITY_FINANCIAL_GATE_NOT_OFF")
            row=conn.execute(
                "SELECT source_commit FROM strategy_entry.p90l90_real_source_epochs "
                "WHERE epoch_id=%s",(epoch,),
            ).fetchone()
            if row is None:
                raise RuntimeError("P90_SOURCE_COMPATIBILITY_ORIGIN_MISSING")
            old=Path("/srv/cripta/runtime/releases")/row[0]
            if (old/"INSTALLED_COMMIT").is_file():
                origin={"origin_root":old}
            else:
                origin={"origin_git_checkout":Path("/srv/cripta/source_checkout")}
            register_real_source_compatibility(
                conn,epoch_id=epoch,loaded_commit=source_commit,
                bundles=bundles,current_root=root,**origin,
            )
            identity=inspect_real_source_identity(
                conn,epoch_id=epoch,loaded_commit=source_commit,bundles=bundles,
            )
        if source_commit not in identity.approved_producers:
            raise RuntimeError("P90_SOURCE_COMPATIBILITY_PRODUCER_UNAPPROVED")
print(json.dumps({
    "state":"P90_SOURCE_PRODUCER_COMPATIBILITY_VERIFIED",
    "producer":source_commit,
    "financial_arm_changed":False,
    "exchange_requests":0,
    "strategy_mutations":0,
},sort_keys=True))
'''


def _register_scoped_source_compatibility() -> None:
    """Existing canonical technical INSERT, from the exact service cripta role."""
    argv = [
        "/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
        "PYTHONDONTWRITEBYTECODE=1",
        "PYTHONPATH=" + str(_ROOT / "src") + ":" + str(_ROOT),
        str(_ROOT / ".venv/bin/python"), "-B", "-c",
        _SOURCE_COMPATIBILITY_PREPARATION,
    ]
    result=json.loads(_command(*argv,timeout=40))
    if (result.get("state")!="P90_SOURCE_PRODUCER_COMPATIBILITY_VERIFIED"
        or result.get("producer")!=SOURCE_SHA
        or result.get("financial_arm_changed") is not False
        or result.get("exchange_requests")!=0
        or result.get("strategy_mutations")!=0):
        _deny("SOURCE_PRODUCER_COMPATIBILITY_UNVERIFIED")


def _read_cr_session() -> dict[str, object]:
    argv = [
        "/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
        "PYTHONDONTWRITEBYTECODE=1", "PYTHONPATH=" + str(_OLD_CODE / "src"),
        str(_OLD_CODE / ".venv/bin/python"), "-B", "-c", _SOURCE_PROBE,
    ]
    result = json.loads(_command(*argv,timeout=20))
    if (not isinstance(result,dict) or
        not isinstance(result.get("session"),str) or
        re.fullmatch(r"[0-9a-f]{32}",result["session"]) is None or
        result.get("source_commit") not in (LEGACY_SHA,SOURCE_SHA) or
        result.get("state")!="ACTIVE" or
        result.get("advisory_owner_count")!=1 or
        not isinstance(result.get("symbol_accepted"),dict)):
        _deny("PG_NATIVE_SESSION_IDENTITY_UNVERIFIED")
    return result


_GAP_PROBE = """
import json,sys,psycopg
with psycopg.connect(
    "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5 "
    "options='-c default_transaction_read_only=on'",
) as c:
    row=c.execute(
        "SELECT state,ended_at FROM analytics.native_public_trade_source_sessions "
        "WHERE source_session_id=%s",(sys.argv[1],),
    ).fetchone()
    print(json.dumps({
        "state":row[0] if row else None,
        "ended_at":row[1].isoformat() if row and row[1] else None,
    }))
"""


def _prove_old_source_gap(session: str) -> None:
    if re.fullmatch(r"[a-f0-9]{32}",session) is None:
        _deny("OLD_EPOCH_IDENTITY_INVALID")
    result=json.loads(_command(
        "/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
        "PYTHONDONTWRITEBYTECODE=1",
        str(_OLD_CODE / ".venv/bin/python"), "-B",
        "-c", _GAP_PROBE, session, timeout=20,
    ))
    if result != {"state":"GAP","ended_at":result.get("ended_at")} or not isinstance(result.get("ended_at"),str):
        _deny("OLD_SOURCE_SESSION_GAP_NOT_PROVEN")


def _signed_snapshot() -> dict[str, object]:
    # The attested Exit root controller is intentionally NOT readable by the
    # unprivileged cripta actor. Its own signed GET helper delegates private
    # read-only work to cripta and returns a sanitized in-memory snapshot.
    sys.path.insert(0,str(_SIGNED_OWNER))
    try:
        from component_release_exit_transition import (
            _check_sealed_controller_root,
            _collect_credential_local_exit_snapshot,
        )
        _check_sealed_controller_root()
        result = _collect_credential_local_exit_snapshot()
    finally:
        sys.path.pop(0)
    if not isinstance(result,dict):
        _deny("SIGNED_PRIVATE_SNAPSHOT_UNVERIFIED")
    return result

def _verify_signed_equal(before: dict[str,object], after: dict[str,object]) -> None:
    # Use the already-reviewed Exit owner comparison, not a new fake parity.
    sys.path.insert(0,str(_SIGNED_OWNER))
    try:
        from component_release_exit_signed_preflight import _compare_recovery_snapshots
        verdict = _compare_recovery_snapshots(before=before, after=after)
    finally:
        sys.path.pop(0)
    if (verdict.get("state") !=
            "SIGNED_EXISTING_POSITION_AND_PROTECTION_PRESERVED_READ_ONLY"
        or verdict.get("signed_protection_snapshot_unchanged") is not True):
        _deny("SIGNED_EXCHANGE_PROTECTION_CHANGED")


def _systemd_state(unit: str) -> dict[str,object]:
    raw=_command("/usr/bin/systemctl","show",unit,
                 "-p","MainPID","-p","NRestarts","-p","ActiveState",
                 "-p","SubState","-p","ExecMainStartTimestamp",timeout=10)
    data=dict(row.split("=",1) for row in raw.splitlines() if "=" in row)
    try:
        pid=int(data["MainPID"])
        restarts=int(data["NRestarts"])
    except (KeyError,ValueError) as exc:
        raise RuntimeError("MARKET_SOURCE_SYSTEMD_IDENTITY_UNVERIFIED") from exc
    return {
        "pid":pid,"restarts":restarts,"active":data.get("ActiveState"),
        "sub":data.get("SubState"),
    }


def _neighbors() -> dict[str,dict[str,object]]:
    return {name:_systemd_state(name) for name in _NEIGHBORS}


def _write_file_exact(path: Path, contents: bytes, mode: int) -> None:
    if path.exists() or path.is_symlink():
        _deny("PROTECTED_OUTPUT_ALREADY_EXISTS")
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    try:
        os.write(fd,contents)
        os.fchmod(fd,mode)
        os.fchown(fd,0,0)
        os.fsync(fd)
    finally:os.close(fd)


def _append_event(phase: str, **fields: object) -> None:
    # Only fixed event names, never log secrets or raw signed account details.
    allowed = frozenset({
        "BASELINE","OLD_STOP_REQUESTED","OLD_STOPPED_GAP",
        "UNIT_CANDIDATE_REPLACED","NEW_START_REQUESTED",
        "NEW_PROCESS_PROVEN","NEW_SIGNED_PROTECTION_PRESERVED",
        "NEIGHBORS_AND_GATE_PRESERVED","ACCEPTED",
        "ROLLBACK_REQUESTED","ROLLBACK_OLD_UNIT_RESTORED",
        "ROLLBACK_OLD_PROCESS_RECOVERED","ROLLBACK_UNKNOWN",
    })
    if phase not in allowed:
        _deny("JOURNAL_PHASE_NOT_APPROVED")
    entry={"phase":phase,"at":datetime.now(UTC).isoformat(),"component":SOURCE_SHA,
           **fields}
    fd=os.open(_JOURNAL,os.O_WRONLY|os.O_APPEND|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        st=os.fstat(fd)
        if (st.st_uid!=0 or not stat.S_ISREG(st.st_mode)
                or stat.S_IMODE(st.st_mode)!=0o600):
            _deny("JOURNAL_OWNER_UNVERIFIED")
        os.write(fd,(json.dumps(entry,sort_keys=True,separators=(",",":"))+"\n").encode())
        os.fsync(fd)
    finally:os.close(fd)


def _unit_atomic_replace(new: bytes) -> None:
    if not _UNIT_PATH.is_file() or _UNIT_PATH.is_symlink():
        _deny("UNIT_PATH_NOT_REGULAR")
    st=_UNIT_PATH.lstat()
    if st.st_uid!=0 or st.st_gid!=0 or stat.S_IMODE(st.st_mode)!=0o644:
        _deny("UNIT_OWNER_OR_MODE_DRIFT")
    scratch=_UNIT_PATH.with_name(".cripta-market-source-865-pending.service")
    _write_file_exact(scratch,new,0o644)
    try:
        os.replace(scratch,_UNIT_PATH)
        dirfd=os.open(_UNIT_PATH.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(dirfd)
        finally:os.close(dirfd)
    finally:
        if scratch.exists():scratch.unlink()


def _status_current(expected_commit: str, *, previous_session: str,
                    new_pid: int) -> dict[str,object]:
    status=json.loads(_STATUS.read_text())
    actual=_systemd_state(_UNIT)
    if (actual["active"]!="active" or actual["pid"]<=0
        or actual["pid"]==new_pid
        or status.get("state")!="ACTIVE"
        or status.get("source_commit")!=expected_commit
        or not re.fullmatch(r"[0-9a-f]{32}",str(status.get("session") or ""))
        or status["session"]==previous_session):
        _deny("NEW_LOADED_PROCESS_OR_SOURCE_SESSION_UNVERIFIED")
    cwd=Path("/proc")/str(actual["pid"])/"cwd"
    target=_ROOT if expected_commit==SOURCE_SHA else _OLD_CODE
    if cwd.resolve()!=target:
        _deny("PROCESS_CWD_NOT_PINNED")
    data=(Path("/proc")/str(actual["pid"])/"cmdline").read_bytes().split(b"\x00")
    executable=(target/"operations/monitoring/native_public_trade_source.py")
    loaded_source = (
        Path(item.decode("utf-8")).resolve()
        for item in data if item and item.endswith(b"/native_public_trade_source.py")
    )
    if not any(path == executable for path in loaded_source):
        _deny("PROCESS_EXECUTABLE_SOURCE_NOT_PINNED")
    return {"pid":actual["pid"],"session":status["session"]}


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


def _native_ready(
    expected_commit: str, *, before_session: str, before_pid: int,
) -> dict[str,object]:
    end = time.monotonic() + _READY_WAIT_SECONDS
    while time.monotonic() < end:
        try:
            loaded = _status_current(expected_commit,
                                     previous_session=before_session,
                                     new_pid=before_pid)
            state = _read_cr_session()
            if (_five_cursors_ready(state, loaded, expected_commit, datetime.now(UTC))
                    and _status_current(expected_commit,
                                        previous_session=before_session,
                                        new_pid=before_pid) == loaded):
                return loaded
        except (OSError, KeyError, ValueError, RuntimeError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)
    _deny("POSTCUTOVER_FIVE_SYMBOL_NATIVE_LIVENESS_NOT_VERIFIED")


_NO_ACTIVE_WRITER_PROBE = r'''
import json,psycopg
with psycopg.connect(
    "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5 "
    "options='-c default_transaction_read_only=on -c statement_timeout=7000'",
) as c:
    active=c.execute(
        "SELECT count(*) FROM analytics.native_public_trade_source_sessions "
        "WHERE market_source_id='ms-bybit-mainnet-public-v1' AND state='ACTIVE'"
    ).fetchone()[0]
    key="cripta:market-source:native-public-trade:one-producer:v1"
    locks=c.execute("""SELECT count(*) FROM pg_locks WHERE locktype='advisory'
       AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
       AND classid=((hashtextextended(%s,0)>>32)&4294967295)::oid
       AND objid=(hashtextextended(%s,0)&4294967295)::oid AND objsubid=1
       AND mode='ExclusiveLock' AND granted""",(key,key)).fetchone()[0]
    print(json.dumps({"active":active,"locks":locks}))
'''


def _prove_no_active_native_writer() -> None:
    verdict = json.loads(_command(
        "/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
        "PYTHONDONTWRITEBYTECODE=1",
        str(_OLD_CODE / ".venv/bin/python"), "-B", "-c", _NO_ACTIVE_WRITER_PROBE,
        timeout=20,
    ))
    if verdict != {"active": 0, "locks": 0}:
        _deny("PREVIOUS_NATIVE_WRITER_OR_ACTIVE_EPOCH_REMAINS")


def _verify_fresh_backup() -> None:
    def protected(path: Path, *, directory: bool = False) -> None:
        st = path.lstat()
        expected_type = stat.S_ISDIR if directory else stat.S_ISREG
        if (path.resolve() != path or not expected_type(st.st_mode)
                or st.st_uid != 0 or st.st_mode & 0o022):
            _deny("BACKUP_PATH_OR_OWNER_DRIFT")

    protected(_BACKUP_MARKER)
    marker = json.loads(_BACKUP_MARKER.read_bytes())
    stamp = marker.get("created_at_utc")
    if (marker.get("state") != "verified"
            or not isinstance(stamp, str)
            or re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp) is None):
        _deny("BACKUP_MARKER_NOT_VERIFIED")
    created = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    if not timedelta(0) <= datetime.now(UTC) - created < timedelta(hours=2):
        _deny("BACKUP_NOT_FRESH")
    path = _BACKUP_ROOT / stamp
    if marker.get("path") != str(path):
        _deny("BACKUP_PATH_NOT_PINNED")
    protected(path, directory=True)
    manifest = path / "manifest.json"
    sums = path / "SHA256SUMS"
    protected(manifest)
    protected(sums)
    info = json.loads(manifest.read_bytes())
    if info.get("database") != "cripta" or info.get("created_at_utc") != stamp:
        _deny("BACKUP_DATABASE_IDENTITY_DRIFT")
    checksums = {}
    for line in sums.read_text(encoding="ascii").splitlines():
        parts = line.split("  ")
        if (len(parts) != 2 or re.fullmatch(r"[a-f0-9]{64}", parts[0]) is None
                or parts[1] in checksums):
            _deny("BACKUP_CHECKSUM_MANIFEST_INVALID")
        checksums[parts[1]] = parts[0]
    if set(checksums) != {"cripta.pgdump", "project.tar.gz", "configuration.tar.gz"}:
        _deny("BACKUP_CHECKSUM_FILE_SET_INVALID")
    for filename, expected in checksums.items():
        file = path / filename
        protected(file)
        with file.open("rb") as handle:
            actual = hashlib.file_digest(handle, "sha256").hexdigest()
        if actual != expected:
            _deny("BACKUP_CHECKSUM_DRIFT")


@contextlib.contextmanager
def _exclusive_root_lock():
    fd=os.open(_LOCK,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0:
            _deny("GLOBAL_RELEASE_LOCK_OWNER_DRIFT")
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            _deny("RELEASE_ALREADY_OWNED")
        yield
    finally:
        with contextlib.suppress(OSError):fcntl.flock(fd,fcntl.LOCK_UN)
        os.close(fd)


def _unit_rollback_to_old(
    previous_session: str, previous_pid: int, *,
    expected_neighbors: dict[str,dict[str,object]],
    expected_signed: dict[str,object],
    expected_financial: dict[str,object],
) -> bool:
    try:
        _append_event("ROLLBACK_REQUESTED")
        _command("/usr/bin/systemctl","stop",_UNIT,timeout=30)
        _prove_no_active_native_writer()
        old=_ROLLBACK.read_bytes()
        if _digest(old)!=OLD_UNIT_SHA:
            _deny("OLD_ROLLBACK_BYTES_DRIFT")
        _unit_atomic_replace(old)
        _command("/usr/bin/systemctl","daemon-reload",timeout=20)
        _append_event("ROLLBACK_OLD_UNIT_RESTORED")
        _command("/usr/bin/systemctl","start",_UNIT,timeout=30)
        observed=_native_ready(LEGACY_SHA,before_session=previous_session,
                               before_pid=previous_pid)
        if _digest(_UNIT_PATH.read_bytes())!=OLD_UNIT_SHA:
            _deny("OLD_UNIT_NOT_RESTORED")
        _verify_signed_equal(expected_signed, _signed_snapshot())
        if _neighbors() != expected_neighbors:
            _deny("ROLLBACK_NEIGHBOR_PROCESS_DRIFT")
        after=_read_cr_session()
        if (after.get("session") != observed["session"]
                or _systemd_state(_UNIT)["pid"] != observed["pid"]
                or not _five_cursors_ready(after, observed, LEGACY_SHA, datetime.now(UTC))):
            _deny("ROLLBACK_SOURCE_EPOCH_CHANGED_BEFORE_ACCEPTANCE")
        if {key:after.get(key) for key in expected_financial} != expected_financial:
            _deny("ROLLBACK_FINANCIAL_STATE_DRIFT")
        _append_event("ROLLBACK_OLD_PROCESS_RECOVERED",
                      current_pid=observed["pid"],
                      signed_protection_preserved=True,
                      neighbors_and_financial_state_preserved=True)
        return True
    except Exception:
        _append_event("ROLLBACK_UNKNOWN")
        return False


def cutover_market_source_once() -> dict[str,object]:
    """Single authentic root cutover, no args, no trading or other unit writes."""
    if os.geteuid()!=0 or sys.platform!="linux":
        _deny("ROOT_LINUX_REQUIRED")
    verify_sealed_market_source_controller()
    gid=grp.getgrnam("cripta").gr_gid
    _expected_dir(_OWNER,uid=0,gid=gid,mode=0o750)
    _expected_dir(_OWNER/"journal",uid=0,gid=gid,mode=0o750)
    _expected_dir(_OWNER/"rollback",uid=0,gid=gid,mode=0o750)
    _expected_dir(_CONTROLLER,uid=0,gid=gid,mode=0o550)
    with _exclusive_root_lock():
        if _JOURNAL.exists():
            _deny("PREVIOUS_RELEASE_ATTEMPT_EXISTS_RECONCILE_FIRST")
        _source_exact()
        inspect_prepared_market_source()
        _verify_fresh_backup()
        old=_old_unit()
        new=pinned_market_source_unit(old)
        if _digest(new)!=_digest((_ROOT/"pinned-market-source.service").read_bytes()):
            _deny("PINNED_UNIT_NOT_PROVEN")
        baseline=_systemd_state(_UNIT)
        if baseline["active"]!="active" or baseline["pid"]<=0:
            _deny("OLD_SOURCE_UNIT_NOT_ACTIVE")
        source=_read_cr_session()
        if source["source_commit"]!=LEGACY_SHA:
            _deny("OLD_SOURCE_COMMIT_DRIFT")
        if source.get("advisory_owner_count") != 1:
            _deny("OLD_SOURCE_LOCK_UNVERIFIED")
        before_neighbors=_neighbors()
        signed=_signed_snapshot()
        before_financial={k:source.get(k) for k in
                          ("gate","permissions","arms","account_arms")}
        if before_financial != {"gate": 0, "permissions": 0, "arms": 0, "account_arms": 0}:
            _deny("SCOPED_RELEASE_REQUIRES_DISARMED_GATE")
        # The new producer commit must be accepted by the existing Exit/R06
        # source-identity contract BEFORE touching the old MarketSource unit.
        # Canonical registration is append-only DB compatibility evidence,
        # not an Entry/Exit order, financial ARM or checkpoint rewrite.
        _register_scoped_source_compatibility()
        if not _ROLLBACK.exists():
            _write_file_exact(_ROLLBACK,old,0o440)
        elif _digest(_ROLLBACK.read_bytes())!=OLD_UNIT_SHA:
            _deny("OLD_ROLLBACK_DRIFT")
        if (_systemd_state(_UNIT) != baseline
                or _read_cr_session()["session"] != source["session"]):
            _deny("BASELINE_CHANGED_BEFORE_STOP")
        _append_event("BASELINE",old_pid=baseline["pid"],
                      old_session=source["session"],
                      unit_sha=OLD_UNIT_SHA)
        installed=False
        try:
            _append_event("OLD_STOP_REQUESTED")
            _command("/usr/bin/systemctl","stop",_UNIT,timeout=30)
            old_result=_systemd_state(_UNIT)
            if old_result["active"]=="active" or old_result["pid"]!=0:
                _deny("OLD_SOURCE_NOT_STOPPED")
            # Native source stop marks a real GAP. Never replace an ACTIVE
            # session's continuity with the future producer's cursor.
            _prove_old_source_gap(str(source["session"]))
            _prove_no_active_native_writer()
            _append_event("OLD_STOPPED_GAP")
            _unit_atomic_replace(new)
            installed=True
            _append_event("UNIT_CANDIDATE_REPLACED")
            _command("/usr/bin/systemctl","daemon-reload",timeout=20)
            _append_event("NEW_START_REQUESTED")
            _command("/usr/bin/systemctl","start",_UNIT,timeout=30)
            current=_native_ready(SOURCE_SHA,
                                  before_session=source["session"],
                                  before_pid=baseline["pid"])
            _append_event("NEW_PROCESS_PROVEN",new_pid=current["pid"],
                          new_session=current["session"])
            _verify_signed_equal(signed,_signed_snapshot())
            _append_event("NEW_SIGNED_PROTECTION_PRESERVED")
            after=_read_cr_session()
            if (after.get("session") != current["session"]
                    or _systemd_state(_UNIT)["pid"] != current["pid"]
                    or not _five_cursors_ready(after, current, SOURCE_SHA, datetime.now(UTC))):
                _deny("NEW_SOURCE_EPOCH_CHANGED_BEFORE_ACCEPTANCE")
            before_tuple={k:source.get(k) for k in
                          ("gate","permissions","arms","account_arms")}
            after_tuple={k:after.get(k) for k in
                         ("gate","permissions","arms","account_arms")}
            if before_tuple!=after_tuple or _neighbors()!=before_neighbors:
                _deny("FINANCIAL_OR_NEIGHBOR_CHANGED")
            _append_event("NEIGHBORS_AND_GATE_PRESERVED")
            if _digest(_UNIT_PATH.read_bytes())!=_digest(new):
                _deny("ACTIVE_UNIT_HASH_DRIFT")
            _append_event("ACCEPTED",new_pid=current["pid"])
            return {
                "state":"MARKET_SOURCE_ONLY_CUTOVER_ACCEPTED",
                "source_commit":SOURCE_SHA,
                "new_pid":current["pid"],
                "neighbor_units_unchanged":True,
                "signed_private_protection_unchanged":True,
                "old_epoch_not_inherited":True,
            }
        except Exception:
            recovered=_unit_rollback_to_old(
                previous_session=source["session"],
                previous_pid=baseline["pid"],
                expected_neighbors=before_neighbors,
                expected_signed=signed,
                expected_financial=before_financial,
            ) if installed or _systemd_state(_UNIT)["active"]!="active" else True
            if not recovered:
                _deny("RELEASE_FAILED_ROLLBACK_UNKNOWN")
            _deny("RELEASE_FAILED_OLD_SOURCE_RECOVERED")


if __name__ == "__main__":
    if (len(sys.argv)!=1 or
        Path(sys.argv[0])!=_CONTROLLER/"component_release_market_source_transition.py"):
        raise SystemExit("MARKET_SOURCE_ROOT_CONTROLLER_NO_ARGUMENTS_REQUIRED")
    print(json.dumps(cutover_market_source_once(),sort_keys=True))

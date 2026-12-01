#!/usr/bin/env python3
"""#865: sealed, fixed SUB observation-service start, never a trading rail."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ACCOUNT = "ta-853ac5fcd58185697396d33cd57459fa"
CONNECTOR = "ac-ec57819f875f1bfd929a382d6dc8a125"
MAIN = "ta-2122c81ecff14f3b85b102db605212f7"
GLOBAL = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
ROOT = Path("/usr/local/libexec/cripta-sub-safety-start-865")
RUNTIME = Path("/srv/cripta/runtime/current")
RELEASE = RUNTIME.parent / "releases" / GLOBAL
AUDIT = Path("/data/cripta/script_archive/release_backups")
LOCK = Path("/run/lock/cripta-install-verified-release.lock")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "LANG": "C", "PGCONNECT_TIMEOUT": "5"}
UNITS = (
    (f"cripta-lifecycle-account@{ACCOUNT}.service", "cripta-lifecycle-account@.service",
     "account_lifecycle_worker.py", "81b2b40b117d07717bac4c184f115c21d7c88e3bbef8e3bd55624563de214329",
     "5fa7183acad7dabde56acdae4ee3a3f0d45b239a8ba883c701422e570d9e5feb",
     Path(f"/var/lib/cripta/lifecycle_account/account-{ACCOUNT}")),
    (f"cripta-account-position@{ACCOUNT}.service", "cripta-account-position@.service",
     "account_position_runtime.py", "2a2ebcc76ddaa09b5634f6c92d6649b46bff7631c3efede2c971ef3286f2a9de",
     "b8a443163facabccd581a94c9ac0ae7fe406cc770f37f1bfb886e6c9257f77df",
     Path(f"/var/lib/cripta/account_position/account-{ACCOUNT}")),
)
NEIGHBORS = (
    "cripta-native-public-trade-source.service", "cripta-universal-entry-observer.service",
    "cripta-universal-entry-consumer.service",
    f"cripta-universal-entry-consumer@{ACCOUNT}.service", "cripta-universal-exit-consumer.service",
    "cripta-private-runtime.service", f"cripta-private-runtime@{ACCOUNT}.service",
    "cripta-lifecycle-supervisor.service", "cripta-position-supervisor.service",
    "cripta-safety-observer.service", "cripta-runtime-recovery-supervisor.service",
    "cripta-release-controller.service", "postgresql.service",
)
FIELDS = ("Id", "ActiveState", "SubState", "MainPID", "NRestarts", "UnitFileState",
          "FragmentPath", "DropInPaths", "NeedDaemonReload", "User", "Group",
          "WorkingDirectory", "ExecStart", "ReadWritePaths", "ProtectSystem")
SQL = f"""
SELECT json_build_object(
 'reader',current_user,'session',session_user,'db',current_database(),
 'readonly',current_setting('transaction_read_only'),
 'gate',(SELECT enabled FROM control.execution_gates WHERE mode='mainnet'),
 'permissions',(SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled),
 'arms',(SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'),
 'account_arms',(SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'),
 'pending',(SELECT count(*) FROM runtime.trade_commands
            WHERE state NOT IN ('completed','failed','cancelled','rejected')),
 'critical',(SELECT count(*) FROM runtime.lifecycle_faults WHERE state='OPEN'
             AND severity='CRITICAL' AND
             (coalesce(nullif(exact_ids->>'fault_scope_kind',''),'GLOBAL')<>'ACCOUNT'
              OR exact_ids->>'trading_account_id'='{ACCOUNT}')),
 'counts',ARRAY[(SELECT count(*) FROM strategy_entry.execution_requests),
                (SELECT count(*) FROM strategy_entry.execution_dispatches),
                (SELECT count(*) FROM strategy_exit.execution_requests),
                (SELECT count(*) FROM strategy_exit.execution_dispatches),
                (SELECT count(*) FROM runtime.trade_commands)],
 'latches',(SELECT coalesce(json_agg(json_build_array(trading_account_id,
               account_connector_id,reason,blocked_at) ORDER BY trading_account_id,
               account_connector_id),'[]') FROM runtime.account_entry_safety_blocks),
 'main_ready',EXISTS(SELECT 1 FROM runtime.entry_consumer_health
             WHERE trading_account_id='{MAIN}' AND release_commit='{GLOBAL}'
               AND state='READY' AND observed_at>=clock_timestamp()-interval '8 seconds')
);
"""


class Blocked(RuntimeError):
    pass


def require(ok: bool, why: str) -> None:
    if not ok:
        raise Blocked(why)


def command(args: list[str], *, timeout: int = 12, data: bytes | None = None) -> bytes:
    result = subprocess.run(args, input=data, capture_output=True, cwd="/",
                            env=ENV, timeout=timeout, check=False)
    require(result.returncode == 0, "COMMAND_FAILED:" + Path(args[0]).name)
    return result.stdout


def metadata(path: Path, uid: int, gid: int, mode: int, directory: bool = False) -> None:
    info = path.lstat()
    require(path.resolve() == path and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
            == (uid, gid, mode), "METADATA_DRIFT:" + str(path))
    require(stat.S_ISDIR(info.st_mode) if directory else
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0,
            "FILE_TYPE_DRIFT:" + str(path))


def exact_bytes(path: Path, uid: int, gid: int, mode: int) -> bytes:
    metadata(path, uid, gid, mode)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (uid, gid, mode)
                and 0 < info.st_size <= 262144, "FILE_METADATA_DRIFT")
        result = f.read()
        require(len(result) == info.st_size, "FILE_SIZE_DRIFT")
        return result


def seal() -> dict:
    require(sys.platform == "linux" and os.geteuid() == 0 and len(sys.argv) == 1
            and Path(__file__) == ROOT / "controller.py", "SEALED_ROOT_NOARG_REQUIRED")
    metadata(ROOT, 0, 0, 0o700, True)
    require({p.name for p in ROOT.iterdir()} == {"controller.py", "SOURCE_MANIFEST.json"},
            "SEALED_FILE_SET")
    raw = exact_bytes(ROOT / "controller.py", 0, 0, 0o400)
    record = json.loads(exact_bytes(ROOT / "SOURCE_MANIFEST.json", 0, 0, 0o400))
    require(set(record) == {"schema", "scope", "source_commit", "source_blob", "sha256",
                            "reviewed_head", "tree", "ci_pass"}
            and record["schema"] == 1 and record["scope"] == "SUB_ACCOUNT_SAFETY_START_ONLY"
            and record["ci_pass"] is True
            and all(isinstance(record[k], str) and re.fullmatch("[0-9a-f]{40}", record[k])
                    for k in ("source_commit", "source_blob", "reviewed_head", "tree"))
            and record["sha256"] == hashlib.sha256(raw).hexdigest()
            and record["source_blob"] ==
            hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
            "SEAL_DRIFT")
    return record


def show(unit: str) -> dict:
    raw = command(["/usr/bin/systemctl", "show", "--no-pager",
                   *[f"--property={field}" for field in FIELDS], unit])
    row = dict(line.split("=", 1) for line in raw.decode().splitlines() if "=" in line)
    require(row.get("Id") == unit, "UNIT_IDENTITY:" + unit)
    return row


def validate_unit(row: dict, spec: tuple) -> None:
    unit, template, worker, _, _, path = spec
    exe = str(RUNTIME / ".venv/bin/python")
    argv = exe + " " + str(RUNTIME / "operations/monitoring" / worker)
    expected = {"Id": unit, "UnitFileState": "static", "DropInPaths": "",
                "FragmentPath": "/etc/systemd/system/" + template, "NeedDaemonReload": "no",
                "User": "cripta", "Group": "cripta", "WorkingDirectory": str(RUNTIME),
                "ReadWritePaths": str(path), "ProtectSystem": "strict", "NRestarts": "0"}
    require(all(row.get(k) == v for k, v in expected.items()), "UNIT_CONTRACT:" + unit)
    require(row.get("ExecStart", "").startswith("{ path=" + exe + " ; argv[]=" + argv
                                                + " ; ignore_errors=no ;")
            and row["ExecStart"].count("argv[]=") == 1, "UNIT_EXECSTART:" + unit)
    require((row.get("ActiveState"), row.get("SubState"), row.get("MainPID"))
            == ("inactive", "dead", "0") or
            (row.get("ActiveState") == "active" and row.get("SubState") == "running"
             and str(row.get("MainPID", "")).isdigit() and int(row["MainPID"]) > 0),
            "UNIT_NOT_START_ELIGIBLE:" + unit)


def verify_files() -> None:
    require(RUNTIME.resolve() == RELEASE
            and (RELEASE / "INSTALLED_COMMIT").read_text().strip() == GLOBAL
            and Path("/var/lib/cripta/release/INSTALLED_COMMIT").read_text().strip() == GLOBAL,
            "GLOBAL_RELEASE_DRIFT")
    for _, template, worker, unit_hash, worker_hash, path in UNITS:
        raw = exact_bytes(Path("/etc/systemd/system") / template, 0, 0, 0o644)
        require(hashlib.sha256(raw).hexdigest() == unit_hash, "UNIT_BYTES_DRIFT")
        raw = exact_bytes(RELEASE / "operations/monitoring" / worker, 107, 109, 0o644)
        require(hashlib.sha256(raw).hexdigest() == worker_hash, "WORKER_BYTES_DRIFT")
        metadata(path, 107, 109, 0o750, True)
        command(["/usr/local/sbin/cripta-permission-preflight", "--actor", "cripta",
                 "--check", "create-child:" + str(path),
                 "--check", "read:" + str(RELEASE / "operations/monitoring" / worker)])
    # Metadata only: never read credential or env contents.
    metadata(Path(f"/etc/cripta/lifecycle-account-{ACCOUNT}.env"), 0, 109, 0o640)
    metadata(Path(f"/etc/cripta/credentials/bybit-sub-{ACCOUNT}.cred"), 0, 0, 0o600)
    checker = Path("/usr/local/libexec/cripta-p90-account-generation-index-865.py")
    require(hashlib.sha256(exact_bytes(checker, 0, 0, 0o644)).hexdigest()
            == "fb3a7b90b3a494a67e7328a6c49306a7f9cf35f6ec44b82806aa263e2ad684ec",
            "INDEX_CHECKER_DRIFT")
    proof = json.loads(command(["/usr/bin/python3", "-I", "-B", str(checker), "--check"],
                               timeout=35))
    require(proof.get("state") == "CHECK_INSTALLED_INDEX"
            and proof.get("runtime_behavior_verified") is True, "INDEX_CHECK_FAILED")


def snapshot() -> dict:
    return json.loads(command(
        ["/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/env",
         "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=5000",
         "/usr/bin/psql", "-X", "-w", "-h", "/var/run/postgresql", "-p", "5432",
         "-U", "cripta", "-d", "cripta", "-v", "ON_ERROR_STOP=1", "-qAt"],
        data=SQL.encode("ascii")))


def validate_snapshot(row: dict) -> None:
    require(all(row.get(k) == v for k, v in {
        "reader": "cripta", "session": "cripta", "db": "cripta", "readonly": "on",
        "gate": 0, "permissions": 0, "arms": 0, "account_arms": 0,
        "pending": 0, "critical": 0, "main_ready": True,
    }.items()), "DB_SAFETY_UNVERIFIED")
    require(isinstance(row.get("counts"), list) and len(row["counts"]) == 5
            and isinstance(row.get("latches"), list), "DB_SHAPE")
    for latch in row["latches"]:
        require(isinstance(latch, list) and len(latch) == 4, "LATCH_SHAPE")
        if latch[0] == ACCOUNT:
            require(latch[1] == CONNECTOR and latch[2] == "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN",
                    "UNEXPECTED_SUB_LATCH")


def neighbors() -> dict:
    return {unit: tuple(show(unit).get(k) for k in ("ActiveState", "MainPID", "NRestarts"))
            for unit in NEIGHBORS}


def preserved(before: dict, after: dict) -> bool:
    return before["counts"] == after["counts"] and [
        x for x in before["latches"] if x[0] != ACCOUNT
    ] == [x for x in after["latches"] if x[0] != ACCOUNT]


def status(path: Path) -> dict:
    return json.loads(exact_bytes(path, 107, 109, 0o644))


def fresh(value: object, ttl: int, minimum: datetime) -> bool:
    try:
        stamp = datetime.fromisoformat(str(value))
        return stamp.tzinfo is not None and stamp >= minimum and (
            0 <= (datetime.now(UTC) - stamp).total_seconds() <= ttl)
    except (ValueError, TypeError):
        return False


def ready(local: dict, position: dict, global_status: dict, started: datetime) -> bool:
    return (local.get("state") == "VERIFIED_ACCOUNT_SCAN"
            and fresh(local.get("observed_at"), 30, started)
            and local.get("positions_seen") == 0 and local.get("exchange_positions_seen") == 0
            and local.get("opened_faults") == 0 and local.get("protection_states") == {}
            and position.get("state") == "SAMPLED_PARTIAL"
            and fresh(position.get("observed_at"), 45, started)
            and type(position.get("sampled")) is int and position["sampled"] >= 0
            and global_status.get("state") == "RUNNING"
            and fresh(global_status.get("observed_at"), 15, datetime.min.replace(tzinfo=UTC)))


def start_pair() -> dict:
    verify_files()
    before = snapshot()
    validate_snapshot(before)
    prior = neighbors()
    require(prior["cripta-release-controller.service"] == ("inactive", "0", "0"),
            "GLOBAL_RELEASE_ACTIVE")
    rows = [show(spec[0]) for spec in UNITS]
    for row, spec in zip(rows, UNITS, strict=True):
        validate_unit(row, spec)
    started = datetime.now(UTC)
    for row, spec in zip(rows, UNITS, strict=True):
        if row["ActiveState"] == "inactive":
            command(["/usr/bin/systemctl", "start", spec[0]], timeout=20)
        current = show(spec[0])
        validate_unit(current, spec)
        require(current["ActiveState"] == "active", "UNIT_START_UNVERIFIED")
        require(neighbors() == prior, "NEIGHBOR_DRIFT")
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        current_rows = [show(spec[0]) for spec in UNITS]
        for row, spec in zip(current_rows, UNITS, strict=True):
            validate_unit(row, spec)
            require(row["ActiveState"] == "active", "UNIT_LIVENESS_LOST")
        local = status(UNITS[0][-1] / "status.json")
        position = status(UNITS[1][-1] / "status.json")
        global_status = status(Path("/var/lib/cripta/lifecycle_supervisor/status.json"))
        if ready(local, position, global_status, started):
            after = snapshot()
            validate_snapshot(after)
            require(neighbors() == prior and preserved(before, after), "PRESERVATION_DRIFT")
            return {"state": "SUB_OBSERVATION_SERVICES_READY", "started_at": started.isoformat(),
                    "units": {row["Id"]: int(row["MainPID"]) for row in current_rows},
                    "local_state": local["state"], "positions_seen": local["positions_seen"],
                    "exchange_positions_seen": local["exchange_positions_seen"],
                    "position_state": position["state"], "sampled": position["sampled"],
                    "global_lifecycle": global_status["state"], "neighbors": prior,
                    "counts": after["counts"], "controller_financial_mutation": False}
        time.sleep(1)
    raise Blocked("SUB_OBSERVATION_STATUS_DEADLINE")


def durable(path: Path, record: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(json.dumps(record, sort_keys=True).encode())
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def main() -> int:
    import fcntl

    record = seal()
    metadata(AUDIT, 0, 0, 0o700, True)
    audit = AUDIT / ("sub-safety-start-865-" + record["source_commit"])
    fd = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and info.st_nlink == 1 and info.st_mode & 0o077 == 0, "LOCK_IDENTITY")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # No blind repeat after any unknown/partial outcome.
        audit.mkdir(mode=0o700)
        durable(audit / "intent.json", {"commit": record["source_commit"],
                                       "scope": record["scope"],
                                       "at": datetime.now(UTC).isoformat(),
                                       "units": [spec[0] for spec in UNITS]})
        try:
            result = start_pair()
        except BaseException as exc:
            durable(audit / "blocked.json", {"state": "BLOCKED_RECONCILE_NO_RETRY",
                    "reason": str(exc) if isinstance(exc, Blocked) else type(exc).__name__})
            raise
        durable(audit / "receipt.json", result)
        print(json.dumps(result, sort_keys=True))
        return 0
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print("SUB_START_BLOCKED:" + (str(exc) if isinstance(exc, Blocked)
                                      else type(exc).__name__), file=sys.stderr)
        raise SystemExit(2) from None

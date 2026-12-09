#!/usr/bin/env python3
"""#642 transitional fixed Mode GIN migration adapter; no arbitrary SQL.

Source and test preparation only until the exact approved management rail,
signed/writer admission and rollback obligations are verified.
The DB actor is Unix/DB postgres; root owns only OS locks and protected reads.
No service lifecycle, grants, trading, Exchange or financial mutation.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

INSTALLED = Path("/usr/local/libexec/cripta-mode-reference-index-migration-642.py")
SOURCE = Path("/srv/cripta/source_checkout/operations/sql")
UP = SOURCE / "20261209_mode_reference_lookup_index.sql"
DOWN = SOURCE / "rollback/20261209_mode_reference_lookup_index.sql"
UP_HASH = "6b716a1500ed27a4ed4692034887868afa3a0f43bd197934744ca512d4e6208a"
DOWN_HASH = "b09b8481ddf6a257c2aca91cae59c368309fd65dd54052811dc48d6993d49eff"
CANDIDATE = "4989ef45515c76ea639f5850affc2e6e2f3fcdcb"
RESTORE = Path("/data/cripta/script_archive/rolling_restore_642_20261208T192031Z")
RESTORE_HASH = "8ddbf97cd64b8e4a8b6943b0746c808db316f3d69177a419999b6b0eea62a7e8"
ARCHIVE_HASH = "53c5caff8ff15eb61fe81cb759ccce1af8540de52d81d8fa031afdd326a9cc38"
COMPONENT = Path("/usr/local/libexec/cripta-maintenance/rolling_state_retention")
PACKAGE = COMPONENT / "releases/ade9d378b10b6f17afbc1a9dde5b5be66bdfa236"
PACKAGE_HASHES = {
    "state_retention.py": "fe521b1830cccce4c848de0ec8ab6bf2c9c8aa6fe55606935cdf0605c7017051",
    "rolling_archive.py": "b21c94c2a4d7a3539b9c50d20d3e9b8ccbe528038aa47ede63e24f1d663e7703",
    "rolling_runtime.py": "70bf0682e0c5dc6bd690143cc8e938bcde5da43d7b445b25419a0ef3f9f5cd96",
    "rolling_ledger.py": "08b451adb8b355b4e4388822367543078226bf6f93d96c4c918522b51c2b0c9e",
}
LOCKS = (
    Path("/run/lock/cripta-install-verified-release.lock"),
    COMPONENT.parent / "deploy.lock",
    COMPONENT / "rolling-642/lock",
)
PGDATA = Path("/var/lib/postgresql/16/main")
BACKUPS = Path("/data/cripta/backups/system")
LATEST = Path("/var/lib/cripta/backup/latest.json")
INDEX = "ix_account_state_generations_mode_ref_values_v1"
DEFINITION = (
    "CREATE INDEX " + INDEX + " ON runtime.account_state_generations USING gin "
    "(runtime.position_mode_ref_values_v1(position_mode_refs))"
)
MIB, GIB = 1024**2, 1024**3
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C", "PGCONNECT_TIMEOUT": "5"}
PSQL = (
    "/usr/sbin/runuser", "-u", "postgres", "--", "/usr/bin/psql",
    "-X", "-w", "-h", "/var/run/postgresql", "-p", "5432", "-U", "postgres",
    "-d", "cripta", "-v", "ON_ERROR_STOP=1", "-qAt",
)

PROBE = b"""
WITH objects AS (
    SELECT to_regclass('runtime.account_state_generations') AS target,
           to_regprocedure('runtime.position_mode_ref_values_v1(jsonb)') AS fn,
           to_regclass('runtime.ix_account_state_generations_mode_ref_values_v1') AS idx
)
SELECT json_build_object(
    'role',current_user,'session',session_user,'db',current_database(),
    'local',inet_server_addr() IS NULL,'recovery',pg_is_in_recovery(),
    'version',current_setting('server_version_num')::int,
    'pgdata',current_setting('data_directory'),'port',current_setting('port')::int,
    'owner',pg_get_userbyid(c.relowner),'kind',c.relkind,
    'superuser', (SELECT rolsuper FROM pg_roles WHERE rolname=current_user),
    'rows',greatest(c.reltuples::bigint,
        coalesce((SELECT n_live_tup FROM pg_stat_user_tables WHERE relid=c.oid),0)),
    'heap_bytes',pg_relation_size(c.oid),
    'max_wal_bytes',pg_size_bytes(current_setting('max_wal_size')),
    'replication_slots',(SELECT count(*) FROM pg_replication_slots),
    'archive_mode',current_setting('archive_mode'),
    'long_xacts',(SELECT count(*) FROM pg_stat_activity
        WHERE pid<>pg_backend_pid() AND xact_start<clock_timestamp()-interval '30 seconds'),
    'index_builds',(SELECT count(*) FROM pg_stat_progress_create_index),
    'gate',(SELECT enabled FROM control.execution_gates WHERE mode='mainnet'),
    'permissions',(SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled=true),
    'arms',(SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'),
    'account_arms',(SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'),
    'grants',ARRAY[has_table_privilege('cripta',c.oid,'SELECT'),
        has_table_privilege('cripta',c.oid,'INSERT'),
        has_table_privilege('cripta',c.oid,'UPDATE'),
        has_table_privilege('cripta',c.oid,'DELETE')],
    'schema_ok', EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid=o.target
          AND attname='position_mode_refs' AND NOT attisdropped
          AND atttypid='jsonb'::regtype AND attnotnull
    ) AND EXISTS (
        SELECT 1 FROM pg_constraint WHERE conrelid=o.target
          AND contype='c' AND convalidated
          AND pg_get_constraintdef(oid)=
              'CHECK ((jsonb_typeof(position_mode_refs) = ''object''::text))'
    ),
    'fn_oid',o.fn::oid,'idx_oid',o.idx::oid,
    'function_exact', EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
         WHERE p.oid=o.fn AND pg_get_userbyid(p.proowner)='postgres'
           AND p.prokind='f' AND l.lanname='sql'
           AND p.prorettype='text[]'::regtype AND NOT p.proretset
           AND p.proargnames=ARRAY['refs']::text[]
           AND p.provolatile='i' AND p.proparallel='s' AND p.proisstrict
           AND NOT p.prosecdef AND NOT p.proleakproof
           AND p.proconfig=ARRAY['search_path=pg_catalog']::text[]
           AND p.proacl IS NULL
           AND p.prosrc=$body$SELECT ARRAY(SELECT v.value FROM pg_catalog.jsonb_each_text(refs) AS v WHERE v.value IS NOT NULL ORDER BY v.key COLLATE "C")$body$
    ),
    'index_exact', EXISTS (
        SELECT 1 FROM pg_index i JOIN pg_class k ON k.oid=i.indexrelid
         WHERE i.indexrelid=o.idx AND i.indrelid=o.target AND NOT i.indisunique
           AND pg_get_userbyid(k.relowner)='postgres'
           AND pg_get_indexdef(i.indexrelid)=$definition$CREATE INDEX ix_account_state_generations_mode_ref_values_v1 ON runtime.account_state_generations USING gin (runtime.position_mode_ref_values_v1(position_mode_refs))$definition$
    ),
    'index_valid', coalesce((SELECT indisvalid AND indisready AND indislive
        FROM pg_index WHERE indexrelid=o.idx),false),
    'index_bytes', CASE WHEN o.idx IS NOT NULL THEN pg_relation_size(o.idx) ELSE 0 END
)
FROM pg_class c CROSS JOIN objects o WHERE c.oid=o.target;
"""


class Blocked(RuntimeError):
    pass


def require(ok: bool, code: str) -> None:
    if not ok:
        raise Blocked(code)


def parse_mode(args: list[str]) -> str:
    require(args in (["--check"], ["--apply"], ["--rollback"]), "EXACT_MODE_REQUIRED")
    return args[0]


def read_bytes(path: Path, limit: int = 65536, digest: str | None = None,
               root_owned: bool = False) -> bytes:
    require(path.resolve() == path, "FIXED_PATH_SYMLINK")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit,
                "FIXED_FILE_NOT_BOUNDED")
        if root_owned:
            require(info.st_uid == 0 and info.st_mode & 0o022 == 0,
                    "ROOT_FILE_OWNER_MODE")
        data = stream.read(limit + 1)
        require(len(data) == info.st_size, "FIXED_FILE_CHANGED")
    if digest is not None:
        require(hashlib.sha256(data).hexdigest() == digest, "FIXED_BYTES_HASH_MISMATCH")
    return data


def verify_installed() -> None:
    require(sys.platform == "linux" and os.geteuid() == 0, "ROOT_OS_RAIL_REQUIRED")
    require(Path(__file__) == INSTALLED and INSTALLED.resolve() == INSTALLED,
            "INSTALLED_RAIL_PATH_REQUIRED")
    for path in (INSTALLED.parent, INSTALLED):
        info = path.lstat()
        require(info.st_uid == 0 and info.st_gid == 0 and info.st_mode & 0o022 == 0,
                "INSTALLED_RAIL_OWNER_MODE")
    require(stat.S_ISREG(INSTALLED.lstat().st_mode), "INSTALLED_RAIL_NOT_REGULAR")


def psql(data: bytes, *, readonly: bool, timeout: int) -> str:
    options = (" -c search_path=pg_catalog -c default_transaction_read_only=on -c statement_timeout=5000 "
               "-c lock_timeout=3000" if readonly else
               "-c maintenance_work_mem=64MB -c max_parallel_maintenance_workers=0")
    try:
        result = subprocess.run(
            PSQL, input=data, capture_output=True, cwd="/",
            env={**ENV, "PGOPTIONS": options}, check=False, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise Blocked("PSQL_OUTCOME_UNKNOWN_RECONCILE_NO_RETRY") from exc
    require(result.returncode == 0, "PSQL_REJECTED_RECONCILE_INDEX_STATE")
    return result.stdout.decode("utf-8").strip()


def probe() -> dict:
    return json.loads(psql(PROBE, readonly=True, timeout=12))


def free_bytes() -> int:
    require(PGDATA.resolve() == PGDATA
            and os.stat(PGDATA).st_dev == os.stat(PGDATA / "pg_wal").st_dev,
            "PGDATA_WAL_MOUNT_UNVERIFIED")
    vfs = os.statvfs(PGDATA)
    return vfs.f_bavail * vfs.f_frsize


def backup() -> dict:
    latest = json.loads(read_bytes(LATEST, root_owned=True))
    stamp = latest.get("created_at_utc", "")
    require(latest.get("state") == "verified"
            and re.fullmatch(r"20\d{6}T\d{6}Z", stamp) is not None,
            "BACKUP_MARKER_UNVERIFIED")
    created = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    require(0 <= (datetime.now(UTC) - created).total_seconds() <= 7200,
            "FRESH_BACKUP_REQUIRED")
    directory = BACKUPS / stamp
    require(latest.get("path") == str(directory) and directory.resolve() == directory,
            "BACKUP_PATH_UNVERIFIED")
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
            and info.st_mode & 0o077 == 0, "BACKUP_DIRECTORY_UNPROTECTED")
    checksums = read_bytes(directory / "SHA256SUMS", root_owned=True).decode("ascii")
    match = re.findall(r"(?m)^([0-9a-f]{64}) [ *]cripta\.pgdump$", checksums)
    require(len(match) == 1, "BACKUP_DUMP_CHECKSUM_MISSING")
    dump = directory / "cripta.pgdump"
    require(dump.resolve() == dump, "BACKUP_DUMP_PATH_UNVERIFIED")
    fd = os.open(dump, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and info.st_mode & 0o077 == 0 and info.st_size > 0,
                "BACKUP_DUMP_UNPROTECTED")
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    require(actual == match[0], "BACKUP_DUMP_HASH_MISMATCH")
    toc = subprocess.run(
        ["/usr/bin/pg_restore", "--list", str(dump)], env=ENV, cwd="/",
        capture_output=True, text=True, check=False, timeout=20,
    )
    require(toc.returncode == 0 and "TABLE runtime account_state_generations " in toc.stdout
            and "TABLE DATA runtime account_state_generations " in toc.stdout,
            "BACKUP_TABLE_TOC_UNVERIFIED")
    return {"stamp": stamp, "dump_bytes": info.st_size, "sha256": actual,
            "target_toc": True, "full_restore_tested": False}


def source_bytes() -> tuple[bytes, bytes]:
    return read_bytes(UP, digest=UP_HASH), read_bytes(DOWN, digest=DOWN_HASH)


def affected_restore() -> dict:
    proof = json.loads(read_bytes(RESTORE / "proof.json", digest=RESTORE_HASH,
                                 root_owned=True))
    row = proof["rows"]["runtime.account_state_generations"]
    require(proof.get("status") == "SCOPED_ROLLING_RESTORE_PASS"
            and proof.get("restart") == "PASS"
            and proof.get("archive_sha256") == ARCHIVE_HASH
            and row == {
                "rows": 1037685,
                "sum256": "83e8df10c366e6e76100c377aa25959133ba01b2bb25e18ba96b5950fd609b39",
                "sum_square256": "20874f9bd7b82d0932366136ea9b995aa76c4c2918b5cc377b720f8225de0601",
            }, "AFFECTED_RESTORE_UNVERIFIED")
    archive = RESTORE / "rolling.dump"
    require(RESTORE.resolve() == RESTORE and archive.resolve() == archive,
            "RESTORE_PATH_UNVERIFIED")
    st = RESTORE.lstat()
    require(st.st_uid == 0 and stat.S_ISDIR(st.st_mode) and st.st_mode & 0o077 == 0,
            "RESTORE_DIRECTORY_UNPROTECTED")
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_mode & 0o077 == 0,
                "RESTORE_ARCHIVE_UNPROTECTED")
        require(hashlib.file_digest(f, "sha256").hexdigest() == ARCHIVE_HASH,
                "RESTORE_ARCHIVE_HASH_MISMATCH")
    return {"rows": row["rows"], "proof": RESTORE_HASH, "archive": ARCHIVE_HASH}


def validate(proof: dict, *, allow_interrupted: bool = False) -> str:
    require(all(proof.get(k) == v for k, v in {
        "role": "postgres", "session": "postgres", "db": "cripta",
        "local": True, "recovery": False, "pgdata": str(PGDATA), "port": 5432,
        "superuser": True, "owner": "postgres", "kind": "r", "schema_ok": True,
        "gate": 0, "permissions": 0, "arms": 0, "account_arms": 0,
        "grants": [True, True, True, False],
    }.items()) and 160000 <= proof.get("version", 0) < 170000,
            "DB_ACTOR_SCHEMA_OR_FINANCIAL_STATE_UNVERIFIED")
    fn, idx = proof["fn_oid"], proof["idx_oid"]
    if fn is None and idx is None:
        return "ABSENT"
    require(fn is not None and proof["function_exact"] is True
            and (idx is None or proof["index_exact"] is True),
            "MODE_REFERENCE_OBJECT_DRIFT")
    if idx is not None and proof["index_valid"] is True:
        return "EXACT"
    require(allow_interrupted, "MODE_REFERENCE_INTERRUPTED_RECONCILE")
    return "INTERRUPTED"


def budget(proof: dict, available: int) -> dict:
    require(type(proof.get("rows")) is int and proof["rows"] > 0
            and type(proof.get("max_wal_bytes")) is int and proof["max_wal_bytes"] > 0,
            "INDEX_BUDGET_STATS_UNAVAILABLE")
    idx = max(225501184, proof["rows"] * 256)
    need = 5 * idx + max(GIB, proof["max_wal_bytes"]) + GIB
    require(proof.get("replication_slots") == 0 and proof.get("archive_mode") == "off"
            and proof.get("long_xacts") == 0 and proof.get("index_builds") == 0,
            "CONCURRENT_BUILD_OR_WAL_RETENTION_RISK")
    require(available >= need, "INDEX_DISK_WAL_BUDGET_INSUFFICIENT")
    return {"available": available, "index_estimate": idx, "required": need}


def unit_state(unit: str) -> dict:
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", unit, "-p", "ActiveState", "-p", "MainPID",
         "-p", "ControlPID", "-p", "Job"], env=ENV, capture_output=True,
        text=True, check=True, timeout=8)
    return dict(line.split("=", 1) for line in result.stdout.splitlines())


def quiet_unit(unit: str) -> None:
    state = unit_state(unit)
    require(state.get("ActiveState") in ("inactive", "failed")
            and state.get("MainPID") == state.get("ControlPID") == "0"
            and state.get("Job") == "", "UNIT_NOT_QUIESCENT")


def consumer() -> None:
    require((COMPONENT / "current").resolve() == PACKAGE, "MODE_CONSUMER_IDENTITY")
    for name, digest in PACKAGE_HASHES.items():
        read_bytes(PACKAGE / name, digest=digest, root_owned=True)
    require(not os.path.lexists(COMPONENT / "deployment.pending")
            and not os.path.lexists(COMPONENT / "rolling-642/active"),
            "RETENTION_RECONCILIATION_REQUIRED")


def quiet_consumer() -> None:
    consumer()
    quiet_unit("cripta-release-controller.service")
    quiet_unit("cripta-state-retention.service")
    # Timers do not have MainPID/ControlPID. The service is checked separately.
    require(unit_state("cripta-state-retention.timer").get("ActiveState") == "inactive",
            "RETENTION_TIMER_NOT_QUIESCENT")
    units = subprocess.run(
        ["/usr/bin/systemctl", "list-units", "cripta-state-retention-actor-*.service",
         "--type=service", "--all", "--no-legend", "--plain", "--no-pager"],
        env=ENV, capture_output=True, text=True, timeout=8, check=True).stdout
    for line in units.splitlines():
        fields = line.split()
        if fields and fields[0].startswith("cripta-state-retention-actor-"):
            quiet_unit(fields[0])
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            args = (proc / "cmdline").read_bytes().split(b"\0")
        except FileNotFoundError:
            continue
        require(not any(x in args for x in (
            b"--rolling-worker", b"--approved-worker", b"--approved-admission")),
            "RETENTION_EXISTING_WORKER")


@contextmanager
def release_lock():
    import fcntl

    descriptors = []
    try:
        for path in LOCKS:
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
            descriptors.append(fd)
            st = os.fstat(fd)
            require(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
                    and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600,
                    "RELEASE_LOCK_UNTRUSTED")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Blocked("RELEASE_LOCK_BUSY") from exc
        quiet_consumer()
        yield
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def execute(mode: str, up: bytes, down: bytes) -> dict:
    # The exact approved signed/writer admission binding has not yet been
    # attested. Keep both mutation modes fail-closed in this source draft;
    # never install/register this transitional check-only candidate as apply rail.
    require(mode == "--check", "PRODUCTION_MUTATION_ADMISSION_NOT_BOUND")
    consumer()
    before = probe()
    state = validate(before, allow_interrupted=True)
    if state != "ABSENT":
        return {"state": state, "db": before, "runtime_behavior_verified": False,
                "mutation_admitted": False}
    headroom = budget(before, free_bytes())
    checkpoint = backup()
    restore = affected_restore()
    after = probe()
    require(validate(after) == "ABSENT", "MODE_REFERENCE_STATE_CHANGED")
    headroom = budget(after, free_bytes())
    return {"state": "CHECK_ONLY", "db": after, "budget": headroom,
            "backup": checkpoint, "affected_restore": restore,
            "candidate": CANDIDATE, "runtime_behavior_verified": False,
            "mutation_admitted": False}


def main() -> int:
    try:
        mode = parse_mode(sys.argv[1:])
        verify_installed()
        up, down = source_bytes()
        report = execute(mode, up, down)
        print(json.dumps(report, sort_keys=True))
        return 0
    except (Blocked, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        code = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        print(json.dumps({"state": "BLOCKED_OR_UNKNOWN", "reason": code,
                          "runtime_behavior_verified": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

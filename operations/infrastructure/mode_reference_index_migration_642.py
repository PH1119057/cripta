#!/usr/bin/env python3
"""#642 transitional fixed Mode GIN migration adapter; no arbitrary SQL.

Source and test preparation only until the exact approved management rail,
signed/writer admission and rollback obligations are verified.
The DB actor is Unix/DB postgres; root owns only OS locks and protected reads.
No service lifecycle, grants, trading, Exchange or financial mutation.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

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
PACKAGE = COMPONENT / "releases/c48c0ffffd3f86f31c6d90d5351ca3641274a383"
PACKAGE_MANIFEST = "30eec72fd5a173d7d4511f4c4ac63d711f08e623b5510de2d422ba99a7149742"
SEALED_PACKAGE = "_cripta_sealed_retention"
PACKAGE_HASHES = {
    "state_retention.py": "02214d42d6fdf728165a55435fcbb03c36b69d3c8c9c7d4b32c69a65cff99f9f",
    "rolling_archive.py": "b21c94c2a4d7a3539b9c50d20d3e9b8ccbe528038aa47ede63e24f1d663e7703",
    "rolling_runtime.py": "8a7ea9b5812ddff951284e691ceca09fb96be7dc7ff3312708e0db9a42b5cf0c",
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
    'queued',(SELECT count(*) FROM runtime.trade_commands WHERE state='queued'),
    'running',(SELECT count(*) FROM runtime.trade_commands WHERE state='running'),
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


def actor_admission() -> None:
    """Prove UID transition inside this exact migration process."""
    need_caps = (1 << 6) | (1 << 7)
    status = dict(line.split(":", 1) for line in
                  Path("/proc/self/status").read_text().splitlines() if ":" in line)
    require(os.geteuid() == 0 and all(
        int(status.get(key, "0"), 16) & need_caps == need_caps
        for key in ("CapEff", "CapPrm", "CapBnd")), "MODE_MIGRATION_ACTOR_CAPABILITY")
    result = subprocess.run(
        ["/usr/sbin/runuser", "-u", "postgres", "--", "/usr/bin/id", "-u"],
        env=ENV, capture_output=True, check=False, timeout=5)
    require(result.returncode == 0 and result.stdout.strip() == b"106",
            "MODE_MIGRATION_ACTOR_UID")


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
            and proof.get("production_write") is False
            and "runtime.account_state_generations" in proof.get("scope", [])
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
        "queued": 0, "running": 0,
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
    """Attest the full fixed installed package before any import."""
    require((COMPONENT / "current").resolve() == PACKAGE and PACKAGE.resolve() == PACKAGE,
            "MODE_CONSUMER_IDENTITY")
    for parent in (PACKAGE, *PACKAGE.parents):
        st = parent.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid == st.st_gid == 0
                and not st.st_mode & 0o022, "MODE_CONSUMER_DIRECTORY")
    journal = json.loads(read_bytes(COMPONENT / "journal.json", limit=MIB,
                                   root_owned=True))
    manifest = journal["manifest"]
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=True).encode("ascii")
    require(journal["phase"] == "COMMITTED" and journal["installed"] == PACKAGE.name
            and manifest["commit"] == PACKAGE.name
            and hashlib.sha256(raw).hexdigest() == PACKAGE_MANIFEST,
            "MODE_CONSUMER_MANIFEST")
    require(set(manifest["files"]) == {p.name for p in PACKAGE.iterdir()},
            "MODE_CONSUMER_FILE_SET")
    for name, entry in manifest["files"].items():
        require(re.fullmatch(r"[A-Za-z0-9_.-]+", name) is not None
                and name not in (".", "..") and entry["uid"] == entry["gid"] == 0
                and entry["mode"] == 0o444, "MODE_CONSUMER_MANIFEST_ENTRY")
        f = PACKAGE / name
        st = f.lstat()
        require(st.st_uid == st.st_gid == 0 and st.st_nlink == 1
                and stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o444,
                "MODE_CONSUMER_FILE_MODE")
        read_bytes(f, limit=MIB, digest=entry["sha256"], root_owned=True)
    for name, digest in PACKAGE_HASHES.items():
        require(manifest["files"][name]["sha256"] == digest, "MODE_CONSUMER_CONTRACT")


def reconcile_consumer() -> None:
    consumer()
    require(not os.path.lexists(COMPONENT / "deployment.pending")
            and not os.path.lexists(COMPONENT / "rolling-642/active"),
            "RETENTION_RECONCILIATION_REQUIRED")


def sealed_admission():
    consumer()
    module = sys.modules.get(SEALED_PACKAGE)
    if module is None:
        module = ModuleType(SEALED_PACKAGE)
        module.__path__ = [str(PACKAGE)]
        sys.modules[SEALED_PACKAGE] = module
    require(module.__path__ == [str(PACKAGE)], "MODE_CONSUMER_IMPORT_PATH")
    return importlib.import_module(SEALED_PACKAGE + ".canary_admission")


def quiet_consumer() -> None:
    reconcile_consumer()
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


# Fixed internal read-only child. No caller-controlled SQL or additional
# externally registered command mode.
READER_CODE = r"""
import datetime,json,os,pwd,sys,types,psycopg
from pathlib import Path
assert os.geteuid()==pwd.getpwnam('cripta').pw_uid!=0
p=Path('/usr/local/libexec/cripta-maintenance/rolling_state_retention/releases/c48c0ffffd3f86f31c6d90d5351ca3641274a383')
pkg='_cripta_sealed_retention'
m=types.ModuleType(pkg);m.__path__=[str(p)];sys.modules[pkg]=m
from _cripta_sealed_retention import db_evidence as db
with psycopg.connect('host=/var/run/postgresql port=5432 dbname=cripta user=cripta connect_timeout=5',options='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000',autocommit=True) as c:
 with c.transaction():
  c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
  assert c.execute("select current_user,session_user,current_database(),current_setting('transaction_read_only'),pg_is_in_recovery()").fetchone()==('cripta','cripta','cripta','on',False)
  routes=db.routes(c,datetime.datetime.now(datetime.UTC))
  financial=db.financial(c)
  generations={}
  for label,(account,connector,_) in routes.items():
   row=c.execute("select generation_id,state,completed_at,positions_count,active_orders_count,extract(epoch from clock_timestamp()-completed_at)::float8 from runtime.account_state_generations where trading_account_id=%s and account_connector_id=%s and identity_status='PROVEN' and state in ('COMPLETE','FAILED') order by started_at desc,generation_id desc limit 1",(account,connector)).fetchone()
   assert row is not None and row[2] is not None
   generations[label]={'id':row[0],'state':row[1],'completed_at':row[2].isoformat(),'positions':row[3],'orders':row[4],'age':row[5]}
  print(json.dumps({'identities':db.identity_digests(routes),'financial':financial,'generations':generations},sort_keys=True))
"""
WRITER_UNITS = (
    "cripta-private-runtime.service",
    "cripta-private-runtime@ta-853ac5fcd58185697396d33cd57459fa.service",
    "cripta-safety-observer.service",
    "cripta-universal-exit-consumer.service",
)


def writers() -> dict:
    consumer()
    result = subprocess.run(
        ["/usr/sbin/runuser", "-u", "cripta", "--", "/usr/bin/python3",
         "-I", "-B", "-c", READER_CODE], env=ENV, capture_output=True,
        check=True, timeout=20)
    require(0 < len(result.stdout) <= 16384, "MODE_WRITER_READ_SIZE")
    value = json.loads(result.stdout)
    require(set(value["identities"]) == set(value["generations"]) == {"MAIN", "SUB"}
            and len(set(value["identities"].values())) == 2
            and all(re.fullmatch(r"[0-9a-f]{64}", v) for v in value["identities"].values()),
            "MODE_WRITER_ROUTE_DRIFT")
    require(set(value["financial"]) == {"mainnet", "permissions", "arms",
                                       "account_arms", "queued", "running"}
            and all(type(v) is int and v == 0 for v in value["financial"].values()),
            "MODE_WRITER_FINANCIAL_DRIFT")
    for g in value["generations"].values():
        # Bounded diagnostic observation, not a runtime freshness policy change.
        require(g["state"] == "COMPLETE" and g["positions"] == g["orders"] == 0
                and re.fullmatch(r"acctgen-[0-9a-f]{32}", g["id"]) is not None
                and type(g["age"]) in (float, int) and 0 <= g["age"] <= 60,
                "MODE_WRITER_GENERATION_UNVERIFIED")
    units = {}
    for unit in WRITER_UNITS:
        out = subprocess.run(
            ["/usr/bin/systemctl", "show", unit, "-p", "ActiveState", "-p", "SubState",
             "-p", "MainPID", "-p", "NRestarts", "-p", "WorkingDirectory",
             "-p", "ExecMainStartTimestampMonotonic"],
            env=ENV, capture_output=True, text=True, check=True, timeout=5).stdout
        st = dict(line.split("=", 1) for line in out.splitlines())
        pid = int(st["MainPID"])
        root = Path(st["WorkingDirectory"])
        require(st["ActiveState"] == "active" and st["SubState"] == "running"
                and pid > 0 and root.is_relative_to("/srv/cripta/components")
                and root.resolve() == root
                and Path("/proc", str(pid), "cwd").resolve(strict=True) == root,
                "MODE_PROTECTED_SERVICE_NOT_RUNNING")
        units[unit] = st
    value["units"] = units
    return value


def continuity(before: dict, after: dict, *, advanced: bool) -> None:
    require(before["identities"] == after["identities"]
            and before["units"] == after["units"], "MODE_PROTECTED_IDENTITY_CHANGED")
    if advanced:
        for label, generation in before["generations"].items():
            current = after["generations"][label]
            require(current["id"] != generation["id"]
                    and datetime.fromisoformat(current["completed_at"])
                    > datetime.fromisoformat(generation["completed_at"]),
                    "MODE_WRITER_ADVANCE_NOT_VERIFIED")


def signed_admission(before: dict):
    ad = sealed_admission()
    ad.attest_signed_client()
    signed = ad.signed_read(before["identities"])
    after = writers()
    continuity(before, after, advanced=False)
    ad.validate_signed(signed, datetime.now(UTC), after["identities"])
    return ad, signed, after


def mutation_sql(data: bytes, *, timeout: int) -> None:
    """One fixed DDL invocation, bounded by disk, time and local gate readback.

    On interruption the database may still be unwinding. Never infer that
    the SQL rolled back, and never retry automatically.
    """
    actor_admission()
    opts = "-c maintenance_work_mem=64MB -c max_parallel_maintenance_workers=0"
    proc = subprocess.Popen(
        PSQL, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd="/", env={**ENV, "PGOPTIONS": opts}, start_new_session=True)
    deadline = time.monotonic() + timeout
    monitor_at = time.monotonic()
    pending: bytes | None = data
    try:
        while True:
            try:
                proc.communicate(input=pending, timeout=1)
                break
            except subprocess.TimeoutExpired:
                pending = None
            require(time.monotonic() < deadline and free_bytes() >= GIB,
                    "MODE_BUILD_DISK_OR_DEADLINE")
            if time.monotonic() >= monitor_at:
                validate(probe(), allow_interrupted=True)
                monitor_at = time.monotonic() + 15
        require(proc.returncode == 0, "MODE_SQL_REJECTED")
    except BaseException as exc:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
            except ProcessLookupError:
                pass
        raise Blocked("MODE_MUTATION_OUTCOME_UNKNOWN_RECONCILE_NO_RETRY") from exc


def wait_writers(before: dict) -> dict:
    deadline = time.monotonic() + 60
    while True:
        after = writers()
        continuity(before, after, advanced=False)
        try:
            continuity(before, after, advanced=True)
            return after
        except Blocked as exc:
            if str(exc) != "MODE_WRITER_ADVANCE_NOT_VERIFIED" or time.monotonic() >= deadline:
                raise
        time.sleep(2)


def execute(mode: str, up: bytes, down: bytes) -> dict:
    consumer()
    before = probe()
    state = validate(before, allow_interrupted=mode != "--apply")
    if mode == "--check" and state != "ABSENT":
        return {"state": state, "db": before, "runtime_behavior_verified": False,
                "mutation_admitted": False}
    if mode == "--apply":
        require(state == "ABSENT", "MODE_ALREADY_APPLIED_CHECK_ONLY")
    if mode == "--rollback" and state == "ABSENT":
        return {"state": "ROLLBACK_OBJECTS_ABSENT", "db": before,
                "runtime_behavior_verified": False}
    if mode != "--check":
        quiet_consumer()
        require(before["index_builds"] == before["long_xacts"] == 0,
                "MODE_CONCURRENT_TRANSACTION_OR_BUILD")
    if mode != "--rollback":
        headroom = budget(before, free_bytes())
        checkpoint = backup()
        restore = affected_restore()
    else:
        # The installed consumer supports the exact absent-object fallback.
        # It must be quiescent, with no active attempt or reader of the index,
        # until the rollback's absent-object postcondition has been proven.
        headroom = checkpoint = restore = None
    initial = writers()
    ad, signed, baseline = signed_admission(initial)
    after = probe()
    require(validate(after, allow_interrupted=mode == "--rollback") == state,
            "MODE_REFERENCE_STATE_CHANGED")
    require(after["fn_oid"] == before["fn_oid"] and after["idx_oid"] == before["idx_oid"],
            "MODE_REFERENCE_IDENTITY_CHANGED")
    if mode != "--rollback":
        headroom = budget(after, free_bytes())
    else:
        require(after["index_builds"] == after["long_xacts"] == 0,
                "MODE_CONCURRENT_TRANSACTION_OR_BUILD")
    if mode != "--check":
        quiet_consumer()
    ad.validate_signed(signed, datetime.now(UTC), baseline["identities"])
    report = {"db": after, "budget": headroom, "backup": checkpoint,
              "affected_restore": restore, "candidate": CANDIDATE,
              "signed_observed_at": signed["observed_at"],
              "runtime_behavior_verified": False}
    if mode == "--check":
        return {**report, "state": "CHECK_ONLY", "mutation_admitted": False}
    mutation_sql(up if mode == "--apply" else down,
                 timeout=1200 if mode == "--apply" else 380)
    # SQL may already be committed. Post-proof failure is distinct from
    # SQL failure, and must never lead to automatic retry or rollback.
    try:
        final = probe()
        expected = "EXACT" if mode == "--apply" else "ABSENT"
        require(validate(final) == expected, "MODE_POSTCONDITION_UNVERIFIED")
        quiet_consumer()
        latest = wait_writers(baseline)
        _, signed_after, latest = signed_admission(latest)
        continuity(baseline, latest, advanced=True)
        return {**report, "db": final,
                "state": "INDEX_VALID_READY_LIVE" if mode == "--apply"
                else "ROLLBACK_OBJECTS_ABSENT",
                "writer_progress_verified": True,
                "signed_after_observed_at": signed_after["observed_at"]}
    except Exception as exc:
        raise Blocked("MODE_SQL_COMPLETED_POSTPROOF_FAILED_RECONCILE") from exc


def main() -> int:
    try:
        mode = parse_mode(sys.argv[1:])
        verify_installed()
        actor_admission()
        up, down = source_bytes()
        if mode == "--check":
            report = execute(mode, up, down)
        else:
            with release_lock():
                report = execute(mode, up, down)
        print(json.dumps(report, sort_keys=True))
        return 0
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        code = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        print(json.dumps({"state": "BLOCKED_OR_UNKNOWN", "reason": code,
                          "runtime_behavior_verified": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

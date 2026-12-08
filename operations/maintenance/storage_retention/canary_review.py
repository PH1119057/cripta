"""Executable, read-only review of the two exact #642 state canary pages.

Root owns the archive and the historical release audit; the existing cripta
actor owns PostgreSQL SELECT/COPY. No root DB connection, receipt issuance,
DELETE, scheduler or new permission. The reviewed cutoff is not a rolling TTL.
"""
from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path('/usr/local/libexec/cripta-maintenance/storage_retention')
ARCHIVE = Path('/data/cripta/script_archive/state_retention_restore_642_20261207')
ARCHIVE_SHA = '8dd4ee4f8f910eb79a9aa508c4db4ac07de5c9f18c56e73b5e1b09766eb52816'
PROOF_SHA = 'c447cbd93de983fddfeaeec60e57a7e45528c435ddfdfb98c1d9ff162b33106e'
AUDIT = Path('/var/lib/cripta/release-controller/'
             'observer-component-c334e0f31725d2397b951d89f71d39e42bd64fd3cf05f0140c06ad8df5dae56d.jsonl')
AUDIT_SHA = 'e5a8bcac080514edd9c263d6f83417b7e111e616552bcf3df002e4acbbdc2476'
LEGACY_ID = 'POS-04a73a8fd855d8eb132aa9437eda7590'
LEGACY_SHA = '633dd068a99800c96d441d63b42d00d6269ed8d8d1ad1046c4f46103db64018f'
CUTOFF = datetime.fromisoformat('2026-12-06T11:16:15.378594+00:00')
PAGES = {
    'generation': ('9955daae03323f39da386afa533c5416424b4b2597c95347b045f38dc0cb8d4a', 7),
    'capacity': ('18237dca776748bc300a77591c54a544631ae54e922840e29a1a16a731151c2a', 8),
}
MAX_WIRE = 48 * 1024 * 1024
PACKAGE = '_cripta_sealed_retention'


def need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError(reason)


def protected_directory(path: Path) -> None:
    need(path.is_absolute() and path.resolve() == path, 'CANARY_DIRECTORY_PATH')
    for parent in (path, *path.parents):
        st = parent.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == st.st_gid == 0
             and not st.st_mode & 0o022, 'CANARY_DIRECTORY_OWNER')


def sealed_file(path: Path, max_bytes: int, *, mode: int | None = None,
                dir_fd: int | None = None) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with os.fdopen(fd, 'rb') as src:
        st = os.fstat(src.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
             and not st.st_mode & 0o022 and st.st_size <= max_bytes
             and (mode is None or stat.S_IMODE(st.st_mode) == mode), 'CANARY_FILE_OWNER')
        raw = src.read(max_bytes + 1)
        need(len(raw) == st.st_size <= max_bytes, 'CANARY_FILE_SIZE')
    return raw


def read_audit() -> bytes:
    """Pin actual root-only audit below the cripta-owned /var/lib/cripta.

    No pathname lookup follows a symlink. The non-root ancestor can rename
    a subtree, but cannot substitute a different audit matching the pinned
    SHA256. Do not change the existing directory owners to read evidence.
    """
    import pwd

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for index, part in enumerate(AUDIT.parent.parts[1:], start=1):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            st = os.fstat(fd)
            parent = Path(*AUDIT.parent.parts[:index+1])
            expected_uid = (pwd.getpwnam('cripta').pw_uid
                            if parent == Path('/var/lib/cripta') else 0)
            need(st.st_uid == expected_uid and not st.st_mode & 0o022,
                 'CANARY_AUDIT_PARENT')
        need(stat.S_IMODE(os.fstat(fd).st_mode) == 0o700, 'CANARY_AUDIT_DIRECTORY')
        raw = sealed_file(Path(AUDIT.name), 8*1024**2, dir_fd=fd)
        need(hashlib.sha256(raw).hexdigest() == AUDIT_SHA, 'CANARY_AUDIT_HASH')
        return raw
    finally:
        os.close(fd)


def payload(root: Path = ROOT) -> Path:
    need(sys.flags.isolated and sys.dont_write_bytecode, 'CANARY_ISOLATION')
    path = Path(__file__).resolve().parent
    need(path.parent == root / 'releases'
         and re.fullmatch(r'[0-9a-f]{40}', path.name) is not None,
         'CANARY_INSTALLED_PATH')
    protected_directory(path)
    need(stat.S_IMODE(path.stat().st_mode) == 0o555, 'CANARY_RELEASE_MODE')
    need(os.readlink(root / 'current') == 'releases/' + path.name
         and not os.path.lexists(root / 'deployment.pending'), 'CANARY_CURRENT_RELEASE')
    return path


def load_modules(path: Path):
    """Load the actual flat sealed release as a private package, not source checkout."""
    need(PACKAGE not in sys.modules, 'CANARY_DUPLICATE_PACKAGE')
    module = ModuleType(PACKAGE)
    module.__path__ = [str(path)]
    sys.modules[PACKAGE] = module
    return tuple(importlib.import_module(PACKAGE + '.' + name) for name in (
        'state_retention', 'db_evidence', 'historical_fence', 'attempt_plan',
        'archive_evidence', 'gate_receipt',
    ))


def read_database(connection: Any, modules: tuple, family: str, audit: bytes) -> dict[str, Any]:
    state, db, historical, plan_module, _, gate = modules
    need(family in PAGES, 'CANARY_FAMILY')
    with connection.transaction():
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        connection.execute("SET LOCAL statement_timeout='12000ms'")
        connection.execute("SET LOCAL lock_timeout='500ms'")
        connection.execute("SET LOCAL jit=off")
        row = connection.execute(
            "SELECT current_user,session_user,current_database(),"
            "current_setting('server_version_num')::int,current_setting('transaction_read_only'),"
            "pg_is_in_recovery()"
        ).fetchone()
        need(row[:3] == ('cripta', 'cripta', 'cripta') and 160000 <= row[3] < 170000
             and row[4:] == ('on', False), 'CANARY_DATABASE_ACTOR')
        batch, page = state.make_batch(connection, family, cutoff=CUTOFF, before=CUTOFF, limit=10)
        expected, count = PAGES[family]
        need(batch.page_sha256 == expected and len(batch.candidate_ids) == count,
             'CANARY_PAGE_DRIFT')
        state.schema_guard(connection, family)
        table = state.SPECS[family].table
        ids = tuple(str(row[0]) for row in page)
        columns, all_rows = db.copy_rows(connection, table, ids)
        _, selected = db.copy_rows(connection, table, batch.candidate_ids)
        plan = plan_module.prepare(table, columns, all_rows, batch.candidate_ids)
        now = datetime.now(CUTOFF.tzinfo)
        routes = db.routes(connection, now)
        fence = historical.from_audit(audit, AUDIT_SHA, routes)
        evidence = db.check(connection, table=table, rows=page, fence=fence,
                            legacy_id=LEGACY_ID, legacy_sha=LEGACY_SHA, now=now,
                            delete_ids=plan.delete_ids)
        need(evidence.account_identities == db.identity_digests(routes), 'CANARY_ROUTE_DRIFT')
        return {'family': family, 'table': table, 'page_sha256': expected,
                'batch_sha256': gate.batch_digest(table, batch), 'plan': asdict(plan),
                'plan_sha256': plan.sha256, 'db_evidence': asdict(evidence),
                'selected_rows': [base64.b64encode(r).decode('ascii') for r in selected],
                'authorized': False}


def database_child(path: Path, family: str) -> int:
    import pwd

    need(os.geteuid() == pwd.getpwnam('cripta').pw_uid and os.geteuid() != 0,
         'CANARY_UNIX_ACTOR')
    modules = load_modules(path)
    import psycopg

    audit = sys.stdin.buffer.read(8*1024**2 + 1)
    need(hashlib.sha256(audit).hexdigest() == AUDIT_SHA, 'CANARY_AUDIT_HASH')
    with psycopg.connect(
        'dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5',
        autocommit=True, options='-c default_transaction_read_only=on',
    ) as connection:
        report = read_database(connection, modules, family, audit)
    wire = json.dumps(report, sort_keys=True, separators=(',', ':')).encode('ascii')
    need(len(wire) <= MAX_WIRE, 'CANARY_WIRE_LIMIT')
    sys.stdout.buffer.write(wire)
    return 0


def archive_check(modules: tuple, report: dict[str, Any], family: str) -> dict[str, Any]:
    state, db, _, plan_module, archive, gate = modules
    table = state.SPECS[family].table
    expected, count = PAGES[family]
    need(report['authorized'] is False and report['family'] == family
         and report['table'] == table and report['page_sha256'] == expected,
         'CANARY_CHILD_SCOPE')
    # Decoder validates exact row IDs, hashes, columns and KEEP/DELETE partition.
    journal = importlib.import_module(plan_module.__package__ + '.attempt_journal')
    plan = journal.decode_plan(report['plan'])
    need(plan.table == table and plan.sha256 == report['plan_sha256']
         and len(plan.delete_ids) == count and len(plan.row_hashes) == 10,
         'CANARY_PLAN_SCOPE')
    live = [base64.b64decode(r, validate=True) for r in report.pop('selected_rows')]
    hashes = plan_module.row_hashes(table, plan.columns, live)
    need(hashes == {k: v for k, v in plan.row_hashes if k in plan.delete_ids},
         'CANARY_COPY_DRIFT')
    proof = archive.collect(ARCHIVE, table=table, columns=plan.columns, ids=plan.delete_ids,
                            live_rows=live, expected_archive_sha=ARCHIVE_SHA,
                            expected_proof_sha=PROOF_SHA)
    db.match_live(table, plan.columns, live, proof.match)
    report['archive_match'] = asdict(proof.match)
    report['archive_match_sha256'] = gate.digest(asdict(proof.match))
    report['archive_sha256'] = proof.archive_sha256
    report['restore_proof_sha256'] = proof.restore_proof_sha256
    return report


def check_installed(path: Path, *, root: Path = ROOT) -> str:
    """Verify root-owned rail state and exact bytes before importing any payload."""
    state = json.loads(sealed_file(root / 'journal.json', 1024*1024, mode=0o600))
    need(state['phase'] == 'COMMITTED' and state['installed'] == path.name,
         'CANARY_INSTALL_JOURNAL')
    manifest = state['manifest']
    need(manifest['commit'] == path.name and isinstance(manifest['files'], dict),
         'CANARY_MANIFEST_COMMIT')
    need(set(manifest['files']) == {p.name for p in path.iterdir()}, 'CANARY_FILE_SET')
    for name, entry in manifest['files'].items():
        need(re.fullmatch(r'[A-Za-z0-9_.-]+', name) is not None
             and name not in ('.', '..') and entry['uid'] == entry['gid'] == 0
             and entry['mode'] == 0o444, 'CANARY_MANIFEST_ENTRY')
        raw = sealed_file(path / name, 1024*1024, mode=0o444)
        need(hashlib.sha256(raw).hexdigest() == entry['sha256'], 'CANARY_PAYLOAD_DRIFT')
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=True).encode('ascii')).hexdigest()


def review(path: Path) -> dict[str, Any]:
    need(os.geteuid() == os.getegid() == 0, 'CANARY_ROOT_ACTOR')
    manifest_sha = check_installed(path)
    modules = load_modules(path)
    audit = read_audit()
    results = []
    for family in PAGES:
        # Fixed existing actor and read-only entrypoint. No shell, no DB write.
        proc = subprocess.run(
            ['/usr/sbin/runuser', '-u', 'cripta', '--', '/usr/bin/python3', '-I', '-B',
             str(path / 'canary_review.py'), '--db-review', family],
            input=audit, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, timeout=60, check=True,
        )
        need(0 < len(proc.stdout) <= MAX_WIRE, 'CANARY_WIRE_LIMIT')
        results.append(archive_check(modules, json.loads(proc.stdout), family))
    need(check_installed(path) == manifest_sha, 'CANARY_INSTALLED_DRIFT')
    return {'status': 'CANARY_ARCHIVE_DB_REVIEW_PASS', 'installed_sha': path.name,
            'installed_manifest_sha256': manifest_sha, 'authorized': False,
            'results': results, 'remaining': ['SIGNED_FRESH', 'CONSUMER_ATTESTATION',
                                              'EXACT_JOB_AUTHORIZATION']}


def main() -> int:
    try:
        rolling_mode = len(sys.argv) == 2 and sys.argv[1].startswith('--rolling-')
        path = payload(ROOT.parent/'rolling_state_retention' if rolling_mode else ROOT)
        if len(sys.argv) == 3 and sys.argv[1] == '--approved-admission' and sys.argv[2] in PAGES:
            load_modules(path)
            admission = importlib.import_module(PACKAGE + '.canary_admission')
            print(json.dumps(admission.run(path, sys.argv[2]), sort_keys=True))
            return 0
        if len(sys.argv) == 3 and sys.argv[1] == '--approved-worker' and sys.argv[2] in PAGES:
            load_modules(path)
            worker = importlib.import_module(PACKAGE + '.canary_worker')
            print(json.dumps(worker.execute(path, sys.argv[2]), sort_keys=True))
            return 0
        if len(sys.argv) == 3 and sys.argv[1] == '--db-review' and sys.argv[2] in PAGES:
            return database_child(path, sys.argv[2])
        if len(sys.argv) == 2 and sys.argv[1] in (
                '--rolling-tick', '--rolling-read', '--rolling-worker', '--rolling-observe',
                '--rolling-check'):
            load_modules(path)
            rolling = importlib.import_module(PACKAGE + '.rolling_runtime')
            action = sys.argv[1]
            if action == '--rolling-read':
                raw = sys.stdin.buffer.read(MAX_WIRE+1)
                need(len(raw) <= MAX_WIRE, 'ROLLING_READER_INPUT')
                result = rolling.child_read(json.loads(raw))
            elif action == '--rolling-observe':
                result = rolling.child_observe()
            elif action == '--rolling-worker':
                result = rolling.worker(path, sys.stdin.buffer.read(8*1024**2+1))
            elif action == '--rolling-check':
                result = rolling.check(path)
            else:
                result = rolling.tick(path)
            print(json.dumps(result, sort_keys=True))
            return 0
        need(sys.argv[1:] == ['--review'], 'CANARY_ARGUMENTS')
        print(json.dumps(review(path), sort_keys=True))
        return 0
    except Exception as exc:
        # Never emit raw COPY bytes, DB traceback or credentials to management output.
        message = str(exc)
        reason = message if re.fullmatch(r'[A-Z][A-Z0-9_]{1,100}', message) else type(exc).__name__
        print(json.dumps({'status': 'BLOCKED', 'authorized': False,
                          'reason': reason}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

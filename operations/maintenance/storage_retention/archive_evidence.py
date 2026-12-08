"""Read-only verifier of an independently restored exact retention archive.

Root reads the protected dump and receipt; a separate canonical DB reader
supplies bounded full-row COPY bytes. Neither actor is switched here. No SQL
is executed by pg_restore (only a fixed table's data stream is rendered).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .archive_match import KEYS, MAX_ROW_BYTES, Match, compare, need

HEX = re.compile(r'[0-9a-f]{64}\Z')
PG_RESTORE = '/usr/lib/postgresql/16/bin/pg_restore'
ARCHIVE_ROOT = Path('/data/cripta/script_archive')
IDENTITY = {'identity.venues', 'identity.trading_accounts', 'identity.account_connectors'}
STATE = set(KEYS) - {'runtime.reconciliation_runs'}
MAX_PROOF = 65536
ROLLING_SCOPE = IDENTITY | STATE | {'identity.instruments', 'runtime.reconciliation_runs'}
ROLLING_STATUS = 'SCOPED_ROLLING_RESTORE_PASS'


@dataclass(frozen=True)
class ArchiveEvidence:
    match: Match
    archive_sha256: str
    restore_proof_sha256: str


def file_identity(fd: int) -> tuple[int, ...]:
    st = os.fstat(fd)
    need(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
         and stat.S_IMODE(st.st_mode) == 0o400, 'ARCHIVE_FILE_NOT_SEALED')
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def validate_restore(proof: dict[str, Any], table: str, archive_sha: str,
                     archive_bytes: int) -> None:
    """Accept the two actual #642 restore formats, never a listing-only check."""
    need(table in KEYS and HEX.fullmatch(archive_sha) is not None, 'ARCHIVE_SCOPE')
    if proof.get('status') == ROLLING_STATUS:
        validate_rolling_restore(proof, archive_sha, archive_bytes)
        return
    scope = (IDENTITY | {'runtime.reconciliation_runs'} if table not in STATE
             else IDENTITY | STATE | {'identity.instruments'})
    expected = ('SCOPED_ARCHIVE_RESTORE_PASS' if table in STATE
                else 'SCOPED_RECONCILIATION_RESTORE_PASS')
    need(proof.get('status') == expected and proof.get('restart') == 'PASS'
         and proof.get('production_write') is False, 'RESTORE_NOT_VERIFIED')
    need(proof.get('full_cluster_restore') is False
         and proof.get('roles_and_acl_restored') is False, 'RESTORE_SCOPE_CHANGED')
    need(proof.get('archive_sha256') == archive_sha
         and type(proof.get('archive_bytes')) is int
         and proof['archive_bytes'] == archive_bytes > 0, 'RESTORE_ARCHIVE_DRIFT')
    need(isinstance(proof.get('scope'), list) and len(proof['scope']) == len(scope)
         and set(proof['scope']) == scope and set(proof['rows']) == scope,
         'RESTORE_TABLE_SET')
    need(type(proof.get('constraints')) is int and proof['constraints'] > 0,
         'RESTORE_CONSTRAINTS')
    if table in STATE:
        need(proof.get('exact_batch_archive_match_required') is True
             and type(proof.get('indexes')) is int and proof['indexes'] > 0
             and proof.get('triggers') == 1, 'RESTORE_STATE_CONTRACT')
    for row in proof['rows'].values():
        fields = ('sum256', 'sum_square256') if table in STATE else ('sha256',)
        need(type(row.get('rows')) is int and row['rows'] > 0
             and all(isinstance(row.get(k), str) and HEX.fullmatch(row[k])
                     for k in fields), 'RESTORE_ROW_HASH')


def validate_rolling_restore(proof: dict[str, Any], archive_sha: str,
                             archive_bytes: int) -> None:
    from datetime import datetime

    need(proof.get('schema_version') == 1 and proof.get('restart') == 'PASS'
         and proof.get('production_write') is False
         and proof.get('full_cluster_restore') is False
         and proof.get('roles_and_acl_restored') is False
         and proof.get('exact_batch_archive_match_required') is True,
         'ROLLING_RESTORE_STATUS')
    need(proof.get('archive_sha256') == archive_sha
         and type(proof.get('archive_bytes')) is int
         and proof['archive_bytes'] == archive_bytes > 0, 'ROLLING_RESTORE_ARCHIVE')
    need(set(proof.get('scope', [])) == ROLLING_SCOPE
         and set(proof.get('rows', {})) == ROLLING_SCOPE, 'ROLLING_RESTORE_TABLE_SET')
    at = datetime.fromisoformat(proof['coverage_before'])
    finished = datetime.fromisoformat(proof['utc'])
    need(at.utcoffset() is not None and finished.utcoffset() is not None
         and at <= finished, 'ROLLING_RESTORE_COVERAGE')
    need(type(proof.get('constraints')) is int and proof['constraints'] > 0
         and type(proof.get('indexes')) is int and proof['indexes'] > 0
         and proof.get('triggers') == 1
         and HEX.fullmatch(proof['catalog_sha256']) is not None,
         'ROLLING_RESTORE_CATALOG')
    for row in proof['rows'].values():
        need(set(row) == {'rows', 'sum256', 'sum_square256'}
             and type(row['rows']) is int and row['rows'] > 0
             and all(HEX.fullmatch(row[k]) for k in ('sum256', 'sum_square256')),
             'ROLLING_RESTORE_ROWS')


def archive_name(proof: dict, table: str) -> str:
    if proof.get('status') == ROLLING_STATUS:
        return 'rolling.dump'
    return 'state.dump' if table in STATE else 'reconciliation.dump'


def hash_fd(fd: int) -> str:
    before = file_identity(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    h = hashlib.sha256()
    while chunk := os.read(fd, 1024 * 1024):
        h.update(chunk)
    need(before == file_identity(fd), 'ARCHIVE_CHANGED_DURING_HASH')
    os.lseek(fd, 0, os.SEEK_SET)
    return h.hexdigest()


def lines(stream: Any) -> Iterator[bytes]:
    while line := stream.readline(MAX_ROW_BYTES + 1):
        need(len(line) <= MAX_ROW_BYTES, 'ARCHIVE_LINE_LIMIT')
        yield line


def archive_directory(directory: Path) -> int:
    """Pin a direct archive child using dirfds, no symlink traversal.

    /data/cripta is owned by cripta, so root ownership of the leaf alone is
    insufficient provenance. Caller must pin independently reviewed dump and
    proof hashes; an exchanged directory cannot substitute different bytes.
    """
    need(directory.parent == ARCHIVE_ROOT and re.fullmatch(
        r'(?:(?:state_retention|reconciliation)_restore_642_20[0-9]{6}'
        r'|rolling_restore_642_20[0-9]{6}T[0-9]{6}Z)', directory.name
    ) is not None, 'ARCHIVE_DIRECTORY_SCOPE')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for part in directory.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            st = os.fstat(fd)
            need(not st.st_mode & 0o022, 'ARCHIVE_DIRECTORY_WRITABLE')
            if part in ('data', 'script_archive', directory.name):
                need(st.st_uid == 0, 'ARCHIVE_DIRECTORY_OWNER')
        return fd
    except BaseException:
        os.close(fd)
        raise


def collect(directory: Path, *, table: str, columns: tuple[str, ...],
            ids: tuple[str, ...], live_rows: Iterable[bytes],
            expected_archive_sha: str, expected_proof_sha: str) -> ArchiveEvidence:
    """Bind the exact restored dump, restore receipt and live bytes.

    Root-only archive reader; no database connection, no write authority.
    Use a bounded supervised job for the potentially long pg_restore scan.
    """
    need(os.geteuid() == 0 and os.getegid() == 0, 'ARCHIVE_ROOT_ACTOR')
    need(table in KEYS and HEX.fullmatch(expected_archive_sha) is not None
         and HEX.fullmatch(expected_proof_sha) is not None, 'ARCHIVE_EXPECTED_HASH')
    dfd = archive_directory(directory)
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        proof_fd = os.open('proof.json', flags, dir_fd=dfd)
        with os.fdopen(proof_fd, 'rb') as proof_file:
            p_before = file_identity(proof_file.fileno())
            raw = proof_file.read(MAX_PROOF + 1)
            need(len(raw) <= MAX_PROOF and p_before == file_identity(proof_file.fileno())
                 and hashlib.sha256(raw).hexdigest() == expected_proof_sha,
                 'ARCHIVE_PROOF_DRIFT')
        proof = json.loads(raw)
        name = archive_name(proof, table)
        fd = os.open(name, flags, dir_fd=dfd)
        try:
            before = file_identity(fd)
            need(hash_fd(fd) == expected_archive_sha, 'ARCHIVE_HASH_DRIFT')
            validate_restore(proof, table, expected_archive_sha, before[2])
            # Never connect pg_restore to a database or write a SQL file.
            # Pass only the already-opened sealed dump descriptor to the child.
            schema, relation = table.split('.')
            with subprocess.Popen(
                [PG_RESTORE, '--data-only', '--schema='+schema, '--table='+relation,
                 '--file=-', f'/proc/self/fd/{fd}'],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                pass_fds=(fd,), env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C'},
            ) as process:
                try:
                    assert process.stdout is not None
                    match = compare(table, columns, ids, live_rows, lines(process.stdout))
                    need(process.wait(timeout=15) == 0, 'ARCHIVE_RESTORE_STREAM_FAILED')
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=15)
            need(before == file_identity(fd), 'ARCHIVE_CHANGED_DURING_STREAM')
            return ArchiveEvidence(match, expected_archive_sha, expected_proof_sha)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def attest(directory: Path, *, table: str, expected_archive_sha: str,
           expected_proof_sha: str) -> None:
    """Verify a complete independently restored archive before timer activation.

    No production connection, no restore execution and no row authorization.
    Each actual deletion still requires collect() for complete selected rows.
    """
    need(os.geteuid() == os.getegid() == 0 and table in KEYS
         and HEX.fullmatch(expected_archive_sha) is not None
         and HEX.fullmatch(expected_proof_sha) is not None, 'ARCHIVE_ATTEST_SCOPE')
    dfd = archive_directory(directory)
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open('proof.json', flags, dir_fd=dfd), 'rb') as stream:
            before = file_identity(stream.fileno())
            raw = stream.read(MAX_PROOF+1)
            need(len(raw) <= MAX_PROOF and before == file_identity(stream.fileno())
                 and hashlib.sha256(raw).hexdigest() == expected_proof_sha,
                 'ARCHIVE_PROOF_DRIFT')
        proof = json.loads(raw)
        name = archive_name(proof, table)
        fd = os.open(name, flags, dir_fd=dfd)
        try:
            before = file_identity(fd)
            need(hash_fd(fd) == expected_archive_sha, 'ARCHIVE_HASH_DRIFT')
            validate_restore(proof, table, expected_archive_sha, before[2])
            need(before == file_identity(fd), 'ARCHIVE_ATTEST_DRIFT')
        finally:
            os.close(fd)
    finally:
        os.close(dfd)

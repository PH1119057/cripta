"""Bounded reviewed rehearsal request and durable one-attempt state.

Root-local paths only. No secrets or credential inventory are printed.
Authorization and explicit start are distinct; a timer cannot authorize a job.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..release_transaction import sync_dir
from . import system_backup_candidate as B

CONFIG = Path('/etc/cripta/system-backup-rehearsal.json')
PENDING = 'rehearsal.request.json'
CLAIM = 'rehearsal.claim.json'
START = 'rehearsal.start.json'
LIMIT = 128 * 1024
BUDGET = ('candidate_bytes', 'scratch_data_bytes', 'scratch_wal_bytes',
          'scratch_temp_bytes', 'margin_bytes')


def read_private(path: Path) -> bytes:
    with B.open_regular(path) as stream:
        st = os.fstat(stream.fileno())
        B.need(st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o600,
               'BACKUP_REQUEST_METADATA')
        raw = stream.read(LIMIT + 1)
        B.need(0 < len(raw) <= LIMIT and B.identity(st) == B.identity(os.fstat(stream.fileno())),
               'BACKUP_REQUEST_SIZE_OR_DRIFT')
        return raw


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse(raw: bytes, commit: str, *, now: datetime | None = None,
          live: bool = True) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    value = json.loads(raw)
    B.need(isinstance(value, dict) and set(value) == {
        'schema_version', 'release', 'request_id', 'not_after_utc', 'configuration_paths',
        'budget', 'reserve_bytes', 'max_seconds'}, 'BACKUP_REQUEST_SCHEMA')
    B.need(type(value['schema_version']) is int and value['schema_version'] == 1
           and value['release'] == commit
           and isinstance(value['request_id'], str)
           and re.fullmatch(r'[0-9a-f]{32}', value['request_id']) is not None,
           'BACKUP_REQUEST_IDENTITY')
    B.need(isinstance(value['not_after_utc'], str), 'BACKUP_REQUEST_EXPIRY')
    expiry = datetime.fromisoformat(value['not_after_utc'])
    B.need(expiry.utcoffset() == timedelta(0)
           and (not live or now < expiry <= now + timedelta(minutes=15)),
           'BACKUP_REQUEST_EXPIRY')
    B.need(isinstance(value['configuration_paths'], list)
           and all(isinstance(x, str) for x in value['configuration_paths']),
           'BACKUP_REQUEST_INVENTORY')
    B.checked_inventory(value['configuration_paths'])
    budget = value['budget']
    B.need(isinstance(budget, dict) and set(budget) == {
        *BUDGET, 'source_database_bytes', 'evidence_sha256'}, 'BACKUP_REQUEST_BUDGET')
    B.need(all(type(budget[k]) is int and budget[k] > 0 for k in (*BUDGET,
                                                                 'source_database_bytes'))
           and isinstance(budget['evidence_sha256'], str)
           and re.fullmatch(r'[0-9a-f]{64}', budget['evidence_sha256']) is not None
           and type(value['reserve_bytes']) is int and value['reserve_bytes'] >= B.MIN_RESERVE
           and type(value['max_seconds']) is int and 60 <= value['max_seconds'] <= 3600,
           'BACKUP_REQUEST_BUDGET')
    return value


def peak(plan: dict) -> int:
    return sum(plan['budget'][key] for key in BUDGET)


def present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def exclusive(path: Path, raw: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    sync_dir(path.parent)


def result_path(root: Path, plan: dict) -> Path:
    return root / 'history' / ('rehearsal-' + plan['request_id'] + '.json')


def result(root: Path, plan: dict, raw: bytes, status: str, **fields: Any) -> None:
    record = {'request_id': plan['request_id'], 'request_sha256': sha(raw),
              'release': plan['release'], 'status': status,
              'utc': datetime.now(UTC).isoformat(), **fields}
    exclusive(result_path(root, plan), (json.dumps(record, sort_keys=True)+'\n').encode())


def start_marker(raw: bytes, plan: dict) -> bytes:
    return (json.dumps({'request_sha256': sha(raw), 'request_id': plan['request_id']},
                       sort_keys=True)+'\n').encode()


def claim(root: Path, raw: bytes, plan: dict) -> None:
    pending, started, claimed = (root/PENDING, root/START, root/CLAIM)
    B.need(read_private(pending) == raw
           and read_private(started) == start_marker(raw, plan)
           and not present(claimed) and not present(result_path(root, plan)),
           'BACKUP_REQUEST_ALREADY_CONSUMED')
    # Under both existing host locks. Rename before the first backup mutation.
    os.rename(pending, claimed)
    sync_dir(root)


def complete(root: Path, raw: bytes, plan: dict, *, receipt: str) -> None:
    B.need(read_private(root/CLAIM) == raw
           and read_private(root/START) == start_marker(raw, plan),
           'BACKUP_REQUEST_CLAIM_DRIFT')
    result(root, plan, raw, 'DATABASE_RESTORE_VERIFIED', restore_receipt=receipt,
           rotation_authorized=False)
    # If interrupted here, an outstanding marker is reconciled, not re-executed.
    (root/START).unlink()
    (root/CLAIM).unlink()
    sync_dir(root)

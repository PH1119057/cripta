"""Durable exact-page journal for the independently authorized retention worker.

No automatic replay, pending-file removal or promotion of a review to authority.
A fresh read-only connection can recover row disposition after worker exit.
"""
from __future__ import annotations

import json
import os
import stat
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .archive_match import IDENTIFIER, KEY, KEYS, MAX_BATCH
from .attempt_plan import AttemptPlan, observe
from .gate_receipt import HEX, canonical, digest, need

MAX_RECORD = 512 * 1024


def decode_plan(value: dict[str, Any]) -> AttemptPlan:
    need(set(value) == {'table', 'columns', 'delete_ids', 'row_hashes'}, 'JOURNAL_PLAN_FIELDS')
    table = value['table']
    columns = tuple(value['columns'])
    ids = tuple(value['delete_ids'])
    rows = tuple(tuple(r) for r in value['row_hashes'])
    need(table in KEYS and KEYS[table] in columns
         and len(set(columns)) == len(columns)
         and all(IDENTIFIER.fullmatch(c) is not None for c in columns), 'JOURNAL_PLAN_TABLE')
    need(0 < len(ids) < len(rows) <= MAX_BATCH and ids == tuple(sorted(set(ids)))
         and all(len(row) == 2 for row in rows), 'JOURNAL_PLAN_SCOPE')
    keys = tuple(r[0] for r in rows)
    need(keys == tuple(sorted(set(keys))) and set(ids) < set(keys)
         and all(KEY.fullmatch(k.encode('ascii')) is not None
                 and HEX.fullmatch(h) is not None for k, h in rows), 'JOURNAL_PLAN_HASHES')
    return AttemptPlan(table, columns, ids, rows)


def make_record(plan: AttemptPlan, receipt_sha: str, batch_sha: str) -> dict[str, Any]:
    need(HEX.fullmatch(receipt_sha) is not None and HEX.fullmatch(batch_sha) is not None,
         'JOURNAL_IDENTITY')
    data = asdict(plan)
    need(decode_plan(data) == plan, 'JOURNAL_PLAN_DRIFT')
    return {'phase': 'DELETE_PENDING', 'receipt_sha256': receipt_sha,
            'batch_sha256': batch_sha, 'plan': data, 'plan_sha256': digest(data)}


def load(directory: Path) -> tuple[dict[str, Any], AttemptPlan]:
    """Read an actor-owned pending file without following a symlink."""
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(dfd)
        need(stat.S_IMODE(st.st_mode) == 0o700, 'JOURNAL_DIRECTORY')
        fd = os.open('pending.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            need(stat.S_ISREG(info.st_mode) and info.st_uid == st.st_uid
                 and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600,
                 'JOURNAL_FILE')
            raw = stream.read(MAX_RECORD+1)
        need(len(raw) <= MAX_RECORD, 'JOURNAL_RECORD_SIZE')
        record = json.loads(raw)
        need(isinstance(record, dict) and record.get('phase') == 'DELETE_PENDING',
             'JOURNAL_RECORD_PHASE')
        plan = decode_plan(record['plan'])
        expected = make_record(plan, record['receipt_sha256'], record['batch_sha256'])
        need(canonical(record) == canonical(expected), 'JOURNAL_RECORD_DRIFT')
        return record, plan
    finally:
        os.close(dfd)


def reconcile(connection: Any, directory: Path, *, expected_receipt_sha: str,
              expected_batch_sha: str, expected_plan_sha: str) -> dict[str, Any]:
    """Independent outcome observation; caller proves worker terminal/interlock.

    Does not unlink pending.json, authorize a next batch or claim a COMMIT
    acknowledgement from row absence. Requires a new read-only PG16 snapshot.
    """
    need(connection.autocommit is True and connection.info.transaction_status == 0,
         'JOURNAL_FRESH_CONNECTION')
    record, plan = load(directory)
    need(record['receipt_sha256'] == expected_receipt_sha
         and record['batch_sha256'] == expected_batch_sha
         and plan.sha256 == expected_plan_sha, 'JOURNAL_RECONCILIATION_SCOPE')
    with connection.transaction():
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        connection.execute("SET LOCAL statement_timeout='5000ms'")
        identity = connection.execute(
            "SELECT current_database(),current_setting('transaction_read_only'),"
            "current_setting('server_version_num')::int,pg_is_in_recovery()"
        ).fetchone()
        need(identity is not None and identity[:2] == ('cripta', 'on')
             and 160000 <= identity[2] < 170000 and identity[3] is False,
             'JOURNAL_READ_IDENTITY')
        disposition = observe(connection, plan)
    return {'phase': 'RECONCILIATION_OBSERVED', 'disposition': disposition,
            'pending_sha256': digest(record), 'plan_sha256': plan.sha256,
            'keep_count': len(plan.row_hashes)-len(plan.delete_ids),
            'delete_count': len(plan.delete_ids), 'authorized': False}

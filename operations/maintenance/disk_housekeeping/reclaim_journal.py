"""Immutable one-attempt evidence for the existing physical-reclaim executor.

Not an entrypoint, job authorization, or production gate. The trusted
installed owner must supply a protected dedicated directory, hold the
existing host/deployment interlocks, and independently verify the external
fence and evidence. A torn intent is intentionally a reconciliation blocker.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .reclaim_executor import ReclaimBlocked, need
from .reclaim_plan import HEAP_REWRITE_RELATIONS

HEX32 = re.compile(r'[0-9a-f]{32}')
HEX40 = re.compile(r'[0-9a-f]{40}')
HEX64 = re.compile(r'[0-9a-f]{64}')
MAX_RECORD = 256*1024
RECORD = re.compile(r'(intent|terminal)-([0-9a-f]{32})\.json')


def _hex(value: Any, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def validate_baseline(value: dict[str, Any]) -> None:
    need(set(value) == {'relation', 'table_oid', 'relfilenode', 'relation_bytes',
                        'database_bytes', 'catalog_sha256', 'row_count', 'row_sha256',
                        'linked_tables'} and value['relation'] in HEAP_REWRITE_RELATIONS,
         'HEAP_JOURNAL_BASELINE_SCOPE')
    need(all(type(value[k]) is int and value[k] > 0
             for k in ('table_oid', 'relfilenode', 'relation_bytes', 'database_bytes'))
         and type(value['row_count']) is int and value['row_count'] >= 0
         and all(_hex(value[k], HEX64) for k in ('catalog_sha256', 'row_sha256'))
         and isinstance(value['linked_tables'], list) and len(value['linked_tables']) <= 16,
         'HEAP_JOURNAL_BASELINE')
    for row in value['linked_tables']:
        need(isinstance(row, dict) and set(row) == {
            'schema', 'relation', 'oid', 'primary_key', 'row_count', 'row_sha256'}
             and all(isinstance(row[k], str) and 0 < len(row[k]) <= 63
                     for k in ('schema', 'relation'))
             and type(row['oid']) is int and row['oid'] > 0
             and type(row['row_count']) is int and row['row_count'] >= 0
             and isinstance(row['primary_key'], list) and 0 < len(row['primary_key']) <= 16
             and all(isinstance(k, str) and 0 < len(k) <= 63 for k in row['primary_key'])
             and _hex(row['row_sha256'], HEX64), 'HEAP_JOURNAL_LINKED_BASELINE')


class Journal:
    """One outstanding intent across all request IDs, never automatic retry."""

    def __init__(self, root: Path):
        self.root = root
        self.fd: int | None = None

    def _protected(self, info: os.stat_result, *, directory: bool = False) -> bool:
        return (info.st_uid == os.geteuid() and info.st_gid == os.getegid()
                and (stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
                     if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                     and stat.S_IMODE(info.st_mode) == 0o600))

    @contextmanager
    def locked(self):
        need(self.fd is None and self.root.is_absolute()
             and self.root.resolve(strict=True) == self.root, 'HEAP_JOURNAL_PATH')
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        lock = None
        try:
            need(self._protected(os.fstat(fd), directory=True), 'HEAP_JOURNAL_DIRECTORY')
            lock = os.open('journal.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                           0o600, dir_fd=fd)
            need(self._protected(os.fstat(lock)), 'HEAP_JOURNAL_LOCK_IDENTITY')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ReclaimBlocked('HEAP_JOURNAL_LOCKED') from exc
            os.fsync(fd)
            self.fd = fd
            yield self
        finally:
            self.fd = None
            if lock is not None:
                os.close(lock)
            os.close(fd)

    def _directory(self) -> int:
        need(self.fd is not None, 'HEAP_JOURNAL_LOCK_REQUIRED')
        assert self.fd is not None
        a, b = os.fstat(self.fd), self.root.lstat()
        need(self._protected(a, directory=True) and (a.st_dev, a.st_ino) ==
             (b.st_dev, b.st_ino), 'HEAP_JOURNAL_DIRECTORY_DRIFT')
        return self.fd

    def _read(self, name: str) -> dict[str, Any]:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=self._directory())
        with os.fdopen(fd, 'rb') as stream:
            st = os.fstat(stream.fileno())
            need(self._protected(st) and 0 < st.st_size <= MAX_RECORD,
                 'HEAP_JOURNAL_RECORD_IDENTITY')
            raw = stream.read(MAX_RECORD+1)
            need(len(raw) == st.st_size, 'HEAP_JOURNAL_RECORD_SIZE')
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ReclaimBlocked('HEAP_JOURNAL_RECORD_TORN') from exc
        need(isinstance(value, dict), 'HEAP_JOURNAL_RECORD_SCHEMA')
        return value

    def _write_once(self, name: str, value: dict[str, Any]) -> None:
        raw = (json.dumps(value, sort_keys=True, separators=(',', ':'))+'\n').encode()
        need(0 < len(raw) <= MAX_RECORD, 'HEAP_JOURNAL_RECORD_SIZE')
        directory = self._directory()
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(directory)
        need(self._read(name) == value, 'HEAP_JOURNAL_READBACK')

    def _inventory(self) -> tuple[set[str], set[str]]:
        intents: set[str] = set()
        terminals: set[str] = set()
        for name in os.listdir(self._directory()):
            if name == 'journal.lock':
                continue
            match = RECORD.fullmatch(name)
            need(match is not None, 'HEAP_JOURNAL_UNEXPECTED_FILE')
            assert match is not None
            (intents if match[1] == 'intent' else terminals).add(match[2])
        need(terminals <= intents, 'HEAP_JOURNAL_ORPHAN_TERMINAL')
        # A malformed or mismatched terminal cannot silently clear an intent.
        for rid in terminals:
            intent = self.intent(rid)
            terminal = self._read('terminal-'+rid+'.json')
            self._validate_terminal(intent, terminal)
        return intents, terminals

    def pending(self) -> tuple[str, ...]:
        intents, terminals = self._inventory()
        return tuple(sorted(intents-terminals))

    def intent(self, rid: str) -> dict[str, Any]:
        need(_hex(rid, HEX32), 'HEAP_JOURNAL_REQUEST_ID')
        value = self._read('intent-'+rid+'.json')
        need(set(value) == {'request_id', 'release', 'authorization_sha256',
                            'baseline', 'recorded_at', 'status'}
             and value['request_id'] == rid and _hex(value['release'], HEX40)
             and _hex(value['authorization_sha256'], HEX64)
             and value['status'] == 'DDL_INTENT_DURABLE',
             'HEAP_JOURNAL_INTENT_SCHEMA')
        validate_baseline(value['baseline'])
        return value

    def begin(self, rid: str, release: str, authorization_sha256: str,
              baseline: dict[str, Any]) -> None:
        need(_hex(rid, HEX32) and _hex(release, HEX40)
             and _hex(authorization_sha256, HEX64), 'HEAP_JOURNAL_REQUEST_ID')
        validate_baseline(baseline)
        intents, terminals = self._inventory()
        need(not intents-terminals, 'HEAP_JOURNAL_RECONCILIATION_REQUIRED')
        need(rid not in intents, 'HEAP_JOURNAL_REQUEST_CONSUMED')
        self._write_once('intent-'+rid+'.json', {
            'request_id': rid, 'release': release, 'authorization_sha256': authorization_sha256,
            'baseline': baseline, 'recorded_at': datetime.now(UTC).isoformat(),
            'status': 'DDL_INTENT_DURABLE'})

    @staticmethod
    def _validate_terminal(intent: dict[str, Any], terminal: dict[str, Any]) -> None:
        need(set(terminal) == {'request_id', 'release', 'authorization_sha256',
                               'status', 'observation', 'external_receipt_sha256', 'recorded_at'}
             and all(intent[k] == terminal[k] for k in (
                 'request_id', 'release', 'authorization_sha256'))
             and terminal['status'] == 'ATTEMPT_RECONCILED'
             and _hex(terminal['external_receipt_sha256'], HEX64),
             'HEAP_JOURNAL_TERMINAL_IDENTITY')
        observation = terminal['observation']
        need(set(observation) == {'status', 'actual', 'retry_authorized',
                                  'physical_reclaim_verified'}
             and observation['retry_authorized'] is False
             and observation['physical_reclaim_verified'] is False
             and observation['status'] in ('ORIGINAL_IDENTITY_OBSERVED',
                                           'REWRITE_IDENTITY_OBSERVED'),
             'HEAP_JOURNAL_UNRESOLVED')
        actual, original = observation['actual'], intent['baseline']
        validate_baseline(actual)
        need(all(actual[k] == original[k] for k in (
            'relation', 'table_oid', 'catalog_sha256', 'row_count', 'row_sha256', 'linked_tables')),
             'HEAP_JOURNAL_PRESERVATION')
        if observation['status'] == 'ORIGINAL_IDENTITY_OBSERVED':
            need(all(actual[k] == original[k] for k in ('relfilenode', 'relation_bytes')),
                 'HEAP_JOURNAL_ORIGINAL_IDENTITY')
        else:
            need(actual['relfilenode'] != original['relfilenode'], 'HEAP_JOURNAL_REWRITE_IDENTITY')

    def seal_reconciled(self, rid: str, observation: dict[str, Any],
                        external_receipt_sha256: str) -> None:
        """Call only AFTER independent full external reconciliation and recovery.

        The receipt digest binds that separate evidence; this journal does
        not verify its producer or authorize execution/retry by itself.
        """
        need(self.pending() == (rid,), 'HEAP_JOURNAL_PENDING_IDENTITY')
        intent = self.intent(rid)
        terminal = {k: intent[k] for k in ('request_id', 'release', 'authorization_sha256')}
        terminal.update(status='ATTEMPT_RECONCILED', observation=observation,
                        external_receipt_sha256=external_receipt_sha256,
                        recorded_at=datetime.now(UTC).isoformat())
        self._validate_terminal(intent, terminal)
        self._write_once('terminal-'+rid+'.json', terminal)

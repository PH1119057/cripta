"""Crash-safe rolling cursor/attempt ledger; not a deletion authority.

One unresolved attempt across all scopes. Root-owned immutable records carry
the exact plan and outcome; advance is possible only with independently
observed terminal evidence. The active directory is never removed or reused.
A later sweep may revisit KEEP/deferred pages.
"""
from __future__ import annotations

import fcntl
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import attempt_journal, rolling_plan, rolling_prepare, rolling_wire
from .gate_receipt import HEX, batch_digest, canonical, digest, need, read_protected

MAX_RECORD = 512*1024
TERMINALS = {'KEEP_PAGE', 'PINNED_KEEP', 'DEFERRED_PRE_DELETE',
             'ROLLED_BACK_RECONCILED', 'BATCH_COMMIT_OBSERVED'}


def sync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_once(path: Path, data: dict) -> None:
    raw = canonical(data)+b'\n'
    need(len(raw) <= MAX_RECORD, 'ROLLING_LEDGER_SIZE')
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.ledger-',
                                     delete=False) as out:
        temp = Path(out.name)
        try:
            os.fchmod(out.fileno(), 0o444)
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
            os.link(temp, path, follow_symlinks=False)
        finally:
            temp.unlink()
            sync_dir(path.parent)


def read_record(path: Path) -> dict:
    # Use the same protected metadata contract as receipts, with the journal
    # size bound for up to 1000 complete row fingerprints.
    import json

    need(path.is_absolute() and path.resolve() == path, 'ROLLING_LEDGER_PATH')
    for parent in path.parents:
        st = parent.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == st.st_gid == 0
             and not st.st_mode & 0o022, 'ROLLING_LEDGER_PARENT')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as src:
        st = os.fstat(src.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
             and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o444,
             'ROLLING_LEDGER_RECORD')
        raw = src.read(MAX_RECORD+1)
    need(len(raw) <= MAX_RECORD, 'ROLLING_LEDGER_SIZE')
    data = json.loads(raw)
    need(isinstance(data, dict), 'ROLLING_LEDGER_OBJECT')
    return data


@contextmanager
def locked(root: Path):
    """Caller provisions exact protected root and lock; no arbitrary paths."""
    need(os.geteuid() == os.getegid() == 0, 'ROLLING_LEDGER_ACTOR')
    from .canary_review import protected_directory

    protected_directory(root)
    fd = os.open(root/'lock', os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
             and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600,
             'ROLLING_LEDGER_LOCK')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield Ledger(root)
    finally:
        os.close(fd)


class Ledger:
    def __init__(self, root: Path):
        self.root = root

    @property
    def active(self) -> Path:
        return self.root/'active'

    def begin(self, page: rolling_plan.Page, policy_sha: str) -> str:
        need(HEX.fullmatch(policy_sha) is not None, 'ROLLING_LEDGER_POLICY')
        need(not os.path.lexists(self.active), 'ROLLING_EXISTING_ATTEMPT_RECONCILE')
        attempt_id = uuid4().hex
        stage = self.root/('prepare-'+attempt_id)
        stage.mkdir(mode=0o755)
        sync_dir(self.root)
        value = {'attempt_id': attempt_id, 'created_at': datetime.now(UTC).isoformat(),
                 'policy_sha256': policy_sha, 'cursor': rolling_plan.cursor_wire(page.cursor),
                 'next_cursor': (rolling_plan.cursor_wire(page.next_cursor)
                                 if page.next_cursor else None),
                 'table': page.table, 'batch_sha256': batch_digest(page.table, page.batch),
                 'plan': asdict(page.plan) if page.plan else None,
                 'plan_sha256': page.plan.sha256 if page.plan else None,
                 'wire': rolling_wire.encode(rolling_prepare.ReadPage(
                     page, (), None, 'PINNED_KEEP' if page.plan else 'KEEP_PAGE'))}
        write_once(stage/'page.json', value)
        os.rename(stage, self.active)
        sync_dir(self.root)
        return digest(value)

    def active_page(self) -> rolling_plan.Page:
        value = read_record(self.active/'page.json')
        page = rolling_wire.decode_page(value['wire'], rolling_wire.cursor(value['cursor']))
        need(value['plan_sha256'] == (page.plan.sha256 if page.plan else None)
             and value['batch_sha256'] == batch_digest(page.table, page.batch),
             'ROLLING_LEDGER_PAGE_DRIFT')
        return page

    def terminal(self, page: rolling_plan.Page, *, disposition: str,
                 observed_plan_sha: str | None, independent: dict[str, Any]) -> str:
        """Bind durable terminal result; never infer success from a worker RC.

        Independent readback must have been performed by the installed owner
        after the worker exited. This validates scope, not observer identity.
        """
        value = read_record(self.active/'page.json')
        need(value['cursor'] == rolling_plan.cursor_wire(page.cursor)
             and value['batch_sha256'] == batch_digest(page.table, page.batch)
             and value['plan_sha256'] == (page.plan.sha256 if page.plan else None),
             'ROLLING_LEDGER_PAGE_DRIFT')
        need(disposition in TERMINALS, 'ROLLING_OUTCOME_RECONCILE')
        expected = ('EXACT_DELETE_AND_KEEP_PRESENT' if disposition == 'BATCH_COMMIT_OBSERVED'
                    else 'ORIGINAL_PAGE_PRESENT' if page.plan else 'KEEP_PAGE')
        need(independent.get('disposition') == expected
             and independent.get('plan_sha256') == observed_plan_sha
             and independent.get('authorized') is False,
             'ROLLING_LEDGER_OBSERVATION')
        if page.plan:
            need(attempt_journal.decode_plan(value['plan']) == page.plan,
                 'ROLLING_LEDGER_PLAN_DRIFT')
        journal = self.active/'journal'
        if disposition in ('BATCH_COMMIT_OBSERVED', 'ROLLED_BACK_RECONCILED'):
            receipt = read_protected(self.active/'receipt.json')
            pending, plan = attempt_journal.load(journal)
            need(plan == page.plan and pending['receipt_sha256'] == digest(receipt)
                 and pending['batch_sha256'] == value['batch_sha256']
                 and independent.get('pending_sha256') == digest(pending),
                 'ROLLING_LEDGER_COMMIT_JOURNAL')
        else:
            need(not os.path.lexists(journal) or (
                not journal.is_symlink() and journal.is_dir() and not any(journal.iterdir())),
                'ROLLING_LEDGER_PENDING_RECONCILE')
        nxt = rolling_plan.advance(page, disposition=disposition,
                                   observed_plan_sha=observed_plan_sha)
        result = {'page_sha256': digest(value), 'disposition': disposition,
                  'observation': independent,
                  'next_cursor': rolling_plan.cursor_wire(nxt) if nxt else None}
        write_once(self.active/'terminal.json', result)
        return digest(result)

    def progress(self, key: str, policy_sha: str) -> rolling_plan.Cursor | None:
        path = self.progress_path(key)
        if not os.path.lexists(path):
            return None
        value = read_record(path)
        need(set(value) == {'policy_sha256', 'terminal_sha256', 'next_cursor'}
             and HEX.fullmatch(value['policy_sha256']) is not None
             and HEX.fullmatch(value['terminal_sha256']) is not None,
             'ROLLING_PROGRESS_RECORD')
        # A separately attested policy change starts a new sweep, not a
        # continuation beyond a possibly changed retention/consumer boundary.
        if value['policy_sha256'] != policy_sha or value['next_cursor'] is None:
            return None
        return rolling_wire.cursor(value['next_cursor'])

    def progress_path(self, key: str) -> Path:
        import re

        need(re.fullmatch(r'(generation|capacity|reconciliation|mode-[A-Za-z0-9]{1,30})',
                          key) is not None, 'ROLLING_PROGRESS_SCOPE')
        return self.root/('progress-'+key+'.json')

    def checkpoint_archive(self, value: dict) -> None:
        self._checkpoint(self.root/'archive-current.json', value)

    def checkpoint_refresh(self, value: dict) -> None:
        self._checkpoint(self.root/'archive-refresh.json', value)

    def checkpoint_round_robin(self, value: dict) -> None:
        self._checkpoint(self.root/'round-robin.json', value)

    def checkpoint(self, key: str, value: dict) -> None:
        self._checkpoint(self.progress_path(key), value)

    def _checkpoint(self, path: Path, value: dict) -> None:
        raw = canonical(value)+b'\n'
        need(len(raw) <= MAX_RECORD, 'ROLLING_PROGRESS_SIZE')
        if os.path.lexists(path):
            read_record(path)
        with tempfile.NamedTemporaryFile(dir=self.root, prefix='.progress-',
                                         delete=False) as out:
            temp = Path(out.name)
            try:
                os.fchmod(out.fileno(), 0o444)
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
                os.replace(temp, path)
            finally:
                if temp.exists():
                    temp.unlink()
                sync_dir(self.root)

    def retire(self) -> dict:
        """Archive only an intact terminal; pending evidence is retained.

        If interrupted after terminal publication, call this same method after
        independently rechecking the terminal; never start another DELETE.
        """
        value = read_record(self.active/'page.json')
        result = read_record(self.active/'terminal.json')
        need(result['page_sha256'] == digest(value)
             and result['disposition'] in TERMINALS
             and result['next_cursor'] == value['next_cursor'],
             'ROLLING_LEDGER_TERMINAL_DRIFT')
        target = self.root/('terminal-'+digest(result))
        need(not os.path.lexists(target), 'ROLLING_LEDGER_ARCHIVE_EXISTS')
        cursor = rolling_wire.cursor(value['cursor'])
        key = cursor.family + ('-'+cursor.instrument if cursor.instrument else '')
        # Publish progress before moving the active record. On interruption
        # the active terminal remains authoritative; repeating the same
        # checkpoint is idempotent and cannot execute a new DELETE.
        self.checkpoint(key, {'policy_sha256': value['policy_sha256'],
                             'terminal_sha256': digest(result),
                             'next_cursor': result['next_cursor']})
        os.rename(self.active, target)
        sync_dir(self.root)
        return result

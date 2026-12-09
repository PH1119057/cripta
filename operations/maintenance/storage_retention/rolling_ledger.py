"""Crash-safe rolling cursor/attempt ledger; not a deletion authority.

One unresolved attempt across all scopes. Root-owned immutable records carry
the exact plan and outcome; advance is possible only with independently
observed terminal evidence. The active directory is never removed or reused.
A later sweep may revisit KEEP/deferred pages.
"""
from __future__ import annotations

import base64
import fcntl
import gzip
import hashlib
import io
import json
import re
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
PACK_COUNT = 32
MAX_PACK_BYTES = 2*1024*1024
MAX_PACK_RAW = 64*1024*1024
NOOP_TERMINALS = {'KEEP_PAGE', 'PINNED_KEEP'}
TERMINAL_NAME = re.compile(r'terminal-[0-9a-f]{64}\Z')
PACK_NAME = re.compile(r'packed-noop-([0-9a-f]{64})\.json\.gz\Z')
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


def sealed_noop(directory: Path) -> dict:
    """Only exact two-file, independently observed non-deleting terminals."""
    need(TERMINAL_NAME.fullmatch(directory.name) is not None,
         'ROLLING_PACK_TERMINAL_NAME')
    need(not directory.is_symlink() and directory.is_dir(),
         'ROLLING_PACK_DIRECTORY')
    st = directory.lstat()
    need(st.st_uid == os.geteuid() and st.st_gid == os.getegid()
         and not st.st_mode & 0o022, 'ROLLING_PACK_DIRECTORY_OWNER')
    need({p.name for p in directory.iterdir()} == {'page.json', 'terminal.json'},
         'ROLLING_PACK_FILE_SET')
    result = {}
    for name in ('page.json', 'terminal.json'):
        path = directory/name
        value = read_record(path)
        raw = path.read_bytes()
        need(raw == canonical(value)+b'\n', 'ROLLING_PACK_NONCANONICAL')
        result[name] = base64.b64encode(raw).decode('ascii')
    validate_packed_terminal(directory.name, result)
    return result


def validate_packed_terminal(name: str, value: dict) -> tuple[dict, dict]:
    need(TERMINAL_NAME.fullmatch(name) is not None
         and set(value) == {'page.json', 'terminal.json'}, 'ROLLING_PACK_RECORD')
    decoded = []
    for key in ('page.json', 'terminal.json'):
        raw = base64.b64decode(value[key], validate=True)
        need(0 < len(raw) <= MAX_RECORD, 'ROLLING_PACK_RECORD_SIZE')
        item = json.loads(raw)
        need(isinstance(item, dict) and raw == canonical(item)+b'\n',
             'ROLLING_PACK_NONCANONICAL')
        decoded.append(item)
    page, terminal = decoded
    need(name == 'terminal-'+digest(terminal)
         and terminal['page_sha256'] == digest(page)
         and terminal['next_cursor'] == page['next_cursor']
         and terminal['disposition'] in NOOP_TERMINALS
         and terminal['observation']['authorized'] is False,
         'ROLLING_PACK_TERMINAL_DRIFT')
    expected = ('KEEP_PAGE' if terminal['disposition'] == 'KEEP_PAGE'
                else 'ORIGINAL_PAGE_PRESENT')
    need(terminal['observation']['disposition'] == expected
         and terminal['observation']['plan_sha256'] == page['plan_sha256']
         and (page['plan'] is None) == (expected == 'KEEP_PAGE'),
         'ROLLING_PACK_OBSERVATION')
    return page, terminal


def pack_payload(entries: dict[str, dict]) -> bytes:
    need(0 < len(entries) <= PACK_COUNT, 'ROLLING_PACK_COUNT')
    for name, value in entries.items():
        validate_packed_terminal(name, value)
    raw = canonical({'schema_version': 1, 'terminals': entries})
    need(len(raw) <= MAX_PACK_RAW, 'ROLLING_PACK_RAW_SIZE')
    packed = gzip.compress(raw, mtime=0)
    need(len(packed) <= MAX_PACK_BYTES, 'ROLLING_PACK_COMPRESSED_SIZE')
    return packed


def unpack_payload(raw: bytes) -> dict[str, dict]:
    need(0 < len(raw) <= MAX_PACK_BYTES, 'ROLLING_PACK_COMPRESSED_SIZE')
    with gzip.GzipFile(fileobj=io.BytesIO(raw), mode='rb') as stream:
        body = stream.read(MAX_PACK_RAW+1)
    need(len(body) <= MAX_PACK_RAW, 'ROLLING_PACK_RAW_SIZE')
    value = json.loads(body)
    need(isinstance(value, dict) and set(value) == {'schema_version', 'terminals'}
         and value['schema_version'] == 1 and body == canonical(value),
         'ROLLING_PACK_SCHEMA')
    entries = value['terminals']
    need(isinstance(entries, dict) and 0 < len(entries) <= PACK_COUNT,
         'ROLLING_PACK_COUNT')
    for name, entry in entries.items():
        validate_packed_terminal(name, entry)
    return entries


def read_pack(path: Path) -> dict[str, dict]:
    match = PACK_NAME.fullmatch(path.name)
    need(match is not None and not path.is_symlink(), 'ROLLING_PACK_NAME')
    assert match is not None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
             and st.st_gid == os.getegid() and st.st_nlink == 1
             and stat.S_IMODE(st.st_mode) == 0o444, 'ROLLING_PACK_FILE')
        raw = stream.read(MAX_PACK_BYTES+1)
    need(hashlib.sha256(raw).hexdigest() == match[1], 'ROLLING_PACK_HASH')
    return unpack_payload(raw)


def publish_pack(root: Path, entries: dict[str, dict]) -> Path:
    raw = pack_payload(entries)
    target = root/('packed-noop-'+hashlib.sha256(raw).hexdigest()+'.json.gz')
    if not os.path.lexists(target):
        with tempfile.NamedTemporaryFile(dir=root, prefix='.pack-', delete=False) as out:
            temp = Path(out.name)
            try:
                os.fchmod(out.fileno(), 0o444)
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
                os.link(temp, target, follow_symlinks=False)
            finally:
                temp.unlink()
                sync_dir(root)
    need(read_pack(target) == entries, 'ROLLING_PACK_READBACK')
    return target


def iter_terminal_records(root: Path):
    """Lossless audit reader: original and packed records, exact de-duplication."""
    seen = set()
    for path in sorted(root.glob('packed-noop-*.json.gz')):
        for name, entry in read_pack(path).items():
            if name not in seen:
                seen.add(name)
                yield name, *validate_packed_terminal(name, entry)
    for path in sorted(root.glob('terminal-*')):
        need(TERMINAL_NAME.fullmatch(path.name) is not None,
             'ROLLING_PACK_TERMINAL_NAME')
        if path.name in seen:
            # A crash may leave a complete raw duplicate before retirement.
            # Verify it against the immutable name rather than count twice.
            sealed_noop(path)
            continue
        page = read_record(path/'page.json')
        terminal = read_record(path/'terminal.json')
        need(path.name == 'terminal-'+digest(terminal)
             and terminal['page_sha256'] == digest(page), 'ROLLING_PACK_TERMINAL_DRIFT')
        yield path.name, page, terminal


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

    def compact_noop(self) -> int:
        """Caller holds the existing ledger/host locks, with no active attempt.

        Publication is durable and byte-verified before originals are retired.
        Commit/rollback/receipt-bearing records and policy history never enter
        this format. Interrupted raw retirement resumes from the exact pack.
        """
        need(not os.path.lexists(self.active), 'ROLLING_PACK_ACTIVE')
        marker = self.root/'pack-pending.json'
        if os.path.lexists(marker):
            pending = read_record(marker)
            need(set(pending) == {'pack'} and PACK_NAME.fullmatch(pending['pack']),
                 'ROLLING_PACK_PENDING')
            pack = self.root/pending['pack']
        else:
            paths = []
            for path in self.root.glob('terminal-*'):
                if TERMINAL_NAME.fullmatch(path.name) is None or path.is_symlink():
                    raise RuntimeError('ROLLING_PACK_TERMINAL_NAME')
                # Preserve all journal-bearing or admitted attempts as originals.
                if path.is_dir() and {p.name for p in path.iterdir()} == {
                        'page.json', 'terminal.json'}:
                    terminal = read_record(path/'terminal.json')
                    if terminal['disposition'] in NOOP_TERMINALS:
                        paths.append(path)
            if len(paths) < PACK_COUNT:
                return 0
            paths.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
            entries = {p.name: sealed_noop(p) for p in paths[:PACK_COUNT]}
            # The existing ledger budget reserves two MiB for a new attempt;
            # preserve that reserve plus this bounded temporary file.
            fs = os.statvfs(self.root)
            need(fs.f_bavail*fs.f_frsize > 2*MAX_PACK_BYTES,
                 'ROLLING_PACK_HEADROOM')
            pack = publish_pack(self.root, entries)
            self._checkpoint(marker, {'pack': pack.name})
        entries = read_pack(pack)
        for name, entry in entries.items():
            original = self.root/name
            # Rename only after verified pack publication. A partial unlink
            # can leave only a subset of these exact bytes in the hidden dir.
            hidden = self.root/('.retired-'+pack.name[12:76]+'-'+name)
            if os.path.lexists(original):
                need(not os.path.lexists(hidden) and sealed_noop(original) == entry,
                     'ROLLING_PACK_ORIGINAL_DRIFT')
                os.rename(original, hidden)
                sync_dir(self.root)
            if os.path.lexists(hidden):
                st = hidden.lstat()
                need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
                     and st.st_gid == os.getegid() and not st.st_mode & 0o022,
                     'ROLLING_PACK_RETIRED_DIRECTORY')
                remaining = list(hidden.iterdir())
                need(all(p.name in entry for p in remaining), 'ROLLING_PACK_RETIRED_FILES')
                for path in remaining:
                    read_record(path)
                    need(path.read_bytes() == base64.b64decode(entry[path.name], validate=True),
                         'ROLLING_PACK_RETIRED_DRIFT')
                for path in remaining:
                    path.unlink()
                sync_dir(hidden)
                hidden.rmdir()
                sync_dir(self.root)
        marker.unlink()
        sync_dir(self.root)
        return len(entries)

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

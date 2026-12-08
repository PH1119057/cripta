"""Maintenance-only release transaction. No job execution or DB access.

Trusted host binding supplies a verified Git/CI manifest, a pre-created root-owned
management root, and a fixed component adapter. This module is not a privileged
CLI. A service adapter must snapshot/restore its exact units and timer state;
verify must attest installed/loaded facts, not manufacture a running PID.
The adapter must enforce deployment.pending at the service invocation boundary;
select may restore a previously authorized timer, but must never start a job.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol


class ReleaseBlocked(RuntimeError):
    pass


class Adapter(Protocol):
    def snapshot(self) -> dict[str, Any]: ...
    def quiesce(self, snapshot: dict[str, Any]) -> None: ...
    def select(self, release: Path, snapshot: dict[str, Any]) -> None: ...
    def verify(self, release: Path, snapshot: dict[str, Any]) -> dict[str, Any]: ...
    def restore(self, snapshot: dict[str, Any]) -> None: ...
    def verify_restored(self, snapshot: dict[str, Any]) -> None: ...
    def initial_rollback_snapshot(self, initial: dict[str, Any],
                                  current: dict[str, Any]) -> dict[str, Any]: ...


def need(ok: bool, reason: str) -> None:
    if not ok:
        raise ReleaseBlocked(reason)


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + '.new')
    # A stale temporary file can only exist after an interrupted atomic write.
    if tmp.exists():
        need(stat.S_ISREG(tmp.lstat().st_mode), 'UNSAFE_JOURNAL_TEMP')
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as out:
        json.dump(data, out, sort_keys=True, allow_nan=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)
    sync_dir(path.parent)


def digest(path: Path) -> str:
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def identity(value: str) -> str:
    need(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value) is not None,
         'INVALID_COMMIT')
    return value


def inventory(root: Path) -> set[str]:
    need(root.is_dir() and not root.is_symlink(), 'UNSAFE_CANDIDATE_ROOT')
    files = set()
    def fail(error: OSError) -> None:
        raise error
    for parent, dirs, names in os.walk(root, followlinks=False, onerror=fail):
        for name in dirs + names:
            p = Path(parent) / name
            st = p.lstat()
            need(stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode), 'UNSAFE_FILE_TYPE')
            if stat.S_ISREG(st.st_mode):
                need(st.st_nlink == 1, 'UNSAFE_HARDLINK')
            if name in names:
                need(stat.S_ISREG(st.st_mode), 'UNSAFE_FILE_TYPE')
                files.add(p.relative_to(root).as_posix())
            else:
                files.add(p.relative_to(root).as_posix() + '/')
    return files


def validate(root: Path, manifest: dict[str, Any], *, installed: bool) -> None:
    need(set(manifest) == {'commit', 'files'}, 'INVALID_MANIFEST')
    identity(manifest['commit'])
    files = manifest['files']
    need(isinstance(files, dict) and bool(files), 'EMPTY_MANIFEST')
    for rel, entry in files.items():
        need(isinstance(rel, str) and all(re.fullmatch(r'[A-Za-z0-9_.-]+', x)
             and x not in ('.', '..') for x in rel.split('/')), 'INVALID_MANIFEST_PATH')
        need(set(entry) == {'sha256', 'mode', 'uid', 'gid'}, 'INVALID_FILE_RECORD')
        need(entry['mode'] in (0o444, 0o555), 'INVALID_INSTALLED_MODE')
        need(entry['uid'] == os.geteuid() and entry['gid'] == os.getegid(), 'INVALID_INSTALL_OWNER')
        need(re.fullmatch(r'[0-9a-f]{64}', entry['sha256']) is not None, 'INVALID_DIGEST')
    directories = {parent.as_posix() + '/' for rel in files
                   for parent in Path(rel).parents if parent != Path('.')}
    need(inventory(root) == set(files) | directories, 'CANDIDATE_FILE_SET_MISMATCH')
    if installed:
        for parent, _, _ in os.walk(root):
            st = Path(parent).stat()
            need(st.st_uid == os.geteuid() and st.st_gid == os.getegid()
                 and stat.S_IMODE(st.st_mode) == 0o555, 'INSTALLED_DIRECTORY_MISMATCH')
    for rel, entry in files.items():
        p = root / rel
        need(digest(p) == entry['sha256'], 'DIGEST_MISMATCH')
        if installed:
            st = p.stat()
            need((stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid) ==
                 (entry['mode'], entry['uid'], entry['gid']), 'INSTALLED_METADATA_MISMATCH')


class Rail:
    """One global maintenance lock, per-component durable transaction state."""

    def __init__(self, root: Path, component: str, adapter: Adapter):
        need(re.fullmatch(r'[a-z][a-z0-9_]{0,63}', component) is not None, 'INVALID_COMPONENT')
        self.root = root
        self.component = root / component
        self.releases = self.component / 'releases'
        self.current = self.component / 'current'
        self.journal = self.component / 'journal.json'
        self.history = self.component / 'history'
        self.fence = self.component / 'deployment.pending'
        self.adapter = adapter

    def _trusted_dir(self, path: Path) -> None:
        st = path.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
             and st.st_gid == os.getegid()
             and not st.st_mode & 0o022, 'UNTRUSTED_MANAGEMENT_DIRECTORY')

    @contextmanager
    def locked(self):
        self._trusted_dir(self.root)
        fd = os.open(self.root / 'deploy.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            st = os.fstat(fd)
            need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
                 and st.st_nlink == 1 and not st.st_mode & 0o077, 'UNTRUSTED_LOCK')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ReleaseBlocked('MAINTENANCE_DEPLOY_LOCKED') from exc
            for path in (self.component, self.releases, self.history):
                path.mkdir(mode=0o700 if path == self.history else 0o755, exist_ok=True)
                self._trusted_dir(path)
                sync_dir(path.parent)
            yield
        finally:
            os.close(fd)

    def _state(self) -> dict[str, Any]:
        if not self.journal.exists():
            need(not self.journal.is_symlink(), 'UNSAFE_JOURNAL')
            return {'phase': 'COMMITTED', 'installed': None, 'previous': None, 'loaded': None}
        st = self.journal.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
             and st.st_nlink == 1 and not st.st_mode & 0o077, 'UNSAFE_JOURNAL')
        return json.loads(self.journal.read_text())

    def _selected(self) -> str | None:
        if not self.current.is_symlink():
            need(not self.current.exists(), 'INVALID_CURRENT_POINTER')
            return None
        target = os.readlink(self.current)
        need(target.startswith('releases/'), 'INVALID_CURRENT_POINTER')
        return identity(target.removeprefix('releases/'))

    def _switch(self, commit: str | None) -> None:
        tmp = self.component / 'current.new'
        if tmp.is_symlink():
            tmp.unlink()
        need(not tmp.exists(), 'INVALID_POINTER_TEMP')
        if commit is None:
            if self.current.is_symlink():
                self.current.unlink()
        else:
            tmp.symlink_to('releases/' + identity(commit))
            os.replace(tmp, self.current)
        sync_dir(self.component)

    def _materialize(self, source: Path, manifest: dict[str, Any]) -> Path:
        validate(source, manifest, installed=False)
        dest = self.releases / identity(manifest['commit'])
        if dest.exists() or dest.is_symlink():
            validate(dest, manifest, installed=True)
            return dest
        stage = self.releases / (dest.name + '.staging')
        # Never overwrite or recursively remove an interrupted candidate.
        need(not stage.exists() and not stage.is_symlink(), 'STAGING_RECONCILIATION_REQUIRED')
        stage.mkdir(mode=0o700)
        for rel, entry in manifest['files'].items():
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            with (source / rel).open('rb') as src, dst.open('xb') as out:
                shutil.copyfileobj(src, out)
                os.fchmod(out.fileno(), entry['mode'])
                out.flush()
                os.fsync(out.fileno())
        for parent, _, _ in os.walk(stage, topdown=False):
            p = Path(parent)
            p.chmod(0o555)
            sync_dir(p)
        validate(stage, manifest, installed=True)
        os.rename(stage, dest)
        sync_dir(self.releases)
        return dest

    def _fence_exists(self) -> bool:
        if not self.fence.exists() and not self.fence.is_symlink():
            return False
        st = self.fence.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
             and st.st_nlink == 1 and not st.st_mode & 0o077, 'UNSAFE_EXECUTION_FENCE')
        return True

    def _ensure_fence(self, transaction: str) -> None:
        need(re.fullmatch(r'[0-9a-f]{32}', transaction) is not None, 'INVALID_TRANSACTION')
        payload = {'transaction': transaction}
        if self._fence_exists():
            need(json.loads(self.fence.read_text()) == payload, 'EXECUTION_FENCE_MISMATCH')
        else:
            durable_json(self.fence, payload)

    def _clear_fence(self, transaction: str) -> None:
        need(self._fence_exists(), 'EXECUTION_FENCE_MISSING')
        self._ensure_fence(transaction)
        self.fence.unlink()
        sync_dir(self.component)

    def _recover(self, pending: dict[str, Any]) -> None:
        old = pending['baseline']
        try:
            # Re-establish durable intent before any rollback actuator, even if
            # the original journal write failed after rename but before fsync.
            durable_json(self.journal, pending)
            self._ensure_fence(pending['transaction'])
            self.adapter.quiesce(pending['service'])
            if old['installed'] is not None:
                need(old['manifest']['commit'] == old['installed'], 'BASELINE_MANIFEST_MISMATCH')
                validate(self.releases / identity(old['installed']), old['manifest'], installed=True)
            elif old.get('initial_archive') is not None:
                self._verify_initial_archive(old)
            self._switch(old['installed'])
            self.adapter.restore(pending['service'])
            self.adapter.verify_restored(pending['service'])
            need(self._selected() == old['installed'], 'ROLLBACK_POINTER_MISMATCH')
            restored = {**old, 'last_outcome': 'ROLLED_BACK',
                        'fence_transaction': pending['transaction'],
                        'recovery_service': pending['service'],
                        'recovery_commit': pending['target'] or old['installed']}
            self._record(pending['transaction'], 'rolled_back', restored)
            durable_json(self.journal, restored)
            self._clear_fence(pending['transaction'])
        except Exception as exc:
            failed = {**pending, 'phase': 'ROLLBACK_FAILED', 'error': type(exc).__name__}
            self._record(pending['transaction'], 'rollback_failed', failed)
            durable_json(self.journal, failed)
            raise ReleaseBlocked('ROLLBACK_FAILED') from exc

    def _record(self, transaction: str, event: str, data: dict[str, Any]) -> None:
        need(re.fullmatch(r'[0-9a-f]{32}', transaction) is not None, 'INVALID_TRANSACTION')
        # Each event is independently durable and never replaces earlier history.
        durable_json(self.history / f'{transaction}.{event}.{uuid.uuid4().hex}.json', data)

    def recover(self) -> dict[str, Any]:
        with self.locked():
            state = self._state()
            if state['phase'] in ('PENDING', 'ROLLBACK_FAILED'):
                self._recover(state)
            else:
                need(state['phase'] == 'COMMITTED', 'UNKNOWN_JOURNAL_PHASE')
                need(self._selected() == state['installed'], 'CURRENT_JOURNAL_MISMATCH')
                if self._fence_exists():
                    transaction = state.get('fence_transaction', state.get('transaction'))
                    self._ensure_fence(transaction)
                    if state.get('last_outcome') in ('ROLLED_BACK', 'INITIAL_BASELINE_RESTORED'):
                        if state['installed'] is None and state.get('initial_archive') is not None:
                            self._verify_initial_archive(state)
                        self.adapter.verify_restored(state['recovery_service'])
                    else:
                        dest = self.releases / identity(state['installed'])
                        need(state['manifest']['commit'] == dest.name, 'BASELINE_MANIFEST_MISMATCH')
                        validate(dest, state['manifest'], installed=True)
                        self._attest(dest, state['service'])
                    self._clear_fence(transaction)
            return self._state()

    def _attest(self, dest: Path, snapshot: dict[str, Any]) -> dict[str, Any]:
        evidence = self.adapter.verify(dest, snapshot)
        need(evidence.get('fence_enforced') is True, 'EXECUTION_FENCE_NOT_ATTESTED')
        need(evidence.get('installed') == dest.name, 'INSTALLED_IDENTITY_MISMATCH')
        need('loaded' in evidence and evidence['loaded'] in (dest.name, None), 'LOADED_IDENTITY_MISMATCH')
        need(self._selected() == dest.name, 'CURRENT_POINTER_MISMATCH')
        return evidence

    def _transition(self, old: dict[str, Any], dest: Path, manifest: dict[str, Any]) -> dict[str, Any]:
        if old['installed'] is not None:
            need(old['manifest']['commit'] == old['installed'], 'BASELINE_MANIFEST_MISMATCH')
            validate(self.releases / identity(old['installed']), old['manifest'], installed=True)
        snapshot = self.adapter.snapshot()
        if old['installed'] == dest.name:
            need(old['manifest'] == manifest, 'IMMUTABLE_MANIFEST_MISMATCH')
            self._attest(dest, snapshot)
            return old
        transaction = uuid.uuid4().hex
        pending = {'phase': 'PENDING', 'transaction': transaction, 'target': dest.name,
                   'baseline': old, 'service': snapshot, 'target_manifest': manifest}
        self._record(transaction, 'prepared', pending)
        durable_json(self.journal, pending)
        try:
            self._ensure_fence(transaction)
            self.adapter.quiesce(snapshot)
            self._switch(dest.name)
            self.adapter.select(dest, snapshot)
            validate(dest, manifest, installed=True)
            evidence = self._attest(dest, snapshot)
            result = {'phase': 'COMMITTED', 'installed': dest.name, 'previous': old['installed'],
                      'manifest': manifest, 'previous_manifest': old.get('manifest'),
                      'loaded': evidence['loaded'], 'evidence': evidence,
                      'transaction': transaction, 'service': snapshot}
            if old.get('initial_archive') is not None:
                result['initial_archive'] = old['initial_archive']
            if old.get('initial_absence_snapshot') is not None:
                result['initial_absence_snapshot'] = old['initial_absence_snapshot']
            elif old['installed'] is None and snapshot.get('initial_absence') is True:
                result['initial_absence_snapshot'] = snapshot
            self._record(transaction, 'accepted', result)
            durable_json(self.journal, result)
        except Exception:
            self._recover(pending)
            raise
        # A crash here leaves a committed, fenced release. Recovery attests it
        # again before lifting the fence; it never guesses or starts a job.
        self._clear_fence(transaction)
        return result

    def _baseline(self) -> dict[str, Any]:
        old = self._state()
        need(old['phase'] == 'COMMITTED' and not self._fence_exists(), 'RECOVERY_REQUIRED')
        need(self._selected() == old['installed'], 'CURRENT_JOURNAL_MISMATCH')
        return old

    def _verify_initial_archive(self, state: dict[str, Any]) -> None:
        manifest = state.get('initial_archive')
        need(isinstance(manifest, dict), 'INITIAL_ARCHIVE_REQUIRED')
        validate(self.releases / identity(manifest['commit']), manifest, installed=True)

    def install(self, source: Path, manifest: dict[str, Any], *,
                initial_archive: tuple[Path, dict[str, Any]] | None = None) -> dict[str, Any]:
        with self.locked():
            old = self._baseline()
            if initial_archive is not None:
                archive_source, archive_manifest = initial_archive
                need(archive_manifest['commit'] != manifest['commit'], 'INITIAL_ARCHIVE_IS_TARGET')
                if old.get('initial_archive') is None:
                    need(old['installed'] is None and old['previous'] is None,
                         'INITIAL_ARCHIVE_CANNOT_BE_REPLACED')
                    self._materialize(archive_source, archive_manifest)
                    old = {**old, 'initial_archive': archive_manifest}
                else:
                    need(old['initial_archive'] == archive_manifest, 'INITIAL_ARCHIVE_DRIFT')
                    self._verify_initial_archive(old)
            dest = self._materialize(source, manifest)
            return self._transition(old, dest, manifest)

    def _rollback_initial(self, old: dict[str, Any]) -> dict[str, Any]:
        """Restore the sealed predecessor after the first successful migration."""
        need(old['installed'] is not None and old['previous'] is None, 'NO_PREVIOUS_RELEASE')
        if old.get('initial_archive') is not None:
            self._verify_initial_archive(old)
        else:
            need(old.get('initial_absence_snapshot', {}).get('initial_absence') is True,
                 'INITIAL_ARCHIVE_OR_ABSENCE_PROOF_REQUIRED')
        need(old['manifest']['commit'] == old['installed'], 'BASELINE_MANIFEST_MISMATCH')
        validate(self.releases / identity(old['installed']), old['manifest'], installed=True)
        snapshot = self.adapter.snapshot()
        initial = old.get('initial_absence_snapshot', old['service'])
        target = self.adapter.initial_rollback_snapshot(initial, snapshot)
        transaction = uuid.uuid4().hex
        pending = {'phase': 'PENDING', 'transaction': transaction, 'target': None,
                   'baseline': old, 'service': snapshot, 'target_manifest': None}
        self._record(transaction, 'prepared', pending)
        durable_json(self.journal, pending)
        try:
            self._ensure_fence(transaction)
            self.adapter.quiesce(snapshot)
            self._switch(None)
            self.adapter.restore(target)
            self.adapter.verify_restored(target)
            need(self._selected() is None, 'ROLLBACK_POINTER_MISMATCH')
            result = {'phase': 'COMMITTED', 'installed': None, 'previous': old['installed'],
                      'manifest': None, 'previous_manifest': old['manifest'], 'loaded': None,
                      'transaction': transaction,
                      'last_outcome': 'INITIAL_BASELINE_RESTORED', 'recovery_service': target,
                      'service': target}
            if old.get('initial_archive') is not None:
                result['initial_archive'] = old['initial_archive']
            if old.get('initial_absence_snapshot') is not None:
                result['initial_absence_snapshot'] = old['initial_absence_snapshot']
            self._record(transaction, 'accepted', result)
            durable_json(self.journal, result)
        except Exception:
            self._recover(pending)
            raise
        self._clear_fence(transaction)
        return result

    def rollback(self) -> dict[str, Any]:
        with self.locked():
            old = self._baseline()
            if old['previous'] is None:
                return self._rollback_initial(old)
            dest = self.releases / identity(old['previous'])
            manifest = old['previous_manifest']
            need(manifest['commit'] == dest.name, 'ROLLBACK_MANIFEST_MISMATCH')
            validate(dest, manifest, installed=True)
            return self._transition(old, dest, manifest)

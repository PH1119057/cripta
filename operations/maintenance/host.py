"""Host-only primitives for the independent maintenance installer.

No credentials, shell execution, database access or trading actuator. A root-owned
controller package must be installed by the approved host-management actor first.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import ssl
import stat
import subprocess
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .candidate import API, tree_inventory
from .release_transaction import ReleaseBlocked, need

API_HOST = 'https://api.github.com'
MAX_RESPONSE = 8 * 1024 * 1024
GLOBAL_LOCK = Path('/run/lock/cripta-install-verified-release.lock')
SOURCE = Path('/srv/cripta/source_checkout')
SAFE_ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C', 'LC_ALL': 'C'}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHub:
    """Public repository read-only API over verified TLS, no bearer credential."""

    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
        self.cache: dict[str, dict[str, Any]] = {}

    def __call__(self, path: str) -> dict[str, Any]:
        sha = r'[0-9a-f]{40}'
        endpoint = (r'(?:pulls/[1-9][0-9]*|actions/runs/[1-9][0-9]*'
                    r'(?:/jobs\?per_page=100&filter=latest)?|git/ref/heads/main|'
                    rf'git/(?:commits|blobs)/{sha}|git/trees/{sha}\?recursive=1|'
                    rf'compare/{sha}\.\.\.{sha})')
        need(re.fullmatch(re.escape(API + '/') + endpoint, path) is not None,
             'INVALID_GITHUB_PATH')
        immutable = '/git/trees/' in path or '/git/blobs/' in path or '/git/commits/' in path
        if immutable and path in self.cache:
            return self.cache[path]
        request = urllib.request.Request(API_HOST + path, method='GET', headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'cripta-maintenance/1', 'X-GitHub-Api-Version': '2022-11-28',
        })
        try:
            with self.opener.open(request, timeout=15) as response:
                need(response.status == 200 and response.geturl() == request.full_url,
                     'GITHUB_RESPONSE_IDENTITY')
                raw = response.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as exc:
            raise ReleaseBlocked(f'GITHUB_HTTP_{exc.code}') from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ReleaseBlocked('GITHUB_NETWORK_ERROR') from exc
        need(len(raw) <= MAX_RESPONSE, 'GITHUB_RESPONSE_TOO_LARGE')
        try:
            value = json.loads(raw)
        except (UnicodeError, ValueError) as exc:
            raise ReleaseBlocked('GITHUB_JSON_INVALID') from exc
        need(isinstance(value, dict), 'GITHUB_OBJECT_REQUIRED')
        if immutable:
            self.cache[path] = value
        return value


def protected_directory(path: Path) -> None:
    """No symlink or untrusted ancestor in the privileged controller path."""
    need(path.is_absolute() and path.resolve() == path, 'HOST_PATH_NOT_CANONICAL')
    for directory in (path, *path.parents):
        st = directory.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == st.st_gid == 0
             and not st.st_mode & 0o022, 'HOST_DIRECTORY_NOT_PROTECTED')


def protected_bytes(path: Path, *, immutable: bool = False) -> bytes:
    st = path.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
         and st.st_nlink == 1 and not st.st_mode & 0o022,
         'HOST_FILE_NOT_PROTECTED')
    if immutable:
        need(stat.S_IMODE(st.st_mode) == 0o444, 'CONTROLLER_FILE_NOT_SEALED')
    return path.read_bytes()


def verify_controller(api: GitHub, tree: str, package: Path,
                      paths: tuple[str, ...]) -> None:
    protected_directory(package)
    expected = set(paths)
    actual = set()
    for p in package.rglob('*'):
        need(not p.is_symlink(), 'CONTROLLER_SYMLINK')
        if p.is_dir():
            protected_directory(p)
        else:
            actual.add(p.relative_to(package).as_posix())
    need(actual == expected, 'CONTROLLER_FILE_SET_MISMATCH')
    rows = tree_inventory(api, tree)
    for path in paths:
        data = protected_bytes(package / path, immutable=True)
        git_sha = hashlib.sha1(f'blob {len(data)}\0'.encode() + data,
                               usedforsecurity=False).hexdigest()
        row = rows.get(path, {})
        need(row.get('type') == 'blob' and row.get('mode') == '100644'
             and row.get('size') == len(data) and row.get('sha') == git_sha,
             'CONTROLLER_SOURCE_MISMATCH')


@contextmanager
def global_interlock(manager, path: Path = GLOBAL_LOCK) -> Iterator[None]:
    """Exclude only the actual competing legacy installer during host change."""
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0
             and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600,
             'LEGACY_LOCK_IDENTITY')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ReleaseBlocked('LEGACY_RELEASE_LOCKED') from exc
        # A terminal failed unit is not an active writer. The exclusive
        # installer lock above and exact PID/job checks remain mandatory;
        # never reset the unrelated controller's recorded error to get here.
        state = manager.show('cripta-release-controller.service',
                             ('ActiveState', 'MainPID', 'ControlPID', 'Job'))
        need(state['ActiveState'] in ('inactive', 'failed')
             and state['MainPID'] == state['ControlPID'] == '0'
             and state['Job'] == '', 'LEGACY_CONTROLLER_ACTIVE')
        yield
    finally:
        os.close(fd)


def mirror_identity() -> tuple[str, bool]:
    def git(*args: str) -> str:
        result = subprocess.run(
            ['/usr/sbin/runuser', '-u', 'cripta', '--', '/usr/bin/env',
             'GIT_OPTIONAL_LOCKS=0', '/usr/bin/git', '-C', str(SOURCE), *args],
            check=True, text=True, capture_output=True, timeout=15, env=SAFE_ENV,
        )
        return result.stdout.strip()
    return git('rev-parse', 'HEAD'), not git('status', '--porcelain=v1', '--untracked-files=all')

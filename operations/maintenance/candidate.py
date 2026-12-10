"""Read-only GitHub provenance and bounded maintenance payload preparation.

The caller is the trusted installer, not the service actor. Its API transport
must authenticate to GitHub. This module does not install units, start jobs,
read credentials, or authorize destructive execution.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .release_transaction import identity, need, validate

REPOSITORY = 'PH1119057/cripta'
API = f'/repos/{REPOSITORY}'
SCOPE = '.github/workflows/workstream-boundary.yml'
QUALITY = '.github/workflows/quality.yml'
RAIL = '.github/workflows/maintenance-release-transaction.yml'
ReadAPI = Callable[[str], dict[str, Any]]


@dataclass(frozen=True)
class Component:
    name: str
    # Exact source path -> installed filename. No wildcard exports.
    files: tuple[tuple[str, str], ...]
    workflow: str
    job: str
    contract_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Prepared:
    manifest: dict[str, Any]
    reviewed_main: str


def positive_integer(value: Any) -> bool:
    return type(value) is int and value > 0


def read_run(api: ReadAPI, run_id: int, workflow: str, commit: str,
             event: str, jobs: set[str], pr: dict[str, Any] | None = None) -> None:
    need(positive_integer(run_id), 'INVALID_CI_RUN_ID')
    run = api(f'{API}/actions/runs/{run_id}')
    need(run['id'] == run_id and run['path'] == workflow
         and run['head_sha'] == commit and run['event'] == event
         and run['repository']['full_name'] == REPOSITORY
         and run['head_repository']['full_name'] == REPOSITORY
         and run['status'] == 'completed' and run['conclusion'] == 'success',
         'CI_RUN_NOT_EXACT_SUCCESS')
    if pr is None:
        need(run['head_branch'] == 'main', 'CI_NOT_MAIN_PUSH')
    else:
        # GitHub's pull_request_target run metadata may omit PR associations.
        # The trusted scope workflow itself verifies base main and same-repo
        # PR identity, and checks the exact event head SHA and branch. Never
        # accept a different branch, nonempty mismatching association, or a
        # run outside the lifetime of this merged PR.
        associations = run['pull_requests']
        need(event == 'pull_request_target' and workflow == SCOPE
             and run['head_branch'] == pr['head']['ref']
             and isinstance(associations, list), 'CI_PR_BINDING_MISMATCH')
        need(not associations or any(row['number'] == pr['number']
                 and row['head']['sha'] == commit and row['base']['ref'] == 'main'
                 for row in associations), 'CI_PR_BINDING_MISMATCH')
        try:
            created, started, completed, merged = (
                datetime.fromisoformat(value) for value in
                (pr['created_at'], run['created_at'], run['updated_at'], pr['merged_at']))
            valid_window = (all(x.utcoffset() is not None for x in
                                (created, started, completed, merged))
                            and created <= started <= completed <= merged)
        except (TypeError, ValueError, KeyError):
            valid_window = False
        need(valid_window, 'CI_PR_TIME_WINDOW_MISMATCH')
    results = api(f'{API}/actions/runs/{run_id}/jobs?per_page=100&filter=latest')
    rows = results['jobs']
    need(results['total_count'] == len(rows) and len(rows) == len(jobs)
         and {row['name'] for row in rows} == jobs
         and all(row['status'] == 'completed' and row['conclusion'] == 'success'
                 for row in rows), 'CI_JOBS_NOT_EXACT_SUCCESS')


def verify_commit(api: ReadAPI, component: Component, commit: str,
                  pr_number: int, runs: dict[str, int]) -> tuple[str, str]:
    """Require reviewed merge and exact main-push jobs, not an asserted PASS."""
    identity(commit)
    need(positive_integer(pr_number), 'INVALID_PR_NUMBER')
    pr = api(f'{API}/pulls/{pr_number}')
    head = identity(pr['head']['sha'])
    need(pr['number'] == pr_number and pr['state'] == 'closed' and pr['merged'] is True
         and pr['merge_commit_sha'] == commit and pr['base']['ref'] == 'main'
         and pr['base']['repo']['full_name'] == REPOSITORY
         and pr['head']['repo']['full_name'] == REPOSITORY,
         'CANDIDATE_NOT_REVIEWED_MERGE')
    need(set(runs) == {SCOPE, QUALITY, RAIL, component.workflow}, 'INCOMPLETE_CI_EVIDENCE')
    read_run(api, runs[SCOPE], SCOPE, head, 'pull_request_target', {'scope'}, pr)
    read_run(api, runs[QUALITY], QUALITY, commit, 'push', {'linux-full', 'unix-archive'})
    read_run(api, runs[RAIL], RAIL, commit, 'push', {'transaction'})
    read_run(api, runs[component.workflow], component.workflow, commit, 'push', {component.job})
    tree = commit_tree(api, commit)
    return tree, head


def tree_inventory(api: ReadAPI, tree: str) -> dict[str, dict[str, Any]]:
    result = api(f'{API}/git/trees/{identity(tree)}?recursive=1')
    need(result['sha'] == tree and result['truncated'] is False, 'GIT_TREE_INCOMPLETE')
    rows = {row['path']: row for row in result['tree']}
    need(len(rows) == len(result['tree']), 'GIT_TREE_DUPLICATE_PATH')
    return rows


def reconcile_main(api: ReadAPI, component: Component, commit: str, tree: str) -> str:
    current = identity(api(f'{API}/git/ref/heads/main')['object']['sha'])
    if current == commit:
        return current
    comparison = api(f'{API}/compare/{commit}...{current}')
    need(comparison['merge_base_commit']['sha'] == commit
         and comparison['status'] in ('ahead', 'identical'), 'CANDIDATE_NOT_MAIN_ANCESTOR')
    old = tree_inventory(api, tree)
    new = tree_inventory(api, commit_tree(api, current))
    paths = ({path for path, _ in component.files} | set(component.contract_paths)
             | {SCOPE, QUALITY, RAIL, component.workflow})
    need(all(p in old and p in new and
             (old[p]['sha'], old[p]['mode'], old[p]['type']) ==
             (new[p]['sha'], new[p]['mode'], new[p]['type']) for p in paths),
         'AFFECTED_MAIN_CONTRACT_CHANGED')
    return current


def commit_tree(api: ReadAPI, commit: str) -> str:
    row = api(f'{API}/git/commits/{identity(commit)}')
    need(row['sha'] == commit, 'GIT_COMMIT_MISMATCH')
    return identity(row['tree']['sha'])


def source_files(api: ReadAPI, tree: str, paths: set[str]) -> dict[str, tuple[str, bytes]]:
    rows = [row for path, row in tree_inventory(api, tree).items() if path in paths]
    need(len(rows) == len(paths) and {row['path'] for row in rows} == paths,
         'GIT_PAYLOAD_INCOMPLETE')
    files = {}
    for row in rows:
        need(row['type'] == 'blob' and row['mode'] == '100644', 'GIT_PAYLOAD_NOT_REGULAR')
        sha = identity(row['sha'])
        need(positive_integer(row['size']) and row['size'] <= 1024 * 1024,
             'GIT_PAYLOAD_SIZE_LIMIT')
        blob = api(f'{API}/git/blobs/{sha}')
        need(blob['sha'] == sha and blob['encoding'] == 'base64', 'GIT_BLOB_IDENTITY_MISMATCH')
        data = base64.b64decode(''.join(blob['content'].split()), validate=True)
        header = f'blob {len(data)}\0'.encode()
        actual = hashlib.sha1(header + data, usedforsecurity=False).hexdigest()
        need(actual == sha and blob['size'] == len(data) == row['size'], 'GIT_BLOB_DIGEST_MISMATCH')
        files[row['path']] = (sha, data)
    return files


def prepare(api: ReadAPI, component: Component, commit: str, pr_number: int,
            runs: dict[str, int], stage: Path) -> Prepared:
    """Create an inert candidate; all remote and path checks precede writes."""
    need(re.fullmatch(r'[a-z][a-z0-9_]{0,63}', component.name) is not None,
         'INVALID_COMPONENT')
    mapping = dict(component.files)
    names = list(mapping.values())
    need(len(mapping) == len(component.files) == len(set(names)) and bool(names)
         and all(p.startswith('operations/maintenance/') for p in mapping)
         and all(all(re.fullmatch(r'[A-Za-z0-9_.-]+', part) is not None
                     and part not in ('.', '..', 'SOURCE_PROOF.json')
                     for part in n.split('/')) for n in names)
         and not any(a.startswith(b + '/') for a in names for b in names if a != b),
         'INVALID_COMPONENT_PAYLOAD')
    tree, head = verify_commit(api, component, commit, pr_number, runs)
    main = reconcile_main(api, component, commit, tree)
    source = source_files(api, tree, set(mapping))
    proof = {'repository': REPOSITORY, 'component': component.name, 'commit': commit,
             'tree': tree, 'pr': pr_number, 'pr_head': head, 'runs': runs,
             'source_blobs': {p: sha for p, (sha, _) in source.items()}}
    payload = {mapping[p]: data for p, (_, data) in source.items()}
    payload['SOURCE_PROOF.json'] = (json.dumps(proof, sort_keys=True) + '\n').encode()
    manifest = {'commit': commit, 'files': {name: {
        'sha256': hashlib.sha256(data).hexdigest(), 'mode': 0o444,
        'uid': os.geteuid(), 'gid': os.getegid()} for name, data in payload.items()}}
    need(api(f'{API}/git/ref/heads/main')['object']['sha'] == main, 'CANDIDATE_MAIN_MOVED')
    parent = stage.parent.lstat()
    need(stage.is_absolute() and stage.parent.resolve() == stage.parent
         and stat.S_ISDIR(parent.st_mode) and parent.st_uid == os.geteuid()
         and parent.st_gid == os.getegid() and not parent.st_mode & 0o022,
         'UNTRUSTED_STAGE_PARENT')
    stage.mkdir(mode=0o700)
    for name, data in payload.items():
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        with (stage / name).open('xb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
    validate(stage, manifest, installed=False)
    return Prepared(manifest, main)

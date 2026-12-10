import base64
import hashlib
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from operations.maintenance.candidate import API, QUALITY, RAIL, REPOSITORY, SCOPE, prepare
from operations.maintenance.release_transaction import ReleaseBlocked
from operations.maintenance.storage_retention.binding import (
    FENCE,
    HELPERS,
    LEGACY_FILES,
    LIMITS,
    SERVICE,
    SPEC,
    STATE_MODULES,
    TIMER,
    policy,
    selected_unit,
)

COMMIT = 'a' * 40
HEAD = 'b' * 40
TREE = 'c' * 40
PR = 123
RUNS = {SCOPE: 1, QUALITY: 2, RAIL: 3, SPEC.workflow: 4}


def legacy_service():
    commands = ''.join(f'ExecStart=/usr/bin/python3 -B /usr/local/libexec/{name} '
                       f'--apply --batch-limit {limit}\n'
                       for name, limit in zip(LEGACY_FILES, LIMITS, strict=True))
    return ('[Unit]\nAfter=postgresql@16-main.service\n[Service]\nType=oneshot\n'
            'User=postgres\nGroup=postgres\nProtectSystem=strict\nNoNewPrivileges=true\n'
            + commands + 'TimeoutStartSec=240\n').encode()


@pytest.fixture
def evidence():
    repo = {'full_name': REPOSITORY}
    records = {
        f'{API}/pulls/{PR}': {'number': PR, 'state': 'closed', 'merged': True,
                             'merge_commit_sha': COMMIT,
                             'head': {'sha': HEAD, 'repo': repo, 'ref': 'core/example'},
                             'created_at': '2026-12-06T12:00:00Z',
                             'merged_at': '2026-12-06T12:10:00Z',
                             'base': {'ref': 'main', 'repo': repo}},
        f'{API}/git/ref/heads/main': {'object': {'sha': COMMIT}},
        f'{API}/git/commits/{COMMIT}': {'sha': COMMIT, 'tree': {'sha': TREE}},
    }
    jobs = {SCOPE: ['scope'], QUALITY: ['linux-full', 'unix-archive'],
            RAIL: ['transaction'], SPEC.workflow: [SPEC.job]}
    for path, run in RUNS.items():
        scope = path == SCOPE
        records[f'{API}/actions/runs/{run}'] = {
            'id': run, 'path': path, 'head_sha': HEAD if scope else COMMIT,
            'event': 'pull_request_target' if scope else 'push',
            'head_branch': 'core/example' if scope else 'main',
            'repository': repo, 'head_repository': repo,
            'status': 'completed', 'conclusion': 'success',
            'created_at': '2026-12-06T12:01:00Z',
            'updated_at': '2026-12-06T12:02:00Z',
            'pull_requests': [{'number': PR, 'head': {'sha': HEAD}, 'base': {'ref': 'main'}}],
        }
        records[f'{API}/actions/runs/{run}/jobs?per_page=100&filter=latest'] = {
            'total_count': len(jobs[path]), 'jobs': [
                {'name': name, 'status': 'completed', 'conclusion': 'success'}
                for name in jobs[path]
            ],
        }
    rows = []
    for source, name in SPEC.files:
        if name == SERVICE:
            data = selected_unit(legacy_service())
        elif name == TIMER:
            data = b'[Timer]\nOnActiveSec=30s\n'
        else:
            data = f'# exact {name}\n'.encode()
        sha = hashlib.sha1(f'blob {len(data)}\0'.encode() + data,
                           usedforsecurity=False).hexdigest()
        rows.append({'path': source, 'type': 'blob', 'mode': '100644',
                     'size': len(data), 'sha': sha})
        records[f'{API}/git/blobs/{sha}'] = {
            'sha': sha, 'size': len(data), 'encoding': 'base64',
            'content': base64.b64encode(data).decode(),
        }
    for path in (*SPEC.contract_paths, SCOPE, QUALITY, RAIL, SPEC.workflow):
        rows.append({'path': path, 'type': 'blob', 'mode': '100644', 'sha': TREE})
    records[f'{API}/git/trees/{TREE}?recursive=1'] = {
        'sha': TREE, 'truncated': False, 'tree': rows,
    }
    return records


def test_exact_candidate_and_binding(evidence, tmp_path):
    stage = tmp_path / 'candidate'
    prepared = prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, stage)
    manifest = prepared.manifest
    assert set(manifest['files']) == {n for _, n in SPEC.files} | {'SOURCE_PROOF.json'}
    assert manifest['commit'] == COMMIT
    proof = json.loads((stage / 'SOURCE_PROOF.json').read_text())
    assert proof['tree'] == TREE and proof['pr_head'] == HEAD and proof['runs'] == RUNS
    binding = policy(legacy_service(), b'[Timer]\nOnActiveSec=30s\n', stage)
    assert binding.fence == FENCE
    assert binding.selected_unit.count(b'--apply') == len(HELPERS)
    assert binding.selected_unit.count(b'--batch-limit 15000') == 2
    assert b'--batch-limit 5000' in binding.selected_unit


@pytest.mark.parametrize('fault', ['unmerged', 'pr_sha', 'bad_scope', 'foreign_repo',
                                  'wrong_event', 'wrong_branch', 'failed_job', 'skipped_job',
                                  'partial_jobs', 'wrong_run', 'truncated', 'symlink',
                                  'missing_blob', 'corrupt_blob', 'main_moved'])
def test_reject_before_stage(evidence, tmp_path, fault):
    records = deepcopy(evidence)
    tree = records[f'{API}/git/trees/{TREE}?recursive=1']
    run = records[f'{API}/actions/runs/2']
    jobs = records[f'{API}/actions/runs/2/jobs?per_page=100&filter=latest']
    pr = records[f'{API}/pulls/{PR}']
    scope = records[f'{API}/actions/runs/1']
    if fault == 'unmerged':
        pr['merged'] = False
    elif fault == 'pr_sha':
        pr['merge_commit_sha'] = HEAD
    elif fault == 'bad_scope':
        scope['pull_requests'][0]['number'] += 1
    elif fault == 'foreign_repo':
        run['head_repository'] = {'full_name': 'wrong/repo'}
    elif fault == 'wrong_event':
        run['event'] = 'pull_request'
    elif fault == 'wrong_branch':
        run['head_branch'] = 'core/other'
    elif fault in ('failed_job', 'skipped_job'):
        jobs['jobs'][0]['conclusion'] = 'failure' if fault == 'failed_job' else 'skipped'
    elif fault == 'partial_jobs':
        jobs['total_count'] += 1
    elif fault == 'wrong_run':
        run['head_sha'] = HEAD
    elif fault == 'truncated':
        tree['truncated'] = True
    elif fault == 'symlink':
        tree['tree'][0]['mode'] = '120000'
    elif fault == 'missing_blob':
        tree['tree'].pop(0)
    elif fault == 'corrupt_blob':
        sha = tree['tree'][0]['sha']
        records[f'{API}/git/blobs/{sha}']['content'] = base64.b64encode(b'bad').decode()
    elif fault == 'main_moved':
        records[f'{API}/git/ref/heads/main']['object']['sha'] = HEAD
        records[f'{API}/compare/{COMMIT}...{HEAD}'] = {
            'merge_base_commit': {'sha': HEAD}, 'status': 'diverged',
        }
    stage = tmp_path / 'candidate'
    with pytest.raises(ReleaseBlocked):
        prepare(records.__getitem__, SPEC, COMMIT, PR, RUNS, stage)
    assert not stage.exists()


def test_binding_rejects_batch_limit_drift(evidence, tmp_path):
    stage = tmp_path / 'candidate'
    prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, stage)
    path = stage / SERVICE
    path.write_bytes(path.read_bytes().replace(b'15000', b'50000'))
    with pytest.raises(ReleaseBlocked, match='RETENTION_SERVICE_SEMANTIC_DRIFT'):
        policy(legacy_service(), b'[Timer]\nOnActiveSec=30s\n', stage)


def test_binding_rejects_timer_drift(evidence, tmp_path):
    stage = tmp_path / 'candidate'
    prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, stage)
    with pytest.raises(ReleaseBlocked, match='RETENTION_TIMER_DRIFT'):
        policy(legacy_service(), b'[Timer]\nOnActiveSec=1s\n', stage)


def test_new_main_without_affected_drift(evidence, tmp_path):
    new_main = 'd' * 40
    new_tree = 'e' * 40
    evidence[f'{API}/git/ref/heads/main']['object']['sha'] = new_main
    evidence[f'{API}/compare/{COMMIT}...{new_main}'] = {
        'merge_base_commit': {'sha': COMMIT}, 'status': 'ahead',
    }
    evidence[f'{API}/git/commits/{new_main}'] = {'sha': new_main, 'tree': {'sha': new_tree}}
    evidence[f'{API}/git/trees/{new_tree}?recursive=1'] = deepcopy(
        evidence[f'{API}/git/trees/{TREE}?recursive=1']
    )
    evidence[f'{API}/git/trees/{new_tree}?recursive=1']['sha'] = new_tree
    stage = tmp_path / 'candidate'
    prepared = prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, stage)
    assert prepared.reviewed_main == new_main
    evidence[f'{API}/git/ref/heads/main']['object']['sha'] = COMMIT
    original = prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, tmp_path / 'original')
    assert original.manifest == prepared.manifest
    evidence[f'{API}/git/ref/heads/main']['object']['sha'] = new_main
    evidence[f'{API}/git/trees/{new_tree}?recursive=1']['tree'][0]['sha'] = 'f' * 40
    with pytest.raises(ReleaseBlocked, match='AFFECTED_MAIN_CONTRACT_CHANGED'):
        prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, tmp_path / 'rejected')


def test_empty_association_bound_to_exact_branch_and_window(evidence, tmp_path):
    scope = evidence[f'{API}/actions/runs/1']
    scope['pull_requests'] = []
    assert prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS,
                   tmp_path / 'candidate').reviewed_main == COMMIT


@pytest.mark.parametrize('key,value,reason', [
    ('head_branch', 'maintenance/other', 'CI_PR_BINDING_MISMATCH'),
    ('created_at', '2026-12-06T11:59:59Z', 'CI_PR_TIME_WINDOW_MISMATCH'),
    ('updated_at', '2026-12-06T12:10:01Z', 'CI_PR_TIME_WINDOW_MISMATCH'),
    ('pull_requests', None, 'CI_PR_BINDING_MISMATCH'),
])
def test_empty_association_does_not_weaken_provenance(evidence, tmp_path, key, value, reason):
    scope = evidence[f'{API}/actions/runs/1']
    scope['pull_requests'] = []
    scope[key] = value
    with pytest.raises(ReleaseBlocked, match=reason):
        prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, tmp_path / 'bad')
    assert not (tmp_path / 'bad').exists()

def test_state_libraries_sealed_without_changing_market_schedule(evidence, tmp_path):
    stage = tmp_path / 'candidate'
    prepared = prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, stage)
    assert len(STATE_MODULES) == 17
    assert set(STATE_MODULES) <= set(prepared.manifest['files'])
    assert 'entrypoint.py' not in prepared.manifest['files']
    bound = policy(legacy_service(), b'[Timer]\nOnActiveSec=30s\n', stage)
    assert bound.selected_unit == selected_unit(legacy_service())
    assert all(name.encode() not in bound.selected_unit for name in STATE_MODULES)
    assert bound.selected_unit.count(b'--apply') == 3
    assert bound.timer_unit == b'[Timer]\nOnActiveSec=30s\n'


def test_missing_new_library_blocks_candidate(evidence, tmp_path):
    tree = evidence[f'{API}/git/trees/{TREE}?recursive=1']
    tree['tree'] = [r for r in tree['tree']
                    if not r['path'].endswith('/admission_receipt.py')]
    with pytest.raises(ReleaseBlocked, match='GIT_PAYLOAD_INCOMPLETE'):
        prepare(evidence.__getitem__, SPEC, COMMIT, PR, RUNS, tmp_path / 'candidate')
    assert not (tmp_path / 'candidate').exists()

def test_nested_payload_keeps_exact_git_provenance(evidence, tmp_path):
    nested = replace(SPEC, files=tuple((p, 'package/'+name) for p, name in SPEC.files))
    stage = tmp_path/'nested'
    result = prepare(evidence.__getitem__, nested, COMMIT, PR, RUNS, stage)
    assert set(result.manifest['files']) == {name for _, name in nested.files} | {
        'SOURCE_PROOF.json'}
    assert all((stage/name).is_file() for _, name in nested.files)


@pytest.mark.parametrize('bad', ['../escape', '/escape', 'x//y', 'x/../y', 'SOURCE_PROOF.json/x'])
def test_nested_payload_rejects_unsafe_paths(evidence, tmp_path, bad):
    spec = replace(SPEC, files=((SPEC.files[0][0], bad), *SPEC.files[1:]))
    stage = tmp_path/'invalid'
    with pytest.raises(ReleaseBlocked, match='INVALID_COMPONENT_PAYLOAD'):
        prepare(evidence.__getitem__, spec, COMMIT, PR, RUNS, stage)
    assert not stage.exists()

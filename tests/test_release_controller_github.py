"""Tests for credential-free GitHub evidence used by Release Controller (#288)."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

MODULE = (
    Path(__file__).resolve().parents[1]
    / "operations/infrastructure/release_controller_github.py"
)
spec = importlib.util.spec_from_file_location("release_controller_github", MODULE)
github = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = github
spec.loader.exec_module(github)

TARGET = "a" * 40
TREE = "b" * 40
HEAD = "c" * 40
BASELINE = "d" * 40


def merged_pr(number=290):
    return {
        "number": number,
        "merged_at": "2026-10-31T00:00:00Z",
        "merge_commit_sha": TARGET,
        "base": {"ref": "main"},
        "head": {
            "sha": HEAD,
            "repo": {"full_name": "PH1119057/cripta"},
        },
    }


def fake_get_json(path, params=None):
    del params
    if path == "/commits/main":
        return {"sha": TARGET, "commit": {"tree": {"sha": TREE}}}
    if path == "/rulesets":
        return [{"id": 7, "target": "branch", "enforcement": "active"}]
    if path == "/rulesets/7":
        return {
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"]}},
            "rules": [
                {
                    "type": "required_status_checks",
                    "parameters": {
                        "required_status_checks": [
                            {"context": "scope", "integration_id": 15368}
                        ]
                    },
                }
            ],
        }
    if path == f"/commits/{TARGET}/pulls":
        return [merged_pr()]
    if path == f"/commits/{HEAD}/pulls":
        return [merged_pr()]
    if path == f"/commits/{HEAD}/check-runs":
        return {
            "check_runs": [
                {
                    "id": 200,
                    "name": "scope",
                    "status": "completed",
                    "conclusion": "success",
                    "app": {"id": 15368},
                }
            ]
        }
    if path == "/actions/runs":
        return {
            "workflow_runs": [
                {
                    "id": 300,
                    "name": "quality",
                    "event": "pull_request",
                    "head_sha": HEAD,
                    "status": "completed",
                    "conclusion": "success",
                    "pull_requests": [],
                }
            ]
        }
    raise AssertionError(f"unexpected path {path}")


def test_release_evidence_requires_ruleset_scope_and_quality(monkeypatch):
    monkeypatch.setattr(github, "_get_json", fake_get_json)
    evidence = github.release_evidence(TARGET)
    assert evidence.remote_main == TARGET
    assert evidence.target_tree == TREE
    assert evidence.merged_pr_number == 290
    assert evidence.merged_pr_head == HEAD
    assert evidence.required_checks == {"scope": "success", "quality": "success"}
    assert evidence.ruleset_ids == (7,)


def test_release_evidence_uses_latest_duplicate_ci_evidence(monkeypatch):
    def duplicate_runs(path, params=None):
        value = fake_get_json(path, params)
        if path == f"/commits/{HEAD}/check-runs":
            return {
                "check_runs": [
                    {
                        "id": 201,
                        "name": "scope",
                        "status": "completed",
                        "conclusion": "success",
                        "app": {"id": 15368},
                    },
                    {
                        "id": 199,
                        "name": "scope",
                        "status": "completed",
                        "conclusion": "failure",
                        "app": {"id": 15368},
                    },
                ]
            }
        if path == "/actions/runs":
            return {
                "workflow_runs": [
                    {
                        "id": 301,
                        "name": "quality",
                        "event": "pull_request",
                        "head_sha": HEAD,
                        "status": "completed",
                        "conclusion": "success",
                        "pull_requests": [],
                    },
                    {
                        "id": 299,
                        "name": "quality",
                        "event": "pull_request",
                        "head_sha": HEAD,
                        "status": "completed",
                        "conclusion": "failure",
                        "pull_requests": [],
                    },
                ]
            }
        return value

    monkeypatch.setattr(github, "_get_json", duplicate_runs)
    evidence = github.release_evidence(TARGET)
    assert evidence.required_checks == {"scope": "success", "quality": "success"}


def test_release_evidence_rejects_newest_failed_required_check(monkeypatch):
    def latest_failed(path, params=None):
        value = fake_get_json(path, params)
        if path == f"/commits/{HEAD}/check-runs":
            return {
                "check_runs": [
                    {
                        "id": 200,
                        "name": "scope",
                        "status": "completed",
                        "conclusion": "success",
                        "app": {"id": 15368},
                    },
                    {
                        "id": 202,
                        "name": "scope",
                        "status": "completed",
                        "conclusion": "failure",
                        "app": {"id": 15368},
                    },
                ]
            }
        return value

    monkeypatch.setattr(github, "_get_json", latest_failed)
    with pytest.raises(
        github.GitHubEvidenceError,
        match="REQUIRED_CHECK_NOT_PASS:scope",
    ):
        github.release_evidence(TARGET)


def test_release_evidence_rejects_newest_failed_quality_workflow(monkeypatch):
    def latest_failed(path, params=None):
        value = fake_get_json(path, params)
        if path == "/actions/runs":
            return {
                "workflow_runs": [
                    {
                        "id": 300,
                        "name": "quality",
                        "event": "pull_request",
                        "head_sha": HEAD,
                        "status": "completed",
                        "conclusion": "success",
                        "pull_requests": [],
                    },
                    {
                        "id": 302,
                        "name": "quality",
                        "event": "pull_request",
                        "head_sha": HEAD,
                        "status": "completed",
                        "conclusion": "failure",
                        "pull_requests": [],
                    },
                ]
            }
        return value

    monkeypatch.setattr(github, "_get_json", latest_failed)
    with pytest.raises(github.GitHubEvidenceError, match="QUALITY_WORKFLOW_NOT_PASS"):
        github.release_evidence(TARGET)


def test_release_evidence_rejects_reused_pr_head(monkeypatch):
    def reused(path, params=None):
        value = fake_get_json(path, params)
        if path == f"/commits/{HEAD}/pulls":
            return [merged_pr(290), merged_pr(291)]
        return value

    monkeypatch.setattr(github, "_get_json", reused)
    with pytest.raises(github.GitHubEvidenceError, match="PR_HEAD_REUSED"):
        github.release_evidence(TARGET)


def test_release_evidence_rejects_missing_scope_enforcement(monkeypatch):
    def no_scope(path, params=None):
        value = fake_get_json(path, params)
        if path == "/rulesets/7":
            return {
                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"]}},
                "rules": [],
            }
        return value

    monkeypatch.setattr(github, "_get_json", no_scope)
    with pytest.raises(
        github.GitHubEvidenceError,
        match="SCOPE_NOT_REQUIRED_BY_RULESET",
    ):
        github.release_evidence(TARGET)



def test_source_can_fast_forward_uses_canonical_compare(monkeypatch):
    source = "e" * 40

    def compare_json(path, params=None):
        del params
        assert path == f"/compare/{source}...{TARGET}"
        return {
            "status": "ahead",
            "merge_base_commit": {"sha": source},
            "base_commit": {"sha": source},
            "behind_by": 0,
        }

    monkeypatch.setattr(github, "_get_json", compare_json)
    assert github.source_can_fast_forward(source, TARGET) is True


def test_source_can_fast_forward_rejects_diverged_history(monkeypatch):
    source = "e" * 40

    def compare_json(path, params=None):
        del params
        assert path == f"/compare/{source}...{TARGET}"
        return {
            "status": "diverged",
            "merge_base_commit": {"sha": "f" * 40},
            "base_commit": {"sha": source},
            "behind_by": 1,
        }

    monkeypatch.setattr(github, "_get_json", compare_json)
    assert github.source_can_fast_forward(source, TARGET) is False


def test_verified_source_ancestor_accepts_sealed_generation_before_admitted_pin():
    sealed = "a" * 40
    admitted = "b" * 40
    current = "c" * 40
    bases = {
        (sealed, admitted): sealed,
        (admitted, current): admitted,
        (sealed, current): sealed,
    }

    def git_reader(command, ancestor, descendant):
        assert command == "merge-base"
        return bases.get((ancestor, descendant), "0" * 40)

    assert github.verified_source_ancestor(sealed, admitted,
                                          git_reader=git_reader)
    assert github.verified_source_ancestor(admitted, current,
                                          git_reader=git_reader)
    assert github.verified_source_ancestor(sealed, current,
                                          git_reader=git_reader)
    assert not github.verified_source_ancestor(admitted, sealed,
                                               git_reader=git_reader)


def test_approval_candidates_use_only_owner_ledger_comments(monkeypatch):
    request = {
        "repository": "PH1119057/cripta",
        "purpose": "EXACT_VERIFIED_SOURCE_RELEASE",
        "target_commit": TARGET,
        "expected_baseline": BASELINE,
        "nonce": "nonce_00000000000000000001",
        "expires_at": 1793405700,
    }
    body = github.APPROVAL_PREFIX + json.dumps(request, separators=(",", ":"))

    def approval_json(path, params=None):
        del params
        if path == "/issues/291":
            return {"state": "open", "user": {"login": "PH1119057"}}
        if path == "/issues/291/comments":
            return [
                {
                    "id": 1,
                    "html_url": "https://github.com/PH1119057/cripta/issues/291#issuecomment-1",
                    "user": {"login": "outsider"},
                    "author_association": "NONE",
                    "body": body,
                    "created_at": "2026-10-31T00:00:00Z",
                    "updated_at": "2026-10-31T00:00:00Z",
                },
                {
                    "id": 2,
                    "html_url": "https://github.com/PH1119057/cripta/issues/291#issuecomment-2",
                    "user": {"login": "PH1119057"},
                    "author_association": "OWNER",
                    "body": body,
                    "created_at": "2026-10-31T00:01:00Z",
                    "updated_at": "2026-10-31T00:01:00Z",
                },
            ]
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(github, "_get_json", approval_json)
    approvals = github.approval_candidates(target=TARGET, baseline=BASELINE)
    assert len(approvals) == 1
    assert approvals[0].comment_id == 2
    assert approvals[0].actor == "PH1119057"
    assert approvals[0].unedited is True


def test_approval_candidates_mark_edited_owner_comment(monkeypatch):
    request = {
        "target_commit": TARGET,
        "expected_baseline": BASELINE,
    }

    def approval_json(path, params=None):
        del params
        if path == "/issues/291":
            return {"state": "open", "user": {"login": "PH1119057"}}
        if path == "/issues/291/comments":
            return [
                {
                    "id": 3,
                    "html_url": "https://github.com/example",
                    "user": {"login": "PH1119057"},
                    "author_association": "OWNER",
                    "body": github.APPROVAL_PREFIX + json.dumps(request),
                    "created_at": "2026-10-31T00:00:00Z",
                    "updated_at": "2026-10-31T00:00:01Z",
                }
            ]
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(github, "_get_json", approval_json)
    approvals = github.approval_candidates(target=TARGET, baseline=BASELINE)
    assert len(approvals) == 1
    assert approvals[0].unedited is False


def test_approval_candidates_can_filter_dashboard_purpose(monkeypatch):
    dashboard_request = {
        "repository": "PH1119057/cripta",
        "purpose": "DASHBOARD_PRESENTATION_RELEASE",
        "target_commit": TARGET,
        "expected_baseline": BASELINE,
        "nonce": "nonce_00000000000000000009",
        "expires_at": 1793405700,
    }
    full_request = {**dashboard_request, "purpose": "EXACT_VERIFIED_SOURCE_RELEASE"}
    full_request["nonce"] = "nonce_00000000000000000008"

    def approval_json(path, params=None):
        del params
        if path == "/issues/291":
            return {"state": "open", "user": {"login": "PH1119057"}}
        if path == "/issues/291/comments":
            def row(comment_id, request):
                return {
                    "id": comment_id,
                    "html_url": f"https://github.com/example/{comment_id}",
                    "user": {"login": "PH1119057"},
                    "author_association": "OWNER",
                    "body": github.APPROVAL_PREFIX + json.dumps(request),
                    "created_at": "2026-10-31T00:00:00Z",
                    "updated_at": "2026-10-31T00:00:00Z",
                }
            return [row(8, full_request), row(9, dashboard_request)]
        raise AssertionError(path)

    monkeypatch.setattr(github, "_get_json", approval_json)
    approvals = github.approval_candidates(
        target=TARGET,
        baseline=BASELINE,
        purpose="DASHBOARD_PRESENTATION_RELEASE",
    )
    assert [item.comment_id for item in approvals] == [9]
    assert approvals[0].request["purpose"] == "DASHBOARD_PRESENTATION_RELEASE"

def _maintenance_comparison(files):
    return {
        "status": "ahead", "base_commit": {"sha": TARGET},
        "merge_base_commit": {"sha": TARGET}, "behind_by": 0,
        "total_commits": 1, "commits": [{"sha": HEAD}], "files": files,
    }


def test_pinned_component_admits_independent_maintenance_compare(monkeypatch):
    value = _maintenance_comparison([
        {"status": "modified", "filename": "operations/maintenance/host.py"},
        {"status": "renamed", "filename": "tests/maintenance/test_new.py",
         "previous_filename": "tests/maintenance/test_old.py"},
    ])
    monkeypatch.setattr(github, "_get_json", lambda *_a: value)
    assert github.component_maintenance_advance(TARGET, HEAD) == (
        "operations/maintenance/host.py", "tests/maintenance/test_new.py",
        "tests/maintenance/test_old.py",
    )


@pytest.mark.parametrize("files", [
    [{"status": "modified", "filename": "operations/infrastructure/install_verified_release.sh"}],
    [{"status": "modified", "filename": "docs/DEVELOPMENT_RELEASE_RULES_RU.md"}],
    [{"status": "modified", "filename": "research/server/connectivity/safety_observer.py"}],
    [{"status": "renamed", "filename": "operations/maintenance/host.py",
      "previous_filename": "src/bybit_workbench/execution.py"}],
    [{"status": "modified", "filename": "operations/maintenance/../unsafe.py"}],
    [{"status": "modified", "filename": "operations/maintenance/"}],
])
def test_pinned_component_rejects_shared_contract_or_cross_owner_rename(monkeypatch, files):
    monkeypatch.setattr(github, "_get_json", lambda *_a: _maintenance_comparison(files))
    with pytest.raises(github.GitHubEvidenceError, match="COMPONENT_SOURCE_OVERLAP"):
        github.component_maintenance_advance(TARGET, HEAD)


def test_pinned_component_compare_rejects_truncated_and_divergent(monkeypatch):
    row = {"status": "modified", "filename": "operations/maintenance/host.py"}
    for override in ({"files": [row] * 300}, {"total_commits": 101},
                     {"behind_by": 1}, {"commits": [{"sha": BASELINE}]}):
        value = {**_maintenance_comparison([row]), **override}
        monkeypatch.setattr(github, "_get_json", lambda *_a, value=value: value)
        with pytest.raises(github.GitHubEvidenceError, match="COMPONENT_COMPARE_INCOMPLETE"):
            github.component_maintenance_advance(TARGET, HEAD)


def test_maintenance_workflow_name_and_control_char_boundary(monkeypatch):
    row = {"status": "added", "filename": ".github/workflows/maintenance-test.yml"}
    monkeypatch.setattr(github, "_get_json", lambda *_a: _maintenance_comparison([row]))
    assert github.component_maintenance_advance(TARGET, HEAD) == (row["filename"],)
    for path in ("operations/maintenance/a\nb.py", "operations/maintenance/a\\b.py",
                 "operations/maintenance/a\x00b.py", ".github/workflows/quality.yml"):
        monkeypatch.setattr(github, "_get_json", lambda *_a, path=path: _maintenance_comparison([
            {"status": "modified", "filename": path},
        ]))
        with pytest.raises(github.GitHubEvidenceError, match="COMPONENT_SOURCE_OVERLAP"):
            github.component_maintenance_advance(TARGET, HEAD)



def test_auth_get_uses_distinct_non_secret_ledger_identity(tmp_path, monkeypatch):
    # An artificial credential, never a real GitHub token.
    dummy = "github_pat_" + "A" * 40
    monkeypatch.setattr(github, "_read_github_pat", lambda: dummy)
    ledger = github.OperationLedger(tmp_path / "operations.sqlite3")
    github.configure_operation_ledger(ledger)
    seen = []
    def read(path, params=None, *, observe=None, read_pat=None):
        seen.append((path, read_pat))
        observe(github.ToolResult(http_status=200, host_reached="YES",
                                  request_id="abc", returncode=0, output_valid=True))
        return {"sha": TARGET}
    monkeypatch.setattr(github, "_get_json_http", read)
    try:
        assert github._get_json("/commits/main") == {"sha": TARGET}
        assert seen == [("/commits/main", dummy)]
        payload = {"method": "GET", "path": "/commits/main", "params": {}}
        operation = github.OperationSpec(
            logical_id="github-auth-get:" + github.safe_payload_hash(payload),
            tool="urllib.request.urlopen", surface="github-public-api",
            actor="root:github-read-only", transport="https", encoding="json",
            credential_ref="release-controller-pat", side_effect="READ_ONLY", payload=payload,
        )
        assert github._authenticated_github_get(operation)
        assert not github._public_github_get(operation)
        assert ledger.state(operation)["result"] == "COMPLETED"
        assert dummy.encode() not in ledger.path.read_bytes()
    finally:
        github.configure_operation_ledger(None)


def test_auth_get_does_not_fall_back_on_failure(monkeypatch):
    dummy = "github_pat_" + "A" * 40
    monkeypatch.setattr(github, "_read_github_pat", lambda: dummy)
    calls = []
    def read(path, params=None, *, read_pat=None):
        calls.append(read_pat)
        raise github.GitHubEvidenceError("GITHUB_HTTP_401")
    monkeypatch.setattr(github, "_get_json_http", read)
    with pytest.raises(github.GitHubEvidenceError, match="GITHUB_HTTP_401"):
        github._get_json("/commits/main")
    assert calls == [dummy]


def test_credential_invalid_permissions_and_symlink(tmp_path, monkeypatch):
    # No root-owned test file required: a group-readable secret is always rejected.
    path = tmp_path / "read.pat"
    monkeypatch.setattr(github, "_GITHUB_PAT", path)
    assert github._read_github_pat() is None
    path.write_text("github_pat_" + "A" * 40)
    path.chmod(0o644)
    with pytest.raises(github.GitHubEvidenceError, match="GITHUB_READ_CREDENTIAL_PERMISSIONS"):
        github._read_github_pat()
    path.unlink()
    path.symlink_to(tmp_path / "absent")
    with pytest.raises(github.GitHubEvidenceError, match="GITHUB_READ_CREDENTIAL_PERMISSIONS"):
        github._read_github_pat()


# RC2: operational admission may reuse an exact previously reviewed publication.
def _published_fixture(monkeypatch):
    current = "e" * 40
    current_tree = "f" * 40
    main_runs = [{
        "id": 400, "name": "quality", "event": "push",
        "head_sha": TARGET, "head_branch": "main",
        "status": "completed", "conclusion": "success",
    }]
    trees = {TARGET: TREE, HEAD: TREE}
    compare = {
        "status": "ahead", "base_commit": {"sha": TARGET},
        "merge_base_commit": {"sha": TARGET}, "behind_by": 0,
    }
    def get(path, params=None):
        if path == "/commits/main":
            return {"sha": current, "commit": {"tree": {"sha": current_tree}}}
        if path == f"/compare/{TARGET}...{current}":
            return compare
        for commit, tree in trees.items():
            if path == f"/commits/{commit}":
                return {"sha": commit, "commit": {"tree": {"sha": tree}}}
        if path == "/actions/runs" and (params or {}).get("event") == "push":
            return {"workflow_runs": main_runs}
        return fake_get_json(path, params)
    monkeypatch.setattr(github, "_get_json", get)
    return current, current_tree, trees, compare, main_runs


def test_publication_reuses_old_exact_review_without_new_ci(monkeypatch):
    current, current_tree, _, _, _ = _published_fixture(monkeypatch)
    evidence = github.published_release_evidence(TARGET)
    assert evidence.publication_commit == TARGET
    assert evidence.publication_tree == TREE
    assert evidence.reviewed_main == current
    assert evidence.reviewed_main_tree == current_tree
    assert evidence.merged_pr_head == HEAD
    assert evidence.required_checks == {"scope": "success", "quality": "success"}
    assert evidence.main_quality_run_id == 400
    # The legacy rail must retain its exact-current-main behavior.
    with pytest.raises(github.GitHubEvidenceError, match="TARGET_NOT_CURRENT_MAIN"):
        github.release_evidence(TARGET)


def test_publication_accepts_immutable_ancestor_of_merged_pr(monkeypatch):
    publication = "1" * 40
    publication_tree = "2" * 40
    head = "3" * 40
    merge = "4" * 40
    current = "5" * 40
    current_tree = "6" * 40
    pr = {
        "number": 1162,
        "merged_at": "2026-12-15T00:58:05Z",
        "merge_commit_sha": merge,
        "base": {"ref": "main"},
        "head": {"sha": head, "repo": {"full_name": github.REPOSITORY}},
    }
    comparisons = {
        (publication, current): True,
        (publication, head): True,
        (merge, current): True,
    }

    def get(path, params=None):
        del params
        if path == "/commits/main":
            return {"sha": current, "commit": {"tree": {"sha": current_tree}}}
        if path == f"/commits/{publication}":
            return {"sha": publication, "commit": {"tree": {"sha": publication_tree}}}
        if path in (f"/commits/{publication}/pulls", f"/commits/{head}/pulls"):
            return [pr]
        if path == "/actions/runs":
            return {"workflow_runs": [{
                "id": 400, "name": "quality", "event": "push",
                "head_sha": merge, "head_branch": "main",
                "status": "completed", "conclusion": "success",
            }]}
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(github, "_get_json", get)
    monkeypatch.setattr(
        github, "_required_status_checks", lambda: ({"scope": None}, (7,)),
    )
    monkeypatch.setattr(github, "_status_checks", lambda **_: {
        "scope": "success", "quality": "success",
    })
    monkeypatch.setattr(github, "source_can_fast_forward",
                        lambda source, target: comparisons[(source, target)])

    evidence = github.published_release_evidence(publication)

    assert evidence.publication_commit == publication
    assert evidence.publication_tree == publication_tree
    assert evidence.reviewed_main == current
    assert evidence.reviewed_main_tree == current_tree
    assert evidence.merged_pr_number == 1162
    assert evidence.merged_pr_head == head
    assert evidence.main_quality_run_id == 400


def test_publication_rejects_nonancestor(monkeypatch):
    _, _, _, compare, _ = _published_fixture(monkeypatch)
    compare["status"] = "diverged"
    with pytest.raises(github.GitHubEvidenceError, match="PUBLICATION_NOT_ON_MAIN"):
        github.published_release_evidence(TARGET)


def test_publication_rejects_unreviewed_merged_tree(monkeypatch):
    _, _, trees, _, _ = _published_fixture(monkeypatch)
    trees[HEAD] = "1" * 40
    with pytest.raises(github.GitHubEvidenceError, match="PUBLICATION_REVIEWED_TREE_DRIFT"):
        github.published_release_evidence(TARGET)


@pytest.mark.parametrize("state, conclusion", [
    ("queued", None), ("completed", "failure"), ("completed", "cancelled"),
])
def test_publication_requires_latest_main_quality(monkeypatch, state, conclusion):
    _, _, _, _, runs = _published_fixture(monkeypatch)
    runs.append({**runs[0], "id": 401, "status": state, "conclusion": conclusion})
    with pytest.raises(github.GitHubEvidenceError, match="PUBLICATION_MAIN_QUALITY_NOT_PASS"):
        github.published_release_evidence(TARGET)


def test_publication_rejects_wrong_push_branch(monkeypatch):
    _, _, _, _, runs = _published_fixture(monkeypatch)
    runs[0]["head_branch"] = "core/not-main"
    with pytest.raises(github.GitHubEvidenceError, match="PUBLICATION_MAIN_QUALITY_MISSING"):
        github.published_release_evidence(TARGET)


def test_publication_rejects_missing_main_quality(monkeypatch):
    _, _, _, _, runs = _published_fixture(monkeypatch)
    runs.clear()
    with pytest.raises(github.GitHubEvidenceError, match="PUBLICATION_MAIN_QUALITY_MISSING"):
        github.published_release_evidence(TARGET)


def test_publication_rejects_main_move_during_evidence(monkeypatch):
    current, current_tree, _, _, _ = _published_fixture(monkeypatch)
    observations = iter([(current, current_tree), ("2" * 40, "3" * 40)])
    monkeypatch.setattr(github, "current_main", lambda: next(observations))
    with pytest.raises(github.GitHubEvidenceError, match="PUBLICATION_MAIN_MOVED_DURING_VERIFY"):
        github.published_release_evidence(TARGET)


def test_job_independent_research_advance_keeps_pinned_runtime(monkeypatch):
    rows = [
        {"status": "modified", "filename": "research/microstructure/report.md"},
        {"status": "renamed", "filename": "tests/research/test_new.py",
         "previous_filename": "tests/research/test_old.py"},
    ]
    monkeypatch.setattr(github, "_get_json", lambda *_a: _maintenance_comparison(rows))
    assert github.component_job_advance(TARGET, HEAD) == (
        "research/microstructure/report.md", "tests/research/test_new.py",
        "tests/research/test_old.py",
    )
    with pytest.raises(github.GitHubEvidenceError, match="COMPONENT_SOURCE_OVERLAP"):
        github.component_maintenance_advance(TARGET, HEAD)


@pytest.mark.parametrize("path", [
    "docs/SECURITY.md", "operations/infrastructure/component_release_catalogue.json",
    "research/server/connectivity/safety_observer.py", "src/bybit_workbench/execution.py",
    ".github/workflows/quality.yml", "uv.lock",
])
def test_job_source_advance_rejects_policy_revocation_and_executable_overlap(monkeypatch, path):
    rows = [{"status": "modified", "filename": path}]
    monkeypatch.setattr(github, "_get_json", lambda *_a: _maintenance_comparison(rows))
    with pytest.raises(github.GitHubEvidenceError, match="COMPONENT_SOURCE_OVERLAP"):
        github.component_job_advance(TARGET, HEAD)

class _ReadRetryClock:
    def __init__(self):
        self.ns = 100_000_000_000
        self.delays = []

    def now(self):
        return self.ns

    def sleep(self, seconds):
        self.delays.append(seconds)
        self.ns += int(seconds * 1e9)


@pytest.fixture
def read_retry_ledger(tmp_path, monkeypatch):
    clock = _ReadRetryClock()
    ledger = github.OperationLedger(tmp_path / "transport.sqlite3", clock=clock.now)
    payload = {"method": "GET", "path": "/commits/main", "params": {}}
    op = github.OperationSpec(
        logical_id="github-auth-get:" + github.safe_payload_hash(payload),
        tool="urllib.request.urlopen", surface="github-public-api",
        actor="root:github-read-only", transport="https", encoding="json",
        credential_ref="release-controller-pat", side_effect="READ_ONLY", payload=payload,
    )
    monkeypatch.setattr(github, "_read_github_pat", lambda: "github_pat_" + "A" * 40)
    monkeypatch.setattr(github.time, "sleep", clock.sleep)
    github.configure_operation_ledger(ledger)
    try:
        yield ledger, op, clock
    finally:
        github.configure_operation_ledger(None)


def _fake_read_network(monkeypatch, failures):
    calls = []

    def read(path, params=None, *, observe=None, read_pat=None):
        calls.append((path, params, read_pat is not None))
        if len(calls) <= failures:
            observe(github.ToolResult(code="network_error"))
            raise github.GitHubEvidenceError("GITHUB_NETWORK_ERROR")
        observe(github.ToolResult(http_status=200, returncode=0, output_valid=True,
                                  host_reached="YES", request_id="fresh-read"))
        return {"sha": TARGET, "commit": {"tree": {"sha": TREE}}}

    monkeypatch.setattr(github, "_get_json_http", read)
    return calls


def test_exact_read_transport_failure_recovers_without_new_job(read_retry_ledger, monkeypatch):
    ledger, op, clock = read_retry_ledger
    calls = _fake_read_network(monkeypatch, 1)
    assert github.current_main() == (TARGET, TREE)
    assert calls == [("/commits/main", None, True)] * 2
    assert clock.delays == [10]
    old, new = ledger.history(op)
    assert old["observed_result"] == "OUTCOME_UNKNOWN"
    assert old["result"] == "TOOL_TRANSIENT"
    assert old["host_reached"] == "UNKNOWN"
    assert old["reconciliation_sha256"]
    assert old["provider_code"] == "network_error"
    assert new["result"] == "COMPLETED"
    assert new["attempt"] == 2


def test_exact_legacy_read_failure_resumes_only_after_valid_prior_read(
    read_retry_ledger, monkeypatch,
):
    ledger, op, clock = read_retry_ledger
    calls = _fake_read_network(monkeypatch, 0)
    assert github.current_main() == (TARGET, TREE)
    ticket = ledger.begin(op, fresh_read=True)
    record = ledger.finish(op, ticket["attempt"], github.ToolResult(code="network_error"))
    # Reproduce the pre-fix on-disk record in the temporary test ledger.
    with ledger._transaction() as db:
        record.pop("provider_code")
        ledger._store(db, record)
    assert github.current_main() == (TARGET, TREE)
    assert clock.delays == [10]
    assert len(calls) == 2
    assert [row["attempt"] for row in ledger.history(op)] == [1, 2, 3]


def test_exact_read_transport_retries_are_bounded(read_retry_ledger, monkeypatch):
    ledger, op, clock = read_retry_ledger
    calls = _fake_read_network(monkeypatch, 100)
    with pytest.raises(github.GitHubEvidenceError, match="GITHUB_NETWORK_ERROR"):
        github.current_main()
    assert len(calls) == 6
    assert clock.delays == [10, 30, 60, 120, 300]
    assert ledger.state(op)["retry_budget_remaining"]["transient"] == 0
    with pytest.raises(github.OperationDenied, match="OPERATION_REQUIRES_RECONCILIATION_OR_REPAIR"):
        github.current_main()
    assert len(calls) == 6


def test_read_only_application_failure_allows_fresh_observation(read_retry_ledger):
    ledger, op, _clock = read_retry_ledger
    ticket = ledger.begin(op, fresh_read=True)
    ledger.finish(
        op, ticket["attempt"],
        github.ToolResult(returncode=1, host_reached="YES"),
    )

    next_ticket = ledger.begin(op, fresh_read=True)

    assert next_ticket["attempt"] == 2
    assert next_ticket["result"] == "OUTCOME_UNKNOWN"
    assert ledger.state(op)["result"] == "OUTCOME_UNKNOWN"


def test_exact_read_backoff_survives_interruption(read_retry_ledger, monkeypatch):
    ledger, op, clock = read_retry_ledger
    calls = _fake_read_network(monkeypatch, 0)
    ticket = ledger.begin(op)
    ledger.finish(op, ticket["attempt"], github.ToolResult(code="network_error"))
    assert ledger.github_read_transport_retry(op) == 10
    clock.ns += 3_000_000_000
    assert github.current_main() == (TARGET, TREE)
    assert clock.delays == [7]
    assert len(calls) == 1


@pytest.mark.parametrize("kind", ["inflight", "internal", "denied", "legacy_no_prior", "mutation"])
def test_read_transport_recovery_preserves_other_blocks(read_retry_ledger, monkeypatch, kind):
    from dataclasses import replace

    ledger, op, clock = read_retry_ledger
    calls = _fake_read_network(monkeypatch, 0)
    if kind == "mutation":
        op = replace(op, side_effect="MUTATION")
    ticket = ledger.begin(op)
    if kind != "inflight":
        response = {
            "internal": github.ToolResult(code="internal_error"),
            "denied": github.ToolResult(http_status=403, host_reached="YES"),
        }.get(kind, github.ToolResult(code="network_error"))
        record = ledger.finish(op, ticket["attempt"], response)
        if kind == "legacy_no_prior":
            with ledger._transaction() as db:
                record.pop("provider_code")
                ledger._store(db, record)
    before = ledger.state(op)
    assert ledger.github_read_transport_retry(op) is None
    assert ledger.state(op) == before
    assert not calls and not clock.delays

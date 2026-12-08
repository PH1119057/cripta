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

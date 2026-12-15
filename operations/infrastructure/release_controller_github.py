"""Public GitHub evidence collector for bounded Release Controller (#288).

The canonical repository is public. An optional root-only, fine-grained
read credential raises the API quota without granting deployment authority.
The collector never writes to GitHub. Authentication does not replace any
source, CI, release authorization or operation-ledger gate.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

REPOSITORY = "PH1119057/cripta"
OWNER_LOGIN = "PH1119057"
APPROVAL_ISSUE = 291
API_ROOT = f"https://api.github.com/repos/{REPOSITORY}"
APPROVAL_PREFIX = "CRIPTA_RELEASE_REQUEST_V1\n"
SHA = re.compile(r"[0-9a-f]{40}\Z")
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_PAGES = 20
_GITHUB_PAT = Path("/etc/cripta/release-controller-github.pat")


class GitHubEvidenceError(RuntimeError):
    """Fail-closed public GitHub evidence failure."""


@dataclass(frozen=True, slots=True)
class ApprovalEvidence:
    request: dict[str, Any]
    actor: str
    created_at: datetime
    unedited: bool
    comment_id: int
    html_url: str


@dataclass(frozen=True, slots=True)
class ReleaseEvidence:
    remote_main: str
    target_tree: str
    merged_pr_number: int
    merged_pr_head: str
    required_checks: dict[str, str]
    ruleset_ids: tuple[int, ...]


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise GitHubEvidenceError("GITHUB_TIME_INVALID")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise GitHubEvidenceError("GITHUB_TIME_INVALID") from exc
    if parsed.tzinfo is None:
        raise GitHubEvidenceError("GITHUB_TIME_INVALID")
    return parsed.astimezone(UTC)


def _github_headers(headers: Any) -> tuple[str | None, float, str]:
    if headers is None:
        return None, 0, ""
    request_id = headers.get("X-GitHub-Request-Id")
    retry_after = headers.get("Retry-After")
    delay = 0.0
    if retry_after is not None:
        try:
            delay = float(retry_after)
        except (TypeError, ValueError):
            try:
                at = parsedate_to_datetime(retry_after)
                delay = (at - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = 0
        if not math.isfinite(delay):
            delay = 0
    code = "rate_limit_error" if headers.get("X-RateLimit-Remaining") == "0" else ""
    if code:
        reset = headers.get("X-RateLimit-Reset")
        if isinstance(reset, str) and re.fullmatch(r"[0-9]{1,12}", reset):
            delay = max(delay, int(reset) - time.time() + 1)
    return request_id, max(0, delay), code


def _github_http_error(exc: urllib.error.HTTPError) -> ToolResult:
    """Classify provider quota exhaustion without persisting the raw error body."""
    request_id, delay, code = _github_headers(exc.headers)
    if exc.code in (403, 429) and request_id:
        try:
            raw = exc.read(8193)
            body = json.loads(raw) if len(raw) <= 8192 else {}
            message = body.get("message", "") if isinstance(body, dict) else ""
        except (OSError, ValueError, UnicodeError):
            message = ""
        if isinstance(message, str):
            normalized = message.lower()
            if code == "rate_limit_error" and normalized.startswith("api rate limit exceeded"):
                reset = exc.headers.get("X-RateLimit-Reset") if exc.headers is not None else None
                if isinstance(reset, str) and re.fullmatch(r"[0-9]{1,12}", reset):
                    code = "github_primary_rate_limit"
            elif "secondary rate limit" in normalized:
                code = "github_secondary_rate_limit"
                delay = max(delay, 60.0)
    return ToolResult(
        http_status=exc.code, host_reached="YES", request_id=request_id,
        retry_after_seconds=delay, code=code,
    )


def _read_github_pat() -> str | None:
    """Fixed root-only secret source; no environment, CLI, Git or ledger secret."""
    try:
        parent = _GITHUB_PAT.parent.lstat()
        info = _GITHUB_PAT.lstat()
    except FileNotFoundError:
        # Legacy unprovisioned installation; never fall back after an HTTP
        # error or after a malformed/insecure credential has been found.
        return None
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
            or parent.st_mode & 0o022 or _GITHUB_PAT.parent.resolve() != _GITHUB_PAT.parent
            or not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or not 0 < info.st_size <= 512):
        raise GitHubEvidenceError("GITHUB_READ_CREDENTIAL_PERMISSIONS")
    try:
        fd = os.open(_GITHUB_PAT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if ((opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
                    or not stat.S_ISREG(opened.st_mode) or opened.st_uid != 0
                    or opened.st_gid != 0 or stat.S_IMODE(opened.st_mode) != 0o600
                    or opened.st_nlink != 1):
                raise GitHubEvidenceError("GITHUB_READ_CREDENTIAL_PERMISSIONS")
            raw = handle.read(513)
        value = raw.decode("ascii").removesuffix("\n")
    except (OSError, UnicodeError):
        raise GitHubEvidenceError("GITHUB_READ_CREDENTIAL_UNAVAILABLE") from None
    if re.fullmatch(r"github_pat_[A-Za-z0-9_]{20,490}", value) is None:
        raise GitHubEvidenceError("GITHUB_READ_CREDENTIAL_FORMAT")
    return value


class _NoAuthenticatedRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward a credential, or follow a redirect into a different read."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_json_http(
    path: str, params: dict[str, object] | None = None, *,
    observe: Callable[[ToolResult], None] | None = None,
    read_pat: str | None = None,
) -> Any:
    def report(response: ToolResult) -> None:
        if observe is not None:
            observe(response)

    if not path.startswith("/") or "://" in path or "\\" in path:
        report(ToolResult(returncode=1, host_reached="NO", code="invalid_request"))
        raise GitHubEvidenceError("GITHUB_PATH_INVALID")
    query = urllib.parse.urlencode(params or {})
    url = API_ROOT + path + (f"?{query}" if query else "")
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "cripta-release-controller/1",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    if read_pat is not None:
        request.add_unredirected_header("Authorization", "Bearer " + read_pat)
    try:
        response_context = (urllib.request.build_opener(_NoAuthenticatedRedirect()).open(
            request, timeout=10,
        ) if read_pat is not None else urllib.request.urlopen(request, timeout=10))
        with response_context as response:
            request_id, delay, code = _github_headers(getattr(response, "headers", None))
            if response.status != 200:
                report(ToolResult(
                    http_status=response.status, host_reached="YES",
                    request_id=request_id, retry_after_seconds=delay, code=code,
                ))
                raise GitHubEvidenceError(f"GITHUB_HTTP_{response.status}")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        outcome = _github_http_error(exc)
        report(outcome)
        if outcome.code in _GITHUB_RATE_LIMIT_CODES:
            raise GitHubEvidenceError("GITHUB_RATE_LIMIT_DEFERRED") from exc
        raise GitHubEvidenceError(f"GITHUB_HTTP_{exc.code}") from exc
    except urllib.error.URLError as exc:
        report(ToolResult(code="network_error"))
        raise GitHubEvidenceError("GITHUB_NETWORK_ERROR") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        report(ToolResult(returncode=1, host_reached="YES", request_id=request_id))
        raise GitHubEvidenceError("GITHUB_RESPONSE_TOO_LARGE")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        report(ToolResult(returncode=1, host_reached="YES", request_id=request_id))
        raise GitHubEvidenceError("GITHUB_JSON_INVALID") from exc
    report(ToolResult(
        http_status=200, returncode=0, output_valid=True, host_reached="YES",
        request_id=request_id,
    ))
    return value


def _get_json(path: str, params: dict[str, object] | None = None) -> Any:
    read_pat = _read_github_pat()
    ledger = configured_operation_ledger()
    auth = read_pat is not None
    auth_kwargs = {"read_pat": read_pat} if auth else {}
    if ledger is None:
        return _get_json_http(path, params, **auth_kwargs)
    payload = {"method": "GET", "path": path, "params": params or {}}
    safe, _ = _redact(payload)
    operation = OperationSpec(
        logical_id=("github-auth-get:" if auth else "github-get:") + _digest(safe),
        tool="urllib.request.urlopen", surface="github-public-api",
        actor="root:github-read-only" if auth else "root:public-unauthenticated",
        transport="https", encoding="json",
        credential_ref="release-controller-pat" if auth else "none",
        side_effect="READ_ONLY", payload=payload,
    )
    while True:
        instruction = ledger.github_retry_instruction(operation)
        try:
            ticket = ledger.begin(operation, fresh_read=True, owner_instruction=instruction)
        except OperationDenied as exc:
            if str(exc) not in {
                "OPERATION_REQUIRES_RECONCILIATION_OR_REPAIR",
                "TRANSIENT_RETRY_NOT_PROVEN_OR_DUE",
            }:
                raise
            delay = ledger.github_read_transport_retry(operation)
            if delay is None:
                raise
            if delay:
                time.sleep(delay)
            ticket = ledger.begin(operation, fresh_read=True, owner_instruction=instruction)
        responses: list[ToolResult] = []
        try:
            value = _get_json_http(path, params, observe=responses.append, **auth_kwargs)
        except Exception as exc:
            response = responses[-1] if responses else ToolResult(
                code="internal_error", message=type(exc).__name__ if auth else str(exc),
            )
            ledger.finish(operation, ticket["attempt"], response)
            if response.code == "network_error":
                delay = ledger.github_read_transport_retry(operation)
                if delay is not None:
                    if delay:
                        time.sleep(delay)
                    continue
            raise
        result = ledger.finish(operation, ticket["attempt"], responses[-1])
        if result["result"] != "COMPLETED":
            raise GitHubEvidenceError(result["result"])
        return value

def _pages(
    path: str,
    *,
    list_key: str | None = None,
    params: dict[str, object] | None = None,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    base = dict(params or {})
    for page in range(1, MAX_PAGES + 1):
        page_params = {**base, "per_page": 100, "page": page}
        payload = _get_json(path, page_params)
        rows = payload.get(list_key) if list_key else payload
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise GitHubEvidenceError("GITHUB_LIST_INVALID")
        result.extend(rows)
        if len(rows) < 100:
            return result
    raise GitHubEvidenceError("GITHUB_PAGINATION_LIMIT")


def current_main() -> tuple[str, str]:
    payload = _get_json("/commits/main")
    sha = payload.get("sha")
    tree = ((payload.get("commit") or {}).get("tree") or {}).get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise GitHubEvidenceError("REMOTE_MAIN_INVALID")
    if not isinstance(tree, str) or not SHA.fullmatch(tree):
        raise GitHubEvidenceError("REMOTE_TREE_INVALID")
    return sha, tree


def _required_status_checks() -> tuple[dict[str, int | None], tuple[int, ...]]:
    summaries = _pages("/rulesets")
    required: dict[str, int | None] = {}
    ids: list[int] = []
    for summary in summaries:
        if not isinstance(summary, dict):
            raise GitHubEvidenceError("RULESET_LIST_INVALID")
        if summary.get("target") != "branch" or summary.get("enforcement") != "active":
            continue
        ruleset_id = summary.get("id")
        if not isinstance(ruleset_id, int):
            raise GitHubEvidenceError("RULESET_ID_INVALID")
        detail = _get_json(f"/rulesets/{ruleset_id}")
        includes = (((detail.get("conditions") or {}).get("ref_name") or {}).get("include") or [])
        if not isinstance(includes, list):
            raise GitHubEvidenceError("RULESET_CONDITION_INVALID")
        if not any(value in {"~DEFAULT_BRANCH", "refs/heads/main", "main"} for value in includes):
            continue
        ids.append(ruleset_id)
        rules = detail.get("rules")
        if not isinstance(rules, list):
            raise GitHubEvidenceError("RULESET_RULES_INVALID")
        for rule in rules:
            if not isinstance(rule, dict) or rule.get("type") != "required_status_checks":
                continue
            statuses = (rule.get("parameters") or {}).get("required_status_checks")
            if not isinstance(statuses, list):
                raise GitHubEvidenceError("RULESET_STATUS_INVALID")
            for status in statuses:
                if not isinstance(status, dict):
                    raise GitHubEvidenceError("RULESET_STATUS_INVALID")
                context = status.get("context")
                integration_id = status.get("integration_id")
                if not isinstance(context, str) or not context:
                    raise GitHubEvidenceError("RULESET_STATUS_INVALID")
                if integration_id is not None and not isinstance(integration_id, int):
                    raise GitHubEvidenceError("RULESET_INTEGRATION_INVALID")
                previous = required.get(context)
                if context in required and previous != integration_id:
                    raise GitHubEvidenceError("RULESET_STATUS_CONFLICT")
                required[context] = integration_id
    if not ids:
        raise GitHubEvidenceError("MAIN_RULESET_MISSING")
    if "scope" not in required:
        raise GitHubEvidenceError("SCOPE_NOT_REQUIRED_BY_RULESET")
    return required, tuple(sorted(ids))


def _merged_pr(target: str) -> dict[str, Any]:
    rows = _pages(f"/commits/{target}/pulls")
    matches = [
        row
        for row in rows
        if row.get("merged_at")
        and row.get("merge_commit_sha") == target
        and (row.get("base") or {}).get("ref") == "main"
        and (((row.get("head") or {}).get("repo") or {}).get("full_name") == REPOSITORY)
    ]
    if len(matches) != 1:
        raise GitHubEvidenceError("MERGED_PR_AMBIGUOUS")
    pr = matches[0]
    number = pr.get("number")
    head_sha = (pr.get("head") or {}).get("sha")
    if not isinstance(number, int) or not isinstance(head_sha, str) or not SHA.fullmatch(head_sha):
        raise GitHubEvidenceError("MERGED_PR_INVALID")

    head_rows = _pages(f"/commits/{head_sha}/pulls")
    exact_head_prs = {
        row.get("number")
        for row in head_rows
        if ((row.get("head") or {}).get("sha") == head_sha)
    }
    if exact_head_prs != {number}:
        raise GitHubEvidenceError("PR_HEAD_REUSED")
    return pr


def _merged_pr_for_publication(publication: str, main: str) -> dict[str, Any]:
    """Resolve a reviewed PR that contains an immutable publication commit."""
    rows = _pages(f"/commits/{publication}/pulls")
    matches = [
        row
        for row in rows
        if row.get("merged_at")
        and isinstance(row.get("merge_commit_sha"), str)
        and SHA.fullmatch(row["merge_commit_sha"])
        and (row.get("base") or {}).get("ref") == "main"
        and (((row.get("head") or {}).get("repo") or {}).get("full_name") == REPOSITORY)
    ]
    if len(matches) != 1:
        raise GitHubEvidenceError("MERGED_PR_AMBIGUOUS")
    pr = matches[0]
    number = pr.get("number")
    head_sha = (pr.get("head") or {}).get("sha")
    merge_sha = pr.get("merge_commit_sha")
    if (
        not isinstance(number, int)
        or not isinstance(head_sha, str)
        or SHA.fullmatch(head_sha) is None
        or not isinstance(merge_sha, str)
        or SHA.fullmatch(merge_sha) is None
    ):
        raise GitHubEvidenceError("MERGED_PR_INVALID")
    if publication != merge_sha:
        if not source_can_fast_forward(publication, head_sha):
            raise GitHubEvidenceError("PUBLICATION_NOT_ON_PR_HEAD")
        if not source_can_fast_forward(merge_sha, main):
            raise GitHubEvidenceError("PUBLICATION_MERGE_NOT_ON_MAIN")
    head_rows = _pages(f"/commits/{head_sha}/pulls")
    exact_head_prs = {
        row.get("number")
        for row in head_rows
        if ((row.get("head") or {}).get("sha") == head_sha)
    }
    if exact_head_prs != {number}:
        raise GitHubEvidenceError("PR_HEAD_REUSED")
    return pr


def _status_checks(
    *,
    head_sha: str,
    required: dict[str, int | None],
) -> dict[str, str]:
    check_runs = _pages(f"/commits/{head_sha}/check-runs", list_key="check_runs")
    result: dict[str, str] = {}
    for context, integration_id in required.items():
        matches = []
        for run in check_runs:
            if run.get("name") != context:
                continue
            if integration_id is not None and ((run.get("app") or {}).get("id") != integration_id):
                continue
            matches.append(run)
        if not matches:
            raise GitHubEvidenceError(f"REQUIRED_CHECK_MISSING:{context}")
        if any(not isinstance(run.get("id"), int) for run in matches):
            raise GitHubEvidenceError(f"REQUIRED_CHECK_ID_INVALID:{context}")
        latest = max(matches, key=lambda run: run["id"])
        if latest.get("status") != "completed" or latest.get("conclusion") != "success":
            raise GitHubEvidenceError(f"REQUIRED_CHECK_NOT_PASS:{context}")
        result[context] = "success"

    workflow_runs = _pages(
        "/actions/runs",
        list_key="workflow_runs",
        params={"head_sha": head_sha, "event": "pull_request"},
    )
    quality = [
        run
        for run in workflow_runs
        if run.get("name") == "quality"
        and run.get("head_sha") == head_sha
    ]
    if not quality:
        raise GitHubEvidenceError("QUALITY_WORKFLOW_MISSING")
    if any(not isinstance(run.get("id"), int) for run in quality):
        raise GitHubEvidenceError("QUALITY_WORKFLOW_ID_INVALID")
    latest_quality = max(quality, key=lambda run: run["id"])
    if (
        latest_quality.get("status") != "completed"
        or latest_quality.get("conclusion") != "success"
    ):
        raise GitHubEvidenceError("QUALITY_WORKFLOW_NOT_PASS")
    result["quality"] = "success"
    return result


def source_can_fast_forward(source_head: str, target: str) -> bool:
    if not all(isinstance(value, str) and SHA.fullmatch(value) for value in (source_head, target)):
        raise GitHubEvidenceError("SOURCE_COMPARE_SHA_INVALID")
    if source_head == target:
        return True
    payload = _get_json(f"/compare/{source_head}...{target}")
    status = payload.get("status")
    merge_base = (payload.get("merge_base_commit") or {}).get("sha")
    base_commit = (payload.get("base_commit") or {}).get("sha")
    behind_by = payload.get("behind_by")
    return (
        status == "ahead"
        and merge_base == source_head
        and base_commit == source_head
        and behind_by == 0
    )


def verified_source_ancestor(
    ancestor: str, descendant: str, *, git_reader: Callable[..., str],
) -> bool:
    """Prove local Git ancestry for a sealed source recovery decision."""
    if not all(isinstance(value, str) and SHA.fullmatch(value)
               for value in (ancestor, descendant)):
        raise GitHubEvidenceError("SOURCE_ANCESTOR_SHA_INVALID")
    return git_reader("merge-base", ancestor, descendant) == ancestor


def component_maintenance_advance(base: str, head: str) -> tuple[str, ...]:
    return _component_independent_advance(base, head, research=False)


def component_job_advance(base: str, head: str) -> tuple[str, ...]:
    """RC4: only reviewed, independently scoped Research/Maintenance paths.

    Canonical policy, catalogue/revocation, shared code, CI, unknown paths
    and both sides of cross-scope renames still block. No new source bytes
    enter the admitted job's executable closure.
    """
    return _component_independent_advance(base, head, research=True)


def _component_independent_advance(base: str, head: str, *, research: bool) -> tuple[str, ...]:
    """Prove a bounded independent source advance, not a new release admission.

    Only the explicitly isolated MAINTENANCE roots are eligible. A shared
    installer, canonical document, runtime import, unknown path, rename across
    owners or incomplete comparison remains a real reconciliation gate.
    """
    if not all(isinstance(value, str) and SHA.fullmatch(value) for value in (base, head)):
        raise GitHubEvidenceError("COMPONENT_COMPARE_SHA")
    if base == head:
        return ()
    payload = _get_json(f"/compare/{base}...{head}", {"per_page": 100, "page": 1})
    total = payload.get("total_commits")
    commits = payload.get("commits")
    files = payload.get("files")
    if (
        payload.get("status") != "ahead"
        or (payload.get("base_commit") or {}).get("sha") != base
        or (payload.get("merge_base_commit") or {}).get("sha") != base
        or payload.get("behind_by") != 0
        or type(total) is not int or not 0 < total <= 100
        or not isinstance(commits, list) or len(commits) != total
        or not isinstance(commits[-1], dict) or commits[-1].get("sha") != head
        or not isinstance(files, list) or not 0 < len(files) < 300
    ):
        raise GitHubEvidenceError("COMPONENT_COMPARE_INCOMPLETE")
    allowed_prefixes = (
        "operations/maintenance/", "tests/maintenance/",
        "scripts/maintenance/", ".github/scripts/maintenance/",
    )
    if research:
        # DEV 50.1 isolates Research. Its historical research/server code
        # is not assumed non-runtime merely because of the directory name.
        allowed_prefixes += ("research/microstructure/", "research/history/",
                             "research/examples/", "tests/research/", "scripts/research/")

    def independent(path: object) -> bool:
        return (
            isinstance(path, str)
            and not path.startswith("/")
            and all(part not in ("", ".", "..") for part in path.split("/"))
            and not any(c in path for c in ("\\", "\x00", "\n", "\r"))
            and (
                path.startswith(allowed_prefixes)
                or re.fullmatch(r"\.github/workflows/maintenance-[^/]+\.yml", path)
                is not None
            )
        )

    paths: set[str] = set()
    for row in files:
        if not isinstance(row, dict) or row.get("status") not in (
            "added", "removed", "modified", "renamed",
        ) or not independent(row.get("filename")):
            raise GitHubEvidenceError("COMPONENT_SOURCE_OVERLAP")
        paths.add(row["filename"])
        if row.get("status") == "renamed":
            previous = row.get("previous_filename")
            if not independent(previous):
                raise GitHubEvidenceError("COMPONENT_SOURCE_OVERLAP")
            paths.add(previous)
        elif row.get("previous_filename") is not None:
            raise GitHubEvidenceError("COMPONENT_COMPARE_INCOMPLETE")
    return tuple(sorted(paths))


def release_evidence(target: str) -> ReleaseEvidence:
    if not isinstance(target, str) or not SHA.fullmatch(target):
        raise GitHubEvidenceError("TARGET_SHA_INVALID")
    remote_main, tree = current_main()
    if remote_main != target:
        raise GitHubEvidenceError("TARGET_NOT_CURRENT_MAIN")
    required, ruleset_ids = _required_status_checks()
    pr = _merged_pr(target)
    pr_number = pr["number"]
    head_sha = pr["head"]["sha"]
    checks = _status_checks(head_sha=head_sha, required=required)
    return ReleaseEvidence(
        remote_main=remote_main,
        target_tree=tree,
        merged_pr_number=pr_number,
        merged_pr_head=head_sha,
        required_checks=checks,
        ruleset_ids=ruleset_ids,
    )



@dataclass(frozen=True, slots=True)
class PublishedReleaseEvidence:
    """A reviewed immutable publication, distinct from today's operational HEAD."""

    publication_commit: str
    publication_tree: str
    reviewed_main: str
    reviewed_main_tree: str
    merged_pr_number: int
    merged_pr_head: str
    required_checks: dict[str, str]
    ruleset_ids: tuple[int, ...]
    main_quality_run_id: int
    # GitHub verifies this tree even when the local source mirror does not
    # retain the squashed PR-head object.
    merged_pr_head_tree: str | None = None


def _exact_commit_tree(commit: str) -> str:
    if not isinstance(commit, str) or SHA.fullmatch(commit) is None:
        raise GitHubEvidenceError("PUBLICATION_COMMIT_INVALID")
    payload = _get_json(f"/commits/{commit}")
    if not isinstance(payload, dict) or payload.get("sha") != commit:
        raise GitHubEvidenceError("PUBLICATION_COMMIT_IDENTITY")
    data = payload.get("commit")
    tree = data.get("tree") if isinstance(data, dict) else None
    digest = tree.get("sha") if isinstance(tree, dict) else None
    if not isinstance(digest, str) or SHA.fullmatch(digest) is None:
        raise GitHubEvidenceError("PUBLICATION_TREE_INVALID")
    return digest


def _publication_main_quality(commit: str) -> int:
    runs = _pages(
        "/actions/runs", list_key="workflow_runs",
        params={"head_sha": commit, "event": "push"},
    )
    matches = [row for row in runs if row.get("name") == "quality"
               and row.get("head_sha") == commit and row.get("event") == "push"
               and row.get("head_branch") == "main"]
    if not matches or any(type(row.get("id")) is not int or row["id"] <= 0
                          for row in matches):
        raise GitHubEvidenceError("PUBLICATION_MAIN_QUALITY_MISSING")
    latest = max(matches, key=lambda row: row["id"])
    if latest.get("status") != "completed" or latest.get("conclusion") != "success":
        raise GitHubEvidenceError("PUBLICATION_MAIN_QUALITY_NOT_PASS")
    return int(latest["id"])


def published_release_evidence(publication: str) -> PublishedReleaseEvidence:
    """Re-attest an already published artifact without launching CI.

    The publication must be either an exact merged main commit or an immutable
    ancestor contained in one uniquely identified merged PR. Current-main
    membership, PR-head checks and merge-commit main quality are independently
    collected. A candidate contained in this publication still needs the
    separately reviewed manifest, exact closure and host admission.
    The old latest-main-only release_evidence() remains unchanged.
    """
    if not isinstance(publication, str) or SHA.fullmatch(publication) is None:
        raise GitHubEvidenceError("PUBLICATION_COMMIT_INVALID")
    main, main_tree = current_main()
    if not source_can_fast_forward(publication, main):
        raise GitHubEvidenceError("PUBLICATION_NOT_ON_MAIN")
    tree = _exact_commit_tree(publication)
    if publication == main and tree != main_tree:
        raise GitHubEvidenceError("PUBLICATION_TREE_MISMATCH")
    required, ruleset_ids = _required_status_checks()
    pr = _merged_pr_for_publication(publication, main)
    pr_head = pr["head"]["sha"]
    merge_sha = pr["merge_commit_sha"]
    merged_pr_head_tree = None
    if merge_sha == publication:
        merged_pr_head_tree = _exact_commit_tree(pr_head)
        if merged_pr_head_tree != tree:
            raise GitHubEvidenceError("PUBLICATION_REVIEWED_TREE_DRIFT")
    checks = _status_checks(head_sha=pr_head, required=required)
    main_quality = _publication_main_quality(merge_sha)
    if current_main() != (main, main_tree):
        raise GitHubEvidenceError("PUBLICATION_MAIN_MOVED_DURING_VERIFY")
    return PublishedReleaseEvidence(
        publication_commit=publication,
        publication_tree=tree,
        reviewed_main=main,
        reviewed_main_tree=main_tree,
        merged_pr_number=pr["number"],
        merged_pr_head=pr_head,
        required_checks=checks,
        ruleset_ids=ruleset_ids,
        main_quality_run_id=main_quality,
        merged_pr_head_tree=merged_pr_head_tree,
    )


def approval_candidates(
    *, target: str, baseline: str, purpose: str | None = None
) -> list[ApprovalEvidence]:
    issue = _get_json(f"/issues/{APPROVAL_ISSUE}")
    if issue.get("state") != "open" or (issue.get("user") or {}).get("login") != OWNER_LOGIN:
        raise GitHubEvidenceError("APPROVAL_LEDGER_INVALID")
    rows = _pages(f"/issues/{APPROVAL_ISSUE}/comments")
    for row in reversed(rows):
        user = row.get("user") or {}
        body = row.get("body")
        if user.get("login") != OWNER_LOGIN or row.get("author_association") != "OWNER":
            continue
        if not isinstance(body, str) or not body.startswith(APPROVAL_PREFIX):
            continue
        payload_text = body[len(APPROVAL_PREFIX):].strip()
        try:
            request = json.loads(payload_text)
        except json.JSONDecodeError as exc:
            raise GitHubEvidenceError("OWNER_APPROVAL_JSON_INVALID") from exc
        if not isinstance(request, dict):
            raise GitHubEvidenceError("OWNER_APPROVAL_JSON_INVALID")
        if request.get("target_commit") != target or request.get("expected_baseline") != baseline:
            continue
        if purpose is not None and request.get("purpose") != purpose:
            continue
        comment_id = row.get("id")
        html_url = row.get("html_url")
        if not isinstance(comment_id, int) or not isinstance(html_url, str):
            raise GitHubEvidenceError("OWNER_APPROVAL_METADATA_INVALID")
        created = _parse_time(row.get("created_at"))
        updated = _parse_time(row.get("updated_at"))
        return [
            ApprovalEvidence(
                request=request,
                actor=OWNER_LOGIN,
                created_at=created,
                unedited=(created == updated),
                comment_id=comment_id,
                html_url=html_url,
            )
        ]
    return []


# DEV 19.6.3: shared management/acceptance boundary. This lives in the
# existing sealed controller helper, not in trading runtime or a new rail.
TERMINAL_RESULTS = frozenset({
    "TOOL_TRANSIENT", "APPLICATION_BLOCKED", "SECURITY_DENIED",
    "OUTCOME_UNKNOWN", "COMPLETED",
})
RETRY_DELAYS = (10, 30, 60, 120, 300)
_GITHUB_RATE_LIMIT_CODES = frozenset({"github_primary_rate_limit", "github_secondary_rate_limit"})
_HASH256 = re.compile(r"[0-9a-f]{64}\Z")
_SAFE_ID = re.compile(r"[A-Za-z0-9_.:@/+-]{1,192}\Z")
_SECRET_KEY = re.compile(
    r"secret|password|passwd|token|api[_-]?key|authorization|cookie|"
    r"private[_-]?key|credential|auth[_-]?header", re.I,
)
_SECRET_VALUE = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----|(?:bearer|basic)\s+\S+|"
    r"(?:sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{8,}|"
    r"(?:password|passwd|secret|api[_-]?key|token|authorization|"
    r"cookie|credential(?:_path)?)\s*[:=]\s*\S+|"
    r"https?://[^/\s]+:[^/\s]+@",
    re.I,
)


class OperationDenied(RuntimeError):
    """A specific operation cannot advance; never a task-wide denial."""


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def safe_payload_hash(value: Any) -> str:
    """Hash only the non-secret representation of an operation payload."""
    safe, _ = _redact(value)
    return _digest(safe)


def _id(value: str) -> str:
    if (not isinstance(value, str) or not _SAFE_ID.fullmatch(value)
            or _SECRET_VALUE.search(value)):
        raise OperationDenied("OPERATION_METADATA_INVALID")
    return value


def _optional_id(value: str | None) -> str | None:
    return None if value is None else _id(value)


def _redact(value: Any) -> tuple[Any, bool]:
    """Never persist raw payload or hash an identified secret value."""
    if isinstance(value, dict):
        safe = {}
        redacted = False
        for key, item in value.items():
            if not isinstance(key, str):
                raise OperationDenied("PAYLOAD_KEY_INVALID")
            if _SECRET_VALUE.search(key):
                raise OperationDenied("PAYLOAD_KEY_SECRET")
            if _SECRET_KEY.search(key):
                safe[key] = "[REDACTED]"
                redacted = True
            else:
                safe[key], changed = _redact(item)
                redacted = redacted or changed
        return safe, redacted
    if isinstance(value, (list, tuple)):
        children = []
        redact_next = False
        for item in value:
            if redact_next:
                children.append(("[REDACTED]", True))
                redact_next = False
            elif isinstance(item, str) and item.startswith("--") and _SECRET_KEY.search(item):
                children.append(("[REDACTED]", True))
                redact_next = "=" not in item
            else:
                children.append(_redact(item))
        return [item for item, _ in children], any(changed for _, changed in children)
    if isinstance(value, str):
        if _SECRET_VALUE.search(value):
            return "[REDACTED]", True
        return value, False
    if value is None or type(value) in (bool, int, float):
        return value, False
    raise OperationDenied("PAYLOAD_TYPE_INVALID")


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """logical_id is a stable controller-owned task/step, not an attempt UUID.

    Credentials are represented only by an approved non-secret identity ref.
    Redacted payloads cannot be retried: equality of their secret values is
    deliberately not claimed. The caller must use the canonical credential rail.
    """

    logical_id: str
    tool: str
    surface: str
    actor: str
    transport: str
    encoding: str
    credential_ref: str
    side_effect: str
    payload: Any

    @property
    def operation_id(self) -> str:
        return _digest(["CRIPTA_OPERATION_V1", _id(self.logical_id)])

    def identity(self) -> dict[str, Any]:
        if self.side_effect not in {"READ_ONLY", "MUTATION"}:
            raise OperationDenied("SIDE_EFFECT_CLASS_INVALID")
        safe, redacted = _redact(self.payload)
        route = {
            "tool": _id(self.tool), "surface": _id(self.surface),
            "actor": _id(self.actor), "transport": _id(self.transport),
            "encoding": _id(self.encoding), "credential_ref": _id(self.credential_ref),
            "side_effect": self.side_effect, "payload_hash": _digest(safe),
            "payload_redacted": redacted,
        }
        return {
            "operation_id": self.operation_id, **route,
            "exact_path_hash": _digest({k: v for k, v in route.items() if k != "side_effect"}),
        }


def _public_github_get(operation: OperationSpec) -> bool:
    payload = operation.payload
    return (
        operation.tool == "urllib.request.urlopen"
        and operation.surface == "github-public-api"
        and operation.actor == "root:public-unauthenticated"
        and operation.transport == "https" and operation.encoding == "json"
        and operation.credential_ref == "none" and operation.side_effect == "READ_ONLY"
        and isinstance(payload, dict) and set(payload) == {"method", "path", "params"}
        and payload["method"] == "GET" and isinstance(payload["path"], str)
        and payload["path"].startswith("/") and "://" not in payload["path"]
        and "\\" not in payload["path"] and isinstance(payload["params"], dict)
        and operation.logical_id == "github-get:" + safe_payload_hash(payload)
        and not operation.identity()["payload_redacted"]
    )


def _authenticated_github_get(operation: OperationSpec) -> bool:
    # The authenticated route has its own operation ID, never overwrites the
    # anonymous ledger, and cannot inherit an old owner-retry approval.
    if (operation.actor != "root:github-read-only"
            or operation.credential_ref != "release-controller-pat"
            or operation.logical_id != "github-auth-get:" + safe_payload_hash(operation.payload)):
        return False
    return _public_github_get(OperationSpec(
        logical_id="github-get:" + safe_payload_hash(operation.payload),
        tool=operation.tool, surface=operation.surface,
        actor="root:public-unauthenticated", transport=operation.transport,
        encoding=operation.encoding, credential_ref="none",
        side_effect=operation.side_effect, payload=operation.payload,
    ))


@dataclass(frozen=True, slots=True)
class ReviewedGitHubReadRetry:
    """One explicit owner decision delivered by the sealed management source.

    Never authorizes a mutation, another actor or another request.
    The existing ledger consumes the only permitted owner retry.
    """

    operation_id: str
    exact_path_hash: str
    attempt: int
    request_id: str
    instruction_id: str
    expires_at: datetime

    @classmethod
    def parse(cls, raw: str) -> ReviewedGitHubReadRetry:
        row = json.loads(raw)
        if (
            not isinstance(row, dict)
            or set(row) != {
                "schema_version", "kind", "operation_id", "exact_path_hash",
                "attempt", "request_id", "instruction_id", "expires_at_utc",
            }
            or type(row["schema_version"]) is not int or row["schema_version"] != 1
            or row["kind"] != "OWNER_APPROVED_PUBLIC_GITHUB_READ_RETRY"
            or not all(isinstance(row[k], str) and _HASH256.fullmatch(row[k])
                       for k in ("operation_id", "exact_path_hash"))
            or type(row["attempt"]) is not int or row["attempt"] < 1
        ):
            raise OperationDenied("GITHUB_OWNER_RETRY_SCHEMA")
        return cls(
            row["operation_id"], row["exact_path_hash"], row["attempt"],
            _id(row["request_id"]), _id(row["instruction_id"]),
            _parse_time(row["expires_at_utc"]),
        )

    def verify(self, operation: OperationSpec, attempt: int, instruction: str) -> bool:
        return (
            _public_github_get(operation)
            and operation.operation_id == self.operation_id
            and operation.identity()["exact_path_hash"] == self.exact_path_hash
            and attempt == self.attempt and instruction == self.instruction_id
            and datetime.now(UTC) < self.expires_at
        )

    def matches(self, operation: OperationSpec, previous: dict[str, Any]) -> bool:
        return (
            self.verify(operation, previous["attempt"], self.instruction_id)
            and previous["result"] == "SECURITY_DENIED"
            and previous["reason"] == "HTTP_AUTH_DENIED"
            and previous["http_status"] == 403 and previous["host_reached"] == "YES"
            and previous["request_id"] == self.request_id
            and previous["job_id"] is None
        )


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Normalized adapter response. Raw message is examined, never journaled."""

    message: str = ""
    code: str = ""
    http_status: int | None = None
    returncode: int | None = None
    output_valid: bool = False
    host_reached: str = "UNKNOWN"
    request_id: str | None = None
    job_id: str | None = None
    retry_after_seconds: float = 0


def classify_result(response: ToolResult) -> tuple[str, str]:
    """Classify only supplied facts; explicit security evidence has precedence."""
    code = response.code.lower() if isinstance(response.code, str) else ""
    message = response.message.lower() if isinstance(response.message, str) else ""
    status = response.http_status
    if (
        code in {"blocked_upstream_openai", "security_denied", "openai_security_denial"}
        or "blocked_upstream_openai" in message
        or "security_denied" in message
        or "заблокирован системами безопасности openai" in message
        or "blocked by openai" in message and "security" in message
    ):
        return "SECURITY_DENIED", "UPSTREAM_OPENAI"
    if code in {"command_not_allowed", "path_not_allowed"}:
        return "SECURITY_DENIED", "TOOL_ALLOWLIST"
    if code in {"eacces", "eperm", "permission_denied"} or (
        response.host_reached == "YES" and response.returncode not in (None, 0)
        and "permission denied" in message
    ):
        return "SECURITY_DENIED", "EFFECTIVE_ACTOR_DENIED"
    if (
        status in (403, 429) and code in _GITHUB_RATE_LIMIT_CODES
        and response.host_reached == "YES" and response.request_id
        and response.job_id is None
    ):
        return "TOOL_TRANSIENT", "CONFIRMED_GITHUB_RATE_LIMIT"
    if status in (401, 403):
        return "SECURITY_DENIED", "HTTP_AUTH_DENIED"
    if (
        status is not None and (type(status) is not int or not 100 <= status <= 599)
        or response.returncode is not None and type(response.returncode) is not int
        or type(response.output_valid) is not bool
        or not isinstance(response.code, str) or not isinstance(response.message, str)
        or response.host_reached not in {"YES", "NO", "UNKNOWN"}
    ):
        return "OUTCOME_UNKNOWN", "INVALID_RESPONSE_SCHEMA"
    if (
        code in {"internal_error", "timeout", "connection_lost", "network_error"}
        or "the tool failed internally" in message
        or "agent did not respond" in message
        or message.strip() in {"timeout", "timed out", "lost response", "network reset"}
    ):
        return "OUTCOME_UNKNOWN", "TRANSPORT_OUTCOME_UNPROVEN"
    if response.job_id is not None and response.returncode is None:
        return "OUTCOME_UNKNOWN", "JOB_OUTCOME_UNPROVEN"
    if code in {
        "credit_balance_exhausted", "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded", "organization_usage_limit_exceeded",
        "insufficient_quota", "billing_hard_limit_reached",
    }:
        return "APPLICATION_BLOCKED", "QUOTA_OR_BILLING"
    if status in (500, 502, 503, 504) or (
        status == 429 and code in {"rate_limit_error", "slow_down", "rate_limit_exceeded"}
    ):
        return "TOOL_TRANSIENT", "CONFIRMED_TRANSIENT_HTTP"
    if status == 429:
        return "OUTCOME_UNKNOWN", "RATE_LIMIT_KIND_UNPROVEN"
    if status is not None and status >= 400:
        return "APPLICATION_BLOCKED", "HTTP_APPLICATION_FAILURE"
    if response.returncode is not None:
        if response.returncode == 0 and response.output_valid:
            return "COMPLETED", "VALID_RESULT"
        return "APPLICATION_BLOCKED", "INVALID_OR_NONZERO_RESULT"
    if response.output_valid and status == 200:
        return "COMPLETED", "VALID_RESULT"
    return "OUTCOME_UNKNOWN", "MISSING_TERMINAL_EVIDENCE"


@dataclass(frozen=True, slots=True)
class Reconciliation:
    """Evidence from an independently approved reconciliation adapter.

    Checks refer to the exact attempt and request/job identity. An adapter may
    establish that a check is inapplicable (e.g. a GET cannot create a host job),
    but must prove that fact rather than silently omit it.
    """

    operation_id: str
    attempt: int
    request_id: str | None
    job_id: str | None
    job_checked: bool
    result_checked: bool
    live_state_checked: bool
    disposition: str
    repeatable: bool
    gates_passed: bool
    temporary: bool
    evidence_sha256: str


class OperationLedger:
    """Durable, operation-scoped attempt gate using an existing private state root.

    No network, service, Exchange or PostgreSQL actions are performed here.
    The controller supplies approved adapters; no alternate transport is chosen.
    BEGIN IMMEDIATE serializes claims across processes. An unfinished attempt is
    OUTCOME_UNKNOWN even after a crash. The database contains only safe metadata.
    """

    def __init__(
        self, path: Path, *, clock: Callable[[], int] = time.monotonic_ns,
        verify_reconciliation: Callable[[Reconciliation], bool] | None = None,
        verify_owner_retry: Callable[[OperationSpec, int, str], bool] | None = None,
    ) -> None:
        self.path = Path(path)
        self.clock = clock
        self.verify_reconciliation = verify_reconciliation
        self.verify_owner_retry = verify_owner_retry
        self.github_read_retry: ReviewedGitHubReadRetry | None = None

    def set_reviewed_github_retry(self, approval: ReviewedGitHubReadRetry | None) -> None:
        if approval is not None:
            if self.verify_owner_retry is not None or self.github_read_retry is not None:
                raise OperationDenied("GITHUB_OWNER_RETRY_ALREADY_CONFIGURED")
            self.github_read_retry = approval
            self.verify_owner_retry = approval.verify

    def github_retry_instruction(self, operation: OperationSpec) -> str | None:
        approval = self.github_read_retry
        if approval is None or operation.operation_id != approval.operation_id:
            return None
        previous = self.state(operation)
        if previous is not None and approval.matches(operation, previous):
            return approval.instruction_id
        return None

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        # The existing controller's root gate owns the parent. Never mkdir,
        # change permissions of an existing file, or follow a symlink.
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        if self.path.is_symlink():
            raise OperationDenied("LEDGER_PATH_INVALID")
        fd = os.open(self.path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OperationDenied("LEDGER_FILE_INVALID")
            if os.name == "posix" and (
                info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise OperationDenied("LEDGER_OWNER_MODE_INVALID")
        finally:
            os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS operations "
                "(operation_id TEXT PRIMARY KEY, record TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts "
                "(operation_id TEXT, attempt INTEGER, record TEXT NOT NULL, "
                "PRIMARY KEY(operation_id, attempt))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS denied_paths "
                "(path_hash TEXT PRIMARY KEY, operation_id TEXT NOT NULL, count INTEGER NOT NULL)"
            )
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def _load(db: sqlite3.Connection, operation_id: str) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT record FROM operations WHERE operation_id=?", (operation_id,),
        ).fetchone()
        return None if row is None else json.loads(row[0])

    @staticmethod
    def _same(record: dict[str, Any], identity: dict[str, Any]) -> None:
        if any(record.get(key) != value for key, value in identity.items()):
            raise OperationDenied("OPERATION_IDENTITY_CHANGED")

    @staticmethod
    def _store(db: sqlite3.Connection, record: dict[str, Any]) -> None:
        raw = _canonical(record).decode("utf-8")
        db.execute(
            "INSERT INTO operations VALUES(?,?) ON CONFLICT(operation_id) "
            "DO UPDATE SET record=excluded.record", (record["operation_id"], raw),
        )
        db.execute(
            "INSERT INTO attempts VALUES(?,?,?) ON CONFLICT(operation_id,attempt) "
            "DO UPDATE SET record=excluded.record",
            (record["operation_id"], record["attempt"], raw),
        )

    def state(self, operation: OperationSpec) -> dict[str, Any] | None:
        identity = operation.identity()
        with self._transaction() as db:
            record = self._load(db, operation.operation_id)
            if record is not None:
                self._same(record, identity)
            return record

    def history(self, operation: OperationSpec) -> list[dict[str, Any]]:
        identity = operation.identity()
        with self._transaction() as db:
            record = self._load(db, operation.operation_id)
            if record is not None:
                self._same(record, identity)
            return [
                json.loads(row[0]) for row in db.execute(
                    "SELECT record FROM attempts WHERE operation_id=? ORDER BY attempt",
                    (operation.operation_id,),
                )
            ]

    def begin(
        self, operation: OperationSpec, *, owner_instruction: str | None = None,
        fresh_read: bool = False,
    ) -> dict[str, Any]:
        """Durably claim before dispatch; never infer permission from a token."""
        identity = operation.identity()
        now = self.clock()
        with self._transaction() as db:
            previous = self._load(db, operation.operation_id)
            denied = db.execute(
                "SELECT operation_id,count FROM denied_paths WHERE path_hash=?",
                (identity["exact_path_hash"],),
            ).fetchone()
            if denied is not None and (denied[0] != operation.operation_id or denied[1] >= 2):
                raise OperationDenied("EXACT_TOOL_PATH_CLOSED")
            remaining = len(RETRY_DELAYS)
            owner_used = False
            attempt = 1
            approval_hash = None
            if previous is not None:
                fresh_cycle = (
                    previous["result"] in {"COMPLETED", "APPLICATION_BLOCKED"}
                    and fresh_read
                    and operation.side_effect == "READ_ONLY" and denied is None
                    and owner_instruction is None
                )
                if fresh_cycle:
                    # A completed read can start a new observation with a new
                    # correlation argument. An application-blocked read is also
                    # terminal for its own attempt but has no external side
                    # effect; after the caller repairs the read precondition,
                    # the next invocation may observe it again. This is never
                    # allowed after denial or an unknown outcome, and the
                    # exact prior attempt stays.
                    fixed = {k: v for k, v in identity.items() if k not in {
                        "payload_hash", "payload_redacted", "exact_path_hash",
                    }}
                    self._same(previous, fixed)
                else:
                    self._same(previous, identity)
                attempt = previous["attempt"] + 1
                remaining = previous["retry_budget_remaining"]["transient"]
                owner_used = previous["owner_retry_used"]
                result = previous["result"]
                if fresh_cycle:
                    # A new successful read cycle is not a retry or a mutation.
                    remaining = len(RETRY_DELAYS)
                    owner_used = False
                elif result == "TOOL_TRANSIENT":
                    if (
                        owner_instruction is not None or identity["payload_redacted"]
                        or remaining <= 0 or not previous["retry_reconciled"]
                        or now < previous["retry_not_before_monotonic_ns"]
                    ):
                        raise OperationDenied("TRANSIENT_RETRY_NOT_PROVEN_OR_DUE")
                    remaining -= 1
                elif result == "SECURITY_DENIED":
                    if (
                        owner_instruction is None or owner_used or denied is None
                        or (self.github_read_retry is not None
                            and not self.github_read_retry.matches(operation, previous))
                        or previous["retry_budget_remaining"]["owner"] != 1
                        or identity["payload_redacted"]
                        or operation.side_effect == "MUTATION" and not previous["retry_reconciled"]
                        or self.verify_owner_retry is None
                        or self.verify_owner_retry(
                            operation, previous["attempt"], owner_instruction,
                        ) is not True
                    ):
                        raise OperationDenied("OWNER_RETRY_NOT_PROVEN")
                    approval_hash = _digest(_id(owner_instruction))
                    owner_used = True
                    remaining = 0
                else:
                    raise OperationDenied("OPERATION_REQUIRES_RECONCILIATION_OR_REPAIR")
            elif denied is not None or owner_instruction is not None:
                raise OperationDenied("UNEXPECTED_RETRY")
            record = {
                **identity, "attempt": attempt, "started_monotonic_ns": now,
                "finished_monotonic_ns": None, "request_id": None, "job_id": None,
                "host_reached": "UNKNOWN", "result": "OUTCOME_UNKNOWN",
                "reason": "DISPATCH_CLAIMED", "observed_result": None,
                "returncode": None, "http_status": None, "retry_after_seconds": 0,
                "owner_retry_used": owner_used, "owner_instruction_hash": approval_hash,
                "retry_budget_remaining": {"transient": remaining, "owner": 0},
                "retry_reconciled": False, "retry_not_before_monotonic_ns": None,
                "reconciliation_sha256": None,
            }
            self._store(db, record)
            return record

    def finish(
        self, operation: OperationSpec, attempt: int, response: ToolResult,
    ) -> dict[str, Any]:
        result, reason = classify_result(response)
        if not math.isfinite(response.retry_after_seconds) or response.retry_after_seconds < 0:
            raise OperationDenied("RETRY_AFTER_INVALID")
        identity = operation.identity()
        with self._transaction() as db:
            record = self._load(db, operation.operation_id)
            if (record is None or record["attempt"] != attempt
                    or record["finished_monotonic_ns"] is not None):
                raise OperationDenied("ATTEMPT_NOT_IN_FLIGHT")
            self._same(record, identity)
            now = self.clock()
            if now < record["started_monotonic_ns"]:
                raise OperationDenied("MONOTONIC_CLOCK_REGRESSED")
            record.update(
                result=result, observed_result=result, reason=reason,
                finished_monotonic_ns=now,
                host_reached=response.host_reached if response.host_reached in {
                    "YES", "NO", "UNKNOWN",
                } else "UNKNOWN",
                request_id=_optional_id(response.request_id), job_id=_optional_id(response.job_id),
                returncode=response.returncode if type(response.returncode) is int else None,
                http_status=response.http_status if type(response.http_status) is int else None,
                retry_after_seconds=response.retry_after_seconds,
            )
            budget = record["retry_budget_remaining"]
            if result == "SECURITY_DENIED":
                row = db.execute(
                    "SELECT count FROM denied_paths WHERE path_hash=?",
                    (identity["exact_path_hash"],),
                ).fetchone()
                count = 1 if row is None else row[0] + 1
                db.execute(
                    "INSERT INTO denied_paths VALUES(?,?,?) ON CONFLICT(path_hash) "
                    "DO UPDATE SET count=excluded.count",
                    (identity["exact_path_hash"], operation.operation_id, count),
                )
                budget["transient"] = 0
                budget["owner"] = int(count == 1 and not record["owner_retry_used"]
                                      and not identity["payload_redacted"])
            elif (
                result == "TOOL_TRANSIENT" and reason == "CONFIRMED_GITHUB_RATE_LIMIT"
                and (_public_github_get(operation) or _authenticated_github_get(operation))
            ):
                # A rejected public GET cannot create a job or mutate production.
                # This exact terminal response is not an unknown outcome.
                record["provider_code"] = response.code
                record["reconciliation_sha256"] = _digest({
                    "kind": ("GITHUB_AUTH_GET_RATE_LIMIT" if _authenticated_github_get(operation)
                             else "GITHUB_PUBLIC_GET_RATE_LIMIT"),
                    "operation_id": operation.operation_id, "attempt": attempt,
                    "request_id": response.request_id, "http_status": response.http_status,
                    "provider_code": response.code,
                    "retry_after_seconds": response.retry_after_seconds,
                })
                record["reconciled_monotonic_ns"] = now
                if budget["transient"] > 0:
                    delay = max(RETRY_DELAYS[len(RETRY_DELAYS) - budget["transient"]],
                                response.retry_after_seconds)
                    record["retry_not_before_monotonic_ns"] = now + int(delay * 1e9)
                    record["retry_reconciled"] = True
            elif (
                result == "OUTCOME_UNKNOWN" and reason == "TRANSPORT_OUTCOME_UNPROVEN"
                and (_public_github_get(operation) or _authenticated_github_get(operation))
            ):
                # Store a closed diagnostic enum, never raw exception text.
                record["provider_code"] = (
                    "network_error" if response.code == "network_error"
                    else "unclassified_transport_error"
                )
            elif result in {"APPLICATION_BLOCKED", "COMPLETED"}:
                budget["transient"] = 0
                if result == "COMPLETED" and record["owner_retry_used"]:
                    db.execute(
                        "DELETE FROM denied_paths WHERE path_hash=? AND count=1",
                        (identity["exact_path_hash"],),
                    )
            self._store(db, record)
            return record

    def github_read_transport_retry(self, operation: OperationSpec) -> float | None:
        """Reconcile a finished, exact GitHub GET with no accepted result.

        The remote delivery remains unknown. A GET cannot create a release job
        or mutate production, and no response was accepted by this adapter.
        Preserve the observed outcome, exact attempt, actor and credential.
        No generic unknown-operation, in-flight, or security-denial retry.
        """
        if not (_public_github_get(operation) or _authenticated_github_get(operation)):
            return None
        identity = operation.identity()
        with self._transaction() as db:
            record = self._load(db, operation.operation_id)
            if record is None:
                return None
            self._same(record, identity)
            if db.execute(
                "SELECT 1 FROM denied_paths WHERE path_hash=?",
                (identity["exact_path_hash"],),
            ).fetchone() is not None:
                return None
            now = self.clock()
            finished = record["finished_monotonic_ns"]
            budget = record["retry_budget_remaining"]["transient"]
            if (
                record["reason"] != "TRANSPORT_OUTCOME_UNPROVEN"
                or record["observed_result"] != "OUTCOME_UNKNOWN"
                or type(finished) is not int or not 0 <= finished <= now
                or type(budget) is not int or not 0 < budget <= len(RETRY_DELAYS)
                or record["owner_retry_used"]
                or record["host_reached"] != "UNKNOWN"
                or any(record[key] is not None for key in (
                    "request_id", "job_id", "http_status", "returncode",
                ))
            ):
                return None
            if record["result"] == "OUTCOME_UNKNOWN":
                if record["reconciliation_sha256"] is not None:
                    return None
                code = record.get("provider_code")
                if code is None:
                    # Old ledgers did not persist the provider code. Only a
                    # finished transport failure immediately following a valid
                    # read of the identical request is eligible for recovery.
                    row = db.execute(
                        "SELECT record FROM attempts WHERE operation_id=? AND attempt=?",
                        (operation.operation_id, record["attempt"] - 1),
                    ).fetchone()
                    if row is None:
                        return None
                    previous = json.loads(row[0])
                    self._same(previous, identity)
                    prior_finish = previous["finished_monotonic_ns"]
                    if (
                        previous["result"] != "COMPLETED"
                        or previous["observed_result"] != "COMPLETED"
                        or previous["http_status"] != 200
                        or previous["returncode"] != 0
                        or previous["host_reached"] != "YES"
                        or type(prior_finish) is not int
                        or not 0 <= prior_finish <= record["started_monotonic_ns"]
                    ):
                        return None
                elif code != "network_error":
                    return None
                record["reconciliation_sha256"] = _digest({
                    "kind": "EXACT_GITHUB_GET_NO_ACCEPTED_RESULT_V1",
                    "attempt": record,
                })
                record["reconciled_monotonic_ns"] = now
                record["result"] = "TOOL_TRANSIENT"
                record["retry_reconciled"] = True
                delay = max(
                    RETRY_DELAYS[len(RETRY_DELAYS) - budget],
                    record["retry_after_seconds"],
                )
                record["retry_not_before_monotonic_ns"] = now + int(delay * 1e9)
                self._store(db, record)
            if (
                record["result"] != "TOOL_TRANSIENT"
                or record["retry_reconciled"] is not True
                or not _HASH256.fullmatch(record["reconciliation_sha256"] or "")
                or type(record["retry_not_before_monotonic_ns"]) is not int
            ):
                return None
            return max(0, record["retry_not_before_monotonic_ns"] - now) / 1e9

    def reconcile(
        self, operation: OperationSpec, proof: Reconciliation,
    ) -> dict[str, Any]:
        """Promote UNKNOWN only on independently verified exact-attempt evidence."""
        if (
            self.verify_reconciliation is None
            or not _HASH256.fullmatch(proof.evidence_sha256)
            or not all(flag is True for flag in (
                proof.job_checked, proof.result_checked, proof.live_state_checked,
            ))
            or proof.disposition not in {"COMPLETED", "NOT_PERFORMED"}
            or self.verify_reconciliation(proof) is not True
        ):
            raise OperationDenied("RECONCILIATION_NOT_PROVEN")
        identity = operation.identity()
        with self._transaction() as db:
            record = self._load(db, operation.operation_id)
            if (
                record is None or proof.operation_id != operation.operation_id
                or proof.attempt != record["attempt"]
                or proof.request_id != record["request_id"] or proof.job_id != record["job_id"]
                or record["result"] not in {
                    "OUTCOME_UNKNOWN", "TOOL_TRANSIENT", "SECURITY_DENIED",
                }
                or record["reconciliation_sha256"] is not None
            ):
                raise OperationDenied("RECONCILIATION_ATTEMPT_MISMATCH")
            self._same(record, identity)
            now = self.clock()
            if now < record["started_monotonic_ns"]:
                raise OperationDenied("MONOTONIC_CLOCK_REGRESSED")
            record["reconciliation_sha256"] = proof.evidence_sha256
            record["reconciled_monotonic_ns"] = now
            if record["finished_monotonic_ns"] is None:
                record["finished_monotonic_ns"] = now
            if proof.disposition == "COMPLETED":
                # The denial remains an observed denial, even if independent
                # evidence later establishes that the operation had completed.
                if record["result"] != "SECURITY_DENIED":
                    record["result"] = "COMPLETED"
                record["reconciled_completed"] = True
                record["retry_budget_remaining"] = {"transient": 0, "owner": 0}
            elif proof.repeatable is True and proof.gates_passed is True:
                if record["result"] == "SECURITY_DENIED":
                    # Never turn an explicit denial into a transient failure.
                    record["retry_reconciled"] = True
                elif proof.temporary is True and not identity["payload_redacted"]:
                    record["result"] = "TOOL_TRANSIENT"
                    remaining = record["retry_budget_remaining"]["transient"]
                    if remaining > 0:
                        delay = max(
                            RETRY_DELAYS[len(RETRY_DELAYS) - remaining],
                            record["retry_after_seconds"],
                        )
                        record["retry_not_before_monotonic_ns"] = now + int(delay * 1e9)
                        record["retry_reconciled"] = True
            self._store(db, record)
            return record

    def run(
        self, operation: OperationSpec, call: Callable[[], ToolResult], *,
        owner_instruction: str | None = None, fresh_read: bool = False,
    ) -> dict[str, Any]:
        """Execute one exact adapter call, no implicit retry or alternate rail."""
        ticket = self.begin(
            operation, owner_instruction=owner_instruction, fresh_read=fresh_read,
        )
        try:
            response = call()
        except Exception as exc:
            # An exception is not evidence of non-execution. Inspect only for
            # explicit security denial; the raw message is never written.
            response = ToolResult(
                message=str(exc), code="eacces" if isinstance(exc, PermissionError)
                else "internal_error",
            )
        return self.finish(operation, ticket["attempt"], response)


    def run_with_retries(
        self, operation: OperationSpec, call: Callable[[], ToolResult], *,
        reconcile_attempt: Callable[[dict[str, Any]], Reconciliation | None],
        wait: Callable[[float], None] = time.sleep,
    ) -> dict[str, Any]:
        """Bounded retry driver. No retry adapter is manufactured here.

        Reconciliation must be independently verified, including on restarts.
        A scheduler that cannot wait may retain state and resume via begin()
        after the recorded deadline. Security/application failures are returned
        immediately; unrelated stages remain independently callable.
        """
        result = self.state(operation)
        if result is None:
            result = self.run(operation, call)
        while result["result"] in {"OUTCOME_UNKNOWN", "TOOL_TRANSIENT"}:
            if not result["retry_reconciled"]:
                proof = reconcile_attempt(result)
                if proof is None:
                    return result
                result = self.reconcile(operation, proof)
            if (
                result["result"] != "TOOL_TRANSIENT" or not result["retry_reconciled"]
                or result["retry_budget_remaining"]["transient"] <= 0
            ):
                return result
            delay = max(0, result["retry_not_before_monotonic_ns"] - self.clock())
            if delay:
                wait(delay / 1e9)
            result = self.run(operation, call)
        return result

    def accept_replacement_receipt(
        self, operation: OperationSpec, receipt: dict[str, Any],
        policy: ReceiptPolicy, *, now: datetime,
    ) -> str:
        """Accept evidence only; never reopen a denied path or authorize writes."""
        if operation.side_effect != "READ_ONLY" or policy.operation != operation.logical_id:
            raise OperationDenied("RECEIPT_OPERATION_SCOPE_INVALID")
        digest = validate_receipt(receipt, policy, now=now)
        identity = operation.identity()
        with self._transaction() as db:
            record = self._load(db, operation.operation_id)
            denied = db.execute(
                "SELECT operation_id,count FROM denied_paths WHERE path_hash=?",
                (identity["exact_path_hash"],),
            ).fetchone()
            if (
                record is None or record["result"] != "SECURITY_DENIED"
                or denied is None or denied[0] != operation.operation_id or denied[1] < 2
            ):
                raise OperationDenied("RECEIPT_REPLACEMENT_NOT_APPLICABLE")
            self._same(record, identity)
            record["replacement_receipt_sha256"] = digest
            record["replacement_receipt_generated_at_utc"] = receipt["generated_at_utc"]
            self._store(db, record)
        return digest


@dataclass(frozen=True, slots=True)
class ReceiptPolicy:
    """Trusted expectation supplied before denial; not self-asserted by a receipt."""

    operation: str
    environment: str
    account_identity_fingerprints: dict[str, str]
    executable_commit: str
    executable_sha256: str
    approved_attestors: frozenset[str]
    trusted_receipt_digests: frozenset[str]
    max_age_seconds: int
    signature_verifier: Callable[[str, bytes, str], bool] | None = None
    require_flat: bool = True


_RECEIPT_FIELDS = frozenset({
    "generated_at_utc", "operation", "environment", "attestor",
    "account_identity_fingerprints", "positions", "open_orders", "pending_commands",
    "permissions", "arm", "mainnet", "executable_commit", "executable_sha256", "return_code",
})


def validate_receipt(
    receipt: dict[str, Any], policy: ReceiptPolicy, *, now: datetime,
) -> str:
    """Validate independent human/attestor evidence, never authorize a new rail."""
    proof_fields = {"receipt_sha256", "approved_signature"}
    if (
        not isinstance(receipt, dict)
        or not _RECEIPT_FIELDS <= receipt.keys()
        or not receipt.keys() <= _RECEIPT_FIELDS | proof_fields
        or not receipt.keys() & proof_fields
    ):
        raise OperationDenied("RECEIPT_SCHEMA_INVALID")
    # The schema is deliberately closed: no free-form metadata, secret fields,
    # credential paths, screenshots or raw provider logs.
    body = {key: receipt[key] for key in _RECEIPT_FIELDS}
    _, redacted = _redact(body)
    if redacted:
        raise OperationDenied("RECEIPT_SECRET_MATERIAL")
    for key in ("operation", "environment", "attestor"):
        _id(body[key])
        if "/" in body[key]:
            raise OperationDenied("RECEIPT_METADATA_INVALID")
    if (
        body["operation"] != policy.operation or body["environment"] != policy.environment
        or body["attestor"] not in policy.approved_attestors
        or body["executable_commit"] != policy.executable_commit
        or body["executable_sha256"] != policy.executable_sha256
        or not isinstance(body["executable_commit"], str)
        or not SHA.fullmatch(body["executable_commit"])
        or not isinstance(body["executable_sha256"], str)
        or not _HASH256.fullmatch(body["executable_sha256"])
        or type(body["return_code"]) is not int or body["return_code"] != 0
    ):
        raise OperationDenied("RECEIPT_IDENTITY_OR_RC_INVALID")
    try:
        at = datetime.fromisoformat(body["generated_at_utc"])
    except (ValueError, TypeError) as exc:
        raise OperationDenied("RECEIPT_TIMESTAMP_INVALID") from exc
    if (
        at.utcoffset() != timedelta(0) or now.utcoffset() != timedelta(0)
        or type(policy.max_age_seconds) is not int or policy.max_age_seconds <= 0
        or not 0 <= (now-at).total_seconds() <= policy.max_age_seconds
    ):
        raise OperationDenied("RECEIPT_STALE_OR_CLOCK_INVALID")
    accounts = body["account_identity_fingerprints"]
    if (
        not isinstance(accounts, dict) or not accounts
        or accounts != policy.account_identity_fingerprints
        or any(not isinstance(value, str) or not _HASH256.fullmatch(value)
               for value in accounts.values())
    ):
        raise OperationDenied("RECEIPT_ACCOUNTS_INVALID")
    for account in accounts:
        _id(account)
        if "/" in account:
            raise OperationDenied("RECEIPT_ACCOUNT_ID_INVALID")
    for key in ("positions", "open_orders", "pending_commands"):
        counts = body[key]
        if (
            not isinstance(counts, dict) or counts.keys() != accounts.keys()
            or any(type(count) is not int or count < 0 for count in counts.values())
            or policy.require_flat and any(counts.values())
        ):
            raise OperationDenied("RECEIPT_ACCOUNT_COUNTS_INVALID")
    if (
        type(body["permissions"]) is not int or body["permissions"] < 0
        or type(body["arm"]) is not bool or type(body["mainnet"]) is not bool
        or policy.require_flat and (body["permissions"] or body["arm"] or body["mainnet"])
    ):
        raise OperationDenied("RECEIPT_GATE_STATE_INVALID")
    raw = _canonical(body)
    digest = hashlib.sha256(raw).hexdigest()
    if "receipt_sha256" in receipt and (
        not isinstance(receipt["receipt_sha256"], str)
        or not hmac.compare_digest(receipt["receipt_sha256"], digest)
    ):
        raise OperationDenied("RECEIPT_DIGEST_INVALID")
    if "approved_signature" in receipt:
        signature = receipt["approved_signature"]
        if (
            not isinstance(signature, str)
            or not re.fullmatch(r"[A-Za-z0-9+/=_-]{16,4096}", signature)
            or _SECRET_VALUE.search(signature)
            or policy.signature_verifier is None
            or policy.signature_verifier(body["attestor"], raw, signature) is not True
        ):
            raise OperationDenied("RECEIPT_SIGNATURE_INVALID")
    elif digest not in policy.trusted_receipt_digests:
        # A self-computed hash alone is integrity, not attestor authentication.
        raise OperationDenied("RECEIPT_ATTESTOR_EVIDENCE_UNAPPROVED")
    return digest


# The normal controller opts in only after its existing private state-root gate.
# Direct module imports and isolated tests never initialize production state.
_operation_ledger: OperationLedger | None = None


def configure_operation_ledger(ledger: OperationLedger | None) -> None:
    global _operation_ledger
    _operation_ledger = ledger


def configured_operation_ledger() -> OperationLedger | None:
    return _operation_ledger

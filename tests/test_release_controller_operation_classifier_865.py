"""DEV 19.6.3: controller operation evidence, no production actors."""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1] / "operations/infrastructure"
MODULE = INFRA / "release_controller_github.py"
spec = importlib.util.spec_from_file_location("release_controller_operation_tests", MODULE)
assert spec is not None and spec.loader is not None
controller = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = controller
spec.loader.exec_module(controller)

C = controller


class Clock:
    def __init__(self):
        self.ns = 100_000_000_000

    def __call__(self):
        return self.ns

    def advance(self, seconds):
        self.ns += seconds * 1_000_000_000


def operation(key="probe", *, side_effect="READ_ONLY", payload=None, **changes):
    values = dict(
        logical_id=key, tool="sentinel.exec", surface="host:robot", actor="cripta",
        transport="sentinel", encoding="utf8", credential_ref="approved-identity",
        side_effect=side_effect, payload={"command": "read status"} if payload is None else payload,
    )
    values.update(changes)
    return C.OperationSpec(**values)


def ledger(tmp_path, clock, **kwargs):
    return C.OperationLedger(tmp_path / "operations.sqlite3", clock=clock, **kwargs)


@pytest.mark.parametrize(("result", "expected"), [
    (dict(returncode=0, output_valid=True, host_reached="YES"), "COMPLETED"),
    (dict(returncode=42, host_reached="YES"), "APPLICATION_BLOCKED"),
    (dict(http_status=503, host_reached="YES"), "TOOL_TRANSIENT"),
    (dict(message="The tool failed internally"), "OUTCOME_UNKNOWN"),
    (dict(message="agent did not respond", job_id="job-123"), "OUTCOME_UNKNOWN"),
    (dict(message="BLOCKED_UPSTREAM_OPENAI"), "SECURITY_DENIED"),
    (dict(http_status=503, message=(
        "Этот вызов инструмента был заблокирован системами безопасности OpenAI"
    )), "SECURITY_DENIED"),
    (dict(http_status=429, code="credit_balance_exhausted"), "APPLICATION_BLOCKED"),
    (dict(http_status=429, code="rate_limit_error"), "TOOL_TRANSIENT"),
    (dict(code="command_not_allowed"), "SECURITY_DENIED"),
    (dict(http_status=403), "SECURITY_DENIED"),
    (dict(returncode=0, output_valid=False, host_reached="YES"), "APPLICATION_BLOCKED"),
])
def test_classify_exact_tokens(result, expected):
    assert C.classify_result(C.ToolResult(**result))[0] == expected


def reconcile(journal, op, ticket, *, outcome="NOT_PERFORMED", temporary=True):
    return journal.reconcile(op, C.Reconciliation(
        operation_id=ticket["operation_id"], attempt=ticket["attempt"],
        request_id=ticket["request_id"], job_id=ticket["job_id"],
        job_checked=True, result_checked=True, live_state_checked=True,
        disposition=outcome, repeatable=True, gates_passed=True, temporary=temporary,
        evidence_sha256="a" * 64,
    ))


def test_unknown_reconciliation_bounded_backoff_and_restart(tmp_path):
    clock = Clock()
    op = operation(side_effect="MUTATION")
    journal = ledger(tmp_path, clock, verify_reconciliation=lambda proof: True)
    ticket = journal.begin(op)
    result = journal.finish(op, ticket["attempt"], C.ToolResult(
        message="The tool failed internally", request_id="req-123", job_id="job-123"))
    assert result["result"] == "OUTCOME_UNKNOWN"
    journal = ledger(tmp_path, clock, verify_reconciliation=lambda proof: True)
    with pytest.raises(C.OperationDenied):
        journal.begin(op)
    result = reconcile(journal, op, result)
    assert result["result"] == "TOOL_TRANSIENT"
    for index, delay in enumerate((10, 30, 60, 120, 300)):
        with pytest.raises(C.OperationDenied):
            journal.begin(op)
        clock.advance(delay)
        ticket = journal.begin(op)
        assert ticket["retry_budget_remaining"]["transient"] == 4 - index
        result = journal.finish(op, ticket["attempt"], C.ToolResult(http_status=503))
        result = reconcile(journal, op, result)
        journal = ledger(tmp_path, clock, verify_reconciliation=lambda proof: True)
    clock.advance(600)
    with pytest.raises(C.OperationDenied):
        journal.begin(op)
    assert journal.state(op)["retry_budget_remaining"]["transient"] == 0
    assert len(journal.history(op)) == 6


def test_crash_and_reconciled_completed_mutation_never_duplicated(tmp_path):
    clock = Clock()
    op = operation(side_effect="MUTATION")
    first = ledger(tmp_path, clock)
    ticket = first.begin(op)
    second = ledger(tmp_path, clock, verify_reconciliation=lambda proof: True)
    assert second.state(op)["result"] == "OUTCOME_UNKNOWN"
    with pytest.raises(C.OperationDenied):
        second.begin(op)
    reconcile(second, op, ticket, outcome="COMPLETED", temporary=False)
    with pytest.raises(C.OperationDenied):
        second.begin(op)
    with pytest.raises(C.OperationDenied):
        second.finish(op, ticket["attempt"], C.ToolResult(returncode=0, output_valid=True))


def test_unapproved_reconciliation_and_application_failure(tmp_path):
    clock = Clock()
    journal = ledger(tmp_path, clock)
    op = operation()
    ticket = journal.begin(op)
    result = journal.finish(op, ticket["attempt"], C.ToolResult(message="timeout"))
    with pytest.raises(C.OperationDenied):
        reconcile(journal, op, result)
    bad = operation("application")
    ticket = journal.begin(bad)
    journal.finish(bad, ticket["attempt"], C.ToolResult(returncode=42, host_reached="YES"))
    with pytest.raises(C.OperationDenied):
        journal.begin(bad)


def test_security_owner_once_exact_path_and_independent_step(tmp_path):
    clock = Clock()
    journal = ledger(tmp_path, clock, verify_owner_retry=lambda op, attempt, approval: (
        op.logical_id == "probe" and attempt == 1 and approval == "owner-request-1"))
    op = operation()
    ticket = journal.begin(op)
    journal.finish(op, ticket["attempt"], C.ToolResult(message="BLOCKED_UPSTREAM_OPENAI"))
    with pytest.raises(C.OperationDenied):
        journal.begin(op)
    for field, value in (("actor", "root"), ("tool", "other"), ("surface", "other"),
                         ("transport", "other"), ("encoding", "base64"),
                         ("credential_ref", "other"), ("payload", {"command": "other"})):
        with pytest.raises(C.OperationDenied):
            journal.begin(operation(**{field: value}), owner_instruction="owner-request-1")
    with pytest.raises(C.OperationDenied):
        journal.begin(operation("same-exact-path"), owner_instruction="owner-request-1")
    ticket = journal.begin(op, owner_instruction="owner-request-1")
    denied = journal.finish(op, ticket["attempt"], C.ToolResult(
        message="BLOCKED_UPSTREAM_OPENAI", http_status=503))
    assert denied["result"] == "SECURITY_DENIED"
    assert denied["retry_budget_remaining"]["owner"] == 0
    restarted = ledger(tmp_path, clock, verify_owner_retry=lambda *args: True)
    with pytest.raises(C.OperationDenied):
        restarted.begin(op, owner_instruction="owner-request-2")
    with pytest.raises(C.OperationDenied):
        restarted.begin(operation("another-id"), owner_instruction="owner-request-2")
    independent = operation("source", payload={"command": "read source"})
    result = restarted.run(independent, lambda: C.ToolResult(returncode=0, output_valid=True))
    assert result["result"] == "COMPLETED"


def test_payload_redaction_and_stable_identity(tmp_path):
    clock = Clock()
    journal = ledger(tmp_path, clock)
    op = operation(payload={"api_key": "example-secret-one", "query": "safe"})
    other = operation(payload={"query": "safe", "api_key": "example-secret-two"})
    assert op.operation_id == other.operation_id
    assert op.identity()["payload_hash"] == other.identity()["payload_hash"]
    ticket = journal.begin(op)
    journal.finish(op, ticket["attempt"], C.ToolResult(
        message="The tool failed internally: example-secret-one"))
    raw = (tmp_path / "operations.sqlite3").read_bytes()
    assert b"example-secret-one" not in raw and b"example-secret-two" not in raw
    assert b"api_key" not in raw
    with pytest.raises(C.OperationDenied):
        journal.begin(other)


def make_receipt(now):
    body = dict(
        generated_at_utc=now.isoformat(), operation="signed-flat", environment="production",
        attestor="approved-human", account_identity_fingerprints={"MAIN": "a" * 64},
        positions={"MAIN": 0}, open_orders={"MAIN": 0}, pending_commands={"MAIN": 0},
        permissions=0, arm=False, mainnet=False, executable_commit="b" * 40,
        executable_sha256="c" * 64, return_code=0,
    )
    body["receipt_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    return body


def test_receipt_validation():
    now = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
    receipt = make_receipt(now)
    policy = C.ReceiptPolicy(
        operation="signed-flat", environment="production",
        account_identity_fingerprints={"MAIN": "a" * 64},
        executable_commit="b" * 40, executable_sha256="c" * 64,
        approved_attestors=frozenset({"approved-human"}),
        trusted_receipt_digests=frozenset({receipt["receipt_sha256"]}),
        max_age_seconds=60,
    )
    assert C.validate_receipt(receipt, policy, now=now) == receipt["receipt_sha256"]
    cases = [
        ({**receipt, "attestor": "unapproved"}, now),
        (receipt, now + timedelta(seconds=61)),
        ({**receipt, "positions": {"MAIN": False}}, now),
        ({**receipt, "executable_commit": "d" * 40}, now),
        ({**receipt, "return_code": 1}, now),
        ({**receipt, "api_key": "not-a-real-key"}, now),
        ({**receipt, "credential_path": "/private/key"}, now),
        ({"screenshot": "image.png"}, now),
        ({**receipt, "receipt_sha256": "e" * 64}, now),
    ]
    for invalid, at in cases:
        with pytest.raises(C.OperationDenied):
            C.validate_receipt(invalid, policy, now=at)



def test_job_ack_and_application_timeout_not_transport():
    assert C.classify_result(C.ToolResult(
        http_status=200, job_id="job-123", output_valid=True,
    ))[0] == "OUTCOME_UNKNOWN"
    assert C.classify_result(C.ToolResult(
        host_reached="YES", returncode=42, message="application timeout while computing",
    ))[0] == "APPLICATION_BLOCKED"


def test_retry_driver_and_retry_after(tmp_path):
    clock = Clock()
    journal = ledger(tmp_path, clock, verify_reconciliation=lambda proof: True)
    op = operation("driver")
    calls = []
    waits = []

    def call():
        calls.append(clock())
        if len(calls) == 1:
            return C.ToolResult(message="The tool failed internally")
        if len(calls) == 2:
            return C.ToolResult(http_status=503, retry_after_seconds=75)
        return C.ToolResult(returncode=0, output_valid=True, host_reached="YES")

    def evidence(row):
        return C.Reconciliation(
            row["operation_id"], row["attempt"], row["request_id"], row["job_id"],
            True, True, True, "NOT_PERFORMED", True, True, True, "a" * 64,
        )

    def wait(seconds):
        waits.append(seconds)
        clock.advance(int(seconds))

    result = journal.run_with_retries(op, call, reconcile_attempt=evidence, wait=wait)
    assert result["result"] == "COMPLETED"
    assert waits == [10, 75]
    assert len(calls) == 3
    assert journal.run_with_retries(
        op, call, reconcile_attempt=evidence, wait=wait,
    )["result"] == "COMPLETED"
    assert len(calls) == 3


def test_receipt_requires_independent_authentication_and_keeps_denial(tmp_path):
    now = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
    receipt = make_receipt(now)
    policy = C.ReceiptPolicy(
        operation="signed-flat", environment="production",
        account_identity_fingerprints={"MAIN": "a" * 64},
        executable_commit="b" * 40, executable_sha256="c" * 64,
        approved_attestors=frozenset({"approved-human"}),
        trusted_receipt_digests=frozenset({receipt["receipt_sha256"]}), max_age_seconds=60,
    )
    with pytest.raises(C.OperationDenied):
        C.validate_receipt(
            receipt, replace(policy, trusted_receipt_digests=frozenset()), now=now,
        )
    signature = "A" * 64
    signed_policy = replace(
        policy, trusted_receipt_digests=frozenset(),
        signature_verifier=lambda attestor, raw, sig: (
            attestor == "approved-human" and sig == signature
            and hashlib.sha256(raw).hexdigest() == receipt["receipt_sha256"]
        ),
    )
    assert C.validate_receipt(
        {**receipt, "approved_signature": signature}, signed_policy, now=now,
    ) == receipt["receipt_sha256"]
    with pytest.raises(C.OperationDenied):
        C.validate_receipt(
            {**receipt, "approved_signature": "B" * 64}, signed_policy, now=now,
        )
    journal = ledger(tmp_path, Clock(), verify_owner_retry=lambda *args: True)
    op = operation("signed-flat")
    first = journal.run(op, lambda: C.ToolResult(code="security_denied"))
    assert first["result"] == "SECURITY_DENIED"
    second = journal.run(
        op, lambda: C.ToolResult(code="security_denied"), owner_instruction="owner-approval",
    )
    assert second["retry_budget_remaining"]["owner"] == 0
    assert journal.accept_replacement_receipt(
        op, receipt, policy, now=now,
    ) == receipt["receipt_sha256"]
    assert journal.state(op)["result"] == "SECURITY_DENIED"
    assert journal.state(op)["replacement_receipt_sha256"] == receipt["receipt_sha256"]
    with pytest.raises(C.OperationDenied):
        journal.begin(op, owner_instruction="third")


def test_actual_github_adapter_records_request_and_independent_calls(tmp_path, monkeypatch):
    journal = ledger(tmp_path, Clock())
    monkeypatch.setattr(C, "_operation_ledger", journal)
    calls = []

    def fake_http(path, params, *, observe):
        calls.append(path)
        if path == "/denied":
            observe(C.ToolResult(
                http_status=503, message="BLOCKED_UPSTREAM_OPENAI", request_id="req-denied",
            ))
            raise C.GitHubEvidenceError("explicit denial")
        observe(C.ToolResult(
            http_status=200, returncode=0, output_valid=True, request_id="req-ok",
            host_reached="YES",
        ))
        return {"sha": "a" * 40}

    monkeypatch.setattr(C, "_get_json_http", fake_http)
    with pytest.raises(C.GitHubEvidenceError):
        C._get_json("/denied")
    with pytest.raises(C.OperationDenied):
        C._get_json("/denied")
    assert C._get_json("/commits/main") == {"sha": "a" * 40}
    assert calls == ["/denied", "/commits/main"]
    payload = {"method": "GET", "path": "/denied", "params": {}}
    op = C.OperationSpec(
        logical_id="github-get:" + C.safe_payload_hash(payload),
        tool="urllib.request.urlopen", surface="github-public-api",
        actor="root:public-unauthenticated", transport="https", encoding="json",
        credential_ref="none", side_effect="READ_ONLY", payload=payload,
    )
    row = journal.state(op)
    assert row["result"] == "SECURITY_DENIED"
    assert row["request_id"] == "req-denied"
    assert row["host_reached"] == "UNKNOWN"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux management controller")
def test_actual_management_subprocess_claim_prevents_duplicate(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(INFRA))
    loader = importlib.machinery.SourceFileLoader(
        "classifier_management_controller", str(INFRA / "cripta-release-controller"),
    )
    module_spec = importlib.util.spec_from_loader(loader.name, loader)
    assert module_spec is not None
    management = importlib.util.module_from_spec(module_spec)
    monkeypatch.setitem(sys.modules, loader.name, management)
    loader.exec_module(management)
    journal = management.OperationLedger(tmp_path / "operations.sqlite3", clock=Clock())
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="fixture")

    monkeypatch.setattr(management.subprocess, "run", fake_run)
    management.configure_operation_ledger(journal)
    try:
        read = ["/usr/bin/systemctl", "show", "fixture.service"]
        mutation = ["/usr/bin/systemctl", "start", "fixture.service"]
        assert management._run(read) == "fixture"
        assert management._run(mutation, operation_key="fixture-mutation") == "fixture"
        with pytest.raises(management.OperationDenied):
            management._run(mutation, operation_key="fixture-mutation")
        assert management._run(read) == "fixture"
        with pytest.raises(management.ControllerError, match="SCOPE_UNCLASSIFIED"):
            management._run(mutation)
        assert len(calls) == 3
        assert [call[0] for call in calls] == [read, mutation, read]
    finally:
        management.configure_operation_ledger(None)


def test_secret_argument_values_not_hashed():
    first = operation(payload=["--api-key", "example-key-one", "--query", "x"])
    second = operation(payload=["--api-key", "example-key-two", "--query", "x"])
    assert first.identity()["payload_redacted"] is True
    assert first.identity()["payload_hash"] == second.identity()["payload_hash"]


def github_operation(path="/commits/main"):
    payload = {"method": "GET", "path": path, "params": {}}
    return C.OperationSpec(
        logical_id="github-get:" + C.safe_payload_hash(payload),
        tool="urllib.request.urlopen", surface="github-public-api",
        actor="root:public-unauthenticated", transport="https", encoding="json",
        credential_ref="none", side_effect="READ_ONLY", payload=payload,
    )


def test_github_http_403_rate_limit_requires_actual_provider_evidence(monkeypatch):
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    monkeypatch.setattr(C.time, "time", lambda: 1000.0)
    headers = Message()
    headers["X-RateLimit-Remaining"] = "0"
    headers["X-RateLimit-Reset"] = "1120"
    headers["X-GitHub-Request-Id"] = "req-403"
    for msg, expected in (
        ("API rate limit exceeded for fixture", "TOOL_TRANSIENT"),
        ("Resource not accessible", "SECURITY_DENIED"),
        ("You have exceeded a secondary rate limit", "TOOL_TRANSIENT"),
    ):
        response = C._github_http_error(HTTPError(
            "https://api.github.com", 403, "Forbidden", headers,
            BytesIO(json.dumps({"message": msg}).encode()),
        ))
        assert C.classify_result(response)[0] == expected
        assert response.retry_after_seconds >= 120
        assert response.request_id == "req-403"
        assert not response.message
    assert C.classify_result(C.ToolResult(
        http_status=403, code="rate_limit_error", host_reached="YES",
        request_id="req-403",
    ))[0] == "SECURITY_DENIED"
    assert C.classify_result(C.ToolResult(
        http_status=403, code="github_primary_rate_limit", host_reached="YES",
        request_id="req-403", message="BLOCKED_UPSTREAM_OPENAI",
    ))[0] == "SECURITY_DENIED"


def test_github_rate_limit_defers_exact_read_with_reset_and_preserves_budget(tmp_path):
    clock = Clock()
    op = github_operation()
    journal = ledger(tmp_path, clock)
    ticket = journal.begin(op)
    result = journal.finish(op, ticket["attempt"], C.ToolResult(
        http_status=403, code="github_primary_rate_limit", host_reached="YES",
        request_id="quota-1", retry_after_seconds=120,
    ))
    assert result["result"] == "TOOL_TRANSIENT"
    assert result["retry_reconciled"] is True
    assert result["retry_not_before_monotonic_ns"] == clock.ns + 120_000_000_000
    assert result["provider_code"] == "github_primary_rate_limit"
    assert result["retry_budget_remaining"]["transient"] == 5
    clock.advance(119)
    with pytest.raises(C.OperationDenied):
        journal.begin(op, fresh_read=True)
    clock.advance(1)
    journal = ledger(tmp_path, clock)
    ticket = journal.begin(op, fresh_read=True)
    assert ticket["retry_budget_remaining"]["transient"] == 4
    journal.finish(op, ticket["attempt"], C.ToolResult(
        http_status=200, returncode=0, output_valid=True, host_reached="YES",
    ))
    assert journal.history(op)[0]["http_status"] == 403
    assert journal.state(op)["result"] == "COMPLETED"


def test_reviewed_owner_retry_is_exact_one_use_and_old_denial_is_retained(tmp_path, monkeypatch):
    clock = Clock()
    op = github_operation()
    journal = ledger(tmp_path, clock)
    ticket = journal.begin(op)
    prior = journal.finish(op, ticket["attempt"], C.ToolResult(
        http_status=403, host_reached="YES", request_id="old-denial",
    ))
    assert prior["result"] == "SECURITY_DENIED"
    approval = C.ReviewedGitHubReadRetry.parse(json.dumps({
        "schema_version": 1, "kind": "OWNER_APPROVED_PUBLIC_GITHUB_READ_RETRY",
        "operation_id": op.operation_id, "exact_path_hash": op.identity()["exact_path_hash"],
        "attempt": 1, "request_id": "old-denial", "instruction_id": "owner-approved-retry",
        "expires_at_utc": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
    }))
    journal = ledger(tmp_path, clock)
    journal.set_reviewed_github_retry(replace(approval, request_id="wrong"))
    assert journal.github_retry_instruction(op) is None
    with pytest.raises(C.OperationDenied):
        journal.begin(op, owner_instruction=approval.instruction_id)
    journal = ledger(tmp_path, clock)
    journal.set_reviewed_github_retry(approval)
    assert journal.github_retry_instruction(github_operation("/other")) is None
    assert journal.github_retry_instruction(op) == approval.instruction_id
    calls = []

    def fake_http(path, params, *, observe):
        calls.append(path)
        observe(C.ToolResult(http_status=200, returncode=0, output_valid=True, host_reached="YES"))
        return {"sha": "a" * 40}

    monkeypatch.setattr(C, "_operation_ledger", journal)
    monkeypatch.setattr(C, "_get_json_http", fake_http)
    assert C._get_json("/commits/main") == {"sha": "a" * 40}
    history = journal.history(op)
    assert history[0] == prior
    assert history[1]["owner_retry_used"] is True
    assert journal.github_retry_instruction(op) is None
    assert calls == ["/commits/main"]
    with pytest.raises(C.OperationDenied):
        journal.begin(op, owner_instruction=approval.instruction_id)

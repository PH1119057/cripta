"""DEV 19.6.3: controller operation evidence, no production actors."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "operations/infrastructure/release_controller_github.py"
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
    (dict(http_status=503, message="Этот вызов инструмента был заблокирован системами безопасности OpenAI"),
     "SECURITY_DENIED"),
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

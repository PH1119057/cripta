"""Offline behavior regression for exact SUB WS technical recovery adapter.

All sources here are fakes: no Bybit, production SQL, systemd, gate or ARM.
"""
from __future__ import annotations

import ast
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from operations.monitoring import sub_ws_technical_recovery_adapter as adapter


@pytest.fixture(autouse=True)
def _ready_acl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapter, "_control_acl_ready", lambda: True)


def _sample() -> tuple[datetime, datetime, datetime]:
    now = datetime.now(UTC)
    return now, now - timedelta(minutes=1), now - timedelta(seconds=3)


def test_missing_release_stops_before_any_account_or_signed_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter, "_release", lambda: "")
    monkeypatch.setattr(
        adapter, "_latch_and_reconnect",
        lambda: pytest.fail("should not query blocked account"),
    )
    assert adapter.run_once(now=datetime.now(UTC))["reason"] == (
        "RELEASE_IDENTITY_UNVERIFIED"
    )


def test_no_latch_does_not_call_exchange_or_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter, "_release", lambda: "a" * 40)
    monkeypatch.setattr(adapter, "_latch_and_reconnect", lambda: (None, None))
    monkeypatch.setattr(
        adapter, "P90PrivateProofClient",
        lambda **_kwargs: pytest.fail("not needed"),
    )
    assert adapter.run_once(now=datetime.now(UTC))["state"] == "NO_LATCH"


@pytest.mark.parametrize(
    ("reason", "journal", "expected"),
    [
        ("PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED", None,
         "NONTRANSIENT_ACCOUNT_SAFETY_BLOCK"),
        ("PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN",
         {"attempts": 1, "phase": "PENDING"},
         "PRIOR_RECOVERY_OUTCOME_UNCERTAIN"),
        ("PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN",
         {"attempts": 2, "phase": "IDLE"},
         "RECOVERY_ATTEMPT_BUDGET_EXHAUSTED"),
    ],
)
def test_hard_latch_and_uncertain_operation_never_request_signed_proof(
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    journal: dict[str, object] | None,
    expected: str,
) -> None:
    now, block, event = _sample()
    monkeypatch.setattr(adapter, "_release", lambda: "a" * 40)
    monkeypatch.setattr(
        adapter, "_latch_and_reconnect",
        lambda: ((block, reason), (12, event)),
    )
    monkeypatch.setattr(
        adapter, "_journal", lambda *_args: journal or {"attempts": 0, "phase": "IDLE"},
    )
    monkeypatch.setattr(
        adapter, "_pending_clear_not_committed", lambda _blocked: False,
    )
    monkeypatch.setattr(
        adapter, "P90PrivateProofClient",
        lambda **_kwargs: pytest.fail("signed proof should not be called"),
    )
    assert adapter.run_once(now=now)["reason"] == expected


def test_global_critical_or_unknown_exposure_blocks_before_signed_ipc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, blocked, event = _sample()
    monkeypatch.setattr(adapter, "_release", lambda: "a" * 40)
    monkeypatch.setattr(
        adapter, "_latch_and_reconnect",
        lambda: ((blocked, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"), (3, event)),
    )
    monkeypatch.setattr(
        adapter, "_journal", lambda *_args: {"attempts": 0, "phase": "IDLE"},
    )
    monkeypatch.setattr(adapter, "_independent_lifecycle", lambda *_args: (False, False))
    monkeypatch.setattr(
        adapter, "P90PrivateProofClient",
        lambda **_kwargs: pytest.fail("unknown exposure forbids IPC read"),
    )
    assert adapter.run_once(now=now)["reason"] == (
        "CRITICAL_OR_EXIT_HEALTH_UNVERIFIED"
    )


@pytest.mark.parametrize(("previous_phase", "previous_attempts"), [
    ("IDLE", 0), ("PENDING", 1),
])
@pytest.mark.parametrize("control_reject", [False, True])
def test_verified_flat_recovery_requests_only_scoped_database_transition(
    monkeypatch: pytest.MonkeyPatch,
    previous_phase: str,
    previous_attempts: int,
    control_reject: bool,
) -> None:
    now, blocked, reconnect = _sample()
    source = "bybit:signed-recovery-linear-usdt:exact-account"
    proof = SimpleNamespace(
        trading_account_id=adapter.ACCOUNT,
        private_generation_id="generation-fixture",
        signed_uid="123456",
        source_ref=source,
        observed_at=now,
        positions=(),
        open_orders=0,
        pending_commands=0,
    )
    saves: list[tuple[int, str]] = []
    calls: list[tuple[str, object]] = []

    class FakeCursor:
        def __init__(self, answer: object) -> None:
            self.answer = answer

        def fetchone(self) -> object:
            return self.answer

    class FakeDB:
        def __enter__(self) -> FakeDB:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, params: object = ()) -> FakeCursor:
            calls.append((sql, params))
            assert "ISOLATION LEVEL SERIALIZABLE" in sql or (
                "control.clear_sub_ws_transient_latch" in sql
            )
            if control_reject and "control.clear_sub_ws_transient_latch" in sql:
                raise psycopg.errors.SerializationFailure()
            return FakeCursor((adapter.ACCOUNT,))

        def commit(self) -> None:
            calls.append(("COMMIT", None))

    class FakeProofClient:
        def __init__(self, **kwargs: object) -> None:
            assert kwargs["account"] == adapter.ACCOUNT
            assert kwargs["connector"] == adapter.CONNECTOR

        def read_recovery_account(self) -> SimpleNamespace:
            return proof

    monkeypatch.setattr(adapter, "_release", lambda: "a" * 40)
    monkeypatch.setattr(
        adapter, "_latch_and_reconnect",
        lambda: ((blocked, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"),
                 (41, reconnect)),
    )
    monkeypatch.setattr(
        adapter, "_journal",
        lambda *_args: {"attempts": previous_attempts, "phase": previous_phase},
    )
    monkeypatch.setattr(adapter, "_pending_clear_not_committed",
                        lambda _blocked: True)
    monkeypatch.setattr(adapter, "_independent_lifecycle", lambda _now: (True, True))
    monkeypatch.setattr(
        adapter, "_ws_heartbeat", lambda **_kwargs: now,
    )
    monkeypatch.setattr(
        adapter, "_signed_inventory_matches", lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        adapter, "_generation_and_uid",
        lambda *_args: (
            "123456", "generation-fixture", "COMPLETE",
            now - timedelta(seconds=1), 0, 0,
        ),
    )
    monkeypatch.setattr(
        adapter, "_save",
        lambda **kwargs: saves.append((kwargs["attempts"], kwargs["phase"])),
    )
    monkeypatch.setattr(adapter, "P90PrivateProofClient", FakeProofClient)
    monkeypatch.setattr(adapter.psycopg, "connect", lambda *_args, **_kwargs: FakeDB())
    result = adapter.run_once(now=now)
    if control_reject:
        assert result["state"] == "BLOCKED"
        assert result["reason"] == "RECOVERY_CONTROL_TRANSACTION_REJECTED"
        assert saves == [(previous_attempts + 1, "PENDING"),
                         (previous_attempts + 1, "PENDING"),
                         (previous_attempts, "RETRY_WAIT")]
        assert not any(sql == "COMMIT" for sql, _ in calls)
        return
    assert result["state"] == "RECOVERED"
    assert result["owner_arm_change"] is False
    assert result["gate_change"] is False
    assert result["exchange_mutation"] is False
    assert saves == [(previous_attempts + 1, "PENDING"),
                     (previous_attempts + 1, "COMPLETE")]
    assert sum("control.clear_sub_ws_transient_latch" in sql for sql, _ in calls) == 1
    assert calls[-1] == ("COMMIT", None)


def test_connection_status_file_alone_is_not_signed_exchange_evidence() -> None:
    source = Path(
        "operations/monitoring/sub_ws_technical_recovery_adapter.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert "P90PrivateProofClient(" in source
    assert "read_recovery_account()" in source
    assert "control.clear_sub_ws_transient_latch" in source
    assert "SET TRANSACTION READ ONLY" in source
    assert "ISOLATION LEVEL SERIALIZABLE" in source
    assert "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN" in source
    assert "_sub_hard_faults_clear()" in source
    assert "unknown_open_count" not in source
    assert "protection_states" in source
    assert "_save(" in source
    assert "phase=\"PENDING\"" in source
    assert "os.system" not in source
    assert "subprocess" not in source
    assert "DELETE FROM runtime.account_entry_safety_blocks" not in source
    assert "UPDATE control.execution_gates" not in source
    assert "INSERT INTO control.live_arm_sessions" not in source
    assert len(list(ast.walk(tree))) > 10


def test_signed_open_position_is_not_itself_a_recovery_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    position_id = "POS-verified"
    row = (
        position_id, "LTCUSDT", 0, "Sell", "0.2", "OPEN", "OPEN",
        now - timedelta(minutes=1), "BOUND", position_id,
        "CLAIMED", "exit-fp", now - timedelta(seconds=2), "exit-fp",
    )

    class Cursor:
        def fetchall(self) -> list[tuple[object, ...]]:
            return [row]

    class ReadOnlyDB:
        def __enter__(self) -> ReadOnlyDB:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, params: object = ()) -> Cursor:
            assert "SET TRANSACTION READ ONLY" in sql or (
                "runtime.position_exit_claims" in sql
                and params == (adapter.ACCOUNT,)
            )
            return Cursor()

    monkeypatch.setattr(adapter.psycopg, "connect", lambda *_a, **_k: ReadOnlyDB())
    positions = ({"symbol": "LTCUSDT", "positionIdx": 0,
                  "side": "Sell", "size": "0.1"},)
    assert adapter._signed_inventory_matches(positions, now=now)
    assert not adapter._signed_inventory_matches(
        ({"symbol": "LTCUSDT", "positionIdx": 0, "side": "Buy", "size": "0.1"},),
        now=now,
    )
    assert not adapter._signed_inventory_matches(
        ({"symbol": "LTCUSDT", "positionIdx": 0, "side": "Sell", "size": "0.3"},),
        now=now,
    )


def test_sub_critical_scope_isolated_from_unrelated_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    class Cursor:
        def __init__(self, count: int) -> None:
            self.count = count

        def fetchone(self) -> tuple[int]:
            return (self.count,)

    class ReadOnlyDB:
        def __init__(self, count: int) -> None:
            self.count = count

        def __enter__(self) -> ReadOnlyDB:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, params: object = ()) -> Cursor:
            seen.append(sql)
            if "SET TRANSACTION READ ONLY" not in sql:
                assert params == (adapter.ACCOUNT,)
                assert "exact_ids->>'trading_account_id'=%s" in sql
                assert "fault_scope_kind" in sql
            return Cursor(self.count)

    monkeypatch.setattr(adapter.psycopg, "connect",
                        lambda *_a, **_k: ReadOnlyDB(0))
    assert adapter._sub_hard_faults_clear()
    monkeypatch.setattr(adapter.psycopg, "connect",
                        lambda *_a, **_k: ReadOnlyDB(1))
    assert not adapter._sub_hard_faults_clear()
    assert seen


@pytest.mark.parametrize(("observed", "expected"), [
    ("same", True), ("missing", False), ("relatched", False),
    ("hard", False),
])
def test_pending_reconciliation_serializes_exact_account_latch(
    monkeypatch: pytest.MonkeyPatch, observed: str, expected: bool,
) -> None:
    """No trusted retry until the prior SQL writer has released its lock."""
    blocked_at = datetime.now(UTC) - timedelta(minutes=1)
    rows = {
        "same": (blocked_at, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"),
        "missing": None,
        "relatched": (blocked_at + timedelta(seconds=1),
                      "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"),
        "hard": (blocked_at, "PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED"),
    }
    commands: list[tuple[str, object]] = []

    class Cursor:
        def __init__(self, row: object) -> None:
            self.row = row

        def fetchone(self) -> object:
            return self.row

    class ReadOnlyDB:
        def __enter__(self) -> ReadOnlyDB:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, params: object = ()) -> Cursor:
            commands.append((sql, params))
            if "FROM runtime.account_entry_safety_blocks" in sql:
                return Cursor(rows[observed])
            return Cursor(None)

    monkeypatch.setattr(adapter.psycopg, "connect",
                        lambda *_a, **_k: ReadOnlyDB())
    assert adapter._pending_clear_not_committed(blocked_at) is expected
    assert "SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY" in commands[0][0]
    assert "lock_timeout" in commands[1][0]
    assert "pg_advisory_xact_lock" in commands[2][0]
    assert commands[2][1] == (adapter.ACCOUNT, adapter.CONNECTOR)
    assert "FROM runtime.account_entry_safety_blocks" in commands[3][0]
    assert commands[3][1] == (adapter.ACCOUNT, adapter.CONNECTOR)
    assert len(commands) == 4


def test_pending_reconciliation_lock_failure_never_assumes_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(*_args: object, **_kwargs: object) -> None:
        raise TimeoutError("advisory lock unavailable")

    monkeypatch.setattr(adapter.psycopg, "connect", unavailable)
    with pytest.raises(TimeoutError):
        adapter._pending_clear_not_committed(datetime.now(UTC))


def test_missing_slot_acl_blocks_without_signed_read_or_pending_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, block, event = _sample()
    monkeypatch.setattr(adapter, "_release", lambda: "a" * 40)
    monkeypatch.setattr(
        adapter, "_latch_and_reconnect",
        lambda: ((block, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"), (12, event)),
    )
    monkeypatch.setattr(adapter, "_journal", lambda *_a: {"attempts": 0, "phase": "IDLE"})
    monkeypatch.setattr(adapter, "_control_acl_ready", lambda: False)
    monkeypatch.setattr(adapter, "_save", lambda **_k: pytest.fail("no attempted mutation"))
    monkeypatch.setattr(
        adapter, "P90PrivateProofClient", lambda **_k: pytest.fail("no signed read"),
    )
    assert adapter.run_once(now=now)["reason"] == "RECOVERY_CONTROL_ACL_DENIED"


def test_known_rejection_classification_does_not_assume_unknown_commit_rolled_back() -> None:
    assert adapter._control_rejection(psycopg.errors.SerializationFailure()) == (
        "RECOVERY_CONTROL_TRANSACTION_REJECTED", True,
    )
    assert adapter._control_rejection(psycopg.errors.InsufficientPrivilege()) == (
        "RECOVERY_CONTROL_ACL_DENIED", False,
    )
    assert adapter._control_rejection(psycopg.OperationalError("connection lost")) == (
        "RECOVERY_CONTROL_OUTCOME_UNCERTAIN", False,
    )


def test_retry_wait_requires_cooldown_and_independent_exact_latch_reconciliation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, block, event = _sample()
    monkeypatch.setattr(adapter, "_release", lambda: "a" * 40)
    monkeypatch.setattr(
        adapter, "_latch_and_reconnect",
        lambda: ((block, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"), (12, event)),
    )
    journal = {"attempts": 0, "phase": "RETRY_WAIT",
               "retry_not_before": (now + timedelta(seconds=60)).isoformat()}
    monkeypatch.setattr(adapter, "_journal", lambda *_a: journal)
    monkeypatch.setattr(adapter, "_pending_clear_not_committed", lambda _b: False)
    monkeypatch.setattr(
        adapter, "P90PrivateProofClient", lambda **_k: pytest.fail("no signed read"),
    )
    assert adapter.run_once(now=now)["reason"] == "RECOVERY_RETRY_COOLDOWN"
    assert adapter.run_once(now=now + timedelta(seconds=60))["reason"] == (
        "PRIOR_RECOVERY_OUTCOME_UNCERTAIN"
    )


@pytest.mark.parametrize(("age", "expected"), [
    (60, "OBSERVED_WITHIN_BUDGET"), (61, "OUTSIDE_BUDGET"),
    (-1, "OUTSIDE_BUDGET"),
])
def test_technical_heartbeat_diagnostic_records_age_without_authority(
    monkeypatch: pytest.MonkeyPatch, age: int, expected: str,
) -> None:
    now = datetime(2026, 12, 9, tzinfo=UTC)
    monkeypatch.setattr(adapter, "_json", lambda _p: {
        "identity": {"trading_account_id": adapter.ACCOUNT,
                     "account_connector_id": adapter.CONNECTOR, "state": "READY"},
        "private": {"state": "connected",
                    "last_verified_message_epoch": int(now.timestamp()) - age},
    })
    result = adapter.observe_ws_liveness(now=now)
    assert result["state"] == expected
    assert result["age_seconds"] == age
    assert result["max_age_seconds"] == 60
    assert result["activation_authority"] is False



def _legacy_fixture(monkeypatch, tmp_path):
    blocked = datetime.fromisoformat("2026-12-09T07:51:59.270085+00:00")
    now = blocked + timedelta(hours=1)
    release = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
    journal = {
        "release": release, "blocked_at": blocked.isoformat(), "attempts": 2,
        "phase": "PENDING", "reason": "CONTROL_REQUEST_UNCERTAIN",
    }
    state = tmp_path / "ws_technical.json"
    original = json.dumps(journal, sort_keys=True).encode()
    state.write_bytes(original)
    receipt = {**adapter._LEGACY_REJECTION,
               "journal_sha256": hashlib.sha256(original).hexdigest()}
    monkeypatch.setattr(adapter, "STATE", state)
    monkeypatch.setattr(adapter, "_LEGACY_REJECTION", receipt)
    monkeypatch.setattr(adapter, "_pending_clear_not_committed", lambda _epoch: True)
    return blocked, now, release, state, original


def test_exact_legacy_pending_reconciliation_is_one_shot_and_preserves_original(
    monkeypatch, tmp_path,
):
    blocked, now, release, state, original = _legacy_fixture(monkeypatch, tmp_path)
    assert adapter._reconcile_reviewed_legacy_pending(
        blocked_at=blocked, release=release, now=now,
    )
    archived = list(tmp_path.glob("ws_technical.legacy-*.json"))
    assert len(archived) == 1
    audit = json.loads(archived[0].read_bytes())
    assert bytes.fromhex(audit["original_hex"]) == original
    assert audit["additional_attempts"] == 1
    journal = adapter._journal(blocked, release)
    assert journal["attempts"] == 1 and journal["phase"] == "RETRY_WAIT"
    assert journal["transient_retries_used"] == 1
    assert datetime.fromisoformat(journal["retry_not_before"]) == now + timedelta(seconds=60)
    # Even restoration of the original state cannot re-consume the receipt.
    state.write_bytes(original)
    assert not adapter._reconcile_reviewed_legacy_pending(
        blocked_at=blocked, release=release, now=now,
    )
    assert state.read_bytes() == original


@pytest.mark.parametrize("failure", ["hash", "epoch", "release", "rollback", "acl", "cooldown"])
def test_legacy_pending_reconciliation_refuses_unproven_inputs(monkeypatch, tmp_path, failure):
    blocked, now, release, state, original = _legacy_fixture(monkeypatch, tmp_path)
    if failure == "hash":
        state.write_bytes(original + b" ")
    elif failure == "epoch":
        blocked += timedelta(seconds=1)
    elif failure == "release":
        release = "a" * 40
    elif failure == "rollback":
        monkeypatch.setattr(adapter, "_pending_clear_not_committed", lambda _epoch: False)
    elif failure == "acl":
        monkeypatch.setattr(adapter, "_control_acl_ready", lambda: False)
    elif failure == "cooldown":
        now = datetime.fromisoformat(adapter._LEGACY_REJECTION["rejected_at"][-1])
    before = state.read_bytes()
    assert not adapter._reconcile_reviewed_legacy_pending(
        blocked_at=blocked, release=release, now=now,
    )
    assert state.read_bytes() == before
    assert not list(tmp_path.glob("ws_technical.legacy-*.json"))


def test_legacy_archive_fences_interrupted_journal_write(monkeypatch, tmp_path):
    blocked, now, release, state, original = _legacy_fixture(monkeypatch, tmp_path)
    def fail(**_kwargs):
        raise OSError("interrupted")
    monkeypatch.setattr(adapter, "_save", fail)
    with pytest.raises(OSError, match="interrupted"):
        adapter._reconcile_reviewed_legacy_pending(
            blocked_at=blocked, release=release, now=now,
        )
    assert state.read_bytes() == original
    assert not adapter._reconcile_reviewed_legacy_pending(
        blocked_at=blocked, release=release, now=now,
    )


def test_exhausted_pending_other_epoch_never_receives_legacy_retry(monkeypatch):
    now, blocked, event = _sample()
    monkeypatch.setattr(adapter, "_release", lambda: "a" * 40)
    monkeypatch.setattr(adapter, "_latch_and_reconnect", lambda: (
        (blocked, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"), (3, event),
    ))
    monkeypatch.setattr(adapter, "_journal", lambda *_args: {
        "attempts": 2, "phase": "PENDING", "reason": "CONTROL_REQUEST_UNCERTAIN",
        "transient_retries_used": 1,
    })
    monkeypatch.setattr(adapter, "_pending_clear_not_committed", lambda _epoch: True)
    monkeypatch.setattr(adapter, "P90PrivateProofClient",
                        lambda **kw: pytest.fail("no signed proof after exhaustion"))
    assert adapter.run_once(now=now)["reason"] == "RECOVERY_ATTEMPT_BUDGET_EXHAUSTED"



@pytest.mark.parametrize("reason", [
    "RECOVERY_CONTROL_ACL_DENIED",
    "RECOVERY_CONTROL_OUTCOME_UNCERTAIN",
    "SUB_WS_TECHNICAL_RESUME_SIGNED_UID_MISMATCH",
    "SUB_WS_TECHNICAL_RESUME_LOADED_RELEASE_UNVERIFIED",
])
def test_pending_typed_rejection_without_retry_receipt_is_fail_closed(monkeypatch, reason):
    now, blocked, event = _sample()
    monkeypatch.setattr(adapter, "_release", lambda: "a" * 40)
    monkeypatch.setattr(adapter, "_latch_and_reconnect", lambda: (
        (blocked, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"), (3, event),
    ))
    monkeypatch.setattr(adapter, "_journal", lambda *_args: {
        "attempts": 1, "phase": "PENDING", "reason": reason,
        "transient_retries_used": 0,
    })
    monkeypatch.setattr(adapter, "_pending_clear_not_committed", lambda _epoch: True)
    monkeypatch.setattr(adapter, "P90PrivateProofClient",
                        lambda **kw: pytest.fail("no implicit retry of typed rejection"))
    assert adapter.run_once(now=now)["reason"] == (
        "RECOVERY_PENDING_REJECTION_REQUIRES_RECONCILIATION"
    )

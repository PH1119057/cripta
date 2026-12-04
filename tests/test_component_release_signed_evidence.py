"""Component evidence assembly: synthetic signed peer, no real Exchange or DB."""
from __future__ import annotations

import importlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from bybit_workbench.universal_exit.p90l90_real_private_ipc import P90PrivateFlatBlocked

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
evidence = importlib.import_module("component_release_signed_evidence")
AT = datetime(2026, 12, 3, 12, tzinfo=UTC)
ROUTES = {"MAIN": ("main", "cm", "101"), "SUB": ("sub", "cs", "102")}
FINANCIAL = dict.fromkeys(
    ("mainnet", "permissions", "arms", "account_arms", "queued", "running"), 0,
)


def read(account, connector):
    return SimpleNamespace(
        trading_account_id=account, signed_uid="101" if account == "main" else "102",
        source_ref="bybit:signed-flat-linear-usdt:exact-account", observed_at=AT,
        open_positions=0, open_orders=0, pending_commands=0,
    )


def test_independent_flat_and_recovery_identity_parity():
    signed, digests = evidence._collect_pair(ROUTES, read, clock=lambda: AT)
    proof = {"account_position_counts": {"MAIN": 0, "SUB": 0},
             "account_position_identity_and_protection_sha256": digests}
    result = evidence._finalize(
        signed, digests, FINANCIAL,
        recovery_read=lambda: {"existing_position_recovery_snapshot": proof},
        clock=lambda: AT,
    )
    assert result["recovery_snapshot"] == proof
    assert all(p["state"] == "FLAT" for p in result["signed"].values())
    proof["account_position_identity_and_protection_sha256"] = dict(digests, SUB="wrong")
    with pytest.raises(RuntimeError, match="FLAT_RECOVERY_IDENTITY_MISMATCH"):
        evidence._finalize(
            signed, digests, FINANCIAL,
            recovery_read=lambda: {"existing_position_recovery_snapshot": proof},
            clock=lambda: AT,
        )


def test_typed_refusal_never_fabricates_recovery_and_other_account_is_checked():
    calls = []

    def refused(account, connector):
        calls.append(account)
        if account == "main":
            raise P90PrivateFlatBlocked("P90_REAL_FLAT_RECONCILIATION_READ_UNAVAILABLE")
        return read(account, connector)

    signed, digests = evidence._collect_pair(ROUTES, refused, clock=lambda: AT)
    assert calls == ["main", "sub"]
    result = evidence._finalize(
        signed, digests, FINANCIAL,
        recovery_read=lambda: pytest.fail("must not synthesize recovery"),
        clock=lambda: AT,
    )
    assert result["recovery_snapshot"] is None
    assert result["signed"]["MAIN"]["error_type"] == "P90PrivateFlatBlocked"
    assert result["signed"]["SUB"]["state"] == "FLAT"
    with pytest.raises(RuntimeError, match="FLAT_PROOF_STALE_SUB"):
        evidence._finalize(
            signed, digests, FINANCIAL, recovery_read=lambda: pytest.fail("unexpected read"),
            clock=lambda: AT + timedelta(seconds=16),
        )


def test_nonflat_or_wrong_uid_is_never_positive_evidence():
    def wrong(account, connector):
        result = read(account, connector)
        result.signed_uid = "999"
        return result

    with pytest.raises(RuntimeError, match="FLAT_PROOF_INVALID_MAIN"):
        evidence._collect_pair(ROUTES, wrong, clock=lambda: AT)


def test_observer_reads_independent_accounts_in_parallel_without_relaxing_proof():
    from threading import Barrier

    both = Barrier(2, timeout=2)

    def concurrent_read(account, connector):
        both.wait()
        return read(account, connector)

    signed, digests = evidence._collect_pair(
        ROUTES, concurrent_read, clock=lambda: AT, parallel_accounts=True,
    )
    assert set(digests) == {"MAIN", "SUB"}
    assert all(p["state"] == "FLAT" for p in signed.values())
    with pytest.raises(RuntimeError, match="FLAT_PROOF_INVALID_MAIN"):
        evidence._collect_pair(
            ROUTES, concurrent_read, clock=lambda: AT + timedelta(seconds=16),
            parallel_accounts=True,
        )


def test_parallel_transport_refusal_remains_terminal_and_checks_both_accounts():
    from threading import Barrier

    from bybit_workbench.universal_exit.p90l90_real_private_ipc import P90PrivateIpcUnverified

    both = Barrier(2, timeout=2)

    def refused(account, connector):
        both.wait()
        if account == "sub":
            raise P90PrivateIpcUnverified("P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE")
        return read(account, connector)

    with pytest.raises(P90PrivateIpcUnverified, match="TRANSPORT_UNAVAILABLE"):
        evidence._collect_pair(
            ROUTES, refused, clock=lambda: AT, parallel_accounts=True,
        )

"""Credential-local read-only component-release evidence.

The caller MUST run this module from the verified immutable client closure
as the canonical cripta actor. No service mutation, credential export, order
submission or authorization is available. The output carries only sanitized
account/protection digests and exact current inventory/gate evidence.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from component_release_exit_signed_preflight import collect_current_signed_exit_preflight_once

_LABELS = ("MAIN", "SUB")


def _deny(code: str) -> None:
    raise RuntimeError("COMPONENT_SIGNED_EVIDENCE_" + code)


def _identity_digest(label: str, account: str, uid: str) -> str:
    # Exact same identity serialization as the canonical Exit recovery owner,
    # for a proven empty inventory only. Never synthesize a recovery snapshot.
    return hashlib.sha256(json.dumps(
        [label, account, uid, []], separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")).hexdigest()


def _collect_pair(
    routes: dict[str, tuple[str, str, str]],
    read: Callable[[str, str], Any],
    *,
    clock: Callable[[], datetime], parallel_accounts: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    from bybit_workbench.universal_exit.p90l90_real_private_ipc import (
        P90PrivateFlatBlocked,
        P90PrivateIpcUnverified,
    )

    if (
        set(routes) != set(_LABELS)
        or len({row[0] for row in routes.values()}) != 2
        or len({row[1] for row in routes.values()}) != 2
        or len({row[2] for row in routes.values()}) != 2
        or any(not all(isinstance(v, str) and v for v in row) for row in routes.values())
    ):
        _deny("ACCOUNT_ROUTE_IDENTITY")
    signed: dict[str, Any] = {}
    digests: dict[str, str] = {}

    def read_one(label: str) -> tuple[Any, Exception | None]:
        account, connector, _ = routes[label]
        try:
            return read(account, connector), None
        except Exception as exc:
            return None, exc

    if parallel_accounts:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = dict(zip(_LABELS, executor.map(read_one, _LABELS), strict=True))
    else:
        results = None
    for label in _LABELS:
        account, _, uid = routes[label]
        try:
            proof, error = results[label] if results is not None else read_one(label)
            if error is not None:
                raise error
        except P90PrivateFlatBlocked as exc:
            signed[label] = {
                "state": "UNVERIFIED", "positions": None, "orders": None,
                "commands": None, "error_type": "P90PrivateFlatBlocked",
                "error_code": str(exc),
            }
            continue
        except Exception as exc:
            if parallel_accounts and isinstance(exc, P90PrivateIpcUnverified):
                raise
            signed[label] = {
                "state": "UNVERIFIED", "positions": None, "orders": None,
                "commands": None, "error_type": "UNVERIFIED",
                "error_code": "UNVERIFIED",
            }
            continue
        counts = (proof.open_positions, proof.open_orders, proof.pending_commands)
        if (
            proof.trading_account_id != account
            or proof.signed_uid != uid
            or proof.source_ref != "bybit:signed-flat-linear-usdt:exact-account"
            or not all(type(v) is int and v == 0 for v in counts)
            or not isinstance(proof.observed_at, datetime)
            or proof.observed_at.utcoffset() is None
            or not 0 <= (clock() - proof.observed_at).total_seconds() <= 15
        ):
            _deny("FLAT_PROOF_INVALID_" + label)
        signed[label] = {
            "state": "FLAT", "positions": 0, "orders": 0, "commands": 0,
            "observed_at": proof.observed_at.astimezone(UTC).isoformat(),
        }
        digests[label] = _identity_digest(label, account, uid)
    return signed, digests


def _finalize(
    signed: dict[str, Any], digests: dict[str, str], financial: dict[str, int],
    *, recovery_read: Callable[[], dict[str, Any]], clock: Callable[[], datetime],
) -> dict[str, Any]:
    expected_keys = {"mainnet", "permissions", "arms", "account_arms", "queued", "running"}
    if set(financial) != expected_keys or any(
        type(v) is not int or v != 0 for v in financial.values()
    ):
        _deny("FINANCIAL_GATE_DRIFT")
    recovery = None
    if set(digests) == set(_LABELS):
        recovery = recovery_read()["existing_position_recovery_snapshot"]
        if (
            recovery.get("account_position_counts") != {"MAIN": 0, "SUB": 0}
            or recovery.get("account_position_identity_and_protection_sha256") != digests
        ):
            _deny("FLAT_RECOVERY_IDENTITY_MISMATCH")
    now = clock()
    for label, proof in signed.items():
        if proof["state"] == "FLAT":
            at = datetime.fromisoformat(proof["observed_at"])
            if not 0 <= (now - at).total_seconds() <= 15:
                _deny("FLAT_PROOF_STALE_" + label)
    return {
        "signed": signed, "recovery_snapshot": recovery,
        "financial": financial, "observed_at": now.astimezone(UTC).isoformat(),
    }


def collect_component_signed_evidence_once(
    *, observer_release: bool = False,
) -> dict[str, Any]:
    """Canonical real GET/SELECT using the loaded, version-pinned client."""
    if sys.platform != "linux":
        _deny("LINUX_ACTOR_REQUIRED")
    import pwd

    import psycopg

    from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
    from bybit_workbench.universal_entry.p90l90_real_account_routes import (
        read_p90_real_account_routes,
    )
    from bybit_workbench.universal_entry.p90l90_real_contract_v3 import VERSION
    from bybit_workbench.universal_entry.runtime_loader import load_active_strategy_bundles
    from bybit_workbench.universal_exit.p90l90_real_private_ipc import (
        P90_ACCOUNT_PROOF_TIMEOUT_SECONDS,
        P90PrivateProofClient,
    )

    # Transport wait may use the existing protocol ceiling for management.
    # Neither the peer proof freshness (15s) nor final pair parity changes.
    proof_timeout = P90_ACCOUNT_PROOF_TIMEOUT_SECONDS if observer_release else 8.0

    if os.geteuid() == 0 or os.geteuid() != pwd.getpwnam("cripta").pw_uid:
        _deny("CRIPTA_ACTOR_REQUIRED")
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5",
        options=(
            "-c default_transaction_read_only=on "
            "-c statement_timeout=3000 -c lock_timeout=1000"
        ),
    ) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if db.execute(
            "SELECT current_user,current_database(),current_setting('transaction_read_only')"
        ).fetchone() != ("cripta", "cripta", "on"):
            _deny("DB_ACTOR_UNVERIFIED")
        bundles = tuple(
            b for b in load_active_strategy_bundles(db)
            if b.card.strategy_version == VERSION and b.card.strategy_id in (MAIN_ID, SUB_ID)
        )
        if len(bundles) != 2:
            _deny("ACCOUNT_BINDINGS_UNVERIFIED")
        routes = read_p90_real_account_routes(db, bundles=bundles, at=datetime.now(UTC))
        route_ids = {
            label: (str(route.trading_account_id), str(route.account_connector_id),
                    str(route.registered_exchange_uid))
            for label, route in (("MAIN", routes.main), ("SUB", routes.sub))
        }
        signed, digests = _collect_pair(
            route_ids,
            lambda account, connector: P90PrivateProofClient(
                account=account, connector=connector, timeout_seconds=proof_timeout,
            ).read_flat_account(),
            clock=lambda: datetime.now(UTC), parallel_accounts=observer_release,
        )
        if db.execute(
            "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
        ).fetchone() != (False,):
            _deny("MAINNET_GATE")
        financial = {"mainnet": 0}
        for name, query in (
            ("permissions",
             "SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled"),
            ("arms", "SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'"),
            ("account_arms",
             "SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'"),
            ("queued", "SELECT count(*) FROM runtime.trade_commands WHERE state='queued'"),
            ("running", "SELECT count(*) FROM runtime.trade_commands WHERE state='running'"),
        ):
            if db.execute(query).fetchone() != (0,):
                _deny("GATE_" + name.upper())
            financial[name] = 0
        db.rollback()
    return _finalize(
        signed, digests, financial,
        recovery_read=lambda: collect_current_signed_exit_preflight_once(
            proof_timeout=proof_timeout, parallel_accounts=observer_release,
        ),
        clock=lambda: datetime.now(UTC),
    )


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("COMPONENT_SIGNED_EVIDENCE_NO_ARGUMENTS")
    try:
        print(json.dumps(collect_component_signed_evidence_once(), sort_keys=True))
    except Exception:
        # No underlying HTTP/DB traceback or credential material on the wire.
        raise SystemExit("COMPONENT_SIGNED_EVIDENCE_UNVERIFIED") from None

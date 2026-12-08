"""Read-only R06 legacy/candidate comparison; never accepts a divergence."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from bybit_workbench.universal_entry.r06_directed_input import DirectedCheckpointInput
from bybit_workbench.universal_entry.r06_financial_promotion import (
    R06FinancialPromotionBlocked,
    _r06_checkpoint,
)


def compare_r06_checkpoint(
    connection: Any, *, bundle: Any, loaded_release_commit: str,
    directed: DirectedCheckpointInput,
    legacy_reader: Callable[..., tuple[str, int, int, int]],
    legacy_blocked: type[Exception],
) -> dict[str, Any]:
    if (connection.execute("SHOW transaction_isolation").fetchone() != ("repeatable read",)
            or connection.execute("SHOW transaction_read_only").fetchone() != ("on",)):
        raise RuntimeError("R06_SHADOW_REQUIRES_ATOMIC_READ_ONLY")
    legacy: tuple[str, int, int, int] | None = None
    candidate: tuple[str, int, int, int] | None = None
    legacy_reason = None
    directed_reason = None
    try:
        legacy = legacy_reader(connection, bundle=bundle,
                               loaded_release_commit=loaded_release_commit, lock=False)
    except legacy_blocked as exc:
        legacy_reason = str(exc)
    try:
        candidate = _r06_checkpoint(
            connection, bundle=bundle, loaded_release_commit=loaded_release_commit,
            lock=False, directed_checkpoint=directed,
        )
    except R06FinancialPromotionBlocked as exc:
        directed_reason = str(exc)
    return {
        "consumer": directed.consumer.component_id,
        "strategy_id": bundle.card.strategy_id,
        "legacy_state": "COMPATIBLE" if legacy is not None else "BLOCKED_INPUT_CONTRACT",
        "legacy_reason": legacy_reason,
        "directed_state": "COMPATIBLE" if candidate is not None else "BLOCKED_INPUT_CONTRACT",
        "directed_reason": directed_reason,
        "legacy_checkpoint": legacy, "directed_checkpoint": candidate,
        "parity": legacy is not None and legacy == candidate,
        "trading_effect": "NONE", "activation_authority": False,
    }

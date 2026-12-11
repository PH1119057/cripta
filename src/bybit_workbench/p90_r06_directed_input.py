"""Directed R06 checkpoint input, never a financial authorization.

Construct only from an independently verified selected runtime receipt and
loaded consumer identity. No legacy fallback when a directed input is used.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from bybit_workbench.component_compatibility_registry import (
    ComponentRelease,
    ResolutionState,
    resolve_receipt_input,
)
from bybit_workbench.component_registry_runtime import RuntimeSelection
from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID
from bybit_workbench.p90_component_contracts import r06_checkpoint_requirement

from .universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from .universal_entry.p90l90_real_contract_v3 import VERSION

_SESSION = re.compile(r"[a-f0-9]{32}\Z")
_SHA = re.compile(r"[a-f0-9]{40}\Z")


class DirectedCheckpointBlocked(RuntimeError):
    pass


def _need(ok: bool, code: str) -> None:
    if not ok:
        raise DirectedCheckpointBlocked("BLOCKED_INPUT_CONTRACT:" + code)


@dataclass(frozen=True, slots=True)
class DirectedCheckpointInput:
    """The trusted runtime reader first verifies the selected receipt."""

    consumer: ComponentRelease
    receipt: Mapping[str, Any]

    @classmethod
    def from_online_selection(cls, selected: RuntimeSelection) -> DirectedCheckpointInput:
        """Runtime admission path; offline inspection cannot create a trading input."""
        selected.require_online()
        return cls(selected.release, selected.receipt())

    def provider(self, *, strategy_id: str, gateway: bool) -> ComponentRelease:
        expected = {MAIN_ID: "ENTRY_MAIN", SUB_ID: "ENTRY_SUB"}.get(strategy_id)
        _need(expected is not None and self.consumer.component_id ==
              ("GATEWAY" if gateway else expected), "R06_CONSUMER_SCOPE")
        requirement = r06_checkpoint_requirement(self.consumer)
        decision = resolve_receipt_input(
            receipt=self.receipt, consumer=self.consumer, requirement=requirement,
        )
        if decision.state != ResolutionState.COMPATIBLE or decision.provider is None:
            raise DirectedCheckpointBlocked(
                "BLOCKED_INPUT_CONTRACT:r06-checkpoint:" + decision.reason
            )
        return decision.provider

    def verify_checkpoint(
        self, connection: Any, *, bundle: Any, row: Any, gateway: bool = False,
    ) -> None:
        """Preserve existing checkpoint lock, immutable plan and physical lineage."""
        provider = self.provider(strategy_id=bundle.card.strategy_id, gateway=gateway)
        _need(bundle.card.strategy_version == VERSION and len(row) == 7,
              "R06_CHECKPOINT_SCOPE")
        session, frame, index, publication, entry, exit_plan, writer = (
            row[i] for i in range(7)
        )
        _need(isinstance(session, str) and _SESSION.fullmatch(session) is not None
              and type(frame) is int and frame >= 0 and type(index) is int and index >= 0
              and type(publication) is int and publication > 0
              and entry == bundle.entry_plan.entry_plan_fingerprint
              and exit_plan == bundle.exit_plan.exit_plan_fingerprint,
              "R06_CHECKPOINT_SHAPE")
        _need(writer == provider.source_commit, "R06_CHECKPOINT_PROVIDER_IDENTITY")
        rows = connection.execute(
            """SELECT p.source_session_id,
                      p.producer_release_commit AS publication_producer_commit,
                      s.producer_release_commit AS active_producer_commit,
                      p.publication_status
                 FROM analytics.market_publications p
                 JOIN analytics.native_public_trade_source_sessions s
                   ON s.source_session_id=p.source_session_id
                WHERE p.publication_id=%s AND p.source_session_id=%s
                  AND p.market_source_id=%s AND s.market_source_id=%s
                  AND s.state='ACTIVE'""",
            (publication, session, BYBIT_PUBLIC_MARKET_SOURCE_ID,
             BYBIT_PUBLIC_MARKET_SOURCE_ID),
        ).fetchall()
        _need(len(rows) == 1 and len(rows[0]) == 4, "R06_PUBLICATION_IDENTITY")
        source_session, pub_producer, active_producer, status = (rows[0][i] for i in range(4))
        _need(source_session == session and isinstance(pub_producer, str)
              and _SHA.fullmatch(pub_producer) is not None and pub_producer == active_producer
              and status == "WATERMARKS_ONLY", "R06_PUBLICATION_LINEAGE")


def read_directed_checkpoint(
    connection: Any, *, bundle: Any, directed: DirectedCheckpointInput,
    lock: bool, gateway: bool = False,
) -> tuple[str, int, int, int]:
    """Alternative input reader, outside the frozen legacy consumer inventory.

    Preserve the existing checkpoint row-lock boundary. Do not install this
    reader as the financial path until the controller and scoped receipt
    admission are accepted. A rejected input never falls back to the legacy
    equality/allowlist predicate.
    """
    suffix = " FOR SHARE OF cp" if lock else ""
    rows = connection.execute(
        """SELECT cp.source_session_id,cp.frame_number,cp.frame_index,
                  cp.last_publication_id,cp.entry_plan_fingerprint,
                  cp.exit_plan_fingerprint,cp.consumer_release_commit
             FROM strategy_entry.p90_scoped_native_consumer_checkpoints cp
             JOIN analytics.native_public_trade_source_sessions s
               ON s.source_session_id=cp.source_session_id
            WHERE cp.strategy_id=%s AND cp.strategy_version=%s
              AND s.state='ACTIVE'"""
        + suffix,
        (bundle.card.strategy_id, bundle.card.strategy_version),
    ).fetchall()
    _need(len(rows) == 1, "R06_CURRENT_CHECKPOINT_MISSING")
    row = rows[0]
    try:
        directed.verify_checkpoint(connection, bundle=bundle, row=row, gateway=gateway)
    except ValueError as exc:
        raise DirectedCheckpointBlocked(
            "BLOCKED_INPUT_CONTRACT:r06-checkpoint:CONSUMER_IDENTITY"
        ) from exc
    return str(row[0]), int(row[1]), int(row[2]), int(row[3])

"""Directed Gateway reads of R06 and account Entry evidence.

The Gateway never writes the disarmed baseline. A selected provider identity
is distinct from the Gateway executable and the historical financial cohort.
No registry DML, legacy fallback, or permission/ARM/Exchange mutation.
"""
from __future__ import annotations

import grp
import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .component_compatibility_registry import ComponentRelease, ResolutionState
from .component_registry_runtime import (
    RuntimeReceiptReader,
    RuntimeRegistryBlocked,
    RuntimeSelection,
)
from .gateway_component_manifest import RELEASES, verify_manifest
from .gateway_dependency_binding import verify_interpreter
from .p90_component_contracts import declared_requirements
from .p90_r06_directed_input import DirectedCheckpointInput, read_directed_checkpoint
from .p90_registry_entry_input import service_password
from .universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from .universal_entry.r06_financial_promotion import require_disarmed_baseline

_GATEWAY_UNITS = frozenset({
    "cripta-dashboard.service",
    "cripta-gateway-prearm@evidence.service",
})
_ACCOUNTS = {MAIN_ID: "main", SUB_ID: "sub"}


def _need(ok: bool, code: str) -> None:
    if not ok:
        raise RuntimeRegistryBlocked("BLOCKED_INPUT_CONTRACT:GATEWAY_" + code)


def loaded_gateway_release() -> ComponentRelease:
    """Prove own sealed artifact and loaded dependency, not another component."""
    root = Path(__file__).resolve().parents[2]
    _need(root.parent == RELEASES, "ROOT")
    body, artifact = verify_manifest(root, Path("/srv/cripta/source_checkout"))
    dependency = verify_interpreter(root, body)
    _need(dependency is not None, "DEPENDENCY")
    assert dependency is not None
    closure = dependency.name
    _need(body.get("dependency_digest") == closure, "DEPENDENCY")
    relative = Path(__file__).resolve().relative_to(root).as_posix()
    _need(body["source_files"].get(relative) ==
          hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), "SOURCE")
    identity = hashlib.sha256(json.dumps(
        ["GATEWAY", root.name, artifact, closure], separators=(",", ":"),
    ).encode("ascii")).hexdigest()
    return ComponentRelease("GATEWAY", "artifact-" + identity, root.name, artifact, closure)


class GatewayInputs:
    """One immutable, online receipt for one technical evidence pass."""

    def __init__(
        self, *, identity: Callable[[], ComponentRelease], reader: RuntimeReceiptReader,
        password: Callable[[str], str],
    ):
        self._identity = identity
        self._reader = reader
        self._password = password
        self._selection: RuntimeSelection | None = None

    @classmethod
    def production(cls, unit: str) -> GatewayInputs:
        _need(unit in _GATEWAY_UNITS, "UNIT")
        return cls(identity=loaded_gateway_release,
                   reader=RuntimeReceiptReader.production(reader_gid=grp.getgrnam("cripta").gr_gid),
                   password=lambda role: service_password(unit, role))

    def refresh(self) -> None:
        self._selection = None
        release = self._identity()
        _need(release.component_id == "GATEWAY", "SCOPE")
        selected = self._reader.read_authenticated_local(release, approved_password=self._password)
        selected.require_online()
        _need(selected.release == release, "LOADED_IDENTITY")
        for required in declared_requirements(release):
            decision = selected.resolve(required)
            _need(decision.state == ResolutionState.COMPATIBLE and decision.provider is not None,
                  "INPUT:" + required.requirement_id + ":" + decision.reason)
        self._reader.assert_current(selected)
        self._selection = selected
        try:
            for strategy in _ACCOUNTS:
                self.entry_provider(strategy)
        except Exception:
            self._selection = None
            raise

    def _current(self) -> RuntimeSelection:
        selected = self._selection
        _need(selected is not None, "SELECTION_REQUIRED")
        assert selected is not None
        self._reader.assert_current(selected)
        return selected

    def assert_current(self) -> None:
        self._current()

    def _provider(self, selected: RuntimeSelection, lane: str) -> ComponentRelease:
        requirements = tuple(r for r in declared_requirements(selected.release)
                             if r.requirement_id == lane)
        _need(len(requirements) == 1, "LANE_SCOPE")
        decision = selected.resolve(requirements[0])
        _need(decision.state == ResolutionState.COMPATIBLE and decision.provider is not None,
              "INPUT:" + lane + ":" + decision.reason)
        assert decision.provider is not None
        return decision.provider

    def entry_provider(self, strategy_id: str) -> ComponentRelease:
        account = _ACCOUNTS.get(strategy_id)
        _need(account is not None, "STRATEGY_SCOPE")
        assert account is not None
        selected = self._current()
        baseline = self._provider(selected, "entry-" + account + "-baseline")
        health = self._provider(selected, "entry-" + account + "-health")
        _need(baseline == health and baseline.component_id == "ENTRY_" + account.upper(),
              "ENTRY_PROVIDER_SPLIT")
        return baseline

    def read_baseline(
        self, connection: Any, *, strategy_id: str, trading_account_id: str, now: datetime,
    ) -> dict[str, object]:
        selected = self._current()
        provider = self.entry_provider(strategy_id)

        def checkpoint(db: Any, *, bundle: Any, loaded_release_commit: str,
                       lock: bool) -> tuple[str, int, int, int]:
            _need(not lock and bundle.card.strategy_id == strategy_id
                  and loaded_release_commit == provider.source_commit, "BASELINE_SCOPE")
            _need(self._current() == selected, "SELECTION_CHANGED")
            return read_directed_checkpoint(
                db, bundle=bundle, directed=DirectedCheckpointInput.from_online_selection(selected),
                lock=False, gateway=True,
            )

        result = require_disarmed_baseline(
            connection, trading_account_id=trading_account_id,
            loaded_release_commit=provider.source_commit, now=now, checkpoint_reader=checkpoint,
        )
        _need(result["strategy_id"] == strategy_id
              and result["trading_account_id"] == trading_account_id, "BASELINE_ROUTE")
        _need(self._current() == selected, "SELECTION_CHANGED")
        return result

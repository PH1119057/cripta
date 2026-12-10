"""Fixed source provenance for the six remaining #865 input lanes.

This is diagnostic evidence only. A matching Git blob is not an executable
contract proof, nor does it permit a registry selection or financial action.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping

ENTRY = "operations/connectivity/universal_entry_consumer.py"
PRIVATE = "operations/connectivity/private_runtime.py"
EXIT = "operations/connectivity/universal_exit_consumer.py"
CONTINUOUS = "operations/connectivity/p90_r06_exit_owner.py"
FIRSTFILL = "operations/connectivity/p90_real_independent_exit.py"
NATIVE = "operations/monitoring/native_public_trade_source.py"
BROKER = "operations/monitoring/p90l90_real_postfill_source_broker.py"
POSTFILL_CLIENT = "operations/connectivity/p90l90_real_postfill_source_client.py"
ENTRY_LIB = "src/bybit_workbench/universal_entry/"
EXIT_LIB = "src/bybit_workbench/universal_exit/"
MARKET_LIB = "src/bybit_workbench/market_data/"
POSITION = "src/bybit_workbench/strategy_position.py"
BINDING = "src/bybit_workbench/strategy_position_binding.py"

_ENTRY_CONSUMER = (PRIVATE, BINDING)
_ENTRY_PROVIDER = (ENTRY, ENTRY_LIB + "execution_bridge.py")
_EXIT_CONSUMER = (PRIVATE, EXIT_LIB + "execution_bridge.py", EXIT_LIB + "execution_store.py",
                  EXIT_LIB + "p90l90_exchange_safety.py")
_EXIT_PROVIDER = (EXIT, CONTINUOUS, FIRSTFILL, EXIT_LIB + "p90l90_real_exit_execution.py",
                  EXIT_LIB + "execution_bridge.py", EXIT_LIB + "execution_store.py")
# (provider, contract id, consumer files, provider files)
_SCOPE = {
    ("PRIVATE_RUNTIME", "entry-main-command"): (
        "ENTRY_MAIN", "p90.entry.execution-command", _ENTRY_CONSUMER, _ENTRY_PROVIDER),
    ("PRIVATE_RUNTIME", "entry-sub-command"): (
        "ENTRY_SUB", "p90.entry.execution-command", _ENTRY_CONSUMER, _ENTRY_PROVIDER),
    ("PRIVATE_RUNTIME", "exit-command"): (
        "EXIT", "p90.exit.execution-command", _EXIT_CONSUMER, _EXIT_PROVIDER),
    ("EXIT", "private-position"): (
        "PRIVATE_RUNTIME", "p90.private.protected-position",
        (CONTINUOUS, EXIT_LIB + "p90l90_real_position_provider.py", EXIT_LIB + "loader.py",
         EXIT_LIB + "p90l90_real_observation.py",
         "src/bybit_workbench/exchange_position_identity.py"),
        (PRIVATE, POSITION, BINDING)),
    ("EXIT", "postfill-source"): (
        "MARKET_SOURCE", "p90.market.postfill-window",
        (FIRSTFILL, POSTFILL_CLIENT, EXIT_LIB + "p90l90_real_private_ipc.py",
         EXIT_LIB + "p90l90_real_postfill_port.py",
         MARKET_LIB + "p90l90_real_publication_postfill.py",
         MARKET_LIB + "p90l90_real_publication_parity.py"),
        (NATIVE, BROKER, EXIT_LIB + "p90l90_real_private_ipc.py",
         EXIT_LIB + "p90l90_real_observation.py", ENTRY_LIB + "trade_mirror.py",
         MARKET_LIB + "p90l90_real_durable_postfill_source.py",
         MARKET_LIB + "p90l90_real_publication_postfill.py")),
    ("EXIT", "native-mfe-closed5m"): (
        "MARKET_SOURCE", "p90.market.native-mfe-closed5m",
        (CONTINUOUS, MARKET_LIB + "entry_publication_reader.py",
         ENTRY_LIB + "p90l90_scoped_native_source.py", EXIT_LIB + "p90l90_real_mfe.py",
         EXIT_LIB + "p90l90_real_mfe_ledger.py", EXIT_LIB + "p90l90_real_closed_exit_port.py"),
        (NATIVE, MARKET_LIB + "market_publication.py",
         "operations/monitoring/public_market_source_union_capture.py")),
}


class RemainingSourceBlocked(RuntimeError):
    pass


def remaining_lanes() -> frozenset[tuple[str, str]]:
    return frozenset(_SCOPE)


def source_pairs() -> frozenset[tuple[str, str]]:
    return frozenset(
        (component, path)
        for (consumer, _), (provider, _, inputs, outputs) in _SCOPE.items()
        for component, files in ((consumer, inputs), (provider, outputs))
        for path in files
    )


def verify_source_bytes(
    installed: Mapping[tuple[str, str], bytes], reviewed: Mapping[tuple[str, str], bytes],
) -> dict[tuple[str, str], str]:
    """Only accept the complete fixed scope, never infer behavior from equality."""
    if set(installed) != source_pairs() or set(reviewed) != source_pairs():
        raise RemainingSourceBlocked("REMAINING_SOURCE_SCOPE")
    result = {}
    for key in sorted(installed):
        raw = installed[key]
        if not raw or len(raw) > 1024 * 1024 or raw != reviewed[key]:
            raise RemainingSourceBlocked("REMAINING_SOURCE_BYTES:" + ":".join(key))
        result[key] = hashlib.sha256(raw).hexdigest()
    return result


def require_endpoint_attestation(reviewed_lanes: frozenset[tuple[str, str]]) -> None:
    """Until executable endpoint probes exist, no declaration-only admission."""
    if remaining_lanes() & reviewed_lanes:
        raise RemainingSourceBlocked("REMAINING_ENDPOINT_ATTESTATION_NOT_IMPLEMENTED")


def source_diagnostics(plan, inventory, installed, reviewed):
    """Bind diagnostics to the exact inventory, directed receipt and generation."""
    from dataclasses import asdict

    from bybit_workbench.component_compatibility_registry import (
        ResolutionState,
        resolve_receipt_input,
    )
    from bybit_workbench.p90_component_contracts import declared_requirements
    from component_registry_backfill import inventory_digest
    from component_registry_receipts import parse

    files = verify_source_bytes(installed, reviewed)
    physical = inventory_digest(inventory)
    members = {member.component: member for member in inventory}
    index = parse(plan.index)
    receipts = dict(plan.receipts)
    rows = []
    for (consumer, lane), (provider, contract, inputs, outputs) in sorted(_SCOPE.items()):
        if consumer not in members or provider not in members:
            raise RemainingSourceBlocked("REMAINING_SOURCE_MEMBER")
        cr, pr = members[consumer].release(), members[provider].release()
        raw = receipts[consumer]
        receipt_digest = hashlib.sha256(raw).hexdigest()
        if (index["members"][consumer]["release"] != asdict(cr)
                or index["members"][provider]["release"] != asdict(pr)
                or index["members"][consumer]["receipt_digest"] != receipt_digest):
            raise RemainingSourceBlocked("REMAINING_SOURCE_IDENTITY")
        requirements = [r for r in declared_requirements(cr) if r.requirement_id == lane]
        if (len(requirements) != 1 or requirements[0].contract_id != contract
                or requirements[0].provider_component_id != provider):
            raise RemainingSourceBlocked("REMAINING_SOURCE_CONTRACT")
        result = resolve_receipt_input(receipt=parse(raw), consumer=cr, requirement=requirements[0])
        if (result.state != ResolutionState.COMPATIBLE or result.provider != pr
                or result.generation_id != plan.generation_id):
            raise RemainingSourceBlocked("REMAINING_SOURCE_RESOLUTION")
        rows.append({
            "evidence_kind": "REMAINING_ENDPOINT_SOURCE_DIAGNOSTIC",
            "consumer": consumer, "lane": lane, "contract_id": contract,
            "generation_id": result.generation_id, "receipt_sha256": receipt_digest,
            "inventory_sha256": physical,
            "consumer_release": asdict(cr), "provider_release": asdict(pr),
            "consumer_sources": {path: files[(consumer, path)] for path in inputs},
            "provider_sources": {path: files[(provider, path)] for path in outputs},
            "endpoint_attestation": "NOT_VERIFIED", "trading_effect": "NONE",
            "activation_authority": False,
        })
    return tuple(rows)


def collect_source_diagnostics(*, components, git_bytes, source_check, inventory, plan):
    """Read-only, fixed source scope under the existing controller actor."""
    import os

    from component_registry_backfill import (
        _protected_chain,
        _protected_read,
        inventory_digest,
    )
    from component_registry_private_proof_collector import _check_process_root

    if os.geteuid() != 0:
        raise RemainingSourceBlocked("REMAINING_SOURCE_ACTOR")
    before = inventory_digest(inventory)
    members = {member.component: member for member in inventory}
    roots = {}
    installed = {}
    reviewed = {}
    source_check()
    for component, path in sorted(source_pairs()):
        member = members.get(component)
        if member is None:
            raise RemainingSourceBlocked("REMAINING_SOURCE_MEMBER")
        root = components / component.lower() / "releases" / member.source_commit
        roots[component] = root
        _protected_chain(root / path.rsplit("/", 1)[0])
        _check_process_root(member, root)
        installed[component, path] = _protected_read(root / path, maximum=1024 * 1024)
        reviewed[component, path] = git_bytes("show", member.source_commit + ":" + path)
    for component, root in roots.items():
        _check_process_root(members[component], root)
    source_check()
    if inventory_digest(inventory) != before:
        raise RemainingSourceBlocked("REMAINING_SOURCE_INVENTORY_DRIFT")
    return source_diagnostics(plan, inventory, installed, reviewed)

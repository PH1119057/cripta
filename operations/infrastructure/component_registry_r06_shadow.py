"""Read-only R06 legacy/candidate comparison; never accepts a divergence."""
from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any

from bybit_workbench.component_compatibility_registry import ComponentRelease
from bybit_workbench.p90_r06_directed_input import (
    DirectedCheckpointBlocked,
    DirectedCheckpointInput,
    read_directed_checkpoint,
)
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID


def compare_r06_checkpoint(
    connection: Any, *, bundle: Any, loaded_release_commit: str,
    directed: DirectedCheckpointInput,
    legacy_reader: Callable[..., tuple[str, int, int, int]],
    legacy_blocked: type[Exception], gateway: bool = False,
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
        candidate = read_directed_checkpoint(
            connection, bundle=bundle, lock=False, directed=directed, gateway=gateway,
        )
    except DirectedCheckpointBlocked as exc:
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


_LEGACY_EQUALITY_READER_SHA256 = "561602097b48b5ce8170b3d876093f1fd849d8626d83b779c31dc71b0fa8ff96"


class LegacyEqualityProofBlocked(RuntimeError):
    """The historical equality-only rejection has not been proved."""


def attest_entry_r06_legacy_equality(
    connection: Any, *, bundle: Any, directed: DirectedCheckpointInput,
    installed_source: bytes, reviewed_source: bytes, verified_gateway_cohort: str | None = None,
) -> dict[str, Any]:
    """Prove the exact historical Entry reader's false negative, in shadow only.

    The physical attestor supplies installed bytes and their independently
    verified Git counterpart. Only the reviewed equality-only SELECT function
    is executed, never the surrounding financial module. The second legacy
    call is a read-only counterfactual, not a change of loaded identity or a
    runtime fallback. This evidence is not an activation permission.
    """
    gateway = directed.consumer.component_id == "GATEWAY"
    if gateway:
        # Fixed historical global status/financial cohort, independently read
        # from the attested loaded Gateway process, NOT its executable hash.
        if verified_gateway_cohort != "8bd45e9874d6ce811d7261ee152fc2c43729e1b9":
            raise LegacyEqualityProofBlocked("R06_EQUALITY_GATEWAY_COHORT")
        legacy_commit = verified_gateway_cohort
    else:
        if (directed.consumer.component_id not in {"ENTRY_MAIN", "ENTRY_SUB"}
                or verified_gateway_cohort is not None):
            raise LegacyEqualityProofBlocked("R06_EQUALITY_CONSUMER_SCOPE")
        legacy_commit = directed.consumer.source_commit
    if (not installed_source or installed_source != reviewed_source
            or len(installed_source) > 1024 * 1024):
        raise LegacyEqualityProofBlocked("R06_EQUALITY_SOURCE_IDENTITY")
    try:
        source = installed_source.decode("utf-8")
        tree = ast.parse(source)
        readers = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                   and node.name == "_r06_checkpoint"]
        if len(readers) != 1 or readers[0].decorator_list:
            raise LegacyEqualityProofBlocked("R06_EQUALITY_READER_IDENTITY")
        segment = ast.get_source_segment(source, readers[0])
        if (segment is None or hashlib.sha256(segment.encode("utf-8")).hexdigest()
                != _LEGACY_EQUALITY_READER_SHA256):
            raise LegacyEqualityProofBlocked("R06_EQUALITY_READER_IDENTITY")
    except (UnicodeError, SyntaxError, ValueError) as exc:
        raise LegacyEqualityProofBlocked("R06_EQUALITY_SOURCE_FORMAT") from exc

    # Execute the independently byte-matched, fixed historical SELECT alone.
    # No module-level code, other functions, or request-supplied expression.
    namespace: dict[str, Any] = {
        "Any": Any, "R06FinancialPromotionBlocked": LegacyEqualityProofBlocked,
    }
    exec(compile(segment, "<reviewed-r06-equality-reader>", "exec"), namespace)
    legacy_reader = namespace["_r06_checkpoint"]
    provider = directed.provider(strategy_id=bundle.card.strategy_id, gateway=gateway)
    if provider.source_commit == legacy_commit:
        raise LegacyEqualityProofBlocked("R06_EQUALITY_NO_IDENTITY_DRIFT")
    comparison = compare_r06_checkpoint(
        connection, bundle=bundle, loaded_release_commit=legacy_commit,
        directed=directed, legacy_reader=legacy_reader,
        legacy_blocked=LegacyEqualityProofBlocked, gateway=gateway,
    )
    if (comparison["legacy_reason"] != "R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT"
            or comparison["directed_state"] != "COMPATIBLE"):
        raise LegacyEqualityProofBlocked("R06_EQUALITY_DIVERGENCE_UNPROVEN")
    try:
        counterfactual = legacy_reader(
            connection, bundle=bundle, loaded_release_commit=provider.source_commit, lock=False,
        )
    except LegacyEqualityProofBlocked as exc:
        raise LegacyEqualityProofBlocked("R06_EQUALITY_COUNTERFACTUAL_BLOCKED") from exc
    if counterfactual != comparison["directed_checkpoint"]:
        raise LegacyEqualityProofBlocked("R06_EQUALITY_CHECKPOINT_DRIFT")
    receipt = json.dumps(directed.receipt, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
    return {
        **comparison,
        "evidence_kind": "R06_LEGACY_EXECUTABLE_EQUALITY_ONLY",
        "consumer_release": asdict(directed.consumer),
        "provider_release": asdict(provider),
        "generation_id": directed.receipt["generation_id"],
        "receipt_sha256": hashlib.sha256(receipt).hexdigest(),
        "legacy_reader_sha256": _LEGACY_EQUALITY_READER_SHA256,
        "installed_source_sha256": hashlib.sha256(installed_source).hexdigest(),
        "counterfactual_checkpoint": counterfactual,
        "legacy_loaded_commit": legacy_commit,
    }


def attest_initial_r06_batch(
    connection: Any, *, plan: Any, releases: Mapping[str, ComponentRelease],
    bundles: tuple[Any, ...], installed_readers: Mapping[str, bytes],
    reviewed_readers: Mapping[str, bytes], verified_gateway_cohort: str,
) -> tuple[dict[str, Any], ...]:
    """Collect the four historical R06 comparisons in one read-only snapshot.

    Only the fixed initial migration scope is admitted. The controller supplies
    independently verified physical releases, installed/Git reader bytes and
    the Gateway's observed legacy cohort. The draft plan is not an activation.
    """
    from component_registry_receipts import digest, parse

    consumers = {"ENTRY_MAIN", "ENTRY_SUB", "GATEWAY"}
    if (set(releases) != consumers | {"ENTRY_OBSERVER"}
            or set(installed_readers) != consumers or set(reviewed_readers) != consumers
            or any(name != release.component_id for name, release in releases.items())
            or plan.previous_generation is not None or plan.rollback_of is not None):
        raise LegacyEqualityProofBlocked("R06_BATCH_SCOPE")
    strategies = {bundle.card.strategy_id: bundle for bundle in bundles}
    if len(bundles) != 2 or set(strategies) != {MAIN_ID, SUB_ID}:
        raise LegacyEqualityProofBlocked("R06_BATCH_STRATEGIES")
    if (connection.execute("SHOW transaction_isolation").fetchone() != ("repeatable read",)
            or connection.execute("SHOW transaction_read_only").fetchone() != ("on",)):
        raise LegacyEqualityProofBlocked("R06_BATCH_ATOMIC_READ_ONLY")
    index = parse(plan.index)
    receipts = dict(plan.receipts)
    if (index.get("generation_id") != plan.generation_id
            or len(receipts) != len(plan.receipts)
            or not set(releases) <= set(receipts)):
        raise LegacyEqualityProofBlocked("R06_BATCH_GENERATION")
    for name, release in releases.items():
        member = index["members"].get(name)
        raw = receipts[name]
        body = parse(raw)
        if (member != {"release": asdict(release), "receipt_digest": digest(raw)}
                or body.get("release") != asdict(release)
                or body.get("generation_id") != plan.generation_id):
            raise LegacyEqualityProofBlocked("R06_BATCH_MEMBER")
    proofs = []
    points: dict[str, tuple[Any, ...]] = {}
    for component, strategy in (
        ("ENTRY_MAIN", MAIN_ID), ("ENTRY_SUB", SUB_ID),
        ("GATEWAY", MAIN_ID), ("GATEWAY", SUB_ID),
    ):
        directed = DirectedCheckpointInput(releases[component], parse(receipts[component]))
        if directed.provider(strategy_id=strategy, gateway=component == "GATEWAY") != (
            releases["ENTRY_OBSERVER"]
        ):
            raise LegacyEqualityProofBlocked("R06_BATCH_PROVIDER")
        proof = attest_entry_r06_legacy_equality(
            connection, bundle=strategies[strategy], directed=directed,
            installed_source=installed_readers[component],
            reviewed_source=reviewed_readers[component],
            verified_gateway_cohort=verified_gateway_cohort if component == "GATEWAY" else None,
        )
        point = tuple(proof["directed_checkpoint"])
        if points.setdefault(strategy, point) != point:
            raise LegacyEqualityProofBlocked("R06_BATCH_CHECKPOINT_SPLIT")
        proofs.append(proof)
    if points[MAIN_ID][0] != points[SUB_ID][0]:
        raise LegacyEqualityProofBlocked("R06_BATCH_SESSION_SPLIT")
    return tuple(proofs)

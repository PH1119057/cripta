"""Read-only R06 legacy/candidate comparison; never accepts a divergence."""
from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import datetime
from typing import TYPE_CHECKING, Any

from bybit_workbench.component_compatibility_registry import ComponentRelease
if TYPE_CHECKING:
    from bybit_workbench.component_registry_runtime import RuntimeSelection
    from bybit_workbench.p90_r06_directed_input import DirectedCheckpointInput

# Fixed historical route IDs for initial receipt verification; the live reader
# separately checks its actual Strategy bundle against this scope.
MAIN_ID = "p90l90_legacy_main_ltc_inj"
SUB_ID = "p90l90_legacy_sub_dot_arb_apt"


def compare_r06_checkpoint(
    connection: Any, *, bundle: Any, loaded_release_commit: str,
    directed: DirectedCheckpointInput,
    legacy_reader: Callable[..., tuple[str, int, int, int]],
    legacy_blocked: type[Exception], gateway: bool = False,
) -> dict[str, Any]:
    from bybit_workbench.p90_r06_directed_input import (
        DirectedCheckpointBlocked,
        read_directed_checkpoint,
    )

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

    from bybit_workbench.p90_r06_directed_input import DirectedCheckpointInput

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

# The baseline protocol is distinct from its current financial readiness.
# The historical Entry/Gateway module has an unchanged route and baseline
# predicate; only the R06 input adapter changes in this migration.
_BASELINE_BLOB = "62c7fb38556f04f2df8727beaa62099946b45b6d"
_BASELINE_ROUTES = {
    MAIN_ID: ("ENTRY_MAIN", "entry-main-baseline", "ta-2122c81ecff14f3b85b102db605212f7"),
    SUB_ID: ("ENTRY_SUB", "entry-sub-baseline", "ta-853ac5fcd58185697396d33cd57459fa"),
}
_BASELINE_NOT_CURRENT = "R06_FINANCIAL_DISARMED_BASELINE_NOT_CURRENT"


def _baseline_need(ok: bool, code: str) -> None:
    if not ok:
        raise LegacyEqualityProofBlocked("BASELINE_SHADOW_" + code)


def _baseline_source(source: bytes, current: bytes) -> str:
    """Verify exact historical reader and writer semantics, no execution of writer."""
    blob = hashlib.sha1(b"blob " + str(len(source)).encode("ascii") + b"\0" + source).hexdigest()
    _baseline_need(blob == _BASELINE_BLOB, "SOURCE_IDENTITY")

    def function(raw: bytes, name: str) -> str:
        text = raw.decode("utf-8")
        nodes = [n for n in ast.parse(text).body
                 if isinstance(n, ast.FunctionDef) and n.name == name and not n.decorator_list]
        _baseline_need(len(nodes) == 1, "FUNCTION_IDENTITY")
        segment = ast.get_source_segment(text, nodes[0])
        assert segment is not None
        return segment

    for name in ("_route_bundle", "_gate_enabled", "require_disarmed_baseline",
                 "sync_disarmed_baseline"):
        old, new = function(source, name), function(current, name)
        if name in ("require_disarmed_baseline", "sync_disarmed_baseline"):
            new = new.replace(
                "    checkpoint_reader: Callable[..., tuple[str, int, int, int]] | None = None,\n",
                "",
            ).replace(
                "    checkpoint = checkpoint_reader if checkpoint_reader is not None else _r06_checkpoint\n",
                "",
            ).replace(" = checkpoint(\n", " = _r06_checkpoint(\n")
        _baseline_need(ast.dump(ast.parse(old)) == ast.dump(ast.parse(new)), "PREDICATE_DRIFT")
    return function(source, "require_disarmed_baseline")


def baseline_lanes() -> frozenset[tuple[str, str]]:
    return frozenset(("GATEWAY", route[1]) for route in _BASELINE_ROUTES.values())


def _baseline_point(raw: Any) -> tuple[str, int, int, int]:
    import re

    _baseline_need(isinstance(raw, (tuple, list)) and len(raw) == 4
                   and isinstance(raw[0], str) and re.fullmatch(r"[a-f0-9]{32}", raw[0]) is not None
                   and all(type(n) is int and n >= 0 for n in raw[1:]) and raw[3] > 0, "POINT")
    return raw[0], raw[1], raw[2], raw[3]


def _baseline_provider(plan: Any, strategy: str) -> tuple[ComponentRelease, ComponentRelease, bytes]:
    from component_registry_receipts import digest, parse

    from bybit_workbench.component_compatibility_registry import (
        ResolutionState,
        resolve_receipt_input,
    )
    from bybit_workbench.p90_component_contracts import ENTRY_BASELINE

    component, lane, _ = _BASELINE_ROUTES[strategy]
    members = parse(plan.index)["members"]
    consumer = ComponentRelease(**members["GATEWAY"]["release"])
    provider = ComponentRelease(**members[component]["release"])
    raw = dict(plan.receipts)["GATEWAY"]
    decision = resolve_receipt_input(
        receipt=parse(raw), consumer=consumer,
        requirement=ENTRY_BASELINE.requires(consumer, lane, component),
    )
    _baseline_need(decision.state == ResolutionState.COMPATIBLE and decision.provider == provider
                   and decision.generation_id == plan.generation_id
                   and digest(raw) == members["GATEWAY"]["receipt_digest"], "PROVIDER")
    return consumer, provider, raw


def _baseline_ready(row: Mapping[str, Any], point: tuple[str, int, int, int]) -> bool:
    previous = _baseline_point(row["checkpoint"])
    _baseline_need(previous == point or (
        (previous[0] != point[0] and previous[3] < point[3]) or
        (previous[0] == point[0] and previous[1:3] < point[1:3] and previous[3] <= point[3])
    ), "FUTURE_OR_CONFLICT")
    return previous == point


def attest_gateway_baseline_shadow(
    connection: Any, *, plan: Any, installed_readers: Mapping[str, bytes],
    reviewed_readers: Mapping[str, bytes], verified_gateway_cohort: str,
    observed_at: Any, reviewed_promotion_source: bytes | None = None,
) -> tuple[dict[str, Any], ...]:
    """Compare the unchanged baseline predicate after independently proving R06.

    Historical legacy R06 equality rejection is a separate lane. Its
    counterfactual current source input is used ONLY here to isolate the
    baseline predicate. Stale baseline remains NOT_CURRENT in both readers.
    No baseline write, permission, ARM, Exchange call or readiness waiver.
    """
    from datetime import UTC, datetime
    from pathlib import Path

    from bybit_workbench.p90_r06_directed_input import (
        DirectedCheckpointInput,
        read_directed_checkpoint,
    )
    from bybit_workbench.universal_entry import r06_financial_promotion as promotion

    _baseline_need(set(installed_readers) == set(reviewed_readers) ==
                   {"GATEWAY", "ENTRY_MAIN", "ENTRY_SUB"}, "SCOPE")
    _baseline_need(all(installed_readers[k] == reviewed_readers[k] ==
                       installed_readers["GATEWAY"] for k in installed_readers), "SOURCE_IDENTITY")
    current_path = Path(promotion.__file__)
    loaded_source = current_path.read_bytes()
    current_reader = promotion.require_disarmed_baseline
    if reviewed_promotion_source is None:
        segment = _baseline_source(installed_readers["GATEWAY"], loaded_source)
    else:
        # The fixed peer collector runs from the attested historical package.
        # Its current comparison is only the reviewed SELECT predicate, not
        # a whole candidate financial module or a runtime input adapter.
        _baseline_need(loaded_source == installed_readers["GATEWAY"]
                       and 0 < len(reviewed_promotion_source) <= 1024 * 1024,
                       "LOADED_HISTORICAL_READER")
        segment = _baseline_source(loaded_source, reviewed_promotion_source)
        tree = ast.parse(reviewed_promotion_source.decode("utf-8"))
        nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name == "require_disarmed_baseline" and not node.decorator_list]
        _baseline_need(len(nodes) == 1, "CURRENT_READER")

        def refuse_legacy_fallback(*args: Any, **kwargs: Any) -> Any:
            raise LegacyEqualityProofBlocked("BASELINE_SHADOW_DIRECTED_READER_REQUIRED")

        current_namespace: dict[str, Any] = {
            "Any": Any, "Callable": Callable, "datetime": datetime, "UTC": UTC,
            "_route_bundle": promotion._route_bundle,
            "_r06_checkpoint": refuse_legacy_fallback,
            "R06FinancialPromotionBlocked": promotion.R06FinancialPromotionBlocked,
        }
        exec(compile(ast.Module(body=nodes, type_ignores=[]),
                     "<reviewed-current-baseline-predicate>", "exec"), current_namespace)
        current_reader = current_namespace["require_disarmed_baseline"]
    _baseline_need(connection.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
                   and connection.execute("SHOW transaction_read_only").fetchone() == ("on",),
                   "ATOMIC_READ_ONLY")
    _baseline_need(observed_at.utcoffset() is not None, "CLOCK")

    # Fixed negative readiness is admissible as compatibility evidence ONLY
    # for the disarmed initial migration, never as operational PREARM proof.
    gate = connection.execute(
        "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
    ).fetchone()
    arms = connection.execute(
        "SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'"
    ).fetchone()
    permissions = connection.execute(
        "SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled=true"
    ).fetchone()
    disarmed = gate is not None and gate[0] == 0 and arms == (0,) and permissions == (0,)
    result = []
    for strategy, (component, lane, account) in _BASELINE_ROUTES.items():
        consumer, provider, raw = _baseline_provider(plan, strategy)
        _baseline_need(provider.source_commit == verified_gateway_cohort, "LEGACY_COHORT")
        directed = DirectedCheckpointInput(consumer, json.loads(raw))
        route = promotion._route_bundle(connection, trading_account_id=account, now=observed_at)
        _baseline_need(route is not None, "ACCOUNT_ROUTE")
        assert route is not None
        bundle, binding = route
        _baseline_need(bundle.card.strategy_id == strategy and binding.trading_account_id == account,
                       "ACCOUNT_ROUTE")
        proof = attest_entry_r06_legacy_equality(
            connection, bundle=bundle, directed=directed,
            installed_source=installed_readers["GATEWAY"],
            reviewed_source=reviewed_readers["GATEWAY"],
            verified_gateway_cohort=verified_gateway_cohort,
        )
        point = _baseline_point(proof["directed_checkpoint"])
        rows = connection.execute(
            """SELECT strategy_activation_id,strategy_execution_binding_id,
                      source_session_id,frame_number,frame_index,last_publication_id,
                      consumer_release_commit,state,updated_at
                 FROM strategy_entry.p90_r06_financial_promotion_checkpoints
                WHERE trading_account_id=%s AND strategy_id=%s AND strategy_version=%s""",
            (account, strategy, bundle.card.strategy_version),
        ).fetchall()
        _baseline_need(len(rows) == 1 and len(rows[0]) == 9, "ROW")
        a, b, session, frame, index, pub, writer, state, updated = rows[0]
        _baseline_need(a == bundle.activation.activation_id
                       and b == binding.strategy_execution_binding_id
                       and writer == provider.source_commit and state == "DISARMED_BASELINE"
                       and isinstance(updated, datetime) and updated.utcoffset() is not None
                       and updated <= observed_at, "ROW_IDENTITY")
        row = {"activation": a, "binding": b, "checkpoint": [session, frame, index, pub],
               "writer": writer, "state": state, "updated_at": updated.isoformat()}
        ready = _baseline_ready(row, point)
        _baseline_need(ready or disarmed, "STALE_WHILE_ARMED")

        def checkpoint(db: Any, *, bundle: Any, loaded_release_commit: str,
                       lock: bool) -> tuple[str, int, int, int]:
            _baseline_need(not lock and bundle.card.strategy_id == strategy
                           and loaded_release_commit == provider.source_commit, "READ_SCOPE")
            actual = read_directed_checkpoint(db, bundle=bundle, directed=directed,
                                              lock=False, gateway=True)
            _baseline_need(actual == point, "SNAPSHOT_SPLIT")
            return actual

        # Historical baseline SELECT only, with the already proven
        # counterfactual upstream checkpoint. No historical module executed.
        namespace: dict[str, Any] = {
            "Any": Any, "datetime": datetime, "UTC": UTC,
            "_route_bundle": promotion._route_bundle, "_r06_checkpoint": checkpoint,
            "R06FinancialPromotionBlocked": promotion.R06FinancialPromotionBlocked,
        }
        exec(compile(segment, "<reviewed-baseline-predicate>", "exec"), namespace)
        kwargs = dict(trading_account_id=account, loaded_release_commit=provider.source_commit,
                      now=observed_at)
        outcomes = []
        for reader, extra in ((namespace["require_disarmed_baseline"], {}),
                              (current_reader, {"checkpoint_reader": checkpoint})):
            try:
                value = reader(connection, **kwargs, **extra)
                outcomes.append(("READY", value))
            except promotion.R06FinancialPromotionBlocked as exc:
                outcomes.append((str(exc), None))
        _baseline_need(outcomes[0] == outcomes[1]
                       and outcomes[0][0] == ("READY" if ready else _BASELINE_NOT_CURRENT),
                       "READINESS_PARITY")
        result.append({
            "evidence_kind": "GATEWAY_BASELINE_PREDICATE_PARITY", "consumer": "GATEWAY",
            "lane": lane, "strategy_id": strategy, "account": account,
            "generation_id": plan.generation_id, "consumer_release": asdict(consumer),
            "provider_release": asdict(provider), "receipt_sha256": hashlib.sha256(raw).hexdigest(),
            "historical_blob": _BASELINE_BLOB, "checked_at": observed_at.isoformat(),
            "current_checkpoint": list(point), "baseline": row,
            "legacy_r06_reason": proof["legacy_reason"],
            "legacy_baseline_result": outcomes[0][0], "directed_baseline_result": outcomes[1][0],
            "baseline_ready": ready, "disarmed": disarmed,
            "trading_effect": "NONE", "activation_authority": False,
        })
    return tuple(result)


def verify_baseline_shadow(
    plan: Any, legacy: Mapping[tuple[str, str], str], reviewed_lanes: frozenset[tuple[str, str]],
    evidence: tuple[Mapping[str, Any], ...], r06_equality: tuple[Mapping[str, Any], ...],
) -> None:
    """Bind the two predicate comparisons to the already validated R06 evidence."""
    from datetime import datetime

    scope = baseline_lanes() & reviewed_lanes
    _baseline_need(not scope or scope == baseline_lanes(), "SCOPE")
    seen = set()
    checked = None
    for proof in evidence:
        _baseline_need(isinstance(proof, Mapping), "EVIDENCE_FORMAT")
        strategy = proof.get("strategy_id")
        _baseline_need(isinstance(strategy, str) and strategy in _BASELINE_ROUTES, "STRATEGY")
        assert isinstance(strategy, str)
        _, lane, account = _BASELINE_ROUTES[strategy]
        key = ("GATEWAY", lane)
        _baseline_need(key in scope and key not in seen and proof.get("lane") == lane
                       and proof.get("consumer") == "GATEWAY" and proof.get("account") == account,
                       "SCOPE")
        consumer, provider, raw = _baseline_provider(plan, strategy)
        _baseline_need(proof.get("evidence_kind") == "GATEWAY_BASELINE_PREDICATE_PARITY"
                       and proof.get("generation_id") == plan.generation_id
                       and proof.get("consumer_release") == asdict(consumer)
                       and proof.get("provider_release") == asdict(provider)
                       and proof.get("receipt_sha256") == hashlib.sha256(raw).hexdigest()
                       and proof.get("historical_blob") == _BASELINE_BLOB
                       and proof.get("activation_authority") is False
                       and proof.get("trading_effect") == "NONE"
                       and legacy[key] == "COMPATIBLE", "EVIDENCE_IDENTITY")
        matches = [r for r in r06_equality if r.get("consumer") == "GATEWAY"
                   and r.get("strategy_id") == strategy]
        _baseline_need(len(matches) == 1, "R06_EVIDENCE")
        point = _baseline_point(proof["current_checkpoint"])
        _baseline_need(point == _baseline_point(matches[0]["directed_checkpoint"])
                       and matches[0]["receipt_sha256"] == proof["receipt_sha256"]
                       and matches[0]["legacy_loaded_commit"] == provider.source_commit
                       and proof.get("legacy_r06_reason") == matches[0]["legacy_reason"] ==
                       "R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT", "R06_EVIDENCE")
        row = proof.get("baseline")
        _baseline_need(isinstance(row, Mapping)
                       and set(row) == {"activation", "binding", "checkpoint", "writer", "state", "updated_at"}
                       and all(isinstance(row.get(k), str) and bool(row[k]) for k in ("activation", "binding"))
                       and row.get("writer") == provider.source_commit
                       and row.get("state") == "DISARMED_BASELINE", "ROW_IDENTITY")
        assert isinstance(row, Mapping)
        try:
            now = datetime.fromisoformat(proof["checked_at"])
            updated = datetime.fromisoformat(row["updated_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise LegacyEqualityProofBlocked("BASELINE_SHADOW_CLOCK") from exc
        _baseline_need(now.utcoffset() is not None and updated.utcoffset() is not None
                       and updated <= now and (checked is None or now == checked), "CLOCK")
        checked = now
        ready = _baseline_ready(row, point)
        _baseline_need(proof.get("baseline_ready") is ready
                       and (ready or proof.get("disarmed") is True)
                       and proof.get("legacy_baseline_result") == proof.get("directed_baseline_result")
                       == ("READY" if ready else _BASELINE_NOT_CURRENT), "READINESS_PARITY")
        seen.add(key)
    _baseline_need(seen == scope, "COVERAGE")


def attest_entry_selected_baseline(
    connection: Any, *, selected: RuntimeSelection, generation_id: str,
    observed_at: datetime, started_at: datetime,
) -> dict[str, Any]:
    """Read-only stage 7 proof after selection, distinct from mechanical liveness.

    Caller must supply the actual authenticated, current consumer selection
    and independently verify the loaded invocation and neighbor preservation.
    Never use this predicate during a pending mechanical cutover, as an ARM
    decision, or to repair the baseline by writing it from the controller.
    """
    from bybit_workbench.component_compatibility_registry import ResolutionState
    from bybit_workbench.p90_component_contracts import declared_requirements
    from bybit_workbench.p90_r06_directed_input import (
        DirectedCheckpointInput,
        read_directed_checkpoint,
    )
    from bybit_workbench.universal_entry import r06_financial_promotion as promotion

    _baseline_need(
        connection.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
        and connection.execute("SHOW transaction_read_only").fetchone() == ("on",)
        and connection.execute("SELECT current_user, session_user").fetchone()
        == ("cripta", "cripta"), "ENTRY_SELECTED_ACTOR",
    )
    _baseline_need(
        observed_at.utcoffset() is not None and started_at.utcoffset() is not None
        and started_at <= observed_at, "ENTRY_SELECTED_CLOCK",
    )
    _baseline_need(selected.database_verified
                   and selected.control_plane == "VERIFIED_DB_SELECTION",
                   "ENTRY_SELECTED_ONLINE")
    consumer = selected.release
    routes = [(strategy, route[2]) for strategy, route in _BASELINE_ROUTES.items()
              if route[0] == consumer.component_id]
    _baseline_need(len(routes) == 1, "ENTRY_SELECTED_SCOPE")
    strategy, account = routes[0]
    _baseline_need(selected.receipt().get("generation_id") == generation_id,
                   "ENTRY_SELECTED_GENERATION")
    requirements = declared_requirements(consumer)
    _baseline_need(len(requirements) == 2, "ENTRY_SELECTED_REQUIREMENTS")
    for required in requirements:
        decision = selected.resolve(required)
        _baseline_need(decision.state == ResolutionState.COMPATIBLE
                       and decision.provider is not None
                       and decision.generation_id == generation_id,
                       "ENTRY_SELECTED_INPUT")
    directed = DirectedCheckpointInput.from_online_selection(selected)
    provider = directed.provider(strategy_id=strategy, gateway=False)
    _baseline_need(not promotion._gate_enabled(connection), "ENTRY_SELECTED_MAINNET_ARMED")

    def checkpoint(db: Any, *, bundle: Any, loaded_release_commit: str,
                   lock: bool) -> tuple[str, int, int, int]:
        _baseline_need(db is connection and not lock and bundle.card.strategy_id == strategy
                       and loaded_release_commit == consumer.source_commit,
                       "ENTRY_SELECTED_CHECKPOINT_SCOPE")
        return read_directed_checkpoint(db, bundle=bundle, directed=directed, lock=False)

    proof = promotion.require_disarmed_baseline(
        connection, trading_account_id=account, loaded_release_commit=consumer.source_commit,
        now=observed_at, checkpoint_reader=checkpoint,
    )
    _baseline_need(proof["trading_account_id"] == account and proof["strategy_id"] == strategy,
                   "ENTRY_SELECTED_ROUTE")
    updated = datetime.fromisoformat(str(proof["updated_at"]))
    _baseline_need(updated.utcoffset() is not None and started_at <= updated <= observed_at,
                   "ENTRY_SELECTED_BASELINE_NOT_FRESH")
    return {
        "state": "ENTRY_DIRECTED_BASELINE_OBSERVED", "generation_id": generation_id,
        "consumer": consumer.component_id, "consumer_release": asdict(consumer),
        "provider_release": asdict(provider), "baseline": proof,
        "observed_at": observed_at.isoformat(), "activation_authority": False,
        "trading_effect": "NONE", "financial_readiness": "NOT_CHECKED_HERE",
    }

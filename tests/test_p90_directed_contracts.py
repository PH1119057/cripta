"""P90 declared interfaces and actual R06 consumer guard."""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from bybit_workbench.component_compatibility_registry import (
    ActiveSelection,
    ComponentRelease,
    ResolutionState,
    resolve_required_inputs,
)
from bybit_workbench.p90_component_contracts import (
    PRIVATE_ACCOUNT,
    R06_CHECKPOINT,
    declared_provisions,
    declared_requirements,
    r06_checkpoint_requirement,
)
from bybit_workbench.p90_r06_directed_input import (
    DirectedCheckpointBlocked,
    DirectedCheckpointInput,
    read_directed_checkpoint,
)
from bybit_workbench.universal_entry import r06_financial_promotion as promotion
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import VERSION

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
from component_registry_r06_shadow import compare_r06_checkpoint  # noqa: E402
from component_registry_writer import build_plan  # noqa: E402

G = "reviewed-test-graph"
SESSION = "a"*32
PRODUCER = "b"*40
OBSERVER = "c"*40
ENTRY = "d"*40


def release(component, sha=ENTRY, artifact="e"*64):
    return ComponentRelease(component, component+"-fixture", sha, artifact, "f"*64)


def bundle(strategy=MAIN_ID):
    return SimpleNamespace(
        card=SimpleNamespace(strategy_id=strategy, strategy_version=VERSION),
        entry_plan=SimpleNamespace(entry_plan_fingerprint="entry-plan"),
        exit_plan=SimpleNamespace(exit_plan_fingerprint="exit-plan"),
    )


def selection(component="ENTRY_MAIN", *, provider=None, supplied=None):
    consumer = release(component)
    provider = provider or release("ENTRY_OBSERVER", OBSERVER)
    plan = build_plan(
        generation_id=G, previous_generation=None,
        selected=tuple(ActiveSelection(G, r, G, r) for r in (consumer, provider)),
        provided=(R06_CHECKPOINT.provides(provider) if supplied is None else supplied,),
        required=(r06_checkpoint_requirement(consumer),),
        installed_at={r.component_id: datetime(2026, 12, 8, tzinfo=UTC)
                      for r in (consumer, provider)},
    )
    return DirectedCheckpointInput(consumer, json.loads(dict(plan.receipts)[component]))


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class DB:
    def __init__(self, *, writer=OBSERVER, entry="entry-plan", producer=PRODUCER,
                 read_only=True):
        self.row = (SESSION, 100, 2, 45, entry, "exit-plan", writer)
        self.publication = (SESSION, producer, PRODUCER, "WATERMARKS_ONLY")
        self.queries = []
        self.read_only = read_only

    def execute(self, sql, params=()):
        self.queries.append(sql)
        if sql == "SHOW transaction_isolation":
            return Result([("repeatable read",)])
        if sql == "SHOW transaction_read_only":
            return Result([("on" if self.read_only else "off",)])
        if "p90_scoped_native_consumer_checkpoints" in sql:
            return Result([self.row])
        if "analytics.market_publications" in sql:
            assert "AS publication_producer_commit" in sql
            assert "AS active_producer_commit" in sql
            assert params[:2] == (45, SESSION)
            return Result([self.publication])
        pytest.fail(sql)


def test_catalog_directed_scopes_and_semantic_digest():
    components = ("MARKET_SOURCE", "ENTRY_OBSERVER", "ENTRY_MAIN", "ENTRY_SUB",
                  "PRIVATE_RUNTIME", "EXIT", "GATEWAY", "LIFECYCLE_SUPERVISOR")
    releases = tuple(release(c) for c in components)
    provided = tuple(p for r in releases for p in declared_provisions(r))
    required = tuple(q for r in releases for q in declared_requirements(r))
    selected = tuple(ActiveSelection(G, r, G, r) for r in releases)
    assert len(required) == 28
    assert len(provided) == 17
    for r in releases:
        decisions = resolve_required_inputs(generation_id=G, consumer=r,
                                           requirements=required, selected=selected,
                                           provided=provided)
        assert all(d.state is ResolutionState.COMPATIBLE for d in decisions)
        if r.component_id == "MARKET_SOURCE":
            assert decisions == ()
    observer = releases[1]
    replacement = replace(observer, source_commit="1"*40, artifact_digest="2"*64,
                          release_id="different-implementation")
    assert declared_provisions(observer)[0].schema_behavior_digest == (
        declared_provisions(replacement)[0].schema_behavior_digest
    )
    assert declared_provisions(observer)[0].release_id != (
        declared_provisions(replacement)[0].release_id
    )


@pytest.mark.parametrize(("component", "strategy"), [
    ("ENTRY_MAIN", MAIN_ID), ("ENTRY_SUB", SUB_ID),
])
def test_directed_checkpoint_accepts_selected_writer_preserves_lock(
    monkeypatch, component, strategy,
):
    def forbidden(*args, **kwargs):
        pytest.fail("legacy cohort must not be consulted in directed mode")

    monkeypatch.setattr(promotion, "_compatible_checkpoint_writers", forbidden)
    db = DB()
    assert read_directed_checkpoint(
        db, bundle=bundle(strategy), lock=True,
        directed=selection(component),
    ) == (SESSION, 100, 2, 45)
    assert "FOR SHARE OF cp" in db.queries[0]
    assert all(q.lstrip().startswith("SELECT") for q in db.queries)


@pytest.mark.parametrize(("db", "component", "strategy", "reason"), [
    (DB(writer=ENTRY), "ENTRY_MAIN", MAIN_ID, "R06_CHECKPOINT_PROVIDER_IDENTITY"),
    (DB(producer="9"*40), "ENTRY_MAIN", MAIN_ID, "R06_PUBLICATION_LINEAGE"),
    (DB(entry="wrong"), "ENTRY_MAIN", MAIN_ID, "R06_CHECKPOINT_SHAPE"),
    (DB(), "ENTRY_MAIN", SUB_ID, "R06_CONSUMER_SCOPE"),
    (DB(), "GATEWAY", MAIN_ID, "R06_CONSUMER_SCOPE"),
])
def test_directed_invalid_input_never_falls_back(monkeypatch, db, component, strategy, reason):
    def forbidden(*args, **kwargs):
        pytest.fail("must not fallback")

    monkeypatch.setattr(promotion, "_compatible_checkpoint_writers", forbidden)
    with pytest.raises(DirectedCheckpointBlocked, match=reason):
        read_directed_checkpoint(
            db, bundle=bundle(strategy), lock=False,
            directed=selection(component),
        )


def test_gateway_read_only_scope_and_incompatible_contract():
    db = DB()
    assert read_directed_checkpoint(
        db, bundle=bundle(), lock=False,
        directed=selection("GATEWAY"), gateway=True,
    ) == (SESSION, 100, 2, 45)
    provider = release("ENTRY_OBSERVER", OBSERVER)
    wrong = replace(R06_CHECKPOINT.provides(provider), schema_behavior_digest="0"*64)
    with pytest.raises(DirectedCheckpointBlocked, match="CONTRACT_DIGEST_MISMATCH"):
        read_directed_checkpoint(
            db, bundle=bundle(), lock=False,
            directed=selection(provider=provider, supplied=wrong),
        )


def test_receipt_requirement_drift_rejected():
    proof = selection()
    proof.receipt["resolutions"][0]["requirement"]["schema_behavior_digest"] = "0"*64
    with pytest.raises(DirectedCheckpointBlocked, match="REQUIREMENT_DRIFT"):
        read_directed_checkpoint(
            DB(), bundle=bundle(), lock=False,
            directed=proof,
        )


def test_shadow_legacy_equality_refusal_is_not_activation():
    class LegacyBlocked(RuntimeError):
        pass

    def legacy_reader(db, *, bundle, loaded_release_commit, lock):
        assert lock is False
        if db.row[6] != loaded_release_commit:
            raise LegacyBlocked("R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT")
        return db.row[:4]

    result = compare_r06_checkpoint(
        DB(), bundle=bundle(), loaded_release_commit=ENTRY, directed=selection(),
        legacy_reader=legacy_reader, legacy_blocked=LegacyBlocked,
    )
    assert result["legacy_state"] == "BLOCKED_INPUT_CONTRACT"
    assert result["directed_state"] == "COMPATIBLE"
    assert result["parity"] is False
    assert result["activation_authority"] is False
    assert result["trading_effect"] == "NONE"
    with pytest.raises(RuntimeError, match="ATOMIC_READ_ONLY"):
        compare_r06_checkpoint(
            DB(read_only=False), bundle=bundle(), loaded_release_commit=ENTRY,
            directed=selection(), legacy_reader=legacy_reader, legacy_blocked=LegacyBlocked,
        )



def test_initial_attestor_cannot_omit_declared_lane():
    from bybit_workbench.p90_component_contracts import (
        declared_lane_scope,
        require_declared_graph,
    )

    components = ("MARKET_SOURCE", "ENTRY_OBSERVER", "ENTRY_MAIN", "ENTRY_SUB",
                  "PRIVATE_RUNTIME", "EXIT", "GATEWAY", "LIFECYCLE_SUPERVISOR")
    releases = tuple(release(c) for c in components)
    provided = tuple(p for r in releases for p in declared_provisions(r))
    required = tuple(q for r in releases for q in declared_requirements(r))
    lanes = declared_lane_scope()
    assert len(lanes) == 28
    require_declared_graph(releases, provided, required, lanes)
    with pytest.raises(ValueError, match="DECLARED_LANE_SCOPE"):
        require_declared_graph(releases, provided, required[:-1], lanes)
    with pytest.raises(ValueError, match="DECLARED_LANE_SCOPE"):
        require_declared_graph(releases, provided[:-1], required, lanes)
    with pytest.raises(ValueError, match="DECLARED_COMPONENT_SCOPE"):
        require_declared_graph(releases[:-1], provided, required, lanes)
    with pytest.raises(ValueError, match="DECLARED_LANE_SCOPE"):
        require_declared_graph(releases, provided, required, frozenset())


def test_actual_financial_baseline_uses_explicit_reader_without_legacy(monkeypatch):
    b = bundle()
    b.activation = SimpleNamespace(activation_id="activation")
    binding = SimpleNamespace(strategy_execution_binding_id="binding")
    monkeypatch.setattr(promotion, "_route_bundle", lambda *args, **kwargs: (b, binding))
    monkeypatch.setattr(promotion, "_gate_enabled", lambda *args: False)
    monkeypatch.setattr(promotion, "_r06_checkpoint", lambda *args, **kwargs: pytest.fail(
        "legacy fallback reached"
    ))
    calls = []

    class Connection:
        def execute(self, sql, params=()):
            calls.append((sql, params))
            return Result([])

    selected = selection("ENTRY_MAIN")
    probe = DB()

    def checkpoint_reader(_connection, *, bundle, loaded_release_commit, lock):
        assert loaded_release_commit == ENTRY and lock
        return read_directed_checkpoint(probe, bundle=bundle, directed=selected, lock=lock)

    assert promotion.sync_disarmed_baseline(
        Connection(), trading_account_id="account", account_connector_id="connector",
        loaded_release_commit=ENTRY, now=datetime.now(UTC), checkpoint_reader=checkpoint_reader,
    ) == "BASELINE_SYNCED"
    assert len(calls) == 1 and "DISARMED_BASELINE" in calls[0][0]
    assert calls[0][1][5:10] == (SESSION, 100, 2, 45, ENTRY)
    assert "FOR SHARE OF cp" in probe.queries[0]

    def blocked(*args, **kwargs):
        raise promotion.R06FinancialPromotionBlocked("BLOCKED_INPUT_CONTRACT:test")

    with pytest.raises(promotion.R06FinancialPromotionBlocked, match="BLOCKED_INPUT_CONTRACT"):
        promotion.sync_disarmed_baseline(
            Connection(), trading_account_id="account", account_connector_id="connector",
            loaded_release_commit=ENTRY, now=datetime.now(UTC), checkpoint_reader=blocked,
        )
    assert len(calls) == 1


def test_directed_checkpoint_mapping_sequence_row():
    class Row(dict):
        def __getitem__(self, key):
            if isinstance(key, int):
                return tuple(self.values())[key]
            return super().__getitem__(key)

    db = DB()
    db.row = Row(zip(("session", "frame", "index", "publication", "entry", "exit", "writer"),
                     db.row, strict=True))
    db.publication = Row(zip(("session", "pub", "active", "status"),
                             db.publication, strict=True))
    assert read_directed_checkpoint(
        db, bundle=bundle(), lock=True, directed=selection(),
    ) == (SESSION, 100, 2, 45)


def _entry_online_selection(component="ENTRY_MAIN", *, private="valid"):
    from bybit_workbench.component_registry_runtime import RuntimeSelection

    consumer = release(component)
    observer = release("ENTRY_OBSERVER", OBSERVER)
    provider = release("PRIVATE_RUNTIME", "7"*40)
    selected = (consumer, observer, provider)
    provided = [R06_CHECKPOINT.provides(observer)]
    required = declared_requirements(consumer)
    if private == "valid":
        provided.append(PRIVATE_ACCOUNT.provides(provider))
    elif private == "incompatible":
        provided.append(replace(PRIVATE_ACCOUNT.provides(provider),
                                schema_behavior_digest="0"*64))
    elif private == "omitted":
        required = (r06_checkpoint_requirement(consumer),)
    plan = build_plan(
        generation_id=G, previous_generation=None,
        selected=tuple(ActiveSelection(G, r, G, r) for r in selected),
        provided=tuple(provided), required=required,
        installed_at={r.component_id: datetime(2026, 12, 8, tzinfo=UTC)
                      for r in selected},
    )
    return RuntimeSelection(consumer, dict(plan.receipts)[component],
                            "VERIFIED_DB_SELECTION", True)


def test_entry_runtime_adapter_blocks_stale_and_changed_local_selection(monkeypatch):
    from unittest.mock import Mock

    from bybit_workbench import p90_registry_entry_input as entry
    from bybit_workbench.component_registry_runtime import (
        RuntimeReceiptReader,
        RuntimeRegistryBlocked,
    )

    online = _entry_online_selection()
    reader = Mock(spec=RuntimeReceiptReader)
    reader.read_authenticated_local.return_value = online
    clock = [100.0]
    monkeypatch.setattr(entry.time, "monotonic", lambda: clock[0])
    adapter = entry.EntryCheckpointReader(
        component="ENTRY_MAIN", identity=lambda: online.release,
        reader=reader, password=lambda _role: pytest.fail("fixture must not read secret"),
    )
    assert adapter.refresh()
    assert adapter(DB(), bundle=bundle(), loaded_release_commit=ENTRY, lock=True) == (
        SESSION, 100, 2, 45,
    )
    assert reader.read_authenticated_local.call_count == 1
    assert reader.assert_current.call_count == 1
    clock[0] = 106.0
    with pytest.raises(promotion.R06FinancialPromotionBlocked, match="ENTRY_SELECTION_STALE"):
        adapter(DB(), bundle=bundle(), loaded_release_commit=ENTRY, lock=True)
    assert adapter.refresh()
    reader.assert_current.side_effect = RuntimeRegistryBlocked(
        "BLOCKED_INPUT_CONTRACT:REGISTRY_SELECTED_DRIFT"
    )
    with pytest.raises(promotion.R06FinancialPromotionBlocked, match="SELECTED_DRIFT"):
        adapter(DB(), bundle=bundle(), loaded_release_commit=ENTRY, lock=True)
    assert adapter.reason.startswith("BLOCKED_INPUT_CONTRACT")


def _legacy_equality_source():
    return (Path(__file__).parent / "fixtures/r06_legacy_equality_reader.py.txt").read_bytes()


@pytest.mark.parametrize(("component", "strategy"), [
    ("ENTRY_MAIN", MAIN_ID), ("ENTRY_SUB", SUB_ID),
])
def test_exact_legacy_equality_disposition_is_read_only(component, strategy):
    from component_registry_r06_shadow import attest_entry_r06_legacy_equality

    source = _legacy_equality_source()
    db = DB()
    directed = selection(component)
    proof = attest_entry_r06_legacy_equality(
        db, bundle=bundle(strategy), directed=directed,
        installed_source=source, reviewed_source=source,
    )
    assert proof["evidence_kind"] == "R06_LEGACY_EXECUTABLE_EQUALITY_ONLY"
    assert proof["legacy_state"] == "BLOCKED_INPUT_CONTRACT"
    assert proof["directed_state"] == "COMPATIBLE"
    assert proof["counterfactual_checkpoint"] == proof["directed_checkpoint"] == (
        SESSION, 100, 2, 45,
    )
    assert proof["consumer_release"]["component_id"] == component
    assert proof["provider_release"]["source_commit"] == OBSERVER
    assert proof["generation_id"] == G
    assert proof["parity"] is False and proof["activation_authority"] is False
    assert all(q.startswith("SHOW ") or q.lstrip().startswith("SELECT") for q in db.queries)
    assert all("FOR SHARE" not in q for q in db.queries)


@pytest.mark.parametrize("db", [
    DB(writer=ENTRY), DB(entry="wrong"), DB(producer="9"*40),
])
def test_equality_proof_does_not_waive_other_input_guards(db):
    from component_registry_r06_shadow import (
        LegacyEqualityProofBlocked,
        attest_entry_r06_legacy_equality,
    )

    source = _legacy_equality_source()
    with pytest.raises(LegacyEqualityProofBlocked, match="DIVERGENCE_UNPROVEN"):
        attest_entry_r06_legacy_equality(
            db, bundle=bundle(), directed=selection(),
            installed_source=source, reviewed_source=source,
        )


def test_equality_proof_requires_reviewed_exact_reader_and_read_only_snapshot():
    from component_registry_r06_shadow import (
        LegacyEqualityProofBlocked,
        attest_entry_r06_legacy_equality,
    )

    source = _legacy_equality_source()

    def prove(db, installed, reviewed):
        return attest_entry_r06_legacy_equality(
            db, bundle=bundle(), directed=selection(),
            installed_source=installed, reviewed_source=reviewed,
        )

    with pytest.raises(LegacyEqualityProofBlocked, match="SOURCE_IDENTITY"):
        prove(DB(), source + b"\n", source)
    changed = source.replace(b"!= loaded_release_commit", b"!= loaded_release_commit.upper()")
    assert changed != source
    with pytest.raises(LegacyEqualityProofBlocked, match="READER_IDENTITY"):
        prove(DB(), changed, changed)
    with pytest.raises(RuntimeError, match="ATOMIC_READ_ONLY"):
        prove(DB(read_only=False), source, source)
    # Other top-level module bytes are not executed by this read-only probe.
    not_executed = b'raise AssertionError("module must not execute")\n\n' + source
    assert prove(DB(), not_executed, not_executed)["activation_authority"] is False


@pytest.mark.parametrize("strategy", [MAIN_ID, SUB_ID])
def test_gateway_equality_proof_uses_verified_legacy_cohort_not_executable(strategy):
    from component_registry_r06_shadow import (
        LegacyEqualityProofBlocked,
        attest_entry_r06_legacy_equality,
    )

    source = _legacy_equality_source()
    directed = selection("GATEWAY")
    args = dict(bundle=bundle(strategy), directed=directed,
                installed_source=source, reviewed_source=source)
    cohort = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
    result = attest_entry_r06_legacy_equality(DB(), **args, verified_gateway_cohort=cohort)
    assert result["legacy_loaded_commit"] == cohort != directed.consumer.source_commit
    assert result["counterfactual_checkpoint"] == result["directed_checkpoint"]
    for wrong in (None, ENTRY, OBSERVER):
        with pytest.raises(LegacyEqualityProofBlocked, match="GATEWAY_COHORT"):
            attest_entry_r06_legacy_equality(DB(), **args, verified_gateway_cohort=wrong)


def _initial_r06_batch_args():
    releases = {r.component_id: r for r in (
        release("ENTRY_OBSERVER", OBSERVER), release("ENTRY_MAIN"),
        release("ENTRY_SUB"), release("GATEWAY"),
    )}
    consumers = ("ENTRY_MAIN", "ENTRY_SUB", "GATEWAY")
    plan = build_plan(
        generation_id=G, previous_generation=None,
        selected=tuple(ActiveSelection(G, r, G, r) for r in releases.values()),
        provided=(R06_CHECKPOINT.provides(releases["ENTRY_OBSERVER"]),),
        required=tuple(r06_checkpoint_requirement(releases[name]) for name in consumers),
        installed_at={name: datetime(2026, 12, 8, tzinfo=UTC) for name in releases},
    )
    readers = {name: _legacy_equality_source() for name in consumers}
    return dict(plan=plan, releases=releases, bundles=(bundle(MAIN_ID), bundle(SUB_ID)),
                installed_readers=readers, reviewed_readers=readers,
                verified_gateway_cohort="8bd45e9874d6ce811d7261ee152fc2c43729e1b9")


def test_initial_r06_batch_collects_exact_four_proofs():
    from component_registry_r06_shadow import attest_initial_r06_batch

    db = DB()
    args = _initial_r06_batch_args()
    rows = attest_initial_r06_batch(db, **args)
    assert [(row["consumer"], row["strategy_id"]) for row in rows] == [
        ("ENTRY_MAIN", MAIN_ID), ("ENTRY_SUB", SUB_ID),
        ("GATEWAY", MAIN_ID), ("GATEWAY", SUB_ID),
    ]
    assert all(row["generation_id"] == G and not row["activation_authority"] for row in rows)
    assert all(q.startswith("SHOW ") or q.lstrip().startswith("SELECT") for q in db.queries)
    assert all("FOR SHARE" not in q for q in db.queries)


def test_initial_r06_batch_rejects_incomplete_scope_and_unverified_receipts():
    from component_registry_r06_shadow import (
        LegacyEqualityProofBlocked,
        attest_initial_r06_batch,
    )

    args = _initial_r06_batch_args()
    with pytest.raises(LegacyEqualityProofBlocked, match="STRATEGIES"):
        attest_initial_r06_batch(DB(), **{**args, "bundles": (bundle(MAIN_ID),)})
    with pytest.raises(LegacyEqualityProofBlocked, match="ATOMIC_READ_ONLY"):
        attest_initial_r06_batch(DB(read_only=False), **args)
    plan = args["plan"]
    changed = {**args["releases"], "ENTRY_MAIN": release("ENTRY_MAIN", "9"*40)}
    with pytest.raises(LegacyEqualityProofBlocked, match="MEMBER"):
        attest_initial_r06_batch(DB(), **{**args, "releases": changed})
    with pytest.raises(LegacyEqualityProofBlocked, match="GENERATION"):
        attest_initial_r06_batch(DB(), **{**args, "plan": replace(plan, generation_id="other")})


def test_initial_r06_batch_rejects_split_checkpoint(monkeypatch):
    import component_registry_r06_shadow as shadow

    args = _initial_r06_batch_args()
    original = shadow.attest_entry_r06_legacy_equality

    def altered(*a, **kw):
        row = original(*a, **kw)
        if row["consumer"] == "GATEWAY" and row["strategy_id"] == MAIN_ID:
            point = (SESSION, 101, 2, 45)
            return {**row, "directed_checkpoint": point, "counterfactual_checkpoint": point}
        return row

    monkeypatch.setattr(shadow, "attest_entry_r06_legacy_equality", altered)
    with pytest.raises(shadow.LegacyEqualityProofBlocked, match="CHECKPOINT_SPLIT"):
        shadow.attest_initial_r06_batch(DB(), **args)

@pytest.mark.parametrize(("component", "strategy"), [
    ("ENTRY_MAIN", MAIN_ID), ("ENTRY_SUB", SUB_ID),
])
@pytest.mark.parametrize("private", ["omitted", "missing", "incompatible"])
def test_entry_runtime_rejects_unverified_private_account_lane(component, strategy, private):
    from unittest.mock import Mock

    from bybit_workbench import p90_registry_entry_input as entry
    from bybit_workbench.component_registry_runtime import RuntimeReceiptReader

    online = _entry_online_selection(component)
    bad = _entry_online_selection(component, private=private)
    reader = Mock(spec=RuntimeReceiptReader)
    reader.read_authenticated_local.return_value = online
    adapter = entry.EntryCheckpointReader(
        component=component, identity=lambda: online.release, reader=reader,
        password=lambda _role: pytest.fail("fixture must not read secret"),
    )
    assert adapter.refresh()
    reader.read_authenticated_local.return_value = bad
    assert not adapter.refresh()
    assert adapter.reason.startswith("BLOCKED_INPUT_CONTRACT:")
    db = DB()
    with pytest.raises(promotion.R06FinancialPromotionBlocked, match="ENTRY_SELECTION_STALE"):
        adapter(db, bundle=bundle(strategy), loaded_release_commit=ENTRY, lock=True)
    assert not db.queries
    reader.read_authenticated_local.return_value = online
    assert adapter.refresh()
    assert adapter(db, bundle=bundle(strategy), loaded_release_commit=ENTRY, lock=True) == (
        SESSION, 100, 2, 45,
    )

def _baseline_fixture(monkeypatch, *, ready=False, armed=False):
    import hashlib

    import component_registry_r06_shadow as shadow

    from bybit_workbench.p90_component_contracts import ENTRY_BASELINE

    cohort = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
    releases = {r.component_id: r for r in (
        release("ENTRY_OBSERVER", OBSERVER), release("ENTRY_MAIN", cohort),
        release("ENTRY_SUB", cohort), release("GATEWAY"),
    )}
    gateway = releases["GATEWAY"]
    plan = build_plan(
        generation_id=G, previous_generation=None,
        selected=tuple(ActiveSelection(G, r, G, r) for r in releases.values()),
        provided=(R06_CHECKPOINT.provides(releases["ENTRY_OBSERVER"]),
                  *(ENTRY_BASELINE.provides(releases[c]) for c in ("ENTRY_MAIN", "ENTRY_SUB"))),
        required=(r06_checkpoint_requirement(gateway),
                  ENTRY_BASELINE.requires(gateway, "entry-main-baseline", "ENTRY_MAIN"),
                  ENTRY_BASELINE.requires(gateway, "entry-sub-baseline", "ENTRY_SUB")),
        installed_at={name: datetime(2026, 12, 10, tzinfo=UTC) for name in releases},
    )
    now = datetime(2026, 12, 10, tzinfo=UTC)
    source = Path(promotion.__file__).read_text()
    old = source.replace(
        "    checkpoint_reader: Callable[..., tuple[str, int, int, int]] | None = None,\n", "",
    ).replace(
        "    checkpoint = checkpoint_reader if checkpoint_reader is not None "
        "else _r06_checkpoint\n",
        "",
    ).replace(" = checkpoint(\n", " = _r06_checkpoint(\n")
    # Restore only the historical equality SELECT used by the shadow fixture.
    import ast

    tree = ast.parse(old)
    node = next(n for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == "_r06_checkpoint")
    old = old.replace(ast.get_source_segment(old, node), _legacy_equality_source().decode().strip())
    raw = old.encode()
    monkeypatch.setattr(shadow, "_BASELINE_BLOB",
                        hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest())
    routes = {}
    for strategy, (_, _, account) in shadow._BASELINE_ROUTES.items():
        b = bundle(strategy)
        b.activation = SimpleNamespace(activation_id="activation-" + strategy)
        binding = SimpleNamespace(strategy_execution_binding_id="binding-" + strategy,
                                  trading_account_id=account)
        routes[account] = (b, binding)
    monkeypatch.setattr(promotion, "_route_bundle",
                        lambda db, *, trading_account_id, now: routes[trading_account_id])

    class BaselineDB(DB):
        def execute(self, sql, params=()):
            if "control.execution_gates" in sql:
                return Result([(int(armed),)])
            if "control.live_arm_sessions" in sql or "strategy_entry.execution_permissions" in sql:
                return Result([(int(armed),)])
            if "p90_r06_financial_promotion_checkpoints" in sql:
                account = params[0]
                b, binding = routes[account]
                point = self.row[:4] if ready else ("0"*32, 5, 0, 4)
                return Result([(b.activation.activation_id, binding.strategy_execution_binding_id,
                                *point, cohort, "DISARMED_BASELINE", now)])
            return super().execute(sql, params)

    db = BaselineDB()
    readers = {name: raw for name in ("GATEWAY", "ENTRY_MAIN", "ENTRY_SUB")}
    kwargs = dict(plan=plan, installed_readers=readers, reviewed_readers=readers,
                  verified_gateway_cohort=cohort, observed_at=now)
    return db, kwargs, routes


@pytest.mark.parametrize("ready", [False, True])
def test_gateway_baseline_shadow_preserves_readiness_and_binds_r06(monkeypatch, ready):
    import component_registry_r06_shadow as shadow

    db, kwargs, routes = _baseline_fixture(monkeypatch, ready=ready)
    rows = shadow.attest_gateway_baseline_shadow(db, **kwargs)
    assert len(rows) == 2 and all(row["baseline_ready"] is ready for row in rows)
    plan = kwargs["plan"]
    release = ComponentRelease(**json.loads(plan.index)["members"]["GATEWAY"]["release"])
    directed = DirectedCheckpointInput(release, json.loads(dict(plan.receipts)["GATEWAY"]))
    r06 = tuple(shadow.attest_entry_r06_legacy_equality(
        db, bundle=b, directed=directed,
        installed_source=kwargs["installed_readers"]["GATEWAY"],
        reviewed_source=kwargs["reviewed_readers"]["GATEWAY"],
        verified_gateway_cohort=kwargs["verified_gateway_cohort"],
    ) for b, _ in routes.values())
    scope = shadow.baseline_lanes()
    legacy = {key: "COMPATIBLE" for key in scope}
    shadow.verify_baseline_shadow(plan, legacy, scope, rows, r06)
    for bad in (rows[:1], rows + rows[:1],
                ({**rows[0], "baseline_ready": not ready}, rows[1]),
                ({**rows[0], "receipt_sha256": "0"*64}, rows[1]),
                ({**rows[0], "current_checkpoint": ["0"*32, 5, 0, 4]}, rows[1])):
        with pytest.raises(shadow.LegacyEqualityProofBlocked, match="BASELINE_SHADOW"):
            shadow.verify_baseline_shadow(plan, legacy, scope, bad, r06)
    assert all(q.startswith("SHOW ") or q.lstrip().startswith("SELECT") for q in db.queries)


def test_gateway_baseline_stale_cannot_admit_armed_migration(monkeypatch):
    import component_registry_r06_shadow as shadow

    db, kwargs, _ = _baseline_fixture(monkeypatch, armed=True)
    with pytest.raises(shadow.LegacyEqualityProofBlocked, match="STALE_WHILE_ARMED"):
        shadow.attest_gateway_baseline_shadow(db, **kwargs)
    db.read_only = False
    with pytest.raises(shadow.LegacyEqualityProofBlocked, match="ATOMIC_READ_ONLY"):
        shadow.attest_gateway_baseline_shadow(db, **kwargs)


@pytest.mark.parametrize("ready", [False, True])
def test_peer_baseline_compiles_only_reviewed_predicate(monkeypatch, tmp_path, ready):
    import component_registry_r06_shadow as shadow

    db, kwargs, _ = _baseline_fixture(monkeypatch, ready=ready)
    current = Path(promotion.__file__).read_bytes()
    expected = shadow.attest_gateway_baseline_shadow(db, **kwargs)
    historical = tmp_path / "historical_promotion.py"
    historical.write_bytes(kwargs["installed_readers"]["ENTRY_MAIN"])
    monkeypatch.setattr(promotion, "__file__", str(historical))

    def refuse_whole_module(*args, **kwargs):
        pytest.fail("whole installed financial baseline reader must not be invoked")

    monkeypatch.setattr(promotion, "require_disarmed_baseline", refuse_whole_module)
    actual = shadow.attest_gateway_baseline_shadow(
        db, **kwargs, reviewed_promotion_source=current,
    )
    assert actual == expected
    with pytest.raises(shadow.LegacyEqualityProofBlocked, match="PREDICATE_DRIFT"):
        shadow.attest_gateway_baseline_shadow(
            db, **kwargs, reviewed_promotion_source=current.replace(
                b"if actual != normalized_expected:", b"if False:",
            ),
        )
    historical.write_bytes(b"# foreign installed reader")
    with pytest.raises(shadow.LegacyEqualityProofBlocked, match="LOADED_HISTORICAL_READER"):
        shadow.attest_gateway_baseline_shadow(
            db, **kwargs, reviewed_promotion_source=current,
        )


@pytest.mark.parametrize(("component", "strategy"), [
    ("ENTRY_MAIN", MAIN_ID), ("ENTRY_SUB", SUB_ID),
])
@pytest.mark.parametrize("case", [
    "ready", "old_cursor", "old_writer", "old_time", "wrong_route", "armed",
    "wrong_actor", "read_write", "wrong_generation", "pending", "offline",
    "private_missing", "wrong_checkpoint_writer",
])
def test_entry_selected_baseline_is_current_read_only(monkeypatch, component, strategy, case):
    from datetime import timedelta

    import component_registry_r06_shadow as shadow

    now = datetime(2026, 12, 16, 15, tzinfo=UTC)
    started = now - timedelta(minutes=1)
    account = shadow._BASELINE_ROUTES[strategy][2]
    b = bundle(SUB_ID if case == "wrong_route" and strategy == MAIN_ID else
               MAIN_ID if case == "wrong_route" else strategy)
    b.activation = SimpleNamespace(activation_id="activation")
    binding = SimpleNamespace(strategy_execution_binding_id="binding")

    def route(_db, *, trading_account_id, now):
        assert trading_account_id == account
        return b, binding

    monkeypatch.setattr(promotion, "_route_bundle", route)
    monkeypatch.setattr(promotion, "_r06_checkpoint", lambda *a, **kw: pytest.fail(
        "legacy checkpoint reached"
    ))

    class BaselineDB(DB):
        def execute(self, sql, params=()):
            if sql == "SELECT current_user, session_user":
                self.queries.append(sql)
                return Result([("postgres", "postgres") if case == "wrong_actor"
                               else ("cripta", "cripta")])
            if "control.execution_gates" in sql:
                self.queries.append(sql)
                return Result([(case == "armed",)])
            if "p90_r06_financial_promotion_checkpoints" in sql:
                self.queries.append(sql)
                assert params[0] == account
                point = ("0"*32, 1, 0, 1) if case == "old_cursor" else self.row[:4]
                writer = "0"*40 if case == "old_writer" else ENTRY
                updated = started - timedelta(seconds=1) if case == "old_time" else now
                return Result([("activation", "binding", *point, writer,
                                "DISARMED_BASELINE", updated)])
            return super().execute(sql, params)

    db = BaselineDB(read_only=case != "read_write",
                    writer="0"*40 if case == "wrong_checkpoint_writer" else OBSERVER)
    selected = _entry_online_selection(component, private=(
        "missing" if case == "private_missing" else "valid"
    ))
    if case == "pending":
        selected = replace(selected, control_plane="DEGRADED_TRANSITION_PENDING")
    elif case == "offline":
        selected = replace(selected, database_verified=False)

    args = dict(selected=selected, generation_id="other" if case == "wrong_generation" else G,
                observed_at=now, started_at=started)
    if case == "ready":
        proof = shadow.attest_entry_selected_baseline(db, **args)
        assert proof["state"] == "ENTRY_DIRECTED_BASELINE_OBSERVED"
        assert proof["consumer"] == component
        assert proof["baseline"]["trading_account_id"] == account
        assert proof["baseline"]["last_publication_id"] == 45
        assert proof["provider_release"]["source_commit"] == OBSERVER
        assert proof["activation_authority"] is False and proof["trading_effect"] == "NONE"
        assert proof["financial_readiness"] == "NOT_CHECKED_HERE"
    else:
        reason = {
            "old_cursor": "DISARMED_BASELINE_NOT_CURRENT",
            "old_writer": "DISARMED_BASELINE_NOT_CURRENT",
            "old_time": "BASELINE_NOT_FRESH",
            "wrong_route": "CHECKPOINT_SCOPE",
            "armed": "MAINNET_ARMED",
            "wrong_actor": "SELECTED_ACTOR",
            "read_write": "SELECTED_ACTOR",
            "wrong_generation": "SELECTED_GENERATION",
            "pending": "SELECTED_ONLINE",
            "offline": "SELECTED_ONLINE",
            "private_missing": "SELECTED_INPUT",
            "wrong_checkpoint_writer": "R06_CHECKPOINT_PROVIDER_IDENTITY",
        }[case]
        with pytest.raises(RuntimeError, match=reason):
            shadow.attest_entry_selected_baseline(db, **args)
    assert all(sql.lstrip().startswith(("SELECT", "SHOW")) for sql in db.queries)
    assert not any("FOR SHARE" in sql for sql in db.queries)

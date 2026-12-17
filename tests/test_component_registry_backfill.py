"""Backfill must reconstruct installed identity, not echo a candidate index."""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_backfill as backfill  # noqa: E402


def member(component="ENTRY_MAIN", pid=100, digest="a"*64):
    return backfill.PhysicalMember(
        component=component, source_commit="b"*40, artifact_digest=digest,
        dependency_digest="c"*64, accepted_at=datetime(2026, 12, 8, tzinfo=UTC),
        request_digest="d"*64,
        processes=(backfill.ProcessIdentity("fixture-" + component + ".service", pid, "1000"),),
    )


def test_releases_are_artifact_bound_not_process_bound():
    a = member()
    b = member(pid=101)
    assert a.release() == b.release()
    assert a.release() != member(digest="f"*64).release()
    assert a.release().source_commit == "b"*40


def test_index_is_independently_reconstructed():
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection

    a = member()
    generation = "initial-graph"
    release = a.release()
    plan = build_plan(
        generation_id=generation, previous_generation=None,
        selected=(ActiveSelection(generation, release, generation, release),),
        provided=(), required=(), installed_at={a.component: a.accepted_at},
    )
    assert backfill.physical_index(plan, (a,)) == plan.index
    with pytest.raises(backfill.BackfillBlocked, match="PHYSICAL_RELEASE"):
        backfill.physical_index(plan, (member(digest="f"*64),))
    with pytest.raises(backfill.BackfillBlocked, match="PHYSICAL_SCOPE"):
        backfill.physical_index(plan, (a, member("EXIT", 101)))


def test_process_and_component_duplicates_are_rejected():
    a = member()
    with pytest.raises(backfill.BackfillBlocked, match="PROCESS_SCOPE"):
        backfill.inventory_digest((a, member("EXIT")))
    with pytest.raises(backfill.BackfillBlocked, match="COMPONENT_SCOPE"):
        backfill.inventory_digest((a, member(pid=101)))


def test_directed_shadow_requires_exact_coverage_and_no_disagreement():
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import (
        ActiveSelection,
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
    )

    a, b = member(), member("MARKET_SOURCE", 101)
    g = "initial-graph"
    av, bv = a.release(), b.release()
    v = ContractVersion.parse("1.0.0")
    req = RequiredContract(
        av.component_id, av.release_id, "market-input", bv.component_id,
        "market-facts", ContractRange(v, ContractVersion.parse("2.0.0")), "e"*64,
    )
    plan = build_plan(
        generation_id=g, previous_generation=None,
        selected=tuple(ActiveSelection(g, r, g, r) for r in (av, bv)),
        provided=(ProvidedContract(bv.component_id, bv.release_id, "market-facts", v, "e"*64),),
        required=(req,), installed_at={x.component: x.accepted_at for x in (a, b)},
    )
    key = (a.component, "market-input")
    assert backfill.compare_shadow(plan, {key: "COMPATIBLE"}, frozenset({key})) == ()
    assert backfill.compare_shadow(
        plan, {key: "BLOCKED_INPUT_CONTRACT"}, frozenset({key}),
    ) == (key,)
    with pytest.raises(backfill.BackfillBlocked, match="SHADOW_COVERAGE"):
        backfill.compare_shadow(plan, {}, frozenset({key}))
    with pytest.raises(backfill.BackfillBlocked, match="SHADOW_COVERAGE"):
        backfill.compare_shadow(plan, {key: "COMPATIBLE"}, frozenset())
    # No fabricated PASS from an empty plan/manifest.
    with pytest.raises(backfill.BackfillBlocked, match="SHADOW_COVERAGE"):
        backfill.compare_shadow(plan, {}, frozenset())


def test_accepted_request_must_match_reviewed_git_and_terminal():
    raw = b'{"component":"ENTRY_MAIN"}'
    request = backfill.digest(raw)
    main = "a"*40
    payload = [
        {"phase": "ADMISSION", "request_sha256": request, "reviewed_main": main,
         "manifest_sha256": "e"*64},
        {"phase": "COMPONENT_RUNTIME_ACCEPTED", "source_commit": "b"*40,
         "dependency_digest": "c"*64, "at": "2026-12-08T14:00:00+00:00"},
    ]
    body = b"\n".join(json.dumps(row).encode() for row in payload) + b"\n"

    def parse(raw):
        assert raw == b'{"component":"ENTRY_MAIN"}'
        return {"component": "ENTRY_MAIN", "source_commit": "b"*40,
                "dependency_digest": "c"*64}

    def git(*args):
        if args[0] == "merge-base":
            return b""
        assert args == ("show", main + ":operations/infrastructure/component_release_request.json")
        return raw

    receipt = backfill.accepted_binding(
        request, body, reviewed_main="f"*40, git_bytes=git,
        members=lambda value: (value,), parse_request=parse,
    )
    assert receipt.component == "ENTRY_MAIN"
    assert receipt.accepted_at == datetime(2026, 12, 8, 14, tzinfo=UTC)
    assert receipt.request_digest == request
    with pytest.raises(backfill.BackfillBlocked, match="JOURNAL_IDENTITY"):
        backfill.accepted_binding("0"*64, body, reviewed_main="f"*40, git_bytes=git,
                                  members=lambda value: (value,), parse_request=parse)
    payload[-1]["phase"] = "COMPONENT_ROLLBACK_VERIFIED"
    body = b"\n".join(json.dumps(row).encode() for row in payload) + b"\n"
    with pytest.raises(backfill.BackfillBlocked, match="JOURNAL_TERMINAL"):
        backfill.accepted_binding(request, body, reviewed_main="f"*40, git_bytes=git,
                                  members=lambda value: (value,), parse_request=parse)


def test_select_exact_accepted_graph_rejects_duplicate_and_missing():
    a = backfill.AcceptedBinding(
        "ENTRY_MAIN", "b"*40, "c"*64, "d"*64, "e"*40, "f"*64,
        datetime(2026, 12, 8, tzinfo=UTC), {},
    )
    expected = {"ENTRY_MAIN": ("b"*40, "c"*64)}
    assert backfill.select_bindings((a,), expected) == {"ENTRY_MAIN": a}
    with pytest.raises(backfill.BackfillBlocked, match="ACCEPTED_AMBIGUOUS"):
        backfill.select_bindings((a, a), expected)
    with pytest.raises(backfill.BackfillBlocked, match="ACCEPTED_MISSING"):
        backfill.select_bindings((), expected)


def test_initial_plan_rejects_missing_legacy_or_contracts():
    a = member()
    with pytest.raises(backfill.BackfillBlocked, match="SHADOW_COVERAGE"):
        backfill.build_initial_plan(
            generation_id="initial", inventory=(a,), provided=(), required=(),
            reviewed_lanes=frozenset(), legacy={},
        )


def test_initial_plan_cannot_promote_legacy_disagreement():
    from bybit_workbench.component_compatibility_registry import (
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
    )

    a, b = member(), member("MARKET_SOURCE", 101)
    av, bv = a.release(), b.release()
    v = ContractVersion.parse("1.0.0")
    req = RequiredContract(av.component_id, av.release_id, "market-input", bv.component_id,
                           "market-facts", ContractRange(v, ContractVersion.parse("2.0.0")),
                           "e"*64)
    provision = ProvidedContract(bv.component_id, bv.release_id, "market-facts", v, "e"*64)
    lane = (a.component, "market-input")
    kwargs = dict(generation_id="initial", inventory=(a, b), provided=(provision,),
                  required=(req,), reviewed_lanes=frozenset({lane}))
    with pytest.raises(backfill.BackfillBlocked, match="SHADOW_DIVERGENCE"):
        backfill.build_initial_plan(**kwargs, legacy={lane: "BLOCKED_INPUT_CONTRACT"})
    plan = backfill.build_initial_plan(**kwargs, legacy={lane: "COMPATIBLE"})
    assert backfill.physical_index(plan, (a, b)) == plan.index
    kwargs["provided"] = ()
    with pytest.raises(backfill.BackfillBlocked, match="REQUIRED_INPUT_BLOCKED"):
        backfill.build_initial_plan(**kwargs, legacy={lane: "BLOCKED_INPUT_CONTRACT"})


def test_protected_source_allows_empty_but_not_empty_receipt(tmp_path, monkeypatch):
    import component_release_host as host

    empty = tmp_path / "__init__.py"
    empty.touch()
    monkeypatch.setattr(host, "_protected", lambda path: path.stat())
    assert backfill._protected_read(empty, allow_empty=True) == b""
    with pytest.raises(backfill.BackfillBlocked, match="FILE_BOUNDS"):
        backfill._protected_read(empty)


def test_complete_inventory_checks_every_owner_and_rechecks_snapshot(tmp_path, monkeypatch):
    import os

    import component_dependency_prepare as stage
    import component_release_host as host

    root = tmp_path / "components"
    state = tmp_path / "state"
    backup = tmp_path / "backup"
    closure = state / "component-verified-test"
    closure.mkdir(parents=True)
    backup.mkdir()
    lock = tmp_path / "lock"
    lock.touch()
    monkeypatch.setattr(stage, "__file__", str(closure / "component_dependency_prepare.py"))
    monkeypatch.setattr(stage, "_COMPONENTS", root)
    monkeypatch.setattr(backfill.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    monkeypatch.setattr(backfill, "_protected_chain", lambda path: None)
    dep = "c"*64
    sha = "b"*40
    scope = stage.registered_component_scope()
    unit_rows = {}
    receipts = {}
    processes = {}
    proof = b"fixture manifest"
    for component, (name, units) in sorted(scope.items()):
        receipt = backfill.AcceptedBinding(
            component, sha, dep, backfill.digest(component.encode()), "d"*40,
            backfill.digest(proof), datetime(2026, 12, 8, tzinfo=UTC), {},
        )
        receipts[component] = receipt
        members = []
        for unit in units:
            pid = 100 + len(unit_rows)
            cwd = str(root / name / "releases" / sha)
            unit_rows[unit] = {
                "Id": unit, "MainPID": str(pid), "NRestarts": "0",
                "ActiveState": "active", "SubState": "running",
                "WorkingDirectory": cwd,
                "ExecStart": f"{{ path={root}/dependencies/{dep}/usr/bin/python ; }}",
            }
            members.append(backfill.ProcessIdentity(unit, pid, "1000"))
        processes[component] = tuple(members)
    monkeypatch.setattr(host, "_unit", lambda unit: dict(unit_rows[unit]))
    monkeypatch.setattr(backfill, "_recovery_history", lambda *args: None)
    monkeypatch.setattr(backfill, "_history", lambda *args: receipts)
    monkeypatch.setattr(backfill, "_protected_read", lambda *args, **kw: proof)
    calls = []

    def bundle(_state, digest):
        calls.append(digest)
        return root / "dependencies" / digest

    def simple(_stage, owner, *_args):
        return backfill.digest(owner.component.encode()), processes[owner.component]

    def special(_stage, _root, _dep, binding, *_args):
        return backfill.digest(binding.component.encode()), processes[binding.component]

    monkeypatch.setattr(stage, "_verify_binding_dependency", bundle)
    monkeypatch.setattr(backfill, "_simple_artifact", simple)
    monkeypatch.setattr(backfill, "_special_artifact", special)
    real_path = Path

    # The final stat reread is deliberately isolated from the fixture's PIDs.
    class ProcFixture:
        def __init__(self, value):
            self.value = value

        def __truediv__(self, name):
            return ProcFixture(self.value + "/" + str(name))

        def read_text(self):
            return "1 (fixture) " + " ".join(["0"]*19 + ["1000"])

    def fake_path(value):
        return ProcFixture(value) if value == "/proc" else real_path(value)

    monkeypatch.setattr(backfill, "Path", fake_path)
    checks = []
    fd = os.open(lock, os.O_RDWR)
    try:
        inventory = backfill.collect_inventory(
            stage=stage, reviewed_main="d"*40, git_bytes=lambda *args: b"",
            source_check=lambda: checks.append("checked"), state_root=state,
            backup_root=backup, lock_path=lock, lock_fd=fd,
        )
        assert len(inventory) == 23
        assert sum(len(m.processes) for m in inventory) == 24
        assert calls == [dep]
        assert checks == ["checked", "checked"]

        def changed(_stage, owner, *_args):
            unit_rows[owner.unit]["MainPID"] = "99999"
            return simple(_stage, owner, *_args)

        monkeypatch.setattr(backfill, "_simple_artifact", changed)
        with pytest.raises(backfill.BackfillBlocked, match="COHORT_CHANGED"):
            backfill.collect_inventory(
                stage=stage, reviewed_main="d"*40, git_bytes=lambda *args: b"",
                source_check=lambda: None, state_root=state, backup_root=backup,
                lock_path=lock, lock_fd=fd,
            )
    finally:
        os.close(fd)


def test_initial_r06_only_exact_proven_equality_disposition_is_admitted():
    from dataclasses import asdict, replace

    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection
    from bybit_workbench.p90_component_contracts import R06_CHECKPOINT, r06_checkpoint_requirement

    consumer = member()
    observer = replace(member("ENTRY_OBSERVER", 101), source_commit="f"*40)
    g = "initial-r06"
    cv, ov = consumer.release(), observer.release()
    provision = R06_CHECKPOINT.provides(ov)
    requirement = r06_checkpoint_requirement(cv)
    plan = build_plan(
        generation_id=g, previous_generation=None,
        selected=tuple(ActiveSelection(g, r, g, r) for r in (cv, ov)),
        provided=(provision,), required=(requirement,),
        installed_at={m.component: m.accepted_at for m in (consumer, observer)},
    )
    lane = ("ENTRY_MAIN", "r06-checkpoint")
    point = ("a"*32, 100, 0, 45)
    proof = {
        "consumer": "ENTRY_MAIN", "strategy_id": "p90l90_legacy_main_ltc_inj",
        "evidence_kind": "R06_LEGACY_EXECUTABLE_EQUALITY_ONLY",
        "legacy_state": "BLOCKED_INPUT_CONTRACT",
        "legacy_reason": "R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT",
        "legacy_checkpoint": None, "directed_state": "COMPATIBLE", "directed_reason": None,
        "directed_checkpoint": point, "counterfactual_checkpoint": point,
        "parity": False, "activation_authority": False, "trading_effect": "NONE",
        "consumer_release": asdict(cv), "provider_release": asdict(ov), "generation_id": g,
        "legacy_loaded_commit": cv.source_commit,
        "receipt_sha256": backfill.digest(dict(plan.receipts)["ENTRY_MAIN"]),
        "legacy_reader_sha256": (
            "561602097b48b5ce8170b3d876093f1fd849d8626d83b779c31dc71b0fa8ff96"
        ),
        "installed_source_sha256": (
            "eb2ba7b2d98a844b874dbd201e8c5ab9b9e99df82a487d52eceef8ba6870c178"
        ),
    }
    kwargs = dict(generation_id=g, inventory=(consumer, observer),
                  provided=(provision,), required=(requirement,),
                  reviewed_lanes=frozenset({lane}), legacy={lane: "BLOCKED_INPUT_CONTRACT"})
    with pytest.raises(backfill.BackfillBlocked, match="SHADOW_DIVERGENCE"):
        backfill.build_initial_plan(**kwargs)
    assert backfill.build_initial_plan(**kwargs, r06_equality=(proof,)) == plan
    for field, value in (
        ("consumer", "GATEWAY"), ("strategy_id", "wrong"),
        ("legacy_reason", "OTHER"), ("directed_reason", "STALE"),
        ("generation_id", "other"), ("receipt_sha256", "0"*64),
        ("consumer_release", asdict(ov)), ("provider_release", asdict(cv)),
        ("counterfactual_checkpoint", ("a"*32, 101, 0, 45)),
        ("installed_source_sha256", "0"*64), ("activation_authority", True),
    ):
        with pytest.raises(backfill.BackfillBlocked, match="R06_DISPOSITION"):
            backfill.build_initial_plan(**kwargs, r06_equality=({**proof, field: value},))
    with pytest.raises(backfill.BackfillBlocked, match="R06_DISPOSITION_SCOPE"):
        backfill.build_initial_plan(**kwargs, r06_equality=(proof, proof))
    with pytest.raises(backfill.BackfillBlocked, match="R06_DISPOSITION_SCOPE"):
        backfill.verify_shadow_dispositions(plan, {lane: "COMPATIBLE"}, frozenset({lane}),
                                            (proof,))


def test_initial_shadow_audit_preserves_distinct_observations(tmp_path):
    import os
    from dataclasses import asdict, replace

    from component_registry_receipts import ReceiptDirectory, index_bytes

    store = ReceiptDirectory(tmp_path, owner_uid=os.geteuid())
    observed = member()
    index = index_bytes("initial-audit", {
        "ENTRY_MAIN": {"release": asdict(observed.release()), "receipt_digest": "d"*64},
    })
    inventory = (observed,)
    kwargs = dict(inventory_sha256=backfill.inventory_digest(inventory),
                  physical_inventory=backfill.inventory_snapshot(inventory),
                  legacy=(("ENTRY_MAIN", "r06-checkpoint", "COMPATIBLE"),), r06_equality=())
    first = store.record_initial_shadow(index, **kwargs)
    assert store.record_initial_shadow(index, **kwargs) == first
    changed = (replace(observed, processes=(replace(observed.processes[0], n_restarts=1),)),)
    second = store.record_initial_shadow(index, **{
        **kwargs, "inventory_sha256": backfill.inventory_digest(changed),
        "physical_inventory": backfill.inventory_snapshot(changed),
    })
    assert first != second
    for count, key in enumerate((first, second)):
        path = tmp_path / ("initial-shadow-" + key + ".json")
        raw = path.read_bytes()
        assert backfill.digest(raw) == key
        audit = json.loads(raw)
        assert audit["index_digest"] == backfill.digest(index)
        assert audit["physical_inventory"][0]["processes"][0]["n_restarts"] == count
        assert path.stat().st_mode & 0o777 == 0o400
    assert store.pending() is None and store.active() is None


def test_initial_market_shadow_requires_all_three_bound_lane_observations():
    from dataclasses import asdict

    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection
    from bybit_workbench.p90_component_contracts import MARKET_PUBLICATION, MARKET_QUOTE

    members = (member("MARKET_SOURCE", 100), member("EXIT", 101),
               member("PRIVATE_RUNTIME", 102))
    releases = {m.component: m.release() for m in members}
    provider = releases["MARKET_SOURCE"]
    specs = (("EXIT", "market-publication", MARKET_PUBLICATION),
             ("EXIT", "market-quote", MARKET_QUOTE),
             ("PRIVATE_RUNTIME", "market-quote", MARKET_QUOTE))
    provided = tuple(c.provides(provider) for c in (MARKET_PUBLICATION, MARKET_QUOTE))
    required = tuple(spec.requires(releases[c], lane, "MARKET_SOURCE")
                     for c, lane, spec in specs)
    generation = "market-shadow"
    plan = build_plan(
        generation_id=generation, previous_generation=None,
        selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases.values()),
        provided=provided, required=required,
        installed_at={m.component: m.accepted_at for m in members},
    )
    lanes = frozenset((c, lane) for c, lane, _ in specs)
    kwargs = dict(generation_id=generation, inventory=members, provided=provided,
                  required=required, reviewed_lanes=lanes,
                  legacy=dict.fromkeys(lanes, "COMPATIBLE"))

    def proof(c, lane, spec):
        results = [
            {"symbol": symbol, "same_result": True, "data_available": True,
             "legacy_reason": None, "directed_reason": None, "publication_id": 42,
             "trading_effect": "NONE", "activation_authority": False}
            for symbol in ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")
        ]
        if lane == "market-quote":
            results[0].update(data_available=False, publication_id=None,
                              legacy_reason="R10_EXECUTION_TICKER_FIELDS_NOT_FRESH",
                              directed_reason="R10_EXECUTION_TICKER_FIELDS_NOT_FRESH")
        return {
            "consumer": c, "lane": lane, "contract_id": spec.contract_id,
            "consumer_release": asdict(releases[c]), "provider_release": asdict(provider),
            "generation_id": generation,
            "receipt_sha256": backfill.digest(dict(plan.receipts)[c]),
            "publication_id": 42, "source_session_id": "a"*32, "results": results,
            "all_available": lane == "market-publication",
            "evidence_kind": "R08_R10_EXACT_INPUT_SHADOW",
            "trading_effect": "NONE", "activation_authority": False,
        }

    proofs = tuple(proof(*spec) for spec in specs)
    with pytest.raises(backfill.BackfillBlocked, match="MARKET_SHADOW_COVERAGE"):
        backfill.build_initial_plan(**kwargs)
    assert backfill.build_initial_plan(**kwargs, market_shadow=proofs) == plan
    for bad in (proofs[:-1], proofs + (proofs[0],),
                ({**proofs[0], "receipt_sha256": "0"*64}, *proofs[1:]),
                ({**proofs[0], "publication_id": 43}, *proofs[1:]),
                ({**proofs[0], "results": proofs[0]["results"][:-1]}, *proofs[1:]),
                ({**proofs[0], "activation_authority": True}, *proofs[1:])):
        with pytest.raises(backfill.BackfillBlocked, match="MARKET_SHADOW"):
            backfill.build_initial_plan(**kwargs, market_shadow=bad)
    stale = {**proofs[1], "results": [
        {**r, "data_available": False, "publication_id": None,
         "legacy_reason": "R10_EXECUTION_TICKER_FIELDS_NOT_FRESH",
         "directed_reason": "R10_EXECUTION_TICKER_FIELDS_NOT_FRESH"}
        for r in proofs[1]["results"]
    ]}
    with pytest.raises(backfill.BackfillBlocked, match="NO_POSITIVE_SAMPLE"):
        backfill.build_initial_plan(**kwargs, market_shadow=(proofs[0], stale, proofs[2]))


def test_restart_counter_is_preserved_in_inventory_identity():
    from dataclasses import replace

    a = member()
    b = replace(a, processes=(replace(a.processes[0], n_restarts=1),))
    assert a.release() == b.release()
    assert backfill.inventory_digest((a,)) != backfill.inventory_digest((b,))
    with pytest.raises(backfill.BackfillBlocked, match="PROCESS_SCOPE"):
        backfill.inventory_digest((replace(a, processes=(
            replace(a.processes[0], n_restarts=-1),
        )),))


def test_successor_history_keeps_selection_distinct_from_behavior(tmp_path):
    from types import SimpleNamespace

    raw, prepared = b"reviewed activation", b"reviewed preparation"
    key = backfill.digest(raw)
    sha, dep, main = "a"*40, "b"*64, "c"*40
    proof = {"request_sha256": key, "first_failure_sha256": "d"*64,
             "denial_sha256": "e"*64, "management_seal": "f"*64}
    plan = {"component": backfill._RECOVERY, "source_commit": sha,
            "dependency_digest": dep, "baseline_commit": "0"*40}
    programs = {op: op.encode() for op in ("check_prior", "apply", "check_target")}
    stage = SimpleNamespace(
        _WS_ACTOR_REPAIR=proof, _WS_SQL_PATH="fixture.sql",
        _selected_successor_preparation=lambda *args, **kw: ({}, prepared),
        _successor_request=lambda value: plan, _ws_schema_programs=lambda *args: programs,
    )

    def git(*args):
        if args[0] == "merge-base":
            return b""
        return raw if args[1] == main + ":" + backfill._REQUEST else b"fixture sql"

    rows = [{"phase": phase, "at": "2026-12-09T16:37:14+00:00"}
            for phase in backfill._RECOVERY_PHASES]
    rows[0].update(
        reviewed_main=main, manifest_sha256="1"*64, prior_pid=100,
        request_sha256=key, prepare_request_sha256=backfill.digest(prepared),
        backup=str(tmp_path / ("successor-activation-" + key + ".actor-repair-1")),
        prior_read_failure_journal_sha256=proof["first_failure_sha256"],
        prior_actor_denial_sha256=proof["denial_sha256"],
        management_receipt_seal_sha256=proof["management_seal"],
    )
    for index, operation in ((1, "check_prior"), (4, "apply"), (6, "check_target")):
        prefix = b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\n"
        if operation != "apply":
            prefix += b"SET TRANSACTION READ ONLY;\n"
        for row in rows[index:index+2]:
            row.update(actor="postgres", operation=operation,
                       sql_sha256=backfill.digest(prefix + programs[operation]))
    rows[-1].update(runtime_behavior_verified=False, evidence={
        "source_commit": sha, "pid": 101, "samples": 3, "seconds": 31,
        "runtime_liveness_verified": True, "runtime_behavior_verified": False,
    })

    def read(events, expected=(sha, dep)):
        body = b"\n".join(json.dumps(row).encode() for row in events) + b"\n"
        return backfill.recovery_selection(
            stage, body, expected=expected, reviewed_main=main, git_bytes=git,
            backup_root=tmp_path,
        )

    selected = read(rows)
    assert selected.selected_pid == 101 and selected.prior_pid == 100
    assert selected.plan == plan and selected.request_digest == key
    with pytest.raises(backfill.BackfillBlocked, match="SUCCESSOR_SELECTED_IDENTITY"):
        read(rows, ("9"*40, dep))
    with pytest.raises(backfill.BackfillBlocked, match="SUCCESSOR_JOURNAL_SEQUENCE"):
        read(rows[:-1])
    for index, change, code in (
        (0, {"prior_actor_denial_sha256": "9"*64}, "ADMISSION_IDENTITY"),
        (5, {"phase": "SCHEMA_OUTCOME_UNKNOWN"}, "JOURNAL_SEQUENCE"),
        (5, {"sql_sha256": "9"*64}, "SCHEMA_EVIDENCE"),
        (11, {"runtime_behavior_verified": True}, "LIVENESS"),
        (11, {"evidence": {**rows[-1]["evidence"], "samples": 2}}, "LIVENESS"),
    ):
        changed = [dict(row) for row in rows]
        changed[index].update(change)
        with pytest.raises(backfill.BackfillBlocked, match="SUCCESSOR_" + code):
            read(changed)


def test_gateway_r06_disposition_requires_both_exact_strategy_proofs():
    from dataclasses import asdict, replace

    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection
    from bybit_workbench.p90_component_contracts import R06_CHECKPOINT, r06_checkpoint_requirement

    consumer = member("GATEWAY", 100)
    observer = replace(member("ENTRY_OBSERVER", 101), source_commit="f"*40)
    cv, ov = consumer.release(), observer.release()
    g = "initial-gateway"
    plan = build_plan(
        generation_id=g, previous_generation=None,
        selected=tuple(ActiveSelection(g, r, g, r) for r in (cv, ov)),
        provided=(R06_CHECKPOINT.provides(ov),), required=(r06_checkpoint_requirement(cv),),
        installed_at={m.component: m.accepted_at for m in (consumer, observer)},
    )
    lane = ("GATEWAY", "r06-checkpoint")
    point = ("a"*32, 100, 0, 45)
    common = {
        "consumer": "GATEWAY", "evidence_kind": "R06_LEGACY_EXECUTABLE_EQUALITY_ONLY",
        "legacy_loaded_commit": "8bd45e9874d6ce811d7261ee152fc2c43729e1b9",
        "legacy_state": "BLOCKED_INPUT_CONTRACT",
        "legacy_reason": "R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT",
        "legacy_checkpoint": None, "directed_state": "COMPATIBLE", "directed_reason": None,
        "directed_checkpoint": point, "counterfactual_checkpoint": point,
        "parity": False, "activation_authority": False, "trading_effect": "NONE",
        "consumer_release": asdict(cv), "provider_release": asdict(ov), "generation_id": g,
        "receipt_sha256": backfill.digest(dict(plan.receipts)["GATEWAY"]),
        "legacy_reader_sha256": (
            "561602097b48b5ce8170b3d876093f1fd849d8626d83b779c31dc71b0fa8ff96"
        ),
        "installed_source_sha256": (
            "eb2ba7b2d98a844b874dbd201e8c5ab9b9e99df82a487d52eceef8ba6870c178"
        ),
    }
    rows = tuple({**common, "strategy_id": strategy} for strategy in (
        "p90l90_legacy_main_ltc_inj", "p90l90_legacy_sub_dot_arb_apt",
    ))
    legacy = {lane: "BLOCKED_INPUT_CONTRACT"}
    backfill.verify_shadow_dispositions(plan, legacy, frozenset({lane}), rows)
    for bad in (rows[:1], rows + rows[:1], (
            rows[0], {**rows[1], "legacy_loaded_commit": cv.source_commit},
    )):
        with pytest.raises(backfill.BackfillBlocked, match="R06_DISPOSITION"):
            backfill.verify_shadow_dispositions(plan, legacy, frozenset({lane}), bad)


def test_observer_recovery_selection_requires_exact_retained_acceptance(tmp_path):
    from types import SimpleNamespace

    raw, prepared = b"activate", b"prepare"
    key = backfill.digest(raw)
    first_main, previous, main, reviewed = "a"*40, "b"*40, "c"*40, "d"*40
    source, dependency = "e"*40, "f"*64
    plan = {"component": "ENTRY_OBSERVER", "source_commit": source,
            "baseline_commit": "1"*40, "dependency_digest": dependency}
    selection = {"prepare_commit": "2"*40}
    stage = SimpleNamespace(
        _selected_successor_preparation=lambda *_a, **_kw: (selection, prepared),
        _successor_request=lambda value: plan if value == prepared else {},
    )
    adopted = "3"*64
    first = {"phase": "ADMISSION", "request_sha256": key, "reviewed_main": first_main,
             "manifest_sha256": "4"*64}
    stamp = "2026-12-10T02:14:00+00:00"

    def lines(rows):
        return b"".join(backfill._canonical(row) + b"\n" for row in rows)

    rows = [first, *({"phase": phase, "at": stamp}
                    for phase in backfill._OBSERVER_RETAINED_PREFIX[1:]
                    + backfill._OBSERVER_RECOVERY_SUFFIX)]
    rows[2]["reviewed_main"] = previous
    rows[4]["adopted_sha256"] = adopted
    rows[18].update(prior_journal_sha256=backfill.digest(lines(rows[:18])),
                    manifest_sha256=first["manifest_sha256"], adopted_sha256=adopted,
                    previous_main=previous, reviewed_main=main)
    rows[19].update(source_commit=source, manifest_sha256="5"*64)
    rows[20].update(source_commit=source, directory_mode="0550")
    rows[21]["adopted_sha256"] = adopted
    rows[-2].update(seconds=1801.5, samples=181, financial_readiness="NOT_CHECKED_HERE",
                    process={"pid": 123, "ticks": "1000", "commit": source,
                             "restarts": "0"}, snapshot={})
    rows[-1].update(source_commit=source, dependency_digest=dependency,
                    neighbors_unchanged=True, trading_effect="NONE")

    def git(*args):
        if args[0] == "merge-base":
            assert args[1] == "--is-ancestor"
            return b""
        assert args[1] in (ref + ":" + backfill._REQUEST
                           for ref in (first_main, previous, main))
        return raw

    def check(events=None, expected=(source, dependency)):
        return backfill.observer_recovery_selection(
            stage, key, lines(rows if events is None else events), expected=expected,
            reviewed_main=reviewed, git_bytes=git, backup_root=tmp_path,
        )

    accepted = check()
    assert accepted.process["pid"] == 123
    assert accepted.adopted_sha256 == adopted
    assert accepted.plan == plan and accepted.reviewed_main == main
    assert accepted.journal_digest == backfill.digest(lines(rows))
    for events in (rows[:-1], [*rows, rows[-1]], rows[1:]):
        with pytest.raises(backfill.BackfillBlocked, match="OBSERVER_SUCCESSOR_JOURNAL_SEQUENCE"):
            check(events)
    for index, value, error in (
        (18, {"prior_journal_sha256": "0"*64}, "RETAINED_IDENTITY"),
        (21, {"adopted_sha256": "0"*64}, "RETAINED_IDENTITY"),
        (20, {"directory_mode": "0750"}, "SELECTED"),
        (-2, {"seconds": 1799}, "STABILITY"),
        (-1, {"neighbors_unchanged": False}, "SELECTED"),
        (-1, {"trading_effect": "LIVE"}, "SELECTED"),
    ):
        altered = list(rows)
        altered[index] = {**rows[index], **value}
        with pytest.raises(backfill.BackfillBlocked, match="OBSERVER_SUCCESSOR_" + error):
            check(altered)
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVER_SUCCESSOR_SELECTED"):
        check(expected=("0"*40, dependency))


def test_observer_successor_selection_provenance_is_component_scoped():
    from dataclasses import replace

    observer = replace(member("ENTRY_OBSERVER"), selection_kind="OBSERVER_RECOVERY_ACCEPTED",
                       selection_journal_sha256="a"*64)
    assert (backfill.inventory_snapshot((observer,))[0]["selection_kind"]
            == "OBSERVER_RECOVERY_ACCEPTED")
    for bad in (replace(observer, component="ENTRY_MAIN"),
                replace(observer, selection_journal_sha256=None)):
        with pytest.raises(backfill.BackfillBlocked, match="SELECTION_PROVENANCE"):
            backfill.inventory_snapshot((bad,))


@pytest.mark.parametrize("rollback", [False, True])
def test_running_observer_selection_requires_terminal_direction(tmp_path, rollback):
    from types import SimpleNamespace

    raw, prepared = b"activate", b"prepare"
    key = backfill.digest(raw)
    main, baseline, target, dependency = "a"*40, "b"*40, "c"*40, "d"*64
    plan = {"component": "ENTRY_OBSERVER", "observer_successor_mode": "RUNNING",
            "baseline_commit": baseline, "source_commit": target,
            "dependency_digest": dependency}
    selected = baseline if rollback else target
    selection = {"prepare_commit": "e"*40}
    stage = SimpleNamespace(
        _selected_successor_preparation=lambda *_a, **_kw: (selection, prepared),
        _successor_request=lambda value: plan if value == prepared else {},
    )
    stamp = "2026-12-11T16:00:00+00:00"
    steps = ("STOP_INTENT", "STOP_PROVEN", "CURSOR_INTENT", "CURSOR_PROVEN",
             "BINDING_INTENT", "BINDING_PROVEN", "RELOAD_INTENT", "RELOAD_PROVEN",
             "START_INTENT", "START_PROVEN")
    rows = [{"phase": "ADMISSION", "request_sha256": key, "reviewed_main": main,
             "manifest_sha256": "f"*64}]
    rows.extend({"phase": "RUNNING_" + step, "at": stamp} for step in steps)
    if rollback:
        rows.append({"phase": "RUNNING_FAILURE", "at": stamp})
        rows.extend({"phase": "RUNNING_ROLLBACK_" + step, "at": stamp} for step in steps)
    process = {"pid": 123, "ticks": "1000", "commit": selected, "restarts": "0"}
    rows[-1]["process"] = process
    rows.extend([
        {"phase": "OBSERVER_ROLLBACK_STABILITY_PROVEN" if rollback
         else "OBSERVER_RUNNING_STABILITY_PROVEN", "at": stamp, "seconds": 1801,
         "samples": 180, "process": process, "snapshot": {}},
        {"phase": "COMPONENT_ROLLBACK_VERIFIED" if rollback else "COMPONENT_RUNTIME_ACCEPTED",
         "at": stamp, "source_commit": selected, "dependency_digest": dependency,
         "neighbors_unchanged": True},
    ])

    def git(*args):
        return raw if args[0] == "show" else b""

    def check(events):
        return backfill.running_observer_selection(
            stage, key, b"".join(backfill._canonical(row) + b"\n" for row in events),
            expected=(selected, dependency), reviewed_main=main, git_bytes=git,
            backup_root=tmp_path,
        )

    result = check(rows)
    assert result.rolled_back is rollback and result.process == process
    assert result.plan == plan
    for bad in (rows[:-1], rows[:2] + rows[3:], rows + [rows[-1]],
                rows[:-2] + [{**rows[-2], "seconds": 1799}, rows[-1]],
                rows[:-1] + [{**rows[-1], "neighbors_unchanged": False}]):
        with pytest.raises(backfill.BackfillBlocked):
            check(bad)


def test_transition_readback_selects_physical_not_active_pointer(tmp_path):
    import os

    from component_registry_receipts import ReceiptDirectory
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection

    prior_member = member("ENTRY_OBSERVER")
    candidate_member = member("ENTRY_OBSERVER", pid=101, digest="e"*64)
    store = ReceiptDirectory(tmp_path, owner_uid=os.geteuid())

    def plan(generation, physical, previous=None):
        release = physical.release()
        return build_plan(
            generation_id=generation, previous_generation=previous,
            selected=(ActiveSelection(generation, release, generation, release),),
            provided=(), required=(), installed_at={physical.component: physical.accepted_at},
        )

    old = plan("old", prior_member)
    new = plan("new", candidate_member, "old")
    store.stage(old.index, dict(old.receipts))
    store.stage(new.index, dict(new.receipts))
    assert store.active() is None
    for physical, selected in ((prior_member, old), (candidate_member, new)):
        assert backfill.transition_readback(old.index, new.index, (physical,), store) == (
            selected.index, {physical.component: (physical.processes[0].pid,)},
        )
    with pytest.raises(backfill.BackfillBlocked, match="TRANSITION_PHYSICAL_SELECTION"):
        backfill.transition_readback(
            old.index, new.index, (member("ENTRY_OBSERVER", digest="f"*64),), store,
        )
    with pytest.raises(backfill.BackfillBlocked, match="TRANSITION_PHYSICAL_SELECTION"):
        backfill.transition_readback(old.index, old.index, (prior_member,), store)


@pytest.mark.parametrize(("component", "kind"), [
    ("ENTRY_OBSERVER", "OBSERVER_INVOCATION_OBSERVED"),
    ("RUNTIME_RECOVERY_SUPERVISOR", "RECOVERY_INVOCATION_OBSERVED"),
    ("EXIT", "EXIT_SUCCESSOR_TRANSITIONAL"),
])
def test_selected_readback_requires_exact_sealed_admission(tmp_path, component, kind):
    import os
    from dataclasses import replace

    from component_registry_receipts import ReceiptDirectory
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection

    prior = replace(member(component), selection_kind=kind, selection_journal_sha256="f"*64)
    candidate = member(component, pid=101, digest="e"*64)
    store = ReceiptDirectory(tmp_path, owner_uid=os.geteuid())

    def stage(generation, physical, admission=None):
        release = physical.release()
        plan = build_plan(
            generation_id=generation, previous_generation=None,
            selected=(ActiveSelection(generation, release, generation, release),),
            provided=(), required=(), installed_at={component: physical.accepted_at},
            admission=admission,
        )
        store.stage(plan.index, dict(plan.receipts))
        return plan.index

    old = stage("old", prior, {component: backfill._transitional_admission(prior)})
    full = stage("full", prior)
    new = stage("new", candidate)
    assert backfill.selected_readback(old, (prior,), store)[0] == old
    if component == "EXIT":
        assert backfill.selected_readback(full, (prior,), store, observation_only=True)[0] == full
        with pytest.raises(backfill.BackfillBlocked, match="SELECTED_ADMISSION_DRIFT"):
            backfill.selected_readback(full, (prior,), store)
    with pytest.raises(backfill.BackfillBlocked, match="SELECTED_ADMISSION_DRIFT"):
        backfill.selected_readback(full, (prior,), store)
    assert backfill.transition_readback(old, new, (candidate,), store)[0] == new
    new_observed = replace(candidate, selection_kind=kind, selection_journal_sha256="f"*64)
    with pytest.raises(backfill.BackfillBlocked, match="SELECTED_ADMISSION_DRIFT"):
        backfill.transition_readback(old, new, (new_observed,), store)
    # Physical identity alone cannot promote a transition or pending behavior.
    if component in ("EXIT", "RUNTIME_RECOVERY_SUPERVISOR"):
        pending = replace(prior, selection_kind=(
            "EXIT_SUCCESSOR_OBSERVED_PENDING" if component == "EXIT"
            else "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"
        ))
        with pytest.raises(backfill.BackfillBlocked, match="BEHAVIOR_PENDING|OBSERVATION_ONLY"):
            backfill.selected_readback(old, (pending,), store)


def test_running_observer_history_chooses_exact_live_invocation(tmp_path, monkeypatch):
    from types import SimpleNamespace

    expected = ("a"*40, "b"*64)
    keys = ("c"*64, "d"*64)
    records = {}
    for key, pid in zip(keys, (123, 456), strict=True):
        path = tmp_path / ("observer-successor-" + key + ".jsonl")
        path.write_bytes(backfill._canonical({
            "phase": "COMPONENT_ROLLBACK_VERIFIED",
            "source_commit": expected[0], "dependency_digest": expected[1],
        }) + b"\n")
        records[key] = SimpleNamespace(process={"pid": pid, "ticks": "1000"})
    monkeypatch.setattr(backfill, "_protected_read", lambda path: path.read_bytes())
    monkeypatch.setattr(backfill, "running_observer_selection",
                        lambda stage, key, body, **kw: records[key])

    def select(pid, ticks):
        return backfill._running_observer_history(
            None, tmp_path, tmp_path, expected, "e"*40, lambda *a: b"",
            process_identity=(pid, ticks),
        )

    assert select(456, "1000") is records[keys[1]]
    for pid, ticks in ((456, "1001"), (789, "1000")):
        with pytest.raises(backfill.BackfillBlocked, match="RUNNING_OBSERVER_HISTORY_PROCESS"):
            select(pid, ticks)
    records[keys[0]].process = records[keys[1]].process
    with pytest.raises(backfill.BackfillBlocked, match="RUNNING_OBSERVER_HISTORY_PROCESS"):
        select(456, "1000")


def test_prepared_registry_artifact_rejects_prior_process_drift():
    from bybit_workbench.component_compatibility_registry import ComponentRelease

    prior = member("ENTRY_OBSERVER")
    release = ComponentRelease("ENTRY_OBSERVER", "new", "d"*40, "e"*64, "c"*64)
    artifact = backfill.PreparedRegistryArtifact(release, "a"*64, (100,), "f"*64)
    backfill.verify_prepared_registry_prior(artifact, (prior,))
    for changed in (member("ENTRY_OBSERVER", pid=101), member("ENTRY_OBSERVER", digest="b"*64)):
        with pytest.raises(backfill.BackfillBlocked, match="PREPARED_REGISTRY_PRIOR_PROCESS"):
            backfill.verify_prepared_registry_prior(artifact, (changed,))


def test_neutral_candidate_does_not_inherit_directed_contracts():
    from component_registry_writer import build_plan

    from bybit_workbench import p90_component_contracts as catalogue
    from bybit_workbench.component_compatibility_registry import ActiveSelection

    components = {component for component, _ in catalogue.declared_lane_scope()} | {
        "MARKET_SOURCE", "BYBIT_LATENCY",
    }
    releases = tuple(member(component, pid=i+100).release()
                     for i, component in enumerate(sorted(components)))
    g = "full-declared"
    selected = build_plan(
        generation_id=g, previous_generation=None,
        selected=tuple(ActiveSelection(g, r, g, r) for r in releases),
        provided=tuple(c for r in releases for c in catalogue.declared_provisions(r)),
        required=tuple(c for r in releases for c in catalogue.declared_requirements(r)),
        installed_at={r.component_id: datetime(2026, 12, 11, tzinfo=UTC) for r in releases},
    )
    neutral = member("BYBIT_LATENCY", digest="f"*64).release()
    proof = backfill.PreparedRegistryArtifact(neutral, "a"*64, (100,), "d"*64)
    assert backfill.attest_contract_neutral_component(selected, proof, catalogue) == (
        neutral, (), (),
    )
    directed = member("ENTRY_OBSERVER", digest="f"*64).release()
    with pytest.raises(backfill.BackfillBlocked, match="CONTRACT_ATTESTATION_REQUIRED"):
        backfill.attest_contract_neutral_component(
            selected, backfill.PreparedRegistryArtifact(directed, "a"*64, (100,), "d"*64),
            catalogue,
        )


@pytest.mark.parametrize("rollback", [False, True])
def test_file_successor_receipt_requires_exact_reviewed_terminal(tmp_path, rollback):
    from types import SimpleNamespace

    raw, prepared = b"activate", b"prepare"
    key = backfill.digest(raw)
    main, prior, target, dep = "a"*40, "b"*40, "c"*40, "d"*64
    plan = {"component": "BYBIT_LATENCY", "baseline_commit": prior,
            "source_commit": target, "dependency_digest": dep}
    stage = SimpleNamespace(
        _selected_successor_preparation=lambda *a, **kw: ({}, prepared),
        _successor_request=lambda _raw: plan,
        _file_successor_plan=lambda _plan: True,
    )
    rows = [{"phase": "SUCCESSOR_ADMISSION", "reviewed_main": main,
             "request_sha256": key, "prepare_request_sha256": backfill.digest(prepared),
             "manifest_sha256": "e"*64, "prior_pid": 100,
             "backup": str(tmp_path / ("successor-activation-" + key))},
            {"phase": "SUCCESSOR_STOP_INTENT"},
            {"phase": "SUCCESSOR_START_INTENT"}]
    if rollback:
        rows.extend([{"phase": "SUCCESSOR_FORWARD_FAILED"},
                     {"phase": "SUCCESSOR_ROLLBACK_START_INTENT"}])
    rows.append({
        "phase": "SUCCESSOR_ROLLBACK_VERIFIED" if rollback else "COMPONENT_RUNTIME_ACCEPTED",
        "at": "2026-12-11T17:00:00+00:00",
        "evidence": {"source_commit": prior if rollback else target, "dependency_digest": dep,
                     "runtime_behavior_verified": True, "neighbors_unchanged": True, "pid": 101},
    })

    def select(events):
        return backfill.file_successor_selection(
            stage, key, b"".join(backfill._canonical(row) + b"\n" for row in events),
            reviewed_main=main, git_bytes=lambda *a: raw, backup_root=tmp_path,
        )

    assert select(rows).rollback is rollback
    assert select(rows[:-1]) is None
    for value in ({"neighbors_unchanged": False}, {"pid": 100}, {"source_commit": "f"*40}):
        with pytest.raises(backfill.BackfillBlocked, match="FILE_SUCCESSOR_BEHAVIOR"):
            select([*rows[:-1], {**rows[-1], "evidence": {**rows[-1]["evidence"], **value}}])
    with pytest.raises(backfill.BackfillBlocked, match="FILE_SUCCESSOR_SEQUENCE"):
        select([rows[0], rows[-1]])


def test_directed_candidate_requires_exact_isolated_endpoint_test_evidence(tmp_path):
    from component_registry_writer import build_plan

    from bybit_workbench import p90_component_contracts as catalogue
    from bybit_workbench.component_compatibility_registry import ActiveSelection

    components = {component for component, _ in catalogue.declared_lane_scope()} | {"MARKET_SOURCE"}
    releases = tuple(member(component, pid=i+100).release()
                     for i, component in enumerate(sorted(components)))
    g = "prior"
    selected = build_plan(
        generation_id=g, previous_generation=None,
        selected=tuple(ActiveSelection(g, r, g, r) for r in releases),
        provided=tuple(c for r in releases for c in catalogue.declared_provisions(r)),
        required=tuple(c for r in releases for c in catalogue.declared_requirements(r)),
        installed_at={r.component_id: datetime(2026, 12, 11, tzinfo=UTC) for r in releases},
    )
    release = member("ENTRY_OBSERVER", digest="f"*64).release()
    artifact = backfill.PreparedRegistryArtifact(release, "a"*64, (100,), "d"*64)
    subject, provided, required = backfill.candidate_contract_subject(
        selected, artifact, catalogue, "e"*64,
    )
    assert len(provided) == len(required) == 2
    assert len(subject["affected_resolutions"]) == 6
    subjects = [backfill.digest(backfill._canonical([kind, row]))
                for kind, rows in (("contract", subject["contracts"]),
                                   ("resolution", subject["affected_resolutions"]))
                for row in rows]
    evidence = {
        "fixture": "isolated", "behavior": "ACTUAL_ISOLATED_ENDPOINT_PROBE",
        "isolated_probe": {"endpoint_result": "PASS"},
        "endpoint": {"module": "fixture", "symbol": "probe",
                      "source": "fixture.py", "source_sha256": "0" * 64},
    }
    proof = {
        "subject": subject, "evidence_kind": "ISOLATED_ENDPOINT_TEST",
        "runtime_behavior_verified": False,
        "cases": [{"subject_sha256": key, "test_case": "fixture::case_" + str(i),
                   "evidence": evidence, "evidence_sha256": backfill.digest(
                       backfill._canonical(evidence)),
                   "result": "PASS"} for i, key in enumerate(subjects)],
    }
    run_id = "20261211T180000Z_" + "a"*10
    path = tmp_path / "runs" / (run_id + ".json")
    tokens = (
        b"C0_CANDIDATE_GRAPH=PASS", b"C1_CAUSAL_SIMULATED=PASS",
        b"C2_PG16_SOURCE_LOCK_ROLE=PASS", b"C2_REAL_AF_UNIX_SYNTHETIC_PRIVATE_IPC=PASS",
        b"C2_FULL_SCHEMA_CI_67=PASS", b"C3_SIGNED_REAL_EXCHANGE=NOT_EXERCISED",
        b"P90_CANDIDATE_PREFLIGHT=PASS_OFFLINE_ARCHIVE_C0_C1_C2_SQL",
    )

    def check(value, *, missing=False, old_schema=False, failure=False):
        log = b"\n".join(tokens)
        if old_schema:
            log = log.replace(b"C2_FULL_SCHEMA_CI_67=PASS", b"C2_FULL_SCHEMA_CI_66=PASS")
        if failure:
            log += b"\nC2_FULL_SCHEMA_CI_67=FAIL:fixture"
        if not missing:
            log += b"\nP90_DIRECTED_CONTRACT_ATTESTATION=" + backfill._canonical(value)
        log_sha = backfill.digest(log)
        receipt = backfill._canonical({
            "id": run_id, "expected_commit": release.source_commit,
            "candidate_root": str(path.parent.parent / release.source_commit),
            "state": "PASS", "test_cluster_stopped": True,
            "mode": "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL",
            "github_tree_inventory_sha256": "2"*64,
            "preflight_log": str(path.with_suffix(".preflight.log")),
            "preflight_log_sha256": log_sha, "prod_db_changed": False,
            "prod_services_changed": False, "prod_symlink_changed": False,
            "exchange_mutation": False,
        })
        backfill.verify_candidate_contract_rehearsal(
            subject, {"run_id": run_id, "receipt_sha256": backfill.digest(receipt),
                      "log_sha256": log_sha}, receipt, log, receipt_path=path,
        )

    check(proof)
    for options in ({"old_schema": True}, {"failure": True}):
        with pytest.raises(backfill.BackfillBlocked, match="REHEARSAL_LEVELS"):
            check(proof, **options)
    for value in ({**proof, "cases": proof["cases"][:-1]},
                  {**proof, "runtime_behavior_verified": True},
                  {**proof, "subject": {**subject, "prior_index_sha256": "0"*64}}):
        with pytest.raises(backfill.BackfillBlocked, match="CANDIDATE_CONTRACT_ENDPOINT"):
            check(value)
    with pytest.raises(backfill.BackfillBlocked, match="ENDPOINT_EVIDENCE_REQUIRED"):
        check(proof, missing=True)


@pytest.mark.parametrize("component,units", [
    ("MARKET_SOURCE", ("native.service",)),
    ("PRIVATE_RUNTIME", ("main.service", "sub.service")),
    ("GATEWAY", ("gateway.service",)),
])
@pytest.mark.parametrize("rollback", [False, True])
def test_special_successor_terminal_proof(component, units, rollback):
    from types import SimpleNamespace

    raw, prepared = b"activate", b"prepare"
    key = backfill.digest(raw)
    main, prior, target, dep = "a"*40, "b"*40, "c"*40, "d"*64
    plan = {"component": component, "baseline_commit": prior,
            "source_commit": target, "dependency_digest": dep}
    stage = SimpleNamespace(
        _selected_successor_preparation=lambda *a, **kw: ({}, prepared),
        _successor_request=lambda _raw: plan,
        registered_component_scope=lambda: {component: ("root", units)},
    )
    prefix = "ROLLBACK_" if rollback else "DEPLOY_"
    rows = [{"phase": "ADMISSION", "reviewed_main": main, "request_sha256": key,
             "manifest_sha256": "e"*64}]
    rows.extend({"phase": prefix + phase} for phase in (
        "START_INTENT", "IDENTITY_VERIFIED", "SCOPE_VERIFIED",
    ))
    terminal = {
        "phase": "COMPONENT_ROLLBACK_VERIFIED" if rollback else "COMPONENT_RUNTIME_ACCEPTED",
        "at": "2026-12-11T18:00:00+00:00",
        "source_commit": prior if rollback else target, "dependency_digest": dep,
        "neighbors_unchanged": True,
        "registry_processes": {u: {"pid": i+100, "ticks": "1000", "restarts": "0"}
                               for i, u in enumerate(units)},
    }
    rows.append(terminal)

    def select(events):
        return backfill.special_successor_selection(
            stage, key, b"".join(backfill._canonical(row) + b"\n" for row in events),
            reviewed_main=main, git_bytes=lambda *a: raw,
        )

    assert select(rows).rollback is rollback
    assert select(rows[:-1]) is None
    for change in ({"registry_processes": {}}, {"neighbors_unchanged": False},
                   {"source_commit": "f"*40}):
        with pytest.raises(backfill.BackfillBlocked, match="SPECIAL_SUCCESSOR_"):
            select([*rows[:-1], {**terminal, **change}])
    with pytest.raises(backfill.BackfillBlocked, match="SPECIAL_SUCCESSOR_TERMINAL"):
        select([rows[0], terminal])


def test_special_successor_observation_reuses_terminal_artifact_after_reboot(tmp_path, monkeypatch):
    from types import SimpleNamespace

    key = "a" * 64
    source, dependency = "c" * 40, "d" * 64
    path = tmp_path / ("successor-activation-" + key + ".jsonl")
    terminal = {
        "phase": "COMPONENT_RUNTIME_ACCEPTED", "source_commit": source,
        "dependency_digest": dependency,
        "registry_processes": {"gateway.service": {"pid": 100}},
    }
    path.write_bytes(backfill._canonical(terminal) + b"\n")
    selected = SimpleNamespace(plan={"component": "GATEWAY"})
    monkeypatch.setattr(
        backfill, "_protected_read", lambda value, *args, **kwargs: value.read_bytes(),
    )
    monkeypatch.setattr(backfill, "_inventory_history_paths", lambda *_: (path,))
    monkeypatch.setattr(backfill, "special_successor_selection", lambda *_a, **_kw: selected)
    stage = SimpleNamespace()
    expected = {"GATEWAY": (source, dependency)}
    before = {"gateway.service": {"MainPID": "200"}}

    assert backfill._special_successor_history(
        stage, tmp_path, expected, before, "e" * 40, lambda *_a: b"",
    ) == {}
    assert backfill._special_successor_history(
        stage, tmp_path, expected, before, "e" * 40, lambda *_a: b"",
        observation_only=True,
    ) == {"GATEWAY": selected}
    assert not backfill._special_successor_process_identities_match(
        {"gateway.service": {"pid": 200}}, terminal["registry_processes"],
        observation_only=False,
    )
    assert backfill._special_successor_process_identities_match(
        {"gateway.service": {"pid": 200}}, terminal["registry_processes"],
        observation_only=True,
    )

def test_exit_successor_early_journal_and_checkpoint(tmp_path, monkeypatch):
    from unittest.mock import Mock

    import component_dependency_prepare as stage

    main, previous, commit, dependency = "a"*40, "b"*40, "c"*40, "d"*64
    raw, prepared = b"activation", b"preparation"
    key = backfill.digest(raw)
    backup = tmp_path / ("exit-successor-" + key)
    backup.mkdir()
    prior, unit, manifest, receipt = b"prior", b"candidate", b"manifest", b"receipt"
    plan = {"component": "EXIT", "baseline_commit": previous,
            "source_commit": commit, "dependency_digest": dependency}
    identity = {"pid": 100, "loaded_exit_component_commit": previous,
                "expected_dependency_digest": dependency}
    process = {"pid": 200, "loaded_exit_component_commit": commit,
               "expected_dependency_digest": dependency, "n_restarts": 0}
    proof = {
        "prior_identity": identity, "prior_commit": previous, "boot_id": "fixture",
        "manager_policy": {"UnitFileState": "enabled"}, "neighbors": {"pid": 300},
        "backup": {"mode": "COMPONENT_IMMUTABLE_REFERENCE", "db_scope": "NONE"},
        "binding_sha256": {name: backfill.digest(data) for name, data in {
            "prior.service": prior, "candidate.service": unit,
            "manifest.json": manifest, "preparation.json": receipt,
        }.items()},
    }
    checkpoint = backfill._canonical(proof)
    for name, data in (("checkpoint.json", checkpoint),
                       ("backup.json", backfill._canonical(proof["backup"])),
                       ("neighbors.json", backfill._canonical(proof["neighbors"]))):
        (backup / name).write_bytes(data)
    header = {
        "phase": "SUCCESSOR_ADMISSION", "reviewed_main": main, "request_sha256": key,
        "prepare_request_sha256": backfill.digest(prepared),
        "manifest_sha256": backfill.digest(manifest), "prior_pid": 100,
        "backup": str(backup), "exit_early_protocol": 1,
        "checkpoint_sha256": backfill.digest(checkpoint),
    }
    at = "2026-12-11T12:00:00+00:00"
    rows = [header, *({"phase": "SUCCESSOR_" + step, "at": at}
                     for step in stage._EXIT_WINDOW_STEPS)]
    rows[1]["snapshot"] = {"process": identity, "binding_sha256": backfill.digest(prior)}
    rows[-1]["process"] = process
    rows.append({
        "phase": "COMPONENT_RUNTIME_ACCEPTED", "at": at,
        "source_commit": commit, "dependency_digest": dependency,
        "neighbors_unchanged": True, "trading_effect": "NONE",
        "evidence": {"pid": 200, "process": process, "runtime_behavior_verified": True,
                     "financial_readiness": "NOT_CHECKED_HERE",
                     "real_position_exit": "NOT_EXERCISED", "samples": 3, "seconds": 31},
    })
    monkeypatch.setattr(stage, "_selected_successor_preparation", Mock(return_value=({}, prepared)))
    monkeypatch.setattr(stage, "_successor_request", Mock(return_value=plan))
    monkeypatch.setattr(backfill, "_protected_read", lambda path, *args, **kw: path.read_bytes())

    def select(events, *, observation_only=False):
        journal = b"".join(backfill._canonical(row) + b"\n" for row in events)
        (tmp_path / ("exit-successor-" + key + ".jsonl")).write_bytes(journal)
        return backfill.exit_successor_selection(
            stage, key, journal, expected=(commit, dependency), reviewed_main=main,
            git_bytes=lambda *args: raw, backup_root=tmp_path, observation_only=observation_only,
        )

    def verify(selected):
        backfill._verify_exit_early_checkpoint(
            stage, selected, tmp_path, prior=prior, unit=unit, manifest=manifest, receipt=receipt,
        )

    selected = select(rows)
    verify(selected)
    # Missing proof steps, rollback and malformed protocol cannot be accepted.
    for events in (rows[:3] + rows[4:], rows[:-2] + rows[-1:],
                   rows[:-1] + [{**rows[-1], "phase": "SUCCESSOR_ROLLBACK_VERIFIED"}],
                   [{**header, "exit_early_protocol": True}, *rows[1:]]):
        with pytest.raises(backfill.BackfillBlocked):
            select(events)
    selected = select(rows)
    (backup / "neighbors.json").write_bytes(b"{}")
    with pytest.raises(backfill.BackfillBlocked, match="CHECKPOINT_DRIFT"):
        verify(selected)
    (backup / "neighbors.json").write_bytes(backfill._canonical(proof["neighbors"]))
    (backup / "checkpoint.json").write_bytes(b"{}")
    with pytest.raises(backfill.BackfillBlocked, match="CHECKPOINT_HASH"):
        verify(selected)
    (backup / "checkpoint.json").write_bytes(checkpoint)
    changed = [*rows[:-2], {**rows[-2], "process": {**process, "pid": 999}}, rows[-1]]
    with pytest.raises(RuntimeError, match="EVIDENCE_DRIFT"):
        verify(select(changed))
    # Exact historical legacy format is still readable.
    legacy = [dict(header), *[row for row in rows[1:] if row["phase"] not in (
        "SUCCESSOR_STOP_COMMAND_INTENT", "SUCCESSOR_STOP_PROVEN", "SUCCESSOR_START_PROVEN",
    )]]
    legacy[0].pop("exit_early_protocol")
    legacy[0].pop("checkpoint_sha256")
    verify(select(legacy))
    pending = {**rows[-1], "phase": "SUCCESSOR_SELECTED_BEHAVIOR_PENDING",
               "runtime_behavior_verified": False,
               "evidence": {"pid": 200, "process": process, "runtime_behavior_verified": False,
                            "financial_readiness": "NOT_VERIFIED",
                            "reason": "SCOPED_BEHAVIOR_UNVERIFIED", "samples": 30, "seconds": 117}}
    with pytest.raises(backfill.BackfillBlocked, match="JOURNAL_SEQUENCE"):
        select([*rows[:-1], pending])
    observed = select([*rows[:-1], pending], observation_only=True)
    assert observed.behavior_verified is False
    verify(observed)
    with pytest.raises(backfill.BackfillBlocked, match="PENDING_BEHAVIOR"):
        select([*rows[:-1], {**pending, "evidence": {
            **pending["evidence"], "financial_readiness": "NOT_CHECKED_HERE",
        }}], observation_only=True)
    with pytest.raises(backfill.BackfillBlocked, match="JOURNAL_SEQUENCE"):
        select([*rows[:-2], pending], observation_only=True)


def test_exit_physical_observation_cannot_admit_initial_activation():
    from dataclasses import replace

    kind = "EXIT_SUCCESSOR_OBSERVED_PENDING"
    row = replace(member("EXIT"), selection_kind=kind, selection_journal_sha256="f"*64)
    assert backfill.inventory_snapshot((row,))[0]["selection_kind"] == kind
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVATION_ONLY_INVENTORY"):
        backfill._require_admissible_inventory((row,))
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVATION_ONLY_INVENTORY"):
        backfill.build_initial_plan(
            generation_id="initial", inventory=(row,), provided=(), required=(),
            reviewed_lanes=frozenset(), legacy={},
        )


def test_transitional_lineage_admission_is_explicit_and_behavior_pending_stays_blocked():
    from dataclasses import replace

    transitional = replace(
        member("EXIT"), selection_kind="EXIT_SUCCESSOR_TRANSITIONAL",
        selection_journal_sha256="f"*64,
    )
    snapshot = backfill.inventory_snapshot((transitional,))[0]
    assert snapshot["admission"]["status"] == "TRANSITIONAL_ACCEPTED"
    assert snapshot["admission"]["lineage"] == "TRANSITIONAL_UNVERIFIED"
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVATION_ONLY_INVENTORY"):
        backfill._require_admissible_inventory((transitional,))
    backfill._require_admissible_inventory((transitional,), allow_transitional=True)

    pending = replace(transitional, selection_kind="EXIT_SUCCESSOR_OBSERVED_PENDING")
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVATION_ONLY_INVENTORY"):
        backfill._require_admissible_inventory((pending,), allow_transitional=True)


def test_observer_new_invocation_is_observation_not_acceptance():
    from dataclasses import replace

    before = {"commit": "a"*40, "pid": 100, "ticks": "1000", "restarts": "0",
              "cwd": "/sealed/observer"}
    after = {**before, "pid": 200, "ticks": "2000"}
    assert backfill._observer_invocation_matches(before, before, observation_only=False)
    assert not backfill._observer_invocation_matches(after, before, observation_only=False)
    assert backfill._observer_invocation_matches(after, before, observation_only=True)
    for changed in ({**after, "commit": "b"*40}, {**after, "cwd": "/other"},
                    {**after, "restarts": "not-a-count"}, {**before, "restarts": "1"}):
        assert not backfill._observer_invocation_matches(changed, before, observation_only=True)
    assert backfill._observer_invocation_matches(
        {**after, "restarts": "2"}, before, observation_only=True,
    )
    assert not backfill._observer_invocation_matches(
        {**after, "restarts": "2"}, before, observation_only=False,
    )
    kind = "OBSERVER_INVOCATION_OBSERVED"
    row = replace(member("ENTRY_OBSERVER"), selection_kind=kind,
                  selection_journal_sha256="f"*64)
    assert backfill.inventory_snapshot((row,))[0]["selection_kind"] == kind
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVATION_ONLY_INVENTORY"):
        backfill.build_initial_plan(
            generation_id="initial", inventory=(row,), provided=(), required=(),
            reviewed_lanes=frozenset(), legacy={},
        )


@pytest.mark.parametrize("case", [
    "exact", "descendant", "changed_request", "wrong_digest", "component", "source",
    "dependency", "unrelated", "invalid_reference", "unreviewed_actual",
])
def test_observer_predecessor_preserves_exact_request_across_main(case):
    from dataclasses import replace

    reference, actual, current = "a"*40, "b"*40, "c"*40
    raw = b'{"component":"ENTRY_OBSERVER"}\n'
    request = backfill.digest(raw)
    receipt = backfill.AcceptedBinding(
        "ENTRY_OBSERVER", "d"*40, "e"*64, request, actual, "f"*64,
        datetime(2026, 12, 8, tzinfo=UTC), {},
    )
    plan = {"prior_binding_main": reference, "prior_binding_request_sha256": request}
    if case == "exact":
        receipt = replace(receipt, reviewed_main=reference)
    elif case == "wrong_digest":
        plan["prior_binding_request_sha256"] = "0"*64
    elif case == "component":
        receipt = replace(receipt, component="EXIT")
    elif case == "source":
        receipt = replace(receipt, source_commit="0"*40)
    elif case == "dependency":
        receipt = replace(receipt, dependency_digest="0"*64)
    elif case == "invalid_reference":
        plan["prior_binding_main"] = "not-a-commit"

    def git(*args):
        if args[0] == "merge-base":
            if ((case == "unrelated" and args[2:] == (reference, actual))
                    or (case == "unreviewed_actual" and args[2:] == (actual, current))):
                raise RuntimeError("not an ancestor")
            assert args[1] == "--is-ancestor"
            assert args[2:] in ((reference, receipt.reviewed_main),
                                (receipt.reviewed_main, current))
            return b""
        assert args[0] == "show"
        assert args[1] in (reference + ":" + backfill._REQUEST,
                           actual + ":" + backfill._REQUEST)
        if case == "changed_request" and args[1].startswith(actual):
            return raw + b" "
        return raw

    def check():
        return backfill._observer_predecessor_request(
            receipt, plan, prior=Path("d"*40), dependency=Path("e"*64),
            reviewed_main=current, git_bytes=git,
        )

    if case in ("exact", "descendant"):
        assert check() == raw
    elif case in ("unrelated", "unreviewed_actual"):
        with pytest.raises(RuntimeError, match="not an ancestor"):
            check()
    else:
        with pytest.raises(backfill.BackfillBlocked, match="OBSERVER_SUCCESSOR_PREDECESSOR"):
            check()


@pytest.mark.parametrize(("pid", "restarts", "ticks", "observation_only", "expected"), [
    (100, 0, "1000", False, "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"),
    (100, 0, "1000", True, "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"),
    (200, 0, "2000", True, "RECOVERY_INVOCATION_OBSERVED"),
    (200, 0, "2000", False, None),
    (200, 1, "2000", True, None),
    (100, 1, "1000", False, None),
    (0, 0, "2000", True, None),
    (200, 0, "", True, None),
])
def test_recovery_invocation_kind(pid, restarts, ticks, observation_only, expected):
    process = backfill.ProcessIdentity("fixture.service", pid, ticks, restarts)
    if expected is None:
        with pytest.raises(backfill.BackfillBlocked, match="SUCCESSOR_PROCESS_DRIFT"):
            backfill._recovery_invocation_kind(process, 100, observation_only=observation_only)
    else:
        assert backfill._recovery_invocation_kind(
            process, 100, observation_only=observation_only,
        ) == expected


def test_recovery_invocation_observation_cannot_activate_registry():
    from dataclasses import replace

    kind = "RECOVERY_INVOCATION_OBSERVED"
    row = replace(member("RUNTIME_RECOVERY_SUPERVISOR"), selection_kind=kind,
                  selection_journal_sha256="f"*64)
    assert backfill.inventory_snapshot((row,))[0]["selection_kind"] == kind
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVATION_ONLY_INVENTORY"):
        backfill.build_initial_plan(
            generation_id="initial", inventory=(row,), provided=(), required=(),
            reviewed_lanes=frozenset(), legacy={},
        )
    for invalid in (replace(row, component="EXIT"),
                    replace(row, selection_journal_sha256=None)):
        with pytest.raises(backfill.BackfillBlocked, match="SELECTION_PROVENANCE"):
            backfill.inventory_snapshot((invalid,))


def _complete_shadow_fixture():
    from dataclasses import replace

    from component_dependency_prepare import registered_component_scope

    from bybit_workbench.p90_component_contracts import (
        declared_lane_scope,
        declared_provisions,
        declared_requirements,
    )

    observed = {
        "EXIT": "EXIT_SUCCESSOR_OBSERVED_PENDING",
        "ENTRY_OBSERVER": "OBSERVER_INVOCATION_OBSERVED",
        "RUNTIME_RECOVERY_SUPERVISOR": "RECOVERY_INVOCATION_OBSERVED",
    }
    inventory = []
    pid = 100
    for component, (_, units) in registered_component_scope().items():
        processes = tuple(backfill.ProcessIdentity(unit, pid + i, "1000")
                          for i, unit in enumerate(units))
        pid += len(units)
        kind = observed.get(component, "DEPENDENCY_BIND_ACCEPTED")
        inventory.append(replace(
            member(component), processes=processes, selection_kind=kind,
            selection_journal_sha256="f"*64 if component in observed else None,
        ))
    inventory = tuple(inventory)
    releases = tuple(m.release() for m in inventory)
    scope = declared_lane_scope()
    evidence = backfill.InitialContractEvidence(
        inventory_sha256=backfill.inventory_digest(inventory),
        provided=tuple(p for r in releases for p in declared_provisions(r)),
        required=tuple(q for r in releases for q in declared_requirements(r)),
        reviewed_lanes=scope, legacy={key: "COMPATIBLE" for key in scope},
    )
    return inventory, evidence


def test_complete_shadow_observation_reaches_endpoint_verification_not_activation():
    inventory, evidence = _complete_shadow_fixture()
    # Real verifier: declarations and physical identity alone are insufficient.
    with pytest.raises(RuntimeError) as caught:
        backfill.verify_initial_shadow(
            generation_id="initial-shadow", inventory=inventory, evidence=evidence,
        )
    assert "OBSERVATION_ONLY_INVENTORY" not in str(caught.value)
    assert "REMAINING" in str(caught.value)
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVATION_ONLY_INVENTORY"):
        backfill.build_initial_plan(
            generation_id="initial-shadow", inventory=inventory,
            provided=evidence.provided, required=evidence.required,
            reviewed_lanes=evidence.reviewed_lanes, legacy=evidence.legacy,
        )


def test_complete_shadow_observation_rejects_scope_and_evidence_drift():
    from dataclasses import replace

    inventory, evidence = _complete_shadow_fixture()
    for changed, proof, reason in (
        (inventory[:-1], evidence, "SHADOW_PHYSICAL_SCOPE"),
        (inventory, replace(evidence, inventory_sha256="0"*64), "INITIAL_ATTESTATION_DRIFT"),
        (inventory, replace(evidence, reviewed_lanes=frozenset()), "SHADOW_DECLARED_SCOPE"),
    ):
        with pytest.raises(backfill.BackfillBlocked, match=reason):
            backfill.verify_initial_shadow(
                generation_id="initial-shadow", inventory=changed, evidence=proof,
            )
    with pytest.raises(ValueError, match="P90_REGISTRY_DECLARED_LANE_SCOPE"):
        backfill.verify_initial_shadow(
            generation_id="initial-shadow", inventory=inventory,
            evidence=replace(evidence, required=evidence.required[:-1]),
        )


def test_complete_shadow_result_has_no_activation_plan(monkeypatch):
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection

    inventory, evidence = _complete_shadow_fixture()
    calls = []

    def verified(**kwargs):
        # Synthetic orchestration test only: endpoint validators are covered
        # separately, and the real missing-proof path is tested above.
        calls.append(kwargs)
        generation = kwargs["generation_id"]
        releases = tuple(m.release() for m in inventory)
        return build_plan(
            generation_id=generation, previous_generation=None,
            selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases),
            provided=evidence.provided, required=evidence.required,
            installed_at={m.component: m.accepted_at for m in inventory},
        )

    monkeypatch.setattr(backfill, "_build_initial_shadow_plan", verified)
    result = backfill.verify_initial_shadow(
        generation_id="initial-shadow", inventory=inventory, evidence=evidence,
    )
    assert len(calls) == 1
    assert calls[0]["inventory"] == inventory
    assert calls[0]["remaining_endpoint_shadow"] == evidence.remaining_endpoint_shadow
    assert result["inventory_sha256"] == evidence.inventory_sha256
    assert result["activation_authority"] is False
    assert result["registry_written"] is False
    assert set(result) == {
        "state", "inventory_sha256", "draft_index_sha256", "lanes",
        "activation_authority", "registry_written",
    }
    assert len(result["lanes"]) == 28
    assert {(r["consumer"], r["lane"]) for r in result["lanes"]} == evidence.reviewed_lanes
    assert all(r["directed"] == r["legacy"] == "COMPATIBLE" for r in result["lanes"])
    with pytest.raises(backfill.BackfillBlocked, match="OBSERVATION_ONLY_INVENTORY"):
        backfill.build_initial_plan(
            generation_id="initial-shadow", inventory=inventory,
            provided=evidence.provided, required=evidence.required,
            reviewed_lanes=evidence.reviewed_lanes, legacy=evidence.legacy,
        )
    assert len(calls) == 1



def test_exit_repeat_rollback_selects_restored_process_and_proves_checkpoint(tmp_path, monkeypatch):
    from unittest.mock import Mock

    import component_dependency_prepare as stage

    main, next_main = "a" * 40, "b" * 40
    original, current, failed, dependency = "c" * 40, "d" * 40, "e" * 40, "f" * 64
    forward_raw, rollback_raw = b"first-select", b"second-select"
    forward_prepared, rollback_prepared = b"first-prepare", b"second-prepare"
    forward_key, rollback_key = backfill.digest(forward_raw), backfill.digest(rollback_raw)
    binding = {"prior_binding_main": "1" * 40, "prior_binding_request_sha256": "2" * 64}
    first_plan = {"component": "EXIT", "baseline_commit": original, "source_commit": current,
                  "dependency_digest": dependency, **binding}
    second_plan = {**first_plan, "baseline_commit": current, "source_commit": failed,
                   "prior_successor_main": main, "prior_successor_request_sha256": forward_key}
    plans = {forward_prepared: first_plan, rollback_prepared: second_plan}
    preparations = {forward_raw: forward_prepared, rollback_raw: rollback_prepared}
    monkeypatch.setattr(stage, "_selected_successor_preparation",
                        Mock(side_effect=lambda raw, **kw: ({}, preparations[raw])))
    monkeypatch.setattr(stage, "_successor_request", Mock(
        side_effect=lambda raw, **_kwargs: plans[raw],
    ))
    monkeypatch.setattr(backfill, "_protected_read", lambda path, *a, **kw: path.read_bytes())
    monkeypatch.setattr(backfill, "_inventory_history_paths",
                        lambda root, pattern: sorted(root.glob(pattern)))

    def git_bytes(*args):
        if args[0] == "merge-base":
            return b""
        return {main: forward_raw, next_main: rollback_raw}[args[1].split(":")[0]]

    at = "2026-12-11T12:00:00+00:00"

    def process(pid, commit):
        return {"pid": pid, "pid_start_ticks": str(pid * 10), "n_restarts": 0,
                "loaded_exit_component_commit": commit, "expected_dependency_digest": dependency}

    def terminal(phase, identity, accepted):
        evidence = {"pid": identity["pid"], "process": identity,
                    "runtime_behavior_verified": accepted,
                    "samples": 3, "seconds": 31, "financial_readiness":
                    "NOT_CHECKED_HERE" if accepted else "NOT_VERIFIED"}
        if accepted:
            evidence["real_position_exit"] = "NOT_EXERCISED"
        else:
            evidence["reason"] = "SCOPED_BEHAVIOR_UNVERIFIED"
        return {"phase": phase, "at": at, "source_commit": identity["loaded_exit_component_commit"],
                "dependency_digest": dependency, "neighbors_unchanged": True,
                "trading_effect": "NONE",
                "runtime_behavior_verified": accepted, "evidence": evidence}

    def save(key, events):
        path = tmp_path / ("exit-successor-" + key + ".jsonl")
        raw = b"".join(backfill._canonical(row) + b"\n" for row in events)
        path.write_bytes(raw)
        return raw

    selected = process(200, current)
    attempted = process(300, failed)
    restored = process(400, current)
    forward_backup = tmp_path / ("exit-successor-" + forward_key)
    forward_header = {"phase": "SUCCESSOR_ADMISSION", "reviewed_main": main,
                      "request_sha256": forward_key, "manifest_sha256": "3" * 64,
                      "prior_pid": 100, "prepare_request_sha256": backfill.digest(forward_prepared),
                      "backup": str(forward_backup)}
    forward = [forward_header, *({"phase": "SUCCESSOR_" + phase, "at": at} for phase in (
        "STOP_INTENT", "BINDING_INTENT", "RELOAD_INTENT", "START_INTENT",
    )), terminal("COMPONENT_RUNTIME_ACCEPTED", selected, True)]
    save(forward_key, forward)

    backup = tmp_path / ("exit-successor-" + rollback_key)
    backup.mkdir()
    prior, unit, manifest, receipt = b"prior", b"candidate", b"manifest", b"receipt"
    reference = {"mode": "COMPONENT_IMMUTABLE_REFERENCE", "db_scope": "NONE"}
    proof = {"prior_identity": selected, "prior_commit": current, "boot_id": "fixture",
             "manager_policy": {"UnitFileState": "enabled"}, "neighbors": {"pid": 500},
             "backup": reference, "binding_sha256": {name: backfill.digest(data) for name, data in {
                 "prior.service": prior, "candidate.service": unit,
                 "manifest.json": manifest, "preparation.json": receipt,
             }.items()}}
    checkpoint = backfill._canonical(proof)
    for name, value in (("checkpoint.json", checkpoint),
                        ("backup.json", backfill._canonical(reference)),
                        ("neighbors.json", backfill._canonical(proof["neighbors"]))):
        (backup / name).write_bytes(value)
    header = {"phase": "SUCCESSOR_ADMISSION", "reviewed_main": next_main,
              "request_sha256": rollback_key, "manifest_sha256": backfill.digest(manifest),
              "prior_pid": 200, "prepare_request_sha256": backfill.digest(rollback_prepared),
              "backup": str(backup), "exit_early_protocol": 1,
              "checkpoint_sha256": backfill.digest(checkpoint)}
    rows = [header, *({"phase": "SUCCESSOR_" + step, "at": at}
                      for step in stage._EXIT_WINDOW_STEPS)]
    rows[1]["snapshot"] = {"process": selected, "binding_sha256": backfill.digest(prior)}
    rows[-1]["process"] = attempted
    snapshot = {"process": attempted, "binding_sha256": backfill.digest(unit)}
    rows.append({"phase": "SUCCESSOR_FORWARD_FAILED", "at": at, "rollback_snapshot": snapshot})
    reverse = [{"phase": "SUCCESSOR_ROLLBACK_" + step, "at": at}
               for step in stage._EXIT_WINDOW_STEPS]
    reverse[0]["snapshot"] = snapshot
    reverse[-1]["process"] = restored
    rows.extend(reverse)
    rows.append(terminal("SUCCESSOR_ROLLBACK_VERIFIED", restored, True))

    def select(events, *, observation_only=False):
        save(rollback_key, events)
        return backfill._exit_successor_history(
            stage, tmp_path, tmp_path, (current, dependency), next_main, git_bytes,
            process_identity=(400, "4000"), observation_only=observation_only,
        )

    def verify(item):
        backfill._verify_exit_early_checkpoint(
            stage, item, tmp_path, prior=prior, unit=unit, manifest=manifest, receipt=receipt,
            rollback_reference=reference,
        )

    accepted = select(rows)
    assert accepted is not None and accepted.behavior_verified
    assert accepted.request_digest == rollback_key and accepted.plan == first_plan
    assert accepted.process == restored
    assert accepted.artifact_selection.process == selected
    verify(accepted)
    pending = [*rows[:-1], terminal("SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING", restored, False)]
    with pytest.raises(backfill.BackfillBlocked, match="PENDING_BEHAVIOR"):
        select(pending)
    observed = select(pending, observation_only=True)
    assert observed is not None and not observed.behavior_verified
    verify(observed)
    with pytest.raises(backfill.BackfillBlocked, match="HISTORY_PROCESS"):
        select([*rows[:-1], terminal("SUCCESSOR_ROLLBACK_VERIFIED", process(401, current), True)])
    changed = [*rows[:-2], {**rows[-2], "process": process(401, current)}, rows[-1]]
    with pytest.raises(RuntimeError, match="EVIDENCE_DRIFT"):
        verify(select(changed))
    accepted = select(rows)
    (backup / "checkpoint.json").write_bytes(b"{}")
    with pytest.raises(backfill.BackfillBlocked, match="CHECKPOINT_HASH"):
        verify(accepted)


def _exit_preinitial_fixture():
    from copy import deepcopy

    provider = {"component": "MARKET_SOURCE", "source_commit": "a" * 40,
                "artifact_digest": "b" * 64, "dependency_digest": "c" * 64}
    owner = {"component": "EXIT", "source_commit": "d" * 40,
             "artifact_digest": "e" * 64, "dependency_digest": "f" * 64}
    inventory = [owner, provider, *({"component": "OTHER_" + str(i)} for i in range(21))]
    physical = backfill.digest(backfill._canonical(inventory))
    plan = {"source_commit": "1" * 40, "baseline_commit": owner["source_commit"],
            "dependency_digest": owner["dependency_digest"],
            "preinitial_market_source_commit": provider["source_commit"],
            "preinitial_market_artifact_digest": provider["artifact_digest"],
            "preinitial_market_dependency_digest": provider["dependency_digest"]}
    groups = {}
    for lane, (group, contract) in backfill._EXIT_PREINITIAL_LANES.items():
        value = groups.setdefault(group, {
            "state": "OBSERVED", "evidence_scope": "CURRENT_INSTALLED", "evidence": [],
        })
        row = {"consumer": "EXIT", "lane": lane, "contract_id": contract,
               "consumer_release": backfill._observed_release(owner),
               "provider_release": backfill._observed_release(provider),
               "activation_authority": False, "trading_effect": "NONE"}
        if group == "market":
            row.update(evidence_kind="R08_R10_EXACT_INPUT_SHADOW",
                       results=[{"data_available": True}])
        else:
            row.update(evidence_kind="REMAINING_ENDPOINT_CONTRACT_SHADOW",
                       endpoint_attestation="VERIFIED_CONTRACT_ONLY",
                       synthetic_replay="PASS_SYNTHETIC", inventory_sha256=physical,
                       consumer_sources={"src/reader.py": backfill.digest(b"exact reader")})
        value["evidence"].append(row)
    body = {"schema_version": 1, "state": "PREINITIAL_EVIDENCE_OBSERVED",
            "reviewed_main": "2" * 40, "physical_inventory": inventory,
            "inventory_sha256": physical, "activation_authority": False,
            "registry_written": False, "runtime_behavior_verified": False,
            "full_shadow_verified": False, "groups": groups}

    def verify(value, *, git_bytes=lambda *args: b"exact reader", changed=None):
        raw = backfill._canonical(value)
        pinned = {**plan, "preinitial_market_observation_sha256": backfill.digest(raw)}
        return backfill._exit_preinitial_observation(
            raw, {**pinned, **(changed or {})}, "3" * 40, git_bytes,
        )

    return deepcopy(body), provider, plan, verify


def test_exit_preinitial_observation_is_exact_and_not_registry_authority():
    body, provider, _, verify = _exit_preinitial_fixture()
    assert verify(body) == provider
    for change in ("activation_authority", "registry_written", "full_shadow_verified"):
        with pytest.raises(backfill.BackfillBlocked, match="RECEIPT_SCOPE"):
            verify({**body, change: True})
    with pytest.raises(backfill.BackfillBlocked, match="RECEIPT_HASH"):
        verify(body, changed={"preinitial_market_observation_sha256": "0" * 64})
    with pytest.raises(backfill.BackfillBlocked, match="RELEASE_DRIFT"):
        verify(body, changed={"preinitial_market_source_commit": "0" * 40})


@pytest.mark.parametrize("fault", ["missing-lane", "foreign-provider", "no-positive", "reader"])
def test_exit_preinitial_observation_rejects_missing_or_changed_contract(fault):
    body, _, _, verify = _exit_preinitial_fixture()
    if fault == "missing-lane":
        body["groups"]["market"]["evidence"].pop()
    elif fault == "foreign-provider":
        body["groups"]["market"]["evidence"][0]["provider_release"]["source_commit"] = "0" * 40
    elif fault == "no-positive":
        body["groups"]["market"]["evidence"][0]["results"] = [{"data_available": False}]
    else:
        body["groups"]["remaining_live"]["evidence"][0]["consumer_sources"]["src/reader.py"] = (
            "0" * 64
        )
    with pytest.raises(backfill.BackfillBlocked, match="EXIT_PREINITIAL_"):
        verify(body)


def test_exit_preinitial_observation_rejects_changed_catalogue():
    body, _, plan, verify = _exit_preinitial_fixture()

    def git_bytes(*args):
        if args[0] == "show" and args[1] == plan["source_commit"] + ":" + backfill._EXIT_CATALOGUE:
            return b"changed catalogue"
        return b"exact reader"

    with pytest.raises(backfill.BackfillBlocked, match="CATALOGUE_DRIFT"):
        verify(body, git_bytes=git_bytes)


def test_exit_reboot_observation_does_not_inherit_historical_acceptance():
    prior = {"pid": 100, "pid_start_ticks": "1000", "n_restarts": 0,
             "loaded_exit_component_commit": "a"*40,
             "expected_dependency_digest": "b"*64, "loaded_release_commit": "c"*40}
    actual = {**prior, "pid": 200, "pid_start_ticks": "2000"}
    assert backfill._exit_invocation_matches(prior, prior, observation_only=False)
    assert not backfill._exit_invocation_matches(actual, prior, observation_only=False)
    assert backfill._exit_invocation_matches(actual, prior, observation_only=True)
    for changed in ({**actual, "n_restarts": 1},
                    {**actual, "loaded_exit_component_commit": "d"*40},
                    {**actual, "expected_dependency_digest": "d"*64},
                    {**actual, "loaded_release_commit": "d"*40}):
        assert not backfill._exit_invocation_matches(changed, prior, observation_only=True)


def test_exit_observation_reconciles_only_protected_terminal_manifest(tmp_path, monkeypatch):
    from types import SimpleNamespace

    accepted_manifest = b"accepted-terminal-manifest"
    reconstructed_manifest = b"historical-reconstruction-manifest"
    backup = tmp_path / "exit-successor-proof"
    backup.mkdir()
    (backup / "manifest.json").write_bytes(accepted_manifest)
    root = tmp_path / ("f" * 40)
    root.mkdir()
    (root / "COMPONENT_MANIFEST.json").write_bytes(accepted_manifest)
    (root / "entry.py").write_bytes(b"unchanged")
    selected = SimpleNamespace(
        manifest_digest=backfill.digest(accepted_manifest), backup=backup,
    )
    files = {
        "COMPONENT_MANIFEST.json": reconstructed_manifest,
        "entry.py": b"unchanged",
    }
    monkeypatch.setattr(
        backfill, "_protected_read", lambda path, *args, **kwargs: path.read_bytes(),
    )
    reconciled = backfill._reconcile_observed_exit_manifest(root, files, selected)
    assert reconciled == {**files, "COMPONENT_MANIFEST.json": accepted_manifest}

    (backup / "manifest.json").write_bytes(b"different-protected-manifest")
    assert backfill._reconcile_observed_exit_manifest(root, files, selected) == files

@pytest.mark.parametrize("case", ["same", "reattested", "other_owner", "manifest", "dependency",
                                  "wrong_pid", "wrong_ticks", "restarts", "unhealthy"])
def test_preinitial_prior_requires_real_same_release_observer_reattestation(monkeypatch, case):
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock

    name = "GATEWAY" if case == "other_owner" else "ENTRY_OBSERVER"
    pid = 42 if case == "same" else 43
    prior = member(name, pid=pid)
    process = replace(prior.processes[0], unit="cripta-universal-entry-observer.service",
                      n_restarts=1 if case == "restarts" else 0)
    prior = replace(prior, processes=(process,))
    candidate_manifest = b"candidate-manifest"
    old_manifest = b"old-manifest"
    prior = replace(prior, artifact_digest=backfill.digest(old_manifest))
    release = replace(prior.release(), source_commit="f"*40,
                      artifact_digest=backfill.digest(candidate_manifest))
    artifact = backfill.PreparedRegistryArtifact(release, prior.artifact_digest, (42,), "d"*64)
    plan = {"component": name, "observer_successor_mode": "RUNNING",
            "baseline_commit": prior.source_commit, "prior_manifest_sha256": prior.artifact_digest,
            "dependency_digest": prior.dependency_digest}
    stage = SimpleNamespace(
        _successor_request=lambda _: plan,
        _verify_binding_dependency=Mock(return_value=Path("dep")),
        _load_observer_dependency=Mock(),
    )
    fresh = {"commit": prior.source_commit, "pid": pid, "ticks": process.start_ticks,
             "restarts": str(process.n_restarts)}
    observer = SimpleNamespace(
        _UNIT=process.unit, _running_successor_inputs=Mock(return_value={
            "root": Path("candidate"), "files": {"COMPONENT_MANIFEST.json": candidate_manifest},
            "previous_manifest": old_manifest,
        }),
        _verify_recovery_artifact=Mock(),
        revalidate_running_predecessor=Mock(return_value=fresh),
    )
    monkeypatch.setattr(backfill, "_verified_adapter", lambda *_a: observer)
    if case == "manifest":
        prior = replace(prior, artifact_digest="0"*64)
    elif case == "dependency":
        prior = replace(prior, dependency_digest="0"*64)
    elif case == "wrong_pid":
        fresh["pid"] = 44
    elif case == "wrong_ticks":
        fresh["ticks"] = "999"
    elif case == "unhealthy":
        observer.revalidate_running_predecessor.side_effect = RuntimeError("READY_PENDING")
    def check():
        return backfill.verify_preinitial_prepared_prior(
            stage, artifact, (prior,), selection={"component": name, "prepare_commit": "a"*40},
            prepared=b"exact", reviewed_main="b"*40, git_bytes=lambda *_a: b"",
            state_root=Path("state"), backup_root=Path("backup"),
        )
    if case == "same":
        assert check() is None
        observer.revalidate_running_predecessor.assert_not_called()
    elif case == "reattested":
        assert check() == {"kind": "SAME_RELEASE_REATTESTED", "prepared_pid": 42,
                           "observed_pid": 43, "start_ticks": "1000", "n_restarts": 0}
        observer.revalidate_running_predecessor.assert_called_once()
        with pytest.raises(backfill.BackfillBlocked, match="PREPARED_REGISTRY_PRIOR_PROCESS"):
            backfill.verify_prepared_registry_prior(artifact, (prior,))
    else:
        with pytest.raises(RuntimeError):
            check()


def test_historical_exit_successor_separates_baseline_and_journal_source(tmp_path):
    from types import SimpleNamespace

    baseline, historical_baseline, dependency, main = "b" * 40, "a" * 40, "d" * 64, "f" * 40
    prepared = backfill._canonical({
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
    })
    raw = backfill._canonical({"schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR"})
    key = backfill.digest(raw)
    plan = {
        "component": "EXIT", "baseline_commit": historical_baseline, "source_commit": baseline,
        "dependency_digest": dependency,
    }
    process = {
        "pid": 11, "n_restarts": 0, "pid_start_ticks": "123",
        "loaded_exit_component_commit": baseline,
        "expected_dependency_digest": dependency,
    }
    evidence = {
        "runtime_behavior_verified": True, "financial_readiness": "NOT_CHECKED_HERE",
        "real_position_exit": "NOT_EXERCISED", "samples": 3, "seconds": 31,
        "process": process, "pid": 11,
    }
    at = "2026-12-15T00:00:00+00:00"
    rows = [{
        "phase": "SUCCESSOR_ADMISSION", "reviewed_main": main,
        "manifest_sha256": "e" * 64, "prior_pid": 10, "request_sha256": key,
        "prepare_request_sha256": backfill.digest(prepared),
        "backup": str(tmp_path / ("exit-successor-" + key)),
    }]
    rows += [{"phase": phase, "at": at} for phase in (
        "SUCCESSOR_STOP_INTENT", "SUCCESSOR_BINDING_INTENT",
        "SUCCESSOR_RELOAD_INTENT", "SUCCESSOR_START_INTENT",
    )]
    rows.append({
        "phase": "COMPONENT_RUNTIME_ACCEPTED", "at": at,
        "source_commit": baseline, "dependency_digest": dependency,
        "neighbors_unchanged": True, "trading_effect": "NONE", "evidence": evidence,
    })
    stage = SimpleNamespace(
        _selected_successor_preparation=lambda *_args, **_kwargs: ({}, prepared),
        _successor_request=lambda _prepared, **_kwargs: plan,
    )
    body = b"".join(backfill._canonical(row) + b"\n" for row in rows)

    def git_bytes(*args):
        if args[0] == "merge-base":
            return b""
        assert args[0] == "show"
        return raw if args[1].startswith(main + ":") else prepared

    selected = backfill.exit_successor_selection(
        stage, key, body, expected=(baseline, dependency), reviewed_main=main,
        git_bytes=git_bytes, backup_root=tmp_path, historical_successor=True,
    )
    assert selected.plan == plan
    selected_current = backfill.exit_successor_selection(
        stage, key, body, expected=(baseline, dependency), reviewed_main=main,
        git_bytes=git_bytes, backup_root=tmp_path,
    )
    assert selected_current.plan == plan


def test_historical_exit_successor_accepts_one_exact_skipped_journal_bridge(
    tmp_path, monkeypatch,
):
    from types import SimpleNamespace

    key, bridge_key = "1" * 64, "2" * 64
    expected = ("e" * 40, "d" * 64)
    plan = {
        "component": "EXIT", "source_commit": "b" * 40,
        "baseline_commit": "a" * 40, "dependency_digest": expected[1],
    }
    bridge_plan = {
        "component": "EXIT", "source_commit": expected[0],
        "baseline_commit": plan["source_commit"],
        "dependency_digest": expected[1],
        "prior_successor_request_sha256": key,
    }
    rows = [
        {"phase": "SUCCESSOR_ADMISSION", "request_sha256": bridge_key,
         "reviewed_main": "f" * 40},
        {"phase": "COMPONENT_RUNTIME_ACCEPTED", "source_commit": expected[0],
         "dependency_digest": expected[1], "neighbors_unchanged": True,
         "trading_effect": "NONE"},
    ]
    (tmp_path / ("exit-successor-" + bridge_key + ".jsonl")).write_bytes(
        b"".join(backfill._canonical(row) + b"\n" for row in rows)
    )
    monkeypatch.setattr(
        backfill, "_protected_read", lambda path, *args, **kwargs: path.read_bytes(),
    )
    monkeypatch.setattr(backfill, "_reviewed_request_bytes", lambda *args: b"bridge")
    stage = SimpleNamespace(
        _selected_successor_preparation=lambda *_args, **_kwargs: ({}, b"prepared"),
        _successor_request=lambda _prepared, **_kwargs: bridge_plan,
    )
    bridge = backfill._historical_predecessor_bridge(
        stage, key, plan, expected, "f" * 40, lambda *_args: b"", tmp_path,
    )
    assert bridge == {
        "request_sha256": bridge_key,
        "reviewed_main": "f" * 40,
        "plan": bridge_plan,
    }
    assert backfill._historical_predecessor_link(
        stage, key, plan, expected, "f" * 40, lambda *_args: b"", tmp_path,
    )
    (tmp_path / ("exit-successor-" + bridge_key + ".jsonl")).write_bytes(
        b"".join(backfill._canonical({**row, "trading_effect": "UNKNOWN"}) + b"\n"
                for row in rows)
    )
    assert not backfill._historical_predecessor_link(
        stage, key, plan, expected, "f" * 40, lambda *_args: b"", tmp_path,
    )


def test_historical_exit_successor_accepts_bridge_to_physical_predecessor(
    tmp_path, monkeypatch,
):
    from types import SimpleNamespace

    key, bridge_key = "1" * 64, "2" * 64
    expected = ("e" * 40, "d" * 64)
    plan = {
        "component": "EXIT", "source_commit": "f" * 40,
        "baseline_commit": expected[0], "dependency_digest": expected[1],
    }
    requested_plan = {
        "component": "EXIT", "source_commit": "c" * 40,
        "baseline_commit": "b" * 40, "dependency_digest": expected[1],
    }
    bridge_plan = {
        "component": "EXIT", "source_commit": expected[0],
        "baseline_commit": requested_plan["source_commit"],
        "dependency_digest": expected[1],
        "prior_successor_request_sha256": key,
    }
    requested_rows = [{"phase": "SUCCESSOR_ADMISSION", "request_sha256": key,
                       "reviewed_main": "a" * 40}]
    bridge_rows = [
        {"phase": "SUCCESSOR_ADMISSION", "request_sha256": bridge_key,
         "reviewed_main": "f" * 40},
        {"phase": "COMPONENT_RUNTIME_ACCEPTED", "source_commit": expected[0],
         "dependency_digest": expected[1], "neighbors_unchanged": True,
         "trading_effect": "NONE"},
    ]
    (tmp_path / ("exit-successor-" + key + ".jsonl")).write_bytes(
        b"".join(backfill._canonical(row) + b"\n" for row in requested_rows)
    )
    (tmp_path / ("exit-successor-" + bridge_key + ".jsonl")).write_bytes(
        b"".join(backfill._canonical(row) + b"\n" for row in bridge_rows)
    )
    monkeypatch.setattr(
        backfill, "_protected_read", lambda path, *args, **kwargs: path.read_bytes(),
    )
    monkeypatch.setattr(
        backfill, "_reviewed_request_bytes", lambda *args: b"requested",
    )
    stage = SimpleNamespace(
        _selected_successor_preparation=lambda raw, **_kwargs: ({}, b"prepared"),
    )
    # The candidate bridge must be evaluated against the request named by key.
    calls = iter((requested_plan, bridge_plan))
    stage._successor_request = lambda _prepared, **_kwargs: next(calls)
    bridge = backfill._historical_predecessor_bridge(
        stage, key, plan, expected, "f" * 40, lambda *_args: b"", tmp_path,
    )
    assert bridge == {
        "request_sha256": bridge_key,
        "reviewed_main": "f" * 40,
        "plan": bridge_plan,
    }


def test_transitional_publication_does_not_relabel_observation_receipts(tmp_path):
    import os
    from dataclasses import replace

    from component_registry_receipts import ReceiptDirectory, parse

    from bybit_workbench.component_compatibility_registry import (
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
        ResolutionState,
        resolve_receipt_input,
    )

    consumer = member("ENTRY_MAIN", 101)
    provider = replace(member("ENTRY_OBSERVER", 102),
                       selection_kind="OBSERVER_INVOCATION_OBSERVED",
                       selection_journal_sha256="f" * 64)
    cv, pv = consumer.release(), provider.release()
    version = ContractVersion.parse("1.0.0")
    requirement = RequiredContract(cv.component_id, cv.release_id, "input",
                                   pv.component_id, "facts",
                                   ContractRange(version, ContractVersion.parse("2.0.0")),
                                   "e" * 64)
    provision = ProvidedContract(pv.component_id, pv.release_id, "facts", version, "e" * 64)
    lane = (consumer.component, "input")
    inventory = (consumer, provider)
    graph = dict(generation_id="initial-transitional", inventory=inventory,
                 provided=(provision,), required=(requirement,))
    observed = backfill._initial_graph_plan(**graph)
    published = backfill.build_initial_plan(
        **graph, reviewed_lanes=frozenset({lane}), legacy={lane: "COMPATIBLE"},
        allow_transitional=True,
    )
    assert observed.index != published.index
    assert observed.releases == published.releases
    observed_input = resolve_receipt_input(
        receipt=parse(dict(observed.receipts)[consumer.component]),
        consumer=cv, requirement=requirement,
    )
    assert observed_input.state == ResolutionState.COMPATIBLE
    blocked = resolve_receipt_input(receipt=parse(dict(published.receipts)[consumer.component]),
                                    consumer=cv, requirement=requirement)
    assert blocked.state == ResolutionState.BLOCKED_INPUT_CONTRACT
    assert blocked.reason == "PROVIDER_TRANSITIONAL_ADMISSION"
    store = ReceiptDirectory(tmp_path, owner_uid=os.geteuid())
    key = store.record_initial_shadow(
        published.index, observation_index=observed.index,
        inventory_sha256=backfill.inventory_digest(inventory),
        physical_inventory=backfill.inventory_snapshot(inventory),
        legacy=((consumer.component, "input", "COMPATIBLE"),), r06_equality=(),
    )
    audit = parse((tmp_path / ("initial-shadow-" + key + ".json")).read_bytes())
    assert audit["index_digest"] == backfill.digest(published.index)
    assert audit["observation_index"] == parse(observed.index)
    assert audit["observation_index_digest"] == backfill.digest(observed.index)
    assert audit["activation_authority"] is False
    assert store.pending() is None and store.active() is None


@pytest.mark.parametrize("fault", [
    "none", "pid", "ticks", "restarts", "invocation", "boot", "journal",
])
def test_current_lineage_is_bound_to_the_exact_invocation(monkeypatch, fault):
    from dataclasses import replace

    import component_release_host as host

    physical = replace(member("ENTRY_OBSERVER"), selection_kind="OBSERVER_INVOCATION_OBSERVED",
                       selection_journal_sha256="f"*64)
    process = physical.processes[0]
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    proof = {
        "component": physical.component,
        "selection_journal_sha256": physical.selection_journal_sha256,
        "boot_id": boot,
        "process": {"unit": process.unit, "pid": process.pid,
                    "start_ticks": process.start_ticks, "n_restarts": process.n_restarts,
                    "invocation_id": "a"*32},
    }
    if fault == "pid":
        proof["process"]["pid"] += 1
    elif fault == "ticks":
        proof["process"]["start_ticks"] = "1001"
    elif fault == "restarts":
        proof["process"]["n_restarts"] += 1
    elif fault == "invocation":
        proof["process"]["invocation_id"] = "b"*32
    elif fault == "boot":
        proof["boot_id"] = "different-boot"
    elif fault == "journal":
        proof["selection_journal_sha256"] = "e"*64
    monkeypatch.setattr(host, "_ctl", lambda *args: "a"*32)
    if fault == "none":
        backfill.verify_lineage_invocation(physical, proof)
    else:
        with pytest.raises(backfill.BackfillBlocked, match="SELECTED_LINEAGE"):
            backfill.verify_lineage_invocation(physical, proof)


def test_current_lineage_observation_revalidates_after_reboot(monkeypatch):
    from dataclasses import replace

    import component_release_host as host

    physical = replace(member("ENTRY_OBSERVER"), selection_kind="OBSERVER_INVOCATION_OBSERVED",
                       selection_journal_sha256="f"*64)
    process = physical.processes[0]
    proof = {
        "component": physical.component,
        "selection_journal_sha256": physical.selection_journal_sha256,
        "boot_id": "previous-boot",
        "process": {"unit": process.unit, "pid": process.pid + 1,
                    "start_ticks": "previous-ticks", "n_restarts": 4,
                    "invocation_id": "a"*32},
    }
    monkeypatch.setattr(host, "_ctl", lambda *args: "b"*32)
    backfill.verify_lineage_invocation(physical, proof, observation_only=True)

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
        ActiveSelection, ContractRange, ContractVersion, ProvidedContract, RequiredContract,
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
    assert backfill.compare_shadow(plan, {key: "BLOCKED_INPUT_CONTRACT"}, frozenset({key})) == (key,)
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
        ContractRange, ContractVersion, ProvidedContract, RequiredContract,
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

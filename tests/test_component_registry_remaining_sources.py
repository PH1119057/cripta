"""Source provenance cannot be mistaken for executable endpoint attestation."""
from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
import component_registry_remaining_sources as sources  # noqa: E402


def test_complete_six_lane_source_scope():
    assert len(sources.remaining_lanes()) == 6
    pairs = sources.source_pairs()
    assert len(pairs) == 39
    data = {key: ":".join(key).encode() for key in pairs}
    assert set(sources.verify_source_bytes(data, data)) == pairs
    for key in pairs:
        drift = dict(data)
        drift[key] += b"bad"
        with pytest.raises(sources.RemainingSourceBlocked, match="REMAINING_SOURCE_BYTES"):
            sources.verify_source_bytes(drift, data)
    with pytest.raises(sources.RemainingSourceBlocked, match="REMAINING_SOURCE_SCOPE"):
        sources.verify_source_bytes({}, data)
    for lane in sources.remaining_lanes():
        with pytest.raises(sources.RemainingSourceBlocked, match="ATTESTATION_MISSING"):
            sources.require_endpoint_attestation(frozenset({lane}))
    sources.require_endpoint_attestation(frozenset({("EXIT", "private-proof")}))


def test_six_declarations_do_not_prove_the_endpoints():
    from component_registry_backfill import PhysicalMember, ProcessIdentity, build_initial_plan
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection
    from bybit_workbench.p90_component_contracts import declared_provisions, declared_requirements

    names = ("ENTRY_MAIN", "ENTRY_SUB", "PRIVATE_RUNTIME", "EXIT", "MARKET_SOURCE")
    now = datetime(2026, 12, 10, tzinfo=UTC)
    members = tuple(
        PhysicalMember(
            component=name, source_commit="a" * 40, artifact_digest="b" * 64,
            dependency_digest="c" * 64, accepted_at=now, request_digest="d" * 64,
            processes=(ProcessIdentity(unit=name + ".service", pid=i + 100, start_ticks="1000"),),
        )
        for i, name in enumerate(names)
    )
    releases = tuple(member.release() for member in members)
    lanes = sources.remaining_lanes()
    provided = tuple(p for r in releases for p in declared_provisions(r))
    required = tuple(
        q for r in releases for q in declared_requirements(r)
        if (r.component_id, q.requirement_id) in lanes
    )
    generation = "six-lane-fixture"
    plan = build_plan(
        generation_id=generation, previous_generation=None,
        selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases),
        provided=provided, required=required,
        installed_at={member.component: now for member in members},
    )
    data = {key: ":".join(key).encode() for key in sources.source_pairs()}
    rows = sources.source_diagnostics(plan, members, data, data)
    assert {(row["consumer"], row["lane"]) for row in rows} == lanes
    assert all(row["endpoint_attestation"] == "NOT_VERIFIED"
               and row["activation_authority"] is False for row in rows)
    legacy = dict.fromkeys(lanes, "COMPATIBLE")
    with pytest.raises(sources.RemainingSourceBlocked, match="ATTESTATION_MISSING"):
        build_initial_plan(
            generation_id=generation, inventory=members, provided=provided,
            required=required, reviewed_lanes=lanes, legacy=legacy,
        )

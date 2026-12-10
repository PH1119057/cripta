"""Independent endpoint admission: full scope and immutable evidence binding."""
from __future__ import annotations

import copy
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
import component_registry_remaining_live as live  # noqa: E402
import component_registry_remaining_sources as sources  # noqa: E402


@pytest.fixture
def evidence_fixture(monkeypatch):
    from component_registry_backfill import PhysicalMember, ProcessIdentity
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection
    from bybit_workbench.p90_component_contracts import declared_provisions, declared_requirements

    now = datetime(2026, 12, 10, tzinfo=UTC)
    names = ("ENTRY_MAIN", "ENTRY_SUB", "PRIVATE_RUNTIME", "EXIT", "MARKET_SOURCE")
    inventory = tuple(
        PhysicalMember(
            component=name, source_commit="a" * 40, artifact_digest="b" * 64,
            dependency_digest="c" * 64, accepted_at=now, request_digest="d" * 64,
            processes=(ProcessIdentity(unit=name + ".service", pid=i + 10, start_ticks="100"),),
        )
        for i, name in enumerate(names)
    )
    releases = tuple(member.release() for member in inventory)
    lanes = sources.remaining_lanes()
    provided = tuple(p for r in releases for p in declared_provisions(r))
    required = tuple(q for r in releases for q in declared_requirements(r)
                     if (r.component_id, q.requirement_id) in lanes)
    generation = "six-live"
    plan = build_plan(
        generation_id=generation, previous_generation=None,
        selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases),
        provided=provided, required=required,
        installed_at={member.component: now for member in inventory},
    )
    data = {key: ":".join(key).encode() for key in sources.source_pairs()}
    rows = sources.source_diagnostics(plan, inventory, data, data)
    replay = tuple({
        **row, "synthetic_replay": "PASS_SYNTHETIC",
        "synthetic_replay_kind": "EXACT_INSTALLED_SOURCE_NO_IO",
        "signed_exchange_proof": "NOT_CHECKED_HERE",
    } for row in rows)
    listener = {"inode": "123", "uid": 107}
    monkeypatch.setattr(live, "collect_postfill_listener", lambda _: listener)
    snapshot = {
        "db_identity": ["cripta", "cripta", "cripta", "on", "repeatable read", "160016", None],
        "schema": {
            "relations": dict.fromkeys(live._TABLES, "a" * 64),
            "unique_keys": {
                "runtime.trade_commands": [["command_id"]],
                "strategy_entry.execution_dispatches": [["command_id"], ["execution_request_id"]],
            },
        },
        "accounts": {
            name: {"entry_samples": 1, "exit_samples": 0, "open_or_reconcile": 0,
                   "position_reader_matches": 0}
            for name in ("MAIN", "SUB")
        },
        "native": {
            "publication_id": 1, "source_session_id": "b" * 32,
            "source_commit": "a" * 40, "observed_at": now.isoformat(),
            "as_of_second": now.isoformat(), "symbols": list(live._SYMBOLS),
            "same_reader_result": True, "pin_sha256": "c" * 64,
        },
    }
    evidence = live.bind_endpoint_evidence(plan, inventory, replay, snapshot, listener)
    return plan, inventory, lanes, dict.fromkeys(lanes, "COMPATIBLE"), evidence, replay, snapshot


def test_complete_endpoint_proof_admitted_without_claiming_live_execution(evidence_fixture):
    plan, inventory, lanes, legacy, evidence, _, _ = evidence_fixture
    sources.require_endpoint_attestation(
        lanes, plan=plan, inventory=inventory, legacy=legacy, evidence=evidence,
    )
    assert all(row["runtime_behavior"] == "NOT_EXERCISED"
               and row["signed_exchange_proof"] == "NOT_CHECKED_HERE"
               and row["activation_authority"] is False for row in evidence)


@pytest.mark.parametrize("field,bad", [
    ("inventory_sha256", "a" * 64), ("generation_id", "foreign"),
    ("receipt_sha256", "a" * 64), ("contract_id", "foreign"),
    ("synthetic_replay", "BLOCKED_POSITION_PLAN_REPLAY"),
    ("activation_authority", True), ("runtime_behavior", "PASS"),
    ("signed_exchange_proof", "PASS"), ("legacy_state", "BLOCKED_INPUT_CONTRACT"),
    ("provider_sources", {}), ("postfill_listener", {}),
])
def test_endpoint_evidence_rejects_drift(evidence_fixture, field, bad):
    plan, inventory, lanes, legacy, evidence, _, _ = evidence_fixture
    rows = ({**evidence[0], field: bad}, *evidence[1:])
    with pytest.raises(sources.RemainingSourceBlocked, match="REMAINING_LIVE_"):
        sources.require_endpoint_attestation(
            lanes, plan=plan, inventory=inventory, legacy=legacy, evidence=rows,
        )


def test_no_evidence_and_duplicate_cannot_admit(evidence_fixture):
    plan, inventory, lanes, legacy, evidence, replay, snapshot = evidence_fixture
    for rows in ((), evidence[:-1], (evidence[0], *evidence[:-1])):
        with pytest.raises(sources.RemainingSourceBlocked):
            sources.require_endpoint_attestation(
                lanes, plan=plan, inventory=inventory, legacy=legacy, evidence=rows,
            )
    broken = ({**replay[0], "synthetic_replay": "BLOCKED_POSITION_PLAN_REPLAY"}, *replay[1:])
    with pytest.raises(sources.RemainingSourceBlocked, match="REPLAY_BLOCKED"):
        live.bind_endpoint_evidence(plan, inventory, broken, snapshot, {"inode": "123", "uid": 107})


def test_open_position_is_not_itself_an_admission_blocker(evidence_fixture):
    _, _, _, _, _, _, snapshot = evidence_fixture
    proof = copy.deepcopy(snapshot)
    proof["accounts"]["MAIN"]["open_or_reconcile"] = 1
    with pytest.raises(sources.RemainingSourceBlocked, match="LIVE_POSITION_PROOF_REQUIRED"):
        live._validate_snapshot(proof, "a" * 40)
    proof["accounts"]["MAIN"]["position_reader_matches"] = 1
    live._validate_snapshot(proof, "a" * 40)
    proof["native"]["same_reader_result"] = False
    with pytest.raises(sources.RemainingSourceBlocked, match="NATIVE_EVIDENCE"):
        live._validate_snapshot(proof, "a" * 40)


def test_fixed_libpq_discovery_never_calls_external_search(monkeypatch):
    import ctypes.util
    import importlib
    from types import SimpleNamespace

    libraries = {"c": "/sealed/libc.so.6", "pq": "/sealed/libpq.so.5"}
    original = ctypes.util.find_library

    def fake_import(name):
        assert name == "psycopg"
        assert ctypes.util.find_library("c") == libraries["c"]
        assert ctypes.util.find_library("pq") == libraries["pq"]
        assert ctypes.util.find_library("other") is None
        return SimpleNamespace()

    monkeypatch.delitem(sys.modules, "psycopg", raising=False)
    monkeypatch.setattr(importlib, "import_module", fake_import)
    live._fixed_library_import(libraries)
    assert ctypes.util.find_library is original

    def fail_import(name):
        assert name == "psycopg"
        raise ImportError("fixture")

    monkeypatch.setattr(importlib, "import_module", fail_import)
    with pytest.raises(ImportError, match="fixture"):
        live._fixed_library_import(libraries)
    assert ctypes.util.find_library is original
    with pytest.raises(sources.RemainingSourceBlocked, match="LIBPQ_IMPORT_SCOPE"):
        live._fixed_library_import({"pq": libraries["pq"]})


def test_sealed_import_rejects_foreign_interpreter_and_digest():
    with pytest.raises(sources.RemainingSourceBlocked, match="DEPENDENCY_DIGEST"):
        live.import_sealed_psycopg("../foreign")
    if sys.platform == "linux":
        with pytest.raises(sources.RemainingSourceBlocked, match="DEPENDENCY_LOADER"):
            live.import_sealed_psycopg("a" * 64)

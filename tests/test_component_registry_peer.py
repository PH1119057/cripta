"""Fixed registry protocol, no OS/production DB invocation."""
from __future__ import annotations

import copy
import importlib
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from bybit_workbench.component_compatibility_registry import ActiveSelection, ComponentRelease

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
peer = importlib.import_module("component_registry_peer")
receipts = importlib.import_module("component_registry_receipts")
writer = importlib.import_module("component_registry_writer")

RegistryPeer = peer.RegistryPeer
decode_plan = peer.decode_plan
serve_request = peer.serve_request
verified_peer_program = peer.verified_peer_program
wire_plan = peer.wire_plan
canonical = receipts.canonical
RegistryObservation = writer.RegistryObservation
RegistryWriteBlocked = writer.RegistryWriteBlocked
build_plan = writer.build_plan


def plan():
    release = ComponentRelease("consumer", "v1", "a"*40, "b"*64, "c"*64)
    return build_plan(
        generation_id="g1", previous_generation=None,
        selected=(ActiveSelection("g1", release, "g1", release),),
        provided=(), required=(),
        installed_at={"consumer": datetime(2026, 12, 5, tzinfo=UTC)},
    )


class Backend:
    def __init__(self):
        self.calls = []

    def observe(self, generation_id):
        self.calls.append(("observe", generation_id))
        return RegistryObservation(None, None, ())

    def active_plan(self, expected):
        self.calls.append(("active_plan", expected))
        return plan()

    def prepare(self, candidate, previous):
        self.calls.append(("prepare", candidate, previous))
        return "PREPARED"

    def verify_candidate(self, candidate, previous):
        self.calls.append(("verify", candidate, previous))

    def activate(self, candidate, previous):
        self.calls.append(("activate", candidate, previous))


def test_peer_round_trip_uses_only_fixed_typed_operations():
    backend = Backend()
    client = RegistryPeer(lambda raw: serve_request(raw, backend))
    candidate = plan()
    assert decode_plan(wire_plan(candidate)) == candidate
    assert client.observe("g1") == RegistryObservation(None, None, ())
    assert client.active_plan(candidate.index) == candidate
    assert client.prepare(candidate, None) == "PREPARED"
    client.verify_candidate(candidate, None)
    client.activate(candidate, None)
    assert backend.calls == [
        ("observe", "g1"), ("active_plan", candidate.index), ("prepare", candidate, None),
        ("verify", candidate, None), ("activate", candidate, None),
    ]


@pytest.mark.parametrize("fault", ["sql", "extra", "index", "version", "artifact", "generation"])
def test_peer_rejects_untrusted_or_inconsistent_requests_before_db(fault):
    backend = Backend()
    candidate = plan()
    request = {"schema": 1, "op": "PREPARE", "plan": copy.deepcopy(wire_plan(candidate)),
               "previous_index": None}
    if fault == "sql":
        request["op"] = "SQL"
    elif fault == "extra":
        request["dsn"] = "foreign"
    elif fault == "index":
        request["plan"]["index"]["members"]["consumer"]["receipt_digest"] = "f"*64
    elif fault == "version":
        request["schema"] = True
    elif fault == "artifact":
        request["plan"]["releases"][0][3] = "bad"
    else:
        request["plan"]["generation_id"] = "foreign"
    with pytest.raises(RegistryWriteBlocked):
        serve_request(canonical(request), backend)
    assert backend.calls == []


def test_peer_rejects_wrong_response_identity():
    client = RegistryPeer(lambda raw: canonical({
        "schema": 1, "status": "PASS", "op": "OBSERVE", "result": "COMMITTED",
    }))
    with pytest.raises(RegistryWriteBlocked, match="RESPONSE_IDENTITY"):
        client.activate(plan(), None)


def test_verified_child_program_has_exact_module_closure():
    root = Path(__file__).resolve().parents[1]
    paths = (
        ("bybit_workbench.component_compatibility_registry",
         "src/bybit_workbench/component_compatibility_registry.py"),
        ("component_registry_receipts", "operations/infrastructure/component_registry_receipts.py"),
        ("component_registry_writer", "operations/infrastructure/component_registry_writer.py"),
        ("component_registry_peer", "operations/infrastructure/component_registry_peer.py"),
    )
    sources = tuple((name, (root / path).read_bytes()) for name, path in paths)
    program = verified_peer_program(sources)
    assert "serve_local_peer" in program
    compile(program, "<verified-peer-test>", "exec")
    with pytest.raises(RegistryWriteBlocked, match="MODULE_SCOPE"):
        verified_peer_program(sources[:-1])
    if sys.platform != "linux":
        return
    import pwd

    try:
        postgres_uid = pwd.getpwnam("postgres").pw_uid
    except KeyError:
        postgres_uid = -1
    if os.geteuid() == postgres_uid:
        pytest.skip("never invoke production peer from postgres actor in unit test")
    # Exercise the exact verified module-loading program. The actor guard
    # must reject BEFORE connecting to any PostgreSQL instance.
    child = subprocess.run(
        [sys.executable, "-I", "-B", "-c", program], input=b"",
        capture_output=True, cwd="/", timeout=15, check=False,
    )
    assert child.returncode == 0, child.stderr.decode()
    reply = receipts.parse(child.stdout)
    assert reply["status"] == "BLOCKED"
    assert reply["code"] in (
        "COMPONENT_REGISTRY_PEER_OS_ACTOR", "DB_OR_TRANSPORT_OUTCOME_UNVERIFIED",
    )


def test_active_plan_rejects_extra_fields_and_foreign_reply():
    backend = Backend()
    candidate = plan()
    with pytest.raises(RegistryWriteBlocked, match="REQUEST_SCOPE"):
        serve_request(canonical({"schema": 1, "op": "ACTIVE_PLAN",
                                 "expected_index": receipts.parse(candidate.index),
                                 "sql": "foreign"}), backend)
    assert backend.calls == []
    foreign = receipts.parse(candidate.index)
    foreign["generation_id"] = "foreign"
    with pytest.raises(RegistryWriteBlocked, match="ACTIVE_PLAN_DRIFT"):
        RegistryPeer(lambda raw: serve_request(raw, backend)).active_plan(canonical(foreign))


def transitional_plan():
    from bybit_workbench.component_compatibility_registry import (
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
    )

    consumer = ComponentRelease("consumer", "v1", "a"*40, "b"*64, "c"*64)
    provider = ComponentRelease("provider", "v1", "d"*40, "e"*64, "f"*64)
    v = ContractVersion.parse("1.0.0")
    admission = {
        "status": "TRANSITIONAL_ACCEPTED",
        "lineage": "TRANSITIONAL_UNVERIFIED",
        "reason": "HISTORICAL_PROCESS_LINEAGE_UNAVAILABLE",
        "checked": ["current_artifact_digest"],
        "skipped": ["historical_pid_start_time"],
        "allowed_lanes": [],
        "closure_event": "NEXT_COMPONENT_RELEASE_OR_FULL_ACCEPTANCE",
    }
    return build_plan(
        generation_id="g1", previous_generation=None,
        selected=tuple(ActiveSelection("g1", r, "g1", r) for r in (consumer, provider)),
        provided=(ProvidedContract("provider", "v1", "facts", v, "1"*64),),
        required=(RequiredContract("consumer", "v1", "input", "provider", "facts",
                                   ContractRange(v, ContractVersion.parse("2.0.0")), "1"*64),),
        installed_at={r.component_id: datetime(2026, 12, 5, tzinfo=UTC)
                      for r in (consumer, provider)},
        admission={"provider": admission},
    )


def test_transitional_plan_full_peer_roundtrip():
    candidate = transitional_plan()
    backend = Backend()
    backend.active_plan = lambda expected: candidate
    client = RegistryPeer(lambda raw: serve_request(raw, backend))
    assert decode_plan(receipts.parse(canonical(wire_plan(candidate)))) == candidate
    assert client.prepare(candidate, None) == "PREPARED"
    client.verify_candidate(candidate, None)
    client.activate(candidate, None)
    assert client.active_plan(candidate.index) == candidate
    assert backend.calls == [
        ("prepare", candidate, None), ("verify", candidate, None),
        ("activate", candidate, None),
    ]


@pytest.mark.parametrize("fault", ["drop", "scope", "lane", "reason", "type", "extra"])
def test_transitional_peer_rejects_admission_drift_before_db(fault):
    backend = Backend()
    value = copy.deepcopy(wire_plan(transitional_plan()))
    if fault == "drop":
        del value["admission"]
    elif fault == "scope":
        value["admission"]["foreign"] = value["admission"].pop("provider")
    elif fault == "lane":
        value["admission"]["provider"]["allowed_lanes"] = ["input"]
    elif fault == "reason":
        value["admission"]["provider"]["reason"] = "invented"
    elif fault == "type":
        value["admission"]["provider"] = []
    else:
        value["admission"]["provider"]["unreviewed"] = True
    with pytest.raises(RegistryWriteBlocked):
        serve_request(canonical({
            "schema": 1, "op": "PREPARE", "plan": value, "previous_index": None,
        }), backend)
    assert backend.calls == []


def test_successor_retains_unaffected_transitional_admission():
    from dataclasses import replace

    from bybit_workbench.component_compatibility_registry import (
        ResolutionState,
        resolve_receipt_input,
    )

    prior = transitional_plan()
    _, requirements = writer.contracts_from_rows(prior.contracts)
    old = requirements[0]
    candidate = ComponentRelease("consumer", "v2", "1"*40, "2"*64, "3"*64)
    required = replace(old, release_id=candidate.release_id)
    successor = writer.build_successor_plan(
        prior=prior, generation_id="g2", candidate=candidate,
        provided=(), required=(required,), installed_at=datetime(2026, 12, 6, tzinfo=UTC),
    )
    assert writer.plan_admission(successor) == writer.plan_admission(prior)
    body = receipts.parse(dict(successor.receipts)["consumer"])
    decision = resolve_receipt_input(receipt=body, consumer=candidate, requirement=required)
    assert decision.state == ResolutionState.BLOCKED_INPUT_CONTRACT
    assert decision.reason == "PROVIDER_TRANSITIONAL_ADMISSION"


def test_lineage_acceptance_retains_physical_release_and_peer_roundtrip():
    from bybit_workbench.component_compatibility_registry import (
        ResolutionState,
        resolve_receipt_input,
    )

    prior = transitional_plan()
    candidate = writer.build_lineage_acceptance_plan(
        prior=prior, generation_id="g2", proof_sha256={"provider": "1"*64},
    )
    assert candidate.previous_generation == prior.generation_id
    assert candidate.releases == prior.releases
    assert candidate.contracts == prior.contracts
    assert candidate.resolutions == prior.resolutions
    assert [row[:3] for row in candidate.members] == [row[:3] for row in prior.members]
    assert not writer.plan_admission(candidate)
    assert writer.plan_lineage(candidate) == {"provider": "1"*64}
    assert decode_plan(receipts.parse(canonical(wire_plan(candidate)))) == candidate
    assert writer.plan_admission(prior)
    body = receipts.parse(dict(candidate.receipts)["consumer"])
    assert "provider_admission" not in body["resolutions"][0]
    assert resolve_receipt_input(
        receipt=body, consumer=ComponentRelease(*prior.releases[0][:5]),
        requirement=writer.contracts_from_rows(prior.contracts)[1][0],
    ).state == ResolutionState.COMPATIBLE


@pytest.mark.parametrize("proofs", [{}, {"foreign": "1"*64}, {"consumer": "1"*64},
                                    {"provider": "1"*63}, {"provider": True}])
def test_lineage_acceptance_rejects_wrong_scope_or_digest(proofs):
    with pytest.raises(RegistryWriteBlocked, match="LINEAGE"):
        writer.build_lineage_acceptance_plan(
            prior=transitional_plan(), generation_id="g2", proof_sha256=proofs,
        )


@pytest.mark.parametrize("fault", ["missing", "digest", "wrong-component", "admission"])
def test_lineage_acceptance_peer_rejects_unsealed_proof_changes(fault):
    prior = transitional_plan()
    candidate = writer.build_lineage_acceptance_plan(
        prior=prior, generation_id="g2", proof_sha256={"provider": "1"*64},
    )
    value = wire_plan(candidate)
    if fault == "missing":
        del value["lineage"]
    elif fault == "digest":
        value["lineage"]["provider"] = "2"*64
    elif fault == "wrong-component":
        value["lineage"] = {"consumer": "1"*64}
    else:
        value["admission"] = writer.plan_admission(prior)
    with pytest.raises(RegistryWriteBlocked):
        decode_plan(value)


def test_unrelated_successor_preserves_lineage_acceptance():
    from dataclasses import replace

    prior = writer.build_lineage_acceptance_plan(
        prior=transitional_plan(), generation_id="g2", proof_sha256={"provider": "1"*64},
    )
    _, required = writer.contracts_from_rows(prior.contracts)
    release = ComponentRelease("consumer", "v2", "1"*40, "2"*64, "3"*64)
    candidate = writer.build_successor_plan(
        prior=prior, generation_id="g3", candidate=release, provided=(),
        required=(replace(required[0], release_id=release.release_id),),
        installed_at=datetime(2026, 12, 16, tzinfo=UTC),
    )
    assert writer.plan_lineage(candidate) == writer.plan_lineage(prior)
    assert decode_plan(wire_plan(candidate)) == candidate

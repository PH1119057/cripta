"""Fixed registry protocol, no OS/production DB invocation."""
from __future__ import annotations

import copy
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))

from bybit_workbench.component_compatibility_registry import (  # noqa: E402
    ActiveSelection,
    ComponentRelease,
)
from component_registry_peer import (  # noqa: E402
    RegistryPeer,
    decode_plan,
    serve_request,
    verified_peer_program,
    wire_plan,
)
from component_registry_receipts import canonical  # noqa: E402
from component_registry_writer import (  # noqa: E402
    RegistryObservation,
    RegistryWriteBlocked,
    build_plan,
)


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
    assert client.prepare(candidate, None) == "PREPARED"
    client.verify_candidate(candidate, None)
    client.activate(candidate, None)
    assert backend.calls == [
        ("observe", "g1"), ("prepare", candidate, None),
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

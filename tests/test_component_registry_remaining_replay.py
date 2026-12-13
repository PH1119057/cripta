"""Fixed synthetic replay: historical defect must not pass by declaration."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
import component_registry_remaining_replay as replay  # noqa: E402
import component_registry_remaining_sources as sources  # noqa: E402

_LOADER = "src/bybit_workbench/universal_exit/loader.py"
_LEGACY = "95d3e8a0f4451341e03ab470785a19d5ebc83582"


def _data():
    return {(c, p): (ROOT / p).read_bytes() for c, p in sources.source_pairs()}


@pytest.mark.parametrize("historical", [False, True])
def test_all_six_fixed_replay_paths(historical):
    data = _data()
    if historical:
        raw = (ROOT / "tests/fixtures/p90_remaining_exit_loader_legacy.py.txt").read_bytes()
        assert hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == _LEGACY
        data["EXIT", _LOADER] = raw
        for component in ("ENTRY_MAIN", "ENTRY_SUB"):
            data[component, sources.ENTRY] = (
                ROOT / "tests/fixtures/p90_remaining_entry_consumer_legacy.py.txt"
            ).read_bytes()
        data["EXIT", sources.MARKET_LIB + "entry_publication_reader.py"] = (
            ROOT / "tests/fixtures/p90_remaining_entry_publication_legacy.py.txt"
        ).read_bytes()
        ipc = (ROOT / "tests/fixtures/p90_private_ipc_legacy.py.txt").read_bytes()
        for component in ("EXIT", "MARKET_SOURCE"):
            data[component, sources.EXIT_LIB + "p90l90_real_private_ipc.py"] = ipc
    results = replay.replay(data)
    expected = dict.fromkeys((lane for _, lane in sources.remaining_lanes()), "PASS_SYNTHETIC")
    if historical:
        expected["private-position"] = "BLOCKED_POSITION_PLAN_REPLAY"
    assert results == expected


def test_child_result_is_bound_and_cannot_claim_activation():
    data = _data()
    raw = sources._replay_request(data, b"probe", 107, "1" * 32)
    outcomes = dict.fromkeys((lane for _, lane in sources.remaining_lanes()), "PASS_SYNTHETIC")
    result = {
        "schema": 1, "uid": 107, "request_sha256": hashlib.sha256(raw).hexdigest(),
        "replay": outcomes,
    }

    def reply(row):
        return SimpleNamespace(returncode=0, stdout=sources._canonical(row))

    assert sources._replay_result(reply(result), raw, 107) == outcomes
    for change in ({"uid": 0}, {"request_sha256": "a" * 64}, {"replay": {}},
                   {"replay": {**outcomes, "private-position": "COMPATIBLE"}}):
        with pytest.raises(sources.RemainingSourceBlocked, match="REMAINING_REPLAY_CHILD_"):
            sources._replay_result(reply({**result, **change}), raw, 107)
    rows = tuple({
        "consumer": c, "lane": lane, "synthetic_replay": "PASS_SYNTHETIC",
        "endpoint_attestation": "NOT_VERIFIED", "activation_authority": False,
        "signed_exchange_proof": "NOT_CHECKED_HERE",
    } for c, lane in sorted(sources.remaining_lanes()))
    sources.require_synthetic_replay(rows)
    with pytest.raises(sources.RemainingSourceBlocked, match="COVERAGE"):
        sources.require_synthetic_replay(rows[:-1])
    with pytest.raises(sources.RemainingSourceBlocked, match="AUTHORITY"):
        sources.require_synthetic_replay(({**rows[0], "activation_authority": True}, *rows[1:]))
    with pytest.raises(sources.RemainingSourceBlocked, match="ATTESTATION_MISSING"):
        sources.require_endpoint_attestation(sources.remaining_lanes())



@pytest.mark.parametrize("old_endpoint", ["EXIT", "MARKET_SOURCE"])
def test_mixed_version_postfill_wire_and_strict_native_reader(old_endpoint):
    data = _data()
    ipc = (ROOT / "tests/fixtures/p90_private_ipc_legacy.py.txt").read_bytes()
    data[old_endpoint, sources.EXIT_LIB + "p90l90_real_private_ipc.py"] = ipc
    expected = {"postfill-source": "PASS_SYNTHETIC", "native-mfe-closed5m": "PASS_SYNTHETIC"}
    assert replay.replay_exit_market(data) == expected
    actual = replay.replay(data)
    assert {key: actual[key] for key in expected} == expected


def test_candidate_replay_rejects_broken_provider_wire():
    data = _data()
    key = ("MARKET_SOURCE", sources.EXIT_LIB + "p90l90_real_private_ipc.py")
    data[key] += b"\ndef _frame(value):\n    return b'invalid'\n"
    with pytest.raises(RuntimeError):
        replay.replay_exit_market(data)



def test_candidate_replay_request_is_two_lanes_only():
    data = {key: raw for key, raw in _data().items()
            if key in sources.exit_market_source_pairs()}
    raw = sources._replay_request(data, b"probe", 107, "1" * 32, exit_market=True)
    outcomes = {"postfill-source": "PASS_SYNTHETIC", "native-mfe-closed5m": "PASS_SYNTHETIC"}
    result = {"schema": 1, "uid": 107, "request_sha256": hashlib.sha256(raw).hexdigest(),
              "replay": outcomes}
    reply = SimpleNamespace(returncode=0, stdout=sources._canonical(result))
    assert sources._replay_result(reply, raw, 107, exit_market=True) == outcomes
    with pytest.raises(sources.RemainingSourceBlocked, match="CHILD_SCOPE"):
        sources._replay_result(reply, raw, 107)
    with pytest.raises(sources.RemainingSourceBlocked, match="REQUEST_SCOPE"):
        sources._replay_request(_data(), b"probe", 107, "1" * 32, exit_market=True)

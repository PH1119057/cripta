"""Exact mixed-version in-memory probe plus independent listener-ownership checks."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from bybit_workbench.component_compatibility_registry import ActiveSelection
from bybit_workbench.p90_component_contracts import PRIVATE_PROOF

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
import component_registry_backfill as backfill  # noqa: E402
import component_registry_private_proof_endpoint as endpoint  # noqa: E402
import component_registry_private_proof_shadow as source  # noqa: E402
from component_registry_receipts import ReceiptDirectory  # noqa: E402
from component_registry_writer import build_plan  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux peer and proc semantics")
NOW = datetime(2026, 12, 10, tzinfo=UTC)


def fixture(monkeypatch, tmp_path, names, hardened):
    legacy = (ROOT / "tests/fixtures/p90_private_ipc_legacy.py.txt").read_bytes()
    provider = (ROOT / source._IPC).read_bytes()
    assert source._blob(legacy) == source._LEGACY
    assert source._blob(provider) == source._PROVIDER
    consumer_files = {
        name: {p: (source._SHARED[p] if p in source._SHARED else
                   source._LEGACY if p == source._IPC else source._blob((name + p).encode()))
               for p in source._CONSUMER_FILES[name]}
        for name in names
    }
    provider_files = {
        p: blob if p != source._WRITER else source._blob(p.encode())
        for p, blob in source._PROVIDER_FILES.items()
    }
    monkeypatch.setattr(source, "_CONSUMER_FILES", consumer_files)
    monkeypatch.setattr(source, "_PROVIDER_FILES", provider_files)
    units = [(name, (endpoint._UNITS[name],)) for name in names]
    units += [("PRIVATE_RUNTIME", tuple(endpoint._ROUTES))]
    members = []
    pid = 100
    proc = tmp_path / "proc"
    unix_rows = ["Num RefCount Protocol Flags Type St Inode Path"]
    for i, account in enumerate(endpoint._ROUTES.values(), 1):
        unix_rows.append(f"0: 00000002 00000000 00010000 0001 01 {i} "
                         f"@cripta-p90-private-v1-{account}")
    for i, (name, owned_units) in enumerate(units, 1):
        points = []
        for unit in owned_units:
            pid += 1
            p = proc / str(pid)
            (p / "ns").mkdir(parents=True)
            (p / "fd").mkdir()
            (p / "net").mkdir()
            (p / "ns/net").symlink_to("net:[100]")
            (p / "stat").write_text(f"{pid} (fixture) " + " ".join(["0"] * 19 + ["1000"]))
            (p / "net/unix").write_text("\n".join(unix_rows))
            if unit in endpoint._ROUTES:
                inode = list(endpoint._ROUTES).index(unit) + 1
                (p / "fd/5").symlink_to(f"socket:[{inode}]")
            points.append(backfill.ProcessIdentity(unit, pid, "1000"))
        members.append(backfill.PhysicalMember(
            name, str(i) * 40, str(i) * 64, "a" * 64, NOW, "b" * 64, tuple(points),
        ))
    inventory = tuple(members)
    releases = {m.component: m.release() for m in inventory}
    supplied = (PRIVATE_PROOF.provides(releases["PRIVATE_RUNTIME"]),)
    required = tuple(PRIVATE_PROOF.requires(releases[name], "private-proof", "PRIVATE_RUNTIME")
                     for name in names)
    generation = "endpoint-fixture"
    plan = build_plan(
        generation_id=generation, previous_generation=None,
        selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases.values()),
        provided=supplied, required=required,
        installed_at={m.component: NOW for m in inventory},
    )
    lanes = frozenset((name, "private-proof") for name in names)
    kwargs = dict(generation_id=generation, inventory=inventory, provided=supplied,
                  required=required, reviewed_lanes=lanes,
                  legacy=dict.fromkeys(lanes, "COMPATIBLE"))
    inputs = {}
    for name in names:
        client_blob = source._PROVIDER if name in hardened else source._LEGACY
        raw = {}
        for worker, path in source.source_blobs(name, client_blob):
            if path == source._IPC:
                value = provider if worker in source._WORKERS or name in hardened else legacy
            elif path in source._SHARED or path == source._FLAT:
                value = (ROOT / path).read_bytes()
            else:
                value = (path if worker in source._WORKERS else worker + path).encode()
            raw[(worker, path)] = value
        inputs[name] = dict(
            inventory=inventory, consumer=releases[name], provider=releases["PRIVATE_RUNTIME"],
            receipt=dict(plan.receipts)[name], installed_sources=raw, reviewed_sources=dict(raw),
            observed_at=NOW,
        )
    monkeypatch.setattr(endpoint, "collect_listeners", lambda inv, name: (
        endpoint._collect_listeners(proc, inv, name, os.geteuid())
    ))
    return proc, plan, kwargs, inputs


def test_exact_position_client_and_strict_flat_clients_have_distinct_positive_paths(
    monkeypatch, tmp_path,
):
    names = ("EXIT", "ENTRY_OBSERVER", "GATEWAY")
    _, plan, kwargs, inputs = fixture(monkeypatch, tmp_path, names, {"ENTRY_OBSERVER", "GATEWAY"})
    rows = tuple(endpoint.attest_private_proof_endpoint(**inputs[name]) for name in names)
    assert len(rows[0]["probe"]) == 3
    assert rows[0]["source"]["client_blob"] == source._LEGACY
    assert rows[1]["probe"]["FLAT"]["contradictory"] == "REFUSED"
    assert rows[2]["probe"]["FLAT"]["valid"] == "VERIFIED_FIXTURE"
    assert all(row["signed_exchange_proof"] == "NOT_CHECKED_HERE" for row in rows)
    assert all(row["activation_authority"] is False for row in rows)
    assert backfill.build_initial_plan(**kwargs, private_proof_shadow=rows) == plan
    with pytest.raises(source.PrivateProofShadowBlocked, match="ATTESTATION_COVERAGE"):
        backfill.build_initial_plan(**kwargs, private_proof_shadow=rows[:-1])

    (tmp_path / "receipts").mkdir(mode=0o700)
    store = ReceiptDirectory(tmp_path / "receipts", owner_uid=os.geteuid())
    inventory = kwargs["inventory"]
    key = store.record_initial_shadow(
        plan.index, inventory_sha256=backfill.inventory_digest(inventory),
        physical_inventory=backfill.inventory_snapshot(inventory),
        legacy=tuple((c, lane, state) for (c, lane), state in kwargs["legacy"].items()),
        r06_equality=(), private_proof_shadow=rows,
    )
    body = json.loads((tmp_path / "receipts" / f"initial-shadow-{key}.json").read_bytes())
    assert body["private_proof_shadow"] == list(rows)
    assert body["activation_authority"] is False and store.active() is None


@pytest.mark.parametrize("name", ["ENTRY_OBSERVER", "GATEWAY"])
def test_legacy_flat_gap_cannot_be_admitted(monkeypatch, tmp_path, name):
    _, _, kwargs, inputs = fixture(monkeypatch, tmp_path, (name,), set())
    with pytest.raises(source.PrivateProofShadowBlocked, match="LEGACY_FLAT_PARSER_GAP"):
        endpoint.attest_private_proof_endpoint(**inputs[name])
    with pytest.raises(source.PrivateProofShadowBlocked, match="ATTESTATION_COVERAGE"):
        backfill.build_initial_plan(**kwargs)


def test_position_endpoint_requires_current_exact_listener_and_inventory(monkeypatch, tmp_path):
    proc, plan, kwargs, inputs = fixture(monkeypatch, tmp_path, ("EXIT",), set())
    row = endpoint.attest_private_proof_endpoint(**inputs["EXIT"])
    assert backfill.build_initial_plan(**kwargs, private_proof_shadow=(row,)) == plan
    for key, value in (
        ("inventory_sha256", "0" * 64), ("probe", {}),
        ("probe_kind", "C3_LIVE_EXCHANGE"), ("signed_exchange_proof", "VERIFIED"),
        ("activation_authority", True), ("listener", {}),
    ):
        with pytest.raises(source.PrivateProofShadowBlocked, match="ENDPOINT_"):
            backfill.build_initial_plan(**kwargs, private_proof_shadow=({**row, key: value},))
    with pytest.raises(source.PrivateProofShadowBlocked, match="SCOPE"):
        backfill.build_initial_plan(**kwargs, private_proof_shadow=(row, row))
    worker = kwargs["inventory"][-1].processes[1]
    fd = proc / str(worker.pid) / "fd/5"
    fd.unlink()
    fd.symlink_to("socket:[1]")
    with pytest.raises(source.PrivateProofShadowBlocked, match="LISTENER_OWNER"):
        backfill.build_initial_plan(**kwargs, private_proof_shadow=(row,))


def test_endpoint_rejects_process_reuse_and_foreign_network_namespace(monkeypatch, tmp_path):
    proc, _, kwargs, inputs = fixture(monkeypatch, tmp_path, ("EXIT",), set())
    worker = kwargs["inventory"][-1].processes[1]
    ns = proc / str(worker.pid) / "ns/net"
    ns.unlink()
    ns.symlink_to("net:[200]")
    with pytest.raises(source.PrivateProofShadowBlocked, match="NETWORK_NAMESPACE"):
        endpoint.attest_private_proof_endpoint(**inputs["EXIT"])
    ns.unlink()
    ns.symlink_to("net:[100]")
    cp = kwargs["inventory"][0]
    changed = replace(cp, processes=(replace(cp.processes[0], start_ticks="2000"),))
    with pytest.raises(source.PrivateProofShadowBlocked, match="PROCESS_REUSED"):
        endpoint.attest_private_proof_endpoint(**{
            **inputs["EXIT"], "inventory": (changed, kwargs["inventory"][-1]),
        })


def test_probe_detects_actual_legacy_flat_contradiction_without_waiver():
    raw = (ROOT / "tests/fixtures/p90_private_ipc_legacy.py.txt").read_bytes()
    current = (ROOT / source._IPC).read_bytes()
    old = endpoint._load(raw, source._LEGACY, "testlegacy")
    provider = endpoint._load(current, source._PROVIDER, "testprovider")
    with pytest.raises(source.PrivateProofShadowBlocked, match="SYNTHETIC_UNEXPECTED_ACCEPT"):
        endpoint._one(old, provider, "FLAT", "contradictory")


def test_bind_actual_nested_endpoint_evidence_without_identity_override(monkeypatch, tmp_path):
    from component_registry_remaining_sources import remaining_lanes

    names = ("ENTRY_OBSERVER", "EXIT", "GATEWAY")
    _, _, _, inputs = fixture(monkeypatch, tmp_path, names, {"ENTRY_OBSERVER", "GATEWAY"})
    rows = tuple(endpoint.attest_private_proof_endpoint(**inputs[name]) for name in names)
    owner_scope = frozenset({
        ("LIFECYCLE_SUPERVISOR", "observer-status"),
        ("LIFECYCLE_SUPERVISOR", "exit-status"), ("GATEWAY", "exit-status"),
    })
    owner = tuple({"consumer": c, "lane": lane, "legacy_ready": True, "directed_ready": True}
                  for c, lane in sorted(owner_scope))
    remaining = tuple({"consumer": c, "lane": lane, "legacy_state": "COMPATIBLE",
                       "directed_state": "COMPATIBLE"} for c, lane in sorted(remaining_lanes()))
    scope = owner_scope | source.private_proof_lanes() | remaining_lanes()
    evidence = backfill.InitialContractEvidence(
        inventory_sha256=backfill.inventory_digest(inputs[names[0]]["inventory"]),
        provided=(), required=(), reviewed_lanes=scope, legacy={},
    )

    def bind(private):
        return backfill.bind_initial_collected_evidence(
            evidence, owner_health=owner, private_proof=private, remaining=remaining,
        )

    bound = bind(rows)
    assert bound.private_proof_shadow == rows
    assert set(bound.legacy) == scope
    assert set(bound.legacy.values()) == {"COMPATIBLE"}
    first = rows[0]
    for bad in (
        {k: v for k, v in first.items() if k != "source"},
        {**first, "consumer": first["source"]["consumer"]},
        {**first, "source": {**first["source"], "evidence_kind": "FOREIGN"}},
        {**first, "evidence_kind": "FOREIGN"},
    ):
        with pytest.raises(backfill.BackfillBlocked, match="INITIAL_COLLECTED_PRIVATE_IDENTITY"):
            bind((bad, *rows[1:]))
    with pytest.raises(backfill.BackfillBlocked, match="INITIAL_COLLECTED_DUPLICATE"):
        bind((rows[1], *rows[1:]))
    with pytest.raises(backfill.BackfillBlocked, match="INITIAL_COLLECTED_COVERAGE"):
        bind(rows[:-1])
    with pytest.raises(backfill.BackfillBlocked, match="INITIAL_COLLECTED_VERDICT"):
        bind(({**first, "directed_state": "BLOCKED_INPUT_CONTRACT"}, *rows[1:]))

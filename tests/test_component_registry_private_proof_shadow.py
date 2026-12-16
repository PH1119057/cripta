"""Initial signed-proof source diagnostics never authorize a registry selection."""
from __future__ import annotations

import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bybit_workbench.component_compatibility_registry import ActiveSelection
from bybit_workbench.p90_component_contracts import PRIVATE_PROOF

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_backfill as backfill  # noqa: E402
import component_registry_private_proof_shadow as shadow  # noqa: E402
from component_registry_writer import build_plan  # noqa: E402

NOW = datetime(2026, 12, 10, tzinfo=UTC)
GEN = "private-proof-shadow"


def setup(monkeypatch):
    """Synthetic file bytes test the receipt and source identity machinery."""
    names = ("ENTRY_OBSERVER", "EXIT", "GATEWAY", "PRIVATE_RUNTIME")
    inventory = tuple(
        backfill.PhysicalMember(
            name, str(i) * 40, str(i) * 64, "a" * 64, NOW, "b" * 64,
            (backfill.ProcessIdentity(name + ".service", i + 100, "1000"),),
        )
        for i, name in enumerate(names, 1)
    )
    releases = {m.component: m.release() for m in inventory}
    provider = releases["PRIVATE_RUNTIME"]
    required = tuple(
        PRIVATE_PROOF.requires(releases[name], "private-proof", provider.component_id)
        for name in names[:-1]
    )
    provided = (PRIVATE_PROOF.provides(provider),)
    plan = build_plan(
        generation_id=GEN, previous_generation=None,
        selected=tuple(ActiveSelection(GEN, r, GEN, r) for r in releases.values()),
        provided=provided, required=required,
        installed_at={m.component: NOW for m in inventory},
    )
    consumers = {
        name: {path: shadow._blob((name + path).encode()) for path in files}
        for name, files in shadow._CONSUMER_FILES.items()
    }
    provider_files = {
        path: shadow._blob(path.encode()) for path in shadow._PROVIDER_FILES
    }
    monkeypatch.setattr(shadow, "_CONSUMER_FILES", consumers)
    monkeypatch.setattr(shadow, "_PROVIDER_FILES", provider_files)
    inputs = {}
    for name in names[:-1]:
        files = {
            key: (key[1] if key[0] in shadow._WORKERS else key[0] + key[1]).encode()
            for key in shadow.source_blobs(name)
        }
        inputs[name] = dict(
            consumer=releases[name], provider=provider, receipt=dict(plan.receipts)[name],
            installed_sources=files, reviewed_sources=dict(files), observed_at=NOW,
        )
    kwargs = dict(
        generation_id=GEN, inventory=inventory, provided=provided, required=required,
        reviewed_lanes=shadow.private_proof_lanes(),
        legacy=dict.fromkeys(shadow.private_proof_lanes(), "COMPATIBLE"),
    )
    return plan, inputs, kwargs


def test_scope_bound_source_audit_is_not_signed_or_compatible(monkeypatch):
    plan, inputs, kwargs = setup(monkeypatch)
    rows = tuple(shadow.attest_private_proof_sources(**v) for v in inputs.values())
    shadow.verify_private_proof_source_audit(plan, shadow.private_proof_lanes(), rows)
    by = {row["consumer"]: row for row in rows}
    assert by["ENTRY_OBSERVER"]["reviewed_kinds"] == ["FLAT", "RECOVERY", "RECOVERY_POSITION"]
    assert by["EXIT"]["reviewed_kinds"] == ["TRADE", "CLOSED", "RECOVERY_POSITION"]
    assert by["GATEWAY"]["reviewed_kinds"] == ["FLAT"]
    assert by["GATEWAY"]["known_parser_gap"] == "LEGACY_FLAT_CONTRADICTORY_FRAME_ACCEPTED"
    assert by["EXIT"]["known_parser_gap"] == "NONE_ESTABLISHED_FOR_POSITION_PATH"
    assert all(r["endpoint_compatibility"] == "NOT_VERIFIED" for r in rows)
    assert all(r["signed_exchange_proof"] == "NOT_CHECKED_HERE" for r in rows)
    assert all(r["activation_authority"] is False for r in rows)
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="ENDPOINT_ATTESTATION"):
        backfill.build_initial_plan(**kwargs)


@pytest.mark.parametrize("consumer", ["ENTRY_OBSERVER", "EXIT", "GATEWAY"])
def test_refuses_missing_worker_changed_source_or_wrong_provider(monkeypatch, consumer):
    _, inputs, _ = setup(monkeypatch)
    args = inputs[consumer]
    installed = dict(args["installed_sources"])
    target = next(key for key in installed if key[0] == "PRIVATE_RUNTIME_SUB")
    del installed[target]
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="SOURCE_SCOPE"):
        shadow.attest_private_proof_sources(**{**args, "installed_sources": installed})
    installed = {**args["installed_sources"], target: b"changed"}
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="SOURCE_IDENTITY"):
        shadow.attest_private_proof_sources(**{**args, "installed_sources": installed})
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="SOURCE_IDENTITY"):
        shadow.attest_private_proof_sources(**{
            **args, "installed_sources": installed, "reviewed_sources": installed,
        })
    other = replace(args["provider"], source_commit="f" * 40)
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="SELECTED_PROVIDER"):
        shadow.attest_private_proof_sources(**{**args, "provider": other})
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="RECEIPT_FORMAT"):
        shadow.attest_private_proof_sources(**{**args, "receipt": args["receipt"] + b"\n"})


def test_receipt_and_lane_tampering_cannot_upgrade_a_source_audit(monkeypatch):
    plan, inputs, _ = setup(monkeypatch)
    rows = tuple(shadow.attest_private_proof_sources(**v) for v in inputs.values())
    lanes = shadow.private_proof_lanes()
    for field, value in (
        ("receipt_sha256", "0" * 64), ("generation_id", "wrong"),
        ("provider_release", {}), ("source_blobs", []),
        ("reviewed_kinds", ["FLAT"]), ("endpoint_compatibility", "COMPATIBLE"),
        ("signed_exchange_proof", "VERIFIED"), ("activation_authority", True),
    ):
        with pytest.raises(shadow.PrivateProofShadowBlocked, match="EVIDENCE_IDENTITY"):
            shadow.verify_private_proof_source_audit(
                plan, lanes, ({**rows[0], field: value}, *rows[1:]),
            )
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="SNAPSHOT_SPLIT"):
        shadow.verify_private_proof_source_audit(
            plan, lanes, (rows[0], {**rows[1], "checked_at": (
                NOW + timedelta(seconds=1)
            ).isoformat()}, rows[2]),
        )
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="EVIDENCE_COVERAGE"):
        shadow.verify_private_proof_source_audit(plan, lanes, rows[:-1])
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="EVIDENCE_SCOPE"):
        shadow.verify_private_proof_source_audit(plan, lanes, (*rows, rows[0]))


def test_guard_does_not_extend_to_unrelated_lanes():
    shadow.require_private_proof_endpoint_attestation(
        frozenset({("ENTRY_MAIN", "private-account"), ("EXIT", "market-quote")}),
    )

def test_directed_exit_scope_is_exact_published_release_not_mixed_hashes():
    legacy = shadow.source_blobs("EXIT", shadow._PROVIDER)
    directed = shadow.source_blobs(
        "EXIT", shadow._PROVIDER, source_commit=shadow._EXIT_DIRECTED_COMMIT,
    )
    assert set(directed) - set(legacy) == {
        ("EXIT", "src/bybit_workbench/p90_exit_source_identity.py"),
    }
    assert {key for key in directed if directed[key] != legacy.get(key)} == {
        ("EXIT", path) for path in shadow._EXIT_DIRECTED_FILES
    }
    assert shadow.source_blobs("EXIT", shadow._PROVIDER, source_commit="f"*40) == legacy
    assert shadow.source_blobs(
        "EXIT", shadow._PROVIDER,
        source_commit="5804a2c389fa7af7a6042ecdb50b39b29acc7261",
    ) == legacy
    assert shadow.source_blobs(
        "GATEWAY", shadow._PROVIDER, source_commit=shadow._EXIT_DIRECTED_COMMIT,
    ) == shadow.source_blobs("GATEWAY", shadow._PROVIDER)
    with pytest.raises(shadow.PrivateProofShadowBlocked, match="CLIENT_SOURCE"):
        shadow.source_blobs("EXIT", shadow._LEGACY, source_commit=shadow._EXIT_DIRECTED_COMMIT)

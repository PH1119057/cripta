"""Receipt publication interruption and local identity tests, no production paths."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
from component_registry_receipts import (  # noqa: E402
    ReceiptBlocked,
    ReceiptDirectory,
    canonical,
    digest,
    index_bytes,
)


def candidate(generation, rev="a"):
    release = {"component_id": "consumer", "release_id": rev,
               "source_commit": rev*40, "artifact_digest": rev*64,
               "dependency_closure_digest": rev*64}
    receipt = canonical({"generation_id": generation, "release": release,
                         "schema": 1, "resolutions": []})
    index = index_bytes(generation, {
        "consumer": {"release": release, "receipt_digest": digest(receipt)},
    })
    return index, {"consumer": receipt}, release


@pytest.fixture
def store(tmp_path):
    return ReceiptDirectory(tmp_path, owner_uid=os.geteuid())


def selected(store, index, release, *, offline=False):
    return store.read_selected(
        "consumer", release, db_index=None if offline else index, db_unavailable=offline,
    )


def activate(store, index, receipts):
    store.stage(index, receipts)
    store.begin(store.active(), index)
    assert store.reconcile(db_active=index, candidate_state="ACTIVE") == "ACTIVATED"


def test_candidate_is_not_an_active_receipt(store):
    index, receipts, release = candidate("g1")
    store.stage(index, receipts)
    with pytest.raises(ReceiptBlocked, match="NO_SELECTED_GENERATION"):
        selected(store, index, release, offline=True)
    store.begin(None, index)
    with pytest.raises(ReceiptBlocked, match="RECONCILE_REQUIRED"):
        selected(store, index, release, offline=True)
    assert store.reconcile(db_active=index, candidate_state="ACTIVE") == "ACTIVATED"
    assert selected(store, index, release)["control_plane"] == "VERIFIED_DB_SELECTION"
    assert selected(store, index, release, offline=True)["control_plane"] == (
        "DEGRADED_DB_UNAVAILABLE"
    )


def test_interruption_before_db_commit_preserves_old_selection(store):
    old, receipts, release = candidate("g1")
    activate(store, old, receipts)
    new, next_receipts, _ = candidate("g2", "b")
    store.stage(new, next_receipts)
    store.begin(old, new)
    with pytest.raises(ReceiptBlocked, match="RECONCILE_REQUIRED"):
        selected(store, old, release, offline=True)
    recovered = ReceiptDirectory(store.root, owner_uid=os.geteuid())
    assert recovered.reconcile(db_active=old, candidate_state="PREPARED") == "NOT_ACTIVATED"
    assert recovered.active() == old
    assert selected(recovered, old, release)["receipt"]["generation_id"] == "g1"


def test_interruption_after_db_commit_never_reuses_stale_receipt(store):
    old, receipts, release = candidate("g1")
    activate(store, old, receipts)
    new, next_receipts, next_release = candidate("g2", "b")
    store.stage(new, next_receipts)
    store.begin(old, new)
    recovered = ReceiptDirectory(store.root, owner_uid=os.geteuid())
    with pytest.raises(ReceiptBlocked, match="RECONCILE_REQUIRED"):
        selected(recovered, old, release, offline=True)
    assert recovered.reconcile(db_active=new, candidate_state="ACTIVE") == "ACTIVATED"
    with pytest.raises(ReceiptBlocked, match="LOADED_IDENTITY"):
        selected(recovered, new, release)
    assert selected(recovered, new, next_release)["receipt"]["generation_id"] == "g2"


def test_interruption_after_pointer_before_fence_removal(store, monkeypatch):
    old, receipts, _ = candidate("g1")
    activate(store, old, receipts)
    new, next_receipts, release = candidate("g2", "b")
    store.stage(new, next_receipts)
    store.begin(old, new)
    clear = store._clear

    def interrupted(marker):
        raise RuntimeError("simulated interruption")

    monkeypatch.setattr(store, "_clear", interrupted)
    with pytest.raises(RuntimeError, match="interruption"):
        store.reconcile(db_active=new, candidate_state="ACTIVE")
    assert store.active() == new and store.pending() is not None
    with pytest.raises(ReceiptBlocked, match="RECONCILE_REQUIRED"):
        selected(store, new, release, offline=True)
    monkeypatch.setattr(store, "_clear", clear)
    assert store.reconcile(db_active=new, candidate_state="ACTIVE") == "ACTIVATED"


def test_unknown_database_outcome_and_wrong_identity_fail_closed(store):
    old, receipts, release = candidate("g1")
    activate(store, old, receipts)
    new, next_receipts, _ = candidate("g2", "b")
    with pytest.raises(ReceiptBlocked, match="DB_DIVERGENCE"):
        selected(store, new, release)
    store.stage(new, next_receipts)
    store.begin(old, new)
    foreign, _, _ = candidate("g3", "c")
    with pytest.raises(ReceiptBlocked, match="DB_DIVERGENCE"):
        store.reconcile(db_active=foreign, candidate_state="ACTIVE")
    assert store.active() == old and store.pending() is not None


def test_forged_bytes_and_symlink_are_rejected(store):
    index, receipts, release = candidate("g1")
    activate(store, index, receipts)
    file = next(store.root.glob("receipt-*.json"))
    file.chmod(0o600)
    with pytest.raises(ReceiptBlocked, match="FILE_OWNER_MODE"):
        selected(store, index, release)
    file.write_bytes(b'{"forged":true}')
    file.chmod(0o400)
    with pytest.raises(ReceiptBlocked, match="MEMBER_DIGEST"):
        selected(store, index, release)
    file.unlink()
    file.symlink_to(store.root / "active.json")
    with pytest.raises(ReceiptBlocked, match="FILE_OPEN"):
        selected(store, index, release)


def test_immutable_generation_cannot_be_rewritten(store):
    index, receipts, _ = candidate("g1")
    store.stage(index, receipts)
    store.stage(index, receipts)
    other, other_receipts, _ = candidate("g1", "b")
    with pytest.raises(ReceiptBlocked, match="IMMUTABLE_DRIFT"):
        store.stage(other, other_receipts)


def graph(generation, changed="a", provider="a", decision="COMPATIBLE"):
    releases = {
        name: {"component_id": name, "release_id": rev, "source_commit": rev*40,
               "artifact_digest": rev*64, "dependency_closure_digest": rev*64}
        for name, rev in (("consumer", "a"), ("provider", provider), ("other", changed))
    }
    receipts = {}
    for name, release in releases.items():
        resolutions = []
        if name == "consumer":
            resolutions = [{"requirement": {"provider_component_id": "provider"},
                            "state": decision, "provider": releases["provider"]}]
        receipts[name] = canonical({"schema": 1, "generation_id": generation,
                                    "release": release, "resolutions": resolutions})
    index = index_bytes(generation, {
        name: {"release": release, "receipt_digest": digest(receipts[name])}
        for name, release in releases.items()
    })
    return index, receipts, releases


def pending_graph(store, **kwargs):
    old, receipts, releases = graph("g1")
    activate(store, old, receipts)
    new, receipts, _ = graph("g2", changed="b", **kwargs)
    store.stage(new, receipts)
    store.begin(old, new)
    return old, new, releases


@pytest.mark.parametrize("selection", ["prior", "candidate", "offline"])
def test_scoped_unchanged_during_pending(store, selection):
    old, new, releases = pending_graph(store)
    db_index = {"prior": old, "candidate": new, "offline": None}[selection]
    result = store.read_component("consumer", releases["consumer"], db_index=db_index,
                                  db_unavailable=selection == "offline")
    assert result["receipt"]["generation_id"] == "g1"
    assert result["control_plane"] == "DEGRADED_TRANSITION_PENDING"
    assert result["db_unavailable"] == (selection == "offline")
    assert store.pending() is not None
    with pytest.raises(ReceiptBlocked, match="RECONCILE_REQUIRED"):
        selected(store, old, releases["consumer"], offline=True)
    # Changed component is not allowed to use its old receipt.
    with pytest.raises(ReceiptBlocked, match="TRANSITION_AFFECTED"):
        store.read_component("other", releases["other"], db_index=old)


@pytest.mark.parametrize("kwargs", [{"provider": "b"}, {"decision": "BLOCKED_INPUT_CONTRACT"}])
def test_scoped_changed_direct_requirement_is_blocked(store, kwargs):
    old, _, releases = pending_graph(store, **kwargs)
    with pytest.raises(ReceiptBlocked, match="TRANSITION_AFFECTED"):
        store.read_component("consumer", releases["consumer"], db_index=old)


def test_scoped_bootstrap_never_selects_candidate(store):
    index, receipts, release = candidate("g1")
    store.stage(index, receipts)
    store.begin(None, index)
    with pytest.raises(ReceiptBlocked, match="RECONCILE_REQUIRED"):
        store.read_component("consumer", release, db_index=None, db_unavailable=True)


def test_scoped_foreign_db_selection_blocks(store):
    _, _, releases = pending_graph(store)
    foreign, _, _ = graph("g3")
    with pytest.raises(ReceiptBlocked, match="DB_DIVERGENCE"):
        store.read_component("consumer", releases["consumer"], db_index=foreign)


def test_scoped_pointer_switched_but_fence_remains(store, monkeypatch):
    old, new, releases = pending_graph(store)
    clear = store._clear
    monkeypatch.setattr(store, "_clear", lambda _: pytest.fail("unexpected clear"))
    # Reproduce the actual crash point after atomic active-pointer publication.
    store._write("active.json", new, immutable=False)
    with pytest.raises(ReceiptBlocked, match="DB_DIVERGENCE"):
        store.read_component("consumer", releases["consumer"], db_index=old)
    result = store.read_component("consumer", releases["consumer"], db_index=new)
    assert result["receipt"]["generation_id"] == "g2"
    assert result["control_plane"] == "DEGRADED_TRANSITION_PENDING"
    monkeypatch.setattr(store, "_clear", clear)
    assert store.reconcile(db_active=new, candidate_state="ACTIVE") == "ACTIVATED"
    assert store.read_component("consumer", releases["consumer"], db_index=new)[
        "control_plane"] == "VERIFIED_DB_SELECTION"


def test_scoped_rollback_restores_normal_read(store):
    old, _, releases = pending_graph(store)
    assert store.reconcile(db_active=old, candidate_state="PREPARED") == "NOT_ACTIVATED"
    assert store.read_component("consumer", releases["consumer"], db_index=old)[
        "control_plane"] == "VERIFIED_DB_SELECTION"


def test_scoped_tampered_candidate_receipt_blocks(store):
    old, _, releases = pending_graph(store)
    name = "receipt-" + digest(canonical(["g2", "consumer"])) + ".json"
    p = store.root / name
    p.chmod(0o600)
    p.write_bytes(b'{"forged":true}')
    p.chmod(0o400)
    with pytest.raises(ReceiptBlocked, match="MEMBER_DIGEST"):
        store.read_component("consumer", releases["consumer"], db_index=old)


def test_scoped_does_not_read_unrelated_receipt(store):
    old, _, releases = pending_graph(store)
    name = "receipt-" + digest(canonical(["g2", "other"])) + ".json"
    (store.root / name).unlink()
    result = store.read_component("consumer", releases["consumer"], db_index=old)
    assert result["control_plane"] == "DEGRADED_TRANSITION_PENDING"
    # The controller must still reject global commit with an incomplete graph.
    with pytest.raises(ReceiptBlocked, match="MEMBER_DIGEST"):
        store.reconcile(db_active=old, candidate_state="PREPARED")


def test_scoped_provider_does_not_check_downstream(store):
    old, _, releases = pending_graph(store, decision="BLOCKED_INPUT_CONTRACT")
    result = store.read_component("provider", releases["provider"], db_index=old)
    assert result["control_plane"] == "DEGRADED_TRANSITION_PENDING"


def test_scoped_changed_provider_with_stale_resolution_is_blocked(store):
    old, receipts, releases = graph("g1")
    activate(store, old, receipts)
    _, next_receipts, next_releases = graph("g2", provider="b")
    next_receipts["consumer"] = receipts["consumer"].replace(b'"g1"', b'"g2"')
    new = index_bytes("g2", {
        name: {"release": release, "receipt_digest": digest(next_receipts[name])}
        for name, release in next_releases.items()
    })
    store.stage(new, next_receipts)
    store.begin(old, new)
    with pytest.raises(ReceiptBlocked, match="TRANSITION_AFFECTED"):
        store.read_component("consumer", releases["consumer"], db_index=old)


def test_scoped_fence_changes_during_read(store, monkeypatch):
    old, _, releases = pending_graph(store)
    pending = store.pending
    reads = 0

    def changed():
        nonlocal reads
        reads += 1
        return pending() if reads == 1 else None

    monkeypatch.setattr(store, "pending", changed)
    with pytest.raises(ReceiptBlocked, match="SELECTED_DRIFT"):
        store.read_component("consumer", releases["consumer"], db_index=old)

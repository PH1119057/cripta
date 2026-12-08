"""Controller wire format -> independently authenticated read-only runtime adapter."""
from __future__ import annotations

import os
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from bybit_workbench.component_compatibility_registry import ActiveSelection, ComponentRelease
from bybit_workbench.component_registry_runtime import (
    RuntimeReceiptReader,
    RuntimeRegistryBlocked,
    reader_role,
)
from bybit_workbench.p90_component_contracts import R06_CHECKPOINT, r06_checkpoint_requirement

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
from component_registry_receipts import (  # noqa: E402
    ReceiptDirectory,
    RuntimeReceiptDirectory,
    canonical,
    parse,
)
from component_registry_writer import build_plan  # noqa: E402


def plan(generation, previous=None, provider="a", unrelated="b"):
    releases = (
        ComponentRelease("ENTRY_MAIN", "main", "c"*40, "c"*64, "d"*64),
        ComponentRelease("ENTRY_OBSERVER", provider, provider*40, provider*64, "d"*64),
        ComponentRelease("MARKET_SOURCE", unrelated, unrelated*40, unrelated*64, "d"*64),
    )
    c, p, _ = releases
    return build_plan(
        generation_id=generation, previous_generation=previous,
        selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases),
        provided=(R06_CHECKPOINT.provides(p),),
        required=(r06_checkpoint_requirement(c),),
        installed_at={r.component_id: datetime(2026, 12, 8, tzinfo=UTC) for r in releases},
    ), c


@pytest.fixture
def stores(tmp_path):
    root = tmp_path / "projection"
    root.mkdir(mode=0o750)
    root.chmod(0o750)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    delivery = RuntimeReceiptDirectory(root, owner_uid=os.geteuid(), reader_gid=os.getegid())
    return (ReceiptDirectory(state, owner_uid=os.geteuid(), delivery=delivery),
            RuntimeReceiptReader(root, owner_uid=os.geteuid(), reader_gid=os.getegid()),
            delivery)


def activate(store, plan):
    store.stage(plan.index, dict(plan.receipts))
    store.begin(store.active(), plan.index)
    assert store.reconcile(db_active=plan.index, candidate_state="ACTIVE") == "ACTIVATED"


def row(plan, release):
    member = parse(plan.index)["members"][release.component_id]
    role = reader_role(release.component_id)
    return ["cripta", role, role, "on", "repeatable read", plan.generation_id,
            release.component_id, release.release_id, release.source_commit,
            release.artifact_digest, release.dependency_closure_digest, member["receipt_digest"]]


def db_for(rows):
    db = Mock()
    db.execute.return_value.fetchmany.return_value = rows
    return db


def test_actual_controller_projection_and_local_resolution(stores):
    store, reader, _ = stores
    initial, c = plan("g1")
    activate(store, initial)
    db = db_for([row(initial, c)])
    selected = reader.read_online(c, db)
    selected.require_online()
    assert selected.resolve(r06_checkpoint_requirement(c)).provider.component_id == "ENTRY_OBSERVER"
    assert selected.control_plane == "VERIFIED_DB_SELECTION"
    assert db.execute.call_count == 1
    assert "runtime_selected_member" in db.execute.call_args.args[0]
    assert db.execute.return_value.fetchmany.call_args.args == (2,)
    offline = reader.read_sealed_for_health(c)
    assert offline.resolve(r06_checkpoint_requirement(c)).state.value == "COMPATIBLE"
    with pytest.raises(RuntimeRegistryBlocked, match="ONLINE_SELECTION_REQUIRED"):
        offline.require_online()


@pytest.mark.parametrize(("index", "replacement", "reason"), [
    (0, "foreign", "DB_ACTOR"),
    (1, "cripta", "DB_ACTOR"),
    (2, "postgres", "DB_ACTOR"),
    (3, "off", "DB_ACTOR"),
    (4, "read committed", "DB_ACTOR"),
    (5, "staged", "DB_DIVERGENCE"),
    (6, "ENTRY_SUB", "DB_ACTOR"),
    (7, "wrong-release", "DB_DIVERGENCE"),
    (11, "0"*64, "DB_DIVERGENCE"),
])
def test_reader_rejects_wrong_db_actor_generation_or_member(stores, index, replacement, reason):
    store, reader, _ = stores
    initial, c = plan("g1")
    activate(store, initial)
    item = row(initial, c)
    item[index] = replacement
    with pytest.raises(RuntimeRegistryBlocked, match=reason):
        reader.read_online(c, db_for([item]))


def test_missing_duplicate_and_sql_denial_are_not_offline(stores):
    store, reader, _ = stores
    initial, c = plan("g1")
    activate(store, initial)
    for rows in ([], [row(initial, c), row(initial, c)]):
        with pytest.raises(RuntimeRegistryBlocked, match="DB_MEMBER"):
            reader.read_online(c, db_for(rows))
    db = Mock()
    db.execute.side_effect = PermissionError("denied")
    with pytest.raises(PermissionError, match="denied"):
        reader.read_online(c, db)


def test_unrelated_transition_preserves_online_direct_inputs(stores):
    store, reader, _ = stores
    old, c = plan("g1")
    activate(store, old)
    new, _ = plan("g2", "g1", unrelated="e")
    store.stage(new.index, dict(new.receipts))
    store.begin(old.index, new.index)
    for p in (old, new):
        selected = reader.read_online(c, db_for([row(p, c)]))
        selected.require_online()
        assert selected.control_plane == "DEGRADED_TRANSITION_PENDING"
        assert selected.receipt()["generation_id"] == "g1"
    with pytest.raises(RuntimeRegistryBlocked, match="ONLINE_SELECTION_REQUIRED"):
        reader.read_sealed_for_health(c).require_online()


def test_affected_transition_blocks_even_offline(stores):
    store, reader, _ = stores
    old, c = plan("g1")
    activate(store, old)
    new, _ = plan("g2", "g1", provider="e")
    store.stage(new.index, dict(new.receipts))
    store.begin(old.index, new.index)
    with pytest.raises(RuntimeRegistryBlocked, match="TRANSITION_AFFECTED"):
        reader.read_sealed_for_health(c)
    with pytest.raises(RuntimeRegistryBlocked, match="TRANSITION_AFFECTED"):
        reader.read_online(c, db_for([row(old, c)]))


def test_wrong_loaded_identity_and_mutable_or_forged_projection(stores):
    store, reader, delivery = stores
    initial, c = plan("g1")
    activate(store, initial)
    with pytest.raises(RuntimeRegistryBlocked, match="LOADED_IDENTITY"):
        reader.read_sealed_for_health(replace(c, artifact_digest="0"*64))
    name = delivery._name(c.component_id)
    path = delivery.root / name
    raw = path.read_bytes()
    path.chmod(0o640)
    with pytest.raises(RuntimeRegistryBlocked, match="FILE_OWNER_MODE"):
        reader.read_sealed_for_health(c)
    path.chmod(0o440)
    body = parse(raw)
    body["receipt"]["release"] = asdict(replace(c, artifact_digest="0"*64))
    delivery.publish(c.component_id, canonical(body))
    with pytest.raises(RuntimeRegistryBlocked, match="LOADED_IDENTITY"):
        reader.read_online(c, db_for([row(initial, c)]))


def test_projection_changed_during_db_read_blocks(stores):
    store, reader, delivery = stores
    initial, c = plan("g1")
    activate(store, initial)
    db = db_for([row(initial, c)])

    def changed(_sql):
        delivery.publish(c.component_id, canonical({
            "schema": 1, "component": c.component_id, "state": "BLOCKED",
        }))
        return db.execute.return_value

    db.execute.side_effect = changed
    with pytest.raises(RuntimeRegistryBlocked, match="SELECTED_DRIFT"):
        reader.read_online(c, db)


def test_fixed_local_connection_requires_scram_and_exact_component_secret(monkeypatch):
    import psycopg

    from bybit_workbench.component_registry_runtime import ROOT

    c = ComponentRelease("ENTRY_MAIN", "main", "a"*40, "b"*64, "c"*64)
    reader = RuntimeReceiptReader(ROOT, owner_uid=0, reader_gid=107)
    for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(psycopg.pq, "version", lambda: 160015)
    connect = MagicMock()
    db = connect.return_value.__enter__.return_value
    db.info.host, db.info.port = "/var/run/postgresql", 5432
    db.pgconn.used_password = True
    db.execute.return_value.fetchone.return_value = (True, False, 160015)
    monkeypatch.setattr(psycopg, "connect", connect)
    proof = Mock()
    read = Mock(return_value=proof)
    monkeypatch.setattr(reader, "read_online", read)
    secret = Mock(return_value="fixture-only-secret-" + "x"*32)
    assert reader.read_authenticated_local(c, approved_password=secret) is proof
    secret.assert_called_once_with(reader_role("ENTRY_MAIN"))
    assert connect.call_args.kwargs["require_auth"] == "scram-sha-256"
    assert connect.call_args.kwargs["host"] == "/var/run/postgresql"
    assert connect.call_args.kwargs["dbname"] == "cripta"
    assert connect.call_args.kwargs["user"] == reader_role("ENTRY_MAIN")
    db.rollback.assert_called_once()
    read.assert_called_once_with(c, db)
    db.pgconn.used_password = False
    with pytest.raises(RuntimeRegistryBlocked, match="AUTH_DB_IDENTITY"):
        reader.read_authenticated_local(c, approved_password=secret)
    assert read.call_count == 1


def test_local_auth_failure_cannot_fallback_or_disclose_driver_diagnostics(monkeypatch):
    import psycopg

    from bybit_workbench.component_registry_runtime import ROOT

    c = ComponentRelease("ENTRY_MAIN", "main", "a"*40, "b"*64, "c"*64)
    reader = RuntimeReceiptReader(ROOT, owner_uid=0, reader_gid=107)
    for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(psycopg.pq, "version", lambda: 160015)
    connect = Mock(side_effect=psycopg.OperationalError("sensitive diagnostic"))
    monkeypatch.setattr(psycopg, "connect", connect)
    offline = Mock()
    monkeypatch.setattr(reader, "read_sealed_for_health", offline)
    with pytest.raises(RuntimeRegistryBlocked, match="REGISTRY_AUTH_OR_DB") as caught:
        reader.read_authenticated_local(c, approved_password=lambda _role: "x"*32)
    assert "sensitive diagnostic" not in str(caught.value)
    assert caught.value.__suppress_context__
    offline.assert_not_called()
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    with pytest.raises(RuntimeRegistryBlocked, match="AUTH_ENVIRONMENT"):
        reader.read_authenticated_local(c, approved_password=lambda _role: "x"*32)
    assert connect.call_count == 1

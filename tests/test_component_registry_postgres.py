"""Disposable PostgreSQL only: actual registry DDL, ACL, graph and transaction guards."""
from __future__ import annotations

import os

import pytest

DSN = os.environ.get("CRIPTA_TRADE_LIFECYCLE_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="explicit disposable PostgreSQL required")


@pytest.fixture
def admin():
    import psycopg

    with psycopg.connect(DSN) as conn:
        assert conn.info.dbname == "cripta_integration", "production database forbidden"
        assert conn.execute("SELECT current_user,session_user").fetchone() == (
            "postgres", "postgres",
        )
        try:
            yield conn
        finally:
            conn.rollback()


@pytest.fixture
def writer(admin):
    admin.execute("SET LOCAL ROLE cripta_component_registry_writer")
    assert admin.execute("SELECT current_user").fetchone() == (
        "cripta_component_registry_writer",
    )
    return admin


def seed_releases(db):
    for component, rev in (("provider", "a"), ("consumer", "b")):
        db.execute(
            "INSERT INTO component_registry.component_release "
            "(component_id,release_id,source_commit,artifact_digest,"
            "dependency_closure_digest,contract_manifest_digest) "
            "VALUES (%s,'v1',%s,%s,%s,%s)",
            (component, rev*40, rev*64, rev*64, rev*64),
        )
    db.execute(
        "INSERT INTO component_registry.component_contract "
        "(component_id,release_id,contract_key,direction,contract_id,contract_version,"
        "schema_behavior_digest) VALUES ('provider','v1','facts1','PROVIDES','facts','1.0.0',%s)",
        ("1"*64,),
    )
    db.execute(
        "INSERT INTO component_registry.component_contract "
        "(component_id,release_id,contract_key,direction,contract_id,minimum_version,"
        "maximum_exclusive,provider_component_id,schema_behavior_digest) "
        "VALUES ('consumer','v1','input','REQUIRES','facts','1.0.0','2.0.0','provider',%s)",
        ("1"*64,),
    )


def prepare(db, generation, previous=None):
    db.execute(
        "INSERT INTO component_registry.deployment_generation "
        "(generation_id,state,previous_generation_id) VALUES (%s,'PREPARED',%s)",
        (generation, previous),
    )
    for component in ("consumer", "provider"):
        db.execute(
            "INSERT INTO component_registry.deployment_generation_component "
            "(generation_id,component_id,release_id,installed_at,receipt_digest) "
            "VALUES (%s,%s,'v1',now(),%s)",
            (generation, component, "2"*64),
        )


def resolve(db, generation):
    db.execute(
        "INSERT INTO component_registry.compatibility_resolution "
        "(generation_id,consumer_component_id,consumer_release_id,requirement_id,"
        "provider_component_id,provider_release_id,provider_contract_key,resolution,reason) "
        "VALUES (%s,'consumer','v1','input','provider','v1','facts1',"
        "'COMPATIBLE','CONTRACT_MATCH')",
        (generation,),
    )


def activate(db, generation):
    db.execute(
        "UPDATE component_registry.deployment_generation "
        "SET state='ACTIVE',activated_at=now() WHERE generation_id=%s",
        (generation,),
    )


def supersede(db, generation):
    db.execute(
        "UPDATE component_registry.deployment_generation "
        "SET state='SUPERSEDED',superseded_at=now() WHERE generation_id=%s",
        (generation,),
    )


def active(db):
    return db.execute(
        "SELECT generation_id FROM component_registry.deployment_generation "
        "WHERE state='ACTIVE'"
    ).fetchall()


def test_actual_registry_acl(admin):
    import psycopg

    assert admin.execute(
        "SELECT rolcanlogin,rolsuper,rolcreaterole,rolinherit "
        "FROM pg_roles WHERE rolname='cripta_component_registry_writer'"
    ).fetchone() == (False, False, False, False)
    assert admin.execute(
        "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='component_registry'"
    ).fetchone() == ("postgres",)
    assert admin.execute(
        "SELECT pg_has_role('cripta','cripta_component_registry_writer','MEMBER'),"
        "has_schema_privilege('cripta','component_registry','USAGE'),"
        "has_schema_privilege('cripta','component_registry','CREATE')"
    ).fetchone() == (False, False, False)
    admin.execute("SET LOCAL ROLE cripta")
    for statement in (
        "SELECT * FROM component_registry.component_release",
        "DELETE FROM component_registry.component_release",
        "UPDATE component_registry.deployment_generation SET state='ACTIVE'",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute(statement)


def test_graph_activation_and_transaction_rollback(writer):
    import psycopg

    seed_releases(writer)
    prepare(writer, "g1")
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="GRAPH_UNRESOLVED"),
        writer.transaction(),
    ):
        activate(writer, "g1")
    resolve(writer, "g1")
    activate(writer, "g1")
    prepare(writer, "g2", "g1")
    resolve(writer, "g2")
    with pytest.raises(psycopg.errors.UniqueViolation), writer.transaction():
        activate(writer, "g2")
    assert active(writer) == [("g1",)]
    with pytest.raises(RuntimeError, match="simulated failure"), writer.transaction():
        supersede(writer, "g1")
        raise RuntimeError("simulated failure")
    assert active(writer) == [("g1",)]
    with writer.transaction():
        supersede(writer, "g1")
        activate(writer, "g2")
    assert active(writer) == [("g2",)]
    with pytest.raises(psycopg.errors.CheckViolation, match="TRANSITION"), writer.transaction():
        activate(writer, "g1")


def test_release_contract_event_immutability_and_prepared_scope(writer):
    import psycopg

    seed_releases(writer)
    prepare(writer, "g1")
    resolve(writer, "g1")
    activate(writer, "g1")
    writer.execute(
        "INSERT INTO component_registry.compatibility_event "
        "(event_id,generation_id,event_kind,evidence) VALUES ('e1','g1','ACTIVATE','{}')"
    )
    for statement in (
        "UPDATE component_registry.component_release SET source_commit=repeat('a',40)",
        "DELETE FROM component_registry.component_contract",
        "DELETE FROM component_registry.compatibility_event",
        "UPDATE component_registry.compatibility_resolution SET reason='forged'",
        "UPDATE component_registry.deployment_generation SET previous_generation_id=NULL",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), writer.transaction():
            writer.execute(statement)
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="RELEASE_ALREADY_SELECTED"),
        writer.transaction(),
    ):
        writer.execute(
            "INSERT INTO component_registry.component_contract "
            "(component_id,release_id,contract_key,direction,contract_id,contract_version,"
            "schema_behavior_digest) VALUES ('provider','v1','new','PROVIDES','other','1.0.0',%s)",
            ("3"*64,),
        )
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="GENERATION_NOT_PREPARED"),
        writer.transaction(),
    ):
        writer.execute(
            "INSERT INTO component_registry.deployment_generation_component "
            "(generation_id,component_id,release_id,installed_at,receipt_digest) "
            "VALUES ('g1','provider','v1',now(),%s)",
            ("2"*64,),
        )


def test_database_rejects_incompatible_provision(writer):
    import psycopg

    seed_releases(writer)
    writer.execute(
        "INSERT INTO component_registry.component_contract "
        "(component_id,release_id,contract_key,direction,contract_id,contract_version,"
        "schema_behavior_digest) VALUES ('provider','v1','wrong','PROVIDES','facts','2.0.0',%s)",
        ("2"*64,),
    )
    prepare(writer, "g1")
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="CONTRACT_MISMATCH"),
        writer.transaction(),
    ):
        writer.execute(
            "INSERT INTO component_registry.compatibility_resolution "
            "(generation_id,consumer_component_id,consumer_release_id,requirement_id,"
            "provider_component_id,provider_release_id,provider_contract_key,resolution,reason) "
            "VALUES ('g1','consumer','v1','input','provider','v1','wrong','COMPATIBLE','FORGED')"
        )
    assert writer.execute(
        "SELECT count(*) FROM component_registry.compatibility_resolution"
    ).fetchone() == (0,)


def test_committed_generation_cannot_be_left_without_active_graph(admin):
    """Exercise the actual COMMIT boundary, not a simulated Python exception."""
    import psycopg

    try:
        admin.execute("SET LOCAL ROLE cripta_component_registry_writer")
        seed_releases(admin)
        prepare(admin, "committed-g1")
        resolve(admin, "committed-g1")
        activate(admin, "committed-g1")
        admin.commit()

        admin.execute("SET LOCAL ROLE cripta_component_registry_writer")
        supersede(admin, "committed-g1")
        with pytest.raises(psycopg.errors.CheckViolation, match="ACTIVE_GRAPH_REQUIRED"):
            admin.commit()
        admin.rollback()
        assert active(admin) == [("committed-g1",)]

        admin.execute("SET LOCAL ROLE cripta_component_registry_writer")
        prepare(admin, "committed-g2", "committed-g1")
        resolve(admin, "committed-g2")
        supersede(admin, "committed-g1")
        activate(admin, "committed-g2")
        admin.commit()
        assert active(admin) == [("committed-g2",)]
    finally:
        admin.rollback()
        # The fixture asserts exact disposable database and postgres identity.
        # No production cleanup path; only the synthetic registry test rows.
        admin.execute(
            "TRUNCATE component_registry.compatibility_event,"
            "component_registry.compatibility_resolution,"
            "component_registry.deployment_generation_component,"
            "component_registry.deployment_generation,"
            "component_registry.component_contract,"
            "component_registry.component_release"
        )
        admin.commit()


def registry_plan(generation, previous=None, revision="a", rollback_of=None, admission=None):
    import importlib
    from datetime import UTC, datetime

    from bybit_workbench.component_compatibility_registry import (
        ActiveSelection,
        ComponentRelease,
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
    )

    build_plan = importlib.import_module("component_registry_writer").build_plan
    provider = ComponentRelease("provider", revision, revision*40, revision*64, revision*64)
    consumer = ComponentRelease("consumer", "b", "b"*40, "b"*64, "b"*64)
    first = ContractVersion.parse("1.0.0")
    end = ContractVersion.parse("2.0.0")
    return build_plan(
        generation_id=generation, previous_generation=previous, rollback_of=rollback_of,
        selected=tuple(ActiveSelection(generation, r, generation, r)
                       for r in (provider, consumer)),
        provided=(ProvidedContract("provider", revision, "facts", first, "1"*64),),
        required=(RequiredContract("consumer", "b", "input", "provider", "facts",
                                   ContractRange(first, end), "1"*64),),
        installed_at={r.component_id: datetime(2026, 12, 5, tzinfo=UTC)
                      for r in (provider, consumer)},
        admission=admission,
    )


@pytest.fixture
def registry_writer(admin, tmp_path):
    import os
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
    from component_registry_receipts import ReceiptDirectory
    from component_registry_writer import RegistryDatabase, RegistryWriter

    admin.commit()
    store = ReceiptDirectory(tmp_path, owner_uid=os.geteuid())
    try:
        yield RegistryWriter(RegistryDatabase(admin, expected_database="cripta_integration"), store)
    finally:
        admin.rollback()
        admin.execute(
            "TRUNCATE component_registry.compatibility_event,"
            "component_registry.compatibility_resolution,"
            "component_registry.deployment_generation_component,"
            "component_registry.deployment_generation,"
            "component_registry.component_contract,"
            "component_registry.component_release"
        )
        admin.commit()


def test_controller_writer_prepare_activate_and_exact_rollback(registry_writer):
    writer = registry_writer
    first = registry_plan("writer-g1")
    assert writer.prepare(first) == "PREPARED"
    assert writer.prepare(first) == "ALREADY_PREPARED"
    assert writer.receipts.active() is None
    writer.begin_activation(first)
    assert writer.activate(first, verified_physical_index=first.index) == "ACTIVATED"
    assert writer.receipts.active() == first.index
    second = registry_plan("writer-g2", "writer-g1", "c")
    assert writer.prepare(second) == "PREPARED"
    writer.begin_activation(second)
    assert writer.activate(second, verified_physical_index=second.index) == "ACTIVATED"
    rollback = registry_plan("writer-g3", "writer-g2", "a", rollback_of="writer-g2")
    assert writer.prepare(rollback) == "PREPARED"
    writer.begin_activation(rollback)
    assert writer.activate(rollback, verified_physical_index=rollback.index) == "ACTIVATED"
    assert writer.receipts.active() == rollback.index
    with writer.database._transaction() as db:
        assert active(db) == [("writer-g3",)]
        assert db.execute(
            "SELECT state FROM component_registry.deployment_generation "
            "WHERE generation_id='writer-g1'"
        ).fetchone() == ("SUPERSEDED",)
        assert db.execute(
            "SELECT count(*) FROM component_registry.compatibility_event"
        ).fetchone() == (6,)


def test_writer_recovers_before_and_after_commit(registry_writer, monkeypatch):
    writer = registry_writer
    first = registry_plan("writer-g1")
    writer.prepare(first)
    writer.begin_activation(first)
    writer.activate(first, verified_physical_index=first.index)
    second = registry_plan("writer-g2", "writer-g1", "c")
    writer.prepare(second)
    event = writer.database._event

    def fail_before(db, plan, kind, **kwargs):
        if kind == "ACTIVATE":
            raise RuntimeError("before commit")
        return event(db, plan, kind, **kwargs)

    monkeypatch.setattr(writer.database, "_event", fail_before)
    writer.begin_activation(second)
    with pytest.raises(RuntimeError, match="before commit"):
        writer.activate(second, verified_physical_index=second.index)
    assert writer.receipts.pending() is not None
    from component_registry_writer import RegistryWriteBlocked

    # DB rolled back but the candidate is still physically selected:
    # never clear the fence until the existing actuator restores the baseline.
    with pytest.raises(RegistryWriteBlocked, match="PHYSICAL_DB_DIVERGENCE"):
        writer.reconcile(verified_physical_index=second.index)
    assert writer.receipts.pending() is not None
    assert writer.reconcile(verified_physical_index=first.index) == "NOT_ACTIVATED"
    assert writer.receipts.active() == first.index
    monkeypatch.setattr(writer.database, "_event", event)

    reconcile = writer.reconcile

    def fail_after(**kwargs):
        raise RuntimeError("after commit")

    monkeypatch.setattr(writer, "reconcile", fail_after)
    writer.begin_activation(second)
    with pytest.raises(RuntimeError, match="after commit"):
        writer.activate(second, verified_physical_index=second.index)
    assert writer.receipts.pending() is not None
    assert writer.receipts.active() == first.index
    monkeypatch.setattr(writer, "reconcile", reconcile)
    assert writer.reconcile(verified_physical_index=second.index) == "ACTIVATED"
    assert writer.receipts.active() == second.index


def test_writer_rejects_stale_and_immutable_plan(registry_writer):
    from component_registry_writer import RegistryWriteBlocked

    writer = registry_writer
    first = registry_plan("writer-g1")
    writer.prepare(first)
    writer.begin_activation(first)
    writer.activate(first, verified_physical_index=first.index)
    with pytest.raises(RegistryWriteBlocked, match="PREVIOUS_SELECTION_DRIFT"):
        writer.prepare(registry_plan("writer-stale"))
    second = registry_plan("writer-g2", "writer-g1", "c")
    writer.prepare(second)
    from component_registry_receipts import ReceiptBlocked

    with pytest.raises(ReceiptBlocked, match="IMMUTABLE_DRIFT"):
        writer.prepare(registry_plan("writer-g2", "writer-g1", "d"))
    assert writer.receipts.active() == first.index


def test_writer_requires_fence_and_exact_physical_readback(registry_writer):
    from component_registry_writer import RegistryWriteBlocked

    writer = registry_writer
    first = registry_plan("writer-g1")
    writer.prepare(first)
    with pytest.raises(RegistryWriteBlocked, match="FENCE_REQUIRED"):
        writer.activate(first, verified_physical_index=first.index)
    writer.begin_activation(first)
    with pytest.raises(RegistryWriteBlocked, match="PHYSICAL_IDENTITY"):
        writer.activate(first, verified_physical_index=b"foreign")
    assert writer.receipts.pending() is not None
    assert writer.reconcile(verified_physical_index=None) == "NOT_ACTIVATED"
    writer.begin_activation(first)
    writer.activate(first, verified_physical_index=first.index)
    second = registry_plan("writer-g2", "writer-g1", "c")
    writer.prepare(second)
    writer.begin_activation(second)
    writer.activate(second, verified_physical_index=second.index)
    with pytest.raises(RegistryWriteBlocked, match="ROLLBACK_MEMBER_DRIFT"):
        writer.prepare(registry_plan("writer-g3", "writer-g2", "d", rollback_of="writer-g2"))


def test_fixed_peer_commits_and_transport_loss_reconciles(registry_writer):
    from component_registry_peer import RegistryPeer, serve_request

    writer = registry_writer
    database = writer.database
    first = registry_plan("peer-g1")
    writer.database = RegistryPeer(lambda raw: serve_request(raw, database))
    writer.prepare(first)
    writer.begin_activation(first)
    assert writer.activate(first, verified_physical_index=first.index) == "ACTIVATED"
    second = registry_plan("peer-g2", "peer-g1", "c")
    writer.prepare(second)
    writer.begin_activation(second)

    def lost_response(raw):
        result = serve_request(raw, database)
        if b'"op":"ACTIVATE"' in raw:
            raise RuntimeError("transport lost after commit")
        return result

    writer.database = RegistryPeer(lost_response)
    with pytest.raises(RuntimeError, match="transport lost"):
        writer.activate(second, verified_physical_index=second.index)
    assert writer.receipts.pending() is not None
    assert writer.receipts.active() == first.index
    writer.database = RegistryPeer(lambda raw: serve_request(raw, database))
    assert writer.reconcile(verified_physical_index=second.index) == "ACTIVATED"
    assert writer.receipts.active() == second.index


def test_writer_requires_delivered_fence_before_commit(registry_writer):
    import json
    import os

    from component_registry_receipts import ReceiptBlocked, RuntimeReceiptDirectory

    writer = registry_writer
    root = writer.receipts.root / "runtime-projection"
    root.mkdir(mode=0o750)
    root.chmod(0o750)
    delivery = RuntimeReceiptDirectory(root, owner_uid=os.geteuid(), reader_gid=os.getegid())
    writer.receipts.delivery = delivery
    first = registry_plan("delivery-g1")
    writer.prepare(first)
    writer.begin_activation(first)
    assert writer.activate(first, verified_physical_index=first.index) == "ACTIVATED"
    old = json.loads(first.index)["members"]["consumer"]["release"]
    assert delivery.read_component("consumer", old, db_member=None, db_unavailable=True)[
        "control_plane"] == "DEGRADED_DB_UNAVAILABLE"

    second = registry_plan("delivery-g2", "delivery-g1", "c")
    writer.prepare(second)
    writer.begin_activation(second)
    with pytest.raises(ReceiptBlocked, match="TRANSITION_AFFECTED"):
        delivery.read_component("consumer", old, db_member=None, db_unavailable=True)
    (root / delivery._name("consumer")).unlink()
    with pytest.raises(ReceiptBlocked, match="DELIVERY_FENCE_INCOMPLETE"):
        writer.activate(second, verified_physical_index=second.index)
    assert writer.receipts.pending() is not None
    with writer.database._transaction() as db:
        assert active(db) == [("delivery-g1",)]
        assert db.execute(
            "SELECT state FROM component_registry.deployment_generation "
            "WHERE generation_id='delivery-g2'"
        ).fetchone() == ("PREPARED",)
    assert writer.reconcile(verified_physical_index=first.index) == "NOT_ACTIVATED"
    writer.begin_activation(second)
    assert writer.activate(second, verified_physical_index=second.index) == "ACTIVATED"
    assert writer.receipts.pending() is None
    member = {"generation_id": "delivery-g2", **json.loads(second.index)["members"]["consumer"]}
    assert delivery.read_component("consumer", old, db_member=member)[
        "control_plane"] == "VERIFIED_DB_SELECTION"


def test_runtime_reader_is_bound_to_authenticated_component(admin):
    import psycopg

    seed_releases(admin)
    prepare(admin, "reader-g1")
    resolve(admin, "reader-g1")
    activate(admin, "reader-g1")
    prepare(admin, "reader-g2", "reader-g1")
    resolve(admin, "reader-g2")
    for role, component in (
        ("cripta_test_reader_consumer", "consumer"),
        ("cripta_test_reader_provider", "provider"),
        ("cripta_test_reader_unbound", None),
    ):
        # Fixed disposable test roles; all changes roll back with the fixture.
        admin.execute(psycopg.sql.SQL("CREATE ROLE {} LOGIN INHERIT").format(
            psycopg.sql.Identifier(role)
        ))
        admin.execute(psycopg.sql.SQL(
            "GRANT cripta_component_registry_reader TO {}"
        ).format(psycopg.sql.Identifier(role)))
        if component is not None:
            admin.execute(
                "INSERT INTO component_registry.runtime_reader_binding "
                "(reader_role,reader_name,component_id) "
                "SELECT oid,rolname,%s FROM pg_roles WHERE rolname=%s",
                (component, role),
            )

    assert admin.execute(
        "SELECT has_schema_privilege('cripta','component_registry','USAGE'),"
        "pg_has_role('cripta','cripta_component_registry_reader','MEMBER'),"
        "has_table_privilege('cripta_component_registry_writer',"
        "'component_registry.runtime_reader_binding','INSERT')"
    ).fetchone() == (False, False, False)
    for role, component in (
        ("cripta_test_reader_consumer", "consumer"),
        ("cripta_test_reader_provider", "provider"),
        ("cripta_test_reader_unbound", None),
    ):
        admin.execute(psycopg.sql.SQL("SET SESSION AUTHORIZATION {}").format(
            psycopg.sql.Identifier(role)
        ))
        try:
            rows = admin.execute(
                "SELECT generation_id,component_id,release_id,receipt_digest "
                "FROM component_registry.runtime_selected_member"
            ).fetchall()
            assert rows == ([("reader-g1", component, "v1", "2"*64)]
                            if component is not None else [])
            assert admin.execute(
                "SELECT component_id FROM component_registry.runtime_selected_member "
                "WHERE component_id <> %s", (component or "",),
            ).fetchall() == []
            for statement in (
                "SELECT * FROM component_registry.runtime_reader_binding",
                "SELECT * FROM component_registry.component_release",
                "SELECT * FROM component_registry.compatibility_resolution",
                "SELECT * FROM component_registry.compatibility_event",
                "INSERT INTO component_registry.runtime_reader_binding "
                "VALUES (0,'foreign','provider')",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
                    admin.execute(statement)
            assert admin.execute(
                "SELECT has_table_privilege(current_user,"
                "'component_registry.runtime_selected_member','SELECT'),"
                "has_table_privilege(current_user,"
                "'component_registry.runtime_selected_member','INSERT'),"
                "has_table_privilege(current_user,"
                "'component_registry.runtime_selected_member','UPDATE'),"
                "has_table_privilege(current_user,"
                "'component_registry.runtime_selected_member','DELETE')"
            ).fetchone() == (True, False, False, False)
            # A joined view rejects DELETE as non-updatable before ACL checking.
            with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), admin.transaction():
                admin.execute("DELETE FROM component_registry.runtime_selected_member")
            admin.execute("SET ROLE cripta_component_registry_reader")
            assert admin.execute(
                "SELECT * FROM component_registry.runtime_selected_member"
            ).fetchall() == []
            admin.execute("RESET ROLE")
        finally:
            admin.execute("RESET SESSION AUTHORIZATION")

    supersede(admin, "reader-g1")
    activate(admin, "reader-g2")
    admin.execute("SET SESSION AUTHORIZATION cripta_test_reader_consumer")
    try:
        assert admin.execute(
            "SELECT generation_id,component_id FROM component_registry.runtime_selected_member"
        ).fetchall() == [("reader-g2", "consumer")]
    finally:
        admin.execute("RESET SESSION AUTHORIZATION")


def test_initial_backfill_transaction_rebuilds_physical_index(registry_writer):
    from datetime import UTC, datetime

    from component_registry_backfill import (
        BackfillBlocked,
        PhysicalMember,
        ProcessIdentity,
        build_initial_plan,
        physical_index,
    )

    from bybit_workbench.component_compatibility_registry import (
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
    )

    at = datetime(2026, 12, 8, tzinfo=UTC)
    p = PhysicalMember("provider", "a"*40, "b"*64, "c"*64, at, "d"*64,
                       (ProcessIdentity("provider.service", 100, "1000"),))
    c = PhysicalMember("consumer", "e"*40, "f"*64, "c"*64, at, "1"*64,
                       (ProcessIdentity("consumer.service", 101, "1001"),))
    provider, consumer = p.release(), c.release()
    first = ContractVersion.parse("1.0.0")
    lane = ("consumer", "market")
    kwargs = dict(
        generation_id="backfill-initial", inventory=(p, c),
        provided=(ProvidedContract(provider.component_id, provider.release_id,
                                   "facts", first, "2"*64),),
        required=(RequiredContract(consumer.component_id, consumer.release_id,
                                   "market", provider.component_id, "facts",
                                   ContractRange(first, ContractVersion.parse("2.0.0")),
                                   "2"*64),),
        reviewed_lanes=frozenset({lane}),
    )
    with pytest.raises(BackfillBlocked, match="SHADOW_DIVERGENCE"):
        build_initial_plan(**kwargs, legacy={lane: "BLOCKED_INPUT_CONTRACT"})
    assert registry_writer.database.observe("backfill-initial").active is None
    plan = build_initial_plan(**kwargs, legacy={lane: "COMPATIBLE"})
    index = physical_index(plan, (p, c))
    assert registry_writer.prepare(plan) == "PREPARED"
    registry_writer.begin_activation(plan)
    assert registry_writer.activate(plan, verified_physical_index=index) == "ACTIVATED"
    assert registry_writer.database.observe(plan.generation_id).active == index


def test_scoped_runtime_reader_actual_authenticated_session(registry_writer, tmp_path):
    """Real login, selected receipt and ACL; no SET SESSION AUTH as proof."""
    import secrets
    from datetime import UTC, datetime

    import psycopg
    from component_registry_receipts import ReceiptDirectory, RuntimeReceiptDirectory
    from component_registry_writer import build_plan
    from psycopg import sql

    from bybit_workbench.component_compatibility_registry import ActiveSelection, ComponentRelease
    from bybit_workbench.component_registry_runtime import (
        RuntimeReceiptReader,
        RuntimeRegistryBlocked,
        reader_role,
    )
    from bybit_workbench.p90_component_contracts import R06_CHECKPOINT, r06_checkpoint_requirement
    from bybit_workbench.p90_r06_directed_input import DirectedCheckpointInput

    admin = registry_writer.database.db
    role = reader_role("ENTRY_MAIN")
    password = secrets.token_urlsafe(32)
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="READER_COMPONENT_SCOPE"), (
            admin.transaction()
        ):
            admin.execute("SELECT component_registry.provision_runtime_reader('cripta')")
        with admin.transaction():
            admin.execute("SET LOCAL ROLE cripta_component_registry_writer")
            with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
                admin.execute("SELECT component_registry.provision_runtime_reader('ENTRY_MAIN')")
        with admin.transaction():
            for _ in range(2):
                assert admin.execute(
                    "SELECT component_registry.provision_runtime_reader(%s)", ("ENTRY_MAIN",),
                ).fetchone() == (role,)
            assert admin.execute(
                "SELECT rolcanlogin,rolsuper,rolcreaterole,rolbypassrls FROM pg_roles "
                "WHERE rolname=%s", (role,),
            ).fetchone() == (False, False, False, False)
            assert admin.execute(
                "SELECT pg_has_role('cripta',%s,'MEMBER')", (role,),
            ).fetchone() == (False,)
            # Disposable CI role only. Production auth remains a separate gate.
            admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password),
            ))
        g = "authenticated-runtime-reader"
        c = ComponentRelease("ENTRY_MAIN", "main", "a"*40, "a"*64, "b"*64)
        p = ComponentRelease("ENTRY_OBSERVER", "observer", "c"*40, "c"*64, "b"*64)
        selected = tuple(ActiveSelection(g, r, g, r) for r in (c, p))
        req = r06_checkpoint_requirement(c)
        plan = build_plan(
            generation_id=g, previous_generation=None, selected=selected,
            provided=(R06_CHECKPOINT.provides(p),), required=(req,),
            installed_at={r.component_id: datetime(2026, 12, 8, tzinfo=UTC) for r in (c, p)},
        )
        delivery_root = tmp_path / "runtime-delivery"
        delivery_root.mkdir(mode=0o750)
        delivery_root.chmod(0o750)
        control_root = tmp_path / "control"
        control_root.mkdir(mode=0o700)
        registry_writer.receipts = ReceiptDirectory(
            control_root, owner_uid=os.geteuid(),
            delivery=RuntimeReceiptDirectory(
                delivery_root, owner_uid=os.geteuid(), reader_gid=os.getegid(),
            ),
        )
        registry_writer.prepare(plan)
        registry_writer.begin_activation(plan)
        assert registry_writer.activate(plan, verified_physical_index=plan.index) == "ACTIVATED"
        reader = RuntimeReceiptReader(
            delivery_root, owner_uid=os.geteuid(), reader_gid=os.getegid(),
            expected_database="cripta_integration",
        )
        assert DSN is not None
        # A connection with a user argument alone does not prove authentication:
        # require actual SCRAM and independently exercise a wrong password.
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(DSN, user=role, password=secrets.token_urlsafe(32),
                            require_auth="scram-sha-256", connect_timeout=5)
        with psycopg.connect(
            DSN, user=role, password=password, require_auth="scram-sha-256",
        ) as db:
            assert db.pgconn.used_password
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            assert db.execute("SELECT current_user,session_user").fetchone() == (role, role)
            proof = reader.read_online(c, db)
            assert proof.resolve(req).provider == p
            assert DirectedCheckpointInput.from_online_selection(proof).consumer == c
            assert db.execute(
                "SELECT component_id FROM component_registry.runtime_selected_member"
            ).fetchall() == [("ENTRY_MAIN",)]
            with pytest.raises(RuntimeRegistryBlocked, match="DB_ACTOR"):
                reader.read_online(p, db)
            for statement in (
                "SELECT * FROM component_registry.component_release",
                "SELECT * FROM component_registry.runtime_reader_binding",
                "SET ROLE cripta_component_registry_reader",
                "SELECT component_registry.provision_runtime_reader('ENTRY_SUB')",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                    db.execute(statement)
            with pytest.raises(RuntimeRegistryBlocked, match="ONLINE_SELECTION_REQUIRED"):
                DirectedCheckpointInput.from_online_selection(reader.read_sealed_for_health(c))
            db.rollback()
    finally:
        admin.rollback()
        with admin.transaction():
            admin.execute(
                "DELETE FROM component_registry.runtime_reader_binding WHERE reader_name=%s",
                (role,),
            )
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("fault", ["none", "prepare-response", "before-commit", "after-commit"])
def test_initial_controller_transaction_real_pg(registry_writer, monkeypatch, fault):
    """Initial graph selection never treats existing physical owners as absent."""
    from datetime import UTC, datetime

    from component_dependency_closure import DependencyRegistryWriter
    from component_registry_backfill import (
        BackfillBlocked,
        InitialContractEvidence,
        PhysicalMember,
        ProcessIdentity,
        activate_initial_registry,
        inventory_digest,
    )
    from component_registry_writer import RegistryWriteBlocked

    from bybit_workbench.component_compatibility_registry import (
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
    )

    writer = registry_writer
    adapter = DependencyRegistryWriter(writer, writer.receipts.root, owner_uid=os.geteuid())
    at = datetime(2026, 12, 8, tzinfo=UTC)
    p = PhysicalMember("provider", "a"*40, "b"*64, "c"*64, at, "d"*64,
                       (ProcessIdentity("provider.service", 100, "1000"),))
    c = PhysicalMember("consumer", "e"*40, "f"*64, "c"*64, at, "1"*64,
                       (ProcessIdentity("consumer.service", 101, "1001"),))
    members = (p, c)
    v = ContractVersion.parse("1.0.0")
    lane = ("consumer", "market")
    calls = []
    physical = []

    def loaded(index, pids):
        assert pids == {"consumer": (101,), "provider": (100,)}
        physical.append(index)

    monkeypatch.setattr(adapter, "_roots", lambda index: {})
    monkeypatch.setattr(adapter, "_loaded", loaded)

    def attest(inventory):
        calls.append("attest")
        return InitialContractEvidence(
            inventory_digest(inventory),
            (ProvidedContract("provider", p.release().release_id, "facts", v, "2"*64),),
            (RequiredContract("consumer", c.release().release_id, "market", "provider", "facts",
                              ContractRange(v, ContractVersion.parse("2.0.0")), "2"*64),),
            frozenset({lane}), {lane: "COMPATIBLE"},
        )

    def run(collect=lambda: members, attestor=attest):
        return activate_initial_registry(
            adapter=adapter, generation_id="initial-controller",
            collect=collect, attest=attestor, source_check=lambda: None,
            expected_components=frozenset({"consumer", "provider"}), expected_processes=2,
        )

    prepare, activate = writer.database.prepare, writer.database.activate
    if fault == "prepare-response":
        def lost_prepare(plan, previous):
            prepare(plan, previous)
            raise RuntimeError("lost prepare response")

        monkeypatch.setattr(writer.database, "prepare", lost_prepare)
        with pytest.raises(RuntimeError, match="lost prepare"):
            run()
        assert writer.receipts.pending() is None
        assert writer.database.observe("initial-controller").candidate == ("PREPARED", None, None)

        def no_prepare(*args):
            pytest.fail("observed PREPARED must not replay prepare")

        monkeypatch.setattr(writer.database, "prepare", no_prepare)
    elif fault in ("before-commit", "after-commit"):
        def lost_activation(plan, previous):
            if fault == "after-commit":
                activate(plan, previous)
            raise RuntimeError("lost activation response")

        monkeypatch.setattr(writer.database, "activate", lost_activation)
        with pytest.raises(RuntimeError, match="lost activation"):
            run()
        assert writer.receipts.pending() is not None
        assert writer.receipts.active() is None
        from dataclasses import replace

        with pytest.raises(BackfillBlocked, match="INITIAL_PHYSICAL_RELEASE"):
            run(collect=lambda: (p, replace(c, artifact_digest="0"*64)))
        assert writer.receipts.pending() is not None
        with pytest.raises(RegistryWriteBlocked, match="INITIAL_PHYSICAL_IDENTITY"):
            writer.reconcile_initial(verified_physical_index=b"wrong")
        assert writer.receipts.pending() is not None

        def no_attest(_inventory):
            pytest.fail("reconciliation must not rerun admission")

        def no_activate(*args):
            pytest.fail("reconciliation must not replay activation")

        monkeypatch.setattr(writer.database, "activate", no_activate)
        result = run(attestor=no_attest)
        assert result == ("ACTIVATED" if fault == "after-commit" else "NOT_ACTIVATED")
        assert writer.receipts.pending() is None
        if fault == "before-commit":
            assert writer.receipts.active() is None
            assert writer.database.observe("initial-controller").active is None
            monkeypatch.setattr(writer.database, "activate", activate)
        else:
            assert writer.receipts.active() is not None
            assert run(attestor=no_attest) == "ALREADY_ACTIVATED"
            assert calls == ["attest"]
            return

    assert run() == "ACTIVATED"
    assert writer.receipts.pending() is None
    assert writer.receipts.active() == physical[-1]
    assert run() == "ALREADY_ACTIVATED"
    with writer.database._transaction() as db:
        assert active(db) == [("initial-controller",)]
        assert db.execute(
            "SELECT count(*) FROM component_registry.compatibility_event"
        ).fetchone() == (2,)


def test_initial_controller_rejects_missing_shadow_before_any_write(registry_writer):
    from datetime import UTC, datetime
    from unittest.mock import Mock

    from component_registry_backfill import (
        BackfillBlocked,
        InitialContractEvidence,
        PhysicalMember,
        ProcessIdentity,
        activate_initial_registry,
        inventory_digest,
    )

    m = PhysicalMember("consumer", "a"*40, "b"*64, "c"*64,
                       datetime(2026, 12, 8, tzinfo=UTC), "d"*64,
                       (ProcessIdentity("consumer.service", 100, "1000"),))
    adapter = Mock()
    adapter._writer = registry_writer
    with pytest.raises(BackfillBlocked, match="SHADOW_COVERAGE"):
        activate_initial_registry(
            adapter=adapter, generation_id="incomplete-initial",
            collect=lambda: (m,),
            attest=lambda rows: InitialContractEvidence(inventory_digest(rows), (), (),
                                                         frozenset(), {}),
            source_check=lambda: None, expected_components=frozenset({"consumer"}),
            expected_processes=1,
        )
    adapter.prepare.assert_not_called()
    adapter.begin_activation.assert_not_called()
    adapter.activate.assert_not_called()
    assert registry_writer.database.observe("incomplete-initial").candidate is None
    assert registry_writer.receipts.pending() is None
    assert registry_writer.receipts.active() is None



def test_remaining_entry_actual_historical_publisher_and_private_queue_pg16(admin, monkeypatch):
    """Execute original provider/consumer SQL in isolated temporary PG tables."""
    from dataclasses import replace
    from datetime import timedelta

    from psycopg.rows import dict_row
    from test_component_registry_remaining_endpoints import legacy_entry_publish, private_queue_sql
    from test_universal_entry_execution_bridge import NOW, _bundle, _request

    from bybit_workbench.universal_entry.execution_bridge import prepare_runtime_entry_command
    from operations.connectivity import universal_entry_consumer

    assert admin.info.server_version // 10000 == 16
    admin.execute("""CREATE TEMP TABLE remaining_commands (
        command_id text PRIMARY KEY, command_type text, symbol text, payload_json text,
        state text, requested_at_epoch_ms bigint, strategy_execution_binding_id text,
        execution_leg text, trading_account_id text, identity_status text) ON COMMIT DROP""")
    admin.execute("""CREATE TEMP TABLE remaining_dispatches (
        dispatch_id text, execution_request_id text PRIMARY KEY, command_id text,
        state text, reason text, strategy_attempt_id text, entry_decision_id text, signal_id text,
        strategy_id text, strategy_version text, strategy_config_fingerprint text,
        entry_plan_fingerprint text, exit_plan_fingerprint text, payload jsonb,
        capital_reservation_id text, exchange_position_slot_claim_id text,
        position_mode_state_ref text) ON COMMIT DROP""")
    admin.execute("""CREATE TEMP TABLE remaining_capital (
        reservation_id text PRIMARY KEY, state text, state_reason text,
        pre_dispatch_expires_at timestamptz) ON COMMIT DROP""")
    tables = {
        "runtime.trade_commands": "pg_temp.remaining_commands",
        "strategy_entry.execution_dispatches": "pg_temp.remaining_dispatches",
        "runtime.capital_reservations": "pg_temp.remaining_capital",
    }

    class DB:
        def execute(self, sql, params=()):
            for original, target in tables.items():
                sql = sql.replace(original, target)
            cursor = admin.cursor(row_factory=dict_row)
            return cursor.execute(sql, params)

    db = DB()
    states = []
    monkeypatch.setattr(universal_entry_consumer, "_record_request_state",
                        lambda _db, request, **kw: states.append(
                            (request.execution_request_id, kw["state"])))
    publish = legacy_entry_publish()
    queue = private_queue_sql()
    prepared = []
    for index in (1, 2):
        account = "ta-" + str(index) * 32
        req = replace(_request(), trading_account_id=account,
                      execution_request_id=f"request-{index}",
                      strategy_execution_binding_id=f"binding-{index}",
                      capital_reservation_id=f"capital-{index}",
                      exchange_position_slot_claim_id=f"slot-{index}")
        command = prepare_runtime_entry_command(req, _bundle(), now=NOW + timedelta(seconds=1))
        admin.execute("INSERT INTO remaining_capital VALUES (%s,'RESERVED',NULL,NULL)",
                      (command.capital_reservation_id,))
        publish(db, command, now=NOW + timedelta(seconds=1))
        prepared.append(command)
    assert len(states) == 2
    assert admin.execute("SELECT count(*) FROM remaining_dispatches").fetchone() == (2,)
    assert admin.execute(
        "SELECT count(*) FROM remaining_capital WHERE state='DISPATCHED'",
    ).fetchone() == (2,)
    admin.execute("""INSERT INTO remaining_commands
        (command_id,command_type,symbol,payload_json,state,requested_at_epoch_ms,
         trading_account_id,identity_status) VALUES
        ('web-foreign','entry','UNIUSDT','{}','queued',0,'foreign','PROVEN'),
        ('web-unknown','entry','UNIUSDT','{}','queued',0,%s,'LEGACY_UNKNOWN')""",
        (prepared[0].trading_account_id,))
    for command in prepared:
        selected = db.execute(queue, (command.trading_account_id,)).fetchone()
        assert selected["command_id"] == command.command_id
        assert selected["command_type"] == "entry"
    # Same command id with conflicting identity must not dispatch or reserve.
    with pytest.raises(RuntimeError, match="collision"), admin.transaction():
        publish(db, replace(prepared[0], trading_account_id=prepared[1].trading_account_id),
                now=NOW + timedelta(seconds=1))
    assert admin.execute("SELECT count(*) FROM remaining_dispatches").fetchone() == (2,)
    # Failure after queue insertion must roll back the entire source transaction.
    expired = replace(prepared[0], command_id="expired-fixture",
                      execution_request_id="expired-fixture", capital_reservation_id="expired")
    admin.execute("INSERT INTO remaining_capital VALUES ('expired','RESERVED',NULL,"
                  "clock_timestamp()-interval '1 second')")
    with pytest.raises(RuntimeError, match="expired"), admin.transaction():
        publish(db, expired, now=NOW + timedelta(seconds=1))
    assert admin.execute("SELECT count(*) FROM remaining_commands WHERE "
                         "command_id='expired-fixture'").fetchone() == (0,)
    assert admin.execute("SELECT count(*) FROM remaining_dispatches").fetchone() == (2,)
    assert len(states) == 2


def test_remaining_live_snapshot_sql_on_disposable_schema(admin):
    """Check fixed production-reader SQL against the actual CI migration schema."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
    from component_registry_remaining_live import _TABLES, _sample, inspect_schema

    result = inspect_schema(admin)
    assert set(result["relations"]) == set(_TABLES)
    sample = _sample(admin, "registry-fixture-no-strategy", "ta-" + "e" * 32)
    assert sample == {"entry_samples": 0, "exit_samples": 0, "open_or_reconcile": 0}


def observer_registry_plan(generation, previous=None, consumer_revision="b"):
    import importlib
    from datetime import UTC, datetime

    from bybit_workbench.component_compatibility_registry import (
        ActiveSelection,
        ComponentRelease,
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
    )

    build_plan = importlib.import_module("component_registry_writer").build_plan
    provider = ComponentRelease("provider", "a", "a"*40, "a"*64, "a"*64)
    consumer = ComponentRelease("ENTRY_OBSERVER", consumer_revision, consumer_revision*40,
                                consumer_revision*64, "b"*64)
    first = ContractVersion.parse("1.0.0")
    end = ContractVersion.parse("2.0.0")
    return build_plan(
        generation_id=generation, previous_generation=previous,
        selected=tuple(ActiveSelection(generation, r, generation, r)
                       for r in (provider, consumer)),
        provided=(ProvidedContract("provider", "a", "facts", first, "1"*64),),
        required=(RequiredContract("ENTRY_OBSERVER", consumer_revision, "input",
                                   "provider", "facts",
                                   ContractRange(first, end), "1"*64),),
        installed_at={r.component_id: datetime(2026, 12, 5, tzinfo=UTC)
                      for r in (provider, consumer)},
    )


def test_observer_handoff_uses_real_precommit_registry_receipts(registry_writer):
    from component_registry_writer import RegistryWriteBlocked

    writer = registry_writer
    old = observer_registry_plan("observer-g1")
    writer.prepare(old)
    writer.begin_activation(old)
    assert writer.activate(old, verified_physical_index=old.index) == "ACTIVATED"
    plan = observer_registry_plan("observer-g2", "observer-g1", "c")
    writer.prepare(plan)
    args = dict(expected_request_sha256="1"*64, request_sha256="1"*64,
                component="ENTRY_OBSERVER", direction="FORWARD",
                previous="b"*40, target="c"*40,
                previous_manifest_sha256="b"*64, target_manifest_sha256="c"*64)

    def admit(**changes):
        return writer.observer_cutover_admission(plan, **{**args, **changes})

    with pytest.raises(RegistryWriteBlocked, match="OBSERVER_ADMISSION_FENCE"):
        admit()
    writer.begin_activation(plan)
    fence = writer.receipts.pending()
    forward = admit()
    reverse = admit(direction="ROLLBACK", previous="c"*40, target="b"*40,
                    previous_manifest_sha256="c"*64, target_manifest_sha256="b"*64)
    assert forward["previous_generation"] == reverse["target_generation"] == "observer-g1"
    assert forward["target_generation"] == reverse["previous_generation"] == "observer-g2"
    assert forward["previous_receipt_sha256"] == reverse["target_receipt_sha256"]
    assert forward["target_receipt_sha256"] == reverse["previous_receipt_sha256"]
    for patch, reason in (
        ({"request_sha256": "2"*64}, "SCOPE"),
        ({"component": "provider"}, "SCOPE"),
        ({"target_manifest_sha256": "d"*64}, "ARTIFACT"),
        ({"direction": "ROLLBACK"}, "ARTIFACT"),
    ):
        with pytest.raises(RegistryWriteBlocked, match="OBSERVER_ADMISSION_" + reason):
            admit(**patch)
    assert writer.receipts.pending() == fence and writer.receipts.active() == old.index
    assert writer.database.observe(plan.generation_id).candidate[0] == "PREPARED"
    assert writer.reconcile(verified_physical_index=old.index) == "NOT_ACTIVATED"
    with pytest.raises(RegistryWriteBlocked, match="OBSERVER_ADMISSION_FENCE"):
        admit()
    assert writer.receipts.active() == old.index
    print("OBSERVER_PRECOMMIT_DIRECTED_RECEIPTS_PG16=PASS", flush=True)

@pytest.mark.parametrize("boundary", [
    "accepted", "rollback", "lost_prepare", "lost_fence", "lost_physical",
    "lost_commit", "lost_terminal", "before_commit", "foreign_fence", "partial_fence",
])
def test_durable_registry_activation_reentry_pg16(registry_writer, tmp_path, monkeypatch, boundary):
    """Actual PG transactions and receipt files; only process proof is synthetic."""
    from pathlib import Path

    from component_dependency_closure import DependencyRegistryWriter
    from component_registry_receipts import ReceiptBlocked, RuntimeReceiptDirectory
    from component_registry_writer import RegistryWriteBlocked

    writer = registry_writer
    runtime = None
    if boundary == "partial_fence":
        root = tmp_path / "runtime-projection"
        root.mkdir(mode=0o750)
        root.chmod(0o750)
        runtime = RuntimeReceiptDirectory(root, owner_uid=os.geteuid(), reader_gid=os.getegid())
        writer.receipts.delivery = runtime
    old = observer_registry_plan("durable-g1")
    plan = observer_registry_plan("durable-g2", "durable-g1", "c")
    writer.prepare(old)
    writer.begin_activation(old)
    writer.activate(old, verified_physical_index=old.index)
    adapter = DependencyRegistryWriter(writer, Path("/unused"))
    monkeypatch.setattr(adapter, "_roots", lambda _: {})
    monkeypatch.setattr(adapter, "_loaded", lambda index, pids: None)
    state = {"index": old.index, "actuated": False}
    calls = []
    pids = {"provider": (12,), "ENTRY_OBSERVER": (13,)}
    key = "a"*64

    def readback():
        return state["index"], pids

    scope = {
        "component": "ENTRY_OBSERVER", "baseline_commit": "b"*40,
        "source_commit": "c"*40, "prior_manifest_sha256": "b"*64,
        "manifest_sha256": "c"*64, "dependency_digest": "b"*64,
    }

    def run():
        saved = adapter.saved_transition(key, scope)
        if saved is not None:
            assert saved == (plan, old.index)
        return adapter.transition_activation(saved[0] if saved else plan, readback).run(
            request_sha256=key, scope=scope, source_check=lambda: None, actuate=actuate,
        )

    def actuate(tx):
        proof = tx.observer_admission(key)(
            request_sha256=key, component="ENTRY_OBSERVER", direction="FORWARD",
            previous="b"*40, target="c"*40,
            previous_manifest_sha256="b"*64, target_manifest_sha256="c"*64,
        )
        assert proof["target_generation"] == plan.generation_id
        if state["actuated"]:
            return "COMPONENT_ALREADY_ACCEPTED"
        calls.append("physical")
        state["actuated"] = True
        if boundary == "rollback":
            return "COMPONENT_GENERATION_ROLLED_BACK"
        state["index"] = plan.index
        if boundary == "lost_physical":
            raise OSError("lost physical")
        return "COMPONENT_RUNTIME_ACCEPTED"

    original_prepare = writer.database.prepare
    original_begin = writer.receipts.begin
    original_activate = writer.database.activate
    original_record = writer.receipts.record_transition_phase
    original_reconcile = writer.reconcile
    if runtime is not None:
        original_publish = runtime.publish

        def publish(component, raw):
            if component == "provider":
                raise OSError("partial delivery fence")
            original_publish(component, raw)

        monkeypatch.setattr(runtime, "publish", publish)

    def prepare(*args, **kw):
        calls.append("prepare")
        result = original_prepare(*args, **kw)
        if boundary == "lost_prepare":
            raise OSError("lost prepare")
        return result

    def begin(*args, **kw):
        calls.append("fence")
        result = original_begin(*args, **kw)
        if boundary == "lost_fence":
            raise OSError("lost fence")
        return result

    def activate(*args, **kw):
        calls.append("commit")
        if boundary == "before_commit":
            raise OSError("before commit")
        result = original_activate(*args, **kw)
        if boundary == "lost_commit":
            raise OSError("lost commit")
        return result

    def reconcile(**kw):
        if boundary == "lost_commit":
            raise OSError("lost readback")
        return original_reconcile(**kw)

    def record(request, phase, value):
        if boundary == "lost_terminal" and phase == "terminal":
            raise OSError("lost terminal")
        original_record(request, phase, value)

    monkeypatch.setattr(writer.database, "prepare", prepare)
    monkeypatch.setattr(writer.receipts, "begin", begin)
    monkeypatch.setattr(writer.database, "activate", activate)
    monkeypatch.setattr(writer, "reconcile", reconcile)
    monkeypatch.setattr(writer.receipts, "record_transition_phase", record)
    if boundary == "foreign_fence":
        writer.prepare(plan)
        writer.begin_activation(plan)
        with pytest.raises(RuntimeError, match="RECONCILE_FIRST"):
            run()
        assert "physical" not in calls
        return
    if boundary not in ("accepted", "rollback"):
        with pytest.raises((OSError, RegistryWriteBlocked)):
            run()
        monkeypatch.setattr(writer.database, "prepare", original_prepare)
        monkeypatch.setattr(writer.receipts, "begin", original_begin)
        monkeypatch.setattr(writer.database, "activate", original_activate)
        monkeypatch.setattr(writer, "reconcile", original_reconcile)
        monkeypatch.setattr(writer.receipts, "record_transition_phase", original_record)
        if runtime is not None:
            assert calls.count("physical") == 0
            assert writer.receipts.pending() is not None
            with pytest.raises(ReceiptBlocked, match="DELIVERY_FENCE_INCOMPLETE"):
                writer.receipts.verify_delivery_fence(old.index, plan.index)
            monkeypatch.setattr(runtime, "publish", original_publish)
    if boundary == "before_commit":
        assert writer.receipts.pending() is not None
        assert writer.receipts.active() == old.index
        assert calls.count("commit") == 1
        assert writer.database.observe(plan.generation_id).candidate == (
            "PREPARED", plan.previous_generation, None,
        )
    expected = "NOT_ACTIVATED" if boundary == "rollback" else "ACTIVATED"
    assert run() == expected
    assert run() == expected
    assert calls.count("physical") == 1
    assert calls.count("commit") <= 1
    assert calls.count("prepare") <= 1 and calls.count("fence") <= 1
    assert writer.receipts.pending() is None
    assert writer.receipts.active() == (old.index if boundary == "rollback" else plan.index)
    assert writer.database.observe(plan.generation_id).candidate[0] == (
        "PREPARED" if boundary == "rollback" else "ACTIVE")

@pytest.mark.parametrize("fault", [
    "none", "foreign_manifest", "foreign_component", "known_rollback", "unknown_failure",
])
def test_registry_successor_permanent_lock_route_pg16(
    registry_writer, tmp_path, monkeypatch, fault,
):
    """The permanent host selector owns one real flock across PG and actuator phases."""
    import fcntl
    from pathlib import Path
    from unittest.mock import Mock

    import component_dependency_prepare as stage
    import component_release_host as host
    from component_dependency_closure import DependencyRegistryWriter

    writer = registry_writer
    old = observer_registry_plan("route-g1")
    candidate = observer_registry_plan("route-g2", "route-g1", "c")
    writer.prepare(old)
    writer.begin_activation(old)
    writer.activate(old, verified_physical_index=old.index)
    adapter = DependencyRegistryWriter(writer, Path("/unused"))
    monkeypatch.setattr(adapter, "_roots", lambda _: {})
    monkeypatch.setattr(adapter, "_loaded", lambda index, pids: None)
    dependency = tmp_path / ("b"*64)
    lock = tmp_path / "release.lock"
    lock.touch()
    main = "f"*40
    prepared = stage.dep.canonical({
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": "ENTRY_OBSERVER", "baseline_commit": "b"*40, "source_commit": "c"*40,
        "prior_manifest_sha256": "b"*64, "prior_unit_sha256": "d"*64,
        "dependency_digest": dependency.name, "prior_binding_main": "e"*40,
        "prior_binding_request_sha256": "f"*64, "observer_successor_mode": "RUNNING",
    })
    receipt = stage.dep.canonical({
        "state": "SEALED_SUCCESSOR_PREPARED", "request_sha256": stage.dep.digest(prepared),
        "component": "ENTRY_OBSERVER", "source_commit": "c"*40,
        "prior_manifest_sha256": "b"*64, "manifest_sha256": (
            "d"*64 if fault == "foreign_manifest" else "c"*64),
        "dependency_digest": dependency.name, "activation_authority": False,
        "runtime_behavior_verified": False,
    })
    (tmp_path / ("successor-" + stage.dep.digest(prepared) + ".json")).write_bytes(receipt)
    raw = stage.dep.canonical({
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR",
        "component": "ENTRY_OBSERVER", "prepare_commit": "a"*40,
        "prepare_request_sha256": stage.dep.digest(prepared),
        "prepare_receipt_sha256": stage.dep.digest(receipt),
    })

    def git(*args):
        if args[0] == "merge-base":
            return b""
        assert args[0] == "show"
        return raw if args[1].startswith(main + ":") else prepared

    # The PG fixture retains its actual OS owner; only host admission is mocked.
    for module in (host, stage):
        os_proxy = Mock(wraps=os)
        os_proxy.geteuid.return_value = 0
        for name in ("O_RDWR", "O_NOFOLLOW"):
            setattr(os_proxy, name, getattr(os, name))
        monkeypatch.setattr(module, "os", os_proxy)
    monkeypatch.setattr(host, "_protected", lambda path, **_: path.stat())
    monkeypatch.setattr(host, "_load_dependency_prepare", lambda *a: stage)
    monkeypatch.setattr(stage, "_verify_binding_dependency", lambda *a: dependency)
    state = {"index": old.index, "actions": 0}

    def assert_locked():
        with lock.open("rb") as other, pytest.raises(BlockingIOError):
            fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def load(*args):
        assert_locked()
        return adapter

    monkeypatch.setattr(host, "_load_registry_writer", load)

    def physical():
        assert_locked()
        return state["index"], {"provider": (12,), "ENTRY_OBSERVER": (13,)}

    def evidence(**fields):
        assert_locked()
        assert fields["adapter"] is adapter
        assert fields["request_sha256"] == stage.dep.digest(raw)
        saved = fields["saved_transition"]
        if state["actions"]:
            assert saved == (candidate, old.index)
            if state.get("drift"):
                return observer_registry_plan("drift-g2", "route-g1", "c"), physical
            return saved[0], physical
        assert saved is None
        return (registry_plan("foreign-g2", "route-g1", "c")
                if fault == "foreign_component" else candidate), physical

    def actuator(*args, **kw):
        assert_locked()
        assert writer.receipts.pending() is not None
        kw["ordinary_compatibility"]("ENTRY_OBSERVER", "b"*40, "c"*40)
        proof = kw["observer_admission"](
            component="ENTRY_OBSERVER", direction="FORWARD", request_sha256=stage.dep.digest(raw),
            previous="b"*40, target="c"*40, previous_manifest_sha256="b"*64,
            target_manifest_sha256="c"*64,
        )
        assert proof["target_generation"] == "route-g2"
        if fault in ("known_rollback", "unknown_failure"):
            state["actions"] += 1
            if fault == "known_rollback":
                raise RuntimeError("COMPONENT_DEPLOY_FAILED_ROLLBACK_VERIFIED")
            raise RuntimeError("OUTCOME_UNKNOWN")
        state.update(index=candidate.index, actions=state["actions"]+1)
        return "COMPONENT_RUNTIME_ACCEPTED"

    monkeypatch.setattr(stage, "_activate_sealed_successor_locked", actuator)

    def run():
        return host.run_component_release(
            raw, reviewed_main=main, git_bytes=git, source_check=assert_locked,
            state_root=tmp_path, backup_root=tmp_path, lock_path=lock, registry_evidence=evidence,
        )

    if fault == "known_rollback":
        assert run() == "COMPONENT_GENERATION_ROLLED_BACK"
        assert run() == "COMPONENT_GENERATION_ROLLED_BACK"
        assert state["actions"] == 1 and writer.receipts.pending() is None
        assert writer.receipts.active() == old.index
    elif fault == "unknown_failure":
        with pytest.raises(RuntimeError, match="OUTCOME_UNKNOWN"):
            run()
        assert state["actions"] == 1 and writer.receipts.pending() is not None
        assert writer.receipts.active() == old.index
    elif fault != "none":
        reason = "ARTIFACT_SCOPE" if fault == "foreign_manifest" else "RELEASE_SCOPE"
        with pytest.raises(RuntimeError, match=reason):
            run()
        assert state["actions"] == 0 and writer.receipts.pending() is None
        assert writer.receipts.active() == old.index
    else:
        assert run() == "COMPONENT_RUNTIME_ACCEPTED"
        assert run() == "COMPONENT_RUNTIME_ACCEPTED"
        assert state["actions"] == 1 and writer.receipts.active() == candidate.index
        assert writer.receipts.pending() is None
        state["drift"] = True
        with pytest.raises(RuntimeError, match="REGISTRY_SUCCESSOR_SAVED_PLAN_DRIFT"):
            run()
        assert state["actions"] == 1 and writer.receipts.active() == candidate.index
        assert writer.receipts.pending() is None
    with lock.open("rb") as fd:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_selected_graph_readback_and_scoped_successor_pg16(registry_writer):
    from datetime import UTC, datetime

    from component_registry_peer import RegistryPeer, serve_request
    from component_registry_writer import RegistryWriteBlocked, build_successor_plan

    from bybit_workbench.component_compatibility_registry import (
        ComponentRelease,
        ContractVersion,
        ProvidedContract,
    )

    writer = registry_writer
    database = writer.database
    writer.database = RegistryPeer(lambda raw: serve_request(raw, database))
    with pytest.raises(RegistryWriteBlocked, match="SELECTED_GRAPH_UNAVAILABLE"):
        writer.selected_plan()
    first = registry_plan("selected-g1")
    writer.prepare(first)
    writer.begin_activation(first)
    writer.activate(first, verified_physical_index=first.index)
    selected = writer.selected_plan()
    assert selected == first
    with database._transaction(read_only=True) as db:
        assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
    source = ComponentRelease("provider", "c", "c"*40, "c"*64, "c"*64)
    contract = ProvidedContract("provider", "c", "facts", ContractVersion(1, 0, 0), "1"*64)
    candidate = build_successor_plan(
        prior=selected, generation_id="selected-g2", candidate=source,
        provided=(contract,), required=(), installed_at=datetime(2026, 12, 5, tzinfo=UTC),
    )
    assert candidate == registry_plan("selected-g2", "selected-g1", "c")
    with pytest.raises(RegistryWriteBlocked, match="REQUIRED_INPUT_BLOCKED"):
        build_successor_plan(
            prior=selected, generation_id="blocked-g2", candidate=source,
            provided=(), required=(), installed_at=datetime(2026, 12, 5, tzinfo=UTC),
        )
    with pytest.raises(RegistryWriteBlocked, match="SUCCESSOR_SCOPE"):
        build_successor_plan(
            prior=selected, generation_id="foreign-g2", candidate=source,
            provided=(ProvidedContract("consumer", "b", "facts",
                                       ContractVersion(1, 0, 0), "1"*64),),
            required=(), installed_at=datetime(2026, 12, 5, tzinfo=UTC),
        )
    assert writer.selected_plan() == first
    writer.prepare(candidate)
    writer.begin_activation(candidate)
    with pytest.raises(RegistryWriteBlocked, match="SELECTED_GRAPH_UNAVAILABLE"):
        writer.selected_plan()
    writer.activate(candidate, verified_physical_index=candidate.index)
    assert writer.selected_plan() == candidate
    with pytest.raises(RegistryWriteBlocked, match="ACTIVE_GRAPH_DRIFT"):
        database.active_plan(first.index)
    with database._transaction() as db:
        assert db.execute(
            "SELECT count(*) FROM component_registry.deployment_generation"
        ).fetchone() == (2,)
        assert db.execute(
            "SELECT count(*) FROM component_registry.compatibility_event"
        ).fetchone() == (4,)


def test_fixed_transition_graph_and_lazy_physical_reentry_pg16(registry_writer, monkeypatch):
    from datetime import UTC, datetime
    from pathlib import Path

    import component_registry_backfill as backfill
    from component_dependency_closure import DependencyRegistryWriter
    from component_registry_peer import RegistryPeer, serve_request
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import (
        ActiveSelection,
        ContractRange,
        ContractVersion,
        ProvidedContract,
        RequiredContract,
    )

    writer = registry_writer
    database = writer.database
    writer.database = RegistryPeer(lambda raw: serve_request(raw, database))
    stamp = datetime(2026, 12, 11, tzinfo=UTC)

    def member(component, revision, pid, dependency):
        return backfill.PhysicalMember(
            component, revision*40, revision*64, dependency*64, stamp, "f"*64,
            (backfill.ProcessIdentity(component + ".service", pid, "1000"),),
        )

    provider = member("provider", "a", 12, "a")
    prior_observer = member("ENTRY_OBSERVER", "b", 13, "b")
    successor = member("ENTRY_OBSERVER", "c", 14, "b")
    g = "fixed-g1"
    version, end = ContractVersion(1, 0, 0), ContractVersion(2, 0, 0)
    pr, old, new = (x.release() for x in (provider, prior_observer, successor))

    def requirement(release):
        return RequiredContract(
            "ENTRY_OBSERVER", release.release_id, "input", "provider", "facts",
            ContractRange(version, end), "1"*64,
        )

    old_plan = build_plan(
        generation_id=g, previous_generation=None,
        selected=tuple(ActiveSelection(g, r, g, r) for r in (pr, old)),
        provided=(ProvidedContract("provider", pr.release_id, "facts", version, "1"*64),),
        required=(requirement(old),),
        installed_at={r.component_id: stamp for r in (pr, old)},
    )
    writer.prepare(old_plan)
    writer.begin_activation(old_plan)
    writer.activate(old_plan, verified_physical_index=old_plan.index)
    adapter = DependencyRegistryWriter(writer, Path("/unused"))
    monkeypatch.setattr(adapter, "_roots", lambda _: {})
    monkeypatch.setattr(adapter, "_loaded", lambda *_a: None)
    state = {"inventory": (provider, prior_observer), "collects": 0, "attests": 0}

    def collect():
        state["collects"] += 1
        return state["inventory"]

    def attest(**fields):
        state["attests"] += 1
        assert fields["selected"] == old_plan
        assert fields["inventory"] == (provider, prior_observer)
        return new, (), (requirement(new),)

    key = "a"*64
    scope = {"component": "ENTRY_OBSERVER", "baseline_commit": "b"*40,
             "source_commit": "c"*40, "prior_manifest_sha256": "b"*64,
             "manifest_sha256": "c"*64, "dependency_digest": "b"*64}

    def evidence(saved=None, attestor=None):
        return backfill.build_transition_evidence(
            adapter=adapter, scope=scope, request_sha256=key, collect=collect,
            saved_transition=saved, attest_candidate=attestor,
        )

    with pytest.raises(backfill.BackfillBlocked, match="CONTRACT_ATTESTATION_REQUIRED"):
        evidence()
    assert writer.selected_plan() == old_plan and writer.receipts.pending() is None
    candidate, readback = evidence(attestor=attest)
    assert readback()[0] == old_plan.index
    actions = []

    def actuator(_tx):
        actions.append("cutover")
        state["inventory"] = (provider, successor)
        return "COMPONENT_RUNTIME_ACCEPTED"

    assert adapter.transition_activation(candidate, readback).run(
        request_sha256=key, scope=scope, source_check=lambda: None, actuate=actuator,
    ) == "ACTIVATED"
    saved = adapter.saved_transition(key, scope)
    assert saved == (candidate, old_plan.index)
    before = state["collects"]
    restored, readback = evidence(saved)
    assert restored == candidate and state["collects"] == before
    assert adapter.transition_activation(restored, readback).run(
        request_sha256=key, scope=scope, source_check=lambda: None, actuate=actuator,
    ) == "ACTIVATED"
    assert state["attests"] == 1 and actions == ["cutover"]
    assert writer.selected_plan() == candidate


@pytest.mark.parametrize("component", ["BYBIT_LATENCY", "ENTRY_OBSERVER"])
@pytest.mark.parametrize("outcome", ["forward", "rollback", "missing_evidence"])
def test_default_registry_route_full_scope_pg16(
    registry_writer, tmp_path, monkeypatch, component, outcome,
):
    """Real PG16, peer, durable receipts and default host route; OS/endpoints are fixtures."""
    import fcntl
    from dataclasses import replace
    from datetime import UTC, datetime
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_dependency_prepare as stage
    import component_registry_backfill as backfill
    import component_release_host as host
    from component_dependency_closure import DependencyRegistryWriter
    from component_registry_peer import RegistryPeer, serve_request
    from component_registry_writer import build_plan

    from bybit_workbench import p90_component_contracts as catalogue
    from bybit_workbench.component_compatibility_registry import ActiveSelection

    writer = registry_writer
    database = writer.database
    writer.database = RegistryPeer(lambda raw: serve_request(raw, database))
    scope = stage.registered_component_scope()
    stamp = datetime(2026, 12, 11, tzinfo=UTC)
    prior_manifest, new_manifest = b"prior artifact", b"candidate artifact"
    dependency = stage._COMPONENTS / "dependencies" / ("b"*64)
    state_root = tmp_path / "state"
    state_root.mkdir()
    lock = tmp_path / "release.lock"
    lock.touch()
    inventory = []
    pid = 100
    for name, (_, units) in sorted(scope.items()):
        processes = tuple(backfill.ProcessIdentity(u, pid+i, "1000")
                          for i, u in enumerate(units))
        pid += len(units)
        inventory.append(backfill.PhysicalMember(
            name, "a"*40, backfill.digest(prior_manifest), dependency.name,
            stamp, "d"*64, processes,
        ))
    prior_inventory = tuple(inventory)
    assert len(prior_inventory) == 23 and pid == 124
    old_member = next(member for member in inventory if member.component == component)
    next_member = replace(old_member, source_commit="c"*40,
                          artifact_digest=backfill.digest(new_manifest),
                          processes=(replace(old_member.processes[0], pid=300),))
    after_inventory = tuple(next_member if member.component == component else member
                            for member in prior_inventory)
    releases = tuple(member.release() for member in prior_inventory)
    generation = "fixed-full-prior"
    old = build_plan(
        generation_id=generation, previous_generation=None,
        selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases),
        provided=tuple(c for r in releases for c in catalogue.declared_provisions(r)),
        required=tuple(c for r in releases for c in catalogue.declared_requirements(r)),
        installed_at={r.component_id: stamp for r in releases},
    )
    writer.prepare(old)
    writer.begin_activation(old)
    writer.activate(old, verified_physical_index=old.index)
    adapter = DependencyRegistryWriter(writer, Path("/unused"))
    monkeypatch.setattr(adapter, "_roots", lambda _: {})
    monkeypatch.setattr(adapter, "_loaded", lambda *_a: None)
    main, prepare_main = "f"*40, "e"*40
    prior_unit, candidate_unit = b"prior unit", b"candidate unit"
    prepared = stage.dep.canonical({
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": component, "baseline_commit": "a"*40, "source_commit": "c"*40,
        "prior_manifest_sha256": backfill.digest(prior_manifest),
        "prior_unit_sha256": backfill.digest(prior_unit),
        "dependency_digest": dependency.name, "prior_binding_main": "d"*40,
        "prior_binding_request_sha256": "f"*64,
        **({"observer_successor_mode": "RUNNING"} if component == "ENTRY_OBSERVER" else {}),
    })
    receipt = stage._successor_prepared_receipt(
        prepared, manifest=new_manifest, candidate_unit=candidate_unit,
        prior_pid=old_member.processes[0].pid,
    )
    (state_root / ("successor-" + backfill.digest(prepared) + ".json")).write_bytes(receipt)
    raw = stage.dep.canonical({
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR", "component": component,
        "prepare_commit": prepare_main, "prepare_request_sha256": backfill.digest(prepared),
        "prepare_receipt_sha256": backfill.digest(receipt),
    })
    key = backfill.digest(raw)
    artifact = backfill.PreparedRegistryArtifact(
        next_member.release(), old_member.artifact_digest,
        (old_member.processes[0].pid,), backfill.digest(receipt),
    )
    subject, _, _ = backfill.candidate_contract_subject(old, artifact, catalogue, key)
    run_id = "20261211T180000Z_" + "a"*10
    run_path = Path("/data/cripta/research/testenvs/p90_causal_candidate_865/runs") / (
        run_id + ".json"
    )
    case_subjects = [backfill.digest(backfill._canonical([kind, row]))
                     for kind, rows in (("contract", subject["contracts"]),
                                        ("resolution", subject["affected_resolutions"]))
                     for row in rows]
    endpoint_fixture = {
        "synthetic_test": "registry integration",
        "behavior": "ACTUAL_ISOLATED_ENDPOINT_PROBE",
        "isolated_probe": {"endpoint_result": "PASS"},
        "endpoint": {"module": "fixture", "symbol": "probe",
                      "source": "fixture.py", "source_sha256": "0" * 64},
    }
    proof = backfill._canonical({
        "subject": subject, "evidence_kind": "ISOLATED_ENDPOINT_TEST",
        "runtime_behavior_verified": False,
        "cases": [{"subject_sha256": sha, "test_case": "fixture::test",
                   "evidence": endpoint_fixture, "evidence_sha256": backfill.digest(
                       backfill._canonical(endpoint_fixture)), "result": "PASS"}
                  for sha in case_subjects],
    })
    log = b"\n".join((
        b"C0_CANDIDATE_GRAPH=PASS", b"C1_CAUSAL_SIMULATED=PASS",
        b"C2_PG16_SOURCE_LOCK_ROLE=PASS", b"C2_REAL_AF_UNIX_SYNTHETIC_PRIVATE_IPC=PASS",
        b"C2_FULL_SCHEMA_CI_67=PASS", b"C3_SIGNED_REAL_EXCHANGE=NOT_EXERCISED",
        b"P90_CANDIDATE_PREFLIGHT=PASS_OFFLINE_ARCHIVE_C0_C1_C2_SQL",
    ))
    if outcome != "missing_evidence":
        log += b"\nP90_DIRECTED_CONTRACT_ATTESTATION=" + proof
    run_receipt = backfill._canonical({
        "id": run_id, "expected_commit": next_member.source_commit,
        "candidate_root": str(run_path.parent.parent / next_member.source_commit),
        "state": "PASS", "test_cluster_stopped": True,
        "mode": "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL",
        "github_tree_inventory_sha256": "2"*64,
        "preflight_log": str(run_path.with_suffix(".preflight.log")),
        "preflight_log_sha256": backfill.digest(log), "prod_db_changed": False,
        "prod_services_changed": False, "prod_symlink_changed": False,
        "exchange_mutation": False,
    })
    reviewed_proof = backfill._canonical({
        "subject": subject, "rehearsal": {"run_id": run_id,
            "receipt_sha256": backfill.digest(run_receipt), "log_sha256": backfill.digest(log)},
    })

    def git(*args):
        if args[0] == "merge-base":
            return b""
        assert args[0] == "show"
        ref, path = args[1].split(":", 1)
        if path.endswith("component_registry_successor_attestation.json"):
            assert ref == main
            return reviewed_proof
        return raw if ref == main else prepared

    for module in (host, stage):
        proxy = Mock(wraps=os)
        proxy.geteuid.return_value = 0
        for flag in ("O_RDWR", "O_NOFOLLOW", "O_CLOEXEC"):
            setattr(proxy, flag, getattr(os, flag))
        monkeypatch.setattr(module, "os", proxy)
    monkeypatch.setattr(host, "_protected", lambda path, **_: path.stat())
    monkeypatch.setattr(host, "_load_dependency_prepare", lambda *a: stage)
    monkeypatch.setattr(stage, "_verify_binding_dependency", lambda *a: dependency)
    root = stage._COMPONENTS / scope[component][0] / "releases" / ("c"*40)
    old_root = root.parent / ("a"*40)
    files = {"COMPONENT_MANIFEST.json": new_manifest}
    monkeypatch.setattr(backfill, "_protected_read", lambda path, *a: (
        prior_manifest if path == old_root / "COMPONENT_MANIFEST.json" else path.read_bytes()
    ))
    monkeypatch.setattr(stage, "_sealed_successor_files", lambda *a: None)
    if component == "ENTRY_OBSERVER":
        observer = SimpleNamespace(
            _running_successor_inputs=lambda *a, **kw: {
                "root": root, "files": files, "unit": candidate_unit,
            },
            _verify_recovery_artifact=lambda *a: None,
        )
        monkeypatch.setattr(backfill, "_verified_adapter", lambda *a: observer)
    else:
        owner = stage._OWNERS[component]
        monkeypatch.setattr(stage, "_ordinary_successor_predecessor", lambda *a, **kw: (
            owner, old_root, {"COMPONENT_MANIFEST.json": prior_manifest}, prior_unit,
        ))
        monkeypatch.setattr(stage, "_ordinary_successor_prior_acceptance", lambda *a, **kw: {})
        monkeypatch.setattr(stage, "sealed_successor_plan", lambda *a, **kw: (
            owner, root, files, candidate_unit,
        ))
    monkeypatch.setattr(backfill, "_rehearsal_evidence_file", lambda path, maximum: (
        run_receipt if path == run_path else log
    ))
    # Default evidence path is selected by the durable active marker, not injected.
    marker = state_root / "component-registry"
    marker.mkdir()
    (marker / "active.json").write_bytes(old.index)
    state = {"inventory": prior_inventory, "actions": 0}
    checks = []

    def locked():
        with lock.open("rb") as other, pytest.raises(BlockingIOError):
            fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def load_writer(*a):
        locked()
        return adapter

    from contextlib import nullcontext

    monkeypatch.setattr(backfill, "_pinned_preinitial_inventory", lambda *_a: nullcontext())

    def collect(*a, **kwargs):
        locked()
        assert kwargs == {"observation_only": True}
        return state["inventory"]

    def load_catalogue(*a):
        locked()
        checks.append("candidate")
        return catalogue

    monkeypatch.setattr(host, "_load_registry_writer", load_writer)
    monkeypatch.setattr(host, "_load_registry_inventory", lambda *a: (backfill, stage))
    monkeypatch.setattr(host, "_collect_registry_inventory", collect)
    monkeypatch.setattr(host, "_load_registry_shadow_verifiers", load_catalogue)

    # Exercise the actual read-only dispatch with the real DB/peer/receipt
    # graph before any successor is allowed to act.
    audit = stage.dep.canonical({
        "schema_version": 6, "operation": "VERIFY_ACTIVE_COMPONENT_REGISTRY",
    })
    assert host.run_component_release(
        audit, reviewed_main=main, git_bytes=lambda *a: audit, source_check=lambda: None,
        state_root=state_root, backup_root=tmp_path, lock_path=lock,
    ) == "COMPONENT_STATUS_OBSERVED"
    assert writer.selected_plan() == old
    assert writer.receipts.pending() is None and state["actions"] == 0
    with database._transaction(read_only=True) as db:
        assert db.execute(
            "SELECT count(*) FROM component_registry.deployment_generation"
        ).fetchone() == (1,)
        assert db.execute(
            "SELECT count(*) FROM component_registry.compatibility_event"
        ).fetchone() == (2,)
    with pytest.raises(RuntimeError, match="REGISTRY_ACTIVE_AUDIT_SOURCE"):
        host.run_component_release(
            audit, reviewed_main=main, git_bytes=lambda *a: b"not-reviewed",
            source_check=lambda: None, state_root=state_root,
            backup_root=tmp_path, lock_path=lock,
        )

    def actuate(*a, **kw):
        locked()
        assert writer.receipts.pending() is not None
        kw["ordinary_compatibility"](component, "a"*40, "c"*40)
        if component == "ENTRY_OBSERVER":
            kw["observer_admission"](
                request_sha256=key, component=component, direction="FORWARD",
                previous="a"*40, target="c"*40, previous_manifest_sha256=old_member.artifact_digest,
                target_manifest_sha256=next_member.artifact_digest,
            )
        state["actions"] += 1
        if outcome == "rollback":
            raise RuntimeError("SUCCESSOR_ROLLED_BACK")
        state["inventory"] = after_inventory
        return "COMPONENT_RUNTIME_ACCEPTED"

    monkeypatch.setattr(stage, "_activate_sealed_successor_locked", actuate)

    def run():
        return host.run_component_release(
            raw, reviewed_main=main, git_bytes=git, source_check=locked,
            state_root=state_root, backup_root=tmp_path, lock_path=lock,
        )

    if component == "ENTRY_OBSERVER" and outcome == "missing_evidence":
        with pytest.raises(backfill.BackfillBlocked, match="ENDPOINT_EVIDENCE_REQUIRED"):
            run()
        assert writer.selected_plan() == old and writer.receipts.pending() is None
        assert state["actions"] == 0
    else:
        expected = ("COMPONENT_GENERATION_ROLLED_BACK" if outcome == "rollback"
                    else "COMPONENT_RUNTIME_ACCEPTED")
        assert run() == expected
        assert run() == expected
        assert state["actions"] == 1 and writer.receipts.pending() is None
        selected = writer.selected_plan()
        if outcome == "rollback":
            assert selected == old
        else:
            assert selected.generation_id == "successor-" + key
            assert tuple(row for row in selected.releases if row[0] != component) == tuple(
                row for row in old.releases if row[0] != component
            )
            assert len(selected.resolutions) == 28
    assert checks == ["candidate"]


def _registry_migration_body(*, reverse: bool) -> str:
    from pathlib import Path

    sql_root = Path(__file__).resolve().parents[1] / "operations" / "sql"
    path = sql_root / "20261205_directed_component_registry_expand.sql"
    if reverse:
        path = sql_root / "rollback" / path.name
    source = path.read_text(encoding="utf-8")
    # Only the transaction delimiters are removed: the disposable test owns
    # the outer transaction so shared CI schema/role fixtures are preserved.
    before, separator, rest = source.partition("BEGIN;\n")
    assert separator and all(line.startswith("--") or not line for line in before.splitlines())
    body, separator, after = rest.rpartition("COMMIT;")
    assert separator and not after.strip()
    return body


def _registry_schema_and_roles(db):
    return db.execute(
        "SELECT to_regnamespace('component_registry') IS NOT NULL,"
        "(SELECT count(*) FROM pg_roles WHERE rolname IN "
        "('cripta_component_registry_writer','cripta_component_registry_reader'))"
    ).fetchone()


def test_empty_registry_reverse_and_reapply_actual_pg(admin):
    """Reverse only the empty additive schema, then reapply exact forward SQL."""
    before = admin.execute(
        "SELECT oid FROM pg_namespace WHERE nspname <> 'component_registry' ORDER BY oid"
    ).fetchall()
    assert _registry_schema_and_roles(admin) == (True, 2)
    admin.execute(_registry_migration_body(reverse=True), prepare=False)
    assert _registry_schema_and_roles(admin) == (False, 0)
    assert admin.execute(
        "SELECT oid FROM pg_namespace WHERE nspname <> 'component_registry' ORDER BY oid"
    ).fetchall() == before
    admin.execute(_registry_migration_body(reverse=False), prepare=False)
    assert _registry_schema_and_roles(admin) == (True, 2)
    assert admin.execute(
        "SELECT has_schema_privilege('cripta','component_registry','USAGE'),"
        "has_table_privilege('cripta_component_registry_reader',"
        "'component_registry.runtime_selected_member','SELECT'),"
        "has_table_privilege('cripta_component_registry_reader',"
        "'component_registry.component_release','SELECT'),"
        "has_table_privilege('cripta_component_registry_writer',"
        "'component_registry.component_release','INSERT'),"
        "has_table_privilege('cripta_component_registry_writer',"
        "'component_registry.component_release','DELETE')"
    ).fetchone() == (False, True, False, True, False)


@pytest.mark.parametrize(("mutation", "reason"), [
    ("INSERT INTO component_registry.deployment_generation(generation_id,state) "
     "VALUES ('rollback-guard','PREPARED')", "COMPONENT_REGISTRY_REVERSE_NOT_EMPTY"),
    ("CREATE TABLE component_registry.unexpected_rollback_guard(id integer)",
     "COMPONENT_REGISTRY_REVERSE_OBJECT_DRIFT"),
    ("CREATE INDEX unexpected_rollback_guard ON "
     "component_registry.component_release(source_commit)",
     "COMPONENT_REGISTRY_REVERSE_OBJECT_DRIFT"),
    ("GRANT cripta_component_registry_reader TO cripta",
     "COMPONENT_REGISTRY_REVERSE_ROLE_DRIFT"),
])
def test_registry_reverse_rejects_changed_state_actual_pg(admin, mutation, reason):
    import psycopg

    admin.execute(mutation)
    with pytest.raises(psycopg.errors.RaiseException, match=reason), admin.transaction():
        admin.execute(_registry_migration_body(reverse=True), prepare=False)
    assert _registry_schema_and_roles(admin) == (True, 2)


def test_registry_reverse_rejects_external_dependencies_actual_pg(admin):
    import psycopg

    admin.execute(
        "CREATE VIEW public.registry_rollback_guard AS "
        "SELECT component_id FROM component_registry.component_release"
    )
    with pytest.raises(psycopg.errors.DependentObjectsStillExist), admin.transaction():
        admin.execute(_registry_migration_body(reverse=True), prepare=False)
    assert _registry_schema_and_roles(admin) == (True, 2)
    assert admin.execute("SELECT * FROM public.registry_rollback_guard").fetchall() == []


def test_transitional_registry_peer_prepare_activate_readback_and_rollback(registry_writer):
    from component_registry_peer import RegistryPeer, serve_request
    from component_registry_receipts import parse
    from component_registry_writer import (
        RegistryWriteBlocked,
        contracts_from_rows,
        plan_admission,
    )

    from bybit_workbench.component_compatibility_registry import (
        ComponentRelease,
        ResolutionState,
        resolve_receipt_input,
    )

    writer = registry_writer
    database = writer.database
    writer.database = RegistryPeer(lambda raw: serve_request(raw, database))
    admission = {"provider": {
        "status": "TRANSITIONAL_ACCEPTED",
        "lineage": "TRANSITIONAL_UNVERIFIED",
        "reason": "HISTORICAL_PROCESS_LINEAGE_UNAVAILABLE",
        "checked": ["current_artifact_digest"],
        "skipped": ["historical_pid_start_time"],
        "allowed_lanes": [],
        "closure_event": "NEXT_COMPONENT_RELEASE_OR_FULL_ACCEPTANCE",
    }}
    first = registry_plan("transitional-g1", admission=admission)
    assert writer.prepare(first) == "PREPARED"
    assert writer.prepare(first) == "ALREADY_PREPARED"
    writer.begin_activation(first)
    assert writer.activate(first, verified_physical_index=first.index) == "ACTIVATED"
    assert writer.selected_plan() == first
    assert plan_admission(writer.selected_plan()) == admission
    _, required = contracts_from_rows(first.contracts)
    consumer = ComponentRelease(*next(row[:5] for row in first.releases if row[0] == "consumer"))
    decision = resolve_receipt_input(
        receipt=parse(dict(first.receipts)["consumer"]), consumer=consumer,
        requirement=required[0],
    )
    assert decision.state == ResolutionState.BLOCKED_INPUT_CONTRACT
    assert decision.reason == "PROVIDER_TRANSITIONAL_ADMISSION"
    second = registry_plan("transitional-g2", "transitional-g1", "c")
    writer.prepare(second)
    writer.begin_activation(second)
    assert writer.activate(second, verified_physical_index=second.index) == "ACTIVATED"
    # Rollback to historical physical identity must also restore its restrictions.
    wrong = registry_plan("transitional-wrong", "transitional-g2", "a",
                          rollback_of="transitional-g2")
    with pytest.raises(RegistryWriteBlocked, match="ROLLBACK_ADMISSION_DRIFT"):
        writer.prepare(wrong)
    rollback = registry_plan("transitional-g3", "transitional-g2", "a",
                             rollback_of="transitional-g2", admission=admission)
    writer.prepare(rollback)
    writer.begin_activation(rollback)
    assert writer.activate(rollback, verified_physical_index=rollback.index) == "ACTIVATED"
    assert writer.selected_plan() == rollback
    assert plan_admission(writer.selected_plan()) == admission


@pytest.mark.parametrize("fault", ["none", "before-commit", "after-commit"])
def test_same_artifact_lineage_transaction_reconciles_without_actuator(
    registry_writer, monkeypatch, fault,
):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import Mock

    from component_registry_receipts import canonical, parse
    from component_registry_writer import (
        build_lineage_acceptance_plan,
        build_plan,
        plan_admission,
        plan_lineage,
    )
    from component_release_host import _commit_lineage_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection, ComponentRelease

    writer = registry_writer
    store, db = writer.receipts, writer.database
    component = "ENTRY_OBSERVER"
    release = ComponentRelease(component, "v1", "a"*40, "b"*64, "c"*64)
    admission = {component: {
        "status": "TRANSITIONAL_ACCEPTED",
        "lineage": "TRANSITIONAL_UNVERIFIED",
        "reason": "HISTORICAL_PROCESS_LINEAGE_UNAVAILABLE",
        "checked": ["current_artifact_digest"],
        "skipped": ["historical_pid_start_time"],
        "allowed_lanes": [],
        "closure_event": "NEXT_COMPONENT_RELEASE_OR_FULL_ACCEPTANCE",
    }}
    prior = build_plan(
        generation_id="lineage-g1", previous_generation=None,
        selected=(ActiveSelection("lineage-g1", release, "lineage-g1", release),),
        provided=(), required=(), installed_at={component: datetime(2026, 12, 5, tzinfo=UTC)},
        admission=admission,
    )
    writer.prepare(prior)
    writer.begin_activation(prior)
    assert writer.activate(prior, verified_physical_index=prior.index) == "ACTIVATED"
    entry = parse(prior.index)["members"][component]
    proof = {
        "schema": 1, "state": "CURRENT_INVOCATION_ACCEPTED", "component": component,
        "release": entry["release"], "prior_generation": prior.generation_id,
        "prior_receipt_sha256": entry["receipt_digest"], "shadow_sha256": "1"*64,
        "reviewed_main": "2"*40, "inventory_sha256": "3"*64,
        "boot_id": "12345678-1234-1234-1234-123456789abc",
        "process": {"unit": "cripta-universal-entry-observer.service", "pid": 123,
                    "start_ticks": "100", "n_restarts": 4, "invocation_id": "4"*32},
        "selection_journal_sha256": "5"*64,
        "window": {"started_at": "2026-12-16T10:00:00+00:00",
                   "ended_at": "2026-12-16T10:30:00+00:00",
                   "seconds": 1800, "samples": 361, "max_gap_seconds": 5},
        "role": {"state": "R06_PG_NO_ORDER_SOURCE_ONLY", "source_session_id": "6"*32,
                 "first_publication": 100, "last_publication": 200,
                 "initial_checkpoint_sha256": "7"*64, "terminal_checkpoint_sha256": "8"*64,
                 "history_preserved": True, "unique_owner_verified": True},
        "neighbors_sha256": "9"*64, "activation_authority": False,
        "financial_readiness": "NOT_CHECKED_HERE",
    }
    key = store.record_lineage_proof(canonical(proof))
    assert store.read_lineage_proof(key, entry["release"]) == proof
    plan = build_lineage_acceptance_plan(
        prior=prior, generation_id="lineage-g2", proof_sha256={component: key},
    )
    assert plan.releases == prior.releases and plan.contracts == prior.contracts
    assert plan.resolutions == prior.resolutions
    module = SimpleNamespace(
        selected_readback=lambda index, inventory, receipts, **_kwargs: (
            index, {component: (123,)},
        ),
        verify_lineage_invocation=Mock(),
    )
    adapter = SimpleNamespace(
        _writer=writer, _loaded=Mock(), prepare=writer.prepare,
        begin_activation=writer.begin_activation,
        activate=lambda candidate, verified_physical_index, loaded_pids: writer.activate(
            candidate, verified_physical_index=verified_physical_index,
        ),
        reconcile=lambda verified_physical_index, loaded_pids: writer.reconcile(
            verified_physical_index=verified_physical_index,
        ),
    )
    args = dict(adapter=adapter, module=module, prior=prior.index, plan=plan,
                key="a"*64, collect=lambda: (SimpleNamespace(component=component),),
                source_check=Mock())
    if fault != "none":
        original = db.activate

        def interrupted(candidate, previous):
            if fault == "after-commit":
                original(candidate, previous)
            raise RuntimeError("lost activation response")

        monkeypatch.setattr(db, "activate", interrupted)
        with pytest.raises(RuntimeError, match="lost activation response"):
            _commit_lineage_plan(**args)
        assert store.pending() is not None
        monkeypatch.setattr(db, "activate", original)
    expected = "NOT_ACTIVATED" if fault == "before-commit" else "ACTIVATED"
    assert _commit_lineage_plan(**args) == expected
    assert _commit_lineage_plan(**args) == expected
    assert store.pending() is None
    selected = writer.selected_plan()
    if expected == "ACTIVATED":
        assert selected == plan
        assert plan_lineage(selected) == {component: key}
        assert not plan_admission(selected)
        assert db.observe(plan.generation_id).candidate == (
            "ACTIVE", prior.generation_id, None,
        )
    else:
        assert selected == prior
        assert plan_admission(selected) == admission
        assert not plan_lineage(selected)


def test_entry_reader_metadata_audit_on_actual_postgres(admin):
    """Only disposable PG; never create or inspect production credentials."""
    import secrets

    from psycopg import sql
    from psycopg.rows import dict_row

    from operations.infrastructure.cripta_postgres_audit import QUERIES

    query = QUERIES["admin"]["entry_registry_reader_state"]

    def snapshot():
        with admin.cursor(row_factory=dict_row) as cur:
            cur.execute(query)
            rows = cur.fetchall()
        assert [r["component_id"] for r in rows] == ["ENTRY_MAIN", "ENTRY_SUB"]
        assert all(r["db_current_user"] == r["db_session_user"] == "postgres" for r in rows)
        return {r["component_id"]: r for r in rows}

    absent = snapshot()
    assert all(not row["role_exists"] and not row["login_enabled"]
               and not row["scram_verifier_present"] for row in absent.values())
    roles = {}
    for component in ("ENTRY_MAIN", "ENTRY_SUB"):
        roles[component] = admin.execute(
            "SELECT component_registry.provision_runtime_reader(%s)", (component,),
        ).fetchone()[0]
    provisioned = snapshot()
    for row in provisioned.values():
        assert row["role_exists"] and row["binding_exact"] and row["membership_exact"]
        assert row["least_privilege_role"] and row["reader_group_safe"]
        assert row["selected_view_readable"] and row["registry_scope_only"]
        assert not row["login_enabled"] and not row["scram_verifier_present"]
    admin.execute("SET LOCAL password_encryption = 'scram-sha-256'")
    admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
        sql.Identifier(roles["ENTRY_MAIN"]), sql.Literal(secrets.token_urlsafe(32)),
    ))
    login = snapshot()
    assert login["ENTRY_MAIN"]["login_enabled"] and login["ENTRY_MAIN"]["scram_verifier_present"]
    assert not login["ENTRY_SUB"]["login_enabled"]
    assert not login["ENTRY_SUB"]["scram_verifier_present"]
    admin.execute(sql.SQL(
        "GRANT SELECT (component_id) ON component_registry.component_release TO {}"
    ).format(sql.Identifier(roles["ENTRY_MAIN"])))
    drift = snapshot()
    assert not drift["ENTRY_MAIN"]["registry_scope_only"]
    assert drift["ENTRY_SUB"]["registry_scope_only"]
    # The admin fixture rolls back both temporary roles and their ACLs.

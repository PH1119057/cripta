"""Read-only lifecycle health shadow preserves the exact installed predicates."""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bybit_workbench.component_compatibility_registry import ComponentRelease
from bybit_workbench.p90_component_contracts import EXIT_STATUS, OBSERVER_STATUS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_health_shadow as health  # noqa: E402

NOW = datetime(2026, 12, 9, tzinfo=UTC)
COHORT = "a"*40
CONSUMER = ComponentRelease("LIFECYCLE_SUPERVISOR", "supervisor", COHORT, "a"*64, "b"*64)
OBSERVER = ComponentRelease("ENTRY_OBSERVER", "observer", "c"*40, "c"*64, "b"*64)
EXIT = ComponentRelease("EXIT", "exit", "d"*40, "d"*64, "b"*64)


def fixture():
    raw = (Path(__file__).resolve().parents[1]
           / "operations/monitoring/lifecycle_supervisor_runtime.py").read_bytes()
    provider = {"ENTRY_OBSERVER": OBSERVER, "EXIT": EXIT}
    resolutions = []
    for lane, release, spec in (("observer-status", OBSERVER, OBSERVER_STATUS),
                                ("exit-status", EXIT, EXIT_STATUS)):
        resolutions.append({
            "requirement": asdict(spec.requires(CONSUMER, lane, release.component_id)),
            "state": "COMPATIBLE", "reason": "CONTRACT_MATCH", "provider": asdict(release),
            "provider_contract": asdict(spec.provides(release)),
        })
    receipt = health._canonical({
        "schema": 1, "generation_id": "shadow", "release": asdict(CONSUMER),
        "resolutions": resolutions,
    })
    snapshots = {
        health._OBSERVER_PATH: health._canonical({
            "updated_at": NOW.isoformat(), "state": "R06_PG_NO_ORDER_SOURCE_ONLY",
            "reason": "SOURCE_ONLY", "observer_ready": True, "trading_effect": "NONE",
            "sensor_status": {"financial_ready": False}, "source_commit": OBSERVER.source_commit,
        }),
        health._EXIT_PATH: health._canonical({
            "observed_at": NOW.isoformat(), "service": "p90_r06_exit_owner",
            "state": "P90_R06_EXIT_OWNER_READY_FLAT", "release_commit": COHORT,
            "p90_r06_exit_owner": "ENABLED", "generic_consumer": "DISABLED", "error": None,
        }),
    }
    return dict(consumer=CONSUMER, providers=provider, receipt=receipt,
                legacy_cohort=COHORT, verified_exit_cohort=COHORT,
                installed_reader=raw, reviewed_reader=raw, snapshots=snapshots, observed_at=NOW)


def test_exact_health_shadow_preserves_source_only_and_distinct_exit_cohort():
    rows = health.attest_lifecycle_owner_health(**fixture())
    assert len(rows) == 2
    observer, exit_row = rows
    assert observer["legacy_ready"] is False and observer["directed_ready"] is True
    assert exit_row["legacy_ready"] is True and exit_row["directed_ready"] is True
    assert exit_row["verified_status_commit"] == COHORT != EXIT.source_commit
    assert all(row["activation_authority"] is False for row in rows)


@pytest.mark.parametrize(("path", "change", "code"), [
    (health._OBSERVER_PATH, {"source_commit": "0"*40}, "SOURCE_ONLY"),
    (health._OBSERVER_PATH, {"sensor_status": {"financial_ready": True}}, "SOURCE_ONLY"),
    (health._OBSERVER_PATH, {"updated_at": (NOW-timedelta(seconds=16)).isoformat()}, "NOT_READY"),
    (health._OBSERVER_PATH, {"observer_ready": False}, "NOT_READY"),
    (health._EXIT_PATH, {"release_commit": EXIT.source_commit}, "LEGACY_BINDING"),
    (health._EXIT_PATH, {"observed_at": (NOW-timedelta(seconds=6)).isoformat()}, "LEGACY_BINDING"),
    (health._EXIT_PATH, {"error": "blocked"}, "LEGACY_BINDING"),
])
def test_shadow_rejects_stale_wrong_identity_and_financial_status(path, change, code):
    kwargs = fixture()
    snapshots = kwargs["snapshots"]
    snapshots[path] = health._canonical({**json.loads(snapshots[path]), **change})
    with pytest.raises(health.HealthShadowBlocked, match=code):
        health.attest_lifecycle_owner_health(**kwargs)


def test_shadow_rejects_unreviewed_reader_and_wrong_provider():
    kwargs = fixture()
    altered = kwargs["installed_reader"] + b"\n"
    with pytest.raises(health.HealthShadowBlocked, match="READER_IDENTITY"):
        health.attest_lifecycle_owner_health(
            **{**kwargs, "installed_reader": altered, "reviewed_reader": altered},
        )
    providers = {**kwargs["providers"], "EXIT": replace(EXIT, source_commit="f"*40)}
    with pytest.raises(health.HealthShadowBlocked, match="PROVIDER_SELECTION"):
        health.attest_lifecycle_owner_health(**{**kwargs, "providers": providers})
    with pytest.raises(health.HealthShadowBlocked, match="LEGACY_BINDING"):
        health.attest_lifecycle_owner_health(**{**kwargs, "verified_exit_cohort": "0"*40})


def test_initial_graph_admits_only_exact_health_disposition(tmp_path):
    import os

    import component_registry_backfill as backfill
    from component_registry_receipts import ReceiptDirectory
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection

    members = tuple(
        backfill.PhysicalMember(
            r.component_id, r.source_commit, r.artifact_digest, r.dependency_closure_digest,
            NOW, "e"*64, (backfill.ProcessIdentity(r.component_id, i+100, "1000"),),
        )
        for i, r in enumerate((CONSUMER, OBSERVER, EXIT))
    )
    releases = {m.component: m.release() for m in members}
    consumer = releases["LIFECYCLE_SUPERVISOR"]
    providers = {name: releases[name] for name in ("ENTRY_OBSERVER", "EXIT")}
    specs = (("observer-status", OBSERVER_STATUS, "ENTRY_OBSERVER"),
             ("exit-status", EXIT_STATUS, "EXIT"))
    provided = tuple(spec.provides(providers[name]) for _, spec, name in specs)
    required = tuple(spec.requires(consumer, lane, name) for lane, spec, name in specs)
    g = "health-initial"
    plan = build_plan(
        generation_id=g, previous_generation=None,
        selected=tuple(ActiveSelection(g, r, g, r) for r in releases.values()),
        provided=provided, required=required,
        installed_at={m.component: m.accepted_at for m in members},
    )
    rows = health.attest_lifecycle_owner_health(**{
        **fixture(), "consumer": consumer, "providers": providers,
        "receipt": dict(plan.receipts)[consumer.component_id],
    })
    lanes = frozenset((consumer.component_id, lane) for lane, _, _ in specs)
    legacy = {(consumer.component_id, "observer-status"): "BLOCKED_INPUT_CONTRACT",
              (consumer.component_id, "exit-status"): "COMPATIBLE"}
    kwargs = dict(generation_id=g, inventory=members, provided=provided,
                  required=required, reviewed_lanes=lanes, legacy=legacy)
    with pytest.raises(backfill.BackfillBlocked, match="HEALTH_SHADOW_COVERAGE"):
        backfill.build_initial_plan(**kwargs)
    assert backfill.build_initial_plan(**kwargs, health_shadow=rows) == plan
    for field, value in (
        ("generation_id", "other"), ("receipt_sha256", "0"*64),
        ("reader_sha256", "0"*64), ("provider_release", asdict(consumer)),
        ("legacy_detail", "OTHER"), ("legacy_ready", True),
        ("status_observed_at", (NOW-timedelta(seconds=16)).isoformat()),
        ("verified_status_commit", COHORT), ("activation_authority", True),
    ):
        with pytest.raises(backfill.BackfillBlocked, match="HEALTH_SHADOW"):
            backfill.build_initial_plan(
                **kwargs, health_shadow=({**rows[0], field: value}, rows[1]),
            )
    for bad in (rows[:1], rows + (rows[0],),
                (rows[0], {**rows[1], "verified_status_commit": EXIT.source_commit}),
                (rows[0], {**rows[1], "legacy_ready": False}),
                (rows[0], {**rows[1], "status_observed_at":
                           (NOW-timedelta(seconds=6)).isoformat()})):
        with pytest.raises(backfill.BackfillBlocked, match="HEALTH_SHADOW"):
            backfill.build_initial_plan(**kwargs, health_shadow=bad)
    store = ReceiptDirectory(tmp_path, owner_uid=os.geteuid())
    key = store.record_initial_shadow(
        plan.index, inventory_sha256=backfill.inventory_digest(members),
        physical_inventory=backfill.inventory_snapshot(members),
        legacy=tuple((c, lane, legacy[(c, lane)]) for c, lane in sorted(lanes)),
        r06_equality=(), health_shadow=rows,
    )
    raw = (tmp_path / ("initial-shadow-" + key + ".json")).read_bytes()
    assert backfill.digest(raw) == key
    assert json.loads(raw)["health_shadow"] == list(rows)
    assert store.pending() is None and store.active() is None

def entry_fixture(monkeypatch):
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection
    from bybit_workbench.p90_component_contracts import ENTRY_HEALTH

    consumers = {
        "GATEWAY": ComponentRelease("GATEWAY", "gateway", "e"*40, "e"*64, "b"*64),
        "LIFECYCLE_SUPERVISOR": CONSUMER,
    }
    providers = {name: ComponentRelease(name, name, COHORT, "f"*64, "b"*64)
                 for name in health._ENTRY_ROUTES}
    releases = {**consumers, **providers}
    plan = build_plan(
        generation_id="entry-health", previous_generation=None,
        selected=tuple(ActiveSelection("entry-health", r, "entry-health", r)
                       for r in releases.values()),
        provided=tuple(ENTRY_HEALTH.provides(r) for r in providers.values()),
        required=tuple(ENTRY_HEALTH.requires(c, "entry-" + route[0] + "-health", name)
                       for c in consumers.values() for name, route in health._ENTRY_ROUTES.items()),
        installed_at={name: NOW for name in releases},
    )
    # Synthetic reader bytes exercise the fixed-blob verification boundary;
    # actual historical reader bytes must be supplied by the controller.
    raw = {name: name.encode("ascii") for name in consumers}
    monkeypatch.setattr(health, "_ENTRY_READER_BLOBS",
                        {name: health._blob(data) for name, data in raw.items()})
    data = {account: (account, connector, COHORT, "READY", "ok", NOW)
            for _, account, connector in health._ENTRY_ROUTES.values()}

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def fetchone(self):
            return self.rows[0]

        def fetchall(self):
            return self.rows

    class DB:
        read_only = True

        def execute(self, sql, params=()):
            if sql == "SHOW transaction_isolation":
                return Result([("repeatable read",)])
            if sql == "SHOW transaction_read_only":
                return Result([("on" if self.read_only else "off",)])
            assert sql.lstrip().startswith("SELECT") and "FOR UPDATE" not in sql
            return Result([data[params[0]]] if params[0] in data else [])

    db = DB()
    args = dict(consumers=consumers, providers=providers,
                receipts={name: dict(plan.receipts)[name] for name in consumers},
                installed_readers=raw, reviewed_readers=raw,
                verified_legacy_cohorts={name: COHORT for name in consumers}, observed_at=NOW)
    return db, data, plan, args


def test_entry_health_four_lanes_and_initial_admission(monkeypatch):
    import component_registry_backfill as backfill

    db, _, plan, args = entry_fixture(monkeypatch)
    rows = health.attest_entry_account_health(db, **args)
    scope = health.entry_health_lanes()
    assert len(rows) == 4 and {(row["consumer"], row["lane"]) for row in rows} == scope
    legacy = {key: "COMPATIBLE" for key in scope}
    backfill.verify_shadow_dispositions(plan, legacy, scope, (), rows)
    for bad in (rows[:3], rows + rows[:1],
                ({**rows[0], "activation_authority": True}, *rows[1:]),
                ({**rows[0], "receipt_sha256": "0"*64}, *rows[1:]),
                ({**rows[0], "health_row": {**rows[0]["health_row"],
                                            "detail_sha256": "0"*64}}, *rows[1:])):
        with pytest.raises(health.HealthShadowBlocked, match="ENTRY_ACCOUNT"):
            backfill.verify_shadow_dispositions(plan, legacy, scope, (), bad)


@pytest.mark.parametrize(("index", "value", "code"), [
    (0, "wrong-account", "IDENTITY"),
    (1, "wrong-connector", "CONNECTOR"),
    (2, "9"*40, "IDENTITY"),
    (3, "BLOCKED", "IDENTITY"),
    (5, NOW - timedelta(seconds=9), "FRESHNESS"),
    (5, NOW + timedelta(seconds=1), "FRESHNESS"),
])
def test_entry_health_rejects_bad_actual_row(monkeypatch, index, value, code):
    db, data, _, args = entry_fixture(monkeypatch)
    account = health._ENTRY_ROUTES["ENTRY_MAIN"][1]
    row = list(data[account])
    row[index] = value
    data[account] = tuple(row)
    with pytest.raises(health.HealthShadowBlocked, match=code):
        health.attest_entry_account_health(db, **args)


def test_entry_health_requires_verified_source_and_read_only(monkeypatch):
    db, _, _, args = entry_fixture(monkeypatch)
    changed = {**args["installed_readers"], "GATEWAY": b"wrong"}
    with pytest.raises(health.HealthShadowBlocked, match="READER_IDENTITY"):
        health.attest_entry_account_health(db, **{**args, "installed_readers": changed})
    db.read_only = False
    with pytest.raises(health.HealthShadowBlocked, match="ATOMIC_READ_ONLY"):
        health.attest_entry_account_health(db, **args)


def gateway_exit_fixture(monkeypatch, *, legacy_cohort=COHORT):
    import component_registry_backfill as backfill
    from component_registry_writer import build_plan

    from bybit_workbench.component_compatibility_registry import ActiveSelection

    members = (
        backfill.PhysicalMember(
            "GATEWAY", "e"*40, "e"*64, "b"*64, NOW, "a"*64,
            (backfill.ProcessIdentity("gateway", 100, "1000"),),
        ),
        backfill.PhysicalMember(
            "EXIT", EXIT.source_commit, "d"*64, "b"*64, NOW, "b"*64,
            (backfill.ProcessIdentity("exit", 101, "1000"),),
        ),
    )
    consumer, provider = (m.release() for m in members)
    provided = (EXIT_STATUS.provides(provider),)
    required = (EXIT_STATUS.requires(consumer, "exit-status", "EXIT"),)
    generation = "gateway-exit-shadow"
    plan = build_plan(
        generation_id=generation, previous_generation=None,
        selected=tuple(ActiveSelection(generation, r, generation, r)
                       for r in (consumer, provider)),
        provided=provided, required=required,
        installed_at={m.component: NOW for m in members},
    )
    # The current candidate retains the historical predicate; test the actual
    # source expression, with fixture identity instead of the deployed blob.
    reader = (Path(__file__).resolve().parents[1] /
              "src/bybit_workbench/p90l90_real_prearm_evidence.py").read_bytes()
    monkeypatch.setitem(health._ENTRY_READER_BLOBS, "GATEWAY", health._blob(reader))
    status = {
        "observed_at": NOW.isoformat(), "service": "p90_r06_exit_owner",
        "state": "P90_R06_EXIT_OWNER_READY_FLAT", "result": "P90_R06_EXIT_OWNER_READY_FLAT",
        "release_commit": COHORT, "p90_r06_exit_owner": "ENABLED",
        "generic_consumer": "DISABLED", "error": None,
    }
    args = dict(consumer=consumer, provider=provider, receipt=dict(plan.receipts)["GATEWAY"],
                installed_reader=reader, reviewed_reader=reader, snapshot=health._canonical(status),
                legacy_cohort=legacy_cohort, verified_exit_cohort=COHORT, observed_at=NOW)
    lanes = frozenset({("GATEWAY", "exit-status")})
    kwargs = dict(generation_id=generation, inventory=members, provided=provided,
                  required=required, reviewed_lanes=lanes,
                  legacy={("GATEWAY", "exit-status"): "COMPATIBLE" if legacy_cohort == COHORT
                          else "BLOCKED_INPUT_CONTRACT"})
    return args, kwargs, plan


@pytest.mark.parametrize("legacy_cohort", [COHORT, "f"*40])
def test_gateway_exit_shadow_requires_exact_flat_status(monkeypatch, legacy_cohort):
    import component_registry_backfill as backfill

    args, kwargs, plan = gateway_exit_fixture(monkeypatch, legacy_cohort=legacy_cohort)
    row = health.attest_gateway_exit_status(**args)
    assert row["directed_ready"] is True
    assert row["legacy_ready"] is (legacy_cohort == COHORT)
    assert row["verified_exit_cohort"] != args["provider"].source_commit
    assert row["financial_readiness"] == "NOT_CHECKED_HERE"
    with pytest.raises(health.HealthShadowBlocked, match="GATEWAY_EXIT_COVERAGE"):
        backfill.build_initial_plan(**kwargs)
    assert backfill.build_initial_plan(**kwargs, health_shadow=(row,)) == plan
    for field, value in (
        ("provider_release", asdict(args["consumer"])),
        ("receipt_sha256", "0"*64), ("generation_id", "other"),
        ("reader_blob", "0"*40), ("activation_authority", True),
        ("financial_readiness", "READY"), ("verified_exit_cohort", "0"*40),
        ("legacy_ready", not row["legacy_ready"]),
        ("status", {**row["status"], "state": "P90_R06_EXIT_OWNER_RUNNING"}),
        ("checked_at", (NOW+timedelta(seconds=6)).isoformat()),
    ):
        with pytest.raises(health.HealthShadowBlocked, match="GATEWAY_EXIT"):
            backfill.build_initial_plan(**kwargs, health_shadow=({**row, field: value},))
    with pytest.raises(health.HealthShadowBlocked, match="GATEWAY_EXIT_COVERAGE"):
        backfill.build_initial_plan(**kwargs, health_shadow=(row, row))


@pytest.mark.parametrize("change", [
    {"state": "P90_R06_EXIT_OWNER_RUNNING"}, {"result": "OTHER"},
    {"error": "blocked"}, {"release_commit": EXIT.source_commit},
    {"generic_consumer": "ENABLED"}, {"p90_r06_exit_owner": "DISABLED"},
    {"observed_at": (NOW-timedelta(seconds=6)).isoformat()},
    {"observed_at": (NOW+timedelta(seconds=1)).isoformat()},
    {"observed_at": "2026-12-09T00:00:00"},
])
def test_gateway_exit_shadow_rejects_nonflat_stale_or_unverified_status(monkeypatch, change):
    args, _, _ = gateway_exit_fixture(monkeypatch)
    args["snapshot"] = health._canonical({**json.loads(args["snapshot"]), **change})
    with pytest.raises(health.HealthShadowBlocked, match="GATEWAY_EXIT"):
        health.attest_gateway_exit_status(**args)


def test_gateway_exit_shadow_rejects_unreviewed_reader_and_foreign_provider(monkeypatch):
    args, _, _ = gateway_exit_fixture(monkeypatch)
    with pytest.raises(health.HealthShadowBlocked, match="READER_IDENTITY"):
        health.attest_gateway_exit_status(**{**args, "installed_reader": b"wrong"})
    provider = replace(args["provider"], source_commit="0"*40)
    with pytest.raises(health.HealthShadowBlocked, match="GATEWAY_EXIT_PROVIDER"):
        health.attest_gateway_exit_status(**{**args, "provider": provider})


def test_owner_status_snapshot_reads_only_fixed_regular_owner_file(tmp_path, monkeypatch):
    import os

    path = tmp_path / "status.json"
    monkeypatch.setattr(health, "_OBSERVER_PATH", str(path))
    path.write_bytes(b"{}")
    path.chmod(0o640)
    assert health._owner_status_snapshot(path, os.getuid(), os.getgid()) == b"{}"
    path.chmod(0o666)
    with pytest.raises(health.HealthShadowBlocked, match="COLLECTOR_STATUS_FILE"):
        health._owner_status_snapshot(path, os.getuid(), os.getgid())
    path.unlink()
    other = tmp_path / "other.json"
    other.write_bytes(b"{}")
    path.symlink_to(other)
    with pytest.raises(OSError):
        health._owner_status_snapshot(path, os.getuid(), os.getgid())
    with pytest.raises(health.HealthShadowBlocked, match="COLLECTOR_STATUS_PATH"):
        health._owner_status_snapshot(other, os.getuid(), os.getgid())


def test_fixed_collectors_own_their_legacy_verdicts():
    import component_registry_backfill as backfill
    from component_registry_private_proof_shadow import private_proof_lanes
    from component_registry_remaining_sources import remaining_lanes

    from bybit_workbench.p90_component_contracts import declared_lane_scope

    owner = {("LIFECYCLE_SUPERVISOR", "observer-status"),
             ("LIFECYCLE_SUPERVISOR", "exit-status"), ("GATEWAY", "exit-status")}
    private, remaining = private_proof_lanes(), remaining_lanes()
    lanes = declared_lane_scope()
    external = {key: "COMPATIBLE" for key in lanes - owner - private - remaining}
    evidence = backfill.InitialContractEvidence(
        "a" * 64, (), (), lanes, external,
    )
    owner_rows = tuple(
        {"consumer": c, "lane": lane, "legacy_ready": lane != "observer-status",
         "directed_ready": True}
        for c, lane in sorted(owner)
    )

    def rows(scope):
        return tuple({"consumer": c, "lane": lane, "legacy_state": "COMPATIBLE",
                      "directed_state": "COMPATIBLE"} for c, lane in sorted(scope))

    private_rows = tuple({
        "evidence_kind": "PRIVATE_PROOF_ENDPOINT_CONTRACT_SHADOW",
        "source": {"evidence_kind": "PRIVATE_PROOF_SOURCE_DIAGNOSTIC",
                   "consumer": c, "lane": lane},
        "legacy_state": "COMPATIBLE", "directed_state": "COMPATIBLE",
    } for c, lane in sorted(private))
    args = dict(owner_health=owner_rows, private_proof=private_rows, remaining=rows(remaining))
    combined = backfill.bind_initial_collected_evidence(evidence, **args)
    assert len(combined.legacy) == 28 and set(combined.legacy) == lanes
    assert combined.legacy["LIFECYCLE_SUPERVISOR", "observer-status"] == "BLOCKED_INPUT_CONTRACT"
    assert len(combined.health_shadow) == 3
    assert combined.private_proof_shadow == private_rows
    assert len(evidence.legacy) == 16
    for invalid in (
        replace(evidence, legacy={**external, ("GATEWAY", "exit-status"): "COMPATIBLE"}),
        replace(evidence, health_shadow=owner_rows),
        replace(evidence, private_proof_shadow=private_rows),
        replace(evidence, remaining_endpoint_shadow=rows(remaining)),
    ):
        with pytest.raises(backfill.BackfillBlocked, match="INITIAL_EXTERNAL_COLLECTED_LANE"):
            backfill.bind_initial_collected_evidence(invalid, **args)
    for patch in (
        {"owner_health": owner_rows[:-1]},
        {"owner_health": owner_rows + owner_rows[:1]},
        {"owner_health": ({**owner_rows[0], "directed_ready": False}, *owner_rows[1:])},
        {"private_proof": private_rows[:-1]},
        {"private_proof": rows(private)},
        {"remaining": rows(remaining) + rows(remaining)[:1]},
    ):
        with pytest.raises(backfill.BackfillBlocked, match="INITIAL_COLLECTED"):
            backfill.bind_initial_collected_evidence(evidence, **{**args, **patch})


@pytest.mark.parametrize("fault", [
    "none", "different-global", "wrong-link", "relative-link", "symlink-file",
    "hardlink-file", "writable-file", "writable-parent", "changed-during-read",
])
def test_legacy_marker_snapshot_pins_both_chains(monkeypatch, tmp_path, fault):
    import os

    import component_registry_backfill as backfill

    uid, gid = os.getuid(), os.getgid()
    runtime = tmp_path / "runtime"
    root = runtime / "releases" / COHORT
    root.mkdir(parents=True)
    for directory in (runtime, root.parent, root):
        directory.chmod(0o750)
    current = runtime / "current"
    current.symlink_to(root, target_is_directory=True)
    marker = root / "INSTALLED_COMMIT"
    global_root = tmp_path / "state" / "release"
    global_root.mkdir(parents=True)
    for directory in (global_root.parent, global_root):
        directory.chmod(0o750)
    global_marker = global_root / "INSTALLED_COMMIT"
    raw = (COHORT + "\n").encode("ascii")
    for path in (marker, global_marker):
        path.write_bytes(raw)
        path.chmod(0o640)

    # CI uses the unprivileged fixture owner for both actors. Only ancestors
    # outside the two fixture chains differ from the deployed root-owned ones.
    real = backfill._PinnedEvidenceRoot

    class FixtureAnchor(real):
        def _check_layout(self, path, info):
            if path in self._layout:
                super()._check_layout(path, info)

        def read(self, path, maximum, **kwargs):
            result = super().read(path, maximum, **kwargs)
            if fault == "changed-during-read" and path == marker:
                marker.write_bytes(b"d" * 40 + b"\n")
            return result

    monkeypatch.setattr(backfill, "_PinnedEvidenceRoot", FixtureAnchor)
    if fault == "different-global":
        global_marker.write_bytes(b"e"*40 + b"\n")
    elif fault in ("wrong-link", "relative-link"):
        current.unlink()
        current.symlink_to(root.parent / ("f"*40) if fault == "wrong-link"
                           else Path("releases") / COHORT, target_is_directory=True)
    elif fault == "symlink-file":
        marker.unlink()
        marker.symlink_to(global_marker)
    elif fault == "hardlink-file":
        marker.unlink()
        os.link(global_marker, marker)
    elif fault == "writable-file":
        marker.chmod(0o660)
    elif fault == "writable-parent":
        root.parent.chmod(0o770)

    args = dict(uid=uid, gid=gid, controller_uid=uid)
    if fault == "none":
        assert health._legacy_marker_snapshot(\n            current / marker.name, global_marker, **args,\n        ) == COHORT
    else:
        with pytest.raises((RuntimeError, OSError)):
            health._legacy_marker_snapshot(current / marker.name, global_marker, **args)

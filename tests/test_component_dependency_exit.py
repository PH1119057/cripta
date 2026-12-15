"""Exit pinned dependency controller contract; no production invocations."""
from __future__ import annotations

import io
import json
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
import component_dependency_exit as ex  # noqa: E402
import component_dependency_prepare as stage  # noqa: E402


def request():
    return {
        "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY_EXIT",
        "component": "EXIT", "source_commit": "a" * 40,
        "source_compatibility_commit": "b" * 40,
        **{name: "c" * 64 for name in (
            "dependency_digest", "source_sha256", "prior_unit_sha256",
            "archive_sha256", "manifest_sha256", "payload_sha256", "dependency_lock_sha256",
            "restart_python_sha256",
        )},
    }


def test_exit_request_fixed_schema_and_independent_scope():
    raw = json.dumps(request()).encode()
    assert stage.parse_binding_request(raw) == request()
    for changes in ({"component": "GATEWAY"}, {"prior_unit_sha256": "bad"},
                    {"source_compatibility_commit": "../foreign"}, {"path": "/tmp"},
                    {"schema_version": True}):
        with pytest.raises(RuntimeError):
            stage.parse_binding_request(json.dumps({**request(), **changes}).encode())
    other = {
        "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY",
        "component": "BYBIT_LATENCY", "source_commit": "a" * 40,
        "source_sha256": "c" * 64, "dependency_digest": "c" * 64,
    }
    with pytest.raises(RuntimeError, match="EXIT_INDEPENDENT_SCOPE"):
        stage._binding_members(json.dumps({
            "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY_BATCH",
            "members": [raw.decode(), json.dumps(other)],
        }).encode())


def row():
    return {
        "service": "p90_r06_exit_owner", "state": ex._READY, "result": ex._READY,
        "release_commit": request()["source_compatibility_commit"],
        "component_commit": request()["source_commit"],
        "source_identity_mode": "PREINITIAL_SEALED",
        "p90_r06_exit_owner": "ENABLED", "generic_consumer": "DISABLED",
        "observed_at": datetime.now(UTC).isoformat(), "error": None,
    }


def test_exit_status_accepts_open_processing_without_flat_gate():
    start = time.time() - 1
    flat = row()
    assert ex.sample(request(), flat, started=start, previous=0)[1] == "CYCLE_COMPLETED"
    active = {**flat, "state": ex._RUNNING,
              "result": "RECOVERY=P90_TRAIL_RECOVERY_ALREADY_ARMED|"
                        "P90_R06_EXIT_OWNER_RUNNING|P90_R06_EXIT_CLOSED_NO_POSITION"}
    assert ex.sample(request(), active, started=start, previous=0)[1] == "CYCLE_COMPLETED"


def test_exit_status_separates_external_read_and_rejects_invalid_evidence():
    start = time.time() - 1
    blocked = {**row(), "state": ex._BLOCKED, "result": "BLOCKED",
               "error": "P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE"}
    assert ex.sample(request(), blocked, started=start, previous=0)[1] == (
        "DEPENDENT_READ_UNAVAILABLE"
    )
    scoped = {**blocked, "error": "P90_R06_EXIT_PRIVATE_UID_MISMATCH"}
    assert ex.sample(request(), scoped, started=start, previous=0)[1] == (
        "SCOPED_BEHAVIOR_UNVERIFIED"
    )
    nested = {**row(), "state": ex._RUNNING, "result":
              "RECOVERY=P90_TRAIL_RECOVERY_BLOCKED:P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE|"
              "P90_R06_EXIT_OWNER_RUNNING|P90_R06_EXIT_CLOSED_NO_POSITION"}
    assert ex.sample(request(), nested, started=start, previous=0)[1] == (
        "SCOPED_BEHAVIOR_UNVERIFIED"
    )
    for bad in ({**row(), "release_commit": "d" * 40},
                {**row(), "component_commit": "d" * 40},
                {**row(), "source_identity_mode": "UNINITIALIZED"},
                {**row(), "observed_at": "2000-01-01T00:00:00+00:00"},
                {**blocked, "error": "ModuleNotFoundError"},
                {**row(), "generic_consumer": "ENABLED"}):
        with pytest.raises(RuntimeError):
            ex.sample(request(), bad, started=start, previous=0)


def test_exit_lock_requires_exact_nine_unique_distributions():
    raw = b"\n".join((f"p{i}==1.2.3 --hash=sha256:" + "a" * 64).encode()
                     for i in range(9))
    assert len(ex.locked_versions(raw)) == 9
    with pytest.raises(RuntimeError):
        ex.locked_versions(raw + b"\n" + raw.splitlines()[0])
    with pytest.raises(RuntimeError):
        ex.locked_versions(raw.replace(b"==1.2.3", b">=1.2.3"))


def test_exit_candidate_selection_uses_existing_locked_binder(tmp_path, monkeypatch):
    raw = json.dumps(request()).encode()
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    import component_release_host as host
    monkeypatch.setattr(host, "_protected", Mock())
    lock = tmp_path / "lock"
    lock.touch()
    dependency = tmp_path / "dependency"
    verify = Mock(return_value=dependency)
    monkeypatch.setattr(stage, "_verify_binding_dependency", verify)
    bound = Mock(return_value="COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED")
    monkeypatch.setattr(stage, "_bind_dependency_locked", bound)
    source = Mock()
    assert stage.bind_dependency(
        raw, reviewed_main="e" * 40, git_bytes=Mock(return_value=raw),
        source_check=source, state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
    ) == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    verify.assert_called_once_with(tmp_path, request()["dependency_digest"])
    assert bound.call_count == 1
    assert bound.call_args.kwargs["dependency"] == dependency

def test_reviewed_exit_request_selects_exact_immutable_identity():
    raw = b'''{
  "schema_version": 6,
  "operation": "BIND_SEALED_DEPENDENCY_EXIT",
  "component": "EXIT",
  "dependency_digest": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
  "source_commit": "e5339f15cce5f24ab0dc7ee8fdfac3afec8c5869",
  "source_compatibility_commit": "8bd45e9874d6ce811d7261ee152fc2c43729e1b9",
  "source_sha256": "4db1cb64e126a8ace3f9e1568702c19159720225a0c71a6734ae39d796b18b5d",
  "prior_unit_sha256": "47bbf471a33f7fcdfe86e36b104f573afce66173f16c8c0f6388cf3293a08b88",
  "archive_sha256": "829d3309ad71e58d7968e8746e012503bdeba6cdc11674ca9df6278987109527",
  "manifest_sha256": "8ed8daf1354ecf9ffd9680d1c79ba9ac4f25ecf254edf65ddf33b2c8247ef137",
  "payload_sha256": "ed1f0fa1e8eb280cac6a9f29372f41bcf9f5cfaffcd9fecf6859b19e2ca9fea2",
  "dependency_lock_sha256": "eb9a7aea12c9be5836b32c2c18570adf395f0512d3c3f1bff10a1853d3ef6c15",
  "restart_python_sha256": "6aadb2fdb67d93edade833a074619e6be6b060d25ef47b0cebb6f0aa952bd410"
}
'''
    plan = stage.parse_binding_request(raw)
    assert plan["component"] == "EXIT"
    assert plan["source_commit"] == "e5339f15cce5f24ab0dc7ee8fdfac3afec8c5869"
    assert plan["source_compatibility_commit"] != plan["source_commit"]
    assert plan["restart_python_sha256"] == (
        "6aadb2fdb67d93edade833a074619e6be6b060d25ef47b0cebb6f0aa952bd410"
    )


def successor_fixture():
    prior = request()
    baseline = prior["source_commit"]
    commit = "e" * 40
    fixed = (ex._ENTRY, ex._LOCK, *ex._SIBLINGS, *ex._RUNTIME_ASSETS)
    previous = {name: name.encode() for name in fixed}
    previous["src/bybit_workbench/__init__.py"] = b""
    previous["src/bybit_workbench/p90_component_contracts.py"] = b"catalogue"
    previous["src/bybit_workbench/universal_exit/loader.py"] = b"old loader"
    files = {**previous, "src/bybit_workbench/universal_exit/loader.py": b"new loader",
             "src/bybit_workbench/new_contract.py": b"new contract"}
    prior["source_sha256"] = ex.dep.digest(previous[ex._ENTRY])
    prior["dependency_lock_sha256"] = ex.dep.digest(previous[ex._LOCK])
    template = (ROOT / "operations/systemd/cripta-universal-exit-consumer.service").read_bytes()
    from component_release_exit_unit_spec import build_exit_unit_candidate

    unit = build_exit_unit_candidate(
        source_unit=template.decode(), component_commit=baseline,
        component_lock_sha256=prior["dependency_lock_sha256"],
        source_compatibility_commit=prior["source_compatibility_commit"],
    )
    unsealed = str(unit["unit_text"]).encode()
    prior["prior_unit_sha256"] = ex.dep.digest(unsealed)
    sealed = ex.binding(prior, unsealed)
    marker = {
        "state": "IMMUTABLE_EXIT_CANDIDATE_PREPARED", "component_id": "EXIT",
        "source_commit": baseline, "archive_sha256": prior["archive_sha256"],
        "payload_sha256": prior["payload_sha256"], "cutover_authorized": False,
        "financial_mutation_authorized": False,
        "blob_sha256": {name: ex.dep.digest(data) for name, data in previous.items()},
    }
    manifest = ex.dep.canonical(marker)
    prior["manifest_sha256"] = ex.dep.digest(manifest)
    plan = {
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR", "component": "EXIT",
        "baseline_commit": baseline, "source_commit": commit,
        "dependency_digest": prior["dependency_digest"],
        "prior_manifest_sha256": prior["manifest_sha256"],
        "prior_unit_sha256": ex.dep.digest(sealed), "prior_binding_main": "f" * 40,
        "prior_binding_request_sha256": ex.dep.digest(ex.dep.canonical(prior)),
        "preinitial_market_observation_sha256": "3" * 64,
        "preinitial_market_source_commit": "4" * 40,
        "preinitial_market_artifact_digest": "5" * 64,
        "preinitial_market_dependency_digest": "6" * 64,
    }

    def archive(rows):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as tar:
            for name, data in rows.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
        return out.getvalue()

    def git_bytes(*args):
        if args[:2] == ("merge-base", "--is-ancestor"):
            assert args[2:] in ((baseline, commit), (commit, "f" * 40))
            return b""
        if args[0] == "archive":
            assert args[1:] == ("--format=tar", args[2], "--", "src", *fixed)
            return archive({baseline: previous, commit: files}[args[2]])
        assert args[0] == "show" and args[1] in (
            baseline + ":operations/systemd/cripta-universal-exit-consumer.service",
            commit + ":operations/systemd/cripta-universal-exit-consumer.service",
        )
        return template

    kwargs = dict(
        reviewed_main="f" * 40, git_bytes=git_bytes, prior_manifest=manifest,
        prior_unit=sealed, dependency=ex._PARENT.parent.parent / "dependencies"
        / plan["dependency_digest"],
    )
    return plan, prior, previous, files, kwargs


def test_exit_successor_source_plan_reuses_full_verified_closure():
    plan, prior, previous, files, kwargs = successor_fixture()
    root, package, unit = ex.successor_source_plan(plan, prior, **kwargs)
    assert root == ex._PARENT / plan["source_commit"]
    manifest = json.loads(package.pop("COMPONENT_MANIFEST.json"))
    assert package == files
    assert set(manifest["changed_sources"]) == {
        "src/bybit_workbench/universal_exit/loader.py",
        "src/bybit_workbench/new_contract.py",
    }
    assert manifest["source_compatibility_commit"] == prior["source_compatibility_commit"]
    assert manifest["dependency_digest"] == prior["dependency_digest"]
    assert manifest["local_sources"] == {
        name: ex.dep.digest(data) for name, data in files.items() if name != ex._ENTRY
    }
    assert not any(name.startswith(".venv/") for name in package)
    assert unit.replace(plan["source_commit"].encode(), plan["baseline_commit"].encode()) == (
        kwargs["prior_unit"]
    )
    assert previous[ex._LOCK] == package[ex._LOCK]


def test_exit_successor_rejects_prior_drift_dependency_changes_and_foreign_source():
    plan, prior, previous, files, kwargs = successor_fixture()
    for bad in (
        {**plan, "prior_manifest_sha256": "0" * 64},
        {**plan, "prior_unit_sha256": "0" * 64},
        {**plan, "baseline_commit": "0" * 40},
    ):
        with pytest.raises(RuntimeError):
            ex.successor_source_plan(bad, prior, **kwargs)
    previous[ex._ENTRY] = b"tampered predecessor"
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_GIT_CLOSURE"):
        ex.successor_source_plan(plan, prior, **kwargs)
    plan, prior, previous, files, kwargs = successor_fixture()
    files[ex._LOCK] = b"changed lock"
    with pytest.raises(RuntimeError, match="SUCCESSOR_DEPENDENCY_LOCK"):
        ex.successor_source_plan(plan, prior, **kwargs)
    plan, prior, previous, files, kwargs = successor_fixture()
    files["operations/connectivity/private_runtime.py"] = b"foreign owner"
    with pytest.raises(RuntimeError, match="SUCCESSOR_CLOSURE"):
        ex.successor_source_plan(plan, prior, **kwargs)


def test_exit_successor_preparation_routes_under_existing_lock(tmp_path, monkeypatch):
    plan, _, _, _, _ = successor_fixture()
    raw = ex.dep.canonical(plan)
    assert stage._successor_request(raw) == plan
    with pytest.raises(RuntimeError):
        stage._successor_request(ex.dep.canonical({**plan, "extra_path": "/tmp"}))
    selection = {
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR",
        "component": "EXIT", "prepare_commit": "a" * 40,
        "prepare_request_sha256": "a" * 64, "prepare_receipt_sha256": "b" * 64,
    }
    assert stage._successor_activation_request(ex.dep.canonical(selection)) == selection
    with pytest.raises(RuntimeError):
        stage._successor_activation_request(ex.dep.canonical({**selection, "extra_path": "/tmp"}))
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    import component_release_host as host

    monkeypatch.setattr(host, "_protected", Mock())
    lock = tmp_path / "lock"
    lock.touch()
    dependency = tmp_path / "dependency"
    monkeypatch.setattr(stage, "_verify_binding_dependency", Mock(return_value=dependency))
    prepare = Mock(return_value="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED")
    monkeypatch.setattr(stage, "_prepare_exit_successor_locked", prepare)
    source = Mock()
    assert stage.bind_dependency(
        raw, reviewed_main="f" * 40, git_bytes=Mock(return_value=raw),
        source_check=source, state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
    ) == "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    assert prepare.call_count == 1
    assert prepare.call_args.kwargs["dependency"] == dependency


def test_exit_successor_request_requires_sealed_preinitial_market_proof():
    plan, _, _, _, _ = successor_fixture()
    missing = {key: value for key, value in plan.items()
               if not key.startswith("preinitial_market_")}
    with pytest.raises(RuntimeError, match="SUCCESSOR_EXIT_PREINITIAL_SCOPE"):
        stage._successor_request(ex.dep.canonical(missing))
    assert stage._successor_request(
        ex.dep.canonical(missing), allow_legacy_exit_preinitial=True,
    )["component"] == "EXIT"
    partial = dict(missing)
    partial["preinitial_market_source_commit"] = "a" * 40
    with pytest.raises(RuntimeError, match="SUCCESSOR_EXIT_PREINITIAL_SCOPE"):
        stage._successor_request(
            ex.dep.canonical(partial), allow_legacy_exit_preinitial=True,
        )


def test_exit_activation_routes_exact_preparation_under_existing_lock(tmp_path, monkeypatch):
    plan, _, _, _, _ = successor_fixture()
    prepared = ex.dep.canonical(plan)
    selection = {
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR",
        "component": "EXIT", "prepare_commit": "a" * 40,
        "prepare_request_sha256": ex.dep.digest(prepared), "prepare_receipt_sha256": "b" * 64,
    }
    raw = ex.dep.canonical(selection)
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    import component_release_host as host

    monkeypatch.setattr(host, "_protected", Mock())
    lock = tmp_path / "lock"
    lock.touch()
    dependency = tmp_path / "dependency"
    monkeypatch.setattr(stage, "_verify_binding_dependency", Mock(return_value=dependency))
    monkeypatch.setattr(stage, "_selected_successor_preparation", Mock(
        return_value=(selection, prepared),
    ))
    activate = Mock(return_value="COMPONENT_RUNTIME_ACCEPTED")
    monkeypatch.setattr(stage, "_activate_exit_successor_locked", activate)
    assert stage.bind_dependency(
        raw, reviewed_main="f" * 40, git_bytes=Mock(return_value=raw),
        source_check=Mock(), state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
    ) == "COMPONENT_RUNTIME_ACCEPTED"
    assert activate.call_args.args == (raw, selection, prepared)
    assert activate.call_args.kwargs["dependency"] == dependency


def test_job_activation_exit_route_binds_protected_terminal_receipt(tmp_path, monkeypatch):
    plan, _, _, _, _ = successor_fixture()
    prepared = ex.dep.canonical(plan)
    selection = {
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR",
        "component": "EXIT", "prepare_commit": "a" * 40,
        "prepare_request_sha256": ex.dep.digest(prepared),
        "prepare_receipt_sha256": "b" * 64,
    }
    raw = ex.dep.canonical(selection)
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    import component_release_host as host

    monkeypatch.setattr(host, "_protected", lambda path, **_: SimpleNamespace(
        st_size=path.stat().st_size,
    ))
    state = tmp_path / "state"
    backup = tmp_path / "backup"
    state.mkdir()
    backup.mkdir()
    lock = tmp_path / "lock"
    lock.touch()
    dependency = tmp_path / plan["dependency_digest"]
    dependency.mkdir()
    monkeypatch.setattr(stage, "_verify_binding_dependency", Mock(return_value=dependency))
    monkeypatch.setattr(stage, "_selected_successor_preparation", Mock(
        return_value=(selection, prepared),
    ))
    monkeypatch.setattr(stage, "_successor_request", Mock(return_value=plan))

    def git_bytes(*args):
        assert args == (
            "show", "f" * 40 + ":operations/infrastructure/component_release_request.json",
        )
        return raw

    journal = state / ("exit-successor-" + ex.dep.digest(raw) + ".jsonl")
    backup_record = backup / ("exit-successor-" + ex.dep.digest(raw))
    backup_record.mkdir()
    manifest = b"protected candidate manifest\n"
    (backup_record / "manifest.json").write_bytes(manifest)
    body = b"".join(
        ex.dep.canonical(row) + b"\n" for row in (
            {"phase": "SUCCESSOR_ADMISSION", "reviewed_main": "f" * 40,
             "request_sha256": ex.dep.digest(raw),
             "prepare_request_sha256": ex.dep.digest(prepared),
             "manifest_sha256": ex.dep.digest(manifest),
             "backup": str(backup_record)},
            {"phase": "COMPONENT_RUNTIME_ACCEPTED",
             "source_commit": plan["source_commit"],
             "dependency_digest": dependency.name, "neighbors_unchanged": True,
             "trading_effect": "NONE",
             "evidence": {"runtime_behavior_verified": True}},
        )
    )

    def activate(*args, **kwargs):
        journal.write_bytes(body)
        return "COMPONENT_RUNTIME_ACCEPTED"

    monkeypatch.setattr(stage, "_activate_sealed_successor_locked", activate)
    captured = []
    identity_token = host._JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.set("f" * 40)
    token = host._JOB_ACTIVATION_RECEIPT.set(
        lambda request, result, receipt: captured.append((request, result, receipt)),
    )
    try:
        result = stage.activate_sealed_successor(
            raw, reviewed_main="a" * 40, git_bytes=git_bytes,
            source_check=Mock(), state_root=state, backup_root=backup, lock_path=lock,
        )
    finally:
        host._JOB_ACTIVATION_RECEIPT.reset(token)
        host._JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.reset(identity_token)

    assert result == "COMPONENT_RUNTIME_ACCEPTED"
    assert captured == [(raw, result, ex.dep.digest(body))]

    plan["component"] = "GATEWAY"
    identity_token = host._JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.set("f" * 40)
    token = host._JOB_ACTIVATION_RECEIPT.set(lambda *_: pytest.fail("guard bypassed"))
    try:
        with pytest.raises(RuntimeError, match="JOB_ACTIVATION_RECEIPT_ROUTE_REQUIRED"):
            stage.activate_sealed_successor(
                raw, reviewed_main="a" * 40, git_bytes=git_bytes,
                source_check=Mock(), state_root=state, backup_root=backup, lock_path=lock,
            )
    finally:
        host._JOB_ACTIVATION_RECEIPT.reset(token)
        host._JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.reset(identity_token)


def test_source_only_successor_distinguishes_acceptance_pending_and_rollback():
    def execute(accept, reconcile=None):
        record = Mock()
        switch = Mock()
        args = dict(
            record=record, verify_admission=Mock(), stop=Mock(), verify_stopped=Mock(),
            schema=None, select=switch, reload=Mock(), start=Mock(), accept=accept,
            reconcile=reconcile or Mock(),
        )
        return record, switch, args

    record, switch, args = execute(Mock(return_value={"runtime_behavior_verified": True}))
    assert stage._switch_prepared_successor(**args) == "COMPONENT_RUNTIME_ACCEPTED"
    assert record.call_args.args == ("COMPONENT_RUNTIME_ACCEPTED",)
    switch.assert_called_once_with(True)
    record, switch, args = execute(Mock(return_value={"runtime_behavior_verified": False}))
    assert stage._switch_prepared_successor(**args) == (
        "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    )
    assert record.call_args.args == ("SUCCESSOR_SELECTED_BEHAVIOR_PENDING",)
    switch.assert_called_once_with(True)
    record, switch, args = execute(Mock(side_effect=[
        RuntimeError("failed"), {"runtime_behavior_verified": True},
    ]))
    with pytest.raises(RuntimeError, match="SUCCESSOR_ROLLED_BACK"):
        stage._switch_prepared_successor(**args)
    assert [c.args for c in switch.call_args_list] == [(True,), (False,)]
    assert record.call_args.args == ("SUCCESSOR_ROLLBACK_VERIFIED",)
    record, switch, args = execute(Mock(side_effect=[
        RuntimeError("failed"), {"runtime_behavior_verified": False},
    ]))
    with pytest.raises(RuntimeError, match="SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING"):
        stage._switch_prepared_successor(**args)
    assert record.call_args.args == ("SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING",)
    record, switch, args = execute(Mock(side_effect=RuntimeError("failed")),
                                   Mock(side_effect=RuntimeError("unknown outcome")))
    with pytest.raises(RuntimeError, match="unknown outcome"):
        stage._switch_prepared_successor(**args)
    switch.assert_called_once_with(True)
    args["stop"].assert_called_once()


def test_exit_registry_accepts_only_terminal_exact_successor(tmp_path):
    from component_registry_backfill import (
        BackfillBlocked,
        PhysicalMember,
        ProcessIdentity,
        exit_successor_selection,
        inventory_snapshot,
    )

    plan, _, _, _, _ = successor_fixture()
    prepared = ex.dep.canonical(plan)
    selection = {
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR",
        "component": "EXIT", "prepare_commit": "a" * 40,
        "prepare_request_sha256": ex.dep.digest(prepared), "prepare_receipt_sha256": "b" * 64,
    }
    raw = ex.dep.canonical(selection)
    key = ex.dep.digest(raw)
    main = "f" * 40
    expected = plan["source_commit"], plan["dependency_digest"]
    process = {"pid": 11, "n_restarts": 0, "pid_start_ticks": "123",
               "loaded_exit_component_commit": expected[0],
               "expected_dependency_digest": expected[1]}
    now = datetime.now(UTC)
    evidence = {"runtime_behavior_verified": True, "financial_readiness": "NOT_CHECKED_HERE",
                "real_position_exit": "NOT_EXERCISED", "samples": 3, "seconds": 31,
                "process": process, "pid": 11}
    rows = [{"phase": "SUCCESSOR_ADMISSION", "reviewed_main": main,
             "manifest_sha256": "c" * 64, "prior_pid": 10, "request_sha256": key,
             "prepare_request_sha256": ex.dep.digest(prepared),
             "backup": str(tmp_path / ("exit-successor-" + key))}]
    rows += [{"phase": phase, "at": now.isoformat()} for phase in (
        "SUCCESSOR_STOP_INTENT", "SUCCESSOR_BINDING_INTENT",
        "SUCCESSOR_RELOAD_INTENT", "SUCCESSOR_START_INTENT",
    )]
    rows.append({"phase": "COMPONENT_RUNTIME_ACCEPTED", "at": now.isoformat(),
                 "source_commit": expected[0], "dependency_digest": expected[1],
                 "neighbors_unchanged": True, "trading_effect": "NONE", "evidence": evidence})

    def git_bytes(*args):
        if args[0] == "merge-base":
            return b""
        assert args[0] == "show"
        return {main: raw, selection["prepare_commit"]: prepared}[args[1].split(":")[0]]

    def read(events):
        body = b"".join(ex.dep.canonical(row) + b"\n" for row in events)
        return exit_successor_selection(
            stage, key, body, expected=expected, reviewed_main=main,
            git_bytes=git_bytes, backup_root=tmp_path,
        )

    accepted = read(rows)
    assert accepted.plan == plan and accepted.process == process
    assert inventory_snapshot((PhysicalMember(
        "EXIT", expected[0], "c" * 64, expected[1], now, key,
        (ProcessIdentity(ex._UNIT, 11, "123"),), "EXIT_SUCCESSOR_ACCEPTED",
        accepted.journal_digest,
    ),))[0]["selection_kind"] == "EXIT_SUCCESSOR_ACCEPTED"
    for patch in (
        {"phase": "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"},
        {"evidence": {**evidence, "runtime_behavior_verified": False}},
        {"evidence": {**evidence, "seconds": 1}},
        {"source_commit": "9" * 40}, {"neighbors_unchanged": False},
        {"evidence": {**evidence, "process": {**process, "n_restarts": 1}}},
    ):
        with pytest.raises(BackfillBlocked):
            read(rows[:-1] + [{**rows[-1], **patch}])


def repeated_successor_fixture():
    plan, prior, _, files, kwargs = successor_fixture()
    old_root, sealed, old_unit = ex.successor_source_plan(plan, prior, **kwargs)
    marker = sealed["COMPONENT_MANIFEST.json"]
    main, key = "f" * 40, "1" * 64
    next_plan = {
        **plan, "baseline_commit": old_root.name, "source_commit": "d" * 40,
        "prior_successor_main": main, "prior_successor_request_sha256": key,
        "prior_manifest_sha256": ex.dep.digest(marker),
        "prior_unit_sha256": ex.dep.digest(old_unit),
    }
    effective = {
        **prior, "source_commit": old_root.name, "manifest_sha256": ex.dep.digest(marker),
        "source_sha256": ex.dep.digest(files[ex._ENTRY]), "sealed_successor": True,
        "selected_reviewed_main": main, "selected_request_sha256": key,
    }
    next_files = {**files, "src/bybit_workbench/new_contract.py": b"repaired contract"}
    original_git = kwargs["git_bytes"]

    def git_bytes(*args):
        if args[0] == "merge-base":
            return b""
        if args[0] == "archive" and args[2] == next_plan["source_commit"]:
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode="w") as tar:
                for name, data in next_files.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    tar.addfile(member, io.BytesIO(data))
            return out.getvalue()
        if args[0] == "show":
            return original_git(
                "show", plan["source_commit"] +
                ":operations/systemd/cripta-universal-exit-consumer.service",
            )
        return original_git(*args)

    next_kwargs = {
        **kwargs, "git_bytes": git_bytes, "prior_manifest": marker, "prior_unit": old_unit,
    }
    return next_plan, effective, next_kwargs, plan, prior, old_root, sealed, next_files


def test_repeat_exit_source_plan_keeps_original_binding_and_immediate_rollback():
    plan, effective, kwargs, old, _, old_root, _, expected = repeated_successor_fixture()
    root, files, unit = ex.successor_source_plan(plan, effective, **kwargs)
    manifest = json.loads(files.pop("COMPONENT_MANIFEST.json"))
    assert files == expected
    assert root.name == plan["source_commit"]
    assert manifest["baseline_commit"] == old_root.name
    assert manifest["prior_binding_main"] == old["prior_binding_main"]
    assert manifest["prior_binding_request_sha256"] == old["prior_binding_request_sha256"]
    assert manifest["prior_successor_request_sha256"] == plan["prior_successor_request_sha256"]
    assert manifest["prior_manifest_sha256"] == ex.dep.digest(kwargs["prior_manifest"])
    assert manifest["source_compatibility_commit"] == effective["source_compatibility_commit"]
    assert manifest["changed_sources"] == ["src/bybit_workbench/new_contract.py"]
    assert unit.replace(root.name.encode(), old_root.name.encode()) == kwargs["prior_unit"]
    assert stage._successor_request(ex.dep.canonical(plan)) == plan


@pytest.mark.parametrize("fault", ["wrong-main", "wrong-request", "wrong-manifest",
                                   "wrong-unit", "missing-pair", "wrong-owner"])
def test_repeat_exit_rejects_foreign_or_incomplete_lineage(fault):
    plan, effective, kwargs, *_ = repeated_successor_fixture()
    if fault == "wrong-main":
        plan["prior_successor_main"] = "e" * 40
    elif fault == "wrong-request":
        plan["prior_successor_request_sha256"] = "2" * 64
    elif fault == "wrong-manifest":
        plan["prior_manifest_sha256"] = "2" * 64
    elif fault == "wrong-unit":
        plan["prior_unit_sha256"] = "2" * 64
    elif fault == "missing-pair":
        del plan["prior_successor_main"]
    elif fault == "wrong-owner":
        plan["component"] = "GATEWAY"
    with pytest.raises(RuntimeError):
        stage._successor_request(ex.dep.canonical(plan))
        ex.successor_source_plan(plan, effective, **kwargs)


def test_repeat_exit_inputs_retain_pending_physical_predecessor(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    import component_release_host as host

    plan, _, kwargs, old, original, old_root, sealed, _ = repeated_successor_fixture()
    key = plan["prior_successor_request_sha256"]
    journal = tmp_path / ("exit-successor-" + key + ".jsonl")
    journal.write_bytes(b"historical journal")
    process = {"pid": 11, "loaded_exit_component_commit": old_root.name}
    selected = SimpleNamespace(
        reviewed_main=plan["prior_successor_main"], plan=old, process=process,
        behavior_verified=False, journal_digest=ex.dep.digest(journal.read_bytes()),
    )
    history = Mock()
    history._pinned_exit_history.side_effect = lambda *_: nullcontext()
    history.exit_successor_selection.return_value = selected
    history._exit_successor_sealed_evidence.return_value = (
        ex, original, old_root, sealed, kwargs["prior_unit"],
    )
    monkeypatch.setattr(stage, "_load_exit_successor_history", Mock(return_value=history))
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    monkeypatch.setattr(stage, "_sealed_successor_files", Mock())
    args = dict(reviewed_main=kwargs["reviewed_main"], git_bytes=kwargs["git_bytes"],
                state_root=tmp_path, backup_root=tmp_path, dependency=kwargs["dependency"])
    adapter, effective, predecessor, unit, root, files, candidate = stage._exit_successor_inputs(
        ex.dep.canonical(plan), **args,
    )
    assert adapter is ex and predecessor == old_root and unit == kwargs["prior_unit"]
    assert effective["selected_process"] == process
    assert effective["original_binding_plan"] == original
    assert effective["sealed_files"] == sealed
    assert effective["source_commit"] == old_root.name and effective["sealed_successor"] is True
    assert effective["manifest_sha256"] == ex.dep.digest(sealed["COMPONENT_MANIFEST.json"])
    assert root.name == plan["source_commit"] and files and candidate
    history._pinned_exit_history.assert_called_once_with(tmp_path, tmp_path)
    assert history.exit_successor_selection.call_args.kwargs["observation_only"] is True
    assert history.exit_successor_selection.call_args.kwargs["historical_successor"] is True
    assert selected.behavior_verified is False
    history._exit_successor_sealed_evidence.assert_called_once()
    stage._verify_exit_predecessor(
        adapter, effective, predecessor, kwargs["dependency"], kwargs["git_bytes"],
        kwargs["reviewed_main"], tmp_path,
    )
    journal.write_bytes(b"changed historical journal")
    with pytest.raises(RuntimeError, match="SUCCESSOR_EXIT_PRIOR_JOURNAL_DRIFT"):
        stage._verify_exit_predecessor(
            adapter, effective, predecessor, kwargs["dependency"], kwargs["git_bytes"],
            kwargs["reviewed_main"], tmp_path,
        )


def test_historical_repeat_exit_reconstructs_same_bytes_without_old_physical_tree():
    plan, effective, kwargs, _, original, _, _, _ = repeated_successor_fixture()
    expected = ex.successor_source_plan(plan, effective, **kwargs)
    historical = {k: v for k, v in kwargs.items() if k != "prior_manifest"}
    assert ex.historical_successor_source_plan(plan, original, **historical) == expected
    with pytest.raises(RuntimeError, match="SUCCESSOR_HISTORICAL_IDENTITY"):
        ex.historical_successor_source_plan(
            {**plan, "prior_unit_sha256": "0" * 64}, original, **historical,
        )


def test_preinitial_market_request_is_exit_only_and_pinned_to_manifest():
    plan, effective, kwargs, _, _, _, _, next_files = repeated_successor_fixture()
    catalogue = b"reviewed catalogue"
    next_files["src/bybit_workbench/p90_component_contracts.py"] = catalogue
    pins = {
        "preinitial_market_observation_sha256": "3" * 64,
        "preinitial_market_source_commit": "4" * 40,
        "preinitial_market_artifact_digest": "5" * 64,
        "preinitial_market_dependency_digest": "6" * 64,
    }
    request = {**plan, **pins}
    assert stage._successor_request(ex.dep.canonical(request)) == request
    _, files, _ = ex.successor_source_plan(request, effective, **kwargs)
    proof = json.loads(files["COMPONENT_MANIFEST.json"])["preinitial_market"]
    assert proof == {
        "observation_sha256": pins["preinitial_market_observation_sha256"],
        "market_source_commit": pins["preinitial_market_source_commit"],
        "market_artifact_digest": pins["preinitial_market_artifact_digest"],
        "market_dependency_digest": pins["preinitial_market_dependency_digest"],
        "catalogue_sha256": ex.dep.digest(catalogue),
    }
    for fault in ({**request, "component": "GATEWAY"},
                  {k: v for k, v in request.items() if k not in (
                      "preinitial_market_source_commit",
                  )}, {**request, "preinitial_market_artifact_digest": "bad"}):
        with pytest.raises(RuntimeError):
            stage._successor_request(ex.dep.canonical(fault))

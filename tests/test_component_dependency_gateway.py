"""Gateway dependency-only successor tests; no privileged or network operations."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

from bybit_workbench.gateway_dependency_binding import (
    dashboard_command,
    loader_argv,
    operator_command,
    unit_bytes,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_dependency_gateway as adapter  # noqa: E402
from component_release_runtime import (  # noqa: E402
    gateway_dependency_binding,
    gateway_sealed_successor_binding,
)

ROOT = Path(__file__).resolve().parents[1]
RELEASES = Path("/srv/cripta/components/gateway/releases")
PRIOR = RELEASES / ("a" * 40)
NEW = RELEASES / ("b" * 40)
BUNDLE = Path("/srv/cripta/components/dependencies") / ("c" * 64)


def test_dashboard_unit_matches_independent_source_builder():
    template = (ROOT / adapter._DASH_TEMPLATE).read_bytes()
    old = unit_bytes(template, PRIOR, None, dashboard=True)
    new = gateway_dependency_binding(old, PRIOR.name, NEW.name, BUNDLE.name)
    assert new == unit_bytes(template, NEW, BUNDLE, dashboard=True)
    assert b".venv/bin/python" not in new
    assert b"EnvironmentFile=-/etc/cripta/release.env" in new
    assert b"NoNewPrivileges=true" in new
    with pytest.raises(RuntimeError, match="GATEWAY_DEPENDENCY_PRIOR"):
        gateway_dependency_binding(old + b"ExecStart=/bin/false\n",
                                   PRIOR.name, NEW.name, BUNDLE.name)


def test_prearm_uses_component_local_fixed_allowlist_wrapper():
    template = (ROOT / adapter._PREARM_TEMPLATE).read_bytes()
    old = unit_bytes(template, PRIOR, None, dashboard=False)
    new = adapter.prearm_binding(old, PRIOR, NEW, BUNDLE)
    assert new == unit_bytes(template, NEW, BUNDLE, dashboard=False)
    assert str(NEW / adapter._WRAPPER).encode() + b" %i" in new
    assert adapter._PREARM.encode() not in new
    assert b"/usr/local/libexec/cripta-gateway-prearm" not in new
    assert b"Type=oneshot" in new and b"User=cripta" in new
    assert operator_command(NEW, BUNDLE, "check")[-1] == "check"


def test_exact_loader_command():
    args = dashboard_command(NEW, BUNDLE)
    actual = loader_argv(BUNDLE, args)
    assert actual[-4:] == args[-4:]
    assert "--inhibit-cache" in actual
    assert actual[5] == str(BUNDLE / "usr/bin/python")
    with pytest.raises(Exception, match="GATEWAY_DEPENDENCY_COMMAND"):
        loader_argv(BUNDLE, [args[0], "-B", args[-1]])


def test_request_fixed_successor_scope():
    # The live request selects the current component; this fixture tests the
    # permanent Gateway contract independently of that operator selection.
    plan = {
        "schema_version": 6,
        "operation": "BIND_SEALED_DEPENDENCY_GATEWAY",
        "component": "GATEWAY",
        "source_commit": "a" * 40,
        "prior_commit": "b" * 40,
        "cohort": "c" * 40,
        **dict.fromkeys((
            "source_sha256", "dependency_digest", "manifest_sha256",
            "prior_unit_sha256", "prior_prearm_unit_sha256",
            "prior_operator_sha256", "prior_deploy_sha256",
            "restart_python_sha256",
        ), "d" * 64),
    }
    assert adapter.stage.parse_binding_request(json.dumps(plan).encode()) == plan
    with pytest.raises(RuntimeError, match="BIND_GATEWAY_REQUEST"):
        adapter.stage.parse_binding_request(json.dumps({**plan, "unit": "other.service"}).encode())


def test_seal_cannot_be_relabelled():
    raw = adapter.seal({"schema": "old", "component_commit": "a"*40})
    assert adapter.unseal(raw)["component_commit"] == "a"*40
    row = json.loads(raw)
    row["component_commit"] = "b"*40
    with pytest.raises(RuntimeError, match="GATEWAY_SEAL"):
        adapter.unseal(json.dumps(row).encode())


def test_legacy_predecessor_operator_is_repaired_only_by_prepare(monkeypatch, tmp_path):
    operator = b"#!/bin/sh\nexit 0\n"
    backup = tmp_path / "backup"
    backup.mkdir()

    def read(path, *_args, **_kwargs):
        return operator if path == adapter._OLD_OPERATOR else path.read_bytes()

    monkeypatch.setattr(adapter, "read_file", read)

    def write(path, data, *_args):
        path.write_bytes(data)

    def syncdir(_path):
        return None

    monkeypatch.setattr(adapter.host, "_write", write)
    monkeypatch.setattr(adapter.host, "_syncdir", syncdir)

    assert adapter._prior_operator_binding(
        backup, allow_stage=True,
    ) == operator
    assert (backup / "prior.operator").read_bytes() == operator

    with pytest.raises(RuntimeError, match="LEGACY_PRIOR_OPERATOR_REPAIR_SCOPE"):
        adapter._prior_operator_binding(
            tmp_path / "activation-backup", allow_stage=False,
        )


def test_legacy_predecessor_operator_reattestation_is_read_only(monkeypatch, tmp_path):
    operator = b"#!/bin/sh\nexit 0\n"
    backup = tmp_path / "legacy-bind"
    backup.mkdir()
    expected = hashlib.sha256(operator).hexdigest()

    def read(path, *_args, **_kwargs):
        return operator if path == adapter._OLD_OPERATOR else path.read_bytes()

    monkeypatch.setattr(adapter, "read_file", read)

    assert adapter._prior_operator_binding(
        backup, allow_stage=False, expected_sha256=expected,
    ) == operator
    assert not (backup / "prior.operator").exists()


def test_legacy_checkpoint_reattestation_omits_missing_operator(monkeypatch, tmp_path):
    backup = tmp_path / "legacy-bind"
    backup.mkdir()
    operator = b"#!/bin/sh\nexit 0\n"
    bindings = {"prior.operator": operator, "prior.service": b"service"}
    (backup / "prior.service").write_bytes(bindings["prior.service"])
    calls = []

    monkeypatch.setattr(
        adapter.host, "_verify_rollback_checkpoint",
        lambda root, manifest, retained: calls.append((root, manifest, retained)),
    )

    adapter._verify_gateway_rollback_checkpoint(
        backup, b"manifest", bindings,
        legacy_missing_member="prior.operator",
        legacy_missing_sha256=hashlib.sha256(operator).hexdigest(),
    )

    assert calls == [(backup, b"manifest", {"prior.service": b"service"})]
    assert not (backup / "prior.operator").exists()


def test_legacy_gateway_registry_operator_reattestation_is_exact():
    selected = {member: ("candidate-" + member).encode()
                for member in adapter._GATEWAY_MEMBERS}
    current = {**selected, "operator": b"legacy-operator"}

    result = adapter._gateway_registry_members(
        current, selected,
        legacy_prior_operator_sha256=hashlib.sha256(current["operator"]).hexdigest(),
        legacy_candidate_operator_missing=True,
    )

    assert result["operator"] == current["operator"]
    assert result["service"] == selected["service"]

    with pytest.raises(RuntimeError, match="REGISTRY_GATEWAY_PRIOR_OPERATOR_DIGEST"):
        adapter._gateway_registry_members(
            current, selected,
            legacy_prior_operator_sha256=hashlib.sha256(b"wrong").hexdigest(),
            legacy_candidate_operator_missing=True,
        )


def test_legacy_candidate_checkpoint_omits_operator_without_write(monkeypatch, tmp_path):
    backup = tmp_path / "legacy-successor"
    backup.mkdir()
    operator = b"candidate-operator"
    bindings = {"candidate.operator": operator, "candidate.service": b"service"}
    (backup / "candidate.service").write_bytes(bindings["candidate.service"])
    calls = []
    monkeypatch.setattr(
        adapter.host, "_verify_rollback_checkpoint",
        lambda root, manifest, retained: calls.append((root, manifest, retained)),
    )

    adapter._verify_gateway_rollback_checkpoint(
        backup, b"manifest", bindings,
        legacy_missing_member="candidate.operator",
        legacy_missing_sha256=hashlib.sha256(operator).hexdigest(),
    )

    assert calls == [(backup, b"manifest", {"candidate.service": b"service"})]
    assert not (backup / "candidate.operator").exists()


def test_gateway_repeated_sealed_dashboard_binding_preserves_exact_template():
    template = (ROOT / adapter._DASH_TEMPLATE).read_bytes()
    prior = unit_bytes(template, PRIOR, BUNDLE, dashboard=True)
    candidate = gateway_sealed_successor_binding(prior, PRIOR.name, NEW.name, BUNDLE.name)
    assert candidate == unit_bytes(template, NEW, BUNDLE, dashboard=True)
    assert gateway_sealed_successor_binding(candidate, NEW.name, PRIOR.name, BUNDLE.name) == prior
    with pytest.raises(RuntimeError, match="GATEWAY_SEALED_PRIOR_COMMAND"):
        gateway_sealed_successor_binding(prior, PRIOR.name, NEW.name, "e" * 64)
    with pytest.raises(RuntimeError, match="GATEWAY"):
        gateway_sealed_successor_binding(
            prior + b"ExecStart=/bin/false\n", PRIOR.name, NEW.name, BUNDLE.name,
        )

def test_gateway_repeated_prearm_binding_keeps_fixed_wrapper():
    template = (ROOT / adapter._PREARM_TEMPLATE).read_bytes()
    prior = unit_bytes(template, PRIOR, BUNDLE, dashboard=False)
    candidate = adapter.sealed_prearm_successor(prior, PRIOR, NEW, BUNDLE)
    assert candidate == unit_bytes(template, NEW, BUNDLE, dashboard=False)
    assert adapter.sealed_prearm_successor(candidate, NEW, PRIOR, BUNDLE) == prior
    with pytest.raises(RuntimeError, match="SUCCESSOR_PREARM|PREARM_UNIT_SCOPE"):
        adapter.sealed_prearm_successor(prior + b"ExecStart=/bin/false\n", PRIOR, NEW, BUNDLE)
    with pytest.raises(RuntimeError, match="SUCCESSOR_PREARM"):
        adapter.sealed_prearm_successor(prior, PRIOR, NEW, BUNDLE.with_name("e" * 64))


def test_scope_resume_requires_complete_recorded_start():
    from component_release_runtime import scope_resume_direction

    prefix = ["ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT",
              "DEPLOY_BINDING_INTENT", "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT"]
    rows = [{"phase": p} for p in prefix]
    assert scope_resume_direction(rows) is True
    with pytest.raises(RuntimeError, match="RESUME_OUTCOME_UNKNOWN"):
        scope_resume_direction(rows[:-1])
    rollback = prefix + ["COMPONENT_FAILURE_CAUSE:RuntimeError",
                         "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT",
                         "ROLLBACK_BINDING_INTENT", "ROLLBACK_RELOAD_INTENT",
                         "ROLLBACK_START_INTENT"]
    assert scope_resume_direction([{"phase": p} for p in rollback]) is False
    with pytest.raises(RuntimeError, match="RESUME_OUTCOME_UNKNOWN"):
        scope_resume_direction([{"phase": p} for p in rollback[:-1]])
    with pytest.raises(RuntimeError, match="RESUME_OUTCOME_UNKNOWN"):
        scope_resume_direction(rows + [{"phase": "UNKNOWN_MUTATION"}])


def test_gateway_resume_never_restarts_and_preserves_auxiliaries(monkeypatch, tmp_path):
    from unittest.mock import Mock

    phases = ["ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT",
              "DEPLOY_BINDING_INTENT", "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT"]
    events = [{"phase": p} for p in phases]
    units = adapter.stage._next_monitor_neighbors(adapter._OWNER)
    neighbors = {u: {"pid": i + 1} for i, u in enumerate(units)}
    saved = {"neighbors": neighbors, "prearm": {}, "http": {"ok": True},
             "prior_process": {"pid": 101}}
    bindings = {"candidate.service": b"unit", "candidate.prearm": b"prearm",
                "candidate.operator": b"operator", "candidate.deploy": b"deploy"}
    monkeypatch.setattr(adapter.stage, "_unit_file", Mock(return_value=b"unit"))
    monkeypatch.setattr(adapter, "read_file", Mock(side_effect=lambda p, *_: (
        b"prearm" if p == adapter._PREARM_UNIT else
        b"operator" if p == adapter._OLD_OPERATOR else b"deploy"
    )))
    monkeypatch.setattr(adapter, "prearm_state", Mock(return_value={}))
    monkeypatch.setattr(adapter.host, "_neighbor_unit", Mock(side_effect=neighbors.__getitem__))
    ctl = Mock(return_value="")
    monkeypatch.setattr(adapter.host, "_ctl", ctl)
    monkeypatch.setattr(adapter, "loaded", Mock(return_value={"pid": 202}))
    monkeypatch.setattr(adapter, "probe", Mock(return_value={}))
    monkeypatch.setattr(adapter, "http_sample", Mock(return_value={"ok": True}))
    monkeypatch.setattr(adapter.time, "monotonic", Mock(side_effect=range(0, 1000, 10)))
    monkeypatch.setattr(adapter.time, "sleep", Mock())
    journal = tmp_path / "journal"
    record = Mock()
    monkeypatch.setattr(adapter.host, "_record", record)
    result = adapter._resume_gateway(
        events=events, proof=saved, plan={"cohort": "a" * 40}, root=NEW, old=PRIOR,
        dependency=BUNDLE, prior_python="b" * 64, bindings=bindings, gid=0,
        journal=journal, verify_checkpoint=Mock(),
    )
    assert result == "COMPONENT_RUNTIME_ACCEPTED"
    assert record.call_args.args[1] == "COMPONENT_RUNTIME_ACCEPTED"
    assert record.call_args.kwargs["resumed_without_restart"] is True
    assert all(call.args[0] == "list-jobs" for call in ctl.call_args_list)
    monkeypatch.setattr(adapter, "read_file", Mock(return_value=b"wrong"))
    with pytest.raises(RuntimeError, match="RESUME_AUXILIARY_DRIFT"):
        adapter._resume_gateway(
            events=events, proof=saved, plan={"cohort": "a" * 40}, root=NEW, old=PRIOR,
            dependency=BUNDLE, prior_python="b" * 64, bindings=bindings, gid=0,
            journal=journal, verify_checkpoint=Mock(),
        )

def _gateway_transition_fixture(new=True, stopped_rollback=False):
    bindings = {f"{side}.{m}": f"{side}-{m}".encode()
                for side in ("prior", "candidate") for m in adapter._GATEWAY_MEMBERS}
    hashes = adapter._gateway_binding_hashes(bindings)
    before, after = ("prior", "candidate") if new else ("candidate", "prior")
    initial = dict(hashes[before])
    if stopped_rollback:
        initial["prearm"] = hashes["prior"]["prearm"]
        initial["operator"] = hashes["prior"]["operator"]
        initial["deploy"] = hashes["prior"]["deploy"]
    snapshot = {"kind": "STOPPED" if stopped_rollback else "RUNNING",
                "process": None if stopped_rollback else {"pid": 100}, "members": initial}
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    rows = [{"phase": prefix + "STOP_INTENT", "stop_snapshot": snapshot}]
    if not stopped_rollback:
        rows.append({"phase": adapter._GATEWAY_STOP_COMMAND})
    rows.extend([{"phase": adapter._GATEWAY_STOP_VERIFIED},
                 {"phase": prefix + "BINDING_INTENT"}])
    for member in adapter._GATEWAY_MEMBERS:
        rows.extend({"phase": phase, "member": member, "candidate": new}
                    for phase in (adapter._GATEWAY_MEMBER_INTENT, adapter._GATEWAY_MEMBER_VERIFIED))
    rows.append({"phase": prefix + "RELOAD_INTENT"})
    return bindings, hashes, rows, before, after


@pytest.mark.parametrize("new", [True, False])
@pytest.mark.parametrize("count", range(1, 12))
def test_gateway_early_each_durable_boundary(new, count):
    bindings, hashes, full, before, after = _gateway_transition_fixture(new)
    rows = full[:count]
    snapshot = rows[0]["stop_snapshot"]
    selected = {m: bindings[f"{after}.{m}"] for m in adapter._GATEWAY_MEMBERS}
    actual = {m: bindings[f"{before}.{m}"] for m in adapter._GATEWAY_MEMBERS}
    active = count == 1
    stale = True
    calls, records = [], []
    for row in rows:
        # Every durable intent might have completed before its verified record.
        if row["phase"] in (adapter._GATEWAY_MEMBER_INTENT, adapter._GATEWAY_MEMBER_VERIFIED):
            actual[row["member"]] = selected[row["member"]]

    def running():
        assert active
        return snapshot["process"]

    def stopped():
        assert not active

    def stop():
        nonlocal active
        assert active
        calls.append("stop")
        active = False

    def write(member):
        assert not active
        calls.append(member)
        actual[member] = selected[member]

    def reload():
        nonlocal stale
        calls.append("reload")
        stale = False

    def manager():
        assert not stale and actual == selected

    adapter._gateway_continue_early(
        rows=rows, new=new, hashes=hashes, selected=selected, read=lambda: dict(actual),
        guard=lambda: None, running=running, stopped=stopped, stop=stop, write=write,
        reload_needed=lambda: stale, reload=reload, manager=manager,
        start=lambda: calls.append("start"),
        record=lambda phase, **fields: records.append({"phase": phase, **fields}),
    )
    assert calls.count("stop") == int(count == 1)
    assert calls[-2:] == ["reload", "start"]
    assert all(calls.count(m) <= 1 for m in adapter._GATEWAY_MEMBERS)
    assert all(m not in calls for m in adapter._GATEWAY_MEMBERS
               if any(row.get("member") == m for row in rows))
    assert actual == selected
    assert records[-1]["phase"] == ("DEPLOY_" if new else "ROLLBACK_") + "START_INTENT"
    adapter._gateway_window(rows + records, new=new, hashes=hashes)


@pytest.mark.parametrize("member", adapter._GATEWAY_MEMBERS)
@pytest.mark.parametrize("written", [False, True])
def test_gateway_pending_cas_readback(member, written):
    bindings, hashes, full, before, after = _gateway_transition_fixture()
    n = next(i for i, row in enumerate(full)
             if row["phase"] == adapter._GATEWAY_MEMBER_INTENT and row["member"] == member)
    rows = full[:n+1]
    selected = {m: bindings[f"{after}.{m}"] for m in adapter._GATEWAY_MEMBERS}
    actual = {m: bindings[f"{before}.{m}"] for m in adapter._GATEWAY_MEMBERS}
    calls, records = [], []
    for row in rows:
        if row["phase"] == adapter._GATEWAY_MEMBER_VERIFIED:
            actual[row["member"]] = selected[row["member"]]
    if written:
        actual[member] = selected[member]

    def write(m):
        calls.append(m)
        actual[m] = selected[m]

    adapter._gateway_continue_members(
        rows, new=True, initial=hashes["prior"], selected=selected, read=lambda: dict(actual),
        stopped=lambda: None, write=write,
        record=lambda phase, **fields: records.append({"phase": phase, **fields}),
    )
    assert calls.count(member) == int(not written)
    assert records[0] == {"phase": adapter._GATEWAY_MEMBER_VERIFIED,
                          "member": member, "candidate": True}
    assert actual == selected


@pytest.mark.parametrize("fault", [
    "unknown_stop", "foreign_member", "unrecorded_member", "verified_member_drift",
    "wrong_order", "wrong_direction", "manager_drift", "guard_denied", "start_recorded",
])
def test_gateway_early_fail_closed(fault):
    bindings, hashes, full, before, after = _gateway_transition_fixture()
    count = {"unknown_stop": 2, "foreign_member": 4, "unrecorded_member": 4,
             "verified_member_drift": 6, "wrong_order": 5, "wrong_direction": 5,
             "manager_drift": 11, "guard_denied": 1, "start_recorded": 11}[fault]
    rows = full[:count]
    selected = {m: bindings[f"{after}.{m}"] for m in adapter._GATEWAY_MEMBERS}
    actual = {m: bindings[f"{before}.{m}"] for m in adapter._GATEWAY_MEMBERS}
    if fault == "foreign_member":
        actual["deploy"] = b"foreign"
    elif fault == "unrecorded_member":
        actual["deploy"] = selected["deploy"]
    elif fault == "wrong_order":
        rows[-1]["member"] = "deploy"
    elif fault == "wrong_direction":
        rows[-1]["candidate"] = False
    elif fault in ("manager_drift", "start_recorded"):
        actual = dict(selected)
    if fault == "start_recorded":
        rows.append({"phase": "DEPLOY_START_INTENT"})
    calls = []

    def guard():
        if fault == "guard_denied":
            raise RuntimeError("guard")

    def stopped():
        if fault == "unknown_stop":
            raise RuntimeError("still active")

    def manager():
        if fault == "manager_drift":
            raise RuntimeError("manager")

    with pytest.raises(RuntimeError):
        adapter._gateway_continue_early(
            rows=rows, new=True, hashes=hashes, selected=selected, read=lambda: dict(actual),
            guard=guard, running=lambda: {"pid": 100}, stopped=stopped,
            stop=lambda: calls.append("stop"), write=lambda m: calls.append(m),
            reload_needed=lambda: False, reload=lambda: calls.append("reload"),
            manager=manager, start=lambda: calls.append("start"), record=lambda *a, **k: None,
        )
    assert calls == []


@pytest.mark.parametrize("count", range(1, 11))
def test_gateway_rollback_from_partially_switched_stopped_predecessor(count):
    bindings, hashes, forward, _, _ = _gateway_transition_fixture()
    _, _, rollback, _, after = _gateway_transition_fixture(False, stopped_rollback=True)
    header = [{"phase": "ADMISSION"}, {"phase": "COMPONENT_PREPARED"}]
    # Forward service CAS completed, PREARM/marker have not been touched.
    events = header + forward[:6] + [
        {"phase": "COMPONENT_FAILURE_CAUSE:RuntimeError"},
        {"phase": "COMPONENT_FAILURE_RECONCILED"},
    ] + rollback[:count]
    assert adapter._gateway_early_route(events, hashes=hashes) == (False, rollback[:count])
    selected = {m: bindings[f"{after}.{m}"] for m in adapter._GATEWAY_MEMBERS}
    actual = {"service": bindings["candidate.service"],
              "prearm": bindings["prior.prearm"],
              "operator": bindings["prior.operator"],
              "deploy": bindings["prior.deploy"]}
    for row in rollback[:count]:
        if row["phase"] == adapter._GATEWAY_MEMBER_VERIFIED:
            actual[row["member"]] = selected[row["member"]]
    calls = []

    def forbidden():
        pytest.fail("stopped predecessor must not be stopped again")

    def write(member):
        calls.append(member)
        actual[member] = selected[member]

    adapter._gateway_continue_early(
        rows=rollback[:count], new=False, hashes=hashes, selected=selected,
        read=lambda: dict(actual), guard=lambda: None, running=forbidden,
        stopped=lambda: None, stop=forbidden, write=write,
        reload_needed=lambda: False, reload=forbidden, manager=lambda: None,
        start=lambda: calls.append("start"), record=lambda *a, **k: None,
    )
    assert calls == (["service"] if actual == selected and count < 5 else []) + ["start"]


def test_gateway_manager_checks_both_prearm_instances():
    from component_release_runtime import _full_unit_manager_matches

    template = (ROOT / adapter._PREARM_TEMPLATE).read_bytes()
    selected = {
        "service": unit_bytes((ROOT / adapter._DASH_TEMPLATE).read_bytes(),
                              NEW, BUNDLE, dashboard=True),
        "prearm": unit_bytes(template, NEW, BUNDLE, dashboard=False),
    }
    fields = {}
    for unit in (adapter._UNIT, *adapter._PREARM_INSTANCES):
        raw = selected["service"] if unit == adapter._UNIT else selected["prearm"].replace(
            b"%i", unit.split("@", 1)[1].removesuffix(".service").encode(),
        )
        cmd = next(x.removeprefix("ExecStart=") for x in raw.decode().splitlines()
                   if x.startswith("ExecStart="))
        fields[unit] = {"NeedDaemonReload": "no", "WorkingDirectory": str(NEW),
                        "ExecStart": ("{ path=" + cmd.split()[0] + " ; argv[]=" + cmd
                                      + " ; ignore_errors=no ; }")}
        assert _full_unit_manager_matches(fields[unit], raw)
    adapter._gateway_manager_matches(fields, selected)
    fields[adapter._PREARM_INSTANCES[1]]["ExecStart"] = fields[
        adapter._PREARM_INSTANCES[0]]["ExecStart"]
    with pytest.raises(RuntimeError, match="EARLY_MANAGER_DRIFT"):
        adapter._gateway_manager_matches(fields, selected)


@pytest.mark.parametrize("drift", ["none", "foreign_marker", "prearm", "boot"])
def test_gateway_early_adapter_reuses_existing_actuator(monkeypatch, tmp_path, drift):
    from unittest.mock import Mock

    boot = Path("/proc/sys/kernel/random/boot_id")
    if not boot.exists():
        pytest.skip("Linux boot identity")
    bindings, hashes, full, _, _ = _gateway_transition_fixture()
    rows = full[:4]  # stopped, no file intent yet
    events = [{"phase": "ADMISSION"}, {"phase": "COMPONENT_PREPARED"}] + rows
    neighbors = {"neighbor.service": {"pid": 500}}
    proof = {"binding_hashes": hashes, "migrations": "NONE", "neighbors": neighbors,
             "boot_id": boot.read_text().strip() if drift != "boot" else "foreign",
             "prearm": {"state": "unchanged"}, "manager_policy": {"policy": "unchanged"},
             "prior_process": rows[0]["stop_snapshot"]["process"]}
    actual = {m: bindings[f"prior.{m}"] for m in adapter._GATEWAY_MEMBERS}
    if drift == "foreign_marker":
        actual["deploy"] = b"foreign"
    monkeypatch.setattr(adapter.stage, "_next_monitor_neighbors", lambda _: tuple(neighbors))
    monkeypatch.setattr(adapter.host, "_neighbor_unit", neighbors.__getitem__)
    monkeypatch.setattr(adapter, "prearm_state",
                        lambda: {} if drift == "prearm" else proof["prearm"])
    monkeypatch.setattr(adapter, "_gateway_manager_policy",
                        lambda: (proof["manager_policy"], {}))
    monkeypatch.setattr(adapter, "_gateway_manager_matches", Mock())
    monkeypatch.setattr(adapter, "_gateway_read_members", lambda gid: dict(actual))
    monkeypatch.setattr(adapter.host, "_ctl", Mock(return_value=""))
    monkeypatch.setattr(adapter.host, "_unit", lambda _: {
        "ActiveState": "inactive", "SubState": "dead", "MainPID": "0",
    })
    monkeypatch.setattr(adapter.host, "_record", Mock())
    io = Mock()

    def switch(*, to_candidate):
        assert to_candidate
        actual["service"] = bindings["candidate.service"]

    io.switch.side_effect = switch
    monkeypatch.setattr(adapter, "FullUnitComponentBindings", Mock(return_value=io))

    def replace(path, prior, candidate, **kwargs):
        member = (
            "prearm" if path == adapter._PREARM_UNIT else
            "operator" if path == adapter._OLD_OPERATOR else "deploy"
        )
        assert actual[member] == prior
        actual[member] = candidate

    monkeypatch.setattr(adapter, "replace", replace)

    def run():
        adapter._resume_gateway_early(
            events=events, proof=proof, plan={}, root=NEW, old=PRIOR, dependency=BUNDLE,
            prior_python="a"*64, bindings=bindings, gid=0, journal=tmp_path / "journal",
            verify_checkpoint=Mock(), new=True, rows=rows,
        )

    if drift != "none":
        with pytest.raises(RuntimeError):
            run()
        io.switch.assert_not_called()
        io.start_owned.assert_not_called()
    else:
        run()
        io.switch.assert_called_once_with(to_candidate=True)
        io.start_owned.assert_called_once_with(candidate=True)
        io.stop_owned.assert_not_called()
        assert events[-1]["phase"] == "DEPLOY_START_INTENT"
        assert actual == {m: bindings[f"candidate.{m}"] for m in adapter._GATEWAY_MEMBERS}


def _gateway_import_row():
    return {"python": [3, 12, 3], "pq": 160004, "versions": {"psycopg": "3.1.17"},
            "consumer_digest": "a" * 64}


def test_gateway_successor_import_abi_does_not_treat_source_digest_as_abi():
    prior = _gateway_import_row()
    candidate = {**prior, "consumer_digest": "b" * 64}
    adapter._verify_import_abi(prior, candidate, source_successor=True)
    adapter._verify_import_abi(prior, prior, source_successor=False)
    with pytest.raises(RuntimeError, match="IMPORT_ABI_PARITY"):
        adapter._verify_import_abi(prior, candidate, source_successor=False)


@pytest.mark.parametrize(("change", "reason"), [
    ({"python": [3, 12, 4]}, "IMPORT_ABI_PARITY"),
    ({"pq": 170000}, "IMPORT_ABI_PARITY"),
    ({"versions": {"psycopg": "3.2.0"}}, "IMPORT_ABI_PARITY"),
    ({"consumer_digest": "invalid"}, "IMPORT_PROOF_FORMAT"),
    ({"unexpected": True}, "IMPORT_PROOF_FORMAT"),
])
def test_gateway_successor_import_abi_still_rejects_incompatible_proof(change, reason):
    prior = _gateway_import_row()
    with pytest.raises(RuntimeError, match=reason):
        adapter._verify_import_abi(
            prior, {**prior, "consumer_digest": "b" * 64, **change}, source_successor=True,
        )


def test_gateway_successor_import_abi_rejects_missing_proof_field():
    prior = _gateway_import_row()
    candidate = dict(prior)
    del candidate["consumer_digest"]
    with pytest.raises(RuntimeError, match="IMPORT_PROOF_FORMAT"):
        adapter._verify_import_abi(prior, candidate, source_successor=True)

"""Gateway dependency-only successor tests; no privileged or network operations."""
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
                "candidate.deploy": b"deploy"}
    monkeypatch.setattr(adapter.stage, "_unit_file", Mock(return_value=b"unit"))
    monkeypatch.setattr(adapter, "read_file", Mock(side_effect=lambda p, *_: (
        b"prearm" if p == adapter._PREARM_UNIT else b"deploy"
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

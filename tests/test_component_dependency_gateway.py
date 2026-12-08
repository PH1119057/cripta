"""Gateway dependency-only successor tests; no privileged or network operations."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_dependency_gateway as adapter  # noqa: E402
from component_release_runtime import gateway_dependency_binding  # noqa: E402
from bybit_workbench.gateway_dependency_binding import (  # noqa: E402
    dashboard_command,
    loader_argv,
    operator_command,
    unit_bytes,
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
    request = ROOT / "operations/infrastructure/component_release_request.json"
    plan = json.loads(request.read_bytes())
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

from __future__ import annotations

import json

import pytest

from bybit_workbench.component_identity_planner import IdentityBlocked, canonical, digest
from bybit_workbench import gateway_component_manifest as manifest
from bybit_workbench.gateway_component_manifest import checked_seal


def test_gateway_seal_rejects_changed_component() -> None:
    row = {"component_commit": "a" * 40, "global_cohort": "b" * 40}
    sealed = {**row, "seal_sha256": digest(canonical(row))}
    assert checked_seal(json.dumps(sealed).encode()) == sealed
    with pytest.raises(IdentityBlocked, match="GATEWAY_SEAL_DIGEST"):
        checked_seal(json.dumps({**sealed, "component_commit": "c" * 40}).encode())


def test_gateway_seal_rejects_absent_digest() -> None:
    with pytest.raises(IdentityBlocked, match="GATEWAY_SEAL_DIGEST"):
        checked_seal(b'{"component_commit":"a"}')


@pytest.mark.parametrize(("dbus_value", "missing", "expected"), [
    ("a(sb) 0", "EnvironmentFiles", None),
    ('a(sb) 1 "/etc/unreviewed.env" false', "EnvironmentFiles",
     "GATEWAY_UNIT_ENVIRONMENT_FILES"),
    ("a(sb) 0", "PrivateTmp", "GATEWAY_UNIT_FIELDS"),
])
def test_prearm_empty_envfiles_requires_typed_manager_evidence(
    dbus_value: str, missing: str, expected: str | None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    unit = "cripta-gateway-prearm@check.service"
    path = "/org/freedesktop/systemd1/unit/cripta_2dgateway_2dprearm_40check_2eservice"
    shown = {key: "" for key in manifest.UNIT_FIELDS if key != missing}

    def check_output(args: list[str], **kwargs: object) -> str:
        if args[0] == "systemctl":
            return "\n".join(f"{key}={value}" for key, value in shown.items())
        if args[2] == "call":
            assert args[-3:] == ["LoadUnit", "s", unit]
            return f'o "{path}"\n'
        assert args[-3:] == [path, "org.freedesktop.systemd1.Service", "EnvironmentFiles"]
        return dbus_value + "\n"

    monkeypatch.setattr(manifest.subprocess, "check_output", check_output)
    if expected is not None:
        with pytest.raises(IdentityBlocked, match=expected):
            manifest._effective_properties(unit)
    else:
        result = manifest._effective_properties(unit)
        assert set(result) == set(manifest.UNIT_FIELDS)
        assert result["EnvironmentFiles"] == ""


def test_dashboard_missing_envfiles_never_inferred(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = "\n".join(key + "=" for key in manifest.UNIT_FIELDS if key != "EnvironmentFiles")
    monkeypatch.setattr(manifest.subprocess, "check_output", lambda *a, **kw: raw)
    with pytest.raises(IdentityBlocked, match="GATEWAY_UNIT_FIELDS"):
        manifest._effective_properties("cripta-dashboard.service")

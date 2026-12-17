from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from bybit_workbench import gateway_component_manifest as manifest
from bybit_workbench import gateway_release_probe as probe
from bybit_workbench.component_identity_planner import IdentityBlocked, canonical, digest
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


def test_historical_safety_accepts_sealed_predecessor_observer_commit() -> None:
    stamp = datetime.now(UTC).isoformat()
    signed = {}
    consumers = {}
    for label, (account, connector) in probe.ACCOUNTS.items():
        signed[label] = {
            "account": account, "state": "FLAT", "observed_at": stamp,
            "uid_sha256": "a" * 64, "open_positions": 0, "open_orders": 0,
            "pending_commands": 0,
        }
        consumers[label] = {
            "account": account, "connector": connector, "cohort": probe.GLOBAL,
            "state": "READY", "observed_at": stamp,
        }
    row = {
        "checked_at": stamp, "signed": signed, "consumers": consumers,
        "status": {
            "observer": {"state": "R06_PG_NO_ORDER_SOURCE_ONLY",
                          "commit": "f" * 40, "observed_at": stamp},
            "exit": {"state": "P90_R06_EXIT_OWNER_READY_FLAT",
                      "commit": probe.GLOBAL, "observed_at": stamp},
        },
        "mainnet": False, "permissions": 0, "arms": 0,
        "account_arms": 0, "commands": 0,
    }
    with pytest.raises(IdentityBlocked, match="GATEWAY_STATUS_RECEIPT:observer"):
        probe.validate_safety_snapshot(row)
    probe.validate_safety_snapshot(row, historical=True)


def test_historical_compatibility_accepts_recorded_reader_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    root = tmp_path
    reader = "src/bybit_workbench/market_data/entry_publication_reader.py"
    roots = {}
    for label in (*probe.ROOTS, "GATEWAY"):
        path = root / ("a" * 40 if label != "GATEWAY" else "b" * 40)
        (path / reader).parent.mkdir(parents=True)
        (path / reader).write_bytes(b"historical-reader")
        roots[label] = path
    monkeypatch.setattr(probe, "ROOTS", {label: roots[label] for label in probe.ROOTS})
    stamp = datetime.now(UTC).isoformat()
    row = {
        "checked_at": stamp, "read_only": True, "producer": probe.MARKET,
        "source_session": "session", "index_sha256": digest(probe.INDEX_DEF.encode()),
        "readers": {
            label: {"root": str(path), "reader_sha256": digest(b"historical-reader"),
                    "publication_id": 1, "pin_digest": "a" * 64, "closed_scopes": 10}
            for label, path in roots.items()
        },
    }
    probe.validate_receipt(row, root=roots["GATEWAY"], historical=True)

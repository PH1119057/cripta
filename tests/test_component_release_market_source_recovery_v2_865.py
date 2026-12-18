"""#865 bounded recovery: exact byte delta, contained-only start and rollback."""
from __future__ import annotations

import importlib
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from market_source_historical_fixture import historical_bytes

from operations.infrastructure.market_source_stall_successor_865 import (
    normalize_historical_blob,
)

if sys.platform != "linux":
    pytest.skip("root-owned systemd component recovery requires Linux", allow_module_level=True)

recovery = importlib.import_module(
    "operations.infrastructure.component_release_market_source_recovery_v2_865"
)
v2 = importlib.import_module("operations.infrastructure.component_release_market_source_stage")
v1 = importlib.import_module(
    "operations.infrastructure.component_release_market_source_recovery_865"
)

ROOT = Path(__file__).resolve().parents[1]


def _old_unit() -> bytes:
    return v1._pinned_unit(v2.pinned_market_source_unit(
        (ROOT / "operations/systemd/cripta-native-public-trade-source.service").read_bytes()
    ))


def test_recovery_pins_only_reviewed_three_file_delta_and_existing_unit() -> None:
    import hashlib

    prior = {p: ("100644", "a" * 40) for p in recovery._OVERLAYS}
    prior["protected"] = ("100644", "b" * 40)
    new = {**prior, **{p: ("100644", oid) for p, oid in recovery._OVERLAYS.items()}}
    assert recovery._checked_delta(prior, new, prior) == new
    for path, oid in recovery._OVERLAYS.items():
        data = normalize_historical_blob(path, historical_bytes(path))
        assert hashlib.sha1(
            b"blob " + str(len(data)).encode() + b"\0" + data, usedforsecurity=False,
        ).hexdigest() == oid
    with pytest.raises(RuntimeError, match="UNREVIEWED_CLOSURE_DELTA"):
        recovery._checked_delta(prior, {**new, "protected": ("100644", "c" * 40)}, prior)
    with pytest.raises(RuntimeError, match="UNREVIEWED_CLOSURE_DELTA"):
        changed = {**new, next(iter(recovery._OVERLAYS)): ("100644", "d" * 40)}
        recovery._checked_delta(prior, changed, prior)
    base_unit = _old_unit()
    new = recovery._pinned_unit(base_unit)
    assert recovery._hash(base_unit) == recovery.BASE_UNIT_SHA
    assert new == base_unit.replace(recovery.BASE_SHA.encode(), recovery.PAYLOAD_SHA.encode())
    assert recovery.BASE_SHA.encode() not in new
    assert b"User=cripta" in new and b"NoNewPrivileges=true" in new
    assert b"EnvironmentFile=/etc/cripta/release.env" in new
    assert b"/srv/cripta/runtime/current" not in new
    with pytest.raises(RuntimeError, match="BASE_UNIT_BYTES_DRIFT"):
        recovery._pinned_unit(base_unit + b"\n")


def _flags() -> dict[str, int]:
    return dict.fromkeys(("gate", "permissions", "arms", "account_arms"), 0)


def test_stopped_gate_rejects_active_armed_or_wrong_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    unit = {"active": "inactive", "pid": 0, "restarts": 56, "sub": "dead"}
    state: dict[str, Any] = {
        "latest": [recovery.CONTAINED_SESSION, recovery.BASE_SHA, "GAP", "2026-11-29T19:51:10Z"],
        **_flags(),
    }
    calls: list[str] = []
    rail = SimpleNamespace(
        _UNIT="market-source",
        _systemd_state=lambda _u: dict(unit),
        _prove_no_active_native_writer=lambda: calls.append("NO_WRITER"),
        _prove_old_source_gap=lambda sid: calls.append(sid),
    )
    monkeypatch.setattr(recovery, "_probe", lambda *_a: dict(state))
    assert recovery._stopped(rail, initial=True)["latest"] == state["latest"]
    assert calls[0] == "NO_WRITER"
    unit.update(active="active", pid=99)
    with pytest.raises(RuntimeError, match="NOT_INACTIVE"):
        recovery._stopped(rail, initial=True)
    unit.update(active="inactive", pid=0)
    state["gate"] = 1
    with pytest.raises(RuntimeError, match="FINANCIAL_GATE_NOT_OFF"):
        recovery._stopped(rail, initial=True)
    state["gate"] = 0
    state["latest"] = ["b" * 32, recovery.BASE_SHA, "GAP", "2026-11-29T19:51:10Z"]
    with pytest.raises(RuntimeError, match="CONTAINED_GAP_NOT_PROVEN"):
        recovery._stopped(rail, initial=True)
    state["latest"] = [recovery.CONTAINED_SESSION, recovery.BASE_SHA, "ACTIVE", None]
    with pytest.raises(RuntimeError, match="CONTAINED_GAP_NOT_PROVEN"):
        recovery._stopped(rail, initial=True)


def _fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, list[str], Path, bytes]:
    calls: list[str] = []
    old = _old_unit()
    new = recovery._pinned_unit(old)
    unit_path = tmp_path / "active.service"
    unit_path.write_bytes(old)
    backup = tmp_path / "rollback.service"
    monkeypatch.setattr(recovery, "_ROLLBACK", backup)
    monkeypatch.setattr(recovery, "_JOURNAL", tmp_path / "journal.jsonl")
    state: dict[str, Any] = {
        "active": "inactive", "pid": 0, "restarts": 56, "sub": "dead",
        "latest": [recovery.CONTAINED_SESSION, recovery.BASE_SHA, "GAP", "2026-11-29T19:51:10Z"],
    }
    signed = {
        "account_position_counts": {"MAIN": 0, "SUB": 0},
        "account_position_identity_and_protection_sha256": {"MAIN": "a" * 64, "SUB": "b" * 64},
    }
    loaded = {"pid": 1234, "session": "c" * 32}

    def command(*args: str, timeout: int = 30) -> str:
        assert args[0] == "/usr/bin/systemctl"
        action = args[1]
        calls.append("SYSTEMD:" + action)
        if action == "start":
            assert args[2] == rail._UNIT and unit_path.read_bytes() == new
            state.update(active="active", pid=1234, restarts=0, sub="running",
                         latest=["c" * 32, recovery.PAYLOAD_SHA, "ACTIVE", None])
        elif action == "stop":
            assert args[2] == rail._UNIT
            state.update(active="inactive", pid=0, sub="dead",
                         latest=["c" * 32, recovery.PAYLOAD_SHA, "GAP", "2026-11-29T20:01:00Z"])
        else:
            assert action == "daemon-reload"
        return ""

    def systemd(_unit: str) -> dict[str, Any]:
        return {k: state[k] for k in ("active", "pid", "restarts", "sub")}

    def no_writer() -> None:
        assert state["active"] == "inactive" and state["latest"][2] == "GAP"
        calls.append("NO_WRITER")

    def gap(sid: str) -> None:
        assert sid == recovery.CONTAINED_SESSION or (
            state["latest"][0] == sid and state["latest"][2] == "GAP"
        )

    def equal(left: dict[str, Any], right: dict[str, Any]) -> None:
        assert left == right

    def write_file(path: Path, data: bytes, _mode: int) -> None:
        assert not path.exists()
        path.write_bytes(data)

    def probe(_rail: Any, program: str) -> dict[str, Any]:
        if program == recovery._STOPPED_PROBE:
            return {"latest": state["latest"], **_flags()}
        assert program == "ACTIVE_PROBE"
        return {"state": "ACTIVE", "source_commit": recovery.PAYLOAD_SHA,
                "session": loaded["session"], "advisory_owner_count": 1, **_flags()}

    def replace(data: bytes) -> None:
        calls.append("UNIT_REPLACE")
        unit_path.write_bytes(data)

    rail = SimpleNamespace(
        _UNIT="cripta-native-public-trade-source.service",
        _UNIT_PATH=unit_path, _SOURCE_PROBE="ACTIVE_PROBE",
        _exclusive_root_lock=nullcontext,
        _verify_fresh_backup=lambda: calls.append("BACKUP_VERIFIED"),
        _systemd_state=systemd, _prove_no_active_native_writer=no_writer,
        _prove_old_source_gap=gap, _signed_snapshot=lambda: signed,
        _verify_signed_equal=equal, _neighbors=lambda: {"Exit": (22, 0)},
        _write_file_exact=write_file, _unit_atomic_replace=replace,
        _command=command, _five_cursors_ready=lambda *_a: True,
    )
    monkeypatch.setattr(recovery, "_context", lambda: (None, rail, {}))
    monkeypatch.setattr(recovery, "_evidence", lambda *_a: ({}, {}, new))
    monkeypatch.setattr(recovery, "_inspect", lambda *_a: {})
    monkeypatch.setattr(recovery, "_regular", lambda path, *_a: path.read_bytes())
    monkeypatch.setattr(recovery, "_probe", probe)
    monkeypatch.setattr(recovery, "_register", lambda _r: calls.append("COMPATIBILITY_PASS"))
    monkeypatch.setattr(recovery, "_ready", lambda _r: loaded)
    monkeypatch.setattr(recovery, "_loaded", lambda _r: loaded)
    monkeypatch.setattr(recovery, "_journal", lambda phase, **_kw: calls.append("JOURNAL:" + phase))
    return rail, calls, unit_path, old


def test_recovery_starts_only_new_candidate_after_inactive_preflight(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    _rail, calls, unit, old = _fixture(monkeypatch, tmp_path)
    result = recovery.recover_once()
    assert result["state"] == "RECOVERY_CUTOVER_ACCEPTED"
    assert result["runtime_behavior_verified"] is False
    assert result["source_commit"] == recovery.PAYLOAD_SHA
    assert unit.read_bytes() == recovery._pinned_unit(old)
    assert calls.index("BACKUP_VERIFIED") < calls.index("UNIT_REPLACE")
    assert calls.index("COMPATIBILITY_PASS") < calls.index("UNIT_REPLACE")
    assert [c for c in calls if c.startswith("SYSTEMD:")] == [
        "SYSTEMD:daemon-reload", "SYSTEMD:start",
    ]
    assert calls[-1] == "JOURNAL:ACCEPTED"


def test_recovery_failure_restores_fe807_inactive_never_restarts_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    rail, calls, unit, old = _fixture(monkeypatch, tmp_path)

    def fail(_rail: Any) -> Any:
        raise RuntimeError("new not ready")

    monkeypatch.setattr(recovery, "_ready", fail)
    with pytest.raises(RuntimeError, match="RECOVERY_FAILED_BASE_RESTORED_INACTIVE"):
        recovery.recover_once()
    assert unit.read_bytes() == old
    assert rail._systemd_state(rail._UNIT)["active"] == "inactive"
    assert [c for c in calls if c.startswith("SYSTEMD:")] == [
        "SYSTEMD:daemon-reload", "SYSTEMD:start", "SYSTEMD:stop", "SYSTEMD:daemon-reload",
    ]
    assert calls[-1] == "JOURNAL:ROLLBACK_BASE_RESTORED_INACTIVE"


def test_unknown_start_is_not_repeated_or_blindly_rolled_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    rail, calls, unit, old = _fixture(monkeypatch, tmp_path)
    command = rail._command

    def unknown(*args: str, timeout: int = 30) -> str:
        if args[1] == "start":
            calls.append("SYSTEMD:start")
            raise subprocess.TimeoutExpired(args, timeout)
        return command(*args, timeout=timeout)

    rail._command = unknown
    with pytest.raises(RuntimeError, match="MUTATION_OUTCOME_UNKNOWN_RECONCILE_FIRST"):
        recovery.recover_once()
    assert unit.read_bytes() == recovery._pinned_unit(old)
    assert [c for c in calls if c.startswith("SYSTEMD:")] == [
        "SYSTEMD:daemon-reload", "SYSTEMD:start",
    ]
    assert calls[-1] == "JOURNAL:MUTATION_OUTCOME_UNKNOWN"


def test_active_or_armed_baseline_never_replaces_unit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    rail, calls, unit, old = _fixture(monkeypatch, tmp_path)
    rail._systemd_state = lambda _u: {"active": "active", "pid": 99}
    with pytest.raises(RuntimeError, match="CONTAINED_UNIT_NOT_INACTIVE"):
        recovery.recover_once()
    assert unit.read_bytes() == old
    assert not any(c.startswith("SYSTEMD:") for c in calls)

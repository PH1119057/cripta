"""Offline tests for the GAP successor; no real service, DB writer or signed IPC."""

from __future__ import annotations

import copy
import importlib
import json
import subprocess
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "linux":
    pytest.skip("Linux systemd component", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
ctl = importlib.import_module("component_release_observer_gap_recovery_865")
gap = importlib.import_module("observer_gap_acceptance_865")
SESSION = "054434dc61584053b74feab94025e3e8"


def test_exact_unit_scope():
    # All preceding unit transformations are the preserved historical rails.
    previous = importlib.import_module("component_release_observer_dispatch_expiry_865")
    closed = importlib.import_module("component_release_observer_closed_ref_recovery_865")
    first = importlib.import_module("component_release_observer_865")
    unit = (ROOT / "operations/systemd/cripta-universal-entry-observer.service").read_bytes()
    old = previous.build_unit(closed.build_unit(first.build_unit(unit)))
    assert ctl._hash(old) == ctl.OLD_UNIT_SHA
    assert ctl.build_unit(old) == old.replace(ctl.PREVIOUS.encode(), ctl.PAYLOAD.encode())
    with pytest.raises(RuntimeError, match="UNIT_TEMPLATE_DRIFT"):
        ctl.build_unit(old + b"\n")


def test_source_selected_once_not_hardcoded(monkeypatch):
    monkeypatch.setattr(ctl, "SOURCE_SESSION", "")
    monkeypatch.setattr(ctl, "_source", lambda _: {})
    source = {"session": "1" * 32, "state": "ACTIVE", "source_commit": ctl.PRODUCER}
    monkeypatch.setattr(ctl, "_probe", lambda *_: source)
    rail = SimpleNamespace(_SOURCE_PROBE="fixture")
    ctl._pin_source(rail)
    assert ctl.SOURCE_SESSION == "1" * 32
    with pytest.raises(RuntimeError, match="SOURCE_ALREADY_PINNED"):
        ctl._pin_source(rail)


@pytest.mark.parametrize("session", [None, "bad", ctl._PRIOR_SESSION])
def test_source_pin_rejects_unknown_or_previous(monkeypatch, session):
    monkeypatch.setattr(ctl, "SOURCE_SESSION", "")
    monkeypatch.setattr(
        ctl,
        "_probe",
        lambda *_: {
            "session": session,
            "state": "ACTIVE",
            "source_commit": ctl.PRODUCER,
        },
    )
    with pytest.raises(RuntimeError, match="ACTIVE_SOURCE_PIN_UNVERIFIED"):
        ctl._pin_source(SimpleNamespace(_SOURCE_PROBE="fixture"))


def test_registration_only_new_exact_row():
    before = {"registrations": [[ctl.PREVIOUS, ctl._DIGEST, "hash"]], "history": "a"}
    after = copy.deepcopy(before)
    after["registrations"].append([ctl.PAYLOAD, ctl._DIGEST, "new"])
    ctl._registration_parity(before, after)
    for bad in (
        {"registrations": after["registrations"], "history": "b"},
        {"registrations": [[ctl.PAYLOAD, ctl._DIGEST, "new"]], "history": "a"},
        {
            "registrations": before["registrations"] + [["foreign", ctl._DIGEST, "new"]],
            "history": "a",
        },
    ):
        with pytest.raises(RuntimeError, match="REGISTRATION_PARITY_DRIFT"):
            ctl._registration_parity(before, bad)


def test_preparing_status_is_not_ready(monkeypatch, tmp_path):
    monkeypatch.setattr(ctl, "SOURCE_SESSION", SESSION)
    monkeypatch.setattr(ctl, "_GAP", gap)
    path = tmp_path / "status.json"
    monkeypatch.setattr(ctl, "_STATUS", path)
    now = datetime.now(UTC)
    status = {
        "state": "R06_PG_NO_ORDER_PREPARING",
        "source_commit": ctl.PAYLOAD,
        "observer_epoch_id": None,
        "active_strategies": 0,
        "observer_ready": False,
        "trading_effect": "NONE",
        "symbols": sorted(ctl._SYMBOLS),
        "updated_at": now.isoformat(),
    }
    path.write_text(json.dumps(status))
    assert ctl._status_for_startup(now - timedelta(seconds=1))[0] is False
    status["source_commit"] = "foreign"
    path.write_text(json.dumps(status))
    with pytest.raises(RuntimeError, match="STARTUP_STATUS_IDENTITY_DRIFT"):
        ctl._status_for_startup(now - timedelta(seconds=1))


def test_publication_age_wait_rejects_stale_decision(monkeypatch):
    monkeypatch.setattr(ctl, "SOURCE_SESSION", SESSION)
    monkeypatch.setattr(ctl, "_GAP", gap)
    now = datetime.now(UTC)
    status = {
        "state": "R06_PG_NO_ORDER_DEGRADED",
        "source_commit": ctl.PAYLOAD,
        "observer_epoch_id": SESSION,
        "active_strategies": 2,
        "observer_ready": False,
        "trading_effect": "NONE",
        "symbols": sorted(ctl._SYMBOLS),
        "reason": "R06_PUBLICATION_AGE_WAIT",
        "updated_at": now.isoformat(),
        "sensor_status": {
            "financial_ready": False,
            "last_accepted_publication_id": 100,
            "publication_age_wait": {
                "source_session_id": SESSION,
                "producer_release_commit": ctl.PRODUCER,
                "publication_id": 101,
                "publication_as_of": (now - timedelta(seconds=6)).isoformat(),
                "observed_at": now.isoformat(),
                "age_seconds": 6,
                "max_age_seconds": 5,
                "wait_elapsed_seconds": 1,
            },
        },
    }
    assert ctl._ready_status(status) is False
    ctl._assert_degraded_fence({"rows": [{"last_publication_id": 100}]}, status)
    status["sensor_status"]["publication_age_wait"]["wait_elapsed_seconds"] = 30
    with pytest.raises(gap.GapEvidenceBlocked):
        ctl._ready_status(status)


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """All external side effects are explicitly mocked and audited."""
    calls = []
    old = b"previous-unit"
    unit = tmp_path / "observer.service"
    unit.write_bytes(old)
    root = tmp_path / "release"
    root.mkdir()
    new = b"candidate-unit"
    (root / "pinned_observer.service").write_bytes(new)
    status_path = tmp_path / "status.json"
    status_path.write_text("{}")
    rollback = tmp_path / "rollback.service"
    journal = tmp_path / "journal"
    loaded = tmp_path / "loaded"
    now = datetime.now(UTC)
    state = {"pid": 0, "active": "failed", "sub": "failed", "restarts": 0}
    before = {"history": {"checkpoints": "h"}, "registrations": [[ctl.PREVIOUS, ctl._DIGEST, "h"]]}
    after = copy.deepcopy(before)
    after["registrations"].append([ctl.PAYLOAD, ctl._DIGEST, "h2"])
    signed = {"account_position_counts": {"MAIN": 0, "SUB": 0}}
    flat = {
        k: {"state": "FLAT", "positions": 0, "orders": 0, "commands": 0} for k in ("MAIN", "SUB")
    }

    def command(*args, **_kwargs):
        calls.append(args)
        if args[:2] == ("/usr/bin/systemctl", "start"):
            state.update(pid=17, active="active", sub="running")
        elif args[:2] == ("/usr/bin/systemctl", "stop"):
            state.update(pid=0, active="inactive", sub="dead")
        return ""

    def write(path, contents, _mode):
        calls.append(("write", path.name))
        path.write_bytes(contents)

    rail = SimpleNamespace(
        _exclusive_root_lock=nullcontext,
        _systemd_state=lambda _unit: dict(state),
        _verify_fresh_backup=lambda: calls.append("backup"),
        _command=command,
        _write_file_exact=write,
        _verify_signed_equal=lambda *_: calls.append("signed_equal"),
    )
    for attr, value in {
        "_UNIT_PATH": unit,
        "_ROOT": root,
        "_ROLLBACK": rollback,
        "_JOURNAL": journal,
        "_LOADED": loaded,
        "_STATUS": status_path,
        "OLD_UNIT_SHA": ctl._hash(old),
        "SOURCE_SESSION": SESSION,
        "_GAP": gap,
    }.items():
        monkeypatch.setattr(ctl, attr, value)
    monkeypatch.setattr(ctl, "_context", lambda: (None, rail, None, {}))
    monkeypatch.setattr(ctl, "_prior_evidence", lambda: None)
    monkeypatch.setattr(ctl, "_previous", lambda *_: None)
    monkeypatch.setattr(ctl, "_pin_source", lambda *_: None)
    monkeypatch.setattr(ctl, "_source", lambda *_: {})
    monkeypatch.setattr(ctl, "_packaged_python", lambda *_: {"sha": "fixture"})
    monkeypatch.setattr(ctl, "_baseline", lambda *_: None)
    monkeypatch.setattr(ctl, "_neighbors", lambda *_: {"other": "unchanged"})
    monkeypatch.setattr(ctl, "_global", lambda: {"global": "unchanged"})
    monkeypatch.setattr(ctl, "_signed", lambda *_: signed)
    monkeypatch.setattr(ctl, "_signed_flat", lambda: flat)
    monkeypatch.setattr(ctl, "_regular", lambda path, *_: path.read_bytes())
    monkeypatch.setattr(ctl, "_stage", lambda *_: calls.append("stage") or {})
    monkeypatch.setattr(
        ctl,
        "_candidate_ready",
        lambda *_: {
            "source_commit": ctl.PAYLOAD,
            "producer": ctl.PRODUCER,
            "session": SESSION,
            "bundles": 2,
            "symbols": sorted(ctl._SYMBOLS),
        },
    )
    monkeypatch.setattr(ctl, "_register", lambda: calls.append("register") or {})
    monkeypatch.setattr(
        ctl, "_db_probe", lambda *_: copy.deepcopy(after if "register" in calls else before)
    )
    monkeypatch.setattr(ctl, "_event", lambda phase, **_data: calls.append(phase))
    monkeypatch.setattr(ctl, "_replace_unit", lambda raw: unit.write_bytes(raw))
    monkeypatch.setattr(ctl, "_converge", lambda *_: (17, 123, None))
    monkeypatch.setattr(ctl, "_loaded", lambda *_: 17)
    monkeypatch.setattr(ctl, "_ready_status", lambda *_: True)
    monkeypatch.setattr(ctl, "_progress", lambda *_, **_kw: True)
    monkeypatch.setattr(ctl, "_closed_ref_events", lambda *_: {})
    monkeypatch.setattr(ctl, "_age_events", lambda *_: {})
    monkeypatch.setattr(
        ctl,
        "_sample_predicate",
        lambda *_, **kw: "STARTUP_READY" if kw.get("startup") else "STABILITY_READY",
    )
    # The mock stability clock advances by five minutes per sample.
    clock = [0.0]

    def sleep(_seconds):
        clock[0] += 300.0

    monkeypatch.setattr(ctl.time, "sleep", sleep)
    monkeypatch.setattr(ctl.time, "monotonic", lambda: clock[0])

    last = [None]

    def sample(*_, **_kw):
        pub = 100 + int(clock[0] / 300)
        d = copy.deepcopy(after)
        d.update(
            rows=[{"last_publication_id": pub}, {"last_publication_id": pub}],
            transitions=[{}, {}],
            observer_locks=1,
            boundaries={"5": str(pub).zfill(5), "15": str(pub // 3).zfill(5)},
        )
        last[0] = copy.deepcopy(d)
        return {}, d

    monkeypatch.setattr(
        ctl,
        "_db_probe",
        lambda *_: copy.deepcopy(
            last[0]
            if state["active"] == "active" and last[0] is not None
            else (after if "register" in calls else before)
        ),
    )
    monkeypatch.setattr(ctl, "_sample", sample)
    monkeypatch.setattr(ctl, "_wait_startup", lambda collect, *_args: collect()[0])
    return SimpleNamespace(
        calls=calls,
        unit=unit,
        old=old,
        new=new,
        state=state,
        before=before,
        after=after,
        rail=rail,
        now=now,
        loaded=loaded,
    )


def test_signed_failure_blocks_before_staging(offline, monkeypatch):
    monkeypatch.setattr(ctl, "_signed_flat", lambda: {})
    with pytest.raises(RuntimeError, match="SIGNED_FLAT_NOT_VERIFIED"):
        ctl.run_once()
    assert "stage" not in offline.calls
    assert "register" not in offline.calls
    assert offline.unit.read_bytes() == offline.old


def test_registration_failure_never_starts_service(offline, monkeypatch):
    def reject():
        raise RuntimeError("REGISTRATION_FAILURE")

    monkeypatch.setattr(ctl, "_register", reject)
    with pytest.raises(RuntimeError, match="REGISTRATION_FAILURE"):
        ctl.run_once()
    assert offline.unit.read_bytes() == offline.old
    assert not any(
        isinstance(x, tuple) and x[:2] == ("/usr/bin/systemctl", "start") for x in offline.calls
    )
    assert "PRE_CUTOVER_FAILED_RECONCILE_REGISTRATION" in offline.calls


def test_timeout_records_unknown_no_duplicate(offline, monkeypatch):
    def reject(*_args):
        raise subprocess.TimeoutExpired("fixture", 1)

    monkeypatch.setattr(ctl, "_converge", reject)
    with pytest.raises(RuntimeError, match="OUTCOME_UNKNOWN_RECONCILE_FIRST"):
        ctl.run_once()
    assert "OUTCOME_UNKNOWN" in offline.calls
    assert "ROLLED_BACK_INACTIVE" not in offline.calls
    assert offline.calls.count(("/usr/bin/systemctl", "start", ctl._UNIT)) == 1


def test_known_failure_restores_only_observer_inactive(offline, monkeypatch):
    def reject(*_args):
        raise RuntimeError("ENTRY_OBSERVER_865_FIXTURE_FAILURE")

    monkeypatch.setattr(ctl, "_converge", reject)
    monkeypatch.setattr(
        ctl,
        "_db_probe",
        lambda *_: (
            {**offline.after, "observer_locks": 0, "rows": [], "transitions": []}
            if offline.state["active"] == "inactive"
            else copy.deepcopy(offline.after if "register" in offline.calls else offline.before)
        ),
    )
    with pytest.raises(RuntimeError, match="FAILED_ROLLED_BACK_INACTIVE"):
        ctl.run_once()
    assert offline.unit.read_bytes() == offline.old
    assert offline.state["active"] == "inactive"
    assert "ROLLBACK_SAFETY_VERIFIED" in offline.calls
    assert offline.calls.count(("/usr/bin/systemctl", "stop", ctl._UNIT)) == 1


def test_full_simulated_stability_acceptance(offline):
    result = ctl.run_once()
    assert result["state"] == "OBSERVER_GAP_RECOVERY_PASS"
    assert result["stability_seconds"] >= 1800
    assert len(result["boundaries"]["5"]) >= 7
    assert len(result["boundaries"]["15"]) >= 3
    assert offline.unit.read_bytes() == offline.new
    assert offline.loaded.is_file()
    assert offline.calls.count(("/usr/bin/systemctl", "start", ctl._UNIT)) == 1
    assert "ACCEPTED" in offline.calls

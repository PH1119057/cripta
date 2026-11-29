"""#865 independent producer release: pure causal simulated cutover/rollback."""
from __future__ import annotations

import importlib
import json
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "linux":
    pytest.skip("root-owned systemd component release requires Linux", allow_module_level=True)

package = importlib.import_module(
    "operations.infrastructure.component_release_market_source_stage"
)
rail = importlib.import_module(
    "operations.infrastructure.component_release_market_source_transition"
)


def test_source_old_epoch_must_be_durable_gap_with_ended_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert rail.SOURCE_SHA != rail.LEGACY_SHA
    session = "a" * 32
    monkeypatch.setattr(rail, "_command", lambda *_a, **_kw:
                        json.dumps({"state":"GAP","ended_at":
                                    "2026-11-23T17:00:01+00:00"}))
    rail._prove_old_source_gap(session)
    for state, ended in (("ACTIVE",None),("GAP",None),("STOPPED",None)):
        monkeypatch.setattr(
            rail, "_command", lambda *_a, state=state, ended=ended, **_kw:
            json.dumps({"state":state,"ended_at":ended}),
        )
        with pytest.raises(RuntimeError, match="GAP_NOT_PROVEN"):
            rail._prove_old_source_gap(session)
    with pytest.raises(RuntimeError, match="OLD_EPOCH_IDENTITY_INVALID"):
        rail._prove_old_source_gap("../../unsafe")


def _cutover_fixture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> tuple[dict[str,object], list[str]]:
    root = tmp_path / "component"
    root.mkdir()
    (root / "pinned-market-source.service").write_bytes(b"new-unit")
    old=(
        Path(__file__).resolve().parents[1]
        / "operations/systemd/cripta-native-public-trade-source.service"
    ).read_bytes()
    backup=tmp_path/"old-unit.service"
    backup.write_bytes(old)
    unit=tmp_path/"active-unit.service"
    unit.write_bytes(old)
    now = datetime.now(UTC)
    state={
        "pid":100,"active":"active",
        "advisory_owner_count":1,
        "opened_at":(now-timedelta(seconds=2)).isoformat(),
        "last_accepted_at":now.isoformat(),
        "symbol_accepted":dict.fromkeys(rail._SYMBOLS, now.isoformat()),
        "session":"a"*32,"source_commit":rail.LEGACY_SHA,
        "gate":False,"permissions":0,"arms":0,"account_arms":0,
    }
    calls: list[str] = []
    monkeypatch.setattr(rail, "_ROOT",root)
    monkeypatch.setattr(rail, "_ROLLBACK",backup)
    monkeypatch.setattr(rail, "_UNIT_PATH",unit)
    monkeypatch.setattr(rail, "_JOURNAL",tmp_path/"no-existing-journal")
    monkeypatch.setattr(rail.os, "geteuid",lambda:0)
    monkeypatch.setattr(rail.grp,"getgrnam",lambda _n:SimpleNamespace(gr_gid=100))
    monkeypatch.setattr(rail,"_expected_dir",lambda *_a,**_k:None)
    monkeypatch.setattr(rail,"verify_sealed_market_source_controller",lambda:None)
    monkeypatch.setattr(rail,"_source_exact",lambda:b"exact")
    monkeypatch.setattr(rail,"inspect_prepared_market_source",lambda:{})
    monkeypatch.setattr(rail,"_verify_fresh_backup",lambda:calls.append("BACKUP_VERIFIED"))
    monkeypatch.setattr(rail,"_prove_no_active_native_writer",lambda:calls.append("NO_ACTIVE_WRITER"))
    monkeypatch.setattr(
        rail,"_register_scoped_source_compatibility",
        lambda:calls.append("EXACT_CANONICAL_SOURCE_COMPATIBILITY_PASS"),
    )
    monkeypatch.setattr(rail,"_old_unit",lambda:old)
    monkeypatch.setattr(rail,"pinned_market_source_unit",lambda *_a: b"new-unit")
    monkeypatch.setattr(rail,"_exclusive_root_lock",nullcontext)
    monkeypatch.setattr(rail,"_signed_snapshot",lambda:{"proven":True})
    monkeypatch.setattr(rail,"_verify_signed_equal",
                        lambda x,y: (_ for _ in ()).throw(
                            AssertionError("signed changed")) if x!=y else None)
    monkeypatch.setattr(rail,"_neighbors",lambda:{"Entry":(101,0),
                                               "Exit":(102,0),
                                               "Private":(103,0)})
    monkeypatch.setattr(rail,"_read_cr_session",lambda:{
        k:v for k,v in state.items() if k in (
            "session","source_commit","gate","permissions","arms","account_arms",
            "advisory_owner_count","opened_at","last_accepted_at","symbol_accepted",
        )
    })
    monkeypatch.setattr(rail,"_systemd_state",lambda _u:{
        "pid":state["pid"],"active":state["active"],"restarts":0,"sub":"running"
    })
    monkeypatch.setattr(rail,"_prove_old_source_gap",lambda sid:
                        calls.append("DURABLE_GAP:"+sid))
    monkeypatch.setattr(rail,"_append_event",lambda phase,**_kw:
                        calls.append("JOURNAL:"+phase))
    monkeypatch.setattr(rail,"_unit_atomic_replace",lambda blob:
                        (calls.append("UNIT_REPLACE"),unit.write_bytes(blob)))
    monkeypatch.setattr(rail,"_native_ready",lambda _commit,**_kw:{
        "pid":state["pid"],"session":state["session"],
    })
    def systemctl(*args: str, timeout: int=30) -> str:
        assert args[:1]==("/usr/bin/systemctl",)
        operation=args[1]
        calls.append("SYSTEMD:"+operation)
        if operation=="stop":
            assert args[2]==rail._UNIT
            state["active"]="inactive"
            state["pid"]=0
        elif operation=="start":
            assert args[2]==rail._UNIT
            state["active"]="active"
            state["pid"]=200
            state["session"]="b"*32
            state["source_commit"]=(
                rail.SOURCE_SHA if unit.read_bytes()==b"new-unit"
                else rail.LEGACY_SHA
            )
        elif operation=="daemon-reload":
            assert len(args)==2
        else:
            raise AssertionError("UNRELATED_SERVICE_MUTATION")
        return ""
    monkeypatch.setattr(rail,"_command",systemctl)
    return state,calls


def test_scoped_source_only_cutover_keeps_entry_exit_private_and_signed(
    monkeypatch: pytest.MonkeyPatch,tmp_path: Path,
) -> None:
    state,calls=_cutover_fixture(monkeypatch,tmp_path)
    result=rail.cutover_market_source_once()
    assert result["state"]=="MARKET_SOURCE_ONLY_CUTOVER_ACCEPTED"
    assert result["neighbor_units_unchanged"] is True
    assert result["signed_private_protection_unchanged"] is True
    assert result["old_epoch_not_inherited"] is True
    assert state["source_commit"]==package.SOURCE_SHA
    assert calls.count("DURABLE_GAP:"+"a"*32)==1
    assert calls.index("BACKUP_VERIFIED") < calls.index("SYSTEMD:stop")
    assert calls.index("NO_ACTIVE_WRITER") < calls.index("UNIT_REPLACE")
    assert [x for x in calls if x.startswith("SYSTEMD:")]==[
        "SYSTEMD:stop","SYSTEMD:daemon-reload","SYSTEMD:start",
    ]
    assert calls[-1]=="JOURNAL:ACCEPTED"


def test_scoped_source_cutover_failure_triggers_old_rollback_gate(
    monkeypatch: pytest.MonkeyPatch,tmp_path: Path,
) -> None:
    state,calls=_cutover_fixture(monkeypatch,tmp_path)
    invoked: list[str]=[]
    monkeypatch.setattr(
        rail,"_native_ready",
        lambda *_a,**_k: (_ for _ in ()).throw(RuntimeError("new not ready")),
    )
    def approved_rollback(
        previous_session: str, previous_pid: int, *,
        expected_neighbors: dict[str, object],
        expected_signed: dict[str, object],
        expected_financial: dict[str, object],
    ) -> bool:
        assert expected_neighbors=={
            "Entry":(101,0),"Exit":(102,0),"Private":(103,0)
        }
        assert expected_signed=={"proven":True}
        assert expected_financial=={
            "gate":False,"permissions":0,"arms":0,"account_arms":0
        }
        invoked.append(f"{previous_session}:{previous_pid}")
        return True

    monkeypatch.setattr(rail,"_unit_rollback_to_old",approved_rollback)
    with pytest.raises(RuntimeError,match="RELEASE_FAILED_OLD_SOURCE_RECOVERED"):
        rail.cutover_market_source_once()
    assert invoked==["a"*32+":100"]
    assert "JOURNAL:ACCEPTED" not in calls
    assert "SYSTEMD:start" in calls


def test_no_cutover_if_old_source_or_candidate_unknown(
    monkeypatch: pytest.MonkeyPatch,tmp_path: Path,
) -> None:
    state,calls=_cutover_fixture(monkeypatch,tmp_path)
    state["active"]="failed"
    with pytest.raises(RuntimeError,match="OLD_SOURCE_UNIT_NOT_ACTIVE"):
        rail.cutover_market_source_once()
    assert "SYSTEMD:stop" not in calls


def test_real_rollback_fails_closed_when_signed_protection_changes(
    monkeypatch: pytest.MonkeyPatch,tmp_path: Path,
) -> None:
    state,calls=_cutover_fixture(monkeypatch,tmp_path)
    monkeypatch.setattr(rail,"_signed_snapshot",lambda:{"proven":False})
    success=rail._unit_rollback_to_old(
        previous_session="a"*32,previous_pid=100,
        expected_neighbors={"Entry":(101,0),"Exit":(102,0),"Private":(103,0)},
        expected_signed={"proven":True},
        expected_financial={
            "gate":False,"permissions":0,"arms":0,"account_arms":0,
        },
    )
    assert success is False
    assert state["source_commit"]==rail.LEGACY_SHA
    assert "JOURNAL:ROLLBACK_UNKNOWN" in calls
    assert "JOURNAL:ROLLBACK_OLD_PROCESS_RECOVERED" not in calls


def test_source_compatibility_must_precede_any_old_writer_stop(
    monkeypatch: pytest.MonkeyPatch,tmp_path: Path,
) -> None:
    _,calls=_cutover_fixture(monkeypatch,tmp_path)
    monkeypatch.setattr(
        rail,"_register_scoped_source_compatibility",
        lambda: (_ for _ in ()).throw(
            RuntimeError("P90_SOURCE_COMPATIBILITY_UNVERIFIED")
        ),
    )
    with pytest.raises(RuntimeError,match="SOURCE_COMPATIBILITY_UNVERIFIED"):
        rail.cutover_market_source_once()
    assert not any(x.startswith("SYSTEMD:") for x in calls)
    assert "JOURNAL:BASELINE" not in calls


def test_compatibility_actor_is_exact_canonical_serializable_insert_only() -> None:
    program=rail._SOURCE_COMPATIBILITY_PREPARATION
    compile(program,"P90_SOURCE_COMPATIBILITY_PROGRAM","exec")
    assert "register_real_source_compatibility(" in program
    assert "inspect_real_source_identity(" in program
    assert "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, READ WRITE" in program
    assert "P90_REAL_SOURCE_COMPATIBILITY_RELEASE_NOT_REGISTERED" in program
    assert "P90_SOURCE_COMPATIBILITY_FINANCIAL_GATE_NOT_OFF" in program
    assert "PRODUCER_UNAPPROVED" in program
    assert "mainnet" in program
    assert "pybit" not in program
    assert "systemctl" not in program


def _ready_state() -> dict[str, object]:
    now = datetime.now(UTC)
    return {
        "session":"b"*32, "source_commit":rail.SOURCE_SHA, "advisory_owner_count":1,
        "opened_at":(now-timedelta(seconds=10)).isoformat(),
        "last_accepted_at":now.isoformat(),
        "symbol_accepted":dict.fromkeys(rail._SYMBOLS, now.isoformat()),
    }


def test_fifth_cursor_after_old_45_second_deadline_is_not_false_failure(monkeypatch) -> None:
    elapsed = [0]
    state = _ready_state()
    loaded = {"pid":200, "session":"b"*32}
    def probe():
        row = dict(state)
        if elapsed[0] < 60:
            row["symbol_accepted"] = {
                key: value for key, value in state["symbol_accepted"].items()
                if key != "LTCUSDT"
            }
        return row
    monkeypatch.setattr(rail, "_read_cr_session", probe)
    monkeypatch.setattr(rail, "_status_current", lambda *_a, **_k: loaded)
    monkeypatch.setattr(rail, "time", SimpleNamespace(
        monotonic=lambda: elapsed[0], sleep=lambda delay: elapsed.__setitem__(0, elapsed[0]+delay),
    ))
    assert rail._native_ready(rail.SOURCE_SHA, before_session="a"*32, before_pid=100) == loaded
    assert elapsed[0] == 60


def test_missing_or_pre_epoch_cursor_and_missing_lock_remain_blocked(monkeypatch) -> None:
    state = _ready_state()
    loaded = {"pid":200, "session":"b"*32}
    now = datetime.now(UTC)
    assert rail._five_cursors_ready(state, loaded, rail.SOURCE_SHA, now)
    missing = dict(state)
    missing["symbol_accepted"] = {
        key: value for key, value in state["symbol_accepted"].items() if key != "LTCUSDT"
    }
    assert not rail._five_cursors_ready(missing, loaded, rail.SOURCE_SHA, now)
    stale = dict(state)
    stale["symbol_accepted"] = {
        **state["symbol_accepted"], "LTCUSDT":(now-timedelta(seconds=120)).isoformat(),
    }
    assert not rail._five_cursors_ready(stale, loaded, rail.SOURCE_SHA, now)
    assert not rail._five_cursors_ready(
        {**state, "advisory_owner_count":0}, loaded, rail.SOURCE_SHA, now,
    )
    elapsed = [0]
    monkeypatch.setattr(rail, "_read_cr_session", lambda: missing)
    monkeypatch.setattr(rail, "_status_current", lambda *_a, **_k: loaded)
    monkeypatch.setattr(rail, "time", SimpleNamespace(
        monotonic=lambda: elapsed[0], sleep=lambda delay: elapsed.__setitem__(0, elapsed[0]+delay),
    ))
    with pytest.raises(RuntimeError, match="FIVE_SYMBOL_NATIVE_LIVENESS_NOT_VERIFIED"):
        rail._native_ready(rail.SOURCE_SHA, before_session="a"*32, before_pid=100)
    assert elapsed[0] == rail._READY_WAIT_SECONDS


def test_live_gate_or_backup_failure_precedes_any_stop(monkeypatch, tmp_path) -> None:
    state, calls = _cutover_fixture(monkeypatch, tmp_path)
    state["gate"] = 1
    with pytest.raises(RuntimeError, match="REQUIRES_DISARMED_GATE"):
        rail.cutover_market_source_once()
    assert "SYSTEMD:stop" not in calls
    state["gate"] = 0
    def deny_backup():
        raise RuntimeError("BACKUP_NOT_FRESH")
    monkeypatch.setattr(rail, "_verify_fresh_backup", deny_backup)
    with pytest.raises(RuntimeError, match="BACKUP_NOT_FRESH"):
        rail.cutover_market_source_once()
    assert "SYSTEMD:stop" not in calls


def test_remaining_writer_prevents_replacement(monkeypatch) -> None:
    for result in ({"active":1,"locks":0}, {"active":0,"locks":1}):
        monkeypatch.setattr(rail, "_command", lambda *_a, result=result, **_k: json.dumps(result))
        with pytest.raises(RuntimeError, match="PREVIOUS_NATIVE_WRITER_OR_ACTIVE_EPOCH_REMAINS"):
            rail._prove_no_active_native_writer()
    monkeypatch.setattr(rail, "_command", lambda *_a, **_k: json.dumps({"active":0,"locks":0}))
    rail._prove_no_active_native_writer()

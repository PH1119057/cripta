"""Observer independent release mechanical gates, no production mutation."""
from __future__ import annotations

import importlib
import subprocess
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

if sys.platform != "linux":
    pytest.skip("Linux systemd component", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
controller = importlib.import_module("component_release_observer_865")
bundle = importlib.import_module("component_release_bundle")


def old_unit() -> bytes:
    return (ROOT / "operations/systemd/cripta-universal-entry-observer.service").read_bytes()


def test_exact_component_unit_and_closure() -> None:
    assert set(controller._REQUIRED) == set(bundle._OBSERVER_REQUIRED)
    raw = controller.build_unit(old_unit())
    assert b"runtime/current" not in raw
    assert b"EnvironmentFile=" not in raw
    assert b"CRIPTA_R06_PG_ONLY=ENABLED" in raw
    assert ("WorkingDirectory=" + str(controller._ROOT)).encode() in raw
    assert ("Environment=CRIPTA_RELEASE_COMMIT=" + controller.PAYLOAD).encode() in raw
    assert b"NoNewPrivileges=true" in raw
    assert b"ProtectSystem=strict" in raw
    assert b"RestartPreventExitStatus=42" in raw
    assert b"ReadWritePaths=/var/lib/cripta/universal_entry_observer" in raw
    assert b"User=cripta" in raw and b"Group=cripta" in raw
    with pytest.raises(RuntimeError, match="UNIT_TEMPLATE_DRIFT"):
        controller.build_unit(old_unit() + b"\n")
    with pytest.raises(RuntimeError, match="UNIT_TEMPLATE_DRIFT"):
        controller.build_unit(old_unit(), root=Path("/tmp/untrusted"))


def test_closure_contains_every_required_static_dynamic_import() -> None:
    import ast

    selected = set(controller._REQUIRED)
    for relative in selected:
        if not relative.endswith(".py"):
            continue
        tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("operations."):
                candidate = node.module.replace(".", "/") + ".py"
                if (ROOT / candidate).exists():
                    assert candidate in selected, (relative, candidate)


def test_inventory_missing_required_file() -> None:
    def git(*_a: str) -> bytes:
        return b"100644 blob " + b"a" * 40 + b"\tsrc/f.py\0"

    with pytest.raises(RuntimeError, match="SOURCE_CLOSURE_MISSING"):
        controller._inventory(SimpleNamespace(_git_read=git))


def test_future_checkpoint_rejects_old_epoch_wrong_commit_and_lock() -> None:
    cutover = datetime.now(UTC)
    row = [controller.SOURCE_SESSION, controller.PRODUCER, controller.PAYLOAD,
           20, 21, (cutover+timedelta(seconds=1)).isoformat(),
           (cutover+timedelta(seconds=2)).isoformat()]
    rows = [[name, *row] for name in sorted(controller._STRATEGIES)]
    db = {"rows": rows, "observer_locks": 1}
    assert controller._checked_rows(db, cutover)
    db["observer_locks"] = 0
    with pytest.raises(RuntimeError, match="DECISION_OWNER_LOCK_DRIFT"):
        controller._checked_rows(db, cutover)
    db["observer_locks"] = 1
    rows[0][3] = "a" * 40
    with pytest.raises(RuntimeError, match="CHECKPOINT_NOT_FUTURE_ONLY"):
        controller._checked_rows(db, cutover)
    rows[0][3] = controller.PAYLOAD
    rows[0][6] = cutover.isoformat()
    with pytest.raises(RuntimeError, match="CHECKPOINT_NOT_FUTURE_ONLY"):
        controller._checked_rows(db, cutover)


def fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, list[str], Path, bytes]:
    unit = tmp_path / "observer.service"
    old = old_unit()
    new = controller.build_unit(old)
    unit.write_bytes(old)
    root = tmp_path / "candidate"
    root.mkdir()
    (root / "pinned_observer.service").write_bytes(new)
    status = tmp_path / "status.json"
    import json
    status.write_text(json.dumps({"source_commit":controller.PAYLOAD,
        "observer_epoch_id":controller.SOURCE_SESSION,"state":"R06_PG_NO_ORDER_SOURCE_ONLY",
        "active_strategies":2,"symbols":sorted(controller._SYMBOLS),"trading_effect":"NONE"}))
    for name,path in (("_UNIT_PATH",unit),("_ROOT",root),("_STATUS",status),
                      ("_ROLLBACK",tmp_path/"rollback"),("_JOURNAL",tmp_path/"journal"),
                      ("_LOADED",tmp_path/"loaded")):
        monkeypatch.setattr(controller,name,path)
    calls: list[str] = []
    state = {"active":"failed","sub":"failed","pid":0,"restarts":0}
    rows: list[Any] = []
    tick = 0
    counts = {"strategy_entry.execution_requests":10}
    signed = {"account_position_counts":{"MAIN":0,"SUB":0},
              "account_position_identity_and_protection_sha256":{"MAIN":"a"*64,"SUB":"b"*64}}

    def command(*args: str, timeout: int = 30) -> str:
        if args[0] == "/usr/bin/journalctl":
            return ""
        assert args[0] == "/usr/bin/systemctl"
        calls.append("systemctl:"+args[1])
        if args[1] in ("start","stop"):
            assert args[2] == controller._UNIT
        if args[1]=="start":
            state.update(active="active",sub="running",pid=987)
            at=(datetime.now(UTC)+timedelta(seconds=10)).isoformat()
            rows.extend([[name,controller.SOURCE_SESSION,controller.PRODUCER,controller.PAYLOAD,
                          100,100,at,at] for name in sorted(controller._STRATEGIES)])
        elif args[1]=="stop":
            state.update(active="inactive",sub="dead",pid=0)
        else:
            assert args[1]=="daemon-reload"
        return ""

    def probe(_rail: Any, program: str, **_kw: Any) -> dict[str, Any]:
        if program == controller._CANDIDATE_PROBE:
            return {"source_commit":controller.PAYLOAD,"producer":controller.PRODUCER,
                    "session":controller.SOURCE_SESSION,"bundles":2,
                    "symbols":sorted(controller._SYMBOLS)}
        assert program == controller._DB_PROBE
        for row in rows:
            row[5]+=1
        return {"rows":[list(x) for x in rows],"counts":counts,
                "observer_locks":int(state["pid"]!=0)}

    def replace(raw: bytes) -> None:
        calls.append("replace")
        unit.write_bytes(raw)

    def write(path: Path, data: bytes, _mode: int) -> None:
        assert not path.exists()
        path.write_bytes(data)

    def clock() -> float:
        nonlocal tick
        tick+=100
        return float(tick)

    rail=SimpleNamespace(_exclusive_root_lock=nullcontext,
        _systemd_state=lambda _u:dict(state),_command=command,_write_file_exact=write,
        _verify_fresh_backup=lambda:calls.append("backup"))
    monkeypatch.setattr(controller,"_context",lambda:(None,rail,None,{}))
    monkeypatch.setattr(controller,"_stage",lambda *_a:{})
    monkeypatch.setattr(controller,"_source",lambda _r:{})
    monkeypatch.setattr(controller,"_probe",probe)
    monkeypatch.setattr(controller,"_regular",lambda path,*_a:path.read_bytes())
    monkeypatch.setattr(controller,"_global",lambda:{"legacy":"unchanged"})
    monkeypatch.setattr(controller,"_neighbors",lambda _r:{"Exit":77})
    monkeypatch.setattr(controller,"_signed",lambda _r:signed)
    monkeypatch.setattr(controller,"_event",lambda phase,**_kw:calls.append("journal:"+phase))
    monkeypatch.setattr(controller,"_replace_unit",replace)
    monkeypatch.setattr(controller,"_loaded",lambda _r:state["pid"])
    monkeypatch.setattr(controller.time,"monotonic",clock)
    monkeypatch.setattr(controller.time,"sleep",lambda _s:None)
    return rail,calls,unit,old


def test_only_observer_started_with_preserved_neighbors_and_gates(
    monkeypatch: pytest.MonkeyPatch,tmp_path: Path,
) -> None:
    _,calls,unit,old=fixture(monkeypatch,tmp_path)
    result=controller.run_once()
    assert result["state"]=="OBSERVER_RESTORED_PASS"
    assert result["stability_seconds"]>=900
    assert result["financial_mutation"] is False
    assert unit.read_bytes()!=old
    assert [x for x in calls if x.startswith("systemctl:")]==[
        "systemctl:daemon-reload","systemctl:start"]
    assert calls.index("backup")<calls.index("replace")


def test_known_failure_restores_legacy_inactive_without_restart(
    monkeypatch: pytest.MonkeyPatch,tmp_path: Path,
) -> None:
    rail,calls,unit,old=fixture(monkeypatch,tmp_path)
    def fail(_rail: Any) -> int:
        raise RuntimeError("ENTRY_OBSERVER_865_PRODUCER_DRIFT")
    monkeypatch.setattr(controller,"_loaded",fail)
    with pytest.raises(RuntimeError,match="FAILED_ROLLED_BACK_INACTIVE"):
        controller.run_once()
    assert unit.read_bytes()==old
    assert rail._systemd_state(controller._UNIT)["active"]=="inactive"
    assert [x for x in calls if x.startswith("systemctl:")]==[
        "systemctl:daemon-reload","systemctl:start","systemctl:stop",
        "systemctl:daemon-reload"]


def test_unknown_start_outcome_is_never_repeated(
    monkeypatch: pytest.MonkeyPatch,tmp_path: Path,
) -> None:
    rail,calls,unit,old=fixture(monkeypatch,tmp_path)
    command=rail._command
    def unknown(*args: str,timeout: int=30) -> str:
        if args[1]=="start":
            calls.append("systemctl:start")
            raise subprocess.TimeoutExpired(args,timeout)
        return command(*args,timeout=timeout)
    rail._command=unknown
    with pytest.raises(RuntimeError,match="OUTCOME_UNKNOWN_RECONCILE_FIRST"):
        controller.run_once()
    assert unit.read_bytes()!=old
    assert [x for x in calls if x.startswith("systemctl:")]==[
        "systemctl:daemon-reload","systemctl:start"]

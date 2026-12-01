"""Fault-injection of the actual cutover control flow in a disposable process sandbox."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest


@pytest.mark.parametrize("point", [
    "dashboard_unit", "prearm_unit", "daemon_reload", "dashboard_restart",
    "marker", "first_check",
])
@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
def test_cutover_rollback(point: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location(
        "gateway_installer", Path("operations/infrastructure/gateway_component_deploy_865.py"))
    assert spec is not None and spec.loader is not None
    rail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rail)
    unit = tmp_path / "dashboard.service"
    prearm = tmp_path / "prearm.service"
    wrapper = tmp_path / "wrapper"
    marker = tmp_path / "marker.json"
    backup = tmp_path / "backup"
    backup.mkdir()
    global_root = tmp_path / "global"
    gateway = tmp_path / "gateway"
    for root in (global_root, gateway):
        root.mkdir()
        (root / "app.py").write_text("import time\ntime.sleep(120)\n")
    old = str(global_root / "app.py").encode()
    new = str(gateway / "app.py").encode()
    unit.write_bytes(old)
    protected_pid = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(120)"])
    before = {"pid": str(protected_pid.pid), "release_env": "a" * 64}
    safety = {"signed": {"MAIN": {"state": "FLAT"}, "SUB": {"state": "FLAT"}},
              "mainnet": False, "commands": 0, "permissions": 0, "arms": 0}
    dashboard = subprocess.Popen([sys.executable, old.decode()], cwd=global_root)
    real_run = subprocess.run
    injected = False

    def fail(name: str) -> None:
        nonlocal injected
        if point == name and not injected:
            injected = True
            raise RuntimeError("injected:" + name)

    def write(path: Path, raw: bytes, gid: int, mode: int) -> None:
        path.write_bytes(raw)
        for name, target in (("dashboard_unit", unit), ("prearm_unit", prearm), ("marker", marker)):
            if path == target:
                fail(name)

    def ctl(*args: str) -> bytes:
        nonlocal dashboard
        if args[0] == "daemon-reload":
            fail("daemon_reload")
        if args[0] == "restart":
            dashboard.terminate()
            dashboard.wait(timeout=5)
            app = Path(unit.read_text())
            dashboard = subprocess.Popen([sys.executable, str(app)], cwd=app.parent)
            fail("dashboard_restart")
        return b""

    def probe(root: Path, expression: str) -> dict[str, Any]:
        if expression == "safety_snapshot()":
            return safety
        if expression == "compatibility_snapshot()":
            return {"checked_at": datetime.now(UTC).isoformat()}
        return {"unit": "verified"}

    def run(*args: Any, **kwargs: Any) -> Any:
        if args and isinstance(args[0], list) and args[0][0] == "runuser":
            fail("first_check")
            return subprocess.CompletedProcess(args[0], 0)
        if args and isinstance(args[0], list) and args[0][0] == "systemd-analyze":
            return subprocess.CompletedProcess(args[0], 0)
        return real_run(*args, **kwargs)

    def old_loaded() -> None:
        assert unit.read_bytes() == old
        assert dashboard.poll() is None
        proc = Path("/proc") / str(dashboard.pid)
        assert (proc / "cwd").resolve() == global_root
        assert old in (proc / "cmdline").read_bytes().split(b"\0")
        assert not any(path.exists() for path in (prearm, wrapper, marker))

    try:
        for key, value in {"UNIT": unit, "PREARM_UNIT": prearm, "OPERATOR": wrapper,
                           "MARKER": marker, "write": write, "ctl": ctl,
                           "candidate_probe": probe, "old_dashboard_loaded": old_loaded,
                           "protected": lambda: before if protected_pid.poll() is None else {},
                           }.items():
            monkeypatch.setattr(rail, key, value)
        monkeypatch.setattr(rail.subprocess, "run", run)
        with pytest.raises(RuntimeError, match="injected:" + point):
            rail.cutover(root=gateway, commit="b" * 40, gid=0, old=old, backup=backup,
                         manifest_hash="a" * 64, dashboard_raw=new, prearm_raw=b"unit",
                         operator_raw=b"wrapper", before=before, safety=safety)
        assert injected
        old_loaded()
        assert protected_pid.poll() is None
        assert probe(gateway, "safety_snapshot()") == safety
    finally:
        for proc in (dashboard, protected_pid):
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)

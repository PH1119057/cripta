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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
@pytest.mark.parametrize("eventual_ready", [True, False])
def test_rollback_waits_for_exec_and_health(
    eventual_ready: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    spec = importlib.util.spec_from_file_location(
        "gateway_installer", Path("operations/infrastructure/gateway_component_deploy_865.py"))
    assert spec is not None and spec.loader is not None
    rail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rail)
    current = tmp_path / "runtime"
    current.mkdir()
    proc = tmp_path / "proc" / "123"
    proc.mkdir(parents=True)
    (proc / "cwd").symlink_to(current, target_is_directory=True)
    (proc / "stat").write_text("123 (python) " + " ".join(["1"] * 20))
    expected = [str(current / ".venv/bin/python"),
                str(current / "operations/dashboard/app.py")]
    (proc / "cmdline").write_bytes(b"/usr/lib/systemd/systemd-executor\0")
    unit = tmp_path / "dashboard.service"
    unit.write_bytes(b"original-unit")
    clock = 0.0
    health_calls = 0

    def path(value: str) -> Path:
        if value == "/srv/cripta/runtime/current":
            return current
        if value == "/proc":
            return proc.parent
        return Path(value)

    def sleep(seconds: float) -> None:
        nonlocal clock
        clock += seconds
        if eventual_ready:
            (proc / "cmdline").write_bytes(b"\0".join(s.encode() for s in expected) + b"\0")

    def properties(*args: str) -> bytes:
        return ("MainPID=123\nActiveState=active\nSubState=running\n"
                "NeedDaemonReload=no\nNRestarts=0\nExecStart={ argv[]="
                + " ".join(expected) + " ; }\n").encode()

    class Response(io.BytesIO):
        status = 200

    class Opener:
        def open(self, url: str, timeout: int) -> Response:
            nonlocal health_calls
            assert url == "http://127.0.0.1:8765/healthz"
            health_calls += 1
            if health_calls == 1:
                raise OSError("listener not ready")
            return Response(b'{"status":"ok"}')

    for name, value in {
        "Path": path, "UNIT": unit, "OLD_UNIT": rail.digest(unit.read_bytes()),
        "MARKER": tmp_path / "marker", "OPERATOR": tmp_path / "wrapper",
        "PREARM_UNIT": tmp_path / "prearm", "ctl": properties,
    }.items():
        monkeypatch.setattr(rail, name, value)
    if hasattr(rail, "time"):
        monkeypatch.setattr(rail.time, "monotonic", lambda: clock)
        monkeypatch.setattr(rail.time, "sleep", sleep)
        monkeypatch.setattr(rail.urllib.request, "build_opener", lambda *args: Opener())
    if eventual_ready:
        rail.old_dashboard_loaded()
        assert clock > 0 and health_calls == 2
    else:
        with pytest.raises(RuntimeError, match="ROLLBACK_DASHBOARD_IDENTITY_OR_HEALTH"):
            rail.old_dashboard_loaded()
        assert clock >= 20 and health_calls == 0


@pytest.mark.parametrize("point", ["prearm_unit", "marker", "first_check", "postcheck"])
def test_update_restores_existing_gateway(
    point: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "gateway_update", Path("operations/infrastructure/gateway_component_deploy_865.py"))
    assert spec is not None and spec.loader is not None
    rail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rail)
    previous = tmp_path / "previous"
    candidate = tmp_path / "candidate"
    backup = tmp_path / "backup"
    for directory in (previous, candidate, backup):
        directory.mkdir()
    unit, prearm, wrapper, marker = (tmp_path / name for name in
                                    ("dashboard", "prearm", "wrapper", "marker"))
    originals = {unit: b"old-dashboard", prearm: b"old-prearm",
                 wrapper: b"old-wrapper", marker: b"old-sealed-marker"}
    for file, raw in originals.items():
        file.write_bytes(raw)
    before = {"release_env": "a" * 64}
    safety = {"mainnet": False, "permissions": 0, "commands": 0}
    loaded = previous
    verified = []
    failed = False

    def inject(name: str) -> None:
        nonlocal failed
        if point == name and not failed:
            failed = True
            raise RuntimeError("injected:" + name)

    def write(path: Path, raw: bytes, gid: int, mode: int) -> None:
        path.write_bytes(raw)
        if path == prearm:
            inject("prearm_unit")
        if path == marker:
            inject("marker")

    def ctl(*args: str) -> bytes:
        nonlocal loaded
        if args[0] == "restart":
            loaded = previous if unit.read_bytes() == originals[unit] else candidate
        return b""

    def probe(root: Path, expression: str) -> dict[str, Any]:
        if expression == "safety_snapshot()":
            return safety
        if expression == "compatibility_snapshot()":
            return {"checked_at": datetime.now(UTC).isoformat()}
        return {"unit": "verified"}

    def run(*args: Any, **kwargs: Any) -> Any:
        if args[0][0] == "runuser":
            inject("first_check")
        return subprocess.CompletedProcess(args[0], 0)

    def verify_previous() -> None:
        assert loaded == previous
        assert all(file.read_bytes() == raw for file, raw in originals.items())
        verified.append(True)

    def protected() -> dict[str, str]:
        inject("postcheck")
        return before

    for name, value in {"UNIT": unit, "PREARM_UNIT": prearm, "OPERATOR": wrapper,
                       "MARKER": marker, "write": write, "ctl": ctl,
                       "candidate_probe": probe, "protected": protected}.items():
        monkeypatch.setattr(rail, name, value)
    monkeypatch.setattr(rail.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="injected:" + point):
        rail.cutover(root=candidate, commit="b" * 40, gid=0, old=originals[unit],
                     backup=backup, manifest_hash="a" * 64,
                     dashboard_raw=b"new-dashboard", prearm_raw=b"new-prearm",
                     operator_raw=b"new-wrapper", before=before, safety=safety,
                     prior_files=originals, verify_prior=verify_previous)
    assert failed and verified == [True]
    assert all(file.read_bytes() == raw for file, raw in originals.items())


def test_update_requires_complete_rollback_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "gateway_update", Path("operations/infrastructure/gateway_component_deploy_865.py"))
    assert spec is not None and spec.loader is not None
    rail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rail)
    unit = tmp_path / "dashboard"
    unit.write_bytes(b"old")
    monkeypatch.setattr(rail, "UNIT", unit)
    with pytest.raises(RuntimeError, match="GATEWAY_UPDATE_ROLLBACK_CONTRACT"):
        rail.cutover(root=tmp_path, commit="b" * 40, gid=0, old=b"old",
                     backup=tmp_path, manifest_hash="a" * 64,
                     dashboard_raw=b"new", prearm_raw=b"new", operator_raw=b"new",
                     before={}, safety={}, prior_files={unit: b"old"})
    assert unit.read_bytes() == b"old"

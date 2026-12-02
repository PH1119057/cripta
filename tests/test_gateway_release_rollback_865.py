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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux systemd rollback")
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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux systemd rollback")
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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pair bindings")
@pytest.mark.parametrize("failure", [
    None, "VERIFY_BOTH_CANDIDATES", "ACTIVATE_ENTRY", "ACTIVATE_GATEWAY",
    "DAEMON_RELOAD", "VERIFY_INSTALLED_IDENTITIES", "VERIFY_LOADED_IDENTITIES",
    "VERIFY_GATEWAY", "ROLLBACK_GATEWAY",
])
def test_coordinated_update_state_machine(
    failure: str | None, tmp_path: Path,
) -> None:
    """Exercise the actual transaction ordering on isolated filesystem bindings."""
    spec = importlib.util.spec_from_file_location(
        "gateway_pair_update", Path("operations/infrastructure/gateway_component_deploy_865.py"))
    assert spec is not None and spec.loader is not None
    rail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rail)
    roots = {}
    for owner in ("entry", "gateway"):
        for version in ("old", "new"):
            root = tmp_path / (owner + "-" + version)
            root.mkdir()
            (root / "manifest").write_text(owner + "-" + version)
            roots[owner, version] = root
        (tmp_path / (owner + "-active")).symlink_to(roots[owner, "old"])
    names = ("entry-marker", "gateway-marker", "units", "operator",
             "services", "receipt", "finance")
    initial = {name: ("OFF" if name == "finance" else "old-" + name).encode()
               for name in names}
    for name, raw in initial.items():
        (tmp_path / name).write_bytes(raw)
    trace: list[str] = []

    def switch(owner: str, version: str) -> None:
        active = tmp_path / (owner + "-active")
        next_link = active.with_suffix(".pending")
        next_link.symlink_to(roots[owner, version])
        next_link.replace(active)

    def step(name: str, recovery: bool = False) -> None:
        if not recovery:
            if name in rail.UPDATE_PREPARE:
                assert all((tmp_path / key).read_bytes() == raw
                           for key, raw in initial.items())
                assert all((tmp_path / (owner + "-active")).resolve() == roots[owner, "old"]
                           for owner in ("entry", "gateway"))
            if name == "ACTIVATE_ENTRY":
                switch("entry", "new")
                (tmp_path / "entry-marker").write_bytes(b"new-entry-marker")
            if name == "ACTIVATE_GATEWAY":
                switch("gateway", "new")
                for key in ("gateway-marker", "units", "operator", "receipt"):
                    (tmp_path / key).write_bytes(("new-" + key).encode())
            if name == "RESTORE_SERVICE_STATE":
                (tmp_path / "services").write_bytes(b"new-services")
            if name in ("VERIFY_INSTALLED_IDENTITIES", "VERIFY_LOADED_IDENTITIES",
                        "VERIFY_GATEWAY", "COMMIT_RELEASE"):
                assert all((tmp_path / (owner + "-active")).resolve() == roots[owner, "new"]
                           for owner in ("entry", "gateway"))
            if name == failure or (failure == "ROLLBACK_GATEWAY" and name == "VERIFY_GATEWAY"):
                raise RuntimeError("injected:" + name)
        else:
            if name == "ROLLBACK_GATEWAY":
                switch("gateway", "old")
                if failure == name:
                    # Failure after a partial restoration must not skip ENTRY.
                    raise RuntimeError("injected:" + name)
            if name == "ROLLBACK_ENTRY":
                switch("entry", "old")
            if name == "RESTORE_UNITS_MARKERS_OPERATOR":
                for key in ("entry-marker", "gateway-marker", "units", "operator", "receipt"):
                    (tmp_path / key).write_bytes(initial[key])
            if name == "RESTORE_SERVICE_STATE":
                (tmp_path / "services").write_bytes(initial["services"])
            if name == "VERIFY_PREVIOUS_IDENTITIES":
                assert all((tmp_path / (owner + "-active")).resolve() == roots[owner, "old"]
                           for owner in ("entry", "gateway"))
                assert all((tmp_path / key).read_bytes() == raw
                           for key, raw in initial.items())
        assert (tmp_path / "finance").read_bytes() == initial["finance"]

    forward = {name: lambda name=name: step(name)
               for name in rail.UPDATE_PREPARE + rail.UPDATE_ACTIVATE}
    reverse = {name: lambda name=name: step(name, True) for name in rail.UPDATE_ROLLBACK}
    if failure is None:
        rail.coordinated_update(forward=forward, reverse=reverse, record=trace.append)
        assert trace[-1] == "COMMIT_RELEASE:PASS"
    elif failure == "ROLLBACK_GATEWAY":
        with pytest.raises(BaseExceptionGroup, match="GATEWAY_UPDATE_ROLLBACK_UNVERIFIED") as info:
            rail.coordinated_update(forward=forward, reverse=reverse, record=trace.append)
        assert [str(e) for e in info.value.exceptions] == [
            "injected:VERIFY_GATEWAY", "injected:ROLLBACK_GATEWAY",
        ]
        assert trace[-1] == "RECOVERY:VERIFY_PREVIOUS_IDENTITIES:PASS"
    else:
        with pytest.raises(RuntimeError, match="injected:" + failure):
            rail.coordinated_update(forward=forward, reverse=reverse, record=trace.append)
        if failure == "VERIFY_BOTH_CANDIDATES":
            assert not any(name.startswith("RECOVERY:") for name in trace)
            assert "ACTIVATE_ENTRY:BEGIN" not in trace
        else:
            assert [name for name in trace if name.startswith("RECOVERY:") and
                    name.endswith(":BEGIN")] == [
                "RECOVERY:" + name + ":BEGIN" for name in rail.UPDATE_ROLLBACK
            ]
            assert trace[-1] == "RECOVERY:VERIFY_PREVIOUS_IDENTITIES:PASS"
    assert all((root / "manifest").read_text() == owner + "-" + version
               for (owner, version), root in roots.items())
    assert (tmp_path / "finance").read_bytes() == b"OFF"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux release journal")
def test_update_journal_is_durable_and_recovery_is_not_skipped(
    tmp_path: Path,
) -> None:
    import json

    spec = importlib.util.spec_from_file_location(
        "gateway_pair_journal", Path("operations/infrastructure/gateway_component_deploy_865.py"))
    assert spec is not None and spec.loader is not None
    rail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rail)
    journal = tmp_path / "journal.jsonl"
    recovered: list[str] = []

    def fail() -> None:
        raise RuntimeError("original activation failure")

    def record(event: str) -> None:
        if event == "RECOVERY:ROLLBACK_GATEWAY:BEGIN":
            raise OSError("injected journal failure")
        rail.durable_update_record(journal, event)

    forward = {name: lambda: None for name in rail.UPDATE_PREPARE + rail.UPDATE_ACTIVATE}
    forward["ACTIVATE_GATEWAY"] = fail
    reverse = {name: lambda name=name: recovered.append(name) for name in rail.UPDATE_ROLLBACK}
    with pytest.raises(BaseExceptionGroup, match="GATEWAY_UPDATE_ROLLBACK_UNVERIFIED") as error:
        rail.coordinated_update(forward=forward, reverse=reverse, record=record)
    assert recovered == list(rail.UPDATE_ROLLBACK)
    assert str(error.value.exceptions[0]) == "original activation failure"
    assert str(error.value.exceptions[1]) == "injected journal failure"
    events = [json.loads(line)["event"] for line in journal.read_text().splitlines()]
    assert events[-1] == "RECOVERY:VERIFY_PREVIOUS_IDENTITIES:PASS"
    assert "COMMIT_RELEASE:PASS" not in events


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pair bindings")
@pytest.mark.parametrize("fault", [
    None, "precheck", "candidate", "entry", "gateway", "reload",
    "installed", "loaded", "gateway_check", "second_start", "rollback_gateway",
])
def test_actual_pair_update_adapter(
    fault: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run the real adapter on physical files, with an isolated systemd/probe fixture."""
    import json

    spec = importlib.util.spec_from_file_location(
        "gateway_pair_adapter", Path("operations/infrastructure/gateway_component_deploy_865.py"))
    assert spec is not None and spec.loader is not None
    rail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rail)
    base = tmp_path / "gateway"
    old_root = base / "releases" / ("a" * 40)
    new_root = base / "releases" / ("b" * 40)
    old_root.mkdir(parents=True)
    (old_root / "immutable").write_bytes(b"old")
    entry = tmp_path / "entry"
    entry.mkdir()
    entry_root = entry / "releases" / rail.ENTRY_POLICY_COMMIT
    entry_active = entry / "current"
    entry_marker = tmp_path / "entry-marker.json"
    backup_root = tmp_path / "backups"
    backup_root.mkdir()
    unit, prearm, operator, marker = (tmp_path / name for name in
        ("dashboard.service", "prearm@.service", "operator", "gateway-marker.json"))
    entry_units = (tmp_path / "entry-main.service", tmp_path / "entry-sub@.service")
    originals = {unit: b"old-dashboard", prearm: b"old-prearm", operator: b"old-operator",
                 **{p: b"old-entry" for p in entry_units}}
    originals[marker] = rail.sealed({
        "schema": "CRIPTA_GATEWAY_DEPLOY_V2", "loaded_path": str(old_root),
        "component_commit": old_root.name, "dashboard_unit_sha256": rail.digest(originals[unit]),
        "prearm_unit_sha256": rail.digest(originals[prearm]),
        "operator_sha256": rail.digest(originals[operator]),
    })
    for file, raw in originals.items():
        file.write_bytes(raw)
    before = {"global_root": "/runtime/" + rail.GLOBAL, "release_env": "e" * 64,
              "cripta-release-controller.service": "ActiveState=inactive\nMainPID=0"}
    safety = {"mainnet": False, "permissions": 0, "arms": 0,
              "commands": 0, "account_arms": 0}
    pair = {"gateway_manifest_sha256": "f" * 64, "entry_root": str(entry_root),
            "gateway_root": str(new_root), "compatibility": {"financial_authority": False,
                "files": {"r06": "f" * 64}}}
    pair["entry_manifest_sha256"] = "e" * 64
    receipts = {"MAIN_CONSUMER": {"pid": 21}, "SUB_CONSUMER": {"pid": 22}}
    pair["consumers"] = receipts
    process = {name: "legacy" for name in rail.ENTRY_UNITS}
    durable = {"session": "current", "bridges": [], "registrations": [], "counts": {},
               "gates": [[0, 0, 0, 0]],
               "observer": [[*([i] * 9), 1, 0, 1, "exec"] for i in (1, 2)],
               "promotion": [[*([i] * 5), "current", 1, 0, 1, rail.GLOBAL,
                              "DISARMED_BASELINE", "stamp"] for i in (1, 2)]}
    faults: set[str] = set()
    loaded = old_root
    reloaded = False
    rollback_error = fault == "rollback_gateway"
    backup = backup_root / ("gateway-pair-865-" + new_root.name)

    def inject(name: str) -> None:
        if name not in faults and (name == fault or
                                   (rollback_error and name == "gateway_check")):
            faults.add(name)
            raise RuntimeError("injected:" + name)

    def prior(file: Path, gid: int, mode: int) -> bytes:
        inject("precheck")
        return file.read_bytes()

    def write(file: Path, raw: bytes, gid: int, mode: int) -> None:
        file.write_bytes(raw)
        if file == entry_marker:
            inject("entry")
        if file == prearm and raw != originals[prearm]:
            inject("gateway")
        if file == marker and raw != originals[marker]:
            inject("installed")
        if file == unit and raw == originals[unit]:
            inject("rollback_gateway")

    def prepare_entry(gid: int, *, verifier_root: Path) -> Path:
        assert verifier_root == old_root
        entry_root.mkdir(parents=True)
        (entry_root / "immutable").write_bytes(b"policy")
        return entry_root

    def prepare_gateway(commit: str, tree: str, gid: int) -> tuple[Path, str]:
        assert commit == new_root.name
        templates = new_root / "operations/systemd"
        templates.mkdir(parents=True)
        (templates / "cripta-gateway-dashboard.service.in").write_text("new-dashboard")
        (templates / "cripta-gateway-prearm@.service.in").write_text("new-prearm")
        infra = new_root / "operations/infrastructure"
        infra.mkdir()
        (infra / "gateway_prearm_operator.py").write_text("new-operator")
        return new_root, "f" * 64

    def probe(root: Path, expression: str, **kwargs: Any) -> dict[str, Any]:
        if expression == "safety_snapshot()":
            return safety
        if expression == "r06_candidate_source_snapshot()":
            inject("candidate")
            return {"read_only": True, "consumer_cohort": rail.GLOBAL,
                    "policy_files": {"r06": "f" * 64},
                    "scopes": {a: {"source_session_id": "current"} for a in ("MAIN", "SUB")}}
        if expression == "r06_preservation_snapshot()":
            return durable
        if expression == "r06_baseline_snapshot()":
            inject("gateway_check")
            assert set(process.values()) == {"candidate"}
            return {"read_only": True, "consumer_cohort": rail.GLOBAL,
                    "policy_root": str(entry_root), "gateway_policy_root": str(new_root),
                    "policy_files": {"r06": "f" * 64}, "consumers": receipts,
                    "baselines": {a: {"source_session_id": "current",
                                      "updated_at": datetime.now(UTC).isoformat()}
                                  for a in ("MAIN", "SUB")}}
        if expression == "compatibility_snapshot()":
            return {"checked_at": datetime.now(UTC).isoformat()}
        if expression.startswith("effective_units("):
            return {"verified": True}
        if "inspect_gateway(" in expression:
            inject("loaded")
            return {"unknown": [], "gateway_commit": new_root.name,
                    "gateway_loaded": {"root": str(new_root), "cohort": rail.GLOBAL}}
        raise AssertionError(expression)

    def wait(root: Path) -> dict[str, Any]:
        assert loaded == root
        assert json.loads(marker.read_bytes())["loaded_path"] == str(root)
        return {"root": str(root), "cohort": rail.GLOBAL}

    def ctl(*args: str) -> bytes:
        nonlocal loaded, reloaded
        if args[0] == "list-units":
            return (rail.ENTRY_UNITS[1] + " loaded active running\n").encode()
        if args[0] == "start":
            assert process[args[1]] == "stopped"
            path = entry_units[rail.ENTRY_UNITS.index(args[1])]
            if args[1] == rail.ENTRY_UNITS[1] and path.read_bytes() != originals[path]:
                inject("second_start")
            process[args[1]] = "legacy" if path.read_bytes() == originals[path] else "candidate"
        if args[0] == "stop":
            process[args[1]] = "stopped"
        if args[0] == "daemon-reload":
            reloaded = True
            inject("reload")
        if args[0] == "restart":
            assert reloaded
            loaded = old_root if unit.read_bytes() == originals[unit] else new_root
        return b""

    def run(*args: Any, **kwargs: Any) -> Any:
        if args[0][0] == "runuser":
            inject("gateway_check")
        return subprocess.CompletedProcess(args[0], 0)

    def checked_pair(root: Path, *, candidate: bool = False,
                     receipts: dict[str, Any] | None = None) -> dict[str, Any]:
        assert root == new_root and entry_root.is_dir() and new_root.is_dir()
        if not candidate:
            assert set(process.values()) == {"candidate"}
        return pair

    def legacy(root: Path) -> dict[str, Any]:
        assert set(process.values()) == {"legacy"}
        return {"source_files": {"old": "hash"}, "module_resolution": {"old": "hash"}}

    def state(name: str) -> dict[str, str]:
        stopped = process[name] == "stopped"
        return {"MainPID": "0" if stopped else "21",
                "ActiveState": "inactive" if stopped else "active"}

    def collect() -> dict[str, Any]:
        assert set(process.values()) == {"candidate"}
        return receipts

    for name, value in {
        "BASE": base, "BACKUP_ROOT": backup_root, "ENTRY_POLICY_BASE": entry,
        "ENTRY_POLICY_ROOT": entry_root, "ENTRY_POLICY_ACTIVE": entry_active,
        "ENTRY_POLICY_DEPLOY": entry_marker, "UNIT": unit, "PREARM_UNIT": prearm,
        "OPERATOR": operator, "MARKER": marker, "read_prior_binding": prior,
        "write": write, "prepare_entry_policy": prepare_entry, "prepare": prepare_gateway,
        "candidate_probe": probe, "wait_gateway_binding": wait, "ctl": ctl,
        "pair_receipt": checked_pair, "protected": lambda: before, "prearm_idle": lambda: None,
        "ENTRY_UNIT_FILES": entry_units, "entry_unit_candidate": lambda raw, i: b"new-entry",
        "legacy_entry_identity": legacy, "untouched_snapshot": lambda: before,
        "_unit_state": state,
        "collect_entry_receipts": collect, "verify_fresh_pair_backup": lambda: None,
        "verify_entry_candidate_imports": lambda: {
            "manifest_sha256": pair["entry_manifest_sha256"],
            "modules": {"r06": {"sha256": "f" * 64}}},
    }.items():
        monkeypatch.setattr(rail, name, value)
    monkeypatch.setattr(rail.subprocess, "run", run)

    if fault is None:
        rail.update_existing_pair(new_root.name, "c" * 40, 0)
        assert loaded == new_root
        assert set(process.values()) == {"candidate"}
        assert entry_active.resolve() == entry_root
        assert json.loads(marker.read_bytes())["component_commit"] == new_root.name
        assert entry_marker.read_bytes() == rail.sealed(pair)
        assert (backup / "entry-installed.json").read_bytes() == entry_marker.read_bytes()
    else:
        with pytest.raises((RuntimeError, BaseExceptionGroup)):
            rail.update_existing_pair(new_root.name, "c" * 40, 0)
        assert fault in faults
        assert loaded == old_root
        assert set(process.values()) == {"legacy"}
        assert all(file.read_bytes() == raw for file, raw in originals.items())
        assert not entry_active.exists() and not entry_marker.exists()
    events = [json.loads(line)["event"]
              for line in (backup / "journal.jsonl").read_text().splitlines()]
    assert ("COMMIT_RELEASE:PASS" in events) == (fault is None)
    if fault == "rollback_gateway":
        assert "RECOVERY:ROLLBACK_GATEWAY:FAIL" in events
        assert "RECOVERY:ROLLBACK_ENTRY:PASS" in events
    if fault in ("precheck", "candidate"):
        assert "ACTIVATE_ENTRY:BEGIN" not in events
    assert (old_root / "immutable").read_bytes() == b"old"
    assert safety == {"mainnet": False, "permissions": 0, "arms": 0,
                      "commands": 0, "account_arms": 0}


@pytest.mark.parametrize("key", ["session", "bridges", "registrations", "counts", "gates"])
@pytest.mark.skipif(sys.platform != "linux", reason="Linux installer")
def test_preservation_rejects_durable_drift(key):
    from copy import deepcopy

    spec = importlib.util.spec_from_file_location(
        "gateway_preservation", Path("operations/infrastructure/gateway_component_deploy_865.py"))
    assert spec is not None and spec.loader is not None
    rail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rail)
    before = {"session": "source", "bridges": ["bridge"], "registrations": ["registered"],
              "counts": {"trade_commands": 10}, "gates": [[0, 0, 0, 0]],
              "observer": [[*([i] * 9), 1, 0, 1, "exec"] for i in (1, 2)],
              "promotion": [[*([i] * 5), "source", 1, 0, 1, rail.GLOBAL,
                             "DISARMED_BASELINE", "stamp"] for i in (1, 2)]}
    after = deepcopy(before)
    for row in after["observer"]:
        row[9] += 1
        row[11] += 1
    for row in after["promotion"]:
        row[6] += 1
        row[8] += 1
    rail.validate_preservation(before, after)
    after[key] = None
    with pytest.raises(RuntimeError, match="ENTRY_PRESERVATION_DRIFT:" + key):
        rail.validate_preservation(before, after)

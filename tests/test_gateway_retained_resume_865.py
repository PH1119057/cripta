"""#865 retained PREPARE-only release continuation. No production actor in tests."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

# The installed management controller imports Unix fcntl and systemd primitives.
# Its actual controller and rollback tests run in full Linux CI.
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux management rail")

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "operations/infrastructure"


def load_controller(monkeypatch):
    monkeypatch.syspath_prepend(str(INFRA))
    loader = importlib.machinery.SourceFileLoader(
        "retained_pair_controller_865", str(INFRA / "cripta-release-controller"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, loader.name, module)
    loader.exec_module(module)
    return module


@pytest.fixture
def controller(monkeypatch):
    return load_controller(monkeypatch)


def journal(events):
    return b"".join(json.dumps({"at": f"2026-12-02T09:05:{i:02d}+00:00",
                               "event": event}).encode() + b"\n"
                    for i, event in enumerate(events))


EXPECTED = [
    "PRECHECK:BEGIN", "PRECHECK:PASS", "PREPARE_ENTRY:BEGIN",
    "PREPARE_ENTRY:PASS", "PREPARE_GATEWAY:BEGIN", "PREPARE_GATEWAY:PASS",
    "VERIFY_BOTH_CANDIDATES:BEGIN", "VERIFY_BOTH_CANDIDATES:FAIL",
]


def test_retained_prepare_only_journal(controller):
    controller._pair_resume_journal_865(journal(EXPECTED))


@pytest.mark.parametrize("events", [
    EXPECTED[:-1],
    EXPECTED[:-1] + ["VERIFY_BOTH_CANDIDATES:PASS"],
    EXPECTED + ["ACTIVATE_ENTRY:BEGIN"],
    EXPECTED + ["RECOVERY:ROLLBACK_ENTRY:PASS"],
    EXPECTED[1:],
    EXPECTED + EXPECTED,
])
def test_no_resume_after_unknown_or_activation(controller, events):
    with pytest.raises(controller.ControllerError, match="PAIR_RESUME_PRIOR_JOURNAL"):
        controller._pair_resume_journal_865(journal(events))


def test_resume_scope_only_management_and_tests(controller):
    controller._pair_resume_scope_865([
        "operations/infrastructure/cripta-release-controller",
        "tests/test_gateway_retained_resume_865.py",
    ])
    for bad in ("src/bybit_workbench/gateway_release_probe.py",
                "operations/infrastructure/gateway_component_deploy_865.py",
                "operations/systemd/cripta-release-controller.service",
                "operations/connectivity/entry_r06_component_worker.py"):
        with pytest.raises(controller.ControllerError, match="PAIR_RESUME_SOURCE_SCOPE"):
            controller._pair_resume_scope_865([
                "operations/infrastructure/cripta-release-controller",
                "tests/test_gateway_retained_resume_865.py", bad,
            ])


def test_resume_manifests_reject_drift(controller):
    a = controller._PAIR_RESUME_ENTRY_MANIFEST
    b = controller._PAIR_RESUME_GATEWAY_MANIFEST
    expected = {"entry_manifest_sha256": a, "gateway_manifest_sha256": b}
    controller._pair_resume_manifest_865(expected)
    for key in expected:
        row = dict(expected)
        row[key] = "0" * 64
        with pytest.raises(controller.ControllerError, match="PAIR_RESUME_MANIFEST_DRIFT"):
            controller._pair_resume_manifest_865(row)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pair bindings")
@pytest.mark.parametrize("fault", [
    None, "precheck", "candidate", "entry", "gateway", "reload",
    "installed", "loaded", "gateway_check", "second_start", "rollback_gateway",
])
def test_actual_retained_resume_adapter(
    fault: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, controller,
) -> None:
    """Actual resume callbacks, physical retained files, isolated service fixture."""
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
    backup = backup_root / ("gateway-pair-865-" + new_root.name + "-resume-v2")
    original_backup = backup_root / ("gateway-pair-865-" + new_root.name)
    original_backup.mkdir()
    for file, raw in originals.items():
        (original_backup / ("prior-" + file.name)).write_bytes(raw)
    prior_receipt = {"files": {str(p): rail.digest(raw) for p, raw in originals.items()},
                     "protected": before, "gateway_loaded": {"root": str(old_root),
                                                              "cohort": rail.GLOBAL}}
    original_inventory = {p.name: p.read_bytes() for p in original_backup.iterdir()}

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
            assert repr("d" * 40) in expression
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
    # Retain the exact already-prepared artifacts; staging functions must never run again.
    prepare_entry(0, verifier_root=old_root)
    prepare_gateway(new_root.name, "c" * 40, 0)
    retained_inventory = {str(p): p.read_bytes() for root in (new_root, entry_root)
                          for p in root.rglob("*") if p.is_file()}
    def forbidden(*args, **kwargs):
        raise AssertionError("candidate rebuild is forbidden")
    monkeypatch.setattr(rail, "prepare_entry_policy", forbidden)
    monkeypatch.setattr(rail, "prepare", forbidden)
    monkeypatch.setattr(controller, "_PAIR_RESUME_PAYLOAD", new_root.name)
    monkeypatch.setattr(controller, "_PAIR_RESUME_ENTRY_MANIFEST", pair["entry_manifest_sha256"])
    monkeypatch.setattr(controller, "_PAIR_RESUME_GATEWAY_MANIFEST",
                        pair["gateway_manifest_sha256"])

    def resume():
        controller._resume_pair_cutover_865(
            rail, head="d" * 40, gid=0, prior=prior_receipt,
            original_backup=original_backup, backup=backup)

    if fault is None:
        resume()
        assert loaded == new_root
        assert set(process.values()) == {"candidate"}
        assert entry_active.resolve() == entry_root
        assert json.loads(marker.read_bytes())["component_commit"] == new_root.name
        assert entry_marker.read_bytes() == rail.sealed(pair)
        assert (backup / "entry-installed.json").read_bytes() == entry_marker.read_bytes()
    else:
        with pytest.raises((RuntimeError, BaseExceptionGroup)):
            resume()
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
    assert original_inventory == {p.name: p.read_bytes() for p in original_backup.iterdir()}
    assert retained_inventory == {str(p): p.read_bytes() for root in (new_root, entry_root)
                                  for p in root.rglob("*") if p.is_file()}



@pytest.mark.parametrize("fail_after_replace", [False, True])
def test_management_resume_only_changes_its_owned_file_and_marker(
    controller, monkeypatch, tmp_path, fail_after_replace,
):
    from hashlib import sha256
    from types import SimpleNamespace

    root = tmp_path / "installed-management"
    root.mkdir()
    target = root / "cripta-release-controller"
    marker = tmp_path / "management-marker.json"
    gate = root / "release_controller_gate.py"
    github = root / "release_controller_github.py"
    unit = tmp_path / "management.service"
    objects = [(controller._PAIR_RESUME_SOURCE, target, 0o755),
               ("gate", gate, 0o644), ("github", github, 0o644),
               ("unit", unit, 0o644)]
    old_head, head = "a" * 40, "b" * 40
    tree, reviewed = "c" * 40, "d" * 40
    old = {name: b"old = True\n" for name, _, _ in objects}
    new = dict(old)
    new[controller._PAIR_RESUME_SOURCE] = b"new = True\n"

    def canonical(row):
        return json.dumps(row, sort_keys=True, separators=(",", ":")).encode()

    for name, path, _ in objects:
        path.write_bytes(old[name])

    def inspect(commit, source_tree, reviewed_head, material):
        assert {name: path.read_bytes() for name, path, _ in objects} == material
        return {"management_controller_commit": commit, "source_tree": source_tree,
                "reviewed_head": reviewed_head, "files": {
                    name: sha256(raw).hexdigest() for name, raw in material.items()}}

    old_record = inspect(old_head, tree, reviewed, old)
    old_marker = canonical(old_record)
    marker.write_bytes(old_marker)
    monkeypatch.setattr(controller, "_PAIR_RESUME_OLD_MANAGEMENT",
                        sha256(old_marker).hexdigest())

    def read(path, mode, *, gid=0, sha=None):
        raw = path.read_bytes()
        assert sha is None or sha256(raw).hexdigest() == sha
        return raw

    def git(*args):
        assert args[0] == "show"
        commit, name = args[1].split(":", 1)
        return (new if commit == head else old)[name]

    def check_record(a, b):
        assert a == b

    def write(path, raw, *args):
        assert not path.exists()
        path.write_bytes(raw)

    def replace_file(path, raw, mode):
        assert path == target
        path.write_bytes(raw)

    def publish(path, raw, gid, mode):
        assert path == marker
        path.write_bytes(raw)
        if fail_after_replace and raw != old_marker:
            raise RuntimeError("injected marker publish failure")

    monkeypatch.setattr(controller, "_pair_resume_read_865", read)
    mgmt = SimpleNamespace(
        MARKER=marker, DIR=root, FILES=objects, inactive=lambda: None,
        git=git, inspect=inspect, check_record=check_record, canonical=canonical,
        snapshot=lambda: {"neighbors": "unchanged", "gates": 0},
        write=write, replace_file=replace_file,
    )
    rail = SimpleNamespace(write=publish)
    backup = tmp_path / "management-backup"

    def run():
        controller._pair_resume_management_865(
            rail, mgmt, head=head, tree=tree, reviewed=reviewed, gid=0,
            backup=backup,
        )

    if fail_after_replace:
        with pytest.raises(RuntimeError, match="injected marker publish failure"):
            run()
        assert target.read_bytes() == old[controller._PAIR_RESUME_SOURCE]
        assert marker.read_bytes() == old_marker
    else:
        run()
        assert target.read_bytes() == new[controller._PAIR_RESUME_SOURCE]
        assert json.loads(marker.read_bytes()) == inspect(head, tree, reviewed, new)
    assert all(path.read_bytes() == old[name] for name, path, _ in objects
               if name != controller._PAIR_RESUME_SOURCE)
    assert (backup / "prior-controller").read_bytes() == old[controller._PAIR_RESUME_SOURCE]
    assert (backup / "prior-marker.json").read_bytes() == old_marker

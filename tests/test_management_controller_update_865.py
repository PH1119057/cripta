"""Management closure upgrade: fault injection on disposable directories."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from operations.infrastructure import management_controller_closure_865 as rail

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux directory exchange")


class Crash(BaseException):
    """Simulate loss of process without normal exception rollback."""


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    live = tmp_path / "controller"
    live.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    backups = tmp_path / "backups"
    backups.mkdir()
    unit = tmp_path / "controller.service"
    marker = state / "MANAGEMENT_CONTROLLER_DEPLOY.json"
    files = tuple(
        (src, unit if dest == rail.UNIT else live / dest.name, mode)
        for src, dest, mode in rail.FILES
    )
    old = {src: ("old:" + src).encode() for src, _, _ in files}
    new = dict(old)
    for src, _, _ in files:
        if src in rail.UPDATE_FILES:
            new[src] = ("# new:" + src).encode()
    for src, dest, mode in files:
        dest.write_bytes(old[src])
        dest.chmod(mode)
    monkeypatch.setattr(rail, "DIR", live)
    monkeypatch.setattr(rail, "STATE", state)
    monkeypatch.setattr(rail, "BACKUPS", backups)
    monkeypatch.setattr(rail, "UNIT", unit)
    monkeypatch.setattr(rail, "MARKER", marker)
    monkeypatch.setattr(rail, "FILES", files)
    monkeypatch.setattr(rail, "inactive", lambda: None)
    monkeypatch.setattr(rail, "snapshot", lambda: {"protected": True})
    monkeypatch.setattr(rail, "directory", lambda *args: None)
    monkeypatch.setattr(rail, "normalize_unit", lambda props: {"unit": "inactive"})
    monkeypatch.setattr(rail, "show", lambda *args: {})
    monkeypatch.setattr(rail, "read_exact", lambda path, *args: path.read_bytes())

    def write(path, raw, mode, gid=0):
        with path.open("xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        path.chmod(mode)
        rail.syncdir(path.parent)

    def replace_file(path, raw, mode, gid=0):
        temp = path.with_name(path.name + ".test-tmp")
        write(temp, raw, mode, gid)
        os.replace(temp, path)
        rail.syncdir(path.parent)

    monkeypatch.setattr(rail, "write", write)
    monkeypatch.setattr(rail, "replace_marker", replace_file)
    monkeypatch.setattr(rail, "verify_controller_imports", lambda material: None)
    monkeypatch.setattr(rail, "git", lambda *args: old[args[-1].split(":", 1)[1]])
    proof = rail.record("a"*40, "b"*40, "c"*40, old, old, {})
    write(marker, rail.canonical(proof), 0o640)
    return live, marker, backups, files, old, new


def invoke(fixture, fault=lambda point: None):
    return rail.update_existing("d"*40, "e"*40, "f"*40, fixture[-1], 0, fault=fault)


def assert_material(fixture, expected):
    for src, path, _ in fixture[3]:
        assert path.read_bytes() == expected[src]


def journal(fixture):
    return [json.loads(p.read_text()) for p in sorted(
        (fixture[2] / ("management-closure-update-865-" + "d"*40)).glob("event-*.json")
    )]


def test_two_file_update_existing_marker(fixture):
    result = invoke(fixture)
    assert result["management_controller_commit"] == "d"*40
    assert_material(fixture, fixture[-1])
    assert json.loads(fixture[1].read_text()) == result
    assert journal(fixture)[-1]["event"] == "COMMITTED"
    assert invoke(fixture) == result


@pytest.mark.parametrize("point", ["before_stage", "after_first_file", "after_second_file",
                                   "before_exchange", "after_exchange", "before_identity",
                                   "after_marker"])
def test_fault_restores_whole_old_closure(fixture, point):
    def fault(at):
        if at == point:
            raise OSError("fixture fault")
    with pytest.raises(OSError):
        invoke(fixture, fault)
    assert_material(fixture, fixture[-2])
    assert json.loads(fixture[1].read_text())["management_controller_commit"] == "a"*40
    assert journal(fixture)[-1]["event"] == "ROLLED_BACK"


@pytest.mark.parametrize("point", ["after_first_file", "after_second_file", "after_exchange",
                                   "after_marker"])
def test_process_crash_reconciles_without_replaying(fixture, point):
    def fault(at):
        if at == point:
            raise Crash()
    with pytest.raises(Crash):
        invoke(fixture, fault)
    # At every boundary the live directory is an entire generation.
    old, new = fixture[-2:]
    observed = {src: path.read_bytes() for src, path, _ in fixture[3]}
    assert observed in (old, new)
    with pytest.raises(rail.Blocked, match="RECOVERED"):
        invoke(fixture)
    assert_material(fixture, old)
    assert journal(fixture)[-1]["event"] == "ROLLED_BACK"


@pytest.mark.parametrize("point", ["rollback_before_exchange", "rollback_after_exchange"])
def test_rollback_error_preserves_both_errors_and_recovery(fixture, point):
    def fault(at):
        if at in ("before_identity", point):
            raise OSError(at)
    with pytest.raises(rail.Blocked, match="ROLLBACK"):
        invoke(fixture, fault)
    events = journal(fixture)
    assert any(e["event"] == "FAILED" for e in events)
    assert events[-1]["event"] == "ROLLBACK_FAILED"
    with pytest.raises(rail.Blocked, match="RECOVERED"):
        invoke(fixture)
    assert_material(fixture, fixture[-2])


def test_mixed_live_generation_rejected_without_overwrite(fixture):
    for src, path, _ in fixture[3]:
        if src == sorted(rail.UPDATE_FILES)[0]:
            path.write_bytes(fixture[-1][src])
    with pytest.raises(rail.Blocked):
        invoke(fixture)
    assert json.loads(fixture[1].read_text())["management_controller_commit"] == "a"*40


def test_loaded_verification_failure_rollback(fixture, monkeypatch):
    def reject(material):
        raise rail.Blocked("LOADED_IDENTITY_DRIFT")
    monkeypatch.setattr(rail, "verify_controller_imports", reject)
    with pytest.raises(rail.Blocked, match="LOADED_IDENTITY_DRIFT"):
        invoke(fixture)
    assert_material(fixture, fixture[-2])



def test_real_exchange_same_filesystem_and_no_renameat2(tmp_path, monkeypatch):
    import ctypes
    from types import SimpleNamespace

    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    (left / "first").write_bytes(b"old")
    (right / "first").write_bytes(b"new")
    assert left.stat().st_dev == right.stat().st_dev
    rail.exchange_directories(left, right)
    assert (left / "first").read_bytes() == b"new"
    assert (right / "first").read_bytes() == b"old"
    rail.exchange_directories(left, right)
    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_kw: SimpleNamespace())
    with pytest.raises(rail.Blocked, match="ATOMIC_EXCHANGE_UNSUPPORTED"):
        rail.exchange_directories(left, right)
    assert (left / "first").read_bytes() == b"old"
    assert (right / "first").read_bytes() == b"new"


def test_restrictive_umask_candidate_and_marker_modes(fixture):
    previous = os.umask(0o077)
    try:
        proof = invoke(fixture)
    finally:
        os.umask(previous)
    assert fixture[0].stat().st_mode & 0o777 == 0o755
    assert fixture[1].stat().st_mode & 0o777 == 0o640
    for _, path, mode in fixture[3]:
        assert path.stat().st_mode & 0o777 == mode
    assert json.loads(fixture[1].read_text()) == proof
    assert_material(fixture, fixture[-1])


def test_actual_candidate_import_identity(tmp_path, monkeypatch):
    # Copy exact checked-out executable bytes, not synthetic module stubs.
    root = Path(__file__).resolve().parents[1]
    live = tmp_path / "controller"
    live.mkdir()
    material = {source: (root / source).read_bytes() for source, _, _ in rail.FILES}
    for source, target, mode in rail.FILES:
        if target != rail.UNIT:
            dest = live / target.name
            dest.write_bytes(material[source])
            dest.chmod(mode)
    monkeypatch.setattr(rail, "DIR", live)
    monkeypatch.setattr(rail, "inactive", lambda: None)
    rail.verify_controller_imports(material)
    assert not (live / "__pycache__").exists()
    helper = live / "release_controller_github.py"
    helper.write_bytes(helper.read_bytes() + b"\n# drift\n")
    with pytest.raises(rail.Blocked, match="LOADED_IDENTITY_DRIFT"):
        rail.verify_controller_imports(material)


def test_journal_recovers_after_real_process_exit(fixture):
    # Child dies after atomic exchange, without exception unwinding. Recovery
    # in the parent has no child process-local state, only durable files.
    pid = os.fork()
    if pid == 0:
        def fault(point):
            if point == "after_exchange":
                os._exit(73)
        try:
            invoke(fixture, fault)
        except BaseException:
            os._exit(74)
        os._exit(75)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 73
    assert_material(fixture, fixture[-1])
    assert journal(fixture)[-1]["event"] == "EXCHANGE_INTENT"
    with pytest.raises(rail.Blocked, match="RECOVERED"):
        invoke(fixture)
    assert_material(fixture, fixture[-2])
    assert journal(fixture)[-1]["event"] == "ROLLED_BACK"



def component_fixture(fixture, monkeypatch):
    old, new = fixture[-2:]
    unit_source = rail._unit_source()
    source = next(p for p, _, _ in rail.FILES if p.endswith("/cripta-release-controller"))
    old[unit_source] = b"[Service]\nTimeoutStartSec=1800\n"
    new.clear()
    new.update(old)
    new[source] = b"# reviewed component controller\n"
    new[unit_source] = old[unit_source].replace(b"1800", b"5400")
    rail.UNIT.write_bytes(old[unit_source])
    proof = rail.record("a"*40, "b"*40, "c"*40, old, old, {})
    fixture[1].write_bytes(rail.canonical(proof))
    monkeypatch.setattr(rail, "_inactive_reconcile", lambda: None)
    monkeypatch.setattr(rail, "run", lambda *args, **kwargs: b"")
    monkeypatch.setattr(rail, "show", lambda *args: {"TimeoutStartUSec": "1h 30min"})

    def replace(path, raw, mode):
        path.write_bytes(raw)
        path.chmod(mode)

    monkeypatch.setattr(rail, "replace_file", replace)


def test_component_timeout_update_preserves_old_worker_scope(fixture, monkeypatch):
    component_fixture(fixture, monkeypatch)
    result = invoke(fixture)
    assert result["management_controller_commit"] == "d"*40
    assert_material(fixture, fixture[-1])
    assert journal(fixture)[-1]["event"] == "COMMITTED"


@pytest.mark.parametrize("point", ["after_exchange", "after_unit_replace", "after_unit_reload"])
def test_component_timeout_crash_reconciles_exact_unit_and_code(fixture, monkeypatch, point):
    component_fixture(fixture, monkeypatch)

    def fault(at):
        if at == point:
            raise Crash()

    with pytest.raises(Crash):
        invoke(fixture, fault)
    with pytest.raises(rail.Blocked, match="RECOVERED"):
        invoke(fixture)
    assert_material(fixture, fixture[-2])
    assert journal(fixture)[-1]["event"] == "ROLLED_BACK"


def test_component_unit_change_cannot_extend_privileges(fixture, monkeypatch):
    component_fixture(fixture, monkeypatch)
    fixture[-1][rail._unit_source()] += b"ReadWritePaths=/\n"
    with pytest.raises(rail.Blocked, match="UPDATE_UNIT_TIMEOUT_SCOPE"):
        invoke(fixture)
    assert_material(fixture, fixture[-2])


def test_socket_diagnostics_only_exact_address_family_delta(fixture, monkeypatch):
    component_fixture(fixture, monkeypatch)
    old, new = fixture[-2:]
    path = rail._unit_source()
    old[path] = (b"[Service]\nTimeoutStartSec=5400\n"
                 b"RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\n")
    new[path] = old[path].replace(
        b"RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\n",
        b"# UNIX_DIAG socket ownership proof in the management controller only.\n"
        b"RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK\n",
    )
    assert rail._update_scope(old, new) == rail.COMPONENT_UPDATE_FILES
    new[path] += b"ReadWritePaths=/\n"
    with pytest.raises(rail.Blocked):
        rail._update_scope(old, new)



@pytest.mark.parametrize("changed", sorted(rail.UPDATE_FILES))
def test_single_reviewed_management_file_update(fixture, changed):
    old, new = fixture[-2:]
    new.clear()
    new.update(old)
    new[changed] = b"# reviewed single-file change\n"
    result = invoke(fixture)
    assert result["management_controller_commit"] == "d"*40
    assert_material(fixture, new)
    assert journal(fixture)[-1]["event"] == "COMMITTED"
    assert invoke(fixture) == result


@pytest.mark.parametrize("point", ["after_first_file", "after_exchange", "after_marker"])
def test_single_file_update_rollback(fixture, point):
    old, new = fixture[-2:]
    new.clear()
    new.update(old)
    changed = "operations/infrastructure/cripta-release-controller"
    new[changed] = b"# reviewed controller\n"

    def fault(at):
        if at == point:
            raise OSError("single-file fixture fault")

    with pytest.raises(OSError):
        invoke(fixture, fault)
    assert_material(fixture, old)
    assert journal(fixture)[-1]["event"] == "ROLLED_BACK"


def test_management_scope_rejects_empty_extra_and_security_gate_delta(fixture):
    old = fixture[-2]
    gate = "operations/infrastructure/release_controller_gate.py"
    with pytest.raises(rail.Blocked, match="UPDATE_CODE_SCOPE"):
        rail._update_scope(old, old)
    with pytest.raises(rail.Blocked, match="UPDATE_CLOSURE_FILE_SET"):
        rail._update_scope(old, {**old, "unreviewed.py": b"new"})
    with pytest.raises(rail.Blocked, match="UPDATE_CODE_SCOPE"):
        rail._update_scope(old, {**old, gate: b"changed security gate"})


def test_management_snapshot_does_not_query_trading_inventory(tmp_path, monkeypatch):
    monkeypatch.setattr(rail, "STATE", tmp_path)
    (tmp_path / "INSTALLED_COMMIT").write_text("a" * 40 + "\n")
    units = {"MainPID": "10", "NRestarts": "0", "ActiveState": "active",
             "ExecMainStartTimestampMonotonic": "100", "NeedDaemonReload": "no"}
    monkeypatch.setattr(rail, "show", lambda *_: dict(units))

    def forbidden(*args, **kwargs):
        pytest.fail("technical management update queried DB or trading inventory")

    monkeypatch.setattr(rail, "run", forbidden)
    assert rail.snapshot() == {
        "units": dict.fromkeys(rail.NEIGHBORS, units),
        "global_commit": "a" * 40 + "\n",
    }


def test_migration_actor_unit_delta_is_exact_reviewed_prior():
    source = rail._unit_source()
    current = (Path(__file__).resolve().parents[1] / source).read_bytes().replace(
        b"TimeoutStartSec=21600\n", b"TimeoutStartSec=5400\n",
    )
    old_unit = current.replace(rail._MIGRATION_ACTOR_DELTA, b"NoNewPrivileges=yes\n")
    assert rail.digest(old_unit) == rail._MIGRATION_ACTOR_PRIOR_UNIT_SHA256
    old = {p: b"unchanged" for p, _, _ in rail.FILES}
    old[source] = old_unit
    new = {**old, source: current}
    assert rail._update_scope(old, new) == frozenset({source})
    for extra in (b"ReadWritePaths=/\n", b"AmbientCapabilities=CAP_SYS_ADMIN\n",
                  b"CapabilityBoundingSet=~\n"):
        with pytest.raises(rail.Blocked):
            rail._update_scope(old, {**new, source: current + extra})
    with pytest.raises(rail.Blocked):
        rail._update_scope(old, {**new, source: current.replace(
            b"NoNewPrivileges=yes", b"NoNewPrivileges=no",
        )})
    with pytest.raises(rail.Blocked):
        rail._update_scope({**old, source: old_unit + b"# drift\n"},
                           {**new, source: current + b"# drift\n"})


@pytest.mark.parametrize("failure", [False, True])
def test_migration_actor_unit_only_install_and_rollback(fixture, monkeypatch, failure):
    component_fixture(fixture, monkeypatch)
    old, new = fixture[-2:]
    source = rail._unit_source()
    current = (Path(__file__).resolve().parents[1] / source).read_bytes().replace(
        b"TimeoutStartSec=21600\n", b"TimeoutStartSec=5400\n",
    )
    old[source] = current.replace(rail._MIGRATION_ACTOR_DELTA, b"NoNewPrivileges=yes\n")
    new.clear()
    new.update(old)
    new[source] = current
    rail.UNIT.write_bytes(old[source])
    def properties(*_args):
        return {
            "TimeoutStartUSec": "1h 30min",
            "RestrictAddressFamilies": "AF_UNIX AF_INET AF_INET6 AF_NETLINK",
            "AmbientCapabilities": (
                "cap_setuid" if rail._MIGRATION_ACTOR_DELTA in rail.UNIT.read_bytes() else ""
            ),
            "CapabilityBoundingSet": "cap_setuid cap_setgid",
            **{key: "yes" for key in (
                "PrivateTmp", "PrivateDevices", "ProtectHome", "ProtectKernelTunables",
                "ProtectKernelModules", "ProtectControlGroups", "RestrictSUIDSGID",
                "LockPersonality",
            )},
        }
    monkeypatch.setattr(rail, "show", properties)
    fixture[1].write_bytes(rail.canonical(rail.record(
        "a"*40, "b"*40, "c"*40, old, old, properties(),
    )))
    def fail(at):
        if at == "after_unit_reload":
            raise RuntimeError("injected")
    if failure:
        with pytest.raises(RuntimeError, match="injected"):
            invoke(fixture, fail)
        assert_material(fixture, old)
        assert journal(fixture)[-1]["event"] == "ROLLED_BACK"
    else:
        result = invoke(fixture)
        assert result["effective_systemd"]["AmbientCapabilities"] == ["cap_setuid"]
        assert_material(fixture, new)
        assert journal(fixture)[-1]["event"] == "COMMITTED"


@pytest.mark.parametrize("point", [
    None, "after_exchange", "after_unit_replace", "after_unit_reload",
])
def test_job_management_closure_exact_update_and_crash_reconcile(fixture, monkeypatch, point):
    component_fixture(fixture, monkeypatch)
    old, new = fixture[-2:]
    source = rail._unit_source()
    old[source] = b"[Service]\nTimeoutStartSec=5400\n"
    new.clear()
    new.update(old)
    for path in rail.JOB_UPDATE_FILES - {source}:
        new[path] = b"# reviewed typed-job closure\n" + old[path]
    new[source] = old[source].replace(b"5400", b"21600")
    rail.UNIT.write_bytes(old[source])
    proof = rail.record("a"*40, "b"*40, "c"*40, old, old, {})
    fixture[1].write_bytes(rail.canonical(proof))
    monkeypatch.setattr(rail, "show", lambda *args: {"TimeoutStartUSec": "6h"})
    assert rail._update_scope(old, new) == rail.JOB_UPDATE_FILES
    with pytest.raises(rail.Blocked, match="UPDATE_JOB_EXACT_UNIT_SCOPE"):
        rail._update_scope(old, {**new, source: new[source] + b"ReadWritePaths=/\n"})
    if point is None:
        assert invoke(fixture)["management_controller_commit"] == "d"*40
        assert_material(fixture, new)
    else:
        def fault(at):
            if at == point:
                raise Crash()
        with pytest.raises(Crash):
            invoke(fixture, fault)
        with pytest.raises(rail.Blocked, match="RECOVERED"):
            invoke(fixture)
        assert_material(fixture, old)
        assert journal(fixture)[-1]["event"] == "ROLLED_BACK"

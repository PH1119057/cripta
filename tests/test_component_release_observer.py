"""Retained Observer adapter selection and scoped whole-unit rollback."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
observer = importlib.import_module("component_release_observer")
runtime = importlib.import_module("component_release_runtime")


def test_reviewed_observer_request_only_retained_owner():
    plan = observer.parse_observer_request(json.dumps({
        "schema_version": 1, "component": "ENTRY_OBSERVER",
        "payload": observer.retained.PAYLOAD, "baseline": observer.retained.PREVIOUS,
        "producer": observer.retained.PRODUCER, "manifest_sha256": "a" * 64,
        "retained_journal_sha256": observer.retained.JOURNAL_SHA256,
        "source_session": "a" * 32,
    }).encode())
    assert plan["component"] == "ENTRY_OBSERVER"
    for patch in (
        {"component": "PRIVATE_RUNTIME"}, {"payload": "f" * 40},
        {"retained_journal_sha256": "a" * 64}, {"source_session": "../etc"},
        {"command": "arbitrary"},
    ):
        with pytest.raises(RuntimeError, match="OBSERVER_"):
            observer.parse_observer_request(json.dumps({**plan, **patch}).encode())


def test_observer_whole_unit_binding_only_exact_unit(tmp_path, monkeypatch):
    old, new = b"[Service]\nold\n", b"[Service]\nnew\n"
    monkeypatch.setattr(observer.historical, "build_unit", lambda data: new if data == old else b"")
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    actor = observer.ObserverUnitBindings(
        commit=observer.retained.PAYLOAD, old=old, new=new,
        preflight=lambda: {}, loaded_check=lambda *_: None,
        signed_check=lambda: None, neighbor_check=lambda _: None,
    )
    path = tmp_path / observer._UNIT
    path.write_bytes(old)
    monkeypatch.setattr(actor, "_path", lambda unit: path)
    monkeypatch.setattr(actor, "_read", lambda target: target.read_bytes())
    monkeypatch.setattr(actor, "prove_stopped", lambda: None)
    # Synthetic systemd directory is modeled as root-owned even on an
    # unprivileged CI runner. Actual file replacement and fsync still run.
    lstat = Path.lstat

    def root_parent(target):
        info = lstat(target)
        if target == tmp_path:
            return SimpleNamespace(st_mode=info.st_mode & ~0o022, st_uid=0)
        return info

    monkeypatch.setattr(Path, "lstat", root_parent)
    actor.switch(to_candidate=True)
    assert path.read_bytes() == new
    actor.switch(to_candidate=False)
    assert path.read_bytes() == old
    with pytest.raises(RuntimeError, match="OBSERVER_UNIT_SCOPE"):
        observer.ObserverUnitBindings._path("postgresql.service")


def test_observer_requires_private_terminal_acceptance():
    source = (Path(__file__).resolve().parents[1] /
              "operations/infrastructure/component_release_host.py").read_text()
    assert source.index('if last["phase"] == "COMPONENT_RELEASE_COMMITTED":') < source.index(
        "adapter.run_observer_release("
    ) < source.index('\"OBSERVER_REQUIRES_PRIVATE_ACCEPTANCE\"')
    assert "historical.run_once(" not in (
        Path(observer.__file__).read_text()
    )
    assert "historical._register(" not in Path(observer.__file__).read_text()


def test_retry_only_exact_failed_precheckpoint_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(observer, "_protected", lambda *args, **kwargs: None)
    req, old_main, main = "a" * 64, "b" * 40, "c" * 40
    old, new = b"old", b"new"
    neighbors = {"units": {}, "global": "same"}
    initial = {"rows": ["retained"]}
    sha = "d" * 64
    journal = tmp_path / "journal"
    phases = [
        "ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT",
        "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
        "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_OBSERVER_NEIGHBOR_DRIFT",
        "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
        "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT", "ROLLBACK_IDENTITY_VERIFIED",
        "COMPONENT_ROLLBACK_CAUSE:COMPONENT_HOST_OBSERVER_NEIGHBOR_DRIFT",
    ]
    rows = [{"phase": phase} for phase in phases]
    rows[0].update(main=old_main, request_sha256=req)
    journal.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    backup = observer._observer_backup(tmp_path, req, 1)
    backup.mkdir()
    (backup / "prior.service").write_bytes(old)
    (backup / "manifest.json").write_text(json.dumps({
        "main": old_main, "prior_unit_sha256": observer._hash(old),
        "candidate_unit_sha256": observer._hash(new), "retained_journal_sha256": sha,
        "initial": initial, "neighbors": neighbors,
    }))
    args = (journal, tmp_path, req, main, old, new, neighbors)
    assert observer._reconcile_observer_attempt(*args, initial, sha) == 2
    with pytest.raises(RuntimeError, match="OBSERVER_PRIOR_ROLLBACK_DRIFT"):
        observer._reconcile_observer_attempt(*args, {"rows": ["advanced"]}, sha)
    journal.write_text(json.dumps(rows[0]) + "\n")
    with pytest.raises(RuntimeError, match="OBSERVER_PRIOR_OUTCOME_UNKNOWN"):
        observer._reconcile_observer_attempt(*args, initial, sha)


def test_socket_diagnostics_rejects_rc_zero_with_stderr(monkeypatch):
    monkeypatch.setattr(observer.subprocess, "run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stdout="", stderr="netlink denied"))
    with pytest.raises(RuntimeError, match="OBSERVER_SOCKET_DIAGNOSTICS_UNAVAILABLE"):
        observer._socket_table()


def test_socket_preflight_actual_reciprocal_peer():
    import shutil

    if not shutil.which("ss") or sys.platform != "linux":
        pytest.skip("Linux ss required")
    observer._socket_preflight()


def test_socket_peer_proof_rejects_wrong_reciprocal_link(monkeypatch):
    monkeypatch.setattr(observer, "_socket_table", lambda: {
        "100": ("/var/run/postgresql/.s.PGSQL.5432", "200", [99]),
        "200": ("*", "300", [123]),
    })
    assert observer._observer_socket_owners([99])[0]["pid"] is None


def test_socket_peer_proof_requires_exact_backend_and_client(monkeypatch):
    monkeypatch.setattr(observer, "_socket_table", lambda: {
        "100": ("/var/run/postgresql/.s.PGSQL.5432", "200", [99]),
        "200": ("*", "100", [123]),
    })
    monkeypatch.setattr(observer.historical, "_advisory_process_identity", lambda pid: {
        "pid": pid, "start_ticks": 4, "commit": "a" * 40,
    })
    assert observer._observer_socket_owners([99]) == [
        {"backend_pid": 99, "pid": 123, "start_ticks": 4, "commit": "a" * 40},
    ]


def test_successor_request_and_exact_source_scope(tmp_path):
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/component_release_observer_request.json")
    plan = observer.parse_observer_request(path.read_bytes())
    assert plan["schema_version"] == 2
    for patch in (
        {"payload": "not-a-sha"}, {"payload": plan["baseline"]},
        {"baseline": "f" * 40}, {"producer": "f" * 40},
        {"source_session": "../etc"}, {"command": "arbitrary"},
    ):
        with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_REQUEST"):
            observer.parse_observer_request(json.dumps({**plan, **patch}).encode())
    def wrong_delta(*args):
        return b"src/unrelated.py\n" if args[0] == "diff" else b""
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_SOURCE_SCOPE"):
        observer._prepare_successor(plan, "f" * 40, wrong_delta, tmp_path, b"old")


def test_successor_whole_unit_only_replaces_pinned_paths():
    previous, payload = "a" * 40, "b" * 40
    root = str(observer.component_release_root("ENTRY_OBSERVER", previous)).encode()
    old = (root + b"\n") * 8 + b"Environment=CRIPTA_RELEASE_COMMIT=" + previous.encode() + b"\n"
    assert observer._successor_unit(old, previous, payload) == old.replace(
        previous.encode(), payload.encode())
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_UNIT_SCOPE"):
        observer._successor_unit(old + root, previous, payload)

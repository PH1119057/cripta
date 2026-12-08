"""Exit pinned dependency controller contract; no production invocations."""
from __future__ import annotations

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
import component_dependency_exit as ex  # noqa: E402
import component_dependency_prepare as stage  # noqa: E402


def request():
    return {
        "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY_EXIT",
        "component": "EXIT", "source_commit": "a" * 40,
        "source_compatibility_commit": "b" * 40,
        **{name: "c" * 64 for name in (
            "dependency_digest", "source_sha256", "prior_unit_sha256",
            "archive_sha256", "manifest_sha256", "payload_sha256", "dependency_lock_sha256",
            "restart_python_sha256",
        )},
    }


def test_exit_request_fixed_schema_and_independent_scope():
    raw = json.dumps(request()).encode()
    assert stage.parse_binding_request(raw) == request()
    for changes in ({"component": "GATEWAY"}, {"prior_unit_sha256": "bad"},
                    {"source_compatibility_commit": "../foreign"}, {"path": "/tmp"},
                    {"schema_version": True}):
        with pytest.raises(RuntimeError):
            stage.parse_binding_request(json.dumps({**request(), **changes}).encode())
    other = {
        "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY",
        "component": "BYBIT_LATENCY", "source_commit": "a" * 40,
        "source_sha256": "c" * 64, "dependency_digest": "c" * 64,
    }
    with pytest.raises(RuntimeError, match="EXIT_INDEPENDENT_SCOPE"):
        stage._binding_members(json.dumps({
            "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY_BATCH",
            "members": [raw.decode(), json.dumps(other)],
        }).encode())


def row():
    return {
        "service": "p90_r06_exit_owner", "state": ex._READY, "result": ex._READY,
        "release_commit": request()["source_compatibility_commit"],
        "p90_r06_exit_owner": "ENABLED", "generic_consumer": "DISABLED",
        "observed_at": datetime.now(UTC).isoformat(), "error": None,
    }


def test_exit_status_accepts_open_processing_without_flat_gate():
    start = time.time() - 1
    flat = row()
    assert ex.sample(request(), flat, started=start, previous=0)[1] == "CYCLE_COMPLETED"
    active = {**flat, "state": ex._RUNNING,
              "result": "RECOVERY=P90_TRAIL_RECOVERY_ALREADY_ARMED|"
                        "P90_R06_EXIT_OWNER_RUNNING|P90_R06_EXIT_CLOSED_NO_POSITION"}
    assert ex.sample(request(), active, started=start, previous=0)[1] == "CYCLE_COMPLETED"


def test_exit_status_separates_external_read_and_rejects_invalid_evidence():
    start = time.time() - 1
    blocked = {**row(), "state": ex._BLOCKED, "result": "BLOCKED",
               "error": "P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE"}
    assert ex.sample(request(), blocked, started=start, previous=0)[1] == (
        "DEPENDENT_READ_UNAVAILABLE"
    )
    scoped = {**blocked, "error": "P90_R06_EXIT_PRIVATE_UID_MISMATCH"}
    assert ex.sample(request(), scoped, started=start, previous=0)[1] == (
        "SCOPED_BEHAVIOR_UNVERIFIED"
    )
    nested = {**row(), "state": ex._RUNNING, "result":
              "RECOVERY=P90_TRAIL_RECOVERY_BLOCKED:P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE|"
              "P90_R06_EXIT_OWNER_RUNNING|P90_R06_EXIT_CLOSED_NO_POSITION"}
    assert ex.sample(request(), nested, started=start, previous=0)[1] == (
        "SCOPED_BEHAVIOR_UNVERIFIED"
    )
    for bad in ({**row(), "release_commit": "d" * 40},
                {**row(), "observed_at": "2000-01-01T00:00:00+00:00"},
                {**blocked, "error": "ModuleNotFoundError"},
                {**row(), "generic_consumer": "ENABLED"}):
        with pytest.raises(RuntimeError):
            ex.sample(request(), bad, started=start, previous=0)


def test_exit_lock_requires_exact_nine_unique_distributions():
    raw = b"\n".join((f"p{i}==1.2.3 --hash=sha256:" + "a" * 64).encode()
                     for i in range(9))
    assert len(ex.locked_versions(raw)) == 9
    with pytest.raises(RuntimeError):
        ex.locked_versions(raw + b"\n" + raw.splitlines()[0])
    with pytest.raises(RuntimeError):
        ex.locked_versions(raw.replace(b"==1.2.3", b">=1.2.3"))


def test_exit_candidate_selection_uses_existing_locked_binder(tmp_path, monkeypatch):
    raw = json.dumps(request()).encode()
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    import component_release_host as host
    monkeypatch.setattr(host, "_protected", Mock())
    lock = tmp_path / "lock"
    lock.touch()
    dependency = tmp_path / "dependency"
    verify = Mock(return_value=dependency)
    monkeypatch.setattr(stage, "_verify_binding_dependency", verify)
    bound = Mock(return_value="COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED")
    monkeypatch.setattr(stage, "_bind_dependency_locked", bound)
    source = Mock()
    assert stage.bind_dependency(
        raw, reviewed_main="e" * 40, git_bytes=Mock(return_value=raw),
        source_check=source, state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
    ) == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    verify.assert_called_once_with(tmp_path, request()["dependency_digest"])
    assert bound.call_count == 1
    assert bound.call_args.kwargs["dependency"] == dependency

def test_reviewed_exit_request_selects_exact_immutable_identity():
    raw = b'''{
  "schema_version": 6,
  "operation": "BIND_SEALED_DEPENDENCY_EXIT",
  "component": "EXIT",
  "dependency_digest": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
  "source_commit": "e5339f15cce5f24ab0dc7ee8fdfac3afec8c5869",
  "source_compatibility_commit": "8bd45e9874d6ce811d7261ee152fc2c43729e1b9",
  "source_sha256": "4db1cb64e126a8ace3f9e1568702c19159720225a0c71a6734ae39d796b18b5d",
  "prior_unit_sha256": "47bbf471a33f7fcdfe86e36b104f573afce66173f16c8c0f6388cf3293a08b88",
  "archive_sha256": "829d3309ad71e58d7968e8746e012503bdeba6cdc11674ca9df6278987109527",
  "manifest_sha256": "8ed8daf1354ecf9ffd9680d1c79ba9ac4f25ecf254edf65ddf33b2c8247ef137",
  "payload_sha256": "ed1f0fa1e8eb280cac6a9f29372f41bcf9f5cfaffcd9fecf6859b19e2ca9fea2",
  "dependency_lock_sha256": "eb9a7aea12c9be5836b32c2c18570adf395f0512d3c3f1bff10a1853d3ef6c15",
  "restart_python_sha256": "6aadb2fdb67d93edade833a074619e6be6b060d25ef47b0cebb6f0aa952bd410"
}
'''
    plan = stage.parse_binding_request(raw)
    assert plan["component"] == "EXIT"
    assert plan["source_commit"] == "e5339f15cce5f24ab0dc7ee8fdfac3afec8c5869"
    assert plan["source_compatibility_commit"] != plan["source_commit"]
    assert plan["restart_python_sha256"] == (
        "6aadb2fdb67d93edade833a074619e6be6b060d25ef47b0cebb6f0aa952bd410"
    )

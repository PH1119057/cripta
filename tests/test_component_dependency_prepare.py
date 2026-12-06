"""Common dependency preparation boundary; no production calls."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_dependency_prepare as stage  # noqa: E402
import component_release_host as host  # noqa: E402


def request():
    return {
        "schema_version": 5, "operation": "PREPARE_DEPENDENCY_BUNDLE",
        "manifest_sha256": "a" * 64, "recipe_sha256": "b" * 64,
        "candidate_work": "common-dependency-candidate-abcd1234",
        "candidate_receipt_sha256": "c" * 64, "candidate_source_commit": "d" * 40,
    }


def test_only_fixed_package_preparation_request():
    assert stage.parse_request(json.dumps(request()).encode()) == request()
    for change in ({"candidate_work": "../etc"}, {"operation": "RUN"},
                   {"manifest_sha256": "bad"}, {"command": "arbitrary"},
                   {"schema_version": True}):
        with pytest.raises(RuntimeError, match="DEPENDENCY_PREPARE_REQUEST"):
            stage.parse_request(json.dumps({**request(), **change}).encode())


def test_input_file_permissions_and_link_boundary(tmp_path):
    p = tmp_path / "archive.deb"
    p.write_bytes(b"package")
    p.chmod(0o664)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(RuntimeError, match="INPUT_OWNER_MODE"):
            stage._owned_file(fd, p.name, os.geteuid(), 100)
        p.chmod(0o600)
        handle, _ = stage._owned_file(fd, p.name, os.geteuid(), 100)
        with handle:
            assert handle.read() == b"package"
        (tmp_path / "link.deb").symlink_to(p)
        with pytest.raises(OSError):
            stage._owned_file(fd, "link.deb", os.geteuid(), 100)
    finally:
        os.close(fd)


def test_current_request_and_exact_reviewed_manifest():
    root = Path(__file__).resolve().parents[1]
    plan = stage.parse_request(b'''{
  "schema_version": 5,
  "operation": "PREPARE_DEPENDENCY_BUNDLE",
  "manifest_sha256": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
  "recipe_sha256": "a794c39111b044841b5fface719323386f0a1257046a2ca30395307b02d6746d",
  "candidate_work": "common-dependency-candidate-0r7dbtk9",
  "candidate_receipt_sha256": "15bc4b1e72ebb67fe4481de3c98d7b1c7189fe77088d785d4ff77bc14b99b144",
  "candidate_source_commit": "b422c2121de4f243f76ee564682f0a229216cb72"
}
''')
    manifest = (root / stage._MANIFEST).read_bytes()
    recipe = (root / stage._RECIPE).read_bytes()
    files = stage.dep._records(manifest, plan["manifest_sha256"])
    assert stage.dep.digest(recipe) == plan["recipe_sha256"]
    assert set(json.loads(recipe)) == set(files) - {stage.dep._LAUNCHER}


def test_controller_dispatches_only_fixed_prepare_adapter(monkeypatch, tmp_path):
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    adapter = Mock()
    adapter.prepare.return_value = "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    loader = Mock(return_value=adapter)
    monkeypatch.setattr(host, "_load_dependency_prepare", loader)
    raw = json.dumps(request()).encode()
    git, source = Mock(), Mock()
    assert host.run_component_release(
        raw, reviewed_main="e" * 40, git_bytes=git, source_check=source,
        state_root=tmp_path, backup_root=tmp_path / "backup", lock_path=tmp_path / "lock",
    ) == "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    loader.assert_called_once_with("e" * 40, git, tmp_path)
    adapter.prepare.assert_called_once_with(
        raw, reviewed_main="e" * 40, git_bytes=git, source_check=source,
        state_root=tmp_path, lock_path=tmp_path / "lock",
    )


def test_dependency_binding_request_and_exact_unit():
    root = Path(__file__).resolve().parents[1]
    plan = stage.parse_binding_request((root / stage._REQUEST).read_bytes())
    assert plan["component"] == "BYBIT_LATENCY"
    assert plan["source_commit"] != plan["baseline_commit"]
    prior = (root / stage._LATENCY_PRIOR).read_bytes()
    assert len(prior) == 671 and not prior.endswith(b"\n")
    assert stage.dep.digest(prior) == (
        "dae6d7814486943e3eaf29fea0e69dc9d195624292068fcdafa0e941a282b9a9"
    )
    candidate_root = Path("/srv/cripta/components/bybit_latency/releases") / plan["source_commit"]
    bundle = Path("/srv/cripta/components/dependencies") / plan["dependency_digest"]
    new = stage.latency_binding(prior, candidate_root, bundle)
    assert new.count(b"ExecStart=") == 1
    assert (str(bundle / "usr/bin/python") + " -B -S -P ").encode() in new
    assert b"ReadWritePaths=/var/lib/cripta/connectivity\n" in new
    assert b"User=cripta\nGroup=cripta\n" in new
    assert b"runtime/current" not in new
    for change in ({"component": "EXIT"}, {"source_commit": "../x"},
                   {"baseline_commit": "../x"},
                   {"command": "arbitrary"}, {"schema_version": True}):
        with pytest.raises(RuntimeError, match="BIND_REQUEST"):
            stage.parse_binding_request(json.dumps({**plan, **change}).encode())
    with pytest.raises(RuntimeError, match="BIND_PRIOR_COMMAND"):
        stage.latency_binding(prior + b"ExecStart=/bin/false\n", candidate_root, bundle)


def test_public_progress_requires_current_stream_and_fresh_messages(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {"state": "connected", "messages": 101, "connected_since_epoch": 98,
           "updated_at_epoch": 99, "last_message_epoch_ms": 99500}
    assert stage._public_sample(row, started=98, previous=100) == 101
    for change in ({"state": "reconnecting"}, {"messages": 100},
                   {"connected_since_epoch": 90}, {"last_message_epoch_ms": 90000}):
        with pytest.raises(RuntimeError, match="BIND_PUBLIC_PROGRESS"):
            stage._public_sample({**row, **change}, started=98, previous=100)


def test_controller_dispatches_fixed_dependency_binding(monkeypatch, tmp_path):
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    adapter = Mock()
    adapter.bind_dependency.return_value = "COMPONENT_RUNTIME_ACCEPTED"
    monkeypatch.setattr(host, "_load_dependency_prepare", Mock(return_value=adapter))
    root = Path(__file__).resolve().parents[1]
    raw = (root / stage._REQUEST).read_bytes()
    git, check = Mock(), Mock()
    assert host.run_component_release(
        raw, reviewed_main="e" * 40, git_bytes=git, source_check=check,
        state_root=tmp_path, backup_root=tmp_path / "backup", lock_path=tmp_path / "lock",
    ) == "COMPONENT_RUNTIME_ACCEPTED"
    adapter.bind_dependency.assert_called_once_with(
        raw, reviewed_main="e" * 40, git_bytes=git, source_check=check,
        state_root=tmp_path, backup_root=tmp_path / "backup", lock_path=tmp_path / "lock",
    )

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
    plan = stage.parse_request((root / stage._REQUEST).read_bytes())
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

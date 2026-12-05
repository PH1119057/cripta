"""Regression-first: independent component backup is not disaster recovery."""
from __future__ import annotations

import ast
import importlib
import inspect
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
host = importlib.import_module("component_release_host")
observer = importlib.import_module("component_release_observer")


@pytest.mark.parametrize("release", [host.run_component_release, observer.run_observer_release])
def test_component_release_no_direct_full_system_backup(release):
    calls = {
        n.func.id for n in ast.walk(ast.parse(inspect.getsource(release)))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert "_fresh_backup" not in calls, "SCOPED_RELEASE_REQUIRES_FULL_SYSTEM_BACKUP"


@pytest.mark.parametrize("component", ["PRIVATE_RUNTIME", "ENTRY_OBSERVER"])
def test_independent_backup_reference_no_system_archive(tmp_path, monkeypatch, component):
    commit = "a" * 40
    root = tmp_path / commit
    root.mkdir()
    marker = root / "INSTALLED_COMMIT"
    marker.write_text(commit + "\n")
    manifest = root / "COMPONENT_MANIFEST.json"
    manifest.write_bytes(b"reviewed prior manifest")
    expected = host._hash(manifest.read_bytes())
    monkeypatch.setattr(host, "component_release_root", lambda *_: root)
    monkeypatch.setattr(host, "_protected", lambda *a, **kw: a[0].lstat())

    def forbidden():
        pytest.fail("independent release read system backup")

    monkeypatch.setattr(host, "_fresh_backup", forbidden)
    receipt = host._release_backup(component, commit, prior_manifest_sha256=expected)
    assert receipt["mode"] == "COMPONENT_IMMUTABLE_REFERENCE"
    assert receipt["component"] == component
    assert receipt["prior_commit"] == commit
    assert receipt["prior_manifest_sha256"] == expected
    assert receipt["prior_root"] == str(root)
    manifest.write_bytes(b"tampered prior manifest")
    with pytest.raises(RuntimeError, match="ROLLBACK_REFERENCE_MANIFEST"):
        host._release_backup(component, commit, prior_manifest_sha256=expected)
    manifest.write_bytes(b"reviewed prior manifest")
    marker.write_text("b" * 40 + "\n")
    with pytest.raises(RuntimeError, match="ROLLBACK_REFERENCE_COMMIT"):
        host._release_backup(component, commit, prior_manifest_sha256=expected)


def test_scoped_checkpoint_readback_rejects_changed_unit(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "_protected", lambda *a, **kw: a[0].lstat())
    (tmp_path / "manifest.json").write_bytes(b"manifest")
    (tmp_path / "prior.service").write_bytes(b"old binding")
    host._verify_rollback_checkpoint(tmp_path, b"manifest", {"prior.service": b"old binding"})
    (tmp_path / "prior.service").write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="ROLLBACK_CHECKPOINT_BINDING"):
        host._verify_rollback_checkpoint(tmp_path, b"manifest", {"prior.service": b"old binding"})
    (tmp_path / "prior.service").write_bytes(b"old binding")
    (tmp_path / "manifest.json").write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="ROLLBACK_CHECKPOINT_MANIFEST"):
        host._verify_rollback_checkpoint(tmp_path, b"manifest", {"prior.service": b"old binding"})

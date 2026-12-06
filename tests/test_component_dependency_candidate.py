"""Offline package recipe construction; no production filesystem access."""
from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_dependency_candidate as candidate  # noqa: E402


def test_candidate_alias_and_path_boundary():
    assert candidate._os_target("lib/x86_64-linux-gnu/libpq.so.5") == (
        "usr/lib/x86_64-linux-gnu/libpq.so.5"
    )
    assert candidate._alias_target("usr/lib/x86_64-linux-gnu/libpq.so.5",
                                   "libpq.so.5.16", False) == (
        "usr/lib/x86_64-linux-gnu/libpq.so.5.16"
    )
    with pytest.raises(RuntimeError, match="EXTERNAL_ALIAS"):
        candidate._alias_target("usr/lib/x86_64-linux-gnu/libpq.so.5", "/etc/shadow", False)
    with pytest.raises(RuntimeError, match="WHEEL_MEMBER_PATH"):
        candidate._wheel_target("../foreign.py")


def test_candidate_rejects_wrong_package_hash(tmp_path):
    path = tmp_path / "sample.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("test_module.py", "x = 1")
    with patch.object(candidate.dep, "_records"):
        with pytest.raises(RuntimeError, match="PACKAGE_HASH"):
            candidate.derive(tmp_path, {path.name: "f" * 64})
        manifest, recipe = candidate.derive(tmp_path, {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    import json
    name = "usr/lib/python3.12/site-packages/test_module.py"
    assert json.loads(recipe)[name] == [path.name, "test_module.py"]
    assert json.loads(manifest)["files"][name]["size"] == 5

def test_secure_candidate_input_checks_hash_before_permission_repair(tmp_path):
    path = tmp_path / "sample.whl"
    path.write_bytes(b"verified")
    path.chmod(0o664)
    with pytest.raises(RuntimeError, match="CACHE_ARCHIVE_IDENTITY"):
        candidate._secure_input(path, "f" * 64)
    assert path.stat().st_mode & 0o777 == 0o664
    candidate._secure_input(path, hashlib.sha256(b"verified").hexdigest(), 8)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.read_bytes() == b"verified"


def test_candidate_receipt_mode_is_explicit_and_bytes_immutable(tmp_path):
    import json
    import os

    target = tmp_path / "receipt.json"
    old = os.umask(0)
    try:
        candidate._write_receipt(target, {"state": "PASS"})
    finally:
        os.umask(old)
    assert target.stat().st_mode & 0o777 == 0o600
    assert json.loads(target.read_bytes()) == {"state": "PASS"}
    with pytest.raises(FileExistsError):
        candidate._write_receipt(target, {"state": "OTHER"})
    assert json.loads(target.read_bytes()) == {"state": "PASS"}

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

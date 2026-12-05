"""Dependency sealing and registry admission regressions."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_dependency_closure as dep  # noqa: E402


class ClosureTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "input"
        self.parent = self.root / "bundles"
        self.source.mkdir(mode=0o700)
        self.parent.mkdir(mode=0o700)
        self.uid = os.geteuid()
        self.files = {
            "usr/bin/python3.12": b"raw interpreter fixture",
            "usr/bin/python": dep.LAUNCHER,
            "usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2": b"loader fixture",
            "usr/lib/python3.12/site-packages/a.py": b"answer = 42\n",
        }
        for name, raw in self.files.items():
            path = self.source / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes(raw)
            path.chmod(0o600)
        for path in self.source.rglob("*"):
            if path.is_dir():
                path.chmod(0o700)
        self.manifest = dep.canonical({
            "schema": 1, "inputs": {"python.deb": "a" * 64},
            "files": {name: {"sha256": dep.digest(raw), "size": len(raw),
                            "mode": 0o444 if name.endswith(".py") else 0o555}
                      for name, raw in self.files.items()},
        })
        self.digest = dep.digest(self.manifest)

    def tearDown(self):
        for path in self.root.rglob("*"):
            if path.is_dir() and not path.is_symlink():
                path.chmod(0o700)
        self.temp.cleanup()

    def seal(self):
        return dep.prepare_bundle(
            self.source, self.parent, self.manifest, self.digest, owner_uid=self.uid,
        )

    def test_exact_seal_reuse_and_tamper(self):
        root = self.seal()
        self.assertEqual(root, self.seal())
        self.assertEqual(root, dep.verify_bundle(self.parent, self.digest, owner_uid=self.uid))
        path = root / "usr/bin/python3.12"
        path.chmod(0o755)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "FILE_MODE"):
            dep.verify_bundle(self.parent, self.digest, owner_uid=self.uid)
        path.write_bytes(b"changed")
        path.chmod(0o555)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "FILE_BYTES"):
            self.seal()

    def test_external_symlink_and_hardlink(self):
        path = self.source / "usr/bin/python3.12"
        path.unlink()
        path.symlink_to("/usr/bin/python3")
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "FILE_TYPE_OWNER"):
            self.seal()
        path.unlink()
        external = self.root / "external"
        external.write_bytes(self.files["usr/bin/python3.12"])
        external.chmod(0o600)
        os.link(external, path)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "FILE_TYPE_OWNER"):
            self.seal()
        self.assertEqual([], list(self.parent.iterdir()))

    def test_unknown_file_directory_and_group_write(self):
        path = self.source / "unknown"
        path.write_bytes(b"unknown")
        path.chmod(0o600)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "UNEXPECTED_FILE"):
            self.seal()
        path.unlink()
        path.mkdir(mode=0o700)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "TREE_INCOMPLETE"):
            self.seal()
        path.rmdir()
        self.parent.chmod(0o770)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "DIRECTORY"):
            self.seal()

    def test_reject_unreviewed_manifest(self):
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "MANIFEST_DIGEST"):
            dep.prepare_bundle(self.source, self.parent, self.manifest, "f" * 64,
                               owner_uid=self.uid)

    def test_registry_fences_unverified_dependencies(self):
        root = self.seal()
        index = json.dumps({"members": {"entry": {"release": {
            "dependency_closure_digest": self.digest,
        }}}}).encode()
        plan = SimpleNamespace(index=index)
        writer = Mock()
        adapter = dep.DependencyRegistryWriter(writer, self.parent, owner_uid=self.uid)
        adapter.prepare(plan)
        writer.prepare.assert_called_once_with(plan)
        adapter.begin_activation(plan)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "PROCESS_SCOPE"):
            adapter.activate(plan, verified_physical_index=index, loaded_pids={})
        writer.activate.assert_not_called()
        with patch.object(dep, "verify_loaded") as loaded:
            adapter.activate(plan, verified_physical_index=index, loaded_pids={"entry": (42,)})
        loaded.assert_called_once_with(root, 42)
        writer.activate.assert_called_once_with(plan, verified_physical_index=index)
        (root / "usr/bin/python").chmod(0o755)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "FILE_MODE"):
            adapter.prepare(plan)
        self.assertEqual(writer.prepare.call_count, 1)

    def test_running_system_interpreter_is_not_pinned(self):
        root = self.seal()
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "LOADER"):
            dep.verify_loaded(root, os.getpid())


if __name__ == "__main__":
    unittest.main()

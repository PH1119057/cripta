"""Dependency sealing and registry admission regressions."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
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

    def test_binding_proof_checks_real_seal_and_exact_process(self):
        import component_release_runtime as runtime

        destination = self.root / "dependencies"
        self.parent.rename(destination)
        self.parent = destination
        root = self.seal()
        adapter = dep.DependencyRegistryWriter(Mock(), self.parent, owner_uid=self.uid)
        with patch.object(runtime, "_COMPONENT_ROOT", self.root):
            proof = adapter.binding_proof(self.digest)
            self.assertEqual(proof.root, root)
            proof.verify_artifact()
            with patch.object(dep, "verify_loaded") as verify:
                proof.verify_process(42)
                verify.assert_called_once_with(root, 42)
            file = root / "usr/bin/python3.12"
            file.chmod(0o755)
            with self.assertRaisesRegex(dep.DependencyClosureBlocked, "FILE_MODE"):
                proof.verify_artifact()
            file.chmod(0o555)

    def test_binding_proof_rejects_noncanonical_parent(self):
        import component_release_runtime as runtime

        self.seal()
        adapter = dep.DependencyRegistryWriter(Mock(), self.parent, owner_uid=self.uid)
        with (patch.object(runtime, "_COMPONENT_ROOT", self.root),
              self.assertRaisesRegex(dep.DependencyClosureBlocked, "BINDING_PARENT")):
            adapter.binding_proof(self.digest)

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

    def test_shared_bundle_verified_once_per_call_and_each_process_checked(self):
        root = self.seal()
        index = json.dumps({"members": {c: {"release": {
            "dependency_closure_digest": self.digest,
        }} for c in ("entry", "recovery")}}).encode()
        adapter = dep.DependencyRegistryWriter(Mock(), self.parent, owner_uid=self.uid)
        with (patch.object(dep, "verify_bundle", wraps=dep.verify_bundle) as bundle,
              patch.object(dep, "verify_loaded") as loaded):
            adapter._loaded(index, {"entry": (42,), "recovery": (43,)})
            bundle.assert_called_once_with(self.parent, self.digest, owner_uid=self.uid)
            self.assertEqual(loaded.call_count, 2)
            loaded.assert_any_call(root, 42)
            loaded.assert_any_call(root, 43)
            (root / "usr/bin/python").chmod(0o755)
            with self.assertRaisesRegex(dep.DependencyClosureBlocked, "FILE_MODE"):
                adapter._loaded(index, {"entry": (42,), "recovery": (43,)})
            self.assertEqual(bundle.call_count, 2)

    def test_running_system_interpreter_is_not_pinned(self):
        root = self.seal()
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "LOADER"):
            dep.verify_loaded(root, os.getpid())


    def package_recipe(self):
        cache = self.root / "packages"
        cache.mkdir(mode=0o700)
        deb_root = self.root / "deb"
        (deb_root / "DEBIAN").mkdir(parents=True)
        (deb_root / "DEBIAN").chmod(0o755)
        (deb_root / "DEBIAN/control").write_text(
            "Package: cripta-fixture\nVersion: 1\nArchitecture: all\n"
            "Maintainer: Test <test@example.invalid>\nDescription: Test only\n"
        )
        (deb_root / "DEBIAN/control").chmod(0o644)
        recipe = {}
        for name, data in self.files.items():
            if name == dep._LAUNCHER:
                continue
            if name.endswith(".py"):
                recipe[name] = ["fixture.whl", "a.py"]
            else:
                recipe[name] = ["fixture.deb", name]
                path = deb_root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(deb_root),
                        str(cache / "fixture.deb")], check=True, capture_output=True)
        with zipfile.ZipFile(cache / "fixture.whl", "w") as archive:
            archive.writestr("a.py", self.files["usr/lib/python3.12/site-packages/a.py"])
        for path in cache.iterdir():
            path.chmod(0o600)
        manifest = json.loads(self.manifest)
        manifest["inputs"] = {p.name: dep.digest(p.read_bytes()) for p in cache.iterdir()}
        return cache, manifest, recipe

    def materialize(self, cache, manifest, recipe):
        raw = dep.canonical(manifest)
        mapping = dep.canonical(recipe)
        return dep.materialize_packages(
            cache, self.parent, raw, dep.digest(raw), mapping, dep.digest(mapping),
            owner_uid=self.uid,
        )

    def test_reviewed_deb_wheel_materialization_and_reuse(self):
        cache, manifest, recipe = self.package_recipe()
        root = self.materialize(cache, manifest, recipe)
        self.assertEqual(root, self.materialize(cache, manifest, recipe))
        for name, data in self.files.items():
            self.assertEqual(data, (root / name).read_bytes())
        self.assertEqual([root], list(self.parent.iterdir()))

    def test_package_tamper_and_missing_member_fail_before_publish(self):
        cache, manifest, recipe = self.package_recipe()
        wheel = cache / "fixture.whl"
        original = wheel.read_bytes()
        wheel.write_bytes(b"tampered")
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "PACKAGE_BYTES"):
            self.materialize(cache, manifest, recipe)
        wheel.write_bytes(original)
        recipe["usr/lib/python3.12/site-packages/a.py"][1] = "missing.py"
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "PACKAGE_MEMBER_MISSING"):
            self.materialize(cache, manifest, recipe)
        self.assertEqual([], list(self.parent.iterdir()))

    def test_duplicate_and_symlink_wheel_members_rejected(self):
        cache, manifest, recipe = self.package_recipe()
        path = cache / "fixture.whl"
        for duplicate in (False, True):
            with zipfile.ZipFile(path, "w") as archive:
                if duplicate:
                    archive.writestr("a.py", b"answer = 42\n")
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", UserWarning)
                        archive.writestr("a.py", b"answer = 42\n")
                else:
                    info = zipfile.ZipInfo("a.py")
                    info.create_system = 3
                    info.external_attr = (stat.S_IFLNK | 0o777) << 16
                    archive.writestr(info, b"answer = 42\n")
            manifest["inputs"][path.name] = dep.digest(path.read_bytes())
            with self.assertRaisesRegex(dep.DependencyClosureBlocked, "PACKAGE_MEMBER"):
                self.materialize(cache, manifest, recipe)
        self.assertEqual([], list(self.parent.iterdir()))

    def test_recipe_and_output_hash_are_independently_required(self):
        cache, manifest, recipe = self.package_recipe()
        raw = dep.canonical(manifest)
        mapping = dep.canonical(recipe)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "RECIPE_DIGEST"):
            dep.materialize_packages(cache, self.parent, raw, dep.digest(raw),
                                     mapping, "f" * 64, owner_uid=self.uid)
        name = "usr/lib/python3.12/site-packages/a.py"
        manifest["files"][name]["sha256"] = "f" * 64
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "PACKAGE_OUTPUT_BYTES"):
            self.materialize(cache, manifest, recipe)
        recipe.pop(name)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "RECIPE_FILE_SET"):
            self.materialize(cache, manifest, recipe)
        self.assertEqual([], list(self.parent.iterdir()))

    def test_reviewed_alias_and_writer_adapter(self):
        cache, manifest, recipe = self.package_recipe()
        alias = "usr/lib/x86_64-linux-gnu/loader-alias.so"
        loader = dep._LOADER
        recipe[alias] = recipe[loader]
        manifest["files"][alias] = manifest["files"][loader]
        raw, mapping = dep.canonical(manifest), dep.canonical(recipe)
        writer = Mock()
        adapter = dep.DependencyRegistryWriter(writer, self.parent, owner_uid=self.uid)
        root = adapter.prepare_reviewed_packages(
            cache, raw, dep.digest(raw), mapping, dep.digest(mapping),
        )
        self.assertEqual(self.files[loader], (root / alias).read_bytes())
        self.assertNotEqual((root / alias).stat().st_ino, (root / loader).stat().st_ino)
        writer.prepare.assert_not_called()

    def test_invalid_archive_and_missing_input(self):
        cache, manifest, recipe = self.package_recipe()
        wheel = cache / "fixture.whl"
        wheel.write_bytes(b"not a zip")
        manifest["inputs"][wheel.name] = dep.digest(wheel.read_bytes())
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "PACKAGE_DECODE"):
            self.materialize(cache, manifest, recipe)
        wheel.unlink()
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "PACKAGE_FILE"):
            self.materialize(cache, manifest, recipe)
        self.assertEqual([], list(self.parent.iterdir()))

    def test_package_input_link_rejected(self):
        cache, manifest, recipe = self.package_recipe()
        path = cache / "fixture.whl"
        elsewhere = self.root / "external.whl"
        path.rename(elsewhere)
        path.symlink_to(elsewhere)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "PACKAGE_FILE"):
            self.materialize(cache, manifest, recipe)
        self.assertEqual([], list(self.parent.iterdir()))


if __name__ == "__main__":
    unittest.main()


class RegistryActivationTests(unittest.TestCase):
    def setUp(self):
        self.old = b'{"generation_id":"g1"}'
        self.new = b'{"generation_id":"g2"}'
        self.pids = {"entry": (42,)}
        self.adapter = Mock(spec=dep.DependencyRegistryWriter)
        self.adapter._writer = Mock()
        self.adapter._writer.receipts.active.return_value = self.old
        self.adapter.activate.return_value = "ACTIVATED"
        self.adapter.reconcile.return_value = "ACTIVATED"
        self.plan = SimpleNamespace(index=self.new, generation_id="g2", previous_generation="g1")
        self.readback = Mock(return_value=(self.old, self.pids))
        self.tx = dep.RegistryActivation(self.adapter, self.plan, self.readback)

    def test_begin_and_commit(self):
        self.tx.begin()
        self.adapter._loaded.assert_called_once_with(self.old, self.pids)
        self.adapter.prepare.assert_called_once_with(self.plan)
        self.adapter.begin_activation.assert_called_once_with(self.plan)
        self.readback.return_value = self.new, self.pids
        self.tx.commit()
        self.adapter.activate.assert_called_once_with(
            self.plan, verified_physical_index=self.new, loaded_pids=self.pids,
        )
        self.adapter.reconcile.assert_not_called()

    def test_wrong_prior(self):
        self.readback.return_value = self.new, self.pids
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "TRANSITION_PRIOR"):
            self.tx.begin()
        self.adapter.prepare.assert_not_called()

    def test_recovery_proves_no_transition_started_without_journal(self):
        self.adapter._writer.receipts.transition_phase.return_value = None
        self.adapter._writer.receipts.pending.return_value = None
        self.adapter._writer.database.observe.return_value = SimpleNamespace(
            active=self.old, candidate=None, activation_evidence=(),
        )

        self.assertTrue(self.tx.prove_unstarted("a" * 64))
        self.adapter._writer.receipts.verify_index.assert_called_once_with(self.old)
        self.adapter._loaded.assert_called_once_with(self.old, self.pids)

    def test_recovery_rejects_physical_or_database_progress_without_journal(self):
        self.adapter._writer.receipts.transition_phase.return_value = None
        self.adapter._writer.receipts.pending.return_value = None
        self.adapter._writer.database.observe.return_value = SimpleNamespace(
            active=self.new, candidate=("ACTIVE", "g1", None), activation_evidence=({"x": 1},),
        )

        self.assertFalse(self.tx.prove_unstarted("a" * 64))
        self.adapter._loaded.assert_not_called()

    def test_recovery_rejects_any_existing_transition_phase(self):
        self.adapter._writer.receipts.transition_phase.side_effect = (
            lambda _request, phase: b"journal" if phase == "fenced" else None
        )

        self.assertFalse(self.tx.prove_unstarted("a" * 64))
        self.readback.assert_not_called()

    def test_lost_reply(self):
        self.tx.begin()
        self.readback.return_value = self.new, self.pids
        self.adapter.activate.side_effect = OSError("lost reply")
        self.tx.commit()
        self.adapter.activate.assert_called_once_with(
            self.plan, verified_physical_index=self.new, loaded_pids=self.pids,
        )
        self.adapter.reconcile.assert_called_once_with(
            verified_physical_index=self.new, loaded_pids=self.pids,
        )

    def test_unknown_reply(self):
        self.tx.begin()
        self.readback.return_value = self.new, self.pids
        self.adapter.activate.side_effect = OSError("lost reply")
        self.adapter.reconcile.side_effect = OSError("unavailable")
        with self.assertRaisesRegex(OSError, "unavailable"):
            self.tx.commit()
        self.assertEqual(self.adapter.activate.call_count, 1)

    def test_rollback(self):
        self.tx.begin()
        self.adapter.reconcile.return_value = "NOT_ACTIVATED"
        self.tx.rollback()
        self.adapter.reconcile.assert_called_once_with(
            verified_physical_index=self.old, loaded_pids=self.pids,
        )
        self.readback.return_value = self.new, self.pids
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "TRANSITION_ROLLBACK_PHYSICAL"):
            self.tx.rollback()
        self.assertEqual(self.adapter.reconcile.call_count, 1)

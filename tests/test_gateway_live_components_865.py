"""Independent component identity/cohort tests; never a synthetic runtime PASS."""
from __future__ import annotations

import sys
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta

from bybit_workbench import gateway_live_components as g
from bybit_workbench.component_identity_planner import IdentityBlocked


class CohortTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, tzinfo=UTC)
        self.live = {
            "MAIN_CONSUMER": {"component_commit": g.GLOBAL, "cohort": g.GLOBAL},
            "SUB_CONSUMER": {"component_commit": g.GLOBAL, "cohort": g.GLOBAL},
            "OBSERVER": {"component_commit": g.OBSERVER, "cohort": g.OBSERVER},
            "EXIT": {"component_commit": g.EXIT, "cohort": g.GLOBAL},
        }
        self.observer = {"source_commit": g.OBSERVER, "updated_at": self.now.isoformat()}
        self.exit = {"release_commit": g.GLOBAL, "observed_at": self.now.isoformat()}

    def check(self):
        g.check_cohorts(self.live, global_commit=g.GLOBAL, observer_status=self.observer,
                        exit_status=self.exit, now=self.now)

    def test_independent_components_and_global_cohort(self):
        self.check()

    def test_observer_global_identity_rejected(self):
        self.live["OBSERVER"]["component_commit"] = g.GLOBAL
        self.observer["source_commit"] = g.GLOBAL
        with self.assertRaises(IdentityBlocked):
            self.check()

    def test_exit_global_identity_rejected(self):
        self.live["EXIT"]["component_commit"] = g.GLOBAL
        with self.assertRaises(IdentityBlocked):
            self.check()

    def test_exit_component_commit_not_cohort(self):
        self.exit["release_commit"] = g.EXIT
        with self.assertRaises(IdentityBlocked):
            self.check()

    def test_consumer_wrong_cohort_rejected(self):
        for owner in ("MAIN_CONSUMER", "SUB_CONSUMER"):
            with self.subTest(owner=owner), self.assertRaises(IdentityBlocked):
                old = self.live[owner]["component_commit"]
                self.live[owner]["component_commit"] = g.OBSERVER
                try:
                    self.check()
                finally:
                    self.live[owner]["component_commit"] = old

    def test_stale_status_rejected(self):
        self.observer["updated_at"] = (self.now - timedelta(seconds=16)).isoformat()
        with self.assertRaises(IdentityBlocked):
            self.check()


class R06PolicyPairTests(unittest.TestCase):
    def setUp(self):
        self.files = {path: str(i + 1) * 64
                      for i, path in enumerate(sorted(g.R06_POLICY_PATHS))}
        self.args = {
            "contract": {"source_commit": g.R06_POLICY_COMMIT,
                         "consumer_cohort": g.GLOBAL, "owner": "ENTRY_R06",
                         "financial_authority": False, "files": dict(self.files)},
            "consumers": {},
            "entry_commit": g.R06_POLICY_COMMIT,
            "gateway_commit": "a" * 40,
            "entry_files": dict(self.files),
            "gateway_files": dict(self.files),
            "source_files": dict(self.files),
        }

        for pid, owner in enumerate(("MAIN_CONSUMER", "SUB_CONSUMER"), 10):
            proof = {"pid": pid, "start_ticks": pid * 100,
                     "component_commit": g.R06_POLICY_COMMIT, "cohort": g.GLOBAL,
                     "root": str(g.ENTRY_R06_ROOT),
                     "modules": {path: {"path": str(g.ENTRY_R06_ROOT / path), "sha256": sha}
                                 for path, sha in self.files.items()}}
            self.args["consumers"][owner] = {**proof, "loaded_policy": proof}

    def test_verified_pair_preserves_consumer_identity(self):
        before = deepcopy(self.args)
        result = g.verify_r06_policy_pair(**self.args)
        self.assertEqual(self.args, before)
        self.assertEqual(result["source_commit"], g.R06_POLICY_COMMIT)
        self.assertEqual(result["consumer_cohort"], g.GLOBAL)
        self.assertIs(result["financial_authority"], False)

    def test_marker_only_pair_is_not_a_loaded_policy(self):
        for owner in self.args["consumers"]:
            self.args["consumers"][owner] = {"component_commit": g.GLOBAL,
                                             "cohort": g.GLOBAL, "root": str(g.GLOBAL_ROOT)}
        with self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_CONSUMER_IDENTITY"):
            g.verify_r06_policy_pair(**self.args)

    def test_unattested_entry_commit(self):
        self.args["entry_commit"] = "b" * 40
        with self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_COMPONENT_IDENTITY"):
            g.verify_r06_policy_pair(**self.args)

    def test_missing_or_wrong_bytes_in_either_closure(self):
        for owner in ("entry_files", "gateway_files", "source_files"):
            for path in self.files:
                for wrong in (None, "f" * 64):
                    with self.subTest(owner=owner, path=path, wrong=wrong):
                        args = deepcopy(self.args)
                        if wrong is None:
                            del args[owner][path]
                        else:
                            args[owner][path] = wrong
                        with self.assertRaises(IdentityBlocked):
                            g.verify_r06_policy_pair(**args)

    def test_consumer_identity_cannot_be_relabelled(self):
        self.args["consumers"]["MAIN_CONSUMER"]["component_commit"] = g.GLOBAL
        with self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_CONSUMER_IDENTITY"):
            g.verify_r06_policy_pair(**self.args)

    def test_financial_authority_forbidden(self):
        self.args["contract"]["financial_authority"] = True
        with self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_CONTRACT_IDENTITY"):
            g.verify_r06_policy_pair(**self.args)


    def test_entry_manifest_requires_complete_git_closure(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from bybit_workbench.component_identity_planner import canonical, digest, git_blob

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payloads = {name: name.encode() for name in g.R06_POLICY_PATHS}
            payloads["src/bybit_workbench/__init__.py"] = b""
            payloads[g.ENTRY_R06_WORKER] = b"worker"
            payloads[g.ENTRY_R06_LEGACY_SCRIPT] = b"consumer"
            for name, payload in payloads.items():
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(payload)
            files = {name: digest(raw) for name, raw in payloads.items()}
            tree = "a" * 40
            contract = {"files": {name: files[name] for name in g.R06_POLICY_PATHS}}
            listing = b"".join(
                ("100644 blob " + git_blob(raw) + "\t" + name).encode() + b"\0"
                for name, raw in sorted(payloads.items())
            )
            row = {"schema": "CRIPTA_ENTRY_R06_POLICY_V1",
                   "source_commit": g.R06_POLICY_COMMIT, "source_tree": tree,
                   "consumer_cohort": g.GLOBAL, "owner": "ENTRY_R06",
                   "financial_authority": False, "source_files": files,
                   "tree_sha256": "b" * 64, "tree_entries": 3}

            def seal(record):
                return json.dumps({**record, "seal_sha256": digest(canonical(record))}).encode()

            (root / g.ENTRY_R06_MANIFEST).write_bytes(seal(row))

            def git_read(_source, *args):
                if args[0] == "rev-parse":
                    return tree.encode()
                self.assertEqual(args, ("ls-tree", "-r", "-z", g.R06_POLICY_COMMIT, "--",
                                        *g.ENTRY_R06_SOURCE_PATHS))
                return listing

            with (patch.object(g, "ENTRY_R06_ROOT", root),
                  patch.object(g, "directory"),
                  patch.object(g, "gid", return_value=0),
                  patch.object(g, "read_root_file", return_value=seal(row)),
                  patch.object(g, "tree_digest", return_value=("b" * 64, 3)),
                  patch("bybit_workbench.component_identity_planner.git_read", git_read)):
                observed, manifest = g.verify_entry_r06_manifest(
                    root=root, source=root, contract=contract)
                self.assertEqual(observed, files)
                self.assertEqual(manifest, digest(seal(row)))
                for name in g.R06_POLICY_PATHS:
                    file = root / name
                    original = file.read_bytes()
                    try:
                        file.write_bytes(b"changed")
                        with self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_SOURCE_BLOB"):
                            g.verify_entry_r06_manifest(root=root, source=root, contract=contract)
                    finally:
                        file.write_bytes(original)
                bad = dict(row)
                bad["source_files"] = {name: files[name] for name in g.R06_POLICY_PATHS}
                with (patch.object(g, "read_root_file", return_value=seal(bad)),
                      self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_SOURCE_CLOSURE")):
                    g.verify_entry_r06_manifest(root=root, source=root, contract=contract)


    @unittest.skipUnless(sys.platform == "linux", "Linux active component links")
    def test_pair_binding_rejects_other_gateway_and_stale_link(self):
        import json
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch

        from bybit_workbench.component_identity_planner import canonical, digest

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            active = root / "current"
            entry = root / "entry"
            entry.mkdir()
            active.symlink_to(entry, target_is_directory=True)
            marker = root / "entry.json"
            expected = {"schema": "CRIPTA_ENTRY_R06_PAIR_V1",
                        "gateway_root": str(root / "gateway-new"),
                        "entry_root": str(entry)}
            args = {"source": root, "gateway_root": root / "gateway-new",
                    "gateway_files": {}, "gateway_manifest_sha256": "a" * 64,
                    "contract": {}, "consumers": {}}

            def seal(record):
                return json.dumps({**record, "seal_sha256": digest(canonical(record))}).encode()

            with (patch.object(g, "ENTRY_R06_ACTIVE", active),
                  patch.object(g, "ENTRY_R06_ROOT", entry),
                  patch.object(g, "ENTRY_R06_DEPLOY", marker),
                  patch.object(g, "gid", return_value=0),
                  patch.object(g, "build_r06_pair_receipt", return_value=expected),
                  patch.object(g, "read_root_file", return_value=seal(expected)),
                  patch.object(Path, "lstat", return_value=SimpleNamespace(
                      st_mode=0o120777, st_uid=0))):
                result = g.verify_r06_pair_binding(**args)
                self.assertEqual(result["gateway_root"], str(root / "gateway-new"))
                stale = {**expected, "gateway_root": str(root / "gateway-old")}
                with (patch.object(g, "read_root_file", return_value=seal(stale)),
                      self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_PAIR_MISMATCH")):
                    g.verify_r06_pair_binding(**args)
                active.unlink()
                other = root / "other"
                other.mkdir()
                active.symlink_to(other, target_is_directory=True)
                with self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_ACTIVE_LINK"):
                    g.verify_r06_pair_binding(**args)


if __name__ == "__main__":
    unittest.main()

"""#865 common ownership and root/cripta evidence regressions."""
from __future__ import annotations

import copy
import unittest
from pathlib import Path
from unittest.mock import patch

from bybit_workbench import component_identity_planner as p


class PlannerTests(unittest.TestCase):
    def test_shared_nonruntime_class(self):
        for name in ("README.md", "docs/TRADING_CONTOUR_RU.md",
                     "operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt"):
            self.assertEqual(p.classify_path(name, source_blob="a" * 40).ownership,
                             "NON_RUNTIME_EXACT")
            self.assertEqual(p.classify_path(name, source_blob="a" * 40,
                                            runtime_dependency=True).ownership, "UNKNOWN")

    def test_unknown_and_sql_block(self):
        for name in ("operations/sql/new.sql", "src/bybit_workbench/trading.py",
                     "operations/infrastructure/new.py", "operations/dashboard/new.py",
                     "../escape.py", "tests/unknown.py"):
            self.assertEqual(p.classify_path(name, source_blob="a" * 40).ownership, "UNKNOWN")

    def test_exact_and_compatible_observations(self):
        name = "src/bybit_workbench/shared.py"
        o = p.PathObservation("a" * 40, "OBSERVER", "COMPONENT_OWNED",
                              "b" * 64, "b" * 64, "c" * 64)
        self.assertEqual(p.classify_path(name, source_blob="a" * 40,
                                        observation=o).ownership, "COMPONENT_OWNED")
        self.assertEqual(p.classify_path(name, source_blob="d" * 40,
                                        observation=o).ownership, "UNKNOWN")
        different = p.PathObservation("a" * 40, "OBSERVER", "COMPONENT_OWNED",
                                      "b" * 64, "d" * 64, "c" * 64)
        self.assertEqual(p.classify_path(name, source_blob="a" * 40,
                                        observation=different).ownership, "UNKNOWN")
        compatible = p.PathObservation("a" * 40, "OBSERVER", "COMPONENT_OWNED",
                                       "b" * 64, "d" * 64, "c" * 64, "f" * 64)
        self.assertEqual(p.classify_path(name, source_blob="a" * 40,
                                        observation=compatible).ownership, "COMPONENT_OWNED")

    def test_management_cannot_be_claimed_as_gateway(self):
        path = next(iter(p.MANAGEMENT_OBJECTS))
        claim = p.PathObservation("a" * 40, "GATEWAY", "COMPONENT_OWNED",
                                  "b" * 64, "b" * 64, "c" * 64)
        self.assertEqual(p.classify_path(path, source_blob="a" * 40, observation=claim).ownership,
                         "UNKNOWN")


class ManagementTests(unittest.TestCase):
    def setUp(self):
        self.commit, self.head, self.tree = "a" * 40, "b" * 40, "c" * 40
        self.material = {path: path.encode() for path in p.MANAGEMENT_OBJECTS}
        self.live = {path: raw for path, raw in self.material.items()
                     if not path.endswith(".service")}
        exe = p.MANAGEMENT_OBJECTS["operations/infrastructure/cripta-release-controller"][0]
        self.properties = {**p.FIXED_UNIT,
                           "ExecStart": "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 "
                                        + exe + " ; ignore_errors=no ; }",
                           "ReadWritePaths": " ".join(sorted(p.MANAGEMENT_RW)),
                           "Environment": " ".join(sorted(p.MANAGEMENT_ENV))}
        objects = {path: {"source_commit": self.commit,
                          "source_blob": p.git_blob(self.material[path]),
                          "installed_sha256": p.digest(self.material[path]),
                          "installed_path": target, "owner": "root", "group": "root",
                          "uid": 0, "gid": 0, "mode": mode}
                   for path, (target, mode) in p.MANAGEMENT_OBJECTS.items()}
        self.record = {"schema_version": 2, "management_controller_commit": self.commit,
                       "source_tree": self.tree, "reviewed_head": "d" * 40, "objects": objects,
                       "effective_systemd": p.normalize_management_unit(self.properties),
                       "sealing": {"result": "PASS",
                                   "directory": "/usr/local/libexec/cripta-release-controller",
                                   "directory_mode": "0755",
                                   "bytecode_cache": "ABSENT_AND_DISABLED",
                                   "controller_started": False}}
        self.reseal(self.record)

    def reseal(self, record):
        record.pop("seal_sha256", None)
        record["seal_sha256"] = p.digest(p.canonical(record))

    def git(self, source, *args):
        if args == ("rev-parse", self.commit + "^{tree}"):
            return self.tree.encode()
        if args == ("merge-base", "--is-ancestor", self.commit, self.head):
            return b""
        if args[0] == "show":
            return self.material[args[1].split(":", 1)[1]]
        raise AssertionError(args)

    def check(self, record=None, properties=None, live=None):
        with patch.object(p, "git_read", side_effect=self.git):
            return p.validate_management_record(self.record if record is None else record,
                    source=Path("/source"), head=self.head,
                    properties=self.properties if properties is None else properties,
                    live_files=self.live if live is None else live)

    def test_v2_after_squash_without_local_pr_head(self):
        self.assertEqual(set(self.check()), set(p.MANAGEMENT_OBJECTS))

    def test_forged_or_missing_marker(self):
        for bad in ({}, {"schema_version": 1}, {**self.record, "seal_sha256": "0" * 64}):
            with self.subTest(bad=bad), self.assertRaises(p.IdentityBlocked):
                self.check(record=bad)

    def test_resealed_changed_objects_rejected(self):
        for path in self.material:
            for key, value in (("mode", "0777"), ("owner", "cripta"), ("group", "cripta"),
                               ("installed_sha256", "0" * 64), ("source_blob", "0" * 40)):
                with self.subTest(path=path, key=key), self.assertRaises(p.IdentityBlocked):
                    record = copy.deepcopy(self.record)
                    record["objects"][path][key] = value
                    self.reseal(record)
                    self.check(record=record)

    def test_actual_live_byte_drift(self):
        for path in self.live:
            with self.subTest(path=path), self.assertRaises(p.IdentityBlocked):
                self.check(live={**self.live, path: b"other"})

    def test_effective_unit_drift(self):
        for key, value in (("NeedDaemonReload", "yes"), ("User", "cripta"),
                           ("Group", "cripta"), ("ProtectSystem", "no"),
                           ("NoNewPrivileges", "no"), ("ExecStart", "/bin/sh"),
                           ("ReadWritePaths", "/"), ("Environment", ""),
                           ("ActiveState", "active"), ("DropInPaths", "/tmp/x")):
            with self.subTest(key=key), self.assertRaises(p.IdentityBlocked):
                self.check(properties={**self.properties, key: value})


if __name__ == "__main__":
    unittest.main()

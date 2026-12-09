"""#865 B1 closure verifier tests; no real systemd/DB/filesystem deployment."""
from __future__ import annotations

import copy
import unittest
from pathlib import PureWindowsPath
from unittest.mock import patch

from operations.infrastructure import management_controller_closure_865 as rail


def props():
    exe = (rail.DIR / "cripta-release-controller").as_posix()
    return {"Id": rail.SERVICE, "User": "root", "Group": "root", "ProtectSystem": "strict",
            "NoNewPrivileges": "yes", "WorkingDirectory": "", "ActiveState": "inactive",
            "MainPID": "0", "NRestarts": "0", "FragmentPath": rail.UNIT.as_posix(),
            "DropInPaths": "", "NeedDaemonReload": "no", "Type": "oneshot",
            "ExecStart": "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 " + exe
                         + " ; ignore_errors=no ; }",
            "ReadWritePaths": " ".join(sorted(rail.RW)),
            "Environment": "PYTHONPATH= PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 "
                           "PATH=/usr/sbin:/usr/bin:/sbin:/bin"}


class ClosureTests(unittest.TestCase):
    def setUp(self):
        self.material = {p: p.encode() for p, _, _ in rail.FILES}
        self.proof = rail.record("a" * 40, "b" * 40, "c" * 40,
                                 self.material, self.material, props())

    def test_preflight_uses_canonical_split_arguments(self):
        args = rail.preflight_args()
        self.assertEqual(args[:3], ["/usr/local/sbin/cripta-permission-preflight",
                                    "--actor", "root"])
        self.assertEqual(args[3::2], ["--check"] * 4)
        self.assertEqual(args[4::2], ["create-child:" + str(path) for path in
                                       (rail.DIR.parent, rail.UNIT.parent,
                                        rail.STATE, rail.BACKUPS)])

    def test_systemd_contract_uses_literal_posix_paths(self):
        self.assertEqual(PureWindowsPath("/var/lib/cripta/release").as_posix(),
                         "/var/lib/cripta/release")
        self.assertIn("/var/lib/cripta/release", rail.RW)
        self.assertIn("/usr/local/libexec/cripta-release-controller", rail.RW)
        self.assertTrue(all(p.startswith("/") and "\\\\" not in p for p in rail.RW))

    def test_exact_closure(self):
        rail.check_record(self.proof, self.proof)
        self.assertEqual(self.proof["schema_version"], 2)
        self.assertEqual(len(self.proof["objects"]), 4)

    def test_every_changed_file_blocks(self):
        for p in self.material:
            with self.subTest(path=p), self.assertRaises(rail.Blocked):
                rail.record("a" * 40, "b" * 40, "c" * 40, self.material,
                            {**self.material, p: b"changed"}, props())

    def test_exact_migration_actor_attestation_keeps_other_protections(self):
        path = rail._unit_source()
        new = {**self.material, path: rail._MIGRATION_ACTOR_DELTA}
        row = {**props(), "AmbientCapabilities": "cap_setuid",
               "CapabilityBoundingSet": "cap_setuid cap_setgid",
               **{key: "yes" for key in (
                   "PrivateTmp", "PrivateDevices", "ProtectHome", "ProtectKernelTunables",
                   "ProtectKernelModules", "ProtectControlGroups", "RestrictSUIDSGID",
                   "LockPersonality",
               )}}
        proof = rail.record("a"*40, "b"*40, "c"*40, new, new, row)
        self.assertEqual(proof["effective_systemd"]["AmbientCapabilities"], ["cap_setuid"])
        for delta in ({"AmbientCapabilities": "cap_setuid cap_sys_admin"},
                      {"AmbientCapabilities": ""}, {"CapabilityBoundingSet": "cap_setgid"},
                      {"NoNewPrivileges": "no"}, {"PrivateDevices": "no"},
                      {"ProtectKernelModules": "no"}, {"RestrictSUIDSGID": "no"}):
            with self.subTest(delta=delta), self.assertRaises(rail.Blocked):
                rail.record("a"*40, "b"*40, "c"*40, new, new, {**row, **delta})
        with self.assertRaises(rail.Blocked):
            rail.record("a"*40, "b"*40, "c"*40, self.material, self.material, row)

    def test_missing_or_forged_marker(self):
        for actual in (None, {}, {**self.proof, "schema_version": 1},
                       {**self.proof, "seal_sha256": "0" * 64}):
            with self.subTest(actual=actual), self.assertRaises(rail.Blocked):
                rail.check_record(actual, self.proof)
        for path in self.material:
            for field, value in (("owner", "cripta"), ("mode", "0777"),
                                 ("source_blob", "0" * 40), ("installed_sha256", "0" * 64),
                                 ("group", "cripta"), ("source_commit", "d" * 40)):
                forged = copy.deepcopy(self.proof)
                forged["objects"][path][field] = value
                forged.pop("seal_sha256")
                forged["seal_sha256"] = rail.digest(rail.canonical(forged))
                with self.subTest(path=path, field=field), self.assertRaises(rail.Blocked):
                    rail.check_record(forged, self.proof)

    def test_effective_unit_drift(self):
        for field, value in (("User", "cripta"), ("Group", "cripta"),
                             ("ProtectSystem", "no"), ("NoNewPrivileges", "no"),
                             ("ExecStart", "/bin/sh"), ("ReadWritePaths", "/"),
                             ("Environment", ""), ("DropInPaths", "/tmp/unit"),
                             ("NeedDaemonReload", "yes"), ("ActiveState", "active"),
                             ("MainPID", "12"), ("WorkingDirectory", "/tmp")):
            with self.subTest(field=field), self.assertRaises(rail.Blocked):
                rail.normalize_unit({**props(), field: value})

    def test_failed_quiescent_oneshot_is_not_a_running_controller(self):
        failed = {**props(), "ActiveState": "failed", "Job": ""}
        proof = rail.record("a" * 40, "b" * 40, "c" * 40,
                            self.material, self.material, failed)
        self.assertEqual(proof["effective_systemd"]["ActiveState"], "failed")
        rail.check_installed_record(self.proof, proof)
        rail.check_installed_record(proof, self.proof)
        self.assertNotEqual(self.proof["seal_sha256"], proof["seal_sha256"])
        for update in ({"Job": "123"}, {"MainPID": "12"}, {"ActiveState": "activating"}):
            with self.subTest(update=update), self.assertRaises(rail.Blocked):
                rail.normalize_unit({**failed, **update})
        forged = copy.deepcopy(self.proof)
        forged["effective_systemd"]["ActiveState"] = "failed"
        with self.assertRaises(rail.Blocked):
            rail.check_installed_record(forged, proof)

    def test_quiescence_checks_actual_job_without_reset(self):
        row = {"ActiveState": "failed", "MainPID": "0", "NRestarts": "0",
               "DropInPaths": "", "NeedDaemonReload": "no", "Job": ""}
        with patch.object(rail, "show", return_value=row), patch.object(rail, "run") as run:
            rail.inactive()
            rail._inactive_reconcile()
            run.assert_not_called()
        with patch.object(rail, "show", return_value={**row, "Job": "123"}):
            with self.assertRaises(rail.Blocked):
                rail.inactive()
            with self.assertRaises(rail.Blocked):
                rail._inactive_reconcile()

    def test_actual_metadata_failure_propagates(self):
        with (patch.object(rail, "directory"),
              patch.object(rail.Path, "iterdir",
                           return_value=[rail.DIR / n for n in rail.NAMES]),
              patch.object(rail, "read_exact", side_effect=rail.Blocked("METADATA_DRIFT")),
              self.assertRaises(rail.Blocked)):
            rail.inspect("a" * 40, "b" * 40, "c" * 40, self.material)

    def test_unknown_cache_or_file_blocks(self):
        with (patch.object(rail, "directory"),
              patch.object(rail.Path, "iterdir", return_value=[
                  *(rail.DIR / n for n in rail.NAMES), rail.DIR / "__pycache__"]),
              self.assertRaises(rail.Blocked)):
            rail.inspect("a" * 40, "b" * 40, "c" * 40, self.material)


if __name__ == "__main__":
    unittest.main()

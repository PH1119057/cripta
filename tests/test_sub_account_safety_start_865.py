"""#865 start-only contract; no production calls in tests."""
from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from operations.infrastructure import sub_account_safety_start_865 as rail


def unit_row(spec, active=False):
    unit, template, worker, _, _, path = spec
    exe = str(rail.RUNTIME / ".venv/bin/python")
    argv = exe + " " + str(rail.RUNTIME / "operations/monitoring" / worker)
    return {"Id": unit, "UnitFileState": "static", "DropInPaths": "",
            "FragmentPath": "/etc/systemd/system/" + template, "NeedDaemonReload": "no",
            "User": "cripta", "Group": "cripta", "WorkingDirectory": str(rail.RUNTIME),
            "ReadWritePaths": str(path), "ProtectSystem": "strict", "NRestarts": "0",
            "ExecStart": "{ path=" + exe + " ; argv[]=" + argv + " ; ignore_errors=no ; }",
            "ActiveState": "active" if active else "inactive",
            "SubState": "running" if active else "dead", "MainPID": "123" if active else "0"}


def db():
    return {"reader": "cripta", "session": "cripta", "db": "cripta", "readonly": "on",
            "gate": 0, "permissions": 0, "arms": 0, "account_arms": 0, "pending": 0,
            "critical": 0, "main_ready": True, "counts": [1, 2, 3, 4, 5],
            "latches": [[rail.ACCOUNT, rail.CONNECTOR, "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN",
                         "time"], ["foreign", "c", "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN", "time"]]}


class StartOnlyTests(unittest.TestCase):
    def test_preflight_helper_can_resolve_runuser(self):
        # The canonical shell helper invokes runuser by name, not absolute path.
        self.assertEqual(rail.ENV['PATH'], '/usr/sbin:/usr/bin:/sbin:/bin')

    def test_unit_contract(self):
        for key, value in (("ActiveState", "failed"), ("UnitFileState", "enabled"),
                           ("User", "root"), ("DropInPaths", "injected"),
                           ("NeedDaemonReload", "yes"), ("NRestarts", "1"),
                           ("ExecStart", "/bin/sh"), ("ReadWritePaths", "/")):
            with self.subTest(key=key), self.assertRaises(rail.Blocked):
                rail.validate_unit({**unit_row(rail.UNITS[0]), key: value}, rail.UNITS[0])

    def test_db_safety(self):
        for key, value in (("gate", 1), ("permissions", 1), ("arms", 1),
                           ("account_arms", 1), ("pending", 1), ("critical", 1),
                           ("main_ready", False), ("readonly", "off")):
            with self.subTest(key=key), self.assertRaises(rail.Blocked):
                rail.validate_snapshot({**db(), key: value})

    def test_preservation(self):
        before = db()
        after = {**before, "latches": before["latches"][1:]}
        self.assertTrue(rail.preserved(before, after))
        self.assertFalse(rail.preserved(before, {**after, "latches": []}))
        self.assertFalse(rail.preserved(before, {**after, "counts": [1, 2, 3, 4, 6]}))

    def test_only_exact_starts_and_fresh_status(self):
        rows = {spec[0]: unit_row(spec) for spec in rail.UNITS}
        neighbors = {"cripta-release-controller.service": ("inactive", "0", "0")}
        calls = []

        def invoke(args, **kwargs):
            self.assertEqual(args[:2], ["/usr/bin/systemctl", "start"])
            self.assertIn(args[2], rows)
            calls.append(args[2])
            spec = next(x for x in rail.UNITS if x[0] == args[2])
            rows[args[2]] = unit_row(spec, active=True)
            return b""

        def read_status(path):
            at = datetime.now(UTC).isoformat()
            if "lifecycle_account" in str(path):
                return {"state": "VERIFIED_ACCOUNT_SCAN", "observed_at": at,
                        "positions_seen": 0, "exchange_positions_seen": 0,
                        "opened_faults": 0, "protection_states": {}}
            if "account_position" in str(path):
                return {"state": "SAMPLED_PARTIAL", "observed_at": at, "sampled": 0}
            return {"state": "RUNNING", "observed_at": at}

        with (patch.object(rail, "verify_files"),
              patch.object(rail, "snapshot", side_effect=[db(), db()]),
              patch.object(rail, "neighbors", return_value=neighbors),
              patch.object(rail, "show", side_effect=lambda unit: rows[unit]),
              patch.object(rail, "command", side_effect=invoke),
              patch.object(rail, "status", side_effect=read_status)):
            result = rail.start_pair()
        self.assertEqual(calls, [spec[0] for spec in rail.UNITS])
        self.assertEqual(result["state"], "SUB_OBSERVATION_SERVICES_READY")

    def test_bad_second_unit_blocks_before_any_start(self):
        first = unit_row(rail.UNITS[0])
        second = {**unit_row(rail.UNITS[1]), "ActiveState": "failed"}
        with (patch.object(rail, "verify_files"),
              patch.object(rail, "snapshot", return_value=db()),
              patch.object(rail, "neighbors", return_value={
                  "cripta-release-controller.service": ("inactive", "0", "0")}),
              patch.object(rail, "show", side_effect=[first, second]),
              patch.object(rail, "command") as command, self.assertRaises(rail.Blocked)):
            rail.start_pair()
        command.assert_not_called()


if __name__ == "__main__":
    unittest.main()

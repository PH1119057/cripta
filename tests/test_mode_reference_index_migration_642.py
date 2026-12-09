"""Source-only Mode migration admission checks. No real PostgreSQL or host writes."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from operations.infrastructure import mode_reference_index_migration_642 as rail


def state():
    return {
        "role": "postgres", "session": "postgres", "db": "cripta",
        "local": True, "recovery": False, "pgdata": str(rail.PGDATA),
        "port": 5432, "version": 160016, "superuser": True,
        "owner": "postgres", "kind": "r", "schema_ok": True,
        "gate": 0, "permissions": 0, "arms": 0, "account_arms": 0,
        "grants": [True, True, True, False],
        "rows": 1056491, "max_wal_bytes": rail.GIB,
        "archive_mode": "off", "replication_slots": 0,
        "long_xacts": 0, "index_builds": 0, "fn_oid": None, "idx_oid": None,
        "function_exact": False, "index_exact": False, "index_valid": False,
    }


class ModeMigrationTests(unittest.TestCase):
    def test_exact_modes_and_no_sql_argument(self):
        for mode in ("--check", "--apply", "--rollback"):
            self.assertEqual(rail.parse_mode([mode]), mode)
        for args in ([], ["--apply", "other.sql"], ["--check", "-c", "SELECT 1"]):
            with self.assertRaises(rail.Blocked):
                rail.parse_mode(args)

    def test_mutation_denied_until_signed_writer_binding(self):
        with patch.object(rail, "psql") as sql:
            for mode in ("--apply", "--rollback"):
                with self.assertRaisesRegex(rail.Blocked, "ADMISSION_NOT_BOUND"):
                    rail.execute(mode, b"UP", b"DOWN")
            sql.assert_not_called()

    def test_schema_and_state(self):
        self.assertEqual(rail.validate(state()), "ABSENT")
        for key, value in (("role", "cripta"), ("schema_ok", False), ("gate", 1),
                           ("superuser", False), ("account_arms", 1)):
            with self.assertRaises(rail.Blocked):
                rail.validate({**state(), key: value})
        partial = {**state(), "fn_oid": 1, "function_exact": True}
        with self.assertRaises(rail.Blocked):
            rail.validate(partial)
        self.assertEqual(rail.validate(partial, allow_interrupted=True), "INTERRUPTED")
        exact = {**partial, "idx_oid": 2, "index_exact": True, "index_valid": True}
        self.assertEqual(rail.validate(exact), "EXACT")
        for bad in ({"function_exact": False}, {"index_exact": False}):
            with self.assertRaises(rail.Blocked):
                rail.validate({**exact, **bad}, allow_interrupted=True)

    def test_budget_and_concurrent_blockers(self):
        self.assertEqual(rail.budget(state(), 4 * rail.GIB)["required"], 3499792128)
        with self.assertRaises(rail.Blocked):
            rail.budget(state(), 3 * rail.GIB)
        for key in ("replication_slots", "long_xacts", "index_builds"):
            with self.assertRaises(rail.Blocked):
                rail.budget({**state(), key: 1}, 10 * rail.GIB)

    def test_check_only_rechecks_after_backup(self):
        with (patch.object(rail, "consumer"),
              patch.object(rail, "probe", side_effect=[state(), state()]),
              patch.object(rail, "free_bytes", return_value=4 * rail.GIB),
              patch.object(rail, "backup", return_value={"stamp": "test"}),
              patch.object(rail, "affected_restore", return_value={"rows": 1037685}),
              patch.object(rail, "psql") as sql):
            result = rail.execute("--check", b"UP", b"DOWN")
            self.assertEqual(result["state"], "CHECK_ONLY")
            self.assertFalse(result["mutation_admitted"])
            self.assertFalse(result["runtime_behavior_verified"])
            sql.assert_not_called()


if __name__ == "__main__":
    unittest.main()

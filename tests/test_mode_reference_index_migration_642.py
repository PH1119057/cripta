"""Source-only Mode migration admission checks. No real PostgreSQL or host writes."""
from __future__ import annotations

import subprocess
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
        "queued": 0, "running": 0,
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

    def test_signed_failure_prevents_mutation(self):
        with (patch.object(rail, "consumer"),
              patch.object(rail, "quiet_consumer"),
              patch.object(rail, "probe", return_value=state()),
              patch.object(rail, "free_bytes", return_value=4 * rail.GIB),
              patch.object(rail, "backup", return_value={}),
              patch.object(rail, "affected_restore", return_value={}),
              patch.object(rail, "writers", return_value={}),
              patch.object(rail, "signed_admission", side_effect=rail.Blocked("signed")),
              patch.object(rail, "mutation_sql") as sql,
              self.assertRaises(rail.Blocked)):
            rail.execute("--apply", b"UP", b"DOWN")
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
              patch.object(rail, "writers", return_value={}),
              patch.object(rail, "signed_admission") as signed,
              patch.object(rail, "mutation_sql") as sql):
            signed.return_value = (signed, {"observed_at": "test"}, {"identities": {}})
            result = rail.execute("--check", b"UP", b"DOWN")
            self.assertEqual(result["state"], "CHECK_ONLY")
            self.assertFalse(result["mutation_admitted"])
            self.assertFalse(result["runtime_behavior_verified"])
            sql.assert_not_called()

    def test_apply_and_rollback_use_exact_bytes_once(self):
        partial = {**state(), "fn_oid": 1, "function_exact": True}
        exact = {**partial, "idx_oid": 2, "index_exact": True, "index_valid": True}
        for mode, initial, final, expected, timeout in (
            ("--apply", state(), exact, b"UP", 1200),
            ("--rollback", exact, state(), b"DOWN", 380),
            ("--rollback", partial, state(), b"DOWN", 380),
        ):
            with (patch.object(rail, "consumer"),
                  patch.object(rail, "quiet_consumer"),
                  patch.object(rail, "probe", side_effect=[initial, initial, final]),
                  patch.object(rail, "free_bytes", return_value=4 * rail.GIB),
                  patch.object(rail, "backup", return_value={}),
                  patch.object(rail, "affected_restore", return_value={}),
                  patch.object(rail, "writers", return_value={}),
                  patch.object(rail, "wait_writers", return_value={}),
                  patch.object(rail, "signed_admission") as signed,
                  patch.object(rail, "continuity"),
                  patch.object(rail, "mutation_sql") as sql):
                signed.return_value = (signed, {"observed_at": "test"}, {"identities": {}})
                report = rail.execute(mode, b"UP", b"DOWN")
                sql.assert_called_once_with(expected, timeout=timeout)
                self.assertTrue(report["writer_progress_verified"])
                self.assertFalse(report["runtime_behavior_verified"])

    def test_postproof_failure_does_not_retry_or_rollback(self):
        partial = {**state(), "fn_oid": 1, "function_exact": True}
        exact = {**partial, "idx_oid": 2, "index_exact": True, "index_valid": True}
        with (patch.object(rail, "consumer"),
              patch.object(rail, "quiet_consumer"),
              patch.object(rail, "probe", side_effect=[state(), state(), exact]),
              patch.object(rail, "free_bytes", return_value=4 * rail.GIB),
              patch.object(rail, "backup", return_value={}),
              patch.object(rail, "affected_restore", return_value={}),
              patch.object(rail, "writers", return_value={}),
              patch.object(rail, "signed_admission") as signed,
              patch.object(rail, "wait_writers", side_effect=rail.Blocked("writer")),
              patch.object(rail, "mutation_sql") as sql,
              self.assertRaisesRegex(rail.Blocked, "COMPLETED_POSTPROOF_FAILED")):
            signed.return_value = (signed, {"observed_at": "test"}, {"identities": {}})
            rail.execute("--apply", b"UP", b"DOWN")
            sql.assert_called_once_with(b"UP", timeout=1200)

    def test_continuity_requires_advancing_generation_and_unchanged_units(self):
        before = {"identities": {"MAIN": "a", "SUB": "b"}, "units": {"writer": 1},
                  "generations": {
                      "MAIN": {"id": "old", "completed_at": "2026-12-09T10:00:00+00:00"}}}
        after = {**before, "generations": {
            "MAIN": {"id": "new", "completed_at": "2026-12-09T10:00:01+00:00"}}}
        rail.continuity(before, after, advanced=True)
        with self.assertRaises(rail.Blocked):
            rail.continuity(before, before, advanced=True)
        with self.assertRaises(rail.Blocked):
            rail.continuity(before, {**after, "units": {"writer": 2}}, advanced=False)

    def test_apply_never_retries_existing_or_partial_objects(self):
        partial = {**state(), "fn_oid": 1, "function_exact": True}
        exact = {**partial, "idx_oid": 2, "index_exact": True, "index_valid": True}
        for present in (partial, exact):
            with (patch.object(rail, "consumer"),
                  patch.object(rail, "probe", return_value=present),
                  patch.object(rail, "mutation_sql") as sql,
                  self.assertRaises(rail.Blocked)):
                rail.execute("--apply", b"UP", b"DOWN")
                sql.assert_not_called()

    def test_disk_stop_marks_outcome_unknown_and_stops_only_own_group(self):
        with (patch.object(rail, "actor_admission"),
              patch.object(rail.subprocess, "Popen") as spawn,
              patch.object(rail, "free_bytes", return_value=rail.GIB - 1),
              patch.object(rail.os, "killpg") as kill,
              self.assertRaisesRegex(rail.Blocked, "OUTCOME_UNKNOWN_RECONCILE_NO_RETRY")):
            proc = spawn.return_value
            proc.communicate.side_effect = subprocess.TimeoutExpired(rail.PSQL, 1)
            proc.poll.return_value = None
            proc.pid = 12345
            rail.mutation_sql(b"UP", timeout=1200)
            kill.assert_called_once_with(12345, rail.signal.SIGTERM)
            spawn.assert_called_once()

    def test_actor_admission_checks_actual_capabilities_and_fixed_uid(self):
        status = "CapEff: 000000c0\nCapPrm: 000000c0\nCapBnd: 000000c0\n"
        with (patch.object(rail.os, "geteuid", return_value=0),
              patch.object(rail.Path, "read_text", return_value=status) as read,
              patch.object(rail.subprocess, "run") as run):
            run.return_value = subprocess.CompletedProcess([], 0, b"106\n", b"")
            rail.actor_admission()
            run.assert_called_once()
            read.return_value = status.replace("CapEff: 000000c0", "CapEff: 00000040")
            with self.assertRaisesRegex(rail.Blocked, "MODE_MIGRATION_ACTOR_CAPABILITY"):
                rail.actor_admission()
            run.assert_called_once()
            read.return_value = status
            run.return_value = subprocess.CompletedProcess([], 0, b"107\n", b"")
            with self.assertRaisesRegex(rail.Blocked, "MODE_MIGRATION_ACTOR_UID"):
                rail.actor_admission()

    def test_reader_source_compiles_and_is_read_only(self):
        compile(rail.READER_CODE, "<reader>", "exec")
        self.assertIn("REPEATABLE READ READ ONLY", rail.READER_CODE)
        self.assertIn("db.financial(c)", rail.READER_CODE)
        self.assertIn("db.identity_digests(routes)", rail.READER_CODE)
        self.assertIn("user=cripta", rail.READER_CODE)


if __name__ == "__main__":
    unittest.main()

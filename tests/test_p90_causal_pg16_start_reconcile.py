"""Shared disposable PG16 start: prove late readiness, never launch twice."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import psycopg

from operations.infrastructure import p90_causal_pg16_testenv as pg


class TestPG16StartReconcile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "cluster"
        for path in (self.data, self.root / "socket", self.root / "logs"):
            path.mkdir(mode=0o700)
            path.chmod(0o700)
        (self.data / "PG_VERSION").write_text("16\n")
        scope = patch.object(pg, "_ROOT", self.root)
        scope.start()
        self.addCleanup(scope.stop)

    def test_late_ready_after_pgctl_failure(self):
        with (
            patch.object(pg, "_pgctl_status", side_effect=[3, 0]),
            patch.object(pg, "_run", side_effect=pg.C2Blocked("PG16_CHILD_FAILED:pg_ctl:rc=1"))
            as run,
            patch.object(pg, "_admin", return_value=MagicMock()) as admin,
            patch.object(pg, "_prove_isolated_cluster") as prove,
        ):
            self.assertEqual(self.data, pg._start_cluster())
        run.assert_called_once()
        admin.assert_called_once_with("postgres")
        prove.assert_called_once()

    def test_normal_start_also_proves_exact_cluster(self):
        with (
            patch.object(pg, "_pgctl_status", side_effect=[3, 0]),
            patch.object(pg, "_run") as run,
            patch.object(pg, "_admin", return_value=MagicMock()),
            patch.object(pg, "_prove_isolated_cluster") as prove,
        ):
            self.assertEqual(self.data, pg._start_cluster())
        run.assert_called_once()
        self.assertIn("60", run.call_args.args[0])
        self.assertEqual(75, run.call_args.kwargs["timeout"])
        prove.assert_called_once()

    def test_failed_start_really_stopped_not_pass(self):
        with (
            patch.object(pg, "_pgctl_status", side_effect=[3, 3]),
            patch.object(pg, "_run", side_effect=pg.C2Blocked("PG16_CHILD_FAILED:pg_ctl:rc=1"))
            as run,
            patch.object(pg, "_admin") as admin,
            self.assertRaisesRegex(pg.C2Blocked, "PG16_CHILD_FAILED"),
        ):
            pg._start_cluster()
        run.assert_called_once()
        admin.assert_not_called()

    def test_wrong_identity_never_accepted_or_stopped(self):
        with (
            patch.object(pg, "_pgctl_status", side_effect=[3, 0]),
            patch.object(pg, "_run") as run,
            patch.object(pg, "_admin", return_value=MagicMock()),
            patch.object(pg, "_prove_isolated_cluster",
                         side_effect=pg.C2Blocked("C2_PHYSICAL_CLUSTER_IDENTITY_MISMATCH")),
            self.assertRaisesRegex(pg.C2Blocked, "PHYSICAL_CLUSTER_IDENTITY_MISMATCH"),
        ):
            pg._start_cluster()
        run.assert_called_once()

    def test_stale_state_blocks_before_start(self):
        (self.data / "postmaster.pid").write_text("999999\n")
        with (
            patch.object(pg, "_pgctl_status", return_value=3),
            patch.object(pg, "_run") as run,
            self.assertRaisesRegex(pg.C2Blocked, "C2_TEST_CLUSTER_STALE_STATE"),
        ):
            pg._start_cluster()
        run.assert_not_called()

    def test_readiness_wait_is_bounded_without_duplicate_start(self):
        with (
            patch.object(pg, "_pgctl_status", side_effect=[3, 0]),
            patch.object(pg, "_run") as run,
            patch.object(pg, "_admin", side_effect=psycopg.OperationalError("not ready")),
            patch.object(pg.time, "monotonic", side_effect=[0, 16]),
            self.assertRaisesRegex(pg.C2Blocked, "C2_TEST_CLUSTER_START_OUTCOME_UNKNOWN"),
        ):
            pg._start_cluster()
        run.assert_called_once()

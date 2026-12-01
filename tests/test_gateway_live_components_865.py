"""Independent component identity/cohort tests; never a synthetic runtime PASS."""
from __future__ import annotations

import unittest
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


if __name__ == "__main__":
    unittest.main()

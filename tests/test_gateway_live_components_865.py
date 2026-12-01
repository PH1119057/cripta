"""Independent component identity/cohort tests; never a synthetic runtime PASS."""
from __future__ import annotations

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
            "consumers": {owner: {"component_commit": g.GLOBAL,
                                  "cohort": g.GLOBAL, "root": str(g.GLOBAL_ROOT)}
                          for owner in ("MAIN_CONSUMER", "SUB_CONSUMER")},
            "entry_commit": g.R06_POLICY_COMMIT,
            "gateway_commit": "a" * 40,
            "entry_files": dict(self.files),
            "gateway_files": dict(self.files),
            "source_files": dict(self.files),
        }

    def test_verified_pair_preserves_consumer_identity(self):
        before = deepcopy(self.args)
        result = g.verify_r06_policy_pair(**self.args)
        self.assertEqual(self.args, before)
        self.assertEqual(result["source_commit"], g.R06_POLICY_COMMIT)
        self.assertEqual(result["consumer_cohort"], g.GLOBAL)
        self.assertIs(result["financial_authority"], False)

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
        self.args["consumers"]["MAIN_CONSUMER"]["component_commit"] = g.R06_POLICY_COMMIT
        with self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_CONSUMER_IDENTITY"):
            g.verify_r06_policy_pair(**self.args)

    def test_financial_authority_forbidden(self):
        self.args["contract"]["financial_authority"] = True
        with self.assertRaisesRegex(IdentityBlocked, "R06_POLICY_CONTRACT_IDENTITY"):
            g.verify_r06_policy_pair(**self.args)


if __name__ == "__main__":
    unittest.main()

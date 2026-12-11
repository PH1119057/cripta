"""#849 Exit-only pinned systemd unit proposal: pure, not an installer."""
from __future__ import annotations

import hashlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))

from component_release_exit_unit_spec import (  # noqa: E402
    build_exit_dependency_binding,
    build_exit_successor_unit,
    build_exit_unit_candidate,
    check_protected_exit_parent_plan,
)

SOURCE_UNIT = ROOT / "operations/systemd/cripta-universal-exit-consumer.service"
SOURCE_COMMIT = "69c64c0dae722d9e655f7cb4ce103ba434e20054"
LOCK_SHA = "a" * 64
SOURCE_COMPAT_COMMIT = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"


class ExitPinnedUnitContractTests(unittest.TestCase):
    def template(self) -> str:
        return SOURCE_UNIT.read_text(encoding="utf-8")

    def candidate(self) -> dict[str, object]:
        return build_exit_unit_candidate(
            source_unit=self.template(),
            component_commit=SOURCE_COMMIT,
            component_lock_sha256=LOCK_SHA,
            source_compatibility_commit=SOURCE_COMPAT_COMMIT,
        )

    def test_exit_unit_has_only_component_pinned_executable_identity(self) -> None:
        candidate = self.candidate()
        unit = candidate["unit_text"]
        root = (
            "/srv/cripta/components/exit/releases/"
            + SOURCE_COMMIT
        )
        self.assertEqual(candidate["component_id"], "EXIT")
        self.assertEqual(candidate["source_commit"], SOURCE_COMMIT)
        self.assertEqual(candidate["component_release_root"], root)
        self.assertEqual(candidate["component_lock_sha256"], LOCK_SHA)
        self.assertIn("WorkingDirectory=" + root, unit)
        self.assertIn(
            "ExecStart=" + root + "/.venv/bin/python "
            + root + "/operations/connectivity/universal_exit_consumer.py", unit,
        )
        self.assertIn(
            "Environment=PYTHONPATH=" + root + "/src:"
            + root + "/operations/connectivity", unit,
        )
        self.assertIn("Environment=CRIPTA_RELEASE_COMMIT=" + SOURCE_COMPAT_COMMIT, unit)
        self.assertIn("Environment=CRIPTA_EXIT_COMPONENT_COMMIT=" + SOURCE_COMMIT, unit)
        self.assertEqual(candidate["source_compatibility_commit"], SOURCE_COMPAT_COMMIT)
        self.assertNotIn("Environment=CRIPTA_RELEASE_COMMIT=" + SOURCE_COMMIT, unit)
        self.assertIn("Environment=CRIPTA_RUNTIME_ROOT=" + root, unit)
        self.assertNotIn("/srv/cripta/runtime/current", unit)
        self.assertNotIn("EnvironmentFile=-/etc/cripta/release.env", unit)

    def test_sandbox_is_preserved_but_unit_cannot_be_installed(self) -> None:
        candidate = self.candidate()
        unit = candidate["unit_text"]
        for must in (
            "User=cripta", "Group=cripta",
            "NoNewPrivileges=true", "PrivateTmp=true",
            "ProtectHome=true", "ProtectSystem=strict",
            "StateDirectory=cripta-p90-r06-exit",
            "EnvironmentFile=-/etc/cripta/universal_exit_consumer.env",
        ):
            self.assertIn(must, unit)
        self.assertEqual(candidate["status"], "STAGED_ONLY_NOT_DEPLOYABLE")
        self.assertFalse(candidate["install_authorized"])
        self.assertFalse(candidate["unit_installed"])
        self.assertFalse(candidate["compatibility_attested"])
        self.assertFalse(candidate["external_environment_attested"])
        self.assertEqual(
            candidate["unit_sha256"],
            hashlib.sha256(unit.encode("utf-8")).hexdigest(),
        )

    def test_generated_unit_is_deterministic_and_source_unchanged(self) -> None:
        original = SOURCE_UNIT.read_bytes()
        self.assertEqual(self.candidate(), self.candidate())
        self.assertEqual(SOURCE_UNIT.read_bytes(), original)

    def test_unexpected_unit_template_and_effectful_extensions_block(self) -> None:
        template = self.template()
        for changed in (
            template.replace("User=cripta", "User=root", 1),
            template.replace("ProtectSystem=strict", "ProtectSystem=false", 1),
            template.replace(
                "ExecStart=/srv/cripta/runtime/current/.venv/bin/python",
                "ExecStart=/usr/bin/python3", 1,
            ),
            template.replace(
                "EnvironmentFile=-/etc/cripta/release.env",
                "EnvironmentFile=-/etc/cripta/other.env", 1,
            ),
            template.replace(
                "EnvironmentFile=-/etc/cripta/universal_exit_consumer.env",
                "EnvironmentFile=-/etc/cripta/unknown.env", 1,
            ),
            template + "ExecStartPre=/usr/bin/touch /tmp/unapproved\n",
            template.replace("StateDirectory=cripta-p90-r06-exit", "", 1),
        ):
            with self.subTest(changed=changed[:50]), self.assertRaises(ValueError):
                build_exit_unit_candidate(
                    source_unit=changed,
                    component_commit=SOURCE_COMMIT,
                    component_lock_sha256=LOCK_SHA,
                    source_compatibility_commit=SOURCE_COMPAT_COMMIT,
                )

    def test_unknown_sha_or_hash_never_prepares_a_unit(self) -> None:
        for sha, digest in (
            ("../x", LOCK_SHA),
            ("g" * 40, LOCK_SHA),
            (SOURCE_COMMIT, "bad-lock"),
            (SOURCE_COMMIT, "f" * 63),
        ):
            with self.subTest(sha=sha, digest=digest), self.assertRaises(ValueError):
                build_exit_unit_candidate(
                    source_unit=self.template(),
                    component_commit=sha,
                    component_lock_sha256=digest,
                    source_compatibility_commit=SOURCE_COMPAT_COMMIT,
                )



    def test_unregistered_or_malformed_source_compatibility_identity_denied(
        self,
    ) -> None:
        for source in ("", "g" * 40, "../config", "b" * 39):
            with self.subTest(source=source), self.assertRaises(ValueError):
                build_exit_unit_candidate(
                    source_unit=self.template(),
                    component_commit=SOURCE_COMMIT,
                    component_lock_sha256=LOCK_SHA,
                    source_compatibility_commit=source,
                )

    def test_source_compatibility_identity_not_inferred_from_new_component(
        self,
    ) -> None:
        # This test reproduces the production defect: new component SHA is
        # not registered for the P90 source epoch, whereas the legacy
        # streaming-consumer release SHA is approved.
        result = self.candidate()
        self.assertNotEqual(result["source_commit"],
                            result["source_compatibility_commit"])
        self.assertIn("Environment=CRIPTA_RELEASE_COMMIT=" +
                      SOURCE_COMPAT_COMMIT, result["unit_text"])
        self.assertIn("Environment=CRIPTA_EXIT_COMPONENT_COMMIT=" +
                      SOURCE_COMMIT, result["unit_text"])

    def test_root_parent_is_not_controlled_by_runtime_actor(self) -> None:
        # Synthetic metadata only; passing is NOT host ownership proof.
        expected = (
            "/srv", "/srv/cripta", "/srv/cripta/components",
            "/srv/cripta/components/exit",
            "/srv/cripta/components/exit/releases",
        )
        snapshots = {
            path: {
                "exists": index < 2,
                "owner_uid": 0 if index < 2 else None,
                "mode": 0o755 if index < 2 else None,
                "is_symlink": False,
                "runtime_actor_can_write": False,
                "runtime_actor_can_traverse": index < 2,
            }
            for index, path in enumerate(expected)
        }
        result = check_protected_exit_parent_plan(snapshots)
        self.assertEqual(result["state"], "ROOT_CHAIN_AWAITING_ROOT_OWNER_CREATION")
        self.assertFalse(result["install_authorized"])
        self.assertFalse(result["actual_host_preflight_attested"])
        self.assertEqual(result["root_parent"], expected[-1])
        for path in expected[2:]:
            snapshots[path] = {
                "exists": True,
                "owner_uid": 0,
                "mode": 0o755,
                "is_symlink": False,
                "runtime_actor_can_write": False,
                "runtime_actor_can_traverse": True,
            }
        good = check_protected_exit_parent_plan(snapshots)
        self.assertEqual(good["state"], "ROOT_CHAIN_CONSISTENCY_ONLY")
        self.assertFalse(good["install_authorized"])

    def test_mutable_or_traversal_denied_parent_is_rejected(self) -> None:
        paths = (
            "/srv", "/srv/cripta", "/srv/cripta/components",
            "/srv/cripta/components/exit",
            "/srv/cripta/components/exit/releases",
        )
        base = {
            path: {
                "exists": True, "owner_uid": 0, "mode": 0o755,
                "is_symlink": False, "runtime_actor_can_write": False,
                "runtime_actor_can_traverse": True,
            } for path in paths
        }
        for key, value in (
            ("owner_uid", 107), ("mode", 0o775),
            ("runtime_actor_can_write", True),
            ("runtime_actor_can_traverse", False),
            ("is_symlink", True),
        ):
            for path in paths:
                case = {key2: dict(value2) for key2, value2 in base.items()}
                case[path][key] = value
                with self.subTest(path=path, key=key), self.assertRaises(ValueError):
                    check_protected_exit_parent_plan(case)
        case = {key: dict(value) for key, value in base.items()}
        case["/srv/cripta"]["exists"] = False
        with self.assertRaises(ValueError):
            check_protected_exit_parent_plan(case)
        case = {key: dict(value) for key, value in base.items()}
        case["/srv/cripta/components"]["exists"] = False
        with self.assertRaises(ValueError):
            check_protected_exit_parent_plan(case)
        case = {key: dict(value) for key, value in base.items()}
        case["/srv/cripta/runtime/components"] = dict(base["/srv"])
        with self.assertRaises(ValueError):
            check_protected_exit_parent_plan(case)




class ExitSealedDependencyContractTests(unittest.TestCase):
    def prior(self):
        return build_exit_unit_candidate(
            source_unit=SOURCE_UNIT.read_text(encoding="utf-8"),
            component_commit=SOURCE_COMMIT, component_lock_sha256=LOCK_SHA,
            source_compatibility_commit=SOURCE_COMPAT_COMMIT,
        )["unit_text"].encode("ascii")

    def binding(self, prior, **patch):
        values = dict(
            prior=prior, prior_unit_sha256=hashlib.sha256(prior).hexdigest(),
            component_commit=SOURCE_COMMIT, source_compatibility_commit=SOURCE_COMPAT_COMMIT,
            dependency_digest="d" * 64,
        )
        return build_exit_dependency_binding(**{**values, **patch})

    def test_exact_delta_preserves_separate_source_and_component_identities(self):
        old = self.prior()
        root = "/srv/cripta/components/exit/releases/" + SOURCE_COMMIT
        bundle = "/srv/cripta/components/dependencies/" + "d" * 64
        path = ("Environment=PYTHONPATH=" + root + "/src:"
                + root + "/operations/connectivity").encode()
        entry = root + "/operations/connectivity/universal_exit_consumer.py"
        prior_exec = ("ExecStart=" + root + "/.venv/bin/python " + entry).encode()
        expected = old.replace(path + b"\n", path + (
            ":" + bundle + "/usr/lib/python3.12/site-packages\n").encode()).replace(
            prior_exec + b"\n",
            ("ExecStart=" + bundle + "/usr/bin/python -B -S -P " + entry + "\n").encode(),
        )
        self.assertEqual(self.binding(old), expected)
        self.assertIn(("Environment=CRIPTA_RELEASE_COMMIT=" + SOURCE_COMPAT_COMMIT).encode(),
                      expected)
        self.assertIn(("Environment=CRIPTA_EXIT_COMPONENT_COMMIT=" + SOURCE_COMMIT).encode(),
                      expected)

    def test_rejects_wrong_digest_or_ambiguous_prior_even_with_matching_hash(self):
        old = self.prior()
        for patch in (
            {"prior_unit_sha256": "f" * 64},
            {"component_commit": "b" * 40},
            {"source_compatibility_commit": "b" * 40},
            {"dependency_digest": "../unsafe"},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.binding(old, **patch)
        for changed in (
            old + b"ExecStart=/bin/false\n",
            old + b"Environment=CRIPTA_RELEASE_COMMIT=" + b"f" * 40 + b"\n",
            old.replace(b"Environment=PYTHONPATH=", b"Environment=UNKNOWN_PATH="),
            old.replace(b"WorkingDirectory=", b"ReadWritePaths="),
        ):
            with self.subTest(changed=changed[-120:]), self.assertRaises(ValueError):
                self.binding(changed)

    def test_candidate_cannot_be_used_as_prior(self):
        candidate = self.binding(self.prior())
        with self.assertRaisesRegex(ValueError, "EXIT_DEPENDENCY_PRIOR_UNIT"):
            self.binding(candidate)


    def successor(self, prior, **patch):
        values = dict(
            source_unit=SOURCE_UNIT.read_text(encoding="utf-8"),
            prior=prior, prior_unit_sha256=hashlib.sha256(prior).hexdigest(),
            baseline_commit=SOURCE_COMMIT, component_commit="b" * 40,
            component_lock_sha256=LOCK_SHA,
            source_compatibility_commit=SOURCE_COMPAT_COMMIT,
            dependency_digest="d" * 64,
        )
        return build_exit_successor_unit(**{**values, **patch})

    def test_sealed_source_successor_preserves_cohort_bundle_and_sandbox(self):
        prior = self.binding(self.prior())
        new = self.successor(prior)
        self.assertEqual(new, self.successor(prior))
        self.assertEqual(new.replace(b"b" * 40, SOURCE_COMMIT.encode()), prior)
        self.assertNotIn(SOURCE_COMMIT.encode(), new)
        self.assertIn(("Environment=CRIPTA_RELEASE_COMMIT=" + SOURCE_COMPAT_COMMIT).encode(),
                      new)
        self.assertIn(b"/dependencies/" + b"d" * 64 + b"/usr/bin/python -B -S -P ", new)

    def test_successor_rejects_mismatched_identity_or_modified_prior(self):
        prior = self.binding(self.prior())
        for patch in (
            {"prior_unit_sha256": "f" * 64},
            {"component_commit": SOURCE_COMMIT},
            {"component_commit": "../unsafe"},
            {"baseline_commit": "c" * 40},
            {"dependency_digest": "e" * 64},
            {"source_compatibility_commit": "c" * 40},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.successor(prior, **patch)
        for changed in (
            self.prior(),
            prior + b"ExecStart=/bin/false\n",
            prior.replace(b"ProtectSystem=strict", b"ProtectSystem=false"),
            prior.replace(b"User=cripta", b"User=root"),
            prior.replace(b"Environment=CRIPTA_RELEASE_COMMIT=",
                          b"Environment=UNKNOWN_COHORT="),
        ):
            with self.subTest(changed=changed[-120:]), self.assertRaises(ValueError):
                self.successor(changed)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "operations" / "infrastructure" / "sentinel_operation_preflight.py"
CATALOG_PATH = ROOT / "operations" / "infrastructure" / "sentinel_capability_catalog.json"

SPEC = importlib.util.spec_from_file_location("sentinel_operation_preflight", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _catalog() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def test_catalog_has_security_v16_fields_and_is_explicitly_not_migrated() -> None:
    catalog = _catalog()
    assert catalog["status"] == {
        "catalog_implemented": True,
        "preflight_only": True,
        "executes_commands": False,
        "sentinel_config_migrated": False,
        "production_policy_changed": False,
        "migration_coverage": "PILOT",
    }
    required = {
        "capability_id",
        "implementation_status",
        "effective_actor",
        "absolute_executable",
        "fixed_subcommand",
        "allowed_flags",
        "dynamic_argument_schema",
        "allowed_roots_services_schemas_repositories",
        "command_side_effect_class",
        "project_authorization_class",
        "output_time_bounds",
        "denial_recovery_route",
    }
    capability_ids = []
    for operation in catalog["operations"].values():
        assert set(operation) == required
        assert operation["absolute_executable"].startswith("/")
        assert operation["implementation_status"] in {
            "SOURCE_IMPLEMENTED",
            "SOURCE_IMPLEMENTED_NOT_INSTALLED",
            "TARGET_SCHEMA_ONLY",
            "TARGET_WRAPPER_NOT_INSTALLED",
        }
        assert operation["command_side_effect_class"] in {
            "READ_ONLY",
            "WRITE",
            "ADMIN",
            "FINANCIAL",
        }
        capability_ids.append(operation["capability_id"])
    assert len(capability_ids) == len(set(capability_ids))


def test_runtime_and_admin_postgres_routes_select_different_actors() -> None:
    catalog = _catalog()
    runtime = MODULE.preflight(
        catalog,
        "postgres.audit.runtime",
        "cripta",
        {"query_id": "current_identity"},
    )
    admin = MODULE.preflight(
        catalog,
        "postgres.audit.admin",
        "postgres",
        {"query_id": "schema_grants"},
    )
    assert runtime["CANONICAL_ACTOR"] == "cripta"
    assert runtime["CAPABILITY_ID"] == "postgres.audit.runtime"
    assert admin["CANONICAL_ACTOR"] == "postgres"
    assert admin["CAPABILITY_ID"] == "postgres.audit.admin"
    assert runtime["EXECUTED"] is admin["EXECUTED"] is False


def test_wrong_database_actor_is_actor_mismatch_not_a_grant_failure() -> None:
    result = _run(
        "--operation",
        "postgres.audit.admin",
        "--requested-actor",
        "cripta",
        "--arg",
        "query_id=schema_grants",
    )
    payload = json.loads(result.stdout)
    assert result.returncode == 20
    assert payload["FAILURE_LAYER"] == "ACTOR_MISMATCH"
    assert "canonical_actor=postgres" in payload["REASON"]
    assert payload["EXECUTED"] is False


def test_runtime_hash_accepts_only_normalized_allowed_roots() -> None:
    catalog = _catalog()
    result = MODULE.preflight(
        catalog,
        "filesystem.runtime.hash",
        "cripta",
        {"path": "/srv/cripta/runtime/releases/example/manifest.json"},
    )
    assert result["COMMAND_SCHEMA_VALID"] is True
    assert result["VALIDATED_ARGUMENTS"]["path"].startswith("/srv/cripta/runtime/")


def test_runtime_hash_rejects_path_traversal_and_outside_root() -> None:
    catalog = _catalog()
    for value, reason in (
        ("/srv/cripta/runtime/../secrets", "path_traversal:path"),
        ("/etc/sentinelx/config.yaml", "path_outside_allowed_roots:path"),
    ):
        try:
            MODULE.preflight(
                catalog,
                "filesystem.runtime.hash",
                "cripta",
                {"path": value},
            )
        except MODULE.PreflightError as exc:
            assert exc.failure_layer == "COMMAND_SCHEMA_REJECTED"
            assert exc.reason == reason
        else:
            raise AssertionError(f"unsafe path accepted: {value}")


def test_shell_metacharacters_are_rejected_before_catalog_validation() -> None:
    result = _run(
        "--operation",
        "source.git.read",
        "--requested-actor",
        "cripta",
        "--arg",
        "repository=/srv/cripta/source_checkout",
        "--arg",
        "subcommand=show;id",
    )
    payload = json.loads(result.stdout)
    assert result.returncode == 20
    assert payload["FAILURE_LAYER"] == "COMMAND_SCHEMA_REJECTED"
    assert payload["REASON"] == "shell_metacharacter:subcommand"


def test_source_git_requires_exact_sha_when_revision_is_present() -> None:
    base = [
        "--operation",
        "source.git.read",
        "--requested-actor",
        "cripta",
        "--arg",
        "repository=/srv/cripta/source_checkout",
        "--arg",
        "subcommand=show",
    ]
    rejected = _run(*base, "--arg", "revision=main")
    accepted = _run(*base, "--arg", f"revision={'a' * 40}")
    assert rejected.returncode == 20
    assert json.loads(rejected.stdout)["REASON"] == "sha40_rejected:revision"
    assert accepted.returncode == 0
    assert json.loads(accepted.stdout)["VALIDATED_ARGUMENTS"]["revision"] == "a" * 40


def test_service_and_output_bounds_are_closed_enums() -> None:
    accepted = _run(
        "--operation",
        "service.cripta.logs",
        "--requested-actor",
        "sentinelx",
        "--arg",
        "service=cripta-release-controller.service",
        "--arg",
        "lines=2000",
    )
    unknown_service = _run(
        "--operation",
        "service.cripta.logs",
        "--requested-actor",
        "sentinelx",
        "--arg",
        "service=ssh.service",
        "--arg",
        "lines=10",
    )
    too_many_lines = _run(
        "--operation",
        "service.cripta.logs",
        "--requested-actor",
        "sentinelx",
        "--arg",
        "service=cripta-release-controller.service",
        "--arg",
        "lines=2001",
    )
    assert accepted.returncode == 0
    assert unknown_service.returncode == 20
    assert json.loads(unknown_service.stdout)["REASON"] == "enum_rejected:service"
    assert too_many_lines.returncode == 20
    assert json.loads(too_many_lines.stdout)["REASON"] == "integer_out_of_bounds:lines"


def test_unknown_duplicate_and_missing_arguments_fail_closed() -> None:
    unknown_operation = _run(
        "--operation",
        "postgres.magic",
        "--requested-actor",
        "postgres",
    )
    duplicate = _run(
        "--operation",
        "postgres.audit.admin",
        "--requested-actor",
        "postgres",
        "--arg",
        "query_id=current_identity",
        "--arg",
        "query_id=schema_grants",
    )
    missing = _run(
        "--operation",
        "postgres.audit.admin",
        "--requested-actor",
        "postgres",
    )
    assert json.loads(unknown_operation.stdout)["FAILURE_LAYER"] == "CAPABILITY_UNKNOWN"
    assert json.loads(duplicate.stdout)["REASON"] == "duplicate_argument:query_id"
    assert json.loads(missing.stdout)["REASON"] == "missing_argument:query_id"


def test_migration_schema_validation_never_claims_authorization_or_execution() -> None:
    result = _run(
        "--operation",
        "postgres.migration.apply",
        "--requested-actor",
        "postgres",
        "--arg",
        "migration_id=component_registry_expand_v1",
        "--arg",
        f"source_sha={'b' * 40}",
    )
    payload = json.loads(result.stdout)
    assert result.returncode == 0
    assert payload["COMMAND_SIDE_EFFECT_CLASS"] == "ADMIN"
    assert payload["PROJECT_AUTHORIZATION_CLASS"] == "RELEASE_MIGRATION_GATE"
    assert payload["PROJECT_AUTHORIZATION"] == "NOT_CHECKED_HERE"
    assert payload["SENTINEL_EXACT_PREFIX"] == "NOT_CHECKED_HERE"
    assert payload["SENTINEL_CONFIG_MIGRATED"] is False
    assert payload["EXECUTION_READY"] is False
    assert payload["EXECUTED"] is False


def test_preflight_source_has_no_execution_primitive() -> None:
    body = SCRIPT.read_text(encoding="utf-8")
    for forbidden in (
        "import os",
        "import subprocess",
        "os.system",
        "subprocess.run",
        "Popen(",
        "runuser",
        "sudo",
    ):
        assert forbidden not in body


def test_catalog_contains_no_wildcards_or_shell_payloads() -> None:
    catalog = _catalog()
    for operation in catalog["operations"].values():
        command_values = [
            operation["absolute_executable"],
            operation["fixed_subcommand"] or "",
            *operation["allowed_flags"],
            *operation["allowed_roots_services_schemas_repositories"],
        ]
        for spec in operation["dynamic_argument_schema"].values():
            command_values.extend(spec.get("values", []))
            command_values.extend(spec.get("allowed_roots", []))
        for value in command_values:
            assert not any(token in value for token in ("*", ";", "`", "$(", "|", ">", "<"))

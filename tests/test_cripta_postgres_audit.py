from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "operations" / "infrastructure" / "cripta_postgres_audit.py"
SPEC = importlib.util.spec_from_file_location("cripta_postgres_audit", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _completed(
    stdout: str, *, returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


def test_runtime_and_admin_routes_are_actor_specific() -> None:
    assert MODULE.EXPECTED_ACTOR == {"runtime": "cripta", "admin": "postgres"}
    assert MODULE.EXPECTED_DB_ROLE == {"runtime": "cripta", "admin": "postgres"}
    assert set(MODULE.QUERIES["runtime"]) == {
        "current_identity",
        "runtime_grants",
        "active_strategy_monitor_cards",
    }
    assert set(MODULE.QUERIES["admin"]) == {
        "component_registry_state",
        "entry_registry_reader_state",
        "current_identity",
        "object_owners",
        "schema_grants",
    }


def test_catalog_contract_matches_wrapper() -> None:
    catalog = json.loads(
        (ROOT / "operations" / "infrastructure" / "sentinel_capability_catalog.json").read_text(
            encoding="utf-8"
        )
    )
    for route in ("runtime", "admin"):
        operation = catalog["operations"][f"postgres.audit.{route}"]
        assert operation["implementation_status"] == "SOURCE_IMPLEMENTED"
        assert operation["effective_actor"] == MODULE.EXPECTED_ACTOR[route]
        assert operation["absolute_executable"] == "/usr/local/sbin/cripta-postgres-audit"
        assert operation["fixed_subcommand"] == route
        assert operation["allowed_flags"] == ["--query-id"]
        assert set(operation["dynamic_argument_schema"]["query_id"]["values"]) == set(
            MODULE.QUERIES[route]
        )
        assert operation["output_time_bounds"] == {
            "max_output_bytes": MODULE.MAX_OUTPUT_BYTES,
            "timeout_seconds": MODULE.TIMEOUT_SECONDS,
        }


def test_command_is_fixed_psql_read_only_without_shell() -> None:
    command = MODULE.build_command("admin", "component_registry_state")
    assert command[0] == "/usr/bin/psql"
    assert command[1:6] == [
        "--no-psqlrc",
        "--dbname=cripta",
        "--set=ON_ERROR_STOP=1",
        "--csv",
        "--quiet",
    ]
    sql = command[-1]
    assert "BEGIN TRANSACTION READ ONLY" in sql
    assert "SET LOCAL statement_timeout = '5s'" in sql
    assert sql.rstrip().endswith("COMMIT;")
    for forbidden in ("INSERT ", "UPDATE ", "DELETE ", "ALTER ", "DROP ", "CREATE ", "COPY "):
        assert forbidden not in sql.upper()


def test_runtime_grant_probe_does_not_resolve_an_inaccessible_table() -> None:
    sql = MODULE.build_command("runtime", "runtime_grants")[-1]
    assert "WHEN has_schema_privilege" in sql
    assert "THEN has_table_privilege" in sql
    assert "ELSE false" in sql


def test_component_registry_state_belongs_to_admin_route() -> None:
    assert "component_registry_state" not in MODULE.QUERIES["runtime"]
    sql = MODULE.build_command("admin", "component_registry_state")[-1]
    assert "FROM component_registry.deployment_generation" in sql


def test_wrong_unix_actor_is_rejected_before_runner() -> None:
    called = False

    def runner(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("runner must not execute")

    with pytest.raises(MODULE.AuditFailure) as error:
        MODULE.execute_audit(
            "admin",
            "schema_grants",
            effective_actor="cripta",
            runner=runner,
        )
    assert error.value.failure_layer == "ACTOR_MISMATCH"
    assert called is False


@pytest.mark.parametrize(
    ("route", "actor", "db_role", "query_id"),
    [
        ("runtime", "cripta", "cripta", "current_identity"),
        ("admin", "postgres", "postgres", "schema_grants"),
    ],
)
def test_success_requires_matching_db_current_user(route, actor, db_role, query_id) -> None:
    def runner(command, **kwargs):
        assert kwargs["timeout"] == 15
        assert kwargs["env"] == {
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PATH": "/usr/bin:/bin",
            "PGAPPNAME": f"cripta-postgres-audit-{route}",
        }
        assert command[-2] == "--command"
        return _completed(f"db_current_user,value\n{db_role},ok\n")

    result = MODULE.execute_audit(
        route,
        query_id,
        effective_actor=actor,
        runner=runner,
    )
    assert result["AUDIT"] == "PASS"
    assert result["EFFECTIVE_ACTOR"] == actor
    assert result["DB_CURRENT_USER"] == db_role
    assert result["TRANSACTION"] == "READ_ONLY"
    assert result["EXECUTED"] is True


def test_mismatched_db_role_is_actor_mismatch() -> None:
    def runner(*_args, **_kwargs):
        return _completed("db_current_user\npostgres\n")

    with pytest.raises(MODULE.AuditFailure) as error:
        MODULE.execute_audit(
            "runtime",
            "current_identity",
            effective_actor="cripta",
            runner=runner,
        )
    assert error.value.failure_layer == "ACTOR_MISMATCH"
    assert "expected=cripta" in error.value.reason


def test_postgres_permission_error_is_db_grant_gap_without_raw_stderr() -> None:
    secret = "permission denied for table deployment_generation token=do-not-echo"

    def runner(*_args, **_kwargs):
        return _completed("", returncode=1, stderr=secret)

    with pytest.raises(MODULE.AuditFailure) as error:
        MODULE.execute_audit(
            "admin",
            "component_registry_state",
            effective_actor="postgres",
            runner=runner,
        )
    assert error.value.failure_layer == "DB_GRANT_GAP"
    assert "stderr_sha256=" in error.value.reason
    assert "do-not-echo" not in error.value.reason


def test_transport_and_timeout_are_separate_failure_layers() -> None:
    def transport(*_args, **_kwargs):
        return _completed("", returncode=2, stderr="could not connect to server")

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(["psql"], 15)

    with pytest.raises(MODULE.AuditFailure) as transport_error:
        MODULE.execute_audit(
            "admin", "current_identity", effective_actor="postgres", runner=transport
        )
    with pytest.raises(MODULE.AuditFailure) as timeout_error:
        MODULE.execute_audit(
            "admin", "current_identity", effective_actor="postgres", runner=timeout
        )
    assert transport_error.value.failure_layer == "DB_TRANSPORT_FAILURE"
    assert timeout_error.value.failure_layer == "TOOL_TIMEOUT"


def test_unknown_query_is_rejected_without_execution() -> None:
    with pytest.raises(MODULE.AuditFailure) as error:
        MODULE.build_command("admin", "arbitrary_sql")
    assert error.value.failure_layer == "COMMAND_SCHEMA_REJECTED"


def test_wrapper_has_no_actor_switch_or_shell_execution() -> None:
    body = SCRIPT.read_text(encoding="utf-8")
    for forbidden in ("shell=True", "sudo ", "runuser", "setuid", "-c *"):
        assert forbidden not in body


def test_entry_registry_reader_state_is_fixed_metadata_only() -> None:
    assert "entry_registry_reader_state" not in MODULE.QUERIES["runtime"]
    sql = MODULE.build_command("admin", "entry_registry_reader_state")[-1]
    assert "BEGIN TRANSACTION READ ONLY" in sql
    assert "('ENTRY_MAIN', 'cripta_registry_entry_main')" in sql
    assert "('ENTRY_SUB', 'cripta_registry_entry_sub')" in sql
    assert "r.rolpassword LIKE 'SCRAM-SHA-256$%'" in sql
    assert "AS scram_verifier_present" in sql
    assert "r.rolpassword," not in sql
    assert "runtime_reader_binding" in sql
    assert "has_any_column_privilege" in sql
    assert "has_table_privilege" in sql
    for forbidden in ("ALTER ROLE", "CREATE ROLE", "GRANT ", "REVOKE ", "SET ROLE"):
        assert forbidden not in sql.upper()


def test_active_strategy_monitor_card_inventory_is_bounded_read_only() -> None:
    sql = MODULE.build_command("runtime", "active_strategy_monitor_cards")[-1]
    assert "BEGIN TRANSACTION READ ONLY" in sql
    assert "LIMIT 100" in sql
    assert "active_count > 100 AS truncated" in sql
    assert "WHERE a.enabled" in sql
    assert "c.card_json->'entry_policy'" in sql
    assert "capital_policy" not in sql
    assert "credential" not in sql
    assert "active_strategy_monitor_cards" not in MODULE.QUERIES["admin"]

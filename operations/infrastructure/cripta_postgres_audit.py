#!/usr/bin/env python3
"""Run one reviewed PostgreSQL audit query under its canonical Unix actor.

The caller selects only a route and query ID. Database name, executable, SQL,
read-only transaction, timeout and output bound are fixed here. The wrapper
does not switch users and never accepts arbitrary SQL or connection options.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from typing import Any

PSQL = "/usr/bin/psql"
DATABASE = "cripta"
TIMEOUT_SECONDS = 15
MAX_OUTPUT_BYTES = 131_072

EXPECTED_ACTOR = {"runtime": "cripta", "admin": "postgres"}
EXPECTED_DB_ROLE = {"runtime": "cripta", "admin": "postgres"}

QUERIES = {
    "runtime": {
        "current_identity": """
SELECT current_user AS db_current_user,
       session_user AS db_session_user,
       current_database() AS database_name,
       current_setting('transaction_read_only') AS transaction_read_only;
""",
        "runtime_grants": """
SELECT current_user AS db_current_user,
       has_schema_privilege(current_user, 'runtime', 'USAGE') AS runtime_usage,
       has_schema_privilege(current_user, 'component_registry', 'USAGE')
           AS component_registry_usage,
       CASE
           WHEN has_schema_privilege(current_user, 'component_registry', 'USAGE')
           THEN has_table_privilege(
               current_user,
               'component_registry.deployment_generation',
               'SELECT'
           )
           ELSE false
       END AS deployment_generation_select;
""",
        "active_strategy_monitor_cards": """
WITH active AS (
    SELECT a.activation_id, a.strategy_id, a.strategy_version,
           a.strategy_config_fingerprint, a.enabled_at,
           c.card_json->'symbols' AS symbols,
           c.card_json->'direction_policy' AS direction_policy,
           c.card_json->'entry_policy' AS entry_policy,
           c.approved_at, e.activation_event_id
    FROM strategy_entry.strategy_activations a
    LEFT JOIN strategy_entry.strategy_cards c
      ON (c.strategy_id, c.strategy_version, c.strategy_config_fingerprint) =
         (a.strategy_id, a.strategy_version, a.strategy_config_fingerprint)
    LEFT JOIN LATERAL (
        SELECT x.activation_event_id, x.enabled
        FROM strategy_entry.strategy_activation_events x
        WHERE x.activation_id = a.activation_id
        ORDER BY x.activation_event_id DESC LIMIT 1
    ) e ON e.enabled
    WHERE a.enabled
), bounded AS (
    SELECT * FROM active ORDER BY activation_id LIMIT 100
)
SELECT current_user AS db_current_user,
       current_setting('transaction_read_only') AS transaction_read_only,
       totals.active_count, totals.active_count > 100 AS truncated,
       b.*
FROM (SELECT count(*) AS active_count FROM active) totals
LEFT JOIN bounded b ON true
ORDER BY b.activation_id;
""",
    },
    "admin": {
        "current_identity": """
SELECT current_user AS db_current_user,
       session_user AS db_session_user,
       current_database() AS database_name,
       current_setting('transaction_read_only') AS transaction_read_only,
       (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS is_superuser;
""",
        "object_owners": """
SELECT current_user AS db_current_user,
       n.nspname AS schema_name,
       c.relname AS object_name,
       c.relkind AS object_kind,
       pg_get_userbyid(c.relowner) AS object_owner
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname IN ('component_registry', 'runtime')
  AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
ORDER BY n.nspname, c.relname
LIMIT 1000;
""",
        "schema_grants": """
SELECT current_user AS db_current_user,
       grantee,
       table_schema,
       table_name,
       privilege_type
FROM information_schema.role_table_grants
WHERE table_schema IN ('component_registry', 'runtime')
ORDER BY table_schema, table_name, grantee, privilege_type
LIMIT 2000;
""",
        "entry_registry_reader_state": """
WITH expected(component_id, role_name) AS (
    VALUES ('ENTRY_MAIN', 'cripta_registry_entry_main'),
           ('ENTRY_SUB', 'cripta_registry_entry_sub')
)
SELECT current_user AS db_current_user,
       session_user AS db_session_user,
       current_setting('transaction_read_only') AS transaction_read_only,
       e.component_id,
       (r.oid IS NOT NULL) AS role_exists,
       coalesce(r.rolcanlogin, false) AS login_enabled,
       coalesce(r.rolvaliduntil IS NULL OR r.rolvaliduntil > CURRENT_TIMESTAMP,
                false) AND r.oid IS NOT NULL AS login_not_expired,
       coalesce(r.rolpassword LIKE 'SCRAM-SHA-256$%', false) AS scram_verifier_present,
       coalesce(r.rolinherit AND NOT (
           r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR
           r.rolreplication OR r.rolbypassrls
       ), false) AS least_privilege_role,
       coalesce(NOT g.rolcanlogin AND NOT (
           g.rolsuper OR g.rolcreaterole OR g.rolcreatedb OR
           g.rolreplication OR g.rolbypassrls OR g.rolinherit
       ), false) AS reader_group_safe,
       EXISTS (
           SELECT 1 FROM pg_auth_members m
           WHERE m.member = r.oid AND m.roleid = g.oid
             AND m.inherit_option AND NOT m.set_option AND NOT m.admin_option
       ) AND (SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid) = 1
         AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.roleid = r.oid)
         AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = g.oid)
         AS membership_exact,
       EXISTS (
           SELECT 1 FROM component_registry.runtime_reader_binding b
           WHERE b.reader_role = r.oid AND b.reader_name::text = e.role_name
             AND b.component_id = e.component_id
       ) AND (
           SELECT count(*) FROM component_registry.runtime_reader_binding b
           WHERE b.component_id = e.component_id OR b.reader_name::text = e.role_name
       ) = 1 AS binding_exact,
       coalesce(has_schema_privilege(r.oid, 'component_registry', 'USAGE')
           AND NOT has_schema_privilege(r.oid, 'component_registry', 'CREATE')
           AND has_table_privilege(r.oid, 'component_registry.runtime_selected_member', 'SELECT'),
           false) AS selected_view_readable,
       r.oid IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'component_registry' AND c.relkind IN ('r', 'v')
             AND (
                 has_table_privilege(r.oid, c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE')
                 OR has_any_column_privilege(r.oid, c.oid, 'INSERT,UPDATE')
                 OR (c.relname <> 'runtime_selected_member' AND (
                     has_table_privilege(r.oid, c.oid, 'SELECT')
                     OR has_any_column_privilege(r.oid, c.oid, 'SELECT')
                 ))
             )
       ) AS registry_scope_only
FROM expected e
LEFT JOIN pg_authid r ON r.rolname::text = e.role_name
LEFT JOIN pg_roles g ON g.rolname = 'cripta_component_registry_reader'
ORDER BY e.component_id;
""",
        "component_registry_state": """
SELECT current_user AS db_current_user,
       count(*)::bigint AS deployment_generation_count
FROM component_registry.deployment_generation;
""",
    },
}


class AuditFailure(RuntimeError):
    def __init__(self, failure_layer: str, reason: str) -> None:
        super().__init__(reason)
        self.failure_layer = failure_layer
        self.reason = reason


def _sql(route: str, query_id: str) -> str:
    try:
        query = QUERIES[route][query_id]
    except KeyError as exc:
        raise AuditFailure("COMMAND_SCHEMA_REJECTED", "unknown_route_or_query_id") from exc
    return (
        "BEGIN TRANSACTION READ ONLY;\n"
        "SET LOCAL statement_timeout = '5s';\n"
        f"{query.strip()}\n"
        "COMMIT;\n"
    )


def build_command(route: str, query_id: str) -> list[str]:
    return [
        PSQL,
        "--no-psqlrc",
        f"--dbname={DATABASE}",
        "--set=ON_ERROR_STOP=1",
        "--csv",
        "--quiet",
        "--command",
        _sql(route, query_id),
    ]


def _effective_actor() -> str:
    if os.name != "posix":
        raise AuditFailure("PLATFORM_UNSUPPORTED", "linux_posix_actor_required")
    try:
        import pwd

        return pwd.getpwuid(os.geteuid()).pw_name
    except (ImportError, KeyError) as exc:
        raise AuditFailure("ACTOR_UNPROVEN", "effective_unix_actor_unresolved") from exc


def _failure_layer(stderr: str) -> str:
    if re.search(r"insufficient privilege|permission denied|must be owner", stderr, re.I):
        return "DB_GRANT_GAP"
    if re.search(r"could not connect|connection refused|no such file", stderr, re.I):
        return "DB_TRANSPORT_FAILURE"
    return "APPLICATION_ERROR"


def _run_subprocess(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, **kwargs)


def execute_audit(
    route: str,
    query_id: str,
    *,
    effective_actor: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = _run_subprocess,
) -> dict[str, Any]:
    if route not in EXPECTED_ACTOR:
        raise AuditFailure("COMMAND_SCHEMA_REJECTED", "unknown_route")
    actor = effective_actor if effective_actor is not None else _effective_actor()
    expected_actor = EXPECTED_ACTOR[route]
    if actor != expected_actor:
        raise AuditFailure(
            "ACTOR_MISMATCH",
            f"effective_actor={actor};canonical_actor={expected_actor}",
        )

    command = build_command(route, query_id)
    environment = {
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PATH": "/usr/bin:/bin",
        "PGAPPNAME": f"cripta-postgres-audit-{route}",
    }
    try:
        completed = runner(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AuditFailure("TOOL_TIMEOUT", "psql_timeout") from exc

    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    if len(stdout.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise AuditFailure("OUTPUT_BOUND_EXCEEDED", "stdout_too_large")
    if completed.returncode != 0:
        digest = hashlib.sha256(stderr.encode("utf-8")).hexdigest()
        raise AuditFailure(
            _failure_layer(stderr), f"psql_rc={completed.returncode};stderr_sha256={digest}"
        )

    rows = list(csv.DictReader(io.StringIO(stdout)))
    if not rows or "db_current_user" not in rows[0]:
        raise AuditFailure("DB_IDENTITY_UNPROVEN", "current_user_missing")
    expected_role = EXPECTED_DB_ROLE[route]
    if any(row.get("db_current_user") != expected_role for row in rows):
        raise AuditFailure(
            "ACTOR_MISMATCH",
            f"db_current_user_mismatch;expected={expected_role}",
        )
    return {
        "AUDIT": "PASS",
        "ROUTE": route,
        "QUERY_ID": query_id,
        "EFFECTIVE_ACTOR": actor,
        "DB_CURRENT_USER": expected_role,
        "TRANSACTION": "READ_ONLY",
        "ROW_COUNT": len(rows),
        "ROWS": rows,
        "EXECUTED": True,
    }


def _failure_payload(route: str, query_id: str, exc: AuditFailure) -> dict[str, Any]:
    return {
        "AUDIT": "BLOCKED",
        "ROUTE": route,
        "QUERY_ID": query_id,
        "FAILURE_LAYER": exc.failure_layer,
        "REASON": exc.reason,
        "EXECUTED": False,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=sorted(QUERIES))
    parser.add_argument("--query-id", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = execute_audit(args.route, args.query_id)
    except AuditFailure as exc:
        print(json.dumps(_failure_payload(args.route, args.query_id, exc), sort_keys=True))
        return 20
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

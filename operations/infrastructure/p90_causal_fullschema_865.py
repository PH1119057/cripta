#!/usr/bin/env python3
"""#865 optional C2 real migration-schema parity smoke, disposable PG16 ONLY.

Uses the existing canonical GitHub lifecycle CI migration list and bootstrap.
Distinct from the C2 synthetic 13 tests: this checks an actual 67-migration
PostgreSQL schema and the original private prestart-recovery read query.
Never connects to production PostgreSQL or uses Bybit credentials.
"""
from __future__ import annotations

import argparse
import ast
import fcntl
import json
import os
import re
import subprocess
import unittest
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg

from operations.infrastructure.p90_causal_pg16_testenv import (
    C2Blocked,
    _PG_BIN,
    _ROOT,
    _STAGE,
    _RELEASES,
    _ARCHIVES,
    _admin,
    _check_pg16,
    _pgctl_status,
    _preflight_code,
    _prove_isolated_cluster,
    _start_cluster,
    _test_cluster_dirs,
)

_MIGRATION_PATTERN = re.compile(r"^operations/sql/[A-Za-z0-9_]+\.sql$")
_SCOPE = "C2_FULL_LIFECYCLE_CI_PG16_MIGRATION_SCHEMA"
_SQL = "tests/postgres_trade_lifecycle_bootstrap.sql"
_WORKFLOW = ".github/workflows/trade-lifecycle-postgres.yml"
_TEST_DB = "cripta_integration"
_EXPECTED_MIGRATIONS = 67


def _migration_list(root: Path):
    workflow = root / _WORKFLOW
    bootstrap = root / _SQL
    if not workflow.is_file() or not bootstrap.is_file():
        raise C2Blocked("FULL_SCHEMA_BOOTSTRAP_OR_CI_WORKFLOW_MISSING")
    content = workflow.read_text(encoding="utf-8")
    first = content.find("migrations=(")
    last = content.find("\n          )", first)
    if first < 0 or last <= first:
        raise C2Blocked("FULL_SCHEMA_MIGRATION_LIST_MISSING")
    part = content[first + len("migrations=("):last]
    migrations = [item.strip() for item in part.splitlines() if item.strip()]
    if len(migrations) != _EXPECTED_MIGRATIONS or len(set(migrations)) != len(migrations):
        raise C2Blocked("FULL_SCHEMA_MIGRATION_COUNT_OR_DUPLICATES")
    for relative in migrations:
        if not _MIGRATION_PATTERN.fullmatch(relative):
            raise C2Blocked("FULL_SCHEMA_UNEXPECTED_MIGRATION_TOKEN")
        file = root / relative
        if not file.is_file() or file.is_symlink():
            raise C2Blocked("FULL_SCHEMA_MIGRATION_NOT_IN_CANDIDATE")
    return tuple(migrations)


def _sql_client(root: Path, relative: str):
    source = root / relative
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("PG") and k not in {"PYTHONPATH", "PYTHONHOME"}
    }
    env.update({
        "PGHOST": str(_ROOT / "socket"), "PGPORT": "6546",
        "PGUSER": "postgres", "PGDATABASE": _TEST_DB,
        "PGCONNECT_TIMEOUT": "4",
    })
    p = subprocess.run(
        [str(_PG_BIN / "psql"), "-X", "-v", "ON_ERROR_STOP=1",
         "-d", _TEST_DB, "-f", str(source)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=env, timeout=35, check=False,
    )
    if p.returncode:
        # Log only the static failing Git path and PostgreSQL exit code,
        # never connection strings or SQL text from external diagnostics.
        raise C2Blocked(
            "FULL_SCHEMA_PSQL_FAILED:" + relative
            + ":rc=" + str(p.returncode)
        )


def _create_db_and_role():
    with _admin("postgres") as c:
        _prove_isolated_cluster(c)
        role = c.execute(
            "SELECT rolname,rolsuper,rolcreatedb,rolcreaterole "
            "FROM pg_roles WHERE rolname='cripta'"
        ).fetchone()
        if role is None:
            c.execute(
                "CREATE ROLE cripta LOGIN NOSUPERUSER NOCREATEDB "
                "NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
            )
        elif role != ("cripta", False, False, False):
            raise C2Blocked("FULL_SCHEMA_TEST_ROLE_UNSAFE")
        c.execute("DROP DATABASE IF EXISTS cripta_integration WITH (FORCE)")
        c.execute("CREATE DATABASE cripta_integration")


def _bootstrap(root: Path, manifest: dict):
    _sql_client(root, _SQL)
    with _admin(_TEST_DB) as c:
        c.execute(
            """ALTER TABLE runtime.connection_events
                ADD COLUMN at_epoch_ms bigint NOT NULL DEFAULT 0,
                ADD COLUMN channel text NOT NULL DEFAULT '',
                ADD COLUMN event text NOT NULL DEFAULT '',
                ADD COLUMN details_json text NOT NULL DEFAULT '{}'"""
        )
    migrations = _migration_list(root)
    manifest["expected_migrations"] = len(migrations)
    print("C2_FULL_SCHEMA_MIGRATIONS=START count=" + str(len(migrations)), flush=True)
    for n, relative in enumerate(migrations, start=1):
        _sql_client(root, relative)
        manifest["completed_migrations"] = n
        if n % 10 == 0 or n == len(migrations):
            print(
                "C2_FULL_SCHEMA_PROGRESS=" + str(n) + "/" + str(len(migrations)),
                flush=True,
            )


def _check_empty_registry_roundtrip(root: Path, manifest: dict):
    """Actual PG16 committed DDL via the same guarded SQL as the controller."""
    from operations.infrastructure.component_registry_schema import (
        CATALOG_DIGEST, FORWARD, REVERSE, _READ, program,
    )

    if FORWARD not in _migration_list(root) or not (root / REVERSE).is_file():
        raise C2Blocked("FULL_SCHEMA_REGISTRY_ROUNDTRIP_SOURCE")
    with _admin("postgres") as admin:
        _prove_isolated_cluster(admin)

    def observation():
        with _admin(_TEST_DB) as admin:
            return admin.execute(
                "SELECT to_regnamespace('component_registry') IS NOT NULL,"
                "(SELECT count(*) FROM pg_roles WHERE rolname IN "
                "('cripta_component_registry_writer','cripta_component_registry_reader'))"
            ).fetchone()

    def catalog():
        with _admin(_TEST_DB) as admin:
            admin.execute("SET search_path=pg_catalog")
            return admin.execute(CATALOG_DIGEST).fetchone()[0]

    forward, reverse = (root / FORWARD).read_bytes(), (root / REVERSE).read_bytes()
    expected = catalog()
    with _admin(_TEST_DB) as admin:
        admin.execute("SET search_path=pg_catalog")
        financial_before = admin.execute(_READ).fetchone()[0]["financial"]
    wrong = "0" * 64 if expected != "0" * 64 else "1" * 64

    def apply(source, *, reversing, expected_digest=expected):
        with _admin(_TEST_DB) as admin:
            admin.execute(program(source, expected_digest, reverse=reversing, production=False),
                          prepare=False)

    def reject(source, *, reversing, expected_digest, reason):
        try:
            apply(source, reversing=reversing, expected_digest=expected_digest)
        except psycopg.errors.RaiseException as exc:
            if reason not in str(exc):
                raise C2Blocked("FULL_SCHEMA_REGISTRY_WRONG_REFUSAL") from None
        else:
            raise C2Blocked("FULL_SCHEMA_REGISTRY_UNSAFE_PROGRAM")

    with _admin(_TEST_DB) as admin:
        preserved = admin.execute(
            "SELECT oid FROM pg_namespace WHERE nspname <> 'component_registry' ORDER BY oid"
        ).fetchall()
    if observation() != (True, 2):
        raise C2Blocked("FULL_SCHEMA_REGISTRY_INITIAL_STATE")
    try:
        with _admin(_TEST_DB) as admin:
            admin.execute(program(reverse, expected, reverse=True, production=True), prepare=False)
    except psycopg.errors.RaiseException as exc:
        if "COMPONENT_REGISTRY_SCHEMA_DB_ACTOR" not in str(exc):
            raise C2Blocked("FULL_SCHEMA_REGISTRY_PRODUCTION_GUARD_REASON") from None
    else:
        raise C2Blocked("FULL_SCHEMA_REGISTRY_PRODUCTION_GUARD")
    reject(reverse, reversing=True, expected_digest=wrong,
           reason="COMPONENT_REGISTRY_SCHEMA_CATALOG_DRIFT")
    if observation() != (True, 2) or catalog() != expected:
        raise C2Blocked("FULL_SCHEMA_REGISTRY_WRONG_REVERSE_DRIFT")
    apply(reverse, reversing=True)
    if observation() != (False, 0):
        raise C2Blocked("FULL_SCHEMA_REGISTRY_REVERSE_READBACK")
    reject(forward, reversing=False, expected_digest=wrong,
           reason="COMPONENT_REGISTRY_SCHEMA_CATALOG_DRIFT")
    if observation() != (False, 0):
        raise C2Blocked("FULL_SCHEMA_REGISTRY_WRONG_FORWARD_COMMITTED")
    apply(forward, reversing=False)
    if observation() != (True, 2) or catalog() != expected:
        raise C2Blocked("FULL_SCHEMA_REGISTRY_REAPPLY_READBACK")
    with _admin(_TEST_DB) as admin:
        if admin.execute(
            "SELECT oid FROM pg_namespace WHERE nspname <> 'component_registry' ORDER BY oid"
        ).fetchall() != preserved:
            raise C2Blocked("FULL_SCHEMA_REGISTRY_NEIGHBOR_DRIFT")
        acl = admin.execute(
            "SELECT has_schema_privilege('cripta','component_registry','USAGE'),"
            "has_table_privilege('cripta_component_registry_reader',"
            "'component_registry.runtime_selected_member','SELECT'),"
            "has_table_privilege('cripta_component_registry_reader',"
            "'component_registry.component_release','SELECT'),"
            "has_table_privilege('cripta_component_registry_writer',"
            "'component_registry.component_release','INSERT'),"
            "has_table_privilege('cripta_component_registry_writer',"
            "'component_registry.component_release','DELETE')"
        ).fetchone()
        if acl != (False, True, False, True, False):
            raise C2Blocked("FULL_SCHEMA_REGISTRY_REAPPLY_ACL")
        sql = program(reverse, expected, reverse=True, production=False).decode("utf-8")
        body = sql.removeprefix("BEGIN;\n").removesuffix("COMMIT;\n")
        for statement in (
            "CREATE TABLE component_registry.unexpected_rollback_guard(id integer)",
            "CREATE INDEX unexpected_rollback_guard ON component_registry.component_release(source_commit)",
            "GRANT cripta_component_registry_reader TO cripta",
            "CREATE POLICY unexpected_rollback_guard ON component_registry.component_release USING (true)",
        ):
            with admin.transaction(force_rollback=True):
                admin.execute(statement)
                try:
                    with admin.transaction():
                        admin.execute(body, prepare=False)
                except psycopg.errors.RaiseException as exc:
                    if "COMPONENT_REGISTRY_SCHEMA_CATALOG_DRIFT" not in str(exc):
                        raise C2Blocked("FULL_SCHEMA_REGISTRY_CATALOG_REFUSAL_REASON") from None
                else:
                    raise C2Blocked("FULL_SCHEMA_REGISTRY_CATALOG_DRIFT_NOT_REJECTED")
        with admin.transaction(force_rollback=True):
            admin.execute("CREATE VIEW public.registry_rollback_guard AS "
                          "SELECT component_id FROM component_registry.component_release")
            try:
                with admin.transaction():
                    admin.execute(body, prepare=False)
            except psycopg.errors.DependentObjectsStillExist:
                pass
            else:
                raise C2Blocked("FULL_SCHEMA_REGISTRY_EXTERNAL_DEPENDENCY_NOT_REJECTED")
        with admin.transaction(force_rollback=True):
            admin.execute(
                "INSERT INTO component_registry.deployment_generation(generation_id,state) "
                "VALUES ('c2-reverse-guard','PREPARED')"
            )
            try:
                with admin.transaction():
                    admin.execute(body, prepare=False)
            except psycopg.errors.RaiseException as exc:
                if "COMPONENT_REGISTRY_SCHEMA_NOT_EMPTY" not in str(exc):
                    raise C2Blocked("FULL_SCHEMA_REGISTRY_WRONG_REFUSAL") from None
            else:
                raise C2Blocked("FULL_SCHEMA_REGISTRY_UNSAFE_PROGRAM")
            if admin.execute(
                "SELECT count(*) FROM component_registry.deployment_generation "
                "WHERE generation_id='c2-reverse-guard'"
            ).fetchone() != (1,):
                raise C2Blocked("FULL_SCHEMA_REGISTRY_REVERSE_DATA_DRIFT")
    with _admin(_TEST_DB) as admin:
        admin.execute("SET search_path=pg_catalog")
        after = admin.execute(_READ).fetchone()[0]
        if after["financial"] != financial_before or after["catalog_sha256"] != expected:
            raise C2Blocked("FULL_SCHEMA_REGISTRY_FINANCIAL_OR_CATALOG_DRIFT")
    manifest["registry_schema_financial_preserved"] = "PASS"
    manifest["registry_schema_roundtrip"] = "PASS"
    manifest["registry_reverse_nonempty"] = "PASS"
    manifest["registry_schema_catalog_guard"] = "PASS"
    manifest["registry_schema_negative_cases"] = "PASS"
    manifest["registry_schema_catalog_sha256"] = expected
    print("C2_REGISTRY_SCHEMA_ROUNDTRIP=PASS catalog=" + expected, flush=True)



def _check_r06_schema_roundtrip(root: Path, manifest: dict, *, preinitial: bool = False):
    """Actual guarded R06 DDL on the already-proven isolated PG16 cluster."""
    from operations.infrastructure.component_registry_schema import (
        R06_CATALOG_DIGEST, R06_FORWARD, R06_READ, R06_REVERSE,
        R06_PREINITIAL_CATALOG_DIGEST, R06_PREINITIAL_FORWARD,
        R06_PREINITIAL_READ, R06_PREINITIAL_REVERSE,
        _r06_absent, r06_program,
    )

    with _admin("postgres") as admin:
        _prove_isolated_cluster(admin)
    paths = (R06_PREINITIAL_FORWARD, R06_PREINITIAL_REVERSE) if preinitial else (
        R06_FORWARD, R06_REVERSE,
    )
    forward, reverse = ((root / p).read_bytes() for p in paths)
    read_sql = R06_PREINITIAL_READ if preinitial else R06_READ
    catalog_sql = R06_PREINITIAL_CATALOG_DIGEST if preinitial else R06_CATALOG_DIGEST
    prefix = "R06_PREINITIAL_SCHEMA_" if preinitial else "R06_DIRECTED_SCHEMA_"

    def read(admin):
        admin.execute("SET search_path=pg_catalog")
        row = admin.execute(read_sql).fetchone()[0]
        if len(row["parents"]) != 2:
            raise C2Blocked("FULL_SCHEMA_R06_PARENT_SCOPE")
        return row

    def apply(admin, source, expected, *, reversing):
        admin.execute(r06_program(source, expected, reverse=reversing, production=False,
                                  preinitial=preinitial), prepare=False)

    def reject(admin, source, expected, *, reversing, reason, production=False):
        sql = r06_program(source, expected, reverse=reversing, production=production,
                          preinitial=preinitial)
        try:
            admin.execute(sql, prepare=False)
        except psycopg.errors.RaiseException as exc:
            admin.execute("ROLLBACK")
            if reason not in str(exc):
                raise C2Blocked("FULL_SCHEMA_R06_WRONG_REFUSAL") from None
        else:
            raise C2Blocked("FULL_SCHEMA_R06_UNSAFE_PROGRAM")

    with _admin(_TEST_DB) as admin:
        if preinitial:
            admin.execute((root / R06_FORWARD).read_bytes(), prepare=False)
        before = read(admin)
        if not _r06_absent(before):
            raise C2Blocked("FULL_SCHEMA_R06_NOT_ABSENT")
        # Discover the exact intended catalog from the original unmodified
        # reviewed forward SQL, then prove the production guard and roundtrip.
        admin.execute(forward, prepare=False)
        installed = read(admin)
        expected = installed["catalog_sha256"]
        if admin.execute(catalog_sql).fetchone()[0] != expected:
            raise C2Blocked("FULL_SCHEMA_R06_DIGEST_MISMATCH")
        effective = dict(installed["catalog"]["effective"])
        if effective != {
            "SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False,
            "TRUNCATE": False, "REFERENCES": False, "TRIGGER": False,
        }:
            raise C2Blocked("FULL_SCHEMA_R06_ACL")
        wrong = "0" * 64 if expected != "0" * 64 else "1" * 64
        reject(admin, reverse, expected, reversing=True, production=True,
               reason="COMPONENT_REGISTRY_SCHEMA_DB_ACTOR")
        reject(admin, reverse, wrong, reversing=True,
               reason=prefix + "CATALOG_DRIFT")
        if read(admin) != installed:
            raise C2Blocked("FULL_SCHEMA_R06_REVERSE_REFUSAL_DRIFT")
        apply(admin, reverse, expected, reversing=True)
        if read(admin) != before:
            raise C2Blocked("FULL_SCHEMA_R06_REVERSE_READBACK")
        reject(admin, forward, wrong, reversing=False,
               reason=prefix + "CATALOG_DRIFT")
        if read(admin) != before:
            raise C2Blocked("FULL_SCHEMA_R06_FORWARD_REFUSAL_DRIFT")
        apply(admin, forward, expected, reversing=False)
        if read(admin) != installed:
            raise C2Blocked("FULL_SCHEMA_R06_REAPPLY_READBACK")

        body = r06_program(reverse, expected, reverse=True, production=False,
                           preinitial=preinitial).decode()
        body = body.removeprefix("BEGIN;\n").removesuffix("COMMIT;\n")
        table = ("strategy_entry.p90_r06_preinitial_cursor_transfers" if preinitial else
                 "strategy_entry.p90_r06_directed_cursor_transfers")
        for statement in (
            "ALTER TABLE " + table + " ADD COLUMN unexpected_guard text",
            "GRANT DELETE ON " + table + " TO cripta",
            "CREATE INDEX unexpected_r06_guard ON " + table + "(source_session_id)",
        ):
            with admin.transaction(force_rollback=True):
                admin.execute(statement)
                try:
                    with admin.transaction():
                        admin.execute(body, prepare=False)
                except psycopg.errors.RaiseException as exc:
                    if prefix + "CATALOG_DRIFT" not in str(exc):
                        raise C2Blocked("FULL_SCHEMA_R06_WRONG_DRIFT_REFUSAL") from None
                else:
                    raise C2Blocked("FULL_SCHEMA_R06_DRIFT_NOT_REJECTED")
        with admin.transaction(force_rollback=True):
            admin.execute("CREATE VIEW public.r06_reverse_guard AS SELECT direction FROM " + table)
            try:
                with admin.transaction():
                    admin.execute(body, prepare=False)
            except psycopg.errors.DependentObjectsStillExist:
                pass
            else:
                raise C2Blocked("FULL_SCHEMA_R06_DEPENDENCY_NOT_REJECTED")
        with admin.transaction(force_rollback=True):
            admin.execute(
                "INSERT INTO analytics.native_public_trade_source_sessions "
                "(source_session_id,market_source_id,producer_release_commit,state,subscribed_at) "
                "VALUES (%s,'C2-R06-SCHEMA',%s,'GAP',clock_timestamp())",
                ("f" * 32, "a" * 40),
            )
            columns = ("previous_manifest_sha256,target_manifest_sha256,observation_sha256,"
                       "prepare_receipt_sha256" if preinitial else
                       "previous_generation,target_generation,previous_receipt_sha256,"
                       "target_receipt_sha256")
            prior, target = ("4"*64, "5"*64) if preinitial else ("test-old", "test-new")
            admin.execute(
                "INSERT INTO " + table + " (request_sha256,direction," + columns +
                ",previous_release,target_release,source_session_id,producer_release_commit,"
                "before_cursors) VALUES (%s,'FORWARD',%s,%s,%s,%s,%s,%s,%s,%s,'[{},{}]')",
                ("1"*64, prior, target, "2"*64, "3"*64, "a"*40, "b"*40, "f"*32, "a"*40),
            )
            try:
                with admin.transaction():
                    admin.execute(body, prepare=False)
            except psycopg.errors.RaiseException as exc:
                if prefix + "NOT_EMPTY" not in str(exc):
                    raise C2Blocked("FULL_SCHEMA_R06_WRONG_NONEMPTY_REFUSAL") from None
            else:
                raise C2Blocked("FULL_SCHEMA_R06_NONEMPTY_REVERSE")
            if admin.execute("SELECT count(*) FROM " + table).fetchone() != (1,):
                raise C2Blocked("FULL_SCHEMA_R06_RECEIPT_LOST")
        if read(admin) != installed:
            raise C2Blocked("FULL_SCHEMA_R06_NEGATIVE_CASE_DRIFT")
        # Leave the isolated DB in its initial schema for other C2 checks.
        apply(admin, reverse, expected, reversing=True)
        if read(admin) != before:
            raise C2Blocked("FULL_SCHEMA_R06_PRESERVATION_DRIFT")
        if preinitial:
            admin.execute((root / R06_REVERSE).read_bytes(), prepare=False)

    profile = "r06_preinitial_schema" if preinitial else "r06_schema"
    manifest[profile + "_roundtrip"] = "PASS"
    manifest[profile + "_negative_cases"] = "PASS"
    manifest[profile + "_preservation"] = "PASS"
    manifest[profile + "_catalog_sha256"] = expected
    print("C2_" + prefix + "ROUNDTRIP=PASS catalog=" + expected, flush=True)


def _check_real_schema(root: Path, manifest: dict):
    with _admin(_TEST_DB) as admin:
        for target in (
            "runtime.position_ownership", "runtime.trade_commands",
            "strategy_exit.exit_observations", "strategy_exit.exit_decisions",
            "strategy_exit.execution_requests", "strategy_exit.execution_dispatches",
            "analytics.native_public_trade_source_sessions",
            "analytics.market_publications", "analytics.public_market_source_seconds",
        ):
            if admin.execute("SELECT to_regclass(%s)", (target,)).fetchone()[0] is None:
                raise C2Blocked("FULL_SCHEMA_REQUIRED_TABLE_MISSING:" + target)
        row = admin.execute(
            """SELECT count(*) FROM pg_class c JOIN pg_namespace n
                   ON n.oid=c.relnamespace
                WHERE n.nspname IN ('runtime','strategy_exit','analytics','identity')
                  AND c.relkind IN ('r','p')"""
        ).fetchone()[0]
        manifest["actual_tables"] = row
        if row < 35:
            raise C2Blocked("FULL_SCHEMA_TABLE_COVERAGE_TOO_SMALL")
        # Original runtime SQL exact string, no copied or normalized fake.
        file = root / "operations/connectivity/private_runtime.py"
        tree = ast.parse(file.read_text(encoding="utf-8"))
        matches = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "resolve_prestart_entry_commands"
        ]
        if len(matches) != 1:
            raise C2Blocked("FULL_SCHEMA_PRIVATE_PRESTART_OWNER_NOT_FOUND")
        statements = [
            node.value for node in ast.walk(matches[0])
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "JOIN strategy_exit.exit_observations o" in node.value
        ]
        if len(statements) != 1:
            raise C2Blocked("FULL_SCHEMA_PRIVATE_PRESTART_SQL_AMBIGUOUS")
        original_sql = statements[0]
        with admin.transaction():
            admin.execute("SET LOCAL ROLE cripta")
            if admin.execute(
                original_sql,
                ("synthetic-entry-never-present", "synthetic-account-never-present"),
            ).fetchone() is not None:
                raise C2Blocked("FULL_SCHEMA_ORIGINAL_PRESTART_NONEMPTY")
        manifest["prestart_actual_code_sql"] = "PASS"

    # Do not assert this is production effective ACL: these grants come from
    # the exact CI migration suite as an independently reproduced schema.
    with psycopg.connect(
        host=str(_ROOT / "socket"), port=6546,
        dbname=_TEST_DB, user="cripta", connect_timeout=3,
    ) as c:
        if c.execute("SELECT current_user,current_database()").fetchone() != (
            "cripta", _TEST_DB
        ):
            raise C2Blocked("FULL_SCHEMA_RUNTIME_ROLE_IDENTITY")
        for target in (
            "runtime.position_ownership", "runtime.trade_commands",
            "strategy_exit.exit_decisions", "analytics.market_publications",
        ):
            if not c.execute(
                "SELECT has_table_privilege(current_user,%s,'SELECT')",
                (target,),
            ).fetchone()[0]:
                raise C2Blocked("FULL_SCHEMA_RUNTIME_READ_GRANT_MISSING")
    manifest["schema_subset_read_smoke"] = "PASS"


def run_full_schema(
    code_root: Path, commit: str, *, stage: bool = False,
    candidate_archive: bool = False,
) -> bool:
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:10]
    manifest: dict = {
        "run_id": run_id, "candidate_commit": commit, "state": "UNKNOWN",
        "scope": _SCOPE, "schema_source": _WORKFLOW,
        "stage_worktree": stage, "candidate_archive": candidate_archive,
        "production_database": False, "exchange_mutation": False,
        "started_utc": datetime.now(UTC).isoformat(),
    }
    previous_mask = os.umask(0o077)
    try:
        if os.geteuid() != 107:
            raise C2Blocked("FULL_SCHEMA_UNIX_ACTOR_NOT_CRIPTA")
        _preflight_code(
            code_root, commit, stage=stage, candidate_archive=candidate_archive,
        )
        _test_cluster_dirs()
        _check_pg16()
        with (_ROOT / ".c2.lock").open("a+") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise C2Blocked("FULL_SCHEMA_CONCURRENT_TESTENV") from exc
            _start_cluster()
            try:
                _create_db_and_role()
                _bootstrap(code_root, manifest)
                # The management-schema receipt is admitted only from the
                # exact offline candidate archive. Legacy installed-release
                # C2 callers keep the real SQL checks without adding test files
                # to the production runtime package.
                if candidate_archive:
                    suite = unittest.defaultTestLoader.discover(
                        str(code_root / "tests"), pattern="test_component_registry_schema.py",
                    )
                    if suite.countTestCases() != 27:
                        raise C2Blocked("FULL_SCHEMA_REGISTRY_CONTROLLER_TEST_INVENTORY")
                    result = unittest.TextTestRunner(verbosity=2).run(suite)
                    if not result.wasSuccessful() or result.testsRun != 27:
                        raise C2Blocked("FULL_SCHEMA_REGISTRY_CONTROLLER_TESTS")
                    manifest["registry_schema_controller_tests"] = "8/8 PASS"
                    manifest["r06_schema_controller_tests"] = "9/9 PASS"
                    manifest["r06_preinitial_schema_controller_tests"] = "10/10 PASS"
                _check_empty_registry_roundtrip(code_root, manifest)
                if candidate_archive:
                    _check_r06_schema_roundtrip(code_root, manifest)
                    _check_r06_schema_roundtrip(code_root, manifest, preinitial=True)
                _check_real_schema(code_root, manifest)
                manifest["state"] = "PASS"
                print(
                    "C2_FULL_SCHEMA_CI_67=PASS tables="
                    + str(manifest["actual_tables"]), flush=True,
                )
            finally:
                try:
                    with _admin("postgres") as c:
                        _prove_isolated_cluster(c)
                        c.execute(
                            "DROP DATABASE IF EXISTS cripta_integration WITH (FORCE)"
                        )
                finally:
                    r = subprocess.run(
                        [str(_PG_BIN / "pg_ctl"), "-D", str(_ROOT / "cluster"),
                         "-m", "fast", "-w", "-t", "25", "stop"],
                        capture_output=True, timeout=35, check=False,
                    )
                    manifest["cluster_stopped"] = (
                        r.returncode == 0
                        and _pgctl_status(_ROOT / "cluster") == 3
                    )
                    if not manifest["cluster_stopped"]:
                        raise C2Blocked("FULL_SCHEMA_CLUSTER_STOP_UNVERIFIED")
    except Exception as exc:
        manifest["state"] = "FAIL"
        manifest["reason"] = (
            str(exc) if isinstance(exc, C2Blocked)
            else "FULL_SCHEMA_UNCLASSIFIED_" + type(exc).__name__
        )
        print("C2_FULL_SCHEMA_CI_67=FAIL:" + manifest["reason"], flush=True)
        return False
    finally:
        manifest["finished_utc"] = datetime.now(UTC).isoformat()
        if (_ROOT / "runs").is_dir():
            target = _ROOT / "runs" / (run_id + ".json")
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True))
            os.replace(tmp, target)
            print("C2_FULL_SCHEMA_MANIFEST=" + str(target), flush=True)
        os.umask(previous_mask)
    return manifest["state"] == "PASS"


def main(argv=None):
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stage-worktree", action="store_true")
    mode.add_argument("--candidate-archive", action="store_true")
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args(argv)
    root = (
        _STAGE if args.stage_worktree
        else (_ARCHIVES if args.candidate_archive else _RELEASES)
        / args.expected_commit
    )
    return 0 if run_full_schema(
        root, args.expected_commit,
        stage=args.stage_worktree,
        candidate_archive=args.candidate_archive,
    ) else 2


if __name__ == "__main__":
    raise SystemExit(main())

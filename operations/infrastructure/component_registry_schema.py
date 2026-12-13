"""Initial empty registry DDL, fixed operation of the permanent release owner.

No CLI, caller-selected SQL/DB, service lifecycle, activation or backfill.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

FORWARD = "operations/sql/20261205_directed_component_registry_expand.sql"
REVERSE = "operations/sql/rollback/20261205_directed_component_registry_expand.sql"
MODULE = "operations/infrastructure/component_registry_schema.py"
REHEARSAL = "operations/infrastructure/p90_causal_fullschema_865.py"
REQUEST = "operations/infrastructure/component_release_request.json"
OPERATIONS = frozenset({"INSTALL_COMPONENT_REGISTRY_SCHEMA", "ROLLBACK_COMPONENT_REGISTRY_SCHEMA"})
_FIELDS = frozenset({
    "schema_version", "operation", "forward_sha256", "reverse_sha256",
    "catalog_sha256", "rehearsal_commit", "rehearsal_run_id", "rehearsal_sha256",
})
_TABLES = (
    "component_release", "component_contract", "deployment_generation",
    "deployment_generation_component", "compatibility_resolution",
    "compatibility_event", "runtime_reader_binding",
)
_ROLES = "('cripta_component_registry_writer','cripta_component_registry_reader')"
_PSQL = (
    "/usr/sbin/runuser", "-u", "postgres", "--", "/usr/lib/postgresql/16/bin/psql",
    "-X", "-w", "-h", "/var/run/postgresql", "-p", "5432", "-U", "postgres",
    "-d", "cripta", "-v", "ON_ERROR_STOP=1", "-qAt", "--file=-",
)
_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PGCONNECT_TIMEOUT": "5",
        "PGAPPNAME": "cripta-component-registry-schema-v1"}


def need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("COMPONENT_REGISTRY_SCHEMA_" + reason)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _hex(value: object, size: int = 64) -> bool:
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{" + str(size) + "}", value) is not None


def parse(raw: bytes) -> dict[str, Any]:
    need(0 < len(raw) <= 4096, "REQUEST_BOUNDS")
    row = json.loads(raw)
    need(isinstance(row, dict) and set(row) == _FIELDS
         and type(row["schema_version"]) is int and row["schema_version"] == 6
         and isinstance(row["operation"], str) and row["operation"] in OPERATIONS
         and all(_hex(row[k]) for k in (
             "forward_sha256", "reverse_sha256", "catalog_sha256", "rehearsal_sha256",
         )) and _hex(row["rehearsal_commit"], 40)
         and isinstance(row["rehearsal_run_id"], str)
         and re.fullmatch(r"[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}", row["rehearsal_run_id"]) is not None,
         "REQUEST")
    return row


# Names rather than cluster-specific OIDs; never read a password into output.
CATALOG = f"""
WITH ns AS (
    SELECT * FROM pg_namespace WHERE nspname='component_registry'
), rr AS (
    SELECT * FROM pg_authid WHERE rolname IN {_ROLES}
), cls AS (
    SELECT c.* FROM pg_class c JOIN ns ON c.relnamespace=ns.oid
), readers AS (
    SELECT oid,rolname FROM pg_roles
    WHERE rolname IN ('cripta','cripta_component_registry_writer','cripta_component_registry_reader')
)
SELECT jsonb_build_object(
 'schema',(SELECT jsonb_build_array(nspname,pg_get_userbyid(nspowner),nspacl::text) FROM ns),
 'roles',coalesce((SELECT jsonb_agg(jsonb_build_array(
    rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,
    rolreplication,rolconnlimit,rolvaliduntil,rolbypassrls,rolpassword IS NULL)
    ORDER BY rolname) FROM rr),'[]'::jsonb),
 'memberships',coalesce((SELECT jsonb_agg(jsonb_build_array(
    pg_get_userbyid(roleid),pg_get_userbyid(member),pg_get_userbyid(grantor),
    admin_option,inherit_option,set_option) ORDER BY roleid,member,grantor)
    FROM pg_auth_members WHERE roleid IN (SELECT oid FROM rr)
       OR member IN (SELECT oid FROM rr)),'[]'::jsonb),
 'settings',coalesce((SELECT jsonb_agg(jsonb_build_array(
    coalesce(d.datname::text,'ALL'),pg_get_userbyid(s.setrole),s.setconfig)
    ORDER BY d.datname,pg_get_userbyid(s.setrole))
    FROM pg_db_role_setting s LEFT JOIN pg_database d ON d.oid=s.setdatabase
    WHERE s.setrole IN (SELECT oid FROM rr)),'[]'::jsonb),
 'default_acl',coalesce((SELECT jsonb_agg(jsonb_build_array(
    pg_get_userbyid(defaclrole),defaclobjtype,defaclacl::text)
    ORDER BY pg_get_userbyid(defaclrole),defaclobjtype)
    FROM pg_default_acl WHERE defaclnamespace IN (SELECT oid FROM ns)
       OR defaclrole IN (SELECT oid FROM rr)),'[]'::jsonb),
 'relations',coalesce((SELECT jsonb_agg(jsonb_build_array(
    relname,relkind,pg_get_userbyid(relowner),relacl::text,reloptions,
    relrowsecurity,relforcerowsecurity,relpersistence,relreplident,
    CASE WHEN relkind='v' THEN pg_get_viewdef(oid,false)
         WHEN relkind='i' THEN pg_get_indexdef(oid) END)
    ORDER BY relname) FROM cls),'[]'::jsonb),
 'columns',coalesce((SELECT jsonb_agg(jsonb_build_array(
    c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),
    a.attnotnull,a.attidentity,a.attgenerated,a.attacl::text,
    pg_get_expr(d.adbin,d.adrelid,false))
    ORDER BY c.relname,a.attnum)
    FROM cls c JOIN pg_attribute a ON a.attrelid=c.oid
    LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
    WHERE a.attnum>0 AND NOT a.attisdropped AND c.relkind IN ('r','v')),'[]'::jsonb),
 'constraints',coalesce((SELECT jsonb_agg(jsonb_build_array(
    c.relname,k.conname,k.contype,k.condeferrable,k.condeferred,k.convalidated,
    pg_get_constraintdef(k.oid,false)) ORDER BY c.relname,k.conname)
    FROM pg_constraint k JOIN cls c ON c.oid=k.conrelid),'[]'::jsonb),
 'indexes',coalesce((SELECT jsonb_agg(jsonb_build_array(
    c.relname,i.indisvalid,i.indisready,i.indislive,i.indisunique)
    ORDER BY c.relname) FROM pg_index i JOIN cls c ON c.oid=i.indexrelid),'[]'::jsonb),
 'functions',coalesce((SELECT jsonb_agg(jsonb_build_array(
    proname,pg_get_function_identity_arguments(p.oid),pg_get_userbyid(proowner),
    proacl::text,prokind,proconfig,CASE WHEN prokind='f' THEN pg_get_functiondef(p.oid) END)
    ORDER BY proname,pg_get_function_identity_arguments(p.oid))
    FROM pg_proc p JOIN ns ON p.pronamespace=ns.oid),'[]'::jsonb),
 'triggers',coalesce((SELECT jsonb_agg(jsonb_build_array(
    c.relname,t.tgname,t.tgenabled,pg_get_triggerdef(t.oid,false))
    ORDER BY c.relname,t.tgname) FROM pg_trigger t JOIN cls c ON c.oid=t.tgrelid
    WHERE NOT t.tgisinternal),'[]'::jsonb),
 'policies',coalesce((SELECT jsonb_agg(jsonb_build_array(
    c.relname,p.polname,p.polcmd,p.polpermissive,
    ARRAY(SELECT CASE WHEN r=0 THEN 'PUBLIC' ELSE pg_get_userbyid(r)::text END
          FROM unnest(p.polroles) r ORDER BY 1),
    pg_get_expr(p.polqual,p.polrelid,false),pg_get_expr(p.polwithcheck,p.polrelid,false))
    ORDER BY c.relname,p.polname) FROM pg_policy p JOIN cls c ON c.oid=p.polrelid),'[]'::jsonb),
 'rules',coalesce((SELECT jsonb_agg(jsonb_build_array(
    c.relname,r.rulename,r.ev_enabled,pg_get_ruledef(r.oid,false))
    ORDER BY c.relname,r.rulename) FROM pg_rewrite r JOIN cls c ON c.oid=r.ev_class),'[]'::jsonb),
 'effective_schema',coalesce((SELECT jsonb_agg(jsonb_build_array(
    r.rolname,has_schema_privilege(r.oid,n.oid,'USAGE'),has_schema_privilege(r.oid,n.oid,'CREATE'))
    ORDER BY r.rolname) FROM readers r CROSS JOIN ns n),'[]'::jsonb),
 'effective_tables',coalesce((SELECT jsonb_agg(jsonb_build_array(
    r.rolname,c.relname,has_table_privilege(r.oid,c.oid,'SELECT'),
    has_table_privilege(r.oid,c.oid,'INSERT'),has_table_privilege(r.oid,c.oid,'UPDATE'),
    has_table_privilege(r.oid,c.oid,'DELETE'),has_table_privilege(r.oid,c.oid,'TRUNCATE'),
    has_table_privilege(r.oid,c.oid,'REFERENCES'),has_table_privilege(r.oid,c.oid,'TRIGGER'))
    ORDER BY r.rolname,c.relname) FROM readers r CROSS JOIN cls c
    WHERE c.relkind IN ('r','v')),'[]'::jsonb),
 'effective_columns',coalesce((SELECT jsonb_agg(jsonb_build_array(
    r.rolname,c.relname,a.attname,has_column_privilege(r.oid,c.oid,a.attnum,'SELECT'),
    has_column_privilege(r.oid,c.oid,a.attnum,'INSERT'),
    has_column_privilege(r.oid,c.oid,a.attnum,'UPDATE'),
    has_column_privilege(r.oid,c.oid,a.attnum,'REFERENCES'))
    ORDER BY r.rolname,c.relname,a.attnum)
    FROM readers r CROSS JOIN cls c JOIN pg_attribute a ON a.attrelid=c.oid
    WHERE c.relkind IN ('r','v') AND a.attnum>0 AND NOT a.attisdropped),'[]'::jsonb),
 'effective_functions',coalesce((SELECT jsonb_agg(jsonb_build_array(
    r.rolname,p.proname,pg_get_function_identity_arguments(p.oid),
    has_function_privilege(r.oid,p.oid,'EXECUTE'))
    ORDER BY r.rolname,p.proname,pg_get_function_identity_arguments(p.oid))
    FROM readers r CROSS JOIN pg_proc p JOIN ns ON p.pronamespace=ns.oid),'[]'::jsonb),
 'types',coalesce((SELECT jsonb_agg(jsonb_build_array(
    typname,typtype,typcategory,pg_get_userbyid(typowner),typacl::text)
    ORDER BY typname) FROM pg_type t JOIN ns ON t.typnamespace=ns.oid),'[]'::jsonb)
) AS catalog
"""
CATALOG_DIGEST = "SELECT encode(sha256(convert_to(catalog::text,'UTF8')),'hex') FROM (" + CATALOG + ") q"
_ABSENT = f"""
DO $absence$ BEGIN
 IF to_regnamespace('component_registry') IS NOT NULL
    OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN {_ROLES}) THEN
  RAISE EXCEPTION 'COMPONENT_REGISTRY_SCHEMA_NOT_ABSENT';
 END IF;
END $absence$;
"""
_EMPTY_CONDITION = " OR ".join("EXISTS (SELECT 1 FROM component_registry." + t + ")" for t in _TABLES)
_EMPTY = ("DO $empty_registry$ BEGIN IF " + _EMPTY_CONDITION
          + " THEN RAISE EXCEPTION 'COMPONENT_REGISTRY_SCHEMA_NOT_EMPTY'; END IF; END $empty_registry$;\n")
_PRODUCTION = """
DO $actor$ BEGIN
 IF current_database()<>'cripta' OR current_user<>'postgres' OR session_user<>'postgres'
    OR NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
    OR inet_server_addr() IS NOT NULL OR pg_is_in_recovery()
    OR current_setting('port')<>'5432'
    OR current_setting('data_directory')<>'/var/lib/postgresql/16/main'
    OR current_setting('server_version_num')::int NOT BETWEEN 160000 AND 169999
    OR EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid<>pg_backend_pid()
               AND application_name='cripta-component-registry-schema-v1') THEN
  RAISE EXCEPTION 'COMPONENT_REGISTRY_SCHEMA_DB_ACTOR';
 END IF;
END $actor$;
"""
_SETUP = ("SET LOCAL lock_timeout='3s';\nSET LOCAL statement_timeout='20s';\n"
          "SET LOCAL search_path=pg_catalog;\n")


def assert_catalog(expected: str) -> str:
    need(_hex(expected), "CATALOG_DIGEST")
    return ("DO $catalog_guard$ BEGIN IF (" + CATALOG_DIGEST + ") IS DISTINCT FROM '"
            + expected + "' THEN RAISE EXCEPTION 'COMPONENT_REGISTRY_SCHEMA_CATALOG_DRIFT'; "
            "END IF; END $catalog_guard$;\n")


def _body(source: bytes) -> str:
    need(0 < len(source) <= 128 * 1024, "SQL_BOUNDS")
    before, sep, rest = source.decode("utf-8").partition("BEGIN;\n")
    body, end, tail = rest.rpartition("COMMIT;")
    need(bool(sep and end and not tail.strip())
         and all(not line.strip() or line.startswith("--") for line in before.splitlines()),
         "SQL_ENVELOPE")
    return body


def program(source: bytes, expected: str, *, reverse: bool, production: bool) -> bytes:
    """A guard failure aborts the DDL transaction before COMMIT."""
    exact = assert_catalog(expected)
    pre, post = (exact + _EMPTY, _ABSENT) if reverse else (_ABSENT, exact + _EMPTY)
    return ("BEGIN;\n" + _SETUP + (_PRODUCTION if production else "")
            + pre + _body(source) + post + "COMMIT;\n").encode("utf-8")


_FINANCIAL = """
jsonb_build_object(
 'gates',(SELECT jsonb_agg(jsonb_build_array(mode,enabled) ORDER BY mode) FROM control.execution_gates),
 'permissions',(SELECT encode(sha256(convert_to(coalesce(jsonb_agg(to_jsonb(p)
    ORDER BY to_jsonb(p)::text)::text,'[]'),'UTF8')),'hex')
    FROM strategy_entry.execution_permissions p WHERE enabled),
 'arms',(SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'),
 'account_arms',(SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE')
)
"""
_READ = ("SELECT jsonb_build_object('catalog',catalog,'catalog_sha256',"
         "encode(sha256(convert_to(catalog::text,'UTF8')),'hex'),'financial',"
         + _FINANCIAL + ") FROM (" + CATALOG + ") q;\n")


def _psql(sql: bytes, adapter: Any) -> bytes:
    adapter._require_ws_migration_capabilities()
    result = subprocess.run(
        _PSQL, input=sql, capture_output=True, check=False, timeout=45, cwd="/", env=_ENV,
    )
    need(result.returncode == 0, "SQL_CLIENT_FAILED")
    need(len(result.stdout) <= 256 * 1024, "SQL_OUTPUT_BOUNDS")
    return result.stdout


def verify_preinitial_empty(adapter: Any) -> None:
    """Read-only DB fence for the two preinitial component prerequisites."""
    raw = _psql(("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + _SETUP
                 + _PRODUCTION + _EMPTY + "SELECT 1;\nCOMMIT;\n").encode("utf-8"), adapter)
    need(raw.strip() == b"1", "PREINITIAL_EMPTY_READBACK")


def _snapshot(adapter: Any, expected: str) -> dict[str, Any]:
    need(_hex(expected), "CATALOG_DIGEST")
    check_empty = ("DO $empty_if_exact$ BEGIN IF (" + CATALOG_DIGEST + ") = '"
                   + expected + "' THEN IF " + _EMPTY_CONDITION
                   + " THEN RAISE EXCEPTION 'COMPONENT_REGISTRY_SCHEMA_NOT_EMPTY'; "
                   "END IF; END IF; END $empty_if_exact$;\n")
    raw = _psql(("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + _SETUP
                 + _PRODUCTION + check_empty + _READ + "COMMIT;\n").encode("utf-8"), adapter)
    row = json.loads(raw)
    need(isinstance(row, dict) and _hex(row.get("catalog_sha256"))
         and isinstance(row.get("catalog"), dict) and isinstance(row.get("financial"), dict),
         "READBACK")
    return row


def _absent(row: dict[str, Any]) -> bool:
    cat = row["catalog"]
    required = {"schema", "roles", "memberships", "settings", "default_acl", "relations",
                "columns", "constraints", "indexes", "functions", "triggers", "types",
                "policies", "rules", "effective_schema", "effective_tables",
                "effective_columns", "effective_functions"}
    return (set(cat) == required and cat["schema"] is None
            and all(v == [] for k, v in cat.items() if k != "schema"))


def _reviewed_bytes(plan: dict[str, Any], reviewed_main: str, git_bytes: Any) -> tuple[bytes, bytes]:
    forward, reverse = (git_bytes("show", reviewed_main + ":" + p) for p in (FORWARD, REVERSE))
    need(digest(forward) == plan["forward_sha256"] and digest(reverse) == plan["reverse_sha256"],
         "SQL_SOURCE_DRIFT")
    candidate = plan["rehearsal_commit"]
    git_bytes("merge-base", "--is-ancestor", candidate, reviewed_main)
    for path in (FORWARD, REVERSE, MODULE, REHEARSAL):
        need(git_bytes("show", candidate + ":" + path)
             == git_bytes("show", reviewed_main + ":" + path), "REHEARSAL_SOURCE_DRIFT")
    receipt = Path("/data/cripta/research/testenvs/p90_causal_pg16/runs") / (
        plan["rehearsal_run_id"] + ".json"
    )
    info = receipt.lstat()
    need(receipt.resolve() == receipt and stat.S_ISREG(info.st_mode)
         and info.st_uid == 107 and info.st_nlink == 1 and 0 < info.st_size <= 65536
         and not info.st_mode & 0o022, "REHEARSAL_RECEIPT_PATH")
    raw = receipt.read_bytes()
    need(digest(raw) == plan["rehearsal_sha256"], "REHEARSAL_RECEIPT_DIGEST")
    row = json.loads(raw)
    need(row.get("candidate_commit") == candidate and row.get("state") == "PASS"
         and row.get("cluster_stopped") is True and row.get("production_database") is False
         and row.get("exchange_mutation") is False and row.get("candidate_archive") is True
         and row.get("registry_schema_roundtrip") == "PASS"
         and row.get("registry_reverse_nonempty") == "PASS"
         and row.get("registry_schema_catalog_guard") == "PASS"
         and row.get("registry_schema_controller_tests") == "8/8 PASS"
         and row.get("registry_schema_negative_cases") == "PASS"
         and row.get("registry_schema_financial_preserved") == "PASS"
         and row.get("registry_schema_catalog_sha256") == plan["catalog_sha256"],
         "REHEARSAL_RECEIPT_STATE")
    return forward, reverse


def _neighbors(adapter: Any, host: Any) -> dict[str, Any]:
    units = sorted(unit for _, members in adapter.registered_component_scope().values()
                   for unit in members)
    need(len(units) == 24 and len(set(units)) == 24, "NEIGHBOR_SCOPE")
    return {unit: host._neighbor_unit(unit) for unit in units}


def _identity(plan: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in plan.items() if k != "operation"}


def _terminal(phase: str) -> str:
    if phase in ("APPLIED", "APPLIED_RECONCILED"):
        return "COMPONENT_REGISTRY_SCHEMA_ACCEPTED"
    if phase in ("ROLLED_BACK", "ROLLED_BACK_RECONCILED"):
        return "COMPONENT_REGISTRY_SCHEMA_ROLLED_BACK"
    raise RuntimeError("COMPONENT_REGISTRY_SCHEMA_NO_TERMINAL_ACCEPTANCE")



# Fixed additive R06 prerequisite profile. No caller-selected SQL, table,
# catalog query, journal name, database, or execution actor.
R06_FORWARD = "operations/sql/20261211_r06_directed_cursor_transfer.sql"
R06_REVERSE = "operations/sql/rollback/20261211_r06_directed_cursor_transfer.sql"
R06_OPERATIONS = frozenset({"INSTALL_R06_DIRECTED_SCHEMA", "ROLLBACK_R06_DIRECTED_SCHEMA"})
R06_PREINITIAL_FORWARD = "operations/sql/20261213_r06_preinitial_cursor_transfer.sql"
R06_PREINITIAL_REVERSE = "operations/sql/rollback/20261213_r06_preinitial_cursor_transfer.sql"
R06_PREINITIAL_OPERATIONS = frozenset({
    "INSTALL_R06_PREINITIAL_SCHEMA", "ROLLBACK_R06_PREINITIAL_SCHEMA",
})
_R06_PREINITIAL_STEM = "r06-preinitial-schema-v1"
_R06_TABLE = "strategy_entry.p90_r06_directed_cursor_transfers"
_R06_STEM = "r06-directed-schema-v1"
_R06_LOCK = "LOCK TABLE " + _R06_TABLE + " IN ACCESS EXCLUSIVE MODE;\n"
R06_CATALOG = """
WITH target AS (
    SELECT c.* FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='strategy_entry' AND c.relname='p90_r06_directed_cursor_transfers'
)
SELECT jsonb_build_object(
 'relation',(SELECT jsonb_build_array(relkind,pg_get_userbyid(relowner),
    relacl::text,reloptions,relrowsecurity,relforcerowsecurity,relpersistence,
    relreplident,relispartition,(SELECT amname FROM pg_am WHERE oid=relam)) FROM target),
 'columns',coalesce((SELECT jsonb_agg(jsonb_build_array(
    a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
    a.attidentity,a.attgenerated,a.attacl::text,a.attcollation::regcollation::text,
    pg_get_expr(d.adbin,d.adrelid,false)) ORDER BY a.attnum)
    FROM target c JOIN pg_attribute a ON a.attrelid=c.oid
    LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
    WHERE a.attnum>0 AND NOT a.attisdropped),'[]'::jsonb),
 'constraints',coalesce((SELECT jsonb_agg(jsonb_build_array(
    k.conname,k.contype,k.condeferrable,k.condeferred,k.convalidated,
    pg_get_constraintdef(k.oid,false)) ORDER BY k.conname)
    FROM target c JOIN pg_constraint k ON k.conrelid=c.oid),'[]'::jsonb),
 'indexes',coalesce((SELECT jsonb_agg(jsonb_build_array(
    i.relname,pg_get_indexdef(i.oid),x.indisvalid,x.indisready,x.indislive,
    x.indisunique,pg_get_userbyid(i.relowner),i.reloptions) ORDER BY i.relname)
    FROM target c JOIN pg_index x ON x.indrelid=c.oid
    JOIN pg_class i ON i.oid=x.indexrelid),'[]'::jsonb),
 'triggers',coalesce((SELECT jsonb_agg(jsonb_build_array(
    t.tgname,t.tgenabled,pg_get_triggerdef(t.oid,false)) ORDER BY t.tgname)
    FROM target c JOIN pg_trigger t ON t.tgrelid=c.oid WHERE NOT t.tgisinternal),'[]'::jsonb),
 'policies',coalesce((SELECT jsonb_agg(jsonb_build_array(
    p.polname,p.polcmd,p.polpermissive,
    ARRAY(SELECT CASE WHEN r=0 THEN 'PUBLIC' ELSE pg_get_userbyid(r)::text END
          FROM unnest(p.polroles) r ORDER BY 1),
    pg_get_expr(p.polqual,p.polrelid,false),pg_get_expr(p.polwithcheck,p.polrelid,false))
    ORDER BY p.polname) FROM target c JOIN pg_policy p ON p.polrelid=c.oid),'[]'::jsonb),
 'rules',coalesce((SELECT jsonb_agg(jsonb_build_array(
    r.rulename,r.ev_enabled,pg_get_ruledef(r.oid,false)) ORDER BY r.rulename)
    FROM target c JOIN pg_rewrite r ON r.ev_class=c.oid),'[]'::jsonb),
 'effective',coalesce((SELECT jsonb_agg(jsonb_build_array(
    v.privilege,has_table_privilege('cripta',c.oid,v.privilege)) ORDER BY v.privilege)
    FROM target c CROSS JOIN (VALUES ('SELECT'),('INSERT'),('UPDATE'),('DELETE'),
    ('TRUNCATE'),('REFERENCES'),('TRIGGER')) v(privilege)),'[]'::jsonb),
 'inheritance',coalesce((SELECT jsonb_agg(jsonb_build_array(
    inhrelid::regclass::text,inhparent::regclass::text) ORDER BY inhrelid,inhparent)
    FROM target c JOIN pg_inherits i ON i.inhrelid=c.oid OR i.inhparent=c.oid),'[]'::jsonb)
) AS catalog
"""
R06_CATALOG_DIGEST = (
    "SELECT encode(sha256(convert_to(catalog::text,'UTF8')),'hex') FROM (" + R06_CATALOG + ") q"
)
_R06_ABSENT = """
DO $r06_absent$ BEGIN
 IF to_regclass('strategy_entry.p90_r06_directed_cursor_transfers') IS NOT NULL THEN
  RAISE EXCEPTION 'R06_DIRECTED_SCHEMA_NOT_ABSENT';
 END IF;
END $r06_absent$;
"""
_R06_EMPTY = ("DO $r06_empty$ BEGIN IF EXISTS (SELECT 1 FROM " + _R06_TABLE
              + ") THEN RAISE EXCEPTION 'R06_DIRECTED_SCHEMA_NOT_EMPTY'; "
              "END IF; END $r06_empty$;\n")
_R06_PARENTS = """
(SELECT jsonb_agg(jsonb_build_array(n.nspname,c.relname,c.oid,
  pg_get_userbyid(c.relowner),c.relacl::text,
  (SELECT jsonb_agg(pg_get_constraintdef(k.oid,false) ORDER BY k.conname)
   FROM pg_constraint k WHERE k.conrelid=c.oid))
  ORDER BY n.nspname,c.relname)
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE (n.nspname,c.relname) IN (('strategy_entry','p90_scoped_native_consumer_checkpoints'),
      ('analytics','native_public_trade_source_sessions')))
"""
R06_READ = ("SELECT jsonb_build_object('catalog',catalog,'catalog_sha256',"
            "encode(sha256(convert_to(catalog::text,'UTF8')),'hex'),'financial',"
            + _FINANCIAL + ",'parents'," + _R06_PARENTS + ") FROM (" + R06_CATALOG + ") q;\n")


# Fixed second additive audit profile, never a caller-provided relation name.
def _preinitial_sql(sql: str) -> str:
    return sql.replace("p90_r06_directed_cursor_transfers",
                       "p90_r06_preinitial_cursor_transfers").replace(
                           "R06_DIRECTED_SCHEMA_", "R06_PREINITIAL_SCHEMA_")


R06_PREINITIAL_CATALOG = _preinitial_sql(R06_CATALOG)
R06_PREINITIAL_CATALOG_DIGEST = _preinitial_sql(R06_CATALOG_DIGEST)
_R06_PREINITIAL_LOCK = _preinitial_sql(_R06_LOCK)
_R06_PREINITIAL_ABSENT = _preinitial_sql(_R06_ABSENT)
_R06_PREINITIAL_EMPTY = _preinitial_sql(_R06_EMPTY)
_R06_DIRECTED_PRESERVE = (
    "jsonb_build_object('catalog',(" + R06_CATALOG_DIGEST + "),"
    "'rows',(SELECT encode(sha256(convert_to(coalesce(jsonb_agg(to_jsonb(d) "
    "ORDER BY request_sha256,direction)::text,'[]'),'UTF8')),'hex') FROM "
    + _R06_TABLE + " d))"
)
R06_PREINITIAL_READ = ("SELECT jsonb_build_object('catalog',catalog,'catalog_sha256',"
    "encode(sha256(convert_to(catalog::text,'UTF8')),'hex'),'financial',"
    + _FINANCIAL + ",'parents'," + _R06_PARENTS + ",'directed_audit',"
    + _R06_DIRECTED_PRESERVE + ") FROM (" + R06_PREINITIAL_CATALOG + ") q;\n")


def _r06_parse(raw: bytes) -> dict[str, Any]:
    need(0 < len(raw) <= 4096, "R06_REQUEST_BOUNDS")
    row = json.loads(raw)
    need(isinstance(row, dict) and isinstance(row.get("operation"), str)
         and row["operation"] in R06_OPERATIONS | R06_PREINITIAL_OPERATIONS, "R06_OPERATION")
    # Apply the same strict request field/type/hash validation; preserve the
    # real operation in the returned plan and its independently pinned bytes.
    parse(canonical({**row, "operation": "INSTALL_COMPONENT_REGISTRY_SCHEMA"}))
    return row


def r06_program(source: bytes, expected: str, *, reverse: bool, production: bool,
                preinitial: bool = False) -> bytes:
    need(_hex(expected), "R06_CATALOG_DIGEST")
    exact = ("DO $r06_catalog$ BEGIN IF (" + R06_CATALOG_DIGEST + ") IS DISTINCT FROM '"
             + expected + "' THEN RAISE EXCEPTION 'R06_DIRECTED_SCHEMA_CATALOG_DRIFT'; "
             "END IF; END $r06_catalog$;\n")
    lock, empty, absent = _R06_LOCK, _R06_EMPTY, _R06_ABSENT
    if preinitial:
        exact = _preinitial_sql(exact)
        lock, empty, absent = _R06_PREINITIAL_LOCK, _R06_PREINITIAL_EMPTY, _R06_PREINITIAL_ABSENT
    pre, post = (lock + exact + empty, absent) if reverse else (absent, exact + empty)
    return ("BEGIN;\n" + _SETUP + (_PRODUCTION if production else "")
            + pre + _body(source) + post + "COMMIT;\n").encode("utf-8")


def _r06_snapshot(adapter: Any, expected: str, *, preinitial: bool = False) -> dict[str, Any]:
    need(_hex(expected), "R06_CATALOG_DIGEST")
    empty = ("DO $r06_if_exact$ BEGIN IF (" + R06_CATALOG_DIGEST + ") = '"
             + expected + "' THEN IF EXISTS (SELECT 1 FROM " + _R06_TABLE
             + ") THEN RAISE EXCEPTION 'R06_DIRECTED_SCHEMA_NOT_EMPTY'; "
             "END IF; END IF; END $r06_if_exact$;\n")
    read = R06_READ
    if preinitial:
        empty, read = _preinitial_sql(empty), R06_PREINITIAL_READ
    raw = _psql(("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + _SETUP
                 + _PRODUCTION + empty + read + "COMMIT;\n").encode("utf-8"), adapter)
    row = json.loads(raw)
    need(isinstance(row, dict) and _hex(row.get("catalog_sha256"))
         and isinstance(row.get("catalog"), dict) and isinstance(row.get("financial"), dict)
         and isinstance(row.get("parents"), list) and len(row["parents"]) == 2, "R06_READBACK")
    if preinitial:
        audit = row.get("directed_audit")
        need(isinstance(audit, dict) and set(audit) == {"catalog", "rows"}
             and all(_hex(v) for v in audit.values()), "R06_PREINITIAL_DIRECTED_AUDIT")
    return row


def _r06_absent(row: dict[str, Any]) -> bool:
    cat = row["catalog"]
    return (set(cat) == {"relation", "columns", "constraints", "indexes", "triggers",
                         "policies", "rules", "effective", "inheritance"}
            and cat["relation"] is None
            and all(v == [] for k, v in cat.items() if k != "relation"))


def _r06_reviewed_bytes(plan: dict[str, Any], reviewed_main: str,
                        git_bytes: Any, *, preinitial: bool = False) -> tuple[bytes, bytes]:
    paths = (R06_PREINITIAL_FORWARD, R06_PREINITIAL_REVERSE) if preinitial else (
        R06_FORWARD, R06_REVERSE,
    )
    forward, reverse = (git_bytes("show", reviewed_main + ":" + p) for p in paths)
    need(digest(forward) == plan["forward_sha256"] and digest(reverse) == plan["reverse_sha256"],
         "R06_SQL_SOURCE_DRIFT")
    candidate = plan["rehearsal_commit"]
    git_bytes("merge-base", "--is-ancestor", candidate, reviewed_main)
    for path in (*paths, MODULE, REHEARSAL, "tests/test_component_registry_schema.py",
                 *((R06_FORWARD, R06_REVERSE) if preinitial else ())):
        need(git_bytes("show", candidate + ":" + path)
             == git_bytes("show", reviewed_main + ":" + path), "R06_REHEARSAL_SOURCE_DRIFT")
    receipt = Path("/data/cripta/research/testenvs/p90_causal_pg16/runs") / (
        plan["rehearsal_run_id"] + ".json"
    )
    info = receipt.lstat()
    need(receipt.resolve() == receipt and stat.S_ISREG(info.st_mode)
         and info.st_uid == 107 and info.st_nlink == 1 and 0 < info.st_size <= 65536
         and not info.st_mode & 0o022, "R06_REHEARSAL_RECEIPT_PATH")
    raw = receipt.read_bytes()
    need(digest(raw) == plan["rehearsal_sha256"], "R06_REHEARSAL_RECEIPT_DIGEST")
    profile = "r06_preinitial_schema" if preinitial else "r06_schema"
    row = json.loads(raw)
    need(row.get("candidate_commit") == candidate and row.get("state") == "PASS"
         and row.get("cluster_stopped") is True and row.get("production_database") is False
         and row.get("exchange_mutation") is False and row.get("candidate_archive") is True
         and row.get(profile + "_roundtrip") == "PASS"
         and row.get(profile + "_negative_cases") == "PASS"
         and row.get(profile + "_preservation") == "PASS"
         and row.get(profile + "_controller_tests") == ("10/10 PASS" if preinitial else "9/9 PASS")
         and row.get(profile + "_catalog_sha256") == plan["catalog_sha256"],
         "R06_REHEARSAL_RECEIPT_STATE")
    return forward, reverse


def _preinitial_snapshot(adapter: Any, expected: str) -> dict[str, Any]:
    return _r06_snapshot(adapter, expected, preinitial=True)


def _preinitial_reviewed_bytes(plan: dict[str, Any], reviewed_main: str,
                               git_bytes: Any) -> tuple[bytes, bytes]:
    return _r06_reviewed_bytes(plan, reviewed_main, git_bytes, preinitial=True)


def preinitial_program(source: bytes, expected: str, *, reverse: bool, production: bool) -> bytes:
    return r06_program(source, expected, reverse=reverse, production=production, preinitial=True)


def _preservation(row: dict[str, Any], r06: bool) -> dict[str, Any]:
    return {"financial": row["financial"], **({"parents": row["parents"]} if r06 else {}),
            **({"directed_audit": row["directed_audit"]} if "directed_audit" in row else {})}


def run(raw: bytes, *, reviewed_main: str, git_bytes: Any, source_check: Any,
        state_root: Path, backup_root: Path, lock_path: Path, adapter: Any) -> str:
    """Fixed schema-only request; journal fence survives response/process loss."""
    import component_release_host as host

    value = json.loads(raw) if 0 < len(raw) <= 4096 else None
    operation = value.get("operation") if isinstance(value, dict) else None
    preinitial = isinstance(operation, str) and operation in R06_PREINITIAL_OPERATIONS
    r06 = isinstance(operation, str) and operation in R06_OPERATIONS | R06_PREINITIAL_OPERATIONS
    plan = _r06_parse(raw) if r06 else parse(raw)
    reverse = plan["operation"] in ("ROLLBACK_COMPONENT_REGISTRY_SCHEMA",
                                    "ROLLBACK_R06_DIRECTED_SCHEMA",
                                    "ROLLBACK_R06_PREINITIAL_SCHEMA")
    snapshot = _preinitial_snapshot if preinitial else _r06_snapshot if r06 else _snapshot
    absent = _r06_absent if r06 else _absent
    reviewed_bytes = (_preinitial_reviewed_bytes if preinitial else
                      _r06_reviewed_bytes if r06 else _reviewed_bytes)
    sql_program = preinitial_program if preinitial else r06_program if r06 else program
    stem = _R06_PREINITIAL_STEM if preinitial else _R06_STEM if r06 else "component-registry-schema-v1"
    expected = plan["catalog_sha256"]
    need(os.geteuid() == 0, "ROOT_ACTOR")
    for path in (state_root, backup_root):
        host._protected(path, directory=True)
        need(os.access(path, os.W_OK | os.X_OK, effective_ids=True), "PARENT_PREFLIGHT")
    host._protected(lock_path)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def pinned() -> None:
            source_check()
            need(git_bytes("show", reviewed_main + ":" + REQUEST) == raw, "REQUEST_DRIFT")

        pinned()
        forward, backward = reviewed_bytes(plan, reviewed_main, git_bytes)
        adapter._require_ws_migration_capabilities()
        actor = adapter._ws_actor_identity_diagnostic()
        need(actor.get("result") == "POSTGRES_UID_PROVEN", "POSTGRES_UID")
        registry_root = state_root / "component-registry"
        if os.path.lexists(registry_root):
            host._protected(registry_root, directory=True)
            need(not any(os.path.lexists(registry_root / n) for n in ("active.json", "pending.json")),
                 "GENERATION_FENCE")
        journal = state_root / (stem + ".jsonl")
        backup = backup_root / stem
        current = snapshot(adapter, expected)
        neighbors = _neighbors(adapter, host)
        identity = _identity(plan)

        def record(phase: str, **fields: object) -> None:
            host._record(journal, phase, **fields)

        if not os.path.lexists(journal):
            need(not reverse and absent(current), "INITIAL_STATE")
            need(not os.path.lexists(backup), "ORPHAN_BACKUP_RECONCILE")
            backup.mkdir(mode=0o700)
            host._protected(backup, directory=True)
            data = canonical({"identity": identity, "database": current, "neighbors": neighbors,
                              "actor": actor, "reviewed_main": reviewed_main})
            for name, payload in (("forward.sql", forward), ("reverse.sql", backward),
                                  ("before.json", data)):
                host._write(backup / name, payload, 0, 0o600)
            host._syncdir(backup)
            host._syncdir(backup_root)
            header = {"phase": "ADMISSION", "identity": identity,
                      "backup_sha256": digest(data), "reviewed_main": reviewed_main}
            host._write(journal, canonical(header) + b"\n", 0, 0o600)
            host._syncdir(state_root)
        host._protected(journal)
        need(journal.stat().st_size <= 1024 * 1024, "JOURNAL_BOUNDS")
        events = [json.loads(line) for line in journal.read_bytes().splitlines()]
        need(bool(events) and events[0]["phase"] == "ADMISSION"
             and events[0]["identity"] == identity, "JOURNAL_IDENTITY")
        host._protected(backup, directory=True)
        for name, data in (("forward.sql", forward), ("reverse.sql", backward)):
            file = backup / name
            host._protected(file)
            need(file.read_bytes() == data, "BACKUP_SQL_DRIFT")
        file = backup / "before.json"
        host._protected(file)
        data = file.read_bytes()
        need(len(data) <= 1024 * 1024 and digest(data) == events[0]["backup_sha256"],
             "BACKUP_RECEIPT_DRIFT")
        saved = json.loads(data)
        need(saved["identity"] == identity and absent(saved["database"]), "BACKUP_SCOPE")
        phase = events[-1]["phase"]
        installed = current["catalog_sha256"] == expected
        if phase in ("APPLY_INTENT", "APPLY_OUTCOME_UNKNOWN",
                     "ROLLBACK_INTENT", "ROLLBACK_OUTCOME_UNKNOWN"):
            intent = next(e for e in reversed(events) if e["phase"].endswith("_INTENT"))
            need(intent["neighbors"] == neighbors
                 and all(intent.get(k) == v for k, v in _preservation(current, r06).items()),
                 "OUTCOME_UNKNOWN_PRESERVATION")
            was_reverse = intent["phase"] == "ROLLBACK_INTENT"
            if installed and not was_reverse:
                record("APPLIED_RECONCILED", catalog_sha256=expected)
                need(not reverse, "RECONCILED_APPLY_REQUIRES_NEW_INVOCATION")
                return _terminal("APPLIED_RECONCILED")
            if absent(current) and was_reverse:
                record("ROLLED_BACK_RECONCILED", catalog_sha256=current["catalog_sha256"])
                need(reverse, "RECONCILED_ROLLBACK_REQUEST")
                return _terminal("ROLLED_BACK_RECONCILED")
            if absent(current) and not was_reverse:
                record("APPLY_NOT_COMMITTED", catalog_sha256=current["catalog_sha256"])
                raise RuntimeError("COMPONENT_REGISTRY_SCHEMA_APPLY_NOT_COMMITTED")
            if installed and was_reverse:
                record("ROLLBACK_NOT_COMMITTED", catalog_sha256=expected)
                raise RuntimeError("COMPONENT_REGISTRY_SCHEMA_ROLLBACK_NOT_COMMITTED")
            raise RuntimeError("COMPONENT_REGISTRY_SCHEMA_OUTCOME_UNKNOWN_RECONCILE")
        need(phase not in ("APPLY_NOT_COMMITTED", "ROLLBACK_NOT_COMMITTED"),
             "REVIEWED_RECOVERY_REQUIRED")
        if phase in ("APPLIED", "APPLIED_RECONCILED") and not reverse:
            need(installed, "ACCEPTED_CATALOG_DRIFT")
            return _terminal(phase)
        if phase in ("ROLLED_BACK", "ROLLED_BACK_RECONCILED"):
            need(reverse and absent(current), "REVERSED_STATE")
            return _terminal(phase)
        if reverse:
            need(phase in ("APPLIED", "APPLIED_RECONCILED") and installed, "ROLLBACK_ADMISSION")
        else:
            need(phase == "ADMISSION" and current == saved["database"]
                 and neighbors == saved["neighbors"] and absent(current), "APPLY_ADMISSION")
        pinned()
        need(snapshot(adapter, expected) == current and _neighbors(adapter, host) == neighbors,
             "PRE_INTENT_DRIFT")
        adapter._require_ws_migration_capabilities()
        action = "ROLLBACK" if reverse else "APPLY"
        sql = sql_program(backward if reverse else forward, expected,
                          reverse=reverse, production=True)
        record(action + "_INTENT", sql_sha256=digest(sql), reviewed_main=reviewed_main,
               request_sha256=digest(raw), actor=actor,
               neighbors=neighbors, **_preservation(current, r06))
        try:
            _psql(sql, adapter)
            after = snapshot(adapter, expected)
            need(absent(after) if reverse else after["catalog_sha256"] == expected,
                 "POST_CATALOG")
            need(_preservation(after, r06) == _preservation(current, r06)
                 and _neighbors(adapter, host) == neighbors, "POST_PRESERVATION")
            pinned()
            phase = "ROLLED_BACK" if reverse else "APPLIED"
            record(phase, catalog_sha256=after["catalog_sha256"],
                   neighbors_preserved=24, **_preservation(after, r06))
        except Exception:
            record(action + "_OUTCOME_UNKNOWN")
            raise RuntimeError("COMPONENT_REGISTRY_SCHEMA_OUTCOME_UNKNOWN") from None
        return _terminal(phase)
    finally:
        os.close(fd)

"""Shared bounded retention for superseded account, capacity and mode state.

Existing retention rail, not a new scheduler. Direct references and retained
parent generations are protected in SQL. The independent Gate must attest
archive/recovery, non-FK/temporal pins, signed safety, policy and exact installed
identity before any write. CLI intentionally exposes review only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

MAX_BATCH = 1000
CAPACITY_TRIGGER = "trading_capacity_snapshots_immutable"
CAPACITY_TRIGGER_DEF = (
    "CREATE TRIGGER trading_capacity_snapshots_immutable BEFORE DELETE OR UPDATE ON "
    "dispatcher_v2.trading_capacity_snapshots FOR EACH ROW EXECUTE FUNCTION "
    "dispatcher_v2.reject_mutation()"
)
CAPACITY_TRIGGER_FUNCTION = (
    "CREATE OR REPLACE FUNCTION dispatcher_v2.reject_mutation()\n"
    " RETURNS trigger\n LANGUAGE plpgsql\nAS $function$\nBEGIN\n"
    "    RAISE EXCEPTION 'dispatcher_v2 contexts are append-only';\n"
    "END;\n$function$\n"
)


@dataclass(frozen=True)
class Spec:
    table: str
    key: str
    time: str
    predicate: str
    newer: str
    scope_filter: str
    references: tuple[tuple[str, str], ...]
    scope_columns: tuple[str, ...]


CAPACITY_REFERENCES = (
    ("research_context.dispatcher_v2_event_links", "capacity_snapshot_id"),
    ("research_context.dispatcher_v2_event_links_cold_20261107", "capacity_snapshot_id"),
    ("runtime.capital_reservations", "capacity_snapshot_id"),
    ("strategy_entry.entry_decisions", "capacity_snapshot_id"),
    ("analytics.counterfactual_candidates", "capacity_snapshot_id"),
)
MODE_REFERENCES = (
    ("runtime.exchange_position_slot_claims", "position_mode_state_ref"),
    ("runtime.position_ownership", "position_mode_state_ref"),
    ("runtime.trade_lifecycle_events", "position_mode_state_ref"),
    ("strategy_entry.entry_decisions", "position_mode_state_ref"),
    ("strategy_entry.execution_dispatches", "position_mode_state_ref"),
    ("strategy_entry.execution_requests", "position_mode_state_ref"),
)
# Exact generation lineage in active private/recovery/entry/exit evidence.
# Additional external evidence remains the responsibility of the independent Gate.
GENERATION_JSON_REFERENCES = (
    ("strategy_entry.p90l90_real_restart_bridges", "account_generations"),
    ("runtime.position_lifecycle_events", "exact_ids"),
    ("runtime.lifecycle_faults", "payload"),
    ("runtime.recovered_closed_entry_cycles", "evidence"),
    ("control.account_mutation_recovery_events", "evidence"),
    ("control.pre_send_account_recovery_events", "evidence"),
    ("control.live_arm_evidence", "evidence"),
    ("control.live_arm_retirement_events", "evidence"),
    ("control.real_readiness_operations", "progress_json"),
    ("runtime.trade_lifecycle_events", "exact_ids"),
    ("runtime.trade_lifecycle_events", "payload"),
    ("runtime.effective_protection_evidence", "evidence"),
    ("strategy_entry.entry_decisions", "payload"),
    ("strategy_entry.execution_requests", "payload"),
    ("strategy_entry.execution_dispatches", "payload"),
    ("strategy_exit.exit_observations", "attributes"),
    ("strategy_exit.exit_observations", "source_refs"),
    ("strategy_exit.exit_decisions", "source_refs"),
)
GENERATION_ID_PATTERN = r"acctgen-[0-9a-f]{32}"

SPECS = {
    "generation": Spec(
        "runtime.account_state_generations", "generation_id", "started_at",
        "x.state='COMPLETE' AND x.reason='periodic' AND x.error='' "
        "AND x.completed_at>=x.started_at AND x.completed_at<%(cutoff)s "
        "AND x.positions_count=0 AND x.active_orders_count=0 "
        "AND x.generation_id ~ '^acctgen-[0-9a-f]{32}
        "y.account_ref=x.account_ref AND y.state='COMPLETE'",
        "x.account_ref='BYBIT:UNIFIED'", CAPACITY_REFERENCES, ("account_ref",),
    ),
    "capacity": Spec(
        "dispatcher_v2.trading_capacity_snapshots", "capacity_snapshot_id", "observed_at",
        "x.data_quality='HIGH' AND x.freshness_status='FRESH' "
        "AND x.trading_effect='NONE' AND x.open_positions_count=0 "
        "AND x.active_orders_count=0 AND x.created_at<%(cutoff)s",
        "y.source_account_ref=x.source_account_ref AND y.data_quality='HIGH' "
        "AND y.freshness_status='FRESH' AND y.trading_effect='NONE'",
        "TRUE", CAPACITY_REFERENCES, ("source_account_ref",),
    ),
    "mode": Spec(
        "runtime.position_mode_states", "position_mode_state_ref", "observed_at",
        "x.position_mode='ONE_WAY' AND x.position_idx=0 "
        "AND x.fresh_until<%(cutoff)s",
        "y.account_ref=x.account_ref AND y.product_category=x.product_category "
        "AND y.instrument_id=x.instrument_id AND y.instrument=x.instrument "
        "AND y.position_mode='ONE_WAY' AND y.position_idx=0",
        "x.account_ref='BYBIT:UNIFIED' AND x.product_category='LINEAR' "
        "AND x.instrument=%(instrument)s",
        MODE_REFERENCES, ("account_ref", "product_category", "instrument_id", "instrument"),
    ),
}


@dataclass(frozen=True)
class Batch:
    family: str
    cutoff: datetime
    before: datetime
    limit: int
    instrument: str | None
    page_sha256: str
    candidate_ids: tuple[str, ...]


class Gate(Protocol):
    def verify(self, batch: Batch, *, phase: str) -> None: ...
    def record_attempt(self, batch: Batch) -> None: ...


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError(reason)


def parameters(family: str, cutoff: datetime, before: datetime, limit: int,
               instrument: str | None) -> dict[str, Any]:
    require(family in SPECS and type(limit) is int and 1 <= limit <= MAX_BATCH,
            "STATE_RETENTION_BOUNDS")
    require(isinstance(cutoff, datetime) and cutoff.utcoffset() is not None
            and isinstance(before, datetime) and before.utcoffset() is not None
            and before <= cutoff, "STATE_RETENTION_WINDOW")
    require((family == "mode" and isinstance(instrument, str)
             and instrument.isascii() and instrument.isalnum()
             and 1 <= len(instrument) <= 30)
            or (family != "mode" and instrument is None), "STATE_RETENTION_INSTRUMENT")
    return {"cutoff": cutoff, "before": before, "limit": limit, "instrument": instrument}


def page_sql(family: str) -> str:
    spec = SPECS[family]
    pins = " UNION ".join(
        f"SELECT {column} AS id FROM {table} WHERE {column} IS NOT NULL"
        for table, column in spec.references
    )
    if family == "generation":
        # Extract tokens from known causal/recovery sources, including legacy rows.
        pins += "".join(
            f" UNION SELECT match[1] FROM {table} b "
            f"CROSS JOIN LATERAL regexp_matches(b.{column}::text,"
            f"'({GENERATION_ID_PATTERN})','g') AS match"
            for table, column in GENERATION_JSON_REFERENCES
        )
    if family == "mode":
        # Still-retained parent generations own their exact mode proof IDs.
        # Scan once per bounded page, not once for every candidate.
        # Production may time out until superseded parents have been retired.
        # Never replace this with a guessed time window or treat timeout as empty.
        pins += """
          UNION SELECT v.value FROM runtime.account_state_generations g
            CROSS JOIN LATERAL jsonb_each_text(g.position_mode_refs) v
            JOIN page p ON p.position_mode_state_ref=v.value
        """
    columns = ("trading_account_id", "account_connector_id", *spec.scope_columns)
    scope_columns = ",".join(columns)
    scope_join = " AND ".join(f"l.{col} IS NOT DISTINCT FROM x.{col}" for col in columns)
    newer = spec.newer.replace("x.", "s.")
    return f"""
      WITH page AS MATERIALIZED (
        SELECT x.* FROM {spec.table} x
         WHERE x.{spec.time}<%(before)s AND {spec.scope_filter}
         ORDER BY x.{spec.time} DESC,x.{spec.key} DESC LIMIT %(limit)s
      ), pins AS MATERIALIZED ({pins}),
      scopes AS MATERIALIZED (
        SELECT DISTINCT {scope_columns} FROM page
         WHERE identity_status='PROVEN'
      ), latest AS MATERIALIZED (
        SELECT s.*,v.latest_at FROM scopes s
        CROSS JOIN LATERAL (
          SELECT y.{spec.time} AS latest_at FROM {spec.table} y
           WHERE y.identity_status='PROVEN'
             AND y.trading_account_id=s.trading_account_id
             AND y.account_connector_id=s.account_connector_id
             AND ({newer})
           ORDER BY y.{spec.time} DESC LIMIT 1
        ) v
      )
      SELECT x.{spec.key},x.{spec.time},to_jsonb(x)::text,
             (x.identity_status='PROVEN'
              AND nullif(x.trading_account_id,'') IS NOT NULL
              AND nullif(x.account_connector_id,'') IS NOT NULL
              AND ({spec.predicate})
              AND p.id IS NULL
              AND l.latest_at>x.{spec.time}) IS TRUE AS review_candidate
        FROM page x LEFT JOIN pins p ON p.id=x.{spec.key}
                    LEFT JOIN latest l ON {scope_join}
        ORDER BY x.{spec.time} DESC,x.{spec.key} DESC
    """


def make_batch(connection: Any, family: str, *, cutoff: datetime, before: datetime,
               limit: int, instrument: str | None = None) -> tuple[Batch, list[tuple]]:
    params = parameters(family, cutoff, before, limit, instrument)
    rows = connection.execute(page_sql(family), params).fetchall()
    require(len(rows) <= limit and len({r[0] for r in rows}) == len(rows),
            "STATE_RETENTION_PAGE_DRIFT")
    # Preserve both page boundaries; do not delete the latest tied timestamp
    # implicitly. Exact external causal pins are supplied by the Gate.
    ids = tuple(sorted(str(r[0]) for r in rows[1:-1] if r[3] is True))
    encoded = json.dumps(rows, default=str, separators=(",", ":"), ensure_ascii=True)
    return Batch(family, cutoff, before, limit, instrument,
                 hashlib.sha256(encoded.encode("ascii")).hexdigest(), ids), rows


def schema_guard(connection: Any, family: str) -> None:
    spec = SPECS[family]
    found = connection.execute(
        """SELECT f.conrelid::regclass::text,a.attname,
                  cardinality(f.conkey),cardinality(f.confkey)
             FROM pg_constraint f
             JOIN pg_attribute a ON a.attrelid=f.conrelid AND a.attnum=f.conkey[1]
            WHERE f.contype='f' AND f.confrelid=%s::regclass""",
        (spec.table,),
    ).fetchall()
    expected = {
        "generation": set(),
        "capacity": {CAPACITY_REFERENCES[0]},
        "mode": {MODE_REFERENCES[i] for i in (0, 1, 3, 5)},
    }[family]
    require(all(r[2:] == (1, 1) for r in found)
            and {(str(r[0]), str(r[1])) for r in found} == expected,
            "STATE_RETENTION_FK_CONTRACT_CHANGED")
    guard = connection.execute(
        """SELECT
          (SELECT count(*) FROM pg_depend d JOIN pg_rewrite r
             ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
             WHERE d.refobjid=%s::regclass),
          (SELECT count(*) FROM pg_constraint WHERE conrelid=%s::regclass
             AND contype='p' AND pg_get_constraintdef(oid)=%s)""",
        (spec.table, spec.table, f"PRIMARY KEY ({spec.key})"),
    ).fetchone()
    require(guard == (0, 1), "STATE_RETENTION_SCHEMA_CONTRACT_CHANGED")
    triggers = connection.execute(
        """SELECT tgname,tgenabled,pg_get_triggerdef(oid),pg_get_functiondef(tgfoid)
             FROM pg_trigger WHERE tgrelid=%s::regclass AND NOT tgisinternal""",
        (spec.table,),
    ).fetchall()
    expected_triggers = [(CAPACITY_TRIGGER, "O", CAPACITY_TRIGGER_DEF,
                          CAPACITY_TRIGGER_FUNCTION)] if family == "capacity" else []
    require(triggers == expected_triggers, "STATE_RETENTION_TRIGGER_CONTRACT_CHANGED")


def apply_verified(connection: Any, batch: Batch, gate: Gate) -> int:
    """Reuse exact-batch transaction pattern; no implicit authorization/retry."""
    import pwd

    require(sys.platform == "linux" and os.geteuid() == pwd.getpwnam("postgres").pw_uid,
            "STATE_RETENTION_POSTGRES_ACTOR")
    require(connection.autocommit is True and connection.info.transaction_status == 0,
            "STATE_RETENTION_FRESH_CONNECTION")
    parameters(batch.family, batch.cutoff, batch.before, batch.limit, batch.instrument)
    require(0 < len(batch.candidate_ids) <= batch.limit, "STATE_RETENTION_EMPTY_BATCH")
    gate.verify(batch, phase="before")
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout='500ms'")
        connection.execute("SET LOCAL statement_timeout='10000ms'")
        connection.execute("SET LOCAL idle_in_transaction_session_timeout='10000ms'")
        connection.execute("SET LOCAL jit=off")
        identity = connection.execute(
            "SELECT current_user,session_user,current_database(),"
            "current_setting('server_version_num'),current_setting('transaction_read_only')"
        ).fetchone()
        require(identity[:3] == ("postgres", "postgres", "cripta")
                and 160000 <= int(identity[3]) < 170000 and identity[4] == "off",
                "STATE_RETENTION_DB_ACTOR")
        now = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        require(batch.cutoff < now, "STATE_RETENTION_FUTURE_CUTOFF")
        return _apply_locked(connection, batch, gate)

def _apply_locked(connection: Any, batch: Batch, gate: Gate) -> int:
    """Exact SQL transaction body, called only after actor and before-phase checks."""
    spec = SPECS[batch.family]
    connection.execute(
        f"LOCK TABLE {spec.table} IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    # Prevent a concurrent insertion of known direct/non-FK references.
    # Additional external pin owners are part of the independent Gate.
    owners = {table for table, _ in spec.references}
    if batch.family == "generation":
        owners.update(table for table, _ in GENERATION_JSON_REFERENCES)
    elif batch.family == "mode":
        owners.add("runtime.account_state_generations")
    for table in sorted(owners):
        connection.execute(f"LOCK TABLE {table} IN SHARE MODE NOWAIT")
    schema_guard(connection, batch.family)
    actual, rows = make_batch(connection, batch.family, cutoff=batch.cutoff,
                              before=batch.before, limit=batch.limit,
                              instrument=batch.instrument)
    require(actual == batch, "STATE_RETENTION_BATCH_CHANGED")
    gate.verify(batch, phase="locked")
    gate.record_attempt(batch)
    # Same named-trigger pattern as existing hot-context retention.
    # No FK trigger is touched; rollback restores the original trigger.
    if batch.family == "capacity":
        connection.execute(
            "ALTER TABLE dispatcher_v2.trading_capacity_snapshots "
            "DISABLE TRIGGER trading_capacity_snapshots_immutable")
    deleted = connection.execute(
        f"DELETE FROM {spec.table} WHERE {spec.key}=ANY(%s::text[]) "
        f"RETURNING {spec.key}", (list(batch.candidate_ids),)
    ).fetchall()
    require(tuple(sorted(r[0] for r in deleted)) == batch.candidate_ids,
            "STATE_RETENTION_DELETE_DRIFT")
    if batch.family == "capacity":
        connection.execute(
            "ALTER TABLE dispatcher_v2.trading_capacity_snapshots "
            "ENABLE TRIGGER trading_capacity_snapshots_immutable")
    expected = {r[0]: r[2] for r in rows if r[0] not in batch.candidate_ids}
    retained = dict(connection.execute(
        f"SELECT {spec.key},to_jsonb(x)::text FROM {spec.table} x "
        f"WHERE {spec.key}=ANY(%s::text[])", (list(expected),)
    ).fetchall())
    require(retained == expected, "STATE_RETENTION_SURVIVOR_DRIFT")
    schema_guard(connection, batch.family)
    gate.verify(batch, phase="after")
    return len(batch.candidate_ids)


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--family", required=True, choices=tuple(SPECS))
    parser.add_argument("--review-hours", type=int, required=True)
    parser.add_argument("--limit", type=int, default=MAX_BATCH)
    parser.add_argument("--instrument")
    args = parser.parse_args()
    require(1 <= args.review_hours <= 8760, "STATE_RETENTION_REVIEW_HOURS")
    import psycopg

    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql",
            autocommit=True, connect_timeout=5,
            options="-c default_transaction_read_only=on",
        ) as connection, connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL statement_timeout='10000ms'")
            connection.execute("SET LOCAL lock_timeout='1000ms'")
            identity = connection.execute(
                "SELECT current_database(),current_setting('transaction_read_only'),"
                "current_setting('server_version_num')").fetchone()
            require(identity[:2] == ("cripta", "on")
                    and 160000 <= int(identity[2]) < 170000, "STATE_RETENTION_READ_IDENTITY")
            schema_guard(connection, args.family)
            cutoff = connection.execute(
                "SELECT transaction_timestamp()-make_interval(hours=>%s)",
                (args.review_hours,)).fetchone()[0]
            batch, rows = make_batch(
                connection, args.family, cutoff=cutoff, before=cutoff,
                limit=args.limit, instrument=args.instrument)
    except Exception as exc:
        print(json.dumps({"status": "BLOCKED", "authorized": False,
                          "error": type(exc).__name__}))
        return 1
    print(json.dumps({"status": "REVIEW_ONLY", "authorized": False,
                      "family": batch.family, "review_hours": args.review_hours,
                      "rows": len(rows), "preliminary_candidates": len(batch.candidate_ids),
                      "page_sha256": batch.page_sha256,
                      "requires": ["EXACT_EXTERNAL_PINS", "ARCHIVE_CONTRACT",
                                   "SIGNED_RECOVERY", "POLICY_AND_INSTALLED_GATE"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
",
        "y.account_ref=x.account_ref AND y.state='COMPLETE'",
        "x.account_ref='BYBIT:UNIFIED'", CAPACITY_REFERENCES, ("account_ref",),
    ),
    "capacity": Spec(
        "dispatcher_v2.trading_capacity_snapshots", "capacity_snapshot_id", "observed_at",
        "x.data_quality='HIGH' AND x.freshness_status='FRESH' "
        "AND x.trading_effect='NONE' AND x.open_positions_count=0 "
        "AND x.active_orders_count=0 AND x.created_at<%(cutoff)s",
        "y.source_account_ref=x.source_account_ref AND y.data_quality='HIGH' "
        "AND y.freshness_status='FRESH' AND y.trading_effect='NONE'",
        "TRUE", CAPACITY_REFERENCES, ("source_account_ref",),
    ),
    "mode": Spec(
        "runtime.position_mode_states", "position_mode_state_ref", "observed_at",
        "x.position_mode='ONE_WAY' AND x.position_idx=0 "
        "AND x.fresh_until<%(cutoff)s",
        "y.account_ref=x.account_ref AND y.product_category=x.product_category "
        "AND y.instrument_id=x.instrument_id AND y.instrument=x.instrument "
        "AND y.position_mode='ONE_WAY' AND y.position_idx=0",
        "x.account_ref='BYBIT:UNIFIED' AND x.product_category='LINEAR' "
        "AND x.instrument=%(instrument)s",
        MODE_REFERENCES, ("account_ref", "product_category", "instrument_id", "instrument"),
    ),
}


@dataclass(frozen=True)
class Batch:
    family: str
    cutoff: datetime
    before: datetime
    limit: int
    instrument: str | None
    page_sha256: str
    candidate_ids: tuple[str, ...]


class Gate(Protocol):
    def verify(self, batch: Batch, *, phase: str) -> None: ...
    def record_attempt(self, batch: Batch) -> None: ...


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError(reason)


def parameters(family: str, cutoff: datetime, before: datetime, limit: int,
               instrument: str | None) -> dict[str, Any]:
    require(family in SPECS and type(limit) is int and 1 <= limit <= MAX_BATCH,
            "STATE_RETENTION_BOUNDS")
    require(isinstance(cutoff, datetime) and cutoff.utcoffset() is not None
            and isinstance(before, datetime) and before.utcoffset() is not None
            and before <= cutoff, "STATE_RETENTION_WINDOW")
    require((family == "mode" and isinstance(instrument, str)
             and instrument.isascii() and instrument.isalnum()
             and 1 <= len(instrument) <= 30)
            or (family != "mode" and instrument is None), "STATE_RETENTION_INSTRUMENT")
    return {"cutoff": cutoff, "before": before, "limit": limit, "instrument": instrument}


def page_sql(family: str) -> str:
    spec = SPECS[family]
    pins = " UNION ".join(
        f"SELECT {column} AS id FROM {table} WHERE {column} IS NOT NULL"
        for table, column in spec.references
    )
    if family == "generation":
        # Restart bridge values may be nested; extract exact opaque ID tokens.
        pins += """
          UNION SELECT match[1]
            FROM strategy_entry.p90l90_real_restart_bridges b
            CROSS JOIN LATERAL regexp_matches(
              b.account_generations::text,'(acctgen-[0-9a-f]{32})','g') AS match
        """
    if family == "mode":
        # Still-retained parent generations own their exact mode proof IDs.
        # Scan once per bounded page, not once for every candidate.
        # Production may time out until superseded parents have been retired.
        # Never replace this with a guessed time window or treat timeout as empty.
        pins += """
          UNION SELECT v.value FROM runtime.account_state_generations g
            CROSS JOIN LATERAL jsonb_each_text(g.position_mode_refs) v
            JOIN page p ON p.position_mode_state_ref=v.value
        """
    columns = ("trading_account_id", "account_connector_id", *spec.scope_columns)
    scope_columns = ",".join(columns)
    scope_join = " AND ".join(f"l.{col} IS NOT DISTINCT FROM x.{col}" for col in columns)
    newer = spec.newer.replace("x.", "s.")
    return f"""
      WITH page AS MATERIALIZED (
        SELECT x.* FROM {spec.table} x
         WHERE x.{spec.time}<%(before)s AND {spec.scope_filter}
         ORDER BY x.{spec.time} DESC,x.{spec.key} DESC LIMIT %(limit)s
      ), pins AS MATERIALIZED ({pins}),
      scopes AS MATERIALIZED (
        SELECT DISTINCT {scope_columns} FROM page
         WHERE identity_status='PROVEN'
      ), latest AS MATERIALIZED (
        SELECT s.*,v.latest_at FROM scopes s
        CROSS JOIN LATERAL (
          SELECT y.{spec.time} AS latest_at FROM {spec.table} y
           WHERE y.identity_status='PROVEN'
             AND y.trading_account_id=s.trading_account_id
             AND y.account_connector_id=s.account_connector_id
             AND ({newer})
           ORDER BY y.{spec.time} DESC LIMIT 1
        ) v
      )
      SELECT x.{spec.key},x.{spec.time},to_jsonb(x)::text,
             (x.identity_status='PROVEN'
              AND nullif(x.trading_account_id,'') IS NOT NULL
              AND nullif(x.account_connector_id,'') IS NOT NULL
              AND ({spec.predicate})
              AND p.id IS NULL
              AND l.latest_at>x.{spec.time}) IS TRUE AS review_candidate
        FROM page x LEFT JOIN pins p ON p.id=x.{spec.key}
                    LEFT JOIN latest l ON {scope_join}
        ORDER BY x.{spec.time} DESC,x.{spec.key} DESC
    """


def make_batch(connection: Any, family: str, *, cutoff: datetime, before: datetime,
               limit: int, instrument: str | None = None) -> tuple[Batch, list[tuple]]:
    params = parameters(family, cutoff, before, limit, instrument)
    rows = connection.execute(page_sql(family), params).fetchall()
    require(len(rows) <= limit and len({r[0] for r in rows}) == len(rows),
            "STATE_RETENTION_PAGE_DRIFT")
    # Preserve both page boundaries; do not delete the latest tied timestamp
    # implicitly. Exact external causal pins are supplied by the Gate.
    ids = tuple(sorted(str(r[0]) for r in rows[1:-1] if r[3] is True))
    encoded = json.dumps(rows, default=str, separators=(",", ":"), ensure_ascii=True)
    return Batch(family, cutoff, before, limit, instrument,
                 hashlib.sha256(encoded.encode("ascii")).hexdigest(), ids), rows


def schema_guard(connection: Any, family: str) -> None:
    spec = SPECS[family]
    found = connection.execute(
        """SELECT f.conrelid::regclass::text,a.attname,
                  cardinality(f.conkey),cardinality(f.confkey)
             FROM pg_constraint f
             JOIN pg_attribute a ON a.attrelid=f.conrelid AND a.attnum=f.conkey[1]
            WHERE f.contype='f' AND f.confrelid=%s::regclass""",
        (spec.table,),
    ).fetchall()
    expected = {
        "generation": set(),
        "capacity": {CAPACITY_REFERENCES[0]},
        "mode": {MODE_REFERENCES[i] for i in (0, 1, 3, 5)},
    }[family]
    require(all(r[2:] == (1, 1) for r in found)
            and {(str(r[0]), str(r[1])) for r in found} == expected,
            "STATE_RETENTION_FK_CONTRACT_CHANGED")
    guard = connection.execute(
        """SELECT
          (SELECT count(*) FROM pg_depend d JOIN pg_rewrite r
             ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
             WHERE d.refobjid=%s::regclass),
          (SELECT count(*) FROM pg_constraint WHERE conrelid=%s::regclass
             AND contype='p' AND pg_get_constraintdef(oid)=%s)""",
        (spec.table, spec.table, f"PRIMARY KEY ({spec.key})"),
    ).fetchone()
    require(guard == (0, 1), "STATE_RETENTION_SCHEMA_CONTRACT_CHANGED")
    triggers = connection.execute(
        """SELECT tgname,tgenabled,pg_get_triggerdef(oid),pg_get_functiondef(tgfoid)
             FROM pg_trigger WHERE tgrelid=%s::regclass AND NOT tgisinternal""",
        (spec.table,),
    ).fetchall()
    expected_triggers = [(CAPACITY_TRIGGER, "O", CAPACITY_TRIGGER_DEF,
                          CAPACITY_TRIGGER_FUNCTION)] if family == "capacity" else []
    require(triggers == expected_triggers, "STATE_RETENTION_TRIGGER_CONTRACT_CHANGED")


def apply_verified(connection: Any, batch: Batch, gate: Gate) -> int:
    """Reuse exact-batch transaction pattern; no implicit authorization/retry."""
    import pwd

    require(sys.platform == "linux" and os.geteuid() == pwd.getpwnam("postgres").pw_uid,
            "STATE_RETENTION_POSTGRES_ACTOR")
    require(connection.autocommit is True and connection.info.transaction_status == 0,
            "STATE_RETENTION_FRESH_CONNECTION")
    parameters(batch.family, batch.cutoff, batch.before, batch.limit, batch.instrument)
    require(0 < len(batch.candidate_ids) <= batch.limit, "STATE_RETENTION_EMPTY_BATCH")
    gate.verify(batch, phase="before")
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout='500ms'")
        connection.execute("SET LOCAL statement_timeout='10000ms'")
        connection.execute("SET LOCAL idle_in_transaction_session_timeout='10000ms'")
        connection.execute("SET LOCAL jit=off")
        identity = connection.execute(
            "SELECT current_user,session_user,current_database(),"
            "current_setting('server_version_num'),current_setting('transaction_read_only')"
        ).fetchone()
        require(identity[:3] == ("postgres", "postgres", "cripta")
                and 160000 <= int(identity[3]) < 170000 and identity[4] == "off",
                "STATE_RETENTION_DB_ACTOR")
        now = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        require(batch.cutoff < now, "STATE_RETENTION_FUTURE_CUTOFF")
        return _apply_locked(connection, batch, gate)

def _apply_locked(connection: Any, batch: Batch, gate: Gate) -> int:
    """Exact SQL transaction body, called only after actor and before-phase checks."""
    spec = SPECS[batch.family]
    connection.execute(
        f"LOCK TABLE {spec.table} IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    # Prevent a concurrent insertion of known direct/non-FK references.
    # Additional external pin owners are part of the independent Gate.
    owners = {table for table, _ in spec.references}
    if batch.family == "generation":
        owners.add("strategy_entry.p90l90_real_restart_bridges")
    elif batch.family == "mode":
        owners.add("runtime.account_state_generations")
    for table in sorted(owners):
        connection.execute(f"LOCK TABLE {table} IN SHARE MODE NOWAIT")
    schema_guard(connection, batch.family)
    actual, rows = make_batch(connection, batch.family, cutoff=batch.cutoff,
                              before=batch.before, limit=batch.limit,
                              instrument=batch.instrument)
    require(actual == batch, "STATE_RETENTION_BATCH_CHANGED")
    gate.verify(batch, phase="locked")
    gate.record_attempt(batch)
    # Same named-trigger pattern as existing hot-context retention.
    # No FK trigger is touched; rollback restores the original trigger.
    if batch.family == "capacity":
        connection.execute(
            "ALTER TABLE dispatcher_v2.trading_capacity_snapshots "
            "DISABLE TRIGGER trading_capacity_snapshots_immutable")
    deleted = connection.execute(
        f"DELETE FROM {spec.table} WHERE {spec.key}=ANY(%s::text[]) "
        f"RETURNING {spec.key}", (list(batch.candidate_ids),)
    ).fetchall()
    require(tuple(sorted(r[0] for r in deleted)) == batch.candidate_ids,
            "STATE_RETENTION_DELETE_DRIFT")
    if batch.family == "capacity":
        connection.execute(
            "ALTER TABLE dispatcher_v2.trading_capacity_snapshots "
            "ENABLE TRIGGER trading_capacity_snapshots_immutable")
    expected = {r[0]: r[2] for r in rows if r[0] not in batch.candidate_ids}
    retained = dict(connection.execute(
        f"SELECT {spec.key},to_jsonb(x)::text FROM {spec.table} x "
        f"WHERE {spec.key}=ANY(%s::text[])", (list(expected),)
    ).fetchall())
    require(retained == expected, "STATE_RETENTION_SURVIVOR_DRIFT")
    schema_guard(connection, batch.family)
    gate.verify(batch, phase="after")
    return len(batch.candidate_ids)


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--family", required=True, choices=tuple(SPECS))
    parser.add_argument("--review-hours", type=int, required=True)
    parser.add_argument("--limit", type=int, default=MAX_BATCH)
    parser.add_argument("--instrument")
    args = parser.parse_args()
    require(1 <= args.review_hours <= 8760, "STATE_RETENTION_REVIEW_HOURS")
    import psycopg

    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql",
            autocommit=True, connect_timeout=5,
            options="-c default_transaction_read_only=on",
        ) as connection, connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL statement_timeout='10000ms'")
            connection.execute("SET LOCAL lock_timeout='1000ms'")
            identity = connection.execute(
                "SELECT current_database(),current_setting('transaction_read_only'),"
                "current_setting('server_version_num')").fetchone()
            require(identity[:2] == ("cripta", "on")
                    and 160000 <= int(identity[2]) < 170000, "STATE_RETENTION_READ_IDENTITY")
            schema_guard(connection, args.family)
            cutoff = connection.execute(
                "SELECT transaction_timestamp()-make_interval(hours=>%s)",
                (args.review_hours,)).fetchone()[0]
            batch, rows = make_batch(
                connection, args.family, cutoff=cutoff, before=cutoff,
                limit=args.limit, instrument=args.instrument)
    except Exception as exc:
        print(json.dumps({"status": "BLOCKED", "authorized": False,
                          "error": type(exc).__name__}))
        return 1
    print(json.dumps({"status": "REVIEW_ONLY", "authorized": False,
                      "family": batch.family, "review_hours": args.review_hours,
                      "rows": len(rows), "preliminary_candidates": len(batch.candidate_ids),
                      "page_sha256": batch.page_sha256,
                      "requires": ["EXACT_EXTERNAL_PINS", "ARCHIVE_CONTRACT",
                                   "SIGNED_RECOVERY", "POLICY_AND_INSTALLED_GATE"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

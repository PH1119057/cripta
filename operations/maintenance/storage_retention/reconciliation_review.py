"""Bounded read-only review of superseded routine private reconciliation rows.

ARCH 61.2: old generations are candidates, not disposable by age alone.
No DELETE, DDL, service change, archive export change or authorization.
Review hours are a hypothesis, not an approved retention policy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from typing import Any

MAX_PAGE = 10000
TABLE = "runtime.reconciliation_runs"

# Exact fixed source, descending PK pagination: no OFFSET or full-table sort.
PAGE_SQL = """
SELECT id, trading_account_id, account_connector_id, identity_status,
       started_at_epoch_ms, finished_at_epoch_ms, reason, ok, positions,
       orders, error
  FROM runtime.reconciliation_runs
 WHERE id < %s ORDER BY id DESC LIMIT %s
"""


@dataclass(frozen=True)
class Row:
    id: int
    account: str | None
    connector: str | None
    identity: str | None
    started: int | None
    finished: int | None
    reason: str | None
    ok: int | None
    positions: int | None
    orders: int | None
    error: str | None

    @property
    def proven(self) -> bool:
        return (self.identity == "PROVEN" and bool(self.account)
                and bool(self.connector))

    @property
    def valid_time(self) -> bool:
        return (type(self.started) is int and type(self.finished) is int
                and 0 < self.started <= self.finished)

    @property
    def routine_flat(self) -> bool:
        return (self.proven and self.valid_time and self.reason == "periodic"
                and self.ok == 1 and self.positions == self.orders == 0
                and self.error == "")


def classify(rows: list[Row], cutoff_ms: int) -> tuple[dict[str, int], list[int]]:
    """Classify a single descending-PK page, without an executable delete list.

    Keep page/scope edges and the nearest successful evidence adjacent to any
    exceptional run. A candidate requires a newer successful row in the same
    proven account/connector, with strictly later completion time. Thus a
    candidate cannot be the latest successful row by id or completion time.
    Additional external/temporal evidence and archive contract still need
    resolution before any production deletion.
    """
    if type(cutoff_ms) is not int or cutoff_ms <= 0 or len(rows) > MAX_PAGE:
        raise ValueError("INVALID_REVIEW_INPUT")
    if any(type(r.id) is not int or r.id <= 0 for r in rows):
        raise ValueError("INVALID_ID")
    if any(a.id <= b.id for a, b in zip(rows, rows[1:])):
        raise ValueError("PAGE_ORDER_INVALID")
    groups: dict[tuple[str | None, str | None], list[Row]] = {}
    for row in rows:
        groups.setdefault((row.account, row.connector), []).append(row)
    counts = {"exception_or_unknown": 0, "scope_boundary": 0,
              "recent": 0, "recovery_neighbor": 0,
              "latest_success_or_time": 0, "routine_flat_review": 0}
    selected: list[int] = []
    for group in groups.values():
        # Conservatively preserve neighboring rows even if not strictly
        # necessary, because they may mark transition/recovery evidence.
        adjacent = {i + delta for i, row in enumerate(group)
                    if not row.routine_flat for delta in (-1, 1)}
        newest_success_finished: int | None = None
        for i, row in enumerate(group):
            newer = newest_success_finished
            if row.proven and row.valid_time and row.ok == 1:
                assert row.finished is not None
                newest_success_finished = max(
                    row.finished, newest_success_finished or row.finished)
            if not row.routine_flat:
                key = "exception_or_unknown"
            elif i in (0, len(group) - 1):
                key = "scope_boundary"
            elif i in adjacent:
                key = "recovery_neighbor"
            elif row.finished is None or row.finished >= cutoff_ms:
                key = "recent"
            elif newer is None or newer <= row.finished:
                key = "latest_success_or_time"
            else:
                key = "routine_flat_review"
                selected.append(row.id)
            counts[key] += 1
    return counts, selected


def review(rows: list[Row], cutoff_ms: int) -> dict[str, Any]:
    counts, selected = classify(rows, cutoff_ms)
    fingerprint = hashlib.sha256(
        "".join(f"{i}\n" for i in sorted(selected)).encode("ascii")
    ).hexdigest()
    return {
        "mode": "READ_ONLY_RETENTION_REVIEW",
        "authorized": False, "deletion_eligible": False,
        "table": TABLE, "cutoff_epoch_ms": cutoff_ms,
        "rows_examined": len(rows), "counts": counts,
        "review_candidate_id_sha256": fingerprint,
        "first_id": rows[0].id if rows else None,
        "next_before_id": rows[-1].id if rows else None,
        "unresolved": ["ARCHIVE_EXPORT_CONTRACT", "TEMPORAL_AND_NON_FK_LINKS",
                       "SIGNED_ACCOUNT_AND_RECOVERY_PROOF", "RETENTION_POLICY"],
    }


def collect(connection: Any, before_id: int, limit: int,
            review_hours: int) -> dict[str, Any]:
    if (type(before_id) is not int or not 0 < before_id <= 2**63 - 1
            or type(limit) is not int or not 1 <= limit <= MAX_PAGE
            or type(review_hours) is not int or not 1 <= review_hours <= 8760):
        raise ValueError("INVALID_REVIEW_BOUNDS")
    with connection.transaction():
        connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL statement_timeout = '5000ms'")
        connection.execute("SET LOCAL lock_timeout = '1000ms'")
        identity = connection.execute(
            "SELECT current_database(),current_setting('transaction_read_only'),"
            "current_setting('server_version_num')").fetchone()
        if (identity[0:2] != ("cripta", "on")
                or not 160000 <= int(identity[2]) < 170000):
            raise RuntimeError("REVIEW_DATABASE_IDENTITY")
        dependencies = connection.execute(
            """SELECT
                (SELECT count(*) FROM pg_constraint
                  WHERE confrelid='runtime.reconciliation_runs'::regclass),
                (SELECT count(*) FROM pg_trigger
                  WHERE tgrelid='runtime.reconciliation_runs'::regclass
                    AND NOT tgisinternal),
                (SELECT count(*) FROM pg_depend d JOIN pg_rewrite r
                  ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
                  WHERE d.refobjid='runtime.reconciliation_runs'::regclass)"""
        ).fetchone()
        if dependencies != (0, 0, 0):
            raise RuntimeError("REVIEW_DEPENDENCY_CONTRACT_CHANGED")
        cutoff = connection.execute(
            "SELECT floor(extract(epoch FROM transaction_timestamp())*1000)::bigint"
            " - %s::bigint * 3600000", (review_hours,)).fetchone()[0]
        rows = [Row(*r) for r in connection.execute(
            PAGE_SQL, (before_id, limit)).fetchall()]
        return review(rows, cutoff)


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--review-hours", type=int, required=True)
    parser.add_argument("--before-id", type=int, default=2**63 - 1)
    parser.add_argument("--limit", type=int, default=MAX_PAGE)
    args = parser.parse_args()
    import psycopg
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql "
            "application_name=reconciliation-retention-review",
            autocommit=True, connect_timeout=5,
            options="-c default_transaction_read_only=on",
        ) as connection:
            result = collect(connection, args.before_id, args.limit, args.review_hours)
    except Exception as exc:
        print(json.dumps({"status": "BLOCKED", "authorized": False,
                          "error": type(exc).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

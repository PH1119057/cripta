"""Bounded rolling selection for the four state retention families.

The caller supplies the independently reviewed cutoff and exact instrument scope.
This module never authorizes DELETE, issues a receipt, or chooses a TTL. Every
candidate uses the existing executor's classification and full-row plan.
No cursor may advance on an unknown outcome.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from . import attempt_plan, db_evidence, reconciliation_executor, state_retention
from .archive_match import MAX_BATCH
from .gate_receipt import batch_digest, digest, need
from .reconciliation_review import PAGE_SQL, Row

FAMILIES = ('generation', 'capacity', 'mode', 'reconciliation')
RECONCILIATION_TABLE = 'runtime.reconciliation_runs'
MAX_PK = 2**63-1


@dataclass(frozen=True)
class Cursor:
    family: str
    cutoff: datetime
    before: datetime | int
    limit: int
    instrument: str | None = None
    before_id: str | None = None

    def validate(self) -> None:
        need(self.family in FAMILIES and type(self.limit) is int
             and 3 <= self.limit <= MAX_BATCH, 'ROLLING_SCOPE')
        need(isinstance(self.cutoff, datetime) and self.cutoff.utcoffset() is not None,
             'ROLLING_CUTOFF')
        if self.family == 'reconciliation':
            need(type(self.before) is int and 0 < self.before <= MAX_PK
                 and self.instrument is None and self.before_id is None,
                 'ROLLING_RECONCILIATION_CURSOR')
        else:
            state_retention.parameters(self.family, self.cutoff, self.before,
                                       self.limit, self.instrument, self.before_id)

    @classmethod
    def first(cls, family: str, cutoff: datetime, limit: int,
              instrument: str | None = None) -> Cursor:
        obj = cls(family, cutoff, MAX_PK if family == 'reconciliation' else cutoff,
                  limit, instrument)
        obj.validate()
        return obj


@dataclass(frozen=True)
class Page:
    cursor: Cursor
    table: str
    batch: state_retention.Batch | reconciliation_executor.Batch
    plan: attempt_plan.AttemptPlan | None
    next_cursor: Cursor | None
    rows: int
    disposition: str

    def report(self) -> dict[str, Any]:
        """No raw COPY bytes or account identifiers in management summaries."""
        return {'family': self.cursor.family, 'table': self.table,
                'cutoff': self.cursor.cutoff.isoformat(), 'rows': self.rows,
                'candidate_count': len(self.batch.candidate_ids),
                'batch_sha256': batch_digest(self.table, self.batch),
                'plan_sha256': self.plan.sha256 if self.plan else None,
                'disposition': self.disposition,
                'next_cursor': cursor_wire(self.next_cursor) if self.next_cursor else None,
                'authorized': False}


def cursor_wire(cursor: Cursor) -> dict:
    cursor.validate()
    data = asdict(cursor)
    data['cutoff'] = cursor.cutoff.astimezone(UTC).isoformat()
    if isinstance(cursor.before, datetime):
        data['before'] = cursor.before.astimezone(UTC).isoformat()
    return data


def cursor_digest(cursor: Cursor) -> str:
    return digest(cursor_wire(cursor))


def _next(cursor: Cursor, last: datetime | int, rows: int,
          last_id: str | None = None) -> Cursor | None:
    if rows < cursor.limit:
        return None
    need(last < cursor.before or (
        last == cursor.before and last_id is not None
        and cursor.before_id is not None and last_id != cursor.before_id),
        'ROLLING_CURSOR_NO_PROGRESS')
    # Use the same timestamp/key order as PostgreSQL, including tied times.
    # The executor must reconstruct exactly this cursor under its lock set.
    result = Cursor(cursor.family, cursor.cutoff, last, cursor.limit,
                    cursor.instrument, last_id)
    result.validate()
    return result


def inspect(connection: Any, cursor: Cursor) -> Page:
    with reader_snapshot(connection, cursor):
        page, _ = inspect_snapshot(connection, cursor)
        return page


@contextmanager
def reader_snapshot(connection: Any, cursor: Cursor):
    """Inspect one actual page in a fresh independent read-only PG16 snapshot.

    Classification alone is not temporal/consumer/restore/signed authorization.
    A nonempty plan is an input to those independently attested gates.
    """
    cursor.validate()
    need(connection.autocommit is True and connection.info.transaction_status == 0,
         'ROLLING_FRESH_READER')
    with connection.transaction():
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        connection.execute("SET LOCAL statement_timeout='12000ms'")
        connection.execute("SET LOCAL lock_timeout='500ms'")
        connection.execute("SET LOCAL jit=off")
        identity = connection.execute(
            "SELECT current_user,session_user,current_database(),"
            "current_setting('server_version_num')::int,"
            "current_setting('transaction_read_only'),pg_is_in_recovery()"
        ).fetchone()
        need(identity is not None and identity[:3] == ('cripta', 'cripta', 'cripta')
             and 160000 <= identity[3] < 170000
             and identity[4:] == ('on', False), 'ROLLING_READER_IDENTITY')
        now = connection.execute('SELECT clock_timestamp()').fetchone()[0]
        need(cursor.cutoff < now, 'ROLLING_FUTURE_CUTOFF')
        yield


def inspect_snapshot(connection: Any, cursor: Cursor) -> tuple[Page, list[Any]]:
    """Use the caller's independently verified read-only snapshot."""
    need(connection.info.transaction_status == 2, 'ROLLING_SNAPSHOT_REQUIRED')
    need(connection.execute("SHOW transaction_read_only").fetchone() == ('on',),
         'ROLLING_SNAPSHOT_REQUIRED')
    if cursor.family == 'reconciliation':
        reconciliation_executor._schema(connection)
        rows = [Row(*r) for r in connection.execute(
            PAGE_SQL, (cursor.before, cursor.limit)).fetchall()]
        batch = reconciliation_executor.prepare(
            rows, before_id=cursor.before, page_limit=cursor.limit,
            cutoff_ms=int(cursor.cutoff.timestamp()*1000))
        table = RECONCILIATION_TABLE
        ids = tuple(str(row.id) for row in rows)
        last = rows[-1].id if rows else None
        last_id = None
    else:
        state_retention.schema_guard(connection, cursor.family)
        batch, rows = state_retention.make_batch(
            connection, cursor.family, cutoff=cursor.cutoff, before=cursor.before,
            limit=cursor.limit, instrument=cursor.instrument, before_id=cursor.before_id)
        table = state_retention.SPECS[cursor.family].table
        ids = tuple(str(row[0]) for row in rows)
        last = rows[-1][1] if rows else None
        last_id = ids[-1] if ids else None
    next_cursor = _next(cursor, last, len(rows), last_id) if last is not None else None
    plan = None
    if batch.candidate_ids:
        columns, copies = db_evidence.copy_rows(connection, table, ids)
        plan = attempt_plan.prepare(table, columns, copies,
                                    tuple(str(i) for i in batch.candidate_ids))
    page = Page(cursor, table, batch, plan, next_cursor, len(rows),
                'REVIEW_CANDIDATE' if plan else 'KEEP_PAGE')
    return page, rows


def advance(page: Page, *, disposition: str, observed_plan_sha: str | None = None
            ) -> Cursor | None:
    """Select the next page only after a terminal disposition.

    A deferred/pinned page is revisited in a later sweep, not silently lost.
    The caller must persist the full terminal evidence before advancing.
    This function supplies no mutation authority.
    """
    if disposition == 'KEEP_PAGE':
        need(page.plan is None and observed_plan_sha is None, 'ROLLING_KEEP_SCOPE')
    elif disposition in ('PINNED_KEEP', 'DEFERRED_PRE_DELETE', 'ROLLED_BACK_RECONCILED'):
        need(page.plan is not None and observed_plan_sha == page.plan.sha256,
             'ROLLING_DEFER_SCOPE')
    elif disposition == 'BATCH_COMMIT_OBSERVED':
        need(page.plan is not None and observed_plan_sha == page.plan.sha256,
             'ROLLING_COMMIT_SCOPE')
    else:
        raise RuntimeError('ROLLING_OUTCOME_RECONCILE')
    return page.next_cursor

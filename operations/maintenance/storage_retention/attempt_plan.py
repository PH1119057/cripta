"""Exact before/after evidence for a durable retention attempt.

The installer must reconcile unknown execution outcomes under the same job
interlock. No journal is removed here, and an absent row alone is not proof
of a successful transaction. All KEEP bytes must still match.
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from typing import Any

from .archive_match import KEYS, MAX_BATCH, MAX_BATCH_BYTES, row_id
from .gate_receipt import digest, need


@dataclass(frozen=True)
class AttemptPlan:
    table: str
    columns: tuple[str, ...]
    delete_ids: tuple[str, ...]
    row_hashes: tuple[tuple[str, str], ...]

    @property
    def sha256(self) -> str:
        return digest(asdict(self))


def row_hashes(table: str, columns: tuple[str, ...], rows: list[bytes]) -> dict[str, str]:
    need(table in KEYS and len(rows) <= MAX_BATCH, 'ATTEMPT_ROW_SCOPE')
    need(sum(map(len, rows)) <= MAX_BATCH_BYTES, 'ATTEMPT_ROW_BYTES')
    values = {row_id(line, columns, table).decode('ascii'): hashlib.sha256(line).hexdigest()
              for line in rows}
    need(len(values) == len(rows), 'ATTEMPT_DUPLICATE_ID')
    return values


def prepare(table: str, columns: tuple[str, ...], rows: list[bytes],
            delete_ids: tuple[str, ...]) -> AttemptPlan:
    hashes = row_hashes(table, columns, rows)
    selected = set(delete_ids)
    need(0 < len(selected) == len(delete_ids) < len(hashes)
         and selected < set(hashes), 'ATTEMPT_DELETE_SCOPE')
    return AttemptPlan(table, columns, tuple(sorted(selected)), tuple(sorted(hashes.items())))


def classify(plan: AttemptPlan, columns: tuple[str, ...], rows: list[bytes]) -> str:
    """Exact page-state comparison, NOT a replacement for job reconciliation."""
    need(columns == plan.columns, 'ATTEMPT_SCHEMA_DRIFT')
    current = row_hashes(plan.table, columns, rows)
    original = dict(plan.row_hashes)
    retained = {k: v for k, v in original.items() if k not in plan.delete_ids}
    if current == original:
        return 'ORIGINAL_PAGE_PRESENT'
    if current == retained:
        return 'EXACT_DELETE_AND_KEEP_PRESENT'
    return 'OUTCOME_UNKNOWN'


def observe(connection: Any, plan: AttemptPlan) -> str:
    """Read only exact IDs from a fresh PostgreSQL connection after job exit."""
    from psycopg import sql

    from .db_evidence import copy_rows

    need(plan.table in KEYS, 'ATTEMPT_TABLE')
    ids = tuple(k for k, _ in plan.row_hashes)
    need(0 < len(ids) <= MAX_BATCH and len(set(ids)) == len(ids), 'ATTEMPT_IDS')
    values = [int(k) for k in ids] if plan.table == 'runtime.reconciliation_runs' else list(ids)
    key = sql.Identifier(KEYS[plan.table])
    query = sql.SQL('SELECT {} FROM {} WHERE {}=ANY(%s)').format(
        key, sql.Identifier(*plan.table.split('.')), key)
    present = tuple(sorted(str(r[0]) for r in connection.execute(query, (values,)).fetchall()))
    if not present:
        return 'OUTCOME_UNKNOWN'  # page boundaries must remain
    need(set(present) <= set(ids), 'ATTEMPT_READ_SCOPE')
    columns, rows = copy_rows(connection, plan.table, present)
    return classify(plan, columns, rows)

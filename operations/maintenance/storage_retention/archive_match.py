"""Exact bounded COPY comparison for all private/state retention families.

An archive match is recovery evidence, never deletion authorization. The
trusted collector owns archive identity, restore proof and pg_restore process
completion. No database mutation, filesystem deletion or scheduler here.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

MAX_BATCH = 1000
MAX_ROW_BYTES = 8 * 1024 * 1024
MAX_BATCH_BYTES = 32 * 1024 * 1024
KEYS = {
    'runtime.account_state_generations': 'generation_id',
    'runtime.position_mode_states': 'position_mode_state_ref',
    'dispatcher_v2.trading_capacity_snapshots': 'capacity_snapshot_id',
    'runtime.reconciliation_runs': 'id',
}
IDENTIFIER = re.compile(r'[a-z_][a-z_0-9]*\Z')
KEY = re.compile(rb'[a-zA-Z0-9_.:-]{1,200}\Z')


@dataclass(frozen=True)
class Match:
    table: str
    columns: tuple[str, ...]
    count: int
    ids_sha256: str
    rows_sha256: str


def need(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def header(table: str, line: bytes) -> tuple[str, ...]:
    need(table in KEYS, 'ARCHIVE_TABLE_UNKNOWN')
    prefix = f'COPY {table} ('.encode('ascii')
    suffix = b') FROM stdin;\n'
    need(line.startswith(prefix) and line.endswith(suffix), 'ARCHIVE_COPY_HEADER')
    cols = tuple(line[len(prefix):-len(suffix)].decode('ascii').split(', '))
    need(all(IDENTIFIER.fullmatch(c) for c in cols)
         and len(set(cols)) == len(cols) and KEYS[table] in cols,
         'ARCHIVE_COPY_COLUMNS')
    return cols


def row_id(line: bytes, columns: tuple[str, ...], table: str) -> bytes:
    need(0 < len(line) <= MAX_ROW_BYTES and line.endswith(b'\n'), 'COPY_ROW_SIZE')
    fields = line[:-1].split(b'\t')
    need(len(fields) == len(columns), 'COPY_ROW_COLUMNS')
    key = fields[columns.index(KEYS[table])]
    need(KEY.fullmatch(key) is not None, 'COPY_ROW_KEY')
    return key


def compare(table: str, columns: tuple[str, ...], ids: tuple[str, ...],
            live_rows: Iterable[bytes], archive_lines: Iterable[bytes]) -> Match:
    """Compare complete COPY rows; consume archive through its terminator.

    Archive data must be produced by pg_restore for exactly one fixed table.
    The caller must also check terminal process RC and archive SHA/restore
    receipt. This function intentionally returns no authorized/apply flag.
    """
    need(table in KEYS, 'ARCHIVE_TABLE_UNKNOWN')
    need(0 < len(ids) <= MAX_BATCH and len(set(ids)) == len(ids), 'ARCHIVE_BATCH_IDS')
    wanted = {i.encode('ascii') for i in ids}
    need(all(KEY.fullmatch(i) for i in wanted), 'ARCHIVE_BATCH_KEY')
    need(KEYS[table] in columns and len(set(columns)) == len(columns)
         and all(IDENTIFIER.fullmatch(c) for c in columns), 'LIVE_COPY_COLUMNS')
    live: dict[bytes, bytes] = {}
    total = 0
    for line in live_rows:
        key = row_id(line, columns, table)
        need(key in wanted and key not in live, 'LIVE_COPY_ID_MISMATCH')
        total += len(line)
        need(total <= MAX_BATCH_BYTES, 'LIVE_COPY_BATCH_BYTES')
        live[key] = hashlib.sha256(line).digest()
    need(set(live) == wanted, 'LIVE_COPY_MISSING_ID')
    found: set[bytes] = set()
    opened = closed = False
    for line in archive_lines:
        if not opened:
            if line.startswith(b'COPY '):
                need(header(table, line) == columns, 'ARCHIVE_COLUMN_DRIFT')
                opened = True
        elif not closed:
            if line == b'\\.\n':
                closed = True
                continue
            key = row_id(line, columns, table)
            if key in wanted:
                need(key not in found and hashlib.sha256(line).digest() == live[key],
                     'ARCHIVE_ROW_MISMATCH')
                found.add(key)
        else:
            need(not line.startswith(b'COPY '), 'ARCHIVE_MULTIPLE_COPY_BLOCKS')
    need(opened and closed and found == wanted, 'ARCHIVE_INCOMPLETE_MATCH')
    ordered = sorted(wanted)
    return Match(table, columns, len(ordered),
                 hashlib.sha256(b'\n'.join(ordered) + b'\n').hexdigest(),
                 hashlib.sha256(b''.join(live[i] for i in ordered)).hexdigest())

"""Strict wire encoding between the independent DB reader and root admission."""
from __future__ import annotations

import base64
from dataclasses import asdict
from datetime import datetime

from . import attempt_journal, db_evidence, rolling_plan, rolling_prepare
from . import reconciliation_executor, state_retention
from .archive_match import MAX_BATCH_BYTES
from .gate_receipt import HEX, batch_digest, canonical, need


def cursor(value: dict) -> rolling_plan.Cursor:
    need(set(value) == {'family', 'cutoff', 'before', 'limit', 'instrument', 'before_id'},
         'ROLLING_WIRE_CURSOR')
    obj = rolling_plan.Cursor(
        value['family'], datetime.fromisoformat(value['cutoff']),
        value['before'] if value['family'] == 'reconciliation'
        else datetime.fromisoformat(value['before']),
        value['limit'], value['instrument'], value['before_id'])
    obj.validate()
    need(canonical(rolling_plan.cursor_wire(obj)) == canonical(value),
         'ROLLING_WIRE_CURSOR_DRIFT')
    return obj


def encode(read: rolling_prepare.ReadPage) -> dict:
    page = read.page
    return {'page': page.report(), 'cursor': rolling_plan.cursor_wire(page.cursor),
            'page_sha256': page.batch.page_sha256,
            'candidate_ids': list(page.batch.candidate_ids),
            'plan': asdict(page.plan) if page.plan else None,
            'selected': [base64.b64encode(row).decode('ascii') for row in read.selected],
            'evidence': asdict(read.evidence) if read.evidence else None,
            'disposition': read.disposition}


def decode_page(value: dict, expected: rolling_plan.Cursor) -> rolling_plan.Page:
    need(set(value) == {'page', 'cursor', 'page_sha256', 'candidate_ids', 'plan',
                        'selected', 'evidence', 'disposition'}, 'ROLLING_WIRE_FIELDS')
    current = cursor(value['cursor'])
    need(current == expected and HEX.fullmatch(value['page_sha256']) is not None,
         'ROLLING_WIRE_SCOPE')
    ids = tuple(value['candidate_ids'])
    report = value['page']
    need(report['authorized'] is False and report['family'] == current.family
         and type(report['rows']) is int and 0 <= report['rows'] <= current.limit
         and len(ids) == report['candidate_count'] <= report['rows'],
         'ROLLING_WIRE_PAGE')
    if current.family == 'reconciliation':
        table = rolling_plan.RECONCILIATION_TABLE
        need(all(type(i) is int and i > 0 for i in ids), 'ROLLING_WIRE_IDS')
        batch = reconciliation_executor.Batch(
            current.before, current.limit, int(current.cutoff.timestamp()*1000),
            value['page_sha256'], ids)
    else:
        table = state_retention.SPECS[current.family].table
        need(all(isinstance(i, str) for i in ids), 'ROLLING_WIRE_IDS')
        batch = state_retention.Batch(
            current.family, current.cutoff, current.before, current.limit,
            current.instrument, value['page_sha256'], ids, current.before_id)
    need(table == report['table'] and batch_digest(table, batch) == report['batch_sha256'],
         'ROLLING_WIRE_BATCH')
    plan = attempt_journal.decode_plan(value['plan']) if value['plan'] else None
    need(bool(ids) == bool(plan) and (plan is None or (
        plan.table == table and plan.delete_ids == tuple(sorted(map(str, ids)))
        and plan.sha256 == report['plan_sha256'] and len(plan.row_hashes) == report['rows'])),
        'ROLLING_WIRE_PLAN')
    nxt = cursor(report['next_cursor']) if report['next_cursor'] else None
    if nxt:
        need(nxt.family == current.family and nxt.cutoff == current.cutoff
             and nxt.instrument == current.instrument and nxt.limit == current.limit,
             'ROLLING_WIRE_NEXT')
        need(rolling_plan._next(current, nxt.before, report['rows'], nxt.before_id) == nxt,
             'ROLLING_WIRE_NEXT')
    else:
        need(report['rows'] < current.limit, 'ROLLING_WIRE_MISSING_NEXT')
    page = rolling_plan.Page(current, table, batch, plan, nxt, report['rows'],
                             report['disposition'])
    need(canonical(page.report()) == canonical(report), 'ROLLING_WIRE_REPORT_DRIFT')
    return page


def decode(value: dict, expected: rolling_plan.Cursor) -> rolling_prepare.ReadPage:
    page = decode_page(value, expected)
    ids, plan = page.batch.candidate_ids, page.plan
    selected = tuple(base64.b64decode(row, validate=True) for row in value['selected'])
    need(sum(map(len, selected)) <= MAX_BATCH_BYTES, 'ROLLING_WIRE_BYTES')
    evidence = db_evidence.DatabaseEvidence(**value['evidence']) if value['evidence'] else None
    disposition = value['disposition']
    need((disposition == 'REVIEW_CANDIDATE' and plan is not None and evidence is not None
          and len(selected) == len(ids)) or
         (disposition == 'PINNED_KEEP' and plan is not None and not selected and evidence is None)
         or (disposition == 'KEEP_PAGE' and plan is None and not selected and evidence is None),
         'ROLLING_WIRE_DISPOSITION')
    return rolling_prepare.ReadPage(page, selected, evidence, disposition)

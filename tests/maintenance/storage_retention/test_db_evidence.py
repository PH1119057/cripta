from datetime import UTC, datetime, timedelta
import json

import pytest

from operations.maintenance.storage_retention.archive_match import compare
from operations.maintenance.storage_retention.db_evidence import financial, intervals, match_live, routes
from operations.maintenance.storage_retention.historical_fence import STRATEGIES


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class DB:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *args):
        return Cursor(self.rows)


def test_financial_gate_requires_actual_unique_mainnet_row():
    assert financial(DB([(0, 0, 0, 0, 0, 0, 1)]))['mainnet'] == 0
    for row in [(0, 0, 0, 0, 0, 0, 0), (0, 0, 0, 0, 0, 0, 2), (0, 0, 0, 0, 0, 1, 1)]:
        with pytest.raises(RuntimeError):
            financial(DB([row]))


def test_actual_registered_pair_contract():
    contract = ('PRIMARY', 'PRIMARY', 'DEDICATED_STRATEGY', 'UNIFIED', 'MAINNET',
                'venue-bybit', 'ACTIVE', 'CEX_PRIVATE_RUNTIME', 'BYBIT_V5_PRIVATE', 'ACTIVE', True)
    rows = [(STRATEGIES['MAIN'], 'MAIN', 'a', 'ca', '1', *contract),
            (STRATEGIES['SUB'], 'SUB', 'b', 'cb', '2', *contract)]
    assert routes(DB(rows), datetime.now(UTC)) == {'MAIN': ('a', 'ca', '1'), 'SUB': ('b', 'cb', '2')}
    with pytest.raises(RuntimeError):
        routes(DB(rows+[rows[0]]), datetime.now(UTC))
    with pytest.raises(RuntimeError):
        routes(DB([rows[0], (*rows[1][:3], 'ca', *rows[1][4:])]), datetime.now(UTC))


def test_full_page_intervals_include_kept_rows_and_all_timestamps():
    table = 'runtime.account_state_generations'
    at = datetime.now(UTC)
    earlier = at-timedelta(seconds=30)
    later = at+timedelta(seconds=30)
    row = {'generation_id':'a', 'trading_account_id':'a', 'account_connector_id':'ca',
           'identity_status':'PROVEN', 'created_at': earlier.isoformat(),
           'completed_at': later.isoformat()}
    result = intervals(table, [('a', at, json.dumps(row), False)])
    assert result[0].started == earlier and result[0].finished == later


def test_live_full_copy_recheck_denies_row_drift():
    table = 'runtime.reconciliation_runs'
    cols = ('id', 'error')
    live = [b'1\t\\N\n', b'2\t\n']
    proof = compare(table, cols, ('1','2'), live,
                    [b'COPY runtime.reconciliation_runs (id, error) FROM stdin;\n', *live, b'\\.\n'])
    match_live(table, cols, list(reversed(live)), proof)
    for rows in [[live[0]], [live[0], live[0]], [live[0], b'2\twrong\n']]:
        with pytest.raises(RuntimeError):
            match_live(table, cols, rows, proof)

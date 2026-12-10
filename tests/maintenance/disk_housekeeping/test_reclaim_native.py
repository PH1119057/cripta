import os
import time
from pathlib import Path

import pytest
from test_reclaim_binding import FixtureProviders, admission, baseline, screen

from operations.maintenance.disk_housekeeping import reclaim_executor as E
from operations.maintenance.disk_housekeeping import reclaim_native as N
from operations.maintenance.disk_housekeeping.reclaim_journal import Journal


def test_native_unit_is_fixed_and_postgres_only():
    unit = N.PREFIX+'a'*32+'.service'
    dest = N.ROOT/'releases'/('b'*40)
    argv = N.unit_command(dest, unit)
    assert '--property=User=postgres' in argv
    assert '--property=Group=postgres' in argv
    assert '--property=RestrictAddressFamilies=AF_UNIX' in argv
    assert '--property=BindsTo='+N.PARENT in argv
    assert argv[-2:] == [str(dest/N.RELATIVE), '--worker']
    assert N.unit_command(dest, unit, read_only=True)[-1] == '--read-only'
    with pytest.raises(E.ReclaimBlocked):
        N.unit_command(Path('/tmp/other'), unit)


def test_broker_root_journal_and_reject_other_target(tmp_path):
    a = admission()
    root = tmp_path/'journal'
    root.mkdir(mode=0o700)
    with Journal(root).locked() as journal:
        b = N.RootBroker(a, screen(), FixtureProviders(None), journal)
        assert b.handle({'seq': 1, 'action': 'pending', 'value': None})['value'] == []
        with pytest.raises(E.ReclaimBlocked, match='PROTOCOL'):
            b.handle({'seq': 2, 'action': 'arbitrary_sql', 'value': None})
        data = {'request_id': a.request_id, 'release': a.release,
                'authorization_sha256': a.sha256, 'baseline': baseline()}
        with pytest.raises(E.ReclaimBlocked, match='INTENT_TARGET'):
            b.handle({'seq': 2, 'action': 'begin', 'value': {
                **data, 'baseline': {**baseline(), 'table_oid': 999}}})
        assert not journal.pending()
        with pytest.raises(E.ReclaimBlocked, match='REQUIRED_PROOFS'):
            b.handle({'seq': 3, 'action': 'begin', 'value': data})
        assert not journal.pending()
        for seq, action in enumerate(('authorization', 'fence', 'archive', 'budget', 'signed'), 4):
            b.handle({'seq': seq, 'action': action, 'value': None})
        b.handle({'seq': 9, 'action': 'begin', 'value': data})
        assert journal.pending() == (a.request_id,)
        with pytest.raises(E.ReclaimBlocked, match='ACTION_PHASE'):
            b.handle({'seq': 10, 'action': 'begin', 'value': data})
        assert journal.pending() == (a.request_id,)


def test_wire_partial_frame_times_out():
    r, w = os.pipe()
    with os.fdopen(r, 'rb') as reader, os.fdopen(w, 'wb') as writer:
        writer.write(b'{"partial":')
        writer.flush()
        with pytest.raises(E.ReclaimBlocked, match='WIRE_TIMEOUT'):
            N.receive(reader, time.monotonic()+0.05)


def test_wire_roundtrip():
    r, w = os.pipe()
    with os.fdopen(r, 'rb') as reader, os.fdopen(w, 'wb') as writer:
        value = {'seq': 1, 'ok': True, 'value': {'fixture': 1}}
        N.send(writer, value)
        assert N.receive(reader, time.monotonic()+1) == value

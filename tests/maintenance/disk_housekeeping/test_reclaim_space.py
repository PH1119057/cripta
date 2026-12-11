from dataclasses import replace

import pytest

from operations.maintenance.disk_housekeeping import reclaim_space as S


def plan():
    return S.Screen(S.RELATION, 4677995, 5652803, 559374336, 167772160,
                    2049, 2065, S.GIB, 256*S.MIB, 64*S.MIB)


def volumes(free, *, device=2049, data=2065):
    return S.Volume(device, free), S.Volume(data, 12*S.GIB)


def test_screen_is_advisory(monkeypatch):
    p = plan()
    extra = p.additional_screen_bytes()
    assert extra == 2*559374336 + 167772160 + 128*S.MIB + 256*S.MIB
    monkeypatch.setattr(S, 'read_volumes', lambda: volumes(p.reserve_bytes+extra))
    g = S.RootSpaceGuard(p)
    proof = g.check()
    assert proof['stop_available_bytes'] == p.reserve_bytes+p.stop_margin_bytes
    assert proof['physical_reclaim_authorized'] is False
    assert proof['production_peak_bound_verified'] is False


def test_insufficient_space_rejected(monkeypatch):
    p = plan()
    monkeypatch.setattr(S, 'read_volumes', lambda: volumes(
        p.reserve_bytes+p.additional_screen_bytes()-1))
    with pytest.raises(S.SpaceBlocked, match='INSUFFICIENT_SCREEN'):
        S.RootSpaceGuard(p)


def test_drop_blocks_permanently_even_if_space_recovers(monkeypatch):
    p = plan()
    samples = iter((volumes(4*S.GIB), volumes(3*S.GIB), volumes(S.GIB)))
    monkeypatch.setattr(S, 'read_volumes', lambda: next(samples))
    g = S.RootSpaceGuard(p)
    assert g.check()['sampled_consumption_bytes'] == S.GIB
    with pytest.raises(S.SpaceBlocked, match='STOP_THRESHOLD'):
        g.check()
    assert g.evidence()['sampled_consumption_bytes'] == 3*S.GIB
    monkeypatch.setattr(S, 'read_volumes', lambda: volumes(4*S.GIB))
    with pytest.raises(S.SpaceBlocked, match='ALREADY_BLOCKED'):
        g.check()


def test_mount_identity_changes(monkeypatch):
    samples = iter((volumes(4*S.GIB), volumes(4*S.GIB, data=2049)))
    monkeypatch.setattr(S, 'read_volumes', lambda: next(samples))
    g = S.RootSpaceGuard(plan())
    with pytest.raises(S.SpaceBlocked, match='VOLUME_DRIFT'):
        g.check()
    assert g.evidence()['blocked'] is True


def test_failed_stat_blocks(monkeypatch):
    monkeypatch.setattr(S, 'read_volumes', lambda: volumes(4*S.GIB))
    g = S.RootSpaceGuard(plan())

    def fail():
        raise OSError('stat failed')

    monkeypatch.setattr(S, 'read_volumes', fail)
    with pytest.raises(OSError):
        g.check()
    assert g.evidence()['blocked'] is True


@pytest.mark.parametrize('changes', [
    {'relation': 'analytics.native_public_trade_events'},
    {'root_device': 2065}, {'reserve_bytes': S.GIB-1},
    {'table_oid': True}, {'wal_bytes': -1}, {'old_relation_bytes': S.GIB+1},
    {'temp_limit_kib': 128}, {'stop_margin_bytes': S.GIB},
])
def test_scope_and_limits_rejected(changes):
    with pytest.raises(S.SpaceBlocked):
        replace(plan(), **changes).additional_screen_bytes()


def test_second_profile_size_limit_and_first_limit_preserved():
    second = replace(plan(), relation=S.SECOND_RELATION, old_relation_bytes=1118347264)
    assert second.additional_screen_bytes() == 2*1118347264 + 167772160 + 384*S.MIB
    with pytest.raises(S.SpaceBlocked, match='HEAP_SPACE_LIMITS'):
        replace(second, old_relation_bytes=S.SECOND_MAX_BYTES+1).additional_screen_bytes()
    with pytest.raises(S.SpaceBlocked, match='HEAP_SPACE_LIMITS'):
        replace(second, relation=S.RELATION).additional_screen_bytes()


def test_third_profile_has_separate_size_cap():
    third = replace(plan(), relation=S.THIRD_RELATION, old_relation_bytes=1418321920)
    third.validate()
    with pytest.raises(S.SpaceBlocked, match='HEAP_SPACE_LIMITS'):
        replace(third, old_relation_bytes=S.THIRD_MAX_BYTES+1).validate()
    for relation in (S.RELATION, S.SECOND_RELATION):
        with pytest.raises(S.SpaceBlocked, match='HEAP_SPACE_LIMITS'):
            replace(third, relation=relation).validate()

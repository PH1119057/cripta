"""Advisory System-SSD screen and sampled stop threshold for exact heap R12.

No SQL, privilege escalation, service changes or job authorization. The
logical scratch measurement is not an upper bound on production WAL/sort.
The installed executor must independently verify that bound and arrange
bounded sampling/cancellation before executing DDL. A sampled threshold is
not a hard disk quota; writes between samples must be accounted for.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

MIB = 1024**2
GIB = 1024**3
RELATION = 'analytics.market_publications'
SECOND_RELATION = 'analytics.public_market_source_seconds'
SECOND_MAX_BYTES = 1152*MIB
THIRD_RELATION = 'analytics.native_public_trade_source_events'
THIRD_MAX_BYTES = 1536*MIB


def relation_limit(relation: str) -> int:
    """Closed profiles, not a caller-supplied size allowance."""
    if relation == RELATION:
        return GIB
    if relation == SECOND_RELATION:
        return SECOND_MAX_BYTES
    if relation == THIRD_RELATION:
        return THIRD_MAX_BYTES
    return 0


class SpaceBlocked(RuntimeError):
    pass


def need(condition: bool, reason: str) -> None:
    if not condition:
        raise SpaceBlocked(reason)


@dataclass(frozen=True)
class Volume:
    device: int
    available_bytes: int


def read_volumes() -> tuple[Volume, Volume]:
    """Fixed paths and actual unprivileged available bytes, not f_bfree."""
    result = []
    for path in ('/', '/data/cripta'):
        before = os.stat(path)
        fs = os.statvfs(path)
        after = os.stat(path)
        need(before.st_dev == after.st_dev, 'HEAP_SPACE_VOLUME_DRIFT')
        result.append(Volume(before.st_dev, fs.f_bavail * fs.f_frsize))
    return result[0], result[1]


@dataclass(frozen=True)
class Screen:
    relation: str
    table_oid: int
    relfilenode: int
    old_relation_bytes: int
    wal_bytes: int
    root_device: int
    data_device: int
    reserve_bytes: int
    growth_margin_bytes: int
    stop_margin_bytes: int
    temp_limit_kib: int = 128*1024

    def validate(self) -> None:
        need(relation_limit(self.relation) > 0, 'HEAP_SPACE_TARGET')
        need(all(type(v) is int and v > 0 for v in (
            self.table_oid, self.relfilenode, self.old_relation_bytes,
            self.root_device, self.data_device, self.reserve_bytes,
            self.growth_margin_bytes, self.stop_margin_bytes, self.temp_limit_kib))
            and type(self.wal_bytes) is int and self.wal_bytes >= 0,
            'HEAP_SPACE_NUMBERS')
        need(self.root_device != self.data_device and self.reserve_bytes >= GIB,
             'HEAP_SPACE_RESERVE_OR_DEVICE')
        need(self.temp_limit_kib == 128*1024 and self.old_relation_bytes <= relation_limit(self.relation)
             and self.stop_margin_bytes <= self.growth_margin_bytes,
             'HEAP_SPACE_LIMITS')

    def additional_screen_bytes(self) -> int:
        self.validate()
        # Existing reclaim_plan.py charges two old relation copies, current
        # WAL and growth margin. Add the explicit serial sort cap separately.
        # This intentionally overcharges existing WAL as a screening allowance;
        # it does NOT establish a physical WAL-generation upper bound.
        return (2*self.old_relation_bytes + self.wal_bytes
                + self.temp_limit_kib*1024 + self.growth_margin_bytes)


class RootSpaceGuard:
    """One immutable screen, monitored until the caller's final readback.

    This guard checks samples; it cannot interrupt a blocking SQL statement.
    It must not be bound as the sole production gate or used as a claim of
    certified peak consumption. On any failure the instance stays blocked.
    """

    def __init__(self, plan: Screen):
        self.plan = plan
        self.blocked = False
        extra = plan.additional_screen_bytes()
        root, data = read_volumes()
        self._identity(root, data)
        need(root.available_bytes >= plan.reserve_bytes + extra,
             'HEAP_SPACE_INSUFFICIENT_SCREEN')
        self.initial = self.minimum = root.available_bytes
        self.floor = max(plan.reserve_bytes + plan.stop_margin_bytes,
                         self.initial - extra + plan.stop_margin_bytes)
        self.samples = 1

    def _identity(self, root: Volume, data: Volume) -> None:
        need((root.device, data.device) == (self.plan.root_device, self.plan.data_device)
             and root.device != data.device, 'HEAP_SPACE_VOLUME_DRIFT')
        need(all(type(x.available_bytes) is int and x.available_bytes >= 0
                 for x in (root, data)), 'HEAP_SPACE_SAMPLE')

    def check(self) -> dict:
        need(not self.blocked, 'HEAP_SPACE_ALREADY_BLOCKED')
        try:
            root, data = read_volumes()
            self._identity(root, data)
            self.minimum = min(self.minimum, root.available_bytes)
            self.samples += 1
            need(root.available_bytes >= self.floor, 'HEAP_SPACE_STOP_THRESHOLD')
        except Exception:
            self.blocked = True
            raise
        return self.evidence()

    def evidence(self) -> dict:
        return {'relation': self.plan.relation, 'table_oid': self.plan.table_oid,
                'relfilenode': self.plan.relfilenode, 'root_device': self.plan.root_device,
                'data_device': self.plan.data_device,
                'initial_available_bytes': self.initial,
                'minimum_sampled_available_bytes': self.minimum,
                'sampled_consumption_bytes': self.initial-self.minimum,
                'stop_available_bytes': self.floor, 'sample_count': self.samples,
                'blocked': self.blocked, 'production_peak_bound_verified': False,
                'physical_reclaim_authorized': False}

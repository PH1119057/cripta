"""Bounded read-only disk audit and cleanup proposal; never executes cleanup."""
from __future__ import annotations

import argparse
import json
import os
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GIB = 1024**3
# Operational thresholds are data; this floor preserves the existing absolute safety screen.
MIB = 1024**2
MIN_EMERGENCY_RESERVE_MIB = 1024
CONFIG_PATH = Path(__file__).with_name('settings.json')
PERCENT_KEYS = ('target_usage_pct', 'maintenance_trigger_pct',
                'critical_usage_pct', 'emergency_usage_pct')
SYSTEM_KEYS = frozenset((*PERCENT_KEYS, 'monitoring_interval_seconds',
                         'emergency_reserve_mib', 'predictive_maintenance',
                         'diagnostics_interval_seconds'))


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('DUPLICATE_CONFIG_KEY')
        result[key] = value
    return result


def load_settings(path: Path = CONFIG_PATH) -> dict[str, Any]:
    with path.open('rb') as source:
        raw = source.read(65537)
    if len(raw) > 65536:
        raise ValueError('CONFIG_TOO_LARGE')
    data = json.loads(raw, object_pairs_hook=_unique_object)
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'system_ssd'}
            or type(data['schema_version']) is not int or data['schema_version'] != 1):
        raise ValueError('CONFIG_SCHEMA_INVALID')
    cfg = data['system_ssd']
    if not isinstance(cfg, dict) or set(cfg) != SYSTEM_KEYS:
        raise ValueError('SYSTEM_SSD_CONFIG_KEYS_INVALID')
    values = [cfg[k] for k in PERCENT_KEYS]
    if (any(type(v) is not int or not 0 < v < 100 for v in values)
            or not all(a < b for a, b in zip(values, values[1:]))):
        raise ValueError('SYSTEM_SSD_THRESHOLDS_INVALID')
    interval = cfg['monitoring_interval_seconds']
    reserve = cfg['emergency_reserve_mib']
    diagnostics = cfg['diagnostics_interval_seconds']
    if type(interval) is not int or not 60 <= interval <= 86400:
        raise ValueError('SYSTEM_SSD_INTERVAL_INVALID')
    if type(diagnostics) is not int or not interval <= diagnostics <= 86400:
        raise ValueError('SYSTEM_SSD_DIAGNOSTICS_INTERVAL_INVALID')
    if type(reserve) is not int or not MIN_EMERGENCY_RESERVE_MIB <= reserve <= 2**31:
        raise ValueError('SYSTEM_SSD_RESERVE_INVALID')
    if type(cfg['predictive_maintenance']) is not bool:
        raise ValueError('SYSTEM_SSD_PREDICTIVE_INVALID')
    return cfg


def system_policy(row: dict[str, Any], cfg: dict[str, Any],
                  previous: dict[str, Any] | None = None,
                  growth_per_day: int | None = None) -> dict[str, Any]:
    """Pure planning policy. A maintenance request never authorizes execution."""
    used = row['used_bytes']
    available = row['available_bytes']
    capacity = used + available  # df denominator excludes reserved ext4 blocks.
    if used < 0 or available < 0 or capacity <= 0:
        raise ValueError('SYSTEM_SSD_CAPACITY_INVALID')
    reserve = cfg['emergency_reserve_mib'] * MIB
    target, trigger, critical, emergency = (cfg[k] for k in PERCENT_KEYS)
    percent_numerator = 100 * used
    target_free = ((100 - target) * capacity + 99) // 100
    trigger_free = ((100 - trigger) * capacity + 99) // 100
    critical_free = ((100 - critical) * capacity + 99) // 100
    emergency_free = ((100 - emergency) * capacity + 99) // 100
    if target_free < reserve:
        raise ValueError('SYSTEM_SSD_TARGET_INCOMPATIBLE_WITH_RESERVE')
    same_volume = (previous is not None and previous.get('path') == row['path']
                   and previous.get('device') == row['device']
                   and previous.get('total_bytes') == row['total_bytes'])
    latched = (same_volume and previous.get('system_policy', {}).get(
        'maintenance_requested') is True and percent_numerator > target * capacity)
    forecast_seconds = None
    if growth_per_day is not None and growth_per_day > 0:
        forecast_seconds = max(0, available - max(trigger_free, 2 * GIB, reserve)) * 86400 / growth_per_day
    predicted = (cfg['predictive_maintenance'] and forecast_seconds is not None
                 and forecast_seconds <= cfg['monitoring_interval_seconds'])
    # Preserve previous absolute 1 GiB / 2 GiB and percentage reserve screens.
    # Configured thresholds can make these screens stricter, never weaker.
    if percent_numerator >= emergency * capacity or available < reserve:
        state = 'EMERGENCY'
    elif (percent_numerator >= critical * capacity or available < GIB
          or available * 100 < 5 * row['total_bytes']):
        state = 'CRITICAL'
    elif (percent_numerator >= trigger * capacity or available < 2 * GIB
          or available * 100 < 10 * row['total_bytes'] or latched or predicted):
        state = 'MAINTENANCE'
    elif percent_numerator > target * capacity:
        state = 'WATCH'
    else:
        state = 'NORMAL'
    return {'state': state, 'maintenance_requested': state in
            ('MAINTENANCE', 'CRITICAL', 'EMERGENCY'),
            'authorized': False, 'usage_pct': round(percent_numerator / capacity, 4),
            'df_usage_pct': (percent_numerator + capacity - 1) // capacity,
            'target_available_bytes': target_free, 'trigger_available_bytes': trigger_free,
            'critical_available_bytes': critical_free, 'emergency_available_bytes': emergency_free,
            'emergency_reserve_bytes': reserve,
            'bytes_to_target': max(0, max(target_free, reserve) - available),
            'forecast_seconds_to_maintenance': forecast_seconds,
            'predictive_trigger': predicted,
            'operation_specific_headroom_required': True}


ROOTS = {
    '/var/log': 'log_rotation_review',
    '/var/cache/apt/archives': 'apt_cache_review',
    '/tmp': 'temporary_file_owner_review',
    '/var/tmp': 'temporary_file_owner_review',
    '/var/lib/postgresql/16/main/pg_wal': 'postgres_managed_only',
    '/var/lib/postgresql/16/main': 'postgres_managed_only',
    '/srv/cripta/runtime': 'release_reference_review',
    '/srv/cripta/components': 'release_reference_review',
    '/srv/cripta/source_checkout': 'source_protected',
    '/data/cripta/backups/system': 'backup_restore_review',
    '/data/cripta/script_archive/release_backups': 'release_reference_review',
    '/data/cripta/jobs': 'completed_job_review',
    '/data/cripta/research': 'research_protected',
    '/data/cripta/datasets': 'research_protected',
}
PROBE_TARGETS = (
    'analytics.public_market_source_seconds', 'analytics.market_minutes',
    'analytics.market_publications', 'mayak_v2.snapshots',
    'analytics.native_public_trade_events', 'analytics.native_public_trade_source_events',
)
RELATIONS_SQL = """
SELECT s.relid::bigint, s.schemaname, s.relname,
       pg_total_relation_size(s.relid), pg_relation_size(s.relid),
       pg_indexes_size(s.relid),
       CASE WHEN c.reltoastrelid=0 THEN 0
            ELSE pg_total_relation_size(c.reltoastrelid) END,
       s.n_live_tup, s.n_dead_tup, s.n_mod_since_analyze,
       s.last_autovacuum, s.last_vacuum, s.last_analyze,
       c.reloptions, ts.spcname
  FROM pg_stat_user_tables s JOIN pg_class c ON c.oid=s.relid
  LEFT JOIN pg_tablespace ts ON ts.oid=c.reltablespace
 WHERE c.relkind IN ('r','m')
 ORDER BY 4 DESC, s.relid LIMIT 50
"""
FIELDS = ('oid', 'schema', 'table', 'total_bytes', 'heap_bytes', 'index_bytes',
          'toast_total_bytes', 'estimated_live_rows', 'estimated_dead_rows',
          'modified_since_analyze', 'last_autovacuum', 'last_vacuum', 'last_analyze',
          'reloptions', 'tablespace')


def filesystem(path: str) -> dict[str, Any]:
    s = os.statvfs(path)
    total = s.f_blocks * s.f_frsize
    available = s.f_bavail * s.f_frsize
    used = (s.f_blocks - s.f_bfree) * s.f_frsize
    ratio = available / total if total else 0
    level = ('CRITICAL' if available < GIB or ratio < .05 else
             'WARNING' if available < 2 * GIB or ratio < .10 else 'OK')
    return {'path': path, 'device': os.stat(path).st_dev, 'total_bytes': total,
            'available_bytes': available, 'used_bytes': used,
            'free_bytes': s.f_bfree * s.f_frsize,
            'inodes_available': s.f_favail, 'level': level}


def scan_tree(path: str, seconds: float = 1.0, limit: int = 20000) -> dict[str, Any]:
    """Allocated blocks, one device, no symlinks, bounded entries/time; partial is explicit."""
    deadline = time.monotonic() + seconds
    allocated = apparent = visited = errors = skipped = 0
    seen: set[tuple[int, int]] = set()
    complete = True
    try:
        root = os.lstat(path)
        if not stat.S_ISDIR(root.st_mode):
            raise NotADirectoryError(path)
        stack = [path]
        while stack and complete:
            current = stack.pop()
            if visited >= limit or time.monotonic() >= deadline:
                complete = False
                break
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        if visited >= limit or time.monotonic() >= deadline:
                            complete = False
                            break
                        visited += 1
                        try:
                            s = entry.stat(follow_symlinks=False)
                            if s.st_dev != root.st_dev or stat.S_ISLNK(s.st_mode):
                                skipped += 1
                                continue
                            if stat.S_ISDIR(s.st_mode):
                                stack.append(entry.path)
                            elif stat.S_ISREG(s.st_mode):
                                key = (s.st_dev, s.st_ino)
                                if key not in seen:
                                    seen.add(key)
                                    allocated += s.st_blocks * 512
                                    apparent += s.st_size
                            else:
                                skipped += 1
                        except OSError:
                            errors += 1
            except OSError:
                errors += 1
    except OSError:
        errors += 1
    return {'path': path, 'allocated_file_bytes': allocated, 'apparent_file_bytes': apparent,
            'entries_examined': visited, 'errors': errors, 'skipped': skipped,
            'complete': complete and errors == 0,
            'reclaimable_bytes': None,
            'status': 'MEASURED' if complete and not errors else 'PARTIAL'}


def database(conn: Any, probe: str | None = None) -> dict[str, Any]:
    # Do not infer privileges or turn a diagnostics connection into a writer.
    if not conn.autocommit:
        raise RuntimeError('PG_AUTOCOMMIT_REQUIRED')
    identity = conn.execute("SELECT current_database(), current_user, session_user, "
                            "current_setting('transaction_read_only'), "
                            "current_setting('server_version_num')::int, "
                            "pg_is_in_recovery(), pg_database_size(current_database())").fetchone()
    if (identity is None or identity[:4] != ('cripta', 'cripta', 'cripta', 'on')
            or not 160000 <= identity[4] < 170000 or identity[5]):
        raise RuntimeError('PG_READ_ONLY_IDENTITY_MISMATCH')
    rows = [dict(zip(FIELDS, row, strict=True)) for row in conn.execute(RELATIONS_SQL)]
    extensions = dict(conn.execute("SELECT name, installed_version FROM pg_available_extensions "
                                   "WHERE name IN ('pgstattuple','pg_freespacemap')").fetchall())
    settings = {name: {'value': value, 'unit': unit} for name, value, unit in conn.execute(
        "SELECT name, setting, unit FROM pg_settings WHERE name IN "
                                 "('autovacuum','autovacuum_vacuum_threshold',"
                                 "'autovacuum_vacuum_scale_factor','max_wal_size','min_wal_size',"
                                 "'archive_mode')")}
    active = conn.execute('SELECT count(*) FROM pg_stat_progress_vacuum').fetchone()[0]
    result: dict[str, Any] = {'database_bytes': identity[6], 'version': identity[4],
                              'read_only': True,
              'relations': rows, 'extensions': extensions, 'settings': settings,
              'visible_vacuum_jobs': active, 'wal_bytes': None, 'wal_status': 'UNKNOWN',
              'bloat_probe': {'status': 'NOT_REQUESTED'}}
    import psycopg
    try:
        result['wal_bytes'] = conn.execute('SELECT coalesce(sum(size),0)::bigint '
                                           'FROM pg_ls_waldir()').fetchone()[0]
        result['wal_status'] = 'MEASURED'
    except psycopg.Error as exc:
        result['wal_status'] = 'UNAVAILABLE:' + str(exc.sqlstate)
    if probe is not None:
        if probe not in PROBE_TARGETS:
            raise ValueError('PROBE_TARGET_NOT_ALLOWLISTED')
        if not extensions.get('pgstattuple'):
            result['bloat_probe'] = {'target': probe, 'status': 'EXTENSION_NOT_INSTALLED'}
        else:
            from psycopg import sql
            try:
                schema = conn.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n "
                                      "ON n.oid=e.extnamespace WHERE e.extname='pgstattuple'") \
                    .fetchone()[0]
                query = sql.SQL('SELECT table_len, scanned_percent, dead_tuple_len, '
                                'approx_free_space FROM {}.pgstattuple_approx(%s::regclass)') \
                    .format(sql.Identifier(schema))
                size, scanned, dead, free = conn.execute(query, (probe,)).fetchone()
                result['bloat_probe'] = {'target': probe, 'status': 'HEAP_APPROX_ONLY',
                                         'table_bytes': size, 'scanned_percent': scanned,
                                         'dead_tuple_bytes': dead, 'approx_free_bytes': free}
            except psycopg.Error as exc:
                result['bloat_probe'] = {'target': probe,
                                         'status': 'UNAVAILABLE:' + str(exc.sqlstate)}
    return result


def proposals(db: dict[str, Any], available: int, reserve: int = GIB) -> list[dict[str, Any]]:
    """Screening only: neither estimates nor headroom authorize a physical rewrite."""
    items = []
    for r in db['relations']:
        live, dead = r['estimated_live_rows'], r['estimated_dead_rows']
        ratio = dead / (live + dead) if live + dead else None
        required = r['total_bytes'] + max(GIB, reserve)
        screen = ('TABLESPACE_REVIEW_REQUIRED' if r.get('tablespace') not in (None, 'pg_default')
                  else 'INSUFFICIENT_HEADROOM' if available < required
                  else 'ADDITIONAL_GATES_REQUIRED')
        items.append({'relation': r['schema'] + '.' + r['table'],
                      'dead_row_ratio_estimate': ratio, 'physical_reclaim_bytes': None,
                      'rewrite_screen_bytes': required,
                      'rewrite_screen': screen,
                      'next': 'MEASURE_BLOAT_AND_REVIEW_CONSUMERS', 'authorized': False})
    return items


def trend(previous: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    elapsed = (datetime.fromisoformat(current['utc']) - datetime.fromisoformat(previous['utc'])) \
        .total_seconds()
    if not 60 <= elapsed <= 31 * 86400:
        raise ValueError('SAMPLE_INTERVAL_TOO_SHORT_OR_REVERSED')
    prior = {x['path']: x for x in previous['filesystems']}
    result = []
    for row in current['filesystems']:
        old = prior.get(row['path'])
        if not old or old['device'] != row['device'] or old['total_bytes'] != row['total_bytes']:
            continue
        rate = (old['available_bytes'] - row['available_bytes']) * 86400 / elapsed
        result.append({'path': row['path'], 'consumption_bytes_per_day': round(rate),
                       'days_to_1gib': max(0, row['available_bytes'] - GIB) / rate
                       if rate > 0 else None, 'sample_seconds': elapsed})
    return result


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument('--probe', choices=PROBE_TARGETS)
    parser.add_argument('--previous', type=Path, help='prior JSON snapshot, read only')
    parser.add_argument('--config', type=Path, default=CONFIG_PATH,
                        help='validated read-only settings JSON')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('run as unprivileged cripta actor')
    try:
        cfg = load_settings(args.config)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        parser.error('SETTINGS_INVALID: ' + str(exc))
    import psycopg
    report: dict[str, Any] = {'schema_version': 1, 'utc': datetime.now(UTC).isoformat(),
                              'mode': 'READ_ONLY', 'filesystems': [],
                              'path_sizes_additive': False, 'system_ssd_settings': cfg}
    for path in ('/', '/data/cripta'):
        try:
            report['filesystems'].append(filesystem(path))
        except OSError:
            report.setdefault('errors', []).append('FILESYSTEM_UNAVAILABLE:' + path)
    try:
        with psycopg.connect(host='/var/run/postgresql', port=5432, dbname='cripta',
                             user='cripta', connect_timeout=3, autocommit=True,
                             options='-c default_transaction_read_only=on '
                             '-c statement_timeout=5000 -c lock_timeout=1000 '
                             '-c search_path=pg_catalog') as conn:
            report['postgres'] = database(conn, args.probe)
    except (psycopg.Error, RuntimeError) as exc:
        report.setdefault('errors', []).append('POSTGRES_UNAVAILABLE:' + type(exc).__name__)
    report['paths'] = [{**scan_tree(path), 'proposal': action, 'authorized': False}
                       for path, action in ROOTS.items()]
    if 'postgres' in report and report['filesystems']:
        root = next((x for x in report['filesystems'] if x['path'] == '/'), None)
        if root:
            report['postgres_proposals'] = proposals(report['postgres'], root['available_bytes'],
                                                         cfg['emergency_reserve_mib'] * MIB)
    previous = None
    if args.previous:
        try:
            with args.previous.open('rb') as source:
                raw = source.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError('PREVIOUS_REPORT_TOO_LARGE')
            candidate = json.loads(raw)
            report['trend'] = trend(candidate, report)
            previous = candidate
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            report.setdefault('errors', []).append('PREVIOUS_REPORT_INVALID')
    root = next((x for x in report['filesystems'] if x['path'] == '/'), None)
    if root is not None:
        try:
            prior = next((x for x in previous['filesystems'] if x['path'] == '/'), None) if previous else None
            rate = next((x['consumption_bytes_per_day'] for x in report.get('trend', [])
                         if x['path'] == '/'), None)
            root['system_policy'] = system_policy(root, cfg, prior, rate)
            state = root['system_policy']['state']
            root['level'] = ('CRITICAL' if state in ('CRITICAL', 'EMERGENCY') else
                             'WARNING' if state == 'MAINTENANCE' else root['level'])
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            report.setdefault('errors', []).append('SYSTEM_SSD_POLICY_INVALID')
    print(json.dumps(report, default=str, sort_keys=True))
    return int(bool(report.get('errors')))


if __name__ == '__main__':
    raise SystemExit(main())

"""Monitor-to-reclaim coordination. An advisory request is not permission."""
from __future__ import annotations

from datetime import datetime
from typing import Any

if __package__:
    from . import audit, reclaim_plan
else:
    import audit  # type: ignore[no-redef]
    import reclaim_plan  # type: ignore[no-redef]

GIB = 1024**3
MIB = 1024**2


def validate_policy(policy: dict[str, Any]) -> dict[str, Any]:
    bounds = {'schema_version': (1, 1), 'min_unused_mib': (1, 16384),
              'min_unused_pct': (1, 100), 'growth_margin_mib': (256, 16384),
              'diagnostics_interval_seconds': (900, 86400)}
    if set(policy) != set(bounds) or any(type(policy[k]) is not int
            or not lo <= policy[k] <= hi for k, (lo, hi) in bounds.items()):
        raise ValueError('RECLAIM_SETTINGS_INVALID')
    return policy


def request(sample: dict[str, Any], cfg: dict[str, Any],
            root: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Recalculate capacity independently; never trust sample authorization."""
    current = audit.system_policy(root, cfg)
    result = {'requested': current['maintenance_requested'], 'monitor_status': 'UNVERIFIED',
              'independent_policy': current, 'authorized': False}
    try:
        at = datetime.fromisoformat(sample['utc'])
        prior = next(x for x in sample['filesystems'] if x['path'] == '/')
        if (sample['schema_version'] != 1 or sample['mode'] != 'READ_ONLY_MONITOR'
                or sample['system_ssd_settings'] != cfg
                or not 0 <= (now-at).total_seconds() <= 2*cfg['monitoring_interval_seconds']+60
                or prior['device'] != root['device'] or prior['total_bytes'] != root['total_bytes']
                or prior['system_policy']['authorized'] is not False):
            return result
        result['monitor_status'] = 'FRESH_ADVISORY'
        # Only an advisory signal. A forged latch cannot grant a write, and
        # cannot suppress an independently observed high-water condition.
        if (prior['system_policy']['maintenance_requested'] is True
                and current['bytes_to_target'] > 0):
            result['requested'] = True
    except (KeyError, TypeError, ValueError, StopIteration, AttributeError):
        pass
    return result


def select(reports: list[dict[str, Any]], cfg: dict[str, Any], policy: dict[str, Any],
           signal: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    plans = [reclaim_plan.plan(
        report, cfg, now=now, maintenance_requested=signal['requested'],
        min_unused_bytes=policy['min_unused_mib']*MIB,
        min_unused_pct=policy['min_unused_pct'],
        growth_margin_bytes=policy['growth_margin_mib']*MIB,
    ) for report in reports]
    result: dict[str, Any] = {'status': 'DIAGNOSTICS_INCOMPLETE', 'candidate': None,
                              'plans': plans, 'heap_candidate': None, 'authorized': False}
    if not signal['requested']:
        result['status'] = 'WATCH_ONLY'
        return result
    if signal['monitor_status'] != 'FRESH_ADVISORY':
        result['status'] = 'MONITOR_SIGNAL_UNVERIFIED'
        return result
    if (len(reports) != 2 or {x.get('group') for x in reports} != {'market', 'native_private'}
            or any(x['status'] != 'REVIEW_REQUIRED' for x in plans)):
        return result
    heap_candidates = [item for plan in plans for item in plan['heap_candidates']
                       if item['screen'] == 'ADDITIONAL_GATES_REQUIRED']
    if heap_candidates:
        result['heap_candidate'] = max(
            heap_candidates, key=lambda x: x['internal_approx_free_bytes'])
    candidates = [item for plan in plans for item in plan['candidates']
                  if item['screen'] == 'ADDITIONAL_GATES_REQUIRED']
    if not candidates:
        result['status'] = ('HEAP_GATE_PROVIDER_REQUIRED' if heap_candidates
                            else 'NO_ELIGIBLE_INDEX')
        return result
    result['candidate'] = max(candidates, key=lambda x: x['internal_unused_page_bytes'])
    result['status'] = 'GATE_PROVIDER_REQUIRED'
    return result


def execute_selected(conn: Any, selection: dict[str, Any], limits: Any, gate: Any,
                     *, expected_role: str = 'postgres') -> dict[str, Any]:
    """Trusted binding must supply independent gates and durable journal.

    Never called by the read-only production readiness service. No booleans
    from a monitor, planner, or report can substitute for Gate.before().
    """
    from .reclaim_executor import Target, reindex_one, ReclaimBlocked
    if selection.get('status') != 'GATE_PROVIDER_REQUIRED' or not selection.get('candidate'):
        raise ReclaimBlocked('NO_ELIGIBLE_FRESH_REQUEST')
    item = selection['candidate']
    target = Target(item['relation'], item['table_oid'], item['oid'], item['relfilenode'],
                    item['index_schema'], item['index_name'], item['definition'])
    return reindex_one(conn, target, limits, gate, expected_role=expected_role)


def select_exact_heap(report: dict[str, Any], cfg: dict[str, Any], policy: dict[str, Any],
                      signal: dict[str, Any], target: Any, *, now: datetime) -> dict[str, Any]:
    """On-demand fresh selection for one already reviewed heap target.

    Periodic readiness may rank other relations. It must not substitute them
    for a fixed job. The report is freshly collected by the postgres actor;
    this function is advisory and never supplies the actual gate.
    """
    result: dict[str, Any] = {'status': 'EXACT_HEAP_NOT_ELIGIBLE', 'heap_candidate': None,
                              'authorized': False}
    if (not signal.get('requested') or signal.get('monitor_status') != 'FRESH_ADVISORY'
            or report.get('group') != reclaim_plan.heap_diagnostic_group(target.relation)):
        return result
    plan = reclaim_plan.plan(report, cfg, now=now, maintenance_requested=True,
                             min_unused_bytes=policy['min_unused_mib']*MIB,
                             min_unused_pct=policy['min_unused_pct'],
                             growth_margin_bytes=policy['growth_margin_mib']*MIB)
    result['plan_status'] = plan['status']
    if plan['status'] != 'REVIEW_REQUIRED':
        return result
    items = [x for x in plan['heap_candidates'] if
             (x['relation'], x['table_oid'], x['relfilenode'], x['current_bytes']) ==
             (target.relation, target.table_oid, target.relfilenode, target.current_bytes)
             and x['screen'] == 'ADDITIONAL_GATES_REQUIRED']
    if len(items) == 1:
        result.update(status='HEAP_GATE_PROVIDER_REQUIRED', heap_candidate=items[0])
    return result


def execute_heap_selected(conn: Any, selection: dict[str, Any], limits: Any, gate: Any,
                          *, expected_role: str = 'postgres') -> dict[str, Any]:
    """Separate offline heap path; the trusted gate, not selection, authorizes it."""
    from .reclaim_executor import HeapTarget, ReclaimBlocked, rewrite_heap_one

    item = selection.get('heap_candidate')
    if (selection.get('status') not in ('HEAP_GATE_PROVIDER_REQUIRED', 'GATE_PROVIDER_REQUIRED')
            or not item or item.get('method') != 'VACUUM_FULL_OFFLINE_REVIEW'
            or item.get('screen') != 'ADDITIONAL_GATES_REQUIRED'):
        raise ReclaimBlocked('NO_ELIGIBLE_FRESH_HEAP_REQUEST')
    target = HeapTarget(item['relation'], item['table_oid'], item['relfilenode'],
                        item['current_bytes'])
    return rewrite_heap_one(conn, target, limits, gate, expected_role=expected_role)

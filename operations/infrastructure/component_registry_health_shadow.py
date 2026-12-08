"""Fixed read-only Lifecycle owner-health shadow for directed registry migration.

A legacy status cohort is not an executable identity. The controller must
independently attest the physical provider releases and Exit compatibility
binding before calling this helper. No runtime ARM guard or status writer is
called; there is no activation authority.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, cast

from bybit_workbench.component_compatibility_registry import (
    ComponentRelease,
    ResolutionState,
    resolve_receipt_input,
)
from bybit_workbench.p90_component_contracts import EXIT_STATUS, OBSERVER_STATUS

_LEGACY_BLOB = "3c22371764f48f680ec3420e6e59b8a5e457d2c8"
_OBSERVER_PATH = "/var/lib/cripta/universal_entry_observer/status.json"
_EXIT_PATH = "/var/lib/cripta-p90-r06-exit/status.json"
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_SCOPE = (
    ("observer-status", "ENTRY_OBSERVER", OBSERVER_STATUS, "_entry_source_health", _OBSERVER_PATH),
    ("exit-status", "EXIT", EXIT_STATUS, "_p90_exit_owner_health", _EXIT_PATH),
)


class HealthShadowBlocked(RuntimeError):
    pass


def _need(condition: bool, code: str) -> None:
    if not condition:
        raise HealthShadowBlocked("HEALTH_SHADOW_" + code)


def _blob(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _historical_readers(
    installed: bytes, reviewed: bytes, snapshots: Mapping[str, bytes],
) -> dict[str, Callable[..., tuple[bool, str]]]:
    """Execute only the two byte-verified historical read-only predicates."""
    _need(installed == reviewed and _blob(installed) == _LEGACY_BLOB, "READER_IDENTITY")
    try:
        tree = ast.parse(installed.decode("utf-8"))
    except (UnicodeError, SyntaxError) as exc:
        raise HealthShadowBlocked("HEALTH_SHADOW_READER_FORMAT") from exc
    names = {row[3] for row in _SCOPE}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    _need(len(nodes) == 2 and {n.name for n in nodes} == names
          and all(not n.decorator_list for n in nodes), "READER_SCOPE")

    class SnapshotPath:
        def __init__(self, path: str):
            _need(path in snapshots, "SNAPSHOT_PATH")
            self.path = path

        def read_text(self, *, encoding: str) -> str:
            _need(encoding == "utf-8", "SNAPSHOT_ENCODING")
            return snapshots[self.path].decode(encoding)

    namespace: dict[str, Any] = {
        "Path": SnapshotPath, "json": json, "UTC": UTC, "datetime": datetime,
        "OWNER_ARM_STAGE_RELOAD_REASON": "P90_REAL_OWNER_ARM_STAGE_RELOAD",
    }
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(module, "<verified-lifecycle-health-readers>", "exec"), namespace)
    return {name: cast(Callable[..., tuple[bool, str]], namespace[name]) for name in names}


def attest_lifecycle_owner_health(
    *, consumer: ComponentRelease, providers: Mapping[str, ComponentRelease],
    receipt: bytes, legacy_cohort: str, verified_exit_cohort: str,
    installed_reader: bytes, reviewed_reader: bytes, snapshots: Mapping[str, bytes],
    observed_at: datetime,
) -> tuple[dict[str, Any], ...]:
    """Compare owner-health predicates on identical frozen observations.

    The independently verified Exit process binding supplies its historical
    status cohort. It is never derived from the status payload. Only the
    selected Observer executable identity replaces the legacy shared cohort
    comparison. Exit's existing cohort check remains intact until its
    provider emits an independently attestable executable identity.
    """
    _need(consumer.component_id == "LIFECYCLE_SUPERVISOR"
          and set(providers) == {"ENTRY_OBSERVER", "EXIT"}
          and all(name == p.component_id for name, p in providers.items())
          and set(snapshots) == {_OBSERVER_PATH, _EXIT_PATH}, "SCOPE")
    _need(_SHA.fullmatch(legacy_cohort) is not None
          and _SHA.fullmatch(verified_exit_cohort) is not None, "COHORT")
    _need(observed_at.utcoffset() is not None, "CLOCK")
    _need(all(0 < len(raw) <= 256 * 1024 for raw in snapshots.values()), "SNAPSHOT_SIZE")
    readers = _historical_readers(installed_reader, reviewed_reader, snapshots)
    try:
        body = json.loads(receipt)
        _need(isinstance(body, dict) and _canonical(body) == receipt, "RECEIPT_FORMAT")
    except (ValueError, UnicodeError) as exc:
        raise HealthShadowBlocked("HEALTH_SHADOW_RECEIPT_FORMAT") from exc
    rows = []
    for lane, component, contract, reader_name, path in _SCOPE:
        provider = providers[component]
        decision = resolve_receipt_input(
            receipt=body, consumer=consumer,
            requirement=contract.requires(consumer, lane, component),
        )
        _need(decision.state == ResolutionState.COMPATIBLE
              and decision.provider == provider, "PROVIDER_SELECTION")
        try:
            status = json.loads(snapshots[path])
            _need(isinstance(status, dict), "STATUS_FORMAT")
            timestamp = datetime.fromisoformat(status[
                "updated_at" if component == "ENTRY_OBSERVER" else "observed_at"
            ])
            _need(timestamp.utcoffset() is not None, "STATUS_CLOCK")
        except (ValueError, UnicodeError, KeyError, TypeError) as exc:
            raise HealthShadowBlocked("HEALTH_SHADOW_STATUS_FORMAT") from exc
        reader = readers[reader_name]
        old = reader(loaded_commit=legacy_cohort, now=observed_at)
        expected = provider.source_commit if component == "ENTRY_OBSERVER" else verified_exit_cohort
        new = reader(loaded_commit=expected, now=observed_at)
        if component == "ENTRY_OBSERVER":
            sensor = status.get("sensor_status")
            _need(status.get("source_commit") == provider.source_commit
                  and status.get("state") == "R06_PG_NO_ORDER_SOURCE_ONLY"
                  and status.get("trading_effect") == "NONE"
                  and isinstance(sensor, dict) and sensor.get("financial_ready") is False,
                  "OBSERVER_SOURCE_ONLY")
            _need(new == (True, "READY"), "OBSERVER_NOT_READY")
            # A changed verdict must be explained solely by the original
            # shared-executable equality check. Preserve every other predicate.
            _need(old[0] == (legacy_cohort == provider.source_commit),
                  "OBSERVER_UNEXPLAINED_DIVERGENCE")
            kind = "OBSERVER_SELECTED_SOURCE_ONLY"
        else:
            _need(status.get("release_commit") == verified_exit_cohort
                  and old == new and new[0], "EXIT_LEGACY_BINDING_UNVERIFIED")
            kind = "EXIT_VERIFIED_LEGACY_STATUS_BINDING"
        rows.append({
            "consumer": consumer.component_id, "lane": lane, "contract_id": contract.contract_id,
            "consumer_release": asdict(consumer), "provider_release": asdict(provider),
            "generation_id": decision.generation_id,
            "receipt_sha256": hashlib.sha256(receipt).hexdigest(),
            "status_sha256": hashlib.sha256(snapshots[path]).hexdigest(),
            "reader_sha256": hashlib.sha256(installed_reader).hexdigest(),
            "status_observed_at": timestamp.isoformat(), "checked_at": observed_at.isoformat(),
            "legacy_cohort": legacy_cohort, "verified_status_commit": expected,
            "legacy_ready": old[0], "directed_ready": new[0],
            "legacy_detail": old[1], "directed_detail": new[1],
            "evidence_kind": kind, "trading_effect": "NONE", "activation_authority": False,
        })
    return tuple(rows)

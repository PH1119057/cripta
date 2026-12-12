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
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from bybit_workbench.component_compatibility_registry import (
    ComponentRelease,
    ResolutionState,
    resolve_receipt_input,
)
from bybit_workbench.p90_component_contracts import ENTRY_HEALTH, EXIT_STATUS, OBSERVER_STATUS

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

# The fixed initial-migration account scope is the same as technical PREARM.
# These blobs identify the reviewed historical consumer predicates, not the
# current source head or the consumer's entire executable closure.
_ENTRY_READER_BLOBS = {
    "GATEWAY": "09b390e26bcd5a2faffca84ac34ff9a57a22ba33",
    "LIFECYCLE_SUPERVISOR": "5751c2c7451affb00621fd483f8b982b0f32a91d",
}
_ENTRY_ROUTES = {
    "ENTRY_MAIN": ("main", "ta-2122c81ecff14f3b85b102db605212f7",
                   "ac-ed73de20410548d6841aeafa5f196f70"),
    "ENTRY_SUB": ("sub", "ta-853ac5fcd58185697396d33cd57459fa",
                  "ac-ec57819f875f1bfd929a382d6dc8a125"),
}
ENTRY_HEALTH_KIND = "ENTRY_ACCOUNT_HEALTH_PARITY"


def entry_health_lanes() -> frozenset[tuple[str, str]]:
    return frozenset((consumer, "entry-" + route[0] + "-health")
                     for consumer in _ENTRY_READER_BLOBS for route in _ENTRY_ROUTES.values())


def _entry_health_positive(
    row: Mapping[str, Any], *, provider: ComponentRelease,
    checked_at: datetime, cohort: str,
) -> None:
    """Positive intersection of the historical Gateway/Lifecycle predicates.

    Lifecycle's historical age check has only a lower bound. Gateway also
    requires exact connector and nonfuture timestamp. Require both here.
    No evaluation or execution of the ARM guard (which can write incidents).
    This initial backfill does not dispose of an Entry-health cohort mismatch.
    """
    _, account, connector = _ENTRY_ROUTES[provider.component_id]
    _need(row.get("trading_account_id") == account
          and row.get("account_connector_id") == connector
          and row.get("release_commit") == provider.source_commit == cohort
          and row.get("state") == "READY", "ENTRY_ACCOUNT_IDENTITY_OR_STATE")
    try:
        observed = datetime.fromisoformat(row["observed_at"])
        _need(checked_at.utcoffset() is not None and observed.utcoffset() is not None
              and 0 <= (checked_at - observed).total_seconds() <= 8, "ENTRY_ACCOUNT_FRESHNESS")
    except (KeyError, TypeError, ValueError) as exc:
        raise HealthShadowBlocked("HEALTH_SHADOW_ENTRY_ACCOUNT_CLOCK") from exc


def attest_entry_account_health(
    connection: Any, *, consumers: Mapping[str, ComponentRelease],
    providers: Mapping[str, ComponentRelease], receipts: Mapping[str, bytes],
    installed_readers: Mapping[str, bytes], reviewed_readers: Mapping[str, bytes],
    verified_legacy_cohorts: Mapping[str, str], observed_at: datetime,
) -> tuple[dict[str, Any], ...]:
    """Fixed four-lane positive shadow on one read-only PostgreSQL snapshot.

    The controller independently proves the actual loaded artifacts, reader
    bytes and historical financial cohorts before calling this function.
    Health is neither signed account proof nor financial authorization.
    """
    _need(set(consumers) == set(receipts) == set(installed_readers) ==
          set(reviewed_readers) == set(verified_legacy_cohorts) == set(_ENTRY_READER_BLOBS)
          and set(providers) == set(_ENTRY_ROUTES)
          and all(name == release.component_id for name, release in
                  (*consumers.items(), *providers.items())), "ENTRY_ACCOUNT_SCOPE")
    _need(connection.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
          and connection.execute("SHOW transaction_read_only").fetchone() == ("on",),
          "ENTRY_ACCOUNT_ATOMIC_READ_ONLY")
    for name, blob in _ENTRY_READER_BLOBS.items():
        _need(installed_readers[name] == reviewed_readers[name]
              and _blob(installed_readers[name]) == blob, "ENTRY_ACCOUNT_READER_IDENTITY")
        _need(_SHA.fullmatch(verified_legacy_cohorts[name]) is not None,
              "ENTRY_ACCOUNT_COHORT")
    selected = {}
    generation = None
    for consumer_id, consumer in consumers.items():
        raw = receipts[consumer_id]
        body = json.loads(raw)
        _need(isinstance(body, dict) and _canonical(body) == raw, "ENTRY_ACCOUNT_RECEIPT")
        for provider_id, provider in providers.items():
            lane = "entry-" + _ENTRY_ROUTES[provider_id][0] + "-health"
            decision = resolve_receipt_input(
                receipt=body, consumer=consumer,
                requirement=ENTRY_HEALTH.requires(consumer, lane, provider_id),
            )
            _need(decision.state == ResolutionState.COMPATIBLE and decision.provider == provider
                  and (generation is None or generation == decision.generation_id),
                  "ENTRY_ACCOUNT_SELECTED_PROVIDER")
            generation = decision.generation_id
            selected[(consumer_id, provider_id)] = lane

    evidence = []
    for provider_id, provider in sorted(providers.items()):
        _, account, connector = _ENTRY_ROUTES[provider_id]
        rows = connection.execute(
            """SELECT trading_account_id,account_connector_id,release_commit,state,detail,observed_at
                 FROM runtime.entry_consumer_health WHERE trading_account_id=%s""",
            (account,),
        ).fetchall()
        _need(len(rows) == 1 and len(rows[0]) == 6, "ENTRY_ACCOUNT_ROW")
        actual_account, actual_connector, commit, state, detail, timestamp = rows[0]
        _need(isinstance(timestamp, datetime) and timestamp.utcoffset() is not None,
              "ENTRY_ACCOUNT_CLOCK")
        row = {
            "trading_account_id": actual_account, "account_connector_id": actual_connector,
            "release_commit": commit, "state": state, "observed_at": timestamp.isoformat(),
            "detail_sha256": hashlib.sha256(str(detail).encode("utf-8")).hexdigest(),
        }
        _need(actual_connector == connector, "ENTRY_ACCOUNT_CONNECTOR")
        for consumer_id, consumer in sorted(consumers.items()):
            cohort = verified_legacy_cohorts[consumer_id]
            _entry_health_positive(row, provider=provider, checked_at=observed_at, cohort=cohort)
            evidence.append({
                "consumer": consumer_id, "lane": selected[(consumer_id, provider_id)],
                "contract_id": ENTRY_HEALTH.contract_id, "generation_id": generation,
                "consumer_release": asdict(consumer), "provider_release": asdict(provider),
                "receipt_sha256": hashlib.sha256(receipts[consumer_id]).hexdigest(),
                "reader_blob": _ENTRY_READER_BLOBS[consumer_id], "legacy_cohort": cohort,
                "checked_at": observed_at.isoformat(), "health_row": row,
                "legacy_ready": True, "directed_ready": True, "trading_effect": "NONE",
                "activation_authority": False, "evidence_kind": ENTRY_HEALTH_KIND,
            })
    return tuple(evidence)


def verify_entry_health_shadow(
    plan: Any, legacy: Mapping[tuple[str, str], str],
    reviewed_lanes: frozenset[tuple[str, str]],
    evidence: tuple[Mapping[str, Any], ...],
) -> None:
    """Admission readback: all four fixed lanes, exact receipt and same rows."""
    from component_registry_receipts import parse

    scope = entry_health_lanes() & reviewed_lanes
    _need(not scope or scope == entry_health_lanes(), "ENTRY_ACCOUNT_SCOPE")
    members = parse(plan.index)["members"]
    receipts = dict(plan.receipts)
    seen = set()
    snapshots: dict[str, Mapping[str, Any]] = {}
    common = None
    for proof in evidence:
        consumer_id, lane = proof.get("consumer"), proof.get("lane")
        _need(isinstance(consumer_id, str) and isinstance(lane, str), "ENTRY_ACCOUNT_SCOPE")
        key = (consumer_id, lane)
        _need(key in scope and key not in seen, "ENTRY_ACCOUNT_SCOPE")
        provider_id = next(name for name, route in _ENTRY_ROUTES.items()
                           if lane == "entry-" + route[0] + "-health")
        consumer = ComponentRelease(**members[consumer_id]["release"])
        provider = ComponentRelease(**members[provider_id]["release"])
        raw = receipts[consumer_id]
        decision = resolve_receipt_input(
            receipt=parse(raw), consumer=consumer,
            requirement=ENTRY_HEALTH.requires(consumer, lane, provider_id),
        )
        _need(proof.get("evidence_kind") == ENTRY_HEALTH_KIND
              and proof.get("generation_id") == decision.generation_id == plan.generation_id
              and decision.state == ResolutionState.COMPATIBLE and decision.provider == provider
              and proof.get("consumer_release") == asdict(consumer)
              and proof.get("provider_release") == asdict(provider)
              and proof.get("contract_id") == ENTRY_HEALTH.contract_id
              and proof.get("receipt_sha256") == members[consumer_id]["receipt_digest"]
              and proof.get("receipt_sha256") == hashlib.sha256(raw).hexdigest()
              and proof.get("reader_blob") == _ENTRY_READER_BLOBS[consumer_id],
              "ENTRY_ACCOUNT_EVIDENCE_IDENTITY")
        _need(legacy[key] == "COMPATIBLE" and proof.get("legacy_ready") is True
              and proof.get("directed_ready") is True and proof.get("trading_effect") == "NONE"
              and proof.get("activation_authority") is False, "ENTRY_ACCOUNT_VERDICT")
        row, cohort = proof.get("health_row"), proof.get("legacy_cohort")
        _need(isinstance(row, Mapping) and isinstance(cohort, str)
              and _SHA.fullmatch(cohort) is not None, "ENTRY_ACCOUNT_EVIDENCE_ROW")
        assert isinstance(row, Mapping) and isinstance(cohort, str)
        detail_digest = row.get("detail_sha256")
        _need(set(row) == {"trading_account_id", "account_connector_id", "release_commit",
                          "state", "observed_at", "detail_sha256"}
              and isinstance(detail_digest, str)
              and re.fullmatch(r"[0-9a-f]{64}", detail_digest) is not None,
              "ENTRY_ACCOUNT_EVIDENCE_ROW")
        try:
            checked = datetime.fromisoformat(proof["checked_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HealthShadowBlocked("HEALTH_SHADOW_ENTRY_ACCOUNT_CLOCK") from exc
        _entry_health_positive(row, provider=provider, checked_at=checked, cohort=cohort)
        _need(common is None or common == checked, "ENTRY_ACCOUNT_SNAPSHOT_SPLIT")
        common = checked
        _need(snapshots.setdefault(provider_id, row) == row, "ENTRY_ACCOUNT_SNAPSHOT_SPLIT")
        seen.add(key)
    _need(seen == scope, "ENTRY_ACCOUNT_COVERAGE")


GATEWAY_EXIT_KIND = "GATEWAY_EXIT_STATUS_PARITY"
_GATEWAY_EXIT_LANE = ("GATEWAY", "exit-status")
_GATEWAY_EXIT_FIELDS = frozenset({
    "service", "state", "result", "release_commit", "p90_r06_exit_owner",
    "generic_consumer", "error", "observed_at",
})
_GATEWAY_EXIT_REASON = "P90 R06 independent Exit owner not READY_FLAT/fresh"


def _gateway_exit_ready(
    status: Mapping[str, Any], *, cohort: str, checked_at: datetime,
) -> bool:
    """Exact historical PREARM flat predicate; no signed-flat inference."""
    _need(set(status) == _GATEWAY_EXIT_FIELDS and _SHA.fullmatch(cohort) is not None,
          "GATEWAY_EXIT_STATUS_SCOPE")
    try:
        observed = datetime.fromisoformat(str(status["observed_at"]))
        _need(observed.utcoffset() is not None and checked_at.utcoffset() is not None,
              "GATEWAY_EXIT_CLOCK")
    except (KeyError, ValueError, TypeError) as exc:
        raise HealthShadowBlocked("HEALTH_SHADOW_GATEWAY_EXIT_CLOCK") from exc
    return (
        status["service"] == "p90_r06_exit_owner"
        and status["state"] == status["result"] == "P90_R06_EXIT_OWNER_READY_FLAT"
        and status["release_commit"] == cohort
        and status["p90_r06_exit_owner"] == "ENABLED"
        and status["generic_consumer"] == "DISABLED"
        and status["error"] is None
        and 0 <= (checked_at - observed).total_seconds() <= 5
    )


def _historical_gateway_exit_predicate(installed: bytes, reviewed: bytes) -> Any:
    """Extract only the exact reviewed historical condition, never execute PREARM."""
    _need(installed == reviewed and _blob(installed) == _ENTRY_READER_BLOBS["GATEWAY"],
          "GATEWAY_EXIT_READER_IDENTITY")
    try:
        tree = ast.parse(installed.decode("utf-8"))
    except (UnicodeError, SyntaxError) as exc:
        raise HealthShadowBlocked("HEALTH_SHADOW_GATEWAY_EXIT_READER_FORMAT") from exc
    calls = [
        node for node in ast.walk(tree) if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name) and node.func.id == "_require"
        and len(node.args) == 2 and not node.keywords
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == _GATEWAY_EXIT_REASON
    ]
    _need(len(calls) == 1, "GATEWAY_EXIT_READER_SCOPE")
    return compile(ast.Expression(body=calls[0].args[0]),
                   "<reviewed-gateway-exit-predicate>", "eval")


def attest_gateway_exit_status(
    *, consumer: ComponentRelease, provider: ComponentRelease, receipt: bytes,
    installed_reader: bytes, reviewed_reader: bytes, snapshot: bytes,
    legacy_cohort: str, verified_exit_cohort: str, observed_at: datetime,
) -> dict[str, Any]:
    """Observe the exact installed Gateway predicate against one Exit snapshot.

    The lock-held controller must independently prove both physical identities
    and the Exit process's historical cohort. Neither cohort comes from the
    status payload. The selected provider is not Gateway's executable identity.
    """
    _need(consumer.component_id == "GATEWAY" and provider.component_id == "EXIT"
          and _SHA.fullmatch(legacy_cohort) is not None
          and _SHA.fullmatch(verified_exit_cohort) is not None
          and observed_at.utcoffset() is not None, "GATEWAY_EXIT_SCOPE")
    code = _historical_gateway_exit_predicate(installed_reader, reviewed_reader)
    _need(0 < len(snapshot) <= 256 * 1024, "GATEWAY_EXIT_SNAPSHOT_SIZE")
    try:
        body = json.loads(receipt)
        full_status = json.loads(snapshot)
        _need(isinstance(body, dict) and _canonical(body) == receipt
              and isinstance(full_status, dict)
              and _GATEWAY_EXIT_FIELDS <= full_status.keys(), "GATEWAY_EXIT_FORMAT")
        status = {key: full_status[key] for key in sorted(_GATEWAY_EXIT_FIELDS)}
        observed = datetime.fromisoformat(str(status["observed_at"]))
        _need(observed.utcoffset() is not None, "GATEWAY_EXIT_CLOCK")
        selected = resolve_receipt_input(
            receipt=body, consumer=consumer,
            requirement=EXIT_STATUS.requires(consumer, "exit-status", "EXIT"),
        )
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise HealthShadowBlocked("HEALTH_SHADOW_GATEWAY_EXIT_FORMAT") from exc
    _need(selected.state == ResolutionState.COMPATIBLE and selected.provider == provider,
          "GATEWAY_EXIT_PROVIDER")

    def historical(cohort: str) -> bool:
        return bool(eval(code, {"__builtins__": {}}, {
            "exit_owner": status, "release_commit": cohort,
            "exit_owner_at": observed, "exit_owner_checked_at": observed_at,
        }))

    old, new = historical(legacy_cohort), historical(verified_exit_cohort)
    _need(old == _gateway_exit_ready(status, cohort=legacy_cohort, checked_at=observed_at)
          and new == _gateway_exit_ready(
              status, cohort=verified_exit_cohort, checked_at=observed_at,
          ), "GATEWAY_EXIT_PREDICATE_PARITY")
    _need(new and old == (legacy_cohort == verified_exit_cohort), "GATEWAY_EXIT_NOT_READY")
    return {
        "consumer": consumer.component_id, "lane": "exit-status",
        "contract_id": EXIT_STATUS.contract_id, "generation_id": selected.generation_id,
        "consumer_release": asdict(consumer), "provider_release": asdict(provider),
        "receipt_sha256": hashlib.sha256(receipt).hexdigest(),
        "reader_blob": _ENTRY_READER_BLOBS["GATEWAY"], "status": status,
        "status_sha256": hashlib.sha256(_canonical(status)).hexdigest(),
        "checked_at": observed_at.isoformat(), "legacy_cohort": legacy_cohort,
        "verified_exit_cohort": verified_exit_cohort,
        "legacy_ready": old, "directed_ready": new,
        "evidence_kind": GATEWAY_EXIT_KIND, "trading_effect": "NONE",
        "activation_authority": False, "financial_readiness": "NOT_CHECKED_HERE",
    }


def verify_gateway_exit_shadow(
    plan: Any, legacy: Mapping[tuple[str, str], str],
    reviewed_lanes: frozenset[tuple[str, str]],
    evidence: tuple[Mapping[str, Any], ...],
) -> set[tuple[str, str]]:
    """Require positive proof of the selected Exit's actual flat-status predicate."""
    from component_registry_receipts import parse

    scope = {_GATEWAY_EXIT_LANE} & reviewed_lanes
    _need(len(evidence) == len(scope), "GATEWAY_EXIT_COVERAGE")
    if not scope:
        return set()
    row = evidence[0]
    _need(isinstance(row, Mapping), "GATEWAY_EXIT_EVIDENCE_FORMAT")
    members = parse(plan.index)["members"]
    _need({"GATEWAY", "EXIT"} <= members.keys(), "GATEWAY_EXIT_MEMBER")
    consumer = ComponentRelease(**members["GATEWAY"]["release"])
    provider = ComponentRelease(**members["EXIT"]["release"])
    raw = dict(plan.receipts)["GATEWAY"]
    selected = resolve_receipt_input(
        receipt=parse(raw), consumer=consumer,
        requirement=EXIT_STATUS.requires(consumer, "exit-status", "EXIT"),
    )
    _need(selected.state == ResolutionState.COMPATIBLE and selected.provider == provider
          and row.get("generation_id") == selected.generation_id == plan.generation_id
          and (row.get("consumer"), row.get("lane")) == _GATEWAY_EXIT_LANE
          and row.get("evidence_kind") == GATEWAY_EXIT_KIND
          and row.get("consumer_release") == asdict(consumer)
          and row.get("provider_release") == asdict(provider)
          and row.get("contract_id") == EXIT_STATUS.contract_id
          and row.get("receipt_sha256") == members["GATEWAY"]["receipt_digest"]
          and row.get("receipt_sha256") == hashlib.sha256(raw).hexdigest()
          and row.get("reader_blob") == _ENTRY_READER_BLOBS["GATEWAY"]
          and row.get("trading_effect") == "NONE"
          and row.get("activation_authority") is False
          and row.get("financial_readiness") == "NOT_CHECKED_HERE",
          "GATEWAY_EXIT_EVIDENCE_IDENTITY")
    status, old_cohort, exit_cohort = (
        row.get("status"), row.get("legacy_cohort"), row.get("verified_exit_cohort"),
    )
    _need(isinstance(status, Mapping) and isinstance(old_cohort, str)
          and isinstance(exit_cohort, str), "GATEWAY_EXIT_EVIDENCE_STATUS")
    assert isinstance(status, Mapping) and isinstance(old_cohort, str)
    assert isinstance(exit_cohort, str)
    _need(row.get("status_sha256") == hashlib.sha256(_canonical(dict(status))).hexdigest(),
          "GATEWAY_EXIT_EVIDENCE_STATUS")
    try:
        checked = datetime.fromisoformat(row["checked_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HealthShadowBlocked("HEALTH_SHADOW_GATEWAY_EXIT_CLOCK") from exc
    old = _gateway_exit_ready(status, cohort=old_cohort, checked_at=checked)
    new = _gateway_exit_ready(status, cohort=exit_cohort, checked_at=checked)
    _need(new and old == (old_cohort == exit_cohort)
          and row.get("legacy_ready") is old and row.get("directed_ready") is True
          and legacy[_GATEWAY_EXIT_LANE] == ("COMPATIBLE" if old else "BLOCKED_INPUT_CONTRACT"),
          "GATEWAY_EXIT_VERDICT")
    return set() if old else {_GATEWAY_EXIT_LANE}


# Only the fixed installed owners and historical read predicates participate.
_OWNER_READERS = {
    "LIFECYCLE_SUPERVISOR": (
        "lifecycle_supervisor", "cripta-lifecycle-supervisor.service",
        "lifecycle_supervisor_runtime.py", "operations/monitoring/lifecycle_supervisor_runtime.py",
    ),
    "GATEWAY": (
        "gateway", "cripta-dashboard.service",
        "src/bybit_workbench/p90l90_real_prearm_evidence.py",
        "src/bybit_workbench/p90l90_real_prearm_evidence.py",
    ),
}
_OWNER_PROVIDERS = {
    "ENTRY_OBSERVER": ("entry_observer", "cripta-universal-entry-observer.service"),
    "EXIT": ("exit", "cripta-universal-exit-consumer.service"),
}
_LEGACY_MARKER = Path("/srv/cripta/runtime/current/INSTALLED_COMMIT")


def _owner_process(member: Any, root: Path, unit: str) -> Path:
    from component_release_host import _unit

    _need(len(member.processes) == 1 and member.processes[0].unit == unit,
          "COLLECTOR_PROCESS_SCOPE")
    process = member.processes[0]
    fields = _unit(unit)
    proc = Path("/proc") / str(process.pid)
    ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    _need(fields["MainPID"] == str(process.pid)
          and fields["NRestarts"] == str(process.n_restarts)
          and fields["ActiveState"] == "active" and fields["SubState"] == "running"
          and fields["WorkingDirectory"] == str(root)
          and (proc / "cwd").resolve() == root and ticks == process.start_ticks,
          "COLLECTOR_PROCESS_DRIFT")
    return proc


def _owner_env(proc: Path, key: str, *, default: str | None = None) -> str:
    # Never persist or return the rest of the environment (credentials).
    prefix = key.encode("ascii") + b"="
    raw = (proc / "environ").read_bytes()
    _need(len(raw) <= 1024 * 1024, "COLLECTOR_ENV_BOUNDS")
    values = [row[len(prefix):] for row in raw.split(b"\0") if row.startswith(prefix)]
    if not values and default is not None:
        return default
    _need(len(values) == 1, "COLLECTOR_ENV_IDENTITY")
    return values[0].decode("ascii")


def _legacy_marker_snapshot(marker: Path, global_marker: Path, *, uid: int, gid: int,
                            controller_uid: int) -> str:
    """Historical reader input only; never a component or registry identity.

    The deployed legacy runtime tree belongs to cripta, unlike sealed
    component roots. Pin both directory chains independently. The root-owned
    global release marker must agree with the exact legacy link and bytes.
    No arbitrary resolved path is opened and no common protection is relaxed.
    """
    from component_registry_backfill import _PinnedEvidenceRoot

    runtime = marker.parent.parent
    releases = runtime / "releases"
    current = runtime / "current"
    _need(marker == current / "INSTALLED_COMMIT", "COLLECTOR_LEGACY_MARKER_SCOPE")
    global_root = global_marker.parent
    global_anchor = _PinnedEvidenceRoot(
        global_root, owner_uid=controller_uid,
        layout={global_root.parent: (uid, gid, 0o750),
                global_root: (controller_uid, gid, 0o750)},
    )
    try:
        def read_marker(anchor: Any, path: Path) -> bytes:
            info = anchor.inspect(path)
            _need(info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o640,
                  "COLLECTOR_LEGACY_MARKER_MODE")
            return anchor.read(path, 128, expected=info)

        expected = read_marker(global_anchor, global_marker)
        commit = expected.decode("ascii").removesuffix("\n")
        _need(_SHA.fullmatch(commit) is not None
              and expected == (commit + "\n").encode("ascii"), "COLLECTOR_LEGACY_MARKER_VALUE")
        root = releases / commit

        def link_point() -> tuple[Any, ...]:
            info = current.lstat()
            _need(stat.S_ISLNK(info.st_mode) and info.st_uid == controller_uid
                  and info.st_nlink == 1 and current.readlink() == root,
                  "COLLECTOR_LEGACY_MARKER_LINK")
            identity = _PinnedEvidenceRoot._file_identity(info)
            _need(_PinnedEvidenceRoot._file_identity(current.lstat()) == identity,
                  "COLLECTOR_LEGACY_MARKER_DRIFT")
            return identity

        link = link_point()
        anchor = _PinnedEvidenceRoot(
            root, owner_uid=uid,
            layout={p: (uid, gid, 0o750) for p in (runtime, releases, root)},
        )
        try:
            path = root / marker.name
            raw = read_marker(anchor, path)
            _need(raw == expected and read_marker(anchor, path) == raw
                  and link_point() == link
                  and read_marker(global_anchor, global_marker) == expected,
                  "COLLECTOR_LEGACY_MARKER_DRIFT")
            anchor.verify_bound()
            global_anchor.verify_bound()
            return commit
        finally:
            anchor.close()
    finally:
        global_anchor.close()


def _legacy_lifecycle_cohort(proc: Path) -> str:
    import grp
    import pwd

    from component_release_host import _GLOBAL
    from component_registry_backfill import BackfillBlocked

    _need(os.geteuid() == 0, "COLLECTOR_LEGACY_MARKER_ACTOR")
    marker = _owner_env(proc, "CRIPTA_RUNTIME_INSTALLED_COMMIT_PATH",
                        default=str(_LEGACY_MARKER))
    _need(marker == str(_LEGACY_MARKER), "COLLECTOR_LEGACY_MARKER_SCOPE")
    actor = pwd.getpwnam("cripta")
    gid = grp.getgrnam("cripta").gr_gid
    _need(actor.pw_uid != 0 and actor.pw_gid == gid != 0, "COLLECTOR_LEGACY_MARKER_ACTOR")
    try:
        return _legacy_marker_snapshot(_LEGACY_MARKER, _GLOBAL, uid=actor.pw_uid,
                                       gid=gid, controller_uid=0)
    except (BackfillBlocked, OSError, UnicodeError) as exc:
        raise HealthShadowBlocked("HEALTH_SHADOW_COLLECTOR_LEGACY_MARKER_UNVERIFIED") from exc


def _owner_status_snapshot(path: Path, uid: int, gid: int) -> bytes:
    """Bounded no-follow snapshot; only service-owned status, never credentials."""
    _need(str(path) in {_OBSERVER_PATH, _EXIT_PATH}
          and path.parent.resolve(strict=True) == path.parent, "COLLECTOR_STATUS_PATH")
    parent = path.parent.lstat()
    _need(stat.S_ISDIR(parent.st_mode) and parent.st_uid in (0, uid)
          and parent.st_gid == gid and not parent.st_mode & 0o022,
          "COLLECTOR_STATUS_PARENT")
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(directory)
        _need((opened.st_dev, opened.st_ino) == (parent.st_dev, parent.st_ino),
              "COLLECTOR_STATUS_PARENT_DRIFT")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            before = os.fstat(handle.fileno())
            _need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                  and (before.st_uid, before.st_gid) == (uid, gid)
                  and not before.st_mode & 0o022 and 0 < before.st_size <= 256 * 1024,
                  "COLLECTOR_STATUS_FILE")
            raw = handle.read(256 * 1024 + 1)
            after = os.fstat(handle.fileno())
            _need(len(raw) == before.st_size == after.st_size
                  and before.st_mtime_ns == after.st_mtime_ns
                  and before.st_ctime_ns == after.st_ctime_ns, "COLLECTOR_STATUS_DRIFT")
        return raw
    finally:
        os.close(directory)


def collect_owner_health(
    *, components: Path, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], inventory: tuple[Any, ...], plan: Any,
) -> tuple[dict[str, Any], ...]:
    """Collect the three fixed status lanes from independently attested owners.

    No SQL, restart, IPC request or invocation of the financial ARM guard.
    Both historical consumers see the identical Exit status bytes and clock.
    The controller must already hold the release lock and prove the inventory.
    """
    import grp
    import pwd

    from component_registry_backfill import inventory_digest, _protected_chain, _protected_read

    _need(os.geteuid() == 0 and _SHA.fullmatch(reviewed_main) is not None
          and components == Path("/srv/cripta/components"), "COLLECTOR_SCOPE")
    before = inventory_digest(inventory)
    members = {member.component: member for member in inventory}
    scope = set(_OWNER_READERS) | set(_OWNER_PROVIDERS)
    _need(scope <= set(members), "COLLECTOR_MEMBERS")
    roots = {}
    processes = {}
    source_check()
    for name, row in {**_OWNER_READERS, **_OWNER_PROVIDERS}.items():
        member = members[name]
        _need(_SHA.fullmatch(member.source_commit) is not None, "COLLECTOR_SOURCE_IDENTITY")
        root = components / row[0] / "releases" / member.source_commit
        _protected_chain(root)
        roots[name] = root
        processes[name] = _owner_process(member, root, row[1])
        git_bytes("merge-base", "--is-ancestor", member.source_commit, reviewed_main)
    readers = {}
    for name, (_, _, installed_path, source_path) in _OWNER_READERS.items():
        path = roots[name] / installed_path
        _protected_chain(path.parent)
        raw = _protected_read(path, maximum=1024 * 1024)
        reviewed = git_bytes("show", members[name].source_commit + ":" + source_path)
        _need(raw == reviewed, "COLLECTOR_READER_DRIFT")
        readers[name] = (raw, reviewed)
    cohorts = {
        "LIFECYCLE_SUPERVISOR": _legacy_lifecycle_cohort(processes["LIFECYCLE_SUPERVISOR"]),
        **{name: _owner_env(processes[name], "CRIPTA_RELEASE_COMMIT")
           for name in ("GATEWAY", "EXIT")},
    }
    _need(all(_SHA.fullmatch(commit) is not None for commit in cohorts.values()),
          "COLLECTOR_COHORT")
    uid, gid = pwd.getpwnam("cripta").pw_uid, grp.getgrnam("cripta").gr_gid
    snapshots = {path: _owner_status_snapshot(Path(path), uid, gid)
                 for path in (_OBSERVER_PATH, _EXIT_PATH)}
    observed = datetime.now(UTC)
    receipts = dict(plan.receipts)
    releases = {name: members[name].release() for name in scope}
    lifecycle = attest_lifecycle_owner_health(
        consumer=releases["LIFECYCLE_SUPERVISOR"],
        providers={name: releases[name] for name in _OWNER_PROVIDERS},
        receipt=receipts["LIFECYCLE_SUPERVISOR"],
        legacy_cohort=cohorts["LIFECYCLE_SUPERVISOR"], verified_exit_cohort=cohorts["EXIT"],
        installed_reader=readers["LIFECYCLE_SUPERVISOR"][0],
        reviewed_reader=readers["LIFECYCLE_SUPERVISOR"][1], snapshots=snapshots,
        observed_at=observed,
    )
    gateway = attest_gateway_exit_status(
        consumer=releases["GATEWAY"], provider=releases["EXIT"], receipt=receipts["GATEWAY"],
        installed_reader=readers["GATEWAY"][0], reviewed_reader=readers["GATEWAY"][1],
        snapshot=snapshots[_EXIT_PATH], legacy_cohort=cohorts["GATEWAY"],
        verified_exit_cohort=cohorts["EXIT"], observed_at=observed,
    )
    for name, row in {**_OWNER_READERS, **_OWNER_PROVIDERS}.items():
        _need(_owner_process(members[name], roots[name], row[1]) == processes[name],
              "COLLECTOR_PROCESS_DRIFT")
    _need(cohorts["LIFECYCLE_SUPERVISOR"] == _legacy_lifecycle_cohort(
              processes["LIFECYCLE_SUPERVISOR"])
          and all(cohorts[name] == _owner_env(processes[name], "CRIPTA_RELEASE_COMMIT")
                  for name in ("GATEWAY", "EXIT"))
          and inventory_digest(inventory) == before, "COLLECTOR_INVENTORY_DRIFT")
    source_check()
    return (*lifecycle, gateway)

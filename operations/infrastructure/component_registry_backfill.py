"""Read-only initial registry inventory for the existing verified release owner.

Physical identity and legacy acceptance are independent of semantic compatibility.
No DB connection, service command, install, receipt publication or CLI. Never
infer a contract version from a commit, common dependency or prior cohort.
"""
from __future__ import annotations

import fcntl
import grp
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from bybit_workbench.component_compatibility_registry import ComponentRelease

_SHA = re.compile(r"[a-f0-9]{40}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_REQUEST = "operations/infrastructure/component_release_request.json"
_MAX_JOURNAL = 16 * 1024**2
_MAX_JOURNALS = 512
_STATES = frozenset({"COMPATIBLE", "DEGRADED", "BLOCKED_INPUT_CONTRACT"})
_TRANSITIONAL_SELECTION_KINDS = frozenset({
    "EXIT_SUCCESSOR_TRANSITIONAL",
    "OBSERVER_INVOCATION_OBSERVED",
    "RECOVERY_INVOCATION_OBSERVED",
})


class BackfillBlocked(RuntimeError):
    pass


def need(ok: bool, reason: str) -> None:
    if not ok:
        raise BackfillBlocked("COMPONENT_REGISTRY_BACKFILL_" + reason)


def _reviewed_request_bytes(
    main: str, request_sha256: str, git_bytes: Callable[..., bytes],
) -> bytes:
    from component_release_host import _reviewed_request_bytes as read

    return read(main, request_sha256, git_bytes)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


@dataclass(frozen=True, slots=True)
class AcceptedBinding:
    component: str
    source_commit: str
    dependency_digest: str
    request_digest: str
    reviewed_main: str
    admission_manifest_digest: str
    accepted_at: datetime
    plan: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    unit: str
    pid: int
    start_ticks: str
    n_restarts: int = 0


@dataclass(frozen=True, slots=True)
class PhysicalMember:
    component: str
    source_commit: str
    artifact_digest: str
    dependency_digest: str
    accepted_at: datetime
    request_digest: str
    processes: tuple[ProcessIdentity, ...]
    selection_kind: str = "DEPENDENCY_BIND_ACCEPTED"
    selection_journal_sha256: str | None = None

    def release(self) -> ComponentRelease:
        from bybit_workbench.component_compatibility_registry import ComponentRelease

        identity = digest(_canonical([
            self.component, self.source_commit, self.artifact_digest, self.dependency_digest,
        ]))
        return ComponentRelease(self.component, "artifact-" + identity, self.source_commit,
                                self.artifact_digest, self.dependency_digest)


def accepted_binding(
    request_digest: str, body: bytes, *, reviewed_main: str,
    git_bytes: Callable[..., bytes], members: Callable[[bytes], tuple[bytes, ...]],
    parse_request: Callable[[bytes], dict[str, Any]],
) -> AcceptedBinding:
    """Resolve the exact historical child request, including batch byte identity."""
    need(0 < len(body) <= _MAX_JOURNAL and body.endswith(b"\n"), "JOURNAL_BOUNDS")
    events = [json.loads(line) for line in body.splitlines()]
    need(len(events) >= 2 and all(isinstance(row, dict) for row in events),
         "JOURNAL_FORMAT")
    first, last = events[0], events[-1]
    main = first.get("reviewed_main")
    manifest = first.get("manifest_sha256")
    need(first.get("phase") == "ADMISSION"
         and _DIGEST.fullmatch(request_digest) is not None
         and first.get("request_sha256") == request_digest
         and isinstance(main, str) and _SHA.fullmatch(main) is not None
         and isinstance(manifest, str) and _DIGEST.fullmatch(manifest) is not None,
         "JOURNAL_IDENTITY")
    need(last.get("phase") == "COMPONENT_RUNTIME_ACCEPTED", "JOURNAL_TERMINAL")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    raw = git_bytes("show", main + ":" + _REQUEST)
    matches = tuple(child for child in members(raw) if digest(child) == request_digest)
    need(len(matches) == 1, "REVIEWED_REQUEST_IDENTITY")
    plan = parse_request(matches[0])
    commit, dependency = plan["source_commit"], plan["dependency_digest"]
    need(last.get("source_commit") == commit and last.get("dependency_digest") == dependency,
         "ACCEPTED_REQUEST_DRIFT")
    git_bytes("merge-base", "--is-ancestor", commit, main)
    at = datetime.fromisoformat(last["at"])
    need(at.tzinfo is not None and at.utcoffset() is not None, "ACCEPTED_TIME")
    return AcceptedBinding(plan["component"], commit, dependency, request_digest,
                           main, manifest, at.astimezone(UTC), plan)


def select_bindings(
    receipts: tuple[AcceptedBinding, ...], expected: Mapping[str, tuple[str, str]],
) -> dict[str, AcceptedBinding]:
    selected = {}
    for receipt in receipts:
        if expected.get(receipt.component) != (receipt.source_commit, receipt.dependency_digest):
            continue
        need(receipt.component not in selected, "ACCEPTED_AMBIGUOUS")
        selected[receipt.component] = receipt
    need(set(selected) == set(expected), "ACCEPTED_MISSING")
    return selected


def inventory_snapshot(inventory: tuple[PhysicalMember, ...]) -> tuple[dict[str, Any], ...]:
    need(bool(inventory) and len({m.component for m in inventory}) == len(inventory),
         "COMPONENT_SCOPE")
    processes = [p for m in inventory for p in m.processes]
    need(all(m.processes for m in inventory)
         and len({p.unit for p in processes}) == len(processes)
         and len({p.pid for p in processes}) == len(processes)
         and all(type(p.pid) is int and p.pid > 0 and p.start_ticks.isdigit()
                 and type(p.n_restarts) is int and p.n_restarts >= 0
                 for p in processes), "PROCESS_SCOPE")
    need(all(
        (m.selection_kind == "DEPENDENCY_BIND_ACCEPTED" and m.selection_journal_sha256 is None)
        or (m.component == "RUNTIME_RECOVERY_SUPERVISOR"
            and m.selection_kind in ("SUCCESSOR_SELECTED_BEHAVIOR_PENDING",
                                     "RECOVERY_INVOCATION_OBSERVED")
            and isinstance(m.selection_journal_sha256, str)
            and _DIGEST.fullmatch(m.selection_journal_sha256) is not None)
        or (m.component in ("MARKET_SOURCE", "PRIVATE_RUNTIME", "GATEWAY")
            and m.selection_kind in ("SPECIAL_SUCCESSOR_ACCEPTED", "SPECIAL_SUCCESSOR_ROLLBACK")
            and isinstance(m.selection_journal_sha256, str)
            and _DIGEST.fullmatch(m.selection_journal_sha256) is not None)
        or (m.selection_kind in ("FILE_SUCCESSOR_ACCEPTED", "FILE_SUCCESSOR_ROLLBACK")
            and isinstance(m.selection_journal_sha256, str)
            and _DIGEST.fullmatch(m.selection_journal_sha256) is not None)
        or ((m.component, m.selection_kind) in (("ENTRY_OBSERVER", "OBSERVER_RECOVERY_ACCEPTED"),
                                                 ("EXIT", "EXIT_SUCCESSOR_ACCEPTED"),
                                                  ("EXIT", "EXIT_SUCCESSOR_TRANSITIONAL"),
                                                 ("EXIT", "EXIT_SUCCESSOR_OBSERVED_PENDING"),
                                                 ("ENTRY_OBSERVER", "OBSERVER_INVOCATION_OBSERVED"),
                                                 ("ENTRY_OBSERVER", "OBSERVER_RUNNING_ACCEPTED"),
                                                 ("ENTRY_OBSERVER", "OBSERVER_RUNNING_ROLLBACK"))
            and isinstance(m.selection_journal_sha256, str)
            and _DIGEST.fullmatch(m.selection_journal_sha256) is not None)
        for m in inventory
    ), "SELECTION_PROVENANCE")
    rows = []
    for member in sorted(inventory, key=lambda m: m.component):
        row = {**asdict(member), "accepted_at": member.accepted_at.isoformat()}
        admission = _transitional_admission(member)
        if admission is not None:
            row["admission"] = admission
        rows.append(row)
    return tuple(rows)


def inventory_digest(inventory: tuple[PhysicalMember, ...]) -> str:
    return digest(_canonical(inventory_snapshot(inventory)))


def physical_index(plan: Any, inventory: tuple[PhysicalMember, ...]) -> bytes:
    """Rebuild index from independent physical members and exact candidate receipts."""
    from component_registry_receipts import index_bytes, parse

    inventory_digest(inventory)
    expected = parse(plan.index)
    receipts = dict(plan.receipts)
    by_component = {member.component: member for member in inventory}
    need(set(by_component) == set(expected["members"]) == set(receipts)
         and len(receipts) == len(plan.receipts), "PHYSICAL_SCOPE")
    members = {}
    for component, member in sorted(by_component.items()):
        release = asdict(member.release())
        raw = receipts[component]
        receipt = parse(raw)
        need(receipt.get("generation_id") == plan.generation_id
             and receipt.get("release") == release
             and expected["members"][component]["release"] == release, "PHYSICAL_RELEASE")
        members[component] = {"release": release, "receipt_digest": digest(raw)}
    rebuilt = index_bytes(plan.generation_id, members)
    need(rebuilt == plan.index, "PHYSICAL_INDEX")
    return rebuilt


def compare_shadow(
    plan: Any, legacy: Mapping[tuple[str, str], str],
    reviewed_lanes: frozenset[tuple[str, str]],
) -> tuple[tuple[str, str], ...]:
    """Compare only compatibility decisions, never ARM, liveness or signed readiness.

    Both lane coverage and legacy verdicts must come from independent reviewed
    declarations/probes. This is a comparison helper, not a legacy probe.
    """
    decisions = {(row[0], row[2]): row[-2] for row in plan.resolutions}
    need(bool(reviewed_lanes) and set(decisions) == set(legacy) == reviewed_lanes
         and len(decisions) == len(plan.resolutions)
         and set(legacy.values()) <= _STATES and set(decisions.values()) <= _STATES,
         "SHADOW_COVERAGE")
    return tuple(sorted(key for key in reviewed_lanes if decisions[key] != legacy[key]))


def verify_health_shadow_evidence(
    plan: Any, legacy: Mapping[tuple[str, str], str],
    reviewed_lanes: frozenset[tuple[str, str]],
    evidence: tuple[Mapping[str, Any], ...],
) -> set[tuple[str, str]]:
    """Admit only the fixed Lifecycle two-lane, byte-proved health shadow.

    A legacy status cohort is not the provider executable. This disposition
    neither authorizes a restart nor proves signed Exit continuity.
    """
    from component_registry_receipts import parse

    from bybit_workbench.p90_component_contracts import EXIT_STATUS, OBSERVER_STATUS

    consumer = "LIFECYCLE_SUPERVISOR"
    fixed = {
        (consumer, "observer-status"): ("ENTRY_OBSERVER", OBSERVER_STATUS, 15),
        (consumer, "exit-status"): ("EXIT", EXIT_STATUS, 5),
    }
    scope = set(fixed) & reviewed_lanes
    need(not scope or scope == set(fixed), "HEALTH_SHADOW_SCOPE")
    members = parse(plan.index)["members"]
    receipts = dict(plan.receipts)
    seen: set[tuple[str, str]] = set()
    differences: set[tuple[str, str]] = set()
    common: tuple[str, datetime] | None = None
    for row in evidence:
        need(isinstance(row, Mapping), "HEALTH_SHADOW_FORMAT")
        lane = row.get("lane")
        need(isinstance(lane, str), "HEALTH_SHADOW_SCOPE")
        key = (consumer, lane)
        need(row.get("consumer") == consumer and key in scope and key not in seen,
             "HEALTH_SHADOW_SCOPE")
        provider_id, spec, ttl = fixed[key]
        member, provider = members.get(consumer), members.get(provider_id)
        need(member is not None and provider is not None, "HEALTH_SHADOW_MEMBER")
        need(row.get("generation_id") == plan.generation_id
             and row.get("consumer_release") == member["release"]
             and row.get("provider_release") == provider["release"]
             and row.get("receipt_sha256") == member["receipt_digest"]
             and digest(receipts[consumer]) == member["receipt_digest"]
             and row.get("contract_id") == spec.contract_id
             and row.get("reader_sha256") ==
             "99d9069acda5b3a175a125b1b07813757ba2f716be8244d5de6416eda962eb4a"
             and isinstance(row.get("status_sha256"), str)
             and _DIGEST.fullmatch(row["status_sha256"]) is not None
             and row.get("activation_authority") is False
             and row.get("trading_effect") == "NONE", "HEALTH_SHADOW_IDENTITY")
        selected = [d for d in parse(receipts[consumer])["resolutions"]
                    if d["requirement"]["requirement_id"] == lane]
        need(len(selected) == 1 and selected[0]["state"] == "COMPATIBLE"
             and selected[0]["provider"] == provider["release"]
             and selected[0]["requirement"]["contract_id"] == spec.contract_id
             and selected[0]["requirement"]["provider_component_id"] == provider_id,
             "HEALTH_SHADOW_CONTRACT")
        cohort = row.get("legacy_cohort")
        need(isinstance(cohort, str) and _SHA.fullmatch(cohort) is not None,
             "HEALTH_SHADOW_COHORT")
        try:
            checked = datetime.fromisoformat(row["checked_at"])
            status_at = datetime.fromisoformat(row["status_observed_at"])
            need(checked.utcoffset() is not None and status_at.utcoffset() is not None
                 and 0 <= (checked - status_at).total_seconds() <= ttl,
                 "HEALTH_SHADOW_FRESHNESS")
        except (KeyError, ValueError, TypeError) as exc:
            raise BackfillBlocked("COMPONENT_REGISTRY_BACKFILL_HEALTH_SHADOW_CLOCK") from exc
        point = (cohort, checked)
        need(common is None or common == point, "HEALTH_SHADOW_SNAPSHOT_SPLIT")
        common = point
        need(row.get("directed_ready") is True, "HEALTH_SHADOW_VERDICT")
        if lane == "observer-status":
            writer = provider["release"]["source_commit"]
            legacy_ready = cohort == writer
            detail = row.get("legacy_detail")
            need(row.get("evidence_kind") == "OBSERVER_SELECTED_SOURCE_ONLY"
                 and row.get("verified_status_commit") == writer
                 and row.get("directed_detail") == "READY"
                 and row.get("legacy_ready") is legacy_ready
                 and legacy[key] == ("COMPATIBLE" if legacy_ready else "BLOCKED_INPUT_CONTRACT")
                 and isinstance(detail, str)
                 and (detail == "READY" if legacy_ready else
                      detail.startswith("OBSERVER_NOT_READY:R06_PG_NO_ORDER_SOURCE_ONLY:")),
                 "HEALTH_SHADOW_OBSERVER_VERDICT")
            if not legacy_ready:
                differences.add(key)
        else:
            need(row.get("evidence_kind") == "EXIT_VERIFIED_LEGACY_STATUS_BINDING"
                 and row.get("verified_status_commit") == cohort
                 and row.get("legacy_ready") is True and legacy[key] == "COMPATIBLE"
                 and row.get("legacy_detail") == row.get("directed_detail")
                 and row.get("directed_detail") in {
                     "P90_R06_EXIT_OWNER_READY_FLAT", "P90_R06_EXIT_OWNER_RUNNING",
                 }, "HEALTH_SHADOW_EXIT_VERDICT")
        seen.add(key)
    need(seen == scope, "HEALTH_SHADOW_COVERAGE")
    return differences


def verify_shadow_dispositions(
    plan: Any, legacy: Mapping[tuple[str, str], str],
    reviewed_lanes: frozenset[tuple[str, str]],
    r06_equality: tuple[Mapping[str, Any], ...],
    health_shadow: tuple[Mapping[str, Any], ...] = (),
    account_shadow: tuple[Mapping[str, Any], ...] = (),
    baseline_shadow: tuple[Mapping[str, Any], ...] = (),
    private_proof_shadow: tuple[Mapping[str, Any], ...] = (),
    inventory: tuple[PhysicalMember, ...] = (),
) -> None:
    """Allow only independently proved historical equality false negatives.

    Evidence is supplied by the trusted endpoint attestor, not a release request.
    Bind the narrow disposition to the exact full candidate receipt. No generic
    parity waiver, no financial readiness, no change to resolver decisions.
    """
    from component_registry_receipts import parse

    mismatches = set(compare_shadow(plan, legacy, reviewed_lanes))
    index = parse(plan.index)
    receipts = dict(plan.receipts)
    # The two existing owner-status lanes retain their original proof.
    # Account-health is a separate fixed four-lane parity group, not a waiver.
    from component_registry_health_shadow import (
        ENTRY_HEALTH_KIND,
        GATEWAY_EXIT_KIND,
        verify_entry_health_shadow,
        verify_gateway_exit_shadow,
    )

    entry_health = tuple(row for row in health_shadow
                         if isinstance(row, Mapping) and row.get("evidence_kind") == ENTRY_HEALTH_KIND)
    gateway_exit = tuple(row for row in health_shadow
                         if isinstance(row, Mapping) and row.get("evidence_kind") == GATEWAY_EXIT_KIND)
    owner_health = tuple(row for row in health_shadow
                         if row not in entry_health and row not in gateway_exit)
    verify_entry_health_shadow(plan, legacy, reviewed_lanes, entry_health)
    observed = verify_health_shadow_evidence(plan, legacy, reviewed_lanes, owner_health)
    observed.update(verify_gateway_exit_shadow(plan, legacy, reviewed_lanes, gateway_exit))
    from component_registry_account_shadow import verify_private_account_shadow

    verify_private_account_shadow(plan, legacy, reviewed_lanes, account_shadow)

    from component_registry_private_proof_endpoint import verify_private_proof_endpoints

    verify_private_proof_endpoints(plan, legacy, reviewed_lanes, private_proof_shadow, inventory)
    main = "p90l90_legacy_main_ltc_inj"
    sub = "p90l90_legacy_sub_dot_arb_apt"
    scope = {"ENTRY_MAIN": {main}, "ENTRY_SUB": {sub}, "GATEWAY": {main, sub}}
    covered: dict[str, set[str]] = {}
    points: dict[str, tuple[Any, ...]] = {}
    for proof in r06_equality:
        need(isinstance(proof, Mapping), "R06_DISPOSITION_FORMAT")
        component = proof.get("consumer")
        need(isinstance(component, str) and component in scope, "R06_DISPOSITION_SCOPE")
        lane = (component, "r06-checkpoint")
        strategy = proof.get("strategy_id")
        need(lane in mismatches and isinstance(strategy, str)
             and strategy in scope[component]
             and strategy not in covered.get(component, set()), "R06_DISPOSITION_SCOPE")
        need(proof.get("evidence_kind") == "R06_LEGACY_EXECUTABLE_EQUALITY_ONLY"
             and proof.get("legacy_state") == legacy[lane] == "BLOCKED_INPUT_CONTRACT"
             and proof.get("legacy_reason") == "R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT"
             and proof.get("legacy_checkpoint") is None
             and proof.get("directed_state") == "COMPATIBLE"
             and proof.get("directed_reason") is None
             and proof.get("parity") is False
             and proof.get("activation_authority") is False
             and proof.get("trading_effect") == "NONE", "R06_DISPOSITION_VERDICT")
        member = index["members"].get(component)
        provider = index["members"].get("ENTRY_OBSERVER")
        need(member is not None and provider is not None, "R06_DISPOSITION_MEMBER")
        need(proof.get("generation_id") == plan.generation_id
             and proof.get("consumer_release") == member["release"]
             and proof.get("provider_release") == provider["release"]
             and proof.get("legacy_loaded_commit") == (
                 "8bd45e9874d6ce811d7261ee152fc2c43729e1b9" if component == "GATEWAY"
                 else member["release"]["source_commit"])
             and proof.get("legacy_loaded_commit") != provider["release"]["source_commit"]
             and proof.get("receipt_sha256") == member["receipt_digest"]
             and digest(receipts[component]) == member["receipt_digest"],
             "R06_DISPOSITION_IDENTITY")
        selected = [row for row in parse(receipts[component])["resolutions"]
                    if row["requirement"]["requirement_id"] == lane[1]]
        need(len(selected) == 1 and selected[0]["state"] == "COMPATIBLE"
             and selected[0]["provider"] == provider["release"]
             and selected[0]["requirement"]["contract_id"] == "p90.r06.checkpoint-observation"
             and selected[0]["requirement"]["provider_component_id"] == "ENTRY_OBSERVER",
             "R06_DISPOSITION_CONTRACT")
        point = proof.get("directed_checkpoint")
        counterfactual = proof.get("counterfactual_checkpoint")
        need(isinstance(point, (list, tuple)) and len(point) == 4
             and isinstance(counterfactual, (list, tuple)) and tuple(point) == tuple(counterfactual)
             and isinstance(point[0], str) and re.fullmatch(r"[a-f0-9]{32}", point[0]) is not None
             and all(type(n) is int and n >= 0 for n in point[1:]) and point[3] > 0,
             "R06_DISPOSITION_CHECKPOINT")
        need(proof.get("legacy_reader_sha256") ==
             "561602097b48b5ce8170b3d876093f1fd849d8626d83b779c31dc71b0fa8ff96"
             and proof.get("installed_source_sha256") ==
             "eb2ba7b2d98a844b874dbd201e8c5ab9b9e99df82a487d52eceef8ba6870c178",
             "R06_DISPOSITION_HISTORICAL_SOURCE")
        need(points.setdefault(strategy, tuple(point)) == tuple(point),
             "R06_DISPOSITION_CHECKPOINT_SPLIT")
        covered.setdefault(component, set()).add(strategy)
    need(len({point[0] for point in points.values()}) <= 1, "R06_DISPOSITION_SESSION_SPLIT")
    need(all(strategies == scope[component] for component, strategies in covered.items()),
         "R06_DISPOSITION_COVERAGE")
    observed.update((component, "r06-checkpoint") for component in covered)
    need(mismatches == observed, "SHADOW_DIVERGENCE")
    from component_registry_r06_shadow import verify_baseline_shadow

    verify_baseline_shadow(plan, legacy, reviewed_lanes, baseline_shadow, r06_equality)


def verify_market_shadow_evidence(
    plan: Any, reviewed_lanes: frozenset[tuple[str, str]],
    evidence: tuple[Mapping[str, Any], ...],
) -> None:
    """Require exact R08/R10 shadow observations before initial graph preparation.

    The controller's fixed endpoint attestor supplies independently collected
    observations. This admission check cannot replace physical source/reader
    attestation. No readiness or activation authority is inferred from a quote
    refused on freshness; all three selected lanes must have positive samples.
    """
    from component_registry_receipts import parse

    fixed = {
        ("EXIT", "market-publication"): "p90.market.publication",
        ("EXIT", "market-quote"): "p90.market.execution-quote",
        ("PRIVATE_RUNTIME", "market-quote"): "p90.market.execution-quote",
    }
    scope = set(fixed) & reviewed_lanes
    need(not scope or scope == set(fixed), "MARKET_SHADOW_SCOPE")
    members = parse(plan.index)["members"]
    receipts = dict(plan.receipts)
    seen: set[tuple[str, str]] = set()
    symbols = {"APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"}
    freshness = {"R10_EXECUTION_TICKER_FIELDS_NOT_FRESH",
                 "R10_EXECUTION_TICKER_FIELD_TTL_EXPIRED"}
    publication = None
    for row in evidence:
        need(isinstance(row, Mapping), "MARKET_SHADOW_FORMAT")
        component, lane = row.get("consumer"), row.get("lane")
        need(isinstance(component, str) and isinstance(lane, str), "MARKET_SHADOW_SCOPE")
        key = (component, lane)
        need(key in scope and key not in seen, "MARKET_SHADOW_SCOPE")
        member, provider = members.get(component), members.get("MARKET_SOURCE")
        need(member is not None and provider is not None, "MARKET_SHADOW_MEMBER")
        need(row.get("generation_id") == plan.generation_id
             and row.get("receipt_sha256") == member["receipt_digest"]
             and digest(receipts[component]) == member["receipt_digest"]
             and row.get("consumer_release") == member["release"]
             and row.get("provider_release") == provider["release"]
             and row.get("contract_id") == fixed[key]
             and row.get("evidence_kind") == "R08_R10_EXACT_INPUT_SHADOW"
             and row.get("trading_effect") == "NONE"
             and row.get("activation_authority") is False, "MARKET_SHADOW_IDENTITY")
        decisions = [d for d in parse(receipts[component])["resolutions"]
                     if d["requirement"]["requirement_id"] == lane]
        need(len(decisions) == 1 and decisions[0]["state"] == "COMPATIBLE"
             and decisions[0]["provider"] == provider["release"]
             and decisions[0]["requirement"]["contract_id"] == fixed[key]
             and decisions[0]["requirement"]["provider_component_id"] == "MARKET_SOURCE",
             "MARKET_SHADOW_CONTRACT")
        session, pub = row.get("source_session_id"), row.get("publication_id")
        need(isinstance(session, str) and re.fullmatch(r"[a-f0-9]{32}", session) is not None
             and type(pub) is int and pub > 0, "MARKET_SHADOW_PUBLICATION")
        point = (session, pub)
        need(publication is None or publication == point, "MARKET_SHADOW_PUBLICATION_SPLIT")
        publication = point
        results = row.get("results")
        need(isinstance(results, (tuple, list)) and len(results) == 5
             and all(isinstance(r, Mapping) for r in results), "MARKET_SHADOW_RESULTS")
        need({r.get("symbol") for r in results} == symbols, "MARKET_SHADOW_SYMBOLS")
        positive = 0
        for result in results:
            need(result.get("same_result") is True
                 and result.get("trading_effect") == "NONE"
                 and result.get("activation_authority") is False
                 and result.get("legacy_reason") == result.get("directed_reason"),
                 "MARKET_SHADOW_PARITY")
            if result.get("data_available") is True:
                need(result.get("legacy_reason") is None
                     and result.get("publication_id") == pub, "MARKET_SHADOW_RESULT_IDENTITY")
                positive += 1
            else:
                need(result.get("data_available") is False and lane == "market-quote"
                     and result.get("publication_id") is None
                     and result.get("legacy_reason") in freshness, "MARKET_SHADOW_REFUSAL")
        need(positive > 0 and row.get("all_available") is (positive == 5),
             "MARKET_SHADOW_NO_POSITIVE_SAMPLE")
        seen.add(key)
    need(seen == scope, "MARKET_SHADOW_COVERAGE")


def _transitional_admission(member: PhysicalMember) -> dict[str, Any] | None:
    if member.selection_kind not in _TRANSITIONAL_SELECTION_KINDS:
        return None
    return {
        "status": "TRANSITIONAL_ACCEPTED",
        "lineage": "TRANSITIONAL_UNVERIFIED",
        "reason": "HISTORICAL_PROCESS_LINEAGE_UNAVAILABLE",
        "checked": (
            "current_source_commit", "current_artifact_digest",
            "current_dependency_digest", "loaded_process_identity",
            "current_role_artifact_integrity",
        ),
        "skipped": ("historical_pid_start_time", "historical_invocation_receipt"),
        "allowed_lanes": (),
        "closure_event": "NEXT_COMPONENT_RELEASE_OR_FULL_ACCEPTANCE",
    }


def _inventory_admission(
    inventory: tuple[PhysicalMember, ...],
) -> dict[str, dict[str, Any]]:
    return {
        member.component: admission
        for member in inventory
        if (admission := _transitional_admission(member)) is not None
    }


def _require_admissible_inventory(
    inventory: tuple[PhysicalMember, ...], *, allow_transitional: bool = False,
) -> None:
    transitional = _inventory_admission(inventory)
    need(allow_transitional or not transitional, "OBSERVATION_ONLY_INVENTORY")
    # Pending behavioral proof is not historical lineage and remains a hard
    # admission failure even when the bounded transitional route is enabled.
    need(all(m.selection_kind != "EXIT_SUCCESSOR_OBSERVED_PENDING" for m in inventory),
         "OBSERVATION_ONLY_INVENTORY")


def _initial_graph_plan(
    *, generation_id: str, inventory: tuple[PhysicalMember, ...],
    provided: tuple[Any, ...], required: tuple[Any, ...],
    admission: Mapping[str, Mapping[str, Any]] | None = None,
) -> Any:
    """Exact draft shared by collectors and verifier; admission is writer-only.

    Observation proves endpoint behavior but does not grant permission.
    Only the verified publication plan carries transitional restrictions.
    """
    from bybit_workbench.component_compatibility_registry import ActiveSelection
    from component_registry_writer import build_plan

    inventory_digest(inventory)
    releases = tuple(member.release() for member in inventory)
    return build_plan(
        generation_id=generation_id, previous_generation=None,
        selected=tuple(ActiveSelection(generation_id, release, generation_id, release)
                       for release in releases),
        provided=provided, required=required,
        installed_at={member.component: member.accepted_at for member in inventory},
        admission=admission,
    )


def build_initial_plan(
    *, generation_id: str, inventory: tuple[PhysicalMember, ...],
    provided: tuple[Any, ...], required: tuple[Any, ...],
    reviewed_lanes: frozenset[tuple[str, str]], legacy: Mapping[tuple[str, str], str],
    r06_equality: tuple[Mapping[str, Any], ...] = (),
    market_shadow: tuple[Mapping[str, Any], ...] = (),
    health_shadow: tuple[Mapping[str, Any], ...] = (),
    account_shadow: tuple[Mapping[str, Any], ...] = (),
    baseline_shadow: tuple[Mapping[str, Any], ...] = (),
    private_proof_shadow: tuple[Mapping[str, Any], ...] = (),
    remaining_endpoint_shadow: tuple[Mapping[str, Any], ...] = (),
    allow_transitional: bool = False,
) -> Any:
    """Build an activation candidate with explicit transitional admission."""
    _require_admissible_inventory(inventory, allow_transitional=allow_transitional)
    observed = _build_initial_shadow_plan(
        generation_id=generation_id, inventory=inventory, provided=provided,
        required=required, reviewed_lanes=reviewed_lanes, legacy=legacy,
        r06_equality=r06_equality, market_shadow=market_shadow,
        health_shadow=health_shadow, account_shadow=account_shadow,
        baseline_shadow=baseline_shadow, private_proof_shadow=private_proof_shadow,
        remaining_endpoint_shadow=remaining_endpoint_shadow,
    )
    admission = _inventory_admission(inventory)
    if not admission:
        return observed
    # Do not feed restricted production receipts to observation collectors.
    # All endpoint evidence was verified against observed, and the only
    # difference in the publication plan is explicit admission metadata.
    published = _initial_graph_plan(
        generation_id=generation_id, inventory=inventory, provided=provided,
        required=required, admission=admission,
    )
    need(published.releases == observed.releases and published.contracts == observed.contracts
         and published.resolutions == observed.resolutions, "INITIAL_ADMISSION_GRAPH_DRIFT")
    physical_index(published, inventory)
    return published


def _build_initial_shadow_plan(
    *, generation_id: str, inventory: tuple[PhysicalMember, ...],
    provided: tuple[Any, ...], required: tuple[Any, ...],
    reviewed_lanes: frozenset[tuple[str, str]], legacy: Mapping[tuple[str, str], str],
    r06_equality: tuple[Mapping[str, Any], ...] = (),
    market_shadow: tuple[Mapping[str, Any], ...] = (),
    health_shadow: tuple[Mapping[str, Any], ...] = (),
    account_shadow: tuple[Mapping[str, Any], ...] = (),
    baseline_shadow: tuple[Mapping[str, Any], ...] = (),
    private_proof_shadow: tuple[Mapping[str, Any], ...] = (),
    remaining_endpoint_shadow: tuple[Mapping[str, Any], ...] = (),
) -> Any:
    """Build an in-memory draft and verify all supplied endpoint evidence.

    accepted_at is the controller's durable observation that the component
    was installed and loaded (not an invented earlier installation time).
    The caller supplies reviewed endpoint contracts and actual legacy results;
    this function does not infer either from the physical inventory.
    """
    from component_registry_remaining_sources import require_endpoint_attestation

    plan = _initial_graph_plan(
        generation_id=generation_id, inventory=inventory, provided=provided, required=required,
    )
    # A declared COMPATIBLE resolution is not an executable endpoint proof.
    require_endpoint_attestation(reviewed_lanes, plan=plan, inventory=inventory,
                                 legacy=legacy, evidence=remaining_endpoint_shadow)
    verify_shadow_dispositions(plan, legacy, reviewed_lanes, r06_equality, health_shadow,
                               account_shadow, baseline_shadow, private_proof_shadow, inventory)
    from component_registry_observer_market_shadow import (
        OBSERVER_MARKET_KIND,
        verify_observer_market_shadow,
    )

    observer_market = tuple(row for row in market_shadow
                            if isinstance(row, Mapping)
                            and row.get("evidence_kind") == OBSERVER_MARKET_KIND)
    other_market = tuple(row for row in market_shadow if row not in observer_market)
    verify_market_shadow_evidence(plan, reviewed_lanes, other_market)
    observer_point = verify_observer_market_shadow(plan, reviewed_lanes, observer_market)
    if observer_point is not None:
        need(all((row["source_session_id"], row["publication_id"]) == observer_point
                 for row in other_market), "OBSERVER_MARKET_PUBLICATION_SPLIT")
    if remaining_endpoint_shadow and other_market:
        native_epoch = remaining_endpoint_shadow[0]["snapshot"]["native"]["source_session_id"]
        need(all(row["source_session_id"] == native_epoch for row in other_market),
             "REMAINING_MARKET_EPOCH_SPLIT")
    if remaining_endpoint_shadow and observer_point is not None:
        need(remaining_endpoint_shadow[0]["snapshot"]["native"]["source_session_id"]
             == observer_point[0], "REMAINING_OBSERVER_EPOCH_SPLIT")
    need(all(row[-2] != "BLOCKED_INPUT_CONTRACT" for row in plan.resolutions),
         "REQUIRED_INPUT_BLOCKED")
    physical_index(plan, inventory)
    return plan


def verify_initial_shadow(
    *, generation_id: str, inventory: tuple[PhysicalMember, ...],
    evidence: InitialContractEvidence,
) -> dict[str, Any]:
    """Verify a complete observation-only comparison, never return a writer plan.

    This is a pure validation boundary for the controller-owned attestor.
    Inputs must come from independently collected physical/endpoint evidence.
    No DB, receipt publisher, actuator, or caller-selected lane subset is used.
    The result is not activation authority, even when every lane passes.
    """
    from component_dependency_prepare import registered_component_scope
    from bybit_workbench.p90_component_contracts import require_declared_graph

    before = inventory_digest(inventory)
    scope = registered_component_scope()
    need({m.component: tuple(p.unit for p in m.processes) for m in inventory}
         == {name: units for name, (_, units) in scope.items()},
         "SHADOW_PHYSICAL_SCOPE")
    need(len(inventory) == 23 and sum(len(m.processes) for m in inventory) == 24,
         "SHADOW_PHYSICAL_SCOPE")
    need(evidence.inventory_sha256 == before, "INITIAL_ATTESTATION_DRIFT")
    need(len(evidence.reviewed_lanes) == 28, "SHADOW_DECLARED_SCOPE")
    require_declared_graph(
        tuple(m.release() for m in inventory), evidence.provided,
        evidence.required, evidence.reviewed_lanes,
    )
    plan = _build_initial_shadow_plan(
        generation_id=generation_id, inventory=inventory,
        provided=evidence.provided, required=evidence.required,
        reviewed_lanes=evidence.reviewed_lanes, legacy=evidence.legacy,
        r06_equality=evidence.r06_equality, market_shadow=evidence.market_shadow,
        health_shadow=evidence.health_shadow, account_shadow=evidence.account_shadow,
        baseline_shadow=evidence.baseline_shadow,
        private_proof_shadow=evidence.private_proof_shadow,
        remaining_endpoint_shadow=evidence.remaining_endpoint_shadow,
    )
    differences = set(compare_shadow(plan, evidence.legacy, evidence.reviewed_lanes))
    need(inventory_digest(inventory) == before, "INITIAL_ATTESTATION_DRIFT")
    decisions = {(row[0], row[2]): row[-2] for row in plan.resolutions}
    return {
        "state": "SHADOW_PARITY_VERIFIED",
        "inventory_sha256": before,
        "draft_index_sha256": digest(plan.index),
        "lanes": tuple({
            "consumer": consumer,
            "lane": lane,
            "legacy": evidence.legacy[(consumer, lane)],
            "directed": decisions[(consumer, lane)],
            "difference_reviewed": (consumer, lane) in differences,
        } for consumer, lane in sorted(evidence.reviewed_lanes)),
        "activation_authority": False,
        "registry_written": False,
    }


class _PinnedEvidenceRoot:
    """Read only through a retained directory fd; a pathname is not authority.

    This primitive does not establish historical provenance. The collector's
    existing strict chain, Git, receipt and loaded-process gates remain required.
    """

    def __init__(self, path: Path, *, owner_uid: int = 0,
                 layout: Mapping[Path, tuple[int, int, int]] | None = None) -> None:
        self.path = path
        self._owner_uid = owner_uid
        self._layout = dict(layout) if layout is not None else None
        self._fd = self._open_absolute(path)
        try:
            self._directory(os.fstat(self._fd))
            self._identity = self._directory_identity(os.fstat(self._fd))
            self.verify_bound()
        except BaseException:
            os.close(self._fd)
            raise

    def _check_layout(self, path: Path, info: os.stat_result) -> None:
        if self._layout is None:
            return
        expected = self._layout.get(path)
        if expected is not None:
            need((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == expected,
                 "ANCHOR_PARENT_LAYOUT")
        else:
            need(info.st_uid == 0 and not info.st_mode & 0o022, "ANCHOR_PARENT_LAYOUT")

    def _open_absolute(self, path: Path) -> int:
        need(path.anchor == "/" and ".." not in path.parts, "ANCHOR_PATH")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        current = Path("/")
        fd = os.open(current, flags)
        try:
            self._check_layout(current, os.fstat(fd))
            for name in path.parts[1:]:
                child = os.open(name, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                current /= name
                self._check_layout(current, os.fstat(fd))
            return fd
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _directory_identity(info: os.stat_result) -> tuple[int, ...]:
        return info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid

    @staticmethod
    def _file_identity(info: os.stat_result) -> tuple[int, ...]:
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def _directory(self, info: os.stat_result) -> None:
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == self._owner_uid
             and not info.st_mode & 0o022, "ANCHOR_DIRECTORY")

    def verify_bound(self) -> None:
        """Reopen without symlink traversal and compare the kernel identity."""
        fd = self._open_absolute(self.path)
        try:
            need(self._directory_identity(os.fstat(fd)) == self._identity
                 == self._directory_identity(os.fstat(self._fd)), "ANCHOR_REBOUND")
        finally:
            os.close(fd)

    @contextmanager
    def _descend(self, relative: Path) -> Iterator[int]:
        need(not relative.is_absolute() and ".." not in relative.parts, "ANCHOR_RELATIVE")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.dup(self._fd)
        try:
            self._directory(os.fstat(fd))
            for name in relative.parts:
                child = os.open(name, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                self._directory(os.fstat(fd))
            yield fd
        finally:
            os.close(fd)

    def read(self, path: Path, maximum: int, *, allow_empty: bool = False,
             expected: os.stat_result | None = None) -> bytes:
        relative = path.relative_to(self.path)
        need(bool(relative.parts) and ".." not in relative.parts
             and maximum >= 0, "ANCHOR_RELATIVE")
        self.verify_bound()
        with self._descend(relative.parent) as parent:
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                         | os.O_CLOEXEC, dir_fd=parent)
            try:
                info = os.fstat(fd)
                need(stat.S_ISREG(info.st_mode) and info.st_uid == self._owner_uid
                     and info.st_nlink == 1 and not info.st_mode & 0o022,
                     "ANCHOR_FILE")
                need(expected is None or self._file_identity(info) == self._file_identity(expected),
                     "ANCHOR_EXPECTED_FILE_DRIFT")
                need((0 if allow_empty else 1) <= info.st_size <= maximum, "FILE_BOUNDS")
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    raw = stream.read(maximum + 1)
                identity = self._file_identity(info)
                need(len(raw) == info.st_size and self._file_identity(
                    os.fstat(fd)) == identity, "FILE_DRIFT")
                with self._descend(relative.parent) as current:
                    need(self._directory_identity(os.fstat(current))
                         == self._directory_identity(os.fstat(parent))
                         and self._file_identity(os.stat(relative.name, dir_fd=current,
                                                         follow_symlinks=False)) == identity,
                         "ANCHOR_FILE_REBOUND")
            finally:
                os.close(fd)
        self.verify_bound()
        return raw

    def glob(self, pattern: str, limit: int) -> tuple[Path, ...]:
        need("/" not in pattern and limit > 0, "ANCHOR_PATTERN")
        self.verify_bound()
        before = self._file_identity(os.fstat(self._fd))
        with os.scandir(self._fd) as entries:
            names = tuple(islice((entry.name for entry in entries
                                  if fnmatchcase(entry.name, pattern)), limit))
        need(self._file_identity(os.fstat(self._fd)) == before, "ANCHOR_LIST_DRIFT")
        self.verify_bound()
        return tuple(self.path / name for name in names)

    def inspect(self, path: Path, *, directory: bool = False) -> os.stat_result:
        relative = path.relative_to(self.path)
        need(".." not in relative.parts, "ANCHOR_RELATIVE")
        self.verify_bound()
        if directory:
            with self._descend(relative) as fd:
                info = os.fstat(fd)
        else:
            need(bool(relative.parts), "ANCHOR_RELATIVE")
            with self._descend(relative.parent) as parent:
                info = os.stat(relative.name, dir_fd=parent, follow_symlinks=False)
            need(stat.S_ISREG(info.st_mode) and info.st_uid == self._owner_uid
                 and info.st_nlink == 1 and not info.st_mode & 0o022, "ANCHOR_FILE")
        self.verify_bound()
        return info

    def publish_inventory_receipt(self, data: bytes) -> str:
        """Only the content-addressed physical inventory observation receipt."""
        return self._publish_observation_receipt(data, shadow=False)

    def publish_shadow_receipt(self, data: bytes) -> str:
        """Only a full nonauthorizing shadow observation receipt."""
        return self._publish_observation_receipt(data, shadow=True)

    def publish_preinitial_receipt(self, data: bytes) -> str:
        """Separate partial evidence namespace; never accepted as full shadow."""
        row = json.loads(data)
        need(isinstance(row, dict)
             and row.get("state") == "PREINITIAL_EVIDENCE_OBSERVED"
             and row.get("activation_authority") is False
             and row.get("registry_written") is False
             and row.get("runtime_behavior_verified") is False
             and row.get("full_shadow_verified") is False,
             "PREINITIAL_RECEIPT_AUTHORITY")
        return self._publish_observation_receipt(data, shadow=False, preinitial=True)

    def _publish_observation_receipt(self, data: bytes, *, shadow: bool,
                                     preinitial: bool = False) -> str:
        """Fixed namespaces; no caller-supplied filename or target path."""
        need(not (shadow and preinitial), "ANCHOR_RECEIPT_SCOPE")
        maximum = (4 if shadow or preinitial else 1) * 1024 * 1024
        need(0 < len(data) <= maximum and os.geteuid() == self._owner_uid,
             "ANCHOR_RECEIPT_BOUNDS")
        key = digest(data)
        prefix = ("registry-preinitial-" if preinitial else
                  "registry-shadow-" if shadow else "registry-inventory-")
        name = prefix + key + ".json"
        self.verify_bound()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open(name, flags, 0o600, dir_fd=self._fd)
        try:
            os.fchmod(fd, 0o600)
            info = os.fstat(fd)
            need(info.st_uid == self._owner_uid and info.st_gid == os.getegid()
                 and info.st_nlink == 1 and stat.S_ISREG(info.st_mode)
                 and stat.S_IMODE(info.st_mode) == 0o600, "ANCHOR_RECEIPT_METADATA")
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(self._fd)
        need(self.read(self.path / name, len(data)) == data, "ANCHOR_RECEIPT_READBACK")
        return key

    def close(self) -> None:
        os.close(self._fd)


_INVENTORY_ROOTS: ContextVar[tuple[_PinnedEvidenceRoot, ...]] = ContextVar(
    "inventory_roots", default=(),
)


@contextmanager
def _pinned_inventory_roots(
    state_root: Path, backup_root: Path, *, release_root: Path | None = None,
    layout: Mapping[Path, tuple[int, int, int]] | None = None,
) -> Iterator[None]:
    """The fixed observation dispatcher supplies the exact host layout."""
    need(not _INVENTORY_ROOTS.get(), "ANCHOR_CONTEXT_REENTRY")
    paths = (state_root, backup_root) if release_root is None else (
        state_root, backup_root, release_root,
    )
    with ExitStack() as stack:
        roots = []
        for path in paths:
            anchor = (_PinnedEvidenceRoot(path, layout=layout) if layout is not None
                      else _PinnedEvidenceRoot(path))
            stack.callback(anchor.close)
            roots.append(anchor)
        token = _INVENTORY_ROOTS.set(tuple(roots))
        try:
            yield
            for anchor in roots:
                anchor.verify_bound()
        finally:
            _INVENTORY_ROOTS.reset(token)


def _inventory_anchor(path: Path) -> _PinnedEvidenceRoot | None:
    return next((root for root in _INVENTORY_ROOTS.get()
                 if path.is_relative_to(root.path)), None)


_EXIT_HISTORY_READ: ContextVar[bool] = ContextVar("exit_history_read", default=False)


@contextmanager
def _pinned_exit_history(state_root: Path, backup_root: Path) -> Iterator[None]:
    """Pin only the existing controller history roots for locked Exit proofs."""
    from component_release_host import _GLOBAL, _OBSERVATION_CLOSURE, _observation_layout

    if _OBSERVATION_CLOSURE.get() or _PREINITIAL_INVENTORY_READ.get():
        # The read-only dispatcher already holds these exact root fds.
        # Reuse them without switching closure or opening another context.
        roots = _INVENTORY_ROOTS.get()
        need(not _EXIT_HISTORY_READ.get()
             and tuple(root.path for root in roots) == (state_root, backup_root, _GLOBAL.parent),
             "EXIT_HISTORY_SCOPE")
        for root in roots:
            root.verify_bound()
        yield
        for root in roots:
            root.verify_bound()
        return
    _, layout = _observation_layout(state_root, backup_root)
    with _pinned_inventory_roots(state_root, backup_root, layout=layout):
        token = _EXIT_HISTORY_READ.set(True)
        try:
            yield
        finally:
            _EXIT_HISTORY_READ.reset(token)


def _exit_history_anchor(path: Path) -> _PinnedEvidenceRoot | None:
    return _inventory_anchor(path) if _EXIT_HISTORY_READ.get() else None


_PREINITIAL_INVENTORY_READ: ContextVar[bool] = ContextVar("preinitial_inventory_read", default=False)


@contextmanager
def _pinned_preinitial_inventory(state_root: Path, backup_root: Path) -> Iterator[None]:
    """Read-only proof inside the existing locked activation closure."""
    from component_release_host import _OBSERVATION_CLOSURE, _observation_layout

    need(not _OBSERVATION_CLOSURE.get() and not _PREINITIAL_INVENTORY_READ.get()
         and not _EXIT_HISTORY_READ.get(), "PREINITIAL_READ_SCOPE")
    release_root, layout = _observation_layout(state_root, backup_root)
    with _pinned_inventory_roots(state_root, backup_root, release_root=release_root, layout=layout):
        token = _PREINITIAL_INVENTORY_READ.set(True)
        try:
            yield
        finally:
            _PREINITIAL_INVENTORY_READ.reset(token)


def _preinitial_inventory_anchor(path: Path) -> _PinnedEvidenceRoot | None:
    return _inventory_anchor(path) if _PREINITIAL_INVENTORY_READ.get() else None


def _inventory_history_paths(root: Path, pattern: str) -> tuple[Path, ...]:
    anchor = _inventory_anchor(root)
    if anchor is not None:
        need(root == anchor.path, "ANCHOR_HISTORY_ROOT")
        return anchor.glob(pattern, _MAX_JOURNALS + 1)
    return tuple(islice(root.glob(pattern), _MAX_JOURNALS + 1))


def _protected_read(path: Path, maximum: int = _MAX_JOURNAL, *,
                    allow_empty: bool = False) -> bytes:
    anchor = _inventory_anchor(path)
    if anchor is not None:
        return anchor.read(path, maximum, allow_empty=allow_empty)
    from component_release_host import _protected

    def identity(info: os.stat_result) -> tuple[int, ...]:
        # Reading may legitimately change atime; it must not change bytes/owner.
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    info = _protected(path)
    need((0 if allow_empty else 1) <= info.st_size <= maximum, "FILE_BOUNDS")
    raw = path.read_bytes()
    need(len(raw) == info.st_size and identity(_protected(path)) == identity(info),
         "FILE_DRIFT")
    return raw


def _protected_chain(path: Path) -> None:
    from component_release_host import _OBSERVATION_CLOSURE, _protected

    anchor = (_inventory_anchor(path)
              if _OBSERVATION_CLOSURE.get() or _PREINITIAL_INVENTORY_READ.get()
              else _exit_history_anchor(path))
    if anchor is not None:
        anchor.inspect(path, directory=True)
        return
    for parent in (*reversed(path.parents), path):
        _protected(parent, directory=True)


def _history(
    stage: Any, state_root: Path, expected: Mapping[str, tuple[str, str]],
    reviewed_main: str, git_bytes: Callable[..., bytes],
) -> dict[str, AcceptedBinding]:
    paths = _inventory_history_paths(state_root, "dependency-bind-*.jsonl")
    need(len(paths) <= _MAX_JOURNALS, "HISTORY_BOUNDS")
    candidates = []
    for path in paths:
        request = path.name.removeprefix("dependency-bind-").removesuffix(".jsonl")
        need(_DIGEST.fullmatch(request) is not None, "HISTORY_PATH")
        body = _protected_read(path)
        need(body.endswith(b"\n"), "HISTORY_INCOMPLETE")
        last = json.loads(body.splitlines()[-1])
        if last.get("phase") != "COMPONENT_RUNTIME_ACCEPTED":
            continue
        if (last.get("source_commit"), last.get("dependency_digest")) not in expected.values():
            continue
        candidates.append(accepted_binding(
            request, body, reviewed_main=reviewed_main, git_bytes=git_bytes,
            members=stage._binding_members, parse_request=stage.parse_binding_request,
        ))
    return select_bindings(tuple(candidates), expected)


@dataclass(frozen=True, slots=True)
class SelectedRecovery:
    """Physical selection, explicitly not a terminal behavior acceptance."""

    request_digest: str
    journal_digest: str
    reviewed_main: str
    selection: dict[str, Any]
    prepared: bytes
    plan: dict[str, Any]
    manifest_digest: str
    prior_pid: int
    selected_pid: int
    selected_at: datetime
    backup: Path


_RECOVERY = "RUNTIME_RECOVERY_SUPERVISOR"
_RECOVERY_PHASES = (
    "SUCCESSOR_ADMISSION", "SCHEMA_READ_INTENT", "SCHEMA_READ_VERIFIED",
    "SUCCESSOR_STOP_INTENT", "SCHEMA_MUTATION_INTENT", "SCHEMA_TRANSACTION_COMMITTED",
    "SCHEMA_READ_INTENT", "SCHEMA_READ_VERIFIED", "SUCCESSOR_BINDING_INTENT",
    "SUCCESSOR_RELOAD_INTENT", "SUCCESSOR_START_INTENT", "SUCCESSOR_SELECTED_BEHAVIOR_PENDING",
)


def recovery_selection(
    stage: Any, body: bytes, *, expected: tuple[str, str], reviewed_main: str,
    git_bytes: Callable[..., bytes], backup_root: Path,
) -> SelectedRecovery:
    """Read the fixed #511 successor journal; never replay an activation.

    The accepted historical actor-repair rail supplies immutable identity, not
    a generic permission to accept another operation or a failed transition.
    """
    need(0 < len(body) <= 1024 * 1024 and body.endswith(b"\n"), "SUCCESSOR_JOURNAL_BOUNDS")
    rows = [json.loads(line) for line in body.splitlines()]
    need(all(isinstance(row, dict) for row in rows)
         and tuple(row.get("phase") for row in rows) == _RECOVERY_PHASES,
         "SUCCESSOR_JOURNAL_SEQUENCE")
    first, last = rows[0], rows[-1]
    proof = stage._WS_ACTOR_REPAIR
    key = proof["request_sha256"]
    backup = backup_root / ("successor-activation-" + key + ".actor-repair-1")
    main, manifest, prior_pid = (first.get(k) for k in
                                 ("reviewed_main", "manifest_sha256", "prior_pid"))
    need(isinstance(main, str) and _SHA.fullmatch(main) is not None
         and isinstance(manifest, str) and _DIGEST.fullmatch(manifest) is not None
         and type(prior_pid) is int and prior_pid > 0
         and first.get("request_sha256") == key and first.get("backup") == str(backup)
         and first.get("prior_read_failure_journal_sha256") == proof["first_failure_sha256"]
         and first.get("prior_actor_denial_sha256") == proof["denial_sha256"]
         and first.get("management_receipt_seal_sha256") == proof["management_seal"],
         "SUCCESSOR_ADMISSION_IDENTITY")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    raw = _reviewed_request_bytes(main, key, git_bytes)
    need(digest(raw) == key, "SUCCESSOR_REVIEWED_REQUEST")
    selection, prepared = stage._selected_successor_preparation(
        raw, reviewed_main=main, git_bytes=git_bytes,
    )
    plan = stage._successor_request(prepared)
    need(plan["component"] == _RECOVERY
         and (plan["source_commit"], plan["dependency_digest"]) == expected
         and first.get("prepare_request_sha256") == digest(prepared),
         "SUCCESSOR_SELECTED_IDENTITY")
    git_bytes("merge-base", "--is-ancestor", plan["source_commit"], main)
    old = git_bytes("show", plan["baseline_commit"] + ":" + stage._WS_SQL_PATH)
    new = git_bytes("show", plan["source_commit"] + ":" + stage._WS_SQL_PATH)
    programs = stage._ws_schema_programs(old, new)
    for index, operation in ((1, "check_prior"), (4, "apply"), (6, "check_target")):
        prefix = b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\n"
        if operation != "apply":
            prefix += b"SET TRANSACTION READ ONLY;\n"
        sql_sha = digest(prefix + programs[operation])
        need(all(row.get("actor") == "postgres" and row.get("operation") == operation
                 and row.get("sql_sha256") == sql_sha for row in rows[index:index+2]),
             "SUCCESSOR_SCHEMA_EVIDENCE")
    try:
        stamps = [datetime.fromisoformat(row["at"]) for row in rows[1:]]
        need(all(stamp.utcoffset() is not None for stamp in stamps)
             and stamps == sorted(stamps), "SUCCESSOR_CLOCK")
    except (KeyError, ValueError, TypeError) as exc:
        raise BackfillBlocked("COMPONENT_REGISTRY_BACKFILL_SUCCESSOR_CLOCK") from exc
    evidence = last.get("evidence")
    need(isinstance(evidence, dict) and evidence.get("source_commit") == expected[0]
         and type(evidence.get("pid")) is int and evidence["pid"] > 0
         and evidence["pid"] != prior_pid and type(evidence.get("samples")) is int
         and evidence["samples"] >= 3 and type(evidence.get("seconds")) in (int, float)
         and 30 <= evidence["seconds"] <= 120
         and evidence.get("runtime_liveness_verified") is True
         and evidence.get("runtime_behavior_verified") is False
         and last.get("runtime_behavior_verified") is False, "SUCCESSOR_LIVENESS")
    return SelectedRecovery(key, digest(body), main, selection, prepared, plan, manifest,
                            prior_pid, evidence["pid"], stamps[-1], backup)


def _recovery_history(
    stage: Any, state_root: Path, backup_root: Path,
    expected: Mapping[str, tuple[str, str]], reviewed_main: str,
    git_bytes: Callable[..., bytes],
) -> SelectedRecovery | None:
    proof = stage._WS_ACTOR_REPAIR
    prefix = state_root / ("successor-activation-" + proof["request_sha256"])
    path = prefix.with_suffix(".actor-repair-1.jsonl")
    if not os.path.lexists(path):
        return None
    selected = recovery_selection(
        stage, _protected_read(path), expected=expected[_RECOVERY],
        reviewed_main=reviewed_main, git_bytes=git_bytes, backup_root=backup_root,
    )
    for suffix, field in ((".jsonl", "first_failure_sha256"),
                          (".retry-1.jsonl", "denial_sha256")):
        need(digest(_protected_read(prefix.with_suffix(suffix))) == proof[field],
             "SUCCESSOR_PRIOR_HISTORY")
    return selected


def _recovery_invocation_kind(
    process: ProcessIdentity, selected_pid: int, *, observation_only: bool,
) -> str:
    """A newly observed process cannot inherit the predecessor's liveness proof."""
    need(type(selected_pid) is int and selected_pid > 0
         and type(process.pid) is int and process.pid > 0
         and process.start_ticks.isdigit() and process.n_restarts == 0
         and (process.pid == selected_pid or observation_only),
         "SUCCESSOR_PROCESS_DRIFT")
    return ("SUCCESSOR_SELECTED_BEHAVIOR_PENDING" if process.pid == selected_pid
            else "RECOVERY_INVOCATION_OBSERVED")


def _recovery_artifact(
    stage: Any, root: Path, dependency: Path, selected: SelectedRecovery,
    predecessor: AcceptedBinding, state_root: Path, backup_root: Path,
    git_bytes: Callable[..., bytes], *, observation_only: bool = False,
) -> tuple[str, tuple[ProcessIdentity, ...]]:
    """Derive exact sealed bytes from reviewed Git and both historical receipts."""
    owner = stage._OWNERS[_RECOVERY]
    old_root = root.parent / selected.plan["baseline_commit"]
    _protected_chain(old_root)
    _protected_chain(selected.backup)
    old_backup = backup_root / ("dependency-bind-" + predecessor.request_digest)
    _protected_chain(old_backup)
    old_manifest = _protected_read(old_root / "COMPONENT_MANIFEST.json")
    need(predecessor.component == _RECOVERY
         and predecessor.source_commit == old_root.name
         and predecessor.dependency_digest == dependency.name
         and digest(old_manifest) == predecessor.admission_manifest_digest
         and _protected_read(old_backup / "manifest.json") == old_manifest,
         "SUCCESSOR_PREDECESSOR_MANIFEST")
    old_unit = _protected_read(old_backup / "candidate.service")
    candidate, derived_root, files, candidate_unit = stage.sealed_successor_plan(
        selected.prepared, reviewed_main=selected.reviewed_main, git_bytes=git_bytes,
        prior_manifest=old_manifest, prior_unit=old_unit, dependency=dependency,
    )
    need(derived_root == root and digest(files["COMPONENT_MANIFEST.json"])
         == selected.manifest_digest, "SUCCESSOR_DERIVED_ARTIFACT")
    stage._sealed_successor_files(old_root, {
        "COMPONENT_MANIFEST.json": old_manifest,
        **{name: git_bytes("show", old_root.name + ":" + name)
           for name in (owner.entry, *owner.local_sources)},
    })
    stage._sealed_successor_files(root, files)
    receipt = _protected_read(
        state_root / ("successor-" + digest(selected.prepared) + ".json"), 4096,
    )
    stage._verify_successor_prepared_receipt(
        selected.selection, selected.prepared, receipt,
        manifest=files["COMPONENT_MANIFEST.json"], candidate_unit=candidate_unit,
        prior_pid=selected.prior_pid,
    )
    old = git_bytes("show", old_root.name + ":" + stage._WS_SQL_PATH)
    new = git_bytes("show", root.name + ":" + stage._WS_SQL_PATH)
    up, down = stage.ws_recovery_schema_successor(old, new)
    for name, data in (("prior.service", old_unit), ("candidate.service", candidate_unit),
                       ("manifest.json", files["COMPONENT_MANIFEST.json"]),
                       ("preparation.json", receipt), ("forward.sql", up), ("reverse.sql", down)):
        need(_protected_read(selected.backup / name) == data, "SUCCESSOR_BACKUP_DRIFT")
    need(digest(_protected_read(selected.backup / "prior_recovery_journal.json"))
         == stage._WS_ACTOR_REPAIR["recovery_journal_sha256"], "SUCCESSOR_RECOVERY_HISTORY")
    fields = stage._binding_unit(candidate)
    need(fields["NeedDaemonReload"] == "no"
         and fields["FragmentPath"] == str(candidate.unit_path)
         and stage._unit_file(candidate.unit_path) == candidate_unit,
         "SUCCESSOR_UNIT_DRIFT")
    process = _unit_proof(candidate.unit, root, dependency, root / candidate.script_name,
                          candidate.argv, stage._candidate_pythonpath(candidate, root, dependency))
    # This specific receipt proves this process only. A later restart needs
    # independent accepted lineage, not a fabricated terminal behavior event.
    _recovery_invocation_kind(process, selected.selected_pid, observation_only=observation_only)
    need(stage._binding_unit(candidate) == fields, "SUCCESSOR_PROCESS_DRIFT")
    return selected.manifest_digest, (process,)


@dataclass(frozen=True, slots=True)
class AcceptedObserverRecovery:
    request_digest: str
    journal_digest: str
    reviewed_main: str
    selection: dict[str, Any]
    prepared: bytes
    plan: dict[str, Any]
    accepted_at: datetime
    process: dict[str, Any]
    backup: Path
    admission: dict[str, Any]
    adopted_sha256: str
    manifest_sha256: str


_OBSERVER_RECOVERY_SUFFIX = (
    "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT",
    "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
    "DEPLOY_SCOPE_VERIFIED", "COMPONENT_RUNTIME_ACCEPTANCE_PENDING",
    "OBSERVER_RECOVERY_STABILITY_PROVEN", "COMPONENT_RUNTIME_ACCEPTED",
)
_OBSERVER_RETAINED_PREFIX = (
    "ADMISSION", "SUCCESSOR_ADOPTION_INTENT", "RECOVERY_ADOPTION_RETRY_RECONCILED",
    "SUCCESSOR_ADOPTION_INTENT", "SUCCESSOR_ADOPTED", "COMPONENT_PREPARED",
    "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT", "DEPLOY_RELOAD_INTENT",
    "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
    "COMPONENT_FAILURE_CAUSE:COMPONENT_DEPENDENCY_OBSERVER_OWNER_PENDING",
    "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
    "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT",
    "COMPONENT_ROLLBACK_CAUSE:COMPONENT_TRANSITION_PRIOR_INACTIVE_STATE_DRIFT",
    "RECOVERY_RETAINED_ADOPTION_RECONCILED", "RECOVERY_DIRECTORY_SEAL_INTENT",
    "RECOVERY_DIRECTORY_SEALED", "RECOVERY_ADOPTION_REUSED",
)


def observer_recovery_selection(
    stage: Any, request_digest: str, body: bytes, *, expected: tuple[str, str],
    reviewed_main: str, git_bytes: Callable[..., bytes], backup_root: Path,
) -> AcceptedObserverRecovery:
    """Recognize a terminal sealed Observer successor, never a prepared root.

    This is inventory readback of an already accepted component. It cannot
    register legacy compatibility, bridge a checkpoint, chmod or start a unit.
    Only the proven continuation protocol is admitted, not an arbitrary retry.
    """
    need(_DIGEST.fullmatch(request_digest) is not None
         and 0 < len(body) <= _MAX_JOURNAL and body.endswith(b"\n"),
         "OBSERVER_SUCCESSOR_JOURNAL_BOUNDS")
    lines = body.splitlines(keepends=True)
    rows = [json.loads(line) for line in lines]
    need(all(isinstance(row, dict) for row in rows)
         and tuple(row.get("phase") for row in rows)
         == _OBSERVER_RETAINED_PREFIX + _OBSERVER_RECOVERY_SUFFIX,
         "OBSERVER_SUCCESSOR_JOURNAL_SEQUENCE")
    first, retained, seal_intent, sealed, reused = (
        rows[0], rows[18], rows[19], rows[20], rows[21],
    )
    stable, last = rows[-2:]
    main, previous_main, initial_main = (
        retained.get("reviewed_main"), retained.get("previous_main"), first.get("reviewed_main"),
    )
    adopted = rows[4].get("adopted_sha256")
    need(all(isinstance(x, str) and _SHA.fullmatch(x) is not None
             for x in (main, previous_main, initial_main))
         and len({main, previous_main, initial_main}) == 3
         and first.get("request_sha256") == request_digest
         and isinstance(first.get("manifest_sha256"), str)
         and _DIGEST.fullmatch(first["manifest_sha256"]) is not None
         and retained.get("prior_journal_sha256") == digest(b"".join(lines[:18]))
         and retained.get("manifest_sha256") == first["manifest_sha256"]
         and rows[2].get("reviewed_main") == previous_main
         and isinstance(adopted, str) and _DIGEST.fullmatch(adopted) is not None
         and retained.get("adopted_sha256") == reused.get("adopted_sha256") == adopted,
         "OBSERVER_SUCCESSOR_RETAINED_IDENTITY")
    for older, newer in ((initial_main, previous_main), (previous_main, main),
                         (main, reviewed_main)):
        git_bytes("merge-base", "--is-ancestor", older, newer)
    raw = git_bytes("show", main + ":" + _REQUEST)
    need(digest(raw) == request_digest
         and all(git_bytes("show", commit + ":" + _REQUEST) == raw
                 for commit in (initial_main, previous_main)), "OBSERVER_SUCCESSOR_REQUEST")
    selection, prepared = stage._selected_successor_preparation(
        raw, reviewed_main=main, git_bytes=git_bytes,
    )
    plan = stage._successor_request(prepared)
    need(plan["component"] == "ENTRY_OBSERVER"
         and (plan["source_commit"], plan["dependency_digest"]) == expected
         and last.get("source_commit") == expected[0]
         and last.get("dependency_digest") == expected[1]
         and last.get("neighbors_unchanged") is True and last.get("trading_effect") == "NONE"
         and seal_intent.get("source_commit") == sealed.get("source_commit") == expected[0]
         and isinstance(seal_intent.get("manifest_sha256"), str)
         and _DIGEST.fullmatch(seal_intent["manifest_sha256"]) is not None
         and sealed.get("directory_mode") == "0550", "OBSERVER_SUCCESSOR_SELECTED")
    git_bytes("merge-base", "--is-ancestor", expected[0], main)
    process = stable.get("process")
    need(type(stable.get("seconds")) in (int, float) and stable["seconds"] >= 1800
         and type(stable.get("samples")) is int and stable["samples"] > 0
         and stable.get("financial_readiness") == "NOT_CHECKED_HERE"
         and isinstance(process, dict) and process.get("commit") == expected[0]
         and process.get("restarts") == "0" and type(process.get("pid")) is int
         and process["pid"] > 0 and isinstance(process.get("ticks"), str)
         and process["ticks"].isdigit() and isinstance(stable.get("snapshot"), dict),
         "OBSERVER_SUCCESSOR_STABILITY")
    try:
        stamps = [datetime.fromisoformat(row["at"]) for row in rows[1:]]
        need(all(stamp.utcoffset() is not None for stamp in stamps)
             and stamps == sorted(stamps), "OBSERVER_SUCCESSOR_CLOCK")
    except (KeyError, ValueError, TypeError) as exc:
        raise BackfillBlocked("COMPONENT_REGISTRY_BACKFILL_OBSERVER_SUCCESSOR_CLOCK") from exc
    return AcceptedObserverRecovery(
        request_digest, digest(body), main, selection, prepared, plan, stamps[-1],
        process, backup_root / ("observer-recovery-" + request_digest), first, adopted,
        seal_intent["manifest_sha256"],
    )


def _observer_recovery_history(
    stage: Any, state_root: Path, backup_root: Path, expected: tuple[str, str],
    reviewed_main: str, git_bytes: Callable[..., bytes],
) -> AcceptedObserverRecovery | None:
    paths = _inventory_history_paths(state_root, "observer-recovery-*.jsonl")
    need(len(paths) <= _MAX_JOURNALS, "OBSERVER_SUCCESSOR_HISTORY_BOUNDS")
    matches = []
    for path in paths:
        key = path.name.removeprefix("observer-recovery-").removesuffix(".jsonl")
        need(_DIGEST.fullmatch(key) is not None, "OBSERVER_SUCCESSOR_HISTORY_PATH")
        body = _protected_read(path)
        need(body.endswith(b"\n"), "OBSERVER_SUCCESSOR_HISTORY_INCOMPLETE")
        last = json.loads(body.splitlines()[-1])
        if (last.get("phase"), last.get("source_commit"), last.get("dependency_digest")) != (
            "COMPONENT_RUNTIME_ACCEPTED", *expected,
        ):
            continue
        matches.append(observer_recovery_selection(
            stage, key, body, expected=expected, reviewed_main=reviewed_main,
            git_bytes=git_bytes, backup_root=backup_root,
        ))
    need(len(matches) <= 1, "OBSERVER_SUCCESSOR_HISTORY_AMBIGUOUS")
    return matches[0] if matches else None


def _observer_invocation_matches(
    current: dict[str, Any], historical: dict[str, Any], *, observation_only: bool,
) -> bool:
    if current == historical:
        return True
    # Current artifact, binding and process are independently verified by
    # the caller. An old stability proof does not cover a new invocation.
    # For an observation-only backfill, a live successor may have a non-zero
    # systemd restart counter: bounded R06 recovery can replace the process
    # while retaining the reviewed artifact and binding. Production acceptance
    # still requires the exact invocation below (and therefore zero restarts).
    return (observation_only and current["commit"] == historical["commit"]
            and current["cwd"] == historical["cwd"]
            and current["restarts"].isdigit()
            and (current["pid"], current["ticks"]) != (historical["pid"], historical["ticks"]))


def _observer_predecessor_request(
    predecessor: AcceptedBinding, plan: dict[str, Any], *, prior: Path, dependency: Path,
    reviewed_main: str, git_bytes: Callable[..., bytes],
) -> bytes:
    """Bind the planned request to the actual accepted descendant, not a stale main SHA."""
    reference = plan["prior_binding_main"]
    need(predecessor.component == "ENTRY_OBSERVER"
         and predecessor.source_commit == prior.name
         and predecessor.dependency_digest == dependency.name
         and predecessor.request_digest == plan["prior_binding_request_sha256"]
         and isinstance(reference, str) and _SHA.fullmatch(reference) is not None,
         "OBSERVER_SUCCESSOR_PREDECESSOR")
    git_bytes("merge-base", "--is-ancestor", reference, predecessor.reviewed_main)
    git_bytes("merge-base", "--is-ancestor", predecessor.reviewed_main, reviewed_main)
    prior_raw = git_bytes("show", reference + ":" + _REQUEST)
    actual_raw = git_bytes("show", predecessor.reviewed_main + ":" + _REQUEST)
    need(prior_raw == actual_raw and digest(prior_raw) == predecessor.request_digest,
         "OBSERVER_SUCCESSOR_PREDECESSOR_REQUEST")
    return prior_raw


def _observer_recovery_artifact(
    stage: Any, root: Path, dependency: Path, selected: AcceptedObserverRecovery,
    predecessor: AcceptedBinding, state_root: Path, backup_root: Path,
    reviewed_main: str, git_bytes: Callable[..., bytes], *, observation_only: bool = False,
) -> tuple[str, tuple[ProcessIdentity, ...]]:
    """Rebuild the accepted successor from Git and immutable preparation proof."""
    from component_release_host import _ctl, _json, _load_observer_adapter, _verify_rollback_checkpoint
    from component_release_runtime import observer_recovery_manager_matches

    plan = selected.plan
    observer = _verified_adapter(
        stage, "component_dependency_observer", stage._load_observer_dependency,
        reviewed_main, git_bytes, state_root,
    )
    adapter = _verified_adapter(
        stage, "component_release_observer", _load_observer_adapter,
        reviewed_main, git_bytes, state_root,
    )
    prior = root.parent / plan["baseline_commit"]
    _protected_chain(prior)
    _protected_chain(root)
    _protected_chain(selected.backup)
    old_backup = backup_root / ("dependency-bind-" + predecessor.request_digest)
    _protected_chain(old_backup)
    prior_raw = _observer_predecessor_request(
        predecessor, plan, prior=prior, dependency=dependency,
        reviewed_main=reviewed_main, git_bytes=git_bytes,
    )
    pinned = observer.artifact(predecessor.plan, prior, dependency, git_bytes, reviewed_main)
    bound = _protected_read(old_backup / "candidate.service")
    old_journal = _protected_read(
        state_root / ("dependency-bind-" + predecessor.request_digest + ".jsonl"),
    )
    old_proof = _protected_read(old_backup / "manifest.json")
    _verify_rollback_checkpoint(old_backup, old_proof,
                                {"prior.service": pinned, "candidate.service": bound})
    observer.recovery_prior_receipt(
        plan, prior_raw, journal_raw=old_journal, backup_raw=old_proof,
        pinned=pinned, bound=bound, reviewed_main=reviewed_main, git_bytes=git_bytes,
    )
    files, unit = adapter.plan_sealed_recovery_successor(
        baseline=prior.name, payload=root.name, dependency_digest=dependency.name,
        reviewed_main=selected.selection["prepare_commit"],
        prior_manifest_sha256=plan["prior_manifest_sha256"],
        prior_bound_unit_sha256=plan["prior_unit_sha256"],
        manifest=_protected_read(prior / "COMPONENT_MANIFEST.json"),
        pinned_unit=pinned, bound_unit=bound, git_bytes=git_bytes,
    )
    manifest_raw = _protected_read(root / "COMPONENT_MANIFEST.json")
    actual = json.loads(manifest_raw)
    manifest = json.loads(files["COMPONENT_MANIFEST.json"])
    # The protected preparation receipt binds this historical rehearsal digest.
    # Inventory must not depend on mutable research scratch or replay the rehearsal.
    proof_sha = actual.get("candidate_receipt_sha256")
    need(isinstance(proof_sha, str) and _DIGEST.fullmatch(proof_sha) is not None,
         "OBSERVER_SUCCESSOR_REHEARSAL_IDENTITY")
    manifest["candidate_receipt_sha256"] = proof_sha
    manifest["prior_binding_request_sha256"] = predecessor.request_digest
    files["COMPONENT_MANIFEST.json"] = _json(manifest) + b"\n"
    need(files["COMPONENT_MANIFEST.json"] == manifest_raw
         and digest(manifest_raw) == selected.manifest_sha256, "OBSERVER_SUCCESSOR_MANIFEST")
    observer._verify_recovery_artifact(root, files)
    receipt = _protected_read(
        state_root / ("successor-" + digest(selected.prepared) + ".json"), 4096,
    )
    stage._verify_successor_prepared_receipt(
        selected.selection, selected.prepared, receipt,
        manifest=manifest_raw, candidate_unit=unit, prior_pid=0,
    )
    saved = _protected_read(selected.backup / "manifest.json", 4*1024*1024)
    adopted_raw = _protected_read(selected.backup / "adopted.json", 4*1024*1024)
    backup = json.loads(saved)
    adopted = json.loads(adopted_raw)
    need(digest(saved) == selected.admission["manifest_sha256"]
         and digest(adopted_raw) == selected.adopted_sha256
         and backup["request_sha256"] == selected.request_digest
         and backup["reviewed_main"] == selected.admission["reviewed_main"]
         and backup["prepared_sha256"] == digest(selected.prepared)
         and backup["receipt_sha256"] == digest(receipt), "OBSERVER_SUCCESSOR_BACKUP")
    adapter._validate_successor_adoption(
        backup["baseline"], adopted, prior.name, root.name,
        technical_retained=True, registered_predecessor=True,
    )
    _verify_rollback_checkpoint(
        selected.backup, saved,
        {"prior.service": bound, "candidate.service": unit, "preparation.json": receipt},
    )
    fields = stage._binding_unit(observer._OWNER)
    keys = ("WorkingDirectory", "ExecStart", "Restart", "RestartPreventExitStatus",
            "RestartUSec", "StartLimitIntervalUSec", "StartLimitBurst",
            "NeedDaemonReload", "DropInPaths")
    args = ["show", observer._UNIT]
    for key in keys:
        args.extend(("-p", key))
    policy = dict(line.split("=", 1) for line in _ctl(*args).splitlines() if "=" in line)
    need(set(policy) == set(keys) and stage._unit_file(observer._OWNER.unit_path) == unit
         and observer_recovery_manager_matches(policy, unit), "OBSERVER_SUCCESSOR_UNIT")
    candidate_plan = {**predecessor.plan, "source_commit": root.name}
    current = observer.loaded(
        candidate_plan, root, dependency, candidate=True,
        expected_restarts=fields["NRestarts"],
    )
    site = str(dependency / "usr/lib/python3.12/site-packages")
    process = _unit_proof(observer._UNIT, root, dependency, root / observer._ENTRY,
                          (), f"{root}/src:{root}:{site}", cohort=root.name)
    # Historical acceptance is linked to the actual accepted invocation.
    # A later restart needs separate attestation; never invent its stability.
    need(_observer_invocation_matches(current, selected.process, observation_only=observation_only)
         and process.pid == current["pid"]
         and process.start_ticks == current["ticks"] and process.n_restarts == 0
         and stage._binding_unit(observer._OWNER) == fields, "OBSERVER_SUCCESSOR_PROCESS")
    return digest(manifest_raw), (process,)


def _unit_proof(unit: str, root: Path, dependency: Path, script: Path,
                argv: tuple[str, ...], pythonpath: str, *, account: str | None = None,
                cohort: str | None = None) -> ProcessIdentity:
    from component_dependency_closure import verify_loaded
    from component_release_host import _ctl, _unit

    fields = _unit(unit)
    pid = int(fields["MainPID"])
    need(pid > 0 and fields["ActiveState"] == "active" and fields["SubState"] == "running"
         and fields["NRestarts"].isdigit() and fields["WorkingDirectory"] == str(root),
         "UNIT_IDENTITY")
    raw = _ctl("show", unit, "-p", "User", "-p", "Group", "-p", "NeedDaemonReload")
    need(dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
         == {"User": "cripta", "Group": "cripta", "NeedDaemonReload": "no"}, "UNIT_ACTOR")
    proc = Path("/proc") / str(pid)
    ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    lib = str(dependency / "usr/bin") + "/../lib/x86_64-linux-gnu"
    command = [lib + "/ld-linux-x86-64.so.2", "--inhibit-cache", "--library-path", lib,
               "--argv0", str(dependency / "usr/bin/python"), str(dependency / "usr/bin/python3.12"),
               "-B", "-S", "-P", str(script), *argv]
    need((proc / "cwd").resolve() == root
         and (proc / "cmdline").read_bytes() == b"\0".join(os.fsencode(x) for x in command) + b"\0",
         "PROCESS_ARTIFACT")
    env = (proc / "environ").read_bytes().split(b"\0")
    need([x for x in env if x.startswith(b"PYTHONPATH=")] == [
        b"PYTHONPATH=" + pythonpath.encode("ascii")], "PROCESS_IMPORT_PATH")
    for key, value in (("CRIPTA_TRADING_ACCOUNT_ID", account), ("CRIPTA_RELEASE_COMMIT", cohort)):
        if value is not None:
            prefix = key.encode("ascii") + b"="
            need([x for x in env if x.startswith(prefix)] == [prefix + value.encode("ascii")],
                 "PROCESS_ACCOUNT_OR_COHORT")
    verify_loaded(dependency, pid)
    need(_unit(unit) == fields and (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
         == ticks, "PROCESS_DRIFT")
    return ProcessIdentity(unit, pid, ticks, int(fields["NRestarts"]))


def _verify_git_inventory(
    root: Path, commit: str, inventory: Mapping[str, str],
    git_bytes: Callable[..., bytes],
) -> None:
    from component_release_host import archive_files

    need(0 < len(inventory) <= 5000, "SOURCE_INVENTORY")
    files = archive_files(git_bytes("archive", "--format=tar", commit, "--", *sorted(inventory)))
    need(set(files) == set(inventory), "SOURCE_SET")
    for name, data in files.items():
        need(digest(data) == inventory[name] and _protected_read(root / name, allow_empty=True) == data,
             "SOURCE_BYTES")


def _simple_artifact(
    stage: Any, owner: Any, root: Path, dependency: Path, binding: AcceptedBinding,
    backup: Path, git_bytes: Callable[..., bytes],
) -> tuple[str, tuple[ProcessIdentity, ...]]:
    from component_release_host import _protected, archive_files

    plan = binding.plan
    raw = _protected_read(root / "COMPONENT_MANIFEST.json")
    manifest = json.loads(raw)
    need(digest(raw) == binding.admission_manifest_digest
         and _protected_read(backup / "manifest.json") == raw
         and manifest["schema"] == 1 and manifest["component"] == owner.component
         and manifest["source_commit"] == root.name
         and manifest["dependency_digest"] == dependency.name
         and manifest["entrypoint"] == str(root / owner.script_name), "SIMPLE_MANIFEST")
    commit = root.name
    baseline = plan["baseline_commit"]
    git_bytes("merge-base", "--is-ancestor", baseline, commit)
    entry = git_bytes("show", commit + ":" + owner.entry)
    need(digest(entry) == manifest["source_sha256"] == plan["source_sha256"]
         and git_bytes("show", baseline + ":" + owner.entry) == entry
         and _protected_read(root / owner.script_name) == entry, "SIMPLE_ENTRY")
    if owner.component in stage._TRADING_ENTRY_OWNERS:
        local = archive_files(git_bytes("archive", "--format=tar", commit, "--", "src"))
        owner = replace(owner, local_sources=tuple(sorted(local)))
    else:
        local = {name: git_bytes("show", commit + ":" + name) for name in owner.local_sources}
    need(manifest.get("local_sources", {}) == {name: digest(data) for name, data in local.items()},
         "SIMPLE_SOURCE_SET")
    for name, data in local.items():
        need(_protected_read(root / name, allow_empty=True) == data
             and git_bytes("show", baseline + ":" + name) == data, "SIMPLE_SOURCE")
    files = set(local) | {owner.script_name, "COMPONENT_MANIFEST.json"}
    if owner.component in stage._TRADING_ENTRY_OWNERS:
        need(_protected_read(root / "INSTALLED_COMMIT") == (commit + "\n").encode("ascii"),
             "SIMPLE_MARKER")
        files.add("INSTALLED_COMMIT")
    directories = {p.as_posix() for name in files for p in Path(name).parents if p != Path(".")}
    actual = set()
    for path in root.rglob("*"):
        _protected(path, directory=path.is_dir())
        actual.add(path.relative_to(root).as_posix())
    need(actual == files | directories, "SIMPLE_ARTIFACT_SET")
    prior = git_bytes("show", binding.reviewed_main + ":" + owner.prior_fixture)
    candidate = stage.owner_binding(owner, prior, root, dependency)
    need(digest(candidate) == manifest["unit_sha256"]
         and _protected_read(backup / "candidate.service") == candidate
         and stage._unit_bytes(owner, prior) == candidate, "SIMPLE_BINDING")
    stage._binding_unit(owner)
    account = None
    cohort = None
    if owner.component in stage._TRADING_ENTRY_OWNERS:
        account = stage._TRADING_SUB if owner.component == "ENTRY_SUB" else stage._TRADING_MAIN
        cohort = commit
    process = _unit_proof(owner.unit, root, dependency, root / owner.script_name, owner.argv,
                          stage._candidate_pythonpath(owner, root, dependency),
                          account=account, cohort=cohort)
    return digest(raw), (process,)


def _verified_adapter(stage: Any, name: str, loader: Callable[..., Any],
                      reviewed_main: str, git_bytes: Callable[..., bytes],
                      state_root: Path) -> Any:
    import sys

    path = Path(stage.__file__).resolve().parent / (name + ".py")
    if name in sys.modules:
        module = sys.modules[name]
        need(Path(module.__file__).resolve() == path
             and _protected_read(path) == git_bytes("show", reviewed_main +
                 ":operations/infrastructure/" + name + ".py"), "ADAPTER_DRIFT")
        return module
    return loader(reviewed_main, git_bytes, state_root)


def _special_artifact(
    stage: Any, root: Path, dependency: Path, binding: AcceptedBinding,
    units: tuple[str, ...], backup: Path, state_root: Path, reviewed_main: str,
    git_bytes: Callable[..., bytes],
) -> tuple[str, tuple[ProcessIdentity, ...]]:
    from component_release_host import (
        _candidate_files, _private_request_at, _unit, _verify_artifact, parse_request,
    )
    from component_release_runtime import SystemdComponentBindings

    component, plan = binding.component, binding.plan
    proof = json.loads(_protected_read(backup / "manifest.json"))
    need(proof.get("source_commit") == root.name and proof.get("dependency_digest") == dependency.name,
         "SPECIAL_PROOF_IDENTITY")
    site = str(dependency / "usr/lib/python3.12/site-packages")
    entry: str
    paths: str
    cohort = root.name
    if component == "MARKET_SOURCE":
        raw, _ = stage._native_artifact(root, plan)
        meta = json.loads(raw)
        need(digest(raw) == proof["artifact_sha256"], "NATIVE_MANIFEST")
        _verify_git_inventory(root, root.name, meta["overlay_sha256"], git_bytes)
        stage._native_loaded(root, dependency, root.name, candidate=True,
                             expected_restarts=_unit(units[0])["NRestarts"])
        entry, paths = stage._NATIVE_ENTRY, f"{root}/src:{root}:{site}"
    elif component == "ENTRY_OBSERVER":
        adapter = _verified_adapter(stage, "component_dependency_observer",
                                    stage._load_observer_dependency, reviewed_main,
                                    git_bytes, state_root)
        adapter.artifact(plan, root, dependency, git_bytes, reviewed_main)
        raw = _protected_read(root / "COMPONENT_MANIFEST.json")
        need(digest(raw) == proof["manifest_sha256"], "OBSERVER_MANIFEST")
        adapter.loaded(plan, root, dependency, candidate=True,
                       expected_restarts=_unit(units[0])["NRestarts"])
        entry, paths = adapter._ENTRY, f"{root}/src:{root}:{site}"
    elif component == "EXIT":
        adapter = _verified_adapter(stage, "component_dependency_exit",
                                    stage._load_exit_binding, reviewed_main,
                                    git_bytes, state_root)
        adapter.verify_artifact(plan, root, dependency, git_bytes, reviewed_main)
        raw = _protected_read(root / "EXIT_COMPONENT_PREPARED.json")
        meta = json.loads(raw)
        _verify_git_inventory(root, root.name, meta["blob_sha256"], git_bytes)
        need(proof["retained_artifact_sha256"] == plan["payload_sha256"]
             and proof["retained_manifest_sha256"] == plan["manifest_sha256"], "EXIT_MANIFEST")
        adapter.loaded(plan, dependency, new=True,
                       expected_restarts=int(_unit(units[0])["NRestarts"]))
        entry = adapter._ENTRY
        paths = f"{root}/src:{root}/operations/connectivity:{site}"
        cohort = plan["source_compatibility_commit"]
    elif component == "GATEWAY":
        adapter = _verified_adapter(stage, "component_dependency_gateway",
                                    stage._load_gateway_dependency, reviewed_main,
                                    git_bytes, state_root)
        raw = _protected_read(root / adapter._MANIFEST)
        meta = adapter.unseal(raw)
        need(meta["schema"] == "CRIPTA_GATEWAY_COMPONENT_V1"
             and meta["source_commit"] == root.name and meta["dependency_digest"] == dependency.name
             and meta["global_cohort"] == plan["cohort"]
             and digest(raw) == proof["manifest_sha256"]
             and adapter.tree(root, grp.getgrnam("cripta").gr_gid)
             == (meta["tree_sha256"], meta["tree_entries"]), "GATEWAY_MANIFEST")
        _verify_git_inventory(root, root.name, meta["source_files"], git_bytes)
        deployment = _protected_read(adapter._MARKER)
        marker = adapter.unseal(deployment)
        need(deployment == _protected_read(backup / "candidate.deploy")
             and marker["component_commit"] == root.name and marker["manifest_sha256"] == digest(raw)
             and marker["dependency_digest"] == dependency.name
             and _protected_read(adapter._PREARM_UNIT) == _protected_read(backup / "candidate.prearm"),
             "GATEWAY_AUXILIARY")
        adapter.prearm_state()
        adapter.loaded(plan, root, dependency, old_python=plan["restart_python_sha256"],
                       expected_restarts=_unit(units[0])["NRestarts"])
        entry, paths = adapter._ENTRY, f"{root}/src:{root}:{site}"
        cohort = plan["cohort"]
    else:
        need(component == "PRIVATE_RUNTIME", "SPECIAL_SCOPE")
        prior_main = plan["prior_request_main"]
        git_bytes("merge-base", "--is-ancestor", prior_main, reviewed_main)
        prior_raw = _private_request_at(prior_main, git_bytes)
        prior = parse_request(prior_raw)
        need(digest(prior_raw) == plan["prior_request_sha256"]
             and prior["payload"] == root.name and prior["sub_account"] == stage._TRADING_SUB,
             "PRIVATE_PRIOR_REQUEST")
        history = _protected_read(state_root / ("component-" + digest(prior_raw) + ".jsonl"))
        events = [json.loads(line) for line in history.splitlines()]
        raw = _protected_read(root / "COMPONENT_MANIFEST.json")
        need(events[0]["request_sha256"] == digest(prior_raw)
             and events[-1]["phase"] == "COMPONENT_RELEASE_COMMITTED"
             and events[-1]["artifact_sha256"] == digest(raw)
             and events[-1]["installed"] == root.name
             and events[-1]["reviewed_main"] == prior_main
             and proof["source_manifest_sha256"] == digest(raw)
             and proof["prior_journal_sha256"] == digest(history), "PRIVATE_PRIOR_RECEIPT")
        files = _candidate_files(prior, prior.get("helper_commit", prior_main), git_bytes, root)
        _verify_artifact(root, files, prior["dependency_fingerprint"], raw)
        need(_protected_read(root.parent.parent / "COMPONENT_INSTALLED_COMMIT")
             == (root.name + "\n").encode("ascii"), "PRIVATE_MARKER")
        entry = stage._TRADING_PRIVATE
        paths = stage._private_dependency_pythonpath(root, dependency)
        for unit in units:
            stage._private_dependency_loaded(unit, root, root.name, dependency, candidate=True)
            need(SystemdComponentBindings._read(SystemdComponentBindings._path(unit))
                 == _protected_read(backup / (unit + ".candidate")), "PRIVATE_BINDING")
    if component != "PRIVATE_RUNTIME":
        need(len(units) == 1 and stage._unit_file(Path("/etc/systemd/system") / units[0])
             == _protected_read(backup / "candidate.service"), "SPECIAL_BINDING")
    processes = []
    for unit in units:
        sub = component == "PRIVATE_RUNTIME" and "@" in unit
        account = (stage._TRADING_SUB if sub else stage._TRADING_MAIN
                   ) if component == "PRIVATE_RUNTIME" else None
        processes.append(_unit_proof(unit, root, dependency, root / entry,
                                    ("--sub-account=" + stage._TRADING_SUB,) if sub else (),
                                    paths, account=account, cohort=cohort))
    return digest(raw), tuple(processes)



@dataclass(frozen=True, slots=True)
class AcceptedExitSuccessor:
    request_digest: str
    journal_digest: str
    reviewed_main: str
    selection: dict[str, Any]
    prepared: bytes
    plan: dict[str, Any]
    manifest_digest: str
    prior_pid: int
    accepted_at: datetime
    process: dict[str, Any]
    backup: Path
    behavior_verified: bool = True
    # A restored invocation has its own journal, not the PID or behavior
    # evidence of the earlier forward selection of the same immutable bytes.
    artifact_selection: AcceptedExitSuccessor | None = None
    rollback_plan: dict[str, Any] | None = None


def _historical_predecessor_link(
    stage: Any, key: str, plan: dict[str, Any], expected: tuple[str, str],
    reviewed_main: str, git_bytes: Callable[..., bytes], state_root: Path | None,
) -> bool:
    """Accept one exact journal bridge when a prepared request skipped it.

    Some historical Exit preparation requests point at an older successor
    journal while the sealed artifact and the physical journal contain the
    intermediate successor.  A bridge is valid only when its request points
    back to this exact journal, its baseline is this plan's source, and its
    source/dependency pair is the expected predecessor.  Ambiguous or
    unproven bridges remain blocked.
    """
    if plan.get("source_commit") == expected[0] or plan.get("baseline_commit") == expected[0]:
        return True
    return _historical_predecessor_bridge(
        stage, key, plan, expected, reviewed_main, git_bytes, state_root,
    ) is not None


def _historical_predecessor_bridge(
    stage: Any, key: str, plan: dict[str, Any], expected: tuple[str, str],
    reviewed_main: str, git_bytes: Callable[..., bytes], state_root: Path | None,
) -> dict[str, Any] | None:
    """Return the one exact bridge that supersedes a stale predecessor key.

    The bridge is itself authority only for selecting the immediate sealed
    predecessor.  Its request and reviewed head are carried forward so the
    successor package is rebuilt from the same physical lineage as the sealed
    artifact.
    """
    if state_root is None:
        return None
    requested_plan = None
    requested_path = state_root / ("exit-successor-" + key + ".jsonl")
    try:
        requested_body = _protected_read(requested_path, 1024 * 1024)
        requested_rows = [json.loads(line) for line in requested_body.splitlines()]
        requested_first = requested_rows[0]
        requested_raw = _reviewed_request_bytes(
            requested_first["reviewed_main"], key, git_bytes,
        )
        _, requested_prepared = stage._selected_successor_preparation(
            requested_raw, reviewed_main=requested_first["reviewed_main"],
            git_bytes=git_bytes, allow_legacy_exit_preinitial=True,
        )
        requested_plan = stage._successor_request(
            requested_prepared, allow_legacy_exit_preinitial=True,
        )
    except (BackfillBlocked, KeyError, TypeError, ValueError, IndexError, OSError):
        requested_plan = None
    bridges = []
    for path in _inventory_history_paths(state_root, "exit-successor-*.jsonl"):
        bridge_key = path.name.removeprefix("exit-successor-").removesuffix(".jsonl")
        if bridge_key == key or _DIGEST.fullmatch(bridge_key) is None:
            continue
        body = _protected_read(path, 1024 * 1024)
        if not body.endswith(b"\n"):
            continue
        rows = [json.loads(line) for line in body.splitlines()]
        if not rows or rows[0].get("request_sha256") != bridge_key:
            continue
        terminal = rows[-1]
        if terminal.get("phase") not in (
            "COMPONENT_RUNTIME_ACCEPTED", "SUCCESSOR_SELECTED_BEHAVIOR_PENDING",
        ):
            continue
        try:
            raw = _reviewed_request_bytes(rows[0]["reviewed_main"], bridge_key, git_bytes)
            _, prepared = stage._selected_successor_preparation(
                raw, reviewed_main=rows[0]["reviewed_main"], git_bytes=git_bytes,
                allow_legacy_exit_preinitial=True,
            )
            bridge_plan = stage._successor_request(
                prepared, allow_legacy_exit_preinitial=True,
            )
        except (BackfillBlocked, KeyError, TypeError, ValueError):
            continue
        historical_shape = (
            bridge_plan.get("component") == "EXIT"
            and bridge_plan.get("dependency_digest") == expected[1]
            and bridge_plan.get("prior_successor_request_sha256") == key
            and bridge_plan.get("baseline_commit") == plan.get("source_commit")
            and (
                bridge_plan.get("source_commit") == expected[0]
                or bridge_plan.get("baseline_commit") == expected[0]
            )
        )
        physical_predecessor_shape = (
            bridge_plan.get("component") == "EXIT"
            and bridge_plan.get("dependency_digest") == expected[1]
            and bridge_plan.get("prior_successor_request_sha256") == key
            and bridge_plan.get("source_commit") == plan.get("baseline_commit")
            and bridge_plan.get("source_commit") == expected[0]
            and requested_plan is not None
            and requested_plan.get("component") == "EXIT"
            and requested_plan.get("dependency_digest") == expected[1]
            and bridge_plan.get("baseline_commit") == requested_plan.get("source_commit")
        )
        if (
            (historical_shape or physical_predecessor_shape)
            and terminal.get("source_commit") == bridge_plan.get("source_commit")
            and terminal.get("dependency_digest") == expected[1]
            and terminal.get("neighbors_unchanged") is True
            and terminal.get("trading_effect") == "NONE"
        ):
            bridges.append({
                "request_sha256": bridge_key,
                "reviewed_main": rows[0]["reviewed_main"],
                "plan": bridge_plan,
            })
    return bridges[0] if len(bridges) == 1 else None


def exit_successor_selection(
    stage: Any, key: str, body: bytes, *, expected: tuple[str, str],
    reviewed_main: str, git_bytes: Callable[..., bytes], backup_root: Path,
    observation_only: bool = False, state_root: Path | None = None,
    historical_successor: bool = False,
    seen: frozenset[str] = frozenset(),
) -> AcceptedExitSuccessor:
    """Resolve acceptance or explicitly observation-only physical selection."""
    need(key not in seen and len(seen) < 32, "EXIT_SUCCESSOR_LINEAGE_BOUNDS")
    need(_DIGEST.fullmatch(key) is not None and 0 < len(body) <= 1024 * 1024
         and body.endswith(b"\n"), "EXIT_SUCCESSOR_JOURNAL_BOUNDS")
    rows = [json.loads(line) for line in body.splitlines()]
    need(len(rows) >= 6 and all(isinstance(row, dict) for row in rows),
         "EXIT_SUCCESSOR_JOURNAL")
    first, last = rows[0], rows[-1]
    if last.get("phase") in ("SUCCESSOR_ROLLBACK_VERIFIED",
                             "SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING"):
        need(state_root is not None, "EXIT_SUCCESSOR_ROLLBACK_STATE_ROOT")
        assert state_root is not None
        return _exit_rollback_selection(
            stage, key, body, rows, expected=expected, reviewed_main=reviewed_main,
            git_bytes=git_bytes, state_root=state_root, backup_root=backup_root,
            observation_only=observation_only, seen=seen | {key},
        )
    phases = [row.get("phase") for row in rows]
    if "exit_early_protocol" in first:
        need(type(first["exit_early_protocol"]) is int and first["exit_early_protocol"] == 1
             and isinstance(first.get("checkpoint_sha256"), str)
             and _DIGEST.fullmatch(first["checkpoint_sha256"]) is not None,
             "EXIT_SUCCESSOR_EARLY_PROTOCOL")
        prefix = ["SUCCESSOR_ADMISSION",
                  *("SUCCESSOR_" + step for step in stage._EXIT_WINDOW_STEPS)]
    else:
        prefix = ["SUCCESSOR_ADMISSION", "SUCCESSOR_STOP_INTENT",
                  "SUCCESSOR_BINDING_INTENT", "SUCCESSOR_RELOAD_INTENT",
                  "SUCCESSOR_START_INTENT"]
    accepted = phases[-1] == "COMPONENT_RUNTIME_ACCEPTED"
    pending = (observation_only and first.get("exit_early_protocol") == 1
               and phases[-1] == "SUCCESSOR_SELECTED_BEHAVIOR_PENDING")
    need(phases[:len(prefix)] == prefix
         and len(phases) > len(prefix)
         and all(phase == "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"
                 for phase in phases[len(prefix):-1])
         and (accepted or pending), "EXIT_SUCCESSOR_JOURNAL_SEQUENCE")
    main, manifest, prior_pid = (first.get(k) for k in
                                 ("reviewed_main", "manifest_sha256", "prior_pid"))
    backup = backup_root / ("exit-successor-" + key)
    need(isinstance(main, str) and _SHA.fullmatch(main) is not None
         and isinstance(manifest, str) and _DIGEST.fullmatch(manifest) is not None
         and type(prior_pid) is int and prior_pid > 0
         and first.get("request_sha256") == key and first.get("backup") == str(backup),
         "EXIT_SUCCESSOR_ADMISSION")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    raw = _reviewed_request_bytes(main, key, git_bytes)
    need(digest(raw) == key, "EXIT_SUCCESSOR_REQUEST")
    selection, prepared = stage._selected_successor_preparation(
        raw, reviewed_main=main, git_bytes=git_bytes,
        allow_legacy_exit_preinitial=observation_only,
    )
    plan = stage._successor_request(
        prepared, allow_legacy_exit_preinitial=observation_only,
    )
    if historical_successor:
        # A historical successor journal describes a predecessor release. The
        # chain may encode the next predecessor either as the historical
        # source or as the historical baseline, depending on which lineage
        # generation produced the journal; both pins must remain distinct.
        checks = (
            ("COMPONENT", plan.get("component") == "EXIT"),
            ("PREDECESSOR_LINK", _historical_predecessor_link(
                stage, key, plan, expected, reviewed_main, git_bytes, state_root,
            )),
            ("DEPENDENCY", plan.get("dependency_digest") == expected[1]),
            ("HISTORICAL_SOURCE", plan.get("source_commit") != plan.get("baseline_commit")),
            ("PREPARATION", first.get("prepare_request_sha256") == digest(prepared)),
            ("JOURNAL_SOURCE", last.get("source_commit") == plan.get("source_commit")),
            ("JOURNAL_DEPENDENCY", last.get("dependency_digest") == plan.get("dependency_digest")),
            ("NEIGHBORS", last.get("neighbors_unchanged") is True),
            ("TRADING_EFFECT", last.get("trading_effect") == "NONE"),
        )
        for field, valid in checks:
            need(valid, "EXIT_SUCCESSOR_IDENTITY_" + field)
        git_bytes("merge-base", "--is-ancestor", plan["source_commit"], main)
    else:
        checks = (
            ("COMPONENT", plan.get("component") == "EXIT"),
            ("SOURCE", plan.get("source_commit") == expected[0]),
            ("DEPENDENCY", plan.get("dependency_digest") == expected[1]),
            ("PREPARATION", first.get("prepare_request_sha256") == digest(prepared)),
            ("JOURNAL_SOURCE", last.get("source_commit") == expected[0]),
            ("JOURNAL_DEPENDENCY", last.get("dependency_digest") == expected[1]),
            ("NEIGHBORS", last.get("neighbors_unchanged") is True),
            ("TRADING_EFFECT", last.get("trading_effect") == "NONE"),
        )
        for field, valid in checks:
            need(valid, "EXIT_SUCCESSOR_IDENTITY_" + field)
        git_bytes("merge-base", "--is-ancestor", expected[0], main)
    evidence = last.get("evidence")
    need(isinstance(evidence, dict)
         and evidence.get("runtime_behavior_verified") is accepted
         and type(evidence.get("samples")) is int and evidence["samples"] >= 3
         and type(evidence.get("seconds")) in (int, float) and 30 <= evidence["seconds"] <= 120,
         "EXIT_SUCCESSOR_BEHAVIOR")
    if accepted:
        need(evidence.get("financial_readiness") == "NOT_CHECKED_HERE"
             and evidence.get("real_position_exit") == "NOT_EXERCISED", "EXIT_SUCCESSOR_BEHAVIOR")
    else:
        need(last.get("runtime_behavior_verified") is False
             and evidence.get("financial_readiness") == "NOT_VERIFIED"
             and evidence.get("reason") in ("DEPENDENT_READ_UNAVAILABLE",
                                            "SCOPED_BEHAVIOR_UNVERIFIED"),
             "EXIT_SUCCESSOR_PENDING_BEHAVIOR")
    process = evidence.get("process")
    process_commit = plan["source_commit"] if historical_successor else expected[0]
    need(isinstance(process, dict) and process.get("loaded_exit_component_commit") == process_commit
         and process.get("expected_dependency_digest") == expected[1]
         and type(process.get("pid")) is int and process["pid"] > 0
         and process["pid"] == evidence.get("pid") and process["pid"] != prior_pid
         and process.get("n_restarts") == 0, "EXIT_SUCCESSOR_PROCESS")
    for pending in rows[len(prefix):-1]:
        previous = pending.get("evidence")
        need(pending.get("source_commit") == expected[0]
             and pending.get("dependency_digest") == expected[1]
             and pending.get("runtime_behavior_verified") is False
             and isinstance(previous, dict) and previous.get("runtime_behavior_verified") is False
             and previous.get("process") == process,
             "EXIT_SUCCESSOR_PENDING_IDENTITY")
    try:
        stamps = [datetime.fromisoformat(row["at"]) for row in rows[1:]]
        need(all(stamp.utcoffset() is not None for stamp in stamps)
             and stamps == sorted(stamps), "EXIT_SUCCESSOR_CLOCK")
    except (KeyError, ValueError, TypeError) as exc:
        raise BackfillBlocked("COMPONENT_REGISTRY_BACKFILL_EXIT_SUCCESSOR_CLOCK") from exc
    return AcceptedExitSuccessor(key, digest(body), main, selection, prepared, plan,
                                 manifest, prior_pid, stamps[-1], process, backup, accepted)


def _exit_rollback_selection(
    stage: Any, key: str, body: bytes, rows: list[dict[str, Any]], *,
    expected: tuple[str, str], reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, observation_only: bool, seen: frozenset[str],
) -> AcceptedExitSuccessor:
    """Read a repeat-successor rollback without relabeling its predecessor PID.

    Only the protected selection named by the reviewed rollback request may
    supply artifact lineage. The restored process and its behavior must be
    proved by this distinct journal and its sealed early-window checkpoint.
    """
    first, last = rows[0], rows[-1]
    accepted = last["phase"] == "SUCCESSOR_ROLLBACK_VERIFIED"
    need(accepted or observation_only, "EXIT_SUCCESSOR_ROLLBACK_PENDING")
    main, manifest, prior_pid = (first.get(k) for k in
                                 ("reviewed_main", "manifest_sha256", "prior_pid"))
    backup = backup_root / ("exit-successor-" + key)
    need(first.get("phase") == "SUCCESSOR_ADMISSION"
         and type(first.get("exit_early_protocol")) is int and first["exit_early_protocol"] == 1
         and isinstance(first.get("checkpoint_sha256"), str)
         and _DIGEST.fullmatch(first["checkpoint_sha256"]) is not None
         and isinstance(main, str) and _SHA.fullmatch(main) is not None
         and isinstance(manifest, str) and _DIGEST.fullmatch(manifest) is not None
         and type(prior_pid) is int and prior_pid > 0
         and first.get("request_sha256") == key and first.get("backup") == str(backup),
         "EXIT_SUCCESSOR_ROLLBACK_ADMISSION")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    raw = _reviewed_request_bytes(main, key, git_bytes)
    need(digest(raw) == key, "EXIT_SUCCESSOR_ROLLBACK_REQUEST")
    selection, prepared = stage._selected_successor_preparation(
        raw, reviewed_main=main, git_bytes=git_bytes,
    )
    plan = stage._successor_request(prepared)
    prior_key = plan.get("prior_successor_request_sha256")
    need(plan["component"] == "EXIT" and (plan["baseline_commit"], plan["dependency_digest"]) == expected
         and plan["source_commit"] != expected[0] and isinstance(prior_key, str)
         and _DIGEST.fullmatch(prior_key) is not None
         and first.get("prepare_request_sha256") == digest(prepared)
         and (last.get("source_commit"), last.get("dependency_digest")) == expected
         and last.get("neighbors_unchanged") is True and last.get("trading_effect") == "NONE",
         "EXIT_SUCCESSOR_ROLLBACK_IDENTITY")
    git_bytes("merge-base", "--is-ancestor", expected[0], plan["source_commit"])
    git_bytes("merge-base", "--is-ancestor", plan["source_commit"], main)
    previous = exit_successor_selection(
        stage, prior_key, _protected_read(state_root / ("exit-successor-" + prior_key + ".jsonl"),
                                         1024 * 1024),
        expected=expected, reviewed_main=main, git_bytes=git_bytes, backup_root=backup_root,
        observation_only=True, state_root=state_root, seen=seen,
    )
    need(previous.reviewed_main == plan["prior_successor_main"]
         and previous.plan["prior_binding_main"] == plan["prior_binding_main"]
         and previous.plan["prior_binding_request_sha256"] == plan["prior_binding_request_sha256"]
         and previous.process["pid"] == prior_pid, "EXIT_SUCCESSOR_ROLLBACK_LINEAGE")
    evidence = last.get("evidence")
    need(isinstance(evidence, dict)
         and evidence.get("runtime_behavior_verified") is accepted
         and type(evidence.get("samples")) is int and evidence["samples"] >= 3
         and type(evidence.get("seconds")) in (int, float) and 30 <= evidence["seconds"] <= 120,
         "EXIT_SUCCESSOR_ROLLBACK_BEHAVIOR")
    if accepted:
        need(evidence.get("financial_readiness") == "NOT_CHECKED_HERE"
             and evidence.get("real_position_exit") == "NOT_EXERCISED",
             "EXIT_SUCCESSOR_ROLLBACK_BEHAVIOR")
    else:
        need(last.get("runtime_behavior_verified") is False
             and evidence.get("financial_readiness") == "NOT_VERIFIED"
             and evidence.get("reason") in ("DEPENDENT_READ_UNAVAILABLE",
                                            "SCOPED_BEHAVIOR_UNVERIFIED"),
             "EXIT_SUCCESSOR_ROLLBACK_PENDING")
    process = evidence.get("process")
    need(isinstance(process, dict) and process.get("loaded_exit_component_commit") == expected[0]
         and process.get("expected_dependency_digest") == expected[1]
         and type(process.get("pid")) is int and process["pid"] > 0
         and process["pid"] == evidence.get("pid") and process["pid"] != prior_pid
         and str(process.get("pid_start_ticks", "")).isdigit()
         and process.get("n_restarts") == 0, "EXIT_SUCCESSOR_ROLLBACK_PROCESS")
    try:
        stamps = [datetime.fromisoformat(row["at"]) for row in rows[1:]]
        need(all(stamp.utcoffset() is not None for stamp in stamps)
             and stamps == sorted(stamps) and previous.accepted_at <= stamps[0],
             "EXIT_SUCCESSOR_ROLLBACK_CLOCK")
    except (KeyError, ValueError, TypeError) as exc:
        raise BackfillBlocked("COMPONENT_REGISTRY_BACKFILL_EXIT_SUCCESSOR_ROLLBACK_CLOCK") from exc
    return AcceptedExitSuccessor(
        key, digest(body), main, selection, prepared, previous.plan, manifest,
        prior_pid, stamps[-1], process, backup, accepted, previous, plan,
    )


def _exit_successor_history(
    stage: Any, state_root: Path, backup_root: Path, expected: tuple[str, str],
    reviewed_main: str, git_bytes: Callable[..., bytes], *,
    process_identity: tuple[int, str], observation_only: bool = False,
) -> AcceptedExitSuccessor | None:
    paths = _inventory_history_paths(state_root, "exit-successor-*.jsonl")
    need(len(paths) <= _MAX_JOURNALS, "EXIT_SUCCESSOR_HISTORY_BOUNDS")
    matching = []
    forward = ("COMPONENT_RUNTIME_ACCEPTED", "SUCCESSOR_SELECTED_BEHAVIOR_PENDING")
    restored = ("SUCCESSOR_ROLLBACK_VERIFIED", "SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING")
    for path in paths:
        key = path.name.removeprefix("exit-successor-").removesuffix(".jsonl")
        need(_DIGEST.fullmatch(key) is not None, "EXIT_SUCCESSOR_HISTORY_PATH")
        body = _protected_read(path, 1024 * 1024)
        need(body.endswith(b"\n"), "EXIT_SUCCESSOR_HISTORY_INCOMPLETE")
        last = json.loads(body.splitlines()[-1])
        if (last.get("phase") in (*forward, *restored)
                and (last.get("source_commit"), last.get("dependency_digest")) == expected):
            matching.append((key, body, last["phase"]))
    # The original dependency-bind artifact still uses its original reader.
    # A sealed successor must instead prove its exact forward or restored invocation.
    if not any(phase in forward for _, _, phase in matching):
        return None
    matches = [exit_successor_selection(
        stage, key, body, expected=expected, reviewed_main=reviewed_main,
        git_bytes=git_bytes, backup_root=backup_root, observation_only=True, state_root=state_root,
    ) for key, body, _ in matching]
    current = [item for item in matches
               if (item.process["pid"], str(item.process.get("pid_start_ticks", ""))) == process_identity]
    # A reboot may select the same sealed artifact under a new invocation.
    # Observation can reprove that invocation; it cannot inherit acceptance.
    if not current and observation_only and len(matches) == 1 and matches[0].behavior_verified:
        return matches[0]
    need(len(current) == 1, "EXIT_SUCCESSOR_HISTORY_PROCESS")
    need(observation_only or current[0].behavior_verified, "EXIT_SUCCESSOR_PENDING_BEHAVIOR")
    return current[0]


def _verify_exit_early_checkpoint(
    stage: Any, selected: AcceptedExitSuccessor, state_root: Path,
    *, prior: bytes, unit: bytes, manifest: bytes, receipt: bytes,
    rollback_reference: Mapping[str, Any] | None = None,
) -> None:
    """Reconcile the newer actuator's proved command history and sealed checkpoint.

    Legacy receipts retain their original reader. New receipts must prove the
    original predecessor snapshot, not simply omit the additional phases.
    """
    journal = _protected_read(
        state_root / ("exit-successor-" + selected.request_digest + ".jsonl"), 1024 * 1024,
    )
    need(digest(journal) == selected.journal_digest, "EXIT_SUCCESSOR_JOURNAL_DRIFT")
    rows = [json.loads(line) for line in journal.splitlines()]
    first = rows[0]
    if "exit_early_protocol" not in first:
        return
    need(type(first["exit_early_protocol"]) is int and first["exit_early_protocol"] == 1,
         "EXIT_SUCCESSOR_EARLY_PROTOCOL")
    raw = _protected_read(selected.backup / "checkpoint.json", 8 * 1024 * 1024)
    need(digest(raw) == first.get("checkpoint_sha256"), "EXIT_SUCCESSOR_CHECKPOINT_HASH")
    proof = json.loads(raw)
    need(isinstance(proof, dict) and set(proof) == {
        "prior_identity", "prior_commit", "boot_id", "manager_policy", "neighbors",
        "backup", "binding_sha256",
    }, "EXIT_SUCCESSOR_CHECKPOINT_FORMAT")
    identity = proof["prior_identity"]
    plan = selected.rollback_plan if selected.rollback_plan is not None else selected.plan
    need(isinstance(identity, dict) and identity.get("pid") == selected.prior_pid
         and identity.get("loaded_exit_component_commit") == plan["baseline_commit"]
         and identity.get("expected_dependency_digest") == plan["dependency_digest"]
         and proof["prior_commit"] == plan["baseline_commit"]
         and proof["binding_sha256"] == {
             name: digest(data) for name, data in {
                 "prior.service": prior, "candidate.service": unit,
                 "manifest.json": manifest, "preparation.json": receipt,
             }.items()
         }, "EXIT_SUCCESSOR_CHECKPOINT_IDENTITY")
    for name, value in (("backup.json", proof["backup"]), ("neighbors.json", proof["neighbors"])):
        need(_protected_read(selected.backup / name, 8 * 1024 * 1024) == _canonical(value),
             "EXIT_SUCCESSOR_CHECKPOINT_DRIFT")
    new, history, _ = stage._exit_recovery_route(
        rows, prior=prior, candidate=unit, prior_identity=identity,
    )
    restored = selected.artifact_selection is not None
    if restored:
        assert selected.artifact_selection is not None
        need(rollback_reference is not None and proof["backup"] == rollback_reference
             and identity == selected.artifact_selection.process,
             "EXIT_SUCCESSOR_ROLLBACK_REFERENCE")
        terminal = ("SUCCESSOR_ROLLBACK_VERIFIED" if selected.behavior_verified
                    else "SUCCESSOR_ROLLBACK_BEHAVIOR_PENDING")
    else:
        terminal = ("COMPONENT_RUNTIME_ACCEPTED" if selected.behavior_verified
                    else "SUCCESSOR_SELECTED_BEHAVIOR_PENDING")
    need(new is (not restored) and bool(history) and history[-1]["phase"] == terminal
         and history[-1]["evidence"]["process"] == selected.process,
         "EXIT_SUCCESSOR_CHECKPOINT_TERMINAL")


def _reconcile_observed_exit_manifest(
    candidate_root: Path, files: dict[str, bytes], selected: AcceptedExitSuccessor,
) -> dict[str, bytes]:
    """Use accepted terminal manifest bytes for observation-only inventory.

    The journal-selected digest and its protected backup must agree with the
    physical manifest before the normal complete sealed-tree check is run.
    """
    observed_manifest = _protected_read(
        candidate_root / "COMPONENT_MANIFEST.json", 8 * 1024 * 1024,
    )
    if (digest(observed_manifest) == selected.manifest_digest
            and _protected_read(selected.backup / "manifest.json", 8 * 1024 * 1024)
            == observed_manifest):
        return {**files, "COMPONENT_MANIFEST.json": observed_manifest}
    return files


def _exit_successor_sealed_evidence(
    stage: Any, dependency: Path, selected: AcceptedExitSuccessor,
    state_root: Path, backup_root: Path, reviewed_main: str,
    git_bytes: Callable[..., bytes], *, allow_legacy_exit_preinitial: bool = False,
) -> tuple[Any, dict[str, Any], Path, dict[str, bytes], bytes]:
    """Historical artifact/rollback proof, independent of current live PID.

    This never promotes a pending predecessor to behavior-accepted. The
    outer inventory path separately checks the current selected invocation.
    """
    plan = selected.plan
    prior_manifest_override: str | None = None
    if selected.artifact_selection is not None:
        previous = selected.artifact_selection
        rollback = selected.rollback_plan
        assert rollback is not None
        artifact = _exit_successor_sealed_evidence(
            stage, dependency, previous, state_root, backup_root, reviewed_main, git_bytes,
            allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
        )
        adapter, ancestor, root, files, prior = artifact
        original = ancestor.get("original_binding_plan", ancestor)
        prior_manifest = digest(files["COMPONENT_MANIFEST.json"])
        need(root.name == rollback["baseline_commit"]
             and rollback["prior_manifest_sha256"] == prior_manifest
             and rollback["prior_unit_sha256"] == digest(prior),
             "EXIT_SUCCESSOR_ROLLBACK_ARTIFACT")
        _, failed_files, candidate = adapter.historical_successor_source_plan(
            rollback, original, reviewed_main=reviewed_main, git_bytes=git_bytes,
            prior_unit=prior, dependency=dependency,
            allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
        )
        manifest = failed_files["COMPONENT_MANIFEST.json"]
        need(digest(manifest) == selected.manifest_digest, "EXIT_SUCCESSOR_ROLLBACK_MANIFEST")
        receipt = _protected_read(
            state_root / ("successor-" + digest(selected.prepared) + ".json"), 4096,
        )
        stage._verify_successor_prepared_receipt(
            selected.selection, selected.prepared, receipt, manifest=manifest,
            candidate_unit=candidate, prior_pid=selected.prior_pid,
            allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
        )
        _protected_chain(selected.backup)
        for name, data in (("prior.service", prior), ("candidate.service", candidate),
                           ("manifest.json", manifest), ("preparation.json", receipt)):
            need(_protected_read(selected.backup / name) == data, "EXIT_SUCCESSOR_ROLLBACK_BACKUP")
        reference = {
            "mode": "COMPONENT_IMMUTABLE_REFERENCE", "component": "EXIT",
            "prior_commit": root.name, "prior_root": str(root),
            "prior_manifest_sha256": prior_manifest,
            "prior_successor_request_sha256": previous.request_digest,
            "prior_successor_journal_sha256": previous.journal_digest,
            "prior_unit_sha256": digest(prior), "dependency_digest": dependency.name,
            "dependency_lock_sha256": original["dependency_lock_sha256"], "db_scope": "NONE",
        }
        _verify_exit_early_checkpoint(
            stage, selected, state_root, prior=prior, unit=candidate, manifest=manifest,
            receipt=receipt, rollback_reference=reference,
        )
        return artifact
    if "prior_successor_main" in plan:
        # A selected repeat successor already has its own protected
        # preparation and selection evidence. Reconstruct it directly
        # from Git rather than depend on every older physical release.
        key = plan["prior_binding_request_sha256"]
        binding = accepted_binding(
            key, _protected_read(state_root / ("dependency-bind-" + key + ".jsonl")),
            reviewed_main=reviewed_main, git_bytes=git_bytes,
            members=stage._binding_members, parse_request=stage.parse_binding_request,
        )
        need(binding.component == "EXIT" and binding.reviewed_main == plan["prior_binding_main"]
             and binding.dependency_digest == dependency.name, "EXIT_SUCCESSOR_ORIGINAL_BINDING")
        original = binding.plan
        _protected_chain(selected.backup)
        prior = _protected_read(selected.backup / "prior.service", 16384)
        adapter = _verified_adapter(
            stage, "component_dependency_exit", stage._load_exit_binding,
            reviewed_main, git_bytes, state_root,
        )
        candidate_root, files, unit = adapter.historical_successor_source_plan(
            plan, original, reviewed_main=reviewed_main, git_bytes=git_bytes,
            prior_unit=prior, dependency=dependency,
            allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
        )
        if allow_legacy_exit_preinitial:
            prior_root = candidate_root.parent / plan["baseline_commit"]
            _protected_chain(prior_root)
            prior_manifest_override = digest(_protected_read(
                prior_root / "COMPONENT_MANIFEST.json", 8 * 1024 * 1024,
            ))
        prior_plan = {
            **original, "source_commit": plan["baseline_commit"],
            "manifest_sha256": plan["prior_manifest_sha256"],
            "original_binding_plan": original,
        }
    else:
        adapter, prior_plan, _, prior, candidate_root, files, unit = stage._exit_successor_inputs(
            selected.prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
            state_root=state_root, backup_root=backup_root, dependency=dependency,
            allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
        )
    need(candidate_root.name == selected.plan["source_commit"], "EXIT_SUCCESSOR_PLAN")
    if allow_legacy_exit_preinitial:
        # The accepted terminal EXIT journal is the authority for an
        # observation-only registry read.  A historical source reconstruction
        # can reproduce every sealed byte except the manifest after the
        # terminal manifest was repaired by the already-accepted EXIT rail.
        # Reconcile that one byte from the physical root only when the
        # protected terminal backup carries the same digest selected by the
        # journal.  The sealed-file guard below still checks the complete
        # directory, ownership, modes, and every other byte.
        files = _reconcile_observed_exit_manifest(candidate_root, files, selected)
    stage._sealed_successor_files(candidate_root, files)
    manifest = files["COMPONENT_MANIFEST.json"]
    need(digest(manifest) == selected.manifest_digest, "EXIT_SUCCESSOR_MANIFEST")
    receipt = _protected_read(
        state_root / ("successor-" + digest(selected.prepared) + ".json"), 4096,
    )
    if prior_manifest_override is not None:
        receipt_row = json.loads(receipt)
        need(receipt_row.get("prior_manifest_sha256") == prior_manifest_override,
             "EXIT_SUCCESSOR_PRIOR_MANIFEST")
    stage._verify_successor_prepared_receipt(
        selected.selection, selected.prepared, receipt, manifest=manifest,
        candidate_unit=unit, prior_pid=selected.prior_pid,
        prior_manifest_sha256=prior_manifest_override,
        allow_legacy_exit_preinitial=allow_legacy_exit_preinitial,
    )
    _protected_chain(selected.backup)
    for name, data in (("prior.service", prior), ("candidate.service", unit),
                       ("manifest.json", manifest), ("preparation.json", receipt)):
        need(_protected_read(selected.backup / name) == data, "EXIT_SUCCESSOR_BACKUP")
    _verify_exit_early_checkpoint(
        stage, selected, state_root, prior=prior, unit=unit, manifest=manifest, receipt=receipt,
    )
    return adapter, prior_plan, candidate_root, files, unit


def _exit_invocation_matches(current: dict[str, Any], historical: dict[str, Any], *,
                             observation_only: bool) -> bool:
    if current == historical:
        return True
    invocation = {"pid", "pid_start_ticks"}
    return (observation_only and set(current) == set(historical)
            and invocation <= current.keys() and current.get("n_restarts") == 0
            and all(current[key] == historical[key] for key in current.keys() - invocation))


def _exit_successor_artifact(
    stage: Any, root: Path, dependency: Path, selected: AcceptedExitSuccessor,
    predecessor: AcceptedBinding, state_root: Path, backup_root: Path,
    reviewed_main: str, git_bytes: Callable[..., bytes], *, observation_only: bool = False,
) -> tuple[str, tuple[ProcessIdentity, ...]]:
    plan = selected.plan
    need(predecessor.component == "EXIT"
         and predecessor.dependency_digest == dependency.name
         and predecessor.reviewed_main == plan["prior_binding_main"]
         and predecessor.request_digest == plan["prior_binding_request_sha256"],
         "EXIT_SUCCESSOR_PREDECESSOR")
    adapter, prior_plan, candidate_root, files, unit = _exit_successor_sealed_evidence(
        stage, dependency, selected, state_root, backup_root, reviewed_main, git_bytes,
        allow_legacy_exit_preinitial=observation_only,
    )
    original = prior_plan.get("original_binding_plan", prior_plan)
    need(candidate_root == root and original == predecessor.plan
         and predecessor.source_commit == original["source_commit"]
         and prior_plan["source_commit"] == plan["baseline_commit"], "EXIT_SUCCESSOR_PLAN")
    manifest = files["COMPONENT_MANIFEST.json"]
    fields = stage._binding_unit(stage._EXIT_OWNER)
    need(stage._unit_file(stage._EXIT_OWNER.unit_path) == unit, "EXIT_SUCCESSOR_UNIT")
    current = adapter.loaded({**prior_plan, "source_commit": root.name}, dependency, new=True)
    site = str(dependency / "usr/lib/python3.12/site-packages")
    process = _unit_proof(adapter._UNIT, root, dependency, root / adapter._ENTRY, (),
                          f"{root}/src:{root}/operations/connectivity:{site}",
                          cohort=prior_plan["source_compatibility_commit"])
    need(_exit_invocation_matches(current, selected.process, observation_only=observation_only)
         and process.pid == current["pid"]
         and process.start_ticks == str(current["pid_start_ticks"]) and process.n_restarts == 0
         and stage._binding_unit(stage._EXIT_OWNER) == fields, "EXIT_SUCCESSOR_PROCESS_DRIFT")
    return digest(manifest), (process,)


@dataclass(frozen=True, slots=True)
class AcceptedRunningObserver:
    request_digest: str
    journal_digest: str
    reviewed_main: str
    selection: dict[str, Any]
    prepared: bytes
    plan: dict[str, Any]
    accepted_at: datetime
    process: dict[str, Any]
    backup: Path
    admission: dict[str, Any]
    rolled_back: bool


def running_observer_selection(
    stage: Any, request_digest: str, body: bytes, *, expected: tuple[str, str],
    reviewed_main: str, git_bytes: Callable[..., bytes], backup_root: Path,
) -> AcceptedRunningObserver:
    """Admit only the mechanical adapter's exact terminal forward/reverse journal."""
    steps = ("STOP_INTENT", "STOP_PROVEN", "CURSOR_INTENT", "CURSOR_PROVEN",
             "BINDING_INTENT", "BINDING_PROVEN", "RELOAD_INTENT", "RELOAD_PROVEN",
             "START_INTENT", "START_PROVEN")
    forward = ["RUNNING_" + step for step in steps]
    reverse = ["RUNNING_ROLLBACK_" + step for step in steps]
    need(_DIGEST.fullmatch(request_digest) is not None
         and 0 < len(body) <= _MAX_JOURNAL and body.endswith(b"\n"),
         "RUNNING_OBSERVER_JOURNAL_BOUNDS")
    rows = [json.loads(line) for line in body.splitlines()]
    need(len(rows) >= 13 and all(isinstance(row, dict) for row in rows),
         "RUNNING_OBSERVER_JOURNAL_FORMAT")
    first, stable, last = rows[0], rows[-2], rows[-1]
    main = first.get("reviewed_main")
    need(first.get("phase") == "ADMISSION" and first.get("request_sha256") == request_digest
         and isinstance(main, str) and _SHA.fullmatch(main) is not None
         and isinstance(first.get("manifest_sha256"), str)
         and _DIGEST.fullmatch(first["manifest_sha256"]) is not None,
         "RUNNING_OBSERVER_ADMISSION")
    phases = [row.get("phase") for row in rows[1:-2]]
    rollback = last.get("phase") == "COMPONENT_ROLLBACK_VERIFIED"
    if rollback:
        need(phases.count("RUNNING_FAILURE") == 1, "RUNNING_OBSERVER_SEQUENCE")
        cut = phases.index("RUNNING_FAILURE")
        failure = rows[cut + 1]
        start_failure = failure.get("start_failure")
        need(phases[:cut] == (forward[:-1] if start_failure is not None else forward)
             and phases[cut+1:] == reverse
             and (start_failure is None or (
                 isinstance(start_failure, dict)
                 and start_failure.get("marker") == rows[cut].get("marker")
             )), "RUNNING_OBSERVER_SEQUENCE")
    else:
        need(phases == forward and last.get("phase") == "COMPONENT_RUNTIME_ACCEPTED",
             "RUNNING_OBSERVER_SEQUENCE")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    raw = _reviewed_request_bytes(main, request_digest, git_bytes)
    need(digest(raw) == request_digest, "RUNNING_OBSERVER_REQUEST")
    selection, prepared = stage._selected_successor_preparation(
        raw, reviewed_main=main, git_bytes=git_bytes,
    )
    plan = stage._successor_request(prepared)
    commit = plan["baseline_commit"] if rollback else plan["source_commit"]
    need(plan["component"] == "ENTRY_OBSERVER" and plan.get("observer_successor_mode") == "RUNNING"
         and (commit, plan["dependency_digest"]) == expected
         and (last.get("source_commit"), last.get("dependency_digest")) == expected
         and last.get("neighbors_unchanged") is True, "RUNNING_OBSERVER_SELECTED")
    git_bytes("merge-base", "--is-ancestor", plan["baseline_commit"], plan["source_commit"])
    git_bytes("merge-base", "--is-ancestor", plan["source_commit"], main)
    process = stable.get("process")
    need(stable.get("phase") == ("OBSERVER_ROLLBACK_STABILITY_PROVEN" if rollback
                                else "OBSERVER_RUNNING_STABILITY_PROVEN")
         and type(stable.get("seconds")) in (int, float) and stable["seconds"] >= 1800
         and type(stable.get("samples")) is int and stable["samples"] > 0
         and isinstance(process, dict) and process == rows[-3].get("process")
         and process.get("commit") == commit and process.get("restarts") == "0"
         and type(process.get("pid")) is int and process["pid"] > 0
         and isinstance(process.get("ticks"), str) and process["ticks"].isdigit()
         and isinstance(stable.get("snapshot"), dict), "RUNNING_OBSERVER_STABILITY")
    try:
        stamps = [datetime.fromisoformat(row["at"]) for row in rows[1:]]
        need(all(stamp.utcoffset() is not None for stamp in stamps)
             and stamps == sorted(stamps), "RUNNING_OBSERVER_CLOCK")
    except (KeyError, TypeError, ValueError) as exc:
        raise BackfillBlocked("COMPONENT_REGISTRY_BACKFILL_RUNNING_OBSERVER_CLOCK") from exc
    return AcceptedRunningObserver(
        request_digest, digest(body), main, selection, prepared, plan, stamps[-1],
        process, backup_root / ("observer-successor-" + request_digest), first, rollback,
    )


def _running_observer_history(
    stage: Any, state_root: Path, backup_root: Path, expected: tuple[str, str],
    reviewed_main: str, git_bytes: Callable[..., bytes], *,
    process_identity: tuple[int, str], observation_only: bool = False,
) -> AcceptedRunningObserver | None:
    paths = _inventory_history_paths(state_root, "observer-successor-*.jsonl")
    need(len(paths) <= _MAX_JOURNALS, "RUNNING_OBSERVER_HISTORY_BOUNDS")
    matches = []
    for path in paths:
        key = path.name.removeprefix("observer-successor-").removesuffix(".jsonl")
        need(_DIGEST.fullmatch(key) is not None, "RUNNING_OBSERVER_HISTORY_PATH")
        body = _protected_read(path)
        need(body.endswith(b"\n"), "RUNNING_OBSERVER_HISTORY_INCOMPLETE")
        last = json.loads(body.splitlines()[-1])
        if (last.get("phase") not in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ROLLBACK_VERIFIED")
                or (last.get("source_commit"), last.get("dependency_digest")) != expected):
            continue
        matches.append(running_observer_selection(
            stage, key, body, expected=expected, reviewed_main=reviewed_main,
            git_bytes=git_bytes, backup_root=backup_root,
        ))
    if not matches:
        return None
    # A later verified rollback may select a previously accepted artifact.
    # Resolve its journal by the observed process identity, not timestamp.
    current = [match for match in matches
               if (match.process["pid"], match.process["ticks"]) == process_identity]
    if not current and observation_only and len(matches) == 1:
        return matches[0]
    need(len(current) == 1, "RUNNING_OBSERVER_HISTORY_PROCESS")
    return current[0]


def _running_observer_artifact(
    stage: Any, root: Path, dependency: Path, selected: AcceptedRunningObserver,
    state_root: Path, backup_root: Path, reviewed_main: str,
    git_bytes: Callable[..., bytes], *, observation_only: bool = False,
) -> tuple[str, tuple[ProcessIdentity, ...]]:
    from component_release_host import (
        _ctl, _verified_preinitial_observer_process, _verify_rollback_checkpoint,
    )
    from component_release_runtime import observer_recovery_manager_matches

    observer = _verified_adapter(
        stage, "component_dependency_observer", stage._load_observer_dependency,
        reviewed_main, git_bytes, state_root,
    )
    package = observer._running_successor_inputs(
        selected.prepared, prepare_main=selected.selection["prepare_commit"],
        reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
        backup_root=backup_root, dependency=dependency,
    )
    files, unit, bound = package["files"], package["unit"], package["bound"]
    observer._verify_recovery_artifact(package["root"], files)
    need(root == (package["old"] if selected.rolled_back else package["root"]),
         "RUNNING_OBSERVER_ROOT")
    receipt = _protected_read(state_root / ("successor-" + digest(selected.prepared) + ".json"), 4096)
    pid = json.loads(receipt)["prior_pid"]
    stage._verify_successor_prepared_receipt(
        selected.selection, selected.prepared, receipt, manifest=files["COMPONENT_MANIFEST.json"],
        candidate_unit=unit, prior_pid=pid,
    )
    _protected_chain(selected.backup)
    proof_raw = _protected_read(selected.backup / "manifest.json", 4*1024*1024)
    proof = json.loads(proof_raw)
    need(digest(proof_raw) == selected.admission["manifest_sha256"]
         and proof["request_sha256"] == selected.request_digest
         and proof["reviewed_main"] == selected.reviewed_main
         and proof["prepared_sha256"] == digest(selected.prepared)
         and proof["receipt_sha256"] == digest(receipt), "RUNNING_OBSERVER_BACKUP")
    if proof["prior_process"]["pid"] != pid:
        need("preinitial_observation_sha256" in selected.selection, "RUNNING_OBSERVER_BACKUP")
        observed_pid, ticks = _verified_preinitial_observer_process(
            selected.selection, selected.plan, pid, reviewed_main=reviewed_main,
            git_bytes=git_bytes, state_root=state_root, boot_id=proof["boot_id"],
        )
        need(proof["prior_process"]["pid"] == observed_pid
             and proof["prior_process"]["ticks"] == ticks, "RUNNING_OBSERVER_BACKUP")
    _verify_rollback_checkpoint(
        selected.backup, proof_raw,
        {"prior.service": bound, "candidate.service": unit, "preparation.json": receipt},
    )
    manifest = package["previous_manifest"] if selected.rolled_back else files["COMPONENT_MANIFEST.json"]
    binding = bound if selected.rolled_back else unit
    need(_protected_read(root / "COMPONENT_MANIFEST.json") == manifest
         and stage._unit_file(observer._OWNER.unit_path) == binding, "RUNNING_OBSERVER_BINDING")
    keys = ("Id", "LoadState", "FragmentPath", "WorkingDirectory", "ExecStart", "Restart",
            "RestartPreventExitStatus", "RestartUSec", "StartLimitIntervalUSec",
            "StartLimitBurst", "NeedDaemonReload", "DropInPaths")
    args = ["show", observer._UNIT]
    for key in keys:
        args.extend(("-p", key))
    policy = dict(line.split("=", 1) for line in _ctl(*args).splitlines() if "=" in line)
    need(set(policy) == set(keys) and policy["Id"] == observer._UNIT
         and policy["LoadState"] == "loaded"
         and policy["FragmentPath"] == str(observer._OWNER.unit_path)
         and observer_recovery_manager_matches(policy, binding), "RUNNING_OBSERVER_MANAGER")
    fields = stage._binding_unit(observer._OWNER)
    current = observer.loaded({"source_commit": root.name}, root, dependency, candidate=True,
                              expected_restarts=fields["NRestarts"])
    site = str(dependency / "usr/lib/python3.12/site-packages")
    process = _unit_proof(observer._UNIT, root, dependency, root / observer._ENTRY, (),
                          f"{root}/src:{root}:{site}", cohort=root.name)
    need(_observer_invocation_matches(current, selected.process, observation_only=observation_only)
         and process.pid == current["pid"]
         and process.start_ticks == current["ticks"]
         and (observation_only or process.n_restarts == 0)
         and stage._binding_unit(observer._OWNER) == fields, "RUNNING_OBSERVER_PROCESS")
    package["verify_prior"]()
    journal = state_root / ("observer-successor-" + selected.request_digest + ".jsonl")
    need(digest(_protected_read(journal)) == selected.journal_digest, "RUNNING_OBSERVER_JOURNAL_DRIFT")
    return digest(manifest), (process,)


@dataclass(frozen=True, slots=True)
class AcceptedFileSuccessor:
    request_digest: str
    journal_digest: str
    reviewed_main: str
    selection: dict[str, Any]
    prepared: bytes
    plan: dict[str, Any]
    header: dict[str, Any]
    evidence: dict[str, Any]
    accepted_at: datetime
    rollback: bool


def file_successor_selection(
    stage: Any, key: str, body: bytes, *, reviewed_main: str,
    git_bytes: Callable[..., bytes], backup_root: Path,
) -> AcceptedFileSuccessor | None:
    """Read the fixed mechanical owner's terminal receipt; never resume it."""
    need(_DIGEST.fullmatch(key) is not None and 0 < len(body) <= _MAX_JOURNAL
         and body.endswith(b"\n"), "FILE_SUCCESSOR_JOURNAL_BOUNDS")
    rows = [json.loads(line) for line in body.splitlines()]
    need(len(rows) >= 2 and all(isinstance(row, dict) for row in rows),
         "FILE_SUCCESSOR_JOURNAL_FORMAT")
    first, last = rows[0], rows[-1]
    if first.get("phase") != "SUCCESSOR_ADMISSION" or last.get("phase") not in (
        "COMPONENT_RUNTIME_ACCEPTED", "SUCCESSOR_ROLLBACK_VERIFIED",
    ):
        return None
    main = first.get("reviewed_main")
    need(isinstance(main, str) and _SHA.fullmatch(main) is not None
         and first.get("request_sha256") == key
         and first.get("backup") == str(backup_root / ("successor-activation-" + key)),
         "FILE_SUCCESSOR_ADMISSION")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    raw = _reviewed_request_bytes(main, key, git_bytes)
    need(digest(raw) == key, "FILE_SUCCESSOR_REQUEST")
    selection, prepared = stage._selected_successor_preparation(
        raw, reviewed_main=main, git_bytes=git_bytes,
    )
    plan = stage._successor_request(prepared)
    if not stage._file_successor_plan(plan):
        return None
    need(first.get("prepare_request_sha256") == digest(prepared)
         and isinstance(first.get("manifest_sha256"), str)
         and _DIGEST.fullmatch(first["manifest_sha256"]) is not None
         and type(first.get("prior_pid")) is int and first["prior_pid"] > 0,
         "FILE_SUCCESSOR_PREPARATION")
    rollback = last["phase"] == "SUCCESSOR_ROLLBACK_VERIFIED"
    evidence = last.get("evidence")
    commit = plan["baseline_commit"] if rollback else plan["source_commit"]
    need(isinstance(evidence, dict) and evidence.get("source_commit") == commit
         and evidence.get("dependency_digest") == plan["dependency_digest"]
         and evidence.get("runtime_behavior_verified") is True
         and evidence.get("neighbors_unchanged") is True
         and type(evidence.get("pid")) is int and evidence["pid"] > 0
         and evidence["pid"] != first["prior_pid"], "FILE_SUCCESSOR_BEHAVIOR")
    phases = [row.get("phase") for row in rows]
    need("SUCCESSOR_STOP_INTENT" in phases
         and ("SUCCESSOR_ROLLBACK_START_INTENT" if rollback else "SUCCESSOR_START_INTENT")
         in phases and phases.count(last["phase"]) == 1,
         "FILE_SUCCESSOR_SEQUENCE")
    stamp = datetime.fromisoformat(last["at"])
    need(stamp.utcoffset() is not None, "FILE_SUCCESSOR_CLOCK")
    return AcceptedFileSuccessor(key, digest(body), main, selection, prepared, plan,
                                 first, evidence, stamp, rollback)


def _file_successor_history(
    stage: Any, state_root: Path, backup_root: Path,
    expected: Mapping[str, tuple[str, str]], before: Mapping[str, dict[str, str]],
    reviewed_main: str, git_bytes: Callable[..., bytes],
) -> dict[str, AcceptedFileSuccessor]:
    paths = _inventory_history_paths(state_root, "successor-activation-*.jsonl")
    need(len(paths) <= _MAX_JOURNALS, "FILE_SUCCESSOR_HISTORY_BOUNDS")
    selected = {}
    for path in paths:
        key = path.name.removeprefix("successor-activation-").removesuffix(".jsonl")
        # The historical schema-only retry journals are not file successors.
        if _DIGEST.fullmatch(key) is None:
            continue
        body = _protected_read(path)
        need(body.endswith(b"\n"), "FILE_SUCCESSOR_HISTORY_INCOMPLETE")
        last = json.loads(body.splitlines()[-1])
        evidence = last.get("evidence")
        if (last.get("phase") not in ("COMPONENT_RUNTIME_ACCEPTED", "SUCCESSOR_ROLLBACK_VERIFIED")
                or not isinstance(evidence, dict)
                or (evidence.get("source_commit"), evidence.get("dependency_digest"))
                not in expected.values()):
            continue
        entry = file_successor_selection(
            stage, key, body, reviewed_main=reviewed_main, git_bytes=git_bytes,
            backup_root=backup_root,
        )
        if entry is None:
            continue
        component = entry.plan["component"]
        if expected.get(component) != (evidence["source_commit"], evidence["dependency_digest"]):
            continue
        owner = stage._OWNERS[component]
        if int(before[owner.unit]["MainPID"]) != evidence["pid"]:
            continue
        need(component not in selected, "FILE_SUCCESSOR_HISTORY_AMBIGUOUS")
        selected[component] = entry
    return selected


def _file_successor_artifact(
    stage: Any, selected: AcceptedFileSuccessor, dependency: Path,
    state_root: Path, backup_root: Path, reviewed_main: str,
    git_bytes: Callable[..., bytes],
) -> PhysicalMember:
    plan = selected.plan
    component = plan["component"]
    owner = stage._OWNERS[component]
    old = stage._COMPONENTS / owner.root_name / "releases" / plan["baseline_commit"]
    prior_manifest = _protected_read(old / "COMPONENT_MANIFEST.json")
    prior_owner, prior_root, prior_files, prior_unit = stage._ordinary_successor_predecessor(
        plan, reviewed_main=selected.reviewed_main, git_bytes=git_bytes,
        prior_manifest=prior_manifest, dependency=dependency,
    )
    need(prior_root == old, "FILE_SUCCESSOR_PREDECESSOR")
    owner, root, files, unit = stage.sealed_successor_plan(
        selected.prepared, reviewed_main=selected.reviewed_main, git_bytes=git_bytes,
        prior_manifest=prior_manifest, prior_unit=prior_unit, dependency=dependency,
    )
    stage._ordinary_successor_prior_acceptance(
        plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
        state_root=state_root, backup_root=backup_root,
        prior_manifest=prior_manifest, prior_unit=prior_unit,
    )
    stage._sealed_successor_files(old, prior_files)
    stage._sealed_successor_files(root, files)
    manifest = files["COMPONENT_MANIFEST.json"]
    receipt = _protected_read(state_root / ("successor-" + digest(selected.prepared) + ".json"), 4096)
    stage._verify_successor_prepared_receipt(
        selected.selection, selected.prepared, receipt, manifest=manifest,
        candidate_unit=unit, prior_pid=selected.header["prior_pid"],
    )
    need(digest(manifest) == selected.header["manifest_sha256"], "FILE_SUCCESSOR_MANIFEST")
    backup = backup_root / ("successor-activation-" + selected.request_digest)
    _protected_chain(backup)
    checkpoint = selected.header.get("checkpoint_sha256")
    mandatory = {"prior.service": prior_unit, "candidate.service": unit,
                 "prior_manifest.json": prior_manifest, "manifest.json": manifest,
                 "preparation.json": receipt}
    need(isinstance(checkpoint, dict) and set(mandatory) <= set(checkpoint)
         and set(checkpoint) == {path.name for path in backup.iterdir()}
         and all(isinstance(name, str) and re.fullmatch(r"[a-z_]+\.(?:json|service|conf)", name)
                 and isinstance(value, str) and _DIGEST.fullmatch(value) is not None
                 for name, value in checkpoint.items()), "FILE_SUCCESSOR_BACKUP_SCOPE")
    for name, value in checkpoint.items():
        raw = _protected_read(backup / name)
        need(digest(raw) == value and raw == mandatory.get(name, raw), "FILE_SUCCESSOR_BACKUP")
    if selected.rollback:
        owner, root, unit, manifest = prior_owner, old, prior_unit, prior_manifest
    template = git_bytes("show", selected.reviewed_main + ":" + owner.prior_fixture)
    pid = stage._ordinary_successor_live(owner, root, dependency, unit, template)
    need(pid == selected.evidence["pid"], "FILE_SUCCESSOR_LOADED_PID")
    account = None
    cohort = None
    if component in stage._TRADING_ENTRY_OWNERS:
        account = stage._TRADING_SUB if component == "ENTRY_SUB" else stage._TRADING_MAIN
        cohort = root.name
    process = _unit_proof(owner.unit, root, dependency, root / owner.script_name,
                          owner.argv, stage._candidate_pythonpath(owner, root, dependency),
                          account=account, cohort=cohort)
    need(process.pid == pid and process.n_restarts == 0
         and stage._ordinary_successor_live(owner, root, dependency, unit, template) == pid,
         "FILE_SUCCESSOR_PROCESS_DRIFT")
    journal = state_root / ("successor-activation-" + selected.request_digest + ".jsonl")
    need(digest(_protected_read(journal)) == selected.journal_digest, "FILE_SUCCESSOR_JOURNAL_DRIFT")
    return PhysicalMember(component, root.name, digest(manifest), dependency.name,
                          selected.accepted_at, selected.request_digest, (process,),
                          "FILE_SUCCESSOR_ROLLBACK" if selected.rollback else "FILE_SUCCESSOR_ACCEPTED",
                          selected.journal_digest)


@dataclass(frozen=True, slots=True)
class AcceptedSpecialSuccessor:
    key: str
    journal_digest: str
    main: str
    selection: dict[str, Any]
    prepared: bytes
    plan: dict[str, Any]
    header: dict[str, Any]
    terminal: dict[str, Any]
    accepted_at: datetime
    rollback: bool


def special_successor_selection(
    stage: Any, key: str, raw: bytes, *, reviewed_main: str,
    git_bytes: Callable[..., bytes],
) -> AcceptedSpecialSuccessor | None:
    """Only new fixed special-owner terminal journals with exact process evidence."""
    need(_DIGEST.fullmatch(key) is not None and 0 < len(raw) <= _MAX_JOURNAL
         and raw.endswith(b"\n"), "SPECIAL_SUCCESSOR_JOURNAL")
    rows = [json.loads(line) for line in raw.splitlines()]
    need(bool(rows) and all(isinstance(row, dict) for row in rows), "SPECIAL_SUCCESSOR_ROWS")
    first, last = rows[0], rows[-1]
    if first.get("phase") != "ADMISSION" or "registry_processes" not in last:
        return None
    main = first.get("reviewed_main")
    need(isinstance(main, str) and _SHA.fullmatch(main) is not None
         and first.get("request_sha256") == key
         and isinstance(first.get("manifest_sha256"), str)
         and _DIGEST.fullmatch(first["manifest_sha256"]) is not None,
         "SPECIAL_SUCCESSOR_ADMISSION")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    activation = _reviewed_request_bytes(main, key, git_bytes)
    need(digest(activation) == key, "SPECIAL_SUCCESSOR_REQUEST")
    selection, prepared = stage._selected_successor_preparation(
        activation, reviewed_main=main, git_bytes=git_bytes,
    )
    plan = stage._successor_request(prepared)
    component = plan["component"]
    need(component in ("MARKET_SOURCE", "PRIVATE_RUNTIME", "GATEWAY"),
         "SPECIAL_SUCCESSOR_COMPONENT")
    rollback = last.get("phase") == "COMPONENT_ROLLBACK_VERIFIED"
    commit = plan["baseline_commit"] if rollback else plan["source_commit"]
    prefix = "ROLLBACK_" if rollback else "DEPLOY_"
    phases = [row.get("phase") for row in rows]
    need(last.get("phase") in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ROLLBACK_VERIFIED")
         and phases.count(last["phase"]) == 1
         and all(phases.count(prefix + phase) == 1 for phase in (
             "START_INTENT", "IDENTITY_VERIFIED", "SCOPE_VERIFIED",
         )) and last.get("source_commit") == commit
         and last.get("dependency_digest") == plan["dependency_digest"]
         and last.get("neighbors_unchanged") is True, "SPECIAL_SUCCESSOR_TERMINAL")
    _, units = stage.registered_component_scope()[component]
    processes = last["registry_processes"]
    need(isinstance(processes, dict) and set(processes) == set(units)
         and all(isinstance(row, dict) and type(row.get("pid")) is int and row["pid"] > 0
                 and isinstance(row.get("ticks"), str) and row["ticks"].isdigit()
                 and row.get("restarts") == "0" for row in processes.values()),
         "SPECIAL_SUCCESSOR_PROCESSES")
    stamp = datetime.fromisoformat(last["at"])
    need(stamp.utcoffset() is not None, "SPECIAL_SUCCESSOR_CLOCK")
    return AcceptedSpecialSuccessor(key, digest(raw), main, selection, prepared,
                                    plan, first, last, stamp, rollback)


def _special_successor_history(
    stage: Any, state_root: Path, expected: Mapping[str, tuple[str, str]],
    before: Mapping[str, dict[str, str]], reviewed_main: str, git_bytes: Callable[..., bytes],
    *, observation_only: bool = False,
) -> dict[str, AcceptedSpecialSuccessor]:
    """Select the sealed special successor for inventory reconstruction.

    Observation-only readback may see a new PID after reboot.  The terminal
    journal remains the acceptance authority; the current unit is rechecked
    independently by ``_special_successor_artifact`` and is never promoted by
    this selector.
    """
    paths = _inventory_history_paths(state_root, "successor-activation-*.jsonl")
    need(len(paths) <= _MAX_JOURNALS, "SPECIAL_SUCCESSOR_HISTORY_BOUNDS")
    result = {}
    for path in paths:
        key = path.name.removeprefix("successor-activation-").removesuffix(".jsonl")
        if _DIGEST.fullmatch(key) is None:
            continue
        raw = _protected_read(path)
        last = json.loads(raw.splitlines()[-1])
        if "registry_processes" not in last or (
            last.get("source_commit"), last.get("dependency_digest"),
        ) not in expected.values():
            continue
        selected = special_successor_selection(
            stage, key, raw, reviewed_main=reviewed_main, git_bytes=git_bytes,
        )
        if selected is None:
            continue
        component = selected.plan["component"]
        if expected.get(component) != (last["source_commit"], last["dependency_digest"]):
            continue
        if (not observation_only and any(
                before[unit]["MainPID"] != str(row["pid"])
                for unit, row in last["registry_processes"].items())):
            continue
        need(component not in result, "SPECIAL_SUCCESSOR_HISTORY_AMBIGUOUS")
        result[component] = selected
    return result


def _special_successor_artifact(
    stage: Any, selected: AcceptedSpecialSuccessor, dependency: Path,
    state_root: Path, backup_root: Path, reviewed_main: str,
    git_bytes: Callable[..., bytes], *, observation_only: bool = False,
) -> PhysicalMember:
    from component_release_host import _verify_rollback_checkpoint
    from component_release_runtime import SystemdComponentBindings

    plan = selected.plan
    component = plan["component"]
    prefix = "prior" if selected.rollback else "candidate"
    name, units = stage.registered_component_scope()[component]
    root = stage._COMPONENTS / name / "releases" / selected.terminal["source_commit"]
    kwargs = dict(reviewed_main=selected.main, git_bytes=git_bytes,
                  state_root=state_root, backup_root=backup_root, dependency=dependency)
    backup = backup_root / ("successor-activation-" + selected.key)
    proof = _protected_read(backup / "manifest.json")
    meta = json.loads(proof)
    need(digest(proof) == selected.header["manifest_sha256"]
         and meta["request_sha256"] == selected.key and meta["reviewed_main"] == selected.main
         and meta["source_commit"] == plan["source_commit"]
         and meta["prior_commit"] == plan["baseline_commit"]
         and meta["dependency_digest"] == dependency.name, "SPECIAL_SUCCESSOR_CHECKPOINT")
    receipt = _protected_read(state_root / ("successor-" + digest(selected.prepared) + ".json"), 4096)
    prepared = json.loads(receipt)
    prior_pids = None
    identities = {}
    site = str(dependency / "usr/lib/python3.12/site-packages")
    cohort = root.name
    if component == "MARKET_SOURCE":
        package = stage._native_successor_inputs(plan, **kwargs)
        package.verify_prior()
        stage._sealed_successor_files(package.root, package.files)
        manifest = package.manifest
        actual = package.prior_manifest if selected.rollback else manifest
        unit = package.candidate_unit
        bindings = {"prior.service": package.prior_unit, "candidate.service": unit}
        need(meta["artifact_sha256"] == digest(manifest)
             and stage._unit_file(Path("/etc/systemd/system") / units[0])
             == bindings[prefix + ".service"], "SPECIAL_SUCCESSOR_NATIVE_BINDING")
        stage._native_retention_restored()
        identities[units[0]] = stage._native_loaded(root, dependency, root.name, candidate=True)
        entry, paths = stage._NATIVE_ENTRY, f"{root}/src:{root}:{site}"
    elif component == "PRIVATE_RUNTIME":
        package = stage._private_successor_inputs(plan, **kwargs)
        package.verify_prior()
        stage._sealed_successor_files(package.root, package.files)
        manifest = package.manifest
        actual = package.prior_manifest if selected.rollback else manifest
        unit = stage._private_pair_bytes(package.candidate)
        bindings = {u + ".prior": package.previous[u] for u in units}
        bindings.update({u + ".candidate": package.candidate[u] for u in units})
        prior_pids = prepared["prior_pids"]
        need(meta["source_manifest_sha256"] == digest(manifest)
             and _protected_read(root.parent.parent / "COMPONENT_INSTALLED_COMMIT")
             == (root.name + "\n").encode("ascii")
             and stage._private_member_configs() == meta["member_configs"],
             "SPECIAL_SUCCESSOR_PRIVATE_CHECKPOINT")
        for u in units:
            need(SystemdComponentBindings._read(SystemdComponentBindings._path(u))
                 == bindings[u + "." + prefix], "SPECIAL_SUCCESSOR_PRIVATE_BINDING")
            identities[u] = stage._private_dependency_loaded(u, root, root.name, dependency,
                                                             candidate=True)
        entry, paths = stage._TRADING_PRIVATE, stage._private_dependency_pythonpath(root, dependency)
    else:
        gateway = _verified_adapter(stage, "component_dependency_gateway",
                                    stage._load_gateway_dependency, reviewed_main,
                                    git_bytes, state_root)
        package = gateway.successor_inputs(selected.prepared, allow_stage=False, **kwargs)
        package.verify_prior()
        manifest = package.manifest
        actual = (_protected_read(package.old / gateway._MANIFEST)
                  if selected.rollback else manifest)
        bindings = package.bindings
        unit = bindings["candidate.service"]
        gid = grp.getgrnam("cripta").gr_gid
        chosen = {key: bindings[prefix + "." + key] for key in ("service", "prearm", "deploy")}
        candidate_operator = bindings["candidate.operator"]
        marker = gateway.unseal(chosen["deploy"])
        need(marker["operator_sha256"] == digest(candidate_operator),
             "SPECIAL_SUCCESSOR_GATEWAY_OPERATOR")
        legacy_operator_missing = not (
            (backup / "candidate.operator").exists()
            or (backup / "candidate.operator").is_symlink()
        )
        chosen = gateway._gateway_registry_members(
            gateway._gateway_read_members(gid),
            {**chosen, "operator": candidate_operator},
            legacy_prior_operator_sha256=package.legacy_prior_operator_sha256,
            legacy_candidate_operator_missing=legacy_operator_missing,
        )
        need(meta["manifest_sha256"] == digest(manifest)
             and gateway._gateway_read_members(gid) == chosen, "SPECIAL_SUCCESSOR_GATEWAY_BINDING")
        policy, fields = gateway._gateway_manager_policy()
        need(policy == meta["manager_policy"], "SPECIAL_SUCCESSOR_GATEWAY_POLICY")
        gateway._gateway_manager_matches(fields, chosen)
        gateway.prearm_state()
        identities[units[0]] = gateway.loaded(package.plan, root, dependency,
                                              old_python=package.plan["restart_python_sha256"])
        entry, paths = gateway._ENTRY, f"{root}/src:{root}:{site}"
        cohort = package.plan["cohort"]
    stage._verify_successor_prepared_receipt(
        selected.selection, selected.prepared, receipt, manifest=manifest, candidate_unit=unit,
        prior_pid=prepared["prior_pid"], prior_pids=prior_pids,
    )
    if component == "GATEWAY":
        gateway._verify_gateway_rollback_checkpoint(
            backup, proof, {**bindings, "preparation.json": receipt},
            legacy_missing_member=("candidate.operator" if legacy_operator_missing else None),
            legacy_missing_sha256=(digest(bindings["candidate.operator"])
                                  if legacy_operator_missing else None),
        )
    else:
        _verify_rollback_checkpoint(backup, proof, {**bindings, "preparation.json": receipt})
    need(_special_successor_process_identities_match(
             identities, selected.terminal["registry_processes"],
             observation_only=observation_only),
         "SPECIAL_SUCCESSOR_PROCESS_DRIFT")
    processes = []
    for u in units:
        sub = component == "PRIVATE_RUNTIME" and "@" in u
        account = (stage._TRADING_SUB if sub else stage._TRADING_MAIN
                   ) if component == "PRIVATE_RUNTIME" else None
        process = _unit_proof(u, root, dependency, root / entry,
                              ("--sub-account=" + stage._TRADING_SUB,) if sub else (),
                              paths, account=account, cohort=cohort)
        same_invocation = (process.pid == identities[u]["pid"]
                           and process.start_ticks == identities[u]["ticks"])
        need((same_invocation or observation_only) and process.n_restarts == 0,
             "SPECIAL_SUCCESSOR_LOADED_DRIFT")
        processes.append(process)
    journal = state_root / ("successor-activation-" + selected.key + ".jsonl")
    need(digest(_protected_read(journal)) == selected.journal_digest, "SPECIAL_SUCCESSOR_JOURNAL_DRIFT")
    return PhysicalMember(component, root.name, digest(actual), dependency.name,
                          selected.accepted_at, selected.key, tuple(processes),
                          "SPECIAL_SUCCESSOR_ROLLBACK" if selected.rollback else "SPECIAL_SUCCESSOR_ACCEPTED",
                          selected.journal_digest)


def _special_successor_process_identities_match(
    current: Mapping[str, Mapping[str, Any]],
    historical: Mapping[str, Mapping[str, Any]], *, observation_only: bool,
) -> bool:
    """Keep strict PID identity for mutation paths, but allow reboot drift on readback."""
    return observation_only or current == historical


def collect_inventory(
    *, stage: Any, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path,
    lock_path: Path, lock_fd: int, observation_only: bool = False,
) -> tuple[PhysicalMember, ...]:
    """Re-observe the fixed accepted cohort under the existing controller lock.

    No arbitrary unit/commit/path list from a request. Historical request and
    backup bytes are read-only. Shared dependency verified once per digest.
    A completed observation is not a registry write or fresh signed proof.
    """
    from component_release_host import (
        _GLOBAL,
        _OBSERVATION_CLOSURE,
        _component_closure_matches,
        _protected,
    )

    need(os.geteuid() == 0 and _SHA.fullmatch(reviewed_main) is not None, "ACTOR")
    need(observation_only == (_OBSERVATION_CLOSURE.get() or _PREINITIAL_INVENTORY_READ.get()),
         "OBSERVATION_SCOPE")
    need(_component_closure_matches(Path(stage.__file__).resolve().parent, state_root),
         "MANAGEMENT_CLOSURE")
    active = _INVENTORY_ROOTS.get()
    if observation_only:
        need(tuple(root.path for root in active) == (state_root, backup_root, _GLOBAL.parent),
             "ANCHOR_OBSERVATION_SCOPE")
        _protected_chain(_GLOBAL.parent)
    else:
        need(not active, "ANCHOR_OBSERVATION_SCOPE")
    _protected_chain(state_root)
    _protected_chain(backup_root)
    info = _protected(lock_path)
    held = os.fstat(lock_fd)
    need((info.st_dev, info.st_ino) == (held.st_dev, held.st_ino), "LOCK_IDENTITY")
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    source_check()
    return _collect_inventory_body(
        stage=stage, reviewed_main=reviewed_main, git_bytes=git_bytes,
        source_check=source_check, state_root=state_root, backup_root=backup_root,
        observation_only=observation_only,
    )


def _collect_inventory_body(
    *, stage: Any, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], state_root: Path, backup_root: Path,
    observation_only: bool,
) -> tuple[PhysicalMember, ...]:
    from component_release_host import _unit

    scope = stage.registered_component_scope()
    if observation_only:
        _protected_chain(stage._COMPONENTS)
    expected = {}
    before = {}
    for component, (name, units) in sorted(scope.items()):
        parent = stage._COMPONENTS / name / "releases"
        for unit in units:
            fields = _unit(unit)
            before[unit] = fields
            root = Path(fields["WorkingDirectory"])
            need(root.parent == parent and _SHA.fullmatch(root.name) is not None
                 and fields["ActiveState"] == "active" and fields["SubState"] == "running",
                 "UNIT_SOURCE_ROOT")
            if observation_only:
                _protected_chain(root)
            matches = set(re.findall(re.escape(str(stage._COMPONENTS / "dependencies")) +
                                     r"/([a-f0-9]{64})/usr/bin/python(?: |;|$)",
                                     fields["ExecStart"]))
            need(len(matches) == 1, "UNIT_DEPENDENCY")
            identity = (root.name, next(iter(matches)))
            need(expected.get(component, identity) == identity, "GROUP_IDENTITY")
            expected[component] = identity
    special_successors = _special_successor_history(
        stage, state_root, expected, before, reviewed_main, git_bytes,
        observation_only=observation_only,
    )
    file_successors = _file_successor_history(
        stage, state_root, backup_root, expected, before, reviewed_main, git_bytes,
    )
    successor = (None if _RECOVERY in file_successors else _recovery_history(
        stage, state_root, backup_root, expected, reviewed_main, git_bytes,
    ))
    observer_units = scope["ENTRY_OBSERVER"][1]
    need(len(observer_units) == 1, "RUNNING_OBSERVER_UNIT_SCOPE")
    observer_pid = int(before[observer_units[0]]["MainPID"])
    need(observer_pid > 0, "RUNNING_OBSERVER_PID")
    observer_ticks = (Path("/proc") / str(observer_pid) / "stat").read_text().rsplit(")", 1)[1]
    running_observer = _running_observer_history(
        stage, state_root, backup_root, expected["ENTRY_OBSERVER"], reviewed_main, git_bytes,
        process_identity=(observer_pid, observer_ticks.split()[19]),
        **({"observation_only": True} if observation_only else {}),
    )
    observer_successor = (None if running_observer is not None else _observer_recovery_history(
        stage, state_root, backup_root, expected["ENTRY_OBSERVER"], reviewed_main, git_bytes,
    ))
    exit_units = scope["EXIT"][1]
    need(len(exit_units) == 1, "EXIT_SUCCESSOR_UNIT_SCOPE")
    exit_pid = int(before[exit_units[0]]["MainPID"])
    need(exit_pid > 0, "EXIT_SUCCESSOR_PID")
    exit_ticks = (Path("/proc") / str(exit_pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
    exit_successor = _exit_successor_history(
        stage, state_root, backup_root, expected["EXIT"], reviewed_main, git_bytes,
        process_identity=(exit_pid, exit_ticks),
        **({"observation_only": True} if observation_only else {}),
    )
    historical = {component: value for component, value in expected.items()
                  if component not in file_successors and component not in special_successors}
    if running_observer is not None:
        del historical["ENTRY_OBSERVER"]
    if exit_successor is not None:
        exit_plan = exit_successor.plan
        original_commit = exit_plan["baseline_commit"]
        if "prior_successor_main" in exit_plan:
            # Keep the original accepted binding as a distinct historical
            # ancestor, not the current rollback predecessor.
            raw = git_bytes("show", exit_plan["prior_binding_main"] + ":" + _REQUEST)
            matches = tuple(child for child in stage._binding_members(raw)
                            if digest(child) == exit_plan["prior_binding_request_sha256"])
            need(len(matches) == 1, "EXIT_SUCCESSOR_ORIGINAL_BINDING")
            original = stage.parse_binding_request(matches[0])
            need(original["component"] == "EXIT"
                 and original["dependency_digest"] == exit_plan["dependency_digest"],
                 "EXIT_SUCCESSOR_ORIGINAL_BINDING")
            original_commit = original["source_commit"]
        historical["EXIT"] = (original_commit, exit_plan["dependency_digest"])
    if observer_successor is not None:
        historical["ENTRY_OBSERVER"] = (
            observer_successor.plan["baseline_commit"], observer_successor.plan["dependency_digest"],
        )
    if successor is not None:
        historical[_RECOVERY] = (
            successor.plan["baseline_commit"], successor.plan["dependency_digest"],
        )
    receipts = _history(stage, state_root, historical, reviewed_main, git_bytes)
    digests = sorted({dep for _, dep in expected.values()})
    if observation_only:
        for key in digests:
            _protected_chain(stage._COMPONENTS / "dependencies" / key)
    bundles = {key: stage._verify_binding_dependency(state_root, key) for key in digests}
    inventory = []
    for component, (name, units) in sorted(scope.items()):
        if component in special_successors:
            member = _special_successor_artifact(
                stage, special_successors[component], bundles[expected[component][1]],
                state_root, backup_root, reviewed_main, git_bytes,
                observation_only=observation_only,
            )
            need(tuple(p.unit for p in member.processes) == units
                 and (member.source_commit, member.dependency_digest) == expected[component],
                 "SPECIAL_SUCCESSOR_SCOPE")
            inventory.append(member)
            continue
        if component in file_successors:
            member = _file_successor_artifact(
                stage, file_successors[component], bundles[expected[component][1]],
                state_root, backup_root, reviewed_main, git_bytes,
            )
            need(tuple(p.unit for p in member.processes) == units
                 and (member.source_commit, member.dependency_digest) == expected[component],
                 "FILE_SUCCESSOR_SCOPE")
            inventory.append(member)
            continue
        if component == "ENTRY_OBSERVER" and running_observer is not None:
            commit, dependency_digest = expected[component]
            root = stage._COMPONENTS / name / "releases" / commit
            artifact, processes = _running_observer_artifact(
                stage, root, bundles[dependency_digest], running_observer,
                state_root, backup_root, reviewed_main, git_bytes,
                **({"observation_only": True} if observation_only else {}),
            )
            need(tuple(p.unit for p in processes) == units, "PROCESS_SCOPE")
            kind = ("OBSERVER_RUNNING_ROLLBACK" if running_observer.rolled_back
                    else "OBSERVER_RUNNING_ACCEPTED")
            if (processes[0].pid, processes[0].start_ticks) != (
                running_observer.process["pid"], running_observer.process["ticks"],
            ):
                kind = "OBSERVER_INVOCATION_OBSERVED"
            inventory.append(PhysicalMember(
                component, commit, artifact, dependency_digest, running_observer.accepted_at,
                running_observer.request_digest, processes,
                kind, running_observer.journal_digest,
            ))
            continue
        binding = receipts[component]
        if component == "EXIT" and exit_successor is not None:
            root = stage._COMPONENTS / name / "releases" / exit_successor.plan["source_commit"]
            dependency = bundles[exit_successor.plan["dependency_digest"]]
            artifact, processes = _exit_successor_artifact(
                stage, root, dependency, exit_successor, binding, state_root,
                backup_root, reviewed_main, git_bytes, observation_only=observation_only,
            )
            need(tuple(p.unit for p in processes) == units, "PROCESS_SCOPE")
            same_invocation = (processes[0].pid, processes[0].start_ticks) == (
                exit_successor.process["pid"], str(exit_successor.process["pid_start_ticks"]),
            )
            inventory.append(PhysicalMember(
                component, root.name, artifact, dependency.name, exit_successor.accepted_at,
                exit_successor.request_digest, processes,
                ("EXIT_SUCCESSOR_ACCEPTED" if exit_successor.behavior_verified and same_invocation
                 else "EXIT_SUCCESSOR_TRANSITIONAL" if exit_successor.behavior_verified
                 else "EXIT_SUCCESSOR_OBSERVED_PENDING"), exit_successor.journal_digest,
            ))
            continue
        if component == "ENTRY_OBSERVER" and observer_successor is not None:
            root = stage._COMPONENTS / name / "releases" / observer_successor.plan["source_commit"]
            dependency = bundles[observer_successor.plan["dependency_digest"]]
            artifact, processes = _observer_recovery_artifact(
                stage, root, dependency, observer_successor, binding, state_root,
                backup_root, reviewed_main, git_bytes,
                **({"observation_only": True} if observation_only else {}),
            )
            need(tuple(p.unit for p in processes) == units, "PROCESS_SCOPE")
            kind = "OBSERVER_RECOVERY_ACCEPTED"
            if (processes[0].pid, processes[0].start_ticks) != (
                observer_successor.process["pid"], observer_successor.process["ticks"],
            ):
                kind = "OBSERVER_INVOCATION_OBSERVED"
            inventory.append(PhysicalMember(
                component, root.name, artifact, dependency.name, observer_successor.accepted_at,
                observer_successor.request_digest, processes,
                kind, observer_successor.journal_digest,
            ))
            continue
        if component == _RECOVERY and successor is not None:
            root = stage._COMPONENTS / name / "releases" / successor.plan["source_commit"]
            _protected_chain(root)
            artifact, processes = _recovery_artifact(
                stage, root, bundles[successor.plan["dependency_digest"]], successor,
                binding, state_root, backup_root, git_bytes,
                **({"observation_only": True} if observation_only else {}),
            )
            need(tuple(p.unit for p in processes) == units, "PROCESS_SCOPE")
            kind = _recovery_invocation_kind(
                processes[0], successor.selected_pid, observation_only=observation_only,
            )
            inventory.append(PhysicalMember(
                component, root.name, artifact, successor.plan["dependency_digest"],
                successor.selected_at, successor.request_digest, processes,
                kind, successor.journal_digest,
            ))
            continue
        root = stage._COMPONENTS / name / "releases" / binding.source_commit
        dependency = bundles[binding.dependency_digest]
        backup = backup_root / ("dependency-bind-" + binding.request_digest)
        _protected_chain(root)
        _protected_chain(backup)
        need(digest(_protected_read(backup / "manifest.json")) == binding.admission_manifest_digest,
             "BACKUP_MANIFEST")
        if component in stage._OWNERS:
            artifact, processes = _simple_artifact(
                stage, stage._OWNERS[component], root, dependency, binding, backup, git_bytes,
            )
        else:
            artifact, processes = _special_artifact(
                stage, root, dependency, binding, units, backup, state_root, reviewed_main, git_bytes,
            )
        need(tuple(p.unit for p in processes) == units, "PROCESS_SCOPE")
        inventory.append(PhysicalMember(component, binding.source_commit, artifact,
                                        binding.dependency_digest, binding.accepted_at,
                                        binding.request_digest, processes))
    result = tuple(inventory)
    inventory_digest(result)
    need({unit: _unit(unit) for unit in before} == before, "COHORT_CHANGED")
    need(all(p.n_restarts == int(before[p.unit]["NRestarts"])
             for member in result for p in member.processes), "COHORT_RESTART_DRIFT")
    # PID reuse without a systemd field change is not a valid snapshot either.
    for member in result:
        for process in member.processes:
            ticks = (Path("/proc") / str(process.pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
            need(ticks == process.start_ticks, "COHORT_PROCESS_CHANGED")
    source_check()
    return result


@dataclass(frozen=True, slots=True)
class InitialContractEvidence:
    """Trusted endpoint attestation, not a request flag or a catalogue alone."""

    inventory_sha256: str
    provided: tuple[Any, ...]
    required: tuple[Any, ...]
    reviewed_lanes: frozenset[tuple[str, str]]
    legacy: Mapping[tuple[str, str], str]
    r06_equality: tuple[Mapping[str, Any], ...] = ()
    market_shadow: tuple[Mapping[str, Any], ...] = ()
    health_shadow: tuple[Mapping[str, Any], ...] = ()
    account_shadow: tuple[Mapping[str, Any], ...] = ()
    baseline_shadow: tuple[Mapping[str, Any], ...] = ()
    private_proof_shadow: tuple[Mapping[str, Any], ...] = ()
    remaining_endpoint_shadow: tuple[Mapping[str, Any], ...] = ()



def bind_initial_collected_evidence(
    evidence: InitialContractEvidence, *,
    owner_health: tuple[Mapping[str, Any], ...],
    private_proof: tuple[Mapping[str, Any], ...],
    remaining: tuple[Mapping[str, Any], ...],
) -> InitialContractEvidence:
    """Merge controller-owned observations, not caller-supplied verdicts.

    The final build_initial_plan independently verifies each evidence kind.
    This adapter only binds the exact collector-owned lanes and prevents
    the earlier callback from pre-populating or overriding their verdicts.
    """
    from component_registry_health_shadow import entry_health_lanes
    from component_registry_private_proof_shadow import private_proof_lanes
    from component_registry_remaining_sources import remaining_lanes

    owner_scope = frozenset({
        ("LIFECYCLE_SUPERVISOR", "observer-status"),
        ("LIFECYCLE_SUPERVISOR", "exit-status"),
        ("GATEWAY", "exit-status"),
    })
    collected_scope = owner_scope | private_proof_lanes() | remaining_lanes()
    need(len(collected_scope) == 12 and collected_scope <= evidence.reviewed_lanes,
         "INITIAL_COLLECTED_SCOPE")
    need(not evidence.private_proof_shadow and not evidence.remaining_endpoint_shadow
         and set(evidence.legacy) == evidence.reviewed_lanes - collected_scope
         and all((row.get("consumer"), row.get("lane")) in entry_health_lanes()
                 for row in evidence.health_shadow), "INITIAL_EXTERNAL_COLLECTED_LANE")
    legacy = dict(evidence.legacy)
    for rows, scope, status, private in (
        (owner_health, owner_scope, True, False),
        (private_proof, private_proof_lanes(), False, True),
        (remaining, remaining_lanes(), False, False),
    ):
        seen = set()
        for row in rows:
            need(isinstance(row, Mapping), "INITIAL_COLLECTED_IDENTITY")
            identity = row
            if private:
                # The actual endpoint owns a nested, receipt-bound source
                # diagnostic. Its verdict belongs to the outer endpoint.
                # No flattened mock, caller identity override or projection
                # can replace the full independently verified evidence.
                nested = row.get("source")
                need(row.get("evidence_kind") == "PRIVATE_PROOF_ENDPOINT_CONTRACT_SHADOW"
                     and isinstance(nested, Mapping)
                     and nested.get("evidence_kind") == "PRIVATE_PROOF_SOURCE_DIAGNOSTIC"
                     and "consumer" not in row and "lane" not in row,
                     "INITIAL_COLLECTED_PRIVATE_IDENTITY")
                identity = nested
            consumer, lane = identity.get("consumer"), identity.get("lane")
            need(isinstance(consumer, str) and isinstance(lane, str),
                 "INITIAL_COLLECTED_IDENTITY")
            key = (consumer, lane)
            need(key in scope and key not in seen and key not in legacy,
                 "INITIAL_COLLECTED_DUPLICATE")
            if status:
                ready = row.get("legacy_ready")
                need(type(ready) is bool and row.get("directed_ready") is True,
                     "INITIAL_COLLECTED_STATUS")
                legacy[key] = "COMPATIBLE" if ready else "BLOCKED_INPUT_CONTRACT"
            else:
                state = row.get("legacy_state")
                need(state in _STATES and row.get("directed_state") == "COMPATIBLE",
                     "INITIAL_COLLECTED_VERDICT")
                legacy[key] = state
            seen.add(key)
        need(seen == scope, "INITIAL_COLLECTED_COVERAGE")
    need(set(legacy) == evidence.reviewed_lanes, "INITIAL_COLLECTED_COVERAGE")
    return replace(evidence, legacy=legacy, health_shadow=(*evidence.health_shadow, *owner_health),
                   private_proof_shadow=private_proof, remaining_endpoint_shadow=remaining)


def initial_readback(index: bytes, inventory: tuple[PhysicalMember, ...],
                     receipts: Any) -> tuple[bytes, dict[str, tuple[int, ...]]]:
    """Reconstruct the staged index from sealed receipts and actual artifacts."""
    from component_registry_receipts import index_bytes, parse

    inventory_digest(inventory)
    receipts.verify_index(index)
    candidate = parse(index)
    scope = {m.component: m for m in inventory}
    need(set(scope) == set(candidate["members"]), "INITIAL_PHYSICAL_SCOPE")
    rebuilt = {}
    pids = {}
    for component, member in sorted(scope.items()):
        release = asdict(member.release())
        expected = candidate["members"][component]
        need(expected["release"] == release, "INITIAL_PHYSICAL_RELEASE")
        body = receipts._pending_member(candidate, component, release)
        rebuilt[component] = {"release": release, "receipt_digest": digest(_canonical(body))}
        pids[component] = tuple(p.pid for p in member.processes)
    result = index_bytes(candidate["generation_id"], rebuilt)
    need(result == index, "INITIAL_PHYSICAL_INDEX")
    return result, pids


def selected_readback(
    index: bytes, inventory: tuple[PhysicalMember, ...], receipts: Any,
    *, observation_only: bool = False,
) -> tuple[bytes, dict[str, tuple[int, ...]]]:
    """Allow only the transitional lineage already sealed in this exact graph.

    An observation of a new invocation is not acceptance. Existing restrictions
    stay sealed; a successor with no admission cannot inherit the old one.
    """
    from component_registry_receipts import parse

    _require_admissible_inventory(inventory, allow_transitional=True)
    need(all(member.selection_kind != "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"
             for member in inventory), "SELECTED_BEHAVIOR_PENDING")
    result = initial_readback(index, inventory, receipts)
    selected = parse(index)
    for member in inventory:
        observed = _transitional_admission(member)
        if observed is not None:
            body = receipts._pending_member(selected, member.component, asdict(member.release()))
            if "lineage_proof_sha256" not in body:
                if not (observation_only and member.component == "EXIT"
                        and body.get("admission") is None):
                    need(_canonical(body.get("admission")) == _canonical(observed),
                         "SELECTED_ADMISSION_DRIFT")
            else:
                proof = receipts.read_lineage_proof(
                    body["lineage_proof_sha256"], asdict(member.release()),
                )
                verify_lineage_invocation(member, proof, observation_only=observation_only)
    return result


def verify_lineage_invocation(
    member: PhysicalMember, proof: Mapping[str, Any], *, observation_only: bool = False,
) -> None:
    """Never let an observed restart inherit an accepted invocation by PID alone."""
    from component_release_host import _ctl

    need(len(member.processes) == 1 and proof.get("component") == member.component
         and proof.get("selection_journal_sha256") == member.selection_journal_sha256,
         "SELECTED_LINEAGE_PROVENANCE")
    process = member.processes[0]
    actual = {
        **asdict(process),
        "invocation_id": _ctl("show", process.unit, "-p", "InvocationID", "--value").strip(),
    }
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if observation_only:
        need(proof.get("process", {}).get("unit") == actual["unit"]
             and actual["n_restarts"] == 0, "SELECTED_LINEAGE_INVOCATION")
        return
    need(proof.get("process") == actual and proof.get("boot_id") == boot_id,
         "SELECTED_LINEAGE_INVOCATION")


def transition_readback(
    prior: bytes, candidate: bytes, inventory: tuple[PhysicalMember, ...], receipts: Any,
) -> tuple[bytes, dict[str, tuple[int, ...]]]:
    """Select by independently observed physical releases, not the DB pointer."""
    from component_registry_receipts import parse

    inventory_digest(inventory)
    observed = {member.component: asdict(member.release()) for member in inventory}
    matches = tuple(index for index in (prior, candidate)
                    if {component: member["release"]
                        for component, member in parse(index)["members"].items()} == observed)
    need(len(matches) == 1, "TRANSITION_PHYSICAL_SELECTION")
    return selected_readback(matches[0], inventory, receipts)


@dataclass(frozen=True, slots=True)
class PreparedRegistryArtifact:
    """Independently derived artifact, never a runtime acceptance receipt."""

    release: ComponentRelease
    prior_manifest: str
    prior_pids: tuple[int, ...]
    receipt_digest: str


def prepared_registry_artifact(
    stage: Any, *, selection: dict[str, Any], prepared: bytes, reviewed_main: str,
    git_bytes: Callable[..., bytes], state_root: Path, backup_root: Path,
) -> PreparedRegistryArtifact:
    """Reuse the existing fixed, read-only package derivations for every owner."""
    from bybit_workbench.component_compatibility_registry import ComponentRelease

    plan = stage._successor_request(prepared)
    component = plan["component"]
    git_bytes("merge-base", "--is-ancestor", selection["prepare_commit"], reviewed_main)
    need(_reviewed_request_bytes(selection["prepare_commit"], selection["prepare_request_sha256"],
                                 git_bytes) == prepared
         and selection["prepare_request_sha256"] == digest(prepared)
         and selection["component"] == component, "PREPARED_REGISTRY_REQUEST")
    dependency = stage._verify_binding_dependency(state_root, plan["dependency_digest"])
    kwargs = dict(reviewed_main=reviewed_main, git_bytes=git_bytes,
                  state_root=state_root, backup_root=backup_root, dependency=dependency)
    prior_pids = None
    if component == "ENTRY_OBSERVER":
        need(plan.get("observer_successor_mode") == "RUNNING", "PREPARED_REGISTRY_OBSERVER_MODE")
        observer = _verified_adapter(stage, "component_dependency_observer",
                                     stage._load_observer_dependency, reviewed_main,
                                     git_bytes, state_root)
        package = observer._running_successor_inputs(
            prepared, prepare_main=selection["prepare_commit"], **kwargs,
        )
        root, files, unit = package["root"], package["files"], package["unit"]
        observer._verify_recovery_artifact(root, files)
        manifest = files["COMPONENT_MANIFEST.json"]
    elif component == "EXIT":
        _, _, _, _, root, files, unit = stage._exit_successor_inputs(prepared, **kwargs)
        stage._sealed_successor_files(root, files)
        manifest = files["COMPONENT_MANIFEST.json"]
    elif component == "MARKET_SOURCE":
        package = stage._native_successor_inputs(plan, **kwargs)
        root, manifest, unit = package.root, package.manifest, package.candidate_unit
        stage._sealed_successor_files(root, package.files)
    elif component == "PRIVATE_RUNTIME":
        package = stage._private_successor_inputs(plan, **kwargs)
        root, manifest = package.root, package.manifest
        unit = stage._private_pair_bytes(package.candidate)
        stage._sealed_successor_files(root, package.files)
    elif component == "GATEWAY":
        gateway = _verified_adapter(stage, "component_dependency_gateway",
                                    stage._load_gateway_dependency, reviewed_main,
                                    git_bytes, state_root)
        package = gateway.successor_inputs(prepared, allow_stage=False, **kwargs)
        root, manifest, unit = package.root, package.manifest, package.bindings["candidate.service"]
    else:
        need(stage._file_successor_plan(plan), "PREPARED_REGISTRY_FILE_SCOPE")
        owner = stage._OWNERS[component]
        old = stage._COMPONENTS / owner.root_name / "releases" / plan["baseline_commit"]
        prior_manifest = _protected_read(old / "COMPONENT_MANIFEST.json")
        _, prior_root, prior_files, prior_unit = stage._ordinary_successor_predecessor(
            plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
            prior_manifest=prior_manifest, dependency=dependency,
        )
        need(prior_root == old, "PREPARED_REGISTRY_PREDECESSOR")
        stage._sealed_successor_files(old, prior_files)
        stage._ordinary_successor_prior_acceptance(
            plan, reviewed_main=reviewed_main, git_bytes=git_bytes,
            state_root=state_root, backup_root=backup_root,
            prior_manifest=prior_manifest, prior_unit=prior_unit,
        )
        _, root, files, unit = stage.sealed_successor_plan(
            prepared, reviewed_main=reviewed_main, git_bytes=git_bytes,
            prior_manifest=prior_manifest, prior_unit=prior_unit, dependency=dependency,
        )
        stage._sealed_successor_files(root, files)
        manifest = files["COMPONENT_MANIFEST.json"]
    name, units = stage.registered_component_scope()[component]
    need(root == stage._COMPONENTS / name / "releases" / plan["source_commit"],
         "PREPARED_REGISTRY_ROOT")
    receipt = _protected_read(state_root / ("successor-" + digest(prepared) + ".json"), 4096)
    body = json.loads(receipt)
    if component == "PRIVATE_RUNTIME":
        prior_pids = body["prior_pids"]
        need(set(prior_pids) == set(units), "PREPARED_REGISTRY_PID_SCOPE")
    stage._verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=manifest, candidate_unit=unit,
        prior_pid=body["prior_pid"], prior_pids=prior_pids,
    )
    pids = tuple(prior_pids[u] for u in units) if prior_pids else (body["prior_pid"],)
    artifact = digest(manifest)
    identity = digest(_canonical([component, root.name, artifact, dependency.name]))
    return PreparedRegistryArtifact(
        ComponentRelease(component, "artifact-" + identity, root.name, artifact, dependency.name),
        plan["prior_manifest_sha256"], pids, digest(receipt),
    )


def verify_prepared_registry_prior(
    artifact: PreparedRegistryArtifact, inventory: tuple[PhysicalMember, ...],
) -> None:
    matching = [member for member in inventory if member.component == artifact.release.component_id]
    need(len(matching) == 1 and matching[0].artifact_digest == artifact.prior_manifest
         and matching[0].dependency_digest == artifact.release.dependency_closure_digest
         and tuple(p.pid for p in matching[0].processes) == artifact.prior_pids,
         "PREPARED_REGISTRY_PRIOR_PROCESS")


def verify_preinitial_prepared_prior(
    stage: Any, artifact: PreparedRegistryArtifact, inventory: tuple[PhysicalMember, ...], *,
    selection: dict[str, Any], prepared: bytes, reviewed_main: str,
    git_bytes: Callable[..., bytes], state_root: Path, backup_root: Path,
) -> dict[str, Any] | None:
    """Only a running Observer restart may obtain a fresh predecessor proof.

    All other owners and permanent registry transitions retain the exact old
    PID gate. A restarted process must pass the same live DB/owner/unit checks
    as original preparation; the sealed artifact and receipt never change.
    """
    matching = [member for member in inventory if member.component == artifact.release.component_id]
    need(len(matching) == 1 and matching[0].artifact_digest == artifact.prior_manifest
         and matching[0].dependency_digest == artifact.release.dependency_closure_digest,
         "PREPARED_REGISTRY_PRIOR_PROCESS")
    member = matching[0]
    if tuple(process.pid for process in member.processes) == artifact.prior_pids:
        verify_prepared_registry_prior(artifact, inventory)
        return None
    need(member.component == selection["component"] == "ENTRY_OBSERVER"
         and len(member.processes) == len(artifact.prior_pids) == 1
         and artifact.prior_pids[0] > 0 and member.processes[0].pid > 0
         and member.processes[0].n_restarts == 0, "PREPARED_REGISTRY_PRIOR_PROCESS")
    plan = stage._successor_request(prepared)
    need(plan["component"] == "ENTRY_OBSERVER" and plan.get("observer_successor_mode") == "RUNNING"
         and plan["baseline_commit"] == member.source_commit
         and plan["prior_manifest_sha256"] == member.artifact_digest
         and plan["dependency_digest"] == member.dependency_digest,
         "PREPARED_REGISTRY_PRIOR_PROCESS")
    dependency = stage._verify_binding_dependency(state_root, plan["dependency_digest"])
    observer = _verified_adapter(stage, "component_dependency_observer",
                                 stage._load_observer_dependency, reviewed_main,
                                 git_bytes, state_root)
    package = observer._running_successor_inputs(
        prepared, prepare_main=selection["prepare_commit"], reviewed_main=reviewed_main,
        git_bytes=git_bytes, state_root=state_root, backup_root=backup_root, dependency=dependency,
    )
    observer._verify_recovery_artifact(package["root"], package["files"])
    need(digest(package["previous_manifest"]) == artifact.prior_manifest
         and digest(package["files"]["COMPONENT_MANIFEST.json"]) == artifact.release.artifact_digest,
         "PREPARED_REGISTRY_PRIOR_PROCESS")
    current = observer.revalidate_running_predecessor(package, dependency)
    process = member.processes[0]
    need(process.unit == observer._UNIT and current["commit"] == member.source_commit
         and current["pid"] == process.pid and current["ticks"] == process.start_ticks
         and current["restarts"] == str(process.n_restarts), "PREPARED_REGISTRY_PRIOR_PROCESS")
    return {
        "kind": "SAME_RELEASE_REATTESTED", "prepared_pid": artifact.prior_pids[0],
        "observed_pid": process.pid, "start_ticks": process.start_ticks,
        "n_restarts": process.n_restarts,
    }


def attest_contract_neutral_component(
    selected: Any, artifact: PreparedRegistryArtifact, catalogue: Any,
) -> tuple[ComponentRelease, tuple[Any, ...], tuple[Any, ...]]:
    """A component outside every declared contract has no endpoint to attest.

    Do not transfer an old endpoint attestation to changed executable bytes.
    Directed owners need independently reviewed candidate endpoint evidence.
    """
    from bybit_workbench.component_compatibility_registry import ComponentRelease
    from component_registry_writer import contracts_from_rows

    releases = tuple(ComponentRelease(*row[:5]) for row in selected.releases)
    provided, required = contracts_from_rows(selected.contracts)
    catalogue.require_declared_graph(releases, provided, required,
                                     catalogue.declared_lane_scope())
    candidate = artifact.release
    component = candidate.component_id
    need(component in {release.component_id for release in releases}
         and not catalogue.declared_provisions(candidate)
         and not catalogue.declared_requirements(candidate)
         and not any(c.component_id == component for c in (*provided, *required))
         and not any(c.provider_component_id == component for c in required),
         "TRANSITION_CONTRACT_ATTESTATION_REQUIRED")
    return candidate, (), ()


def candidate_contract_subject(
    selected: Any, artifact: PreparedRegistryArtifact, catalogue: Any, request_sha256: str,
) -> tuple[dict[str, Any], tuple[Any, ...], tuple[Any, ...]]:
    """Exact subject of independent candidate tests, not a test verdict."""
    from bybit_workbench.component_compatibility_registry import ComponentRelease
    from component_registry_writer import build_successor_plan, contracts_from_rows

    candidate = artifact.release
    component = candidate.component_id
    provided = catalogue.declared_provisions(candidate)
    required = catalogue.declared_requirements(candidate)
    need(_DIGEST.fullmatch(request_sha256) is not None
         and component in {row[0] for row in selected.releases}, "CANDIDATE_CONTRACT_SCOPE")
    prior_time = next(row[2] for row in selected.members if row[0] == component)
    plan = build_successor_plan(
        prior=selected, generation_id="candidate-proof-" + request_sha256,
        candidate=candidate, provided=provided, required=required, installed_at=prior_time,
    )
    all_provided, all_required = contracts_from_rows(plan.contracts)
    catalogue.require_declared_graph(
        tuple(ComponentRelease(*row[:5]) for row in plan.releases),
        all_provided, all_required, catalogue.declared_lane_scope(),
    )
    subject = {
        "schema": 1, "request_sha256": request_sha256,
        "prior_index_sha256": digest(selected.index),
        "prepared_receipt_sha256": artifact.receipt_digest,
        "candidate_release": asdict(candidate),
        "contracts": [list(row) for row in plan.contracts if row[0] == component],
        "affected_resolutions": [list(row) for row in plan.resolutions
                                 if row[0] == component or row[3] == component],
    }
    return subject, provided, required


def _rehearsal_evidence_file(path: Path, maximum: int) -> bytes:
    """Read only the existing offline candidate runner's bounded artifacts."""
    import stat

    info = path.lstat()
    need(path.resolve() == path and stat.S_ISREG(info.st_mode)
         and info.st_uid == 107 and info.st_nlink == 1 and not info.st_mode & 0o022
         and 0 < info.st_size <= maximum, "CANDIDATE_CONTRACT_REHEARSAL_FILE")
    raw = path.read_bytes()
    after = path.lstat()
    need(len(raw) == info.st_size and (
        info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_size,
        info.st_mtime_ns, info.st_ctime_ns,
    ) == (
        after.st_dev, after.st_ino, after.st_mode, after.st_uid, after.st_size,
        after.st_mtime_ns, after.st_ctime_ns,
    ), "CANDIDATE_CONTRACT_REHEARSAL_DRIFT")
    return raw


def verify_candidate_contract_rehearsal(
    subject: dict[str, Any], reference: dict[str, Any], receipt_raw: bytes, log_raw: bytes,
    *, receipt_path: Path,
) -> None:
    """The ordinary C0-C2 receipt alone is not a directed endpoint proof."""
    need(set(reference) == {"run_id", "receipt_sha256", "log_sha256"}
         and digest(receipt_raw) == reference["receipt_sha256"]
         and digest(log_raw) == reference["log_sha256"], "CANDIDATE_CONTRACT_REHEARSAL_HASH")
    receipt = json.loads(receipt_raw)
    commit = subject["candidate_release"]["source_commit"]
    log_path = receipt_path.with_suffix(".preflight.log")
    need(receipt.get("id") == reference["run_id"]
         and receipt.get("expected_commit") == commit
         and receipt.get("candidate_root") == str(receipt_path.parent.parent / commit)
         and receipt.get("state") == "PASS" and receipt.get("test_cluster_stopped") is True
         and receipt.get("mode") in (
             "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL",
             "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL",
             "OFFLINE_EXACT_EXISTING_ARCHIVE_FRESH_REHEARSAL",
         )
         and isinstance(receipt.get("github_tree_inventory_sha256"), str)
         and _DIGEST.fullmatch(receipt["github_tree_inventory_sha256"]) is not None
         and receipt.get("preflight_log") == str(log_path)
         and receipt.get("preflight_log_sha256") == reference["log_sha256"]
         and all(receipt.get(k) is False for k in (
             "prod_db_changed", "prod_services_changed", "prod_symlink_changed",
             "exchange_mutation",
         )), "CANDIDATE_CONTRACT_REHEARSAL_IDENTITY")
    reviewed = receipt.get("reviewed_main")
    reviewed_tokens = [line for line in log_raw.splitlines()
                       if line.startswith(b"P90_REVIEWED_REHEARSAL_TOOLING=PASS commit=")]
    if receipt.get("mode") in (
            "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL",
            "OFFLINE_EXACT_EXISTING_ARCHIVE_FRESH_REHEARSAL",
    ):
        need(isinstance(reviewed, str) and _SHA.fullmatch(reviewed) is not None
             and reviewed_tokens == [
                 (b"P90_REVIEWED_REHEARSAL_TOOLING=PASS commit=" + reviewed.encode("ascii"))
             ], "CANDIDATE_CONTRACT_REVIEWED_TOOLING")
    # The exact current archive runner executes the canonical 67-migration
    # lifecycle CI list. The obsolete 66 marker is not a current schema proof.
    # Only standalone output tokens count, not embedded JSON evidence strings.
    tokens = frozenset(token for line in log_raw.splitlines()
                       if not line.startswith(b"P90_DIRECTED_CONTRACT_ATTESTATION=")
                       for token in line.split())
    need(all(token in tokens for token in (
        b"C0_CANDIDATE_GRAPH=PASS", b"C1_CAUSAL_SIMULATED=PASS",
        b"C2_PG16_SOURCE_LOCK_ROLE=PASS", b"C2_REAL_AF_UNIX_SYNTHETIC_PRIVATE_IPC=PASS",
        b"C2_FULL_SCHEMA_CI_67=PASS", b"C3_SIGNED_REAL_EXCHANGE=NOT_EXERCISED",
        b"P90_CANDIDATE_PREFLIGHT=PASS_OFFLINE_ARCHIVE_C0_C1_C2_SQL",
    )) and not any(token.startswith((
        b"C0_CANDIDATE_GRAPH=FAIL", b"C1_CAUSAL_SIMULATED=FAIL",
        b"C2_PG16_SOURCE_LOCK_ROLE=FAIL", b"C2_FULL_SCHEMA_CI_67=FAIL",
        b"P90_CANDIDATE_PREFLIGHT=FAIL",
    )) for token in tokens), "CANDIDATE_CONTRACT_REHEARSAL_LEVELS")
    prefix = b"P90_DIRECTED_CONTRACT_ATTESTATION="
    records = [line[len(prefix):] for line in log_raw.splitlines() if line.startswith(prefix)]
    need(len(records) == 1, "CANDIDATE_CONTRACT_ENDPOINT_EVIDENCE_REQUIRED")
    proof = json.loads(records[0])
    need(_canonical(proof) == records[0]
         and set(proof) == {"subject", "cases", "evidence_kind", "runtime_behavior_verified"}
         and proof["subject"] == subject and proof["evidence_kind"] == "ISOLATED_ENDPOINT_TEST"
         and proof["runtime_behavior_verified"] is False
         and isinstance(proof["cases"], list), "CANDIDATE_CONTRACT_ENDPOINT_SUBJECT")
    expected = {digest(_canonical(["contract", row])) for row in subject["contracts"]}
    expected.update(digest(_canonical(["resolution", row]))
                    for row in subject["affected_resolutions"])
    actual = set()
    for case in proof["cases"]:
        need(isinstance(case, dict) and set(case) == {
            "subject_sha256", "test_case", "evidence", "evidence_sha256", "result",
        } and case["subject_sha256"] in expected and case["subject_sha256"] not in actual
             and isinstance(case["test_case"], str) and bool(case["test_case"])
             and isinstance(case["evidence"], dict) and bool(case["evidence"])
             and case["evidence"].get("behavior") == "ACTUAL_ISOLATED_ENDPOINT_PROBE"
             and isinstance(case["evidence"].get("isolated_probe"), dict)
             and isinstance(case["evidence"].get("endpoint"), dict)
             and isinstance(case["evidence"]["endpoint"].get("source_sha256"), str)
             and _DIGEST.fullmatch(case["evidence"]["endpoint"]["source_sha256"]) is not None
             and digest(_canonical(case["evidence"])) == case["evidence_sha256"]
             and case["result"] == "PASS", "CANDIDATE_CONTRACT_ENDPOINT_CASE")
        actual.add(case["subject_sha256"])
    need(actual == expected, "CANDIDATE_CONTRACT_ENDPOINT_COVERAGE")


def attest_reviewed_candidate(
    selected: Any, artifact: PreparedRegistryArtifact, catalogue: Any, *,
    request_sha256: str, reviewed_main: str, git_bytes: Callable[..., bytes],
) -> tuple[ComponentRelease, tuple[Any, ...], tuple[Any, ...]]:
    """Fixed reviewed proof input; no verdict or test path from a request."""
    from component_registry_receipts import parse

    subject, provided, required = candidate_contract_subject(
        selected, artifact, catalogue, request_sha256,
    )
    if not subject["contracts"] and not subject["affected_resolutions"]:
        return attest_contract_neutral_component(selected, artifact, catalogue)
    path = "operations/infrastructure/component_registry_successor_attestation.json"
    raw = git_bytes("show", reviewed_main + ":" + path)
    need(0 < len(raw) <= 1024 * 1024, "CANDIDATE_CONTRACT_REVIEW_BOUNDS")
    review = parse(raw)
    need(set(review) == {"subject", "rehearsal"} and review["subject"] == subject
         and isinstance(review["rehearsal"], dict), "CANDIDATE_CONTRACT_REVIEW_SCOPE")
    reference = review["rehearsal"]
    run_id = reference.get("run_id")
    need(isinstance(run_id, str)
         and re.fullmatch(r"[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}", run_id) is not None,
         "CANDIDATE_CONTRACT_REHEARSAL_RUN")
    parent = Path("/data/cripta/research/testenvs/p90_causal_candidate_865/runs")
    receipt_path = parent / (run_id + ".json")
    receipt = _rehearsal_evidence_file(receipt_path, 65536)
    log = _rehearsal_evidence_file(receipt_path.with_suffix(".preflight.log"), 4*1024*1024)
    verify_candidate_contract_rehearsal(subject, reference, receipt, log, receipt_path=receipt_path)
    return artifact.release, provided, required


def build_transition_evidence(
    *, adapter: Any, scope: Mapping[str, str], request_sha256: str,
    collect: Callable[[], tuple[PhysicalMember, ...]],
    saved_transition: tuple[Any, bytes] | None,
    attest_candidate: Callable[..., Any] | None = None,
) -> tuple[Any, Callable[[], tuple[bytes, dict[str, tuple[int, ...]]]]]:
    """Compose graph and physical evidence under the caller's existing release lock.

    A fresh candidate needs an independent, trusted artifact/endpoint attestor.
    Reentry uses only the durable plan and never recollects semantic evidence.
    Physical collection is lazy on reentry: an interrupted actuator may still
    have a stopped unit and must reconcile its mechanical journal first.
    """
    from component_registry_writer import build_successor_plan

    need(_DIGEST.fullmatch(request_sha256) is not None, "TRANSITION_REQUEST")
    store = adapter._writer.receipts
    if saved_transition is not None:
        candidate, prior = saved_transition
    else:
        selected = adapter._writer.selected_plan()
        prior = selected.index
        inventory = collect()
        index, pids = selected_readback(prior, inventory, store, observation_only=True)
        adapter._loaded(index, pids)
        need(attest_candidate is not None, "TRANSITION_CONTRACT_ATTESTATION_REQUIRED")
        assert attest_candidate is not None
        release, provided, required = attest_candidate(selected=selected, inventory=inventory)
        need((release.component_id, release.source_commit, release.artifact_digest,
              release.dependency_closure_digest) == (
                  scope["component"], scope["source_commit"], scope["manifest_sha256"],
                  scope["dependency_digest"],
              ), "TRANSITION_ATTESTED_SCOPE")
        candidate = build_successor_plan(
            prior=selected, generation_id="successor-" + request_sha256, candidate=release,
            provided=provided, required=required, installed_at=datetime.now(UTC),
        )

    def readback() -> tuple[bytes, dict[str, tuple[int, ...]]]:
        return transition_readback(prior, candidate.index, collect(), store)

    return candidate, readback


def activate_initial_registry(
    *, adapter: Any, generation_id: str,
    collect: Callable[[], tuple[PhysicalMember, ...]],
    attest: Callable[[tuple[PhysicalMember, ...]], InitialContractEvidence],
    source_check: Callable[[], None],
    expected_components: frozenset[str], expected_processes: int,
) -> str:
    """Initial registration under the permanent controller's release lock.

    No actuator or restart. Full endpoint attestation and strict independent
    shadow coverage are prerequisites, not inferred from physical identity.
    The host must independently admit actor, source, schema and reader rail.
    """
    from component_registry_receipts import parse

    store = adapter._writer.receipts
    database = adapter._writer.database

    def inventory() -> tuple[PhysicalMember, ...]:
        source_check()
        result = collect()
        inventory_digest(result)
        _require_admissible_inventory(result, allow_transitional=True)
        need({m.component for m in result} == expected_components
             and sum(len(m.processes) for m in result) == expected_processes,
             "INITIAL_SCOPE")
        source_check()
        return result

    def reconcile() -> str:
        pending = store.pending()
        need(pending is not None, "INITIAL_PENDING_MISSING")
        marker = parse(pending)
        need(marker.get("previous_generation") is None
             and marker.get("candidate_generation") == generation_id, "INITIAL_FENCE_SCOPE")
        index = store._pending_index(marker, "candidate")
        current = inventory()
        exact, pids = initial_readback(index, current, store)
        source_check()
        result = str(adapter.reconcile_initial(verified_physical_index=exact, loaded_pids=pids))
        return result + ("_TRANSITIONAL" if _inventory_admission(current) else "")

    # A fenced operation may only reconcile, never activate again.
    if store.pending() is not None:
        return reconcile()

    observed = database.observe(generation_id)
    if observed.active is not None:
        need(store.active() == observed.active
             and parse(observed.active)["generation_id"] == generation_id
             and observed.candidate == ("ACTIVE", None, None)
             and observed.activation_evidence == ({
                 "index_digest": digest(observed.active), "previous": None, "rollback_of": None,
             },), "INITIAL_ALREADY_SELECTED")
        current = inventory()
        exact, pids = initial_readback(observed.active, current, store)
        adapter._loaded(exact, pids)
        source_check()
        return "ALREADY_ACTIVATED" + ("_TRANSITIONAL" if _inventory_admission(current) else "")
    need(store.active() is None and observed.candidate in (
        None, ("PREPARED", None, None),
    ) and not observed.activation_evidence, "INITIAL_PREPARED_SCOPE")

    before = inventory()
    evidence = attest(before)
    need(evidence.inventory_sha256 == inventory_digest(before), "INITIAL_ATTESTATION_DRIFT")
    plan = build_initial_plan(
        generation_id=generation_id, inventory=before, provided=evidence.provided,
        required=evidence.required, reviewed_lanes=evidence.reviewed_lanes,
        legacy=evidence.legacy, r06_equality=evidence.r06_equality,
        market_shadow=evidence.market_shadow, health_shadow=evidence.health_shadow,
        account_shadow=evidence.account_shadow, baseline_shadow=evidence.baseline_shadow,
        private_proof_shadow=evidence.private_proof_shadow,
        remaining_endpoint_shadow=evidence.remaining_endpoint_shadow,
        allow_transitional=True,
    )
    need(inventory_digest(inventory()) == evidence.inventory_sha256, "INITIAL_COHORT_DRIFT")
    source_check()
    observed_plan = _initial_graph_plan(
        generation_id=generation_id, inventory=before,
        provided=evidence.provided, required=evidence.required,
    )
    store.record_initial_shadow(
        plan.index, inventory_sha256=evidence.inventory_sha256,
        observation_index=observed_plan.index,
        physical_inventory=inventory_snapshot(before),
        legacy=tuple((c, lane, evidence.legacy[(c, lane)])
                     for c, lane in sorted(evidence.reviewed_lanes)),
        r06_equality=evidence.r06_equality, market_shadow=evidence.market_shadow,
        health_shadow=evidence.health_shadow, account_shadow=evidence.account_shadow,
        baseline_shadow=evidence.baseline_shadow,
        private_proof_shadow=evidence.private_proof_shadow,
        remaining_endpoint_shadow=evidence.remaining_endpoint_shadow,
    )
    source_check()
    if observed.candidate is None:
        adapter.prepare(plan)
    else:
        # Exact PREPARED readback after a lost prepare response; no replay.
        store.verify_index(plan.index)
        database.verify_candidate(plan, None)
    need(inventory_digest(inventory()) == evidence.inventory_sha256, "INITIAL_COHORT_DRIFT")
    adapter.begin_activation(plan)
    current = inventory()
    need(inventory_digest(current) == evidence.inventory_sha256, "INITIAL_COHORT_DRIFT")
    exact, pids = initial_readback(plan.index, current, store)
    source_check()
    # Unknown response leaves the fence for explicit reconciliation above.
    result = str(adapter.activate(plan, verified_physical_index=exact, loaded_pids=pids))
    return result + ("_TRANSITIONAL" if _inventory_admission(before) else "")


# One-time transitional Exit prerequisite, only for the existing sealed
# successor actuator. No registry generation is synthesized or activated.
_EXIT_PREINITIAL_LANES = {
    "market-publication": ("market", "p90.market.publication"),
    "market-quote": ("market", "p90.market.execution-quote"),
    "postfill-source": ("remaining_live", "p90.market.postfill-window"),
    "native-mfe-closed5m": ("remaining_live", "p90.market.native-mfe-closed5m"),
}
_EXIT_CATALOGUE = "src/bybit_workbench/p90_component_contracts.py"
_EXIT_OWNER_SOURCES = frozenset({
    "operations/connectivity/p90_r06_exit_owner.py",
    "operations/connectivity/p90_real_independent_exit.py",
    "operations/connectivity/p90_real_persistent_trail.py",
    "operations/connectivity/universal_exit_consumer.py",
})
# Only the two readers covered by the mandatory candidate/installed replay.
_EXIT_MARKET_REPLAY_READERS = frozenset({
    "src/bybit_workbench/universal_exit/p90l90_real_private_ipc.py",
    "src/bybit_workbench/market_data/entry_publication_reader.py",
})
_EXIT_MARKET_READERS = (
    "src/bybit_workbench/market_data/exit_publication_reader.py",
    "src/bybit_workbench/market_data/r10_execution_publication.py",
    "src/bybit_workbench/market_data/shared_closed_candles.py",
    "src/bybit_workbench/domain/models.py",
    "src/bybit_workbench/market_identity.py",
)


def _observed_release(row: Mapping[str, Any]) -> dict[str, str]:
    component, commit, artifact, dependency = (row[key] for key in (
        "component", "source_commit", "artifact_digest", "dependency_digest",
    ))
    return {
        "component_id": component, "source_commit": commit,
        "release_id": "artifact-" + digest(_canonical([component, commit, artifact, dependency])),
        "artifact_digest": artifact, "dependency_closure_digest": dependency,
    }


def _exit_preinitial_observation(
    raw: bytes, plan: dict[str, Any], reviewed_main: str, git_bytes: Callable[..., bytes],
) -> dict[str, Any]:
    """Validate the exact protected prior observation, not its health verdict.

    Original reader evidence stays pinned. Two readers may differ only via
    the mandatory exact candidate/installed replay. Other readers and the
    catalogue stay unchanged; CI and actual runtime acceptance remain required. The observation itself never
    supplies an ACTIVE registry generation or a financial authorization.
    """
    need(0 < len(raw) <= 4 * 1024 * 1024
         and digest(raw) == plan["preinitial_market_observation_sha256"],
         "EXIT_PREINITIAL_RECEIPT_HASH")
    body = json.loads(raw)
    need(isinstance(body, dict) and body.get("schema_version") == 1
         and body.get("state") == "PREINITIAL_EVIDENCE_OBSERVED"
         and body.get("activation_authority") is False and body.get("registry_written") is False
         and body.get("runtime_behavior_verified") is False
         and body.get("full_shadow_verified") is False, "EXIT_PREINITIAL_RECEIPT_SCOPE")
    main, inventory = body.get("reviewed_main"), body.get("physical_inventory")
    need(isinstance(main, str) and _SHA.fullmatch(main) is not None
         and isinstance(inventory, list) and len(inventory) == 23
         and digest(_canonical(inventory)) == body.get("inventory_sha256"),
         "EXIT_PREINITIAL_INVENTORY")
    git_bytes("merge-base", "--is-ancestor", main, reviewed_main)
    git_bytes("merge-base", "--is-ancestor", plan["source_commit"], reviewed_main)
    need(git_bytes("show", main + ":" + _EXIT_CATALOGUE)
         == git_bytes("show", plan["source_commit"] + ":" + _EXIT_CATALOGUE),
         "EXIT_PREINITIAL_CATALOGUE_DRIFT")
    members = {row["component"]: row for row in inventory}
    need(len(members) == len(inventory) and {"EXIT", "MARKET_SOURCE"} <= members.keys(),
         "EXIT_PREINITIAL_MEMBERS")
    market, exit_owner = members["MARKET_SOURCE"], members["EXIT"]
    need(market["source_commit"] == plan["preinitial_market_source_commit"]
         and market["artifact_digest"] == plan["preinitial_market_artifact_digest"]
         and market["dependency_digest"] == plan["preinitial_market_dependency_digest"]
         and exit_owner["source_commit"] == plan["baseline_commit"]
         and exit_owner["dependency_digest"] == plan["dependency_digest"],
         "EXIT_PREINITIAL_RELEASE_DRIFT")
    provider, consumer = _observed_release(market), _observed_release(exit_owner)
    groups = body["groups"]
    for lane, (group, contract) in _EXIT_PREINITIAL_LANES.items():
        data = groups[group]
        need(data["state"] == "OBSERVED" and data["evidence_scope"] == "CURRENT_INSTALLED",
             "EXIT_PREINITIAL_GROUP:" + group)
        matches = [row for row in data["evidence"]
                   if row.get("consumer") == "EXIT" and row.get("lane") == lane]
        need(len(matches) == 1, "EXIT_PREINITIAL_LANE:" + lane)
        row = matches[0]
        need(row.get("contract_id") == contract and row.get("provider_release") == provider
             and row.get("consumer_release") == consumer
             and row.get("activation_authority") is False and row.get("trading_effect") == "NONE",
             "EXIT_PREINITIAL_LANE_IDENTITY:" + lane)
        if group == "market":
            need(row.get("evidence_kind") == "R08_R10_EXACT_INPUT_SHADOW"
                 and any(item.get("data_available") is True
                         for item in row["results"]), "EXIT_PREINITIAL_MARKET_POSITIVE")
        else:
            need(row.get("evidence_kind") == "REMAINING_ENDPOINT_CONTRACT_SHADOW"
                 and row.get("endpoint_attestation") == "VERIFIED_CONTRACT_ONLY"
                 and row.get("synthetic_replay") == "PASS_SYNTHETIC"
                 and row.get("inventory_sha256") == body["inventory_sha256"],
                 "EXIT_PREINITIAL_REMAINING_LANE")
            for path, checksum in row["consumer_sources"].items():
                need(digest(git_bytes("show", plan["baseline_commit"] + ":" + path)) == checksum,
                     "EXIT_PREINITIAL_PRIOR_READER_DRIFT:" + lane)
                if path not in _EXIT_OWNER_SOURCES | _EXIT_MARKET_REPLAY_READERS:
                    need(digest(git_bytes("show", plan["source_commit"] + ":" + path)) == checksum,
                         "EXIT_PREINITIAL_READER_DRIFT:" + lane)
    for path in _EXIT_MARKET_READERS:
        need(git_bytes("show", plan["baseline_commit"] + ":" + path)
             == git_bytes("show", plan["source_commit"] + ":" + path),
             "EXIT_PREINITIAL_MARKET_READER_DRIFT")
    return market


def verify_exit_preinitial_market(
    stage: Any, plan: dict[str, Any], *, reviewed_main: str, git_bytes: Callable[..., bytes],
    state_root: Path, backup_root: Path, source_check: Callable[[], None],
    candidate_root: Path, candidate_dependency: Path,
) -> None:
    """Reprove only the observed upstream MarketSource in the existing lock.

    The enclosing prepare/activate actuator owns the lock and source fence.
    No runtime is started, no registry writer invoked, no DB mutation.
    """
    from component_release_host import _protected, _unit

    source_check()
    with _pinned_exit_history(state_root, backup_root):
        key = plan["preinitial_market_observation_sha256"]
        need(_DIGEST.fullmatch(key) is not None, "EXIT_PREINITIAL_KEY")
        path = state_root / ("registry-preinitial-" + key + ".json")
        info = _protected(path)
        need(info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
             "EXIT_PREINITIAL_RECEIPT_MODE")
        observed = _exit_preinitial_observation(
            _protected_read(path, 4 * 1024 * 1024), plan, reviewed_main, git_bytes,
        )
        name, units = stage.registered_component_scope()["MARKET_SOURCE"]
        need(len(units) == 1, "EXIT_PREINITIAL_MARKET_SCOPE")
        before = {unit: _unit(unit) for unit in units}
        expected = (observed["source_commit"], observed["dependency_digest"])
        dependency = stage._verify_binding_dependency(state_root, expected[1])
        selected = _special_successor_history(
            stage, state_root, {"MARKET_SOURCE": expected}, before, reviewed_main, git_bytes,
        ).get("MARKET_SOURCE")
        if selected is not None:
            member = _special_successor_artifact(
                stage, selected, dependency, state_root, backup_root, reviewed_main, git_bytes,
            )
        else:
            binding = _history(
                stage, state_root, {"MARKET_SOURCE": expected}, reviewed_main, git_bytes,
            )["MARKET_SOURCE"]
            root = stage._COMPONENTS / name / "releases" / expected[0]
            backup = backup_root / ("dependency-bind-" + binding.request_digest)
            need(digest(_protected_read(backup / "manifest.json")) == binding.admission_manifest_digest,
                 "EXIT_PREINITIAL_MARKET_BACKUP")
            artifact, processes = _special_artifact(
                stage, root, dependency, binding, units, backup, state_root, reviewed_main, git_bytes,
            )
            member = PhysicalMember("MARKET_SOURCE", expected[0], artifact, expected[1],
                                    binding.accepted_at, binding.request_digest, processes)
        # Reuse only the very invocation observed by the preceding controller.
        # A provider change requires a new upstream observation, not an allowlist.
        current = {**asdict(member), "accepted_at": member.accepted_at.isoformat()}
        need(_canonical(current) == _canonical(observed)
             and {unit: _unit(unit) for unit in units} == before,
             "EXIT_PREINITIAL_MARKET_PHYSICAL_DRIFT")
        need(candidate_root == stage._COMPONENTS / "exit" / "releases" / plan["source_commit"]
             and candidate_dependency == stage._verify_binding_dependency(
                 state_root, plan["dependency_digest"]),
             "EXIT_PREINITIAL_CANDIDATE_SCOPE")
    replay = stage._load_exit_market_replay_sources(reviewed_main, git_bytes, state_root)
    outcomes = replay.replay_exit_market_candidate(
        candidate_root=candidate_root,
        market_root=stage._COMPONENTS / name / "releases" / expected[0],
        dependency=candidate_dependency, reviewed_main=reviewed_main,
        git_bytes=git_bytes, source_check=source_check,
    )
    need(outcomes == {"postfill-source": "PASS_SYNTHETIC", "native-mfe-closed5m": "PASS_SYNTHETIC"}
         and {unit: _unit(unit) for unit in units} == before,
         "EXIT_PREINITIAL_CANDIDATE_REPLAY")
    source_check()

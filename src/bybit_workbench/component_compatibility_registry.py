"""Pure directed compatibility resolution (ARCH 50.1.1 / DEV 50.6.1).

The caller supplies independently verified immutable release identity and
sealed selection readback. This module does not verify a file seal, establish
freshness of a physical observation, authorize deployment, change a registry
row, or authorize a financial action. It never reads downstream consumers.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_STABLE_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")


class RegistryIdentityError(ValueError):
    """Invalid immutable metadata or the consumer's own selected identity."""


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise RegistryIdentityError("COMPONENT_REGISTRY_" + reason)


def _identifier(value: str) -> bool:
    return isinstance(value, str) and bool(value) and not any(
        c.isspace() or ord(c) < 32 for c in value
    )


@dataclass(frozen=True, order=True, slots=True)
class ContractVersion:
    """Stable semantic version; unsupported prerelease/build forms fail closed."""

    major: int
    minor: int
    patch: int

    def __post_init__(self) -> None:
        _need(all(type(n) is int and n >= 0 for n in
                  (self.major, self.minor, self.patch)), "CONTRACT_VERSION")

    @classmethod
    def parse(cls, value: str) -> ContractVersion:
        match = _STABLE_VERSION.fullmatch(value)
        if match is None:
            raise RegistryIdentityError("COMPONENT_REGISTRY_CONTRACT_VERSION")
        return cls(*(int(part) for part in match.groups()))

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


@dataclass(frozen=True, slots=True)
class ContractRange:
    """Explicit inclusive lower/exclusive upper stable semantic versions."""

    minimum: ContractVersion
    maximum_exclusive: ContractVersion

    def __post_init__(self) -> None:
        _need(self.minimum < self.maximum_exclusive, "CONTRACT_RANGE")

    def accepts(self, version: ContractVersion) -> bool:
        return self.minimum <= version < self.maximum_exclusive


@dataclass(frozen=True, slots=True)
class ComponentRelease:
    component_id: str
    release_id: str
    source_commit: str
    artifact_digest: str
    dependency_closure_digest: str

    def __post_init__(self) -> None:
        _need(_identifier(self.component_id) and _identifier(self.release_id)
              and _SHA.fullmatch(self.source_commit) is not None
              and _DIGEST.fullmatch(self.artifact_digest) is not None
              and _DIGEST.fullmatch(self.dependency_closure_digest) is not None,
              "RELEASE_IDENTITY")


@dataclass(frozen=True, slots=True)
class ProvidedContract:
    component_id: str
    release_id: str
    contract_id: str
    version: ContractVersion
    schema_behavior_digest: str

    def __post_init__(self) -> None:
        _need(all(_identifier(s) for s in (self.component_id, self.release_id,
                                          self.contract_id))
              and _DIGEST.fullmatch(self.schema_behavior_digest) is not None,
              "PROVIDED_CONTRACT")


@dataclass(frozen=True, slots=True)
class RequiredContract:
    component_id: str
    release_id: str
    requirement_id: str
    provider_component_id: str
    contract_id: str
    versions: ContractRange
    schema_behavior_digest: str
    optional: bool = False

    def __post_init__(self) -> None:
        _need(all(_identifier(s) for s in (self.component_id, self.release_id,
                                          self.requirement_id, self.provider_component_id,
                                          self.contract_id))
              and _DIGEST.fullmatch(self.schema_behavior_digest) is not None
              and type(self.optional) is bool, "REQUIRED_CONTRACT")


@dataclass(frozen=True, slots=True)
class ActiveSelection:
    """Registry readback plus independent, already verified local receipt.

    None means no verified receipt. The writer/receipt adapter must verify the
    seal, selected generation and physical artifact before constructing the
    verified fields; untrusted JSON is not verification.
    """

    generation_id: str
    release: ComponentRelease
    verified_generation_id: str | None
    verified_release: ComponentRelease | None


class ResolutionState(StrEnum):
    COMPATIBLE = "COMPATIBLE"
    DEGRADED = "DEGRADED"
    BLOCKED_INPUT_CONTRACT = "BLOCKED_INPUT_CONTRACT"


@dataclass(frozen=True, slots=True)
class CompatibilityResolution:
    generation_id: str
    requirement: RequiredContract
    state: ResolutionState
    reason: str
    provider: ComponentRelease | None = None
    provider_contract: ProvidedContract | None = None


def _selection_failure(selection: ActiveSelection, generation_id: str) -> str | None:
    if selection.generation_id != generation_id:
        return "PROVIDER_GENERATION_STALE"
    if selection.verified_release is None or selection.verified_generation_id is None:
        return "PROVIDER_RECEIPT_UNVERIFIED"
    if selection.verified_generation_id != generation_id:
        return "PROVIDER_RECEIPT_STALE"
    if selection.release != selection.verified_release:
        return "PROVIDER_ARTIFACT_IDENTITY_MISMATCH"
    return None


def _resolve_one(
    generation_id: str,
    requirement: RequiredContract,
    selected: tuple[ActiveSelection, ...],
    provided: tuple[ProvidedContract, ...],
) -> CompatibilityResolution:
    def denied(
        reason: str, provider: ComponentRelease | None = None,
    ) -> CompatibilityResolution:
        return CompatibilityResolution(
            generation_id, requirement,
            ResolutionState.DEGRADED if requirement.optional else
            ResolutionState.BLOCKED_INPUT_CONTRACT,
            reason, provider,
        )

    providers = tuple(s for s in selected
                      if s.release.component_id == requirement.provider_component_id)
    if not providers:
        return denied("PROVIDER_MISSING")
    if len(providers) != 1:
        return denied("PROVIDER_AMBIGUOUS")
    selection = providers[0]
    release = selection.release
    failure = _selection_failure(selection, generation_id)
    if failure is not None:
        return denied(failure, release)
    contracts = tuple(c for c in provided if
                      c.component_id == release.component_id
                      and c.release_id == release.release_id
                      and c.contract_id == requirement.contract_id)
    if not contracts:
        return denied("PROVIDER_CONTRACT_MISSING", release)
    version_matches = tuple(c for c in contracts if requirement.versions.accepts(c.version))
    if not version_matches:
        return denied("CONTRACT_VERSION_INCOMPATIBLE", release)
    digest_matches = tuple(c for c in version_matches
                           if c.schema_behavior_digest == requirement.schema_behavior_digest)
    if not digest_matches:
        return denied("CONTRACT_DIGEST_MISMATCH", release)
    if len(digest_matches) != 1:
        return denied("PROVIDER_CONTRACT_AMBIGUOUS", release)
    return CompatibilityResolution(
        generation_id, requirement, ResolutionState.COMPATIBLE, "CONTRACT_MATCH",
        release, digest_matches[0],
    )


def resolve_required_inputs(
    *,
    generation_id: str,
    consumer: ComponentRelease,
    requirements: Iterable[RequiredContract],
    selected: Iterable[ActiveSelection],
    provided: Iterable[ProvidedContract],
) -> tuple[CompatibilityResolution, ...]:
    """Resolve only one exact consumer's declared outbound requirements.

    A self-identity violation is distinct from an incompatible input. An
    unrelated row, even an unverified downstream selection, has no influence.
    A compatible result is not proof of fresh data, signed account inventory,
    permission, or trading readiness.
    """
    _need(_identifier(generation_id), "GENERATION_ID")
    selections = tuple(selected)
    own = tuple(s for s in selections if s.release.component_id == consumer.component_id)
    _need(len(own) == 1 and own[0].release == consumer
          and _selection_failure(own[0], generation_id) is None, "CONSUMER_IDENTITY")
    inputs = tuple(r for r in requirements if
                   r.component_id == consumer.component_id
                   and r.release_id == consumer.release_id)
    _need(len({r.requirement_id for r in inputs}) == len(inputs), "REQUIREMENT_AMBIGUOUS")
    contracts = tuple(provided)
    return tuple(_resolve_one(generation_id, r, selections, contracts)
                 for r in sorted(inputs, key=lambda r: r.requirement_id))

def resolve_receipt_input(
    *, receipt: Mapping[str, Any], consumer: ComponentRelease,
    requirement: RequiredContract,
) -> CompatibilityResolution:
    """Read one declared lane from an independently verified local receipt.

    The caller must first verify the selected receipt, loaded identity and
    database selection (or report explicit degraded offline control-plane
    status). This function never reads the graph, trusts a downstream version,
    or establishes financial authorization, input freshness or actual source
    provenance. A caller cannot use a missing declaration as compatibility.
    """
    generation = receipt.get("generation_id")
    if not isinstance(generation, str):
        raise RegistryIdentityError("COMPONENT_REGISTRY_CONSUMER_IDENTITY")
    _need(_identifier(generation) and receipt.get("schema") == 1
          and receipt.get("release") == asdict(consumer)
          and requirement.component_id == consumer.component_id
          and requirement.release_id == consumer.release_id, "CONSUMER_IDENTITY")

    def denied(reason: str) -> CompatibilityResolution:
        return CompatibilityResolution(
            generation, requirement, ResolutionState.DEGRADED if requirement.optional else
            ResolutionState.BLOCKED_INPUT_CONTRACT, reason,
        )

    admission = receipt.get("admission")
    if admission is not None:
        _need(isinstance(admission, dict)
              and admission.get("status") == "TRANSITIONAL_ACCEPTED"
              and admission.get("lineage") == "TRANSITIONAL_UNVERIFIED"
              and isinstance(admission.get("allowed_lanes"), list)
              and all(isinstance(item, str) for item in admission["allowed_lanes"]),
              "ADMISSION_METADATA")
        if requirement.requirement_id not in admission["allowed_lanes"]:
            return denied("CONSUMER_TRANSITIONAL_ADMISSION")

    resolutions = receipt.get("resolutions")
    if not isinstance(resolutions, list):
        return denied("RECEIPT_RESOLUTIONS_INVALID")
    # Select by the local requirement identity, not by provider version alone.
    # Rows for other lanes never participate in this resolution.
    matches = [
        row for row in resolutions
        if isinstance(row, dict) and isinstance(row.get("requirement"), dict)
        and row["requirement"].get("requirement_id") == requirement.requirement_id
    ]
    if len(matches) != 1:
        return denied("RECEIPT_REQUIREMENT_MISSING" if not matches else
                      "RECEIPT_REQUIREMENT_AMBIGUOUS")
    row = matches[0]
    if row["requirement"] != asdict(requirement):
        return denied("RECEIPT_REQUIREMENT_DRIFT")
    provider_admission = row.get("provider_admission")
    if provider_admission is not None:
        _need(isinstance(provider_admission, dict)
              and provider_admission.get("status") == "TRANSITIONAL_ACCEPTED"
              and provider_admission.get("lineage") == "TRANSITIONAL_UNVERIFIED"
              and isinstance(provider_admission.get("allowed_lanes"), list)
              and all(isinstance(item, str) for item in provider_admission["allowed_lanes"]),
              "ADMISSION_METADATA")
        if requirement.requirement_id not in provider_admission["allowed_lanes"]:
            return denied("PROVIDER_TRANSITIONAL_ADMISSION")
    if row.get("state") != ResolutionState.COMPATIBLE:
        expected = (ResolutionState.DEGRADED if requirement.optional else
                    ResolutionState.BLOCKED_INPUT_CONTRACT)
        reason = row.get("reason")
        if row.get("state") == expected and reason in (
            "PROVIDER_MISSING", "PROVIDER_AMBIGUOUS", "PROVIDER_GENERATION_STALE",
            "PROVIDER_RECEIPT_UNVERIFIED", "PROVIDER_RECEIPT_STALE",
            "PROVIDER_ARTIFACT_IDENTITY_MISMATCH", "PROVIDER_CONTRACT_MISSING",
            "CONTRACT_VERSION_INCOMPATIBLE", "CONTRACT_DIGEST_MISMATCH",
            "PROVIDER_CONTRACT_AMBIGUOUS", "CONSUMER_TRANSITIONAL_ADMISSION",
            "PROVIDER_TRANSITIONAL_ADMISSION",
        ) and row.get("provider_contract") is None:
            return denied(reason)
        return denied("RECEIPT_RESOLUTION_INVALID")
    try:
        provider = ComponentRelease(**row["provider"])
        proof = dict(row["provider_contract"])
        version = ContractVersion(**proof.pop("version"))
        contract = ProvidedContract(version=version, **proof)
    except (KeyError, TypeError, ValueError):
        return denied("RECEIPT_PROVIDER_PROOF_INVALID")
    if (row.get("reason") != "CONTRACT_MATCH"
            or provider.component_id != requirement.provider_component_id
            or contract.component_id != provider.component_id
            or contract.release_id != provider.release_id
            or contract.contract_id != requirement.contract_id
            or not requirement.versions.accepts(contract.version)
            or contract.schema_behavior_digest != requirement.schema_behavior_digest):
        return denied("RECEIPT_PROVIDER_PROOF_INVALID")
    return CompatibilityResolution(
        generation, requirement, ResolutionState.COMPATIBLE, "CONTRACT_MATCH",
        provider, contract,
    )

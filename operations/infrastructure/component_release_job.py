"""Bounded release job planning; no privileged entrypoint or side effects.

Only the authenticated management transport may supply the invocation digest.
The controller must independently verify every catalogue publication and
physical baseline before using a plan. This module grants no release, SQL,
service or financial authority by parsing a request.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_COMPONENT = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")
_MAX_REQUEST = 4096
_MAX_ARTIFACTS = 23
_PURPOSES = frozenset({"PREPARE_COMPONENTS", "DEPLOY_COMPONENTS", "PREINITIAL_PARITY"})
_PREINITIAL_OWNERS = ("ENTRY_OBSERVER", "GATEWAY")


class JobDenied(ValueError):
    """A request or derived plan failed a closed contract."""


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise JobDenied(reason)


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _hex(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        require(key not in value, "RELEASE_JOB_DUPLICATE_FIELD")
        value[key] = item
    return value


def _read(raw: bytes) -> dict[str, Any]:
    require(isinstance(raw, bytes) and 0 < len(raw) <= _MAX_REQUEST,
            "RELEASE_JOB_BOUNDS")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, JobDenied):
            raise
        raise JobDenied("RELEASE_JOB_JSON") from exc
    require(isinstance(value, dict), "RELEASE_JOB_OBJECT")
    return value


@dataclass(frozen=True, slots=True)
class ReleaseIntent:
    request_sha256: str
    purpose: str
    artifacts: tuple[str, ...]


def parse_intent(raw: bytes, *, authenticated_sha256: str) -> ReleaseIntent:
    """Bind exact received bytes to independently authenticated invocation."""
    row = _read(raw)
    require(_hex(authenticated_sha256, _DIGEST)
            and digest(raw) == authenticated_sha256, "RELEASE_JOB_INVOCATION_DIGEST")
    require(set(row) == {"schema_version", "purpose", "artifacts"}
            and type(row["schema_version"]) is int and row["schema_version"] == 1
            and isinstance(row["purpose"], str) and row["purpose"] in _PURPOSES,
            "RELEASE_JOB_FIELDS")
    refs = row["artifacts"]
    require(isinstance(refs, list) and 0 < len(refs) <= _MAX_ARTIFACTS
            and all(_hex(ref, _DIGEST) for ref in refs)
            and len(set(refs)) == len(refs), "RELEASE_JOB_ARTIFACTS")
    return ReleaseIntent(authenticated_sha256, row["purpose"], tuple(refs))


@dataclass(frozen=True, slots=True)
class PublishedArtifact:
    """Projection of independently verified Git publication + preparation plan.

    Constructed by the trusted catalogue reader, never deserialized from an
    operational intent. The existing component adapter must re-attest actual
    source/dependency/manifest/ABI/prior-owner and candidate-test evidence.
    """

    publication: str
    prepare_request_sha256: str
    component: str
    source_commit: str
    baseline_commit: str
    dependency_digest: str
    prior_manifest_sha256: str

    def __post_init__(self) -> None:
        require(all(_hex(value, _SHA) for value in (
            self.publication, self.source_commit, self.baseline_commit,
        )) and self.source_commit != self.baseline_commit
            and all(_hex(value, _DIGEST) for value in (
                self.prepare_request_sha256, self.dependency_digest,
                self.prior_manifest_sha256,
            ))
            and _hex(self.component, _COMPONENT), "RELEASE_ARTIFACT_IDENTITY")

    def identity(self) -> dict[str, str]:
        return {
            "publication": self.publication,
            "prepare_request_sha256": self.prepare_request_sha256,
            "component": self.component,
            "source_commit": self.source_commit,
            "baseline_commit": self.baseline_commit,
            "dependency_digest": self.dependency_digest,
            "prior_manifest_sha256": self.prior_manifest_sha256,
        }

    @property
    def reference(self) -> str:
        return digest(canonical(self.identity()))


@dataclass(frozen=True, slots=True)
class JobStep:
    operation: str
    component: str | None
    artifact: str | None
    predecessors: tuple[int, ...]

    def identity(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "component": self.component,
            "artifact": self.artifact,
            "predecessors": list(self.predecessors),
        }


@dataclass(frozen=True, slots=True)
class JobPlan:
    intent: ReleaseIntent
    artifacts: tuple[PublishedArtifact, ...]
    steps: tuple[JobStep, ...]

    def identity(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "request_sha256": self.intent.request_sha256,
            "purpose": self.intent.purpose,
            "artifacts": [item.identity() for item in self.artifacts],
            "steps": [step.identity() for step in self.steps],
        }

    @property
    def plan_sha256(self) -> str:
        return digest(canonical(self.identity()))


def compile_plan(intent: ReleaseIntent, *, catalogue: Mapping[str, PublishedArtifact],
                 registered_components: frozenset[str]) -> JobPlan:
    """Derive the finite step sequence; callers cannot submit executable steps.

    PREINITIAL_PARITY is the existing reviewed two-consumer bootstrap policy,
    not a general bypass for unregistered components. Ordinary DEPLOY uses
    the normal adapter/registry compatibility and rollback gates. An adapter
    remains responsible for all mechanical backup, stop, cutover and acceptance.
    """
    require(intent.purpose in _PURPOSES
            and _hex(intent.request_sha256, _DIGEST)
            and 0 < len(intent.artifacts) <= _MAX_ARTIFACTS
            and len(set(intent.artifacts)) == len(intent.artifacts),
            "RELEASE_JOB_INTENT")
    selected: list[PublishedArtifact] = []
    for ref in intent.artifacts:
        item = catalogue.get(ref)
        require(isinstance(item, PublishedArtifact), "RELEASE_ARTIFACT_NOT_PUBLISHED")
        assert item is not None
        require(ref == item.reference and item.component in registered_components,
                "RELEASE_ARTIFACT_SCOPE")
        selected.append(item)
    owners = tuple(item.component for item in selected)
    require(len(set(owners)) == len(owners), "RELEASE_JOB_DUPLICATE_OWNER")
    if intent.purpose == "PREINITIAL_PARITY":
        require(owners == _PREINITIAL_OWNERS, "RELEASE_JOB_PREINITIAL_SCOPE")
    steps = [
        JobStep("PREPARE", item.component, item.reference, ())
        for item in selected
    ]
    if intent.purpose == "PREPARE_COMPONENTS":
        return JobPlan(intent, tuple(selected), tuple(steps))
    last: int | None = None
    for i, item in enumerate(selected):
        prior = (i,) if last is None else (i, last)
        if intent.purpose == "PREINITIAL_PARITY":
            # Fresh actual inventory/proof after each previous cutover.
            steps.append(JobStep("OBSERVE_PREINITIAL", item.component, item.reference, prior))
            prior = (i, len(steps) - 1)
        steps.append(JobStep("ACTIVATE", item.component, item.reference, prior))
        last = len(steps) - 1
    if intent.purpose == "PREINITIAL_PARITY":
        assert last is not None
        steps.append(JobStep("OBSERVE_FULL_SHADOW", None, None, (last,)))
    return JobPlan(intent, tuple(selected), tuple(steps))


def classify_adapter_result(step: JobStep, result: str, *,
                            protected_receipt_verified: bool) -> str:
    """Translate independently verified adapter outcomes, not shell RC alone.

    This function does not verify a physical receipt; the trusted adapter
    boundary must provide that separate fact. Unknown results never advance.
    """
    require(protected_receipt_verified is True, "RELEASE_JOB_RECEIPT_NOT_VERIFIED")
    if step.operation == "PREPARE":
        require(result == "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                "RELEASE_JOB_PREPARE_RESULT")
        return "PREPARED"
    if step.operation == "ACTIVATE":
        if result == "COMPONENT_GENERATION_ROLLED_BACK":
            return "ROLLED_BACK"
        require(result in ("COMPONENT_RUNTIME_ACCEPTED", "COMPONENT_ALREADY_ACCEPTED"),
                "RELEASE_JOB_ACTIVATION_RESULT")
        return "ACCEPTED"
    if step.operation == "OBSERVE_PREINITIAL":
        require(result == "PREINITIAL_EVIDENCE_OBSERVED", "RELEASE_JOB_OBSERVATION_RESULT")
        return "OBSERVED"
    if step.operation == "OBSERVE_FULL_SHADOW":
        require(result == "SHADOW_PARITY_VERIFIED_28_OF_28", "RELEASE_JOB_SHADOW_RESULT")
        return "OBSERVED"
    raise JobDenied("RELEASE_JOB_OPERATION")

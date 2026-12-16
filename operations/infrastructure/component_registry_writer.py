"""Directed registry transaction library for the permanent Release Controller.

No standalone entrypoint, arbitrary SQL, connection credentials or service
mutation. The controller's existing release lock and exact Git/artifact/actor
admission must cover prepare, physical selection, activate and reconciliation.
The connection is supplied by the separately verified postgres control actor;
runtime connections are rejected. No production adapter is enabled by this
library alone. Receipt files are staged before DB activation; pending fences
prevent offline stale selection after an interrupted cross-store commit.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from bybit_workbench.component_compatibility_registry import (
    ActiveSelection,
    ComponentRelease,
    ContractRange,
    ContractVersion,
    ProvidedContract,
    RequiredContract,
    ResolutionState,
    resolve_required_inputs,
)
from component_registry_receipts import ReceiptDirectory, canonical, digest, index_bytes, parse

_ROLE = "cripta_component_registry_writer"
# A transaction-local serialization key for this registry only. The host
# release lock is still mandatory across DB and filesystem operations.
_LOCK = (1358431501, 865)
_RELEASE_COLUMNS = (
    "component_id,release_id,source_commit,artifact_digest,"
    "dependency_closure_digest,contract_manifest_digest"
)
_CONTRACT_COLUMNS = (
    "component_id,release_id,contract_key,direction,contract_id,contract_version,"
    "minimum_version,maximum_exclusive,provider_component_id,schema_behavior_digest,optional"
)
_MEMBER_COLUMNS = "component_id,release_id,installed_at,receipt_digest"
_RESOLUTION_COLUMNS = (
    "consumer_component_id,consumer_release_id,requirement_id,"
    "provider_component_id,provider_release_id,provider_contract_key,resolution,reason"
)


class RegistryWriteBlocked(RuntimeError):
    pass


def _need(ok: bool, code: str) -> None:
    if not ok:
        raise RegistryWriteBlocked("COMPONENT_REGISTRY_WRITER_" + code)


def _provided_key(contract: ProvidedContract) -> str:
    return "provide:" + digest(canonical([contract.contract_id, str(contract.version)]))


@dataclass(frozen=True, slots=True)
class RegistryPlan:
    generation_id: str
    previous_generation: str | None
    rollback_of: str | None
    releases: tuple[tuple[Any, ...], ...]
    contracts: tuple[tuple[Any, ...], ...]
    members: tuple[tuple[Any, ...], ...]
    resolutions: tuple[tuple[Any, ...], ...]
    index: bytes
    receipts: tuple[tuple[str, bytes], ...]


def plan_admission(plan: RegistryPlan) -> dict[str, dict[str, Any]]:
    """Extract generation-specific restrictions from the exact sealed bodies."""
    result: dict[str, dict[str, Any]] = {}
    for component, raw in plan.receipts:
        body = parse(raw)
        if "admission" in body:
            value = body["admission"]
            _need(isinstance(value, dict), "ADMISSION_METADATA")
            result[component] = value
    return result


def plan_lineage(plan: RegistryPlan) -> dict[str, str]:
    """Extract exact current-invocation acceptance references from sealed bodies."""
    result: dict[str, str] = {}
    for component, raw in plan.receipts:
        body = parse(raw)
        if "lineage_proof_sha256" in body:
            value = body["lineage_proof_sha256"]
            _need(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                  is not None, "LINEAGE_PROOF_DIGEST")
            result[component] = value
    return result


def build_plan(
    *, generation_id: str, previous_generation: str | None,
    selected: tuple[ActiveSelection, ...], provided: tuple[ProvidedContract, ...],
    required: tuple[RequiredContract, ...], installed_at: dict[str, datetime],
    rollback_of: str | None = None,
    admission: Mapping[str, Mapping[str, Any]] | None = None,
    lineage: Mapping[str, str] | None = None,
) -> RegistryPlan:
    """Build the candidate graph from independently attested artifact identities.

    Candidate identity evidence is supplied by the controller, not fabricated
    from a caller-selected commit or inferred from a previous registry row.
    """
    releases_by_component = {s.release.component_id: s.release for s in selected}
    admissions = dict(admission or {})
    proofs = dict(lineage or {})
    _need(set(proofs) <= set(releases_by_component) and not set(proofs) & set(admissions)
          and all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                  is not None for value in proofs.values()), "LINEAGE_PROOF_SCOPE")
    _need(set(admissions) <= set(releases_by_component), "ADMISSION_COMPONENT_SCOPE")
    for component, value in admissions.items():
        _need(isinstance(value, Mapping) and set(value) == {
            "status", "lineage", "reason", "checked", "skipped",
            "allowed_lanes", "closure_event",
        } and value["status"] == "TRANSITIONAL_ACCEPTED"
              and value["lineage"] == "TRANSITIONAL_UNVERIFIED"
              and isinstance(value["reason"], str) and bool(value["reason"])
              and isinstance(value["closure_event"], str) and bool(value["closure_event"])
              and all(isinstance(value[key], (tuple, list))
                      and all(isinstance(item, str) for item in value[key])
                      for key in ("checked", "skipped", "allowed_lanes")),
              "ADMISSION_METADATA")
    _need(bool(generation_id) and bool(selected) and generation_id != previous_generation
          and generation_id != rollback_of
          and len(releases_by_component) == len(selected)
          and set(installed_at) == set(releases_by_component), "PLAN_IDENTITY")
    for selection in selected:
        _need(selection.generation_id == generation_id
              and selection.verified_generation_id == generation_id
              and selection.release == selection.verified_release, "ARTIFACT_UNVERIFIED")
    for contract in (*provided, *required):
        release = releases_by_component.get(contract.component_id)
        _need(release is not None and release.release_id == contract.release_id,
              "CONTRACT_RELEASE_NOT_SELECTED")

    contracts = [
        (c.component_id, c.release_id, _provided_key(c), "PROVIDES", c.contract_id,
         str(c.version), None, None, None, c.schema_behavior_digest, False)
        for c in provided
    ] + [
        (c.component_id, c.release_id, c.requirement_id, "REQUIRES", c.contract_id,
         None, str(c.versions.minimum), str(c.versions.maximum_exclusive),
         c.provider_component_id, c.schema_behavior_digest, c.optional)
        for c in required
    ]
    _need(len({row[:3] for row in contracts}) == len(contracts), "CONTRACT_KEY_AMBIGUOUS")
    contracts.sort(key=lambda row: row[:3])
    releases, members, resolutions, receipt_rows = [], [], [], []
    index_members = {}
    for component, release in sorted(releases_by_component.items()):
        installed = installed_at[component]
        _need(isinstance(installed, datetime) and installed.tzinfo is not None
              and installed.utcoffset() is not None, "INSTALLED_AT")
        installed = installed.astimezone(UTC)
        own_contracts = [row for row in contracts if row[:2] == (component, release.release_id)]
        manifest_digest = digest(canonical(own_contracts))
        releases.append((
            component, release.release_id, release.source_commit, release.artifact_digest,
            release.dependency_closure_digest, manifest_digest,
        ))
        decisions = resolve_required_inputs(
            generation_id=generation_id, consumer=release,
            requirements=required, selected=selected, provided=provided,
        )
        local = []
        for decision in decisions:
            provider, contract = decision.provider, decision.provider_contract
            resolutions.append((
                component, release.release_id, decision.requirement.requirement_id,
                provider.component_id if provider else None,
                provider.release_id if provider else None,
                _provided_key(contract) if contract else None,
                decision.state.value, decision.reason,
            ))
            local.append({
                "requirement": asdict(decision.requirement),
                "state": decision.state.value, "reason": decision.reason,
                "provider": asdict(provider) if provider else None,
                "provider_contract": asdict(contract) if contract else None,
                **({"provider_admission": admissions[provider.component_id]}
                   if provider is not None and provider.component_id in admissions else {}),
            })
        body = {
            "schema": 1, "generation_id": generation_id, "release": asdict(release),
            "installed_at": installed.isoformat(), "contract_manifest_digest": manifest_digest,
            "resolutions": local,
        }
        if component in admissions:
            body["admission"] = admissions[component]
        if component in proofs:
            body["lineage_proof_sha256"] = proofs[component]
        raw = canonical(body)
        receipt_rows.append((component, raw))
        members.append((component, release.release_id, installed, digest(raw)))
        index_members[component] = {"release": asdict(release), "receipt_digest": digest(raw)}
    return RegistryPlan(
        generation_id, previous_generation, rollback_of, tuple(releases),
        tuple(contracts), tuple(members), tuple(resolutions),
        index_bytes(generation_id, index_members), tuple(receipt_rows),
    )


def contracts_from_rows(
    rows: tuple[tuple[Any, ...], ...],
) -> tuple[tuple[ProvidedContract, ...], tuple[RequiredContract, ...]]:
    """Decode normalized contract rows without assigning new semantic meaning."""
    provided, required = [], []
    for row in rows:
        _need(len(row) == 11, "CONTRACT_ROW")
        if row[3] == "PROVIDES":
            provided.append(ProvidedContract(
                row[0], row[1], row[4], ContractVersion.parse(row[5]), row[9],
            ))
        elif row[3] == "REQUIRES":
            required.append(RequiredContract(
                row[0], row[1], row[2], row[8], row[4],
                ContractRange(ContractVersion.parse(row[6]),
                              ContractVersion.parse(row[7])), row[9], row[10],
            ))
        else:
            raise RegistryWriteBlocked("COMPONENT_REGISTRY_WRITER_CONTRACT_DIRECTION")
    return tuple(provided), tuple(required)


def build_successor_plan(
    *, prior: RegistryPlan, generation_id: str, candidate: ComponentRelease,
    provided: tuple[ProvidedContract, ...], required: tuple[RequiredContract, ...],
    installed_at: datetime,
) -> RegistryPlan:
    """Replace one independently attested release, preserving all other contracts.

    The supplied candidate contracts require separate endpoint review; no
    inference from a commit, prior release, declaration or shared dependency.
    """
    old = {row[0]: ComponentRelease(*row[:5]) for row in prior.releases}
    component = candidate.component_id
    _need(component in old and old[component] != candidate
          and old[component].release_id != candidate.release_id
          and all((c.component_id, c.release_id) == (component, candidate.release_id)
                  for c in (*provided, *required)), "SUCCESSOR_SCOPE")
    keep_p, keep_r = contracts_from_rows(tuple(row for row in prior.contracts
                                               if row[0] != component))
    old[component] = candidate
    times = {row[0]: row[2] for row in prior.members}
    times[component] = installed_at
    # Only the separately attested successor may close its own admission.
    # Every unchanged component retains the exact restrictions of the prior plan.
    admission = plan_admission(prior)
    admission.pop(component, None)
    lineage = plan_lineage(prior)
    lineage.pop(component, None)
    plan = build_plan(
        generation_id=generation_id, previous_generation=prior.generation_id,
        selected=tuple(ActiveSelection(generation_id, release, generation_id, release)
                       for release in old.values()),
        provided=(*keep_p, *provided), required=(*keep_r, *required), installed_at=times,
        admission=admission, lineage=lineage,
    )
    _need(tuple(row for row in plan.releases if row[0] != component)
          == tuple(row for row in prior.releases if row[0] != component)
          and tuple(row for row in plan.contracts if row[0] != component)
          == tuple(row for row in prior.contracts if row[0] != component),
          "SUCCESSOR_UNCHANGED_CONTRACT")
    _need(all(row[-2] != ResolutionState.BLOCKED_INPUT_CONTRACT.value
              for row in plan.resolutions), "REQUIRED_INPUT_BLOCKED")
    return plan


def build_lineage_acceptance_plan(
    *, prior: RegistryPlan, generation_id: str, proof_sha256: Mapping[str, str],
) -> RegistryPlan:
    """Derive a receipt-only successor; never invent a new installed artifact.

    The trusted controller must independently collect and verify the protected
    invocation proofs before preparing this plan. This pure function grants no
    authority, writes no registry state, and does not replace physical readback.
    """
    admission = plan_admission(prior)
    _need(bool(proof_sha256) and set(proof_sha256) <= set(admission),
          "LINEAGE_ACCEPTANCE_SCOPE")
    lineage = plan_lineage(prior)
    for component, proof in proof_sha256.items():
        admission.pop(component)
        lineage[component] = proof
    releases = tuple(ComponentRelease(*row[:5]) for row in prior.releases)
    provided, required = contracts_from_rows(prior.contracts)
    plan = build_plan(
        generation_id=generation_id, previous_generation=prior.generation_id,
        selected=tuple(ActiveSelection(generation_id, release, generation_id, release)
                       for release in releases),
        provided=provided, required=required,
        installed_at={row[0]: row[2] for row in prior.members},
        admission=admission, lineage=lineage,
    )
    _need(plan.releases == prior.releases and plan.contracts == prior.contracts
          and plan.resolutions == prior.resolutions
          and tuple(row[:3] for row in plan.members) ==
          tuple(row[:3] for row in prior.members), "LINEAGE_ACCEPTANCE_GRAPH_DRIFT")
    _need(all(row[-2] != ResolutionState.BLOCKED_INPUT_CONTRACT.value
              for row in plan.resolutions), "REQUIRED_INPUT_BLOCKED")
    return plan


@dataclass(frozen=True, slots=True)
class RegistryObservation:
    active: bytes | None
    candidate: tuple[Any, ...] | None
    activation_evidence: tuple[dict[str, Any], ...]


class RegistryBackend(Protocol):
    """Fixed typed operations; never arbitrary SQL from the root controller."""

    def observe(self, generation_id: str) -> RegistryObservation: ...
    def active_plan(self, expected: bytes) -> RegistryPlan: ...
    def prepare(self, plan: RegistryPlan, previous: bytes | None) -> str: ...
    def verify_candidate(self, plan: RegistryPlan, previous: bytes | None) -> None: ...
    def activate(self, plan: RegistryPlan, previous: bytes | None) -> None: ...


class RegistryDatabase:
    """Database side only; no receipt or controller filesystem writes.

    expected_database is fixed by the verified DB adapter (production cripta,
    disposable integration test database in tests), never a release request.
    No connection or elevated role is created by this class.
    """

    def __init__(self, db: Any, *, expected_database: str):
        self.db = db
        self.expected_database = expected_database

    @contextmanager
    def _transaction(self, *, read_only: bool = False) -> Iterator[Any]:
        # An outer transaction/savepoint could report success before COMMIT.
        _need(self.db.info.transaction_status == 0, "OUTER_TRANSACTION_REQUIRED")
        with self.db.transaction():
            db = self.db
            if read_only:
                db.execute("SET TRANSACTION READ ONLY")
            _need(db.execute(
                "SELECT current_user,session_user,current_database()"
            ).fetchone() == ("postgres", "postgres", self.expected_database), "DB_ACTOR")
            db.execute("SET LOCAL ROLE cripta_component_registry_writer")
            db.execute("SET LOCAL lock_timeout='3s'")
            db.execute("SET LOCAL statement_timeout='20s'")
            _need(db.execute("SELECT current_user,session_user").fetchone()
                  == (_ROLE, "postgres"), "DB_WRITER_ROLE")
            db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _LOCK)
            yield db

    @staticmethod
    def _active_index(db: Any) -> bytes | None:
        rows = db.execute(
            "SELECT generation_id FROM component_registry.deployment_generation "
            "WHERE state='ACTIVE'"
        ).fetchall()
        _need(len(rows) <= 1, "ACTIVE_GENERATION_AMBIGUOUS")
        if not rows:
            return None
        generation = rows[0][0]
        selected = db.execute(
            "SELECT r.component_id,r.release_id,r.source_commit,r.artifact_digest,"
            "r.dependency_closure_digest,m.receipt_digest "
            "FROM component_registry.deployment_generation_component m "
            "JOIN component_registry.component_release r USING(component_id,release_id) "
            "WHERE m.generation_id=%s ORDER BY r.component_id", (generation,),
        ).fetchall()
        members = {
            row[0]: {"release": asdict(ComponentRelease(*row[:5])), "receipt_digest": row[5]}
            for row in selected
        }
        _need(bool(members) and len(members) == len(selected), "ACTIVE_GRAPH_IDENTITY")
        return index_bytes(generation, members)

    @staticmethod
    def _generation(db: Any, generation: str) -> tuple[Any, ...] | None:
        return db.execute(
            "SELECT state,previous_generation_id,rollback_of "
            "FROM component_registry.deployment_generation WHERE generation_id=%s",
            (generation,),
        ).fetchone()

    @staticmethod
    def _verify_release(db: Any, row: tuple[Any, ...], contracts: tuple[tuple[Any, ...], ...]):
        actual = db.execute(
            "SELECT " + _RELEASE_COLUMNS + " FROM component_registry.component_release "
            "WHERE component_id=%s AND release_id=%s", row[:2],
        ).fetchone()
        _need(actual == row, "IMMUTABLE_RELEASE_DRIFT")
        actual_contracts = db.execute(
            "SELECT " + _CONTRACT_COLUMNS + " FROM component_registry.component_contract "
            "WHERE component_id=%s AND release_id=%s", row[:2],
        ).fetchall()
        expected = [c for c in contracts if c[:2] == row[:2]]
        _need(sorted(actual_contracts, key=lambda c: c[:3]) == expected,
              "IMMUTABLE_CONTRACT_DRIFT")

    @staticmethod
    def _prepare_evidence(db: Any, generation: str) -> dict[str, Any]:
        """Read immutable admission/acceptance evidence from the existing PREPARE event."""
        event_id = digest(canonical([generation, "PREPARE"]))
        row = db.execute(
            "SELECT generation_id,event_kind,evidence FROM "
            "component_registry.compatibility_event WHERE event_id=%s", (event_id,),
        ).fetchone()
        _need(row is not None and row[:2] == (generation, "PREPARE")
              and isinstance(row[2], dict), "PREPARE_EVENT_MISSING")
        return row[2]

    @classmethod
    def _prepare_admission(cls, db: Any, generation: str) -> dict[str, dict[str, Any]]:
        admission = cls._prepare_evidence(db, generation).get("admission", {})
        _need(isinstance(admission, dict)
              and all(isinstance(v, dict) for v in admission.values()), "ADMISSION_METADATA")
        return admission

    @classmethod
    def _prepare_lineage(cls, db: Any, generation: str) -> dict[str, str]:
        lineage = cls._prepare_evidence(db, generation).get("lineage", {})
        _need(isinstance(lineage, dict)
              and all(isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v)
                      is not None for v in lineage.values()), "LINEAGE_PROOF_DIGEST")
        return lineage

    @staticmethod
    def _event(db: Any, plan: RegistryPlan, kind: str, *, verify_only: bool = False) -> None:
        event_id = digest(canonical([plan.generation_id, kind]))
        evidence: dict[str, Any] = {
            "index_digest": digest(plan.index), "previous": plan.previous_generation,
            "rollback_of": plan.rollback_of,
        }
        # Keep the original event shape for unrestricted generations. PREPARE
        # binds admission to the exact index; ACTIVATE/ROLLBACK evidence retains
        # its existing reconciliation contract.
        if kind == "PREPARE":
            admission = plan_admission(plan)
            if admission:
                evidence["admission"] = admission
            lineage = plan_lineage(plan)
            if lineage:
                evidence["lineage"] = lineage
        if not verify_only:
            db.execute(
                "INSERT INTO component_registry.compatibility_event "
                "(event_id,generation_id,event_kind,evidence) VALUES (%s,%s,%s,%s::jsonb)",
                (event_id, plan.generation_id, kind, canonical(evidence).decode("ascii")),
            )
        _need(db.execute(
            "SELECT generation_id,event_kind,evidence FROM "
            "component_registry.compatibility_event WHERE event_id=%s", (event_id,),
        ).fetchone() == (plan.generation_id, kind, evidence), "EVENT_DRIFT")

    def _verify_prepared(self, db: Any, plan: RegistryPlan) -> None:
        _need(self._generation(db, plan.generation_id)
              == ("PREPARED", plan.previous_generation, plan.rollback_of), "PREPARED_IDENTITY")
        self._verify_generation_rows(db, plan)

    def _verify_generation_rows(self, db: Any, plan: RegistryPlan) -> None:
        for row in plan.releases:
            self._verify_release(db, row, plan.contracts)
        actual = db.execute(
            "SELECT " + _MEMBER_COLUMNS + " FROM "
            "component_registry.deployment_generation_component WHERE generation_id=%s",
            (plan.generation_id,),
        ).fetchall()
        _need(sorted(actual, key=lambda row: row[0]) == list(plan.members), "MEMBER_DRIFT")
        actual = db.execute(
            "SELECT " + _RESOLUTION_COLUMNS + " FROM "
            "component_registry.compatibility_resolution WHERE generation_id=%s",
            (plan.generation_id,),
        ).fetchall()
        _need(sorted(actual, key=lambda row: (row[0], row[2])) == list(plan.resolutions),
              "RESOLUTION_DRIFT")
        self._event(db, plan, "PREPARE", verify_only=True)

    def _previous(self, db: Any, plan: RegistryPlan, expected: bytes | None) -> None:
        active = self._active_index(db)
        generation = parse(active)["generation_id"] if active is not None else None
        _need(generation == plan.previous_generation and active == expected,
              "PREVIOUS_SELECTION_DRIFT")

    def _verify_rollback(self, db: Any, plan: RegistryPlan) -> None:
        if plan.rollback_of is None:
            return
        _need(plan.rollback_of == plan.previous_generation, "ROLLBACK_TARGET")
        prior = self._generation(db, plan.rollback_of)
        _need(prior is not None and prior[0] == "ACTIVE" and prior[1] is not None,
              "ROLLBACK_HISTORY")
        assert prior is not None
        target = prior[1]
        baseline = self._generation(db, target)
        _need(baseline is not None and baseline[0] == "SUPERSEDED", "ROLLBACK_BASELINE")
        members = db.execute(
            "SELECT component_id,release_id,installed_at FROM "
            "component_registry.deployment_generation_component WHERE generation_id=%s",
            (target,),
        ).fetchall()
        _need(sorted(members, key=lambda row: row[0]) == [row[:3] for row in plan.members],
              "ROLLBACK_MEMBER_DRIFT")
        resolutions = db.execute(
            "SELECT " + _RESOLUTION_COLUMNS + " FROM "
            "component_registry.compatibility_resolution WHERE generation_id=%s",
            (target,),
        ).fetchall()
        _need(sorted(resolutions, key=lambda row: (row[0], row[2])) == list(plan.resolutions),
              "ROLLBACK_RESOLUTION_DRIFT")
        _need(plan_admission(plan) == self._prepare_admission(db, target),
              "ROLLBACK_ADMISSION_DRIFT")
        _need(plan_lineage(plan) == self._prepare_lineage(db, target),
              "ROLLBACK_LINEAGE_DRIFT")

    def prepare(self, plan: RegistryPlan, previous: bytes | None) -> str:
        """Durable candidate, no activation; an exact resume is idempotent."""
        with self._transaction() as db:
            self._previous(db, plan, previous)
            self._verify_rollback(db, plan)
            if self._generation(db, plan.generation_id) is not None:
                self._verify_prepared(db, plan)
                return "ALREADY_PREPARED"
            for row in plan.releases:
                result = db.execute(
                    "INSERT INTO component_registry.component_release (" + _RELEASE_COLUMNS
                    + ") VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", row,
                )
                if result.rowcount == 1:
                    for contract in plan.contracts:
                        if contract[:2] == row[:2]:
                            db.execute(
                                "INSERT INTO component_registry.component_contract ("
                                + _CONTRACT_COLUMNS + ") VALUES ("
                                + ",".join(["%s"]*11) + ")", contract,
                            )
                self._verify_release(db, row, plan.contracts)
            db.execute(
                "INSERT INTO component_registry.deployment_generation "
                "(generation_id,state,previous_generation_id,rollback_of) "
                "VALUES (%s,'PREPARED',%s,%s)",
                (plan.generation_id, plan.previous_generation, plan.rollback_of),
            )
            for row in plan.members:
                db.execute(
                    "INSERT INTO component_registry.deployment_generation_component "
                    "(generation_id," + _MEMBER_COLUMNS + ") VALUES (%s,%s,%s,%s,%s)",
                    (plan.generation_id, *row),
                )
            for row in plan.resolutions:
                db.execute(
                    "INSERT INTO component_registry.compatibility_resolution (generation_id,"
                    + _RESOLUTION_COLUMNS + ") VALUES (" + ",".join(["%s"]*9) + ")",
                    (plan.generation_id, *row),
                )
            self._event(db, plan, "PREPARE")
            self._verify_prepared(db, plan)
        return "PREPARED"

    def _admit_candidate(self, db: Any, plan: RegistryPlan, previous: bytes | None) -> None:
        self._previous(db, plan, previous)
        self._verify_prepared(db, plan)
        self._verify_rollback(db, plan)
        _need(all(row[-2] != ResolutionState.BLOCKED_INPUT_CONTRACT.value
                  for row in plan.resolutions), "REQUIRED_INPUT_BLOCKED")

    def verify_candidate(self, plan: RegistryPlan, previous: bytes | None) -> None:
        with self._transaction() as db:
            self._admit_candidate(db, plan, previous)

    def activate(self, plan: RegistryPlan, previous: bytes | None) -> None:
        """Commit exactly the admitted graph; the root side owns the fence."""
        with self._transaction() as db:
            self._admit_candidate(db, plan, previous)
            if plan.previous_generation is not None:
                _need(db.execute(
                    "UPDATE component_registry.deployment_generation "
                    "SET state='SUPERSEDED',superseded_at=transaction_timestamp() "
                    "WHERE generation_id=%s AND state='ACTIVE'", (plan.previous_generation,),
                ).rowcount == 1, "SUPERSEDE_DRIFT")
            _need(db.execute(
                "UPDATE component_registry.deployment_generation "
                "SET state='ACTIVE',activated_at=transaction_timestamp() "
                "WHERE generation_id=%s AND state='PREPARED'", (plan.generation_id,),
            ).rowcount == 1, "ACTIVATE_DRIFT")
            _need(self._active_index(db) == plan.index, "ACTIVE_GRAPH_DRIFT")
            self._event(db, plan, "ROLLBACK" if plan.rollback_of else "ACTIVATE")

    def active_plan(self, expected: bytes) -> RegistryPlan:
        """Reconstruct the actual selected graph from normalized DB rows.

        Fixed SELECTs under the existing registry transaction/actor; no
        new generation or DML. The expected index comes from sealed receipts.
        """
        with self._transaction(read_only=True) as db:
            _need(self._active_index(db) == expected, "ACTIVE_GRAPH_DRIFT")
            generation = parse(expected)["generation_id"]
            state = self._generation(db, generation)
            _need(state is not None and state[0] == "ACTIVE", "ACTIVE_GRAPH_STATE")
            assert state is not None
            members = db.execute(
                "SELECT " + _MEMBER_COLUMNS + " FROM "
                "component_registry.deployment_generation_component WHERE generation_id=%s",
                (generation,),
            ).fetchall()
            releases, contracts = [], []
            for component, release_id, _, _ in members:
                row = db.execute(
                    "SELECT " + _RELEASE_COLUMNS + " FROM component_registry.component_release "
                    "WHERE component_id=%s AND release_id=%s", (component, release_id),
                ).fetchone()
                _need(row is not None, "ACTIVE_RELEASE_MISSING")
                releases.append(ComponentRelease(*row[:5]))
                contracts.extend(db.execute(
                    "SELECT " + _CONTRACT_COLUMNS + " FROM component_registry.component_contract "
                    "WHERE component_id=%s AND release_id=%s", (component, release_id),
                ).fetchall())
            provided, required = contracts_from_rows(tuple(contracts))
            plan = build_plan(
                generation_id=generation, previous_generation=state[1], rollback_of=state[2],
                selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases),
                provided=provided, required=required,
                installed_at={row[0]: row[2] for row in members},
                admission=self._prepare_admission(db, generation),
                lineage=self._prepare_lineage(db, generation),
            )
            _need(plan.index == expected, "ACTIVE_GRAPH_DERIVATION")
            self._verify_generation_rows(db, plan)
            self._event(db, plan, "ROLLBACK" if plan.rollback_of else "ACTIVATE", verify_only=True)
            return plan

    def observe(self, generation_id: str) -> RegistryObservation:
        with self._transaction(read_only=True) as db:
            active = self._active_index(db)
            generation = self._generation(db, generation_id)
            evidence = ()
            if generation is not None and generation[0] == "ACTIVE":
                event = "ROLLBACK" if generation[2] else "ACTIVATE"
                evidence = tuple(row[0] for row in db.execute(
                    "SELECT evidence FROM component_registry.compatibility_event "
                    "WHERE generation_id=%s AND event_kind=%s", (generation_id, event),
                ).fetchall())
            return RegistryObservation(active, generation, evidence)


class RegistryWriter:
    """Controller side: root-owned receipts plus the bounded DB backend.

    The existing exclusive release lock must cover the full physical and
    registry operation. DB calls each own their real transaction; this class
    never opens a privileged database connection or changes systemd units.
    """

    def __init__(self, database: RegistryBackend, receipts: ReceiptDirectory):
        self.database = database
        self.receipts = receipts

    def selected_plan(self) -> RegistryPlan:
        """Read the selected DB graph and independently compare every sealed receipt."""
        store = self.receipts
        prior = store.active()
        _need(prior is not None and store.pending() is None, "SELECTED_GRAPH_UNAVAILABLE")
        assert prior is not None
        store.verify_index(prior)
        plan = self.database.active_plan(prior)
        _need(plan.index == prior, "SELECTED_GRAPH_DRIFT")
        index = parse(prior)
        for component, raw in plan.receipts:
            member = index["members"][component]
            _need(canonical(store._pending_member(index, component, member["release"])) == raw,
                  "SELECTED_RECEIPT_DRIFT")
        store.verify_selected_delivery(prior)
        _need(store.active() == prior and store.pending() is None, "SELECTED_GRAPH_DRIFT")
        return plan

    def _previous(self, plan: RegistryPlan) -> bytes | None:
        active = self.database.observe(plan.generation_id).active
        generation = parse(active)["generation_id"] if active is not None else None
        _need(generation == plan.previous_generation and self.receipts.active() == active,
              "PREVIOUS_SELECTION_DRIFT")
        if active is not None:
            self.receipts.verify_index(active)
        return active

    def prepare(self, plan: RegistryPlan) -> str:
        _need(self.receipts.pending() is None, "RECONCILE_REQUIRED")
        previous = self._previous(plan)
        self.receipts.stage(plan.index, dict(plan.receipts))
        return self.database.prepare(plan, previous)

    def begin_activation(self, plan: RegistryPlan) -> bytes:
        """Durable fence BEFORE the existing component actuator is invoked."""
        _need(self.receipts.pending() is None, "RECONCILE_REQUIRED")
        previous = self._previous(plan)
        self.receipts.verify_index(plan.index)
        self.database.verify_candidate(plan, previous)
        return self.receipts.begin(previous, plan.index)

    def observer_cutover_admission(
        self, plan: RegistryPlan, *, expected_request_sha256: str, request_sha256: str,
        component: str, direction: str, previous: str, target: str,
        previous_manifest_sha256: str, target_manifest_sha256: str,
    ) -> dict[str, str]:
        """Controller-only precommit proof, never a runtime receipt promotion."""
        _need(component == "ENTRY_OBSERVER" and direction in ("FORWARD", "ROLLBACK")
              and re.fullmatch(r"[0-9a-f]{64}", expected_request_sha256) is not None
              and request_sha256 == expected_request_sha256, "OBSERVER_ADMISSION_SCOPE")
        prior = self._previous(plan)
        _need(prior is not None and plan.rollback_of is None, "OBSERVER_ADMISSION_PRIOR")
        assert prior is not None
        fence = canonical({
            "schema": 1, "previous_generation": plan.previous_generation,
            "previous_index_digest": digest(prior), "candidate_generation": plan.generation_id,
            "candidate_index_digest": digest(plan.index),
        })
        _need(self.receipts.pending() == fence, "OBSERVER_ADMISSION_FENCE")
        self.receipts.verify_index(plan.index)
        self.receipts.verify_delivery_fence(prior, plan.index)
        self.database.verify_candidate(plan, prior)
        before, after = parse(prior), parse(plan.index)
        old, new = before["members"], after["members"]
        _need(old.keys() == new.keys() and component in old
              and old[component]["release"] != new[component]["release"]
              and all(old[k]["release"] == new[k]["release"] for k in old if k != component),
              "OBSERVER_ADMISSION_RELEASE_SCOPE")
        # Before registry COMMIT the original generation is still ACTIVE.
        a, b = (before, after) if direction == "FORWARD" else (after, before)
        previous_member, target_member = a["members"][component], b["members"][component]
        for member, commit, manifest in (
            (previous_member, previous, previous_manifest_sha256),
            (target_member, target, target_manifest_sha256),
        ):
            release = member["release"]
            _need(release["source_commit"] == commit and release["artifact_digest"] == manifest,
                  "OBSERVER_ADMISSION_ARTIFACT")
        _need(previous_member["release"]["dependency_closure_digest"] ==
              target_member["release"]["dependency_closure_digest"],
              "OBSERVER_ADMISSION_DEPENDENCY")
        _need(self.receipts.pending() == fence and self.receipts.active() == prior,
              "OBSERVER_ADMISSION_DRIFT")
        return {
            "previous_generation": a["generation_id"], "target_generation": b["generation_id"],
            "previous_receipt_sha256": previous_member["receipt_digest"],
            "target_receipt_sha256": target_member["receipt_digest"],
        }

    def activate(self, plan: RegistryPlan, *, verified_physical_index: bytes) -> str:
        """Commit only after independent physical readback of the candidate."""
        _need(verified_physical_index == plan.index, "PHYSICAL_IDENTITY")
        previous = self._previous(plan)
        self.receipts.verify_index(plan.index)
        raw = self.receipts.pending()
        _need(raw is not None, "FENCE_REQUIRED")
        assert raw is not None
        _need(parse(raw) == {
            "schema": 1, "previous_generation": plan.previous_generation,
            "previous_index_digest": digest(previous) if previous is not None else None,
            "candidate_generation": plan.generation_id,
            "candidate_index_digest": digest(plan.index),
        }, "FENCE_IDENTITY")
        self.receipts.verify_delivery_fence(previous, plan.index)
        # Never infer rollback from an exception at COMMIT or a transport loss.
        self.database.activate(plan, previous)
        return self.reconcile(verified_physical_index=verified_physical_index)

    def reconcile(self, *, verified_physical_index: bytes | None) -> str:
        """Unknown DB or physical outcome must leave the pending fence intact."""
        raw = self.receipts.pending()
        _need(raw is not None, "NO_PENDING")
        assert raw is not None
        marker = parse(raw)
        observed = self.database.observe(marker["candidate_generation"])
        generation = observed.candidate
        _need(generation is not None, "CANDIDATE_OUTCOME_UNKNOWN")
        assert generation is not None
        _need(generation[1] == marker["previous_generation"], "CANDIDATE_LINEAGE_DRIFT")
        _need(verified_physical_index == observed.active, "PHYSICAL_DB_DIVERGENCE")
        if generation[0] == "ACTIVE":
            _need(observed.activation_evidence == ({
                "index_digest": marker["candidate_index_digest"],
                "previous": generation[1], "rollback_of": generation[2],
            },), "ACTIVATION_EVENT_UNVERIFIED")
        return self.receipts.reconcile(db_active=observed.active, candidate_state=generation[0])

    def reconcile_initial(self, *, verified_physical_index: bytes) -> str:
        """Recover registration of the existing physical cohort, without replay.

        No prior registry generation does not mean no prior running processes.
        Both outcomes require independent physical readback of the candidate.
        """
        raw = self.receipts.pending()
        _need(raw is not None, "NO_PENDING")
        assert raw is not None
        marker = parse(raw)
        _need(marker.get("previous_generation") is None
              and marker.get("previous_index_digest") is None, "INITIAL_FENCE_SCOPE")
        candidate = self.receipts._pending_index(marker, "candidate")
        _need(candidate == verified_physical_index, "INITIAL_PHYSICAL_IDENTITY")
        self.receipts.verify_index(candidate)
        observed = self.database.observe(marker["candidate_generation"])
        _need(observed.candidate is not None, "CANDIDATE_OUTCOME_UNKNOWN")
        assert observed.candidate is not None
        state, previous, rollback_of = observed.candidate
        _need(previous is None and rollback_of is None, "INITIAL_LINEAGE")
        if state == "ACTIVE":
            _need(observed.active == candidate and observed.activation_evidence == ({
                "index_digest": digest(candidate), "previous": None, "rollback_of": None,
            },), "ACTIVATION_EVENT_UNVERIFIED")
        else:
            _need(state == "PREPARED" and observed.active is None
                  and not observed.activation_evidence and self.receipts.active() is None,
                  "INITIAL_OUTCOME_UNKNOWN")
        return self.receipts.reconcile(db_active=observed.active, candidate_state=state)

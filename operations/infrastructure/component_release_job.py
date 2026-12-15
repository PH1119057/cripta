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
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    import sqlite3

    from release_controller_github import OperationLedger, PublishedReleaseEvidence

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_COMPONENT = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")
_MAX_REQUEST = 4096
_MAX_ARTIFACTS = 23
_PURPOSES = frozenset({
    "PREPARE_COMPONENTS", "DEPLOY_COMPONENTS", "PREINITIAL_PARITY", "PLAN_PREINITIAL_PARITY",
})
_COMPONENT_RECOVERY_PURPOSES = frozenset({"PREPARE_COMPONENTS", "DEPLOY_COMPONENTS"})
_PREINITIAL_PURPOSES = frozenset({"PREINITIAL_PARITY", "PLAN_PREINITIAL_PARITY"})
_PREINITIAL_OWNERS = ("ENTRY_OBSERVER", "GATEWAY")
# Fixed admission owner vocabulary, regression-checked against the existing
# adapter's registered physical owner inventory. This is not live admission.
REGISTERED_COMPONENTS = frozenset({
    "MARKET_SOURCE", "ENTRY_OBSERVER", "EXIT", "GATEWAY", "PRIVATE_RUNTIME",
    "BYBIT_LATENCY", "HEALTH_MONITOR", "DISPATCHER_CONTEXT_CORRELATOR",
    "M3_TRADE_ANALYST", "SAFETY_OBSERVER", "SHADOW_COMMAND_WORKER",
    "OPPORTUNITY_TRACKER", "ACCOUNT_POSITION_SUB", "POSITION_SUPERVISOR",
    "DISPATCHER_V2", "UNIVERSAL_EXIT_SHADOW", "LIFECYCLE_SUPERVISOR",
    "ACCOUNT_LIFECYCLE_SUB", "ENTRY_MAIN", "ENTRY_SUB",
    "RUNTIME_RECOVERY_SUPERVISOR", "JOB_INTAKE", "JOB_RUNNER",
})
_CATALOGUE_PATH = "operations/infrastructure/component_release_catalogue.json"
_PREPARATION_PATH = "operations/infrastructure/component_release_request.json"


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
    require(raw == canonical(row), "RELEASE_JOB_CANONICAL_INTENT")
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
    # The exact published bytes are verified independently and pinned by
    # prepare_request_sha256; not an extra caller-controlled catalogue field.
    preparation_template: bytes | None = field(default=None, repr=False, compare=False)
    # One-way aliases preserve already authenticated job intents when a
    # catalogue metadata repair changes the canonical reference. They never
    # weaken the immutable preparation-byte digest below.
    legacy_references: tuple[str, ...] = field(default=(), repr=False, compare=False)

    def __post_init__(self) -> None:
        require(all(_hex(value, _SHA) for value in (
            self.publication, self.source_commit, self.baseline_commit,
        )) and self.source_commit != self.baseline_commit
            and all(_hex(value, _DIGEST) for value in (
                self.prepare_request_sha256, self.dependency_digest,
                self.prior_manifest_sha256,
            ))
            and _hex(self.component, _COMPONENT), "RELEASE_ARTIFACT_IDENTITY")
        require(self.preparation_template is None or (
            isinstance(self.preparation_template, bytes)
            and 0 < len(self.preparation_template) <= _MAX_REQUEST
            and digest(self.preparation_template) == self.prepare_request_sha256
        ), "RELEASE_ARTIFACT_TEMPLATE")
        require(isinstance(self.legacy_references, (tuple, list))
                and len(set(self.legacy_references)) == len(self.legacy_references)
                and all(_hex(value, _DIGEST) for value in self.legacy_references),
                "RELEASE_ARTIFACT_LEGACY_REFERENCES")
        object.__setattr__(self, "legacy_references", tuple(self.legacy_references))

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

    @property
    def references(self) -> tuple[str, ...]:
        return (self.reference, *self.legacy_references)


def _reviewed_blob(git_bytes: Callable[..., bytes], commit: str, path: str,
                   maximum: int) -> bytes:
    require(_hex(commit, _SHA) and path in (_CATALOGUE_PATH, _PREPARATION_PATH),
            "RELEASE_CATALOGUE_SOURCE")
    listing = git_bytes("ls-tree", commit, "--", path)
    require(re.fullmatch(rb"100644 blob [0-9a-f]{40}\t" + re.escape(path.encode())
                         + rb"\n?", listing) is not None, "RELEASE_CATALOGUE_BLOB")
    raw = git_bytes("show", commit + ":" + path)
    require(isinstance(raw, bytes) and 0 < len(raw) <= maximum,
            "RELEASE_CATALOGUE_BOUNDS")
    return raw


def _check_publication(evidence: PublishedReleaseEvidence, *, publication: str,
                       main: str, tree: str, git_bytes: Callable[..., bytes]) -> None:
    require(evidence.publication_commit == publication
            and evidence.reviewed_main == main and evidence.reviewed_main_tree == tree
            and _hex(evidence.publication_tree, _SHA)
            and git_bytes("rev-parse", publication + "^{tree}").strip()
            == evidence.publication_tree.encode("ascii")
            and (publication != main or evidence.publication_tree == tree)
            and evidence.required_checks.get("scope") == "success"
            and evidence.required_checks.get("quality") == "success"
            and all(value == "success" for value in evidence.required_checks.values())
            and type(evidence.main_quality_run_id) is int and evidence.main_quality_run_id > 0,
            "RELEASE_CATALOGUE_PUBLICATION")


def read_published_preparation(item: PublishedArtifact, *,
                               git_bytes: Callable[..., bytes]) -> bytes:
    """Read exact immutable reviewed preparation, not today's selector."""
    raw = _reviewed_blob(git_bytes, item.publication, _PREPARATION_PATH, _MAX_REQUEST)
    row = _read(raw)
    require(type(row.get("schema_version")) is int and row["schema_version"] == 6
            and row.get("operation") == "PREPARE_SEALED_SUCCESSOR"
            and digest(raw) == item.prepare_request_sha256
            and all(row.get(name) == getattr(item, name) for name in (
                "component", "source_commit", "baseline_commit",
                "dependency_digest", "prior_manifest_sha256",
            )), "RELEASE_CATALOGUE_PREPARATION")
    return raw


def verified_catalogue(
    intent: ReleaseIntent, *, reviewed_main: str, reviewed_tree: str,
    git_bytes: Callable[..., bytes],
    verify_publication: Callable[[str], PublishedReleaseEvidence],
    current_main: Callable[[], tuple[str, str]],
) -> dict[str, PublishedArtifact]:
    """Resolve selected references solely from a reviewed, revocable catalogue.

    The controller supplies the trusted GitHub and Git readers. The caller
    never supplies commit/path or publication evidence. Host adapter admission
    still verifies the full executable, dependency, ABI and physical baseline.
    """
    require(_hex(reviewed_main, _SHA) and _hex(reviewed_tree, _SHA)
            and current_main() == (reviewed_main, reviewed_tree),
            "RELEASE_CATALOGUE_MAIN")
    _check_publication(verify_publication(reviewed_main), publication=reviewed_main,
                       main=reviewed_main, tree=reviewed_tree, git_bytes=git_bytes)
    raw = _reviewed_blob(git_bytes, reviewed_main, _CATALOGUE_PATH, 64 * 1024)
    try:
        catalogue = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, UnicodeError) as exc:
        raise JobDenied("RELEASE_CATALOGUE_JSON") from exc
    require(isinstance(catalogue, dict) and set(catalogue) == {"schema_version", "artifacts"}
            and type(catalogue["schema_version"]) is int and catalogue["schema_version"] == 1
            and isinstance(catalogue["artifacts"], list)
            and 0 < len(catalogue["artifacts"]) <= 128, "RELEASE_CATALOGUE_FIELDS")
    entries: dict[str, tuple[PublishedArtifact, str]] = {}
    fields = {"publication", "prepare_request_sha256", "component", "source_commit",
              "baseline_commit", "dependency_digest", "prior_manifest_sha256"}
    for entry in catalogue["artifacts"]:
        require(isinstance(entry, dict) and set(entry) == {"artifact", "status"}
                and entry["status"] in ("APPROVED", "REVOKED")
                and isinstance(entry["artifact"], dict)
                and set(entry["artifact"]) in (fields, fields | {"legacy_references"}),
                "RELEASE_CATALOGUE_ENTRY")
        artifact = dict(entry["artifact"])
        artifact.setdefault("legacy_references", ())
        item = PublishedArtifact(**artifact)
        for reference in item.references:
            require(reference not in entries, "RELEASE_CATALOGUE_DUPLICATE")
            entries[reference] = (item, entry["status"])
    selected = {}
    for ref in intent.artifacts:
        require(ref in entries, "RELEASE_ARTIFACT_NOT_PUBLISHED")
        item, status = entries[ref]
        require(status == "APPROVED", "RELEASE_ARTIFACT_REVOKED")
        _check_publication(verify_publication(item.publication), publication=item.publication,
                           main=reviewed_main, tree=reviewed_tree, git_bytes=git_bytes)
        template = read_published_preparation(item, git_bytes=git_bytes)
        selected[ref] = replace(item, preparation_template=template)
    require(current_main() == (reviewed_main, reviewed_tree), "RELEASE_CATALOGUE_MAIN_MOVED")
    return selected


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


def derive_preparation_request(plan: JobPlan, item: PublishedArtifact, published: bytes) -> bytes:
    """Only the Gateway refresh nonce is operational; all executable fields are pinned.

    The digest of the original reviewed bytes remains the catalogue identity.
    The finite job supplies a deterministic nonce; the caller cannot provide
    new source/baseline/flags, or a nonce to replay an old preparation.
    """
    require(isinstance(published, bytes) and digest(published) == item.prepare_request_sha256,
            "RELEASE_JOB_PREPARE_IDENTITY")
    if item.component != "GATEWAY" or plan.intent.purpose != "PREINITIAL_PARITY":
        return published
    require(item.preparation_template == published, "RELEASE_JOB_PREPARE_TEMPLATE")
    row = _read(published)
    old = row.get("preparation_nonce")
    require(old is None or _hex(old, _DIGEST), "RELEASE_JOB_PREPARE_NONCE")
    nonce = digest(canonical(["GATEWAY_PREINITIAL_REFRESH_V1", plan.intent.request_sha256,
                              item.reference]))
    require(nonce != old, "RELEASE_JOB_PREPARE_NONCE_REPLAY")
    return canonical({**row, "preparation_nonce": nonce})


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
        require(ref in item.references and item.component in registered_components,
                "RELEASE_ARTIFACT_SCOPE")
        selected.append(item)
    owners = tuple(item.component for item in selected)
    require(len(set(owners)) == len(owners), "RELEASE_JOB_DUPLICATE_OWNER")
    if intent.purpose in _PREINITIAL_PURPOSES:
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
        if intent.purpose in _PREINITIAL_PURPOSES:
            # Fresh actual inventory/proof after each previous cutover.
            steps.append(JobStep("OBSERVE_PREINITIAL", item.component, item.reference, prior))
            prior = (i, len(steps) - 1)
        steps.append(JobStep("ACTIVATE", item.component, item.reference, prior))
        last = len(steps) - 1
    if intent.purpose in _PREINITIAL_PURPOSES:
        assert last is not None
        steps.append(JobStep("OBSERVE_FULL_SHADOW", None, None, (last,)))
    return JobPlan(intent, tuple(selected), tuple(steps))


def admit_verified_job(
    raw: bytes, *, authenticated_sha256: str, reviewed_main: str, reviewed_tree: str,
    git_bytes: Callable[..., bytes],
    verify_publication: Callable[[str], PublishedReleaseEvidence],
    current_main: Callable[[], tuple[str, str]],
    registered_components: frozenset[str], ledger: ReleaseJobLedger,
    admission_check: Callable[[JobPlan], None] | None = None,
) -> tuple[JobPlan, str]:
    """Internal admission after authenticated transport; no invocation authority.

    The transport must independently supply the authenticated digest and
    establish the job-wide fence. This function must not be exposed as a
    caller-supplied digest + payload endpoint.
    """
    intent = parse_intent(raw, authenticated_sha256=authenticated_sha256)
    require(intent.purpose != "PLAN_PREINITIAL_PARITY", "RELEASE_JOB_PLAN_ONLY")
    catalogue = verified_catalogue(
        intent, reviewed_main=reviewed_main, reviewed_tree=reviewed_tree,
        git_bytes=git_bytes, verify_publication=verify_publication, current_main=current_main,
    )
    plan = compile_plan(intent, catalogue=catalogue, registered_components=registered_components)
    if admission_check is not None:
        admission_check(plan)
    require(current_main() == (reviewed_main, reviewed_tree), "RELEASE_JOB_ADMISSION_MAIN_MOVED")
    return plan, ledger.admit(plan, source=(reviewed_main, reviewed_tree))


def verified_read_only_plan(
    raw: bytes, *, authenticated_sha256: str, reviewed_main: str, reviewed_tree: str,
    git_bytes: Callable[..., bytes],
    verify_publication: Callable[[str], PublishedReleaseEvidence],
    current_main: Callable[[], tuple[str, str]],
    registered_components: frozenset[str],
    admission_check: Callable[[JobPlan], None],
) -> JobPlan:
    """Canary: verify the catalogue and proposed ordered scope, never admit a job."""
    intent = parse_intent(raw, authenticated_sha256=authenticated_sha256)
    require(intent.purpose == "PLAN_PREINITIAL_PARITY", "RELEASE_JOB_PLAN_ONLY")
    catalogue = verified_catalogue(
        intent, reviewed_main=reviewed_main, reviewed_tree=reviewed_tree,
        git_bytes=git_bytes, verify_publication=verify_publication, current_main=current_main,
    )
    plan = compile_plan(intent, catalogue=catalogue, registered_components=registered_components)
    admission_check(plan)
    require(current_main() == (reviewed_main, reviewed_tree), "RELEASE_JOB_ADMISSION_MAIN_MOVED")
    return plan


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


@dataclass(frozen=True, slots=True)
class StepRecord:
    ordinal: int
    reviewed_main: str
    request_sha256: str
    raw: bytes
    state: str
    receipt_sha256: str | None


class ReleaseJobLedger:
    """Job sequencing over the existing private OperationLedger database.

    The enclosing controller owns authenticated admission, immutable closure,
    actor/path and release-lock proofs. This journal neither opens a new
    transport nor executes commands. An unfinished intent remains unresolved
    across process loss; no repeat side effect is inferred from a missing reply.
    """

    def __init__(self, operations: OperationLedger) -> None:
        self.operations = operations

    @staticmethod
    def _schema(db: sqlite3.Connection) -> None:
        db.execute(
            "CREATE TABLE IF NOT EXISTS release_jobs ("
            "job_id TEXT PRIMARY KEY, plan_sha256 TEXT NOT NULL, "
            "plan BLOB NOT NULL, state TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS release_job_steps ("
            "job_id TEXT NOT NULL, ordinal INTEGER NOT NULL, "
            "reviewed_main TEXT NOT NULL, request_sha256 TEXT NOT NULL, "
            "raw BLOB NOT NULL, state TEXT NOT NULL, receipt_sha256 TEXT, "
            "PRIMARY KEY(job_id, ordinal))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS release_job_admissions ("
            "job_id TEXT PRIMARY KEY, reviewed_main TEXT NOT NULL, reviewed_tree TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS release_job_execution_recovery ("
            "job_id TEXT PRIMARY KEY, prior_main TEXT NOT NULL, prior_tree TEXT NOT NULL, "
            "execution_main TEXT NOT NULL, execution_tree TEXT NOT NULL, "
            "observation_ordinal INTEGER NOT NULL, observation_sha256 TEXT NOT NULL, "
            "descriptor_sha256 TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS release_job_observation_recovery ("
            "job_id TEXT PRIMARY KEY, previous_main TEXT NOT NULL, previous_tree TEXT NOT NULL, "
            "previous_descriptor_sha256 TEXT NOT NULL, execution_main TEXT NOT NULL, "
            "execution_tree TEXT NOT NULL, descriptor_sha256 TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS release_job_coherence_recovery ("
            "job_id TEXT PRIMARY KEY, previous_main TEXT NOT NULL, previous_tree TEXT NOT NULL, "
            "previous_descriptor_sha256 TEXT NOT NULL, execution_main TEXT NOT NULL, "
            "execution_tree TEXT NOT NULL, descriptor_sha256 TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS release_job_readonly_recovery ("
            "job_id TEXT PRIMARY KEY, previous_main TEXT NOT NULL, previous_tree TEXT NOT NULL, "
            "previous_descriptor_sha256 TEXT NOT NULL, execution_main TEXT NOT NULL, "
            "execution_tree TEXT NOT NULL, descriptor_sha256 TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS release_job_component_recovery ("
            "job_id TEXT NOT NULL, generation INTEGER NOT NULL, "
            "prior_main TEXT NOT NULL, prior_tree TEXT NOT NULL, "
            "execution_main TEXT NOT NULL, execution_tree TEXT NOT NULL, "
            "descriptor_sha256 TEXT NOT NULL, PRIMARY KEY(job_id, generation), "
            "UNIQUE(job_id, prior_main, prior_tree, execution_main, "
            "execution_tree, descriptor_sha256))"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS release_job_request_history "
            "ON release_job_steps(reviewed_main, request_sha256)"
        )

    @staticmethod
    def _plan(db: sqlite3.Connection, plan: JobPlan) -> str:
        row = db.execute(
            "SELECT plan_sha256,plan,state FROM release_jobs WHERE job_id=?",
            (plan.intent.request_sha256,),
        ).fetchone()
        require(row is not None, "RELEASE_JOB_NOT_ADMITTED")
        assert row is not None
        require(row[0] == plan.plan_sha256 and row[1] == canonical(plan.identity()),
                "RELEASE_JOB_PLAN_DRIFT")
        return str(row[2])

    @staticmethod
    def _steps(db: sqlite3.Connection, plan: JobPlan) -> tuple[StepRecord, ...]:
        rows = db.execute(
            "SELECT ordinal,reviewed_main,request_sha256,raw,state,receipt_sha256 "
            "FROM release_job_steps WHERE job_id=? ORDER BY ordinal",
            (plan.intent.request_sha256,),
        ).fetchall()
        records = tuple(StepRecord(*row) for row in rows)
        require(len(records) <= len(plan.steps)
                and all(record.ordinal == i and digest(record.raw) == record.request_sha256
                        and _hex(record.reviewed_main, _SHA)
                        for i, record in enumerate(records)), "RELEASE_JOB_HISTORY_DRIFT")
        return records

    def admit(self, plan: JobPlan, *, source: tuple[str, str] | None = None) -> str:
        """Persist an already authenticated, verified and derived plan exactly.

        Only one unfinished job is allowed on this existing serialized rail.
        Completed jobs are retained. Same identity is a status read, not a
        new execution permission. No financial or global deployment authority.
        """
        require(plan.intent.purpose != "PLAN_PREINITIAL_PARITY", "RELEASE_JOB_PLAN_ONLY")
        with self.operations._transaction() as db:
            self._schema(db)
            existing = db.execute(
                "SELECT state FROM release_jobs WHERE job_id=?",
                (plan.intent.request_sha256,),
            ).fetchone()
            if existing is not None:
                state = self._plan(db, plan)
                if source is not None:
                    self._source(db, plan)
                return state
            require(source is None or (len(source) == 2 and all(
                _hex(value, _SHA) for value in source
            )), "RELEASE_JOB_ADMISSION_SOURCE")
            other = db.execute(
                "SELECT job_id FROM release_jobs WHERE state NOT IN "
                "('COMPLETE','ROLLED_BACK','STOPPED') LIMIT 1",
            ).fetchone()
            require(other is None, "RELEASE_JOB_ACTIVE")
            require(bool(plan.steps), "RELEASE_JOB_EMPTY_PLAN")
            db.execute(
                "INSERT INTO release_jobs VALUES(?,?,?,?)",
                (plan.intent.request_sha256, plan.plan_sha256,
                 canonical(plan.identity()), "ADMITTED"),
            )
            if source is not None:
                db.execute("INSERT INTO release_job_admissions VALUES(?,?,?)",
                           (plan.intent.request_sha256, *source))
            return "ADMITTED"

    @staticmethod
    def _source(db: sqlite3.Connection, plan: JobPlan) -> tuple[str, str]:
        row = db.execute(
            "SELECT reviewed_main,reviewed_tree FROM release_job_admissions WHERE job_id=?",
            (plan.intent.request_sha256,),
        ).fetchone()
        require(row is not None and len(row) == 2
                and all(_hex(value, _SHA) for value in row), "RELEASE_JOB_ADMISSION_SOURCE")
        assert row is not None
        return str(row[0]), str(row[1])

    def pinned_source(self, plan: JobPlan) -> tuple[str, str]:
        with self.operations._transaction() as db:
            self._schema(db)
            self._plan(db, plan)
            return self._source(db, plan)

    @staticmethod
    def _initial_execution_recovery(
        db: sqlite3.Connection, plan: JobPlan,
    ) -> tuple[Any, ...] | None:
        row = db.execute(
            "SELECT prior_main,prior_tree,execution_main,execution_tree,"
            "observation_ordinal,observation_sha256,descriptor_sha256 "
            "FROM release_job_execution_recovery WHERE job_id=?",
            (plan.intent.request_sha256,),
        ).fetchone()
        return tuple(row) if row is not None else None

    @staticmethod
    def _observation_recovery(
        db: sqlite3.Connection, plan: JobPlan,
    ) -> tuple[Any, ...] | None:
        row = db.execute(
            "SELECT previous_main,previous_tree,previous_descriptor_sha256,"
            "execution_main,execution_tree,descriptor_sha256 "
            "FROM release_job_observation_recovery WHERE job_id=?",
            (plan.intent.request_sha256,),
        ).fetchone()
        return tuple(row) if row is not None else None

    @staticmethod
    def _coherence_recovery(
        db: sqlite3.Connection, plan: JobPlan,
    ) -> tuple[Any, ...] | None:
        row = db.execute(
            "SELECT previous_main,previous_tree,previous_descriptor_sha256,"
            "execution_main,execution_tree,descriptor_sha256 "
            "FROM release_job_coherence_recovery WHERE job_id=?",
            (plan.intent.request_sha256,),
        ).fetchone()
        return tuple(row) if row is not None else None

    @staticmethod
    def _readonly_recovery(
        db: sqlite3.Connection, plan: JobPlan,
    ) -> tuple[Any, ...] | None:
        row = db.execute(
            "SELECT previous_main,previous_tree,previous_descriptor_sha256,"
            "execution_main,execution_tree,descriptor_sha256 "
            "FROM release_job_readonly_recovery WHERE job_id=?",
            (plan.intent.request_sha256,),
        ).fetchone()
        return tuple(row) if row is not None else None

    @staticmethod
    def _component_recovery(
        db: sqlite3.Connection, plan: JobPlan,
    ) -> tuple[Any, ...] | None:
        row = db.execute(
            "SELECT prior_main,prior_tree,execution_main,execution_tree,descriptor_sha256 "
            "FROM release_job_component_recovery WHERE job_id=? "
            "ORDER BY generation DESC LIMIT 1",
            (plan.intent.request_sha256,),
        ).fetchone()
        return tuple(row) if row is not None else None

    @staticmethod
    def _execution_recovery(db: sqlite3.Connection, plan: JobPlan) -> tuple[Any, ...] | None:
        first = ReleaseJobLedger._initial_execution_recovery(db, plan)
        second = ReleaseJobLedger._observation_recovery(db, plan)
        third = ReleaseJobLedger._coherence_recovery(db, plan)
        fourth = ReleaseJobLedger._readonly_recovery(db, plan)
        if second is None:
            require(third is None and fourth is None, "RELEASE_JOB_RECOVERY_CHAIN")
            return first
        require(first is not None and second[:3] == (first[2], first[3], first[6])
                and all(_hex(x, _SHA) for x in second[3:5])
                and second[3] not in (first[0], first[2])
                and _hex(second[5], _DIGEST), "RELEASE_JOB_RECOVERY_CHAIN")
        assert first is not None
        if third is not None:
            require(third[:3] == (*second[3:5], second[5])
                    and all(_hex(x, _SHA) for x in third[3:5])
                    and third[3] not in (first[0], first[2], second[3])
                    and _hex(third[5], _DIGEST), "RELEASE_JOB_RECOVERY_CHAIN")
            if fourth is not None:
                require(fourth[:3] == (*third[3:5], third[5])
                        and all(_hex(x, _SHA) for x in fourth[3:5])
                        and fourth[3] not in (first[0], first[2], second[3], third[3])
                        and _hex(fourth[5], _DIGEST), "RELEASE_JOB_RECOVERY_CHAIN")
                return (*first[:2], *fourth[3:5], *first[4:6], fourth[5])
            return (*first[:2], *third[3:5], *first[4:6], third[5])
        require(fourth is None, "RELEASE_JOB_RECOVERY_CHAIN")
        return (*first[:2], *second[3:5], *first[4:6], second[5])

    def bind_observer_execution_recovery(
        self, plan: JobPlan, *, prior: tuple[str, str], execution: tuple[str, str],
        descriptor_sha256: str,
    ) -> None:
        """Record a verified execution generation without replacing the admission.

        Only the authenticated controller, after exact reviewed diff and installed
        seal verification, calls this. The sole old intent eligible for a new
        execution source is the pending read-only Observer observation.
        Original step bytes, receipt hashes and admission remain unchanged.
        """
        require(all(_hex(x, _SHA) for x in (*prior, *execution))
                and prior[0] != execution[0] and _hex(descriptor_sha256, _DIGEST),
                "RELEASE_JOB_RECOVERY_SOURCE")
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(self._source(db, plan) == prior
                    and plan.intent.purpose == "PREINITIAL_PARITY"
                    and len(records) >= 3 and len(plan.steps) == 7
                    and plan.steps[2].operation == "OBSERVE_PREINITIAL"
                    and plan.steps[2].component == "ENTRY_OBSERVER"
                    and all(r.state == "PREPARED" and r.reviewed_main == prior[0]
                            and _hex(r.receipt_sha256, _DIGEST) for r in records[:2])
                    and records[2].reviewed_main == prior[0],
                    "RELEASE_JOB_RECOVERY_SCOPE")
            self._validate_request(plan, 2, records[2].raw, records[:2])
            expected = (*prior, *execution, 2, records[2].request_sha256, descriptor_sha256)
            require(self._observation_recovery(db, plan) is None
                    and self._coherence_recovery(db, plan) is None
                    and self._readonly_recovery(db, plan) is None,
                    "RELEASE_JOB_RECOVERY_CHAIN")
            existing = self._initial_execution_recovery(db, plan)
            if existing is not None:
                require(existing == expected
                        and records[2].state in ("INTENT", "OBSERVED")
                        and all(r.reviewed_main == execution[0] for r in records[3:]),
                        "RELEASE_JOB_RECOVERY_DRIFT")
                return
            require(state == "RUNNING" and len(records) == 3
                    and records[2].state == "INTENT" and records[2].receipt_sha256 is None,
                    "RELEASE_JOB_RECOVERY_UNSAFE_INTENT")
            db.execute(
                "INSERT INTO release_job_execution_recovery VALUES(?,?,?,?,?,?,?,?)",
                (plan.intent.request_sha256, *expected),
            )

    def bind_observation_execution_recovery(
        self, plan: JobPlan, *, prior: tuple[str, str], previous: tuple[str, str],
        previous_descriptor_sha256: str, execution: tuple[str, str], descriptor_sha256: str,
    ) -> None:
        """Append reviewed execution provenance only for the old read-only intent."""
        require(all(_hex(x, _SHA) for x in (*prior, *previous, *execution))
                and len({prior[0], previous[0], execution[0]}) == 3
                and _hex(previous_descriptor_sha256, _DIGEST)
                and _hex(descriptor_sha256, _DIGEST), "RELEASE_JOB_RECOVERY_SOURCE")
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(self._source(db, plan) == prior
                    and plan.intent.purpose == "PREINITIAL_PARITY"
                    and len(plan.steps) == 7 and len(records) >= 3
                    and plan.steps[2].operation == "OBSERVE_PREINITIAL"
                    and plan.steps[2].component == "ENTRY_OBSERVER"
                    and all(r.state == "PREPARED" and r.reviewed_main == prior[0]
                            and _hex(r.receipt_sha256, _DIGEST) for r in records[:2])
                    and records[2].reviewed_main == prior[0], "RELEASE_JOB_RECOVERY_SCOPE")
            self._validate_request(plan, 2, records[2].raw, records[:2])
            first = self._initial_execution_recovery(db, plan)
            require(first == (*prior, *previous, 2, records[2].request_sha256,
                              previous_descriptor_sha256), "RELEASE_JOB_RECOVERY_CHAIN")
            expected = (*previous, previous_descriptor_sha256, *execution, descriptor_sha256)
            require(self._coherence_recovery(db, plan) is None
                    and self._readonly_recovery(db, plan) is None, "RELEASE_JOB_RECOVERY_CHAIN")
            existing = self._observation_recovery(db, plan)
            if existing is not None:
                require(existing == expected and records[2].state in ("INTENT", "OBSERVED")
                        and all(r.reviewed_main == execution[0] for r in records[3:]),
                        "RELEASE_JOB_RECOVERY_DRIFT")
                return
            require(state == "RUNNING" and len(records) == 3
                    and records[2].state == "INTENT" and records[2].receipt_sha256 is None,
                    "RELEASE_JOB_RECOVERY_UNSAFE_INTENT")
            db.execute("INSERT INTO release_job_observation_recovery VALUES(?,?,?,?,?,?,?)",
                       (plan.intent.request_sha256, *expected))

    def bind_coherence_execution_recovery(
        self, plan: JobPlan, *, prior: tuple[str, str], previous: tuple[str, str],
        previous_descriptor_sha256: str, execution: tuple[str, str], descriptor_sha256: str,
    ) -> None:
        """Preserve V2/V3 evidence; only the same read-only claim can advance."""
        require(all(_hex(x, _SHA) for x in (*prior, *previous, *execution))
                and len({prior[0], previous[0], execution[0]}) == 3
                and _hex(previous_descriptor_sha256, _DIGEST)
                and _hex(descriptor_sha256, _DIGEST), "RELEASE_JOB_RECOVERY_SOURCE")
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(self._source(db, plan) == prior
                    and plan.intent.purpose == "PREINITIAL_PARITY"
                    and len(plan.steps) == 7 and len(records) >= 3
                    and plan.steps[2].operation == "OBSERVE_PREINITIAL"
                    and plan.steps[2].component == "ENTRY_OBSERVER"
                    and all(r.state == "PREPARED" and r.reviewed_main == prior[0]
                            and _hex(r.receipt_sha256, _DIGEST) for r in records[:2])
                    and records[2].reviewed_main == prior[0], "RELEASE_JOB_RECOVERY_SCOPE")
            self._validate_request(plan, 2, records[2].raw, records[:2])
            second = self._observation_recovery(db, plan)
            require(second is not None and second[3:] == (*previous, previous_descriptor_sha256),
                    "RELEASE_JOB_RECOVERY_CHAIN")
            current = self._execution_recovery(db, plan)
            expected = (*previous, previous_descriptor_sha256, *execution, descriptor_sha256)
            existing = self._coherence_recovery(db, plan)
            if existing is not None:
                require(existing == expected
                        and current == (*prior, *execution, 2, records[2].request_sha256,
                                        descriptor_sha256)
                        and records[2].state in ("INTENT", "OBSERVED")
                        and all(r.reviewed_main == execution[0] for r in records[3:]),
                        "RELEASE_JOB_RECOVERY_DRIFT")
                return
            require(current == (*prior, *previous, 2, records[2].request_sha256,
                                previous_descriptor_sha256),
                    "RELEASE_JOB_RECOVERY_CHAIN")
            first = self._initial_execution_recovery(db, plan)
            assert first is not None
            require(execution[0] != first[2], "RELEASE_JOB_RECOVERY_CHAIN")
            require(state == "RUNNING" and len(records) == 3
                    and records[2].state == "INTENT" and records[2].receipt_sha256 is None,
                    "RELEASE_JOB_RECOVERY_UNSAFE_INTENT")
            db.execute("INSERT INTO release_job_coherence_recovery VALUES(?,?,?,?,?,?,?)",
                       (plan.intent.request_sha256, *expected))

    def bind_readonly_execution_recovery(
        self, plan: JobPlan, *, prior: tuple[str, str], previous: tuple[str, str],
        previous_descriptor_sha256: str, execution: tuple[str, str], descriptor_sha256: str,
    ) -> None:
        """Preserve V2/V3/V4 evidence; only the same read-only claim can advance."""
        require(all(_hex(x, _SHA) for x in (*prior, *previous, *execution))
                and len({prior[0], previous[0], execution[0]}) == 3
                and _hex(previous_descriptor_sha256, _DIGEST)
                and _hex(descriptor_sha256, _DIGEST), "RELEASE_JOB_RECOVERY_SOURCE")
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(self._source(db, plan) == prior
                    and plan.intent.purpose == "PREINITIAL_PARITY"
                    and len(plan.steps) == 7 and len(records) >= 3
                    and plan.steps[2].operation == "OBSERVE_PREINITIAL"
                    and plan.steps[2].component == "ENTRY_OBSERVER"
                    and all(r.state == "PREPARED" and r.reviewed_main == prior[0]
                            and _hex(r.receipt_sha256, _DIGEST) for r in records[:2])
                    and records[2].reviewed_main == prior[0], "RELEASE_JOB_RECOVERY_SCOPE")
            self._validate_request(plan, 2, records[2].raw, records[:2])
            third = self._coherence_recovery(db, plan)
            require(third is not None and third[3:] == (*previous, previous_descriptor_sha256),
                    "RELEASE_JOB_RECOVERY_CHAIN")
            current = self._execution_recovery(db, plan)
            expected = (*previous, previous_descriptor_sha256, *execution, descriptor_sha256)
            existing = self._readonly_recovery(db, plan)
            if existing is not None:
                require(existing == expected
                        and current == (*prior, *execution, 2, records[2].request_sha256,
                                        descriptor_sha256)
                        and records[2].state in ("INTENT", "OBSERVED")
                        and all(r.reviewed_main == execution[0] for r in records[3:]),
                        "RELEASE_JOB_RECOVERY_DRIFT")
                return
            require(current == (*prior, *previous, 2, records[2].request_sha256,
                                previous_descriptor_sha256),
                    "RELEASE_JOB_RECOVERY_CHAIN")
            first = self._initial_execution_recovery(db, plan)
            second = self._observation_recovery(db, plan)
            assert first is not None and second is not None
            require(execution[0] not in (first[2], second[3]), "RELEASE_JOB_RECOVERY_CHAIN")
            require(state == "RUNNING" and len(records) == 3
                    and records[2].state == "INTENT" and records[2].receipt_sha256 is None,
                    "RELEASE_JOB_RECOVERY_UNSAFE_INTENT")
            db.execute("INSERT INTO release_job_readonly_recovery VALUES(?,?,?,?,?,?,?)",
                       (plan.intent.request_sha256, *expected))

    def bind_component_execution_recovery(
        self, plan: JobPlan, *, prior: tuple[str, str], execution: tuple[str, str],
        descriptor_sha256: str,
    ) -> None:
        """Bind a verified management generation for component execution.

        The original admission and step receipts remain unchanged.  Only a
        later component step may use the verified execution generation, and a
        new generation is accepted after a durable completed-step boundary.
        """
        require(all(_hex(x, _SHA) for x in (*prior, *execution))
                and prior[0] != execution[0]
                and _hex(descriptor_sha256, _DIGEST), "RELEASE_JOB_RECOVERY_SOURCE")
        with self.operations._transaction() as db:
            self._schema(db)
            self._plan(db, plan)
            latest = self._component_recovery(db, plan)
            duplicate = db.execute(
                "SELECT 1 FROM release_job_component_recovery "
                "WHERE job_id=? AND prior_main=? AND prior_tree=? "
                "AND execution_main=? AND execution_tree=? AND descriptor_sha256=?",
                (plan.intent.request_sha256, *prior, *execution, descriptor_sha256),
            ).fetchone()
            if duplicate is not None:
                return
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(plan.intent.purpose in _COMPONENT_RECOVERY_PURPOSES
                    and state in ("ADMITTED", "RUNNING", "COMPLETE")
                    and all(record.state in ("PREPARED", "ACCEPTED", "OBSERVED")
                            for record in records), "RELEASE_JOB_RECOVERY_SCOPE")
            expected_prior = self._source(db, plan) if latest is None else latest[2:4]
            require(expected_prior == prior, "RELEASE_JOB_RECOVERY_CHAIN")
            reused = db.execute(
                "SELECT 1 FROM release_job_component_recovery "
                "WHERE job_id=? AND (prior_main=? OR execution_main=?)",
                (plan.intent.request_sha256, execution[0], execution[0]),
            ).fetchone()
            require(reused is None, "RELEASE_JOB_RECOVERY_CHAIN")
            generation = db.execute(
                "SELECT COALESCE(MAX(generation), -1) + 1 "
                "FROM release_job_component_recovery WHERE job_id=?",
                (plan.intent.request_sha256,),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO release_job_component_recovery VALUES(?,?,?,?,?,?,?)",
                (plan.intent.request_sha256, generation, *prior, *execution,
                 descriptor_sha256),
            )

    def component_execution_source(self, plan: JobPlan) -> tuple[str, str] | None:
        """Return the latest verified component execution source, if any."""
        with self.operations._transaction() as db:
            self._schema(db)
            self._plan(db, plan)
            recovery = self._component_recovery(db, plan)
            return None if recovery is None else (str(recovery[2]), str(recovery[3]))

    def known(self, job_id: str) -> bool:
        require(_hex(job_id, _DIGEST), "RELEASE_JOB_IDENTITY")
        with self.operations._transaction() as db:
            self._schema(db)
            return db.execute("SELECT 1 FROM release_jobs WHERE job_id=?",
                              (job_id,)).fetchone() is not None

    def snapshot(self, plan: JobPlan) -> tuple[str, tuple[StepRecord, ...]]:
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            if records and records[-1].state == "INTENT":
                # A live executor owns its in-flight claim; a returning
                # executor must reconcile. The journal alone cannot tell.
                state = "OUTCOME_UNPROVEN"
            return state, records

    @staticmethod
    def _prepare_ref(plan: JobPlan, record: StepRecord) -> dict[str, Any]:
        require(plan.steps[record.ordinal].operation == "PREPARE"
                and record.state == "PREPARED"
                and _hex(record.receipt_sha256, _DIGEST), "RELEASE_JOB_PREPARE_PROOF")
        artifact = next(item for item in plan.artifacts
                        if item.reference == plan.steps[record.ordinal].artifact)
        # An exact previously published preparation carries its original
        # artifact provenance even when the job executes newer controller code.
        refresh = artifact.component == "GATEWAY" and plan.intent.purpose == "PREINITIAL_PARITY"
        if refresh:
            template = artifact.preparation_template
            require(template is not None, "RELEASE_JOB_PREPARE_TEMPLATE")
            assert template is not None
            require(record.raw == derive_preparation_request(plan, artifact, template),
                    "RELEASE_JOB_PREPARE_PUBLICATION")
        else:
            require(record.request_sha256 == artifact.prepare_request_sha256,
                    "RELEASE_JOB_PREPARE_PUBLICATION")
        return {
            "component": artifact.component,
            "prepare_commit": record.reviewed_main if refresh else artifact.publication,
            "prepare_request_sha256": record.request_sha256,
            "prepare_receipt_sha256": record.receipt_sha256,
        }

    @classmethod
    def _validate_request(cls, plan: JobPlan, ordinal: int, raw: bytes,
                          records: tuple[StepRecord, ...]) -> None:
        step = plan.steps[ordinal]
        row = _read(raw)
        require(type(row.get("schema_version")) is int and row["schema_version"] == 6,
                "RELEASE_JOB_ADAPTER_SCHEMA")
        if step.operation == "PREPARE":
            item = next(a for a in plan.artifacts if a.reference == step.artifact)
            if item.component == "GATEWAY" and plan.intent.purpose == "PREINITIAL_PARITY":
                template = item.preparation_template
                require(template is not None, "RELEASE_JOB_PREPARE_TEMPLATE")
                assert template is not None
                expected = derive_preparation_request(plan, item, template)
                require(raw == expected, "RELEASE_JOB_PREPARE_IDENTITY")
            else:
                require(digest(raw) == item.prepare_request_sha256, "RELEASE_JOB_PREPARE_IDENTITY")
            require(row.get("operation") == "PREPARE_SEALED_SUCCESSOR"
                    and row.get("component") == item.component
                    and row.get("source_commit") == item.source_commit
                    and row.get("baseline_commit") == item.baseline_commit
                    and row.get("dependency_digest") == item.dependency_digest
                    and row.get("prior_manifest_sha256") == item.prior_manifest_sha256,
                    "RELEASE_JOB_PREPARE_IDENTITY")
            return
        expected = cls._dependent_request(plan, ordinal, records)
        reason = {
            "OBSERVE_FULL_SHADOW": "RELEASE_JOB_SHADOW_REQUEST",
            "OBSERVE_PREINITIAL": "RELEASE_JOB_OBSERVE_REQUEST",
            "ACTIVATE": "RELEASE_JOB_ACTIVATION_REQUEST",
        }[step.operation]
        require(row == expected, reason)

    @classmethod
    def _dependent_request(cls, plan: JobPlan, ordinal: int,
                           records: tuple[StepRecord, ...]) -> dict[str, Any]:
        step = plan.steps[ordinal]
        if step.operation == "OBSERVE_FULL_SHADOW":
            return {"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW"}
        require(step.operation in ("OBSERVE_PREINITIAL", "ACTIVATE"),
                "RELEASE_JOB_OPERATION")
        ref = cls._prepare_ref(plan, records[step.predecessors[0]])
        require(ref["component"] == step.component, "RELEASE_JOB_PREPARE_SCOPE")
        if step.operation == "OBSERVE_PREINITIAL":
            return {
                "schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW",
                "mode": "PREINITIAL_PREREQUISITE", "prepared": [ref],
            }
        expected: dict[str, Any] = {
            "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR", **ref,
        }
        if plan.intent.purpose == "PREINITIAL_PARITY":
            observation = records[step.predecessors[-1]]
            require(plan.steps[observation.ordinal].operation == "OBSERVE_PREINITIAL"
                    and plan.steps[observation.ordinal].component == step.component
                    and observation.state == "OBSERVED"
                    and _hex(observation.receipt_sha256, _DIGEST),
                    "RELEASE_JOB_OBSERVATION_PROOF")
            expected["preinitial_observation_sha256"] = observation.receipt_sha256
        return expected

    def next_request(self, plan: JobPlan, *,
                     published_preparation: Callable[[PublishedArtifact], bytes]) -> bytes | None:
        """Derive the next request without caller-supplied receipt references.

        The reader must supply the exact reviewed preparation bytes. No lock,
        authorization, dispatch or receipt validation is granted by derivation.
        Claim revalidates the durable history before any actuator invocation.
        An unresolved intent is never converted into a new request.
        """
        state, records = self.snapshot(plan)
        if state in ("COMPLETE", "ROLLED_BACK", "STOPPED"):
            return None
        require(state in ("ADMITTED", "RUNNING")
                and all(record.state in ("PREPARED", "ACCEPTED", "OBSERVED")
                        for record in records), "RELEASE_JOB_OUTCOME_RECONCILE")
        ordinal = len(records)
        require(ordinal < len(plan.steps), "RELEASE_JOB_NO_NEXT_STEP")
        step = plan.steps[ordinal]
        require(all(0 <= pred < ordinal for pred in step.predecessors),
                "RELEASE_JOB_PREDECESSORS")
        if step.operation == "PREPARE":
            item = next(a for a in plan.artifacts if a.reference == step.artifact)
            raw = derive_preparation_request(plan, item, published_preparation(item))
        else:
            raw = canonical(self._dependent_request(plan, ordinal, records))
        self._validate_request(plan, ordinal, raw, records)
        return raw

    def claim(self, plan: JobPlan, *, reviewed_main: str, raw: bytes,
              reuse_prepared: bool = False) -> StepRecord:
        """Persist exact step intent before invoking the existing actuator."""
        require(_hex(reviewed_main, _SHA), "RELEASE_JOB_REVIEWED_SOURCE")
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(state in ("ADMITTED", "RUNNING"), "RELEASE_JOB_TERMINAL")
            require(all(record.state in ("PREPARED", "ACCEPTED", "OBSERVED")
                        for record in records), "RELEASE_JOB_OUTCOME_RECONCILE")
            pin = db.execute(
                "SELECT reviewed_main FROM release_job_admissions WHERE job_id=?",
                (plan.intent.request_sha256,),
            ).fetchone()
            recovery = self._execution_recovery(db, plan)
            component_recovery = self._component_recovery(db, plan)
            expected_main = (
                component_recovery[2] if component_recovery is not None else
                recovery[2] if recovery is not None else
                (pin[0] if pin else None)
            )
            require(expected_main is None or expected_main == reviewed_main,
                    "RELEASE_JOB_PINNED_SOURCE")
            ordinal = len(records)
            require(ordinal < len(plan.steps), "RELEASE_JOB_NO_NEXT_STEP")
            require(all(0 <= pred < ordinal for pred in plan.steps[ordinal].predecessors),
                    "RELEASE_JOB_PREDECESSORS")
            self._validate_request(plan, ordinal, raw, records)
            record = StepRecord(ordinal, reviewed_main, digest(raw), raw, "INTENT", None)
            duplicates = db.execute(
                "SELECT raw,state FROM release_job_steps WHERE reviewed_main=? AND request_sha256=?",
                (reviewed_main, record.request_sha256),
            ).fetchall()
            # A read-only observation may be repeated by a different admitted
            # job. Mutating requests retain the existing replay fence.
            require(not reuse_prepared or plan.steps[ordinal].operation == "PREPARE",
                    "RELEASE_JOB_REUSE_SCOPE")
            if duplicates:
                observation = plan.steps[ordinal].operation in (
                    "OBSERVE_PREINITIAL", "OBSERVE_FULL_SHADOW",
                ) and all(old_raw == raw and old_state == "OBSERVED"
                          for old_raw, old_state in duplicates)
                reuse = reuse_prepared and all(old_raw == raw and old_state == "PREPARED"
                                              for old_raw, old_state in duplicates)
                require(observation or reuse, "RELEASE_JOB_REQUEST_ALREADY_JOURNALED")
            db.execute(
                "INSERT INTO release_job_steps VALUES(?,?,?,?,?,?,?)",
                (plan.intent.request_sha256, ordinal, reviewed_main,
                 record.request_sha256, raw, record.state, None),
            )
            db.execute("UPDATE release_jobs SET state='RUNNING' WHERE job_id=?",
                       (plan.intent.request_sha256,))
            return record

    def finish(self, plan: JobPlan, claim: StepRecord, *, adapter_result: str,
               receipt_sha256: str, protected_receipt_verified: bool) -> str:
        """Advance only an independently verified outcome for the same intent.

        Also used after process-loss reconciliation, with the exact retained
        claim and independently verified actual outcome; never dispatch here.
        """
        require(_hex(receipt_sha256, _DIGEST), "RELEASE_JOB_RECEIPT_IDENTITY")
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(state == "RUNNING" and bool(records) and records[-1] == claim
                    and claim.state == "INTENT", "RELEASE_JOB_INTENT_DRIFT")
            result = classify_adapter_result(
                plan.steps[claim.ordinal], adapter_result,
                protected_receipt_verified=protected_receipt_verified,
            )
            if result == "OBSERVED":
                duplicate = db.execute(
                    "SELECT 1 FROM release_job_steps WHERE reviewed_main=? "
                    "AND request_sha256=? AND receipt_sha256=?",
                    (claim.reviewed_main, claim.request_sha256, receipt_sha256),
                ).fetchone()
                require(duplicate is None, "RELEASE_JOB_OBSERVATION_RECEIPT_REPLAY")
            db.execute(
                "UPDATE release_job_steps SET state=?,receipt_sha256=? "
                "WHERE job_id=? AND ordinal=?",
                (result, receipt_sha256, plan.intent.request_sha256, claim.ordinal),
            )
            if result == "ROLLED_BACK":
                state = "ROLLED_BACK"
            elif len(records) == len(plan.steps):
                state = "COMPLETE"
            db.execute("UPDATE release_jobs SET state=? WHERE job_id=?",
                       (state, plan.intent.request_sha256))
            return state

    def unresolved_claim(self, plan: JobPlan, *, reviewed_main: str | None = None) -> StepRecord:
        """Return only the exact retained in-flight intent, never a new claim."""
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(state == "RUNNING" and bool(records)
                    and records[-1].state == "INTENT"
                    and all(r.state in ("PREPARED", "ACCEPTED", "OBSERVED")
                            for r in records[:-1]), "RELEASE_JOB_RECONCILE_INTENT")
            claim = records[-1]
            recovery = self._execution_recovery(db, plan)
            if reviewed_main is None:
                reviewed_main = claim.reviewed_main if recovery is None else recovery[2]
            if recovery is None:
                require(claim.reviewed_main == reviewed_main, "RELEASE_JOB_RECONCILE_INTENT")
            else:
                require(reviewed_main == recovery[2] and (
                    claim.reviewed_main == reviewed_main or (
                        claim.ordinal == recovery[4]
                        and claim.reviewed_main == recovery[0]
                        and claim.request_sha256 == recovery[5]
                        and plan.steps[claim.ordinal].operation == "OBSERVE_PREINITIAL"
                    )
                ), "RELEASE_JOB_RECONCILE_INTENT")
            self._validate_request(plan, claim.ordinal, claim.raw, records[:-1])
            return claim

    def unresolved_claim_exact(self, plan: JobPlan) -> StepRecord:
        """Reconcile using the reviewed_main retained by the durable claim."""
        with self.operations._transaction() as db:
            self._schema(db)
            state = self._plan(db, plan)
            records = self._steps(db, plan)
            require(state == "RUNNING" and bool(records)
                    and records[-1].state == "INTENT"
                    and all(r.state in ("PREPARED", "ACCEPTED", "OBSERVED")
                            for r in records[:-1]),
                    "RELEASE_JOB_EXACT_RECONCILE")
            claim = records[-1]
            require(self._execution_recovery(db, plan) is None,
                    "RELEASE_JOB_EXACT_RECONCILE_SCOPE")
            self._validate_request(plan, claim.ordinal, claim.raw, records[:-1])
            return claim

    def historical_request(self, reviewed_main: str, request_sha256: str) -> bytes | None:
        """Read exact operational intent, not fake a Git blob or accept its result.

        Historical adapters must still validate their existing journal/receipt
        and ancestry. Absence allows the separate legacy Git reader; mismatch
        or corruption is never silently substituted with another request.
        """
        require(_hex(reviewed_main, _SHA) and _hex(request_sha256, _DIGEST),
                "RELEASE_JOB_HISTORY_IDENTITY")
        with self.operations._transaction() as db:
            self._schema(db)
            rows = db.execute(
                "SELECT s.raw,j.plan_sha256,j.plan FROM release_job_steps s "
                "JOIN release_jobs j ON s.job_id=j.job_id "
                "WHERE s.reviewed_main=? AND s.request_sha256=?",
                (reviewed_main, request_sha256),
            ).fetchall()
            # The only execution alias is the unchanged read-only observation
            # retained from the old admitted source. This is operational history,
            # not a fabricated Git object or a replacement admission/receipt.
            aliases = db.execute(
                "SELECT r.prior_main,r.observation_ordinal,s.reviewed_main,s.ordinal,"
                "s.request_sha256,s.raw,j.plan_sha256,j.plan "
                "FROM release_job_execution_recovery r "
                "LEFT JOIN release_job_steps s ON s.job_id=r.job_id "
                "AND s.ordinal=r.observation_ordinal "
                "LEFT JOIN release_jobs j ON j.job_id=r.job_id "
                "WHERE r.execution_main=? AND r.observation_sha256=?",
                (reviewed_main, request_sha256),
            ).fetchall()
            aliases.extend(db.execute(
                "SELECT r.prior_main,r.observation_ordinal,s.reviewed_main,s.ordinal,"
                "s.request_sha256,s.raw,j.plan_sha256,j.plan "
                "FROM release_job_observation_recovery v "
                "JOIN release_job_execution_recovery r ON v.job_id=r.job_id "
                "AND v.previous_main=r.execution_main AND v.previous_tree=r.execution_tree "
                "AND v.previous_descriptor_sha256=r.descriptor_sha256 "
                "LEFT JOIN release_job_steps s ON s.job_id=r.job_id "
                "AND s.ordinal=r.observation_ordinal "
                "LEFT JOIN release_jobs j ON j.job_id=r.job_id "
                "WHERE v.execution_main=? AND r.observation_sha256=?",
                (reviewed_main, request_sha256),
            ).fetchall())
            aliases.extend(db.execute(
                "SELECT r.prior_main,r.observation_ordinal,s.reviewed_main,s.ordinal,"
                "s.request_sha256,s.raw,j.plan_sha256,j.plan "
                "FROM release_job_coherence_recovery w "
                "JOIN release_job_observation_recovery v ON w.job_id=v.job_id "
                "AND w.previous_main=v.execution_main AND w.previous_tree=v.execution_tree "
                "AND w.previous_descriptor_sha256=v.descriptor_sha256 "
                "JOIN release_job_execution_recovery r ON v.job_id=r.job_id "
                "AND v.previous_main=r.execution_main AND v.previous_tree=r.execution_tree "
                "AND v.previous_descriptor_sha256=r.descriptor_sha256 "
                "LEFT JOIN release_job_steps s ON s.job_id=r.job_id "
                "AND s.ordinal=r.observation_ordinal "
                "LEFT JOIN release_jobs j ON j.job_id=r.job_id "
                "WHERE w.execution_main=? AND r.observation_sha256=?",
                (reviewed_main, request_sha256),
            ).fetchall())
            aliases.extend(db.execute(
                "SELECT r.prior_main,r.observation_ordinal,s.reviewed_main,s.ordinal,"
                "s.request_sha256,s.raw,j.plan_sha256,j.plan "
                "FROM release_job_readonly_recovery x "
                "JOIN release_job_coherence_recovery w ON x.job_id=w.job_id "
                "AND x.previous_main=w.execution_main AND x.previous_tree=w.execution_tree "
                "AND x.previous_descriptor_sha256=w.descriptor_sha256 "
                "JOIN release_job_observation_recovery v ON w.job_id=v.job_id "
                "AND w.previous_main=v.execution_main AND w.previous_tree=v.execution_tree "
                "AND w.previous_descriptor_sha256=v.descriptor_sha256 "
                "JOIN release_job_execution_recovery r ON v.job_id=r.job_id "
                "AND v.previous_main=r.execution_main AND v.previous_tree=r.execution_tree "
                "AND v.previous_descriptor_sha256=r.descriptor_sha256 "
                "LEFT JOIN release_job_steps s ON s.job_id=r.job_id "
                "AND s.ordinal=r.observation_ordinal "
                "LEFT JOIN release_jobs j ON j.job_id=r.job_id "
                "WHERE x.execution_main=? AND r.observation_sha256=?",
                (reviewed_main, request_sha256),
            ).fetchall())
            for alias in aliases:
                require(alias[0] == alias[2] and alias[1] == alias[3] == 2
                        and alias[4] == request_sha256, "RELEASE_JOB_HISTORY_DRIFT")
                rows.append((alias[5], alias[6], alias[7]))
            if not rows:
                return None
            raw = rows[0][0]
            require(isinstance(raw, bytes) and digest(raw) == request_sha256
                    and all(row[0] == raw and isinstance(row[2], bytes)
                            and digest(row[2]) == row[1] for row in rows),
                    "RELEASE_JOB_HISTORY_DRIFT")
            return bytes(raw)


def execute_admitted_job(
    plan: JobPlan, ledger: ReleaseJobLedger, *,
    execute_step: Callable[[int, JobStep], None],
    source_check: Callable[[], None],
) -> str:
    """Execute one finite admitted plan; the isolated adapter owns each claim.

    Do not infer outcome from the worker exit code, retry, skip a predecessor,
    or dispatch a retained unresolved intent. The controller owns the
    invocation fence and actual physical adapter/source gates.
    """
    for _ in range(len(plan.steps) + 1):
        before, records = ledger.snapshot(plan)
        if before in ("COMPLETE", "ROLLED_BACK", "STOPPED"):
            return before
        require(before in ("ADMITTED", "RUNNING") and len(records) < len(plan.steps)
                and all(r.state in ("PREPARED", "OBSERVED", "ACCEPTED") for r in records),
                "RELEASE_JOB_OUTCOME_RECONCILE")
        ordinal = len(records)
        source_check()
        execute_step(ordinal, plan.steps[ordinal])
        after, updated = ledger.snapshot(plan)
        require(len(updated) == ordinal + 1 and updated[:ordinal] == records
                and updated[-1].ordinal == ordinal
                and updated[-1].receipt_sha256 is not None
                and updated[-1].state in ("PREPARED", "OBSERVED", "ACCEPTED", "ROLLED_BACK")
                and after in ("RUNNING", "COMPLETE", "ROLLED_BACK"),
                "RELEASE_JOB_WORKER_OUTCOME_UNPROVEN")
    raise JobDenied("RELEASE_JOB_SEQUENCE_BOUNDS")


# Reserve rather than truncate mandatory component acceptance/rollback.
# Observer/Private/Exit may use two 3300-second verification windows,
# startup and bounded subprocess/DB readbacks. The other owners retain
# their individual adapter gates. This is a scheduling admission budget,
# not a declaration that an unmeasured physical transition is safe.
JOB_UNIT_BUDGET_SECONDS = 21600
_JOB_RESERVE_SECONDS = 600


def job_remaining_budget(plan: JobPlan, ordinal: int) -> int:
    require(type(ordinal) is int and 0 <= ordinal <= len(plan.steps),
            "RELEASE_JOB_BUDGET_ORDINAL")
    reserved = _JOB_RESERVE_SECONDS
    for step in plan.steps[ordinal:]:
        if step.operation == "PREPARE":
            reserved += 900
        elif step.operation in ("OBSERVE_PREINITIAL", "OBSERVE_FULL_SHADOW"):
            reserved += 1800
        elif step.operation == "ACTIVATE":
            reserved += (9000 if step.component in ("ENTRY_OBSERVER", "PRIVATE_RUNTIME", "EXIT")
                         else 1800)
        else:
            raise JobDenied("RELEASE_JOB_BUDGET_OPERATION")
    return reserved


def verify_job_budget(plan: JobPlan, ordinal: int, *, remaining_seconds: int) -> None:
    require(type(remaining_seconds) is int
            and job_remaining_budget(plan, ordinal) <= remaining_seconds <= JOB_UNIT_BUDGET_SECONDS,
            "RELEASE_JOB_INSUFFICIENT_AGGREGATE_BUDGET")

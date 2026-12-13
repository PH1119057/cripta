"""Pure RC2/RC3 contract tests; no service, GitHub or database mutation."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "operations/infrastructure/component_release_job.py"
spec = importlib.util.spec_from_file_location("component_release_job", MODULE)
job = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = job
spec.loader.exec_module(job)

OWNERS = frozenset({
    "MARKET_SOURCE", "ENTRY_OBSERVER", "EXIT", "GATEWAY", "PRIVATE_RUNTIME",
    "BYBIT_LATENCY", "HEALTH_MONITOR", "DISPATCHER_CONTEXT_CORRELATOR",
    "M3_TRADE_ANALYST", "SAFETY_OBSERVER", "SHADOW_COMMAND_WORKER",
    "OPPORTUNITY_TRACKER", "ACCOUNT_POSITION_SUB", "POSITION_SUPERVISOR",
    "DISPATCHER_V2", "UNIVERSAL_EXIT_SHADOW", "LIFECYCLE_SUPERVISOR",
    "ACCOUNT_LIFECYCLE_SUB", "ENTRY_MAIN", "ENTRY_SUB",
    "RUNTIME_RECOVERY_SUPERVISOR", "JOB_INTAKE", "JOB_RUNNER",
})


def artifact(owner):
    return job.PublishedArtifact("a" * 40, "b" * 64, owner, "c" * 40, "d" * 40,
                                 "e" * 64, "f" * 64)


def intent(artifacts, purpose="DEPLOY_COMPONENTS"):
    raw = job.canonical({"schema_version": 1, "purpose": purpose,
                         "artifacts": [a.reference for a in artifacts]})
    return job.parse_intent(raw, authenticated_sha256=job.digest(raw))


def plan(artifacts, purpose="DEPLOY_COMPONENTS"):
    return job.compile_plan(intent(artifacts, purpose),
                            catalogue={a.reference: a for a in artifacts},
                            registered_components=OWNERS)


@pytest.mark.parametrize("owner", sorted(OWNERS))
def test_generic_plan_for_every_registered_owner(owner):
    result = plan([artifact(owner)])
    assert len(result.steps) == 2
    assert [s.operation for s in result.steps] == ["PREPARE", "ACTIVATE"]
    assert result.steps[1].predecessors == (0,)
    assert result.steps[1].component == owner


def test_preinitial_plan_derives_fresh_observation_after_first_cutover():
    result = plan([artifact("ENTRY_OBSERVER"), artifact("GATEWAY")], "PREINITIAL_PARITY")
    assert [s.operation for s in result.steps] == [
        "PREPARE", "PREPARE", "OBSERVE_PREINITIAL", "ACTIVATE",
        "OBSERVE_PREINITIAL", "ACTIVATE", "OBSERVE_FULL_SHADOW",
    ]
    assert result.steps[4].predecessors == (1, 3)
    assert result.steps[5].predecessors == (1, 4)
    assert result.steps[6].predecessors == (5,)
    assert result.plan_sha256 == job.digest(job.canonical(result.identity()))


def test_prepare_only_cannot_activate():
    result = plan([artifact("ENTRY_OBSERVER"), artifact("GATEWAY")], "PREPARE_COMPONENTS")
    assert all(step.operation == "PREPARE" for step in result.steps)


def test_wrong_preinitial_order_and_scope_block():
    with pytest.raises(job.JobDenied, match="PREINITIAL_SCOPE"):
        plan([artifact("GATEWAY"), artifact("ENTRY_OBSERVER")], "PREINITIAL_PARITY")
    with pytest.raises(job.JobDenied, match="PREINITIAL_SCOPE"):
        plan([artifact("EXIT"), artifact("GATEWAY")], "PREINITIAL_PARITY")


def test_unpublished_and_wrong_owner_cannot_be_selected():
    a = artifact("ENTRY_OBSERVER")
    i = intent([a])
    with pytest.raises(job.JobDenied, match="NOT_PUBLISHED"):
        job.compile_plan(i, catalogue={}, registered_components=OWNERS)
    with pytest.raises(job.JobDenied, match="ARTIFACT_SCOPE"):
        job.compile_plan(i, catalogue={a.reference: artifact("GATEWAY")},
                         registered_components=OWNERS)
    with pytest.raises(job.JobDenied, match="ARTIFACT_SCOPE"):
        job.compile_plan(i, catalogue={a.reference: a}, registered_components=frozenset())


def test_duplicate_owner_different_artifacts_block():
    a = artifact("EXIT")
    b = job.PublishedArtifact("a" * 40, "1" * 64, "EXIT", "c" * 40, "d" * 40,
                              "e" * 64, "f" * 64)
    with pytest.raises(job.JobDenied, match="DUPLICATE_OWNER"):
        plan([a, b])


@pytest.mark.parametrize("extra", [
    {"shell": "anything"}, {"path": "/tmp/file"}, {"unit": "other.service"},
    {"source_commit": "f" * 40}, {"steps": []}, {"arm": True},
    {"sql": "SELECT 1"}, {"artifact": "f" * 64},
])
def test_intent_forbids_arbitrary_scope(extra):
    raw = job.canonical({"schema_version": 1, "purpose": "DEPLOY_COMPONENTS",
                         "artifacts": ["a" * 64], **extra})
    with pytest.raises(job.JobDenied, match="JOB_FIELDS"):
        job.parse_intent(raw, authenticated_sha256=job.digest(raw))


def test_invocation_digest_and_duplicate_json_fields():
    raw = json.dumps({"schema_version": 1, "purpose": "DEPLOY_COMPONENTS",
                      "artifacts": ["a" * 64]}).encode()
    with pytest.raises(job.JobDenied, match="INVOCATION_DIGEST"):
        job.parse_intent(raw, authenticated_sha256="0" * 64)
    raw = raw.replace(b'"schema_version": 1', b'"schema_version": 1, "schema_version": 1')
    with pytest.raises(job.JobDenied, match="DUPLICATE_FIELD"):
        job.parse_intent(raw, authenticated_sha256=job.digest(raw))


def test_result_mapping_never_confuses_prepare_with_activation_or_rollback():
    prep, activate = plan([artifact("EXIT")]).steps
    deferred = "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    assert job.classify_adapter_result(prep, deferred, protected_receipt_verified=True) == "PREPARED"
    with pytest.raises(job.JobDenied, match="ACTIVATION_RESULT"):
        job.classify_adapter_result(activate, deferred, protected_receipt_verified=True)
    with pytest.raises(job.JobDenied, match="RECEIPT_NOT_VERIFIED"):
        job.classify_adapter_result(activate, "COMPONENT_RUNTIME_ACCEPTED",
                                    protected_receipt_verified=False)
    assert job.classify_adapter_result(
        activate, "COMPONENT_GENERATION_ROLLED_BACK", protected_receipt_verified=True,
    ) == "ROLLED_BACK"


def test_full_shadow_needs_actual_28_lane_receipt():
    final = plan([artifact("ENTRY_OBSERVER"), artifact("GATEWAY")],
                 "PREINITIAL_PARITY").steps[-1]
    with pytest.raises(job.JobDenied, match="SHADOW_RESULT"):
        job.classify_adapter_result(final, "COMPONENT_STATUS_OBSERVED",
                                    protected_receipt_verified=True)
    assert job.classify_adapter_result(
        final, "SHADOW_PARITY_VERIFIED_28_OF_28", protected_receipt_verified=True,
    ) == "OBSERVED"

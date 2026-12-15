"""Pure RC2/RC3 contract tests; no service, GitHub or database mutation."""
import importlib.util
import json
import sys
from dataclasses import replace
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
    assert job.classify_adapter_result(
        prep, deferred, protected_receipt_verified=True,
    ) == "PREPARED"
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


@pytest.fixture
def operations(tmp_path):
    path = MODULE.with_name("release_controller_github.py")
    module_spec = importlib.util.spec_from_file_location("release_controller_github", path)
    github = importlib.util.module_from_spec(module_spec)
    sys.modules[module_spec.name] = github
    module_spec.loader.exec_module(github)
    return github.OperationLedger(tmp_path / "operations.sqlite3")


def package(owner, source_commit="c" * 40):
    raw = job.canonical({
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": owner, "source_commit": source_commit, "baseline_commit": "d" * 40,
        "dependency_digest": "e" * 64, "prior_manifest_sha256": "f" * 64,
    })
    item = job.PublishedArtifact(
        "a" * 40, job.digest(raw), owner, source_commit, "d" * 40, "e" * 64, "f" * 64,
        preparation_template=raw,
    )
    return item, raw


def accepted_preparation(ledger, p, raw):
    claim = ledger.claim(p, reviewed_main="a" * 40, raw=raw)
    ledger.finish(
        p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
        receipt_sha256="1" * 64, protected_receipt_verified=True,
    )
    return claim


def activation(claim, owner="EXIT"):
    return job.canonical({
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR", "component": owner,
        "prepare_commit": claim.reviewed_main, "prepare_request_sha256": claim.request_sha256,
        "prepare_receipt_sha256": "1" * 64,
    })


def test_job_journal_resume_reconciles_same_intent(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    assert ledger.admit(p) == "ADMITTED"
    claim = ledger.claim(p, reviewed_main="a" * 40, raw=raw)
    restarted = job.ReleaseJobLedger(operations)
    assert restarted.snapshot(p) == ("OUTCOME_UNPROVEN", (claim,))
    with pytest.raises(job.JobDenied, match="OUTCOME_RECONCILE"):
        restarted.claim(p, reviewed_main="a" * 40, raw=raw)
    assert restarted.historical_request("a" * 40, claim.request_sha256) == raw
    with pytest.raises(job.JobDenied, match="RECEIPT_NOT_VERIFIED"):
        restarted.finish(
            p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
            receipt_sha256="1" * 64, protected_receipt_verified=False,
        )
    assert restarted.finish(
        p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
        receipt_sha256="1" * 64, protected_receipt_verified=True,
    ) == "RUNNING"
    assert restarted.snapshot(p)[1][0].state == "PREPARED"
    next_claim = restarted.claim(p, reviewed_main="a" * 40, raw=activation(claim))
    assert next_claim.request_sha256 != claim.request_sha256
    assert restarted.historical_request("a" * 40, next_claim.request_sha256) == next_claim.raw
    assert restarted.finish(
        p, next_claim, adapter_result="COMPONENT_RUNTIME_ACCEPTED",
        receipt_sha256="2" * 64, protected_receipt_verified=True,
    ) == "COMPLETE"
    assert restarted.admit(p) == "COMPLETE"
    with pytest.raises(job.JobDenied, match="JOB_TERMINAL"):
        restarted.claim(p, reviewed_main="a" * 40, raw=raw)


def test_component_execution_recovery_preserves_admission_and_claim_identity(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    prior = ("a" * 40, "b" * 40)
    execution = ("c" * 40, "d" * 40)
    ledger.admit(p, source=prior)
    ledger.bind_component_execution_recovery(
        p, prior=prior, execution=execution, descriptor_sha256="e" * 64,
    )
    assert ledger.pinned_source(p) == prior
    assert ledger.component_execution_source(p) == execution
    with pytest.raises(job.JobDenied, match="PINNED_SOURCE"):
        ledger.claim(p, reviewed_main=prior[0], raw=raw)
    claim = ledger.claim(p, reviewed_main=execution[0], raw=raw)
    assert claim.reviewed_main == execution[0]
    ledger.finish(
        p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
        receipt_sha256="1" * 64, protected_receipt_verified=True,
    )
    next_execution = ("f" * 40, "0" * 40)
    ledger.bind_component_execution_recovery(
        p, prior=execution, execution=next_execution, descriptor_sha256="2" * 64,
    )
    assert ledger.component_execution_source(p) == next_execution
    with pytest.raises(job.JobDenied, match="RECOVERY_CHAIN"):
        ledger.bind_component_execution_recovery(
            p, prior=next_execution, execution=execution, descriptor_sha256="3" * 64,
        )


def test_component_execution_recovery_rejects_unresolved_claim(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    prior = ("a" * 40, "b" * 40)
    execution = ("c" * 40, "d" * 40)
    ledger.admit(p, source=prior)
    claim = ledger.claim(p, reviewed_main=prior[0], raw=raw)
    with pytest.raises(job.JobDenied, match="RECOVERY_SCOPE"):
        ledger.bind_component_execution_recovery(
            p, prior=prior, execution=execution, descriptor_sha256="e" * 64,
        )
    assert ledger.snapshot(p)[1] == (claim,)


def test_component_execution_recovery_retry_is_idempotent_after_lost_response(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    prior = ("a" * 40, "b" * 40)
    execution = ("c" * 40, "d" * 40)
    ledger.admit(p, source=prior)
    ledger.bind_component_execution_recovery(
        p, prior=prior, execution=execution, descriptor_sha256="e" * 64,
    )
    # The response to the durable bind is lost before the worker starts. A
    # retry must recognize the exact row before checking the now-advanced
    # expected prior, and must not create a second generation.
    ledger.bind_component_execution_recovery(
        p, prior=prior, execution=execution, descriptor_sha256="e" * 64,
    )
    claim = ledger.claim(p, reviewed_main=execution[0], raw=raw)
    assert ledger.snapshot(p)[1] == (claim,)
    with operations._transaction() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM release_job_component_recovery WHERE job_id=?",
            (p.intent.request_sha256,),
        ).fetchone()[0] == 1
    assert ledger.finish(
        p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
        receipt_sha256="1" * 64, protected_receipt_verified=True,
    ) == "RUNNING"


def test_component_execution_recovery_can_bind_after_terminal_receipt(operations):
    """A lost bind response is repairable without reopening the terminal job."""
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    prior = ("a" * 40, "b" * 40)
    execution = ("c" * 40, "d" * 40)
    ledger.admit(p, source=prior)
    claim = accepted_preparation(ledger, p, raw)
    activation_claim = ledger.claim(
        p, reviewed_main=prior[0], raw=activation(claim),
    )
    assert ledger.finish(
        p, activation_claim, adapter_result="COMPONENT_RUNTIME_ACCEPTED",
        receipt_sha256="1" * 64, protected_receipt_verified=True,
    ) == "COMPLETE"

    ledger.bind_component_execution_recovery(
        p, prior=prior, execution=execution, descriptor_sha256="e" * 64,
    )
    ledger.bind_component_execution_recovery(
        p, prior=prior, execution=execution, descriptor_sha256="e" * 64,
    )
    assert ledger.snapshot(p)[0] == "COMPLETE"
    assert ledger.component_execution_source(p) == execution
    with operations._transaction() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM release_job_component_recovery WHERE job_id=?",
            (p.intent.request_sha256,),
        ).fetchone()[0] == 1


def test_component_execution_recovery_coexists_with_operational_rollback(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    prior = ("a" * 40, "b" * 40)
    execution = ("c" * 40, "d" * 40)
    ledger.admit(p, source=prior)
    ledger.bind_component_execution_recovery(
        p, prior=prior, execution=execution, descriptor_sha256="e" * 64,
    )
    prepared = ledger.claim(p, reviewed_main=execution[0], raw=raw)
    ledger.finish(
        p, prepared, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
        receipt_sha256="1" * 64, protected_receipt_verified=True,
    )
    activated = ledger.claim(
        p, reviewed_main=execution[0],
        raw=ledger.next_request(p, published_preparation=lambda _: raw),
    )
    assert ledger.finish(
        p, activated, adapter_result="COMPONENT_GENERATION_ROLLED_BACK",
        receipt_sha256="2" * 64, protected_receipt_verified=True,
    ) == "ROLLED_BACK"
    with operations._transaction() as db:
        tables = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'",
            ).fetchall()
        }
        assert {"operations", "attempts", "release_jobs", "release_job_steps",
                "release_job_component_recovery"} <= tables
        assert db.execute(
            "SELECT generation,prior_main,execution_main FROM "
            "release_job_component_recovery WHERE job_id=?",
            (p.intent.request_sha256,),
        ).fetchone() == (0, prior[0], execution[0])
    assert ledger.admit(p) == "ROLLED_BACK"


def test_job_journal_rejects_forged_receipt_and_second_job(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    ledger.admit(p)
    with pytest.raises(job.JobDenied, match="JOB_ACTIVE"):
        ledger.admit(plan([package("MARKET_SOURCE")[0]]))
    claim = accepted_preparation(ledger, p, raw)
    row = json.loads(activation(claim))
    row["prepare_receipt_sha256"] = "3" * 64
    with pytest.raises(job.JobDenied, match="ACTIVATION_REQUEST"):
        ledger.claim(p, reviewed_main="a" * 40, raw=job.canonical(row))
    assert ledger.snapshot(p)[1][-1].state == "PREPARED"


def test_job_journal_rollback_not_complete(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    ledger.admit(p)
    prep = accepted_preparation(ledger, p, raw)
    claim = ledger.claim(p, reviewed_main="a" * 40, raw=activation(prep))
    assert ledger.finish(
        p, claim, adapter_result="COMPONENT_GENERATION_ROLLED_BACK",
        receipt_sha256="2" * 64, protected_receipt_verified=True,
    ) == "ROLLED_BACK"
    assert ledger.admit(p) == "ROLLED_BACK"


def test_job_journal_requires_exact_published_preparation(operations):
    item, raw = package("GATEWAY")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    ledger.admit(p)
    row = json.loads(raw)
    row["source_commit"] = "9" * 40
    with pytest.raises(job.JobDenied, match="PREPARE_IDENTITY"):
        ledger.claim(p, reviewed_main="a" * 40, raw=job.canonical(row))
    assert ledger.snapshot(p) == ("ADMITTED", ())


def test_derive_entire_preinitial_sequence_from_durable_receipts(operations):
    packages = [package("ENTRY_OBSERVER"), package("GATEWAY")]
    p = plan([a for a, _ in packages], "PREINITIAL_PARITY")
    by_ref = {a.reference: raw for a, raw in packages}
    reads = []

    def read(a):
        reads.append(a.reference)
        return by_ref[a.reference]

    ledger = job.ReleaseJobLedger(operations)
    ledger.admit(p)
    claims = []
    results = {
        "PREPARE": "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
        "ACTIVATE": "COMPONENT_RUNTIME_ACCEPTED",
        "OBSERVE_PREINITIAL": "PREINITIAL_EVIDENCE_OBSERVED",
        "OBSERVE_FULL_SHADOW": "SHADOW_PARITY_VERIFIED_28_OF_28",
    }
    for i, step in enumerate(p.steps):
        # Reopen each time: all receipt references come from durable history.
        ledger = job.ReleaseJobLedger(operations)
        raw = ledger.next_request(p, published_preparation=read)
        claim = ledger.claim(p, reviewed_main="a" * 40, raw=raw)
        claims.append(claim)
        with pytest.raises(job.JobDenied, match="OUTCOME_RECONCILE"):
            ledger.next_request(p, published_preparation=read)
        ledger.finish(
            p, claim, adapter_result=results[step.operation],
            receipt_sha256=str(i + 1) * 64, protected_receipt_verified=True,
        )
    assert ledger.snapshot(p)[0] == "COMPLETE"
    assert ledger.next_request(p, published_preparation=read) is None
    assert reads == [a.reference for a, _ in packages]
    for obs, activate, prep in [(2, 3, 0), (4, 5, 1)]:
        observed = json.loads(claims[obs].raw)
        activated = json.loads(claims[activate].raw)
        ref = observed["prepared"][0]
        assert ref["prepare_request_sha256"] == claims[prep].request_sha256
        assert ref["prepare_receipt_sha256"] == str(prep + 1) * 64
        assert activated["preinitial_observation_sha256"] == str(obs + 1) * 64
        assert all(activated[key] == value for key, value in ref.items())
    assert json.loads(claims[-1].raw) == {
        "schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW",
    }


def test_derive_rejects_changed_publication_without_claim(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    ledger.admit(p)
    changed = json.loads(raw)
    changed["baseline_commit"] = "9" * 40
    with pytest.raises(job.JobDenied, match="PREPARE_IDENTITY"):
        ledger.next_request(p, published_preparation=lambda _: job.canonical(changed))
    assert ledger.snapshot(p) == ("ADMITTED", ())


def test_new_job_can_observe_same_shadow_request_but_not_reuse_receipt(operations):
    ledger = job.ReleaseJobLedger(operations)
    full_claims = []
    for run, source_commit in enumerate(("c" * 40, "9" * 40)):
        packages = [package(owner, source_commit) for owner in ("ENTRY_OBSERVER", "GATEWAY")]
        p = plan([item for item, _ in packages], "PREINITIAL_PARITY")
        raw_by_ref = {item.reference: raw for item, raw in packages}
        assert ledger.admit(p) == "ADMITTED"
        results = {
            "PREPARE": "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
            "ACTIVATE": "COMPONENT_RUNTIME_ACCEPTED",
            "OBSERVE_PREINITIAL": "PREINITIAL_EVIDENCE_OBSERVED",
            "OBSERVE_FULL_SHADOW": "SHADOW_PARITY_VERIFIED_28_OF_28",
        }
        for i, step in enumerate(p.steps):
            raw = ledger.next_request(
                p, published_preparation=lambda item, refs=raw_by_ref: refs[item.reference],
            )
            claim = ledger.claim(p, reviewed_main="a" * 40, raw=raw)
            receipt = f"{run * 10 + i + 1:064x}"
            if step.operation == "OBSERVE_FULL_SHADOW":
                full_claims.append(claim)
                if run:
                    with pytest.raises(job.JobDenied, match="OBSERVATION_RECEIPT_REPLAY"):
                        ledger.finish(
                            p, claim, adapter_result=results[step.operation],
                            receipt_sha256=f"{7:064x}", protected_receipt_verified=True,
                        )
                    assert ledger.snapshot(p)[0] == "OUTCOME_UNPROVEN"
            ledger.finish(
                p, claim, adapter_result=results[step.operation],
                receipt_sha256=receipt, protected_receipt_verified=True,
            )
        assert ledger.snapshot(p)[0] == "COMPLETE"
    assert full_claims[0].request_sha256 == full_claims[1].request_sha256
    assert ledger.historical_request("a" * 40, full_claims[0].request_sha256) == full_claims[0].raw


def test_repeat_mutating_request_still_blocked_across_jobs(operations):
    item, raw = package("EXIT")
    ledger = job.ReleaseJobLedger(operations)
    p = plan([item], "PREPARE_COMPONENTS")
    ledger.admit(p)
    accepted_preparation(ledger, p, raw)
    assert ledger.snapshot(p)[0] == "COMPLETE"
    second = plan([item])
    ledger.admit(second)
    with pytest.raises(job.JobDenied, match="REQUEST_ALREADY_JOURNALED"):
        ledger.claim(second, reviewed_main="a" * 40, raw=raw)
    assert ledger.snapshot(second) == ("ADMITTED", ())


def test_verified_catalogue_and_admission_bind_historical_review(operations):
    from types import SimpleNamespace

    item, prepared = package("EXIT")
    legacy_reference = "1" * 64
    item = replace(item, legacy_references=(legacy_reference,))
    main, tree, prior_tree = "7" * 40, "8" * 40, "9" * 40
    entry = {"status": "APPROVED", "artifact": {
        **item.identity(), "legacy_references": [legacy_reference],
    }}
    content = {"schema_version": 1, "artifacts": [entry]}
    req = job.canonical({"schema_version": 1, "purpose": "PREPARE_COMPONENTS",
                         "artifacts": [legacy_reference]})
    calls = []

    def github(commit):
        calls.append(commit)
        return SimpleNamespace(
            publication_commit=commit, publication_tree=tree if commit == main else prior_tree,
            reviewed_main=main, reviewed_main_tree=tree,
            required_checks={"scope": "success", "quality": "success"}, main_quality_run_id=1,
        )

    def git(*args):
        if args[0] == "ls-tree":
            return ("100644 blob " + "b" * 40 + "\t" + args[-1] + "\n").encode()
        if args == ("show", main + ":" + job._CATALOGUE_PATH):
            return job.canonical(content)
        if args == ("show", item.publication + ":" + job._PREPARATION_PATH):
            return prepared
        if args[0] == "rev-parse":
            return (tree if args[1] == main + "^{tree}" else prior_tree).encode()
        raise AssertionError(args)

    ledger = job.ReleaseJobLedger(operations)
    args = dict(authenticated_sha256=job.digest(req), reviewed_main=main, reviewed_tree=tree,
                git_bytes=git, verify_publication=github, current_main=lambda: (main, tree),
                registered_components=OWNERS, ledger=ledger)
    entry["status"] = "REVOKED"
    with pytest.raises(job.JobDenied, match="ARTIFACT_REVOKED"):
        job.admit_verified_job(req, **args)
    entry["status"] = "APPROVED"
    with pytest.raises(job.JobDenied, match="INVOCATION_DIGEST"):
        job.admit_verified_job(req, **{**args, "authenticated_sha256": "0" * 64})
    calls.clear()
    admitted, status = job.admit_verified_job(req, **args)
    assert status == "ADMITTED"
    assert calls == [main, item.publication]
    assert admitted.artifacts == (item,)
    assert ledger.next_request(
        admitted, published_preparation=lambda a: job.read_published_preparation(a, git_bytes=git),
    ) == prepared
    changed = json.loads(prepared)
    changed["source_commit"] = "6" * 40
    prepared = job.canonical(changed)
    with pytest.raises(job.JobDenied, match="CATALOGUE_PREPARATION"):
        job.admit_verified_job(req, **args)
    assert ledger.snapshot(admitted) == ("ADMITTED", ())


def test_published_preparation_rejects_catalogue_digest_drift():
    item, prepared = package("EXIT")

    def git(*args):
        if args[0] == "ls-tree":
            return ("100644 blob " + "b" * 40 + "\t" + args[-1] + "\n").encode()
        assert args == ("show", item.publication + ":" + job._PREPARATION_PATH)
        return prepared

    drifted = replace(item, prepare_request_sha256="0" * 64, preparation_template=None)
    with pytest.raises(job.JobDenied, match="CATALOGUE_PREPARATION"):
        job.read_published_preparation(drifted, git_bytes=git)


def test_controller_executes_one_finite_sequence_and_stops_on_unproven_worker(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    assert not ledger.known(p.intent.request_sha256)
    ledger.admit(p)
    assert ledger.known(p.intent.request_sha256)
    calls = []
    def execute(i, step):
        calls.append(i)
        current = ledger.next_request(p, published_preparation=lambda _: raw)
        claim = ledger.claim(p, reviewed_main="a"*40, raw=current)
        if step.operation == "PREPARE":
            ledger.finish(p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                          receipt_sha256="1"*64, protected_receipt_verified=True)
        # Activation loses its response after durable intent.
    with pytest.raises(job.JobDenied, match="WORKER_OUTCOME_UNPROVEN"):
        job.execute_admitted_job(p, ledger, execute_step=execute, source_check=lambda: None)
    assert calls == [0, 1]
    with pytest.raises(job.JobDenied, match="OUTCOME_RECONCILE"):
        job.execute_admitted_job(p, ledger, execute_step=execute, source_check=lambda: None)
    assert calls == [0, 1]
    _, records = ledger.snapshot(p)
    ledger.finish(p, records[-1], adapter_result="COMPONENT_GENERATION_ROLLED_BACK",
                  receipt_sha256="2"*64, protected_receipt_verified=True)
    assert job.execute_admitted_job(
        p, ledger, execute_step=execute, source_check=lambda: None,
    ) == "ROLLED_BACK"
    assert calls == [0, 1]


def test_historical_artifact_preparation_ref_is_independent_of_controller_main(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    ledger.admit(p)
    claim = ledger.claim(p, reviewed_main="7" * 40, raw=raw)
    ledger.finish(p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                  receipt_sha256="1" * 64, protected_receipt_verified=True)
    activation_raw = ledger.next_request(p, published_preparation=lambda _: raw)
    assert json.loads(activation_raw)["prepare_commit"] == item.publication
    assert ledger.historical_request("7" * 40, claim.request_sha256) == raw


def test_aggregate_budget_preserves_observer_rollback_reserve():
    p = plan([artifact("ENTRY_OBSERVER"), artifact("GATEWAY")], "PREINITIAL_PARITY")
    assert job.job_remaining_budget(p, 0) == 18600
    job.verify_job_budget(p, 0, remaining_seconds=21600)
    with pytest.raises(job.JobDenied, match="INSUFFICIENT_AGGREGATE_BUDGET"):
        job.verify_job_budget(p, 0, remaining_seconds=5400)
    with pytest.raises(job.JobDenied, match="INSUFFICIENT_AGGREGATE_BUDGET"):
        job.verify_job_budget(p, 3, remaining_seconds=9000)
    assert job.job_remaining_budget(p, len(p.steps)) == 600


def test_job_admission_pins_original_tree_across_reopen(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    original = ("7" * 40, "8" * 40)
    assert ledger.admit(p, source=original) == "ADMITTED"
    reopened = job.ReleaseJobLedger(operations)
    assert reopened.pinned_source(p) == original
    assert reopened.admit(p, source=("9" * 40, "a" * 40)) == "ADMITTED"
    assert reopened.pinned_source(p) == original
    with pytest.raises(job.JobDenied, match="PINNED_SOURCE"):
        reopened.claim(p, reviewed_main="9" * 40, raw=raw)
    assert reopened.claim(p, reviewed_main=original[0], raw=raw).state == "INTENT"


def test_reconciliation_reads_retained_intent_without_creating_second_claim(operations):
    item, raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    ledger.admit(p, source=("7"*40, "8"*40))
    with pytest.raises(job.JobDenied, match="RECONCILE_INTENT"):
        ledger.unresolved_claim(p, reviewed_main="7"*40)
    claim = ledger.claim(p, reviewed_main="7"*40, raw=raw)
    assert ledger.unresolved_claim(p, reviewed_main="7"*40) == claim
    with pytest.raises(job.JobDenied, match="RECONCILE_INTENT"):
        ledger.unresolved_claim(p, reviewed_main="9"*40)
    assert ledger.snapshot(p) == ("OUTCOME_UNPROVEN", (claim,))
    ledger.finish(p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                  receipt_sha256="1"*64, protected_receipt_verified=True)
    with pytest.raises(job.JobDenied, match="RECONCILE_INTENT"):
        ledger.unresolved_claim(p, reviewed_main="7"*40)


def test_component_activation_receipt_finishes_and_resume_is_idempotent(operations):
    """Cover recovery binding through protected activation receipt and resume."""
    item, prepared_raw = package("EXIT")
    p = plan([item])
    ledger = job.ReleaseJobLedger(operations)
    prior = ("a" * 40, "b" * 40)
    execution = ("c" * 40, "d" * 40)
    ledger.admit(p, source=prior)
    ledger.bind_component_execution_recovery(
        p, prior=prior, execution=execution, descriptor_sha256="e" * 64,
    )

    prepared = ledger.claim(p, reviewed_main=execution[0], raw=prepared_raw)
    prepared_receipt = job.canonical({
        "schema_version": 1, "state": "SEALED_SUCCESSOR_PREPARED",
        "request_sha256": prepared.request_sha256,
        "component": "EXIT", "runtime_behavior_verified": False,
        "activation_authority": False, "db_scope": "NONE",
    })
    ledger.finish(
        p, prepared, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
        receipt_sha256=job.digest(prepared_receipt), protected_receipt_verified=True,
    )

    activation_raw = ledger.next_request(p, published_preparation=lambda _: prepared_raw)
    activation_claim = ledger.claim(
        p, reviewed_main=execution[0], raw=activation_raw,
    )
    protected_terminal = job.canonical({
        "schema_version": 1, "phase": "COMPONENT_RUNTIME_ACCEPTED",
        "request_sha256": activation_claim.request_sha256,
        "reviewed_main": execution[0], "source_commit": item.source_commit,
        "dependency_digest": item.dependency_digest, "runtime_behavior_verified": True,
        "db_scope": "NONE", "rollback_verified": True,
    })
    assert ledger.finish(
        p, activation_claim, adapter_result="COMPONENT_RUNTIME_ACCEPTED",
        receipt_sha256=job.digest(protected_terminal), protected_receipt_verified=True,
    ) == "COMPLETE"

    assert job.execute_admitted_job(
        p, ledger, execute_step=lambda *_: pytest.fail("resume repeated activation"),
        source_check=lambda: None,
    ) == "COMPLETE"
    state, records = ledger.snapshot(p)
    assert state == "COMPLETE" and [record.state for record in records] == [
        "PREPARED", "ACCEPTED",
    ]
    assert ledger.component_execution_source(p) == execution


def test_preparation_reuse_claim_never_reauthorizes_prior_mutation(operations):
    item, raw = package("EXIT")
    ledger = job.ReleaseJobLedger(operations)
    prepare = plan([item], "PREPARE_COMPONENTS")
    deploy = plan([item], "DEPLOY_COMPONENTS")
    ledger.admit(prepare)
    first = ledger.claim(prepare, reviewed_main="7"*40, raw=raw)
    ledger.finish(prepare, first, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                  receipt_sha256="1"*64, protected_receipt_verified=True)
    ledger.admit(deploy)
    with pytest.raises(job.JobDenied, match="REQUEST_ALREADY_JOURNALED"):
        ledger.claim(deploy, reviewed_main="7"*40, raw=raw)
    second = ledger.claim(deploy, reviewed_main="7"*40, raw=raw, reuse_prepared=True)
    ledger.finish(deploy, second, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                  receipt_sha256="1"*64, protected_receipt_verified=True)
    next_raw = ledger.next_request(deploy, published_preparation=lambda _: raw)
    with pytest.raises(job.JobDenied, match="REUSE_SCOPE"):
        ledger.claim(deploy, reviewed_main="7"*40, raw=next_raw, reuse_prepared=True)


def test_gateway_refresh_changes_only_nonce_and_is_reproducible(operations):
    observer, observer_raw = package("ENTRY_OBSERVER")
    gateway, gateway_raw = package("GATEWAY")
    p = plan([observer, gateway], "PREINITIAL_PARITY")
    ledger = job.ReleaseJobLedger(operations)
    pin = "7"*40
    ledger.admit(p, source=(pin, "8"*40))
    raw_by_ref = {observer.reference: observer_raw, gateway.reference: gateway_raw}
    first = ledger.claim(p, reviewed_main=pin, raw=observer_raw)
    ledger.finish(p, first, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                  receipt_sha256="1"*64, protected_receipt_verified=True)
    fresh = ledger.next_request(p, published_preparation=lambda a: raw_by_ref[a.reference])
    row = json.loads(fresh)
    assert row.pop("preparation_nonce") == job.digest(job.canonical(
        ["GATEWAY_PREINITIAL_REFRESH_V1", p.intent.request_sha256, gateway.reference],
    ))
    assert row == json.loads(gateway_raw)
    assert fresh == job.derive_preparation_request(p, gateway, gateway_raw)
    with pytest.raises(job.JobDenied, match="PREPARE_IDENTITY"):
        ledger.claim(p, reviewed_main=pin, raw=gateway_raw)
    changed = json.loads(fresh)
    changed["baseline_commit"] = "9"*40
    with pytest.raises(job.JobDenied, match="PREPARE_IDENTITY"):
        ledger.claim(p, reviewed_main=pin, raw=job.canonical(changed))
    claim = ledger.claim(p, reviewed_main=pin, raw=fresh)
    ledger.finish(p, claim, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                  receipt_sha256="2"*64, protected_receipt_verified=True)
    assert ledger._prepare_ref(p, claim.__class__(
        claim.ordinal, claim.reviewed_main, claim.request_sha256, claim.raw, "PREPARED", "2"*64,
    ))["prepare_commit"] == pin
    assert ledger.historical_request(pin, claim.request_sha256) == fresh


def test_plan_canary_derives_scope_but_cannot_admit_or_dispatch(operations):
    items = [artifact("ENTRY_OBSERVER"), artifact("GATEWAY")]
    p = plan(items, "PLAN_PREINITIAL_PARITY")
    assert p.steps == plan(items, "PREINITIAL_PARITY").steps
    ledger = job.ReleaseJobLedger(operations)
    with pytest.raises(job.JobDenied, match="PLAN_ONLY"):
        ledger.admit(p)
    assert not ledger.known(p.intent.request_sha256)
    raw = job.canonical({"schema_version": 1, "purpose": "PLAN_PREINITIAL_PARITY",
                         "artifacts": [a.reference for a in items]})
    with pytest.raises(job.JobDenied, match="PLAN_ONLY"):
        job.admit_verified_job(
            raw, authenticated_sha256=job.digest(raw), reviewed_main="a"*40,
            reviewed_tree="b"*40, git_bytes=None, verify_publication=None,
            current_main=None, registered_components=OWNERS, ledger=ledger,
        )

def _pending_observer_observation(operations):
    observer, a = package("ENTRY_OBSERVER")
    gateway, b = package("GATEWAY")
    p = plan([observer, gateway], "PREINITIAL_PARITY")
    ledger = job.ReleaseJobLedger(operations)
    ledger.admit(p, source=("a"*40, "b"*40))
    for raw in (a, job.derive_preparation_request(p, gateway, b)):
        accepted_preparation(ledger, p, raw)
    claim = ledger.claim(
        p, reviewed_main="a"*40,
        raw=ledger.next_request(p, published_preparation=lambda _: b"forbidden"),
    )
    return ledger, p, claim


def test_observer_execution_recovery_preserves_original_plan_and_claim(operations):
    ledger, p, claim = _pending_observer_observation(operations)
    before = ledger.snapshot(p)
    kwargs = dict(prior=("a"*40, "b"*40), execution=("c"*40, "d"*40),
                  descriptor_sha256="e"*64)
    ledger.bind_observer_execution_recovery(p, **kwargs)
    assert ledger.snapshot(p) == before
    assert ledger.pinned_source(p) == kwargs["prior"]
    assert ledger.unresolved_claim(p, reviewed_main="c"*40) == claim
    assert ledger.historical_request("a"*40, claim.request_sha256) == claim.raw
    assert ledger.historical_request("c"*40, claim.request_sha256) == claim.raw
    ledger.finish(p, claim, adapter_result="PREINITIAL_EVIDENCE_OBSERVED",
                  receipt_sha256="2"*64, protected_receipt_verified=True)
    raw = ledger.next_request(p, published_preparation=lambda _: b"forbidden")
    with pytest.raises(job.JobDenied, match="PINNED_SOURCE"):
        ledger.claim(p, reviewed_main="a"*40, raw=raw)
    activation = ledger.claim(p, reviewed_main="c"*40, raw=raw)
    ledger.bind_observer_execution_recovery(p, **kwargs)
    assert ledger.unresolved_claim(p, reviewed_main="c"*40) == activation
    with pytest.raises(job.JobDenied, match="RECOVERY_DRIFT"):
        ledger.bind_observer_execution_recovery(p, **{**kwargs, "descriptor_sha256": "f"*64})
    assert ledger.snapshot(p)[1][:2] == before[1][:2]


def test_observer_execution_recovery_cannot_rebind_unknown_activation(operations):
    ledger, p, claim = _pending_observer_observation(operations)
    ledger.finish(p, claim, adapter_result="PREINITIAL_EVIDENCE_OBSERVED",
                  receipt_sha256="2"*64, protected_receipt_verified=True)
    raw = ledger.next_request(p, published_preparation=lambda _: b"forbidden")
    ledger.claim(p, reviewed_main="a"*40, raw=raw)
    before = ledger.snapshot(p)
    with pytest.raises(job.JobDenied, match="RECOVERY_UNSAFE_INTENT"):
        ledger.bind_observer_execution_recovery(
            p, prior=("a"*40, "b"*40), execution=("c"*40, "d"*40), descriptor_sha256="e"*64,
        )
    assert ledger.snapshot(p) == before

def test_second_reviewed_observation_generation_preserves_both_provenances(operations):
    ledger, p, claim = _pending_observer_observation(operations)
    prior, previous, execution = ("a"*40, "b"*40), ("c"*40, "d"*40), ("e"*40, "f"*40)
    ledger.bind_observer_execution_recovery(p, prior=prior, execution=previous,
                                            descriptor_sha256="1"*64)
    before = ledger.snapshot(p)
    kwargs = dict(prior=prior, previous=previous, previous_descriptor_sha256="1"*64,
                  execution=execution, descriptor_sha256="2"*64)
    with pytest.raises(job.JobDenied, match="RECOVERY_CHAIN"):
        ledger.bind_observation_execution_recovery(
            p, **{**kwargs, "previous_descriptor_sha256": "3"*64},
        )
    ledger.bind_observation_execution_recovery(p, **kwargs)
    assert ledger.snapshot(p) == before and ledger.pinned_source(p) == prior
    for source in (prior, previous, execution):
        assert ledger.historical_request(source[0], claim.request_sha256) == claim.raw
    assert ledger.unresolved_claim(p, reviewed_main=execution[0]) == claim
    with pytest.raises(job.JobDenied, match="RECONCILE_INTENT"):
        ledger.unresolved_claim(p, reviewed_main=previous[0])
    with operations._transaction() as db:
        assert ledger._initial_execution_recovery(db, p)[2:4] == previous
        assert ledger._observation_recovery(db, p)[3:5] == execution
    ledger.finish(p, claim, adapter_result="PREINITIAL_EVIDENCE_OBSERVED",
                  receipt_sha256="3"*64, protected_receipt_verified=True)
    raw = ledger.next_request(p, published_preparation=lambda _: b"forbidden")
    with pytest.raises(job.JobDenied, match="PINNED_SOURCE"):
        ledger.claim(p, reviewed_main=previous[0], raw=raw)
    activation = ledger.claim(p, reviewed_main=execution[0], raw=raw)
    ledger.bind_observation_execution_recovery(p, **kwargs)
    assert ledger.unresolved_claim(p, reviewed_main=execution[0]) == activation
    assert ledger.snapshot(p)[1][:2] == before[1][:2]


def test_second_reviewed_generation_never_rebinds_pending_activation(operations):
    ledger, p, claim = _pending_observer_observation(operations)
    prior, previous, execution = ("a"*40, "b"*40), ("c"*40, "d"*40), ("e"*40, "f"*40)
    ledger.bind_observer_execution_recovery(p, prior=prior, execution=previous,
                                            descriptor_sha256="1"*64)
    ledger.finish(p, claim, adapter_result="PREINITIAL_EVIDENCE_OBSERVED",
                  receipt_sha256="3"*64, protected_receipt_verified=True)
    ledger.claim(p, reviewed_main=previous[0],
                 raw=ledger.next_request(p, published_preparation=lambda _: b"forbidden"))
    before = ledger.snapshot(p)
    with pytest.raises(job.JobDenied, match="RECOVERY_UNSAFE_INTENT"):
        ledger.bind_observation_execution_recovery(
            p, prior=prior, previous=previous, previous_descriptor_sha256="1"*64,
            execution=execution, descriptor_sha256="2"*64,
        )
    assert ledger.snapshot(p) == before

def _third_observation_generation(operations):
    ledger, p, claim = _pending_observer_observation(operations)
    prior, first = ("a"*40, "b"*40), ("c"*40, "d"*40)
    second, third = ("e"*40, "f"*40), ("1"*40, "2"*40)
    ledger.bind_observer_execution_recovery(p, prior=prior, execution=first,
                                            descriptor_sha256="1"*64)
    ledger.bind_observation_execution_recovery(
        p, prior=prior, previous=first, previous_descriptor_sha256="1"*64,
        execution=second, descriptor_sha256="2"*64,
    )
    return ledger, p, claim, prior, first, second, third


def test_coherence_repair_preserves_v2_v3_and_original_claim(operations):
    ledger, p, claim, prior, first, second, third = _third_observation_generation(operations)
    before = ledger.snapshot(p)
    kwargs = dict(prior=prior, previous=second, previous_descriptor_sha256="2"*64,
                  execution=third, descriptor_sha256="3"*64)
    with pytest.raises(job.JobDenied, match="RECOVERY_CHAIN"):
        ledger.bind_coherence_execution_recovery(
            p, **{**kwargs, "previous_descriptor_sha256": "4"*64},
        )
    with pytest.raises(job.JobDenied, match="RECOVERY_CHAIN"):
        ledger.bind_coherence_execution_recovery(p, **{**kwargs, "execution": first})
    ledger.bind_coherence_execution_recovery(p, **kwargs)
    assert ledger.snapshot(p) == before and ledger.pinned_source(p) == prior
    for source in (prior, first, second, third):
        assert ledger.historical_request(source[0], claim.request_sha256) == claim.raw
    assert ledger.unresolved_claim(p, reviewed_main=third[0]) == claim
    with pytest.raises(job.JobDenied, match="RECONCILE_INTENT"):
        ledger.unresolved_claim(p, reviewed_main=second[0])
    with operations._transaction() as db:
        assert ledger._initial_execution_recovery(db, p)[2:4] == first
        assert ledger._observation_recovery(db, p)[3:5] == second
        assert ledger._coherence_recovery(db, p)[3:5] == third
    ledger.finish(p, claim, adapter_result="PREINITIAL_EVIDENCE_OBSERVED",
                  receipt_sha256="5"*64, protected_receipt_verified=True)
    raw = ledger.next_request(p, published_preparation=lambda _: b"forbidden")
    with pytest.raises(job.JobDenied, match="PINNED_SOURCE"):
        ledger.claim(p, reviewed_main=second[0], raw=raw)
    activation = ledger.claim(p, reviewed_main=third[0], raw=raw)
    ledger.bind_coherence_execution_recovery(p, **kwargs)
    assert ledger.unresolved_claim(p, reviewed_main=third[0]) == activation
    assert ledger.snapshot(p)[1][:2] == before[1][:2]
    with pytest.raises(job.JobDenied, match="RECOVERY_DRIFT"):
        ledger.bind_coherence_execution_recovery(
            p, **{**kwargs, "descriptor_sha256": "4"*64},
        )


def test_coherence_repair_cannot_rebind_pending_activation(operations):
    ledger, p, claim, prior, _, second, third = _third_observation_generation(operations)
    ledger.finish(p, claim, adapter_result="PREINITIAL_EVIDENCE_OBSERVED",
                  receipt_sha256="5"*64, protected_receipt_verified=True)
    ledger.claim(p, reviewed_main=second[0],
                 raw=ledger.next_request(p, published_preparation=lambda _: b"forbidden"))
    before = ledger.snapshot(p)
    with pytest.raises(job.JobDenied, match="RECOVERY_UNSAFE_INTENT"):
        ledger.bind_coherence_execution_recovery(
            p, prior=prior, previous=second, previous_descriptor_sha256="2"*64,
            execution=third, descriptor_sha256="3"*64,
        )
    assert ledger.snapshot(p) == before



def _fourth_observation_generation(operations):
    ledger, p, claim, prior, first, second, third = _third_observation_generation(operations)
    ledger.bind_coherence_execution_recovery(
        p, prior=prior, previous=second, previous_descriptor_sha256="2"*64,
        execution=third, descriptor_sha256="3"*64,
    )
    return ledger, p, claim, prior, first, second, third, ("3"*40, "4"*40)


def test_readonly_snapshot_repair_preserves_all_prior_provenance(operations):
    ledger, p, claim, prior, first, second, third, fourth = _fourth_observation_generation(
        operations,
    )
    before = ledger.snapshot(p)
    kwargs = dict(prior=prior, previous=third, previous_descriptor_sha256="3"*64,
                  execution=fourth, descriptor_sha256="4"*64)
    with pytest.raises(job.JobDenied, match="RECOVERY_CHAIN"):
        ledger.bind_readonly_execution_recovery(
            p, **{**kwargs, "previous_descriptor_sha256": "5"*64},
        )
    with pytest.raises(job.JobDenied, match="RECOVERY_CHAIN"):
        ledger.bind_readonly_execution_recovery(p, **{**kwargs, "execution": first})
    ledger.bind_readonly_execution_recovery(p, **kwargs)
    assert ledger.snapshot(p) == before and ledger.pinned_source(p) == prior
    for source in (prior, first, second, third, fourth):
        assert ledger.historical_request(source[0], claim.request_sha256) == claim.raw
    assert ledger.unresolved_claim(p, reviewed_main=fourth[0]) == claim
    with pytest.raises(job.JobDenied, match="RECONCILE_INTENT"):
        ledger.unresolved_claim(p, reviewed_main=third[0])
    with operations._transaction() as db:
        assert ledger._initial_execution_recovery(db, p)[2:4] == first
        assert ledger._observation_recovery(db, p)[3:5] == second
        assert ledger._coherence_recovery(db, p)[3:5] == third
        assert ledger._readonly_recovery(db, p)[3:5] == fourth
    ledger.finish(p, claim, adapter_result="PREINITIAL_EVIDENCE_OBSERVED",
                  receipt_sha256="5"*64, protected_receipt_verified=True)
    raw = ledger.next_request(p, published_preparation=lambda _: b"forbidden")
    with pytest.raises(job.JobDenied, match="PINNED_SOURCE"):
        ledger.claim(p, reviewed_main=third[0], raw=raw)
    activation = ledger.claim(p, reviewed_main=fourth[0], raw=raw)
    ledger.bind_readonly_execution_recovery(p, **kwargs)
    assert ledger.unresolved_claim(p, reviewed_main=fourth[0]) == activation
    assert ledger.snapshot(p)[1][:2] == before[1][:2]
    with pytest.raises(job.JobDenied, match="RECOVERY_DRIFT"):
        ledger.bind_readonly_execution_recovery(
            p, **{**kwargs, "descriptor_sha256": "6"*64},
        )


def test_readonly_snapshot_repair_cannot_rebind_pending_activation(operations):
    ledger, p, claim, prior, _, _, third, fourth = _fourth_observation_generation(operations)
    ledger.finish(p, claim, adapter_result="PREINITIAL_EVIDENCE_OBSERVED",
                  receipt_sha256="5"*64, protected_receipt_verified=True)
    ledger.claim(p, reviewed_main=third[0],
                 raw=ledger.next_request(p, published_preparation=lambda _: b"forbidden"))
    before = ledger.snapshot(p)
    with pytest.raises(job.JobDenied, match="RECOVERY_UNSAFE_INTENT"):
        ledger.bind_readonly_execution_recovery(
            p, prior=prior, previous=third, previous_descriptor_sha256="3"*64,
            execution=fourth, descriptor_sha256="4"*64,
        )
    assert ledger.snapshot(p) == before

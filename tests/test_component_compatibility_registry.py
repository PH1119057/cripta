"""Directed resolver regression; synthetic contracts, never runtime claims."""
from __future__ import annotations

import copy
import unittest
from dataclasses import asdict, replace

from bybit_workbench.component_compatibility_registry import (
    ActiveSelection,
    ComponentRelease,
    ContractRange,
    ContractVersion,
    ProvidedContract,
    RegistryIdentityError,
    RequiredContract,
    ResolutionState,
    resolve_receipt_input,
    resolve_required_inputs,
)

GEN = "g1"
V1 = ContractVersion.parse("1.0.0")
V2 = ContractVersion.parse("2.0.0")
V3 = ContractVersion.parse("3.0.0")


def release(component, revision="a"):
    return ComponentRelease(component, component + revision, revision*40,
                            revision*64, revision*64)


def selection(row, generation=GEN):
    return ActiveSelection(generation, row, generation, row)


class DirectedCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.consumer = release("consumer")
        self.provider = release("provider")
        self.req = RequiredContract(
            self.consumer.component_id, self.consumer.release_id, "input",
            self.provider.component_id, "facts", ContractRange(V1, V2), "1"*64,
        )
        self.provision = ProvidedContract(
            self.provider.component_id, self.provider.release_id, "facts", V1, "1"*64,
        )
        self.selected = [selection(self.consumer), selection(self.provider)]

    def resolve(self, *, requirements=None, selected=None, provided=None, consumer=None):
        return resolve_required_inputs(
            generation_id=GEN, consumer=consumer or self.consumer,
            requirements=[self.req] if requirements is None else requirements,
            selected=self.selected if selected is None else selected,
            provided=[self.provision] if provided is None else provided,
        )

    def test_implementation_only_provider_change(self):
        old = self.resolve()[0]
        new = release("provider", "b")
        observed = self.resolve(
            selected=[selection(self.consumer), selection(new)],
            provided=[replace(self.provision, release_id=new.release_id)],
        )[0]
        self.assertEqual(old.state, ResolutionState.COMPATIBLE)
        self.assertEqual(observed.state, old.state)
        self.assertEqual(observed.provider, new)

    def test_expansion_with_old_and_new_consumer(self):
        second = release("other")
        req2 = replace(self.req, component_id=second.component_id,
                       release_id=second.release_id, versions=ContractRange(V2, V3),
                       schema_behavior_digest="2"*64)
        provides = [self.provision, replace(self.provision, version=V2,
                                            schema_behavior_digest="2"*64)]
        selections = [*self.selected, selection(second)]
        for consumer, version in ((self.consumer, V1), (second, V2)):
            result = self.resolve(consumer=consumer, requirements=[self.req, req2],
                                  selected=selections, provided=provides)[0]
            self.assertEqual(result.state, ResolutionState.COMPATIBLE)
            self.assertEqual(result.provider_contract.version, version)

    def test_unrelated_rows_and_downstream_do_not_affect_provider(self):
        base = self.resolve()
        foreign = release("unrelated")
        downstream = release("downstream")
        bad = ActiveSelection("old", downstream, None, None)
        foreign_req = replace(self.req, component_id=downstream.component_id,
                              release_id=downstream.release_id,
                              provider_component_id=self.consumer.component_id)
        foreign_provision = replace(self.provision, component_id=foreign.component_id,
                                    release_id=foreign.release_id)
        self.assertEqual(self.resolve(
            selected=[*self.selected, bad], requirements=[self.req, foreign_req],
            provided=[self.provision, foreign_provision],
        ), base)
        self.assertEqual(self.resolve(
            consumer=self.provider, requirements=[self.req, foreign_req],
            selected=[*self.selected, bad],
        ), ())

    def test_breaking_provider_blocks_only_its_dependent_input(self):
        independent = release("independent")
        req2 = replace(self.req, requirement_id="other-input",
                       provider_component_id=independent.component_id)
        provision2 = replace(self.provision, component_id=independent.component_id,
                             release_id=independent.release_id)
        result = self.resolve(
            requirements=[req2, self.req], selected=[*self.selected, selection(independent)],
            provided=[replace(self.provision, version=V2), provision2],
        )
        self.assertEqual([r.state for r in result], [
            ResolutionState.BLOCKED_INPUT_CONTRACT, ResolutionState.COMPATIBLE,
        ])
        self.assertEqual(result[0].reason, "CONTRACT_VERSION_INCOMPATIBLE")

    def test_missing_ambiguous_stale_unsealed_foreign(self):
        good = selection(self.provider)
        cases = [
            ([], [self.provision], "PROVIDER_MISSING"),
            ([good, good], [self.provision], "PROVIDER_AMBIGUOUS"),
            ([replace(good, generation_id="old")], [self.provision],
             "PROVIDER_GENERATION_STALE"),
            ([replace(good, verified_release=None)], [self.provision],
             "PROVIDER_RECEIPT_UNVERIFIED"),
            ([replace(good, verified_generation_id="old")], [self.provision],
             "PROVIDER_RECEIPT_STALE"),
            ([replace(good, verified_release=release("provider", "b"))], [self.provision],
             "PROVIDER_ARTIFACT_IDENTITY_MISMATCH"),
            ([good], [], "PROVIDER_CONTRACT_MISSING"),
            ([good], [replace(self.provision, version=V2)], "CONTRACT_VERSION_INCOMPATIBLE"),
            ([good], [replace(self.provision, schema_behavior_digest="2"*64)],
             "CONTRACT_DIGEST_MISMATCH"),
            ([good], [self.provision, self.provision], "PROVIDER_CONTRACT_AMBIGUOUS"),
        ]
        for providers, contracts, reason in cases:
            for optional in (False, True):
                with self.subTest(reason=reason, optional=optional):
                    result = self.resolve(
                        requirements=[replace(self.req, optional=optional)],
                        selected=[selection(self.consumer), *providers], provided=contracts,
                    )[0]
                    self.assertEqual(result.reason, reason)
                    self.assertEqual(result.state, ResolutionState.DEGRADED if optional
                                     else ResolutionState.BLOCKED_INPUT_CONTRACT)
                    self.assertIsNone(result.provider_contract)

    def test_exact_consumer_and_requirement_identity(self):
        with self.assertRaisesRegex(RegistryIdentityError, "CONSUMER_IDENTITY"):
            self.resolve(selected=[selection(self.provider)])
        with self.assertRaisesRegex(RegistryIdentityError, "REQUIREMENT_AMBIGUOUS"):
            self.resolve(requirements=[self.req, replace(self.req, optional=True)])
        old_req = replace(self.req, release_id="old")
        self.assertEqual(self.resolve(requirements=[old_req]), ())

    def test_version_and_digest_validation(self):
        for raw in ("1", "01.0.0", "1.0.0-beta", "1.0.0+build", "-1.0.0"):
            with self.subTest(raw=raw), self.assertRaises(RegistryIdentityError):
                ContractVersion.parse(raw)
        with self.assertRaises(RegistryIdentityError):
            ContractRange(V2, V1)
        with self.assertRaises(RegistryIdentityError):
            replace(self.provider, artifact_digest="not-a-digest")
        with self.assertRaises(RegistryIdentityError):
            replace(self.req, schema_behavior_digest="not-a-digest")

    def receipt(self):
        decision = self.resolve()[0]
        return {
            "schema": 1, "generation_id": GEN, "release": asdict(self.consumer),
            "resolutions": [{
                "requirement": asdict(decision.requirement), "state": decision.state.value,
                "reason": decision.reason, "provider": asdict(self.provider),
                "provider_contract": asdict(self.provision),
            }],
        }

    def receipt_input(self, receipt, requirement=None):
        return resolve_receipt_input(
            receipt=receipt, consumer=self.consumer, requirement=requirement or self.req,
        )

    def test_selected_receipt_only_checks_declared_lane(self):
        receipt = self.receipt()
        expected = self.resolve()[0]
        unrelated = copy.deepcopy(receipt["resolutions"][0])
        unrelated["requirement"]["requirement_id"] = "unrelated"
        unrelated["state"] = "invalid"
        unrelated["provider"] = None
        receipt["resolutions"].append(unrelated)
        self.assertEqual(self.receipt_input(receipt), expected)

    def test_selected_receipt_missing_ambiguous_and_drift(self):
        receipt = self.receipt()
        self.assertEqual(self.receipt_input({**receipt, "resolutions": []}).reason,
                         "RECEIPT_REQUIREMENT_MISSING")
        self.assertEqual(self.receipt_input({
            **receipt, "resolutions": receipt["resolutions"] * 2,
        }).reason, "RECEIPT_REQUIREMENT_AMBIGUOUS")
        changed = replace(self.req, schema_behavior_digest="2"*64)
        self.assertEqual(self.receipt_input(receipt, changed).reason,
                         "RECEIPT_REQUIREMENT_DRIFT")
        for key, value in (("release", asdict(self.provider)), ("generation_id", "")):
            with self.assertRaisesRegex(RegistryIdentityError, "CONSUMER_IDENTITY"):
                self.receipt_input({**receipt, key: value})

    def test_selected_receipt_rejects_invalid_provider_proof(self):
        changes = [
            ("provider", "component_id", "foreign"),
            ("provider", "release_id", "foreign"),
            ("provider_contract", "contract_id", "different"),
            ("provider_contract", "schema_behavior_digest", "2"*64),
            ("provider_contract", "version", asdict(V2)),
            ("provider_contract", "version", None),
            ("provider_contract", "version", {"major": True, "minor": 0, "patch": 0}),
        ]
        for object_key, field, value in changes:
            with self.subTest(field=field, value=value):
                receipt = self.receipt()
                receipt["resolutions"][0][object_key][field] = value
                result = self.receipt_input(receipt)
                self.assertEqual(result.state, ResolutionState.BLOCKED_INPUT_CONTRACT)
                self.assertEqual(result.reason, "RECEIPT_PROVIDER_PROOF_INVALID")

    def test_selected_receipt_preserves_typed_block_and_optional_degradation(self):
        for optional in (False, True):
            requirement = replace(self.req, optional=optional)
            result = self.resolve(requirements=[requirement], provided=[])[0]
            receipt = self.receipt()
            receipt["resolutions"] = [{
                "requirement": asdict(requirement), "state": result.state.value,
                "reason": result.reason, "provider": asdict(self.provider),
                "provider_contract": None,
            }]
            observed = self.receipt_input(receipt, requirement)
            self.assertEqual(observed.state, result.state)
            self.assertEqual(observed.reason, result.reason)
            self.assertIsNone(observed.provider_contract)

    def test_transitional_consumer_and_provider_are_fail_closed(self):
        transitional = {
            "status": "TRANSITIONAL_ACCEPTED",
            "lineage": "TRANSITIONAL_UNVERIFIED",
            "reason": "HISTORICAL_PROCESS_LINEAGE_UNAVAILABLE",
            "checked": ["current_artifact_digest"],
            "skipped": ["historical_pid_start_time"],
            "allowed_lanes": [],
            "closure_event": "NEXT_COMPONENT_RELEASE_OR_FULL_ACCEPTANCE",
        }
        consumer_receipt = self.receipt()
        consumer_receipt["admission"] = transitional
        self.assertEqual(
            self.receipt_input(consumer_receipt).reason,
            "CONSUMER_TRANSITIONAL_ADMISSION",
        )

        provider_receipt = self.receipt()
        provider_receipt["resolutions"][0]["provider_admission"] = transitional
        self.assertEqual(
            self.receipt_input(provider_receipt).reason,
            "PROVIDER_TRANSITIONAL_ADMISSION",
        )

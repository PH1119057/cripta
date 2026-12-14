"""Transitional registry admission is technical and fail-closed for consumers."""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))

from component_registry_writer import build_plan

from bybit_workbench.component_compatibility_registry import (
    ActiveSelection,
    ComponentRelease,
    ContractRange,
    ContractVersion,
    ProvidedContract,
    RequiredContract,
    ResolutionState,
    resolve_receipt_input,
)


def test_writer_seals_transitional_admission_and_provider_block() -> None:
    consumer = ComponentRelease("consumer", "consumer-a", "a" * 40, "b" * 64, "c" * 64)
    provider = ComponentRelease("provider", "provider-a", "d" * 40, "e" * 64, "f" * 64)
    version = ContractVersion(1, 0, 0)
    provided = ProvidedContract("provider", "provider-a", "facts", version, "1" * 64)
    required = RequiredContract(
        "consumer", "consumer-a", "input", "provider", "facts",
        ContractRange(version, ContractVersion(2, 0, 0)), "1" * 64,
    )
    admission = {
        "status": "TRANSITIONAL_ACCEPTED",
        "lineage": "TRANSITIONAL_UNVERIFIED",
        "reason": "HISTORICAL_PROCESS_LINEAGE_UNAVAILABLE",
        "checked": ("current_artifact_digest",),
        "skipped": ("historical_pid_start_time",),
        "allowed_lanes": (),
        "closure_event": "NEXT_COMPONENT_RELEASE_OR_FULL_ACCEPTANCE",
    }
    now = datetime(2026, 12, 15, tzinfo=UTC)
    plan = build_plan(
        generation_id="g1", previous_generation=None,
        selected=(
            ActiveSelection("g1", consumer, "g1", consumer),
            ActiveSelection("g1", provider, "g1", provider),
        ),
        provided=(provided,), required=(required,),
        installed_at={"consumer": now, "provider": now},
        admission={"provider": admission},
    )
    receipts = {component: json.loads(raw) for component, raw in plan.receipts}
    consumer_receipt = receipts["consumer"]
    assert consumer_receipt["resolutions"][0]["provider_admission"] == {
        **admission, "checked": ["current_artifact_digest"],
        "skipped": ["historical_pid_start_time"], "allowed_lanes": [],
    }
    decision = resolve_receipt_input(
        receipt=consumer_receipt, consumer=consumer, requirement=required,
    )
    assert decision.state == ResolutionState.BLOCKED_INPUT_CONTRACT
    assert decision.reason == "PROVIDER_TRANSITIONAL_ADMISSION"


def test_full_acceptance_receipt_has_no_transitional_admission() -> None:
    consumer = ComponentRelease("consumer", "consumer-a", "a" * 40, "b" * 64, "c" * 64)
    provider = ComponentRelease("provider", "provider-a", "d" * 40, "e" * 64, "f" * 64)
    version = ContractVersion(1, 0, 0)
    provided = ProvidedContract("provider", "provider-a", "facts", version, "1" * 64)
    required = RequiredContract(
        "consumer", "consumer-a", "input", "provider", "facts",
        ContractRange(version, ContractVersion(2, 0, 0)), "1" * 64,
    )
    now = datetime(2026, 12, 15, tzinfo=UTC)
    plan = build_plan(
        generation_id="g1", previous_generation=None,
        selected=(
            ActiveSelection("g1", consumer, "g1", consumer),
            ActiveSelection("g1", provider, "g1", provider),
        ),
        provided=(provided,), required=(required,),
        installed_at={"consumer": now, "provider": now},
    )
    receipts = {component: json.loads(raw) for component, raw in plan.receipts}
    consumer_receipt = receipts["consumer"]
    assert "admission" not in consumer_receipt
    assert "provider_admission" not in consumer_receipt["resolutions"][0]
    decision = resolve_receipt_input(
        receipt=consumer_receipt, consumer=consumer, requirement=required,
    )
    assert decision.state == ResolutionState.COMPATIBLE


"""#865 retained PREPARE-only release continuation. No production actor in tests."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "operations/infrastructure"


def load_controller(monkeypatch):
    monkeypatch.syspath_prepend(str(INFRA))
    loader = importlib.machinery.SourceFileLoader(
        "retained_pair_controller_865", str(INFRA / "cripta-release-controller"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, loader.name, module)
    loader.exec_module(module)
    return module


@pytest.fixture
def controller(monkeypatch):
    return load_controller(monkeypatch)


def journal(events):
    return b"".join(json.dumps({"at": f"2026-12-02T09:05:{i:02d}+00:00",
                               "event": event}).encode() + b"\n"
                    for i, event in enumerate(events))


EXPECTED = [
    "PRECHECK:BEGIN", "PRECHECK:PASS", "PREPARE_ENTRY:BEGIN",
    "PREPARE_ENTRY:PASS", "PREPARE_GATEWAY:BEGIN", "PREPARE_GATEWAY:PASS",
    "VERIFY_BOTH_CANDIDATES:BEGIN", "VERIFY_BOTH_CANDIDATES:FAIL",
]


def test_retained_prepare_only_journal(controller):
    controller._pair_resume_journal_865(journal(EXPECTED))


@pytest.mark.parametrize("events", [
    EXPECTED[:-1],
    EXPECTED[:-1] + ["VERIFY_BOTH_CANDIDATES:PASS"],
    EXPECTED + ["ACTIVATE_ENTRY:BEGIN"],
    EXPECTED + ["RECOVERY:ROLLBACK_ENTRY:PASS"],
    EXPECTED[1:],
    EXPECTED + EXPECTED,
])
def test_no_resume_after_unknown_or_activation(controller, events):
    with pytest.raises(controller.ControllerError, match="PAIR_RESUME_PRIOR_JOURNAL"):
        controller._pair_resume_journal_865(journal(events))


def test_resume_scope_only_management_and_tests(controller):
    controller._pair_resume_scope_865([
        "operations/infrastructure/cripta-release-controller",
        "tests/test_gateway_retained_resume_865.py",
    ])
    for bad in ("src/bybit_workbench/gateway_release_probe.py",
                "operations/infrastructure/gateway_component_deploy_865.py",
                "operations/systemd/cripta-release-controller.service",
                "operations/connectivity/entry_r06_component_worker.py"):
        with pytest.raises(controller.ControllerError, match="PAIR_RESUME_SOURCE_SCOPE"):
            controller._pair_resume_scope_865([
                "operations/infrastructure/cripta-release-controller",
                "tests/test_gateway_retained_resume_865.py", bad,
            ])


def test_resume_manifests_reject_drift(controller):
    a = controller._PAIR_RESUME_ENTRY_MANIFEST
    b = controller._PAIR_RESUME_GATEWAY_MANIFEST
    expected = {"entry_manifest_sha256": a, "gateway_manifest_sha256": b}
    controller._pair_resume_manifest_865(expected)
    for key in expected:
        row = dict(expected)
        row[key] = "0" * 64
        with pytest.raises(controller.ControllerError, match="PAIR_RESUME_MANIFEST_DRIFT"):
            controller._pair_resume_manifest_865(row)

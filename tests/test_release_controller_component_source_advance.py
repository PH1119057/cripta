"""Actual pinned component source guard: independent source progress isn't a deploy."""
from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import Mock

import pytest

TARGET, TREE, REMOTE, REMOTE_TREE = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


@pytest.fixture
def guard():
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    tree = ast.parse(path.read_text())
    nodes = [x for x in tree.body if isinstance(x, (ast.ClassDef, ast.FunctionDef))
             and x.name in {"ControllerError", "_check_pinned_component_source"}]
    ns = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    ns.update(
        _source_state=Mock(return_value=(TARGET, True)),
        current_main=Mock(return_value=(REMOTE, REMOTE_TREE)),
        _git_remote_main=Mock(return_value=REMOTE),
        _git=Mock(side_effect=lambda _cmd, ref: {
            TARGET + "^{tree}": TREE, REMOTE + "^{tree}": REMOTE_TREE,
        }[ref]),
        component_maintenance_advance=Mock(return_value=("operations/maintenance/host.py",)),
        source_can_fast_forward=Mock(return_value=True),
        _audit=Mock(),
    )
    return ns


@pytest.mark.parametrize("local", [TARGET, REMOTE])
def test_independent_main_progress_does_not_invalidate_pinned_component(guard, local):
    guard["_source_state"].return_value = (local, True)
    guard["_check_pinned_component_source"](TARGET, TREE)
    guard["component_maintenance_advance"].assert_called_once_with(TARGET, REMOTE)
    guard["_audit"].assert_called_once_with(
        "COMPONENT_INDEPENDENT_MAINTENANCE_ADVANCE",
        target=TARGET, remote=REMOTE, source=local, paths=["operations/maintenance/host.py"],
    )


@pytest.mark.parametrize("fault", ["dirty", "tree", "overlap", "transport", "move"])
def test_real_source_fault_still_stops_exact_component(guard, fault):
    if fault == "dirty":
        guard["_source_state"].return_value = (TARGET, False)
    elif fault == "tree":
        guard["_git"].side_effect = None
        guard["_git"].return_value = "e" * 40
    elif fault == "overlap":
        guard["component_maintenance_advance"].side_effect = RuntimeError("SOURCE_OVERLAP")
    elif fault == "transport":
        guard["_git_remote_main"].return_value = TARGET
    else:
        guard["current_main"].side_effect = [(REMOTE, REMOTE_TREE), (TARGET, TREE)]
    with pytest.raises(RuntimeError):
        guard["_check_pinned_component_source"](TARGET, TREE)
    guard["_audit"].assert_not_called()


def test_job_source_guard_uses_separate_reviewed_independent_scope(guard):
    guard["component_job_advance"] = Mock(return_value=("research/microstructure/report.md",))
    guard["_check_pinned_component_source"](TARGET, TREE, job_scope=True)
    guard["component_job_advance"].assert_called_once_with(TARGET, REMOTE)
    guard["component_maintenance_advance"].assert_not_called()
    assert guard["_audit"].call_args.args == ("COMPONENT_JOB_INDEPENDENT_ADVANCE",)

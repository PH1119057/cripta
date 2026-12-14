"""Run the real main dispatch with inert ports; no services, DB or Git writes."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def controller(monkeypatch):
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    parsed = ast.parse(path.read_text())
    nodes = [node for node in parsed.body if isinstance(node, (ast.ClassDef, ast.FunctionDef))
             and node.name in ("ControllerError", "main")]
    ns = {"__name__": "controller_dispatch_test", "Path": Path,
          "sys": SimpleNamespace(argv=["controller"], stderr=None),
          "os": SimpleNamespace(geteuid=lambda: 0),
          "CONTROLLER_STATE": Path("/unused"),
          "OperationLedger": lambda _: SimpleNamespace(set_reviewed_github_retry=lambda _: None),
          "configure_operation_ledger": lambda _: None,
          "_reviewed_github_read_retry": lambda: None}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    ns.update(GitHubEvidenceError=RuntimeError, ReleaseDenied=RuntimeError,
              OperationDenied=RuntimeError, json=__import__("json"))
    target, tree = "a"*40, "b"*40
    ns.update(_state_root_ok=lambda: True, _source_state=lambda: (target, True),
              current_main=lambda: (target, tree), _git_remote_main=lambda: target,
              release_evidence=lambda _: SimpleNamespace(
                  target_tree=tree, required_checks={"scope": "success", "quality": "success"}),
              source_can_fast_forward=lambda *_: True, _sandbox_ok=lambda: True,
              _installer_lock_free=lambda: True, _audit=lambda *_a, **_kw: None,
              take_job_submission=lambda _: None, _legacy_job_fence=lambda _: None)

    def forbidden(*args, **kwargs):
        pytest.fail("selected component touched unrelated legacy release scope")

    ns.update(_commit_from_current=forbidden, _dashboard_commit_from_current=forbidden,
              _actor_paths_ok=forbidden, _source_actor_paths_ok=forbidden,
              _sync_source=forbidden, _select_scoped_purpose=forbidden)
    return ns


@pytest.mark.parametrize("status,rc", [
    ("COMPONENT_RUNTIME_ACCEPTED", 0),
    ("COMPONENT_ALREADY_ACCEPTED", 0),
    ("COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED", 20),
])
def test_selected_component_does_not_require_legacy_baselines(controller, status, rc, capsys):
    controller["_run_reviewed_component"] = lambda *_, **__: status
    assert controller["main"]() == rc
    output = capsys.readouterr().out
    assert "RELEASE_CONTROLLER=" + status in output
    assert "LEGACY_GLOBAL_RUNTIME_NOT_DEPLOYED=YES" in output


def test_unknown_component_failure_never_falls_back_to_full(controller):
    def reject(*_, **__):
        raise controller["ControllerError"]("SELECTED_COMPONENT_SCOPE")

    controller["_run_reviewed_component"] = reject
    assert controller["main"]() == 20


def test_full_release_still_requires_legacy_baseline(controller):
    calls = []

    def old_baseline(root):
        calls.append(root)
        raise controller["ControllerError"]("BASELINE_NOT_PROVEN")

    controller.update(_run_reviewed_component=lambda *_, **__: None,
                      _commit_from_current=old_baseline, RUNTIME_ROOT=Path("/runtime"))
    assert controller["main"]() == 20
    assert calls == [Path("/runtime")]


def test_observation_component_work_parent_requires_private_tmp(monkeypatch):
    import stat
    from typing import Any

    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, (ast.ClassDef, ast.FunctionDef))
             and node.name in ("ControllerError", "_component_work_parent")]
    ns = {"Path": Path, "stat": stat, "Any": Any, "SERVICE": "fixture.service",
          "CONTROLLER_STATE": Path("/legacy"), "_run": lambda _: "yes"}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    choose = ns["_component_work_parent"]
    selector = {"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_INVENTORY"}
    actual_lstat = Path.lstat

    def lstat(value):
        if value == Path("/tmp"):
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o1777, st_uid=0, st_gid=0)
        return actual_lstat(value)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert choose(selector) == Path("/tmp")
    shadow = {"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW"}
    assert choose(shadow) == Path("/tmp")
    assert choose({"operation": "ACTIVATE_SEALED_SUCCESSOR"}) == Path("/legacy")
    ns["_run"] = lambda _: "no"
    with pytest.raises(ns["ControllerError"], match="PRIVATE_TMP_UNVERIFIED"):
        choose(selector)


@pytest.mark.parametrize("status,rc,terminal", [
    ("COMPLETE", 0, True), ("PLANNED", 0, True), ("ROLLED_BACK", 20, True),
    ("STOPPED", 20, True), ("OUTCOME_UNPROVEN", 20, False),
])
def test_authenticated_job_dispatch_never_falls_back(controller, status, rc, terminal, capsys):
    key = "1" * 64
    calls = []
    def forbidden(*args, **kwargs):
        pytest.fail("job fell back to legacy selector")
    controller.update(
        take_job_submission=lambda _: (b"exact", key), _legacy_job_fence=forbidden,
        _run_reviewed_component=forbidden,
        _run_reviewed_job=lambda raw, digest, **kw: status if (raw, digest) == (b"exact", key)
        else forbidden(),
        finish_job_submission=lambda root, digest, result: calls.append((root, digest, result)),
    )
    assert controller["main"]() == rc
    assert calls == ([(Path("/unused"), key, status)] if terminal else [])
    assert "RELEASE_CONTROLLER=RELEASE_JOB_" + status in capsys.readouterr().out


def test_stale_job_handoff_blocks_legacy_dispatch(controller):
    def reject(*_):
        raise RuntimeError("JOB_SUBMISSION_RECONCILE")
    controller["take_job_submission"] = reject
    controller["_run_reviewed_component"] = lambda *_, **__: pytest.fail("legacy fallback")
    assert controller["main"]() == 20


def test_resume_dispatch_is_explicit_and_stays_on_job_rail(controller):
    key = "1" * 64
    calls = []
    def run(raw, digest, **kw):
        calls.append((raw, digest, kw["resume"]))
        return "OUTCOME_UNPROVEN"
    controller.update(
        take_job_submission=lambda _: (b"exact", key, True),
        _run_reviewed_job=run,
        _run_reviewed_component=lambda *_, **__: pytest.fail("legacy fallback"),
    )
    assert controller["main"]() == 20
    assert calls == [(b"exact", key, True)]

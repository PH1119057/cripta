"""Actual pinned component source guard: independent source progress isn't a deploy."""
from __future__ import annotations

import ast
import base64
import importlib.util
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

TARGET, TREE, REMOTE, REMOTE_TREE = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


def _test_job_file(fd):
    info = os.fstat(fd)
    assert stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
    assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
    return info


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


def test_component_recovery_scope_includes_legacy_deploy_intent():
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    tree = ast.parse(path.read_text())
    assignment = next(
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name)
                and target.id == "COMPONENT_RECOVERY_PURPOSES"
                for target in node.targets)
    )
    values = assignment.value.args[0].elts
    assert {value.value for value in values} == {
        "PREPARE_COMPONENTS", "DEPLOY_COMPONENTS",
    }

@pytest.fixture
def recovery_delta():
    import hashlib
    import json
    import re

    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    tree = ast.parse(path.read_text())
    names = {"ControllerError", "_verify_job_management_recovery_delta", "_job_resume_source"}
    constants = {"_JOB_MANAGEMENT_RECOVERY", "_JOB_MANAGEMENT_RECOVERY_FILES"}
    nodes = [
        node for node in tree.body
        if (isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names)
        or (isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in constants for target in node.targets
        ))
    ]
    ns = {"hashlib": hashlib, "json": json, "re": re, "SHA": re.compile(r"[0-9a-f]{40}")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    manifest = ns["_JOB_MANAGEMENT_RECOVERY"]
    files = ns["_JOB_MANAGEMENT_RECOVERY_FILES"]
    raw = {name: ("candidate:" + name).encode() for name in files}
    descriptor = {
        "schema_version": 1, "purpose": "GITHUB_READ_TRANSPORT_RECOVERY",
        "prior_main": TARGET, "prior_tree": TREE,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in raw.items()},
    }
    diff = ["M\t" + name for name in files] + ["A\t" + manifest]
    modes = {**files, manifest: "100644"}

    def git(*args):
        if args[0] == "rev-parse":
            return {TARGET + "^{tree}": TREE, REMOTE + "^{tree}": REMOTE_TREE}[args[1]]
        if args[0] == "merge-base":
            return TARGET
        if args[0] == "diff":
            assert args == ("diff", "--name-status", "--no-renames", TARGET, REMOTE)
            return "\n".join(diff)
        if args[0] == "ls-tree":
            name = args[-1]
            return modes[name] + " blob " + "e" * 40 + "\t" + name
        raise AssertionError(args)

    def git_bytes(command, ref):
        assert command == "show"
        commit, name = ref.split(":", 1)
        assert commit == REMOTE
        return json.dumps(descriptor).encode() if name == manifest else raw[name]

    ns.update(_git=git, _component_git_bytes=git_bytes)
    return ns, descriptor, raw, diff, modes


def test_exact_reviewed_management_recovery_delta(recovery_delta):
    ns, _, _, _, _ = recovery_delta
    ns["_verify_job_management_recovery_delta"](TARGET, TREE, REMOTE, REMOTE_TREE)


def test_verified_preparation_ancestor_accepts_only_merged_pr_lineage():
    import re

    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    tree = ast.parse(path.read_text())
    nodes = [node for node in tree.body
             if isinstance(node, (ast.ClassDef, ast.FunctionDef))
             and node.name in {"ControllerError", "_verify_preparation_ancestor"}]
    ns = {"SHA": re.compile(r"[0-9a-f]{40}\Z")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)

    pinned = "a" * 40
    pinned_tree = "b" * 40
    preparation = "c" * 40
    current = "d" * 40
    current_tree = "e" * 40
    merged_pr_head = "f" * 40
    values = {
        ("rev-parse", pinned + "^{tree}"): pinned_tree,
        ("rev-parse", current + "^{tree}"): current_tree,
        ("merge-base", pinned, current): pinned,
        ("merge-base", preparation, current): preparation,
        ("merge-base", merged_pr_head, current): merged_pr_head,
    }
    ns["_git"] = lambda command, *refs: values[(command, *refs)]
    ns["_verify_preparation_ancestor"](
        pinned, pinned_tree, preparation, current, current_tree, merged_pr_head,
    )

    values[("merge-base", preparation, current)] = "0" * 40
    with pytest.raises(ns["ControllerError"], match="JOB_MANAGEMENT_RECOVERY_SOURCE"):
        ns["_verify_preparation_ancestor"](
            pinned, pinned_tree, preparation, current, current_tree, merged_pr_head,
        )


def test_verified_preparation_ancestor_accepts_exact_squash_patch():
    import re

    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    tree = ast.parse(path.read_text())
    nodes = [node for node in tree.body
             if isinstance(node, (ast.ClassDef, ast.FunctionDef))
             and node.name in {"ControllerError", "_verify_preparation_ancestor"}]
    ns = {"SHA": re.compile(r"[0-9a-f]{40}\Z")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)

    pinned = "a" * 40
    pinned_tree = "b" * 40
    preparation = "c" * 40
    current = "d" * 40
    current_tree = "e" * 40
    merged_pr_head = "f" * 40
    base = "1" * 40
    patch = "diff --git a/file b/file\n@@ -1 +1 @@\n-old\n+new\n"
    values = {
        ("rev-parse", pinned + "^{tree}"): pinned_tree,
        ("rev-parse", current + "^{tree}"): current_tree,
        ("rev-parse", current + "^"): base,
        ("merge-base", pinned, current): pinned,
        ("merge-base", preparation, current): preparation,
        ("merge-base", merged_pr_head, current): base,
        ("merge-base", base, merged_pr_head): base,
    }

    def git(command, *refs):
        if command == "diff":
            assert refs[:4] == ("--binary", "--no-ext-diff", "--no-renames", base)
            return patch
        return values[(command, *refs)]

    ns["_git"] = git
    ns["_verify_preparation_ancestor"](
        pinned, pinned_tree, preparation, current, current_tree, merged_pr_head,
    )

    def mismatched_git(command, *refs):
        if command == "diff":
            return patch if refs[-1] == merged_pr_head else patch + "extra"
        return git(command, *refs)

    ns["_git"] = mismatched_git
    with pytest.raises(ns["ControllerError"], match="JOB_MANAGEMENT_RECOVERY_SOURCE"):
        ns["_verify_preparation_ancestor"](
            pinned, pinned_tree, preparation, current, current_tree, merged_pr_head,
        )


def test_verified_preparation_ancestor_accepts_missing_squash_head_from_verified_tree():
    import re

    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    tree = ast.parse(path.read_text())
    nodes = [node for node in tree.body
             if isinstance(node, (ast.ClassDef, ast.FunctionDef))
             and node.name in {"ControllerError", "_verify_preparation_ancestor"}]
    ns = {"SHA": re.compile(r"[0-9a-f]{40}\Z")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    pinned = "a" * 40
    pinned_tree = "b" * 40
    preparation = "c" * 40
    current = "d" * 40
    current_tree = "e" * 40
    merged_pr_head = "f" * 40
    current_parent = "1" * 40
    values = {
        ("rev-parse", pinned + "^{tree}"): pinned_tree,
        ("rev-parse", current + "^{tree}"): current_tree,
        ("rev-parse", current + "^"): current_parent,
        ("merge-base", pinned, current): pinned,
        ("merge-base", preparation, current): preparation,
        ("merge-base", current_parent, merged_pr_head): current_parent,
        ("diff", "--binary", "--no-ext-diff", "--no-renames",
         current_parent, merged_pr_head): "head-patch",
        ("diff", "--binary", "--no-ext-diff", "--no-renames",
         current_parent, current): "current-patch",
    }

    def git(command, *refs):
        if (command, *refs) == ("merge-base", merged_pr_head, current):
            raise ns["ControllerError"]("COMMAND_FAILED:git:128")
        return values[(command, *refs)]

    ns["_git"] = git
    ns["_verify_preparation_ancestor"](
        pinned, pinned_tree, preparation, current, current_tree, merged_pr_head,
        merged_pr_head_tree=current_tree,
    )

    with pytest.raises(ns["ControllerError"], match="JOB_MANAGEMENT_RECOVERY_SOURCE"):
        ns["_verify_preparation_ancestor"](
            pinned, pinned_tree, preparation, current, current_tree, merged_pr_head,
            merged_pr_head_tree="0" * 40,
        )


def test_current_main_marker_skips_historical_descriptor_bridge():
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    tree = ast.parse(path.read_text())
    nodes = [node for node in tree.body
             if isinstance(node, (ast.ClassDef, ast.FunctionDef))
             and node.name in {"ControllerError", "_verify_current_main_marker"}]
    ns = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)

    pinned, pinned_tree = "a" * 40, "b" * 40
    current, current_tree = "c" * 40, "d" * 40
    ns["_git"] = lambda command, *refs: (
        pinned_tree if command == "rev-parse" else pinned
    )
    ns["_verify_current_main_marker"](
        pinned, pinned_tree, current, current_tree, current, current_tree,
    )
    with pytest.raises(ns["ControllerError"], match="JOB_MANAGEMENT_RECOVERY_SOURCE"):
        ns["_verify_current_main_marker"](
            pinned, pinned_tree, current, "e" * 40, current, current_tree,
        )


def test_management_recovery_accepts_sealed_descendant_of_retained_pin():
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    tree = ast.parse(path.read_text())
    nodes = [node for node in tree.body
             if isinstance(node, ast.FunctionDef)
             and node.name == "_management_recovery_lineage_is_anchored"]
    ns = {"verified_source_ancestor": Mock(), "_git": Mock()}
    # retained job pin -> installed sealed management closure -> current main
    ns["verified_source_ancestor"].side_effect = lambda ancestor, descendant, **_: {
        ("pinned", "current"): True,
        ("sealed", "current"): True,
        ("pinned", "sealed"): True,
    }.get((ancestor, descendant), False)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    assert ns["_management_recovery_lineage_is_anchored"](
        "pinned", "sealed", "current",
    )

    ns["verified_source_ancestor"].side_effect = lambda ancestor, descendant, **_: {
        ("pinned", "current"): True,
        ("sealed", "current"): True,
    }.get((ancestor, descendant), False)
    assert not ns["_management_recovery_lineage_is_anchored"](
        "pinned", "sealed", "current",
    )


@pytest.mark.parametrize("fault", ["extra", "rename", "missing", "pin", "bytes", "mode", "schema"])
def test_management_recovery_does_not_whitelist_overlap(recovery_delta, fault):
    ns, descriptor, raw, diff, modes = recovery_delta
    path = "operations/infrastructure/release_controller_github.py"
    if fault == "extra":
        diff.append("M\tsrc/bybit_workbench/execution.py")
    elif fault == "rename":
        diff[0] = "R100\told\t" + diff[0].split("\t")[1]
    elif fault == "missing":
        diff.pop()
    elif fault == "pin":
        descriptor["prior_main"] = "f" * 40
    elif fault == "bytes":
        raw[path] += b" changed"
    elif fault == "mode":
        modes[path] = "100755"
    else:
        descriptor["schema_version"] = True
    with pytest.raises(ns["ControllerError"], match="JOB_MANAGEMENT_RECOVERY_"):
        ns["_verify_job_management_recovery_delta"](TARGET, TREE, REMOTE, REMOTE_TREE)


def test_existing_job_resume_recovery_uses_separate_source_gate(recovery_delta):
    ns, _, _, _, _ = recovery_delta
    ns.update(
        GitHubEvidenceError=RuntimeError,
        _check_pinned_component_source=Mock(side_effect=[
            RuntimeError("COMPONENT_SOURCE_OVERLAP"), None,
        ]),
        _verified_job_management_recovery=Mock(return_value=(REMOTE, REMOTE_TREE)),
        _audit=Mock(),
    )
    assert ns["_job_resume_source"](TARGET, TREE) == (REMOTE, REMOTE_TREE)
    ns["_verified_job_management_recovery"].assert_called_once_with(TARGET, TREE)
    calls = ns["_check_pinned_component_source"].call_args_list
    assert calls[0].args == (TARGET, TREE)
    assert calls[1].args == (REMOTE, REMOTE_TREE)
    assert all(call.kwargs == {"job_scope": True} for call in calls)


def test_component_controller_recovery_round_trip_preserves_claim_and_generation(
    recovery_delta, tmp_path,
):
    """Exercise source recovery, binding, worker claim/receipt and resume."""
    recovery_ns, _, _, _, _ = recovery_delta
    recovery_ns.update(
        GitHubEvidenceError=RuntimeError,
        _check_pinned_component_source=Mock(side_effect=[
            RuntimeError("COMPONENT_SOURCE_OVERLAP"), None,
        ]),
        _verified_job_management_recovery=Mock(return_value=(REMOTE, REMOTE_TREE)),
        _audit=Mock(),
    )
    source_gate = recovery_ns["_job_resume_source"](TARGET, TREE)
    assert source_gate == (REMOTE, REMOTE_TREE)

    root = Path(__file__).resolve().parents[1]
    job_spec = importlib.util.spec_from_file_location(
        "component_release_job_controller_regression",
        root / "operations/infrastructure/component_release_job.py",
    )
    assert job_spec is not None and job_spec.loader is not None
    component_job = importlib.util.module_from_spec(job_spec)
    sys.modules[job_spec.name] = component_job
    job_spec.loader.exec_module(component_job)
    github_spec = importlib.util.spec_from_file_location(
        "release_controller_github_component_regression",
        root / "operations/infrastructure/release_controller_github.py",
    )
    assert github_spec is not None and github_spec.loader is not None
    github = importlib.util.module_from_spec(github_spec)
    sys.modules[github_spec.name] = github
    github_spec.loader.exec_module(github)

    raw = component_job.canonical({
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": "EXIT", "source_commit": "c" * 40,
        "baseline_commit": "d" * 40, "dependency_digest": "e" * 64,
        "prior_manifest_sha256": "f" * 64,
    })
    item = component_job.PublishedArtifact(
        "a" * 40, component_job.digest(raw), "EXIT", "c" * 40, "d" * 40,
        "e" * 64, "f" * 64, preparation_template=raw,
    )
    intent_raw = component_job.canonical({
        "schema_version": 1, "purpose": "DEPLOY_COMPONENTS",
        "artifacts": [item.reference],
    })
    intent = component_job.parse_intent(
        intent_raw, authenticated_sha256=component_job.digest(intent_raw),
    )
    # The controller receives an already authenticated invocation; use the
    # actual plan identity here without reopening transport admission.
    plan = component_job.compile_plan(
        intent, catalogue={item.reference: item},
        registered_components=component_job.REGISTERED_COMPONENTS,
    )
    operations = github.OperationLedger(tmp_path / "operations.sqlite3")
    ledger = component_job.ReleaseJobLedger(operations)
    ledger.admit(plan, source=(TARGET, TREE))

    controller_path = root / "operations/infrastructure/cripta-release-controller"
    controller_source = controller_path.read_text()
    assert controller_source.index('if state == "OUTCOME_UNPROVEN":') < controller_source.index(
        "if component_recovery_deferred:"
    )
    reconciled = controller_source.index("state, updated = ledger.snapshot(plan)")
    terminal_bind = controller_source.index(
        'if component_recovery_deferred and state == "COMPLETE":', reconciled,
    )
    terminal_return = controller_source.index("return str(state)", terminal_bind)
    assert reconciled < terminal_bind < terminal_return
    tree = ast.parse(controller_path.read_text())
    helper = next(node for node in tree.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == "_bind_component_execution_generation")
    ns = {"_JOB_MANAGEMENT_RECOVERY": "recovery.json"}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), str(controller_path), "exec"), ns)
    descriptor = b"verified-current-management-generation"
    assert ns["_bind_component_execution_generation"](
        ledger, plan, pinned=TARGET, pinned_tree=TREE, execution=source_gate,
        git_bytes=lambda command, ref: descriptor,
        digest=component_job.digest,
    ) == source_gate
    assert ledger.component_execution_source(plan) == source_gate

    # The actual finite worker sequence claims the exact current generation,
    # then loses its response. No second actuator is inferred from that loss.
    def lost_response(_ordinal, _step):
        claim = ledger.claim(plan, reviewed_main=REMOTE, raw=raw)
        assert claim.reviewed_main == REMOTE
        raise RuntimeError("simulated worker response loss")

    with pytest.raises(RuntimeError, match="response loss"):
        component_job.execute_admitted_job(
            plan, ledger, execute_step=lost_response,
            source_check=lambda: None,
        )
    state, records = ledger.snapshot(plan)
    assert state == "OUTCOME_UNPROVEN" and records[0].reviewed_main == REMOTE

    # Resume reconciles the retained claim first; only its protected receipt
    # allows the controller to bind the next generation. The activation worker
    # then claims the exact next request, writes its receipt, and a repeated
    # resume is metadata-only/idempotent with no second mutation.
    retained = ledger.unresolved_claim_exact(plan)
    assert retained.reviewed_main == REMOTE
    assert ledger.finish(
        plan, retained, adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
        receipt_sha256="1" * 64, protected_receipt_verified=True,
    ) == "RUNNING"
    activation_raw = ledger.next_request(plan, published_preparation=lambda _: raw)
    activation_claim = ledger.claim(
        plan, reviewed_main=REMOTE, raw=activation_raw,
    )
    assert ledger.finish(
        plan, activation_claim, adapter_result="COMPONENT_RUNTIME_ACCEPTED",
        receipt_sha256="2" * 64, protected_receipt_verified=True,
    ) == "COMPLETE"
    assert ns["_bind_component_execution_generation"](
        ledger, plan, pinned=TARGET, pinned_tree=TREE, execution=source_gate,
        git_bytes=lambda command, ref: descriptor,
        digest=component_job.digest,
    ) == source_gate
    assert component_job.execute_admitted_job(
        plan, ledger, execute_step=lambda *_: pytest.fail("repeat mutation"),
        source_check=lambda: None,
    ) == "COMPLETE"
    assert ledger.pinned_source(plan) == (TARGET, TREE)
    with operations._transaction() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM release_job_component_recovery WHERE job_id=?",
            (intent.request_sha256,),
        ).fetchone()[0] == 1


def test_actual_controller_recovery_binds_before_next_worker_and_resume_is_terminal(
    recovery_delta, tmp_path, monkeypatch,
):
    """Run the real gate handoff plus controller transition end to end."""
    if os.name != "posix":
        pytest.skip("Linux-only release transport")
    recovery_ns, _, _, _, _ = recovery_delta
    root = Path(__file__).resolve().parents[1]
    job_spec = importlib.util.spec_from_file_location(
        "component_release_job_actual_controller_regression",
        root / "operations/infrastructure/component_release_job.py",
    )
    assert job_spec is not None and job_spec.loader is not None
    component_job = importlib.util.module_from_spec(job_spec)
    sys.modules[job_spec.name] = component_job
    job_spec.loader.exec_module(component_job)
    github_spec = importlib.util.spec_from_file_location(
        "release_controller_github_actual_controller_regression",
        root / "operations/infrastructure/release_controller_github.py",
    )
    assert github_spec is not None and github_spec.loader is not None
    github = importlib.util.module_from_spec(github_spec)
    sys.modules[github_spec.name] = github
    github_spec.loader.exec_module(github)

    gate_spec = importlib.util.spec_from_file_location(
        "release_controller_gate_actual_transport_regression",
        root / "operations/infrastructure/release_controller_gate.py",
    )
    assert gate_spec is not None and gate_spec.loader is not None
    gate = importlib.util.module_from_spec(gate_spec)
    sys.modules[gate_spec.name] = gate
    gate_spec.loader.exec_module(gate)

    raw = component_job.canonical({
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": "EXIT", "source_commit": "c" * 40,
        "baseline_commit": "d" * 40, "dependency_digest": "e" * 64,
        "prior_manifest_sha256": "f" * 64,
    })
    item = component_job.PublishedArtifact(
        "a" * 40, component_job.digest(raw), "EXIT", "c" * 40, "d" * 40,
        "e" * 64, "f" * 64, preparation_template=raw,
    )
    intent_raw = component_job.canonical({
        "schema_version": 1, "purpose": "DEPLOY_COMPONENTS",
        "artifacts": [item.reference],
    })
    key = component_job.digest(intent_raw)
    plan = component_job.compile_plan(
        component_job.parse_intent(intent_raw, authenticated_sha256=key),
        catalogue={item.reference: item},
        registered_components=component_job.REGISTERED_COMPONENTS,
    )
    operations = github.OperationLedger(tmp_path / "operations.sqlite3")
    ledger = component_job.ReleaseJobLedger(operations)

    # Exercise the actual reviewed transport boundary.  A direct call to
    # _run_reviewed_job would skip the pending -> claimed marker transition.
    transport_root = tmp_path / "transport"
    (transport_root / "used").mkdir(parents=True, mode=0o700)
    transport_root.chmod(0o700)
    monkeypatch.setattr(gate, "_job_root",
                        lambda root: os.open(root, os.O_RDONLY | os.O_DIRECTORY))
    monkeypatch.setattr(gate, "_job_file", lambda fd: _test_job_file(fd))
    monkeypatch.setattr(gate, "_job_boot_id", lambda: "boot")
    monkeypatch.setattr(gate.time, "monotonic_ns", lambda: 101)
    token = base64.urlsafe_b64encode(intent_raw).decode().rstrip("=")
    envelope = gate._job_envelope(token, 100, "boot")
    parent = gate._job_root(transport_root)
    try:
        gate._job_write(parent, gate._JOB_PENDING, envelope)
        lock_fd = os.open(gate._JOB_LOCK, os.O_CREAT | os.O_RDWR, 0o600,
                          dir_fd=parent)
        try:
            import fcntl
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert gate.take_job_submission(transport_root) == (intent_raw, key)
            assert not (transport_root / gate._JOB_PENDING).exists()
            assert (transport_root / gate._JOB_CLAIMED).exists()
        finally:
            os.close(lock_fd)
    finally:
        os.close(parent)

    controller_path = root / "operations/infrastructure/cripta-release-controller"
    tree = ast.parse(controller_path.read_text())
    nodes = [
        node for node in tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef))
        and node.name in {"ControllerError", "_bind_component_execution_generation",
                          "_run_reviewed_job"}
    ]
    test_clock = SimpleNamespace(monotonic_ns=lambda: 2_000_000)
    ns = {
        "Any": object,
        "OperationLedger": github.OperationLedger,
        "COMPONENT_RECOVERY_PURPOSES": frozenset({"PREPARE_COMPONENTS", "DEPLOY_COMPONENTS"}),
        "_JOB_MANAGEMENT_RECOVERY": "recovery.json",
        "SERVICE": "cripta-release-controller.service",
        "os": os,
        "time": test_clock,
        "sys": sys,
        "json": __import__("json"),
        "re": __import__("re"),
        "ControllerError": RuntimeError,
    }
    management_recovery = "9" * 40
    management_recovery_tree = "8" * 40
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(controller_path), "exec"), ns)
    current_source = {"main": TARGET, "tree": TREE}
    ns.update(
        _source_state=lambda: (current_source["main"], True),
        current_main=lambda: (current_source["main"], current_source["tree"]),
        # The transport recovery is deliberately management-only.  A
        # component resume must switch back to the full current reviewed tree
        # before loading component modules.
        _job_resume_source=lambda _pinned, _tree: (
            management_recovery, management_recovery_tree,
        ),
        _load_reviewed_job=lambda _target, _target_tree: component_job,
        _check_pinned_component_source=lambda *_args, **_kwargs: None,
        _component_git_bytes=lambda _command, _ref: b"verified-current-management-generation",
        published_release_evidence=lambda *_args, **_kwargs: True,
        _run=lambda *_args: (
            "TimeoutStartUSec=6h\nMainPID=" + str(os.getpid())
            + "\nExecMainStartTimestampMonotonic=1"
        ),
    )
    def admit_verified_job(*_args, **_kwargs):
        return plan, ledger.admit(plan, source=(TARGET, TREE))

    component_job.admit_verified_job = admit_verified_job
    component_job.verify_job_budget = lambda *args, **kwargs: None

    worker_calls = []
    worker_sources = []
    retained = None

    def worker(_job, current_plan, current_ledger, ordinal, _step, **kwargs):
        nonlocal retained
        reconcile = kwargs.get("reconcile", False)
        worker_calls.append((ordinal, reconcile))
        worker_sources.append((kwargs["target"], kwargs["target_tree"], kwargs["source_gate"]))
        if reconcile:
            assert retained is not None
            assert current_ledger.unresolved_claim_exact(current_plan) == retained
            assert current_ledger.finish(
                current_plan, retained,
                adapter_result="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED",
                receipt_sha256="1" * 64, protected_receipt_verified=True,
            ) == "RUNNING"
            return
        if ordinal == 0:
            retained = current_ledger.claim(current_plan, reviewed_main=TARGET, raw=raw)
            raise RuntimeError("simulated worker response loss")
        activation_raw = current_ledger.next_request(
            current_plan, published_preparation=lambda _item: raw,
        )
        claim = current_ledger.claim(
            current_plan, reviewed_main=REMOTE, raw=activation_raw,
        )
        assert current_ledger.finish(
            current_plan, claim, adapter_result="COMPONENT_RUNTIME_ACCEPTED",
            receipt_sha256="2" * 64, protected_receipt_verified=True,
        ) == "COMPLETE"

    ns["_job_step_worker"] = worker
    with pytest.raises(RuntimeError, match="response loss"):
        ns["_run_reviewed_job"](
            intent_raw, key, target=TARGET, target_tree=TREE,
            operations=operations, resume=False,
        )
    state, records = ledger.snapshot(plan)
    assert state == "OUTCOME_UNPROVEN" and records[0].reviewed_main == TARGET
    current_source.update(main=REMOTE, tree=REMOTE_TREE)

    # The resume path is also entered through release_controller_gate.  The
    # original claim remains in place until the controller publishes its
    # protected terminal receipt.
    parent = gate._job_root(transport_root)
    try:
        gate._job_write(parent, gate._JOB_RESUME, envelope)
    finally:
        os.close(parent)
    parent = gate._job_root(transport_root)
    lock_fd = os.open(gate._JOB_LOCK, os.O_CREAT | os.O_RDWR, 0o600,
                      dir_fd=parent)
    try:
        import fcntl
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert gate.take_job_submission(transport_root) == (intent_raw, key, True)
    finally:
        os.close(lock_fd)
        os.close(parent)
    assert not (transport_root / gate._JOB_RESUME).exists()
    assert (transport_root / gate._JOB_CLAIMED).exists()

    result = ns["_run_reviewed_job"](
        intent_raw, key, target=REMOTE, target_tree=REMOTE_TREE,
        operations=operations, resume=True,
    )
    assert result == "COMPLETE"
    assert worker_calls == [(0, False), (0, True), (1, False)]
    assert worker_sources[0] == (TARGET, TREE, (TARGET, TREE))
    assert all(source == (REMOTE, REMOTE_TREE, (REMOTE, REMOTE_TREE))
               for source in worker_sources[1:])
    assert ledger.component_execution_source(plan) == (REMOTE, REMOTE_TREE)
    assert ledger.snapshot(plan)[1][0].reviewed_main == TARGET
    assert ledger.snapshot(plan)[1][0].receipt_sha256 == "1" * 64

    gate.finish_job_submission(transport_root, key, "COMPLETE")
    assert gate.job_transport_status(transport_root, key) == "COMPLETE"
    assert not (transport_root / gate._JOB_CLAIMED).exists()

    # A repeated resume sees the terminal receipt and does not call the worker.
    assert ns["_run_reviewed_job"](
        intent_raw, key, target=REMOTE, target_tree=REMOTE_TREE,
        operations=operations, resume=True,
    ) == "COMPLETE"
    assert worker_calls == [(0, False), (0, True), (1, False)]
    with operations._transaction() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM release_job_component_recovery WHERE job_id=?",
            (key,),
        ).fetchone()[0] == 1


@pytest.mark.parametrize("failure", ["COMPONENT_SOURCE_UNVERIFIED", "GITHUB_NETWORK_ERROR"])
def test_resume_does_not_recover_unrelated_source_failure(recovery_delta, failure):
    ns, _, _, _, _ = recovery_delta
    ns.update(
        GitHubEvidenceError=RuntimeError,
        _check_pinned_component_source=Mock(side_effect=RuntimeError(failure)),
        _verified_job_management_recovery=Mock(),
        _audit=Mock(),
    )
    with pytest.raises(RuntimeError, match=failure):
        ns["_job_resume_source"](TARGET, TREE)
    ns["_verified_job_management_recovery"].assert_not_called()
    ns["_audit"].assert_not_called()

def test_v2_recovery_requires_exact_v1_ancestor_and_all_reviewed_bytes():
    import hashlib
    import json
    import re

    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    module = ast.parse(path.read_text())
    names = {"ControllerError", "_verify_job_management_recovery_delta"}
    constants = {"_JOB_MANAGEMENT_RECOVERY", "_JOB_MANAGEMENT_RECOVERY_FILES",
                 "_JOB_OBSERVER_RECOVERY_FILES"}
    nodes = [
        node for node in module.body
        if (isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names)
        or (isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in constants for target in node.targets
        ))
    ]
    ns = {"hashlib": hashlib, "json": json, "re": re, "SHA": re.compile(r"[0-9a-f]{40}")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    middle, mtree = "e"*40, "f"*40
    manifest = ns["_JOB_MANAGEMENT_RECOVERY"]
    first, second = ns["_JOB_MANAGEMENT_RECOVERY_FILES"], ns["_JOB_OBSERVER_RECOVERY_FILES"]
    modes = {**second, manifest: "100644"}
    raw = {name: name.encode() for name in second}
    descriptors = {
        middle: {"schema_version": 1, "purpose": "GITHUB_READ_TRANSPORT_RECOVERY",
                 "prior_main": TARGET, "prior_tree": TREE,
                 "files": {p: hashlib.sha256(raw[p]).hexdigest() for p in first}},
        REMOTE: {"schema_version": 2,
                 "purpose": "GITHUB_READ_TRANSPORT_AND_OBSERVER_PREDECESSOR_RECOVERY",
                 "prior_main": TARGET, "prior_tree": TREE, "intermediate_main": middle,
                 "intermediate_tree": mtree,
                 "files": {p: hashlib.sha256(raw[p]).hexdigest() for p in second}},
    }
    diffs = {c: ["M\t" + p for p in paths] + ["A\t" + manifest]
             for c, paths in ((middle, first), (REMOTE, second))}
    def git(*args):
        if args[0] == "rev-parse":
            return {TARGET+"^{tree}": TREE, middle+"^{tree}": mtree,
                    REMOTE+"^{tree}": REMOTE_TREE}[args[1]]
        if args[0] == "merge-base":
            return args[1]
        if args[0] == "diff":
            return "\n".join(diffs[args[-1]])
        if args[0] == "ls-tree":
            p = args[-1]
            return modes[p] + " blob " + "1"*40 + "\t" + p
        raise AssertionError(args)
    def git_bytes(command, ref):
        commit, p = ref.split(":", 1)
        assert command == "show"
        return json.dumps(descriptors[commit]).encode() if p == manifest else raw[p]
    ns.update(_git=git, _component_git_bytes=git_bytes)
    check = ns["_verify_job_management_recovery_delta"]
    check(TARGET, TREE, REMOTE, REMOTE_TREE)
    diffs[middle].append("M\tforeign.py")
    with pytest.raises(ns["ControllerError"], match="RECOVERY_SCOPE"):
        check(TARGET, TREE, REMOTE, REMOTE_TREE)

@pytest.mark.parametrize("target_version", [3, 4, 5])
def test_recovery_requires_exact_predecessor_and_relative_scope(target_version):
    import hashlib
    import json
    import re

    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/cripta-release-controller")
    module = ast.parse(path.read_text())
    names = {"ControllerError", "_verify_job_management_recovery_delta"}
    constants = {"_JOB_MANAGEMENT_RECOVERY", "_JOB_MANAGEMENT_RECOVERY_FILES",
                 "_JOB_OBSERVER_RECOVERY_FILES", "_JOB_EXIT_SHADOW_RECOVERY_CHANGED",
                 "_JOB_EXIT_SHADOW_RECOVERY_FILES", "_JOB_COHERENCE_RECOVERY_CHANGED",
                 "_JOB_COHERENCE_RECOVERY_FILES", "_JOB_READONLY_RECOVERY_CHANGED"}
    nodes = [
        node for node in module.body
        if (isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names)
        or (isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in constants for target in node.targets
        ))
    ]
    ns = {"hashlib": hashlib, "json": json, "re": re, "SHA": re.compile(r"[0-9a-f]{40}")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    manifest = ns["_JOB_MANAGEMENT_RECOVERY"]
    v1, v2 = "e"*40, "f"*40
    v1tree, v2tree = "1"*40, "2"*40
    v3, v3tree = (REMOTE, REMOTE_TREE) if target_version == 3 else ("3"*40, "4"*40)
    v4, v4tree = (REMOTE, REMOTE_TREE) if target_version == 4 else ("5"*40, "6"*40)
    first, second, third, fourth = (ns[key] for key in (
        "_JOB_MANAGEMENT_RECOVERY_FILES", "_JOB_OBSERVER_RECOVERY_FILES",
        "_JOB_EXIT_SHADOW_RECOVERY_FILES", "_JOB_COHERENCE_RECOVERY_FILES",
    ))
    modes = {**fourth, manifest: "100644"}
    raw = {name: name.encode() for name in fourth}
    descriptors = {}
    generations = [
        (1, v1, first, "GITHUB_READ_TRANSPORT_RECOVERY", None),
        (2, v2, second, "GITHUB_READ_TRANSPORT_AND_OBSERVER_PREDECESSOR_RECOVERY",
         (v1, v1tree)),
        (3, v3, third, "GITHUB_READ_OBSERVER_AND_EXIT_SHADOW_RECOVERY", (v2, v2tree)),
    ]
    if target_version >= 4:
        generations.append((4, v4, fourth, "OBSERVER_STATUS_CHECKPOINT_COHERENCE_RECOVERY",
                            (v3, v3tree)))
    if target_version == 5:
        generations.append((5, REMOTE, fourth, "READ_ONLY_OBSERVATION_SNAPSHOT_RECOVERY",
                            (v4, v4tree)))
    for version, commit, paths, purpose, previous in generations:
        descriptors[commit] = {
            "schema_version": version, "purpose": purpose, "prior_main": TARGET,
            "prior_tree": TREE, "files": {p: hashlib.sha256(raw[p]).hexdigest() for p in paths},
            **({"intermediate_main": previous[0], "intermediate_tree": previous[1]}
               if previous else {}),
        }
    diffs = {(TARGET, c): ["M\t" + p for p in paths] + ["A\t" + manifest]
             for _, c, paths, _, _ in generations}
    diffs[v2, v3] = ["M\t" + p for p in ns["_JOB_EXIT_SHADOW_RECOVERY_CHANGED"]]
    diffs[v2, v3].append("M\t" + manifest)
    if target_version >= 4:
        diffs[v3, v4] = ["M\t" + p for p in ns["_JOB_COHERENCE_RECOVERY_CHANGED"]]
        diffs[v3, v4].append("M\t" + manifest)
    if target_version == 5:
        diffs[v4, REMOTE] = ["M\t" + p for p in ns["_JOB_READONLY_RECOVERY_CHANGED"]]
        diffs[v4, REMOTE].append("M\t" + manifest)

    def git(*args):
        if args[0] == "rev-parse":
            return {TARGET+"^{tree}": TREE, v1+"^{tree}": v1tree, v2+"^{tree}": v2tree,
                    v3+"^{tree}": v3tree, v4+"^{tree}": v4tree,
                    REMOTE+"^{tree}": REMOTE_TREE}[args[1]]
        if args[0] == "merge-base":
            return args[1]
        if args[0] == "diff":
            return "\n".join(diffs[args[-2:]])
        if args[0] == "ls-tree":
            p = args[-1]
            return modes[p] + " blob " + "1"*40 + "\t" + p
        raise AssertionError(args)

    def git_bytes(command, ref):
        commit, p = ref.split(":", 1)
        assert command == "show"
        return json.dumps(descriptors[commit]).encode() if p == manifest else raw[p]

    ns.update(_git=git, _component_git_bytes=git_bytes)
    check = ns["_verify_job_management_recovery_delta"]
    check(TARGET, TREE, REMOTE, REMOTE_TREE)
    predecessor = v2 if target_version == 3 else v3 if target_version == 4 else v4
    diffs[predecessor, REMOTE].append("M\toperations/infrastructure/component_release_host.py")
    with pytest.raises(ns["ControllerError"], match="RECOVERY_SCOPE"):
        check(TARGET, TREE, REMOTE, REMOTE_TREE)
    diffs[predecessor, REMOTE].pop()
    changed_file = "operations/infrastructure/component_dependency_observer.py"
    good_digest = descriptors[REMOTE]["files"][changed_file]
    descriptors[REMOTE]["files"][changed_file] = "0"*64
    with pytest.raises(ns["ControllerError"], match="RECOVERY_BYTES"):
        check(TARGET, TREE, REMOTE, REMOTE_TREE)
    descriptors[REMOTE]["files"][changed_file] = good_digest
    if target_version == 4:
        bootstrap = "operations/bootstrap/CHATGPT_PROJECT_INSTRUCTIONS_RU.txt"
        bootstrap_digest = descriptors[REMOTE]["files"][bootstrap]
        descriptors[REMOTE]["files"][bootstrap] = "0"*64
        with pytest.raises(ns["ControllerError"], match="RECOVERY_BYTES"):
            check(TARGET, TREE, REMOTE, REMOTE_TREE)
        descriptors[REMOTE]["files"][bootstrap] = bootstrap_digest
        diffs[predecessor, REMOTE].remove("M\t" + bootstrap)
        with pytest.raises(ns["ControllerError"], match="RECOVERY_SCOPE"):
            check(TARGET, TREE, REMOTE, REMOTE_TREE)
        diffs[predecessor, REMOTE].append("M\t" + bootstrap)
    if target_version == 5:
        changed_file = "operations/infrastructure/component_registry_market_collector.py"
        good_digest = descriptors[REMOTE]["files"][changed_file]
        descriptors[REMOTE]["files"][changed_file] = "0"*64
        with pytest.raises(ns["ControllerError"], match="RECOVERY_BYTES"):
            check(TARGET, TREE, REMOTE, REMOTE_TREE)
        descriptors[REMOTE]["files"][changed_file] = good_digest
        diffs[predecessor, REMOTE].remove("M\t" + changed_file)
        with pytest.raises(ns["ControllerError"], match="RECOVERY_SCOPE"):
            check(TARGET, TREE, REMOTE, REMOTE_TREE)
        diffs[predecessor, REMOTE].append("M\t" + changed_file)
    descriptors[REMOTE].update(intermediate_main=v1, intermediate_tree=v1tree)
    with pytest.raises(ns["ControllerError"], match="RECOVERY_SOURCE"):
        check(TARGET, TREE, REMOTE, REMOTE_TREE)

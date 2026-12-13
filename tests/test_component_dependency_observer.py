"""Observer dependency-only request and causal checkpoint regressions."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_dependency_observer as obs  # noqa: E402
from component_release_runtime import observer_dependency_binding  # noqa: E402


def row():
    return dict(strategy_id="s", strategy_version=1, entry_plan_fingerprint="entry",
                exit_plan_fingerprint="exit", source_session_id="old",
                producer_release_commit="p", consumer_release_commit="c",
                bootstrap_publication_id=10, bootstrap_source_at="2026-12-08T01:00:00+00:00",
                last_publication_id=11, frame_number=5, frame_index=1, last_exec_id="exec",
                checked_at="2026-12-08T01:00:01+00:00", causal_state_sha256="state")


def test_checkpoint_progress_preserves_bootstrap_and_idle_causal_identity():
    before = row()
    after = {**before, "last_publication_id": 12, "frame_number": 6, "last_exec_id": "next"}
    obs.checkpoint_progress(before, after)
    for patch in ({"bootstrap_publication_id": 11}, {"frame_number": 4},
                  {"consumer_release_commit": "other"}, {"last_publication_id": 9}):
        with pytest.raises(RuntimeError, match="CHECKPOINT"):
            obs.checkpoint_progress(before, {**after, **patch})
    with pytest.raises(RuntimeError, match="CAUSAL_DRIFT"):
        obs.checkpoint_progress(before, {**before, "causal_state_sha256": "altered"})


def test_retained_history_never_recreated_or_rewritten():
    previous = dict(source={"source_session_id": "old"}, rows=[row()],
                    transitions=[], bridges="bridges", registrations="regs")
    later = copy.deepcopy(previous)
    later["rows"][0]["last_publication_id"] += 1
    obs.preserve(previous, later)
    later["rows"] = []
    with pytest.raises(RuntimeError, match="HISTORY_DRIFT"):
        obs.preserve(previous, later)
    later = copy.deepcopy(previous)
    later["bridges"] = "changed"
    with pytest.raises(RuntimeError, match="HISTORY_DRIFT"):
        obs.preserve(previous, later)


def test_observer_binding_changes_only_exact_python_and_path():
    commit, digest = "a"*40, "b"*64
    root = "/srv/cripta/components/entry_observer/releases/" + commit
    old = (f"Environment=PYTHONPATH={root}/src:{root}\n"
           f"Environment=CRIPTA_RELEASE_COMMIT={commit}\n"
           f"WorkingDirectory={root}\n"
           f"ExecStart={root}/.venv/bin/python -B "
           f"{root}/operations/monitoring/universal_entry_shadow.py\n"
           "RestartPreventExitStatus=42\n").encode()
    new = observer_dependency_binding(old, commit, digest)
    assert b"RestartPreventExitStatus=42\n" in new
    assert b"-B -S -P " in new
    assert root.encode() in new
    assert b".venv/bin/python" not in new
    # Actual retained Observer unit has no final newline.
    assert observer_dependency_binding(old[:-1], commit, digest) == new[:-1]
    with pytest.raises(RuntimeError, match="OBSERVER_DEPENDENCY_PRIOR_BYTES"):
        observer_dependency_binding(old + b"ExecStart=/bin/false\n", commit, digest)


def test_observer_request_fixed_scope():
    plan = dict(schema_version=6, operation="BIND_SEALED_DEPENDENCY_OBSERVER",
                component="ENTRY_OBSERVER", source_commit="a"*40, producer_commit="b"*40,
                source_sha256="c"*64, dependency_digest="d"*64, manifest_sha256="e"*64,
                prior_unit_sha256="f"*64, dependency_lock_sha256="1"*64,
                restart_python_sha256="2"*64)
    assert obs.stage.parse_binding_request(json.dumps(plan).encode()) == plan
    with pytest.raises(RuntimeError, match="BIND_OBSERVER_REQUEST"):
        obs.stage.parse_binding_request(json.dumps({**plan, "unit": "other.service"}).encode())


def test_stopped_gap_preserves_checkpoint_without_bootstrapping():
    before = dict(source={"source_session_id": "old"}, rows=[row()],
                  transitions=[], bridges="bridges", registrations="regs")
    after = copy.deepcopy(before)
    after["source"] = {"source_session_id": "new"}
    after["source_count"] = 1
    after["sessions"] = [{"source_session_id": "old", "state": "GAP",
                          "ended_at": "2026-12-08T01:00:02+00:00"}]
    retained = obs.retained_baseline(before, after)
    assert retained["source"] == before["source"]
    assert retained["rows"] == after["rows"]
    assert after["source"]["source_session_id"] == "new"
    after["sessions"][0]["state"] = "ACTIVE"
    with pytest.raises(RuntimeError, match="STOPPED_UPSTREAM_GAP_UNVERIFIED"):
        obs.retained_baseline(before, after)


def test_pending_is_not_duplicate_owner_or_wrong_producer():
    plan = {"source_commit": "c", "producer_commit": "p"}
    source = {"source_session_id": "old", "state": "ACTIVE",
              "producer_release_commit": "p"}
    sample = {"source_count": 1, "source": source, "source_owners": [1], "owners": []}
    with pytest.raises(RuntimeError, match="OWNER_PENDING"):
        obs.active_rows(plan, sample, now=0, owner=True)
    with pytest.raises(RuntimeError, match="OWNER_COUNT"):
        obs.active_rows(plan, {**sample, "owners": [2, 3]}, now=0, owner=True)
    with pytest.raises(RuntimeError, match="UPSTREAM_PENDING"):
        obs.active_rows(plan, {**sample, "source_count": 0, "source": None}, now=0, owner=True)
    with pytest.raises(RuntimeError, match="UPSTREAM$"):
        obs.active_rows(plan, {**sample, "source_count": 2, "source": None}, now=0, owner=True)

def test_observer_recovery_preparation_is_not_activation():
    plan = dict(schema_version=6, operation="PREPARE_SEALED_SUCCESSOR",
                component="ENTRY_OBSERVER", source_commit="a"*40, baseline_commit="b"*40,
                dependency_digest="c"*64, prior_manifest_sha256="d"*64,
                prior_unit_sha256="e"*64, prior_binding_main="f"*40,
                prior_binding_request_sha256="1"*64)
    raw = obs.dep.canonical(plan)
    assert obs.stage._successor_request(raw) == plan
    receipt = json.loads(obs.stage._successor_prepared_receipt(
        raw, manifest=b"manifest", candidate_unit=b"unit", prior_pid=0,
    ))
    assert receipt["activation_authority"] is False
    assert receipt["runtime_behavior_verified"] is False
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_PID"):
        obs.stage._successor_prepared_receipt(
            raw, manifest=b"manifest", candidate_unit=b"unit", prior_pid=123,
        )
    for key in ("prior_binding_main", "prior_binding_request_sha256"):
        broken = dict(plan)
        del broken[key]
        with pytest.raises(RuntimeError, match="SUCCESSOR_REQUEST"):
            obs.stage._successor_request(obs.dep.canonical(broken))
    selection = dict(schema_version=6, operation="ACTIVATE_SEALED_SUCCESSOR",
                     component="ENTRY_OBSERVER", prepare_commit="a"*40,
                     prepare_request_sha256="b"*64, prepare_receipt_sha256="c"*64)
    assert obs.stage._successor_activation_request(obs.dep.canonical(selection)) == selection
    for key in ("prepare_commit", "prepare_request_sha256", "prepare_receipt_sha256"):
        with pytest.raises(RuntimeError, match="SUCCESSOR_ACTIVATION_IDENTITY$"):
            obs.stage._successor_activation_request(obs.dep.canonical(
                {**selection, key: "bad"}))
        broken = dict(selection)
        del broken[key]
        with pytest.raises(RuntimeError, match="SUCCESSOR_ACTIVATION_REQUEST$"):
            obs.stage._successor_activation_request(obs.dep.canonical(broken))


def test_recovery_prior_reason_is_exact_known_reversible(monkeypatch):
    monkeypatch.setattr(obs.time, "time", lambda: 1796860800.0)
    status = {
        "reason": "R06_PG_ONLY_BLOCKED:R06PublishedEntryBlocked:R06_DISPATCH_PIN_WAIT_EXPIRED",
        "state": "BLOCKED", "observer_ready": False, "trading_effect": "NONE",
        "source_commit": "a"*40, "observer_epoch_id": None,
        "fact_source_id": "ms-bybit-mainnet-public-v1", "active_strategies": 0,
        "symbols": sorted(obs._SYMBOLS),
        "sensor_status": {"native_pg_delivery_scope": "R06_BLOCKED_NO_ORDERS"},
        "updated_at": "2026-12-09T00:00:00+00:00",
    }
    assert obs.recovery_stopped_reason(status, "a"*40) == status["reason"]
    for patch in (
        {"reason": "R06_PG_ONLY_BLOCKED:RuntimeError:R06_UNCLASSIFIED_RUNTIME_EXCEPTION"},
        {"reason": "R06_PG_ONLY_BLOCKED:R06PublishedEntryBlocked:R06_SOURCE_EPOCH_AMBIGUOUS"},
        {"observer_ready": True}, {"source_commit": "b"*40},
        {"sensor_status": {}}, {"trading_effect": "ORDER"},
    ):
        with pytest.raises(RuntimeError, match="RECOVERY_TERMINAL_REASON_UNVERIFIED"):
            obs.recovery_stopped_reason({**status, **patch}, "a"*40)

def test_recovery_status_belongs_to_failed_invocation():
    manager = {"ExecMainStartTimestamp": "Wed 2026-12-09 08:48:51 UTC",
               "ExecMainExitTimestamp": "Wed 2026-12-09 20:00:41 UTC"}
    obs.verify_recovery_status_invocation({"updated_at": "2026-12-09T20:00:40.9+00:00"},
                                          manager)
    for at in ("2026-12-08T00:00:00+00:00", "2026-12-09T20:00:42+00:00"):
        with pytest.raises(RuntimeError, match="RECOVERY_STATUS_INVOCATION"):
            obs.verify_recovery_status_invocation({"updated_at": at}, manager)


def test_recovery_activation_requires_stop_graph_before_adoption():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(obs.activate_recovery_locked))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute)]
    before = next(n.lineno for n in calls if isinstance(n.func.value, ast.Name)
                  and n.func.value.id == "actuator" and n.func.attr == "before")
    adopt = next(n.lineno for n in calls if n.func.attr == "_adopt_successor_with_retry")
    switch = next(n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call)
                  and isinstance(n.func, ast.Name) and n.func.id == "transition_component")
    assert before < adopt < switch


def test_recovery_retry_requires_exact_snapshot_typed_failure_and_repaired_source():
    raw = b"activation"
    old_main, main = "a"*40, "b"*40
    saved = {"reviewed_main": old_main, "request_sha256": obs.dep.digest(raw),
             "baseline": {"rows": ["both"], "registrations": ["retained"]},
             "manager": {"MainPID": "0"}, "neighbors": {"source": 123}}
    saved_raw = obs.dep.canonical(saved)
    current = {**saved, "reviewed_main": main}
    admission = {"phase": "ADMISSION", "request_sha256": obs.dep.digest(raw),
                 "manifest_sha256": obs.dep.digest(saved_raw), "reviewed_main": old_main}
    intent = {"phase": "SUCCESSOR_ADOPTION_INTENT", "at": "2026-12-10T00:31:15+00:00",
              "baseline_sha256": obs.dep.digest(obs.dep.canonical(saved["baseline"]))}
    failure = {"time": "2026-12-10T00:31:18+00:00", "status": "BLOCKED_OR_FAILED",
               "reason": obs._MISSING_PREDECESSOR_FAILURE}
    def lines(*rows):
        return b"".join(obs.dep.canonical(r) + b"\n" for r in rows)

    def git(*args):
        if args[0] == "merge-base":
            assert args == ("merge-base", "--is-ancestor", old_main, main)
            return b""
        if args[1].endswith(":" + obs.stage._REQUEST):
            return raw
        return args[1].encode()

    original_events = lines(admission, intent)

    def check(*, events=original_events, state=current, error=failure, ref=main,
              git_bytes=git):
        return obs.recovery_retry_evidence(
            events, saved_raw, obs.dep.canonical(state), lines(error),
            raw=raw, reviewed_main=ref, git_bytes=git_bytes,
        )

    result = check()
    assert result["prior_journal_sha256"] == obs.dep.digest(lines(admission, intent))
    assert result["failure_sha256"] == obs.dep.digest(obs.dep.canonical(failure))
    for drift in ({"baseline": {"rows": ["changed"]}}, {"manager": {"MainPID": "5"}},
                  {"neighbors": {"source": 456}}):
        with pytest.raises(RuntimeError, match="RECOVERY_RETRY_BASELINE_DRIFT"):
            check(state={**current, **drift})
    for extra in ("SUCCESSOR_ADOPTED", "RECOVERY_ADOPTION_RETRY_RECONCILED",
                  "DEPLOY_STOP_INTENT"):
        with pytest.raises(RuntimeError, match="RECOVERY_OUTCOME_RECONCILE_FIRST"):
            check(events=lines(admission, intent, {"phase": extra}))
    for error in ({**failure, "reason": "UNKNOWN"},
                  {**failure, "time": "2026-12-10T00:40:18+00:00"}):
        with pytest.raises(RuntimeError, match="RECOVERY_RETRY_FAILURE_UNVERIFIED"):
            check(error=error)
    with pytest.raises(RuntimeError, match="RECOVERY_RETRY_BASELINE_DRIFT"):
        check(state=saved, ref=old_main)
    with pytest.raises(RuntimeError, match="RECOVERY_RETRY_WITHOUT_REPAIR"):
        check(git_bytes=lambda *_: raw)


def test_sealed_adoption_readback_allows_only_exact_missing_predecessor():
    import component_release_observer as adapter

    old, new, provider = "a"*40, "b"*40, "c"*40
    digest = adapter.retained.DIGEST
    rows = [{**row(), "strategy_id": scope, "consumer_release_commit": old}
            for scope in sorted(obs._SCOPES)]
    before = {"rows": rows, "registrations": [[provider, digest, "existing"]],
              "history": {"bridges": "old", "checkpoints": "same", "transitions": "same"},
              "bridge_rows": [], "other": "preserved"}
    after = {**before, "rows": [{**r, "consumer_release_commit": new} for r in rows],
             "registrations": [[old, digest, "prior"], [new, digest, "candidate"],
                               *before["registrations"]],
             "history": {**before["history"], "bridges": "new"},
             "bridge_rows": [{**r, "previous_release": old, "consumer_release_commit": new,
                              "bridged_at": "2026-12-10T00:31:18+00:00"} for r in rows]}
    adapter._validate_successor_adoption(before, after, old, new, registered_predecessor=True)
    with pytest.raises(RuntimeError, match="REGISTRATION_DELTA"):
        adapter._validate_successor_adoption(before, after, old, new)
    for registrations in (after["registrations"][1:],
                          [[old, "wrong", "prior"], *after["registrations"][1:]],
                          [*after["registrations"], ["d"*40, digest, "unrelated"]],
                          [*after["registrations"], after["registrations"][0]]):
        with pytest.raises(RuntimeError, match="REGISTRATION_DELTA"):
            adapter._validate_successor_adoption(
                before, {**after, "registrations": registrations}, old, new,
                registered_predecessor=True,
            )
    with pytest.raises(RuntimeError, match="CURSOR_ADOPTION"):
        adapter._validate_successor_adoption(
            before, {**after, "rows": [{**after["rows"][0], "frame_number": 99},
                                       after["rows"][1]]}, old, new,
            registered_predecessor=True,
        )


def test_recovery_seal_matches_runtime_owner_contract(tmp_path, monkeypatch):
    import os
    import stat
    from types import SimpleNamespace

    root = tmp_path / "candidate"
    nested = root / "operations"
    nested.mkdir(parents=True)
    root.chmod(0o750)
    nested.chmod(0o750)
    f = nested / "worker.py"
    f.write_bytes(b"worker")
    f.chmod(0o440)
    files = {"operations/worker.py": b"worker"}
    # Real chmod/readback, synthetic root ownership for unprivileged CI.
    def protected(path, **_kw):
        info = path.lstat()
        return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_gid=os.getgid(),
                               st_dev=info.st_dev, st_ino=info.st_ino)

    actual_fstat = os.fstat

    def fstat(fd):
        info = actual_fstat(fd)
        return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_gid=os.getgid(),
                               st_dev=info.st_dev, st_ino=info.st_ino)

    monkeypatch.setattr(obs.host, "_protected", protected)
    monkeypatch.setattr(obs.grp, "getgrnam", lambda _: SimpleNamespace(gr_gid=os.getgid()))
    monkeypatch.setattr(obs.os, "fstat", fstat)
    try:
        with pytest.raises(RuntimeError, match="RECOVERY_ARTIFACT_DIRECTORY"):
            obs._verify_recovery_artifact(root, files)
        with pytest.raises(RuntimeError, match="RECOVERY_ARTIFACT_BYTES"):
            obs._seal_recovery_artifact(root, {"operations/worker.py": b"wrong"})
        assert stat.S_IMODE(root.stat().st_mode) == 0o750
        obs._seal_recovery_artifact(root, files)
        assert stat.S_IMODE(root.stat().st_mode) == stat.S_IMODE(nested.stat().st_mode) == 0o550
        assert f.read_bytes() == b"worker" and stat.S_IMODE(f.stat().st_mode) == 0o440
        obs._verify_recovery_artifact(root, files)
    finally:
        root.chmod(0o750)
        nested.chmod(0o750)


def test_retained_adoption_evidence_requires_exact_failed_invocation_and_snapshot():
    from datetime import UTC, datetime, timedelta

    raw = b"same activation"
    old_main, attempt, main = "a"*40, "b"*40, "c"*40
    at = datetime(2026, 12, 10, tzinfo=UTC)

    def when(seconds):
        return (at + timedelta(seconds=seconds)).isoformat()

    manager = {"InvocationID": "1"*32, "ExecMainPID": "123", "ExecMainStatus": "44",
               "MainPID": "0", "ActiveState": "failed", "SubState": "failed", "Job": "",
               "ExecMainStartTimestamp": "Thu 2026-12-10 00:00:10 UTC",
               "ExecMainExitTimestamp": "Thu 2026-12-10 00:00:12 UTC"}
    saved = {"reviewed_main": old_main, "request_sha256": obs.dep.digest(raw),
             "baseline": {"rows": ["before"]}, "manager": {"InvocationID": "2"*32},
             "neighbors": {"source": 99}}
    adopted = {"rows": ["after"], "owner_count": 0, "observer_locks": 0,
               "owner_pids": [], "financial": {"mainnet": 0}}
    saved_raw, adopted_raw = map(obs.dep.canonical, (saved, adopted))
    current = {**saved, "reviewed_main": main, "baseline": adopted, "manager": manager}

    def lines(*rows):
        return b"".join(obs.dep.canonical(r) + b"\n" for r in rows)

    audit = [{"time": when(2), "status": "BLOCKED_OR_FAILED",
              "reason": obs._MISSING_PREDECESSOR_FAILURE},
             {"time": when(20), "status": "BLOCKED_OR_FAILED",
              "reason": "COMPONENT_ROLLBACK_NOT_VERIFIED"}]
    admission = {"phase": "ADMISSION", "request_sha256": obs.dep.digest(raw),
                 "manifest_sha256": obs.dep.digest(saved_raw), "reviewed_main": old_main}
    intent = {"phase": "SUCCESSOR_ADOPTION_INTENT", "at": when(1),
              "baseline_sha256": obs.dep.digest(obs.dep.canonical(saved["baseline"]))}

    def git(*args):
        if args[0] == "merge-base":
            assert (args[2], args[3]) in ((old_main, attempt), (attempt, main))
            return b""
        return raw if args[1].endswith(":" + obs.stage._REQUEST) else args[1].encode()

    retry = obs.recovery_retry_evidence(
        lines(admission, intent), saved_raw, obs.dep.canonical({**saved, "reviewed_main": attempt}),
        lines(*audit), raw=raw, reviewed_main=attempt, git_bytes=git,
    )
    events = [admission, intent, {"phase": "RECOVERY_ADOPTION_RETRY_RECONCILED",
                                 "at": when(3), **retry},
              {**intent, "at": when(4)}, {"phase": "SUCCESSOR_ADOPTED", "at": when(5),
                                        "adopted_sha256": obs.dep.digest(adopted_raw)}]
    events += [{"phase": phase, "at": when(i+1)}
               for i, phase in enumerate(obs._ADOPTED_FAILURE_PHASES[5:], 5)]
    detail = {"failure_stage": "OWNER_IDENTITY",
              "reason_code": "R06_OLD_ENTRY_SERVICE_EXCLUSIVITY_NOT_PROVEN",
              "exception_type": "R06PublishedEntryBlocked", "exit_status": 44,
              "financial_ready": False, "rollback_proven": False,
              "recovery_disposition": "KNOWN_BLOCKED",
              "failure_origin": [
                  {"file": "operations/monitoring/r06_pg_only_entry.py",
                   "function": "run_pg_only", "line": 1066},
                  {"file": "operations/monitoring/r06_pg_only_entry.py",
                   "function": "_require_exclusive_systemd_owner", "line": 955},
              ]}
    message = {"_SYSTEMD_UNIT": obs._UNIT, "_SYSTEMD_INVOCATION_ID": manager["InvocationID"],
               "_PID": manager["ExecMainPID"], "_UID": "107",
               "MESSAGE": "R06_WORKER_FAILURE " + json.dumps(detail),
               "__REALTIME_TIMESTAMP": str(int((at + timedelta(seconds=12)).timestamp()*1_000_000))}

    def check(state=current, journal=None, log=None, receipt=adopted_raw, audit_rows=None):
        return obs.recovery_adopted_evidence(
            lines(*(events if journal is None else journal)), saved_raw, receipt,
            obs.dep.canonical(state), lines(*(audit if audit_rows is None else audit_rows)),
            lines(message if log is None else log), raw=raw, reviewed_main=main, git_bytes=git,
            uid="107",
        )

    assert check()["adopted_sha256"] == obs.dep.digest(adopted_raw)
    for drift in ({"baseline": {**adopted, "rows": ["changed"]}}, {"neighbors": {"source": 100}},
                  {"manager": {**manager, "MainPID": "123"}}):
        with pytest.raises(RuntimeError, match="RECOVERY_ADOPTED_STATE_DRIFT"):
            check({**current, **drift})
    with pytest.raises(RuntimeError, match="RECOVERY_ADOPTED_OUTCOME_RECONCILE_FIRST"):
        check(journal=[*events, {"phase": "RECOVERY_DIRECTORY_SEAL_INTENT"}])
    with pytest.raises(RuntimeError, match="RECOVERY_CANDIDATE_FAILURE_MISSING"):
        check(log={**message, "_SYSTEMD_INVOCATION_ID": "3"*32})
    with pytest.raises(RuntimeError, match="RECOVERY_ADOPTED_RECEIPT_DRIFT"):
        check(receipt=obs.dep.canonical({**adopted, "rows": []}))
    with pytest.raises(RuntimeError, match="RECOVERY_ADOPTED_ROLLBACK_AUDIT"):
        check(audit_rows=audit[:1])


def test_retained_adoption_branch_never_replays_registration_or_bridge():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(obs.activate_recovery_locked))
    selection = next(node for node in ast.walk(tree) if isinstance(node, ast.If)
                     and isinstance(node.test, ast.Name) and node.test.id == "resume"
                     and any(isinstance(n, ast.Constant) and n.value == "RECOVERY_ADOPTION_REUSED"
                             for item in node.body for n in ast.walk(item)))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "_adopt_successor_with_retry"]
    assert len(calls) == 1
    assert any(calls[0] is n for item in selection.orelse for n in ast.walk(item))
    assert not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and n.func.attr in ("_adopt_successor_with_retry", "_write")
                   for item in selection.body for n in ast.walk(item))
    compile(obs._ACTOR_PROBE, "<actor-contract>", "exec")

def retained_fixture():
    prior, candidate = b"prior", b"candidate"
    identity = {"pid": 200, "ticks": "10"}
    forward = [{"phase": p} for p in obs._CUTOVER_FORWARD]
    forward[4]["process"] = identity
    rollback = [{"phase": p} for p in obs._CUTOVER_ROLLBACK]
    rollback[0]["process"] = identity
    return prior, candidate, identity, forward, rollback


@pytest.mark.parametrize("count", range(1, 8))
def test_retained_observer_forward_each_boundary(count):
    prior, candidate, identity, full, _ = retained_fixture()
    rows = full[:count]
    active = count >= 4
    disk = candidate if count >= 2 else prior
    stale = count < 3
    calls, records = [], []

    def stopped():
        assert not active

    def running():
        assert active
        return identity

    def switch(new):
        nonlocal disk
        assert new and not active
        calls.append("switch")
        disk = candidate

    def reload():
        nonlocal stale
        calls.append("reload")
        stale = False

    def manager():
        assert disk == candidate and not stale

    def start():
        nonlocal active
        assert not active and disk == candidate and not stale
        calls.append("start")
        active = True

    def forbidden():
        pytest.fail("stopped predecessor must never receive a STOP command")

    assert obs._continue_retained_cutover(
        rows, new=True, prior=prior, candidate=candidate, guard=lambda: None,
        disk=lambda: disk, stopped=stopped, running=running, stop=forbidden, switch=switch,
        reload_needed=lambda: stale, reload=reload, manager=manager, start=start,
        record=lambda phase, **fields: records.append({"phase": phase, **fields}),
    ) == identity
    assert calls == (["switch"] if count == 1 else []) + (
        ["reload"] if count < 3 else []
    ) + (["start"] if count < 4 else [])
    obs._retained_cutover_route(rows + records)


@pytest.mark.parametrize("count", range(1, 8))
def test_retained_observer_rollback_never_starts_old_writer(count):
    prior, candidate, identity, forward, rollback = retained_fixture()
    rows = rollback[:count]
    active = count == 1
    disk = prior if count >= 4 else candidate
    stale = count < 5
    calls, records = [], []

    def stopped():
        assert not active

    def running():
        assert active
        return identity

    def stop():
        nonlocal active
        assert active
        calls.append("stop")
        active = False

    def switch(new):
        nonlocal disk
        assert not new and not active
        calls.append("switch")
        disk = prior

    def reload():
        nonlocal stale
        calls.append("reload")
        stale = False

    def manager():
        assert disk == prior and not stale

    def forbidden():
        pytest.fail("old writer must never restart after adoption")

    assert obs._retained_cutover_route(forward[:5] + rows) == (False, rows)
    assert obs._continue_retained_cutover(
        rows, new=False, prior=prior, candidate=candidate, guard=lambda: None,
        disk=lambda: disk, stopped=stopped, running=running, stop=stop, switch=switch,
        reload_needed=lambda: stale, reload=reload, manager=manager, start=forbidden,
        record=lambda phase, **fields: records.append({"phase": phase, **fields}),
    ) is None
    assert calls == (["stop"] if count == 1 else []) + (
        ["switch"] if count < 4 else []
    ) + (["reload"] if count < 5 else [])
    obs._retained_cutover_route(forward[:5] + rows + records)


@pytest.mark.parametrize("written", [True, False])
@pytest.mark.parametrize("new", [True, False])
def test_retained_observer_cas_readback(new, written):
    prior, candidate, identity, forward, rollback = retained_fixture()
    before, target = (prior, candidate) if new else (candidate, prior)
    rows = forward[:2] if new else rollback[:4]
    disk = target if written else before
    calls = []

    def switch(selected):
        nonlocal disk
        assert selected == new and disk == before
        disk = target
        calls.append("switch")

    result = obs._continue_retained_cutover(
        rows, new=new, prior=prior, candidate=candidate, guard=lambda: None,
        disk=lambda: disk, stopped=lambda: None, running=lambda: identity,
        stop=lambda: pytest.fail("repeat stop"), switch=switch,
        reload_needed=lambda: True, reload=lambda: calls.append("reload"),
        manager=lambda: None, start=lambda: calls.append("start"), record=lambda *a, **k: None,
    )
    assert result == (identity if new else None)
    assert calls == ([] if written else ["switch"]) + ["reload"] + (["start"] if new else [])


@pytest.mark.parametrize("fault", [
    "unknown_start", "unknown_stop", "foreign_disk", "unrecorded_binding",
    "completed_binding_drift", "guard_drift", "manager_drift", "changed_process",
    "wrong_order", "rollback_wrong_process", "terminal_reload",
])
def test_retained_observer_unknown_outcome_or_drift_is_not_a_retry(fault):
    prior, candidate, identity, forward, rollback = retained_fixture()
    new = fault not in ("unknown_stop", "rollback_wrong_process", "terminal_reload")
    count = {"unknown_start": 4, "unknown_stop": 2, "foreign_disk": 2,
             "unrecorded_binding": 1, "completed_binding_drift": 3,
             "guard_drift": 1, "manager_drift": 3, "changed_process": 5,
             "wrong_order": 3, "rollback_wrong_process": 1, "terminal_reload": 7}[fault]
    rows = (forward if new else rollback)[:count]
    if fault == "wrong_order":
        rows[-1] = {"phase": "RECOVERY_START_INTENT"}
    disk = candidate if (new and count >= 2) or not new else prior
    if fault == "foreign_disk":
        disk = b"foreign"
    elif fault == "unrecorded_binding":
        disk = candidate
    elif fault in ("completed_binding_drift", "terminal_reload"):
        disk = prior
    calls = []

    def guard():
        if fault == "guard_drift":
            raise RuntimeError("neighbor changed")

    def stopped():
        if fault == "unknown_stop":
            raise RuntimeError("STOP unknown")

    def running():
        if fault == "unknown_start":
            raise RuntimeError("START unknown")
        return {"pid": 999} if fault in ("changed_process", "rollback_wrong_process") else identity

    def manager():
        if fault == "manager_drift":
            raise RuntimeError("manager changed")

    with pytest.raises(RuntimeError):
        obs._continue_retained_cutover(
            rows, new=new, prior=prior, candidate=candidate, guard=guard,
            disk=lambda: disk, stopped=stopped, running=running,
            stop=lambda: calls.append("stop"), switch=lambda _: calls.append("switch"),
            reload_needed=lambda: fault == "terminal_reload",
            reload=lambda: calls.append("reload"), manager=manager,
            start=lambda: calls.append("start"), record=lambda *a, **k: None,
        )
    assert calls == []


@pytest.mark.parametrize("fault", [
    "none", "no_adopted_record", "serialization_retry", "bad_retry", "wrong_receipt",
    "wrong_baseline", "wrong_request", "wrong_preparation", "unknown_phase",
])
def test_retained_adoption_prefix_proves_exact_receipt_before_cutover(fault):
    proof = {"request_sha256": "a", "reviewed_main": "b", "prepared_sha256": "c",
             "receipt_sha256": "d", "baseline": {"rows": ["old"]}}
    proof_raw = obs.dep.canonical(proof)
    adopted = obs.dep.canonical({"rows": ["new"]})
    events = [
        {"phase": "ADMISSION", "retained_cutover_protocol": 1,
         "manifest_sha256": obs.dep.digest(proof_raw), "request_sha256": "a",
         "reviewed_main": "b"},
        {"phase": "SUCCESSOR_ADOPTION_INTENT",
         "baseline_sha256": obs.dep.digest(obs.dep.canonical(proof["baseline"]))},
        {"phase": "SUCCESSOR_ADOPTED", "adopted_sha256": obs.dep.digest(adopted)},
    ]
    kwargs = {"proof_raw": proof_raw, "adopted_raw": adopted, "request_sha": "a",
              "prepared_sha": "c", "receipt_sha": "d"}
    if fault == "no_adopted_record":
        events.pop()
    elif fault in ("serialization_retry", "bad_retry"):
        events.insert(2, {"phase": "SUCCESSOR_ADOPTION_SERIALIZATION_RETRY", "retry_number": 1,
                          "reason": (
                              "COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC=1:"
                              "COMMIT:SerializationFailure:40001:NONE"
                              if fault == "serialization_retry" else "unknown commit"
                          )})
    elif fault == "wrong_receipt":
        events[-1]["adopted_sha256"] = "foreign"
    elif fault == "wrong_baseline":
        events[1]["baseline_sha256"] = "foreign"
    elif fault == "wrong_request":
        kwargs["request_sha"] = "foreign"
    elif fault == "wrong_preparation":
        kwargs["prepared_sha"] = "foreign"
    elif fault == "unknown_phase":
        events[-1]["phase"] = "SUCCESSOR_ADOPTION_FAILED"
    if fault in ("none", "no_adopted_record", "serialization_retry"):
        assert obs._retained_cutover_prefix(events, **kwargs) == []
    else:
        with pytest.raises(RuntimeError):
            obs._retained_cutover_prefix(events, **kwargs)


def test_retained_adoption_rollback_requires_proved_candidate_process():
    _, _, _, forward, rollback = retained_fixture()
    for count in range(1, 5):
        with pytest.raises(RuntimeError, match="RETAINED_ROLLBACK_PROCESS"):
            obs._retained_cutover_route(forward[:count] + rollback[:1])
    with pytest.raises(RuntimeError, match="RETAINED_ROLLBACK_PROCESS"):
        obs._retained_cutover_route(forward[:5] + [
            {**rollback[0], "process": {"pid": 999}},
        ])


def test_retained_protocol_unknown_adoption_never_calls_legacy_admission(tmp_path, monkeypatch):
    from unittest.mock import Mock

    raw = b"activation"
    key = obs.dep.digest(raw)
    journal = tmp_path / ("observer-recovery-" + key + ".jsonl")
    journal.write_bytes(obs.dep.canonical({
        "phase": "ADMISSION", "retained_cutover_protocol": 1,
    }) + b"\n")
    backup = tmp_path / ("observer-recovery-" + key)
    backup.mkdir()
    monkeypatch.setattr(obs.stage, "_successor_request",
                        lambda _: {"component": "ENTRY_OBSERVER"})
    monkeypatch.setattr(obs.os, "geteuid", lambda: 0)
    monkeypatch.setattr(obs.host, "_protected", lambda path, **kw: path.stat())
    old, retained = Mock(), Mock(return_value="COMPONENT_RUNTIME_ACCEPTED")
    monkeypatch.setattr(obs, "_recovery_admission", old)
    monkeypatch.setattr(obs, "_retained_cutover_locked", retained)

    def run():
        return obs.activate_recovery_locked(
            raw, {}, b"prepare", reviewed_main="a"*40, git_bytes=Mock(),
            source_check=Mock(), state_root=tmp_path, backup_root=tmp_path,
            dependency=tmp_path / "dependencies",
        )

    with pytest.raises(RuntimeError, match="RECOVERY_ADOPTION_OUTCOME_UNKNOWN"):
        run()
    retained.assert_not_called()
    old.assert_not_called()
    (backup / "adopted.json").write_bytes(b"{}")
    assert run() == "COMPONENT_RUNTIME_ACCEPTED"
    retained.assert_called_once()
    old.assert_not_called()

@pytest.mark.parametrize("boundary", [
    "adopted_file_only", "binding", "reload", "start", "neighbor_drift", "rollback",
])
def test_retained_observer_adapter_resumes_without_adopting_again(tmp_path, monkeypatch, boundary):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import Mock

    boot = Path("/proc/sys/kernel/random/boot_id")
    if not boot.exists():
        pytest.skip("Linux boot identity")
    raw, prepared, receipt = b"activate", b"prepare", b"receipt"
    key = obs.dep.digest(raw)
    prior, root, dependency = (tmp_path / s for s in ("a"*40, "b"*40, "c"*64))
    main = "d"*40
    bound, unit = b"prior", b"candidate"
    adapter = Mock()
    files = {"COMPONENT_MANIFEST.json": b"candidate manifest"}
    manager = {"InvocationID": "old-invocation", "ExecMainPID": "100"}
    old_status = {"source_commit": prior.name}
    state = {"active": False, "disk": bound, "loaded": bound,
             "neighbor": 700, "crashed": False}
    snapshot_rows = [{**row(), "strategy_id": scope, "consumer_release_commit": root.name}
                     for scope in sorted(obs._SCOPES)]
    before = {"rows": [{**r, "consumer_release_commit": prior.name} for r in snapshot_rows],
              "registrations": [[prior.name, "digest", "prior"]]}
    adopted = {"rows": snapshot_rows, "source": ["old", "p", "ACTIVE"],
               "owner_count": 0, "observer_locks": 0, "owner_pids": [],
               "financial": {"mainnet": 0}}
    adapter._db.return_value = copy.deepcopy(adopted)
    adopted_raw = obs.dep.canonical(adopted)
    neighbor_names = ("neighbor.service", "cripta-gateway-prearm@evidence.service")
    proof = {"request_sha256": key, "prepared_sha256": obs.dep.digest(prepared),
             "reviewed_main": main, "receipt_sha256": obs.dep.digest(receipt),
             "baseline": before, "neighbors": {n: {"pid": 700} for n in neighbor_names},
             "manager": manager, "prior_status": old_status,
             "boot_id": boot.read_text().strip(), "boot_policy": "enabled"}
    proof_raw = obs.dep.canonical(proof)
    journal = tmp_path / ("observer-recovery-" + key + ".jsonl")
    backup = tmp_path / ("observer-recovery-" + key)
    backup.mkdir()
    for name, data in {
        "manifest.json": proof_raw, "adopted.json": adopted_raw, "prior.service": bound,
        "candidate.service": unit, "preparation.json": receipt,
    }.items():
        (backup / name).write_bytes(data)
    (tmp_path / ("successor-" + obs.dep.digest(prepared) + ".json")).write_bytes(receipt)
    events = [
        {"phase": "ADMISSION", "retained_cutover_protocol": 1,
         "request_sha256": key, "manifest_sha256": obs.dep.digest(proof_raw),
         "reviewed_main": main},
        {"phase": "SUCCESSOR_ADOPTION_INTENT",
         "baseline_sha256": obs.dep.digest(obs.dep.canonical(before))},
    ]
    if boundary != "adopted_file_only":
        events.append({"phase": "SUCCESSOR_ADOPTED", "adopted_sha256": obs.dep.digest(adopted_raw)})
    journal.write_bytes(b"".join(obs.dep.canonical(e) + b"\n" for e in events))
    admitted = {"previous": {"producer_commit": "p"}, "prior": prior, "root": root,
                "bound": bound, "unit": unit, "files": files, "adapter": adapter}
    admission = Mock(return_value=admitted)
    monkeypatch.setattr(obs, "_recovery_admission", admission)
    monkeypatch.setattr(obs.stage, "_successor_request", lambda _: {"component": "ENTRY_OBSERVER"})
    monkeypatch.setattr(obs.os, "geteuid", lambda: 0)
    monkeypatch.setattr(obs.stage, "_verify_successor_prepared_receipt", Mock())
    monkeypatch.setattr(obs, "_verify_recovery_artifact", Mock())
    monkeypatch.setattr(obs.host, "_protected", lambda path, **kw: SimpleNamespace(
        st_gid=0, st_mode=0o600, st_size=path.stat().st_size,
    ))
    monkeypatch.setattr(obs.host, "_syncdir", lambda _: None)
    monkeypatch.setattr(obs.host, "_write", lambda path, data, *a: path.write_bytes(data))
    monkeypatch.setattr(obs.stage, "_next_monitor_neighbors", lambda _: (neighbor_names[0],))
    monkeypatch.setattr(obs.host, "_neighbor_unit", lambda _: {"pid": state["neighbor"]})
    monkeypatch.setattr(obs, "stopped_recovery_manager", lambda _: manager)
    monkeypatch.setattr(obs.stage, "_binding_status", lambda _: old_status)
    monkeypatch.setattr(obs.stage, "_unit_file", lambda _: state["disk"])
    monkeypatch.setattr(obs.stage, "_binding_unit", lambda _: {
        "FragmentPath": str(obs._OWNER.unit_path),
        "MainPID": "200" if state["active"] else "0",
        "ActiveState": "active" if state["active"] else "failed",
        "NeedDaemonReload": "yes" if state["disk"] != state["loaded"] else "no",
    })

    def ctl(*args):
        if args[0] == "list-jobs":
            return ""
        if "--value" in args:
            return "enabled"
        if "InvocationID" in args:
            return "InvocationID=old-invocation\nExecMainPID=100\n"
        pytest.fail("unexpected systemd call")

    monkeypatch.setattr(obs.host, "_ctl", ctl)
    monkeypatch.setattr(obs, "_recovery_actor_preflight", Mock())
    monkeypatch.setattr(obs, "socket_preflight", Mock())
    monkeypatch.setattr(obs, "prove_owner", lambda owner, pid: owner == pid == 200)
    identity = {"pid": 200, "ticks": "2000"}

    def loaded(*a, **k):
        assert state["active"] and state["disk"] == state["loaded"] == unit
        return identity

    monkeypatch.setattr(obs, "loaded", loaded)

    def read(*a):
        values = copy.deepcopy(snapshot_rows)
        if state["active"] or "stop" in calls:
            for r in values:
                r["last_publication_id"] += 1
        return {"source_count": 1, "source_owners": [700],
                "owners": [200] if state["active"] else [],
                "source": {"source_session_id": "old", "producer_release_commit": "p",
                           "state": "ACTIVE"},
                "rows": values, "transitions": [], "bridges": "same", "registrations": "same",
                "cursors": [{"external_symbol": sym,
                             "accepted_at": datetime.now(UTC).isoformat()} for sym in obs._SYMBOLS]}

    monkeypatch.setattr(obs, "run_probe", read)
    monkeypatch.setattr(obs, "ReleaseTiming", lambda: SimpleNamespace(
        startup_seconds=120, startup_poll_seconds=2, sample_seconds=1,
        total_seconds=100, stability_seconds=1, max_sample_gap_seconds=45,
    ))
    monkeypatch.setattr(obs.time, "monotonic", Mock(side_effect=range(1000)))
    monkeypatch.setattr(obs.time, "sleep", Mock())
    monkeypatch.setattr(obs, "sample", Mock(side_effect=(
        RuntimeError("test acceptance failure") if boundary == "rollback" else None
    )))
    calls = []

    def crash(action):
        if not state["crashed"] and (
            boundary == action or (boundary == "neighbor_drift" and action == "binding")
        ):
            state["crashed"] = True
            raise KeyboardInterrupt("test controller interruption")

    def switch(*, to_candidate):
        assert not state["active"]
        calls.append("binding" if to_candidate else "restore")
        state["disk"] = unit if to_candidate else bound
        crash("binding")

    def reload():
        assert not state["active"]
        calls.append("reload")
        state["loaded"] = state["disk"]
        crash("reload")

    def start(*, candidate):
        assert candidate and not state["active"] and state["disk"] == state["loaded"] == unit
        calls.append("start")
        state["active"] = True
        crash("start")

    def stop():
        assert state["active"]
        calls.append("stop")
        state["active"] = False

    io = Mock()
    io.switch.side_effect = switch
    io.reload.side_effect = reload
    io.start_owned.side_effect = start
    io.stop_owned.side_effect = stop
    monkeypatch.setattr(obs, "FullUnitComponentBindings", Mock(return_value=io))

    def record(path, phase, **details):
        with path.open("ab") as handle:
            handle.write(obs.dep.canonical({"phase": phase, **details}) + b"\n")

    monkeypatch.setattr(obs.host, "_record", record)

    def run():
        return obs.activate_recovery_locked(
            raw, {"prepare_commit": main}, prepared, reviewed_main=main,
            git_bytes=lambda *a: raw, source_check=Mock(), state_root=tmp_path,
            backup_root=tmp_path, dependency=dependency,
        )

    if boundary == "rollback":
        with pytest.raises(RuntimeError, match="ROLLBACK_VERIFIED"):
            run()
        assert run() == "COMPONENT_GENERATION_ROLLED_BACK"
        assert calls == ["binding", "reload", "start", "stop", "restore", "reload"]
        assert not state["active"] and state["disk"] == bound
    elif boundary == "adopted_file_only":
        assert run() == "COMPONENT_RUNTIME_ACCEPTED"
        assert calls == ["binding", "reload", "start"]
    else:
        with pytest.raises(KeyboardInterrupt):
            run()
        if boundary == "neighbor_drift":
            state["neighbor"] = 701
            with pytest.raises(RuntimeError, match="RETAINED_NEIGHBOR_OR_BOOT_DRIFT"):
                run()
            assert calls == ["binding"]
        else:
            assert run() == "COMPONENT_RUNTIME_ACCEPTED"
            assert run() == "COMPONENT_ALREADY_ACCEPTED"
            assert calls == ["binding", "reload", "start"]
    adapter._adopt_successor_with_retry.assert_not_called()
    assert (backup / "adopted.json").read_bytes() == adopted_raw
    assert all(call.kwargs["retained_bound"] == bound for call in admission.call_args_list)

def test_running_observer_request_requires_live_predecessor():
    plan = dict(schema_version=6, operation="PREPARE_SEALED_SUCCESSOR",
                component="ENTRY_OBSERVER", source_commit="a"*40, baseline_commit="b"*40,
                dependency_digest="c"*64, prior_manifest_sha256="d"*64,
                prior_unit_sha256="e"*64, prior_binding_main="f"*40,
                prior_binding_request_sha256="1"*64, observer_successor_mode="RUNNING")
    raw = obs.dep.canonical(plan)
    assert obs.stage._successor_request(raw) == plan
    assert json.loads(obs.stage._successor_prepared_receipt(
        raw, manifest=b"manifest", candidate_unit=b"unit", prior_pid=123,
    ))["activation_authority"] is False
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_PID"):
        obs.stage._successor_prepared_receipt(
            raw, manifest=b"manifest", candidate_unit=b"unit", prior_pid=0,
        )
    for broken in ({**plan, "observer_successor_mode": "RECOVERY"},
                   {**plan, "component": "GATEWAY"},
                   {**plan, "observer_successor_mode": None}):
        with pytest.raises(RuntimeError, match="SUCCESSOR_OBSERVER_MODE"):
            obs.stage._successor_request(obs.dep.canonical(broken))


@pytest.mark.parametrize("fault", ["none", "lock", "prior", "missing", "no_delta"])
def test_running_observer_package_uses_exact_git_closure(monkeypatch, fault):
    baseline, target, digest = "a"*40, "b"*40, "c"*64
    dependency = Path("/srv/cripta/components/dependencies") / digest
    source = {
        obs._ENTRY: b"old", obs._LOCK: b"locked", obs._UNIT_SOURCE: b"template",
        "src/bybit_workbench/__init__.py": b"",
    }
    candidate = {**source, obs._ENTRY: b"new",
                 "src/bybit_workbench/new_module.py": b"new module"}
    manifest = obs.dep.canonical({
        "schema": obs._RUNNING_SCHEMA, "component": "ENTRY_OBSERVER",
        "source_commit": baseline, "producer_commit": "d"*40, "migrations": "NONE",
        "dependency_lock_sha256": obs.dep.digest(source[obs._LOCK]),
        "source_sha256": {p: obs.dep.digest(data) for p, data in source.items()},
    })
    plan = {"component": "ENTRY_OBSERVER", "source_commit": target, "baseline_commit": baseline,
            "dependency_digest": digest, "prior_manifest_sha256": obs.dep.digest(manifest),
            "prior_unit_sha256": obs.dep.digest(b"prior"), "observer_successor_mode": "RUNNING"}
    if fault == "lock":
        candidate[obs._LOCK] = b"changed lock"
    elif fault == "prior":
        source[obs._ENTRY] = b"unreviewed"
    elif fault == "missing":
        del candidate[obs._ENTRY]
    elif fault == "no_delta":
        candidate = dict(source)

    def git(*args):
        if args[0] == "merge-base":
            return b""
        assert args[0] == "archive"
        return args[2].encode()

    monkeypatch.setattr(obs.host, "archive_files",
                        lambda raw: dict(source if raw == baseline.encode() else candidate))
    monkeypatch.setattr(obs, "observer_sealed_successor_binding", lambda *args: b"candidate")
    if fault != "none":
        with pytest.raises(RuntimeError, match="RUNNING_"):
            obs.running_successor_files(plan, manifest, b"prior", dependency=dependency,
                                       reviewed_main=target, git_bytes=git)
        return
    files, unit = obs.running_successor_files(
        plan, manifest, b"prior", dependency=dependency, reviewed_main=target, git_bytes=git,
    )
    assert unit == b"candidate"
    assert files[obs._ENTRY] == b"new"
    assert files["src/bybit_workbench/new_module.py"] == b"new module"
    assert files[obs._LOCK] == b"locked"
    meta = json.loads(files["COMPONENT_MANIFEST.json"])
    assert meta["previous_manifest_sha256"] == plan["prior_manifest_sha256"]
    assert meta["migrations"] == "NONE"
    assert meta["unit_sha256"] == obs.dep.digest(unit)
    assert meta["producer_commit"] == "d"*40

def _running_switch_fixture(previous="c", target="next"):
    before = dict(source={"source_session_id": "old", "producer_release_commit": "p",
                          "state": "ACTIVE"}, source_count=1, source_owners=[1],
                  owners=[], rows=[{**row(), "strategy_id": s,
                                    "consumer_release_commit": previous}
                                   for s in sorted(obs._SCOPES)],
                  transitions=[], registrations="unchanged", bridges="historical")
    after = copy.deepcopy(before)
    for item in after["rows"]:
        item["consumer_release_commit"] = target
    return before, after


@pytest.mark.parametrize("fault", ["none", "legacy", "history", "cursor", "owner", "epoch"])
def test_running_transfer_readback_preserves_legacy_and_exact_cursor(fault):
    before, after = _running_switch_fixture()
    if fault == "legacy":
        after["registrations"] = "changed"
    elif fault == "history":
        after["bridges"] = "new"
    elif fault == "cursor":
        after["rows"][0]["frame_index"] += 1
    elif fault == "owner":
        after["owners"] = [2]
    elif fault == "epoch":
        after["source"]["source_session_id"] = "new"
    if fault == "none":
        obs.verify_running_handoff(before, after, previous="c", target="next")
    else:
        with pytest.raises(RuntimeError, match="RUNNING_HANDOFF"):
            obs.verify_running_handoff(before, after, previous="c", target="next")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("interrupt", ["none", "stop", "transfer", "switch", "reload", "start"])
def test_running_observer_switch_reconciles_without_replaying_side_effects(interrupt, reverse):
    previous, target = ("next", "c") if reverse else ("c", "next")
    before, adopted = _running_switch_fixture(previous, target)
    identity, candidate = {"pid": 12}, {"pid": 13}
    current = {"process": identity, "db": before, "unit": b"prior", "reload": False}
    calls, events = [], []
    live_before = {**before, "owners": [2]}

    def effect(name, **changes):
        calls.append(name)
        current.update(changes)
        if interrupt == name:
            raise OSError("lost response")

    def capture(commit):
        assert current["process"] == (candidate if commit == target else identity)
        return current["process"], {**current["db"], "owners": [2]}

    def record(phase, **details):
        events.append({"phase": phase, **details})

    def reconcile(expected):
        assert expected == before and current["db"] == adopted

    args = dict(prefix="RUNNING_ROLLBACK_" if reverse else "RUNNING_", previous=previous,
                target=target, reference=live_before, prior_process=identity,
                prior_unit=b"prior", target_unit=b"candidate",
                guard=lambda: None, capture=capture, stopped=lambda: current["db"],
                stop=lambda: effect("stop", process=None),
                transfer=lambda _: effect("transfer", db=adopted), reconcile=reconcile,
                disk=lambda: current["unit"],
                switch=lambda: effect("switch", unit=b"candidate", reload=True),
                reload_needed=lambda: current["reload"],
                reload=lambda: effect("reload", reload=False), manager=lambda: None,
                start=lambda: effect("start", process=candidate), record=record)
    if interrupt != "none":
        with pytest.raises(OSError):
            obs._continue_running_switch([], **args)
    assert obs._continue_running_switch(list(events), **args)[0] == candidate
    assert calls == ["stop", "transfer", "switch", "reload", "start"]
    assert len(events) == len(obs._RUNNING_STEPS)
    assert obs._continue_running_switch(list(events), **args)[0] == candidate
    assert len(calls) == 5


def test_running_observer_directed_admission_checks_both_directions():
    calls = []

    def admit(**kwargs):
        calls.append(kwargs)
        forward = kwargs["direction"] == "FORWARD"
        return dict(previous_generation="a" if forward else "b",
                    target_generation="b" if forward else "a",
                    previous_receipt_sha256=("1" if forward else "2")*64,
                    target_receipt_sha256=("2" if forward else "1")*64)

    args = dict(key="c"*64, old="a"*40, target="b"*40,
                manifests={"a"*40: b"old", "b"*40: b"new"}, session="d"*32, producer="e"*40)
    specs = obs._directed_specs(admit=admit, **args)
    assert specs["FORWARD"]["previous"] == specs["ROLLBACK"]["target"] == "a"*40
    assert calls[0]["component"] == calls[1]["component"] == "ENTRY_OBSERVER"
    with pytest.raises(RuntimeError, match="RUNNING_DIRECTED_ADMISSION"):
        obs._directed_specs(admit=lambda **_: {}, **args)

def test_running_observer_preinitial_admission_is_artifact_bound():
    args = dict(key="c"*64, old="a"*40, target="b"*40,
                manifests={"a"*40: b"old", "b"*40: b"new"}, session="d"*32, producer="e"*40)

    def admit(**kwargs):
        return {**{k: kwargs[k] for k in ("previous_manifest_sha256", "target_manifest_sha256")},
                "observation_sha256": "1"*64, "prepare_receipt_sha256": "2"*64}

    specs = obs._preinitial_specs(admit=admit, **args)
    assert specs["FORWARD"]["target_manifest_sha256"] == specs["ROLLBACK"][
        "previous_manifest_sha256"]
    assert specs["FORWARD"]["observation_sha256"] == specs["ROLLBACK"]["observation_sha256"]
    assert not any("generation" in k for k in specs["FORWARD"])
    with pytest.raises(RuntimeError, match="RUNNING_DIRECTED_ADMISSION"):
        obs._directed_specs(admit=admit, **args)
    with pytest.raises(RuntimeError, match="RUNNING_PREINITIAL_ADMISSION"):
        obs._preinitial_specs(admit=lambda **kw: {**admit(**kw),
                                                 "target_manifest_sha256": "f"*64}, **args)
    with pytest.raises(RuntimeError, match="RUNNING_PREINITIAL_ROLLBACK_LINEAGE"):
        obs._preinitial_specs(
            admit=lambda **kw: {**admit(**kw), "prepare_receipt_sha256":
                                ("2" if kw["direction"] == "FORWARD" else "3")*64}, **args,
        )
    assert "p90_r06_preinitial_cursor_transfers" in obs._PREINITIAL_CHILD
    assert "p90_r06_directed_cursor_transfers" not in obs._PREINITIAL_CHILD
    compile(obs._PREINITIAL_CHILD, "<preinitial-child>", "exec")


def _failed_start_fields():
    return dict(Id=obs._UNIT, ActiveState="failed", SubState="failed", MainPID="0",
                NRestarts="0", Job="", InvocationID="b"*32, ExecMainPID="13",
                ExecMainCode="1", ExecMainStatus="44", ExecMainStartTimestampMonotonic="101",
                ExecMainExitTimestampMonotonic="102")


@pytest.mark.parametrize("patch", [
    {}, {"InvocationID": "a"*32}, {"Job": "123"}, {"NRestarts": "1"},
    {"ExecMainStartTimestampMonotonic": "99"}, {"ExecMainExitTimestampMonotonic": "104"},
    {"ExecMainStatus": "0"}, {"ActiveState": "activating"}, {"MainPID": "13"},
])
def test_running_start_failure_requires_exact_new_terminal_invocation(patch):
    marker = {"invocation": "a"*32, "started_us": 100}
    fields = {**_failed_start_fields(), **patch}
    assert obs.known_running_start_failure(marker, fields, now_us=103) is (not patch)


@pytest.mark.parametrize("lost", [False, True])
def test_running_start_failure_rolls_back_stopped_candidate_without_second_stop(lost):
    before, adopted = _running_switch_fixture()
    current = {"db": before, "unit": b"prior", "reload": False, "process": {"pid": 12}}
    events, calls = [], []
    fields = _failed_start_fields()
    marker = {"invocation": "a"*32, "started_us": 100}

    def capture(commit):
        assert current["process"] is not None
        return current["process"], {**current["db"], "owners": [2]}

    def start_failed():
        calls.append("candidate_start")
        current["process"] = None
        raise OSError("lost") if lost else RuntimeError("known failure")

    def switch(unit):
        current.update(unit=unit, reload=True)

    def record(phase, **details):
        events.append({"phase": phase, **details})

    def failure(saved):
        assert saved == marker
        return obs._RunningStartFailed(fields, current["db"])

    def verify(expected, actual):
        assert expected == actual

    common = dict(guard=lambda: None, capture=capture, stopped=lambda: current["db"],
                  disk=lambda: current["unit"], reload_needed=lambda: current["reload"],
                  reload=lambda: current.update(reload=False), manager=lambda: None,
                  record=record)
    with pytest.raises(obs._RunningStartFailed):
        obs._continue_running_switch(
            [], prefix="RUNNING_", previous="c", target="next", reference=before,
            prior_process={"pid": 12}, prior_unit=b"prior", target_unit=b"candidate",
            stop=lambda: (calls.append("stop"), current.update(process=None)),
            transfer=lambda _: current.update(db=adopted),
            reconcile=lambda expected: verify(expected, before),
            switch=lambda: switch(b"candidate"), start=start_failed,
            start_marker=lambda: marker, failed_start=failure, **common,
        )
    assert len(events) == 9
    with pytest.raises(obs._RunningStartFailed):
        obs._continue_running_switch(
            list(events), prefix="RUNNING_", previous="c", target="next", reference=before,
            prior_process={"pid": 12}, prior_unit=b"prior", target_unit=b"candidate",
            stop=lambda: pytest.fail("repeat stop"), transfer=lambda _: pytest.fail("repeat CAS"),
            reconcile=lambda _: None, switch=lambda: pytest.fail("repeat binding"),
            start=lambda: pytest.fail("repeat start"), start_marker=lambda: marker,
            failed_start=failure, **common,
        )

    def prior_start():
        calls.append("prior_start")
        current["process"] = {"pid": 14}

    identity, _ = obs._continue_running_switch(
        [], prefix="RUNNING_ROLLBACK_", previous="next", target="c", reference=adopted,
        prior_process={"pid": 13}, prior_unit=b"candidate", target_unit=b"prior",
        stop=lambda: pytest.fail("already stopped"), transfer=lambda _: current.update(db=before),
        reconcile=lambda expected: verify(expected, adopted), switch=lambda: switch(b"prior"),
        start=prior_start, stopped_prior=lambda: current["db"], **common,
    )
    assert identity == {"pid": 14}
    assert calls == ["stop", "candidate_start", "prior_start"]
    assert current["db"] == before


def test_running_no_progress_requires_fresh_advancing_upstream():
    initial, _ = _running_switch_fixture()
    initial["publication_head"] = dict(source_session_id="old", producer_release_commit="p",
                                       publication_id=11, as_of_second="2026-12-08T01:00:01+00:00")
    current = copy.deepcopy(initial)
    now = obs.stamp(initial["publication_head"]["as_of_second"])
    with pytest.raises(RuntimeError, match="UPSTREAM_PROGRESS_UNVERIFIED"):
        obs.running_progress(initial, current, now=now)
    current["publication_head"]["publication_id"] = 12
    with pytest.raises(RuntimeError, match="RUNNING_NO_PROGRESS"):
        obs.running_progress(initial, current, now=now)
    for item in current["rows"]:
        item["last_publication_id"] = 12
    obs.running_progress(initial, current, now=now)

@pytest.mark.parametrize("boundary", [
    "accepted", "start_failed", "late_start_failure", "lost_transfer",
    "lost_start", "unknown_start", "neighbor_drift",
])
def test_running_observer_full_adapter_durable_acceptance(tmp_path, monkeypatch, boundary):
    """Real adapter and journal; systemd and PG effects are controlled test doubles."""
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import Mock

    if not Path("/proc/sys/kernel/random/boot_id").exists():
        pytest.skip("Linux boot identity")
    raw, prepared = b"activation", b"preparation"
    key, main = obs.dep.digest(raw), "d"*40
    old, root, dependency = (tmp_path / s for s in ("a"*40, "b"*40, "c"*64))
    bound, unit = b"old unit", b"new unit"
    manifest, new_manifest = b"old manifest", b"new manifest"
    receipt = obs.dep.canonical({"prior_pid": 12})
    (tmp_path / ("successor-" + obs.dep.digest(prepared) + ".json")).write_bytes(receipt)
    journal = tmp_path / ("observer-successor-" + key + ".jsonl")
    backup = tmp_path / ("observer-successor-" + key)
    state = {"pid": 12, "next_pid": 13, "disk": bound, "loaded": bound,
             "consumer": old.name, "publication": 11, "invocation": "a"*32,
             "failed": False, "neighbor": 701, "interrupted": False,
             "start_us": 1, "exit_us": 0, "exec_pid": 12}
    calls, audit = [], {}
    clock = iter(range(1000000, 2000000))
    last_clock = [1000000]

    def monotonic_ns():
        last_clock[0] = next(clock)
        return last_clock[0] * 1000

    def snapshot():
        if state["pid"] >= 13:
            state["publication"] += 1
        return {
            "source_count": 1, "source_owners": [701],
            "source": {"source_session_id": "old", "producer_release_commit": "p",
                       "state": "ACTIVE"},
            "owners": [state["pid"]] if state["pid"] else [],
            "rows": [{**row(), "strategy_id": scope,
                      "consumer_release_commit": state["consumer"],
                      "last_publication_id": state["publication"]}
                     for scope in sorted(obs._SCOPES)],
            "sessions": [], "transitions": [], "bridges": "legacy-bridges",
            "registrations": "legacy-registration",
            "cursors": [{"external_symbol": s, "accepted_at": datetime.now(UTC).isoformat()}
                        for s in obs._SYMBOLS],
        }

    verify_prior = Mock()
    monkeypatch.setattr(obs, "_running_successor_inputs", lambda *a, **k: {
        "old": old, "root": root, "files": {"COMPONENT_MANIFEST.json": new_manifest},
        "unit": unit, "bound": bound, "previous_manifest": manifest, "producer_commit": "p",
        "verify_prior": verify_prior, "plan": {"prior_manifest_sha256": obs.dep.digest(manifest)},
    })
    monkeypatch.setattr(obs.os, "geteuid", lambda: 0)
    monkeypatch.setattr(obs.stage, "_verify_successor_prepared_receipt", Mock())
    monkeypatch.setattr(obs, "_verify_recovery_artifact", Mock())
    monkeypatch.setattr(obs.host, "_protected", lambda path, **kw: SimpleNamespace(
        st_size=path.stat().st_size, st_gid=0, st_mode=0o600,
    ))
    monkeypatch.setattr(obs.host, "_syncdir", lambda _: None)
    monkeypatch.setattr(obs.host, "_write", lambda path, data, *a: path.write_bytes(data))
    monkeypatch.setattr(obs.host, "_release_backup", lambda *a, **k: {"verified": True})
    monkeypatch.setattr(obs.stage, "_next_monitor_neighbors", lambda _: ("neighbor.service",))
    monkeypatch.setattr(obs.host, "_neighbor_unit", lambda _: {"pid": state["neighbor"]})
    monkeypatch.setattr(obs.stage, "_binding_status", lambda _: {})
    monkeypatch.setattr(obs.stage, "_unit_file", lambda _: state["disk"])
    monkeypatch.setattr(obs, "_recovery_actor_preflight", Mock())
    monkeypatch.setattr(obs, "socket_preflight", Mock())
    monkeypatch.setattr(obs, "sample", Mock())
    monkeypatch.setattr(obs.time, "monotonic_ns", monotonic_ns)
    monkeypatch.setattr(obs.time, "monotonic", Mock(side_effect=range(10000)))
    monkeypatch.setattr(obs.time, "sleep", Mock())
    monkeypatch.setattr(obs, "ReleaseTiming", lambda: SimpleNamespace(
        startup_seconds=120, startup_poll_seconds=2, sample_seconds=1,
        total_seconds=100, stability_seconds=2, max_sample_gap_seconds=45,
        receipt=lambda: {"test_timing": 1},
    ))

    def check_backup(path, proof, bindings):
        assert (path / "manifest.json").read_bytes() == proof
        assert all((path / name).read_bytes() == data for name, data in bindings.items())

    monkeypatch.setattr(obs.host, "_verify_rollback_checkpoint", check_backup)

    def binding_fields(_):
        return {"MainPID": str(state["pid"]), "NRestarts": "0",
                "ActiveState": "active" if state["pid"] else (
                    "failed" if state["failed"] else "inactive"),
                "SubState": "running" if state["pid"] else (
                    "failed" if state["failed"] else "dead"),
                "NeedDaemonReload": "yes" if state["disk"] != state["loaded"] else "no"}

    monkeypatch.setattr(obs.stage, "_binding_unit", binding_fields)

    def ctl(*args):
        if args[0] == "list-jobs":
            return ""
        assert "--value" in args
        return "enabled"

    monkeypatch.setattr(obs.host, "_ctl", ctl)

    def fail_candidate():
        state.update(pid=0, failed=True, exit_us=monotonic_ns() // 1000)

    def start_fields():
        fields = binding_fields(None)
        return {"Id": obs._UNIT, **{k: fields[k] for k in (
            "ActiveState", "SubState", "MainPID", "NRestarts")},
            "Job": "", "InvocationID": state["invocation"],
            "ExecMainPID": str(state["exec_pid"]), "ExecMainCode": "1",
            "ExecMainStatus": "44" if state["failed"] else "0",
            "ExecMainStartTimestampMonotonic": str(state["start_us"]),
            "ExecMainExitTimestampMonotonic": str(state["exit_us"])}

    monkeypatch.setattr(obs, "_running_start_fields", start_fields)

    def loaded(plan, location, *a, **kw):
        if boundary == "late_start_failure" and location == root and state["pid"] == 13:
            fail_candidate()
        if not state["pid"]:
            raise RuntimeError("COMPONENT_HOST_PROCESS_NOT_RUNNING")
        assert state["disk"] == state["loaded"]
        assert state["consumer"] == plan["source_commit"] == location.name
        return {"pid": state["pid"], "ticks": str(state["pid"]*10), "commit": location.name,
                "restarts": "0"}

    monkeypatch.setattr(obs, "loaded", loaded)
    monkeypatch.setattr(obs, "prove_owner",
                        lambda backend, pid: pytest.fail("owner drift") if backend != pid else None)

    def probe(_dependency, _root, program, **kw):
        if program == obs._RUNNING_DB:
            return snapshot()
        assert program == obs._DIRECTED_CHILD
        mode, spec_raw, rows_raw = kw["args"]
        spec, expected = json.loads(spec_raw), json.loads(rows_raw)
        assert spec["request_sha256"] == key
        if mode == "TRANSFER":
            assert not state["pid"]
            assert snapshot()["rows"] == expected and spec["direction"] not in audit
            calls.append("transfer:" + spec["direction"])
            audit[spec["direction"]] = copy.deepcopy(expected)
            state["consumer"] = spec["target"]
            if boundary == "lost_transfer" and not state["interrupted"]:
                state["interrupted"] = True
                raise OSError("lost COMMIT response")
        elif mode == "RECONCILE":
            assert not state["pid"]
            assert audit[spec["direction"]] == expected
            assert state["consumer"] == spec["target"]
        else:
            assert mode == "PREFLIGHT" and state["pid"] == 12
        return {"state": mode, "request_sha256": key, "direction": spec["direction"]}

    monkeypatch.setattr(obs, "run_probe", probe)

    class Bindings:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def _verify_stop_scope(self):
            pass

        def _verify_observer_recovery_manager(self):
            assert state["disk"] == state["loaded"]

        def stop_owned(self):
            assert state["pid"]
            calls.append("stop")
            state.update(pid=0, failed=False)

        def switch(self, *, to_candidate):
            assert not state["pid"]
            state["disk"] = unit if to_candidate else bound
            calls.append("binding" if to_candidate else "restore")
            if boundary == "neighbor_drift" and to_candidate:
                state["neighbor"] += 1

        def reload(self):
            assert not state["pid"]
            state["loaded"] = state["disk"]
            calls.append("reload")

        def start_owned(self, *, candidate):
            assert not state["pid"] and state["disk"] == state["loaded"]
            assert state["consumer"] == (root.name if candidate else old.name)
            calls.append("candidate_start" if candidate else "prior_start")
            if boundary == "unknown_start" and candidate:
                raise OSError("unknown before execution")
            pid = state["next_pid"]
            state.update(pid=pid, next_pid=pid+1, exec_pid=pid, failed=False,
                         invocation=("b" if candidate else "c")*32,
                         start_us=monotonic_ns() // 1000, exit_us=0)
            if boundary == "start_failed" and candidate:
                fail_candidate()
                raise RuntimeError("candidate exited")
            if boundary == "lost_start" and candidate:
                raise OSError("lost START response")

    monkeypatch.setattr(obs, "FullUnitComponentBindings", Bindings)

    def record(path, phase, **details):
        with path.open("ab") as handle:
            handle.write(obs.dep.canonical({"phase": phase, **details}) + b"\n")

    monkeypatch.setattr(obs.host, "_record", record)

    def admit(**fields):
        assert fields["request_sha256"] == key
        forward = fields["direction"] == "FORWARD"
        assert fields["previous_manifest_sha256"] == obs.dep.digest(
            manifest if forward else new_manifest)
        return {"previous_generation": "g1" if forward else "g2",
                "target_generation": "g2" if forward else "g1",
                "previous_receipt_sha256": ("1" if forward else "2")*64,
                "target_receipt_sha256": ("2" if forward else "1")*64}

    def run():
        return obs.activate_running_locked(
            raw, {"prepare_commit": main}, prepared, reviewed_main=main,
            git_bytes=lambda *a: raw, source_check=Mock(), state_root=tmp_path,
            backup_root=tmp_path, dependency=dependency, admit=admit,
        )

    if boundary in ("start_failed", "late_start_failure"):
        with pytest.raises(RuntimeError, match="ROLLBACK_VERIFIED"):
            run()
        assert run() == "COMPONENT_GENERATION_ROLLED_BACK"
        assert calls == ["stop", "transfer:FORWARD", "binding", "reload",
                         "candidate_start", "transfer:ROLLBACK", "restore", "reload",
                         "prior_start"]
        assert state["consumer"] == old.name and state["disk"] == bound
    elif boundary == "unknown_start":
        with pytest.raises(OSError, match="unknown"):
            run()
        with pytest.raises(RuntimeError, match="PROCESS_NOT_RUNNING"):
            run()
        assert calls.count("candidate_start") == 1 and "prior_start" not in calls
        assert state["consumer"] == root.name
    elif boundary == "neighbor_drift":
        with pytest.raises(RuntimeError, match="NEIGHBOR_OR_BOOT_DRIFT"):
            run()
        with pytest.raises(RuntimeError, match="NEIGHBOR_OR_BOOT_DRIFT"):
            run()
        assert calls == ["stop", "transfer:FORWARD", "binding"]
    else:
        if boundary in ("lost_transfer", "lost_start"):
            with pytest.raises(OSError):
                run()
        assert run() == "COMPONENT_RUNTIME_ACCEPTED"
        assert run() == "COMPONENT_ALREADY_ACCEPTED"
        assert calls == ["stop", "transfer:FORWARD", "binding", "reload", "candidate_start"]
        assert state["consumer"] == root.name and state["disk"] == unit
    assert journal.exists() and backup.is_dir()
    assert verify_prior.call_count > 0


def test_running_successor_import_requires_directed_child_entrypoints(monkeypatch, tmp_path):
    import sys
    from types import ModuleType

    root = tmp_path
    resume = ModuleType("operations.monitoring.r06_entry_resume")
    resume.__file__ = str(root / "operations/monitoring/r06_entry_resume.py")
    worker = ModuleType("operations.monitoring.r06_pg_only_entry")
    worker._bundles = lambda db: ()
    import operations.monitoring as monitoring

    monkeypatch.setitem(sys.modules, resume.__name__, resume)
    monkeypatch.setitem(sys.modules, worker.__name__, worker)
    monkeypatch.setattr(monitoring, "r06_entry_resume", resume, raising=False)
    resume._require_safe_existing_checkpoint_bridge = lambda db: None
    namespace = {"Path": Path, "root": root}
    assert obs._RUNNING_IMPORT.count(obs._DIRECTED_IMPORTS) == 1
    assert obs._DIRECTED_IMPORTS not in obs._IMPORT
    assert obs._RUNNING_IMPORT.index(obs._DIRECTED_IMPORTS) < obs._RUNNING_IMPORT.index(
        "print(json.dumps"
    )
    with pytest.raises(ImportError, match="DirectedCursorTransfer"):
        exec(compile(obs._DIRECTED_IMPORTS, "<directed-import-test>", "exec"), namespace)
    for name in (
        "DirectedCursorTransfer", "transfer_directed_cursors", "reconcile_directed_cursors",
    ):
        setattr(resume, name, lambda *args: None)
    exec(compile(obs._DIRECTED_IMPORTS, "<directed-import-test>", "exec"), namespace)
    resume.__file__ = str(root / "foreign.py")
    with pytest.raises(AssertionError):
        exec(compile(obs._DIRECTED_IMPORTS, "<directed-import-test>", "exec"), namespace)

@pytest.mark.parametrize("fault", [None, "ahead", "stale", "not_ready", "foreign_epoch"])
def test_running_predecessor_pairs_status_before_db_snapshot(monkeypatch, fault):
    """A newer file after the DB observation is not evidence of a stale owner."""
    now = 1800000000.0
    timestamp = obs.datetime.fromtimestamp(now - 1, obs.UTC).isoformat()
    status = {
        "service": obs._UNIT, "source_commit": "c", "observer_epoch_id": "old",
        "observer_ready": True, "state": "R06_PG_NO_ORDER_SOURCE_ONLY",
        "trading_effect": "NONE", "active_strategies": 2, "symbols": sorted(obs._SYMBOLS),
        "updated_at": timestamp, "sensor_status": {
            "publication_id": 11, "native_pg_delivery_scope": "R06_NO_ORDER_ENTRY_DECISION_ONLY",
        },
    }
    if fault == "ahead":
        status["sensor_status"]["publication_id"] = 12
    elif fault == "stale":
        status["updated_at"] = obs.datetime.fromtimestamp(now - 31, obs.UTC).isoformat()
    elif fault == "not_ready":
        status["observer_ready"] = False
    elif fault == "foreign_epoch":
        status["observer_epoch_id"] = "foreign"
    snapshot = {
        "source_count": 1, "source_owners": [701], "owners": [12],
        "source": {"source_session_id": "old", "producer_release_commit": "p", "state": "ACTIVE"},
        "rows": [{**row(), "strategy_id": scope, "checked_at": timestamp}
                 for scope in sorted(obs._SCOPES)],
        "cursors": [{"external_symbol": symbol, "accepted_at": timestamp}
                    for symbol in obs._SYMBOLS],
    }
    fields = {"ActiveState": "active", "SubState": "running", "NRestarts": "0"}
    identity = {"pid": 12, "commit": "c", "ticks": 100}
    reads = []

    def read_status(_):
        reads.append("status")
        return copy.deepcopy(status)

    def read_db(*_):
        reads.append("db")
        # The writer can publish the next committed checkpoint before the
        # reader returns its earlier, perfectly fresh DB snapshot.
        status["sensor_status"]["publication_id"] += 1
        return snapshot

    monkeypatch.setattr(obs.time, "time", lambda: now)
    monkeypatch.setattr(obs.stage, "_binding_unit", lambda _: fields)
    monkeypatch.setattr(obs.stage, "_unit_file", lambda _: b"unit")
    monkeypatch.setattr(obs.host, "_ctl", lambda *a: "")
    monkeypatch.setattr(obs, "loaded", lambda *a, **k: identity)
    monkeypatch.setattr(obs.stage, "_binding_status", read_status)
    monkeypatch.setattr(obs, "run_probe", read_db)
    monkeypatch.setattr(obs, "prove_owner", lambda owner, pid: owner == pid == 12)
    package = {"old": Path("c"), "producer_commit": "p", "bound": b"unit"}
    if fault is None:
        actual, evidence = obs._read_running_predecessor(package, Path("dependency"))
        assert actual == {**identity, "restarts": "0"}
        assert evidence is snapshot
    else:
        with pytest.raises(RuntimeError, match="OBSERVER_READY_PENDING"):
            obs._read_running_predecessor(package, Path("dependency"))
    assert reads == ["status", "db"]


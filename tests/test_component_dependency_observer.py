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

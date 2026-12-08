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

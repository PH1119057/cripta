"""Retained Observer adapter selection and scoped whole-unit rollback."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
observer = importlib.import_module("component_release_observer")
runtime = importlib.import_module("component_release_runtime")


def test_reviewed_observer_request_only_retained_owner():
    plan = observer.parse_observer_request(json.dumps({
        "schema_version": 1, "component": "ENTRY_OBSERVER",
        "payload": observer.retained.PAYLOAD, "baseline": observer.retained.PREVIOUS,
        "producer": observer.retained.PRODUCER, "manifest_sha256": "a" * 64,
        "retained_journal_sha256": observer.retained.JOURNAL_SHA256,
        "source_session": "a" * 32,
    }).encode())
    assert plan["component"] == "ENTRY_OBSERVER"
    for patch in (
        {"component": "PRIVATE_RUNTIME"}, {"payload": "f" * 40},
        {"retained_journal_sha256": "a" * 64}, {"source_session": "../etc"},
        {"command": "arbitrary"},
    ):
        with pytest.raises(RuntimeError, match="OBSERVER_"):
            observer.parse_observer_request(json.dumps({**plan, **patch}).encode())


def test_observer_whole_unit_binding_only_exact_unit(tmp_path, monkeypatch):
    old, new = b"[Service]\nold\n", b"[Service]\nnew\n"
    monkeypatch.setattr(observer.historical, "build_unit", lambda data: new if data == old else b"")
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    actor = observer.ObserverUnitBindings(
        commit=observer.retained.PAYLOAD, old=old, new=new,
        preflight=lambda: {}, loaded_check=lambda *_: None,
        signed_check=lambda: None, neighbor_check=lambda _: None,
    )
    path = tmp_path / observer._UNIT
    path.write_bytes(old)
    monkeypatch.setattr(actor, "_path", lambda unit: path)
    monkeypatch.setattr(actor, "_read", lambda target: target.read_bytes())
    monkeypatch.setattr(actor, "prove_stopped", lambda: None)
    # Synthetic systemd directory is modeled as root-owned even on an
    # unprivileged CI runner. Actual file replacement and fsync still run.
    lstat = Path.lstat

    def root_parent(target):
        info = lstat(target)
        if target == tmp_path:
            return SimpleNamespace(st_mode=info.st_mode & ~0o022, st_uid=0)
        return info

    monkeypatch.setattr(Path, "lstat", root_parent)
    actor.switch(to_candidate=True)
    assert path.read_bytes() == new
    actor.switch(to_candidate=False)
    assert path.read_bytes() == old
    with pytest.raises(RuntimeError, match="OBSERVER_UNIT_SCOPE"):
        observer.ObserverUnitBindings._path("postgresql.service")


def test_observer_never_reexecutes_consumed_gap_controller():
    source = Path(observer.__file__).read_text()
    assert "historical.run_once(" not in source
    assert "historical._register(" not in source


def test_retry_only_exact_failed_precheckpoint_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(observer, "_protected", lambda *args, **kwargs: None)
    req, old_main, main = "a" * 64, "b" * 40, "c" * 40
    old, new = b"old", b"new"
    neighbors = {"units": {}, "global": "same"}
    initial = {"rows": ["retained"]}
    sha = "d" * 64
    journal = tmp_path / "journal"
    phases = [
        "ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT",
        "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
        "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_OBSERVER_NEIGHBOR_DRIFT",
        "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
        "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT", "ROLLBACK_IDENTITY_VERIFIED",
        "COMPONENT_ROLLBACK_CAUSE:COMPONENT_HOST_OBSERVER_NEIGHBOR_DRIFT",
    ]
    rows = [{"phase": phase} for phase in phases]
    rows[0].update(main=old_main, request_sha256=req)
    journal.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    backup = observer._observer_backup(tmp_path, req, 1)
    backup.mkdir()
    (backup / "prior.service").write_bytes(old)
    (backup / "manifest.json").write_text(json.dumps({
        "main": old_main, "prior_unit_sha256": observer._hash(old),
        "candidate_unit_sha256": observer._hash(new), "retained_journal_sha256": sha,
        "initial": initial, "neighbors": neighbors,
    }))
    args = (journal, tmp_path, req, main, old, new, neighbors)
    assert observer._reconcile_observer_attempt(*args, initial, sha) == 2
    with pytest.raises(RuntimeError, match="OBSERVER_PRIOR_ROLLBACK_DRIFT"):
        observer._reconcile_observer_attempt(*args, {"rows": ["advanced"]}, sha)
    journal.write_text(json.dumps(rows[0]) + "\n")
    with pytest.raises(RuntimeError, match="OBSERVER_PRIOR_OUTCOME_UNKNOWN"):
        observer._reconcile_observer_attempt(*args, initial, sha)


def test_socket_diagnostics_rejects_rc_zero_with_stderr(monkeypatch):
    monkeypatch.setattr(observer.subprocess, "run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stdout="", stderr="netlink denied"))
    with pytest.raises(RuntimeError, match="OBSERVER_SOCKET_DIAGNOSTICS_UNAVAILABLE"):
        observer._socket_table()


def test_socket_preflight_actual_reciprocal_peer():
    import shutil

    if not shutil.which("ss") or sys.platform != "linux":
        pytest.skip("Linux ss required")
    observer._socket_preflight()


def test_socket_peer_proof_rejects_wrong_reciprocal_link(monkeypatch):
    monkeypatch.setattr(observer, "_socket_table", lambda: {
        "100": ("/var/run/postgresql/.s.PGSQL.5432", "200", [99]),
        "200": ("*", "300", [123]),
    })
    assert observer._observer_socket_owners([99])[0]["pid"] is None


def test_socket_peer_proof_requires_exact_backend_and_client(monkeypatch):
    monkeypatch.setattr(observer, "_socket_table", lambda: {
        "100": ("/var/run/postgresql/.s.PGSQL.5432", "200", [99]),
        "200": ("*", "100", [123]),
    })
    monkeypatch.setattr(observer.historical, "_advisory_process_identity", lambda pid: {
        "pid": pid, "start_ticks": 4, "commit": "a" * 40,
    })
    assert observer._observer_socket_owners([99]) == [
        {"backend_pid": 99, "pid": 123, "start_ticks": 4, "commit": "a" * 40},
    ]


def test_successor_request_and_exact_source_scope(tmp_path):
    plan = observer.parse_observer_request(_legacy_guarded_request())
    assert plan["schema_version"] == 3
    assert len(plan["superseded_request_sha256"]) == 64
    for patch in (
        {"payload": "not-a-sha"}, {"payload": plan["baseline"]},
        {"baseline": "f" * 40}, {"producer": "f" * 40},
        {"source_session": "../etc"}, {"command": "arbitrary"},
    ):
        with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_REQUEST"):
            observer.parse_observer_request(json.dumps({**plan, **patch}).encode())
    def wrong_delta(*args):
        return b"src/unrelated.py\n" if args[0] == "diff" else b""
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_SOURCE_SCOPE"):
        observer._prepare_successor(plan, "f" * 40, wrong_delta, tmp_path, b"old")


def test_successor_whole_unit_only_replaces_pinned_paths():
    previous, payload = "a" * 40, "b" * 40
    root = str(observer.component_release_root("ENTRY_OBSERVER", previous)).encode()
    old = (root + b"\n") * 8 + b"Environment=CRIPTA_RELEASE_COMMIT=" + previous.encode() + b"\n"
    assert observer._successor_unit(old, previous, payload) == old.replace(
        previous.encode(), payload.encode())
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_UNIT_SCOPE"):
        observer._successor_unit(old + root, previous, payload)


def _adoption_intent_fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(observer, "_protected", lambda *args, **kwargs: None)
    request, original, main = "a" * 64, "b" * 40, "c" * 40
    retained = "d" * 64
    old, new = b"old", b"new"
    neighbors = {"units": {}, "global": "unchanged"}
    initial = {
        "rows": [{"consumer_release_commit": "e" * 40}],
        "registrations": ["old"],
        "bridge_rows": ["old"],
        "observer_locks": 0, "owner_count": 0,
    }
    journal = tmp_path / "journal"
    events = [
        {"phase": "ADMISSION", "main": original, "request_sha256": request},
        {"phase": "SUCCESSOR_ADOPTION_INTENT",
         "baseline_sha256": observer._hash(observer._json(initial))},
    ]
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    backup = observer._observer_backup(tmp_path, request, 1)
    backup.mkdir()
    (backup / "prior.service").write_bytes(old)
    (backup / "manifest.json").write_bytes(observer._json({
        "main": original, "prior_unit_sha256": observer._hash(old),
        "candidate_unit_sha256": observer._hash(new),
        "retained_journal_sha256": retained, "initial": initial, "neighbors": neighbors,
    }))
    ancestry_calls = []

    def git_bytes(*args):
        ancestry_calls.append(args)
        return b""

    args = (journal, tmp_path, request, main, old, new, neighbors,
            initial, retained, git_bytes)
    return args, original, backup, events, ancestry_calls


def test_successor_adoption_retry_reuses_exact_stage_and_keeps_intent(tmp_path, monkeypatch):
    args, original, backup, events, ancestry = _adoption_intent_fixture(tmp_path, monkeypatch)
    journal, _, request, main = args[:4]
    old_journal = journal.read_bytes()
    stage_main, _ = observer._successor_retry_history(journal, request, main, args[-1])
    assert stage_main == original
    assert observer._reconcile_successor_attempt(*args) == 2
    assert ("merge-base", "--is-ancestor", original, main) in ancestry
    assert journal.read_bytes() == old_journal
    assert (backup / "prior.service").read_bytes() == b"old"
    assert not observer._observer_backup(tmp_path, request, 2).exists()
    events.append({"phase": "SUCCESSOR_ADOPTION_FAILED", "reason": "typed"})
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    assert observer._reconcile_successor_attempt(*args) == 2


@pytest.mark.parametrize("field,value", [
    ("rows", [{"consumer_release_commit": "f" * 40}]),
    ("registrations", ["old", "new"]),
    ("bridge_rows", ["old", "new"]),
    ("observer_locks", 1),
    ("owner_count", 1),
])
def test_successor_retry_rejects_any_adoption_or_owner_drift(tmp_path, monkeypatch, field, value):
    args, _, _, _, _ = _adoption_intent_fixture(tmp_path, monkeypatch)
    changed = list(args)
    changed[7] = {**args[7], field: value}
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_PRIOR_ADOPTION_DRIFT"):
        observer._reconcile_successor_attempt(*changed)


def test_successor_retry_rejects_unsafe_history_and_binding(tmp_path, monkeypatch):
    args, original, backup, events, _ = _adoption_intent_fixture(tmp_path, monkeypatch)
    journal = args[0]
    changed = list(args)
    changed[3] = original
    with pytest.raises(RuntimeError, match="RETRY_REQUIRES_REPAIRED_SOURCE"):
        observer._reconcile_successor_attempt(*changed)
    changed = list(args)
    changed[6] = {"units": {}, "global": "changed"}
    with pytest.raises(RuntimeError, match="PRIOR_ADOPTION_DRIFT"):
        observer._reconcile_successor_attempt(*changed)
    (backup / "adopted.json").write_text("{}")
    with pytest.raises(RuntimeError, match="PRIOR_ADOPTION_DRIFT"):
        observer._reconcile_successor_attempt(*args)
    (backup / "adopted.json").unlink()
    events.append({"phase": "DEPLOY_START_INTENT"})
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    with pytest.raises(RuntimeError, match="PRIOR_OUTCOME_UNKNOWN"):
        observer._reconcile_successor_attempt(*args)


def test_successor_retry_requires_exact_append_only_journal_chain(tmp_path, monkeypatch):
    args, original, _, events, _ = _adoption_intent_fixture(tmp_path, monkeypatch)
    journal, _, request, main = args[:4]
    events.append({
        "phase": "ADMISSION", "main": main, "request_sha256": request,
        "attempt": 2, "prior_outcome": "EXACT_ADOPTION_RECONCILED",
        "prior_journal_sha256": observer._hash(journal.read_bytes()),
    })
    events.append({
        "phase": "SUCCESSOR_ADOPTION_INTENT",
        "baseline_sha256": observer._hash(observer._json(args[7])),
    })
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    assert observer._successor_retry_history(journal, request, "f" * 40, args[-1])[0] == original
    events[2]["prior_journal_sha256"] = "0" * 64
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_RETRY_HISTORY"):
        observer._successor_retry_history(journal, request, "f" * 40, args[-1])


def test_adoption_child_diagnostic_is_typed_and_redacted(monkeypatch, tmp_path):
    import subprocess

    compile(observer._ADOPTION, "<adoption>", "exec")
    # No third-party site packages; deliberately fail the first dependency
    # import without any production connection or transaction.
    result = subprocess.run([sys.executable, "-I", "-S", "-c", observer._ADOPTION],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    assert "ADOPTION_CHILD_STARTED" in result.stderr.splitlines()
    assert "ADOPTION_FAILURE=IMPORTS:ModuleNotFoundError:NONE:NONE" in result.stderr
    stderr = ("raw private value must not be retained\n"
              "ADOPTION_FAILURE=REGISTER:InsufficientPrivilege:42501:NONE\n")
    monkeypatch.setattr(observer.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=1, stderr=stderr, stdout=""))
    with pytest.raises(RuntimeError, match="REGISTER:InsufficientPrivilege:42501") as caught:
        observer._adopt_successor(tmp_path, {}, {"rows": []})
    assert "raw private value" not in str(caught.value)
    assert observer._adoption_failure(1, "unexpected sensitive text").endswith(
        "RC=1:CHILD_START_NOT_CONFIRMED")
    assert observer._adoption_failure(
        1, "ADOPTION_CHILD_STARTED\n" + stderr + stderr,
    ).endswith("CHILD_UNCLASSIFIED")


def test_adoption_launch_uses_bounded_systemd_cripta_actor(monkeypatch, tmp_path):
    seen = []
    plan = {"payload": "a" * 40}
    initial = {"rows": [{"scope": "synthetic"}]}

    def run(command, **kwargs):
        seen.append((command, kwargs))
        return SimpleNamespace(
            returncode=0, stderr="ADOPTION_CHILD_STARTED\n",
            stdout=json.dumps({"state": "OBSERVER_SUCCESSOR_ADOPTED",
                               "target": plan["payload"]}),
        )

    monkeypatch.setattr(observer.subprocess, "run", run)
    observer._adopt_successor(tmp_path, plan, initial)
    command, kwargs = seen[0]
    assert command[:5] == ["/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet"]
    assert set([
        "--expand-environment=no", "--property=Type=oneshot",
        "--property=User=cripta", "--property=Group=cripta",
        "--property=NoNewPrivileges=yes", "--property=ProtectHome=yes",
        "--property=ProtectSystem=strict", "--property=PrivateTmp=yes",
        "--property=PrivateDevices=yes", "--property=ProtectKernelTunables=yes",
        "--property=ProtectKernelModules=yes", "--property=ProtectControlGroups=yes",
        "--property=RestrictSUIDSGID=yes", "--property=LockPersonality=yes",
        "--property=RestrictAddressFamilies=AF_UNIX", "--property=UMask=0077",
        "--property=WorkingDirectory=/", "--property=TimeoutStartSec=110",
        "--property=TimeoutStopSec=5",
    ]).issubset(command)
    assert "PYTHONNOUSERSITE=1" in command
    assert "PYTHONDONTWRITEBYTECODE=1" in command
    assert str(tmp_path / ".venv/bin/python") in command
    assert command[-3] == observer._ADOPTION
    assert json.loads(command[-2]) == {**plan, "digest": observer.retained.DIGEST}
    assert json.loads(command[-1]) == initial["rows"]
    assert kwargs == {"capture_output": True, "text": True, "timeout": 120,
                      "env": observer._ENV}


def test_adoption_success_requires_child_start_proof(monkeypatch, tmp_path):
    plan = {"payload": "a" * 40}
    monkeypatch.setattr(observer.subprocess, "run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
                            {"state": "OBSERVER_SUCCESSOR_ADOPTED", "target": plan["payload"]})))
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_ADOPTION_READBACK"):
        observer._adopt_successor(tmp_path, plan, {"rows": []})


def test_adoption_launcher_timeout_is_unknown_not_success(monkeypatch, tmp_path):
    def timeout(*args, **kwargs):
        raise observer.subprocess.TimeoutExpired(args[0], 120)

    monkeypatch.setattr(observer.subprocess, "run", timeout)
    with pytest.raises(RuntimeError, match="RC=TIMEOUT:OUTCOME_UNKNOWN"):
        observer._adopt_successor(tmp_path, {}, {"rows": []})


_SERIALIZATION_ABORT = (
    "COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:RC=1:"
    "BRIDGE:SerializationFailure:40001:NONE"
)


def test_adoption_serialization_retry_rechecks_and_restarts_whole_child(monkeypatch, tmp_path):
    events = []
    plan = {"payload": "a" * 40}
    initial = {"rows": [{"scope": "synthetic"}]}
    calls = []

    def adopt(root, actual_plan, actual_initial):
        assert (root, actual_plan, actual_initial) == (tmp_path, plan, initial)
        calls.append(1)
        events.append("fresh_child")
        if len(calls) <= 2:
            raise RuntimeError(_SERIALIZATION_ABORT)

    monkeypatch.setattr(observer, "_adopt_successor", adopt)
    monkeypatch.setattr(observer.time, "sleep", lambda value: events.append(value))
    observer._adopt_successor_with_retry(
        tmp_path, plan, initial, recheck=lambda: events.append("recheck"),
        record_retry=lambda number, reason: events.append((number, reason)),
    )
    assert events == [
        "fresh_child", (1, _SERIALIZATION_ABORT), 0.25, "recheck",
        "fresh_child", (2, _SERIALIZATION_ABORT), 0.75, "recheck", "fresh_child",
    ]


def test_adoption_serialization_retry_exhaustion_is_bounded(monkeypatch, tmp_path):
    calls, checks, retries = [], [], []

    def adopt(*args):
        calls.append(1)
        raise RuntimeError(_SERIALIZATION_ABORT)

    monkeypatch.setattr(observer, "_adopt_successor", adopt)
    monkeypatch.setattr(observer.time, "sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="SerializationFailure:40001"):
        observer._adopt_successor_with_retry(
            tmp_path, {}, {"rows": []}, recheck=lambda: checks.append(1),
            record_retry=lambda n, reason: retries.append((n, reason)),
        )
    assert len(calls) == 4
    assert len(checks) == 3
    assert retries == [(n, _SERIALIZATION_ABORT) for n in (1, 2, 3)]


@pytest.mark.parametrize("reason", [
    "RC=TIMEOUT:OUTCOME_UNKNOWN",
    "RC=1:CHILD_START_NOT_CONFIRMED",
    "RC=1:CHILD_UNCLASSIFIED",
    "RC=1:BRIDGE:DeadlockDetected:40P01:NONE",
    "RC=1:BRIDGE:InsufficientPrivilege:42501:NONE",
    "RC=1:BRIDGE:OperationalError:40001:NONE",
    "RC=1:READBACK:SerializationFailure:40001:NONE",
    "RC=1:BRIDGE:SerializationFailure:40001:NONE:UNKNOWN",
])
def test_adoption_retry_rejects_other_or_unknown_outcomes(monkeypatch, tmp_path, reason):
    calls = []

    def adopt(*args):
        calls.append(1)
        raise RuntimeError("COMPONENT_HOST_OBSERVER_SUCCESSOR_ADOPTION_FAILED:" + reason)

    monkeypatch.setattr(observer, "_adopt_successor", adopt)
    with pytest.raises(RuntimeError):
        observer._adopt_successor_with_retry(
            tmp_path, {}, {"rows": []},
            recheck=lambda: pytest.fail("unexpected retry preflight"),
            record_retry=lambda *_: pytest.fail("unexpected retry"),
        )
    assert len(calls) == 1


def test_adoption_retry_stops_when_fresh_gate_fails(monkeypatch, tmp_path):
    calls = []

    def adopt(*args):
        calls.append(1)
        raise RuntimeError(_SERIALIZATION_ABORT)

    def recheck():
        raise RuntimeError("COMPONENT_HOST_OBSERVER_SUCCESSOR_PREADOPTION_DRIFT")

    monkeypatch.setattr(observer, "_adopt_successor", adopt)
    monkeypatch.setattr(observer.time, "sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="PREADOPTION_DRIFT"):
        observer._adopt_successor_with_retry(
            tmp_path, {}, {"rows": []}, recheck=recheck, record_retry=lambda *_: None,
        )
    assert len(calls) == 1


def test_successor_retry_history_accepts_only_bounded_typed_serialization_records(
    tmp_path, monkeypatch,
):
    args, _, _, events, _ = _adoption_intent_fixture(tmp_path, monkeypatch)
    journal = args[0]
    retry = {"phase": "SUCCESSOR_ADOPTION_SERIALIZATION_RETRY",
             "retry_number": 1, "reason": _SERIALIZATION_ABORT}
    events.append(retry)
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    assert observer._reconcile_successor_attempt(*args) == 2
    events.append({"phase": "SUCCESSOR_ADOPTION_FAILED", "reason": _SERIALIZATION_ABORT})
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    assert observer._reconcile_successor_attempt(*args) == 2
    retry["retry_number"] = 2
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    with pytest.raises(RuntimeError, match="PRIOR_OUTCOME_UNKNOWN"):
        observer._reconcile_successor_attempt(*args)
    retry["retry_number"] = 1
    retry["reason"] = "RC=TIMEOUT:OUTCOME_UNKNOWN"
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    with pytest.raises(RuntimeError, match="PRIOR_OUTCOME_UNKNOWN"):
        observer._reconcile_successor_attempt(*args)


def test_guarded_request_rejects_missing_or_invalid_prior_identity():
    plan = json.loads(_legacy_guarded_request())
    for bad in ("../etc", "f" * 40, None):
        with pytest.raises(RuntimeError, match="SUPERSEDED_REQUEST_IDENTITY"):
            observer.parse_observer_request(
                json.dumps({**plan, "superseded_request_sha256": bad}).encode(),
            )
    plan.pop("superseded_request_sha256")
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_REQUEST"):
        observer.parse_observer_request(json.dumps(plan).encode())


def test_guarded_adoption_child_uses_exact_same_connection_and_proof():
    import ast

    tree = ast.parse(observer._ADOPTION_BODY)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    guard = next(node for node in calls if isinstance(node.func, ast.Name)
                 and node.func.id == "guarded_adoption_transaction")
    bridge = next(node for node in calls if isinstance(node.func, ast.Name)
                  and node.func.id == "bridge_checkpoint_release")
    assert ast.unparse(guard.args[0]) == ast.unparse(bridge.args[0]) == "c"
    assert ast.unparse(bridge.keywords[-1].value) == (
        "{'source_epoch_guard': proof} if guarded else {}"
    )
    assert "with boundary as proof:" in observer._ADOPTION_BODY


def test_superseded_adoption_requires_exact_prior_request_and_unchanged_db(
    tmp_path, monkeypatch,
):
    args, original, backup, events, _ = _adoption_intent_fixture(tmp_path, monkeypatch)
    _, _, _, main, old, prior_unit, neighbors, initial, _, _ = args
    prior = json.loads(_legacy_guarded_request())
    prior.pop("superseded_request_sha256")
    prior["schema_version"] = 2
    prior["payload"] = "b" * 40
    raw = observer._json(prior)
    request = observer._hash(raw)
    plan = {**prior, "schema_version": 3, "payload": "f" * 40,
            "superseded_request_sha256": request}
    events[0]["request_sha256"] = request
    journal = tmp_path / ("observer-component-" + request + ".jsonl")
    journal.write_bytes(b"".join(observer._json(row) + b"\n" for row in events))
    original_bytes = journal.read_bytes()
    target_backup = observer._observer_backup(tmp_path, request, 1)
    backup.rename(target_backup)
    saved = json.loads((target_backup / "manifest.json").read_bytes())
    saved["retained_journal_sha256"] = plan["retained_journal_sha256"]
    (target_backup / "manifest.json").write_bytes(observer._json(saved))
    root = tmp_path / "components" / "releases" / plan["payload"]
    seen = []

    def git_bytes(*params):
        if params[0] == "show":
            assert params[1] == original + ":" + observer._REQUEST
            return raw
        if params[0] == "diff":
            return (observer._RESUME + "\n").encode()
        assert params[0] == "merge-base"
        return b""

    def prepare(old_plan, reviewed_main, git, previous_root, previous_unit, *, staged_main):
        assert old_plan == prior and reviewed_main == main and git is git_bytes
        assert previous_root == root.parent / prior["payload"]
        assert previous_unit == old and staged_main == original
        seen.append(previous_root)
        return prior_unit

    monkeypatch.setattr(observer, "_prepare_successor", prepare)
    call = (plan, root, tmp_path, tmp_path, main, git_bytes, old, neighbors)
    assert observer._reconcile_superseded_adoption(*call, initial) == (
        observer._hash(original_bytes)
    )
    assert seen == [root.parent / prior["payload"]]
    assert journal.read_bytes() == original_bytes
    assert (target_backup / "prior.service").read_bytes() == old
    with pytest.raises(RuntimeError, match="PRIOR_ADOPTION_DRIFT"):
        observer._reconcile_superseded_adoption(
            *call, {**initial, "bridge_rows": ["old", "unexpected"]},
        )
    with pytest.raises(RuntimeError, match="SUPERSEDED_REQUEST_SCOPE"):
        observer._reconcile_superseded_adoption(
            {**plan, "source_session": "0" * 32}, *call[1:], initial,
        )


def test_candidate_archive_seal_only_removes_writable_group_and_other_bits(tmp_path):
    builder = importlib.import_module("p90_causal_candidate_archive_865")
    for mode, executable in ((0o660, False), (0o770, True)):
        path = tmp_path / str(mode)
        path.write_bytes(b"exact archive bytes")
        path.chmod(mode)
        builder._seal_archive_file(path, executable=executable)
        assert path.stat().st_mode & 0o777 == mode & ~0o022
        assert path.read_bytes() == b"exact archive bytes"
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(builder.CandidateBlocked, match="ARTIFACT_SEAL_IDENTITY"):
        builder._seal_archive_file(link)


@pytest.mark.parametrize("rollback_cause", [
    "ENTRY_OBSERVER_865_SIGNED_MAIN_UNVERIFIED",
    "COMPONENT_HOST_PROCESS_CWD",
])
def test_historical_physical_rollback_is_not_unknown_cutover(tmp_path, monkeypatch, rollback_cause):
    monkeypatch.setattr(observer, "_protected", lambda *a, **kw: None)
    req, old, main = "a" * 64, "b" * 40, "c" * 40
    events = [
        {"phase": "ADMISSION", "request_sha256": req, "main": old},
        {"phase": "SUCCESSOR_ADOPTION_INTENT"},
        {"phase": "SUCCESSOR_ADOPTED", "adopted_sha256": "d" * 64},
        *({"phase": phase} for phase in (
            "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT", "DEPLOY_BINDING_INTENT",
            "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT", "DEPLOY_IDENTITY_VERIFIED",
            "DEPLOY_SIGNED_VERIFIED", "COMPONENT_RUNTIME_ACCEPTANCE_PENDING",
            "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_OBSERVER_SIGNED_CHILD_UNCLASSIFIED",
            "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
            "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT", "ROLLBACK_IDENTITY_VERIFIED",
            "COMPONENT_ROLLBACK_CAUSE:" + rollback_cause,
        )),
    ]
    journal = tmp_path / "journal"
    raw = b"".join(observer._json(event) + b"\n" for event in events)
    journal.write_bytes(raw)
    if rollback_cause == "ENTRY_OBSERVER_865_SIGNED_MAIN_UNVERIFIED":
        parsed, starts = observer._adopted_rollback_history(journal, req, main, lambda *a: b"")
        assert parsed == events and starts == [0]
        assert parsed[-1]["phase"].startswith("COMPONENT_ROLLBACK_CAUSE:")
        assert journal.read_bytes() == raw
    else:
        with pytest.raises(RuntimeError, match="OBSERVER_ADOPTED_ROLLBACK_HISTORY"):
            observer._adopted_rollback_history(journal, req, main, lambda *a: b"")


@pytest.fixture
def accepted_generation_evidence():
    baseline, producer, session = "a" * 40, "b" * 40, "c" * 32
    initial = {"source": [session, producer, "ACTIVE"]}
    saved = {"component": "ENTRY_OBSERVER", "package_commit": baseline,
             "initial": initial}
    receipt = {"source_session": session, "producer": producer,
               "selected_commit": baseline, "loaded_commit": baseline}
    events = [{"phase": phase, "evidence": {}} for phase in (
        "GENERATION_SELECTION_INTENT", "GENERATION_BINDING_INTENT",
        "GENERATION_RELOAD_INTENT", "GENERATION_SELECTED",
        "GENERATION_START_INTENT", "GENERATION_LOADED",
    )]
    events.append({"phase": "GENERATION_RUNTIME_ACCEPTED",
                   "at": "2026-12-06T01:00:00+00:00",
                   "evidence": {"receipt": receipt}})
    ledger = SimpleNamespace(read=lambda: (saved, events))
    return ledger, saved, events, receipt, baseline, producer


def test_current_generation_evidence_uses_terminal_receipt(accepted_generation_evidence):
    ledger, saved, events, receipt, baseline, producer = accepted_generation_evidence
    result = observer._accepted_generation_evidence(ledger, baseline=baseline, producer=producer)
    assert result == (saved, saved["initial"], receipt, observer.gap.stamp(events[-1]["at"]))
    # Recovery can re-anchor to a different source epoch before acceptance.
    session = "d" * 32
    recovered = {"source": [session, producer, "ACTIVE"], "recovery": {"prior": "old"}}
    events.insert(-1, {"phase": "GENERATION_RECOVERY_VERIFIED",
                       "evidence": {"snapshot": recovered}})
    receipt["source_session"] = session
    result = observer._accepted_generation_evidence(ledger, baseline=baseline, producer=producer)
    assert result[1] == {"source": [session, producer, "ACTIVE"]}
    assert saved["initial"]["source"][0] != session


@pytest.mark.parametrize("fault", ["unaccepted", "component", "artifact", "session", "producer"])
def test_current_generation_evidence_refuses_wrong_prior(accepted_generation_evidence, fault):
    ledger, saved, events, receipt, baseline, producer = accepted_generation_evidence
    if fault == "unaccepted":
        events.pop()
    elif fault == "component":
        saved["component"] = "EXIT"
    elif fault == "artifact":
        saved["package_commit"] = "d" * 40
    elif fault == "session":
        receipt["source_session"] = "e" * 32
    elif fault == "producer":
        receipt["producer"] = "f" * 40
    with pytest.raises(RuntimeError, match="OBSERVER_PREDECESSOR_"):
        observer._accepted_generation_evidence(ledger, baseline=baseline, producer=producer)


def test_stopped_predecessor_refuses_unreviewed_request_before_artifact(monkeypatch, tmp_path):
    calls = []
    raw = _legacy_guarded_request()
    plan = observer.parse_observer_request(raw)

    def git(*args):
        calls.append(args)
        return raw if args[0] == "show" else b""

    monkeypatch.setattr(observer, "ComponentGenerationJournal",
                        lambda *args: pytest.fail("wrong predecessor reached journal"))
    with pytest.raises(RuntimeError, match="OBSERVER_PREDECESSOR_REQUEST"):
        observer.admit_stopped_generation_predecessor(
            baseline="f" * 40, prior_request_main="a" * 40, reviewed_main="b" * 40,
            git_bytes=git, source_check=lambda: None, state_root=tmp_path,
        )
    assert calls[-1] == ("show", "a" * 40 + ":" + observer._REQUEST)
    assert plan["payload"] != "f" * 40

@pytest.mark.parametrize("mode,anchor", [
    ("OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL", None),
    ("OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL", "b" * 40),
])
def test_rehearsal_reviewed_anchor_requires_ancestry(mode, anchor):
    payload, main = "a" * 40, "c" * 40
    receipt = {"mode": mode}
    if anchor is not None:
        receipt["reviewed_main"] = anchor
    calls = []

    def git_bytes(*args):
        calls.append(args)
        return b""

    observer._rehearsal_reviewed_anchor(receipt, payload, main, git_bytes)
    assert calls == [
        ("merge-base", "--is-ancestor", anchor or payload, main),
        ("merge-base", "--is-ancestor", payload, anchor or payload),
    ]


@pytest.mark.parametrize("receipt", [
    {"mode": "UNREVIEWED"},
    {"mode": "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL", "reviewed_main": "b" * 40},
    {"mode": "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL"},
    {"mode": "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL", "reviewed_main": 42},
    {"mode": "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL", "reviewed_main": "bad"},
])
def test_rehearsal_reviewed_anchor_refuses_invalid_receipt(receipt):
    def git_bytes(*args):
        pytest.fail("invalid evidence must fail before Git ancestry")

    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_REHEARSAL_"):
        observer._rehearsal_reviewed_anchor(receipt, "a" * 40, "c" * 40, git_bytes)


@pytest.mark.parametrize("mode", [
    "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL",
    "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL",
])
def test_rehearsal_reviewed_anchor_refuses_unmerged_payload(mode):
    receipt = {"mode": mode}
    if mode.startswith("OFFLINE_EXACT"):
        receipt["reviewed_main"] = "b" * 40

    def git_bytes(*args):
        if args[2] == "a" * 40:
            raise RuntimeError("NOT_ANCESTOR")
        return b""

    with pytest.raises(RuntimeError, match="NOT_ANCESTOR"):
        observer._rehearsal_reviewed_anchor(receipt, "a" * 40, "c" * 40, git_bytes)

def _generation_successor_plan():
    return {
        "schema_version": 4, "component": "ENTRY_OBSERVER",
        "payload": "a" * 40, "baseline": "b" * 40, "producer": "c" * 40,
        "source_session": "d" * 32, "baseline_manifest_sha256": "e" * 64,
        "prior_request_sha256": "f" * 64, "prior_request_main": "1" * 40,
    }


def test_accepted_generation_successor_request_is_not_historical_baseline():
    plan = _generation_successor_plan()
    assert observer.parse_observer_request(json.dumps(plan).encode()) == plan
    for patch in (
        {"payload": plan["baseline"]}, {"prior_request_main": "main"},
        {"baseline_manifest_sha256": "bad"}, {"source_session": "../state"},
        {"prior_request_sha256": None}, {"command": "arbitrary"},
    ):
        with pytest.raises(RuntimeError, match="OBSERVER_GENERATION_SUCCESSOR_REQUEST"):
            observer.parse_observer_request(json.dumps({**plan, **patch}).encode())


@pytest.mark.parametrize("fault", [None, "unrelated", "wrong_test", "changed_reviewed_bytes"])
def test_generation_successor_exact_owned_delta(fault):
    plan = _generation_successor_plan()
    paths = {observer._WORKER, observer._RESUME, "tests/test_r06_scoped_resume_470.py"}
    if fault == "unrelated":
        paths.add("src/bybit_workbench/source_live_identity.py")
    elif fault == "wrong_test":
        paths.remove("tests/test_r06_scoped_resume_470.py")
        paths.add("tests/test_r06_pg_only_entry_runtime_470.py")
    main = "2" * 40

    def git_bytes(*args):
        if args[0] == "diff":
            return "\n".join(sorted(paths)).encode()
        if fault == "changed_reviewed_bytes" and args[1].startswith(main):
            return b"different"
        return b"same"

    if fault is None:
        assert observer._successor_source_scope(plan, main, git_bytes) == {
            observer._WORKER, observer._RESUME,
        }
    else:
        with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_SOURCE_SCOPE"):
            observer._successor_source_scope(plan, main, git_bytes)


def test_generation_successor_calls_stopped_admission_before_stage(monkeypatch, tmp_path):
    plan = _generation_successor_plan()
    raw = json.dumps(plan).encode()
    monkeypatch.setattr(observer, "ComponentGenerationJournal",
                        lambda *_: SimpleNamespace(exists=lambda: False))
    monkeypatch.setattr(observer, "component_release_root",
                        lambda *_: tmp_path / "releases" / plan["payload"])
    monkeypatch.setattr(
        observer.retained, "journal_evidence",
        lambda *_: pytest.fail("new successor used consumed historical gap journal"),
    )

    def admit(selected, **kwargs):
        assert selected == plan and kwargs["raw"] == raw
        raise RuntimeError("STOPPED_ADMISSION_TEST")

    monkeypatch.setattr(observer, "_generation_predecessor_context", admit)
    monkeypatch.setattr(observer, "_prepare_successor",
                        lambda *_a, **_kw: pytest.fail("stage before predecessor admission"))
    with pytest.raises(RuntimeError, match="STOPPED_ADMISSION_TEST"):
        observer.run_observer_release(
            raw, reviewed_main="2" * 40, git_bytes=lambda *_: b"",
            source_check=lambda: None, state_root=tmp_path, backup_root=tmp_path,
            sub="test",
        )


@pytest.mark.parametrize("fault", ["manifest_sha256", "source_session", "prior_request_sha256",
                                   "producer", "baseline"])
def test_generation_successor_rejects_predecessor_drift(monkeypatch, tmp_path, fault):
    plan = _generation_successor_plan()
    proof = {"baseline": plan["baseline"], "prior_request_sha256": plan["prior_request_sha256"],
             "manifest_sha256": plan["baseline_manifest_sha256"], "producer": plan["producer"],
             "source_session": plan["source_session"]}
    proof[fault] = "wrong"
    monkeypatch.setattr(observer, "admit_stopped_generation_predecessor", lambda **_: proof)
    with pytest.raises(RuntimeError, match="OBSERVER_GENERATION_SUCCESSOR_PREDECESSOR"):
        observer._generation_predecessor_context(
            plan, raw=json.dumps(plan).encode(), reviewed_main="2" * 40,
            git_bytes=lambda *_: pytest.fail("invalid proof reached Git history"),
            source_check=lambda: None, state_root=tmp_path, backup_root=tmp_path,
            journal=tmp_path / "absent",
        )

def test_generation_successor_proof_binds_same_epoch_without_reset(monkeypatch, tmp_path):
    plan = _generation_successor_plan()
    prior_raw = b"prior-reviewed-request"
    plan["prior_request_sha256"] = observer._hash(prior_raw)
    ledger = tmp_path / "prior.generation.jsonl"
    ledger.write_bytes(b"immutable accepted history")
    snapshot = {
        "history": {"bridges": "existing"}, "rows": [{"last_publication_id": 123}],
        "transitions": [{"source_session_id": plan["source_session"]}],
        "counts": {"requests": 0},
    }
    proof = {
        "baseline": plan["baseline"], "prior_request_sha256": plan["prior_request_sha256"],
        "manifest_sha256": plan["baseline_manifest_sha256"], "producer": plan["producer"],
        "source_session": plan["source_session"], "snapshot": snapshot,
        "prior_journal_sha256": observer._hash(ledger.read_bytes()),
        "original_cutover": "2026-12-06T00:00:00+00:00",
    }
    monkeypatch.setattr(observer, "admit_stopped_generation_predecessor", lambda **_: proof)
    monkeypatch.setattr(observer, "ComponentGenerationJournal",
                        lambda *_: SimpleNamespace(path=ledger))
    monkeypatch.setattr(observer, "_protected", lambda *_a, **_kw: None)
    checks = []
    monkeypatch.setattr(observer.retained, "validate_retained",
                        lambda *args, **kwargs: checks.append((args, kwargs)))
    evidence, consumed, accepted = observer._generation_predecessor_context(
        plan, raw=json.dumps(plan).encode(), reviewed_main="2" * 40,
        git_bytes=lambda *_: prior_raw, source_check=lambda: None,
        state_root=tmp_path, backup_root=tmp_path, journal=tmp_path / "absent",
    )
    assert evidence.rows == snapshot["rows"]
    assert evidence.session == plan["source_session"]
    assert evidence.payload == evidence.bootstrap_payload == plan["baseline"]
    assert consumed == ledger and accepted == proof
    assert checks == [((snapshot, evidence), {"technical_retained": True})]


def _legacy_guarded_request() -> bytes:
    """Immutable prior request; independent of the current selector."""
    return b'''{
  "schema_version": 3,
  "component": "ENTRY_OBSERVER",
  "payload": "dcc8940b7dd2c2a365729951c74ae1ebe3176dae",
  "baseline": "778cf8c58ffef71e1870f0b845f586cf0c5af37c",
  "baseline_manifest_sha256": "fee4f4112b5dcba2abfda65b97b92ffdb0368f4007391f8c2e2216a6dba3cbca",
  "prior_receipt_sha256": "a404a4fe9325fa7d2578f899009289701927829c76d3f6ae03e310b72d86f93b",
  "prior_request_sha256": "c334e0f31725d2397b951d89f71d39e42bd64fd3cf05f0140c06ad8df5dae56d",
  "retained_journal_sha256": "694e0fddd77621883aaede7c6ea8eb30d9c1f3ee01e8d7e82bd4e5ec4c978e7a",
  "producer": "b41a00ebd84d1b9d46a8d35e8766c90600192992",
  "source_session": "054434dc61584053b74feab94025e3e8",
  "superseded_request_sha256": "50d49c1fe2e9efa85e4c142c63c558261a1f30b70fbdaa9ee7371ba9bdc9843f"
}
'''


def test_current_selector_is_exact_generation_successor():
    raw = (Path(__file__).resolve().parents[1] / observer._REQUEST).read_bytes()
    plan = observer.parse_observer_request(raw)
    assert plan["schema_version"] == 5
    assert plan["payload"] == "579ed0a3e102902eb202473097c9cfaf16df5243"
    assert plan["baseline"] == "55383be3de5a9a5747f3acd280f5393d1f67dd4d"
    assert plan["prior_request_sha256"] == (
        "96030518938ec900b5f32b347c923b2c7b60480aed6665e1b54cd32f57e5cd57"
    )
    assert plan["baseline_manifest_sha256"] == (
        "5cdcc6f252d4c280ef0d66e9687238cc46d4e7b39366fa336e61307ef9f7864c"
    )
    assert plan["source_session"] == "f7007f07f0074471ab3a951ca91d142a"
    assert plan["prior_request_main"] == "8189c362b4dec250e66c8d15eab445c5bd7d2579"


def test_stopped_predecessor_binding_is_readback_only(monkeypatch):
    previous, baseline = "a" * 40, "b" * 40
    root = str(observer.component_release_root("ENTRY_OBSERVER", previous)).encode()
    old = (root + b"\n") * 8 + b"Environment=CRIPTA_RELEASE_COMMIT=" + previous.encode() + b"\n"
    unit = observer._successor_unit(old, previous, baseline)
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    actor = observer._stopped_predecessor_binding(
        baseline=baseline, previous=previous, old=old, unit=unit,
    )
    assert actor.units == (observer._UNIT,)
    assert actor.bindings[0].candidate == unit
    assert actor.bindings[0].prior == old
    with pytest.raises(RuntimeError, match="PREDECESSOR_READ_ONLY"):
        actor.verify_scope()
    with pytest.raises(RuntimeError, match="PREDECESSOR_READ_ONLY"):
        actor._preflight()

def test_stopped_status_projection_keeps_exact_terminal_fault():
    raw = {
        "state": "BLOCKED", "observer_ready": False, "source_commit": "a" * 40,
        "observer_epoch_id": None, "trading_effect": "NONE",
        "updated_at": "2026-12-06T02:00:02+00:00",
        "reason": "R06_PG_ONLY_BLOCKED:R06ResumeBlocked:R06_GEOMETRY_EXACT_SEED_MISSING",
        "fact_source_id": "ms-bybit-mainnet-public-v1", "active_strategies": 0,
        "symbols": sorted(observer.gap.SYMBOLS),
        "sensor_status": {"native_pg_delivery_scope": "R06_BLOCKED_NO_ORDERS",
                          "unrelated": "not included"},
    }
    projected = observer._stopped_predecessor_status(raw)
    assert projected == {
        **{k: v for k, v in raw.items() if k != "sensor_status"},
        "native_pg_delivery_scope": "R06_BLOCKED_NO_ORDERS",
    }
    assert projected["observer_epoch_id"] is None
    assert "sensor_status" not in projected
    raw["observer_epoch_id"] = "b" * 32
    assert set(observer._stopped_predecessor_status(raw)) == {
        "state", "observer_ready", "source_commit", "observer_epoch_id",
        "trading_effect", "updated_at",
    }


def test_repeat_successor_only_admits_observer_worker_delta():
    plan = _generation_successor_plan()
    prior = {**plan, "payload": plan["baseline"], "baseline": "8" * 40}
    paths = {observer._WORKER, "tests/test_r06_pg_only_entry_runtime_470.py"}

    def git_bytes(*args):
        if args[0] == "diff":
            return "\n".join(sorted(paths)).encode()
        if args[1].endswith(":" + observer._REQUEST):
            return json.dumps(prior).encode()
        return b"same"

    assert observer._successor_source_scope(plan, "2" * 40, git_bytes) == {observer._WORKER}
    paths.add("src/bybit_workbench/universal_entry/p90l90_scoped_native_dispatch.py")
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_SOURCE_SCOPE"):
        observer._successor_source_scope(plan, "2" * 40, git_bytes)


def test_terminal_generation_request_and_owned_delta():
    plan = {**_generation_successor_plan(), "schema_version": 5}
    assert observer.parse_observer_request(json.dumps(plan).encode()) == plan
    paths = {
        observer._WORKER, "tests/test_r06_pg_only_entry_runtime_470.py",
        "tests/test_r06_financial_promotion_642.py",
        "tests/test_r06_observer_closed_ref_recovery_865.py",
        "tests/test_r06_pg_mode_no_legacy_ws_470.py",
    }

    def git_bytes(*args):
        return "\n".join(sorted(paths)).encode() if args[0] == "diff" else b"same"

    assert observer._successor_source_scope(plan, "2"*40, git_bytes) == {observer._WORKER}
    paths.add("operations/monitoring/native_public_trade_source.py")
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_SOURCE_SCOPE"):
        observer._successor_source_scope(plan, "2"*40, git_bytes)


def test_terminal_generation_routes_admission_before_stage(monkeypatch, tmp_path):
    plan = {**_generation_successor_plan(), "schema_version": 5}
    raw = json.dumps(plan).encode()
    monkeypatch.setattr(observer, "ComponentGenerationJournal",
                        lambda *_: SimpleNamespace(exists=lambda: False))
    monkeypatch.setattr(observer, "component_release_root",
                        lambda *_: tmp_path / "releases" / plan["payload"])

    def terminal_admit(selected, **kwargs):
        assert selected == plan
        raise RuntimeError("TERMINAL_ADMISSION_TEST")

    monkeypatch.setattr(observer, "_terminal_generation_initial", terminal_admit)
    monkeypatch.setattr(observer, "_prepare_successor",
                        lambda *_a, **_kw: pytest.fail("stage before terminal admission"))
    with pytest.raises(RuntimeError, match="TERMINAL_ADMISSION_TEST"):
        observer.run_observer_release(
            raw, reviewed_main="2"*40, git_bytes=lambda *_: b"",
            source_check=lambda: None, state_root=tmp_path, backup_root=tmp_path, sub="test",
        )

def test_sealed_recovery_plan_preserves_exact_closure(monkeypatch):
    import hashlib
    import importlib
    from pathlib import Path

    baseline, payload, main, dependency = "a"*40, "b"*40, "c"*40, "d"*64
    first = importlib.import_module("component_release_observer_865")
    runtime = importlib.import_module("component_release_runtime")
    fixture = Path(__file__).parent / "fixtures/observer_legacy_unit_865.service"
    old_template = fixture.read_bytes()
    pinned = runtime.full_unit_successor(
        "ENTRY_OBSERVER", first.build_unit(old_template), first.PAYLOAD, baseline,
    )
    bound = runtime.observer_dependency_binding(pinned, baseline, dependency)
    old_files = {
        observer._ENTRY: b"unchanged entrypoint",
        observer._WORKER: b"old worker",
        observer._RECOVERY_UNIT_TEMPLATE: old_template,
        "src/bybit_workbench/universal_entry/engine.py": b"unchanged Engine",
    }
    next_files = {**old_files, observer._WORKER: b"new worker",
                  observer._RECOVERY_UNIT_TEMPLATE:
                      old_template.replace(b"RestartPreventExitStatus=42\n",
                                           b"RestartPreventExitStatus=42 44\n")}
    def digest(data):
        return hashlib.sha256(data).hexdigest()
    raw = json.dumps({
        "schema": "ENTRY_OBSERVER_COMPONENT_SUCCESSOR_V2", "component": "ENTRY_OBSERVER",
        "source_commit": baseline, "migrations": "NONE", "unit_sha256": digest(pinned),
        "producer_commit": "e"*40, "dependency_lock_sha256": "f"*64,
        "source_sha256": {k: digest(v) for k, v in old_files.items()},
        "venv_fingerprint": "historical only",
    }).encode()
    def git(*args):
        if args[0] == "merge-base":
            return b""
        if args[0] == "diff":
            return ("\n".join(sorted(observer._RECOVERY_SOURCE_DELTA))+"\n").encode()
        if args[0] == "archive":
            return args[2].encode()
        if args[0] == "show":
            return next_files[args[1].split(":", 1)[1]]
        raise AssertionError(args)
    monkeypatch.setattr(observer, "archive_files",
                        lambda data: old_files if data == baseline.encode() else next_files)
    kw = dict(baseline=baseline, payload=payload, dependency_digest=dependency,
              reviewed_main=main, prior_manifest_sha256=digest(raw),
              prior_bound_unit_sha256=digest(bound), manifest=raw,
              pinned_unit=pinned, bound_unit=bound, git_bytes=git)
    files, unit = observer.plan_sealed_recovery_successor(**kw)
    assert files[observer._ENTRY] == old_files[observer._ENTRY]
    assert files["src/bybit_workbench/universal_entry/engine.py"] == old_files[
        "src/bybit_workbench/universal_entry/engine.py"]
    assert b"RestartPreventExitStatus=42 44\n" in unit
    assert not any(".venv" in name for name in files)
    manifest = json.loads(files["COMPONENT_MANIFEST.json"])
    assert manifest["dependency_digest"] == dependency
    assert manifest["rollback_unit_sha256"] == digest(bound)
    assert manifest["unit_sha256"] == digest(unit)
    assert "venv_fingerprint" not in manifest
    with pytest.raises(RuntimeError, match="OBSERVER_RECOVERY_PRIOR_BINDING"):
        observer.plan_sealed_recovery_successor(**{**kw, "bound_unit": pinned})
    next_files["src/bybit_workbench/universal_entry/engine.py"] = b"unexpected Engine"
    with pytest.raises(RuntimeError, match="OBSERVER_RECOVERY_SOURCE_BYTES"):
        observer.plan_sealed_recovery_successor(**kw)

def test_sealed_adoption_launcher_preserves_guarded_transaction(monkeypatch):
    root = observer.component_release_root("ENTRY_OBSERVER", "a"*40)
    dependency = Path("/srv/cripta/components/dependencies") / ("b"*64)
    plan = {"schema_version": 4, "payload": root.name}
    initial = {"rows": [{"strategy_id": "MAIN"}, {"strategy_id": "SUB"}]}
    calls = []

    def run(command, **kw):
        calls.append(command)
        return SimpleNamespace(returncode=0, stderr="ADOPTION_CHILD_STARTED\n",
                               stdout=json.dumps({"state": "OBSERVER_SUCCESSOR_ADOPTED",
                                                  "target": root.name}))

    monkeypatch.setattr(observer.subprocess, "run", run)
    observer._adopt_successor(root, plan, initial, dependency=dependency)
    command = calls[0]
    at = command.index(str(dependency / "usr/bin/python"))
    assert command[at+1:at+5] == ["-B", "-S", "-P", "-c"]
    program = command[at+5]
    compile(program, "<sealed-adoption>", "exec")
    assert "guarded_adoption_transaction(c" in program
    assert "_require_safe_existing_checkpoint_bridge(c)" in program
    assert "bridge_checkpoint_release(c" in program
    assert json.loads(command[at+6])["schema_version"] == 4
    assert json.loads(command[at+7]) == initial["rows"]
    assert command[-2:] == [str(root), str(dependency / "usr/lib/python3.12/site-packages")]
    assert ".venv/bin/python" not in " ".join(command[:at+5])
    for wrong in ({"schema_version": 2}, {"payload": "c"*40}):
        with pytest.raises(RuntimeError, match="OBSERVER_SEALED_ADOPTION_SCOPE"):
            observer._adopt_successor(root, {**plan, **wrong}, initial, dependency=dependency)


def test_fresh_existing_rehearsal_anchor_requires_runner_ancestry():
    receipt = {"mode": "OFFLINE_EXACT_EXISTING_ARCHIVE_FRESH_REHEARSAL",
               "runner_commit": "b"*40, "prior_receipt_sha256": "d"*64}
    calls = []
    observer._rehearsal_reviewed_anchor(receipt, "a"*40, "c"*40,
                                        lambda *args: calls.append(args))
    assert calls == [("merge-base", "--is-ancestor", "b"*40, "c"*40),
                     ("merge-base", "--is-ancestor", "a"*40, "b"*40)]
    with pytest.raises(RuntimeError, match="OBSERVER_SUCCESSOR_REHEARSAL_PRIOR"):
        observer._rehearsal_reviewed_anchor({**receipt, "prior_receipt_sha256": "bad"},
                                            "a"*40, "c"*40, lambda *args: None)


def test_fresh_existing_rehearsal_accepts_reviewed_main_ancestry():
    receipt = {"mode": "OFFLINE_EXACT_EXISTING_ARCHIVE_FRESH_REHEARSAL",
               "reviewed_main": "b"*40, "prior_receipt_sha256": "d"*64}
    calls = []
    observer._rehearsal_reviewed_anchor(receipt, "a"*40, "c"*40,
                                        lambda *args: calls.append(args))
    assert calls == [("merge-base", "--is-ancestor", "b"*40, "c"*40),
                     ("merge-base", "--is-ancestor", "a"*40, "b"*40)]

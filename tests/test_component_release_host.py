"""The actual management adapter's pure gates; no host/Exchange mutations."""
from __future__ import annotations

import importlib
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
host = importlib.import_module("component_release_host")


def _retained_observer_selector():
    """Exact previously accepted Observer selector, independent of next operation."""
    return b'''{
  "schema_version": 3,
  "component": "ENTRY_OBSERVER",
  "request_sha256": "96030518938ec900b5f32b347c923b2c7b60480aed6665e1b54cd32f57e5cd57",
  "sub_account": "ta-853ac5fcd58185697396d33cd57459fa",
  "historical_private_request_commit": "2c98ff90883dcffea69e2d3a050f70b5afc5c245"
}
'''


def _accepted_observer_selector():
    """Schema-4 exact selector from the accepted Observer release."""
    return b'''{
  "schema_version": 4,
  "component": "ENTRY_OBSERVER",
  "request_sha256": "9e0ae5af2184b5561c8ae0da0aeee0caccb7e58f85c1069794b865e8f922e050",
  "sub_account": "ta-853ac5fcd58185697396d33cd57459fa",
  "historical_private_request_commit": "2c98ff90883dcffea69e2d3a050f70b5afc5c245"
}
'''


def plan():
    return {
        "schema_version": 1, "component": "PRIVATE_RUNTIME", "baseline": "a" * 40,
        "payload": "b" * 40, "client_baseline": "c" * 40, "client_payload": "d" * 40,
        "dependency_commit": "e" * 40, "dependency_fingerprint": "f" * 64,
        "dependency_lock_sha256": "0" * 64, "sub_account": "ta-" + "a" * 32,
        "rehearsal_commit": "1" * 40, "rehearsal_sha256": "2" * 64,
        "rehearsal_log_sha256": "3" * 64,
        "rehearsal_receipt": "fixture/runs/20261203T141550Z_6e02ef40e5.json",
    }


def test_request_rejects_arbitrary_owner_and_commands():
    assert host.parse_request(json.dumps(plan()).encode()) == plan()
    for patch in (
        {"component": "OTHER"}, {"sub_account": "../etc"}, {"command": "arbitrary"},
        {"payload": "not a commit"}, {"dependency_fingerprint": "unknown"},
        {"rehearsal_receipt": "../runs/20261203T141550Z_6e02ef40e5.json"},
    ):
        with pytest.raises(RuntimeError, match="COMPONENT_HOST_REQUEST"):
            host.parse_request(json.dumps({**plan(), **patch}).encode())


def archive(name, kind=tarfile.REGTYPE):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        member = tarfile.TarInfo(name)
        member.type = kind
        data = b"exact"
        if kind == tarfile.REGTYPE:
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
        else:
            member.linkname = "/etc/passwd"
            tar.addfile(member)
    return buf.getvalue()


def test_git_archive_no_traversal_or_symlinks():
    assert host.archive_files(archive("src/worker.py")) == {"src/worker.py": b"exact"}
    for raw in (archive("../worker.py"), archive("/etc/worker"), archive("x", tarfile.SYMTYPE)):
        with pytest.raises(RuntimeError, match="COMPONENT_HOST_ARCHIVE"):
            host.archive_files(raw)


def test_exact_private_and_client_scope_rejects_unrelated_change():
    p = plan()

    def git(*args):
        if args[0] == "merge-base":
            return b""
        if args[0] == "diff":
            paths = (host._PRIVATE, *host._SHARED) if args[3] == p["baseline"] else host._SHARED
            return "\n".join(paths).encode()
        assert args[0] == "show"
        return b"same"

    host.verify_source_scope(p, "1" * 40, git)

    def bad(*args):
        return b"operations/dashboard/app.py" if args[0] == "diff" else git(*args)

    with pytest.raises(RuntimeError, match="EXACT_PAYLOAD_SCOPE"):
        host.verify_source_scope(p, "1" * 40, bad)


def test_controller_routes_component_before_legacy_installer():
    source = (Path(__file__).resolve().parents[1] /
              "operations/infrastructure/cripta-release-controller").read_text()
    main = source.split("def main() -> int:", 1)[1]
    assert main.index("_run_reviewed_component(") < main.index(
        "_select_scoped_purpose("
    )
    assert "operations=ledger" in main
    assert "COMPONENT_MANAGEMENT_DEADLINE_UNVERIFIED" in source


def test_controller_component_dispatch_binds_durable_request_history(monkeypatch, tmp_path):
    from importlib.machinery import SourceFileLoader
    from importlib.util import module_from_spec, spec_from_loader
    from types import SimpleNamespace

    controller_path = (Path(__file__).resolve().parents[1] /
                       "operations/infrastructure/cripta-release-controller")
    source = controller_path.read_text()
    loader = SourceFileLoader("cripta_release_controller_history_test", str(controller_path))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    controller = module_from_spec(spec)
    loader.exec_module(controller)

    target, tree = "a" * 40, "b" * 40
    selector = json.dumps({
        "schema_version": 6,
        "operation": "ACTIVATE_INITIAL_COMPONENT_REGISTRY",
        "generation_id": "initial-865-20261214",
    }).encode()
    history_main = "c" * 40
    history_raw = b'{"schema_version":6,"operation":"ACTIVATE_SEALED_SUCCESSOR"}'
    history_sha = host._hash(history_raw)
    history_calls = []
    fallback_calls = []
    operations = object()

    class FakeLedger:
        def __init__(self, actual):
            assert actual is operations

        def historical_request(self, main, request_sha):
            history_calls.append((main, request_sha))
            return history_raw if (main, request_sha) == (history_main, history_sha) else None

    job = SimpleNamespace(ReleaseJobLedger=FakeLedger)
    monkeypatch.setattr(controller, "_load_reviewed_job", lambda *_args: job)
    monkeypatch.setattr(controller, "CONTROLLER_STATE", tmp_path)
    monkeypatch.setattr(controller, "BACKUP_ROOT", tmp_path)
    monkeypatch.setattr(controller, "INSTALLER_LOCK", tmp_path / "release.lock")
    monkeypatch.setattr(controller, "_source_state", lambda: (target, True))
    monkeypatch.setattr(controller, "current_main", lambda: (target, tree))
    monkeypatch.setattr(controller, "_component_work_parent", lambda _selection: tmp_path)
    monkeypatch.setattr(controller, "_run", lambda _args: "1h 15min")
    monkeypatch.setattr(
        controller, "_check_pinned_component_source",
        lambda *_args, **_kwargs: None,
    )

    def git(*args):
        if args[0] == "ls-tree":
            return f"100644 blob {'d' * 40}\t{controller._COMPONENT_REQUEST}"
        if args[0] == "rev-parse":
            return tree
        raise AssertionError(args)

    def git_bytes(*args):
        if args == ("show", target + ":" + controller._COMPONENT_REQUEST):
            return selector
        if args[0] == "show":
            return b"# reviewed fixture module\n"
        raise AssertionError(args)

    monkeypatch.setattr(controller, "_git", git)
    monkeypatch.setattr(controller, "_component_git_bytes", git_bytes)

    def run_component_release(raw, **_kwargs):
        assert raw == selector
        observed = host._reviewed_request_bytes(
            history_main, history_sha,
            lambda *args: fallback_calls.append(args) or b"git-fallback",
        )
        assert observed == history_raw
        return "COMPONENT_REGISTRY_INITIAL_ACCEPTED"

    fake_host = SimpleNamespace(
        __file__="",
        _pinned_request_history=host._pinned_request_history,
        run_component_release=run_component_release,
    )

    def import_host(name):
        assert name == "component_release_host"
        fake_host.__file__ = str(Path(sys.path[0]) / "component_release_host.py")
        return fake_host

    monkeypatch.setattr(importlib, "import_module", import_host)
    assert controller._run_reviewed_component(
        target, tree, operations=operations,
    ) == "COMPONENT_REGISTRY_INITIAL_ACCEPTED"
    assert history_calls == [(history_main, history_sha)]
    assert fallback_calls == []

    main = source.split("def main() -> int:", 1)[1]
    assert "operations=ledger" in main


def test_reviewed_request_selects_exact_component_plan():
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/component_release_request.json")
    value = host._component_selector(_accepted_observer_selector())
    assert value is not None and value["component"] == "ENTRY_OBSERVER"
    assert value["request_sha256"] == host._hash(
        path.with_name("component_release_observer_request.json").read_bytes(),
    )
    historical = host._selected_observer_request(_retained_observer_selector())
    assert historical is not None and historical["schema_version"] == 3
    assert historical["request_sha256"] == (
        "96030518938ec900b5f32b347c923b2c7b60480aed6665e1b54cd32f57e5cd57"
    )


def test_reconcile_prior_attempt_requires_exact_old_binding_and_new_source(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "_protected", lambda *args, **kwargs: None)
    request_sha = "a" * 64
    old = "b" * 40
    new = "c" * 40
    journal = tmp_path / "attempt.jsonl"
    events = [
        {"phase": "ADMISSION", "main": old, "request_sha256": request_sha},
        {"phase": "ROLLBACK_START_INTENT"},
    ]
    journal.write_text("\n".join(json.dumps(row) for row in events) + "\n")
    backup = host._attempt_backup(tmp_path, request_sha, 1)
    backup.mkdir()
    unit = "cripta-private-runtime.service"
    neighbors = {"units": {}, "source": "same"}
    (backup / "manifest.json").write_text(json.dumps({
        "reviewed_main": old, "request_sha256": request_sha,
        "candidate_sha256": "artifact", "neighbors": neighbors,
        "dependent_identity": "identity",
    }))
    (backup / (unit + ".prior.json")).write_text(json.dumps({
        "binding_hex": None, "unit": {"Id": unit},
    }))
    args = (journal, tmp_path, request_sha)
    proof = ({unit: None}, neighbors, "identity", "artifact")
    assert host._reconcile_prior_attempt(*args, new, *proof) == 2
    with pytest.raises(RuntimeError, match="RETRY_REQUIRES_REPAIRED_SOURCE"):
        host._reconcile_prior_attempt(*args, old, *proof)
    with pytest.raises(RuntimeError, match="PRIOR_ROLLBACK_BINDING_DRIFT"):
        host._reconcile_prior_attempt(
            *args, new, {unit: b"changed"}, neighbors, "identity", "artifact",
        )
    journal.write_text("\n".join(json.dumps(row) for row in (
        events[0], {"phase": "DEPLOY_START_INTENT"},
    )))
    with pytest.raises(RuntimeError, match="PRIOR_OUTCOME_RECONCILE_FIRST"):
        host._reconcile_prior_attempt(*args, new, *proof)

    # Same candidate, explicit read-only refusal and complete rollback.
    phases = [
        "DEPLOY_IDENTITY_VERIFIED",
        "COMPONENT_FAILURE_CAUSE:COMPONENT_HOST_SIGNED_WAIT_EXPIRED",
        "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
        "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT", "ROLLBACK_IDENTITY_VERIFIED",
        "ROLLBACK_SIGNED_VERIFIED", "COMPONENT_ROLLBACK_VERIFIED",
    ]
    journal.write_bytes(b"".join(host._json(row) + b"\n" for row in (
        events[0], *({"phase": phase} for phase in phases),
    )))
    assert host._reconcile_prior_attempt(*args, old, *proof) == 2
    with pytest.raises(RuntimeError, match="PRIOR_ROLLBACK_BINDING_DRIFT"):
        host._reconcile_prior_attempt(
            *args, old, {unit: b"changed"}, neighbors, "identity", "artifact",
        )


def _ws_status(connected, verified):
    return {
        "private": {
            "state": "connected", "connected_at_epoch": connected,
            "subscriptions_confirmed_at_epoch": connected,
            "subscriptions_topics": [
                "order.linear", "execution.linear", "position.linear", "wallet",
            ],
            "last_verified_message_epoch": verified, "hot_positions": 0, "hot_orders": 0,
        },
        "trade": {"state": "authenticated-locked", "commands_sent": 0},
        "schema": {"state": "READY"}, "identity": {"state": "READY"},
    }


def test_ready_status_must_belong_to_current_worker_generation(tmp_path, monkeypatch):
    sub = "ta-" + "a" * 32
    monkeypatch.setattr(host, "_STATUS", tmp_path)
    directory = tmp_path / ("sub-" + sub)
    directory.mkdir()
    paths = (tmp_path / "status.json", directory / ("status-" + sub + ".json"))
    now = int(host.time.time())
    generation = ((12, 100, now - 5), (13, 101, now - 4))
    for path in paths:
        path.write_text(json.dumps(_ws_status(now - 60, now - 1)))
    assert not host._status_ready(sub, generation)
    for path in paths:
        path.write_text(json.dumps(_ws_status(now - 3, now - 1)))
    assert host._status_ready(sub, generation)
    paths[1].write_text(json.dumps({"private": {"state": "starting"}}))
    assert not host._status_ready(sub, generation)


def test_wait_for_new_ws_without_calling_signed_ipc_early(monkeypatch):
    generation = ((12, 100, 90), (13, 101, 91))
    monkeypatch.setattr(host, "_private_generation", lambda _sub: generation)
    readiness = iter((False, False, True, True))
    monkeypatch.setattr(host, "_status_ready", lambda *_args: next(readiness))
    calls = []
    monkeypatch.setattr(host.time, "sleep", lambda _delay: calls.append("wait"))
    at = host.datetime.fromtimestamp(100, host.UTC)
    proof = {"signed": {label: {"observed_at": at.isoformat()} for label in ("MAIN", "SUB")}}
    monkeypatch.setattr(host, "_signed", lambda _root: (calls.append("signed"), proof)[1])
    monkeypatch.setattr(host, "_signed_state", lambda _proof: ("SIGNED_FLAT", at))
    assert host._ready_signed(Path("/fixture"), "sub") == proof
    assert calls == ["wait", "wait", "signed"]


def test_generation_changes_during_signed_read_fail_closed(monkeypatch):
    initial = ((12, 100, 90), (13, 101, 91))
    other = ((14, 102, 95), (13, 101, 91))
    generations = iter((initial, initial, other))
    monkeypatch.setattr(host, "_private_generation", lambda _sub: next(generations))
    monkeypatch.setattr(host, "_status_ready", lambda *_args: True)
    monkeypatch.setattr(host, "_signed", lambda _root: {})
    monkeypatch.setattr(host, "_signed_state", lambda _proof: ("SIGNED_FLAT", None))
    with pytest.raises(RuntimeError, match="STARTUP_GENERATION_CHANGED"):
        host._ready_signed(Path("/fixture"), "sub")


def test_execstart_reload_metadata_is_not_component_identity():
    old = ("{ path=/bin/python ; argv[]=/bin/python /srv/worker.py ; ignore_errors=no"
           " ; start_time=[Thu 2026-12-03 21:10:16 UTC] ; stop_time=[n/a]"
           " ; pid=2712098 ; code=(null) ; status=0/0 }")
    reloaded = old.replace("Thu 2026-12-03 21:10:16 UTC", "n/a").replace(
        "pid=2712098", "pid=0",
    )
    assert host._static_execstart(old) == host._static_execstart(reloaded)
    assert host._static_execstart(old) != host._static_execstart(
        reloaded.replace("/srv/worker.py", "/srv/other.py"),
    )
    assert host._static_execstart(old) != host._static_execstart(
        reloaded.replace("ignore_errors=no", "ignore_errors=yes"),
    )
    before = {"units": {"worker": {"ExecStart": old, "MainPID": "2712098",
                                   "NRestarts": "0"}}, "global": "same"}
    after = {"units": {"worker": {"ExecStart": host._static_execstart(reloaded),
                                  "MainPID": "2712098", "NRestarts": "0",
                                  "process": {"start_ticks": "123"}, "config_sha256": {}}},
             "global": "same"}
    assert host._neighbor_prior_matches(before, after)
    after["units"]["worker"]["MainPID"] = "999"
    assert not host._neighbor_prior_matches(before, after)
    after["units"]["worker"]["MainPID"] = "2712098"
    import copy

    saved = copy.deepcopy(after)
    after["units"]["worker"]["process"]["start_ticks"] = "124"
    assert not host._neighbor_prior_matches(saved, after)
    after = copy.deepcopy(saved)
    after["units"]["worker"]["config_sha256"]["unit"] = "changed"
    assert not host._neighbor_prior_matches(saved, after)


def test_reviewed_observer_signed_program_uses_both_fixed_helpers_and_redacts():
    import subprocess

    sources = {
        "component_release_exit_signed_preflight": "PROOF = 'fixture'\n",
        "component_release_signed_evidence": (
            "from component_release_exit_signed_preflight import PROOF\n"
            "def collect_component_signed_evidence_once(*, observer_release):\n"
            "    assert observer_release\n"
            "    return {'fixture': PROOF}\n"
        ),
    }
    program = host._observer_signed_program(sources)
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", program],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0 and json.loads(result.stdout) == {"fixture": "fixture"}
    for message, token in (
        ("P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE", "P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE"),
        ("arbitrary private data", "CHILD_UNCLASSIFIED"),
    ):
        sources["component_release_signed_evidence"] = (
            "def collect_component_signed_evidence_once(*, observer_release):\n"
            f"    raise RuntimeError({message!r})\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-c", host._observer_signed_program(sources)],
            capture_output=True, text=True, timeout=5,
        )
        assert result.returncode == 1 and not result.stdout
        assert result.stderr.strip() == "OBSERVER_SIGNED_READER_FAILURE:" + token


def test_observer_signed_launcher_preserves_actor_and_failure_token(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def launch(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(
            returncode=1, stdout="", stderr=(
                "OBSERVER_SIGNED_READER_FAILURE:P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE\n"
                "arbitrary private data"
            ),
        )

    monkeypatch.setattr(host.subprocess, "run", launch)
    with pytest.raises(RuntimeError, match=(
        "^COMPONENT_HOST_OBSERVER_SIGNED_P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE$"
    )):
        host._cripta_read(Path("/fixture"), "/fixture/client", ["-c", "fixture"],
                          observer_signed=True)
    command, kwargs = calls[0]
    assert "--expand-environment=no" in command
    assert "--property=User=cripta" in command and "--property=Group=cripta" in command
    assert "--property=ProtectSystem=strict" in command
    assert "--property=TimeoutStartSec=40" in command
    assert kwargs["timeout"] == 45


def successor_plan():
    prior = plan()
    return {**prior, "schema_version": 2, "baseline": prior["payload"],
            "payload": "4" * 40, "prior_request_commit": "5" * 40,
            "helper_commit": "6" * 40}


def test_private_successor_exact_worker_delta_and_unchanged_contract():
    p = successor_plan()
    assert host.parse_request(json.dumps(p).encode()) == p

    def git(*args):
        if args[0] == "merge-base":
            return b""
        if args[0] == "diff":
            paths = (host._PRIVATE,) if args[3] == p["baseline"] else host._SHARED
            return "\n".join(paths).encode()
        assert args[0] == "show"
        return b"same"

    host.verify_source_scope(p, "7" * 40, git)
    host.verify_successor_prior_plan(p, plan(), p["helper_commit"])

    def unrelated(*args):
        if args[0] == "diff" and args[3] == p["baseline"]:
            return (host._PRIVATE + "\noperations/dashboard/app.py").encode()
        return git(*args)

    with pytest.raises(RuntimeError, match="EXACT_PAYLOAD_SCOPE"):
        host.verify_source_scope(p, "7" * 40, unrelated)

    def changed_worker(*args):
        if args == ("show", "7" * 40 + ":" + host._PRIVATE):
            return b"different"
        return git(*args)

    with pytest.raises(RuntimeError, match="REVIEWED_PAYLOAD_DRIFT"):
        host.verify_source_scope(p, "7" * 40, changed_worker)

    def changed_abi(*args):
        if args == ("show", p["payload"] + ":" + host._SHARED[0]):
            return b"different"
        return git(*args)

    with pytest.raises(RuntimeError, match="SUCCESSOR_CLIENT_ABI_DRIFT"):
        host.verify_source_scope(p, "7" * 40, changed_abi)


def test_private_successor_prior_plan_cannot_change_dependency_or_helper():
    p = successor_plan()
    for key, value in (("baseline", "8" * 40), ("client_payload", "8" * 40),
                       ("dependency_fingerprint", "8" * 64), ("helper_commit", "8" * 40)):
        with pytest.raises(RuntimeError, match="SUCCESSOR_"):
            host.verify_successor_prior_plan({**p, key: value}, plan(), "6" * 40)
    with pytest.raises(RuntimeError, match="REQUEST_FIELDS"):
        host.parse_request(json.dumps({**plan(), "helper_commit": "6" * 40}).encode())
    with pytest.raises(RuntimeError, match="REQUEST_FIELDS"):
        host.parse_request(json.dumps({k: v for k, v in p.items()
                                       if k != "prior_request_commit"}).encode())


def test_private_successor_marker_compare_and_swap(tmp_path, monkeypatch):
    import os

    marker = tmp_path / "COMPONENT_INSTALLED_COMMIT"
    marker.write_bytes(b"a" * 40 + b"\n")
    marker.chmod(0o440)
    monkeypatch.setattr(host, "_protected", lambda path, **kwargs: path.stat())
    monkeypatch.setattr(host.os, "fchown", lambda *args: None)
    host._advance_component_marker(marker, "a" * 40, "b" * 40, os.getgid())
    assert marker.read_bytes() == b"b" * 40 + b"\n"
    with pytest.raises(RuntimeError, match="SUCCESSOR_MARKER_COMPARE"):
        host._advance_component_marker(marker, "a" * 40, "c" * 40, os.getgid())
    assert marker.read_bytes() == b"b" * 40 + b"\n"
    assert list(tmp_path.iterdir()) == [marker]


def test_private_successor_rejects_unaccepted_prior_receipt(tmp_path, monkeypatch):
    p = successor_plan()
    prior = json.dumps(plan()).encode()
    journal = tmp_path / ("component-" + host._hash(prior) + ".jsonl")
    journal.write_text(json.dumps({"phase": "COMPONENT_RUNTIME_ACCEPTANCE_PENDING"}) + "\n")
    monkeypatch.setattr(host, "_protected", lambda *args, **kwargs: None)

    def git(*args):
        assert args[0] == "show"
        return prior

    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_RECEIPT"):
        host._verify_prior_successor(p, "7" * 40, git, tmp_path, ())


def test_successor_rehearsal_accepts_exact_sealed_worktree_receipt_only():
    p = successor_plan()
    parent = Path("/data/cripta/research/testenvs/p90_causal_candidate_865")
    path = parent / "runs/20261205T000000Z_1234567890.json"
    receipt = {
        "mode": "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL",
        "github_tree_inventory_sha256": "a" * 64,
        "candidate_root": str(parent / p["rehearsal_commit"]),
    }
    assert host._rehearsal_mode_verified(p, receipt, path)
    assert not host._rehearsal_mode_verified(plan(), receipt, path)
    for patch in ({"mode": "UNKNOWN"}, {"github_tree_inventory_sha256": "bad"},
                  {"candidate_root": "/tmp/not-the-candidate"}):
        assert not host._rehearsal_mode_verified(p, {**receipt, **patch}, path)
    assert not host._rehearsal_mode_verified(p, receipt, Path("/tmp/runs/receipt.json"))

@pytest.mark.parametrize("drift", [None, "request", "manifest", "binding", "loaded"])
def test_committed_private_reuses_receipt_without_startup(tmp_path, monkeypatch, drift):
    from types import SimpleNamespace

    p = successor_plan()
    raw = host._json(p)
    accepted_main, main = "a" * 40, "f" * 40
    root = tmp_path / "private_runtime" / "releases" / p["payload"]
    root.mkdir(parents=True)
    (root.parent.parent / "COMPONENT_INSTALLED_COMMIT").write_text(p["payload"] + "\n")
    manifest = b"exact installed manifest"
    (root / "COMPONENT_MANIFEST.json").write_bytes(manifest)
    journal = tmp_path / ("component-" + host._hash(raw) + ".jsonl")
    journal.write_bytes(b"\n".join(host._json(row) for row in (
        {"phase": "ADMISSION", "request_sha256": host._hash(raw), "main": accepted_main},
        {"phase": "COMPONENT_RELEASE_COMMITTED", "installed": p["payload"],
         "reviewed_main": accepted_main, "artifact_sha256": host._hash(manifest)},
    )) + b"\n")
    if drift == "manifest":
        (root / "COMPONENT_MANIFEST.json").write_bytes(b"wrong")
    lock = tmp_path / "lock"
    lock.touch()
    calls = []

    def git(*args):
        if args[0] == "merge-base":
            assert args == ("merge-base", "--is-ancestor", accepted_main, main)
            return b""
        assert args == ("show", accepted_main + ":operations/infrastructure/"
                        "component_release_request.json")
        return b"wrong" if drift == "request" else raw

    def forbidden(*_args, **_kwargs):
        pytest.fail("completed private release must not rerun candidate or signed admission")

    def loaded(unit, path, entry, *, commit):
        assert path == root and entry == host._PRIVATE and commit == p["payload"]
        if drift == "loaded":
            raise RuntimeError("COMPONENT_HOST_PROCESS_CWD")
        calls.append(unit)

    def read_artifact(plan, helper, _git, path):
        assert plan == p and helper == p["helper_commit"] and path == root
        return {"worker": b"exact"}

    def verify_artifact(path, files, fingerprint, actual):
        assert path == root and files == {"worker": b"exact"}
        assert fingerprint == p["dependency_fingerprint"] and actual == manifest
        calls.append("artifact")

    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host.grp, "getgrnam", lambda _name: SimpleNamespace(gr_gid=107))
    monkeypatch.setattr(host, "_protected", lambda *_a, **_k: None)
    monkeypatch.setattr(host, "component_release_root", lambda *_a: root)
    monkeypatch.setattr(host, "_candidate_files", read_artifact)
    monkeypatch.setattr(host, "_verify_artifact", verify_artifact)
    monkeypatch.setattr(host, "_loaded", loaded)
    monkeypatch.setattr(host.SystemdComponentBindings, "_path", staticmethod(lambda unit: unit))
    monkeypatch.setattr(
        host.SystemdComponentBindings, "_read",
        staticmethod(lambda _path: b"wrong" if drift == "binding" else b"binding"),
    )
    monkeypatch.setattr(host, "pinned_binding", lambda *_a: b"binding")
    monkeypatch.setattr(host, "verify_source_scope", forbidden)
    monkeypatch.setattr(host, "verify_rehearsal", forbidden)
    monkeypatch.setattr(host, "_ready_signed", forbidden)
    monkeypatch.setattr(host, "_observer_signed_reader", forbidden)
    monkeypatch.setattr(host, "_load_observer_adapter", forbidden)

    def run():
        return host.run_component_release(
            raw, reviewed_main=main, git_bytes=git, source_check=lambda: None,
            state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
        )

    if drift:
        code = {
            "request": "PRIVATE_ACCEPTED_REQUEST_DRIFT",
            "manifest": "PRIVATE_ACCEPTED_ARTIFACT_DRIFT",
            "binding": "PRIVATE_ACCEPTED_BINDING_DRIFT",
            "loaded": "PROCESS_CWD",
        }[drift]
        with pytest.raises(RuntimeError, match=code):
            run()
    else:
        assert run() == "COMPONENT_ALREADY_ACCEPTED"
        assert calls[0] == "artifact" and len(calls) == 3



@pytest.mark.parametrize("drift", [None, "unrelated", "old_pid", "new_pid", "config", "dependent"])
def test_only_receipt_proven_neighbor_transition_is_admitted(drift):
    from copy import deepcopy

    p = successor_plan()
    units = ("cripta-private-runtime.service",
             "cripta-private-runtime@" + p["sub_account"] + ".service")
    dependent = "cripta-universal-entry-consumer@" + p["sub_account"] + ".service"
    saved = {"global": "same", "units": {"unrelated": {"process": None}}}
    current = deepcopy(saved)
    prior, processes = {}, {}
    for index, unit in enumerate(units):
        old = str(host.component_release_root("PRIVATE_RUNTIME", p["baseline"]))
        new = str(host.component_release_root("PRIVATE_RUNTIME", p["payload"]))
        binding = str(host.SystemdComponentBindings._path(unit))
        a = host.pinned_binding("PRIVATE_RUNTIME", unit, p["baseline"])
        b = host.pinned_binding("PRIVATE_RUNTIME", unit, p["payload"])
        old_unit = {"WorkingDirectory": old, "MainPID": str(100 + index), "NRestarts": "0",
                    "ExecStart": "{ path=" + old + "/python ; argv[]=" + old + "/python"
                    " ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }"}
        prior[unit] = {"unit": old_unit, "binding_hex": a.hex()}
        saved["units"][unit] = {
            **host._static_unit(old_unit),
            "config_sha256": {binding: host._hash(a), "other": "same"},
            "process": {"cwd": old, "exe": "/python", "start_ticks": str(10 + index),
                        "argv_sha256": "old"},
        }
        current["units"][unit] = {
            **saved["units"][unit], "MainPID": str(200 + index), "WorkingDirectory": new,
            "ExecStart": host._static_execstart(old_unit["ExecStart"]).replace(old, new),
            "config_sha256": {binding: host._hash(b), "other": "same"},
            "process": {"cwd": new, "exe": "/python", "start_ticks": str(20 + index),
                        "argv_sha256": "new"},
        }
        processes[unit] = {"pid": 200 + index, "commit": p["payload"], "cwd": new,
                           "ticks": str(20 + index), "restarts": "0"}
    saved["units"][dependent] = {
        "MainPID": "103", "NRestarts": "0", "config_sha256": {"unit": "same"},
        "process": {"start_ticks": "13", "argv_sha256": "same"},
    }
    current["units"][dependent] = deepcopy(saved["units"][dependent])
    current["units"][dependent]["MainPID"] = "203"
    current["units"][dependent]["process"]["start_ticks"] = "23"
    if drift == "unrelated":
        current["units"]["unrelated"]["process"] = "changed"
    elif drift == "old_pid":
        saved["units"][units[0]]["MainPID"] = "99"
    elif drift == "new_pid":
        current["units"][units[0]]["MainPID"] = "99"
    elif drift == "config":
        current["units"][units[0]]["config_sha256"]["other"] = "changed"
    assert host._match_accepted_neighbor_transition(
        saved, current, plan=p, prior_units=prior, processes=processes,
        dependent_verified=drift != "dependent",
    ) is (drift is None)


@pytest.mark.parametrize("drift", [None, "digest", "selection", "scope"])
def test_selected_observer_does_not_require_private_release(tmp_path, monkeypatch, drift):
    from types import SimpleNamespace

    main = "a" * 40
    selected = b"exact Observer request"
    selection = {
        "schema_version": 3, "component": "ENTRY_OBSERVER",
        "sub_account": successor_plan()["sub_account"],
        "historical_private_request_commit": "b" * 40,
        "request_sha256": host._hash(selected) if drift != "digest" else "0" * 64,
    }
    if drift == "scope":
        selection["component"] = "POSTGRESQL"
    raw = host._json(selection)
    lock = tmp_path / "lock"
    lock.touch()

    def git(*args):
        assert args[0] == "show"
        if args[1] == main + ":operations/infrastructure/component_release_request.json":
            return b"wrong" if drift == "selection" else raw
        if args[1] == main + ":operations/infrastructure/component_release_timing.json":
            return (Path(host.__file__).parent / "component_release_timing.json").read_bytes()
        assert args[1] == (main + ":operations/infrastructure/"
                           "component_release_observer_request.json")
        return selected

    def forbidden(*_a, **_kw):
        pytest.fail("selected Observer must not read unrelated private admission")

    def run_observer(request, **kwargs):
        assert request == selected and kwargs["sub"] == selection["sub_account"]
        assert kwargs["timing"].startup_seconds == 660
        unchanged = {"units": {}, "global": "same"}
        assert kwargs["historical_neighbors"](unchanged, unchanged)
        return "COMPONENT_RUNTIME_ACCEPTED"

    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", lambda *_a, **_kw: None)
    for name in ("_ready_signed", "_accepted_private_root", "verify_source_scope",
                 "verify_rehearsal", "_observer_signed_reader"):
        monkeypatch.setattr(host, name, forbidden)
    monkeypatch.setattr(host, "_load_observer_adapter",
                        lambda *_a: SimpleNamespace(run_observer_release=run_observer))

    def run():
        return host.run_component_release(
            raw, reviewed_main=main, git_bytes=git, source_check=lambda: None,
            state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
        )
    if drift:
        with pytest.raises(RuntimeError, match="SELECTED_COMPONENT_"):
            run()
    else:
        assert run() == "COMPONENT_RUNTIME_ACCEPTED"


def test_accepted_observer_selector_matches_exact_retained_request_bytes():
    root = Path(__file__).resolve().parents[1] / "operations/infrastructure"
    selection = host._component_selector(_accepted_observer_selector())
    assert selection is not None and selection["component"] == "ENTRY_OBSERVER"
    assert selection["request_sha256"] == host._hash(
        (root / "component_release_observer_request.json").read_bytes(),
    )


@pytest.mark.parametrize("positions,orders,commands", [(0, 0, 0), (1, 2, 3), (60, 120, 12)])
def test_private_technical_scope_independent_of_trade_inventory(
    tmp_path, monkeypatch, positions, orders, commands,
):
    sub = "ta-" + "a" * 32
    monkeypatch.setattr(host, "_STATUS", tmp_path)
    directory = tmp_path / ("sub-" + sub)
    directory.mkdir()
    paths = (tmp_path / "status.json", directory / ("status-" + sub + ".json"))
    now = int(host.time.time())
    generation = ((12, 100, now - 5), (13, 101, now - 5))
    accounts = (("ta-" + "b" * 32, "ac-" + "c" * 32), (sub, "ac-" + "d" * 32))
    for path, (account, connector) in zip(paths, accounts, strict=True):
        status = _ws_status(now - 3, now - 1)
        status["private"].update(hot_positions=positions, hot_orders=orders,
                                 reconciliation_error_kind="EXCHANGE_READ_UNAVAILABLE",
                                 reconciliation_error="transient")
        status["trade"]["commands_sent"] = commands
        status["identity"].update(trading_account_id=account, account_connector_id=connector)
        status["command"] = {"state": "running", "heartbeat_epoch": now}
        path.write_text(json.dumps(status))
    assert host._private_technical_sample(sub, generation) == accounts
    status["command"]["heartbeat_epoch"] = now - 60
    paths[1].write_text(json.dumps(status))
    assert host._private_technical_sample(sub, generation) is None
    status["command"]["heartbeat_epoch"] = now
    status["identity"]["trading_account_id"] = accounts[0][0]
    paths[1].write_text(json.dumps(status))
    with pytest.raises(RuntimeError, match="PRIVATE_STATUS_ACCOUNT_SCOPE"):
        host._private_technical_sample(sub, generation)


def test_unavailable_recovery_observation_does_not_assert_flat(monkeypatch):
    def unavailable(*a, **kw):
        raise RuntimeError("COMPONENT_HOST_CRIPTA_READ_UNVERIFIED")
    monkeypatch.setattr(host, "_cripta_read", unavailable)
    result = host._private_recovery_observation(
        Path("/fixture"), (("account-a", "connector-a"), ("account-b", "connector-b")),
        ((1, 10, 90), (2, 20, 91)),
    )
    assert result["accounts"] == [{"state": "NOT_VERIFIED"}, {"state": "NOT_VERIFIED"}]
    assert result["financial_readiness"] == "NOT_CHECKED"
    assert result["history_recovery"] == "NOT_ATTESTED_BY_INSTALLER"


def test_selected_observer_calls_actual_adapter_with_reviewed_timing(tmp_path, monkeypatch):
    import importlib

    adapter = importlib.import_module("component_release_observer")
    root = Path(host.__file__).parent
    raw = _accepted_observer_selector()
    selected = (root / "component_release_observer_request.json").read_bytes()
    main = "a" * 40
    lock = tmp_path / "lock"
    lock.touch()
    calls = []

    def git(*args):
        assert args[0] == "show" and args[1].startswith(main + ":")
        name = Path(args[1].split(":", 1)[1]).name
        return raw if name == "component_release_request.json" else (root / name).read_bytes()

    def stop_at_parser(request):
        assert request == selected
        calls.append("actual-adapter-entered")
        raise RuntimeError("TEST_STOP_BEFORE_HOST_EFFECTS")

    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", lambda *_a, **_kw: None)
    monkeypatch.setattr(host, "_load_observer_adapter", lambda *_a: adapter)
    monkeypatch.setattr(adapter, "parse_observer_request", stop_at_parser)
    with pytest.raises(RuntimeError, match="TEST_STOP_BEFORE_HOST_EFFECTS"):
        host.run_component_release(
            raw, reviewed_main=main, git_bytes=git, source_check=lambda: None,
            state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
        )
    assert calls == ["actual-adapter-entered"]



def test_fixed_selector_supports_private_and_observer_without_relabeling_history():
    payload = json.dumps(plan()).encode()
    main = "a"*40
    selector = {"schema_version": 4, "component": "PRIVATE_RUNTIME",
                "request_sha256": host._hash(payload)}
    raw = json.dumps(selector).encode()
    assert host._component_selector(raw) == selector
    reads = []

    def git(*args):
        reads.append(args)
        return raw if args[-1] == main + ":" + host._SELECTOR_PATH else payload

    assert host._private_request_at(main, git) == payload
    assert reads == [
        ("show", main + ":" + host._SELECTOR_PATH),
        ("show", main + ":" + host._SELECTED_PAYLOADS["PRIVATE_RUNTIME"]),
    ]
    assert host._private_request_at(main, lambda *a: payload) == payload
    with pytest.raises(RuntimeError, match="SELECTED_COMPONENT_DIGEST"):
        host._selected_payload(selector, main, lambda *a: b"wrong")
    observer = {**selector, "component": "ENTRY_OBSERVER", "sub_account": plan()["sub_account"],
                "historical_private_request_commit": main}
    assert host._component_selector(json.dumps(observer).encode()) == observer


@pytest.mark.parametrize("component", ["MARKET_SOURCE", "ENTRY", "EXIT", "DISPATCHER",
                                       "GATEWAY", "DASHBOARD_PRESENTATION"])
def test_known_but_unimplemented_selector_never_falls_back(component):
    request = {"schema_version": 4, "component": component, "request_sha256": "a"*64}
    with pytest.raises(RuntimeError, match="SELECTED_COMPONENT_ADAPTER_NOT_IMPLEMENTED"):
        host._component_selector(json.dumps(request).encode())


@pytest.mark.parametrize("extra", [
    {"path": "../../other"}, {"module": "untrusted"}, {"command": "arbitrary"},
    {"component": "UNKNOWN"}, {"request_sha256": "invalid"},
])
def test_selector_rejects_unreviewed_paths_and_authority(extra):
    request = {"schema_version": 4, "component": "PRIVATE_RUNTIME", "request_sha256": "a"*64}
    with pytest.raises(RuntimeError, match="SELECTED_COMPONENT_"):
        host._component_selector(json.dumps({**request, **extra}).encode())


@pytest.fixture
def registry_delivery_admission(monkeypatch):
    import stat
    from types import SimpleNamespace

    root = Path("/srv/cripta/components")
    checks = []
    monkeypatch.setattr(host, "_COMPONENTS", root)
    monkeypatch.setattr(host.grp, "getgrnam", lambda name: SimpleNamespace(gr_gid=109))

    def protected(path, *, directory=False):
        assert directory
        checks.append(path)
        return SimpleNamespace(st_gid=109, st_mode=stat.S_IFDIR | 0o750)

    monkeypatch.setattr(host, "_protected", protected)
    return root, checks


def test_registry_delivery_requires_fixed_root_and_protected_ancestors(
    registry_delivery_admission,
):
    root, checks = registry_delivery_admission
    assert host._registry_delivery_root() == (root / "registry-receipts", 109)
    assert checks == [Path("/"), Path("/srv"), Path("/srv/cripta"), root,
                      root / "registry-receipts"]


@pytest.mark.parametrize("fault", ["missing", "ancestor", "wrong_group", "wrong_mode"])
def test_registry_delivery_admission_fails_closed(
    registry_delivery_admission, monkeypatch, fault,
):
    import stat
    from types import SimpleNamespace

    root, _ = registry_delivery_admission
    good = host._protected

    def protected(path, **kwargs):
        if fault == "missing" and path == root / "registry-receipts":
            raise FileNotFoundError(path)
        if fault == "ancestor" and path == root.parent:
            raise RuntimeError("COMPONENT_HOST_PROTECTED_PATH")
        if path == root / "registry-receipts":
            if fault == "wrong_group":
                return SimpleNamespace(st_gid=0, st_mode=stat.S_IFDIR | 0o750)
            if fault == "wrong_mode":
                return SimpleNamespace(st_gid=109, st_mode=stat.S_IFDIR | 0o755)
        return good(path, **kwargs)

    monkeypatch.setattr(host, "_protected", protected)
    with pytest.raises((FileNotFoundError, RuntimeError),
                       match="registry-receipts|PROTECTED_PATH|REGISTRY_DELIVERY_ROOT"):
        host._registry_delivery_root()


def test_registry_factory_connects_delivery_from_exact_source(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    source = Path(host.__file__).resolve().parents[2]
    state = tmp_path / "state"
    state.mkdir()
    closure = state / "component-verified-test"
    closure.mkdir()
    journal = state / "component-registry"
    journal.mkdir(mode=0o700)
    lock = tmp_path / "release.lock"
    lock.touch()
    delivery = tmp_path / "registry-receipts"
    delivery.mkdir(mode=0o750)
    main = "a" * 40
    names = (
        "bybit_workbench.component_compatibility_registry",
        "component_registry_receipts", "component_registry_writer",
        "component_registry_peer", "component_dependency_closure",
        "bybit_workbench.p90_component_contracts",
        "component_registry_health_shadow", "component_registry_account_shadow",
        "component_registry_r06_shadow", "component_registry_observer_market_shadow",
        "component_registry_private_proof_shadow", "component_registry_private_proof_endpoint",
        "component_registry_private_proof_collector", "component_registry_remaining_sources",
        "component_registry_remaining_live", "component_registry_account_health_collector",
        "component_registry_market_collector",
    )
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)

    def protected(path, *, directory=False):
        info = path.stat()
        assert path.is_dir() == directory
        return SimpleNamespace(st_gid=0, st_mode=info.st_mode,
                               st_dev=info.st_dev, st_ino=info.st_ino)

    def git(action, spec):
        assert action == "show" and spec.startswith(main + ":")
        return (source / spec.split(":", 1)[1]).read_bytes()

    monkeypatch.setattr(host, "__file__", str(closure / "component_release_host.py"))
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", protected)
    monkeypatch.setattr(host, "_registry_delivery_root", lambda: (delivery, 109))
    monkeypatch.setattr(host.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected child"))
    checks = []
    fd = os.open(lock, os.O_RDWR)
    try:
        adapter = host._load_registry_writer(
            main, git, lambda: checks.append("source"), state, lock, fd,
        )
        store = adapter._writer.receipts
        assert store.root == journal and store.owner_uid == 0
        assert store.delivery.root == delivery and store.delivery.reader_gid == 109
        assert store.delivery.owner_uid == 0
        assert adapter.parent == host._COMPONENTS / "dependencies"
        for name, path in zip(names[:3], (
            "src/bybit_workbench/component_compatibility_registry.py",
            "operations/infrastructure/component_registry_receipts.py",
            "operations/infrastructure/component_registry_writer.py",
        ), strict=True):
            module = sys.modules[name]
            assert module.__dict__.get("__cripta_reviewed_main__") == main
            assert module.__dict__.get("__cripta_source_sha256__") == host._hash(
                (source / path).read_bytes()
            )

        import component_registry_backfill as backfill
        token = backfill._PREINITIAL_INVENTORY_READ.set(True)
        try:
            catalogue = host._load_registry_shadow_verifiers(
                main, git, lambda: checks.append("source"), state, lock, fd,
            )
        finally:
            backfill._PREINITIAL_INVENTORY_READ.reset(token)
        assert catalogue is sys.modules["bybit_workbench.p90_component_contracts"]
        assert all(name in sys.modules for name in names[5:])
        assert checks == ["source"] * 5
        assert not list(journal.iterdir()) and not list(delivery.iterdir())
    finally:
        os.close(fd)
        for name in names:
            sys.modules.pop(name, None)


@pytest.fixture
def registry_shadow_closure(tmp_path, monkeypatch):
    """Use actual Git candidate files, not stand-in verifier implementations."""
    import os
    from types import SimpleNamespace

    from bybit_workbench import component_compatibility_registry  # noqa: F401

    root = Path(host.__file__).resolve().parents[2]
    state = tmp_path / "state"
    state.mkdir()
    closure = state / "component-verified-test"
    closure.mkdir()
    lock = tmp_path / "release.lock"
    lock.touch()
    main = "a" * 40
    names = (
        "bybit_workbench.p90_component_contracts",
        "component_registry_health_shadow",
        "component_registry_account_shadow",
        "component_registry_r06_shadow",
        "component_registry_observer_market_shadow",
        "component_registry_private_proof_shadow",
        "component_registry_private_proof_endpoint",
        "component_registry_private_proof_collector",
        "component_registry_remaining_sources",
        "component_registry_remaining_live",
        "component_registry_account_health_collector",
        "component_registry_market_collector",
    )
    previous = {name: sys.modules.pop(name, None) for name in names}
    for name in ("component_registry_writer", "component_registry_receipts",
                 "component_registry_backfill"):
        importlib.import_module(name)
    monkeypatch.setattr(host, "__file__", str(closure / "component_release_host.py"))
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", lambda path, **kw: SimpleNamespace(
        st_dev=path.stat().st_dev, st_ino=path.stat().st_ino,
    ))
    monkeypatch.setattr(host, "_write", lambda *a, **kw: pytest.fail("unexpected write"))
    monkeypatch.setattr(host.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected child"))
    reads = []
    checks = []

    def git(action, spec):
        assert action == "show" and spec.startswith(main + ":")
        path = spec.split(":", 1)[1]
        reads.append(path)
        return (root / path).read_bytes()

    fd = os.open(lock, os.O_RDWR)
    try:
        yield SimpleNamespace(
            main=main, git=git, check=lambda: checks.append("source"),
            state=state, closure=closure, lock=lock, fd=fd, names=names,
            reads=reads, checks=checks,
        )
    finally:
        os.close(fd)
        for name, module in previous.items():
            sys.modules.pop(name, None)
            if module is not None:
                sys.modules[name] = module


def test_registry_shadow_closure_loads_verifiers_without_runtime_imports(
    registry_shadow_closure, monkeypatch,
):
    import builtins

    f = registry_shadow_closure
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name.startswith(("bybit_workbench.", "operations.")):
            assert name in (
                "bybit_workbench.component_compatibility_registry",
                "bybit_workbench.p90_component_contracts",
            ), name
        assert name != "bybit_workbench"
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    catalogue = host._load_registry_shadow_verifiers(
        f.main, f.git, f.check, f.state, f.lock, f.fd,
    )
    assert catalogue is sys.modules[f.names[0]]
    assert len(f.reads) == len(f.names) == 12
    assert len(set(f.reads)) == 12
    assert f.checks == ["source"] * 3
    assert all(sys.modules[name].__file__.startswith("<reviewed:" + f.main + ":")
               for name in f.names)
    assert not list(f.closure.iterdir())
    with pytest.raises(RuntimeError, match="REGISTRY_SHADOW_PREEXISTING"):
        host._load_registry_shadow_verifiers(
            f.main, f.git, f.check, f.state, f.lock, f.fd,
        )


def test_registry_shadow_closure_rejects_unverified_preloaded_writer_module(
    registry_shadow_closure, monkeypatch,
):
    import component_registry_backfill as backfill

    f = registry_shadow_closure
    module = sys.modules["component_registry_writer"]
    monkeypatch.setattr(module, "__file__", str(f.closure / "component_registry_writer.py"),
                        raising=False)
    monkeypatch.setattr(module, "__cripta_reviewed_main__", f.main, raising=False)
    monkeypatch.setattr(module, "__cripta_source_sha256__", "0" * 64, raising=False)
    token = backfill._PREINITIAL_INVENTORY_READ.set(True)
    try:
        with pytest.raises(RuntimeError, match="REGISTRY_SHADOW_PREEXISTING"):
            host._load_registry_shadow_verifiers(
                f.main, f.git, f.check, f.state, f.lock, f.fd,
            )
    finally:
        backfill._PREINITIAL_INVENTORY_READ.reset(token)
    assert not any(name in sys.modules for name in f.names)


@pytest.mark.parametrize("fault", ["missing", "compile", "execution", "source-drift"])
def test_registry_shadow_closure_fails_before_or_rolls_back_imports(
    registry_shadow_closure, fault,
):
    f = registry_shadow_closure

    def git(action, spec):
        raw = f.git(action, spec)
        if spec.endswith("component_registry_private_proof_endpoint.py"):
            if fault == "missing":
                return b""
            if fault == "compile":
                return b"def broken("
            if fault == "execution":
                return b"raise RuntimeError('fixture execution failure')"
        return raw

    def check():
        f.check()
        if fault == "source-drift" and len(f.checks) == 3:
            raise RuntimeError("fixture source drift")

    with pytest.raises((RuntimeError, SyntaxError)):
        host._load_registry_shadow_verifiers(
            f.main, git, check, f.state, f.lock, f.fd,
        )
    assert not any(name in sys.modules for name in f.names)
    assert not list(f.closure.iterdir())


def test_registry_shadow_closure_rejects_foreign_lock(
    registry_shadow_closure, tmp_path,
):
    import os

    f = registry_shadow_closure
    other = tmp_path / "foreign.lock"
    other.touch()
    fd = os.open(other, os.O_RDWR)
    try:
        with pytest.raises(RuntimeError, match="REGISTRY_LOCK_IDENTITY"):
            host._load_registry_shadow_verifiers(
                f.main, f.git, f.check, f.state, f.lock, fd,
            )
        assert not f.reads
    finally:
        os.close(fd)


@pytest.mark.parametrize("fault", ["none", "foreign_origin", "changed_bytes", "partial_pair"])
def test_registry_inventory_reuses_verified_dependency_pair(tmp_path, monkeypatch, fault):
    import os
    from types import ModuleType

    state = tmp_path / "state"
    closure = state / "component-verified-test"
    closure.mkdir(parents=True)
    lock = tmp_path / "lock"
    lock.touch()
    main = "a"*40
    names = ("component_dependency_prepare", "component_dependency_closure",
             "component_registry_backfill")
    sources = {
        names[0]: b"# verified stage\n",
        names[1]: b"# verified dependency\n",
        names[2]: b"def collect_inventory(**kw):\n    return kw['stage']\n",
    }
    modules = {}
    for name in names[:2]:
        module = ModuleType(name)
        path = closure / (name + ".py")
        path.write_bytes(sources[name])
        module.__file__ = str(path)
        modules[name] = module
        monkeypatch.setitem(sys.modules, name, module)
    stage = modules[names[0]]
    stage.dep = modules[names[1]]
    monkeypatch.delitem(sys.modules, names[2], raising=False)
    monkeypatch.setattr(host, "__file__", str(closure / "component_release_host.py"))
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    monkeypatch.setattr(host, "_write", lambda path, data, *_a: path.write_bytes(data))
    monkeypatch.setattr(host, "_load_dependency_prepare", lambda *_a: pytest.fail("duplicate load"))
    monkeypatch.syspath_prepend(str(closure))
    if fault == "foreign_origin":
        stage.__file__ = str(tmp_path / "foreign.py")
    elif fault == "changed_bytes":
        (closure / (names[1] + ".py")).write_bytes(b"changed")
    elif fault == "partial_pair":
        monkeypatch.delitem(sys.modules, names[1])

    def git(action, spec):
        assert action == "show" and spec.startswith(main + ":")
        return sources[Path(spec).stem]

    fd = os.open(lock, os.O_RDWR)
    try:
        def collect():
            return host._collect_registry_inventory(
                main, git, lambda: None, state, tmp_path, lock, fd,
            )

        if fault != "none":
            with pytest.raises(RuntimeError, match="REGISTRY_MODULE_IDENTITY"):
                collect()
            assert not (closure / (names[2] + ".py")).exists()
        else:
            assert collect() is stage
            module = sys.modules[names[2]]
            assert collect() is stage and sys.modules[names[2]] is module
    finally:
        os.close(fd)
        sys.modules.pop(names[2], None)


def test_registry_transition_required_only_after_actual_state(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    raw = b"reviewed request"
    root = tmp_path / "component-registry"
    assert not host._registry_transition_required(tmp_path, raw)
    root.mkdir()
    assert not host._registry_transition_required(tmp_path, raw)
    for name in ("active.json", "pending.json",
                 "transition-" + host._hash(raw) + "-intent.json"):
        path = root / name
        path.touch()
        assert host._registry_transition_required(tmp_path, raw)
        path.unlink()
    (root / ("transition-" + "0"*64 + "-intent.json")).touch()
    assert not host._registry_transition_required(tmp_path, raw)


@pytest.mark.parametrize(("operation", "function"), [
    ("OBSERVE_COMPONENT_REGISTRY_INVENTORY", "_observe_registry_inventory"),
    ("OBSERVE_COMPONENT_REGISTRY_SHADOW", "_observe_registry_shadow"),
])
def test_registry_observation_selector_is_fixed_and_has_no_actuator(
    tmp_path, monkeypatch, operation, function,
):
    from unittest.mock import Mock

    raw = json.dumps({"schema_version": 6, "operation": operation}).encode()
    execute = Mock(return_value="COMPONENT_STATUS_OBSERVED")
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, function, execute)
    actuator = Mock(side_effect=AssertionError("must not load actuator"))
    monkeypatch.setattr(host, "_load_dependency_prepare", actuator)
    args = dict(reviewed_main="a"*40, git_bytes=Mock(), source_check=Mock(),
                state_root=tmp_path, backup_root=tmp_path, lock_path=tmp_path/"lock")
    assert host.run_component_release(raw, **args) == "COMPONENT_STATUS_OBSERVED"
    execute.assert_called_once_with(raw, **args)
    for name in ("registry_evidence", "observer_admission", "compatibility_check"):
        with pytest.raises(RuntimeError, match="REGISTRY_OBSERVATION_CALLBACK_SCOPE"):
            host.run_component_release(raw, **args, **{name: Mock()})
    actuator.assert_not_called()


def test_registry_observation_receipt_is_not_activation(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_registry_backfill as module

    raw = b'{"schema_version":6,"operation":"OBSERVE_COMPONENT_REGISTRY_INVENTORY"}'
    names = tuple("C"+str(i) for i in range(23))
    result = tuple(SimpleNamespace(component=name, processes=(1, 2) if i == 0 else (1,))
                   for i, name in enumerate(names))
    snapshot = [{"component": name} for name in names]
    stage = SimpleNamespace(registered_component_scope=lambda: dict.fromkeys(names))
    monkeypatch.setattr(module, "inventory_digest", lambda _: "b"*64)
    monkeypatch.setattr(module, "inventory_snapshot", lambda _: snapshot)
    real = module._PinnedEvidenceRoot
    monkeypatch.setattr(module, "_PinnedEvidenceRoot",
                        lambda path: real(path, owner_uid=os.geteuid()))
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    collect = Mock(return_value=result)
    monkeypatch.setattr(module, "collect_inventory", collect)
    monkeypatch.setattr(host, "_load_registry_inventory", lambda *_: (module, stage))
    monkeypatch.setattr(host, "_observation_layout", lambda *_: (tmp_path, None))
    lock = tmp_path / "lock"
    lock.touch()
    args = dict(reviewed_main="a"*40, git_bytes=lambda *_: raw, source_check=Mock(),
                state_root=tmp_path, backup_root=tmp_path, lock_path=lock)
    with pytest.raises(RuntimeError, match="REGISTRY_OBSERVATION_REQUEST"):
        host._observe_registry_inventory(raw[:-1]+b',"path":"/tmp"}', **args)
    collect.assert_not_called()
    assert host._observe_registry_inventory(raw, **args) == "COMPONENT_STATUS_OBSERVED"
    assert collect.call_args.kwargs["observation_only"] is True
    assert collect.call_args.kwargs["state_root"] == tmp_path
    assert module._INVENTORY_ROOTS.get() == ()
    assert not host._OBSERVATION_CLOSURE.get()
    path, = tmp_path.glob("registry-inventory-*.json")
    data = path.read_bytes()
    receipt = json.loads(data)
    assert path.stem == "registry-inventory-"+host._hash(data)
    assert receipt["activation_authority"] is receipt["registry_written"] is False
    assert receipt["physical_inventory"] == snapshot
    collect.return_value = result[:-1]
    with pytest.raises(RuntimeError, match="REGISTRY_OBSERVATION_SCOPE"):
        host._observe_registry_inventory(raw, **args)
    assert list(tmp_path.glob("registry-inventory-*.json")) == [path]



def test_observation_closure_requires_private_root_owned_tmp(monkeypatch):
    import stat
    from types import SimpleNamespace

    legacy = Path("/legacy/component-verified-fixture")
    closure = Path("/tmp/component-verified-fixture")
    root = Path("/legacy")
    assert host._component_closure_matches(legacy, root)
    assert not host._component_closure_matches(closure, root)
    actual_lstat = Path.lstat
    metadata = {
        Path("/tmp"): SimpleNamespace(st_mode=stat.S_IFDIR | 0o1777, st_uid=0, st_gid=0),
        closure: SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0, st_gid=0),
    }

    def lstat(path):
        return metadata[path] if path in metadata else actual_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    token = host._OBSERVATION_CLOSURE.set(True)
    try:
        assert host._component_closure_matches(closure, root)
        assert not host._component_closure_matches(legacy, root)
        metadata[closure].st_uid = 107
        assert not host._component_closure_matches(closure, root)
        metadata[closure].st_uid = 0
        metadata[Path("/tmp")].st_mode = stat.S_IFDIR | 0o777
        assert not host._component_closure_matches(closure, root)
    finally:
        host._OBSERVATION_CLOSURE.reset(token)
    assert host._component_closure_matches(legacy, root)


def test_observation_anchors_do_not_relax_strict_chain(tmp_path, monkeypatch):
    import os

    import component_registry_backfill as module

    state, backup, release = (tmp_path / name for name in ("state", "backup", "release"))
    for root in (state, backup, release):
        root.mkdir(mode=0o700)
    marker = release / "GATEWAY_COMPONENT_DEPLOY.json"
    marker.write_bytes(b"verified")
    marker.chmod(0o600)
    real = module._PinnedEvidenceRoot
    monkeypatch.setattr(module, "_PinnedEvidenceRoot",
                        lambda path: real(path, owner_uid=os.geteuid()))
    with pytest.raises(RuntimeError, match="PROTECTED_PATH"):
        module._protected_chain(state)
    token = host._OBSERVATION_CLOSURE.set(True)
    try:
        with module._pinned_inventory_roots(state, backup, release_root=release):
            for root in (state, backup, release):
                module._protected_chain(root)
            assert host._read_evidence(marker) == b"verified"
            with pytest.raises(RuntimeError, match="PROTECTED_PATH"):
                module._protected_chain(tmp_path)
    finally:
        host._OBSERVATION_CLOSURE.reset(token)
    with pytest.raises(RuntimeError, match="PROTECTED_PATH"):
        module._protected_chain(state)


def test_observation_layout_rejects_foreign_roots_and_actor(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host.os, "getegid", lambda: 0)
    monkeypatch.setattr(host.pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=107, pw_gid=109))
    monkeypatch.setattr(host.grp, "getgrnam", lambda _: SimpleNamespace(gr_gid=109))
    state = Path("/var/lib/cripta/release-controller")
    backup = Path("/data/cripta/script_archive/release_backups")
    release, layout = host._observation_layout(state, backup)
    assert release == Path("/var/lib/cripta/release")
    assert layout[state] == layout[backup] == (0, 0, 0o700)
    assert layout[release] == (0, 109, 0o750)
    assert layout[state.parent] == layout[Path("/data/cripta")] == (107, 109, 0o750)
    for args in ((state.parent, backup), (state, backup.parent)):
        with pytest.raises(RuntimeError, match="REGISTRY_OBSERVATION_ROOT_SCOPE"):
            host._observation_layout(*args)
    monkeypatch.setattr(host.os, "getegid", lambda: 109)
    with pytest.raises(RuntimeError, match="REGISTRY_OBSERVATION_ROOT_SCOPE"):
        host._observation_layout(state, backup)


def test_shadow_observation_receipt_rechecks_inventory_and_never_activates(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_registry_backfill as module

    raw = b'{"schema_version":6,"operation":"OBSERVE_COMPONENT_REGISTRY_SHADOW"}'
    names = tuple("C"+str(i) for i in range(23))
    inventory = tuple(SimpleNamespace(component=name, processes=(1, 2) if i == 0 else (1,))
                      for i, name in enumerate(names))
    snapshot = [{"component": name} for name in names]
    stage = SimpleNamespace(registered_component_scope=lambda: dict.fromkeys(names))
    catalogue = object()
    scope = frozenset(("C", "lane-" + str(i)) for i in range(28))
    evidence = module.InitialContractEvidence(
        inventory_sha256="b"*64, provided=(), required=(), reviewed_lanes=scope,
        legacy=dict.fromkeys(scope, "COMPATIBLE"),
    )
    result = {"state": "SHADOW_PARITY_VERIFIED", "inventory_sha256": "b"*64,
              "activation_authority": False, "registry_written": False,
              "lanes": [{"consumer": c, "lane": lane} for c, lane in sorted(scope)]}
    monkeypatch.setattr(module, "inventory_digest",
                        lambda rows: "b"*64 if rows == inventory else "c"*64)
    monkeypatch.setattr(module, "inventory_snapshot", lambda _: snapshot)
    real = module._PinnedEvidenceRoot
    monkeypatch.setattr(module, "_PinnedEvidenceRoot",
                        lambda path: real(path, owner_uid=os.geteuid()))
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    collect = Mock(return_value=inventory)
    monkeypatch.setattr(module, "collect_inventory", collect)
    monkeypatch.setattr(host, "_load_registry_inventory", lambda *_: (module, stage))
    monkeypatch.setattr(host, "_load_registry_shadow_verifiers", lambda *_: catalogue)
    compare = Mock(return_value=(evidence, result, "shadow-fixture"))
    monkeypatch.setattr(host, "_collect_registry_shadow_evidence", compare)
    monkeypatch.setattr(host, "_observation_layout", lambda *_: (tmp_path, None))
    forbidden = Mock(side_effect=AssertionError("registry writer/activation forbidden"))
    monkeypatch.setattr(host, "_load_registry_writer", forbidden)
    monkeypatch.setattr(host, "_activate_initial_registry", forbidden)
    lock = tmp_path / "lock"
    lock.touch()
    args = dict(reviewed_main="a"*40, git_bytes=lambda *_: raw, source_check=Mock(),
                state_root=tmp_path, backup_root=tmp_path, lock_path=lock)

    with pytest.raises(RuntimeError, match="REGISTRY_SHADOW_REQUEST"):
        host._observe_registry_shadow(raw[:-1]+b',"generation_id":"external"}', **args)
    collect.assert_not_called()
    assert host._observe_registry_shadow(raw, **args) == "COMPONENT_STATUS_OBSERVED"
    assert collect.call_count == 2
    assert all(call.kwargs["observation_only"] is True for call in collect.call_args_list)
    assert compare.call_args.kwargs["inventory"] == inventory
    assert compare.call_args.kwargs["catalogue"] is catalogue
    assert not host._OBSERVATION_CLOSURE.get() and module._INVENTORY_ROOTS.get() == ()
    path, = tmp_path.glob("registry-shadow-*.json")
    receipt = json.loads(path.read_bytes())
    assert path.stem == "registry-shadow-"+host._hash(path.read_bytes())
    assert receipt["activation_authority"] is receipt["registry_written"] is False
    assert receipt["physical_inventory"] == snapshot
    assert receipt["comparison"] == result and len(receipt["legacy"]) == 28
    assert not list(tmp_path.glob("registry-inventory-*.json"))
    changed = (*inventory[:-1], SimpleNamespace(component=names[-1], processes=(9,)))
    collect.side_effect = [inventory, changed]
    with pytest.raises(RuntimeError, match="REGISTRY_SHADOW_COHORT_DRIFT"):
        host._observe_registry_shadow(raw, **args)
    assert list(tmp_path.glob("registry-shadow-*.json")) == [path]
    assert not host._OBSERVATION_CLOSURE.get() and module._INVENTORY_ROOTS.get() == ()
    forbidden.assert_not_called()


def test_shadow_collector_combines_all_fixed_groups_without_writer(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_registry_account_health_collector as db
    import component_registry_backfill as backfill
    import component_registry_health_shadow as health
    import component_registry_market_collector as market
    import component_registry_private_proof_collector as private
    import component_registry_private_proof_shadow as private_scope
    import component_registry_remaining_live as live
    import component_registry_remaining_sources as remaining
    from component_dependency_prepare import registered_component_scope

    from bybit_workbench import p90_component_contracts as catalogue

    now = datetime(2026, 12, 12, tzinfo=UTC)
    inventory = []
    pid = 100
    for name, (_, units) in registered_component_scope().items():
        processes = tuple(backfill.ProcessIdentity(unit, pid+i, "1000")
                          for i, unit in enumerate(units))
        pid += len(units)
        inventory.append(backfill.PhysicalMember(
            name, "a"*40, "b"*64, "c"*64, now, "d"*64, processes,
        ))
    inventory = tuple(inventory)
    account = tuple({"consumer": c, "lane": lane, "legacy_state": "COMPATIBLE"}
                    for c, lane in sorted(db.account.account_lanes()))
    entry_health = tuple({"consumer": c, "lane": lane,
                          "legacy_ready": True, "directed_ready": True}
                         for c, lane in sorted(health.entry_health_lanes()))
    equality = tuple({"consumer": c, "strategy_id": strategy,
                      "legacy_state": "BLOCKED_INPUT_CONTRACT",
                      "directed_state": "COMPATIBLE", "directed_reason": None,
                      "legacy_reason": "R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT"}
                     for c, strategy in (("ENTRY_MAIN", db.r06.MAIN_ID),
                                         ("ENTRY_SUB", db.r06.SUB_ID),
                                         ("GATEWAY", db.r06.MAIN_ID),
                                         ("GATEWAY", db.r06.SUB_ID)))
    baseline = tuple({"consumer": c, "lane": lane,
                      "legacy_baseline_result": "NOT_CURRENT",
                      "directed_baseline_result": "NOT_CURRENT"}
                     for c, lane in sorted(db.r06.baseline_lanes()))
    market_rows = tuple({"consumer": c, "lane": lane} for c, lane in sorted(market._LANES))
    def good(scope):
        return tuple({"consumer": c, "lane": lane, "legacy_state": "COMPATIBLE",
                      "directed_state": "COMPATIBLE"} for c, lane in sorted(scope))

    owner_scope = (("LIFECYCLE_SUPERVISOR", "observer-status"),
                   ("LIFECYCLE_SUPERVISOR", "exit-status"), ("GATEWAY", "exit-status"))
    owner_rows = tuple({"consumer": c, "lane": lane, "legacy_ready": True,
                        "directed_ready": True} for c, lane in owner_scope)
    replay = object()
    monkeypatch.setattr(db, "collect_account_health", Mock(return_value=(
        account, entry_health, equality, baseline,
    )))
    monkeypatch.setattr(market, "collect_market_shadow", Mock(return_value=market_rows))
    monkeypatch.setattr(remaining, "collect_remaining_replay", Mock(return_value=replay))
    monkeypatch.setattr(live, "collect_remaining_live",
                        Mock(return_value=good(remaining.remaining_lanes())))
    private_rows = tuple({
        "evidence_kind": "PRIVATE_PROOF_ENDPOINT_CONTRACT_SHADOW",
        "source": {"evidence_kind": "PRIVATE_PROOF_SOURCE_DIAGNOSTIC",
                   "consumer": c, "lane": lane},
        "legacy_state": "COMPATIBLE", "directed_state": "COMPATIBLE",
    } for c, lane in sorted(private_scope.private_proof_lanes()))
    monkeypatch.setattr(private, "collect_private_proof", Mock(return_value=private_rows))
    monkeypatch.setattr(health, "collect_owner_health", Mock(return_value=owner_rows))
    scope = catalogue.declared_lane_scope()
    calls = []

    def verify(*, generation_id, inventory, evidence):
        assert set(evidence.legacy) == scope
        assert evidence.legacy["GATEWAY", "r06-checkpoint"] == "BLOCKED_INPUT_CONTRACT"
        assert len(evidence.health_shadow) == 7 and len(evidence.remaining_endpoint_shadow) == 6
        assert evidence.private_proof_shadow == private_rows and len(evidence.market_shadow) == 4
        calls.append(evidence)
        return {"state": "SHADOW_PARITY_VERIFIED", "inventory_sha256": evidence.inventory_sha256,
                "activation_authority": False, "registry_written": False, "lanes": tuple(scope)}

    monkeypatch.setattr(backfill, "verify_initial_shadow", verify)
    forbidden = Mock(side_effect=AssertionError("writer forbidden"))
    monkeypatch.setattr(host, "_load_registry_writer", forbidden)
    stage = SimpleNamespace(_COMPONENTS=Path("/srv/cripta/components"))
    evidence, result, generation = host._collect_registry_shadow_evidence(
        reviewed_main="a"*40, git_bytes=Mock(), source_check=Mock(), inventory=inventory,
        stage=stage, backfill=backfill, catalogue=catalogue,
    )
    assert calls == [evidence] and len(result["lanes"]) == 28
    assert generation == "shadow-" + backfill.inventory_digest(inventory)
    assert live.collect_remaining_live.call_args.kwargs["replay"] is replay
    assert all(fn.call_count == 1 for fn in (
        db.collect_account_health, market.collect_market_shadow, remaining.collect_remaining_replay,
        live.collect_remaining_live, private.collect_private_proof, health.collect_owner_health,
    ))
    forbidden.assert_not_called()


def test_observation_shadow_loads_pure_plan_modules_without_backend(
    registry_shadow_closure, monkeypatch,
):
    from unittest.mock import Mock

    f = registry_shadow_closure
    base = ("bybit_workbench.component_compatibility_registry",
            "component_registry_receipts", "component_registry_writer")
    previous = {name: sys.modules.pop(name, None) for name in base}
    forbidden = Mock(side_effect=AssertionError("registry backend forbidden"))
    monkeypatch.setattr(host, "_load_registry_writer", forbidden)
    monkeypatch.setattr(host, "_component_closure_matches",
                        lambda closure, state: closure == f.closure and state == f.state)
    token = host._OBSERVATION_CLOSURE.set(True)
    try:
        catalogue = host._load_registry_shadow_verifiers(
            f.main, f.git, f.check, f.state, f.lock, f.fd,
        )
        assert catalogue is sys.modules[f.names[0]]
        assert len(f.reads) == len(f.names) + len(base)
        assert all(sys.modules[name].__file__.startswith("<reviewed:" + f.main + ":")
                   for name in (*base, *f.names))
        assert len(catalogue.declared_lane_scope()) == 28
        assert not list(f.closure.iterdir())
        forbidden.assert_not_called()
    finally:
        host._OBSERVATION_CLOSURE.reset(token)
        for name, module in previous.items():
            sys.modules.pop(name, None)
            if module is not None:
                sys.modules[name] = module


def _preinitial_request_fixture():
    prepared = [
        {"component": component, "prepare_commit": commit,
         "prepare_request_sha256": host._hash(component.encode()),
         "prepare_receipt_sha256": "b" * 64}
        for component, commit in (("ENTRY_OBSERVER", "c" * 40), ("GATEWAY", "d" * 40))
    ]
    return {"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW",
            "mode": "PREINITIAL_PREREQUISITE", "prepared": prepared}


def test_preinitial_exit_request_is_exact_and_does_not_admit_prepared_refs():
    request = {"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW",
               "mode": "PREINITIAL_EXIT", "component": "EXIT"}
    assert host._preinitial_request_scope(request) == ((), frozenset({"EXIT"}))
    request["component"] = "GATEWAY"
    with pytest.raises(RuntimeError, match="REGISTRY_PREINITIAL_EXIT_REQUEST"):
        host._preinitial_request_scope(request)


@pytest.mark.parametrize("fault", [
    "extra", "wrong-owner", "duplicate", "digest", "generation", "empty", "reverse",
])
def test_preinitial_reference_scope_rejects_activation_inputs(fault):
    request = _preinitial_request_fixture()
    assert host._preinitial_references(request) == tuple(request["prepared"])
    if fault == "extra":
        request["activation_authority"] = True
    elif fault == "wrong-owner":
        request["prepared"][1]["component"] = "EXIT"
    elif fault == "duplicate":
        request["prepared"][1] = request["prepared"][0]
    elif fault == "digest":
        request["prepared"][0]["prepare_receipt_sha256"] = "wrong"
    elif fault == "empty":
        request["prepared"] = []
    elif fault == "reverse":
        request["prepared"].reverse()
    else:
        request["prepared"][0]["generation_id"] = "fake-active"
    with pytest.raises(RuntimeError, match="REGISTRY_PREINITIAL_"):
        host._preinitial_references(request)


@pytest.mark.parametrize("fault", [
    "none", "replay-refused", "candidate-refused", "wrong-scope", "observer-only", "gateway-only",
])
def test_preinitial_collector_preserves_current_and_candidate_evidence(
    monkeypatch, tmp_path, fault,
):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_registry_account_health_collector as db
    import component_registry_backfill as backfill
    import component_registry_health_shadow as health
    import component_registry_market_collector as market
    import component_registry_private_proof_collector as private
    import component_registry_private_proof_shadow as private_scope
    import component_registry_remaining_live as live
    import component_registry_remaining_sources as remaining
    from component_dependency_prepare import registered_component_scope

    from bybit_workbench import p90_component_contracts as catalogue

    now = datetime(2026, 12, 12, tzinfo=UTC)
    inventory = []
    pid = 100
    for name, (_, units) in registered_component_scope().items():
        processes = tuple(backfill.ProcessIdentity(unit, pid+i, "1000")
                          for i, unit in enumerate(units))
        pid += len(units)
        inventory.append(backfill.PhysicalMember(
            name, "a"*40, "b"*64, "c"*64, now, "d"*64, processes,
        ))
    inventory = tuple(inventory)
    before = backfill.inventory_digest(inventory)
    request = _preinitial_request_fixture()
    if fault == "observer-only":
        request["prepared"] = request["prepared"][:1]
    elif fault == "gateway-only":
        request["prepared"] = request["prepared"][1:]
    refs = host._preinitial_references(request)
    blobs = {ref["prepare_commit"]: ref["component"].encode() for ref in refs}

    def git(*args):
        if args[0] == "merge-base":
            assert args[2] in blobs and args[3] == "a"*40
            return b""
        assert args[0] == "show" and args[1].endswith(":" + host._SELECTOR_PATH)
        return blobs[args[1].split(":")[0]]

    def prepared(**kwargs):
        ref = kwargs["selection"]
        assert kwargs["inventory"] == inventory
        if fault == "candidate-refused" and ref["component"] == "ENTRY_OBSERVER":
            raise private_scope.PrivateProofShadowBlocked("PRIVATE_PROOF_SHADOW_PROBE_REFUSED")
        return {
            "evidence_kind": "PREPARED_PRIVATE_PROOF_ENDPOINT",
            "consumer": ref["component"], "prepare_receipt_sha256": ref["prepare_receipt_sha256"],
            "inventory_sha256": before, "candidate_loaded": False,
            "activation_authority": False, "registry_written": False,
        }

    def rows(scope):
        return tuple({"consumer": c, "lane": lane} for c, lane in sorted(scope))

    account = rows(db.account.account_lanes())
    entry_health = rows(health.entry_health_lanes())
    equality = tuple({"consumer": c, "strategy_id": i} for c, i in (
        ("ENTRY_MAIN", "MAIN"), ("ENTRY_SUB", "SUB"),
        ("GATEWAY", "MAIN"), ("GATEWAY", "SUB"),
    ))
    baseline = rows(db.r06.baseline_lanes())
    market_rows = rows(market._LANES)
    owner_rows = rows({
        ("LIFECYCLE_SUPERVISOR", "observer-status"),
        ("LIFECYCLE_SUPERVISOR", "exit-status"), ("GATEWAY", "exit-status"),
    })
    replay = Mock(return_value=rows(remaining.remaining_lanes()))
    if fault == "replay-refused":
        replay.side_effect = remaining.RemainingSourceBlocked("REMAINING_REPLAY_CHILD_REFUSED")
    monkeypatch.setattr(remaining, "collect_remaining_replay", replay)
    monkeypatch.setattr(live, "collect_remaining_live",
                        Mock(return_value=rows(remaining.remaining_lanes())))
    monkeypatch.setattr(private, "collect_prepared_private_proof", Mock(side_effect=prepared))
    monkeypatch.setattr(private, "collect_preinitial_exit_private_proof", Mock(return_value=(
        {"source": {"consumer": "EXIT", "lane": "private-proof"}},
    )))
    monkeypatch.setattr(db, "collect_account_health", Mock(return_value=(
        account, entry_health, equality, baseline,
    )))
    monkeypatch.setattr(market, "collect_market_shadow", Mock(
        return_value=market_rows[:-1] if fault == "wrong-scope" else market_rows,
    ))
    monkeypatch.setattr(health, "collect_owner_health", Mock(return_value=owner_rows))
    forbidden = Mock(side_effect=AssertionError("full shadow or writer forbidden"))
    monkeypatch.setattr(backfill, "verify_initial_shadow", forbidden)
    monkeypatch.setattr(host, "_load_registry_writer", forbidden)
    stage = SimpleNamespace(_COMPONENTS=Path("/srv/cripta/components"),
                            _successor_request=lambda raw: {"component": raw.decode()})
    args = dict(refs=refs, reviewed_main="a"*40, git_bytes=git, source_check=Mock(),
                inventory=inventory, stage=stage, backfill=backfill, catalogue=catalogue,
                state_root=tmp_path, backup_root=tmp_path)
    if fault == "wrong-scope":
        with pytest.raises(RuntimeError, match="REGISTRY_PREINITIAL_GROUP_COVERAGE"):
            host._collect_preinitial_evidence(**args)
        return
    result = host._collect_preinitial_evidence(**args)
    assert result["state"] == "PREINITIAL_EVIDENCE_OBSERVED"
    expected = {"observer-only": 6, "gateway-only": 8}.get(fault, 13)
    assert result["declared_lane_count"] == 28 and len(result["affected_lanes"]) == expected
    assert result["inventory_sha256"] == before
    assert all(result[key] is False for key in (
        "activation_authority", "registry_written", "full_shadow_verified",
        "runtime_behavior_verified",
    ))
    groups = result["groups"]
    assert groups["GATEWAY_prepared_private_proof"]["evidence_scope"] == "PREPARED_ISOLATED"
    assert groups["exit_private_proof"]["evidence_scope"] == "CURRENT_INSTALLED"
    for component in ("ENTRY_OBSERVER", "GATEWAY"):
        if component not in {ref["component"] for ref in refs}:
            assert groups[component + "_prepared_private_proof"] == {
                "state": "NOT_CHECKED", "reason": "NO_PREPARED_REFERENCE",
                "lanes": [(component, "private-proof")], "evidence_scope": "PREPARED_ISOLATED",
            }
    assert private.collect_prepared_private_proof.call_count == len(refs)
    if fault == "candidate-refused":
        assert groups["ENTRY_OBSERVER_prepared_private_proof"]["state"] == "BLOCKED"
        assert "evidence" not in groups["ENTRY_OBSERVER_prepared_private_proof"]
    if fault == "replay-refused":
        assert groups["remaining_live"]["state"] == "NOT_CHECKED"
        live.collect_remaining_live.assert_not_called()
    else:
        live.collect_remaining_live.assert_called_once()
    for key in ("exit_private_proof", "account_health", "market", "owner_health"):
        assert groups[key]["state"] == "OBSERVED"
    assert sum(len(g["lanes"]) for g in groups.values() if "lanes" in g) == 28
    forbidden.assert_not_called()


def test_preinitial_exit_collector_marks_exact_affected_scope(monkeypatch, tmp_path):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_registry_account_health_collector as db
    import component_registry_backfill as backfill
    import component_registry_health_shadow as health
    import component_registry_market_collector as market
    import component_registry_private_proof_collector as private
    import component_registry_remaining_live as live
    import component_registry_remaining_sources as remaining
    from component_dependency_prepare import registered_component_scope

    from bybit_workbench import p90_component_contracts as catalogue

    now = datetime(2026, 12, 15, tzinfo=UTC)
    inventory = []
    pid = 100
    for name, (_, units) in registered_component_scope().items():
        processes = tuple(backfill.ProcessIdentity(unit, pid + i, "1000")
                          for i, unit in enumerate(units))
        pid += len(units)
        inventory.append(backfill.PhysicalMember(
            name, "a" * 40, "b" * 64, "c" * 64, now, "d" * 64, processes,
        ))
    inventory = tuple(inventory)
    before = backfill.inventory_digest(inventory)

    def rows(scope):
        return tuple({"consumer": c, "lane": lane} for c, lane in sorted(scope))

    account = rows(db.account.account_lanes())
    entry_health = rows(health.entry_health_lanes())
    equality = tuple({"consumer": c, "strategy_id": i} for c, i in (
        ("ENTRY_MAIN", "MAIN"), ("ENTRY_SUB", "SUB"),
        ("GATEWAY", "MAIN"), ("GATEWAY", "SUB"),
    ))
    baseline = rows(db.r06.baseline_lanes())
    monkeypatch.setattr(remaining, "collect_remaining_replay", Mock(
        return_value=rows(remaining.remaining_lanes())))
    monkeypatch.setattr(live, "collect_remaining_live", Mock(
        return_value=rows(remaining.remaining_lanes())))
    monkeypatch.setattr(private, "collect_preinitial_exit_private_proof", Mock(return_value=(
        {"source": {"consumer": "EXIT", "lane": "private-proof"}},
    )))
    monkeypatch.setattr(db, "collect_account_health", Mock(return_value=(
        account, entry_health, equality, baseline,
    )))
    monkeypatch.setattr(market, "collect_market_shadow", Mock(return_value=rows(market._LANES)))
    monkeypatch.setattr(health, "collect_owner_health", Mock(return_value=rows({
        ("LIFECYCLE_SUPERVISOR", "observer-status"),
        ("LIFECYCLE_SUPERVISOR", "exit-status"), ("GATEWAY", "exit-status"),
    })))
    stage = SimpleNamespace(_COMPONENTS=Path("/srv/cripta/components"))
    result = host._collect_preinitial_evidence(
        refs=(), reviewed_main="a" * 40, git_bytes=Mock(), source_check=Mock(),
        inventory=inventory, stage=stage, backfill=backfill, catalogue=catalogue,
        state_root=tmp_path, backup_root=tmp_path, changed_components=frozenset({"EXIT"}),
    )
    assert result["affected_lanes"] and len(result["affected_lanes"]) == 9
    assert result["inventory_sha256"] == before
    assert result["groups"]["ENTRY_OBSERVER_prepared_private_proof"]["state"] == "NOT_CHECKED"
    assert result["groups"]["GATEWAY_prepared_private_proof"]["state"] == "NOT_CHECKED"


@pytest.mark.parametrize("drift", [False, True])
def test_preinitial_observation_publishes_only_separate_receipt(tmp_path, monkeypatch, drift):
    import os
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_registry_backfill as module

    raw = host._json(_preinitial_request_fixture())
    names = tuple("C"+str(i) for i in range(23))
    inventory = tuple(SimpleNamespace(component=name, processes=(1, 2) if i == 0 else (1,))
                      for i, name in enumerate(names))
    changed = (*inventory[:-1], SimpleNamespace(component=names[-1], processes=(9,)))
    stage = SimpleNamespace(registered_component_scope=lambda: dict.fromkeys(names))
    result = {
        "state": "PREINITIAL_EVIDENCE_OBSERVED", "inventory_sha256": "b"*64,
        "activation_authority": False, "registry_written": False,
        "runtime_behavior_verified": False, "full_shadow_verified": False,
        "groups": {"market": {"state": "BLOCKED", "reason": "MARKET_REFUSED"}},
    }
    monkeypatch.setattr(module, "inventory_digest",
                        lambda rows: "b"*64 if rows == inventory else "c"*64)
    monkeypatch.setattr(module, "inventory_snapshot", lambda _: [])
    real = module._PinnedEvidenceRoot
    monkeypatch.setattr(module, "_PinnedEvidenceRoot",
                        lambda path: real(path, owner_uid=os.geteuid()))
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    collect = Mock(side_effect=[inventory, changed if drift else inventory])
    monkeypatch.setattr(module, "collect_inventory", collect)
    monkeypatch.setattr(host, "_load_registry_inventory", lambda *_: (module, stage))
    monkeypatch.setattr(host, "_load_registry_shadow_verifiers", lambda *_: object())
    monkeypatch.setattr(host, "_collect_preinitial_evidence", Mock(return_value=result))
    monkeypatch.setattr(host, "_observation_layout", lambda *_: (tmp_path, None))
    forbidden = Mock(side_effect=AssertionError("full shadow or writer forbidden"))
    monkeypatch.setattr(host, "_collect_registry_shadow_evidence", forbidden)
    monkeypatch.setattr(host, "_load_registry_writer", forbidden)
    monkeypatch.setattr(host, "_activate_initial_registry", forbidden)
    lock = tmp_path / "lock"
    lock.touch()
    args = dict(reviewed_main="a"*40, git_bytes=lambda *_: raw, source_check=Mock(),
                state_root=tmp_path, backup_root=tmp_path, lock_path=lock)
    if drift:
        with pytest.raises(RuntimeError, match="REGISTRY_PREINITIAL_COHORT_DRIFT"):
            host._observe_registry_shadow(raw, **args)
        assert not list(tmp_path.glob("registry-preinitial-*.json"))
    else:
        assert host._observe_registry_shadow(raw, **args) == "COMPONENT_STATUS_OBSERVED"
        path, = tmp_path.glob("registry-preinitial-*.json")
        assert path.stem == "registry-preinitial-"+host._hash(path.read_bytes())
        receipt = json.loads(path.read_bytes())
        assert receipt["groups"] == result["groups"]
        assert not receipt["activation_authority"] and not receipt["full_shadow_verified"]
    assert not list(tmp_path.glob("registry-shadow-*.json"))
    assert not host._OBSERVATION_CLOSURE.get() and module._INVENTORY_ROOTS.get() == ()
    assert collect.call_count == 2
    forbidden.assert_not_called()



@pytest.fixture
def exit_history_roots(tmp_path, monkeypatch):
    import os

    import component_registry_backfill as module

    state, backup = (tmp_path / name for name in ("state", "backup"))
    for root in (state, backup):
        root.mkdir(mode=0o700)
    real = module._PinnedEvidenceRoot
    # Only the fixture replaces the production layout/owner; the real fd
    # traversal, context, chain and host evidence reader remain exercised.
    monkeypatch.setattr(module, "_PinnedEvidenceRoot",
                        lambda path: real(path, owner_uid=os.geteuid()))

    def layout(actual_state, actual_backup):
        assert (actual_state, actual_backup) == (state, backup)
        return tmp_path, None

    monkeypatch.setattr(host, "_observation_layout", layout)
    return module, state, backup


def test_exit_history_scoped_reads_preserve_strict_chain(exit_history_roots):
    module, state, backup = exit_history_roots
    marker = backup / "receipt.json"
    marker.write_bytes(b"verified")
    marker.chmod(0o600)
    assert not host._OBSERVATION_CLOSURE.get()
    with pytest.raises(RuntimeError, match="PROTECTED_PATH"):
        module._protected_chain(backup)
    with module._pinned_exit_history(state, backup):
        assert not host._OBSERVATION_CLOSURE.get()
        module._protected_chain(backup)
        info = host._protected(marker)
        assert host._read_evidence(marker, 8, expected=info) == b"verified"
        with pytest.raises(RuntimeError, match="FILE_BOUNDS"):
            host._read_evidence(marker, 7)
        with pytest.raises(RuntimeError, match="PROTECTED_PATH"):
            module._protected_chain(backup.parent)
        with (pytest.raises(RuntimeError, match="ANCHOR_CONTEXT_REENTRY"),
              module._pinned_exit_history(state, backup)):
            pytest.fail("nested scope")
        link = backup / "link.json"
        link.symlink_to(marker)
        with pytest.raises((OSError, RuntimeError)):
            host._read_evidence(link)
    assert module._exit_history_anchor(marker) is None
    assert module._inventory_anchor(marker) is None
    with pytest.raises(RuntimeError, match="PROTECTED_PATH"):
        module._protected_chain(backup)


def test_repeat_exit_input_enters_history_scope(exit_history_roots, monkeypatch):
    import component_dependency_prepare as stage

    module, state, backup = exit_history_roots
    key = "a" * 64
    journal = state / ("exit-successor-" + key + ".jsonl")
    journal.write_bytes(b"history")
    journal.chmod(0o600)
    plan = {"component": "EXIT", "prior_successor_main": "b" * 40,
            "prior_successor_request_sha256": key,
            "baseline_commit": "c" * 40, "dependency_digest": "d" * 64}
    monkeypatch.setattr(stage, "_successor_request", lambda _: plan)
    monkeypatch.setattr(stage, "_load_exit_successor_history", lambda *_: module)

    def select(_stage, request_key, body, **_kwargs):
        assert request_key == key and body == b"history"
        assert not host._OBSERVATION_CLOSURE.get()
        module._protected_chain(backup)
        raise ValueError("fixture stop")

    monkeypatch.setattr(module, "exit_successor_selection", select)
    with pytest.raises(ValueError, match="fixture stop"):
        stage._exit_successor_inputs(
            b"request", reviewed_main="e" * 40, git_bytes=lambda *_: b"",
            state_root=state, backup_root=backup, dependency=state / "dependency",
        )
    assert module._inventory_anchor(journal) is None
    assert not module._EXIT_HISTORY_READ.get()


@pytest.mark.parametrize("successor", [False, True])
def test_preinitial_market_history_scope_closes_before_replay(
    exit_history_roots, monkeypatch, successor,
):
    from dataclasses import asdict
    from datetime import UTC, datetime
    from types import SimpleNamespace

    module, state, backup = exit_history_roots
    key = "a" * 64
    receipt = state / ("registry-preinitial-" + key + ".json")
    receipt.write_bytes(b"observation")
    receipt.chmod(0o600)
    # Production receipt is root:root 0600; preserve the mode test and
    # substitute the fixture GID only on the returned metadata.
    real_protected = host._protected

    def protected(path, *, directory=False):
        info = real_protected(path, directory=directory)
        if path == receipt:
            return SimpleNamespace(st_gid=0, st_mode=info.st_mode)
        return info

    monkeypatch.setattr(host, "_protected", protected)
    market, exit_commit, dep = "b" * 40, "c" * 40, "d" * 64
    unit = "fixture-market.service"
    dep_root = state / dep
    components = state / "components"
    candidate = components / "exit" / "releases" / exit_commit
    accepted = datetime(2026, 12, 8, tzinfo=UTC)
    process = module.ProcessIdentity(unit, 100, "1000")
    member = module.PhysicalMember(
        "MARKET_SOURCE", market, "e" * 64, dep, accepted, "f" * 64, (process,),
    )
    observed = {**asdict(member), "accepted_at": accepted.isoformat()}

    def check_observation(raw, *_):
        assert raw == b"observation"
        module._protected_chain(state)
        module._protected_chain(backup)
        assert not host._OBSERVATION_CLOSURE.get()
        return observed

    monkeypatch.setattr(module, "_exit_preinitial_observation", check_observation)
    monkeypatch.setattr(host, "_unit", lambda _unit: {"MainPID": "100"})
    monkeypatch.setattr(module, "_special_successor_history",
                        lambda *_: {"MARKET_SOURCE": object()} if successor else {})
    if successor:
        def special_successor(*_):
            module._protected_chain(backup)
            return member

        monkeypatch.setattr(module, "_special_successor_artifact", special_successor)
    else:
        old = backup / ("dependency-bind-" + member.request_digest)
        old.mkdir(mode=0o700)
        (old / "manifest.json").write_bytes(b"manifest")
        (old / "manifest.json").chmod(0o600)
        binding = SimpleNamespace(
            request_digest=member.request_digest,
            admission_manifest_digest=module.digest(b"manifest"),
            accepted_at=accepted,
        )
        monkeypatch.setattr(module, "_history", lambda *_: {"MARKET_SOURCE": binding})

        def special(*_):
            module._protected_chain(old)
            return member.artifact_digest, member.processes

        monkeypatch.setattr(module, "_special_artifact", special)

    def replay(**_):
        assert not module._EXIT_HISTORY_READ.get()
        assert module._inventory_anchor(receipt) is None
        assert not host._OBSERVATION_CLOSURE.get()
        return {"postfill-source": "PASS_SYNTHETIC", "native-mfe-closed5m": "PASS_SYNTHETIC"}

    stage = SimpleNamespace(
        registered_component_scope=lambda: {"MARKET_SOURCE": ("market", (unit,))},
        _COMPONENTS=components,
        _verify_binding_dependency=lambda *_: dep_root,
        _load_exit_market_replay_sources=lambda *_: SimpleNamespace(
            replay_exit_market_candidate=replay,
        ),
    )
    module.verify_exit_preinitial_market(
        stage, {"preinitial_market_observation_sha256": key, "source_commit": exit_commit,
                "dependency_digest": dep},
        reviewed_main="1" * 40, git_bytes=lambda *_: b"", state_root=state,
        backup_root=backup, source_check=lambda: None, candidate_root=candidate,
        candidate_dependency=dep_root,
    )
    assert module._inventory_anchor(receipt) is None


def test_exit_history_reuses_only_exact_observation_roots(exit_history_roots, monkeypatch):
    module, state, backup = exit_history_roots
    release = state.parent / "release"
    release.mkdir(mode=0o700)
    monkeypatch.setattr(host, "_GLOBAL", release / "DEPLOY.json")
    token = host._OBSERVATION_CLOSURE.set(True)
    try:
        with (pytest.raises(RuntimeError, match="EXIT_HISTORY_SCOPE"),
              module._pinned_exit_history(state, backup)):
            pytest.fail("missing observation roots")
        with module._pinned_inventory_roots(state, backup, release_root=release):
            original = module._INVENTORY_ROOTS.get()
            with module._pinned_exit_history(state, backup):
                assert module._INVENTORY_ROOTS.get() is original
                assert not module._EXIT_HISTORY_READ.get()
                module._protected_chain(backup)
            assert module._INVENTORY_ROOTS.get() is original
            with (pytest.raises(RuntimeError, match="EXIT_HISTORY_SCOPE"),
                  module._pinned_exit_history(backup, state)):
                pytest.fail("foreign roots")
    finally:
        host._OBSERVATION_CLOSURE.reset(token)
    assert not module._INVENTORY_ROOTS.get()


def test_shared_lock_bootstrap_never_replaces_existing_inode(tmp_path):
    import os
    import stat

    lock = tmp_path / host._SHARED_RELEASE_LOCK.name
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        host._create_shared_lock(fd)
        initial = lock.stat()
        assert stat.S_IMODE(initial.st_mode) == 0o600
        lock.write_bytes(b"existing lock")
        host._create_shared_lock(fd)
        assert lock.stat().st_ino == initial.st_ino
        assert lock.read_bytes() == b"existing lock"
        lock.unlink()
        target = tmp_path / "unrelated"
        target.write_bytes(b"preserve")
        lock.symlink_to(target)
        host._create_shared_lock(fd)
        assert lock.is_symlink() and target.read_bytes() == b"preserve"
    finally:
        os.close(fd)


def test_shared_lock_bootstrap_rejects_foreign_path(tmp_path, monkeypatch):
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    with pytest.raises(RuntimeError, match="LOCK_BOOTSTRAP_SCOPE"):
        host._ensure_shared_release_lock(tmp_path / "foreign")
    assert not list(tmp_path.iterdir())


def test_current_lineage_bootstraps_missing_shared_lock_before_registry_rail(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    lock = tmp_path / host._SHARED_RELEASE_LOCK.name
    state = tmp_path / "state"
    state.mkdir()
    raw = host._json({
        "schema_version": 6,
        "operation": "ACCEPT_CURRENT_COMPONENT_LINEAGE",
        "shadow_sha256": "a" * 64,
        "prior_generation": "initial-865-20261214",
    })
    calls = []

    monkeypatch.setattr(host, "_SHARED_RELEASE_LOCK", lock)
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_reviewed_request_bytes", lambda *_: raw)
    monkeypatch.setattr(host, "_ensure_shared_release_lock",
                        lambda path: (calls.append(path), path.touch()))

    def protected(path, *, directory=False, **_kwargs):
        if directory:
            return SimpleNamespace(st_dev=1, st_ino=1)
        info = path.stat()
        return SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino)

    monkeypatch.setattr(host, "_protected", protected)
    monkeypatch.setattr(
        host, "_load_registry_inventory",
        lambda *args: (_ for _ in ()).throw(RuntimeError("registry rail reached")),
    )

    with pytest.raises(RuntimeError, match="registry rail reached"):
        host._accept_current_component_lineage(
            raw, reviewed_main="b" * 40, git_bytes=lambda *_: b"",
            source_check=lambda: None, state_root=state, backup_root=tmp_path,
            lock_path=lock,
        )

    assert calls == [lock]
    assert lock.is_file()



@pytest.mark.parametrize("fault", ["none", "boot", "group", "hash", "preparation", "prior"])
def test_preinitial_activation_receipt_is_not_a_registry_verdict(fault):
    from unittest.mock import Mock

    request = _preinitial_request_fixture()
    ref = request["prepared"][0]
    plan = {"component": ref["component"], "baseline_commit": "1"*40,
            "source_commit": "2"*40, "prior_manifest_sha256": "3"*64,
            "dependency_digest": "4"*64}
    names = [ref["component"], "PRIVATE_RUNTIME", *[f"OTHER_{i}" for i in range(21)]]
    physical = [{"component": name, "source_commit": plan["baseline_commit"],
                 "artifact_digest": plan["prior_manifest_sha256"],
                 "dependency_digest": plan["dependency_digest"],
                 "processes": [{}] * (2 if name == "PRIVATE_RUNTIME" else 1)}
                for name in names]
    inventory = host._hash(host._json(physical))
    proof = {"evidence_kind": "PREPARED_PRIVATE_PROOF_ENDPOINT",
             "consumer": ref["component"], "lane": "private-proof",
             "inventory_sha256": inventory, "prepare_receipt_sha256": ref["prepare_receipt_sha256"],
             "candidate_loaded": False, "activation_authority": False,
             "registry_written": False, "trading_effect": "NONE"}
    groups = {name: {"state": "OBSERVED"} for name in (
        "remaining_replay", "remaining_live", "exit_private_proof",
        "account_health", "market", "owner_health",
    )}
    groups[ref["component"] + "_prepared_private_proof"] = {
        "state": "OBSERVED", "evidence_scope": "PREPARED_ISOLATED", "evidence": proof,
    }
    observed = host._json(request)
    body = {"schema_version": 1, "state": "PREINITIAL_EVIDENCE_OBSERVED", "boot_id": "boot",
            "reviewed_main": "5"*40, "request_sha256": host._hash(observed),
            "physical_inventory": physical, "inventory_sha256": inventory,
            "declared_lane_count": 28,
            "groups": groups, "activation_authority": False, "registry_written": False,
            "runtime_behavior_verified": False, "full_shadow_verified": False}
    if fault == "boot":
        body["boot_id"] = "old"
    elif fault == "group":
        groups["owner_health"]["state"] = "BLOCKED"
    elif fault == "prior":
        physical[0]["source_commit"] = "9"*40
        body["inventory_sha256"] = host._hash(host._json(physical))
        proof["inventory_sha256"] = body["inventory_sha256"]
    raw = host._json(body)
    selection = {**ref, "preinitial_observation_sha256": host._hash(raw)}
    if fault == "hash":
        selection["preinitial_observation_sha256"] = "0"*64
    elif fault == "preparation":
        selection["prepare_receipt_sha256"] = "0"*64
    args = dict(reviewed_main="6"*40, git_bytes=Mock(side_effect=[b"", observed]), boot_id="boot")
    if fault == "none":
        assert host._preinitial_activation_receipt(raw, selection, plan, **args) == body
    else:
        with pytest.raises(RuntimeError, match="PREINITIAL_ACTIVATION_"):
            host._preinitial_activation_receipt(raw, selection, plan, **args)


def test_preinitial_callbacks_pin_exact_reciprocal_lineage():
    from unittest.mock import Mock

    plan = {"component": "ENTRY_OBSERVER", "baseline_commit": "a"*40, "source_commit": "b"*40,
            "prior_manifest_sha256": "c"*64}
    selection = {"preinitial_observation_sha256": "d"*64, "prepare_receipt_sha256": "e"*64}
    guard = Mock()
    ordinary, admit = host._preinitial_callbacks(
        selection, plan, request_sha256="f"*64, target_manifest="1"*64, guard=guard,
    )
    assert ordinary is None and admit is not None
    common = {"component": "ENTRY_OBSERVER", "request_sha256": "f"*64}
    forward = {**common, "direction": "FORWARD", "previous": "a"*40, "target": "b"*40,
               "previous_manifest_sha256": "c"*64, "target_manifest_sha256": "1"*64}
    rollback = {**common, "direction": "ROLLBACK", "previous": "b"*40, "target": "a"*40,
                "previous_manifest_sha256": "1"*64, "target_manifest_sha256": "c"*64}
    assert (admit(**forward)["target_manifest_sha256"]
            == admit(**rollback)["previous_manifest_sha256"])
    for fields in ({**forward, "request_sha256": "0"*64}, {**rollback, "target": "0"*40}):
        with pytest.raises(RuntimeError, match="PREINITIAL_ACTIVATION_HANDOFF_SCOPE"):
            admit(**fields)
    assert guard.call_count == 4
    ordinary, admit = host._preinitial_callbacks(
        selection, {**plan, "component": "GATEWAY"}, request_sha256="f"*64,
        target_manifest="1"*64, guard=guard,
    )
    assert admit is None and ordinary is not None
    ordinary("GATEWAY", "a"*40, "b"*40)
    with pytest.raises(RuntimeError, match="PREINITIAL_ACTIVATION_COMPATIBILITY_SCOPE"):
        ordinary("EXIT", "a"*40, "b"*40)



@pytest.mark.parametrize("component", ["ENTRY_OBSERVER", "GATEWAY"])
@pytest.mark.parametrize("fault", ["none", "extra-path", "helper-drift"])
def test_preinitial_source_scope_rejects_unrelated_candidate_delta(component, fault):
    from unittest.mock import Mock

    helper = "operations/monitoring/r06_entry_resume.py"
    expected = set(host._SHARED)
    if component == "ENTRY_OBSERVER":
        expected.add(helper)
    changed = set(expected)
    if fault == "extra-path":
        changed.add("operations/connectivity/universal_exit_consumer.py")
    plan = {"component": component, "baseline_commit": "a"*40, "source_commit": "b"*40,
            "observer_successor_mode": "RUNNING"}

    def git(*args):
        if args[0] == "show":
            drift = fault == "helper-drift" and args[1].startswith("b")
            return b"different" if drift else b"helper"
        assert args[:4] == ("diff", "--no-renames", "--name-only", "-z")
        return ("\0".join(sorted(changed)) + "\0").encode()

    call = Mock(side_effect=git)
    if fault == "extra-path" or (fault == "helper-drift" and component == "ENTRY_OBSERVER"):
        with pytest.raises(RuntimeError, match="PREINITIAL_"):
            host._preinitial_source_scope(plan, "c"*40, call)
    else:
        host._preinitial_source_scope(plan, "c"*40, call)


def test_operational_history_is_distinct_from_real_git_bytes():
    main = "a" * 40
    first, second = b'{"operation":"prepare"}', b'{"operation":"activate"}'
    rows = {(main, host._hash(raw)): raw for raw in (first, second)}
    calls = []

    def git(*args):
        calls.append(args)
        return b"legacy request"

    with host._pinned_request_history(lambda commit, key: rows.get((commit, key))):
        assert host._reviewed_request_bytes(main, host._hash(first), git) == first
        assert host._reviewed_request_bytes(main, host._hash(second), git) == second
        assert not calls
        assert host._reviewed_request_bytes(main, "1" * 64, git) == b"legacy request"
        assert calls == [("show", main + ":" + host._SELECTOR_PATH)]
    assert host._reviewed_request_bytes(main, host._hash(first), git) == b"legacy request"


def test_corrupt_operational_history_cannot_fall_back_to_git():
    def forbidden(*args):
        raise AssertionError("unexpected fallback")

    with host._pinned_request_history(lambda commit, key: b"wrong"):
        with pytest.raises(RuntimeError, match="REQUEST_HISTORY_DRIFT"):
            host._reviewed_request_bytes("a" * 40, "b" * 64, forbidden)
        with (
            pytest.raises(RuntimeError, match="REQUEST_HISTORY_ALREADY_BOUND"),
            host._pinned_request_history(lambda commit, key: None),
        ):
            pass


def test_job_shadow_receipt_requires_exact_declared_lanes_and_no_authority():
    from bybit_workbench.p90_component_contracts import declared_lane_scope

    scope = declared_lane_scope()
    raw = host._json({"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW"})
    comparison = {
        "state": "SHADOW_PARITY_VERIFIED", "inventory_sha256": "b" * 64,
        "activation_authority": False, "registry_written": False,
        "lanes": [{"consumer": c, "lane": lane} for c, lane in sorted(scope)],
    }
    row = {"schema_version": 1, "state": "SHADOW_PARITY_VERIFIED",
           "reviewed_main": "a" * 40, "request_sha256": host._hash(raw),
           "inventory_sha256": "b" * 64, "comparison": comparison,
           "activation_authority": False, "registry_written": False}

    def verify():
        receipt = host._json(row)
        return host._job_observation_outcome(
            raw, receipt, host._hash(receipt), reviewed_main="a" * 40,
            expected_lanes=scope, git_bytes=lambda *_: b"", boot_id="boot",
        )

    assert verify() == "SHADOW_PARITY_VERIFIED_28_OF_28"
    original = comparison["lanes"]
    comparison["lanes"] = original[:-1] + [original[0]]
    with pytest.raises(RuntimeError, match="JOB_OBSERVATION_LANES"):
        verify()
    comparison["lanes"] = original
    row["registry_written"] = True
    with pytest.raises(RuntimeError, match="JOB_OBSERVATION_IDENTITY"):
        verify()


def test_job_observation_status_alone_cannot_finish(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    ledger = Mock()
    plan = SimpleNamespace(steps=(SimpleNamespace(operation="OBSERVE_FULL_SHADOW"),))
    raw = host._json({"schema_version": 6, "operation": "OBSERVE_COMPONENT_REGISTRY_SHADOW"})
    ledger.snapshot.return_value = ("RUNNING", ())
    ledger.next_request.return_value = raw
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_observe_registry_shadow",
                        Mock(return_value="COMPONENT_STATUS_OBSERVED"))
    args = dict(reviewed_main="a" * 40, git_bytes=Mock(), source_check=Mock(),
                state_root=tmp_path, backup_root=tmp_path, lock_path=tmp_path / "lock")
    with pytest.raises(RuntimeError, match="JOB_OBSERVATION_OUTCOME_UNPROVEN"):
        host.run_job_observation(plan, ledger, **args)
    ledger.claim.assert_called_once()
    ledger.finish.assert_not_called()
    assert host._REQUEST_HISTORY.get() is None
    ledger.snapshot.return_value = ("OUTCOME_UNPROVEN", ())
    with pytest.raises(RuntimeError, match="JOB_OBSERVATION_NEXT_STEP"):
        host.run_job_observation(plan, ledger, **args)
    ledger.claim.assert_called_once()


def test_job_preparation_cannot_finish_on_adapter_status_without_readback(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    ledger = Mock()
    raw = b'{"schema_version":6,"operation":"PREPARE_SEALED_SUCCESSOR"}'
    artifact = SimpleNamespace(reference="ref", publication="a"*40, component="EXIT",
                               prepare_request_sha256=host._hash(raw))
    plan = SimpleNamespace(steps=(SimpleNamespace(operation="PREPARE", artifact="ref"),),
                           artifacts=(artifact,))
    ledger.snapshot.return_value = ("ADMITTED", ())
    ledger.next_request.return_value = raw
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "run_component_release",
                        Mock(return_value="COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"))
    with pytest.raises(RuntimeError, match="JOB_PREPARATION_OUTCOME_UNPROVEN"):
        host.run_job_preparation(
            plan, ledger, reviewed_main="a" * 40, git_bytes=Mock(return_value=raw),
            source_check=Mock(), state_root=tmp_path, backup_root=tmp_path,
            lock_path=tmp_path / "lock", published_preparation=lambda _: raw,
        )
    ledger.claim.assert_called_once()
    ledger.finish.assert_not_called()
    assert host._JOB_PREPARATION_RECEIPT.get() is None
    assert host._REQUEST_HISTORY.get() is None


def test_job_preparation_receipt_binds_request_and_never_grants_activation():
    plan = {"schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR", "component": "EXIT",
            "source_commit": "a" * 40, "dependency_digest": "b" * 64,
            "prior_manifest_sha256": "c" * 64}
    raw = host._json(plan)
    row = {**plan, "state": "SEALED_SUCCESSOR_PREPARED", "request_sha256": host._hash(raw),
           "activation_authority": False, "sql_applied": False, "runtime_behavior_verified": False,
           "manifest_sha256": "d" * 64, "candidate_unit_sha256": "e" * 64}
    receipt = host._json(row)
    assert host._job_preparation_outcome(raw, receipt) == host._hash(receipt)
    row["activation_authority"] = True
    with pytest.raises(RuntimeError, match="JOB_PREPARATION_RECEIPT_IDENTITY"):
        host._job_preparation_outcome(raw, host._json(row))
    row["activation_authority"] = False
    row["component"] = "GATEWAY"
    with pytest.raises(RuntimeError, match="JOB_PREPARATION_RECEIPT_IDENTITY"):
        host._job_preparation_outcome(raw, host._json(row))


def test_activation_carries_exit_lineage_repair_into_component_adapter(monkeypatch):
    selection = {
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR", "component": "EXIT",
        "prepare_commit": "a" * 40, "prepare_request_sha256": "b" * 64,
        "prepare_receipt_sha256": "c" * 64,
    }
    raw = host._json(selection)
    prepared = b"prepared"
    repair = {"raw_sha256": "d" * 64, "verified_prior_manifest_sha256": "e" * 64}
    monkeypatch.setattr(host, "_reviewed_request_bytes",
                        lambda commit, request_sha256, git_bytes: prepared)
    monkeypatch.setattr(host, "_exit_preparation_lineage_repair",
                        lambda value, *, target_present: repair)

    def git(*args):
        return b""

    assert host._activation_exit_lineage_repair(
        raw, reviewed_main="f" * 40, git_bytes=git,
    ) == repair


def test_job_activation_terminal_identity_and_rollback():
    raw = b'{"schema_version":6,"operation":"ACTIVATE_SEALED_SUCCESSOR"}'
    plan = {"source_commit": "a" * 40, "baseline_commit": "b" * 40,
            "dependency_digest": "c" * 64}
    main = "d" * 40
    first = {"phase": "ADMISSION", "request_sha256": host._hash(raw), "reviewed_main": main}
    last = {"phase": "COMPONENT_RUNTIME_ACCEPTED", "source_commit": plan["source_commit"],
            "dependency_digest": plan["dependency_digest"], "neighbors_unchanged": True}

    def journal():
        return host._json(first) + b"\n" + host._json(last) + b"\n"

    assert host._job_activation_journal_outcome(
        raw, journal(), "COMPONENT_RUNTIME_ACCEPTED", plan, main,
    ) == host._hash(journal())
    last["neighbors_unchanged"] = False
    with pytest.raises(RuntimeError, match="JOB_ACTIVATION_JOURNAL_IDENTITY"):
        host._job_activation_journal_outcome(raw, journal(), "COMPONENT_RUNTIME_ACCEPTED",
                                             plan, main)
    last.update(phase="COMPONENT_ROLLBACK_VERIFIED", source_commit=plan["baseline_commit"],
                neighbors_unchanged=True)
    assert host._job_activation_journal_outcome(
        raw, journal(), "COMPONENT_GENERATION_ROLLED_BACK", plan, main,
    ) == host._hash(journal())


def test_job_registry_terminal_receipt_is_bound_to_scope():
    raw = b"activation"
    scope = {"component": "EXIT"}
    row = {"schema": 1, "request_sha256": host._hash(raw), "scope": scope,
           "result": "ACTIVATED", "plan_sha256": "a" * 64}
    receipt = host._json(row)
    assert host._job_registry_terminal_outcome(
        raw, receipt, result="ACTIVATED", scope=scope,
    ) == host._hash(receipt)
    with pytest.raises(RuntimeError, match="JOB_REGISTRY_TERMINAL_IDENTITY"):
        host._job_registry_terminal_outcome(
            raw, receipt, result="NOT_ACTIVATED", scope=scope,
        )
    with pytest.raises(RuntimeError, match="JOB_REGISTRY_TERMINAL_IDENTITY"):
        host._job_registry_terminal_outcome(
            raw, receipt, result="ACTIVATED", scope={"component": "GATEWAY"},
        )


def test_job_preparation_publication_is_not_latest_controller_commit():
    raw = b"exact previously published request"
    main = "b" * 40
    assert host._job_preparation_publication(raw, main) == main
    token = host._JOB_PREPARATION_PUBLICATION.set(("a" * 40, host._hash(raw)))
    try:
        assert host._job_preparation_publication(raw, main) == "a" * 40
        with pytest.raises(RuntimeError, match="JOB_PREPARATION_PUBLICATION"):
            host._job_preparation_publication(b"changed", main)
    finally:
        host._JOB_PREPARATION_PUBLICATION.reset(token)


def test_activation_reconcile_requires_exact_existing_journal(tmp_path, monkeypatch):
    from types import SimpleNamespace

    journal = tmp_path / "activation.jsonl"
    backup = tmp_path / "backup"
    raw = b"exact activation"
    with pytest.raises(RuntimeError, match="JOURNAL_REQUIRED"):
        host._require_job_activation_journal(raw, journal, backup, "a"*40)
    backup.mkdir()
    first = {"phase": "ADMISSION", "reviewed_main": "a"*40,
             "request_sha256": host._hash(raw)}
    journal.write_bytes(host._json(first) + b"\n")
    monkeypatch.setattr(host, "_read_evidence", lambda *_a, **_kw: journal.read_bytes())
    # The real owner/mode gate is independently tested; this fixture
    # verifies exact admission bytes without requiring root.
    monkeypatch.setattr(host, "_protected", lambda *_a, **_kw: SimpleNamespace(
        st_gid=0, st_mode=0o100600,
    ))
    host._require_job_activation_journal(raw, journal, backup, "a"*40)
    with pytest.raises(RuntimeError, match="JOURNAL_IDENTITY"):
        host._require_job_activation_journal(b"other", journal, backup, "a"*40)
    with pytest.raises(RuntimeError, match="JOURNAL_IDENTITY"):
        host._require_job_activation_journal(raw, journal, backup, "b"*40)


def test_reuse_missing_receipt_never_calls_preparation_actuator(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    raw = b"exact prepared request"
    artifact = SimpleNamespace(reference="ref", publication="a"*40, component="EXIT",
                               prepare_request_sha256=host._hash(raw))
    plan = SimpleNamespace(steps=(SimpleNamespace(operation="PREPARE", artifact="ref"),),
                           artifacts=(artifact,))
    ledger = Mock()
    ledger.snapshot.return_value = ("ADMITTED", ())
    ledger.next_request.return_value = raw
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_observation_layout", Mock(side_effect=RuntimeError("fixture stop")))
    actuator = Mock(side_effect=AssertionError("must not stage"))
    monkeypatch.setattr(host, "run_component_release", actuator)
    with pytest.raises(RuntimeError, match="fixture stop"):
        host.run_job_reuse_preparation(
            plan, ledger, reviewed_main="a"*40, git_bytes=Mock(), source_check=Mock(),
            state_root=tmp_path, backup_root=tmp_path, lock_path=tmp_path/"lock",
            published_preparation=lambda _: raw,
        )
    actuator.assert_not_called()
    ledger.claim.assert_not_called()
    ledger.finish.assert_not_called()


def test_exact_reconcile_missing_receipt_reuses_existing_claim(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_release_job

    raw = b"exact EXIT preparation request"
    artifact = SimpleNamespace(reference="ref", publication="a"*40, component="EXIT",
                               prepare_request_sha256=host._hash(raw))
    plan = SimpleNamespace(steps=(SimpleNamespace(operation="PREPARE", artifact="ref"),),
                           artifacts=(artifact,))
    claim = SimpleNamespace(raw=raw, ordinal=0, reviewed_main="b" * 40)
    ledger = Mock()
    ledger.snapshot.return_value = ("OUTCOME_UNPROVEN", (claim,))
    ledger.unresolved_claim_exact.return_value = claim
    ledger.historical_request.return_value = raw
    ledger.finish.return_value = "PREPARED"
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(component_release_job, "derive_preparation_request", lambda *_: raw)
    monkeypatch.setattr(host, "_require_missing_preparation_recovery_scope", lambda _: None)
    monkeypatch.setattr(host, "_job_exit_lineage_repair", lambda *_a, **_kw: nullcontext())
    bound_history = []
    monkeypatch.setattr(
        host, "_pinned_request_history",
        lambda lookup: (bound_history.append(lookup) or nullcontext()),
    )
    monkeypatch.setattr(host, "_read_job_preparation", lambda *_a, **_kw: b"sealed receipt")
    monkeypatch.setattr(host, "_job_preparation_outcome", lambda *_a, **_kw: "r" * 64)

    def actuator(*_args, **_kwargs):
        callback = host._JOB_PREPARATION_RECEIPT.get()
        assert callback is not None
        callback(tmp_path / ("successor-" + host._hash(raw) + ".json"), raw, b"sealed receipt")
        return "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"

    monkeypatch.setattr(host, "run_component_release", actuator)
    result = host.run_job_reuse_preparation(
        plan, ledger, reviewed_main="a"*40, git_bytes=Mock(return_value=b""),
        source_check=Mock(), state_root=tmp_path, backup_root=tmp_path,
        lock_path=tmp_path / "lock", published_preparation=lambda _: raw,
        reconcile=True, reconcile_exact_identity=True,
    )
    assert result == "PREPARED"
    ledger.unresolved_claim_exact.assert_called_once_with(plan)
    ledger.claim.assert_not_called()
    ledger.finish.assert_called_once()
    assert bound_history[0]("a" * 40, host._hash(raw)) == raw
    ledger.historical_request.assert_called_once_with("b" * 40, host._hash(raw))


def test_exact_activation_reconcile_keeps_retained_reviewed_main(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock

    raw = b'{"schema_version":6,"operation":"ACTIVATE_SEALED_SUCCESSOR"}'
    plan = SimpleNamespace(steps=(SimpleNamespace(operation="ACTIVATE"),))
    claim = SimpleNamespace(raw=raw, ordinal=0, reviewed_main="b" * 40)
    ledger = Mock()
    ledger.snapshot.return_value = ("OUTCOME_UNPROVEN", (claim,))
    ledger.unresolved_claim_exact.return_value = claim
    ledger.historical_request.return_value = raw
    ledger.finish.return_value = "COMPLETE"
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_activation_exit_lineage_repair", Mock(return_value=None))
    monkeypatch.setattr(host, "_job_exit_lineage_repair", lambda *_a, **_kw: nullcontext())
    monkeypatch.setattr(host, "_pinned_request_history", lambda *_a: nullcontext())

    def actuator(request, **kwargs):
        assert kwargs["reviewed_main"] == "a" * 40
        assert host._JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.get() == "b" * 40
        capture = host._JOB_ACTIVATION_RECEIPT.get()
        assert capture is not None
        capture(request, "COMPONENT_RUNTIME_ACCEPTED", "c" * 64)
        return "COMPONENT_RUNTIME_ACCEPTED"

    monkeypatch.setattr(host, "run_component_release", actuator)
    assert host.run_job_activation(
        plan, ledger, reviewed_main="a" * 40, git_bytes=Mock(return_value=raw),
        source_check=Mock(), state_root=tmp_path, backup_root=tmp_path,
        lock_path=tmp_path / "lock", reconcile=True, reconcile_exact_identity=True,
    ) == "COMPLETE"
    ledger.unresolved_claim_exact.assert_called_once_with(plan)
    ledger.finish.assert_called_once()


def test_missing_preparation_recovery_accepts_legacy_component_manifest(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    baseline = "b" * 40
    source = "a" * 40
    manifest = json.dumps({
        "schema": 1, "component": "EXIT", "source_commit": baseline,
        "dependency_digest": "d" * 64, "unit_sha256": "e" * 64,
        "rollback": "SEALED_PREDECESSOR",
        "prior_manifest_sha256": "f" * 64,
        "prior_binding_main": "1" * 40,
        "prior_binding_request_sha256": "2" * 64,
        "prior_successor_main": "3" * 40,
        "prior_successor_request_sha256": "4" * 64,
    }).encode()
    releases = tmp_path / "releases"
    prior = releases / baseline
    prior.mkdir(parents=True)
    (prior / "COMPONENT_MANIFEST.json").write_bytes(manifest)
    raw = json.dumps({
        "schema_version": 6,
        "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": "EXIT",
        "source_commit": source,
        "baseline_commit": baseline,
        "dependency_digest": "d" * 64,
        "prior_unit_sha256": "e" * 64,
        "prior_manifest_sha256": "f" * 64,
        "prior_binding_main": "1" * 40,
        "prior_binding_request_sha256": "2" * 64,
        "prior_successor_main": "3" * 40,
        "prior_successor_request_sha256": "4" * 64,
    }).encode()

    real_path = host.Path
    monkeypatch.setattr(
        host, "Path",
        lambda value: releases if value == "/srv/cripta/components/exit/releases"
        else real_path(value),
    )
    monkeypatch.setattr(host, "_protected", lambda path, **_: SimpleNamespace(
        st_size=path.stat().st_size,
    ))

    repair = host._require_missing_preparation_recovery_scope(raw)
    assert repair["verified_prior_manifest_sha256"] == host._hash(manifest)


@pytest.mark.parametrize("case", ["same", "reattested", "missing", "wrong_pid", "wrong_ticks",
                                  "wrong_prepared", "restarts", "foreign_unit", "unneeded"])
def test_preinitial_observer_process_revalidation_is_exact(case):
    pid = 42 if case == "same" else 43
    process = {"unit": "cripta-universal-entry-observer.service", "pid": pid,
               "start_ticks": "1200", "n_restarts": 0}
    proof = {}
    revalidation = {
        "kind": "SAME_RELEASE_REATTESTED", "prepared_pid": 42,
        "observed_pid": 43, "start_ticks": "1200", "n_restarts": 0,
    }
    if case not in ("same", "missing"):
        proof["prior_process_revalidation"] = revalidation
    if case == "wrong_pid":
        revalidation["observed_pid"] = 44
    elif case == "wrong_ticks":
        revalidation["start_ticks"] = "1201"
    elif case == "wrong_prepared":
        revalidation["prepared_pid"] = 41
    elif case == "restarts":
        process["n_restarts"] = 1
    elif case == "foreign_unit":
        process["unit"] = "cripta-universal-exit-consumer.service"
    elif case == "unneeded":
        process["pid"] = 42
    body = {
        "physical_inventory": [{"component": "ENTRY_OBSERVER", "processes": [process]}],
        "groups": {"ENTRY_OBSERVER_prepared_private_proof": {"evidence": proof}},
    }
    if case in ("same", "reattested"):
        assert host._preinitial_observer_process(body, 42) == (pid, "1200")
    else:
        with pytest.raises(RuntimeError, match="PREINITIAL_OBSERVER_PROCESS"):
            host._preinitial_observer_process(body, 42)


def test_initial_registry_request_is_exact_and_pinned():
    raw = json.dumps({
        "schema_version": 6,
        "operation": "ACTIVATE_INITIAL_COMPONENT_REGISTRY",
        "generation_id": "initial-865-20261214",
    }).encode()
    assert host._parse_initial_registry_request(raw) == "initial-865-20261214"
    for patch in (
        {"extra": "value"},
        {"generation_id": "initial-other"},
        {"operation": "ACTIVATE_SEALED_SUCCESSOR"},
        {"schema_version": 5},
    ):
        value = json.loads(raw)
        value.update(patch)
        with pytest.raises(RuntimeError, match="REGISTRY_INITIAL_REQUEST"):
            host._parse_initial_registry_request(json.dumps(value).encode())


def test_initial_registry_controller_capabilities_are_exact(monkeypatch):
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host.os, "getegid", lambda: 0)
    good = "\n".join((
        "CapEff:\t00000000000000c0",
        "CapPrm:\t00000000000000c0",
        "CapBnd:\t00000000000000c0",
    ))
    evidence = host._registry_writer_capability_evidence(good)
    assert evidence["required_mask"] == "0xc0"
    assert evidence["cap_eff"] == "00000000000000c0"
    for field in ("CapEff", "CapPrm", "CapBnd"):
        bad = good.replace(field + ":\t00000000000000c0",
                           field + ":\t0000000000000080")
        with pytest.raises(RuntimeError, match="REGISTRY_CONTROLLER_CAPABILITIES"):
            host._registry_writer_capability_evidence(bad)


def test_initial_registry_operation_routes_only_through_fixed_controller(monkeypatch, tmp_path):
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    raw = json.dumps({
        "schema_version": 6,
        "operation": "ACTIVATE_INITIAL_COMPONENT_REGISTRY",
        "generation_id": "initial-865-20261214",
    }).encode()
    calls = []
    monkeypatch.setattr(
        host, "_run_initial_registry_activation",
        lambda request, **kwargs: calls.append((request, kwargs)) or
        "COMPONENT_REGISTRY_INITIAL_ACCEPTED",
    )
    def git_bytes(*_args):
        return b""

    def source_check():
        return None
    result = host.run_component_release(
        raw, reviewed_main="a" * 40, git_bytes=git_bytes,
        source_check=source_check, state_root=tmp_path, backup_root=tmp_path,
        lock_path=tmp_path / "lock",
    )
    assert result == "COMPONENT_REGISTRY_INITIAL_ACCEPTED"
    assert len(calls) == 1
    assert calls[0][0] == raw
    assert calls[0][1] == {
        "reviewed_main": "a" * 40, "git_bytes": git_bytes,
        "source_check": source_check, "state_root": tmp_path,
        "backup_root": tmp_path, "lock_path": tmp_path / "lock",
    }
    with pytest.raises(RuntimeError, match="REGISTRY_INITIAL_CALLBACK_SCOPE"):
        host.run_component_release(
            raw, reviewed_main="a" * 40, git_bytes=lambda *_: b"",
            source_check=lambda: None, state_root=tmp_path, backup_root=tmp_path,
            lock_path=tmp_path / "lock", registry_evidence=lambda *_: None,
        )


def test_controller_accepts_initial_registry_terminal_result():
    controller = (Path(__file__).resolve().parents[1] /
                  "operations/infrastructure/cripta-release-controller").read_text()
    assert '"COMPONENT_REGISTRY_INITIAL_ACCEPTED"' in controller


def test_gateway_preparation_is_the_current_reviewed_request():
    request = (Path(__file__).resolve().parents[1] /
               "operations/infrastructure/component_release_request.json")
    assert json.loads(request.read_bytes()) == {
        "schema_version": 6,
        "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": "GATEWAY",
        "source_commit": "c15c2343cd64cf07638421c12413448a04c148c1",
        "baseline_commit": "aab0fa1bdf0adfa1d12c6c8b882045ce7508dfcb",
        "dependency_digest": (
            "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21"
        ),
        "prior_manifest_sha256": (
            "eaa317a29475f27e1952980923871f3808f48817c4bf74a965a445ed6cc7779c"
        ),
        "prior_unit_sha256": (
            "e6b2fa72188b12c47d39b11638e56b4fcefe22ca631240593f6ab8120e14136f"
        ),
        "prior_binding_main": (
            "1a2f83f0d092802c9ac7a1b2da10a40c8d07187c"
        ),
        "prior_binding_request_sha256": (
            "df93fc80b25cfca78d55589c5123138f079f14b781a51a57680239d90018bd7a"
        ),
    }


def test_lineage_selector_dispatches_only_fixed_acceptance(tmp_path, monkeypatch):
    from unittest.mock import Mock

    raw = host._json({"schema_version": 6, "operation": "ACCEPT_CURRENT_COMPONENT_LINEAGE"})
    accept = Mock(return_value="COMPONENT_RUNTIME_ACCEPTED")
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_accept_current_component_lineage", accept)
    monkeypatch.setattr(host, "_load_dependency_prepare",
                        Mock(side_effect=AssertionError("no component actuator")))
    args = dict(reviewed_main="a"*40, git_bytes=Mock(), source_check=Mock(),
                state_root=tmp_path, backup_root=tmp_path, lock_path=tmp_path / "lock")
    assert host.run_component_release(raw, **args) == "COMPONENT_RUNTIME_ACCEPTED"
    accept.assert_called_once_with(raw, **args)
    with pytest.raises(RuntimeError, match="REGISTRY_LINEAGE_CALLBACK_SCOPE"):
        host.run_component_release(raw, registry_evidence=Mock(), **args)



@pytest.mark.parametrize("defect", ("none", "r06", "health", "baseline", "market", "duplicate"))
def test_initial_registry_base_attestation_uses_producer_schema(monkeypatch, defect):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_registry_account_health_collector as db
    import component_registry_backfill as backfill
    import component_registry_health_shadow as health
    import component_registry_market_collector as market
    import component_registry_r06_shadow as r06

    from bybit_workbench import p90_component_contracts as catalogue
    from bybit_workbench import p90_r06_directed_input

    # Invoke the actual producer of the R06 evidence schema, not an invented
    # row with legacy_ready/directed_ready or a synthetic lane field.
    connection = Mock()
    connection.execute.side_effect = lambda sql: SimpleNamespace(
        fetchone=lambda: ("repeatable read",) if "isolation" in sql else ("on",),
    )
    point = ("a" * 32, 1, 2, 3)
    monkeypatch.setattr(p90_r06_directed_input, "read_directed_checkpoint",
                        lambda *_args, **_kwargs: point)

    def blocked(*_args, **_kwargs):
        raise RuntimeError("R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT")

    equality = tuple(r06.compare_r06_checkpoint(
        connection, bundle=SimpleNamespace(card=SimpleNamespace(strategy_id=strategy)),
        loaded_release_commit="a" * 40,
        directed=SimpleNamespace(consumer=SimpleNamespace(component_id=consumer)),
        legacy_reader=blocked, legacy_blocked=RuntimeError, gateway=consumer == "GATEWAY",
    ) for consumer, strategy in (("ENTRY_MAIN", r06.MAIN_ID), ("ENTRY_SUB", r06.SUB_ID),
                                ("GATEWAY", r06.MAIN_ID), ("GATEWAY", r06.SUB_ID)))
    account = tuple({"consumer": c, "lane": lane, "legacy_state": "COMPATIBLE"}
                    for c, lane in sorted(db.account.account_lanes()))
    entry_health = tuple({"consumer": c, "lane": lane, "legacy_ready": True,
                          "directed_ready": True}
                         for c, lane in sorted(health.entry_health_lanes()))
    baseline = tuple({"consumer": c, "lane": lane, "legacy_baseline_result": "NOT_CURRENT",
                      "directed_baseline_result": "NOT_CURRENT"}
                     for c, lane in sorted(r06.baseline_lanes()))
    market_rows = tuple({"consumer": c, "lane": lane} for c, lane in sorted(market._LANES))
    expected_error = {
        "r06": "REGISTRY_BASE_R06_EQUALITY", "health": "REGISTRY_BASE_ENTRY_HEALTH",
        "baseline": "REGISTRY_BASE_BASELINE_PARITY", "market": "REGISTRY_BASE_COVERAGE",
        "duplicate": "REGISTRY_BASE_LEGACY_SCOPE",
    }
    if defect == "r06":
        equality[0]["directed_state"] = "BLOCKED_INPUT_CONTRACT"
    elif defect == "health":
        entry_health[0]["directed_ready"] = False
    elif defect == "baseline":
        baseline[0]["directed_baseline_result"] = "READY"
    elif defect == "market":
        market_rows = market_rows[:-1]
    elif defect == "duplicate":
        account = (*account, account[0])

    monkeypatch.setattr(backfill, "inventory_digest", lambda _inventory: "a" * 64)
    monkeypatch.setattr(db, "collect_account_health",
                        Mock(return_value=(account, entry_health, equality, baseline)))
    monkeypatch.setattr(market, "collect_market_shadow", Mock(return_value=market_rows))
    lanes = catalogue.declared_lane_scope()
    required = tuple(f"required-{i}" for i in range(28))
    cat = SimpleNamespace(
        declared_provisions=lambda _release: ("provided-1",),
        declared_requirements=lambda _release: required,
        declared_lane_scope=lambda: lanes,
        require_declared_graph=lambda *_args: None,
    )
    kwargs = dict(
        inventory=(SimpleNamespace(release=lambda: "release-1"),),
        plan=SimpleNamespace(generation_id="initial-865-20261214"), reviewed_main="a" * 40,
        git_bytes=Mock(), source_check=Mock(), stage=SimpleNamespace(_COMPONENTS=()),
        backfill=backfill, catalogue=cat,
    )
    if defect != "none":
        with pytest.raises(RuntimeError, match=expected_error[defect]):
            host._collect_registry_initial_attestation(**kwargs)
        return

    evidence = host._collect_registry_initial_attestation(**kwargs)
    assert evidence.inventory_sha256 == "a" * 64
    assert evidence.reviewed_lanes == lanes and len(evidence.legacy) == 16
    assert len(evidence.health_shadow) == 4 and len(evidence.baseline_shadow) == 2
    assert evidence.r06_equality == equality
    assert all(evidence.legacy[c, "r06-checkpoint"] == "BLOCKED_INPUT_CONTRACT"
               for c in ("ENTRY_MAIN", "ENTRY_SUB", "GATEWAY"))
    assert evidence.private_proof_shadow == () and evidence.remaining_endpoint_shadow == ()
    assert kwargs["source_check"].call_count >= 2


def test_initial_registry_activation_uses_exact_pinned_runtime_roots(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from types import SimpleNamespace

    raw = json.dumps({
        "schema_version": 6,
        "operation": "ACTIVATE_INITIAL_COMPONENT_REGISTRY",
        "generation_id": "initial-865-20261214",
    }).encode()
    state_root = tmp_path / "state"
    backup_root = tmp_path / "backup"
    for path in (state_root, backup_root):
        path.mkdir()
    lock_path = tmp_path / "release.lock"
    lock_path.write_bytes(b"lock")
    pinned = []
    activated = []
    checks = []

    @contextmanager
    def preinitial_roots(actual_state, actual_backup):
        pinned.append((actual_state, actual_backup))
        yield

    module = SimpleNamespace(_pinned_preinitial_inventory=preinitial_roots)
    monkeypatch.setattr(host, "_reviewed_request_bytes", lambda *_args: raw)
    def protected(path, directory=False):
        return Path(path).stat() if Path(path) == lock_path else None
    monkeypatch.setattr(host, "_protected", protected)
    monkeypatch.setattr(host, "_load_registry_inventory", lambda *_args: (module, object()))
    def activate(*args, **kwargs):
        activated.append((args, kwargs))
        return "COMPONENT_REGISTRY_INITIAL_ACCEPTED"
    monkeypatch.setattr(host, "_activate_initial_registry", activate)
    def source_check():
        checks.append("source")

    result = host._run_initial_registry_activation(
        raw, reviewed_main="a" * 40, git_bytes=lambda *_args: b"",
        source_check=source_check, state_root=state_root, backup_root=backup_root,
        lock_path=lock_path,
    )
    assert result == "COMPONENT_REGISTRY_INITIAL_ACCEPTED"
    assert pinned == [(state_root, backup_root)]
    assert len(activated) == 1
    assert activated[0][1]["generation_id"] == "initial-865-20261214"
    assert activated[0][1]["request_sha256"] == host._hash(raw)
    assert len(checks) >= 2




def test_initial_registry_inventory_uses_preinitial_anchor_scope(tmp_path, monkeypatch):
    import os
    import stat
    from types import SimpleNamespace

    import component_registry_backfill as backfill

    uid = os.geteuid()
    state_root = tmp_path / "state"
    backup_root = tmp_path / "backup"
    release_root = tmp_path / "release"
    for root in (state_root, backup_root, release_root):
        root.mkdir(mode=0o700)
        root.chmod(0o700)
    lock_path = tmp_path / "release.lock"
    lock_path.write_bytes(b"lock")

    layout = {}
    for root in (state_root, backup_root, release_root):
        for parent in (root, *root.parents):
            info = parent.stat()
            layout[parent] = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))

    real_root = backfill._PinnedEvidenceRoot

    def pinned_root(path, *, layout=None):
        return real_root(path, owner_uid=uid, layout=layout)

    monkeypatch.setattr(backfill, "_PinnedEvidenceRoot", pinned_root)
    monkeypatch.setattr(host, "_observation_layout", lambda *_: (release_root, layout))
    monkeypatch.setattr(host, "_GLOBAL", release_root / "global.json")
    monkeypatch.setattr(host, "_protected", lambda path, **_kwargs: Path(path).stat())
    monkeypatch.setattr(backfill.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_component_closure_matches", lambda *_: True)

    protected = []
    monkeypatch.setattr(
        backfill, "_protected_chain", lambda path: protected.append(Path(path)),
    )
    body_calls = []

    def collect_body(**kwargs):
        body_calls.append((
            kwargs["observation_only"],
            tuple(root.path for root in backfill._INVENTORY_ROOTS.get()),
        ))
        return ("inventory",)

    monkeypatch.setattr(backfill, "_collect_inventory_body", collect_body)
    stage = SimpleNamespace(__file__=str(tmp_path / "component_dependency_prepare.py"))
    lock_fd = os.open(lock_path, os.O_RDWR)
    args = {
        "stage": stage,
        "reviewed_main": "a" * 40,
        "git_bytes": lambda *_args: b"",
        "source_check": lambda: None,
        "state_root": state_root,
        "backup_root": backup_root,
        "lock_path": lock_path,
        "lock_fd": lock_fd,
    }
    try:
        with backfill._pinned_preinitial_inventory(state_root, backup_root):
            pinned_roots = backfill._INVENTORY_ROOTS.get()
            roots = tuple(root.path for root in pinned_roots)
            assert roots == (state_root, backup_root, release_root)
            assert backfill._PREINITIAL_INVENTORY_READ.get()
            assert backfill.collect_inventory(**args, observation_only=True) == ("inventory",)
            with pytest.raises(RuntimeError, match="OBSERVATION_SCOPE"):
                backfill.collect_inventory(**args, observation_only=False)

            token = backfill._INVENTORY_ROOTS.set(pinned_roots[:2])
            try:
                with pytest.raises(RuntimeError, match="ANCHOR_OBSERVATION_SCOPE"):
                    backfill.collect_inventory(**args, observation_only=True)
            finally:
                backfill._INVENTORY_ROOTS.reset(token)
    finally:
        os.close(lock_fd)

    assert body_calls == [(True, (state_root, backup_root, release_root))]
    assert set(protected) == {state_root, backup_root, release_root}
    assert backfill._INVENTORY_ROOTS.get() == ()
    assert not backfill._PREINITIAL_INVENTORY_READ.get()


def test_initial_registry_activation_passes_observation_mode_to_both_reads(
    monkeypatch, tmp_path,
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import component_registry_backfill as backfill

    inventory = object()
    stage = SimpleNamespace(registered_component_scope=lambda: {"COMPONENT": ("unit.service",)})
    database = SimpleNamespace(observe=Mock())
    adapter = SimpleNamespace(_writer=SimpleNamespace(database=database))
    catalogue = object()
    calls = []

    monkeypatch.setattr(
        host, "_registry_writer_capability_evidence",
        lambda: {
            "uid": 0, "gid": 0, "cap_eff": "ff", "cap_prm": "ff",
            "cap_bnd": "ff", "required_mask": "0xc0",
        },
    )

    def collect(*_args, **kwargs):
        calls.append(kwargs.get("observation_only", False))
        return inventory

    monkeypatch.setattr(host, "_collect_registry_inventory", collect)
    monkeypatch.setattr(host, "_load_registry_writer", lambda *_args: adapter)
    monkeypatch.setattr(host, "_load_registry_shadow_verifiers", lambda *_args: catalogue)
    monkeypatch.setitem(sys.modules, "component_dependency_prepare", stage)
    monkeypatch.setitem(sys.modules, "component_registry_backfill", backfill)

    def activate(**kwargs):
        assert kwargs["collect"]() is inventory
        assert kwargs["collect"]() is inventory
        assert kwargs["generation_id"] == "initial-865-20261214"
        return "ACTIVATED"

    monkeypatch.setattr(backfill, "activate_initial_registry", activate)
    result = host._activate_initial_registry(
        "a" * 40, lambda *_args: b"", lambda: None,
        tmp_path / "state", tmp_path / "backup", tmp_path / "release.lock", 17,
        generation_id="initial-865-20261214", request_sha256="b" * 64,
    )

    assert result == "COMPONENT_REGISTRY_INITIAL_ACCEPTED"
    assert calls == [True, True]
    database.observe.assert_called_once_with("initial-865-20261214")

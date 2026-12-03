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
    assert main.index("_run_reviewed_component(remote_main, remote_tree)") < main.index(
        "_select_scoped_purpose("
    )
    assert "COMPONENT_MANAGEMENT_DEADLINE_UNVERIFIED" in source


def test_reviewed_request_selects_exact_component_plan():
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/component_release_request.json")
    value = host.parse_request(path.read_bytes())
    assert value["component"] == "PRIVATE_RUNTIME"
    assert value["baseline"] != value["payload"]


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
    neighbors = {"source": "same"}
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

"""Negative contract tests for Release Controller approval gate (#288)."""
import ast
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

MODULE = (
    Path(__file__).resolve().parents[1]
    / "operations/infrastructure/release_controller_gate.py"
)
spec = importlib.util.spec_from_file_location("release_controller_gate", MODULE)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

TARGET = "a" * 40
BASELINE = "b" * 40
NOW = datetime(2026, 10, 31, 0, 0, tzinfo=UTC)
CREATED = datetime(2026, 10, 30, 23, 59, tzinfo=UTC)
NONCE = "nonce_00000000000000000001"


def valid():
    request = {
        "repository": "PH1119057/cripta",
        "purpose": "EXACT_VERIFIED_SOURCE_RELEASE",
        "target_commit": TARGET,
        "expected_baseline": BASELINE,
        "nonce": NONCE,
        "expires_at": int(CREATED.timestamp()) + 600,
    }
    return {
        "request": request,
        "approval_actor": "PH1119057",
        "approval_created_at": CREATED,
        "approval_unedited": True,
        "now": NOW,
        "remote_main": TARGET,
        "source_head": "e" * 40,
        "source_fast_forward_ok": True,
        "installed_runtime": BASELINE,
        "installed_tooling": BASELINE,
        "required_checks": {"scope": "success", "quality": "success"},
        "source_clean": True,
        "actor_paths_ok": True,
        "rollback_ready": True,
        "release_lock_available": True,
        "nonce_unused": True,
    }


def test_gate_accepts_exact_owner_approved_release():
    assert gate.verify_request(**valid()) == (TARGET, BASELINE, NONCE)


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ({"approval_actor": "someone-else"}, "OWNER_APPROVAL_INVALID"),
        ({"approval_unedited": False}, "OWNER_APPROVAL_INVALID"),
        ({"remote_main": "c" * 40}, "REMOTE_MAIN_MISMATCH"),
        ({"source_head": "not-a-sha"}, "SOURCE_HEAD_INVALID"),
        ({"source_fast_forward_ok": False}, "SOURCE_NOT_FAST_FORWARD"),
        ({"installed_runtime": "c" * 40}, "BASELINE_MISMATCH"),
        ({"installed_tooling": "c" * 40}, "BASELINE_MISMATCH"),
        ({"required_checks": {"scope": "failure", "quality": "success"}}, "SCOPE_NOT_PASS"),
        ({"required_checks": {"scope": "success"}}, "QUALITY_NOT_PASS"),
        ({"source_clean": False}, "SOURCE_DIRTY"),
        ({"actor_paths_ok": False}, "ACTOR_PATH_DENIED"),
        ({"rollback_ready": False}, "ROLLBACK_NOT_READY"),
        ({"release_lock_available": False}, "RELEASE_LOCKED"),
        ({"nonce_unused": False}, "REQUEST_REPLAY"),
    ],
)
def test_gate_rejects_invalid_external_evidence(mutation, expected):
    params = valid()
    params.update(mutation)
    with pytest.raises(gate.ReleaseDenied, match=expected):
        gate.verify_request(**params)


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("target_commit", "main", "RELEASE_SHA_INVALID"),
        ("expected_baseline", "main", "RELEASE_SHA_INVALID"),
        ("nonce", "short", "NONCE_INVALID"),
        ("repository", "other/repo", "REQUEST_SCOPE_INVALID"),
        ("purpose", "OWNER_ARM", "REQUEST_SCOPE_INVALID"),
        ("expires_at", int(NOW.timestamp()) - 1, "REQUEST_NOT_CURRENT"),
        ("expires_at", int(CREATED.timestamp()) + 901, "REQUEST_TTL_TOO_LONG"),
    ],
)
def test_gate_rejects_disallowed_request_fields(field, value, expected):
    params = valid()
    params["request"][field] = value
    with pytest.raises(gate.ReleaseDenied, match=expected):
        gate.verify_request(**params)


def test_gate_accepts_source_already_synced_to_target():
    params = valid()
    params["source_head"] = TARGET
    assert gate.verify_request(**params) == (TARGET, BASELINE, NONCE)


def test_gate_accepts_clean_intermediate_source_with_ancestry_proof():
    params = valid()
    params["source_head"] = "e" * 40
    params["source_fast_forward_ok"] = True
    assert gate.verify_request(**params) == (TARGET, BASELINE, NONCE)


def test_gate_rejects_unexpected_fields():
    params = valid()
    params["request"]["command"] = "bash"
    with pytest.raises(gate.ReleaseDenied, match="REQUEST_FIELDS_INVALID"):
        gate.verify_request(**params)


def test_gate_accepts_dashboard_presentation_release_against_ui_baseline():
    params = valid()
    params["request"]["purpose"] = "DASHBOARD_PRESENTATION_RELEASE"
    params["installed_runtime"] = "c" * 40
    params["installed_tooling"] = "c" * 40
    params["dashboard_ui_commit"] = BASELINE
    assert gate.verify_request(**params) == (TARGET, BASELINE, NONCE)


def test_gate_rejects_dashboard_release_with_wrong_ui_baseline():
    params = valid()
    params["request"]["purpose"] = "DASHBOARD_PRESENTATION_RELEASE"
    params["dashboard_ui_commit"] = "c" * 40
    with pytest.raises(gate.ReleaseDenied, match="DASHBOARD_BASELINE_MISMATCH"):
        gate.verify_request(**params)


def test_gate_rejects_unknown_release_purpose():
    params = valid()
    params["request"]["purpose"] = "ARBITRARY_SHELL_RELEASE"
    with pytest.raises(gate.ReleaseDenied, match="REQUEST_SCOPE_INVALID"):
        gate.verify_request(**params)


def test_exact_native_cutover_requires_separate_owner_approved_purpose() -> None:
    params = valid()
    params["request"]["purpose"] = "NATIVE_MARKET_SOURCE_CODE_CUTOVER_RELEASE"
    assert gate.verify_request(**params) == (TARGET, BASELINE, NONCE)
    params["installed_runtime"] = "f" * 40
    with pytest.raises(gate.ReleaseDenied, match="BASELINE_MISMATCH"):
        gate.verify_request(**params)


def test_native_cutover_purpose_does_not_accept_dashboard_only_baseline() -> None:
    params = valid()
    params["request"]["purpose"] = "NATIVE_MARKET_SOURCE_CODE_CUTOVER_RELEASE"
    params["installed_runtime"] = "f" * 40
    params["dashboard_ui_commit"] = BASELINE
    with pytest.raises(gate.ReleaseDenied, match="BASELINE_MISMATCH"):
        gate.verify_request(**params)


def test_management_release_without_duplicate_owner_comment():
    params = dict(
        purpose=gate.FULL_PURPOSE, target=TARGET, expected_baseline=BASELINE,
        remote_main=TARGET, source_head=TARGET, source_fast_forward_ok=True,
        installed_runtime=BASELINE, installed_tooling=BASELINE,
        dashboard_ui_commit=None,
        required_checks={"scope": "success", "quality": "success"},
        source_clean=True, actor_paths_ok=True, rollback_ready=True,
        release_lock_available=True, native_code_changed=False,
    )
    assert gate.verify_management_release(**params) == (TARGET, BASELINE)
    for key, bad, reason in (
        ("required_checks", {"scope": "failure", "quality": "success"}, "SCOPE_NOT_PASS"),
        ("source_clean", False, "SOURCE_DIRTY"),
        ("rollback_ready", False, "ROLLBACK_NOT_READY"),
        ("release_lock_available", False, "RELEASE_LOCKED"),
        ("source_head", BASELINE, "SOURCE_NOT_EXACT_SYNCED_MAIN"),
    ):
        changed = {**params, key: bad}
        with pytest.raises(gate.ReleaseDenied, match=reason):
            gate.verify_management_release(**changed)


def test_management_native_cutover_requires_exact_explicit_delta_scope():
    params = dict(
        purpose=gate.NATIVE_CUTOVER_PURPOSE, target=TARGET,
        expected_baseline=BASELINE, remote_main=TARGET, source_head=TARGET,
        source_fast_forward_ok=True, installed_runtime=BASELINE,
        installed_tooling=BASELINE, dashboard_ui_commit=None,
        required_checks={"scope": "success", "quality": "success"},
        source_clean=True, actor_paths_ok=True, rollback_ready=True,
        release_lock_available=True, native_code_changed=True,
    )
    assert gate.verify_management_release(**params) == (TARGET, BASELINE)
    params["native_code_changed"] = False
    with pytest.raises(gate.ReleaseDenied, match="NATIVE_CUTOVER_SCOPE_MISMATCH"):
        gate.verify_management_release(**params)
    params["purpose"] = gate.FULL_PURPOSE
    params["native_code_changed"] = True
    with pytest.raises(gate.ReleaseDenied, match="NATIVE_CUTOVER_SCOPE_MISMATCH"):
        gate.verify_management_release(**params)


def test_native_cutover_purpose_accepts_only_exact_offline_p90_profile() -> None:
    """Execute the real classifier body with inert Git/systemd substitutes.

    This is a pure unit test: it never calls the host controller or systemctl.
    """
    controller_path = (
        Path(__file__).resolve().parents[1]
        / "operations/infrastructure/cripta-release-controller"
    )
    src = controller_path.read_text(encoding="utf-8")
    module = ast.parse(src)
    node = next(
        x for x in module.body if isinstance(x, ast.FunctionDef)
        and x.name == "_select_scoped_purpose"
    )
    compiled = compile(
        ast.Module(body=[node], type_ignores=[]),
        str(controller_path), "exec",
    )
    baseline, target = "a" * 40, "b" * 40

    class FakePath:
        def __init__(self, _path: str, status: dict):
            self.status = status

        def read_text(self, **_kwargs):
            return json.dumps(self.status)

    class Denied(Exception):
        pass

    unit = (
        "Environment=CRIPTA_SOURCE_PROFILE=P90_MINIMAL\n"
        "Environment=CRIPTA_R11_MAYAK_ANCHORS=0\n"
        "Environment=CRIPTA_R11_OPTIONAL_ORIGINAL_FRAMES=0"
    )
    cases = (
        # state, pid, status, profile, expected
        ("inactive", "0", {"state": "STOPPED", "source_commit": baseline,
                            "session": ""}, unit, True, True),
        ("inactive", "0", {"state": "STOPPED", "source_commit": "c" * 40,
                            "session": ""}, unit, True, True),
        ("inactive", "0", {"state": "STOPPED", "source_commit": "d" * 40,
                            "session": ""}, unit, False, False),
        ("inactive", "3", {"state": "STOPPED", "source_commit": baseline,
                            "session": ""}, unit, False, True),
        ("inactive", "0", {"state": "GAP", "source_commit": baseline,
                            "session": ""}, unit, False, True),
        ("inactive", "0", {"state": "STOPPED", "source_commit": baseline,
                            "session": ""},
         "Environment=CRIPTA_SOURCE_PROFILE=R11_SEVEN", False, True),
        ("active", "1234", {"state": "ACTIVE", "source_commit": baseline,
                            "session": "1" * 32},
         "Environment=CRIPTA_SOURCE_PROFILE=R11_SEVEN", True, True),
    )
    for service_state, service_pid, status, profile, accepted, abi_matches in cases:
        def fake_git(*args, _profile=profile, _status=status,
                     _matches=abi_matches):
            if args[0] == "show":
                return _profile
            if args[0] in ("cat-file", "merge-base"):
                return ""
            if args[:2] == ("diff", "--name-only"):
                if args[2:4] == (_status["source_commit"], baseline):
                    return "" if _matches else "operations/monitoring/native_public_trade_source.py"
                return "operations/monitoring/public_market_source_union_capture.py"
            raise AssertionError(args)

        def fake_run(args, _state=service_state, _pid=service_pid):
            if "ActiveState" in args:
                return _state
            if "MainPID" in args:
                return _pid
            raise AssertionError(args)

        globs = {
            "json": json,
            "re": re,
            "SHA": re.compile(r"^[0-9a-f]{40}$"),
            "ControllerError": Denied,
            "Path": lambda path, _status=status: FakePath(path, _status),
            "_git": fake_git, "_run": fake_run,
            "PRODUCER_ABI_PATHS": ("operations/monitoring/public_market_source_union_capture.py",),
            "NATIVE_CUTOVER_PURPOSE": "NATIVE",
            "DASHBOARD_PURPOSE": "DASH",
            "FULL_PURPOSE": "FULL",
        }
        exec(compiled, globs)
        if accepted:
            assert globs["_select_scoped_purpose"](
                target=target, runtime_baseline=baseline,
                dashboard_baseline=None,
            ) == ("NATIVE", True)
        else:
            with pytest.raises(Denied, match="NATIVE_SOURCE_BASELINE_NOT_PROVEN"):
                globs["_select_scoped_purpose"](
                    target=target, runtime_baseline=baseline,
                    dashboard_baseline=None,
                )


def test_verified_release_installer_parses_with_linux_bash() -> None:
    """Offline P90 producer lineage changes cannot break Bash parsing."""
    if sys.platform != "linux":
        pytest.skip("Linux-only Bash contract; Windows may resolve WSL stub")
    bash = shutil.which("bash")
    assert bash is not None, "Linux Bash required for release installer contract"
    installer = (
        Path(__file__).resolve().parents[1]
        / "operations/infrastructure/install_verified_release.sh"
    )
    result = subprocess.run(
        [bash, "-n", str(installer)],
        check=False, text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr


def test_typed_job_submission_preserves_exact_bytes_and_digest():
    import base64
    import hashlib

    raw = b'{"artifacts":["' + b"a"*64 + b'"],"purpose":"PREINITIAL_PARITY","schema_version":1}'
    token = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    assert gate.decode_job_submission(token) == (raw, hashlib.sha256(raw).hexdigest())
    envelope = gate._job_envelope(token, 100, "boot")
    assert gate._job_decode_envelope(envelope, 101, "boot") == gate.decode_job_submission(token)
    for now, boot in ((99, "boot"), (gate._JOB_TTL_NS + 101, "boot"), (101, "other")):
        with pytest.raises(gate.ReleaseDenied, match="STALE"):
            gate._job_decode_envelope(envelope, now, boot)
    row = json.loads(envelope)
    row["sha256"] = "b" * 64
    with pytest.raises(gate.ReleaseDenied, match="DIGEST"):
        gate._job_decode_envelope(json.dumps(row).encode(), 101, "boot")


@pytest.mark.parametrize("raw", [
    b'{"schema_version":1,"purpose":"OWNER_ARM","artifacts":[]}',
    b'{"schema_version":1,"purpose":"DEPLOY_COMPONENTS","artifacts":["../path"]}',
    b'{"schema_version":1,"schema_version":1,"purpose":"DEPLOY_COMPONENTS","artifacts":[]}',
    b'{"schema_version":1,"purpose":"DEPLOY_COMPONENTS","artifacts":[],"command":"sh"}',
    b"x" * 4097,
])
def test_typed_job_submission_rejects_unbounded_or_arbitrary_command(raw):
    import base64

    with pytest.raises(gate.ReleaseDenied):
        gate.decode_job_submission(base64.urlsafe_b64encode(raw).decode().rstrip("="))


@pytest.mark.parametrize("token", ["", "a;id", "../path", "Zg==", "Zh", "-n", "a" * 5463])
def test_typed_job_submission_rejects_noncanonical_or_injection(token):
    with pytest.raises(gate.ReleaseDenied):
        gate.decode_job_submission(token)


def test_noncanonical_intent_cannot_generate_another_job_identity():
    import base64

    raw = b'{ "schema_version":1,"purpose":"DEPLOY_COMPONENTS","artifacts":["' + b"a"*64 + b'"]}'
    with pytest.raises(gate.ReleaseDenied, match="CANONICAL_INTENT"):
        gate.decode_job_submission(base64.urlsafe_b64encode(raw).decode().rstrip("="))


def test_job_handoff_uses_one_locked_claim_and_never_replays(tmp_path, monkeypatch):
    import base64
    import fcntl
    import os
    import stat

    # Substitute only fixture ownership; actual descriptor open/read/rename,
    # flock and durable namespace checks are exercised without root.
    monkeypatch.setattr(gate, "_job_root",
                        lambda root: os.open(root, os.O_RDONLY | os.O_DIRECTORY))
    def fixture_file(fd):
        info = os.fstat(fd)
        assert stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
        assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
        return info
    monkeypatch.setattr(gate, "_job_file", fixture_file)
    monkeypatch.setattr(gate, "_job_boot_id", lambda: "boot")
    monkeypatch.setattr(gate.time, "monotonic_ns", lambda: 101)
    raw = b'{"artifacts":["' + b"a"*64 + b'"],"purpose":"DEPLOY_COMPONENTS","schema_version":1}'
    token = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    data = gate._job_envelope(token, 100, "boot")
    (tmp_path / "used").mkdir(mode=0o700)
    assert gate.take_job_submission(tmp_path) is None
    parent = gate._job_root(tmp_path)
    try:
        fd = os.open(gate._JOB_LOCK, os.O_CREAT | os.O_RDWR, 0o600, dir_fd=parent)
        try:
            gate._job_write(parent, gate._JOB_PENDING, data)
            with pytest.raises(gate.ReleaseDenied, match="NOT_AUTHENTICATED"):
                gate.take_job_submission(tmp_path)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            request, key = gate.take_job_submission(tmp_path)
            assert request == raw
            assert not (tmp_path / gate._JOB_PENDING).exists()
            assert (tmp_path / gate._JOB_CLAIMED).read_bytes() == data
            with pytest.raises(gate.ReleaseDenied, match="RECONCILE"):
                gate.take_job_submission(tmp_path)
            with pytest.raises(gate.ReleaseDenied, match="DIGEST"):
                gate.finish_job_submission(tmp_path, "b"*64, "COMPLETE")
            with pytest.raises(gate.ReleaseDenied, match="TERMINAL"):
                gate.finish_job_submission(tmp_path, key, "RUNNING")
            gate.finish_job_submission(tmp_path, key, "COMPLETE")
            assert gate._job_terminal(tmp_path, key) == "COMPLETE"
            assert gate.take_job_submission(tmp_path) is None
            unrelated = tmp_path / "unrelated"
            unrelated.write_bytes(data)
            (tmp_path / gate._JOB_PENDING).symlink_to(unrelated)
            with pytest.raises(OSError):
                gate.take_job_submission(tmp_path)
            assert unrelated.read_bytes() == data
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def test_resume_handoff_requires_fresh_authorization_for_exact_claim(tmp_path, monkeypatch):
    import base64
    import fcntl
    import os

    monkeypatch.setattr(gate, "_job_root",
                        lambda root: os.open(root, os.O_RDONLY | os.O_DIRECTORY))
    monkeypatch.setattr(gate, "_job_file", os.fstat)
    monkeypatch.setattr(gate, "_job_boot_id", lambda: "boot")
    monkeypatch.setattr(gate.time, "monotonic_ns", lambda: 101)
    raw = b'{"artifacts":["' + b"a"*64 + b'"],"purpose":"DEPLOY_COMPONENTS","schema_version":1}'
    token = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    data = gate._job_envelope(token, 100, "boot")
    parent = gate._job_root(tmp_path)
    try:
        fd = os.open(gate._JOB_LOCK, os.O_CREAT | os.O_RDWR, 0o600, dir_fd=parent)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            gate._job_write(parent, gate._JOB_PENDING, data)
            request, key = gate.take_job_submission(tmp_path)
            assert request == raw
            with pytest.raises(gate.ReleaseDenied, match="RECONCILE"):
                gate.take_job_submission(tmp_path)
            gate._job_write(parent, gate._JOB_RESUME, data)
            assert gate.take_job_submission(tmp_path) == (raw, key, True)
            assert (tmp_path / gate._JOB_CLAIMED).read_bytes() == data
            with pytest.raises(gate.ReleaseDenied, match="RECONCILE"):
                gate.take_job_submission(tmp_path)
            other = base64.urlsafe_b64encode(raw.replace(b"a"*64, b"b"*64)).decode().rstrip("=")
            gate._job_write(parent, gate._JOB_RESUME, gate._job_envelope(other, 101, "boot"))
            with pytest.raises(gate.ReleaseDenied, match="RESUME_IDENTITY"):
                gate.take_job_submission(tmp_path)
            assert (tmp_path / gate._JOB_CLAIMED).read_bytes() == data
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def test_plan_terminal_status_is_distinct_from_runtime_completion(tmp_path, monkeypatch):
    import base64
    import os

    monkeypatch.setattr(gate, "_job_root",
                        lambda root: os.open(root, os.O_RDONLY | os.O_DIRECTORY))
    monkeypatch.setattr(gate, "_job_file", os.fstat)
    (tmp_path / "used").mkdir(mode=0o700)
    raw = (b'{"artifacts":["' + b"a"*64 + b'","' + b"b"*64
           + b'"],"purpose":"PLAN_PREINITIAL_PARITY","schema_version":1}')
    token = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    _, key = gate.decode_job_submission(token)
    parent = gate._job_root(tmp_path)
    try:
        assert gate.job_transport_status(tmp_path, key) == "NOT_FOUND"
        gate._job_write(parent, gate._JOB_CLAIMED, gate._job_envelope(token, 100, "boot"))
        assert gate.job_transport_status(tmp_path, key) == "HANDOFF_CLAIMED"
        with pytest.raises(gate.ReleaseDenied, match="TERMINAL_SCOPE"):
            gate.finish_job_submission(tmp_path, key, "COMPLETE")
        gate.finish_job_submission(tmp_path, key, "PLANNED")
        assert gate.job_transport_status(tmp_path, key) == "PLANNED"
    finally:
        os.close(parent)

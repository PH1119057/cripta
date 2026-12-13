"""Pure fail-closed Release Controller request verifier (Issue #288).

Authentication evidence is supplied from GitHub's immutable comment metadata.
This module performs no network or filesystem mutation.
"""
import base64
import binascii
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from datetime import UTC, datetime

OWNER_LOGIN = "PH1119057"
REPOSITORY = "PH1119057/cripta"
FULL_PURPOSE = "EXACT_VERIFIED_SOURCE_RELEASE"
DASHBOARD_PURPOSE = "DASHBOARD_PRESENTATION_RELEASE"
# Explicit separate approval, never a fallback from an ordinary release.
NATIVE_CUTOVER_PURPOSE = "NATIVE_MARKET_SOURCE_CODE_CUTOVER_RELEASE"
PURPOSES = {FULL_PURPOSE, DASHBOARD_PURPOSE, NATIVE_CUTOVER_PURPOSE}
FIELDS = {
    "repository",
    "purpose",
    "target_commit",
    "expected_baseline",
    "nonce",
    "expires_at",
}
SHA = re.compile(r"[0-9a-f]{40}\Z")
NONCE = re.compile(r"[A-Za-z0-9_-]{24,128}\Z")
MAX_APPROVAL_TTL_SECONDS = 15 * 60


class ReleaseDenied(ValueError):
    """Explicit fail-closed release rejection."""


def verify_request(
    *,
    request,
    approval_actor,
    approval_created_at,
    approval_unedited,
    now,
    remote_main,
    source_head,
    source_fast_forward_ok,
    installed_runtime,
    installed_tooling,
    required_checks,
    source_clean,
    actor_paths_ok,
    rollback_ready,
    release_lock_available,
    nonce_unused,
    dashboard_ui_commit=None,
):
    """Validate independently collected facts and return exact release identity."""
    if not isinstance(request, dict) or set(request) != FIELDS:
        raise ReleaseDenied("REQUEST_FIELDS_INVALID")
    if approval_actor != OWNER_LOGIN or approval_unedited is not True:
        raise ReleaseDenied("OWNER_APPROVAL_INVALID")
    if not isinstance(approval_created_at, datetime) or approval_created_at.tzinfo is None:
        raise ReleaseDenied("APPROVAL_TIME_INVALID")
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ReleaseDenied("NOW_INVALID")

    purpose = request["purpose"]
    if request["repository"] != REPOSITORY or purpose not in PURPOSES:
        raise ReleaseDenied("REQUEST_SCOPE_INVALID")
    target = request["target_commit"]
    baseline = request["expected_baseline"]
    nonce = request["nonce"]
    expires = request["expires_at"]
    if any(not isinstance(value, str) or not SHA.fullmatch(value) for value in (target, baseline)):
        raise ReleaseDenied("RELEASE_SHA_INVALID")
    if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
        raise ReleaseDenied("NONCE_INVALID")
    if type(expires) is not int:
        raise ReleaseDenied("REQUEST_TIME_INVALID")

    created_ts = int(approval_created_at.astimezone(UTC).timestamp())
    now_ts = int(now.astimezone(UTC).timestamp())
    if created_ts > now_ts + 30:
        raise ReleaseDenied("APPROVAL_FROM_FUTURE")
    if expires <= now_ts or expires <= created_ts:
        raise ReleaseDenied("REQUEST_NOT_CURRENT")
    if expires - created_ts > MAX_APPROVAL_TTL_SECONDS:
        raise ReleaseDenied("REQUEST_TTL_TOO_LONG")

    if remote_main != target:
        raise ReleaseDenied("REMOTE_MAIN_MISMATCH")
    if not isinstance(source_head, str) or not SHA.fullmatch(source_head):
        raise ReleaseDenied("SOURCE_HEAD_INVALID")
    if source_fast_forward_ok is not True:
        raise ReleaseDenied("SOURCE_NOT_FAST_FORWARD")
    if purpose in {FULL_PURPOSE, NATIVE_CUTOVER_PURPOSE}:
        if installed_runtime != baseline or installed_tooling != baseline:
            raise ReleaseDenied("BASELINE_MISMATCH")
    elif dashboard_ui_commit != baseline:
        raise ReleaseDenied("DASHBOARD_BASELINE_MISMATCH")

    if not isinstance(required_checks, dict):
        raise ReleaseDenied("CI_EVIDENCE_INVALID")
    if required_checks.get("scope") != "success":
        raise ReleaseDenied("SCOPE_NOT_PASS")
    if required_checks.get("quality") != "success":
        raise ReleaseDenied("QUALITY_NOT_PASS")
    if any(status != "success" for status in required_checks.values()):
        raise ReleaseDenied("REQUIRED_CI_NOT_PASS")

    for passed, label in (
        (source_clean, "SOURCE_DIRTY"),
        (actor_paths_ok, "ACTOR_PATH_DENIED"),
        (rollback_ready, "ROLLBACK_NOT_READY"),
        (release_lock_available, "RELEASE_LOCKED"),
        (nonce_unused, "REQUEST_REPLAY"),
    ):
        if passed is not True:
            raise ReleaseDenied(label)
    return target, baseline, nonce


def verify_management_release(
    *, purpose, target, expected_baseline, remote_main, source_head,
    source_fast_forward_ok, installed_runtime, installed_tooling,
    dashboard_ui_commit, required_checks, source_clean, actor_paths_ok,
    rollback_ready, release_lock_available, native_code_changed,
):
    """Exact verified Git-first maintenance deployment, no owner-comment gate.

    The authenticated management-plane service invocation is the trigger.
    This verifier has no API for granting financial LIVE/OWNER ARM rights.
    """
    if purpose not in PURPOSES:
        raise ReleaseDenied("RELEASE_SCOPE_INVALID")
    if (
        any(not isinstance(x, str) or SHA.fullmatch(x) is None
            for x in (target, expected_baseline, remote_main, source_head))
        or target != remote_main
    ):
        raise ReleaseDenied("REMOTE_MAIN_MISMATCH")
    if source_fast_forward_ok is not True or source_head != target:
        raise ReleaseDenied("SOURCE_NOT_EXACT_SYNCED_MAIN")
    if purpose == DASHBOARD_PURPOSE:
        if dashboard_ui_commit != expected_baseline or native_code_changed:
            raise ReleaseDenied("DASHBOARD_BASELINE_OR_SCOPE_MISMATCH")
    elif (
        installed_runtime != expected_baseline
        or installed_tooling != expected_baseline
    ):
        raise ReleaseDenied("BASELINE_MISMATCH")
    if native_code_changed is not (purpose == NATIVE_CUTOVER_PURPOSE):
        raise ReleaseDenied("NATIVE_CUTOVER_SCOPE_MISMATCH")
    if purpose != DASHBOARD_PURPOSE and target == expected_baseline:
        raise ReleaseDenied("NO_RUNTIME_RELEASE_DELTA")
    if not isinstance(required_checks, dict):
        raise ReleaseDenied("CI_EVIDENCE_INVALID")
    if required_checks.get("scope") != "success":
        raise ReleaseDenied("SCOPE_NOT_PASS")
    if required_checks.get("quality") != "success":
        raise ReleaseDenied("QUALITY_NOT_PASS")
    if any(value != "success" for value in required_checks.values()):
        raise ReleaseDenied("REQUIRED_CI_NOT_PASS")
    for value, reason in (
        (source_clean, "SOURCE_DIRTY"),
        (actor_paths_ok, "ACTOR_PATH_DENIED"),
        (rollback_ready, "ROLLBACK_NOT_READY"),
        (release_lock_available, "RELEASE_LOCKED"),
    ):
        if value is not True:
            raise ReleaseDenied(reason)
    return target, expected_baseline


# The fixed submit port is part of the installed, reviewed management closure.
# The permission to invoke it belongs to the independently installed typed
# capability. Merely knowing a digest or writing an inbox is NOT authority.
_JOB_STATE = Path("/var/lib/cripta/release-controller")
_JOB_GATE = Path("/usr/local/libexec/cripta-release-controller/release_controller_gate.py")
_JOB_UNIT = "cripta-release-controller.service"
_JOB_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
_JOB_PENDING = "job-invocation.pending.json"
_JOB_CLAIMED = "job-invocation.claimed.json"
_JOB_RESUME = "job-resume.pending.json"
_JOB_LOCK = "job-submission.lock"
_JOB_MAX = 4096
_JOB_TTL_NS = 120 * 1_000_000_000
_JOB_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_JOB_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,5462}\Z")


def _job_need(condition, reason):
    if not condition:
        raise ReleaseDenied(reason)


def _job_unique(pairs):
    row = {}
    for key, value in pairs:
        _job_need(key not in row, "JOB_SUBMISSION_DUPLICATE_FIELD")
        row[key] = value
    return row


def decode_job_submission(token):
    """Closed argv schema, canonical base64url, exact bytes (not a path)."""
    _job_need(isinstance(token, str) and _JOB_TOKEN.fullmatch(token) is not None,
              "JOB_SUBMISSION_TOKEN")
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=_job_unique)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise ReleaseDenied("JOB_SUBMISSION_FORMAT") from exc
    _job_need(0 < len(raw) <= _JOB_MAX
              and base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") == token,
              "JOB_SUBMISSION_BOUNDS")
    _job_need(isinstance(row, dict) and set(row) == {"schema_version", "purpose", "artifacts"}
              and type(row["schema_version"]) is int and row["schema_version"] == 1
              and row["purpose"] in ("PREPARE_COMPONENTS", "DEPLOY_COMPONENTS",
                                     "PREINITIAL_PARITY", "PLAN_PREINITIAL_PARITY")
              and isinstance(row["artifacts"], list) and 0 < len(row["artifacts"]) <= 23
              and all(isinstance(ref, str) and _JOB_DIGEST.fullmatch(ref)
                      for ref in row["artifacts"])
              and len(set(row["artifacts"])) == len(row["artifacts"]), "JOB_SUBMISSION_FIELDS")
    _job_need(raw == json.dumps(row, sort_keys=True, separators=(",", ":"),
                                ensure_ascii=True, allow_nan=False).encode("ascii"),
              "JOB_SUBMISSION_CANONICAL_INTENT")
    return raw, hashlib.sha256(raw).hexdigest()


def _job_root(root):
    info = root.lstat()
    _job_need(root.resolve() == root and stat.S_ISDIR(info.st_mode)
              and info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
              "JOB_SUBMISSION_STATE_ROOT")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        actual = os.fstat(fd)
        _job_need((actual.st_dev, actual.st_ino, actual.st_mode, actual.st_uid, actual.st_gid)
                  == (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid),
                  "JOB_SUBMISSION_STATE_ROOT_DRIFT")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _job_exists(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _job_file(fd):
    info = os.fstat(fd)
    _job_need(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
              and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
              "JOB_SUBMISSION_FILE")
    return info


def _job_read(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    try:
        before = _job_file(fd)
        _job_need(0 < before.st_size <= 8192, "JOB_SUBMISSION_ENVELOPE_BOUNDS")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(8193)
        after = _job_file(fd)
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        def identity(info):
            return (info.st_dev, info.st_ino, info.st_size, info.st_mode, info.st_uid,
                    info.st_gid, info.st_nlink, info.st_mtime_ns, info.st_ctime_ns)
        _job_need(len(raw) == before.st_size and identity(before) == identity(after)
                  and identity(before) == identity(current), "JOB_SUBMISSION_FILE_DRIFT")
        return raw
    finally:
        os.close(fd)


def _job_write(parent, name, raw):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                 0o600, dir_fd=parent)
    try:
        _job_file(fd)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(fd)
        os.fsync(parent)
    finally:
        os.close(fd)


def _job_boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def _job_envelope(token, now_ns, boot):
    _, key = decode_job_submission(token)
    return json.dumps({"schema_version": 1, "token": token, "sha256": key,
                       "submitted_ns": now_ns, "boot_id": boot},
                      sort_keys=True, separators=(",", ":")).encode("ascii")


def _job_decode_envelope(envelope, now_ns, boot):
    row = json.loads(envelope, object_pairs_hook=_job_unique)
    _job_need(isinstance(row, dict) and set(row) == {
        "schema_version", "token", "sha256", "submitted_ns", "boot_id",
    } and type(row["schema_version"]) is int and row["schema_version"] == 1
              and type(row["submitted_ns"]) is int
              and 0 <= now_ns - row["submitted_ns"] <= _JOB_TTL_NS
              and bool(boot) and row["boot_id"] == boot, "JOB_SUBMISSION_STALE")
    raw, key = decode_job_submission(row["token"])
    _job_need(row["sha256"] == key, "JOB_SUBMISSION_DIGEST")
    return raw, key



def _job_terminal(root, key):
    _job_need(isinstance(key, str) and _JOB_DIGEST.fullmatch(key), "JOB_SUBMISSION_DIGEST")
    parent = _job_root(root / "used")
    try:
        name = "job-terminal-" + key + ".json"
        if not _job_exists(parent, name):
            return None
        row = json.loads(_job_read(parent, name), object_pairs_hook=_job_unique)
        _job_need(isinstance(row, dict) and set(row) == {"schema_version", "job_id", "status"}
                  and type(row["schema_version"]) is int and row["schema_version"] == 1
                  and row["job_id"] == key
                  and row["status"] in ("COMPLETE", "ROLLED_BACK", "STOPPED", "PLANNED"),
                  "JOB_SUBMISSION_TERMINAL_DRIFT")
        return row["status"]
    finally:
        os.close(parent)


def _job_claim_identity(parent):
    data = _job_read(parent, _JOB_CLAIMED)
    row = json.loads(data, object_pairs_hook=_job_unique)
    _job_need(isinstance(row, dict) and set(row) == {
        "schema_version", "token", "sha256", "submitted_ns", "boot_id",
    } and type(row["schema_version"]) is int and row["schema_version"] == 1,
              "JOB_SUBMISSION_CLAIM_DRIFT")
    raw, key = decode_job_submission(row["token"])
    _job_need(row["sha256"] == key, "JOB_SUBMISSION_DIGEST")
    return data, raw, key


def job_transport_status(root, key):
    """Read-only protected transport status, not a runtime liveness proof."""
    _job_need(isinstance(key, str) and _JOB_DIGEST.fullmatch(key), "JOB_SUBMISSION_DIGEST")
    parent = _job_root(root)
    try:
        terminal = _job_terminal(root, key)
        if terminal is not None:
            return terminal
        for name, status in ((_JOB_CLAIMED, "HANDOFF_CLAIMED"),
                             (_JOB_PENDING, "PENDING"), (_JOB_RESUME, "RESUME_PENDING")):
            if _job_exists(parent, name):
                row = json.loads(_job_read(parent, name), object_pairs_hook=_job_unique)
                _, actual = decode_job_submission(row["token"])
                _job_need(row["sha256"] == actual, "JOB_SUBMISSION_DIGEST")
                if actual == key:
                    return status
        return "NOT_FOUND"
    finally:
        os.close(parent)


def _submit_job(token, *, resume=False):
    """One authorized fixed command stages exact bytes and starts the same unit.

    This code is not an installed SentinelX capability or a general root shell.
    An uncertain start leaves a protected marker; it must be reconciled, not
    automatically reissued or removed. The root wrapper holds the invocation
    lock until the service durably claims it, not throughout the long job.
    A handoff receipt is not release admission or runtime acceptance.
    """
    _job_need(os.geteuid() == 0 and Path(__file__).resolve() == _JOB_GATE,
              "JOB_SUBMISSION_ACTOR")
    _, key = decode_job_submission(token)
    data = _job_envelope(token, time.monotonic_ns(), _job_boot_id())
    parent = _job_root(_JOB_STATE)
    try:
        fd = os.open(_JOB_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=parent)
        try:
            _job_file(fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _job_need(not _job_exists(parent, _JOB_PENDING)
                      and not _job_exists(parent, _JOB_RESUME), "JOB_SUBMISSION_RECONCILE")
            claimed_exists = _job_exists(parent, _JOB_CLAIMED)
            _job_need(claimed_exists == resume, "JOB_SUBMISSION_RECONCILE")
            prior = None
            if resume:
                prior, _, old_key = _job_claim_identity(parent)
                _job_need(old_key == key, "JOB_SUBMISSION_RESUME_IDENTITY")
            terminal = _job_terminal(_JOB_STATE, key)
            if terminal is not None and not resume:
                print("RELEASE_JOB_SUBMISSION=ALREADY_TERMINAL status=" + terminal
                      + " job_id=" + key, flush=True)
                return 0 if terminal in ("COMPLETE", "PLANNED") else 20
            check = subprocess.run(
                ["/usr/bin/systemctl", "show", _JOB_UNIT, "-p", "ActiveState",
                 "-p", "MainPID", "-p", "Job", "-p", "SubState"],
                env=_JOB_ENV, capture_output=True, text=True, timeout=15, check=True,
            )
            fields = dict(line.split("=", 1) for line in check.stdout.splitlines() if "=" in line)
            _job_need(set(fields) == {"ActiveState", "MainPID", "Job", "SubState"}
                      and fields["MainPID"] == "0" and fields["Job"] in ("", "0")
                      and (fields["ActiveState"], fields["SubState"]) in (
                          ("inactive", "dead"), ("failed", "failed"),
                      ), "JOB_SUBMISSION_UNIT_BUSY")
            pending = _JOB_RESUME if resume else _JOB_PENDING
            _job_write(parent, pending, data)
            result = subprocess.run(
                ["/usr/bin/systemctl", "start", "--no-block", _JOB_UNIT], env=_JOB_ENV,
                timeout=15, check=False,
            )
            _job_need(result.returncode == 0, "JOB_SUBMISSION_START_OUTCOME_UNPROVEN")
            # The unit owns the long operation. Do not bind its lifetime to
            # the SentinelX command timeout or claim it completed on queueing.
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if not _job_exists(parent, pending):
                    terminal = _job_terminal(_JOB_STATE, key)
                    if terminal is not None:
                        print("RELEASE_JOB_SUBMISSION=TERMINAL status=" + terminal
                              + " job_id=" + key, flush=True)
                        return 0 if terminal in ("COMPLETE", "PLANNED") else 20
                    try:
                        claimed = _job_read(parent, _JOB_CLAIMED)
                    except FileNotFoundError:
                        # Terminal publication precedes unlink; re-read.
                        continue
                    _job_need(claimed == (prior if resume else data),
                              "JOB_SUBMISSION_CLAIM_DRIFT")
                    print("RELEASE_JOB_SUBMISSION=HANDOFF_CLAIMED job_id=" + key,
                          flush=True)
                    return 0
                time.sleep(0.25)
            raise ReleaseDenied("JOB_SUBMISSION_OUTCOME_UNPROVEN")
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def take_job_submission(root):
    """Fixed no-argument service: consume a currently authorized handoff only.

    A stale, already claimed, or malformed marker blocks legacy dispatch.
    The durable claimed marker remains until independently terminal job proof.
    """
    parent = _job_root(root)
    try:
        claimed = _job_exists(parent, _JOB_CLAIMED)
        resume = _job_exists(parent, _JOB_RESUME)
        pending = _job_exists(parent, _JOB_PENDING)
        _job_need(claimed == resume and not (pending and resume),
                  "JOB_SUBMISSION_RECONCILE")
        if not pending and not resume:
            return None
        fd = os.open(_JOB_LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        try:
            _job_file(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise ReleaseDenied("JOB_SUBMISSION_NOT_AUTHENTICATED")
            raw, key = _job_decode_envelope(
                _job_read(parent, _JOB_RESUME if resume else _JOB_PENDING),
                time.monotonic_ns(), _job_boot_id(),
            )
            if resume:
                _, old_raw, old_key = _job_claim_identity(parent)
                _job_need((old_raw, old_key) == (raw, key),
                          "JOB_SUBMISSION_RESUME_IDENTITY")
                # Consume only the new authorization. The original claim
                # stays durable until terminal reconciliation.
                os.unlink(_JOB_RESUME, dir_fd=parent)
                os.fsync(parent)
                return raw, key, True
            _job_need(not _job_exists(parent, _JOB_CLAIMED), "JOB_SUBMISSION_RECONCILE")
            os.rename(_JOB_PENDING, _JOB_CLAIMED, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
            return raw, key
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def finish_job_submission(root, key, status):
    """Durably publish terminal status before releasing the invocation fence."""
    _job_need(status in ("COMPLETE", "ROLLED_BACK", "STOPPED", "PLANNED"), "JOB_SUBMISSION_TERMINAL")
    parent = _job_root(root)
    try:
        _job_need(not _job_exists(parent, _JOB_PENDING)
                  and not _job_exists(parent, _JOB_RESUME), "JOB_SUBMISSION_PENDING_DRIFT")
        row = json.loads(_job_read(parent, _JOB_CLAIMED), object_pairs_hook=_job_unique)
        raw, actual = decode_job_submission(row["token"])
        _job_need(actual == key == row["sha256"], "JOB_SUBMISSION_DIGEST")
        plan_only = json.loads(raw)["purpose"] == "PLAN_PREINITIAL_PARITY"
        _job_need((status == "PLANNED") == plan_only, "JOB_SUBMISSION_TERMINAL_SCOPE")
        used = _job_root(root / "used")
        try:
            name = "job-terminal-" + key + ".json"
            terminal = json.dumps({"schema_version": 1, "job_id": key, "status": status},
                                  sort_keys=True, separators=(",", ":")).encode("ascii")
            if not _job_exists(used, name):
                _job_write(used, name, terminal)
            _job_need(_job_read(used, name) == terminal, "JOB_SUBMISSION_TERMINAL_DRIFT")
        finally:
            os.close(used)
        os.unlink(_JOB_CLAIMED, dir_fd=parent)
        os.fsync(parent)
    finally:
        os.close(parent)


if __name__ == "__main__":
    try:
        _job_need(len(sys.argv) == 3 and sys.argv[1] in ("submit-job", "resume-job", "status-job"),
                  "JOB_SUBMISSION_COMMAND")
        if sys.argv[1] == "status-job":
            _job_need(os.geteuid() == 0 and Path(__file__).resolve() == _JOB_GATE,
                      "JOB_SUBMISSION_ACTOR")
            key = sys.argv[2]
            status = job_transport_status(_JOB_STATE, key)
            print("RELEASE_JOB_TRANSPORT=" + status + " job_id=" + key, flush=True)
            raise SystemExit(0)
        raise SystemExit(_submit_job(sys.argv[2], resume=sys.argv[1] == "resume-job"))
    except (ReleaseDenied, OSError, ValueError, subprocess.SubprocessError) as exc:
        print("RELEASE_JOB_SUBMISSION=BLOCKED reason=" + str(exc)[:240], file=sys.stderr)
        raise SystemExit(20) from None

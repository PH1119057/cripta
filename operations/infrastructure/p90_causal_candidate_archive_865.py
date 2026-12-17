#!/usr/bin/env python3
"""#865: exact Git-archive runtime candidate smoke, NO release/production mutation.

Bounded server rehearsal under Unix cripta on the Data SSD. The official
production installer remains the only owner of /srv/cripta/runtime/releases,
systemd, PostgreSQL production migrations and current symlinks.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

_REPO = Path("/data/cripta/research/worktrees/p90_causal_c2_865_20261119")
_REVIEWED_SOURCE = Path("/srv/cripta/source_checkout")
_DEFAULT_PARENT = Path("/data/cripta/research/testenvs/p90_causal_candidate_865")
_DISPOSABLE_PARENT = Path("/data/cripta/devtest-001/testenvs/p90_causal_candidate_865")
_PARENT = Path(os.environ.get("P90_CANDIDATE_ROOT", str(_DEFAULT_PARENT)))
_RESEARCH_WORKTREES = Path("/data/cripta/research/worktrees")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z_[a-f0-9]{10}$")
_ARCHIVE_MODE = "OFFLINE_GIT_ARCHIVE_VERIFIED_RUNTIME_REHEARSAL"
_RECONSTRUCTED_MODE = "OFFLINE_EXACT_GITHUB_TREE_RECONSTRUCTED_RUNTIME_REHEARSAL"
_FRESH_MODE = "OFFLINE_EXACT_EXISTING_ARCHIVE_FRESH_REHEARSAL"
_FILES = (
    "src", "operations", "config",
    "research/server/backup", "research/server/connectivity",
    "research/server/monitoring", "research/server/control", "pyproject.toml",
    "tests/test_p90_causal_release_preflight_865.py",
    "tests/test_p90_causal_pg16_865.py",
    "tests/test_component_registry_schema.py",
    "tests/postgres_trade_lifecycle_bootstrap.sql",
    ".github/workflows/trade-lifecycle-postgres.yml",
)


class CandidateBlocked(RuntimeError):
    pass


def _unique_json_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def candidate_runner_pythonpath(candidate: Path,
                                reviewed_runner_root: Path | None = None) -> tuple[Path, ...]:
    """Return the one import-root ordering used by runner and regression tests.

    Candidate implementation bytes are first.  The reviewed infrastructure
    directory is next so a historical candidate cannot shadow the reviewed
    rehearsal module, while candidate flat infrastructure modules remain
    importable exactly as they are in the production subprocess.
    """
    roots = [candidate, candidate / "src", candidate / "operations" / "infrastructure"]
    if reviewed_runner_root is not None:
        roots.extend((
            reviewed_runner_root / "operations" / "infrastructure",
            reviewed_runner_root / "src",
            reviewed_runner_root,
        ))
    return tuple(roots)


def _checked(command: list[str], *, timeout: int = 120, env=None):
    completed = subprocess.run(
        command, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, check=False, timeout=timeout,
    )
    if completed.returncode:
        raise CandidateBlocked(
            "CHILD_FAILED:" + Path(command[0]).name
            + ":rc=" + str(completed.returncode)
        )
    return completed.stdout.strip()


def _path_owned(path: Path, *, create: bool = False):
    if path.is_symlink():
        raise CandidateBlocked("SYMLINK_DENIED")
    if create and not path.exists():
        path.mkdir(mode=0o700)
    if not path.is_dir():
        raise CandidateBlocked("EXPECTED_DIRECTORY_MISSING")
    stat = path.stat()
    if stat.st_uid != os.geteuid() or stat.st_mode & 0o077:
        raise CandidateBlocked("EXPECTED_PRIVATE_OWNER_MODE")


def _candidate_root_is_allowed() -> None:
    if _PARENT not in {_DEFAULT_PARENT, _DISPOSABLE_PARENT}:
        raise CandidateBlocked("CANDIDATE_ROOT_NOT_ALLOWLISTED")


def _expected_worktree_head(
    sha: str, reviewed_main: str | None, runner_commit: str | None,
    reviewed_runner_commit: str | None,
) -> str:
    """Select the identity for the actual source tree being executed."""
    # A reviewed rehearsal checkout can be newer than protected main.  Keep
    # its identity separate from the protected-main ancestry identity.
    return runner_commit or reviewed_runner_commit or (
        sha if reviewed_main is None else reviewed_main
    )


def _reviewed_source_root(root: Path | None, reviewed_commit: str) -> Path:
    """Resolve reviewed tooling without allowing candidate/source confusion.

    The installed runner defaults to the protected operational mirror.  A
    pre-merge research rehearsal may use one disposable data-disk worktree,
    but only when its exact reviewed commit and clean, actor-owned identity
    are proven before any candidate bytes are executed.
    """
    if not _SHA.fullmatch(reviewed_commit):
        raise CandidateBlocked("REVIEWED_RUNNER_COMMIT_INVALID")
    selected = _REVIEWED_SOURCE if root is None else root
    if selected.is_symlink() or selected.resolve() != selected or not selected.is_dir():
        raise CandidateBlocked("REVIEWED_SOURCE_ROOT_INVALID")
    info = selected.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise CandidateBlocked("REVIEWED_SOURCE_ROOT_IDENTITY")
    if root is not None and not selected.is_relative_to(_RESEARCH_WORKTREES):
        raise CandidateBlocked("REVIEWED_SOURCE_ROOT_SCOPE")
    head = _checked(["git", "-C", str(selected), "rev-parse", "HEAD"], timeout=20)
    dirty = _checked(
        ["git", "-C", str(selected), "status", "--porcelain=v1"], timeout=20,
    )
    if head != reviewed_commit or dirty:
        raise CandidateBlocked("REVIEWED_SOURCE_ROOT_SHA_OR_CLEAN_MISMATCH")
    return selected


def _archive(candidate: Path, sha: str, repo: Path = _REPO):
    git = subprocess.Popen(
        ["git", "-C", str(repo), "archive", "--format=tar", sha, "--", *_FILES],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        tar = subprocess.run(
            ["tar", "--no-same-owner", "-xf", "-", "-C", str(candidate)],
            stdin=git.stdout, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, check=False, timeout=80,
        )
        if git.stdout:
            git.stdout.close()
        git_err = git.stderr.read() if git.stderr else b""
        git_rc = git.wait(timeout=15)
        if git_rc or tar.returncode:
            raise CandidateBlocked(
                "GIT_ARCHIVE_OR_TAR_FAILED:"
                + str(git_rc) + ":" + str(tar.returncode)
                + ":stderr_bytes=" + str(len(git_err) + len(tar.stderr))
            )
    finally:
        if git.poll() is None:
            git.kill()
            git.wait()


def _verify_archive(candidate: Path, sha: str, repo: Path = _REPO):
    cmd = [
        sys.executable,
        str(repo / "operations/infrastructure/verify_release_candidate_git.py"),
        "--repo", str(repo), "--commit", sha,
        "--candidate", str(candidate), "--label", "runtime",
    ]
    for root in _FILES:
        cmd.extend(("--path", root))
    output = _checked(cmd, timeout=100)
    if "RELEASE_CANDIDATE_GIT_VERIFY=PASS" not in output:
        raise CandidateBlocked("GIT_BLOB_SET_NOT_VERIFIED")
    print(output, flush=True)


def _stop_exact_test_cluster_after_child_timeout() -> str:
    """Stop ONLY the verified isolated test PG16, never production PostgreSQL."""
    import psycopg

    root = Path("/data/cripta/research/testenvs/p90_causal_pg16")
    data = root / "cluster"
    socket = root / "socket"
    if (
        os.geteuid() != 107
        or root.is_symlink()
        or data.is_symlink()
        or socket.is_symlink()
        or not data.is_dir()
        or not socket.is_dir()
        or data.stat().st_uid != 107
        or socket.stat().st_uid != 107
    ):
        raise CandidateBlocked("PG_TIMEOUT_CLEANUP_SCOPE_NOT_PROVEN")
    lock_path = root / ".c2.lock"
    if lock_path.is_symlink():
        raise CandidateBlocked("PG_TIMEOUT_LOCK_SYMLINK")
    with lock_path.open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CandidateBlocked("PG_TIMEOUT_ANOTHER_TEST_IN_PROGRESS") from exc
        pgctl = "/usr/lib/postgresql/16/bin/pg_ctl"
        status = subprocess.run(
            [pgctl, "-D", str(data), "status"], check=False,
            capture_output=True, text=True, timeout=12,
        )
        if status.returncode == 3:
            if (data / "postmaster.pid").exists() or list(socket.iterdir()):
                raise CandidateBlocked("PG_TIMEOUT_STOPPED_WITH_STALE_STATE")
            return "ALREADY_STOPPED"
        if status.returncode != 0:
            raise CandidateBlocked("PG_TIMEOUT_STATUS_UNKNOWN")
        with psycopg.connect(
            host=str(socket), port=6546, user="postgres",
            dbname="postgres", connect_timeout=3,
        ) as db:
            identity = (
                db.execute("SHOW data_directory").fetchone()[0],
                db.execute("SHOW unix_socket_directories").fetchone()[0],
                db.execute("SHOW listen_addresses").fetchone()[0],
                db.execute("SHOW port").fetchone()[0],
            )
            if (
                identity != (str(data), str(socket), "", "6546")
                or not 160000 <= db.info.server_version < 170000
                or db.execute("SELECT inet_server_addr()").fetchone()[0] is not None
                or db.execute("SELECT current_user,current_database()").fetchone()
                != ("postgres", "postgres")
            ):
                raise CandidateBlocked("PG_TIMEOUT_PHYSICAL_IDENTITY_MISMATCH")
        stop = subprocess.run(
            [pgctl, "-D", str(data), "-m", "fast", "-w",
             "-t", "25", "stop"],
            capture_output=True, text=True, check=False, timeout=38,
        )
        afterwards = subprocess.run(
            [pgctl, "-D", str(data), "status"],
            capture_output=True, text=True, check=False, timeout=12,
        )
        if (
            stop.returncode != 0
            or afterwards.returncode != 3
            or (data / "postmaster.pid").exists()
            or list(socket.iterdir())
        ):
            raise CandidateBlocked("PG_TIMEOUT_CLEANUP_NOT_VERIFIED")
        return "STOPPED_AND_VERIFIED"


def _run_candidate(candidate: Path, sha: str, run_id: str, *, rebuild_venv: bool = False,
                   directed_subject: Path | None = None,
                   reviewed_runner_root: Path | None = None,
                   reviewed_runner_commit: str | None = None):
    python = candidate / ".venv/bin/python"
    lock = candidate / "operations/runtime/runtime_requirements.lock"
    if not lock.is_file() or lock.is_symlink():
        raise CandidateBlocked("DEPENDENCY_HASH_LOCK_MISSING")
    print("CANDIDATE_VENV=BUILDING", flush=True)
    _checked(
        ["/usr/bin/python3", "-m", "venv", "--system-site-packages",
         *(["--clear"] if rebuild_venv else []), str(candidate / ".venv")],
        timeout=100,
    )
    _checked(
        [str(python), "-m", "pip", "install", "--disable-pip-version-check",
         "--no-cache-dir", "--only-binary=:all:", "--require-hashes",
         "-r", str(lock)],
        timeout=400,
    )
    imports = _checked(
        [str(python), "-c",
         "import pydantic,psycopg,sqlalchemy,websocket;"
         "import bybit_workbench.universal_exit.engine;"
         "assert pydantic.__version__=='2.13.5';"
         "print('CANDIDATE_IMPORTS=PASS')"],
        env={**os.environ, "PYTHONPATH": str(candidate / "src"),
             "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=30,
    )
    print(imports, flush=True)
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("PG") and k not in {"PYTHONPATH", "PYTHONHOME"}
    }
    env["PYTHONPATH"] = os.pathsep.join(
        str(root) for root in candidate_runner_pythonpath(candidate, reviewed_runner_root)
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    runner = (reviewed_runner_root or candidate) / (
        "operations/infrastructure/p90_causal_release_preflight.py"
    )
    command = [
        str(python), "-B",
        str(runner),
        "--candidate-root", str(candidate), "--expected-commit", sha,
        "--staged-candidate",
    ]
    if reviewed_runner_root is not None:
        if reviewed_runner_commit is None or not _SHA.fullmatch(reviewed_runner_commit):
            raise CandidateBlocked("REVIEWED_RUNNER_COMMIT_INVALID")
        command.extend(("--runner-root", str(reviewed_runner_root),
                        "--reviewed-runner-commit", reviewed_runner_commit))
    if directed_subject is not None:
        command.extend(("--directed-subject", str(directed_subject)))
    print("CANDIDATE_C0_C1_C2=RUNNING", flush=True)
    log_path = _PARENT / "runs" / (run_id + ".preflight.log")
    _path_owned(log_path.parent, create=True)
    print("CANDIDATE_PREFLIGHT_LOG=" + str(log_path), flush=True)
    with log_path.open("x", encoding="utf-8") as log:
        child = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, env=env,
        )
        try:
            exit_code = child.wait(timeout=420)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=12)
            cleaned = _stop_exact_test_cluster_after_child_timeout()
            print("CANDIDATE_PG_TIMEOUT_RECONCILE=" + cleaned, flush=True)
            raise CandidateBlocked("CANDIDATE_PREFLIGHT_TIMED_OUT_AFTER_420S") from None
    output = log_path.read_text(encoding="utf-8", errors="replace")
    print(output[-9000:], flush=True)
    if exit_code:
        raise CandidateBlocked("CANDIDATE_PREFLIGHT_FAILED_RC:" + str(exit_code))
    if "P90_CANDIDATE_PREFLIGHT=PASS_OFFLINE_ARCHIVE_C0_C1_C2_SQL" not in output:
        raise CandidateBlocked("CANDIDATE_PREFLIGHT_NOT_PROVEN")
    return output


def _inventory_digest(repo: Path, sha: str) -> str:
    rows = []
    raw = subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "-r", "-z", sha, "--", *_FILES],
        timeout=20,
    )
    for item in raw.split(b"\0"):
        if not item:
            continue
        meta, name = item.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        if kind != "blob" or mode not in ("100644", "100755") or not _SHA.fullmatch(oid):
            raise CandidateBlocked("CANDIDATE_INVENTORY_TYPE")
        rows.append((name.decode(), mode, oid))
    if not rows or len({r[0] for r in rows}) != len(rows):
        raise CandidateBlocked("CANDIDATE_INVENTORY_INVALID")
    return hashlib.sha256("".join("\t".join(r) + "\n" for r in sorted(rows)).encode()).hexdigest()


def _seal_archive_file(path: Path, *, executable: bool | None = None) -> None:
    """Remove inherited group/other write only on own exact regular artifacts."""
    info = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_nlink != 1
            or (executable is not None and bool(info.st_mode & 0o111) != executable)):
        raise CandidateBlocked("CANDIDATE_ARTIFACT_SEAL_IDENTITY")
    with path.open("rb") as handle:
        actual = os.fstat(handle.fileno())
        if (actual.st_dev, actual.st_ino, actual.st_mode) != (
            info.st_dev, info.st_ino, info.st_mode,
        ):
            raise CandidateBlocked("CANDIDATE_ARTIFACT_SEAL_DRIFT")
        os.fchmod(handle.fileno(), stat.S_IMODE(actual.st_mode) & ~0o022)


def _verify_rehearsed_source_bytes(repo: Path, candidate: Path, sha: str) -> None:
    # The venv and identity marker now exist; compare every original Git
    # blob rather than applying the pre-build empty-closure path-set check.
    raw = subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "-r", "-z", sha, "--", *_FILES],
        timeout=20,
    )
    for item in raw.split(b"\0"):
        if not item:
            continue
        meta, name = item.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        path = candidate / name.decode()
        if (kind != "blob" or mode not in ("100644", "100755")
                or path.resolve() != path or not path.is_file()
                or bool(path.stat().st_mode & 0o111) != (mode == "100755")):
            raise CandidateBlocked("CANDIDATE_REHEARSED_BLOB_IDENTITY")
        data = path.read_bytes()
        actual = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if actual != oid:
            raise CandidateBlocked("CANDIDATE_REHEARSED_BLOB_DRIFT")
        _seal_archive_file(path, executable=mode == "100755")


def _require_stopped_test_cluster() -> None:
    root = Path("/data/cripta/research/testenvs/p90_causal_pg16")
    data, socket = root / "cluster", root / "socket"
    for path in (root, data, socket):
        _path_owned(path)
    status = subprocess.run(
        ["/usr/lib/postgresql/16/bin/pg_ctl", "-D", str(data), "status"],
        capture_output=True, timeout=12, check=False,
    )
    if status.returncode != 3 or (data / "postmaster.pid").exists() or list(socket.iterdir()):
        raise CandidateBlocked("CANDIDATE_TEST_CLUSTER_NOT_STOPPED")


def _verify_predecessor_receipt(path: Path, candidate: Path, sha: str,
                                receipt_sha256: str) -> None:
    """Validate one known predecessor schema without treating it as new proof."""
    info = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_nlink != 1
            or info.st_mode & 0o022 or info.st_size > 65536):
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_IDENTITY")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt_sha256:
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_HASH")
    try:
        doc = json.loads(raw, object_pairs_hook=_unique_json_pairs)
    except (TypeError, ValueError, UnicodeError):
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_JSON") from None
    common = {
        "id", "expected_commit", "started_utc", "finished_utc", "state", "mode",
        "prod_symlink_changed", "prod_services_changed", "prod_db_changed",
        "exchange_mutation", "candidate_root", "preflight_log",
    }
    evidence = {
        "test_cluster_stopped", "reviewed_main", "github_tree_inventory_sha256",
        "preflight_log_sha256",
    }
    fields = set(doc)
    if fields == common:
        extended = False
    elif fields == common | evidence:
        extended = True
    else:
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_SCHEMA")
    if (not isinstance(doc["id"], str) or not _RUN_ID.fullmatch(doc["id"])
            or doc["id"] != path.stem
            or doc["expected_commit"] != sha
            or doc["candidate_root"] != str(candidate)
            or doc["state"] != "PASS"
            or doc["mode"] not in (_ARCHIVE_MODE, _RECONSTRUCTED_MODE)
            or any(doc[key] is not False for key in (
                "prod_symlink_changed", "prod_services_changed", "prod_db_changed",
                "exchange_mutation",
            ))
            or not isinstance(doc["started_utc"], str)
            or not isinstance(doc["finished_utc"], str)):
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_STATE")
    try:
        started = datetime.fromisoformat(doc["started_utc"])
        finished = datetime.fromisoformat(doc["finished_utc"])
    except ValueError:
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_TIME") from None
    if (started.tzinfo is None or started.utcoffset() is None
            or finished.tzinfo is None or finished.utcoffset() is None
            or finished < started):
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_TIME")
    if doc["mode"] == _RECONSTRUCTED_MODE and not extended:
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_SCHEMA")
    if extended:
        if (doc["test_cluster_stopped"] is not True
                or not isinstance(doc["reviewed_main"], str)
                or not _SHA.fullmatch(doc["reviewed_main"])
                or not _DIGEST.fullmatch(doc["github_tree_inventory_sha256"])
                or not _DIGEST.fullmatch(doc["preflight_log_sha256"])):
            raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_PROVENANCE")
    if not isinstance(doc["preflight_log"], str):
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_LOG_PATH")
    log_path = Path(doc["preflight_log"])
    if log_path != path.with_suffix(".preflight.log"):
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_LOG_PATH")
    log_info = log_path.lstat()
    if (log_path.resolve() != log_path or not stat.S_ISREG(log_info.st_mode)
            or log_info.st_uid != os.geteuid() or log_info.st_nlink != 1
            or log_info.st_mode & 0o022 or log_info.st_size > 4 * 1024 * 1024):
        raise CandidateBlocked("CANDIDATE_PRIOR_LOG_IDENTITY")
    log = log_path.read_bytes()
    if extended and hashlib.sha256(log).hexdigest() != doc["preflight_log_sha256"]:
        raise CandidateBlocked("CANDIDATE_PRIOR_LOG_HASH")
    tokens = frozenset(token for line in log.splitlines() for token in line.split())
    if b"P90_CANDIDATE_PREFLIGHT=PASS_OFFLINE_ARCHIVE_C0_C1_C2_SQL" not in tokens:
        raise CandidateBlocked("CANDIDATE_PRIOR_LOG_EVIDENCE")
    if doc["mode"] == _RECONSTRUCTED_MODE:
        # The first reconstructed predecessor format predates the reviewed
        # tooling line.  Its receipt still pins the reviewed commit and the
        # immutable tree inventory; it is admissible only as a predecessor
        # identity check.  A new run always emits and verifies its own marker.
        reviewed_tokens = [
            line for line in log.splitlines()
            if line.startswith(b"P90_REVIEWED_REHEARSAL_TOOLING=PASS commit=")
        ]
        if reviewed_tokens and reviewed_tokens != [
            b"P90_REVIEWED_REHEARSAL_TOOLING=PASS commit="
            + doc["reviewed_main"].encode("ascii")
        ]:
            raise CandidateBlocked("CANDIDATE_PRIOR_REVIEWED_TOOLING_EVIDENCE")
    if any(token.startswith((b"C0_CANDIDATE_GRAPH=FAIL", b"C1_CAUSAL_SIMULATED=FAIL",
                            b"C2_PG16_SOURCE_LOCK_ROLE=FAIL",
                            b"C2_FULL_SCHEMA_CI_67=FAIL",
                            b"P90_CANDIDATE_PREFLIGHT=FAIL")) for token in tokens):
        raise CandidateBlocked("CANDIDATE_PRIOR_LOG_FAILURE")


def _legacy_receipt(candidate: Path, sha: str, receipt_sha256: str) -> Path:
    """Select one exact old PASS for a NEW full rehearsal, never attest old log."""
    if not _DIGEST.fullmatch(receipt_sha256):
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_IDENTITY")
    _path_owned(candidate)
    runs = _PARENT / "runs"
    _path_owned(runs)
    matches = []
    for path in sorted(runs.glob("*.json")):
        st = path.lstat()
        if (path.resolve() != path or not stat.S_ISREG(st.st_mode)
                or st.st_uid != os.geteuid() or st.st_size > 65536):
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != receipt_sha256:
            continue
        _verify_predecessor_receipt(path, candidate, sha, receipt_sha256)
        matches.append(path)
    if len(matches) != 1:
        raise CandidateBlocked("CANDIDATE_PRIOR_RECEIPT_MISSING_OR_AMBIGUOUS")
    return matches[0]


def _verify_existing_archive(repo: Path, candidate: Path, sha: str) -> None:
    """Reject extra importable source, symlinks and foreign files before reuse."""
    raw = subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "-r", "-z", sha, "--", *_FILES], timeout=20,
    )
    expected = {candidate / item.split(b"\t", 1)[1].decode()
                for item in raw.split(b"\0") if item}
    marker = candidate / "INSTALLED_COMMIT"
    expected.add(marker)
    directories = {parent for path in expected for parent in path.parents
                   if parent != candidate and parent.is_relative_to(candidate)}
    actual = set()
    for path in candidate.rglob("*"):
        rel = path.relative_to(candidate)
        if rel.parts[0] == ".venv":
            continue
        info = path.lstat()
        if (path.resolve() != path or info.st_uid != os.geteuid()
                or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))):
            raise CandidateBlocked("CANDIDATE_EXISTING_FILE_IDENTITY")
        actual.add(path)
    if actual != expected | directories or marker.read_text().strip() != sha:
        raise CandidateBlocked("CANDIDATE_EXISTING_FILE_SET")
    venv = candidate / ".venv"
    # The historical runner created the disposable venv with group write.
    # Do not execute any of its contents. Revoke group access on the exact
    # owned directory before rebuilding it with python -m venv --clear.
    fd = os.open(venv, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or venv.resolve() != venv
                or not stat.S_ISDIR(info.st_mode)):
            raise CandidateBlocked("CANDIDATE_EXISTING_VENV_IDENTITY")
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    _path_owned(venv)
    _verify_rehearsed_source_bytes(repo, candidate, sha)


def run(sha: str, reviewed_main: str | None = None, *,
        runner_commit: str | None = None, existing_receipt: str | None = None,
        directed_subject: str | None = None,
        reviewed_source_root: Path | None = None,
        reviewed_runner_commit: str | None = None) -> int:
    started = datetime.now(UTC)
    run_id = started.strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:10]
    manifest = {
        "id": run_id, "expected_commit": sha,
        "started_utc": started.isoformat(), "state": "UNKNOWN",
        "mode": _ARCHIVE_MODE,
        "prod_symlink_changed": False, "prod_services_changed": False,
        "prod_db_changed": False, "exchange_mutation": False,
    }
    previous_mask = os.umask(0o077)
    try:
        if os.geteuid() != 107:
            raise CandidateBlocked("ACTOR_NOT_CRIPTA")
        _candidate_root_is_allowed()
        if not _SHA.fullmatch(sha):
            raise CandidateBlocked("COMMIT_SHA_INVALID")
        if directed_subject is not None and reviewed_main is None:
            raise CandidateBlocked("DIRECTED_REHEARSAL_TOOLING_UNPINNED")
        if ((existing_receipt is None and runner_commit is not None)
                or (existing_receipt is not None
                    and runner_commit is None and reviewed_main is None)
                or (runner_commit is not None and reviewed_main is not None)):
            raise CandidateBlocked("CANDIDATE_REHEARSAL_MODE")
        reviewed_source = None
        tooling_commit = reviewed_runner_commit or reviewed_main
        if reviewed_main is not None:
            if tooling_commit is None:
                raise CandidateBlocked("REVIEWED_RUNNER_COMMIT_MISSING")
            reviewed_source = _reviewed_source_root(reviewed_source_root, tooling_commit)
        repo = _REPO if reviewed_source is None else reviewed_source
        if repo.resolve() != repo or not repo.is_dir():
            raise CandidateBlocked("WORKTREE_INVALID")
        head = _checked(["git", "-C", str(repo), "rev-parse", "HEAD"], timeout=20)
        dirty = _checked(
            ["git", "-C", str(repo), "status", "--porcelain=v1"], timeout=20,
        )
        expected_head = _expected_worktree_head(
            sha, reviewed_main, runner_commit, reviewed_runner_commit,
        )
        if not _SHA.fullmatch(expected_head) or head != expected_head or dirty:
            raise CandidateBlocked("WORKTREE_SHA_OR_CLEAN_MISMATCH")
        if reviewed_main is not None:
            # No checkout or fetch: reviewed protected main already contains
            # the exact immutable component payload as an ancestor.
            _checked(["git", "-C", str(repo), "merge-base", "--is-ancestor",
                      sha, reviewed_main], timeout=20)
            manifest["reviewed_main"] = reviewed_main
            manifest["mode"] = (
                _FRESH_MODE if existing_receipt is not None else _RECONSTRUCTED_MODE
            )
        if runner_commit is not None:
            _checked(["git", "-C", str(repo), "merge-base", "--is-ancestor",
                      sha, runner_commit], timeout=20)
            manifest["runner_commit"] = runner_commit
            manifest["prior_receipt_sha256"] = existing_receipt
            manifest["mode"] = _FRESH_MODE
        elif existing_receipt is not None:
            manifest["prior_receipt_sha256"] = existing_receipt
        manifest["github_tree_inventory_sha256"] = _inventory_digest(repo, sha)
        _path_owned(_PARENT.parent)
        _path_owned(_PARENT, create=True)
        if shutil.disk_usage(_PARENT).free < 2 * 1024**3:
            raise CandidateBlocked("DATA_DISK_FREE_LT_2G")
        with (_PARENT / ".build.lock").open("a+") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise CandidateBlocked("CANDIDATE_BUILD_CONCURRENT") from exc
            candidate = _PARENT / sha
            if existing_receipt is None:
                if candidate.exists() or candidate.is_symlink():
                    raise CandidateBlocked("CANDIDATE_ALREADY_EXISTS_RECONCILE")
                _path_owned(candidate, create=True)
                print("CANDIDATE_ARCHIVE=START exact_sha=" + sha, flush=True)
                _archive(candidate, sha, repo)
                _verify_archive(candidate, sha, repo)
                marker = candidate / "INSTALLED_COMMIT"
                marker.write_text(sha + "\n")
                _seal_archive_file(marker, executable=False)
            else:
                _legacy_receipt(candidate, sha, existing_receipt)
                _require_stopped_test_cluster()
                _verify_existing_archive(repo, candidate, sha)
                print("CANDIDATE_EXISTING_ARCHIVE=VERIFIED_FRESH_TESTS_REQUIRED", flush=True)
            _verify_rehearsed_source_bytes(repo, candidate, sha)
            print("CANDIDATE_ARCHIVE_HASHES=PASS", flush=True)
            subject = Path(directed_subject).resolve() if directed_subject else None
            reviewed_runner = reviewed_source
            if subject is not None:
                info = subject.lstat()
                subject_root = (_PARENT / "runs").resolve()
                if (subject != Path(directed_subject)
                        or not subject.is_relative_to(subject_root)
                        or not subject.is_file()
                        or info.st_uid != os.geteuid() or info.st_nlink != 1
                        or info.st_mode & 0o077):
                    raise CandidateBlocked("DIRECTED_SUBJECT_IDENTITY")
            _run_candidate(candidate, sha, run_id, rebuild_venv=existing_receipt is not None,
                           directed_subject=subject,
                           reviewed_runner_root=reviewed_runner,
                           reviewed_runner_commit=tooling_commit)
            _require_stopped_test_cluster()
            _verify_rehearsed_source_bytes(repo, candidate, sha)
            if _inventory_digest(repo, sha) != manifest["github_tree_inventory_sha256"]:
                raise CandidateBlocked("CANDIDATE_GIT_INVENTORY_CHANGED")
            log = _PARENT / "runs" / (run_id + ".preflight.log")
            _seal_archive_file(log, executable=False)
            manifest["preflight_log"] = str(log)
            manifest["preflight_log_sha256"] = hashlib.sha256(log.read_bytes()).hexdigest()
            manifest["test_cluster_stopped"] = True
            manifest["state"] = "PASS"
            manifest["candidate_root"] = str(candidate)
            print("CANDIDATE_OFFLINE_END_TO_END=PASS", flush=True)
    except Exception as exc:
        manifest["state"] = "FAIL"
        manifest["reason"] = (
            str(exc) if isinstance(exc, CandidateBlocked)
            else "UNCLASSIFIED_" + type(exc).__name__
        )
        print("CANDIDATE_OFFLINE_END_TO_END=FAIL:" + manifest["reason"], flush=True)
        return 2
    finally:
        manifest["finished_utc"] = datetime.now(UTC).isoformat()
        if _PARENT.is_dir() and _PARENT.stat().st_uid == os.geteuid():
            runs = _PARENT / "runs"
            _path_owned(runs, create=True)
            final = runs / (run_id + ".json")
            tmp = final.with_suffix(".tmp")
            tmp.write_text(json.dumps(manifest, sort_keys=True, indent=2))
            _seal_archive_file(tmp, executable=False)
            os.replace(tmp, final)
            print("CANDIDATE_MANIFEST=" + str(final), flush=True)
        os.umask(previous_mask)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--reviewed-main")
    parser.add_argument("--runner-commit")
    parser.add_argument("--existing-receipt")
    parser.add_argument("--directed-subject")
    parser.add_argument("--reviewed-source-root")
    parser.add_argument("--reviewed-runner-commit")
    options = parser.parse_args(argv)
    return run(options.expected_commit, options.reviewed_main,
               runner_commit=options.runner_commit, existing_receipt=options.existing_receipt,
               directed_subject=options.directed_subject,
               reviewed_source_root=(
                   Path(options.reviewed_source_root)
                   if options.reviewed_source_root else None
               ),
               reviewed_runner_commit=options.reviewed_runner_commit)


if __name__ == "__main__":
    raise SystemExit(main())

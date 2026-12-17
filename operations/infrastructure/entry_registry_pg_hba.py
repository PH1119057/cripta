"""Install the exact Entry registry reader pg_hba rules.

The rail is intentionally narrower than a general PostgreSQL configuration
editor: it inserts two source-controlled local SCRAM rules immediately before
the existing ``local all all peer`` rule, preserves every other byte, records
one component-local checkpoint, reloads the named PostgreSQL cluster, and
fails closed on drift or an unexpected post-reload catalog state.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

TARGET = Path("/etc/postgresql/16/main/pg_hba.conf")
CHECKPOINT_ROOT = Path("/data/cripta/script_archive/release_backups/pg_hba_entry_registry")
RULES_SOURCE = Path(__file__).with_name("pg_hba_entry_registry.rules")
POSTGRES_UNIT = "postgresql@16-main.service"
RUNUSER = "/usr/sbin/runuser"
ANCHOR = ("local", "all", "all", "peer")
ROLES = ("cripta_registry_entry_main", "cripta_registry_entry_sub")
PG_HBA_QUERY = """
SELECT line_number::text,
       type,
       array_to_string(database, ','),
       array_to_string(user_name, ','),
       coalesce(address, ''),
       auth_method,
       coalesce(error, '')
FROM pg_hba_file_rules
WHERE type = 'local'
  AND (array_to_string(database, ',') IN ('cripta', 'all')
       OR user_name && ARRAY['cripta_registry_entry_main',
                             'cripta_registry_entry_sub']::text[])
ORDER BY line_number;
"""
PG_HBA_ERROR_QUERY = (
    "SELECT current_setting('hba_file'), count(*)::text "
    "FROM pg_hba_file_rules WHERE error IS NOT NULL;"
)


class PgHbaDrift(RuntimeError):
    """The current configuration is not an exact safe predecessor."""


@dataclass(frozen=True)
class FileState:
    sha256: str
    size: int
    uid: int
    gid: int
    mode: int


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _state(path: Path) -> FileState:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PgHbaDrift(f"PGHBA_TARGET_NOT_REGULAR:{path}")
    raw = path.read_bytes()
    if len(raw) != info.st_size:
        raise PgHbaDrift(f"PGHBA_TARGET_SIZE_RACE:{path}")
    return FileState(_sha256(raw), info.st_size, info.st_uid, info.st_gid,
                     stat.S_IMODE(info.st_mode))


def _tokens(line: bytes) -> tuple[str, ...]:
    return tuple(line.split(b"#", 1)[0].strip().decode("ascii").split())


def _source_rules() -> tuple[bytes, bytes]:
    raw = RULES_SOURCE.read_bytes()
    lines = raw.splitlines()
    if len(lines) != 2 or any(not line or b"#" in line for line in lines):
        raise PgHbaDrift("PGHBA_RULE_SOURCE_INVALID")
    expected = tuple(tuple(line.decode("ascii").split()) for line in lines)
    if expected != (
        ("local", "cripta", ROLES[0], "scram-sha-256"),
        ("local", "cripta", ROLES[1], "scram-sha-256"),
    ):
        raise PgHbaDrift("PGHBA_RULE_SOURCE_SCOPE")
    return lines[0], lines[1]


def plan(raw: bytes, rules: tuple[bytes, bytes] | None = None) -> tuple[bytes, bool]:
    """Return the exact successor or the unchanged bytes; never broad-rewrite."""
    rules = _source_rules() if rules is None else rules
    lines = raw.splitlines(keepends=True)
    anchor_indexes = [i for i, line in enumerate(lines) if _tokens(line) == ANCHOR]
    if len(anchor_indexes) != 1:
        raise PgHbaDrift("PGHBA_ANCHOR_DRIFT")
    anchor_index = anchor_indexes[0]
    desired_tokens = tuple(_tokens(rule) for rule in rules)
    found: list[int] = []
    for i, line in enumerate(lines):
        tokens = _tokens(line)
        if tokens in desired_tokens:
            if line.rstrip(b"\r\n") != rules[desired_tokens.index(tokens)]:
                raise PgHbaDrift("PGHBA_RULE_FORMAT_DRIFT")
            found.append(i)
        elif len(tokens) >= 3 and tokens[:3] == ("local", "cripta", ROLES[0]):
            raise PgHbaDrift("PGHBA_MAIN_RULE_DRIFT")
        elif len(tokens) >= 3 and tokens[:3] == ("local", "cripta", ROLES[1]):
            raise PgHbaDrift("PGHBA_SUB_RULE_DRIFT")
    if found:
        if len(found) != 2 or found != sorted(found) or any(i >= anchor_index for i in found):
            raise PgHbaDrift("PGHBA_RULE_ORDER_DRIFT")
        return raw, False
    ending = b"\r\n" if lines[anchor_index].endswith(b"\r\n") else b"\n"
    insertion = [rule + ending for rule in rules]
    return b"".join(lines[:anchor_index] + insertion + lines[anchor_index:]), True


def _run(command: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, input=input_text, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=15, check=False,
                          env={"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
                               "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})


def _query_hba() -> tuple[str, int, list[tuple[str, ...]]]:
    base = ["/usr/bin/psql", "--no-psqlrc", "--dbname=cripta", "--csv", "--tuples-only",
            "--quiet", "--command"]
    result = _run([RUNUSER, "-u", "postgres", "--", *base, PG_HBA_ERROR_QUERY])
    if result.returncode != 0:
        raise PgHbaDrift("PGHBA_CATALOG_ERROR_QUERY")
    error_rows = list(csv.reader(result.stdout.splitlines()))
    if len(error_rows) != 1 or len(error_rows[0]) != 2:
        raise PgHbaDrift("PGHBA_CATALOG_ERROR_RESULT")
    result = _run([RUNUSER, "-u", "postgres", "--", *base, PG_HBA_QUERY])
    if result.returncode != 0:
        raise PgHbaDrift("PGHBA_CATALOG_RULE_QUERY")
    rows = [tuple(row) for row in csv.reader(result.stdout.splitlines()) if row]
    return error_rows[0][0], int(error_rows[0][1]), rows


def _verify_hba() -> None:
    path, error_count, rows = _query_hba()
    if path != str(TARGET) or error_count:
        raise PgHbaDrift("PGHBA_CATALOG_PARSE_ERROR")
    exact = {
        ("local", "cripta", role, "", "scram-sha-256", "")
        for role in ROLES
    }
    actual = {
        (row[1], row[2], row[3], row[4], row[5], row[6])
        for row in rows
        if row[3] in ROLES
    }
    if actual != exact:
        raise PgHbaDrift("PGHBA_READER_RULES_NOT_EXACT")
    target_lines = sorted(int(row[0]) for row in rows if row[3] in ROLES)
    anchor_lines = [int(row[0]) for row in rows
                    if row[1:] == ("local", "all", "all", "", "peer", "")]
    if target_lines != sorted(target_lines) or len(anchor_lines) != 1 \
            or max(target_lines) >= anchor_lines[0]:
        raise PgHbaDrift("PGHBA_READER_RULES_ORDER")


def _checkpoint(before: bytes, state: FileState) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    checkpoint = CHECKPOINT_ROOT / f"{stamp}_{state.sha256[:12]}"
    if checkpoint.exists():
        if not checkpoint.is_dir():
            raise PgHbaDrift("PGHBA_CHECKPOINT_PATH_DRIFT")
        saved = checkpoint / "pg_hba.conf"
        metadata = checkpoint / "metadata.json"
        if (not saved.is_file() or saved.read_bytes() != before or
                json.loads(metadata.read_text())['sha256'] != state.sha256):
            raise PgHbaDrift("PGHBA_CHECKPOINT_DRIFT")
        return checkpoint
    checkpoint.mkdir(mode=0o700, parents=True, exist_ok=False)
    saved = checkpoint / "pg_hba.conf"
    saved.write_bytes(before)
    os.chown(saved, state.uid, state.gid)
    os.chmod(saved, state.mode)
    (checkpoint / "metadata.json").write_text(json.dumps({
        "target": str(TARGET), "sha256": state.sha256, "size": state.size,
        "uid": state.uid, "gid": state.gid, "mode": oct(state.mode),
    }, sort_keys=True, indent=2) + "\n")
    os.chmod(checkpoint / "metadata.json", 0o600)
    return checkpoint


def _atomic_replace(raw: bytes, state: FileState) -> None:
    fd, name = tempfile.mkstemp(prefix=".pg_hba.conf.", dir=TARGET.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chown(temporary, state.uid, state.gid)
        os.chmod(temporary, state.mode)
        os.replace(temporary, TARGET)
        directory_fd = os.open(TARGET.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def _reload() -> None:
    result = _run(["/bin/systemctl", "reload", POSTGRES_UNIT])
    if result.returncode != 0:
        raise PgHbaDrift("PGHBA_RELOAD_FAILED")


def apply() -> str:
    before = TARGET.read_bytes()
    state = _state(TARGET)
    successor, changed = plan(before)
    if not changed:
        _verify_hba()
        return "PGHBA_ALREADY_APPLIED"
    checkpoint = _checkpoint(before, state)
    _atomic_replace(successor, state)
    try:
        _reload()
        _verify_hba()
    except Exception:
        current = TARGET.read_bytes()
        if _sha256(current) != _sha256(successor):
            raise PgHbaDrift("PGHBA_ROLLBACK_DRIFT") from None
        _atomic_replace((checkpoint / "pg_hba.conf").read_bytes(), state)
        _reload()
        raise
    return "PGHBA_APPLIED"


if __name__ == "__main__":
    print(apply())

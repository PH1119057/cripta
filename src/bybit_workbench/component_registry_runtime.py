"""Read-only selected-registry delivery for component-local runtime code.

No controller imports, writes, role grants, credential discovery, or
arbitrary database target. The trusted component supplies its independently
attested loaded release and a separately authenticated scoped reader
connection. The controller remains the only publisher of selected receipts.
Offline inspection is explicitly health/recovery-only, not admission.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .component_compatibility_registry import (
    CompatibilityResolution,
    ComponentRelease,
    RequiredContract,
    resolve_receipt_input,
)

ROOT = Path("/srv/cripta/components/registry-receipts")
_COMPONENTS = frozenset({
    "MARKET_SOURCE", "ENTRY_OBSERVER", "ENTRY_MAIN", "ENTRY_SUB", "PRIVATE_RUNTIME",
    "EXIT", "GATEWAY", "BYBIT_LATENCY", "HEALTH_MONITOR", "M3_TRADE_ANALYST",
    "DISPATCHER_V2", "DISPATCHER_CONTEXT_CORRELATOR", "SAFETY_OBSERVER",
    "SHADOW_COMMAND_WORKER", "OPPORTUNITY_TRACKER", "ACCOUNT_POSITION_SUB",
    "POSITION_SUPERVISOR", "JOB_INTAKE", "JOB_RUNNER", "UNIVERSAL_EXIT_SHADOW",
    "LIFECYCLE_SUPERVISOR", "ACCOUNT_LIFECYCLE_SUB", "RUNTIME_RECOVERY_SUPERVISOR",
})
_MAX = 4 * 1024 * 1024
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")


class RuntimeRegistryBlocked(RuntimeError):
    """A missing, unsealed, ambiguous or mismatched local control-plane input."""


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeRegistryBlocked("BLOCKED_INPUT_CONTRACT:REGISTRY_" + reason)


def reader_role(component: str) -> str:
    _need(component in _COMPONENTS, "COMPONENT_SCOPE")
    return "cripta_registry_" + component.lower()


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parse(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise RuntimeRegistryBlocked("BLOCKED_INPUT_CONTRACT:REGISTRY_FORMAT")
        _need(_canonical(value) == raw, "FORMAT")
    except (ValueError, TypeError, UnicodeError) as exc:
        raise RuntimeRegistryBlocked("BLOCKED_INPUT_CONTRACT:REGISTRY_FORMAT") from exc
    return value


def _generation(value: object) -> bool:
    return isinstance(value, str) and bool(value) and not any(
        c.isspace() or ord(c) < 32 for c in value
    )


@dataclass(frozen=True, slots=True)
class RuntimeSelection:
    release: ComponentRelease
    receipt_bytes: bytes
    control_plane: str
    database_verified: bool

    def receipt(self) -> dict[str, Any]:
        return _parse(self.receipt_bytes)

    def resolve(self, requirement: RequiredContract) -> CompatibilityResolution:
        return resolve_receipt_input(
            receipt=self.receipt(), consumer=self.release, requirement=requirement,
        )

    def require_online(self) -> None:
        # UNCHANGED is usable during a controller fence only when its exact
        # old/new member was verified in the authenticated DB snapshot.
        _need(self.database_verified and self.control_plane in (
            "VERIFIED_DB_SELECTION", "DEGRADED_TRANSITION_PENDING",
        ), "ONLINE_SELECTION_REQUIRED")


def _projection(raw: bytes, release: ComponentRelease) -> tuple[
    bytes, tuple[dict[str, Any], ...], str,
]:
    body = _parse(raw)
    _need(body.get("schema") == 1 and body.get("component") == release.component_id,
          "COMPONENT_SCOPE")
    state = body.get("state")
    _need(state != "BLOCKED", "TRANSITION_AFFECTED")
    _need(state in ("SELECTED", "UNCHANGED") and set(body) == {
        "schema", "component", "state", "receipt", "db_members",
    }, "PROJECTION")
    receipt, members = body["receipt"], body["db_members"]
    own = asdict(release)
    _need(isinstance(receipt, dict) and receipt.get("schema") == 1
          and receipt.get("release") == own and _generation(receipt.get("generation_id"))
          and isinstance(receipt.get("resolutions"), list)
          and isinstance(members, list)
          and len(members) == (1 if state == "SELECTED" else 2), "LOADED_IDENTITY")
    raw_receipt = _canonical(receipt)
    exact = {"generation_id": receipt["generation_id"], "release": own,
             "receipt_digest": _digest(raw_receipt)}
    _need(all(isinstance(m, dict) and set(m) == {
        "generation_id", "release", "receipt_digest",
    } and m["release"] == own and _generation(m["generation_id"])
              and isinstance(m["receipt_digest"], str)
              and _DIGEST.fullmatch(m["receipt_digest"]) is not None for m in members),
          "MEMBER_DIGEST")
    _need(len({m["generation_id"] for m in members}) == len(members)
          and exact in members, "MEMBER_DIGEST")
    assert isinstance(state, str)
    return raw_receipt, tuple(members), state


class RuntimeReceiptReader:
    """Fixed one-component read-only projection, matching controller wire format.

    The production root and its ancestors must be root-owned and not writable
    by runtime. No symlink traversal, hard links or mutable receipt files.
    """

    def __init__(self, root: Path, *, owner_uid: int, reader_gid: int,
                 expected_database: str = "cripta"):
        self.root = root
        self.owner_uid = owner_uid
        self.reader_gid = reader_gid
        self.expected_database = expected_database

    @classmethod
    def production(cls, *, reader_gid: int) -> RuntimeReceiptReader:
        return cls(ROOT, owner_uid=0, reader_gid=reader_gid)

    def _directory(self) -> int:
        _need(self.root.is_absolute() and self.root.resolve() == self.root,
              "DIRECTORY_PATH")
        # In production the fixed path includes no runtime-owned ancestor.
        # Isolated test roots use a fixture owner and are not host admission.
        if self.root == ROOT:
            for parent in reversed(self.root.parents):
                info = parent.lstat()
                _need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
                      and not info.st_mode & 0o022, "DIRECTORY_ANCESTOR")
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            _need(st.st_uid == self.owner_uid and st.st_gid == self.reader_gid
                  and stat.S_IMODE(st.st_mode) == 0o750, "DIRECTORY_OWNER_MODE")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _read(self, release: ComponentRelease) -> tuple[bytes, tuple[int, int]]:
        reader_role(release.component_id)
        name = "component-" + _digest(release.component_id.encode("utf-8")) + ".json"
        directory = self._directory()
        try:
            di = os.fstat(directory)
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
            except OSError as exc:
                raise RuntimeRegistryBlocked("BLOCKED_INPUT_CONTRACT:REGISTRY_FILE") from exc
            with os.fdopen(fd, "rb") as handle:
                st = os.fstat(handle.fileno())
                _need(stat.S_ISREG(st.st_mode) and st.st_uid == self.owner_uid
                      and st.st_gid == self.reader_gid and st.st_nlink == 1
                      and stat.S_IMODE(st.st_mode) == 0o440
                      and 0 < st.st_size <= _MAX, "FILE_OWNER_MODE")
                raw = handle.read(_MAX + 1)
                end = os.fstat(handle.fileno())
                _need(len(raw) == st.st_size and (
                    st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
                ) == (end.st_dev, end.st_ino, end.st_size, end.st_mtime_ns, end.st_ctime_ns),
                      "FILE_DRIFT")
            return raw, (di.st_dev, di.st_ino)
        finally:
            os.close(directory)

    def read_online(self, release: ComponentRelease, db: Any) -> RuntimeSelection:
        """Exactly one authenticated own-member SELECT in caller's fresh RO snapshot.

        No SQL error (including auth/ACL/empty view) becomes offline success.
        The connection is independently provisioned; no DSN or credential input
        is accepted by this adapter. No registry reads on a trade/tick hot path.
        """
        role = reader_role(release.component_id)
        before = self._read(release)
        raw_receipt, members, state = _projection(before[0], release)
        rows = db.execute(
            "SELECT current_database(),current_user,session_user,"
            "current_setting('transaction_read_only'),"
            "current_setting('transaction_isolation'),"
            "generation_id,component_id,release_id,source_commit,"
            "artifact_digest,dependency_closure_digest,receipt_digest "
            "FROM component_registry.runtime_selected_member LIMIT 2"
        ).fetchmany(2)
        _need(len(rows) == 1 and len(rows[0]) == 12, "DB_MEMBER")
        (database, current, session, ro, isolation, generation, component, rid,
         source, artifact, closure, seal) = rows[0]
        _need(database == self.expected_database and current == session == role
              and ro == "on" and isolation == "repeatable read"
              and component == release.component_id, "DB_ACTOR")
        member = {"generation_id": generation, "release": {
            "component_id": component, "release_id": rid, "source_commit": source,
            "artifact_digest": artifact, "dependency_closure_digest": closure,
        }, "receipt_digest": seal}
        _need(member in members, "DB_DIVERGENCE")
        _need(self._read(release) == before, "SELECTED_DRIFT")
        return RuntimeSelection(
            release, raw_receipt,
            "VERIFIED_DB_SELECTION" if state == "SELECTED" else "DEGRADED_TRANSITION_PENDING",
            True,
        )

    def assert_current(self, selection: RuntimeSelection) -> None:
        """Cheap local fence readback before use of a recently verified selection."""
        selection.require_online()
        raw, _ = self._read(selection.release)
        receipt, _, state = _projection(raw, selection.release)
        expected = ("VERIFIED_DB_SELECTION" if state == "SELECTED"
                    else "DEGRADED_TRANSITION_PENDING")
        _need(receipt == selection.receipt_bytes and expected == selection.control_plane,
              "SELECTED_DRIFT")

    def read_authenticated_local(
        self, release: ComponentRelease, *, approved_password: Callable[[str], str],
    ) -> RuntimeSelection:
        """Fixed production socket/database/role; require actual SCRAM authentication.

        The service-specific secret supplier must be independently provisioned
        through an approved store. No password is generated, persisted or
        discovered here. No DSN, shared runtime role, peer/trust downgrade,
        remote host, or error-triggered offline admission.
        """
        import psycopg

        role = reader_role(release.component_id)
        _need(self.root == ROOT and self.owner_uid == 0 and self.expected_database == "cripta",
              "AUTH_PRODUCTION_SCOPE")
        _need(not any(os.environ.get(k) for k in (
            "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE",
        )), "AUTH_ENVIRONMENT")
        _need(psycopg.pq.version() >= 160000, "AUTH_LIBPQ_VERSION")
        try:
            password = approved_password(role)
        except Exception:
            raise RuntimeRegistryBlocked("BLOCKED_INPUT_CONTRACT:REGISTRY_SECRET_UNAVAILABLE") \
                from None
        _need(isinstance(password, str) and 32 <= len(password) <= 1024
              and "\0" not in password, "AUTH_SECRET_FORMAT")
        try:
            with psycopg.connect(
                host="/var/run/postgresql", port=5432, dbname="cripta", user=role,
                password=password, require_auth="scram-sha-256", connect_timeout=5,
                application_name="cripta-registry-reader",
                options="-c default_transaction_read_only=on -c statement_timeout=5000 "
                        "-c lock_timeout=1000",
            ) as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                identity = db.execute(
                    "SELECT inet_server_addr() IS NULL,pg_is_in_recovery(),"
                    "current_setting('server_version_num')::int"
                ).fetchone()
                _need(db.info.host == "/var/run/postgresql" and db.info.port == 5432
                      and bool(db.pgconn.used_password) and identity is not None
                      and identity[:2] == (True, False)
                      and 160000 <= identity[2] < 170000, "AUTH_DB_IDENTITY")
                result = self.read_online(release, db)
                db.rollback()
                return result
        except psycopg.Error:
            # Do not propagate driver diagnostics/connection strings to health.
            raise RuntimeRegistryBlocked("BLOCKED_INPUT_CONTRACT:REGISTRY_AUTH_OR_DB") from None

    def read_sealed_for_health(self, release: ComponentRelease) -> RuntimeSelection:
        """Explicit offline health/recovery view; never a new financial permission."""
        before = self._read(release)
        raw_receipt, _, state = _projection(before[0], release)
        _need(self._read(release) == before, "SELECTED_DRIFT")
        return RuntimeSelection(
            release, raw_receipt,
            "DEGRADED_DB_UNAVAILABLE" if state == "SELECTED" else "DEGRADED_TRANSITION_PENDING",
            False,
        )

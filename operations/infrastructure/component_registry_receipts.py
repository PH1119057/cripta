"""Controller-local immutable receipts and crash-safe publication protocol.

No CLI, DB credentials, deployment or financial action. The existing release
lock must cover every write/reconcile call. The caller supplies the verified
controller-owned directory; it must not be a runtime-writable path. Candidate
files are staged before activation and never accepted as selected by themselves.
A durable pending fence spans the DB commit and atomic pointer publication.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

_MAX = 4 * 1024 * 1024
_ACTIVE = "active.json"
_PENDING = "pending.json"


class ReceiptBlocked(RuntimeError):
    pass


def need(ok: bool, code: str) -> None:
    if not ok:
        raise ReceiptBlocked("COMPONENT_REGISTRY_RECEIPT_" + code)


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ReceiptBlocked("COMPONENT_REGISTRY_RECEIPT_FORMAT") from exc
    need(isinstance(value, dict) and canonical(value) == raw, "FORMAT")
    return value


def index_bytes(generation: str, members: dict[str, dict[str, Any]]) -> bytes:
    need(isinstance(generation, str) and bool(generation) and bool(members),
         "INDEX_IDENTITY")
    return canonical({"schema": 1, "generation_id": generation, "members": members})


def _index_name(generation: str) -> str:
    return "index-" + digest(generation.encode("utf-8")) + ".json"


def _receipt_name(generation: str, component: str) -> str:
    return "receipt-" + digest(canonical([generation, component])) + ".json"


_LINEAGE_COMPONENTS = {
    "ENTRY_OBSERVER": "cripta-universal-entry-observer.service",
    "RUNTIME_RECOVERY_SUPERVISOR": "cripta-runtime-recovery-supervisor.service",
}


def _hex(value: Any, length: int) -> bool:
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{" + str(length) + "}", value) is not None


def _utc(value: Any) -> datetime:
    need(isinstance(value, str), "LINEAGE_TIME")
    try:
        result = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ReceiptBlocked("COMPONENT_REGISTRY_RECEIPT_LINEAGE_TIME") from exc
    need(result.utcoffset() == timedelta(0), "LINEAGE_TIME")
    return result


def validate_lineage_proof(proof: dict[str, Any]) -> None:
    """Validate the controller's immutable current-invocation evidence envelope.

    The protected collector, not these data fields alone, proves physical role,
    actor, contract, history, neighbors and the actual recovery event.
    """
    need(set(proof) == {
        "schema", "state", "component", "release", "prior_generation",
        "prior_receipt_sha256", "shadow_sha256", "reviewed_main", "inventory_sha256",
        "boot_id", "process", "selection_journal_sha256", "window", "role",
        "neighbors_sha256", "activation_authority", "financial_readiness",
    } and type(proof["schema"]) is int and proof["schema"] == 1
         and proof["state"] == "CURRENT_INVOCATION_ACCEPTED"
         and isinstance(proof["component"], str)
         and proof["component"] in _LINEAGE_COMPONENTS
         and proof["activation_authority"] is False
         and proof["financial_readiness"] == "NOT_CHECKED_HERE", "LINEAGE_SCOPE")
    component = proof["component"]
    release, process, window, role = (proof[key] for key in ("release", "process", "window", "role"))
    need(isinstance(release, dict) and set(release) == {
        "component_id", "release_id", "source_commit", "artifact_digest",
        "dependency_closure_digest",
    } and release["component_id"] == component and isinstance(release["release_id"], str)
         and bool(release["release_id"]) and _hex(release["source_commit"], 40)
         and all(_hex(release[key], 64) for key in ("artifact_digest", "dependency_closure_digest"))
         and isinstance(proof["prior_generation"], str) and bool(proof["prior_generation"])
         and _hex(proof["reviewed_main"], 40)
         and all(_hex(proof[key], 64) for key in (
             "prior_receipt_sha256", "shadow_sha256", "inventory_sha256",
             "selection_journal_sha256", "neighbors_sha256",
         )), "LINEAGE_IDENTITY")
    need(isinstance(proof["boot_id"], str)
         and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", proof["boot_id"])
         is not None and isinstance(process, dict) and set(process) == {
             "unit", "pid", "start_ticks", "n_restarts", "invocation_id",
         } and process["unit"] == _LINEAGE_COMPONENTS[component]
         and type(process["pid"]) is int and process["pid"] > 0
         and isinstance(process["start_ticks"], str) and process["start_ticks"].isdigit()
         and int(process["start_ticks"]) > 0
         and type(process["n_restarts"]) is int and process["n_restarts"] >= 0
         and _hex(process["invocation_id"], 32)
         and process["invocation_id"] != "0"*32, "LINEAGE_PROCESS")
    need(isinstance(window, dict) and set(window) == {
        "started_at", "ended_at", "seconds", "samples", "max_gap_seconds",
    } and type(window["seconds"]) in (int, float) and 1800 <= window["seconds"] <= 3300
         and type(window["samples"]) is int and window["samples"] >= 41
         and type(window["max_gap_seconds"]) in (int, float)
         and 0 < window["max_gap_seconds"] <= 45
         and window["seconds"] <= (window["samples"] - 1) * window["max_gap_seconds"] + 1,
         "LINEAGE_STABILITY")
    begin, end = _utc(window["started_at"]), _utc(window["ended_at"])
    need(abs((end-begin).total_seconds() - window["seconds"]) <= 5, "LINEAGE_CLOCK")
    need(isinstance(role, dict), "LINEAGE_ROLE")
    if component == "ENTRY_OBSERVER":
        need(set(role) == {
            "state", "source_session_id", "first_publication", "last_publication",
            "initial_checkpoint_sha256", "terminal_checkpoint_sha256",
            "history_preserved", "unique_owner_verified",
        } and role["state"] == "R06_PG_NO_ORDER_SOURCE_ONLY"
             and _hex(role["source_session_id"], 32)
             and type(role["first_publication"]) is int
             and type(role["last_publication"]) is int
             and 0 < role["first_publication"] < role["last_publication"]
             and _hex(role["initial_checkpoint_sha256"], 64)
             and _hex(role["terminal_checkpoint_sha256"], 64)
             and role["initial_checkpoint_sha256"] != role["terminal_checkpoint_sha256"]
             and role["history_preserved"] is True and role["unique_owner_verified"] is True,
             "LINEAGE_OBSERVER_ROLE")
    else:
        need(set(role) == {
            "state", "journal_sha256", "schema_sha256", "event_id", "release",
            "blocked_at", "recovered_at", "process_started_at", "first_mtime_ms",
            "last_mtime_ms", "liveness_max_age_seconds", "no_dispatch",
        } and role["state"] == "OBSERVE_ONLY" and _hex(role["journal_sha256"], 64)
             and _hex(role["schema_sha256"], 64) and _hex(role["release"], 40)
             and type(role["event_id"]) is int and role["event_id"] > 0
             and type(role["first_mtime_ms"]) is int and type(role["last_mtime_ms"]) is int
             and 0 < role["first_mtime_ms"] < role["last_mtime_ms"]
             and role["last_mtime_ms"] - role["first_mtime_ms"] >= 1770000
             and role["liveness_max_age_seconds"] == 60 and role["no_dispatch"] is True,
             "LINEAGE_RECOVERY_ROLE")
        need(_utc(role["process_started_at"]) <= _utc(role["blocked_at"])
             <= _utc(role["recovered_at"]) <= end, "LINEAGE_RECOVERY_EVENT_TIME")


class _ReceiptFiles:
    """File operations on a fixed, independently preflighted protected directory.

    No symlink following or runtime-writable receipt files. owner_uid is the
    trusted controller owner (root in production), not data from a receipt.
    A reader group is admitted only for the separate runtime projection.
    """

    def __init__(self, root: Path, *, owner_uid: int, reader_gid: int | None = None):
        self.root = root
        self.owner_uid = owner_uid
        self.reader_gid = reader_gid
        self.file_mode = 0o400 if reader_gid is None else 0o440

    @contextmanager
    def _directory(self) -> Iterator[int]:
        need(self.root.is_absolute() and self.root.resolve() == self.root, "DIRECTORY_PATH")
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            need(info.st_uid == self.owner_uid and info.st_mode & 0o022 == 0,
                 "DIRECTORY_OWNER_MODE")
            if self.reader_gid is not None:
                need(info.st_gid == self.reader_gid and stat.S_IMODE(info.st_mode) == 0o750,
                     "DELIVERY_DIRECTORY_MODE")
            yield fd
        finally:
            os.close(fd)

    def _read(self, name: str) -> bytes | None:
        with self._directory() as directory:
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
            except FileNotFoundError:
                return None
            except OSError as exc:
                raise ReceiptBlocked("COMPONENT_REGISTRY_RECEIPT_FILE_OPEN") from exc
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                need(stat.S_ISREG(info.st_mode) and info.st_uid == self.owner_uid
                     and stat.S_IMODE(info.st_mode) == self.file_mode and info.st_nlink == 1
                     and (self.reader_gid is None or info.st_gid == self.reader_gid)
                     and 0 < info.st_size <= _MAX, "FILE_OWNER_MODE")
                raw = handle.read(_MAX + 1)
                need(len(raw) == info.st_size, "FILE_CHANGED")
                return raw

    def _write(self, name: str, raw: bytes, *, immutable: bool) -> None:
        need(os.geteuid() == self.owner_uid and 0 < len(raw) <= _MAX, "WRITER")
        existing = self._read(name)
        if immutable and existing is not None:
            need(existing == raw, "IMMUTABLE_DRIFT")
            return
        with self._directory() as directory:
            temp = ".receipt-" + uuid4().hex
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    if self.reader_gid is not None:
                        os.fchown(handle.fileno(), self.owner_uid, self.reader_gid)
                    os.fchmod(handle.fileno(), self.file_mode)
                    os.fsync(handle.fileno())
                # The existing exclusive release lock serializes trusted
                # writers. Atomic rename avoids an extra hard link surviving
                # a crash between link() and unlink().
                os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temp, dir_fd=directory)
                except FileNotFoundError:
                    pass
                os.fsync(directory)
        need(self._read(name) == raw, "WRITE_READBACK")


class RuntimeReceiptDirectory(_ReceiptFiles):
    """Non-secret per-component projection, read-only to the admitted runtime group.

    Same-UID/group services are not confidential from one another. Only the
    controller may publish; this adapter never grants permissions or creates
    the directory. The caller must attest the fixed path and its ancestors.
    """

    def __init__(self, root: Path, *, owner_uid: int, reader_gid: int):
        super().__init__(root, owner_uid=owner_uid, reader_gid=reader_gid)

    def binding(self) -> dict[str, Any]:
        with self._directory() as fd:
            info = os.fstat(fd)
            return {"path": str(self.root), "uid": self.owner_uid, "gid": self.reader_gid,
                    "device": info.st_dev, "inode": info.st_ino}

    @staticmethod
    def _name(component: str) -> str:
        need(isinstance(component, str) and bool(component), "MEMBER_IDENTITY")
        return "component-" + digest(component.encode("utf-8")) + ".json"

    def publish(self, component: str, raw: bytes) -> None:
        need(os.geteuid() == self.owner_uid, "WRITER")
        name = self._name(component)
        if self._read(name) != raw:
            self._write(name, raw, immutable=False)
        need(self._read(name) == raw, "WRITE_READBACK")

    def read_component(
        self, component: str, loaded_release: dict[str, Any], *,
        db_member: dict[str, Any] | None, db_unavailable: bool = False,
    ) -> dict[str, Any]:
        name = self._name(component)
        raw = self._read(name)
        need(raw is not None, "NO_SELECTED_GENERATION")
        assert raw is not None
        body = parse(raw)
        need(body.get("schema") == 1 and body.get("component") == component,
             "MEMBER_IDENTITY")
        state = body.get("state")
        need(state != "BLOCKED", "TRANSITION_AFFECTED")
        need(state in ("SELECTED", "UNCHANGED"), "MEMBER_IDENTITY")
        receipt = body.get("receipt")
        members = body.get("db_members")
        need(isinstance(receipt, dict) and isinstance(members, list)
             and len(members) == (1 if state == "SELECTED" else 2)
             and receipt.get("schema") == 1 and receipt.get("release") == loaded_release
             and loaded_release.get("component_id") == component, "LOADED_IDENTITY")
        exact = {"generation_id": receipt.get("generation_id"), "release": loaded_release,
                 "receipt_digest": digest(canonical(receipt))}
        need(exact in members and all(isinstance(m, dict) and m.get("release") == loaded_release
                                     for m in members), "MEMBER_DIGEST")
        need((db_unavailable and db_member is None) or (
            not db_unavailable and db_member in members
        ), "DB_DIVERGENCE")
        need(self._read(name) == raw, "SELECTED_DRIFT")
        status = "DEGRADED_TRANSITION_PENDING" if state == "UNCHANGED" else (
            "DEGRADED_DB_UNAVAILABLE" if db_unavailable else "VERIFIED_DB_SELECTION"
        )
        return {"receipt": receipt, "control_plane": status, "db_unavailable": db_unavailable}


    def read_from_registry(
        self, component: str, loaded_release: dict[str, Any], db: Any, *,
        expected_database: str = "cripta",
    ) -> dict[str, Any]:
        """Verify one selected member using an independently admitted reader session.

        The view binds the authenticated DB role to its own component. No
        caller-supplied component selector, raw tables or writer access. The
        caller owns the connection identity, fresh transaction and timeout.
        An empty result or SQL error is not a DB-unavailable receipt.
        """
        rows = db.execute(
            "SELECT current_database(),generation_id,component_id,release_id,"
            "source_commit,artifact_digest,dependency_closure_digest,receipt_digest "
            "FROM component_registry.runtime_selected_member LIMIT 2"
        ).fetchmany(2)
        need(len(rows) == 1 and len(rows[0]) == 8, "DB_MEMBER")
        database, generation, component_id, release_id, source, artifact, closure, seal = rows[0]
        need(database == expected_database and component_id == component, "DB_MEMBER")
        member = {"generation_id": generation, "release": {
            "component_id": component_id, "release_id": release_id,
            "source_commit": source, "artifact_digest": artifact,
            "dependency_closure_digest": closure,
        }, "receipt_digest": seal}
        return self.read_component(component, loaded_release, db_member=member)


class ReceiptDirectory(_ReceiptFiles):
    """Controller-local journal; optional fixed runtime projection under the same lock."""

    def __init__(self, root: Path, *, owner_uid: int,
                 delivery: RuntimeReceiptDirectory | None = None):
        super().__init__(root, owner_uid=owner_uid)
        self.delivery = delivery

    def _delivery_binding(self, *, admit: bool = False) -> None:
        raw = self._read("delivery.json")
        if self.delivery is None:
            need(raw is None, "DELIVERY_BINDING")
            return
        need(self.delivery.owner_uid == self.owner_uid and self.delivery.root != self.root,
             "DELIVERY_BINDING")
        expected = canonical(self.delivery.binding())
        if admit and raw is None:
            self._write("delivery.json", expected, immutable=True)
        else:
            need(raw == expected, "DELIVERY_BINDING")

    @staticmethod
    def _projection_member(index: dict[str, Any], component: str) -> dict[str, Any]:
        return {"generation_id": index["generation_id"], **index["members"][component]}

    def _projection_rows(
        self, previous: bytes | None, candidate: bytes, *,
        selected: bytes | None, pending: bool,
    ) -> Iterator[tuple[str, bytes]]:
        before = parse(previous) if previous is not None else {"members": {}}
        after = parse(candidate)
        current = parse(selected) if selected is not None else {"members": {}}
        for component in sorted(set(before["members"]) | set(after["members"])):
            projection: dict[str, Any] = {"schema": 1, "component": component,
                                          "state": "BLOCKED"}
            if pending and component in before["members"]:
                release = before["members"][component]["release"]
                try:
                    proof = self.read_component(component, release, db_index=previous)
                except ReceiptBlocked as exc:
                    if str(exc) != "COMPONENT_REGISTRY_RECEIPT_TRANSITION_AFFECTED":
                        raise
                else:
                    projection.update(state="UNCHANGED", receipt=proof["receipt"], db_members=[
                        self._projection_member(before, component),
                        self._projection_member(after, component),
                    ])
            elif not pending and component in current["members"]:
                release = current["members"][component]["release"]
                receipt = self._pending_member(current, component, release)
                projection.update(state="SELECTED", receipt=receipt,
                                  db_members=[self._projection_member(current, component)])
            yield component, canonical(projection)

    def _publish_projection(self, previous: bytes | None, candidate: bytes,
                            *, selected: bytes | None, pending: bool) -> None:
        self._delivery_binding()
        if self.delivery is None:
            return
        for component, raw in self._projection_rows(
            previous, candidate, selected=selected, pending=pending,
        ):
            self.delivery.publish(component, raw)
        self._delivery_binding()

    def verify_delivery_fence(self, previous: bytes | None, candidate: bytes) -> None:
        """Recheck all scoped fences immediately before the registry DB commit."""
        self._delivery_binding()
        if self.delivery is None:
            return
        for component, raw in self._projection_rows(
            previous, candidate, selected=previous, pending=True,
        ):
            need(self.delivery._read(self.delivery._name(component)) == raw,
                 "DELIVERY_FENCE_INCOMPLETE")
        self._delivery_binding()

    def verify_selected_delivery(self, index: bytes) -> None:
        """Independently re-read all selected projections, including file attributes."""
        need(self.active() == index and self.pending() is None, "SELECTED_DRIFT")
        self._delivery_binding()
        if self.delivery is not None:
            for component, raw in self._projection_rows(
                None, index, selected=index, pending=False,
            ):
                need(self.delivery._read(self.delivery._name(component)) == raw,
                     "SELECTED_DELIVERY_DRIFT")
            self._delivery_binding()
        need(self.active() == index and self.pending() is None, "SELECTED_DRIFT")

    def active(self) -> bytes | None:
        return self._read(_ACTIVE)

    def pending(self) -> bytes | None:
        return self._read(_PENDING)

    def record_initial_shadow(
        self, index: bytes, *, inventory_sha256: str,
        physical_inventory: tuple[Mapping[str, Any], ...],
        legacy: tuple[tuple[str, str, str], ...],
        r06_equality: tuple[Mapping[str, Any], ...],
        market_shadow: tuple[Mapping[str, Any], ...] = (),
        health_shadow: tuple[Mapping[str, Any], ...] = (),
        account_shadow: tuple[Mapping[str, Any], ...] = (),
        baseline_shadow: tuple[Mapping[str, Any], ...] = (),
        private_proof_shadow: tuple[Mapping[str, Any], ...] = (),
        remaining_endpoint_shadow: tuple[Mapping[str, Any], ...] = (),
        observation_index: bytes | None = None,
    ) -> str:
        """Immutable controller audit of independently admitted initial shadow.

        Keep observations on retries (market checkpoints can advance), never
        rewrite an earlier record. Content address binds generation and index,
        and protected file readback precedes registry prepare. No selection,
        runtime projection or authorization is changed by this audit.
        """
        value = parse(index)
        need(self.pending() is None and self.active() is None, "INITIAL_SHADOW_SCOPE")
        need(isinstance(inventory_sha256, str) and len(inventory_sha256) == 64
             and all(c in "0123456789abcdef" for c in inventory_sha256),
             "INITIAL_SHADOW_INVENTORY")
        need(bool(physical_inventory) and digest(canonical(physical_inventory)) == inventory_sha256
             and len(physical_inventory) == len(value["members"])
             and {row.get("component") for row in physical_inventory} == set(value["members"]),
             "INITIAL_SHADOW_PHYSICAL_INVENTORY")
        for row in physical_inventory:
            release = value["members"][row["component"]]["release"]
            need(row.get("source_commit") == release["source_commit"]
                 and row.get("artifact_digest") == release["artifact_digest"]
                 and row.get("dependency_digest") == release["dependency_closure_digest"],
                 "INITIAL_SHADOW_PHYSICAL_RELEASE")
        need(bool(legacy) and len({(r[0], r[1]) for r in legacy}) == len(legacy)
             and all(len(r) == 3 and r[0] in value["members"] for r in legacy),
             "INITIAL_SHADOW_LANES")
        observation = parse(observation_index) if observation_index is not None else value
        need(observation.get("generation_id") == value["generation_id"]
             and set(observation.get("members", {})) == set(value["members"])
             and all(observation["members"][c]["release"] == member["release"]
                     for c, member in value["members"].items()), "INITIAL_SHADOW_OBSERVATION_SCOPE")
        raw = canonical({
            "schema": 1, "generation_id": value["generation_id"],
            "index_digest": digest(index), "inventory_sha256": inventory_sha256,
            "physical_inventory": physical_inventory,
            "legacy": legacy, "r06_equality": r06_equality, "market_shadow": market_shadow,
            "health_shadow": health_shadow, "account_shadow": account_shadow,
            "baseline_shadow": baseline_shadow,
            **({"private_proof_shadow": private_proof_shadow} if private_proof_shadow else {}),
            **({"remaining_endpoint_shadow": remaining_endpoint_shadow}
               if remaining_endpoint_shadow else {}),
            **({"observation_index": observation, "observation_index_digest": digest(canonical(observation))}
               if observation != value else {}),
            "activation_authority": False,
        })
        key = digest(raw)
        self._write("initial-shadow-" + key + ".json", raw, immutable=True)
        return key

    def transition_phase(self, request: str, phase: str) -> bytes | None:
        """Immutable controller journal, separate from runtime receipt delivery."""
        need(re.fullmatch(r"[0-9a-f]{64}", request) is not None
             and phase in ("intent", "fenced", "physical", "commit-intent", "terminal"),
             "TRANSITION_JOURNAL_SCOPE")
        return self._read("transition-" + request + "-" + phase + ".json")

    def record_transition_phase(self, request: str, phase: str, value: bytes) -> None:
        self.transition_phase(request, phase)
        parse(value)
        self._write("transition-" + request + "-" + phase + ".json", value, immutable=True)

    def _lineage_prior(self, proof: dict[str, Any]) -> None:
        validate_lineage_proof(proof)
        raw = self._read(_index_name(proof["prior_generation"]))
        need(raw is not None, "LINEAGE_PRIOR_INDEX")
        assert raw is not None
        index = parse(raw)
        component = proof["component"]
        body = self._pending_member(index, component, proof["release"])
        need(index["members"][component]["receipt_digest"] == proof["prior_receipt_sha256"]
             and body.get("admission", {}).get("status") == "TRANSITIONAL_ACCEPTED"
             and body["admission"].get("lineage") == "TRANSITIONAL_UNVERIFIED",
             "LINEAGE_PRIOR_ADMISSION")

    def record_lineage_proof(self, raw: bytes) -> str:
        """Seal independently collected role evidence before registry prepare."""
        proof = parse(raw)
        self._lineage_prior(proof)
        active = self.active()
        need(active is not None and self.pending() is None, "LINEAGE_PRIOR_SELECTION")
        assert active is not None
        need(parse(active)["generation_id"] == proof["prior_generation"]
             and parse(active)["members"][proof["component"]]["receipt_digest"]
             == proof["prior_receipt_sha256"], "LINEAGE_PRIOR_SELECTION")
        self.verify_index(active)
        key = digest(raw)
        self._write("lineage-" + key + ".json", raw, immutable=True)
        need(self.read_lineage_proof(key, proof["release"]) == proof, "LINEAGE_READBACK")
        return key

    def read_lineage_proof(self, key: str, release: dict[str, Any]) -> dict[str, Any]:
        need(_hex(key, 64), "LINEAGE_PROOF_DIGEST")
        raw = self._read("lineage-" + key + ".json")
        need(raw is not None and digest(raw) == key, "LINEAGE_PROOF_MISSING_OR_DRIFT")
        assert raw is not None
        proof = parse(raw)
        self._lineage_prior(proof)
        need(proof["release"] == release, "LINEAGE_PROOF_RELEASE")
        return proof

    def stage(self, index: bytes, receipts: dict[str, bytes]) -> None:
        need(self.pending() is None, "RECONCILE_REQUIRED")
        value = parse(index)
        generation = value["generation_id"]
        need(set(receipts) == set(value["members"]), "MEMBER_SET")
        for component, raw in sorted(receipts.items()):
            member = value["members"][component]
            body = parse(raw)
            need(body["generation_id"] == generation and body["release"] == member["release"]
                 and body["release"]["component_id"] == component
                 and digest(raw) == member["receipt_digest"], "CANDIDATE_IDENTITY")
            self._write(_receipt_name(generation, component), raw, immutable=True)
        self._write(_index_name(generation), index, immutable=True)
        self.verify_index(index)

    def verify_index(self, index: bytes) -> None:
        value = parse(index)
        generation = value["generation_id"]
        need(self._read(_index_name(generation)) == index, "INDEX_DRIFT")
        for component, member in value["members"].items():
            raw = self._read(_receipt_name(generation, component))
            need(raw is not None and digest(raw) == member["receipt_digest"],
                 "MEMBER_DIGEST")
            assert raw is not None
            body = parse(raw)
            need(body["generation_id"] == generation and body["release"] == member["release"]
                 and body["release"]["component_id"] == component, "MEMBER_IDENTITY")
            if "lineage_proof_sha256" in body:
                need("admission" not in body, "LINEAGE_ADMISSION_CONFLICT")
                self.read_lineage_proof(body["lineage_proof_sha256"], member["release"])

    def begin(self, previous: bytes | None, candidate: bytes) -> bytes:
        """Fence must reach durable storage BEFORE the controller changes DB selection."""
        need(self.pending() is None and self.active() == previous, "SELECTED_DRIFT")
        self.verify_index(candidate)
        if previous is not None:
            self.verify_index(previous)
        next_id = parse(candidate)["generation_id"]
        prior_id = parse(previous)["generation_id"] if previous is not None else None
        need(next_id != prior_id, "GENERATION_REUSE")
        marker = canonical({
            "schema": 1, "previous_generation": prior_id,
            "previous_index_digest": digest(previous) if previous is not None else None,
            "candidate_generation": next_id, "candidate_index_digest": digest(candidate),
        })
        self._delivery_binding(admit=True)
        self._write(_PENDING, marker, immutable=True)
        self._publish_projection(previous, candidate, selected=previous, pending=True)
        self.verify_delivery_fence(previous, candidate)
        return marker

    def resume_begin(self, previous: bytes, candidate: bytes) -> None:
        """Finish interrupted delivery before any physical activation.

        The caller must hold the release lock and have independently verified
        the PREPARED DB candidate, unchanged physical prior and lack of a
        durable fenced phase. Never use this after actuator admission.
        """
        marker = canonical({
            "schema": 1, "previous_generation": parse(previous)["generation_id"],
            "previous_index_digest": digest(previous),
            "candidate_generation": parse(candidate)["generation_id"],
            "candidate_index_digest": digest(candidate),
        })
        need(self.active() == previous and self.pending() == marker,
             "RESUME_FENCE_IDENTITY")
        self.verify_index(previous)
        self.verify_index(candidate)
        try:
            self.verify_delivery_fence(previous, candidate)
        except ReceiptBlocked as exc:
            if str(exc) != "COMPONENT_REGISTRY_RECEIPT_DELIVERY_FENCE_INCOMPLETE":
                raise
            self._publish_projection(previous, candidate, selected=previous, pending=True)
            self.verify_delivery_fence(previous, candidate)
        need(self.active() == previous and self.pending() == marker,
             "RESUME_FENCE_IDENTITY")

    def _clear(self, marker: bytes) -> None:
        need(os.geteuid() == self.owner_uid and self.pending() == marker, "FENCE_DRIFT")
        with self._directory() as directory:
            os.unlink(_PENDING, dir_fd=directory)
            os.fsync(directory)

    def reconcile(self, *, db_active: bytes | None, candidate_state: str) -> str:
        """Caller must read actual DB under the same release lock/transaction.

        Unknown DB outcome is not a parameter value: do not call on failed DB
        read. Pending remains durable until independently observed identity.
        """
        self._delivery_binding()
        marker = self.pending()
        need(marker is not None, "NO_PENDING")
        assert marker is not None
        value = parse(marker)
        candidate = self._read(_index_name(value["candidate_generation"]))
        need(candidate is not None and digest(candidate) == value["candidate_index_digest"],
             "CANDIDATE_DRIFT")
        assert candidate is not None
        prior_id = value["previous_generation"]
        previous = self._read(_index_name(prior_id)) if prior_id is not None else None
        need((previous is None and prior_id is None
              and value["previous_index_digest"] is None)
             or (previous is not None and digest(previous) == value["previous_index_digest"]),
             "PREVIOUS_DRIFT")
        self.verify_index(candidate)
        if previous is not None:
            self.verify_index(previous)
        if db_active == candidate and candidate_state == "ACTIVE":
            need(self.active() in (previous, candidate), "SELECTED_DRIFT")
            self._write(_ACTIVE, candidate, immutable=False)
            self._publish_projection(previous, candidate, selected=candidate, pending=False)
            self._clear(marker)
            return "ACTIVATED"
        if db_active == previous and candidate_state == "PREPARED":
            need(self.active() == previous, "SELECTED_DRIFT")
            self._publish_projection(previous, candidate, selected=previous, pending=False)
            self._clear(marker)
            return "NOT_ACTIVATED"
        raise ReceiptBlocked("COMPONENT_REGISTRY_RECEIPT_DB_DIVERGENCE")

    def read_selected(
        self, component: str, loaded_release: dict[str, Any], *,
        db_index: bytes | None, db_unavailable: bool = False,
    ) -> dict[str, Any]:
        """One component receipt; no inferred permission or financial readiness."""
        need(self.pending() is None, "RECONCILE_REQUIRED")
        active = self.active()
        need(active is not None, "NO_SELECTED_GENERATION")
        assert active is not None
        need((db_unavailable and db_index is None)
             or (not db_unavailable and db_index == active), "DB_DIVERGENCE")
        value = parse(active)
        generation = value["generation_id"]
        need(self._read(_index_name(generation)) == active, "INDEX_DRIFT")
        member = value["members"].get(component)
        need(member is not None and member["release"] == loaded_release
             and loaded_release.get("component_id") == component, "LOADED_IDENTITY")
        raw = self._read(_receipt_name(generation, component))
        need(raw is not None and digest(raw) == member["receipt_digest"], "MEMBER_DIGEST")
        assert raw is not None
        body = parse(raw)
        need(body["generation_id"] == generation and body["release"] == loaded_release,
             "MEMBER_IDENTITY")
        need(self.active() == active and self.pending() is None, "SELECTED_DRIFT")
        return {"receipt": body, "control_plane": (
            "DEGRADED_DB_UNAVAILABLE" if db_unavailable else "VERIFIED_DB_SELECTION"
        )}

    def _pending_index(self, marker: dict[str, Any], role: str) -> bytes:
        generation = marker.get(role + "_generation")
        need(isinstance(generation, str) and bool(generation), "RECONCILE_REQUIRED")
        raw = self._read(_index_name(generation))
        need(raw is not None and digest(raw) == marker.get(role + "_index_digest"),
             "INDEX_DRIFT")
        assert raw is not None
        value = parse(raw)
        need(value.get("schema") == 1 and value.get("generation_id") == generation
             and isinstance(value.get("members"), dict), "INDEX_IDENTITY")
        return raw

    def _pending_member(
        self, index: dict[str, Any], component: str, loaded_release: dict[str, Any],
    ) -> dict[str, Any]:
        member = index["members"].get(component)
        need(member is not None and member["release"] == loaded_release
             and loaded_release.get("component_id") == component, "TRANSITION_AFFECTED")
        generation = index["generation_id"]
        raw = self._read(_receipt_name(generation, component))
        need(raw is not None and digest(raw) == member["receipt_digest"], "MEMBER_DIGEST")
        assert raw is not None
        body = parse(raw)
        need(body.get("schema") == 1 and body.get("generation_id") == generation
             and body.get("release") == loaded_release
             and isinstance(body.get("resolutions"), list), "MEMBER_IDENTITY")
        return body

    def read_component(
        self, component: str, loaded_release: dict[str, Any], *,
        db_index: bytes | None, db_unavailable: bool = False,
    ) -> dict[str, Any]:
        """Controller-local proof for scoped receipt delivery, not release admission.

        Keep the global writer fence. During a transition only an unchanged
        component with unchanged direct inputs can read its already selected
        receipt. Never promote a staged receipt or grant financial readiness.
        The eventual runtime delivery adapter must preserve this distinction.
        """
        pending = self.pending()
        if pending is None:
            return self.read_selected(component, loaded_release, db_index=db_index,
                                      db_unavailable=db_unavailable)
        marker = parse(pending)
        need(marker.get("schema") == 1 and set(marker) == {
            "schema", "previous_generation", "previous_index_digest",
            "candidate_generation", "candidate_index_digest",
        } and marker["previous_generation"] != marker["candidate_generation"],
             "RECONCILE_REQUIRED")
        previous = self._pending_index(marker, "previous")
        candidate = self._pending_index(marker, "candidate")
        active = self.active()
        need(active in (previous, candidate), "SELECTED_DRIFT")
        need((db_unavailable and db_index is None) or (
            not db_unavailable and db_index in (previous, candidate)
            and (active == previous or db_index == candidate)
        ), "DB_DIVERGENCE")
        before, after = parse(previous), parse(candidate)
        old = self._pending_member(before, component, loaded_release)
        new = self._pending_member(after, component, loaded_release)
        # Generation IDs change even for unaffected members. All other sealed
        # evidence, including required contracts and resolution, must match.
        need({k: v for k, v in old.items() if k != "generation_id"}
             == {k: v for k, v in new.items() if k != "generation_id"},
             "TRANSITION_AFFECTED")
        for resolution in old["resolutions"]:
            requirement = resolution.get("requirement", {})
            provider = requirement.get("provider_component_id")
            need(isinstance(provider, str) and bool(provider), "MEMBER_IDENTITY")
            prior_member = before["members"].get(provider)
            next_member = after["members"].get(provider)
            prior_release = prior_member["release"] if prior_member else None
            next_release = next_member["release"] if next_member else None
            need(prior_release == next_release, "TRANSITION_AFFECTED")
        # Do not read any unrelated receipt. The writer still verifies the
        # complete graph before activation. Recheck the pointer and fence.
        need(self.active() == active and self.pending() == pending, "SELECTED_DRIFT")
        return {"receipt": old if active == previous else new,
                "control_plane": "DEGRADED_TRANSITION_PENDING",
                "db_unavailable": db_unavailable}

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
import stat
from collections.abc import Iterator
from contextlib import contextmanager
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


class ReceiptDirectory:
    """File operations on a fixed, independently preflighted protected directory.

    No symlink following or runtime-writable receipt files. owner_uid is the
    trusted controller owner (root in production), not data from a receipt.
    Runtime distribution/ACL is a separate adapter responsibility.
    """

    def __init__(self, root: Path, *, owner_uid: int):
        self.root = root
        self.owner_uid = owner_uid

    @contextmanager
    def _directory(self) -> Iterator[int]:
        need(self.root.is_absolute() and self.root.resolve() == self.root, "DIRECTORY_PATH")
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            need(info.st_uid == self.owner_uid and info.st_mode & 0o022 == 0,
                 "DIRECTORY_OWNER_MODE")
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
                     and stat.S_IMODE(info.st_mode) == 0o400 and info.st_nlink == 1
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
                    os.fchmod(handle.fileno(), 0o400)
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

    def active(self) -> bytes | None:
        return self._read(_ACTIVE)

    def pending(self) -> bytes | None:
        return self._read(_PENDING)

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
        self._write(_PENDING, marker, immutable=True)
        return marker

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
            self._clear(marker)
            return "ACTIVATED"
        if db_active == previous and candidate_state == "PREPARED":
            need(self.active() == previous, "SELECTED_DRIFT")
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

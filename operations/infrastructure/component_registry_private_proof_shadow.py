"""Receipt-bound source audit of the initial Private proof migration.

This is a diagnostic, NOT a signed endpoint attestor. The source bytes of
both account workers and the relevant consumer are independently collected
by the controller. A known mixed-version parser divergence is not a waiver.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime
from typing import Any

from bybit_workbench.component_compatibility_registry import (
    ComponentRelease,
    ResolutionState,
    resolve_receipt_input,
)
from bybit_workbench.p90_component_contracts import PRIVATE_PROOF

_IPC = "src/bybit_workbench/universal_exit/p90l90_real_private_ipc.py"
_LEGACY = "0749dc60de8f7609a2307e1fa55121d9875f618b"
_PROVIDER = "06546fce2b2520c14865d6bbd7eb1671eb7f59a4"
_WRITER = "operations/connectivity/private_runtime.py"
_FLAT = "src/bybit_workbench/universal_exit/p90l90_real_flat_account.py"
_RECOVERY = "src/bybit_workbench/universal_exit/p90l90_real_recovery_account.py"
_SHARED = {
    "src/bybit_workbench/strategy_position.py": "afd3d77c024505a5aa29b5a0072c7c5f69a4e833",
    "src/bybit_workbench/universal_entry/transport_continuity.py":
        "018b1beaf67c824322af4f47375397691d06508f",
    "src/bybit_workbench/universal_entry/p90l90_real_source_epoch_start.py":
        "79c808838a2c871b8368ff6628eae8cbe3a03ae6",
    "src/bybit_workbench/universal_exit/p90l90_real_observation.py":
        "9bcc47f0c56edf74bfe9f2c0ee621ecad6ca134c",
    _RECOVERY: "f1a242de9b2285ebfa7ca62fc48367ef23baba2f",
}
_PROVIDER_FILES = {
    **_SHARED,
    _IPC: _PROVIDER,
    _WRITER: "a53905258d96bebe3b7fc83c458b09af7d3cfdd4",
    _FLAT: "6257a703e64995dc9192b51bbaad7dbe1a64e510",
}
_CONSUMER_FILES = {
    "ENTRY_OBSERVER": {
        **_SHARED,
        _IPC: _LEGACY,
        "src/bybit_workbench/universal_entry/p90l90_real_account_routes.py":
            "2f198d5ba42a31d01c9e251a60eadedf88513a78",
        "src/bybit_workbench/universal_entry/p90l90_real_open_restart.py":
            "335466becf2c39fdb82a470900ea1ef1da42a70e",
    },
    "EXIT": {
        **_SHARED,
        _IPC: _LEGACY,
        "operations/connectivity/universal_exit_consumer.py":
            "d0caf5ebaa9ddd62b8655f8696442a51df1e7f0d",
        "operations/connectivity/p90_real_independent_exit.py":
            "fc3543daac0835c75096d492167cb1d7892362e3",
        "operations/connectivity/p90_real_persistent_trail.py":
            "9d7d522d6f1efa240a8dfc86e49fe83dcab27c54",
        "operations/connectivity/p90_r06_exit_owner.py":
            "1ac968a6cdc66a9533d35c2d8de97c4d8136ea90",
    },
    "GATEWAY": {
        **_SHARED,
        _IPC: _LEGACY,
        "src/bybit_workbench/p90l90_real_prearm_evidence.py":
            "09b390e26bcd5a2faffca84ac34ff9a57a22ba33",
    },
}
# The installed Exit is the immutable published release selected by the
# controller.  Its source scope is one exact owner-file set, not a hash union
# with the earlier preinitial candidate.  Keep the source identity bound to
# this published release so later implementation drift cannot be admitted by
# the observation-only proof.
_EXIT_DIRECTED_COMMIT = "31936b0899b16b69d57af66b94a60c41ae350947"
_EXIT_DIRECTED_FILES = {
    "operations/connectivity/universal_exit_consumer.py":
        "d72f42caaae4262ae64f1e8504246fa4262c4cc2",
    "operations/connectivity/p90_real_independent_exit.py":
        "2783b187ccb9be841a2298f7ef190a0a11064108",
    "operations/connectivity/p90_real_persistent_trail.py":
        "495bffdf91e2a1007b5da656a7fc075af5a78dd8",
    "operations/connectivity/p90_r06_exit_owner.py":
        "3b60f595e81bbd206d3ea84fab8dd294f34dc544",
    "src/bybit_workbench/p90_exit_source_identity.py":
        "9a59064d3fe4808659e39f203e9b95142deac627",
}
_KINDS = {
    "ENTRY_OBSERVER": ("FLAT", "RECOVERY", "RECOVERY_POSITION"),
    "EXIT": ("TRADE", "CLOSED", "RECOVERY_POSITION"),
    "GATEWAY": ("FLAT",),
}
_KIND = "PRIVATE_PROOF_SOURCE_DIAGNOSTIC"
_WORKERS = ("PRIVATE_RUNTIME_MAIN", "PRIVATE_RUNTIME_SUB")


class PrivateProofShadowBlocked(RuntimeError):
    pass


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise PrivateProofShadowBlocked("PRIVATE_PROOF_SHADOW_" + reason)


def _blob(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def private_proof_lanes() -> frozenset[tuple[str, str]]:
    return frozenset((name, "private-proof") for name in _KINDS)


def source_blobs(
    consumer: str, client_blob: str | None = None, *, source_commit: str | None = None,
) -> dict[tuple[str, str], str]:
    """Fixed byte-review scope selected by the physically attested artifact."""
    _need(consumer in _CONSUMER_FILES, "CONSUMER_SCOPE")
    files = dict(_CONSUMER_FILES[consumer])
    if consumer == "EXIT" and source_commit == _EXIT_DIRECTED_COMMIT:
        files.update(_EXIT_DIRECTED_FILES)
        files[_IPC] = _PROVIDER
        files[_FLAT] = _PROVIDER_FILES[_FLAT]
    if client_blob is not None:
        _need(client_blob in (files[_IPC], _PROVIDER), "CLIENT_SOURCE")
        files[_IPC] = client_blob
        if client_blob == _PROVIDER:
            files[_FLAT] = _PROVIDER_FILES[_FLAT]
    return {
        **{(consumer, path): blob for path, blob in files.items()},
        **{(worker, path): blob for worker in _WORKERS
           for path, blob in _PROVIDER_FILES.items()},
    }


def _row(
    consumer: ComponentRelease, provider: ComponentRelease, receipt: bytes,
    checked_at: datetime, client_blob: str | None = None,
) -> dict[str, Any]:
    name = consumer.component_id
    _need(provider.component_id == "PRIVATE_RUNTIME" and name in _KINDS, "SCOPE")
    _need(checked_at.utcoffset() is not None, "CLOCK")
    try:
        body = json.loads(receipt)
        _need(isinstance(body, dict) and _canonical(body) == receipt, "RECEIPT_FORMAT")
    except (ValueError, TypeError, UnicodeError) as exc:
        raise PrivateProofShadowBlocked("PRIVATE_PROOF_SHADOW_RECEIPT_FORMAT") from exc
    decision = resolve_receipt_input(
        receipt=body, consumer=consumer,
        requirement=PRIVATE_PROOF.requires(consumer, "private-proof", "PRIVATE_RUNTIME"),
    )
    _need(decision.state == ResolutionState.COMPATIBLE and decision.provider == provider,
          "SELECTED_PROVIDER")
    blobs = source_blobs(name, client_blob, source_commit=consumer.source_commit)
    client_blob = blobs[(name, _IPC)]
    return {
        "evidence_kind": _KIND, "consumer": name, "lane": "private-proof",
        "contract_id": PRIVATE_PROOF.contract_id, "generation_id": decision.generation_id,
        "consumer_release": asdict(consumer), "provider_release": asdict(provider),
        "receipt_sha256": hashlib.sha256(receipt).hexdigest(),
        "source_blobs": [[c, p, b] for (c, p), b in sorted(blobs.items())],
        "client_blob": client_blob,
        "reviewed_kinds": list(_KINDS[name]), "checked_at": checked_at.isoformat(),
        "source_review": "EXACT_BYTES", "endpoint_compatibility": "NOT_VERIFIED",
        "known_parser_gap": (
            "LEGACY_FLAT_CONTRADICTORY_FRAME_ACCEPTED"
            if "FLAT" in _KINDS[name] and client_blob != _PROVIDER
            else "NONE_ESTABLISHED_FOR_POSITION_PATH" if "FLAT" not in _KINDS[name]
            else "KNOWN_FLAT_CONTRADICTION_REJECTED"
        ),
        "signed_exchange_proof": "NOT_CHECKED_HERE",
        "trading_effect": "NONE", "activation_authority": False,
    }


def attest_private_proof_sources(
    *, consumer: ComponentRelease, provider: ComponentRelease, receipt: bytes,
    installed_sources: Mapping[tuple[str, str], bytes],
    reviewed_sources: Mapping[tuple[str, str], bytes], observed_at: datetime,
) -> dict[str, Any]:
    """Bind exact reviewed source to one receipt, not to a shared legacy cohort.

    Both physical Private workers are required separately. No IPC call, status
    write, synthetic account proof, live signed GET or financial gate is used.
    The known FLAT divergence is established by the exact mixed-version tests;
    it must not be silently treated as compatibility just because v1 matches.
    """
    client_key = (consumer.component_id, _IPC)
    _need(client_key in installed_sources, "SOURCE_SCOPE")
    client_blob = _blob(installed_sources[client_key])
    expected = source_blobs(consumer.component_id, client_blob,
                            source_commit=consumer.source_commit)
    _need(set(installed_sources) == set(reviewed_sources) == set(expected),
          "SOURCE_SCOPE")
    _need(all(installed_sources[key] == reviewed_sources[key]
              and _blob(installed_sources[key]) == blob
              for key, blob in expected.items()), "SOURCE_IDENTITY")
    return _row(consumer, provider, receipt, observed_at, client_blob)


def verify_private_proof_source_audit(
    plan: Any, reviewed_lanes: frozenset[tuple[str, str]],
    evidence: tuple[Mapping[str, Any], ...],
) -> None:
    """Verify diagnostic binding, never convert a source audit to endpoint proof."""
    from component_registry_receipts import parse

    scope = private_proof_lanes() & reviewed_lanes
    members = parse(plan.index)["members"]
    receipts = dict(plan.receipts)
    seen = set()
    checked = None
    for row in evidence:
        _need(isinstance(row, Mapping), "EVIDENCE_FORMAT")
        name = row.get("consumer")
        _need(isinstance(name, str), "EVIDENCE_SCOPE")
        key = (name, "private-proof")
        _need(key in scope and key not in seen, "EVIDENCE_SCOPE")
        _need(name in members and "PRIVATE_RUNTIME" in members and name in receipts,
              "MEMBER_SCOPE")
        raw = receipts[name]
        _need(hashlib.sha256(raw).hexdigest() == members[name]["receipt_digest"],
              "RECEIPT_DIGEST")
        try:
            at = datetime.fromisoformat(row["checked_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PrivateProofShadowBlocked("PRIVATE_PROOF_SHADOW_CLOCK") from exc
        _need(checked is None or checked == at, "SNAPSHOT_SPLIT")
        checked = at
        expected = _row(
            ComponentRelease(**members[name]["release"]),
            ComponentRelease(**members["PRIVATE_RUNTIME"]["release"]), raw, at,
            row.get("client_blob"),
        )
        _need(expected["generation_id"] == plan.generation_id and row == expected,
              "EVIDENCE_IDENTITY")
        seen.add(key)
    _need(seen == scope, "EVIDENCE_COVERAGE")


def require_private_proof_endpoint_attestation(
    reviewed_lanes: frozenset[tuple[str, str]],
) -> None:
    """Initial admission cannot infer signed-proof compatibility from catalogue alone.

    Retained for callers that have no endpoint evidence. Do not allow a
    COMPATIBLE flag to bypass independent endpoint verification.
    This guard applies only to initial registry construction, not running
    components, existing Exit/Entry gates or normal IPC requests.
    """
    _need(not (private_proof_lanes() & reviewed_lanes), "ENDPOINT_ATTESTATION_NOT_IMPLEMENTED")

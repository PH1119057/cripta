"""Initial directed account-generation parity, without financial admission.

The controller independently verifies actual loaded artifacts and supplies
exact installed and Git-reviewed source bytes. This snapshot does not
acquire a dispatch lock, execute a request, call Exchange, or certify FLAT.
Production admission keeps its original lock, mode and all financial gates.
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
from bybit_workbench.p90_component_contracts import PRIVATE_ACCOUNT

_ACCOUNT_READER = "src/bybit_workbench/account_state_generation.py"
_ENTRY_READER = "operations/connectivity/universal_entry_consumer.py"
_GATEWAY_READER = "src/bybit_workbench/p90l90_real_prearm_evidence.py"
_PRIVATE_WRITER = "operations/connectivity/private_runtime.py"
_SHARED_BLOB = "38001bf0e1b23d462c1d5554f72da88097ff96f9"
_SOURCE_BLOBS = {
    ("ENTRY_MAIN", _ACCOUNT_READER): _SHARED_BLOB,
    ("ENTRY_SUB", _ACCOUNT_READER): _SHARED_BLOB,
    ("GATEWAY", _ACCOUNT_READER): _SHARED_BLOB,
    ("ENTRY_MAIN", _ENTRY_READER): "bd3c02b0fdcd2592ea0b38a1c8f91fda876d8ea2",
    ("ENTRY_SUB", _ENTRY_READER): "bd3c02b0fdcd2592ea0b38a1c8f91fda876d8ea2",
    ("GATEWAY", _GATEWAY_READER): "09b390e26bcd5a2faffca84ac34ff9a57a22ba33",
    ("PRIVATE_RUNTIME", _PRIVATE_WRITER): "a53905258d96bebe3b7fc83c458b09af7d3cfdd4",
}
_ROUTES = {
    "ENTRY_MAIN": ("ta-2122c81ecff14f3b85b102db605212f7",
                   "ac-ed73de20410548d6841aeafa5f196f70", ("INJUSDT", "LTCUSDT")),
    "ENTRY_SUB": ("ta-853ac5fcd58185697396d33cd57459fa",
                  "ac-ec57819f875f1bfd929a382d6dc8a125", ("APTUSDT", "ARBUSDT", "DOTUSDT")),
}
_CONSUMERS = ("ENTRY_MAIN", "ENTRY_SUB", "GATEWAY")
_KIND = "PRIVATE_ACCOUNT_GENERATION_PARITY"


class AccountShadowBlocked(RuntimeError):
    pass


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise AccountShadowBlocked("ACCOUNT_SHADOW_" + reason)


def _blob(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def account_lanes() -> frozenset[tuple[str, str]]:
    return frozenset((component, "private-account") for component in _CONSUMERS)


def _read_account(connection: Any, component: str) -> dict[str, Any]:
    """Use the unchanged shared legacy generation reader and exact mode joins.

    The historical mode timestamp is evidence, not a new independent TTL
    veto. The ordinary generation-backed admission remains authoritative.
    """
    from bybit_workbench.account_state_generation import (
        AccountStateGenerationUnavailable,
        current_complete_account_state_generation,
    )

    account, connector, symbols = _ROUTES[component]
    try:
        generation = current_complete_account_state_generation(
            connection, account_ref="BYBIT:UNIFIED", trading_account_id=account,
            acquire_account_lock=False,
        )
    except AccountStateGenerationUnavailable as exc:
        raise AccountShadowBlocked("ACCOUNT_SHADOW_CURRENT_GENERATION") from exc
    _need(generation.trading_account_id == account and generation.account_ref == "BYBIT:UNIFIED"
          and generation.account_type == "UNIFIED", "ACCOUNT_IDENTITY")
    # The historical reader does not return the connector. Independently
    # re-read the exact generation row within the SAME immutable DB snapshot.
    rows = connection.execute(
        """SELECT account_connector_id,state,identity_status
             FROM runtime.account_state_generations
            WHERE generation_id=%s AND trading_account_id=%s AND account_ref=%s""",
        (generation.generation_id, account, "BYBIT:UNIFIED"),
    ).fetchall()
    _need(rows == [(connector, "COMPLETE", "PROVEN")], "GENERATION_CONNECTOR")
    modes = []
    for symbol in symbols:
        ref = generation.position_mode_refs.get(symbol)
        _need(bool(ref), "MODE_REF")
        rows = connection.execute(
            """SELECT instrument,account_ref,product_category,position_mode,position_idx,
                      observed_at,fresh_until,identity_status
                 FROM runtime.position_mode_states
                WHERE position_mode_state_ref=%s AND trading_account_id=%s
                  AND account_connector_id=%s""",
            (ref, account, connector),
        ).fetchall()
        _need(len(rows) == 1 and len(rows[0]) == 8, "MODE_ROW")
        instrument, account_ref, category, mode, index, observed, fresh, identity = rows[0]
        _need((instrument, account_ref, category, mode, index, identity) ==
              (symbol, "BYBIT:UNIFIED", "LINEAR", "ONE_WAY", 0, "PROVEN"), "MODE_IDENTITY")
        _need(isinstance(observed, datetime) and observed.utcoffset() is not None
              and isinstance(fresh, datetime) and fresh.utcoffset() is not None,
              "MODE_CLOCK")
        modes.append({"symbol": symbol, "ref": ref, "observed_at": observed.isoformat(),
                      "fresh_until": fresh.isoformat(), "mode": mode, "position_idx": index})
    # No balances, wallet payloads, raw driver diagnostics or signed UID
    # enter the immutable compatibility receipt.
    return {"account": account, "connector": connector, "generation": generation.generation_id,
            "started_at": generation.started_at.isoformat(),
            "completed_at": generation.completed_at.isoformat(), "modes": modes}


def _point(value: Mapping[str, Any], component: str) -> None:
    account, connector, symbols = _ROUTES[component]
    _need(set(value) == {"account", "connector", "generation", "started_at", "completed_at", "modes"}
          and value.get("account") == account and value.get("connector") == connector
          and isinstance(value.get("generation"), str) and bool(value["generation"]),
          "POINT_IDENTITY")
    try:
        started = datetime.fromisoformat(value["started_at"])
        completed = datetime.fromisoformat(value["completed_at"])
        _need(started.utcoffset() is not None and completed.utcoffset() is not None
              and started <= completed, "POINT_CLOCK")
        modes = value["modes"]
        _need(isinstance(modes, list) and len(modes) == len(symbols), "POINT_MODES")
        for symbol, row in zip(symbols, modes, strict=True):
            _need(isinstance(row, Mapping)
                  and set(row) == {"symbol", "ref", "observed_at", "fresh_until",
                                   "mode", "position_idx"}
                  and row["symbol"] == symbol and isinstance(row["ref"], str)
                  and bool(row["ref"]) and row["mode"] == "ONE_WAY"
                  and type(row["position_idx"]) is int and row["position_idx"] == 0,
                  "POINT_MODE_IDENTITY")
            observed = datetime.fromisoformat(row["observed_at"])
            fresh = datetime.fromisoformat(row["fresh_until"])
            _need(observed.utcoffset() is not None and fresh.utcoffset() is not None,
                  "POINT_MODE_CLOCK")
        _need(len({row["ref"] for row in modes}) == len(modes), "POINT_MODE_REF_SPLIT")
    except (KeyError, TypeError, ValueError) as exc:
        raise AccountShadowBlocked("ACCOUNT_SHADOW_POINT_FORMAT") from exc


def attest_private_account_generation(
    connection: Any, *, provider: ComponentRelease,
    consumers: Mapping[str, ComponentRelease], receipts: Mapping[str, bytes],
    installed_sources: Mapping[tuple[str, str], bytes],
    reviewed_sources: Mapping[tuple[str, str], bytes],
    observed_at: datetime,
) -> tuple[dict[str, Any], ...]:
    """Prove both exact account routes on the same read-only snapshot.

    Selected provider identity comes from the receipt, not a fabricated
    source_commit column on the historical account-state table.
    """
    _need(provider.component_id == "PRIVATE_RUNTIME"
          and set(consumers) == set(receipts) == set(_CONSUMERS)
          and all(name == release.component_id for name, release in consumers.items()),
          "SCOPE")
    _need(set(installed_sources) == set(reviewed_sources) == set(_SOURCE_BLOBS)
          and all(installed_sources[key] == reviewed_sources[key]
                  and _blob(installed_sources[key]) == expected
                  for key, expected in _SOURCE_BLOBS.items()), "SOURCE_IDENTITY")
    # All historical consumers import the identical unchanged implementation.
    # Verify the actual module supplying the call, not just the input bytes.
    import inspect

    from bybit_workbench import account_state_generation as reader
    from bybit_workbench.account_state_generation import current_complete_account_state_generation

    source = inspect.getsourcefile(reader)
    _need(source is not None, "LOADED_READER")
    from pathlib import Path

    assert source is not None
    _need(_blob(Path(source).read_bytes()) == _SOURCE_BLOBS[("ENTRY_MAIN", _ACCOUNT_READER)]
          and reader.current_complete_account_state_generation is
          current_complete_account_state_generation, "LOADED_READER")
    _need(observed_at.utcoffset() is not None, "CLOCK")
    _need(connection.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
          and connection.execute("SHOW transaction_read_only").fetchone() == ("on",),
          "ATOMIC_READ_ONLY")
    selected = {}
    generation = None
    for name, consumer in consumers.items():
        raw = receipts[name]
        body = json.loads(raw)
        _need(isinstance(body, dict) and _canonical(body) == raw, "RECEIPT_FORMAT")
        decision = resolve_receipt_input(
            receipt=body, consumer=consumer,
            requirement=PRIVATE_ACCOUNT.requires(consumer, "private-account", "PRIVATE_RUNTIME"),
        )
        _need(decision.state == ResolutionState.COMPATIBLE and decision.provider == provider
              and (generation is None or generation == decision.generation_id), "PROVIDER")
        generation = decision.generation_id
        selected[name] = hashlib.sha256(raw).hexdigest()
    # The legacy and directed consumers deliberately use the SAME historical
    # generation/mode reader. Selection adds provider proof, never a second
    # account-state algorithm. Re-read each consumer's actual account scope
    # in one snapshot; compare Gateway's two points with the scoped Entries.
    points = {component: _read_account(connection, component) for component in _ROUTES}
    gateway_points = {component: _read_account(connection, component) for component in _ROUTES}
    for component, point in points.items():
        _point(point, component)
        _need(gateway_points[component] == point, "DIVERGENCE")
    _need(points["ENTRY_MAIN"]["generation"] != points["ENTRY_SUB"]["generation"],
          "ACCOUNT_GENERATION_SPLIT")
    result = []
    for name in sorted(consumers):
        scope = tuple(_ROUTES) if name == "GATEWAY" else (name,)
        result.append({
            "evidence_kind": _KIND, "consumer": name, "lane": "private-account",
            "contract_id": PRIVATE_ACCOUNT.contract_id, "generation_id": generation,
            "consumer_release": asdict(consumers[name]), "provider_release": asdict(provider),
            "receipt_sha256": selected[name], "checked_at": observed_at.isoformat(),
            "source_blobs": [[c, p, b] for (c, p), b in sorted(_SOURCE_BLOBS.items())],
            "accounts": gateway_points if name == "GATEWAY" else {key: points[key] for key in scope},
            "legacy_state": "COMPATIBLE", "directed_state": "COMPATIBLE",
            "trading_effect": "NONE", "activation_authority": False,
        })
    return tuple(result)


def verify_private_account_shadow(
    plan: Any, legacy: Mapping[tuple[str, str], str],
    reviewed_lanes: frozenset[tuple[str, str]],
    evidence: tuple[Mapping[str, Any], ...],
) -> None:
    """All three lanes, exact receipt/provider and cross-consumer parity."""
    from component_registry_receipts import parse

    scope = account_lanes() & reviewed_lanes
    _need(not scope or scope == account_lanes(), "SCOPE")
    members = parse(plan.index)["members"]
    receipts = dict(plan.receipts)
    seen = set()
    points: dict[str, Mapping[str, Any]] = {}
    checked = None
    for row in evidence:
        _need(isinstance(row, Mapping), "EVIDENCE_FORMAT")
        name = row.get("consumer")
        _need(isinstance(name, str), "SCOPE")
        key = (name, "private-account")
        _need(key in scope and key not in seen and row.get("lane") == key[1], "SCOPE")
        consumer = ComponentRelease(**members[name]["release"])
        provider = ComponentRelease(**members["PRIVATE_RUNTIME"]["release"])
        raw = receipts[name]
        decision = resolve_receipt_input(
            receipt=parse(raw), consumer=consumer,
            requirement=PRIVATE_ACCOUNT.requires(consumer, key[1], "PRIVATE_RUNTIME"),
        )
        _need(row.get("evidence_kind") == _KIND
              and row.get("contract_id") == PRIVATE_ACCOUNT.contract_id
              and row.get("generation_id") == decision.generation_id == plan.generation_id
              and decision.state == ResolutionState.COMPATIBLE and decision.provider == provider
              and row.get("consumer_release") == asdict(consumer)
              and row.get("provider_release") == asdict(provider)
              and row.get("receipt_sha256") == members[name]["receipt_digest"]
              and row.get("receipt_sha256") == hashlib.sha256(raw).hexdigest()
              and row.get("source_blobs") ==
              [[c, p, b] for (c, p), b in sorted(_SOURCE_BLOBS.items())], "EVIDENCE_IDENTITY")
        _need(row.get("legacy_state") == row.get("directed_state") == legacy[key] == "COMPATIBLE"
              and row.get("trading_effect") == "NONE" and row.get("activation_authority") is False,
              "VERDICT")
        try:
            now = datetime.fromisoformat(row["checked_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AccountShadowBlocked("ACCOUNT_SHADOW_CLOCK") from exc
        _need(now.utcoffset() is not None and (checked is None or checked == now), "SNAPSHOT_SPLIT")
        checked = now
        accounts = row.get("accounts")
        _need(isinstance(accounts, Mapping)
              and set(accounts) == (set(_ROUTES) if name == "GATEWAY" else {name}), "ACCOUNT_SCOPE")
        assert isinstance(accounts, Mapping)
        for component, value in accounts.items():
            _need(isinstance(value, Mapping), "POINT_FORMAT")
            _point(value, component)
            _need(points.setdefault(component, value) == value, "SNAPSHOT_SPLIT")
        seen.add(key)
    _need(seen == scope, "COVERAGE")
    if scope:
        _need(points["ENTRY_MAIN"]["generation"] != points["ENTRY_SUB"]["generation"],
              "ACCOUNT_GENERATION_SPLIT")

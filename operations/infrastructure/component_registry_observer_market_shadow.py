"""Exact R06 Observer publication shadow; no bootstrap, history or trading proof."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from bybit_workbench.component_compatibility_registry import (
    ComponentRelease,
    ResolutionState,
    resolve_receipt_input,
)
from bybit_workbench.p90_component_contracts import MARKET_PUBLICATION

OBSERVER_MARKET_KIND = "R06_OBSERVER_MARKET_PIN_PARITY"
LANE = ("ENTRY_OBSERVER", "market-publication")
_SYMBOLS = ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")
_INTERVALS = ("5", "15")
_WORKER = "operations/monitoring/r06_pg_only_entry.py"
_READER = "src/bybit_workbench/market_data/entry_publication_reader.py"
_COMPAT = "src/bybit_workbench/universal_entry/p90l90_scoped_native_source.py"
_SCOPE = "operations/monitoring/r06_entry_publication_shadow_probe.py"
_ABI_PATHS = (
    "operations/monitoring/native_public_trade_source.py",
    "src/bybit_workbench/market_data/native_public_trade_journal.py",
    "src/bybit_workbench/market_identity.py",
    "operations/systemd/cripta-native-public-trade-source.service",
)
_SOURCE_BLOBS = {
    _WORKER: "63e5ca8de639e73f8a8ac67473cfaa4573352b70",
    _READER: "1405f183a37ebe88b774a82e082f7f6c6f348106",
    _COMPAT: "41c6fcf6fab68724f68beabfdb335b883d7be804",
    _SCOPE: "2ba83f1abe1ae01941490f3015971c687e750e23",
}

# The historical initial-generation shadow remains verifiable. The second
# exact worker blob changes only the bounded stale-source dispatch recovery;
# it is not a runtime release allowlist or substitute for reviewed Git bytes.
_STALE_SOURCE_RECOVERY_WORKER_BLOB = "ebbe0dcf27ccb6e949db6f981825c93efafb177d"


def source_blobs_match(blobs: Mapping[str, str]) -> bool:
    return (
        set(blobs) == set(_SOURCE_BLOBS)
        and all(blobs[path] == value for path, value in _SOURCE_BLOBS.items()
                if path != _WORKER)
        and blobs[_WORKER] in (_SOURCE_BLOBS[_WORKER], _STALE_SOURCE_RECOVERY_WORKER_BLOB)
    )


class ObserverMarketShadowBlocked(RuntimeError):
    pass


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise ObserverMarketShadowBlocked("OBSERVER_MARKET_SHADOW_" + reason)


def _blob(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _verify_pin(
    pin: Mapping[str, Any], *, provider: ComponentRelease, checked_at: datetime,
) -> tuple[str, int]:
    _need(set(pin) == {
        "publication_id", "source_session_id", "producer_release_commit",
        "as_of_second", "native_watermarks", "closed_refs", "history_verified",
    }, "PIN_FORMAT")
    epoch, publication = pin["source_session_id"], pin["publication_id"]
    _need(isinstance(epoch, str) and re.fullmatch(r"[0-9a-f]{32}", epoch) is not None
          and type(publication) is int and publication > 0
          and pin["producer_release_commit"] == provider.source_commit
          and pin["history_verified"] is False, "PIN_IDENTITY")
    try:
        as_of = datetime.fromisoformat(pin["as_of_second"])
        _need(as_of.utcoffset() == checked_at.utcoffset() == timedelta(0)
              and timedelta(0) <= checked_at - as_of <= timedelta(seconds=5), "PIN_AGE")
    except (KeyError, TypeError, ValueError) as exc:
        raise ObserverMarketShadowBlocked("OBSERVER_MARKET_SHADOW_CLOCK") from exc
    native, closed = pin["native_watermarks"], pin["closed_refs"]
    _need(isinstance(native, Mapping) and isinstance(closed, Mapping)
          and set(native) == set(closed) == set(_SYMBOLS), "PIN_SYMBOLS")
    for symbol in _SYMBOLS:
        watermark, refs = native[symbol], closed[symbol]
        _need(isinstance(watermark, Mapping)
              and all(type(watermark.get(k)) is int and watermark[k] >= 0
                      for k in ("frame_number", "frame_index", "exchange_sequence"))
              and isinstance(watermark.get("exec_id"), str) and bool(watermark["exec_id"])
              and isinstance(refs, Mapping) and set(refs) == set(_INTERVALS), "PIN_REFS")
        try:
            stamps = [datetime.fromisoformat(refs[k]) for k in _INTERVALS]
            _need(all(t.utcoffset() == timedelta(0) and t <= as_of for t in stamps),
                  "PIN_CLOSED_CLOCK")
        except (KeyError, TypeError, ValueError) as exc:
            raise ObserverMarketShadowBlocked("OBSERVER_MARKET_SHADOW_CLOSED_CLOCK") from exc
    return epoch, publication


def _identity(
    consumer: ComponentRelease, provider: ComponentRelease, receipt: bytes,
    *, source_blobs: Mapping[str, str],
) -> dict:
    _need(source_blobs_match(source_blobs), "SOURCE_IDENTITY")
    _need(consumer.component_id == LANE[0] and provider.component_id == "MARKET_SOURCE",
          "SCOPE")
    body = json.loads(receipt)
    _need(isinstance(body, dict) and _canonical(body) == receipt, "RECEIPT")
    decision = resolve_receipt_input(
        receipt=body, consumer=consumer,
        requirement=MARKET_PUBLICATION.requires(consumer, LANE[1], "MARKET_SOURCE"),
    )
    _need(decision.state == ResolutionState.COMPATIBLE and decision.provider == provider,
          "SELECTED_PROVIDER")
    return {
        "consumer": LANE[0], "lane": LANE[1], "contract_id": MARKET_PUBLICATION.contract_id,
        "generation_id": decision.generation_id,
        "receipt_sha256": hashlib.sha256(receipt).hexdigest(),
        "consumer_release": asdict(consumer), "provider_release": asdict(provider),
        "source_blobs": dict(source_blobs),
        "legacy_state": "COMPATIBLE", "directed_state": "COMPATIBLE",
        "evidence_kind": OBSERVER_MARKET_KIND, "trading_effect": "NONE",
        "activation_authority": False, "history_verified": False,
        "financial_readiness": "NOT_CHECKED_HERE",
    }


def verify_legacy_abi_bytes(sources: Mapping[str, tuple[bytes, bytes]]) -> None:
    """Same exact producer/consumer Git-byte comparison as the historical reader."""
    _need(set(sources) == set(_ABI_PATHS), "LEGACY_ABI_SCOPE")
    _need(all(isinstance(pair, (list, tuple)) and len(pair) == 2
              and all(isinstance(raw, bytes) and 0 < len(raw) <= 1024 * 1024 for raw in pair)
              and hashlib.sha256(pair[0]).digest() == hashlib.sha256(pair[1]).digest()
              for pair in sources.values()), "LEGACY_ABI_DRIFT")


def attest_observer_market_input(
    connection: Any, *, consumer: ComponentRelease, provider: ComponentRelease,
    receipt: bytes, installed_sources: Mapping[str, bytes],
    reviewed_sources: Mapping[str, bytes], observed_at: datetime, source_checkout: Path,
    reviewed_abi_sources: Mapping[str, tuple[bytes, bytes]] | None = None,
) -> dict[str, Any]:
    """The caller independently attests the actual provider/consumer artifacts."""
    from bybit_workbench.market_data import entry_publication_reader as reader
    from bybit_workbench.universal_entry import p90l90_scoped_native_source as source
    from operations.monitoring import r06_entry_publication_shadow_probe as scope

    _need(observed_at.utcoffset() == timedelta(0), "CLOCK")
    _need(set(installed_sources) == set(reviewed_sources) == set(_SOURCE_BLOBS)
          and all(installed_sources[p] == reviewed_sources[p]
                  for p in _SOURCE_BLOBS), "SOURCE_IDENTITY")
    source_blobs = {path: _blob(data) for path, data in installed_sources.items()}
    identity = _identity(consumer, provider, receipt, source_blobs=source_blobs)
    for path, module in ((_READER, reader), (_COMPAT, source), (_SCOPE, scope)):
        _need(module.__file__ is not None
              and Path(module.__file__).read_bytes() == installed_sources[path], "LOADED_READER")
    _need(connection.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
          and connection.execute("SHOW transaction_read_only").fetchone() == ("on",),
          "ATOMIC_READ_ONLY")
    _need(scope.verify_current_entry_plan_scope(connection) == _SYMBOLS, "PLAN_SCOPE")
    sessions = connection.execute(
        "SELECT source_session_id,producer_release_commit "
        "FROM analytics.native_public_trade_source_sessions "
        "WHERE market_source_id=%s AND state='ACTIVE' ORDER BY subscribed_at DESC LIMIT 2",
        ("ms-bybit-mainnet-public-v1",),
    ).fetchall()
    _need(len(sessions) == 1 and sessions[0][1] == provider.source_commit, "SOURCE_EPOCH")
    if reviewed_abi_sources is None:
        accepted = source.verify_native_producer_code_compatibility(
            source_checkout=source_checkout, claimed_producer_commit=sessions[0][1],
            loaded_consumer_commit=consumer.source_commit,
        )
    else:
        # The fixed controller supplies the exact two Git objects for each
        # legacy ABI path. No subprocess or mutable checkout in the peer child.
        _need(tuple(source._PRODUCER_ABI_PATHS) == _ABI_PATHS, "LEGACY_ABI_READER")
        verify_legacy_abi_bytes(reviewed_abi_sources)
        accepted = frozenset({sessions[0][1]})
    _need(accepted == frozenset({provider.source_commit}), "LEGACY_PRODUCER")
    # Exact installed R06 reader settings, including the closed-ref wait predicate.
    legacy = reader.read_entry_publication_pin(
        connection, observed_at=observed_at, accepted_producer_commits=accepted,
        max_publication_age=timedelta(seconds=5), symbols=_SYMBOLS,
        intervals=_INTERVALS, observer_closed_ref_wait=True,
    )
    directed = reader.read_entry_publication_pin(
        connection, observed_at=observed_at,
        accepted_producer_commits=frozenset({provider.source_commit}),
        max_publication_age=timedelta(seconds=5), symbols=_SYMBOLS,
        intervals=_INTERVALS, observer_closed_ref_wait=True,
    )
    _need(legacy == directed and legacy.source_session_id == sessions[0][0], "PIN_PARITY")
    pin = {**asdict(directed), "as_of_second": directed.as_of_second.isoformat()}
    epoch, publication = _verify_pin(pin, provider=provider, checked_at=observed_at)
    return {**identity, "checked_at": observed_at.isoformat(), "pin": pin,
            "pin_sha256": hashlib.sha256(_canonical(pin)).hexdigest(),
            "source_session_id": epoch, "publication_id": publication}


def verify_observer_market_shadow(
    plan: Any, reviewed_lanes: frozenset[tuple[str, str]],
    evidence: tuple[Mapping[str, Any], ...],
) -> tuple[str, int] | None:
    """Admission requires positive R06 evidence, never a substitute R08/R10 receipt."""
    from component_registry_receipts import parse

    _need(len(evidence) == int(LANE in reviewed_lanes), "COVERAGE")
    if not evidence:
        return None
    row = evidence[0]
    members = parse(plan.index)["members"]
    _need(isinstance(row, Mapping) and {LANE[0], "MARKET_SOURCE"} <= members.keys(), "MEMBER")
    consumer = ComponentRelease(**members[LANE[0]]["release"])
    provider = ComponentRelease(**members["MARKET_SOURCE"]["release"])
    raw = dict(plan.receipts)[LANE[0]]
    source_blobs = row.get("source_blobs")
    _need(isinstance(source_blobs, Mapping), "SOURCE_IDENTITY")
    assert isinstance(source_blobs, Mapping)
    expected = _identity(consumer, provider, raw, source_blobs=source_blobs)
    _need(expected["generation_id"] == plan.generation_id
          and expected["receipt_sha256"] == members[LANE[0]]["receipt_digest"]
          and all(row.get(key) == value for key, value in expected.items())
          and row.get("activation_authority") is False
          and row.get("history_verified") is False, "EVIDENCE_IDENTITY")
    pin = row.get("pin")
    _need(isinstance(pin, Mapping), "PIN_FORMAT")
    assert isinstance(pin, Mapping)
    _need(row.get("pin_sha256") == hashlib.sha256(_canonical(dict(pin))).hexdigest(),
          "PIN_DIGEST")
    try:
        checked = datetime.fromisoformat(row["checked_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ObserverMarketShadowBlocked("OBSERVER_MARKET_SHADOW_CLOCK") from exc
    point = _verify_pin(pin, provider=provider, checked_at=checked)
    _need(point == (row.get("source_session_id"), row.get("publication_id")), "PUBLICATION")
    return point

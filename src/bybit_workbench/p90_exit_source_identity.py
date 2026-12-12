"""Exit's historical epoch lineage is not its current provider selection.

No legacy consumer digest or allowlist is expanded. Historical rows are read
only for exact plan/checkpoint provenance. Current provider authority must
come from a separately verified directed selection; lineage alone grants
neither runtime admission nor financial authorization.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .component_compatibility_registry import ComponentRelease, ResolutionState
from .component_registry_runtime import RuntimeSelection
from .market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID
from .p90_component_contracts import declared_requirements
from .universal_entry.fingerprint import fingerprint
from .universal_entry.p90l90_causal_transport_join import P90L90CausalTransportJoin
from .universal_entry.p90l90_real_contract_v3 import ALLOWED_SYMBOLS
from .universal_entry.p90l90_real_source_compatibility import (
    CONTRACT_VERSION,
    checkpoint_evidence,
    plan_pair_digest,
)

_SHA = re.compile(r"[a-f0-9]{40}\Z")
_EPOCH = re.compile(r"p90-real-epoch-[a-f0-9]{40}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_SYMBOLS = frozenset().union(*ALLOWED_SYMBOLS.values())
_MARKET = frozenset({"market-publication", "market-quote", "postfill-source",
                     "native-mfe-closed5m"})
_PRIVATE = frozenset({"private-proof", "private-position"})


class ExitSourceIdentityBlocked(RuntimeError):
    pass


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise ExitSourceIdentityBlocked("P90_EXIT_SOURCE_IDENTITY_" + reason)


def _sha(value: object) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class ExitEpochLineage:
    epoch_id: str
    origin_commit: str
    legacy_cohort: str
    plans_sha256: str
    historical_writers: frozenset[str]


@dataclass(frozen=True, slots=True)
class DirectedExitSourceIdentity:
    lineage: ExitEpochLineage
    consumer: ComponentRelease
    market_provider: ComponentRelease
    private_provider: ComponentRelease

    @property
    def epoch_id(self) -> str:
        return self.lineage.epoch_id

    @property
    def origin_commit(self) -> str:
        return self.lineage.origin_commit

    @property
    def approved_producers(self) -> frozenset[str]:
        # Historic checkpoint writers are NEVER current provider identities.
        return frozenset({self.market_provider.source_commit})


def read_exit_epoch_lineage(
    connection: Any, *, epoch_id: str, legacy_cohort: str, bundles: tuple[object, ...],
) -> ExitEpochLineage:
    """Read just the exact epoch, plan pair and referenced historical writers.

    Keep original checkpoint/journal verification. Do not read consumer_digest
    or interpret other historical releases as current compatible providers.
    Caller retains its existing transaction and epoch/source fences.
    """
    _need(isinstance(epoch_id, str) and _EPOCH.fullmatch(epoch_id) is not None
          and _sha(legacy_cohort), "SCOPE")
    epochs = connection.execute(
        """SELECT epoch_id,source_commit,market_source_id
             FROM strategy_entry.p90l90_real_source_epochs
            WHERE status='ACTIVE'""",
    ).fetchall()
    _need(len(epochs) == 1 and epochs[0][0] == epoch_id
          and _sha(epochs[0][1]) and epochs[0][2] == BYBIT_PUBLIC_MARKET_SOURCE_ID,
          "EPOCH")
    origin = str(epochs[0][1])
    plans = plan_pair_digest(bundles)
    current = connection.execute(
        """SELECT symbol,source_commit,writer_release_commit
             FROM strategy_entry.p90l90_real_causal_checkpoints
            WHERE epoch_id=%s ORDER BY symbol""", (epoch_id,),
    ).fetchall()
    _need(len(current) == len(_SYMBOLS)
          and {row[0] for row in current} == _SYMBOLS
          and all(row[1] == origin and (row[2] is None or _sha(row[2]))
                  for row in current), "CHECKPOINT_SCOPE")
    pending = {legacy_cohort, *(str(row[2] or origin) for row in current)} - {origin}
    verified = {origin}
    # Follow only provenance actually referenced by these historical records.
    # Bound the walk and validate cycles by verifying each unique row once.
    while pending:
        _need(len(verified) + len(pending) <= 128, "HISTORY_BOUNDS")
        release = min(pending)
        pending.remove(release)
        if release in verified:
            continue
        rows = connection.execute(
            """SELECT loaded_commit,origin_commit,contract_version,plan_pair_digest,
                      checkpoint_digest,checkpoint_evidence
                 FROM strategy_entry.p90l90_real_source_release_compatibility
                WHERE epoch_id=%s AND loaded_commit=%s""", (epoch_id, release),
        ).fetchall()
        _need(len(rows) == 1, "HISTORY_ROW")
        saved, saved_origin, version, pair, checksum, evidence = rows[0]
        _need(saved == release and saved_origin == origin and version == CONTRACT_VERSION
              and pair == plans and isinstance(checksum, str)
              and _DIGEST.fullmatch(checksum) is not None
              and isinstance(evidence, list) and len(evidence) == len(_SYMBOLS)
              and {x.get("symbol") for x in evidence if isinstance(x, dict)} == _SYMBOLS
              and fingerprint(evidence) == checksum, "HISTORY_EVIDENCE")
        verified.add(release)
        for item in evidence:
            _need(isinstance(item, dict)
                  and set(item) == {"symbol", "checkpoint", "entry", "source_commit",
                                    "generation", "writer_release_commit"}
                  and item["source_commit"] == origin
                  and (item["writer_release_commit"] is None
                       or _sha(item["writer_release_commit"]))
                  and type(item["generation"]) is int and item["generation"] >= 0
                  and isinstance(item["entry"], dict)
                  and item["entry"].get("schema") == "P90L90_CAUSAL_ENTRY_RESTART_V1",
                  "HISTORY_CHECKPOINT")
            try:
                joined = P90L90CausalTransportJoin.restore(item["checkpoint"])
            except (ValueError, RuntimeError, TypeError, KeyError) as exc:
                raise ExitSourceIdentityBlocked(
                    "P90_EXIT_SOURCE_IDENTITY_HISTORY_CHECKPOINT_CORRUPT",
                ) from exc
            _need(joined.symbol == item["symbol"] and not joined.pending, "HISTORY_JOIN")
            writer = item["writer_release_commit"] or origin
            if writer not in verified:
                pending.add(writer)
    checkpoint_evidence(connection, epoch_id=epoch_id, origin=origin,
                        approved=frozenset(verified))
    return ExitEpochLineage(epoch_id, origin, legacy_cohort, plans, frozenset(verified))


def select_exit_providers(
    selection: RuntimeSelection, *, loaded_component_commit: str,
) -> tuple[ComponentRelease, ComponentRelease]:
    """All six declared inputs, from the real online selection only."""
    selection.require_online()
    consumer = selection.release
    _need(consumer.component_id == "EXIT" and consumer.source_commit == loaded_component_commit,
          "CONSUMER")
    requirements = declared_requirements(consumer)
    _need(len(requirements) == 6
          and {q.requirement_id for q in requirements} == _MARKET | _PRIVATE,
          "REQUIREMENTS")
    market, private = set(), set()
    for requirement in requirements:
        decision = selection.resolve(requirement)
        lane = requirement.requirement_id
        owner = "MARKET_SOURCE" if lane in _MARKET else "PRIVATE_RUNTIME"
        provider = decision.provider
        _need(decision.state == ResolutionState.COMPATIBLE and provider is not None
              and provider.component_id == owner, "INPUT_CONTRACT:" + lane)
        assert provider is not None
        (market if lane in _MARKET else private).add(provider)
    _need(len(market) == len(private) == 1, "PROVIDER_SPLIT")
    return next(iter(market)), next(iter(private))


def inspect_directed_exit_source_identity(
    connection: Any, *, selection: RuntimeSelection, loaded_component_commit: str,
    epoch_id: str, legacy_cohort: str, bundles: tuple[object, ...],
) -> DirectedExitSourceIdentity:
    """Separate selected artifacts from the immutable historical data origin.

    Existing per-position source/plan/IPC/account checks and transaction
    fences remain mandatory. This resolver neither signs nor sends an order.
    """
    market, private = select_exit_providers(
        selection, loaded_component_commit=loaded_component_commit,
    )
    lineage = read_exit_epoch_lineage(
        connection, epoch_id=epoch_id, legacy_cohort=legacy_cohort, bundles=bundles,
    )
    return DirectedExitSourceIdentity(lineage, selection.release, market, private)

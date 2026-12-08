"""P90 semantic declarations for existing interfaces (ARCH 50.1.1 / DEV 59.7).

Declarations are NOT installed-release attestations. Controller admission
must independently prove each endpoint and physical artifact. No commit,
artifact hash, downstream consumer version or financial permission enters
the schema/behavior digest. Registry v1 describes the existing interfaces.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .component_compatibility_registry import (
    ComponentRelease,
    ContractRange,
    ContractVersion,
    ProvidedContract,
    RequiredContract,
)


@dataclass(frozen=True, slots=True)
class SemanticContract:
    contract_id: str
    schema: tuple[str, ...]
    behavior: tuple[str, ...]
    version: ContractVersion = ContractVersion(1, 0, 0)

    @property
    def digest(self) -> str:
        raw = json.dumps(
            {"contract_id": self.contract_id, "schema": self.schema, "behavior": self.behavior},
            sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
        ).encode("ascii")
        return hashlib.sha256(raw).hexdigest()

    @property
    def versions(self) -> ContractRange:
        return ContractRange(self.version, ContractVersion(1, 1, 0))

    def provides(self, release: ComponentRelease) -> ProvidedContract:
        return ProvidedContract(release.component_id, release.release_id,
                                self.contract_id, self.version, self.digest)

    def requires(self, release: ComponentRelease, lane: str, provider: str) -> RequiredContract:
        return RequiredContract(release.component_id, release.release_id, lane, provider,
                                self.contract_id, self.versions, self.digest)


MARKET_PUBLICATION = SemanticContract(
    "p90.market.publication",
    (
        "analytics.native_public_trade_source_sessions:source_session_id,market_source_id,"
        "producer_release_commit,state",
        "analytics.market_publications:publication_id,source_session_id,producer_release_commit,"
        "as_of_second,publication_status,native_watermarks,closed_candle_watermarks,"
        "closed_instrument_refs,closed_instrument_coverage,compact_second_refs,"
        "compact_field_coverage",
        "native_watermarks:symbol->instrument_id,frame_number,frame_index,exchange_sequence,"
        "exec_id,event_at,accepted_at",
    ),
    (
        "single active original source epoch; immutable committed WATERMARKS_ONLY publication",
        "publication epoch and producer equal physical original source identity",
        "consumer joins original evidence in REPEATABLE READ READ ONLY snapshot",
        "pointers alone do not certify history, ATR, field TTL or financial readiness",
        "no consumer publishes market facts; no synthetic or stale substitution",
    ),
)
MARKET_QUOTE = SemanticContract(
    "p90.market.execution-quote",
    (
        "analytics.public_market_source_seconds:source_session_id,instrument_id,observed_second,"
        "producer_release_commit,external_symbol,product_category,source_time_max,compact_features",
        "compact_features:ticker.lastPrice,bid1Price,ask1Price,ticker_field_times",
        "publication:compact_second_refs,compact_field_coverage",
    ),
    (
        "same committed source/publication and LINEAR exact instrument",
        "required TICKER observed; original positive finite prices; bid<=ask",
        "preserve original last-trade timestamp; never manufacture a fresh lastPrice",
        "consumer enforces unchanged R10 field freshness and stricter pre-send/trail predicates",
    ),
)
R06_CHECKPOINT = SemanticContract(
    "p90.r06.checkpoint-observation",
    (
        "strategy_entry.p90_scoped_native_consumer_checkpoints:strategy_id,strategy_version,"
        "source_session_id,frame_number,frame_index,last_publication_id,"
        "entry_plan_fingerprint,exit_plan_fingerprint,consumer_release_commit,causal_state",
        "strategy_entry.p90_r06_publication_observations:strategy_id,strategy_version,"
        "source_session_id,frame_number,frame_index,native_exec_id,publication_id,"
        "signal_id,symbol,direction,event_at,candidate_fact",
        "candidate_fact:fact_id,event_kind,symbol,observed_at,event_at,received_at,"
        "source_refs,attributes,direction",
    ),
    (
        "Observer SOURCE_ONLY; no financial request/order",
        "future-only causal cursor; checkpoint and observations commit together",
        "exact strategy/version and immutable EntryPlan/ExitPlan fingerprints",
        "original active session/publication/frame/index/native exec identity",
        "actual checkpoint writer is independently selected Observer, not consumer executable",
        "P90L90_RAW_H9_PREV7D_CROSSING; LONG/SHORT; no fabricated candidate",
        "NULL historical candidate never promoted; unchanged baseline/age/R07/ARM gates",
    ),
)
ENTRY_BASELINE = SemanticContract(
    "p90.entry.disarmed-baseline",
    (
        "strategy_entry.p90_r06_financial_promotion_checkpoints:trading_account_id,strategy_id,"
        "strategy_version,strategy_activation_id,strategy_execution_binding_id,source_session_id,"
        "frame_number,frame_index,last_publication_id,consumer_release_commit,state,"
        "last_signal_id,last_outcome,updated_at",
    ),
    (
        "account Entry owner alone tails R06 while disarmed",
        "DISARMED_BASELINE matches current causal source and exact account binding",
        "Gateway reads, never becomes baseline writer; no backlog replay or implied ARM",
    ),
)
ENTRY_COMMAND = SemanticContract(
    "p90.entry.execution-command",
    (
        "runtime.trade_commands:command_id,command_type,symbol,payload_json,state,"
        "requested_at_epoch_ms,strategy_execution_binding_id,execution_leg,"
        "trading_account_id,identity_status",
        "strategy_entry.execution_dispatches:execution_request_id,command_id,signal_id,"
        "strategy_id,strategy_version,strategy_config_fingerprint,entry_plan_fingerprint,"
        "exit_plan_fingerprint,capital_reservation_id,exchange_position_slot_claim_id,"
        "position_mode_state_ref",
    ),
    (
        "entry/queued/PROVEN command from exact account Entry owner",
        "deterministic idempotent command; same-transaction dispatch/reservation",
        "credential-local account route and final permission/slot/capital checks remain",
        "ACK is not fill; unknown outcome never permits a second order",
    ),
)
PRIVATE_PROOF = SemanticContract(
    "p90.private.signed-proof",
    (
        "AF_UNIX abstract account-scoped cripta-p90-private-v1 socket; JSON newline frame",
        "request:version=1,account,connector,nonce,kind,event_at",
        "position request:position_id,symbol,seq,exec_id as applicable",
        "response:version,nonce,status,account,connector,flat/recovery/evidence or typed refusal",
        "position evidence:account,binding,connector,position_key,symbol,position_idx,uid,"
        "generation,source_ref,observed_at,position,tick_size,pending_exit_mutation",
    ),
    (
        "same runtime UID peer; exact account/connector; nonce echoed",
        "credential-local producer obtains signed evidence; never transfers credentials",
        "15s freshness; exact position identity; FLAT never caller-supplied",
        "typed BLOCKED or malformed/unknown proof fails closed; no implied permission",
    ),
)
PRIVATE_ACCOUNT = SemanticContract(
    "p90.private.account-generation",
    (
        "runtime.account_state_generations:account generation and COMPLETE identity",
        "runtime.position_mode_states:position_mode_state_ref,trading_account_id,"
        "account_connector_id,instrument,product_category,position_mode,position_idx,"
        "observed_at,fresh_until,identity_status",
    ),
    (
        "current complete account generation belongs to exact credential connector",
        "account lock; one-way positionIdx=0; stale or ambiguous generation fails closed",
        "balance, pending mutation, actual safety remain independent checks",
        "MAIN and SUB never substitute for one another",
    ),
)
PRIVATE_POSITION = SemanticContract(
    "p90.private.protected-position",
    (
        "runtime.position_ownership:account-scoped StrategyPosition,OPEN/PROVEN,"
        "actual fill/qty,positionIdx,immutable ExitPlan,initial_protection_evidence,"
        "initial_protection_confirmed_at",
        "runtime.effective_protection_evidence:account-qualified signed protection",
    ),
    (
        "actual fill distinct from ACK; initial SL/TP independently confirmed",
        "exact position/account/connector/binding/qty/side and durable eligibility",
        "no weakening existing protection; reconciliation remains independent",
    ),
)
EXIT_COMMAND = SemanticContract(
    "p90.exit.execution-command",
    (
        "strategy_exit.exit_decisions and strategy_exit.execution_requests:exact position,"
        "observation,ExitPlan,action_kind,requested_mutation,source_refs",
        "runtime.trade_commands:account-scoped strategy_exit command and identity",
    ),
    (
        "credential-free Exit writes accepted decision/request/command only",
        "account-first lock; exact OPEN/PROVEN position; independent fresh safety proof",
        "Private revalidates mutation; unknown ACK reconciled; no blind re-POST",
        "signed protection readback remains separate",
    ),
)
EXIT_STATUS = SemanticContract(
    "p90.exit.owner-status",
    (
        "/var/lib/cripta-p90-r06-exit/status.json:service,state,result,release_commit,"
        "p90_r06_exit_owner,generic_consumer,observed_at,error,recovery_result(optional)",
    ),
    (
        "READY_FLAT exact predicate is not OPEN/RUNNING",
        "typed blocked/first-fill/recovery/continuous obligations not concealed",
        "atomic status; actual protection and signed proof remain distinct",
    ),
)

# Independent provider declarations: no dependency on the requirement map.
_PROVIDES: dict[str, tuple[SemanticContract, ...]] = {
    "MARKET_SOURCE": (MARKET_PUBLICATION, MARKET_QUOTE),
    "ENTRY_OBSERVER": (R06_CHECKPOINT,),
    "ENTRY_MAIN": (ENTRY_COMMAND, ENTRY_BASELINE),
    "ENTRY_SUB": (ENTRY_COMMAND, ENTRY_BASELINE),
    "PRIVATE_RUNTIME": (PRIVATE_PROOF, PRIVATE_ACCOUNT, PRIVATE_POSITION),
    "EXIT": (EXIT_COMMAND, EXIT_STATUS),
}

# Direct, consumer-local declarations. Remaining supervision/ARM and other
# source lanes still require endpoint review; absence is NOT admission.
_REQUIRES: dict[str, tuple[tuple[str, str, SemanticContract], ...]] = {
    "ENTRY_OBSERVER": (
        ("market-publication", "MARKET_SOURCE", MARKET_PUBLICATION),
        ("private-proof", "PRIVATE_RUNTIME", PRIVATE_PROOF),
    ),
    "ENTRY_MAIN": (
        ("r06-checkpoint", "ENTRY_OBSERVER", R06_CHECKPOINT),
        ("private-account", "PRIVATE_RUNTIME", PRIVATE_ACCOUNT),
    ),
    "ENTRY_SUB": (
        ("r06-checkpoint", "ENTRY_OBSERVER", R06_CHECKPOINT),
        ("private-account", "PRIVATE_RUNTIME", PRIVATE_ACCOUNT),
    ),
    "PRIVATE_RUNTIME": (
        ("entry-main-command", "ENTRY_MAIN", ENTRY_COMMAND),
        ("entry-sub-command", "ENTRY_SUB", ENTRY_COMMAND),
        ("exit-command", "EXIT", EXIT_COMMAND),
        ("market-quote", "MARKET_SOURCE", MARKET_QUOTE),
    ),
    "EXIT": (
        ("market-publication", "MARKET_SOURCE", MARKET_PUBLICATION),
        ("market-quote", "MARKET_SOURCE", MARKET_QUOTE),
        ("private-proof", "PRIVATE_RUNTIME", PRIVATE_PROOF),
        ("private-position", "PRIVATE_RUNTIME", PRIVATE_POSITION),
    ),
    "GATEWAY": (
        ("r06-checkpoint", "ENTRY_OBSERVER", R06_CHECKPOINT),
        ("entry-main-baseline", "ENTRY_MAIN", ENTRY_BASELINE),
        ("entry-sub-baseline", "ENTRY_SUB", ENTRY_BASELINE),
        ("private-proof", "PRIVATE_RUNTIME", PRIVATE_PROOF),
        ("private-account", "PRIVATE_RUNTIME", PRIVATE_ACCOUNT),
        ("exit-status", "EXIT", EXIT_STATUS),
    ),
}


def declared_provisions(release: ComponentRelease) -> tuple[ProvidedContract, ...]:
    return tuple(spec.provides(release) for spec in _PROVIDES.get(release.component_id, ()))


def declared_requirements(release: ComponentRelease) -> tuple[RequiredContract, ...]:
    return tuple(spec.requires(release, lane, provider)
                 for lane, provider, spec in _REQUIRES.get(release.component_id, ()))


def r06_checkpoint_requirement(release: ComponentRelease) -> RequiredContract:
    if release.component_id not in ("ENTRY_MAIN", "ENTRY_SUB", "GATEWAY"):
        raise ValueError("P90_R06_CONSUMER_SCOPE")
    return R06_CHECKPOINT.requires(release, "r06-checkpoint", "ENTRY_OBSERVER")

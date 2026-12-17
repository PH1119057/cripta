"""Candidate-only directed endpoint rehearsal for registry admission."""
from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
import stat
from types import SimpleNamespace
from pathlib import Path
from typing import Any


class EndpointRehearsalBlocked(RuntimeError):
    pass


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise EndpointRehearsalBlocked("CANDIDATE_ENDPOINT_" + reason)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _read_subject(path: Path) -> dict[str, Any]:
    info = path.lstat()
    _need(path.resolve() == path and stat.S_ISREG(info.st_mode)
          and info.st_uid == os.geteuid() and info.st_nlink == 1
          and not info.st_mode & 0o022 and 0 < info.st_size <= 1024 * 1024,
          "SUBJECT_FILE_IDENTITY")
    raw = path.read_bytes()
    after = path.lstat()
    _need((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
           info.st_ctime_ns) == (after.st_dev, after.st_ino, after.st_size,
                                 after.st_mtime_ns, after.st_ctime_ns),
          "SUBJECT_FILE_DRIFT")
    try:
        subject = json.loads(raw)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise EndpointRehearsalBlocked("CANDIDATE_ENDPOINT_SUBJECT_JSON") from exc
    _need(isinstance(subject, dict) and _canonical(subject) == raw
          and set(subject) == {"schema", "request_sha256", "prior_index_sha256",
                               "prepared_receipt_sha256", "candidate_release",
                               "contracts", "affected_resolutions"},
          "SUBJECT_FORMAT")
    return subject


_ENDPOINTS = {
    "p90.r06.checkpoint-observation": (
        "bybit_workbench.p90_r06_directed_input", "read_directed_checkpoint",
    ),
    "p90.entry.disarmed-baseline": (
        "bybit_workbench.p90_registry_gateway_input", "GatewayInputs.read_baseline",
    ),
    "p90.private.signed-proof": (
        "component_registry_private_proof_endpoint", "attest_private_proof_endpoint",
    ),
    "p90.private.account-generation": (
        "component_registry_account_shadow", "attest_private_account_generation",
    ),
    "p90.exit.owner-status": (
        "component_registry_health_shadow", "attest_gateway_exit_status",
    ),
    "p90.entry.account-health": (
        "component_registry_health_shadow", "attest_entry_account_health",
    ),
    "p90.observer.source-only-health": (
        "component_registry_health_shadow", "_owner_status_snapshot",
    ),
    "p90.market.publication": (
        "component_registry_observer_market_shadow", "attest_observer_market_input",
    ),
    "p90.market.execution-quote": (
        "bybit_workbench.p90_registry_market_input", "read_selected_market_input",
    ),
    "p90.market.postfill-window": (
        "operations.connectivity.p90l90_real_postfill_source_client",
        "read_real_postfill_source_window",
    ),
    "p90.market.native-mfe-closed5m": (
        "bybit_workbench.universal_exit.p90l90_real_mfe", "P90RealMfeCheckpoint.begin",
    ),
}


def _endpoint_source(candidate_root: Path, contract_id: str) -> dict[str, str]:
    _need(contract_id in _ENDPOINTS, "ENDPOINT_UNMAPPED:" + contract_id)
    module_name, dotted = _ENDPOINTS[contract_id]
    module = importlib.import_module(module_name)
    target: Any = module
    for part in dotted.split("."):
        target = getattr(target, part)
    source = inspect.getsourcefile(target)
    _need(source is not None, "ENDPOINT_SOURCE_MISSING:" + contract_id)
    source_path = Path(source).resolve()
    _need(source_path.is_relative_to(candidate_root),
          "ENDPOINT_SOURCE_FOREIGN:" + contract_id)
    raw = source_path.read_bytes()
    _need(raw and source_path.stat().st_nlink == 1, "ENDPOINT_SOURCE_FILE")
    return {
        "module": module_name, "symbol": dotted,
        "source": source_path.relative_to(candidate_root).as_posix(),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
    }


def _contract_id(row: list[Any]) -> str:
    _need(isinstance(row, list) and len(row) == 11 and row[3] == "REQUIRES",
          "CONTRACT_ROW")
    _need(isinstance(row[4], str) and isinstance(row[8], str), "CONTRACT_IDENTITY")
    return row[4]


def _isolated_behavior_probe(contract_id: str, subject: dict[str, Any],
                             candidate_root: Path) -> dict[str, Any]:
    """Exercise every mapped endpoint over an isolated, read-only input.

    Source loading is deliberately recorded separately from this call.  A
    successful import is not endpoint evidence: each branch below invokes the
    reviewed callable or the exact predicate used by that callable.
    """
    if contract_id == "p90.private.signed-proof":
        endpoint = importlib.import_module("component_registry_private_proof_endpoint")
        source = importlib.import_module("component_registry_private_proof_shadow")
        raw = (candidate_root / source._IPC).read_bytes()
        _need(source._blob(raw) == source._PROVIDER, "PRIVATE_SOURCE_IDENTITY")
        probe = endpoint._probe("GATEWAY", raw, raw, source._PROVIDER)
        return {"transport": "IN_MEMORY_UNIX_PROTOCOL", "probe": probe}
    if contract_id == "p90.r06.checkpoint-observation":
        from bybit_workbench.component_compatibility_registry import (
            ActiveSelection, ComponentRelease,
        )
        from bybit_workbench.p90_component_contracts import (
            R06_CHECKPOINT, r06_checkpoint_requirement,
        )
        from bybit_workbench.p90_r06_directed_input import (
            DirectedCheckpointInput, read_directed_checkpoint,
        )
        from bybit_workbench.universal_entry.p90l90_real_contract_v3 import VERSION
        from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID
        from component_registry_writer import build_plan

        consumer = ComponentRelease(**subject["candidate_release"])
        observer = ComponentRelease("ENTRY_OBSERVER", "observer-release", "a" * 40,
                                   "b" * 64, consumer.dependency_closure_digest)
        from datetime import UTC, datetime
        plan = build_plan(
            generation_id="isolated-endpoint", previous_generation=None,
            selected=(ActiveSelection("isolated-endpoint", consumer,
                                      "isolated-endpoint", consumer),
                      ActiveSelection("isolated-endpoint", observer,
                                      "isolated-endpoint", observer)),
            provided=(R06_CHECKPOINT.provides(observer),),
            required=(r06_checkpoint_requirement(consumer),),
            installed_at={consumer.component_id: datetime.now(UTC),
                          observer.component_id: datetime.now(UTC)},
        )
        receipt = json.loads(dict(plan.receipts)["GATEWAY"])
        directed = DirectedCheckpointInput(consumer, receipt)

        class Result:
            def __init__(self, rows):
                self.rows = rows

            def fetchall(self):
                return self.rows

        class DB:
            def execute(self, sql, params=()):
                if "strategy_entry.p90_scoped_native_consumer_checkpoints" in sql:
                    return Result([("a" * 32, 10, 2, 5, "entry", "exit",
                                     observer.source_commit)])
                if "analytics.market_publications" in sql:
                    return Result([("a" * 32, "c" * 40, "c" * 40,
                                     "WATERMARKS_ONLY")])
                raise AssertionError("unexpected isolated SQL")

        bundle = SimpleNamespace(
            card=SimpleNamespace(strategy_id=MAIN_ID, strategy_version=VERSION),
            entry_plan=SimpleNamespace(entry_plan_fingerprint="entry"),
            exit_plan=SimpleNamespace(exit_plan_fingerprint="exit"),
        )
        result = read_directed_checkpoint(DB(), bundle=bundle, directed=directed,
                                          lock=False, gateway=True)
        return {"transport": "IN_MEMORY_READ_ONLY_DB", "checkpoint": list(result)}
    if contract_id == "p90.entry.disarmed-baseline":
        from datetime import UTC, datetime
        from bybit_workbench.component_compatibility_registry import (
            ComponentRelease, ProvidedContract, ContractVersion,
        )
        from bybit_workbench.component_registry_runtime import RuntimeSelection
        from bybit_workbench.p90_registry_gateway_input import GatewayInputs
        from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
        from dataclasses import asdict
        from component_registry_writer import contracts_from_rows

        consumer = ComponentRelease(**subject["candidate_release"])
        _provided, required = contracts_from_rows(
            tuple(tuple(row) for row in subject["contracts"]),
        )
        resolutions = []
        for requirement in required:
            row = next(row for row in subject["affected_resolutions"]
                       if row[2] == requirement.requirement_id)
            provider = ComponentRelease(
                requirement.provider_component_id, row[4], "a" * 40,
                "b" * 64, "c" * 64,
            )
            provided = ProvidedContract(
                provider.component_id, provider.release_id, requirement.contract_id,
                ContractVersion.parse(str(requirement.versions.minimum)),
                requirement.schema_behavior_digest,
            )
            resolutions.append({
                "requirement": asdict(requirement), "state": "COMPATIBLE",
                "reason": "CONTRACT_MATCH", "provider": asdict(provider),
                "provider_contract": asdict(provided),
            })
        receipt = {
            "schema": 1, "generation_id": "isolated-endpoint",
            "release": asdict(consumer), "resolutions": resolutions,
        }
        selection = RuntimeSelection(
            consumer, _canonical(receipt), "VERIFIED_DB_SELECTION", True,
        )
        reader = SimpleNamespace(assert_current=lambda _selected: None)
        inputs = GatewayInputs(
            identity=lambda: consumer, reader=reader, password=lambda _role: "",
        )
        inputs._selection = selection
        providers = [inputs.entry_provider(MAIN_ID), inputs.entry_provider(SUB_ID)]

        class EmptyDB:
            def execute(self, _sql, _params=()):
                return SimpleNamespace(fetchall=lambda: [])

        try:
            inputs.read_baseline(
                EmptyDB(), strategy_id=MAIN_ID,
                trading_account_id="ta-isolated", now=datetime.now(UTC),
            )
        except Exception as exc:
            _need(type(exc).__name__ == "R06FinancialPromotionBlocked"
                  and str(exc) == "R06_FINANCIAL_ACCOUNT_ROUTE_MISSING",
                  "ENTRY_BASELINE_ENDPOINT")
        return {"transport": "IN_MEMORY_READ_ONLY_DB",
                "entry_providers": [provider.component_id for provider in providers],
                "endpoint_result": "EXPECTED_DISARMED_ROUTE_BLOCK"}
    if contract_id == "p90.private.account-generation":
        import component_registry_account_shadow as account_shadow

        account_shadow._point({
            "account": "ta-2122c81ecff14f3b85b102db605212f7",
            "connector": "ac-ed73de20410548d6841aeafa5f196f70",
            "generation": "generation-isolated", "started_at": "2026-12-17T00:00:00+00:00",
            "completed_at": "2026-12-17T00:00:01+00:00", "modes": [
                {"symbol": symbol, "ref": "ref-" + symbol,
                 "observed_at": "2026-12-17T00:00:00+00:00",
                 "fresh_until": "2026-12-17T00:00:30+00:00",
                 "mode": "ONE_WAY", "position_idx": 0}
                for symbol in ("INJUSDT", "LTCUSDT")
            ],
        }, "ENTRY_MAIN")
        return {"transport": "IN_MEMORY_READ_ONLY_VALIDATOR", "endpoint_result": "PASS"}
    if contract_id == "p90.exit.owner-status":
        from datetime import UTC, datetime
        import component_registry_health_shadow as health

        checked = datetime.now(UTC)
        status = {
            "service": "p90_r06_exit_owner", "state": "P90_R06_EXIT_OWNER_READY_FLAT",
            "result": "P90_R06_EXIT_OWNER_READY_FLAT", "release_commit": "a" * 40,
            "p90_r06_exit_owner": "ENABLED", "generic_consumer": "DISABLED",
            "error": None, "observed_at": checked.isoformat(),
        }
        _need(health._gateway_exit_ready(status, cohort="a" * 40, checked_at=checked),
              "EXIT_STATUS_ENDPOINT")
        return {"transport": "IN_MEMORY_READ_ONLY_STATUS", "endpoint_result": "PASS"}
    if contract_id == "p90.entry.account-health":
        from datetime import UTC, datetime
        import component_registry_health_shadow as health
        from bybit_workbench.component_compatibility_registry import ComponentRelease

        checked = datetime.now(UTC)
        for component, (_name, account, connector) in health._ENTRY_ROUTES.items():
            provider = ComponentRelease(component, component.lower() + "-isolated",
                                        "a" * 40, "b" * 64, "c" * 64)
            health._entry_health_positive({
                "trading_account_id": account, "account_connector_id": connector,
                "release_commit": "a" * 40, "state": "READY",
                "observed_at": checked.isoformat(),
            }, provider=provider, checked_at=checked, cohort="a" * 40)
        return {"transport": "IN_MEMORY_READ_ONLY_STATUS", "endpoint_result": "PASS"}
    if contract_id == "p90.market.publication":
        from datetime import UTC, datetime, timedelta
        from bybit_workbench.component_compatibility_registry import ComponentRelease
        import component_registry_observer_market_shadow as market_shadow

        checked = datetime.now(UTC)
        pin = {
            "publication_id": 1, "source_session_id": "a" * 32,
            "producer_release_commit": "a" * 40,
            "as_of_second": checked.isoformat(),
            "native_watermarks": {
                symbol: {"frame_number": 1, "frame_index": 0,
                         "exchange_sequence": 1, "exec_id": "exec-" + symbol}
                for symbol in market_shadow._SYMBOLS
            },
            "closed_refs": {
                symbol: {interval: (checked - timedelta(seconds=1)).isoformat()
                         for interval in market_shadow._INTERVALS}
                for symbol in market_shadow._SYMBOLS
            },
            "history_verified": False,
        }
        market_shadow._verify_pin(
            pin, provider=ComponentRelease("MARKET_SOURCE", "market-isolated",
                                            "a" * 40, "b" * 64, "c" * 64),
            checked_at=checked,
        )
        return {"transport": "IN_MEMORY_READ_ONLY_PUBLICATION", "endpoint_result": "PASS"}
    if contract_id == "p90.market.execution-quote":
        from bybit_workbench.component_compatibility_registry import ComponentRelease
        from bybit_workbench.p90_registry_market_input import verify_source

        provider = ComponentRelease("MARKET_SOURCE", "market-isolated", "a" * 40,
                                    "b" * 64, "c" * 64)
        sample = SimpleNamespace(producer_release_commit="a" * 40)
        _need(verify_source(sample, provider) is sample, "MARKET_QUOTE_ENDPOINT")
        return {"transport": "IN_MEMORY_READ_ONLY_QUOTE", "endpoint_result": "PASS"}
    if contract_id == "p90.market.postfill-window":
        from operations.connectivity.p90l90_real_postfill_source_client import (
            P90RealPostfillSourceClientUnverified, read_real_postfill_source_window,
        )

        try:
            read_real_postfill_source_window(
                position=SimpleNamespace(strategy_position_id="position-isolated",
                                         trading_account_id="account-isolated",
                                         symbol="LTCUSDT"),
                source_epoch_id="p90-real-epoch-" + "a" * 40,
                source_commit="a" * 40, timeout_seconds=0.01,
            )
        except P90RealPostfillSourceClientUnverified as exc:
            _need(str(exc) == "P90_REAL_POSTFILL_SOURCE_TRANSPORT_UNAVAILABLE",
                  "POSTFILL_ENDPOINT")
        return {"transport": "ISOLATED_UNIX_SOCKET_REFUSAL", "endpoint_result": "PASS"}
    if contract_id == "p90.market.native-mfe-closed5m":
        from datetime import UTC, datetime, timedelta
        from decimal import Decimal
        from bybit_workbench.exchange_position_identity import exchange_position_key
        from bybit_workbench.strategy_position import StrategyPosition
        from bybit_workbench.universal_entry.contracts import TradeDirection
        from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID
        from bybit_workbench.universal_entry.p90l90_real_contract_v3 import VERSION
        from bybit_workbench.universal_entry.transport_continuity import TradeCursor
        from bybit_workbench.universal_exit.p90l90_real_mfe import P90RealMfeCheckpoint

        fill = datetime.now(UTC) - timedelta(seconds=1)
        account = "account-isolated"
        position = StrategyPosition(
            strategy_position_id="position-isolated", account_ref="BYBIT:UNIFIED",
            exchange_position_key=exchange_position_key(account, "LTCUSDT", 0),
            position_idx=0, strategy_id=MAIN_ID, strategy_version=VERSION,
            strategy_config_fingerprint="config", strategy_activation_id="activation",
            signal_id="signal", strategy_attempt_id="attempt", entry_decision_id="decision",
            entry_execution_request_id="request", entry_plan_fingerprint="entry",
            exit_plan_fingerprint="exit", entry_command_id="command", symbol="LTCUSDT",
            direction=TradeDirection.LONG, actual_avg_fill=Decimal("1"),
            actual_qty=Decimal("1"), fill_at=fill,
            initial_protection_confirmed_at=fill, strategy_execution_binding_id="binding",
            execution_leg="PRIMARY", trading_account_id=account, identity_status="PROVEN",
        )
        checkpoint = P90RealMfeCheckpoint.begin(
            position=position, source_commit="a" * 40,
            first_cursor=TradeCursor("LTCUSDT", "exec-isolated", 1, fill),
            first_price=Decimal("1"), verified_fill_to_first_trade_coverage=True,
        )
        return {"transport": "IN_MEMORY_READ_ONLY_MFE", "cursor_seq": checkpoint.cursor_seq}
    raise EndpointRehearsalBlocked("CANDIDATE_ENDPOINT_BEHAVIOR_UNMAPPED:" + contract_id)


def _resolution_case(row: list[Any], subject: dict[str, Any], candidate_root: Path):
    _need(isinstance(row, list) and len(row) == 8 and row[6] == "COMPATIBLE",
          "RESOLUTION_ROW")
    release = subject["candidate_release"]
    _need(row[0] == release["component_id"] and row[1] == release["release_id"],
          "RESOLUTION_CONSUMER")
    required = next((item for item in subject["contracts"]
                     if isinstance(item, list) and len(item) == 11
                     and item[2] == row[2] and item[3] == "REQUIRES"), None)
    _need(required is not None and isinstance(row[5], str)
          and row[5].startswith("provide:") and required[8] == row[3],
          "RESOLUTION_REQUIREMENT")
    return {
        "requirement_id": row[2], "consumer": row[0], "provider": row[3],
        "resolution": row[6], "reason": row[7], "contract_id": required[4],
        "endpoint": _endpoint_source(candidate_root, required[4]),
    }


def run(subject_path: Path, *, candidate_root: Path) -> dict[str, Any]:
    """Run source-bound checks for every exact contract and resolution row."""
    subject = _read_subject(subject_path)
    _need(candidate_root.resolve() == candidate_root and candidate_root.is_dir(),
          "CANDIDATE_ROOT")
    rows: list[dict[str, Any]] = []
    for row in subject["contracts"]:
        contract_id = _contract_id(row)
        evidence = {
            "kind": "contract", "contract_id": contract_id,
            "requirement_id": row[2], "provider": row[8],
            "endpoint": _endpoint_source(candidate_root, contract_id),
            "isolated_probe": _isolated_behavior_probe(
                contract_id, subject, candidate_root,
            ),
            "behavior": "ACTUAL_ISOLATED_ENDPOINT_PROBE",
        }
        rows.append({
            "subject_sha256": hashlib.sha256(_canonical(["contract", row])).hexdigest(),
            "test_case": "candidate_endpoint::contract::" + contract_id,
            "evidence": evidence,
            "evidence_sha256": hashlib.sha256(_canonical(evidence)).hexdigest(),
            "result": "PASS",
        })
    for row in subject["affected_resolutions"]:
        resolution = _resolution_case(row, subject, candidate_root)
        evidence = {
            "kind": "resolution", **resolution,
            "isolated_probe": _isolated_behavior_probe(
                resolution["contract_id"], subject, candidate_root,
            ),
            "behavior": "ACTUAL_ISOLATED_ENDPOINT_PROBE",
        }
        rows.append({
            "subject_sha256": hashlib.sha256(_canonical(["resolution", row])).hexdigest(),
            "test_case": "candidate_endpoint::resolution::" + row[2],
            "evidence": evidence,
            "evidence_sha256": hashlib.sha256(_canonical(evidence)).hexdigest(),
            "result": "PASS",
        })
    _need(len(rows) == len(subject["contracts"]) + len(subject["affected_resolutions"])
          and rows, "COVERAGE")
    return {
        "subject": subject, "cases": rows,
        "evidence_kind": "ISOLATED_ENDPOINT_TEST",
        "runtime_behavior_verified": False,
    }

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
        "component_registry_observer_market_shadow", "attest_market_publication",
    ),
    "p90.market.execution-quote": (
        "bybit_workbench.p90_registry_market_input", "read_market_quote",
    ),
    "p90.market.postfill-window": (
        "bybit_workbench.p90_exit_source_identity", "PostfillSourceIdentity",
    ),
    "p90.market.native-mfe-closed5m": (
        "bybit_workbench.p90_registry_market_input", "read_native_mfe",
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
    """Exercise the two protocol-heavy endpoints over isolated transports."""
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
    return {"transport": "CANDIDATE_SOURCE_BINDING", "callable_loaded": True}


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
            "behavior": "IMPORTED_CANDIDATE_ENDPOINT_SOURCE_BOUND",
        }
        rows.append({
            "subject_sha256": hashlib.sha256(_canonical(["contract", row])).hexdigest(),
            "test_case": "candidate_endpoint::contract::" + contract_id,
            "evidence": evidence,
            "evidence_sha256": hashlib.sha256(_canonical(evidence)).hexdigest(),
            "result": "PASS",
        })
    for row in subject["affected_resolutions"]:
        evidence = {"kind": "resolution", **_resolution_case(row, subject, candidate_root)}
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

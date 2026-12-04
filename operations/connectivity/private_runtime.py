from __future__ import annotations

from bybit_workbench.account_entry_readiness import entry_blocking_lifecycle_fault

import hashlib
import hmac
import json
import os
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import ParamSpec, TypeVar

import psycopg
import websocket
from bybit_workbench.entry_cycle_recovery import (
    RecoveryCycleUnproven,
    SignedRecoveryInventoryReader,
    load_current_entry_cycle,
    position_fingerprint,
    project_cycle_executions,
)
from exact_close import (
    classify_exit,
    number,
    resolve_exchange_position_close,
    trigger_to_fill_slippage_pct,
)
from position_cycle import stable_cycle_ids
from protection_math import (
    calculate_initial_boundaries,
    calculate_operator_break_even_plan,
    calculate_protection_plan,
    trailing_start_preserves_protection,
)
from runtime_schema import (
    EXPECTED_RUNTIME_SCHEMA_VERSION,
    validate_runtime_schema_contract,
)
from safety_observer import api_get as safety_api_get

from bybit_workbench.exchange.bybit.account_connector_attestation import (
    attest_bybit_account_connector,
)
from bybit_workbench.account_entry_safety import (
    account_entry_safety_ready,
    latch_account_entry_safety,
)
from bybit_workbench.release_arm_safety import (
    PRIVATE_RECONNECT_GATE_REASON,
    REAL_ENTRY_RUNTIME_NOT_READY_REASON,
)
from bybit_workbench.sub_worker_scope import require_exact_sub_instance
from bybit_workbench.private_worker_status import (
    DEFAULT_STATUS_DIR,
    assert_sub_worker_isolation,
    private_worker_status_path,
)
from bybit_workbench.market_identity import bybit_instrument_id
from bybit_workbench.private_ws_subscriptions import (
    PRIVATE_TOPICS,
    confirm_private_subscriptions,
)
from bybit_workbench.private_ws_epoch import verified_private_ws_epoch
from bybit_workbench.strategy_position import StrategyPosition
from bybit_workbench.universal_exit.p90l90_real_pending import (
    p90_real_exit_no_pending,
)
from bybit_workbench.account_state_generation import (
    AccountStateGenerationUnavailable,
    current_complete_account_state_generation,
)
from bybit_workbench.exchange.bybit.mappers import map_rest_klines
from bybit_workbench.market_data.r10_execution_publication import (
    R10ExecutionPublicationUnavailable,
    read_r10_execution_quote,
    read_r10_exact_r1_causal_snapshot,
)
from bybit_workbench.exchange.bybit.effective_protection import effective_protection_from_account
from bybit_workbench.exchange.bybit.protection_intent import (
    initial_protection_surfaces_observed,
)
from bybit_workbench.exchange.bybit.time_calibration import (
    BybitTimeCalibration,
    build_bybit_time_calibration,
)
from bybit_workbench.universal_entry.market_watch import compute_r1_l53_stable_zone
from bybit_workbench.universal_entry.owner_full_contour_diagnostic import (
    MAIN_ID as OWNER_FULL_CONTOUR_MAIN_ID,
    SUB_ID as OWNER_FULL_CONTOUR_SUB_ID,
    VERSION as OWNER_FULL_CONTOUR_VERSION,
)
from bybit_workbench.universal_entry.r1_strategy import R1_STRATEGY_IDS, R1_SYMBOLS, R1_VERSION

from bybit_workbench.exchange_recovery import prove_orphan_closed_cycle

from bybit_workbench.entry_reservation_lifecycle import (
    finalize_failed_entry_command_reservation,
    mark_entry_order_acknowledged,
    resolve_cancelled_entry_reservation_after_reconcile,
)
from bybit_workbench.strategy_position_binding import (
    load_universal_entry_lineage,
    persist_universal_strategy_position,
    release_position_capital_reservation,
)
from bybit_workbench.universal_exit.contracts import ExitActionKind
from bybit_workbench.universal_exit.execution_bridge import validate_exit_mutation
from bybit_workbench.universal_exit.execution_store import mark_ambiguous_exit_command
from bybit_workbench.universal_exit.p90l90_exchange_safety import (
    p90_real_exchange_position_key,
    verify_p90_real_exchange_mutation,
)

PRIVATE_URL = os.environ.get("BYBIT_PRIVATE_WS", "wss://stream.bybit.kz/v5/private?max_active_time=1m")
TRADE_URL = os.environ.get("BYBIT_TRADE_WS", "wss://stream.bybit.kz/v5/trade?max_active_time=1m")
STATUS = Path("/var/lib/cripta/private_runtime/status.json")
running = True
status_lock = threading.Lock()
status: dict[str, object] = {"private": {"state": "starting"}, "trade": {"state": "starting"}}
REST_URL = os.environ.get("BYBIT_REST", "https://api.bybit.kz")
_tick_cache: dict[str, Decimal] = {}
_ticker_cache: dict[str, tuple[float, Decimal, Decimal, Decimal]] = {}
_slippage_cache: dict[str, tuple[float, Decimal]] = {}
EXCLUDED_TRADING_SYMBOLS = {"1000PEPEUSDT", "DOGEUSDT", "NEARUSDT", "XLMUSDT"}
SIGNAL_PICKUP_WINDOW_MS = int(os.environ.get("CRIPTA_SIGNAL_PICKUP_WINDOW_MS", "120000"))
BOT_INSTANCE_ID = os.environ.get("CRIPTA_BOT_INSTANCE_ID", "m3-mainnet-primary")
ENTRY_COMMAND_SOURCE = os.environ.get(
    "CRIPTA_ENTRY_COMMAND_SOURCE", "UNIVERSAL_ENTRY"
).strip().upper()
if ENTRY_COMMAND_SOURCE != "UNIVERSAL_ENTRY":
    raise RuntimeError(
        "R10_LEGACY_ENTRY_COMMAND_SOURCE_RETIRED:"
        f"{ENTRY_COMMAND_SOURCE}"
    )
PROCESS_STARTED_AT_MS = int(time.time() * 1000)
ACCOUNT_REF = "BYBIT:UNIFIED"
TRADING_ACCOUNT_ID = os.environ.get("CRIPTA_TRADING_ACCOUNT_ID", "").strip()
ACCOUNT_CONNECTOR_ID = os.environ.get("CRIPTA_ACCOUNT_CONNECTOR_ID", "").strip()
LOADED_RELEASE_COMMIT = os.environ.get("CRIPTA_RELEASE_COMMIT", "").strip().lower()
OWNER_DIAGNOSTIC_DISPATCH_GATE_REASON = (
    "owner full-contour diagnostic Entry window closed: diagnostic Entry dispatched"
)
SIGNED_ACCOUNT_MODE_PROOF_KEY = "__cripta_signed_account_mode"
# Credential provenance is proved from the exact systemd mount/config,
# independently of identity.account_connectors DB rows and secret payload fields.
MOUNTED_CREDENTIAL_REF = ""
MAIN_PRIVATE_CREDENTIAL_DIRECTORY = Path(
    "/run/credentials/cripta-private-runtime.service"
)
MAIN_PRIVATE_CREDENTIAL_REF = "systemd-credential:bybit-mainnet"
SIGNED_RECV_WINDOW = "5000"
SIGNED_READ_RECV_WINDOW = "10000"
SIGNED_READ_TIMEOUT_SECONDS = 5.0
SIGNED_MUTATION_TIMEOUT_SECONDS = 3.0
BYBIT_TIME_PROBE_MAX_RTT_MS = 1000.0
BYBIT_TIME_PROBE_ATTEMPTS = 3
PRIVATE_RECONNECT_RECOVERED_REASON = (
    "private WS reconnect recovered: verified R1 arm restored"
)


def private_worker_mounted_credential_ref(
    *,
    account_kind: str,
    credential_name: str,
    credential_directory: str,
    payload_ref: object,
) -> str:
    """Prove credential provenance from runtime mount/config, never DB state."""
    if account_kind == "MAIN":
        try:
            mounted_directory = Path(credential_directory).resolve(strict=True)
        except OSError:
            raise RuntimeError(
                "MAIN_PRIVATE_WORKER_CREDENTIAL_PROVENANCE_UNVERIFIED"
            ) from None
        if (
            credential_name != "bybit-mainnet"
            or mounted_directory != MAIN_PRIVATE_CREDENTIAL_DIRECTORY
        ):
            raise RuntimeError(
                "MAIN_PRIVATE_WORKER_CREDENTIAL_PROVENANCE_UNVERIFIED"
            )
        return MAIN_PRIVATE_CREDENTIAL_REF
    if account_kind == "SUB":
        return str(payload_ref or "").strip()
    raise RuntimeError("PRIVATE_WORKER_ACCOUNT_KIND_INVALID")


def validate_runtime_identity_contract(connection: psycopg.Connection) -> str:
    if not TRADING_ACCOUNT_ID or not ACCOUNT_CONNECTOR_ID:
        raise RuntimeError("TRADING_ACCOUNT_IDENTITY_CONFIG_MISSING")
    row = connection.execute(
        """SELECT a.venue_id,a.account_kind,a.account_type,a.environment,a.status,
                  c.status,v.venue_kind
             FROM identity.trading_accounts a
             JOIN identity.account_connectors c
               ON c.trading_account_id=a.trading_account_id
             JOIN identity.venues v ON v.venue_id=a.venue_id
            WHERE a.trading_account_id=%s
              AND c.account_connector_id=%s""",
        (TRADING_ACCOUNT_ID, ACCOUNT_CONNECTOR_ID),
    ).fetchone()
    if row is None:
        raise RuntimeError("TRADING_ACCOUNT_IDENTITY_NOT_REGISTERED")
    venue_id, account_kind, account_type, environment, account_status, connector_status, venue_kind = map(str, row)
    if (
        venue_id != "venue-bybit"
        or venue_kind != "CEX"
        or account_kind not in {"MAIN", "SUB"}
        or account_type != "UNIFIED"
        or environment != "MAINNET"
        or account_status != "ACTIVE"
        or connector_status != "ACTIVE"
    ):
        raise RuntimeError("TRADING_ACCOUNT_IDENTITY_MISMATCH")
    return account_kind


def authenticated_entry_connector_gate(
    connection: psycopg.Connection,
    key: str,
    secret: str,
) -> None:
    """New Entry only: prove this mounted key's actual Bybit UID and parent.

    Never block existing Exit/protection/reconciliation on a missing new-Entry
    attestation. The generic per-command failure path releases pre-ACK Entry
    resources without disabling other TradingAccounts.
    """
    if not key or not secret:
        raise RuntimeError("ENTRY_MOUNTED_API_CREDENTIAL_MISSING")
    result = attest_bybit_account_connector(
        connection,
        trading_account_id=TRADING_ACCOUNT_ID,
        account_connector_id=ACCOUNT_CONNECTOR_ID,
        verified_credential_ref=MOUNTED_CREDENTIAL_REF,
        signed_account_get=lambda: api_get(
            "/v5/user/query-api", {}, key, secret
        )[0],
        now=datetime.now(UTC),
    )
    if not result.ready:
        # Only stable reason tokens, never UID, signed response or credentials.
        raise RuntimeError(
            "ENTRY_ACCOUNT_IDENTITY_NOT_ATTESTED:" + ",".join(result.reasons)
        )


class PreMutationSafetyBlock(RuntimeError):
    """A safety prerequisite failed before any exchange mutation was sent."""


class ExchangeMutationBarrier(RuntimeError):
    """Mutation outcome or immediate post-mutation truth is uncertain."""


class P90RealExitHandoffBlocked(RuntimeError):
    """Confirmed Entry, but Exit preparation failed before an Exchange POST."""

    def __init__(self, position_id: str, reason: str) -> None:
        self.position_id = position_id
        super().__init__(reason)


class UnsafeBybitClock(PreMutationSafetyBlock):
    """Fresh Bybit-time calibration could not be established safely."""


class AmbiguousBybitMutation(ExchangeMutationBarrier):
    """Transport ended without deterministic exchange acknowledgement."""


class BybitMutationRejected(RuntimeError):
    """Bybit explicitly rejected the mutation."""


class EntryValidityReadUnavailable(RuntimeError):
    """Public market-data revalidation unavailable; no Exchange mutation was attempted."""


class ExchangeReadUnavailable(RuntimeError):
    """Read-only exchange truth could not be refreshed deterministically."""


# Measurement only: existing unit journal, no new database or credential path.
_ReadP = ParamSpec("_ReadP")
_ReadR = TypeVar("_ReadR")
_READ_TRACE_OPERATION: ContextVar[tuple[str, str] | None] = ContextVar(
    "private_read_operation", default=None,
)
_READ_TRACE_GENERATION: ContextVar[str | None] = ContextVar(
    "private_read_generation", default=None,
)
_READ_TRACE_PAGE: ContextVar[int | None] = ContextVar("private_read_page", default=None)
_READ_TRACE_REQUEST: ContextVar[str | None] = ContextVar("private_read_request", default=None)
_READ_TRACE_PAGE_SEQUENCE: ContextVar[dict[str, int] | None] = ContextVar(
    "private_read_page_sequence", default=None,
)


def _private_read_error(exc: BaseException) -> dict[str, object]:
    """Typed failure facts only: never exception text, URL, headers or response."""
    def fields(error: BaseException) -> dict[str, object]:
        result: dict[str, object] = {"class": type(error).__name__}
        if isinstance(error, urllib.error.HTTPError):
            result["http_status"] = error.code
        number = getattr(error, "errno", None)
        if type(number) is int:
            result["errno"] = number
        sqlstate = getattr(error, "sqlstate", None)
        if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
            result["sqlstate"] = sqlstate
        if type(error).__name__ == "P90RealFlatAccountUnverified":
            from bybit_workbench.universal_exit.p90l90_real_flat_account import (
                P90_REAL_FLAT_SAFE_FAILURE_CODES,
            )

            if str(error) in P90_REAL_FLAT_SAFE_FAILURE_CODES:
                result["code"] = str(error)
        elif type(error).__name__ == "P90RealRecoveryAccountUnverified":
            from bybit_workbench.universal_exit.p90l90_real_recovery_account import (
                P90_REAL_RECOVERY_SAFE_FAILURE_CODES,
            )

            if str(error) in P90_REAL_RECOVERY_SAFE_FAILURE_CODES:
                result["code"] = str(error)
        elif type(error).__name__ == "UnsafeBybitClock":
            for code in ("UNSAFE_BYBIT_TIME_PROBE_RTT", "BYBIT_TIME_CALIBRATION_UNAVAILABLE"):
                if str(error).startswith(code + " "):
                    result["code"] = code
                    break
        return result

    try:
        result = fields(exc)
        if isinstance(exc, urllib.error.URLError):
            reason = exc.reason
            if isinstance(reason, BaseException):
                result["reason"] = fields(reason)
            elif isinstance(reason, str):
                result["reason"] = {"class": "TEXT_REDACTED"}
        if exc.__cause__ is not None and exc.__cause__ is not exc:
            result["cause"] = fields(exc.__cause__)
        return result
    except Exception:
        return {"class": "TELEMETRY_ERROR_CLASSIFICATION_UNAVAILABLE"}


def _private_read_emit(event: str, **fields: object) -> None:
    """One compact record per logical read, on existing unit stderr."""
    try:
        scope = _READ_TRACE_OPERATION.get()
        data = {
            "event": event,
            "at_ms": time.time_ns() // 1_000_000,
            "account": "SUB" if _is_sub_private_worker() else "MAIN",
            "pid": os.getpid(),
            "operation": scope[0] if scope else None,
            "operation_id": scope[1] if scope else None,
            "generation": _READ_TRACE_GENERATION.get(),
            **fields,
        }
        # Single bounded write, no raw request or credential values.
        os.write(2, (json.dumps(data, separators=(",", ":"), ensure_ascii=True) + "\n").encode())
    except (OSError, ValueError, TypeError):
        # Logging must not change trading/read behavior; delivery is checked
        # separately during deployment.
        pass


def _private_read_operation(
    kind: str,
) -> Callable[[Callable[_ReadP, _ReadR]], Callable[_ReadP, _ReadR]]:
    def decorate(fn: Callable[_ReadP, _ReadR]) -> Callable[_ReadP, _ReadR]:
        @wraps(fn)
        def traced(*args: _ReadP.args, **kwargs: _ReadP.kwargs) -> _ReadR:
            started = time.perf_counter_ns()
            identity = str(started)
            token = _READ_TRACE_OPERATION.set((kind, identity))
            gen_token = _READ_TRACE_GENERATION.set(None)
            pages_token = _READ_TRACE_PAGE_SEQUENCE.set({})
            error: dict[str, object] | None = None
            outcome = "ERROR"
            try:
                result = fn(*args, **kwargs)
                outcome = "OK"
                return result
            except Exception as exc:
                error = _private_read_error(exc)
                raise
            finally:
                _private_read_emit(
                    "PRIVATE_READ_OPERATION_COMPLETE",
                    operation=kind, operation_id=identity, outcome=outcome,
                    elapsed_ms=round((time.perf_counter_ns() - started) / 1_000_000, 3),
                    error=error,
                )
                _READ_TRACE_PAGE_SEQUENCE.reset(pages_token)
                _READ_TRACE_GENERATION.reset(gen_token)
                _READ_TRACE_OPERATION.reset(token)

        return traced

    return decorate


def _private_get_result(payload: object) -> dict[str, object]:
    """Only numeric Bybit result code, row count and pagination presence."""
    if not isinstance(payload, dict):
        return {"ret_code": None, "response_shape": "NON_OBJECT"}
    value = payload.get("retCode")
    code = value if type(value) is int else None
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,10}", value):
        code = int(value)
    fields: dict[str, object] = {"ret_code": code}
    result = payload.get("result")
    if isinstance(result, dict):
        rows = result.get("list")
        if isinstance(rows, list):
            fields["rows"] = len(rows)
        fields["has_more"] = bool(result.get("nextPageCursor"))
    return fields


def api_get(
    path: str,
    params: dict[str, str],
    key: str = "",
    secret: str = "",
) -> tuple[dict[str, object], float]:
    """Bybit GET. Signed live reads get a wider window than trading mutations."""
    trace_started = time.perf_counter_ns()
    started_at_ms = time.time_ns() // 1_000_000
    request_id = str(trace_started)
    parent = _READ_TRACE_REQUEST.get()
    token = _READ_TRACE_REQUEST.set(request_id)
    operation = _READ_TRACE_OPERATION.get()
    page = _READ_TRACE_PAGE.get() if parent is None else None
    cursor_present = bool(params.get("cursor"))
    sequence = _READ_TRACE_PAGE_SEQUENCE.get()
    if page is None and path in (
        "/v5/position/list", "/v5/order/realtime", "/v5/order/history",
    ) and not params.get("symbol"):
        if not cursor_present:
            page = 1
        elif sequence is not None and path in sequence:
            page = sequence[path] + 1
        if sequence is not None and page is not None:
            sequence[path] = page
    attempts: list[dict[str, object]] = []
    calibration_ms: float | None = None
    failure: dict[str, object] | None = None
    outcome = "ERROR"
    phase = "PREPARE"
    try:
        if not key:
            phase = "PUBLIC_GET"
            attempt_started = time.perf_counter_ns()
            public_attempt: dict[str, object] = {"number": 1}
            attempts.append(public_attempt)
            try:
                payload, elapsed = safety_api_get(path, params, key, secret)
                public_attempt.update(_private_get_result(payload))
                outcome = "OK" if public_attempt["ret_code"] == 0 else "REJECTED"
                public_attempt["outcome"] = outcome
                return payload, elapsed
            except Exception as exc:
                public_attempt.update(outcome="ERROR", error=_private_read_error(exc))
                raise
            finally:
                public_attempt["elapsed_ms"] = round(
                    (time.perf_counter_ns() - attempt_started) / 1_000_000, 3,
                )

        query = urllib.parse.urlencode(sorted(params.items()))
        started = time.perf_counter()
        last_timestamp_ms = 0
        calibration: BybitTimeCalibration | None = None
        for attempt in range(2):
            phase = "SIGNING"
            candidate_ms = (
                int(time.time() * 1000)
                if calibration is None
                else calibration.now_ms()
            )
            timestamp_ms = max(candidate_ms, last_timestamp_ms + 1)
            last_timestamp_ms = timestamp_ms
            timestamp = str(timestamp_ms)
            signature = hmac.new(
                secret.encode(),
                f"{timestamp}{key}{SIGNED_READ_RECV_WINDOW}{query}".encode(),
                hashlib.sha256,
            ).hexdigest()
            request = urllib.request.Request(
                f"{REST_URL}{path}{'?' + query if query else ''}",
                headers={
                    "X-BAPI-API-KEY": key,
                    "X-BAPI-TIMESTAMP": timestamp,
                    "X-BAPI-RECV-WINDOW": SIGNED_READ_RECV_WINDOW,
                    "X-BAPI-SIGN": signature,
                    "User-Agent": "cripta-live-read/1",
                },
            )
            attempt_started = time.perf_counter_ns()
            info: dict[str, object] = {"number": attempt + 1}
            attempts.append(info)
            phase = "TRANSPORT"
            try:
                try:
                    with urllib.request.urlopen(
                        request,
                        timeout=SIGNED_READ_TIMEOUT_SECONDS,
                    ) as response:
                        http_status = getattr(response, "status", None)
                        if type(http_status) is int:
                            info["http_status"] = http_status
                        headers = getattr(response, "headers", None)
                        if headers is not None:
                            for header, label in (
                                ("X-Bapi-Limit", "rate_limit"),
                                ("X-Bapi-Limit-Status", "rate_remaining"),
                                ("X-Bapi-Limit-Reset-Timestamp", "rate_reset_ms"),
                            ):
                                value = headers.get(header)
                                if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
                                    info[label] = int(value)
                        phase = "DECODE"
                        payload = json.load(response)
                except (TimeoutError, urllib.error.URLError, OSError, ValueError) as exc:
                    info["error"] = _private_read_error(exc)
                    raise ExchangeReadUnavailable(
                        f"Bybit GET transport failed path={path} "
                        f"error={type(exc).__name__}:{exc}"
                    ) from exc

                phase = "RESPONSE_VALIDATION"
                info.update(_private_get_result(payload))
                if not isinstance(payload, dict):
                    raise ExchangeReadUnavailable(
                        f"Bybit GET returned non-object payload path={path}"
                    )
                code = int(payload.get("retCode", -1))
                info["ret_code"] = code
                info["outcome"] = (
                    "TIMESTAMP_RETRY" if code == 10002 and attempt == 0 else
                    "OK" if code == 0 else "REJECTED"
                )
            except Exception as exc:
                info["outcome"] = "ERROR"
                info["phase"] = phase
                if "error" not in info:
                    info["error"] = _private_read_error(exc)
                raise
            finally:
                info["elapsed_ms"] = round(
                    (time.perf_counter_ns() - attempt_started) / 1_000_000, 3,
                )

            if code == 10002 and attempt == 0:
                phase = "TIME_CALIBRATION"
                calibration_started = time.perf_counter_ns()
                try:
                    calibration = fresh_bybit_time_calibration()
                except Exception as exc:
                    raise ExchangeReadUnavailable(
                        "Bybit signed GET timestamp recovery could not calibrate "
                        f"exchange time: {type(exc).__name__}:{exc}"
                    ) from exc
                finally:
                    calibration_ms = round(
                        (time.perf_counter_ns() - calibration_started) / 1_000_000, 3,
                    )
                continue
            outcome = "OK" if code == 0 else "REJECTED"
            return payload, (time.perf_counter() - started) * 1000

        raise AssertionError("unreachable signed GET retry state")
    except Exception as exc:
        failure = _private_read_error(exc)
        raise
    finally:
        endpoint = path if re.fullmatch(r"/v5/[a-z0-9/-]{1,100}", path) else "UNRECOGNIZED"
        symbol = params.get("symbol")
        safe_symbol = (
            symbol if isinstance(symbol, str) and re.fullmatch(r"[A-Z0-9]{1,30}", symbol)
            else None
        )
        _private_read_emit(
            "BYBIT_GET_COMPLETE", request_id=request_id, parent_request_id=parent,
            started_at_ms=started_at_ms, operation_id=operation[1] if operation else None,
            endpoint=endpoint, signed=bool(key), symbol=safe_symbol,
            page=page, cursor_present=cursor_present,
            elapsed_ms=round((time.perf_counter_ns() - trace_started) / 1_000_000, 3),
            outcome=outcome, phase=phase, attempts=attempts,
            calibration_ms=calibration_ms, error=failure,
        )
        _READ_TRACE_REQUEST.reset(token)


def _r10_pg_publication_enabled() -> bool:
    """Source-only R10: existing Exchange-facing runtime stays OFF by default."""
    value = os.environ.get("CRIPTA_R10_EXECUTION_PUBLICATION", "0").strip()
    if value not in {"0", "1"}:
        raise R10ExecutionPublicationUnavailable(
            "R10_EXECUTION_PUBLICATION_FLAG_INVALID"
        )
    return value == "1"


def _r10_execution_quote(symbol: str):
    """Read exact original PG facts; no independent public REST fallback."""
    with db("private-execution-r10-quote") as source_db, (
        source_db.transaction()
    ):
        source_db.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        return read_r10_execution_quote(
            source_db, symbol=symbol, observed_at=datetime.now(UTC),
        )


def _r10_exact_r1_snapshot(symbol: str, *, history_limit: int):
    with db("private-execution-r10-r1-validity") as source_db, (
        source_db.transaction()
    ):
        source_db.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        return read_r10_exact_r1_causal_snapshot(
            source_db,
            symbol=symbol,
            observed_at=datetime.now(UTC),
            history_limit=history_limit,
        )


def executable_close_price(symbol: str, side: str) -> Decimal:
    """Execution-side quote from one PG publication if R10 is enabled."""
    if _r10_pg_publication_enabled():
        quote = _r10_execution_quote(symbol)
        # Preserve the existing side-specific executable-price convention.
        return quote.bid_price if side == "Buy" else quote.ask_price
    cached = _ticker_cache.get(symbol)
    if not cached or time.monotonic() - cached[0] > 1:
        payload, _ = api_get("/v5/market/tickers", {"category": "linear", "symbol": symbol})
        item = ((payload.get("result") or {}).get("list") or [{}])[0]
        cached = (
            time.monotonic(), Decimal(str(item.get("lastPrice") or 0)),
            Decimal(str(item.get("bid1Price") or 0)), Decimal(str(item.get("ask1Price") or 0)),
        )
        _ticker_cache[symbol] = cached
    _, last, bid, ask = cached
    price = bid if side == "Buy" else ask
    return price if price > 0 else last


def observed_adverse_slippage(connection: psycopg.Connection, symbol: str) -> Decimal:
    """Worst recent trigger-to-fill gap plus a small live reserve."""
    cached = _slippage_cache.get(symbol)
    if cached and time.monotonic() - cached[0] < 60:
        return cached[1]
    worst = Decimal("0")
    rows = connection.execute(
        """SELECT payload_json
             FROM runtime.private_events
            WHERE topic='order.linear'
              AND trading_account_id=%s
              AND identity_status='PROVEN'
            ORDER BY received_at_epoch_ms DESC
            LIMIT 5000""",
        (TRADING_ACCOUNT_ID,),
    ).fetchall()
    for (raw_payload,) in rows:
        payload = json.loads(raw_payload)
        items = payload if isinstance(payload, list) else payload.get("data", [])
        for item in items:
            if item.get("symbol") != symbol or item.get("orderStatus") != "Filled":
                continue
            trigger = Decimal(str(item.get("triggerPrice") or 0))
            fill = Decimal(str(item.get("avgPrice") or 0))
            if trigger <= 0 or fill <= 0:
                continue
            gap = ((trigger - fill) / trigger if item.get("side") == "Sell"
                   else (fill - trigger) / trigger)
            worst = max(worst, gap)
    reserve = max(Decimal("0.0002"), worst + Decimal("0.0002"))
    _slippage_cache[symbol] = (time.monotonic(), reserve)
    return reserve


def db(application_name: str) -> psycopg.Connection:
    return psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql "
        f"application_name={application_name}"
    )


def _is_sub_private_worker() -> bool:
    """Configured worker role; not inferred from another account's state."""
    return (
        os.environ.get("CRIPTA_PRIVATE_WORKER_ACCOUNT_KIND", "MAIN").strip().upper()
        == "SUB"
    )


def _r10_safe_denial_code(exc: BaseException) -> str:
    """Only durable, non-secret internal R10/Strategy codes survive this gate."""
    value = str(exc).strip()
    safe_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_:")
    if (
        0 < len(value) <= 180
        and set(value) <= safe_chars
        and (
            isinstance(exc, R10ExecutionPublicationUnavailable)
            and value.startswith("R10_")
            or isinstance(exc, ValueError)
            and value.startswith("P90_REAL_ATTACHED_")
        )
    ):
        return value
    if isinstance(exc, psycopg.Error):
        return "R10_DB_READ_FAILED"
    if isinstance(exc, OSError):
        return "R10_OS_READ_FAILED"
    return "R10_PRE_SEND_PROOF_UNAVAILABLE"


def _private_worker_safe_error(exc: BaseException) -> str:
    """SUB diagnostics may persist only whitelisted internal stable tokens."""
    if _is_sub_private_worker():
        message = str(exc).strip()
        if isinstance(exc, PreMutationSafetyBlock) and (
            message.startswith("OWNER_FULL_CONTOUR_")
            or message.startswith("CRITICAL_LIFECYCLE_FAULT:")
        ):
            safe_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_:-")
            if 0 < len(message) <= 180 and set(message) <= safe_chars:
                return f"{type(exc).__name__}:{message}"
        # R10 pre-send errors are wholly internal stable tokens. Retain the
        # exact code also on SUB; never persist raw exceptions or credentials.
        prefix = "R10_P90_ORIGINAL_PUBLICATION_INVALID:"
        if (
            isinstance(exc, PreMutationSafetyBlock)
            and message.startswith(prefix)
            and 0 < len(message) <= 260
            and set(message) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_:")
        ):
            return f"{type(exc).__name__}:{message}"
        # Keep only typed, allowlisted POSTFILL source failures for SUB audit.
        prefix = "P90_REAL_FIRST_FILL_NATIVE_EXIT_HANDOFF_UNVERIFIED:"
        if message.startswith(prefix) and isinstance(exc, ExchangeMutationBarrier):
            code = message[len(prefix):]
            if (
                0 < len(code) <= 120
                and code.startswith((
                    "P90_REAL_MARKET_SOURCE_", "P90_REAL_POSTFILL_SOURCE_",
                    "P90_REAL_POSTFILL_",
                ))
                and set(code) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
            ):
                return f"{type(exc).__name__}:{message}"
        return type(exc).__name__
    return f"{type(exc).__name__}: {exc}"


def disarm_new_entries(connection: psycopg.Connection, reason: str) -> None:
    """Fail closed on Entry only; a SUB may not disarm unrelated accounts."""
    if _is_sub_private_worker():
        # An exception message may contain signed transport diagnostics.
        # Persist only an internal stable category, never raw credentials,
        # response bodies, signed URLs or their fragments.
        safety_reason = (
            "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"
            if reason == PRIVATE_RECONNECT_GATE_REASON
            else "PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED"
        )
        # Reconciliation may have left an aborted/uncommitted PostgreSQL
        # transaction. The safety latch must not inherit that transaction.
        connection.rollback()
        latch_account_entry_safety(
            connection,
            trading_account_id=TRADING_ACCOUNT_ID,
            account_connector_id=ACCOUNT_CONNECTOR_ID,
            reason=safety_reason,
        )
        connection.commit()
        return
    now_ms = int(time.time() * 1000)
    # A reconnect is a technical stop, not a replacement for an existing
    # owner DISARM/safety barrier. Keep the original closed state and timestamp.
    connection.execute(
        """UPDATE control.execution_gates
           SET enabled=0,reason=%s,updated_at_epoch_ms=%s
           WHERE mode='mainnet' AND (enabled<>0 OR %s<>%s)""",
        (reason, now_ms, reason, PRIVATE_RECONNECT_GATE_REASON),
    )
    connection.commit()



def mainnet_gate_enabled(connection: psycopg.Connection) -> bool:
    row = connection.execute(
        "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
    ).fetchone()
    return bool(row and row[0])


def restore_r1_gate_after_verified_reconnect(
    connection: psycopg.Connection,
    *,
    reconnect_started_ms: int,
    hot_positions: int,
    hot_orders: int,
) -> bool:
    """Restore an already owner-armed R1 cohort after a complete fresh snapshot.

    Existing Exchange positions and orders do not veto unrelated strategies.
    """

    gate = connection.execute(
        "SELECT enabled,reason FROM control.execution_gates WHERE mode='mainnet' FOR UPDATE"
    ).fetchone()
    if (
        not gate
        or bool(gate[0])
        or str(gate[1] or "") != PRIVATE_RECONNECT_GATE_REASON
    ):
        connection.rollback()
        return False

    try:
        release_commit = Path("/proc/self/cwd/INSTALLED_COMMIT").read_text(
            encoding="utf-8"
        ).strip()
    except OSError:
        connection.rollback()
        return False
    if len(release_commit) != 40:
        connection.rollback()
        return False

    expected_ids = set(R1_STRATEGY_IDS.values())
    active_sessions = connection.execute(
        """SELECT strategy_id
             FROM control.live_arm_sessions
            WHERE state='ACTIVE'
              AND release_commit=%s
              AND strategy_version=%s""",
        (release_commit, R1_VERSION),
    ).fetchall()
    if len(active_sessions) != 5 or {str(row[0]) for row in active_sessions} != expected_ids:
        connection.rollback()
        return False
    if connection.execute(
        "SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'"
    ).fetchone()[0] != 5:
        connection.rollback()
        return False

    permissions = connection.execute(
        """SELECT strategy_id,strategy_version
             FROM strategy_entry.execution_permissions
            WHERE enabled=true"""
    ).fetchall()
    if len(permissions) != 5 or {
        (str(row[0]), str(row[1])) for row in permissions
    } != {(strategy_id, R1_VERSION) for strategy_id in expected_ids}:
        connection.rollback()
        return False

    activations = connection.execute(
        """SELECT strategy_id,strategy_version
             FROM strategy_entry.strategy_activations
            WHERE enabled=true"""
    ).fetchall()
    if len(activations) != 5 or {
        (str(row[0]), str(row[1])) for row in activations
    } != {(strategy_id, R1_VERSION) for strategy_id in expected_ids}:
        connection.rollback()
        return False

    reconciliation = connection.execute(
        """SELECT started_at_epoch_ms,finished_at_epoch_ms,reason,ok,positions,orders
             FROM runtime.reconciliation_runs
            WHERE trading_account_id=%s
              AND identity_status='PROVEN'
            ORDER BY id DESC LIMIT 1""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    if (
        not reconciliation
        or int(reconciliation[0]) < reconnect_started_ms
        or str(reconciliation[2]) != "reconnect"
        or not bool(reconciliation[3])
        or int(reconciliation[4]) != hot_positions
        or int(reconciliation[5]) != hot_orders
    ):
        connection.rollback()
        return False

    wallet = connection.execute(
        """SELECT refreshed_at_epoch_ms,payload_json::jsonb->>'accountType'
             FROM runtime.wallet_latest
            WHERE singleton=1
              AND trading_account_id=%s
              AND identity_status='PROVEN'""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    if (
        not wallet
        or int(wallet[0]) < reconnect_started_ms
        or str(wallet[1]) != "UNIFIED"
    ):
        connection.rollback()
        return False

    mode_rows = connection.execute(
        """SELECT DISTINCT ON (instrument)
                  instrument,position_mode,position_idx,observed_at,fresh_until
             FROM runtime.position_mode_states
            WHERE account_ref='BYBIT:UNIFIED'
              AND trading_account_id=%s
              AND identity_status='PROVEN'
              AND product_category='LINEAR'
              AND instrument = ANY(%s)
              AND observed_at >= to_timestamp(%s / 1000.0)
            ORDER BY instrument,observed_at DESC""",
        (TRADING_ACCOUNT_ID, list(R1_SYMBOLS), reconnect_started_ms),
    ).fetchall()
    now = datetime.now(UTC)
    if len(mode_rows) != 5 or {str(row[0]) for row in mode_rows} != set(R1_SYMBOLS):
        connection.rollback()
        return False
    if any(
        str(row[1]) != "ONE_WAY"
        or int(row[2] if row[2] is not None else -1) != 0
        or row[4] is None
        or row[4].astimezone(UTC) < now
        for row in mode_rows
    ):
        connection.rollback()
        return False

    now_ms = int(time.time() * 1000)
    connection.execute(
        """UPDATE control.execution_gates
              SET enabled=1,reason=%s,updated_at_epoch_ms=%s
            WHERE mode='mainnet'
              AND enabled=0
              AND reason=%s""",
        (PRIVATE_RECONNECT_RECOVERED_REASON, now_ms, PRIVATE_RECONNECT_GATE_REASON),
    )
    connection.execute(
        """INSERT INTO control.execution_gate_events(
               at_epoch_ms,mode,previous_enabled,requested_enabled,
               resulting_enabled,reason,source,origin,request_id,settings_version)
           VALUES(%s,'mainnet',false,true,true,%s,
                  'private_runtime','safety_recovery',%s,%s)""",
        (
            now_ms,
            PRIVATE_RECONNECT_RECOVERED_REASON,
            f"private-reconnect-recover-{reconnect_started_ms}",
            R1_VERSION,
        ),
    )
    connection.commit()
    return True


def _critical_lifecycle_fault_code(connection: psycopg.Connection) -> str | None:
    return entry_blocking_lifecycle_fault(
        connection, trading_account_id=TRADING_ACCOUNT_ID,
    )


def _dispatched_owner_diagnostic_allows_closed_gate(
    connection: psycopg.Connection,
    *,
    command_id: str,
) -> bool:
    """Recognize only an exact diagnostic command already handed to Execution."""
    if (
        not command_id
        or not TRADING_ACCOUNT_ID
        or not ACCOUNT_CONNECTOR_ID
        or len(LOADED_RELEASE_COMMIT) != 40
        or any(char not in "0123456789abcdef" for char in LOADED_RELEASE_COMMIT)
    ):
        return False
    row = connection.execute(
        """SELECT r.state,r.strategy_id,r.strategy_version,
                  r.trading_account_id,r.account_connector_id,r.release_commit,
                  r.entry_execution_request_id,r.entry_command_id,
                  c.command_type,c.state,c.trading_account_id,c.identity_status,
                  d.state,g.enabled,g.reason,
                  EXISTS(
                    SELECT 1 FROM strategy_entry.execution_permissions p
                     WHERE p.strategy_id=r.strategy_id
                       AND p.strategy_version=r.strategy_version
                       AND p.strategy_config_fingerprint=r.strategy_config_fingerprint
                       AND p.enabled=true
                  ),
                  EXISTS(
                    SELECT 1 FROM control.live_arm_sessions l
                     WHERE l.strategy_id=r.strategy_id
                       AND l.strategy_version=r.strategy_version
                       AND l.symbol=r.symbol
                       AND l.release_commit=r.release_commit
                       AND l.state='ACTIVE'
                  ),
                  EXISTS(
                    SELECT 1 FROM control.account_live_arm_sessions a
                     WHERE a.strategy_id=r.strategy_id
                       AND a.strategy_version=r.strategy_version
                       AND a.symbol=r.symbol
                       AND a.release_commit=r.release_commit
                       AND a.trading_account_id=r.trading_account_id
                       AND a.state='ACTIVE'
                  )
             FROM control.owner_full_contour_diagnostic_runs r
             JOIN runtime.trade_commands c
               ON c.command_id=r.entry_command_id
             JOIN strategy_entry.execution_dispatches d
               ON d.execution_request_id=r.entry_execution_request_id
              AND d.command_id=r.entry_command_id
              AND d.strategy_id=r.strategy_id
              AND d.strategy_version=r.strategy_version
              AND d.strategy_config_fingerprint=r.strategy_config_fingerprint
             JOIN control.execution_gates g ON g.mode='mainnet'
            WHERE r.entry_command_id=%s""",
        (command_id,),
    ).fetchone()
    if row is None:
        return False
    return (
        str(row[0]) == "DISPATCHED"
        and str(row[1]) in {OWNER_FULL_CONTOUR_MAIN_ID, OWNER_FULL_CONTOUR_SUB_ID}
        and str(row[2]) == OWNER_FULL_CONTOUR_VERSION
        and str(row[3]) == TRADING_ACCOUNT_ID
        and str(row[4]) == ACCOUNT_CONNECTOR_ID
        and str(row[5]) == LOADED_RELEASE_COMMIT
        and bool(row[6])
        and str(row[7]) == command_id
        and str(row[8]) == "entry"
        and str(row[9]) == "queued"
        and str(row[10]) == TRADING_ACCOUNT_ID
        and str(row[11]) == "PROVEN"
        and str(row[12]) == "DISPATCHED"
        and not bool(row[13])
        and str(row[14]) == OWNER_DIAGNOSTIC_DISPATCH_GATE_REASON
        and not bool(row[15])
        and not bool(row[16])
        and not bool(row[17])
    )


def entry_runtime_readiness(
    connection: psycopg.Connection,
    *,
    command_id: str | None = None,
) -> tuple[bool, str]:
    gate = connection.execute(
        "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
    ).fetchone()
    if (
        (not gate or not bool(gate[0]))
        and not (
            command_id
            and _dispatched_owner_diagnostic_allows_closed_gate(
                connection,
                command_id=command_id,
            )
        )
    ):
        return False, "NEW_ENTRY_GATE_DISARMED"
    private = status.get("private", {})
    if not isinstance(private, dict) or private.get("state") != "connected":
        return False, "PRIVATE_WS_NOT_CONNECTED"
    try:
        current_complete_account_state_generation(
            connection,
            account_ref=ACCOUNT_REF,
            trading_account_id=TRADING_ACCOUNT_ID,
        )
    except AccountStateGenerationUnavailable:
        return False, "MANDATORY_EXCHANGE_STATE_STALE"
    if not connection.execute(
        "SELECT 1 FROM runtime.trade_settings WHERE singleton=1"
    ).fetchone():
        return False, "SERVER_TRADING_SETTINGS_MISSING"
    unresolved = connection.execute(
        """SELECT 1 FROM runtime.trade_commands
           WHERE command_type='entry' AND state='running'
             AND error LIKE 'EXCHANGE_MUTATION_BARRIER:%%'
             AND (trading_account_id=%s AND identity_status='PROVEN')
           LIMIT 1""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    if unresolved:
        return False, "AMBIGUOUS_EXCHANGE_MUTATION"
    ambiguous = connection.execute(
        """SELECT 1 FROM runtime.trade_commands
           WHERE command_type='entry' AND state IN ('queued','running')
             AND requested_at_epoch_ms < %s
             AND (trading_account_id=%s AND identity_status='PROVEN')
           LIMIT 1""",
        (PROCESS_STARTED_AT_MS, TRADING_ACCOUNT_ID),
    ).fetchone()
    if ambiguous:
        return False, "AMBIGUOUS_PRESTART_ENTRY_COMMAND"
    pending_owned = connection.execute(
        """SELECT 1 FROM runtime.hot_orders o
           JOIN runtime.trade_commands c ON c.command_id=o.order_link_id
           WHERE c.command_type='entry'
             AND o.trading_account_id=%s
             AND o.identity_status='PROVEN'
             AND o.order_status IN ('New','PartiallyFilled','Untriggered')
           LIMIT 1""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    if pending_owned:
        return False, "BOT_OWNED_PENDING_ENTRY_REMAINS"
    for symbol, raw_payload in connection.execute(
        """SELECT symbol,payload_json FROM runtime.hot_positions
            WHERE trading_account_id=%s
              AND identity_status='PROVEN'""",
        (TRADING_ACCOUNT_ID,),
    ).fetchall():
        raw = (
            raw_payload
            if isinstance(raw_payload, dict)
            else json.loads(raw_payload)
        )
        stop = Decimal(str(raw.get("stopLoss") or 0))
        trailing = Decimal(str(raw.get("trailingStop") or 0))
        if stop <= 0 and trailing <= 0:
            return False, f"UNPROTECTED_EXCHANGE_POSITION:{symbol}"
    fault_code = _critical_lifecycle_fault_code(connection)
    if fault_code is not None:
        return False, f"CRITICAL_LIFECYCLE_FAULT:{fault_code}"
    return True, "REARM_READY"


def refresh_recent_executions(
    connection: psycopg.Connection, key: str, secret: str
) -> None:
    items = _complete_exchange_inventory(
        "/v5/execution/list", {"category": "linear", "limit": "100"}, key, secret
    )
    now = int(time.time() * 1000)
    for item in items:
        connection.execute(
            """INSERT INTO runtime.executions(
                exec_id,order_id,order_link_id,symbol,side,exec_qty,exec_price,
                exec_fee,exec_time_ms,received_at_epoch_ms,payload_json,
                trading_account_id,account_connector_id,identity_status)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'PROVEN')
                ON CONFLICT(trading_account_id,exec_id) DO UPDATE SET
                  trading_account_id=excluded.trading_account_id,
                  account_connector_id=excluded.account_connector_id,
                  identity_status='PROVEN'""",
            (
                item.get("execId", ""),
                item.get("orderId", ""),
                item.get("orderLinkId", ""),
                item.get("symbol", ""),
                item.get("side", ""),
                item.get("execQty", ""),
                item.get("execPrice", ""), item.get("execFee", ""),
                int(item.get("execTime") or 0), now,
                json.dumps(item, ensure_ascii=False),
                TRADING_ACCOUNT_ID,
                ACCOUNT_CONNECTOR_ID,
            ),
        )
    connection.commit()


def cancel_bot_owned_pending_entry_orders(
    connection: psycopg.Connection, key: str, secret: str
) -> int:
    rows = connection.execute(
        """SELECT o.order_id,o.symbol,o.payload_json
           FROM runtime.hot_orders o
           JOIN runtime.trade_commands c ON c.command_id=o.order_link_id
           WHERE c.command_type='entry'
             AND o.trading_account_id=%s
             AND o.identity_status='PROVEN'
             AND o.order_status IN ('New','PartiallyFilled','Untriggered')""",
        (TRADING_ACCOUNT_ID,),
    ).fetchall()
    cancelled = 0
    for order_id, symbol, raw_payload in rows:
        raw = raw_payload if isinstance(raw_payload, dict) else json.loads(raw_payload)
        if bool(raw.get("reduceOnly")) or bool(raw.get("closeOnTrigger")):
            continue
        api_post(
            "/v5/order/cancel",
            {"category": "linear", "symbol": symbol, "orderId": order_id},
            key,
            secret,
            accepted_codes=(110001,),
        )
        cancelled += 1
    if cancelled:
        reconcile(connection, key, secret, "restart_entry_cancel")
    return cancelled


_f01_inventory_cache = None
_f01_inventory_lock = threading.RLock()
_f01_recovery_denials: dict[str, str] = {}


def _f01_signed_inventory(start_ms: int, key: str, secret: str):
    global _f01_inventory_cache
    with _f01_inventory_lock:
        cached = _f01_inventory_cache
        if (cached is not None and cached.start_ms <= start_ms <= cached.end_ms
                and 0 <= int(time.time() * 1000) - cached.observed_ms <= 5000):
            return cached
        reader = SignedRecoveryInventoryReader(
            lambda endpoint, params: api_get(endpoint, params, key, secret)[0],
            account=TRADING_ACCOUNT_ID, connector=ACCOUNT_CONNECTOR_ID,
            clock_ms=lambda: int(time.time() * 1000),
        )
        # Failed/partial reads never replace a previously certified snapshot.
        inventory = reader.read(start_ms)
        _f01_inventory_cache = inventory
        return inventory


def _f01_recovery_denied(connection, entry_id: str, symbol: str, reason: str) -> None:
    # Durable scoped diagnostics, once per changed verdict; no gate/arm writer.
    if _f01_recovery_denials.get(entry_id) == reason:
        return
    connection.execute(
        """INSERT INTO runtime.connection_events(
               at_epoch_ms,channel,event,details_json,
               trading_account_id,account_connector_id,identity_status)
           VALUES(%s,'recovery','F01_CURRENT_CYCLE_UNPROVEN',%s,%s,%s,'PROVEN')""",
        (int(time.time() * 1000), json.dumps({"entry_command_id": entry_id,
            "symbol": symbol, "reason": reason, "mutation_sent": False}),
         TRADING_ACCOUNT_ID, ACCOUNT_CONNECTOR_ID),
    )
    _f01_recovery_denials[entry_id] = reason
    atomic_status("recovery", {"state": "BLOCKED", "symbol": symbol,
                              "entry_command_id": entry_id, "reason": reason})


def _f01_current_cycle(connection, entry_id: str, symbol: str, key: str, secret: str):
    """One shared proof BEFORE ownership, queued protection or Exchange mutation."""
    try:
        cycle = load_current_entry_cycle(
            connection, account=TRADING_ACCOUNT_ID, connector=ACCOUNT_CONNECTOR_ID,
            entry_command_id=entry_id, symbol=symbol,
            inventory_provider=lambda start: _f01_signed_inventory(start, key, secret),
            now_ms=lambda: int(time.time() * 1000),
        )
    except (RecoveryCycleUnproven, ValueError, TypeError, KeyError) as exc:
        reason = str(exc) if isinstance(exc, RecoveryCycleUnproven) else "F01_INVALID_SOURCE_DATA"
        _f01_recovery_denied(connection, entry_id, symbol, reason)
        return None
    command = connection.execute(
        """SELECT payload_json FROM runtime.trade_commands WHERE command_id=%s
            AND command_type='entry' AND state='completed'
            AND trading_account_id=%s AND identity_status='PROVEN'""",
        (entry_id, TRADING_ACCOUNT_ID),
    ).fetchone()
    if command is None:
        _f01_recovery_denied(connection, entry_id, symbol, "F01_ENTRY_COMMAND_UNPROVEN")
        return None
    try:
        payload = command[0] if isinstance(command[0], dict) else json.loads(command[0])
        if not isinstance(payload, dict):
            raise ValueError("Entry payload must be an object")
        initial_protection_contract(payload)
    except (RuntimeError, ValueError, TypeError, InvalidOperation):
        _f01_recovery_denied(connection, entry_id, symbol, "F01_ENTRY_CONTRACT_UNPROVEN")
        return None
    if payload.get("source") == "universal_entry":
        try:
            lineage = load_universal_entry_lineage(
                connection, command_id=entry_id, command_payload=payload,
            )
        except (RuntimeError, ValueError):
            lineage = None
        if lineage is None:
            _f01_recovery_denied(connection, entry_id, symbol, "F01_STRATEGY_LINEAGE_UNPROVEN")
            return None
    elif connection.execute(
        "SELECT 1 FROM runtime.entry_geometry_bindings WHERE entry_command_id=%s", (entry_id,),
    ).fetchone() is None:
        _f01_recovery_denied(connection, entry_id, symbol, "F01_STRATEGY_LINEAGE_UNPROVEN")
        return None
    try:
        project_cycle_executions(connection, cycle)
    except RecoveryCycleUnproven as exc:
        _f01_recovery_denied(connection, entry_id, symbol, str(exc))
        return None
    _f01_recovery_denials.pop(entry_id, None)
    return cycle


def _f01_position_matches(cycle, position) -> bool:
    try:
        return position_fingerprint(position) == cycle.fingerprint
    except (RecoveryCycleUnproven, ValueError, TypeError, KeyError):
        return False


def _f01_stamp_partial_cycle(connection, cycle) -> None:
    if cycle.remaining_qty == cycle.filled_qty:
        return
    # A derived current projection, never a rewrite of historical Entry fills.
    connection.execute(
        """UPDATE runtime.hot_positions
              SET payload_json=payload_json::jsonb || %s::jsonb
            WHERE trading_account_id=%s AND symbol=%s AND position_idx=%s
              AND identity_status='PROVEN' AND side=%s AND size::numeric=%s""",
        (json.dumps({"__cripta_entry_cycle": cycle.certificate()}), TRADING_ACCOUNT_ID,
         cycle.position["symbol"], int(cycle.position["positionIdx"]),
         cycle.position["side"], cycle.remaining_qty),
    )


def _f01_finish_without_mutation(connection, command_id: str, *, reason: str,
                                 failed: bool) -> None:
    connection.execute(
        """UPDATE runtime.trade_commands SET state=%s,finished_at_epoch_ms=%s,
                  error=%s,result_json=%s WHERE command_id=%s
              AND trading_account_id=%s AND identity_status='PROVEN'""",
        ("failed" if failed else "completed", int(time.time() * 1000),
         reason if failed else "",
         json.dumps({"mutation_sent": False, "reason": reason}),
         command_id, TRADING_ACCOUNT_ID),
    )
    connection.commit()


def _f01_claim_protection_attempt(connection, entry_id: str, symbol: str,
                                  command_id: str = "") -> bool:
    """Durable before POST: a crash/timeout can never authorize another try."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                       (TRADING_ACCOUNT_ID,))
    prior = connection.execute(
        """SELECT 1 FROM runtime.connection_events
             WHERE trading_account_id=%s AND event='F01_PROTECTION_MUTATION_ATTEMPT'
               AND details_json::jsonb->>'entry_command_id'=%s
           UNION ALL
           SELECT 1 FROM runtime.trade_commands
             WHERE trading_account_id=%s AND command_type='initial_protection'
               AND payload_json::jsonb->>'entry_command_id'=%s
               AND state IN ('running','failed','completed') AND command_id<>%s
           LIMIT 1""",
        (TRADING_ACCOUNT_ID, entry_id, TRADING_ACCOUNT_ID, entry_id, command_id),
    ).fetchone()
    if prior is not None:
        _f01_recovery_denied(connection, entry_id, symbol,
                             "F01_PRIOR_PROTECTION_ATTEMPT_NO_AUTOMATIC_REPLAY")
        return False
    connection.execute(
        """INSERT INTO runtime.connection_events(
               at_epoch_ms,channel,event,details_json,
               trading_account_id,account_connector_id,identity_status)
           VALUES(%s,'recovery','F01_PROTECTION_MUTATION_ATTEMPT',%s,%s,%s,'PROVEN')""",
        (int(time.time() * 1000), json.dumps({"entry_command_id": entry_id,
            "symbol": symbol, "command_id": command_id, "outcome": "NOT_YET_KNOWN"}),
         TRADING_ACCOUNT_ID, ACCOUNT_CONNECTOR_ID),
    )
    # The marker must survive even if POST/its response/the next process fails.
    connection.commit()
    return True


def protect_recovered_bot_positions(
    connection: psycopg.Connection,
    key: str,
    secret: str,
) -> int:
    """Restore initial server protection only for exact bot Entry cycles."""
    # Serialize selection and use of this account's current inventory with
    # reconciliation/close projection. CLOSED history is never a fill candidate.
    connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (TRADING_ACCOUNT_ID,),
    )
    rows = connection.execute(
        """WITH candidates AS (
             SELECT c.command_id,c.symbol,min(e.exec_time_ms) AS fill_time_ms,c.payload_json
           FROM runtime.trade_commands c
           JOIN runtime.executions e ON e.order_link_id=c.command_id
           WHERE c.command_type='entry' AND c.state='completed'
             AND (c.trading_account_id=%s AND c.identity_status='PROVEN')
             AND (e.trading_account_id=%s AND e.identity_status='PROVEN')
             AND NOT EXISTS (
                 SELECT 1 FROM runtime.recovered_closed_entry_cycles recovered
                  WHERE recovered.entry_order_id=e.order_id
                    AND recovered.entry_execution_ids @> jsonb_build_array(e.exec_id)
             )
             AND NOT EXISTS (
                 SELECT 1 FROM runtime.position_ownership closed_cycle
                  WHERE closed_cycle.entry_command_id=c.command_id
                    AND closed_cycle.trading_account_id=c.trading_account_id
                    AND closed_cycle.state='CLOSED'
             )
             AND COALESCE(
                   (e.payload_json::jsonb->>'closedSize')::numeric,
                   0
                 )=0
           GROUP BY c.command_id,c.symbol,c.payload_json
           )
           SELECT command_id,symbol,fill_time_ms,payload_json
           FROM (
               SELECT candidates.*,count(*) OVER (PARTITION BY symbol) AS active_cycles
               FROM candidates
           ) scoped
           WHERE active_cycles=1 ORDER BY fill_time_ms""",
        (TRADING_ACCOUNT_ID, TRADING_ACCOUNT_ID),
    ).fetchall()
    protected = 0

    for command_id, symbol, _fill_time_ms, raw_entry_payload in rows:
        cycle = _f01_current_cycle(connection, str(command_id), str(symbol), key, secret)
        if cycle is None:
            continue
        position_row = connection.execute(
            """SELECT side,entry_price,payload_json
               FROM runtime.hot_positions
               WHERE symbol=%s
                 AND trading_account_id=%s
                 AND identity_status='PROVEN'
               ORDER BY position_idx LIMIT 1""",
            (symbol, TRADING_ACCOUNT_ID),
        ).fetchone()
        if position_row is None:
            continue

        raw = dict(cycle.position)
        stop = Decimal(str(raw.get("stopLoss") or 0))
        trailing = Decimal(str(raw.get("trailingStop") or 0))
        if stop > 0 or trailing > 0:
            continue

        actual_entry = cycle.entry_avg_fill
        if actual_entry <= 0:
            raise RuntimeError(
                f"recovered position has no actual avg fill symbol={symbol}"
            )

        instruments, _ = api_get(
            "/v5/market/instruments-info",
            {"category": "linear", "symbol": str(symbol)},
        )
        if int(instruments.get("retCode", -1)) != 0:
            raise RuntimeError(
                f"instrument lookup failed during recovery symbol={symbol}"
            )
        instrument = ((instruments.get("result") or {}).get("list") or [{}])[0]
        tick = Decimal(
            str((instrument.get("priceFilter") or {}).get("tickSize") or 0)
        )
        if tick <= 0:
            raise RuntimeError(
                f"recovered position has no tick size symbol={symbol}"
            )

        entry_payload = (
            raw_entry_payload
            if isinstance(raw_entry_payload, dict)
            else json.loads(str(raw_entry_payload))
        )
        contract = initial_protection_contract(entry_payload)
        actual_stop, actual_target = resolve_initial_protection_boundaries(
            entry=actual_entry,
            side=str(raw["side"]),
            tick=tick,
            contract=contract,
        )
        protection_request: dict[str, object] = {
            "category": "linear",
            "symbol": str(symbol),
            "positionIdx": int(raw.get("positionIdx") or 0),
            "tpslMode": str(contract["tpsl_mode"]),
            "stopLoss": str(actual_stop),
            "slTriggerBy": str(contract["trigger_by"]),
            "slOrderType": "Market",
        }
        if actual_target is not None and Decimal(str(raw.get("takeProfit") or 0)) <= 0:
            protection_request.update(
                {
                    "takeProfit": str(actual_target),
                    "tpTriggerBy": str(contract["trigger_by"]),
                    "tpOrderType": "Market",
                }
            )
        # History read and instrument lookup are not an Exchange CAS. Recheck
        # the exact position version immediately before the one mutation.
        fresh, _ = api_get(
            "/v5/position/list", {"category": "linear", "symbol": str(symbol)}, key, secret,
        )
        fresh_rows = ((fresh.get("result") or {}).get("list") or [])
        exact = [p for p in fresh_rows if str(p.get("positionIdx")) == str(raw["positionIdx"])
                 and Decimal(str(p.get("size") or 0)) > 0]
        if (fresh.get("retCode") != 0 or len(exact) != 1
                or not _f01_position_matches(cycle, exact[0])):
            _f01_recovery_denied(connection, str(command_id), str(symbol),
                                 "F01_POSITION_CHANGED_BEFORE_PROTECTION")
            continue
        if not _f01_claim_protection_attempt(connection, str(command_id), str(symbol)):
            continue
        api_post(
            "/v5/position/trading-stop",
            protection_request,
            key,
            secret,
        )
        reconcile(
            connection,
            key,
            secret,
            "restart_recovered_entry_protection",
        )

        verified = connection.execute(
            """SELECT payload_json FROM runtime.hot_positions
               WHERE symbol=%s
                 AND trading_account_id=%s
                 AND identity_status='PROVEN'
               ORDER BY position_idx LIMIT 1""",
            (symbol, TRADING_ACCOUNT_ID),
        ).fetchone()
        if verified is not None:
            verified_raw = (
                verified[0]
                if isinstance(verified[0], dict)
                else json.loads(verified[0])
            )
            verified_stop = Decimal(str(verified_raw.get("stopLoss") or 0))
            verified_trailing = Decimal(
                str(verified_raw.get("trailingStop") or 0)
            )
            if verified_stop <= 0 and verified_trailing <= 0:
                raise RuntimeError(
                    "recovered bot position remains unprotected "
                    f"symbol={symbol} entry_command_id={command_id}"
                )
        protected += 1

    return protected


def resolve_prestart_entry_commands(connection: psycopg.Connection) -> None:
    """Resolve pre-restart Entry intents from exact Exchange evidence, no POST."""
    rows = connection.execute(
        """SELECT command_id,state FROM runtime.trade_commands
           WHERE command_type='entry' AND state IN ('queued','running')
             AND requested_at_epoch_ms < %s
             AND (trading_account_id=%s AND identity_status='PROVEN')""",
        (PROCESS_STARTED_AT_MS, TRADING_ACCOUNT_ID),
    ).fetchall()
    now_ms = int(time.time() * 1000)
    for command_id, _state in rows:
        # A previously sent but not yet filled PostOnly order remains live.
        open_orders = connection.execute(
            """SELECT order_id FROM runtime.hot_orders
               WHERE order_link_id=%s
                 AND trading_account_id=%s
                 AND identity_status='PROVEN'
                 AND order_status IN ('New','PartiallyFilled','Untriggered')""",
            (str(command_id)[:36], TRADING_ACCOUNT_ID),
        ).fetchall()
        if len(open_orders) > 1:
            raise ExchangeMutationBarrier(
                f"multiple Exchange orders for recovered Entry {command_id}"
            )
        if open_orders:
            exact_order_id = str(open_orders[0][0])
            mark_entry_order_acknowledged(
                connection,
                command_id=str(command_id),
                exchange_order_id=exact_order_id,
                acknowledged_at=datetime.now(UTC),
            )
            connection.execute(
                """UPDATE runtime.trade_commands
                   SET state='completed',finished_at_epoch_ms=%s,
                       result_json=%s::jsonb,
                       error='RESTART_RECOVERED_PENDING_EXCHANGE_ORDER'
                   WHERE command_id=%s""",
                (
                    now_ms,
                    json.dumps({"retCode": 0, "result": {
                        "orderId": exact_order_id,
                        "orderLinkId": str(command_id)[:36],
                    }, "recovery": "EXCHANGE_ORDER_OPEN"}),
                    command_id,
                ),
            )
            continue

        execution = connection.execute(
            """SELECT 1 FROM runtime.executions
               WHERE order_link_id=%s
                 AND (trading_account_id=%s AND identity_status='PROVEN')
               LIMIT 1""",
            (str(command_id)[:36], TRADING_ACCOUNT_ID),
        ).fetchone()
        if execution:
            # A real fill alone cannot certify first-fill POSTFILL/Exit handoff.
            # The first protected position is committed before its Exit owner
            # hands off a native observation and child Execution request.
            from bybit_workbench.universal_entry.p90l90_real_contract_v3 import (
                VERSION as p90_real_version,
            )

            entry_payload = connection.execute(
                """SELECT payload_json FROM runtime.trade_commands
                   WHERE command_id=%s AND trading_account_id=%s
                     AND identity_status='PROVEN'""",
                (command_id, TRADING_ACCOUNT_ID),
            ).fetchone()
            try:
                payload = (
                    entry_payload[0] if isinstance(entry_payload[0], dict)
                    else json.loads(entry_payload[0])
                )
            except (TypeError, ValueError, IndexError, KeyError):
                raise ExchangeMutationBarrier(
                    "RESTART_ENTRY_PAYLOAD_UNVERIFIED"
                ) from None
            if not isinstance(payload, dict):
                raise ExchangeMutationBarrier("RESTART_ENTRY_PAYLOAD_UNVERIFIED")
            if str(payload.get("strategy_version") or "") == p90_real_version:
                handoff = connection.execute(
                    """SELECT 1 FROM runtime.position_ownership p
                       JOIN strategy_exit.exit_observations o
                         ON o.strategy_position_id=p.position_id
                        AND o.exit_plan_fingerprint=p.exit_plan_fingerprint
                        AND o.event_kind='P90L90_REAL_POSTFILL'
                       JOIN strategy_exit.exit_decisions d
                         ON d.observation_id=o.observation_id
                        AND d.strategy_position_id=p.position_id
                        AND d.action_kind='SET_TRAILING'
                       JOIN strategy_exit.execution_requests r
                         ON r.exit_decision_id=d.exit_decision_id
                        AND r.strategy_position_id=p.position_id
                        AND r.action_kind='SET_TRAILING'
                        AND r.trading_account_id=p.trading_account_id
                        AND r.identity_status='PROVEN'
                       JOIN strategy_exit.execution_dispatches ed
                         ON ed.execution_request_id=r.execution_request_id
                        AND ed.state='DISPATCHED'
                       JOIN runtime.trade_commands child
                         ON child.command_id=ed.command_id
                        AND child.command_type='strategy_exit'
                        AND child.state IN ('running','completed')
                        AND child.trading_account_id=p.trading_account_id
                        AND child.identity_status='PROVEN'
                      WHERE p.entry_command_id=%s
                        AND p.trading_account_id=%s
                        AND p.identity_status='PROVEN'
                        AND p.initial_protection_confirmed_at IS NOT NULL
                      LIMIT 1""",
                    (command_id, TRADING_ACCOUNT_ID),
                ).fetchone()
                if handoff is None:
                    # Preserve original error and NEVER repeat /v5/order/create.
                    connection.execute(
                        """UPDATE runtime.trade_commands
                           SET state='running',
                               error=CASE WHEN COALESCE(error,'')=''
                                          THEN 'P90_REAL_RESTART_POSTFILL_UNVERIFIED'
                                          ELSE error END
                           WHERE command_id=%s AND state IN ('queued','running')
                             AND trading_account_id=%s
                             AND identity_status='PROVEN'""",
                        (command_id, TRADING_ACCOUNT_ID),
                    )
                    continue
            connection.execute(
                """UPDATE runtime.trade_commands
                   SET state='completed',finished_at_epoch_ms=%s,
                       error=CASE WHEN COALESCE(error,'')=''
                                  THEN 'recovered after restart from exact execution evidence'
                                  ELSE error END
                   WHERE command_id=%s
                     AND trading_account_id=%s AND identity_status='PROVEN'""",
                (now_ms, command_id, TRADING_ACCOUNT_ID),
            )
            continue

        history = connection.execute(
            """SELECT order_id FROM runtime.exchange_order_history
               WHERE order_link_id=%s
                 AND (trading_account_id=%s AND identity_status='PROVEN')
                 AND order_status IN ('Cancelled','Rejected','Deactivated')
               ORDER BY updated_at_epoch_ms DESC LIMIT 1""",
            (str(command_id)[:36], TRADING_ACCOUNT_ID),
        ).fetchone()
        if history:
            resolve_cancelled_entry_reservation_after_reconcile(
                connection,
                command_id=str(command_id),
                exchange_order_id=str(history[0]),
                cancel_reason="STARTUP_EXCHANGE_TERMINAL_HISTORY",
            )
        else:
            finalize_failed_entry_command_reservation(
                connection,
                command_id=str(command_id),
                reason="RESTART_NO_EXACT_EXCHANGE_OUTCOME",
                mutation_ambiguous=True,
            )
        connection.execute(
            """UPDATE runtime.trade_commands
               SET state='failed',finished_at_epoch_ms=%s,
                   error='RESTART_SCOPED_RECONCILIATION: no exact active order/fill'
               WHERE command_id=%s""",
            (now_ms, command_id),
        )
    connection.commit()


def resolve_prestart_non_entry_running_commands(
    connection: psycopg.Connection,
) -> None:
    """Never replay an uncertain non-Entry mutation after process restart."""
    connection.execute(
        """UPDATE runtime.trade_commands
           SET state='failed',finished_at_epoch_ms=%s,
               error='RESTART_DISARMED: mutation not replayed; exchange truth reconciled'
           WHERE command_type<>'entry' AND state='running'
             AND requested_at_epoch_ms < %s
             AND (trading_account_id=%s AND identity_status='PROVEN')""",
        (int(time.time() * 1000), PROCESS_STARTED_AT_MS, TRADING_ACCOUNT_ID),
    )
    connection.commit()


def startup_live_safety(
    connection: psycopg.Connection,
    key: str,
    secret: str,
) -> None:
    """Recover Exchange truth before workers without changing owner LIVE intent.

    No Entry or cancellation is submitted from this recovery stage solely
    because a process restarted. Previously armed status remains untouched.
    Missing protection is handled by the existing dedicated protection owner.
    """
    reconcile(connection, key, secret, "startup_preflight")
    refresh_recent_executions(connection, key, secret)
    reconcile(connection, key, secret, "startup_after_execution_backfill")
    protect_recovered_bot_positions(connection, key, secret)
    resolve_prestart_entry_commands(connection)
    resolve_prestart_non_entry_running_commands(connection)
    reconcile(connection, key, secret, "startup_post_recovery")

def record_entry_decision(
    connection: psycopg.Connection,
    signal_id: object,
    symbol: object,
    direction: object,
    signal_at_ms: object,
    decision: str,
    reason: str,
    **details: object,
) -> None:
    current_settings = connection.execute(
        "SELECT entry_policy,updated_at_epoch_ms FROM runtime.trade_settings WHERE singleton=1"
    ).fetchone()
    configured_policy = str(current_settings[0] if current_settings else "base_entry_v1")
    policy = str(details.pop("entry_policy", "base_entry_v1"))
    policy_version = str(details.pop("policy_version", "entry-policy-v1"))
    settings_version = str(
        details.pop("settings_version", current_settings[1] if current_settings else "unknown")
    )
    details["configured_shadow_policy"] = configured_policy
    details["mayak_live_influence"] = False
    details["dispatcher_trading_effect"] = "NONE"
    mayak_snapshot_id = details.pop("mayak_snapshot_id", None)
    mayak_snapshot_time = details.pop("mayak_snapshot_time", None)
    decided_at = int(time.time()*1000)
    event_type = "TERMINAL_STRATEGY_DECISION"
    existing = connection.execute(
        "SELECT 1 FROM runtime.entry_decisions WHERE signal_id=%s", (str(signal_id),)
    ).fetchone()
    if existing:
        event_type = "DUPLICATE_RUNTIME_OBSERVATION"
    connection.execute(
        """INSERT INTO runtime.entry_decision_events(
            signal_id,symbol,direction,signal_at_epoch_ms,observed_at_epoch_ms,
            event_type,decision,reason,details_json,entry_policy,policy_version,settings_version)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (str(signal_id), str(symbol), str(direction), int(signal_at_ms), decided_at,
         event_type, decision, reason, json.dumps(details, ensure_ascii=False),
         policy, policy_version, settings_version),
    )
    connection.execute(
        """INSERT INTO runtime.entry_decisions(
               signal_id,symbol,direction,signal_at_epoch_ms,decided_at_epoch_ms,
               decision,reason,details_json,entry_policy,policy_version,settings_version,
               mayak_snapshot_id,mayak_snapshot_time)
           VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT(signal_id) DO NOTHING""",
        (
            str(signal_id), str(symbol), str(direction), int(signal_at_ms),
            decided_at, decision, reason,
            json.dumps(details, ensure_ascii=False),
            policy, policy_version, settings_version, mayak_snapshot_id, mayak_snapshot_time,
        ),
    )


def current_p90_real_no_pending_exit(
    connection: psycopg.Connection,
    position: StrategyPosition,
) -> bool:
    """Account-local durable command preflight, never Exchange permission."""
    if position.trading_account_id != TRADING_ACCOUNT_ID:
        return False
    return p90_real_exit_no_pending(
        connection, position=position, trading_account_id=TRADING_ACCOUNT_ID
    )


def own_p90_real_signed_position_reader(
    connection: psycopg.Connection,
    key: str,
    secret: str,
):
    """Bind exact mounted-credential signed GET and live MAIN/SUB WS epoch.

    This is an account-local read-only source adapter, not a public RPC, an
    observer source, or authorization to dispatch an Exit Exchange command.
    """
    from bybit_workbench.universal_exit.p90l90_real_signed_position import (
        P90RealSignedPositionReader,
        P90RealSignedPositionUnverified,
    )

    if (
        not TRADING_ACCOUNT_ID or not ACCOUNT_CONNECTOR_ID
        or not MOUNTED_CREDENTIAL_REF or not key or not secret
    ):
        raise P90RealSignedPositionUnverified(
            "P90_REAL_ACCOUNT_MOUNTED_CREDENTIAL_NOT_READY"
        )

    def signed_get(endpoint: str, params: dict[str, str]) -> dict[str, object]:
        result, _ = api_get(endpoint, params, key, secret)
        return result

    return P90RealSignedPositionReader(
        connection,
        trading_account_id=TRADING_ACCOUNT_ID,
        account_connector_id=ACCOUNT_CONNECTOR_ID,
        mounted_credential_ref=MOUNTED_CREDENTIAL_REF,
        signed_get=signed_get,
        verified_private_ws_continuity=current_p90_real_private_ws_epoch,
        no_pending_exit_command=lambda position: current_p90_real_no_pending_exit(
            connection, position
        ),
        publication_no_pending=lambda position, decision_id: p90_real_exit_no_pending(
            connection, position=position, trading_account_id=TRADING_ACCOUNT_ID,
            publishing_exit_decision_id=decision_id,
        ),
    )


_P90_FIRST_FILL_GENERATION_PROOF_RETRY_SECONDS = 3.0
_P90_FIRST_FILL_GENERATION_PROOF_SLEEP_SECONDS = 0.2
_P90_FIRST_FILL_GENERATION_PROOF_AGE_SECONDS = 12.0
def _p90_bounded_first_fill_signed_proof[TProof](
    attempt: Callable[[], TProof],
    *,
    position: StrategyPosition,
    event_kind: str,
    utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
    monotonic: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> TProof:
    """Bound one postfill account-generation race; never waive private proof.

    A newly filled position can be durable before the credential-local
    account snapshot is COMPLETE. The first signed proof then fails closed.
    Only the exact generation-unavailable code may be retried, for at most
    three seconds and only immediately after a protected native first fill.
    Every attempt re-runs the *original* signed account/WS/UID/size/protection
    checks, never substituting a prior prefill generation or local hot row.
    """
    from bybit_workbench.universal_exit.p90l90_real_signed_position import (
        P90RealSignedPositionUnverified,
    )

    checked_at = utc_now()
    age = (checked_at - position.fill_at).total_seconds()
    if (
        event_kind != "TRADE"
        or position.initial_protection_confirmed_at is None
        or position.initial_protection_confirmed_at > checked_at
        or not 0 <= age <= _P90_FIRST_FILL_GENERATION_PROOF_AGE_SECONDS
    ):
        return attempt()
    deadline = monotonic() + _P90_FIRST_FILL_GENERATION_PROOF_RETRY_SECONDS
    while True:
        try:
            return attempt()
        except P90RealSignedPositionUnverified as exc:
            if str(exc) != "P90_REAL_SIGNED_GENERATION_UNAVAILABLE":
                raise
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise
            sleeper(min(_P90_FIRST_FILL_GENERATION_PROOF_SLEEP_SECONDS, remaining))


def _p90_private_ipc_evidence_handler(
    raw: dict[str, object],
    *,
    key: str,
    secret: str,
):
    """One exact account's sealed-key GET; never accept a client position.

    A fresh isolated DB connection handles this thread. No Exchange mutation,
    no credential/secret or raw REST headers leave the account-local process.
    """
    from psycopg.rows import dict_row

    from bybit_workbench.universal_entry.p90l90_real_contract_v3 import (
        ALLOWED_SYMBOLS,
        VERSION,
    )
    from bybit_workbench.universal_entry.transport_continuity import TradeCursor
    from bybit_workbench.universal_exit.loader import load_exit_binding
    from bybit_workbench.universal_exit.p90l90_real_private_ipc import (
        P90PrivateIpcUnverified,
        checked_request,
    )

    position_id, symbol, kind, at, seq, exec_id = checked_request(
        raw,
        expected_account=TRADING_ACCOUNT_ID,
        expected_connector=ACCOUNT_CONNECTOR_ID,
    )
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql "
        "application_name=p90-real-private-proof",
        row_factory=dict_row,
    ) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        position, plan = load_exit_binding(
            connection, strategy_position_id=position_id
        )
        if (
            position.strategy_id not in ALLOWED_SYMBOLS
            or position.strategy_version != VERSION
            or position.symbol not in ALLOWED_SYMBOLS[position.strategy_id]
            or position.symbol != symbol
            or position.trading_account_id != TRADING_ACCOUNT_ID
            or position.identity_status != "PROVEN"
            or position.initial_protection_confirmed_at is None
            or plan.exit_plan_fingerprint != position.exit_plan_fingerprint
        ):
            raise P90PrivateIpcUnverified(
                "P90_PRIVATE_IPC_DURABLE_POSITION_SCOPE_INVALID"
            )
        record = connection.execute(
            """SELECT state,trading_account_id,identity_status
                 FROM runtime.position_ownership
                WHERE position_id=%s AND trading_account_id=%s""",
            (position_id, TRADING_ACCOUNT_ID),
        ).fetchone()
        if (
            not isinstance(record, dict)
            or record.get("state") != "OPEN"
            or record.get("trading_account_id") != TRADING_ACCOUNT_ID
            or record.get("identity_status") != "PROVEN"
        ):
            raise P90PrivateIpcUnverified(
                "P90_PRIVATE_IPC_POSITION_NOT_CURRENTLY_OPEN"
            )
        signed_reader = own_p90_real_signed_position_reader(
            connection, key, secret
        )
        if kind == "TRADE":
            if seq is None or exec_id is None:
                raise P90PrivateIpcUnverified(
                    "P90_PRIVATE_IPC_TRADE_CURSOR_MISSING"
                )
            cursor = TradeCursor(
                symbol=symbol, seq=seq, exec_id=exec_id, traded_at=at
            )
            evidence = _p90_bounded_first_fill_signed_proof(
                lambda: signed_reader(position, cursor),
                position=position,
                event_kind=kind,
            )
        else:
            evidence = signed_reader.for_closed_boundary(position, at)
        # Re-check exact owner in the same READ ONLY repeatable transaction.
        # A caller must independently reconcile any post-return mutation
        # before materializing an actual Exchange Exit command.
        return evidence



@_private_read_operation("FLAT")
def _p90_private_ipc_flat_handler(*, key: str, secret: str):
    """Independent signed flat USDT-linear proof; no position supplied by IPC."""
    from psycopg.rows import tuple_row

    from bybit_workbench.universal_exit.p90l90_real_flat_account import (
        P90RealFlatAccountUnverified,
        P90RealSignedFlatAccountReader,
        flat_private_ws_continuity,
    )

    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql "
        "application_name=p90-real-private-flat-proof",
        row_factory=tuple_row,
    ) as connection:
        connection.execute("SET TRANSACTION READ ONLY")

        def current_ws() -> bool:
            # A status.json file cannot prove a live private WS session.
            with status_lock:
                snapshot = {
                    "identity": dict(status.get("identity", {})),
                    "private": dict(status.get("private", {})),
                }
            return flat_private_ws_continuity(
                snapshot,
                trading_account_id=TRADING_ACCOUNT_ID,
                account_connector_id=ACCOUNT_CONNECTOR_ID,
                now_epoch=int(time.time()),
            )

        def signed_get(endpoint: str, params: dict[str, str]) -> dict[str, object]:
            result, _ = api_get(endpoint, params, key, secret)
            return result

        try:
            result = P90RealSignedFlatAccountReader(
                connection,
                trading_account_id=TRADING_ACCOUNT_ID,
                account_connector_id=ACCOUNT_CONNECTOR_ID,
                mounted_credential_ref=MOUNTED_CREDENTIAL_REF,
                signed_get=signed_get,
                verified_private_ws_continuity=current_ws,
            )()
        except P90RealFlatAccountUnverified as exc:
            atomic_status(
                "p90_private_ipc",
                {
                    "state": "BLOCKED",
                    "flat_reason": str(exc),
                    "observed_at": datetime.now(UTC).isoformat(),
                },
            )
            raise
        except Exception as exc:
            atomic_status(
                "p90_private_ipc",
                {
                    "state": "BLOCKED",
                    "flat_reason": "UNEXPECTED_" + type(exc).__name__,
                    "observed_at": datetime.now(UTC).isoformat(),
                },
            )
            raise
        atomic_status(
            "p90_private_ipc",
            {
                "state": "VERIFIED",
                "flat_reason": "",
                "observed_at": datetime.now(UTC).isoformat(),
            },
        )
        return result


@_private_read_operation("RECOVERY")
def _p90_private_ipc_recovery_handler(*, key: str, secret: str):
    """Signed account-wide USDT inventory used only for open-position restart."""
    from psycopg.rows import tuple_row

    from bybit_workbench.private_ws_epoch import verified_private_ws_epoch
    from bybit_workbench.universal_exit.p90l90_real_recovery_account import (
        P90RealSignedRecoveryAccountReader,
    )

    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql "
        "application_name=p90-real-private-recovery-proof",
        row_factory=tuple_row,
    ) as connection:
        connection.execute("SET TRANSACTION READ ONLY")

        def current_ws() -> bool:
            with status_lock:
                snapshot = {
                    "identity": dict(status.get("identity", {})),
                    "private": dict(status.get("private", {})),
                }
            return verified_private_ws_epoch(
                snapshot,
                trading_account_id=TRADING_ACCOUNT_ID,
                account_connector_id=ACCOUNT_CONNECTOR_ID,
                now_epoch=int(time.time()),
            )

        def signed_get(endpoint: str, params: dict[str, str]) -> dict[str, object]:
            result, _ = api_get(endpoint, params, key, secret)
            return result

        return P90RealSignedRecoveryAccountReader(
            connection,
            trading_account_id=TRADING_ACCOUNT_ID,
            account_connector_id=ACCOUNT_CONNECTOR_ID,
            mounted_credential_ref=MOUNTED_CREDENTIAL_REF,
            signed_get=signed_get,
            verified_private_ws_continuity=current_ws,
        )()


def p90_private_ipc_loop(
    key: str, secret: str, ready: threading.Event,
) -> None:
    """Optional read-only producer owned by the credential-bound private worker."""
    from bybit_workbench.universal_exit.p90l90_real_private_ipc import (
        serve_private_proof,
    )

    serve_private_proof(
        account=TRADING_ACCOUNT_ID,
        connector=ACCOUNT_CONNECTOR_ID,
        handler=lambda request: _p90_private_ipc_evidence_handler(
            dict(request), key=key, secret=secret
        ),
        running=lambda: running,
        ready=ready.set,
        flat_handler=lambda: _p90_private_ipc_flat_handler(
            key=key, secret=secret,
        ),
        recovery_handler=lambda: _p90_private_ipc_recovery_handler(
            key=key, secret=secret,
        ),
    )


def current_p90_real_private_ws_epoch(position: StrategyPosition) -> bool:
    """Read only THIS live process's private WS session; never status.json."""
    if position.trading_account_id != TRADING_ACCOUNT_ID:
        return False
    with status_lock:
        snapshot = {
            "identity": dict(status.get("identity", {})),
            "private": dict(status.get("private", {})),
        }
    return verified_private_ws_epoch(
        snapshot, trading_account_id=TRADING_ACCOUNT_ID,
        account_connector_id=ACCOUNT_CONNECTOR_ID,
        now_epoch=int(time.time()),
    )


def atomic_status(channel: str, value: dict[str, object]) -> None:
    with status_lock:
        status[channel] = value
        status["updated_at_epoch"] = int(time.time())
        temporary = STATUS.with_suffix(".tmp")
        temporary.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(STATUS)


def observe_m3_entry_context(
    connection: psycopg.Connection,
    *,
    signal_id: str,
    symbol: str,
    direction: str,
    signal_at_ms: int,
) -> dict[str, object]:
    profile_id = "M3_V1_LONG_ENTRY" if direction == "long" else "M3_V1_SHORT_ENTRY"
    signal_at = datetime.fromtimestamp(signal_at_ms / 1000, UTC)
    row = connection.execute(
        """SELECT assessment_id,mayak_snapshot_id,observed_at,profile_version,
                  status,data_quality,payload,market_context_id
           FROM strategy_dispatcher.assessments
           WHERE profile_id=%s AND profile_version='1.0.0-owner-live'
             AND observed_at<=%s
           ORDER BY observed_at DESC,stored_at DESC LIMIT 1""",
        (profile_id, signal_at),
    ).fetchone()
    if row is None:
        status = "NO_CONTEXT"
        reason = "До сигнала нет причинно допустимой оценки Диспетчера; вход не блокируется"
        assessment_id = mayak_id = observed_at = version = quality = market_context_id = None
        age_seconds = None
        freshness = "MISSING"
        payload: object = {}
    else:
        assessment_id, mayak_id, observed_at, version, status, quality, payload, market_context_id = row
        age_seconds = (signal_at - observed_at).total_seconds()
        freshness = "FRESH" if 0 <= age_seconds <= 90 else "STALE"
        reason = "Причинная оценка Диспетчера сохранена только как контекст"
    document = {
        "signal_id": signal_id,
        "assessment_id": assessment_id,
        "mayak_snapshot_id": mayak_id,
        "market_context_id": market_context_id,
        "assessment_observed_at": None if observed_at is None else observed_at.isoformat(),
        "profile_id": profile_id,
        "profile_version": version,
        "dispatcher_status": status,
        "data_quality": quality,
        "age_seconds": age_seconds,
        "freshness": freshness,
        "decision": "OBSERVED",
        "context_type": "OBSERVED_CONTEXT",
        "trading_effect": "NONE",
        "reason_ru": reason,
        "assessment": payload,
    }
    connection.execute(
        """INSERT INTO runtime.m3_consumed_context(
            signal_id,symbol,direction,signal_at,assessment_id,mayak_snapshot_id,
            assessment_observed_at,profile_id,profile_version,dispatcher_status,
            decision,reason_ru,context_type,trading_effect,payload,market_context_id)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                   'OBSERVED_CONTEXT','NONE',%s,%s)
            ON CONFLICT(signal_id) DO NOTHING""",
        (signal_id, symbol, direction, signal_at, assessment_id, mayak_id,
         observed_at, profile_id, version, status, document["decision"], reason,
         json.dumps(document, ensure_ascii=False, default=str), market_context_id),
    )
    return document


def connection_event(connection: psycopg.Connection, channel: str, event: str, **details: object) -> None:
    connection.execute(
        """INSERT INTO runtime.connection_events(
               at_epoch_ms,channel,event,details_json,
               trading_account_id,account_connector_id,identity_status)
           VALUES(%s,%s,%s,%s,%s,%s,'PROVEN')""",
        (
            int(time.time() * 1000),
            channel,
            event,
            json.dumps(details, ensure_ascii=False),
            TRADING_ACCOUNT_ID,
            ACCOUNT_CONNECTOR_ID,
        ),
    )
    connection.commit()


def auth(ws: websocket.WebSocket, key: str, secret: str) -> None:
    calibration = fresh_bybit_time_calibration()
    expires = calibration.now_ms() + 10_000
    signature = hmac.new(
        secret.encode(),
        f"GET/realtime{expires}".encode(),
        hashlib.sha256,
    ).hexdigest()
    ws.send(
        json.dumps(
            {"op": "auth", "args": [key, expires, signature]},
            separators=(",", ":"),
        )
    )
    response = json.loads(ws.recv())
    success = response.get("success") is True or response.get("retCode") in (0, 20001)
    if not success:
        raise RuntimeError(
            f"websocket auth failed: {response.get('retMsg') or response.get('ret_msg')}"
        )


def _server_time_ms(payload: dict[str, object]) -> float:
    raw = payload.get("time")
    if raw not in (None, ""):
        return float(raw)
    result = payload.get("result") or {}
    if not isinstance(result, dict):
        raise RuntimeError("Bybit time response has no result object")
    nano = result.get("timeNano")
    if nano:
        return float(nano) / 1_000_000
    second = result.get("timeSecond")
    if second:
        return float(second) * 1000
    raise RuntimeError("Bybit time response has no server timestamp")


def fresh_bybit_time_calibration() -> BybitTimeCalibration:
    """Calibrate signed timestamps to Bybit itself, not to the host wall clock."""

    observations: list[BybitTimeCalibration] = []
    errors: list[str] = []
    for attempt in range(1, BYBIT_TIME_PROBE_ATTEMPTS + 1):
        wall_started_ns = time.time_ns()
        monotonic_started_ns = time.monotonic_ns()
        try:
            payload, _ = api_get("/v5/market/time", {})
        except Exception as exc:
            errors.append(f"{attempt}:{type(exc).__name__}:{exc}")
            continue
        wall_finished_ns = time.time_ns()
        monotonic_finished_ns = time.monotonic_ns()

        if int(payload.get("retCode", -1)) != 0:
            errors.append(
                f"{attempt}:retCode={payload.get('retCode')}:{payload.get('retMsg')}"
            )
            continue

        calibration = build_bybit_time_calibration(
            server_time_ms=_server_time_ms(payload),
            wall_started_ns=wall_started_ns,
            wall_finished_ns=wall_finished_ns,
            monotonic_started_ns=monotonic_started_ns,
            monotonic_finished_ns=monotonic_finished_ns,
        )
        observations.append(calibration)
        if calibration.round_trip_ms <= BYBIT_TIME_PROBE_MAX_RTT_MS:
            return calibration

    if observations:
        best = min(observations, key=lambda item: item.round_trip_ms)
        raise UnsafeBybitClock(
            "UNSAFE_BYBIT_TIME_PROBE_RTT "
            f"best_rtt_ms={best.round_trip_ms:.1f} "
            f"limit_ms={BYBIT_TIME_PROBE_MAX_RTT_MS:.1f} "
            f"offset_ms={best.offset_ms:.1f} "
            f"attempts={BYBIT_TIME_PROBE_ATTEMPTS} "
            f"probe_rtts_ms={','.join(f'{item.round_trip_ms:.1f}' for item in observations)} "
            "path=/v5/market/time"
        )

    raise UnsafeBybitClock(
        "BYBIT_TIME_CALIBRATION_UNAVAILABLE "
        + (";".join(errors[-BYBIT_TIME_PROBE_ATTEMPTS:]) or "no observations")
    )


def assert_mutation_clock_safe() -> BybitTimeCalibration:
    """Return fresh exchange-time evidence before a mutation is constructed."""

    return fresh_bybit_time_calibration()


def _explicit_http_payload(
    exc: urllib.error.HTTPError,
) -> dict[str, object] | None:
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        value = json.loads(raw)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and "retCode" in value else None


def _validate_post_payload(
    path: str,
    payload: dict[str, object],
    accepted_codes: tuple[int, ...],
) -> dict[str, object]:
    code = int(payload.get("retCode", -1))
    if code == 0 or code in accepted_codes:
        return payload
    raise BybitMutationRejected(
        f"Bybit POST rejected path={path} retCode={code} "
        f"retMsg={payload.get('retMsg')}"
    )


def api_post(
    path: str,
    params: dict[str, object],
    key: str,
    secret: str,
    *,
    accepted_codes: tuple[int, ...] = (),
) -> dict[str, object]:
    """One signed mutation attempt. Never retry a POST with uncertain outcome."""
    calibration = assert_mutation_clock_safe()
    body = json.dumps(params, separators=(",", ":"), ensure_ascii=False)
    timestamp = str(calibration.now_ms())
    signature = hmac.new(
        secret.encode(),
        f"{timestamp}{key}{SIGNED_RECV_WINDOW}{body}".encode(),
        hashlib.sha256,
    ).hexdigest()
    request = urllib.request.Request(
        REST_URL + path,
        data=body.encode(),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-BAPI-API-KEY": key,
            "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": SIGNED_RECV_WINDOW,
            "X-BAPI-SIGN": signature,
            "User-Agent": "cripta-live-executor/1",
        },
    )
    try:
        with urllib.request.urlopen(
            request,
            timeout=SIGNED_MUTATION_TIMEOUT_SECONDS,
        ) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        explicit = _explicit_http_payload(exc)
        if explicit is not None:
            return _validate_post_payload(path, explicit, accepted_codes)
        raise AmbiguousBybitMutation(
            f"HTTP response without deterministic Bybit payload path={path} "
            f"status={exc.code}"
        ) from exc
    except (TimeoutError, urllib.error.URLError, OSError, ValueError) as exc:
        raise AmbiguousBybitMutation(
            f"transport/response uncertainty path={path} "
            f"error={type(exc).__name__}:{exc}"
        ) from exc

    if not isinstance(payload, dict):
        raise AmbiguousBybitMutation(
            f"non-object Bybit POST response path={path}"
        )
    return _validate_post_payload(path, payload, accepted_codes)


def handle_pre_mutation_safety_block(
    connection: psycopg.Connection,
    command_id: str | None,
    exc: BaseException,
) -> None:
    """Fail closed without claiming ambiguity when no mutation was sent."""

    error = f"PRE_MUTATION_SAFETY_BLOCK:{_private_worker_safe_error(exc)}"
    connection.rollback()
    if command_id is not None:
        finalize_failed_entry_command_reservation(
            connection,
            command_id=command_id,
            reason=error,
            mutation_ambiguous=False,
        )
        connection.execute(
            """UPDATE runtime.trade_commands
               SET state='failed',finished_at_epoch_ms=%s,error=%s
               WHERE command_id=%s""",
            (int(time.time() * 1000), error, command_id),
        )
        connection.commit()
    if _is_sub_private_worker() and isinstance(exc, UnsafeBybitClock):
        # Owner decision 2026-11-03: a transient exchange-time failure before
        # any mutation blocks this attempt but must not install an irreversible
        # account-wide SUB latch. Fresh signed reconciliation / clock evidence
        # is still required by the next attempt.
        connection.rollback()
        connection_event(
            connection,
            "command",
            "clock_safety_blocked",
            error="UnsafeBybitClock",
            mutation_sent=False,
        )
    elif (
        isinstance(exc, PreMutationSafetyBlock)
        and str(exc).startswith("R10_P90_ORIGINAL_PUBLICATION_INVALID:")
    ):
        # Verified pre-send R10 publication/attached-protection validation
        # denied this command before the first Exchange POST. Next admission
        # still requires its own fresh publication, Strategy protection,
        # current signed account generation, lifecycle and OWNER permission.
        # Keep a scoped failed-command/audit record, not a sticky account-wide
        # mutation-unknown veto for unrelated coins.
        connection.rollback()
        connection_event(
            connection,
            "command",
            "pre_send_market_publication_blocked",
            error=(
                str(exc) if (
                    len(str(exc)) <= 260
                    and set(str(exc)) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_:")
                ) else "R10_P90_ORIGINAL_PUBLICATION_INVALID"
            ),
            mutation_sent=False,
        )
    else:
        # Unclassified account identity/protection/Exit uncertainty remains
        # fail-closed until an independently verified recovery contract.
        disarm_new_entries(connection, error[:500])
    atomic_status(
        "command",
        {
            "state": "blocked",
            "error": error,
            "mutation_sent": False,
            "restart_required": False,
        },
    )


def handle_exchange_mutation_barrier(
    connection: psycopg.Connection,
    key: str,
    secret: str,
    command_id: str | None,
    exc: BaseException,
) -> None:
    """Fail closed and force startup reconciliation before any later mutation."""
    error = f"EXCHANGE_MUTATION_BARRIER:{_private_worker_safe_error(exc)}"
    recovery_errors: list[str] = []

    try:
        connection.rollback()
        if command_id:
            finalize_failed_entry_command_reservation(
                connection,
                command_id=command_id,
                reason=error,
                mutation_ambiguous=True,
            )
            mark_ambiguous_exit_command(
                connection,
                command_id=command_id,
                reason=error,
            )
            connection.execute(
                """UPDATE runtime.trade_commands
                   SET error=%s
                   WHERE command_id=%s AND state='running'""",
                (error, command_id),
            )
            connection.commit()
    except Exception as recovery_exc:
        recovery_errors.append(
            f"persist={_private_worker_safe_error(recovery_exc)}"
        )

    gate_reason = (
        REAL_ENTRY_RUNTIME_NOT_READY_REASON
        if str(exc).startswith(
            "P90_REAL_FIRST_FILL_NATIVE_EXIT_HANDOFF_UNVERIFIED:"
        )
        else error[:500]
    )
    try:
        disarm_new_entries(connection, gate_reason)
    except Exception as recovery_exc:
        try:
            connection.rollback()
        except Exception:
            pass
        recovery_errors.append(
            f"disarm={_private_worker_safe_error(recovery_exc)}"
        )

    try:
        refresh_recent_executions(connection, key, secret)
    except Exception as recovery_exc:
        try:
            connection.rollback()
        except Exception:
            pass
        recovery_errors.append(
            f"executions={_private_worker_safe_error(recovery_exc)}"
        )

    try:
        reconcile(connection, key, secret, "ambiguous_exchange_mutation")
    except Exception as recovery_exc:
        try:
            connection.rollback()
        except Exception:
            pass
        recovery_errors.append(
            f"reconcile={_private_worker_safe_error(recovery_exc)}"
        )

    try:
        atomic_status(
            "command",
            {
                "state": "blocked",
                "error": error,
                "recovery_errors": recovery_errors,
                "restart_required": True,
            },
        )
    finally:
        os._exit(75)

def quantize(value: Decimal, step: Decimal, upward: bool = False) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_CEILING if upward else ROUND_FLOOR) * step


def remaining_entry_fee(connection: psycopg.Connection, symbol: str, side: str) -> Decimal:
    qty = Decimal("0")
    fee = Decimal("0")
    rows = connection.execute(
        """SELECT side,exec_qty,exec_fee,payload_json
             FROM runtime.executions
            WHERE symbol=%s
              AND (trading_account_id=%s AND identity_status='PROVEN')
            ORDER BY exec_time_ms,exec_id""",
        (symbol, TRADING_ACCOUNT_ID),
    ).fetchall()
    for execution_side, raw_qty, raw_fee, raw_payload in rows:
        execution_qty = Decimal(str(raw_qty))
        execution_fee = Decimal(str(raw_fee))
        closed = Decimal(str(json.loads(raw_payload).get("closedSize") or 0))
        if str(execution_side) == side and closed <= 0:
            qty += execution_qty
            fee += execution_fee
        elif str(execution_side) != side and closed > 0 and qty > 0:
            allocated = min(execution_qty, qty)
            allocated_fee = fee * allocated / qty
            qty -= allocated
            fee = max(Decimal("0"), fee - allocated_fee)
    return fee


def protection_plan(
    connection: psycopg.Connection,
    symbol: str,
    position: dict[str, object],
    tick: Decimal,
) -> dict[str, Decimal]:
    side = str(position["side"])
    entry = Decimal(str(position.get("avgPrice") or 0))
    qty = Decimal(str(position.get("size") or 0))
    if entry <= 0 or qty <= 0:
        raise RuntimeError("position has no valid entry or size")
    entry_fee = remaining_entry_fee(connection, symbol, side)
    return calculate_protection_plan(
        entry=entry, qty=qty, entry_fee=entry_fee, side=side, tick=tick,
        slippage_pct=observed_adverse_slippage(connection, symbol),
    )


def operator_break_even_plan(
    connection: psycopg.Connection,
    symbol: str,
    position: dict[str, object],
    tick: Decimal,
) -> dict[str, Decimal]:
    side = str(position["side"])
    entry = Decimal(str(position.get("avgPrice") or 0))
    qty = Decimal(str(position.get("size") or 0))
    if entry <= 0 or qty <= 0:
        raise RuntimeError("position has no valid entry or size")
    entry_fee = remaining_entry_fee(connection, symbol, side)
    return calculate_operator_break_even_plan(
        entry=entry, qty=qty, entry_fee=entry_fee, side=side, tick=tick,
    )


def account_available_usdt(account: dict[str, object]) -> Decimal:
    direct = str(account.get("totalAvailableBalance") or "")
    if direct:
        return Decimal(direct)
    usdt = next((coin for coin in account.get("coin", []) if coin.get("coin") == "USDT"), {})
    wallet = Decimal(str(usdt.get("walletBalance") or 0))
    reserved = sum(Decimal(str(usdt.get(name) or 0)) for name in ("totalOrderIM", "totalPositionIM", "locked"))
    return max(Decimal("0"), wallet - reserved)


def initial_protection_contract(payload: dict[str, object]) -> dict[str, object]:
    raw = payload.get("initial_protection")
    if not isinstance(raw, dict):
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_CONTRACT_MISSING")
    stop_enabled = bool(raw.get("stop_loss_enabled", True))
    target_enabled = bool(raw.get("take_profit_enabled", True))
    stop_loss_pct = Decimal(str(raw.get("stop_loss_pct") or 0))
    take_profit_pct_raw = raw.get("take_profit_pct")
    take_profit_price_raw = raw.get("take_profit_price")
    if not stop_enabled or stop_loss_pct <= 0:
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_PERCENT_INVALID")
    if target_enabled:
        if (take_profit_pct_raw in (None, "")) == (take_profit_price_raw in (None, "")):
            raise RuntimeError("ENTRY_INITIAL_PROTECTION_TARGET_AMBIGUOUS")
    elif take_profit_pct_raw not in (None, "") or take_profit_price_raw not in (None, ""):
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_DISABLED_TARGET_PRESENT")
    take_profit_pct = (
        None
        if take_profit_pct_raw in (None, "")
        else Decimal(str(take_profit_pct_raw))
    )
    take_profit_price = (
        None
        if take_profit_price_raw in (None, "")
        else Decimal(str(take_profit_price_raw))
    )
    trigger_by = str(raw.get("trigger_by") or "")
    tpsl_mode = str(raw.get("tpsl_mode") or "")
    if take_profit_pct is not None and take_profit_pct <= 0:
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_PERCENT_INVALID")
    if take_profit_price is not None and take_profit_price <= 0:
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_PRICE_INVALID")
    if trigger_by != "LastPrice":
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_TRIGGER_UNSUPPORTED")
    if tpsl_mode != "Full":
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_MODE_UNSUPPORTED")
    return {
        "stop_loss_enabled": stop_enabled,
        "take_profit_enabled": target_enabled,
        "stop_loss_pct": stop_loss_pct,
        "take_profit_pct": take_profit_pct,
        "take_profit_price": take_profit_price,
        "trigger_by": trigger_by,
        "tpsl_mode": tpsl_mode,
    }


def resolve_initial_protection_boundaries(
    *,
    entry: Decimal,
    side: str,
    tick: Decimal,
    contract: dict[str, object],
) -> tuple[Decimal, Decimal | None]:
    """Resolve Strategy-owned Entry-time SL and optional exact TP price."""
    stop_loss_pct = contract["stop_loss_pct"]
    target_pct = contract["take_profit_pct"]
    target_price = contract["take_profit_price"]
    if not isinstance(stop_loss_pct, Decimal):
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_STOP_INVALID")
    if target_pct is not None and not isinstance(target_pct, Decimal):
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_PERCENT_INVALID")
    if target_price is not None and not isinstance(target_price, Decimal):
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_PRICE_INVALID")
    stop, _unused = calculate_initial_boundaries(
        entry=entry,
        side=side,
        tick=tick,
        stop_loss_pct=stop_loss_pct,
        take_profit_pct=target_pct if target_pct is not None else Decimal("1"),
    )
    if not bool(contract["take_profit_enabled"]):
        return stop, None
    if target_pct is not None:
        _stop, target = calculate_initial_boundaries(
            entry=entry,
            side=side,
            tick=tick,
            stop_loss_pct=stop_loss_pct,
            take_profit_pct=target_pct,
        )
    else:
        if target_price is None:
            raise RuntimeError("ENTRY_INITIAL_PROTECTION_TARGET_MISSING")
        target = quantize(target_price, tick, upward=side == "Buy")
    if (side == "Buy" and target <= entry) or (side == "Sell" and target >= entry):
        raise RuntimeError("ENTRY_INITIAL_PROTECTION_TARGET_WRONG_SIDE")
    return stop, target


def record_protection_or_owner_event(
    connection: psycopg.Connection,
    command_id: str,
    kind: str,
    symbol: str,
    command_payload: dict[str, object],
    before: dict[str, object] | None,
) -> None:
    if kind not in {"initial_protection", "break_even", "current_stop", "trailing_stop", "close"}:
        return
    entry_command_id = str(command_payload.get("entry_command_id") or "")
    ownership = connection.execute(
        """SELECT position_id,trade_id FROM runtime.position_ownership
           WHERE (
                    (%s<>'' AND entry_command_id=%s)
                    OR (%s='' AND symbol=%s AND state='OPEN')
                 )
             AND (trading_account_id=%s AND identity_status='PROVEN')
           ORDER BY fill_at DESC LIMIT 1""",
        (entry_command_id, entry_command_id, entry_command_id, symbol, TRADING_ACCOUNT_ID),
    ).fetchone()
    if ownership is None:
        return
    after_row = connection.execute(
        """SELECT payload_json FROM runtime.hot_positions
            WHERE symbol=%s
              AND trading_account_id=%s
              AND identity_status='PROVEN'
            ORDER BY position_idx LIMIT 1""",
        (symbol, TRADING_ACCOUNT_ID),
    ).fetchone()
    after = _db_json_object(after_row[0] if after_row else None)
    before = before or {}
    order_rows = connection.execute(
        """SELECT order_id FROM runtime.hot_orders
           WHERE symbol=%s
             AND trading_account_id=%s
             AND identity_status='PROVEN'
             AND payload_json::jsonb->>'reduceOnly'='true'
           ORDER BY order_id""",
        (symbol, TRADING_ACCOUNT_ID),
    ).fetchall()
    exchange_order_ids = sorted(str(value[0]) for value in order_rows)
    initiator = "OWNER" if command_id.startswith("web-") else "ALGORITHM"
    protection_kind = {
        "initial_protection": "INITIAL_HARD_STOP",
        "break_even": "PROFIT_PROTECTION_STOP",
        "current_stop": "OWNER_MODIFIED_STOP" if initiator == "OWNER" else "UNKNOWN",
        "trailing_stop": "TRAILING_STOP",
    }.get(kind)
    if protection_kind is not None:
        event_id = "PRT-" + hashlib.sha256(
            f"{ownership[0]}|{command_id}".encode()
        ).hexdigest()[:32]
        connection.execute(
            """INSERT INTO runtime.protection_events(
                protection_event_id,position_id,trade_id,command_id,protection_kind,
                initiator,stop_before,stop_after,take_profit_before,take_profit_after,
                trailing_before,trailing_after,trailing_distance,exchange_order_ids,
                source_payload,provenance)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(protection_event_id) DO NOTHING""",
            (
                event_id, ownership[0], ownership[1], command_id, protection_kind,
                initiator, number(before.get("stopLoss")) or None,
                number(after.get("stopLoss")) or None,
                number(before.get("takeProfit")) or None,
                number(after.get("takeProfit")) or None,
                number(before.get("trailingStop")) or None,
                number(after.get("trailingStop")) or None,
                number(command_payload.get("distance_pct")) or None,
                json.dumps(exchange_order_ids),
                json.dumps({"before": before, "after": after,
                            "command_payload": command_payload}, ensure_ascii=False),
                json.dumps({"source": "runtime_command_and_bybit_reconciliation",
                            "command_id": command_id}),
            ),
        )
    if initiator == "OWNER":
        action = {
            "initial_protection": "MANUAL_STOP_CHANGE",
            "break_even": "MANUAL_STOP_CHANGE",
            "current_stop": "MANUAL_STOP_CHANGE",
            "trailing_stop": "MANUAL_TRAILING_CHANGE",
            "close": "MANUAL_CLOSE",
        }[kind]
        intervention_id = "OMI-" + hashlib.sha256(
            f"{ownership[0]}|{command_id}".encode()
        ).hexdigest()[:32]
        connection.execute(
            """INSERT INTO runtime.owner_manual_interventions(
                intervention_id,position_id,trade_id,action,command_id,
                exchange_order_ids,before_state,after_state,provenance)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(intervention_id) DO NOTHING""",
            (
                intervention_id, ownership[0], ownership[1], action, command_id,
                json.dumps(exchange_order_ids), json.dumps(before, ensure_ascii=False),
                json.dumps(after, ensure_ascii=False),
                json.dumps({"source": "owner_dashboard_command"}),
            ),
        )


def _step_aligned(value: Decimal, step: Decimal, label: str) -> Decimal:
    if value <= 0 or step <= 0:
        raise RuntimeError(f"{label} must be positive")
    units = value / step
    if units != units.to_integral_value():
        raise RuntimeError(f"{label} is not aligned to exchange step {step}")
    return value


def _normalize_dynamic_tp(
    value: Decimal, tick: Decimal, *, position_side: str
) -> Decimal:
    """Round toward the executable market, never beyond the raw TP objective.

    A LONG closes by selling: floor; a SHORT closes by buying: ceiling.
    Exchange specification is fetched from Bybit for the exact symbol.
    """
    if not value.is_finite() or not tick.is_finite() or value <= 0 or tick <= 0:
        raise RuntimeError("dynamic TP price/tick must be finite and positive")
    if position_side not in {"Buy", "Sell"}:
        raise RuntimeError("dynamic TP position side unsupported")
    rounding = ROUND_FLOOR if position_side == "Buy" else ROUND_CEILING
    normalized = (value / tick).to_integral_value(rounding=rounding) * tick
    if normalized <= 0:
        raise RuntimeError("dynamic TP normalized price must be positive")
    return normalized


def _universal_exit_position(
    connection: psycopg.Connection,
    *,
    payload: dict[str, object],
    symbol: str,
    positions_payload: dict[str, object],
) -> dict[str, object]:
    if str(payload.get("source") or "") != "universal_exit":
        raise RuntimeError("STRATEGY_EXIT_SOURCE_INVALID")
    position_id = str(payload.get("strategy_position_id") or "")
    if not position_id:
        raise RuntimeError("STRATEGY_EXIT_POSITION_ID_MISSING")
    expected_idx = int(str(payload.get("position_idx")))
    expected_direction = str(payload.get("direction") or "")
    expected_side = (
        "Buy"
        if expected_direction == "LONG"
        else "Sell" if expected_direction == "SHORT" else ""
    )
    if not expected_side:
        raise RuntimeError("STRATEGY_EXIT_DIRECTION_INVALID")
    expiry_raw = str(payload.get("expires_at") or "")
    try:
        expires_at = datetime.fromisoformat(expiry_raw)
    except ValueError as exc:
        raise RuntimeError("STRATEGY_EXIT_EXPIRY_INVALID") from exc
    if expires_at.tzinfo is None or datetime.now(UTC) >= expires_at.astimezone(UTC):
        raise RuntimeError("STRATEGY_EXIT_REQUEST_EXPIRED")

    owner = connection.execute(
        """SELECT position_id,account_ref,exchange_position_key,position_idx,
                  strategy_id,strategy_version,strategy_config_fingerprint,
                  exit_plan_fingerprint,symbol,side,state
             FROM runtime.position_ownership
            WHERE position_id=%s
              AND (trading_account_id=%s AND identity_status='PROVEN')""",
        (position_id, TRADING_ACCOUNT_ID),
    ).fetchone()
    if owner is None:
        raise RuntimeError("STRATEGY_EXIT_POSITION_OWNER_MISSING")
    expected_owner = (
        position_id,
        str(payload.get("account_ref") or ""),
        str(payload.get("exchange_position_key") or ""),
        expected_idx,
        str(payload.get("strategy_id") or ""),
        str(payload.get("strategy_version") or ""),
        str(payload.get("strategy_config_fingerprint") or ""),
        str(payload.get("exit_plan_fingerprint") or ""),
        symbol,
        expected_side,
        "OPEN",
    )
    actual_owner = tuple(owner)
    if actual_owner != expected_owner:
        raise RuntimeError("STRATEGY_EXIT_POSITION_OWNER_MISMATCH")
    if expected_owner[1] != "BYBIT:UNIFIED":
        raise RuntimeError("STRATEGY_EXIT_ACCOUNT_UNSUPPORTED")
    if (
        str(payload.get("strategy_id") or "")
        in {"p90l90_legacy_main_ltc_inj", "p90l90_legacy_sub_dot_arb_apt"}
        or str(payload.get("strategy_version") or "")
        == "2.0-p90l90-real-main-sub-20261028"
    ):
        expected_key = p90_real_exchange_position_key(
            payload,
            trading_account_id=TRADING_ACCOUNT_ID,
            symbol=symbol,
            position_idx=expected_idx,
        )
    else:
        expected_key = f"BYBIT:UNIFIED:LINEAR:USDT:{symbol}:{expected_idx}"
    if expected_owner[2] != expected_key:
        raise RuntimeError("STRATEGY_EXIT_EXCHANGE_POSITION_KEY_MISMATCH")

    # Never send an Exit mutation after a newer decision superseded it.
    # The expiry check above remains a separate transport-safety gate.
    decision_id = str(payload.get("exit_decision_id") or "")
    if not decision_id:
        raise RuntimeError("STRATEGY_EXIT_DECISION_ID_MISSING")
    latest_decision = connection.execute(
        """SELECT exit_decision_id, observation_id
             FROM strategy_exit.exit_decisions
            WHERE strategy_position_id=%s
            ORDER BY decided_at DESC, exit_decision_id DESC
            LIMIT 1""",
        (position_id,),
    ).fetchone()
    if latest_decision is None:
        raise RuntimeError("STRATEGY_EXIT_DECISION_NOT_FOUND")
    if str(latest_decision[0]) != decision_id:
        raise RuntimeError("STRATEGY_EXIT_DECISION_SUPERSEDED")
    # A recorded new L5-3 geometry event invalidates the old Exit decision
    # even if the replacement Exit decision has not yet been compiled.
    latest_observation = connection.execute(
        """SELECT observation_id
             FROM strategy_exit.exit_observations
            WHERE strategy_position_id=%s
            ORDER BY observed_at DESC, observation_id DESC
            LIMIT 1""",
        (position_id,),
    ).fetchone()
    if latest_observation is None:
        raise RuntimeError("STRATEGY_EXIT_OBSERVATION_SUPERSEDED")
    # Native MFE/closed-bar observations can advance while a current-time
    # protection recovery is queued. The latest *financial ExitDecision* must
    # still match; late trail is independently re-proved before any POST.
    if (
        str(latest_observation[0]) != str(latest_decision[1])
        and not (
            str(payload.get("trail_recovery_policy") or "")
            == "P90_TRAIL035_PERSISTENT_V1"
            and str(payload.get("action_kind") or "") == "SET_TRAILING"
        )
    ):
        raise RuntimeError("STRATEGY_EXIT_OBSERVATION_SUPERSEDED")

    exchange_position = next(
        (
            item
            for item in ((positions_payload.get("result") or {}).get("list") or [])
            if int(item.get("positionIdx") or 0) == expected_idx
            and str(item.get("side") or "") == expected_side
            and Decimal(str(item.get("size") or 0)) > 0
        ),
        None,
    )
    if exchange_position is None:
        raise RuntimeError("STRATEGY_EXIT_EXCHANGE_POSITION_NOT_FOUND")
    return exchange_position


def assert_legacy_automated_exit_ownership(
    connection: psycopg.Connection,
    *,
    command_id: str,
    kind: str,
    symbol: str,
    payload: dict[str, object],
) -> None:
    if kind not in {"break_even", "trailing_stop"}:
        return
    if command_id.startswith("web-"):
        return
    source = str(payload.get("source") or "")
    if source and not source.startswith("exit_runtime_v36"):
        raise ExchangeMutationBarrier(
            f"LEGACY_EXIT_SOURCE_UNSUPPORTED:{source}"
        )
    entry_command_id = str(payload.get("entry_command_id") or "")
    if entry_command_id:
        rows = connection.execute(
            """SELECT position_id,bot_instance_id FROM runtime.position_ownership
               WHERE entry_command_id=%s
                 AND state IN ('OPEN','RECONCILIATION_REQUIRED')
                 AND (trading_account_id=%s AND identity_status='PROVEN')
               ORDER BY fill_at DESC""",
            (entry_command_id, TRADING_ACCOUNT_ID),
        ).fetchall()
    else:
        rows = connection.execute(
            """SELECT position_id,bot_instance_id FROM runtime.position_ownership
               WHERE symbol=%s
                 AND state IN ('OPEN','RECONCILIATION_REQUIRED')
                 AND (trading_account_id=%s AND identity_status='PROVEN')
               ORDER BY fill_at DESC""",
            (symbol, TRADING_ACCOUNT_ID),
        ).fetchall()
    if not rows:
        raise ExchangeMutationBarrier(
            "LEGACY_EXIT_OWNERSHIP_UNKNOWN:" + (entry_command_id or symbol)
        )
    for position_id, bot_instance_id in rows:
        if str(bot_instance_id or "") == "universal-entry":
            raise ExchangeMutationBarrier(
                f"LEGACY_EXIT_OWNERSHIP_CONFLICT:{position_id}"
            )



def _require_p90_persistent_trail_private_send(
    connection: psycopg.Connection,
    key: str,
    secret: str,
    *,
    payload: dict[str, object],
    position: dict[str, object],
    tick: Decimal,
) -> None:
    """Re-attest new-policy opt-in + current LTP + signed Bybit before POST.

    No historical high/old ExitObservation or self-attested payload may
    authorize the financial mutation. Existing pre-release INJ has no durable
    marker and fails this gate even if a caller injects a forged payload.
    """
    from psycopg.rows import tuple_row

    from bybit_workbench.universal_exit.p90l90_real_recovery_send import (
        validate_p90_trail_recovery_send,
    )
    from bybit_workbench.universal_exit.p90l90_real_v3 import (
        P90_TRAIL_RECOVERY_POLICY,
    )

    if payload.get("trail_recovery_policy") != P90_TRAIL_RECOVERY_POLICY:
        raise PreMutationSafetyBlock(
            "P90_TRAIL_RECOVERY_POLICY_NOT_AUTHORIZED"
        )
    # Same account-first global lock order as private reconciliation and
    # Universal Exit publisher, now on THIS command's live transaction.
    connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (TRADING_ACCOUNT_ID,),
    )
    symbol = str(payload.get("symbol") or "")
    live, _ = api_get(
        "/v5/position/list",
        {"category": "linear", "symbol": symbol},
        key,
        secret,
    )
    _require_entry_bybit_read_ok(live, "/v5/position/list")
    rows = (live.get("result") or {}).get("list")
    if not isinstance(rows, list):
        raise PreMutationSafetyBlock(
            "P90_TRAIL_RECOVERY_SIGNED_POSITION_LIST_UNVERIFIED"
        )
    matching = [
        row for row in rows
        if isinstance(row, dict)
        and row.get("symbol") == symbol
        and str(row.get("positionIdx")) == str(position.get("positionIdx"))
        and Decimal(str(row.get("size") or 0)) > 0
    ]
    if len(matching) != 1:
        raise PreMutationSafetyBlock(
            "P90_TRAIL_RECOVERY_SIGNED_POSITION_CHANGED"
        )
    current_signed = matching[0]
    if any(
        current_signed.get(k) != position.get(k)
        for k in ("symbol", "side")
    ) or str(current_signed.get("positionIdx")) != str(
        position.get("positionIdx")
    ):
        raise PreMutationSafetyBlock(
            "P90_TRAIL_RECOVERY_SIGNED_POSITION_CHANGED"
        )
    try:
        same_protection = all(
            Decimal(str(current_signed.get(k))) == Decimal(str(position.get(k)))
            for k in ("size", "avgPrice", "stopLoss", "takeProfit", "trailingStop")
        )
    except (InvalidOperation, TypeError, ValueError):
        same_protection = False
    if not same_protection:
        raise PreMutationSafetyBlock(
            "P90_TRAIL_RECOVERY_SIGNED_POSITION_CHANGED"
        )
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql "
        "application_name=p90-trail035-private-presend",
        autocommit=True,
        row_factory=tuple_row,
    ) as source, source.transaction():
        source.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        checked_at = datetime.now(UTC)
        quote = read_r10_execution_quote(
            source,
            symbol=symbol,
            observed_at=checked_at,
        )
    try:
        validate_p90_trail_recovery_send(
            connection,
            payload=payload,
            position=matching[0],
            quote=quote,
            tick=tick,
            at=datetime.now(UTC),
        )
    except Exception as exc:
        raise PreMutationSafetyBlock(
            "P90_TRAIL_RECOVERY_PRESEND_PROOF_UNVERIFIED"
        ) from exc


def _execute_universal_exit_command(
    connection: psycopg.Connection,
    key: str,
    secret: str,
    *,
    command_id: str,
    symbol: str,
    payload: dict[str, object],
    positions_payload: dict[str, object],
    tick: Decimal,
    qty_step: Decimal,
) -> dict[str, object]:
    # A P90 REAL exit uses the exact account-qualified physical slot.
    # A missing/failed authenticated Bybit position read is NOT empty data.
    if (
        str(payload.get("strategy_id") or "")
        in {"p90l90_legacy_main_ltc_inj", "p90l90_legacy_sub_dot_arb_apt"}
        or str(payload.get("strategy_version") or "")
        == "2.0-p90l90-real-main-sub-20261028"
    ):
        _require_entry_bybit_read_ok(positions_payload, "/v5/position/list")
    position = _universal_exit_position(
        connection,
        payload=payload,
        symbol=symbol,
        positions_payload=positions_payload,
    )
    try:
        action_kind = ExitActionKind(str(payload.get("action_kind") or ""))
    except ValueError as exc:
        raise RuntimeError("STRATEGY_EXIT_ACTION_UNSUPPORTED") from exc
    mutation_raw = payload.get("requested_mutation")
    if not isinstance(mutation_raw, dict):
        raise RuntimeError("STRATEGY_EXIT_MUTATION_INVALID")
    mutation = validate_exit_mutation(action_kind, mutation_raw)
    if (
        str(payload.get("strategy_id") or "")
        in {"p90l90_legacy_main_ltc_inj", "p90l90_legacy_sub_dot_arb_apt"}
        or str(payload.get("strategy_version") or "")
        == "2.0-p90l90-real-main-sub-20261028"
    ):
        verify_p90_real_exchange_mutation(
            payload=payload,
            trading_account_id=TRADING_ACCOUNT_ID,
            symbol=symbol,
            position=position,
            action_kind=action_kind,
            mutation=mutation,
            tick=tick,
        )
    position_idx = int(position.get("positionIdx") or 0)

    if action_kind is ExitActionKind.SET_STOP:
        stop = _step_aligned(Decimal(str(mutation["stop_price"])), tick, "stop_price")
        return api_post(
            "/v5/position/trading-stop",
            {
                "category": "linear",
                "symbol": symbol,
                "positionIdx": position_idx,
                "tpslMode": str(mutation["tpsl_mode"]),
                "stopLoss": str(stop),
                "slTriggerBy": str(mutation["trigger_by"]),
                "slOrderType": str(mutation["order_type"]),
            },
            key,
            secret,
        )

    if action_kind is ExitActionKind.SET_TP:
        target = _normalize_dynamic_tp(
            Decimal(str(mutation["take_profit_price"])), tick,
            position_side=str(position["side"]),
        )
        if str(mutation["order_type"]).upper() == "MARKET":
            return api_post(
                "/v5/position/trading-stop",
                {
                    "category": "linear",
                    "symbol": symbol,
                    "positionIdx": position_idx,
                    "tpslMode": str(mutation["tpsl_mode"]),
                    "takeProfit": str(target),
                    "tpTriggerBy": str(mutation["trigger_by"]),
                    "tpOrderType": "Market",
                },
                key,
                secret,
            )

        if str(mutation["order_type"]).upper() != "LIMIT":
            raise RuntimeError("STRATEGY_EXIT_TP_ORDER_TYPE_UNSUPPORTED")
        side = str(position["side"])
        executable = executable_close_price(symbol, side)
        marketable = (
            side == "Buy" and target <= executable
        ) or (
            side == "Sell" and target >= executable
        )
        current_qty = Decimal(str(position.get("size") or 0))
        qty = _step_aligned(current_qty, qty_step, "dynamic TP quantity")
        if marketable:
            return api_post(
                "/v5/order/create",
                {
                    "category": "linear",
                    "symbol": symbol,
                    "side": "Sell" if side == "Buy" else "Buy",
                    "orderType": "Market",
                    "qty": str(qty),
                    "positionIdx": position_idx,
                    "orderLinkId": command_id[:36],
                    "reduceOnly": True,
                    "closeOnTrigger": False,
                },
                key,
                secret,
            )

        tag = "utp" + hashlib.sha256(
            str(payload["strategy_position_id"]).encode()
        ).hexdigest()[:12] + "-"
        open_orders, _ = api_get(
            "/v5/order/realtime",
            {"category": "linear", "symbol": symbol, "openOnly": "0", "limit": "50"},
            key,
            secret,
        )
        existing = [
            item
            for item in ((open_orders.get("result") or {}).get("list") or [])
            if item.get("orderStatus") in {"New", "PartiallyFilled", "Untriggered"}
            and bool(item.get("reduceOnly"))
            and str(item.get("orderLinkId") or "").startswith(tag)
        ]
        same = next(
            (
                item
                for item in existing
                if Decimal(str(item.get("price") or 0)) == target
                and Decimal(str(item.get("leavesQty") or item.get("qty") or 0)) == qty
            ),
            None,
        )
        if same is not None:
            return {
                "retCode": 0,
                "retMsg": "dynamic TP already resting",
                "result": {
                    "orderId": same.get("orderId"),
                    "orderLinkId": same.get("orderLinkId"),
                },
                "idempotent": True,
            }
        cancelled_count = 0
        for item in existing:
            try:
                api_post(
                    "/v5/order/cancel",
                    {
                        "category": "linear",
                        "symbol": symbol,
                        "orderId": str(item.get("orderId") or ""),
                    },
                    key,
                    secret,
                    accepted_codes=(110001,),
                )
            except Exception as exc:
                # Even a rejected/ambiguous cancel can conceal a changed
                # exchange state; never continue with an unverified TP set.
                raise ExchangeMutationBarrier(
                    "dynamic TP cancellation outcome needs reconciliation"
                ) from exc
            cancelled_count += 1
        link_id = (tag + hashlib.sha256(command_id.encode()).hexdigest()[:16])[:36]
        try:
            result = api_post(
                "/v5/order/create",
                {
                    "category": "linear",
                    "symbol": symbol,
                    "side": "Sell" if side == "Buy" else "Buy",
                    "orderType": "Limit",
                    "price": str(target),
                    "qty": str(qty),
                    "timeInForce": "PostOnly",
                    "positionIdx": position_idx,
                    "orderLinkId": link_id,
                    "reduceOnly": True,
                    "closeOnTrigger": False,
                },
                key,
                secret,
            )
        except Exception as exc:
            if cancelled_count:
                # Cancellation may already have removed the last resting TP.
                # Require Exchange reconciliation and block new Entry; a plain
                # failed command must not conceal uncertain replacement state.
                raise ExchangeMutationBarrier(
                    "dynamic TP replacement failed after existing-order cancellation"
                ) from exc
            raise
        exchange_order_id = str((result.get("result") or {}).get("orderId") or "")
        if not exchange_order_id:
            raise ExchangeMutationBarrier(
                "dynamic maker TP acknowledged without exchange orderId"
            )
        return result

    if action_kind is ExitActionKind.SET_PROTECTION:
        stop = _step_aligned(Decimal(str(mutation["stop_price"])), tick, "stop_price")
        target = _step_aligned(
            Decimal(str(mutation["take_profit_price"])), tick, "take_profit_price"
        )
        return api_post(
            "/v5/position/trading-stop",
            {
                "category": "linear",
                "symbol": symbol,
                "positionIdx": position_idx,
                "tpslMode": str(mutation["tpsl_mode"]),
                "stopLoss": str(stop),
                "takeProfit": str(target),
                "slTriggerBy": str(mutation["sl_trigger_by"]),
                "tpTriggerBy": str(mutation["tp_trigger_by"]),
                "slOrderType": str(mutation["sl_order_type"]),
                "tpOrderType": str(mutation["tp_order_type"]),
            },
            key,
            secret,
        )

    if action_kind is ExitActionKind.SET_TRAILING:
        if payload.get("trail_recovery_policy") is not None:
            _require_p90_persistent_trail_private_send(
                connection,
                key,
                secret,
                payload=payload,
                position=position,
                tick=tick,
            )
        distance = _step_aligned(
            Decimal(str(mutation["distance"])), tick, "trailing distance"
        )
        params: dict[str, object] = {
            "category": "linear",
            "symbol": symbol,
            "positionIdx": position_idx,
            "tpslMode": str(mutation["tpsl_mode"]),
            "trailingStop": str(distance),
        }
        if "active_price" in mutation:
            active = _step_aligned(
                Decimal(str(mutation["active_price"])), tick, "trailing active_price"
            )
            params["activePrice"] = str(active)
        # Bybit ACK is NOT evidence that the autonomous trailing exists.
        # An ambiguous response must block retries and trigger reconciliation.
        accepted = api_post("/v5/position/trading-stop", params, key, secret)
        if str(payload.get("strategy_version") or "") != "2.0-p90l90-real-main-sub-20261028":
            return accepted  # Never alter unrelated Strategy execution semantics.
        try:
            after, _ = api_get(
                "/v5/position/list",
                {"category": "linear", "symbol": symbol}, key, secret,
            )
            _require_entry_bybit_read_ok(after, "/v5/position/list")
            items = (after.get("result") or {}).get("list")
            if not isinstance(items, list):
                raise ValueError("trailing signed inventory missing")
            current = [
                item for item in items
                if isinstance(item, dict)
                and item.get("symbol") == symbol
                and str(item.get("positionIdx")) == str(position_idx)
                and Decimal(str(item.get("size") or "0")) > 0
            ]
            if len(current) != 1:
                raise ValueError("trailing live position missing or ambiguous")
            verified = current[0]
            if (
                str(verified.get("side")) != str(position.get("side"))
                or Decimal(str(verified.get("size"))) != Decimal(str(position.get("size")))
                or Decimal(str(verified.get("avgPrice"))) != Decimal(str(position.get("avgPrice")))
                or Decimal(str(verified.get("stopLoss"))) != Decimal(str(position.get("stopLoss")))
                or Decimal(str(verified.get("takeProfit"))) != Decimal(
                    str(position.get("takeProfit"))
                )
                or Decimal(str(verified.get("trailingStop"))) != distance
            ):
                raise ValueError("trailing readback or existing TP/SL drift")
        except Exception as exc:
            raise ExchangeMutationBarrier(
                "P90 REAL Bybit trailing ACK requires signed Exchange reconciliation"
            ) from exc
        return accepted

    current_qty = Decimal(str(position.get("size") or 0))
    if action_kind is ExitActionKind.REDUCE:
        qty = _step_aligned(Decimal(str(mutation["quantity"])), qty_step, "reduce quantity")
        if qty > current_qty:
            raise RuntimeError("STRATEGY_EXIT_REDUCE_EXCEEDS_POSITION")
    elif action_kind is ExitActionKind.CLOSE:
        qty = _step_aligned(current_qty, qty_step, "close quantity")
    else:
        raise RuntimeError("STRATEGY_EXIT_ACTION_UNSUPPORTED")

    result = api_post(
        "/v5/order/create",
        {
            "category": "linear",
            "symbol": symbol,
            "side": "Sell" if str(position["side"]) == "Buy" else "Buy",
            "orderType": "Market",
            "qty": str(qty),
            "positionIdx": position_idx,
            "orderLinkId": command_id[:36],
            "reduceOnly": True,
            "closeOnTrigger": False,
        },
        key,
        secret,
    )
    exchange_order_id = str((result.get("result") or {}).get("orderId") or "")
    if not exchange_order_id:
        raise ExchangeMutationBarrier(
            "Universal Exit order acknowledged without exchange orderId"
        )
    return result



def record_effective_protection_after_command(
    connection: psycopg.Connection,
    *,
    command_id: str,
    symbol: str,
    payload: dict[str, object],
    key: str,
    secret: str,
) -> None:
    """Best-effort independent Exchange read after confirmed command completion.

    Failure to read creates an UNKNOWN record; never relabel an acknowledged
    mutation as ambiguous or change the trading gate for this audit.
    """
    now = datetime.now(UTC)
    account: dict[str, object] | None = None
    reason = ""
    position_idx = int(payload.get("position_idx") or 0)
    try:
        positions, _ = api_get(
            "/v5/position/list", {"category": "linear", "symbol": symbol}, key, secret
        )
        orders, _ = api_get(
            "/v5/order/realtime",
            {"category": "linear", "symbol": symbol, "openOnly": "0", "limit": "50"},
            key, secret,
        )
        raw_positions = (positions.get("result") or {}).get("list")
        raw_orders = (orders.get("result") or {}).get("list")
        if not isinstance(raw_positions, list) or not isinstance(raw_orders, list):
            raise ValueError("partial post-mutation Exchange inventory")
        if any(p.get("symbol") != symbol for p in raw_positions):
            raise ValueError("unexpected Exchange position symbol")
        if any(o.get("symbol") != symbol for o in raw_orders):
            raise ValueError("unexpected Exchange order symbol")
        # A truncated order inventory is NOT sufficient proof.
        if len(raw_orders) >= 50 or (orders.get("result") or {}).get("nextPageCursor"):
            raise ValueError("post-mutation Exchange order inventory not fully paged")
        account = {
            "complete": True, "account_ref": "BYBIT:UNIFIED",
            "symbols": {symbol: {
                "positions": raw_positions, "orders": raw_orders,
            }},
        }
    except Exception as exc:
        reason = f"account-read-{type(exc).__name__}"
    evidence = effective_protection_from_account(
        command_id=command_id, symbol=symbol, position_idx=position_idx,
        account_ref="BYBIT:UNIFIED",
        account_evidence=account, observed_at=now,
        strategy_position_id=str(payload.get("strategy_position_id") or "") or None,
    ).as_record()
    if account is None:
        evidence["reason"] = reason
    evidence_id = "effective-protection-" + hashlib.sha256(
        f"{command_id}|{now.isoformat()}".encode()
    ).hexdigest()[:32]
    connection.execute(
        """INSERT INTO runtime.effective_protection_evidence (
            evidence_id,observed_at,command_id,strategy_position_id,
            account_ref,exchange_position_key,symbol,position_idx,
            evidence_source,state,stop_loss,position_take_profit,
            maker_take_profit_order_ids,reason,evidence
        ) VALUES (
            %s,%s,%s,%s,%s,%s,%s,%s,
            'BYBIT_AUTHENTICATED_ACCOUNT_GET',%s,%s,%s,%s::jsonb,%s,%s::jsonb
        )""",
        (
            evidence_id, now, command_id, payload.get("strategy_position_id"),
            "BYBIT:UNIFIED",
            f"BYBIT:UNIFIED:LINEAR:USDT:{symbol}:{position_idx}",
            symbol, position_idx, evidence["state"],
            evidence["stop_loss"], evidence["position_take_profit"],
            json.dumps(evidence["maker_take_profit_order_ids"]),
            evidence["reason"], json.dumps(evidence),
        ),
    )


def _require_entry_bybit_read_ok(payload: dict[str, object], path: str) -> None:
    """Do not treat a rejected Bybit read as an empty account/order inventory."""
    try:
        code = int(payload.get("retCode", -1))
    except (TypeError, ValueError) as exc:
        raise ExchangeReadUnavailable(
            f"Entry Exchange read has invalid retCode: {path}"
        ) from exc
    if code != 0:
        raise ExchangeReadUnavailable(
            f"Entry Exchange read rejected: path={path} retCode={code}"
        )
    result = payload.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("list"), list):
        raise ExchangeReadUnavailable(
            f"Entry Exchange read has incomplete inventory: {path}"
        )


def execute_command(connection: psycopg.Connection, key: str, secret: str, row: tuple[object, ...]) -> None:
    command_id, kind, symbol, raw_payload = map(str, row)
    payload = json.loads(raw_payload)
    recovery_cycle = None
    if kind == "initial_protection":
        entry_id = str(payload.get("entry_command_id") or "")
        recovery_cycle = _f01_current_cycle(connection, entry_id, symbol, key, secret)
        if recovery_cycle is None:
            _f01_finish_without_mutation(
                connection, command_id, reason="F01_CURRENT_CYCLE_UNPROVEN", failed=True,
            )
            return
        parent = connection.execute(
            "SELECT payload_json FROM runtime.trade_commands WHERE command_id=%s "
            "AND trading_account_id=%s AND identity_status='PROVEN'",
            (entry_id, TRADING_ACCOUNT_ID),
        ).fetchone()
        original = _db_json_object(parent[0] if parent else None)
        if payload.get("initial_protection") != original.get("initial_protection"):
            _f01_finish_without_mutation(
                connection, command_id, reason="F01_PROTECTION_CONTRACT_CHANGED", failed=True,
            )
            return
    if kind == "entry":
        if _is_sub_private_worker():
            ready, reasons = account_entry_safety_ready(
                connection,
                trading_account_id=TRADING_ACCOUNT_ID,
                account_connector_id=ACCOUNT_CONNECTOR_ID,
            )
            if not ready:
                raise PreMutationSafetyBlock(",".join(reasons))
        authenticated_entry_connector_gate(connection, key, secret)
    assert_legacy_automated_exit_ownership(
        connection,
        command_id=command_id,
        kind=kind,
        symbol=symbol,
        payload=payload,
    )
    positions, _ = api_get("/v5/position/list", {"category": "linear", "symbol": symbol}, key, secret)
    if kind == "entry":
        _require_entry_bybit_read_ok(positions, "/v5/position/list")
    position = next((p for p in ((positions.get("result") or {}).get("list") or []) if Decimal(str(p.get("size") or 0)) > 0), None)
    if recovery_cycle is not None:
        matching = [p for p in ((positions.get("result") or {}).get("list") or [])
                    if str(p.get("positionIdx")) == str(recovery_cycle.position["positionIdx"])
                    and Decimal(str(p.get("size") or 0)) > 0]
        if (positions.get("retCode") != 0 or len(matching) != 1
                or not _f01_position_matches(recovery_cycle, matching[0])):
            _f01_finish_without_mutation(
                connection, command_id,
                reason="F01_POSITION_CHANGED_BEFORE_PROTECTION", failed=True,
            )
            return
        position = matching[0]
        if (Decimal(str(position.get("stopLoss") or 0)) > 0
                or Decimal(str(position.get("trailingStop") or 0)) > 0):
            _f01_finish_without_mutation(
                connection, command_id, reason="F01_EXISTING_PROTECTION_PRESERVED", failed=False,
            )
            return
    instruments, _ = api_get("/v5/market/instruments-info", {"category": "linear", "symbol": symbol})
    if kind == "entry":
        _require_entry_bybit_read_ok(instruments, "/v5/market/instruments-info")
    instrument = ((instruments.get("result") or {}).get("list") or [{}])[0]
    tick = Decimal(str((instrument.get("priceFilter") or {}).get("tickSize") or "0"))
    if tick > 0:
        _tick_cache[symbol] = tick
    qty_step = Decimal(str((instrument.get("lotSizeFilter") or {}).get("qtyStep") or "0"))
    if tick <= 0 or qty_step <= 0:
        raise RuntimeError("Bybit did not return price/quantity steps")
    result: dict[str, object]
    # No private fill can return from execute_command without an immediate
    # signed Universal Exit handoff. Unrelated Strategy commands are unchanged.
    p90_real_postfill: tuple[str, str, tuple[str, ...]] | None = None
    if kind == "strategy_exit":
        result = _execute_universal_exit_command(
            connection,
            key,
            secret,
            command_id=command_id,
            symbol=symbol,
            payload=payload,
            positions_payload=positions,
            tick=tick,
            qty_step=qty_step,
        )
    elif kind == "close":
        if not position: raise RuntimeError("open position not found")
        result = api_post("/v5/order/create", {"category":"linear","symbol":symbol,"side":"Sell" if position["side"]=="Buy" else "Buy","orderType":"Market","qty":str(position["size"]),"positionIdx":int(position.get("positionIdx") or 0),"orderLinkId":command_id[:36],"reduceOnly":True,"closeOnTrigger":False}, key, secret)
    elif kind in {"break_even", "current_stop", "initial_protection"}:
        if not position: raise RuntimeError("open position not found")
        side = str(position["side"])
        mark = executable_close_price(symbol, side)
        trigger_by = "LastPrice"
        if kind == "break_even":
            plan = operator_break_even_plan(connection, symbol, position, tick)
            stop, activation = plan["stop"], plan["activation"]
            if (side == "Buy" and mark < activation) or (side == "Sell" and mark > activation):
                raise RuntimeError(f"price has not reached calculated protection activation {activation}")
        elif kind == "current_stop":
            stop = quantize(mark * (Decimal("0.998") if side=="Buy" else Decimal("1.002")), tick, upward=side!="Buy")
        else:
            actual_entry = Decimal(str(position.get("avgPrice") or 0))
            if actual_entry <= 0:
                raise RuntimeError("Bybit did not return actual average entry price")
            contract = initial_protection_contract(payload)
            trigger_by = str(contract["trigger_by"])
            stop, target = resolve_initial_protection_boundaries(
                entry=actual_entry,
                side=side,
                tick=tick,
                contract=contract,
            )
            if Decimal(str(position.get("takeProfit") or 0)) > 0:
                target = Decimal(str(position["takeProfit"]))
        if (side=="Buy" and stop >= mark) or (side=="Sell" and stop <= mark): raise RuntimeError("calculated stop is already beyond current price")
        stop_request: dict[str, object] = {"category":"linear","symbol":symbol,"positionIdx":int(position.get("positionIdx") or 0),"tpslMode":"Full","stopLoss":str(stop),"slTriggerBy":trigger_by,"slOrderType":"Market"}
        if kind == "initial_protection":
            stop_request["tpslMode"] = str(contract["tpsl_mode"])
            if target is not None and Decimal(str(position.get("takeProfit") or 0)) <= 0:
                stop_request.update(
                    {
                        "takeProfit": str(target),
                        "tpTriggerBy": trigger_by,
                        "tpOrderType": "Market",
                    }
                )
        try:
            if kind == "initial_protection" and not _f01_claim_protection_attempt(
                connection, str(payload["entry_command_id"]), symbol, command_id,
            ):
                _f01_finish_without_mutation(
                    connection, command_id,
                    reason="F01_PRIOR_PROTECTION_ATTEMPT_NO_AUTOMATIC_REPLAY", failed=True,
                )
                return
            result = api_post("/v5/position/trading-stop", stop_request, key, secret)
        except RuntimeError as exc:
            if kind != "initial_protection" or "not modified" not in str(exc).lower():
                raise
            verified_payload, _ = api_get(
                "/v5/position/list",
                {"category": "linear", "symbol": symbol},
                key,
                secret,
            )
            _require_entry_bybit_read_ok(verified_payload, "/v5/position/list")
            verified_position = next(
                (
                    item
                    for item in ((verified_payload.get("result") or {}).get("list") or [])
                    if Decimal(str(item.get("size") or 0)) > 0
                    and int(item.get("positionIdx") or 0)
                    == int(position.get("positionIdx") or 0)
                    and str(item.get("side") or "") == side
                ),
                None,
            )
            if verified_position is None:
                raise RuntimeError(
                    "initial protection not-modified could not be verified: position missing"
                ) from exc
            verified_stop = Decimal(str(verified_position.get("stopLoss") or 0))
            verified_target = Decimal(str(verified_position.get("takeProfit") or 0))
            stop_matches = verified_stop == stop
            target_matches = target is None or verified_target == target
            if not stop_matches or not target_matches:
                raise RuntimeError(
                    "initial protection not-modified verification mismatch "
                    f"requested_stop={stop} actual_stop={verified_stop} "
                    f"requested_target={target} actual_target={verified_target}"
                ) from exc
            result = {
                "retCode": 0,
                "retMsg": "not modified",
                "idempotent": True,
                "verifiedFromExchange": True,
            }
        if kind == "break_even":
            result["protectionPlan"] = {name: str(value) for name, value in plan.items()}
        elif kind == "initial_protection":
            result["actualProtection"] = {
                "entryPrice": str(actual_entry),
                "stopLoss": str(stop),
                "takeProfit": None if target is None else str(target),
            }
    elif kind == "trailing_stop":
        if not position: raise RuntimeError("open position not found")
        enabled = bool(payload.get("enabled"))
        params: dict[str, object] = {"category":"linear","symbol":symbol,"positionIdx":int(position.get("positionIdx") or 0),"tpslMode":"Full","slTriggerBy":"LastPrice"}
        if enabled:
            distance_pct = Decimal(str(payload.get("distance_pct") or "0.2"))
            if distance_pct < Decimal("0.05") or distance_pct > Decimal("5"):
                raise RuntimeError("trailing stop distance must be from 0.05% to 5%")
            mark = executable_close_price(symbol, str(position["side"]))
            distance = quantize(mark * distance_pct / Decimal("100"), tick, upward=True)
            plan = protection_plan(connection, symbol, position, tick)
            if not trailing_start_preserves_protection(
                side=str(position["side"]),
                mark=mark,
                distance=distance,
                protected_stop=plan["stop"],
            ):
                raise RuntimeError(
                    "trailing stop is blocked: its initial stop would not preserve calculated net profit"
                )
            params["trailingStop"] = str(max(distance, tick))
        else:
            params["trailingStop"] = "0"
        try:
            result = api_post("/v5/position/trading-stop", params, key, secret)
        except RuntimeError as exc:
            if "not modified" not in str(exc).lower():
                raise
            result = {"retCode": 0, "retMsg": "not modified", "idempotent": True}
    elif kind == "entry":
        if position: raise RuntimeError("position already exists")
        # One page is not enough to prove absence of bot/other pending Entry.
        # Read every cursor or fail closed before any Exchange mutation.
        existing_orders = _complete_exchange_inventory(
            "/v5/order/realtime",
            {"category": "linear", "symbol": symbol, "openOnly": "0", "limit": "50"},
            key,
            secret,
        )
        active_entry = next(
            (
                order
                for order in existing_orders
                if order.get("orderStatus") in {"New", "PartiallyFilled", "Untriggered"}
                and str(order.get("reduceOnly") or "false").lower() != "true"
            ),
            None,
        )
        if active_entry:
            raise RuntimeError("по монете уже существует незавершённая заявка на вход")
        stake, leverage, side, signal_price = Decimal(str(payload["stake_usdt"])), int(payload["leverage"]), str(payload["side"]), Decimal(str(payload["price"]))
        offset = Decimal(str(payload.get("entry_offset_pct") or 0)) / Decimal("100")
        price = signal_price * (Decimal("1") - offset if side == "Buy" else Decimal("1") + offset)
        price = quantize(price, tick, upward=side == "Sell")
        wallet, _ = api_get("/v5/account/wallet-balance", {"accountType":"UNIFIED"}, key, secret); account=((wallet.get("result") or {}).get("list") or [{}])[0]
        _require_entry_bybit_read_ok(wallet, "/v5/account/wallet-balance")
        if str(account.get("accountType") or "") != "UNIFIED":
            raise ExchangeReadUnavailable("Entry wallet accountType is not UNIFIED")
        available=account_available_usdt(account)
        if available < stake: raise RuntimeError("недостаточно доступного баланса")
        qty=quantize(stake*Decimal(leverage)/price,qty_step)
        if qty<=0: raise RuntimeError("calculated quantity is below exchange step")
        # P90 REAL requires proven isolated account mode, not merely a
        # leverage=1 order. Bybit UTA's /v5/position/list tradeMode is
        # deprecated (always 0), so read the SIGNED account-level marginMode.
        # Never switch the whole account's margin mode on behalf of Strategy.
        from bybit_workbench.universal_entry import p90l90_real_contract_v3 as p90v3
        if (
            str(payload.get("strategy_id") or "") in p90v3.MAX_ACCOUNT_COMMITTED
            or str(payload.get("strategy_version") or "") == p90v3.VERSION
        ):
            try:
                p90v3.validate_real_v3_instrument_lot(
                    symbol=symbol, instrument=instrument,
                    quantity=qty, signal_price=price,
                )
            except ValueError as exc:
                raise PreMutationSafetyBlock(str(exc)) from exc
            signed_info, _ = api_get("/v5/account/info", {}, key, secret)
            # /v5/account/info returns result.marginMode, NOT result.list.
            # The exact signed account-info validator below validates both
            # response shape and retCode without the inventory-list helper.
            try:
                p90v3.validate_real_v3_exchange_entry(
                    payload=payload, symbol=symbol,
                    trading_account_id=TRADING_ACCOUNT_ID,
                    signed_account_info=signed_info,
                )
            except ValueError as exc:
                raise PreMutationSafetyBlock(str(exc)) from exc

        from bybit_workbench.universal_entry import owner_full_contour_diagnostic as ownerdiag
        if ownerdiag.is_diagnostic_strategy(
            str(payload.get("strategy_id") or ""),
            str(payload.get("strategy_version") or ""),
        ):
            signed_info, _ = api_get("/v5/account/info", {}, key, secret)
            try:
                ownerdiag.validate_exchange_entry(
                    payload=payload,
                    symbol=symbol,
                    trading_account_id=TRADING_ACCOUNT_ID,
                    signed_account_info=signed_info,
                )
            except ValueError as exc:
                raise PreMutationSafetyBlock(str(exc)) from exc

        fault_code = _critical_lifecycle_fault_code(connection)
        if fault_code is not None:
            # First Exchange mutation for this Entry is below. Avoid claiming
            # pre-mutation safety after any Exchange mutation was already sent.
            raise PreMutationSafetyBlock(f"CRITICAL_LIFECYCLE_FAULT:{fault_code}")
        # Build and validate the complete Entry order and mandatory protection
        # before the FIRST Exchange mutation. A malformed Strategy policy
        # must never change leverage and then be labelled "no mutation".
        contract = initial_protection_contract(payload)
        stop, target = resolve_initial_protection_boundaries(
            entry=price,
            side=side,
            tick=tick,
            contract=contract,
        )
        if str(payload.get("strategy_version") or "") == p90v3.VERSION:
            # Verify attached TP and SL against a new public Bybit LastPrice
            # AFTER resolving the immutable causal RAW target, immediately
            # BEFORE the first Exchange mutation. This cannot guarantee the
            # future fill and is not a replacement for the signed readback.
            if _r10_pg_publication_enabled():
                try:
                    quote = _r10_execution_quote(symbol)
                    p90v3.validate_real_v3_attached_protection_at_original_quote(
                        symbol=symbol,
                        side=side,
                        instrument_tick=tick,
                        stop_loss=stop,
                        take_profit=target,
                        last_price=quote.last_price,
                        bid_price=quote.bid_price,
                        ask_price=quote.ask_price,
                    )
                except (
                    R10ExecutionPublicationUnavailable,
                    psycopg.Error, OSError, ValueError,
                ) as exc:
                    raise PreMutationSafetyBlock(
                        "R10_P90_ORIGINAL_PUBLICATION_INVALID:"
                        f"{_r10_safe_denial_code(exc)}"
                    ) from exc
            else:
                current_ticker, _ = api_get(
                    "/v5/market/tickers",
                    {"category": "linear", "symbol": symbol},
                )
                try:
                    p90v3.validate_real_v3_attached_protection_at_last_price(
                        symbol=symbol,
                        side=side,
                        instrument_tick=tick,
                        stop_loss=stop,
                        take_profit=target,
                        ticker_response=current_ticker,
                    )
                except ValueError as exc:
                    raise PreMutationSafetyBlock(str(exc)) from exc
        # Entry submits server-side initial protection atomically with the order.
        # R1 carries catastrophic SL plus exact causal opposite-inner TP.
        order: dict[str, object] = {
            "category": "linear",
            "symbol": symbol,
            "side": side,
            "orderType": "Market" if offset == 0 else "Limit",
            "qty": str(qty),
            "positionIdx": 0,
            "orderLinkId": command_id[:36],
            "tpslMode": str(contract["tpsl_mode"]),
            "stopLoss": str(stop),
            "slTriggerBy": str(contract["trigger_by"]),
            "slOrderType": "Market",
        }
        if target is not None:
            order.update(
                {
                    "takeProfit": str(target),
                    "tpTriggerBy": str(contract["trigger_by"]),
                    "tpOrderType": "Market",
                }
            )
        if offset > 0:
            entry_time_in_force = str(payload.get("entry_time_in_force") or "GTC").upper()
            if entry_time_in_force == "POST_ONLY":
                bybit_time_in_force = "PostOnly"
            elif entry_time_in_force == "GTC":
                bybit_time_in_force = "GTC"
            else:
                raise RuntimeError(
                    f"unsupported entry_time_in_force {entry_time_in_force}"
                )
            order.update({"price": str(price), "timeInForce": bybit_time_in_force})
        api_post(
            "/v5/position/set-leverage",
            {
                "category": "linear",
                "symbol": symbol,
                "buyLeverage": str(leverage),
                "sellLeverage": str(leverage),
            },
            key,
            secret,
            accepted_codes=(110043,),
        )
        result=api_post("/v5/order/create", order, key, secret)
        exchange_order_id = str((result.get("result") or {}).get("orderId") or "")
        if not exchange_order_id:
            raise ExchangeMutationBarrier(
                "entry order acknowledged without exchange orderId"
            )
        try:
            mark_entry_order_acknowledged(
                connection,
                command_id=command_id,
                exchange_order_id=exchange_order_id,
                acknowledged_at=datetime.now(UTC),
            )
            connection.commit()
        except Exception as exc:
            raise ExchangeMutationBarrier(
                f"entry order acknowledged but reservation handoff failed: {exc}"
            ) from exc
        if offset == 0:
            filled_position = None
            for _ in range(20):
                current, _ = api_get(
                    "/v5/position/list", {"category": "linear", "symbol": symbol}, key, secret
                )
                _require_entry_bybit_read_ok(current, "/v5/position/list")
                if str(payload.get("strategy_version") or "") == p90v3.VERSION:
                    from bybit_workbench.universal_entry.p90l90_real_market_fill import (
                        P90RealMarketPositionUnverified,
                        exact_market_order_execution_ids,
                        exact_open_market_position,
                    )

                    try:
                        filled_position = exact_open_market_position(
                            current["result"]["list"],
                            symbol=symbol,
                            side=side,
                        )
                    except P90RealMarketPositionUnverified as exc:
                        # Entry was already acknowledged by Bybit. Stop this
                        # attempt for independent reconciliation; NEVER retry.
                        raise ExchangeMutationBarrier(
                            f"REAL_MARKET_POSITION_READBACK_UNVERIFIED:{exc}"
                        ) from None
                else:
                    filled_position = next(
                        (
                            item
                            for item in ((current.get("result") or {}).get("list") or [])
                            if Decimal(str(item.get("size") or 0)) > 0
                        ),
                        None,
                    )
                if filled_position:
                    break
                time.sleep(0.25)
            if not filled_position:
                raise ExchangeMutationBarrier(
                    "market entry acknowledged but actual fill is not yet confirmed"
                )
            actual_entry = Decimal(str(filled_position.get("avgPrice") or 0))
            if actual_entry <= 0:
                raise RuntimeError("Bybit не вернул фактическую цену исполнения")
            real_fill_execution_ids: tuple[str, ...] = ()
            if str(payload.get("strategy_version") or "") == p90v3.VERSION:
                # Signed, fully paginated GET by Exchange orderId; a matching
                # same-symbol position is not itself proof of our fill.
                try:
                    actual_executions = _complete_exchange_inventory(
                        "/v5/execution/list",
                        {
                            "category": "linear",
                            "orderId": exchange_order_id,
                            "limit": "100",
                        },
                        key,
                        secret,
                    )
                    real_fill_execution_ids = exact_market_order_execution_ids(
                        actual_executions,
                        exchange_order_id=exchange_order_id,
                        entry_order_link_id=command_id[:36],
                        symbol=symbol,
                        side=side,
                        position_size=Decimal(str(filled_position.get("size"))),
                        position_avg=actual_entry,
                        tick_size=tick,
                    )
                except (ExchangeReadUnavailable, P90RealMarketPositionUnverified) as exc:
                    raise ExchangeMutationBarrier(
                        f"REAL_MARKET_SIGNED_EXECUTION_LINEAGE_UNVERIFIED:{type(exc).__name__}"
                    ) from None
            actual_stop, actual_target = resolve_initial_protection_boundaries(
                entry=actual_entry,
                side=side,
                tick=tick,
                contract=contract,
            )
            protection_request: dict[str, object] = {
                "category": "linear", "symbol": symbol,
                "positionIdx": int(filled_position.get("positionIdx") or 0),
                "tpslMode": str(contract["tpsl_mode"]), "stopLoss": str(actual_stop),
                "slTriggerBy": str(contract["trigger_by"]), "slOrderType": "Market",
            }
            if actual_target is not None:
                protection_request.update(
                    {
                        "takeProfit": str(actual_target),
                        "tpTriggerBy": str(contract["trigger_by"]),
                        "tpOrderType": "Market",
                    }
                )
            try:
                protection = api_post(
                    "/v5/position/trading-stop",
                    protection_request,
                    key,
                    secret,
                )
            except RuntimeError as exc:
                if "not modified" not in str(exc).lower():
                    raise
                verified_payload, _ = api_get(
                    "/v5/position/list",
                    {"category": "linear", "symbol": symbol},
                    key,
                    secret,
                )
                verified_position = next(
                    (
                        item
                        for item in ((verified_payload.get("result") or {}).get("list") or [])
                        if Decimal(str(item.get("size") or 0)) > 0
                        and int(item.get("positionIdx") or 0)
                        == int(filled_position.get("positionIdx") or 0)
                        and str(item.get("side") or "") == side
                    ),
                    None,
                )
                if verified_position is None:
                    raise RuntimeError(
                        "entry protection not-modified could not be verified: position missing"
                    ) from exc
                verified_stop = Decimal(str(verified_position.get("stopLoss") or 0))
                verified_target = Decimal(str(verified_position.get("takeProfit") or 0))
                if verified_stop != actual_stop or (
                    actual_target is not None and verified_target != actual_target
                ):
                    raise RuntimeError(
                        "entry protection not-modified verification mismatch "
                        f"requested_stop={actual_stop} actual_stop={verified_stop} "
                        f"requested_target={actual_target} actual_target={verified_target}"
                    ) from exc
                protection = {
                    "retCode": 0,
                    "retMsg": "not modified",
                    "idempotent": True,
                    "verifiedFromExchange": True,
                }
            # A successful trading-stop ACK is NOT Exchange proof. Before
            # declaring a market Entry command completed, independently read
            # the exact opened position and confirm the actual SL and TP.
            # If state is pending/uncertain, keep the acknowledged order for
            # reconciliation; NEVER retry /order/create or trading-stop here.
            live_protection_confirmed = False
            verified_real_position: dict[str, object] | None = None
            for probe in range(3):
                try:
                    proven_payload, _ = api_get(
                        "/v5/position/list",
                        {"category": "linear", "symbol": symbol},
                        key,
                        secret,
                    )
                    _require_entry_bybit_read_ok(
                        proven_payload, "/v5/position/list"
                    )
                except ExchangeReadUnavailable as exc:
                    raise ExchangeMutationBarrier(
                        "market Entry protection Exchange read unavailable after mutation"
                    ) from exc
                matching = [
                    item
                    for item in proven_payload["result"]["list"]
                    if str(item.get("symbol") or "") == symbol
                    and str(item.get("side") or "") == side
                    and int(item.get("positionIdx") or 0) == 0
                    and Decimal(str(item.get("size") or 0)) > 0
                ]
                if len(matching) == 1:
                    try:
                        observed_stop = Decimal(str(matching[0].get("stopLoss") or 0))
                        observed_tp = Decimal(str(matching[0].get("takeProfit") or 0))
                    except (InvalidOperation, TypeError, ValueError):
                        observed_stop = Decimal(0)
                        observed_tp = Decimal(0)
                    live_protection_confirmed = (
                        observed_stop == actual_stop
                        and (actual_target is None or observed_tp == actual_target)
                    )
                    if (
                        live_protection_confirmed
                        and str(payload.get("strategy_version") or "") == p90v3.VERSION
                    ):
                        verified_real_position = matching[0]
                if live_protection_confirmed:
                    break
                if probe < 2:
                    time.sleep(0.25)
            if not live_protection_confirmed:
                raise ExchangeMutationBarrier(
                    "market Entry initial protection not confirmed on Exchange"
                )
            if real_fill_execution_ids:
                # First confirmed protected REAL fill is durably assigned to
                # its exact StrategyPosition BEFORE the Entry command is
                # marked terminal or a later observer/source tick is evaluated.
                # The opening order already carried both Exchange-side guards.
                # No Exit decision may run concurrently with the temporary
                # SL correction above because ownership is not yet exposed.
                if verified_real_position is None:
                    raise ExchangeMutationBarrier(
                        "P90_REAL_FIRST_FILL_PROTECTION_UNVERIFIED"
                    )
                try:
                    verified_qty = Decimal(str(verified_real_position["size"]))
                    verified_avg = Decimal(str(verified_real_position["avgPrice"]))
                except (KeyError, InvalidOperation, ValueError, TypeError):
                    raise ExchangeMutationBarrier(
                        "P90_REAL_FIRST_FILL_QUANTITY_INVALID"
                    ) from None
                if (
                    verified_qty != Decimal(str(filled_position.get("size")))
                    or verified_avg != actual_entry
                ):
                    raise ExchangeMutationBarrier(
                        "P90_REAL_FIRST_FILL_EXCHANGE_READBACK_DRIFT"
                    )
                try:
                    # Same exact TradingAccount transaction lock as capital,
                    # slot admission and private Exchange reconciliation.
                    # It remains held through persisted first-fill ownership.
                    connection.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                        (TRADING_ACCOUNT_ID,),
                    )
                    real_lineage = load_universal_entry_lineage(
                        connection,
                        command_id=command_id,
                        command_payload=payload,
                    )
                    if (
                        real_lineage is None
                        or real_lineage.strategy_version != p90v3.VERSION
                        or real_lineage.trading_account_id != TRADING_ACCOUNT_ID
                        or real_lineage.strategy_id
                        not in p90v3.ALLOWED_SYMBOLS
                        or symbol not in p90v3.ALLOWED_SYMBOLS[
                            real_lineage.strategy_id
                        ]
                    ):
                        raise RuntimeError("P90_REAL_FIRST_FILL_LINEAGE_INVALID")
                    first_execution = next(
                        item for item in actual_executions
                        if item.get("execId") == real_fill_execution_ids[0]
                    )
                    first_fill_ms = int(str(first_execution["execTime"]))
                    if first_fill_ms <= 0:
                        raise RuntimeError("P90_REAL_FIRST_FILL_TIME_INVALID")
                    position_id, trade_id = stable_cycle_ids(
                        entry_command_id=command_id,
                        first_execution_id=real_fill_execution_ids[0],
                        symbol=symbol,
                        side=side,
                        position_idx=0,
                    )
                    persist_universal_strategy_position(
                        connection,
                        lineage=real_lineage,
                        position_id=position_id,
                        trade_id=trade_id,
                        entry_command_id=command_id,
                        symbol=symbol,
                        side=side,
                        actual_avg_fill=actual_entry,
                        actual_qty=verified_qty,
                        fill_at=datetime.fromtimestamp(first_fill_ms / 1000, tz=UTC),
                        exchange_order_ids=(exchange_order_id,),
                        client_order_ids=(command_id[:36],),
                        execution_ids=real_fill_execution_ids,
                        position_idx=0,
                    )
                    # New contract opt-in is persisted atomically at the EXACT
                    # first protected fill. All pre-release OPEN positions lack
                    # this marker and are NEVER bulk late-armed by deployment.
                    from bybit_workbench.universal_exit.p90l90_real_v3 import (
                        P90_TRAIL_RECOVERY_POLICY,
                    )
                    initial_evidence = {
                        "source": "SIGNED_BYBIT_MARKET_FILL_AND_POSITION",
                        "trailing_recovery_policy": P90_TRAIL_RECOVERY_POLICY,
                        "entry_order_id": exchange_order_id,
                        "entry_execution_ids": list(real_fill_execution_ids),
                        "position_idx": 0,
                        "symbol": symbol,
                        "stopLoss": str(actual_stop),
                        "takeProfit": str(actual_target),
                        "actual_avg_fill": str(actual_entry),
                        "actual_qty": str(verified_qty),
                        "verified_at": datetime.now(UTC).isoformat(),
                        "trading_account_id": TRADING_ACCOUNT_ID,
                    }
                    updated = connection.execute(
                        """UPDATE runtime.position_ownership
                              SET initial_protection_confirmed_at=clock_timestamp(),
                                  initial_protection_evidence=%s::jsonb
                            WHERE position_id=%s AND entry_command_id=%s
                              AND state='OPEN'
                              AND trading_account_id=%s
                              AND identity_status='PROVEN'""",
                        (
                            json.dumps(initial_evidence, sort_keys=True),
                            position_id,
                            command_id,
                            TRADING_ACCOUNT_ID,
                        ),
                    )
                    if updated.rowcount != 1:
                        raise RuntimeError("P90_REAL_FIRST_FILL_OWNER_RACE")
                    connection.commit()
                    p90_real_postfill = (
                        position_id, exchange_order_id,
                        tuple(real_fill_execution_ids),
                    )
                except Exception:
                    connection.rollback()
                    # Exchange order is already accepted and protected; its
                    # reservation must be reconciled, never resubmitted.
                    raise ExchangeMutationBarrier(
                        "P90_REAL_FIRST_FILL_OWNER_PERSISTENCE_UNVERIFIED"
                    ) from None
            actual_protection_result: dict[str, object] = {
                "entryPrice": str(actual_entry), "stopLoss": str(actual_stop),
                "takeProfit": None if actual_target is None else str(actual_target),
                "exchange": protection.get("retMsg"),
                "verifiedFromExchange": True,
            }
            if real_fill_execution_ids:
                actual_protection_result["entryExecutionIds"] = list(
                    real_fill_execution_ids
                )
            result["actualProtection"] = actual_protection_result
    else: raise RuntimeError("unknown command type")
    before_position = None if position is None else dict(position)
    if p90_real_postfill is not None:
        # Entry owns only the filled position and initial Exchange TP/SL.
        # The independent Universal Exit consumer discovers this exact OPEN
        # protected position and decides/publishes native TRAIL035. Never
        # generate an ExitDecision or submit an Exit mutation from Entry.
        _complete_protected_p90_entry(
            connection, entry_command_id=command_id,
            position_id=p90_real_postfill[0], entry_result=result,
        )
    try:
        if p90_real_postfill is None:
            reconcile(connection, key, secret, "after_command")
        else:
            reconcile(
                connection, key, secret, "after_command",
                verified_first_fill_position_id=p90_real_postfill[0],
            )
    except Exception as exc:
        raise ExchangeMutationBarrier(
            f"post-mutation reconciliation failed: {exc}"
        ) from exc
    record_protection_or_owner_event(
        connection, command_id, kind, symbol, payload, before_position
    )
    connection.execute(
        """UPDATE runtime.trade_commands
           SET state='completed',finished_at_epoch_ms=%s,result_json=%s
           WHERE command_id=%s AND state='running'""",
        (
            int(time.time() * 1000),
            json.dumps(result, ensure_ascii=False),
            command_id,
        ),
    )
    connection.commit()
    # Audit is separate from the mutation outcome. A failed audit must never
    # trigger retry of an already acknowledged Exchange mutation.
    # Audit only protection-mutating commands. Ordinary close/other commands
    # must not add authenticated Exchange reads or trigger REST rate limits.
    protection_mutation = (
        kind in {"entry", "initial_protection", "break_even", "current_stop", "trailing_stop"}
        or (
            kind == "strategy_exit"
            and str(payload.get("action_kind") or "") in {
                "SET_TP", "SET_STOP", "SET_PROTECTION", "SET_TRAILING",
            }
        )
    )
    if protection_mutation:
        try:
            record_effective_protection_after_command(
                connection, command_id=command_id, symbol=symbol,
                payload=payload, key=key, secret=secret,
            )
            connection.commit()
        except Exception:
            connection.rollback()
            # Never retry a confirmed Exchange mutation for audit failure.
            # Missing evidence stays UNKNOWN until independent reconciliation.


def _complete_protected_p90_entry(
    connection: psycopg.Connection, *, entry_command_id: str,
    position_id: str, entry_result: dict[str, object],
) -> None:
    """Commit confirmed Entry before any Exit preparation or command dispatch."""
    protection = entry_result.get("actualProtection")
    if not isinstance(protection, dict) or protection.get("verifiedFromExchange") is not True:
        raise ExchangeMutationBarrier("P90_REAL_FIRST_FILL_PROTECTION_UNVERIFIED")
    completed = connection.execute(
        """UPDATE runtime.trade_commands c SET state='completed',
                  finished_at_epoch_ms=%s,result_json=%s
             FROM runtime.position_ownership p, strategy_entry.exit_plans ep
            WHERE c.command_id=%s AND c.command_type='entry' AND c.state='running'
              AND c.trading_account_id=%s AND c.identity_status='PROVEN'
              AND p.position_id=%s AND p.entry_command_id=c.command_id
              AND p.state='OPEN' AND p.identity_status='PROVEN'
              AND p.trading_account_id=c.trading_account_id
              AND p.strategy_execution_binding_id=c.strategy_execution_binding_id
              AND p.actual_avg_fill>0 AND p.actual_qty>0 AND p.fill_at IS NOT NULL
              AND p.initial_protection_confirmed_at IS NOT NULL
              AND ep.exit_plan_fingerprint=p.exit_plan_fingerprint
              AND ep.strategy_id=p.strategy_id AND ep.strategy_version=p.strategy_version
              AND ep.strategy_config_fingerprint=p.strategy_config_fingerprint""",
        (int(time.time()*1000), json.dumps(entry_result), entry_command_id,
         TRADING_ACCOUNT_ID, position_id),
    )
    if completed.rowcount != 1:
        connection.rollback()
        raise ExchangeMutationBarrier("P90_REAL_POSTFILL_ENTRY_COMPLETION_DRIFT")
    connection.commit()


def handle_p90_real_exit_handoff_block(
    connection: psycopg.Connection, command_id: str, exc: P90RealExitHandoffBlocked,
) -> None:
    """Record Exit preparation failure without relabelling/replaying the Entry."""
    connection.rollback()
    # This preparation path only reads Exchange state and publishes DB requests.
    # Actual child Exchange failures retain ExchangeMutationBarrier handling.
    disarm_new_entries(connection, REAL_ENTRY_RUNTIME_NOT_READY_REASON)
    connection_event(
        connection, "exit", "postfill_handoff_unverified",
        position_id=exc.position_id, entry_command_id=command_id, reason=str(exc),
    )


def _execute_first_fill_trailing(
    connection: psycopg.Connection, key: str, secret: str, *,
    entry_command_id: str, exit_decision_id: str,
    position_id: str,
) -> None:
    """Claim only the exact queued child of this proven protected Entry.

    Entry is already durably completed. Claim only the Exit command here;
    an uncertain child remains running for reconciliation, never a blind retry.
    """
    row = connection.execute(
        """UPDATE runtime.trade_commands c
              SET state='running',started_at_epoch_ms=%s
             FROM strategy_exit.execution_dispatches d,
                  strategy_exit.execution_requests r,
                  runtime.position_ownership p
            WHERE d.command_id=c.command_id AND d.state='DISPATCHED'
              AND r.execution_request_id=d.execution_request_id
              AND r.exit_decision_id=%s AND r.action_kind='SET_TRAILING'
              AND p.position_id=r.strategy_position_id
              AND p.entry_command_id=%s AND p.state='OPEN'
              AND p.initial_protection_confirmed_at IS NOT NULL
              AND c.command_type='strategy_exit' AND c.state='queued'
              AND c.trading_account_id=%s AND c.identity_status='PROVEN'
              AND p.identity_status='PROVEN' AND r.identity_status='PROVEN'
              AND p.trading_account_id=c.trading_account_id
              AND r.trading_account_id=c.trading_account_id
              AND r.strategy_execution_binding_id=c.strategy_execution_binding_id
              AND p.strategy_execution_binding_id=c.strategy_execution_binding_id
            RETURNING c.command_id,c.command_type,c.symbol,c.payload_json""",
        (int(time.time()*1000), exit_decision_id, entry_command_id, TRADING_ACCOUNT_ID),
    ).fetchone()
    if row is None:
        connection.rollback()
        raise P90RealExitHandoffBlocked(
            position_id, "P90_REAL_POSTFILL_TRAILING_COMMAND_NOT_QUEUED",
        )
    connection.commit()
    child_id = str(row[0])
    try:
        execute_command(connection, key, secret, row)
    except PreMutationSafetyBlock as exc:
        handle_pre_mutation_safety_block(connection, child_id, exc)
    except ExchangeMutationBarrier as exc:
        handle_exchange_mutation_barrier(connection, key, secret, child_id, exc)
    except Exception as exc:
        # No generic retry after an Exchange attempt with an unknown outcome.
        handle_exchange_mutation_barrier(connection, key, secret, child_id, exc)



def _r1_signal_validity(
    payload: dict[str, object],
    symbol: str,
) -> tuple[bool, str]:
    validity = payload.get("entry_validity")
    if not isinstance(validity, dict):
        raise ExchangeMutationBarrier("R1 SIGNAL_VALIDITY payload is missing entry_validity")
    if str(validity.get("operator") or "") != "R1_EXACT_SIGNAL":
        raise ExchangeMutationBarrier("unsupported R1 entry validity operator")
    side = str(payload.get("side") or "")
    if side not in {"Buy", "Sell"}:
        raise ExchangeMutationBarrier("R1 SIGNAL_VALIDITY payload has invalid side")
    original_entry = Decimal(str(validity.get("signal_entry_price") or 0))
    original_target = Decimal(str(validity.get("signal_target_price") or 0))
    original_low = Decimal(str(validity.get("signal_structure_low") or 0))
    original_high = Decimal(str(validity.get("signal_structure_high") or 0))
    if original_entry <= 0 or original_target <= 0:
        raise ExchangeMutationBarrier("R1 SIGNAL_VALIDITY prices are invalid")
    if original_low <= 0 or original_high <= original_low:
        raise ExchangeMutationBarrier("R1 SIGNAL_VALIDITY structural bounds are invalid")

    # R10 switch is opt-in and fail-closed. A missing PG fact on an
    # already-live PostOnly Entry must DEFER, never trigger cancellation
    # or make an independent Bybit REST/WS request.
    try:
        r10_active = _r10_pg_publication_enabled()
    except R10ExecutionPublicationUnavailable as exc:
        raise EntryValidityReadUnavailable(
            "R10 SIGNAL_VALIDITY publication flag invalid"
        ) from exc
    if r10_active:
        raw_limit = validity.get("history_limit")
        try:
            history_limit = int(raw_limit)
        except (TypeError, ValueError) as exc:
            raise ExchangeMutationBarrier(
                "R1 validity history_limit is invalid"
            ) from exc
        if not 205 <= history_limit <= 240:
            raise ExchangeMutationBarrier(
                "R1 validity history_limit outside supported window"
            )
        try:
            snapshot = _r10_exact_r1_snapshot(
                symbol, history_limit=history_limit,
            )
        except (
            R10ExecutionPublicationUnavailable,
            psycopg.Error, OSError,
        ) as exc:
            raise EntryValidityReadUnavailable(
                f"R10 SIGNAL_VALIDITY original PG source unavailable:"
                f"{type(exc).__name__}"
            ) from exc
        last = snapshot.quote.last_price
        if (side == "Buy" and last >= original_target) or (
            side == "Sell" and last <= original_target
        ):
            return False, "R1_OPPOSITE_TARGET_REACHED_BEFORE_FILL"
        zone = compute_r1_l53_stable_zone(snapshot.closed_5m)
        if zone is None:
            return False, "R1_SIGNAL_RULE_INVALIDATED"
        if zone.range_low != original_low or zone.range_high != original_high:
            return False, "R1_EXACT_ENTRY_LEVEL_CHANGED"
        return True, "R1_SIGNAL_STILL_VALID"

    try:
        ticker, _ = api_get(
            "/v5/market/tickers",
            {"category": "linear", "symbol": symbol},
        )
        item = ((ticker.get("result") or {}).get("list") or [{}])[0]
        last = Decimal(str(item.get("lastPrice") or 0))
    except (OSError, ValueError, TimeoutError, ExchangeReadUnavailable) as exc:
        raise EntryValidityReadUnavailable(
            f"R1 SIGNAL_VALIDITY ticker unavailable: {type(exc).__name__}"
        ) from exc
    if last <= 0:
        raise EntryValidityReadUnavailable("R1 SIGNAL_VALIDITY ticker price unavailable")
    target_hit = (side == "Buy" and last >= original_target) or (
        side == "Sell" and last <= original_target
    )
    if target_hit:
        return False, "R1_OPPOSITE_TARGET_REACHED_BEFORE_FILL"

    query = urllib.parse.urlencode(
        {"category": "linear", "symbol": symbol, "interval": "5", "limit": "240"}
    )
    request = urllib.request.Request(
        f"{REST_URL}/v5/market/kline?{query}",
        headers={"User-Agent": "cripta-r1-entry-validity/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, TimeoutError) as exc:
        raise EntryValidityReadUnavailable(
            f"R1 SIGNAL_VALIDITY kline transport unavailable: {type(exc).__name__}"
        ) from exc
    if int(raw.get("retCode", -1)) != 0:
        raise EntryValidityReadUnavailable(
            f"R1 SIGNAL_VALIDITY kline unavailable: {raw.get('retMsg')}"
        )
    rows = ((raw.get("result") or {}).get("list") or [])
    candles = map_rest_klines(
        rows,
        symbol=symbol,
        interval="5",
        observed_at=datetime.now(UTC),
    )
    # Wilder ATR depends on its seed/history length. Revalidate with exactly
    # the same causal closed-candle window used by the Entry observer.
    # Do not compare a 240-kline REST ATR to the observer's bounded ATR.
    history_limit_raw = validity.get("history_limit")
    if history_limit_raw is None:
        raise ExchangeMutationBarrier("R1 validity lacks exact observer history_limit")
    try:
        history_limit = int(history_limit_raw)
    except (TypeError, ValueError) as exc:
        raise ExchangeMutationBarrier("R1 validity history_limit is invalid") from exc
    if history_limit < 205 or history_limit > 240:
        raise ExchangeMutationBarrier("R1 validity history_limit outside supported window")
    closed = tuple(item for item in candles if item.is_closed and item.timeframe == "5")
    if len(closed) < history_limit:
        raise ExchangeMutationBarrier("R1 validity lacks full causal ATR history")
    # A resting Entry is tied to its six-state L5-3 structure, NOT to the
    # floating inner boundary (range +/- ATR200 * 0.5). Recomputing ATR200
    # changes that boundary even when all structural extrema remain intact.
    # Keep the submitted PostOnly limit unchanged while structure persists.
    zone = compute_r1_l53_stable_zone(closed[-history_limit:])
    if zone is None:
        return False, "R1_SIGNAL_RULE_INVALIDATED"
    current_low, current_high = zone.range_low, zone.range_high
    if current_low != original_low or current_high != original_high:
        return False, "R1_EXACT_ENTRY_LEVEL_CHANGED"
    return True, "R1_SIGNAL_STILL_VALID"


def _cancel_entry_limit(
    connection: psycopg.Connection,
    key: str,
    secret: str,
    *,
    order_id: str,
    symbol: str,
    command_id: str,
    reason: str,
) -> None:
    # Persist the exact Strategy cancellation intent before sending /v5/order/cancel.
    # The private order WebSocket can deliver a terminal event before this thread
    # finishes its own reconcile, and must not replace the Strategy cause with
    # the generic Exchange cancelType=EC_PerCancelRequest.
    connection.execute(
        """INSERT INTO runtime.entry_cancel_intents(order_id,command_id,reason)
           VALUES(%s,%s,%s)
           ON CONFLICT(order_id,command_id) DO NOTHING""",
        (order_id, command_id, reason),
    )
    connection.commit()
    api_post(
        "/v5/order/cancel",
        {"category": "linear", "symbol": symbol, "orderId": order_id},
        key,
        secret,
        accepted_codes=(110001,),
    )
    try:
        reconcile(connection, key, secret, reason)
        reservation_state = resolve_cancelled_entry_reservation_after_reconcile(
            connection,
            command_id=command_id,
            exchange_order_id=order_id,
            cancel_reason=reason,
        )
        connection.commit()
        if reservation_state == "RECONCILIATION_REQUIRED":
            raise ExchangeMutationBarrier(
                f"{reason}: cancel did not prove deterministic fill state"
            )
    except ExchangeMutationBarrier:
        raise
    except Exception as exc:
        raise ExchangeMutationBarrier(
            f"{reason}: cancel reconciliation failed: {exc}"
        ) from exc


def cancel_expired_entry_limits(
    connection: psycopg.Connection, key: str, secret: str, now_ms: int
) -> None:
    """Cancel limit Entries only by their exact Strategy-owned lifetime contract."""

    rows = connection.execute(
        """SELECT o.order_id,o.symbol,c.command_id,c.requested_at_epoch_ms,c.payload_json
             FROM runtime.hot_orders o
             JOIN runtime.trade_commands c ON o.order_link_id=c.command_id
            WHERE c.command_type='entry' AND c.state='completed'
              AND o.trading_account_id=%s
              AND o.identity_status='PROVEN'""",
        (TRADING_ACCOUNT_ID,),
    ).fetchall()
    for order_id, symbol, command_id, requested_at, raw_payload in rows:
        payload = json.loads(raw_payload)
        if Decimal(str(payload.get("entry_offset_pct") or 0)) <= 0:
            continue
        lifetime_mode = str(payload.get("entry_lifetime_mode") or "TIME_TTL").upper()
        if lifetime_mode == "SIGNAL_VALIDITY":
            try:
                still_valid, reason = _r1_signal_validity(payload, str(symbol))
            except EntryValidityReadUnavailable:
                # An already-live PostOnly order must never be cancelled using missing market data.
                # Propagate to a bounded retry and preserve any existing Exchange safety gate.
                raise
            if still_valid:
                continue
            _cancel_entry_limit(
                connection,
                key,
                secret,
                order_id=str(order_id),
                symbol=str(symbol),
                command_id=str(command_id),
                reason=reason,
            )
            continue
        if lifetime_mode != "TIME_TTL":
            raise ExchangeMutationBarrier(
                f"unsupported entry_lifetime_mode={lifetime_mode}"
            )
        raw_ttl = payload.get("entry_limit_ttl_seconds")
        if raw_ttl is None:
            raise ExchangeMutationBarrier(
                "TIME_TTL limit Entry is missing Strategy-owned entry_limit_ttl_seconds"
            )
        ttl_seconds = int(raw_ttl)
        if ttl_seconds <= 0:
            raise ExchangeMutationBarrier(
                "TIME_TTL limit Entry has non-positive Strategy-owned TTL"
            )
        if now_ms - int(requested_at) < ttl_seconds * 1000:
            continue
        _cancel_entry_limit(
            connection,
            key,
            secret,
            order_id=str(order_id),
            symbol=str(symbol),
            command_id=str(command_id),
            reason="expired_entry_limit",
        )


def command_worker_loop(key: str, secret: str) -> None:
    connection = db("cripta-private-command")
    next_limit_cleanup = 0.0
    next_heartbeat = 0.0
    while running:
        if time.monotonic() >= next_heartbeat:
            atomic_status(
                "command",
                {"state": "running", "heartbeat_epoch": int(time.time())},
            )
            next_heartbeat = time.monotonic() + 5
        if time.monotonic() >= next_limit_cleanup:
            now_ms = int(time.time() * 1000)
            try:
                cancel_expired_entry_limits(connection, key, secret, now_ms)
            except EntryValidityReadUnavailable as exc:
                connection.rollback()
                atomic_status(
                    "command",
                    {
                        "state": "degraded_market_read",
                        "error": _private_worker_safe_error(exc),
                        "mutation_sent": False,
                        "global_gate_changed": False,
                    },
                )
                next_limit_cleanup = time.monotonic() + 15
            except PreMutationSafetyBlock as exc:
                handle_pre_mutation_safety_block(connection, None, exc)
            except ExchangeMutationBarrier as exc:
                handle_exchange_mutation_barrier(
                    connection, key, secret, None, exc
                )
            except Exception:
                connection.rollback()
            next_limit_cleanup = max(next_limit_cleanup, time.monotonic() + 1)
        # Reconciliation uses this same account lock. Keep the selected
        # CLOSED/current cycle state stable until ownership/protection commits.
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            (TRADING_ACCOUNT_ID,),
        )
        filled_entries=connection.execute(
            """WITH candidates AS (
             SELECT c.command_id,c.symbol,max(e.exec_time_ms) AS fill_time_ms,c.payload_json
                 FROM runtime.trade_commands c
                 JOIN runtime.executions e ON e.order_link_id=c.command_id
                WHERE c.command_type='entry' AND c.state='completed'
                  AND (c.trading_account_id=%s AND c.identity_status='PROVEN')
                  AND (e.trading_account_id=%s AND e.identity_status='PROVEN')
                  AND NOT EXISTS (
                      SELECT 1 FROM runtime.recovered_closed_entry_cycles recovered
                       WHERE recovered.entry_order_id=e.order_id
                         AND recovered.entry_execution_ids @> jsonb_build_array(e.exec_id)
                  )
                  AND COALESCE((e.payload_json::jsonb->>'closedSize')::numeric,0)=0
                  AND NOT EXISTS (
                      SELECT 1 FROM runtime.position_ownership closed_cycle
                       WHERE closed_cycle.entry_command_id=c.command_id
                         AND closed_cycle.trading_account_id=c.trading_account_id
                         AND closed_cycle.state='CLOSED'
                  )
                GROUP BY c.command_id,c.symbol,c.payload_json
           )
           SELECT command_id,symbol,fill_time_ms,payload_json
           FROM (
               SELECT candidates.*,count(*) OVER (PARTITION BY symbol) AS active_cycles
               FROM candidates
           ) scoped
           WHERE active_cycles=1 ORDER BY fill_time_ms""",
            (TRADING_ACCOUNT_ID, TRADING_ACCOUNT_ID),
        ).fetchall()
        for entry_id,symbol,fill_time_ms,raw_entry_payload in filled_entries:
            # Recovery never holds queued Exit behind a batch of history GETs.
            if connection.execute(
                "SELECT 1 FROM runtime.trade_commands WHERE state='queued' "
                "AND command_type<>'entry' AND trading_account_id=%s "
                "AND identity_status='PROVEN' LIMIT 1", (TRADING_ACCOUNT_ID,),
            ).fetchone():
                break
            cycle = _f01_current_cycle(connection, str(entry_id), str(symbol), key, secret)
            if cycle is None:
                continue
            position_row=connection.execute(
                """SELECT side,size,entry_price,payload_json
                     FROM runtime.hot_positions
                    WHERE symbol=%s
                      AND trading_account_id=%s
                      AND identity_status='PROVEN'""",
                (symbol, TRADING_ACCOUNT_ID),
            ).fetchone()
            if not position_row:
                continue
            raw = dict(cycle.position)
            position_row = (raw["side"], str(cycle.remaining_qty),
                            str(cycle.entry_avg_fill), json.dumps(raw))
            actual_entry = cycle.entry_avg_fill
            entry_payload = (
                raw_entry_payload
                if isinstance(raw_entry_payload, dict)
                else json.loads(str(raw_entry_payload))
            )
            initial_protection = entry_payload.get("initial_protection")
            if not isinstance(initial_protection, dict):
                raise RuntimeError("filled Entry lost immutable initial protection contract")
            execution_rows = connection.execute(
                """SELECT exec_id,order_id,order_link_id,exec_time_ms
                   FROM runtime.executions
                  WHERE order_link_id=%s
                    AND (trading_account_id=%s AND identity_status='PROVEN')
                   ORDER BY exec_time_ms,exec_id""",
                (entry_id, TRADING_ACCOUNT_ID),
            ).fetchall()
            binding = connection.execute(
                """SELECT geometry_handoff_id,signal_id,bot_instance_id,
                          strategy_id,strategy_version
                   FROM runtime.entry_geometry_bindings WHERE entry_command_id=%s""",
                (entry_id,),
            ).fetchone()
            universal_lineage = None
            if binding is None:
                universal_lineage = load_universal_entry_lineage(
                    connection,
                    command_id=str(entry_id),
                    command_payload=entry_payload,
                )
                if (
                    str(entry_payload.get("source") or "") == "universal_entry"
                    and universal_lineage is None
                ):
                    raise RuntimeError("Universal Entry fill lost durable request lineage")
            if execution_rows and (binding is not None or universal_lineage is not None):
                position_idx = int(raw.get("positionIdx") or 0)
                first_execution_id = str(execution_rows[0][0])
                first_fill_ms = int(execution_rows[0][3] or fill_time_ms)
                position_id, trade_id = stable_cycle_ids(
                    entry_command_id=str(entry_id),
                    first_execution_id=first_execution_id,
                    symbol=str(symbol),
                    side=str(position_row[0]),
                    position_idx=position_idx,
                )
                exchange_order_ids = sorted({str(row[1]) for row in execution_rows})
                client_order_ids = sorted({str(row[2]) for row in execution_rows})
                execution_ids = [str(row[0]) for row in execution_rows]
                if binding is not None:
                    owner_bot = str(binding[2])
                    owner_strategy_id = str(binding[3])
                    owner_strategy_version = str(binding[4])
                    owner_signal_id = str(binding[1])
                    geometry_handoff_id = binding[0]
                    connection.execute(
                        """INSERT INTO runtime.position_ownership(
                            position_id,trade_id,bot_instance_id,strategy_id,strategy_version,
                            signal_id,entry_command_id,geometry_handoff_id,symbol,side,
                            actual_avg_fill,actual_qty,fill_at,exchange_order_ids,
                            client_order_ids,execution_ids,exchange_position_key,position_idx)
                            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                                   to_timestamp(%s/1000.0),%s,%s,%s,%s,%s)
                            ON CONFLICT(entry_command_id) DO UPDATE SET
                              actual_avg_fill=excluded.actual_avg_fill,
                              actual_qty=excluded.actual_qty,
                              exchange_order_ids=excluded.exchange_order_ids,
                              client_order_ids=excluded.client_order_ids,
                              execution_ids=excluded.execution_ids,
                              exchange_position_key=excluded.exchange_position_key,
                              position_idx=excluded.position_idx""",
                        (
                            position_id, trade_id, owner_bot, owner_strategy_id,
                            owner_strategy_version, owner_signal_id, entry_id,
                            geometry_handoff_id, symbol, position_row[0],
                            actual_entry, cycle.filled_qty, first_fill_ms,
                            json.dumps(exchange_order_ids),
                            json.dumps(client_order_ids),
                            json.dumps(execution_ids),
                            f"BYBIT:UNIFIED:LINEAR:USDT:{symbol}:{position_idx}",
                            position_idx,
                        ),
                    )
                else:
                    assert universal_lineage is not None
                    persist_universal_strategy_position(
                        connection,
                        lineage=universal_lineage,
                        position_id=position_id,
                        trade_id=trade_id,
                        entry_command_id=str(entry_id),
                        symbol=str(symbol),
                        side=str(position_row[0]),
                        actual_avg_fill=actual_entry,
                        actual_qty=cycle.filled_qty,
                        fill_at=datetime.fromtimestamp(first_fill_ms / 1000, tz=UTC),
                        exchange_order_ids=exchange_order_ids,
                        client_order_ids=client_order_ids,
                        execution_ids=execution_ids,
                        position_idx=position_idx,
                    )
            _f01_stamp_partial_cycle(connection, cycle)
            current_stop = Decimal(str(raw.get("stopLoss") or 0))
            if current_stop > 0 or Decimal(str(raw.get("trailingStop") or 0)) > 0:
                continue
            # Recovery is a child of the proven Entry command, not a new
            # legacy/unattributed command. Preserve its account/binding identity
            # so that only the exact private connector can consume it.
            protection_key=f"{TRADING_ACCOUNT_ID}:{entry_id}:{position_row[1]}:{position_row[2]}"
            init_id="auto-init-"+hashlib.sha256(protection_key.encode()).hexdigest()[:23]
            connection.execute(
                """INSERT INTO runtime.trade_commands(
                     command_id,command_type,symbol,payload_json,state,
                     requested_at_epoch_ms,strategy_execution_binding_id,
                     execution_leg,trading_account_id,identity_status)
                   SELECT %s,'initial_protection',%s,%s,'queued',%s,
                          c.strategy_execution_binding_id,c.execution_leg,
                          c.trading_account_id,c.identity_status
                     FROM runtime.trade_commands c
                    WHERE c.command_id=%s AND c.command_type='entry'
                      AND c.state='completed'
                      AND c.trading_account_id=%s
                      AND c.identity_status='PROVEN'
                   ON CONFLICT(command_id) DO NOTHING""",
                (
                    init_id,
                    symbol,
                    json.dumps({
                        "entry_command_id": entry_id,
                        "actual_entry": position_row[2],
                        "actual_size": position_row[1],
                        "initial_protection": initial_protection,
                    }),
                    int(time.time() * 1000),
                    entry_id,
                    TRADING_ACCOUNT_ID,
                ),
            )
        connection.commit()
        # V36: BE/trailing/close decisions belong to Exit. This worker only executes commands.
        row=connection.execute(
            """SELECT command_id,command_type,symbol,payload_json
                 FROM runtime.trade_commands
                WHERE state='queued'
                  AND (trading_account_id=%s AND identity_status='PROVEN')
                ORDER BY (left(command_id,4)='web-') DESC, requested_at_epoch_ms
                LIMIT 1""",
            (TRADING_ACCOUNT_ID,),
        ).fetchone()
        if not row:
            # SELECT polling starts an implicit transaction; close it before sleep.
            connection.commit()
            time.sleep(0.25)
            continue
        command_id=str(row[0])
        if str(row[1]) == "entry":
            ready, readiness_reason = entry_runtime_readiness(
                connection,
                command_id=command_id,
            )
            if not ready:
                connection.execute(
                    """UPDATE runtime.trade_commands
                       SET state='failed',finished_at_epoch_ms=%s,error=%s
                       WHERE command_id=%s AND state='queued'""",
                    (int(time.time()*1000), f"ENTRY_BLOCKED:{readiness_reason}", command_id),
                )
                finalize_failed_entry_command_reservation(
                    connection,
                    command_id=command_id,
                    reason=f"ENTRY_BLOCKED:{readiness_reason}",
                    mutation_ambiguous=False,
                )
                connection.commit()
                continue
        connection.execute(
            """UPDATE runtime.trade_commands
               SET state='running',started_at_epoch_ms=%s
               WHERE command_id=%s AND state='queued'""",
            (int(time.time() * 1000), command_id),
        )
        connection.commit()
        try:
            execute_command(connection, key, secret, row)
        except P90RealExitHandoffBlocked as exc:
            handle_p90_real_exit_handoff_block(connection, command_id, exc)
        except PreMutationSafetyBlock as exc:
            handle_pre_mutation_safety_block(connection, command_id, exc)
        except ExchangeMutationBarrier as exc:
            handle_exchange_mutation_barrier(
                connection, key, secret, command_id, exc
            )
        except Exception as exc:
            connection.rollback()
            reservation_state = finalize_failed_entry_command_reservation(
                connection,
                command_id=command_id,
                reason=_private_worker_safe_error(exc),
                mutation_ambiguous=False,
            )
            connection.execute(
                """UPDATE runtime.trade_commands
                   SET state='failed',finished_at_epoch_ms=%s,error=%s
                   WHERE command_id=%s AND state='running'""",
                (
                    int(time.time() * 1000),
                    _private_worker_safe_error(exc),
                    command_id,
                ),
            )
            connection.commit()
            if reservation_state == "RECONCILIATION_REQUIRED":
                handle_exchange_mutation_barrier(
                    connection,
                    key,
                    secret,
                    command_id,
                    ExchangeMutationBarrier(
                        f"post-ack Entry failure requires reconciliation: {exc}"
                    ),
                )


def command_loop(key: str, secret: str) -> None:
    """Keep the command worker alive and make an internal failure visible."""
    while running:
        try:
            atomic_status("command", {"state": "running", "heartbeat_epoch": int(time.time())})
            command_worker_loop(key, secret)
        except Exception as exc:
            atomic_status(
                "command",
                {
                    "state": "error",
                    "error": _private_worker_safe_error(exc),
                    "retry_in_seconds": 2,
                },
            )
            time.sleep(2)


def reconcile_position_ownership(
    connection: psycopg.Connection,
    position_list: list[dict[str, object]],
    now: int,
    order_history: list[dict[str, object]] | None = None,
    *,
    key: str | None = None,
    secret: str | None = None,
    verified_first_fill_position_id: str | None = None,
    account_generation_id: str | None = None,
    inventory_started_ms: int | None = None,
) -> None:
    """Reconcile durable ownership from exact Bybit position inventory and IDs."""
    global _f01_inventory_cache
    # A new reconciliation can follow an acknowledged mutation. Never reuse
    # the previous position version to classify its outcome or exact owner.
    with _f01_inventory_lock:
        _f01_inventory_cache = None
    current_positions = {
        (str(item.get("symbol") or ""), int(item.get("positionIdx") or 0)): item
        for item in position_list
        if Decimal(str(item.get("size") or 0)) > 0
    }
    rows = connection.execute(
        """SELECT position_id,trade_id,symbol,side,actual_avg_fill,actual_qty,
                  extract(epoch from fill_at)*1000,position_idx,entry_command_id,
                  entry_execution_request_id,exchange_position_key,
                  strategy_id,strategy_version,state,close_link_status
           FROM runtime.position_ownership
           WHERE (state IN ('OPEN','RECONCILIATION_REQUIRED')
                  OR close_link_status='UNRESOLVED_EXACT_LINK')
             AND (trading_account_id=%s AND identity_status='PROVEN')
           ORDER BY fill_at""",
        (TRADING_ACCOUNT_ID,),
    ).fetchall()
    latest_by_key = {
        (str(row[2]), int(row[7] or 0)): str(row[0]) for row in rows
    }
    for row in rows:
        position_id, trade_id, symbol, side = map(str, row[:4])
        position_idx = int(row[7] or 0)
        current = current_positions.get((symbol, position_idx))
        historical_external_flat = (
            len(row) >= 15
            and str(row[13]) == "CLOSED"
            and str(row[14]) == "UNRESOLVED_EXACT_LINK"
        )
        current_matches = (
            not historical_external_flat
            and current is not None
            and latest_by_key.get((symbol, position_idx)) == position_id
            and str(current.get("side") or "") == side
        )
        identity_unproven = False
        # The in-flight native Entry has already proved its exact signed fill
        # and protection before publishing this owner. Recovery must not add
        # history latency to that same command's <=5s first-fill Exit handoff.
        native_first_fill = (
            position_id == verified_first_fill_position_id
            and Decimal(str(current.get("size") or 0)) == Decimal(str(row[5]))
            and Decimal(str(current.get("avgPrice") or 0)) == Decimal(str(row[4]))
        ) if current is not None else False
        if (current_matches and not native_first_fill
                and key is not None and secret is not None):
            cycle = _f01_current_cycle(connection, str(row[8]), symbol, key, secret)
            if cycle is None or not _f01_position_matches(cycle, current):
                current_matches = False
                identity_unproven = True
            else:
                _f01_stamp_partial_cycle(connection, cycle)
        if current_matches:
            # A filled StrategyPosition is not initial-protection-confirmed
            # from a stopLoss field alone. Respect the immutable Entry-time
            # policy: require the TP surface only when that Strategy enabled it.
            # This snapshot marker is not the independent VERIFIED verdict;
            # Lifecycle Supervisor compares exact approved intent with a fresh
            # authenticated Exchange account GET separately.
            entry_command = connection.execute(
                """SELECT payload_json FROM runtime.trade_commands
                    WHERE command_id=%s AND command_type='entry'
                      AND state='completed' AND trading_account_id=%s
                      AND identity_status='PROVEN'""",
                (row[8], TRADING_ACCOUNT_ID),
            ).fetchone()
            initial_policy = None
            if entry_command is not None:
                try:
                    original = entry_command[0]
                    entry_payload = (
                        original if isinstance(original, dict)
                        else json.loads(str(original))
                    )
                    if isinstance(entry_payload, dict):
                        initial_policy = entry_payload.get("initial_protection")
                except (ValueError, TypeError):
                    # Missing/unparseable intent is NOT positive evidence.
                    pass
            protection_confirmed = initial_protection_surfaces_observed(
                initial_protection=initial_policy,
                position=current,
            )
            connection.execute(
                """UPDATE runtime.position_ownership
                   SET state='OPEN',
                       close_link_status='OPEN',
                       initial_protection_confirmed_at=
                           CASE
                             WHEN %s AND initial_protection_confirmed_at IS NULL
                             THEN to_timestamp(%s/1000.0)
                             ELSE initial_protection_confirmed_at
                           END,
                       initial_protection_evidence=
                           CASE
                             -- Reconciliation must preserve the signed
                             -- first-fill Bybit order and execution IDs.
                             WHEN strategy_version=%s
                               AND initial_protection_evidence->>'source'
                                 ='SIGNED_BYBIT_MARKET_FILL_AND_POSITION'
                             THEN initial_protection_evidence
                             WHEN %s
                             THEN %s::jsonb
                             ELSE initial_protection_evidence
                           END
                   WHERE position_id=%s""",
                (
                    protection_confirmed,
                    now,
                    "2.0-p90l90-real-main-sub-20261028",
                    protection_confirmed,
                    json.dumps(
                        {
                            "source": "BYBIT_POSITION_RECONCILIATION",
                            "symbol": symbol,
                            "position_idx": position_idx,
                            "stopLoss": current.get("stopLoss"),
                            "takeProfit": current.get("takeProfit"),
                            "observed_at_epoch_ms": now,
                        },
                        ensure_ascii=False,
                    ),
                    position_id,
                ),
            )
            continue
        fill_ms = int(row[6])
        next_fill = connection.execute(
            """SELECT extract(epoch from min(fill_at))*1000
               FROM runtime.position_ownership
               WHERE symbol=%s AND position_idx=%s
                 AND fill_at>to_timestamp(%s/1000.0)
                 AND (trading_account_id=%s AND identity_status='PROVEN')""",
            (symbol, position_idx, fill_ms, TRADING_ACCOUNT_ID),
        ).fetchone()[0]
        interval_sql = """SELECT exec_id,order_id,order_link_id,side,exec_qty,exec_price,
                                 exec_fee,exec_time_ms,payload_json
                          FROM runtime.executions
                          WHERE symbol=%s AND exec_time_ms>=%s
                            AND (trading_account_id=%s AND identity_status='PROVEN')"""
        interval_args: tuple[object, ...] = (symbol, fill_ms, TRADING_ACCOUNT_ID)
        if next_fill is not None:
            interval_sql += " AND exec_time_ms<%s"
            interval_args += (int(next_fill),)
        execution_rows = connection.execute(
            interval_sql + " ORDER BY exec_time_ms,exec_id", interval_args
        ).fetchall()
        executions = [
            {
                "exec_id": value[0], "order_id": value[1], "order_link_id": value[2],
                "side": value[3], "exec_qty": value[4], "exec_price": value[5],
                "exec_fee": value[6], "exec_time_ms": value[7], "payload_json": value[8],
            }
            for value in execution_rows
        ]
        close = resolve_exchange_position_close(
            side=side,
            actual_avg_fill=Decimal(str(row[4])),
            actual_qty=Decimal(str(row[5])),
            executions=executions,
        )
        if close.status != "EXACT" or close.exit_order_id is None:
            if historical_external_flat:
                # A later manual/new Exchange position at the same symbol/index
                # is a different physical cycle. Never resurrect or re-attribute
                # the already-flat historical StrategyPosition. It remains
                # CLOSED/accounting-pending until exact old close evidence is
                # eventually backfilled.
                continue
            if identity_unproven:
                # Keep the original Entry/filled quantity and protection facts.
                # Do not authorize Exit on a different current physical cycle.
                connection.execute(
                    """UPDATE runtime.position_ownership
                       SET state='RECONCILIATION_REQUIRED',
                           close_link_status='F01_CURRENT_CYCLE_UNPROVEN'
                       WHERE position_id=%s""", (position_id,),
                )
                continue
            complete_flat_observation = (
                current is None
                and account_generation_id is not None
                and inventory_started_ms is not None
                and fill_ms < inventory_started_ms
                and position_id != verified_first_fill_position_id
            )
            if complete_flat_observation:
                # Current complete Bybit inventory is authoritative for
                # physical exposure. The StrategyPosition is no longer OPEN,
                # even if historical close executions/fees are not yet locally
                # available (manual close / server downtime). Do not invent a
                # close time, price, fee, owner or PnL: accounting lineage
                # remains UNRESOLVED and can be upgraded by a later execution
                # backfill. This transition is in the same transaction as the
                # account generation COMPLETE publication.
                event_id = "PLE-" + hashlib.sha256(
                    f"{position_id}|EXTERNAL_FLAT_OBSERVED".encode()
                ).hexdigest()[:32]
                connection.execute(
                    """INSERT INTO runtime.position_lifecycle_events(
                        lifecycle_event_id,position_id,trade_id,event_type,
                        occurred_at,exact_ids,payload,provenance)
                       VALUES(%s,%s,%s,'EXTERNAL_FLAT_OBSERVED',
                              to_timestamp(%s/1000.0),%s,%s,%s)
                       ON CONFLICT(lifecycle_event_id) DO NOTHING""",
                    (
                        event_id,
                        position_id,
                        trade_id,
                        now,
                        json.dumps({
                            "account_generation_id": account_generation_id,
                            "trading_account_id": TRADING_ACCOUNT_ID,
                            "symbol": symbol,
                            "position_idx": position_idx,
                        }),
                        json.dumps({
                            "physical_exposure": "FLAT",
                            "close_accounting": "PENDING",
                            "close_time": None,
                            "exit_order_ids": [],
                            "exit_execution_ids": [],
                        }),
                        json.dumps({
                            "source": "complete_bybit_account_inventory",
                            "exchange_mutation": False,
                            "inventory_started_at_epoch_ms": inventory_started_ms,
                        }),
                    ),
                )
                connection.execute(
                    """UPDATE runtime.position_ownership
                       SET state='CLOSED',
                           close_link_status='UNRESOLVED_EXACT_LINK'
                       WHERE position_id=%s
                         AND state IN ('OPEN','RECONCILIATION_REQUIRED')""",
                    (position_id,),
                )
                release_position_capital_reservation(
                    connection,
                    position_id=position_id,
                    entry_execution_request_id=(
                        None if row[9] is None else str(row[9])
                    ),
                    reason="EXCHANGE_FLAT_OBSERVED_CLOSE_ACCOUNTING_PENDING",
                )
                continue

            # Race guard: a direct/synthetic call without a complete account
            # generation, or an inventory that started before a new confirmed
            # fill, cannot use absence as FLAT. Keep the last proven owner
            # fail-closed until a later complete generation or exact close.
            connection.execute(
                """UPDATE runtime.position_ownership
                   SET close_link_status='UNRESOLVED_EXACT_LINK'
                   WHERE position_id=%s""",
                (position_id,),
            )
            continue
        protection_rows = connection.execute(
            """SELECT protection_kind,initiator,exchange_order_ids,
                      stop_after,trailing_after,source_payload
               FROM runtime.protection_events WHERE position_id=%s
               ORDER BY occurred_at""",
            (position_id,),
        ).fetchall()
        protections = [
            {
                "protection_kind": value[0], "initiator": value[1],
                "exchange_order_ids": value[2], "stop_after": value[3],
                "trailing_after": value[4], "source_payload": value[5],
            }
            for value in protection_rows
        ]
        command_rows = connection.execute(
            """SELECT command_id,result_json FROM runtime.trade_commands
               WHERE command_type='close'
                 AND payload_json::jsonb->>'position_id'=%s
                 AND (trading_account_id=%s AND identity_status='PROVEN')""",
            (position_id, TRADING_ACCOUNT_ID),
        ).fetchall()
        commands = [
            {"command_id": value[0], "result_json": value[1]} for value in command_rows
        ]
        exit_rows = [
            value for value in executions if value["order_id"] in close.exit_order_ids
        ]
        history_by_id = {
            str(value.get("orderId") or ""): value for value in (order_history or [])
        }
        exit_body = history_by_id.get(close.exit_order_id) or (
            json.loads(str(exit_rows[0]["payload_json"] or "{}")) if exit_rows else {}
        )
        exit_owner, exit_mechanism, attribution_method = classify_exit(
            exit_order_id=close.exit_order_id,
            stop_order_type=str(exit_body.get("stopOrderType") or ""),
            create_type=str(exit_body.get("createType") or ""),
            protection_events=protections,
            close_commands=commands,
        )
        closed_ms = max(int(value["exec_time_ms"] or now) for value in exit_rows)
        entry_fee = connection.execute(
            """SELECT coalesce(sum(abs(exec_fee::numeric)),0)
               FROM runtime.executions
              WHERE order_link_id=%s
                AND (trading_account_id=%s AND identity_status='PROVEN')""",
            (str(row[8]), TRADING_ACCOUNT_ID),
        ).fetchone()[0]
        gross = close.gross_pnl or Decimal(0)
        exit_fee = close.exit_fee_actual or Decimal(0)
        net_without_funding = gross - Decimal(str(entry_fee)) - exit_fee
        trigger = number(exit_body.get("triggerPrice")) or None
        trigger_slippage = trigger_to_fill_slippage_pct(
            side, trigger, close.actual_exit_avg_fill or Decimal(0)
        )
        # Historical R1 has its own immutable 1% attribution. The new
        # owner-approved P90 REAL-v3 catastrophic stop is -10% of actual
        # average fill and must not be misreported as an R1 1% stop.
        p90_v3 = (
            len(row) >= 13
            and str(row[11]) in {
                "p90l90_legacy_main_ltc_inj", "p90l90_legacy_sub_dot_arb_apt"
            }
            and str(row[12]) == "2.0-p90l90-real-main-sub-20261028"
        )
        initial_stop = Decimal(str(row[4])) * (
            (Decimal("0.90") if side == "Buy" else Decimal("1.10"))
            if p90_v3
            else (Decimal("0.99") if side == "Buy" else Decimal("1.01"))
        )
        latest_stop = next(
            (Decimal(str(value["stop_after"])) for value in reversed(protections) if value["stop_after"] is not None),
            None,
        )
        attribution_id = "XAT-" + hashlib.sha256(
            f"{position_id}|{close.exit_order_id}".encode()
        ).hexdigest()[:32]
        evidence = {
            "exchange_position_key": str(row[10]),
            "close_resolution": close.reason,
            "attribution_method": attribution_method,
            "stop_order_type": exit_body.get("stopOrderType"),
            "create_type": exit_body.get("createType"),
            "funding": None,
        }
        connection.execute(
            """INSERT INTO runtime.position_exit_attribution(
                attribution_id,position_id,trade_id,closed_at,link_status,link_method,
                exit_owner,exit_mechanism,exit_order_id,exit_order_ids,
                exit_execution_ids,
                actual_avg_entry,intended_initial_hard_stop,
                actual_exchange_stop_before_exit,exchange_trigger_price,trigger_by,
                actual_exit_avg_fill,actual_exit_qty,entry_to_exit_price_move_pct,
                trigger_to_fill_slippage_pct,gross_pnl,entry_fee_actual,exit_fee_actual,
                funding,actual_net_without_funding,actual_net_pnl,
                economics_completeness,evidence)
                VALUES(%s,%s,%s,to_timestamp(%s/1000.0),'EXACT',%s,%s,%s,%s,%s,%s,
                       %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,%s,NULL,
                       'PARTIAL_NO_FUNDING',%s)
                ON CONFLICT(position_id) DO NOTHING""",
            (
                attribution_id, position_id, trade_id, closed_ms, close.link_method,
                exit_owner, exit_mechanism, close.exit_order_id,
                json.dumps(close.exit_order_ids), json.dumps(close.exit_execution_ids),
                row[4], initial_stop, latest_stop,
                trigger, exit_body.get("triggerBy"), close.actual_exit_avg_fill,
                close.actual_exit_qty, close.entry_to_exit_move_pct, trigger_slippage,
                gross, entry_fee, exit_fee, net_without_funding,
                json.dumps(evidence, ensure_ascii=False),
            ),
        )
        event_id = "PLE-" + hashlib.sha256(
            f"{position_id}|CLOSED|{close.exit_order_id}".encode()
        ).hexdigest()[:32]
        connection.execute(
            """INSERT INTO runtime.position_lifecycle_events(
                lifecycle_event_id,position_id,trade_id,event_type,occurred_at,
                exact_ids,payload,provenance)
                VALUES(%s,%s,%s,'CLOSED',to_timestamp(%s/1000.0),%s,%s,%s)
                ON CONFLICT(lifecycle_event_id) DO NOTHING""",
            (
                event_id, position_id, trade_id, closed_ms,
                json.dumps({"exit_order_id": close.exit_order_id,
                            "exit_order_ids": close.exit_order_ids,
                            "exit_execution_ids": close.exit_execution_ids}),
                json.dumps({"exit_owner": exit_owner, "exit_mechanism": exit_mechanism}),
                json.dumps({"source": "fresh_bybit_reconciliation",
                            "link_method": close.link_method}),
            ),
        )
        connection.execute(
            """UPDATE runtime.position_ownership
               SET state='CLOSED',closed_at=to_timestamp(%s/1000.0),
                   exit_order_id=%s,exit_order_ids=%s,exit_execution_ids=%s,
                   close_link_status='EXACT'
               WHERE position_id=%s""",
            (closed_ms, close.exit_order_id, json.dumps(close.exit_order_ids),
             json.dumps(close.exit_execution_ids), position_id),
        )
        release_position_capital_reservation(
            connection,
            position_id=position_id,
            entry_execution_request_id=None if row[9] is None else str(row[9]),
        )


def _exchange_execution_evidence(row: tuple[object, ...]) -> dict[str, object]:
    """Normalized locally persisted Bybit execution (read-only evidence)."""
    raw = row[8]
    try:
        body = raw if isinstance(raw, dict) else json.loads(str(raw or "{}"))
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    body.update({
        "execId": str(row[0]),
        "orderId": str(row[1]),
        "orderLinkId": str(row[2] or ""),
        "symbol": str(row[3]),
        "side": str(row[4]),
        "execQty": str(row[5]),
        "execPrice": str(row[6]),
        "execFee": str(row[7]),
        "execTime": int(row[9]),
    })
    return body


def reconcile_orphan_closed_entry_cycles(
    connection: psycopg.Connection, *, generation_id: str, now_ms: int
) -> int:
    """Resolve exact historical closed fills without inventing a StrategyPosition.

    Scope is the configured Bybit account; all other connectors require their
    own exact inventory + execution evidence provider before this can apply.
    Idempotence is anchored on reservation_id and execId; no Exchange POST.
    """
    candidates = connection.execute(
        """SELECT c.reservation_id,c.account_ref,c.strategy_attempt_id,
                  c.exchange_commitment_ref,s.exchange_position_slot_claim_id,
                  s.symbol,s.direction,s.position_idx,s.claim_state,
                  h.payload_json,h.order_link_id
             FROM runtime.capital_reservations c
             JOIN runtime.exchange_position_slot_claims s
               ON s.capital_reservation_id=c.reservation_id
              AND s.account_ref=c.account_ref
             JOIN runtime.exchange_order_history h
               ON h.order_id=c.exchange_commitment_ref
              AND h.symbol=s.symbol
            WHERE c.account_ref=%s
              AND (c.trading_account_id=%s AND c.identity_status='PROVEN')
              AND (s.trading_account_id=%s AND s.identity_status='PROVEN')
              AND (h.trading_account_id=%s AND h.identity_status='PROVEN')
              AND c.state='RECONCILIATION_REQUIRED'
              AND c.strategy_position_id IS NULL
              AND s.claim_state='RECONCILIATION_REQUIRED'
              AND h.order_status='Filled'
            FOR UPDATE OF c,s""",
        (ACCOUNT_REF, TRADING_ACCOUNT_ID, TRADING_ACCOUNT_ID, TRADING_ACCOUNT_ID),
    ).fetchall()
    recovered = 0
    for (
        reservation_id, account_ref, attempt_id, entry_order_id, slot_id,
        symbol, direction, position_idx, slot_state, raw_order, entry_command_id,
    ) in candidates:
        if str(direction) not in {"LONG", "SHORT"}:
            continue
        expected_side = "Buy" if str(direction) == "LONG" else "Sell"
        order = raw_order if isinstance(raw_order, dict) else json.loads(str(raw_order))
        if (
            not isinstance(order, dict)
            or str(order.get("orderId") or "") != str(entry_order_id)
            or str(order.get("side") or "") != expected_side
        ):
            continue
        # A separately bound StrategyPosition is owned by normal reconciliation.
        if connection.execute(
            """SELECT 1 FROM runtime.position_ownership
               WHERE entry_command_id=%s
                 AND (trading_account_id=%s AND identity_status='PROVEN')
               LIMIT 1""",
            (str(entry_command_id), TRADING_ACCOUNT_ID),
        ).fetchone():
            continue
        entry_rows = connection.execute(
            """SELECT exec_id,order_id,order_link_id,symbol,side,
                      exec_qty,exec_price,exec_fee,payload_json,exec_time_ms
               FROM runtime.executions WHERE order_id=%s
                 AND (trading_account_id=%s AND identity_status='PROVEN')
               ORDER BY exec_time_ms,exec_id""",
            (str(entry_order_id), TRADING_ACCOUNT_ID),
        ).fetchall()
        if not entry_rows:
            continue
        entry_evidence = [_exchange_execution_evidence(tuple(row)) for row in entry_rows]
        started_ms = min(int(item["execTime"]) for item in entry_evidence)
        # Bybit default execution history is bounded. Do not claim proof for
        # ancient entries beyond the supported current exchange query range.
        if now_ms - started_ms > 6 * 24 * 3600 * 1000 or started_ms > now_ms:
            continue
        all_rows = connection.execute(
            """SELECT exec_id,order_id,order_link_id,symbol,side,
                      exec_qty,exec_price,exec_fee,payload_json,exec_time_ms
               FROM runtime.executions
               WHERE symbol=%s AND exec_time_ms >= %s
                 AND (trading_account_id=%s AND identity_status='PROVEN')
               ORDER BY exec_time_ms,exec_id""",
            (str(symbol), started_ms, TRADING_ACCOUNT_ID),
        ).fetchall()
        all_evidence = [_exchange_execution_evidence(tuple(row)) for row in all_rows]
        last_entry_ms = max(int(item["execTime"]) for item in entry_evidence)
        if any(
            int(item["execTime"]) <= last_entry_ms
            and str(item["orderId"]) != str(entry_order_id)
            and str(item.get("execType") or "Trade") == "Trade"
            for item in all_evidence
        ):
            continue
        orders = connection.execute(
            """SELECT order_id,payload_json FROM runtime.exchange_order_history
               WHERE symbol=%s AND updated_at_epoch_ms >= %s
                 AND (trading_account_id=%s AND identity_status='PROVEN')""",
            (str(symbol), started_ms, TRADING_ACCOUNT_ID),
        ).fetchall()
        terminal: dict[str, dict[str, object]] = {}
        for order_key, body in orders:
            if isinstance(body, dict):
                terminal[str(order_key)] = body
            else:
                try:
                    parsed = json.loads(str(body))
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    terminal[str(order_key)] = parsed
        proof = prove_orphan_closed_cycle(
            entry_order=order,
            entry_executions=entry_evidence,
            subsequent_executions=all_evidence,
            terminal_orders=terminal,
        )
        if proof is None or proof.symbol != str(symbol):
            continue
        evidence = {
            "source": "EXACT_BYBIT_EXECUTION_HISTORY",
            "generation_id": generation_id,
            "entry_order_id": proof.entry_order_id,
            "entry_execution_ids": proof.entry_execution_ids,
            "exit_order_ids": proof.exit_order_ids,
            "exit_execution_ids": proof.exit_execution_ids,
            "closed_at_epoch_ms": proof.closed_ms,
            "account_ref": str(account_ref),
            "position_idx": int(position_idx),
            "funding": None,
        }
        cursor = connection.execute(
            """INSERT INTO runtime.recovered_closed_entry_cycles(
                 reservation_id,account_ref,strategy_attempt_id,symbol,side,
                 entry_order_id,entry_execution_ids,exit_order_ids,
                 exit_execution_ids,actual_qty,entry_vwap,exit_vwap,
                 entry_fee_actual,exit_fee_actual,gross_pnl,net_without_funding,
                 evidence)
               VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,
                      %s,%s,%s,%s,%s,%s,%s,%s::jsonb)
               ON CONFLICT(reservation_id) DO NOTHING""",
            (
                str(reservation_id),str(account_ref),str(attempt_id),
                proof.symbol,proof.side,proof.entry_order_id,
                json.dumps(proof.entry_execution_ids),
                json.dumps(proof.exit_order_ids),
                json.dumps(proof.exit_execution_ids),
                proof.quantity,proof.entry_vwap,proof.exit_vwap,
                proof.entry_fee,proof.exit_fee,proof.gross_pnl,
                proof.net_without_funding,json.dumps(evidence),
            ),
        )
        if cursor.rowcount != 1:
            continue
        update = connection.execute(
            """UPDATE runtime.capital_reservations
                 SET state='RELEASED',state_reason='EXACT_CLOSED_EXCHANGE_RECOVERY',
                     updated_at=clock_timestamp()
               WHERE reservation_id=%s AND state='RECONCILIATION_REQUIRED'
                 AND strategy_position_id IS NULL""",
            (str(reservation_id),),
        )
        if update.rowcount != 1:
            raise RuntimeError("orphan recovered reservation transition race")
        update = connection.execute(
            """UPDATE runtime.exchange_position_slot_claims
                 SET claim_state='RELEASED',released_at=clock_timestamp(),
                     updated_at=clock_timestamp(),
                     release_reason='EXACT_CLOSED_EXCHANGE_RECOVERY'
               WHERE exchange_position_slot_claim_id=%s
                 AND capital_reservation_id=%s
                 AND claim_state='RECONCILIATION_REQUIRED'""",
            (str(slot_id),str(reservation_id)),
        )
        if update.rowcount != 1:
            raise RuntimeError("orphan recovered slot transition race")
        connection.execute(
            """UPDATE runtime.lifecycle_faults
                  SET state='RESOLVED',resolved_at=clock_timestamp(),
                      payload=payload || jsonb_build_object(
                        'last_resolution_reason',
                        'EXACT_CLOSED_EXCHANGE_RECOVERY',
                        'last_resolved_by','lifecycle_reconciliation',
                        'recovery_reservation_id',%s::text,
                        'recovery_generation_id',%s::text)
                WHERE fault_code='ENTRY_EXECUTION_AMBIGUOUS'
                  AND state='OPEN'
                  AND exact_ids->>'reservation_id'=%s""",
            (str(reservation_id),generation_id,str(reservation_id)),
        )
        recovered += 1
    return recovered


def collect_position_mode_states(
    connection: psycopg.Connection,
    key: str,
    secret: str,
    now_ms: int,
    *,
    force_refresh: bool = False,
) -> list[dict[str, object]]:
    """GET-only per-symbol mode observations for active Strategy universes."""
    with connection.transaction():
        rows = connection.execute(
            """SELECT DISTINCT jsonb_array_elements_text(ep.plan_json->'symbols') AS symbol
                 FROM strategy_entry.strategy_activations a
                 JOIN strategy_entry.entry_plans ep
                   ON ep.strategy_id=a.strategy_id
                  AND ep.strategy_version=a.strategy_version
                  AND ep.strategy_config_fingerprint=a.strategy_config_fingerprint
                 JOIN strategy_entry.strategy_execution_bindings b
                   ON b.strategy_activation_id=a.activation_id
                  AND b.trading_account_id=%s
                  AND b.binding_state='ACTIVE'
                  AND b.effective_from<=clock_timestamp()
                  AND (b.effective_to IS NULL OR b.effective_to>clock_timestamp())
                WHERE a.enabled=true
                ORDER BY symbol""",
            (TRADING_ACCOUNT_ID,),
        ).fetchall()
    symbols = [str(row[0]) for row in rows if str(row[0]).strip()]
    if not symbols:
        return []
    refresh_seconds = int(os.environ.get("CRIPTA_POSITION_MODE_REFRESH_SECONDS", "30") or 30)
    observed_at = datetime.fromtimestamp(now_ms / 1000, tz=UTC)
    if refresh_seconds > 0 and not force_refresh:
        cutoff = observed_at - timedelta(seconds=refresh_seconds)
        with connection.transaction():
            recent = {
                str(row[0])
                for row in connection.execute(
                    """SELECT instrument
                         FROM runtime.position_mode_states
                        WHERE account_ref='BYBIT:UNIFIED'
                          AND trading_account_id=%s
                          AND identity_status='PROVEN'
                          AND product_category='LINEAR'
                          AND observed_at >= %s
                          AND instrument = ANY(%s)
                        GROUP BY instrument""",
                    (TRADING_ACCOUNT_ID, cutoff, symbols),
                ).fetchall()
            }
        if recent == set(symbols):
            return []
        if not force_refresh:
            # Periodic account reconciliation must stay cheap. Refresh at most
            # one stale mode proof per cycle; 90s validity lets the five R1
            # symbols stay staggered without blocking the critical account read.
            symbols = [symbol for symbol in symbols if symbol not in recent][:1]
    freshness_seconds = int(os.environ.get("CRIPTA_POSITION_MODE_FRESHNESS_SECONDS", "0") or 0)
    result: list[dict[str, object]] = []
    for symbol in symbols:
        body, _ = api_get(
            "/v5/position/list",
            {"category": "linear", "symbol": symbol},
            key,
            secret,
        )
        if int(body.get("retCode", -1)) != 0:
            raise ExchangeReadUnavailable(
                f"position-mode probe rejected for {symbol}: "
                f"retCode={body.get('retCode')} retMsg={body.get('retMsg')}"
            )
        items = (body.get("result") or {}).get("list") or []
        indexes = sorted({int(item.get("positionIdx", -1)) for item in items})
        if indexes and set(indexes).issubset({0}):
            mode = "ONE_WAY"
            position_idx: int | None = 0
        elif set(indexes).intersection({1, 2}):
            mode = "HEDGE"
            position_idx = None
        else:
            mode = "UNKNOWN"
            position_idx = None
        instrument_id = bybit_instrument_id("linear", symbol)
        state_ref = "pmode-" + hashlib.sha256(
            f"BYBIT|{TRADING_ACCOUNT_ID}|{ACCOUNT_CONNECTOR_ID}|BYBIT:UNIFIED|"
            f"LINEAR|{instrument_id}|{mode}|{indexes}|{now_ms}".encode()
        ).hexdigest()[:32]
        result.append(
            {
                "position_mode_state_ref": state_ref,
                "exchange": "BYBIT",
                "account_ref": "BYBIT:UNIFIED",
                "product_category": "LINEAR",
                "instrument": symbol,
                "instrument_id": instrument_id,
                "position_mode": mode,
                "position_idx": position_idx,
                "observed_at": observed_at,
                "received_at": datetime.now(UTC),
                "fresh_until": observed_at
                + timedelta(seconds=max(0, freshness_seconds)),
                "provenance": {
                    "source": "BYBIT_PRIVATE_REST_POSITION_LIST",
                    "position_indexes": indexes,
                    "freshness_seconds": freshness_seconds,
                },
            }
        )
    return result


def persist_position_mode_states(
    connection: psycopg.Connection,
    states: list[dict[str, object]],
) -> None:
    for item in states:
        connection.execute(
            """INSERT INTO runtime.position_mode_states(
                   position_mode_state_ref,exchange,account_ref,trading_account_id,
                   account_connector_id,identity_status,product_category,instrument,
                   instrument_id,position_mode,position_idx,observed_at,received_at,
                   fresh_until,provenance
               ) VALUES(%s,%s,%s,%s,%s,'PROVEN',%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
               ON CONFLICT(position_mode_state_ref) DO NOTHING""",
            (
                item["position_mode_state_ref"],
                item["exchange"],
                item["account_ref"],
                TRADING_ACCOUNT_ID,
                ACCOUNT_CONNECTOR_ID,
                item["product_category"],
                item["instrument"],
                item["instrument_id"],
                item["position_mode"],
                item["position_idx"],
                item["observed_at"],
                item["received_at"],
                item["fresh_until"],
                json.dumps(item["provenance"], ensure_ascii=False),
            ),
        )


def _account_generation_id(started_ms: int, reason: str) -> str:
    return "acctgen-" + hashlib.sha256(
        f"{BOT_INSTANCE_ID}|{PROCESS_STARTED_AT_MS}|{started_ms}|{reason}".encode()
    ).hexdigest()[:32]


def _begin_account_state_generation(
    connection: psycopg.Connection,
    *,
    generation_id: str,
    started_ms: int,
    reason: str,
) -> None:
    with connection.transaction():
        connection.execute(
            """INSERT INTO runtime.account_state_generations(
                   generation_id,account_ref,trading_account_id,account_connector_id,
                   identity_status,reason,state,started_at,position_mode_refs,
                   error,created_at,updated_at)
               VALUES(%s,%s,%s,%s,'PROVEN',%s,'COLLECTING',
                      to_timestamp(%s / 1000.0),'{}'::jsonb,
                      '',clock_timestamp(),clock_timestamp())""",
            (
                generation_id,
                ACCOUNT_REF,
                TRADING_ACCOUNT_ID,
                ACCOUNT_CONNECTOR_ID,
                reason,
                started_ms,
            ),
        )


def _complete_exchange_inventory(
    endpoint: str,
    base_params: dict[str, str],
    key: str,
    secret: str,
    *,
    max_pages: int = 100,
) -> list[dict[str, object]]:
    """Collect every authenticated Exchange page; never treat truncation as flat."""
    all_items: list[dict[str, object]] = []
    seen_cursors: set[str] = set()
    cursor = ""
    page = 0

    def refused(code: str, message: str) -> ExchangeReadUnavailable:
        _private_read_emit(
            "BYBIT_INVENTORY_REFUSED",
            endpoint=endpoint if re.fullmatch(r"/v5/[a-z0-9/-]{1,100}", endpoint)
            else "UNRECOGNIZED", page=page, code=code,
        )
        return ExchangeReadUnavailable(message)

    for page in range(1, max_pages + 1):
        params = dict(base_params)
        if cursor:
            params["cursor"] = cursor
        token = _READ_TRACE_PAGE.set(page)
        try:
            payload, _ = api_get(endpoint, params, key, secret)
        finally:
            _READ_TRACE_PAGE.reset(token)
        if int(payload.get("retCode", -1)) != 0:
            raise refused(
                "EXCHANGE_REJECTED",
                f"{endpoint} rejected: retCode={payload.get('retCode')} "
                f"retMsg={payload.get('retMsg')}",
            )
        result = payload.get("result") or {}
        if not isinstance(result, dict):
            raise refused("INVALID_RESULT", f"{endpoint} invalid result payload")
        items = result.get("list")
        if not isinstance(items, list):
            raise refused("MISSING_LIST", f"{endpoint} missing inventory list")
        if any(not isinstance(item, dict) for item in items):
            raise refused("INVALID_ROW", f"{endpoint} invalid inventory item")
        all_items.extend(items)
        next_cursor = str(result.get("nextPageCursor") or "")
        if not next_cursor:
            return all_items
        if next_cursor == cursor or next_cursor in seen_cursors:
            raise refused("REPEATED_CURSOR", f"{endpoint} repeated pagination cursor")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    raise refused("PAGE_LIMIT_EXCEEDED", f"{endpoint} inventory exceeded {max_pages} pages")


def _signed_account_mode_proof(key: str, secret: str) -> dict[str, object]:
    """Return only safe account-mode facts from signed /v5/account/info."""
    observed_ms = int(time.time() * 1000)
    try:
        payload, _ = api_get("/v5/account/info", {}, key, secret)
    except Exception:
        return {
            "status": "UNAVAILABLE",
            "observed_at_epoch_ms": observed_ms,
        }
    try:
        ret_code = int(payload.get("retCode", -1))
    except (TypeError, ValueError):
        return {
            "status": "INVALID",
            "observed_at_epoch_ms": observed_ms,
        }
    result = payload.get("result")
    if ret_code != 0:
        return {
            "status": "REJECTED",
            "observed_at_epoch_ms": observed_ms,
        }
    if not isinstance(result, dict):
        return {
            "status": "INVALID",
            "observed_at_epoch_ms": observed_ms,
        }
    return {
        "status": "PASS",
        "observed_at_epoch_ms": observed_ms,
        "margin_mode": str(result.get("marginMode") or ""),
        "unified_margin_status": str(result.get("unifiedMarginStatus") or ""),
    }


def _require_inventory_not_overtaken_by_fill(
    connection: psycopg.Connection, *, started_ms: int,
) -> None:
    """Called under the account lock, BEFORE publishing a REST generation.

    REST inventory was collected outside that lock. A subsequently committed
    first fill invalidates the whole older generation, not just its ownership
    projection. Otherwise hot positions and the COMPLETE admission evidence
    could contradict the durable first-fill owner.
    """
    newer = connection.execute(
        """SELECT position_id FROM runtime.position_ownership
             WHERE trading_account_id=%s AND identity_status='PROVEN'
               AND created_at >= to_timestamp(%s/1000.0)
             LIMIT 1""",
        (TRADING_ACCOUNT_ID, started_ms),
    ).fetchone()
    if newer is not None:
        raise ExchangeReadUnavailable("ACCOUNT_INVENTORY_OVERTAKEN_BY_CONFIRMED_FILL")


@_private_read_operation("RECONCILE")
def reconcile(
    connection: psycopg.Connection, key: str, secret: str, reason: str,
    *, verified_first_fill_position_id: str | None = None,
) -> tuple[int, int]:
    started = int(time.time() * 1000)
    generation_id = _account_generation_id(started, reason)
    _READ_TRACE_GENERATION.set(generation_id)
    _begin_account_state_generation(
        connection,
        generation_id=generation_id,
        started_ms=started,
        reason=reason,
    )
    try:
        # Inventory first, exact position-mode proofs next, wallet last. The
        # generation is admitted only as one COMPLETE unit; component ages are
        # never compared independently for real Entry.
        position_rows = _complete_exchange_inventory(
            "/v5/position/list",
            {"category": "linear", "settleCoin": "USDT", "limit": "200"},
            key, secret,
        )
        order_list = _complete_exchange_inventory(
            "/v5/order/realtime",
            {"category": "linear", "settleCoin": "USDT", "openOnly": "0", "limit": "50"},
            key, secret,
        )

        position_list = [
            p for p in position_rows
            if float(p.get("size") or 0) != 0
        ]
        active_order_list = [
            item
            for item in order_list
            if str(item.get("orderStatus") or "") in {"New", "PartiallyFilled", "Untriggered"}
            and str(item.get("reduceOnly") or "false").lower() != "true"
            and str(item.get("closeOnTrigger") or "false").lower() != "true"
        ]

        mode_observed_ms = int(time.time() * 1000)
        position_mode_states = collect_position_mode_states(
            connection,
            key,
            secret,
            mode_observed_ms,
            force_refresh=True,
        )

        fetch_history = reason != "periodic"
        if not fetch_history:
            current_keys = {
                (str(item.get("symbol") or ""), int(item.get("positionIdx") or 0))
                for item in position_list
            }
            with connection.transaction():
                owned_keys = {
                    (str(row[0]), int(row[1] or 0))
                    for row in connection.execute(
                        """SELECT symbol,position_idx FROM runtime.position_ownership
                           WHERE state='OPEN' AND close_link_status='OPEN'
                             AND (trading_account_id=%s AND identity_status='PROVEN')""",
                        (TRADING_ACCOUNT_ID,),
                    ).fetchall()
                }
            missing_owned_position = bool(owned_keys - current_keys)
            fetch_history = missing_owned_position

        order_history: list[dict[str, object]] = []
        if fetch_history:
            order_history = _complete_exchange_inventory(
                "/v5/order/history",
                {"category": "linear", "settleCoin": "USDT", "limit": "200"},
                key, secret,
            )

        wallet, _ = api_get(
            "/v5/account/wallet-balance",
            {"accountType": "UNIFIED"},
            key,
            secret,
        )
        if int(wallet.get("retCode", -1)) != 0:
            raise ExchangeReadUnavailable(
                "reconciliation read rejected: "
                f"wallet:retCode={wallet.get('retCode')} retMsg={wallet.get('retMsg')}"
            )
        account = ((wallet.get("result") or {}).get("list") or [{}])[0]
        if str(account.get("accountType") or "") != "UNIFIED":
            raise ExchangeReadUnavailable("reconciliation wallet accountType is not UNIFIED")
        account_snapshot = dict(account)
        account_snapshot[SIGNED_ACCOUNT_MODE_PROOF_KEY] = _signed_account_mode_proof(
            key, secret
        )

        now = int(time.time() * 1000)
        mode_refs = {
            str(item["instrument"]): str(item["position_mode_state_ref"])
            for item in position_mode_states
        }
        available = account_available_usdt(account)
        with connection.transaction():
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (TRADING_ACCOUNT_ID,),
            )
            _require_inventory_not_overtaken_by_fill(connection, started_ms=started)
            connection.execute(
                """DELETE FROM runtime.hot_positions
                    WHERE trading_account_id=%s
                      AND identity_status='PROVEN'""",
                (TRADING_ACCOUNT_ID,),
            )
            connection.execute(
                """DELETE FROM runtime.hot_orders
                    WHERE trading_account_id=%s
                      AND identity_status='PROVEN'""",
                (TRADING_ACCOUNT_ID,),
            )
            for p in position_list:
                upsert_position(connection, p, now)
            for o in order_list:
                upsert_order(connection, o, now)
            persist_position_mode_states(connection, position_mode_states)
            for item in order_history:
                upsert_exchange_order_history(connection, item, now)
            upsert_wallet(connection, account, now)
            reconcile_position_ownership(
                connection,
                position_list,
                now,
                order_history,
                key=key,
                secret=secret,
                verified_first_fill_position_id=verified_first_fill_position_id,
                account_generation_id=generation_id,
                inventory_started_ms=started,
            )
            reconcile_orphan_closed_entry_cycles(
                connection, generation_id=generation_id, now_ms=now
            )
            connection.execute(
                """UPDATE runtime.account_state_generations
                      SET state='COMPLETE',
                          completed_at=clock_timestamp(),
                          account_type=%s,
                          total_equity=%s,
                          wallet_balance=%s,
                          available_balance=%s,
                          positions_count=%s,
                          active_orders_count=%s,
                          position_mode_refs=%s::jsonb,
                          wallet_payload=%s::jsonb,
                          error='',
                          updated_at=clock_timestamp()
                    WHERE generation_id=%s AND state='COLLECTING'""",
                (
                    str(account.get("accountType") or ""),
                    str(account.get("totalEquity") or "0"),
                    str(account.get("totalWalletBalance") or "0"),
                    str(available),
                    len(position_list),
                    len(active_order_list),
                    json.dumps(mode_refs, ensure_ascii=False),
                    json.dumps(account_snapshot, ensure_ascii=False),
                    generation_id,
                ),
            )
            connection.execute(
                """INSERT INTO runtime.reconciliation_runs(
                    started_at_epoch_ms,finished_at_epoch_ms,reason,ok,positions,orders,error,
                    trading_account_id,account_connector_id,identity_status)
                    VALUES(%s,%s,%s,1,%s,%s,'',%s,%s,'PROVEN')""",
                (
                    started,
                    now,
                    reason,
                    len(position_list),
                    len(order_list),
                    TRADING_ACCOUNT_ID,
                    ACCOUNT_CONNECTOR_ID,
                ),
            )
        return len(position_list), len(order_list)
    except Exception as exc:
        connection.rollback()
        finished = int(time.time() * 1000)
        with connection.transaction():
            # Serialize failed terminalization with admission and COMPLETE
            # under the *same exact account* lock, never global account_ref.
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (TRADING_ACCOUNT_ID,),
            )
            connection.execute(
                """UPDATE runtime.account_state_generations
                      SET state='FAILED',completed_at=clock_timestamp(),
                          error=%s,updated_at=clock_timestamp()
                    WHERE generation_id=%s AND state='COLLECTING'""",
                (_private_worker_safe_error(exc), generation_id),
            )
            connection.execute(
                """INSERT INTO runtime.reconciliation_runs(
                    started_at_epoch_ms,finished_at_epoch_ms,reason,ok,positions,orders,error,
                    trading_account_id,account_connector_id,identity_status)
                    VALUES(%s,%s,%s,0,0,0,%s,%s,%s,'PROVEN')""",
                (
                    started,
                    finished,
                    reason,
                    _private_worker_safe_error(exc),
                    TRADING_ACCOUNT_ID,
                    ACCOUNT_CONNECTOR_ID,
                ),
            )
        if isinstance(exc, ExchangeReadUnavailable):
            raise
        if isinstance(
            exc,
            (TimeoutError, urllib.error.URLError, OSError, ValueError),
        ):
            raise ExchangeReadUnavailable(
                f"reconciliation read unavailable: {type(exc).__name__}:{exc}"
            ) from exc
        raise


def upsert_exchange_order_history(
    connection: psycopg.Connection, item: dict[str, object], now: int
) -> None:
    connection.execute(
        """INSERT INTO runtime.exchange_order_history(
            order_id,order_link_id,symbol,side,order_status,updated_at_epoch_ms,
            payload_json,refreshed_at_epoch_ms,
            trading_account_id,account_connector_id,identity_status)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'PROVEN')
            ON CONFLICT(trading_account_id,order_id) DO UPDATE SET
              order_link_id=excluded.order_link_id,symbol=excluded.symbol,
              side=excluded.side,order_status=excluded.order_status,
              updated_at_epoch_ms=excluded.updated_at_epoch_ms,
              payload_json=excluded.payload_json,
              refreshed_at_epoch_ms=excluded.refreshed_at_epoch_ms,
              trading_account_id=excluded.trading_account_id,
              account_connector_id=excluded.account_connector_id,
              identity_status='PROVEN'""",
        (
            str(item.get("orderId") or ""),
            str(item.get("orderLinkId") or ""),
            str(item.get("symbol") or ""),
            str(item.get("side") or ""),
            str(item.get("orderStatus") or ""),
            int(item.get("updatedTime") or 0),
            json.dumps(item, ensure_ascii=False),
            now,
            TRADING_ACCOUNT_ID,
            ACCOUNT_CONNECTOR_ID,
        ),
    )


def _db_json_object(raw: object | None) -> dict[str, object]:
    """Psycopg decodes jsonb to dict, while legacy text may arrive as JSON."""
    if raw is None:
        return {}
    value = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    if not isinstance(value, dict):
        raise RuntimeError("PRIVATE_POSITION_PAYLOAD_NOT_OBJECT")
    return dict(value)


def upsert_position(connection: psycopg.Connection, item: dict[str, object], now: int) -> None:
    existing = connection.execute(
        """SELECT payload_json FROM runtime.hot_positions
            WHERE symbol=%s AND position_idx=%s
              AND (trading_account_id=%s AND identity_status='PROVEN')""",
        (
            item.get("symbol", ""),
            int(item.get("positionIdx") or 0),
            TRADING_ACCOUNT_ID,
        ),
    ).fetchone()
    merged = _db_json_object(existing[0] if existing else None)
    merged.update(item)
    connection.execute("""INSERT INTO runtime.hot_positions(
        symbol,position_idx,side,size,entry_price,leverage,
        exchange_updated_ms,refreshed_at_epoch_ms,payload_json,
        trading_account_id,account_connector_id,identity_status)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'PROVEN')
        ON CONFLICT(trading_account_id,symbol,position_idx) DO UPDATE SET
        side=excluded.side,size=excluded.size,entry_price=excluded.entry_price,
        leverage=excluded.leverage,exchange_updated_ms=excluded.exchange_updated_ms,
        refreshed_at_epoch_ms=excluded.refreshed_at_epoch_ms,
        payload_json=excluded.payload_json,
        trading_account_id=excluded.trading_account_id,
        account_connector_id=excluded.account_connector_id,
        identity_status='PROVEN'""",
        (merged.get("symbol", ""), int(merged.get("positionIdx") or 0), merged.get("side", ""), merged.get("size", "0"),
         merged.get("entryPrice") or merged.get("avgPrice") or "", merged.get("leverage", ""), int(merged.get("updatedTime") or 0), now,
         json.dumps(merged, ensure_ascii=False), TRADING_ACCOUNT_ID, ACCOUNT_CONNECTOR_ID))


def upsert_order(connection: psycopg.Connection, item: dict[str, object], now: int) -> None:
    connection.execute("""INSERT INTO runtime.hot_orders(
        order_id,order_link_id,symbol,side,order_status,qty,price,
        leaves_qty,exchange_updated_ms,refreshed_at_epoch_ms,payload_json,
        trading_account_id,account_connector_id,identity_status)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'PROVEN')
        ON CONFLICT(trading_account_id,order_id) DO UPDATE SET
        order_link_id=excluded.order_link_id,symbol=excluded.symbol,side=excluded.side,
        order_status=excluded.order_status,qty=excluded.qty,price=excluded.price,
        leaves_qty=excluded.leaves_qty,exchange_updated_ms=excluded.exchange_updated_ms,
        refreshed_at_epoch_ms=excluded.refreshed_at_epoch_ms,payload_json=excluded.payload_json,
        trading_account_id=excluded.trading_account_id,
        account_connector_id=excluded.account_connector_id,
        identity_status='PROVEN'""",
        (item.get("orderId", ""), item.get("orderLinkId", ""), item.get("symbol", ""), item.get("side", ""),
         item.get("orderStatus", ""), item.get("qty", ""), item.get("price", ""), item.get("leavesQty", ""),
         int(item.get("updatedTime") or 0), now, json.dumps(item, ensure_ascii=False),
         TRADING_ACCOUNT_ID, ACCOUNT_CONNECTOR_ID))


def upsert_wallet(connection: psycopg.Connection, item: dict[str, object], now: int) -> None:
    available = str(account_available_usdt(item))
    connection.execute("""INSERT INTO runtime.wallet_latest(
        singleton,refreshed_at_epoch_ms,total_equity,wallet_balance,available_balance,payload_json,
        trading_account_id,account_connector_id,identity_status)
        VALUES(1,%s,%s,%s,%s,%s,%s,%s,'PROVEN')
        ON CONFLICT(trading_account_id,singleton) DO UPDATE SET
        refreshed_at_epoch_ms=excluded.refreshed_at_epoch_ms,
        total_equity=excluded.total_equity,wallet_balance=excluded.wallet_balance,
        available_balance=excluded.available_balance,payload_json=excluded.payload_json,
        trading_account_id=excluded.trading_account_id,
        account_connector_id=excluded.account_connector_id,
        identity_status='PROVEN'""",
        (
            now,
            item.get("totalEquity", ""),
            item.get("totalWalletBalance", ""),
            available,
            json.dumps(item, ensure_ascii=False),
            TRADING_ACCOUNT_ID,
            ACCOUNT_CONNECTOR_ID,
        ))


def handle_private(connection: psycopg.Connection, message: dict[str, object]) -> None:
    topic = str(message.get("topic") or "")
    if not topic:
        return
    now = int(time.time() * 1000)
    data = message.get("data") or []
    connection.execute(
        """INSERT INTO runtime.private_events(
               received_at_epoch_ms,topic,message_id,creation_time_ms,payload_json,
               trading_account_id,account_connector_id,identity_status)
           VALUES(%s,%s,%s,%s,%s,%s,%s,'PROVEN')""",
        (
            now,
            topic,
            str(message.get("id") or ""),
            int(message.get("creationTime") or 0),
            json.dumps(message, ensure_ascii=False),
            TRADING_ACCOUNT_ID,
            ACCOUNT_CONNECTOR_ID,
        ),
    )
    for item in data:
        if topic.startswith("position"):
            if float(item.get("size") or 0) == 0:
                connection.execute(
                    """DELETE FROM runtime.hot_positions
                        WHERE symbol=%s AND position_idx=%s
                          AND (trading_account_id=%s AND identity_status='PROVEN')""",
                    (
                        item.get("symbol", ""),
                        int(item.get("positionIdx") or 0),
                        TRADING_ACCOUNT_ID,
                    ),
                )
            else:
                upsert_position(connection, item, now)
        elif topic.startswith("order"):
            order_status = str(item.get("orderStatus") or "")
            if order_status in {"Filled", "Cancelled", "Rejected", "Deactivated"}:
                # Preserve the exact terminal Exchange event before removing it
                # from the current-order projection. This lets Universal Entry
                # deterministically release a no-fill reservation/slot even
                # when Bybit cancels PostOnly itself rather than our strategy
                # cancellation worker initiating the cancel.
                upsert_exchange_order_history(connection, item, now)
                connection.execute(
                    """DELETE FROM runtime.hot_orders
                        WHERE order_id=%s
                          AND (trading_account_id=%s AND identity_status='PROVEN')""",
                    (item.get("orderId", ""), TRADING_ACCOUNT_ID),
                )
                if order_status in {"Cancelled", "Rejected", "Deactivated"}:
                    order_link_id = str(item.get("orderLinkId") or "")
                    order_id = str(item.get("orderId") or "")
                    if order_link_id and order_id:
                        raw_cause = str(
                            item.get("rejectReason")
                            or item.get("cancelType")
                            or "Cancelled"
                        ).strip()
                        intent = connection.execute(
                            """SELECT reason
                                 FROM runtime.entry_cancel_intents
                                WHERE order_id=%s AND command_id=%s""",
                            (order_id, order_link_id),
                        ).fetchone()
                        cancel_reason = (
                            str(intent[0]) if intent is not None
                            else f"BYBIT:{raw_cause}"
                        )
                        resolve_cancelled_entry_reservation_after_reconcile(
                            connection,
                            command_id=order_link_id,
                            exchange_order_id=order_id,
                            cancel_reason=cancel_reason,
                        )
            else:
                upsert_order(connection, item, now)
        elif topic.startswith("execution"):
            connection.execute(
                """INSERT INTO runtime.executions(
                       exec_id,order_id,order_link_id,symbol,side,exec_qty,exec_price,
                       exec_fee,exec_time_ms,received_at_epoch_ms,payload_json,
                       trading_account_id,account_connector_id,identity_status)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'PROVEN')
                   ON CONFLICT(trading_account_id,exec_id) DO UPDATE SET
                     trading_account_id=excluded.trading_account_id,
                     account_connector_id=excluded.account_connector_id,
                     identity_status='PROVEN'""",
                (
                    item.get("execId", ""),
                    item.get("orderId", ""),
                    item.get("orderLinkId", ""),
                    item.get("symbol", ""),
                    item.get("side", ""),
                    item.get("execQty", ""),
                    item.get("execPrice", ""),
                    item.get("execFee", ""),
                    int(item.get("execTime") or 0),
                    now,
                    json.dumps(item, ensure_ascii=False),
                    TRADING_ACCOUNT_ID,
                    ACCOUNT_CONNECTOR_ID,
                ),
            )
        elif topic == "wallet":
            upsert_wallet(connection, item, now)
    connection.commit()


def private_loop(key: str, secret: str) -> None:
    reconnects = 0
    connection = db("cripta-private-ws")
    recovering = False
    restore_gate_after_reconnect = False
    reconnect_started_ms = 0
    while running:
        try:
            # A SUB must prove its mounted signed credential identifies this
            # exact registered account before reading/restoring Exchange state.
            if _is_sub_private_worker():
                authenticated_entry_connector_gate(connection, key, secret)
            hot_positions, hot_orders = reconcile(
                connection,
                key,
                secret,
                "startup" if reconnects == 0 else "reconnect",
            )
            ws = websocket.create_connection(PRIVATE_URL, timeout=10, enable_multithread=False)
            ws.settimeout(1)
            auth(ws, key, secret)
            confirmed_topics = confirm_private_subscriptions(
                ws,
                lambda message: handle_private(connection, message),
                is_running=lambda: running,
            )
            connection_event(
                connection, "private", "subscriptions_confirmed",
                topics=list(confirmed_topics), reconnects=reconnects,
            )
            connection_event(connection, "private", "connected", reconnects=reconnects)
            confirmed_epoch = int(time.time())
            atomic_status(
                "private",
                {
                    "state": "connected",
                    "connected_at_epoch": confirmed_epoch,
                    "subscriptions_confirmed_at_epoch": confirmed_epoch,
                    "subscriptions_topics": list(confirmed_topics),
                    "reconnects": reconnects,
                    "last_message_epoch": None,
                    "last_verified_message_epoch": None,
                    "hot_positions": hot_positions,
                    "hot_orders": hot_orders,
                },
            )
            if recovering:
                restored = False
                if (
                    restore_gate_after_reconnect
                    and not _is_sub_private_worker()
                ):
                    restored = restore_r1_gate_after_verified_reconnect(
                        connection,
                        reconnect_started_ms=reconnect_started_ms,
                        hot_positions=hot_positions,
                        hot_orders=hot_orders,
                    )
                connection_event(
                    connection,
                    "private",
                    "reconnect_verified",
                    reconnects=reconnects,
                    gate_restored=restored,
                    gate_was_open=restore_gate_after_reconnect,
                )
                recovering = False
                restore_gate_after_reconnect = False
                reconnect_started_ms = 0
            next_ping = time.monotonic() + 20
            next_reconcile = time.monotonic() + 5
            while running:
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    raw = None
                if raw:
                    message = json.loads(raw)
                    handle_private(connection, message)
                    previous = status.get("private", {})
                    authenticated_frame = (
                        message.get("op") == "pong"
                        or message.get("topic") in PRIVATE_TOPICS
                    )
                    atomic_status(
                        "private",
                        {
                            "state": "connected",
                            "connected_at_epoch": previous.get("connected_at_epoch"),
                            "subscriptions_confirmed_at_epoch": previous.get(
                                "subscriptions_confirmed_at_epoch"
                            ),
                            "subscriptions_topics": previous.get("subscriptions_topics"),
                            "reconnects": reconnects,
                            "last_message_epoch": int(time.time()),
                            "last_verified_message_epoch": (
                                int(time.time())
                                if authenticated_frame
                                else previous.get("last_verified_message_epoch")
                            ),
                            "hot_positions": previous.get("hot_positions", 0),
                            "hot_orders": previous.get("hot_orders", 0),
                            # A WS frame proves transport liveness, not REST reconciliation.
                            **{
                                key: previous[key]
                                for key in ("reconciliation_error", "reconciliation_error_kind")
                                if key in previous
                            },
                        },
                    )
                if time.monotonic() >= next_ping:
                    ws.send('{"op":"ping"}')
                    next_ping = time.monotonic() + 20
                if time.monotonic() >= next_reconcile:
                    reconcile_started_monotonic = time.monotonic()
                    try:
                        hot_positions, hot_orders = reconcile(
                            connection, key, secret, "periodic"
                        )
                    except ExchangeReadUnavailable as exc:
                        previous = status.get("private", {})
                        connection_event(
                            connection,
                            "private",
                            "reconciliation_degraded",
                            error=_private_worker_safe_error(exc),
                            reconnects=reconnects,
                        )
                        atomic_status(
                            "private",
                            {
                                "state": "connected",
                                "connected_at_epoch": previous.get("connected_at_epoch"),
                                "subscriptions_confirmed_at_epoch": previous.get(
                                    "subscriptions_confirmed_at_epoch"
                                ),
                                "subscriptions_topics": previous.get("subscriptions_topics"),
                                "reconnects": reconnects,
                                "last_message_epoch": previous.get("last_message_epoch"),
                                "last_verified_message_epoch": previous.get(
                                    "last_verified_message_epoch"
                                ),
                                "hot_positions": previous.get("hot_positions", 0),
                                "hot_orders": previous.get("hot_orders", 0),
                                "reconciliation_error": _private_worker_safe_error(exc),
                                "reconciliation_error_kind": "EXCHANGE_READ_UNAVAILABLE",
                            },
                        )
                        # Keep the healthy private WS connected. Entry admission
                        # independently requires a <=15s successful reconciliation.
                        next_reconcile = time.monotonic() + 1.0
                        continue
                    previous = status.get("private", {})
                    atomic_status(
                        "private",
                        {
                            "state": "connected",
                            "connected_at_epoch": previous.get("connected_at_epoch"),
                            "subscriptions_confirmed_at_epoch": previous.get(
                                "subscriptions_confirmed_at_epoch"
                            ),
                            "subscriptions_topics": previous.get("subscriptions_topics"),
                            "reconnects": reconnects,
                            "last_message_epoch": previous.get("last_message_epoch"),
                            "last_verified_message_epoch": previous.get(
                                "last_verified_message_epoch"
                            ),
                            "hot_positions": hot_positions,
                            "hot_orders": hot_orders,
                        },
                    )
                    cadence = 1.0 if hot_positions else 5.0
                    next_reconcile = max(
                        reconcile_started_monotonic + cadence,
                        time.monotonic() + 0.25,
                    )
        except Exception as exc:
            if not recovering:
                try:
                    restore_gate_after_reconnect = (
                        not _is_sub_private_worker() and mainnet_gate_enabled(connection)
                    )
                except Exception:
                    restore_gate_after_reconnect = False
                    connection.rollback()
                reconnect_started_ms = int(time.time() * 1000)
                recovering = True
            # A failed read-only Exchange-time calibration has not sent a
            # mutation. Preserve any pre-existing safety latch, but do not
            # create a permanent SUB WS-recovery latch for this transient
            # pre-mutation condition. Entry still requires a fresh account
            # reconciliation and its own safe clock proof before send.
            if _is_sub_private_worker() and isinstance(exc, UnsafeBybitClock):
                connection.rollback()
            else:
                disarm_new_entries(connection, PRIVATE_RECONNECT_GATE_REASON)
            reconnects += 1
            safe_error = _private_worker_safe_error(exc)
            connection_event(
                connection, "private", "reconnecting",
                error=safe_error, reconnects=reconnects,
            )
            atomic_status(
                "private",
                {"state": "reconnecting", "reconnects": reconnects, "error": safe_error},
            )
            time.sleep(min(30, reconnects))


def trade_loop(key: str, secret: str) -> None:
    reconnects = 0
    connection = db("cripta-private-trade")
    while running:
        try:
            ws = websocket.create_connection(TRADE_URL, timeout=10, enable_multithread=False)
            ws.settimeout(1)
            auth(ws, key, secret)
            connection_event(connection, "trade", "authenticated_no_commands", reconnects=reconnects)
            connected = int(time.time())
            atomic_status("trade", {"state": "authenticated-locked", "connected_at_epoch": connected, "reconnects": reconnects, "commands_sent": 0})
            next_ping = time.monotonic() + 20
            while running:
                try:
                    ws.recv()
                except websocket.WebSocketTimeoutException:
                    pass
                if time.monotonic() >= next_ping:
                    ws.send('{"op":"ping"}')
                    next_ping = time.monotonic() + 20
        except Exception as exc:
            reconnects += 1
            safe_error = _private_worker_safe_error(exc)
            connection_event(
                connection, "trade", "reconnecting",
                error=safe_error, reconnects=reconnects,
            )
            atomic_status(
                "trade",
                {
                    "state": "reconnecting", "reconnects": reconnects,
                    "commands_sent": 0, "error": safe_error,
                },
            )
            time.sleep(min(30, reconnects))


def main() -> None:
    global running, MOUNTED_CREDENTIAL_REF, STATUS
    # The worker role is explicit, not inferred from a different process's
    # MAIN connector. A SUB failure cannot write MAIN status or revoke
    # unrelated account permissions.
    configured_kind = os.environ.get("CRIPTA_PRIVATE_WORKER_ACCOUNT_KIND", "MAIN")
    configured_kind = configured_kind.strip().upper()
    if configured_kind not in {"MAIN", "SUB"}:
        raise RuntimeError("PRIVATE_WORKER_ACCOUNT_KIND_INVALID")
    require_exact_sub_instance(
        account_kind=configured_kind,
        trading_account_id=TRADING_ACCOUNT_ID,
        argv=sys.argv[1:],
    )
    status_directory = DEFAULT_STATUS_DIR
    if configured_kind == "SUB":
        expected_directory = DEFAULT_STATUS_DIR / f"sub-{TRADING_ACCOUNT_ID}"
        configured_directory = os.environ.get("CRIPTA_PRIVATE_STATUS_DIR", "")
        if not TRADING_ACCOUNT_ID or Path(configured_directory) != expected_directory:
            raise RuntimeError("SUB_PRIVATE_WORKER_STATUS_DIRECTORY_SCOPE_MISMATCH")
        if not expected_directory.is_dir() or not os.access(expected_directory, os.W_OK):
            raise RuntimeError("SUB_PRIVATE_WORKER_STATUS_DIRECTORY_NOT_PREPARED")
        status_directory = expected_directory
    STATUS = private_worker_status_path(
        trading_account_id=TRADING_ACCOUNT_ID,
        account_kind=configured_kind,
        directory=status_directory,
    )
    credential_name = os.environ.get("CRIPTA_BYBIT_CREDENTIAL_NAME", "bybit-mainnet")
    if not credential_name or not all(
        char.isascii() and (char.isalnum() or char in "-_") for char in credential_name
    ):
        raise RuntimeError("BYBIT_CREDENTIAL_MOUNT_NAME_INVALID")
    assert_sub_worker_isolation(
        account_kind=configured_kind,
        bot_instance_id=BOT_INSTANCE_ID,
        credential_name=credential_name,
    )
    expected_instance_id = f"private-sub-{TRADING_ACCOUNT_ID}"
    if configured_kind == "SUB" and expected_instance_id != BOT_INSTANCE_ID:
        raise RuntimeError("SUB_PRIVATE_WORKER_BOT_INSTANCE_ACCOUNT_MISMATCH")
    if (
        configured_kind == "SUB"
        and credential_name != f"bybit-sub-{TRADING_ACCOUNT_ID}"
    ):
        raise RuntimeError("SUB_PRIVATE_WORKER_CREDENTIAL_ACCOUNT_MISMATCH")
    if configured_kind == "MAIN":
        STATUS.parent.mkdir(parents=True, exist_ok=True)
    # SUB status directory must be explicitly provisioned by the control actor,
    # never silently created under the shared MAIN status directory.
    credential_directory = os.environ["CREDENTIALS_DIRECTORY"]
    credential_path = Path(credential_directory) / credential_name
    credentials = json.loads(credential_path.read_text(encoding="utf-8"))
    MOUNTED_CREDENTIAL_REF = ""
    bootstrap = db("cripta-private-bootstrap")
    try:
        validate_runtime_schema_contract(bootstrap)
        account_kind = validate_runtime_identity_contract(bootstrap)
        if account_kind != configured_kind:
            raise RuntimeError("PRIVATE_WORKER_ACCOUNT_KIND_REGISTRY_MISMATCH")
        MOUNTED_CREDENTIAL_REF = private_worker_mounted_credential_ref(
            account_kind=configured_kind,
            credential_name=credential_name,
            credential_directory=credential_directory,
            payload_ref=credentials.get("credential_ref"),
        )
        if configured_kind == "SUB":
            authenticated_entry_connector_gate(
                bootstrap, credentials["api_key"], credentials["api_secret"]
            )
    except Exception as exc:
        # Preserve the MAIN legacy startup protection while preventing a SUB
        # worker's local bad configuration from disarming every account.
        if configured_kind == "MAIN":
            disarm_new_entries(
                bootstrap,
                "restart: schema validation failed; owner re-arm required",
            )
        atomic_status(
            "schema",
            {
                "state": "BLOCKED",
                "expected_version": EXPECTED_RUNTIME_SCHEMA_VERSION,
                "error": _private_worker_safe_error(exc),
            },
        )
        bootstrap.close()
        raise
    atomic_status(
        "schema",
        {
            "state": "READY",
            "version": EXPECTED_RUNTIME_SCHEMA_VERSION,
        },
    )
    atomic_status(
        "identity",
        {
            "state": "READY",
            "trading_account_id": TRADING_ACCOUNT_ID,
            "account_connector_id": ACCOUNT_CONNECTOR_ID,
        },
    )
    startup_live_safety(bootstrap, credentials["api_key"], credentials["api_secret"])
    bootstrap.close()
    signal.signal(signal.SIGTERM, lambda *_: globals().__setitem__("running", False))
    signal.signal(signal.SIGINT, lambda *_: globals().__setitem__("running", False))
    ipc_setting = os.environ.get("CRIPTA_P90_REAL_PRIVATE_IPC", "DISABLED")
    if ipc_setting not in {"DISABLED", "ENABLED"}:
        raise RuntimeError("P90_REAL_PRIVATE_IPC_MODE_INVALID")
    if ipc_setting == "ENABLED":
        proof_ready = threading.Event()
        proof_thread = threading.Thread(
            target=p90_private_ipc_loop,
            args=(credentials["api_key"], credentials["api_secret"], proof_ready),
            daemon=True,
            name="p90-private-signed-read-only-ipc",
        )
        proof_thread.start()
        if not proof_ready.wait(timeout=3.0) or not proof_thread.is_alive():
            raise RuntimeError("P90_REAL_PRIVATE_IPC_NOT_BOUND")
    thread = threading.Thread(target=trade_loop, args=(credentials["api_key"], credentials["api_secret"]), daemon=True)
    thread.start()
    commands = threading.Thread(target=command_loop, args=(credentials["api_key"], credentials["api_secret"]), daemon=True)
    commands.start()
    private_loop(credentials["api_key"], credentials["api_secret"])


if __name__ == "__main__":
    main()

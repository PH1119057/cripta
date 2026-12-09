from __future__ import annotations

from decimal import Decimal
import base64
import csv
import ctypes
import ctypes.util
import hashlib
import hmac
import io
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.request
import zipfile

import psycopg

from bybit_workbench.account_binding_db_snapshot import read_binding_readiness
from bybit_workbench.strategy_financial_account_service import (
    inspect_financial_account_choice,
    record_financial_account_choice,
)
from bybit_workbench.account_connector_db_snapshot import read_account_connector_evidence
from bybit_workbench.fault_delivery import acknowledge_delivery
from bybit_workbench.legacy_live_arm_account_scope import check_legacy_live_arm_account_scope
from bybit_workbench.legacy_owner_arm_binding_gate import legacy_owner_arm_account_reasons
from bybit_workbench.live_release_alert import project_release_arm_health
from bybit_workbench.market_data.r13_analytics_source import (
    R13AnalyticsSourceUnavailable,
    read_market_publication_quality,
    read_publication_tickers,
)
from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID
from bybit_workbench.position_supervisor.exchange_attribution import (
    matches_reconciled_strategy_cycle,
)
from bybit_workbench.live_arm_readiness import (
    LiveArmContext,
    evaluate_live_arm,
    scope_for_check,
    strategy_symbol_scope_key,
)
from bybit_workbench.r1_unified_prearm import unified_r1_prearm_state
from bybit_workbench.r1_unified_arm_control import (
    arm_unified_r1,
    disarm_unified_r1,
)
from bybit_workbench.p90_readiness_view import observer_arm_ready, technical_preparation_fresh
from bybit_workbench.p90l90_real_arm_control import (
    disarm_p90l90_real_v3,
    prearm_p90l90_real_v3,
)
from bybit_workbench.p90l90_real_staged_arm import (
    finalize_p90l90_real_v3,
    stage_p90l90_real_v3,
)
from bybit_workbench.p90_registry_gateway_input import GatewayInputs
from bybit_workbench.p90l90_real_prearm_evidence import (
    P90PrearmEvidenceBlocked,
    prepare_p90l90_real_v3_prearm_evidence,
)
from bybit_workbench.source_live_identity import inspect_source_live_identity
from bybit_workbench.real_readiness_control import (
    RealReadinessControlError,
    begin_operation as begin_real_readiness_operation,
    latest_operation as latest_real_readiness_operation,
    mark_blocked as mark_real_readiness_blocked,
    mark_ready as mark_real_readiness_ready,
    set_state as set_real_readiness_state,
)
from bybit_workbench.real_service_broker_client import (
    ServiceBrokerClientError,
    start_services as broker_start_services,
)
from bybit_workbench.real_service_profiles import p90_real_v3_service_specs
from bybit_workbench.real_service_readiness import (
    ServiceReadinessError,
    plan_service_starts,
)
from bybit_workbench.real_service_runtime import (
    collect_systemd_snapshots,
    wait_services_active,
)
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID as P90_MAIN_ID
from bybit_workbench.universal_entry.p90l90_legacy_strategy import SUB_ID as P90_SUB_ID
from bybit_workbench.universal_entry.owner_full_contour_diagnostic import (
    MAIN_ID as OWNER_FULL_CONTOUR_MAIN_ID,
    SUB_ID as OWNER_FULL_CONTOUR_SUB_ID,
    VERSION as OWNER_FULL_CONTOUR_VERSION,
)
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import (
    OWNER_ARM_STAGE_GATE_REASON as P90_OWNER_ARM_STAGE_GATE_REASON,
    VERSION as P90_REAL_V3_VERSION,
)
from bybit_workbench.r1_micro_live_control import (
    arm as arm_r1_micro_live,
    disarm as disarm_r1_micro_live,
    expected_contexts as r1_expected_contexts,
    micro_live_state as r1_micro_live_state,
)
from bybit_workbench.universal_entry.contracts import FrozenPolicy, StrategyActivation
from bybit_workbench.universal_entry.materializer import materialize_plans
from bybit_workbench.universal_entry.r1_strategy import build_r1_cards
from bybit_workbench.universal_entry.readiness import assess_strategy_runtime_readiness
from bybit_workbench.universal_exit.p90l90_real_private_ipc import (
    P90_ACCOUNT_PROOF_TIMEOUT_SECONDS,
    P90PrivateIpcUnverified,
)
from bybit_workbench.universal_entry.owner_full_contour_control import (
    request_run as request_owner_full_contour_run,
)
from bybit_workbench.universal_entry.dashboard_control import (
    StaleActivationState,
    StrategyDashboardStore,
    StrategyRuntimeNotReady,
    UnknownActivation,
    strategy_authoring_template,
    strategy_context_feature_catalog,
)

try:
    from archive_v2 import read_job as read_archive_job
    from archive_v2 import start_job as start_archive_job
except ImportError:  # package import used by tests
    from operations.dashboard.archive_v2 import read_job as read_archive_job
    from operations.dashboard.archive_v2 import start_job as start_archive_job
try:
    from coin_research_catalog import read_catalog as read_coin_research_catalog
except ImportError:  # package import used by tests
    from operations.dashboard.coin_research_catalog import (
        read_catalog as read_coin_research_catalog,
    )
from datetime import UTC, datetime, timedelta
from html import escape
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

DATA_ROOT = Path(os.environ.get("CRIPTA_DATA_ROOT", "/data/cripta"))
APP_ROOT = Path(os.environ.get("CRIPTA_APP_ROOT", "/srv/cripta"))
LOADED_RELEASE_COMMIT = os.environ.get("CRIPTA_RELEASE_COMMIT", "").strip().lower()
TRADING_ACCOUNT_ID = os.environ.get("CRIPTA_TRADING_ACCOUNT_ID", "").strip()
PERIOD = "20260518_20260816"
STATE = DATA_ROOT / "datasets" / "raw" / PERIOD / "download_state.json"
EXPANSION_STATE = DATA_ROOT / "datasets" / "raw" / PERIOD / "download_state_expansion_20260823.json"
REPORT_ROOT = Path(os.environ.get("CRIPTA_REPORT_ROOT", "/srv/cripta-share/reports"))
CONNECTIVITY_STATE = Path("/var/lib/cripta/connectivity/status.json")
PRIVATE_API_STATE = Path("/var/lib/cripta/connectivity/private_api.json")
SAFETY_STATE = Path("/var/lib/cripta/safety/latest.json")
BACKUP_STATE = Path("/var/lib/cripta/backup/latest.json")
PRIVATE_RUNTIME_STATE = Path("/var/lib/cripta/private_runtime/status.json")
UNIVERSAL_ENTRY_OBSERVER_STATE = Path("/var/lib/cripta/universal_entry_observer/status.json")
HEALTH_STATE = Path("/var/lib/cripta/health/status.json")
ENTRY_SHADOW_STATE = Path("/var/lib/cripta/entry_shadow/status.json")
MAYAK_V2_STATE = Path("/var/lib/cripta/mayak_v2/status.json")
ENTRY_COMPARISON_STATE = APP_ROOT / "dashboard" / "entry_comparison.json"
AUTH_FILE = Path(os.environ.get("CRIPTA_AUTH_FILE", "/etc/nginx/cripta-dashboard.htpasswd"))
SESSION_SECRET_FILE = Path(
    os.environ.get("CRIPTA_SESSION_SECRET_FILE", "/etc/cripta-dashboard/session.secret")
)
SESSION_COOKIE = "cripta_session"
PAPER_MAKER_FEE_RATE = 0.00020
PAPER_TAKER_FEE_RATE = 0.00055
REAL_IMMEDIATE_CLOSE_FEE_RATE = 0.00055
OBSERVER_RUNTIME_FAULT_CODE = "UNIVERSAL_ENTRY_OBSERVER_RUNTIME_ERROR"
# Release-critical entry/exit modules verified against the exact Git commit.
# A new release automatically pins new bytes through Git, not a manual SHA edit.
R1_PARITY_CRITICAL_MODULES = (
    "operations/monitoring/universal_entry_shadow.py",
    "src/bybit_workbench/universal_entry/engine.py",
    "src/bybit_workbench/universal_entry/paper_runtime.py",
    "src/bybit_workbench/universal_entry/r1_independent_parity.py",
    "src/bybit_workbench/universal_entry/reverse_intent.py",
    "src/bybit_workbench/universal_exit/engine.py",
    "src/bybit_workbench/universal_exit/execution_bridge.py",
)


def _paper_entry_fee_rate(order_type: object) -> float:
    return PAPER_MAKER_FEE_RATE if str(order_type or "").upper() == "LIMIT_OFFSET" else PAPER_TAKER_FEE_RATE


def _paper_exit_fee_rate(exit_reason: object) -> float:
    return PAPER_MAKER_FEE_RATE if str(exit_reason or "").upper() == "TAKE_PROFIT" else PAPER_TAKER_FEE_RATE


def _paper_net_pnl_usdt(
    *, gross_pnl: object, entry_price: object, exit_price: object,
    quantity: object, order_type: object, exit_reason: object,
) -> float | None:
    if any(value is None for value in (gross_pnl, entry_price, exit_price, quantity)):
        return None
    qty = float(quantity)
    entry = float(entry_price)
    exit_value = float(exit_price)
    gross = float(gross_pnl)
    entry_fee = entry * qty * _paper_entry_fee_rate(order_type)
    exit_fee = exit_value * qty * _paper_exit_fee_rate(exit_reason)
    return gross - entry_fee - exit_fee


ALLOWED_SERVICES = (
    "cripta-dashboard.service",
    "cripta-download-frozen.service",
    "cripta-download-expansion.service",
    "cripta-job-intake.service",
    "cripta-job-runner.service",
    "cripta-bybit-latency.service",
    "cripta-safety-observer.service",
    "cripta-private-runtime.service",
    "cripta-health-monitor.service",
    "cripta-mayak-v2.service",
    "nginx.service",
    "postgresql.service",
)
_cache: tuple[float, dict[str, object]] | None = None
_ticker_cache: tuple[float, dict[str, dict[str, object]]] | None = None
_liquidity_cache: tuple[float, dict[str, dict[str, object]]] | None = None
_package_lock = threading.Lock()
_signal_export_job_lock = threading.Lock()
_system_crypt_lock = threading.Lock()


def _load_system_crypt():
    library_name = ctypes.util.find_library("crypt")
    if not library_name:
        return None, None
    try:
        library = ctypes.CDLL(library_name, use_errno=True)
        function = library.crypt
    except (OSError, AttributeError):
        return None, None
    function.argtypes = (ctypes.c_char_p, ctypes.c_char_p)
    function.restype = ctypes.c_char_p
    return library, function


_system_crypt_library, _system_crypt = _load_system_crypt()


def _verify_system_password_hash(password: str, stored_hash: str) -> bool:
    if _system_crypt is None or "\x00" in password or "\x00" in stored_hash:
        return False
    try:
        password_bytes = password.encode("utf-8")
        hash_bytes = stored_hash.encode("utf-8")
    except UnicodeEncodeError:
        return False
    with _system_crypt_lock:
        candidate = _system_crypt(password_bytes, hash_bytes)
    if not candidate:
        return False
    try:
        candidate_hash = candidate.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return hmac.compare_digest(candidate_hash, stored_hash)

SIGNAL_EXPORT_JOB_ROOT = Path(
    os.environ.get("CRIPTA_SIGNAL_EXPORT_JOB_ROOT", "/var/lib/cripta/archive_jobs")
)

TRADING_UNIVERSE = (
    "AAVEUSDT",
    "ADAUSDT",
    "APTUSDT",
    "ARBUSDT",
    "AVAXUSDT",
    "BCHUSDT",
    "BNBUSDT",
    "DOTUSDT",
    "HBARUSDT",
    "INJUSDT",
    "LINKUSDT",
    "LTCUSDT",
    "NEARUSDT",
    "OPUSDT",
    "SOLUSDT",
    "SUIUSDT",
    "TRXUSDT",
    "UNIUSDT",
    "XLMUSDT",
    "XRPUSDT",
)
INDICATORS = ("BTCUSDT", "ETHUSDT")
EXCLUDED_MEMES = ("1000PEPEUSDT", "DOGEUSDT")
BYBIT_KZ_UNSUPPORTED = frozenset(("1000PEPEUSDT", "DOGEUSDT"))


def live_tickers() -> dict[str, dict[str, object]]:
    """Read Dashboard ticker facts from the shared MarketPublication only."""
    global _ticker_cache
    monotonic_now = time.monotonic()
    if _ticker_cache and monotonic_now - _ticker_cache[0] < 2:
        return _ticker_cache[1]
    requested = tuple(sorted({
        *TRADING_UNIVERSE, *INDICATORS, *EXCLUDED_MEMES,
    }))
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql "
            "options=-cdefault_transaction_read_only=on "
            "application_name=dashboard-market-publication"
        ) as connection:
            with connection.transaction():
                connection.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                )
                rows = read_publication_tickers(
                    connection,
                    symbols=requested,
                    observed_at=datetime.now(UTC),
                )
    except (psycopg.Error, R13AnalyticsSourceUnavailable):
        rows = {}

    result: dict[str, dict[str, object]] = {}
    for symbol, item in rows.items():
        bid = float(item.bid_price or 0)
        ask = float(item.ask_price or 0)
        middle = (bid + ask) / 2 if bid > 0 and ask > 0 else 0
        complete = all(
            value is not None
            for value in (
                item.turnover_24h,
                item.open_interest_value,
                item.funding_rate,
                item.bid_price,
                item.ask_price,
            )
        )
        result[symbol] = {
            "quality": "FRESH" if complete else "MISSING_FIELDS",
            "turnover24h": float(item.turnover_24h or 0),
            "open_interest_value": float(item.open_interest_value or 0),
            "funding_rate_pct": float(item.funding_rate or 0) * 100,
            "spread_bps": (
                (ask - bid) / middle * 10_000 if middle else None
            ),
            "last_price": str(item.last_price),
            "mark_price": (
                "" if item.mark_price is None else str(item.mark_price)
            ),
            "bid_price": (
                "" if item.bid_price is None else str(item.bid_price)
            ),
            "ask_price": (
                "" if item.ask_price is None else str(item.ask_price)
            ),
            "publication_id": item.publication_id,
            "source_session_id": item.source_session_id,
            "producer_release_commit": item.producer_release_commit,
            "source_time_max": item.source_time_max.isoformat(),
        }
    _ticker_cache = (monotonic_now, result)
    return result


def market_publication_quality_state() -> dict[str, object]:
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql "
            "options=-cdefault_transaction_read_only=on "
            "application_name=dashboard-market-quality"
        ) as connection:
            with connection.transaction():
                connection.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                )
                return read_market_publication_quality(
                    connection,
                    observed_at=datetime.now(UTC),
                )
    except (psycopg.Error, R13AnalyticsSourceUnavailable) as exc:
        return {
            "state": "UNKNOWN",
            "error_class": type(exc).__name__,
            "trading_rights": "NONE",
        }


def traffic_light(symbol: str, ticker: dict[str, object] | None) -> tuple[str, str]:
    if symbol in INDICATORS:
        return "red", "индикатор рынка, торговля запрещена"
    if symbol in EXCLUDED_MEMES:
        return "red", "мем-монета исключена из торговли"
    if not ticker:
        return "red", "нет свежей котировки MarketPublication"
    if ticker.get("quality") != "FRESH":
        return "red", "неполная котировка MarketPublication"
    turnover = float(ticker["turnover24h"])
    oi = float(ticker["open_interest_value"])
    spread = ticker["spread_bps"]
    funding = abs(float(ticker["funding_rate_pct"]))
    if turnover < 5_000_000 or oi < 2_000_000 or spread is None or spread > 20 or funding > 0.20:
        return "red", "критический порог ликвидности, спреда, OI или funding"
    warnings = []
    if turnover < 25_000_000:
        warnings.append("оборот < $25 млн")
    if oi < 10_000_000:
        warnings.append("OI < $10 млн")
    if spread > 8:
        warnings.append("спред > 8 б.п.")
    if funding > 0.05:
        warnings.append("|funding| > 0,05%")
    if warnings:
        return "yellow", "; ".join(warnings)
    return "green", "проходит сегодняшние операционные пороги"


def command(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=8, check=False)
    return (result.stdout or result.stderr).strip()


def directory_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    output = command("du", "-sb", str(path)).split(maxsplit=1)
    return int(output[0]) if output and output[0].isdigit() else 0


def service_state(name: str) -> str:
    value = command("systemctl", "is-active", name)
    return value.splitlines()[0] if value else "unknown"


def bot_control_state() -> dict[str, object]:
    with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql") as connection:
        rows = connection.execute("""SELECT id,name,strategy,mode,desired_state,actual_state,executable,
            mainnet_approved,symbols_json,stats_json,updated_at_epoch FROM control.bots ORDER BY id""").fetchall()
        bots = [
            {
                "id": row[0],
                "name": row[1],
                "strategy": row[2],
                "mode": row[3],
                "desired_state": row[4],
                "actual_state": row[5],
                "executable": row[6],
                "mainnet_approved": bool(row[7]),
                "symbols": json.loads(row[8]),
                "stats": json.loads(row[9]),
                "updated_at_epoch": row[10],
            }
            for row in rows
        ]
        events = [
            {"at_epoch": row[0] // 1000, "bot_id": row[1], "action": row[2], "result": row[3]}
            for row in connection.execute(
                "SELECT at_epoch_ms,bot_id,action,result FROM control.bot_events ORDER BY id DESC LIMIT 100"
            )
        ]
        gates = {
            row[0]: {"enabled": bool(row[1]), "reason": row[2]}
            for row in connection.execute("SELECT mode,enabled,reason FROM control.execution_gates")
        }
    return {
        "execution_gate": "live-trading-locked"
        if not gates.get("mainnet", {}).get("enabled")
        else "mainnet-enabled",
        "gates": gates,
        "bots": bots,
        "events": events,
    }


def opportunity_state() -> dict[str, object]:
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql "
        "options=-cdefault_transaction_read_only=on"
    ) as connection:
        installed = connection.execute(
            "SELECT to_regclass('monitoring.opportunity_source_checkpoints')"
        ).fetchone()[0] is not None
        counts = {
            row[0]: row[1]
            for row in connection.execute(
                "SELECT state,count(*) FROM monitoring.opportunities GROUP BY state"
            )
        }
        source_counts: dict[str, int] = {}
        if installed:
            source_counts = {
                str(row[0]): int(row[1])
                for row in connection.execute(
                    """SELECT source_quality,count(*)
                         FROM monitoring.opportunity_source_checkpoints
                        GROUP BY source_quality"""
                )
            }
            rows = connection.execute(
                """SELECT o.signal_id,o.bot_id,o.strategy_version,o.symbol,
                          o.direction,o.signal_price,o.decision,
                          o.decision_reason,o.traffic_light,o.state,
                          o.max_favorable_pct,o.max_adverse_pct,
                          o.first_hits_json,o.samples,o.signal_at_epoch_ms,
                          c.source_quality,c.source_session_id,
                          c.producer_release_commit,c.updated_at
                     FROM monitoring.opportunities o
                     LEFT JOIN monitoring.opportunity_source_checkpoints c
                       ON c.signal_id=o.signal_id
                    ORDER BY o.signal_at_epoch_ms DESC LIMIT 100"""
            ).fetchall()
        else:
            rows = [
                (*row, None, None, None, None)
                for row in connection.execute(
                    """SELECT signal_id,bot_id,strategy_version,symbol,
                              direction,signal_price,decision,decision_reason,
                              traffic_light,state,max_favorable_pct,
                              max_adverse_pct,first_hits_json,samples,
                              signal_at_epoch_ms
                         FROM monitoring.opportunities
                        ORDER BY signal_at_epoch_ms DESC LIMIT 100"""
                ).fetchall()
            ]
    items = [
        {
            "signal_id": row[0],
            "bot_id": row[1],
            "strategy_version": row[2],
            "symbol": row[3],
            "direction": row[4],
            "signal_price": row[5],
            "decision": row[6],
            "reason": row[7],
            "traffic_light": row[8],
            "state": row[9],
            "mfe_pct": row[10],
            "mae_pct": row[11],
            "hits": json.loads(row[12]),
            "samples": row[13],
            "signal_at_epoch_ms": row[14],
            "source_quality": row[15] or "MISSING",
            "source_session_id": row[16],
            "producer_release_commit": row[17],
            "source_updated_at": (
                None if row[18] is None else row[18].isoformat()
            ),
        }
        for row in rows
    ]
    return {
        "counts": counts,
        "source_quality_counts": source_counts,
        "items": items,
    }




def _signal_monitor_summary(items: list[dict[str, object]]) -> dict[str, object]:
    positive = sum(1 for item in items if item.get("result_class") == "positive")
    negative = sum(1 for item in items if item.get("result_class") == "negative")
    open_count = sum(1 for item in items if item.get("result_class") == "open")
    no_entry = sum(1 for item in items if item.get("result_class") == "no_entry")
    neutral = sum(1 for item in items if item.get("result_class") == "neutral")
    closed_pnl = sum(
        float(item["pnl_usdt"])
        for item in items
        if item.get("pnl_kind") == "closed" and item.get("pnl_usdt") is not None
    )
    open_pnl = sum(
        float(item["pnl_usdt"])
        for item in items
        if item.get("pnl_kind") == "open" and item.get("pnl_usdt") is not None
    )
    pnl_rows = sum(1 for item in items if item.get("pnl_usdt") is not None)
    return {
        "total": len(items),
        "positive": positive,
        "negative": negative,
        "open": open_count,
        "no_entry": no_entry,
        "neutral": neutral,
        "closed_pnl_usdt": closed_pnl,
        "open_pnl_usdt": open_pnl,
        "total_pnl_usdt": closed_pnl + open_pnl,
        "pnl_rows": pnl_rows,
        "closed_pnl_rows": sum(
            1 for item in items if item.get("pnl_kind") == "closed" and item.get("pnl_usdt") is not None
        ),
        "open_pnl_rows": sum(
            1 for item in items if item.get("pnl_kind") == "open" and item.get("pnl_usdt") is not None
        ),
    }


def _legacy_signal_outcome(hits: dict[str, object], state: str) -> tuple[str, str]:
    tp = hits.get("+1.1")
    sl = hits.get("-1.0")
    if tp is not None and (sl is None or float(tp) < float(sl)):
        return "positive", "цель +1,10% раньше стопа"
    if sl is not None and (tp is None or float(sl) < float(tp)):
        return "negative", "стоп −1,00% раньше цели"
    if state == "tracking":
        return "open", "наблюдение продолжается"
    return "neutral", "24 часа завершены без цели и стопа"


def strategy_signal_monitor_state(*, window_hours: int = 24) -> dict[str, object]:
    now = datetime.now(UTC)
    window_start = now - timedelta(hours=window_hours)
    cutoff_epoch_ms = int(window_start.timestamp() * 1000)
    try:
        tickers = live_tickers()
    except Exception:
        tickers = {}
    items: list[dict[str, object]] = []
    active: dict[str, dict[str, object]] = {}
    with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql") as connection:
        if connection.execute(
            "SELECT to_regclass('strategy_entry.strategy_activations')"
        ).fetchone()[0] is not None:
            for row in connection.execute(
                """SELECT a.strategy_id,a.strategy_version,c.name
                     FROM strategy_entry.strategy_activations a
                     JOIN strategy_entry.strategy_cards c
                       ON c.strategy_id=a.strategy_id
                      AND c.strategy_version=a.strategy_version
                      AND c.strategy_config_fingerprint=a.strategy_config_fingerprint
                    WHERE a.enabled=true
                    ORDER BY c.name,a.strategy_version"""
            ).fetchall():
                key = f"{row[0]}::{row[1]}"
                active[key] = {
                    "strategy_key": key,
                    "strategy_id": row[0],
                    "strategy_version": row[1],
                    "strategy_name": row[2],
                    "active": True,
                    "legacy": False,
                }
        paper_installed = bool(
            connection.execute("SELECT to_regclass('strategy_entry.paper_orders')").fetchone()[0]
        ) and bool(
            connection.execute("SELECT to_regclass('strategy_entry.paper_positions')").fetchone()[0]
        )
        if paper_installed:
            rows = connection.execute(
                """SELECT o.paper_order_id,o.signal_id,o.strategy_id,o.strategy_version,c.name,
                          o.symbol,o.direction,o.state,o.order_type,o.requested_at,
                          o.reference_price,o.limit_price,o.expires_at,
                          p.paper_position_id,p.state,p.opened_at,p.entry_price,p.quantity,
                          p.closed_at,p.exit_price,p.exit_reason,p.gross_pnl_usdt,
                          p.gross_return_pct,p.mfe_pct,p.mae_pct
                     FROM strategy_entry.paper_orders o
                     LEFT JOIN strategy_entry.strategy_cards c
                       ON c.strategy_id=o.strategy_id
                      AND c.strategy_version=o.strategy_version
                      AND c.strategy_config_fingerprint=o.strategy_config_fingerprint
                     LEFT JOIN strategy_entry.paper_positions p
                       ON p.paper_order_id=o.paper_order_id AND p.leg_type='PRIMARY'
                    WHERE o.requested_at >= %s
                    ORDER BY o.requested_at DESC,o.paper_order_id DESC""",
                (window_start,),
            ).fetchall()
            for row in rows:
                strategy_key = f"{row[2]}::{row[3]}"
                position_state = None if row[14] is None else str(row[14])
                order_state = str(row[7])
                pnl: float | None = None
                pnl_kind: str | None = None
                current_price: float | None = None
                result_class = "neutral"
                result_text = order_state
                if position_state == "OPEN":
                    result_class = "open"
                    result_text = "псевдосделка открыта"
                    ticker = tickers.get(str(row[5])) or {}
                    raw_price = ticker.get("mark_price") or ticker.get("last_price")
                    if raw_price not in (None, "") and row[16] is not None and row[17] is not None:
                        current_price = float(raw_price)
                        entry_price = float(row[16])
                        quantity = float(row[17])
                        gross_open = (
                            (current_price - entry_price) * quantity
                            if str(row[6]) == "LONG"
                            else (entry_price - current_price) * quantity
                        )
                        entry_fee = entry_price * quantity * _paper_entry_fee_rate(row[8])
                        exit_fee = current_price * quantity * PAPER_TAKER_FEE_RATE
                        pnl = gross_open - entry_fee - exit_fee
                        pnl_kind = "open"
                elif position_state == "CLOSED":
                    pnl = _paper_net_pnl_usdt(
                        gross_pnl=row[21],
                        entry_price=row[16],
                        exit_price=row[19],
                        quantity=row[17],
                        order_type=row[8],
                        exit_reason=row[20],
                    )
                    pnl_kind = "closed" if pnl is not None else None
                    result_class = (
                        "positive" if pnl is not None and pnl > 0
                        else "negative" if pnl is not None and pnl < 0
                        else "neutral"
                    )
                    result_text = f"закрыта · {row[20] or 'без причины'}"
                elif order_state == "PENDING":
                    result_class = "open"
                    result_text = "ждёт входа"
                elif order_state in {"EXPIRED", "CANCELLED"}:
                    result_class = "no_entry"
                    result_text = "вход не состоялся"
                items.append(
                    {
                        "source": "paper",
                        "strategy_key": strategy_key,
                        "strategy_id": row[2],
                        "strategy_version": row[3],
                        "strategy_name": row[4] or row[2],
                        "active_strategy": strategy_key in active,
                        "signal_id": row[1],
                        "paper_order_id": row[0],
                        "paper_position_id": row[13],
                        "signal_at": row[9].isoformat(),
                        "signal_at_epoch_ms": int(row[9].timestamp() * 1000),
                        "symbol": row[5],
                        "direction": row[6],
                        "order_type": row[8],
                        "order_state": order_state,
                        "position_state": position_state,
                        "signal_price": None if row[10] is None else float(row[10]),
                        "limit_price": None if row[11] is None else float(row[11]),
                        "entry_price": None if row[16] is None else float(row[16]),
                        "current_price": current_price,
                        "exit_price": None if row[19] is None else float(row[19]),
                        "result_class": result_class,
                        "result_text": result_text,
                        "pnl_usdt": pnl,
                        "pnl_kind": pnl_kind,
                        "pnl_basis": "AFTER_COMMISSIONS",
                        "return_pct": None if row[22] is None else float(row[22]),
                        "mfe_pct": None if row[23] is None else float(row[23]),
                        "mae_pct": None if row[24] is None else float(row[24]),
                    }
                )
        legacy_rows = connection.execute(
            """SELECT signal_id,bot_id,strategy_version,symbol,direction,signal_price,state,
                      max_favorable_pct,max_adverse_pct,first_hits_json,samples,signal_at_epoch_ms
                 FROM monitoring.opportunities
                WHERE signal_at_epoch_ms >= %s
                ORDER BY signal_at_epoch_ms DESC""",
            (cutoff_epoch_ms,),
        ).fetchall()
    for row in legacy_rows:
        hits = json.loads(row[9] or "{}")
        result_class, result_text = _legacy_signal_outcome(hits, str(row[6]))
        key = f"legacy-entry-v1::{row[2]}"
        items.append(
            {
                "source": "legacy",
                "strategy_key": key,
                "strategy_id": "legacy-entry-v1",
                "strategy_version": row[2],
                "strategy_name": "Entry V1 · legacy",
                "active_strategy": False,
                "signal_id": row[0],
                "signal_at": datetime.fromtimestamp(row[11] / 1000, tz=UTC).isoformat(),
                "signal_at_epoch_ms": row[11],
                "symbol": row[3],
                "direction": str(row[4]).upper(),
                "order_type": None,
                "order_state": None,
                "position_state": "OPEN" if row[6] == "tracking" else "CLOSED",
                "signal_price": row[5],
                "limit_price": None,
                "entry_price": row[5],
                "current_price": None,
                "exit_price": None,
                "result_class": result_class,
                "result_text": result_text,
                "pnl_usdt": None,
                "pnl_kind": None,
                "return_pct": None,
                "mfe_pct": row[7],
                "mae_pct": row[8],
                "samples": row[10],
            }
        )
    items.sort(key=lambda item: int(item["signal_at_epoch_ms"]), reverse=True)
    strategies: dict[str, dict[str, object]] = dict(active)
    for item in items:
        key = str(item["strategy_key"])
        if key not in strategies:
            strategies[key] = {
                "strategy_key": key,
                "strategy_id": item["strategy_id"],
                "strategy_version": item["strategy_version"],
                "strategy_name": item["strategy_name"],
                "active": bool(item.get("active_strategy")),
                "legacy": item.get("source") == "legacy",
            }
    strategy_summaries: list[dict[str, object]] = []
    for strategy in strategies.values():
        related = [item for item in items if item["strategy_key"] == strategy["strategy_key"]]
        strategy_summaries.append({**strategy, **_signal_monitor_summary(related)})
    strategy_summaries.sort(
        key=lambda item: (not bool(item["active"]), str(item["strategy_name"]), str(item["strategy_version"]))
    )
    return {
        "window_hours": window_hours,
        "window_start": window_start.isoformat(),
        "window_end": now.isoformat(),
        "items": items,
        "summary": _signal_monitor_summary(items),
        "strategies": strategy_summaries,
    }


def entry_shadow_state() -> dict[str, object]:
    if not ENTRY_SHADOW_STATE.exists():
        return {"state": "не запущен", "running": False, "assets": []}
    state = json.loads(ENTRY_SHADOW_STATE.read_text(encoding="utf-8"))
    risks = execution_liquidity_risks()
    state["assets"] = [
        item for item in state.get("assets", []) if item.get("symbol") not in BYBIT_KZ_UNSUPPORTED
    ]
    for item in state["assets"]:
        item["liquidity_risk"] = risks.get(str(item.get("symbol")))
    return state


def strategy_trade_monitor_state() -> dict[str, object]:
    if not UNIVERSAL_ENTRY_OBSERVER_STATE.exists():
        return {
            "state": "OFF",
            "observer_ready": False,
            "updated_at": None,
            "facts_received": 0,
            "signals": 0,
            "items": [],
        }
    try:
        loaded = json.loads(UNIVERSAL_ENTRY_OBSERVER_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "state": "ERROR",
            "observer_ready": False,
            "updated_at": None,
            "facts_received": 0,
            "signals": 0,
            "items": [],
        }
    if not isinstance(loaded, dict):
        return {
            "state": "ERROR",
            "observer_ready": False,
            "updated_at": None,
            "facts_received": 0,
            "signals": 0,
            "items": [],
        }
    keep = (
        "strategy_id",
        "strategy_version",
        "symbol",
        "direction",
        "state",
        "current_price",
        "entry_price",
        "distance_pct",
        "candidate_id",
        "r1_stability",
        "last_touch_at",
        "updated_at",
    )
    items = []
    for raw in loaded.get("strategy_monitors", []):
        if not isinstance(raw, dict):
            continue
        if str(raw.get("symbol") or "") in BYBIT_KZ_UNSUPPORTED:
            continue
        items.append({key: raw.get(key) for key in keep})
    return {
        "state": loaded.get("state"),
        "observer_ready": bool(loaded.get("observer_ready")),
        "updated_at": loaded.get("updated_at"),
        "facts_received": int(loaded.get("facts_received") or 0),
        "signals": int(loaded.get("signals") or 0),
        "items": items,
    }


def strategy_monitor_state() -> dict[str, object]:
    state: dict[str, object]
    if not UNIVERSAL_ENTRY_OBSERVER_STATE.exists():
        state = {
            "state": "OFF",
            "observer_ready": False,
            "reason": "multi-Strategy observer status is missing",
            "updated_at": None,
            "strategy_monitors": [],
            "sensor_status": {},
        }
    else:
        try:
            loaded = json.loads(UNIVERSAL_ENTRY_OBSERVER_STATE.read_text(encoding="utf-8"))
            state = loaded if isinstance(loaded, dict) else {}
        except (OSError, json.JSONDecodeError):
            state = {
                "state": "ERROR",
                "observer_ready": False,
                "reason": "cannot read multi-Strategy observer status",
                "updated_at": None,
                "strategy_monitors": [],
                "sensor_status": {},
            }
    items = [
        dict(item)
        for item in state.get("strategy_monitors", [])
        if isinstance(item, dict) and str(item.get("symbol") or "") not in BYBIT_KZ_UNSUPPORTED
    ]
    risks = execution_liquidity_risks()
    for item in items:
        item["liquidity_risk"] = risks.get(str(item.get("symbol") or ""))
    strategies: dict[str, dict[str, object]] = {}
    try:
        with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql") as connection:
            rows = connection.execute(
                """SELECT a.strategy_id,a.strategy_version,c.name,
                          c.card_json->'direction_policy',c.card_json->'symbols'
                     FROM strategy_entry.strategy_activations a
                     JOIN strategy_entry.strategy_cards c
                       ON c.strategy_id=a.strategy_id
                      AND c.strategy_version=a.strategy_version
                      AND c.strategy_config_fingerprint=a.strategy_config_fingerprint
                    WHERE a.enabled=true
                    ORDER BY c.name,a.strategy_version"""
            ).fetchall()
        for row in rows:
            key = f"{row[0]}::{row[1]}"
            strategies[key] = {
                "strategy_key": key,
                "strategy_id": str(row[0]),
                "strategy_version": str(row[1]),
                "strategy_name": str(row[2]),
                "directions": row[3] if isinstance(row[3], list) else json.loads(row[3] or "[]"),
                "symbols": row[4] if isinstance(row[4], list) else json.loads(row[4] or "[]"),
            }
    except (psycopg.Error, json.JSONDecodeError, TypeError):
        strategies = {}
    return {
        "state": str(state.get("state") or "UNKNOWN"),
        "observer_ready": bool(state.get("observer_ready")),
        "reason": str(state.get("reason") or ""),
        "updated_at": state.get("updated_at"),
        "source_commit": state.get("source_commit"),
        "observer_epoch_id": state.get("observer_epoch_id"),
        "facts_received": int(state.get("facts_received") or 0),
        "evaluations": int(state.get("evaluations") or 0),
        "signals": int(state.get("signals") or 0),
        "sensor_status": state.get("sensor_status") or {},
        "preparation": state.get("preparation") or {},
        "strategies": list(strategies.values()),
        "items": items,
    }


def mayak_v2_state() -> dict[str, object]:
    if not MAYAK_V2_STATE.exists():
        return {"state": "не запущен", "confidence": 0, "coins": {}}
    try:
        return json.loads(MAYAK_V2_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"state": "ошибка чтения", "confidence": 0, "coins": {}}


def execution_liquidity_risks() -> dict[str, dict[str, object]]:
    """Classify symbols from observed stop trigger-to-fill execution, not turnover alone."""
    global _liquidity_cache
    now = time.monotonic()
    if _liquidity_cache and now - _liquidity_cache[0] < 30:
        return _liquidity_cache[1]
    risks: dict[str, dict[str, object]] = {}
    try:
        with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql") as connection:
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
        for (payload,) in rows:
            decoded = json.loads(payload)
            items = decoded if isinstance(decoded, list) else decoded.get("data", [])
            for item in items:
                if item.get("orderStatus") != "Filled":
                    continue
                trigger, fill = (
                    float(item.get("triggerPrice") or 0),
                    float(item.get("avgPrice") or 0),
                )
                if trigger <= 0 or fill <= 0:
                    continue
                adverse = (
                    (trigger - fill) / trigger
                    if item.get("side") == "Sell"
                    else (fill - trigger) / trigger
                ) * 100
                symbol = str(item.get("symbol") or "")
                if adverse >= 0.15 and adverse > float(
                    risks.get(symbol, {}).get("observed_slippage_pct", 0)
                ):
                    risks[symbol] = {
                        "status": "низкая ликвидность",
                        "detail": "зафиксировано повышенное проскальзывание защитного выхода",
                        "observed_slippage_pct": round(adverse, 4),
                    }
    except (psycopg.Error, json.JSONDecodeError, TypeError, ValueError):
        return {}
    _liquidity_cache = (now, risks)
    return risks


def _live_arm_context_from_request(request: dict[str, object]) -> LiveArmContext:
    if not LOADED_RELEASE_COMMIT:
        raise ValueError("CRIPTA_RELEASE_COMMIT is required for real arm")
    return LiveArmContext(
        strategy_id=str(request.get("strategy_id") or "").strip(),
        strategy_version=str(request.get("strategy_version") or "").strip(),
        strategy_config_fingerprint=str(
            request.get("strategy_config_fingerprint") or ""
        ).strip(),
        strategy_activation_id=str(request.get("strategy_activation_id") or "").strip(),
        symbol=str(request.get("symbol") or "").strip().upper(),
        release_commit=LOADED_RELEASE_COMMIT,
    )


def live_rearm_readiness(connection: psycopg.Connection) -> dict[str, object]:
    reasons: list[str] = []
    now_ms = int(time.time() * 1000)
    # Independent read-only check; missing/ambiguous account identity is BLOCKED.
    # This is necessary, never sufficient, for OWNER ARM.
    try:
        assignment = read_binding_readiness(connection, now=datetime.now(UTC))
    except (psycopg.Error, ValueError, TypeError) as exc:
        reasons.append("STRATEGY_ACCOUNT_BINDING_SNAPSHOT_UNAVAILABLE:" + type(exc).__name__)
    else:
        reasons.extend(
            legacy_owner_arm_account_reasons(
                assignment, configured_trading_account_id=TRADING_ACCOUNT_ID
            )
        )
        # Registration is a necessary but insufficient condition. Credential
        # usability and venue order/protection support require separate proof.
        required_accounts = tuple(
            sorted({account for ids in assignment.strategy_accounts.values() for account in ids})
        )
        if required_accounts:
            try:
                connector_evidence = read_account_connector_evidence(
                    connection, required_account_ids=required_accounts
                )
            except (psycopg.Error, ValueError, TypeError) as exc:
                reasons.append(
                    "STRATEGY_ACCOUNT_CONNECTOR_SNAPSHOT_UNAVAILABLE:"
                    + type(exc).__name__
                )
            else:
                reasons.extend(
                    "STRATEGY_ACCOUNT_" + item for item in connector_evidence.reasons
                )
                # Selection is a StrategyExecutionBinding/TradingAccount fact,
                # never a StrategyCard parameter or an authorization to arm.
                # A connector registry reference is not an authenticated UID.
                for account_id, connector_ids in connector_evidence.account_connectors.items():
                    if len(connector_ids) != 1:
                        reasons.append("STRATEGY_FINANCIAL_ACCOUNT_CONNECTOR_AMBIGUOUS")
                        continue
                    for connector_id in connector_ids:
                        try:
                            selection = inspect_financial_account_choice(
                                connection,
                                trading_account_id=account_id,
                                account_connector_id=connector_id,
                            )
                        except (psycopg.Error, ValueError, TypeError):
                            reasons.append("STRATEGY_FINANCIAL_ACCOUNT_SNAPSHOT_UNAVAILABLE")
                        else:
                            reasons.extend(
                                "STRATEGY_FINANCIAL_ACCOUNT_" + item
                                for item in selection.reasons
                            )
    try:
        private = json.loads(PRIVATE_RUNTIME_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        private = {}
    private_state = private.get("private", {}) if isinstance(private, dict) else {}
    updated_at = (
        int(private.get("updated_at_epoch") or 0)
        if isinstance(private, dict)
        else 0
    )
    if not isinstance(private_state, dict) or private_state.get("state") != "connected":
        reasons.append("private Bybit WS is not connected")
    if updated_at <= 0 or now_ms - updated_at * 1000 > 15_000:
        reasons.append("private runtime state is stale")
    latest = connection.execute(
        """SELECT finished_at_epoch_ms,ok FROM runtime.reconciliation_runs
           WHERE (
                (trading_account_id=%s AND identity_status='PROVEN')
           )
           ORDER BY id DESC LIMIT 1""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    if not latest or not bool(latest[1]) or now_ms - int(latest[0]) > 15_000:
        reasons.append("fresh exchange reconciliation is required")
    wallet = connection.execute(
        """SELECT refreshed_at_epoch_ms FROM runtime.wallet_latest
           WHERE singleton=1
             AND (
                  (trading_account_id=%s AND identity_status='PROVEN')
             )""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    if not wallet or now_ms - int(wallet[0]) > 15_000:
        reasons.append("mandatory exchange state is stale")
    ambiguous = connection.execute(
        """SELECT 1 FROM runtime.trade_commands
           WHERE command_type='entry' AND state IN ('queued','running')
             AND (
                  (trading_account_id=%s AND identity_status='PROVEN')
             )
           LIMIT 1""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    if ambiguous:
        reasons.append("ambiguous local Entry command remains")
    pending = connection.execute(
        """SELECT 1 FROM runtime.hot_orders o
           JOIN runtime.trade_commands c ON c.command_id=o.order_link_id
           WHERE c.command_type='entry'
             AND o.order_status IN ('New','PartiallyFilled','Untriggered')
             AND (
                  (o.trading_account_id=%s AND o.identity_status='PROVEN')
             )
             AND (
                  (c.trading_account_id=%s AND c.identity_status='PROVEN')
             )
           LIMIT 1""",
        (TRADING_ACCOUNT_ID, TRADING_ACCOUNT_ID),
    ).fetchone()
    if pending:
        reasons.append("bot-owned pending Entry order remains")
    for symbol, raw_payload in connection.execute(
        """SELECT symbol,payload_json FROM runtime.hot_positions
           WHERE (
                (trading_account_id=%s AND identity_status='PROVEN')
           )""",
        (TRADING_ACCOUNT_ID,),
    ).fetchall():
        raw = raw_payload if isinstance(raw_payload, dict) else json.loads(raw_payload)
        if (
            float(raw.get("stopLoss") or 0) <= 0
            and float(raw.get("trailingStop") or 0) <= 0
        ):
            reasons.append(
                f"current real position has no exchange-confirmed protection: {symbol}"
            )
    gate = connection.execute(
        "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
    ).fetchone()
    if gate and bool(gate[0]):
        reasons.append("new Entry gate is already open")
    return {
        "rearm_ready": not reasons,
        "reasons": reasons,
    }


def live_trading_state() -> dict[str, object]:
    return _live_trading_state(include_history=True)


def strategy_paper_state() -> dict[str, object]:
    try:
        paper_tickers = live_tickers()
    except Exception:
        paper_tickers = {}
    with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql") as connection:
        if connection.execute(
            "SELECT to_regclass('strategy_entry.paper_positions')"
        ).fetchone()[0] is None:
            return {"installed": False, "pending": [], "open": [], "closed": [], "summary": {}}
        pending_rows = connection.execute(
            """SELECT o.paper_order_id,o.strategy_id,o.strategy_version,c.name,o.symbol,
                      o.direction,o.order_type,o.requested_at,o.reference_price,o.limit_price,
                      o.expires_at,o.execution_request_id
                 FROM strategy_entry.paper_orders o
                 LEFT JOIN strategy_entry.strategy_cards c
                   ON c.strategy_id=o.strategy_id AND c.strategy_version=o.strategy_version
                  AND c.strategy_config_fingerprint=o.strategy_config_fingerprint
                WHERE o.state='PENDING'
                ORDER BY o.requested_at DESC LIMIT 200"""
        ).fetchall()
        position_rows = connection.execute(
            """SELECT p.paper_position_id,p.parent_position_id,p.leg_type,p.strategy_id,
                      p.strategy_version,c.name,p.symbol,p.direction,p.state,p.opened_at,
                      p.entry_price,p.stake_usdt,p.leverage,p.notional_usdt,p.quantity,
                      p.best_price,p.mfe_pct,p.mae_pct,p.active_stop_price,p.trailing_active,
                      p.hedge_opened,p.closed_at,p.exit_price,p.exit_reason,p.gross_pnl_usdt,
                      p.gross_return_pct,p.signal_id,p.entry_plan_fingerprint,
                      p.exit_plan_fingerprint,o.order_type
                 FROM strategy_entry.paper_positions p
                 LEFT JOIN strategy_entry.paper_orders o
                   ON o.paper_order_id=p.paper_order_id
                 LEFT JOIN strategy_entry.strategy_cards c
                   ON c.strategy_id=p.strategy_id AND c.strategy_version=p.strategy_version
                  AND c.strategy_config_fingerprint=p.strategy_config_fingerprint
                ORDER BY p.opened_at DESC LIMIT 1000"""
        ).fetchall()
        active_aggregate_rows = connection.execute(
            """SELECT p.strategy_id,p.strategy_version,c.name,
                      count(*) FILTER (WHERE p.leg_type='PRIMARY') AS positions,
                      count(*) FILTER (WHERE p.state='OPEN') AS open_positions,
                      count(*) FILTER (WHERE p.state='CLOSED') AS closed_positions,
                      coalesce(sum(
                          p.gross_pnl_usdt
                          - p.entry_price*p.quantity*(
                              CASE WHEN o.order_type='LIMIT_OFFSET' THEN 0.0002 ELSE 0.00055 END
                            )
                          - p.exit_price*p.quantity*(
                              CASE WHEN p.exit_reason='TAKE_PROFIT' THEN 0.0002 ELSE 0.00055 END
                            )
                      ) FILTER (WHERE p.state='CLOSED'),0),
                      coalesce(avg(p.gross_return_pct) FILTER (WHERE p.state='CLOSED'),0),
                      coalesce(avg(p.mfe_pct) FILTER (WHERE p.leg_type='PRIMARY'),0),
                      coalesce(avg(p.mae_pct) FILTER (WHERE p.leg_type='PRIMARY'),0)
                 FROM strategy_entry.paper_positions p
                 LEFT JOIN strategy_entry.paper_orders o ON o.paper_order_id=p.paper_order_id
                 JOIN strategy_entry.strategy_activations a
                   ON a.strategy_id=p.strategy_id
                  AND a.strategy_version=p.strategy_version
                  AND a.strategy_config_fingerprint=p.strategy_config_fingerprint
                  AND a.enabled=true
                 LEFT JOIN strategy_entry.strategy_cards c
                   ON c.strategy_id=p.strategy_id AND c.strategy_version=p.strategy_version
                  AND c.strategy_config_fingerprint=p.strategy_config_fingerprint
                GROUP BY p.strategy_id,p.strategy_version,c.name
                ORDER BY p.strategy_id,p.strategy_version"""
        ).fetchall()
        historical_aggregate_rows = connection.execute(
            """SELECT p.strategy_id,p.strategy_version,c.name,
                      count(*) FILTER (WHERE p.leg_type='PRIMARY') AS positions,
                      count(*) FILTER (WHERE p.state='OPEN') AS open_positions,
                      count(*) FILTER (WHERE p.state='CLOSED') AS closed_positions,
                      coalesce(sum(
                          p.gross_pnl_usdt
                          - p.entry_price*p.quantity*(
                              CASE WHEN o.order_type='LIMIT_OFFSET' THEN 0.0002 ELSE 0.00055 END
                            )
                          - p.exit_price*p.quantity*(
                              CASE WHEN p.exit_reason='TAKE_PROFIT' THEN 0.0002 ELSE 0.00055 END
                            )
                      ) FILTER (WHERE p.state='CLOSED'),0),
                      coalesce(avg(p.gross_return_pct) FILTER (WHERE p.state='CLOSED'),0),
                      coalesce(avg(p.mfe_pct) FILTER (WHERE p.leg_type='PRIMARY'),0),
                      coalesce(avg(p.mae_pct) FILTER (WHERE p.leg_type='PRIMARY'),0)
                 FROM strategy_entry.paper_positions p
                 LEFT JOIN strategy_entry.paper_orders o ON o.paper_order_id=p.paper_order_id
                 LEFT JOIN strategy_entry.strategy_cards c
                   ON c.strategy_id=p.strategy_id AND c.strategy_version=p.strategy_version
                  AND c.strategy_config_fingerprint=p.strategy_config_fingerprint
                GROUP BY p.strategy_id,p.strategy_version,c.name
                ORDER BY p.strategy_id,p.strategy_version"""
        ).fetchall()
    pending = [
        {
            "paper_order_id": row[0], "strategy_id": row[1], "strategy_version": row[2],
            "strategy_name": row[3], "symbol": row[4], "direction": row[5],
            "order_type": row[6], "requested_at": row[7].isoformat(),
            "reference_price": str(row[8]),
            "limit_price": None if row[9] is None else str(row[9]),
            "expires_at": None if row[10] is None else row[10].isoformat(),
            "execution_request_id": row[11],
        }
        for row in pending_rows
    ]
    positions = [
        {
            "paper_position_id": row[0], "parent_position_id": row[1], "leg_type": row[2],
            "strategy_id": row[3], "strategy_version": row[4], "strategy_name": row[5],
            "symbol": row[6], "direction": row[7], "state": row[8],
            "opened_at": row[9].isoformat(), "entry_price": str(row[10]),
            "stake_usdt": str(row[11]), "leverage": row[12], "notional_usdt": str(row[13]),
            "quantity": str(row[14]), "best_price": str(row[15]), "mfe_pct": str(row[16]),
            "mae_pct": str(row[17]),
            "active_stop_price": None if row[18] is None else str(row[18]),
            "trailing_active": bool(row[19]), "hedge_opened": bool(row[20]),
            "closed_at": None if row[21] is None else row[21].isoformat(),
            "exit_price": None if row[22] is None else str(row[22]), "exit_reason": row[23],
            "gross_pnl_usdt": None if row[24] is None else str(row[24]),
            "gross_return_pct": None if row[25] is None else str(row[25]),
            "signal_id": row[26], "entry_plan_fingerprint": row[27],
            "exit_plan_fingerprint": row[28], "entry_order_type": row[29],
            "net_pnl_usdt": _paper_net_pnl_usdt(
                gross_pnl=row[24], entry_price=row[10], exit_price=row[22],
                quantity=row[14], order_type=row[29], exit_reason=row[23],
            ),
        }
        for row in position_rows
    ]
    for item in positions:
        if item["state"] != "OPEN":
            continue
        ticker = paper_tickers.get(str(item["symbol"])) or {}
        current_price = (
            ticker.get("bid_price")
            if item["direction"] == "LONG"
            else ticker.get("ask_price")
        ) or ticker.get("last_price") or ticker.get("mark_price")
        if current_price in (None, ""):
            continue
        entry = float(item["entry_price"])
        qty = float(item["quantity"])
        current = float(current_price)
        gross = (
            (current - entry) * qty
            if item["direction"] == "LONG"
            else (entry - current) * qty
        )
        entry_fee = entry * qty * _paper_entry_fee_rate(item["entry_order_type"])
        exit_fee = current * qty * PAPER_TAKER_FEE_RATE
        item["current_price"] = str(current_price)
        item["net_pnl_usdt"] = gross - entry_fee - exit_fee
        item["pnl_basis"] = "AFTER_COMMISSIONS_TO_IMMEDIATE_CLOSE"
    def aggregate_payload(rows: list[object]) -> list[dict[str, object]]:
        return [
            {
                "strategy_id": row[0], "strategy_version": row[1], "strategy_name": row[2],
                "positions": int(row[3]), "open_positions": int(row[4]),
                "closed_positions": int(row[5]), "net_pnl_usdt": str(row[6]),
                "avg_return_pct": str(row[7]), "avg_mfe_pct": str(row[8]), "avg_mae_pct": str(row[9]),
                "pnl_basis": "AFTER_COMMISSIONS",
            }
            for row in rows
        ]

    summary = aggregate_payload(active_aggregate_rows)
    history_summary = aggregate_payload(historical_aggregate_rows)
    return {
        "installed": True,
        "pending": pending,
        "open": [item for item in positions if item["state"] == "OPEN"],
        "closed": [item for item in positions if item["state"] == "CLOSED"],
        "summary": summary,
        "history_summary": history_summary,
    }


def _live_trading_state(*, include_history: bool) -> dict[str, object]:
    tickers = live_tickers()
    liquidity_risks = execution_liquidity_risks()
    source_identity = inspect_source_live_identity(
        loaded_commit=LOADED_RELEASE_COMMIT,
        source=APP_ROOT / "source_checkout",
    )
    source_head = source_identity.source_head or ""

    observer_current: dict[str, object] = {}
    try:
        if UNIVERSAL_ENTRY_OBSERVER_STATE.exists():
            observer_current = json.loads(
                UNIVERSAL_ENTRY_OBSERVER_STATE.read_text(encoding="utf-8")
            )
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        observer_current = {}

    p90_arm_blockers: list[str] = []
    if not source_identity.ok:
        p90_arm_blockers.append(
            source_identity.blocker or "SOURCE_LIVE_IDENTITY_NOT_READY"
        )
    gateway = source_identity.gateway_evidence or {}
    observer_commit = gateway.get("component_identities", {}).get("OBSERVER", {}).get(
        "component_commit", LOADED_RELEASE_COMMIT)
    current_observer_ready = source_identity.ok and observer_arm_ready(
        observer_current, observer_commit, datetime.now(UTC),
    )
    if not current_observer_ready:
        p90_arm_blockers.append("P90_REAL_OBSERVER_NOT_READY")
    p90_arm_status = {
        "state": "BLOCKED" if p90_arm_blockers else "FRESH_CHECK_REQUIRED",
        "blockers": p90_arm_blockers,
        "loaded_commit": LOADED_RELEASE_COMMIT,
        "source_head": source_head,
        "remote_head": source_identity.remote_head,
        "dashboard_ui_commit": source_identity.dashboard_ui_commit,
        "source_delta_paths": list(source_identity.changed_paths),
        "gateway_component": source_identity.gateway_evidence,
        "source_identity_blocker": source_identity.blocker,
        "observer_state": observer_current.get("state"),
        "observer_ready": current_observer_ready,
        "observer_updated_at": observer_current.get("updated_at"),
        "note": (
            "Final OWNER ARM always performs fresh remote/source/installed "
            "identity and evidence checks server-side."
        ),
    }

    with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql") as connection:
        p90_arm_facts = connection.execute(
            """SELECT
                   (SELECT count(*) FROM strategy_entry.execution_permissions
                     WHERE enabled=true AND strategy_version=%s
                       AND strategy_id IN (%s,%s)),
                   (SELECT count(*) FROM control.live_arm_sessions
                     WHERE state='ACTIVE' AND strategy_version=%s
                       AND strategy_id IN (%s,%s)),
                   (SELECT count(*) FROM control.account_live_arm_sessions
                     WHERE state='ACTIVE' AND strategy_version=%s
                       AND strategy_id IN (%s,%s)),
                   (SELECT enabled FROM control.execution_gates
                     WHERE mode='mainnet'),
                   (SELECT reason FROM control.execution_gates
                     WHERE mode='mainnet')""",
            (
                P90_REAL_V3_VERSION, P90_MAIN_ID, P90_SUB_ID,
                P90_REAL_V3_VERSION, P90_MAIN_ID, P90_SUB_ID,
                P90_REAL_V3_VERSION, P90_MAIN_ID, P90_SUB_ID,
            ),
        ).fetchone()
        if p90_arm_facts is not None:
            p90_arm_status.update({
                "execution_permissions": int(p90_arm_facts[0]),
                "live_arm_sessions": int(p90_arm_facts[1]),
                "account_live_arm_sessions": int(p90_arm_facts[2]),
                "gate_enabled": bool(p90_arm_facts[3]),
                "gate_reason": str(p90_arm_facts[4] or ""),
            })
        readiness_operation = latest_real_readiness_operation(
            connection,
            scope_key=P90_REAL_READINESS_SCOPE_KEY,
        )
        readiness_projection = _readiness_operation_json(readiness_operation)
        if (
            readiness_projection is not None
            and str(readiness_projection.get("release_commit") or "")
            != LOADED_RELEASE_COMMIT
        ):
            p90_arm_status["previous_readiness_operation"] = readiness_projection
            readiness_projection = None
        p90_arm_status["readiness_operation"] = readiness_projection
        p90_arm_status["technical_preparation_ready"] = technical_preparation_fresh(
            readiness_projection, LOADED_RELEASE_COMMIT, datetime.now(UTC),
        )
        if readiness_projection is not None:
            operation_state = str(readiness_projection.get("state") or "")
            if operation_state in {
                "REQUESTED",
                "CHECKING",
                "STARTING_SERVICES",
                "RECONCILING",
                "VALIDATING",
            }:
                p90_arm_status["state"] = "PREPARING"
                if "REAL_READINESS_OPERATION_ACTIVE" not in p90_arm_status["blockers"]:
                    p90_arm_status["blockers"].append(
                        "REAL_READINESS_OPERATION_ACTIVE"
                    )
            elif operation_state == "BLOCKED":
                blocker = (
                    "REAL_READINESS_BLOCKED:"
                    + str(readiness_projection.get("blocker_code") or "UNKNOWN")
                )
                if blocker not in p90_arm_status["blockers"]:
                    p90_arm_status["blockers"].append(blocker)
                p90_arm_status["state"] = "BLOCKED"

        clock_account_ids = [
            P90_REAL_MAIN_ACCOUNT_ID,
            P90_REAL_SUB_ACCOUNT_ID,
        ]
        clock_safety_rows = connection.execute(
            """WITH clock_blocks AS (
                   SELECT trading_account_id,max(blocked_at_epoch_ms) AS blocked_at_epoch_ms
                     FROM (
                       SELECT trading_account_id,at_epoch_ms AS blocked_at_epoch_ms
                         FROM runtime.connection_events
                        WHERE trading_account_id=ANY(%s)
                          AND identity_status='PROVEN'
                          AND (
                            (channel='private' AND event='reconnecting'
                             AND details_json::jsonb->>'error'='UnsafeBybitClock')
                            OR
                            (channel='command' AND event='clock_safety_blocked'
                             AND details_json::jsonb->>'error'='UnsafeBybitClock')
                          )
                       UNION ALL
                       SELECT trading_account_id,
                              coalesce(finished_at_epoch_ms,started_at_epoch_ms,requested_at_epoch_ms)
                         FROM runtime.trade_commands
                        WHERE trading_account_id=ANY(%s)
                          AND identity_status='PROVEN'
                          AND error LIKE 'PRE_MUTATION_SAFETY_BLOCK:UnsafeBybitClock%%'
                     ) blocks
                    GROUP BY trading_account_id
                 ),
                 recovered AS (
                   SELECT trading_account_id,max(finished_at_epoch_ms) AS recovered_at_epoch_ms
                     FROM runtime.reconciliation_runs
                    WHERE trading_account_id=ANY(%s)
                      AND identity_status='PROVEN'
                      AND ok=1
                    GROUP BY trading_account_id
                 )
                 SELECT b.trading_account_id,b.blocked_at_epoch_ms,r.recovered_at_epoch_ms
                   FROM clock_blocks b
                   LEFT JOIN recovered r USING(trading_account_id)
                  WHERE r.recovered_at_epoch_ms IS NULL
                     OR r.recovered_at_epoch_ms < b.blocked_at_epoch_ms
                  ORDER BY b.trading_account_id""",
            (clock_account_ids, clock_account_ids, clock_account_ids),
        ).fetchall()
        clock_safety_alerts = [
            {
                "trading_account_id": str(row[0]),
                "account_role": (
                    "MAIN"
                    if str(row[0]) == P90_REAL_MAIN_ACCOUNT_ID
                    else "SUB"
                ),
                "reason": "BYBIT_TIME_PROOF_UNAVAILABLE",
                "blocked_at_epoch_ms": int(row[1]),
                "recovered_at_epoch_ms": (
                    None if row[2] is None else int(row[2])
                ),
                "mutation_sent": False,
            }
            for row in clock_safety_rows
        ]
        # Read-only P90 operator projection. Geometry is not recomputed here:
        # the Dashboard renders the exact active native causal checkpoint.
        def p90_decimal(value: object) -> Decimal | None:
            if value in (None, ""):
                return None
            try:
                result = Decimal(str(value))
            except (ValueError, TypeError):
                return None
            return result if result.is_finite() else None

        p90_expected = {
            P90_MAIN_ID: ("INJUSDT", "LTCUSDT"),
            P90_SUB_ID: ("APTUSDT", "ARBUSDT", "DOTUSDT"),
        }
        p90_binding_rows = connection.execute(
            """SELECT a.strategy_id,b.trading_account_id
                 FROM strategy_entry.strategy_execution_bindings b
                 JOIN strategy_entry.strategy_activations a
                   ON a.activation_id=b.strategy_activation_id
                WHERE a.strategy_id IN (%s,%s)
                  AND a.strategy_version=%s
                  AND a.enabled=true
                  AND b.binding_state='ACTIVE'
                ORDER BY a.strategy_id,b.trading_account_id""",
            (P90_MAIN_ID, P90_SUB_ID, P90_REAL_V3_VERSION),
        ).fetchall()
        p90_bindings: dict[str, list[str]] = {P90_MAIN_ID: [], P90_SUB_ID: []}
        for strategy_id, account_id in p90_binding_rows:
            p90_bindings.setdefault(str(strategy_id), []).append(str(account_id))

        p90_epoch = connection.execute(
            """SELECT epoch_id,source_commit,opened_at
                 FROM strategy_entry.p90l90_real_source_epochs
                WHERE status='ACTIVE'
                ORDER BY opened_at DESC
                LIMIT 1"""
        ).fetchone()
        p90_checkpoint_rows = []
        if p90_epoch is not None:
            p90_checkpoint_rows = connection.execute(
                """SELECT symbol,updated_at,entry_checkpoint_json
                     FROM strategy_entry.p90l90_real_causal_checkpoints
                    WHERE epoch_id=%s
                      AND symbol=ANY(%s)
                    ORDER BY symbol""",
                (
                    str(p90_epoch[0]),
                    sorted(
                        symbol
                        for symbols in p90_expected.values()
                        for symbol in symbols
                    ),
                ),
            ).fetchall()
        p90_checkpoints = {
            str(row[0]): {
                "updated_at": row[1],
                "entry": row[2] if isinstance(row[2], dict) else json.loads(row[2]),
            }
            for row in p90_checkpoint_rows
        }

        # R06's source-only consumer owns the current exact causal geometry.
        # Legacy P90 checkpoint rows above remain historical evidence only.
        # The read-model accepts a projection exclusively when it is bound to
        # the current native source session, loaded consumer release, exact
        # symbol automaton fingerprint and fresh immutable causal timestamp.
        r06_rows = connection.execute(
            """SELECT cp.strategy_id,cp.checked_at,cp.source_session_id,
                      cp.last_publication_id,cp.causal_state
                 FROM strategy_entry.p90_scoped_native_consumer_checkpoints cp
                 JOIN analytics.native_public_trade_source_sessions src
                   ON src.source_session_id=cp.source_session_id
                  AND src.producer_release_commit=cp.producer_release_commit
                  AND src.state='ACTIVE' AND src.ended_at IS NULL
                WHERE cp.strategy_id IN (%s,%s)
                  AND cp.strategy_version=%s
                  AND cp.consumer_release_commit=%s
                ORDER BY cp.checked_at DESC""",
            (P90_MAIN_ID,P90_SUB_ID,P90_REAL_V3_VERSION,LOADED_RELEASE_COMMIT),
        ).fetchall()
        now_r06 = datetime.now(UTC)
        r06_projections: dict[str, dict[str, object]] = {}
        seen_r06_strategies: set[str] = set()
        for strategy_id, checked_at, source_session, publication_id, payload in r06_rows:
            strategy_key = str(strategy_id)
            if strategy_key in seen_r06_strategies:
                continue
            seen_r06_strategies.add(strategy_key)
            if (
                not isinstance(checked_at, datetime)
                or checked_at.utcoffset() is None
                or not 0 <= (now_r06 - checked_at.astimezone(UTC)).total_seconds() <= 15
                or not isinstance(payload, dict)
                or payload.get("version") != 1
            ):
                continue
            by_symbol = payload.get("by_symbol")
            projections = payload.get("operator_geometry")
            if not isinstance(by_symbol, dict) or not isinstance(projections, dict):
                continue
            for symbol in p90_expected[strategy_key]:
                state = by_symbol.get(symbol)
                geometry = projections.get(symbol)
                if not isinstance(state, dict) or not isinstance(geometry, dict):
                    continue
                try:
                    at = datetime.fromisoformat(str(geometry.get("effective_at")))
                    previous_at = datetime.fromisoformat(str(state.get("previous_at")))
                except (ValueError, TypeError):
                    continue
                if (
                    at.utcoffset() != timedelta(0)
                    or previous_at.utcoffset() != timedelta(0)
                    or geometry.get("geometry_fingerprint")
                       != state.get("geometry_fingerprint")
                    or str(geometry.get("effective_at")) != str(state.get("geometry_at"))
                    or not 0 <= (now_r06 - at).total_seconds() <= 15 * 60
                    or not 0 <= (now_r06 - previous_at).total_seconds() <= 15
                    or p90_decimal(state.get("previous_price")) is None
                ):
                    continue
                r06_projections[symbol] = {
                    "updated_at": checked_at,
                    "entry": {
                        "previous_price": state["previous_price"],
                        "geometry": geometry,
                    },
                    "source_session_id": str(source_session),
                    "publication_id": publication_id,
                    "previous_at": state["previous_at"],
                }

        p90_account_for_symbol: dict[str, str | None] = {}
        p90_strategy_for_symbol: dict[str, str] = {}
        for strategy_id, symbols in p90_expected.items():
            accounts_for_strategy = p90_bindings.get(strategy_id, [])
            account_id = (
                accounts_for_strategy[0]
                if len(accounts_for_strategy) == 1
                else None
            )
            for symbol in symbols:
                p90_strategy_for_symbol[symbol] = strategy_id
                p90_account_for_symbol[symbol] = account_id

        p90_accounts = sorted(
            {
                account_id
                for account_id in p90_account_for_symbol.values()
                if account_id is not None
            }
        )
        # Each displayed Exchange position requires a fresh terminal signed
        # Bybit account generation. Missing/FAILED/stale means UNKNOWN, not FLAT.
        generation_rows = connection.execute(
            """SELECT DISTINCT ON (trading_account_id)
                      trading_account_id,state,identity_status,completed_at
                 FROM runtime.account_state_generations
                WHERE trading_account_id=ANY(%s)
                  AND state IN ('COMPLETE','FAILED')
                ORDER BY trading_account_id,started_at DESC,generation_id DESC""",
            (p90_accounts,),
        ).fetchall() if p90_accounts else []
        inventory_checked_at = datetime.now(UTC)
        p90_verified_accounts = {
            str(row[0]) for row in generation_rows
            if row[1] == "COMPLETE"
            and row[2] == "PROVEN"
            and isinstance(row[3], datetime)
            and row[3].utcoffset() is not None
            and 0 <= (
                inventory_checked_at - row[3].astimezone(UTC)
            ).total_seconds() <= 15
        }
        p90_position_rows = []
        if p90_verified_accounts:
            p90_position_rows = connection.execute(
                """SELECT trading_account_id,symbol,position_idx,side,size,entry_price,
                          leverage,refreshed_at_epoch_ms,payload_json
                     FROM runtime.hot_positions
                    WHERE trading_account_id=ANY(%s)
                      AND identity_status='PROVEN'
                      AND nullif(size,'')::numeric <> 0
                    ORDER BY trading_account_id,symbol,position_idx""",
                (sorted(p90_verified_accounts),),
            ).fetchall()
        p90_ownership_rows = connection.execute(
            """SELECT o.trading_account_id,o.symbol,o.position_idx,o.side,
                      o.strategy_id,o.actual_avg_fill,o.actual_qty,
                      coalesce((
                          SELECT sum(e.exec_fee::numeric)
                            FROM jsonb_array_elements_text(o.execution_ids) AS xid(exec_id)
                            JOIN runtime.executions e ON e.exec_id=xid.exec_id
                           WHERE e.trading_account_id=o.trading_account_id
                             AND e.identity_status='PROVEN'
                      ),0) AS entry_fee_actual
                 FROM runtime.position_ownership o
                WHERE o.state='OPEN'
                  AND o.close_link_status='OPEN'
                  AND o.strategy_id IN (%s,%s)
                  AND o.strategy_version=%s
                  AND o.identity_status='PROVEN'""",
            (P90_MAIN_ID, P90_SUB_ID, P90_REAL_V3_VERSION),
        ).fetchall()
        # A current Exchange position is real, but is not automatically a
        # StrategyPosition. A unique exact ownership link is required before
        # the Strategy rail can display it as OPEN or calculate Strategy PnL.
        p90_ownership_by_key: dict[
            tuple[str, str, int, str], list[tuple[object, ...]]
        ] = {}
        for owner in p90_ownership_rows:
            owner_key = (
                str(owner[0]), str(owner[1]), int(owner[2] or 0), str(owner[3])
            )
            p90_ownership_by_key.setdefault(owner_key, []).append(owner)
        p90_ownership_fees: dict[tuple[str, str, int, str], float] = {}
        p90_positions_by_symbol: dict[str, list[tuple[object, ...]]] = {}
        p90_external_symbols: set[str] = set()
        for row in p90_position_rows:
            symbol = str(row[1])
            account = str(row[0])
            if p90_account_for_symbol.get(symbol) != account:
                continue
            key = (account, symbol, int(row[2] or 0), str(row[3]))
            exact_owners = p90_ownership_by_key.get(key, [])
            matched = matches_reconciled_strategy_cycle(
                owners=exact_owners,
                expected_strategy=p90_strategy_for_symbol[symbol],
                current_quantity=row[4],
                current_avg_fill=row[5],
            )
            if not matched:
                # This may be a manual/unowned Exchange position, or a
                # partially closed/replaced cycle awaiting exact attribution.
                # Never adopt it into Strategy from symbol/side alone.
                p90_external_symbols.add(symbol)
                continue
            p90_ownership_fees[key] = float(exact_owners[0][7] or 0)
            p90_positions_by_symbol.setdefault(symbol, []).append(row)

        # Presentation-only freshness boundary. The historic causal epoch is
        # not advanced by R06's source-only producer; never show its old H9/L5-3
        # as a current Entry candidate or substitute an old previous_price for
        # the current shared MarketPublication ticker.
        p90_geometry_clock = datetime.now(UTC)
        p90_geometry_max_age_seconds = 15 * 60
        p90_items: list[dict[str, object]] = []
        for strategy_id in (P90_MAIN_ID, P90_SUB_ID):
            for symbol in p90_expected[strategy_id]:
                account_id = p90_account_for_symbol.get(symbol)
                legacy_checkpoint = p90_checkpoints.get(symbol)
                live_checkpoint = r06_projections.get(symbol)
                checkpoint = live_checkpoint or legacy_checkpoint
                checkpoint_at = checkpoint.get("updated_at") if checkpoint else None
                checkpoint_age_seconds: float | None = None
                if (
                    isinstance(checkpoint_at, datetime)
                    and checkpoint_at.tzinfo is not None
                    and checkpoint_at.utcoffset() is not None
                ):
                    checkpoint_age_seconds = (
                        p90_geometry_clock - checkpoint_at.astimezone(UTC)
                    ).total_seconds()
                geometry_fresh = (
                    checkpoint_age_seconds is not None
                    and 0 <= checkpoint_age_seconds <= p90_geometry_max_age_seconds
                )
                entry = checkpoint.get("entry", {}) if checkpoint and geometry_fresh else {}
                geometry = entry.get("geometry") if isinstance(entry, dict) else {}
                geometry = geometry if isinstance(geometry, dict) else {}
                ticker = tickers.get(symbol) or {}
                current_price = p90_decimal(
                    ticker.get("last_price") or ticker.get("mark_price")
                )
                current_price_source = (
                    "MARKET_PUBLICATION" if current_price is not None else "UNAVAILABLE"
                )
                if current_price is None and geometry_fresh:
                    current_price = p90_decimal(
                        entry.get("previous_price") if isinstance(entry, dict) else None
                    )
                    if current_price is not None:
                        current_price_source = (
                            "R06_NATIVE_PUBLIC_TRADE" if live_checkpoint is not None
                            else "FRESH_CAUSAL_CHECKPOINT"
                        )

                candidates: list[dict[str, object]] = []
                for side, edge_key, depth_key in (
                    ("LONG", "l53_low_raw", "long_depth_pct"),
                    ("SHORT", "l53_high_raw", "short_depth_pct"),
                ):
                    depth = p90_decimal(geometry.get(depth_key))
                    edge = p90_decimal(geometry.get(edge_key))
                    if (
                        depth is None
                        or edge is None
                        or edge <= 0
                        or current_price is None
                    ):
                        continue
                    if side == "LONG":
                        distance = max(
                            Decimal("0"),
                            (current_price - edge) / edge * Decimal("100"),
                        )
                    else:
                        distance = max(
                            Decimal("0"),
                            (edge - current_price) / edge * Decimal("100"),
                        )
                    candidates.append(
                        {
                            "side": side,
                            "entry_price": str(edge),
                            "distance_pct": str(distance),
                            "depth_pct": str(depth),
                        }
                    )
                candidates.sort(
                    key=lambda item: Decimal(str(item["distance_pct"]))
                )
                nearest = candidates[0] if candidates else None

                h9_5m_low = p90_decimal(geometry.get("h9_5m_low_raw"))
                h9_5m_high = p90_decimal(geometry.get("h9_5m_high_raw"))
                h9_15m_low = p90_decimal(geometry.get("h9_15m_low_raw"))
                h9_15m_high = p90_decimal(geometry.get("h9_15m_high_raw"))
                h9_distances: dict[str, object] | None = None
                if (
                    current_price is not None
                    and h9_5m_low is not None
                    and h9_5m_low > 0
                    and h9_15m_low is not None
                    and h9_15m_low > 0
                    and h9_5m_high is not None
                    and h9_5m_high > 0
                    and h9_15m_high is not None
                    and h9_15m_high > 0
                ):
                    h9_long_edge = min(h9_5m_low, h9_15m_low)
                    h9_short_edge = max(h9_5m_high, h9_15m_high)
                    h9_distances = {
                        "long_edge": str(h9_long_edge),
                        "short_edge": str(h9_short_edge),
                        "long_distance_pct": str(
                            abs(current_price - h9_long_edge)
                            / h9_long_edge
                            * Decimal("100")
                        ),
                        "short_distance_pct": str(
                            abs(h9_short_edge - current_price)
                            / h9_short_edge
                            * Decimal("100")
                        ),
                        "long_exact_alignment": h9_5m_low == h9_15m_low,
                        "short_exact_alignment": h9_5m_high == h9_15m_high,
                    }

                exact_positions = p90_positions_by_symbol.get(symbol, [])
                position_payload: dict[str, object] | None = None
                if len(exact_positions) == 1:
                    row = exact_positions[0]
                    raw = row[8] if isinstance(row[8], dict) else json.loads(row[8])
                    side = str(row[3])
                    entry_price = float(row[5] or 0)
                    quantity = float(row[4] or 0)
                    ticker = tickers.get(symbol) or {}
                    executable = (
                        ticker.get("bid_price")
                        if side == "Buy"
                        else ticker.get("ask_price")
                    )
                    executable_value = float(
                        executable
                        or ticker.get("last_price")
                        or ticker.get("mark_price")
                        or raw.get("markPrice")
                        or 0
                    )
                    fee_key = (
                        str(row[0]),
                        symbol,
                        int(row[2] or 0),
                        side,
                    )
                    actual_entry_fee = p90_ownership_fees.get(fee_key)
                    entry_fee = (
                        actual_entry_fee
                        if actual_entry_fee is not None
                        else (
                            entry_price
                            * quantity
                            * REAL_IMMEDIATE_CLOSE_FEE_RATE
                        )
                    )
                    direction_sign = 1.0 if side == "Buy" else -1.0
                    take_profit_price = float(raw.get("takeProfit") or 0)
                    stop_loss_price = float(raw.get("stopLoss") or 0)
                    trailing_distance = float(raw.get("trailingStop") or 0)

                    def protection_move_pct(target: float) -> float | None:
                        if entry_price <= 0 or target <= 0:
                            return None
                        return direction_sign * (
                            target / entry_price - 1.0
                        ) * 100.0

                    def protection_net_usdt(target: float) -> float | None:
                        if entry_price <= 0 or quantity <= 0 or target <= 0:
                            return None
                        gross_at_target = (
                            (target - entry_price) * quantity
                            if side == "Buy"
                            else (entry_price - target) * quantity
                        )
                        exit_fee_at_target = (
                            target
                            * quantity
                            * REAL_IMMEDIATE_CLOSE_FEE_RATE
                        )
                        return gross_at_target - entry_fee - exit_fee_at_target

                    net = None
                    if entry_price > 0 and quantity > 0 and executable_value > 0:
                        gross = (
                            (executable_value - entry_price) * quantity
                            if side == "Buy"
                            else (entry_price - executable_value) * quantity
                        )
                        net = (
                            gross
                            - entry_fee
                            - (
                                executable_value
                                * quantity
                                * REAL_IMMEDIATE_CLOSE_FEE_RATE
                            )
                        )
                    position_payload = {
                        "side": side,
                        "size": str(row[4]),
                        "entry_price": str(row[5]),
                        "leverage": str(row[6]),
                        "refreshed_at_epoch_ms": int(row[7] or 0),
                        "mark_price": str(
                            ticker.get("mark_price")
                            or ticker.get("last_price")
                            or raw.get("markPrice")
                            or ""
                        ),
                        "executable_close_price": (
                            None if executable_value <= 0 else str(executable_value)
                        ),
                        "current_move_pct": protection_move_pct(executable_value),
                        "net_pnl_to_close": net,
                        "pnl_basis": (
                            "AFTER_COMMISSIONS_ACTUAL_ENTRY_FEE"
                            if actual_entry_fee is not None
                            else "AFTER_COMMISSIONS_ESTIMATED_ENTRY_FEE"
                        ),
                        "take_profit_price": (
                            None if take_profit_price <= 0 else str(take_profit_price)
                        ),
                        "take_profit_move_pct": protection_move_pct(
                            take_profit_price
                        ),
                        "take_profit_expected_net_usdt": protection_net_usdt(
                            take_profit_price
                        ),
                        "stop_loss_price": (
                            None if stop_loss_price <= 0 else str(stop_loss_price)
                        ),
                        "stop_loss_move_pct": protection_move_pct(stop_loss_price),
                        "stop_loss_expected_net_usdt": protection_net_usdt(
                            stop_loss_price
                        ),
                        "trailing_armed": trailing_distance > 0,
                        "trailing_distance": (
                            None if trailing_distance <= 0 else str(trailing_distance)
                        ),
                        "trailing_distance_pct": (
                            None
                            if trailing_distance <= 0 or entry_price <= 0
                            else trailing_distance / entry_price * 100.0
                        ),
                        "protection_net_basis": (
                            "AFTER_COMMISSIONS_ACTUAL_ENTRY_FEE_NO_FUNDING"
                            if actual_entry_fee is not None
                            else "AFTER_COMMISSIONS_ESTIMATED_ENTRY_FEE_NO_FUNDING"
                        ),
                    }

                if account_id not in p90_verified_accounts:
                    position_payload = None
                    state = "ACCOUNT_UNVERIFIED"
                    rank = 1
                elif position_payload is not None:
                    state = "OPEN"
                    rank = 0
                elif symbol in p90_external_symbols:
                    state = "EXTERNAL"
                    rank = 1
                elif not geometry_fresh:
                    state = "STALE"
                    rank = 2
                elif (
                    nearest is not None
                    and Decimal(str(nearest["distance_pct"])) < Decimal("0.5")
                ):
                    state = "NEAR"
                    rank = 1
                else:
                    state = "FAR"
                    rank = 2
                p90_items.append(
                    {
                        "symbol": symbol,
                        "strategy_id": strategy_id,
                        "trading_account_id": account_id,
                        "binding_ready": account_id is not None,
                        "state": state,
                        "rank": rank,
                        "account_inventory_verified": (
                            account_id in p90_verified_accounts
                        ),
                        "external_position_present": (
                            symbol in p90_external_symbols
                        ),
                        "position_attribution": (
                            "INVENTORY_UNKNOWN"
                            if account_id not in p90_verified_accounts
                            else (
                                "EXACT_STRATEGY_OWNED" if position_payload is not None
                                else (
                                    "EXCHANGE_UNATTRIBUTED"
                                    if symbol in p90_external_symbols
                                    else "NO_CURRENT_EXCHANGE_POSITION"
                                )
                            )
                        ),
                        "current_price": (
                            None if current_price is None else str(current_price)
                        ),
                        "nearest_entry": nearest,
                        "entry_candidates": candidates,
                        "h9_distances": h9_distances,
                        "geometry": {
                            "effective_at": geometry.get("effective_at"),
                            "working_width_pct": geometry.get("working_width_pct"),
                            "previous_seven_day_median": geometry.get(
                                "previous_seven_day_median"
                            ),
                        },
                        "checkpoint_updated_at": (
                            None if checkpoint_at is None else checkpoint_at.isoformat()
                        ),
                        "checkpoint_age_seconds": checkpoint_age_seconds,
                        "geometry_fresh": geometry_fresh,
                        "geometry_source": (
                            "R06_EXACT_ATOMIC_CAUSAL_STATE" if live_checkpoint is not None
                            else "P90_CAUSAL_CHECKPOINT"
                        ),
                        "current_price_source": current_price_source,
                        "current_price_publication_id": ticker.get("publication_id"),
                        "current_price_native_publication_id": (
                            live_checkpoint.get("publication_id")
                            if current_price_source == "R06_NATIVE_PUBLIC_TRADE"
                            and live_checkpoint is not None else None
                        ),
                        "current_price_source_time_max": (
                            live_checkpoint.get("previous_at")
                            if current_price_source == "R06_NATIVE_PUBLIC_TRADE"
                            and live_checkpoint is not None
                            else ticker.get("source_time_max")
                        ),
                        "source_epoch_id": (
                            live_checkpoint["source_session_id"]
                            if live_checkpoint is not None
                            else (None if p90_epoch is None else str(p90_epoch[0]))
                        ),
                        "source_commit": (
                            None if p90_epoch is None else str(p90_epoch[1])
                        ),
                        "position": position_payload,
                    }
                )
        p90_items.sort(
            key=lambda item: (
                int(item["rank"]),
                Decimal(
                    str(
                        (item.get("nearest_entry") or {}).get(
                            "distance_pct", "999999"
                        )
                    )
                ),
                str(item["symbol"]),
            )
        )
        p90_rail = {
            "threshold_pct": "0.5",
            "items": p90_items,
            "source_epoch_id": (
                None if p90_epoch is None else str(p90_epoch[0])
            ),
            "source_commit": (
                None if p90_epoch is None else str(p90_epoch[1])
            ),
        }

        wallet = connection.execute(
            """SELECT refreshed_at_epoch_ms,total_equity,wallet_balance,
                      available_balance,payload_json
                 FROM runtime.wallet_latest
                WHERE singleton=1
                  AND trading_account_id=%s
                  AND identity_status='PROVEN'""",
            (TRADING_ACCOUNT_ID,),
        ).fetchone()
        rows = connection.execute(
            """SELECT symbol,position_idx,side,size,entry_price,leverage,
                      refreshed_at_epoch_ms,payload_json
                 FROM runtime.hot_positions
                WHERE trading_account_id=%s
                  AND identity_status='PROVEN'
                ORDER BY symbol""",
            (TRADING_ACCOUNT_ID,),
        ).fetchall()
        ownership_rows = []
        if connection.execute("SELECT to_regclass('runtime.position_ownership')").fetchone()[0]:
            ownership_rows = connection.execute(
                """SELECT o.symbol,o.position_idx,o.side,o.strategy_id,o.strategy_version,c.name,
                      o.actual_avg_fill,o.actual_qty,
                      coalesce((
                          SELECT sum(e.exec_fee::numeric)
                            FROM jsonb_array_elements_text(o.execution_ids) AS xid(exec_id)
                            JOIN runtime.executions e
                              ON e.exec_id=xid.exec_id
                             AND (
                                  o.trading_account_id=%s
                                  AND o.identity_status='PROVEN'
                                  AND e.trading_account_id=%s
                                  AND e.identity_status='PROVEN'
                             )
                      ),0) AS entry_fee_actual
                   FROM runtime.position_ownership o
                   LEFT JOIN strategy_entry.strategy_cards c
                     ON c.strategy_id=o.strategy_id AND c.strategy_version=o.strategy_version
                   WHERE o.state='OPEN'
                     AND o.close_link_status='OPEN'
                     AND (
                          (o.trading_account_id=%s AND o.identity_status='PROVEN')
                     )
                   ORDER BY o.created_at DESC""",
                (TRADING_ACCOUNT_ID, TRADING_ACCOUNT_ID, TRADING_ACCOUNT_ID),
            ).fetchall()
        strategy_name_rows = connection.execute(
            "SELECT strategy_id,strategy_version,name FROM strategy_entry.strategy_cards"
        ).fetchall()
        trailing_rows = connection.execute(
            """SELECT DISTINCT ON (symbol) symbol,payload_json,exchange_updated_ms
                 FROM runtime.hot_orders
                WHERE payload_json::jsonb->>'stopOrderType'='TrailingStop'
                  AND trading_account_id=%s
                  AND identity_status='PROVEN'
                ORDER BY symbol,exchange_updated_ms DESC""",
            (TRADING_ACCOUNT_ID,),
        ).fetchall()
        pending_order_rows = connection.execute(
            """SELECT symbol,side,qty,price,leaves_qty,
                      refreshed_at_epoch_ms,payload_json
                 FROM runtime.hot_orders
                WHERE order_status IN ('New','PartiallyFilled','Untriggered')
                  AND COALESCE(payload_json::jsonb->>'reduceOnly','false') <> 'true'
                  AND COALESCE(payload_json::jsonb->>'closeOnTrigger','false') <> 'true'
                  AND COALESCE(payload_json::jsonb->>'orderType','') = 'Limit'
                  AND trading_account_id=%s
                  AND identity_status='PROVEN'
                ORDER BY exchange_updated_ms DESC""",
            (TRADING_ACCOUNT_ID,),
        ).fetchall()
        settings = connection.execute(
            """SELECT stake_usdt,leverage,enabled_symbols_json,entry_offset_pct,
            entry_limit_ttl_seconds,auto_profit_protection,auto_trailing_stop,
            trailing_distance_pct,entry_policy,updated_at_epoch_ms
            FROM runtime.trade_settings WHERE singleton=1"""
        ).fetchone()
        gate = connection.execute(
            "SELECT enabled,reason FROM control.execution_gates WHERE mode='mainnet'"
        ).fetchone()
        rearm = live_rearm_readiness(connection)
        command_accounts = p90_accounts or [TRADING_ACCOUNT_ID]
        commands = connection.execute(
            """SELECT command_id,command_type,symbol,state,requested_at_epoch_ms,error
                 FROM runtime.trade_commands
                WHERE trading_account_id=ANY(%s)
                  AND identity_status='PROVEN'
                ORDER BY requested_at_epoch_ms DESC
                LIMIT 20""",
            (command_accounts,),
        ).fetchall()
        owner_full_contour_row = connection.execute(
            """SELECT run_id,requested_at,requested_by,symbol,direction,
                      strategy_id,trading_account_id,state,signal_id,
                      strategy_attempt_id,entry_decision_id,
                      entry_execution_request_id,entry_command_id,
                      strategy_position_id,error,completed_at,updated_at
                 FROM control.owner_full_contour_diagnostic_runs
                ORDER BY requested_at DESC,run_id DESC
                LIMIT 1"""
        ).fetchone()
        # Read-only fail-closed projection of durable gate/session state.
        release_arm_rows = connection.execute(
            """SELECT strategy_id, symbol, release_commit
                 FROM control.live_arm_sessions
                WHERE state='ACTIVE'
                ORDER BY strategy_id, symbol"""
        ).fetchall()
        gate_release_row = connection.execute(
            "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
        ).fetchone()
        recent_not_ready_rows = connection.execute(
            """SELECT count(*), max(decided_at)
                 FROM strategy_entry.entry_decisions
                WHERE reason='REAL_EXECUTION_SELECTED_BUT_NOT_ARM_READY'
                  AND decided_at >= now() - interval '30 minutes'"""
        ).fetchone()
        release_incident_rows = connection.execute(
            """SELECT incident_id,release_commit,reason,affected,
                      detected_at,last_checked_at
                 FROM control.release_arm_incidents
                WHERE state='OPEN' AND release_commit=%s
                ORDER BY detected_at DESC
                LIMIT 20""",
            (LOADED_RELEASE_COMMIT,),
        ).fetchall()
        # Dashboard-only projection of durable EntryDecision refusals (no policy evaluation).
        entry_refusal_rows = connection.execute(
            """SELECT s.symbol,d.decision_code,d.reason,d.decided_at,
                      d.entry_decision_id,s.signal_id
                 FROM strategy_entry.entry_decisions d
                 JOIN strategy_entry.strategy_signals s ON s.signal_id=d.signal_id
                WHERE d.decision_code <> 'ACCEPTED'
                  AND d.decided_at >= now() - interval '24 hours'
                ORDER BY d.decided_at DESC
                LIMIT 501"""
        ).fetchall()
        critical_fault_rows = connection.execute(
            """SELECT f.fault_id,f.fault_code,f.severity,f.detected_at,f.payload,p.state
               FROM runtime.lifecycle_faults f
               LEFT JOIN runtime.position_ownership p
                 ON p.position_id=NULLIF(f.exact_ids->>'strategy_position_id','')
               WHERE f.state='OPEN' AND f.severity='CRITICAL'
               ORDER BY f.detected_at DESC
               LIMIT 20"""
        ).fetchall()
        bybit_entry_log_rows = connection.execute(
            """SELECT c.command_id,c.symbol,
                c.payload_json::jsonb->>'side',
                c.payload_json::jsonb->>'strategy_id',
                c.payload_json::jsonb->>'strategy_version',
                c.payload_json::jsonb->>'price',
                c.payload_json::jsonb->'initial_protection'->>'stop_loss_pct',
                c.payload_json::jsonb->'initial_protection'->>'take_profit_price',
                c.state,c.requested_at_epoch_ms,c.error,
                c.result_json::jsonb->'result'->>'orderId',
                e.state,e.reason,e.occurred_at,
                h.order_status,h.updated_at_epoch_ms,
                h.payload_json::jsonb->>'cumExecQty',
                h.payload_json::jsonb->>'price',
                h.payload_json::jsonb->>'stopLoss',
                h.payload_json::jsonb->>'takeProfit',
                COALESCE(x.fill_count,0),
                COALESCE(x.fill_qty,0),
                x.avg_fill_price
            FROM runtime.trade_commands c
            LEFT JOIN LATERAL (
                SELECT state,reason,occurred_at
                FROM strategy_entry.execution_request_state_events
                WHERE execution_request_id =
                      c.payload_json::jsonb->>'execution_request_id'
                ORDER BY occurred_at DESC
                LIMIT 1
            ) e ON true
            LEFT JOIN LATERAL (
                SELECT order_status,updated_at_epoch_ms,payload_json
                FROM runtime.exchange_order_history h
                WHERE order_id =
                      c.result_json::jsonb->'result'->>'orderId'
                  AND (
                       c.identity_status='PROVEN'
                       AND h.trading_account_id=c.trading_account_id
                       AND h.identity_status='PROVEN'
                  )
                ORDER BY updated_at_epoch_ms DESC
                LIMIT 1
            ) h ON true
            LEFT JOIN LATERAL (
                SELECT count(*) AS fill_count,
                       COALESCE(sum(exec_qty::numeric),0) AS fill_qty,
                       CASE
                           WHEN sum(exec_qty::numeric) > 0
                           THEN sum(exec_qty::numeric * exec_price::numeric)
                                / sum(exec_qty::numeric)
                           ELSE NULL
                       END AS avg_fill_price
                FROM runtime.executions x
                WHERE order_id =
                      c.result_json::jsonb->'result'->>'orderId'
                  AND (
                       c.identity_status='PROVEN'
                       AND x.trading_account_id=c.trading_account_id
                       AND x.identity_status='PROVEN'
                  )
            ) x ON true
            WHERE c.command_type='entry'
              AND c.trading_account_id=ANY(%s)
              AND c.identity_status='PROVEN'
            ORDER BY c.requested_at_epoch_ms DESC
            LIMIT 100""",
            (command_accounts,),
        ).fetchall()
        supervisor_rows = []
        if connection.execute("SELECT to_regclass('supervisor.snapshots')").fetchone()[0]:
            supervisor_rows = connection.execute("""SELECT DISTINCT ON (symbol)
                symbol,observed_at_epoch_ms,state,shadow_action,snapshot_json
                FROM supervisor.snapshots ORDER BY symbol,observed_at_epoch_ms DESC""").fetchall()
        exact_exit_rows = []
        p90_exact_exit_rows = []
        has_exact_exit_table = bool(
            connection.execute("SELECT to_regclass('runtime.position_exit_attribution')").fetchone()[0]
        )
        if has_exact_exit_table:
            exact_exit_rows = connection.execute(
                """SELECT a.position_id,a.trade_id,o.symbol,o.side,a.closed_at,
                a.actual_exit_qty,a.actual_exit_avg_fill,a.exit_owner,
                a.exit_mechanism,a.gross_pnl,a.entry_fee_actual,a.exit_fee_actual,
                a.actual_net_without_funding,a.actual_net_pnl,
                a.entry_to_exit_price_move_pct,a.exit_execution_ids,
                a.economics_completeness,a.link_status,
                o.identity_status,o.trading_account_id
                FROM runtime.position_exit_attribution a
                JOIN runtime.position_ownership o USING(position_id,trade_id)
                WHERE a.link_status='EXACT'
                  AND (
                       (o.trading_account_id=%s AND o.identity_status='PROVEN')
                       OR o.identity_status='LEGACY_UNKNOWN'
                  )
                ORDER BY a.closed_at DESC LIMIT %s""",
                (TRADING_ACCOUNT_ID, 1000 if include_history else 20),
            ).fetchall()
            p90_exact_exit_rows = connection.execute(
                """SELECT a.position_id,a.trade_id,o.symbol,o.side,a.closed_at,
                a.actual_exit_qty,a.actual_exit_avg_fill,a.exit_owner,
                a.exit_mechanism,a.gross_pnl,a.entry_fee_actual,a.exit_fee_actual,
                a.actual_net_without_funding,a.actual_net_pnl,
                a.entry_to_exit_price_move_pct,a.exit_execution_ids,
                a.economics_completeness,a.link_status,
                o.identity_status,o.trading_account_id,
                o.strategy_id,o.strategy_version
                FROM runtime.position_exit_attribution a
                JOIN runtime.position_ownership o USING(position_id,trade_id)
                WHERE a.link_status='EXACT'
                  AND o.identity_status='PROVEN'
                  AND (
                       (o.strategy_id=%s AND o.strategy_version=%s)
                       OR
                       (o.strategy_id=%s AND o.strategy_version=%s)
                  )
                ORDER BY a.closed_at DESC LIMIT %s""",
                (
                    P90_MAIN_ID,
                    P90_REAL_V3_VERSION,
                    P90_SUB_ID,
                    P90_REAL_V3_VERSION,
                    1000 if include_history else 20,
                ),
            ).fetchall()
        # Exchange-evidenced closures without StrategyPosition ownership.
        # Exchange-evidenced recovered cycles are an operator-ledger source.
        # They stay visible as RECOVERED_UNOWNED without inventing account ownership.
        recovered_closed_rows = connection.execute(
            """SELECT rc.reservation_id,rc.symbol,rc.side,rc.actual_qty,rc.exit_vwap,
                      rc.entry_fee_actual,rc.exit_fee_actual,rc.gross_pnl,
                      rc.net_without_funding,rc.evidence,rc.recovered_at
                 FROM runtime.recovered_closed_entry_cycles rc
                ORDER BY rc.recovered_at DESC LIMIT %s""",
            (1000 if include_history else 40,),
        ).fetchall()
        control_entry_rows = connection.execute(
            """SELECT c.command_id,c.symbol,c.payload_json,e.order_id,e.exec_id,
                      e.side,e.exec_qty,e.exec_price,e.exec_fee,e.exec_time_ms,
                c.identity_status,c.trading_account_id
               FROM runtime.trade_commands c
               JOIN runtime.executions e
                 ON e.order_id = c.result_json::jsonb->'result'->>'orderId'
               WHERE c.command_type='entry' AND c.state='completed'
                 AND c.payload_json::jsonb->>'source'='owner_controlled_live_test'
                 AND (
                      (c.trading_account_id=%s AND c.identity_status='PROVEN'
                       AND e.trading_account_id=%s AND e.identity_status='PROVEN')
                      OR
                      (c.identity_status='LEGACY_UNKNOWN'
                       AND c.trading_account_id IS NULL
                       AND e.identity_status='LEGACY_UNKNOWN'
                       AND e.trading_account_id IS NULL)
                 )
               ORDER BY e.exec_time_ms DESC LIMIT %s""",
            (TRADING_ACCOUNT_ID, TRADING_ACCOUNT_ID, 1000 if include_history else 40),
        ).fetchall()
        control_exit_rows = connection.execute(
            """SELECT e.symbol,e.order_id,e.exec_id,e.side,e.exec_qty,
                      e.exec_price,e.exec_fee,e.exec_time_ms,e.payload_json,
                      e.identity_status,e.trading_account_id
               FROM runtime.executions e
               WHERE (e.payload_json::jsonb->>'closedSize')::numeric > 0
                 AND (
                      (e.trading_account_id=%s AND e.identity_status='PROVEN')
                      OR e.identity_status='LEGACY_UNKNOWN'
                 )
               ORDER BY e.exec_time_ms DESC LIMIT %s""",
            (TRADING_ACCOUNT_ID, 3000 if include_history else 120),
        ).fetchall()
        execution_rows = []
        if include_history and not has_exact_exit_table:
            execution_rows = connection.execute(
                """SELECT symbol,side,exec_price,exec_qty,exec_fee,
                          exec_time_ms,order_id,payload_json,
                          identity_status,trading_account_id
                     FROM (
                         SELECT symbol,side,exec_price,exec_qty,exec_fee,
                                exec_time_ms,order_id,payload_json,
                                identity_status,trading_account_id
                           FROM runtime.executions
                          WHERE (
                               (trading_account_id=%s AND identity_status='PROVEN')
                               OR identity_status='LEGACY_UNKNOWN'
                          )
                          ORDER BY exec_time_ms DESC
                          LIMIT 5000
                     ) AS recent_executions
                    ORDER BY exec_time_ms ASC""",
                (TRADING_ACCOUNT_ID,),
            ).fetchall()
        lifecycle_rows = []
        if include_history and connection.execute(
            "SELECT to_regclass('analyst.trade_lifecycles')"
        ).fetchone()[0]:
            lifecycle_rows = connection.execute(
                """SELECT l.trade_id,l.position_id,l.symbol,l.side,
                          l.strategy_id,l.strategy_version,l.opened_at,l.closed_at,
                          l.lifecycle_state,l.data_completeness,l.diagnosis_class,
                          l.actual_net_pnl,l.lifecycle_json,l.actual_net_without_funding,
                          l.bot_instance_id,l.entry_command_id,l.geometry_handoff_id
                     FROM analyst.trade_lifecycles l
                     JOIN runtime.position_ownership o
                       ON o.position_id=l.position_id
                    WHERE (
                         (o.trading_account_id=%s AND o.identity_status='PROVEN')
                    )
                    ORDER BY l.closed_at DESC NULLS LAST
                    LIMIT 500""",
                (TRADING_ACCOUNT_ID,),
            ).fetchall()
        market_context = None
        if connection.execute(
            "SELECT to_regclass('mayak_v2.shared_market_contexts')"
        ).fetchone()[0]:
            market_context = connection.execute(
                """SELECT market_context_id,observed_at,mayak_version,schema_version,
                data_quality,payload FROM mayak_v2.shared_market_contexts
                WHERE market_source_id=%s
                ORDER BY observed_at DESC LIMIT 1""",
                (BYBIT_PUBLIC_MARKET_SOURCE_ID,),
            ).fetchone()
        session_row = connection.execute("""SELECT changed_at_epoch_ms FROM runtime.trade_settings_history
            WHERE new_settings->>'entry_policy'='m3_full_live_v1'
            ORDER BY changed_at_epoch_ms DESC LIMIT 1""").fetchone()
        session_start_ms = int(session_row[0]) if session_row else 0
        funnel_rows = connection.execute("""SELECT decided_at_epoch_ms,decision,reason,
            details_json,entry_policy FROM runtime.entry_decisions
            WHERE decided_at_epoch_ms >= LEAST(%s,%s)""",
            (session_start_ms or int(time.time()*1000), int((time.time()-86400)*1000))).fetchall()
    trailing_by_symbol = {str(row[0]): (json.loads(row[1]), row[2]) for row in trailing_rows}
    supervisor_by_symbol = {
        str(row[0]): {
            "observed_at_epoch_ms": row[1],
            "state": row[2],
            "shadow_action": row[3],
            "snapshot": row[4],
        }
        for row in supervisor_rows
    }
    wallet_raw = json.loads(wallet[4]) if wallet else {}
    wallet_usdt = next(
        (coin for coin in wallet_raw.get("coin", []) if coin.get("coin") == "USDT"), {}
    )
    reserved_for_orders = wallet_raw.get("totalOrderIM") or wallet_usdt.get("totalOrderIM") or "0"
    reserved_for_positions = (
        wallet_raw.get("totalPositionIM") or wallet_usdt.get("totalPositionIM") or "0"
    )
    ownership_candidates: dict[
        tuple[str, int, str], list[tuple[object, ...]]
    ] = {}
    for owner in ownership_rows:
        candidate_key = (
            str(owner[0]), int(owner[1] or 0), str(owner[2])
        )
        ownership_candidates.setdefault(candidate_key, []).append(owner)
    strategy_name_by_identity = {
        (str(row[0]), str(row[1])): str(row[2]) for row in strategy_name_rows
    }
    pending_orders = []
    configured_leverage = float(settings[1]) if settings and settings[1] else 1.0
    for row in pending_order_rows:
        raw = json.loads(row[6])
        leaves_qty = float(row[4] or 0)
        price = float(row[3] or raw.get("price") or 0)
        notional = float(raw.get("leavesValue") or leaves_qty * price)
        pending_orders.append(
            {
                "symbol": row[0],
                "side": row[1],
                "qty": row[2],
                "price": row[3],
                "leaves_qty": row[4],
                "notional_usdt": notional,
                "estimated_margin_usdt": notional / configured_leverage
                if configured_leverage > 0
                else None,
                "refreshed_at_epoch_ms": row[5],
            }
        )
    positions = []
    for row in rows:
        raw = json.loads(row[7])
        ticker = tickers.get(str(row[0]), {})
        executable_price = ticker.get("bid_price") if row[2] == "Buy" else ticker.get("ask_price")
        trailing_order, trailing_updated = trailing_by_symbol.get(str(row[0]), ({}, None))
        key = (str(row[0]), int(row[1] or 0), str(row[2]))
        candidates = ownership_candidates.get(key, [])
        # A single currently reconciled owner is required. Same symbol/side
        # alone never adopts a manual or replaced Exchange position.
        owner = candidates[0] if len(candidates) == 1 else None
        normalized = [
            (TRADING_ACCOUNT_ID, owner[0], owner[1], owner[2],
             owner[3], owner[6], owner[7], owner[8])
        ] if owner is not None else []
        ownership = (
            {
                "strategy_id": str(owner[3]),
                "strategy_version": str(owner[4]),
                "strategy_name": None if owner[5] is None else str(owner[5]),
                "entry_fee_actual": float(owner[8] or 0),
            }
            if owner is not None and matches_reconciled_strategy_cycle(
                owners=normalized,
                expected_strategy=str(owner[3]),
                current_quantity=row[3],
                current_avg_fill=row[4],
            )
            else None
        )
        entry_price = float(row[4] or 0)
        position_size = float(row[3] or 0)
        executable_value = float(executable_price or ticker.get("last_price") or raw.get("markPrice") or 0)
        gross_to_close = (
            (executable_value - entry_price) * position_size
            if row[2] == "Buy"
            else (entry_price - executable_value) * position_size
        ) if entry_price > 0 and executable_value > 0 and position_size > 0 else None
        # Conservative immediate taker-exit estimate for every position,
        # including manual and owner-control positions without Strategy ownership.
        # A missing verified entry fee uses the taker fee estimate instead.
        entry_fee = (
            float(ownership["entry_fee_actual"])
            if ownership is not None
            else entry_price * position_size * REAL_IMMEDIATE_CLOSE_FEE_RATE
        )
        net_to_close = None
        if gross_to_close is not None:
            exit_fee_estimate = executable_value * position_size * REAL_IMMEDIATE_CLOSE_FEE_RATE
            net_to_close = gross_to_close - entry_fee - exit_fee_estimate
        positions.append(
            {
                "symbol": row[0],
                "position_idx": row[1],
                "side": row[2],
                "size": row[3],
                "entry_price": row[4],
                "leverage": row[5],
                "refreshed_at_epoch_ms": row[6],
                "break_even_price": raw.get("breakEvenPrice") or raw.get("avgPrice"),
                "mark_price": ticker.get("mark_price") or ticker.get("last_price") or raw.get("markPrice"),
                "entry_fee_basis": "ACTUAL" if ownership is not None else "ESTIMATED_TAKER",
                "bybit_position_im": raw.get("positionIM"),
                "stop_loss": raw.get("stopLoss"),
                "last_price": ticker.get("last_price"),
                "executable_close_price": executable_price
                or ticker.get("last_price")
                or raw.get("markPrice"),
                "liquidity_risk": liquidity_risks.get(str(row[0])),
                "trailing_stop": raw.get("trailingStop"),
                "trailing_trigger_price": trailing_order.get("triggerPrice"),
                "trailing_trigger_by": trailing_order.get("triggerBy"),
                "trailing_updated_at_epoch_ms": trailing_updated,
                "unrealised_pnl": raw.get("unrealisedPnl"),
                "net_pnl_to_close": net_to_close,
                "pnl_basis": "AFTER_COMMISSIONS_TO_IMMEDIATE_CLOSE",
                "position_value": raw.get("positionValue"),
                "supervisor": supervisor_by_symbol.get(str(row[0])),
                "strategy_id": None if ownership is None else ownership["strategy_id"],
                "strategy_version": None if ownership is None else ownership["strategy_version"],
                "strategy_name": None if ownership is None else ownership["strategy_name"],
            }
        )
    from bybit_workbench.closed_trade_reporting import _account_scope

    open_lots: dict[tuple[tuple[str, str | None], str, str], dict[str, float]] = {}
    closed_groups: dict[tuple[tuple[str, str | None], str, str], dict[str, object]] = {}
    for row in execution_rows:
        raw = json.loads(row[7])
        report_scope = _account_scope(row[8], row[9])
        symbol, side = str(row[0]), str(row[1])
        qty, fee = float(row[3]), float(row[4])
        closed_qty = float(raw.get("closedSize") or 0)
        if closed_qty <= 0:
            lot = open_lots.setdefault(
                (report_scope, symbol, side),
                {"qty": 0.0, "fee": 0.0, "notional": 0.0},
            )
            lot["qty"] += qty
            lot["fee"] += fee
            lot["notional"] += qty * float(row[2])
            continue
        opening_side = "Buy" if side == "Sell" else "Sell"
        lot = open_lots.setdefault(
            (report_scope, symbol, opening_side),
            {"qty": 0.0, "fee": 0.0, "notional": 0.0}
        )
        allocated_entry_fee = 0.0
        allocated_entry_notional = 0.0
        if lot["qty"] > 0:
            allocated_qty = min(qty, lot["qty"])
            allocated_entry_fee = lot["fee"] * allocated_qty / lot["qty"]
            allocated_entry_notional = lot["notional"] * allocated_qty / lot["qty"]
            lot["qty"] -= allocated_qty
            lot["fee"] = max(0.0, lot["fee"] - allocated_entry_fee)
            lot["notional"] = max(0.0, lot["notional"] - allocated_entry_notional)
        key = (report_scope, symbol, str(row[6]))
        item = closed_groups.setdefault(
            key,
            {
                "identity_status": report_scope[0],
                "trading_account_id": report_scope[1],
                "symbol": symbol,
                "side": side,
                "price": 0.0,
                "qty": 0.0,
                "gross_pnl": 0.0,
                "entry_fee": 0.0,
                "exit_fee": 0.0,
                "entry_notional": 0.0,
                "closed_at_epoch_ms": row[5],
                "reason": (
                    raw.get("stopOrderType")
                    if raw.get("stopOrderType") not in {None, "", "UNKNOWN"}
                    else raw.get("createType") or "закрытие"
                ),
                "exec_ids": [],
            },
        )
        item["exec_ids"].append(str(raw.get("execId") or ""))
        old_qty = float(item["qty"])
        item["price"] = (float(item["price"]) * old_qty + float(row[2]) * qty) / (old_qty + qty)
        item["qty"] = old_qty + qty
        item["gross_pnl"] = float(item["gross_pnl"]) + float(raw.get("execPnl") or 0)
        item["entry_fee"] = float(item["entry_fee"]) + allocated_entry_fee
        item["entry_notional"] = float(item["entry_notional"]) + allocated_entry_notional
        item["exit_fee"] = float(item["exit_fee"]) + fee
        item["closed_at_epoch_ms"] = max(int(item["closed_at_epoch_ms"]), int(row[5]))
    for item in closed_groups.values():
        item["net_pnl"] = (
            float(item["gross_pnl"]) - float(item["entry_fee"]) - float(item["exit_fee"])
        )
        item["gross_move_pct"] = (
            float(item["gross_pnl"]) / float(item["entry_notional"]) * 100
            if float(item["entry_notional"]) > 0
            else None
        )
    recent_closed = sorted(
        closed_groups.values(), key=lambda item: int(item["closed_at_epoch_ms"]), reverse=True
    )
    if has_exact_exit_table:
        recent_closed = [
            {
                "position_id": row[0],
                "trade_id": row[1],
                "symbol": row[2],
                "side": row[3],
                "closed_at_epoch_ms": int(row[4].timestamp() * 1000),
                "qty": float(row[5] or 0),
                "price": float(row[6] or 0),
                "exit_owner": row[7],
                "exit_mechanism": row[8],
                "reason": {
                    "INITIAL_HARD_STOP": "исходный защитный стоп",
                    "PROFIT_PROTECTION_STOP": "защита чистой прибыли",
                    "TRAILING_STOP": "плавающий стоп",
                    "TAKE_PROFIT": "фиксация цели",
                    "STRATEGY_EXIT": "выход стратегии",
                    "OWNER_MANUAL_STOP": "стоп изменён владельцем",
                    "OWNER_MANUAL_CLOSE": "закрыто владельцем",
                    "TECHNICAL_CLOSE": "техническое закрытие",
                    "UNKNOWN": "точный механизм не доказан",
                }.get(str(row[8]), "точный механизм не доказан"),
                "gross_pnl": float(row[9] or 0),
                "entry_fee": float(row[10] or 0),
                "exit_fee": float(row[11] or 0),
                "net_pnl": float(row[12]) if row[12] is not None else None,
                "actual_net_pnl": float(row[13]) if row[13] is not None else None,
                "gross_move_pct": float(row[14]) if row[14] is not None else None,
                "exec_ids": list(row[15] or []),
                "economics_completeness": row[16],
                "link_status": row[17],
                "identity_status": row[18],
                "trading_account_id": row[19],
            }
            for row in exact_exit_rows
        ]
    p90_recent_closed = [
        {
            "position_id": row[0],
            "trade_id": row[1],
            "symbol": row[2],
            "side": row[3],
            "closed_at_epoch_ms": int(row[4].timestamp() * 1000),
            "qty": float(row[5] or 0),
            "price": float(row[6] or 0),
            "exit_owner": row[7],
            "exit_mechanism": row[8],
            "reason": row[8],
            "gross_pnl": float(row[9] or 0),
            "entry_fee": float(row[10] or 0),
            "exit_fee": float(row[11] or 0),
            "net_pnl": float(row[12]) if row[12] is not None else None,
            "actual_net_pnl": float(row[13]) if row[13] is not None else None,
            "gross_move_pct": float(row[14]) if row[14] is not None else None,
            "exec_ids": list(row[15] or []),
            "economics_completeness": row[16],
            "link_status": row[17],
            "identity_status": row[18],
            "trading_account_id": row[19],
            "strategy_id": row[20],
            "strategy_version": row[21],
        }
        for row in p90_exact_exit_rows
    ]
    from bybit_workbench.closed_trade_reporting import (
        merge_evidenced_closed_trades,
        owner_controlled_closed_cycles,
        recovered_closed_cycles,
    )
    recent_closed = merge_evidenced_closed_trades(
        recent_closed,
        recovered_closed_cycles(recovered_closed_rows),
        owner_controlled_closed_cycles(control_entry_rows, control_exit_rows),
    )
    for row in lifecycle_rows:
        lifecycle = row[12] if isinstance(row[12], dict) else json.loads(row[12])
        card = {
            "trade_id": row[0], "position_id": row[1], "symbol": row[2], "side": row[3],
            "strategy_id": row[4], "strategy_version": row[5],
            "strategy_name": strategy_name_by_identity.get((str(row[4]), str(row[5]))),
            "opened_at": None if row[6] is None else row[6].isoformat(),
            "closed_at": None if row[7] is None else row[7].isoformat(),
            "state": row[8], "data_completeness": row[9],
            "diagnosis": row[10],
            "actual_net_pnl": None if row[11] is None else str(row[11]),
            "actual_net_without_funding": None if row[13] is None else str(row[13]),
            "bot_instance_id": row[14], "entry_command_id": row[15],
            "geometry_handoff_id": row[16],
            "lifecycle": lifecycle,
        }
        if row[7] is not None:
            lifecycle_exec_ids = set(
                str(value) for value in (lifecycle.get("close_fill") or {}).get("exec_ids", [])
            )
            candidate = next(
                (
                    item for item in recent_closed
                    if lifecycle_exec_ids.intersection(item.get("exec_ids", []))
                ),
                None,
            )
            if candidate:
                candidate["trade_card"] = card
                exit_decision = lifecycle.get("exit_decision") or {}
                decision_json = exit_decision.get("decision_json") or {}
                candidate["strategy_reason"] = (
                    decision_json.get("internal_reason")
                    or exit_decision.get("internal_reason") or "UNKNOWN"
                )
    now_ms = int(time.time() * 1000)
    def funnel_window(start_ms: int) -> dict[str, object]:
        rows = [row for row in funnel_rows if int(row[0]) >= start_ms]
        decisions = {"ALLOW": 0, "BLOCK": 0}
        reasons: dict[str, int] = {}
        for row in rows:
            key = "ALLOW" if str(row[1]) in {"разрешён", "ALLOW"} else "BLOCK"
            decisions[key] += 1
            if key == "BLOCK":
                reasons[str(row[2])] = reasons.get(str(row[2]), 0) + 1
        return {"core_signals": len(rows), "decisions": decisions,
                "top_block_reasons": sorted(reasons.items(), key=lambda x: x[1], reverse=True)[:5]}
    return {
        "wallet": None
        if wallet is None
        else {
            "refreshed_at_epoch_ms": wallet[0],
            "total_equity": wallet[1],
            "wallet_balance": wallet[2],
            "available_balance": wallet[3],
            "reserved_for_orders": reserved_for_orders,
            "reserved_for_positions": reserved_for_positions,
        },
        "positions": positions,
        "p90_rail": p90_rail,
        "p90_recent_closed": p90_recent_closed,
        "p90_arm_status": p90_arm_status,
        "clock_safety_alerts": clock_safety_alerts,
        "pending_entry_orders": pending_orders,
        "settings": {
            "stake_usdt": settings[0],
            "leverage": settings[1],
            "enabled_symbols": [
                symbol for symbol in json.loads(settings[2]) if symbol not in BYBIT_KZ_UNSUPPORTED
            ],
            "entry_offset_pct": settings[3],
            "entry_limit_ttl_seconds": settings[4],
            "auto_profit_protection": bool(settings[5]),
            "auto_trailing_stop": bool(settings[6]),
            "trailing_distance_pct": settings[7],
            "entry_policy": settings[8],
            "settings_version": str(settings[9]),
        }
        if settings
        else {
            "stake_usdt": "10",
            "leverage": 10,
            "enabled_symbols": [],
            "entry_offset_pct": "0.00",
            "entry_limit_ttl_seconds": 30,
            "auto_profit_protection": True,
            "auto_trailing_stop": True,
            "trailing_distance_pct": "0.30",
            "entry_policy": "base_entry_v1",
            "settings_version": None,
        },
        "rearm": rearm,
        "rearm_ready": bool(rearm.get("rearm_ready")),
        "gate": {"enabled": bool(gate[0]), "reason": gate[1]}
        if gate
        else {"enabled": False, "reason": "шлюз не настроен"},
        "commands": [
            {
                "command_id": r[0],
                "type": r[1],
                "symbol": r[2],
                "state": r[3],
                "requested_at_epoch_ms": r[4],
                "error": r[5],
            }
            for r in commands
        ],
        "owner_full_contour_diagnostic": (
            None
            if owner_full_contour_row is None
            else {
                "run_id": str(owner_full_contour_row[0]),
                "requested_at": owner_full_contour_row[1].isoformat(),
                "requested_by": str(owner_full_contour_row[2]),
                "symbol": str(owner_full_contour_row[3]),
                "direction": str(owner_full_contour_row[4]),
                "strategy_id": str(owner_full_contour_row[5]),
                "trading_account_id": str(owner_full_contour_row[6]),
                "state": str(owner_full_contour_row[7]),
                "signal_id": (
                    None if owner_full_contour_row[8] is None
                    else str(owner_full_contour_row[8])
                ),
                "strategy_attempt_id": (
                    None if owner_full_contour_row[9] is None
                    else str(owner_full_contour_row[9])
                ),
                "entry_decision_id": (
                    None if owner_full_contour_row[10] is None
                    else str(owner_full_contour_row[10])
                ),
                "entry_execution_request_id": (
                    None if owner_full_contour_row[11] is None
                    else str(owner_full_contour_row[11])
                ),
                "entry_command_id": (
                    None if owner_full_contour_row[12] is None
                    else str(owner_full_contour_row[12])
                ),
                "strategy_position_id": (
                    None if owner_full_contour_row[13] is None
                    else str(owner_full_contour_row[13])
                ),
                "error": (
                    None if owner_full_contour_row[14] is None
                    else str(owner_full_contour_row[14])
                ),
                "completed_at": (
                    None if owner_full_contour_row[15] is None
                    else owner_full_contour_row[15].isoformat()
                ),
                "updated_at": owner_full_contour_row[16].isoformat(),
            }
        ),
        "release_arm_incidents": [
            {
                "incident_id": r[0],
                "release_commit": r[1],
                "reason": r[2],
                "affected": r[3],
                "detected_at": r[4].isoformat(),
                "last_checked_at": r[5].isoformat(),
            }
            for r in release_incident_rows
        ],
        "release_arm_health": project_release_arm_health(
            loaded_commit=LOADED_RELEASE_COMMIT,
            gate_open=bool(gate_release_row and gate_release_row[0]),
            sessions=[(str(r[0]), str(r[1]), str(r[2])) for r in release_arm_rows],
            recent_not_arm_ready=int(recent_not_ready_rows[0] or 0),
            last_not_arm_ready_at=(
                recent_not_ready_rows[1].isoformat()
                if recent_not_ready_rows[1] else None
            ),
        ),
        "entry_refusals": {
            "window_hours": 24,
            "truncated": len(entry_refusal_rows) > 500,
            "items": [
                {
                    "symbol": str(r[0]),
                    "decision_code": str(r[1]),
                    "reason": str(r[2] or ""),
                    "decided_at": r[3].isoformat(),
                    "entry_decision_id": str(r[4]),
                    "signal_id": str(r[5]),
                }
                for r in entry_refusal_rows[:500]
            ],
        },
        "critical_faults": [
            {
                "fault_id": r[0],
                "fault_code": r[1],
                "severity": r[2],
                "detected_at": r[3].isoformat(),
                "payload": r[4],
            }
            for r in critical_fault_rows if r[5] != "CLOSED"
        ],
        "historical_critical_faults": [
            {"fault_id": r[0], "fault_code": r[1], "severity": r[2],
             "detected_at": r[3].isoformat(), "payload": r[4]}
            for r in critical_fault_rows if r[5] == "CLOSED"
        ],
        "bybit_entry_log": [
            {
                "command_id": r[0],
                "symbol": r[1],
                "side": r[2],
                "strategy_id": r[3],
                "strategy_version": r[4],
                "requested_price": r[5],
                "stop_loss_pct": r[6],
                "requested_take_profit": r[7],
                "command_state": r[8],
                "requested_at_epoch_ms": r[9],
                "command_error": r[10],
                "order_id": r[11],
                "request_state": r[12],
                "request_reason": r[13],
                "request_event_at": None if r[14] is None else r[14].isoformat(),
                "order_status": r[15],
                "order_updated_at_epoch_ms": r[16],
                "cum_exec_qty": r[17],
                "exchange_price": r[18],
                "exchange_stop_loss": r[19],
                "exchange_take_profit": r[20],
                "fill_count": int(r[21] or 0),
                "fill_qty": str(r[22] or 0),
                "avg_fill_price": None if r[23] is None else str(r[23]),
            }
            for r in bybit_entry_log_rows
        ],
        "recent_closed": recent_closed,
        "trade_lifecycles": [],
        "shared_market_context": None if market_context is None else {
            "market_context_id": market_context[0],
            "observed_at": market_context[1].isoformat(),
            "mayak_version": market_context[2],
            "schema_version": market_context[3],
            "data_quality": market_context[4],
            "payload": market_context[5],
        },
        "position_ownership": [],
        "entry_funnel": {
            "last_hour": funnel_window(now_ms - 3_600_000),
            "session": funnel_window(session_start_ms),
            "last_24h": funnel_window(now_ms - 86_400_000),
        },
        "strategy_controls": {
            "strategy": "M3 FULL LIVE V1.1", "installed_version": "1.1.0",
            "loaded_version": "1.1.0", "entry_profile": "M3_V1_LONG/SHORT_ENTRY 1.0.0-owner-live",
            "accepted_statuses": ["EXCELLENT_MATCH","GOOD_MATCH","PARTIAL_MATCH"],
            "max_context_age_seconds": 90, "allowed_quality": ["HIGH","MEDIUM"],
            "hold_profile": "M3_V1_LONG/SHORT_HOLD 1.0.0-owner-live",
            "early_exit_enabled": False,
            "early_exit_state": "BROKEN + INCOMPATIBLE + protective_clean_break_against",
            "early_exit_status": "DISABLED/FALLBACK_SAFE: Entry не передаёт геометрию зон",
            "minimum_net_profit_usdt": "0.01", "exit_fee_rate": "0.00055",
            "slippage_reserve": "не меньше 0,02% и наблюдаемого проскальзывания",
            "hard_stop_pct": "-1.00",
        },
    }


SIGNAL_EXPORT_PERIODS = {
    "day": (24 * 3600, "сутки"),
    "72h": (72 * 3600, "72_часа"),
    "week": (7 * 24 * 3600, "неделя"),
    "all": (None, "весь_период"),
}
ENTRY_AUDIT_DATABASE = Path(
    os.environ.get("CRIPTA_ENTRY_SHADOW_DB", "/var/lib/cripta/entry_shadow/workbench.db")
)
ENTRY_AUDIT_EVENT_TYPES = (
    "CANDIDATE_ARMED",
    "CANDIDATE_CLEARED",
    "PRELIMIT_ARM_SHADOW",
    "PRELIMIT_TOUCH_SHADOW",
    "PRELIMIT_CANCEL_SHADOW",
    "TOUCH_VETO",
    "TOUCH_BLOCKED",
    "CORE_SIGNAL",
    "EARLY_FAILURE",
    "STREAM_GAP",
    "WARMUP_ERROR",
)
SIGNAL_ANALYSIS_TABLES = (
    ("monitoring.opportunities", "signal_at_epoch_ms", "epoch_ms"),
    ("monitoring.opportunity_events", "at_epoch_ms", "epoch_ms"),
    ("monitoring.entry_dispatcher_shadow_decisions", "signal_at", "timestamp"),
    ("monitoring.entry_geometry_handoffs", "signal_at", "timestamp"),
    ("runtime.entry_decisions", "signal_at_epoch_ms", "epoch_ms"),
    ("runtime.m3_consumed_context", "signal_at", "timestamp"),
    ("runtime.trade_settings_history", "changed_at_epoch_ms", "epoch_ms"),
    ("research_context.event_links", "occurred_at", "timestamp"),
    ("research_context.dispatcher_v2_event_links", "occurred_at", "timestamp"),
    ("strategy_dispatcher.runs", "observed_at", "timestamp"),
    ("strategy_dispatcher.assessments", "observed_at", "timestamp"),
    ("mayak_v2.snapshots", "observed_at", "timestamp"),
    ("mayak_v2.coin_market_contexts", "observed_at", "timestamp"),
    ("mayak_v2.events", "occurred_at", "timestamp"),
    ("mayak_v2.state_events", "occurred_at", "timestamp"),
    ("mayak_v2.observation_journal", "observed_at", "timestamp"),
    ("mayak_v2.liquidations", "occurred_at", "timestamp"),
    ("mayak_v2.shared_market_contexts", "observed_at", "timestamp"),
    ("dispatcher_v2.global_market_contexts", "observed_at", "timestamp"),
    ("dispatcher_v2.coin_market_contexts", "observed_at", "timestamp"),
    ("dispatcher_v2.trading_capacity_snapshots", "observed_at", "timestamp"),
)


def _csv_cell(value: object) -> object:
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _write_cursor_csv(archive: zipfile.ZipFile, name: str, cursor: object) -> int:
    description = getattr(cursor, "description", None)
    if not description:
        raise RuntimeError(f"экспорт {name}: запрос не вернул столбцы")
    columns = [item.name if hasattr(item, "name") else item[0] for item in description]
    count = 0
    with archive.open(name, "w") as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
        writer = csv.writer(text, delimiter=";")
        writer.writerow(columns)
        for row in cursor:
            writer.writerow([_csv_cell(value) for value in row])
            count += 1
        text.flush()
        text.detach()
    return count


def _first_hit_state(first_hits_json: object, target: str) -> tuple[object, object, str]:
    try:
        first_hits = (
            json.loads(first_hits_json)
            if isinstance(first_hits_json, str)
            else dict(first_hits_json or {})
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        first_hits = {}
    target_at = first_hits.get(target)
    stop_at = first_hits.get("-1.0")
    if target_at is not None and (stop_at is None or int(target_at) < int(stop_at)):
        state = "TARGET_FIRST"
    elif stop_at is not None and (target_at is None or int(stop_at) < int(target_at)):
        state = "STOP_FIRST"
    elif target_at is None and stop_at is None:
        state = "UNRESOLVED"
    else:
        state = "SAME_TIMESTAMP"
    return target_at, stop_at, state


def _write_signal_context_csv(
    archive: zipfile.ZipFile,
    connection: psycopg.Connection,
    cutoff_ms: int | None,
) -> tuple[int, dict[str, int]]:
    query = """
        WITH signal_link AS (
            SELECT DISTINCT ON (reference_id)
                   reference_id,
                   observed_mayak_snapshot_id,
                   observed_mayak_at,
                   observed_dispatcher_snapshot_id,
                   observed_dispatcher_at,
                   observed_context,
                   consumed_context,
                   link_quality,
                   provenance
            FROM research_context.event_links
            WHERE event_type='SIGNAL'
            ORDER BY reference_id, linked_at DESC
        ), shadow AS (
            SELECT DISTINCT ON (m3_setup_id)
                   m3_setup_id,
                   shadow_dispatcher_decision,
                   consumed_dispatcher_assessment_id,
                   consumed_mayak_snapshot_id,
                   assessment_observed_at,
                   profile_id,
                   profile_version,
                   data_quality,
                   coverage,
                   decision_reason_ru,
                   trading_effect,
                   payload
            FROM monitoring.entry_dispatcher_shadow_decisions
            ORDER BY m3_setup_id, created_at DESC
        )
        SELECT
            o.signal_id,
            o.bot_id,
            o.strategy_version AS scanner_strategy_version,
            o.symbol,
            o.direction,
            to_timestamp(o.signal_at_epoch_ms / 1000.0) AS signal_at,
            o.signal_at_epoch_ms,
            o.signal_price,
            o.decision AS scanner_decision,
            o.decision_reason AS scanner_decision_reason,
            o.traffic_light,
            o.horizon_seconds,
            o.state AS observation_state,
            o.last_price,
            o.max_favorable_pct,
            o.max_adverse_pct,
            o.first_hits_json,
            o.samples,
            o.finalized_at_epoch_ms,
            link.observed_mayak_snapshot_id,
            link.observed_mayak_at,
            link.observed_dispatcher_snapshot_id,
            link.observed_dispatcher_at,
            link.link_quality,
            link.provenance AS observed_link_provenance,
            link.observed_context,
            link.consumed_context,
            mayak.state AS mayak_state,
            mayak.confidence AS mayak_confidence,
            mayak.engine_version AS mayak_engine_version,
            mayak.payload AS mayak_payload,
            dispatcher.assessment_id AS dispatcher_assessment_id,
            dispatcher.profile_id AS dispatcher_profile_id,
            dispatcher.profile_version AS dispatcher_profile_version,
            dispatcher.suitability AS dispatcher_suitability,
            dispatcher.confidence AS dispatcher_confidence,
            dispatcher.status AS dispatcher_status,
            dispatcher.data_quality AS dispatcher_data_quality,
            dispatcher.coverage AS dispatcher_coverage,
            dispatcher.payload AS dispatcher_payload,
            coin.observed_at AS coin_context_at,
            coin.market_source_id AS coin_market_source_id,
            coin.spot_instrument_id AS coin_spot_instrument_id,
            coin.linear_instrument_id AS coin_linear_instrument_id,
            coin.spot_net_usd,
            coin.spot_turnover_usd,
            coin.derivatives_net_usd,
            coin.derivatives_turnover_usd,
            coin.return_5m_pct,
            coin.open_interest,
            coin.open_interest_change_pct,
            coin.funding_rate,
            coin.mark_price,
            coin.index_price,
            coin.long_ratio,
            coin.short_ratio,
            coin.spot_bid_change_pct,
            coin.spot_ask_change_pct,
            coin.derivatives_bid_change_pct,
            coin.derivatives_ask_change_pct,
            coin.large_spot_buy_usd,
            coin.large_spot_sell_usd,
            coin.large_derivatives_buy_usd,
            coin.large_derivatives_sell_usd,
            coin.source_quality AS coin_source_quality,
            entry.decision AS entry_decision,
            entry.reason AS entry_reason,
            entry.details_json AS entry_details,
            entry.entry_policy,
            entry.policy_version AS entry_policy_version,
            entry.settings_version,
            entry.mayak_snapshot_id AS entry_recorded_mayak_snapshot_id,
            entry.mayak_snapshot_time AS entry_recorded_mayak_snapshot_time,
            advisory.context_type AS advisory_context_type,
            advisory.trading_effect AS advisory_trading_effect,
            advisory.assessment_id AS advisory_assessment_id,
            advisory.mayak_snapshot_id AS advisory_mayak_snapshot_id,
            advisory.market_context_id AS advisory_market_context_id,
            advisory.dispatcher_status AS advisory_dispatcher_status,
            advisory.reason_ru AS advisory_reason_ru,
            geometry.strategy_id,
            geometry.strategy_version,
            geometry.entry_fingerprint,
            geometry.geometry_version,
            geometry.config_fingerprint AS geometry_config_fingerprint,
            geometry.geometry_hash,
            geometry.payload AS geometry_payload,
            shadow.shadow_dispatcher_decision,
            shadow.consumed_dispatcher_assessment_id AS shadow_assessment_id,
            shadow.consumed_mayak_snapshot_id AS shadow_mayak_snapshot_id,
            shadow.assessment_observed_at AS shadow_assessment_observed_at,
            shadow.profile_id AS shadow_profile_id,
            shadow.profile_version AS shadow_profile_version,
            shadow.data_quality AS shadow_data_quality,
            shadow.coverage AS shadow_coverage,
            shadow.decision_reason_ru AS shadow_reason_ru,
            shadow.trading_effect AS shadow_trading_effect,
            shadow.payload AS shadow_payload,
            CASE
                WHEN link.observed_mayak_at IS NULL OR link.observed_dispatcher_at IS NULL
                    THEN 'MISSING'
                WHEN link.observed_mayak_at <= to_timestamp(o.signal_at_epoch_ms / 1000.0)
                 AND link.observed_dispatcher_at <= to_timestamp(o.signal_at_epoch_ms / 1000.0)
                    THEN 'YES'
                ELSE 'NO_FUTURE_CONTEXT'
            END AS causal_context_ok,
            CASE WHEN link.observed_mayak_at IS NULL THEN NULL ELSE
                extract(
                    epoch FROM (
                        to_timestamp(o.signal_at_epoch_ms / 1000.0) - link.observed_mayak_at
                    )
                ) * 1000
            END AS mayak_age_ms,
            CASE WHEN link.observed_dispatcher_at IS NULL THEN NULL ELSE
                extract(
                    epoch FROM (
                        to_timestamp(o.signal_at_epoch_ms / 1000.0) - link.observed_dispatcher_at
                    )
                ) * 1000
            END AS dispatcher_age_ms,
            CASE WHEN coin.observed_at IS NULL THEN NULL ELSE
                extract(
                    epoch FROM (
                        to_timestamp(o.signal_at_epoch_ms / 1000.0) - coin.observed_at
                    )
                ) * 1000
            END AS coin_context_age_ms
        FROM monitoring.opportunities o
        LEFT JOIN signal_link link ON link.reference_id=o.signal_id
        LEFT JOIN mayak_v2.snapshots mayak
               ON mayak.id::text=link.observed_mayak_snapshot_id::text
        LEFT JOIN strategy_dispatcher.assessments dispatcher
               ON dispatcher.snapshot_id::text=link.observed_dispatcher_snapshot_id::text
              AND dispatcher.profile_id=(
                    CASE WHEN o.direction='long'
                         THEN 'M3_V1_LONG_ENTRY' ELSE 'M3_V1_SHORT_ENTRY' END
              )
        LEFT JOIN LATERAL (
            SELECT
                linear.source_observed_at AS observed_at,
                linear.market_source_id,
                spot.instrument_id AS spot_instrument_id,
                linear.instrument_id AS linear_instrument_id,
                spot.net_usd AS spot_net_usd,
                spot.turnover_usd AS spot_turnover_usd,
                linear.net_usd AS derivatives_net_usd,
                linear.turnover_usd AS derivatives_turnover_usd,
                linear.return_5m_pct,
                linear.open_interest,
                linear.open_interest_change_pct,
                linear.funding_rate,
                linear.mark_price,
                linear.index_price,
                linear.long_ratio,
                linear.short_ratio,
                spot.bid_change_pct AS spot_bid_change_pct,
                spot.ask_change_pct AS spot_ask_change_pct,
                linear.bid_change_pct AS derivatives_bid_change_pct,
                linear.ask_change_pct AS derivatives_ask_change_pct,
                spot.large_buy_usd AS large_spot_buy_usd,
                spot.large_sell_usd AS large_spot_sell_usd,
                linear.large_buy_usd AS large_derivatives_buy_usd,
                linear.large_sell_usd AS large_derivatives_sell_usd,
                jsonb_build_object(
                    'spot_trade_quality', spot.trade_quality,
                    'spot_trade_age_seconds', spot.trade_age_seconds,
                    'spot_book_quality', spot.book_quality,
                    'spot_book_age_seconds', spot.book_age_seconds,
                    'linear_trade_quality', linear.trade_quality,
                    'linear_trade_age_seconds', linear.trade_age_seconds,
                    'linear_book_quality', linear.book_quality,
                    'linear_book_age_seconds', linear.book_age_seconds,
                    'linear_ticker_quality', linear.ticker_quality,
                    'linear_ticker_age_seconds', linear.ticker_age_seconds,
                    'transport_quality', linear.transport_quality
                ) AS source_quality
            FROM analytics.market_minutes linear
            JOIN analytics.market_minutes spot
              ON spot.market_source_id=linear.market_source_id
             AND spot.external_symbol=linear.external_symbol
             AND spot.observed_minute=linear.observed_minute
             AND spot.source_observed_at=linear.source_observed_at
             AND spot.config_fingerprint=linear.config_fingerprint
             AND spot.schema_version=linear.schema_version
             AND spot.product_category='SPOT'
            WHERE linear.market_source_id=%s
              AND linear.product_category='LINEAR'
              AND linear.external_symbol=o.symbol
              AND linear.source_observed_at
                  <= to_timestamp(o.signal_at_epoch_ms / 1000.0)
            ORDER BY linear.source_observed_at DESC
            LIMIT 1
        ) coin ON TRUE
        LEFT JOIN runtime.entry_decisions entry ON entry.signal_id=o.signal_id
        LEFT JOIN runtime.m3_consumed_context advisory ON advisory.signal_id=o.signal_id
        LEFT JOIN monitoring.entry_geometry_handoffs geometry ON geometry.signal_id=o.signal_id
        LEFT JOIN shadow ON shadow.m3_setup_id=o.signal_id
    """
    parameters: tuple[object, ...] = (BYBIT_PUBLIC_MARKET_SOURCE_ID,)
    if cutoff_ms is not None:
        query += " WHERE o.signal_at_epoch_ms >= %s"
        parameters = (BYBIT_PUBLIC_MARKET_SOURCE_ID, cutoff_ms)
    query += " ORDER BY o.signal_at_epoch_ms"
    cursor = connection.execute(query, parameters)
    base_columns = [item.name for item in cursor.description]
    extra_columns = (
        "first_plus_0_10_at_epoch_ms",
        "first_minus_1_00_at_epoch_ms_for_be",
        "plus_0_10_vs_minus_1",
        "first_plus_1_10_at_epoch_ms",
        "first_minus_1_00_at_epoch_ms_for_target",
        "plus_1_10_vs_minus_1",
    )
    summary = {
        "signals": 0,
        "be_target_first": 0,
        "be_stop_first": 0,
        "be_unresolved": 0,
        "plus_1_10_target_first": 0,
        "plus_1_10_stop_first": 0,
        "plus_1_10_unresolved": 0,
        "causal_context_yes": 0,
        "causal_context_missing": 0,
        "causal_context_violation": 0,
    }
    first_hits_index = base_columns.index("first_hits_json")
    causal_index = base_columns.index("causal_context_ok")
    with archive.open("01_SIGNAL_CONTEXT.csv", "w") as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
        writer = csv.writer(text, delimiter=";")
        writer.writerow(base_columns + list(extra_columns))
        for row in cursor:
            be_at, be_stop_at, be_state = _first_hit_state(row[first_hits_index], "+0.1")
            target_at, target_stop_at, target_state = _first_hit_state(
                row[first_hits_index], "+1.1"
            )
            writer.writerow(
                [_csv_cell(value) for value in row]
                + [be_at, be_stop_at, be_state, target_at, target_stop_at, target_state]
            )
            summary["signals"] += 1
            if be_state == "TARGET_FIRST":
                summary["be_target_first"] += 1
            elif be_state == "STOP_FIRST":
                summary["be_stop_first"] += 1
            else:
                summary["be_unresolved"] += 1
            if target_state == "TARGET_FIRST":
                summary["plus_1_10_target_first"] += 1
            elif target_state == "STOP_FIRST":
                summary["plus_1_10_stop_first"] += 1
            else:
                summary["plus_1_10_unresolved"] += 1
            causal = row[causal_index]
            if causal == "YES":
                summary["causal_context_yes"] += 1
            elif causal == "MISSING":
                summary["causal_context_missing"] += 1
            else:
                summary["causal_context_violation"] += 1
        text.flush()
        text.detach()
    return summary["signals"], summary


def _write_postgresql_period_tables(
    archive: zipfile.ZipFile,
    connection: psycopg.Connection,
    cutoff_seconds: float | None,
    cutoff_ms: int | None,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table, time_column, time_kind in SIGNAL_ANALYSIS_TABLES:
        schema, table_name = table.split(".")
        query = f'SELECT * FROM "{schema}"."{table_name}"'
        parameters: tuple[object, ...] = ()
        if cutoff_seconds is not None:
            if time_kind == "timestamp":
                query += f' WHERE "{time_column}" >= to_timestamp(%s)'
                parameters = (cutoff_seconds,)
            else:
                query += f' WHERE "{time_column}" >= %s'
                parameters = (cutoff_ms,)
        query += f' ORDER BY "{time_column}"'
        cursor = connection.execute(query, parameters)
        path = f"postgresql/{table}.csv"
        counts[table] = _write_cursor_csv(archive, path, cursor)
    return counts




def _write_dispatcher_v2_signal_context_csv(
    archive: zipfile.ZipFile,
    connection: psycopg.Connection,
    cutoff_ms: int | None,
) -> int:
    query = """
        SELECT
            o.signal_id,
            o.symbol,
            o.direction,
            to_timestamp(o.signal_at_epoch_ms / 1000.0) AS signal_at,
            o.signal_price,
            o.decision AS scanner_decision,
            entry.decision AS entry_decision,
            entry.reason AS entry_reason,
            entry.entry_policy,
            entry.policy_version AS entry_policy_version,
            link.global_context_id,
            link.global_observed_at,
            link.global_age_seconds,
            global_ctx.data_quality AS global_data_quality,
            global_ctx.market_source_id AS global_market_source_id,
            global_ctx.freshness_status AS global_stored_freshness_status,
            global_ctx.payload AS global_context_payload,
            link.coin_context_id,
            link.coin_observed_at,
            link.coin_age_seconds,
            coin_ctx.data_quality AS coin_data_quality,
            coin_ctx.market_source_id AS coin_market_source_id,
            coin_ctx.spot_instrument_id AS coin_spot_instrument_id,
            coin_ctx.linear_instrument_id AS coin_linear_instrument_id,
            coin_ctx.freshness_status AS coin_stored_freshness_status,
            coin_ctx.payload AS coin_context_payload,
            link.capacity_snapshot_id,
            link.capacity_observed_at,
            link.capacity_age_seconds,
            capacity.data_quality AS capacity_data_quality,
            capacity.freshness_status AS capacity_stored_freshness_status,
            capacity.total_equity,
            capacity.used_position_margin,
            capacity.reserved_order_margin,
            capacity.free_balance,
            capacity.available_for_new_trading,
            capacity.open_positions_count,
            capacity.active_orders_count,
            link.link_quality,
            link.observed_context_mode,
            link.consumed_context_mode,
            link.provenance AS dispatcher_v2_link_provenance,
            CASE
                WHEN link.global_context_id IS NULL THEN 'MISSING'
                WHEN link.global_observed_at <= to_timestamp(o.signal_at_epoch_ms / 1000.0)
                 AND (link.coin_observed_at IS NULL OR
                      link.coin_observed_at <= to_timestamp(o.signal_at_epoch_ms / 1000.0))
                 AND (link.capacity_observed_at IS NULL OR
                      link.capacity_observed_at <= to_timestamp(o.signal_at_epoch_ms / 1000.0))
                    THEN 'YES'
                ELSE 'NO_FUTURE_CONTEXT'
            END AS dispatcher_v2_causal_ok
        FROM monitoring.opportunities o
        LEFT JOIN research_context.dispatcher_v2_event_links link
          ON link.event_type='SIGNAL' AND link.reference_id=o.signal_id
        LEFT JOIN dispatcher_v2.global_market_contexts global_ctx
          ON global_ctx.global_context_id=link.global_context_id
        LEFT JOIN dispatcher_v2.coin_market_contexts coin_ctx
          ON coin_ctx.coin_context_id=link.coin_context_id
        LEFT JOIN dispatcher_v2.trading_capacity_snapshots capacity
          ON capacity.capacity_snapshot_id=link.capacity_snapshot_id
        LEFT JOIN runtime.entry_decisions entry ON entry.signal_id=o.signal_id
    """
    parameters: tuple[object, ...] = ()
    if cutoff_ms is not None:
        query += " WHERE o.signal_at_epoch_ms >= %s"
        parameters = (cutoff_ms,)
    query += " ORDER BY o.signal_at_epoch_ms"
    cursor = connection.execute(query, parameters)
    return _write_cursor_csv(archive, "03_DISPATCHER_V2_OBSERVED_CONTEXT.csv", cursor)


def _write_entry_audit_csv(
    archive: zipfile.ZipFile, cutoff_seconds: float | None
) -> int:
    if not ENTRY_AUDIT_DATABASE.is_file():
        raise RuntimeError(f"не найдена Entry audit DB: {ENTRY_AUDIT_DATABASE}")
    placeholders = ",".join("?" for _ in ENTRY_AUDIT_EVENT_TYPES)
    query = f"""
        SELECT event_id,occurred_at,symbol,event_type,status,candidate_id,direction,
               candidate_bar_at,entry_price,last_price,distance_pct,flow_state,oi_state,
               reason,payload_json,created_at
        FROM entry_bot_candidate_events
        WHERE event_type IN ({placeholders})
    """
    parameters: list[object] = list(ENTRY_AUDIT_EVENT_TYPES)
    if cutoff_seconds is not None:
        query += " AND occurred_at >= ?"
        parameters.append(datetime.fromtimestamp(cutoff_seconds, UTC).isoformat())
    # Keep the composite (event_type, occurred_at) index usable. Consumers can
    # sort this CSV by occurred_at when a globally chronological view is needed.
    query += " ORDER BY event_type, occurred_at, id"
    connection = sqlite3.connect(
        f"file:{ENTRY_AUDIT_DATABASE}?mode=ro", uri=True, timeout=30
    )
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        cursor = connection.execute(query, tuple(parameters))
        return _write_cursor_csv(archive, "02_ENTRY_AUDIT_EVENTS.csv", cursor)
    finally:
        connection.close()


def export_signal_analysis_bundle(period: str) -> dict[str, object]:
    if period not in SIGNAL_EXPORT_PERIODS:
        raise ValueError("недопустимый период наблюдения сигналов")
    seconds, period_label = SIGNAL_EXPORT_PERIODS[period]
    now_seconds = time.time()
    cutoff_seconds = now_seconds - seconds if seconds is not None else None
    cutoff_ms = int(cutoff_seconds * 1000) if cutoff_seconds is not None else None
    stamp = time.strftime("%Y%m%d_%H%M%S")
    REPORT_ROOT.mkdir(parents=True, exist_ok=True)
    final_path = REPORT_ROOT / f"аналитика_сигналов_{period_label}_{stamp}.zip"
    partial_path = final_path.with_suffix(".zip.partial")
    partial_path.unlink(missing_ok=True)
    source_head = "unknown"
    try:
        source_head = subprocess.run(
            ["git", "-C", "/srv/cripta/source_checkout", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        source_head = "unknown"
    installed_marker = APP_ROOT / "PROJECT_GIT_HEAD.txt"
    installed_commit = (
        installed_marker.read_text(encoding="utf-8").strip()
        if installed_marker.is_file()
        else "unknown"
    )
    manifest: dict[str, object] = {
        "format": "CRIPTA_SIGNAL_ANALYSIS_EXPORT_V1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "period": period,
        "period_label": period_label,
        "period_start_utc": (
            datetime.fromtimestamp(cutoff_seconds, UTC).isoformat()
            if cutoff_seconds is not None
            else None
        ),
        "period_end_utc": datetime.fromtimestamp(now_seconds, UTC).isoformat(),
        "source_git_head": source_head,
        "installed_commit_marker": installed_commit,
        "postgresql_database": "cripta",
        "entry_audit_database": str(ENTRY_AUDIT_DATABASE),
        "entry_audit_event_types": list(ENTRY_AUDIT_EVENT_TYPES),
        "causality_rule": "context_time <= signal_time; future context is forbidden",
        "trading_effect": "NONE: export/Analyst observation only",
        "files": {},
        "summary": {},
    }
    try:
        with zipfile.ZipFile(
            partial_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as archive:
            with psycopg.connect(
                "dbname=cripta user=cripta host=/var/run/postgresql"
            ) as connection:
                signal_rows, summary = _write_signal_context_csv(
                    archive, connection, cutoff_ms
                )
                v2_rows = _write_dispatcher_v2_signal_context_csv(
                    archive, connection, cutoff_ms
                )
                manifest["summary"] = summary
                manifest["files"]["01_SIGNAL_CONTEXT.csv"] = signal_rows
                manifest["files"]["03_DISPATCHER_V2_OBSERVED_CONTEXT.csv"] = v2_rows
                postgres_counts = _write_postgresql_period_tables(
                    archive, connection, cutoff_seconds, cutoff_ms
                )
                for table, count in postgres_counts.items():
                    manifest["files"][f"postgresql/{table}.csv"] = count
            audit_rows = _write_entry_audit_csv(archive, cutoff_seconds)
            manifest["files"]["02_ENTRY_AUDIT_EVENTS.csv"] = audit_rows
            archive.writestr(
                "README_RU.txt",
                "CRIPTA — причинный архив анализа сигналов V1\n\n"
                "Главный файл: 01_SIGNAL_CONTEXT.csv. Одна строка = один Entry signal.\n"
                "В строке рядом находятся: точные first-hit уровни, объективно существовавший\n"
                "к моменту сигнала MAYAK, Dispatcher assessment для направления Entry,\n"
                "последняя причинная coin-minute запись конкретной монеты, Entry decision,\n"
                "advisory/observed context, geometry/fingerprint и shadow Dispatcher.\n\n"
                "02_ENTRY_AUDIT_EVENTS.csv содержит ключевые события внутреннего Entry scanner:\n"
                "candidate armed/cleared, pre-limit shadow, touch veto/blocked, Core signal,\n"
                "early failure и ошибки потока. События отбираются только за выбранный период.\n\n"
                "Каталог postgresql/ содержит только записи выбранного периода из таблиц\n"
                "MAYAK, Dispatcher, Entry, causal correlator и signal observation. "
                "Это НЕ pg_dump.\n\n"
                "OBSERVED_CONTEXT показывает, какой контекст существовал к моменту события.\n"
                "CONSUMED_CONTEXT означает только реально прочитанный торговым контуром контекст.\n"
                "Наличие OBSERVED_CONTEXT не доказывает торговое влияние.\n\n"
                "Поля plus_0_10_vs_minus_1 и plus_1_10_vs_minus_1 дают точный FIRST HIT:\n"
                "TARGET_FIRST / STOP_FIRST / UNRESOLVED.\n"
            )
            archive.writestr(
                "00_MANIFEST.json",
                json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
            )
        partial_path.replace(final_path)
    except Exception:
        partial_path.unlink(missing_ok=True)
        raise
    return {
        "file": final_path.name,
        "size": final_path.stat().st_size,
        "rows": int(manifest["summary"].get("signals", 0)),
        "files": len(manifest["files"]) + 2,
        "summary": manifest["summary"],
        "url": f"/reports/{quote(final_path.name)}",
    }


def _signal_export_job_path(job_id: str) -> Path:
    token = job_id.removeprefix("signal-")
    if (
        not job_id.startswith("signal-")
        or len(token) != 32
        or any(character not in "0123456789abcdef" for character in token)
    ):
        raise ValueError("некорректный идентификатор задания анализа сигналов")
    return SIGNAL_EXPORT_JOB_ROOT / f"{job_id}.json"


def _write_signal_export_job(state: dict[str, object]) -> None:
    SIGNAL_EXPORT_JOB_ROOT.mkdir(parents=True, exist_ok=True)
    path = _signal_export_job_path(str(state["job_id"]))
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    os.replace(temporary, path)


def read_signal_export_job(job_id: str) -> dict[str, object]:
    path = _signal_export_job_path(job_id)
    if not path.is_file():
        raise FileNotFoundError("задание анализа сигналов не найдено")
    return json.loads(path.read_text(encoding="utf-8"))


def _update_signal_export_job(job_id: str, **changes: object) -> dict[str, object]:
    with _signal_export_job_lock:
        state = read_signal_export_job(job_id)
        state.update(changes)
        state["heartbeat_at_utc"] = datetime.now(UTC).isoformat()
        _write_signal_export_job(state)
        return state


def _run_signal_export_job(job_id: str, period: str) -> None:
    started = time.monotonic()
    _update_signal_export_job(
        job_id,
        status="RUNNING",
        stage="COLLECT_CONTEXT",
        percent=5,
        started_at_utc=datetime.now(UTC).isoformat(),
    )
    try:
        output = export_signal_analysis_bundle(period)
    except Exception as exc:  # job boundary must persist failure for UI
        _update_signal_export_job(
            job_id,
            status="FAILED",
            stage="FAILED",
            percent=100,
            elapsed_seconds=round(time.monotonic() - started, 1),
            error=f"{type(exc).__name__}: {exc}",
        )
        return
    _update_signal_export_job(
        job_id,
        status="DONE",
        stage="DONE",
        percent=100,
        elapsed_seconds=round(time.monotonic() - started, 1),
        output=output,
        error=None,
    )


def start_signal_export_job(period: str) -> dict[str, object]:
    if period not in SIGNAL_EXPORT_PERIODS:
        raise ValueError("недопустимый период наблюдения сигналов")
    job_id = f"signal-{secrets.token_hex(16)}"
    state: dict[str, object] = {
        "job_id": job_id,
        "kind": "SIGNAL_ANALYSIS_EXPORT_V1",
        "period": period,
        "status": "QUEUED",
        "stage": "QUEUED",
        "percent": 0,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "heartbeat_at_utc": datetime.now(UTC).isoformat(),
        "elapsed_seconds": 0,
        "output": None,
        "error": None,
    }
    _write_signal_export_job(state)
    threading.Thread(
        target=_run_signal_export_job,
        args=(job_id, period),
        daemon=True,
        name=f"signal-export-{job_id[-8:]}",
    ).start()
    return state


def export_trading_table(table: str, period: str) -> dict[str, object]:
    if table == "signals":
        return export_signal_analysis_bundle(period)
    periods = {
        "day": (24 * 3600, "сутки"),
        "week": (7 * 24 * 3600, "неделя"),
        "all": (None, "весь_период"),
    }
    if table != "closed" or period not in periods:
        raise ValueError("недопустимая таблица или период")
    seconds, period_label = periods[period]
    cutoff_ms = int((time.time() - seconds) * 1000) if seconds else 0
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerow(
        [
            "Время",
            "Монета",
            "Закрыто",
            "Цена",
            "Причина биржи",
            "После комиссий USDT",
        ]
    )
    rows = [
        x
        for x in live_trading_state()["recent_closed"]
        if int(x["closed_at_epoch_ms"]) >= cutoff_ms
    ]
    for x in rows:
        writer.writerow(
            [
                time.strftime(
                    "%Y-%m-%d %H:%M:%S",
                    time.localtime(int(x["closed_at_epoch_ms"]) / 1000),
                ),
                x["symbol"],
                x["qty"],
                x["price"],
                x["reason"],
                x.get("actual_net_pnl")
                if x.get("actual_net_pnl") is not None
                else x["net_pnl"],
            ]
        )
    stem = "закрытые_реальные_сделки"
    stamp = time.strftime("%Y%m%d_%H%M%S")
    REPORT_ROOT.mkdir(parents=True, exist_ok=True)
    final_path = REPORT_ROOT / f"{stem}_{period_label}_{stamp}.zip"
    with zipfile.ZipFile(final_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{stem}_{period_label}.csv", "\ufeff" + output.getvalue())
        archive.writestr(
            "ОПИСАНИЕ.txt",
            f"Период: {period_label}. Строк: {len(rows)}. "
            f"Сформировано: {time.strftime('%Y-%m-%d %H:%M:%S')}.\n",
        )
    return {
        "file": final_path.name,
        "size": final_path.stat().st_size,
        "rows": len(rows),
        "url": f"/reports/{quote(final_path.name)}",
    }



def _p90_fault_operation_relation(
    last_seen_value: object,
    operation_started_at: datetime | None,
) -> str:
    if operation_started_at is None:
        return "UNSCOPED"
    try:
        last_seen = datetime.fromisoformat(
            str(last_seen_value).replace("Z", "+00:00")
        )
        if last_seen.tzinfo is None:
            return "UNSCOPED"
        last_seen = last_seen.astimezone(UTC)
    except (TypeError, ValueError):
        return "UNSCOPED"
    return (
        "BEFORE_CURRENT_P90_OPERATION"
        if last_seen < operation_started_at
        else "CURRENT_OR_AFTER_P90_OPERATION"
    )


OPERATOR_ERROR_ATTENTION_RESET_AT = datetime(2026, 11, 7, 19, 18, 25, tzinfo=UTC)


def _current_operator_error_notice(last_seen: object, detected_at: datetime) -> bool:
    """Hide old notifications in active attention, never change durable faults."""
    if last_seen:
        try:
            occurred = datetime.fromisoformat(
                str(last_seen).replace("Z", "+00:00")
            )
        except (ValueError, TypeError):
            return True  # Unparseable evidence cannot be silently hidden.
    else:
        occurred = detected_at
    if occurred.tzinfo is None:
        return True
    return occurred.astimezone(UTC) >= OPERATOR_ERROR_ATTENTION_RESET_AT


def observer_runtime_fault_state() -> dict[str, object]:
    # Exact owner-directed attention epoch, Observer read-model ONLY.
    # No DELETE, automatic RESOLVED/ACK, or financial permission changes.
    observer_attention_reset_at = datetime(2026, 11, 9, 0, 40, tzinfo=UTC)
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            rows = connection.execute(
                """SELECT fault_id,severity,detected_at,exact_ids,payload
                     FROM runtime.lifecycle_faults
                    WHERE fault_code=%s AND state='OPEN'
                    ORDER BY detected_at DESC""",
                (OBSERVER_RUNTIME_FAULT_CODE,),
            ).fetchall()
            p90_operation = connection.execute(
                """SELECT request_id,created_at,state
                     FROM control.real_readiness_operations
                    WHERE scope_key=%s
                    ORDER BY created_at DESC,request_id DESC
                    LIMIT 1""",
                (P90_REAL_READINESS_SCOPE_KEY,),
            ).fetchone()

        operation_request_id = (
            str(p90_operation[0]) if p90_operation is not None else None
        )
        operation_started_at = (
            p90_operation[1].astimezone(UTC)
            if (
                p90_operation is not None
                and isinstance(p90_operation[1], datetime)
                and p90_operation[1].tzinfo is not None
            )
            else None
        )
        operation_state = (
            str(p90_operation[2]) if p90_operation is not None else None
        )

        items: list[dict[str, object]] = []
        archived_items: list[dict[str, object]] = []
        for fault_id, severity, detected_at, exact_ids, payload in rows:
            exact = dict(exact_ids or {})
            details = dict(payload or {})
            detected = detected_at.astimezone(UTC).isoformat()
            item = {
                "fault_id": str(fault_id),
                "fault_code": OBSERVER_RUNTIME_FAULT_CODE,
                "severity": str(severity),
                "detected_at": detected,
                "first_seen_at": str(details.get("first_seen_at") or detected),
                "last_seen_at": str(details.get("last_seen_at") or detected),
                "occurrence_count": int(details.get("occurrence_count") or 1),
                "error_type": str(details.get("error_type") or ""),
                "error_message": str(details.get("error_message") or ""),
                "service": str(
                    details.get("service")
                    or exact.get("service")
                    or "cripta-universal-entry-observer.service"
                ),
                "source_commit": str(
                    details.get("source_commit")
                    or exact.get("source_commit")
                    or ""
                ),
                "last_observer_epoch_id": details.get("last_observer_epoch_id"),
                "owner_resolution_required": bool(
                    details.get("owner_resolution_required", True)
                ),
                "last_resolution_reason": details.get("last_resolution_reason"),
                "last_resolved_by": details.get("last_resolved_by"),
                "last_resolved_at": details.get("last_resolved_at"),
                "p90_operation_relation": _p90_fault_operation_relation(
                    details.get("last_seen_at") or detected,
                    operation_started_at,
                ),
                "p90_operation_request_id": operation_request_id,
            }
            raw_seen = details.get("last_seen_at") or detected
            visible = _current_operator_error_notice(raw_seen, detected_at)
            # Invalid or naive timestamps are NOT silently hidden.
            try:
                when = datetime.fromisoformat(
                    str(raw_seen).replace("Z", "+00:00")
                )
            except (ValueError, TypeError):
                pass
            else:
                if (
                    when.tzinfo is not None
                    and str(details.get("error_type") or "").startswith("P90Real")
                ):
                    # Only legacy P90 recovery/compatibility faults were in
                    # the 19-item stale operator queue at the owner reset.
                    # Other Observer error types remain visible unchanged.
                    visible = (
                        visible
                        and when.astimezone(UTC) >= observer_attention_reset_at
                    )
            if visible:
                items.append(item)
            else:
                archived_items.append(item)
    except (psycopg.Error, TypeError, ValueError) as exc:
        return {
            "state": "unavailable",
            "count": 0,
            "items": [],
            "archived_items": [],
            "historical_open_count": 0,
            "superseded_count": 0,
            "error": f"{type(exc).__name__}: {exc}",
        }

    historical_open_count = len(items) + len(archived_items)
    return {
        "state": "red" if items else "clear",
        "count": len(items),
        "items": items,
        "archived_items": archived_items,
        "attention_reset_at": observer_attention_reset_at.isoformat(),
        "historical_open_count": historical_open_count,
        "superseded_count": 0,
        "p90_operation_request_id": operation_request_id,
        "p90_operation_started_at": (
            operation_started_at.isoformat()
            if operation_started_at is not None else None
        ),
        "p90_operation_state": operation_state,
        "error": None,
    }


def merge_observer_fault_health(
    health: dict[str, object],
    observer_faults: dict[str, object],
) -> dict[str, object]:
    merged = dict(health)
    issues = list(merged.get("issues") or [])
    state = str(observer_faults.get("state") or "unavailable")
    if state == "unavailable":
        merged["state"] = "red"
        issues.append(
            {
                "code": "OBSERVER_DURABLE_FAULT_READ_UNAVAILABLE",
                "message": (
                    "RED · durable observer fault journal unavailable: "
                    + str(observer_faults.get("error") or "unknown error")
                ),
            }
        )
    elif int(observer_faults.get("count") or 0) > 0:
        merged["state"] = "red"
        issues.append(
            {
                "code": OBSERVER_RUNTIME_FAULT_CODE,
                "message": (
                    "RED · unresolved Universal Entry observer runtime faults: "
                    + str(observer_faults.get("count"))
                ),
            }
        )
    merged["issues"] = issues
    return merged


def resolve_observer_runtime_fault(
    connection: psycopg.Connection,
    *,
    fault_id: str,
    reason: str,
    operator: str,
    resolved_at: datetime,
) -> bool:
    exact_fault_id = fault_id.strip()
    exact_reason = reason.strip()
    exact_operator = operator.strip()
    if not exact_fault_id:
        raise ValueError("fault_id обязателен")
    if len(exact_fault_id) > 160:
        raise ValueError("fault_id слишком длинный")
    if not exact_reason:
        raise ValueError("причина resolution обязательна")
    if len(exact_reason) > 1000:
        raise ValueError("причина resolution слишком длинная")
    if not exact_operator:
        raise ValueError("operator не определён")
    current = resolved_at.astimezone(UTC)
    row = connection.execute(
        """UPDATE runtime.lifecycle_faults
              SET state='RESOLVED',
                  resolved_at=%s,
                  payload=payload || jsonb_build_object(
                      'last_resolution_reason',%s::text,
                      'last_resolved_by',%s::text,
                      'last_resolved_at',%s::text
                  )
            WHERE fault_id=%s
              AND fault_code=%s
              AND state='OPEN'
            RETURNING fault_id""",
        (
            current,
            exact_reason,
            exact_operator,
            current.isoformat(),
            exact_fault_id,
            OBSERVER_RUNTIME_FAULT_CODE,
        ),
    ).fetchone()
    return row is not None



def confirm_observer_faults_displayed(
    connection: psycopg.Connection,
    *,
    fault_ids: list[str],
    operator: str,
    displayed_at: datetime,
) -> int:
    """Authenticated browser receipt, not owner resolution or trading approval."""
    unique = list(dict.fromkeys(fault_ids))
    if not unique or len(unique) > 100:
        raise ValueError("неверное число fault IDs")
    if any(not isinstance(value, str) or not value.startswith("observer-fault-")
           or len(value) > 160 for value in unique):
        raise ValueError("некорректный fault_id")
    exact_operator = operator.strip()
    if not exact_operator:
        raise ValueError("operator не определён")
    current = displayed_at.astimezone(UTC)
    result = connection.execute(
        """UPDATE runtime.lifecycle_fault_deliveries d
              SET state='ACKNOWLEDGED',
                  attempts=d.attempts+1,
                  last_attempt_at=%s,
                  delivered_at=coalesce(d.delivered_at,%s),
                  acknowledged_at=%s,
                  payload=d.payload || jsonb_build_object(
                      'displayed_by',%s::text,
                      'displayed_at',%s::text
                  ),
                  updated_at=clock_timestamp()
             FROM runtime.lifecycle_faults f
            WHERE f.fault_id=d.fault_id
              AND f.fault_code=%s AND f.state='OPEN'
              AND d.channel='DASHBOARD_INBOX'
              AND d.state IN ('PENDING','ESCALATION_REQUIRED')
              AND d.fault_id=ANY(%s)""",
        (
            current, current, current, exact_operator, current.isoformat(),
            OBSERVER_RUNTIME_FAULT_CODE, unique,
        ),
    )
    return int(result.rowcount)



def snapshot() -> dict[str, object]:
    global _cache
    now = time.monotonic()
    if _cache and now - _cache[0] < 10:
        return _cache[1]
    download = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    expansion_download = (
        json.loads(EXPANSION_STATE.read_text(encoding="utf-8")) if EXPANSION_STATE.exists() else {}
    )
    active_download = expansion_download or download
    connectivity = (
        json.loads(CONNECTIVITY_STATE.read_text(encoding="utf-8"))
        if CONNECTIVITY_STATE.exists()
        else {"state": "not-started"}
    )
    private_api = (
        json.loads(PRIVATE_API_STATE.read_text(encoding="utf-8"))
        if PRIVATE_API_STATE.exists()
        else {"state": "not-checked"}
    )
    try:
        bots = bot_control_state()
    except Exception as exc:
        bots = {
            "bots": [],
            "events": [],
            "execution_gate": "database-error",
            "error": f"{type(exc).__name__}: {exc}",
        }
    try:
        opportunities = opportunity_state()
    except Exception as exc:
        opportunities = {
            "counts": {},
            "source_quality_counts": {},
            "items": [],
            "error": f"{type(exc).__name__}: {exc}",
        }
    market_publication_quality = market_publication_quality_state()
    try:
        live_trading = live_trading_state()
    except Exception as exc:
        live_trading = {"wallet": None, "positions": [], "error": f"{type(exc).__name__}: {exc}"}
    safety = (
        json.loads(SAFETY_STATE.read_text(encoding="utf-8"))
        if SAFETY_STATE.exists()
        else {"state": "not-started"}
    )
    backup = (
        json.loads(BACKUP_STATE.read_text(encoding="utf-8"))
        if BACKUP_STATE.exists()
        else {"state": "not-started"}
    )
    private_runtime = (
        json.loads(PRIVATE_RUNTIME_STATE.read_text(encoding="utf-8"))
        if PRIVATE_RUNTIME_STATE.exists()
        else {"private": {"state": "not-started"}, "trade": {"state": "not-started"}}
    )
    health = (
        json.loads(HEALTH_STATE.read_text(encoding="utf-8"))
        if HEALTH_STATE.exists()
        else {"state": "unknown", "issues": []}
    )
    observer_faults = observer_runtime_fault_state()
    health = merge_observer_fault_health(health, observer_faults)
    entry_shadow = (
        json.loads(ENTRY_SHADOW_STATE.read_text(encoding="utf-8"))
        if ENTRY_SHADOW_STATE.exists()
        else {"state": "не запущен", "running": False, "assets": []}
    )
    entry_comparison = (
        json.loads(ENTRY_COMPARISON_STATE.read_text(encoding="utf-8"))
        if ENTRY_COMPARISON_STATE.exists()
        else {"rows": [], "state": "not-built"}
    )
    raw = DATA_ROOT / "datasets" / "raw" / PERIOD
    symbols = []
    roles = {
        **{symbol: "trading" for symbol in TRADING_UNIVERSE},
        **{symbol: "indicator" for symbol in INDICATORS},
        **{symbol: "excluded_meme" for symbol in EXCLUDED_MEMES},
    }
    tickers = live_tickers()
    for symbol in sorted(roles):
        root = raw / symbol
        trades = root / "public_trades"
        books = root / "orderbook"
        ticker = tickers.get(symbol)
        light, reason = traffic_light(symbol, ticker)
        symbols.append(
            {
                "symbol": symbol,
                "role": roles[symbol],
                "public_trade_files": len(list(trades.glob("*.csv.gz"))) if trades.exists() else 0,
                "orderbook_files": len(list(books.glob("*.data.zip"))) if books.exists() else 0,
                "bytes": directory_bytes(root),
                "traffic_light": light,
                "traffic_reason": reason,
                "market": ticker or {},
            }
        )
    order = {"green": 0, "yellow": 1, "red": 2}
    symbols.sort(
        key=lambda x: (order[x["traffic_light"]], -float(x["market"].get("turnover24h", 0)))
    )
    disk = shutil.disk_usage(DATA_ROOT)
    research = APP_ROOT / "research"
    scripts = sorted(p.name for p in research.glob("*") if p.is_file()) if research.exists() else []
    current_root = APP_ROOT / "current"
    current_code = {
        "release": current_root.resolve().name if current_root.exists() else "",
        "bytes": directory_bytes(current_root.resolve()) if current_root.exists() else 0,
        "source_modules": len(list((current_root / "src").glob("**/*.py")))
        if current_root.exists()
        else 0,
        "research_scripts": len(list((current_root / "scripts").glob("**/*.py")))
        if current_root.exists()
        else 0,
        "tests": len(list((current_root / "tests").glob("**/*.py")))
        if current_root.exists()
        else 0,
        "status": "baseline-not-activated" if current_root.exists() else "missing",
    }
    jobs: dict[str, object] = {}
    job_items = []
    for state in ("queued", "running", "completed", "failed"):
        path = DATA_ROOT / "jobs" / state
        entries = (
            sorted(
                (p for p in path.iterdir() if p.is_dir()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if path.exists()
            else []
        )
        jobs[state] = len(entries)
        for entry in entries[:25]:
            status_path = entry / "status.json"
            status = (
                json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
            )
            manifest = status.get("manifest", {})
            job_items.append(
                {
                    "job_id": entry.name,
                    "state": state,
                    "title": manifest.get("title", ""),
                    "line": manifest.get("line", ""),
                    "symbols": manifest.get("dataset", {}).get("symbols", []),
                    "dependencies": manifest.get("dependencies", []),
                    "duration_seconds": status.get("duration_seconds"),
                    "exit_code": status.get("exit_code"),
                    "error": status.get("error", ""),
                    "report_path": status.get("report_path", ""),
                }
            )
    jobs["items"] = job_items
    legacy_root = DATA_ROOT / "legacy"
    legacy_items = []
    if legacy_root.exists():
        for item in sorted((p for p in legacy_root.iterdir() if p.is_dir()), key=lambda p: p.name):
            reports = item / "reports"
            modules = item / "src" / "bybit_workbench" / "research"
            legacy_items.append(
                {
                    "name": item.name,
                    "bytes": directory_bytes(item),
                    "files": len(command("find", str(item), "-type", "f", "-printf", ".")),
                    "report_roots": len([p for p in reports.iterdir() if p.is_dir()])
                    if reports.exists()
                    else 0,
                    "research_modules": len(list(modules.glob("*.py"))) if modules.exists() else 0,
                    "reports": sorted(p.name for p in reports.iterdir() if p.is_dir())
                    if reports.exists()
                    else [],
                    "modules": sorted(p.name for p in modules.glob("*.py"))
                    if modules.exists()
                    else [],
                }
            )
    payload: dict[str, object] = {
        "generated_at_epoch": int(time.time()),
        "host": command("hostname"),
        "period": PERIOD,
        "evaluation_start": download.get("evaluation_start"),
        "evaluation_end": download.get("evaluation_end"),
        "download": active_download,
        "disk": {"total": disk.total, "used": disk.used, "free": disk.free},
        "symbols": symbols,
        "market_selection": {
            "updated_every_seconds": 30,
            "green": "оборот ≥ $25 млн; OI ≥ $10 млн; спред ≤ 8 б.п.; |funding| ≤ 0,05%",
            "yellow": "не критично, но хотя бы один зелёный порог не выполнен",
            "red": "индикатор/мем/нет котировки либо оборот < $5 млн, OI < $2 млн, спред > 20 б.п., |funding| > 0,20%",
        },
        "jobs": jobs,
        "legacy": legacy_items,
        "scripts": scripts,
        "current_code": current_code,
        "connectivity": connectivity,
        "private_api": private_api,
        "bots": bots,
        "opportunities": opportunities,
        "market_publication_quality": market_publication_quality,
        "live_trading": live_trading,
        "safety": safety,
        "backup": backup,
        "private_runtime": private_runtime,
        "health": health,
        "observer_faults": observer_faults,
        "entry_comparison": entry_comparison,
        "entry_shadow": entry_shadow,
        "services": {name: service_state(name) for name in ALLOWED_SERVICES},
        "technologies": {
            "os": command("bash", "-lc", ". /etc/os-release; printf '%s' \"$PRETTY_NAME\""),
            "python": command("python3", "--version"),
            "nginx": command("nginx", "-v"),
            "postgresql": command("psql", "--version"),
            "service_manager": "systemd",
            "data_filesystem": command("findmnt", "-n", "-o", "FSTYPE", str(DATA_ROOT)),
        },
    }
    _cache = (now, payload)
    return payload


def package_project() -> dict[str, object]:
    """Create a clean source-and-trading evidence archive with a full PostgreSQL dump."""
    if not _package_lock.acquire(blocking=False):
        raise RuntimeError("другой архив проекта уже формируется")
    database_dump_path: Path | None = None
    try:
        now = time.time()
        cutoff_seconds, cutoff_ms = now - 72 * 3600, int((now - 72 * 3600) * 1000)
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        REPORT_ROOT.mkdir(parents=True, exist_ok=True)
        final_path = REPORT_ROOT / f"cripta_project_trading_3d_{stamp}.zip"
        partial_path = final_path.with_suffix(".zip.partial")
        manifest: dict[str, object] = {
            "создано": time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(now)),
            "период_торговых_данных": "последние 72 часа",
            "назначение": "исходный код проекта и сведения для разбора реальной торговли",
            "postgresql": {
                "охват": "полная логическая копия базы cripta на момент упаковки",
                "формат": "pg_dump custom",
                "восстановление": "см. postgresql/ВОССТАНОВЛЕНИЕ.txt",
            },
            "файлы": [],
            "таблицы": [],
            "исключено": [
                "пароли, ключи API, токены и авторизация",
                "виртуальные окружения и кэши",
                "сырые рыночные архивы и старые ZIP-пакеты",
            ],
        }
        seen: set[str] = set()
        source_suffixes = {
            ".py",
            ".html",
            ".js",
            ".css",
            ".sql",
            ".service",
            ".timer",
            ".sh",
            ".ps1",
            ".toml",
            ".yaml",
            ".yml",
            ".md",
            ".txt",
            ".docx",
            ".pdf",
            ".json",
            ".csv",
            ".spec",
            ".lock",
        }
        report_suffixes = {".csv", ".json", ".jsonl", ".html", ".md", ".txt", ".log"}
        excluded_parts = {
            ".venv",
            "venv",
            "__pycache__",
            ".git",
            "node_modules",
            "datasets",
            "cache",
            "staging",
            "backup",
            "backups",
        }

        with zipfile.ZipFile(
            partial_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as archive:

            def add_file(
                path: Path, name: str, *, max_size: int = 25 * 1024 * 1024
            ) -> None:
                if name in seen or not path.is_file() or path.stat().st_size > max_size:
                    return
                digest = hashlib.sha256()
                with path.open("rb") as source:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(block)
                archive.write(path, name)
                seen.add(name)
                manifest["файлы"].append(
                    {"путь": name, "размер": path.stat().st_size, "sha256": digest.hexdigest()}
                )

            for path in APP_ROOT.rglob("*"):
                try:
                    relative = path.relative_to(APP_ROOT)
                    if excluded_parts.intersection(relative.parts) or "reports" in relative.parts:
                        continue
                    if path.is_file() and path.suffix.lower() in source_suffixes:
                        add_file(path, f"исходники/{relative.as_posix()}")
                except (OSError, PermissionError):
                    continue
            for document_name in (
                "PROJECT_ARCHITECTURE_RU.md",
                "MAYAK_ARCHITECTURE_PRINCIPLES_RU.md",
                "STRATEGY_DISPATCHER_ARCHITECTURE_RU.md",
            ):
                document = APP_ROOT / "docs" / document_name
                if not document.is_file():
                    raise RuntimeError(
                        f"обязательный архитектурный документ отсутствует: {document_name}"
                    )
                add_file(document, f"исходники/docs/{document_name}")
            for config in Path("/etc/systemd/system").glob("cripta-*.*"):
                try:
                    add_file(config, f"конфигурация/systemd/{config.name}")
                except (OSError, PermissionError):
                    pass
            for config in Path("/etc/nginx/sites-enabled").glob("*cripta*"):
                try:
                    add_file(config, f"конфигурация/nginx/{config.name}")
                except (OSError, PermissionError):
                    pass

            database_dump_path = REPORT_ROOT / f".cripta_postgresql_{stamp}.dump.partial"
            pg_dump = shutil.which("pg_dump") or "/usr/bin/pg_dump"
            dump_result = subprocess.run(
                [
                    pg_dump,
                    "--dbname=dbname=cripta user=cripta host=/var/run/postgresql",
                    "--format=custom",
                    "--compress=6",
                    "--no-owner",
                    "--no-privileges",
                    f"--file={database_dump_path}",
                ],
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            if dump_result.returncode != 0 or not database_dump_path.is_file():
                detail = dump_result.stderr.strip() or "pg_dump не создал файл"
                raise RuntimeError(f"не удалось выгрузить PostgreSQL: {detail}")
            add_file(
                database_dump_path,
                "postgresql/cripta_full.dump",
                max_size=512 * 1024 * 1024,
            )
            archive.writestr(
                "postgresql/ВОССТАНОВЛЕНИЕ.txt",
                "Полная логическая копия PostgreSQL базы cripta.\n\n"
                "Содержит все схемы, таблицы, данные, последовательности, связи и индексы "
                "на согласованный момент упаковки. Владельцы объектов и права доступа "
                "намеренно не переносятся.\n\n"
                "Пример восстановления в заранее созданную пустую базу:\n"
                "pg_restore --no-owner --no-privileges --dbname=ИМЯ_БАЗЫ cripta_full.dump\n\n"
                "Для просмотра состава без восстановления:\n"
                "pg_restore --list cripta_full.dump\n",
            )

            report_roots = (
                APP_ROOT / "reports",
                DATA_ROOT / "reports",
                Path("/var/lib/cripta"),
                Path("/srv/cripta-share/logs"),
            )
            for root in report_roots:
                if not root.exists():
                    continue
                for path in root.rglob("*"):
                    try:
                        if (
                            path.is_file()
                            and path.suffix.lower() in report_suffixes
                            and path.stat().st_mtime >= cutoff_seconds
                        ):
                            label = (
                                "состояние_и_журналы"
                                if str(root).startswith("/var/lib") or str(root).endswith("logs")
                                else "торговые_отчёты"
                            )
                            add_file(
                                path, f"{label}/{root.name}/{path.relative_to(root).as_posix()}"
                            )
                    except (OSError, PermissionError):
                        continue

            tables = (
                "runtime.executions",
                "runtime.trade_commands",
                "runtime.private_events",
                "runtime.connection_events",
                "runtime.reconciliation_runs",
                "monitoring.opportunities",
                "monitoring.opportunity_events",
                "runtime.hot_orders",
                "runtime.hot_positions",
                "runtime.wallet_latest",
                "runtime.trade_settings",
                "runtime.trade_settings_history",
                "runtime.entry_decisions",
                "mayak_v2.snapshots",
                "analytics.market_minutes",
                "mayak_v2.events",
                "mayak_v2.state_events",
                "mayak_v2.observation_journal",
                "mayak_v2.liquidations",
                "supervisor.snapshots",
                "supervisor.transitions",
                "strategy_dispatcher.runs",
                "strategy_dispatcher.assessments",
                "research_context.event_links",
                "strategy_entry.strategy_cards",
                "strategy_entry.strategy_activations",
                "strategy_entry.strategy_activation_events",
                "strategy_entry.entry_plans",
                "strategy_entry.exit_plans",
                "strategy_entry.strategy_signals",
                "strategy_entry.strategy_attempts",
                "strategy_entry.entry_decisions",
                "strategy_entry.context_links",
                "strategy_entry.sensor_links",
                "strategy_entry.execution_requests",
                "strategy_entry.notifications",
                "strategy_entry.shadow_parity_runs",
                "strategy_entry.shadow_parity_events",
            )
            time_names = (
                "exec_time_ms",
                "requested_at_epoch_ms",
                "event_time_ms",
                "occurred_at_epoch_ms",
                "received_at_epoch_ms",
                "creation_time_ms",
                "at_epoch_ms",
                "signal_at_epoch_ms",
                "created_at_epoch_ms",
                "started_at_epoch_ms",
                "refreshed_at_epoch_ms",
                "decided_at_epoch_ms",
                "observed_at_epoch_ms",
                "approved_at",
                "updated_at",
                "created_at",
                "linked_at",
                "detected_at",
                "context_observed_at",
                "sensor_observed_at",
                "requested_at",
                "finished_at",
                "started_at",
                "event_at",
                "enabled_at",
                "disabled_at",
                "observed_at",
                "occurred_at",
            )
            with psycopg.connect(
                "dbname=cripta user=cripta host=/var/run/postgresql"
            ) as connection:
                for table in tables:
                    schema, table_name = table.split(".")
                    column_rows = connection.execute(
                        "SELECT column_name,data_type FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
                        (schema, table_name),
                    ).fetchall()
                    columns = [row[0] for row in column_rows]
                    column_types = {row[0]: row[1] for row in column_rows}
                    if not columns:
                        continue
                    time_column = next((name for name in time_names if name in columns), None)
                    query, parameters = f'SELECT * FROM "{schema}"."{table_name}"', ()
                    if time_column:
                        if column_types[time_column].startswith("timestamp"):
                            query += f' WHERE "{time_column}" >= to_timestamp(%s) ORDER BY "{time_column}"'
                            parameters = (cutoff_seconds,)
                        else:
                            query += f' WHERE "{time_column}" >= %s ORDER BY "{time_column}"'
                            parameters = (cutoff_ms,)
                    cursor = connection.execute(query, parameters)
                    rows = cursor.fetchall()
                    output = "".join(
                        json.dumps(dict(zip(columns, row)), ensure_ascii=False, default=str) + "\n"
                        for row in rows
                    )
                    export_path = f"торговая_база/{table}.jsonl"
                    archive.writestr(export_path, output)
                    timestamps = [
                        row[columns.index(time_column)]
                        for row in rows
                        if time_column and row[columns.index(time_column)] is not None
                    ]
                    manifest["таблицы"].append(
                        {
                            "schema": schema,
                            "таблица": table,
                            "table": table_name,
                            "строк": len(rows),
                            "row_count": len(rows),
                            "min_timestamp": str(min(timestamps)) if timestamps else None,
                            "max_timestamp": str(max(timestamps)) if timestamps else None,
                            "exported_jsonl": export_path,
                            "ограничение": "72 часа" if time_column else "текущий снимок",
                        }
                    )
            commit_result = subprocess.run(
                ["git", "-C", str(APP_ROOT), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            branch_result = subprocess.run(
                ["git", "-C", str(APP_ROOT), "branch", "--show-current"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            state_result = subprocess.run(
                ["git", "-C", str(APP_ROOT), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            static_head = APP_ROOT / "PROJECT_GIT_HEAD.txt"
            static_state = APP_ROOT / "PROJECT_TREE_STATE.json"
            commit_sha = (
                commit_result.stdout.strip()
                if commit_result.returncode == 0
                else static_head.read_text(encoding="utf-8").strip()
                if static_head.is_file()
                else "UNKNOWN"
            )
            if state_result.returncode == 0:
                branch = branch_result.stdout.strip() or "DETACHED"
                dirty = bool(state_result.stdout.strip())
            elif static_state.is_file():
                saved_state = json.loads(static_state.read_text(encoding="utf-8"))
                branch = str(saved_state.get("branch") or "UNKNOWN")
                dirty = bool(saved_state.get("dirty", True))
            else:
                branch, dirty = "UNKNOWN", True
            source_rows = sorted(
                (
                    str(item["путь"]),
                    str(item["sha256"]),
                )
                for item in manifest["файлы"]
                if str(item["путь"]).startswith("исходники/")
            )
            source_fingerprint = hashlib.sha256(
                json.dumps(source_rows, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            ).hexdigest()
            tree_state = {
                "commit": commit_sha,
                "branch": branch,
                "dirty": dirty,
                "archive_created_at": manifest["создано"],
                "source_fingerprint": source_fingerprint,
            }
            archive.writestr("PROJECT_GIT_HEAD.txt", commit_sha + "\n")
            archive.writestr(
                "PROJECT_TREE_STATE.json",
                json.dumps(tree_state, ensure_ascii=False, indent=2),
            )
            database_manifest = {
                "database_dump_created_at": manifest["создано"],
                "project_commit_fingerprint": commit_sha,
                "project_tree_state": tree_state,
                "schema_version": (
                    "runtime-audit-v2/mayak-causal-v2/supervisor-shadow-v1/"
                    "strategy-entry-u3"
                ),
                "tables": manifest["таблицы"],
            }
            archive.writestr(
                "postgresql/DATABASE_MANIFEST.json",
                json.dumps(database_manifest, ensure_ascii=False, indent=2),
            )
            archive.writestr("МАНИФЕСТ.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        partial_path.replace(final_path)
        return {
            "status": "готово",
            "file": final_path.name,
            "path": str(final_path),
            "size": final_path.stat().st_size,
            "files": len(manifest["файлы"]),
            "tables": manifest["таблицы"],
        }
    finally:
        if database_dump_path is not None:
            database_dump_path.unlink(missing_ok=True)
        _package_lock.release()


# U6_STRATEGY_API_BEGIN
def _u6_multi_strategy_observer_ready() -> bool:
    """Use the single canonical pre-arm observer readiness predicate."""
    try:
        payload = json.loads(
            UNIVERSAL_ENTRY_OBSERVER_STATE.read_text(encoding="utf-8")
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return observer_arm_ready(
        payload,
        LOADED_RELEASE_COMMIT,
        datetime.now(UTC),
    )

def _u6_p90_real_v3_stage_ready() -> tuple[bool, str]:
    """Exact gate-closed staged readiness used immediately before gate OPEN."""
    try:
        payload = json.loads(UNIVERSAL_ENTRY_OBSERVER_STATE.read_text(encoding="utf-8"))
        updated = datetime.fromisoformat(str(payload.get("updated_at") or ""))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return False, "OBSERVER_STATUS_UNREADABLE:" + type(exc).__name__
    if updated.tzinfo is None or updated.utcoffset() is None:
        return False, "OBSERVER_TIMESTAMP_INVALID"
    now = datetime.now(UTC)
    identity = inspect_source_live_identity(loaded_commit=LOADED_RELEASE_COMMIT,
                                            source=APP_ROOT / "source_checkout")
    gateway = identity.gateway_evidence or {}
    observer_commit = gateway.get("component_identities", {}).get("OBSERVER", {}).get(
        "component_commit", LOADED_RELEASE_COMMIT)
    if not identity.ok or not observer_arm_ready(payload, observer_commit, now):
        return False, (
            "OBSERVER_STAGE_NOT_READY:"
            + str(payload.get("state") or "UNKNOWN")
            + ":" + str(payload.get("p90_owner_arm_stage") or "NONE")
        )
    observer_state = str(payload.get("state") or "")
    if (
        observer_state == "RUNNING"
        and payload.get("p90_owner_arm_stage") != "READY"
    ):
        return False, "OBSERVER_STAGE_NOT_READY:RUNNING:" + str(
            payload.get("p90_owner_arm_stage") or "NONE"
        )
    if observer_state == "R06_PG_NO_ORDER_SOURCE_ONLY":
        sensor = payload.get("sensor_status")
        if (
            payload.get("trading_effect") != "NONE"
            or not isinstance(sensor, dict)
            or sensor.get("financial_ready") is not False
        ):
            return False, "OBSERVER_STAGE_SOURCE_ONLY_CONTRACT_DRIFT"

    fresh_after = now - timedelta(seconds=8)
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        connection.execute("BEGIN READ ONLY")
        gate = connection.execute(
            "SELECT enabled,reason FROM control.execution_gates "
            "WHERE mode='mainnet'"
        ).fetchone()
        if gate != (False, P90_OWNER_ARM_STAGE_GATE_REASON):
            return False, "P90_REAL_OWNER_ARM_STAGE_GATE_DRIFT"

        permissions = connection.execute(
            """SELECT strategy_id,strategy_version
                 FROM strategy_entry.execution_permissions
                WHERE enabled=true ORDER BY strategy_id"""
        ).fetchall()
        if {
            (str(row[0]), str(row[1])) for row in permissions
        } != {
            (P90_MAIN_ID, P90_REAL_V3_VERSION),
            (P90_SUB_ID, P90_REAL_V3_VERSION),
        }:
            return False, "P90_REAL_OWNER_ARM_STAGE_PERMISSION_DRIFT"

        if connection.execute(
            """SELECT count(*) FROM control.live_arm_sessions
                WHERE state='ACTIVE' AND release_commit=%s
                  AND strategy_version=%s
                  AND strategy_id IN (%s,%s)""",
            (
                LOADED_RELEASE_COMMIT,
                P90_REAL_V3_VERSION,
                P90_MAIN_ID,
                P90_SUB_ID,
            ),
        ).fetchone() != (5,):
            return False, "P90_REAL_OWNER_ARM_STAGE_SESSION_DRIFT"

        if connection.execute(
            """SELECT count(*) FROM control.account_live_arm_sessions
                WHERE state='ACTIVE' AND release_commit=%s
                  AND strategy_version=%s
                  AND strategy_id IN (%s,%s)""",
            (
                LOADED_RELEASE_COMMIT,
                P90_REAL_V3_VERSION,
                P90_MAIN_ID,
                P90_SUB_ID,
            ),
        ).fetchone() != (5,):
            return False, "P90_REAL_OWNER_ARM_STAGE_ACCOUNT_SESSION_DRIFT"

        health = connection.execute(
            """SELECT trading_account_id,release_commit,state,observed_at
                 FROM runtime.entry_consumer_health
                ORDER BY trading_account_id"""
        ).fetchall()
        expected_accounts = {
            "ta-2122c81ecff14f3b85b102db605212f7",
            "ta-853ac5fcd58185697396d33cd57459fa",
        }
        current_accounts = {
            str(row[0])
            for row in health
            if (
                str(row[1]) == LOADED_RELEASE_COMMIT
                and str(row[2]) == "READY"
                and isinstance(row[3], datetime)
                and row[3].tzinfo is not None
                and row[3].astimezone(UTC) >= fresh_after
            )
        }
        if current_accounts != expected_accounts:
            return False, "P90_REAL_ENTRY_CONSUMERS_NOT_READY"

        if connection.execute(
            """SELECT count(*) FROM control.release_arm_incidents
                WHERE release_commit=%s AND state='OPEN'""",
            (LOADED_RELEASE_COMMIT,),
        ).fetchone() != (0,):
            return False, "P90_REAL_OPEN_RUNTIME_INCIDENT"

    return True, "READY"


def _u6_wait_p90_real_v3_stage_ready(
    *, timeout_seconds: float = 120.0,
) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout_seconds
    last_detail = "P90_REAL_OWNER_ARM_STAGE_NOT_STARTED"
    while time.monotonic() < deadline:
        ready, detail = _u6_p90_real_v3_stage_ready()
        if ready:
            return True, detail
        last_detail = detail
        time.sleep(0.25)
    return False, last_detail


U6_STRATEGY_GET_PATH = "/api/strategies"
U6_STRATEGY_CREATE_PATH = "/api/strategies/create"
U6_STRATEGY_VERSION_PATH = "/api/strategies/version"
U6_STRATEGY_ACTIVATION_PATH = "/api/strategies/activation"
U6_STRATEGY_EXECUTION_PERMISSION_PATH = "/api/strategies/execution-permission"
U6_STRATEGY_FINANCIAL_ACCOUNTS_PATH = "/api/strategies/financial-accounts"
U6_STRATEGY_FINANCIAL_ACCOUNT_SET_PATH = "/api/strategies/financial-account"
R1_MICRO_LIVE_PATH = "/api/r1/micro-live"
R1_MICRO_LIVE_STATUS_PATH = "/api/r1/micro-live/status"
R1_UNIFIED_PREARM_STATUS_PATH = "/api/r1/unified/prearm-status"
R1_UNIFIED_MICRO_LIVE_PATH = "/api/r1/unified/micro-live"
P90_REAL_V3_PREARM_PATH = "/api/p90l90/real-v3/prearm"
P90_REAL_V3_PREARM_EVIDENCE_PATH = "/api/p90l90/real-v3/prearm-evidence"
P90_REAL_V3_ARM_PATH = "/api/p90l90/real-v3/arm"
P90_REAL_V3_PREPARE_PATH = "/api/p90l90/real-v3/prepare"
U6_STRATEGY_POST_PATHS = {
    U6_STRATEGY_CREATE_PATH,
    U6_STRATEGY_VERSION_PATH,
    U6_STRATEGY_ACTIVATION_PATH,
    U6_STRATEGY_EXECUTION_PERMISSION_PATH,
    U6_STRATEGY_FINANCIAL_ACCOUNT_SET_PATH,
    R1_MICRO_LIVE_PATH,
    R1_UNIFIED_MICRO_LIVE_PATH,
    P90_REAL_V3_PREARM_PATH,
    P90_REAL_V3_PREARM_EVIDENCE_PATH,
    P90_REAL_V3_ARM_PATH,
    P90_REAL_V3_PREPARE_PATH,
}


def _u6_json(handler: object, status: int, payload: dict[str, object]) -> None:
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    handler.send_body(status, body, "application/json; charset=utf-8")


def _u6_request_json(handler: object) -> dict[str, object]:
    length = int(handler.headers.get("Content-Length", "0"))
    if length <= 0 or length > 262_144:
        raise ValueError("недопустимый размер Strategy request")
    payload = json.loads(handler.rfile.read(length))
    if not isinstance(payload, dict):
        raise ValueError("Strategy request must be a JSON object")
    return payload


def _u6_parse_timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} is required")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"{label} must include timezone")
    return parsed.astimezone(UTC)


def _u6_send_catalog(handler: object) -> None:
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            strategies = StrategyDashboardStore(connection).list_catalog(
                observer_ready=_u6_multi_strategy_observer_ready()
            )
        _u6_json(
            handler,
            200,
            {
                "strategies": strategies,
                "strategy_template": strategy_authoring_template(),
                "symbol_catalog": sorted(
                    set(TRADING_UNIVERSE)
                    | set(INDICATORS)
                    | {
                        str(symbol)
                        for item in strategies
                        for symbol in item.get("symbols", [])
                    }
                ),
                "context_feature_catalog": strategy_context_feature_catalog(),
                "context_modes": ["OFF", "OBSERVE", "CONDITION", "RANKING"],
                "generated_at": datetime.now(UTC).isoformat(),
            },
        )
    except (ValueError, psycopg.Error) as exc:
        _u6_json(handler, 500, {"error": str(exc)})


def _u6_create_strategy(handler: object, request: dict[str, object]) -> None:
    card = request.get("card")
    if not isinstance(card, dict):
        raise ValueError("card object is required")
    payload = dict(card)
    payload["strategy_id"] = f"strategy-{secrets.token_hex(8)}"
    operator = handler.session_user() or "UNKNOWN"
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        created = StrategyDashboardStore(connection).create_strategy(
            payload=payload,
            approved_at=datetime.now(UTC),
            operator=operator,
        )
    _u6_json(
        handler,
        201,
        {
            "status": "CREATED",
            "strategy_id": created.strategy_id,
            "strategy_version": created.strategy_version,
            "strategy_config_fingerprint": created.strategy_config_fingerprint,
            "activation_state": "NOT SET",
            "entry_plan_fingerprints": [],
            "exit_plan_fingerprints": [],
        },
    )


def _u6_create_version(handler: object, request: dict[str, object]) -> None:
    base = request.get("base")
    card = request.get("card")
    if not isinstance(base, dict) or not isinstance(card, dict):
        raise ValueError("base and card objects are required")
    operator = handler.session_user() or "UNKNOWN"
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        created = StrategyDashboardStore(connection).create_new_version(
            base_strategy_id=str(base.get("strategy_id") or ""),
            base_strategy_version=str(base.get("strategy_version") or ""),
            base_strategy_config_fingerprint=str(
                base.get("strategy_config_fingerprint") or ""
            ),
            payload=card,
            approved_at=datetime.now(UTC),
            operator=operator,
        )
    _u6_json(
        handler,
        201,
        {
            "status": "CREATED",
            "strategy_id": created.strategy_id,
            "strategy_version": created.strategy_version,
            "strategy_config_fingerprint": created.strategy_config_fingerprint,
            "activation_state": "NOT SET",
            "entry_plan_fingerprints": [],
            "exit_plan_fingerprints": [],
        },
    )


def _u6_set_activation(handler: object, request: dict[str, object]) -> None:
    strategy_id = str(request.get("strategy_id") or "")
    strategy_version = str(request.get("strategy_version") or "")
    if (
        strategy_version == P90_REAL_V3_VERSION
        and strategy_id in {P90_MAIN_ID, P90_SUB_ID}
    ):
        raise ValueError("P90_REAL_V3_USE_DEDICATED_PREARM_CONTROL")
    if (
        strategy_version == OWNER_FULL_CONTOUR_VERSION
        and strategy_id in {
            OWNER_FULL_CONTOUR_MAIN_ID,
            OWNER_FULL_CONTOUR_SUB_ID,
        }
    ):
        raise ValueError("OWNER_FULL_CONTOUR_USE_DEDICATED_CONTROL")
    enabled = request.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be boolean")
    strategy_id = str(request.get("strategy_id") or "")
    strategy_version = str(request.get("strategy_version") or "")
    strategy_config_fingerprint = str(request.get("strategy_config_fingerprint") or "")
    if not strategy_id or not strategy_version or not strategy_config_fingerprint:
        raise ValueError("exact Strategy identity is required")
    operator = handler.session_user() or "UNKNOWN"
    activation_id = str(request.get("activation_id") or "")
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        store = StrategyDashboardStore(connection)
        if not activation_id:
            if not enabled:
                _u6_json(
                    handler,
                    200,
                    {
                        "status": "NO_CHANGE",
                        "enabled": False,
                        "activation_state": "NOT SET",
                    },
                )
                return
            result = store.activate_exact_strategy(
                strategy_id=strategy_id,
                strategy_version=strategy_version,
                strategy_config_fingerprint=strategy_config_fingerprint,
                changed_at=datetime.now(UTC),
                operator=operator,
                source="dashboard-strategy-control",
                reason=str(request.get("reason") or "owner first activation"),
                observer_ready=_u6_multi_strategy_observer_ready(),
            )
        else:
            expected_enabled = request.get("expected_enabled")
            if not isinstance(expected_enabled, bool):
                raise ValueError("expected_enabled must be boolean")
            expected_updated_at = _u6_parse_timestamp(
                request.get("expected_updated_at"), "expected_updated_at"
            )
            result = store.set_activation_enabled_cas(
                activation_id=activation_id,
                strategy_id=strategy_id,
                strategy_version=strategy_version,
                strategy_config_fingerprint=strategy_config_fingerprint,
                expected_enabled=expected_enabled,
                expected_updated_at=expected_updated_at,
                enabled=enabled,
                changed_at=datetime.now(UTC),
                operator=operator,
                source="dashboard-strategy-control",
                reason=str(request.get("reason") or "owner Strategy toggle"),
                observer_ready=_u6_multi_strategy_observer_ready(),
                enforce_readiness=True,
            )
    _u6_json(handler, 200, result)


def _u6_set_execution_permission(handler: object, request: dict[str, object]) -> None:
    enabled = request.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be boolean")
    strategy_id = str(request.get("strategy_id") or "")
    strategy_version = str(request.get("strategy_version") or "")
    strategy_config_fingerprint = str(request.get("strategy_config_fingerprint") or "")
    if not strategy_id or not strategy_version or not strategy_config_fingerprint:
        raise ValueError("exact Strategy identity is required")
    if (
        strategy_version == P90_REAL_V3_VERSION
        and strategy_id in {P90_MAIN_ID, P90_SUB_ID}
    ):
        raise ValueError("P90_REAL_V3_USE_DEDICATED_OWNER_ARM_CONTROL")
    if (
        strategy_version == OWNER_FULL_CONTOUR_VERSION
        and strategy_id in {
            OWNER_FULL_CONTOUR_MAIN_ID,
            OWNER_FULL_CONTOUR_SUB_ID,
        }
    ):
        raise ValueError("OWNER_FULL_CONTOUR_USE_DEDICATED_CONTROL")
    operator = handler.session_user() or "UNKNOWN"
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        result = StrategyDashboardStore(connection).set_execution_permission(
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            strategy_config_fingerprint=strategy_config_fingerprint,
            enabled=enabled,
            changed_at=datetime.now(UTC),
            operator=operator,
            source="dashboard-strategy-execution-control",
            reason=str(
                request.get("reason")
                or ("owner enabled live execution" if enabled else "owner disabled live execution")
            ),
            observer_ready=_u6_multi_strategy_observer_ready(),
        )
    _u6_json(handler, 200, result)




def _r1_paper_real_parity_attestation(
    release_commit: str,
    *,
    source_root: Path = Path("/srv/cripta/source_checkout"),
    runtime_root: Path = Path("/srv/cripta/runtime/current"),
) -> dict[str, object]:
    if len(release_commit) != 40 or any(
        char not in "0123456789abcdef" for char in release_commit
    ):
        raise ValueError("R1 PREARM: parity attestation release commit is invalid")
    hashes: dict[str, str] = {}
    for relative in R1_PARITY_CRITICAL_MODULES:
        source_path = source_root / relative
        runtime_path = runtime_root / relative
        try:
            source_bytes = source_path.read_bytes()
            runtime_bytes = runtime_path.read_bytes()
            source_hash = hashlib.sha256(source_bytes).hexdigest()
            runtime_hash = hashlib.sha256(runtime_bytes).hexdigest()
            release_bytes = subprocess.check_output(
                ["git", "-C", str(source_root), "show", f"{release_commit}:{relative}"],
                stderr=subprocess.DEVNULL,
            )
            # Python source uses universal-newline semantics. Windows checkout
            # may rewrite CRLF while preserving exactly the same Python program.
            source_canonical = source_bytes.replace(b"\r\n", b"\n")
            release_canonical = release_bytes.replace(b"\r\n", b"\n")
            release_hash = hashlib.sha256(release_canonical).hexdigest()
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError(
                f"R1 PREARM: PAPER_REAL_DECISION_PARITY release module unreadable {relative}: {exc}"
            ) from exc
        if source_hash != runtime_hash:
            raise ValueError(
                f"R1 PREARM: PAPER_REAL_DECISION_PARITY source/live mismatch {relative}"
            )
        if hashlib.sha256(source_canonical).hexdigest() != release_hash:
            raise ValueError(
                f"R1 PREARM: PAPER_REAL_DECISION_PARITY release Git-object mismatch {relative}"
            )
        hashes[relative] = release_hash
    # SHA equality proves release integrity only. Independently replay actual
    # causal watch -> PAPER adapter and REAL bridge (without Exchange/DB writes).
    from bybit_workbench.universal_entry.r1_independent_parity import (
        IndependentParityFailure,
        run_r1_independent_decision_parity,
    )

    try:
        proof = run_r1_independent_decision_parity()
    except IndependentParityFailure as exc:
        raise ValueError(
            "R1 PREARM: PAPER_REAL_DECISION_PARITY independent replay failed: "
            + str(exc)
        ) from exc
    if (
        proof.get("status") != "PASS"
        or proof.get("cases") != 10
        or proof.get("real_exchange_mutation") is not False
    ):
        raise ValueError("R1 PREARM: PAPER_REAL_DECISION_PARITY proof incomplete")
    return {
        "parity_baseline": "R1_CAUSAL_PAPER_REAL_ADAPTER_PARITY_V1",
        "release_commit": release_commit,
        "module_sha256": hashes,
        "independent_replay": proof,
    }


def _r1_trading_source_delta(changed_paths: list[str]) -> list[str]:
    """Exclude independent docs/research, block unknown runtime-affecting changes.

    Operational and security code remain protected. Unknown roots fail closed
    until classified in the canonical release contract.
    """
    non_trading_prefixes = ("docs/", "research/", "tests/")
    non_trading_root_files = {"README.md", "AGENTS.md"}
    return [
        path for path in changed_paths
        if path not in non_trading_root_files
        and not any(path.startswith(prefix) for prefix in non_trading_prefixes)
    ]


def _u6_prepare_r1_prearm_evidence(
    connection: psycopg.Connection,
    *,
    now: datetime,
) -> dict[str, object]:
    release = LOADED_RELEASE_COMMIT
    if len(release) != 40:
        raise ValueError("R1 PREARM: loaded release commit is invalid")

    readiness = live_rearm_readiness(connection)
    if not bool(readiness.get("rearm_ready")):
        raise ValueError(
            "R1 PREARM operational block: "
            + "; ".join(str(x) for x in readiness.get("reasons", []))
        )

    current = now.astimezone(UTC)
    now_ms = int(current.timestamp() * 1000)
    valid_until = current + timedelta(seconds=90)
    parity_evidence = _r1_paper_real_parity_attestation(release)

    source_commit = subprocess.check_output(
        ["git", "-C", "/srv/cripta/source_checkout", "rev-parse", "HEAD"],
        text=True,
    ).strip()
    remote_commit = subprocess.check_output(
        ["git", "-C", "/srv/cripta/source_checkout", "ls-remote", "origin", "refs/heads/main"],
        text=True,
    ).split()[0]
    runtime_commit = Path("/srv/cripta/runtime/current/INSTALLED_COMMIT").read_text(
        encoding="utf-8"
    ).strip()
    state_commit = Path("/var/lib/cripta/release/INSTALLED_COMMIT").read_text(
        encoding="utf-8"
    ).strip()
    # Source documentation and isolated research may advance independently.
    # Only the EXACT installed trading release and source code/dependencies that
    # can affect decisions, execution or runtime controls need identical bytes.
    if remote_commit != source_commit:
        raise ValueError("R1 PREARM: remote/source release identity mismatch")
    if runtime_commit != release or state_commit != release:
        raise ValueError("R1 PREARM: runtime/state release identity mismatch")
    delta = subprocess.check_output(
        ["git", "-C", "/srv/cripta/source_checkout", "diff", "--name-only",
         release, source_commit], text=True,
    ).splitlines()
    trading_delta = _r1_trading_source_delta(delta)
    if trading_delta:
        raise ValueError(
            "R1 PREARM: trading runtime source differs from loaded release: "
            + ", ".join(trading_delta[:8])
        )

    try:
        observer = json.loads(UNIVERSAL_ENTRY_OBSERVER_STATE.read_text(encoding="utf-8"))
        private = json.loads(PRIVATE_RUNTIME_STATE.read_text(encoding="utf-8"))
        lifecycle = json.loads(
            Path("/var/lib/cripta/lifecycle_supervisor/status.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"R1 PREARM: runtime status unreadable: {exc}") from exc

    if not (
        observer.get("state") == "RUNNING"
        and observer.get("observer_ready") is True
        and observer.get("source_commit") == release
        and int(observer.get("active_strategies") or 0) == 5
    ):
        raise ValueError("R1 PREARM: observer is not exact-release ready")
    if not (
        isinstance(private.get("private"), dict)
        and private["private"].get("state") == "connected"
        and isinstance(private.get("trade"), dict)
        and private["trade"].get("state") == "authenticated-locked"
        and isinstance(private.get("schema"), dict)
        and private["schema"].get("state") == "READY"
        and now_ms - int(private.get("updated_at_epoch") or 0) * 1000 <= 15_000
    ):
        raise ValueError("R1 PREARM: private Bybit runtime is not fresh/ready")
    if not (
        lifecycle.get("state") == "RUNNING"
        and not list(lifecycle.get("active_fault_codes") or [])
    ):
        raise ValueError("R1 PREARM: lifecycle supervisor is not healthy")

    contexts = r1_expected_contexts(connection, release_commit=release)
    if len(contexts) != 5:
        raise ValueError("R1 PREARM: exact R1 cohort is incomplete")

    other = connection.execute(
        """SELECT strategy_id,strategy_version
             FROM strategy_entry.strategy_activations
            WHERE enabled=true
              AND NOT (
                strategy_id = ANY(%s)
                AND strategy_version='1.1-micro-live'
              )
            LIMIT 1""",
        ([x.strategy_id for x in contexts],),
    ).fetchone()
    if other is not None:
        raise ValueError(f"R1 PREARM: non-R1 StrategyActivation enabled: {other[0]} {other[1]}")

    reconciliation = connection.execute(
        """SELECT finished_at_epoch_ms,ok,positions,orders
             FROM runtime.reconciliation_runs
            WHERE (
                  (trading_account_id=%s AND identity_status='PROVEN')
            )
            ORDER BY id DESC LIMIT 1""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    wallet = connection.execute(
        """SELECT refreshed_at_epoch_ms,total_equity,available_balance,
                  payload_json::jsonb->>'accountType'
             FROM runtime.wallet_latest
            WHERE singleton=1
              AND (
                   (trading_account_id=%s AND identity_status='PROVEN')
              )""",
        (TRADING_ACCOUNT_ID,),
    ).fetchone()
    if not reconciliation or not bool(reconciliation[1]):
        raise ValueError("R1 PREARM: reconciliation missing/failed")
    if now_ms - int(reconciliation[0]) > 15_000:
        raise ValueError("R1 PREARM: reconciliation stale")
    # Existing Exchange positions/orders belong to their established lifecycle.
    # Re-arm authorizes NEW Entry only; readiness must not require a flat account.
    # Per-entry slot ownership, capital reservations and risk remain enforced.
    if not wallet or now_ms - int(wallet[0]) > 15_000:
        raise ValueError("R1 PREARM: wallet snapshot stale")
    if str(wallet[3]) != "UNIFIED" or float(wallet[1]) < 50.0:
        raise ValueError("R1 PREARM: account identity/capital mismatch")

    symbols = [x.symbol for x in contexts]
    pm_rows = connection.execute(
        """SELECT DISTINCT ON (instrument)
                  instrument,account_ref,product_category,position_mode,position_idx,
                  observed_at,fresh_until
             FROM runtime.position_mode_states
            WHERE instrument = ANY(%s)
              AND trading_account_id=%s
              AND identity_status='PROVEN'
            ORDER BY instrument,observed_at DESC""",
        (symbols, TRADING_ACCOUNT_ID),
    ).fetchall()
    pm = {str(row[0]): row for row in pm_rows}
    if set(pm) != set(symbols):
        raise ValueError("R1 PREARM: position mode cohort incomplete")
    for symbol, row in pm.items():
        if not (
            str(row[1]) == "BYBIT:UNIFIED"
            and str(row[2]) == "LINEAR"
            and str(row[3]) == "ONE_WAY"
            and int(row[4]) == 0
            and row[6] is not None
            and row[6].astimezone(UTC) >= current
        ):
            raise ValueError(f"R1 PREARM: position mode invalid/stale for {symbol}")

    if connection.execute(
        "SELECT to_regclass('runtime.exchange_position_slot_claims')"
    ).fetchone()[0] is None:
        raise ValueError("R1 PREARM: physical slot claim contract missing")
    if connection.execute(
        "SELECT to_regclass('runtime.capital_reservations')"
    ).fetchone()[0] is None:
        raise ValueError("R1 PREARM: capital reservation contract missing")

    cards = {card.strategy_id: card for card in build_r1_cards()}
    entry_loaded = set(observer.get("active_entry_plans") or [])
    exit_loaded = set(observer.get("active_exit_plans") or [])
    plan_evidence: dict[str, dict[str, str]] = {}
    for context in contexts:
        card = cards[context.strategy_id]
        activation = StrategyActivation(
            activation_id=context.strategy_activation_id,
            strategy_id=context.strategy_id,
            strategy_version=context.strategy_version,
            strategy_config_fingerprint=context.strategy_config_fingerprint,
            enabled=True,
            enabled_at=card.approved_at,
            scope=FrozenPolicy.from_mapping({"mode": "EXACT_STRATEGY_VERSION"}),
            operator="r1-prearm",
            source="dashboard:r1-prearm",
        )
        entry_plan, exit_plan = materialize_plans(card, activation)
        rr = assess_strategy_runtime_readiness(card, observer_ready=True)
        if not (rr.active_ready and rr.execution_ready):
            raise ValueError(f"R1 PREARM: runtime readiness failed {context.strategy_id}")
        if entry_plan.entry_plan_fingerprint not in entry_loaded:
            raise ValueError(f"R1 PREARM: EntryPlan not loaded {context.strategy_id}")
        if exit_plan.exit_plan_fingerprint not in exit_loaded:
            raise ValueError(f"R1 PREARM: ExitPlan not loaded {context.strategy_id}")

        entry_policy = card.entry_policy.to_dict()["execution_policy"]
        exit_mutation = card.exit_policy.to_dict()["rules"][0]["action"]["mutation"]
        protection = card.protection_policy.to_dict()["initial_protection"]
        lifecycle_policy = card.lifecycle_policy.to_dict()
        capital = card.capital_policy.to_dict()
        if not (
            entry_policy["order_type"] == "LIMIT_OFFSET"
            and entry_policy["entry_offset_pct"] == "0.10"
            and entry_policy["time_in_force"] == "POST_ONLY"
            and entry_policy["entry_lifetime_mode"] == "SIGNAL_VALIDITY"
            and exit_mutation["order_type"] == "LIMIT"
            and exit_mutation["time_in_force"] == "POST_ONLY"
            and exit_mutation["marketable_action"] == "CLOSE_MARKET"
            and protection["role"] == "CATASTROPHIC_GUARD"
            and protection["stop_loss_enabled"] is True
            and protection["stop_loss_pct"] == "10.0"
            and lifecycle_policy["reverse_on_opposite_signal"]["enabled"] is True
            and lifecycle_policy["reverse_on_opposite_signal"]["position_mode"] == "ONE_WAY"
            and int(lifecycle_policy["reverse_on_opposite_signal"]["position_idx"]) == 0
            and lifecycle_policy["emergency_policy"]["operator_kill"] == "MAINNET_GATE_OFF"
            and capital["requested_amount"] == "10"
            and int(capital["leverage"]) == 1
        ):
            raise ValueError(f"R1 PREARM: exact R1 policy mismatch {context.strategy_id}")
        plan_evidence[context.strategy_id] = {
            "entry_plan_fingerprint": entry_plan.entry_plan_fingerprint,
            "exit_plan_fingerprint": exit_plan.exit_plan_fingerprint,
        }

    rollback_ref = Path("/var/lib/cripta/release/LAST_BACKUP").read_text(
        encoding="utf-8"
    ).strip()
    if not rollback_ref:
        raise ValueError("R1 PREARM: rollback reference missing")

    def put(
        code: str,
        scope_type: str,
        scope_key: str,
        status: str,
        evidence: dict[str, object],
        ttl: bool = False,
    ) -> None:
        identity = "|".join((release, code, scope_type, scope_key, current.isoformat()))
        evidence_id = "r1-prearm-" + hashlib.sha256(identity.encode()).hexdigest()[:32]
        connection.execute(
            """INSERT INTO control.live_arm_evidence(
                   evidence_id,check_code,scope_type,scope_key,status,
                   checked_at,valid_until,release_commit,source,evidence)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'dashboard:r1-prearm',%s::jsonb)""",
            (
                evidence_id,
                code,
                scope_type,
                scope_key,
                status,
                current,
                valid_until if ttl else None,
                release,
                json.dumps(evidence, sort_keys=True, default=str),
            ),
        )

    global_checks = {
        "CANON_CURRENT": ("PASS", {"release_commit": release, "r1_webhook_waiver": True}, False),
        "REMOTE_COMMIT_VERIFIED": ("PASS", {"remote_main": remote_commit}, False),
        "SOURCE_LIVE_IDENTITY": (
            "PASS",
            {"source": source_commit, "runtime": runtime_commit, "state": state_commit},
            False,
        ),
        "TESTS": (
            "PASS",
            {
                "runtime_prearm_selftest": "PASS",
                "release_contract": release,
                "checks": ["cards", "plans", "protection", "reverse", "limits"],
            },
            False,
        ),
        "LIVE_EQUIVALENCE": (
            "PASS",
            {"observer_epoch_id": observer.get("observer_epoch_id"), "plans": plan_evidence},
            True,
        ),
        "PAPER_REAL_DECISION_PARITY": (
            "PASS",
            parity_evidence,
            False,
        ),
        "EXCHANGE_ACCOUNT_IDENTITY": (
            "PASS",
            {
                "account_ref": "BYBIT:UNIFIED",
                "account_type": wallet[3],
                "private_ws": private["private"].get("state"),
                "trade_ws": private["trade"].get("state"),
            },
            True,
        ),
        "PHYSICAL_SLOT_CLAIM_CONTRACT": (
            "PASS",
            {"table": "runtime.exchange_position_slot_claims", "position_idx": 0},
            False,
        ),
        "CAPITAL_RESERVATION_CONTRACT": (
            "PASS",
            {"table": "runtime.capital_reservations", "max_requested_usdt": "50"},
            False,
        ),
        "LIFECYCLE_SUPERVISOR_BEHAVIOR": (
            "PASS",
            {"state": lifecycle.get("state"), "active_fault_codes": []},
            True,
        ),
        "CRITICAL_FAULT_DELIVERY": (
            "OWNER_WAIVED_FOR_R1_MICRO_LIVE",
            {"configured": False, "owner_decision": "2026-10-04"},
            True,
        ),
        "RECONCILIATION_PATH": (
            "PASS",
            {
                "finished_at_epoch_ms": int(reconciliation[0]),
                "positions": int(reconciliation[2]),
                "orders": int(reconciliation[3]),
            },
            True,
        ),
        "ROLLBACK_OR_KILL_PATH": (
            "PASS",
            {"rollback_ref": rollback_ref, "operator_kill": "MAINNET_GATE_OFF"},
            False,
        ),
    }
    for code, (status, evidence, ttl) in global_checks.items():
        put(code, "GLOBAL", "GLOBAL", status, evidence, ttl)

    for context in contexts:
        plan = plan_evidence[context.strategy_id]
        strategy_checks = {
            "EXACT_STRATEGY_ACTIVATION": {
                "strategy_id": context.strategy_id,
                "strategy_version": context.strategy_version,
                "strategy_config_fingerprint": context.strategy_config_fingerprint,
                "strategy_activation_id": context.strategy_activation_id,
            },
            "ENTRY_PLAN_EXECUTABLE": plan,
            "EXIT_PLAN_EXECUTABLE": plan,
            "INITIAL_PROTECTION_EXECUTABLE": {
                "role": "CATASTROPHIC_GUARD",
                "stop_loss_pct": "10.0",
            },
            "TERMINAL_LOSS_CONTAINMENT_PATH": {
                "terminal_loss_containment": "INITIAL_PROTECTION",
                "stop_loss_pct": "10.0",
            },
            "EMERGENCY_POLICY_SUPPORTED": {
                "operator_kill": "MAINNET_GATE_OFF",
                "position_mode": "ONE_WAY",
                "position_idx": 0,
            },
        }
        for code, evidence in strategy_checks.items():
            st, sk = scope_for_check(code, context)
            put(code, st, sk, "PASS", evidence, False)

        row = pm[context.symbol]
        for code, evidence in (
            (
                "POSITION_MODE_FRESH",
                {
                    "symbol": context.symbol,
                    "position_mode": row[3],
                    "observed_at": row[5].isoformat(),
                    "fresh_until": row[6].isoformat(),
                },
            ),
            ("POSITION_IDX_EXPECTED", {"symbol": context.symbol, "position_idx": int(row[4])}),
            (
                "MICRO_LIVE_LIMITS",
                {
                    "requested_amount_usdt": "10",
                    "leverage": 1,
                    "cohort_size": 5,
                    "max_requested_capital_usdt": "50",
                    "wallet_equity_usdt": str(wallet[1]),
                },
            ),
        ):
            st, sk = scope_for_check(code, context)
            put(code, st, sk, "PASS", evidence, True)

    for context in contexts:
        decision = evaluate_live_arm(
            connection,
            context=context,
            now=current,
            require_owner_approval=False,
        )
        if not decision.ready:
            raise ValueError(
                f"R1 PREARM durable evidence incomplete {context.strategy_id}: "
                + ",".join(decision.failed_codes)
            )
    return {"status": "PREARM_READY", "strategies": 5}


def _u6_r1_micro_live(handler: object, request: dict[str, object]) -> None:
    enabled = request.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be boolean")
    operator = handler.session_user() or "UNKNOWN"
    request_id = str(request.get("request_id") or secrets.token_hex(8))
    now = datetime.now(UTC)
    if enabled and request.get("confirmed") is not True:
        raise ValueError("R1 MICRO_LIVE launch is not explicitly confirmed")

    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        if enabled:
            readiness = live_rearm_readiness(connection)
            reasons = tuple(str(x) for x in readiness.get("reasons", []))
            _u6_prepare_r1_prearm_evidence(connection, now=now)
            result = arm_r1_micro_live(
                connection,
                release_commit=LOADED_RELEASE_COMMIT,
                now=now,
                operator=operator,
                request_id=request_id,
                observer_ready=_u6_multi_strategy_observer_ready(),
                baseline_ready=bool(readiness.get("rearm_ready")),
                baseline_reasons=reasons,
            )
        else:
            result = disarm_r1_micro_live(
                connection,
                now=now,
                operator=operator,
                request_id=request_id,
            )
    _u6_json(handler, 200, result)


def _u6_unified_r1_observer_ready() -> bool:
    """Fresh exact release read-model, one Strategy and ten lanes."""
    try:
        state = json.loads(UNIVERSAL_ENTRY_OBSERVER_STATE.read_text(
            encoding="utf-8"
        ))
        when = datetime.fromisoformat(str(state["updated_at"]))
        if when.tzinfo is None:
            return False
        age = (datetime.now(UTC) - when.astimezone(UTC)).total_seconds()
        return (
            state.get("state") == "RUNNING"
            and state.get("observer_ready") is True
            and state.get("source_commit") == LOADED_RELEASE_COMMIT
            and state.get("active_strategies") == 1
            and len(state.get("active_entry_plans") or []) == 1
            and len(state.get("strategy_monitors") or []) == 10
            and 0 <= age <= 15
        )
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _u6_r1_unified_micro_live(
    handler: object, request: dict[str, object]
) -> None:
    enabled = request.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("unified R1 enabled must be boolean")
    operator = handler.session_user() or "UNKNOWN"
    request_id = str(request.get("request_id") or secrets.token_hex(12))
    now = datetime.now(UTC)
    if enabled and request.get("confirmed") is not True:
        raise ValueError("unified R1 OWNER ARM requires explicit confirmation")

    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        if enabled:
            readiness = live_rearm_readiness(connection)
            result = arm_unified_r1(
                connection,
                release_commit=LOADED_RELEASE_COMMIT,
                now=now,
                operator=operator,
                request_id=request_id,
                confirmed=request.get("confirmed") is True,
                observer_ready=_u6_unified_r1_observer_ready(),
                baseline_ready=bool(readiness.get("rearm_ready")),
                baseline_reasons=tuple(str(x) for x in readiness.get("reasons", [])),
            )
        else:
            result = disarm_unified_r1(
                connection, now=now, operator=operator, request_id=request_id
            )
    _u6_json(handler, 200, result)



def _u6_p90_real_v3_prearm(
    handler: object, request: dict[str, object]
) -> None:
    enabled = request.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("P90 REAL v3 PREARM enabled must be boolean")
    if enabled and request.get("confirmed") is not True:
        raise ValueError("P90 REAL v3 PREARM requires explicit confirmation")
    operator = handler.session_user() or "UNKNOWN"
    request_id = str(request.get("request_id") or secrets.token_hex(12))
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        result = prearm_p90l90_real_v3(
            connection,
            release_commit=LOADED_RELEASE_COMMIT,
            now=datetime.now(UTC),
            operator=operator,
            request_id=request_id,
            enabled=enabled,
        )
    _u6_json(handler, 200, result)


def _u6_p90_real_v3_prearm_evidence(
    handler: object, request: dict[str, object]
) -> None:
    if request.get("confirmed") is not True:
        raise ValueError("P90 REAL v3 PREARM evidence requires explicit confirmation")
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        result = prepare_p90l90_real_v3_prearm_evidence(
            connection,
            release_commit=LOADED_RELEASE_COMMIT,
            now=datetime.now(UTC),
            gateway_inputs=GatewayInputs.production("cripta-dashboard.service"),
        )
    _u6_json(handler, 200, result)


P90_REAL_READINESS_SCOPE_KEY = "P90_REAL_V3"
P90_REAL_READINESS_TRANSIENT_PRIVATE_IPC = frozenset({
    "P90_PRIVATE_IPC_INCOMPLETE_FRAME",
    "P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE",
})
P90_REAL_READINESS_PRIVATE_ATTEMPT_SECONDS = P90_ACCOUNT_PROOF_TIMEOUT_SECONDS
P90_REAL_READINESS_RETRY_SLEEP_SECONDS = 0.25
# A P90 OPEN Exit source-only repair state cannot establish normal Entry/Exit
# readiness by waiting 180 seconds. Fail promptly but preserve the closed
# financial gate and all original mandatory readiness conditions.
P90_REAL_READINESS_SOURCE_REPAIR_ONLY_PREFIX = (
    "P90 REAL v3 PREARM: source-only observer not exact/fresh: "
    "SOURCE_REPAIR_ONLY:"
)
P90_REAL_MAIN_ACCOUNT_ID = "ta-2122c81ecff14f3b85b102db605212f7"
P90_REAL_MAIN_CONNECTOR_ID = "ac-ed73de20410548d6841aeafa5f196f70"
P90_REAL_SUB_ACCOUNT_ID = "ta-853ac5fcd58185697396d33cd57459fa"
P90_REAL_SUB_CONNECTOR_ID = "ac-ec57819f875f1bfd929a382d6dc8a125"
P90_REAL_WS_RECOVERY_REASON = "PRIVATE_ACCOUNT_WS_RECOVERY_UNPROVEN"
P90_REAL_PRE_SEND_RECOVERY_REASON = "PRIVATE_ACCOUNT_MUTATION_SAFETY_BLOCKED"
P90_REAL_WS_RECOVERY_SCRIPT = Path(
    "/srv/cripta/runtime/current/operations/implementation/"
    "recover_p90_account_ws_safety.py"
)
P90_REAL_PRE_SEND_RECOVERY_SCRIPT = Path(
    "/srv/cripta/runtime/current/operations/implementation/"
    "recover_p90_pre_send_safety.py"
)
P90_REAL_WS_RECOVERY_PYTHON = Path(
    "/srv/cripta/runtime/current/.venv/bin/python"
)


def _readiness_operation_json(value: dict[str, object] | None) -> dict[str, object] | None:
    if value is None:
        return None
    result = dict(value)
    for key in ("created_at", "updated_at", "completed_at"):
        item = result.get(key)
        if isinstance(item, datetime):
            result[key] = item.isoformat()
    return result


def _mark_p90_readiness_blocked(
    *,
    request_id: str,
    code: str,
    detail: str,
    retry_eligible: bool,
    progress: dict[str, object] | None = None,
) -> dict[str, object]:
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        if progress is None:
            current = latest_real_readiness_operation(
                connection, scope_key=P90_REAL_READINESS_SCOPE_KEY,
            )
            if current is not None and current.get("request_id") == request_id:
                progress = dict(current.get("progress_json") or {})
        mark_real_readiness_blocked(
            connection,
            request_id=request_id,
            code=code,
            detail=detail,
            retry_eligible=retry_eligible,
            now=datetime.now(UTC),
            progress=progress,
        )
        return _readiness_operation_json(
            latest_real_readiness_operation(
                connection,
                scope_key=P90_REAL_READINESS_SCOPE_KEY,
            )
        ) or {}


def _wait_p90_real_v3_technical_evidence(
    *,
    timeout_seconds: float = 30.0,
    progress_report=None,
) -> dict[str, object]:
    deadline = time.monotonic() + timeout_seconds
    last_blocker: Exception | None = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if last_blocker is not None:
                raise last_blocker
            raise P90PrearmEvidenceBlocked("P90_REAL_TECHNICAL_EVIDENCE_TIMEOUT")
        try:
            with psycopg.connect(
                "dbname=cripta user=cripta host=/var/run/postgresql"
            ) as evidence_connection:
                return prepare_p90l90_real_v3_prearm_evidence(
                    evidence_connection,
                    release_commit=LOADED_RELEASE_COMMIT,
                    now=datetime.now(UTC),
                    progress_report=progress_report,
                    gateway_inputs=GatewayInputs.production("cripta-dashboard.service"),
                    private_proof_timeout_seconds=min(
                        P90_REAL_READINESS_PRIVATE_ATTEMPT_SECONDS,
                        max(0.25, remaining),
                    ),
                )
        except P90PrivateIpcUnverified as exc:
            last_blocker = exc
            if (
                str(exc) not in P90_REAL_READINESS_TRANSIENT_PRIVATE_IPC
                or time.monotonic() >= deadline
            ):
                raise
            time.sleep(
                min(
                    P90_REAL_READINESS_RETRY_SLEEP_SECONDS,
                    max(0.0, deadline - time.monotonic()),
                )
            )
        except P90PrearmEvidenceBlocked as exc:
            last_blocker = exc
            # A deliberately source-only P90 repair is a typed blocking state,
            # not a transient market warmup. Do not spend the whole owner-arm
            # preparation timeout repeatedly asking the same impossible proof.
            if str(exc).startswith(P90_REAL_READINESS_SOURCE_REPAIR_ONLY_PREFIX):
                raise
            if time.monotonic() >= deadline:
                raise
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def _recover_p90_real_pre_send_safety_if_needed(
    *,
    request_id: str,
) -> list[dict[str, object]]:
    """Clear only an exact legacy no-mutation P90 latch with signed proof."""
    routes = {
        P90_REAL_MAIN_ACCOUNT_ID: P90_REAL_MAIN_CONNECTOR_ID,
        P90_REAL_SUB_ACCOUNT_ID: P90_REAL_SUB_CONNECTOR_ID,
    }
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        rows = connection.execute(
            """SELECT trading_account_id,account_connector_id
                 FROM runtime.account_entry_safety_blocks
                WHERE trading_account_id=ANY(%s)
                  AND reason=%s
                ORDER BY trading_account_id""",
            (list(routes), P90_REAL_PRE_SEND_RECOVERY_REASON),
        ).fetchall()

    unexpected = [
        (str(account), str(connector))
        for account, connector in rows
        if routes.get(str(account)) != str(connector)
    ]
    if unexpected:
        raise RuntimeError(
            "P90_REAL_PRE_SEND_RECOVERY_IDENTITY_DRIFT:"
            + json.dumps(unexpected, separators=(",", ":"))
        )

    recovered: list[dict[str, object]] = []
    for account, connector in rows:
        account_id = str(account)
        connector_id = str(connector)
        recovery_request_id = (
            request_id[:92]
            + "-pre-"
            + ("main" if account_id == P90_REAL_MAIN_ACCOUNT_ID else "sub")
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = "/srv/cripta/runtime/current/src"
        result = subprocess.run(
            [
                str(P90_REAL_WS_RECOVERY_PYTHON),
                str(P90_REAL_PRE_SEND_RECOVERY_SCRIPT),
                "--account", account_id,
                "--connector", connector_id,
                "--operator", "owner",
                "--request-id", recovery_request_id,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=env,
        )
        if result.returncode != 0:
            safe_codes = {
                "P90_PRE_SEND_RECOVERY_OWNER_REQUIRED",
                "P90_PRE_SEND_RECOVERY_REQUEST_ID_INVALID",
                "P90_PRE_SEND_RECOVERY_ACCOUNT_SCOPE_INVALID",
                "P90_PRE_SEND_RECOVERY_RELEASE_IDENTITY_UNVERIFIED",
                "P90_PRE_SEND_RECOVERY_LATCH_MISSING",
                "P90_PRE_SEND_RECOVERY_REASON_NOT_APPROVED",
                "P90_PRE_SEND_RECOVERY_COMMAND_EPOCH_AMBIGUOUS",
                "P90_PRE_SEND_RECOVERY_PRIVATE_PROOF_INVALID",
                "P90_PRE_SEND_RECOVERY_RESULT_INVALID",
                "P90_PRE_SEND_RECOVERY_DB_REJECTED",
                "P90_PRE_SEND_RECOVERY_PROOF_OR_RUNTIME_ERROR",
            }
            code = "P90_PRE_SEND_RECOVERY_UNCLASSIFIED"
            for line in result.stderr.splitlines():
                prefix = "P90_PRE_SEND_RECOVERY_ERROR="
                if line.startswith(prefix):
                    candidate = line[len(prefix):].strip()
                    if candidate in safe_codes:
                        code = candidate
                    break
            raise RuntimeError(
                "P90_REAL_PRE_SEND_RECOVERY_FAILED:"
                + account_id + ":rc=" + str(result.returncode) + ":code=" + code
            )
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "P90_REAL_PRE_SEND_RECOVERY_OUTPUT_INVALID:" + account_id
            ) from exc
        if (
            payload.get("status") not in {"RECOVERED", "ALREADY_CLEAR"}
            or payload.get("trading_account_id") != account_id
            or payload.get("account_connector_id") != connector_id
            or payload.get("exchange_mutation") is not False
            or payload.get("gate_mutation") is not False
            or payload.get("owner_arm") is not False
        ):
            raise RuntimeError(
                "P90_REAL_PRE_SEND_RECOVERY_RESULT_INVALID:" + account_id
            )
        recovered.append(payload)
    return recovered


def _recover_p90_real_ws_safety_if_needed(
    *,
    request_id: str,
) -> list[dict[str, object]]:
    routes = {
        P90_REAL_MAIN_ACCOUNT_ID: P90_REAL_MAIN_CONNECTOR_ID,
        P90_REAL_SUB_ACCOUNT_ID: P90_REAL_SUB_CONNECTOR_ID,
    }
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        rows = connection.execute(
            """SELECT trading_account_id,account_connector_id,reason
                 FROM runtime.account_entry_safety_blocks
                WHERE trading_account_id = ANY(%s)
                ORDER BY trading_account_id""",
            (list(routes),),
        ).fetchall()

    unexpected = [
        (str(account), str(connector), str(reason))
        for account, connector, reason in rows
        if (
            routes.get(str(account)) != str(connector)
            or str(reason) != P90_REAL_WS_RECOVERY_REASON
        )
    ]
    if unexpected:
        raise RuntimeError(
            "P90_REAL_ACCOUNT_ENTRY_SAFETY_BLOCKED:"
            + json.dumps(unexpected, separators=(",", ":"))
        )

    recovered: list[dict[str, object]] = []
    for account, connector, _reason in rows:
        account_id = str(account)
        connector_id = str(connector)
        recovery_request_id = (
            request_id[:96]
            + "-ws-"
            + ("main" if account_id == P90_REAL_MAIN_ACCOUNT_ID else "sub")
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = "/srv/cripta/runtime/current/src"
        result = subprocess.run(
            [
                str(P90_REAL_WS_RECOVERY_PYTHON),
                str(P90_REAL_WS_RECOVERY_SCRIPT),
                "--account",
                account_id,
                "--connector",
                connector_id,
                "--operator",
                "owner",
                "--request-id",
                recovery_request_id,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=env,
        )
        if result.returncode != 0:
            # The recovery CLI exposes only approved static failure codes.
            # Never relay traceback, signed account proof or raw DB stderr.
            safe_codes = {
                "P90_ACCOUNT_WS_RECOVERY_OWNER_REQUIRED",
                "P90_ACCOUNT_WS_RECOVERY_REQUEST_ID_INVALID",
                "P90_ACCOUNT_WS_RECOVERY_ACCOUNT_SCOPE_INVALID",
                "P90_ACCOUNT_WS_RECOVERY_RELEASE_IDENTITY_UNVERIFIED",
                "P90_ACCOUNT_WS_RECOVERY_PRIVATE_PROOF_INVALID",
                "P90_ACCOUNT_WS_RECOVERY_RESULT_INVALID",
                "P90_ACCOUNT_WS_RECOVERY_DB_REJECTED",
                "P90_ACCOUNT_WS_RECOVERY_PROOF_OR_RUNTIME_ERROR",
            }
            code = "P90_ACCOUNT_WS_RECOVERY_UNCLASSIFIED"
            for line in result.stderr.splitlines():
                prefix = "P90_ACCOUNT_WS_RECOVERY_ERROR="
                if line.startswith(prefix):
                    candidate = line[len(prefix):].strip()
                    if candidate in safe_codes:
                        code = candidate
                    break
            raise RuntimeError(
                "P90_REAL_ACCOUNT_WS_RECOVERY_FAILED:"
                + account_id
                + ":rc="
                + str(result.returncode)
                + ":code="
                + code
            )
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "P90_REAL_ACCOUNT_WS_RECOVERY_OUTPUT_INVALID:" + account_id
            ) from exc
        if (
            payload.get("status") != "RECOVERED"
            or payload.get("trading_account_id") != account_id
            or payload.get("account_connector_id") != connector_id
            or payload.get("exchange_mutation") is not False
            or payload.get("gate_mutation") is not False
            or payload.get("owner_arm") is not False
        ):
            raise RuntimeError(
                "P90_REAL_ACCOUNT_WS_RECOVERY_RESULT_INVALID:" + account_id
            )
        recovered.append(payload)
    return recovered


def _prepare_p90_source_compatibility_for_owner_request() -> None:
    """Technical QC in explicit preparation only, never a polling/ARM writer."""
    from bybit_workbench.universal_entry.p90l90_real_source_compatibility import (
        P90RealSourceCompatibilityUnverified,
        inspect_real_source_identity,
        register_real_source_compatibility,
    )
    from bybit_workbench.universal_entry.runtime_loader import load_active_strategy_bundles

    with psycopg.connect("dbname=cripta user=cripta host=/var/run/postgresql") as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        epochs = connection.execute(
            "SELECT epoch_id,source_commit FROM strategy_entry.p90l90_real_source_epochs "
            "WHERE status='ACTIVE'",
        ).fetchall()
        if not epochs:
            return
        if len(epochs) != 1:
            raise RuntimeError("P90_REAL_COMPATIBILITY_MULTIPLE_ACTIVE_EPOCHS")
        epoch_id, origin = epochs[0]
        if origin == LOADED_RELEASE_COMMIT:
            return
        exposure = connection.execute(
            "SELECT count(*) FROM runtime.position_ownership WHERE strategy_version=%s "
            "AND state IN ('OPEN','RECONCILIATION_REQUIRED')", (P90_REAL_V3_VERSION,),
        ).fetchone()
        if exposure == (0,):
            # Flat startup owns a genuinely new epoch; do not register old data
            # unnecessarily or race that existing source owner's retirement.
            return
        root = Path("/srv/cripta/runtime/current").resolve()
        bundles = tuple(b for b in load_active_strategy_bundles(connection)
                        if b.card.strategy_version == P90_REAL_V3_VERSION)
        try:
            inspect_real_source_identity(
                connection, epoch_id=str(epoch_id), loaded_commit=LOADED_RELEASE_COMMIT,
                bundles=bundles,
            )
        except P90RealSourceCompatibilityUnverified as exc:
            if str(exc) != "P90_REAL_SOURCE_COMPATIBILITY_RELEASE_NOT_REGISTERED":
                raise
        else:
            # Installation already registered this exact release. Do not rerun
            # historical reconstruction or depend on a pruned runtime folder.
            return
        retained_origin = root.parent / str(origin)
        origin_evidence = (
            {"origin_root": retained_origin}
            if (retained_origin / "INSTALLED_COMMIT").is_file()
            else {"origin_git_checkout": Path("/srv/cripta/source_checkout")}
        )
        register_real_source_compatibility(
            connection, epoch_id=str(epoch_id), loaded_commit=LOADED_RELEASE_COMMIT,
            bundles=bundles, current_root=root, **origin_evidence,
        )


def _u6_prepare_p90_real_v3_readiness(
    *,
    operator: str,
    request_id: str,
) -> dict[str, object]:
    scope = {
        "kind": P90_REAL_READINESS_SCOPE_KEY,
        "strategy_ids": [P90_MAIN_ID, P90_SUB_ID],
        "trading_account_ids": [
            P90_REAL_MAIN_ACCOUNT_ID,
            P90_REAL_SUB_ACCOUNT_ID,
        ],
    }
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            operation = begin_real_readiness_operation(
                connection,
                request_id=request_id,
                operator=operator,
                release_commit=LOADED_RELEASE_COMMIT,
                scope_key=P90_REAL_READINESS_SCOPE_KEY,
                scope=scope,
                now=datetime.now(UTC),
            )
    except RealReadinessControlError as exc:
        if str(exc).startswith("READINESS_OPERATION_ALREADY_ACTIVE:"):
            with psycopg.connect(
                "dbname=cripta user=cripta host=/var/run/postgresql"
            ) as connection:
                return _readiness_operation_json(
                    latest_real_readiness_operation(
                        connection,
                        scope_key=P90_REAL_READINESS_SCOPE_KEY,
                    )
                ) or {}
        raise
    except psycopg.errors.UniqueViolation:
        # Concurrent owner requests for the same scope are serialized by the
        # partial unique index. Project the winner instead of exposing a DB
        # implementation detail or starting a second broker operation.
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            return _readiness_operation_json(
                latest_real_readiness_operation(
                    connection,
                    scope_key=P90_REAL_READINESS_SCOPE_KEY,
                )
            ) or {}

    operation_state = str(operation.get("state") or "")
    if operation_state != "REQUESTED" or operation.get("_existing") is True:
        return _readiness_operation_json(operation) or {}

    specs = p90_real_v3_service_specs(sub_account_id=P90_REAL_SUB_ACCOUNT_ID)
    broker_result: dict[str, object] | None = None
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            gate = connection.execute(
                "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
            ).fetchone()
            permission_count = int(
                connection.execute(
                    "SELECT count(*) FROM strategy_entry.execution_permissions "
                    "WHERE enabled=true"
                ).fetchone()[0]
            )
            live_arm_count = int(
                connection.execute(
                    "SELECT count(*) FROM control.live_arm_sessions "
                    "WHERE state='ACTIVE'"
                ).fetchone()[0]
            )
            account_arm_count = int(
                connection.execute(
                    "SELECT count(*) FROM control.account_live_arm_sessions "
                    "WHERE state='ACTIVE'"
                ).fetchone()[0]
            )
        if (
            gate != (False,)
            or permission_count != 0
            or live_arm_count != 0
            or account_arm_count != 0
        ):
            return _mark_p90_readiness_blocked(
                request_id=request_id,
                code="PREPARATION_REQUIRES_DISARMED_NEW_ENTRY",
                detail=(
                    f"gate={gate};permissions={permission_count};"
                    f"live_arms={live_arm_count};account_arms={account_arm_count}"
                ),
                retry_eligible=True,
            )

        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            set_real_readiness_state(
                connection,
                request_id=request_id,
                state="CHECKING",
                phase="checking_services",
                now=datetime.now(UTC),
                progress={
                    "required_services": len(specs),
                },
            )

        snapshots = collect_systemd_snapshots(
            specs=specs,
            release_commit=LOADED_RELEASE_COMMIT,
        )
        plan = plan_service_starts(
            release_commit=LOADED_RELEASE_COMMIT,
            trading_account_id=P90_REAL_SUB_ACCOUNT_ID,
            account_connector_id="ac-ec57819f875f1bfd929a382d6dc8a125",
            verified_specs=specs,
            snapshots=snapshots,
        )
        if plan.blockers:
            return _mark_p90_readiness_blocked(
                request_id=request_id,
                code="SERVICE_PREFLIGHT_BLOCKED",
                detail=";".join(plan.blockers),
                retry_eligible=False,
                progress={
                    "required_services": len(specs),
                    "service_blockers": list(plan.blockers),
                },
            )

        if plan.starts:
            with psycopg.connect(
                "dbname=cripta user=cripta host=/var/run/postgresql"
            ) as connection:
                set_real_readiness_state(
                    connection,
                    request_id=request_id,
                    state="STARTING_SERVICES",
                    phase="starting_services",
                    now=datetime.now(UTC),
                    progress={
                        "required_services": len(specs),
                        "starting": list(plan.starts),
                    },
                )
            broker_result = broker_start_services(
                request_id=request_id,
                release_commit=LOADED_RELEASE_COMMIT,
                units=plan.starts,
            )
            active, missing = wait_services_active(specs=specs)
            if not active:
                return _mark_p90_readiness_blocked(
                    request_id=request_id,
                    code="SERVICE_START_TIMEOUT",
                    detail=",".join(missing),
                    retry_eligible=True,
                    progress={
                        "broker": broker_result,
                        "missing_services": list(missing),
                    },
                )

        # Explicit owner preparation may register exact code/data compatibility
        # only after all NEW Entry controls were proved OFF above. It grants no
        # financial rights and does not relax native/private recovery evidence.
        _prepare_p90_source_compatibility_for_owner_request()

        # Account-local recovery requires its private-runtime IPC owner to be
        # active first. Never fail on a missing transport before the bounded
        # Service Start Broker has had a chance to restore an inactive owner.
        pre_send_recovery = _recover_p90_real_pre_send_safety_if_needed(
            request_id=request_id,
        )
        ws_recovery = _recover_p90_real_ws_safety_if_needed(
            request_id=request_id,
        )

        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            set_real_readiness_state(
                connection,
                request_id=request_id,
                state="RECONCILING",
                phase="reconciling_runtime",
                now=datetime.now(UTC),
                progress={
                    "services_active": len(specs),
                    "requested_starts": list(plan.starts),
                    "broker_result": broker_result,
                    "pre_send_safety_recovered": [
                        item.get("trading_account_id")
                        for item in pre_send_recovery
                    ],
                    "ws_safety_recovered": [
                        item.get("trading_account_id")
                        for item in ws_recovery
                    ],
                },
            )
        # The existing technical evidence owner performs fresh account,
        # observer, lifecycle, release and reconciliation checks. A service
        # being active is deliberately not sufficient.
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            set_real_readiness_state(
                connection,
                request_id=request_id,
                state="VALIDATING",
                phase="validating_full_evidence",
                now=datetime.now(UTC),
                progress={
                    "services_active": len(specs),
                    "requested_starts": list(plan.starts),
                    "broker_result": broker_result,
                    "pre_send_safety_recovered": [
                        item.get("trading_account_id")
                        for item in pre_send_recovery
                    ],
                    "ws_safety_recovered": [
                        item.get("trading_account_id")
                        for item in ws_recovery
                    ],
                },
            )
        def report_checks(phase, completed):
            with psycopg.connect(
                "dbname=cripta user=cripta host=/var/run/postgresql"
            ) as progress_connection:
                set_real_readiness_state(
                    progress_connection, request_id=request_id, state="VALIDATING",
                    phase=phase, now=datetime.now(UTC),
                    progress={"completed_checks": list(completed), "current_check": phase},
                )

        evidence = _wait_p90_real_v3_technical_evidence(
            timeout_seconds=180.0, progress_report=report_checks,
        )
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            mark_real_readiness_ready(
                connection,
                request_id=request_id,
                now=datetime.now(UTC),
                progress={
                    "services_active": len(specs),
                    "requested_starts": list(plan.starts),
                    "broker_result": broker_result,
                    "technical_evidence_status": evidence.get("status"),
                    "completed_checks": ["versions", "services", "market", "strategies",
                                         "accounts", "entry_exit"],
                },
            )
            return _readiness_operation_json(
                latest_real_readiness_operation(
                    connection,
                    scope_key=P90_REAL_READINESS_SCOPE_KEY,
                )
            ) or {}
    except (ServiceBrokerClientError, OSError) as exc:
        progress: dict[str, object] = {}
        if isinstance(exc, ServiceBrokerClientError) and exc.response is not None:
            progress["broker"] = exc.response
        return _mark_p90_readiness_blocked(
            request_id=request_id,
            code="SERVICE_RECOVERY_FAILED",
            detail=str(exc),
            retry_eligible=True,
            progress=progress,
        )
    except ServiceReadinessError as exc:
        return _mark_p90_readiness_blocked(
            request_id=request_id,
            code="SERVICE_PREFLIGHT_BLOCKED",
            detail=str(exc),
            retry_eligible=False,
        )
    except Exception as exc:
        source_repair_only = (
            isinstance(exc, P90PrearmEvidenceBlocked)
            and str(exc).startswith(P90_REAL_READINESS_SOURCE_REPAIR_ONLY_PREFIX)
        )
        return _mark_p90_readiness_blocked(
            request_id=request_id,
            code=(
                "P90_EXIT_SOURCE_ONLY_NOT_READY"
                if source_repair_only else "TECHNICAL_EVIDENCE_BLOCKED"
            ),
            detail=f"{type(exc).__name__}:{exc}",
            retry_eligible=True,
        )


def _u6_p90_real_v3_prepare(handler: object, request: dict[str, object]) -> None:
    """Technical preparation has no ARM, permission or Exchange effect."""
    if not _u6_financial_account_same_origin(handler):
        raise ValueError("P90_REAL_PREPARE_ORIGIN_UNVERIFIED")
    result = _u6_prepare_p90_real_v3_readiness(
        operator=handler.session_user() or "UNKNOWN",
        request_id=str(request.get("request_id") or secrets.token_hex(12)),
    )
    _u6_json(handler, 200, result)


def _p90_arm_phase(connection, request_id, phase):
    result = connection.execute(
        """UPDATE control.real_readiness_operations
              SET phase=%s,updated_at=%s
            WHERE request_id=%s AND release_commit=%s AND state='READY_FOR_OWNER_ARM'""",
        (phase, datetime.now(UTC), request_id, LOADED_RELEASE_COMMIT),
    )
    if result.rowcount != 1:
        raise ValueError("P90_REAL_ARM_PROGRESS_IDENTITY_INVALID")


def _execute_p90_real_v3_owner_arm(
    *,
    operator: str,
    request_id: str,
) -> dict[str, object]:
    """One financial OWNER ARM workflow shared by authenticated owner rails."""
    if not operator or not request_id:
        raise ValueError("P90_REAL_OWNER_ARM_AUDIT_IDENTITY_INVALID")
    preparation = _u6_prepare_p90_real_v3_readiness(
        operator=operator,
        request_id=request_id,
    )
    if preparation.get("state") != "READY_FOR_OWNER_ARM":
        raise ValueError(
            "P90_REAL_PREPARATION_BLOCKED:"
            + str(preparation.get("blocker_code") or "UNKNOWN")
            + ":"
            + str(preparation.get("blocker_detail") or "")
        )
    # A prior explicit technical preparation may already own the one terminal
    # READY operation for this exact release/scope. Reuse its durable request
    # identity rather than inventing a second readiness operation.
    arm_request_id = str(preparation.get("request_id") or request_id)
    if not arm_request_id:
        raise ValueError("P90_REAL_OWNER_ARM_READINESS_IDENTITY_MISSING")

    # READY_FOR_OWNER_ARM is technical state only. Re-run exact evidence
    # immediately before staged/final OWNER ARM. A COMPLETE/PROVEN account
    # generation can be briefly older than the strict 15s age limit while
    # private runtime publishes the next one. Wait a bounded interval for
    # fresh *independent proof*; do not broaden its age/capacity predicates.
    # Mark a failed second check durably, rather than leaving READY in UI.
    try:
        _wait_p90_real_v3_technical_evidence(timeout_seconds=30.0)
    except (P90PrearmEvidenceBlocked, P90PrivateIpcUnverified) as exc:
        _mark_p90_readiness_blocked(
            request_id=arm_request_id,
            code="OWNER_ARM_FINAL_TECHNICAL_RECHECK_BLOCKED",
            detail=type(exc).__name__ + ":" + str(exc),
            retry_eligible=(
                not isinstance(exc, P90PrivateIpcUnverified)
                or str(exc) in P90_REAL_READINESS_TRANSIENT_PRIVATE_IPC
            ),
        )
        raise

    staged = False
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            # Commit progress before the financial owner starts its own
            # SERIALIZABLE transaction; a prior UPDATE would start READ COMMITTED.
            with connection.transaction():
                _p90_arm_phase(connection, arm_request_id, "arming_closed_gate")
            stage_p90l90_real_v3(
                connection,
                release_commit=LOADED_RELEASE_COMMIT,
                now=datetime.now(UTC),
                operator=operator,
                request_id=arm_request_id,
                confirmed=True,
                observer_ready=_u6_multi_strategy_observer_ready(),
            )
        staged = True

        stage_ready, stage_detail = _u6_wait_p90_real_v3_stage_ready(
            timeout_seconds=120.0
        )
        if not stage_ready:
            raise ValueError(
                "P90_REAL_OWNER_ARM_STAGE_TIMEOUT:" + stage_detail
            )

        # Read the exact stage status again immediately before the final
        # transaction. The gate is still CLOSED at this point.
        final_stage_ready, final_stage_detail = _u6_p90_real_v3_stage_ready()
        if not final_stage_ready:
            raise ValueError(
                "P90_REAL_OWNER_ARM_STAGE_FINAL_CHECK_FAILED:"
                + final_stage_detail
            )

        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection:
            with connection.transaction():
                _p90_arm_phase(connection, arm_request_id, "finalizing")
            result = finalize_p90l90_real_v3(
                connection,
                release_commit=LOADED_RELEASE_COMMIT,
                now=datetime.now(UTC),
                operator=operator,
                request_id=arm_request_id,
                observer_stage_ready=True,
            )
            _p90_arm_phase(connection, arm_request_id, "opened")
        staged = False
        return result
    except Exception:
        if staged:
            try:
                with psycopg.connect(
                    "dbname=cripta user=cripta host=/var/run/postgresql"
                ) as cleanup_connection:
                    disarm_p90l90_real_v3(
                        cleanup_connection,
                        now=datetime.now(UTC),
                        operator=operator,
                        request_id=arm_request_id,
                    )
            except Exception as cleanup_exc:
                raise RuntimeError(
                    "P90_REAL_OWNER_ARM_STAGE_CLEANUP_FAILED:"
                    + type(cleanup_exc).__name__
                ) from cleanup_exc
        raise


def _execute_p90_real_v3_owner_disarm(
    *,
    operator: str,
    request_id: str,
) -> dict[str, object]:
    """One safe P90 disarm owner shared by Dashboard and delegated rail."""
    if not operator or not request_id:
        raise ValueError("P90_REAL_OWNER_DISARM_AUDIT_IDENTITY_INVALID")
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        return disarm_p90l90_real_v3(
            connection,
            now=datetime.now(UTC),
            operator=operator,
            request_id=request_id,
        )


def _u6_p90_real_v3_arm(
    handler: object, request: dict[str, object]
) -> None:
    enabled = request.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("P90 REAL v3 ARM enabled must be boolean")
    if enabled and request.get("confirmed") is not True:
        raise ValueError("P90 REAL v3 OWNER ARM requires explicit confirmation")
    if enabled and not _u6_financial_account_same_origin(handler):
        raise ValueError("P90_REAL_OWNER_ARM_ORIGIN_UNVERIFIED")
    operator = handler.session_user() or "UNKNOWN"
    request_id = str(request.get("request_id") or secrets.token_hex(12))
    if enabled:
        result = _execute_p90_real_v3_owner_arm(
            operator=operator,
            request_id=request_id,
        )
    else:
        result = _execute_p90_real_v3_owner_disarm(
            operator=operator,
            request_id=request_id,
        )
    _u6_json(handler, 200, result)


def _u6_financial_account_catalog(handler: object) -> None:
    """Read-only operator catalog. No credential ref, secret or provider UID exported."""
    accounts: list[dict[str, object]] = []
    bindings: list[dict[str, object]] = []
    try:
        with psycopg.connect(
            "dbname=cripta user=cripta host=/var/run/postgresql"
        ) as connection, connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            rows = connection.execute(
                """SELECT a.trading_account_id,a.account_kind,
                          a.venue_id,a.account_type,a.environment,a.status,
                          c.account_connector_id
                     FROM identity.trading_accounts a
                     JOIN identity.account_connectors c
                       ON c.trading_account_id=a.trading_account_id
                    WHERE c.connector_kind='CEX_PRIVATE_RUNTIME'
                      AND c.adapter_id='BYBIT_V5_PRIVATE'
                    ORDER BY a.account_kind,a.trading_account_id,
                             c.account_connector_id"""
            ).fetchall()
            for account, kind, venue, account_type, env, state, connector in rows:
                decision = inspect_financial_account_choice(
                    connection, trading_account_id=str(account),
                    account_connector_id=str(connector),
                )
                accounts.append({
                    "trading_account_id": str(account),
                    "account_connector_id": str(connector),
                    "account_kind": str(kind),
                    "venue": str(venue),
                    "account_type": str(account_type),
                    "environment": str(env),
                    "status": str(state),
                    "selectable": decision.ready,
                    "reasons": list(decision.reasons),
                })
            bound = connection.execute(
                """SELECT b.strategy_activation_id,b.execution_leg,
                          b.trading_account_id,b.binding_state
                     FROM strategy_entry.strategy_execution_bindings b
                    WHERE b.binding_state='ACTIVE' AND
                          (b.effective_to IS NULL OR b.effective_to>now())
                    ORDER BY b.strategy_activation_id,b.execution_leg"""
            ).fetchall()
            bindings = [
                {
                    "strategy_activation_id": str(a),
                    "execution_leg": str(leg),
                    "trading_account_id": str(account),
                    "binding_state": str(state),
                }
                for a, leg, account, state in bound
            ]
        _u6_json(handler, 200, {"accounts": accounts, "bindings": bindings})
    except (ValueError, psycopg.Error):
        _u6_json(handler, 503, {"error": "FINANCIAL_ACCOUNT_CATALOG_UNAVAILABLE"})


def _u6_financial_account_same_origin(handler: object) -> bool:
    """Additional fail-closed CSRF boundary for account-binding mutation."""
    host = str(handler.headers.get("Host") or "")
    origin = str(handler.headers.get("Origin") or "")
    fetch_site = str(handler.headers.get("Sec-Fetch-Site") or "")
    return bool(host) and not any(c in host for c in " /\\\t\r\n") and (
        fetch_site == "same-origin" and origin == "https://" + host
    )


def _u6_set_financial_account(handler: object, request: dict[str, object]) -> None:
    """Operator-selected PRIMARY account mapping, never a LIVE permission."""
    if not _u6_financial_account_same_origin(handler):
        _u6_json(handler, 403, {"error": "FINANCIAL_ACCOUNT_ORIGIN_UNVERIFIED"})
        return
    if request.get("confirmed") is not True:
        raise ValueError("FINANCIAL_ACCOUNT_OWNER_CONFIRMATION_REQUIRED")
    operator = handler.session_user()
    if not operator:
        _u6_json(handler, 401, {"error": "FINANCIAL_ACCOUNT_OPERATOR_MISSING"})
        return
    activation_id = str(request.get("activation_id") or "").strip()
    strategy_id = str(request.get("strategy_id") or "").strip()
    version = str(request.get("strategy_version") or "").strip()
    fingerprint = str(request.get("strategy_config_fingerprint") or "").strip()
    account = str(request.get("trading_account_id") or "").strip()
    connector = str(request.get("account_connector_id") or "").strip()
    reason = str(request.get("reason") or "").strip()
    if not all((activation_id, strategy_id, version, fingerprint, account, connector, reason)):
        raise ValueError("FINANCIAL_ACCOUNT_EXACT_SELECTION_REQUIRED")
    if len(reason) > 500:
        raise ValueError("FINANCIAL_ACCOUNT_REASON_TOO_LONG")
    now = datetime.now(UTC)
    with psycopg.connect(
        "dbname=cripta user=cripta host=/var/run/postgresql"
    ) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        current = connection.execute(
            """SELECT a.activation_id
                 FROM strategy_entry.strategy_activations a
                WHERE a.activation_id=%s AND a.strategy_id=%s
                  AND a.strategy_version=%s
                  AND a.strategy_config_fingerprint=%s
                  AND a.enabled=false""",
            (activation_id, strategy_id, version, fingerprint),
        ).fetchall()
        if len(current) != 1:
            raise ValueError("FINANCIAL_ACCOUNT_ACTIVATION_NOT_DISABLED_OR_STALE")
        active_execution = connection.execute(
            """SELECT 1 FROM strategy_entry.execution_permissions
                WHERE strategy_id=%s AND strategy_version=%s
                  AND strategy_config_fingerprint=%s
                  AND enabled=true LIMIT 1""",
            (strategy_id, version, fingerprint),
        ).fetchone()
        if active_execution is not None:
            raise ValueError("FINANCIAL_ACCOUNT_EXECUTION_MUST_BE_DISABLED")
        record_financial_account_choice(
            connection,
            strategy_execution_binding_id=f"seb-{secrets.token_hex(16)}",
            strategy_activation_id=activation_id,
            execution_leg="PRIMARY",
            trading_account_id=account,
            account_connector_id=connector,
            effective_from=now,
            operator=operator,
            reason=reason,
        )
    _u6_json(handler, 201, {
        "status": "FINANCIAL_ACCOUNT_BOUND",
        "strategy_activation_id": activation_id,
        "trading_account_id": account,
        "execution_leg": "PRIMARY",
        "real_execution_enabled": False,
        "live_arm_changed": False,
    })


def _u6_handle_post(handler: object, path: str) -> None:
    try:
        request = _u6_request_json(handler)
        if path == U6_STRATEGY_CREATE_PATH:
            _u6_create_strategy(handler, request)
        elif path == U6_STRATEGY_VERSION_PATH:
            _u6_create_version(handler, request)
        elif path == U6_STRATEGY_ACTIVATION_PATH:
            _u6_set_activation(handler, request)
        elif path == U6_STRATEGY_EXECUTION_PERMISSION_PATH:
            _u6_set_execution_permission(handler, request)
        elif path == U6_STRATEGY_FINANCIAL_ACCOUNT_SET_PATH:
            _u6_set_financial_account(handler, request)
        elif path == R1_MICRO_LIVE_PATH:
            _u6_r1_micro_live(handler, request)
        elif path == R1_UNIFIED_MICRO_LIVE_PATH:
            _u6_r1_unified_micro_live(handler, request)
        elif path == P90_REAL_V3_PREARM_PATH:
            _u6_p90_real_v3_prearm(handler, request)
        elif path == P90_REAL_V3_PREARM_EVIDENCE_PATH:
            _u6_p90_real_v3_prearm_evidence(handler, request)
        elif path == P90_REAL_V3_PREPARE_PATH:
            _u6_p90_real_v3_prepare(handler, request)
        elif path == P90_REAL_V3_ARM_PATH:
            _u6_p90_real_v3_arm(handler, request)
        else:
            _u6_json(handler, 404, {"error": "unknown Strategy endpoint"})
    except StaleActivationState:
        _u6_json(handler, 409, {"error": "STALE_ACTIVATION_STATE"})
    except StrategyRuntimeNotReady as exc:
        _u6_json(
            handler,
            409,
            {
                "error": "STRATEGY_RUNTIME_NOT_READY",
                "runtime_readiness": exc.readiness.as_dict(),
            },
        )
    except UnknownActivation:
        _u6_json(handler, 404, {"error": "StrategyActivation NOT SET"})
    except psycopg.errors.UniqueViolation:
        _u6_json(handler, 409, {"error": "Strategy version already exists"})
    except (KeyError, ValueError, json.JSONDecodeError, psycopg.Error) as exc:
        _u6_json(handler, 400, {"error": str(exc)})
# U6_STRATEGY_API_END


class Handler(BaseHTTPRequestHandler):
    server_version = "CriptaDashboard/0.1"

    def send_body(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def session_user(self) -> str | None:
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            token = cookie[SESSION_COOKIE].value
            encoded, signature = token.rsplit(".", 1)
            expected = hmac.new(
                SESSION_SECRET_FILE.read_bytes(), encoded.encode(), hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(signature, expected):
                return None
            padding = "=" * (-len(encoded) % 4)
            user, expires, _nonce = (
                base64.urlsafe_b64decode(encoded + padding).decode().split("|", 2)
            )
            return user if int(expires) >= int(time.time()) else None
        except (KeyError, ValueError, OSError):
            return None

    def require_login(self) -> bool:
        if self.session_user():
            return False
        request_path = urlparse(self.path).path
        next_path = quote(request_path, safe="/")
        if request_path.startswith("/api/"):
            self.send_body(
                401,
                json.dumps(
                    {
                        "error": "AUTH_REQUIRED",
                        "message": "Сессия Dashboard истекла или недействительна",
                        "login_url": f"/login?next={next_path}",
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                "application/json; charset=utf-8",
            )
            return True
        self.send_response(303)
        self.send_header("Location", f"/login?next={next_path}")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return True

    def login_page(self, error: str = "") -> bytes:
        next_path = parse_qs(urlparse(self.path).query).get("next", ["/"])[0]
        if not next_path.startswith("/") or next_path.startswith("//"):
            next_path = "/"
        error_html = f'<p class="error">{escape(error)}</p>' if error else ""
        return f'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Вход · Cripta</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b1219;color:#e8f0f6;font:16px system-ui}}form{{width:min(380px,calc(100vw - 48px));padding:30px;background:#14212c;border:1px solid #2b4355;border-radius:16px;box-shadow:0 18px 60px #0008}}h1{{margin:0 0 8px}}p{{color:#9fb2c2}}label{{display:block;margin:18px 0 7px}}input[type=text],input[type=password]{{box-sizing:border-box;width:100%;padding:12px;border:1px solid #496175;border-radius:8px;background:#0e1922;color:white;font-size:16px}}.remember{{display:flex;gap:9px;align-items:center;margin:18px 0}}button{{width:100%;padding:12px;border:0;border-radius:8px;background:#45c58a;color:#07130d;font-weight:750;font-size:16px;cursor:pointer}}.error{{color:#ff8a8a}}</style></head><body><form method="post" action="/login"><h1>Cripta</h1><p>Вход в рабочий портал</p>{error_html}<input type="hidden" name="next" value="{escape(next_path)}"><label for="username">Имя пользователя</label><input id="username" name="username" value="alex" autocomplete="username" required autofocus><label for="password">Пароль портала</label><input id="password" type="password" name="password" autocomplete="current-password" required><label class="remember"><input type="checkbox" name="remember" value="1" checked> Запомнить меня на 30 дней</label><button type="submit">Войти</button></form></body></html>'''.encode(
            "utf-8"
        )

    def verify_credentials(self, username: str, password: str) -> bool:
        try:
            for line in AUTH_FILE.read_text().splitlines():
                stored_user, stored_hash = line.split(":", 1)
                if hmac.compare_digest(username, stored_user):
                    return _verify_system_password_hash(password, stored_hash)
        except (OSError, ValueError):
            pass
        return False

    def issue_session(self, username: str, remember: bool) -> None:
        ttl = 30 * 86400 if remember else 12 * 3600
        raw = f"{username}|{int(time.time()) + ttl}|{secrets.token_hex(12)}".encode()
        encoded = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        signature = hmac.new(
            SESSION_SECRET_FILE.read_bytes(), encoded.encode(), hashlib.sha256
        ).hexdigest()
        cookie = (
            f"{SESSION_COOKIE}={encoded}.{signature}; Path=/; HttpOnly; Secure; SameSite=Strict"
        )
        if remember:
            cookie += f"; Max-Age={ttl}"
        self.send_header("Set-Cookie", cookie)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path == "/healthz":
            self.send_body(200, b'{"status":"ok"}\n', "application/json; charset=utf-8")
        elif path == "/login":
            self.send_body(200, self.login_page(), "text/html; charset=utf-8")
        elif path == "/logout":
            self.send_response(303)
            self.send_header(
                "Set-Cookie",
                f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict",
            )
            self.send_header("Location", "/login")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.require_login():
            return
        elif path == U6_STRATEGY_FINANCIAL_ACCOUNTS_PATH:
            _u6_financial_account_catalog(self)
        elif path == "/api/status":
            body = json.dumps(snapshot(), ensure_ascii=False).encode("utf-8")
            self.send_body(200, body, "application/json; charset=utf-8")
        elif path == "/api/p90l90/real-v3/readiness-status":
            # Read progress only. This endpoint must never prepare, ARM,
            # inspect Exchange credentials or build the heavy live-state.
            with psycopg.connect(
                "dbname=cripta user=cripta host=/var/run/postgresql "
                "options=-cdefault_transaction_read_only=on"
            ) as connection:
                operation = latest_real_readiness_operation(
                    connection, scope_key=P90_REAL_READINESS_SCOPE_KEY,
                )
            _u6_json(self, 200, {"readiness_operation": _readiness_operation_json(operation)})
        elif path == "/api/research/coin-history":
            # Authenticated, read-only projection of Git-versioned PROPOSAL data.
            # No PostgreSQL/strategy/exchange mutation, and no implicit readiness.
            try:
                catalog = read_coin_research_catalog()
                self.send_body(
                    200,
                    json.dumps(catalog, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
            except (ValueError, OSError):
                self.send_body(
                    503,
                    b'{"error":"RESEARCH_CATALOG_NOT_VERIFIED"}',
                    "application/json; charset=utf-8",
                )
        elif path == U6_STRATEGY_GET_PATH:
            _u6_send_catalog(self)
        elif path == R1_MICRO_LIVE_STATUS_PATH:
            try:
                with psycopg.connect(
                    "dbname=cripta user=cripta host=/var/run/postgresql"
                ) as connection:
                    state = r1_micro_live_state(
                        connection,
                        release_commit=LOADED_RELEASE_COMMIT,
                        now=datetime.now(UTC),
                    )
                _u6_json(self, 200, state)
            except (ValueError, RuntimeError, psycopg.Error) as exc:
                _u6_json(self, 409, {"error": str(exc)})
        elif path == R1_UNIFIED_PREARM_STATUS_PATH:
            try:
                with psycopg.connect(
                    "dbname=cripta user=cripta host=/var/run/postgresql"
                ) as connection:
                    state = unified_r1_prearm_state(
                        connection,
                        release_commit=LOADED_RELEASE_COMMIT,
                        now=datetime.now(UTC),
                    )
                _u6_json(self, 200, state)
            except (ValueError, RuntimeError, psycopg.Error) as exc:
                _u6_json(self, 409, {"error": str(exc)})
        elif path == "/api/live/state":
            view = str((query.get("view") or ["open"])[0])
            if view not in {"open", "closed", "paper_open", "paper_closed", "monitor", "signals"}:
                view = "open"
            body = json.dumps(
                {
                    "live_trading": _live_trading_state(include_history=view == "closed"),
                    "opportunities": opportunity_state()
                    if view == "signals"
                    else {"counts": {}, "items": []},
                    "signal_monitor": strategy_signal_monitor_state()
                    if view == "signals"
                    else None,
                    "strategy_monitor": strategy_monitor_state() if view in {"open", "monitor"} else None,
                    "trade_strategy_monitor": strategy_trade_monitor_state()
                    if view == "open"
                    else None,
                    "entry_shadow": None,
                    "paper_strategy": strategy_paper_state()
                    if view in {"paper_open", "paper_closed"}
                    else None,
                    "mayak_v2": mayak_v2_state() if view == "open" else None,
                    "view": view,
                    "generated_at_epoch": int(time.time()),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_body(200, body, "application/json; charset=utf-8")
        elif path.startswith("/api/trading/export-jobs/"):
            try:
                job_id = path.rsplit("/", 1)[-1]
                body = json.dumps(
                    read_signal_export_job(job_id), ensure_ascii=False
                ).encode("utf-8")
                self.send_body(200, body, "application/json; charset=utf-8")
            except (ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
                self.send_body(
                    404,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
        elif path.startswith("/api/project/archive-jobs/"):
            try:
                job_id = path.rsplit("/", 1)[-1]
                body = json.dumps(read_archive_job(job_id), ensure_ascii=False).encode("utf-8")
                self.send_body(200, body, "application/json; charset=utf-8")
            except (ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
                self.send_body(
                    404,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
        elif path in {
            "/",
            "/infra",
            "/current",
            "/entry",
            "/live",
            "/strategies",
            "/test-library",
            "/bots",
            "/server-control",
            "/history",
            "/rules",
            "/checklist",
        }:
            body = (Path(__file__).parent / "index.html").read_bytes()
            self.send_body(200, body, "text/html; charset=utf-8")
        elif path.startswith("/reports/"):
            self.send_report_path(path.removeprefix("/reports/"))
        else:
            self.send_body(404, b"not found\n", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        global _cache
        path = urlparse(self.path).path
        if path == "/login":
            length = min(int(self.headers.get("Content-Length", "0")), 8192)
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            username = form.get("username", [""])[0]
            password = form.get("password", [""])[0]
            next_path = form.get("next", ["/"])[0]
            if not next_path.startswith("/") or next_path.startswith("//"):
                next_path = "/"
            if not self.verify_credentials(username, password):
                self.path = f"/login?next={quote(next_path, safe='/')}"
                self.send_body(
                    401,
                    self.login_page("Неверное имя пользователя или пароль"),
                    "text/html; charset=utf-8",
                )
                return
            self.send_response(303)
            self.issue_session(username, form.get("remember", [""])[0] == "1")
            self.send_header("Location", next_path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.require_login():
            return
        if path in U6_STRATEGY_POST_PATHS:
            _u6_handle_post(self, path)
            return
        if path == "/api/observer-faults/displayed":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 8192:
                    raise ValueError("недопустимый размер запроса")
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict):
                    raise ValueError("некорректный запрос")
                ids = request.get("fault_ids")
                if not isinstance(ids, list):
                    raise ValueError("fault_ids обязателен")
                operator = self.session_user() or "UNKNOWN"
                with psycopg.connect(
                    "dbname=cripta user=cripta host=/var/run/postgresql"
                ) as connection:
                    confirmed = confirm_observer_faults_displayed(
                        connection,
                        fault_ids=ids,
                        operator=operator,
                        displayed_at=datetime.now(UTC),
                    )
                self.send_body(
                    200,
                    json.dumps({"confirmed": confirmed}).encode(),
                    "application/json; charset=utf-8",
                )
            except (ValueError, json.JSONDecodeError, psycopg.Error) as exc:
                self.send_body(
                    400,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            return
        if path == "/api/observer-faults/resolve":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 4096:
                    raise ValueError("недопустимый размер запроса")
                request = json.loads(self.rfile.read(length))
                fault_id = str(request.get("fault_id") or "")
                reason = str(request.get("reason") or "")
                operator = self.session_user() or "UNKNOWN"
                with psycopg.connect(
                    "dbname=cripta user=cripta host=/var/run/postgresql"
                ) as connection:
                    resolved = resolve_observer_runtime_fault(
                        connection,
                        fault_id=fault_id,
                        reason=reason,
                        operator=operator,
                        resolved_at=datetime.now(UTC),
                    )
                if not resolved:
                    self.send_body(
                        409,
                        json.dumps(
                            {"error": "fault не найден или уже RESOLVED"},
                            ensure_ascii=False,
                        ).encode(),
                        "application/json; charset=utf-8",
                    )
                    return
                _cache = None
                self.send_body(
                    200,
                    json.dumps(
                        {
                            "fault_id": fault_id,
                            "state": "RESOLVED",
                            "resolved_by": operator,
                        },
                        ensure_ascii=False,
                    ).encode(),
                    "application/json; charset=utf-8",
                )
            except (ValueError, json.JSONDecodeError, psycopg.Error) as exc:
                self.send_body(
                    400,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            return
        if path == "/api/lifecycle/fault-delivery/ack":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 4096:
                    raise ValueError("недопустимый размер запроса")
                request = json.loads(self.rfile.read(length))
                delivery_id = str(request.get("delivery_id") or "").strip()
                if not delivery_id:
                    raise ValueError("delivery_id обязателен")
                with psycopg.connect(
                    "dbname=cripta user=cripta host=/var/run/postgresql"
                ) as connection:
                    acknowledged = acknowledge_delivery(
                        connection,
                        delivery_id=delivery_id,
                        acknowledged_at=datetime.now(UTC),
                    )
                if not acknowledged:
                    self.send_body(
                        409,
                        json.dumps(
                            {"error": "delivery не ожидает acknowledgement"},
                            ensure_ascii=False,
                        ).encode(),
                        "application/json; charset=utf-8",
                    )
                    return
                self.send_body(
                    200,
                    json.dumps(
                        {"delivery_id": delivery_id, "state": "ACKNOWLEDGED"},
                        ensure_ascii=False,
                    ).encode(),
                    "application/json; charset=utf-8",
                )
            except (ValueError, json.JSONDecodeError, psycopg.Error) as exc:
                self.send_body(
                    400,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            return
        if path in {"/api/project/package", "/api/project/archive-jobs"}:
            try:
                if path == "/api/project/package":
                    result = start_archive_job("ANALYSIS_FULL", "3d")
                else:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length < 0 or length > 4096:
                        raise ValueError("недопустимый размер запроса")
                    request = json.loads(self.rfile.read(length) or b"{}")
                    result = start_archive_job(
                        str(request.get("profile", "ANALYSIS_FULL")),
                        str(request.get("period", "3d")),
                    )
                self.send_body(
                    202,
                    json.dumps(result, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            except (ValueError, OSError, RuntimeError, json.JSONDecodeError) as exc:
                self.send_body(
                    400,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            return
        if path == "/api/trading/export":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 2048:
                    raise ValueError("недопустимый размер запроса")
                request = json.loads(self.rfile.read(length))
                table = str(request.get("table", ""))
                period = str(request.get("period", ""))
                if table == "signals":
                    result = start_signal_export_job(period)
                    status_code = 202
                else:
                    result = export_trading_table(table, period)
                    status_code = 201
                self.send_body(
                    status_code,
                    json.dumps(result, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            except (
                ValueError,
                json.JSONDecodeError,
                OSError,
                psycopg.Error,
                sqlite3.Error,
                RuntimeError,
                zipfile.BadZipFile,
            ) as exc:
                self.send_body(
                    400,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            return
        if path == "/api/owner-full-contour-diagnostic":
            try:
                if not _u6_financial_account_same_origin(self):
                    self.send_body(
                        403,
                        json.dumps(
                            {"error": "OWNER_FULL_CONTOUR_ORIGIN_UNVERIFIED"}
                        ).encode(),
                        "application/json; charset=utf-8",
                    )
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 4096:
                    raise ValueError("OWNER_FULL_CONTOUR_REQUEST_SIZE_INVALID")
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict):
                    raise ValueError("OWNER_FULL_CONTOUR_REQUEST_INVALID")
                if request.get("confirmed") is not True:
                    raise ValueError("OWNER_FULL_CONTOUR_OWNER_CONFIRMATION_REQUIRED")
                request_id = str(request.get("request_id") or "").strip()
                symbol = str(request.get("symbol") or "").strip().upper()
                direction = str(request.get("direction") or "").strip().upper()
                operator = self.session_user()
                if (
                    not operator
                    or not request_id
                    or len(request_id) > 128
                    or any(
                        ch not in (
                            "abcdefghijklmnopqrstuvwxyz"
                            "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                            "0123456789_-"
                        )
                        for ch in request_id
                    )
                ):
                    raise ValueError("OWNER_FULL_CONTOUR_REQUEST_ID_INVALID")
                with psycopg.connect(
                    "dbname=cripta user=cripta host=/var/run/postgresql"
                ) as connection:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                    result = request_owner_full_contour_run(
                        connection,
                        request_id=request_id,
                        symbol=symbol,
                        direction=direction,
                        operator=operator,
                        release_commit=LOADED_RELEASE_COMMIT,
                        now=datetime.now(UTC),
                    )
                    connection.commit()
                _cache = None
                self.send_body(
                    202,
                    json.dumps(
                        {"status": "REQUESTED", **result},
                        ensure_ascii=False,
                    ).encode(),
                    "application/json; charset=utf-8",
                )
            except (ValueError, json.JSONDecodeError, psycopg.Error) as exc:
                self.send_body(
                    400,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            return
        if path in {"/api/live/settings", "/api/live/command", "/api/live/gate"}:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 8192:
                    raise ValueError("invalid body size")
                request = json.loads(self.rfile.read(length))
                with psycopg.connect(
                    "dbname=cripta user=cripta host=/var/run/postgresql"
                ) as connection:
                    if path == "/api/live/settings":
                        old_settings = connection.execute(
                            "SELECT to_jsonb(t) FROM runtime.trade_settings t WHERE singleton=1"
                        ).fetchone()
                        stake, leverage = (
                            float(request.get("stake_usdt", 0)),
                            int(request.get("leverage", 0)),
                        )
                        entry_offset = float(request.get("entry_offset_pct", 0))
                        entry_ttl = int(request.get("entry_limit_ttl_seconds", 30))
                        auto_profit_protection = bool(request.get("auto_profit_protection", True))
                        auto_trailing_stop = bool(request.get("auto_trailing_stop", True))
                        trailing_distance_pct = float(request.get("trailing_distance_pct", 0.3))
                        entry_policy = str(request.get("entry_policy", "base_entry_v1"))
                        symbols = sorted(
                            {str(x).upper() for x in request.get("enabled_symbols", [])}
                            - BYBIT_KZ_UNSUPPORTED
                        )
                        if stake <= 0 or leverage not in {1, 2, 3, 5, 10}:
                            raise ValueError("недопустимая ставка или плечо")
                        if entry_offset not in {0.0, 0.1, 0.2} or entry_ttl not in {
                            10,
                            20,
                            30,
                            60,
                            90,
                            120,
                            240,
                            300,
                        }:
                            raise ValueError("недопустимая глубина входа или срок лимитной заявки")
                        if trailing_distance_pct not in {0.1, 0.2, 0.3, 0.5, 1.0}:
                            raise ValueError("недопустимый отступ плавающего стопа")
                        if entry_policy not in {
                            "base_entry_v1", "m3_full_live_v1"
                        }:
                            raise ValueError("неизвестное правило автоматического входа")
                        changed_at_ms = int(time.time() * 1000)
                        connection.execute(
                            "UPDATE runtime.trade_settings SET stake_usdt=%s,leverage=%s,enabled_symbols_json=%s,entry_offset_pct=%s,entry_limit_ttl_seconds=%s,auto_profit_protection=%s,auto_trailing_stop=%s,trailing_distance_pct=%s,entry_policy=%s,updated_at_epoch_ms=%s WHERE singleton=1",
                            (
                                str(stake),
                                leverage,
                                json.dumps(symbols),
                                str(entry_offset),
                                entry_ttl,
                                auto_profit_protection,
                                auto_trailing_stop,
                                str(trailing_distance_pct),
                                entry_policy,
                                changed_at_ms,
                            ),
                        )
                        new_settings = connection.execute(
                            "SELECT to_jsonb(t) FROM runtime.trade_settings t WHERE singleton=1"
                        ).fetchone()
                        connection.execute(
                            """INSERT INTO runtime.trade_settings_history(
                            changed_at_epoch_ms,old_settings,new_settings,source,origin,settings_version)
                            VALUES(%s,%s,%s,'dashboard','user',%s)""",
                            (
                                changed_at_ms,
                                json.dumps(old_settings[0] if old_settings else {}),
                                json.dumps(new_settings[0] if new_settings else {}),
                                str(changed_at_ms),
                            ),
                        )
                    elif path == "/api/live/gate":
                        enabled = bool(request.get("enabled"))
                        gate_request_id = str(
                            request.get("request_id") or secrets.token_hex(8)
                        )
                        if enabled and request.get("confirmed") is not True:
                            raise ValueError("включение новых входов не подтверждено")
                        if enabled:
                            unified = connection.execute(
                                """SELECT 1 FROM strategy_entry.strategy_activations
                                   WHERE enabled=true AND strategy_id=%s""",
                                ("r1_five_symbols",),
                            ).fetchone()
                            if unified is not None:
                                raise ValueError(
                                    "UNIFIED_R1_MUST_USE_DEDICATED_OWNER_ARM_ENDPOINT"
                                )
                        live_context: LiveArmContext | None = None
                        if enabled:
                            live_context = _live_arm_context_from_request(request)
                            readiness = live_rearm_readiness(connection)
                            if not bool(readiness.get("rearm_ready")):
                                raise ValueError(
                                    "re-arm blocked: " + "; ".join(readiness.get("reasons", []))
                                )
                            scope_ready, scope_reasons = (
                                check_legacy_live_arm_account_scope(
                                    connection,
                                    strategy_activation_id=live_context.strategy_activation_id,
                                    trading_account_id=TRADING_ACCOUNT_ID,
                                    now=datetime.now(UTC),
                                )
                            )
                            if not scope_ready:
                                raise ValueError(
                                    "legacy OWNER ARM account scope blocked: "
                                    + ", ".join(scope_reasons)
                                )
                            canonical = evaluate_live_arm(
                                connection,
                                context=live_context,
                                now=datetime.now(UTC),
                                require_owner_approval=False,
                            )
                            if not canonical.ready:
                                raise ValueError(
                                    "canonical LIVE-arm blocked: "
                                    + ", ".join(canonical.failed_codes)
                                )
                        previous_gate = connection.execute(
                            "SELECT enabled FROM control.execution_gates "
                            "WHERE mode='mainnet' FOR UPDATE"
                        ).fetchone()
                        previous_enabled = bool(previous_gate[0]) if previous_gate else False
                        gate_changed_at_ms = int(time.time() * 1000)
                        gate_changed_at = datetime.fromtimestamp(
                            gate_changed_at_ms / 1000, tz=UTC
                        )
                        gate_reason = (
                            "явно включено владельцем через портал"
                            if enabled
                            else "выключено владельцем через портал"
                        )
                        if enabled:
                            assert live_context is not None
                            owner_evidence_id = (
                                "live-owner-"
                                + hashlib.sha256(
                                    (
                                        gate_request_id
                                        + "|"
                                        + strategy_symbol_scope_key(live_context)
                                        + "|"
                                        + str(gate_changed_at_ms)
                                    ).encode()
                                ).hexdigest()[:32]
                            )
                            live_arm_session_id = (
                                "live-session-"
                                + hashlib.sha256(
                                    (
                                        gate_request_id
                                        + "|"
                                        + strategy_symbol_scope_key(live_context)
                                        + "|"
                                        + live_context.release_commit
                                    ).encode()
                                ).hexdigest()[:32]
                            )
                            connection.execute(
                                """INSERT INTO control.live_arm_evidence(
                                       evidence_id,check_code,scope_type,scope_key,status,
                                       checked_at,valid_until,release_commit,source,evidence
                                   ) VALUES(
                                       %s,'MAINNET_GATE_EXPLICIT_OWNER_APPROVAL',
                                       'STRATEGY_SYMBOL',%s,'PASS',%s,NULL,%s,
                                       'dashboard:owner',%s::jsonb
                                   )""",
                                (
                                    owner_evidence_id,
                                    strategy_symbol_scope_key(live_context),
                                    gate_changed_at,
                                    live_context.release_commit,
                                    json.dumps(
                                        {
                                            "request_id": gate_request_id,
                                            "live_arm_session_id": live_arm_session_id,
                                        }
                                    ),
                                ),
                            )
                            full_readiness = evaluate_live_arm(
                                connection,
                                context=live_context,
                                now=gate_changed_at,
                                require_owner_approval=True,
                            )
                            if not full_readiness.ready:
                                raise ValueError(
                                    "canonical LIVE-arm owner approval incomplete: "
                                    + ", ".join(full_readiness.failed_codes)
                                )
                            connection.execute(
                                """INSERT INTO control.live_arm_sessions(
                                       live_arm_session_id,strategy_id,strategy_version,
                                       strategy_config_fingerprint,strategy_activation_id,
                                       symbol,release_commit,state,owner_approved_at,
                                       activated_at,deactivated_at,source
                                   ) VALUES(
                                       %s,%s,%s,%s,%s,%s,%s,'ACTIVE',%s,%s,NULL,
                                       'dashboard:owner'
                                   )""",
                                (
                                    live_arm_session_id,
                                    live_context.strategy_id,
                                    live_context.strategy_version,
                                    live_context.strategy_config_fingerprint,
                                    live_context.strategy_activation_id,
                                    live_context.symbol,
                                    live_context.release_commit,
                                    gate_changed_at,
                                    gate_changed_at,
                                ),
                            )
                        else:
                            connection.execute(
                                """UPDATE control.live_arm_sessions
                                      SET state='CLOSED',deactivated_at=%s,
                                          updated_at=clock_timestamp()
                                    WHERE state='ACTIVE'""",
                                (gate_changed_at,),
                            )
                        connection.execute(
                            "UPDATE control.execution_gates SET enabled=%s,reason=%s,"
                            "updated_at_epoch_ms=%s WHERE mode='mainnet'",
                            (1 if enabled else 0, gate_reason, gate_changed_at_ms),
                        )
                        connection.execute(
                            """INSERT INTO control.execution_gate_events(
                               at_epoch_ms,mode,previous_enabled,requested_enabled,
                               resulting_enabled,reason,source,origin,request_id,
                               settings_version)
                               VALUES(%s,'mainnet',%s,%s,%s,%s,'dashboard','owner',%s,%s)""",
                            (
                                gate_changed_at_ms,
                                previous_enabled,
                                enabled,
                                enabled,
                                gate_reason,
                                gate_request_id,
                                str(request.get("settings_version") or ""),
                            ),
                        )
                    else:
                        kind, symbol = (
                            str(request.get("type", "")),
                            str(request.get("symbol", "")).upper(),
                        )
                        if kind not in {
                            "break_even",
                            "current_stop",
                            "trailing_stop",
                            "close",
                            "owner_test_entry",
                        } or not symbol.endswith("USDT"):
                            raise ValueError("недопустимая команда")
                        command_type = kind
                        command_payload: dict[str, object] = {}
                        if kind == "owner_test_entry":
                            if request.get("confirmed") is not True:
                                raise ValueError("контрольный реальный вход не подтверждён")
                            direction = str(request.get("direction") or "").upper()
                            if direction not in {"LONG", "SHORT"}:
                                raise ValueError("направление контрольной сделки должно быть LONG или SHORT")
                            stake = Decimal(str(request.get("stake_usdt") or "10"))
                            leverage = int(request.get("leverage") or 1)
                            stop_loss_pct = Decimal(str(request.get("stop_loss_pct") or "0.5"))
                            take_profit_pct = Decimal(str(request.get("take_profit_pct") or "0.5"))
                            if (
                                stake != Decimal("10")
                                or leverage != 1
                                or stop_loss_pct != Decimal("0.5")
                                or take_profit_pct != Decimal("0.5")
                            ):
                                raise ValueError(
                                    "контрольная сделка фиксирована: 10 USDT, 1x, SL 0,5%, TP 0,5%"
                                )
                            gate = connection.execute(
                                "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'"
                            ).fetchone()
                            if not gate or not bool(gate[0]):
                                raise ValueError("mainnet gate закрыт")
                            active_arm_rows = connection.execute(
                                """SELECT arm.trading_account_id,arm.account_connector_id
                                     FROM control.account_live_arm_sessions arm
                                     JOIN strategy_entry.strategy_activations act
                                       ON act.activation_id=arm.strategy_activation_id
                                      AND act.strategy_id=arm.strategy_id
                                      AND act.strategy_version=arm.strategy_version
                                      AND act.strategy_config_fingerprint=
                                          arm.strategy_config_fingerprint
                                     JOIN strategy_entry.execution_permissions perm
                                       ON perm.strategy_id=arm.strategy_id
                                      AND perm.strategy_version=arm.strategy_version
                                      AND perm.strategy_config_fingerprint=
                                          arm.strategy_config_fingerprint
                                    WHERE arm.state='ACTIVE'
                                      AND arm.deactivated_at IS NULL
                                      AND arm.symbol=%s
                                      AND arm.release_commit=%s
                                      AND arm.strategy_version=%s
                                      AND arm.strategy_id IN (%s,%s)
                                      AND act.enabled=true AND perm.enabled=true
                                      AND EXISTS (
                                          SELECT 1
                                            FROM control.live_arm_sessions generic_arm
                                           WHERE generic_arm.state='ACTIVE'
                                             AND generic_arm.strategy_id=arm.strategy_id
                                             AND generic_arm.strategy_version=arm.strategy_version
                                             AND generic_arm.strategy_config_fingerprint=
                                                 arm.strategy_config_fingerprint
                                             AND generic_arm.strategy_activation_id=
                                                 arm.strategy_activation_id
                                             AND generic_arm.symbol=arm.symbol
                                             AND generic_arm.release_commit=arm.release_commit
                                      )
                                    ORDER BY arm.trading_account_id,arm.account_connector_id""",
                                (
                                    symbol,
                                    LOADED_RELEASE_COMMIT,
                                    P90_REAL_V3_VERSION,
                                    P90_MAIN_ID,
                                    P90_SUB_ID,
                                ),
                            ).fetchall()
                            if len(active_arm_rows) != 1:
                                raise ValueError(
                                    "контрольный вход разрешён только для монеты "
                                    "current active MICRO_LIVE cohort с exact "
                                    "P90 account scope"
                                )
                            test_account_id = str(active_arm_rows[0][0])
                            test_connector_id = str(active_arm_rows[0][1])
                            occupied = connection.execute(
                                """SELECT
                                    EXISTS(
                                        SELECT 1 FROM runtime.hot_positions
                                         WHERE symbol=%s
                                           AND NULLIF(size,'')::numeric > 0
                                           AND (
                                                (trading_account_id=%s AND identity_status='PROVEN')
                                           )
                                    )
                                    OR EXISTS(
                                        SELECT 1 FROM runtime.hot_orders
                                         WHERE symbol=%s
                                           AND order_status IN ('New','PartiallyFilled','Untriggered')
                                           AND coalesce((payload_json::jsonb->>'reduceOnly')::boolean,false)=false
                                           AND (
                                                (trading_account_id=%s AND identity_status='PROVEN')
                                           )
                                    )
                                    OR EXISTS(
                                        SELECT 1 FROM runtime.trade_commands
                                         WHERE symbol=%s AND command_type='entry'
                                           AND state IN ('queued','running')
                                           AND (
                                                (trading_account_id=%s AND identity_status='PROVEN')
                                           )
                                    )""",
                                (
                                    symbol,
                                    test_account_id,
                                    symbol,
                                    test_account_id,
                                    symbol,
                                    test_account_id,
                                ),
                            ).fetchone()
                            if occupied and bool(occupied[0]):
                                raise ValueError("по монете уже есть позиция, входная заявка или команда")
                            ticker = live_tickers().get(symbol) or {}
                            reference_price = str(ticker.get("last_price") or "")
                            if not reference_price or Decimal(reference_price) <= 0:
                                raise ValueError("нет свежей цены Bybit для контрольного входа")
                            command_type = "entry"
                            command_payload = {
                                "source": "owner_controlled_live_test",
                                "account_connector_id": test_connector_id,
                                "stake_usdt": "10",
                                "leverage": 1,
                                "side": "Buy" if direction == "LONG" else "Sell",
                                "price": reference_price,
                                "entry_offset_pct": "0",
                                "entry_policy": "owner_controlled_live_test",
                                "policy_version": "2026-10-06-smoke-v1",
                                "initial_protection": {
                                    "stop_loss_enabled": True,
                                    "take_profit_enabled": True,
                                    "stop_loss_pct": "0.5",
                                    "take_profit_pct": "0.5",
                                    "take_profit_price": None,
                                    "trigger_by": "LastPrice",
                                    "tpsl_mode": "Full",
                                },
                            }
                        elif kind == "trailing_stop":
                            enabled = bool(request.get("enabled"))
                            distance_pct = float(request.get("distance_pct", 0.2))
                            if distance_pct < 0.05 or distance_pct > 5:
                                raise ValueError(
                                    "отступ плавающего стопа должен быть от 0,05% до 5%"
                                )
                            command_payload = {"enabled": enabled, "distance_pct": distance_pct}
                        command_id = (
                            f"web-test-{symbol[:10]}-{int(time.time() * 1000)}"
                            if kind == "owner_test_entry"
                            else f"web-{kind[:4]}-{symbol[:12]}-{int(time.time() * 1000)}"
                        )
                        connection.execute(
                            """INSERT INTO runtime.trade_commands(
                                   command_id,command_type,symbol,payload_json,state,
                                   requested_at_epoch_ms,trading_account_id,identity_status
                               ) VALUES(%s,%s,%s,%s,'queued',%s,%s,'PROVEN')""",
                            (
                                command_id,
                                command_type,
                                symbol,
                                json.dumps(command_payload),
                                int(time.time() * 1000),
                                (
                                    test_account_id
                                    if kind == "owner_test_entry"
                                    else TRADING_ACCOUNT_ID
                                ),
                            ),
                        )
                    connection.commit()
                _cache = None
                response: dict[str, object] = {"status": "accepted"}
                if path == "/api/live/command":
                    response["command_id"] = command_id
                if path == "/api/live/gate":
                    response["gate_enabled"] = enabled
                self.send_body(
                    202, json.dumps(response).encode(), "application/json; charset=utf-8"
                )
            except (ValueError, json.JSONDecodeError, psycopg.Error) as exc:
                self.send_body(
                    400,
                    json.dumps({"error": str(exc)}, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                )
            return
        if path != "/api/bots/action":
            self.send_body(404, b"not found\n", "text/plain; charset=utf-8")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 4096:
                raise ValueError("invalid body size")
            request = json.loads(self.rfile.read(length))
            bot_id = str(request.get("bot_id", ""))
            action = str(request.get("action", ""))
            if action not in {"start", "stop"}:
                raise ValueError("unknown action")
            with psycopg.connect(
                "dbname=cripta user=cripta host=/var/run/postgresql"
            ) as connection:
                bot = connection.execute(
                    "SELECT executable,mode,mainnet_approved FROM control.bots WHERE id=%s",
                    (bot_id,),
                ).fetchone()
                if not bot:
                    raise ValueError("unknown bot")
                executable, mode, mainnet_approved = bot
                if action == "start" and not executable:
                    self.send_body(
                        409,
                        json.dumps(
                            {"error": "Сначала назначьте проверенный исполняемый модуль"},
                            ensure_ascii=False,
                        ).encode(),
                        "application/json; charset=utf-8",
                    )
                    return
                if action == "start" and mode == "mainnet" and not mainnet_approved:
                    self.send_body(
                        409,
                        json.dumps(
                            {"error": "Mainnet-допуск заблокирован"}, ensure_ascii=False
                        ).encode(),
                        "application/json; charset=utf-8",
                    )
                    return
                now_ms = int(time.time() * 1000)
                connection.execute(
                    "UPDATE control.bots SET desired_state=%s,updated_at_epoch=%s WHERE id=%s",
                    ("running" if action == "start" else "stopped", now_ms // 1000, bot_id),
                )
                connection.execute(
                    "INSERT INTO control.bot_events(at_epoch_ms,bot_id,action,result,details_json) VALUES(%s,%s,%s,'requested','{}')",
                    (now_ms, bot_id, action),
                )
                connection.commit()
            _cache = None
            self.send_body(
                202, json.dumps({"status": "accepted"}).encode(), "application/json; charset=utf-8"
            )
        except (ValueError, json.JSONDecodeError, OSError, psycopg.Error) as exc:
            self.send_body(
                400,
                json.dumps({"error": str(exc)}, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )

    def send_report_path(self, relative: str) -> None:
        root = REPORT_ROOT.resolve()
        target = (root / unquote(relative)).resolve()
        if not target.is_relative_to(root) or not target.exists():
            self.send_body(404, b"not found\n", "text/plain; charset=utf-8")
            return
        if target.is_dir():
            rows = []
            for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                rel = item.relative_to(root).as_posix()
                suffix = "/" if item.is_dir() else ""
                rows.append(
                    f'<li><a href="/reports/{quote(rel)}">{escape(item.name)}{suffix}</a></li>'
                )
            parent = target.parent if target != root else None
            back = ""
            if parent and parent.is_relative_to(root):
                back_rel = parent.relative_to(root).as_posix()
                back = f'<p><a href="/reports/{quote(back_rel)}">← Назад</a></p>'
            body = (
                "<!doctype html><meta charset=utf-8><title>Cripta reports</title>"
                "<style>body{background:#091017;color:#e7eef5;font:15px system-ui;padding:30px}a{color:#55b5ff}li{margin:9px}</style>"
                f"<h1>{escape(target.name)}</h1>{back}<ul>{''.join(rows)}</ul>"
            ).encode("utf-8")
            self.send_body(200, body, "text/html; charset=utf-8")
            return
        body = target.read_bytes()
        self.send_body(200, body, guess_type(target.name)[0] or "application/octet-stream")

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"{self.client_address[0]} {fmt % args}", flush=True)


if __name__ == "__main__":
    if not TRADING_ACCOUNT_ID:
        raise SystemExit("CRIPTA_TRADING_ACCOUNT_ID is required for Dashboard control/live state")
    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    server.serve_forever()

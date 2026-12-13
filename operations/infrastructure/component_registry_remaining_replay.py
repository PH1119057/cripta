"""Fixed no-I/O synthetic replay of six directed interfaces.

Management child only: exact installed endpoint bytes are passed by the
controller. These exercises complement disposable PostgreSQL and live
endpoint evidence; they cannot by themselves admit registry activation.
No runtime script top-level execution for Entry or Private workers.
"""
from __future__ import annotations

import ast
import json
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import ModuleType, SimpleNamespace

from bybit_workbench.exchange_position_identity import exchange_position_key
from bybit_workbench.market_identity import BYBIT_PUBLIC_MARKET_SOURCE_ID, bybit_instrument_id
from bybit_workbench.strategy_position import StrategyPosition
from bybit_workbench.universal_entry.contracts import (
    ExecutionRequest,
    FrozenPolicy,
    StrategyActivation,
    TradeDirection,
)
from bybit_workbench.universal_entry.execution_bridge import BridgePolicyBundle
from bybit_workbench.universal_entry.fingerprint import canonical_json, fingerprint
from bybit_workbench.universal_entry.materializer import materialize_plans
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import real_v3_cards
from bybit_workbench.universal_entry.p90l90_strategy_embargo import StrategyHardStopEmbargoPolicy
from bybit_workbench.universal_entry.transport_continuity import TradeCursor
from bybit_workbench.universal_exit.contracts import ExitActionKind, ExitExecutionRequest
from bybit_workbench.universal_exit.p90l90_real_mfe import P90RealMfeCheckpoint
from bybit_workbench.universal_exit.p90l90_real_observation import ScopedPrivatePositionEvidence

D = Decimal
AT = datetime(2026, 10, 29, 2, 0, tzinfo=UTC)
NOW = datetime(2026, 9, 12, 0, 0, tzinfo=UTC)
POLICY = StrategyHardStopEmbargoPolicy(
    enabled=True, hardstop_count=2, rolling_hours=48,
    new_entry_pause_hours=48, close_existing_positions=False, domain="STRATEGY_VERSION",
)
ACCOUNT_MAIN = "ta-" + "1" * 32
ACCOUNT_SUB = "ta-" + "2" * 32
SHA = "a" * 40
EPOCH = "p90-real-epoch-" + "b" * 40
SYMS = ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")
RELEASE = "a" * 40
SOURCE_SESSION = "b" * 32
PUBLICATION_AT = datetime(2026, 11, 11, 18, 25, 38, tzinfo=UTC)
OBSERVED = PUBLICATION_AT + timedelta(seconds=2)
CLOSES = {
    "1": "2026-11-11T18:25:00+00:00",
    "5": "2026-11-11T18:25:00+00:00",
    "15": "2026-11-11T18:15:00+00:00",
}
TTL = {"1": 75, "5": 315, "15": 915}
_ENTRY = "operations/connectivity/universal_entry_consumer.py"
_PRIVATE = "operations/connectivity/private_runtime.py"
_EL = "src/bybit_workbench/universal_entry/"
_XL = "src/bybit_workbench/universal_exit/"
_ML = "src/bybit_workbench/market_data/"
_OWNER = "operations/connectivity/p90_r06_exit_owner.py"
_CLIENT = "operations/connectivity/p90l90_real_postfill_source_client.py"
_BROKER = "operations/monitoring/p90l90_real_postfill_source_broker.py"


@contextmanager
def _raises(error, reason=None):
    try:
        yield
    except error as exc:
        if reason is not None and reason not in str(exc):
            raise AssertionError("unexpected refusal reason") from exc
    else:
        raise AssertionError("missing refusal")


def _definition(raw, name):
    matches = [node for node in ast.parse(raw).body
               if isinstance(node, ast.FunctionDef) and node.name == name]
    if len(matches) != 1:
        raise RuntimeError("REPLAY_DEFINITION_SCOPE")
    return matches[0]


def _function(raw, name, env):
    future = ast.parse("from __future__ import annotations").body[0]
    tree = ast.Module(body=[future, _definition(raw, name)], type_ignores=[])
    namespace = dict(env)
    exec(compile(ast.fix_missing_locations(tree), "<verified-endpoint>", "exec"), namespace)
    return namespace[name]


def _module(raw, package, name, loaded):
    qualified = package + "._remaining_" + name
    if qualified in sys.modules:
        raise RuntimeError("REPLAY_MODULE_ALREADY_LOADED")
    module = ModuleType(qualified)
    module.__package__ = package
    module.__file__ = "<verified-endpoint:" + qualified + ">"
    sys.modules[qualified] = module
    loaded.append(qualified)
    exec(compile(raw, module.__file__, "exec"), module.__dict__)
    return module


def _scope(*, short: bool = False, sub: bool = False):
    cards = real_v3_cards(
        approved_at=AT, policy_by_strategy_id={MAIN_ID: POLICY, SUB_ID: POLICY},
    )
    card = cards[1] if sub else cards[0]
    activation = StrategyActivation(
        activation_id="exact-test-activation", strategy_id=card.strategy_id,
        strategy_version=card.strategy_version,
        strategy_config_fingerprint=card.strategy_config_fingerprint,
        enabled=True, enabled_at=AT,
    )
    _, plan = materialize_plans(card, activation)
    account = "ta-sub" if sub else "ta-main"
    symbol = "DOTUSDT" if sub else "LTCUSDT"
    side = TradeDirection.SHORT if short else TradeDirection.LONG
    position = StrategyPosition(
        strategy_position_id="position-p90-real-test",
        account_ref="BYBIT:UNIFIED",
        exchange_position_key=exchange_position_key(account, symbol, 0),
        position_idx=0, strategy_id=card.strategy_id,
        strategy_version=card.strategy_version,
        strategy_config_fingerprint=card.strategy_config_fingerprint,
        strategy_activation_id=activation.activation_id,
        signal_id="signal", strategy_attempt_id="attempt",
        entry_decision_id="entry-decision",
        entry_execution_request_id="entry-request",
        entry_plan_fingerprint="entry-fp",
        exit_plan_fingerprint=plan.exit_plan_fingerprint,
        entry_command_id="entry-command", symbol=symbol, direction=side,
        actual_avg_fill=D("100"), actual_qty=D("0.1"), fill_at=AT,
        initial_protection_confirmed_at=AT + timedelta(milliseconds=1),
        strategy_execution_binding_id="exact-binding",
        execution_leg="PRIMARY", trading_account_id=account,
        identity_status="PROVEN",
    )
    native_price = D("99.8") if short else D("100.2")
    cursor = TradeCursor(
        symbol=symbol, seq=101, exec_id="bybit-public-trade-101",
        traded_at=AT + timedelta(milliseconds=3),
    )
    state = P90RealMfeCheckpoint.begin(
        position=position, source_commit="a" * 40, first_cursor=cursor,
        first_price=native_price, verified_fill_to_first_trade_coverage=True,
    )
    raw = {
        "symbol": symbol, "side": "Sell" if short else "Buy",
        "positionIdx": 0, "avgPrice": "100", "size": "0.1",
        "stopLoss": "110" if short else "90",
        "takeProfit": "90" if short else "110",
        "markPrice": "99.8" if short else "100.2",
        "trailingStop": "0",
    }
    private = ScopedPrivatePositionEvidence(
        trading_account_id=account,
        strategy_execution_binding_id="exact-binding",
        connector_id="connector-main" if not sub else "connector-sub",
        signed_provider_uid="12345678",
        generation_id="exact-private-generation",
        exchange_position_key=position.exchange_position_key,
        symbol=symbol, position_idx=0,
        observed_at=AT + timedelta(milliseconds=4),
        source_ref="bybit:signed-private:exact-account",
        position=raw, tick_size=D("0.01"),
        pending_exit_mutation=False,
    )
    return position, plan, state, cursor, private, native_price


def _request(*, direction: TradeDirection = TradeDirection.LONG) -> ExecutionRequest:
    return ExecutionRequest(
        execution_request_id="request-1",
        strategy_attempt_id="attempt-1",
        entry_decision_id="decision-1",
        signal_id="sig-1",
        strategy_id="strategy-a",
        strategy_version="2.0",
        strategy_config_fingerprint="strategy-fp",
        entry_plan_fingerprint="entry-fp",
        exit_plan_fingerprint="exit-fp",
        capital_reservation_id="cap-test-1",
        exchange_position_slot_claim_id="slot-test-1",
        position_mode_state_ref="pmode-test-1",
        strategy_execution_binding_id="binding-test-1",
        execution_leg="PRIMARY",
        trading_account_id="ta-test-1",
        symbol="UNIUSDT",
        direction=direction,
        requested_at=NOW,
        payload=FrozenPolicy.from_mapping(
            {
                "capital_policy": {
                    "require_capacity": True,
                    "requested_amount": "10",
                    "amount_currency": "USDT",
                    "leverage": 2,
                    "capacity_max_age_seconds": 15,
                    "capacity_min_quality": "GOOD",
                },
                "entry_plan_fingerprint": "entry-fp",
                "signal_fact": {
                    "fact_id": "fact-1",
                    "event_kind": "TOUCH",
                    "symbol": "UNIUSDT",
                    "direction": direction.value,
                    "observed_at": NOW.isoformat(),
                    "event_at": NOW.isoformat(),
                    "received_at": NOW.isoformat(),
                    "source_refs": ["source-1"],
                    "attributes": {"entry_price": "7.50", "price": "7.49"},
                },
            }
        ),
    )


def _bundle(*, enabled: bool = True, limit: bool = False) -> BridgePolicyBundle:
    execution_policy: dict[str, object] = {
        "order_type": "LIMIT_OFFSET" if limit else "MARKET",
        "reference_value_path": "fact.entry_price",
        "max_request_age_seconds": 30,
    }
    if limit:
        execution_policy.update(
            {
                "entry_offset_pct": "0.20",
                "entry_limit_ttl_seconds": 45,
                "time_in_force": "POST_ONLY",
            }
        )
    capital = {
        "require_capacity": True,
        "requested_amount": "10",
        "amount_currency": "USDT",
        "leverage": 2,
        "capacity_max_age_seconds": 15,
        "capacity_min_quality": "GOOD",
    }
    identity = {
        "strategy_id": "strategy-a",
        "strategy_version": "2.0",
        "strategy_config_fingerprint": "strategy-fp",
    }
    return BridgePolicyBundle(
        strategy_card={
            **identity,
            "entry_policy": {"execution_policy": execution_policy},
            "capital_policy": capital,
            "lifecycle_policy": {
                "emergency_policy": {
                    "enabled": True,
                    "on_fault": "POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION",
                    "action": "FAIL_CLOSED_ONLY",
                    "reconciliation_required": True,
                }
            },
        },
        entry_plan={**identity, "entry_plan_fingerprint": "entry-fp"},
        exit_plan={
            **identity,
            "exit_plan_fingerprint": "exit-fp",
            "protection_policy": {
                "initial_protection": {
                    "stop_loss_pct": "1.00",
                    "take_profit_pct": "3.00",
                    "trigger_by": "LastPrice",
                    "tpsl_mode": "Full",
                }
            },
            "emergency_policy": {
                "enabled": True,
                "on_fault": "POSITION_WITHOUT_CONFIRMED_INITIAL_PROTECTION",
                "action": "FAIL_CLOSED_ONLY",
                "reconciliation_required": True,
            },
        },
        activation={
            **identity,
            "activation_id": "activation-1",
            "enabled": enabled,
        },
    )


def _market(mirror_type, *, trades: int = 2):
    now = datetime.now(UTC).replace(microsecond=0)
    fill = now - timedelta(milliseconds=250)
    mirror = mirror_type(("LTCUSDT",), retention_seconds=600)
    mirror.start_epoch(now - timedelta(seconds=2))
    for n in range(trades):
        market_at = now - timedelta(milliseconds=160 - n * 50)
        mirror.record_message({
            "topic": "publicTrade.LTCUSDT",
            "data": [{
                "s": "LTCUSDT", "i": f"real-native-{n}",
                "seq": 500 + n, "T": int(market_at.timestamp() * 1000),
                "S": "Buy", "p": str(100 + n / 10), "v": "0.05",
            }],
        }, received_at=market_at + timedelta(milliseconds=5))
    pos, *_ = _scope()
    pos = replace(
        pos, fill_at=fill,
        initial_protection_confirmed_at=fill + timedelta(milliseconds=5),
    )
    return mirror, pos, now


class Cursor:
    def __init__(self, value: object):
        self.value = value

    def fetchone(self) -> object:
        return self.value

    def fetchall(self) -> object:
        return self.value


class FakePG:
    def __init__(self) -> None:
        self.isolation = "repeatable read"
        self.readonly = "on"
        self.sessions = [(SOURCE_SESSION, RELEASE)]
        self.original_matches = 1
        self.closed_matches = 1
        self.calls: list[str] = []
        native: dict[str, dict[str, object]] = {}
        candles: dict[str, dict[str, str]] = {}
        refs: dict[str, dict[str, dict[str, str]]] = {}
        quality: dict[str, dict[str, dict[str, object]]] = {}
        for symbol in SYMS:
            instrument = bybit_instrument_id("linear", symbol)
            native[symbol] = {
                "instrument_id": instrument,
                "frame_number": 123,
                "frame_index": 1,
                "exchange_sequence": 456,
                "exec_id": "provider-row-" + symbol,
                "accepted_at": PUBLICATION_AT.isoformat(),
            }
            candles[symbol] = dict(CLOSES)
            refs[instrument] = {
                tf: {
                    "closed_at": stamp,
                    "timeframe": tf,
                    "market_source_id": BYBIT_PUBLIC_MARKET_SOURCE_ID,
                    "instrument_id": instrument,
                    "external_symbol": symbol,
                    "product_category": "LINEAR",
                }
                for tf, stamp in CLOSES.items()
            }
            quality[instrument] = {
                tf: {
                    "status": "LAST_CLOSED_OBSERVED_WINDOW_UNVERIFIED",
                    "required": True,
                    "history_window": "NOT_VERIFIED",
                    "freshness_seconds": TTL[tf],
                }
                for tf in CLOSES
            }
        self.publication: tuple[object, ...] = (
            1234, SOURCE_SESSION, RELEASE, PUBLICATION_AT, "WATERMARKS_ONLY", native,
            candles, refs, quality,
        )

    def execute(self, sql: str, params: object = ()) -> Cursor:
        self.calls.append(sql)
        assert sql.lstrip().upper().startswith(("SELECT", "SHOW"))
        if sql == "SHOW transaction_isolation":
            return Cursor((self.isolation,))
        if sql == "SHOW transaction_read_only":
            return Cursor((self.readonly,))
        if "FROM analytics.native_public_trade_source_sessions" in sql:
            assert params == (BYBIT_PUBLIC_MARKET_SOURCE_ID,)
            return Cursor(self.sessions)
        if "FROM analytics.market_publications" in sql:
            return Cursor(self.publication)
        if "FROM analytics.native_public_trade_source_events" in sql:
            return Cursor((self.original_matches,))
        if "FROM analytics.closed_candles_effective" in sql:
            return Cursor((self.closed_matches,))
        raise AssertionError("unexpected SQL")


def _position_replay(provider_module, sub, protected):
    position, plan, *_ = _scope(sub=sub)
    fields = (
        "account_ref", "exchange_position_key", "position_idx", "strategy_id",
        "strategy_version", "strategy_config_fingerprint", "strategy_activation_id",
        "signal_id", "strategy_attempt_id", "entry_decision_id", "entry_execution_request_id",
        "entry_plan_fingerprint", "exit_plan_fingerprint", "entry_command_id", "symbol",
        "actual_avg_fill", "actual_qty", "fill_at", "strategy_execution_binding_id",
        "execution_leg", "trading_account_id", "identity_status",
    )
    row = {key: getattr(position, key) for key in fields}
    row.update({
        "position_id": position.strategy_position_id, "state": "OPEN", "side": "Buy",
        "initial_protection_confirmed_at": (
            position.initial_protection_confirmed_at if protected else None
        ),
        "exit_plan_version": plan.exit_plan_version, "current_position_payload": None,
        "plan_json": {
            "strategy_id": plan.strategy_id, "strategy_version": plan.strategy_version,
            "strategy_config_fingerprint": plan.strategy_config_fingerprint,
            "exit_plan_fingerprint": plan.exit_plan_fingerprint,
            "exit_policy": plan.exit_policy.to_dict(),
            "protection_policy": plan.protection_policy.to_dict(),
            "emergency_policy": plan.emergency_policy.to_dict(),
        },
    })

    class DB:
        def execute(self, sql, params):
            if "JOIN strategy_entry.exit_plans" in sql:
                assert params == (position.strategy_position_id,)
                return SimpleNamespace(fetchone=lambda: row)
            assert "FROM runtime.position_ownership" in sql
            assert params == (position.symbol, position.trading_account_id)
            return SimpleNamespace(fetchall=lambda: [row])

    provider = provider_module.P90RealPositionProvider(DB(), account_by_strategy={
        MAIN_ID: "ta-main", SUB_ID: "ta-sub",
    })
    if protected:
        assert provider(position.symbol) == ((position, plan),)
    else:
        with _raises(provider_module.P90RealPositionOwnershipUnverified, "PROTECTION"):
            provider(position.symbol)


def _postfill_replay(broker, client, mirror_type, fault):
    mirror, position, now = _market(mirror_type)
    position = replace(
        position, trading_account_id=ACCOUNT_MAIN,
        exchange_position_key=exchange_position_key(ACCOUNT_MAIN, position.symbol, 0),
    )
    window = broker.build_source_window(
        mirror=mirror, position=position, source_commit=SHA,
        source_epoch_id=EPOCH, evidence_epoch_id=EPOCH, at=now,
    )

    class Stream:
        data = b""

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def settimeout(self, _timeout):
            pass

        def connect(self, address):
            assert address == broker._ADDRESS

        def sendall(self, frame):
            incoming = Stream()
            incoming.data = frame
            request = broker._receive(incoming)
            position_id, account, symbol, nonce = broker.checked_request(
                request, source_epoch_id=EPOCH,
            )
            assert (position_id, account, symbol) == (
                position.strategy_position_id, ACCOUNT_MAIN, position.symbol,
            )
            body = {"version": 1, "status": "VERIFIED", "nonce": nonce,
                    "position_id": position_id, "trading_account_id": account,
                    "source_epoch_id": EPOCH, "window": broker.window_to_wire(window)}
            if fault == "nonce":
                body["nonce"] = "0" * 32
            elif fault == "account":
                body["trading_account_id"] = ACCOUNT_SUB
            elif fault == "epoch":
                body["source_epoch_id"] = "p90-real-epoch-" + "c" * 40
            elif fault == "stale":
                body["window"]["covered_through"] = (now - timedelta(seconds=10)).isoformat()
            elif fault == "gap":
                body["window"]["complete_native_window"] = False
            elif fault == "blocked":
                body.pop("window")
                body.update(status="BLOCKED", reason_code="P90_REAL_MARKET_SOURCE_UNVERIFIED")
            self.data = broker._frame(body)

        def recv(self, size):
            result, self.data = self.data[:size], self.data[size:]
            return result

    client.socket = SimpleNamespace(AF_UNIX=1, SOCK_STREAM=1, socket=lambda *_: Stream())
    client.peer_same_runtime_uid = lambda _: True
    kwargs = dict(position=position, source_epoch_id=EPOCH, source_commit=SHA)
    if fault == "none":
        assert client.read_real_postfill_source_window(**kwargs) == window
    else:
        with _raises(client.P90RealPostfillSourceClientUnverified):
            client.read_real_postfill_source_window(**kwargs)


def _entry_replay(raw, private, bridge, account, sub):
    prepared = bridge.prepare_runtime_entry_command(
        replace(_request(), trading_account_id=account,
                execution_request_id="request-sub" if sub else "request-main"),
        _bundle(), now=NOW + timedelta(seconds=1),
    )
    calls = []
    states = []

    class DB:
        def __init__(self, fault):
            self.fault = fault

        def execute(self, sql, params):
            calls.append((sql, params))
            if "INSERT INTO runtime.trade_commands" in sql:
                assert params[-1] == account and params[0] == prepared.command_id
                assert json.loads(params[2]) == prepared.payload
                row = None if self.fault == "collision" else (prepared.command_id,)
                return SimpleNamespace(fetchone=lambda: row)
            if "FROM runtime.trade_commands" in sql:
                assert params == (prepared.command_id,)
                row = {"command_type": "entry", "symbol": prepared.symbol,
                       "payload_json": json.dumps(prepared.payload),
                       "strategy_execution_binding_id": prepared.strategy_execution_binding_id,
                       "execution_leg": prepared.execution_leg,
                       "trading_account_id": ACCOUNT_MAIN if sub else ACCOUNT_SUB,
                       "identity_status": "PROVEN"}
                return SimpleNamespace(fetchone=lambda: row)
            if "INSERT INTO strategy_entry.execution_dispatches" in sql:
                assert params[2] == prepared.command_id
                return SimpleNamespace()
            assert "UPDATE runtime.capital_reservations" in sql
            assert "state='RESERVED'" in sql and "clock_timestamp()" in sql
            assert params == (prepared.capital_reservation_id,)
            return SimpleNamespace(rowcount=0 if self.fault == "expired" else 1)

    dispatch = _function(raw, "_dispatch_id", {"fingerprint": fingerprint})
    publish = _function(raw, "_publish_command", {
        "json": json, "ExecutionRequest": ExecutionRequest, "FrozenPolicy": FrozenPolicy,
        "_dispatch_id": dispatch, "canonical_json": canonical_json,
        "_record_request_state": lambda _db, request, **kw: states.append(
            (request.trading_account_id, kw["state"])),
    })
    publish(DB(None), prepared, now=NOW)
    assert states == [(account, "REQUEST_DISPATCHED")] and len(calls) == 3
    with _raises(RuntimeError, "collision"):
        publish(DB("collision"), prepared, now=NOW)
    with _raises(RuntimeError, "expired"):
        publish(DB("expired"), prepared, now=NOW)
    assert len(states) == 1
    worker = _definition(private, "command_worker_loop")
    queries = [node.args[0].value for node in ast.walk(worker)
               if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr == "execute" and node.args
               and isinstance(node.args[0], ast.Constant)
               and isinstance(node.args[0].value, str)
               and "SELECT command_id,command_type,symbol,payload_json" in node.args[0].value
               and "WHERE state='queued'" in node.args[0].value]
    assert len(queries) == 1
    assert "trading_account_id=%s" in queries[0] and "identity_status='PROVEN'" in queries[0]


def _exit_replay(private, bridge, safety, sub):
    position, _, _, _, _, _ = _scope(sub=sub)
    account = ACCOUNT_SUB if sub else ACCOUNT_MAIN
    position = replace(position, trading_account_id=account,
                       exchange_position_key=exchange_position_key(account, position.symbol, 0))
    request = ExitExecutionRequest(
        execution_request_id="fixture-exit", exit_decision_id="decision",
        strategy_position_id=position.strategy_position_id, strategy_id=position.strategy_id,
        strategy_version=position.strategy_version,
        strategy_config_fingerprint=position.strategy_config_fingerprint,
        exit_plan_fingerprint=position.exit_plan_fingerprint, account_ref=position.account_ref,
        exchange_position_key=position.exchange_position_key, position_idx=0,
        symbol=position.symbol, direction=position.direction,
        action_kind=ExitActionKind.SET_TRAILING,
        requested_mutation=FrozenPolicy.from_mapping({
            "distance": "0.35", "active_price": "100.50", "tpsl_mode": "Full",
        }), requested_at=AT, expires_at=AT + timedelta(seconds=5),
        strategy_execution_binding_id=position.strategy_execution_binding_id,
        execution_leg=position.execution_leg, trading_account_id=account, identity_status="PROVEN",
    )
    prepared = bridge.prepare_runtime_exit_command(request, position, now=AT)
    owner = (position.strategy_position_id, position.account_ref, position.exchange_position_key,
             0, position.strategy_id, position.strategy_version,
             position.strategy_config_fingerprint, position.exit_plan_fingerprint,
             position.symbol, "Buy", "OPEN")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return AT + timedelta(milliseconds=20)

    class DB:
        def __init__(self, fault):
            self.fault = fault

        def execute(self, sql, params):
            if "FROM runtime.position_ownership" in sql:
                assert params == (position.strategy_position_id, account)
                result = owner
            elif "FROM strategy_exit.exit_decisions" in sql:
                result = ("foreign" if self.fault == "decision" else "decision", "observation")
            else:
                assert "FROM strategy_exit.exit_observations" in sql
                result = ("foreign" if self.fault == "observation" else "observation",)
            return SimpleNamespace(fetchone=lambda: result)

    read = _function(private, "_universal_exit_position", {
        "datetime": Clock, "UTC": UTC, "Decimal": Decimal, "TRADING_ACCOUNT_ID": account,
        "p90_real_exchange_position_key": safety.p90_real_exchange_position_key,
    })
    signed = {"positionIdx": 0, "side": "Buy", "size": "0.1"}
    args = dict(symbol=position.symbol, positions_payload={"result": {"list": [signed]}})
    assert read(DB(None), payload=prepared.payload, **args) == signed
    for fault in ("decision", "observation"):
        with _raises(RuntimeError, "SUPERSEDED"):
            read(DB(fault), payload=prepared.payload, **args)
    foreign = dict(prepared.payload, trading_account_id=ACCOUNT_MAIN if sub else ACCOUNT_SUB)
    with _raises(safety.P90RealExchangeSafetyBlock, "EXACT_ACCOUNT"):
        read(DB(None), payload=foreign, **args)
    expired = dict(prepared.payload, expires_at=AT.isoformat())
    with _raises(RuntimeError, "REQUEST_EXPIRED"):
        read(DB(None), payload=expired, **args)
    with _raises(RuntimeError, "EXCHANGE_POSITION_NOT_FOUND"):
        read(DB(None), payload=prepared.payload, symbol=position.symbol,
             positions_payload={"result": {"list": []}})


def _native_replay(reader, owner):
    args = dict(observed_at=OBSERVED, accepted_producer_commits=frozenset({RELEASE}),
                max_publication_age=timedelta(seconds=5), symbols=("LTCUSDT",), intervals=("5",))
    pin = reader.read_entry_publication_pin(FakePG(), **args)
    assert pin.publication_id == 1234 and pin.producer_release_commit == RELEASE
    assert pin.native_watermarks["LTCUSDT"]["exec_id"] == "provider-row-LTCUSDT"
    assert set(pin.closed_refs["LTCUSDT"]) == {"5"}
    db = FakePG()
    db.original_matches = 0
    with _raises(reader.EntryPublicationUnavailable):
        reader.read_entry_publication_pin(db, **args)
    for overrides in (
        {"accepted_producer_commits": frozenset({"f" * 40})},
        {"observed_at": OBSERVED + timedelta(seconds=60)},
    ):
        with _raises(reader.EntryPublicationUnavailable):
            reader.read_entry_publication_pin(FakePG(), **{**args, **overrides})
    settles = _function(owner, "_pinned_closed_5m_is_settling",
                        {"datetime": datetime, "timedelta": timedelta})
    boundary = datetime.fromisoformat(pin.closed_refs["LTCUSDT"]["5"])
    for age in (0, 14, 15):
        point = replace(pin, as_of_second=boundary + timedelta(seconds=age))
        assert settles(point, "LTCUSDT") == (age < 15)


def replay(sources):
    """Execute exact installed code on synthetic inputs; never call a live endpoint."""
    loaded = []
    outcomes = {}

    def load(component, path, package, name):
        return _module(sources[component, path], package, name, loaded)

    try:
        private = sources["PRIVATE_RUNTIME", _PRIVATE]
        for sub, component in ((False, "ENTRY_MAIN"), (True, "ENTRY_SUB")):
            bridge = load(component, _EL + "execution_bridge.py",
                          "bybit_workbench.universal_entry", component.lower())
            _entry_replay(sources[component, _ENTRY], private, bridge,
                          ACCOUNT_SUB if sub else ACCOUNT_MAIN, sub)
            outcomes["entry-sub-command" if sub else "entry-main-command"] = "PASS_SYNTHETIC"
        bridge = load("EXIT", _XL + "execution_bridge.py",
                      "bybit_workbench.universal_exit", "exit_bridge")
        safety = load("PRIVATE_RUNTIME", _XL + "p90l90_exchange_safety.py",
                      "bybit_workbench.universal_exit", "private_safety")
        for sub in (False, True):
            _exit_replay(private, bridge, safety, sub)
        outcomes["exit-command"] = "PASS_SYNTHETIC"
        loader = load("EXIT", _XL + "loader.py", "bybit_workbench.universal_exit", "loader")
        provider = load("EXIT", _XL + "p90l90_real_position_provider.py",
                        "bybit_workbench.universal_exit", "position")
        provider.load_exit_binding = loader.load_exit_binding
        # Fail explicitly on the historical omission, without obscuring the
        # other five replay results or pretending the installed bytes are fixed.
        try:
            for sub in (False, True):
                for protected in (True, False):
                    _position_replay(provider, sub, protected)
        except AssertionError:
            outcomes["private-position"] = "BLOCKED_POSITION_PLAN_REPLAY"
        else:
            outcomes["private-position"] = "PASS_SYNTHETIC"
        outcomes.update(_exit_market_replay(sources, load))
        return outcomes
    finally:
        for name in reversed(loaded):
            sys.modules.pop(name, None)



def _exit_market_replay(sources, load):
    outcomes = {}
    ipc_path = _XL + "p90l90_real_private_ipc.py"
    # Exercise each endpoint with its own reviewed wire helpers.
    exit_ipc = load("EXIT", ipc_path, "bybit_workbench.universal_exit", "exit_wire")
    market_ipc = load("MARKET_SOURCE", ipc_path, "bybit_workbench.universal_exit", "market_wire")
    mirror = load("MARKET_SOURCE", _EL + "trade_mirror.py",
                  "bybit_workbench.universal_entry", "mirror")
    broker = load("MARKET_SOURCE", _BROKER, "operations.monitoring", "broker")
    client = load("EXIT", _CLIENT, "operations.connectivity", "client")
    for module, ipc in ((broker, market_ipc), (client, exit_ipc)):
        module._frame = ipc._frame
        module._receive = ipc._receive
    for fault in ("none", "nonce", "account", "epoch", "stale", "gap", "blocked"):
        _postfill_replay(broker, client, mirror.PublicTradeMirrorBuffer, fault)
    outcomes["postfill-source"] = "PASS_SYNTHETIC"
    reader = load("EXIT", _ML + "entry_publication_reader.py",
                  "bybit_workbench.market_data", "native_reader")
    _native_replay(reader, sources["EXIT", _OWNER])
    outcomes["native-mfe-closed5m"] = "PASS_SYNTHETIC"
    return outcomes


def replay_exit_market(sources):
    """Two-lane candidate replay, not a full registry shadow."""
    loaded = []

    def load(component, path, package, name):
        return _module(sources[component, path], package, name, loaded)

    try:
        return _exit_market_replay(sources, load)
    finally:
        for name in reversed(loaded):
            sys.modules.pop(name, None)

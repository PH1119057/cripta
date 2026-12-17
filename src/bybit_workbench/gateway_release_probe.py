"""Fresh signed safety and shared read-only production publication proof."""
from __future__ import annotations

import concurrent.futures
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bybit_workbench.component_identity_planner import DIGEST, SHA, digest, require
from bybit_workbench.gateway_delta_865 import INDEX_DEF, ROOTS
from bybit_workbench.gateway_live_components import GLOBAL, MARKET

ACCOUNTS = {
    "MAIN": ("ta-2122c81ecff14f3b85b102db605212f7", "ac-ed73de20410548d6841aeafa5f196f70"),
    "SUB": ("ta-853ac5fcd58185697396d33cd57459fa", "ac-ec57819f875f1bfd929a382d6dc8a125"),
}
DSN = "dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5"
OPTIONS = "-c default_transaction_read_only=on -c statement_timeout=3000 -c lock_timeout=1000"
SYMBOLS = ("LTCUSDT", "INJUSDT", "DOTUSDT", "ARBUSDT", "APTUSDT")
READER = "src/bybit_workbench/market_data/entry_publication_reader.py"


def safety_snapshot() -> dict[str, Any]:
    import psycopg  # type: ignore[import-not-found]

    from bybit_workbench.universal_exit.p90l90_real_private_ipc import P90PrivateProofClient

    proofs = {}
    for label, (account, connector) in ACCOUNTS.items():
        proof = P90PrivateProofClient(account=account, connector=connector).read_flat_account()
        require(proof.trading_account_id == account
                and proof.source_ref == "bybit:signed-flat-linear-usdt:exact-account"
                and proof.open_positions == proof.open_orders == proof.pending_commands == 0,
                "GATEWAY_SIGNED_NOT_FLAT:" + label)
        proofs[label] = proof
    now = datetime.now(UTC)
    signed = {}
    for label, proof in proofs.items():
        require(0 <= (now - proof.observed_at).total_seconds() <= 15,
                "GATEWAY_SIGNED_STALE:" + label)
        signed[label] = {"account": proof.trading_account_id, "state": "FLAT",
                         "observed_at": proof.observed_at.isoformat(),
                         "uid_sha256": digest(proof.signed_uid.encode()),
                         "open_positions": 0, "open_orders": 0, "pending_commands": 0}
    with psycopg.connect(DSN, options=OPTIONS) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        require(db.execute("SELECT session_user,current_user").fetchone() ==
                ("cripta", "cripta"), "GATEWAY_DB_ACTOR")
        require(db.execute("SHOW transaction_read_only").fetchone() == ("on",),
                "GATEWAY_DB_READONLY")
        require(db.execute("SELECT enabled FROM control.execution_gates "
                           "WHERE mode='mainnet'").fetchone() == (False,), "GATEWAY_MAINNET_GATE")
        queries = {
            "permissions": "SELECT count(*) FROM strategy_entry.execution_permissions "
                           "WHERE enabled=true",
            "arms": "SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'",
            "account_arms": "SELECT count(*) FROM control.account_live_arm_sessions "
                            "WHERE state='ACTIVE'",
            "commands": "SELECT count(*) FROM runtime.trade_commands "
                        "WHERE state IN ('queued','running')",
        }
        counts = {}
        for name, query in queries.items():
            row = db.execute(query).fetchone()
            require(row == (0,), "GATEWAY_SAFETY:" + name)
            counts[name] = 0
        consumers = {}
        for label, (account, connector) in ACCOUNTS.items():
            row = db.execute("SELECT account_connector_id,release_commit,state,observed_at "
                             "FROM runtime.entry_consumer_health WHERE trading_account_id=%s",
                             (account,)).fetchone()
            require(row is not None and tuple(row[:3]) == (connector, GLOBAL, "READY"),
                    "GATEWAY_CONSUMER:" + label)
            require(0 <= (datetime.now(UTC) - row[3]).total_seconds() <= 8,
                    "GATEWAY_CONSUMER_STALE:" + label)
            consumers[label] = {"account": account, "connector": connector, "cohort": GLOBAL,
                                "state": "READY", "observed_at": row[3].isoformat()}
        db.rollback()
    status = {}
    for label, file, field, stamp, commit, state, max_age in (
        ("observer", "/var/lib/cripta/universal_entry_observer/status.json", "source_commit",
         "updated_at", ROOTS["OBSERVER"].name, "R06_PG_NO_ORDER_SOURCE_ONLY", 15),
        ("exit", "/var/lib/cripta-p90-r06-exit/status.json", "release_commit",
         "observed_at", GLOBAL, "P90_R06_EXIT_OWNER_READY_FLAT", 5),
    ):
        row = json.loads(Path(file).read_text())
        observed = datetime.fromisoformat(row[stamp])
        require(row[field] == commit and row["state"] == state
                and 0 <= (datetime.now(UTC) - observed).total_seconds() <= max_age,
                "GATEWAY_STATUS_NOT_READY:" + label)
        require((row.get("observer_ready") is True if label == "observer" else
                 row.get("error") is None and row.get("result") == state),
                "GATEWAY_STATUS_NOT_READY:" + label)
        status[label] = {"state": state, "commit": commit, "observed_at": observed.isoformat()}
    result = {"checked_at": datetime.now(UTC).isoformat(), "signed": signed,
              "consumers": consumers, "status": status, "mainnet": False, **counts}
    validate_safety_snapshot(result)
    return result


def validate_safety_snapshot(row: dict[str, Any], *, historical: bool = False) -> None:
    require(set(row) == {"checked_at", "signed", "consumers", "status", "mainnet",
                         "permissions", "arms", "account_arms", "commands"}
            and row["mainnet"] is False and all(type(row[k]) is int and row[k] == 0
                for k in ("permissions", "arms", "account_arms", "commands")),
            "GATEWAY_SAFETY_SCHEMA")
    at = datetime.fromisoformat(row["checked_at"])
    require(at.tzinfo is not None and at <= datetime.now(UTC), "GATEWAY_SAFETY_TIMESTAMP")

    def fresh(stamp: str, ttl: int) -> bool:
        observed = datetime.fromisoformat(stamp)
        return observed.tzinfo is not None and 0 <= (at - observed).total_seconds() <= ttl

    require(set(row["signed"]) == set(row["consumers"]) == set(ACCOUNTS),
            "GATEWAY_SAFETY_ACCOUNTS")
    for label, (account, connector) in ACCOUNTS.items():
        signed = row["signed"][label]
        consumer = row["consumers"][label]
        require(set(signed) == {"account", "state", "observed_at", "uid_sha256",
                               "open_positions", "open_orders", "pending_commands"}
                and signed["account"] == account and signed["state"] == "FLAT"
                and DIGEST.fullmatch(signed["uid_sha256"]) is not None
                and all(type(signed[k]) is int and signed[k] == 0 for k in
                        ("open_positions", "open_orders", "pending_commands"))
                and fresh(signed["observed_at"], 15), "GATEWAY_SIGNED_RECEIPT:" + label)
        require(set(consumer) == {"account", "connector", "cohort", "state", "observed_at"}
                and consumer["account"] == account and consumer["connector"] == connector
                and consumer["cohort"] == GLOBAL and consumer["state"] == "READY"
                and fresh(consumer["observed_at"], 8), "GATEWAY_CONSUMER_RECEIPT:" + label)
    require(set(row["status"]) == {"observer", "exit"}, "GATEWAY_SAFETY_STATUS_SET")
    for label, state, commit, ttl in (
        ("observer", "R06_PG_NO_ORDER_SOURCE_ONLY", ROOTS["OBSERVER"].name, 15),
        ("exit", "P90_R06_EXIT_OWNER_READY_FLAT", GLOBAL, 5),
    ):
        status = row["status"][label]
        commit_ok = (SHA.fullmatch(status.get("commit", "")) is not None
                     if historical and label == "observer" else
                     status.get("commit") == commit)
        require(set(status) == {"state", "commit", "observed_at"}
                and status["state"] == state and commit_ok
                and fresh(status["observed_at"], ttl), "GATEWAY_STATUS_RECEIPT:" + label)


def compatibility_snapshot() -> dict[str, Any]:
    import psycopg

    root = Path(sys.prefix).resolve().parent
    program = """import dataclasses,hashlib,json,sys
from datetime import datetime,timedelta
from pathlib import Path
import psycopg
from psycopg import sql
sys.path.insert(0,sys.argv[1]+'/src')
from bybit_workbench.market_data import entry_publication_reader as reader
path,snap,stamp,session,producer=sys.argv[1:]
with psycopg.connect('dbname=cripta user=cripta host=/var/run/postgresql connect_timeout=5',
    options='-c default_transaction_read_only=on -c statement_timeout=3000',
    autocommit=True) as db:
    db.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
    db.execute(sql.SQL('SET TRANSACTION SNAPSHOT {}').format(sql.Literal(snap)))
    assert db.execute('SHOW transaction_read_only').fetchone()==('on',)
    pin=reader.read_entry_publication_pin(db,observed_at=datetime.fromisoformat(stamp),
        accepted_producer_commits=frozenset({producer}),max_publication_age=timedelta(seconds=5),
        symbols=('LTCUSDT','INJUSDT','DOTUSDT','ARBUSDT','APTUSDT'),intervals=('5','15'))
    assert pin.source_session_id==session
    raw=json.dumps(dataclasses.asdict(pin),sort_keys=True,default=str,separators=(',',':')).encode()
    print(json.dumps({'publication_id':pin.publication_id,
        'pin_digest':hashlib.sha256(raw).hexdigest(),
        'root':str(Path(sys.prefix).resolve().parent),
        'reader_sha256':hashlib.sha256(Path(reader.__file__).read_bytes()).hexdigest(),
        'closed_scopes':sum(len(x) for x in pin.closed_refs.values())}))
    db.execute('ROLLBACK')
"""
    with psycopg.connect(DSN, options=OPTIONS, autocommit=True) as db:
        db.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snap, now = db.execute("SELECT pg_export_snapshot(),clock_timestamp()").fetchone()
        sessions = db.execute("SELECT source_session_id,producer_release_commit "
                              "FROM analytics.native_public_trade_source_sessions "
                              "WHERE state='ACTIVE'").fetchall()
        require(len(sessions) == 1 and sessions[0][1] == MARKET, "GATEWAY_PIN_PRODUCER")
        index = db.execute("SELECT pg_get_indexdef(indexrelid),indisvalid,indisready,indislive "
                           "FROM pg_index WHERE indexrelid=to_regclass("
                           "'runtime.ix_account_state_generations_proven_terminal_account_started')"
                           ).fetchone()
        require(index == (INDEX_DEF, True, True, True), "GATEWAY_PIN_INDEX")
        # Invoke independent interpreters with an identical exported snapshot.
        def run_reader(item: tuple[str, Path]) -> tuple[str, dict[str, Any]]:
            label, path = item
            raw = subprocess.check_output([str(path / ".venv/bin/python"), "-I", "-B", "-c",
                program, str(path), snap, now.isoformat(), sessions[0][0], MARKET], timeout=12)
            row = json.loads(raw)
            require(row["root"] == str(path) and row["reader_sha256"] ==
                    digest((path / READER).read_bytes()), "GATEWAY_READER_IDENTITY:" + label)
            return label, dict(row)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            readers = dict(executor.map(run_reader, {**ROOTS, "GATEWAY": root}.items()))
        require(len({(v["publication_id"], v["pin_digest"]) for v in readers.values()}) == 1
                and all(v["closed_scopes"] == 10 for v in readers.values()),
                "GATEWAY_PUBLICATION_COMPATIBILITY")
        db.execute("ROLLBACK")
    return {"checked_at": now.isoformat(), "read_only": True, "producer": MARKET,
            "source_session": sessions[0][0], "index_sha256": digest(INDEX_DEF.encode()),
            "readers": readers}


def validate_receipt(row: dict[str, Any], *, root: Path, historical: bool = False) -> None:
    require(set(row) == {"checked_at", "read_only", "producer", "source_session",
                        "index_sha256", "readers"} and row["read_only"] is True
            and row["producer"] == MARKET and row["index_sha256"] == digest(INDEX_DEF.encode()),
            "GATEWAY_COMPATIBILITY_RECEIPT")
    at = datetime.fromisoformat(row["checked_at"])
    require(at.tzinfo is not None and at <= datetime.now(UTC), "GATEWAY_RECEIPT_TIME")
    readers = row["readers"]
    require(set(readers) == set(ROOTS) | {"GATEWAY"}, "GATEWAY_RECEIPT_READERS")
    for label, path in {**ROOTS, "GATEWAY": root}.items():
        r = readers[label]
        recorded_root = Path(r.get("root", ""))
        if historical:
            path_ok = (recorded_root.is_absolute()
                       and SHA.fullmatch(recorded_root.name) is not None
                       and (recorded_root / READER).is_file())
            reader_path = recorded_root / READER
        else:
            path_ok = r.get("root") == str(path)
            reader_path = path / READER
        require(set(r) == {"root", "reader_sha256", "publication_id", "pin_digest",
                           "closed_scopes"} and path_ok and
                SHA.fullmatch(recorded_root.name) is not None and
                r["reader_sha256"] == digest(reader_path.read_bytes())
                and r["closed_scopes"] == 10
                and r["publication_id"] > 0 and DIGEST.fullmatch(r["pin_digest"]) is not None,
                "GATEWAY_RECEIPT_READER:" + label)
    require(len({(r["publication_id"], r["pin_digest"]) for r in readers.values()}) == 1,
            "GATEWAY_RECEIPT_PIN_DRIFT")


def _r06_policy_modules() -> tuple[Path, dict[str, str]]:
    from bybit_workbench.universal_entry import (
        p90l90_real_source_compatibility,
        r06_financial_promotion,
    )

    root = Path(__file__).resolve().parents[2]
    policy_files: dict[str, str] = {}
    for module in (r06_financial_promotion, p90l90_real_source_compatibility):
        require(module.__file__ is not None, "GATEWAY_R06_IMPORTED_MODULE_MISSING")
        assert module.__file__ is not None
        expected = root / "src/bybit_workbench/universal_entry" / (module.__name__.split(".")[-1]
                                                                 + ".py")
        actual = Path(module.__file__).resolve()
        require(actual == expected and actual.is_file(), "GATEWAY_R06_IMPORTED_MODULE_DRIFT")
        policy_files[actual.relative_to(root).as_posix()] = digest(actual.read_bytes())
    return root, policy_files


def _r06_read(db: Any) -> None:
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    require(db.execute("SHOW transaction_read_only").fetchone() == ("on",),
            "GATEWAY_R06_PROBE_READONLY")
    require(db.execute("SELECT session_user,current_user").fetchone()
            == ("cripta", "cripta"), "GATEWAY_R06_PROBE_ACTOR")
    require(db.execute("SELECT enabled FROM control.execution_gates "
                       "WHERE mode='mainnet'").fetchone() == (False,),
            "GATEWAY_R06_PROBE_MAINNET")


def r06_candidate_source_snapshot() -> dict[str, Any]:
    """Candidate bytes may read a proven source; they cannot invent a baseline."""
    import psycopg

    from bybit_workbench.universal_entry import r06_financial_promotion as promotion

    root, files = _r06_policy_modules()
    with psycopg.connect(DSN, options=OPTIONS) as db:
        _r06_read(db)
        now = datetime.now(UTC)
        scopes = {}
        for label, (account, _) in ACCOUNTS.items():
            route = promotion._route_bundle(db, trading_account_id=account, now=now)
            require(route is not None, "GATEWAY_R06_ACCOUNT_ROUTE:" + label)
            assert route is not None
            bundle, _ = route
            source = promotion._r06_checkpoint(
                db, bundle=bundle, loaded_release_commit=GLOBAL, lock=False)
            scopes[label] = {"strategy_id": bundle.card.strategy_id,
                             "source_session_id": source[0], "frame_number": source[1],
                             "frame_index": source[2], "last_publication_id": source[3]}
        require(len({row["source_session_id"] for row in scopes.values()}) == 1,
                "GATEWAY_R06_CANDIDATE_SOURCE_SESSION")
        db.rollback()
    return {"checked_at": now.isoformat(), "read_only": True, "consumer_cohort": GLOBAL,
            "policy_root": str(root), "policy_files": files, "scopes": scopes}


def r06_baseline_snapshot() -> dict[str, Any]:
    """Only accept baselines written by the two actually loaded account owners."""
    import time

    import psycopg

    from bybit_workbench.gateway_live_components import (
        ENTRY_R06_ROOT,
        R06_POLICY_COMMIT,
        observe_components,
    )
    from bybit_workbench.universal_entry.r06_financial_promotion import (
        R06FinancialPromotionBlocked,
        require_disarmed_baseline,
    )

    root, policy_files = _r06_policy_modules()
    identities = observe_components()
    consumers = {}
    for owner in ("MAIN_CONSUMER", "SUB_CONSUMER"):
        row = identities[owner]
        require(row.get("component_commit") == R06_POLICY_COMMIT
                and row.get("root") == str(ENTRY_R06_ROOT)
                and row.get("cohort") == GLOBAL
                and all(row["loaded_policy"]["modules"][name]["sha256"] == sha
                        for name, sha in policy_files.items()),
                "GATEWAY_R06_ACTUAL_CONSUMER_POLICY:" + owner)
        consumers[owner] = row["loaded_policy"]
    deadline = time.monotonic() + 30
    while True:
        try:
            with psycopg.connect(DSN, options=OPTIONS) as db:
                _r06_read(db)
                now = datetime.now(UTC)
                result = {
                    label: require_disarmed_baseline(
                        db, trading_account_id=account, loaded_release_commit=GLOBAL, now=now)
                    for label, (account, _) in ACCOUNTS.items()
                }
                db.rollback()
            break
        except R06FinancialPromotionBlocked as exc:
            # The observer may commit a new pin just before an account tails
            # it. Retry only this known race, never weaken exact frame parity.
            if str(exc) != "R06_FINANCIAL_DISARMED_BASELINE_NOT_CURRENT" or (
                time.monotonic() >= deadline
            ):
                raise
            time.sleep(0.25)
    require(len({str(row["source_session_id"]) for row in result.values()}) == 1,
            "GATEWAY_R06_BASELINE_SESSION")
    require(all(0 <= (now - datetime.fromisoformat(str(row["updated_at"]))).total_seconds()
                <= 8 for row in result.values()), "GATEWAY_R06_BASELINE_STALE")
    current = observe_components()
    require(all(current[owner]["loaded_policy"] == proof
                for owner, proof in consumers.items()), "GATEWAY_R06_CONSUMER_CHANGED")
    return {"checked_at": now.isoformat(), "read_only": True,
            "consumer_cohort": GLOBAL, "policy_root": str(ENTRY_R06_ROOT),
            "gateway_policy_root": str(root), "policy_files": policy_files,
            "consumers": consumers, "baselines": result}

def r06_preservation_snapshot() -> dict[str, Any]:
    """Read one consistent snapshot; no repair or baseline write."""
    import psycopg

    with psycopg.connect(DSN, options=OPTIONS) as db:
        _r06_read(db)

        def rows(query: str, params: tuple[Any, ...] = ()) -> list[Any]:
            value = json.loads(json.dumps(db.execute(query, params).fetchall(), default=str))
            if not isinstance(value, list):
                raise RuntimeError("R06_PRESERVE_ROW_SET_INVALID")
            return value

        sessions = rows("SELECT source_session_id,producer_release_commit "
                        "FROM analytics.native_public_trade_source_sessions WHERE state='ACTIVE'")
        require(len(sessions) == 1 and sessions[0][1] == MARKET, "R06_PRESERVE_SOURCE")
        session = sessions[0][0]
        observer = rows(
            "SELECT strategy_id,strategy_version,entry_plan_fingerprint,exit_plan_fingerprint,"
            "source_session_id,producer_release_commit,consumer_release_commit,"
            "bootstrap_publication_id,bootstrap_source_at,frame_number,frame_index,"
            "last_publication_id,last_exec_id FROM "
            "strategy_entry.p90_scoped_native_consumer_checkpoints "
            "WHERE source_session_id=%s ORDER BY strategy_id,strategy_version", (session,))
        require(len(observer) == 2 and all(r[5] == MARKET and r[6] == ROOTS["OBSERVER"].name
                                         for r in observer), "R06_PRESERVE_OBSERVER")
        bridges = rows("SELECT * FROM strategy_entry.p90_r06_checkpoint_release_bridges "
                       "ORDER BY strategy_id,strategy_version,source_session_id,"
                       "consumer_release_commit")
        registrations = rows("SELECT * FROM "
                             "strategy_entry.p90l90_real_source_release_compatibility "
                             "ORDER BY epoch_id,loaded_commit")
        promotion = rows(
            "SELECT trading_account_id,strategy_id,strategy_version,strategy_activation_id,"
            "strategy_execution_binding_id,source_session_id,frame_number,frame_index,"
            "last_publication_id,consumer_release_commit,state,updated_at "
            "FROM strategy_entry.p90_r06_financial_promotion_checkpoints "
            "ORDER BY trading_account_id,strategy_id,strategy_version")
        counts = {table: rows("SELECT count(*) FROM " + table)[0][0] for table in (
            "strategy_entry.execution_requests", "strategy_entry.execution_dispatches",
            "strategy_exit.execution_requests", "strategy_exit.execution_dispatches",
            "runtime.trade_commands")}
        gates = rows("SELECT (SELECT count(*) FROM strategy_entry.execution_permissions "
                     "WHERE enabled=true),(SELECT count(*) FROM control.live_arm_sessions "
                     "WHERE state='ACTIVE'),(SELECT count(*) FROM "
                     "control.account_live_arm_sessions "
                     "WHERE state='ACTIVE'),(SELECT count(*) FROM runtime.trade_commands "
                     "WHERE state IN ('queued','running'))")
        require(gates == [[0, 0, 0, 0]], "R06_PRESERVE_GATES")
        db.rollback()
    return {"session": session, "observer": observer, "bridges": bridges,
            "registrations": registrations, "promotion": promotion,
            "counts": counts, "gates": gates}

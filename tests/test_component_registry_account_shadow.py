"""Fixed account-generation shadow and initial admission regression."""
from __future__ import annotations

import copy
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bybit_workbench.component_compatibility_registry import ActiveSelection, ComponentRelease
from bybit_workbench.p90_component_contracts import PRIVATE_ACCOUNT

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_account_shadow as account  # noqa: E402
import component_registry_backfill as backfill  # noqa: E402
from component_registry_receipts import ReceiptDirectory  # noqa: E402
from component_registry_writer import build_plan  # noqa: E402

NOW = datetime(2026, 12, 10, tzinfo=UTC)


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class DB:
    def __init__(self):
        self.read_only = True
        self.gens = {}
        self.modes = {}
        self.connectors = {}
        for name, (acct, connector, symbols) in account._ROUTES.items():
            ref = "gen-" + name
            refs = {symbol: name + "-" + symbol for symbol in symbols}
            self.gens[acct] = (ref, "COMPLETE", NOW-timedelta(seconds=1), NOW,
                               "BYBIT:UNIFIED", "UNIFIED", "20", "20", "20", 0, 0,
                               refs, "", acct, "PROVEN")
            self.connectors[(ref, acct)] = [(connector, "COMPLETE", "PROVEN")]
            for symbol, mode_ref in refs.items():
                self.modes[(mode_ref, acct, connector)] = [
                    (symbol, "BYBIT:UNIFIED", "LINEAR", "ONE_WAY", 0,
                     NOW-timedelta(seconds=120), NOW-timedelta(seconds=30), "PROVEN"),
                ]

    def execute(self, sql, params=()):
        if sql == "SHOW transaction_isolation":
            return Result([("repeatable read",)])
        if sql == "SHOW transaction_read_only":
            return Result([("on" if self.read_only else "off",)])
        assert sql.lstrip().startswith("SELECT")
        assert "pg_advisory" not in sql and "FOR UPDATE" not in sql
        if "SELECT generation_id,state" in sql:
            row = self.gens.get(params[1])
            return Result([row] if row else [])
        if "SELECT account_connector_id,state" in sql:
            return Result(self.connectors.get(params[:2], []))
        if "FROM runtime.position_mode_states" in sql:
            return Result(self.modes.get(params, []))
        raise AssertionError(sql)


def fixture(monkeypatch):
    import inspect

    from bybit_workbench import account_state_generation as reader

    components = (*account._CONSUMERS, "PRIVATE_RUNTIME")
    members = tuple(backfill.PhysicalMember(
        name, "a"*40, "b"*64, "c"*64, NOW, "d"*64,
        (backfill.ProcessIdentity(name, i+100, "1000"),),
    ) for i, name in enumerate(components))
    releases = {m.component: m.release() for m in members}
    provider = releases["PRIVATE_RUNTIME"]
    consumers = {name: releases[name] for name in account._CONSUMERS}
    provided = (PRIVATE_ACCOUNT.provides(provider),)
    required = tuple(PRIVATE_ACCOUNT.requires(c, "private-account", "PRIVATE_RUNTIME")
                     for c in consumers.values())
    scope = account.account_lanes()
    legacy = {key: "COMPATIBLE" for key in scope}
    generation = "private-account-shadow"
    plan = build_plan(
        generation_id=generation, previous_generation=None,
        selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases.values()),
        provided=provided, required=required, installed_at={name: NOW for name in components},
    )
    # Only the unchanged shared reader is executed. Other synthetic historical
    # source bytes exercise the fixed-blob admission independently.
    shared = Path(inspect.getsourcefile(reader)).read_bytes()
    sources = {key: shared if key[1] == account._ACCOUNT_READER else str(key).encode("ascii")
               for key in account._SOURCE_BLOBS}
    monkeypatch.setattr(account, "_SOURCE_BLOBS",
                        {key: account._blob(raw) for key, raw in sources.items()})
    args = dict(provider=provider, consumers=consumers,
                receipts={name: dict(plan.receipts)[name] for name in consumers},
                installed_sources=sources, reviewed_sources=sources, observed_at=NOW)
    initial = dict(generation_id=generation, inventory=members, provided=provided,
                   required=required, reviewed_lanes=scope, legacy=legacy)
    return DB(), plan, args, initial


def test_account_shadow_requires_all_three_lanes_and_same_snapshot(monkeypatch, tmp_path):
    import os

    db, plan, args, initial = fixture(monkeypatch)
    rows = account.attest_private_account_generation(db, **args)
    assert len(rows) == 3
    # Historical mode freshness is not promoted to a new compatibility veto.
    with pytest.raises(account.AccountShadowBlocked, match="COVERAGE"):
        backfill.build_initial_plan(**initial)
    assert backfill.build_initial_plan(**initial, account_shadow=rows) == plan
    for bad in (rows[:2], rows + rows[:1],
                ({**rows[0], "receipt_sha256": "0"*64}, *rows[1:]),
                ({**rows[0], "activation_authority": True}, *rows[1:])):
        with pytest.raises(account.AccountShadowBlocked):
            backfill.build_initial_plan(**initial, account_shadow=bad)
    different = (copy.deepcopy(rows[0]), *rows[1:])
    different[0]["accounts"]["ENTRY_MAIN"]["generation"] = "another"
    with pytest.raises(account.AccountShadowBlocked, match="SNAPSHOT_SPLIT"):
        backfill.build_initial_plan(**initial, account_shadow=different)
    store = ReceiptDirectory(tmp_path, owner_uid=os.geteuid())
    inventory = initial["inventory"]
    key = store.record_initial_shadow(
        plan.index, inventory_sha256=backfill.inventory_digest(inventory),
        physical_inventory=backfill.inventory_snapshot(inventory),
        legacy=tuple((c, lane, "COMPATIBLE") for c, lane in sorted(account.account_lanes())),
        r06_equality=(), account_shadow=rows,
    )
    raw = (tmp_path / ("initial-shadow-" + key + ".json")).read_bytes()
    assert json.loads(raw)["account_shadow"] == list(rows)


@pytest.mark.parametrize("failure", ["failed", "connector", "missing-mode", "hedge",
                                    "foreign-mode", "duplicate-mode", "writeable", "source"])
def test_account_shadow_fails_closed(monkeypatch, failure):
    db, _, args, _ = fixture(monkeypatch)
    acct, connector, symbols = account._ROUTES["ENTRY_MAIN"]
    generation = db.gens[acct]
    key = (generation[11][symbols[0]], acct, connector)
    if failure == "failed":
        db.gens[acct] = (generation[0], "FAILED", *generation[2:])
    elif failure == "connector":
        db.connectors[(generation[0], acct)] = [("foreign", "COMPLETE", "PROVEN")]
    elif failure == "missing-mode":
        db.gens[acct] = (*generation[:11], {}, *generation[12:])
    elif failure == "hedge":
        row = db.modes[key][0]
        db.modes[key] = [(row[0], row[1], row[2], "HEDGE", 1, *row[5:])]
    elif failure == "foreign-mode":
        db.modes[(key[0], acct, "foreign")] = db.modes.pop(key)
    elif failure == "duplicate-mode":
        db.modes[key] *= 2
    elif failure == "writeable":
        db.read_only = False
    else:
        args["installed_sources"] = {**args["installed_sources"],
                                     ("PRIVATE_RUNTIME", account._PRIVATE_WRITER): b"wrong"}
    with pytest.raises(account.AccountShadowBlocked):
        account.attest_private_account_generation(db, **args)

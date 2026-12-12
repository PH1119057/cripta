"""Fixed account/health collector: source, scope and child evidence admission."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from bybit_workbench.component_compatibility_registry import ComponentRelease

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_account_health_collector as collector  # noqa: E402


def fixture(monkeypatch):
    sources = {key: repr(key).encode() for key in collector._SOURCE_KEYS}
    monkeypatch.setattr(collector.account, "_SOURCE_BLOBS", {
        key: collector.account._blob(sources[key]) for key in collector.account._SOURCE_BLOBS
    })
    monkeypatch.setattr(collector.health, "_ENTRY_READER_BLOBS", {
        name: collector.account._blob(sources[name, path])
        for name, path in collector._HEALTH_READERS.items()
    })
    releases = {name: ComponentRelease(name, "release-" + name, "a"*40, "b"*64, "c"*64)
                for name in collector._MEMBERS}
    args = dict(
        uid=107, nonce="d"*32, dependency_digest="c"*64,
        modules=tuple((name, b"# fixture") for name, _ in collector._MODULES),
        releases=releases,
        receipts={name: b"fixture" for name in releases if name != "PRIVATE_RUNTIME"},
        installed=sources,
        cohorts={name: "a"*40 for name in collector._HEALTH_READERS},
    )
    return args


def test_fixed_scope_uses_arm_predicate_not_supervisor_entrypoint(monkeypatch):
    args = fixture(monkeypatch)
    assert collector._HEALTH_READERS["LIFECYCLE_SUPERVISOR"] == (
        "src/bybit_workbench/release_arm_safety.py"
    )
    raw = collector._request(**args)
    request = json.loads(raw)
    assert request["uid"] == 107
    assert len(request["sources"]) == len(collector._SOURCE_KEYS)
    assert collector._canonical(request) == raw
    for field, value in (
        ("uid", 0), ("nonce", "bad"), ("modules", args["modules"][:-1]),
        ("installed", {**args["installed"], ("GATEWAY", "other.py"): b"extra"}),
        ("cohorts", {"GATEWAY": "a"*40}),
        ("receipts", {}),
    ):
        with pytest.raises(collector.AccountHealthCollectorBlocked):
            collector._request(**{**args, field: value})
    changed = dict(args["installed"])
    changed[next(iter(changed))] = b"changed"
    with pytest.raises(collector.AccountHealthCollectorBlocked, match="SOURCE_IDENTITY"):
        collector._request(**{**args, "installed": changed})


def test_fixed_snapshot_dispatches_both_readers_on_same_read_only_transaction(monkeypatch):
    args = fixture(monkeypatch)
    request = json.loads(collector._request(**args))
    observed = datetime(2026, 12, 12, tzinfo=UTC)
    calls = []

    class DB:
        read_only = True

        def execute(self, sql):
            value = {"SHOW transaction_isolation": "repeatable read",
                     "SHOW transaction_read_only": "on" if self.read_only else "off"}[sql]
            return SimpleNamespace(fetchone=lambda: (value,))

    db = DB()

    def accounts(connection, **kwargs):
        assert connection is db and kwargs["observed_at"] == observed
        assert set(kwargs["installed_sources"]) == set(collector.account._SOURCE_BLOBS)
        assert kwargs["installed_sources"] == kwargs["reviewed_sources"]
        calls.append("account")
        return ("account-fixture",)

    def status(connection, **kwargs):
        assert connection is db and kwargs["observed_at"] == observed
        assert kwargs["verified_legacy_cohorts"] == args["cohorts"]
        assert set(kwargs["installed_readers"]) == set(collector._HEALTH_READERS)
        calls.append("health")
        return ("health-fixture",)

    monkeypatch.setattr(collector.account, "attest_private_account_generation", accounts)
    monkeypatch.setattr(collector.health, "attest_entry_account_health", status)
    assert collector.attest_snapshot(db, request, observed_at=observed) == {
        "account_shadow": ("account-fixture",), "health_shadow": ("health-fixture",),
    }
    assert calls == ["account", "health"]
    db.read_only = False
    with pytest.raises(collector.AccountHealthCollectorBlocked, match="ATOMIC_READ_ONLY"):
        collector.attest_snapshot(db, request, observed_at=observed)
    assert calls == ["account", "health"]


def test_child_response_bound_to_request_and_both_existing_verifiers(monkeypatch):
    raw = b"request"
    plan = object()
    a, h = collector.account.account_lanes(), collector.health.entry_health_lanes()
    account = [{"consumer": c, "lane": lane} for c, lane in sorted(a)]
    health = [{"consumer": c, "lane": lane} for c, lane in sorted(h)]
    payload = {"schema": 1, "uid": 107, "request_sha256": hashlib.sha256(raw).hexdigest(),
               "snapshot": {"account_shadow": account, "health_shadow": health}}
    called = []

    def verify(p, legacy, scope, rows):
        assert p is plan and legacy == dict.fromkeys(scope, "COMPATIBLE")
        assert {(r["consumer"], r["lane"]) for r in rows} == scope
        called.append(scope)

    monkeypatch.setattr(collector.account, "verify_private_account_shadow", verify)
    monkeypatch.setattr(collector.health, "verify_entry_health_shadow", verify)

    def result(row, rc=0):
        return SimpleNamespace(returncode=rc, stdout=collector._canonical(row))

    assert collector._read_result(result(payload), raw, 107, plan) == (
        tuple(account), tuple(health),
    )
    assert called == [a, h]
    for bad in (
        result({**payload, "request_sha256": "0"*64}),
        result({**payload, "uid": 0}),
        result(payload, rc=1),
        result({**payload, "snapshot": {"account_shadow": account[:-1], "health_shadow": health}}),
    ):
        with pytest.raises(collector.AccountHealthCollectorBlocked):
            collector._read_result(bad, raw, 107, plan)
    assert called == [a, h]


def test_snapshot_connection_fixed_peer_read_only_and_rollback(monkeypatch):
    import psycopg

    args = fixture(monkeypatch)
    request = json.loads(collector._request(**args))
    events = []

    class DB:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            events.append("exit")

        def rollback(self):
            events.append("rollback")

    db = DB()

    def connect(**kwargs):
        assert kwargs["host"] == "/var/run/postgresql"
        assert kwargs["dbname"] == kwargs["user"] == "cripta"
        assert kwargs["requirepeer"] == "postgres"
        assert "default_transaction_read_only=on" in kwargs["options"]
        assert "password" not in kwargs
        return db

    def refuse(connection, raw, *, observed_at):
        assert raw is request
        assert connection.read_only is True
        assert connection.isolation_level == psycopg.IsolationLevel.REPEATABLE_READ
        raise RuntimeError("fixture refusal")

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(collector, "attest_snapshot", refuse)
    with pytest.raises(RuntimeError, match="fixture refusal"):
        collector.serve_snapshot(request)
    assert events == ["rollback", "exit"]

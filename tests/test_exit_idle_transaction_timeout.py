"""Crash-recovery regression: Exit must not hold PostgreSQL locks indefinitely."""

import importlib.util
from pathlib import Path


def test_exit_consumer_has_bounded_idle_transaction(monkeypatch):
    path = Path("operations/connectivity/universal_exit_consumer.py")
    spec = importlib.util.spec_from_file_location("exit_timeout_test_module", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    calls = []
    class Connection:
        def commit(self):
            calls.append("commit")
        def close(self):
            calls.append("close")

    def fake_connect(*args, **kwargs):
        calls.append(kwargs)
        return Connection()

    def fake_run_once(_conn):
        module.running = False
        return "NO_PENDING_EXIT"

    monkeypatch.setattr(module.psycopg, "connect", fake_connect)
    monkeypatch.setattr(module, "run_once", fake_run_once)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    monkeypatch.setattr(module.signal, "signal", lambda *args: None)
    monkeypatch.setattr(module, "CONSUMER_ARM", "ENABLED")

    assert module.main() == 0
    assert calls[0]["autocommit"] is False
    assert calls[0]["row_factory"] is module.dict_row
    assert calls[0]["options"] == "-c idle_in_transaction_session_timeout=120000"
    assert calls[-2:] == ["commit", "close"]


def test_source_rail_uses_autocommit_with_explicit_snapshots(monkeypatch):
    path = Path("operations/connectivity/universal_exit_consumer.py")
    spec = importlib.util.spec_from_file_location("exit_source_timeout_test_module", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    calls = []

    def fake_connect(*args, **kwargs):
        calls.append(kwargs)
        return object()

    monkeypatch.setattr(module.psycopg, "connect", fake_connect)
    module._open_source_connection()

    assert calls == [{
        "autocommit": True,
        "row_factory": module.tuple_row,
        "options": "-c idle_in_transaction_session_timeout=120000",
    }]


def test_source_connection_failure_is_reopened_without_crashing(monkeypatch):
    path = Path("operations/connectivity/universal_exit_consumer.py")
    spec = importlib.util.spec_from_file_location("exit_source_reconnect_test_module", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Connection:
        def __init__(self, *, dead=False):
            self.dead = dead
            self.closed = False

        def commit(self):
            return None

        def rollback(self):
            if self.dead:
                raise RuntimeError("connection already closed by server")

        def close(self):
            self.closed = True

    generic = Connection()
    first_source = Connection(dead=True)
    second_source = Connection()
    connect_calls = [generic, first_source, second_source]

    def fake_connect(*args, **kwargs):
        return connect_calls.pop(0)

    attempts = []

    def fake_run_once(_connection, **_kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("P90_R06_TEST_TRANSIENT")
        module.running = False
        return "P90_R06_EXIT_OWNER_READY_FLAT"

    monkeypatch.setattr(module.psycopg, "connect", fake_connect)
    monkeypatch.setattr(module, "run_once", fake_run_once)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    monkeypatch.setattr(module.signal, "signal", lambda *args: None)
    monkeypatch.setattr(module, "_p90_status", lambda **_kwargs: None)
    monkeypatch.setattr(module, "CONSUMER_ARM", "DISABLED")
    monkeypatch.setattr(module, "P90_R06_OWNER", "ENABLED")
    monkeypatch.setattr(module, "LOADED_COMMIT", "a" * 40)

    assert module.main() == 0
    assert len(attempts) == 2
    assert first_source.closed is True

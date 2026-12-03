"""Offline tests of exact embedded receipt code; never launch the shell command."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "operations/infrastructure/cripta-865-human-receipt.sh"
)
NOW = datetime(2026, 12, 3, tzinfo=UTC)
SECRET = "synthetic-private-output-not-for-receipt"


@pytest.fixture
def program():
    text = SCRIPT.read_text(encoding="utf-8")
    body = text.split("<<'PY'\n", 1)[1].rsplit("\nPY\n", 1)[0]
    ns = {"__name__": "offline_fake_receipt_test"}
    exec(compile(body, str(SCRIPT), "exec"), ns)
    return ns


class Row:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return self.value

    def fetchall(self):
        return self.value


def fixtures(
    program, *, fail=None, db_failure=None, count=0, gate=False,
    gate_type="smallint", readonly=True,
):
    calls = []
    sql = []
    gateway = SimpleNamespace(
        ACCOUNTS={"MAIN": ("fake-main", "fake-connector-m"),
                  "SUB": ("fake-sub", "fake-connector-s")},
        DSN="synthetic", OPTIONS=program["DB_OPTIONS"],
    )

    class Client:
        def __init__(self, *, account, connector):
            assert (account, connector) in gateway.ACCOUNTS.values()
            self.account = account

        def read_flat_account(self):
            calls.append(self.account)
            if fail == self.account:
                raise RuntimeError(SECRET)
            proof = SimpleNamespace(
                trading_account_id=self.account,
                source_ref="bybit:signed-flat-linear-usdt:exact-account",
                signed_uid="123456" if self.account == "fake-main" else "654321",
                observed_at=NOW,
                open_positions=0, open_orders=0, pending_commands=0,
            )
            if self.account == "fake-sub":
                if fail == "bool":
                    proof.open_positions = False
                elif fail == "nonflat":
                    proof.open_orders = 1
                elif fail == "wrong-account":
                    proof.trading_account_id = "fake-main"
                elif fail == "stale":
                    proof.observed_at = NOW - timedelta(seconds=16)
                elif fail == "future":
                    proof.observed_at = NOW + timedelta(seconds=1)
                elif fail == "wrong-source":
                    proof.source_ref = "unverified"
                elif fail == "empty-uid":
                    proof.signed_uid = ""
                elif fail == "same-uid":
                    proof.signed_uid = "123456"
            return proof

    class DB:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, statement):
            sql.append(statement)
            if len(sql) == 1:
                assert statement == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                return Row(None)
            if statement == "SELECT session_user,current_user":
                return Row(("cripta", "cripta"))
            if statement == "SHOW transaction_read_only":
                return Row(("on" if readonly else "off",))
            if statement.startswith("SELECT enabled"):
                return Row([(int(gate), gate_type)])
            if statement in program["QUERIES"].values():
                if db_failure == statement:
                    raise RuntimeError(SECRET)
                return Row((count,))
            if statement == "SELECT clock_timestamp()":
                return Row((NOW,))
            pytest.fail("Unexpected SQL")

        def rollback(self):
            sql.append("ROLLBACK")

    def connect(dsn, *, options):
        assert dsn == "synthetic"
        assert options == program["DB_OPTIONS"]
        assert "default_transaction_read_only=on" in options
        if db_failure == "connect":
            raise RuntimeError(SECRET)
        return DB()

    return gateway, Client, connect, calls, sql


def run_fake(program, **kwargs):
    gateway, client, connect, calls, sql = fixtures(program, **kwargs)
    def now():
        return NOW

    receipt = program["new_receipt"](now)
    program["collect"](receipt, gateway, client, connect, now)
    return program["finalize"](receipt, now), calls, sql


def test_flat_both_and_digest(program):
    row, calls, sql = run_fake(program)
    assert row["rc"] == 0
    assert row["result"] == "SIGNED_FLAT_DISARMED"
    assert calls == ["fake-main", "fake-sub"]
    assert sql[-1] == "ROLLBACK"
    assert all(x.startswith(("SET TRANSACTION", "SELECT", "SHOW", "ROLLBACK")) for x in sql)
    assert row["mainnet"] is False
    assert all(row[k] == 0 for k in program["QUERIES"])
    for label, uid in (("MAIN", "123456"), ("SUB", "654321")):
        a = row["accounts"][label]
        assert a["state"] == "FLAT"
        assert a["uid_sha256"] == hashlib.sha256(uid.encode()).hexdigest()
        assert all(type(a[k]) is int and a[k] == 0 for k in program["COUNTS"])
    assert row["generated_at_utc"] == NOW.isoformat()
    digest = row.pop("receipt_sha256")
    assert digest == hashlib.sha256(json.dumps(
        row, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode()).hexdigest()
    out = json.dumps(row)
    for secret in ("fake-main", "fake-sub", "fake-connector", "123456", "654321", SECRET):
        assert secret not in out


@pytest.mark.parametrize("fail,label", [
    ("fake-main", "MAIN"), ("fake-sub", "SUB"), ("bool", "SUB"),
    ("nonflat", "SUB"), ("wrong-account", "SUB"), ("stale", "SUB"),
    ("future", "SUB"), ("wrong-source", "SUB"), ("empty-uid", "SUB"),
])
def test_independent_account_fail_closed(program, fail, label):
    row, calls, _ = run_fake(program, fail=fail)
    assert calls == ["fake-main", "fake-sub"]
    assert row["rc"] != 0
    assert row["accounts"][label] == program["empty_account"]()
    other = "MAIN" if label == "SUB" else "SUB"
    assert row["accounts"][other]["state"] == "FLAT"
    assert SECRET not in json.dumps(row)


def test_duplicate_fingerprint_rejected(program):
    row, calls, _ = run_fake(program, fail="same-uid")
    assert len(calls) == 2 and row["rc"] != 0
    assert all(a == program["empty_account"]() for a in row["accounts"].values())


@pytest.mark.parametrize("kwargs", [
    {"db_failure": "connect"}, {"readonly": False}, {"count": False},
    {"gate_type": "boolean"}, {"gate": 2},
])
def test_unverified_db_all_null(program, kwargs):
    row, calls, _ = run_fake(program, **kwargs)
    assert len(calls) == 2 and row["rc"] != 0
    assert row["mainnet"] is None and row["db_observed_at_utc"] is None
    assert all(row[k] is None for k in program["QUERIES"])
    assert SECRET not in json.dumps(row)


@pytest.mark.parametrize("kwargs", [{"gate": True}, {"count": 1}])
def test_known_unsafe_values_not_zeroed(program, kwargs):
    row, _, _ = run_fake(program, **kwargs)
    assert row["rc"] != 0
    assert row["mainnet"] is bool(kwargs.get("gate", False))
    assert all(row[k] == kwargs.get("count", 0) for k in program["QUERIES"])


def test_partial_db_snapshot_never_published(program):
    row, _, _ = run_fake(program, db_failure=program["QUERIES"]["account_arm"])
    assert row["rc"] != 0 and row["mainnet"] is None
    assert all(row[k] is None for k in program["QUERIES"])


def test_proof_expires_during_db_read(program):
    gateway, client, connect, calls, _ = fixtures(program)
    clock = [NOW]

    def now():
        return clock[0]

    def late_connect(*args, **kwargs):
        db = connect(*args, **kwargs)
        clock[0] += timedelta(seconds=16)
        return db

    row = program["new_receipt"](now)
    program["collect"](row, gateway, client, late_connect, now)
    assert calls == ["fake-main", "fake-sub"] and row["rc"] != 0
    assert all(a == program["empty_account"]() for a in row["accounts"].values())


def test_identity_failure_emits_null_receipt_without_collection(program, capsys):
    def blocked(_row):
        raise RuntimeError(SECRET)

    program["verify_identity"] = blocked
    assert program["main"]() != 0
    captured = capsys.readouterr()
    row = json.loads(captured.out)
    assert row["rc"] != 0 and row["executable_commit"] is None
    assert all(v is None for v in row["executable_sha256"].values())
    assert row["interpreter"]["package"] == "python3.12-minimal"
    assert row["interpreter"]["package_verification"] is None
    assert all(a == program["empty_account"]() for a in row["accounts"].values())
    assert SECRET not in captured.out + captured.err


def test_dependency_stdout_stderr_native_writes_suppressed(program, capfd):
    with program["silent_dependencies"]():
        print(SECRET)
        os.write(1, SECRET.encode())
        os.write(2, SECRET.encode())
    print("receipt-output")
    captured = capfd.readouterr()
    assert captured.out == "receipt-output\n"
    assert captured.err == ""


def test_launcher_is_pinned_and_no_production_execution_in_tests():
    raw = SCRIPT.read_text(encoding="utf-8")
    prefix = raw.split("<<'PY'", 1)[0]
    assert prefix.count("sudo -u cripta ") == 1
    assert "a0a9eca0b68fd62c63fe2fae72674cd5052cab1a/.venv/bin/python -I -B -" in prefix
    assert "systemctl" not in raw and "systemd-run" not in raw
    assert raw.count(".read_flat_account()") == 1
    assert ".read_recovery_account(" not in raw


class PackageResult:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def package_runner(program, runtime, *, owner=None, verify="", version="3.12.3-1ubuntu0.18"):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[1] == "--show":
            return PackageResult(stdout=f"{program['PYTHON_PACKAGE']}\t{version}\n")
        if argv[1] == "--search":
            found = owner if owner is not None else program["PYTHON_PACKAGE"]
            return PackageResult(stdout=f"{found}: {runtime}\n")
        if argv[1] == "--verify":
            return PackageResult(stdout=verify)
        pytest.fail(f"Unexpected package command: {argv}")

    return run, calls


def root_owned_regular(_path):
    return SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o755)


def test_python_identity_uses_clean_dpkg_package_not_frozen_hash(program, tmp_path):
    runtime = tmp_path / "python3.12"
    runtime.write_bytes(b"security-updated-python")
    run, calls = package_runner(program, runtime)
    row = program["attest_packaged_python"](
        runtime, run=run, stat_fn=root_owned_regular,
    )
    assert row == {
        "sha256": hashlib.sha256(runtime.read_bytes()).hexdigest(),
        "package_version": "3.12.3-1ubuntu0.18",
        "package_verification": "DPKG_VERIFY_CLEAN",
    }
    assert [call[0][1] for call in calls] == ["--show", "--search", "--verify"]
    assert all(call[1] == {
        "capture_output": True, "text": True, "timeout": 5, "cwd": "/",
        "env": {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C"},
        "check": False,
    } for call in calls)
    raw = SCRIPT.read_text(encoding="utf-8")
    assert "e50d468e8b0adfb05733f5b87b3cff34829c4a8c1aea50c865aa8bdfe4bb150f" not in raw


@pytest.mark.parametrize("fault", ["owner", "verify", "version", "writable"])
def test_python_package_identity_fail_closed(program, tmp_path, fault):
    runtime = tmp_path / "python3.12"
    runtime.write_bytes(b"python")
    run, _ = package_runner(
        program, runtime,
        owner="untrusted-package" if fault == "owner" else None,
        verify="??5??????  /usr/bin/python3.12\n" if fault == "verify" else "",
        version="3.11.0-untrusted" if fault == "version" else "3.12.3-1ubuntu0.18",
    )

    def metadata(_path):
        mode = stat.S_IFREG | (0o775 if fault == "writable" else 0o755)
        return SimpleNamespace(st_uid=0, st_mode=mode)

    with pytest.raises(RuntimeError, match="UNVERIFIED"):
        program["attest_packaged_python"](runtime, run=run, stat_fn=metadata)


SIDE_EFFECT_SCHEMA = {
    "environment": "production_signed_read",
    "side_effect_class": "DIAGNOSTIC_STATUS_REFRESH_ONLY",
    "exchange_mutation": False,
    "postgresql_mutation": False,
    "financial_gate_mutation": False,
    "private_worker_status_refresh": True,
}


@pytest.mark.parametrize("failure", [None, "fake-main", "fake-sub"])
def test_side_effect_schema_in_receipt_and_digest(program, failure):
    row, calls, _ = run_fake(program, fail=failure)
    assert calls == ["fake-main", "fake-sub"]
    assert (row["rc"] == 0) is (failure is None)
    assert row["result"].startswith("NOT_VERIFIED") is (failure is not None)
    for key, expected in SIDE_EFFECT_SCHEMA.items():
        assert type(row[key]) is type(expected)
        assert row[key] == expected

    original_digest = row.pop("receipt_sha256")

    def digest(payload):
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode()).hexdigest()

    assert digest(row) == original_digest
    for key in SIDE_EFFECT_SCHEMA:
        altered = dict(row)
        del altered[key]
        assert digest(altered) != original_digest
        altered[key] = not row[key] if type(row[key]) is bool else "ALTERED"
        assert digest(altered) != original_digest


def test_side_effect_schema_even_on_identity_failure(program, capsys):
    def blocked(_row):
        raise RuntimeError(SECRET)

    program["verify_identity"] = blocked
    assert program["main"]() != 0
    row = json.loads(capsys.readouterr().out)
    for key, expected in SIDE_EFFECT_SCHEMA.items():
        assert type(row[key]) is type(expected)
        assert row[key] == expected
    assert row["result"] == "NOT_VERIFIED_IDENTITY"
    original_digest = row.pop("receipt_sha256")
    assert original_digest == hashlib.sha256(json.dumps(
        row, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode()).hexdigest()


@pytest.mark.parametrize("failure", [None, "fake-main", "fake-sub"])
def test_exact_flat_only_and_read_only_sql(program, failure):
    _, calls, sql = run_fake(program, fail=failure)
    assert calls == ["fake-main", "fake-sub"]
    assert sql == [
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",
        "SELECT session_user,current_user",
        "SHOW transaction_read_only",
        "SELECT enabled,pg_typeof(enabled)::text "
        "FROM control.execution_gates WHERE mode='mainnet'",
        "SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled=true",
        "SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'",
        "SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'",
        "SELECT count(*) FROM runtime.trade_commands WHERE state IN ('queued','running')",
        "SELECT clock_timestamp()",
        "ROLLBACK",
    ]


def test_only_canonical_flat_client_and_no_direct_exchange_transport():
    raw = SCRIPT.read_text(encoding="utf-8")
    body = raw.split("<<'PY'\n", 1)[1].rsplit("\nPY\n", 1)[0]
    tree = ast.parse(body)
    client_calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "client"
    ]
    assert len(client_calls) == 1
    client_methods = [
        node.attr for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.value is client_calls[0]
    ]
    assert client_methods == ["read_flat_account"]
    imports = {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
        for alias in node.names
    }
    imports.update(
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    )
    assert imports == {
        "contextlib", "hashlib", "json", "os", "re", "stat", "subprocess",
        "sys", "datetime", "pathlib", "pwd", "psycopg", "bybit_workbench",
        "bybit_workbench.universal_exit",
    }
    forbidden = {"post", "api_post", "place_order", "cancel_order", "amend_order", "commit"}
    assert not forbidden.intersection(
        node.attr.lower() for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    )

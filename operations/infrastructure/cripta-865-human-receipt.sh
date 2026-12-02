#!/usr/bin/env bash
# #865 / DEV 19.6.3. Human operator only; no automated invocation.
# Review the exact source before manually running it. Never run from CI.
set +x
sudo -u cripta /srv/cripta/components/gateway/releases/a0a9eca0b68fd62c63fe2fae72674cd5052cab1a/.venv/bin/python -I -B - 2>/dev/null <<'PY'
import contextlib
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

COMMIT = 'a0a9eca0b68fd62c63fe2fae72674cd5052cab1a'
ROOT = Path('/srv/cripta/components/gateway/releases') / COMMIT
EXPECTED = {
    'python': (ROOT / '.venv/bin/python', 'e50d468e8b0adfb05733f5b87b3cff34829c4a8c1aea50c865aa8bdfe4bb150f'),
    'gateway_probe': (ROOT / 'src/bybit_workbench/gateway_release_probe.py', 'd24745487ac3e17dda573999e94f7f11b87b709adc93a63eadeb7a8ac7eb0574'),
    'private_ipc': (ROOT / 'src/bybit_workbench/universal_exit/p90l90_real_private_ipc.py', '5bf3fab7a9d4fb3efa347d704a65083d3eac978701413aa65476bcb58239d5db'),
}
ACCOUNTS = ('MAIN', 'SUB')
COUNTS = ('open_positions', 'open_orders', 'pending_commands')
QUERIES = {
    'permissions': 'SELECT count(*) FROM strategy_entry.execution_permissions WHERE enabled=true',
    'strategy_arm': "SELECT count(*) FROM control.live_arm_sessions WHERE state='ACTIVE'",
    'account_arm': "SELECT count(*) FROM control.account_live_arm_sessions WHERE state='ACTIVE'",
    'pending_commands': "SELECT count(*) FROM runtime.trade_commands WHERE state IN ('queued','running')",
}
DB_OPTIONS = '-c default_transaction_read_only=on -c statement_timeout=3000 -c lock_timeout=1000'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok):
    if not ok:
        raise RuntimeError('UNVERIFIED')


def empty_account():
    return {'state': 'NOT_VERIFIED', 'uid_sha256': None,
            **dict.fromkeys(COUNTS), 'observed_at_utc': None}


def new_receipt(now):
    return {
        'operation': 'HUMAN_CANONICAL_SIGNED_FLAT_RECEIPT_865',
        'environment': 'production_signed_read',
        'side_effect_class': 'DIAGNOSTIC_STATUS_REFRESH_ONLY',
        'exchange_mutation': False,
        'postgresql_mutation': False,
        'financial_gate_mutation': False,
        'private_worker_status_refresh': True,
        'executable_commit': None,
        'executable_sha256': dict.fromkeys(EXPECTED),
        'accounts': {k: empty_account() for k in ACCOUNTS},
        'mainnet': None, **dict.fromkeys(QUERIES), 'db_observed_at_utc': None,
        'started_at_utc': now().isoformat(),
        'rc': 1, 'result': 'NOT_VERIFIED',
    }


def fresh(observed, now):
    return (isinstance(observed, datetime) and observed.utcoffset() is not None
            and 0 <= (now() - observed).total_seconds() <= 15)


def verify_identity(receipt):
    import pwd

    require(os.geteuid() == pwd.getpwnam('cripta').pw_uid)
    require(ROOT.resolve() == ROOT and Path(sys.prefix).resolve() == ROOT / '.venv')
    require(Path(sys.executable) == EXPECTED['python'][0])
    require(Path(sys.executable).resolve() == EXPECTED['python'][0].resolve())
    for label, (path, expected) in EXPECTED.items():
        actual = sha(path.read_bytes())
        require(actual == expected)
        receipt['executable_sha256'][label] = actual
    receipt['executable_commit'] = COMMIT


def check_accounts(receipt, gateway, client, now):
    require(set(gateway.ACCOUNTS) == set(ACCOUNTS))
    bindings = [gateway.ACCOUNTS[label] for label in ACCOUNTS]
    require(all(isinstance(pair, tuple) and len(pair) == 2
                and all(isinstance(x, str) and x for x in pair) for pair in bindings))
    require(bindings[0][0] != bindings[1][0] and bindings[0][1] != bindings[1][1])
    for label, (account, connector) in zip(ACCOUNTS, bindings, strict=True):
        try:
            proof = client(account=account, connector=connector).read_flat_account()
            require(proof.trading_account_id == account)
            require(proof.source_ref == 'bybit:signed-flat-linear-usdt:exact-account')
            require(isinstance(proof.signed_uid, str) and proof.signed_uid.isascii()
                    and proof.signed_uid.isdigit() and int(proof.signed_uid) > 0)
            require(all(type(getattr(proof, k)) is int and getattr(proof, k) == 0
                        for k in COUNTS))
            require(fresh(proof.observed_at, now))
            receipt['accounts'][label] = {
                'state': 'FLAT', 'uid_sha256': sha(proof.signed_uid.encode()),
                **{k: getattr(proof, k) for k in COUNTS},
                'observed_at_utc': proof.observed_at.astimezone(UTC).isoformat(),
            }
        except Exception:
            receipt['accounts'][label] = empty_account()
    a, b = (receipt['accounts'][label]['uid_sha256'] for label in ACCOUNTS)
    if a is not None and a == b:
        receipt['accounts'] = {k: empty_account() for k in ACCOUNTS}


def check_db(receipt, gateway, connect, now):
    require(gateway.OPTIONS == DB_OPTIONS)
    with connect(gateway.DSN, options=DB_OPTIONS) as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        require(db.execute('SELECT session_user,current_user').fetchone() == ('cripta', 'cripta'))
        require(db.execute('SHOW transaction_read_only').fetchone() == ('on',))
        gate = db.execute("SELECT enabled FROM control.execution_gates WHERE mode='mainnet'").fetchall()
        require(len(gate) == 1 and type(gate[0][0]) is bool)
        snapshot = {'mainnet': gate[0][0]}
        for name, query in QUERIES.items():
            row = db.execute(query).fetchone()
            require(row is not None and len(row) == 1 and type(row[0]) is int and row[0] >= 0)
            snapshot[name] = row[0]
        stamp = db.execute('SELECT clock_timestamp()').fetchone()[0]
        require(fresh(stamp, now))
        snapshot['db_observed_at_utc'] = stamp.astimezone(UTC).isoformat()
        db.rollback()
    # A failed/incomplete DB snapshot never becomes a partially verified snapshot.
    receipt.update(snapshot)


def collect(receipt, gateway, client, connect, now):
    phase = 'SIGNED_FLAT'
    try:
        check_accounts(receipt, gateway, client, now)
        phase = 'DB_READ_ONLY'
        check_db(receipt, gateway, connect, now)
        phase = 'FINAL_VALIDATION'
        require(receipt['mainnet'] is False)
        require(all(type(receipt[k]) is int and receipt[k] == 0 for k in QUERIES))
        require(all(a['state'] == 'FLAT' for a in receipt['accounts'].values()))
        require(fresh(datetime.fromisoformat(receipt['db_observed_at_utc']), now))
        receipt['rc'] = 0
        receipt['result'] = 'SIGNED_FLAT_DISARMED'
    except Exception:
        receipt['result'] = 'NOT_VERIFIED_' + phase
    finally:
        for label, row in receipt['accounts'].items():
            stamp = row['observed_at_utc']
            if stamp is not None and not fresh(datetime.fromisoformat(stamp), now):
                receipt['accounts'][label] = empty_account()
                receipt['rc'] = 1
                receipt['result'] = 'NOT_VERIFIED_STALE_ACCOUNT'


@contextlib.contextmanager
def silent_dependencies():
    # Also suppress writes from native libraries to descriptors 1 and 2.
    sys.stdout.flush()
    sys.stderr.flush()
    with open(os.devnull, 'w') as sink:
        saved_out, saved_err = os.dup(1), os.dup(2)
        try:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                yield
        finally:
            os.dup2(saved_out, 1)
            os.dup2(saved_err, 2)
            os.close(saved_out)
            os.close(saved_err)


def finalize(receipt, now):
    receipt['generated_at_utc'] = now().isoformat()
    receipt['receipt_sha256'] = sha(json.dumps(
        receipt, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
    ).encode())
    return receipt


def main():
    now = lambda: datetime.now(UTC)
    receipt = new_receipt(now)
    phase = 'IDENTITY'
    try:
        with silent_dependencies():
            verify_identity(receipt)
            sys.path.insert(0, str(ROOT / 'src'))
            import psycopg
            from bybit_workbench import gateway_release_probe as gateway
            from bybit_workbench.universal_exit import p90l90_real_private_ipc as ipc

            require(Path(gateway.__file__).resolve() == EXPECTED['gateway_probe'][0])
            require(Path(ipc.__file__).resolve() == EXPECTED['private_ipc'][0])
            phase = 'COLLECTION'
            collect(receipt, gateway, ipc.P90PrivateProofClient, psycopg.connect, now)
    except Exception:
        receipt['rc'] = 1
        receipt['result'] = 'NOT_VERIFIED_' + phase
    print(json.dumps(finalize(receipt, now), sort_keys=True, indent=2))
    return receipt['rc']


if __name__ == '__main__':
    sys.exit(main())
PY

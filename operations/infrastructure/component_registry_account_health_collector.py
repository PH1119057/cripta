"""Fixed account, Entry-health, R06 and baseline shadow collector (12 lanes).

Only the existing read-only peer role and sealed runtime dependencies are used.
The controller verifies exact installed bytes and process/cohort identity;
the child cannot select a database, query, command, or module list.
No ARM guard invocation, signed Exchange request or registry writer.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import component_registry_account_shadow as account
import component_registry_health_shadow as health
import component_registry_r06_shadow as r06

_MODULE = "component_registry_account_health_collector"
_INFRA = "operations/infrastructure/"
_MODULES = (
    ("bybit_workbench.component_compatibility_registry",
     "src/bybit_workbench/component_compatibility_registry.py"),
    ("bybit_workbench.p90_component_contracts",
     "src/bybit_workbench/p90_component_contracts.py"),
    ("bybit_workbench.component_registry_runtime",
     "src/bybit_workbench/component_registry_runtime.py"),
    ("bybit_workbench.p90_r06_directed_input",
     "src/bybit_workbench/p90_r06_directed_input.py"),
    *((name, _INFRA + name + ".py") for name in (
        "component_registry_account_shadow",
        "component_registry_health_shadow",
        "component_registry_receipts",
        "component_registry_r06_shadow",
        "component_registry_remaining_sources",
        "component_registry_remaining_live",
        _MODULE,
    )),
)
_HEALTH_READERS = {
    "GATEWAY": "src/bybit_workbench/p90l90_real_prearm_evidence.py",
    "LIFECYCLE_SUPERVISOR": "src/bybit_workbench/release_arm_safety.py",
}
_PROMOTION = "src/bybit_workbench/universal_entry/r06_financial_promotion.py"
_PROMOTION_CONSUMERS = frozenset({"ENTRY_MAIN", "ENTRY_SUB", "GATEWAY"})
_R06_MEMBERS = _PROMOTION_CONSUMERS | {"ENTRY_OBSERVER"}
_MEMBERS = _R06_MEMBERS | {"PRIVATE_RUNTIME", "LIFECYCLE_SUPERVISOR"}
_SOURCE_KEYS = (frozenset(account._SOURCE_BLOBS) | frozenset(_HEALTH_READERS.items())
                | frozenset((name, _PROMOTION) for name in _PROMOTION_CONSUMERS))
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_MAX = 8 * 1024 * 1024


class AccountHealthCollectorBlocked(RuntimeError):
    pass


def _need(ok, reason):
    if not ok:
        raise AccountHealthCollectorBlocked("ACCOUNT_HEALTH_COLLECTOR_" + reason)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _source_bytes(installed, reviewed):
    _need(set(installed) == set(reviewed) == _SOURCE_KEYS, "SOURCE_SCOPE")
    expected = {**account._SOURCE_BLOBS, **{
        (name, path): health._ENTRY_READER_BLOBS[name]
        for name, path in _HEALTH_READERS.items()
    }, **{(name, _PROMOTION): r06._BASELINE_BLOB for name in _PROMOTION_CONSUMERS}}
    _need(all(0 < len(installed[key]) <= 1024 * 1024
              and installed[key] == reviewed[key]
              and account._blob(installed[key]) == expected[key]
              for key in expected), "SOURCE_IDENTITY")


def _request(*, uid, nonce, dependency_digest, modules, releases, receipts,
             installed, cohorts, index, reviewed_promotion):
    _need(type(uid) is int and uid > 0 and re.fullmatch(r"[a-f0-9]{32}", nonce) is not None
          and _DIGEST.fullmatch(dependency_digest) is not None, "ACTOR")
    _need(tuple(name for name, _ in modules) == tuple(name for name, _ in _MODULES)
          and all(0 < len(raw) <= 1024 * 1024 for _, raw in modules), "MODULES")
    _need(set(releases) == _MEMBERS and set(receipts) == _MEMBERS - {"PRIVATE_RUNTIME"}
          and set(cohorts) == set(_HEALTH_READERS)
          and all(_SHA.fullmatch(value) is not None for value in cohorts.values()),
          "SCOPE")
    _source_bytes(installed, installed)
    _need(0 < len(index) <= 1024 * 1024
          and 0 < len(reviewed_promotion) <= 1024 * 1024, "PLAN_BOUNDS")
    r06._baseline_source(installed["GATEWAY", _PROMOTION], reviewed_promotion)
    raw = _canonical({
        "uid": uid, "nonce": nonce, "dependency_digest": dependency_digest,
        "modules": [[name, data.hex()] for name, data in modules],
        "releases": {name: asdict(release) for name, release in releases.items()},
        "receipts": {name: data.hex() for name, data in receipts.items()},
        "sources": [[name, path, data.hex()]
                    for (name, path), data in sorted(installed.items())],
        "cohorts": cohorts, "index": index.hex(),
        "reviewed_promotion": reviewed_promotion.hex(),
    })
    _need(0 < len(raw) <= _MAX, "REQUEST_BOUNDS")
    return raw


# Fixed reviewed child, matching the existing remaining-live collector's
# read-only audit restrictions. All loaded code is reviewed Git content or
# the exact immutable installed Entry MAIN package and sealed dependency.
_PROGRAM = """
import hashlib,json,os,sys,types
raw=sys.stdin.buffer.read(8388609)
if not 0<len(raw)<=8388608: raise RuntimeError('ACCOUNT_HEALTH_REQUEST_BOUNDS')
req=json.loads(raw)
def audit(event,args):
    if event.startswith('socket.') or event in (
        'subprocess.Popen','os.system','os.exec','os.posix_spawn','os.fork',
        'os.forkpty','os.remove','os.rename','os.mkdir','os.rmdir','os.chmod',
        'os.chown','os.link','os.symlink','os.truncate'):
        raise RuntimeError('ACCOUNT_HEALTH_IO_DENIED')
    if event=='open' and len(args)>2 and isinstance(args[2],int) and (
        args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)):
        raise RuntimeError('ACCOUNT_HEALTH_WRITE_DENIED')
sys.addaudithook(audit)
if set(req)!= {'uid','nonce','dependency_digest','modules','releases',
               'receipts','sources','cohorts','index','reviewed_promotion'}:
    raise RuntimeError('ACCOUNT_HEALTH_REQUEST_SCOPE')
if os.geteuid()!=req['uid'] or os.geteuid()==0 or not __debug__:
    raise RuntimeError('ACCOUNT_HEALTH_ACTOR')
names=('bybit_workbench.component_compatibility_registry',
       'bybit_workbench.p90_component_contracts',
       'bybit_workbench.component_registry_runtime','bybit_workbench.p90_r06_directed_input',
       'component_registry_account_shadow','component_registry_health_shadow',
       'component_registry_receipts','component_registry_r06_shadow',
       'component_registry_remaining_sources','component_registry_remaining_live',
       'component_registry_account_health_collector')
if tuple(row[0] for row in req['modules'])!=names:
    raise RuntimeError('ACCOUNT_HEALTH_MODULES')
for name,encoded in req['modules']:
    if name in sys.modules: raise RuntimeError('ACCOUNT_HEALTH_IMPORT')
    data=bytes.fromhex(encoded)
    if not 0<len(data)<=1048576: raise RuntimeError('ACCOUNT_HEALTH_MODULE_BOUNDS')
    m=types.ModuleType(name)
    m.__file__='<verified-account-health:'+name+'>'
    m.__package__=name.rpartition('.')[0]
    sys.modules[name]=m
    exec(compile(data,m.__file__,'exec'),m.__dict__)
live=sys.modules['component_registry_remaining_live']
live.import_sealed_psycopg(req['dependency_digest'])
result=sys.modules[names[-1]].serve_snapshot(req)
out={'schema':1,'uid':os.geteuid(),'request_sha256':hashlib.sha256(raw).hexdigest(),
     'snapshot':result}
sys.stdout.buffer.write(json.dumps(out,sort_keys=True,separators=(',',':'),
                                   allow_nan=False).encode('ascii'))
"""


def attest_snapshot(connection, request, *, observed_at):
    """Execute the fixed reader groups on one actual RR snapshot."""
    from bybit_workbench.component_compatibility_registry import ComponentRelease

    _need(set(request["releases"]) == _MEMBERS
          and set(request["receipts"]) == _MEMBERS - {"PRIVATE_RUNTIME"}
          and set(request["cohorts"]) == set(_HEALTH_READERS), "SCOPE")
    releases = {name: ComponentRelease(**row) for name, row in request["releases"].items()}
    _need(all(name == row.component_id for name, row in releases.items()), "MEMBER_IDENTITY")
    receipts = {name: bytes.fromhex(raw) for name, raw in request["receipts"].items()}
    sources = {(name, path): bytes.fromhex(raw) for name, path, raw in request["sources"]}
    _need(len(sources) == len(request["sources"]), "SOURCE_DUPLICATE")
    _source_bytes(sources, sources)
    _need(connection.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
          and connection.execute("SHOW transaction_read_only").fetchone() == ("on",),
          "ATOMIC_READ_ONLY")
    # Both historical predicates receive the exact bytes admitted by root.
    account_sources = {key: sources[key] for key in account._SOURCE_BLOBS}
    readers = {name: sources[name, path] for name, path in _HEALTH_READERS.items()}
    entry = account.attest_private_account_generation(
        connection, provider=releases["PRIVATE_RUNTIME"],
        consumers={name: releases[name] for name in account._CONSUMERS},
        receipts={name: receipts[name] for name in account._CONSUMERS},
        installed_sources=account_sources, reviewed_sources=account_sources,
        observed_at=observed_at,
    )
    status = health.attest_entry_account_health(
        connection, consumers={name: releases[name] for name in _HEALTH_READERS},
        providers={name: releases[name] for name in health._ENTRY_ROUTES},
        receipts={name: receipts[name] for name in _HEALTH_READERS},
        installed_readers=readers, reviewed_readers=readers,
        verified_legacy_cohorts=request["cohorts"], observed_at=observed_at,
    )
    from bybit_workbench.universal_entry import r06_financial_promotion as promotion

    installed_readers = {name: sources[name, _PROMOTION] for name in _PROMOTION_CONSUMERS}
    _need(Path(promotion.__file__).read_bytes() == installed_readers["ENTRY_MAIN"],
          "LOADED_PROMOTION_READER")
    index = bytes.fromhex(request["index"])
    body = json.loads(index)
    _need(_canonical(body) == index and body.get("schema") == 1, "INDEX")
    plan = SimpleNamespace(
        generation_id=body["generation_id"], previous_generation=None, rollback_of=None,
        index=index, receipts=tuple(receipts.items()),
    )
    bundles = []
    for strategy, (_, _, trading_account) in r06._BASELINE_ROUTES.items():
        route = promotion._route_bundle(
            connection, trading_account_id=trading_account, now=observed_at,
        )
        _need(route is not None and route[0].card.strategy_id == strategy
              and route[1].trading_account_id == trading_account, "R06_ROUTE")
        bundles.append(route[0])
    equality = r06.attest_initial_r06_batch(
        connection, plan=plan, releases={name: releases[name] for name in _R06_MEMBERS},
        bundles=tuple(bundles), installed_readers=installed_readers,
        reviewed_readers=installed_readers, verified_gateway_cohort=request["cohorts"]["GATEWAY"],
    )
    baseline = r06.attest_gateway_baseline_shadow(
        connection, plan=plan, installed_readers=installed_readers,
        reviewed_readers=installed_readers, verified_gateway_cohort=request["cohorts"]["GATEWAY"],
        observed_at=observed_at, reviewed_promotion_source=bytes.fromhex(request["reviewed_promotion"]),
    )
    return {"account_shadow": entry, "health_shadow": status,
            "r06_equality": equality, "baseline_shadow": baseline}


def serve_snapshot(request):
    import psycopg
    from psycopg import IsolationLevel

    with psycopg.connect(
        host="/var/run/postgresql", port=5432, dbname="cripta", user="cripta",
        connect_timeout=5, requirepeer="postgres",
        options=("-c default_transaction_read_only=on "
                 "-c statement_timeout=5000 -c lock_timeout=1000"),
    ) as connection:
        connection.isolation_level = IsolationLevel.REPEATABLE_READ
        connection.read_only = True
        try:
            return attest_snapshot(connection, request, observed_at=datetime.now(UTC))
        finally:
            connection.rollback()


def _read_result(result, raw, uid, plan):
    _need(result.returncode == 0 and 0 < len(result.stdout) <= 65536, "CHILD_REFUSED")
    try:
        row = json.loads(result.stdout)
    except (ValueError, UnicodeError) as exc:
        raise AccountHealthCollectorBlocked("ACCOUNT_HEALTH_COLLECTOR_CHILD_FORMAT") from exc
    _need(isinstance(row, dict) and set(row) == {
        "schema", "uid", "request_sha256", "snapshot",
    } and row["schema"] == 1 and row["uid"] == uid
          and row["request_sha256"] == hashlib.sha256(raw).hexdigest()
          and _canonical(row) == result.stdout, "CHILD_IDENTITY")
    snapshot = row["snapshot"]
    _need(isinstance(snapshot, dict) and set(snapshot) == {
        "account_shadow", "health_shadow", "r06_equality", "baseline_shadow",
    }
          and all(isinstance(snapshot[name], list) for name in snapshot), "CHILD_SCOPE")
    account_rows, health_rows = tuple(snapshot["account_shadow"]), tuple(snapshot["health_shadow"])
    equality, baseline = tuple(snapshot["r06_equality"]), tuple(snapshot["baseline_shadow"])
    a, h = account.account_lanes(), health.entry_health_lanes()
    _need(len(account_rows) == len(a) == 3 and len(health_rows) == len(h) == 4
          and len(equality) == 4 and len(baseline) == 2
          and all(isinstance(proof, dict)
                  for proof in (*account_rows, *health_rows, *equality, *baseline)), "COVERAGE")
    _need({(row.get("consumer"), row.get("strategy_id")) for row in equality} == {
        ("ENTRY_MAIN", r06.MAIN_ID), ("ENTRY_SUB", r06.SUB_ID),
        ("GATEWAY", r06.MAIN_ID), ("GATEWAY", r06.SUB_ID),
    }, "R06_COVERAGE")
    _need(all(row.get("activation_authority") is False
              and row.get("trading_effect") == "NONE"
              and row.get("legacy_state") == "BLOCKED_INPUT_CONTRACT"
              and row.get("legacy_reason") == "R06_FINANCIAL_SOURCE_CHECKPOINT_IDENTITY_DRIFT"
              and row.get("directed_state") == "COMPATIBLE" for row in equality), "R06_VERDICT")
    # The fixed endpoint verifiers independently validate the positive
    # verdicts, provider and receipt identities, and exact observed rows.
    account.verify_private_account_shadow(plan, dict.fromkeys(a, "COMPATIBLE"), a, account_rows)
    health.verify_entry_health_shadow(plan, dict.fromkeys(h, "COMPATIBLE"), h, health_rows)
    baseline_scope = r06.baseline_lanes()
    r06.verify_baseline_shadow(plan, dict.fromkeys(baseline_scope, "COMPATIBLE"),
                               baseline_scope, baseline, equality)
    # The final full graph verifier separately admits the R06 dispositions.
    return account_rows, health_rows, equality, baseline


def _collect_sources(components, inventory, git_bytes, source_check):
    from component_dependency_prepare import registered_component_scope
    from component_registry_backfill import _protected_chain, _protected_read
    from component_registry_private_proof_collector import _check_process_root

    members = {member.component: member for member in inventory}
    scope = registered_component_scope()
    _need(_MEMBERS <= set(members), "MEMBER_SCOPE")
    roots = {}
    for name in _MEMBERS:
        member = members[name]
        root_name, units = scope[name]
        _need(tuple(p.unit for p in member.processes) == units
              and _SHA.fullmatch(member.source_commit) is not None, "MEMBER_IDENTITY")
        root = components / root_name / "releases" / member.source_commit
        _protected_chain(root)
        _check_process_root(member, root)
        git_bytes("merge-base", "--is-ancestor", member.source_commit, source_check())
        roots[name] = root
    installed, reviewed = {}, {}
    for name, path in sorted(_SOURCE_KEYS):
        target = roots[name] / path
        _protected_chain(target.parent)
        installed[name, path] = _protected_read(target, maximum=1024 * 1024)
        reviewed[name, path] = git_bytes("show", members[name].source_commit + ":" + path)
    _source_bytes(installed, reviewed)
    cohorts = {}
    for name in _HEALTH_READERS:
        proc = health._owner_process(members[name], roots[name], scope[name][1][0])
        try:
            cohorts[name] = (health._legacy_lifecycle_cohort(proc) if name == "LIFECYCLE_SUPERVISOR"
                             else health._owner_env(proc, "CRIPTA_RELEASE_COMMIT"))
        except health.HealthShadowBlocked as exc:
            raise AccountHealthCollectorBlocked(
                "ACCOUNT_HEALTH_COLLECTOR_COHORT_UNVERIFIED",
            ) from exc
    _need(all(_SHA.fullmatch(value) is not None for value in cohorts.values()), "COHORT")
    for name, root in roots.items():
        _check_process_root(members[name], root)
    return roots, installed, reviewed, cohorts


def collect_account_health(*, components, reviewed_main, git_bytes, source_check, inventory, plan):
    """Collect 12 directed lanes (13 samples); no activation capability."""
    import pwd

    from component_dependency_closure import verify_bundle
    from component_registry_backfill import inventory_digest

    _need(os.geteuid() == 0 and sys.platform == "linux"
          and components == Path("/srv/cripta/components")
          and _SHA.fullmatch(reviewed_main) is not None, "CONTROLLER_ACTOR")
    before = inventory_digest(inventory)
    members = {member.component: member for member in inventory}

    def pinned_main():
        source_check()
        return reviewed_main

    roots, installed, reviewed, cohorts = _collect_sources(
        components, inventory, git_bytes, pinned_main,
    )
    member = members["ENTRY_MAIN"]
    dependency = verify_bundle(components / "dependencies", member.dependency_digest)
    modules = tuple((name, git_bytes("show", reviewed_main + ":" + path))
                    for name, path in _MODULES)
    uid = pwd.getpwnam("cripta").pw_uid
    receipts = dict(plan.receipts)
    raw = _request(
        uid=uid, nonce=secrets.token_hex(16), dependency_digest=member.dependency_digest,
        modules=modules, releases={name: members[name].release() for name in _MEMBERS},
        receipts={name: receipts[name] for name in _MEMBERS - {"PRIVATE_RUNTIME"}},
        installed=installed, cohorts=cohorts, index=plan.index,
        reviewed_promotion=git_bytes("show", reviewed_main + ":" + _PROMOTION),
    )
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONPATH": str(roots["ENTRY_MAIN"] / "src") + ":"
           + str(dependency / "usr/lib/python3.12/site-packages")}
    source_check()
    try:
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", "cripta", "--", str(dependency / "usr/bin/python"),
             "-B", "-S", "-P", "-c", _PROGRAM],
            input=raw, capture_output=True, cwd="/", env=env, timeout=45, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AccountHealthCollectorBlocked("ACCOUNT_HEALTH_COLLECTOR_CHILD_UNVERIFIED") from exc
    rows = _read_result(result, raw, uid, plan)
    after = _collect_sources(components, inventory, git_bytes, pinned_main)
    _need(after == (roots, installed, reviewed, cohorts)
          and inventory_digest(inventory) == before, "INVENTORY_DRIFT")
    source_check()
    return rows

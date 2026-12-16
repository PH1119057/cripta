"""Fixed R06/R08/R10 market input shadow collector: four lanes, one snapshot.

Original consumer bytes and the physical provider/consumer inventory are
independently attested by the controller. No new market writer, Bybit request,
financial readiness or registry activation. The legacy producer ABI comparison
uses exact Git bytes, not a supplied allowlist or declared provider verdict.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import component_registry_observer_market_shadow as observer

_MODULE = "component_registry_market_collector"
_INFRA = "operations/infrastructure/"
_MODULES = (
    ("bybit_workbench.component_compatibility_registry",
     "src/bybit_workbench/component_compatibility_registry.py"),
    ("bybit_workbench.p90_component_contracts",
     "src/bybit_workbench/p90_component_contracts.py"),
    ("bybit_workbench.component_registry_runtime",
     "src/bybit_workbench/component_registry_runtime.py"),
    ("bybit_workbench.p90_registry_market_input",
     "src/bybit_workbench/p90_registry_market_input.py"),
    *((name, _INFRA + name + ".py") for name in (
        "component_registry_observer_market_shadow",
        "component_registry_remaining_sources",
        "component_registry_remaining_live",
        _MODULE,
    )),
)
_COMMON = {
    "src/bybit_workbench/market_data/exit_publication_reader.py":
        "17007f89bb687628190b91e6bfba6df07881c75a",
    "src/bybit_workbench/market_data/r10_execution_publication.py":
        "8732ab2594103379fe3fd9bd0da5d6a1267cacef",
    "src/bybit_workbench/market_data/shared_closed_candles.py":
        "cf0e4615c50f6b0d7d58140807db826969bf7db5",
    "src/bybit_workbench/domain/models.py": "7c1290f99f6f3fffce1637555f6ddb99e6ba6416",
    "src/bybit_workbench/market_identity.py": "88b0150b2b014f470c644c9e2866e182e787ca3b",
}
_CONSUMERS = frozenset({"ENTRY_OBSERVER", "EXIT", "PRIVATE_RUNTIME"})
_MEMBERS = _CONSUMERS | {"MARKET_SOURCE"}
_LANES = frozenset({observer.LANE, ("EXIT", "market-publication"),
                    ("EXIT", "market-quote"), ("PRIVATE_RUNTIME", "market-quote")})
_SOURCE_KEYS = frozenset((name, path) for name in _CONSUMERS for path in _COMMON) | frozenset(
    ("ENTRY_OBSERVER", path) for path in observer._SOURCE_BLOBS
)
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_MAX = 8 * 1024 * 1024


class MarketCollectorBlocked(RuntimeError):
    pass


def _need(ok, reason):
    if not ok:
        raise MarketCollectorBlocked("MARKET_SHADOW_COLLECTOR_" + reason)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _verify_sources(installed, reviewed):
    _need(set(installed) == set(reviewed) == _SOURCE_KEYS, "SOURCE_SCOPE")
    _need(all(0 < len(installed[key]) <= 1024 * 1024 and installed[key] == reviewed[key]
              for key in _SOURCE_KEYS), "SOURCE_IDENTITY")
    _need(all(observer._blob(installed[name, path]) == blob
              for name in _CONSUMERS for path, blob in _COMMON.items()), "SOURCE_IDENTITY")
    _need(observer.source_blobs_match({
        path: observer._blob(installed["ENTRY_OBSERVER", path])
        for path in observer._SOURCE_BLOBS
    }), "SOURCE_IDENTITY")
    _need(all(installed[name, path] == installed["ENTRY_OBSERVER", path]
              for name in _CONSUMERS for path in _COMMON), "SHARED_READER_DRIFT")


def _request(*, uid, nonce, dependency_digest, modules, releases, receipts, installed, abi):
    _need(type(uid) is int and uid > 0 and re.fullmatch(r"[a-f0-9]{32}", nonce) is not None
          and _DIGEST.fullmatch(dependency_digest) is not None, "ACTOR")
    _need(tuple(name for name, _ in modules) == tuple(name for name, _ in _MODULES)
          and all(0 < len(raw) <= 1024 * 1024 for _, raw in modules), "MODULES")
    _need(set(releases) == _MEMBERS and set(receipts) == _CONSUMERS, "SCOPE")
    _verify_sources(installed, installed)
    observer.verify_legacy_abi_bytes(abi)
    raw = _canonical({
        "uid": uid, "nonce": nonce, "dependency_digest": dependency_digest,
        "modules": [[name, data.hex()] for name, data in modules],
        "releases": {name: asdict(release) for name, release in releases.items()},
        "receipts": {name: data.hex() for name, data in receipts.items()},
        "sources": [[name, path, data.hex()]
                    for (name, path), data in sorted(installed.items())],
        "abi": [[path, old.hex(), new.hex()] for path, (old, new) in sorted(abi.items())],
    })
    _need(0 < len(raw) <= _MAX, "REQUEST_BOUNDS")
    return raw


_PROGRAM = """
import hashlib,json,os,sys,types
raw=sys.stdin.buffer.read(8388609)
if not 0<len(raw)<=8388608: raise RuntimeError('MARKET_SHADOW_REQUEST_BOUNDS')
req=json.loads(raw)
def audit(event,args):
    if event.startswith('socket.') or event in (
        'subprocess.Popen','os.system','os.exec','os.posix_spawn','os.fork',
        'os.forkpty','os.remove','os.rename','os.mkdir','os.rmdir','os.chmod',
        'os.chown','os.link','os.symlink','os.truncate'):
        raise RuntimeError('MARKET_SHADOW_IO_DENIED')
    if event=='open' and len(args)>2 and isinstance(args[2],int) and (
        args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)):
        raise RuntimeError('MARKET_SHADOW_WRITE_DENIED')
sys.addaudithook(audit)
if set(req)!= {'uid','nonce','dependency_digest','modules','releases','receipts','sources','abi'}:
    raise RuntimeError('MARKET_SHADOW_REQUEST_SCOPE')
if os.geteuid()!=req['uid'] or os.geteuid()==0 or not __debug__:
    raise RuntimeError('MARKET_SHADOW_ACTOR')
names=('bybit_workbench.component_compatibility_registry',
       'bybit_workbench.p90_component_contracts','bybit_workbench.component_registry_runtime',
       'bybit_workbench.p90_registry_market_input','component_registry_observer_market_shadow',
       'component_registry_remaining_sources','component_registry_remaining_live',
       'component_registry_market_collector')
if tuple(row[0] for row in req['modules'])!=names: raise RuntimeError('MARKET_SHADOW_MODULES')
for name,encoded in req['modules']:
    if name in sys.modules: raise RuntimeError('MARKET_SHADOW_IMPORT')
    data=bytes.fromhex(encoded)
    if not 0<len(data)<=1048576: raise RuntimeError('MARKET_SHADOW_MODULE_BOUNDS')
    m=types.ModuleType(name)
    m.__file__='<verified-market-shadow:'+name+'>'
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
    from bybit_workbench.component_compatibility_registry import ComponentRelease
    from bybit_workbench.domain import models
    from bybit_workbench.market_data import (
        exit_publication_reader,
        r10_execution_publication,
        shared_closed_candles,
    )
    from bybit_workbench import market_identity, p90_registry_market_input as market

    _need(set(request["releases"]) == _MEMBERS and set(request["receipts"]) == _CONSUMERS, "SCOPE")
    releases = {name: ComponentRelease(**row) for name, row in request["releases"].items()}
    _need(all(name == row.component_id for name, row in releases.items()), "MEMBER_IDENTITY")
    receipts = {name: bytes.fromhex(data) for name, data in request["receipts"].items()}
    sources = {(name, path): bytes.fromhex(data) for name, path, data in request["sources"]}
    abi = {path: (bytes.fromhex(old), bytes.fromhex(new)) for path, old, new in request["abi"]}
    _need(len(sources) == len(request["sources"]) and len(abi) == len(request["abi"]),
          "SOURCE_DUPLICATE")
    _verify_sources(sources, sources)
    observer.verify_legacy_abi_bytes(abi)
    _need(connection.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
          and connection.execute("SHOW transaction_read_only").fetchone() == ("on",),
          "ATOMIC_READ_ONLY")
    modules = {
        "src/bybit_workbench/market_data/exit_publication_reader.py": exit_publication_reader,
        "src/bybit_workbench/market_data/r10_execution_publication.py": r10_execution_publication,
        "src/bybit_workbench/market_data/shared_closed_candles.py": shared_closed_candles,
        "src/bybit_workbench/domain/models.py": models,
        "src/bybit_workbench/market_identity.py": market_identity,
    }
    _need(set(modules) == set(_COMMON) and all(
        Path(module.__file__).read_bytes() == sources["ENTRY_OBSERVER", path]
        for path, module in modules.items()
    ), "LOADED_READER")
    provider = releases["MARKET_SOURCE"]
    observer_sources = {path: sources["ENTRY_OBSERVER", path] for path in observer._SOURCE_BLOBS}
    try:
        first = observer.attest_observer_market_input(
            connection, consumer=releases["ENTRY_OBSERVER"], provider=provider,
            receipt=receipts["ENTRY_OBSERVER"], installed_sources=observer_sources,
            reviewed_sources=observer_sources, observed_at=observed_at,
            source_checkout=Path("/srv/cripta/source_checkout"), reviewed_abi_sources=abi,
        )
    except Exception as exc:
        setattr(exc, "market_component", "ENTRY_OBSERVER")
        setattr(exc, "market_lane", "market-publication")
        raise
    remaining = market.attest_market_input_lanes(
        connection, observed_at=observed_at, provider=provider,
        consumers={name: releases[name] for name in ("EXIT", "PRIVATE_RUNTIME")},
        receipts={name: receipts[name] for name in ("EXIT", "PRIVATE_RUNTIME")},
    )
    result = (first, *remaining)
    _need(len(result) == 4 and {(row["consumer"], row["lane"]) for row in result} == _LANES
          and len({(row["source_session_id"], row["publication_id"]) for row in result}) == 1,
          "PUBLICATION_SPLIT")
    return result


def _snapshot_observed_at(connection):
    # A SELECT establishes the repeatable-read snapshot before clock_timestamp
    # is evaluated. A publication committed after an earlier Python timestamp
    # but before this snapshot must not be misclassified as future-dated.
    row = connection.execute("SELECT pg_catalog.clock_timestamp()").fetchone()
    _need(isinstance(row, tuple) and len(row) == 1
          and isinstance(row[0], datetime) and row[0].utcoffset() is not None,
          "SNAPSHOT_CLOCK")
    return row[0].astimezone(UTC)


def serve_snapshot(request):
    import psycopg
    from psycopg import IsolationLevel

    from bybit_workbench.market_data.entry_publication_reader import (
        ClosedRefTemporarilyUnavailable,
        ObserverPublicationPending,
    )

    from bybit_workbench.p90_registry_market_input import (
        MarketQuoteRefAgePending,
        MarketQuoteSamplePending,
    )

    # Only exact typed temporary refusals may request a new complete
    # atomic snapshot. Structural, identity and other refusals stay fatal.
    for attempt in range(3):
        try:
            with psycopg.connect(
                host="/var/run/postgresql", port=5432, dbname="cripta", user="cripta",
                connect_timeout=5, requirepeer="postgres",
                options=("-c default_transaction_read_only=on "
                         "-c statement_timeout=5000 -c lock_timeout=1000"),
            ) as connection:
                connection.isolation_level = IsolationLevel.REPEATABLE_READ
                connection.read_only = True
                try:
                    return attest_snapshot(connection, request, observed_at=_snapshot_observed_at(connection))
                finally:
                    connection.rollback()
        except Exception as exc:
            temporary = isinstance(exc, (
                ClosedRefTemporarilyUnavailable, ObserverPublicationPending,
                MarketQuoteSamplePending, MarketQuoteRefAgePending,
            ))
            retry = (temporary and _temporary_reason(type(exc).__name__, str(exc))
                     and attempt < 2)
            print(_DIAGNOSTIC_PREFIX + _canonical(
                _failure_diagnostic(exc, attempt + 1, retry=retry)
            ).decode("ascii"), file=sys.stderr, flush=True)
            if not retry:
                raise
            time.sleep(0.5 * (attempt + 1))
    raise MarketCollectorBlocked("MARKET_SHADOW_COLLECTOR_SNAPSHOT_UNAVAILABLE")


_DIAGNOSTIC_PREFIX = "MARKET_SHADOW_DIAGNOSTIC="
_SYMBOLS = frozenset({"APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT"})
_TYPED_EXCEPTIONS = frozenset({
    "ObserverPublicationPending", "ClosedRefTemporarilyUnavailable",
    "ClosedRefStructuralError", "EntryPublicationUnavailable", "ExitPublicationUnavailable",
    "R10ExecutionPublicationUnavailable", "DirectedMarketInputBlocked",
    "MarketQuoteSamplePending", "MarketQuoteRefAgePending",
    "ObserverMarketShadowBlocked", "MarketCollectorBlocked",
})
_OTHER_EXCEPTIONS = frozenset({
    "KeyError", "TypeError", "ValueError", "AttributeError", "ImportError",
    "ModuleNotFoundError", "RuntimeError", "OperationalError", "QueryCanceled",
    "LockNotAvailable", "PermissionError", "FileNotFoundError", "AssertionError",
    "UNKNOWN_EXCEPTION",
})
_DIAGNOSTIC_LANES = _LANES | {("MARKET_SOURCE", "market-publication")}
_TEMPORARY_REASONS = {
    "ObserverPublicationPending": "R06_PUBLICATION_IDENTITY_OR_AGE_INVALID",
    "ClosedRefTemporarilyUnavailable": "R06_CLOSED_REF_TEMPORARILY_UNAVAILABLE",
    "MarketQuoteSamplePending": "MARKET_SHADOW_NO_POSITIVE_SAMPLE:market-quote",
}


def _temporary_reason(kind, reason):
    if kind == "MarketQuoteRefAgePending":
        return reason in {
            "MARKET_SHADOW_INPUT_UNVERIFIED:market-quote:" + symbol
            + ":R10_EXECUTION_TICKER_REF_OR_AGE_INVALID" for symbol in _SYMBOLS
        }
    return _TEMPORARY_REASONS.get(kind) == reason


def _safe_reason(kind, reason):
    if kind not in _TYPED_EXCEPTIONS or not isinstance(reason, str) or len(reason) > 240:
        return "UNCLASSIFIED"
    if re.fullmatch(r"(?:R06_|R08_|R10_|MARKET_SHADOW_|OBSERVER_MARKET_SHADOW_|"
                    r"BLOCKED_INPUT_CONTRACT:)[A-Z0-9_:]{1,160}", reason):
        return reason
    if kind in (
        "DirectedMarketInputBlocked", "MarketQuoteSamplePending", "MarketQuoteRefAgePending",
    ):
        if re.fullmatch(
            r"(?:MARKET_SHADOW_DIVERGENCE|MARKET_SHADOW_NO_POSITIVE_SAMPLE):"
            r"market-(?:publication|quote)", reason,
        ):
            return reason
        matched = re.fullmatch(
            r"MARKET_SHADOW_INPUT_UNVERIFIED:(market-(?:publication|quote)):"
            r"([A-Z0-9]+):(R(?:08|10)_[A-Z0-9_:]{1,140}|UNCLASSIFIED)", reason,
        )
        if matched and matched[2] in _SYMBOLS:
            return reason
        if re.fullmatch(r"BLOCKED_INPUT_CONTRACT:market-(?:publication|quote):"
                        r"[A-Z0-9_]{1,120}", reason):
            return reason
    return "UNCLASSIFIED"


def _failure_diagnostic(exc, attempt, *, retry):
    kind = type(exc).__name__
    if kind not in _TYPED_EXCEPTIONS | _OTHER_EXCEPTIONS:
        kind = "UNKNOWN_EXCEPTION"
    reason = _safe_reason(kind, str(exc))
    component = getattr(exc, "market_component", None)
    lane = getattr(exc, "market_lane", None)
    symbol = getattr(exc, "market_symbol", None)
    if (component, lane) not in _DIAGNOSTIC_LANES:
        component = lane = None
    if symbol not in _SYMBOLS or component is None:
        symbol = None
    return {
        "schema": 1, "exception": kind, "reason": reason, "component": component,
        "lane": lane, "symbol": symbol, "attempt": attempt,
        "disposition": "RETRY" if retry else "STOP",
    }


def _child_diagnostics(result):
    """Bounded typed coordinates only, never forward raw child stderr."""
    raw = getattr(result, "stderr", b"")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 16384:
        return ()
    rows = []
    for line in raw.decode("ascii", errors="replace").splitlines():
        if not line.startswith(_DIAGNOSTIC_PREFIX):
            continue
        try:
            row = json.loads(line[len(_DIAGNOSTIC_PREFIX):])
        except ValueError:
            return ()
        if not isinstance(row, dict) or set(row) != {
            "schema", "exception", "reason", "component", "lane", "symbol",
            "attempt", "disposition",
        }:
            return ()
        kind, reason = row["exception"], row["reason"]
        component, lane, symbol = row["component"], row["lane"], row["symbol"]
        if (not all(isinstance(x, str) for x in (kind, reason, row["disposition"]))
                or any(x is not None and not isinstance(x, str)
                       for x in (component, lane, symbol))
                or type(row["schema"]) is not int or row["schema"] != 1
                or kind not in _TYPED_EXCEPTIONS | _OTHER_EXCEPTIONS
                or (reason != "UNCLASSIFIED" and _safe_reason(kind, reason) != reason)
                or (component, lane) not in _DIAGNOSTIC_LANES | {(None, None)}
                or (symbol is not None and (symbol not in _SYMBOLS or component is None))
                or type(row["attempt"]) is not int or row["attempt"] != len(rows) + 1
                or not 1 <= row["attempt"] <= 3
                or row["disposition"] not in {"RETRY", "STOP"}
                or (rows and rows[-1]["disposition"] != "RETRY")
                or (row["disposition"] == "RETRY" and (
                    row["attempt"] == 3 or not _temporary_reason(kind, reason)
                ))):
            return ()
        rows.append(row)
    return tuple(rows)


def _child_refusal(result):
    """Diagnostic only; neither stderr nor a reason string grants acceptance."""
    rows = _child_diagnostics(result)
    if rows and rows[-1]["disposition"] == "STOP":
        kind, reason = rows[-1]["exception"], rows[-1]["reason"]
        if reason == "UNCLASSIFIED":
            return "CHILD_" + kind.upper()
    else:
        raw = getattr(result, "stderr", b"")
        if not isinstance(raw, bytes) or not 0 < len(raw) <= 16384:
            return "CHILD_REFUSED"
        lines = raw.decode("ascii", errors="replace").strip().splitlines()
        if not lines:
            return "CHILD_REFUSED"
        matched = re.fullmatch(
            r"(?:[a-zA-Z_][a-zA-Z0-9_]*\.)*([a-zA-Z_][a-zA-Z0-9_]*): (.{1,240})",
            lines[-1],
        )
        if not matched:
            return "CHILD_REFUSED"
        kind, reason = matched[1], _safe_reason(matched[1], matched[2])
        if reason == "UNCLASSIFIED":
            return "CHILD_REFUSED"
    if kind == "ObserverPublicationPending" and reason == "R06_PUBLICATION_IDENTITY_OR_AGE_INVALID":
        return "CHILD_R06_PUBLICATION_AGE_PENDING"
    return "CHILD_" + reason.replace(":", "_").replace("-", "_").upper()


def _read_result(result, raw, uid, plan):
    from component_registry_backfill import verify_market_shadow_evidence

    for diagnostic in _child_diagnostics(result):
        print(_DIAGNOSTIC_PREFIX + _canonical(diagnostic).decode("ascii"),
              file=sys.stderr, flush=True)
    _need(result.returncode == 0 and 0 < len(result.stdout) <= 65536, _child_refusal(result))
    try:
        row = json.loads(result.stdout)
    except (ValueError, UnicodeError) as exc:
        raise MarketCollectorBlocked("MARKET_SHADOW_COLLECTOR_CHILD_FORMAT") from exc
    _need(isinstance(row, dict) and set(row) == {
        "schema", "uid", "request_sha256", "snapshot",
    } and row["schema"] == 1 and row["uid"] == uid
          and row["request_sha256"] == hashlib.sha256(raw).hexdigest()
          and _canonical(row) == result.stdout, "CHILD_IDENTITY")
    snapshot = row["snapshot"]
    _need(isinstance(snapshot, list) and len(snapshot) == 4
          and all(isinstance(proof, dict) for proof in snapshot)
          and {(proof.get("consumer"), proof.get("lane")) for proof in snapshot} == _LANES,
          "COVERAGE")
    first = tuple(proof for proof in snapshot if proof.get("evidence_kind") == observer.OBSERVER_MARKET_KIND)
    remaining = tuple(proof for proof in snapshot if proof not in first)
    point = observer.verify_observer_market_shadow(plan, _LANES, first)
    verify_market_shadow_evidence(plan, _LANES, remaining)
    _need(point is not None and all(
        (proof["source_session_id"], proof["publication_id"]) == point for proof in remaining
    ), "PUBLICATION_SPLIT")
    return tuple(snapshot)


def _collect_sources(components, reviewed_main, inventory, git_bytes, source_check):
    from component_dependency_prepare import registered_component_scope
    from component_registry_backfill import _protected_chain, _protected_read
    from component_registry_private_proof_collector import _check_process_root

    members = {member.component: member for member in inventory}
    scope = registered_component_scope()
    _need(_MEMBERS <= set(members), "MEMBER_SCOPE")
    roots = {}
    source_check()
    for name in _MEMBERS:
        member = members[name]
        root_name, units = scope[name]
        _need(tuple(p.unit for p in member.processes) == units
              and _SHA.fullmatch(member.source_commit) is not None, "MEMBER_IDENTITY")
        root = components / root_name / "releases" / member.source_commit
        _protected_chain(root)
        _check_process_root(member, root)
        git_bytes("merge-base", "--is-ancestor", member.source_commit, reviewed_main)
        roots[name] = root
    installed, reviewed = {}, {}
    for name, path in sorted(_SOURCE_KEYS):
        target = roots[name] / path
        _protected_chain(target.parent)
        installed[name, path] = _protected_read(target, maximum=1024 * 1024)
        reviewed[name, path] = git_bytes("show", members[name].source_commit + ":" + path)
    _verify_sources(installed, reviewed)
    abi = {path: (git_bytes("show", members["MARKET_SOURCE"].source_commit + ":" + path),
                  git_bytes("show", members["ENTRY_OBSERVER"].source_commit + ":" + path))
           for path in observer._ABI_PATHS}
    observer.verify_legacy_abi_bytes(abi)
    for name, root in roots.items():
        _check_process_root(members[name], root)
    source_check()
    return roots, installed, reviewed, abi


def collect_market_shadow(*, components, reviewed_main, git_bytes, source_check, inventory, plan):
    """Four actual input contract lanes, not live Exit/ARM behavior acceptance."""
    import pwd

    from component_dependency_closure import verify_bundle
    from component_registry_backfill import inventory_digest

    _need(os.geteuid() == 0 and sys.platform == "linux"
          and components == Path("/srv/cripta/components")
          and _SHA.fullmatch(reviewed_main) is not None, "CONTROLLER_ACTOR")
    before = inventory_digest(inventory)
    members = {member.component: member for member in inventory}
    roots, installed, reviewed, abi = _collect_sources(
        components, reviewed_main, inventory, git_bytes, source_check,
    )
    member = members["ENTRY_OBSERVER"]
    dependency = verify_bundle(components / "dependencies", member.dependency_digest)
    modules = tuple((name, git_bytes("show", reviewed_main + ":" + path))
                    for name, path in _MODULES)
    uid = pwd.getpwnam("cripta").pw_uid
    receipts = dict(plan.receipts)
    raw = _request(
        uid=uid, nonce=secrets.token_hex(16), dependency_digest=member.dependency_digest,
        modules=modules, releases={name: members[name].release() for name in _MEMBERS},
        receipts={name: receipts[name] for name in _CONSUMERS}, installed=installed, abi=abi,
    )
    root = roots["ENTRY_OBSERVER"]
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONPATH": str(root / "src") + ":" + str(root) + ":"
           + str(dependency / "usr/lib/python3.12/site-packages")}
    source_check()
    try:
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", "cripta", "--", str(dependency / "usr/bin/python"),
             "-B", "-S", "-P", "-c", _PROGRAM],
            input=raw, capture_output=True, cwd="/", env=env, timeout=45, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MarketCollectorBlocked("MARKET_SHADOW_COLLECTOR_CHILD_UNVERIFIED") from exc
    rows = _read_result(result, raw, uid, plan)
    after = _collect_sources(components, reviewed_main, inventory, git_bytes, source_check)
    _need(after == (roots, installed, reviewed, abi)
          and inventory_digest(inventory) == before, "INVENTORY_DRIFT")
    source_check()
    return rows

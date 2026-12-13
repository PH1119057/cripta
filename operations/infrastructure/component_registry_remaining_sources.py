"""Fixed source provenance for the six remaining #865 input lanes.

This is diagnostic evidence only. A matching Git blob is not an executable
contract proof, nor does it permit a registry selection or financial action.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping

ENTRY = "operations/connectivity/universal_entry_consumer.py"
PRIVATE = "operations/connectivity/private_runtime.py"
EXIT = "operations/connectivity/universal_exit_consumer.py"
CONTINUOUS = "operations/connectivity/p90_r06_exit_owner.py"
FIRSTFILL = "operations/connectivity/p90_real_independent_exit.py"
NATIVE = "operations/monitoring/native_public_trade_source.py"
BROKER = "operations/monitoring/p90l90_real_postfill_source_broker.py"
POSTFILL_CLIENT = "operations/connectivity/p90l90_real_postfill_source_client.py"
ENTRY_LIB = "src/bybit_workbench/universal_entry/"
EXIT_LIB = "src/bybit_workbench/universal_exit/"
MARKET_LIB = "src/bybit_workbench/market_data/"
POSITION = "src/bybit_workbench/strategy_position.py"
BINDING = "src/bybit_workbench/strategy_position_binding.py"

_ENTRY_CONSUMER = (PRIVATE, BINDING)
_ENTRY_PROVIDER = (ENTRY, ENTRY_LIB + "execution_bridge.py")
_EXIT_CONSUMER = (PRIVATE, EXIT_LIB + "execution_bridge.py", EXIT_LIB + "execution_store.py",
                  EXIT_LIB + "p90l90_exchange_safety.py")
_EXIT_PROVIDER = (EXIT, CONTINUOUS, FIRSTFILL, EXIT_LIB + "p90l90_real_exit_execution.py",
                  EXIT_LIB + "execution_bridge.py", EXIT_LIB + "execution_store.py")
# (provider, contract id, consumer files, provider files)
_SCOPE = {
    ("PRIVATE_RUNTIME", "entry-main-command"): (
        "ENTRY_MAIN", "p90.entry.execution-command", _ENTRY_CONSUMER, _ENTRY_PROVIDER),
    ("PRIVATE_RUNTIME", "entry-sub-command"): (
        "ENTRY_SUB", "p90.entry.execution-command", _ENTRY_CONSUMER, _ENTRY_PROVIDER),
    ("PRIVATE_RUNTIME", "exit-command"): (
        "EXIT", "p90.exit.execution-command", _EXIT_CONSUMER, _EXIT_PROVIDER),
    ("EXIT", "private-position"): (
        "PRIVATE_RUNTIME", "p90.private.protected-position",
        (CONTINUOUS, EXIT_LIB + "p90l90_real_position_provider.py", EXIT_LIB + "loader.py",
         EXIT_LIB + "p90l90_real_observation.py",
         "src/bybit_workbench/exchange_position_identity.py"),
        (PRIVATE, POSITION, BINDING)),
    ("EXIT", "postfill-source"): (
        "MARKET_SOURCE", "p90.market.postfill-window",
        (FIRSTFILL, POSTFILL_CLIENT, EXIT_LIB + "p90l90_real_private_ipc.py",
         EXIT_LIB + "p90l90_real_postfill_port.py",
         MARKET_LIB + "p90l90_real_publication_postfill.py",
         MARKET_LIB + "p90l90_real_publication_parity.py"),
        (NATIVE, BROKER, EXIT_LIB + "p90l90_real_private_ipc.py",
         EXIT_LIB + "p90l90_real_observation.py", ENTRY_LIB + "trade_mirror.py",
         MARKET_LIB + "p90l90_real_durable_postfill_source.py",
         MARKET_LIB + "p90l90_real_publication_postfill.py")),
    ("EXIT", "native-mfe-closed5m"): (
        "MARKET_SOURCE", "p90.market.native-mfe-closed5m",
        (CONTINUOUS, MARKET_LIB + "entry_publication_reader.py",
         ENTRY_LIB + "p90l90_scoped_native_source.py", EXIT_LIB + "p90l90_real_mfe.py",
         EXIT_LIB + "p90l90_real_mfe_ledger.py", EXIT_LIB + "p90l90_real_closed_exit_port.py"),
        (NATIVE, MARKET_LIB + "market_publication.py",
         "operations/monitoring/public_market_source_union_capture.py")),
}


class RemainingSourceBlocked(RuntimeError):
    pass


def remaining_lanes() -> frozenset[tuple[str, str]]:
    return frozenset(_SCOPE)


def source_pairs() -> frozenset[tuple[str, str]]:
    return frozenset(
        (component, path)
        for (consumer, _), (provider, _, inputs, outputs) in _SCOPE.items()
        for component, files in ((consumer, inputs), (provider, outputs))
        for path in files
    )


def verify_source_bytes(
    installed: Mapping[tuple[str, str], bytes], reviewed: Mapping[tuple[str, str], bytes],
) -> dict[tuple[str, str], str]:
    """Only accept the complete fixed scope, never infer behavior from equality."""
    if set(installed) != source_pairs() or set(reviewed) != source_pairs():
        raise RemainingSourceBlocked("REMAINING_SOURCE_SCOPE")
    result = {}
    for key in sorted(installed):
        raw = installed[key]
        if not raw or len(raw) > 1024 * 1024 or raw != reviewed[key]:
            raise RemainingSourceBlocked("REMAINING_SOURCE_BYTES:" + ":".join(key))
        result[key] = hashlib.sha256(raw).hexdigest()
    return result


def require_endpoint_attestation(
    reviewed_lanes: frozenset[tuple[str, str]], *, plan=None, inventory=(),
    legacy=None, evidence=(),
) -> None:
    """Require independently derived, generation-bound endpoint evidence."""
    if not (remaining_lanes() & reviewed_lanes):
        if evidence:
            raise RemainingSourceBlocked("REMAINING_ENDPOINT_ATTESTATION_SCOPE")
        return
    if plan is None or not inventory or legacy is None or not evidence:
        raise RemainingSourceBlocked("REMAINING_ENDPOINT_ATTESTATION_MISSING")
    from component_registry_remaining_live import verify_endpoint_evidence

    verify_endpoint_evidence(plan, inventory, reviewed_lanes, legacy, evidence)


def source_diagnostics(plan, inventory, installed, reviewed):
    """Bind diagnostics to the exact inventory, directed receipt and generation."""
    from dataclasses import asdict

    from bybit_workbench.component_compatibility_registry import (
        ResolutionState,
        resolve_receipt_input,
    )
    from bybit_workbench.p90_component_contracts import declared_requirements
    from component_registry_backfill import inventory_digest
    from component_registry_receipts import parse

    files = verify_source_bytes(installed, reviewed)
    physical = inventory_digest(inventory)
    members = {member.component: member for member in inventory}
    index = parse(plan.index)
    receipts = dict(plan.receipts)
    rows = []
    for (consumer, lane), (provider, contract, inputs, outputs) in sorted(_SCOPE.items()):
        if consumer not in members or provider not in members:
            raise RemainingSourceBlocked("REMAINING_SOURCE_MEMBER")
        cr, pr = members[consumer].release(), members[provider].release()
        raw = receipts[consumer]
        receipt_digest = hashlib.sha256(raw).hexdigest()
        if (index["members"][consumer]["release"] != asdict(cr)
                or index["members"][provider]["release"] != asdict(pr)
                or index["members"][consumer]["receipt_digest"] != receipt_digest):
            raise RemainingSourceBlocked("REMAINING_SOURCE_IDENTITY")
        requirements = [r for r in declared_requirements(cr) if r.requirement_id == lane]
        if (len(requirements) != 1 or requirements[0].contract_id != contract
                or requirements[0].provider_component_id != provider):
            raise RemainingSourceBlocked("REMAINING_SOURCE_CONTRACT")
        result = resolve_receipt_input(receipt=parse(raw), consumer=cr, requirement=requirements[0])
        if (result.state != ResolutionState.COMPATIBLE or result.provider != pr
                or result.generation_id != plan.generation_id):
            raise RemainingSourceBlocked("REMAINING_SOURCE_RESOLUTION")
        rows.append({
            "evidence_kind": "REMAINING_ENDPOINT_SOURCE_DIAGNOSTIC",
            "consumer": consumer, "lane": lane, "contract_id": contract,
            "generation_id": result.generation_id, "receipt_sha256": receipt_digest,
            "inventory_sha256": physical,
            "consumer_release": asdict(cr), "provider_release": asdict(pr),
            "consumer_sources": {path: files[(consumer, path)] for path in inputs},
            "provider_sources": {path: files[(provider, path)] for path in outputs},
            "endpoint_attestation": "NOT_VERIFIED", "trading_effect": "NONE",
            "activation_authority": False,
        })
    return tuple(rows)


def _read_source_bytes(*, components, git_bytes, source_check, inventory):
    """Read-only, fixed source scope under the existing controller actor."""
    import os

    from component_registry_backfill import (
        _protected_chain,
        _protected_read,
        inventory_digest,
    )
    from component_registry_private_proof_collector import _check_process_root

    if os.geteuid() != 0:
        raise RemainingSourceBlocked("REMAINING_SOURCE_ACTOR")
    before = inventory_digest(inventory)
    members = {member.component: member for member in inventory}
    roots = {}
    installed = {}
    reviewed = {}
    source_check()
    for component, path in sorted(source_pairs()):
        member = members.get(component)
        if member is None:
            raise RemainingSourceBlocked("REMAINING_SOURCE_MEMBER")
        root = components / component.lower() / "releases" / member.source_commit
        roots[component] = root
        _protected_chain(root / path.rsplit("/", 1)[0])
        _check_process_root(member, root)
        installed[component, path] = _protected_read(root / path, maximum=1024 * 1024)
        reviewed[component, path] = git_bytes("show", member.source_commit + ":" + path)
    for component, root in roots.items():
        _check_process_root(members[component], root)
    source_check()
    if inventory_digest(inventory) != before:
        raise RemainingSourceBlocked("REMAINING_SOURCE_INVENTORY_DRIFT")
    verify_source_bytes(installed, reviewed)
    return installed, reviewed

def collect_source_diagnostics(*, components, git_bytes, source_check, inventory, plan):
    installed, reviewed = _read_source_bytes(
        components=components, git_bytes=git_bytes, source_check=source_check,
        inventory=inventory,
    )
    return source_diagnostics(plan, inventory, installed, reviewed)


_REPLAY_PATH = "operations/infrastructure/component_registry_remaining_replay.py"
_REPLAY_MAX = 8 * 1024 * 1024
_REPLAY_LANES = frozenset(lane for _, lane in _SCOPE)
_EXIT_MARKET_REPLAY_LANES = frozenset({"postfill-source", "native-mfe-closed5m"})


def exit_market_source_pairs():
    return frozenset(
        (component, path)
        for (consumer, lane), (provider, _, inputs, outputs) in _SCOPE.items()
        if consumer == "EXIT" and lane in _EXIT_MARKET_REPLAY_LANES
        for component, files in ((consumer, inputs), (provider, outputs))
        for path in files
    )

# A fixed management child, not a runtime entrypoint or user-selected command.
# No external socket, subprocess or persistent writes are permitted by this
# Python probe. Its reviewed code uses only synthetic database/transport ports.
_REPLAY_PROGRAM = """
import hashlib,json,os,sys,types
def audit(event,args):
    if event.startswith('socket.') or event in (
        'subprocess.Popen','os.system','os.exec','os.posix_spawn','os.fork',
        'os.forkpty','os.remove','os.rename','os.mkdir','os.rmdir','os.chmod',
        'os.chown','os.link','os.symlink','os.truncate'):
        raise RuntimeError('REMAINING_REPLAY_IO_DENIED')
    if event=='open' and len(args)>2 and isinstance(args[2],int) and (
        args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)):
        raise RuntimeError('REMAINING_REPLAY_WRITE_DENIED')
sys.addaudithook(audit)
raw=sys.stdin.buffer.read(8388609)
if not 0<len(raw)<=8388608: raise RuntimeError('REPLAY_BOUNDS')
req=json.loads(raw)
if os.geteuid()!=req['uid'] or os.geteuid()==0 or not __debug__:
    raise RuntimeError('REPLAY_ACTOR')
name='component_registry_remaining_replay'
if name in sys.modules: raise RuntimeError('REPLAY_IMPORT_DRIFT')
module=types.ModuleType(name)
module.__file__='<verified-remaining-replay>'
sys.modules[name]=module
data=bytes.fromhex(req['module'])
if not 0<len(data)<=1048576: raise RuntimeError('REPLAY_MODULE_BOUNDS')
exec(compile(data,module.__file__,'exec'),module.__dict__)
sources={(c,p):bytes.fromhex(b) for c,p,b in req['sources']}
if len(sources)!=len(req['sources']): raise RuntimeError('REPLAY_DUPLICATE_SOURCE')
if req.get('exit_market') is True:
    result=module.replay_exit_market(sources)
else:
    result=module.replay(sources)
out={'schema':1,'uid':os.geteuid(),'request_sha256':hashlib.sha256(raw).hexdigest(),
     'replay':result}
sys.stdout.buffer.write(json.dumps(out,sort_keys=True,separators=(',',':')).encode('ascii'))
"""


def _canonical(value):
    import json

    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _replay_request(installed, module, uid, nonce, *, exit_market=False):
    expected = exit_market_source_pairs() if exit_market else source_pairs()
    if (set(installed) != expected or not 0 < len(module) <= 1024 * 1024
            or uid <= 0 or len(nonce) != 32):
        raise RemainingSourceBlocked("REMAINING_REPLAY_REQUEST_SCOPE")
    raw = _canonical({
        "uid": uid, "nonce": nonce, "module": module.hex(),
        **({"exit_market": True} if exit_market else {}),
        "sources": [[c, p, b.hex()] for (c, p), b in sorted(installed.items())],
    })
    if not 0 < len(raw) <= _REPLAY_MAX:
        raise RemainingSourceBlocked("REMAINING_REPLAY_REQUEST_BOUNDS")
    return raw


def _replay_result(result, raw, uid, *, exit_market=False):
    import json

    if result.returncode != 0 or not 0 < len(result.stdout) <= 65536:
        raise RemainingSourceBlocked("REMAINING_REPLAY_CHILD_REFUSED")
    try:
        row = json.loads(result.stdout)
    except (ValueError, UnicodeError) as exc:
        raise RemainingSourceBlocked("REMAINING_REPLAY_CHILD_FORMAT") from exc
    if (not isinstance(row, dict) or set(row) != {"schema", "uid", "request_sha256", "replay"}
            or row["schema"] != 1 or row["uid"] != uid
            or row["request_sha256"] != hashlib.sha256(raw).hexdigest()
            or _canonical(row) != result.stdout):
        raise RemainingSourceBlocked("REMAINING_REPLAY_CHILD_IDENTITY")
    outcomes = row["replay"]
    expected = _EXIT_MARKET_REPLAY_LANES if exit_market else _REPLAY_LANES
    if (not isinstance(outcomes, dict) or set(outcomes) != expected
            or any(state != "PASS_SYNTHETIC"
                   and (lane, state) != ("private-position", "BLOCKED_POSITION_PLAN_REPLAY")
                   for lane, state in outcomes.items())):
        raise RemainingSourceBlocked("REMAINING_REPLAY_CHILD_SCOPE")
    return outcomes


def collect_remaining_replay(
    *, components, reviewed_main, git_bytes, source_check, inventory, plan,
):
    """All six actual-source synthetic replays, bound to the initial draft graph.

    This is deliberately not a full endpoint attestor: independent production
    schema/endpoint evidence and exact candidate C2 still gate registry admission.
    """
    import os
    import pwd
    import re
    import secrets
    import subprocess
    import sys

    from component_dependency_closure import verify_bundle
    from component_registry_backfill import inventory_digest

    if (os.geteuid() != 0 or sys.platform != "linux"
            or re.fullmatch(r"[a-f0-9]{40}", reviewed_main) is None):
        raise RemainingSourceBlocked("REMAINING_REPLAY_ACTOR")
    before = inventory_digest(inventory)
    installed, reviewed = _read_source_bytes(
        components=components, git_bytes=git_bytes, source_check=source_check,
        inventory=inventory,
    )
    rows = source_diagnostics(plan, inventory, installed, reviewed)
    member = next(m for m in inventory if m.component == "EXIT")
    root = components / "exit" / "releases" / member.source_commit
    dependency = verify_bundle(components / "dependencies", member.dependency_digest)
    uid = pwd.getpwnam("cripta").pw_uid
    module = git_bytes("show", reviewed_main + ":" + _REPLAY_PATH)
    raw = _replay_request(installed, module, uid, secrets.token_hex(16))
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONPATH": str(root / "src") + ":"
           + str(dependency / "usr/lib/python3.12/site-packages")}
    source_check()
    try:
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", "cripta", "--", str(dependency / "usr/bin/python"),
             "-B", "-S", "-P", "-c", _REPLAY_PROGRAM],
            input=raw, capture_output=True, cwd="/", env=env, timeout=45, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RemainingSourceBlocked("REMAINING_REPLAY_CHILD_UNVERIFIED") from exc
    outcomes = _replay_result(result, raw, uid)
    after, again = _read_source_bytes(
        components=components, git_bytes=git_bytes, source_check=source_check,
        inventory=inventory,
    )
    if (after != installed or again != reviewed or inventory_digest(inventory) != before):
        raise RemainingSourceBlocked("REMAINING_REPLAY_INVENTORY_DRIFT")
    source_check()
    return tuple({**row, "synthetic_replay": outcomes[row["lane"]],
                  "synthetic_replay_kind": "EXACT_INSTALLED_SOURCE_NO_IO",
                  "signed_exchange_proof": "NOT_CHECKED_HERE"} for row in rows)


def require_synthetic_replay(rows):
    """Do not permit a known replay mismatch to be masked by a legacy verdict."""
    keys = [(row.get("consumer"), row.get("lane")) for row in rows]
    if len(keys) != len(_SCOPE) or set(keys) != set(_SCOPE):
        raise RemainingSourceBlocked("REMAINING_REPLAY_COVERAGE")
    for row in rows:
        if row.get("synthetic_replay") != "PASS_SYNTHETIC":
            raise RemainingSourceBlocked("REMAINING_REPLAY_BLOCKED:" + row["lane"])
        if (row.get("endpoint_attestation") != "NOT_VERIFIED"
                or row.get("activation_authority") is not False
                or row.get("signed_exchange_proof") != "NOT_CHECKED_HERE"):
            raise RemainingSourceBlocked("REMAINING_REPLAY_AUTHORITY")



def replay_exit_market_candidate(
    *, candidate_root, market_root, dependency, reviewed_main, git_bytes, source_check,
):
    """Fixed two-lane no-I/O probe against sealed candidate and verified provider."""
    import os
    import pwd
    import re
    import secrets
    import subprocess
    import sys

    from component_registry_backfill import _protected_chain, _protected_read

    if (os.geteuid() != 0 or sys.platform != "linux"
            or re.fullmatch(r"[a-f0-9]{40}", reviewed_main) is None):
        raise RemainingSourceBlocked("REMAINING_REPLAY_ACTOR")
    roots = {"EXIT": candidate_root, "MARKET_SOURCE": market_root}

    def read():
        result = {}
        for component, path in sorted(exit_market_source_pairs()):
            root = roots[component]
            file = root / path
            _protected_chain(file.parent)
            raw = _protected_read(file, maximum=1024 * 1024)
            if not raw or raw != git_bytes("show", root.name + ":" + path):
                raise RemainingSourceBlocked("REMAINING_REPLAY_CANDIDATE_SOURCE_DRIFT")
            result[component, path] = raw
        return result

    source_check()
    installed = read()
    uid = pwd.getpwnam("cripta").pw_uid
    module = git_bytes("show", reviewed_main + ":" + _REPLAY_PATH)
    raw = _replay_request(installed, module, uid, secrets.token_hex(16), exit_market=True)
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONPATH": str(candidate_root / "src") + ":"
           + str(dependency / "usr/lib/python3.12/site-packages")}
    try:
        result = subprocess.run(
            ["/usr/sbin/runuser", "-u", "cripta", "--", str(dependency / "usr/bin/python"),
             "-B", "-S", "-P", "-c", _REPLAY_PROGRAM],
            input=raw, capture_output=True, cwd="/", env=env, timeout=45, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RemainingSourceBlocked("REMAINING_REPLAY_CHILD_UNVERIFIED") from exc
    outcomes = _replay_result(result, raw, uid, exit_market=True)
    if read() != installed:
        raise RemainingSourceBlocked("REMAINING_REPLAY_CANDIDATE_SOURCE_DRIFT")
    source_check()
    return outcomes

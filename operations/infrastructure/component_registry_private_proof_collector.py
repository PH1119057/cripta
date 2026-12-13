"""Controller-owned Private proof collector; no production socket or DB access.

Actor/path contract: root reads the already admitted component inventory,
protected release files and reviewed Git bytes. The child runs as cripta
using the provider's verified sealed dependency bundle; reads only code and
dependencies, sends results over anonymous pipes. No persistent write,
create/rename/delete, service mutation, database role or network connection.
The controller must separately admit its existing runuser capability.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import component_registry_private_proof_endpoint as endpoint
import component_registry_private_proof_shadow as source

_MAX = 2 * 1024 * 1024
_MODULES = (
    ("bybit_workbench.component_compatibility_registry",
     "src/bybit_workbench/component_compatibility_registry.py"),
    ("bybit_workbench.p90_component_contracts", "src/bybit_workbench/p90_component_contracts.py"),
    ("component_registry_private_proof_shadow",
     "operations/infrastructure/component_registry_private_proof_shadow.py"),
    ("component_registry_private_proof_endpoint",
     "operations/infrastructure/component_registry_private_proof_endpoint.py"),
)
_ROOT_NAMES = {
    "ENTRY_OBSERVER": "entry_observer", "EXIT": "exit",
    "GATEWAY": "gateway", "PRIVATE_RUNTIME": "private_runtime",
}
_SHA = re.compile(r"[a-f0-9]{40}\Z")


def _need(ok: bool, reason: str) -> None:
    source._need(ok, "COLLECTOR_" + reason)


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


# Only this fixed bootstrap runs in the child. No shell, external selector,
# runtime environment inheritance, request-supplied command or file output.
_PROGRAM = """
import hashlib,json,os,sys,types
def audit(event,args):
    if event.startswith('socket.') or event in (
        'subprocess.Popen','os.system','os.exec','os.posix_spawn','os.fork',
        'os.forkpty','os.remove','os.rename','os.mkdir','os.rmdir','os.chmod',
        'os.chown','os.link','os.symlink','os.truncate'):
        raise RuntimeError('PRIVATE_PROOF_PROBE_IO_DENIED')
    if event=='open' and len(args)>2 and isinstance(args[2],int) and (
        args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND)):
        raise RuntimeError('PRIVATE_PROOF_PROBE_WRITE_DENIED')
sys.addaudithook(audit)
raw=sys.stdin.buffer.read(2097153)
if not 0<len(raw)<=2097152: raise RuntimeError('PROBE_BOUNDS')
req=json.loads(raw)
if os.geteuid()!=req['uid'] or os.geteuid()==0:
    raise RuntimeError('PROBE_ACTOR')
names=('bybit_workbench.component_compatibility_registry',
       'bybit_workbench.p90_component_contracts',
       'component_registry_private_proof_shadow',
       'component_registry_private_proof_endpoint')
if tuple(x[0] for x in req['modules'])!=names: raise RuntimeError('PROBE_SCOPE')
for name,encoded in req['modules']:
    if name in sys.modules: raise RuntimeError('PROBE_IMPORT_DRIFT')
    data=bytes.fromhex(encoded)
    if not 0<len(data)<=1048576: raise RuntimeError('PROBE_MODULE_BOUNDS')
    m=types.ModuleType(name)
    m.__file__='<verified-private-probe:'+name+'>'
    m.__package__=name.rpartition('.')[0]
    sys.modules[name]=m
    exec(compile(data,m.__file__,'exec'),m.__dict__)
endpoint=sys.modules[names[-1]]
probe=endpoint._probe(req['consumer'],bytes.fromhex(req['client']),
                      bytes.fromhex(req['provider']),req['client_blob'])
out={'schema':1,'request_sha256':hashlib.sha256(raw).hexdigest(),
     'uid':os.geteuid(),'probe':probe}
sys.stdout.buffer.write(json.dumps(out,sort_keys=True,separators=(',',':')).encode('ascii'))
"""


def _request(name, client, provider, client_blob, uid, modules):
    _need(tuple(n for n, _ in modules) == tuple(n for n, _ in _MODULES)
          and all(0 < len(raw) <= 1024 * 1024 for _, raw in modules), "MODULE_SCOPE")
    _need(name in source._KINDS and uid > 0
          and source._blob(client) == client_blob
          and source._blob(provider) == source._PROVIDER, "PROBE_SCOPE")
    raw = _canonical({
        "uid": uid, "nonce": secrets.token_hex(16), "consumer": name,
        "client": client.hex(), "provider": provider.hex(), "client_blob": client_blob,
        "modules": [[n, data.hex()] for n, data in modules],
    })
    _need(0 < len(raw) <= _MAX, "REQUEST_BOUNDS")
    return raw


def _read_result(result, raw, uid, name):
    _need(result.returncode == 0 and 0 < len(result.stdout) <= 65536, "CHILD_REFUSED")
    try:
        actual = json.loads(result.stdout)
    except (ValueError, UnicodeError) as exc:
        raise source.PrivateProofShadowBlocked(
            "PRIVATE_PROOF_SHADOW_COLLECTOR_CHILD_FORMAT"
        ) from exc
    expected = {
        "schema": 1, "request_sha256": hashlib.sha256(raw).hexdigest(),
        "uid": uid, "probe": endpoint._expected_probe(name),
    }
    _need(actual == expected and _canonical(actual) == result.stdout, "CHILD_EVIDENCE")
    return actual["probe"]


def _runner(root: Path, dependency: Path, modules, uid: int):
    _need(sys.platform == "linux" and os.geteuid() == 0 and uid > 0, "CONTROLLER_ACTOR")
    launcher = dependency / "usr/bin/python"
    site = dependency / "usr/lib/python3.12/site-packages"
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8",
           "LC_ALL": "C.UTF-8", "PYTHONPATH": str(root / "src") + ":" + str(site)}

    def run(name, client, provider, client_blob):
        raw = _request(name, client, provider, client_blob, uid, modules)
        try:
            result = subprocess.run(
                ["/usr/sbin/runuser", "-u", "cripta", "--", str(launcher),
                 "-B", "-S", "-P", "-c", _PROGRAM],
                input=raw, capture_output=True, cwd="/", env=env, timeout=45, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise source.PrivateProofShadowBlocked(
                "PRIVATE_PROOF_SHADOW_COLLECTOR_CHILD_UNVERIFIED"
            ) from exc
        return _read_result(result, raw, uid, name)

    return run


def _root(components: Path, member) -> Path:
    _need(member.component in _ROOT_NAMES and _SHA.fullmatch(member.source_commit) is not None,
          "ARTIFACT_SCOPE")
    return components / _ROOT_NAMES[member.component] / "releases" / member.source_commit


def _check_process_root(member, root: Path) -> None:
    for process in member.processes:
        proc = Path("/proc") / str(process.pid)
        ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
        _need(ticks == process.start_ticks and (proc / "cwd").resolve() == root,
              "PROCESS_DRIFT")


def _read_sources(components: Path, consumer, provider, git_bytes: Callable[..., bytes]):
    members = {consumer.component: consumer, **{name: provider for name in source._WORKERS}}
    roots = {name: _root(components, m) for name, m in members.items()}
    for name, member in members.items():
        _check_process_root(member, roots[name])
    installed, reviewed = _read_source_scope(
        consumer.component, roots, {name: m.source_commit for name, m in members.items()},
        git_bytes,
    )
    for name, member in members.items():
        _check_process_root(member, roots[name])
    return installed, reviewed


def _read_source_scope(consumer: str, roots: dict[str, Path], commits: dict[str, str],
                       git_bytes: Callable[..., bytes]):
    """Only fixed byte-review scope; process ownership is checked by the caller."""
    from component_registry_backfill import _protected_chain, _protected_read

    _need(set(roots) == set(commits) == {consumer, *source._WORKERS},
          "SOURCE_SCOPE")
    for root in roots.values():
        _protected_chain(root)

    def read(name, path):
        target = roots[name] / path
        _protected_chain(target.parent)
        installed = _protected_read(target, maximum=1024 * 1024)
        reviewed = git_bytes("show", commits[name] + ":" + path)
        _need(installed == reviewed, "INSTALLED_GIT_DRIFT")
        return installed, reviewed

    client, _ = read(consumer, source._IPC)
    expected = source.source_blobs(consumer, source._blob(client),
                                   source_commit=commits[consumer])
    installed, reviewed = {}, {}
    for (name, path), blob in expected.items():
        raw, git = read(name, path)
        _need(source._blob(raw) == blob, "REVIEWED_BLOB")
        installed[(name, path)], reviewed[(name, path)] = raw, git
    return installed, reviewed


def collect_private_proof(
    *, components: Path, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], inventory, plan, observed_at: datetime,
) -> tuple[dict[str, Any], ...]:
    """All three installed lanes or a typed refusal; no candidate substitution."""
    return _collect_private_proof_scope(
        components=components, reviewed_main=reviewed_main, git_bytes=git_bytes,
        source_check=source_check, inventory=inventory, plan=plan, observed_at=observed_at,
        names=tuple(sorted(source._KINDS)),
    )


def collect_preinitial_exit_private_proof(
    *, components: Path, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], inventory, plan, observed_at: datetime,
) -> tuple[dict[str, Any], ...]:
    """Only the unchanged installed Exit lane in the pre-initial diagnostic.

    The two prepared FLAT consumers have their separate nonauthorizing
    evidence. This cannot replace the all-three-lane live shadow verifier.
    """
    return _collect_private_proof_scope(
        components=components, reviewed_main=reviewed_main, git_bytes=git_bytes,
        source_check=source_check, inventory=inventory, plan=plan, observed_at=observed_at,
        names=("EXIT",),
    )


def _collect_private_proof_scope(
    *, components: Path, reviewed_main: str, git_bytes: Callable[..., bytes],
    source_check: Callable[[], None], inventory, plan, observed_at: datetime,
    names: tuple[str, ...],
) -> tuple[dict[str, Any], ...]:
    """Fixed internal scopes; no request-selected endpoint or positive result."""
    _need(names in (tuple(sorted(source._KINDS)), ("EXIT",)), "LANE_SCOPE")
    import pwd

    from component_dependency_closure import verify_bundle
    from component_registry_backfill import inventory_digest

    _need(os.geteuid() == 0 and sys.platform == "linux"
          and _SHA.fullmatch(reviewed_main) is not None, "CONTROLLER_ACTOR")
    before = inventory_digest(inventory)
    members = {m.component: m for m in inventory}
    _need(set(_ROOT_NAMES) <= members.keys(), "MEMBER_SCOPE")
    provider = members["PRIVATE_RUNTIME"]
    root = _root(components, provider)
    _check_process_root(provider, root)
    source_check()
    dependency = verify_bundle(components / "dependencies", provider.dependency_digest)
    modules = tuple((name, git_bytes("show", reviewed_main + ":" + path))
                    for name, path in _MODULES)
    uid = pwd.getpwnam("cripta").pw_uid
    runner = _runner(root, dependency, modules, uid)
    receipts = dict(plan.receipts)
    rows = []
    for name in names:
        member = members[name]
        installed, reviewed = _read_sources(components, member, provider, git_bytes)
        rows.append(endpoint.attest_private_proof_endpoint(
            inventory=inventory, consumer=member.release(), provider=provider.release(),
            receipt=receipts[name], installed_sources=installed, reviewed_sources=reviewed,
            observed_at=observed_at, probe_runner=runner,
        ))
    source_check()
    _need(inventory_digest(inventory) == before, "INVENTORY_DRIFT")
    return tuple(rows)


def collect_prepared_private_proof(
    *, stage: Any, selection: dict[str, Any], prepared: bytes, reviewed_main: str,
    git_bytes: Callable[..., bytes], source_check: Callable[[], None],
    state_root: Path, backup_root: Path, inventory, observed_at: datetime,
) -> dict[str, Any]:
    """Candidate-only prerequisite proof under the controller's existing lock.

    Independently rederive the protected preparation. The old physical
    consumer and both real provider listeners remain the inventory owners.
    Never represent a prepared candidate as loaded or issue a registry receipt.
    This evidence is not accepted by the initial/live shadow verifier.
    """
    import pwd

    from component_dependency_closure import verify_bundle
    from component_registry_backfill import (
        inventory_digest, prepared_registry_artifact, verify_preinitial_prepared_prior,
    )

    _need(os.geteuid() == 0 and sys.platform == "linux"
          and _SHA.fullmatch(reviewed_main) is not None, "CONTROLLER_ACTOR")
    name = selection.get("component")
    _need(name in ("ENTRY_OBSERVER", "GATEWAY")
          and observed_at.utcoffset() is not None, "PREPARED_SCOPE")
    source_check()
    before = inventory_digest(inventory)
    prior, provider = endpoint._members(inventory, name)
    plan = stage._successor_request(prepared)
    _need(plan["component"] == name and plan["baseline_commit"] == prior.source_commit,
          "PREPARED_PRIOR_SOURCE")
    artifact = prepared_registry_artifact(
        stage, selection=selection, prepared=prepared, reviewed_main=reviewed_main,
        git_bytes=git_bytes, state_root=state_root, backup_root=backup_root,
    )
    revalidation = verify_preinitial_prepared_prior(
        stage, artifact, inventory, selection=selection, prepared=prepared,
        reviewed_main=reviewed_main, git_bytes=git_bytes, state_root=state_root,
        backup_root=backup_root,
    )
    candidate = artifact.release
    _need(candidate.component_id == name and candidate.source_commit != prior.source_commit
          and artifact.receipt_digest == selection["prepare_receipt_sha256"],
          "PREPARED_IDENTITY")
    components = stage._COMPONENTS
    prior_root, provider_root = _root(components, prior), _root(components, provider)
    candidate_root = components / _ROOT_NAMES[name] / "releases" / candidate.source_commit

    def check_processes() -> None:
        _check_process_root(prior, prior_root)
        _check_process_root(provider, provider_root)

    check_processes()
    listeners = endpoint.collect_listeners(inventory, name)
    roots = {name: candidate_root, **{worker: provider_root for worker in source._WORKERS}}
    commits = {name: candidate.source_commit,
               **{worker: provider.source_commit for worker in source._WORKERS}}
    installed, _ = _read_source_scope(name, roots, commits, git_bytes)
    client = installed[(name, source._IPC)]
    _need(source._blob(client) == source._PROVIDER, "PREPARED_LEGACY_FLAT_PARSER_GAP")
    dependency = verify_bundle(components / "dependencies", provider.dependency_digest)
    modules = tuple((module, git_bytes("show", reviewed_main + ":" + path))
                    for module, path in _MODULES)
    uid = pwd.getpwnam("cripta").pw_uid
    runner = _runner(provider_root, dependency, modules, uid)
    probe = runner(name, client, installed[(source._WORKERS[0], source._IPC)],
                   source._PROVIDER)
    _need(probe == endpoint._expected_probe(name), "PREPARED_PROBE")
    source_check()
    check_processes()
    _need(endpoint.collect_listeners(inventory, name) == listeners
          and inventory_digest(inventory) == before, "PREPARED_INVENTORY_DRIFT")
    # Recheck the exact source scope after executing the isolated child.
    checked, _ = _read_source_scope(name, roots, commits, git_bytes)
    _need(checked == installed, "PREPARED_SOURCE_DRIFT")
    return {
        "evidence_kind": "PREPARED_PRIVATE_PROOF_ENDPOINT",
        "consumer": name, "lane": "private-proof",
        "inventory_sha256": before, "prior_release": asdict(prior.release()),
        "candidate_release": asdict(candidate), "provider_release": asdict(provider.release()),
        "prepare_receipt_sha256": artifact.receipt_digest,
        **({"prior_process_revalidation": revalidation} if revalidation is not None else {}),
        "source_blobs": [[c, p, source._blob(raw)] for (c, p), raw in sorted(installed.items())],
        "prior_listener": listeners, "probe": probe,
        "probe_kind": "EXACT_CODE_SYNTHETIC_IN_MEMORY",
        "checked_at": observed_at.isoformat(),
        "candidate_loaded": False, "activation_authority": False,
        "registry_written": False, "trading_effect": "NONE",
        "signed_exchange_proof": "NOT_CHECKED_HERE",
    }

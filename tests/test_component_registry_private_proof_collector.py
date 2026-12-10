"""Private proof collector: actor, immutable source and child response boundaries."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/infrastructure"))
import component_registry_backfill as backfill  # noqa: E402
import component_registry_private_proof_collector as collector  # noqa: E402
import component_registry_private_proof_endpoint as endpoint  # noqa: E402
import component_registry_private_proof_shadow as source  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux runtime actor")
NOW = datetime(2026, 12, 10, tzinfo=UTC)
MAIN = "a" * 40


def modules():
    return tuple((name, (ROOT / path).read_bytes()) for name, path in collector._MODULES)


def request(uid, closure=None):
    return collector._request(
        "EXIT", (ROOT / "tests/fixtures/p90_private_ipc_legacy.py.txt").read_bytes(),
        (ROOT / source._IPC).read_bytes(), source._LEGACY, uid,
        modules() if closure is None else closure,
    )


def test_real_child_executes_exact_legacy_position_probe_without_network():
    if os.geteuid() == 0:
        pytest.skip("the child must not run as root")
    raw = request(os.geteuid())
    result = subprocess.run(
        [sys.executable, "-B", "-P", "-c", collector._PROGRAM],
        input=raw, capture_output=True, cwd=ROOT, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr.decode()
    assert collector._read_result(result, raw, os.geteuid(), "EXIT") == (
        endpoint._expected_probe("EXIT")
    )


@pytest.mark.parametrize("operation", ["wrong-uid", "socket", "write"])
def test_child_denies_unapproved_actor_and_io(tmp_path, operation):
    if os.geteuid() == 0:
        pytest.skip("the child must not run as root")
    uid = os.geteuid()
    target = tmp_path / "must-not-exist"
    closure = list(modules())
    if operation == "socket":
        closure[-1] = (closure[-1][0], closure[-1][1] + b"\nimport socket\nsocket.socket()\n")
    if operation == "write":
        closure[-1] = (
            closure[-1][0],
            closure[-1][1] + ("\nopen(" + repr(str(target)) + ",'wb')\n").encode(),
        )
    raw = request(uid + 1 if operation == "wrong-uid" else uid, tuple(closure))
    result = subprocess.run(
        [sys.executable, "-B", "-P", "-c", collector._PROGRAM],
        input=raw, capture_output=True, cwd=ROOT, timeout=30, check=False,
    )
    assert result.returncode != 0 and not result.stdout
    expected = b"PROBE_ACTOR" if operation == "wrong-uid" else b"PROBE_"
    assert expected in result.stderr
    assert not target.exists()


def test_runner_fixed_actor_sealed_launcher_and_bound_response(monkeypatch, tmp_path):
    monkeypatch.setattr(collector, "os", SimpleNamespace(geteuid=lambda: 0))
    root = tmp_path / "provider"
    dep = tmp_path / "dependency"
    calls = []

    def execute(command, **kwargs):
        calls.append(command)
        assert command[:5] == [
            "/usr/sbin/runuser", "-u", "cripta", "--", str(dep / "usr/bin/python"),
        ]
        assert command[5:] == ["-B", "-S", "-P", "-c", collector._PROGRAM]
        assert kwargs["cwd"] == "/" and kwargs["timeout"] == 45
        assert set(kwargs["env"]) == {"PATH", "LANG", "LC_ALL", "PYTHONPATH"}
        assert kwargs["env"]["PYTHONPATH"] == (
            str(root / "src") + ":" + str(dep / "usr/lib/python3.12/site-packages")
        )
        raw = kwargs["input"]
        body = json.loads(raw)
        assert body["uid"] == 107 and body["consumer"] == "EXIT"
        result = {"schema": 1, "uid": 107, "request_sha256": backfill.digest(raw),
                  "probe": endpoint._expected_probe("EXIT")}
        return SimpleNamespace(returncode=0, stdout=collector._canonical(result))

    monkeypatch.setattr(collector.subprocess, "run", execute)
    run = collector._runner(root, dep, modules(), 107)
    client = (ROOT / "tests/fixtures/p90_private_ipc_legacy.py.txt").read_bytes()
    provider = (ROOT / source._IPC).read_bytes()
    assert run("EXIT", client, provider, source._LEGACY) == endpoint._expected_probe("EXIT")
    assert len(calls) == 1
    raw = request(107)
    valid = {"schema": 1, "uid": 107, "request_sha256": backfill.digest(raw),
             "probe": endpoint._expected_probe("EXIT")}
    for changed in ({"uid": 0}, {"request_sha256": "f" * 64}, {"probe": {}},
                    {"signed_exchange_proof": "VERIFIED"}):
        result = SimpleNamespace(returncode=0, stdout=collector._canonical({**valid, **changed}))
        with pytest.raises(source.PrivateProofShadowBlocked, match="CHILD_EVIDENCE"):
            collector._read_result(result, raw, 107, "EXIT")


def test_collect_exact_sources_and_reject_drift(monkeypatch, tmp_path):
    import pwd

    import component_dependency_closure as dependency
    from test_component_registry_private_proof_endpoint import fixture

    names = ("EXIT", "ENTRY_OBSERVER", "GATEWAY")
    _, plan, kwargs, inputs = fixture(monkeypatch, tmp_path, names, {"ENTRY_OBSERVER", "GATEWAY"})
    inventory = kwargs["inventory"]
    components = tmp_path / "components"
    members = {m.component: m for m in inventory}
    git_files = {}
    for args in inputs.values():
        for (name, path), data in args["installed_sources"].items():
            member = members["PRIVATE_RUNTIME" if name in source._WORKERS else name]
            root = collector._root(components, member)
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            git_files[member.source_commit + ":" + path] = data
    git_files.update({MAIN + ":" + path: (ROOT / path).read_bytes()
                      for _, path in collector._MODULES})

    def git(action, spec):
        assert action == "show"
        return git_files[spec]

    monkeypatch.setattr(collector, "os", SimpleNamespace(geteuid=lambda: 0))
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=107))
    monkeypatch.setattr(backfill, "_protected_chain", lambda path: None)
    monkeypatch.setattr(backfill, "_protected_read", lambda path, **kw: path.read_bytes())
    monkeypatch.setattr(collector, "_check_process_root", lambda member, root: None)
    monkeypatch.setattr(dependency, "verify_bundle", lambda parent, digest: parent / digest)
    calls = []

    def run(name, client, provider, blob):
        assert source._blob(client) == blob
        assert source._blob(provider) == source._PROVIDER
        calls.append(name)
        return endpoint._expected_probe(name)

    monkeypatch.setattr(collector, "_runner", lambda *args: run)
    args = dict(components=components, reviewed_main=MAIN, git_bytes=git,
                source_check=lambda: None, inventory=inventory, plan=plan, observed_at=NOW)
    rows = collector.collect_private_proof(**args)
    assert calls == sorted(names)
    assert backfill.build_initial_plan(**kwargs, private_proof_shadow=rows) == plan
    target = collector._root(components, members["EXIT"]) / source._IPC
    target.write_bytes(b"changed")
    with pytest.raises(source.PrivateProofShadowBlocked, match="INSTALLED_GIT_DRIFT"):
        collector.collect_private_proof(**args)

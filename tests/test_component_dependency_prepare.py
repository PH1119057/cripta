"""Common dependency preparation boundary; no production calls."""
from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import zipfile
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_dependency_prepare as stage  # noqa: E402
import component_release_host as host  # noqa: E402


def test_exit_stale_preinitial_candidate_is_quarantined_only_when_inactive(
    tmp_path, monkeypatch,
):
    root = tmp_path / "releases" / ("a" * 40)
    root.mkdir(parents=True)
    expected = {"component": "EXIT", "source_commit": "a" * 40}
    existing = {**expected, "preinitial_market": {"observation_sha256": "b" * 64}}
    manifest = json.dumps(existing, sort_keys=True).encode()
    expected_manifest = json.dumps(expected, sort_keys=True).encode()
    (root / "COMPONENT_MANIFEST.json").write_bytes(manifest)
    monkeypatch.setattr(
        host, "_protected",
        lambda path, **kwargs: SimpleNamespace(st_size=path.stat().st_size),
    )
    monkeypatch.setattr(host, "_syncdir", lambda path: None)

    stage._quarantine_stale_exit_preinitial_candidate(
        root, {"COMPONENT_MANIFEST.json": expected_manifest}, prior_unit=b"old unit",
    )

    assert not root.exists()
    quarantined = list(root.parent.glob(root.name + ".stale-preinitial-*"))
    assert len(quarantined) == 1
    assert (quarantined[0] / "COMPONENT_MANIFEST.json").read_bytes() == manifest


def test_exit_stale_preinitial_candidate_does_not_quarantine_active_or_unrelated(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(
        host, "_protected",
        lambda path, **kwargs: SimpleNamespace(st_size=path.stat().st_size),
    )
    monkeypatch.setattr(host, "_syncdir", lambda path: None)
    expected = {"component": "EXIT", "source_commit": "a" * 40}
    expected_manifest = json.dumps(expected, sort_keys=True).encode()

    active = tmp_path / "active"
    active.mkdir()
    (active / "COMPONENT_MANIFEST.json").write_bytes(
        json.dumps({**expected, "preinitial_market": {"x": 1}}, sort_keys=True).encode()
    )
    with pytest.raises(RuntimeError, match="SUCCESSOR_STALE_CANDIDATE_ACTIVE"):
        stage._quarantine_stale_exit_preinitial_candidate(
            active, {"COMPONENT_MANIFEST.json": expected_manifest},
            prior_unit=str(active).encode(),
        )
    assert active.exists()

    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    (unrelated / "COMPONENT_MANIFEST.json").write_bytes(
        json.dumps({**expected, "other": 1}, sort_keys=True).encode()
    )
    with pytest.raises(RuntimeError, match="SUCCESSOR_STALE_CANDIDATE_KIND"):
        stage._quarantine_stale_exit_preinitial_candidate(
            unrelated, {"COMPONENT_MANIFEST.json": expected_manifest},
            prior_unit=b"old unit",
        )
    assert unrelated.exists()


def request():
    return {
        "schema_version": 5, "operation": "PREPARE_DEPENDENCY_BUNDLE",
        "manifest_sha256": "a" * 64, "recipe_sha256": "b" * 64,
        "candidate_work": "common-dependency-candidate-abcd1234",
        "candidate_receipt_sha256": "c" * 64, "candidate_source_commit": "d" * 40,
    }


def test_only_fixed_package_preparation_request():
    assert stage.parse_request(json.dumps(request()).encode()) == request()
    for change in ({"candidate_work": "../etc"}, {"operation": "RUN"},
                   {"manifest_sha256": "bad"}, {"command": "arbitrary"},
                   {"schema_version": True}):
        with pytest.raises(RuntimeError, match="DEPENDENCY_PREPARE_REQUEST"):
            stage.parse_request(json.dumps({**request(), **change}).encode())


def test_input_file_permissions_and_link_boundary(tmp_path):
    p = tmp_path / "archive.deb"
    p.write_bytes(b"package")
    p.chmod(0o664)
    fd = os.open(
        tmp_path,
        os.O_RDONLY | os.O_DIRECTORY,
    )
    try:
        with pytest.raises(RuntimeError, match="INPUT_OWNER_MODE"):
            stage._owned_file(fd, p.name, os.geteuid(), 100)
        p.chmod(0o600)
        handle, _ = stage._owned_file(fd, p.name, os.geteuid(), 100)
        with handle:
            assert handle.read() == b"package"
        (tmp_path / "link.deb").symlink_to(p)
        with pytest.raises(OSError):
            stage._owned_file(fd, "link.deb", os.geteuid(), 100)
    finally:
        os.close(fd)


def test_current_request_and_exact_reviewed_manifest():
    root = Path(__file__).resolve().parents[1]
    plan = stage.parse_request(
        b'''{
  "schema_version": 5,
  "operation": "PREPARE_DEPENDENCY_BUNDLE",
  "manifest_sha256": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
  "recipe_sha256": "a794c39111b044841b5fface719323386f0a1257046a2ca30395307b02d6746d",
  "candidate_work": "common-dependency-candidate-0r7dbtk9",
  "candidate_receipt_sha256": "15bc4b1e72ebb67fe4481de3c98d7b1c7189fe77088d785d4ff77bc14b99b144",
  "candidate_source_commit": "b422c2121de4f243f76ee564682f0a229216cb72"
}
'''
    )
    manifest = (root / stage._MANIFEST).read_bytes()
    recipe = (root / stage._RECIPE).read_bytes()
    files = stage.dep._records(manifest, plan["manifest_sha256"])
    assert stage.dep.digest(recipe) == plan["recipe_sha256"]
    assert set(json.loads(recipe)) == set(files) - {stage.dep._LAUNCHER}


def test_exit_prior_process_revalidation_is_one_exact_old_release_restart():
    historical = {
        "pid": 100, "pid_start_ticks": 200, "n_restarts": 0,
        "loaded_exit_component_commit": "a" * 40,
        "expected_dependency_digest": "b" * 64,
    }
    current = {**historical, "pid": 101, "pid_start_ticks": 300, "n_restarts": 1}
    assert stage._exit_prior_process_revalidation(current, historical) == {
        "kind": "SAME_RELEASE_REATTESTED",
        "historical_pid": 100, "historical_start_ticks": 200,
        "historical_n_restarts": 0, "observed_pid": 101,
        "observed_start_ticks": 300, "observed_n_restarts": 1,
    }
    assert stage._exit_prior_process_revalidation(historical, historical) is None
    for invalid in (
        {**current, "loaded_exit_component_commit": "c" * 40},
        {**current, "n_restarts": 2},
        {**current, "pid": 100},
        {**current, "extra": "drift"},
    ):
        with pytest.raises(RuntimeError, match="SUCCESSOR_EXIT_PRIOR_PID"):
            stage._exit_prior_process_revalidation(invalid, historical)


def test_exit_activation_reuses_preparation_reattest_but_binds_receipt_pid():
    historical = {
        "pid": 100, "pid_start_ticks": 200, "n_restarts": 0,
        "loaded_exit_component_commit": "a" * 40,
        "expected_dependency_digest": "b" * 64,
    }
    current = {**historical, "pid": 101, "pid_start_ticks": 300, "n_restarts": 1}
    stage._exit_activation_prior_process(current, historical, receipt_pid=101)
    with pytest.raises(RuntimeError, match="SUCCESSOR_EXIT_PRIOR_PID"):
        stage._exit_activation_prior_process(current, historical, receipt_pid=100)
    with pytest.raises(RuntimeError, match="SUCCESSOR_EXIT_PRIOR_PID"):
        stage._exit_activation_prior_process(
            {**current, "n_restarts": 2, "pid": 102, "pid_start_ticks": 400},
            historical, receipt_pid=102,
        )


def test_controller_dispatches_only_fixed_prepare_adapter(monkeypatch, tmp_path):
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    adapter = Mock()
    adapter.prepare.return_value = "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    loader = Mock(return_value=adapter)
    monkeypatch.setattr(host, "_load_dependency_prepare", loader)
    raw = json.dumps(request()).encode()
    git, source = Mock(), Mock()
    assert host.run_component_release(
        raw, reviewed_main="e" * 40, git_bytes=git, source_check=source,
        state_root=tmp_path, backup_root=tmp_path / "backup", lock_path=tmp_path / "lock",
    ) == "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    loader.assert_called_once_with("e" * 40, git, tmp_path)
    adapter.prepare.assert_called_once_with(
        raw, reviewed_main="e" * 40, git_bytes=git, source_check=source,
        state_root=tmp_path, lock_path=tmp_path / "lock",
    )


def test_dependency_binding_request_and_exact_unit():
    root = Path(__file__).resolve().parents[1]
    plan = stage.parse_binding_request(b'''{
  "schema_version": 6,
  "operation": "BIND_SEALED_DEPENDENCY",
  "component": "BYBIT_LATENCY",
  "dependency_digest": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
  "source_commit": "b1b6d02cdbf5949a6bc1c1c2e6fb619d2198dcfc",
  "source_sha256": "9f83f44491431c34ad78fbf90b7d6d7689a4c25dc0137c43b63c939fe46d05df",
  "baseline_commit": "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
}
''')
    assert plan["component"] == "BYBIT_LATENCY"
    assert plan["source_commit"] != plan["baseline_commit"]
    prior = (root / stage._LATENCY_PRIOR).read_bytes()
    assert len(prior) == 671 and not prior.endswith(b"\n")
    assert stage.dep.digest(prior) == (
        "dae6d7814486943e3eaf29fea0e69dc9d195624292068fcdafa0e941a282b9a9"
    )
    candidate_root = Path("/srv/cripta/components/bybit_latency/releases") / plan["source_commit"]
    bundle = Path("/srv/cripta/components/dependencies") / plan["dependency_digest"]
    new = stage.latency_binding(prior, candidate_root, bundle)
    assert new.count(b"ExecStart=") == 1
    assert (str(bundle / "usr/bin/python") + " -B -S -P ").encode() in new
    assert b"ReadWritePaths=/var/lib/cripta/connectivity\n" in new
    assert b"User=cripta\nGroup=cripta\n" in new
    assert b"runtime/current" not in new
    for change in ({"component": "EXIT"}, {"source_commit": "../x"},
                   {"baseline_commit": "../x"},
                   {"command": "arbitrary"}, {"schema_version": True}):
        with pytest.raises(RuntimeError, match="BIND_REQUEST"):
            stage.parse_binding_request(json.dumps({**plan, **change}).encode())
    with pytest.raises(RuntimeError, match="BIND_PRIOR_COMMAND"):
        stage.latency_binding(prior + b"ExecStart=/bin/false\n", candidate_root, bundle)


def test_public_progress_requires_current_stream_and_fresh_messages(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {"state": "connected", "messages": 101, "connected_since_epoch": 98,
           "updated_at_epoch": 99, "last_message_epoch_ms": 99500}
    assert stage._public_sample(row, started=98, previous=100) == 101
    for change in ({"state": "reconnecting"}, {"messages": 100},
                   {"connected_since_epoch": 90}, {"last_message_epoch_ms": 90000}):
        with pytest.raises(RuntimeError, match="BIND_PUBLIC_PROGRESS"):
            stage._public_sample({**row, **change}, started=98, previous=100)


def test_controller_dispatches_fixed_dependency_binding(monkeypatch, tmp_path):
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    adapter = Mock()
    adapter.bind_dependency.return_value = "COMPONENT_RUNTIME_ACCEPTED"
    monkeypatch.setattr(host, "_load_dependency_prepare", Mock(return_value=adapter))
    raw = b'''{
  "schema_version": 6,
  "operation": "BIND_SEALED_DEPENDENCY",
  "component": "BYBIT_LATENCY",
  "dependency_digest": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
  "source_commit": "b1b6d02cdbf5949a6bc1c1c2e6fb619d2198dcfc",
  "source_sha256": "9f83f44491431c34ad78fbf90b7d6d7689a4c25dc0137c43b63c939fe46d05df",
  "baseline_commit": "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
}
'''
    git, check = Mock(), Mock()
    assert host.run_component_release(
        raw, reviewed_main="e" * 40, git_bytes=git, source_check=check,
        state_root=tmp_path, backup_root=tmp_path / "backup", lock_path=tmp_path / "lock",
    ) == "COMPONENT_RUNTIME_ACCEPTED"
    adapter.bind_dependency.assert_called_once_with(
        raw, reviewed_main="e" * 40, git_bytes=git, source_check=check,
        state_root=tmp_path, backup_root=tmp_path / "backup", lock_path=tmp_path / "lock",
    )

def test_health_owner_exact_binding_preserves_sandbox_and_old_status_contract(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    plan = stage.parse_binding_request(b'''{
  "schema_version": 6,
  "operation": "BIND_SEALED_DEPENDENCY",
  "component": "HEALTH_MONITOR",
  "dependency_digest": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
  "source_commit": "975a77c4cec754caed68f42c98ee9ff1f012d3c2",
  "source_sha256": "ea4909fa77b1f82fe4bb39184de1e5ebdeb82697fdbd82879efee604a91730d0",
  "baseline_commit": "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
}
''')
    owner = stage._OWNERS[plan["component"]]
    assert owner.component == "HEALTH_MONITOR"
    old = (root / owner.prior_fixture).read_bytes()
    assert len(old) == 753
    assert stage.dep.digest(old) == (
        "0f8f5787e4f2cef26819e8338f31add35c8dde5405b6243074be145182aa7528"
    )
    candidate = Path("/srv/cripta/components/health_monitor/releases") / plan["source_commit"]
    dependency = Path("/srv/cripta/components/dependencies") / plan["dependency_digest"]
    new = stage.owner_binding(owner, old, candidate, dependency)
    assert b"ReadWritePaths=/var/lib/cripta/health\n" in new
    assert b"Requires=data-cripta.mount\n" in new
    assert b"Environment=CRIPTA_EXPECT_PRIVATE_WS=0\n" in new
    assert b"runtime/current" not in new
    assert (str(candidate / "health_monitor.py")).encode() in new
    with pytest.raises(RuntimeError, match="BIND_PRIOR_COMMAND"):
        stage.latency_binding(old, candidate, dependency)
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {"state": "red", "issues": [{"severity": "red", "code": "disk"}],
           "checked_at_epoch": 98}
    assert stage._health_sample(row, started=97, previous=98) == 98
    for change in ({"checked_at_epoch": 70}, {"state": "unknown"},
                   {"issues": "bad"}, {"checked_at_epoch": 97}):
        with pytest.raises(RuntimeError, match="BIND_HEALTH_PROGRESS"):
            stage._health_sample({**row, **change}, started=97, previous=98)


def test_correlator_binding_exact_source_closure_and_args():
    root = Path(__file__).resolve().parents[1]
    plan = stage.parse_binding_request(b'''{
  "schema_version": 6,
  "operation": "BIND_SEALED_DEPENDENCY",
  "component": "DISPATCHER_CONTEXT_CORRELATOR",
  "dependency_digest": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
  "source_commit": "3a95477b59656b6ad581c073d2b9a0e5c3bc4c22",
  "source_sha256": "745781b5b99f433d6b1475bd5cbaffd34ab03747e326e31063e8805ea8661eb6",
  "baseline_commit": "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
}
''')
    owner = stage._OWNERS[plan["component"]]
    assert owner.component == "DISPATCHER_CONTEXT_CORRELATOR"
    assert owner.local_sources == (
        "src/bybit_workbench/__init__.py", "src/bybit_workbench/market_identity.py",
    )
    old = (root / owner.prior_fixture).read_bytes()
    assert len(old) == 865
    assert stage.dep.digest(old) == (
        "153477e0762f84b725e81703ad6ee9d501b809c6350c3372ff21f3166a6bd703"
    )
    candidate = (
        Path("/srv/cripta/components/dispatcher_v2_context_correlator/releases")
        / plan["source_commit"]
    )
    dependency = Path("/srv/cripta/components/dependencies") / plan["dependency_digest"]
    new = stage.owner_binding(owner, old, candidate, dependency)
    assert b"runtime/current" not in new
    assert ("Environment=PYTHONPATH=" + str(candidate / "src") + ":"
            + str(dependency / "usr/lib/python3.12/site-packages") + "\n").encode() in new
    assert b" --poll-seconds 10 --batch-limit 1000\n" in new
    assert b"EnvironmentFile=/var/lib/cripta/dispatcher_v2/correlator.env\n" in new
    assert b"ProtectSystem=strict\n" in new
    assert b"ReadWritePaths=/var/lib/cripta/dispatcher_v2\n" in new
    for damaged in (old.replace(b"--poll-seconds 10", b"--poll-seconds 1"),
                    old.replace(b"current/src", b"current/other")):
        with pytest.raises(RuntimeError, match="BIND_PRIOR"):
            stage.owner_binding(owner, damaged, candidate, dependency)


def test_correlator_accepts_idle_cycle_but_not_stale_or_trading(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {"status": "RUNNING", "source_commit": "a" * 40,
           "correlator_version": "dispatcher-v2-context-correlator-v2",
           "updated_at": "1970-01-01T00:01:39+00:00", "trading_effect": "NONE",
           "observed_context": "YES", "consumed_context": "NO",
           "linked_total": 762, "cycle_inserted": 0}
    assert stage._correlator_sample(row, started=98, previous=98000,
                                   provenance="a" * 40) == 99000
    for change in ({"updated_at": "1970-01-01T00:01:00+00:00"},
                   {"updated_at": "1970-01-01T00:01:39"},
                   {"trading_effect": "ENTRY"}, {"consumed_context": "YES"},
                   {"source_commit": "b" * 40}, {"cycle_inserted": -1}):
        with pytest.raises(RuntimeError, match="BIND_CORRELATOR"):
            stage._correlator_sample({**row, **change}, started=98, previous=98000,
                                     provenance="a" * 40)


def test_m3_binding_preserves_existing_unit_and_removes_unused_legacy_pythonpath():
    root = Path(__file__).resolve().parents[1]
    owner = stage._OWNERS["M3_TRADE_ANALYST"]
    old = (root / owner.prior_fixture).read_bytes()
    assert stage.dep.digest(old) == (
        "676b2c95a518571ff449b93d282e2078d374dee55ff9a6ca5bafef05ded94b14"
    )
    new = stage.owner_binding(owner, old, Path("/candidate"), Path("/bundle"))
    assert b"runtime/current" not in new
    assert b"Environment=PYTHONPATH=/bundle/usr/lib/python3.12/site-packages\n" in new
    assert b"/candidate/m3_trade_analyst.py\n" in new
    assert b"ReadWritePaths=/var/lib/cripta\n" in new
    assert b"ProtectSystem=strict\n" in new
    with pytest.raises(RuntimeError, match="BIND_PRIOR_PYTHONPATH"):
        stage.owner_binding(owner, old.replace(b"current/src", b"current/other"),
                            Path("/candidate"), Path("/bundle"))


def test_m3_backend_is_bound_to_exact_process_socket():
    lines = (
        'u_str ESTAB 0 0 * 5867 * 5872 users:(("python",pid=766,fd=3))\n'
        'u_str ESTAB 0 0 /var/run/postgresql/.s.PGSQL.5432 5872 * 5867 '
        'users:(("postgres",pid=838,fd=10))\n'
        'u_str ESTAB 0 0 * 5711 * 5716 users:(("python",pid=766,fd=2))\n'
        'u_str ESTAB 0 0 /run/systemd/journal/stdout 5716 * 5711 '
        'users:(("systemd-journal",pid=244,fd=48))\n'
    )
    assert stage._m3_backend_from_ss(lines, 766) == 838
    with pytest.raises(RuntimeError, match="BIND_M3_BACKEND_PEER"):
        stage._m3_backend_from_ss(lines, 767)
    with pytest.raises(RuntimeError, match="BIND_M3_BACKEND_PEER"):
        stage._m3_backend_from_ss(lines.replace("5872 * 5867", "5872 * 9999"), 766)


def test_m3_requires_completed_refresh_and_preserves_historical_rows(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {"committed": True, "completed_ms": 99000, "eligible": 0,
           "lifecycles": 72, "events": 0, "last_update": "2026-10-18"}
    assert stage._m3_sample(row, started=98, previous=98000, baseline=row) == 99000
    for change in ({"committed": False}, {"completed_ms": 70000},
                   {"eligible": 1}, {"lifecycles": 71}, {"events": 1}):
        with pytest.raises(RuntimeError, match="BIND_M3"):
            stage._m3_sample({**row, **change}, started=98, previous=98000, baseline=row)


def test_dispatcher_exact_binding_keeps_mayak_optional_and_closure():
    root = Path(__file__).resolve().parents[1]
    owner = stage._OWNERS["DISPATCHER_V2"]
    old = (root / owner.prior_fixture).read_bytes()
    assert stage.dep.digest(old) == (
        "b19c2298de8d5af3b536c2cebc271002959b3d0e265925e2a29223f3efc5efc3"
    )
    assert len(owner.local_sources) == 5
    new = stage.owner_binding(owner, old, Path("/candidate"), Path("/bundle"))
    assert b"runtime/current" not in new
    assert (
        b"Environment=PYTHONPATH=/candidate/src:/bundle/usr/lib/python3.12/site-packages\n" in new
    )
    assert b"/candidate/dispatcher_v2.py --poll-seconds 2\n" in new
    assert b"Wants=postgresql.service\n" in new
    assert b"Wants=cripta-mayak-v2.service" not in new
    assert b"EnvironmentFile=/var/lib/cripta/dispatcher_v2/runtime.env\n" in new
    assert b"ReadWritePaths=/var/lib/cripta/dispatcher_v2\n" in new
    with pytest.raises(RuntimeError, match="BIND_PRIOR_COMMAND"):
        stage.owner_binding(owner, old.replace(b"--poll-seconds 2", b"--poll-seconds 1"),
                            Path("/candidate"), Path("/bundle"))


def test_dispatcher_completed_passive_cycle_not_stale_or_trading(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {"status": "RUNNING", "source_commit": "a" * 40,
           "dispatcher_version": "dispatcher-v2.2",
           "updated_at": "1970-01-01T00:01:39+00:00", "trading_effect": "NONE",
           "coin_market_rating": "NOT_IMPLEMENTED", "legacy_profile_runtime": "DISABLED",
           "stored_coin_contexts": 453, "latest_global_context_id": "DGC-historical",
           "latest_capacity_snapshot_id": "DTC-current",
           "cycle": {"global_contexts_published": 0, "coin_contexts_published": 0,
                     "capacity_snapshots_published": 1}}
    assert stage._dispatcher_sample(
        row, started=98, previous=98000, provenance="a" * 40,
    ) == 99000
    for change in ({"status": "WAITING"}, {"trading_effect": "ENTRY"}, {"cycle": {}},
                   {"legacy_profile_runtime": "ENABLED"}, {"latest_capacity_snapshot_id": None},
                   {"updated_at": "1970-01-01T00:01:00+00:00"}):
        with pytest.raises(RuntimeError, match="BIND_DISPATCHER"):
            stage._dispatcher_sample({**row, **change}, started=98, previous=98000,
                                     provenance="a" * 40)


def test_position_supervisor_binding_preserves_runtime_directory_and_authority():
    owner = stage._OWNERS["POSITION_SUPERVISOR"]
    root = Path(__file__).resolve().parents[1]
    old = (root / owner.prior_fixture).read_bytes()
    assert stage.dep.digest(old) == (
        "4ce21af897d032f3e55981f1862a65d407b9ec224c9c22035cbe27a58c31c526"
    )
    new = stage.owner_binding(owner, old, Path("/candidate"), Path("/bundle"))
    assert b"/candidate/position_supervisor.py\n" in new
    assert b"RuntimeDirectory=cripta-position-supervisor\n" in new
    assert b"RuntimeDirectoryMode=0750\n" in new
    assert b"ProtectSystem=strict\n" in new
    assert b"Environment=CRIPTA_TRADING_ACCOUNT_ID=" + stage._POSITION_ACCOUNT.encode() in new
    assert b"/srv/cripta/runtime/current" not in new
    assert len(owner.local_sources) == 14


def test_position_supervisor_requires_fresh_information_only_cycles(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {
        "service": "position_supervisor", "state": "RUNNING",
        "observed_at": "1970-01-01T00:01:39+00:00",
        "trading_account_id": stage._POSITION_ACCOUNT, "trading_rights": "NONE",
        "authority": "POSITION_SUPERVISOR_INFORMATION_ONLY_V36", "open_positions": 0,
    }
    assert stage._position_sample(row, started=97, previous=98000) == 99000
    for change in ({"trading_rights": "LIVE"}, {"open_positions": -1},
                   {"trading_account_id": "other"}, {"observed_at": "1970-01-01T00:01:20+00:00"}):
        with pytest.raises(RuntimeError, match="BIND_POSITION"):
            stage._position_sample({**row, **change}, started=97, previous=98000)
    baseline = {"snapshots": 100, "transitions": 20}
    idle = {**baseline, "open_positions": 0, "recent_positions": 0}
    assert stage._position_accept(idle, baseline) == "NOT_EXERCISED"
    active = {**idle, "open_positions": 1, "recent_positions": 1, "snapshots": 101}
    assert stage._position_accept(active, baseline) == "OBSERVED"
    for change in ({"recent_positions": 0}, {"snapshots": 99}):
        with pytest.raises(RuntimeError, match="BIND_POSITION"):
            stage._position_accept({**active, **change}, baseline)


def test_account_position_instance_binding_keeps_template_and_account_specifier():
    root = Path(__file__).resolve().parents[1]
    owner = stage._OWNERS["ACCOUNT_POSITION_SUB"]
    old = (root / owner.prior_fixture).read_bytes()
    assert stage.dep.digest(old) == (
        "2a2ebcc76ddaa09b5634f6c92d6649b46bff7631c3efede2c971ef3286f2a9de"
    )
    new = stage.owner_binding(owner, old, Path("/candidate"), Path("/bundle"))
    assert b"Environment=CRIPTA_TRADING_ACCOUNT_ID=%i\n" in new
    assert b"ReadWritePaths=/var/lib/cripta/account_position/account-%i\n" in new
    assert b"ReadOnlyPaths=/candidate\n" in new
    assert b"WorkingDirectory=/candidate\n" in new
    assert b"[Install]" not in new.replace(b"# No [Install]", b"")
    assert b"/srv/cripta/runtime/current" not in new
    with pytest.raises(RuntimeError, match="BIND_PRIOR_TEMPLATE_PATHS"):
        stage.owner_binding(owner, old.replace(b"ReadOnlyPaths=", b"ReadWritePaths="),
                            Path("/candidate"), Path("/bundle"))


def test_instance_publish_and_rollback_to_absence_preserve_template(tmp_path, monkeypatch):
    owner = stage._OWNERS["ACCOUNT_POSITION_SUB"]
    template = tmp_path / "template"
    instance = tmp_path / "instance"
    template.write_bytes(b"prior")
    monkeypatch.setattr(stage.BindingOwner, "prior_unit_path", property(lambda self: template))
    monkeypatch.setattr(stage.BindingOwner, "unit_path", property(lambda self: instance))
    monkeypatch.setattr(stage, "_unit_file", lambda path: path.read_bytes())
    monkeypatch.setattr(host, "_write", lambda path, data, *_: path.write_bytes(data))
    stage._binding_replace(owner, b"prior", b"new", prior_template=b"prior")
    assert template.read_bytes() == b"prior" and instance.read_bytes() == b"new"
    with pytest.raises(RuntimeError, match="BIND_UNIT_DRIFT"):
        stage._binding_replace(owner, b"prior", b"other", prior_template=b"prior")
    stage._binding_replace(owner, b"new", b"prior", prior_template=b"prior")
    assert not instance.exists() and template.read_bytes() == b"prior"
    instance.write_bytes(b"prior")
    with pytest.raises(RuntimeError, match="BIND_INSTANCE_AMBIGUOUS"):
        stage._unit_bytes(owner, b"prior")
    template.write_bytes(b"drift")
    with pytest.raises(RuntimeError, match="BIND_TEMPLATE_DRIFT"):
        stage._unit_bytes(owner, b"prior")


def test_sealed_instance_successor_and_rollback_never_remove_specialization(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    owner = stage._OWNERS["ACCOUNT_POSITION_SUB"]
    template = tmp_path / "template"
    instance = tmp_path / "instance"
    template.write_bytes(b"legacy template")
    instance.write_bytes(b"sealed predecessor")
    monkeypatch.setattr(stage.BindingOwner, "prior_unit_path", property(lambda self: template))
    monkeypatch.setattr(stage.BindingOwner, "unit_path", property(lambda self: instance))
    monkeypatch.setattr(stage, "_unit_file", lambda path: path.read_bytes())
    monkeypatch.setattr(host, "_write", lambda path, data, *_: path.write_bytes(data))
    monkeypatch.setattr(host, "_protected", lambda path: SimpleNamespace(st_gid=0, st_mode=0o644))

    def switch(expected, desired, selected=owner):
        stage._sealed_successor_unit_replace(
            selected, expected, desired, template=b"legacy template",
        )

    switch(b"sealed predecessor", b"sealed successor")
    assert instance.read_bytes() == b"sealed successor"
    switch(b"sealed successor", b"sealed predecessor")
    assert instance.read_bytes() == b"sealed predecessor"
    assert template.read_bytes() == b"legacy template"
    with pytest.raises(RuntimeError, match="SUCCESSOR_INSTANCE_SCOPE"):
        switch(b"sealed predecessor", b"legacy template")
    with pytest.raises(RuntimeError, match="SUCCESSOR_INSTANCE_DRIFT"):
        switch(b"wrong predecessor", b"sealed successor")
    with pytest.raises(RuntimeError, match="SUCCESSOR_UNIT_OWNER"):
        switch(b"sealed predecessor", b"sealed successor", replace(owner, unit="foreign.service"))
    template.write_bytes(b"drift")
    with pytest.raises(RuntimeError, match="BIND_TEMPLATE_DRIFT"):
        switch(b"sealed predecessor", b"sealed successor")
    assert instance.read_bytes() == b"sealed predecessor"
    instance.unlink()
    with pytest.raises(RuntimeError, match="SUCCESSOR_INSTANCE_SCOPE"):
        switch(b"sealed predecessor", b"sealed successor")
    assert not instance.exists()


def test_shared_binding_behavior_requires_runtime_and_neighbor_proof(monkeypatch, tmp_path):
    owner = stage._OWNERS["BYBIT_LATENCY"]
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    monkeypatch.setattr(stage, "_binding_status", lambda selected: {
        "state": "connected", "updated_at_epoch": 100,
    })
    behavior = stage._capture_binding_behavior(
        owner, dependency=tmp_path, prior_pid=99, root=tmp_path,
        legacy=tmp_path, commit="a" * 40, plan={},
    )
    assert behavior.baseline_files == {"health_baseline.json": stage.dep.canonical(None)}
    ticks = iter([0, 1, 2, 3, 18, 19, 34, 35, 50, 51])
    monkeypatch.setattr(stage.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(stage.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(stage, "_public_sample",
                        lambda row, *, started, previous: previous + 1)
    runtime = Mock(side_effect=[0, 99, 99, 99, 99])
    neighbors = Mock()
    result = behavior.accept(True, 100.0, runtime, neighbors)
    assert result["pid"] == 99 and result["samples"] >= 3
    assert neighbors.call_count == runtime.call_count - 1

    ticks = iter(range(20))
    runtime = Mock(side_effect=[99, 100])
    neighbors = Mock()
    with pytest.raises(RuntimeError, match="BIND_PID_DRIFT"):
        behavior.accept(False, 100.0, runtime, neighbors)
    assert neighbors.call_count == 1


@pytest.mark.parametrize("component", ["UNIVERSAL_EXIT_SHADOW", "ENTRY_MAIN", "ENTRY_SUB"])
def test_ordinary_successor_behavior_selects_exact_predecessor_on_rollback(monkeypatch, component):
    from dataclasses import replace

    owner = stage._OWNERS[component]
    is_entry = component in stage._TRADING_ENTRY_OWNERS
    if is_entry:
        owner = replace(owner, local_sources=("src/bybit_workbench/__init__.py",))
    entry_loaded = Mock()
    monkeypatch.setattr(stage, "_entry_loaded", entry_loaded)
    baseline, commit, digest = "a" * 40, "b" * 40, "c" * 64
    old_root = stage._COMPONENTS / owner.root_name / "releases" / baseline
    root = old_root.parent / commit
    dependency = stage._COMPONENTS / "dependencies" / digest
    live = Mock(return_value=99)
    neighbors = Mock()

    def behavior_accept(new, started, runtime, check_neighbors):
        assert runtime() == 99
        check_neighbors()
        return {"pid": 99, "samples": 3, "seconds": 30,
                "open_position_processing": "NOT_CLAIMED_HERE"}

    capture = Mock(return_value=stage._BindingBehavior(
        {}, "", "ac-" + "f" * 32, None, {"baseline.json": b"baseline"}, behavior_accept,
    ))
    monkeypatch.setattr(stage, "_ordinary_successor_live", live)
    monkeypatch.setattr(stage, "_capture_binding_behavior", capture)
    files, accept = stage._ordinary_successor_behavior(
        owner, old_root=old_root, root=root, dependency=dependency,
        prior_pid=99, prior_unit=b"prior", candidate_unit=b"candidate",
        template=b"legacy", commit=commit, baseline=baseline, check_neighbors=neighbors,
    )
    assert files == {"baseline.json": b"baseline"}
    assert capture.call_args.kwargs["sealed_prior_root"] == old_root
    assert accept(True)["source_commit"] == commit
    assert accept(False)["source_commit"] == baseline
    assert [call.args[1] for call in live.call_args_list] == [
        old_root, root, root, old_root, old_root,
    ]
    assert neighbors.call_count == 4
    if is_entry:
        assert [(call.args[2], call.args[3]) for call in entry_loaded.call_args_list] == [
            (root, commit), (root, commit), (old_root, baseline), (old_root, baseline),
        ]
        assert all(call.args[4] == "ac-" + "f" * 32
                   and call.kwargs["dependency"] == dependency
                   for call in entry_loaded.call_args_list)
    else:
        entry_loaded.assert_not_called()
    live.return_value = 100
    with pytest.raises(AssertionError):
        accept(True)


@pytest.mark.parametrize("component", ["ENTRY_MAIN", "ENTRY_SUB"])
def test_entry_successor_health_keeps_exact_account_connector_and_generation(
    monkeypatch, tmp_path, component,
):
    owner = stage._TRADING_ENTRY_OWNERS[component]
    account = stage._TRADING_SUB if component == "ENTRY_SUB" else stage._TRADING_MAIN
    other = stage._TRADING_MAIN if component == "ENTRY_SUB" else stage._TRADING_SUB
    root = tmp_path / ("a" * 40)
    connector = "ac-" + "c" * 32
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    health = {"trading_account_id": account, "account_connector_id": connector,
              "release_commit": root.name, "state": "BLOCKED", "detail": "NOT_READY",
              "observed": 99.0, "updated": 99.5}
    db = Mock(return_value=health)
    loaded = Mock()
    monkeypatch.setattr(stage, "_entry_db", db)
    monkeypatch.setattr(stage, "_entry_loaded", loaded)
    assert stage._entry_successor_health(owner, root, tmp_path, 99) == connector
    db.assert_called_once_with(tmp_path, account)
    loaded.assert_called_once_with(owner, 99, root, root.name, connector, dependency=tmp_path)
    for drift in ({"trading_account_id": other}, {"release_commit": "b" * 40},
                  {"observed": 70.0}, {"account_connector_id": "ac-" + "d" * 32}):
        db.return_value = {**health, **drift}
        with pytest.raises(RuntimeError, match="(?:BIND_ENTRY_HEALTH|SUCCESSOR_ENTRY_CONNECTOR)"):
            stage._entry_successor_health(owner, root, tmp_path, 99,
                                          expected_connector=connector)
    assert loaded.call_count == 1


def test_ordinary_successor_requires_accepted_predecessor_receipt(tmp_path, monkeypatch):
    baseline, commit, main, prior_main = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
    digest = "e" * 64
    component = "BYBIT_LATENCY"
    unit = b"sealed unit"
    manifest = stage.dep.canonical({"rollback": "CURRENT_SYSTEM_RESTART"})
    previous = stage.dep.canonical({
        "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY",
        "component": component, "dependency_digest": digest,
        "source_commit": baseline, "source_sha256": "f" * 64,
    })
    key = stage.dep.digest(previous)
    plan = {
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR", "component": component,
        "source_commit": commit, "baseline_commit": baseline, "dependency_digest": digest,
        "prior_binding_main": prior_main, "prior_binding_request_sha256": key,
        "prior_manifest_sha256": stage.dep.digest(manifest),
        "prior_unit_sha256": stage.dep.digest(unit),
    }
    assert stage._ordinary_successor_request(stage.dep.canonical(plan)) == plan
    for wrong in ("ENTRY_MAIN", "EXIT", "JOB_RUNNER", "RUNTIME_RECOVERY_SUPERVISOR"):
        with pytest.raises(RuntimeError, match="SUCCESSOR_ORDINARY_REQUEST"):
            stage._ordinary_successor_request(stage.dep.canonical({**plan, "component": wrong}))
    with pytest.raises(RuntimeError, match="SUCCESSOR_ORDINARY_REQUEST"):
        stage._ordinary_successor_request(stage.dep.canonical({**plan, "unit": "foreign.service"}))
    state, backups = tmp_path / "state", tmp_path / "backups"
    state.mkdir()
    backups.mkdir()
    backup = backups / ("dependency-bind-" + key)
    backup.mkdir()
    (backup / "manifest.json").write_bytes(manifest)
    (backup / "candidate.service").write_bytes(unit)
    journal = state / ("dependency-bind-" + key + ".jsonl")
    first = {"phase": "ADMISSION", "reviewed_main": prior_main, "request_sha256": key,
             "manifest_sha256": stage.dep.digest(manifest), "backup": str(backup)}
    last = {"phase": "COMPONENT_RUNTIME_ACCEPTED", "source_commit": baseline,
            "dependency_digest": digest, "neighbors_unchanged": True}

    def write_journal(final):
        journal.write_bytes(stage.dep.canonical(first) + b"\n" + stage.dep.canonical(final) + b"\n")

    def git(*args):
        if args[0] == "merge-base":
            assert args == ("merge-base", "--is-ancestor", prior_main, main)
            return b""
        assert args == ("show", prior_main + ":" + stage._REQUEST)
        return previous

    def protected(path, *, directory=False):
        assert not path.is_symlink() and (path.is_dir() if directory else path.is_file())
        return path.stat()

    monkeypatch.setattr(host, "_protected", protected)
    write_journal(last)

    def verify():
        return stage._ordinary_successor_prior_acceptance(
            plan, reviewed_main=main, git_bytes=git, state_root=state, backup_root=backups,
            prior_manifest=manifest, prior_unit=unit,
        )

    assert verify()["prior_journal_sha256"] == stage.dep.digest(journal.read_bytes())
    write_journal({**last, "phase": "COMPONENT_RUNTIME_BEHAVIOR_PENDING"})
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_NOT_ACCEPTED"):
        verify()
    write_journal({**last, "source_commit": commit})
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_ACCEPTED_SCOPE"):
        verify()
    write_journal(last)
    (backup / "candidate.service").write_bytes(b"drift")
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_BACKUP_DRIFT"):
        verify()


@pytest.mark.parametrize("component", [
    "BYBIT_LATENCY", "RUNTIME_RECOVERY_SUPERVISOR", "JOB_INTAKE", "JOB_RUNNER",
])
@pytest.mark.parametrize("failure", [
    None, "compatibility", "candidate", "resume", "seal_drift",
    "resume_stop", "resume_binding", "resume_reload", "resume_stop_unknown",
    "resume_reload_drift", "rollback_stop", "rollback_binding", "rollback_reload",
])
def test_ordinary_successor_transaction_is_component_local(
    tmp_path, monkeypatch, failure, component,
):
    owner = stage._OWNERS[component]
    research = component in stage._RESEARCH_OWNERS
    recovery = component == "RUNTIME_RECOVERY_SUPERVISOR"
    idle_digest = "9" * 64 if research else None
    baseline, commit, main = "a" * 40, "b" * 40, "c" * 40
    components = tmp_path / "components"
    monkeypatch.setattr(stage, "_COMPONENTS", components)
    old_root = components / owner.root_name / "releases" / baseline
    root = old_root.parent / commit
    dependency = components / "dependencies" / ("d" * 64)
    state, backups = tmp_path / "state", tmp_path / "backups"
    state.mkdir()
    backups.mkdir()
    prior_unit, candidate_unit = b"prior", b"candidate"
    raw, prepared, receipt = b"activation", b"preparation", b"receipt"
    plan = {"component": owner.component, "baseline_commit": baseline, "source_commit": commit}
    if research:
        plan["research_idle_digest"] = idle_digest
    prior_files, files = ({"COMPONENT_MANIFEST.json": b"old"},
                         {"COMPONENT_MANIFEST.json": b"new"})
    actual = {"unit": prior_unit, "manager_unit": prior_unit, "pid": 99, "active": True}
    commands = []
    schema_calls = []
    quiesce_calls = []
    pause_reconciles = []
    journal_bytes = b"{}"
    status = _ws_file_status("NO_LATCH", 60) if recovery else None
    if status is not None:
        status["journal_sha256"] = stage.dep.digest(journal_bytes)
    behavior_files = {"behavior.json": b"baseline"}
    if recovery:
        behavior_files["prior_status.json"] = stage.dep.canonical(status)
    interrupted = False

    def interrupt(point):
        nonlocal interrupted
        if not interrupted and failure == point:
            interrupted = True
            raise KeyboardInterrupt("controller interrupted")

    def ctl(*args):
        if args[0] == "list-jobs":
            return ""
        if args[0] == "show" and recovery:
            return "User=cripta\nGroup=cripta\nProtectSystem=strict\nReadWritePaths=/state\n"
        commands.append(args)
        if args[0] == "stop":
            assert args[1:] == (owner.unit,)
            if len(commands) == 1:
                interrupt("resume_stop_unknown")
            actual.update(pid=0, active=False)
            interrupt("resume_stop" if len(commands) == 1 else "rollback_stop")
        elif args[0] == "start":
            assert args[1:] == (owner.unit,)
            actual.update(pid=100, active=True)
        else:
            assert args == ("daemon-reload",)
            actual["manager_unit"] = actual["unit"]
            if len(commands) == 2:
                interrupt("resume_reload")
                interrupt("resume_reload_drift")
            else:
                interrupt("rollback_reload")
        return ""

    def fields(selected):
        assert selected == owner
        manager_root = root if actual["manager_unit"] == candidate_unit else old_root
        return {"MainPID": str(actual["pid"]), "NRestarts": "0",
                "ActiveState": "active" if actual["active"] else "inactive",
                "SubState": "running" if actual["active"] else "dead",
                "NeedDaemonReload": "no" if actual["unit"] == actual["manager_unit"] else "yes",
                "ExecStart": "argv[]= " + str(manager_root / owner.script_name) + " ;"}

    def live(selected, selected_root, bundle, expected, template):
        assert selected == owner and bundle == dependency and template == b"template"
        assert actual["unit"] == expected
        assert selected_root == (root if expected == candidate_unit else old_root)
        return actual["pid"]

    def replace_unit(selected, expected, desired, *, template, research_idle_digest=None):
        assert selected == owner and template == b"template"
        assert research_idle_digest == idle_digest
        assert actual["unit"] == expected and not actual["active"]
        actual["unit"] = desired
        interrupt("resume_binding" if desired == candidate_unit else "rollback_binding")

    def behavior(*args, **kwargs):
        restored = kwargs.get("saved_baselines")
        if restored is not None:
            assert restored == behavior_files

        def accept(new, *, started_at=None):
            assert started_at is not None
            kwargs["check_neighbors"]()
            if new and failure in ("resume", "seal_drift") and restored is None:
                raise KeyboardInterrupt("controller interrupted after start")
            if new and failure in (
                "candidate", "rollback_stop", "rollback_binding", "rollback_reload",
            ):
                raise RuntimeError("BEHAVIOR_FAILED")
            assert actual["unit"] == (candidate_unit if new else prior_unit)
            return {"runtime_behavior_verified": True, "neighbors_unchanged": True,
                    "source_commit": commit if new else baseline,
                    "dependency_digest": dependency.name, "pid": actual["pid"],
                    **({"technical_recovery": "NOT_EXERCISED"} if recovery else {}),
                    **({"idle_inventory_sha256": idle_digest,
                        "child_interpreter": "/usr/bin/python3 -I",
                        "new_production_job": "NOT_EXERCISED"} if research else {})}
        return behavior_files, accept

    def compatibility(*args):
        assert args == (owner.component, baseline, commit)
        if failure == "compatibility":
            raise RuntimeError("UPSTREAM_INCOMPATIBLE")

    def record(path, phase, **fields):
        with path.open("ab") as handle:
            handle.write(stage.dep.canonical({"phase": phase, **fields}) + b"\n")

    monkeypatch.setattr(host, "_ctl", ctl)
    monkeypatch.setattr(host, "_neighbor_unit", lambda unit: {"pid": unit})
    monkeypatch.setattr(host, "_neighbors", lambda sub, excluded: {"unchanged": True})
    monkeypatch.setattr(host, "_protected", lambda *a, **kw: None)
    monkeypatch.setattr(host, "_write", lambda path, data, *_: path.write_bytes(data))
    monkeypatch.setattr(host, "_syncdir", lambda path: None)
    monkeypatch.setattr(host, "_record", record)
    monkeypatch.setattr(stage, "_binding_unit", fields)
    monkeypatch.setattr(stage, "_unit_bytes", lambda selected, template: actual["unit"])
    monkeypatch.setattr(stage, "_ordinary_successor_live", live)
    monkeypatch.setattr(stage, "_ordinary_successor_prior_acceptance",
                        lambda *a, **kw: {"mode": "COMPONENT_IMMUTABLE_REFERENCE"})
    monkeypatch.setattr(stage, "_sealed_successor_files", lambda *a: None)
    monkeypatch.setattr(stage, "_binding_import", lambda *a: None)
    monkeypatch.setattr(stage, "_sealed_successor_unit_replace", replace_unit)
    monkeypatch.setattr(stage, "_ordinary_successor_behavior", behavior)
    if research:
        def quiesce(selected, pid, digest, stop, no_pending_job, record_stop):
            assert selected == owner and pid == actual["pid"] and actual["active"]
            assert digest == idle_digest and no_pending_job()
            quiesce_calls.append(pid)
            evidence = {"pid": pid, "start_ticks": str(pid * 100),
                        "idle_inventory_sha256": digest}
            record_stop("RESEARCH_QUIESCE_INTENT", **evidence)
            record_stop("RESEARCH_QUIESCENT", **evidence)
            stop()

        def resume_pause(selected, intent, before, after, digest):
            assert selected == owner and actual["active"]
            assert intent["pid"] == actual["pid"] and digest == idle_digest
            assert (before, after) == (prior_unit, candidate_unit)
            pause_reconciles.append(intent["pid"])
            return intent["pid"]

        monkeypatch.setattr(stage, "_research_idle_inventory",
                            lambda digest: digest == idle_digest)
        monkeypatch.setattr(stage, "_research_stop", quiesce)
        monkeypatch.setattr(stage, "_research_reconcile_pause", resume_pause)
    if recovery:
        monkeypatch.setattr(stage, "_ws_unchanged_schema_source", lambda *a: b"sql")

        def read_schema(before, after, operation, *, record):
            assert before == after == b"sql" and operation == "check_unchanged"
            schema_calls.append(operation)
            return "a" * 64

        monkeypatch.setattr(stage, "_run_ws_schema_program", read_schema)
        monkeypatch.setattr(stage, "_successor_writer_state", lambda *a, **kw: journal_bytes)
        monkeypatch.setattr(stage, "_next_monitor_status", lambda _: status)
        monkeypatch.setattr(stage.pwd, "getpwnam", lambda _: Mock(pw_uid=123))
        monkeypatch.setattr(stage.grp, "getgrnam", lambda _: Mock(gr_gid=123))

    def run():
        return stage._ordinary_successor_activate_locked(
            raw, prepared, receipt, plan=plan, owner=owner, old_root=old_root,
            root=root, prior_files=prior_files, files=files, prior_unit=prior_unit,
            candidate_unit=candidate_unit, prior_pid=99, dependency=dependency,
            reviewed_main=main, git_bytes=lambda *args: b"template",
            source_check=lambda: None, state_root=state, backup_root=backups,
            compatibility_check=compatibility,
        )

    if failure == "compatibility":
        with pytest.raises(RuntimeError, match="UPSTREAM_INCOMPATIBLE"):
            run()
        assert commands == [] and list(state.iterdir()) == [] and list(backups.iterdir()) == []
        return
    if failure in ("resume", "seal_drift"):
        with pytest.raises(KeyboardInterrupt):
            run()
        assert actual["unit"] == candidate_unit and actual["active"]
        assert len(commands) == 3
        if failure == "seal_drift":
            (next(backups.iterdir()) / "behavior.json").write_bytes(b"changed")
            with pytest.raises(RuntimeError, match="SUCCESSOR_CHECKPOINT_DRIFT"):
                run()
        else:
            assert run() == "COMPONENT_RUNTIME_ACCEPTED"
            assert run() == "COMPONENT_ALREADY_ACCEPTED"
        assert len(commands) == 3
    elif failure in ("resume_stop", "resume_binding", "resume_reload", "resume_stop_unknown",
                     "resume_reload_drift", "rollback_stop", "rollback_binding", "rollback_reload"):
        with pytest.raises(KeyboardInterrupt):
            run()
        if failure == "resume_stop_unknown":
            reason = ("SUCCESSOR_RESEARCH_PAUSE_RECONCILED_REVIEW_REQUIRED" if research
                      else "SUCCESSOR_STOP_OUTCOME_UNKNOWN")
            with pytest.raises(RuntimeError, match=reason):
                run()
            assert commands == [("stop", owner.unit)]
            assert actual["pid"] == 99
            if research:
                assert pause_reconciles == [99]
                with pytest.raises(RuntimeError, match=reason):
                    run()
                assert pause_reconciles == [99] and len(commands) == 1
        elif failure == "resume_reload_drift":
            # Manager claims it has no pending reload but exposes the wrong command.
            original = fields

            def drift(selected):
                return {**original(selected), "ExecStart": "wrong"}

            monkeypatch.setattr(stage, "_binding_unit", drift)
            with pytest.raises(RuntimeError, match="SUCCESSOR_RESUME_RELOAD_UNVERIFIED"):
                run()
            assert commands == [("stop", owner.unit), ("daemon-reload",)]
            assert not actual["active"]
        elif failure.startswith("rollback_"):
            with pytest.raises(RuntimeError, match="SUCCESSOR_ROLLED_BACK"):
                run()
            assert actual["unit"] == prior_unit and actual["active"]
            assert commands == [("stop", owner.unit), ("daemon-reload",), ("start", owner.unit)] * 2
        else:
            assert run() == "COMPONENT_RUNTIME_ACCEPTED"
            assert run() == "COMPONENT_ALREADY_ACCEPTED"
            assert commands == [("stop", owner.unit), ("daemon-reload",), ("start", owner.unit)]
            assert actual["unit"] == candidate_unit and actual["active"]
    elif failure == "candidate":
        with pytest.raises(RuntimeError, match="SUCCESSOR_ROLLED_BACK"):
            run()
        assert actual["unit"] == prior_unit and actual["active"]
        assert commands == [("stop", owner.unit), ("daemon-reload",), ("start", owner.unit)] * 2
    else:
        assert run() == "COMPONENT_RUNTIME_ACCEPTED"
        assert actual["unit"] == candidate_unit and actual["active"]
        assert commands == [("stop", owner.unit), ("daemon-reload",), ("start", owner.unit)]
        assert run() == "COMPONENT_ALREADY_ACCEPTED"
        assert len(commands) == 3
    journal = next(state.iterdir())
    assert b"SCHEMA_MUTATION" not in journal.read_bytes()
    if research:
        assert len(quiesce_calls) == sum(command[0] == "stop" for command in commands)
    if recovery:
        assert schema_calls and set(schema_calls) == {"check_unchanged"}


def test_account_position_sample_and_history_guard(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {"observed_at": "1970-01-01T00:01:39+00:00",
           "state": "SAMPLED_PARTIAL", "trading_rights": "NONE", "sampled": 0}
    assert stage._account_position_sample(row, started=98, previous=98000) == 99000
    for change in ({"state": "UNKNOWN"}, {"trading_rights": "LIVE"}, {"sampled": -1}):
        with pytest.raises(RuntimeError, match="BIND_ACCOUNT_POSITION"):
            stage._account_position_sample({**row, **change}, started=98, previous=98000)
    idle = {"open_positions": 0, "recent_positions": 0, "snapshots": 100}
    assert stage._account_position_accept(idle, idle) == "NOT_EXERCISED"
    active = {**idle, "open_positions": 1, "recent_positions": 1, "snapshots": 101}
    assert stage._account_position_accept(active, idle) == "OBSERVED"
    for change in ({"recent_positions": 0}, {"snapshots": 99}):
        with pytest.raises(RuntimeError, match="BIND_ACCOUNT_POSITION"):
            stage._account_position_accept({**active, **change}, idle)


def test_opportunity_binding_exact_prior_and_local_closure():
    root = Path(__file__).resolve().parents[1]
    owner = stage._OWNERS["OPPORTUNITY_TRACKER"]
    old = (root / owner.prior_fixture).read_bytes()
    assert stage.dep.digest(old) == (
        "f412be6942868811f1aa143d2cf9506f205aa3d02f42a12cae6661bd661ee3ca"
    )
    new = stage.owner_binding(owner, old, Path("/candidate"), Path("/bundle"))
    assert b"/candidate/opportunity_tracker.py\n" in new
    assert b"/srv/cripta/runtime/current" not in new
    assert b"ProtectSystem=strict\n" in new
    assert len(owner.local_sources) == 4


def test_opportunity_idle_cycles_require_advancing_transaction_and_source(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {
        "xact_ms": 98000, "completed_ms": 99000, "completed_read": True,
        "last_accepted_ms": 99500, "source_session": "s", "producer_commit": "p",
        "opportunities": 0, "tracking": 0, "checkpoints": 0, "events": 0,
    }
    assert stage._opportunity_sample(row, started=97, previous=97000, baseline=row) == 98000
    for change in ({"xact_ms": 96000}, {"completed_read": False}, {"last_accepted_ms": 80000},
                   {"source_session": "other"}, {"tracking": 1}, {"events": 1}):
        with pytest.raises(RuntimeError, match="BIND_OPPORTUNITY"):
            stage._opportunity_sample({**row, **change}, started=97, previous=97000, baseline=row)


def test_shadow_command_binding_exact_prior():
    root = Path(__file__).resolve().parents[1]
    owner = stage._OWNERS["SHADOW_COMMAND_WORKER"]
    old = (root / owner.prior_fixture).read_bytes()
    assert stage.dep.digest(old) == (
        "e8b9b5436d2a870061a3893df123e9d49941cbdb66f0ab2ddf63a9f6b649f1b3"
    )
    new = stage.owner_binding(owner, old, Path("/candidate"), Path("/bundle"))
    assert b"/candidate/shadow_command_worker.py\n" in new
    assert b"/srv/cripta/runtime/current" not in new
    assert b"ProtectSystem=strict\n" in new
    assert b"RestartSec=3\n" in new


def test_shadow_command_preservation_without_flat_or_empty_queue_gate(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    baseline = {
        "committed": True, "completed_ms": 99000, "total": 3, "queued": 1,
        "terminal": {"1": ["shadow", "completed", 10, 20]},
        "running": {"2": 50}, "timings": {"1": 100},
    }
    assert stage._shadow_command_sample(
        baseline, started=98, previous=98000, baseline=baseline,
    ) == 99000
    assert stage._shadow_command_accept(
        baseline, started=98, baseline=baseline,
    )["new_input_processing"] == "NOT_EXERCISED"
    for change in ({"committed": False}, {"terminal": {}}, {"timings": {}}, {"total": 2}):
        with pytest.raises(RuntimeError, match="BIND_SHADOW_COMMAND"):
            stage._shadow_command_sample(
                {**baseline, **change}, started=98, previous=98000, baseline=baseline,
            )
    with pytest.raises(RuntimeError, match="BIND_SHADOW_COMMAND_INTERRUPTED_CLAIM"):
        stage._shadow_command_accept(
            {**baseline, "running": {"3": 97000}}, started=98, baseline=baseline,
        )
    with pytest.raises(RuntimeError, match="BIND_SHADOW_COMMAND_NONSHADOW_COMPLETED"):
        stage._shadow_command_accept(
            {**baseline, "terminal": {**baseline["terminal"], "3": ["real", "completed", 1, 2]}},
            started=98, baseline=baseline,
        )


def test_safety_observer_keeps_credential_binding_and_exact_dns_edge():
    root = Path(__file__).resolve().parents[1]
    owner = stage._OWNERS["SAFETY_OBSERVER"]
    old = (root / owner.prior_fixture).read_bytes()
    assert stage.dep.digest(old) == (
        "4a211edf72b7266baac81d1dea9b42db466c834329382c848b6854da9700414f"
    )
    new = stage.owner_binding(owner, old, Path("/candidate"), Path("/bundle"))
    assert b"/candidate/research/server/connectivity/safety_observer.py\n" in new
    assert b"/srv/cripta/runtime/current" not in new
    credential_line = next(
        line for line in old.splitlines() if line.startswith(b"LoadCredentialEncrypted=")
    )
    assert credential_line in new.splitlines()
    assert b"ReadOnlyPaths=/var/lib/cripta/connectivity\n" in new
    assert b"ReadWritePaths=/var/lib/cripta/safety\n" in new
    fields = {key: "" for key in stage._STOP_EDGES}
    fields.update(DropInPaths=str(stage._SAFETY_DROPIN), PartOf="cripta-dns-override.service")
    assert stage._binding_stop_scope(owner, fields)
    assert not stage._binding_stop_scope(stage._OWNERS["HEALTH_MONITOR"], fields)
    for change in ({"DropInPaths": ""}, {"PartOf": ""}, {"RequiredBy": "foreign.service"}):
        assert not stage._binding_stop_scope(owner, {**fields, **change})
    assert len(owner.local_sources) == 68


def test_safety_observer_accepts_durable_error_without_faking_financial_readiness(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    baseline = {"id": 10, "at_ms": 92000, "ok": 1, "startup_id": 3}
    row = {
        "id": 11, "at_ms": 99000, "ok": 1, "startup_id": 4, "startup_ms": 97000,
        "pid_matches": True, "preserved": [10, 92000, 1],
    }
    status = {"checked_at_epoch": 99, "state": "healthy"}
    assert stage._safety_sample(status, row, started=97, previous=10, baseline=baseline) == 11
    assert stage._safety_sample(
        {**status, "state": "error"}, {**row, "ok": 0},
        started=97, previous=10, baseline=baseline,
    ) == 11
    for change in ({"id": 10}, {"at_ms": 98000}, {"pid_matches": False},
                   {"startup_id": 3}, {"preserved": None}):
        with pytest.raises(RuntimeError, match="BIND_SAFETY"):
            stage._safety_sample(
                status, {**row, **change}, started=97, previous=10, baseline=baseline,
            )


def _batch_test_member(component):
    return json.dumps({
        "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY",
        "component": component, "dependency_digest": "a" * 64,
        "source_commit": "b" * 40, "source_sha256": "c" * 64,
        "baseline_commit": "d" * 40,
    }, indent=2) + "\n"


def _batch_test_raw(*members):
    return json.dumps({
        "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY_BATCH",
        "members": list(members),
    }).encode()


def test_batch_preserves_exact_child_bytes_and_rejects_ambiguous_scope():
    one = _batch_test_member("BYBIT_LATENCY")
    two = _batch_test_member("HEALTH_MONITOR")
    assert stage._binding_members(_batch_test_raw(one, two)) == (one.encode(), two.encode())
    assert stage._binding_members(one.encode()) == (one.encode(),)
    for bad in (
        _batch_test_raw(one, one),
        _batch_test_raw(one, two.replace("a" * 64, "e" * 64)),
        _batch_test_raw(one, _batch_test_raw(one, two).decode()),
        _batch_test_raw(one),
        _batch_test_raw(*([one] * 7)),
        _batch_test_raw(one, two.replace("HEALTH_MONITOR", "UNKNOWN")),
    ):
        with pytest.raises(RuntimeError, match="BIND_"):
            stage._binding_members(bad)


def test_batch_one_lock_shared_proof_and_resume_without_duplicate_child(tmp_path, monkeypatch):
    one = _batch_test_member("BYBIT_LATENCY")
    two = _batch_test_member("HEALTH_MONITOR")
    raw = _batch_test_raw(one, two)
    lock = tmp_path / "lock"
    lock.touch()
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", Mock())
    verify = Mock(return_value=Path("/sealed"))
    monkeypatch.setattr(stage, "_verify_binding_dependency", verify)
    receipt = Mock()
    monkeypatch.setattr(stage, "_binding_batch_receipt", receipt)
    applied = set()
    fail = True

    def child(member, **kwargs):
        nonlocal fail
        kwargs["source_check"]()
        with lock.open("rb") as fd, pytest.raises(BlockingIOError):
            stage.fcntl.flock(fd, stage.fcntl.LOCK_EX | stage.fcntl.LOCK_NB)
        assert kwargs["dependency"] == Path("/sealed")
        if member == two.encode() and fail:
            fail = False
            raise RuntimeError("unknown child outcome")
        if member in applied:
            return "COMPONENT_ALREADY_ACCEPTED"
        applied.add(member)
        return "COMPONENT_RUNTIME_ACCEPTED"

    runner = Mock(side_effect=child)
    monkeypatch.setattr(stage, "_bind_dependency_locked", runner)
    kwargs = dict(reviewed_main="f" * 40, git_bytes=Mock(return_value=raw),
                  source_check=Mock(), state_root=tmp_path, backup_root=tmp_path,
                  lock_path=lock)
    with pytest.raises(RuntimeError, match="unknown child outcome"):
        stage.bind_dependency(raw, **kwargs)
    assert applied == {one.encode()}
    assert verify.call_count == 1
    receipt.assert_not_called()
    assert stage.bind_dependency(raw, **kwargs) == "COMPONENT_RUNTIME_ACCEPTED"
    assert applied == {one.encode(), two.encode()}
    assert verify.call_count == 2
    receipt.assert_called_once()
    assert stage.bind_dependency(raw, **kwargs) == "COMPONENT_ALREADY_ACCEPTED"
    assert runner.call_count == 6


def test_batch_source_drift_prevents_any_child(tmp_path, monkeypatch):
    raw = _batch_test_raw(_batch_test_member("BYBIT_LATENCY"),
                          _batch_test_member("HEALTH_MONITOR"))
    lock = tmp_path / "lock"
    lock.touch()
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", Mock())
    child = Mock()
    monkeypatch.setattr(stage, "_bind_dependency_locked", child)
    with pytest.raises(RuntimeError, match="BIND_REQUEST_DRIFT"):
        stage.bind_dependency(
            raw, reviewed_main="f" * 40, git_bytes=Mock(return_value=b"foreign"),
            source_check=Mock(), state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
        )
    child.assert_not_called()


def test_loaded_entry_match_uses_actual_linux_procfs_null_bytes():
    script = Path("/srv/cripta/components/owner/releases/reviewed/worker.py")
    prefix = [b"/sealed/ld-linux-x86-64.so.2", b"--inhibit-cache",
              b"--library-path", b"/sealed/lib", b"--argv0", b"/sealed/python",
              b"/sealed/python3.12", b"-B", b"-S", b"-P"]
    args = ("--account", "SUB")
    cmd = [*prefix, str(script).encode(), *(arg.encode() for arg in args), b""]
    assert stage._loaded_entry_matches(b"\0".join(cmd), script, args)
    assert not stage._loaded_entry_matches(b"\\0".join(cmd), script, args)
    assert not stage._loaded_entry_matches(b"\0".join(cmd[:-1]), script, args)
    assert not stage._loaded_entry_matches(b"\0".join(cmd), script, ("--account", "MAIN"))
    assert not stage._loaded_entry_matches(b"\0".join(cmd), script.with_name("foreign.py"), args)
    assert stage._loaded_entry_matches(
        b"\0".join([*prefix, str(script).encode(), b""]), script, (),
    )


# The next six owners use distinct real predecessor layouts. They remain
# selectable only when their component-specific behavior/rollback probes exist.
_NEXT_LAYOUT_CASES = (
    ("JOB_INTAKE", "research/server/jobs", "cripta-job-intake.service", "intake.py",
     "f93c7d290ee21f1141f1ddf9b304e9497c81def463a1f0a60a6c68415187c1ae", "research"),
    ("JOB_RUNNER", "research/server/jobs", "cripta-job-runner.service", "runner.py",
     "9581279caf53b083ae188cefb006c03f95873fc45ffcacebb626d0cac6558a99", "research"),
    ("UNIVERSAL_EXIT_SHADOW", "operations/systemd", "cripta-universal-exit-shadow.service",
     "universal_exit_shadow_runtime.py",
     "63d355d860f97c70bf97cd110f4d6eaeb83ae4deed577927571468bfd6ac088a", "dual"),
    ("LIFECYCLE_SUPERVISOR", "operations/systemd", "cripta-lifecycle-supervisor.service",
     "lifecycle_supervisor_runtime.py",
     "464525365dfcec1723381cacdeabaf7dd3b4427db67a9aa9310f738acedbb93c", "dual"),
    ("ACCOUNT_LIFECYCLE_SUB", "operations/systemd", "cripta-lifecycle-account@.service",
     "account_lifecycle_worker.py",
     "81b2b40b117d07717bac4c184f115c21d7c88e3bbef8e3bd55624563de214329", "template"),
    ("RUNTIME_RECOVERY_SUPERVISOR", "operations/systemd",
     "cripta-runtime-recovery-supervisor.service", "runtime_recovery_supervisor.py",
     "808733a5ef3252cd6bb28af2abd2f2f1dd5fdaa5203def83a8f71d4cf1d78b62", "nested"),
)


@pytest.mark.parametrize("component,unit_dir,unit,entry,digest,layout", _NEXT_LAYOUT_CASES)
def test_next_group_exact_predecessor_layout_preserves_unit_contract(
    component, unit_dir, unit, entry, digest, layout,
):
    root = Path(__file__).resolve().parents[1]
    fixture = unit_dir + "/" + unit
    prior = (root / fixture).read_bytes()
    assert stage.dep.digest(prior) == digest
    research = layout == "research"
    legacy = Path("/data/cripta/research/tooling" if research else "/srv/cripta/runtime")
    current = legacy / "current"
    pythonpath = None if research else str(current / "src")
    if layout == "dual":
        pythonpath = (
            str(current / "src") + ":" + str(current / ".venv/lib/python3.12/site-packages")
        )
    owner = stage._NEXT_OWNERS[component]
    assert owner.prior_fixture == fixture
    assert Path(owner.entry).name == entry
    assert owner.legacy_root == legacy
    assert owner.prior_pythonpath_exact == pythonpath
    assert owner.prior_fragment == (unit if layout == "template" else None)
    assert owner.nested_entry == (layout == "nested")
    assert owner.entry_imports == (layout == "nested")
    candidate = stage.owner_binding(owner, prior, Path("/candidate"), Path("/bundle"))
    assert candidate.count(b"ExecStart=") == 1
    assert candidate.count(b"WorkingDirectory=/candidate\n") == 1
    assert candidate.count(b"Environment=PYTHONPATH=") == 1
    assert (b"/candidate/" + owner.script_name.encode() + b"\n") in candidate
    assert b"/bundle/" in candidate
    assert (b"ReadOnlyPaths=/candidate\n" in candidate) == (not research)
    if layout == "nested":
        assert (
            b"Environment=PYTHONPATH=/candidate/operations/monitoring:/candidate/src:" in candidate
        )

    def invariant_lines(data):
        return [line for line in data.splitlines() if not (
            line.startswith((b"ExecStart=", b"WorkingDirectory=", b"Environment=PYTHONPATH="))
            or line in (("ReadOnlyPaths=" + str(current)).encode(), b"ReadOnlyPaths=/candidate")
        )]

    # Preserve account/credential mounts, write scopes, sandboxing, restart
    # policy and service edges byte for byte.
    assert invariant_lines(candidate) == invariant_lines(prior)
    prior_start = next(line for line in prior.splitlines() if line.startswith(b"ExecStart="))
    with pytest.raises(RuntimeError, match="BIND_PRIOR_COMMAND"):
        stage.owner_binding(owner, prior.replace(prior_start, b"ExecStart=/bin/false"),
                            Path("/candidate"), Path("/bundle"))
    if pythonpath is not None:
        with pytest.raises(RuntimeError, match="BIND_PRIOR_PYTHONPATH"):
            stage.owner_binding(owner, prior.replace(
                ("Environment=PYTHONPATH=" + pythonpath).encode(),
                b"Environment=PYTHONPATH=/foreign"),
                Path("/candidate"), Path("/bundle"))
    assert (component in stage._OWNERS) == (
        component in stage._NEXT_MONITORS | stage._RESEARCH_OWNERS
    )


def test_nested_entry_sibling_import_scope_requires_sealed_sibling():
    owner = stage.BindingOwner(
        "UNREGISTERED", "test.service", "test", "operations/monitoring/worker.py",
        "unused", None, nested_entry=True, entry_imports=True,
        local_sources=("src/bybit_workbench/__init__.py",),
    )
    with pytest.raises(RuntimeError, match="BIND_ENTRY_IMPORT_SCOPE"):
        stage._candidate_pythonpath(owner, Path("/candidate"), Path("/bundle"))


@pytest.mark.parametrize("component,count", [
    ("JOB_INTAKE", 0), ("JOB_RUNNER", 0), ("UNIVERSAL_EXIT_SHADOW", 84),
    ("LIFECYCLE_SUPERVISOR", 115), ("ACCOUNT_LIFECYCLE_SUB", 112),
    ("RUNTIME_RECOVERY_SUPERVISOR", 128),
])
def test_next_owner_closure_is_exact_unique_and_admission_scoped(component, count):
    owner = stage._NEXT_OWNERS[component]
    assert len(owner.local_sources) == len(set(owner.local_sources)) == count
    assert owner.entry not in owner.local_sources
    assert (component in stage._OWNERS) == (
        component in stage._NEXT_MONITORS | stage._RESEARCH_OWNERS
    )
    if component == "RUNTIME_RECOVERY_SUPERVISOR":
        assert "operations/monitoring/sub_ws_technical_recovery_adapter.py" in owner.local_sources
    assert all(not Path(p).is_absolute() and ".." not in Path(p).parts
               for p in owner.local_sources)


def test_next_group_import_probe_rejects_side_effect(tmp_path):
    owner = stage._NEXT_OWNERS["JOB_INTAKE"]
    entry = tmp_path / "intake.py"
    local = tmp_path / "src"
    entry.write_text("def main(): pass\\ndef accept(): pass\\n".replace("\\n", "\n"))
    args = [sys.executable, "-B", "-S", "-P", "-c",
            stage._next_import_code(owner), str(entry), str(local)]
    result = subprocess.run(args, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0 and result.stdout.strip() == "BIND_IMPORT_PASS"
    entry.write_text("import socket\\nsocket.create_connection(('127.0.0.1', 1))\\n"
                     "def main(): pass\\ndef accept(): pass\\n".replace("\\n", "\n"))
    result = subprocess.run(args, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0 and "BIND_IMPORT_SIDE_EFFECT" in result.stderr


def test_next_group_research_job_isolated_roundtrip(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    jobs = tmp_path / "jobs"
    incoming = tmp_path / "incoming"
    reports = tmp_path / "reports"
    monkeypatch.setenv("CRIPTA_JOB_ROOT", str(jobs))
    monkeypatch.setenv("CRIPTA_JOB_INCOMING", str(incoming))
    monkeypatch.setenv("CRIPTA_REPORT_ROOT", str(reports))
    monkeypatch.setenv("CRIPTA_DATASET_ROOT", str(tmp_path / "datasets"))
    intake = runpy.run_path(str(root / stage._NEXT_OWNERS["JOB_INTAKE"].entry))
    runner = runpy.run_path(str(root / stage._NEXT_OWNERS["JOB_RUNNER"].entry))
    assert intake["ROOT"] == runner["ROOT"] == jobs
    for directory in (incoming, reports, *(jobs / p for p in (
        "queued", "running", "completed", "failed",
        "intake/accepted", "intake/rejected", "intake/staging",
    ))):
        directory.mkdir(parents=True, exist_ok=True)
    job_id = "C2-R849-ISOLATED-SMOKE"
    manifest = dict(
        job_id=job_id, title="Isolated release smoke", line="current",
        entrypoint="probe.py", dataset={"period": "20261101_20261102", "symbols": ["BTCUSDT"]},
        parameters={}, dependencies=[], timeout_seconds=60,
    )
    good = incoming / "smoke.zip"
    with zipfile.ZipFile(good, "w") as archive:
        archive.writestr("job.json", json.dumps(manifest))
        archive.writestr("probe.py", 'print("ISOLATED_OK")')
    intake["accept"](good)
    assert (jobs / "queued" / job_id).is_dir() and not good.exists()
    claimed = runner["next_job"]()
    assert claimed == jobs / "running" / job_id
    runner["execute"](claimed)
    receipt = json.loads((jobs / "completed" / job_id / "status.json").read_text())
    assert receipt["status"] == "completed" and receipt["exit_code"] == 0
    assert not claimed.exists()
    assert (reports / job_id / "stdout.log").read_text().strip() == "ISOLATED_OK"
    assert json.loads((reports / job_id / "result.json").read_text()) == receipt
    bad = incoming / "bad.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("../outside.txt", "must not escape")
    intake["accept"](bad)
    rejected = list((jobs / "intake/rejected").glob("*/receipt.json"))
    assert len(rejected) == 1 and json.loads(rejected[0].read_text())["status"] == "rejected"
    assert not (tmp_path / "outside.txt").exists()
    assert runner["next_job"]() is None


def _next_monitor_row(component, now):
    common = {"file_mtime_ms": int(now * 1000)}
    observed = stage.datetime.fromtimestamp(now, UTC).isoformat()
    if component == "UNIVERSAL_EXIT_SHADOW":
        return {**common, "observed_at": observed, "service": "universal_exit_shadow",
                "state": "RUNNING", "engine": "UniversalExitEngine",
                "execution_rights": "NONE", "consumer_instance_id": "shadow",
                "claimed_count": 0, "blocked_count": 0, "evaluations_recorded": 0,
                "claimed_positions": [], "blocked_positions": []}
    if component == "LIFECYCLE_SUPERVISOR":
        return {**common, "observed_at": observed, "service": "lifecycle_supervisor",
                "state": "RUNNING", "trading_rights": "NONE", "projected_events": 0,
                "opened_faults": 0, "resolved_faults": 0, "active_fault_codes": [],
                "exchange_state_max_age_seconds": 15, "exit_owner_max_age_seconds": 10,
                "critical_delivery": {}, "exposure_audit": {
                    "state": "VERIFIED", "reasons": [], "unknown_open_count": 0},
                "protection_audit": {"account_read_complete": True,
                                     "account_identity_present": True,
                                     "positions_checked": 0, "states": {}}}
    if component == "ACCOUNT_LIFECYCLE_SUB":
        return {**common, "observed_at": observed, "state": "VERIFIED_ACCOUNT_SCAN",
                "trading_rights": "NONE", "positions_seen": 0, "exchange_positions_seen": 0,
                "opened_faults": 0, "resolved_faults": 0, "protection_states": {}}
    return {**common, "release": "a" * 40, "journal_sha256": "b" * 64, "evidence": {
        "release": "a" * 40, "status": "OBSERVE_ONLY",
        "units": {str(i): {"dispatch": False} for i in range(10)},
        "sub_ws_technical": {"state": "BLOCKED", "reason": "RECOVERY_ATTEMPT_BUDGET_EXHAUSTED",
                             "exchange_mutation": False, "gate_change": False,
                             "owner_arm_change": False}}}


@pytest.mark.parametrize("component", sorted(stage._NEXT_MONITORS))
def test_next_monitor_completed_cycle_and_stale_rejection(component, monkeypatch):
    now = 1796604000.0
    monkeypatch.setattr(stage.time, "time", lambda: now)
    row = _next_monitor_row(component, now)
    assert stage._next_monitor_sample(component, row, started=now - 1, previous=0,
                                      baseline=row) == int(now * 1000)
    with pytest.raises(RuntimeError, match="BIND_NEXT_FRESHNESS"):
        stage._next_monitor_sample(component, row, started=now + 3, previous=0, baseline=row)


def test_next_recovery_budget_cannot_reset_or_dispatch(monkeypatch):
    now = 1796604000.0
    monkeypatch.setattr(stage.time, "time", lambda: now)
    component = "RUNTIME_RECOVERY_SUPERVISOR"
    row = _next_monitor_row(component, now)
    changed = {**row, "journal_sha256": "c" * 64}
    with pytest.raises(RuntimeError, match="BIND_RECOVERY_JOURNAL"):
        stage._next_monitor_sample(component, changed, started=now - 1,
                                   previous=0, baseline=row)
    changed = json.loads(json.dumps(row))
    changed["evidence"]["units"]["0"]["dispatch"] = True
    with pytest.raises(RuntimeError, match="BIND_RECOVERY_DISPATCH"):
        stage._next_monitor_sample(component, changed, started=now - 1,
                                   previous=0, baseline=row)


def test_next_sub_lifecycle_requires_new_committed_signed_snapshot(monkeypatch):
    now = 1796604000.0
    monkeypatch.setattr(stage.time, "time", lambda: now)
    component = "ACCOUNT_LIFECYCLE_SUB"
    row = _next_monitor_row(component, now)
    before = {"events": 10, "faults": 2, "signed": [1, int(now * 1000) - 20000, 0, 0, 0]}
    db = {"events": 10, "faults": 2, "signed": [2, int(now * 1000), 0, 0, 0]}
    assert stage._next_monitor_accept(component, row, db, before,
                                      started=now - 1)["db"]["signed_snapshot_id"] == 2
    with pytest.raises(RuntimeError, match="BIND_SUB_LIFECYCLE_SIGNED_READ"):
        stage._next_monitor_accept(component, row, before, before, started=now - 1)
    with pytest.raises(RuntimeError, match="BIND_NEXT_HISTORY"):
        stage._next_monitor_accept(component, row, {**db, "faults": 1}, before,
                                   started=now - 1)


@pytest.mark.parametrize("component", sorted(stage._NEXT_MONITORS))
def test_next_monitor_preserves_all_other_owners(component):
    owner = stage._OWNERS[component]
    neighbors = stage._next_monitor_neighbors(owner)
    assert len(neighbors) == len(set(neighbors)) == 24
    assert owner.unit not in neighbors
    assert "cripta-job-intake.service" in neighbors
    assert "cripta-job-runner.service" in neighbors
    assert "cripta-universal-exit-consumer.service" in neighbors
    assert "cripta-real-service-broker.service" in neighbors


def test_next_sub_lifecycle_degraded_scan_does_not_gate_technical_acceptance(monkeypatch):
    now = 1796604000.0
    monkeypatch.setattr(stage.time, "time", lambda: now)
    component = "ACCOUNT_LIFECYCLE_SUB"
    row = {"file_mtime_ms": int(now * 1000), "state": "UNKNOWN", "positions_seen": 0,
           "observed_at": stage.datetime.fromtimestamp(now, UTC).isoformat(),
           "trading_rights": "NONE", "reasons": ["EXCHANGE_READ_UNAVAILABLE"]}
    assert stage._next_monitor_sample(component, row, started=now - 1, previous=0,
                                      baseline=row) == int(now * 1000)
    db = {"events": 10, "faults": 2, "signed": None}
    result = stage._next_monitor_accept(component, row, db, db, started=now - 1)
    assert result["db"]["signed_read"] == "DEGRADED_NOT_VERIFIED"
    assert result["financial_readiness"] == "NOT_CHECKED_HERE"
    with pytest.raises(RuntimeError, match="BIND_SUB_LIFECYCLE_CYCLE"):
        stage._next_monitor_sample(component, {**row, "reasons": []}, started=now - 1,
                                   previous=0, baseline=row)


@pytest.mark.parametrize("component", sorted(stage._RESEARCH_OWNERS))
def test_research_binding_requires_reviewed_idle_inventory(component):
    row = {"schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY",
           "component": component, "dependency_digest": "a" * 64,
           "source_commit": "b" * 40, "source_sha256": "c" * 64}
    with pytest.raises(RuntimeError, match="BIND_RESEARCH_INVENTORY_REQUEST"):
        stage.parse_binding_request(json.dumps(row).encode())
    row["research_idle_digest"] = "d" * 64
    assert stage.parse_binding_request(json.dumps(row).encode())["research_idle_digest"] == "d" * 64
    row["component"] = "BYBIT_LATENCY"
    with pytest.raises(RuntimeError, match="BIND_REQUEST"):
        stage.parse_binding_request(json.dumps(row).encode())


def test_research_inventory_preserved_and_busy_queue_refused(tmp_path, monkeypatch):
    root = tmp_path / "jobs"
    incoming = tmp_path / "incoming"
    for path in (root / "queued", root / "running", root / "intake/staging", incoming):
        path.mkdir(parents=True)
    orphan = root / "running" / "historical"
    orphan.mkdir()
    (orphan / "status.json").write_text("historical")
    monkeypatch.setattr(stage, "_RESEARCH_JOB_ROOT", root)
    monkeypatch.setattr(stage, "_RESEARCH_INCOMING", incoming)
    digest = stage.dep.digest(stage.dep.canonical(stage._research_inventory()))
    stage._research_idle_inventory(digest)
    (incoming / "new.zip").touch()
    with pytest.raises(RuntimeError, match="BIND_RESEARCH_QUEUE_BUSY"):
        stage._research_idle_inventory(digest)
    (incoming / "new.zip").unlink()
    (root / "running" / "new-claim").mkdir()
    with pytest.raises(RuntimeError, match="BIND_RESEARCH_INVENTORY_DRIFT"):
        stage._research_idle_inventory(digest)
    assert (orphan / "status.json").read_text() == "historical"


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="Linux pidfd required")
@pytest.mark.parametrize("race", [False, True])
def test_research_stop_pauses_exact_child_and_resumes_on_admission_race(monkeypatch, race):
    owner = stage._OWNERS["JOB_RUNNER"]
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    calls = []
    try:
        def process(_owner, pid, *, paused):
            assert pid == child.pid
            fields = Path(f"/proc/{pid}/status").read_text()
            stopped = any(line.startswith("State:") and "T (stopped)" in line
                          for line in fields.splitlines())
            if paused and not stopped:
                raise RuntimeError("BIND_RESEARCH_NOT_PAUSED")
            return "123", 1

        def inventory(_digest):
            calls.append("inventory")
            if race and calls.count("inventory") == 2:
                raise RuntimeError("BIND_RESEARCH_QUEUE_BUSY")

        def stop():
            calls.append("stop")
            process(owner, child.pid, paused=True)
            child.terminate()
            os.kill(child.pid, stage.signal.SIGCONT)
            assert child.wait(timeout=5) == -stage.signal.SIGTERM

        monkeypatch.setattr(stage, "_research_process", process)
        monkeypatch.setattr(stage, "_research_idle_inventory", inventory)
        monkeypatch.setattr(host, "_ctl", lambda *args: (
            "KillMode=control-group\\nKillSignal=15\\nSendSIGHUP=no"
        ).replace("\\n", "\n"))
        if race:
            with pytest.raises(RuntimeError, match="BIND_RESEARCH_QUEUE_BUSY"):
                stage._research_stop(owner, child.pid, "a" * 64, stop, lambda: True,
                                     lambda *args, **kwargs: None)
            assert "stop" not in calls
            assert child.poll() is None
            deadline = stage.time.monotonic() + 2
            while True:
                fields = Path(f"/proc/{child.pid}/status").read_text()
                if not any(line.startswith("State:") and "T (stopped)" in line
                           for line in fields.splitlines()):
                    break
                assert stage.time.monotonic() < deadline
                stage.time.sleep(0.02)
        else:
            stage._research_stop(owner, child.pid, "a" * 64, stop, lambda: True,
                                 lambda *args, **kwargs: None)
            assert "stop" in calls
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


@pytest.mark.parametrize("last", [
    "RESEARCH_QUIESCE_INTENT", "RESEARCH_QUIESCENT", "DEPLOY_STOP_INTENT",
    "ROLLBACK_STOP_INTENT",
])
def test_research_pause_reconciliation_selects_only_last_exact_intent(last):
    intent = {"phase": "RESEARCH_QUIESCE_INTENT", "pid": 123,
              "start_ticks": "456", "idle_inventory_sha256": "a" * 64}
    events = [{"phase": "ADMISSION"}, intent]
    if last != intent["phase"]:
        events.append({"phase": last})
    assert stage._research_pause_intent(events) == intent
    assert stage._research_pause_intent(events + [{"phase": "DEPLOY_BINDING_INTENT"}]) is None
    assert stage._research_pause_intent(events + [{"phase": "COMPONENT_RUNTIME_ACCEPTED"}]) is None
    if last != "RESEARCH_QUIESCE_INTENT":
        assert stage._research_pause_intent([{"phase": "ADMISSION"}, {"phase": last}]) is None


@pytest.mark.parametrize("component,is_sub", [
    ("PRIVATE_RUNTIME", False), ("PRIVATE_RUNTIME", True),
    ("ENTRY", False), ("ENTRY", True),
])
def test_trading_dependency_renderer_preserves_account_scope(component, is_sub):
    import component_release_runtime as runtime

    sub = "ta-" + "a" * 32
    commit = "b" * 40
    digest = "c" * 64
    repo = Path(__file__).resolve().parents[1]
    if component == "PRIVATE_RUNTIME":
        unit = "cripta-private-runtime" + ("@" + sub if is_sub else "") + ".service"
        prior = runtime.pinned_binding(component, unit, commit)
    else:
        unit = "cripta-universal-entry-consumer" + ("@" + sub if is_sub else "") + ".service"
        fixture = "cripta-universal-entry-consumer" + ("@" if is_sub else "") + ".service"
        prior = (repo / "operations/systemd" / fixture).read_bytes()
    kwargs = dict(component=component, unit=unit, sub=sub, prior=prior,
                  source_commit=commit, dependency_digest=digest)
    new = stage.trading_dependency_binding(**kwargs)
    package = f"/srv/cripta/components/dependencies/{digest}/usr/bin/python".encode()
    assert package + b" -B -S -P " in new
    assert b"CRIPTA_RELEASE_COMMIT=" + commit.encode() in new
    assert b"/srv/cripta/runtime/current" not in new
    assert b".venv/bin/python" not in new
    for key in (b"BindsTo=", b"EnvironmentFile=", b"User=", b"Group=",
                b"Environment=CRIPTA_UNIVERSAL_ENTRY_MAINNET_CONSUMER=",
                b"Environment=CRIPTA_TRADING_ACCOUNT_ID="):
        assert [line for line in prior.splitlines() if line.startswith(key)] == [
            line for line in new.splitlines() if line.startswith(key)
        ]
    assert new.count(b"--sub-account=") == int(is_sub)
    for patch in ({"unit": "foreign.service"}, {"source_commit": "../other"},
                  {"dependency_digest": "invalid"},
                  {"prior": prior + b"ExecStart=/bin/false\n"}):
        with pytest.raises(RuntimeError, match="BIND_TRADING_"):
            stage.trading_dependency_binding(**{**kwargs, **patch})


def test_trading_entry_owners_retain_sub_stop_edge_and_source_identity():
    main = stage._TRADING_ENTRY_OWNERS["ENTRY_MAIN"]
    sub = stage._TRADING_ENTRY_OWNERS["ENTRY_SUB"]
    fields = dict.fromkeys((*stage._STOP_EDGES, "DropInPaths"), "")
    assert stage._binding_stop_scope(main, fields)
    assert not stage._binding_stop_scope(sub, fields)
    fields["BindsTo"] = "cripta-private-runtime@" + stage._TRADING_SUB + ".service"
    assert stage._binding_stop_scope(sub, fields)
    fields["BoundBy"] = "unrelated.service"
    assert not stage._binding_stop_scope(sub, fields)
    plan = dict(schema_version=6, operation="BIND_SEALED_DEPENDENCY",
                component="ENTRY_SUB", dependency_digest="d" * 64,
                source_commit="a" * 40, source_sha256="e" * 64)
    assert stage.parse_binding_request(json.dumps(plan).encode())["baseline_commit"] == "a"*40
    with pytest.raises(RuntimeError, match="BIND_ENTRY_UNCHANGED_SOURCE"):
        stage.parse_binding_request(json.dumps({**plan, "baseline_commit": "b"*40}).encode())


def test_entry_health_evidence_separates_runtime_progress_from_finance(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = dict(trading_account_id=stage._TRADING_MAIN, account_connector_id="ac-"+"a"*32,
               release_commit="b"*40, state="BLOCKED", detail="ACCOUNT_ENTRY_SAFETY_BLOCKED",
               observed=98.0, updated=98.1)
    args = dict(account=stage._TRADING_MAIN, connector=row["account_connector_id"],
                commit=row["release_commit"], started=97.0, previous=98000)
    assert stage._entry_health_sample(row, **args) == 98100
    for patch in ({"trading_account_id": stage._TRADING_SUB},
                  {"release_commit": "c"*40}, {"observed": 80.0},
                  {"state": "READY"}, {"updated": 97.0}):
        with pytest.raises(RuntimeError, match="BIND_ENTRY_HEALTH"):
            stage._entry_health_sample({**row, **patch}, **args)


def test_trading_batch_requires_exact_entry_sub_dependency_request():
    common = dict(schema_version=6, operation="BIND_SEALED_DEPENDENCY",
                  dependency_digest="d"*64, source_commit="b"*40, source_sha256="c"*64)
    main = json.dumps({**common, "component": "ENTRY_MAIN"})
    sub = json.dumps({**common, "component": "ENTRY_SUB"})
    private = {**common, "operation": "BIND_SEALED_DEPENDENCY_PRIVATE",
               "component": "PRIVATE_RUNTIME", "source_commit": "a"*40,
               "prior_request_main": "e"*40, "prior_request_sha256": "f"*64,
               "entry_sub_request_sha256": stage.dep.digest(sub.encode())}
    raw = json.dumps(private)
    def batch(rows):
        return json.dumps(dict(schema_version=6,
            operation="BIND_SEALED_DEPENDENCY_BATCH", members=rows)).encode()
    assert stage._binding_members(batch([main, sub, raw])) == (
        main.encode(), sub.encode(), raw.encode(),
    )
    for rows in ([sub, main, raw], [sub, raw],
                 [main, sub, json.dumps({**private, "entry_sub_request_sha256": "0"*64})]):
        with pytest.raises(RuntimeError, match="BIND_TRADING_GROUP_SCOPE"):
            stage._binding_members(batch(rows))
    with pytest.raises(RuntimeError, match="BIND_TRADING_GROUP_SCOPE"):
        stage._binding_members(raw.encode())
    with pytest.raises(RuntimeError, match="BIND_PRIVATE_REQUEST"):
        stage.parse_binding_request(json.dumps({**private, "unit": "other.service"}).encode())


@pytest.mark.parametrize("fail_sub", [False, True])
def test_trading_group_controller_routes_private_after_both_entry_acceptances(
    monkeypatch, tmp_path, fail_sub,
):
    common = dict(schema_version=6, operation="BIND_SEALED_DEPENDENCY",
                  dependency_digest="d"*64, source_commit="b"*40, source_sha256="c"*64)
    main = json.dumps({**common, "component": "ENTRY_MAIN"})
    sub = json.dumps({**common, "component": "ENTRY_SUB"})
    private = json.dumps({**common, "operation": "BIND_SEALED_DEPENDENCY_PRIVATE",
        "component": "PRIVATE_RUNTIME", "source_commit": "a"*40,
        "prior_request_main": "e"*40, "prior_request_sha256": "f"*64,
        "entry_sub_request_sha256": stage.dep.digest(sub.encode())})
    raw = json.dumps(dict(schema_version=6, operation="BIND_SEALED_DEPENDENCY_BATCH",
                          members=[main, sub, private])).encode()
    lock = tmp_path / "lock"
    lock.touch()
    calls = []
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", lambda *a, **kw: None)
    dependency = tmp_path / ("d"*64)
    monkeypatch.setattr(stage, "_verify_binding_dependency", lambda *a: dependency)

    def entry(member, **kw):
        assert kw["dependency"] == dependency
        component = stage.parse_binding_request(member)["component"]
        calls.append(component)
        kw["source_check"]()
        if component == "ENTRY_SUB" and fail_sub:
            raise RuntimeError("SUB_ROLLBACK_VERIFIED")
        return "COMPONENT_RUNTIME_ACCEPTED"

    def private_bind(member, **kw):
        assert member == private.encode() and kw["entry_sub_raw"] == sub.encode()
        assert kw["dependency"] == dependency
        assert calls == ["ENTRY_MAIN", "ENTRY_SUB"]
        kw["source_check"]()
        calls.append("PRIVATE_RUNTIME")
        return "COMPONENT_RUNTIME_ACCEPTED"

    monkeypatch.setattr(stage, "_bind_dependency_locked", entry)
    monkeypatch.setattr(stage, "_bind_private_dependency_locked", private_bind)
    monkeypatch.setattr(stage, "_binding_batch_receipt",
                        lambda *_: calls.append("BATCH_RECEIPT"))
    args = dict(reviewed_main="e"*40, git_bytes=lambda *a: raw, source_check=lambda: None,
                state_root=tmp_path, backup_root=tmp_path, lock_path=lock)
    if fail_sub:
        with pytest.raises(RuntimeError, match="SUB_ROLLBACK_VERIFIED"):
            stage.bind_dependency(raw, **args)
        assert calls == ["ENTRY_MAIN", "ENTRY_SUB"]
    else:
        assert stage.bind_dependency(raw, **args) == "COMPONENT_RUNTIME_ACCEPTED"
        assert calls == ["ENTRY_MAIN", "ENTRY_SUB", "PRIVATE_RUNTIME", "BATCH_RECEIPT"]


def test_native_mixed_artifact_hash_is_not_nominal_source_hash(tmp_path):
    import hashlib

    root = tmp_path / "native"
    root.mkdir()
    entry = root / stage._NATIVE_ENTRY
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"exact producer\n")
    mixed = root / "src" / "legacy_audit.py"
    mixed.parent.mkdir()
    mixed.write_bytes(b"accepted mixed legacy source\n")
    (root / "INSTALLED_COMMIT").write_text("a" * 40 + "\n")
    prior = root / "pinned-market-source.service"
    prior.write_bytes(b"reviewed exact unit\n")
    for p in root.rglob("*"):
        p.chmod(0o550 if p.is_dir() else 0o440)
    root.chmod(0o550)
    uid, gid = os.geteuid(), root.stat().st_gid
    try:
        tree, count = stage._native_tree(root, uid=uid, gid=gid)
        manifest = {
            "schema": "MARKET_SOURCE_COMPONENT_865_RECOVERY_V2",
            "source_commit": "a" * 40, "content_tree_sha256": tree,
            "content_entry_count": count,
            "candidate_unit_sha256": hashlib.sha256(prior.read_bytes()).hexdigest(),
        }
        raw = json.dumps(manifest).encode()
        root.chmod(0o750)
        meta = root / stage._NATIVE_MANIFEST
        meta.write_bytes(raw)
        meta.chmod(0o440)
        root.chmod(0o550)
        plan = {
            "source_manifest_sha256": hashlib.sha256(raw).hexdigest(),
            "source_commit": "a" * 40, "source_tree_sha256": tree,
            "source_entry_count": count,
            "source_sha256": hashlib.sha256(entry.read_bytes()).hexdigest(),
            "prior_unit_sha256": manifest["candidate_unit_sha256"],
        }
        assert stage._native_artifact(root, plan, uid=uid, gid=gid) == (
            raw, prior.read_bytes(),
        )
        mixed.chmod(0o640)
        mixed.write_bytes(b"new nominal source, not accepted mixed source\n")
        mixed.chmod(0o440)
        with pytest.raises(RuntimeError, match="BIND_NATIVE_TREE_DIGEST"):
            stage._native_artifact(root, plan, uid=uid, gid=gid)
    finally:
        root.chmod(0o750)
        for p in root.rglob("*"):
            p.chmod(0o750 if p.is_dir() else 0o640)


def _native_sample_row():
    return {
        "active_count": 1, "locks": 1,
        "active": {"session": "1" * 32, "commit": "a" * 40, "state": "ACTIVE",
                   "opened": "2026-12-07T14:00:00+00:00",
                   "last": "2026-12-07T14:00:20+00:00", "ended": None},
        "cursors": {symbol: [10, 1, 100, "exec", "2026-12-07T14:00:20+00:00"]
                    for symbol in stage._NATIVE_SYMBOLS},
        "publication": {"id": 123, "commit": "a" * 40,
                        "at": "2026-12-07T14:00:20+00:00",
                        "status": "WATERMARKS_ONLY"},
    }


def test_native_acceptance_requires_one_writer_five_fresh_real_cursors():
    row = _native_sample_row()
    now = stage._native_time("2026-12-07T14:00:21+00:00")
    sample = stage._native_sample(row, commit="a" * 40, now=now)
    assert sample["session"] == "1" * 32
    for changes in ({"active_count": 2}, {"locks": 0}, {"cursors": {}},
                    {"publication": None}):
        with pytest.raises(RuntimeError, match="BIND_NATIVE"):
            stage._native_sample({**row, **changes}, commit="a" * 40, now=now)
    with pytest.raises(RuntimeError, match="BIND_NATIVE_FRESHNESS"):
        stage._native_sample(row, commit="a" * 40, now=now + 100)
    with pytest.raises(RuntimeError, match="BIND_NATIVE_OWNER"):
        stage._native_sample(row, commit="a" * 40, now=now, session="2" * 32)


def test_native_active_before_first_trade_is_pending_not_accepted():
    row = _native_sample_row()
    now = stage._native_time("2026-12-07T14:00:21+00:00")
    pending = {**row, "active": {**row["active"], "last": None},
               "cursors": {}, "publication": None}
    with pytest.raises(RuntimeError, match="BIND_NATIVE_FIRST_EVENT_PENDING") as exc:
        stage._native_sample(pending, commit="a" * 40, now=now)
    assert str(exc.value) in stage._NATIVE_STARTUP_PENDING
    with pytest.raises(RuntimeError, match="BIND_NATIVE_FIRST_EVENT_INCONSISTENT") as exc:
        stage._native_sample({**pending, "cursors": row["cursors"]},
                             commit="a" * 40, now=now)
    assert str(exc.value) not in stage._NATIVE_STARTUP_PENDING
    malformed = {**pending, "active": {**pending["active"], "last": "invalid"}}
    with pytest.raises(RuntimeError, match="BIND_NATIVE_TIME") as exc:
        stage._native_sample(malformed, commit="a" * 40, now=now)
    assert str(exc.value) not in stage._NATIVE_STARTUP_PENDING
    assert stage._native_sample(row, commit="a" * 40, now=now)["session"] == "1" * 32


def test_native_progress_and_terminal_gap_preserve_history():
    import copy

    row = _native_sample_row()
    now = stage._native_time("2026-12-07T14:00:21+00:00")
    before = stage._native_sample(row, commit="a" * 40, now=now)
    advanced = copy.deepcopy(row)
    advanced["active"]["last"] = "2026-12-07T14:00:22+00:00"
    for cursor in advanced["cursors"].values():
        cursor[0] += 1
        cursor[4] = advanced["active"]["last"]
    advanced["publication"]["id"] += 1
    advanced["publication"]["at"] = advanced["active"]["last"]
    after = stage._native_sample(advanced, commit="a" * 40, now=now + 2)
    stage._native_progress(before, after, require_progress=True)
    with pytest.raises(RuntimeError, match="BIND_NATIVE_CURSOR_NO_PROGRESS"):
        stage._native_progress(before, before, require_progress=True)
    with pytest.raises(RuntimeError, match="BIND_NATIVE_SESSION_DRIFT"):
        stage._native_progress(before, {**after, "session": "2" * 32})
    terminal = {
        "active_count": 0, "locks": 0, "active": None,
        "previous": {**advanced["active"], "state": "GAP",
                     "ended": "2026-12-07T14:00:23+00:00"},
        "previous_cursors": advanced["cursors"],
        "previous_publication": advanced["publication"],
    }
    assert stage._native_gap(
        terminal, before, commit="a" * 40, require_stopped=True,
    ) == after
    with pytest.raises(RuntimeError, match="BIND_NATIVE_WRITER_NOT_STOPPED"):
        stage._native_gap({**terminal, "locks": 1}, before,
                          commit="a" * 40, require_stopped=True)
    with pytest.raises(RuntimeError, match="BIND_NATIVE_HISTORY"):
        stage._native_gap({**terminal, "previous_cursors": {}}, before,
                          commit="a" * 40, require_stopped=True)
    with pytest.raises(RuntimeError, match="BIND_NATIVE_TERMINAL_GAP"):
        stage._native_gap({**terminal, "previous": advanced["active"]}, before,
                          commit="a" * 40, require_stopped=True)




def test_native_dependency_request_has_exact_immutable_identity_only():
    row = dict(schema_version=6, operation="BIND_SEALED_DEPENDENCY_MARKET_SOURCE",
               component="MARKET_SOURCE", source_commit="a" * 40,
               dependency_digest="b" * 64, source_sha256="c" * 64,
               source_manifest_sha256="d" * 64, source_tree_sha256="e" * 64,
               source_entry_count=2926, prior_unit_sha256="f" * 64)
    assert stage._parse_native_dependency_request(json.dumps(row).encode()) == row
    for patch in ({"unit": "other.service"}, {"baseline_commit": "b" * 40},
                  {"source_entry_count": True}, {"source_entry_count": 0},
                  {"schema_version": 6.0}, {"component": "ENTRY_OBSERVER"},
                  {"source_tree_sha256": "../escape"}, {"operation": "RUN"}):
        with pytest.raises(RuntimeError, match="BIND_NATIVE_REQUEST"):
            stage._parse_native_dependency_request(json.dumps({**row, **patch}).encode())
    missing = {k: v for k, v in row.items() if k != "prior_unit_sha256"}
    with pytest.raises(RuntimeError, match="BIND_NATIVE_REQUEST"):
        stage._parse_native_dependency_request(json.dumps(missing).encode())


def test_native_successor_requires_new_epoch_and_exact_stopped_history():
    import copy

    row = _native_sample_row()
    commit = "a" * 40
    now = stage._native_time("2026-12-07T14:00:30+00:00")
    terminal = stage._native_sample(row, commit=commit, now=now)
    new = copy.deepcopy(row)
    new["previous"] = {**row["active"], "state": "GAP",
                       "ended": "2026-12-07T14:00:21+00:00"}
    new["previous_cursors"] = copy.deepcopy(row["cursors"])
    new["previous_publication"] = copy.deepcopy(row["publication"])
    new["active"] = {**row["active"], "session": "2" * 32,
                     "opened": "2026-12-07T14:00:22+00:00",
                     "last": "2026-12-07T14:00:29+00:00"}
    new["publication"] = {**row["publication"], "id": 124,
                          "at": "2026-12-07T14:00:29+00:00"}
    for cursor in new["cursors"].values():
        cursor[0] = 1
        cursor[4] = new["active"]["last"]
    result = stage._native_successor(new, terminal, commit=commit, now=now)
    assert result["session"] == "2" * 32
    changed = copy.deepcopy(new)
    changed["active"]["commit"] = changed["publication"]["commit"] = "b" * 40
    assert stage._native_successor(
        changed, terminal, commit="b" * 40, prior_commit=commit, now=now,
    )["publication"]["commit"] == "b" * 40
    with pytest.raises(RuntimeError, match="BIND_NATIVE_TERMINAL_GAP"):
        stage._native_successor(changed, terminal, commit="b" * 40, now=now)
    assert stage._native_stability_sample(
        changed, terminal, stage._native_successor(
            changed, terminal, commit="b" * 40, prior_commit=commit, now=now,
        ), terminal_ended=new["previous"]["ended"], commit="b" * 40,
        prior_commit=commit, now=now,
    )["session"] == "2" * 32
    assert result["publication"]["id"] == 124
    for patch in (
        {"active": {**new["active"], "session": terminal["session"]}},
        {"active": {**new["active"], "opened": "2026-12-07T14:00:20+00:00"}},
        {"publication": {**new["publication"], "id": 123}},
        {"previous_publication": None},
        {"previous_publication": {**new["previous_publication"], "id": 124}},
        {"locks": 2},
    ):
        with pytest.raises(RuntimeError, match="BIND_NATIVE"):
            stage._native_successor({**new, **patch}, terminal, commit=commit, now=now)


def test_native_stability_preserves_terminal_history_after_hot_retention():
    import copy
    from datetime import UTC, datetime, timedelta

    row = _native_sample_row()
    commit = "a" * 40
    terminal = stage._native_sample(
        row, commit=commit, now=stage._native_time("2026-12-07T14:00:21+00:00"),
    )
    ended = "2026-12-07T14:00:21+00:00"
    new = copy.deepcopy(row)
    new["previous"] = {**row["active"], "state": "GAP", "ended": ended}
    new["previous_cursors"] = copy.deepcopy(row["cursors"])
    new["previous_publication"] = copy.deepcopy(row["publication"])
    new["active"] = {**row["active"], "session": "2" * 32,
                     "opened": "2026-12-07T14:00:22+00:00",
                     "last": "2026-12-07T14:00:29+00:00"}
    new["publication"] = {**row["publication"], "id": 124,
                          "at": "2026-12-07T14:00:29+00:00"}
    for cursor in new["cursors"].values():
        cursor[0] = 1
        cursor[4] = new["active"]["last"]
    first_time = stage._native_time("2026-12-07T14:00:30+00:00")
    first = stage._native_successor(new, terminal, commit=commit, now=first_time)
    with pytest.raises(RuntimeError, match="PUBLICATION_MISSING_EARLY"):
        stage._native_stability_sample(
            {**new, "previous_publication": None}, terminal, first,
            terminal_ended=ended, commit=commit, now=first_time,
        )
    late = copy.deepcopy(new)
    at = (datetime.fromtimestamp(first_time, UTC) + timedelta(seconds=1800)).isoformat()
    late["active"]["last"] = at
    late["publication"].update(id=1900, at=at)
    for cursor in late["cursors"].values():
        cursor[0] += 100
        cursor[4] = at
    late["previous_publication"] = None
    result = stage._native_stability_sample(
        late, terminal, first, terminal_ended=ended, commit=commit,
        now=stage._native_time(at),
    )
    assert result["publication"]["id"] == 1900
    for patch in (
        {"previous_cursors": {}},
        {"previous": {**late["previous"], "ended": at}},
        {"previous_publication": {**row["publication"], "id": 999}},
        {"active": {**late["active"], "session": "3" * 32}},
        {"locks": 2},
    ):
        with pytest.raises(RuntimeError, match="BIND_NATIVE"):
            stage._native_stability_sample(
                {**late, **patch}, terminal, first,
                terminal_ended=ended, commit=commit, now=stage._native_time(at),
            )
    # The initial cutover gate remains strict even after the horizon.
    with pytest.raises(RuntimeError, match="BIND_NATIVE_HISTORY"):
        stage._native_successor(late, terminal, commit=commit, now=stage._native_time(at))


def _native_retention_fields():
    return (
        {"Id": stage._NATIVE_UNIT, "ConsistsOf": stage._NATIVE_RETENTION_TIMER,
         "Wants": "network-online.target " + stage._NATIVE_RETENTION_TIMER},
        {"Id": stage._NATIVE_RETENTION_TIMER, "PartOf": stage._NATIVE_UNIT,
         "Triggers": stage._NATIVE_RETENTION_SERVICE, "UnitFileState": "disabled",
         "ActiveState": "active", "SubState": "waiting", "Job": ""},
        {"Id": stage._NATIVE_RETENTION_SERVICE, "UnitFileState": "disabled",
         "ActiveState": "inactive", "SubState": "dead", "Job": ""},
    )


def test_native_retention_actual_stop_graph_and_pending_job():
    source, timer, job = _native_retention_fields()
    stage._native_retention_scope(source, timer, job)
    # An independent active maintenance transaction must not be stopped.
    for patch in ({"ActiveState": "activating", "SubState": "start", "Job": "2103424"},
                  {"Job": "2103424"}, {"ActiveState": "failed", "SubState": "failed"}):
        with pytest.raises(RuntimeError, match="RETENTION_JOB_ACTIVE"):
            stage._native_retention_scope(source, timer, {**job, **patch})
    for patch in ({"PartOf": "other.service"}, {"UnitFileState": "enabled"},
                  {"Triggers": "other.service"}):
        with pytest.raises(RuntimeError, match="RETENTION_SCOPE"):
            stage._native_retention_scope(source, {**timer, **patch}, job)
    with pytest.raises(RuntimeError, match="RETENTION_SCOPE"):
        stage._native_retention_scope(
            {**source, "ConsistsOf": source["ConsistsOf"] + " other.timer"}, timer, job,
        )


def test_native_retention_drain_needs_both_timer_and_job_terminal():
    _, timer, job = _native_retention_fields()
    drained = {**timer, "ActiveState": "inactive", "SubState": "dead"}
    stage._native_retention_drained(drained, job)
    for changed_timer, changed_job in (
        (timer, job), (drained, {**job, "Job": "2103424"}),
        (drained, {**job, "ActiveState": "activating", "SubState": "start"}),
        ({**drained, "UnitFileState": "enabled"}, job),
    ):
        with pytest.raises(RuntimeError, match="RETENTION_DRAIN_UNVERIFIED"):
            stage._native_retention_drained(changed_timer, changed_job)



def test_native_retention_topology_allows_worker_to_finish_without_stopping_it():
    source, timer, job = _native_retention_fields()
    source["Job"] = ""
    for fields in (source, timer, job):
        for edge in stage._STOP_EDGES:
            fields.setdefault(edge, "")
    active = {**job, "ActiveState": "activating", "SubState": "start", "Job": "123"}
    stage._native_retention_topology(source, timer, active)
    with pytest.raises(RuntimeError, match="STOP_GRAPH"):
        stage._native_retention_topology(source, {**timer, "ConsistsOf": job["Id"]}, active)
    with pytest.raises(RuntimeError, match="STOP_GRAPH"):
        stage._native_retention_topology(source, timer, {**active, "PartOf": timer["Id"]})


def test_native_retention_drain_only_stops_timer(monkeypatch):
    source, timer, job = _native_retention_fields()
    active = {**job, "ActiveState": "activating", "SubState": "start", "Job": "123"}
    stopped = {**timer, "ActiveState": "inactive", "SubState": "dead"}
    monkeypatch.setattr(stage, "_native_retention_read", Mock(side_effect=[
        (source, timer, active), (source, stopped, active), (source, stopped, job),
    ]))
    monkeypatch.setattr(stage.time, "sleep", Mock())
    ctl = Mock()
    monkeypatch.setattr(host, "_ctl", ctl)
    record = Mock()
    stage._native_retention_drain(record, deadline=stage.time.monotonic() + 100)
    ctl.assert_called_once_with("stop", stage._NATIVE_RETENTION_TIMER)
    assert [c.args[0] for c in record.call_args_list] == [
        "NATIVE_RETENTION_TIMER_STOP_INTENT", "NATIVE_RETENTION_DRAINED",
    ]


def test_native_db_probe_selects_exact_terminal_publication_after_partial_retention(monkeypatch):
    import sys
    from types import SimpleNamespace

    original = ("ms-bybit-mainnet-public-v1", "1" * 32)
    old = (122, "a" * 40, "2026-12-07T14:00:18+00:00", "WATERMARKS_ONLY")

    class DB:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, params=()):
            if "current_user" in sql:
                rows = [("cripta", "cripta", "on")]
            elif "pg_locks" in sql:
                rows = [(1,)]
            elif "native_public_trade_source_sessions" in sql and "state='ACTIVE'" in sql:
                rows = []
            elif "native_public_trade_source_sessions" in sql:
                rows = [(original[1], "a" * 40, "GAP", "open", "last", "end")]
            elif "native_public_trade_source_cursors" in sql:
                rows = []
            elif "market_publications" in sql:
                assert params[:2] == original
                if "AND publication_id=%s" in sql:
                    assert params == (*original, 123)
                    rows = []  # exact terminal expired; an earlier pinned row remains
                else:
                    assert "ORDER BY as_of_second DESC LIMIT 1" in sql
                    rows = [old]
            else:
                assert "SET TRANSACTION" in sql
                rows = []
            return SimpleNamespace(fetchone=lambda: rows[0] if rows else None,
                                   fetchall=lambda: rows)

    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda *a, **k: DB()))
    import contextlib
    import io

    def run(exact_id):
        monkeypatch.setattr(sys, "argv", ["probe", original[1], exact_id])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(stage._NATIVE_DB_PROBE, {})
        return json.loads(out.getvalue())

    assert run("")["previous_publication"]["id"] == 122
    assert run("123")["previous_publication"] is None


def _native_request_fixture():
    row = {
        "schema_version": 6,
        "operation": "BIND_SEALED_DEPENDENCY_MARKET_SOURCE",
        "component": "MARKET_SOURCE",
        "dependency_digest": "4b621e9ba73488a49ffad35ef46d6a8d1655e617d1718f65899726ae51d20d21",
        "source_commit": "b41a00ebd84d1b9d46a8d35e8766c90600192992",
        "source_sha256": "9cc99744008912e1ab6ce6f9566570f6c89afca2864ad48f602ccb1f2af36de2",
        "source_manifest_sha256": (
            "01aab1b73d688928b9d9f2d6437857629e0e586178a7ee5b19f4750c8deddf47"
        ),
        "source_tree_sha256": "9413c5f51ebe313746f254f52a21535ccd3bf898398e9b7bff947965cfd62488",
        "source_entry_count": 2926,
        "prior_unit_sha256": "75b96168b88c88ac0a77f722005e76e25badd1d733c84d29f695be6befec5939",
    }
    return (json.dumps(row, indent=2) + "\n").encode()


def test_native_successor_source_archive_retains_abi_and_selected_unit(monkeypatch):
    from component_release_runtime import market_source_dependency_binding

    baseline, commit, digest = "a" * 40, "b" * 40, "c" * 64
    root = stage._COMPONENTS / "market_source" / "releases" / baseline
    dependency = stage._COMPONENTS / "dependencies" / digest
    legacy = (
        "[Service]\nUser=cripta\nGroup=cripta\n"
        "EnvironmentFile=/etc/cripta/release.env\n"
        f"Environment=PYTHONPATH={root}/src:{root}\n"
        f"WorkingDirectory={root}\n"
        f"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT={baseline} "
        f"{root}/.venv/bin/python {root}/{stage._NATIVE_ENTRY}\n"
        f"ReadOnlyPaths={root}\n"
    ).encode()
    old_unit = market_source_dependency_binding(legacy, baseline, digest)
    old_sources = {
        stage._NATIVE_ENTRY: b"old source", "src/bybit_workbench/__init__.py": b"",
        **dict.fromkeys(stage._NATIVE_SOURCE_ROOTS[2:], b"unchanged"),
    }
    new_sources = {**old_sources, stage._NATIVE_ENTRY: b"new source"}
    monkeypatch.setattr(stage, "_native_source_archive", lambda *a: new_sources)
    plan = {"baseline_commit": baseline, "source_commit": commit}
    files, unit = stage._native_successor_files(
        plan, b"mixed prior manifest", old_unit, dependency=dependency,
        git_bytes=lambda *a: b"", prior_sources=old_sources,
    )
    manifest = json.loads(files[stage._NATIVE_MANIFEST])
    assert manifest["changed_sources"] == [stage._NATIVE_ENTRY]
    assert manifest["prior_manifest_sha256"] == stage.dep.digest(b"mixed prior manifest")
    assert files["INSTALLED_COMMIT"] == (commit + "\n").encode()
    assert str(root).encode() not in unit and str(dependency).encode() in unit
    assert set(manifest["files"]) == set(files) - {stage._NATIVE_MANIFEST}
    new_sources[stage._NATIVE_SOURCE_ROOTS[2]] = b"changed dependency"
    with pytest.raises(RuntimeError, match="SUCCESSOR_NATIVE_DEPENDENCY_OR_UNIT_CHANGE"):
        stage._native_successor_files(
            plan, b"mixed prior manifest", old_unit, dependency=dependency,
            git_bytes=lambda *a: b"", prior_sources=old_sources,
        )


def test_private_sealed_successor_receipt_binds_both_pids_and_unit_hashes():
    baseline, commit, digest = "a" * 40, "b" * 40, "c" * 64
    dependency = stage._COMPONENTS / "dependencies" / digest
    prior = stage._private_sealed_bindings(baseline, dependency)
    candidate = stage._private_sealed_bindings(commit, dependency)
    units = stage._private_units()
    assert set(prior) == set(candidate) == set(units)
    assert all(commit.encode() in value and baseline.encode() not in value
               for value in candidate.values())
    assert b"--sub-account=" + stage._TRADING_SUB.encode() in candidate[units[1]]
    assert b"--sub-account=" not in candidate[units[0]]
    request = stage.dep.canonical({
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": "PRIVATE_RUNTIME", "baseline_commit": baseline, "source_commit": commit,
        "dependency_digest": digest, "prior_manifest_sha256": "d" * 64,
        "prior_unit_sha256": stage.dep.digest(stage._private_pair_bytes(prior)),
        "prior_binding_main": "e" * 40, "prior_binding_request_sha256": "f" * 64,
    })
    pids = {units[0]: 100, units[1]: 200}
    receipt = stage._successor_prepared_receipt(
        request, manifest=b"manifest", candidate_unit=stage._private_pair_bytes(candidate),
        prior_pid=100, prior_pids=pids,
    )
    assert json.loads(receipt)["prior_pids"] == pids
    selection = {"prepare_receipt_sha256": stage.dep.digest(receipt)}
    stage._verify_successor_prepared_receipt(
        selection, request, receipt, manifest=b"manifest",
        candidate_unit=stage._private_pair_bytes(candidate), prior_pid=100, prior_pids=pids,
    )
    reconciled = stage._successor_prepared_receipt(
        request, manifest=b"manifest", candidate_unit=stage._private_pair_bytes(candidate),
        prior_pid=100, prior_pids=pids, prior_manifest_sha256="1" * 64,
        allow_legacy_exit_preinitial=True,
    )
    reconciled_selection = {"prepare_receipt_sha256": stage.dep.digest(reconciled)}
    assert json.loads(reconciled)["prior_manifest_sha256"] == "1" * 64
    stage._verify_successor_prepared_receipt(
        reconciled_selection, request, reconciled, manifest=b"manifest",
        candidate_unit=stage._private_pair_bytes(candidate), prior_pid=100, prior_pids=pids,
        prior_manifest_sha256="1" * 64, allow_legacy_exit_preinitial=True,
    )
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_MANIFEST_SCOPE"):
        stage._successor_prepared_receipt(
            request, manifest=b"manifest", candidate_unit=stage._private_pair_bytes(candidate),
            prior_pid=100, prior_pids=pids, prior_manifest_sha256="1" * 64,
        )
    with pytest.raises(RuntimeError, match="SUCCESSOR_ACTIVATION_RECEIPT_DRIFT"):
        stage._verify_successor_prepared_receipt(
            selection, request, receipt, manifest=b"manifest",
            candidate_unit=stage._private_pair_bytes(candidate),
            prior_pid=100, prior_pids={**pids, units[1]: 201},
        )
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_PRIOR_PIDS"):
        stage._successor_prepared_receipt(
            request, manifest=b"manifest", candidate_unit=stage._private_pair_bytes(candidate),
            prior_pid=100, prior_pids={units[0]: 100},
        )


@pytest.mark.parametrize("case", [
    "fresh", "first_intent_running", "first_verified", "two_verified",
    "complete", "intent_unknown", "unrecorded", "identity_drift", "wrong_order",
    "wrong_direction", "duplicate", "foreign",
])
def test_private_member_start_ledger(case):
    members = (*stage._private_units(), stage._TRADING_ENTRY_OWNERS["ENTRY_SUB"].unit)
    current = dict.fromkeys(members)
    events, commands, records = [], [], []
    identities = {unit: {"pid": 100+i, "ticks": str(i)} for i, unit in enumerate(members)}

    def intent(unit, new=True):
        return {"phase": "PRIVATE_MEMBER_START_INTENT", "unit": unit, "candidate": new}

    def verified(unit):
        return {"phase": "PRIVATE_MEMBER_START_VERIFIED", "unit": unit,
                "candidate": True, "identity": identities[unit]}

    if case in ("first_intent_running", "intent_unknown"):
        events.append(intent(members[0]))
        if case == "first_intent_running":
            current[members[0]] = identities[members[0]]
    if case in ("first_verified", "two_verified", "complete", "identity_drift", "duplicate"):
        count = {"two_verified": 2, "complete": 3}.get(case, 1)
        for unit in members[:count]:
            events.extend((intent(unit), verified(unit)))
            current[unit] = identities[unit]
        if case == "identity_drift":
            current[members[0]] = {"pid": 999}
        if case == "duplicate":
            events.append(intent(members[0]))
    if case == "unrecorded":
        current[members[-1]] = identities[members[-1]]
    if case == "wrong_order":
        events.append(intent(members[1]))
    if case == "wrong_direction":
        events.append(intent(members[0], False))
    if case == "foreign":
        events.append(intent("foreign.service"))

    def start(unit):
        assert current[unit] is None
        commands.append(unit)
        current[unit] = identities[unit]

    def run():
        stage._private_start_members(
            events, new=True, members=members, observe=current.get, guard=lambda: None,
            start=start, record=lambda phase, **fields: records.append((phase, fields)),
        )

    if case in ("intent_unknown", "unrecorded", "identity_drift", "wrong_order",
                "wrong_direction", "duplicate", "foreign"):
        with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_MEMBER_"):
            run()
        assert commands == records == []
    else:
        run()
        skip = {"fresh": 0, "first_intent_running": 1, "first_verified": 1,
                "two_verified": 2, "complete": 3}[case]
        assert commands == list(members[skip:])
        assert current == identities


@pytest.mark.parametrize("new,phase,selected,stale,blocked", [
    (True, "STOP_INTENT", 0, True, False),
    (True, "BINDING_INTENT", 1, True, False),
    (True, "BINDING_INTENT", 2, True, False),
    (True, "RELOAD_INTENT", 2, False, False),
    (False, "STOP_INTENT", 1, True, False),
    (False, "BINDING_INTENT", 2, True, False),
    (False, "RELOAD_INTENT", 2, False, False),
    (True, "STOP_INTENT", 1, True, True),
    (True, "RELOAD_INTENT", 1, True, True),
])
def test_private_continue_stopped_never_repeats_completed_operations(
    new, phase, selected, stale, blocked,
):
    units = stage._private_units()
    chosen, other = dict.fromkeys(units, b"selected"), dict.fromkeys(units, b"other")
    current = {u: chosen[u] if i < selected else other[u] for i, u in enumerate(units)}
    commands, records = [], []
    prefix = "DEPLOY_" if new else "ROLLBACK_"

    def switch():
        commands.append("binding")
        current.update(chosen)

    def reload():
        nonlocal stale
        commands.append("reload")
        stale = False

    def manager():
        assert not stale and current == chosen

    def run():
        stage._private_continue_stopped(
            phase=prefix + phase, new=new, stopped=lambda: None, guard=lambda: None,
            read_bindings=current.copy, chosen=chosen, other=other, switch=switch,
            reload_needed=lambda: stale, reload=reload, verify_manager=manager,
            record=lambda p: records.append(p),
        )

    if blocked:
        with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_"):
            run()
        assert commands == records == []
    else:
        run()
        assert "stop" not in commands
        assert records[-1] == prefix + "START_INTENT"
        assert commands.count("binding") == int(selected < 2)
        assert commands.count("reload") == int(phase != "RELOAD_INTENT")


def test_private_continue_stopped_rejects_partial_stop():
    units = stage._private_units()
    commands = []

    def stopped():
        raise RuntimeError("SUCCESSOR_PRIVATE_STOP_UNKNOWN")

    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_STOP_UNKNOWN"):
        stage._private_continue_stopped(
            phase="DEPLOY_STOP_INTENT", new=True, stopped=stopped, guard=lambda: None,
            read_bindings=lambda: dict.fromkeys(units, b"old"),
            chosen=dict.fromkeys(units, b"new"), other=dict.fromkeys(units, b"old"),
            switch=lambda: commands.append("binding"), reload_needed=lambda: True,
            reload=lambda: commands.append("reload"), verify_manager=lambda: None,
            record=lambda p: commands.append(p),
        )
    assert commands == []


def test_private_manager_command_requires_exact_effective_argv_and_cwd():
    raw = (
        b"[Service]\nWorkingDirectory=/sealed\nExecStart=\n"
        b"ExecStart=/bin/python -B /sealed/main.py\n"
    )
    fields = {"WorkingDirectory": "/sealed",
              "ExecStart": "{ path=/bin/python ; argv[]=/bin/python -B /sealed/main.py ; }"}
    assert stage._private_manager_command(raw, fields)
    assert not stage._private_manager_command(raw, {**fields, "WorkingDirectory": "/other"})
    assert not stage._private_manager_command(raw, {**fields, "ExecStart": "wrong"})


@pytest.mark.parametrize("marker_state,events_suffix,new,expected", [
    ("old", [], True, (False, False)),
    ("old", ["intent"], True, (True, False)),
    ("new", ["intent"], True, (True, False)),
    ("new", ["intent", "verified"], True, (True, True)),
    ("old", [], False, (False, False)),
    ("new", [], True, None),
    ("old", ["verified"], True, None),
    ("old", ["intent", "verified"], True, None),
    ("new", ["intent", "verified"], False, None),
    ("new", ["intent", "intent"], True, None),
])
def test_private_resume_marker_is_exact_and_not_replayed(
    marker_state, events_suffix, new, expected,
):
    baseline, commit = "a" * 40, "b" * 40
    rows = {"intent": {"phase": "PRIVATE_MARKER_SWITCH_INTENT",
                        "previous": baseline, "installed": commit},
            "verified": {"phase": "PRIVATE_MARKER_SWITCH_VERIFIED", "installed": commit}}
    events = [{"phase": "PRIVATE_DEPENDENCY_STABILITY_PROVEN"}]
    events.extend(rows[key] for key in events_suffix)
    marker = baseline if marker_state == "old" else commit

    def check():
        return stage._private_resume_marker(
            events, baseline=baseline, commit=commit, marker=marker, new=new,
        )

    if expected is None:
        with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_"):
            check()
    else:
        assert check() == expected


@pytest.mark.parametrize("scenario", ["start", "marker_intent", "marker_written",
                                      "marker_verified", "rollback", "binding_drift"])
def test_private_pair_resume_reconciles_marker_without_service_actions(
    tmp_path, monkeypatch, scenario,
):
    from component_release_runtime import SystemdComponentBindings

    units = stage._private_units()
    dependent = stage._TRADING_ENTRY_OWNERS["ENTRY_SUB"].unit
    baseline, commit = "a" * 40, "b" * 40
    old, root = tmp_path / baseline, tmp_path / commit
    dependency = tmp_path / ("d" * 64)
    marker, journal = tmp_path / "marker", tmp_path / "journal"
    timing = Mock()
    timing.receipt.return_value = {"profile": "fixed"}
    accounts = ((stage._TRADING_MAIN, "main"), (stage._TRADING_SUB, "sub"))
    proof = {"accounts": [list(row) for row in accounts], "timing": timing.receipt(),
             "neighbors": {"neighbor": {"pid": 10}}, "dependent_identity": "same"}
    previous = dict.fromkeys(units, b"prior")
    candidate = dict.fromkeys(units, b"candidate")
    rollback = scenario == "rollback"
    bindings = previous.copy() if rollback else candidate.copy()
    if scenario == "binding_drift":
        bindings[units[1]] = b"prior"
    marker.write_text((commit if scenario in ("marker_written", "marker_verified")
                       else baseline) + "\n")
    marker.chmod(0o440)
    history = [{"phase": phase} for phase in (
        "ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT",
        "DEPLOY_BINDING_INTENT", "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT",
    )]
    if rollback:
        history.extend({"phase": phase} for phase in (
            "COMPONENT_FAILURE_CAUSE:FAIL", "COMPONENT_FAILURE_RECONCILED",
            "ROLLBACK_STOP_INTENT", "ROLLBACK_BINDING_INTENT",
            "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT",
        ))
    if scenario.startswith("marker_"):
        history.extend({"phase": phase} for phase in (
            "DEPLOY_IDENTITY_VERIFIED", "DEPLOY_SCOPE_VERIFIED",
            "COMPONENT_RUNTIME_ACCEPTANCE_PENDING", "PRIVATE_DEPENDENCY_STABILITY_PROVEN",
        ))
        history.append({"phase": "PRIVATE_MARKER_SWITCH_INTENT",
                        "previous": baseline, "installed": commit})
        if scenario == "marker_verified":
            history.append({"phase": "PRIVATE_MARKER_SWITCH_VERIFIED", "installed": commit})
    records, writes = [], []

    def ctl(*args):
        assert args == ("list-jobs", "--no-legend", "--plain")
        return ""

    def advance(path, prior, selected, gid):
        assert path == marker and marker.read_text() == prior + "\n" and prior == baseline
        writes.append(selected)
        marker.chmod(0o640)
        marker.write_text(selected + "\n")
        marker.chmod(0o440)

    def loaded(unit, selected, selected_commit, bundle, *, candidate):
        assert selected == (old if rollback else root) and candidate is True
        assert selected_commit == selected.name and bundle == dependency
        return {"pid": 100 + units.index(unit), "restarts": "0"}

    def stability(**kwargs):
        assert kwargs["accounts"] == accounts
        return {"processes": kwargs["verify"](), "seconds": 1}

    monkeypatch.setattr(host, "_ctl", ctl)
    monkeypatch.setattr(host, "_protected", lambda path: path.stat())
    monkeypatch.setattr(host, "_neighbor_unit", lambda u: {"pid": 10})
    monkeypatch.setattr(host, "_unit", lambda u: {
        "ActiveState": "active", "SubState": "running", "MainPID": "200", "NRestarts": "0",
    })
    monkeypatch.setattr(host, "_record", lambda path, phase, **kw: records.append(phase))
    monkeypatch.setattr(host, "_advance_component_marker", advance)
    monkeypatch.setattr(stage, "_next_monitor_neighbors", lambda owner: ("neighbor", *units))
    monkeypatch.setattr(stage, "_private_dependency_loaded", loaded)
    monkeypatch.setattr(stage, "_private_dependency_scope_check", lambda *a: None)
    monkeypatch.setattr(stage, "_private_dependency_stability", stability)
    monkeypatch.setattr(SystemdComponentBindings, "_path", staticmethod(Path))
    monkeypatch.setattr(SystemdComponentBindings, "_read",
                        staticmethod(lambda path: bindings[path.name]))

    def run():
        return stage._resume_private_successor(
            events=history, proof=proof, prior_root=old, root=root,
            dependency=dependency, previous=previous, candidate=candidate,
            prepared_pids={units[0]: 1, units[1]: 2}, marker=marker, timing=timing,
            dependent=dependent, dependent_identity=lambda unit: "same",
            current_health=lambda scope: {}, verify_checkpoint=lambda: None,
            journal=journal, gid=marker.stat().st_gid,
        )

    if scenario == "binding_drift":
        with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_RESUME_BINDING"):
            run()
        assert records == writes == []
        return
    assert run() == ("COMPONENT_GENERATION_ROLLED_BACK" if rollback
                     else "COMPONENT_RUNTIME_ACCEPTED")
    assert records[-1] == ("COMPONENT_ROLLBACK_VERIFIED" if rollback
                           else "COMPONENT_RUNTIME_ACCEPTED")
    assert writes == ([commit] if scenario in ("start", "marker_intent") else [])
    assert records.count("PRIVATE_MARKER_SWITCH_INTENT") == int(scenario == "start")
    assert marker.read_text() == (baseline if rollback else commit) + "\n"


def test_native_resume_requires_exact_terminal_epoch_and_start():
    row = _native_sample_row()
    baseline, commit = "a" * 40, "b" * 40
    now = stage._native_time("2026-12-07T14:00:21+00:00")
    terminal = stage._native_sample(row, commit=baseline, now=now)
    events = [
        {"phase": "ADMISSION"}, {"phase": "COMPONENT_PREPARED"},
        {"phase": "DEPLOY_STOP_INTENT"}, {"phase": "NATIVE_RETENTION_TIMER_STOP_INTENT"},
        {"phase": "NATIVE_RETENTION_DRAINED"},
        {"phase": "NATIVE_EPOCH_STOP_INTENT", "epoch": terminal},
        {"phase": "NATIVE_TERMINAL_GAP_PROVEN", "epoch": terminal,
         "ended": "2026-12-07T14:00:21+00:00"},
        {"phase": "DEPLOY_BINDING_INTENT"}, {"phase": "DEPLOY_RELOAD_INTENT"},
        {"phase": "DEPLOY_START_INTENT"},
    ]
    direction, gap, ended, prior, first = stage._native_resume_epoch(
        events, baseline=baseline, commit=commit,
    )
    assert direction and gap == terminal and prior == baseline and first is None
    assert ended == events[6]["ended"]
    for invalid in (events[:-1], events[:6] + events[7:],
                    events + [{"phase": "UNKNOWN_MUTATION"}]):
        with pytest.raises(RuntimeError, match="RESUME"):
            stage._native_resume_epoch(invalid, baseline=baseline, commit=commit)


def test_native_retry_requires_exact_rolled_back_request_and_backup(tmp_path, monkeypatch):
    prior_raw = _native_request_fixture()
    key = stage.dep.digest(prior_raw)
    old_main = "0648c230995b5c32b0f9a3bdedad1896db520895"
    plan = {**stage.parse_binding_request(prior_raw),
            "retry_of": key, "retry_reviewed_main": old_main}
    assert stage.parse_binding_request(json.dumps(plan).encode()) == plan
    for patch in ({"retry_of": "../escape"}, {"retry_reviewed_main": "bad"}):
        with pytest.raises(RuntimeError, match="BIND_NATIVE_RETRY_IDENTITY"):
            stage.parse_binding_request(json.dumps({**plan, **patch}).encode())
    backup = tmp_path / ("dependency-bind-" + key)
    backup.mkdir()
    manifest = b"manifest"
    (backup / "manifest.json").write_bytes(manifest)
    (backup / "prior.service").write_bytes(b"prior")
    (backup / "candidate.service").write_bytes(b"candidate")
    journal = tmp_path / ("dependency-bind-" + key + ".jsonl")
    admission = {"phase": "ADMISSION", "request_sha256": key, "reviewed_main": old_main,
                 "manifest_sha256": stage.dep.digest(manifest)}
    monkeypatch.setattr(host, "_protected", Mock())
    git = Mock(return_value=prior_raw)

    def write(phase):
        journal.write_bytes(stage.dep.canonical(admission) + b"\n" +
                            stage.dep.canonical({"phase": phase}) + b"\n")

    def check(row):
        return stage._native_retry_checkpoint(
            row, reviewed_main="e" * 40, git_bytes=git, state_root=tmp_path,
            backup_root=tmp_path, prior=b"prior", candidate=b"candidate",
        )

    write("COMPONENT_RUNTIME_ACCEPTANCE_PENDING")
    with pytest.raises(RuntimeError, match="BIND_NATIVE_RETRY_ROLLBACK"):
        check(plan)
    write("COMPONENT_ROLLBACK_VERIFIED")
    assert check(plan) == stage.dep.digest(journal.read_bytes())
    with pytest.raises(RuntimeError, match="BIND_NATIVE_RETRY_SCOPE"):
        check({**plan, "source_sha256": "f" * 64})
    (backup / "manifest.json").write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="BIND_NATIVE_RETRY_BACKUP"):
        check(plan)


def test_native_request_uses_locked_permanent_controller(tmp_path, monkeypatch):
    prior_raw = _native_request_fixture()
    raw = json.dumps({
        **stage.parse_binding_request(prior_raw),
        "retry_of": stage.dep.digest(prior_raw),
        "retry_reviewed_main": "0648c230995b5c32b0f9a3bdedad1896db520895",
    }).encode()
    plan = stage.parse_binding_request(raw)
    assert plan["component"] == "MARKET_SOURCE"
    assert plan["source_commit"] == "b41a00ebd84d1b9d46a8d35e8766c90600192992"
    assert plan["source_entry_count"] == 2926
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", Mock())
    lock = tmp_path / "lock"
    lock.touch()
    dependency = tmp_path / plan["dependency_digest"]
    monkeypatch.setattr(stage, "_verify_binding_dependency", Mock(return_value=dependency))
    bound = Mock(return_value="COMPONENT_RUNTIME_ACCEPTED")
    monkeypatch.setattr(stage, "_bind_native_dependency_locked", bound)
    assert stage.bind_dependency(
        raw, reviewed_main="e" * 40, git_bytes=Mock(return_value=raw),
        source_check=Mock(), state_root=tmp_path, backup_root=tmp_path, lock_path=lock,
    ) == "COMPONENT_RUNTIME_ACCEPTED"
    assert bound.call_count == 1
    assert bound.call_args.kwargs["dependency"] == dependency
    other = dict(schema_version=6, operation="BIND_SEALED_DEPENDENCY",
                 component="BYBIT_LATENCY", source_commit="a"*40,
                 source_sha256="b"*64, dependency_digest=plan["dependency_digest"])
    with pytest.raises(RuntimeError, match="NATIVE_INDEPENDENT_SCOPE"):
        stage._binding_members(json.dumps({
            "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY_BATCH",
            "members": [raw.decode(), json.dumps(other)],
        }).encode())



def test_native_predecessor_uses_exact_distro_packages_candidate_remains_sealed(
    tmp_path, monkeypatch,
):
    root = tmp_path / "old"
    dependency = tmp_path / "dependency"
    (root / ".venv").mkdir(parents=True)
    cfg = root / ".venv/pyvenv.cfg"
    cfg.write_text("home = /usr/bin\ninclude-system-site-packages = true\n")
    monkeypatch.setattr(stage.dep, "_file_digest", lambda path: "a" * 64)
    row = json.dumps({"python": [3, 12, 3], "pq": 160015,
                      "psycopg": "3.1.17", "websocket": "1.7.0"})
    run = Mock(return_value=subprocess.CompletedProcess([], 0, row, ""))
    monkeypatch.setattr(stage.subprocess, "run", run)
    stage._native_import_parity(root, dependency, "a" * 40)
    old, new = [call.args[0] for call in run.call_args_list]
    sealed = dependency / "usr/lib/python3.12/site-packages"
    assert old[-1] == "/usr/lib/python3/dist-packages"
    assert new[-1] == str(sealed)
    assert str(root / ".venv/bin/python") in old
    assert str(dependency / stage.dep._LAUNCHER) in new
    assert "-S" not in old and "-P" not in old
    assert "-S" in new and "-P" in new
    assert "PYTHONPATH=" + str(root / "src") + ":" + str(root) in old
    assert "PYTHONPATH=" + str(root / "src") + ":" + str(root) + ":" + str(sealed) in new
    for argv in (old, new):
        assert "--property=PrivateNetwork=yes" in argv
        assert "--property=ProtectSystem=strict" in argv
        assert "--property=User=cripta" in argv
    cfg.write_text("include-system-site-packages = false\n")
    run.reset_mock()
    with pytest.raises(RuntimeError, match="BIND_NATIVE_PRIOR_VENV_MODE"):
        stage._native_import_parity(root, dependency, "a" * 40)
    run.assert_not_called()
    cfg.write_text("include-system-site-packages = true\n")
    run.side_effect = [
        subprocess.CompletedProcess([], 0, row, ""),
        subprocess.CompletedProcess([], 1, "", "not an accepted candidate"),
    ]
    with pytest.raises(RuntimeError, match="BIND_NATIVE_IMPORT_CANDIDATE"):
        stage._native_import_parity(root, dependency, "a" * 40)
    run.side_effect = None
    run.return_value = subprocess.CompletedProcess([], 1, "", "prior import rejected")
    with pytest.raises(RuntimeError, match="BIND_NATIVE_IMPORT_PRIOR"):
        stage._native_import_parity(root, dependency, "a" * 40)


def test_native_import_origin_is_exact_not_any_system_path(tmp_path, monkeypatch):
    import socket
    from types import ModuleType

    root = tmp_path / "root"
    site = tmp_path / "site"
    psycopg = ModuleType("psycopg")
    psycopg.__file__ = str(site / "psycopg/__init__.py")
    psycopg.Connection = type("FakeConnection", (), {})
    websocket = ModuleType("websocket")
    websocket.__file__ = str(site / "websocket/__init__.py")
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)
    monkeypatch.setitem(sys.modules, "websocket", websocket)
    # The child script normally runs in its own interpreter; restore patches
    # after executing just its origin assertions in this test process.
    monkeypatch.setattr(socket.socket, "connect", socket.socket.connect)
    monkeypatch.setattr(socket, "create_connection", socket.create_connection)
    monkeypatch.setattr(sys, "argv", ["probe", str(root), str(site)])
    prefix = stage._NATIVE_IMPORT.split("m=runpy.run_path(", 1)[0]
    exec(prefix, {})
    psycopg.__file__ = str(site / "foreign/psycopg/__init__.py")
    with pytest.raises(AssertionError):
        exec(prefix, {})


def test_sealed_successor_derives_exact_prior_and_candidate_closure():
    owner = stage._NEXT_OWNERS["RUNTIME_RECOVERY_SUPERVISOR"]
    repo = Path(__file__).resolve().parents[1]
    baseline, commit, main = "a" * 40, "b" * 40, "c" * 40
    dependency = stage._COMPONENTS / "dependencies" / ("d" * 64)
    old_root = stage._COMPONENTS / owner.root_name / "releases" / baseline
    template = (repo / owner.prior_fixture).read_bytes()
    old_unit = stage.owner_binding(owner, template, old_root, dependency)
    prior = {name: (repo / name).read_bytes()
             for name in (owner.entry, *owner.local_sources)}
    target = dict(prior)
    target[owner.entry] += b"\n# successor\n"
    for name in stage._SUCCESSOR_ADDITIONAL_SOURCES[owner.component]:
        target[name] = (repo / name).read_bytes()
    manifest = stage.dep.canonical({
        "schema": 1, "component": owner.component, "source_commit": baseline,
        "entrypoint": str(old_root / owner.entry), "dependency_digest": dependency.name,
        "source_sha256": stage.dep.digest(prior[owner.entry]),
        "unit_sha256": stage.dep.digest(old_unit),
        "prior_unit_sha256": stage.dep.digest(template),
        "local_sources": {name: stage.dep.digest(prior[name])
                          for name in owner.local_sources},
    })
    request = {
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": owner.component, "source_commit": commit, "baseline_commit": baseline,
        "dependency_digest": dependency.name,
        "prior_manifest_sha256": stage.dep.digest(manifest),
        "prior_unit_sha256": stage.dep.digest(old_unit),
    }

    def git(*args):
        if args[0] == "merge-base":
            assert args[1:] in (("--is-ancestor", baseline, commit),
                                ("--is-ancestor", commit, main))
            return b""
        ref, name = args[1].split(":", 1)
        if name == owner.prior_fixture:
            return template
        return (prior if ref == baseline else target)[name]

    def plan(value, old=manifest, unit=old_unit):
        return stage.sealed_successor_plan(
            stage.dep.canonical(value), reviewed_main=main, git_bytes=git,
            prior_manifest=old, prior_unit=unit, dependency=dependency,
        )

    candidate_owner, root, files, unit = plan(request)
    assert len(candidate_owner.local_sources) == 131
    assert root == old_root.parent / commit
    assert set(files) == set(target) | {"COMPONENT_MANIFEST.json"}
    assert unit != old_unit and str(old_root).encode() not in unit
    assert b"CRIPTA_RUNTIME_RECOVERY_MODE=SUB_WS_TECHNICAL" in unit
    assert str(dependency).encode() in unit
    candidate = json.loads(files["COMPONENT_MANIFEST.json"])
    assert candidate["baseline_commit"] == baseline
    assert candidate["rollback"] == "SEALED_PREDECESSOR"
    assert set(candidate["changed_sources"]) == {
        owner.entry, *stage._SUCCESSOR_ADDITIONAL_SOURCES[owner.component],
    }
    for bad in ({"component": "EXIT"}, {"source_commit": baseline},
                {"prior_unit_sha256": "e" * 64}, {"path": "/etc/shadow"}):
        with pytest.raises(RuntimeError, match="SUCCESSOR"):
            plan({**request, **bad})
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_MANIFEST"):
        plan(request, old=manifest + b" ")
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_MANIFEST"):
        plan(request, unit=old_unit + b" ")
    prior[owner.local_sources[0]] += b"\n# drift"
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_SOURCE"):
        plan(request)



def test_registered_scope_owns_exact_23_packages_and_24_processes(monkeypatch):
    from dataclasses import replace

    scope = stage.registered_component_scope()
    assert len(scope) == 23
    assert sum(len(units) for _, units in scope.values()) == 24
    assert set(scope) == set(stage._OWNERS) | {
        "MARKET_SOURCE", "ENTRY_OBSERVER", "EXIT", "GATEWAY", "PRIVATE_RUNTIME",
    }
    assert scope["PRIVATE_RUNTIME"][1] == (
        "cripta-private-runtime.service",
        "cripta-private-runtime@" + stage._TRADING_SUB + ".service",
    )
    owner = stage._OWNERS["HEALTH_MONITOR"]
    with pytest.raises(RuntimeError, match="BIND_NEXT_NEIGHBOR_OWNER"):
        stage._next_monitor_neighbors(replace(owner, root_name="foreign"))
    monkeypatch.setitem(stage._OWNERS, "HEALTH_MONITOR",
                        replace(owner, unit=stage._OWNERS["BYBIT_LATENCY"].unit))
    with pytest.raises(RuntimeError, match="REGISTERED_OWNER_SCOPE"):
        stage.registered_component_scope()


@pytest.mark.parametrize("component", sorted(
    set(stage._OWNERS) - stage._TRADING_ENTRY_OWNERS.keys() - stage._RESEARCH_OWNERS
))
def test_common_ordinary_successor_supports_first_and_repeated_closure(component):
    owner = stage._OWNERS[component]
    repo = Path(__file__).resolve().parents[1]
    baseline, first, second, main = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
    dependency = stage._COMPONENTS / "dependencies" / ("e" * 64)
    old_root = stage._COMPONENTS / owner.root_name / "releases" / baseline
    template = (repo / owner.prior_fixture).read_bytes()
    unit = stage.owner_binding(owner, template, old_root, dependency)
    prior = {name: name.encode("ascii") for name in (owner.entry, *owner.local_sources)}
    target = {**prior, owner.entry: b"first candidate"}
    for name in stage._SUCCESSOR_ADDITIONAL_SOURCES.get(component, ()):
        target[name] = name.encode("ascii")
    again = {**target, owner.entry: b"second candidate"}
    trees = {baseline: prior, first: target, second: again}
    manifest = stage.dep.canonical({
        "schema": 1, "component": component, "source_commit": baseline,
        "entrypoint": str(old_root / owner.script_name), "dependency_digest": dependency.name,
        "source_sha256": stage.dep.digest(prior[owner.entry]),
        "unit_sha256": stage.dep.digest(unit),
        "prior_unit_sha256": stage.dep.digest(template), "rollback": "CURRENT_SYSTEM_RESTART",
        **({"local_sources": {name: stage.dep.digest(prior[name])
                              for name in owner.local_sources}} if owner.local_sources else {}),
    })

    def git(*args):
        if args[0] == "merge-base":
            assert args[1] == "--is-ancestor"
            return b""
        ref, name = args[1].split(":", 1)
        if name == owner.prior_fixture:
            # Installed source may predate the management fixture entirely.
            assert ref == main
            return template
        return trees[ref][name]

    def plan(old_commit, new_commit, old_manifest, old_unit, **changes):
        return stage._ordinary_successor_source_plan(
            {
                "component": component, "baseline_commit": old_commit,
                "source_commit": new_commit, "dependency_digest": dependency.name,
                "prior_manifest_sha256": stage.dep.digest(old_manifest),
                "prior_unit_sha256": stage.dep.digest(old_unit), **changes,
            },
            reviewed_main=main, git_bytes=git, prior_manifest=old_manifest,
            prior_unit=old_unit, dependency=dependency,
        )

    def predecessor(old_commit, new_commit, old_manifest, old_unit):
        return stage._ordinary_successor_predecessor(
            {
                "component": component, "baseline_commit": old_commit,
                "source_commit": new_commit, "dependency_digest": dependency.name,
                "prior_manifest_sha256": stage.dep.digest(old_manifest),
                "prior_unit_sha256": stage.dep.digest(old_unit),
            },
            reviewed_main=main, git_bytes=git, prior_manifest=old_manifest,
            dependency=dependency,
        )

    prior_owner, prior_root, prior_files, prior_unit = predecessor(
        baseline, first, manifest, unit,
    )
    assert prior_owner == owner and prior_root == old_root and prior_unit == unit
    assert set(prior_files) == {owner.script_name, *owner.local_sources, "COMPONENT_MANIFEST.json"}
    assert prior_files[owner.script_name] == prior[owner.entry]
    if not owner.nested_entry:
        assert owner.entry not in prior_files

    selected, root, files, candidate = plan(baseline, first, manifest, unit)
    assert root == old_root.parent / first
    assert set(files) == {owner.script_name, *selected.local_sources, "COMPONENT_MANIFEST.json"}
    assert files[owner.script_name] == target[owner.entry]
    assert str(old_root).encode() not in candidate
    new_manifest = files["COMPONENT_MANIFEST.json"]
    assert json.loads(new_manifest)["source_commit"] == first
    repeated_owner, repeated_root, repeated_files, repeated_unit = predecessor(
        first, second, new_manifest, candidate,
    )
    assert repeated_owner == selected and repeated_root == root
    assert repeated_files == files and repeated_unit == candidate
    _, newer_root, newer_files, newer_unit = plan(first, second, new_manifest, candidate)
    assert newer_root == old_root.parent / second
    assert newer_files[owner.script_name] == again[owner.entry]
    assert str(root).encode() not in newer_unit
    assert json.loads(newer_files["COMPONENT_MANIFEST.json"])["changed_sources"] == [owner.entry]
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_MANIFEST"):
        plan(first, second, new_manifest, candidate + b" ")
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_MANIFEST"):
        plan(baseline, first, manifest, unit, component="ENTRY_MAIN")
    trees[second] = target
    with pytest.raises(RuntimeError, match="SUCCESSOR_NO_EXECUTABLE_DELTA"):
        plan(first, second, new_manifest, candidate)


@pytest.mark.parametrize("component", ["ENTRY_MAIN", "ENTRY_SUB"])
@pytest.mark.parametrize("directed", [False, True])
def test_entry_successor_uses_full_independent_archive_and_commit_marker(component, directed):
    import io
    import tarfile

    owner = stage._TRADING_ENTRY_OWNERS[component]
    repo = Path(__file__).resolve().parents[1]
    baseline, first, second, main = "a" * 40, "b" * 40, "c" * 40, "d" * 40
    dependency = stage._COMPONENTS / "dependencies" / ("e" * 64)
    old_root = stage._COMPONENTS / owner.root_name / "releases" / baseline
    template = (repo / owner.prior_fixture).read_bytes()
    prior = {"src/bybit_workbench/__init__.py": b"",
             "src/bybit_workbench/old.py": b"old"}
    target = {"src/bybit_workbench/__init__.py": b"",
              "src/bybit_workbench/new.py": b"new"}
    if directed:
        target[stage._ENTRY_READER_SOURCE] = stage._ENTRY_READER_DELIVERY + b"\n"
    again = {**target, "src/bybit_workbench/new.py": b"newer"}
    trees = {baseline: prior, first: target, second: again}

    def git(*args):
        if args[0] == "merge-base":
            return b""
        if args[0] == "archive":
            assert args[1] == "--format=tar" and args[3:] == ("--", "src")
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                for name, data in trees[args[2]].items():
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            return buf.getvalue()
        ref, name = args[1].split(":", 1)
        if name == owner.prior_fixture:
            assert ref == main
            return template
        assert name == owner.entry and ref in trees
        return b"entry script"

    prior_unit = stage.owner_binding(owner, template, old_root, dependency)
    manifest = stage.dep.canonical({
        "schema": 1, "component": component, "source_commit": baseline,
        "entrypoint": str(old_root / owner.script_name), "dependency_digest": dependency.name,
        "source_sha256": stage.dep.digest(b"entry script"),
        "unit_sha256": stage.dep.digest(prior_unit),
        "prior_unit_sha256": stage.dep.digest(template),
        "rollback": "CURRENT_SYSTEM_RESTART",
        "local_sources": {name: stage.dep.digest(data) for name, data in prior.items()},
    })

    def plan(old, new, previous, unit):
        request = stage.dep.canonical({
            "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR", "component": component,
            "baseline_commit": old, "source_commit": new, "dependency_digest": dependency.name,
            "prior_manifest_sha256": stage.dep.digest(previous),
            "prior_unit_sha256": stage.dep.digest(unit),
            "prior_binding_main": main, "prior_binding_request_sha256": "f" * 64,
        })
        return stage.sealed_successor_plan(
            request, reviewed_main=main, git_bytes=git,
            prior_manifest=previous, prior_unit=unit, dependency=dependency,
        )

    selected, root, files, unit = plan(baseline, first, manifest, prior_unit)
    assert selected.local_sources == tuple(sorted(target))
    assert root == old_root.parent / first
    assert set(files) == {*target, owner.entry, "COMPONENT_MANIFEST.json", "INSTALLED_COMMIT"}
    assert files["INSTALLED_COMMIT"] == (first + "\n").encode()
    changed = ["src/bybit_workbench/new.py", "src/bybit_workbench/old.py"]
    if directed:
        changed.append(stage._ENTRY_READER_SOURCE)
    assert json.loads(files["COMPONENT_MANIFEST.json"])["changed_sources"] == sorted(changed)
    assert selected.entry_reader_delivery is directed
    assert (b"LoadCredentialEncrypted=" in unit) is directed
    assert b"CRIPTA_RELEASE_COMMIT=" + first.encode() in unit
    assert (b"BindsTo=cripta-private-runtime@%i.service" in unit) == (component == "ENTRY_SUB")
    _, new_root, new_files, new_unit = plan(first, second, files["COMPONENT_MANIFEST.json"], unit)
    assert new_root == old_root.parent / second
    assert new_files["INSTALLED_COMMIT"] == (second + "\n").encode()
    assert b"CRIPTA_RELEASE_COMMIT=" + second.encode() in new_unit
    assert (b"LoadCredentialEncrypted=" in new_unit) is directed
    if directed:
        trees[second] = {k: v for k, v in again.items() if k != stage._ENTRY_READER_SOURCE}
        with pytest.raises(RuntimeError, match="SUCCESSOR_ENTRY_READER_DELIVERY_REMOVED"):
            plan(first, second, files["COMPONENT_MANIFEST.json"], unit)
        trees[second] = again
    trees[first] = {**target, "src/bybit_workbench/foreign.py": b"unexpected"}
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIOR_MANIFEST"):
        plan(first, second, files["COMPONENT_MANIFEST.json"], unit)


def test_recovery_successor_imports_only_reviewed_closure(tmp_path):
    owner = stage._NEXT_OWNERS["RUNTIME_RECOVERY_SUPERVISOR"]
    from dataclasses import replace

    successor = stage._successor_owner(owner)
    with pytest.raises(RuntimeError, match="BIND_NEXT_OWNER_SCOPE"):
        stage._next_import_code(replace(successor, local_sources=(*successor.local_sources,
                                                                 "src/foreign.py")))
    repo = Path(__file__).resolve().parents[1]
    for name in (successor.entry, *successor.local_sources):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((repo / name).read_bytes())
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        (str(tmp_path / "operations/monitoring"), str(tmp_path / "src"))
    )
    result = subprocess.run(
        [sys.executable, "-B", "-P", "-c", stage._next_import_code(successor),
         str(tmp_path / successor.entry), str(tmp_path / "src")],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "BIND_IMPORT_PASS"


def test_ws_schema_successor_preserves_every_other_statement():
    repo = Path(__file__).resolve().parents[1]
    new = (repo / stage._WS_SQL_PATH).read_text(encoding="utf-8")
    old = new.replace(stage._WS_SQL_GRANT, "", 1).replace(
        stage._WS_SQL_NEW_TTL, stage._WS_SQL_OLD_TTL, 1,
    )
    up, down = stage.ws_recovery_schema_successor(old.encode(), new.encode())
    assert b"CREATE OR REPLACE TRIGGER" not in up + down
    assert b"CREATE TABLE" not in up + down
    assert b"REVOKE SELECT (" in down and b"GRANT SELECT (" in up
    assert b"WS_SCHEMA_MIGRATION_FUNCTION_DRIFT" in up + down
    assert b"WS_SCHEMA_MIGRATION_ACL_DRIFT" in up + down
    assert b"WS_SCHEMA_MIGRATION_ACTOR" in up + down
    assert b"interval '15 seconds'" in up and b"interval '15 seconds'" in down
    for bad in (new.replace("interval '15 seconds'", "interval '60 seconds'", 1),
                new.replace("TO cripta_account_entry_safety_recovery;", "TO cripta;", 1),
                new + "\\nDROP TABLE runtime.position_ownership;"):
        with pytest.raises(RuntimeError, match="SUCCESSOR_SQL_DELTA"):
            stage.ws_recovery_schema_successor(old.encode(), bad.encode())



def _activation_fixture():
    prepared = stage.dep.canonical({
        "schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
        "component": "RUNTIME_RECOVERY_SUPERVISOR", "source_commit": "b" * 40,
        "baseline_commit": "a" * 40, "dependency_digest": "d" * 64,
        "prior_manifest_sha256": "e" * 64, "prior_unit_sha256": "f" * 64,
    })
    receipt = stage._successor_prepared_receipt(
        prepared, manifest=b"manifest", candidate_unit=b"unit", prior_pid=123,
    )
    selection = {
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR",
        "component": "RUNTIME_RECOVERY_SUPERVISOR", "prepare_commit": "c" * 40,
        "prepare_request_sha256": stage.dep.digest(prepared),
        "prepare_receipt_sha256": stage.dep.digest(receipt),
    }
    return selection, prepared, receipt


def test_activation_selector_and_preparation_receipt_are_exact():
    selection, prepared, receipt = _activation_fixture()
    git = Mock(side_effect=[b"", prepared])
    parsed, request_bytes = stage._selected_successor_preparation(
        stage.dep.canonical(selection), reviewed_main="1" * 40, git_bytes=git,
    )
    assert parsed == selection and request_bytes == prepared
    assert git.call_args_list[0].args == (
        "merge-base", "--is-ancestor", selection["prepare_commit"], "1" * 40,
    )
    for bad in ({"component": "UNREGISTERED_OWNER"}, {"prepare_commit": "main"},
                {"prepare_receipt_sha256": "../receipt"}, {"path": "/etc"},
                {"schema_version": True}, {"operation": "PREPARE_SEALED_SUCCESSOR"}):
        with pytest.raises(RuntimeError, match="SUCCESSOR_ACTIVATION"):
            stage._successor_activation_request(stage.dep.canonical({**selection, **bad}))
    # Each admitted owner still needs its own reviewed preparation receipt.
    for other in ("ENTRY_SUB", "JOB_INTAKE", "JOB_RUNNER"):
        with pytest.raises(RuntimeError, match="SUCCESSOR_PREPARATION_DRIFT"):
            stage._selected_successor_preparation(
                stage.dep.canonical({**selection, "component": other}),
                reviewed_main="1" * 40, git_bytes=Mock(side_effect=[b"", prepared]),
            )
    stage._verify_successor_prepared_receipt(
        selection, prepared, receipt, manifest=b"manifest", candidate_unit=b"unit",
        prior_pid=123,
    )
    for manifest, unit, pid in ((b"other", b"unit", 123), (b"manifest", b"other", 123),
                                (b"manifest", b"unit", 124)):
        with pytest.raises(RuntimeError, match="SUCCESSOR_ACTIVATION_RECEIPT_DRIFT"):
            stage._verify_successor_prepared_receipt(
                selection, prepared, receipt, manifest=manifest, candidate_unit=unit,
                prior_pid=pid,
            )
    with pytest.raises(RuntimeError, match="SUCCESSOR_PREPARATION_DRIFT"):
        stage._selected_successor_preparation(
            stage.dep.canonical({**selection, "prepare_request_sha256": "0" * 64}),
            reviewed_main="1" * 40, git_bytes=Mock(side_effect=[b"", prepared]),
        )


def test_preinitial_selector_is_restricted_to_bootstrap_owners():
    selection, _, _ = _activation_fixture()
    for owner in ("ENTRY_OBSERVER", "GATEWAY"):
        value = {**selection, "component": owner, "preinitial_observation_sha256": "a" * 64}
        assert stage._successor_activation_request(stage.dep.canonical(value)) == value
    for owner, key in (("EXIT", "a" * 64), ("PRIVATE_RUNTIME", "a" * 64),
                       ("GATEWAY", "../receipt"), ("ENTRY_OBSERVER", "x" * 64)):
        value = {**selection, "component": owner, "preinitial_observation_sha256": key}
        with pytest.raises(RuntimeError, match="SUCCESSOR_ACTIVATION"):
            stage._successor_activation_request(stage.dep.canonical(value))


def _schema_fixture():
    root = Path(__file__).resolve().parents[1]
    new = (root / stage._WS_SQL_PATH).read_text(encoding="utf-8")
    old = new.replace(stage._WS_SQL_GRANT, "", 1).replace(
        stage._WS_SQL_NEW_TTL, stage._WS_SQL_OLD_TTL, 1,
    )
    return old.encode(), new.encode()


@pytest.mark.parametrize("operation", ["check_prior", "check_target", "apply", "reverse"])
def test_schema_runner_fixed_actor_transaction_and_intent(monkeypatch, operation):
    monkeypatch.setattr(stage, "_require_ws_migration_capabilities", lambda: None)
    old, new = _schema_fixture()
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(stage.subprocess, "run", run)
    record = Mock()
    digest = stage._run_ws_schema_program(old, new, operation, record=record)
    args, kwargs = run.call_args
    assert args[0][:5] == [
        "/usr/sbin/runuser", "-u", "postgres", "--", "/usr/lib/postgresql/16/bin/psql",
    ]
    assert kwargs["cwd"] == "/" and kwargs["env"]["PGCONNECT_TIMEOUT"] == "5"
    assert "--single-transaction" in args[0] and "ON_ERROR_STOP=1" in args[0]
    assert kwargs["input"].startswith(b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;")
    assert digest == stage.dep.digest(kwargs["input"])
    assert record.call_count == 2
    if operation.startswith("check_"):
        assert b"SET TRANSACTION READ ONLY" in kwargs["input"]
        assert b"CREATE OR REPLACE FUNCTION" not in kwargs["input"]
        assert b"GRANT SELECT (" not in kwargs["input"]
        assert record.call_args_list[0].args == ("SCHEMA_READ_INTENT",)
        assert record.call_args_list[1].args == ("SCHEMA_READ_VERIFIED",)
    else:
        assert b"SET TRANSACTION READ ONLY" not in kwargs["input"]
        assert record.call_args_list[0].args == ("SCHEMA_MUTATION_INTENT",)
        assert record.call_args_list[1].args == ("SCHEMA_TRANSACTION_COMMITTED",)
        assert b"interval '15 seconds'" in kwargs["input"]


@pytest.mark.parametrize("failure", [
    subprocess.TimeoutExpired("psql", 45), OSError("transport"),
    subprocess.CompletedProcess([], 2), subprocess.CompletedProcess([], 3),
])
def test_schema_mutation_uncertain_is_never_retried(monkeypatch, failure):
    monkeypatch.setattr(stage, "_require_ws_migration_capabilities", lambda: None)
    old, new = _schema_fixture()
    run = (Mock(side_effect=failure) if isinstance(failure, Exception)
           else Mock(return_value=failure))
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(stage.subprocess, "run", run)
    record = Mock()
    with pytest.raises(RuntimeError, match="SUCCESSOR_SQL_OUTCOME_UNKNOWN"):
        stage._run_ws_schema_program(old, new, "apply", record=record)
    assert run.call_count == 1
    assert record.call_args_list[0].args == ("SCHEMA_MUTATION_INTENT",)
    assert record.call_args_list[-1].args == ("SCHEMA_OUTCOME_UNKNOWN",)


def test_schema_runner_rejects_actor_delta_and_failed_journal_before_sql(monkeypatch):
    monkeypatch.setattr(stage, "_require_ws_migration_capabilities", lambda: None)
    old, new = _schema_fixture()
    run = Mock()
    monkeypatch.setattr(stage.subprocess, "run", run)
    monkeypatch.setattr(stage.os, "geteuid", lambda: 107)
    with pytest.raises(RuntimeError, match="SUCCESSOR_SQL_ROOT_ACTOR"):
        stage._run_ws_schema_program(old, new, "apply", record=Mock())
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    with pytest.raises(RuntimeError, match="SUCCESSOR_SQL_DELTA"):
        stage._run_ws_schema_program(old, new + b"\nDROP TABLE x;", "apply", record=Mock())
    with pytest.raises(RuntimeError, match="SUCCESSOR_SQL_OPERATION"):
        stage._run_ws_schema_program(old, new, "arbitrary", record=Mock())
    with pytest.raises(OSError):
        stage._run_ws_schema_program(old, new, "apply", record=Mock(side_effect=OSError))
    run.assert_not_called()


def _switch_hooks():
    trace = []

    def step(name):
        return lambda *args: trace.append((name, *args))

    def schema(operation):
        trace.append(("schema", operation))
        return "digest"

    def accept(new):
        trace.append(("accept", new))
        return {"runtime_liveness_verified": True, "runtime_behavior_verified": False}

    def record(phase, **fields):
        trace.append(("record", phase))

    return trace, dict(
        record=record, verify_admission=step("admission"), stop=step("stop"),
        verify_stopped=step("stopped"), schema=schema, select=step("select"),
        reload=step("reload"), start=step("start"), accept=accept,
        reconcile=step("reconcile"),
    )


def test_successor_activation_selects_only_after_committed_schema():
    trace, hooks = _switch_hooks()
    assert stage._switch_prepared_successor(**hooks) == (
        "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
    )
    assert trace.index(("record", "SUCCESSOR_STOP_INTENT")) < trace.index(("stop",))
    assert trace.index(("stopped",)) < trace.index(("schema", "apply"))
    assert trace.index(("schema", "check_target")) < trace.index(("select", True))
    assert trace.index(("select", True)) < trace.index(("start",))
    assert trace[-1] == ("record", "SUCCESSOR_SELECTED_BEHAVIOR_PENDING")
    assert ("schema", "reverse") not in trace


def test_successor_unknown_sql_never_restarts_or_replays():
    trace, hooks = _switch_hooks()
    original = hooks["schema"]

    def uncertain(operation):
        original(operation)
        if operation == "apply":
            raise RuntimeError("SUCCESSOR_SQL_OUTCOME_UNKNOWN")

    hooks["schema"] = uncertain
    with pytest.raises(RuntimeError, match="SUCCESSOR_RECONCILIATION_REQUIRED"):
        stage._switch_prepared_successor(**hooks)
    assert trace.count(("schema", "apply")) == 1
    assert ("schema", "reverse") not in trace
    assert ("start",) not in trace
    assert ("select", True) not in trace
    assert trace[-1] == ("record", "SUCCESSOR_RECONCILIATION_REQUIRED")


def test_successor_failed_candidate_rolls_back_known_schema_and_binding():
    trace, hooks = _switch_hooks()
    original = hooks["accept"]

    def fail_candidate(new):
        evidence = original(new)
        if new:
            raise RuntimeError("candidate failed")
        return evidence

    hooks["accept"] = fail_candidate
    with pytest.raises(RuntimeError, match="SUCCESSOR_ROLLED_BACK"):
        stage._switch_prepared_successor(**hooks)
    assert trace.index(("reconcile",)) < trace.index(("select", False))
    assert trace.index(("select", False)) < trace.index(("schema", "reverse"))
    assert trace.count(("schema", "check_prior")) == 2
    assert trace.index(("schema", "reverse")) < trace.index(("accept", False))
    assert trace[-1] == ("record", "SUCCESSOR_ROLLBACK_VERIFIED")


def test_successor_unavailable_journal_prevents_mutation():
    trace, hooks = _switch_hooks()

    def no_journal(phase, **fields):
        raise stage._BindJournalUnavailable("no journal")

    hooks["record"] = no_journal
    with pytest.raises(stage._BindJournalUnavailable):
        stage._switch_prepared_successor(**hooks)
    assert ("stop",) not in trace and ("schema", "apply") not in trace


def test_successor_runtime_observation_is_not_recovery_acceptance(monkeypatch):
    monkeypatch.setattr(stage.time, "time", lambda: 100.0)
    row = {
        "release": "a" * 40, "file_mtime_ms": 100000,
        "evidence": {
            "status": "OBSERVE_ONLY", "release": "a" * 40,
            "units": {"entry": {"dispatch": False}},
            "technical_heartbeat_max_age_seconds": 60,
            "sub_ws_liveness": {"max_age_seconds": 60, "activation_authority": False},
            "sub_ws_technical": {"state": "BLOCKED", "reason": "RECOVERY_ATTEMPT_BUDGET_EXHAUSTED"},
        },
    }
    args = dict(release="a" * 40, expected_units={"entry"}, started=99.0,
                previous=0, new=True)
    assert stage._successor_observation(row, **args) == 100000
    for patch in ({"technical_heartbeat_max_age_seconds": 61},
                  {"sub_ws_liveness": {"max_age_seconds": 60, "activation_authority": True}},
                  {"units": {"entry": {"dispatch": True}}},
                  {"sub_ws_technical": {"state": "RECOVERED", "gate_change": True}}):
        bad = {**row, "evidence": {**row["evidence"], **patch}}
        with pytest.raises(RuntimeError, match="SUCCESSOR_OBSERVATION"):
            stage._successor_observation(bad, **args)



def test_successor_writer_admission_uses_runtime_namespace_not_controller_write(tmp_path):
    directory = tmp_path / "state"
    directory.mkdir(mode=0o750)
    directory.chmod(0o750)
    journal = directory / "ws_technical.json"
    journal.write_bytes(b'{"phase":"PENDING"}')
    journal.chmod(0o644)
    fields = {"User": "cripta", "Group": "cripta", "ProtectSystem": "strict",
              "ReadWritePaths": str(directory)}
    assert stage._successor_writer_state(
        fields, journal=journal, uid=os.geteuid(), gid=os.getegid(),
    ) == journal.read_bytes()
    with pytest.raises(RuntimeError, match="SUCCESSOR_STATE_WRITER_SCOPE"):
        stage._successor_writer_state(
            {**fields, "ReadWritePaths": str(directory) + " /etc"},
            journal=journal, uid=os.geteuid(), gid=os.getegid(),
        )
    journal.chmod(0o666)
    with pytest.raises(RuntimeError, match="SUCCESSOR_STATE_JOURNAL"):
        stage._successor_writer_state(
            fields, journal=journal, uid=os.geteuid(), gid=os.getegid(),
        )



def test_schema_client_diagnostics_do_not_disclose_raw_error():
    assert stage._ws_schema_client_failure(b"FATAL: permission denied for secret") == (
        "SCHEMA_ACTOR_OR_POLICY_DENIED"
    )
    assert stage._ws_schema_client_failure(b"P0001: WS_SCHEMA_MIGRATION_ACL_DRIFT") == (
        "WS_SCHEMA_MIGRATION_ACL_DRIFT"
    )
    assert stage._ws_schema_client_failure(b"connection to server failed") == (
        "SCHEMA_CLIENT_CONNECTION_FAILED"
    )
    assert stage._ws_schema_client_failure(b"unclassified private input") == (
        "SCHEMA_CLIENT_UNCLASSIFIED"
    )


def test_exact_old_pre_mutation_client_failure_has_one_reviewed_repair_path(tmp_path):
    prior = "a" * 40
    main = "b" * 40
    key, preparation, manifest, check = ("c" * 64, "d" * 64, "e" * 64, "f" * 64)
    backup = tmp_path / "backup"
    events = [
        {"phase": "SUCCESSOR_ADMISSION", "reviewed_main": prior, "request_sha256": key,
         "prepare_request_sha256": preparation, "manifest_sha256": manifest,
         "prior_pid": 123, "backup": str(backup)},
        {"phase": "SCHEMA_READ_INTENT", "at": "2026-12-09T13:46:58+00:00",
         "actor": "postgres", "operation": "check_prior", "sql_sha256": check},
        {"phase": "SCHEMA_READ_FAILED", "at": "2026-12-09T13:46:59+00:00",
         "operation": "check_prior", "sql_sha256": check, "returncode": 1},
    ]
    args = dict(request_sha=key, prepare_sha=preparation, manifest_sha=manifest,
                prior_pid=123, backup=backup, check_sha=check, reviewed_main=main)
    assert stage._successor_pre_mutation_retry(
        events, **args, git_bytes=Mock(side_effect=[b"", b"old", b"new"]),
    )
    for patch in ({"reason": "SCHEMA_ACTOR_OR_POLICY_DENIED"}, {"returncode": 3},
                  {"operation": "apply"}, {"sql_sha256": "0" * 64}):
        with pytest.raises(RuntimeError, match="SUCCESSOR_PRE_MUTATION_RETRY_EVIDENCE"):
            stage._successor_pre_mutation_retry(
                [*events[:2], {**events[-1], **patch}], **args, git_bytes=Mock(),
            )
    assert not stage._successor_pre_mutation_retry(
        [*events, {"phase": "SUCCESSOR_STOP_INTENT"}], **args, git_bytes=Mock(),
    )
    with pytest.raises(RuntimeError, match="SUCCESSOR_RETRY_WITHOUT_REPAIR"):
        stage._successor_pre_mutation_retry(
            events, **args, git_bytes=Mock(side_effect=[b"", b"same", b"same"]),
        )



def test_ws_identity_diagnostic_never_executes_sql(monkeypatch):
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(stage.Path, "read_text", lambda _self: (
        "CapEff:\t00000000000000c0\nCapPrm:\tc0\nCapBnd:\tc0\n"
        "NoNewPrivs:\t1\nSeccomp:\t2\n"
    ))
    monkeypatch.setattr(stage.pwd, "getpwnam", lambda _name: Mock(pw_uid=106))
    run = Mock(return_value=subprocess.CompletedProcess(
        [], 1, b"", b"runuser: cannot set groups: Operation not permitted",
    ))
    monkeypatch.setattr(stage.subprocess, "run", run)
    row = stage._ws_actor_identity_diagnostic()
    assert row["result"] == "RUNUSER_SETGROUPS_FAILED"
    assert run.call_args.args[0] == [
        "/usr/sbin/runuser", "-u", "postgres", "--", "/usr/bin/id", "-u",
    ]
    assert "input" not in run.call_args.kwargs
    assert run.call_count == 1
    run.reset_mock()
    run.return_value = subprocess.CompletedProcess([], 0, b"106\n", b"")
    assert stage._ws_actor_identity_diagnostic()["result"] == "POSTGRES_UID_PROVEN"
    monkeypatch.setattr(stage.Path, "read_text", lambda _self: (
        "CapEff:\t0000000000000000\nCapPrm:\t0\nCapBnd:\tc0\n"
        "NoNewPrivs:\t1\nSeccomp:\t2\n"
    ))
    run.reset_mock()
    assert stage._ws_actor_identity_diagnostic()["result"] == (
        "CONTROLLER_ACTOR_CAPABILITY_MISSING"
    )
    run.assert_not_called()


def test_ws_denied_identity_diagnostic_matches_only_pre_mutation_denial(tmp_path):
    backup = tmp_path / "retry-1"
    params = dict(request_sha="a"*64, prepare_sha="b"*64, manifest_sha="c"*64,
                  prior_pid=123, backup=backup, retry_of="d"*64, check_sha="e"*64)
    events = [
        {"phase": "SUCCESSOR_ADMISSION", "request_sha256": params["request_sha"],
         "prepare_request_sha256": params["prepare_sha"],
         "manifest_sha256": params["manifest_sha"],
         "prior_pid": 123, "backup": str(backup),
         "prior_read_failure_journal_sha256": params["retry_of"]},
        {"phase": "SCHEMA_READ_INTENT", "actor": "postgres", "operation": "check_prior",
         "sql_sha256": params["check_sha"]},
        {"phase": "SCHEMA_READ_FAILED", "operation": "check_prior",
         "sql_sha256": params["check_sha"],
         "returncode": 1, "reason": "SCHEMA_ACTOR_OR_POLICY_DENIED"},
    ]
    assert stage._ws_denied_identity_diagnostic_allowed(events, **params)
    assert not stage._ws_denied_identity_diagnostic_allowed(
        [*events, {"phase": "SUCCESSOR_STOP_INTENT"}], **params,
    )
    assert not stage._ws_denied_identity_diagnostic_allowed(
        [*events[:2], {**events[2], "operation": "apply"}], **params,
    )
    assert not stage._ws_denied_identity_diagnostic_allowed(
        events, **{**params, "prior_pid": 124},
    )



@pytest.mark.parametrize("effective,permitted,bounding", [
    ("40", "40", "c0"),  # Actual host: bounding includes UID, process does not.
    ("40", "c0", "c0"),  # Permitted is not sufficient.
    ("c0", "40", "c0"),  # Reject inconsistent status.
    ("c0", "c0", "40"),  # Reject missing bounding authority.
])
def test_schema_capability_preflight_rejects_before_intent_or_sql(
    monkeypatch, capsys, effective, permitted, bounding,
):
    old, new = _schema_fixture()
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(stage.Path, "read_text", lambda _self: (
        f"CapEff:\t{effective}\nCapPrm:\t{permitted}\nCapBnd:\t{bounding}\n"
        "NoNewPrivs:\t1\nSeccomp:\t2\n"
    ))
    run, record = Mock(), Mock()
    monkeypatch.setattr(stage.subprocess, "run", run)
    for operation in ("check_prior", "apply", "check_target", "reverse"):
        with pytest.raises(RuntimeError, match="CONTROLLER_ACTOR_CAPABILITY_MISSING"):
            stage._run_ws_schema_program(old, new, operation, record=record)
    run.assert_not_called()
    record.assert_not_called()
    assert '"sql_executed":false' in capsys.readouterr().out


def test_schema_capability_status_unreadable_is_not_authority(monkeypatch):
    old, new = _schema_fixture()
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(stage.Path, "read_text", lambda _self: "CapEff:\tc0\n")
    run, record = Mock(), Mock()
    monkeypatch.setattr(stage.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="SUCCESSOR_ACTOR_STATUS_UNVERIFIED"):
        stage._run_ws_schema_program(old, new, "check_prior", record=record)
    run.assert_not_called()
    record.assert_not_called()


def test_schema_capability_preflight_accepts_complete_actual_sets(monkeypatch):
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(stage.Path, "read_text", lambda _self: (
        "CapEff:\tc0\nCapPrm:\tc0\nCapBnd:\tc0\nNoNewPrivs:\t1\nSeccomp:\t2\n"
    ))
    stage._require_ws_migration_capabilities()


def test_exact_actor_repair_receipt_is_not_generic_denial_override(monkeypatch):
    denied = b"reviewed historical read-only denial"
    marker = {
        "schema_version": 2, "management_controller_commit": "a"*40,
        "sealing": {"result": "PASS"},
        "effective_systemd": {"AmbientCapabilities": ["cap_setuid"], "NoNewPrivileges": "yes"},
    }
    marker["seal_sha256"] = stage.dep.digest(stage.dep.canonical(marker))
    proof = {**stage._WS_ACTOR_REPAIR, "denial_sha256": stage.dep.digest(denied),
             "management_commit": "a"*40, "management_seal": marker["seal_sha256"]}
    monkeypatch.setattr(stage, "_WS_ACTOR_REPAIR", proof)
    diagnostic = {
        "activation_authority": False, "cap_setgid": True, "cap_setuid": False,
        "controller_euid": 0, "denial_sha256": proof["denial_sha256"],
        "no_new_privs": 1, "result": "CONTROLLER_ACTOR_CAPABILITY_MISSING",
        "reviewed_main": "eb047103eebbf0e387976b6a3c987b483ef08b56",
        "seccomp": 2, "sql_executed": False,
    }
    assert stage._ws_actor_repair_receipt(denied, diagnostic, marker) == proof
    with pytest.raises(RuntimeError, match="SUCCESSOR_REPAIR_DENIAL_IDENTITY"):
        stage._ws_actor_repair_receipt(denied + b"changed", diagnostic, marker)
    for delta in ({"sql_executed": True}, {"cap_setuid": True},
                  {"activation_authority": True}):
        with pytest.raises(RuntimeError, match="SUCCESSOR_REPAIR_DIAGNOSTIC_IDENTITY"):
            stage._ws_actor_repair_receipt(denied, {**diagnostic, **delta}, marker)
    for delta in ({"seal_sha256": "0"*64}, {"management_controller_commit": "b"*40},
                  {"effective_systemd": {"NoNewPrivileges": "no"}}):
        with pytest.raises(RuntimeError, match="SUCCESSOR_REPAIR_MANAGEMENT_ATTESTATION"):
            stage._ws_actor_repair_receipt(denied, diagnostic, {**marker, **delta})


def test_repaired_loaded_management_unit_keeps_exact_protections():
    row = {
        "User": "root", "Group": "root", "ProtectSystem": "strict",
        "NoNewPrivileges": "yes", "PrivateDevices": "yes", "PrivateTmp": "yes",
        "ProtectHome": "yes", "ProtectKernelTunables": "yes", "ProtectKernelModules": "yes",
        "ProtectControlGroups": "yes", "RestrictSUIDSGID": "yes", "LockPersonality": "yes",
        "AmbientCapabilities": "cap_setuid", "NeedDaemonReload": "no",
        "FragmentPath": str(stage._WS_MANAGEMENT_UNIT), "DropInPaths": "",
        "MainPID": "123", "ActiveState": "activating", "ReadWritePaths": "/a /b",
        "RestrictAddressFamilies": "AF_UNIX AF_INET",
    }
    marker = {"effective_systemd": {"ReadWritePaths": ["/a", "/b"],
                                  "RestrictAddressFamilies": ["AF_INET", "AF_UNIX"]}}
    stage._ws_actor_repair_loaded_unit(row, marker, pid=123)
    for delta in ({"MainPID": "124"}, {"NoNewPrivileges": "no"},
                  {"AmbientCapabilities": "cap_setuid cap_sys_admin"},
                  {"DropInPaths": "/tmp/override"}, {"NeedDaemonReload": "yes"}):
        with pytest.raises(RuntimeError, match="SUCCESSOR_REPAIR_LOADED_MANAGEMENT_UNIT"):
            stage._ws_actor_repair_loaded_unit({**row, **delta}, marker, pid=123)
    with pytest.raises(RuntimeError, match="SUCCESSOR_REPAIR_LOADED_SANDBOX_DRIFT"):
        stage._ws_actor_repair_loaded_unit({**row, "ReadWritePaths": "/"}, marker, pid=123)


def test_sealed_private_recovery_observation_uses_verified_bundle(monkeypatch):
    root = Path("/srv/cripta/components/private_runtime/releases") / ("a" * 40)
    bundle = Path("/srv/cripta/components/dependencies") / ("b" * 64)
    run = Mock(return_value=subprocess.CompletedProcess(
        [], 0, stdout='[{"state":"NOT_VERIFIED"}]', stderr="",
    ))
    monkeypatch.setattr(host.subprocess, "run", run)
    result = host._private_recovery_observation(
        root, (("account", "connector"),), ((1, 2, 3),), sealed_dependency=bundle,
    )
    command = run.call_args.args[0]
    assert command[command.index(str(bundle / "usr/bin/python")) + 1:][:3] == [
        "-B", "-S", "-P",
    ]
    assert "PYTHONPATH=" + str(root / "src") + ":" + str(
        bundle / "usr/lib/python3.12/site-packages",
    ) in command
    assert result["accounts"] == [{"state": "NOT_VERIFIED"}]
    assert result["financial_readiness"] == "NOT_CHECKED"
    assert str(root / ".venv/bin/python") not in command


def test_controller_passes_compatibility_gate_without_request_control(monkeypatch, tmp_path):
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    adapter = Mock()
    adapter.bind_dependency.return_value = "COMPONENT_RUNTIME_ACCEPTED"
    monkeypatch.setattr(host, "_load_dependency_prepare", Mock(return_value=adapter))
    proof = Mock()
    host.run_component_release(
        b'{"schema_version":6}', reviewed_main="a" * 40, git_bytes=Mock(),
        source_check=Mock(), state_root=tmp_path, backup_root=tmp_path,
        lock_path=tmp_path / "lock", compatibility_check=proof,
    )
    assert adapter.bind_dependency.call_args.kwargs["compatibility_check"] is proof


def test_status_request_covers_all_fixed_owners_but_no_arbitrary_scope():
    owners = stage.registered_component_scope()
    for component in owners:
        raw = stage.dep.canonical({
            "schema_version": 6, "operation": "STATUS_SEALED_COMPONENT",
            "component": component, "request_commit": "a" * 40, "request_sha256": "b" * 64,
        })
        assert stage._component_status_request(raw)["component"] == component
    for extra in ({"component": "UNKNOWN"}, {"path": "/etc/shadow"}, {"request_commit": "../"}):
        with pytest.raises(RuntimeError, match="COMPONENT_STATUS_REQUEST"):
            stage._component_status_request(stage.dep.canonical({
                **json.loads(raw), **extra,
            }))


def test_status_is_observation_not_activation(tmp_path, monkeypatch):
    component = "BYBIT_LATENCY"
    plan = {
        "schema_version": 6, "operation": "BIND_SEALED_DEPENDENCY",
        "component": component, "source_commit": "c" * 40,
        "source_sha256": "d" * 64, "dependency_digest": "e" * 64,
    }
    reviewed = stage.dep.canonical(plan)
    request = stage.dep.canonical({
        "schema_version": 6, "operation": "STATUS_SEALED_COMPONENT",
        "component": component, "request_commit": "a" * 40,
        "request_sha256": stage.dep.digest(reviewed),
    })
    unit = stage.registered_component_scope()[component][1][0]
    monkeypatch.setattr(stage, "_COMPONENTS", tmp_path / "components")
    monkeypatch.setattr(host, "_unit", Mock(return_value={
        "Id": unit, "ActiveState": "inactive", "SubState": "dead",
        "MainPID": "0", "NRestarts": "0",
    }))
    ctl = Mock(return_value="")
    monkeypatch.setattr(host, "_ctl", ctl)
    git = Mock(side_effect=[request, b"", reviewed])
    result = stage._component_status_locked(
        request, reviewed_main="f" * 40, git_bytes=git,
        state_root=tmp_path, backup_root=tmp_path, source_check=Mock(),
    )
    assert result["recorded_phase"] == "NOT_STARTED"
    assert result["runtime_behavior"] == "NOT_CHECKED_HERE"
    assert result["activation_authority"] is False
    assert result["units"][unit]["pid"] == 0
    ctl.assert_called_once_with("list-jobs", "--no-legend", "--plain")
    assert not list(tmp_path.iterdir())

@pytest.mark.parametrize("new", [True, False])
@pytest.mark.parametrize("case", [
    "fresh", "one_verified", "two_verified", "all_verified", "pending_stopped",
    "pending_active", "unrecorded_stop", "changed_pid", "completed_restarted",
    "wrong_order", "wrong_direction", "foreign", "duplicate", "already_stopped",
    "failed", "guard_denial", "stop_exception",
])
def test_private_member_stop_ledger(new, case):
    members = (stage._TRADING_ENTRY_OWNERS["ENTRY_SUB"].unit, *stage._private_units())
    initial = {u: {"pid": i + 100, "ticks": str(i)} for i, u in enumerate(members)}
    if case == "already_stopped":
        initial[members[0]] = None
    if case == "failed":
        initial[members[0]] = {"pid": 0, "failed": True}
    current = initial.copy()
    events, commands, records = [], [], []

    def intent(u):
        return {"phase": "PRIVATE_MEMBER_STOP_INTENT", "unit": u, "candidate": new,
                "identity": initial[u]}

    def verified(u):
        return {"phase": "PRIVATE_MEMBER_STOP_VERIFIED", "unit": u, "candidate": new,
                "already_stopped": False}

    n = {"one_verified": 1, "two_verified": 2, "all_verified": 3,
         "completed_restarted": 1, "duplicate": 1}.get(case, 0)
    for unit in members[:n]:
        events.extend([intent(unit), verified(unit)])
        current[unit] = None
    if case in ("pending_stopped", "pending_active"):
        events.append(intent(members[0]))
        if case == "pending_stopped":
            current[members[0]] = None
    if case == "unrecorded_stop":
        current[members[1]] = None
    if case == "changed_pid":
        current[members[1]] = {"pid": 999}
    if case == "completed_restarted":
        current[members[0]] = initial[members[0]]
    if case == "wrong_order":
        events.append(intent(members[1]))
    if case == "wrong_direction":
        events.append({**intent(members[0]), "candidate": not new})
    if case == "foreign":
        events.append({**intent(members[0]), "unit": "foreign"})
    if case == "duplicate":
        events.append(intent(members[0]))

    def stop(unit):
        commands.append(unit)
        if case == "stop_exception":
            raise RuntimeError("stop exception")
        current[unit] = None

    def guard():
        if case == "guard_denial":
            raise RuntimeError("guard denied")

    def run():
        stage._private_stop_members(
            events, new=new, members=members, initial=initial, observe=current.get,
            guard=guard, stop=stop,
            record=lambda phase, **fields: records.append({"phase": phase, **fields}),
        )

    if case in ("pending_active", "unrecorded_stop", "changed_pid", "completed_restarted",
                "wrong_order", "wrong_direction", "foreign", "duplicate", "guard_denial"):
        with pytest.raises(RuntimeError):
            run()
        assert not commands and not records
    elif case == "stop_exception":
        with pytest.raises(RuntimeError, match="stop exception"):
            run()
        assert commands == [members[0]]
        assert [r["phase"] for r in records] == ["PRIVATE_MEMBER_STOP_INTENT"]
        events.extend(records)
        records.clear()
        commands.clear()
        with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_MEMBER_STOP_UNKNOWN"):
            run()
        assert not commands and not records
    else:
        run()
        skip = {"pending_stopped": 1, "already_stopped": 1}.get(case, n)
        assert commands == list(members[skip:])
        assert all(v is None for v in current.values())


@pytest.mark.parametrize("new", [True, False])
def test_private_stop_window_requires_completed_ledger_before_next_action(new):
    members = (stage._TRADING_ENTRY_OWNERS["ENTRY_SUB"].unit, *stage._private_units())
    initial = dict.fromkeys(members)
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    events = [{"phase": prefix + "STOP_INTENT",
               "stop_snapshot": {"boot_id": "boot", "bindings": {}, "identities": initial}}]
    assert stage._private_stop_windows(events, protocol=True, members=members)[new][1] == []
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_STOP_INCOMPLETE"):
        stage._private_stop_windows(
            events + [{"phase": prefix + "BINDING_INTENT"}], protocol=True, members=members,
        )
    events += [{"phase": "PRIVATE_MEMBER_STOP_VERIFIED", "unit": unit,
                "candidate": new, "already_stopped": True} for unit in members]
    stage._private_stop_windows(
        events + [{"phase": prefix + "BINDING_INTENT"}], protocol=True, members=members,
    )
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_STOP_JOURNAL"):
        stage._private_stop_windows(events, protocol=False, members=members)


def test_private_stop_records_cannot_appear_in_start_window():
    with pytest.raises(RuntimeError, match="SUCCESSOR_PRIVATE_MEMBER_JOURNAL"):
        stage._private_resume_start_route([
            {"phase": "DEPLOY_START_INTENT"},
            {"phase": "PRIVATE_MEMBER_STOP_INTENT", "candidate": True},
        ])

@pytest.mark.parametrize("count", range(1, 10))
def test_native_early_route_accepts_only_exact_forward_prefix(count):
    phases = [
        "ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT",
        *stage._NATIVE_EARLY_ACTIONS, "DEPLOY_BINDING_INTENT", "DEPLOY_RELOAD_INTENT",
    ]
    events = [{"phase": phase} for phase in phases[:count]]
    assert stage._native_early_route(events, baseline="a"*40, commit="b"*40) == (
        True, events[2:],
    )
    assert stage._native_early_route(
        events + [{"phase": "UNREVIEWED"}], baseline="a"*40, commit="b"*40,
    ) is None


@pytest.mark.parametrize("new", [True, False])
@pytest.mark.parametrize("case", [
    "before_timer", "timer_stopped", "timer_drained", "source_stopped",
    "gap_proven", "binding_intent_old", "binding_intent_new",
    "reload_pending", "reload_done", "timer_unknown", "unrecorded_timer",
    "stop_unknown", "unrecorded_stop", "gap_drift", "unrecorded_binding",
    "wrong_reload_binding", "manager_drift", "guard_denied", "stop_exception",
])
def test_native_early_reconciliation(case, new):
    prefix = "DEPLOY_" if new else "ROLLBACK_"
    timer_intent, drained, stop_intent, gap = stage._NATIVE_EARLY_ACTIONS
    phases = [prefix + "STOP_INTENT", timer_intent, drained, stop_intent, gap,
              prefix + "BINDING_INTENT", prefix + "RELOAD_INTENT"]
    n = {
        "before_timer": 1, "timer_stopped": 2, "timer_drained": 3,
        "source_stopped": 4, "gap_proven": 5,
        "binding_intent_old": 6, "binding_intent_new": 6,
        "reload_pending": 7, "reload_done": 7,
        "timer_unknown": 2, "unrecorded_timer": 1,
        "stop_unknown": 4, "unrecorded_stop": 3, "gap_drift": 5,
        "unrecorded_binding": 5, "wrong_reload_binding": 7,
        "manager_drift": 7, "guard_denied": 1, "stop_exception": 3,
    }[case]
    epoch = {"session": "old", "publication": {"id": 1}}
    terminal = {"session": "old", "publication": {"id": 2}}
    ended = "2026-12-07T14:00:21+00:00"
    rows = [{"phase": phase} for phase in phases[:n]]
    if n >= 4:
        rows[3].update(epoch=epoch, process="100")
    if n >= 5:
        rows[4].update(epoch=terminal, ended=ended)
    active_timer = n < 2 or case == "timer_unknown"
    if case == "unrecorded_timer":
        active_timer = False
    worker_drained = n >= 3
    active_source = n < 4 or case == "stop_unknown"
    if case == "unrecorded_stop":
        active_source = False
    disk = b"new" if case in ("binding_intent_new", "reload_pending", "reload_done",
                             "unrecorded_binding", "manager_drift") else b"old"
    stale = case != "reload_done"
    commands, records = [], []

    def record(phase, **fields):
        records.append({"phase": phase, **fields})

    def guard():
        if case == "guard_denied":
            raise RuntimeError("guard")

    def running():
        assert active_source
        return {"pid": 100}, epoch

    def drain(expected_active):
        nonlocal active_timer, worker_drained
        assert active_timer is expected_active
        if active_timer:
            record(timer_intent)
            commands.append("timer_stop")
            active_timer = False
        worker_drained = True
        record(drained)

    def verify_drained():
        assert worker_drained and not active_timer

    def stop():
        nonlocal active_source
        assert active_source
        commands.append("source_stop")
        if case == "stop_exception":
            raise RuntimeError("stop failed")
        active_source = False

    def prove_gap(before):
        assert not active_source and worker_drained and before == epoch
        return ({"different": True} if case == "gap_drift" else terminal), ended

    def switch():
        nonlocal disk
        assert not active_source
        commands.append("binding")
        disk = b"new"

    def reload():
        nonlocal stale
        commands.append("reload")
        stale = False

    def manager():
        assert not stale and disk == b"new" and case != "manager_drift"

    def start():
        assert not active_source
        commands.append("source_start")

    def run():
        stage._native_continue_early(
            rows, new=new, guard=guard, running=running,
            timer_active=lambda: active_timer, drain=drain, verify_drained=verify_drained,
            stop=stop, prove_gap=prove_gap, read_binding=lambda: disk, chosen=b"new",
            other=b"old", switch=switch, reload_needed=lambda: stale, reload=reload,
            verify_manager=manager, start=start, record=record,
        )

    if case in ("timer_unknown", "unrecorded_timer", "stop_unknown", "unrecorded_stop",
                "gap_drift", "unrecorded_binding", "wrong_reload_binding",
                "manager_drift", "guard_denied", "stop_exception"):
        with pytest.raises((RuntimeError, AssertionError)):
            run()
        assert "source_start" not in commands
        if case == "stop_exception":
            assert commands == ["source_stop"]
            assert records[-1]["phase"] == stop_intent
            rows.extend(records)
            commands.clear()
            records.clear()
            with pytest.raises(AssertionError):
                run()
            assert not commands and not records
        elif case == "manager_drift":
            assert commands == ["reload"]
        else:
            assert not commands
        return

    run()
    assert commands.count("timer_stop") == int(n == 1)
    assert commands.count("source_stop") == int(n < 4)
    assert commands.count("binding") == int(n < 6 or case == "binding_intent_old")
    assert commands.count("reload") == int(case != "reload_done")
    assert commands[-1] == "source_start"
    assert records[-1]["phase"] == prefix + "START_INTENT"


def test_native_retention_reconciliation_refuses_second_timer_stop(monkeypatch):
    calls = []
    monkeypatch.setattr(stage, "_native_retention_read",
                        lambda: ({}, {"ActiveState": "active"}, {}))
    monkeypatch.setattr(host, "_ctl", lambda *args: calls.append(args))
    with pytest.raises(RuntimeError, match="SUCCESSOR_NATIVE_EARLY_TIMER_UNKNOWN"):
        stage._native_retention_drain(lambda *a, **k: calls.append(a),
                                      deadline=0, expected_active=False)
    assert calls == []


def test_native_early_rollback_from_recorded_stopped_epoch():
    timer_intent, drained, stop_intent, gap = stage._NATIVE_EARLY_ACTIONS
    epoch, terminal = {"session": "candidate"}, {"session": "candidate", "last": 2}
    rows = [
        {"phase": "ROLLBACK_STOP_INTENT"}, {"phase": timer_intent}, {"phase": drained},
        {"phase": stop_intent, "epoch": epoch, "process": "200"},
        {"phase": gap, "epoch": terminal, "ended": "ended"},
        {"phase": "ROLLBACK_BINDING_INTENT"}, {"phase": "ROLLBACK_RELOAD_INTENT"},
    ]
    calls, records = [], []

    def forbidden(*args):
        pytest.fail("completed STOP/binding/reload must not be repeated")

    stage._native_continue_early(
        rows, new=False, guard=lambda: None, running=forbidden, timer_active=forbidden,
        drain=forbidden, verify_drained=lambda: None, stop=forbidden,
        prove_gap=lambda e: (terminal, "ended"), read_binding=lambda: b"prior",
        chosen=b"prior", other=b"candidate", switch=forbidden, reload_needed=lambda: False,
        reload=forbidden, verify_manager=lambda: None, start=lambda: calls.append("start"),
        record=lambda phase, **fields: records.append(phase),
    )
    assert records == ["ROLLBACK_START_INTENT"] and calls == ["start"]

def _native_rollback_forward_events():
    baseline, commit = "a" * 40, "b" * 40
    row = _native_sample_row()
    now = stage._native_time("2026-12-07T14:00:21+00:00")
    epoch = stage._native_sample(row, commit=baseline, now=now)
    ended = "2026-12-07T14:00:21+00:00"
    events = [
        {"phase": "ADMISSION"}, {"phase": "COMPONENT_PREPARED"},
        {"phase": "DEPLOY_STOP_INTENT"},
        {"phase": "NATIVE_RETENTION_TIMER_STOP_INTENT"},
        {"phase": "NATIVE_RETENTION_DRAINED"},
        {"phase": "NATIVE_EPOCH_STOP_INTENT", "epoch": epoch, "process": "100"},
        {"phase": "NATIVE_TERMINAL_GAP_PROVEN", "epoch": epoch, "ended": ended},
        {"phase": "DEPLOY_BINDING_INTENT"}, {"phase": "DEPLOY_RELOAD_INTENT"},
    ]
    return baseline, commit, epoch, ended, events


@pytest.mark.parametrize("count", [1, 2, 3])
def test_native_rollback_reuses_forward_gap_route(count):
    baseline, commit, epoch, ended, events = _native_rollback_forward_events()
    snapshot = {"kind": "STOPPED", "epoch": epoch, "ended": ended,
                "binding_sha256": stage.dep.digest(b"prior")}
    tail = [
        {"phase": "ROLLBACK_STOP_INTENT", "rollback_snapshot": snapshot},
        {"phase": "ROLLBACK_BINDING_INTENT"}, {"phase": "ROLLBACK_RELOAD_INTENT"},
    ]
    events.extend([{"phase": "COMPONENT_FAILURE_CAUSE:RuntimeError"},
                   {"phase": "COMPONENT_FAILURE_RECONCILED"}, *tail[:count]])
    assert stage._native_early_route(events, baseline=baseline, commit=commit) == (
        False, tail[:count],
    )
    if count == 3:
        assert stage._native_early_route(
            events + [{"phase": "ROLLBACK_START_INTENT"}], baseline=baseline, commit=commit,
        ) is None
        assert stage._native_resume_epoch(
            events + [{"phase": "ROLLBACK_START_INTENT"}], baseline=baseline, commit=commit,
        )[:4] == (False, epoch, ended, baseline)


@pytest.mark.parametrize("count", range(1, 8))
def test_native_running_rollback_route_starts_before_timer_stop(count):
    baseline, commit, _, _, events = _native_rollback_forward_events()
    events.extend([{"phase": "DEPLOY_START_INTENT"},
                   {"phase": "DEPLOY_IDENTITY_VERIFIED"},
                   {"phase": "COMPONENT_FAILURE_CAUSE:RuntimeError"},
                   {"phase": "COMPONENT_FAILURE_RECONCILED"}])
    tail = [
        {"phase": "ROLLBACK_STOP_INTENT", "rollback_snapshot": {"kind": "RUNNING"}},
        *({"phase": p} for p in stage._NATIVE_EARLY_ACTIONS),
        {"phase": "ROLLBACK_BINDING_INTENT"}, {"phase": "ROLLBACK_RELOAD_INTENT"},
    ]
    assert stage._native_early_route(
        events + tail[:count], baseline=baseline, commit=commit,
    ) == (False, tail[:count])


@pytest.mark.parametrize("initial", [b"prior", b"candidate"])
def test_native_reused_stop_rollback_uses_exact_initial_binding(initial):
    timer_intent, drained, stop_intent, gap = stage._NATIVE_EARLY_ACTIONS
    rows = [
        {"phase": "ROLLBACK_STOP_INTENT"}, {"phase": timer_intent}, {"phase": drained},
        {"phase": stop_intent, "epoch": {"session": "old"}},
        {"phase": gap, "epoch": {"session": "old"}, "ended": "ended"},
    ]
    disk, calls = initial, []

    def forbidden(*args):
        pytest.fail("prior physical STOP must not be repeated")

    def switch():
        nonlocal disk
        calls.append("binding")
        disk = b"prior"

    stage._native_continue_early(
        rows, new=False, guard=lambda: None, running=forbidden, timer_active=forbidden,
        drain=forbidden, verify_drained=lambda: None, stop=forbidden,
        prove_gap=lambda epoch: (epoch, "ended"), read_binding=lambda: disk,
        chosen=b"prior", other=b"candidate", initial_binding=initial, switch=switch,
        reload_needed=lambda: False, reload=forbidden, verify_manager=lambda: None,
        start=lambda: calls.append("start"), record=lambda *a, **k: None,
    )
    assert calls == (["binding"] if initial == b"candidate" else []) + ["start"]


@pytest.mark.parametrize("drift", ["none", "foreign_binding", "active_writer", "foreign_epoch"])
def test_native_reused_stop_rollback_adapter(monkeypatch, tmp_path, drift):
    import component_release_runtime as runtime

    boot = stage.Path("/proc/sys/kernel/random/boot_id")
    if not boot.exists():
        pytest.skip("Linux boot identity")
    baseline, commit, epoch, ended, events = _native_rollback_forward_events()
    prior = b"[Service]\nWorkingDirectory=/prior\nExecStart=/bin/python /prior/source.py\n"
    candidate = prior.replace(b"/prior", b"/candidate")
    snapshot = {"kind": "STOPPED", "epoch": epoch, "ended": ended,
                "binding_sha256": stage.dep.digest(prior)}
    events.extend([{"phase": "COMPONENT_FAILURE_CAUSE:RuntimeError"},
                   {"phase": "COMPONENT_FAILURE_RECONCILED"},
                   {"phase": "ROLLBACK_STOP_INTENT", "rollback_snapshot": snapshot}])
    route = stage._native_early_route(events, baseline=baseline, commit=commit)
    assert route is not None
    new, rows = route
    owner = stage.BindingOwner("MARKET_SOURCE", stage._NATIVE_UNIT, "market_source",
                               stage._NATIVE_ENTRY, "", None)
    timing = Mock()
    timing.receipt.return_value = {"test": True}
    proof = {
        "native_early_protocol": 1, "migrations": "NONE",
        "neighbors": {"neighbor.service": {"identity": "unchanged"}},
        "timing": timing.receipt(), "prior_process": {"pid": 100}, "prior_epoch": epoch,
        "boot_id": boot.read_text().strip(),
    }
    source, timer, job = _native_retention_fields()
    timer = {**timer, "ActiveState": "inactive", "SubState": "dead"}
    row = _native_sample_row()
    db = {
        "active_count": 0, "locks": int(drift == "active_writer"), "active": None,
        "previous": {**row["active"], "state": "GAP", "ended": ended},
        "previous_cursors": row["cursors"], "previous_publication": row["publication"],
    }
    if drift == "foreign_epoch":
        db["previous"]["session"] = "2" * 32
    monkeypatch.setattr(stage, "_next_monitor_neighbors", lambda owner: ("neighbor.service",))
    monkeypatch.setattr(host, "_neighbor_unit", lambda unit: proof["neighbors"][unit])
    monkeypatch.setattr(stage, "_native_retention_read", lambda: (source, timer, job))
    monkeypatch.setattr(stage, "_native_db", lambda *a, **k: db)
    monkeypatch.setattr(
        stage, "_unit_file", lambda path: b"foreign" if drift == "foreign_binding" else prior,
    )
    monkeypatch.setattr(host, "_unit", lambda unit: {
        "ActiveState": "inactive", "SubState": "dead", "MainPID": "0",
        "FragmentPath": str(owner.unit_path), "DropInPaths": "",
        "WorkingDirectory": "/prior",
        "ExecStart": ("{ path=/bin/python ; argv[]=/bin/python /prior/source.py ; "
                      "ignore_errors=no ; }"),
    })
    commands = []

    def ctl(*args):
        commands.append(args)
        if args[0] == "list-jobs":
            return ""
        if args[-1] == "--value":
            return "no"
        if args[-1] == "LoadState":
            return "User=cripta\nGroup=cripta\nLoadState=loaded\n"
        pytest.fail("unexpected systemd command")

    monkeypatch.setattr(host, "_ctl", ctl)
    monkeypatch.setattr(host, "_record", Mock())
    io = Mock()
    monkeypatch.setattr(runtime, "FullUnitComponentBindings", Mock(return_value=io))
    loaded = Mock(return_value={"pid": 101})
    checkpoint = Mock()

    def run():
        stage._resume_native_early(
            events=events, proof=proof, new=new, rows=rows, baseline=baseline, commit=commit,
            dependency=tmp_path, prior=prior, candidate=candidate, owner=owner,
            loaded_binding=loaded, verify_checkpoint=checkpoint,
            journal=tmp_path / "journal", timing=timing,
        )

    if drift != "none":
        with pytest.raises(RuntimeError):
            run()
        io.start_owned.assert_not_called()
        io.switch.assert_not_called()
        return
    run()
    io.start_owned.assert_called_once_with(candidate=False)
    io.switch.assert_not_called()
    io.reload.assert_not_called()
    assert [row["phase"] for row in events[-3:]] == [
        "ROLLBACK_BINDING_INTENT", "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT",
    ]
    assert all(call[0] in ("list-jobs", "show") for call in commands)

def _exit_window_fixture(new=True, stopped=False):
    prior, candidate = b"prior", b"candidate"
    before, after = (prior, candidate) if new else (candidate, prior)
    process = None if stopped else {"pid": 100, "pid_start_ticks": 10}
    identity = {"pid": 200, "pid_start_ticks": 20}
    prefix = stage._exit_window_prefix(new)
    snapshot = {"process": process, "binding_sha256": stage.dep.digest(before)}
    rows = [{"phase": prefix + "STOP_INTENT", "snapshot": snapshot}]
    if not stopped:
        rows.append({"phase": prefix + "STOP_COMMAND_INTENT"})
    rows.extend({"phase": prefix + p} for p in (
        "STOP_PROVEN", "BINDING_INTENT", "RELOAD_INTENT", "START_INTENT",
    ))
    rows.append({"phase": prefix + "START_PROVEN", "process": identity})
    return prior, candidate, before, after, process, identity, rows


@pytest.mark.parametrize("new", [True, False])
@pytest.mark.parametrize("count", range(1, 8))
def test_exit_resume_every_durable_boundary(new, count):
    prior, candidate, before, after, process, identity, full = _exit_window_fixture(new)
    rows = full[:count]
    active = count == 1 or count >= 6
    disk = after if count >= 4 else before
    stale = count < 5
    calls, records = [], []

    def running(selected):
        assert active
        assert selected == (new if count >= 6 or "start" in calls else not new)
        return identity if count >= 6 or "start" in calls else process

    def stopped():
        assert not active

    def stop():
        nonlocal active
        assert active
        calls.append("stop")
        active = False

    def switch(expected, desired):
        nonlocal disk
        assert not active and disk == expected
        calls.append("switch")
        disk = desired

    def reload():
        nonlocal stale
        calls.append("reload")
        stale = False

    def manager(selected):
        assert disk == (candidate if selected else prior)

    def start():
        nonlocal active
        assert not active and not stale and disk == after
        calls.append("start")
        active = True

    result = stage._exit_continue_window(
        rows, new=new, prior=prior, candidate=candidate, guard=lambda: None,
        disk=lambda: disk, running=running, stopped=stopped, stop=stop, switch=switch,
        reload_needed=lambda: stale, reload=reload, manager=manager, start=start,
        record=lambda phase, **fields: records.append({"phase": phase, **fields}),
    )
    assert result == identity
    assert calls.count("stop") == int(count == 1)
    assert calls.count("switch") == int(count < 4)
    assert calls.count("reload") == int(count < 5)
    assert calls.count("start") == int(count < 6)
    stage._exit_window(rows + records, new=new, prior=prior, candidate=candidate)


@pytest.mark.parametrize("written", [False, True])
def test_exit_resume_pending_cas(written):
    prior, candidate, before, after, _, identity, full = _exit_window_fixture()
    disk = after if written else before
    calls = []

    def switch(expected, desired):
        nonlocal disk
        assert expected == disk
        disk = desired
        calls.append("switch")

    def forbidden():
        pytest.fail("STOP must not be repeated")

    assert stage._exit_continue_window(
        full[:4], new=True, prior=prior, candidate=candidate, guard=lambda: None,
        disk=lambda: disk, running=lambda _: identity, stopped=lambda: None,
        stop=forbidden, switch=switch, reload_needed=lambda: True,
        reload=lambda: calls.append("reload"), manager=lambda _: None,
        start=lambda: calls.append("start"), record=lambda *a, **k: None,
    ) == identity
    assert calls == ([] if written else ["switch"]) + ["reload", "start"]


@pytest.mark.parametrize("fault", [
    "stop_unknown", "start_unknown", "foreign_binding", "unrecorded_binding",
    "verified_binding_drift", "process_drift", "guard_drift", "manager_drift",
    "wrong_order", "start_proof_drift",
])
def test_exit_resume_rejects_ambiguous_or_drifted_state(fault):
    prior, candidate, before, after, process, identity, full = _exit_window_fixture()
    count = {"stop_unknown": 2, "start_unknown": 6, "foreign_binding": 3,
             "unrecorded_binding": 3, "verified_binding_drift": 5,
             "process_drift": 1, "guard_drift": 1, "manager_drift": 5,
             "wrong_order": 3, "start_proof_drift": 7}[fault]
    rows = full[:count]
    if fault == "wrong_order":
        rows[-1] = {"phase": "SUCCESSOR_RELOAD_INTENT"}
    disk = after if count >= 5 else before
    if fault == "foreign_binding":
        disk = b"foreign"
    elif fault == "unrecorded_binding":
        disk = after
    elif fault == "verified_binding_drift":
        disk = before
    calls = []

    def guard():
        if fault == "guard_drift":
            raise RuntimeError("neighbor changed")

    def stopped():
        if fault == "stop_unknown":
            raise RuntimeError("STOP outcome unknown")

    def running(new):
        if fault == "start_unknown":
            raise RuntimeError("no selected live process")
        if fault in ("process_drift", "start_proof_drift"):
            return {"pid": 999}
        return identity if new else process

    def manager(new):
        if fault == "manager_drift":
            raise RuntimeError("manager drift")

    with pytest.raises(RuntimeError):
        stage._exit_continue_window(
            rows, new=True, prior=prior, candidate=candidate, guard=guard,
            disk=lambda: disk, running=running, stopped=stopped,
            stop=lambda: calls.append("stop"), switch=lambda *a: calls.append("switch"),
            reload_needed=lambda: False, reload=lambda: calls.append("reload"),
            manager=manager, start=lambda: calls.append("start"), record=lambda *a, **k: None,
        )
    assert calls == []


@pytest.mark.parametrize("count", range(1, 7))
def test_exit_rollback_reuses_stopped_predecessor(count):
    prior, candidate, _, _, _, identity, full = _exit_window_fixture(False, stopped=True)
    rows = full[:count]
    disk = prior if count >= 3 else candidate
    calls = []

    def forbidden():
        pytest.fail("already stopped predecessor cannot receive another STOP")

    def switch(expected, desired):
        nonlocal disk
        assert disk == expected
        disk = desired
        calls.append("switch")

    result = stage._exit_continue_window(
        rows, new=False, prior=prior, candidate=candidate, guard=lambda: None,
        disk=lambda: disk, running=lambda _: identity, stopped=lambda: None,
        stop=forbidden, switch=switch, reload_needed=lambda: False, reload=forbidden,
        manager=lambda _: None, start=lambda: calls.append("start"),
        record=lambda *a, **k: None,
    )
    assert result == identity
    assert calls == (["switch"] if count < 3 else []) + (["start"] if count < 5 else [])


@pytest.mark.parametrize("cut", [3, 4, 5, 7])
def test_exit_recovery_route_binds_rollback_to_forward_history(cut):
    prior, candidate, _, _, process, identity, full = _exit_window_fixture()
    header = [{"phase": "SUCCESSOR_ADMISSION"}]
    forward = full[:cut]
    rollback = {"process": identity if cut == 7 else None,
                "binding_sha256": stage.dep.digest(candidate if cut >= 4 else prior)}
    failure = {"phase": "SUCCESSOR_FORWARD_FAILED", "rollback_snapshot": rollback}
    assert stage._exit_recovery_route(
        header + forward, prior=prior, candidate=candidate, prior_identity=process,
    ) == (True, forward, full[0]["snapshot"])
    assert stage._exit_recovery_route(
        header + forward + [failure], prior=prior, candidate=candidate, prior_identity=process,
    ) == (False, [], rollback)
    tail = [{"phase": "SUCCESSOR_ROLLBACK_STOP_INTENT", "snapshot": rollback}]
    assert stage._exit_recovery_route(
        header + forward + [failure] + tail,
        prior=prior, candidate=candidate, prior_identity=process,
    ) == (False, tail, rollback)
    tail[0] = {**tail[0], "snapshot": {"process": None, "binding_sha256": "foreign"}}
    with pytest.raises(RuntimeError):
        stage._exit_recovery_route(
            header + forward + [failure] + tail,
            prior=prior, candidate=candidate, prior_identity=process,
        )


@pytest.mark.parametrize("cut", [1, 2, 6])
def test_exit_recovery_route_never_replays_unknown_command_as_rollback(cut):
    prior, candidate, _, _, process, _, full = _exit_window_fixture()
    events = [{"phase": "SUCCESSOR_ADMISSION"}, *full[:cut],
              {"phase": "SUCCESSOR_FORWARD_FAILED",
               "rollback_snapshot": {"process": None, "binding_sha256": stage.dep.digest(prior)}}]
    with pytest.raises(RuntimeError):
        stage._exit_recovery_route(
            events, prior=prior, candidate=candidate, prior_identity=process,
        )


def test_exit_pending_behavior_requires_same_start_proof():
    prior, candidate, _, _, process, identity, full = _exit_window_fixture()
    pending = {"phase": "SUCCESSOR_SELECTED_BEHAVIOR_PENDING", "evidence": {"process": identity}}
    terminal = {"phase": "COMPONENT_RUNTIME_ACCEPTED", "evidence": {"process": identity}}
    header = [{"phase": "SUCCESSOR_ADMISSION"}]
    assert stage._exit_recovery_route(
        header + full + [pending, pending, terminal],
        prior=prior, candidate=candidate, prior_identity=process,
    )[0] is True
    with pytest.raises(RuntimeError):
        stage._exit_recovery_route(
            header + full + [{**pending, "evidence": {"process": process}}],
            prior=prior, candidate=candidate, prior_identity=process,
        )

@pytest.mark.parametrize(("component", "prefix"), [
    ("EXIT", "exit-successor-"),
    ("ENTRY_OBSERVER", "observer-recovery-"),
    ("GATEWAY", "successor-activation-"),
])
def test_component_status_uses_owner_activation_journal(tmp_path, monkeypatch, component, prefix):
    activation = stage.dep.canonical({"operation": "ACTIVATE_SEALED_SUCCESSOR"})
    key = stage.dep.digest(activation)
    revision = "a" * 40
    request = stage.dep.canonical({
        "schema_version": 6, "operation": "STATUS_SEALED_COMPONENT",
        "component": component, "request_commit": revision, "request_sha256": key,
    })
    monkeypatch.setattr(stage, "_selected_successor_preparation", lambda *a, **k: ({}, b"plan"))
    monkeypatch.setattr(stage, "_successor_request",
                        lambda _: {"component": component, "source_commit": "b" * 40})
    monkeypatch.setattr(stage, "_COMPONENTS", tmp_path / "components")
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    unit = stage.registered_component_scope()[component][1][0]
    monkeypatch.setattr(host, "_unit", lambda _: {
        "Id": unit, "ActiveState": "inactive", "SubState": "dead",
        "MainPID": "0", "NRestarts": "0",
    })
    ctl = Mock(return_value="")
    monkeypatch.setattr(host, "_ctl", ctl)
    journal = tmp_path / (prefix + key + ".jsonl")
    content = b"\n".join(stage.dep.canonical(row) for row in [
        {"phase": "ADMISSION", "reviewed_main": revision, "request_sha256": key},
        {"phase": "OWNER_BINDING_INTENT"},
    ]) + b"\n"
    journal.write_bytes(content)
    (tmp_path / (prefix + key)).mkdir()
    result = stage._component_status_locked(
        request, reviewed_main="f" * 40, git_bytes=Mock(side_effect=[request, b"", activation]),
        state_root=tmp_path, backup_root=tmp_path, source_check=Mock(),
    )
    assert result["recorded_phase"] == "OWNER_BINDING_INTENT"
    assert result["journal_sha256"] == stage.dep.digest(content)
    assert result["backup_present"] and not result["activation_authority"]
    ctl.assert_called_once_with("list-jobs", "--no-legend", "--plain")


@pytest.mark.parametrize("boundary", [
    "stop", "switch", "reload", "start", "neighbor_drift", "rollback", "pending",
    "dependency_missing", "prior_missing", "resume_dependency_missing", "checkpoint_drift",
])
def test_exit_activation_crash_reconciliation_uses_saved_neighbors(tmp_path, monkeypatch, boundary):
    from types import SimpleNamespace

    boot = Path("/proc/sys/kernel/random/boot_id")
    if not boot.exists():
        pytest.skip("Linux boot identity")
    raw, prepared = b"activation", b"preparation"
    monkeypatch.setattr(stage, "_successor_request", lambda _: {})
    old, root = tmp_path / ("a" * 40), tmp_path / ("b" * 40)
    dependency = tmp_path / ("c" * 64)
    prior, candidate = b"prior", b"candidate"
    manifest = stage.dep.canonical({"source_sha256": "d" * 64})
    files = {"COMPONENT_MANIFEST.json": manifest}
    prior_plan = {"source_commit": old.name, "manifest_sha256": "1" * 64,
                  "payload_sha256": "2" * 64, "archive_sha256": "3" * 64,
                  "dependency_lock_sha256": "4" * 64}
    adapter = Mock()
    monkeypatch.setattr(stage, "_exit_successor_inputs", lambda *a, **k: (
        adapter, prior_plan, old, prior, root, files, candidate,
    ))
    monkeypatch.setattr(stage, "_verify_successor_prepared_receipt", Mock())
    monkeypatch.setattr(stage, "_sealed_successor_files", Mock())
    (tmp_path / ("successor-" + stage.dep.digest(prepared) + ".json")).write_bytes(
        b'{"prior_pid":100}',
    )
    state = {"active": True, "disk": prior, "manager": prior, "pid": 100,
             "neighbor": 700, "failed_once": False}
    calls = []

    def crash(action):
        if action == boundary and not state["failed_once"]:
            state["failed_once"] = True
            raise KeyboardInterrupt("test crash")
        if action == "switch" and boundary == "rollback" and not state["failed_once"]:
            state["failed_once"] = True
            raise RuntimeError("test failure after CAS")
        if action == "stop" and boundary == "neighbor_drift" and not state["failed_once"]:
            state["failed_once"] = True
            raise KeyboardInterrupt("test crash before neighbor drift")

    def identity():
        return {"pid": state["pid"], "n_restarts": int(state["pid"] == 100),
                "pid_start_ticks": state["pid"] * 10}

    def loaded(plan, dep, *, new, expected_restarts=0):
        assert new
        assert state["active"]
        assert state["disk"] == (candidate if plan["source_commit"] == root.name else prior)
        assert identity()["n_restarts"] == expected_restarts
        return identity()

    adapter.loaded.side_effect = loaded
    pending = [boundary == "pending"]

    def accept(plan, dep, *, new, started, check_unit, check_neighbors):
        assert check_unit()
        check_neighbors()
        deferred = pending.pop(0) if pending else False
        return {"pid": state["pid"], "runtime_behavior_verified": not deferred}

    adapter.accept.side_effect = accept

    def unit_fields():
        return {"MainPID": str(state["pid"]) if state["active"] else "0",
                "NRestarts": str(int(state["pid"] == 100 and state["active"])),
                "ActiveState": "active" if state["active"] else "inactive",
                "SubState": "running" if state["active"] else "dead",
                "NeedDaemonReload": "yes" if state["disk"] != state["manager"] else "no",
                "FragmentPath": str(stage._EXIT_OWNER.unit_path)}

    monkeypatch.setattr(stage, "_binding_unit", lambda _: unit_fields())
    monkeypatch.setattr(stage, "_unit_file", lambda _: state["disk"])
    monkeypatch.setattr(host, "_unit", lambda _: unit_fields())
    monkeypatch.setattr(host, "_neighbors", lambda *a: {"pid": state["neighbor"]})
    monkeypatch.setattr(stage, "_next_monitor_neighbors", lambda _: ("neighbor.service",))
    monkeypatch.setattr(host, "_neighbor_unit", lambda _: {"pid": state["neighbor"]})
    import component_release_runtime as runtime

    monkeypatch.setattr(runtime, "_full_unit_manager_matches",
                        lambda fields, desired: state["manager"] == desired)

    def ctl(*args):
        if args[0] == "list-jobs":
            return ""
        if args[0] == "show":
            return "LoadState=loaded\nUnitFileState=enabled\nJob=\n"
        if args[0] == "stop":
            assert state["active"]
            calls.append("stop")
            state["active"] = False
            crash("stop")
        elif args[0] == "daemon-reload":
            assert not state["active"]
            calls.append("reload")
            state["manager"] = state["disk"]
            crash("reload")
        elif args[0] == "start":
            assert not state["active"] and state["manager"] == state["disk"]
            calls.append("start")
            state["active"] = True
            state["pid"] += 100
            crash("start")
        else:
            pytest.fail("unexpected systemd operation")
        return ""

    def switch(owner, expected, desired):
        assert not state["active"] and state["disk"] == expected
        calls.append("switch")
        state["disk"] = desired
        crash("switch")

    monkeypatch.setattr(host, "_ctl", ctl)
    monkeypatch.setattr(stage, "_binding_replace", switch)
    # A source-only successor must not depend on the system backup at all.
    full_backup = Mock(side_effect=AssertionError("system backup must not be read"))
    monkeypatch.setattr(host, "_fresh_backup", full_backup)
    dependency_proof = Mock(return_value=dependency)
    monkeypatch.setattr(stage, "_verify_binding_dependency", dependency_proof)
    if boundary == "dependency_missing":
        dependency_proof.side_effect = RuntimeError("missing dependency fixture")
    if boundary == "prior_missing":
        adapter.verify_artifact.side_effect = RuntimeError("missing predecessor fixture")
    monkeypatch.setattr(host, "_syncdir", lambda _: None)
    monkeypatch.setattr(host, "_write", lambda path, data, *a: path.write_bytes(data))
    monkeypatch.setattr(host, "_protected", lambda path, **kw: SimpleNamespace(
        st_gid=0, st_mode=0o600, st_size=path.stat().st_size,
    ))

    def record(path, phase, **fields):
        with path.open("ab") as handle:
            handle.write(stage.dep.canonical({"phase": phase, **fields}) + b"\n")

    monkeypatch.setattr(host, "_record", record)

    def run():
        return stage._activate_exit_successor_locked(
            raw, {}, prepared, reviewed_main="f" * 40, git_bytes=lambda *a: raw,
            source_check=lambda: None, state_root=tmp_path, backup_root=tmp_path,
            dependency=dependency,
        )

    if boundary in ("dependency_missing", "prior_missing"):
        with pytest.raises(RuntimeError, match="missing"):
            run()
        assert not calls
    elif boundary in ("resume_dependency_missing", "checkpoint_drift"):
        # Stop completed but the response was lost; retain the exact journal.
        boundary_saved = boundary
        boundary = "stop"
        with pytest.raises(KeyboardInterrupt):
            run()
        boundary = boundary_saved
        assert calls == ["stop"]
        if boundary == "resume_dependency_missing":
            dependency_proof.side_effect = RuntimeError("missing dependency fixture")
            expected = "missing dependency"
        else:
            checkpoint = tmp_path / ("exit-successor-" + stage.dep.digest(raw)) / "backup.json"
            checkpoint.write_bytes(b"{}")
            expected = "SUCCESSOR_EXIT_CHECKPOINT_DRIFT"
        with pytest.raises(RuntimeError, match=expected):
            run()
        assert calls == ["stop"]
    elif boundary == "rollback":
        with pytest.raises(RuntimeError, match="SUCCESSOR_ROLLED_BACK"):
            run()
        assert run() == "COMPONENT_GENERATION_ROLLED_BACK"
        assert calls == ["stop", "switch", "switch", "start"]
        assert state["disk"] == prior and state["active"]
    elif boundary == "pending":
        assert run() == "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        assert run() == "COMPONENT_RUNTIME_ACCEPTED"
        assert calls == ["stop", "switch", "reload", "start"]
    else:
        with pytest.raises(KeyboardInterrupt):
            run()
        if boundary == "neighbor_drift":
            state["neighbor"] = 701
            with pytest.raises(RuntimeError, match="SUCCESSOR_EXIT_NEIGHBOR_DRIFT"):
                run()
            assert calls == ["stop"]
        else:
            assert run() == "COMPONENT_RUNTIME_ACCEPTED"
            assert calls == ["stop", "switch", "reload", "start"]
            assert run() == "COMPONENT_ALREADY_ACCEPTED"
            assert calls == ["stop", "switch", "reload", "start"]
    full_backup.assert_not_called()


@pytest.mark.parametrize("lost_step", ["stop", "verify_stopped", "start"])
def test_schema_successor_does_not_rollback_unknown_systemd_transition(lost_step):
    trace, hooks = _switch_hooks()
    original = hooks[lost_step]

    def lose_response():
        original()
        raise TimeoutError(lost_step)

    hooks[lost_step] = lose_response
    with pytest.raises(RuntimeError, match="SUCCESSOR_RECONCILIATION_REQUIRED"):
        stage._switch_prepared_successor(**hooks)
    assert trace.count(("stop",)) == 1
    assert ("record", "SUCCESSOR_ROLLBACK_STOP_INTENT") not in trace
    assert ("schema", "reverse") not in trace
    assert ("select", False) not in trace
    assert trace.count(("start",)) == (1 if lost_step == "start" else 0)
    assert trace[-1] == ("record", "SUCCESSOR_RECONCILIATION_REQUIRED")

def _ws_resume_event(phase, operation=None, sha=None, **extra):
    return {"phase": phase, **({"operation": operation, "sql_sha256": sha,
                               "actor": "postgres"} if operation else {}), **extra}


def _ws_resume_history():
    return [
        {"phase": "SUCCESSOR_ADMISSION", "ws_resume_protocol": 1},
        _ws_resume_event("SCHEMA_READ_INTENT", "check_prior", "p"),
        _ws_resume_event("SCHEMA_READ_VERIFIED", "check_prior", "p"),
        _ws_resume_event("SUCCESSOR_STOP_INTENT"),
        _ws_resume_event("SCHEMA_MUTATION_INTENT", "apply", "a"),
    ]


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("cut", range(4))
def test_ws_resume_phase_prefix(committed, cut):
    events = _ws_resume_history()
    if committed:
        events.append(_ws_resume_event("SCHEMA_TRANSACTION_COMMITTED", "apply", "a"))
    else:
        events.extend([
            _ws_resume_event("SCHEMA_OUTCOME_UNKNOWN", "apply", "a", reason="TimeoutExpired"),
            _ws_resume_event("SUCCESSOR_FORWARD_FAILED"),
            _ws_resume_event("SUCCESSOR_RECONCILIATION_REQUIRED", reason="SCHEMA_OUTCOME_UNKNOWN"),
        ])
    events.extend([_ws_resume_event("SCHEMA_READ_INTENT", "check_target", "t"),
                   _ws_resume_event("SCHEMA_READ_VERIFIED", "check_target", "t")])
    route = ["SUCCESSOR_BINDING_INTENT", "SUCCESSOR_RELOAD_INTENT", "SUCCESSOR_START_INTENT"]
    events.extend(_ws_resume_event(phase) for phase in route[:cut])
    assert stage._ws_resume_phases(
        events, prior_sha="p", apply_sha="a", target_sha="t",
    ) == route[:cut]


@pytest.mark.parametrize("tail", [
    [_ws_resume_event("SCHEMA_OUTCOME_UNKNOWN", "apply", "a",
                      reason="SCHEMA_ACTOR_OR_POLICY_DENIED")],
    [_ws_resume_event("SCHEMA_TRANSACTION_COMMITTED", "apply", "wrong")],
    [_ws_resume_event("SUCCESSOR_BINDING_INTENT")],
    [_ws_resume_event("SCHEMA_READ_INTENT", "check_target", "t"),
     _ws_resume_event("SCHEMA_READ_FAILED", "check_target", "t",
                      reason="SCHEMA_ACTOR_OR_POLICY_DENIED")],
    [_ws_resume_event("SCHEMA_READ_INTENT", "check_target", "t"),
     _ws_resume_event("SCHEMA_READ_VERIFIED", "check_target", "t"),
     _ws_resume_event("SUCCESSOR_ROLLBACK_STOP_INTENT")],
])
def test_ws_resume_rejects_denial_drift_and_rollback(tail):
    with pytest.raises(RuntimeError, match="WS_RESUME"):
        stage._ws_resume_phases(
            _ws_resume_history() + tail, prior_sha="p", apply_sha="a", target_sha="t",
        )


@pytest.mark.parametrize("cut", range(4))
def test_ws_resume_continues_without_replaying_mutations(cut):
    route = ["SUCCESSOR_BINDING_INTENT", "SUCCESSOR_RELOAD_INTENT", "SUCCESSOR_START_INTENT"]
    trace = []
    state = {"disk": b"new" if cut >= 1 else b"old", "reload": cut < 2, "running": cut == 3}

    def switch(before, after):
        assert state["disk"] == before
        state["disk"] = after
        trace.append("switch")

    def reload():
        state["reload"] = False
        trace.append("reload")

    def start():
        assert not state["running"]
        state["running"] = True
        trace.append("start")

    def stopped():
        assert not state["running"]

    def manager():
        assert state["disk"] == b"new" and not state["reload"]

    def running():
        assert state["running"]
        return 42

    assert stage._ws_continue_forward(
        route[:cut], prior=b"old", candidate=b"new", guard=lambda: None,
        verify_target=lambda: trace.append("read_target"), stopped=stopped,
        disk=lambda: state["disk"], switch=switch, reload_needed=lambda: state["reload"],
        reload=reload, manager=manager, start=start, running=running,
        fresh_backup=lambda: trace.append("backup"),
        record=lambda phase: trace.append(phase),
    ) == 42
    assert trace[0] == "read_target"
    assert trace.count("switch") == (1 if cut == 0 else 0)
    assert trace.count("reload") == (1 if cut < 2 else 0)
    assert trace.count("start") == (1 if cut < 3 else 0)


def test_ws_resume_target_read_failure_prevents_all_side_effects():
    action = Mock()
    with pytest.raises(RuntimeError, match="unknown schema"):
        stage._ws_continue_forward(
            [], prior=b"old", candidate=b"new", guard=lambda: None,
            verify_target=Mock(side_effect=RuntimeError("unknown schema")), stopped=lambda: None,
            disk=lambda: b"old", switch=action, reload_needed=lambda: True,
            reload=action, manager=action, start=action, running=action,
            fresh_backup=action, record=action,
        )
    action.assert_not_called()

def test_ws_resume_lost_start_response_requires_readback_not_second_start():
    events = _ws_resume_history() + [
        _ws_resume_event("SCHEMA_TRANSACTION_COMMITTED", "apply", "a"),
        _ws_resume_event("SCHEMA_READ_INTENT", "check_target", "t"),
        _ws_resume_event("SCHEMA_READ_VERIFIED", "check_target", "t"),
        _ws_resume_event("SUCCESSOR_BINDING_INTENT"),
        _ws_resume_event("SUCCESSOR_RELOAD_INTENT"),
        _ws_resume_event("SUCCESSOR_START_INTENT"),
        _ws_resume_event("SUCCESSOR_FORWARD_FAILED"),
        _ws_resume_event("SUCCESSOR_RECONCILIATION_REQUIRED", reason="START_OUTCOME_UNKNOWN"),
    ]
    phases = stage._ws_resume_phases(events, prior_sha="p", apply_sha="a", target_sha="t")
    action = Mock()
    with pytest.raises(RuntimeError, match="unknown start"):
        stage._ws_continue_forward(
            phases, prior=b"old", candidate=b"new", guard=lambda: None,
            verify_target=lambda: None, stopped=action, disk=lambda: b"new",
            switch=action, reload_needed=lambda: False, reload=action,
            manager=lambda: None, start=action,
            running=Mock(side_effect=RuntimeError("unknown start")),
            fresh_backup=action, record=action,
        )
    action.assert_not_called()
    with pytest.raises(RuntimeError, match="WS_RESUME_FORWARD_HISTORY"):
        stage._ws_resume_phases(events[:-1], prior_sha="p", apply_sha="a", target_sha="t")

def _ws_prior_plan(events):
    return stage._ws_prior_resume_phases(events, prior_sha="p", apply_sha="a",
                                        target_sha="t", reverse_sha="r")


def _ws_read(operation, digest):
    return [_ws_resume_event("SCHEMA_READ_INTENT", operation, digest),
            _ws_resume_event("SCHEMA_READ_VERIFIED", operation, digest)]


@pytest.mark.parametrize("cut", range(4))
def test_ws_prior_early_prefix(cut):
    events = _ws_resume_history()[:cut + 1]
    state = _ws_prior_plan(events)
    assert state.early
    assert state.stop_intent == (cut == 3)
    assert not state.reverse_intent and not state.start_intent


def _ws_rollback_history():
    return _ws_resume_history() + [
        _ws_resume_event("SCHEMA_TRANSACTION_COMMITTED", "apply", "a"),
        *_ws_read("check_target", "t"),
        _ws_resume_event("SUCCESSOR_BINDING_INTENT"),
        _ws_resume_event("SUCCESSOR_RELOAD_INTENT"),
        _ws_resume_event("SUCCESSOR_START_INTENT"),
        _ws_resume_event("SUCCESSOR_FORWARD_FAILED"),
        *_ws_read("check_target", "t"),
        _ws_resume_event("SUCCESSOR_ROLLBACK_STOP_INTENT"),
    ]


@pytest.mark.parametrize("tail,expected", [
    ([], (False, False, False, False)),
    ([_ws_resume_event("SUCCESSOR_ROLLBACK_BINDING_INTENT")], (True, False, False, False)),
    ([_ws_resume_event("SUCCESSOR_ROLLBACK_BINDING_INTENT"),
      _ws_resume_event("SCHEMA_MUTATION_INTENT", "reverse", "r")], (True, True, False, False)),
    ([_ws_resume_event("SUCCESSOR_ROLLBACK_BINDING_INTENT"),
      _ws_resume_event("SCHEMA_MUTATION_INTENT", "reverse", "r"),
      _ws_resume_event("SCHEMA_OUTCOME_UNKNOWN", "reverse", "r", reason="TimeoutExpired"),
      *_ws_read("check_prior", "p"),
      _ws_resume_event("SUCCESSOR_ROLLBACK_RELOAD_INTENT"),
      _ws_resume_event("SUCCESSOR_ROLLBACK_START_INTENT")], (True, True, True, True)),
])
def test_ws_prior_rollback_prefix(tail, expected):
    state = _ws_prior_plan(_ws_rollback_history() + tail)
    assert not state.early and state.stop_intent
    assert (state.binding_intent, state.reverse_intent, state.reload_intent,
            state.start_intent) == expected


@pytest.mark.parametrize("tail", [
    [_ws_resume_event("SCHEMA_MUTATION_INTENT", "reverse", "r")],
    [_ws_resume_event("SUCCESSOR_ROLLBACK_BINDING_INTENT"),
     _ws_resume_event("SCHEMA_MUTATION_INTENT", "reverse", "wrong")],
    [_ws_resume_event("SUCCESSOR_ROLLBACK_BINDING_INTENT"),
     _ws_resume_event("SCHEMA_MUTATION_INTENT", "reverse", "r"),
     _ws_resume_event("SCHEMA_OUTCOME_UNKNOWN", "reverse", "r",
                      reason="SCHEMA_ACTOR_OR_POLICY_DENIED")],
    [_ws_resume_event("SUCCESSOR_ROLLBACK_START_INTENT")],
])
def test_ws_prior_rollback_rejects_foreign_or_denied_transition(tail):
    with pytest.raises(RuntimeError, match="WS_PRIOR"):
        _ws_prior_plan(_ws_rollback_history() + tail)


def _ws_prior_hooks(*, initial_disk=b"old", live=False, target=False):
    trace = []
    actual = {"disk": initial_disk, "running": live, "target": target, "reload": True}

    def stopped():
        if actual["running"]:
            raise RuntimeError("unknown stop")

    def switch(before, after):
        assert actual["disk"] == before and not actual["running"]
        trace.append("switch")
        actual["disk"] = after

    def schema(op):
        trace.append(op)
        if op == "reverse":
            assert actual["target"] and not actual["running"]
            actual["target"] = False
        elif op == "check_target":
            assert actual["target"]
        elif op == "check_prior" and actual["target"]:
            raise RuntimeError("unknown reverse")

    def reload():
        trace.append("reload")
        actual["reload"] = False

    def start():
        assert not actual["running"] and actual["disk"] == b"old" and not actual["target"]
        trace.append("start")
        actual["running"] = True

    def running():
        if not actual["running"]:
            raise RuntimeError("unknown start")
        return 42

    def manager():
        assert actual["disk"] == b"old"

    hooks = dict(prior=b"old", candidate=b"new", guard=lambda: None,
                 stopped=stopped, original_running=lambda: actual["running"],
                 disk=lambda: actual["disk"], switch=switch, schema=schema,
                 reload_needed=lambda: actual["reload"], reload=reload, manager=manager,
                 start=start, running=running, fresh_backup=lambda: trace.append("backup"),
                 record=lambda phase: trace.append(phase))
    return trace, hooks


def test_ws_early_original_running_is_read_only():
    state = _ws_prior_plan(_ws_resume_history()[:4])
    trace, hooks = _ws_prior_hooks(live=True)
    assert stage._ws_continue_prior(state, **hooks) == 42
    assert trace == ["WS_EARLY_PRIOR_RESTORE_INTENT", "check_prior"]


def test_ws_early_stopped_prior_restart_never_applies_sql():
    state = _ws_prior_plan(_ws_resume_history()[:4])
    trace, hooks = _ws_prior_hooks()
    assert stage._ws_continue_prior(state, **hooks) == 42
    assert trace.count("start") == 1 and "reverse" not in trace and "check_target" not in trace


def test_ws_prior_missing_stop_intent_cannot_start():
    state = _ws_prior_plan(_ws_resume_history()[:3])
    trace, hooks = _ws_prior_hooks()
    with pytest.raises(RuntimeError, match="WS_PRIOR_NO_STOP_AUTHORITY"):
        stage._ws_continue_prior(state, **hooks)
    assert "start" not in trace and "reverse" not in trace


def test_ws_rollback_before_reverse_intent_continues_once():
    state = _ws_prior_plan(_ws_rollback_history())
    trace, hooks = _ws_prior_hooks(initial_disk=b"new", target=True)
    assert stage._ws_continue_prior(state, **hooks) == 42
    assert trace.count("reverse") == trace.count("start") == 1
    assert trace.index("SUCCESSOR_ROLLBACK_BINDING_INTENT") < trace.index("switch")
    assert trace.index("check_target") < trace.index("reverse") < trace.index("check_prior")


@pytest.mark.parametrize("target", [False, True])
def test_ws_unknown_reverse_is_never_reissued(target):
    state = _ws_prior_plan(_ws_rollback_history() + [
        _ws_resume_event("SUCCESSOR_ROLLBACK_BINDING_INTENT"),
        _ws_resume_event("SCHEMA_MUTATION_INTENT", "reverse", "r"),
    ])
    trace, hooks = _ws_prior_hooks(target=target)
    if target:
        with pytest.raises(RuntimeError, match="unknown reverse"):
            stage._ws_continue_prior(state, **hooks)
        assert "start" not in trace
    else:
        assert stage._ws_continue_prior(state, **hooks) == 42
        assert trace.count("start") == 1
    assert "reverse" not in trace and "switch" not in trace


@pytest.mark.parametrize("live", [False, True])
def test_ws_rollback_lost_start_is_readback_only(live):
    state = _ws_prior_plan(_ws_rollback_history() + [
        _ws_resume_event("SUCCESSOR_ROLLBACK_BINDING_INTENT"),
        _ws_resume_event("SCHEMA_MUTATION_INTENT", "reverse", "r"),
        _ws_resume_event("SCHEMA_TRANSACTION_COMMITTED", "reverse", "r"),
        *_ws_read("check_prior", "p"),
        _ws_resume_event("SUCCESSOR_ROLLBACK_RELOAD_INTENT"),
        _ws_resume_event("SUCCESSOR_ROLLBACK_START_INTENT"),
    ])
    trace, hooks = _ws_prior_hooks(live=live)
    if live:
        assert stage._ws_continue_prior(state, **hooks) == 42
    else:
        with pytest.raises(RuntimeError, match="unknown start"):
            stage._ws_continue_prior(state, **hooks)
    assert trace == ["check_prior"]


def test_ws_rollback_already_prior_binding_still_records_required_intent():
    state = _ws_prior_plan(_ws_rollback_history())
    trace, hooks = _ws_prior_hooks(initial_disk=b"old", target=True)
    assert stage._ws_continue_prior(state, **hooks) == 42
    assert "switch" not in trace
    assert trace.index("check_target") < trace.index("SUCCESSOR_ROLLBACK_BINDING_INTENT")
    assert trace.index("SUCCESSOR_ROLLBACK_BINDING_INTENT") < trace.index("reverse")


def test_ws_prior_terminal_retains_recorded_pid_and_invocation():
    evidence = {"pid": 42, "invocation_id": "a" * 32, "runtime_liveness_verified": True}
    events = _ws_resume_history()[:4] + [
        _ws_resume_event("WS_EARLY_PRIOR_RESTORE_INTENT"),
        *_ws_read("check_prior", "p"),
        _ws_resume_event("SUCCESSOR_ROLLBACK_VERIFIED", evidence=evidence),
        *_ws_read("check_prior", "p"),
    ]
    state = _ws_prior_plan(events)
    assert state.terminal and state.terminal_pid == 42
    assert state.terminal_invocation == "a" * 32
    trace, hooks = _ws_prior_hooks(live=True)
    assert stage._ws_continue_prior(state, **hooks) == 42
    assert trace == ["check_prior"]


def test_ws_prior_continuation_rejects_prior_read_denial():
    events = _ws_resume_history()[:4] + [
        _ws_resume_event("WS_EARLY_PRIOR_RESTORE_INTENT"),
        _ws_resume_event("SCHEMA_READ_INTENT", "check_prior", "p"),
        _ws_resume_event("SCHEMA_READ_FAILED", "check_prior", "p",
                         reason="SCHEMA_ACTOR_OR_POLICY_DENIED"),
    ]
    with pytest.raises(RuntimeError, match="WS_PRIOR_EARLY_HISTORY"):
        _ws_prior_plan(events)


def test_ws_prior_continuation_keeps_forward_unknown_start_fenced():
    events = _ws_rollback_history()
    failure = next(i for i, row in enumerate(events) if row["phase"] == "SUCCESSOR_FORWARD_FAILED")
    events.insert(failure + 1, _ws_resume_event("SUCCESSOR_RECONCILIATION_REQUIRED",
                                               reason="START_OUTCOME_UNKNOWN"))
    with pytest.raises(RuntimeError, match="WS_PRIOR"):
        _ws_prior_plan(events)

def _ws_file_request():
    return {"schema_version": 6, "operation": "PREPARE_SEALED_SUCCESSOR",
            "component": "RUNTIME_RECOVERY_SUPERVISOR", "source_commit": "a" * 40,
            "baseline_commit": "b" * 40, "dependency_digest": "c" * 64,
            "prior_manifest_sha256": "d" * 64, "prior_unit_sha256": "e" * 64,
            "prior_binding_main": "f" * 40, "prior_binding_request_sha256": "1" * 64}


def test_ws_file_and_historical_schema_requests_are_distinct():
    plan = _ws_file_request()
    assert stage._successor_request(stage.dep.canonical(plan)) == plan
    assert stage._file_successor_plan(plan)
    historical = {key: value for key, value in plan.items()
                  if not key.startswith("prior_binding_")}
    assert stage._successor_request(stage.dep.canonical(historical)) == historical
    assert not stage._file_successor_plan(historical)
    missing = dict(plan)
    del missing["prior_binding_main"]
    with pytest.raises(RuntimeError, match="SUCCESSOR_ORDINARY_REQUEST"):
        stage._successor_request(stage.dep.canonical(missing))
    owner = stage._OWNERS[plan["component"]]
    assert stage._file_successor_owner_matches(owner)
    assert stage._file_successor_owner_matches(stage._successor_owner(owner))


def _ws_current_sql():
    return (Path(__file__).resolve().parents[1] / stage._WS_SQL_PATH).read_bytes()


@pytest.mark.parametrize("granted", [False, True])
def test_ws_file_schema_check_is_read_only_and_preserves_migration_guard(granted):
    target = _ws_current_sql()
    old = target.replace(stage._WS_SQL_NEW_TTL.encode(), stage._WS_SQL_OLD_TTL.encode(), 1)
    old = old.replace(stage._WS_SQL_GRANT.encode(), b"", 1)
    source = target if granted else old
    plan = _ws_file_request()
    assert stage._ws_unchanged_schema_source(plan, lambda *args: source) == source
    guard = stage._ws_unchanged_schema_program(source)
    assert b"WS_SCHEMA_MIGRATION_FUNCTION_DRIFT" in guard
    assert b"WS_SCHEMA_MIGRATION_ACL_DRIFT" in guard
    assert b"WS_SCHEMA_MIGRATION_FINANCIAL_STATE" not in guard
    assert b"WS_SCHEMA_MIGRATION_FINANCIAL_STATE" in stage._ws_schema_programs(old, target)["apply"]
    programs = stage._ws_schema_programs(old, target)
    assert b"WS_SCHEMA_MIGRATION_FINANCIAL_STATE" in programs["reverse"]
    assert b"CREATE OR REPLACE FUNCTION" not in guard
    assert b"GRANT SELECT" not in guard


def test_ws_file_schema_change_cannot_enter_file_route():
    source = _ws_current_sql()
    plan = _ws_file_request()
    with pytest.raises(RuntimeError, match="WS_FILE_SCHEMA_DELTA"):
        stage._ws_unchanged_schema_source(
            plan,
            lambda _, ref: source if ref.startswith(plan["baseline_commit"]) else source + b" ",
        )


@pytest.mark.parametrize("operation", ["apply", "reverse", "check_prior", "check_target"])
def test_ws_identical_schema_does_not_admit_migration_operations(monkeypatch, operation):
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    source = _ws_current_sql()
    run = Mock()
    monkeypatch.setattr(stage.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="SUCCESSOR_SQL_DELTA"):
        stage._run_ws_schema_program(source, source, operation, record=Mock())
    run.assert_not_called()


def test_ws_file_schema_read_only_transaction(monkeypatch):
    source = _ws_current_sql()
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(stage, "_require_ws_migration_capabilities", lambda: None)
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b"", b""))
    monkeypatch.setattr(stage.subprocess, "run", run)
    record = Mock()
    digest = stage._run_ws_schema_program(source, source, "check_unchanged", record=record)
    sql = run.call_args.kwargs["input"]
    assert sql.startswith(b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\n"
                          b"SET TRANSACTION READ ONLY;\n")
    assert digest == stage.dep.digest(sql)
    assert [call.args[0] for call in record.call_args_list] == [
        "SCHEMA_READ_INTENT", "SCHEMA_READ_VERIFIED",
    ]


@pytest.mark.parametrize("intent,reason", [("STOP", "STOP_OUTCOME_UNKNOWN"),
                                         ("START", "START_OUTCOME_UNKNOWN")])
def test_ws_file_systemd_fence_only_normalizes_exact_outcome(intent, reason):
    rows = [{"phase": "SUCCESSOR_ADMISSION"}, {"phase": "SUCCESSOR_" + intent + "_INTENT"},
            {"phase": "SUCCESSOR_FORWARD_FAILED"},
            {"phase": "SUCCESSOR_RECONCILIATION_REQUIRED", "reason": reason}]
    assert stage._ws_file_reconciled_history(rows) == rows[:2]
    rows[-1]["reason"] = "EXPLICIT_POLICY_DENIAL"
    with pytest.raises(RuntimeError, match="WS_FILE_RECONCILIATION_HISTORY"):
        stage._ws_file_reconciled_history(rows)


def _ws_file_status(technical_state, ttl):
    stamp = int(stage.time.time() * 1000)
    release = "f" * 40
    evidence = {
        "status": "OBSERVE_ONLY", "release": release,
        "units": {str(i): {"dispatch": False} for i in range(10)},
        "sub_ws_technical": (
            {"state": "NO_LATCH", "release": release} if technical_state == "NO_LATCH"
            else {
                "state": technical_state, "reason": "UNCHANGED",
                "exchange_mutation": False, "gate_change": False, "owner_arm_change": False,
            }
        ),
    }
    if ttl is not None:
        evidence["technical_heartbeat_max_age_seconds"] = ttl
        evidence["sub_ws_liveness"] = {"max_age_seconds": ttl, "activation_authority": False}
    return {"file_mtime_ms": stamp, "release": release, "journal_sha256": "e" * 64,
            "evidence": evidence}


@pytest.mark.parametrize("state", ["BLOCKED", "NO_LATCH", "RECOVERED"])
@pytest.mark.parametrize("ttl", [None, 60])
def test_ws_file_observes_same_technical_state_without_claiming_recovery(state, ttl):
    baseline = _ws_file_status(state, ttl)
    row = json.loads(json.dumps(baseline))
    assert stage._ws_file_observation(row, baseline, started=stage.time.time() - 1,
                                      previous=0) == row["file_mtime_ms"]
    row["journal_sha256"] = "c" * 64
    with pytest.raises(RuntimeError, match="WS_FILE_OBSERVATION_DRIFT"):
        stage._ws_file_observation(row, baseline, started=stage.time.time() - 1, previous=0)


@pytest.mark.parametrize("defect", [
    "missing_release", "wrong_release", "extra_field", "mutation", "state_changed",
    "blocked_missing_flag", "recovered_missing_flag", "baseline_wrong_release", "dispatch",
])
def test_ws_file_observation_rejects_invalid_no_latch_or_recovery(defect):
    state = ("BLOCKED" if defect == "blocked_missing_flag"
             else "RECOVERED" if defect == "recovered_missing_flag" else "NO_LATCH")
    baseline = _ws_file_status(state, 60)
    row = json.loads(json.dumps(baseline))
    technical = row["evidence"]["sub_ws_technical"]
    if defect == "missing_release":
        del technical["release"]
    elif defect == "wrong_release":
        technical["release"] = "a" * 40
    elif defect == "extra_field":
        technical["owner_arm_change"] = False
    elif defect == "mutation":
        technical["exchange_mutation"] = True
    elif defect == "state_changed":
        row["evidence"]["sub_ws_technical"] = _ws_file_status(
            "BLOCKED", 60,
        )["evidence"]["sub_ws_technical"]
    elif defect in ("blocked_missing_flag", "recovered_missing_flag"):
        del technical["gate_change"]
    elif defect == "baseline_wrong_release":
        baseline["evidence"]["sub_ws_technical"]["release"] = "a" * 40
    else:
        row["evidence"]["units"]["0"]["dispatch"] = True
    with pytest.raises(
        RuntimeError, match="WS_FILE_OBSERVATION_DRIFT|SUCCESSOR_OBSERVATION_DISPATCH",
    ):
        stage._ws_file_observation(row, baseline, started=stage.time.time() - 1, previous=0)


def test_ws_file_observation_refuses_new_activation_or_ttl_drift():
    baseline = _ws_file_status("NO_LATCH", 60)
    row = json.loads(json.dumps(baseline))
    row["evidence"]["sub_ws_liveness"]["activation_authority"] = True
    with pytest.raises(RuntimeError, match="WS_FILE_OBSERVATION_CONTRACT"):
        stage._ws_file_observation(row, baseline, started=stage.time.time() - 1, previous=0)
    row = json.loads(json.dumps(baseline))
    row["evidence"]["technical_heartbeat_max_age_seconds"] = 8
    with pytest.raises(RuntimeError, match="WS_FILE_OBSERVATION_CONTRACT"):
        stage._ws_file_observation(row, baseline, started=stage.time.time() - 1, previous=0)

def _research_file_request(component):
    return {**_ws_file_request(), "component": component, "research_idle_digest": "9" * 64}


@pytest.mark.parametrize("component", ["JOB_INTAKE", "JOB_RUNNER"])
def test_research_file_successor_requires_reviewed_idle_inventory(component):
    plan = _research_file_request(component)
    assert stage._successor_request(stage.dep.canonical(plan)) == plan
    assert stage._file_successor_plan(plan)
    for invalid in (None, "", "g" * 64):
        with pytest.raises(RuntimeError, match="SUCCESSOR"):
            stage._successor_request(stage.dep.canonical({
                **plan, "research_idle_digest": invalid,
            }))
    missing = dict(plan)
    del missing["research_idle_digest"]
    with pytest.raises(RuntimeError, match="SUCCESSOR_ORDINARY_REQUEST"):
        stage._successor_request(stage.dep.canonical(missing))


def test_research_file_request_does_not_extend_other_owners():
    with pytest.raises(RuntimeError, match="SUCCESSOR_ORDINARY_REQUEST"):
        stage._successor_request(stage.dep.canonical(_research_file_request("BYBIT_LATENCY")))


@pytest.mark.parametrize("component", ["JOB_INTAKE", "JOB_RUNNER"])
def test_research_file_source_preserves_child_interpreter(component):
    owner = stage._OWNERS[component]
    source = (Path(__file__).resolve().parents[1] / owner.entry).read_bytes()
    stage._research_successor_source(owner, source)
    if component == "JOB_RUNNER":
        with pytest.raises(RuntimeError, match="SUCCESSOR_RESEARCH_CHILD"):
            stage._research_successor_source(
                owner, source.replace(b'"/usr/bin/python3"', b'"python"'),
            )


def _research_successor_rows():
    return [{"phase": "SUCCESSOR_ADMISSION"}, {"phase": "SUCCESSOR_STOP_INTENT"}]


def _research_successor_quiesce(phase, *, pid=99, digest="9" * 64, ticks="123"):
    return {"phase": phase, "pid": pid, "start_ticks": ticks,
            "idle_inventory_sha256": digest}


@pytest.mark.parametrize("cut", [0, 1, 2])
def test_research_successor_pending_stop_preserves_quiesce_evidence(cut):
    aux = [_research_successor_quiesce("RESEARCH_QUIESCE_INTENT"),
           _research_successor_quiesce("RESEARCH_QUIESCENT")]
    rows = _research_successor_rows() + aux[:cut]
    normal, pending = stage._research_successor_history(rows, digest="9" * 64, prior_pid=99)
    assert normal == _research_successor_rows()
    assert pending is not None and pending.proven is (cut == 2)
    assert pending.intent == (aux[0] if cut else None)


@pytest.mark.parametrize("bad", [
    _research_successor_quiesce("RESEARCH_QUIESCE_INTENT", pid=100),
    _research_successor_quiesce("RESEARCH_QUIESCE_INTENT", digest="8" * 64),
    _research_successor_quiesce("RESEARCH_QUIESCENT"),
    {"phase": "SUCCESSOR_BINDING_INTENT"},
])
def test_research_successor_rejects_unproven_stop_or_foreign_pid(bad):
    with pytest.raises(RuntimeError, match="SUCCESSOR_RESEARCH"):
        stage._research_successor_history(
            _research_successor_rows() + [bad], digest="9" * 64, prior_pid=99,
        )


def test_research_successor_quiesce_readback_precedes_binding():
    rows = _research_successor_rows() + [
        _research_successor_quiesce("RESEARCH_QUIESCE_INTENT"),
        _research_successor_quiesce("RESEARCH_QUIESCENT"),
        {"phase": "SUCCESSOR_BINDING_INTENT"},
    ]
    normal, pending = stage._research_successor_history(rows, digest="9" * 64, prior_pid=99)
    assert normal == _research_successor_rows() + [{"phase": "SUCCESSOR_BINDING_INTENT"}]
    assert pending is None


def test_research_successor_lost_stop_response_is_not_new_stop_authority():
    rows = _research_successor_rows() + [
        _research_successor_quiesce("RESEARCH_QUIESCE_INTENT"),
        _research_successor_quiesce("RESEARCH_QUIESCENT"),
        {"phase": "SUCCESSOR_FORWARD_FAILED"},
        {"phase": "SUCCESSOR_RECONCILIATION_REQUIRED", "reason": "STOP_OUTCOME_UNKNOWN"},
    ]
    normal, pending = stage._research_successor_history(rows, digest="9" * 64, prior_pid=99)
    assert normal == _research_successor_rows()
    assert pending is not None and pending.proven

@pytest.mark.parametrize("component", ["JOB_INTAKE", "JOB_RUNNER"])
def test_research_file_successor_cas_requires_idle_and_stopped(monkeypatch, component):
    owner = stage._OWNERS[component]
    replace = Mock()
    idle = Mock()
    monkeypatch.setattr(stage, "_binding_replace", replace)
    monkeypatch.setattr(stage, "_research_idle_inventory", idle)
    with pytest.raises(RuntimeError, match="SUCCESSOR_RESEARCH_INVENTORY"):
        stage._sealed_successor_unit_replace(owner, b"prior", b"new", template=b"template")
    idle.assert_not_called()
    replace.assert_not_called()
    monkeypatch.setattr(stage, "_binding_unit", lambda _: {
        "MainPID": "11", "ActiveState": "active", "SubState": "running",
    })
    with pytest.raises(RuntimeError, match="SUCCESSOR_RESEARCH_STOP_UNVERIFIED"):
        stage._sealed_successor_unit_replace(
            owner, b"prior", b"new", template=b"template", research_idle_digest="9" * 64,
        )
    idle.assert_called_once_with("9" * 64)
    replace.assert_not_called()
    monkeypatch.setattr(stage, "_binding_unit", lambda _: {
        "MainPID": "0", "ActiveState": "inactive", "SubState": "dead",
    })
    stage._sealed_successor_unit_replace(
        owner, b"prior", b"new", template=b"template", research_idle_digest="9" * 64,
    )
    replace.assert_called_once_with(owner, b"prior", b"new")

@pytest.mark.parametrize("component", sorted(stage.registered_component_scope()))
def test_permanent_release_controller_admits_every_registered_owner(component):
    plan = {**_ws_file_request(), "component": component}
    if component in stage._RESEARCH_OWNERS:
        plan["research_idle_digest"] = "9" * 64
    if component == "EXIT":
        plan.update(
            preinitial_market_observation_sha256="c" * 64,
            preinitial_market_source_commit="d" * 40,
            preinitial_market_artifact_digest="e" * 64,
            preinitial_market_dependency_digest="f" * 64,
        )
    raw = stage.dep.canonical(plan)
    assert stage._successor_request(raw) == plan
    selection = {
        "schema_version": 6, "operation": "ACTIVATE_SEALED_SUCCESSOR",
        "component": component, "prepare_commit": "a" * 40,
        "prepare_request_sha256": stage.dep.digest(raw),
        "prepare_receipt_sha256": "e" * 64,
    }
    assert stage._successor_activation_request(stage.dep.canonical(selection)) == selection
    status = {
        "schema_version": 6, "operation": "STATUS_SEALED_COMPONENT",
        "component": component, "request_commit": "b" * 40,
        "request_sha256": stage.dep.digest(stage.dep.canonical(selection)),
    }
    assert stage._component_status_request(stage.dep.canonical(status)) == status
    _, units = stage.registered_component_scope()[component]
    assert len(units) == (2 if component == "PRIVATE_RUNTIME" else 1)
    assert all(unit.endswith(".service") for unit in units)
    if component in stage._OWNERS:
        assert stage._file_successor_plan(plan)

def _ws_status_chain_fixture(tmp_path, monkeypatch):
    old_sql, new_sql = _schema_fixture()
    plan = json.loads(_activation_fixture()[1])
    plan["prior_unit_sha256"] = stage.dep.digest(b"prior")
    prepared = stage.dep.canonical(plan)
    receipt = stage._successor_prepared_receipt(
        prepared, manifest=b"manifest", candidate_unit=b"unit", prior_pid=123,
    )
    selection = {**_activation_fixture()[0],
                 "prepare_request_sha256": stage.dep.digest(prepared),
                 "prepare_receipt_sha256": stage.dep.digest(receipt)}
    raw = stage.dep.canonical(selection)
    key = stage.dep.digest(raw)
    base = "successor-activation-" + key
    manifest_sha = stage.dep.digest(b"manifest")
    state, backups = tmp_path / "state", tmp_path / "backup"
    state.mkdir()
    backups.mkdir()
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    check_sha = stage.dep.digest(
        b"SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;\nSET TRANSACTION READ ONLY;\n"
        + stage._ws_schema_programs(old_sql, new_sql)["check_prior"]
    )
    mains = ["1" * 40, "2" * 40, "3" * 40]

    def git(operation, *args):
        if operation == "merge-base":
            return b""
        assert operation == "show"
        revision, path = args[0].split(":", 1)
        if path == stage._REQUEST:
            return raw
        if path == stage._WS_SQL_PATH:
            return old_sql if revision == plan["baseline_commit"] else new_sql
        return revision.encode()

    def write(index, suffix, rows, **fields):
        backup = backups / (base + suffix)
        backup.mkdir(exist_ok=True)
        for name, data in (("manifest.json", b"manifest"), ("prior.service", b"prior"),
                           ("candidate.service", b"unit"), ("preparation.json", receipt)):
            (backup / name).write_bytes(data)
        header = {"phase": "SUCCESSOR_ADMISSION", "reviewed_main": mains[index],
                  "request_sha256": key, "prepare_request_sha256": stage.dep.digest(prepared),
                  "manifest_sha256": manifest_sha, "prior_pid": 123, "backup": str(backup),
                  **fields}
        path = state / (base + suffix + ".jsonl")
        path.write_bytes(b"".join(stage.dep.canonical(row) + b"\n" for row in [header, *rows]))
        return stage.dep.digest(path.read_bytes()), backup, path

    def status(*, public=False):
        if not public:
            return stage._ws_status_attempt_chain(
                raw=raw, prepared=prepared, selection=selection, plan=plan,
                reviewed_main="4" * 40, git_bytes=git, state_root=state,
                backup_root=backups, manifest_sha=manifest_sha,
            )
        request = stage.dep.canonical({
            "schema_version": 6, "operation": "STATUS_SEALED_COMPONENT",
            "component": plan["component"], "request_commit": mains[0],
            "request_sha256": key,
        })
        components = tmp_path / "components"
        monkeypatch.setattr(stage, "_COMPONENTS", components)
        owner = stage._OWNERS[plan["component"]]
        root = components / owner.root_name / "releases" / plan["source_commit"]
        root.mkdir(parents=True, exist_ok=True)
        (root / "COMPONENT_MANIFEST.json").write_bytes(b"manifest")

        def status_git(operation, *args):
            if operation == "show" and args[0] == "4" * 40 + ":" + stage._REQUEST:
                return request
            prepare_path = selection["prepare_commit"] + ":" + stage._REQUEST
            if operation == "show" and args[0] == prepare_path:
                return prepared
            return git(operation, *args)

        monkeypatch.setattr(host, "_unit", lambda _: {
            "MainPID": "0", "ActiveState": "inactive", "SubState": "dead", "NRestarts": "0",
        })
        ctl = Mock(return_value="")
        monkeypatch.setattr(host, "_ctl", ctl)
        mutate = Mock(side_effect=AssertionError("STATUS must not mutate"))
        monkeypatch.setattr(stage, "_run_ws_schema_program", mutate)
        monkeypatch.setattr(stage, "_ws_actor_repair_evidence", mutate)
        monkeypatch.setattr(host, "_write", mutate)
        monkeypatch.setattr(host, "_record", mutate)
        result = stage._component_status_locked(
            request, reviewed_main="4" * 40, git_bytes=status_git,
            state_root=state, backup_root=backups, source_check=Mock(),
        )
        ctl.assert_called_once_with("list-jobs", "--no-legend", "--plain")
        mutate.assert_not_called()
        assert result["runtime_behavior"] == "NOT_CHECKED_HERE"
        assert result["activation_authority"] is False
        return result

    read = {"phase": "SCHEMA_READ_INTENT", "at": "now", "actor": "postgres",
            "operation": "check_prior", "sql_sha256": check_sha}
    failure = {"phase": "SCHEMA_READ_FAILED", "at": "now", "operation": "check_prior",
               "sql_sha256": check_sha, "returncode": 1}
    initial, _, _ = write(0, "", [read, failure])
    return status, write, initial, read, failure, key


def test_ws_status_selects_exact_retry_not_stale_initial(tmp_path, monkeypatch):
    status, write, initial, read, failure, _ = _ws_status_chain_fixture(tmp_path, monkeypatch)
    assert [row["attempt"] for row in status()] == ["initial"]
    retry, _, _ = write(
        1, ".retry-1", [read, {**failure, "reason": "SCHEMA_ACTOR_OR_POLICY_DENIED"}],
        prior_read_failure_journal_sha256=initial,
    )
    rows = status()
    assert [row["attempt"] for row in rows] == ["initial", "retry-1"]
    assert rows[-1]["journal_sha256"] == retry
    assert rows[-1]["reviewed_main"] == "2" * 40
    public = status(public=True)
    assert public["effective_attempt"] == "retry-1"
    assert public["journal_sha256"] == retry
    assert public["attempts"] == rows and public["backup_present"]


@pytest.mark.parametrize("defect", ["link", "receipt", "truncated", "orphan"])
def test_ws_status_never_falls_back_from_unverified_retry(tmp_path, monkeypatch, defect):
    status, write, initial, read, failure, _ = _ws_status_chain_fixture(tmp_path, monkeypatch)
    _, backup, journal = write(
        1, ".retry-1", [read, failure],
        prior_read_failure_journal_sha256="0" * 64 if defect == "link" else initial,
    )
    if defect == "receipt":
        (backup / "preparation.json").write_bytes(b"unrelated")
    if defect == "truncated":
        journal.write_bytes(journal.read_bytes().rstrip(b"\n"))
    if defect == "orphan":
        journal.unlink()
    with pytest.raises(RuntimeError, match="COMPONENT_STATUS|SUCCESSOR_ACTIVATION_RECEIPT"):
        status()


def test_ws_status_actor_repair_is_exact_historical_lineage(tmp_path, monkeypatch):
    status, write, initial, read, failure, key = _ws_status_chain_fixture(tmp_path, monkeypatch)
    retry, _, _ = write(
        1, ".retry-1", [read, {**failure, "reason": "SCHEMA_ACTOR_OR_POLICY_DENIED"}],
        prior_read_failure_journal_sha256=initial,
    )
    proof = {**stage._WS_ACTOR_REPAIR, "request_sha256": key,
             "first_failure_sha256": initial, "denial_sha256": retry,
             "recovery_journal_sha256": stage.dep.digest(b"recovery")}
    monkeypatch.setattr(stage, "_WS_ACTOR_REPAIR", proof)
    final, backup, _ = write(
        2, ".actor-repair-1", [{"phase": "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"}],
        prior_read_failure_journal_sha256=initial, prior_actor_denial_sha256=retry,
        management_receipt_seal_sha256=proof["management_seal"],
    )
    (backup / "prior_recovery_journal.json").write_bytes(b"recovery")
    actor = {**proof, "reviewed_main": "3" * 40,
             "sql_executed": False, "activation_authority": False}
    (backup / "migration_actor_repair.json").write_bytes(stage.dep.canonical(actor))
    rows = status()
    assert [row["attempt"] for row in rows] == ["initial", "retry-1", "actor-repair-1"]
    assert rows[-1]["journal_sha256"] == final
    assert rows[-1]["recorded_phase"] == "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"
    public = status(public=True)
    assert public["effective_attempt"] == "actor-repair-1"
    assert public["recorded_phase"] == "SUCCESSOR_SELECTED_BEHAVIOR_PENDING"
    assert public["journal_sha256"] == final
    (backup / "migration_actor_repair.json").write_bytes(stage.dep.canonical({
        **actor, "activation_authority": True,
    }))
    with pytest.raises(RuntimeError, match="COMPONENT_STATUS_ACTOR_REPAIR_RECEIPT"):
        status()



def test_gateway_preparation_nonce_selects_new_immutable_receipt_only():
    plan = dict(schema_version=6, operation="PREPARE_SEALED_SUCCESSOR", component="GATEWAY",
                source_commit="a"*40, baseline_commit="b"*40, dependency_digest="c"*64,
                prior_manifest_sha256="d"*64, prior_unit_sha256="e"*64,
                prior_binding_main="f"*40, prior_binding_request_sha256="1"*64)
    raw = stage.dep.canonical(plan)
    changed = stage.dep.canonical({**plan, "preparation_nonce": "2"*64})
    assert stage._successor_request(raw) == plan
    assert stage._successor_request(changed)["preparation_nonce"] == "2"*64
    assert stage.dep.digest(raw) != stage.dep.digest(changed)
    for row in ({**plan, "component": "EXIT", "preparation_nonce": "2"*64},
                {**plan, "preparation_nonce": "../other"}):
        with pytest.raises(RuntimeError, match="SUCCESSOR_"):
            stage._successor_request(stage.dep.canonical(row))



@pytest.mark.parametrize("fault", ["none", "active", "callback"])
def test_preinitial_successor_uses_only_fixed_locked_admission(tmp_path, monkeypatch, fault):
    selection, _, _ = _activation_fixture()
    selection.update(component="ENTRY_OBSERVER", preinitial_observation_sha256="7"*64)
    raw = stage.dep.canonical(selection)
    plan = {"component": "ENTRY_OBSERVER", "dependency_digest": "d"*64,
            "observer_successor_mode": "RUNNING"}
    lock = tmp_path / "lock"
    lock.touch()
    state, backup = tmp_path / "state", tmp_path / "backup"
    state.mkdir()
    backup.mkdir()
    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    monkeypatch.setattr(stage, "_selected_successor_preparation", Mock(
        return_value=(selection, b"prepared"),
    ))
    monkeypatch.setattr(stage, "_successor_request", Mock(return_value=plan))
    monkeypatch.setattr(stage, "_verify_binding_dependency", Mock(return_value=tmp_path))
    monkeypatch.setattr(host, "_registry_transition_required", Mock(return_value=fault == "active"))
    normal = Mock(side_effect=AssertionError("active registry route forbidden"))
    monkeypatch.setattr(host, "_run_registry_successor_locked", normal)
    mechanical = Mock(return_value="COMPONENT_RUNTIME_ACCEPTED")
    monkeypatch.setattr(stage, "_activate_sealed_successor_locked", mechanical)
    fixed_admission = Mock()

    def fixed(*args, **kw):
        assert args[:4] == (raw, selection, b"prepared", plan)
        kw["source_check"]()
        assert os.fstat(kw["lock_fd"]).st_ino == lock.stat().st_ino
        return kw["actuate"](None, fixed_admission, preinitial=True)

    controller = Mock(side_effect=fixed)
    monkeypatch.setattr(host, "_run_preinitial_successor_locked", controller)
    args = dict(reviewed_main="a"*40, git_bytes=Mock(return_value=raw), source_check=Mock(),
                state_root=state, backup_root=backup, lock_path=lock)
    if fault != "none":
        if fault == "callback":
            args["observer_admission"] = Mock()
        with pytest.raises(RuntimeError, match="SUCCESSOR_PREINITIAL_AUTHORITY_SCOPE"):
            stage.activate_sealed_successor(raw, **args)
        controller.assert_not_called()
        mechanical.assert_not_called()
    else:
        assert stage.activate_sealed_successor(raw, **args) == "COMPONENT_RUNTIME_ACCEPTED"
        assert mechanical.call_args.kwargs["preinitial"] is True
        assert mechanical.call_args.kwargs["observer_admission"] is fixed_admission
    normal.assert_not_called()


def test_activation_recovery_uses_execution_identity_for_registry_loader(
    tmp_path, monkeypatch,
):
    """A retained old claim must not load registry modules from its old tree."""
    selection, prepared, _ = _activation_fixture()
    selection["component"] = "GATEWAY"
    raw = stage.dep.canonical(selection)
    execution_main, request_main = "a" * 40, "b" * 40
    plan = {"component": "GATEWAY", "dependency_digest": "d" * 64}
    lock = tmp_path / "lock"
    lock.touch()
    state, backup = tmp_path / "state", tmp_path / "backup"
    state.mkdir()
    backup.mkdir()

    monkeypatch.setattr(stage.os, "geteuid", lambda: 0)
    monkeypatch.setattr(host, "_protected", lambda path, **kw: path.stat())
    monkeypatch.setattr(stage, "_selected_successor_preparation", Mock(
        return_value=(selection, prepared),
    ))
    monkeypatch.setattr(stage, "_successor_request", Mock(return_value=plan))
    monkeypatch.setattr(stage, "_verify_binding_dependency", Mock(return_value=tmp_path))
    monkeypatch.setattr(host, "_registry_transition_required", Mock(return_value=True))
    registry = Mock(return_value="COMPONENT_RUNTIME_ACCEPTED")
    monkeypatch.setattr(host, "_run_registry_successor_locked", registry)

    def git_bytes(command, *args):
        if command == "show":
            return raw
        if command == "merge-base":
            return b""
        raise AssertionError((command, args))

    identity_token = host._JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.set(request_main)
    try:
        assert stage.activate_sealed_successor(
            raw, reviewed_main=execution_main, git_bytes=git_bytes,
            source_check=Mock(), state_root=state, backup_root=backup, lock_path=lock,
            registry_evidence=object(),
        ) == "COMPONENT_RUNTIME_ACCEPTED"
    finally:
        host._JOB_ACTIVATION_REQUEST_REVIEWED_MAIN.reset(identity_token)

    assert registry.call_args.kwargs["reviewed_main"] == execution_main
    assert registry.call_args.kwargs["request_reviewed_main"] == request_main
    assert registry.call_args.kwargs["source_check"] is not None


def test_job_owner_vocabulary_matches_existing_registered_physical_scope():
    from component_release_job import REGISTERED_COMPONENTS

    scope = stage.registered_component_scope()
    assert frozenset(scope) == REGISTERED_COMPONENTS
    assert len(scope) == 23 and sum(len(units) for _, units in scope.values()) == 24


@pytest.mark.parametrize("component", ["ENTRY_MAIN", "ENTRY_SUB"])
def test_entry_reader_unit_uses_only_exact_component_delivery(component):
    from dataclasses import replace

    owner = stage._TRADING_ENTRY_OWNERS[component]
    template = (Path(__file__).resolve().parents[1] / owner.prior_fixture).read_bytes()
    root = stage._COMPONENTS / owner.root_name / "releases" / ("a" * 40)
    dep = stage._COMPONENTS / "dependencies" / ("b" * 64)
    old = stage.owner_binding(owner, template, root, dep)
    assert b"LoadCredential" not in old
    selected = replace(owner, local_sources=(
        "src/bybit_workbench/__init__.py", stage._ENTRY_READER_SOURCE,
    ), entry_reader_delivery=True)
    unit = stage.owner_binding(selected, template, root, dep)
    directive = (
        "LoadCredentialEncrypted=registry-reader-password:"
        + stage._ENTRY_READER_CREDENTIAL_PATHS[component] + "\n"
    ).encode()
    assert unit.count(directive) == 1
    assert unit.replace(directive, b"") == old
    other = "ENTRY_MAIN" if component == "ENTRY_SUB" else "ENTRY_SUB"
    assert stage._ENTRY_READER_ROLES[other].encode() not in unit
    assert stage._file_successor_owner_matches(selected)
    with pytest.raises(RuntimeError, match="ENTRY_READER_UNIT_CREDENTIAL_DRIFT"):
        stage._entry_reader_unit(selected, old.replace(
            b"[Service]\n", b"[Service]\nLoadCredential=foreign:/tmp/foreign\n",
        ))
    with pytest.raises(RuntimeError, match="ENTRY_READER_UNIT_SCOPE"):
        stage._entry_reader_unit(
            replace(selected, unit=stage._TRADING_ENTRY_OWNERS[other].unit), old,
        )
    with pytest.raises(RuntimeError, match="ENTRY_READER_UNIT_SCOPE"):
        stage._entry_reader_unit(replace(selected, local_sources=()), old)


@pytest.mark.parametrize("component", ["ENTRY_MAIN", "ENTRY_SUB"])
@pytest.mark.parametrize("outcome", ["pass", "nonzero", "wrong_output", "timeout", "wrong_scope"])
def test_entry_registry_preflight_fails_closed_before_switch(monkeypatch, component, outcome):
    calls = []
    prior = {
        "component_id": component, "release_id": "artifact-" + "a" * 64,
        "source_commit": "a" * 40, "artifact_digest": "a" * 64,
        "dependency_closure_digest": "d" * 64,
    }
    candidate = {**prior, "source_commit": "b" * 40,
                 "artifact_digest": "b" * 64, "release_id": "artifact-" + "b" * 64}
    if outcome == "wrong_scope":
        candidate["component_id"] = "GATEWAY"

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(command[0], 35)
        return SimpleNamespace(
            returncode=1 if outcome == "nonzero" else 0,
            stdout=(b"unexpected\n" if outcome == "wrong_output"
                    else b"ENTRY_REGISTRY_AUTH_PREFLIGHT=PASS\n"),
            stderr=b"must not propagate diagnostics",
        )

    monkeypatch.setattr(stage.subprocess, "run", run)
    args = dict(candidate=candidate, prior=prior, generation_id="lineage-test")
    if outcome == "pass":
        stage._entry_registry_preflight(**args)
    else:
        with pytest.raises(RuntimeError) as exc:
            stage._entry_registry_preflight(**args)
        assert "must not propagate" not in str(exc.value)
    if outcome == "wrong_scope":
        assert not calls
        return
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command[0] == "/usr/bin/systemd-run"
    assert (
        "--unit=cripta-entry-registry-preflight-"
        + component.removeprefix("ENTRY_").lower()
        in command
    )
    assert "--property=User=cripta" in command
    assert "--property=RestrictAddressFamilies=AF_UNIX" in command
    assert (
        "--property=LoadCredentialEncrypted=registry-reader-password:"
        + stage._ENTRY_READER_CREDENTIAL_PATHS[component]
        in command
    )
    assert kwargs["timeout"] == 35 and kwargs["capture_output"] is True
    assert set(kwargs["env"]) == {"PATH", "LANG"}
    assert json.loads(command[-1]) == args
    assert not any(arg in ("stop", "restart", "daemon-reload") for arg in command)

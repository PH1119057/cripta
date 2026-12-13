"""Stable no-argument management update target and recovery admission."""
from __future__ import annotations

import json

import pytest

from operations.infrastructure import management_controller_closure_865 as rail


def test_current_target_is_reviewed_main_not_bootstrap(monkeypatch):
    old, new, tree, reviewed = "a"*40, "b"*40, "c"*40, "d"*40
    evidence = {"commit": new, "tree": tree, "reviewed": reviewed, "pr": 963,
                "observed": [new, tree], "checks": {"scope": "success", "quality": "success"}}
    calls = []
    material = {path: path.encode() for path, _, _ in rail.FILES}
    monkeypatch.setattr(rail, "_verified_main_evidence", lambda _: evidence)
    monkeypatch.setattr(rail, "_verify_source_head", lambda *a: calls.append(a))

    def git(*args):
        calls.append(args)
        if args[0] == "merge-base":
            return b""
        path = args[-1]
        mode = next(m for p, _, m in rail.FILES if p == path)
        return (("100755" if mode & 0o111 else "100644") + " blob "
                + rail.blob(material[path]) + "\t" + path + "\n").encode()

    monkeypatch.setattr(rail, "git", git)
    monkeypatch.setattr(rail, "source_material", lambda *a: material)
    assert rail._current_management_target({"commit": old}, {}) == (new, tree, reviewed, material)
    assert ("merge-base", "--is-ancestor", old, new) in calls
    evidence["checks"]["quality"] = "failure"
    with pytest.raises(rail.Blocked, match="REQUIRED_CI_NOT_PASS"):
        rail._current_management_target({"commit": old}, {})
    evidence["checks"]["quality"] = "success"
    evidence["observed"] = [old, tree]
    with pytest.raises(rail.Blocked, match="MANAGEMENT_REVIEW_IDENTITY"):
        rail._current_management_target({"commit": old}, {})


def test_unresolved_other_generation_blocks_new_target(tmp_path, monkeypatch):
    monkeypatch.setattr(rail, "BACKUPS", tmp_path)
    monkeypatch.setattr(rail, "directory", lambda *a: None)
    old = tmp_path / ("management-closure-update-865-" + "a"*40)
    old.mkdir()
    monkeypatch.setattr(rail, "last_event", lambda _: "EXCHANGE_INTENT")
    with pytest.raises(rail.Blocked, match="MANAGEMENT_PRIOR_OUTCOME_RECONCILE_FIRST"):
        rail._unresolved_management_updates("b"*40)
    rail._unresolved_management_updates("a"*40)
    monkeypatch.setattr(rail, "last_event", lambda _: "ROLLED_BACK")
    rail._unresolved_management_updates("b"*40)


def test_source_only_main_does_not_relabel_or_reinstall(tmp_path, monkeypatch):
    old, new, tree, reviewed = "a"*40, "b"*40, "c"*40, "d"*40
    material = {path: path.encode() for path, _, _ in rail.FILES}
    marker = {"management_controller_commit": old}
    monkeypatch.setattr(rail, "BACKUPS", tmp_path)
    monkeypatch.setattr(rail, "_current_management_target",
                        lambda *_: (new, tree, reviewed, material))
    monkeypatch.setattr(rail, "read_exact", lambda *_: json.dumps(marker).encode())
    monkeypatch.setattr(rail, "prior_material", lambda _: material)
    monkeypatch.setattr(rail, "closure_material", lambda _: material)
    monkeypatch.setattr(rail, "verify_prior", lambda *a: None)
    monkeypatch.setattr(rail, "git", lambda *a: b"")
    monkeypatch.setattr(rail, "verify_controller_imports", lambda _: None)

    def forbidden(*a, **kw):
        pytest.fail("unchanged closure must not be reinstalled")

    monkeypatch.setattr(rail, "update_existing", forbidden)
    assert rail._permanent_update({"commit": old}, {}, 107) == marker



@pytest.fixture
def launcher_pair(tmp_path, monkeypatch):
    live, stage, backups = (tmp_path / n for n in ("live", "stage", "backups"))
    for path in (live, stage, backups):
        path.mkdir()
    old, new, tree, reviewed = "a"*40, "b"*40, "c"*40, "d"*40
    material = {path: path.encode() for path, _, _ in rail.FILES}
    for path, commit, permanent in ((live, old, False), (stage, new, True)):
        (path / "controller.py").write_bytes(commit.encode())
        seal = {"commit": commit, "tree": tree, "reviewed_head": reviewed,
                "blobs": {}, "installer_blob": rail.blob(commit.encode()), "ci_pass": True}
        if permanent:
            seal["schema_version"] = 3
        (path / "SOURCE_MANIFEST.json").write_bytes(rail.canonical(seal))
    marker = tmp_path / "marker.json"
    marker.write_text(json.dumps({"management_controller_commit": old}))
    monkeypatch.setattr(rail, "LAUNCH", live)
    monkeypatch.setattr(rail, "LAUNCH_STAGE", stage)
    monkeypatch.setattr(rail, "BACKUPS", backups)
    monkeypatch.setattr(rail, "MARKER", marker)
    monkeypatch.setattr(rail, "directory", lambda *a: None)
    monkeypatch.setattr(rail, "read_exact", lambda path, *_: path.read_bytes())
    monkeypatch.setattr(rail, "inactive", lambda: None)
    monkeypatch.setattr(rail, "snapshot", lambda: {"neighbor": "unchanged"})
    monkeypatch.setattr(rail, "git", lambda *a: a[-1].split(":")[0].encode())
    monkeypatch.setattr(rail, "source_material", lambda *a: material)
    monkeypatch.setattr(rail, "_current_management_target",
                        lambda *_: (new, tree, reviewed, material))
    monkeypatch.setattr(rail, "_verify_source_head", lambda *a: None)
    monkeypatch.setattr(rail, "verify_prior", lambda *a: None)
    monkeypatch.setattr(rail, "prior_material", lambda _: material)
    monkeypatch.setattr(rail, "closure_material", lambda _: material)

    def write(path, raw, *_):
        path.write_bytes(raw)

    def exchange(left, right):
        temp = tmp_path / "exchange"
        left.rename(temp)
        right.rename(left)
        temp.rename(right)

    monkeypatch.setattr(rail, "write", write)
    monkeypatch.setattr(rail, "replace_marker", write)
    monkeypatch.setattr(rail, "syncdir", lambda *_: None)
    monkeypatch.setattr(rail, "exchange_directories", exchange)
    return live, stage, backups, old, new


def test_promote_sealed_launcher_without_worker_or_controller_update(launcher_pair):
    live, stage, backups, old, new = launcher_pair
    proof = rail._promote_permanent_launcher(107)
    assert proof["state"] == "MANAGEMENT_LAUNCHER_PROMOTED"
    assert not proof["controller_updated"] and not proof["worker_restarted"]
    assert (live / "controller.py").read_bytes() == new.encode()
    assert (stage / "controller.py").read_bytes() == old.encode()
    assert rail.last_event(backups / ("management-launcher-promotion-" + new)) == "COMMITTED"
    rail._reconcile_launcher_promotion(107)


@pytest.mark.parametrize("point", ["before_exchange", "after_exchange"])
def test_launcher_promotion_crash_reconciles_exact_generations(launcher_pair, point):
    live, stage, backups, old, new = launcher_pair

    class Crash(BaseException):
        pass

    def fault(at):
        if at == point:
            raise Crash()

    with pytest.raises(Crash):
        rail._promote_permanent_launcher(107, fault=fault)
    if point == "before_exchange":
        assert (live / "controller.py").read_bytes() == old.encode()
        rail._promote_permanent_launcher(107)
    else:
        assert (live / "controller.py").read_bytes() == new.encode()
        rail._reconcile_launcher_promotion(107)
    assert (live / "controller.py").read_bytes() == new.encode()
    assert (stage / "controller.py").read_bytes() == old.encode()
    assert rail.last_event(backups / ("management-launcher-promotion-" + new)) == "COMMITTED"


def test_launcher_promotion_rejects_tampered_stage(launcher_pair):
    live, stage, _, old, _ = launcher_pair
    (stage / "controller.py").write_bytes(b"unexpected")
    with pytest.raises(rail.Blocked, match="LAUNCH_SEAL"):
        rail._promote_permanent_launcher(107)
    assert (live / "controller.py").read_bytes() == old.encode()


def test_v4_promotion_preserves_prior_generation_and_rejects_unrelated_scope(
    launcher_pair, monkeypatch,
):
    live, stage, backups, old, new = launcher_pair
    legacy = stage.with_name("retained-v2")
    legacy.mkdir()
    (legacy / "evidence").write_bytes(b"retained")
    monkeypatch.setattr(rail, "LAUNCH_STAGE_V4", stage)
    monkeypatch.setattr(rail, "LAUNCH_STAGE", legacy)
    for path, version in ((live, 3), (stage, 4)):
        manifest = path / "SOURCE_MANIFEST.json"
        row = json.loads(manifest.read_bytes())
        row["schema_version"] = version
        manifest.write_bytes(rail.canonical(row))
    monkeypatch.setattr(rail, "_update_scope", lambda *a: frozenset({"wrong"}))
    with pytest.raises(rail.Blocked, match="LAUNCH_V4_MANAGEMENT_SCOPE"):
        rail._promote_permanent_launcher(107, stage=stage)
    assert (live / "controller.py").read_bytes() == old.encode()
    monkeypatch.setattr(rail, "_update_scope", lambda *a: frozenset({rail._unit_source()}))
    result = rail._promote_permanent_launcher(107, stage=stage)
    assert result["state"] == "MANAGEMENT_LAUNCHER_PROMOTED"
    assert (live / "controller.py").read_bytes() == new.encode()
    assert (stage / "controller.py").read_bytes() == old.encode()
    assert (legacy / "evidence").read_bytes() == b"retained"
    assert rail.last_event(backups / ("management-launcher-promotion-" + new)) == "COMMITTED"
    rail._reconcile_launcher_promotion(107, stage=stage)


@pytest.mark.parametrize("interrupt", [False, True])
def test_v5_promotion_preserves_v4_and_only_admits_reviewed_job_closure(
    launcher_pair, monkeypatch, interrupt,
):
    live, stage, backups, old, new = launcher_pair
    legacy = stage.with_name("retained-v3")
    legacy.mkdir()
    (legacy / "evidence").write_bytes(b"retained")
    monkeypatch.setattr(rail, "LAUNCH_STAGE_V5", stage)
    monkeypatch.setattr(rail, "LAUNCH_STAGE", legacy)
    for path, version in ((live, 4), (stage, 5)):
        manifest = path / "SOURCE_MANIFEST.json"
        row = json.loads(manifest.read_bytes())
        row["schema_version"] = version
        manifest.write_bytes(rail.canonical(row))
    monkeypatch.setattr(rail, "_update_scope", lambda *a: frozenset({rail._unit_source()}))
    with pytest.raises(rail.Blocked, match="LAUNCH_V5_MANAGEMENT_SCOPE"):
        rail._promote_permanent_launcher(107, stage=stage)
    assert (live / "controller.py").read_bytes() == old.encode()
    monkeypatch.setattr(rail, "_update_scope", lambda *a: rail.JOB_UPDATE_FILES)

    class Crash(BaseException):
        pass

    def fault(at):
        if interrupt and at == "after_exchange":
            raise Crash()

    if interrupt:
        with pytest.raises(Crash):
            rail._promote_permanent_launcher(107, stage=stage, fault=fault)
    else:
        result = rail._promote_permanent_launcher(107, stage=stage)
        assert not result["controller_updated"] and not result["worker_restarted"]
    rail._reconcile_launcher_promotion(107, stage=stage)
    assert (live / "controller.py").read_bytes() == new.encode()
    assert (stage / "controller.py").read_bytes() == old.encode()
    assert (legacy / "evidence").read_bytes() == b"retained"
    assert rail.last_event(backups / ("management-launcher-promotion-" + new)) == "COMMITTED"

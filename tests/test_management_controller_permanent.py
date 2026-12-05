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

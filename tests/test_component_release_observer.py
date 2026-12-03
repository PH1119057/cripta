"""Retained Observer adapter selection and scoped whole-unit rollback."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
observer = importlib.import_module("component_release_observer")
runtime = importlib.import_module("component_release_runtime")


def test_reviewed_observer_request_only_retained_owner():
    path = (Path(__file__).resolve().parents[1] /
            "operations/infrastructure/component_release_observer_request.json")
    plan = observer.parse_observer_request(path.read_bytes())
    assert plan["component"] == "ENTRY_OBSERVER"
    for patch in (
        {"component": "PRIVATE_RUNTIME"}, {"payload": "f" * 40},
        {"retained_journal_sha256": "a" * 64}, {"source_session": "../etc"},
        {"command": "arbitrary"},
    ):
        with pytest.raises(RuntimeError, match="OBSERVER_"):
            observer.parse_observer_request(json.dumps({**plan, **patch}).encode())


def test_observer_whole_unit_binding_only_exact_unit(tmp_path, monkeypatch):
    old, new = b"[Service]\nold\n", b"[Service]\nnew\n"
    monkeypatch.setattr(observer.historical, "build_unit", lambda data: new if data == old else b"")
    monkeypatch.setattr(runtime.os, "geteuid", lambda: 0)
    actor = observer.ObserverUnitBindings(
        commit=observer.retained.PAYLOAD, old=old, new=new,
        preflight=lambda: {}, loaded_check=lambda *_: None,
        signed_check=lambda: None, neighbor_check=lambda _: None,
    )
    path = tmp_path / observer._UNIT
    path.write_bytes(old)
    monkeypatch.setattr(actor, "_path", lambda unit: path)
    monkeypatch.setattr(actor, "_read", lambda target: target.read_bytes())
    monkeypatch.setattr(actor, "prove_stopped", lambda: None)
    # Synthetic systemd directory is modeled as root-owned even on an
    # unprivileged CI runner. Actual file replacement and fsync still run.
    lstat = Path.lstat

    def root_parent(target):
        info = lstat(target)
        if target == tmp_path:
            return SimpleNamespace(st_mode=info.st_mode & ~0o022, st_uid=0)
        return info

    monkeypatch.setattr(Path, "lstat", root_parent)
    actor.switch(to_candidate=True)
    assert path.read_bytes() == new
    actor.switch(to_candidate=False)
    assert path.read_bytes() == old
    with pytest.raises(RuntimeError, match="OBSERVER_UNIT_SCOPE"):
        observer.ObserverUnitBindings._path("postgresql.service")


def test_observer_requires_private_terminal_acceptance():
    source = (Path(__file__).resolve().parents[1] /
              "operations/infrastructure/component_release_host.py").read_text()
    assert source.index('if last["phase"] == "COMPONENT_RELEASE_COMMITTED":') < source.index(
        "adapter.run_observer_release("
    ) < source.index('\"OBSERVER_REQUIRES_PRIVATE_ACCEPTANCE\"')
    assert "historical.run_once(" not in (
        Path(observer.__file__).read_text()
    )
    assert "historical._register(" not in Path(observer.__file__).read_text()

"""Durable generation journal tests; all files live in the test temp directory."""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
host = importlib.import_module("component_release_host")
runtime = importlib.import_module("component_release_runtime")


def journal(tmp_path, monkeypatch):
    # Real file/fsync/append operations in temp scope; only test ownership
    # differs from the production root actor.
    def write(path, data, gid, mode):
        with path.open("xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        path.chmod(mode)

    class Info:
        def __init__(self, value):
            self.st_gid = 0
            self.st_mode = value.st_mode
            self.st_size = value.st_size

    monkeypatch.setattr(host, "_write", write)
    monkeypatch.setattr(host, "_protected", lambda path, **kw: Info(path.lstat()))
    return host.ComponentGenerationJournal(tmp_path, b"exact request")


def test_generation_ledger_is_append_only(tmp_path, monkeypatch):
    j = journal(tmp_path, monkeypatch)
    admission = {"commit": "candidate", "prior": "old"}
    j.create(admission)
    prior = j.path.read_bytes()
    j.record("GENERATION_SELECTION_INTENT")
    assert j.path.read_bytes().startswith(prior)
    j.record("GENERATION_BINDING_INTENT")
    j.record("GENERATION_RELOAD_INTENT")
    j.record("GENERATION_SELECTED")
    j.record("GENERATION_ACTIVATION_DEFERRED:UPSTREAM_NOT_READY")
    actual, events = j.read()
    assert actual == admission
    assert runtime.generation_progress([r["phase"] for r in events]).selected_committed
    with pytest.raises(RuntimeError, match="ALREADY_PRESENT"):
        j.create(admission)
    before = j.path.read_bytes()
    with pytest.raises(runtime.ComponentTransitionBlocked):
        j.record("GENERATION_RUNTIME_ACCEPTED")
    assert j.path.read_bytes() == before


def test_generation_ledger_rejects_tamper_and_partial_write(tmp_path, monkeypatch):
    j = journal(tmp_path, monkeypatch)
    j.create({"commit": "candidate"})
    j.record("GENERATION_SELECTION_INTENT")
    original = j.path.read_bytes()
    rows = [json.loads(line) for line in original.splitlines()]
    rows[0]["admission"]["commit"] = "foreign"
    j.path.write_bytes(b"".join(host._json(row) + b"\n" for row in rows))
    with pytest.raises(RuntimeError, match="JOURNAL_CHAIN"):
        j.read()
    j.path.write_bytes(original[:-1])
    with pytest.raises(RuntimeError, match="JOURNAL_TRUNCATED"):
        j.read()


def test_generation_rollback_terminal_order():
    start = ["GENERATION_SELECTION_INTENT", "GENERATION_BINDING_INTENT",
             "GENERATION_RELOAD_INTENT", "GENERATION_SELECTED",
             "GENERATION_START_INTENT", "GENERATION_LOADED",
             "GENERATION_ROLLBACK_CAUSE:TECHNICAL_REGRESSION"]
    assert runtime.generation_progress(start).rollback_started
    assert not runtime.generation_progress(start).rolled_back
    with pytest.raises(runtime.ComponentTransitionBlocked):
        runtime.generation_progress(start + ["GENERATION_SELECTED"])
    phases = start + [
        "GENERATION_ROLLBACK_STOP_INTENT", "GENERATION_ROLLBACK_BINDING_INTENT",
        "GENERATION_ROLLBACK_RELOAD_INTENT", "GENERATION_ROLLBACK_START_INTENT",
        "GENERATION_ROLLBACK_IDENTITY_VERIFIED", "GENERATION_ROLLBACK_SCOPE_VERIFIED",
        "GENERATION_ROLLBACK_VERIFIED",
    ]
    assert runtime.generation_progress(phases).rolled_back
    with pytest.raises(runtime.ComponentTransitionBlocked):
        runtime.generation_progress(phases + ["GENERATION_LOADED"])


def test_generation_repin_only_before_unresolved_start_or_loaded():
    start = ["GENERATION_SELECTION_INTENT", "GENERATION_BINDING_INTENT",
             "GENERATION_SELECTED"]
    repin = "GENERATION_EPOCH_REPINNED"
    assert runtime.generation_progress(start + [repin]).selected_committed
    for phase in ("GENERATION_START_INTENT", "GENERATION_LOADED"):
        with pytest.raises(runtime.ComponentTransitionBlocked):
            runtime.generation_progress(start + [phase, repin])
    recovered = start + ["GENERATION_START_INTENT",
                         "GENERATION_START_RECONCILED:UPSTREAM_NOT_READY", repin]
    progress = runtime.generation_progress(recovered)
    assert not progress.start_intent_exists and progress.failed_start_reconciled

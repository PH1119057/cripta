"""Verified package, selected generation and operational readiness are distinct."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
host = importlib.import_module("component_release_host")
observer = importlib.import_module("component_release_observer")


def test_existing_stage_reuses_exact_original_request(tmp_path, monkeypatch):
    old, main, raw = "a" * 40, "b" * 40, b"request"
    (tmp_path / "COMPONENT_MANIFEST.json").write_text(json.dumps({"controller_commit": old}))
    monkeypatch.setattr(observer, "_protected", lambda *a, **kw: a[0].lstat())
    calls = []

    def git(*args):
        calls.append(args)
        return raw

    assert observer._existing_stage_main(tmp_path, raw, main, git) == old
    assert calls == [("merge-base", "--is-ancestor", old, main),
                     ("show", old + ":" + observer._REQUEST)]
    with pytest.raises(RuntimeError, match="EXISTING_STAGE_REQUEST_DRIFT"):
        observer._existing_stage_main(tmp_path, b"other", main, git)


def test_known_terminal_gap_is_not_current_epoch():
    session, current, producer = "a" * 32, "b" * 32, "c" * 40
    gap = [session, producer, "GAP", True]
    active = [current, producer, "ACTIVE", False]
    assert observer._retained_source_terminal_gap(
        {"rows": [gap, active], "owners": 1}, session, producer,
    )
    assert not observer._retained_source_terminal_gap(
        {"rows": [[session, producer, "ACTIVE", False]], "owners": 1}, session, producer,
    )
    for proof in (
        {"rows": [active], "owners": 1},
        {"rows": [gap, active], "owners": 2},
        {"rows": [gap, [current, "d" * 40, "ACTIVE", False]], "owners": 1},
        {"rows": [gap], "owners": 0},
    ):
        with pytest.raises(RuntimeError, match="OBSERVER_MARKETSOURCE_DRIFT"):
            observer._retained_source_terminal_gap(proof, session, producer)


def test_deferred_package_receipt_never_claims_selection_or_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "_protected", lambda *a, **kw: a[0].lstat())
    monkeypatch.setattr(host, "_write", lambda path, raw, *_: path.write_bytes(raw))
    monkeypatch.setattr(host, "_syncdir", lambda *_: None)
    fields = dict(component="ENTRY_OBSERVER", payload="a" * 40, baseline="b" * 40,
                  artifact_sha256="c" * 64, prior_unit_sha256="d" * 64,
                  reason="UPSTREAM_RETAINED_SESSION_TERMINAL_GAP")
    result = host.record_deferred_activation(tmp_path, b"request", **fields)
    assert result == "COMPONENT_PACKAGE_VERIFIED_ACTIVATION_DEFERRED"
    path, = tmp_path.iterdir()
    before = path.read_bytes()
    receipt = json.loads(before)
    assert receipt["package_commit"] == fields["payload"]
    assert receipt["selected_commit"] == fields["baseline"]
    assert receipt["loaded_commit"] is None
    assert receipt["runtime_behavior"] == "NOT_VERIFIED"
    assert receipt["activation"] == "NOT_ATTEMPTED"
    assert host.record_deferred_activation(tmp_path, b"request", **fields) == result
    assert path.read_bytes() == before
    with pytest.raises(RuntimeError, match="DEFERRED_ACTIVATION_RECEIPT_DRIFT"):
        host.record_deferred_activation(
            tmp_path, b"request", **{**fields, "artifact_sha256": "e" * 64},
        )

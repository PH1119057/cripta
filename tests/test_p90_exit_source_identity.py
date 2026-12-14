"""Exit source lineage does not grant current provider compatibility."""
from __future__ import annotations

import json
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bybit_workbench import p90_exit_source_identity as ex
from bybit_workbench.component_compatibility_registry import ComponentRelease
from bybit_workbench.component_registry_runtime import RuntimeRegistryBlocked, RuntimeSelection
from bybit_workbench.p90_component_contracts import declared_provisions, declared_requirements

ORIGIN = "a" * 40
COHORT = "b" * 40
WRITER = "c" * 40
EPOCH = "p90-real-epoch-" + "d" * 40
PLAN = "1" * 64
EXIT = ComponentRelease("EXIT", "exit", "e" * 40, "2" * 64, "3" * 64)
MARKET = ComponentRelease("MARKET_SOURCE", "market", "f" * 40, "4" * 64, "3" * 64)
PRIVATE = ComponentRelease("PRIVATE_RUNTIME", "private", "9" * 40, "5" * 64, "3" * 64)


def selected(*, blocked=(), split=None):
    resolutions = []
    for req in declared_requirements(EXIT):
        provider = MARKET if req.provider_component_id == "MARKET_SOURCE" else PRIVATE
        if split == req.requirement_id:
            provider = replace(provider, release_id="other", source_commit="0" * 40)
        spec = next(p for p in declared_provisions(provider) if p.contract_id == req.contract_id)
        available = req.requirement_id not in blocked
        resolutions.append({
            "requirement": asdict(req), "state": "COMPATIBLE" if available
            else "BLOCKED_INPUT_CONTRACT",
            "reason": "CONTRACT_MATCH" if available else "MISSING",
            "provider": asdict(provider) if available else None,
            "provider_contract": asdict(spec) if available else None,
        })
    raw = json.dumps({
        "schema": 1, "generation_id": "test-exit", "release": asdict(EXIT),
        "resolutions": resolutions,
    }, sort_keys=True, separators=(",", ":")).encode()
    return RuntimeSelection(EXIT, raw, "VERIFIED_DB_SELECTION", True)


def historical(release, writer=ORIGIN):
    evidence = [{
        "symbol": symbol, "checkpoint": {"symbol": symbol},
        "entry": {"schema": "P90L90_CAUSAL_ENTRY_RESTART_V1"},
        "source_commit": ORIGIN, "generation": 7, "writer_release_commit": writer,
    } for symbol in sorted(ex._SYMBOLS)]
    return (release, ORIGIN, ex.CONTRACT_VERSION, PLAN, ex.fingerprint(evidence), evidence)


def fixture(monkeypatch):
    db = Mock()
    writers = {COHORT: historical(COHORT, WRITER), WRITER: historical(WRITER)}
    requested = []
    epochs = [(EPOCH, ORIGIN, ex.BYBIT_PUBLIC_MARKET_SOURCE_ID)]
    current = [(symbol, ORIGIN, ORIGIN) for symbol in sorted(ex._SYMBOLS)]

    def execute(sql, params=()):
        if "p90l90_real_source_epochs" in sql:
            rows = epochs
        elif "p90l90_real_causal_checkpoints" in sql:
            assert params == (EPOCH,)
            rows = current
        else:
            assert "consumer_digest" not in sql and "WHERE epoch_id=%s AND loaded_commit=%s" in sql
            assert params[0] == EPOCH
            requested.append(params[1])
            rows = [writers[params[1]]] if params[1] in writers else []
        return Mock(fetchall=Mock(return_value=rows))

    db.execute.side_effect = execute
    monkeypatch.setattr(ex, "plan_pair_digest", Mock(return_value=PLAN))
    monkeypatch.setattr(ex, "checkpoint_evidence", Mock())
    monkeypatch.setattr(ex.P90L90CausalTransportJoin, "restore", Mock(
        side_effect=lambda data: SimpleNamespace(symbol=data["symbol"], pending=[]),
    ))
    return db, writers, requested, epochs, current


def test_history_reads_referenced_writers_not_unrelated_releases(monkeypatch):
    db, writers, requested, _, _ = fixture(monkeypatch)
    writers["0" * 40] = ("unrelated corrupt historical row",)
    result = ex.inspect_directed_exit_source_identity(
        db, selection=selected(), loaded_component_commit=EXIT.source_commit,
        epoch_id=EPOCH, legacy_cohort=COHORT, bundles=(), use=ex.ExitSourceUse.CONTINUOUS,
    )
    assert requested == [COHORT, WRITER]
    assert result.epoch_id == EPOCH and result.origin_commit == ORIGIN
    assert result.lineage.historical_writers == frozenset({ORIGIN, COHORT, WRITER})
    assert result.approved_producers == frozenset({MARKET.source_commit})
    assert result.market_provider == MARKET
    ex.checkpoint_evidence.assert_called_once_with(
        db, epoch_id=EPOCH, origin=ORIGIN, approved=frozenset({ORIGIN, COHORT, WRITER}),
    )


@pytest.mark.parametrize("fault", ["missing", "origin", "plan", "checksum", "writer", "epoch",
                                   "symbol", "pending"])
def test_relevant_historical_provenance_still_fails_closed(monkeypatch, fault):
    db, writers, _, epochs, current = fixture(monkeypatch)
    row = list(writers[COHORT])
    if fault == "missing":
        del writers[COHORT]
    elif fault == "writer":
        del writers[WRITER]
    elif fault == "origin":
        row[1] = "0" * 40
    elif fault == "plan":
        row[3] = "0" * 64
    elif fault == "checksum":
        row[4] = "0" * 64
    elif fault == "epoch":
        epochs.append(epochs[0])
    elif fault == "symbol":
        current.pop()
    elif fault == "pending":
        ex.P90L90CausalTransportJoin.restore.side_effect = lambda data: SimpleNamespace(
            symbol=data["symbol"], pending=[object()],
        )
    if fault in ("origin", "plan", "checksum"):
        writers[COHORT] = tuple(row)
    with pytest.raises(ex.ExitSourceIdentityBlocked):
        ex.read_exit_epoch_lineage(db, epoch_id=EPOCH, legacy_cohort=COHORT, bundles=())
    ex.checkpoint_evidence.assert_not_called()


@pytest.mark.parametrize("use,blocked", [
    (ex.ExitSourceUse.CONTINUOUS, ("private-proof", "private-position", "market-quote")),
    (ex.ExitSourceUse.FIRST_FILL, ("private-proof", "market-quote")),
    (ex.ExitSourceUse.TRAIL_RECOVERY, ("postfill-source", "native-mfe-closed5m")),
])
def test_only_this_exit_paths_source_lanes_are_required(use, blocked):
    assert ex.select_exit_market_provider(
        selected(blocked=blocked), loaded_component_commit=EXIT.source_commit, use=use,
    ) == MARKET


def test_missing_direct_input_and_split_provider_fail_closed():
    args = dict(loaded_component_commit=EXIT.source_commit, use=ex.ExitSourceUse.CONTINUOUS)
    with pytest.raises(ex.ExitSourceIdentityBlocked, match="INPUT_CONTRACT:market-publication"):
        ex.select_exit_market_provider(selected(blocked=("market-publication",)), **args)
    with pytest.raises(ex.ExitSourceIdentityBlocked, match="PROVIDER_SPLIT"):
        ex.select_exit_market_provider(selected(split="native-mfe-closed5m"), **args)
    with pytest.raises(RuntimeRegistryBlocked, match="ONLINE_SELECTION_REQUIRED"):
        ex.select_exit_market_provider(replace(selected(), database_verified=False), **args)
    with pytest.raises(ex.ExitSourceIdentityBlocked, match="CONSUMER"):
        ex.select_exit_market_provider(
            selected(), loaded_component_commit=COHORT, use=ex.ExitSourceUse.CONTINUOUS,
        )


def preinitial_proof():
    catalogue = b"reviewed catalogue"
    checksum = ex.hashlib.sha256(catalogue).hexdigest()
    raw = ex._canonical({
        "schema": 1, "component": "EXIT", "rollback": "SEALED_PREDECESSOR",
        "source_commit": EXIT.source_commit, "source_compatibility_commit": COHORT,
        "dependency_digest": EXIT.dependency_closure_digest,
        "local_sources": {ex._CATALOGUE: checksum},
        "preinitial_market": {
            "observation_sha256": "7" * 64, "market_source_commit": MARKET.source_commit,
            "market_artifact_digest": MARKET.artifact_digest,
            "market_dependency_digest": MARKET.dependency_closure_digest,
            "catalogue_sha256": checksum,
        },
    })
    return raw, catalogue


@pytest.mark.parametrize("use", list(ex.ExitSourceUse))
def test_explicit_preinitial_mode_keeps_history_and_current_provider_separate(monkeypatch, use):
    db, _, _, _, _ = fixture(monkeypatch)
    raw, catalogue = preinitial_proof()
    proof = ex.parse_preinitial_exit_market_proof(
        raw, loaded_component_commit=EXIT.source_commit, legacy_cohort=COHORT,
        catalogue=catalogue,
    )
    result = ex.ExitSourceResolver(EXIT.source_commit, proof).inspect(
        db, epoch_id=EPOCH, legacy_cohort=COHORT, bundles=(), use=use,
    )
    assert result.origin_commit == ORIGIN
    assert result.approved_producers == frozenset({MARKET.source_commit})
    assert result.market_provider.artifact_digest == MARKET.artifact_digest
    assert result.lineage.historical_writers == frozenset({ORIGIN, COHORT, WRITER})
    assert not isinstance(proof, RuntimeSelection)


@pytest.mark.parametrize("fault", [
    "missing", "wrong-consumer", "wrong-cohort", "catalogue", "scope",
])
def test_preinitial_does_not_infer_provider_or_accept_wrong_artifact(fault):
    raw, catalogue = preinitial_proof()
    value = json.loads(raw)
    if fault == "missing":
        value.pop("preinitial_market")
    elif fault == "wrong-consumer":
        value["source_commit"] = ORIGIN
    elif fault == "wrong-cohort":
        value["source_compatibility_commit"] = ORIGIN
    elif fault == "catalogue":
        catalogue = b"other catalogue"
    else:
        value["preinitial_market"]["generation_id"] = "invented"
    expected = "P90_EXIT_SOURCE_IDENTITY_PREINITIAL_PROOF" if fault == "missing" else None
    with pytest.raises(ex.ExitSourceIdentityBlocked, match=expected):
        ex.parse_preinitial_exit_market_proof(
            ex._canonical(value), loaded_component_commit=EXIT.source_commit,
            legacy_cohort=COHORT, catalogue=catalogue,
        )


def test_explicit_online_failure_has_no_preinitial_fallback(monkeypatch):
    db, _, _, _, _ = fixture(monkeypatch)
    invalid = replace(selected(), database_verified=False)
    with pytest.raises(RuntimeRegistryBlocked, match="ONLINE_SELECTION_REQUIRED"):
        ex.ExitSourceResolver(EXIT.source_commit, invalid).inspect(
            db, epoch_id=EPOCH, legacy_cohort=COHORT, bundles=(),
            use=ex.ExitSourceUse.CONTINUOUS,
        )
    db.execute.assert_not_called()

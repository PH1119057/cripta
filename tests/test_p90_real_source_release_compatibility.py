"""Cross-release recovery must retain origin; no fabricated compatibility."""
from __future__ import annotations

import copy
import hashlib
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from bybit_workbench.universal_entry import p90l90_real_source_compatibility as compat
from bybit_workbench.universal_entry.fingerprint import fingerprint
from bybit_workbench.universal_entry.p90l90_causal import P90L90CausalEntry
from bybit_workbench.universal_entry.p90l90_causal_transport_join import P90L90CausalTransportJoin
from bybit_workbench.universal_entry.p90l90_entry_restart_checkpoint import entry_restart_snapshot
from bybit_workbench.universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from bybit_workbench.universal_entry.p90l90_real_contract_v3 import VERSION
from bybit_workbench.universal_entry.p90l90_real_open_restart import (
    inspect_p90_real_open_restart_epoch,
)

ORIGIN = "a" * 40
LOADED = "b" * 40
EPOCH = "p90-real-epoch-" + "c" * 40
AT = datetime(2026, 11, 6, 0, 0, tzinfo=UTC)
SYMBOLS = ("APTUSDT", "ARBUSDT", "DOTUSDT", "INJUSDT", "LTCUSDT")


def bundles():
    return tuple(SimpleNamespace(
        card=SimpleNamespace(strategy_id=name, strategy_version=VERSION,
                             strategy_config_fingerprint="config-" + name),
        activation=SimpleNamespace(enabled=True, strategy_id=name, activation_id="act-" + name),
        entry_plan=SimpleNamespace(strategy_activation_id="act-" + name,
                                   entry_plan_fingerprint="entry-" + name),
        exit_plan=SimpleNamespace(exit_plan_fingerprint="exit-" + name),
    ) for name in (MAIN_ID, SUB_ID))


def checkpoints():
    rows = []
    for symbol in SYMBOLS:
        join = P90L90CausalTransportJoin(symbol=symbol, closed_5m_at=AT, closed_15m_at=AT,
                                       last_emitted_trade_at=AT,
                                       last_emitted_trade_sequence=100,
                                       last_emitted_exec_ids={"exec-" + symbol})
        entry = P90L90CausalEntry(previous_at=AT, previous_price=Decimal("100"))
        rows.append((symbol, join.snapshot(), entry_restart_snapshot(entry), ORIGIN, 3, ORIGIN))
    return rows


class SourceDB:
    def __init__(self, *, count=1):
        self.epoch = (ORIGIN, "ACTIVE")
        self.checkpoints = checkpoints()
        self.attestations = []
        self.count = count
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        if "position_id,state,strategy_id,symbol,trading_account_id" in sql:
            rows = [("pos-" + str(i), "OPEN", MAIN_ID, "LTCUSDT", "account-" + str(i))
                    for i in range(self.count)]
        elif "FROM strategy_entry.p90l90_native_sequence_exec_ids" in sql:
            # Every fixture checkpoint is a complete legacy V1 exact-ID set.
            # The new sidecar must be empty until a locked writer migrates it;
            # compatibility is SELECT-only and never bootstraps a journal.
            assert "GROUP BY exchange_sequence" in sql
            return SimpleNamespace(fetchall=lambda: [])
        elif "count(*)" in sql:
            return SimpleNamespace(fetchone=lambda: (0,))
        elif "p90l90_real_source_release_compatibility" in sql:
            rows = self.attestations
        elif "FROM strategy_entry.p90l90_real_source_epochs" in sql:
            if "SELECT epoch_id,source_commit" in sql:
                rows = [(EPOCH, self.epoch[0])]
            else:
                return SimpleNamespace(fetchone=lambda: self.epoch)
        elif "p90l90_real_causal_checkpoints" in sql:
            if "generation,writer_release_commit" in sql:
                rows = self.checkpoints
            else:
                rows = [(r[0], r[1], r[3]) for r in self.checkpoints]
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchall=lambda: rows)


def attest(db):
    evidence = compat.checkpoint_evidence(db, epoch_id=EPOCH, origin=ORIGIN,
                                          approved=frozenset({ORIGIN}))
    db.attestations = [(LOADED, ORIGIN, compat.CONTRACT_VERSION,
                        compat.consumer_contract_digest(), compat.plan_pair_digest(bundles()),
                        fingerprint(evidence), evidence)]


@pytest.mark.parametrize("count", [1, 2, 5, 60])
def test_actual_startup_selector_accepts_registered_release_without_relabel(count):
    db = SourceDB(count=count)
    attest(db)
    before = copy.deepcopy(db.checkpoints)
    assert inspect_p90_real_open_restart_epoch(
        db, source_commit=LOADED, bundles=bundles(),
    ) == EPOCH
    identity = compat.inspect_real_source_identity(
        db, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
    )
    assert identity.origin_commit == ORIGIN and identity.loaded_commit == LOADED
    assert identity.approved_producers == {ORIGIN, LOADED}
    assert db.checkpoints == before and db.epoch == (ORIGIN, "ACTIVE")
    assert all(sql.lstrip().startswith("SELECT") for sql in db.sql)


def test_new_release_is_not_approved_by_valid_sha_or_ancestry_alone():
    db = SourceDB()
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified,
                       match="RELEASE_NOT_REGISTERED"):
        inspect_p90_real_open_restart_epoch(db, source_commit=LOADED, bundles=bundles())


def test_reviewed_historical_producer_keeps_own_digest_without_relabelling():
    db = SourceDB()
    attest(db)
    old = list(copy.deepcopy(db.attestations[0]))
    old[0], old[3] = next(iter(compat._REVIEWED_HISTORICAL_CONSUMERS.items()))
    db.attestations.insert(0, tuple(old))
    before = copy.deepcopy(db.attestations)
    identity = compat.inspect_real_source_identity(
        db, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
    )
    assert old[0] in identity.approved_producers
    assert db.attestations == before
    assert all(sql.lstrip().startswith("SELECT") for sql in db.sql)


@pytest.mark.parametrize("defect", ["unknown-release", "wrong-digest", "loaded-release"])
def test_historical_allowlist_cannot_approve_unreviewed_or_loaded_code(defect):
    db = SourceDB()
    attest(db)
    old = list(copy.deepcopy(db.attestations[0]))
    old[0], old[3] = next(iter(compat._REVIEWED_HISTORICAL_CONSUMERS.items()))
    if defect == "unknown-release":
        old[0] = "d" * 40
    elif defect == "wrong-digest":
        old[3] = "0" * 64
    else:
        # Old code cannot certify the executable that is actually loaded.
        db.attestations = []
    db.attestations.insert(0, tuple(old))
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified):
        compat.inspect_real_source_identity(
            db, epoch_id=EPOCH,
            loaded_commit=old[0] if defect == "loaded-release" else LOADED,
            bundles=bundles(),
        )


@pytest.mark.parametrize("bad", [
    "origin", "release", "contract", "consumer", "plans", "digest", "snapshot",
    "retired", "missing-symbol", "mixed-origin", "unknown-writer", "invalid-generation",
])
def test_incomplete_or_incompatible_attestation_never_grants_restart(bad):
    db = SourceDB()
    attest(db)
    row = list(db.attestations[0])
    indices = {"origin": 1, "release": 0, "contract": 2, "consumer": 3,
               "plans": 4, "digest": 5}
    if bad in indices:
        row[indices[bad]] = "0" * (64 if bad in {"consumer", "plans", "digest"} else 40)
    elif bad == "snapshot":
        row[6][0]["generation"] += 1
    elif bad == "retired":
        db.epoch = (ORIGIN, "RETIRED")
    elif bad == "missing-symbol":
        db.checkpoints.pop()
    else:
        r = list(db.checkpoints[0])
        r[{"mixed-origin": 3, "unknown-writer": 5, "invalid-generation": 4}[bad]] = (
            -1 if bad == "invalid-generation" else "f" * 40
        )
        db.checkpoints[0] = tuple(r)
    db.attestations[0] = tuple(row)
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified):
        compat.inspect_real_source_identity(db, epoch_id=EPOCH,
                                            loaded_commit=LOADED, bundles=bundles())


def test_same_release_keeps_existing_no_registration_contract():
    identity = compat.inspect_real_source_identity(SourceDB(), epoch_id=EPOCH,
                                                    loaded_commit=ORIGIN, bundles=())
    assert identity.origin_commit == ORIGIN
    assert identity.approved_producers == {ORIGIN}


@pytest.mark.parametrize("field,value", [("source_commit", "f" * 40),
                                        ("writer_release_commit", "f" * 40),
                                        ("generation", -1), ("checkpoint", {})])
def test_self_consistent_checksum_cannot_approve_foreign_or_corrupt_checkpoint(field, value):
    db = SourceDB()
    attest(db)
    row = list(db.attestations[0])
    row[6][0][field] = value
    row[5] = fingerprint(row[6])
    db.attestations[0] = tuple(row)
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified):
        compat.inspect_real_source_identity(db, epoch_id=EPOCH,
                                            loaded_commit=LOADED, bundles=bundles())


def test_current_checkpoint_writer_may_advance_only_to_registered_producer():
    db = SourceDB()
    attest(db)
    db.checkpoints = [(*r[:4], r[4] + 1, LOADED) for r in db.checkpoints]
    assert compat.inspect_real_source_identity(
        db, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
    ).origin_commit == ORIGIN


def test_contract_digest_detects_changed_consumer_bytes(tmp_path):
    for folder in ("universal_entry", "universal_exit"):
        p = tmp_path / "src/bybit_workbench" / folder / "algorithm.py"
        p.parent.mkdir(parents=True)
        p.write_text("original")
    for name in ("strategy_position.py", "exchange_position_identity.py",
                 "domain/models.py", "market_data/shared_closed_candles.py"):
        p = tmp_path / "src/bybit_workbench" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("original")
    before = compat.consumer_contract_digest(tmp_path)
    (tmp_path / "src/bybit_workbench/universal_exit/algorithm.py").write_text("changed")
    assert compat.consumer_contract_digest(tmp_path) != before


def test_v2_reviewed_bugfix_delta_is_exact_and_hash_bound(tmp_path, monkeypatch):
    package = "src/bybit_workbench"
    origin = tmp_path / ("a" * 40)
    current = tmp_path / ("b" * 40)
    for root in (origin, current):
        for folder in ("universal_entry", "universal_exit"):
            p = root / package / folder / "algorithm.py"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("original")
        for name in (
            "strategy_position.py", "exchange_position_identity.py",
            "domain/models.py", "market_data/shared_closed_candles.py",
        ):
            p = root / package / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("original")
    changed = current / package / "universal_exit/algorithm.py"
    changed.write_text("reviewed-bugfix")
    monkeypatch.setattr(
        compat,
        "REVIEWED_BUGFIX_CONSUMER_SHA256",
        {
            "universal_exit/algorithm.py":
                hashlib.sha256(b"reviewed-bugfix").hexdigest(),
        },
    )
    compat.verify_reviewed_bugfix_delta(
        current_root=current, origin_root=origin,
    )

    changed.write_text("different-bytes")
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="REVIEWED_BUGFIX_CONTENT_DRIFT",
    ):
        compat.verify_reviewed_bugfix_delta(
            current_root=current, origin_root=origin,
        )

    changed.write_text("reviewed-bugfix")
    (current / package / "universal_entry/algorithm.py").write_text(
        "unreviewed-extra-change"
    )
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat.verify_reviewed_bugfix_delta(
            current_root=current, origin_root=origin,
        )


def test_registration_refuses_without_explicit_actor_transaction_and_off_gate():
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified,
                       match="REGISTRATION_TRANSACTION_REQUIRED"):
        compat.register_real_source_compatibility(
            SourceDB(), epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
            current_root=__import__("pathlib").Path(LOADED),
            origin_root=__import__("pathlib").Path(ORIGIN),
        )

def test_reviewed_delta_can_use_exact_local_git_origin_without_retained_release(
    tmp_path, monkeypatch,
):
    repo = tmp_path / "source_checkout"
    package = repo / "src/bybit_workbench"
    for folder in ("universal_entry", "universal_exit"):
        p = package / folder / "algorithm.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("original", encoding="utf-8")
    for name in (
        "strategy_position.py",
        "exchange_position_identity.py",
        "domain/models.py",
        "market_data/shared_closed_candles.py",
    ):
        p = package / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("original", encoding="utf-8")

    subprocess.run(("git", "-C", str(repo), "init"), check=True, capture_output=True)
    subprocess.run(("git", "-C", str(repo), "add", "."), check=True, capture_output=True)
    subprocess.run(
        (
            "git", "-C", str(repo),
            "-c", "user.name=Cripta Test",
            "-c", "user.email=cripta-test@example.invalid",
            "commit", "-m", "origin",
        ),
        check=True,
        capture_output=True,
    )
    origin = subprocess.run(
        ("git", "-C", str(repo), "rev-parse", "HEAD"),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    current = tmp_path / ("b" * 40)
    for folder in ("universal_entry", "universal_exit"):
        p = current / "src/bybit_workbench" / folder / "algorithm.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("original", encoding="utf-8")
    for name in (
        "strategy_position.py",
        "exchange_position_identity.py",
        "domain/models.py",
        "market_data/shared_closed_candles.py",
    ):
        p = current / "src/bybit_workbench" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("original", encoding="utf-8")
    changed = current / "src/bybit_workbench/universal_exit/algorithm.py"
    changed.write_text("reviewed-bugfix", encoding="utf-8")
    monkeypatch.setattr(
        compat,
        "REVIEWED_BUGFIX_CONSUMER_SHA256",
        {
            "universal_exit/algorithm.py":
                hashlib.sha256(b"reviewed-bugfix").hexdigest(),
        },
    )

    compat.verify_reviewed_bugfix_delta_from_git(
        current_root=current,
        source_checkout=repo,
        origin_commit=origin,
    )

    changed.write_text("unreviewed-content", encoding="utf-8")
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="REVIEWED_BUGFIX_CONTENT_DRIFT",
    ):
        compat.verify_reviewed_bugfix_delta_from_git(
            current_root=current,
            source_checkout=repo,
            origin_commit=origin,
        )

    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="ORIGIN_GIT_COMMIT",
    ):
        compat.verify_reviewed_bugfix_delta_from_git(
            current_root=current,
            source_checkout=repo,
            origin_commit="f" * 40,
        )



# Regression for the exact 2026-11-07 production fault:
# old valid attestation rows from two executable release families were
# incorrectly compared to the currently loaded consumer digest.
@pytest.mark.parametrize(("release", "digest"), [
    ("3682292450a6f6e2f49f67e30e473ab035a0e27d",
     "e455220878f19f5d1fd530abdb98b7d379a67fbe5a911f378747b8d1301979a9"),
    ("aa65991b7e704fdbd87b8f3ca158add94cb76d53",
     "e455220878f19f5d1fd530abdb98b7d379a67fbe5a911f378747b8d1301979a9"),
    ("1fc88f96f110337bfe575c4caaba48b5cdbaa134",
     "e455220878f19f5d1fd530abdb98b7d379a67fbe5a911f378747b8d1301979a9"),
    ("0044d4eabd89b762641e7468e56161d707b07ea5",
     "e455220878f19f5d1fd530abdb98b7d379a67fbe5a911f378747b8d1301979a9"),
    ("741984632f5b613fcc2df84a21dbd1ac5e4fd3f9",
     "71458d52d543ff91350d51999bbefcfa0b8e7fd1a8b7feee4e9c9edbb6367c8e"),
    ("ef2ac6460bf5bd75f56fe7b6a112b3852fec271d",
     "71458d52d543ff91350d51999bbefcfa0b8e7fd1a8b7feee4e9c9edbb6367c8e"),
    ("4526c193f3aea765ce804e43384a1926ddfb5c74",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("8bd45e9874d6ce811d7261ee152fc2c43729e1b9",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("b41a00ebd84d1b9d46a8d35e8766c90600192992",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("b6fdfcfa1fde70caee1c24dd84533ad433eb5431",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("b9eef438861174dca62719662e10fc3e7683c028",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("bcfeb2860e88deb38e0fa113ef136901459b8f4a",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("c5d355b02d59aa068d7858bd0428ebd9788e7e19",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("dd9f081511782d25fff9ee55908288252ace2d66",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("f20270e835202d5609e7a7b980d8e6565903d261",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("f77943c3695f4d297d11c2053f4a720ffad33522",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("fe807bfa9cd3e6f11fd9df2ee7dc57d21f49db7d",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
    ("ff9b48f9d81b321fa231bffde3dcb25982105024",
     "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"),
])
def test_exact_historical_compatibility_rows_not_relabelled_as_loaded(
    release, digest,
):
    assert compat._REVIEWED_HISTORICAL_CONSUMERS[release] == digest
    db = SourceDB()
    attest(db)  # Explicitly registered current release, no inferred permission.
    historic = list(copy.deepcopy(db.attestations[0]))
    historic[0], historic[3] = release, digest
    db.attestations.insert(0, tuple(historic))
    saved = copy.deepcopy(db.attestations)
    verified = compat.inspect_real_source_identity(
        db, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
    )
    assert release in verified.approved_producers
    assert db.attestations == saved
    # Unregistered executable must not become compatible merely because a
    # genuine historical row exists.
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified,
                       match="RELEASE_NOT_REGISTERED"):
        compat.inspect_real_source_identity(
            db, epoch_id=EPOCH, loaded_commit="9" * 40, bundles=bundles(),
        )
    historic[3] = "0" * 64
    db.attestations[0] = tuple(historic)
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified,
                       match="ATTESTATION_CORRUPT_OR_INCOMPATIBLE"):
        compat.inspect_real_source_identity(
            db, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
        )


def test_reviewed_current_ws_reconnect_delta_is_hash_bound():
    # The historical origin is immutable; this one extra source module was
    # separately reviewed. Its current exact bytes must remain pinned.
    relative = "src/bybit_workbench/universal_entry/trade_mirror.py"
    # Runtime releases use immutable Git blob bytes. Windows checkout may
    # convert LF to CRLF and therefore cannot be used for content attestation.
    source_bytes = subprocess.check_output(["git", "show", f"HEAD:{relative}"])
    assert hashlib.sha256(source_bytes).hexdigest() == (
        compat.REVIEWED_BUGFIX_CONSUMER_SHA256["universal_entry/trade_mirror.py"]
    )


@pytest.mark.parametrize(("relative", "expected"), [
    ("universal_entry/p90l90_real_bounded_native_restart.py",
     "b989475fbe499c5eb139ea19998b3a3ad5c2cdb3451bc8b9dab3d3f23a18726c"),
    ("universal_entry/p90l90_real_restart_recovery.py",
     "6c36fce66726f8aa2cd19bcef67bd2539c83f7a7684483d0a6b7301cae616298"),
])
def test_owner_reviewed_recovery_delta_is_immutable_git_blob(
    relative, expected,
):
    # Git source bytes, not Windows CRLF-transformed checkout bytes.
    blob = subprocess.check_output(
        ["git", "show", f"HEAD:src/bybit_workbench/{relative}"],
    )
    assert hashlib.sha256(blob).hexdigest() == expected
    if relative.endswith("/p90l90_real_restart_recovery.py"):
        # This original source-recovery adapter was explicitly excluded from
        # the causal consumer contract inventory BEFORE this owner change.
        # Keep that ownership boundary; the release still pins its Git bytes.
        assert "p90l90_real_restart_recovery.py" in compat._ADAPTERS
        assert relative not in compat.REVIEWED_BUGFIX_CONSUMER_SHA256
    else:
        assert compat.REVIEWED_BUGFIX_CONSUMER_SHA256[relative] == expected


# Owner-reported immediate PREARM break after the independently deployed native
# source (813023fb): two real append-only attestations are valid for their
# historical code bytes, not the loaded release's NEW Exit/IPC digest.
@pytest.mark.parametrize(("release", "historic_digest"), [
    (
        "a2c947e81aeeeb028f71750ceb58cff0fd3dacdc",
        "ccc5f7629a3a80e6daf2e59952cb67a5bb7dd8de33d5bc8c6c83017706dfd279",
    ),
    (
        "2290b2aec351de43e69b02565588e076024c8352",
        "ccc5f7629a3a80e6daf2e59952cb67a5bb7dd8de33d5bc8c6c83017706dfd279",
    ),
    # Frozen current-before-#862 R06 consumer bytes, independently checked
    # from the exact immutable 7068bd5... Git tree (99 files).
    (
        "c25c2d433757842d7415fbe21bdb1d2a420f45b1",
        "7ac7dbbf11c14c1c1d9fecb387ecb932bc3236da4d64f7622e634c290ae37ddd",
    ),
    (
        "7068bd5bfc8971d4fb22b69c93e6347e0010019c",
        "7ac7dbbf11c14c1c1d9fecb387ecb932bc3236da4d64f7622e634c290ae37ddd",
    ),
])
def test_20261108_historical_valid_consumer_attestation_is_not_corruption(
    release: str, historic_digest: str,
) -> None:
    assert compat._REVIEWED_HISTORICAL_CONSUMERS[release] == historic_digest
    db = SourceDB()
    attest(db)  # Current executable is independently registered.
    historical = list(copy.deepcopy(db.attestations[0]))
    historical[0] = release
    historical[3] = historic_digest
    db.attestations.insert(0, tuple(historical))
    before = copy.deepcopy(db.attestations)
    identity = compat.inspect_real_source_identity(
        db, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
    )
    assert release in identity.approved_producers
    assert db.attestations == before
    assert all(sql.lstrip().startswith("SELECT") for sql in db.sql)

    # The historical exception must NOT authorize an unregistered release or
    # a tampered old fingerprint: no ancestry inference, no DB write/DELETE.
    historical[3] = "f" * 64
    db.attestations[0] = tuple(historical)
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="ATTESTATION_CORRUPT_OR_INCOMPATIBLE",
    ):
        compat.inspect_real_source_identity(
            db, epoch_id=EPOCH, loaded_commit=LOADED, bundles=bundles(),
        )


# Frozen #824 historical Exit/IPC attestation remains bound to its own
# unchanged Git objects after the owner-approved #860 NEW recovery contract.
# The current HEAD deliberately has different reviewed consumer bytes.
_R14_OLD_P90_EXIT_RELEASE = "7068bd5bfc8971d4fb22b69c93e6347e0010019c"


def _old_reviewed_exit_blob(relative: str) -> bytes:
    try:
        return subprocess.check_output([
            "git", "show",
            f"{_R14_OLD_P90_EXIT_RELEASE}:src/bybit_workbench/{relative}",
        ])
    except subprocess.CalledProcessError:
        pytest.skip("historical R14 Git object missing in shallow checkout")


def test_20261108_source_origin_allows_only_exact_reviewed_exit_ipc_bytes(
    tmp_path: Path,
) -> None:
    origin = tmp_path / "6dc3c362d45edc09450323ba080ab0b55c9ffdc2"
    loaded = tmp_path / ("f" * 40)
    paths = [
        "universal_entry/example.py",
        "universal_exit/p90l90_real_exit_execution.py",
        "universal_exit/p90l90_real_private_ipc.py",
        "strategy_position.py",
        "exchange_position_identity.py",
        "domain/models.py",
        "market_data/shared_closed_candles.py",
    ]
    edited = frozenset({
        "universal_exit/p90l90_real_exit_execution.py",
        "universal_exit/p90l90_real_private_ipc.py",
    })
    for relative in paths:
        original = origin / "src/bybit_workbench" / relative
        current = loaded / "src/bybit_workbench" / relative
        original.parent.mkdir(parents=True, exist_ok=True)
        current.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(b"# immutable synthetic origin\n")
        current.write_bytes(
            _old_reviewed_exit_blob(relative)
            if relative in edited else original.read_bytes()
        )
    for relative in edited:
        blob = (loaded / "src/bybit_workbench" / relative).read_bytes()
        assert hashlib.sha256(blob).hexdigest() == (
            compat._REVIEWED_20261108_EXIT_IPC_SHA256[relative]
        )
    compat.verify_reviewed_bugfix_delta(
        current_root=loaded, origin_root=origin,
    )

    # One altered byte invalidates precisely the reviewed Exit consumer.
    changed = loaded / "src/bybit_workbench/universal_exit/p90l90_real_exit_execution.py"
    changed.write_bytes(changed.read_bytes() + b"\n# unreviewed\n")
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="REVIEWED_BUGFIX_CONTENT_DRIFT",
    ):
        compat.verify_reviewed_bugfix_delta(
            current_root=loaded, origin_root=origin,
        )
    changed.write_bytes(_old_reviewed_exit_blob(
        "universal_exit/p90l90_real_exit_execution.py",
    ))

    # No extra consumer and no foreign historical origin may inherit approval.
    extra = loaded / "src/bybit_workbench/universal_exit/unreviewed.py"
    extra.write_bytes(b"# added consumer\n")
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat.verify_reviewed_bugfix_delta(
            current_root=loaded, origin_root=origin,
        )
    extra.unlink()
    foreign_origin = tmp_path / ("e" * 40)
    origin.rename(foreign_origin)
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat.verify_reviewed_bugfix_delta(
            current_root=loaded, origin_root=foreign_origin,
        )


def test_20261108_git_origin_uses_exact_reviewed_two_file_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Production uses retained Git objects because the 6dc3 runtime folder
    # was safely pruned. Test that physical code path, not only an on-disk
    # historical root, without relying on CI checkout depth.
    original = tmp_path / "origin"
    loaded = tmp_path / ("f" * 40)
    edited = frozenset({
        "universal_exit/p90l90_real_exit_execution.py",
        "universal_exit/p90l90_real_private_ipc.py",
    })
    paths = [
        "universal_entry/example.py", *sorted(edited),
        "strategy_position.py", "exchange_position_identity.py",
        "domain/models.py", "market_data/shared_closed_candles.py",
    ]
    for relative in paths:
        old = original / "src/bybit_workbench" / relative
        new = loaded / "src/bybit_workbench" / relative
        old.parent.mkdir(parents=True, exist_ok=True)
        new.parent.mkdir(parents=True, exist_ok=True)
        old.write_bytes(b"# original immutable source evidence\n")
        new.write_bytes(
            _old_reviewed_exit_blob(relative)
            if relative in edited else old.read_bytes()
        )
    subprocess.run(
        ("git", "-C", str(original), "init"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(original), "add", "."),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(original), "-c", "user.name=Test",
         "-c", "user.email=proof@example.invalid", "commit",
         "-m", "immutable source evidence"),
        check=True, capture_output=True,
    )
    origin_sha = subprocess.check_output([
        "git", "-C", str(original), "rev-parse", "HEAD",
    ], text=True).strip()
    monkeypatch.setattr(
        compat, "_REVIEWED_20261108_SOURCE_ORIGIN", origin_sha,
    )
    compat.verify_reviewed_bugfix_delta_from_git(
        current_root=loaded, source_checkout=original,
        origin_commit=origin_sha,
    )

    changed = loaded / "src/bybit_workbench/universal_exit/p90l90_real_private_ipc.py"
    changed.write_bytes(changed.read_bytes() + b"# invalid delta\n")
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="REVIEWED_BUGFIX_CONTENT_DRIFT",
    ):
        compat.verify_reviewed_bugfix_delta_from_git(
            current_root=loaded, source_checkout=original,
            origin_commit=origin_sha,
        )

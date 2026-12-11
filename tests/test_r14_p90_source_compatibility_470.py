"""R14 regression for exact R06-origin P90 source compatibility.

The #470/#642 release must recognize only the accepted R06 financial promotion,
R07 provenance and R10 PG-publication consumer bytes when the active real source
epoch still names the physically accepted R06 origin. Historical attestations
remain bound to their own exact Git-verified consumer digests.
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from bybit_workbench.universal_entry import p90l90_real_source_compatibility as compat


def test_r14_860_new_trail_exact_r06_origin_bytes_and_negative_paths(
    tmp_path: Path,
) -> None:
    # Independently checked on cripta-owned exact #862 Git checkout.
    # The frozen #854 seven-file vector must remain byte-identical.
    previous = compat._REVIEWED_R06_ACCOUNT_LOCK_ORDER_R10_854_SHA256
    reviewed = compat._REVIEWED_R06_P90_TRAIL035_PERSISTENT_860_SHA256
    added = {
        "universal_exit/p90l90_exchange_safety.py",
        "universal_exit/p90l90_real_trail_reconcile.py",
        "universal_exit/p90l90_real_recovery_send.py",
    }
    edited = {
        "universal_exit/p90l90_real_v3.py",
        "universal_exit/p90l90_real_exit_execution.py",
    }
    assert len(previous) == 7
    assert len(reviewed) == 10
    assert set(reviewed) == set(previous) | added
    assert all(
        reviewed[relative] == digest
        for relative, digest in previous.items()
        if relative not in edited
    )
    assert compat._reviewed_delta_for_origin(
        set(reviewed), origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
        current_hashes=reviewed,
    ) == reviewed

    # The historical #860 vector remains frozen. The independently reviewed
    # component adapter changes exactly one member, not the origin or prior hash.
    historical = reviewed
    reviewed = compat._REVIEWED_R06_COMPONENT_POLICY_865_SHA256
    assert set(reviewed) == set(historical)
    assert {p for p in reviewed if reviewed[p] != historical[p]} == {
        "universal_entry/r06_financial_promotion.py"}
    assert compat._reviewed_delta_for_origin(
        set(reviewed), origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
        current_hashes=reviewed,
    ) == reviewed

    # Windows worktrees may have CRLF while immutable Git blobs use LF.
    # R14 binds Git-object bytes, not platform-specific checkout bytes.
    git_root = Path(__file__).resolve().parents[1]
    promotion = "universal_entry/r06_financial_promotion.py"
    blobs = {
        relative: subprocess.check_output([
            "git", "-C", str(git_root), "show",
            f"HEAD:src/bybit_workbench/{relative}",
        ])
        for relative in reviewed if relative != promotion
    }
    # PR A changes the actual consumer. The old vector remains historical,
    # anchored to exact pre-migration main Git blob 4460b9293733224712734bc3fbdaa5c6aeacb64a.
    # Fixture keeps the full verifier regression executable in shallow CI.
    frozen = (git_root / "tests/fixtures/r14_pre_registry_r06_promotion.py.txt").read_bytes()
    assert hashlib.sha1(b"blob " + str(len(frozen)).encode() + b"\0" + frozen).hexdigest() == (
        "4460b9293733224712734bc3fbdaa5c6aeacb64a"
    )
    blobs[promotion] = frozen
    current_promotion = subprocess.check_output([
        "git", "-C", str(git_root), "show", f"HEAD:src/bybit_workbench/{promotion}",
    ])
    assert hashlib.sha256(current_promotion).hexdigest() != reviewed[promotion]
    for relative, digest in reviewed.items():
        assert hashlib.sha256(blobs[relative]).hexdigest() == digest

    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat._reviewed_delta_for_origin(
            set(reviewed) | {"universal_exit/unreviewed.py"},
            origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
        )
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat._reviewed_delta_for_origin(
            set(reviewed), origin_commit="0" * 40,
        )

    # Exercise the real full-inventory verifier, not only the map selector.
    origin = tmp_path / compat._REVIEWED_R06_SOURCE_ORIGIN
    current = tmp_path / ("f" * 40)
    for relative in sorted(reviewed):
        item = current / "src/bybit_workbench" / relative
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(blobs[relative])
        if relative not in added:
            old = origin / "src/bybit_workbench" / relative
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_bytes(b"# original pre-stabilization consumer bytes\\n")
    for relative in (
        "strategy_position.py",
        "exchange_position_identity.py",
        "domain/models.py",
        "market_data/shared_closed_candles.py",
    ):
        for root in (origin, current):
            item = root / "src/bybit_workbench" / relative
            item.parent.mkdir(parents=True, exist_ok=True)
            item.write_bytes(b"# unchanged required shared consumer\\n")

    compat.verify_reviewed_bugfix_delta(
        current_root=current, origin_root=origin,
    )
    tampered = current / "src/bybit_workbench/universal_exit/p90l90_real_recovery_send.py"
    original = tampered.read_bytes()
    tampered.write_bytes(original + b"\\n# unreviewed change\\n")
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="REVIEWED_BUGFIX_CONTENT_DRIFT",
    ):
        compat.verify_reviewed_bugfix_delta(
            current_root=current, origin_root=origin,
        )
    tampered.write_bytes(original)
    extra = current / "src/bybit_workbench/universal_exit/unreviewed.py"
    extra.write_bytes(b"# unexpected consumer\\n")
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat.verify_reviewed_bugfix_delta(
            current_root=current, origin_root=origin,
        )


def test_r14_r06_origin_accepts_only_exact_reviewed_four_file_delta() -> None:
    expected = compat._REVIEWED_R07_R10_PUBLIC_SOURCE_SHA256
    assert set(expected) == {
        "universal_entry/engine.py",
        "universal_entry/p90l90_real_contract_v3.py",
        "universal_entry/r06_financial_promotion.py",
        "universal_entry/r07_publication_provenance.py",
    }
    changed = set(expected)

    assert compat._reviewed_delta_for_origin(
        changed,
        origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
    ) == expected

    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat._reviewed_delta_for_origin(
            changed | {"universal_exit/unreviewed.py"},
            origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
        )

    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat._reviewed_delta_for_origin(
            changed,
            origin_commit="0" * 40,
        )


def test_r14_854_reviewed_p90_consumer_hashes_bind_current_exact_git_bytes() -> None:
    # Historical #470/#820/#824 hash vectors must stay frozen. The sole
    # changed consumer in #854 is the reviewed P90 protection check.
    old = compat._REVIEWED_R06_ACCOUNT_LOCK_ORDER_SHA256
    reviewed = compat._REVIEWED_R06_ACCOUNT_LOCK_ORDER_R10_854_SHA256
    path = "universal_entry/p90l90_real_contract_v3.py"
    assert old[path] == "2bdd80448ae7cc6274078939f8b41ebd706b09e089824ec69c99052416395ac7"
    assert reviewed[path] == "eeee1198827b8c42f233c9dd0faef66febbf97cffb1d882a173d54a7bb30ab21"
    assert set(old) == set(reviewed)
    assert all(
        old[key] == new_sha for key, new_sha in reviewed.items() if key != path
    )
    # The retained vector has mixed historical provenance: six entries
    # match #858; the R06 promotion entry was inherited from #865's exact
    # import-order commit. Do not describe these as one installed release.
    # Preserve all runtime hashes and attest both immutable Git anchors.
    previous_release = "7068bd5bfc8971d4fb22b69c93e6347e0010019c"
    promotion_release = "21aa560d5ad6f9e24777d0208b37e732909ab352"
    promotion = "universal_entry/r06_financial_promotion.py"
    for relative, expected in reviewed.items():
        anchor = promotion_release if relative == promotion else previous_release
        result = subprocess.run(
            ["git", "show", f"{anchor}:src/bybit_workbench/{relative}"],
            capture_output=True, check=False,
        )
        if result.returncode != 0:
            pytest.skip("exact prior R14 release missing in shallow checkout")
        assert hashlib.sha256(result.stdout).hexdigest() == expected
    # Pin the actual earlier promotion bytes too, instead of incorrectly
    # attributing the later inherited hash to the #858 release.
    earlier = subprocess.check_output(
        ["git", "show", f"{previous_release}:src/bybit_workbench/{promotion}"],
    )
    assert hashlib.sha256(earlier).hexdigest() == (
        "eb2ba7b2d98a844b874dbd201e8c5ab9b9e99df82a487d52eceef8ba6870c178"
    )
    assert reviewed[promotion] == (
        "ff63a1ac6f854dc1e47b509cec852ac6820777363d68024d5fee0dc6c5af73b6"
    )

    assert compat._reviewed_delta_for_origin(
        set(reviewed),
        origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
        current_hashes=reviewed,
    ) == reviewed
    # One unreviewed extra file or a single altered byte must never inherit
    # the #854 source-origin compatibility exemption.
    with pytest.raises(
        compat.P90RealSourceCompatibilityUnverified,
        match="UNREVIEWED_CONSUMER_DELTA",
    ):
        compat._reviewed_delta_for_origin(
            set(reviewed) | {"universal_entry/unreviewed.py"},
            origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
            current_hashes=reviewed,
        )
    changed = dict(reviewed)
    changed[path] = "0" * 64
    assert compat._reviewed_delta_for_origin(
        set(reviewed),
        origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
        current_hashes=changed,
    ) == old


def test_r14_r06_origin_accepts_exact_account_lock_order_delta() -> None:
    reviewed = compat._REVIEWED_R06_ACCOUNT_LOCK_ORDER_SHA256
    assert set(reviewed) == {
        "universal_entry/engine.py",
        "universal_entry/p90l90_real_contract_v3.py",
        "universal_entry/r06_financial_promotion.py",
        "universal_entry/r07_publication_provenance.py",
        "universal_exit/p90l90_real_closed_exit_port.py",
        "universal_exit/p90l90_real_v3.py",
        "universal_exit/p90l90_real_exit_execution.py",
    }
    assert reviewed["universal_exit/p90l90_real_exit_execution.py"] == (
        "a31cd9c03de6187483b6eb78598b12faeb258ac55221da625d00caec0b3c3358"
    )
    assert compat._reviewed_delta_for_origin(
        set(reviewed),
        origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
    ) == reviewed


def test_r14_r06_origin_accepts_exact_protected_exit_recovery_delta() -> None:
    reviewed = compat._REVIEWED_R06_PROTECTED_EXIT_RECOVERY_SHA256
    assert set(reviewed) == {
        "universal_entry/engine.py",
        "universal_entry/p90l90_real_contract_v3.py",
        "universal_entry/r06_financial_promotion.py",
        "universal_entry/r07_publication_provenance.py",
        "universal_exit/p90l90_real_closed_exit_port.py",
        "universal_exit/p90l90_real_v3.py",
    }
    assert compat._reviewed_delta_for_origin(
        set(reviewed),
        origin_commit=compat._REVIEWED_R06_SOURCE_ORIGIN,
    ) == reviewed
    # This is a preserved historical SHA vector, not a statement about
    # the new HEAD after the explicitly reviewed #854 P90 consumer change.
    assert reviewed["universal_entry/p90l90_real_contract_v3.py"] == (
        "2bdd80448ae7cc6274078939f8b41ebd706b09e089824ec69c99052416395ac7"
    )


_R06_PRE_PROTECTED_EXIT_RECOVERY_RELEASES = (
    "ceff1305195691e3db4d582431a8184947365567",
    "22af6687f2317756cc29c8563cd482b54a925e18",
    "41a707f2e936474735c1f3babec3018d574268bc",
    "7b12a55fd62eb9fd2e935f87cdebf066d303e98f",
    "a13b782b95f4bcfeb169b1a8795a06cd224b8f40",
    "b70b1fd05f955ce273538f6a236d842c818913ce",
    "c4ae9d80ed97260a8e0072c1c20e8f61d6443728",
    "fe03b8d247ae0186b224b1c65e09091150b8049c",
    "11e2ebb3bb87dc2aa79ac2f0a650250c340d5b5c",
    "23bee96f1d55eb2f1fd380f5eb6f30fe40ee5e88",
    "ee77b61802df0c59410e21da697c23718a2159b8",
    "5eec79cf608d226870534210a06046039bdcc96a",
    "49406c5e9d94a6c2028338fb3a48c7d2d300492b",
    "cdbec0afba756c88a5553e16c116401eecd3b4ba",
    "c97a04cc158e0b3456970ae99283e3a6aa8a3812",
)
_R06_PRE_PROTECTED_EXIT_RECOVERY_DIGEST = (
    "d9a9cc3f46b1f469fe1d4033d2f1b1d757baa2a5067dda773f0595a5d05b0604"
)


@pytest.mark.parametrize("release", _R06_PRE_PROTECTED_EXIT_RECOVERY_RELEASES)
def test_r14_pre_protected_exit_rows_keep_exact_historical_digest(
    release: str,
) -> None:
    assert compat._REVIEWED_HISTORICAL_CONSUMERS[release] == (
        compat._R06_PRE_PROTECTED_EXIT_RECOVERY_HISTORICAL_DIGEST
    ) == _R06_PRE_PROTECTED_EXIT_RECOVERY_DIGEST


@pytest.mark.parametrize("release", _R06_PRE_PROTECTED_EXIT_RECOVERY_RELEASES)
def test_r14_historical_d9a9_digest_recomputes_from_git_when_object_available(
    release: str,
) -> None:
    repo = Path.cwd()
    if not (repo / ".git").is_dir():
        worktrees = subprocess.check_output(
            ["git", "worktree", "list", "--porcelain"],
            text=True,
        ).splitlines()
        roots = [
            Path(line.removeprefix("worktree "))
            for line in worktrees
            if line.startswith("worktree ")
        ]
        repo = next(
            (root for root in roots if (root / ".git").is_dir()),
            repo,
        )
    if not (repo / ".git").is_dir():
        pytest.skip("full Git checkout unavailable")
    probe = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{release}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("historical Git object unavailable in this checkout")
    inventory = compat._consumer_inventory_from_git(repo, release)
    digest = hashlib.sha256(compat.CONTRACT_VERSION.encode())
    for relative in sorted(inventory):
        digest.update(relative.encode() + b"\0")
        digest.update(hashlib.sha256(inventory[relative]).digest())
    assert digest.hexdigest() == _R06_PRE_PROTECTED_EXIT_RECOVERY_DIGEST


_R06_PRE_PROMOTION_RELEASES = (
    "1abfd16a10a36128c5da74b2a05844fcf9f7bc62",
    "2f27a371e97a206b0c430e4ddca3d51fd6980bb9",
    "3623ce4f528f01187ffe58285e528ec556e3f613",
    "46c6419e0ea08a6d4ab8895966f079748aaf31f3",
    "52cae12a1f74d58b55c9d681744ab9d572f69f55",
    "5e60bb622fe01db6efe1406399f86b765feabfe5",
    "68edf160aff1b65d9d37e93bc52446f11ebc5afc",
    "72f39e3aa139862842900a9fb9e3cb39911aec7c",
    "759c419dd42dc6b0f048d0bfd917d15f9da4dd18",
    "796a10ab62df1c21dbe4bd72ef4dcbb8cc1b0ee6",
    "7eaf2d71673676ed28f336d0bd8b8d78a921169b",
    "8ff4d34da2f91bdac026488a2d360aabcd7251ba",
    "988fc1ae6aca50acd4f122bbd06856f8c695df2e",
    "bfe40a81ab90b936e61844c337ab966612459a9f",
    "ce212eaef4157bd06afdd5b489e6792269082e4d",
    "dcedda4dd9e47a1ebaa5797f089ce5569f8177a8",
    "f61af319084f4d5bf50ec305ae54aa3ba8391be4",
)


@pytest.mark.parametrize("release", _R06_PRE_PROMOTION_RELEASES)
def test_r14_pre_promotion_attestations_keep_exact_historical_digest(
    release: str,
) -> None:
    assert (
        compat._REVIEWED_HISTORICAL_CONSUMERS[release]
        == compat._R06_PRE_PROMOTION_HISTORICAL_DIGEST
        == "f492f4449816dd9ed4d36b377d3fbc0679c0e007a816c4225e39fbb2ca0843c8"
    )


def test_r14_unlisted_release_does_not_inherit_pre_promotion_digest() -> None:
    assert "0" * 40 not in compat._REVIEWED_HISTORICAL_CONSUMERS


_R06_POST_PROMOTION_RELEASES = (
    "4258d34c16b37c33c63016f39d79002e386aee4e",
    "4f2dca7d2820a4f0474ef32d7135396d35f5153f",
    "5f841e3709b72c9e5a82892570bd36d63296222f",
    "9b0ec2f589787babe88e90bccec661a2a648558f",
    "de7dc6b8646f8f2be1d9a4cd83e1752230e57e27",
    "e88f8ceb602f28c0e220398c66ead856da83b778",
    "f68f0e42d389d626a707495e3e39c4625d434676",
    "f77a074aaf2982dfed881a0efcc80567d449d336",
)



@pytest.mark.parametrize("release", _R06_POST_PROMOTION_RELEASES)
def test_r14_post_promotion_attestations_keep_exact_historical_digest(
    release: str,
) -> None:
    expected = compat._R06_POST_PROMOTION_HISTORICAL_DIGEST
    assert (
        compat._REVIEWED_HISTORICAL_CONSUMERS[release]
        == expected
        == "38b45713f811d96cc8bf1ed48cd98a5f26b4fa3fc26d33a1b6309fc2278e437e"
    )


def test_r14_unlisted_release_does_not_inherit_post_promotion_digest() -> None:
    assert "f" * 40 not in compat._REVIEWED_HISTORICAL_CONSUMERS


# #854 release-preparation regression: the older active R06 source epoch
# already contains these exact append-only release attestations. Both values
# were reconstructed independently from 99 consumer Git blobs for EACH SHA.
_R06_PRE_R10_HISTORICAL_RELEASES = (
    "21385b16898190d8a222b0ee3fa01a48ea514d5f",
    "46cf79ac2ac53872548c8d5e960bacded877a98a",
    "549ba6863556e47adcfab71cee8753b941455b5f",
    "643410ccbf8b97d1a564c95fe3c64eebbd67cdb6",
    "66c35fb0177a929573776b9349a0f28fc318778b",
    "6b49ba6ef6bf3c3041c8b0f5ddee9f4879cd5acd",
    "6feadeef3f3308b7ed45a6d0202105007568f5a5",
    "7608434c84a2bf5546be75bf682e3d212b5f5865",
    "e25e455038aed397507818f0508b9bbfbabc3568",
    "e9d71bfb0729c642707168b74d97c8640f0bb8bf",
)
_R06_PRE_R10_HISTORICAL_DIGEST = (
    "173df8aab8a71bf329c560e010f068618f3abb0ba8722018edd321349211b6a8"
)


def test_r14_r10_release_historical_attestations_exact_allowlist() -> None:
    assert len(_R06_PRE_R10_HISTORICAL_RELEASES) == 10
    assert len(set(_R06_PRE_R10_HISTORICAL_RELEASES)) == 10
    assert compat._R06_20261118_PRE_R10_HISTORICAL_DIGEST == (
        _R06_PRE_R10_HISTORICAL_DIGEST
    )
    assert all(
        compat._REVIEWED_HISTORICAL_CONSUMERS.get(release)
        == _R06_PRE_R10_HISTORICAL_DIGEST
        for release in _R06_PRE_R10_HISTORICAL_RELEASES
    )
    # No lineage-prefix or arbitrary same-looking new release is admitted.
    assert compat._REVIEWED_HISTORICAL_CONSUMERS.get("0" * 40) is None
    assert compat._REVIEWED_HISTORICAL_CONSUMERS.get(
        "6c4027ca77811df3bafd42516df1cbd05f5c385b"
    ) is None


@pytest.mark.parametrize("release", _R06_PRE_R10_HISTORICAL_RELEASES)
def test_r14_r10_historical_99_consumer_git_objects_exact(
    release: str,
) -> None:
    root = Path.cwd()
    if not (root / ".git").is_dir():
        pytest.skip("full Git checkout unavailable")
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{release}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip("exact historical commit missing in checkout")
    inventory = compat._consumer_inventory_from_git(root, release)
    assert len(inventory) == 99
    digest = hashlib.sha256(compat.CONTRACT_VERSION.encode())
    for relative in sorted(inventory):
        digest.update(relative.encode() + b"\0")
        digest.update(hashlib.sha256(inventory[relative]).digest())
    assert digest.hexdigest() == _R06_PRE_R10_HISTORICAL_DIGEST


def test_r06_component_uses_verified_cohort_without_relabelling_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    root = tmp_path / ("a" * 40)
    module = root / "src/bybit_workbench/universal_entry/p90l90_real_source_compatibility.py"
    monkeypatch.setattr(compat, "__file__", str(module))
    monkeypatch.setattr(compat, "_R06_COMPONENT_PARENTS", {tmp_path: "manifest.json"})
    cohort = compat._R06_SOURCE_COHORT
    producer = "b" * 40
    checks: list[object] = []

    def verify(path, actual_cohort):
        assert path == root and actual_cohort == cohort
        checks.append("component_bytes")
        return compat._R06_SOURCE_DIGEST

    def inspect(connection, **kwargs):
        assert checks == ["component_bytes"]
        assert kwargs["loaded_commit"] == cohort
        assert kwargs["cohort_digest"] == compat._R06_SOURCE_DIGEST
        checks.append("registered_cohort")
        return compat.P90RealSourceIdentity(kwargs["epoch_id"], producer, cohort,
                                             frozenset({producer}))

    monkeypatch.setattr(compat, "_registered_r06_cohort_digest", verify)
    monkeypatch.setattr(compat, "_inspect_real_source_contract", inspect)
    assert compat.inspect_r06_checkpoint_writers(
        object(), epoch_id="epoch", cohort=cohort, bundles=()) == frozenset({producer})
    assert checks == ["component_bytes", "registered_cohort"]

    def reject(*args):
        raise compat.P90RealSourceCompatibilityUnverified("COMPONENT_BYTES_CHANGED")

    monkeypatch.setattr(compat, "_registered_r06_cohort_digest", reject)
    with pytest.raises(compat.P90RealSourceCompatibilityUnverified,
                       match="COMPONENT_BYTES_CHANGED"):
        compat.inspect_r06_checkpoint_writers(
            object(), epoch_id="epoch", cohort=cohort, bundles=())
    assert checks == ["component_bytes", "registered_cohort"]

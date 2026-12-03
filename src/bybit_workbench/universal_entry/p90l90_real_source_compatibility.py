"""Reviewed REAL data-origin / executable-release compatibility, never an ARM.

The Observer only reads attestations. Registration is a separate operator
operation, preserving every existing epoch/checkpoint and the native-gap gates.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .fingerprint import canonical_json, fingerprint
from .p90l90_causal_transport_join import P90L90CausalTransportJoin
from .p90l90_legacy_strategy import MAIN_ID, SUB_ID
from .p90l90_native_sequence_id_journal import P90NativeSequenceIdJournal
from .p90l90_real_contract_v3 import ALLOWED_SYMBOLS, VERSION

CONTRACT_VERSION = "P90_REAL_SOURCE_RELEASE_COMPATIBILITY_V2"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_EPOCH = re.compile(r"p90-real-epoch-[0-9a-f]{40}\Z")
_SYMBOLS = frozenset().union(*ALLOWED_SYMBOLS.values())
_TABLE = "strategy_entry.p90l90_real_source_release_compatibility"
# Exact historical producers reviewed for the Entry -> Exit ownership fix.
# Their evidence remains bound to their own code, not rewritten to current code.
# This NEVER approves the loaded executable using an older producer's digest.
_REVIEWED_HISTORICAL_CONSUMERS = dict.fromkeys((
    "3682292450a6f6e2f49f67e30e473ab035a0e27d",
    "aa65991b7e704fdbd87b8f3ca158add94cb76d53",
    "1fc88f96f110337bfe575c4caaba48b5cdbaa134",
    "0044d4eabd89b762641e7468e56161d707b07ea5",
), "e455220878f19f5d1fd530abdb98b7d379a67fbe5a911f378747b8d1301979a9")

# Exact Git-verified consumer inventories from the subsequent deployed releases.
# The durable compatibility rows are evidence about THOSE historical releases;
# they must not be compared against the newly loaded release's consumer digest.
# Verified using all 93 inventory files at the immutable Git SHAs, not copied
# from PostgreSQL or inferred from ancestry. Existing rows are never rewritten.
_REVIEWED_HISTORICAL_CONSUMERS.update({
    "741984632f5b613fcc2df84a21dbd1ac5e4fd3f9":
        "71458d52d543ff91350d51999bbefcfa0b8e7fd1a8b7feee4e9c9edbb6367c8e",
    "ef2ac6460bf5bd75f56fe7b6a112b3852fec271d":
        "71458d52d543ff91350d51999bbefcfa0b8e7fd1a8b7feee4e9c9edbb6367c8e",
    # Immutable original 93-file consumer digests from the EXACT Git commits.
    # Historical attestation contents remain append-only and never relabelled.
    "a2c947e81aeeeb028f71750ceb58cff0fd3dacdc":
        "ccc5f7629a3a80e6daf2e59952cb67a5bb7dd8de33d5bc8c6c83017706dfd279",
    "2290b2aec351de43e69b02565588e076024c8352":
        "ccc5f7629a3a80e6daf2e59952cb67a5bb7dd8de33d5bc8c6c83017706dfd279",
})

# The ACTIVE R06 physical source epoch accumulated these append-only
# compatibility attestations before #786 introduced the financial promotion
# consumer. Their exact consumer inventories were reconstructed from immutable
# Git objects and all hash to this historical digest. Keep each row bound to
# its own release bytes; never compare it to a later loaded consumer digest.
_R06_PRE_PROMOTION_HISTORICAL_DIGEST = (
    "f492f4449816dd9ed4d36b377d3fbc0679c0e007a816c4225e39fbb2ca0843c8"
)
_REVIEWED_HISTORICAL_CONSUMERS.update(dict.fromkeys((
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
), _R06_PRE_PROMOTION_HISTORICAL_DIGEST))

# After the R06 financial-promotion consumer landed, the same ACTIVE physical
# source epoch accumulated a second exact historical consumer inventory before
# #795 changed Engine again. These eight append-only attestations were
# independently reconstructed from immutable Git objects (99 consumer files
# each) and all hash to this exact contract digest. Preserve their historical
# bytes; do not relabel old rows as the current release.
_R06_POST_PROMOTION_HISTORICAL_DIGEST = (
    "38b45713f811d96cc8bf1ed48cd98a5f26b4fa3fc26d33a1b6309fc2278e437e"
)
_REVIEWED_HISTORICAL_CONSUMERS.update(dict.fromkeys((
    "4258d34c16b37c33c63016f39d79002e386aee4e",
    "4f2dca7d2820a4f0474ef32d7135396d35f5153f",
    "5f841e3709b72c9e5a82892570bd36d63296222f",
    "9b0ec2f589787babe88e90bccec661a2a648558f",
    "de7dc6b8646f8f2be1d9a4cd83e1752230e57e27",
    "e88f8ceb602f28c0e220398c66ead856da83b778",
    "f68f0e42d389d626a707495e3e39c4625d434676",
    "f77a074aaf2982dfed881a0efcc80567d449d336",
), _R06_POST_PROMOTION_HISTORICAL_DIGEST))


# #786..#817 releases kept one exact 99-file consumer inventory while
# release/observer/Exit adapters evolved outside that inventory. Once #820
# intentionally changed two closed-Exit consumer bytes, these append-only rows
# became historical and must remain bound to THEIR exact Git-reconstructed
# digest. Never relabel them to the newly loaded consumer digest.
_R06_PRE_PROTECTED_EXIT_RECOVERY_HISTORICAL_DIGEST = (
    "d9a9cc3f46b1f469fe1d4033d2f1b1d757baa2a5067dda773f0595a5d05b0604"
)
_REVIEWED_HISTORICAL_CONSUMERS.update(dict.fromkeys((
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
), _R06_PRE_PROTECTED_EXIT_RECOVERY_HISTORICAL_DIGEST))


# #820/#823 share the next exact 99-file consumer inventory. Once #824
# changes p90l90_real_exit_execution.py, these append-only rows become
# historical and must retain THEIR Git-reconstructed b070... digest. This is
# provenance compatibility only; it grants no Strategy, Exit, LIVE or ARM right.
_R06_PRE_ACCOUNT_LOCK_ORDER_HISTORICAL_DIGEST = (
    "b0707d2a116e6b725c2c27fa82dc62b997477bf5657d110eaab367e6282bb11e"
)
_REVIEWED_HISTORICAL_CONSUMERS.update(dict.fromkeys((
    "d11dc60b3be541bd0dc6c3a5a45d65fbb0e182ae",
    "bcd8a0a7b465619c4ef2c7128d85b8564b79e64f",
), _R06_PRE_ACCOUNT_LOCK_ORDER_HISTORICAL_DIGEST))


# #854 post-merge production release diagnostic 2026-11-19: before the
# verified R10 consumer change, ten already-registered ACTIVE-R06-source
# releases shared one immutable 99-file consumer inventory. Every digest
# below was RECOMPUTED directly from its own immutable Git commit objects
# by the approved read-only cripta actor (not trusted from production SQL).
# Preserve their append-only historical attestations exactly as written.
# This is NOT approval to reuse an old digest for the newly loaded release:
# inspect_real_source_identity separately demands the current consumer
# contract for the exact new release, and unknown releases still fail closed.
_R06_20261118_PRE_R10_HISTORICAL_DIGEST = (
    "173df8aab8a71bf329c560e010f068618f3abb0ba8722018edd321349211b6a8"
)
_REVIEWED_HISTORICAL_CONSUMERS.update(dict.fromkeys((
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
), _R06_20261118_PRE_R10_HISTORICAL_DIGEST))


# #862 first production attempt (2026-11-19) stopped before code cutover:
# two previously registered releases under the ACTIVE R06 physical origin
# have the same exact 99-file historical consumer inventory. Independent
# cripta-owned immutable Git worktree 7068bd5... recomputed this SHA256
# contract digest; c25c2d... -> 7068bd5... changes no consumer paths.
# Preserve their DB attestations verbatim. This does NOT authorize using the
# old digest for the new loaded release, nor grant any ARM/Exchange permission.
_R06_PRE_TRAIL035_860_HISTORICAL_DIGEST = (
    "7ac7dbbf11c14c1c1d9fecb387ecb932bc3236da4d64f7622e634c290ae37ddd"
)
_REVIEWED_HISTORICAL_CONSUMERS.update(dict.fromkeys((
    "c25c2d433757842d7415fbe21bdb1d2a420f45b1",
    "7068bd5bfc8971d4fb22b69c93e6347e0010019c",
), _R06_PRE_TRAIL035_860_HISTORICAL_DIGEST))

# #865: the 12 pre-component-policy releases were already registered under
# the ACTIVE R06 origin. Their 101-file digests were independently rebuilt
# from their exact Git objects before accepting the historical attestations.
# Only these releases keep this old digest; the loaded release still needs
# its own current digest and a separate exact registration.
_R06_PRE_COMPONENT_POLICY_865_HISTORICAL_DIGEST = (
    "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"
)
_REVIEWED_HISTORICAL_CONSUMERS.update(dict.fromkeys((
    "4526c193f3aea765ce804e43384a1926ddfb5c74",
    "8bd45e9874d6ce811d7261ee152fc2c43729e1b9",
    "b41a00ebd84d1b9d46a8d35e8766c90600192992",
    "b6fdfcfa1fde70caee1c24dd84533ad433eb5431",
    "b9eef438861174dca62719662e10fc3e7683c028",
    "bcfeb2860e88deb38e0fa113ef136901459b8f4a",
    "c5d355b02d59aa068d7858bd0428ebd9788e7e19",
    "dd9f081511782d25fff9ee55908288252ace2d66",
    "f20270e835202d5609e7a7b980d8e6565903d261",
    "f77943c3695f4d297d11c2053f4a720ffad33522",
    "fe807bfa9cd3e6f11fd9df2ee7dc57d21f49db7d",
    "ff9b48f9d81b321fa231bffde3dcb25982105024",
), _R06_PRE_COMPONENT_POLICY_865_HISTORICAL_DIGEST))


# These wiring adapters are reviewed in the release diff. All Strategy,
# Entry/Exit algorithms, codecs, contracts, account and private-proof modules
# below remain byte-identical to the retained origin release.
_ADAPTERS = frozenset({
    "p90l90_real_source_compatibility.py",
    "p90l90_real_open_restart.py",
    "p90l90_real_restart_recovery.py",
})

# Reviewed bugfix delta from the retained origin 08344a12... into the
# integrated stabilization release.  These are consumer/transport fixes, not
# Strategy/EntryPlan/ExitPlan policy changes.  Registration accepts exactly
# this delta and exact bytes; any other consumer change remains fail-closed.
# 2026-11-08 reviewed bugfix PR #505: restore only original native MFE
# historical prefix proof with strict fresh CURRENT exit tick unchanged.
# Exactly three existing consumer bytes below are re-attested; no new
# consumer, Strategy/ExitPlan, account identity or Exchange permission.
# Historical origin release hashes and all negative delta checks are retained.
REVIEWED_BUGFIX_CONSUMER_SHA256 = {
    "universal_entry/p90l90_atomic_paper_checkpoint.py":
        "737fdd8020c255b8aee7616c4dac2050fc415cd25c40db574f41ded332d9e5d0",
    "universal_entry/p90l90_atomic_real_epoch_checkpoint.py":
        "5836e301977d6f84131f583fe067d5b766fb96bfcd4ab6508826c53a8cad280c",
    "universal_entry/p90l90_causal_transport_join.py":
        "7905ac5ac1bbb581ad0ebca17d32adedbe10abc756ec6e493d182b1ad5efbb3b",
    "universal_entry/p90l90_causal_transport_store.py":
        "5fe47593b7672ced88980e664c6c098541392988c6cfb1c53e7381f34d7fa5b0",
    "universal_entry/p90l90_native_sequence_id_journal.py":
        "d04dbd48d07f66bfd33d999886cba9a00a443903d7034c3ff8b25523447fefec",
    "universal_entry/p90l90_observer_paper_consumer.py":
        "788c4b964cbb88d114882f6ff9e55f1e32b7c3468352c36f824132d7fd155e53",
    # Owner-reviewed native attestor correction under ARCH §60.2.1:
    # optional complete native evidence does not replace signed account,
    # original epoch or open-position Exit/MFE verification.
    "universal_entry/p90l90_real_bounded_native_restart.py":
        "b989475fbe499c5eb139ea19998b3a3ad5c2cdb3451bc8b9dab3d3f23a18726c",
    "universal_entry/p90l90_real_observer_runtime.py":
        "eac3020627c0e5baeb9fb337ac88b3a6f7c16938689167587f66a03d739fba5f",
    "universal_entry/p90l90_real_shared_candle_ledger.py":
        "67baca3d0e8e73be61859a053052c4691f108a1adb98f8aa8dccc8069a6e1401",
    "universal_entry/p90l90_shared_candle_bridge.py":
        "01bfb15924c9fcae07b70568e79327d5426e015f5879c8fc8bf7dd4431f0ba2f",
    "universal_exit/p90l90_real_exit_port.py":
        "26303ac77d846867e9c6c89ceac67752625f7d212a4b527362dbdbd192d3517d",
    "universal_exit/p90l90_real_mfe.py":
        "b5ea55aabc32a8860de421411b45990662c2a6b7111f53a18cae2c7603cac48f",
    "universal_exit/p90l90_real_mfe_ledger.py":
        "c7410ac6838e8edff84f64b20aa451b60568ca54d98d9aae1e077d0d7b6d8e8d",
    # Reviewed WS reconnect diagnostic: gap counters are scoped to the
    # NEW transport session; the old durable native cursor is not recovered
    # or forgiven. This exact delta is tested independently in trade_mirror.
    "universal_entry/trade_mirror.py":
        "228a92991c4ab3bd31506bd40bfc55e9a30a237cdda4f23921005586808d4c1a",
    "universal_exit/p90l90_real_runtime_ports.py":
        "998f8cb804e1e57321b1925739a92e60bfc0db1061f4654596673e46fd860442",
}


# The 2026-11-08 independent native MarketSource deployment contains two
# reviewed fail-closed Exit/IPC fixes. Both changed bytes are bound to the
# exact original epoch; additional consumer changes remain unapproved.
_REVIEWED_20261108_SOURCE_ORIGIN = (
    "6dc3c362d45edc09450323ba080ab0b55c9ffdc2"
)
_REVIEWED_20261108_EXIT_IPC_SHA256 = {
    # #824 preserves the same fail-closed execution contract but moves the
    # exact account advisory lock ahead of position-dependent writes. This
    # reviewed byte change fixes a DB lock-order deadlock; it grants no new
    # Exit action, permission, account, symbol or Strategy behavior.
    "universal_exit/p90l90_real_exit_execution.py":
        "a31cd9c03de6187483b6eb78598b12faeb258ac55221da625d00caec0b3c3358",
    "universal_exit/p90l90_real_private_ipc.py":
        "5bf3fab7a9d4fb3efa347d704a65083d3eac978701413aa65476bcb58239d5db",
}

# R14/follow-up release preparation can encounter the still-ACTIVE R06 physical
# source epoch while the loaded consumer inventory already contains the exact
# R06 financial-promotion handoff, R07 provenance fence, R10 PG-publication
# execution contract and the #795 explicit R06 REAL source-only candidate path
# accepted in #470/#642. Bind that historical origin only to these immutable
# reviewed bytes. This is compatibility evidence, not Strategy/Entry/Exit
# permission.
_REVIEWED_R06_SOURCE_ORIGIN = (
    "99a1ba4c16edbe5cb32022addf6c52888574716d"
)
_REVIEWED_R07_R10_PUBLIC_SOURCE_SHA256 = {
    # #795: explicit R06 source-only REAL candidate validation preserves the
    # generic financial-admission prohibition and emits no decision/request.
    "universal_entry/engine.py":
        "4ee56b05d03d440f2b0cd36264411fd3f2294f53f78f37b9b53b585336889797",
    "universal_entry/p90l90_real_contract_v3.py":
        "2bdd80448ae7cc6274078939f8b41ebd706b09e089824ec69c99052416395ac7",
    # #642/#865: account-scoped R06 financial promotion remains a reviewed
    # Universal Entry consumer. An independently attested component may own the
    # source checkpoint; this still grants no LIVE or arm authority.
    "universal_entry/r06_financial_promotion.py":
        "ff63a1ac6f854dc1e47b509cec852ac6820777363d68024d5fee0dc6c5af73b6",
    # #642: R06 promotion permits the exact publication containing the
    # native event to commit after event/request time, bounded to the same 5s
    # freshness window. This reviewed byte change grants no LIVE permission.
    "universal_entry/r07_publication_provenance.py":
        "82652dd4914672f29ad46fbf48146b0dbf61d412c16ddfcd3f45264aa7ec6f28",
}


# #820 completes the already-reviewed protected-position recovery semantics:
# terminal first-fill TRAIL035 miss remains non-repairable, but exact durable
# proof may no longer strand closed-5m RAW Exit. These two bytes are the ONLY
# additional consumer changes accepted against the same physical R06 origin.
_REVIEWED_R06_PROTECTED_EXIT_RECOVERY_SHA256 = {
    **_REVIEWED_R07_R10_PUBLIC_SOURCE_SHA256,
    "universal_exit/p90l90_real_closed_exit_port.py":
        "d45e1e623aa5108472694e880d31a63667d6034959642a6b36314cb7c043098e",
    "universal_exit/p90l90_real_v3.py":
        "bf6c4fdf5490ffa5e4e379a32dc8ffc0709dfadc3337fea9c6a06964f28f47c5",
}


# #824 adds one reviewed orchestration-only consumer byte to the same
# physically accepted R06 source origin. The only semantic change is lock
# acquisition order: exact account advisory lock before any position-dependent
# Exit persistence. Trading policy and requested mutations are unchanged.
_REVIEWED_R06_ACCOUNT_LOCK_ORDER_SHA256 = {
    **_REVIEWED_R06_PROTECTED_EXIT_RECOVERY_SHA256,
    "universal_exit/p90l90_real_exit_execution.py":
        "a31cd9c03de6187483b6eb78598b12faeb258ac55221da625d00caec0b3c3358",
}


# #854 owner-approved R10 P90 pre-send proof adds one deterministic, reviewed
# consumer byte change. The retained R06 physical source origin, all original
# historical producer attestations and earlier reviewed hash vectors remain
# unchanged. The adapter/reader edits outside this consumer inventory are
# covered by the release diff and independent R10/Exit negative tests.
_REVIEWED_R06_ACCOUNT_LOCK_ORDER_R10_854_SHA256 = {
    **_REVIEWED_R06_ACCOUNT_LOCK_ORDER_SHA256,
    "universal_entry/p90l90_real_contract_v3.py":
        "eeee1198827b8c42f233c9dd0faef66febbf97cffb1d882a173d54a7bb30ab21",
}


# #860: exact cripta-actor SHA256 attestation of the current full consumer
# delta against the ACTIVE physical R06 source origin. Historical reviewed
# hash vectors remain frozen; this is not ARM or Exchange authorization.
_REVIEWED_R06_P90_TRAIL035_PERSISTENT_860_SHA256 = {
    **_REVIEWED_R06_ACCOUNT_LOCK_ORDER_R10_854_SHA256,
    "universal_exit/p90l90_real_v3.py":
        "a553b1695a7c5588d43cf92a1a7443739ea4e816ef2aa51b05cec9634d806b21",
    "universal_exit/p90l90_real_exit_execution.py":
        "2aa05359cf468f41087374d694ec21967949c7dfb0b0bd8ac3fc671cf139a348",
    "universal_exit/p90l90_exchange_safety.py":
        "9470a4798a20247ac92471a740f0dc7f25888d0d92b6688f69257ce17162c543",
    "universal_exit/p90l90_real_trail_reconcile.py":
        "d015f0cf66edea2b7147576c5c16e694be1fd71d964f77094414e86bc2830f53",
    "universal_exit/p90l90_real_recovery_send.py":
        "43ee81841f0d215c51f14a761bb5b428ba5be984c5bf779357ed07f43d829aec",
}


# Exact additional R06 component policy adapter. The previous reviewed
# whole-release vector remains valid for historical, unchanged releases.
_REVIEWED_R06_COMPONENT_POLICY_865_SHA256 = {
    **_REVIEWED_R06_P90_TRAIL035_PERSISTENT_860_SHA256,
    "universal_entry/r06_financial_promotion.py":
        "b36e00829de6405cdfcebbf4aa881fca757f5e7f8bcec62968e7c4bd688c9aab",
}


def _reviewed_delta_for_origin(
    changed: set[str], *, origin_commit: str,
    current_hashes: dict[str, str] | None = None,
) -> dict[str, str]:
    if (origin_commit == _REVIEWED_R06_SOURCE_ORIGIN
            and changed == set(_REVIEWED_R06_COMPONENT_POLICY_865_SHA256)
            and current_hashes is not None
            and all(current_hashes.get(k) == v
                    for k, v in _REVIEWED_R06_COMPONENT_POLICY_865_SHA256.items())):
        return _REVIEWED_R06_COMPONENT_POLICY_865_SHA256
    if (
        origin_commit == _REVIEWED_R06_SOURCE_ORIGIN
        and changed == set(_REVIEWED_R06_P90_TRAIL035_PERSISTENT_860_SHA256)
    ):
        return _REVIEWED_R06_P90_TRAIL035_PERSISTENT_860_SHA256
    if (
        origin_commit == _REVIEWED_R06_SOURCE_ORIGIN
        and changed == set(_REVIEWED_R06_ACCOUNT_LOCK_ORDER_SHA256)
    ):
        # Select a frozen reviewed vector only when the entire exact byte
        # inventory matches it. Never infer compatibility from changed paths
        # alone, and never relabel old historical attestations.
        if current_hashes is not None and all(
            current_hashes.get(relative) == sha
            for relative, sha in _REVIEWED_R06_ACCOUNT_LOCK_ORDER_R10_854_SHA256.items()
        ):
            return _REVIEWED_R06_ACCOUNT_LOCK_ORDER_R10_854_SHA256
        return _REVIEWED_R06_ACCOUNT_LOCK_ORDER_SHA256
    if (
        origin_commit == _REVIEWED_R06_SOURCE_ORIGIN
        and changed == set(_REVIEWED_R06_PROTECTED_EXIT_RECOVERY_SHA256)
    ):
        return _REVIEWED_R06_PROTECTED_EXIT_RECOVERY_SHA256
    if (
        origin_commit == _REVIEWED_R06_SOURCE_ORIGIN
        and changed == set(_REVIEWED_R07_R10_PUBLIC_SOURCE_SHA256)
    ):
        return _REVIEWED_R07_R10_PUBLIC_SOURCE_SHA256
    if (
        origin_commit == _REVIEWED_20261108_SOURCE_ORIGIN
        and changed == set(_REVIEWED_20261108_EXIT_IPC_SHA256)
    ):
        return _REVIEWED_20261108_EXIT_IPC_SHA256
    _require(
        changed == set(REVIEWED_BUGFIX_CONSUMER_SHA256),
        "UNREVIEWED_CONSUMER_DELTA",
    )
    return REVIEWED_BUGFIX_CONSUMER_SHA256


class P90RealSourceCompatibilityUnverified(RuntimeError):
    pass


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise P90RealSourceCompatibilityUnverified("P90_REAL_SOURCE_COMPATIBILITY_" + reason)


@dataclass(frozen=True, slots=True)
class P90RealSourceIdentity:
    epoch_id: str
    origin_commit: str
    loaded_commit: str
    approved_producers: frozenset[str]


def _consumer_inventory(root: Path) -> tuple[Path, dict[str, Path]]:
    package = root / "src/bybit_workbench"
    paths: list[Path] = []
    for directory in ("universal_entry", "universal_exit"):
        found = sorted((package / directory).glob("*.py"))
        _require(bool(found), "CONSUMER_FILES_MISSING")
        paths.extend(p for p in found if p.name not in _ADAPTERS)
    for name in ("strategy_position.py", "exchange_position_identity.py",
                 "domain/models.py", "market_data/shared_closed_candles.py"):
        paths.append(package / name)
    inventory: dict[str, Path] = {}
    for item in paths:
        _require(item.is_file() and not item.is_symlink(), "CONSUMER_FILE_UNVERIFIED")
        relative = item.relative_to(package).as_posix()
        _require(relative not in inventory, "CONSUMER_FILE_DUPLICATE")
        inventory[relative] = item
    return package, inventory


def consumer_contract_digest(root: Path | None = None) -> str:
    """Exact loaded-consumer bytes, independently bound to contract V2."""
    root = root or Path(__file__).resolve().parents[3]
    _package, inventory = _consumer_inventory(root)
    digest = hashlib.sha256(CONTRACT_VERSION.encode())
    for relative in sorted(inventory):
        digest.update(relative.encode() + b"\0")
        digest.update(hashlib.sha256(inventory[relative].read_bytes()).digest())
    return digest.hexdigest()


def verify_reviewed_bugfix_delta(*, current_root: Path, origin_root: Path) -> None:
    """Allow only the reviewed stabilization delta; no ancestry shortcut."""
    _current_package, current = _consumer_inventory(current_root)
    _origin_package, origin = _consumer_inventory(origin_root)
    changed = {
        relative
        for relative in set(current) | set(origin)
        if relative not in current
        or relative not in origin
        or current[relative].read_bytes() != origin[relative].read_bytes()
    }
    # A new release may contain only Dashboard/independent adapter fixes.
    # Identical original consumer bytes are stronger evidence than a
    # stabilization delta and must not be forced through its OLD exact set.
    # Registration still requires separate plan/checkpoint/epoch attestation.
    if not changed:
        return
    reviewed = _reviewed_delta_for_origin(
        changed,
        origin_commit=origin_root.resolve().name,
        current_hashes={
            relative: hashlib.sha256(current[relative].read_bytes()).hexdigest()
            for relative in changed if relative in current
        },
    )
    for relative, expected in reviewed.items():
        item = current.get(relative)
        if item is None:
            raise P90RealSourceCompatibilityUnverified(
                "P90_REAL_SOURCE_COMPATIBILITY_REVIEWED_BUGFIX_FILE_MISSING"
            )
        actual = hashlib.sha256(item.read_bytes()).hexdigest()
        _require(actual == expected, "REVIEWED_BUGFIX_CONTENT_DRIFT")


def _git_bytes(source_checkout: Path, *args: str) -> bytes:
    _require(
        source_checkout.is_dir()
        and (source_checkout / ".git").is_dir()
        and not source_checkout.is_symlink(),
        "ORIGIN_GIT_REPOSITORY_INVALID",
    )
    result = subprocess.run(
        ("git", "-C", str(source_checkout), *args),
        capture_output=True,
        check=False,
    )
    _require(result.returncode == 0, "ORIGIN_GIT_READ_FAILED")
    return result.stdout


def _consumer_inventory_from_git(
    source_checkout: Path, origin_commit: str,
) -> dict[str, bytes]:
    """Read exact historical consumer bytes from local Git; never fetch/network."""
    _require(_SHA.fullmatch(origin_commit) is not None, "ORIGIN_GIT_COMMIT_INVALID")
    try:
        commit_probe = subprocess.run(
            ("git", "-C", str(source_checkout), "cat-file", "-t", origin_commit),
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise P90RealSourceCompatibilityUnverified(
            "P90_REAL_SOURCE_COMPATIBILITY_ORIGIN_GIT_READ_FAILED"
        ) from exc
    _require(commit_probe.returncode == 0, "ORIGIN_GIT_COMMIT_MISSING")
    _require(commit_probe.stdout.strip() == b"commit", "ORIGIN_GIT_COMMIT_INVALID")
    package_prefix = "src/bybit_workbench/"
    shared = {
        "strategy_position.py",
        "exchange_position_identity.py",
        "domain/models.py",
        "market_data/shared_closed_candles.py",
    }
    raw = _git_bytes(
        source_checkout,
        "ls-tree",
        "-r",
        "--name-only",
        origin_commit,
        "--",
        package_prefix + "universal_entry",
        package_prefix + "universal_exit",
        *(package_prefix + name for name in sorted(shared)),
    )
    inventory: dict[str, bytes] = {}
    for full in raw.decode("utf-8").splitlines():
        if not full.startswith(package_prefix):
            continue
        relative = full[len(package_prefix):]
        path = Path(relative)
        include = (
            (
                path.parent.as_posix() in {"universal_entry", "universal_exit"}
                and path.suffix == ".py"
                and path.name not in _ADAPTERS
            )
            or relative in shared
        )
        if not include:
            continue
        _require(relative not in inventory, "CONSUMER_FILE_DUPLICATE")
        inventory[relative] = _git_bytes(
            source_checkout, "show", f"{origin_commit}:{full}"
        )
    _require(
        any(name.startswith("universal_entry/") for name in inventory)
        and any(name.startswith("universal_exit/") for name in inventory)
        and shared.issubset(inventory),
        "ORIGIN_GIT_CONSUMER_FILES_MISSING",
    )
    return inventory


def verify_reviewed_bugfix_delta_from_git(
    *, current_root: Path, source_checkout: Path, origin_commit: str,
) -> None:
    """Compare current consumer bytes to the exact active-epoch Git commit."""
    _current_package, current = _consumer_inventory(current_root)
    origin = _consumer_inventory_from_git(source_checkout, origin_commit)
    changed = {
        relative
        for relative in set(current) | set(origin)
        if relative not in current
        or relative not in origin
        or current[relative].read_bytes() != origin[relative]
    }
    # A new release may contain only Dashboard/independent adapter fixes.
    # Identical original consumer bytes are stronger evidence than a
    # stabilization delta and must not be forced through its OLD exact set.
    # Registration still requires separate plan/checkpoint/epoch attestation.
    if not changed:
        return
    reviewed = _reviewed_delta_for_origin(
        changed,
        origin_commit=origin_commit,
        current_hashes={
            relative: hashlib.sha256(current[relative].read_bytes()).hexdigest()
            for relative in changed if relative in current
        },
    )
    for relative, expected in reviewed.items():
        item = current.get(relative)
        if item is None:
            raise P90RealSourceCompatibilityUnverified(
                "P90_REAL_SOURCE_COMPATIBILITY_REVIEWED_BUGFIX_FILE_MISSING"
            )
        _require(
            hashlib.sha256(item.read_bytes()).hexdigest() == expected,
            "REVIEWED_BUGFIX_CONTENT_DRIFT",
        )


def plan_pair_digest(bundles: tuple[object, ...]) -> str:
    rows = []
    for raw in bundles:
        b: Any = raw
        _require(b.card.strategy_id in (MAIN_ID, SUB_ID)
                 and b.card.strategy_version == VERSION
                 and b.activation.enabled
                 and b.activation.strategy_id == b.card.strategy_id
                 and b.entry_plan.strategy_activation_id == b.activation.activation_id,
                 "PLAN_PAIR_UNVERIFIED")
        rows.append({
            "strategy_id": b.card.strategy_id,
            "strategy_version": b.card.strategy_version,
            "activation_id": b.activation.activation_id,
            "config": b.card.strategy_config_fingerprint,
            "entry": b.entry_plan.entry_plan_fingerprint,
            "exit": b.exit_plan.exit_plan_fingerprint,
        })
    _require(len(rows) == 2 and {r["strategy_id"] for r in rows} == {MAIN_ID, SUB_ID},
             "EXACT_TWO_PLANS_REQUIRED")
    return fingerprint(sorted(rows, key=lambda r: r["strategy_id"]))


def checkpoint_evidence(connection: Any, *, epoch_id: str, origin: str,
                        approved: frozenset[str]) -> list[dict[str, Any]]:
    rows = connection.execute(
        """SELECT symbol,checkpoint_json,entry_checkpoint_json,source_commit,
                  generation,writer_release_commit
             FROM strategy_entry.p90l90_real_causal_checkpoints
            WHERE epoch_id=%s ORDER BY symbol""", (epoch_id,),
    ).fetchall()
    _require(len(rows) == 5 and {r[0] for r in rows} == _SYMBOLS,
             "EXACT_FIVE_CHECKPOINTS_REQUIRED")
    result = []
    for symbol, snapshot, entry, commit, generation, writer in rows:
        _require(commit == origin and (writer or origin) in approved
                 and type(generation) is int and generation >= 0
                 and isinstance(entry, dict), "CHECKPOINT_PROVENANCE_UNVERIFIED")
        join = P90L90CausalTransportJoin.restore(snapshot)
        P90NativeSequenceIdJournal(
            connection, mode="REAL", source_epoch_id=epoch_id,
            source_commit=origin, symbol=symbol,
        ).verify(join)
        _require(join.symbol == symbol, "CHECKPOINT_SYMBOL_DRIFT")
        result.append({"symbol": symbol, "checkpoint": snapshot, "entry": entry,
                       "source_commit": commit, "generation": generation,
                       "writer_release_commit": writer})
    return result


def _inspect_real_source_contract(
    connection: Any, *, epoch_id: str, loaded_commit: str,
    bundles: tuple[object, ...], cohort_digest: str | None = None,
) -> P90RealSourceIdentity:
    """Internal strict registry validator; caller owns actual code/cohort proof."""
    _require(_SHA.fullmatch(loaded_commit) is not None
             and _EPOCH.fullmatch(epoch_id) is not None, "IDENTITY_INVALID")
    row = connection.execute(
        """SELECT source_commit,status FROM strategy_entry.p90l90_real_source_epochs
            WHERE epoch_id=%s""", (epoch_id,),
    ).fetchone()
    _require(row is not None and row[1] == "ACTIVE"
             and isinstance(row[0], str) and _SHA.fullmatch(row[0]) is not None,
             "EPOCH_NOT_ACTIVE")
    origin = row[0]
    if origin == loaded_commit:
        return P90RealSourceIdentity(epoch_id, origin, loaded_commit, frozenset({origin}))
    rows = connection.execute(
        f"""SELECT loaded_commit,origin_commit,contract_version,consumer_digest,
                   plan_pair_digest,checkpoint_digest,checkpoint_evidence
              FROM {_TABLE} WHERE epoch_id=%s ORDER BY loaded_commit""", (epoch_id,),
    ).fetchall()
    contract = consumer_contract_digest() if cohort_digest is None else cohort_digest
    plans = plan_pair_digest(bundles)
    approved = {origin}
    recorded_producers = {origin, *(r[0] for r in rows)}
    for release, saved_origin, version, code, pair, checksum, evidence in rows:
        _require(isinstance(release, str) and _SHA.fullmatch(release) is not None
                 and saved_origin == origin and version == CONTRACT_VERSION
                 and (
                     code == contract
                     or (release != loaded_commit
                         and _REVIEWED_HISTORICAL_CONSUMERS.get(release) == code)
                 ) and pair == plans
                 and isinstance(checksum, str) and _DIGEST.fullmatch(checksum) is not None
                 and isinstance(evidence, list) and len(evidence) == 5
                 and {x.get("symbol") for x in evidence if isinstance(x, dict)} == _SYMBOLS
                 and fingerprint(evidence) == checksum,
                 "ATTESTATION_CORRUPT_OR_INCOMPATIBLE")
        for item in evidence:
            _require(isinstance(item, dict)
                     and set(item) == {"symbol", "checkpoint", "entry", "source_commit",
                                       "generation", "writer_release_commit"}
                     and item["source_commit"] == origin
                     and (item["writer_release_commit"] or origin) in recorded_producers
                     and type(item["generation"]) is int and item["generation"] >= 0
                     and isinstance(item["entry"], dict)
                     and item["entry"].get("schema") == "P90L90_CAUSAL_ENTRY_RESTART_V1",
                     "ATTESTATION_CHECKPOINT_IDENTITY_INVALID")
            try:
                saved_join = P90L90CausalTransportJoin.restore(item["checkpoint"])
            except (ValueError, RuntimeError, TypeError, KeyError):
                raise P90RealSourceCompatibilityUnverified(
                    "P90_REAL_SOURCE_COMPATIBILITY_ATTESTATION_CHECKPOINT_CORRUPT"
                ) from None
            _require(saved_join.symbol == item["symbol"] and not saved_join.pending,
                     "ATTESTATION_CHECKPOINT_SOURCE_GAP")
        approved.add(release)
    _require(loaded_commit in approved, "RELEASE_NOT_REGISTERED")
    checkpoint_evidence(connection, epoch_id=epoch_id, origin=origin,
                        approved=frozenset(approved))
    return P90RealSourceIdentity(epoch_id, origin, loaded_commit, frozenset(approved))


def inspect_real_source_identity(connection: Any, *, epoch_id: str,
                                 loaded_commit: str,
                                 bundles: tuple[object, ...]) -> P90RealSourceIdentity:
    """Strict original whole-release identity; never accepts another digest."""
    return _inspect_real_source_contract(
        connection, epoch_id=epoch_id, loaded_commit=loaded_commit, bundles=bundles,
    )


# #865: existing source producers/Exit/Observer remain on their already
# registered compatibility cohort. The account promotion implementation is
# a separately loaded component. Never append its digest to the shared source
# registry: legacy independent owners validate that registry as a whole.
# The two inventories below were computed independently from immutable Git
# objects (101 consumer files), not from mutable checkout line endings or SQL.
_R06_SOURCE_COHORT = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
_R06_SOURCE_DIGEST = "bf466358dae62ed940c0b7972c9397c57191a51fa15a9ea618bf27f1a9c459a8"
_R06_COMPONENT_DIGEST = "b6fc5457dd7d19022188d777fc93041f68bff0ec1e0a0de92e5bdf3b5dad9c6d"
_R06_COMPONENT_PARENTS = {
    Path("/srv/cripta/components/entry_r06/releases"): "ENTRY_R06_POLICY_MANIFEST.json",
    Path("/srv/cripta/components/gateway/releases"): "GATEWAY_COMPONENT_MANIFEST.json",
}
_R06_POLICY_FILES = (
    "src/bybit_workbench/universal_entry/r06_financial_promotion.py",
    "src/bybit_workbench/universal_entry/p90l90_real_source_compatibility.py",
)


def _sealed_r06_file(path: Path) -> bytes:
    info = path.lstat()
    _require(
        path.resolve() == path and stat.S_ISREG(info.st_mode)
        and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o440
        and info.st_nlink == 1,
        "R06_COMPONENT_FILE_IDENTITY",
    )
    return path.read_bytes()


@lru_cache(maxsize=2)
def _registered_r06_cohort_digest(root: Path, cohort: str) -> str:
    """Verify the NEW code separately from the OLD source-registry identity.

    Only root-owned, sealed, immutable component roots enter this path.
    Full releases retain the original inspector; no caller-supplied digest,
    arbitrary root, re-registration, or financial authorization is accepted.
    """
    _require(cohort == _R06_SOURCE_COHORT and root.parent in _R06_COMPONENT_PARENTS
             and _SHA.fullmatch(root.name) is not None, "R06_COMPONENT_COHORT")
    st = root.lstat()
    _require(root.resolve() == root and stat.S_ISDIR(st.st_mode)
             and st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o550,
             "R06_COMPONENT_ROOT_IDENTITY")
    manifest = _R06_COMPONENT_PARENTS[root.parent]
    row = json.loads(_sealed_r06_file(root / manifest))
    payload = {k: v for k, v in row.items() if k != "seal_sha256"}
    seal = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=True).encode()).hexdigest()
    is_entry = manifest == "ENTRY_R06_POLICY_MANIFEST.json"
    _require(row.get("seal_sha256") == seal and row.get("source_commit") == root.name
             and row.get("schema") == ("CRIPTA_ENTRY_R06_POLICY_V1" if is_entry else
                                      "CRIPTA_GATEWAY_COMPONENT_V1")
             and row.get("consumer_cohort" if is_entry else "global_cohort") == cohort
             and (not is_entry or row.get("financial_authority") is False),
             "R06_COMPONENT_MANIFEST_IDENTITY")
    files = row.get("source_files")
    _require(isinstance(files, dict), "R06_COMPONENT_MANIFEST_FILES")
    for name in _R06_POLICY_FILES:
        _require(hashlib.sha256(_sealed_r06_file(root / name)).hexdigest() == files.get(name),
                 "R06_COMPONENT_POLICY_BYTES")
    _require(consumer_contract_digest(root) == _R06_COMPONENT_DIGEST,
             "R06_COMPONENT_CONSUMER_DIGEST")
    # Preserve the registered historical source cohort as such. It is NOT
    # the loaded promotion component and may never be reported as that code.
    return _R06_SOURCE_DIGEST


def inspect_r06_checkpoint_writers(
    connection: Any, *, epoch_id: str, cohort: str, bundles: tuple[object, ...],
) -> frozenset[str]:
    """R06 reader's approved source writers, not its executable identity."""
    root = Path(__file__).resolve().parents[3]
    if root.parent not in _R06_COMPONENT_PARENTS:
        return inspect_real_source_identity(
            connection, epoch_id=epoch_id, loaded_commit=cohort, bundles=bundles,
        ).approved_producers
    registered_digest = _registered_r06_cohort_digest(root, cohort)
    return _inspect_real_source_contract(
        connection, epoch_id=epoch_id, loaded_commit=cohort,
        bundles=bundles, cohort_digest=registered_digest,
    ).approved_producers


def register_real_source_compatibility(
    connection: Any,
    *,
    epoch_id: str,
    loaded_commit: str,
    bundles: tuple[object, ...],
    current_root: Path,
    origin_root: Path | None = None,
    origin_git_checkout: Path | None = None,
) -> None:
    """Bounded preparation INSERT; Observer remains a read-only consumer."""
    _require(_SHA.fullmatch(loaded_commit) is not None
             and _EPOCH.fullmatch(epoch_id) is not None, "IDENTITY_INVALID")
    _require(getattr(getattr(getattr(connection, "info", None),
                             "transaction_status", None), "name", None) == "INTRANS",
             "REGISTRATION_TRANSACTION_REQUIRED")
    _require(connection.execute("SHOW transaction_isolation").fetchone() == ("serializable",),
             "REGISTRATION_SERIALIZABLE_REQUIRED")
    _require(current_root.resolve().name == loaded_commit, "CURRENT_RELEASE_PATH_INVALID")
    _require(connection.execute("SELECT session_user,current_user").fetchone()
             == ("cripta", "cripta"), "DB_ACTOR_INVALID")
    _require(connection.execute(
        "SELECT enabled FROM control.execution_gates WHERE mode='mainnet'",
    ).fetchone() == (0,), "ENTRY_GATE_NOT_OFF")
    row = connection.execute(
        """SELECT source_commit,status FROM strategy_entry.p90l90_real_source_epochs
            WHERE epoch_id=%s FOR SHARE""", (epoch_id,),
    ).fetchone()
    _require(row is not None and row[1] == "ACTIVE"
             and isinstance(row[0], str) and _SHA.fullmatch(row[0]) is not None,
             "EPOCH_NOT_ACTIVE")
    origin = row[0]
    _require(
        (current_root / "INSTALLED_COMMIT").read_text().strip() == loaded_commit,
        "RETAINED_RELEASE_MARKER_INVALID",
    )
    _require(
        (origin_root is None) != (origin_git_checkout is None),
        "EXACT_ONE_ORIGIN_EVIDENCE_REQUIRED",
    )
    contract = consumer_contract_digest(current_root)
    if origin_root is not None:
        _require(
            origin_root.resolve().name == origin,
            "ORIGIN_RELEASE_PATH_INVALID",
        )
        _require(
            (origin_root / "INSTALLED_COMMIT").read_text().strip() == origin,
            "RETAINED_RELEASE_MARKER_INVALID",
        )
        verify_reviewed_bugfix_delta(
            current_root=current_root,
            origin_root=origin_root,
        )
    else:
        assert origin_git_checkout is not None
        verify_reviewed_bugfix_delta_from_git(
            current_root=current_root,
            source_checkout=origin_git_checkout,
            origin_commit=origin,
        )
    plans = plan_pair_digest(bundles)
    prior = connection.execute(
        f"SELECT loaded_commit FROM {_TABLE} WHERE epoch_id=%s", (epoch_id,),
    ).fetchall()
    approved = frozenset({origin, *(r[0] for r in prior)})
    evidence = checkpoint_evidence(connection, epoch_id=epoch_id,
                                   origin=origin, approved=approved)
    # Independently reconstruct native+Entry state against canonical candles.
    from .p90l90_atomic_real_epoch_checkpoint import P90L90AtomicRealEpochCheckpointStore
    from .p90l90_durable_paper_processor import P90L90DurablePaperProcessor
    from .p90l90_real_shared_candle_ledger import P90RealSharedCandleLedger

    ledger = P90RealSharedCandleLedger(connection, epoch_id=epoch_id, source_commit=origin)
    store = P90L90AtomicRealEpochCheckpointStore(connection, epoch_id=epoch_id,
                                               source_commit=origin)
    processor = P90L90DurablePaperProcessor(
        connection, source_commit=origin, atomic_checkpoint_store=store,
        bar_ledger=ledger, on_native_exit=lambda *_: None, on_closed_candle=lambda *_: None,
    )
    for symbol in sorted(_SYMBOLS):
        processor.recover(symbol=symbol)
    connection.execute(
        f"""INSERT INTO {_TABLE}(epoch_id,loaded_commit,origin_commit,contract_version,
                  consumer_digest,plan_pair_digest,checkpoint_digest,checkpoint_evidence)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
            ON CONFLICT(epoch_id,loaded_commit) DO NOTHING""",
        (epoch_id, loaded_commit, origin, CONTRACT_VERSION, contract, plans,
         fingerprint(evidence), canonical_json(evidence)),
    )
    inspect_real_source_identity(connection, epoch_id=epoch_id,
                                 loaded_commit=loaded_commit, bundles=bundles)

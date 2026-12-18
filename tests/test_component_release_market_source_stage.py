"""#865 immutable MarketSource package and pinned-service unit preflight tests."""
from __future__ import annotations

import hashlib
import importlib
import sys
from pathlib import Path

import pytest
from market_source_historical_fixture import historical_bytes

from operations.infrastructure.market_source_stall_successor_865 import (
    normalize_historical_blob,
)

if sys.platform != "linux":
    pytest.skip("root-owned systemd component release requires Linux", allow_module_level=True)

source = importlib.import_module(
    "operations.infrastructure.component_release_market_source_stage"
)


ROOT = Path(__file__).resolve().parents[1]


def test_market_source_own_unit_pins_only_new_component_not_global_runtime() -> None:
    old = (
        ROOT / "operations/systemd/cripta-native-public-trade-source.service"
    ).read_bytes()
    assert hashlib.sha256(old).hexdigest() == source.OLD_UNIT_SHA
    root = Path("/srv/cripta/components/market_source/releases") / source.SOURCE_SHA
    result = source.pinned_market_source_unit(old, root=root).decode("utf-8")
    assert "WorkingDirectory=" + str(root) in result
    assert "Environment=PYTHONPATH=" + str(root) + "/src:" + str(root) in result
    assert (
        "ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT=" + source.SOURCE_SHA
        + " " + str(root) + "/.venv/bin/python " + str(root)
        + "/operations/monitoring/native_public_trade_source.py"
    ) in result
    assert "ReadOnlyPaths=" + str(root) in result
    assert "/srv/cripta/runtime/current" not in result
    assert "EnvironmentFile=/etc/cripta/release.env" in result
    assert "Restart=on-failure" in result
    assert "ReadWritePaths=/var/lib/cripta/native_public_trade_source" in result
    assert "User=cripta" in result
    assert "Group=cripta" in result
    assert "NoNewPrivileges=true" in result
    assert result.count("ExecStart=") == 1
    assert "stop cripta-" not in result and "start cripta-" not in result


def test_market_source_unit_rejects_unreviewed_or_modified_template() -> None:
    old = (
        ROOT / "operations/systemd/cripta-native-public-trade-source.service"
    ).read_bytes()
    with pytest.raises(RuntimeError, match="UNIT_TEMPLATE_UNVERIFIED"):
        source.pinned_market_source_unit(old + b"# unreviewed\n")
    with pytest.raises(RuntimeError, match="UNIT_TEMPLATE_UNVERIFIED"):
        source.pinned_market_source_unit(old, root=Path("relative"))


def test_component_manifest_full_hash_covers_file_mode_bytes_and_symlink(
    tmp_path: Path,
) -> None:
    base = tmp_path / "root"
    (base / ".venv/bin").mkdir(parents=True)
    (base / ".venv/bin/python3").symlink_to("/usr/bin/python3")
    (base / "src").mkdir()
    file = base / "src/native.py"
    file.write_text("print(42)\n", encoding="utf-8")
    file.chmod(0o644)
    digest, count = source._walk_digest(base)
    assert count >= 4
    file.write_text("print(43)\n", encoding="utf-8")
    changed, _ = source._walk_digest(base)
    assert changed != digest
    file.write_text("print(42)\n", encoding="utf-8")
    file.chmod(0o755)
    executable, _ = source._walk_digest(base)
    assert executable != digest
    file.chmod(0o644)
    assert source._walk_digest(base)[0] == digest


def test_component_refuses_unrelated_moving_dashboard_symlink(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    (root / "operations/dashboard").mkdir(parents=True)
    (root / "operations/dashboard/index.html").symlink_to(
        "/srv/cripta/dashboard-ui/current/index.html"
    )
    with pytest.raises(RuntimeError, match="SOURCE_SYMLINK_OUTSIDE"):
        source._walk_digest(root)


def test_staging_never_grants_cutover_implicitly() -> None:
    # Static contract: the staging actor has no systemctl, PG or trade entry.
    code = (
        ROOT / "operations/infrastructure/component_release_market_source_stage.py"
    ).read_text(encoding="utf-8")
    assert "cutover_authorized\":False" in code
    assert "systemctl" not in code
    assert "psycopg" not in code
    assert "pybit" not in code
    assert "subprocess.run(" in code
    assert source.LEGACY_SHA != source.SOURCE_SHA


def test_exact_four_producer_overlay_hashes_and_dependency_lock() -> None:
    assert set(source._OVERLAYS) == {
        "operations/monitoring/public_market_source_union_capture.py",
        "src/bybit_workbench/market_data/market_publication.py",
        "src/bybit_workbench/market_data/public_source_second_store.py",
        "src/bybit_workbench/market_data/publication_compact_refs.py",
    }
    for relative, (old_sha, new_sha) in source._OVERLAYS.items():
        assert old_sha != new_sha
        data = normalize_historical_blob(relative, historical_bytes(relative))
        if relative == source._ADAPTER:
            # v2 remains pinned to b6fdfcfa. The sole reviewed subsequent
            # #865 clock fix must reverse to the exact original v2 bytes.
            # Do not re-pin the old controller to the moving checkout.
            fixed = b"observed_at=current,"
            historical = b"observed_at=current_second,"
            assert data.count(fixed) == 1 and historical not in data
            data = data.replace(fixed, historical, 1)
        elif relative == "src/bybit_workbench/market_data/market_publication.py":
            # v2 artifact retains the reviewed historical publisher. The
            # exact successor blob is pinned by the recovery controller.
            # Reverse only its reviewed bounded-lookup delta, then verify
            # the unchanged historical seal (never accept a moving hash).
            new_import = (
                b"from bybit_workbench.market_identity import (\n    BYBIT_PUBL"
                b"IC_MARKET_SOURCE_ID,\n    BYBIT_VENUE_ID,\n)"
            )
            old_import = (
                b"from bybit_workbench.market_identity import BYBIT_PUBLIC_MAR"
                b"KET_SOURCE_ID"
            )
            new_query = (
                b"        # The exact registry keys match the canonical candle"
                b" FK. Seek one\n        # latest row per key instead of scanni"
                b"ng the entire candle history\n        # before DISTINCT ON. A"
                b" full scan can exceed the scoped loss receipt\n        # dead"
                b"line (#865); the existing PK supports the bounded lookup.\n  "
                b"      candles = connection.execute(\n            \"\"\"SELECT c."
                b"external_symbol,c.timeframe,c.closed_at\n                 FRO"
                b"M identity.instruments i\n                 CROSS JOIN unnest("
                b"%s::text[]) AS f(timeframe)\n                 CROSS JOIN LATE"
                b"RAL (\n                     SELECT instrument_id,external_sym"
                b"bol,timeframe,closed_at\n                       FROM analytic"
                b"s.closed_candles_effective\n                      WHERE marke"
                b"t_source_id=%s AND instrument_id=i.instrument_id\n           "
                b"             AND timeframe=f.timeframe AND closed_at<=%s\n   "
                b"                   ORDER BY closed_at DESC LIMIT 1\n         "
                b"        ) c\n                WHERE i.venue_id=%s AND i.produc"
                b"t_category='LINEAR'\n                  AND i.external_symbol="
                b"ANY(%s)\n                ORDER BY c.instrument_id,c.timeframe"
                b",c.closed_at DESC\"\"\",\n            (\n                list(tim"
                b"eframes), BYBIT_PUBLIC_MARKET_SOURCE_ID,\n                sec"
                b"ond, BYBIT_VENUE_ID, list(symbols),\n            ),\n        )"
                b".fetchall()\n"
            )
            old_query = (
                b"        candles = connection.execute(\n            \"\"\"SELECT "
                b"DISTINCT ON (instrument_id,timeframe)\n                      "
                b"external_symbol,timeframe,closed_at\n               FROM anal"
                b"ytics.closed_candles_effective\n               WHERE market_s"
                b"ource_id=%s\n                 AND product_category='LINEAR'\n "
                b"                AND external_symbol=ANY(%s)\n                "
                b" AND timeframe=ANY(%s)\n                 AND closed_at<=%s\n  "
                b"             ORDER BY instrument_id,timeframe,closed_at DESC"
                b"\"\"\",\n            (\n                BYBIT_PUBLIC_MARKET_SOURC"
                b"E_ID, list(symbols),\n                list(timeframes), secon"
                b"d,\n            ),\n        ).fetchall()\n"
            )
            assert data.count(new_import) == 1 and data.count(new_query) == 1
            data = data.replace(new_import, old_import, 1).replace(new_query, old_query, 1)
        assert hashlib.sha256(data).hexdigest() == new_sha
    assert hashlib.sha256((ROOT / source._DEPENDENCY_LOCK).read_bytes()).hexdigest() == (
        source._DEPENDENCY_SHA
    )


def test_closure_inventory_rejects_missing_overlay_or_unknown_delta(monkeypatch) -> None:
    old = dict.fromkeys((*source._OVERLAYS, source._UNRELATED_AUDIT, "same"), ("100644", "a"))
    new = {**old, **dict.fromkeys((*source._OVERLAYS, source._UNRELATED_AUDIT), ("100644", "b"))}
    monkeypatch.setattr(
        source, "_git_inventory", lambda sha: old if sha == source.LEGACY_SHA else new,
    )
    _, _, mixed = source._closure_inventories()
    assert all(mixed[p] == new[p] for p in source._OVERLAYS)
    assert mixed[source._UNRELATED_AUDIT] == old[source._UNRELATED_AUDIT]
    key = next(iter(source._OVERLAYS))
    new[key] = old[key]
    with pytest.raises(RuntimeError, match="UNREVIEWED_SOURCE_CLOSURE_DELTA"):
        source._closure_inventories()
    new[key] = ("100644", "b")
    new["same"] = ("100644", "c")
    with pytest.raises(RuntimeError, match="UNREVIEWED_SOURCE_CLOSURE_DELTA"):
        source._closure_inventories()


def test_closure_byte_verification_rejects_extra_and_modified_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    roots = ("src", "operations/monitoring", "deps.lock", "unit.service")
    monkeypatch.setattr(source, "_CLOSURE_ROOTS", roots)
    monkeypatch.setattr(source, "_DEPENDENCY_LOCK", "deps.lock")
    files = ("src/a.py", "operations/monitoring/b.py", "deps.lock", "unit.service")
    expected = {}
    for relative in files:
        p = tmp_path / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        data = relative.encode()
        p.write_bytes(data)
        expected[relative] = (
            "100644",
            hashlib.sha1(
                b"blob " + str(len(data)).encode() + b"\0" + data,
                usedforsecurity=False,
            ).hexdigest(),
        )
    monkeypatch.setattr(source, "_DEPENDENCY_SHA", hashlib.sha256(b"deps.lock").hexdigest())
    source._verify_closure(tmp_path, expected)
    extra = tmp_path / "src/unreviewed.py"
    extra.write_bytes(b"new")
    with pytest.raises(RuntimeError, match="SOURCE_CLOSURE_FILE_SET_DRIFT"):
        source._verify_closure(tmp_path, expected)
    extra.unlink()
    (tmp_path / files[0]).write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="SOURCE_CLOSURE_GIT_BLOB_DRIFT"):
        source._verify_closure(tmp_path, expected)

"""Exact successor proof: no moving old seals, no partial closure."""
import os
import subprocess
from pathlib import Path

import pytest

from operations.infrastructure import market_source_stall_successor_865 as successor

ROOT = Path(__file__).resolve().parents[1]


def test_exact_diagnostic_delta_and_reverse_old_blobs():
    reviewed = successor.reviewed_delta()
    assert len(reviewed["runtime_delta"]) == 4
    assert len(reviewed["inherited_git_delta"]) == 12
    for path, row in reviewed["runtime_delta"].items():
        data = (ROOT / path).read_bytes()
        if os.name == "nt":
            # Git for Windows may materialize CRLF. Verify the actual commit
            # blob, and accept only the exact Git checkout representation.
            canonical = subprocess.check_output(
                ["git", "-C", str(ROOT), "show", "HEAD:" + path], timeout=10,
            )
            assert data in (canonical, canonical.replace(b"\n", b"\r\n"))
            data = canonical
        assert successor.blob(data) == row["new_blob"]
        if row["old_blob"] is None:
            with pytest.raises(RuntimeError, match="ADDED_PATH_HAS_NO_HISTORICAL_BYTES"):
                successor.normalize_historical_blob(path, data)
            continue
        old = successor.normalize_historical_blob(path, data)
        assert successor.blob(old) == row["old_blob"]
        for bad in (old, data + b"\\n# unknown drift\\n"):
            with pytest.raises(RuntimeError, match="SUCCESSOR_BLOB_DRIFT"):
                successor.normalize_historical_blob(path, bad)


def test_rollback_archive_rejects_missing_extra_or_changed_file(tmp_path):
    raw = b"old exact bytes"
    old = tmp_path / "old.py"
    old.write_bytes(raw)
    old.chmod(0o644)
    inventory = {"old.py": ["100644", successor.blob(raw)]}
    successor.verify_rollback(tmp_path, inventory)
    extra = tmp_path / "INSTALLED_COMMIT"
    extra.write_text("not part of immutable archive")
    with pytest.raises(RuntimeError, match="ROLLBACK_PATH_SET"):
        successor.verify_rollback(tmp_path, inventory)
    extra.unlink()
    old.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="ROLLBACK_BLOB"):
        successor.verify_rollback(tmp_path, inventory)
    old.unlink()
    with pytest.raises(RuntimeError, match="ROLLBACK_PATH_SET"):
        successor.verify_rollback(tmp_path, inventory)

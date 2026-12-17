"""Unit contract for the persistent robot DEV/TEST runner."""
from __future__ import annotations

import hashlib
import tarfile
from pathlib import Path

import pytest

from operations.infrastructure import dev_test_runner as runner


def _manifest(path: str = "pyproject.toml") -> dict:
    return {
        "schema": 1,
        "source_commit": "a" * 40,
        "source_tree": "b" * 40,
        "package_sha256": "c" * 64,
        "files": [{"path": path, "blob": "d" * 40}],
    }


def test_unknown_snapshot_schema_is_fail_closed() -> None:
    data = _manifest()
    data["schema"] = 2
    with pytest.raises(runner.RunnerBlocked, match="SCHEMA_UNKNOWN"):
        runner._validate_manifest(data)


@pytest.mark.parametrize(
    "path", ["../escape", "/absolute", "C:\\absolute", "a/../../escape", ""]
)
def test_snapshot_paths_cannot_escape_payload(path: str) -> None:
    with pytest.raises(runner.RunnerBlocked):
        runner._validate_manifest(_manifest(path))


def test_profile_allowlist_is_small_and_explicit() -> None:
    assert set(runner.PROFILES) == {
        "codex002-baseline",
        "codex002-fix",
        "codex002-c2",
    }
    assert runner.PROFILES["codex002-baseline"]["expected_failure"] == (
        "CANDIDATE_PRIOR_RECEIPT_IDENTITY"
    )
    assert runner.PROFILES["codex002-fix"]["source"] == "ef1ba4b1"


def test_candidate_command_keeps_historical_and_reviewed_identities_separate(
    tmp_path: Path,
) -> None:
    command = runner._candidate_command(tmp_path, "codex002-baseline")
    assert command[command.index("--expected-commit") + 1] == runner.HISTORICAL
    assert command[command.index("--reviewed-main") + 1] == runner.REVIEWED_MAIN
    assert command[command.index("--existing-receipt") + 1] == runner.PRIOR_RECEIPT


def test_safe_archive_rejects_symlink(tmp_path: Path) -> None:
    archive = tmp_path / "snapshot.tar"
    manifest = _manifest()
    manifest["package_sha256"] = "0" * 64
    with tarfile.open(archive, "w") as tar:
        info = tarfile.TarInfo("payload/pyproject.toml")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    manifest["package_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(runner.RunnerBlocked, match="SPECIAL_FILE"):
        runner._extract_safe(archive, manifest, tmp_path / "dest")


def test_sandbox_properties_deny_network_and_production_paths(tmp_path: Path) -> None:
    props = runner._systemd_properties(tmp_path)
    assert "PrivateNetwork=yes" in props
    assert "RestrictAddressFamilies=AF_UNIX" in props
    inaccessible = next(item for item in props if item.startswith("InaccessiblePaths="))
    assert "/srv/cripta/runtime" in inaccessible
    assert "/etc/ssh" in inaccessible
    assert "CapabilityBoundingSet=" in props

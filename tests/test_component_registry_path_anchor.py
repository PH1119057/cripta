"""Kernel fd-based reads must not follow a rebound evidence pathname."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_registry_backfill as backfill  # noqa: E402


@pytest.fixture
def pinned(tmp_path):
    root = tmp_path / "owner-parent" / "evidence"
    root.mkdir(parents=True, mode=0o700)
    (root / "journal.jsonl").write_bytes(b"original")
    anchor = backfill._PinnedEvidenceRoot(root, owner_uid=os.geteuid())
    try:
        yield root, anchor
    finally:
        anchor.close()


def test_retained_root_reads_and_lists(pinned):
    root, anchor = pinned
    (root / "unrelated").write_bytes(b"other")
    assert anchor.read(root / "journal.jsonl", 8) == b"original"
    assert anchor.glob("*.jsonl", 2) == (root / "journal.jsonl",)
    with pytest.raises(backfill.BackfillBlocked, match="FILE_BOUNDS"):
        anchor.read(root / "journal.jsonl", 7)
    with pytest.raises(ValueError):
        anchor.read(root.parent / "outside", 8)
    with pytest.raises(backfill.BackfillBlocked, match="ANCHOR_RELATIVE"):
        anchor.read(root / ".." / "outside", 8)


def test_empty_files_are_explicit(pinned):
    root, anchor = pinned
    path = root / "empty"
    path.touch()
    with pytest.raises(backfill.BackfillBlocked, match="FILE_BOUNDS"):
        anchor.read(path, 1)
    assert anchor.read(path, 1, allow_empty=True) == b""


@pytest.mark.parametrize("replacement", ["directory", "symlink"])
def test_rebound_root_is_rejected(pinned, replacement):
    root, anchor = pinned
    retained = root.with_name("retained")
    root.rename(retained)
    if replacement == "directory":
        root.mkdir(mode=0o700)
        (root / "journal.jsonl").write_bytes(b"fake")
        error = backfill.BackfillBlocked
    else:
        root.symlink_to(retained, target_is_directory=True)
        error = OSError
    with pytest.raises(error):
        anchor.read(root / "journal.jsonl", 8)
    assert (retained / "journal.jsonl").read_bytes() == b"original"


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "writable", "directory"])
def test_unprotected_leaf_is_rejected(pinned, kind):
    root, anchor = pinned
    path = root / "bad"
    if kind == "symlink":
        path.symlink_to(root / "journal.jsonl")
        error = OSError
    elif kind == "hardlink":
        os.link(root / "journal.jsonl", path)
        error = backfill.BackfillBlocked
    elif kind == "fifo":
        os.mkfifo(path)
        error = backfill.BackfillBlocked
    elif kind == "directory":
        path.mkdir()
        error = (backfill.BackfillBlocked, OSError)
    else:
        path.write_bytes(b"bad")
        path.chmod(0o666)
        error = backfill.BackfillBlocked
    with pytest.raises(error):
        anchor.read(path, 8)


def test_nested_symlink_is_rejected(pinned):
    root, anchor = pinned
    path = root / "nested"
    path.symlink_to(root, target_is_directory=True)
    with pytest.raises(OSError):
        anchor.read(path / "journal.jsonl", 8)


def test_nested_writable_directory_is_rejected(pinned):
    root, anchor = pinned
    nested = root / "nested"
    nested.mkdir()
    nested.chmod(0o777)
    (nested / "journal").write_bytes(b"bad")
    with pytest.raises(backfill.BackfillBlocked, match="ANCHOR_DIRECTORY"):
        anchor.read(nested / "journal", 8)


def test_swap_during_open_never_admits_replacement(pinned, monkeypatch):
    root, anchor = pinned
    original_open = os.open
    retained = root.with_name("retained")

    def swap(name, flags, *args, **kwargs):
        if name == "journal.jsonl" and kwargs.get("dir_fd") is not None:
            root.rename(retained)
            root.mkdir(mode=0o700)
            (root / "journal.jsonl").write_bytes(b"fake")
        return original_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap)
    with pytest.raises(backfill.BackfillBlocked, match="ANCHOR_REBOUND"):
        anchor.read(root / "journal.jsonl", 8)
    assert (retained / "journal.jsonl").read_bytes() == b"original"
    assert (root / "journal.jsonl").read_bytes() == b"fake"


def test_anchor_context_resets_even_after_exception(tmp_path, monkeypatch):
    state, backup = tmp_path / "state", tmp_path / "backup"
    state.mkdir(mode=0o700)
    backup.mkdir(mode=0o700)
    real = backfill._PinnedEvidenceRoot
    monkeypatch.setattr(backfill, "_PinnedEvidenceRoot",
                        lambda path: real(path, owner_uid=os.geteuid()))
    with pytest.raises(RuntimeError, match="fixture"):
        with backfill._pinned_inventory_roots(state, backup):
            assert backfill._inventory_anchor(state / "journal") is not None
            assert backfill._inventory_anchor(backup / "journal") is not None
            assert backfill._inventory_anchor(tmp_path / "outside") is None
            raise RuntimeError("fixture")
    assert backfill._INVENTORY_ROOTS.get() == ()


def test_backfill_dispatch_uses_retained_root(tmp_path, monkeypatch):
    state, backup = tmp_path / "state", tmp_path / "backup"
    state.mkdir(mode=0o700)
    backup.mkdir(mode=0o700)
    path = state / "dependency-bind-fixture.jsonl"
    path.write_bytes(b"proof")
    real = backfill._PinnedEvidenceRoot
    monkeypatch.setattr(backfill, "_PinnedEvidenceRoot",
                        lambda root: real(root, owner_uid=os.geteuid()))
    with backfill._pinned_inventory_roots(state, backup):
        assert backfill._protected_read(path) == b"proof"
        assert backfill._inventory_history_paths(state, "dependency-bind-*.jsonl") == (path,)
        state.rename(state.with_name("retained"))
        state.mkdir(mode=0o700)
        path.write_bytes(b"replacement")
        with pytest.raises(backfill.BackfillBlocked, match="ANCHOR_REBOUND"):
            backfill._protected_read(path)
        with pytest.raises(backfill.BackfillBlocked, match="ANCHOR_REBOUND"):
            backfill._inventory_history_paths(state, "dependency-bind-*.jsonl")
        # Restore the original namespace to let the context finish successfully.
        state.rename(state.with_name("replacement"))
        state.with_name("retained").rename(state)
    assert path.read_bytes() == b"proof"


@pytest.mark.skipif(os.geteuid() != 0, reason="requires a real separate Unix uid")
def test_real_unprivileged_parent_owner_cannot_supply_replacement():
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(prefix="cripta-evidence-fixture-") as temporary:
        parent = Path(temporary)
        os.chown(parent, 107, 109)
        root = parent / "evidence"
        root.mkdir(mode=0o700)
        (root / "journal").write_bytes(b"original")
        anchor = backfill._PinnedEvidenceRoot(root)
        try:
            subprocess.run(
                [sys.executable, "-c", "import sys; from pathlib import Path; "
                 "p=Path(sys.argv[1]); p.rename(p.with_name('retained')); "
                 "p.mkdir(); (p/'journal').write_bytes(b'fake')", str(root)],
                user=107, group=109, extra_groups=[], check=True, timeout=5,
            )
            with pytest.raises(backfill.BackfillBlocked, match="ANCHOR_REBOUND"):
                anchor.read(root / "journal", 8)
            assert (parent / "retained" / "journal").read_bytes() == b"original"
        finally:
            anchor.close()

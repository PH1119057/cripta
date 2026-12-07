import importlib
import shutil
import sys
from pathlib import Path

import pytest

from operations.maintenance.storage_retention import canary_review as C
from operations.maintenance.storage_retention.binding import STATE_MODULES


def test_flat_installed_import_closure(tmp_path, monkeypatch):
    source = Path(C.__file__).parent
    for name in STATE_MODULES:
        shutil.copyfile(source / name, tmp_path / name)
    try:
        modules = C.load_modules(tmp_path)
        assert len(modules) == 6
        assert all(Path(m.__file__).parent == tmp_path for m in modules)
        worker = importlib.import_module(C.PACKAGE + '.run_batch')
        assert Path(worker.__file__).parent == tmp_path
        issuer = importlib.import_module(C.PACKAGE + '.admission_receipt')
        assert Path(issuer.__file__).parent == tmp_path
        with pytest.raises(RuntimeError, match='CANARY_DUPLICATE_PACKAGE'):
            C.load_modules(tmp_path)
    finally:
        for name in list(sys.modules):
            if name == C.PACKAGE or name.startswith(C.PACKAGE + '.'):
                monkeypatch.delitem(sys.modules, name, raising=False)


def test_review_scope_fixed_and_not_rolling_ttl():
    assert set(C.PAGES) == {'generation', 'capacity'}
    assert sum(count for _, count in C.PAGES.values()) == 15
    assert C.CUTOFF.isoformat() == '2026-12-06T11:16:15.378594+00:00'


def test_child_wrong_page_denied_before_archive_read():
    from operations.maintenance.storage_retention import state_retention

    modules = (state_retention, None, None, None, None, None)
    with pytest.raises(RuntimeError, match='CANARY_CHILD_SCOPE'):
        C.archive_check(modules, {'authorized': True}, 'generation')

def test_audit_uses_pinned_digest_not_owner_change():
    # The historical audit is under a service-owned ancestor. It is not a
    # member of the immutable maintenance package.
    assert C.AUDIT.parent == Path('/var/lib/cripta/release-controller')
    assert len(C.AUDIT_SHA) == 64

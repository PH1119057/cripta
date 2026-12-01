from __future__ import annotations

import json

import pytest

from bybit_workbench.component_identity_planner import IdentityBlocked, canonical, digest
from bybit_workbench.gateway_component_manifest import checked_seal


def test_gateway_seal_rejects_changed_component() -> None:
    row = {"component_commit": "a" * 40, "global_cohort": "b" * 40}
    sealed = {**row, "seal_sha256": digest(canonical(row))}
    assert checked_seal(json.dumps(sealed).encode()) == sealed
    with pytest.raises(IdentityBlocked, match="GATEWAY_SEAL_DIGEST"):
        checked_seal(json.dumps({**sealed, "component_commit": "c" * 40}).encode())


def test_gateway_seal_rejects_absent_digest() -> None:
    with pytest.raises(IdentityBlocked, match="GATEWAY_SEAL_DIGEST"):
        checked_seal(b'{"component_commit":"a"}')

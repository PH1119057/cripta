"""Immutable #865 pre-Strategy-Monitor test input, not a release authority."""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Exact main before the DB-driven MarketSource implementation. Its reviewed
# successor blobs are independently checked by the original test assertions.
HISTORICAL_SOURCE = "cab5eac7de45e125487c825eb94ab656557fd8b0"


def historical_bytes(path: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(ROOT), "show", f"{HISTORICAL_SOURCE}:{path}"],
        timeout=10,
    )

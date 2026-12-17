from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import entry_registry_pg_hba as hba  # noqa: E402, I001


RULES = (
    b"local cripta cripta_registry_entry_main scram-sha-256",
    b"local cripta cripta_registry_entry_sub scram-sha-256",
)


def test_source_rules_are_exact_and_scoped() -> None:
    assert hba._source_rules() == RULES


def test_plan_inserts_before_peer_and_preserves_all_other_bytes() -> None:
    raw = b"# header\nlocal all postgres peer\nlocal   all   all   peer\n# tail\n"
    successor, changed = hba.plan(raw, RULES)
    assert changed
    assert successor == (
        b"# header\nlocal all postgres peer\n"
        b"local cripta cripta_registry_entry_main scram-sha-256\n"
        b"local cripta cripta_registry_entry_sub scram-sha-256\n"
        b"local   all   all   peer\n# tail\n"
    )


def test_plan_is_idempotent_after_exact_rules_are_present() -> None:
    raw = b"local cripta cripta_registry_entry_main scram-sha-256\n" \
          b"local cripta cripta_registry_entry_sub scram-sha-256\n" \
          b"local all all peer\n"
    assert hba.plan(raw, RULES) == (raw, False)


@pytest.mark.parametrize(
    "raw",
    [
        b"local cripta cripta_registry_entry_main peer\nlocal all all peer\n",
        b"local cripta cripta_registry_entry_sub scram-sha-256\nlocal all all peer\n",
        b"local all all peer\nlocal cripta cripta_registry_entry_main scram-sha-256\n",
    ],
)
def test_plan_fails_closed_on_role_or_order_drift(raw: bytes) -> None:
    with pytest.raises(hba.PgHbaDrift):
        hba.plan(raw, RULES)


def test_plan_requires_one_unambiguous_anchor() -> None:
    with pytest.raises(hba.PgHbaDrift, match="PGHBA_ANCHOR_DRIFT"):
        hba.plan(b"local all all peer\nlocal all all peer\n", RULES)


def test_installer_targets_the_canonical_config_and_unit() -> None:
    assert Path("/etc/postgresql/16/main/pg_hba.conf") == hba.TARGET
    assert hba.POSTGRES_UNIT == "postgresql@16-main.service"
    assert hba.RUNUSER == "/usr/sbin/runuser"

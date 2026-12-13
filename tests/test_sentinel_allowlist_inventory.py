from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "operations" / "infrastructure" / "sentinel_allowlist_inventory.py"
SPEC = importlib.util.spec_from_file_location("sentinel_allowlist_inventory", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

FIXTURE = """
# safe fixture only
allowed_commands:
  - 'sudo -u cripta git show aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
  - 'sudo -u postgres /usr/bin/psql --csv'
  - 'sudo systemctl show cripta-dashboard.service'
  - 'sudo -u cripta /usr/bin/sha256sum /srv/cripta/runtime/manifest.json'
  - 'sudo /usr/bin/install -m 0755 source target'
  - '/usr/bin/id'
services:
  dashboard:
    unit: cripta-dashboard.service
"""


def test_inventory_has_one_sanitized_row_per_command() -> None:
    result = MODULE.build_inventory(FIXTURE, expected_count=6)
    assert result["allowed_commands_count"] == 6
    assert result["raw_commands_in_output"] is False
    assert len(result["rows"]) == 6
    assert [row["index"] for row in result["rows"]] == list(range(6))
    assert all(len(row["command_sha256"]) == 64 for row in result["rows"])
    serialized = json.dumps(result)
    for raw_fragment in ("git show", "/usr/bin/psql", "systemctl show", "manifest.json"):
        assert raw_fragment not in serialized


def test_inventory_classifies_actor_family_and_dynamic_markers() -> None:
    result = MODULE.build_inventory(FIXTURE)
    rows = result["rows"]
    assert rows[0]["actor_route"] == "sudo_to_cripta"
    assert rows[0]["family"] == "git"
    assert rows[0]["dynamic_markers"] == ["sha40"]
    assert rows[1]["actor_route"] == "sudo_to_postgres"
    assert rows[1]["family"] == "postgres"
    assert rows[2]["family"] == "service_management"
    assert rows[3]["family"] == "filesystem_read"
    assert rows[4]["migration_disposition"] == "MANUAL_REVIEW"
    assert rows[5]["family"] == "identity"


def test_typed_postgres_wrapper_is_not_left_for_manual_review() -> None:
    fixture = """
allowed_commands:
  - 'sudo -u cripta /usr/local/sbin/cripta-postgres-audit runtime --query-id'
  - 'sudo -u postgres /usr/local/sbin/cripta-postgres-audit admin --query-id'
"""
    result = MODULE.build_inventory(fixture, expected_count=2)
    assert result["family_counts"] == {"postgres": 2}
    assert result["migration_disposition_counts"] == {"TYPED_SCHEMA_CANDIDATE": 2}
    assert [row["actor_route"] for row in result["rows"]] == [
        "sudo_to_cripta",
        "sudo_to_postgres",
    ]


def test_inventory_count_mismatch_fails_closed() -> None:
    with pytest.raises(MODULE.InventoryError) as error:
        MODULE.build_inventory(FIXTURE, expected_count=549)
    assert str(error.value) == "allowed_command_count_mismatch:6:549"


def test_inventory_requires_exact_allowed_commands_section() -> None:
    for text in ("services: {}\n", "allowed_commands:\nservices: {}\n"):
        with pytest.raises(MODULE.InventoryError):
            MODULE.build_inventory(text)


def test_yaml_scalar_decoder_does_not_execute_content() -> None:
    fixture = """
allowed_commands:
  - 'echo ''quoted''; $(never-executed)'
next_section: true
"""
    result = MODULE.build_inventory(fixture)
    assert result["allowed_commands_count"] == 1
    assert result["rows"][0]["family"] == "manual_review"
    assert "never-executed" not in json.dumps(result)

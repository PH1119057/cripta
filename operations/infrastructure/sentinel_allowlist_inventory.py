#!/usr/bin/env python3
"""Create a secret-minimizing migration matrix from SentinelX allowed_commands.

The output contains one row per command, but never reproduces command text.
It records a SHA-256 fingerprint, actor route, structural family and dynamic
literal markers so current exact prefixes can be reconciled without turning
the repository into another reusable command catalogue.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SHA40 = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", re.I)
SHA256 = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", re.I)
DATE = re.compile(r"\b20\d{2}[-_]?(?:0[1-9]|1[0-2])[-_]?(?:0[1-9]|[12]\d|3[01])\b")
LARGE_INTEGER = re.compile(r"\b\d{4,}\b")


class InventoryError(ValueError):
    pass


def _decode_scalar(value: str) -> str:
    value = value.strip()
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if value.startswith('"') and value.endswith('"'):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError as exc:
            raise InventoryError("invalid_double_quoted_command") from exc
        if not isinstance(decoded, str):
            raise InventoryError("command_scalar_required")
        return decoded
    if not value:
        raise InventoryError("empty_command")
    return value


def parse_allowed_commands(text: str) -> list[str]:
    commands: list[str] = []
    inside = False
    for line in text.splitlines():
        if not inside:
            if line.strip() == "allowed_commands:":
                inside = True
            continue
        if line and not line[0].isspace():
            break
        match = re.match(r"^\s+-\s+(.+?)\s*$", line)
        if match:
            commands.append(_decode_scalar(match.group(1)))
    if not inside:
        raise InventoryError("allowed_commands_section_missing")
    if not commands:
        raise InventoryError("allowed_commands_empty")
    return commands


def actor_route(command: str) -> str:
    if re.match(r"^sudo\s+-u\s+postgres\b", command):
        return "sudo_to_postgres"
    if re.match(r"^sudo\s+-u\s+cripta\b", command):
        return "sudo_to_cripta"
    if re.match(r"^sudo\s+-u\s+sentinelx\b", command):
        return "sudo_to_sentinelx"
    if re.match(r"^sudo\b", command):
        return "sudo_management"
    return "sentinelx_direct"


def command_family(command: str) -> str:
    stripped = re.sub(r"^sudo(?:\s+-u\s+\S+)?\s+", "", command)
    if re.search(r"(?:^|/)git(?:\s|$)", stripped):
        return "git"
    if re.search(r"(?:^|/)cripta-postgres-audit\b|\bpsql\b|\bpg_restore\b", stripped):
        return "postgres"
    if re.search(r"\bsystemctl\b|\bsystemd-run\b", stripped):
        return "service_management"
    if re.search(r"\bjournalctl\b", stripped):
        return "service_logs"
    if re.search(r"\bpython(?:3(?:\.\d+)?)?\b", stripped):
        return "python_wrapper"
    if re.search(
        r"(?:^|/)(?:cat|du|find|head|less|ls|readlink|sha256sum|stat|tail|tree|wc)\b", stripped
    ):
        return "filesystem_read"
    if re.search(
        r"(?:^|/)(?:chmod|chown|cp|install|ln|mkdir|mv|rm|tar|tee|touch|unlink)\b", stripped
    ):
        return "filesystem_mutation"
    if re.search(r"(?:^|/)(?:apt|docker|ip|nginx)\b", stripped):
        return "host_management"
    if re.search(r"(?:^|/)(?:getent|id|whoami)\b", stripped):
        return "identity"
    return "manual_review"


def dynamic_markers(command: str) -> list[str]:
    markers = []
    if SHA40.search(command):
        markers.append("sha40")
    if SHA256.search(command):
        markers.append("sha256")
    if DATE.search(command):
        markers.append("date")
    if LARGE_INTEGER.search(command):
        markers.append("large_integer")
    if re.search(r"\bpython(?:3(?:\.\d+)?)?\s+-c\b", command):
        markers.append("python_dash_c")
    return markers


def build_inventory(text: str, expected_count: int | None = None) -> dict[str, Any]:
    commands = parse_allowed_commands(text)
    if expected_count is not None and len(commands) != expected_count:
        raise InventoryError(f"allowed_command_count_mismatch:{len(commands)}:{expected_count}")
    rows = []
    for index, command in enumerate(commands):
        family = command_family(command)
        rows.append(
            {
                "index": index,
                "command_sha256": hashlib.sha256(command.encode("utf-8")).hexdigest(),
                "actor_route": actor_route(command),
                "family": family,
                "dynamic_markers": dynamic_markers(command),
                "migration_disposition": (
                    "MANUAL_REVIEW"
                    if family in {"filesystem_mutation", "host_management", "manual_review"}
                    else "TYPED_SCHEMA_CANDIDATE"
                ),
            }
        )
    families = Counter(row["family"] for row in rows)
    actors = Counter(row["actor_route"] for row in rows)
    dispositions = Counter(row["migration_disposition"] for row in rows)
    return {
        "schema_version": 1,
        "source_config_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "allowed_commands_count": len(commands),
        "raw_commands_in_output": False,
        "family_counts": dict(sorted(families.items())),
        "actor_route_counts": dict(sorted(actors.items())),
        "migration_disposition_counts": dict(sorted(dispositions.items())),
        "rows": rows,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--expected-count", type=int)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        text = args.config.read_text(encoding="utf-8")
        result = build_inventory(text, args.expected_count)
    except (OSError, UnicodeError, InventoryError) as exc:
        print(json.dumps({"INVENTORY": "BLOCKED", "REASON": str(exc)}, sort_keys=True))
        return 20
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

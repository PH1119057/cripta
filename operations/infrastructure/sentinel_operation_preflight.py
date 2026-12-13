#!/usr/bin/env python3
"""Validate an operation against the versioned SentinelX target catalog.

This program is deliberately preflight-only.  It never invokes the declared
executable, switches user, reads SentinelX configuration, or authorizes a
project mutation.  Live actor, allowlist and authorization checks remain
separate gates owned by the canonical documents referenced by the catalog.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

DEFAULT_CATALOG = Path(__file__).with_name("sentinel_capability_catalog.json")
SHELL_META = re.compile(r"[;&|`$<>\r\n\x00]")
SHA40 = re.compile(r"^[0-9a-f]{40}$")


class PreflightError(ValueError):
    """A stable, owner-facing preflight rejection."""

    def __init__(self, failure_layer: str, reason: str) -> None:
        super().__init__(reason)
        self.failure_layer = failure_layer
        self.reason = reason


def _load_catalog(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreflightError("CATALOG_INVALID", str(exc)) from exc
    if not isinstance(value, dict) or not isinstance(value.get("operations"), dict):
        raise PreflightError("CATALOG_INVALID", "operations_mapping_required")
    return value


def _parse_arguments(values: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw in values:
        if "=" not in raw:
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"invalid_argument:{raw}")
        key, value = raw.split("=", 1)
        if not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"invalid_argument_name:{key}")
        if key in parsed:
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"duplicate_argument:{key}")
        if SHELL_META.search(value):
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"shell_metacharacter:{key}")
        parsed[key] = value
    return parsed


def _validate_path(value: str, roots: list[str], key: str) -> str:
    path = PurePosixPath(value)
    if not path.is_absolute():
        raise PreflightError("COMMAND_SCHEMA_REJECTED", f"path_not_absolute:{key}")
    if ".." in path.parts:
        raise PreflightError("COMMAND_SCHEMA_REJECTED", f"path_traversal:{key}")
    normalized = str(path)
    allowed = False
    for raw_root in roots:
        root = PurePosixPath(raw_root)
        try:
            path.relative_to(root)
        except ValueError:
            continue
        allowed = True
        break
    if not allowed:
        raise PreflightError("COMMAND_SCHEMA_REJECTED", f"path_outside_allowed_roots:{key}")
    return normalized


def _validate_value(key: str, value: str, spec: dict[str, Any]) -> str | int:
    kind = spec.get("type")
    if kind == "enum":
        values = spec.get("values", [])
        if value not in values:
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"enum_rejected:{key}")
        return value
    if kind == "sha40":
        lowered = value.lower()
        if not SHA40.fullmatch(lowered):
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"sha40_rejected:{key}")
        return lowered
    if kind == "absolute_path":
        return _validate_path(value, spec.get("allowed_roots", []), key)
    if kind == "bounded_int":
        if not re.fullmatch(r"[0-9]+", value):
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"integer_rejected:{key}")
        integer = int(value)
        if integer < int(spec["minimum"]) or integer > int(spec["maximum"]):
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"integer_out_of_bounds:{key}")
        return integer
    if kind == "identifier":
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or re.fullmatch(pattern, value) is None:
            raise PreflightError("COMMAND_SCHEMA_REJECTED", f"identifier_rejected:{key}")
        return value
    raise PreflightError("CATALOG_INVALID", f"unknown_argument_type:{key}:{kind}")


def preflight(
    catalog: dict[str, Any],
    operation_id: str,
    requested_actor: str,
    arguments: dict[str, str],
) -> dict[str, Any]:
    operations = catalog["operations"]
    operation = operations.get(operation_id)
    if not isinstance(operation, dict):
        raise PreflightError("CAPABILITY_UNKNOWN", f"unknown_operation:{operation_id}")

    canonical_actor = operation.get("effective_actor")
    if requested_actor != canonical_actor:
        raise PreflightError(
            "ACTOR_MISMATCH",
            f"requested_actor={requested_actor};canonical_actor={canonical_actor}",
        )

    schema = operation.get("dynamic_argument_schema")
    if not isinstance(schema, dict):
        raise PreflightError("CATALOG_INVALID", "dynamic_argument_schema_required")
    unknown = sorted(set(arguments) - set(schema))
    if unknown:
        raise PreflightError("COMMAND_SCHEMA_REJECTED", f"unknown_argument:{unknown[0]}")

    validated: dict[str, str | int] = {}
    for key, spec in schema.items():
        if not isinstance(spec, dict):
            raise PreflightError("CATALOG_INVALID", f"argument_schema_invalid:{key}")
        if key not in arguments:
            if spec.get("required") is True:
                raise PreflightError("COMMAND_SCHEMA_REJECTED", f"missing_argument:{key}")
            continue
        validated[key] = _validate_value(key, arguments[key], spec)

    status = catalog.get("status", {})
    return {
        "PREFLIGHT": "PASS",
        "OPERATION_ID": operation_id,
        "CAPABILITY_ID": operation["capability_id"],
        "CAPABILITY_IMPLEMENTATION_STATUS": operation["implementation_status"],
        "CANONICAL_ACTOR": canonical_actor,
        "REQUESTED_ACTOR": requested_actor,
        "EFFECTIVE_ACTOR": "NOT_CHECKED_HERE",
        "COMMAND_SCHEMA_VALID": True,
        "VALIDATED_ARGUMENTS": validated,
        "COMMAND_SIDE_EFFECT_CLASS": operation["command_side_effect_class"],
        "PROJECT_AUTHORIZATION_CLASS": operation["project_authorization_class"],
        "PROJECT_AUTHORIZATION": "NOT_CHECKED_HERE",
        "SENTINEL_EXACT_PREFIX": "NOT_CHECKED_HERE",
        "SENTINEL_CONFIG_MIGRATED": bool(status.get("sentinel_config_migrated")),
        "EXECUTION_READY": False,
        "EXECUTED": False,
        "DENIAL_RECOVERY_ROUTE": operation["denial_recovery_route"],
    }


def _failure(exc: PreflightError, operation_id: str, requested_actor: str) -> dict[str, Any]:
    return {
        "PREFLIGHT": "BLOCKED",
        "OPERATION_ID": operation_id,
        "REQUESTED_ACTOR": requested_actor,
        "FAILURE_LAYER": exc.failure_layer,
        "REASON": exc.reason,
        "EFFECTIVE_ACTOR": "NOT_CHECKED_HERE",
        "PROJECT_AUTHORIZATION": "NOT_CHECKED_HERE",
        "SENTINEL_EXACT_PREFIX": "NOT_CHECKED_HERE",
        "EXECUTION_READY": False,
        "EXECUTED": False,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--requested-actor", required=True)
    parser.add_argument("--arg", action="append", default=[])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        catalog = _load_catalog(args.catalog)
        arguments = _parse_arguments(args.arg)
        result = preflight(catalog, args.operation, args.requested_actor, arguments)
    except PreflightError as exc:
        result = _failure(exc, args.operation, args.requested_actor)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 20
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

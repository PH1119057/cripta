"""Permanent component-scoped mechanical deployment and rollback.

This module is an actuator, not release authorization. Its caller is the
verified management Release Controller, which owns exact Git/CI/ABI, fresh
signed inventory, backup, exclusive release lock and artifact attestation.
Only declared component units may be changed. No financial or DB mutation.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_SUB = re.compile(r"cripta-private-runtime@(ta-[0-9a-f]{32})\.service\Z")
_BINDING = "99-cripta-component-release.conf"
_COMPONENT_ROOT = Path("/srv/cripta/components")
_UNIT_ROOT = Path("/etc/systemd/system")
_FULL_UNIT_OWNERS = {
    "ENTRY_OBSERVER": "cripta-universal-entry-observer.service",
    "MARKET_SOURCE": "cripta-native-public-trade-source.service",
    "GATEWAY": "cripta-dashboard.service",
}
_SYSTEMCTL = "/usr/bin/systemctl"
# Reverse dependencies which can propagate an explicit stop to another unit.
_STOP_EDGES = ("BoundBy", "RequiredBy", "ConsistsOf", "PropagatesStopTo")
_UNIT_NAME = re.compile(r"[A-Za-z0-9_.@:\\-]+\Z")


class ComponentTransitionBlocked(RuntimeError):
    pass


def _failure_code(exc: Exception) -> str:
    # Only known machine-token namespaces, never traceback/HTTP/secret text.
    code = str(exc)
    if re.fullmatch(r"(?:COMPONENT_(?:HOST|TRANSITION|SIGNED_EVIDENCE)_"
                    r"|COMPONENT_DEPENDENCY_OBSERVER_"
                    r"|ENTRY_OBSERVER_865_|EXIT_SIGNED_PREFLIGHT_)[A-Z0-9_]{1,140}", code):
        return code
    return type(exc).__name__ if type(exc).__name__ in (
        "RuntimeError", "ValueError", "OSError", "FileNotFoundError",
        "PermissionError", "TimeoutExpired", "KeyError",
    ) else "UNCLASSIFIED_EXCEPTION"


# Exact read-only failures are eligible for retry only after complete rollback.
_TRANSIENT_READ_FAILURES = frozenset({
    "COMPONENT_HOST_OBSERVER_SIGNED_READ_TIMEOUT",
    "COMPONENT_HOST_OBSERVER_SIGNED_P90_PRIVATE_IPC_TRANSPORT_UNAVAILABLE",
    "COMPONENT_HOST_OBSERVER_SIGNED_P90_PRIVATE_IPC_RECOVERY_BLOCKED_"
    "P90_REAL_RECOVERY_SIGNED_GET_UNAVAILABLE",
    "COMPONENT_HOST_OBSERVER_DB_READ_TIMEOUT",
    "COMPONENT_HOST_SIGNED_WAIT_EXPIRED",
    "ENTRY_OBSERVER_865_SIGNED_RECONCILIATION_WAIT_EXPIRED",
})


def transient_read_failure(code: str) -> bool:
    return code in _TRANSIENT_READ_FAILURES


def verified_rollback_receipt(phases: list[str]) -> bool:
    """Only exact terminal rollback, never an intent or unknown outcome."""
    tail = [
        "COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT",
        "ROLLBACK_BINDING_INTENT", "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT",
        "ROLLBACK_IDENTITY_VERIFIED",
    ]
    return (
        len(phases) >= len(tail) + 3
        and phases[-len(tail)-2:-2] == tail
        and phases[-2] in {"ROLLBACK_SIGNED_VERIFIED", "ROLLBACK_SCOPE_VERIFIED"}
        and phases[-1] == "COMPONENT_ROLLBACK_VERIFIED"
        and "DEPLOY_IDENTITY_VERIFIED" in phases[:-len(tail)-2]
        and phases[-len(tail)-3].startswith("COMPONENT_FAILURE_CAUSE:")
    )


def retryable_verified_rollback(phases: list[str]) -> bool:
    return (verified_rollback_receipt(phases)
            and transient_read_failure(phases[-9].removeprefix("COMPONENT_FAILURE_CAUSE:")))


class _JournalUnavailable(RuntimeError):
    pass


def _need(ok: bool, code: str) -> None:
    if not ok:
        raise ComponentTransitionBlocked("COMPONENT_TRANSITION_" + code)



def prove_automatic_restart(
    *, unit: str, prior: dict[str, Any], current: dict[str, Any],
    observed_us: int, records: list[dict[str, Any]], allowed_exit: int,
) -> dict[str, Any]:
    """Prove the entire bounded automatic restart chain, never start a unit."""
    def hex_id(value: object) -> bool:
        return (isinstance(value, str)
                and re.fullmatch(r"[0-9a-f]{32}", value) is not None
                and value != "0" * 32)

    old, new = prior["identity"], current["identity"]
    boot, invocation = current["boot_id"], current["invocation_id"]
    count = current["restarts"]
    _need(old["commit"] == new["commit"] and old["pid"] != new["pid"]
          and type(old["pid"]) is int and old["pid"] > 0
          and type(new["pid"]) is int and new["pid"] > 0
          and type(old["start_ticks"]) is int and type(new["start_ticks"]) is int
          and 0 < old["start_ticks"] < new["start_ticks"]
          and type(count) is int and type(prior["restarts"]) is int
          and count > prior["restarts"] >= 0
          and hex_id(boot) and hex_id(invocation)
          and type(current["started_us"]) is int and current["started_us"] > 0
          and type(observed_us) is int and observed_us > 0
          and type(allowed_exit) is int and 0 < allowed_exit < 256,
          "AUTOMATIC_RESTART_IDENTITY")
    _need(0 < len(records) <= 128, "AUTOMATIC_RESTART_JOURNAL_BOUNDS")
    manager: list[dict[str, Any]] = []
    for row in records:
        _need(isinstance(row, dict) and row.get("_BOOT_ID") == boot
              and isinstance(row.get("__REALTIME_TIMESTAMP"), str)
              and row["__REALTIME_TIMESTAMP"].isdigit()
              and isinstance(row.get("__MONOTONIC_TIMESTAMP"), str)
              and row["__MONOTONIC_TIMESTAMP"].isdigit(),
              "AUTOMATIC_RESTART_JOURNAL_IDENTITY")
        if int(row["__REALTIME_TIMESTAMP"]) <= observed_us:
            continue
        if row.get("_PID") == "1":
            _need(row.get("UNIT") == unit, "AUTOMATIC_RESTART_UNIT")
            manager.append(row)
    manager.sort(key=lambda row: int(row["__MONOTONIC_TIMESTAMP"]))
    delta = count - prior["restarts"]
    _need(len(manager) == 3 * delta, "AUTOMATIC_RESTART_MANAGER_CHAIN")
    old_invocation = manager[0].get("INVOCATION_ID")
    _need(hex_id(old_invocation), "AUTOMATIC_RESTART_PRIOR_INVOCATION")
    expected_invocation = old_invocation
    seen = {old_invocation}
    previous_monotonic = 0
    previous_realtime = observed_us
    chain = []
    for offset in range(delta):
        exit_row, restart_row, start_row = manager[3*offset:3*offset+3]
        next_invocation = start_row.get("INVOCATION_ID")
        times = [int(row["__MONOTONIC_TIMESTAMP"])
                 for row in (exit_row, restart_row, start_row)]
        wall = [int(row["__REALTIME_TIMESTAMP"])
                for row in (exit_row, restart_row, start_row)]
        expected_count = prior["restarts"] + offset + 1
        _need(hex_id(next_invocation) and next_invocation not in seen
              and exit_row.get("INVOCATION_ID") == expected_invocation
              and exit_row.get("MESSAGE_ID") == "98e322203f7a4ed290d09fe03c09fe15"
              and exit_row.get("EXIT_CODE") == "exited"
              and exit_row.get("EXIT_STATUS") == str(allowed_exit)
              and restart_row.get("MESSAGE_ID") == "5eb03494b6584870a536b337290809b3"
              and restart_row.get("INVOCATION_ID") == expected_invocation
              and restart_row.get("N_RESTARTS") == str(expected_count)
              and start_row.get("MESSAGE_ID") == "39f53479d3a045ac8e11786248231fbf"
              and previous_monotonic < times[0] < times[1] < times[2]
              and previous_realtime < wall[0] < wall[1] <= wall[2],
              "AUTOMATIC_RESTART_EXIT_CHAIN")
        chain.append({
            "prior_invocation_id": expected_invocation, "current_invocation_id": next_invocation,
            "restarts": expected_count, "exit_us": wall[0], "started_us": wall[2],
        })
        seen.add(next_invocation)
        expected_invocation = next_invocation
        previous_monotonic, previous_realtime = times[2], wall[2]
    _need(expected_invocation == invocation
          and int(manager[-2]["__MONOTONIC_TIMESTAMP"]) < current["started_us"]
          <= int(manager[-1]["__MONOTONIC_TIMESTAMP"]),
          "AUTOMATIC_RESTART_FINAL_INVOCATION")
    exit_row = manager[0]
    if prior.get("invocation_id") is not None:
        _need(prior["invocation_id"] == old_invocation and prior.get("boot_id") == boot
              and type(prior.get("started_us")) is int
              and prior["started_us"] < int(exit_row["__MONOTONIC_TIMESTAMP"]),
              "AUTOMATIC_RESTART_PRIOR_INVOCATION")
    else:
        _need(any(row.get("_PID") == str(old["pid"])
                  and row.get("_SYSTEMD_INVOCATION_ID") == old_invocation
                  and observed_us < int(row["__REALTIME_TIMESTAMP"])
                  <= int(exit_row["__REALTIME_TIMESTAMP"])
                  and int(row["__MONOTONIC_TIMESTAMP"])
                  < int(exit_row["__MONOTONIC_TIMESTAMP"])
                  for row in records), "AUTOMATIC_RESTART_LEGACY_PID_UNVERIFIED")
    return {
        "prior_invocation_id": old_invocation, "current_invocation_id": invocation,
        "boot_id": boot, "exit_status": allowed_exit, "restarts": count,
        "exit_us": chain[-1]["exit_us"],
        "started_us": chain[-1]["started_us"],
        "chain": chain,
    }


def private_units(units: tuple[str, ...]) -> tuple[str, ...]:
    """A reviewed MAIN/SUB pair, not a wildcard or all service instances."""
    _need(len(units) == 2 and units[0] == "cripta-private-runtime.service"
          and _SUB.fullmatch(units[1]) is not None, "PRIVATE_UNIT_SET")
    return units


def component_units(component: str, units: tuple[str, ...]) -> tuple[str, ...]:
    if component == "PRIVATE_RUNTIME":
        return private_units(units)
    fixed = {
        "EXIT": ("cripta-universal-exit-consumer.service",),
        **{component: (unit,) for component, unit in _FULL_UNIT_OWNERS.items()},
    }
    _need(component in fixed and units == fixed.get(component), "UNIT_SCOPE")
    return units


def coordinated_restart_units(
    component: str, units: tuple[str, ...], dependents: tuple[str, ...],
) -> tuple[str, ...]:
    """Exact reviewed dependent restarts, never dependent code installation."""
    component_units(component, units)
    if not dependents:
        return ()
    _need(component == "PRIVATE_RUNTIME", "DEPENDENT_RESTART_SCOPE")
    sub = _SUB.fullmatch(units[1])
    assert sub is not None
    allowed = ("cripta-universal-entry-consumer@" + sub.group(1) + ".service",)
    _need(dependents == allowed, "DEPENDENT_RESTART_SCOPE")
    return dependents


def component_release_root(component: str, commit: str) -> Path:
    roots = {"PRIVATE_RUNTIME": "private_runtime", "EXIT": "exit",
             "ENTRY_OBSERVER": "entry_observer", "MARKET_SOURCE": "market_source",
             "GATEWAY": "gateway"}
    _need(component in roots and _SHA.fullmatch(commit) is not None, "RELEASE_IDENTITY")
    return _COMPONENT_ROOT / roots[component] / "releases" / commit


def full_unit_successor(component: str, old: bytes, baseline: str, commit: str) -> bytes:
    """Replace only the reviewed immutable root and the exact release marker.

    The selected adapter must independently attest the prior unit bytes and
    candidate closure. This pure function never confers installation rights.
    """
    _need(component in ("ENTRY_OBSERVER", "MARKET_SOURCE") and baseline != commit,
          "FULL_UNIT_SCOPE")
    prior = str(component_release_root(component, baseline)).encode("ascii")
    new = str(component_release_root(component, commit)).encode("ascii")
    old_sha, new_sha = baseline.encode("ascii"), commit.encode("ascii")
    if component == "ENTRY_OBSERVER":
        count = 8
        marker = b"Environment=CRIPTA_RELEASE_COMMIT=" + old_sha + b"\n"
    else:
        count = 6
        marker = b"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT=" + old_sha + b" "
    _need(len(old) <= 16384 and old.count(prior) == count
          and old.count(marker) == 1 and old.count(old_sha) == count + 1
          and new not in old and new_sha not in old,
          "FULL_UNIT_PRIOR_BYTES")
    result = old.replace(prior, new).replace(marker, marker.replace(old_sha, new_sha), 1)
    _need(old_sha not in result and result.count(new) == count
          and result.count(new_sha) == count + 1
          and result.replace(new, prior).replace(marker.replace(old_sha, new_sha), marker, 1)
              == old, "FULL_UNIT_SUCCESSOR_BYTES")
    return result


def market_source_dependency_binding(old: bytes, commit: str, dependency_digest: str) -> bytes:
    """Same-source full-unit dependency binding; never alter producer configuration.

    The caller must attest the complete prior unit, mixed source inventory,
    sealed dependency and rollback. The explicit ExecStart environment wins
    over the shared EnvironmentFile without editing that file.
    """
    root = component_release_root("MARKET_SOURCE", commit)
    _need(isinstance(dependency_digest, str)
          and re.fullmatch(r"[a-f0-9]{64}", dependency_digest) is not None,
          "NATIVE_DEPENDENCY_DIGEST")
    bundle = _COMPONENT_ROOT / "dependencies" / dependency_digest
    entry = root / "operations/monitoring/native_public_trade_source.py"
    prior = (
        f"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT={commit} "
        f"{root / '.venv/bin/python'} {entry}"
    ).encode("ascii")
    pythonpath = f"{root}/src:{root}"
    lines = old.splitlines()
    _need(len(old) <= 16384 and old.endswith(b"\n")
          and [line for line in lines if line.startswith(b"ExecStart=")] == [prior]
          and [line for line in lines if line.startswith(b"WorkingDirectory=")]
              == [f"WorkingDirectory={root}".encode("ascii")]
          and [line for line in lines if line.startswith(b"Environment=PYTHONPATH=")]
              == [f"Environment=PYTHONPATH={pythonpath}".encode("ascii")]
          and old.count(prior + b"\n") == 1
          and str(bundle).encode("ascii") not in old,
          "NATIVE_DEPENDENCY_PRIOR_BYTES")
    candidate = (
        f"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT={commit} "
        f"PYTHONPATH={pythonpath}:{bundle / 'usr/lib/python3.12/site-packages'} "
        f"{bundle / 'usr/bin/python'} -B -S -P {entry}"
    ).encode("ascii")
    result = old.replace(prior + b"\n", candidate + b"\n", 1)
    _need(result.replace(candidate + b"\n", prior + b"\n", 1) == old,
          "NATIVE_DEPENDENCY_UNIT_BYTES")
    return result


def market_source_sealed_successor_binding(
    old: bytes, baseline: str, commit: str, dependency_digest: str,
) -> bytes:
    """Repeated source update: keep the exact sealed interpreter and policy."""
    prior = component_release_root("MARKET_SOURCE", baseline)
    bundle = dependency_bundle_root(dependency_digest)
    entry = prior / "operations/monitoring/native_public_trade_source.py"
    legacy = (
        f"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT={baseline} "
        f"{prior / '.venv/bin/python'} {entry}\n"
    ).encode("ascii")
    sealed = (
        f"ExecStart=/usr/bin/env CRIPTA_RELEASE_COMMIT={baseline} "
        f"PYTHONPATH={prior}/src:{prior}:{bundle / 'usr/lib/python3.12/site-packages'} "
        f"{bundle / 'usr/bin/python'} -B -S -P {entry}\n"
    ).encode("ascii")
    _need(old.count(sealed) == 1, "NATIVE_SEALED_PRIOR_COMMAND")
    original = old.replace(sealed, legacy, 1)
    _need(market_source_dependency_binding(original, baseline, dependency_digest) == old,
          "NATIVE_SEALED_PRIOR_BINDING")
    return market_source_dependency_binding(
        full_unit_successor("MARKET_SOURCE", original, baseline, commit),
        commit, dependency_digest,
    )


def observer_dependency_binding(old: bytes, commit: str, dependency_digest: str) -> bytes:
    """Same sealed Observer source, replace only interpreter and import path."""
    root = component_release_root("ENTRY_OBSERVER", commit)
    _need(re.fullmatch(r"[a-f0-9]{64}", dependency_digest) is not None,
          "OBSERVER_DEPENDENCY_DIGEST")
    bundle = _COMPONENT_ROOT / "dependencies" / dependency_digest
    entry = root / "operations/monitoring/universal_entry_shadow.py"
    previous = f"ExecStart={root / '.venv/bin/python'} -B {entry}\n".encode("ascii")
    path = f"Environment=PYTHONPATH={root}/src:{root}\n".encode("ascii")
    replacement = f"ExecStart={bundle / 'usr/bin/python'} -B -S -P {entry}\n".encode("ascii")
    new_path = path[:-1] + f":{bundle / 'usr/lib/python3.12/site-packages'}\n".encode("ascii")
    # The historical pinned Observer unit may have no final LF; preserve it exactly.
    _need(len(old) <= 16384 and old.count(previous) == 1
          and old.count(path) == 1
          and [r for r in old.splitlines() if r.startswith(b"ExecStart=")] == [previous[:-1]]
          and [r for r in old.splitlines() if r.startswith(b"Environment=PYTHONPATH=")]
              == [path[:-1]]
          and [r for r in old.splitlines() if r.startswith(b"WorkingDirectory=")]
              == [f"WorkingDirectory={root}".encode("ascii")]
          and [r for r in old.splitlines() if r.startswith(b"Environment=CRIPTA_RELEASE_COMMIT=")]
              == [f"Environment=CRIPTA_RELEASE_COMMIT={commit}".encode("ascii")]
          and str(bundle).encode("ascii") not in old, "OBSERVER_DEPENDENCY_PRIOR_BYTES")
    result = old.replace(previous, replacement, 1).replace(path, new_path, 1)
    _need(result.replace(replacement, previous, 1).replace(new_path, path, 1) == old,
          "OBSERVER_DEPENDENCY_UNIT_DELTA")
    return result


def observer_recovery_successor_binding(
    old: bytes, baseline: str, commit: str, dependency_digest: str,
) -> bytes:
    """Keep the sealed dependency and change source + recovery policy together.

    Prior bytes are attested against the accepted binding receipt by the
    caller. Reverse only the two exact dependency substitutions so the
    existing immutable-root builder can prove every path and marker.
    """
    prior = component_release_root("ENTRY_OBSERVER", baseline)
    _need(baseline != commit and re.fullmatch(r"[a-f0-9]{64}", dependency_digest)
          is not None, "OBSERVER_RECOVERY_SUCCESSOR_SCOPE")
    bundle = _COMPONENT_ROOT / "dependencies" / dependency_digest
    entry = prior / "operations/monitoring/universal_entry_shadow.py"
    sealed_cmd = f"ExecStart={bundle / 'usr/bin/python'} -B -S -P {entry}\n".encode()
    legacy_cmd = f"ExecStart={prior / '.venv/bin/python'} -B {entry}\n".encode()
    legacy_path = f"Environment=PYTHONPATH={prior}/src:{prior}\n".encode()
    sealed_path = legacy_path[:-1] + f":{bundle / 'usr/lib/python3.12/site-packages'}\n".encode()
    lines = old.splitlines()
    policy = {
        b"Restart=": b"Restart=on-failure",
        b"RestartPreventExitStatus=": b"RestartPreventExitStatus=42",
        b"RestartSec=": b"RestartSec=5",
        b"StartLimitIntervalSec=": b"StartLimitIntervalSec=300",
        b"StartLimitBurst=": b"StartLimitBurst=3",
    }
    _need(len(old) <= 16384 and old.count(sealed_cmd) == old.count(sealed_path) == 1
          and all(old.count(key) == 1
                  and [line for line in lines if line.startswith(key)] == [value]
                  for key, value in policy.items()), "OBSERVER_RECOVERY_PRIOR_POLICY")
    legacy = old.replace(sealed_cmd, legacy_cmd, 1).replace(sealed_path, legacy_path, 1)
    _need(observer_dependency_binding(legacy, baseline, dependency_digest) == old,
          "OBSERVER_RECOVERY_PRIOR_DEPENDENCY")
    successor = full_unit_successor("ENTRY_OBSERVER", legacy, baseline, commit)
    sealed = observer_dependency_binding(successor, commit, dependency_digest)
    old_policy = b"RestartPreventExitStatus=42\n"
    new_policy = b"RestartPreventExitStatus=42 44\n"
    _need(sealed.count(old_policy) == 1, "OBSERVER_RECOVERY_POLICY_LINE")
    result = sealed.replace(old_policy, new_policy, 1)
    old_comment = b"# window. Terminal fail-closed exit 42 remains explicitly non-restartable."
    new_comment = b"# window. Unknown 42 and known non-recoverable 44 are non-restartable."
    _need(result.count(old_comment) == 1, "OBSERVER_RECOVERY_POLICY_COMMENT")
    result = result.replace(old_comment, new_comment, 1)
    _need(result.replace(new_policy, old_policy, 1).replace(new_comment, old_comment, 1)
          == sealed, "OBSERVER_RECOVERY_POLICY_DELTA")
    return result


def observer_sealed_successor_binding(
    old: bytes, baseline: str, commit: str, dependency_digest: str,
) -> bytes:
    """Ordinary running Observer successor; preserve the accepted restart policy.

    Unlike the historical recovery successor this does not require exit 42,
    change the restart policy, or authorize a legacy checkpoint registration.
    The controller must separately attest the prior receipt, directed inputs,
    durable cursor ownership and rollback before using these unit bytes.
    """
    prior = component_release_root("ENTRY_OBSERVER", baseline)
    _need(baseline != commit and _SHA.fullmatch(commit) is not None
          and re.fullmatch(r"[a-f0-9]{64}", dependency_digest) is not None,
          "OBSERVER_SEALED_SUCCESSOR_SCOPE")
    bundle = _COMPONENT_ROOT / "dependencies" / dependency_digest
    entry = prior / "operations/monitoring/universal_entry_shadow.py"
    sealed_cmd = f"ExecStart={bundle / 'usr/bin/python'} -B -S -P {entry}\n".encode()
    legacy_cmd = f"ExecStart={prior / '.venv/bin/python'} -B {entry}\n".encode()
    legacy_path = f"Environment=PYTHONPATH={prior}/src:{prior}\n".encode()
    sealed_path = legacy_path[:-1] + f":{bundle / 'usr/lib/python3.12/site-packages'}\n".encode()
    lines = old.splitlines()
    policy = {
        b"Restart=": b"Restart=on-failure",
        b"RestartSec=": b"RestartSec=5",
        b"StartLimitIntervalSec=": b"StartLimitIntervalSec=300",
        b"StartLimitBurst=": b"StartLimitBurst=3",
    }
    exits = [line for line in lines if line.startswith(b"RestartPreventExitStatus=")]
    _need(len(old) <= 16384 and old.count(sealed_cmd) == old.count(sealed_path) == 1
          and exits in ([b"RestartPreventExitStatus=42"], [b"RestartPreventExitStatus=42 44"])
          and old.count(b"RestartPreventExitStatus=") == old.count(b"ExecStart=") == 1
          and all(old.count(key) == 1
                  and [line for line in lines if line.startswith(key)] == [value]
                  for key, value in policy.items()), "OBSERVER_SEALED_PRIOR_POLICY")
    legacy = old.replace(sealed_cmd, legacy_cmd, 1).replace(sealed_path, legacy_path, 1)
    _need(observer_dependency_binding(legacy, baseline, dependency_digest) == old,
          "OBSERVER_SEALED_PRIOR_DEPENDENCY")
    successor = full_unit_successor("ENTRY_OBSERVER", legacy, baseline, commit)
    return observer_dependency_binding(successor, commit, dependency_digest)


def observer_recovery_manager_matches(fields: Mapping[str, str], raw: bytes) -> bool:
    """Manager readback must attest policy as well as command and immutable root."""
    lines = raw.splitlines()
    exits = [line for line in lines if line.startswith(b"RestartPreventExitStatus=")]
    expected = {
        b"RestartPreventExitStatus=42": "42",
        b"RestartPreventExitStatus=42 44": "42 44",
    }
    return (
        len(exits) == 1 and exits[0] in expected
        and fields.get("RestartPreventExitStatus") == expected[exits[0]]
        and fields.get("Restart") == "on-failure"
        and fields.get("RestartUSec") == "5s"
        and fields.get("StartLimitIntervalUSec") == "5min"
        and fields.get("StartLimitBurst") == "3"
        and fields.get("NeedDaemonReload") == "no"
        and not fields.get("DropInPaths")
        and _full_unit_manager_matches(fields, raw)
    )


def gateway_dependency_binding(old: bytes, baseline: str, commit: str,
                               dependency_digest: str) -> bytes:
    prior = component_release_root("GATEWAY", baseline)
    root = component_release_root("GATEWAY", commit)
    _need(prior != root and re.fullmatch(r"[a-f0-9]{64}", dependency_digest) is not None,
          "GATEWAY_DEPENDENCY_SCOPE")
    bundle = _COMPONENT_ROOT / "dependencies" / dependency_digest
    prior_root, next_root = os.fsencode(prior), os.fsencode(root)
    _need(len(old) <= 16384 and old.count(prior_root) == 6 and next_root not in old,
          "GATEWAY_DEPENDENCY_PRIOR_ROOT")
    raw = old.replace(prior_root, next_root)
    old_cmd = f"ExecStart={root}/.venv/bin/python -B {root}/operations/dashboard/app.py\n"
    new_cmd = (f"ExecStart={bundle}/usr/bin/python -B -S -P "
               f"{root}/operations/dashboard/app.py\n")
    old_env = f"Environment=PYTHONPATH={root}/src:{root}\n"
    new_env = old_env[:-1] + f":{bundle}/usr/lib/python3.12/site-packages\n"
    _need(raw.count(old_cmd.encode()) == raw.count(old_env.encode()) == 1
          and len([x for x in raw.splitlines() if x.startswith(b"ExecStart=")]) == 1
          and len([x for x in raw.splitlines() if x.startswith(b"Environment=PYTHONPATH=")]) == 1,
          "GATEWAY_DEPENDENCY_PRIOR_COMMAND")
    result = raw.replace(old_cmd.encode(), new_cmd.encode()).replace(
        old_env.encode(), new_env.encode())
    _need(result.replace(new_cmd.encode(), old_cmd.encode()).replace(
        new_env.encode(), old_env.encode()).replace(next_root, prior_root) == old,
        "GATEWAY_DEPENDENCY_UNIT_DELTA")
    return result


def gateway_sealed_successor_binding(
    old: bytes, baseline: str, commit: str, dependency_digest: str,
) -> bytes:
    """Render both generations from the same verified historical unit layout."""
    prior = component_release_root("GATEWAY", baseline)
    root = component_release_root("GATEWAY", commit)
    bundle = dependency_bundle_root(dependency_digest)
    _need(prior != root and len(old) <= 16384, "GATEWAY_SEALED_SCOPE")
    old_cmd = (
        f"ExecStart={bundle}/usr/bin/python -B -S -P "
        f"{prior}/operations/dashboard/app.py\n"
    ).encode()
    old_env = (
        f"Environment=PYTHONPATH={prior}/src:{prior}:"
        f"{bundle}/usr/lib/python3.12/site-packages\n"
    ).encode()
    legacy_cmd = f"ExecStart={prior}/.venv/bin/python -B {prior}/operations/dashboard/app.py\n"
    legacy_env = f"Environment=PYTHONPATH={prior}/src:{prior}\n"
    _need(old.count(old_cmd) == old.count(old_env) == 1, "GATEWAY_SEALED_PRIOR_COMMAND")
    original = old.replace(old_cmd, legacy_cmd.encode()).replace(old_env, legacy_env.encode())
    # Reconstruct the accepted binding from a different immutable root to
    # independently validate all occurrences, including the source env.
    temporary = original.replace(os.fsencode(prior), os.fsencode(root))
    _need(gateway_dependency_binding(temporary, commit, baseline, dependency_digest) == old,
          "GATEWAY_SEALED_PRIOR_BINDING")
    return gateway_dependency_binding(original, baseline, commit, dependency_digest)


def dependency_bundle_root(expected: str) -> Path:
    _need(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected) is not None,
          "DEPENDENCY_DIGEST")
    return _COMPONENT_ROOT / "dependencies" / expected


@dataclass(frozen=True)
class SealedDependencyProof:
    """Independent checks supplied by the existing verified controller."""

    digest: str
    root: Path
    verify_artifact: Callable[[], None]
    verify_process: Callable[[int], None]

    def __post_init__(self) -> None:
        _need(self.root == dependency_bundle_root(self.digest)
              and callable(self.verify_artifact) and callable(self.verify_process),
              "DEPENDENCY_PROOF")


def pinned_binding(
    component: str, unit: str, commit: str, *, dependency_digest: str | None = None,
) -> bytes:
    # The native producer already uses a whole pinned unit, not a legacy
    # drop-in. Never permit two competing bindings for the same writer.
    _need(component not in ("MARKET_SOURCE", "GATEWAY"), "FULL_UNIT_BINDING_REQUIRED")
    root = component_release_root(component, commit)
    entry = {
        "PRIVATE_RUNTIME": "operations/connectivity/private_runtime.py",
        "EXIT": "operations/connectivity/universal_exit_consumer.py",
        "ENTRY_OBSERVER": "operations/monitoring/universal_entry_shadow.py",
    }[component]
    if component == "PRIVATE_RUNTIME":
        sub = _SUB.fullmatch(unit)
        _need(unit == "cripta-private-runtime.service" or sub is not None, "UNIT_SCOPE")
        args = " --sub-account=" + sub.group(1) if sub else ""
        pythonpath = ":".join(str(root / p) for p in (
            "src", "operations/connectivity", "research/server/connectivity",
        ))
    else:
        component_units(component, (unit,))
        args = ""
        pythonpath = ":".join(str(root / p) for p in (
            "src", "operations/connectivity", "operations/monitoring",
        ))
    command = f"{root / '.venv/bin/python'} -B {root / entry}{args}"
    if dependency_digest is not None:
        bundle = dependency_bundle_root(dependency_digest)
        pythonpath += ":" + str(bundle / "usr/lib/python3.12/site-packages")
        # Explicit env assignment wins over the retained release.env. -S/-P
        # exclude implicit site and script/current-directory search paths.
        command = (f"/usr/bin/env PYTHONPATH={pythonpath} {bundle / 'usr/bin/python'}"
                   f" -B -S -P {root / entry}{args}")
    # EnvironmentFile is appended after the legacy shared env: exact component
    # commit and PYTHONPATH are carried by its immutable non-secret release.env.
    # No credentials, user, privileges, service dependencies or sandbox change.
    return (
        "[Service]\n"
        f"WorkingDirectory={root}\n"
        f"Environment=PYTHONPATH={pythonpath}\n"
        f"EnvironmentFile={root / 'release.env'}\n"
        "ExecStart=\n"
        f"ExecStart={command}\n"
    ).encode("ascii")


@dataclass(frozen=True)
class UnitBinding:
    unit: str
    prior: bytes | None
    candidate: bytes

    def __post_init__(self) -> None:
        _need(self.prior != self.candidate and bool(self.candidate), "BINDING_DELTA")


class ComponentActuator(Protocol):
    def before(self) -> object: ...
    def reconcile(self) -> bool: ...
    def stop_owned(self) -> None: ...
    def prove_stopped(self) -> None: ...
    def switch(self, *, to_candidate: bool) -> None: ...
    def reload(self) -> None: ...
    def start_owned(self, *, candidate: bool) -> None: ...
    def verify(self, *, candidate: bool) -> None: ...
    def verify_signed(self) -> None: ...
    def verify_scope(self) -> None: ...
    def verify_rollback_scope(self) -> None: ...
    def verify_neighbors(self, prior: object) -> None: ...


class RegistryTransition(Protocol):
    """Controller-owned registry lifecycle under the existing release lock."""

    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


def _switch(
    io: ComponentActuator, record: Callable[[str], None], *, to_candidate: bool,
    scope_only: bool = False,
) -> None:
    prefix = "DEPLOY_" if to_candidate else "ROLLBACK_"
    record(prefix + "STOP_INTENT")
    io.stop_owned()
    io.prove_stopped()
    record(prefix + "BINDING_INTENT")
    io.switch(to_candidate=to_candidate)
    record(prefix + "RELOAD_INTENT")
    io.reload()
    record(prefix + "START_INTENT")
    io.start_owned(candidate=to_candidate)
    io.verify(candidate=to_candidate)
    record(prefix + "IDENTITY_VERIFIED")
    if scope_only:
        if to_candidate:
            io.verify_scope()
        else:
            io.verify_rollback_scope()
        record(prefix + "SCOPE_VERIFIED")
    else:
        io.verify_signed()
        record(prefix + "SIGNED_VERIFIED")


def scope_resume_direction(
    events: list[dict[str, Any]], *, supplementary: frozenset[str] = frozenset(),
) -> bool:
    """Recognize only a recorded start, never an uncertain stop or binding intent.

    Adapter must independently verify its sealed checkpoint, running identity,
    owner-specific behavior and unaffected services. No service action here.
    """
    phases = [row.get("phase") for row in events]
    _need(all(isinstance(p, str) for p in phases), "RESUME_JOURNAL_PHASE")
    common = [p for p in phases if p not in supplementary]
    forward = ["ADMISSION", "COMPONENT_PREPARED", "DEPLOY_STOP_INTENT",
               "DEPLOY_BINDING_INTENT", "DEPLOY_RELOAD_INTENT", "DEPLOY_START_INTENT",
               "DEPLOY_IDENTITY_VERIFIED", "DEPLOY_SCOPE_VERIFIED",
               "COMPONENT_RUNTIME_ACCEPTANCE_PENDING"]
    if len(common) >= 6 and common == forward[:len(common)]:
        return True
    failures = [i for i, p in enumerate(common) if p.startswith("COMPONENT_FAILURE_CAUSE:")]
    _need(len(failures) == 1, "RESUME_OUTCOME_UNKNOWN")
    cut = failures[0]
    tail = ["COMPONENT_FAILURE_RECONCILED", "ROLLBACK_STOP_INTENT",
            "ROLLBACK_BINDING_INTENT", "ROLLBACK_RELOAD_INTENT", "ROLLBACK_START_INTENT",
            "ROLLBACK_IDENTITY_VERIFIED", "ROLLBACK_SCOPE_VERIFIED"]
    remaining = common[cut + 1:]
    _need(3 <= cut <= len(forward) and common[:cut] == forward[:cut]
          and len(remaining) >= 5 and remaining == tail[:len(remaining)],
          "RESUME_OUTCOME_UNKNOWN")
    return False


def transition_component(
    io: ComponentActuator,
    *,
    record: Callable[[str], None],
    exercise_rollback: bool = True,
    accept: Callable[[], None] | None = None,
    scope_only: bool = False,
    registry: RegistryTransition | None = None,
) -> str:
    """One bounded deploy/rollback transaction; unknown state never retried.

    before() must independently verify the prepared candidate, exact prior
    unit identities, fresh backup, release lock and actual signed admission.
    record() must be durable before each side effect. When supplied, accept()
    runs the real component behavior/stability proof under the same transaction.
    Acceptance failure must restore the exact prior binding and activity state.
    Omitting it is preparation/testing only, never a completed release.
    Registry activation requires acceptance and an independently attested prior
    graph. Its fence covers physical switching, rehearsal and rollback.
    Commit is outside the mechanical rollback handler: an unknown database
    outcome must never cause another physical switch.
    """
    def durable(phase: str) -> None:
        try:
            record(phase)
        except Exception:
            raise _JournalUnavailable("COMPONENT_JOURNAL_UNVERIFIED") from None

    _need(registry is None or accept is not None, "REGISTRY_ACCEPTANCE_REQUIRED")
    if scope_only:
        _need(isinstance(io, SystemdComponentBindings)
              and (io.units == ("cripta-universal-entry-observer.service",)
                   or (isinstance(io, FullUnitComponentBindings)
                       and (io.units == (_FULL_UNIT_OWNERS["MARKET_SOURCE"],)
                            or (io.units == (_FULL_UNIT_OWNERS["GATEWAY"],)
                                and io._gateway_dependency)))
                   or (len(io.units) == 2 and io.units[0] == "cripta-private-runtime.service"
                       and _SUB.fullmatch(io.units[1]) is not None))
              and io._scope_check is not None and io._signed_check is None,
              "SCOPE_VERIFICATION_OWNER")
    prior = io.before()
    durable("COMPONENT_PREPARED")
    if registry is not None:
        durable("COMPONENT_REGISTRY_PREPARE_INTENT")
        registry.begin()
        durable("COMPONENT_REGISTRY_FENCED")
    try:
        _switch(io, durable, to_candidate=True, scope_only=scope_only)
        io.verify_neighbors(prior)
        if exercise_rollback:
            _switch(io, durable, to_candidate=False, scope_only=scope_only)
            io.verify_neighbors(prior)
            durable("COMPONENT_ROLLBACK_EXERCISED")
            _switch(io, durable, to_candidate=True, scope_only=scope_only)
            io.verify_neighbors(prior)
        durable("COMPONENT_RUNTIME_ACCEPTANCE_PENDING")
        if accept is None:
            return "COMPONENT_RUNTIME_ACCEPTANCE_PENDING"
        accept()
        io.verify(candidate=True)
        if scope_only:
            io.verify_scope()
        else:
            io.verify_signed()
        io.verify_neighbors(prior)
        if registry is None:
            durable("COMPONENT_RUNTIME_ACCEPTED")
            return "COMPONENT_RUNTIME_ACCEPTED"
    except _JournalUnavailable:
        # Losing the durable intent ledger is not permission to issue another
        # service command. Preserve the physical state for reconciliation.
        raise ComponentTransitionBlocked("COMPONENT_JOURNAL_UNVERIFIED") from None
    except Exception as exc:
        durable("COMPONENT_FAILURE_CAUSE:" + _failure_code(exc))
        # Exact unit bytes and service state must be re-read, not inferred
        # from a timeout or the last attempted action.
        if not io.reconcile():
            raise ComponentTransitionBlocked("COMPONENT_OUTCOME_UNKNOWN_RECONCILE_FIRST") from None
        try:
            durable("COMPONENT_FAILURE_RECONCILED")
            _switch(io, durable, to_candidate=False, scope_only=scope_only)
            io.verify_neighbors(prior)
            if registry is not None:
                registry.rollback()
                durable("COMPONENT_REGISTRY_ROLLBACK_VERIFIED")
            durable("COMPONENT_ROLLBACK_VERIFIED")
        except _JournalUnavailable:
            raise ComponentTransitionBlocked("COMPONENT_JOURNAL_UNVERIFIED") from None
        except Exception as rollback_exc:
            durable("COMPONENT_ROLLBACK_CAUSE:" + _failure_code(rollback_exc))
            raise ComponentTransitionBlocked("COMPONENT_ROLLBACK_NOT_VERIFIED") from None
        raise ComponentTransitionBlocked("COMPONENT_DEPLOY_FAILED_ROLLBACK_VERIFIED") from None

    # The actuator is already accepted; do not roll it back on a lost DB reply.
    assert registry is not None
    try:
        durable("COMPONENT_REGISTRY_ACTIVATION_INTENT")
        registry.commit()
        durable("COMPONENT_REGISTRY_ACTIVATED")
        durable("COMPONENT_RUNTIME_ACCEPTED")
    except _JournalUnavailable:
        raise ComponentTransitionBlocked("COMPONENT_JOURNAL_UNVERIFIED") from None
    except Exception:
        durable("COMPONENT_REGISTRY_ACTIVATION_OUTCOME_UNKNOWN")
        raise ComponentTransitionBlocked(
            "COMPONENT_TRANSITION_REGISTRY_ACTIVATION_OUTCOME_UNKNOWN"
        ) from None
    return "COMPONENT_RUNTIME_ACCEPTED"


class SystemdComponentBindings:
    """Actual fixed-target binding operations used by a verified release owner.

    No generic shell, arbitrary service argument or unit file path. The
    enclosing controller holds the existing shared release lock and provides
    independent artifact/signed/neighbor gates and a durable backup journal.
    """

    restart_dependents: tuple[str, ...] = ()
    _dependency_proof: SealedDependencyProof | None = None

    def __init__(
        self, *, component: str, units: tuple[str, ...], commit: str,
        previous: Mapping[str, bytes | None],
        previous_running: Mapping[str, bool],
        preflight: Callable[[], object],
        loaded_check: Callable[[str, bool], None],
        signed_check: Callable[[], None] | None,
        neighbor_check: Callable[[object], None],
        scope_check: Callable[[], None] | None = None,
        restart_dependents: tuple[str, ...] = (),
        dependent_identity: Callable[[str], str] | None = None,
        sealed_dependency: SealedDependencyProof | None = None,
    ) -> None:
        _need(os.name == "posix" and os.geteuid() == 0, "ROOT_REQUIRED")
        self.units = component_units(component, units)
        _need((signed_check is not None) != (scope_check is not None)
              and (scope_check is None or (
                  (component == "ENTRY_OBSERVER" and not restart_dependents
                   and (not any(previous_running.values()) or (
                       isinstance(self, FullUnitComponentBindings)
                       and self._observer_dependency and all(previous_running.values())
                   )))
                  or (component == "PRIVATE_RUNTIME" and all(previous_running.values()))
                  or (component == "MARKET_SOURCE" and isinstance(self, FullUnitComponentBindings)
                      and not restart_dependents and all(previous_running.values()))
                  or (component == "GATEWAY" and isinstance(self, FullUnitComponentBindings)
                      and self._gateway_dependency and not restart_dependents
                      and all(previous_running.values()))
              )), "SCOPE_VERIFICATION_OWNER")
        _need(set(previous) == set(self.units), "PRIOR_BINDING_SET")
        _need(set(previous_running) == set(self.units)
              and all(type(v) is bool for v in previous_running.values()), "PRIOR_STATE_SET")
        self._previous_running = dict(previous_running)
        self.restart_dependents = coordinated_restart_units(
            component, self.units, restart_dependents,
        )
        _need(not self.restart_dependents or (
            dependent_identity is not None and all(previous_running.values())
        ), "DEPENDENT_RESTART_PROOF_MISSING")
        self._dependent_identity = dependent_identity
        self._dependent_baseline: dict[str, str] = {}
        _need(sealed_dependency is None or (
            isinstance(sealed_dependency, SealedDependencyProof)
            and not isinstance(self, FullUnitComponentBindings)
        ), "DEPENDENCY_PROOF")
        self._dependency_proof = sealed_dependency
        self.bindings = self._build_bindings(component, commit, previous)
        self._preflight = preflight
        self._loaded_check = loaded_check
        if sealed_dependency is not None:
            proof = sealed_dependency

            def checked(unit: str, candidate: bool) -> None:
                if not candidate:
                    loaded_check(unit, False)
                    return
                before = self._state(unit)
                _need(before["ActiveState"] == "active" and int(before["MainPID"]) > 0,
                      "DEPENDENCY_PROCESS_IDENTITY")
                loaded_check(unit, True)
                proof.verify_process(int(before["MainPID"]))
                _need(self._state(unit) == before, "DEPENDENCY_PROCESS_DRIFT")

            self._loaded_check = checked
        self._signed_check = signed_check
        self._scope_check = scope_check
        self._neighbor_check = neighbor_check

    def _build_bindings(
        self, component: str, commit: str, previous: Mapping[str, bytes | None],
    ) -> tuple[UnitBinding, ...]:
        return tuple(UnitBinding(
            unit, previous[unit], pinned_binding(
                component, unit, commit,
                dependency_digest=(self._dependency_proof.digest
                                   if self._dependency_proof is not None else None),
            )
        ) for unit in self.units)

    @staticmethod
    def _ctl(*args: str) -> str:
        result = subprocess.run(
            [_SYSTEMCTL, *args], capture_output=True, text=True, timeout=30,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
        )
        _need(result.returncode == 0, "SYSTEMD_OPERATION_FAILED")
        return result.stdout

    @staticmethod
    def _path(unit: str) -> Path:
        return _UNIT_ROOT / (unit + ".d") / _BINDING

    @staticmethod
    def _read(path: Path) -> bytes | None:
        if not path.exists() and not path.is_symlink():
            return None
        z = path.lstat()
        _need(stat.S_ISREG(z.st_mode) and z.st_uid == 0 and z.st_nlink == 1
              and z.st_mode & 0o022 == 0 and z.st_size <= 16384
              and path.resolve() == path, "BINDING_FILE_IDENTITY")
        return path.read_bytes()

    def _state(self, unit: str) -> dict[str, str]:
        raw = self._ctl("show", unit, "-p", "Id", "-p", "ActiveState",
                        "-p", "SubState", "-p", "MainPID", "-p", "NRestarts")
        fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        _need(fields.get("Id") == unit and fields.get("MainPID", "").isdigit()
              and fields.get("NRestarts", "").isdigit(), "UNIT_STATE_IDENTITY")
        return fields

    def _verify_stop_scope(self) -> None:
        """Validate the physical stop graph against the reviewed restart scope."""
        owned = set(self.units)
        permitted = owned | set(self.restart_dependents)
        observed_dependents = set()
        for unit in (*self.units, *self.restart_dependents):
            args = ["show", unit, "-p", "Id"]
            for field in _STOP_EDGES:
                args.extend(("-p", field))
            raw = self._ctl(*args)
            fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
            _need(fields.get("Id") == unit and all(k in fields for k in _STOP_EDGES),
                  "STOP_DEPENDENCY_GRAPH_UNVERIFIED")
            for field in _STOP_EDGES:
                for dependent in fields[field].split():
                    _need(_UNIT_NAME.fullmatch(dependent) is not None,
                          "STOP_DEPENDENCY_IDENTITY")
                    if dependent in permitted:
                        if unit in owned and dependent in self.restart_dependents:
                            observed_dependents.add(dependent)
                        continue
                    state = self._state(dependent)
                    _need(state["ActiveState"] == "inactive" and state["MainPID"] == "0",
                          "STOP_DEPENDENCY_OUTSIDE_SCOPE:" + unit + ":" + dependent)
        _need(observed_dependents == set(self.restart_dependents), "DEPENDENT_GRAPH_DRIFT")

    def _check_dependent(self, unit: str, *, capture: bool = False) -> None:
        state = self._state(unit)
        _need(state["ActiveState"] == "active" and state["SubState"] == "running"
              and int(state["MainPID"]) > 0, "DEPENDENT_NOT_RUNNING")
        reader = self._dependent_identity
        _need(reader is not None, "DEPENDENT_RESTART_PROOF_MISSING")
        assert reader is not None
        identity = reader(unit)
        _need(re.fullmatch(r"[0-9a-f]{64}", identity) is not None,
              "DEPENDENT_IDENTITY_UNVERIFIED")
        if capture:
            self._dependent_baseline[unit] = identity
        else:
            _need(self._dependent_baseline.get(unit) == identity, "DEPENDENT_IDENTITY_DRIFT")

    def before(self) -> object:
        self._verify_stop_scope()
        prior = self._preflight()
        if self._dependency_proof is not None:
            self._dependency_proof.verify_artifact()
        for binding in self.bindings:
            _need(self._read(self._path(binding.unit)) == binding.prior, "PRIOR_BINDING_DRIFT")
            state = self._state(binding.unit)
            self._verify_service_state(binding.unit, state, candidate=False, initial=True)
        for unit in self.restart_dependents:
            self._check_dependent(unit, capture=True)
        if self._scope_check is None:
            self.verify_signed()
        else:
            self.verify_scope()
        return prior

    def reconcile(self) -> bool:
        try:
            for binding in self.bindings:
                disk = self._read(self._path(binding.unit))
                if disk not in (binding.prior, binding.candidate):
                    return False
                state = self._state(binding.unit)
                if state["ActiveState"] not in ("active", "inactive", "failed"):
                    return False
                if (state["ActiveState"] == "active") != (int(state["MainPID"]) > 0):
                    return False
                if state["ActiveState"] == "active":
                    self._loaded_check(binding.unit, disk == binding.candidate)
            self._verify_stop_scope()
            for unit in self.restart_dependents:
                if unit not in self._dependent_baseline:
                    return False
                state = self._state(unit)
                if state["ActiveState"] == "active":
                    self._check_dependent(unit)
                elif state["ActiveState"] not in ("inactive", "failed") or state["MainPID"] != "0":
                    return False
            return True
        except Exception:
            return False

    def stop_owned(self) -> None:
        # Re-read the physical dependency graph immediately before any stop.
        # A successful prior PID check alone cannot prove isolation.
        self._verify_stop_scope()
        # Stop the declared dependent first; BindsTo is no longer an implicit
        # side effect. Verify the old code identity before an explicit stop.
        for unit in self.restart_dependents:
            state = self._state(unit)
            _need(unit in self._dependent_baseline, "DEPENDENT_BASELINE_MISSING")
            if state["ActiveState"] == "active":
                self._check_dependent(unit)
            else:
                _need(state["ActiveState"] in ("inactive", "failed") and state["MainPID"] == "0",
                      "DEPENDENT_STOP_OUTCOME_UNKNOWN")
            self._ctl("stop", unit)
        for unit in self.units:
            self._ctl("stop", unit)

    def prove_stopped(self) -> None:
        for unit in (*self.units, *self.restart_dependents):
            state = self._state(unit)
            _need(state["ActiveState"] in ("inactive", "failed")
                  and state["MainPID"] == "0", "UNIT_STOP_UNKNOWN")

    def switch(self, *, to_candidate: bool) -> None:
        self.prove_stopped()
        if to_candidate and self._dependency_proof is not None:
            self._dependency_proof.verify_artifact()
        for binding in self.bindings:
            path = self._path(binding.unit)
            before = self._read(path)
            _need(before in (binding.prior, binding.candidate), "BINDING_OUTCOME_UNKNOWN")
            target = binding.candidate if to_candidate else binding.prior
            if before == target:
                continue
            if not path.parent.exists():
                path.parent.mkdir(mode=0o755)
            z = path.parent.lstat()
            _need(path.parent.resolve() == path.parent and stat.S_ISDIR(z.st_mode)
                  and z.st_uid == 0 and z.st_mode & 0o022 == 0, "BINDING_PARENT_IDENTITY")
            if target is None:
                _need(self._read(path) == before, "BINDING_COMPARE_AND_SWAP")
                path.unlink()
            else:
                fd, name = tempfile.mkstemp(prefix=".component-binding-", dir=path.parent)
                tmp = Path(name)
                try:
                    with os.fdopen(fd, "wb") as file:
                        os.fchmod(file.fileno(), 0o644)
                        file.write(target)
                        file.flush()
                        os.fsync(file.fileno())
                    _need(self._read(path) == before, "BINDING_COMPARE_AND_SWAP")
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            _need(self._read(path) == target, "BINDING_WRITE_READBACK")

    def reload(self) -> None:
        self._ctl("daemon-reload")

    def _expected_running(self, unit: str, *, candidate: bool) -> bool:
        return candidate or self._previous_running[unit]

    def _await_started(self, unit: str, check: Callable[[], None]) -> None:
        # Type=simple start returns after fork, not after exec. Readback must
        # reach the exact executable on the SAME PID, never restart/retry a
        # service or accept a different identity. Outside startup all checks
        # stay strict and immediate.
        state = self._state(unit)
        pid = state["MainPID"]
        _need(pid != "0" and state["ActiveState"] == "active"
              and state["NRestarts"] == "0", "START_PID_UNVERIFIED")
        deadline = time.monotonic() + 15
        while True:
            current = self._state(unit)
            _need(current["MainPID"] == pid and current["ActiveState"] == "active"
                  and current["NRestarts"] == "0", "START_PROCESS_CHANGED")
            try:
                check()
            except (RuntimeError, FileNotFoundError) as exc:
                if not isinstance(exc, FileNotFoundError) and str(exc) not in (
                    "COMPONENT_HOST_PROCESS_CWD", "COMPONENT_HOST_PROCESS_ENTRYPOINT",
                    "COMPONENT_HOST_PROCESS_RELEASE_COMMIT",
                ):
                    raise
                if time.monotonic() >= deadline:
                    raise ComponentTransitionBlocked(
                        "COMPONENT_TRANSITION_START_IDENTITY_TIMEOUT"
                    ) from None
                time.sleep(0.2)
                continue
            final = self._state(unit)
            _need(final["MainPID"] == pid and final["ActiveState"] == "active"
                  and final["NRestarts"] == "0", "START_PROCESS_CHANGED")
            return

    def start_owned(self, *, candidate: bool) -> None:
        if candidate and self._dependency_proof is not None:
            self._dependency_proof.verify_artifact()
        for unit in self.units:
            if self._expected_running(unit, candidate=candidate):
                self._ctl("start", unit)
                self._await_started(unit, lambda unit=unit: self._loaded_check(unit, candidate))
        for unit in self.restart_dependents:
            _need(unit in self._dependent_baseline, "DEPENDENT_BASELINE_MISSING")
            self._ctl("start", unit)
            self._await_started(unit, lambda unit=unit: self._check_dependent(unit))

    def _verify_generation_running(self, unit: str, state: dict[str, str]) -> None:
        """Default remains a single exact, uninterrupted loaded process."""
        _need(state["NRestarts"] == "0", "GENERATION_RUNNING_IDENTITY")
        self._loaded_check(unit, True)

    def _verify_service_state(
        self, unit: str, state: dict[str, str], *, candidate: bool, initial: bool = False,
    ) -> None:
        if self._expected_running(unit, candidate=candidate):
            _need(state["ActiveState"] == "active" and state["SubState"] == "running"
                  and int(state["MainPID"]) > 0
                  and (initial or state["NRestarts"] == "0"), "UNIT_LIVENESS")
            self._loaded_check(unit, candidate)
        else:
            # A reviewed inactive baseline is restored as inactive, not started
            # merely to demonstrate rollback. Its installed identity is checked
            # by the controller's preflight; no loaded PID can exist.
            _need(state["ActiveState"] == "inactive" and state["SubState"] == "dead"
                  and state["MainPID"] == "0", "PRIOR_INACTIVE_STATE_DRIFT")

    def verify(self, *, candidate: bool) -> None:
        for binding in self.bindings:
            _need(self._read(self._path(binding.unit)) ==
                  (binding.candidate if candidate else binding.prior), "LOADED_BINDING_DRIFT")
            self._verify_service_state(
                binding.unit, self._state(binding.unit), candidate=candidate,
            )
        for unit in self.restart_dependents:
            self._check_dependent(unit)

    def verify_signed(self) -> None:
        _need(self._signed_check is not None, "SIGNED_VERIFICATION_REQUIRED")
        assert self._signed_check is not None
        self._signed_check()

    def verify_scope(self) -> None:
        _need(self._scope_check is not None, "SCOPE_VERIFICATION_REQUIRED")
        assert self._scope_check is not None
        self._scope_check()

    def verify_rollback_scope(self) -> None:
        """Default preserves the same owner proof in both directions.

        A stopped prior owner may override this with an independently
        verified historical physical rollback proof, not live readiness.
        """
        self.verify_scope()

    def verify_neighbors(self, prior: object) -> None:
        self._neighbor_check(prior)


class FullUnitComponentBindings(SystemdComponentBindings):
    """One shared actuator for reviewed whole-unit independent successors.

    The adapter supplies exact artifact, dependency, contract and rollback
    admission. Native source requires its own stopped-writer/terminal-epoch
    proof BEFORE switching either way; no downstream signed inventory gate.
    This is not a new privileged entrypoint or a deployment authorization.
    """

    def __init__(
        self, *, component: str, commit: str, prior_commit: str | None,
        old: bytes, new: bytes, previous_running: bool,
        preflight: Callable[[], object], loaded_check: Callable[[str, bool], None],
        signed_check: Callable[[], None] | None, neighbor_check: Callable[[object], None],
        scope_check: Callable[[], None] | None = None,
        stopped_check: Callable[[], None] | None = None,
        dependency_digest: str | None = None,
        before_stop_check: Callable[[], None] | None = None,
        observer_recovery: bool = False,
        sealed_successor: bool = False,
    ) -> None:
        _need(component in _FULL_UNIT_OWNERS, "FULL_UNIT_SCOPE")
        if component == "MARKET_SOURCE":
            _need(prior_commit is not None and previous_running is True
                  and stopped_check is not None and scope_check is not None
                  and signed_check is None, "NATIVE_SOURCE_PROOF_REQUIRED")
        _need(not sealed_successor or (
            component in ("MARKET_SOURCE", "GATEWAY", "ENTRY_OBSERVER") and not observer_recovery
            and prior_commit is not None and prior_commit != commit
            and dependency_digest is not None and previous_running is True
            and stopped_check is not None and scope_check is not None
            and before_stop_check is not None and signed_check is None
        ), "SEALED_FULL_UNIT_PROOF_REQUIRED")
        self._gateway_dependency = component == "GATEWAY" and dependency_digest is not None
        self._observer_dependency = (
            component == "ENTRY_OBSERVER" and dependency_digest is not None and not observer_recovery
        )
        _need(not observer_recovery or (
            component == "ENTRY_OBSERVER" and prior_commit is not None and prior_commit != commit
            and previous_running is False and dependency_digest is not None
            and scope_check is not None and signed_check is None
            and stopped_check is None and before_stop_check is None
        ), "OBSERVER_RECOVERY_SUCCESSOR_PROOF")
        if self._gateway_dependency:
            _need(prior_commit is not None and prior_commit != commit and previous_running is True
                  and stopped_check is not None and scope_check is not None
                  and signed_check is None, "GATEWAY_DEPENDENCY_PROOF_REQUIRED")
        elif self._observer_dependency:
            _need(prior_commit is not None
                  and (prior_commit != commit if sealed_successor else prior_commit == commit)
                  and previous_running is True
                  and stopped_check is not None and scope_check is not None
                  and signed_check is None, "OBSERVER_DEPENDENCY_PROOF_REQUIRED")
        elif component != "MARKET_SOURCE":
            _need(previous_running is False and stopped_check is None, "FULL_UNIT_PRIOR_STATE")
        _need(component != "GATEWAY" or self._gateway_dependency, "GATEWAY_DEPENDENCY_ONLY")
        if sealed_successor:
            assert prior_commit is not None and dependency_digest is not None
            successor_builder = {
                "MARKET_SOURCE": market_source_sealed_successor_binding,
                "GATEWAY": gateway_sealed_successor_binding,
                "ENTRY_OBSERVER": observer_sealed_successor_binding,
            }[component]
            _need(new == successor_builder(old, prior_commit, commit, dependency_digest),
                  "SEALED_FULL_UNIT_DELTA")
        elif self._gateway_dependency:
            assert prior_commit is not None and dependency_digest is not None
            _need(new == gateway_dependency_binding(old, prior_commit, commit, dependency_digest)
                  and before_stop_check is not None, "GATEWAY_DEPENDENCY_UNIT_DELTA")
        elif observer_recovery:
            assert prior_commit is not None and dependency_digest is not None
            _need(new == observer_recovery_successor_binding(old, prior_commit, commit, dependency_digest),
                  "OBSERVER_RECOVERY_UNIT_DELTA")
        elif dependency_digest is not None:
            _need(component in ("MARKET_SOURCE", "ENTRY_OBSERVER") and prior_commit == commit,
                  "NATIVE_DEPENDENCY_SCOPE")
            builder = (observer_dependency_binding if self._observer_dependency
                       else market_source_dependency_binding)
            _need(new == builder(old, commit, dependency_digest),
                  "NATIVE_DEPENDENCY_UNIT_DELTA")
            _need(before_stop_check is not None, "NATIVE_DEPENDENCY_PRESTOP_PROOF")
        else:
            _need(before_stop_check is None, "NATIVE_DEPENDENCY_PRESTOP_SCOPE")
        if dependency_digest is None and prior_commit is not None:
            _need(new == full_unit_successor(component, old, prior_commit, commit),
                  "FULL_UNIT_DELTA")
        # Legacy Observer first adoption still has its reviewed adapter's
        # exact builder. No other component may supply a non-successor unit.
        self._full_unit = _FULL_UNIT_OWNERS[component]
        self._observer_recovery = observer_recovery
        self._observer_sealed_successor = component == "ENTRY_OBSERVER" and sealed_successor
        self._full_candidate = new
        self._stopped_check = stopped_check
        self._before_stop_check = before_stop_check
        super().__init__(
            component=component, units=(self._full_unit,), commit=commit,
            previous={self._full_unit: old}, previous_running={self._full_unit: previous_running},
            preflight=preflight, loaded_check=loaded_check, signed_check=signed_check,
            neighbor_check=neighbor_check, scope_check=scope_check,
        )

    def _build_bindings(
        self, component: str, commit: str, previous: Mapping[str, bytes | None],
    ) -> tuple[UnitBinding, ...]:
        return (UnitBinding(self._full_unit, previous[self._full_unit], self._full_candidate),)

    def _path(self, unit: str) -> Path:
        _need(unit == self._full_unit, "FULL_UNIT_SCOPE")
        return _UNIT_ROOT / unit

    def _verify_observer_recovery_manager(self) -> None:
        if not (self._observer_recovery or self._observer_sealed_successor):
            return
        binding = self.bindings[0]
        disk = self._read(self._path(binding.unit))
        _need(disk is not None and disk in (binding.prior, binding.candidate),
              "OBSERVER_RECOVERY_MANAGER_DISK")
        assert disk is not None
        keys = (
            "Id", "LoadState", "FragmentPath", "DropInPaths", "NeedDaemonReload",
            "WorkingDirectory", "ExecStart", "Restart", "RestartPreventExitStatus",
            "RestartUSec", "StartLimitIntervalUSec", "StartLimitBurst",
        )
        args = ["show", binding.unit]
        for key in keys:
            args.extend(("-p", key))
        fields = dict(line.split("=", 1) for line in self._ctl(*args).splitlines()
                      if "=" in line)
        _need(set(fields) == set(keys) and fields["Id"] == binding.unit
              and fields["LoadState"] == "loaded"
              and fields["FragmentPath"] == str(self._path(binding.unit))
              and observer_recovery_manager_matches(fields, disk),
              "OBSERVER_RECOVERY_MANAGER_POLICY")
        _need(self._read(self._path(binding.unit)) == disk, "OBSERVER_RECOVERY_MANAGER_DRIFT")

    def before(self) -> object:
        self._verify_observer_recovery_manager()
        return super().before()

    def reload(self) -> None:
        super().reload()
        self._verify_observer_recovery_manager()

    def verify(self, *, candidate: bool) -> None:
        self._verify_observer_recovery_manager()
        super().verify(candidate=candidate)

    def stop_owned(self) -> None:
        # The same hook applies to forward cutover and rollback. The adapter
        # must persist the exact active epoch before a stop may be issued.
        if self._before_stop_check is not None:
            self._verify_stop_scope()
            self._before_stop_check()
        super().stop_owned()

    def prove_stopped(self) -> None:
        super().prove_stopped()
        if self._stopped_check is not None:
            self._stopped_check()

    def start_owned(self, *, candidate: bool) -> None:
        self._verify_observer_recovery_manager()
        if self._stopped_check is not None:
            self.prove_stopped()
        super().start_owned(candidate=candidate)


@dataclass(frozen=True)
class GenerationReadback:
    """Exact physical selection; a loaded process is separate evidence."""

    disk: str
    manager: str
    reload_required: bool
    running: bool
    failed: bool = False


def _full_unit_manager_matches(fields: Mapping[str, str], raw: bytes) -> bool:
    lines = raw.decode("utf-8").splitlines()
    roots = [line.removeprefix("WorkingDirectory=") for line in lines
             if line.startswith("WorkingDirectory=")]
    commands = [line.removeprefix("ExecStart=") for line in lines
                if line.startswith("ExecStart=")]
    if len(roots) != 1 or len(commands) != 1 or not commands[0].startswith("/"):
        return False
    cmd = commands[0]
    executable = cmd.split(" ", 1)[0]
    prefix = ("{ path=" + executable + " ; argv[]=" + cmd + " ; ignore_errors=no ; ")
    return fields.get("WorkingDirectory") == roots[0] and (
        fields.get("ExecStart", "").startswith(prefix)
        and fields["ExecStart"].endswith(" }")
    )


def read_component_generation(
    io: FullUnitComponentBindings, *, boot_state: str,
) -> GenerationReadback:
    """Read both disk and manager, not just a commit marker or package.

    The initial migration is for a stopped whole-unit owner only. Existing
    enabled/disabled policy is preserved; an exact candidate already loaded
    by the service manager is observed, never started again. The enclosing
    Release Controller must hold its lock and attest the immutable closure.
    """
    _need(isinstance(io, FullUnitComponentBindings) and not io.restart_dependents
          and not any(io._previous_running.values()) and len(io.bindings) == 1,
          "GENERATION_STOPPED_OWNER_SCOPE")
    binding = io.bindings[0]
    assert binding.prior is not None
    io._verify_stop_scope()
    disk = io._read(io._path(binding.unit))
    _need(disk in (binding.prior, binding.candidate), "GENERATION_BINDING_UNKNOWN")
    disk_name = "CANDIDATE" if disk == binding.candidate else "PRIOR"
    props = (
        "Id", "LoadState", "ActiveState", "SubState", "MainPID", "NRestarts",
        "WorkingDirectory", "ExecStart", "FragmentPath", "DropInPaths",
        "NeedDaemonReload", "UnitFileState", "Job",
    )
    args = ["show", binding.unit]
    for prop in props:
        args.extend(("-p", prop))
    fields = dict(line.split("=", 1) for line in io._ctl(*args).splitlines() if "=" in line)
    _need(set(fields) == set(props) and fields["Id"] == binding.unit
          and fields["LoadState"] == "loaded"
          and fields["FragmentPath"] == str(io._path(binding.unit))
          and not fields["DropInPaths"]
          and boot_state in {"enabled", "enabled-runtime", "disabled", "static", "indirect"}
          and fields["UnitFileState"] == boot_state
          and fields["NeedDaemonReload"] in {"yes", "no"}
          and fields["Job"] in {"", "0"}
          and fields["MainPID"].isdigit() and fields["NRestarts"].isdigit(),
          "GENERATION_MANAGER_SCOPE")
    matches = [name for name, raw in (
        ("PRIOR", binding.prior), ("CANDIDATE", binding.candidate),
    ) if _full_unit_manager_matches(fields, raw)]
    _need(len(matches) == 1, "GENERATION_MANAGER_UNKNOWN")
    manager = matches[0]
    reload_required = fields["NeedDaemonReload"] == "yes"
    _need(disk_name == manager or reload_required, "GENERATION_MANAGER_DRIFT")
    running = fields["ActiveState"] == "active"
    if running:
        _need(fields["SubState"] == "running" and int(fields["MainPID"]) > 0
              and disk_name == manager == "CANDIDATE" and not reload_required,
              "GENERATION_RUNNING_IDENTITY")
        io._verify_generation_running(binding.unit, fields)
        _need(io._state(binding.unit)["MainPID"] == fields["MainPID"],
              "GENERATION_PROCESS_CHANGED")
    else:
        _need(fields["MainPID"] == "0" and (
            (fields["ActiveState"], fields["SubState"]) in
            {("inactive", "dead"), ("failed", "failed")}
        ), "GENERATION_STOPPED_STATE_UNKNOWN")
    _need(io._read(io._path(binding.unit)) == disk, "GENERATION_BINDING_DRIFT")
    return GenerationReadback(disk_name, manager, reload_required, running,
                              fields["ActiveState"] == "failed")


def _generation_record(record: Callable[[str], None], phase: str) -> None:
    try:
        record(phase)
    except Exception:
        raise ComponentTransitionBlocked("COMPONENT_TRANSITION_GENERATION_JOURNAL_UNVERIFIED") from None


def _selected_generation(state: GenerationReadback) -> bool:
    return state.disk == state.manager == "CANDIDATE" and not state.reload_required


def select_component_generation(
    io: FullUnitComponentBindings, *, boot_state: str, record: Callable[[str], None],
    intent_exists: bool, selected_committed: bool,
    verify_failed_prior: Callable[[], None] | None = None,
    prior_stop_intent_exists: bool = False, prior_reset_intent_exists: bool = False,
) -> GenerationReadback:
    """Select immutable software without attempting functional activation.

    The adapter's preflight must verify the exact artifact, immutable prior
    rollback and durable request/intent; the flags are parsed from that
    ledger, not caller authorization. On interruption reconcile the actual
    unit before any further side effect. No readiness or signed call here.
    """
    _need(not selected_committed or intent_exists, "GENERATION_INTENT_MISSING")
    _need(not prior_stop_intent_exists or intent_exists, "GENERATION_PRIOR_STOP_INTENT_MISSING")
    _need(not prior_reset_intent_exists or prior_stop_intent_exists,
          "GENERATION_PRIOR_RESET_INTENT_MISSING")
    prior = io._preflight()
    io.verify_neighbors(prior)
    state = read_component_generation(io, boot_state=boot_state)
    if selected_committed:
        _need(_selected_generation(state), "GENERATION_COMMITTED_DRIFT")
        return state
    failed_prior = state == GenerationReadback("PRIOR", "PRIOR", False, False, True)
    if not intent_exists:
        _need(state == GenerationReadback("PRIOR", "PRIOR", False, False)
              or (failed_prior and verify_failed_prior is not None), "GENERATION_INTENT_REQUIRED")
        _generation_record(record, "GENERATION_SELECTION_INTENT")
    if failed_prior:
        _need(verify_failed_prior is not None, "GENERATION_FAILED_PRIOR_UNVERIFIED")
        assert verify_failed_prior is not None
        verify_failed_prior()
        _need(read_component_generation(io, boot_state=boot_state) == state,
              "GENERATION_FAILED_PRIOR_DRIFT")
        # systemctl stop on an already failed service can return success
        # while leaving ActiveState=failed. Never replay a recorded stop.
        if not prior_stop_intent_exists:
            _generation_record(record, "GENERATION_FAILED_PRIOR_STOP_INTENT")
            io.stop_owned()
        io.prove_stopped()
        state = read_component_generation(io, boot_state=boot_state)
        if state == GenerationReadback("PRIOR", "PRIOR", False, False, True):
            _need(not prior_reset_intent_exists, "GENERATION_PRIOR_RESET_OUTCOME_UNKNOWN")
            verify_failed_prior()
            _need(read_component_generation(io, boot_state=boot_state) == state,
                  "GENERATION_FAILED_PRIOR_DRIFT")
            io.verify_neighbors(prior)
            _generation_record(record, "GENERATION_FAILED_PRIOR_RESET_INTENT")
            # Single proven stopped unit only; preserve its exit evidence in
            # the immutable admission, and do not restart the failed binary.
            io._ctl("reset-failed", io.bindings[0].unit)
            io.prove_stopped()
            state = read_component_generation(io, boot_state=boot_state)
            _need(state == GenerationReadback("PRIOR", "PRIOR", False, False),
                  "GENERATION_PRIOR_RESET_OUTCOME_UNKNOWN")
    if state.disk == "PRIOR":
        _need(state == GenerationReadback("PRIOR", "PRIOR", False, False),
              "GENERATION_PRIOR_OUTCOME_UNKNOWN")
        _generation_record(record, "GENERATION_BINDING_INTENT")
        io.switch(to_candidate=True)
        state = read_component_generation(io, boot_state=boot_state)
        _need(state.disk == "CANDIDATE", "GENERATION_SWITCH_UNVERIFIED")
    if state.reload_required:
        _need(not state.running, "GENERATION_RELOAD_RUNNING")
        _generation_record(record, "GENERATION_RELOAD_INTENT")
        io.reload()
        state = read_component_generation(io, boot_state=boot_state)
    _need(_selected_generation(state), "GENERATION_SELECTION_UNVERIFIED")
    io.verify_neighbors(prior)
    _generation_record(record, "GENERATION_SELECTED")
    return state


def activate_component_generation(
    io: FullUnitComponentBindings, *, boot_state: str, record: Callable[[str], None],
    admit: Callable[[], str | None], start_intent_exists: bool,
    failed_start_reconciled: bool = False,
) -> str:
    """Resume an already selected generation, not the old deployment.

    The consumer adapter owns admission and behavior acceptance. A typed
    operational deferral is not a rollback of installed software. An unknown
    previous start cannot be repeated until the adapter reconciles its outcome.
    No financial or DB mutation is performed by this mechanical phase.
    """
    prior = io._preflight()
    io.verify_neighbors(prior)
    state = read_component_generation(io, boot_state=boot_state)
    _need(_selected_generation(state), "GENERATION_NOT_SELECTED")
    if not state.running:
        _need(not start_intent_exists and (not state.failed or failed_start_reconciled),
              "GENERATION_START_OUTCOME_UNKNOWN")
        reason = admit()
        # The existing service manager may have started the enabled unit
        # during admission. Re-read before recording either deferral or start.
        state = read_component_generation(io, boot_state=boot_state)
        _need(_selected_generation(state) and (not state.failed or failed_start_reconciled),
              "GENERATION_SELECTION_OR_START_OUTCOME_UNKNOWN")
        if not state.running and reason is not None:
            _need(re.fullmatch(r"[A-Z][A-Z0-9_]{2,139}", reason) is not None,
                  "GENERATION_DEFERRAL_REASON")
            _generation_record(record, "GENERATION_ACTIVATION_DEFERRED:" + reason)
            return "COMPONENT_GENERATION_SELECTED_ACTIVATION_DEFERRED"
        if not state.running:
            _generation_record(record, "GENERATION_START_INTENT")
            io.start_owned(candidate=True)
            state = read_component_generation(io, boot_state=boot_state)
    _need(_selected_generation(state) and state.running, "GENERATION_LOADED_UNVERIFIED")
    io.verify(candidate=True)
    io.verify_neighbors(prior)
    _generation_record(record, "GENERATION_LOADED")
    return "COMPONENT_GENERATION_LOADED"


@dataclass(frozen=True)
class GenerationProgress:
    intent_exists: bool = False
    selected_committed: bool = False
    start_intent_exists: bool = False
    loaded_observed: bool = False
    accepted: bool = False
    rollback_started: bool = False
    rolled_back: bool = False
    failed_start_reconciled: bool = False
    prior_stop_intent_exists: bool = False
    prior_reset_intent_exists: bool = False


_GENERATION_ROLLBACK_PHASES = (
    "GENERATION_ROLLBACK_STOP_INTENT", "GENERATION_ROLLBACK_BINDING_INTENT",
    "GENERATION_ROLLBACK_RELOAD_INTENT", "GENERATION_ROLLBACK_START_INTENT",
    "GENERATION_ROLLBACK_IDENTITY_VERIFIED", "GENERATION_ROLLBACK_SCOPE_VERIFIED",
    "GENERATION_ROLLBACK_VERIFIED",
)


def generation_progress(phases: list[str]) -> GenerationProgress:
    """Parse the current intent ledger; flags never come from an operator CLI.

    A recorded intent is not proof of completion. Repeated binding/reload
    intents are allowed only after independent physical reconciliation by
    the actuator. An attempted start is never silently cleared.
    """
    if not phases:
        return GenerationProgress()
    _need(phases[0] == "GENERATION_SELECTION_INTENT", "GENERATION_JOURNAL_INTENT")
    selected = started = loaded = accepted = binding_intent = False
    rollback_started = rolled_back = failed_start_reconciled = False
    prior_stop_intent = prior_reset_intent = False
    rollback_phases = _GENERATION_ROLLBACK_PHASES
    rollback_offset = 0
    for phase in phases[1:]:
        _need(not accepted and not rolled_back, "GENERATION_JOURNAL_AFTER_TERMINAL")
        if rollback_started:
            _need(phase == rollback_phases[rollback_offset], "GENERATION_JOURNAL_ROLLBACK_ORDER")
            rollback_offset += 1
            rolled_back = rollback_offset == len(rollback_phases)
            continue
        if re.fullmatch(r"GENERATION_ROLLBACK_CAUSE:[A-Z][A-Z0-9_]{2,159}", phase):
            _need(selected, "GENERATION_JOURNAL_ROLLBACK_ORDER")
            rollback_started = True
            continue
        if phase == "GENERATION_FAILED_PRIOR_STOP_INTENT":
            _need(not selected and not binding_intent and not prior_stop_intent,
                  "GENERATION_JOURNAL_PRIOR_STOP_ORDER")
            prior_stop_intent = True
        elif phase == "GENERATION_FAILED_PRIOR_RESET_INTENT":
            _need(prior_stop_intent and not prior_reset_intent
                  and not selected and not binding_intent, "GENERATION_JOURNAL_PRIOR_RESET_ORDER")
            prior_reset_intent = True
        elif phase == "GENERATION_BINDING_INTENT":
            _need(not selected, "GENERATION_JOURNAL_BINDING_ORDER")
            binding_intent = True
        elif phase == "GENERATION_RELOAD_INTENT":
            _need(binding_intent and not selected, "GENERATION_JOURNAL_RELOAD_ORDER")
        elif phase == "GENERATION_SELECTED":
            _need(binding_intent and not selected, "GENERATION_JOURNAL_SELECTION_ORDER")
            selected = True
        elif phase == "GENERATION_EPOCH_REPINNED":
            _need(selected and not started and not loaded, "GENERATION_JOURNAL_REPIN_ORDER")
        elif re.fullmatch(r"GENERATION_ACTIVATION_DEFERRED:[A-Z][A-Z0-9_]{2,139}", phase):
            _need(selected and not started and not loaded, "GENERATION_JOURNAL_DEFERRAL_ORDER")
        elif phase == "GENERATION_START_INTENT":
            _need(selected and not started and not loaded, "GENERATION_JOURNAL_START_ORDER")
            started = True
            failed_start_reconciled = False
        elif re.fullmatch(r"GENERATION_START_RECONCILED:[A-Z][A-Z0-9_]{2,159}", phase):
            _need(selected and (started or loaded), "GENERATION_JOURNAL_RECONCILE_ORDER")
            started = loaded = False
            failed_start_reconciled = True
        elif phase == "GENERATION_LOADED":
            # Existing enabled-unit boot can load the candidate without an
            # explicit controller start. The actuator still verifies its PID.
            _need(selected, "GENERATION_JOURNAL_LOADED_ORDER")
            loaded = True
            failed_start_reconciled = False
        elif phase == "GENERATION_RECOVERY_VERIFIED":
            _need(selected and loaded, "GENERATION_JOURNAL_RECOVERY_ORDER")
        elif phase in {"GENERATION_STARTUP_SAMPLE", "GENERATION_STABILITY_SAMPLE"}:
            _need(loaded, "GENERATION_JOURNAL_SAMPLE_ORDER")
        elif re.fullmatch(r"GENERATION_BEHAVIOR_DEFERRED:[A-Z][A-Z0-9_]{2,159}", phase):
            _need(selected and (started or loaded), "GENERATION_JOURNAL_BEHAVIOR_ORDER")
        elif phase == "GENERATION_RUNTIME_ACCEPTED":
            _need(loaded, "GENERATION_JOURNAL_ACCEPTANCE_ORDER")
            accepted = True
        else:
            raise ComponentTransitionBlocked("COMPONENT_TRANSITION_GENERATION_JOURNAL_PHASE")
    return GenerationProgress(True, selected, started, loaded, accepted,
                              rollback_started, rolled_back, failed_start_reconciled,
                              prior_stop_intent, prior_reset_intent)


def _continue_generation_rollback(
    io: FullUnitComponentBindings, *, boot_state: str, record: Callable[[str], None],
    completed: int, prior: object,
) -> None:
    """Reconcile each durable rollback intent against the stopped-owner binding.

    The prior generation was intentionally inactive. No start or readiness
    command is appropriate for it. An already applied command is not replayed;
    an unexpected physical state or pending systemd job blocks all mutations.
    """
    _need(0 <= completed <= len(_GENERATION_ROLLBACK_PHASES),
          "GENERATION_ROLLBACK_PHASE_COUNT")
    _need(io.reconcile(), "GENERATION_ROLLBACK_OUTCOME_UNKNOWN")
    io.verify_neighbors(prior)

    def readback() -> GenerationReadback:
        return read_component_generation(io, boot_state=boot_state)

    def intent(index: int) -> None:
        if completed <= index:
            _generation_record(record, _GENERATION_ROLLBACK_PHASES[index])

    state = readback()
    if completed <= 1:
        _need(_selected_generation(state), "GENERATION_ROLLBACK_STOP_DRIFT")
        intent(0)
        if state.running or state.failed:
            io.stop_owned()
        io.prove_stopped()
        state = readback()
        _need(state == GenerationReadback("CANDIDATE", "CANDIDATE", False, False),
              "GENERATION_ROLLBACK_STOP_UNVERIFIED")
    else:
        _need(not state.running and not state.failed, "GENERATION_ROLLBACK_STOP_DRIFT")
        io.prove_stopped()

    if completed <= 2:
        if completed < 2 or state.disk == "CANDIDATE":
            _need(state == GenerationReadback("CANDIDATE", "CANDIDATE", False, False),
                  "GENERATION_ROLLBACK_BINDING_DRIFT")
        intent(1)
        if state.disk == "CANDIDATE":
            io.switch(to_candidate=False)
        state = readback()
    _need(state.disk == "PRIOR" and not state.running and not state.failed,
          "GENERATION_ROLLBACK_BINDING_UNVERIFIED")

    if completed <= 3:
        intent(2)
        if state.reload_required:
            io.reload()
        state = readback()
    _need(state == GenerationReadback("PRIOR", "PRIOR", False, False),
          "GENERATION_ROLLBACK_IDENTITY")
    # The historical phase is retained for journal compatibility. The prior
    # was stopped; the expected start action is a no-op, not systemctl start.
    intent(3)
    io.verify(candidate=False)
    intent(4)
    io.verify_rollback_scope()
    intent(5)
    io.verify_neighbors(prior)
    _need(readback() == state, "GENERATION_ROLLBACK_FINAL_DRIFT")
    intent(6)


def resume_component_generation_rollback(
    io: FullUnitComponentBindings, *, boot_state: str, record: Callable[[str], None],
    phases: list[str],
) -> None:
    """Resume only the exact recorded rollback, never a new failed request."""
    progress = generation_progress(phases)
    _need(progress.rollback_started, "GENERATION_ROLLBACK_INTENT_REQUIRED")
    cause_index = next(i for i, phase in enumerate(phases)
                       if phase.startswith("GENERATION_ROLLBACK_CAUSE:"))
    prior = io._preflight()
    _continue_generation_rollback(
        io, boot_state=boot_state, record=record,
        completed=len(phases) - cause_index - 1, prior=prior,
    )


def rollback_component_generation(
    io: FullUnitComponentBindings, *, boot_state: str, record: Callable[[str], None],
    cause: str,
) -> None:
    """Contain a proven failure and persist each recoverable rollback intent."""
    _need(re.fullmatch(r"[A-Z][A-Z0-9_]{2,159}", cause) is not None,
          "GENERATION_ROLLBACK_REASON")
    prior = io._preflight()
    io.verify_neighbors(prior)
    state = read_component_generation(io, boot_state=boot_state)
    _need(_selected_generation(state) and io.reconcile(),
          "GENERATION_ROLLBACK_OUTCOME_UNKNOWN")
    _generation_record(record, "GENERATION_ROLLBACK_CAUSE:" + cause)
    _continue_generation_rollback(
        io, boot_state=boot_state, record=record, completed=0, prior=prior,
    )

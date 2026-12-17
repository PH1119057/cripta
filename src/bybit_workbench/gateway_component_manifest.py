"""Root-sealed, independently loaded Gateway component; no privileged actions."""
from __future__ import annotations

import json
import shlex
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from bybit_workbench.component_identity_planner import (
    SHA,
    canonical,
    digest,
    git_blob,
    git_read,
    read_root_file,
    require,
)
from bybit_workbench.gateway_delta_865 import observe_delta
from bybit_workbench.gateway_dependency_binding import (
    DEPLOY_SCHEMA,
    PYTHON,
    RETAINED_DEPLOY,
    bundle_path,
    dashboard_command,
    dependency_records,
    loader_argv,
    operator_command,
    pythonpath,
    unit_bytes,
    verify_interpreter,
    verify_loaded,
)
from bybit_workbench.gateway_live_components import (
    GLOBAL,
    RELEASE_STATE,
    check_loaded,
    directory,
    gid,
    tree_digest,
)

RELEASES = Path("/srv/cripta/components/gateway/releases")
MANIFEST = "GATEWAY_COMPONENT_MANIFEST.json"
DEPLOY = RELEASE_STATE / "GATEWAY_COMPONENT_DEPLOY.json"
DASHBOARD_REL = "operations/dashboard/app.py"
OPERATOR_REL = "operations/implementation/control_p90l90_real_v3_prearm.py"
OPERATOR = Path("/usr/local/libexec/cripta-gateway-prearm")


DEPLOY_KEYS = frozenset({
    "schema", "component_commit", "loaded_path", "manifest_sha256", "operator_sha256",
    "dashboard_unit_sha256", "prearm_unit_sha256", "backup", "global_cohort",
    "effective_units", "compatibility_receipt", "safety_preflight", "release_env_sha256",
    "deployed_at",
    "seal_sha256",
})
UNIT_FIELDS = (
    "ExecStart", "User", "Group", "WorkingDirectory", "ProtectSystem", "NoNewPrivileges",
    "ProtectHome", "NeedDaemonReload", "DropInPaths", "ReadOnlyPaths", "ReadWritePaths",
    "Environment", "EnvironmentFiles", "PrivateTmp", "Restart", "RestartUSec",
    "Type", "FragmentPath", "SupplementaryGroups",
)


PREARM_INSTANCES = frozenset({
    "cripta-gateway-prearm@check.service", "cripta-gateway-prearm@evidence.service",
})


def _effective_properties(unit: str) -> dict[str, str]:
    raw = subprocess.check_output(["systemctl", "show", "--no-pager",
        *["--property=" + field for field in UNIT_FIELDS], unit], text=True, timeout=5)
    props = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    if unit in PREARM_INSTANCES:
        # systemctl show omits an empty EnvironmentFiles array, even with --all.
        # Require positive typed evidence from the same live systemd manager.
        # LoadUnit only resolves unit metadata; it does not start the unit.
        obj = shlex.split(subprocess.check_output([
            "busctl", "--system", "call", "org.freedesktop.systemd1",
            "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
            "LoadUnit", "s", unit], text=True, timeout=5))
        escaped = "".join(ch if ch.isascii() and ch.isalnum() else f"_{ord(ch):02x}"
                          for ch in unit)
        expected_path = "/org/freedesktop/systemd1/unit/" + escaped
        require(obj == ["o", expected_path], "GATEWAY_UNIT_DBUS_IDENTITY:" + unit)
        env_files = subprocess.check_output([
            "busctl", "--system", "get-property", "org.freedesktop.systemd1", expected_path,
            "org.freedesktop.systemd1.Service", "EnvironmentFiles"], text=True, timeout=5)
        require(env_files.strip() == "a(sb) 0", "GATEWAY_UNIT_ENVIRONMENT_FILES:" + unit)
        # Only this specific absent property is normalized from its typed readback.
        props.setdefault("EnvironmentFiles", "")
    require(set(props) == set(UNIT_FIELDS), "GATEWAY_UNIT_FIELDS:" + unit)
    return props


def effective_units(root: Path, dependency: Path | None = None) -> dict[str, dict[str, Any]]:
    """Normalize only volatile ExecStart execution metadata, not arguments or sandbox."""
    result: dict[str, dict[str, Any]] = {}
    common = {"User": "cripta", "Group": "cripta", "WorkingDirectory": str(root),
              "ProtectSystem": "strict", "NoNewPrivileges": "yes", "ProtectHome": "yes",
              "NeedDaemonReload": "no", "DropInPaths": "", "PrivateTmp": "yes"}
    env = {"PYTHONPATH": str(root / "src") + ":" + str(root),
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}
    dashboard_env = {**env, "PYTHONPATH": pythonpath(root, dependency), "PYTHONUNBUFFERED": "1",
                     "CRIPTA_TRADING_ACCOUNT_ID": "ta-2122c81ecff14f3b85b102db605212f7",
                     "CRIPTA_DATA_ROOT": "/data/cripta", "CRIPTA_APP_ROOT": "/srv/cripta",
                     "CRIPTA_UNIVERSAL_ENTRY_SOURCE": str(root / "src")}
    for unit, args in (
        ("cripta-dashboard.service", dashboard_command(root, dependency)),
        ("cripta-gateway-prearm@check.service", operator_command(root, dependency, "check")),
        ("cripta-gateway-prearm@evidence.service", operator_command(root, dependency, "evidence")),
    ):
        dashboard = unit == "cripta-dashboard.service"
        props = _effective_properties(unit)
        expected = {**common, "Type": "simple" if dashboard else "oneshot",
                    "Restart": "on-failure" if dashboard else "no",
                    "RestartUSec": "3s" if dashboard else "100ms",
                    "FragmentPath": "/etc/systemd/system/" + (
                        "cripta-dashboard.service" if dashboard
                        else "cripta-gateway-prearm@.service"),
                    "EnvironmentFiles": "/etc/cripta/release.env (ignore_errors=yes)"
                    if dashboard else "",
                    "SupplementaryGroups": "systemd-journal" if dashboard else "",
                    "ReadOnlyPaths": "/data/cripta /srv/cripta" if dashboard else "",
                    "ReadWritePaths": ("/srv/cripta-share/reports /srv/cripta-share/.archive_jobs "
                                       "/var/lib/cripta/archive_jobs") if dashboard else ""}
        require(all(props[k] == v for k, v in expected.items()), "GATEWAY_UNIT_SANDBOX:" + unit)
        expected_env = dashboard_env if dashboard else env
        actual_env = shlex.split(props["Environment"])
        require(len(actual_env) == len(expected_env) and
                dict(item.split("=", 1) for item in actual_env) == expected_env,
                "GATEWAY_UNIT_ENVIRONMENT:" + unit)
        command = props["ExecStart"]
        prefix = "{ path=" + args[0] + " ; argv[]=" + " ".join(args) + " ; ignore_errors=no ;"
        require(command.startswith(prefix) and command.count("argv[]=") == 1,
                "GATEWAY_UNIT_COMMAND:" + unit)
        result[unit] = {**expected, "Environment": expected_env, "ExecStart": args}
    return result


def _validate_deploy_history(row: dict[str, Any], root: Path, manifest_hash: str) -> None:
    require(set(row) == DEPLOY_KEYS and row.get("schema") == "CRIPTA_GATEWAY_DEPLOY_V2"
            and row.get("component_commit") == root.name
            and row.get("global_cohort") == GLOBAL
            and row.get("manifest_sha256") == manifest_hash
            and row.get("loaded_path") == str(root), "GATEWAY_DEPLOY_IDENTITY")
    for key, template in (
        ("dashboard_unit_sha256", "cripta-gateway-dashboard.service.in"),
        ("prearm_unit_sha256", "cripta-gateway-prearm@.service.in"),
    ):
        raw = (root / "operations/systemd" / template).read_text().replace(
            "@GATEWAY_ROOT@", str(root)).encode()
        require(digest(raw) == row.get(key), "GATEWAY_UNIT_HASH:" + key)
    require(row.get("release_env_sha256") == digest(read_root_file(
        Path("/etc/cripta/release.env"), gid=gid(), mode=0o640)), "GATEWAY_RELEASE_ENV_DRIFT")
    from bybit_workbench.gateway_release_probe import validate_receipt, validate_safety_snapshot

    validate_safety_snapshot(row["safety_preflight"], historical=True)
    validate_receipt(row["compatibility_receipt"], root=root, historical=True)
    started = datetime.fromisoformat(row["safety_preflight"]["checked_at"])
    checked = datetime.fromisoformat(row["compatibility_receipt"]["checked_at"])
    deployed = datetime.fromisoformat(row["deployed_at"])
    require(started <= checked <= deployed and 0 <= (deployed - checked).total_seconds() <= 30,
            "GATEWAY_DEPLOY_RECEIPT_CHRONOLOGY")


def validate_deploy(row: dict[str, Any], root: Path, manifest_hash: str,
                    manifest: dict[str, Any] | None = None) -> None:
    if manifest is None or "dependency_digest" not in manifest:
        _validate_deploy_history(row, root, manifest_hash)
        require(row.get("effective_units") == effective_units(root),
                "GATEWAY_EFFECTIVE_UNIT_DRIFT")
        return
    require(set(row) == {"schema", "component_commit", "loaded_path", "manifest_sha256",
                         "global_cohort", "operator_sha256", "dashboard_unit_sha256",
                         "prearm_unit_sha256", "dependency_digest", "retained_deploy_sha256",
                         "seal_sha256"} and row["schema"] == DEPLOY_SCHEMA
            and row["component_commit"] == root.name and row["loaded_path"] == str(root)
            and row["manifest_sha256"] == manifest_hash and row["global_cohort"] == GLOBAL
            and row["dependency_digest"] == manifest["dependency_digest"]
            and row["retained_deploy_sha256"] == manifest["retained_deploy_sha256"],
            "GATEWAY_DEPENDENCY_DEPLOY_IDENTITY")
    prior = RELEASES / manifest["prior_component_commit"]
    prior_raw = read_root_file(root / RETAINED_DEPLOY, gid=gid(), mode=0o440)
    require(digest(prior_raw) == row["retained_deploy_sha256"],
            "GATEWAY_RETAINED_DEPLOY_DIGEST")
    prior_manifest = read_root_file(prior / MANIFEST, gid=gid(), mode=0o440)
    require(digest(prior_manifest) == manifest["retained_manifest_sha256"],
            "GATEWAY_RETAINED_MANIFEST_DIGEST")
    _validate_deploy_history(checked_seal(prior_raw), prior, digest(prior_manifest))
    dependency = bundle_path(row["dependency_digest"])
    for key, template, dashboard in (
        ("dashboard_unit_sha256", "cripta-gateway-dashboard.service.in", True),
        ("prearm_unit_sha256", "cripta-gateway-prearm@.service.in", False),
    ):
        raw = unit_bytes((root / "operations/systemd" / template).read_bytes(),
                         root, dependency, dashboard=dashboard)
        require(digest(raw) == row[key], "GATEWAY_DEPENDENCY_UNIT_HASH:" + key)
    effective_units(root, dependency)


def checked_seal(raw: bytes) -> dict[str, Any]:
    row = json.loads(raw)
    require(isinstance(row, dict), "GATEWAY_SEAL_FORMAT")
    require(row.get("seal_sha256") == digest(canonical(
        {k: v for k, v in row.items() if k != "seal_sha256"})), "GATEWAY_SEAL_DIGEST")
    return dict(row)


def verify_manifest(root: Path, source: Path) -> tuple[dict[str, Any], str]:
    directory(root, 0o550)
    require(root.parent == RELEASES and SHA.fullmatch(root.name) is not None,
            "GATEWAY_RELEASE_PATH")
    raw = read_root_file(root / MANIFEST, gid=gid(), mode=0o440)
    row = checked_seal(raw)
    require(row.get("schema") == "CRIPTA_GATEWAY_COMPONENT_V1"
            and row.get("source_commit") == root.name
            and row.get("global_cohort") == GLOBAL, "GATEWAY_MANIFEST_IDENTITY")
    require(git_read(source, "rev-parse", root.name + "^{tree}").decode().strip()
            == row.get("source_tree"), "GATEWAY_SOURCE_TREE")
    tree, count = tree_digest(root, skip=MANIFEST)
    require(tree == row.get("tree_sha256") and count == row.get("tree_entries"),
            "GATEWAY_TREE_DRIFT")
    files = row.get("source_files")
    require(isinstance(files, dict) and DASHBOARD_REL in files and OPERATOR_REL in files,
            "GATEWAY_SOURCE_FILES")
    assert isinstance(files, dict)
    listing = git_read(source, "ls-tree", "-r", "-z", root.name)
    blobs = {}
    for item in listing.split(b"\0"):
        if item:
            meta, name = item.split(b"\t", 1)
            mode, kind, blob = meta.decode().split()
            if kind == "blob" and mode in ("100644", "100755"):
                blobs[name.decode()] = blob
    for name, expected in files.items():
        payload = (root / name).read_bytes()
        require(digest(payload) == expected and git_blob(payload) == blobs.get(name),
                "GATEWAY_SOURCE_BLOB:" + name)
    if "dependency_digest" not in row:
        require("include-system-site-packages = false" in (root / ".venv/pyvenv.cfg").read_text(),
                "GATEWAY_VENV_NOT_ISOLATED")
        require(digest(Path("/usr/bin/python3").resolve().read_bytes()) ==
                row.get("python_sha256"), "GATEWAY_PYTHON_ABI")
    else:
        dependency, records = dependency_records(row["dependency_digest"])
        require(set(row) == {"schema", "source_commit", "source_tree", "global_cohort",
                             "source_files", "tree_sha256", "tree_entries", "dependency_origin",
                             "dependency_fingerprint", "python_sha256", "seal_sha256",
                             "dependency_digest", "prior_component_commit",
                             "retained_manifest_sha256", "retained_deploy_sha256"}
                and row["dependency_origin"] == str(dependency)
                and row["dependency_fingerprint"] == row["dependency_digest"]
                and row["python_sha256"] == records[PYTHON]["sha256"]
                and isinstance(row["prior_component_commit"], str)
                and SHA.fullmatch(row["prior_component_commit"]) is not None
                and row["prior_component_commit"] != root.name
                and not (root / ".venv").exists(),
                "GATEWAY_DEPENDENCY_MANIFEST_SCOPE")
    return row, digest(raw)


def inspect_gateway(*, source: Path, head: str, cohort: str) -> dict[str, Any]:
    root = Path(__file__).resolve().parents[2]
    require(cohort == GLOBAL, "GATEWAY_GLOBAL_COHORT")
    row, manifest_hash = verify_manifest(root, source)
    dependency = verify_interpreter(root, row)
    deploy = checked_seal(read_root_file(DEPLOY, gid=gid(), mode=0o640))
    validate_deploy(deploy, root, manifest_hash, row)
    local_wrapper = root / "operations/infrastructure/gateway_prearm_operator.py"
    wrapper = (read_root_file(OPERATOR, gid=0, mode=0o755) if dependency is None
               else read_root_file(local_wrapper, gid=gid(), mode=0o440))
    require(digest(wrapper) == deploy.get("operator_sha256")
            and wrapper == local_wrapper.read_bytes(), "GATEWAY_OPERATOR_DRIFT")
    command = dashboard_command(root, dependency)
    loaded = check_loaded(unit="cripta-dashboard.service", root=root,
                          script=DASHBOARD_REL, cohort=GLOBAL, component=None,
                          pythonpath=pythonpath(root, dependency),
                          argv_prefix=command if dependency is None else
                          loader_argv(dependency, command), command_prefix=command)
    if dependency is not None:
        pid = loaded["pid"]
        require(type(pid) is int, "GATEWAY_LOADED_PID")
        assert isinstance(pid, int)
        verify_loaded(row["dependency_digest"], pid)
    result = observe_delta(source=source, head=head, gateway_root=root,
                           gateway_files=row["source_files"],
                           gateway_manifest_digest=manifest_hash, gateway_commit=root.name)
    result["gateway_loaded"] = loaded
    result["gateway_manifest_sha256"] = manifest_hash
    if dependency is None:
        result["compatibility_receipt"] = deploy["compatibility_receipt"]
    else:
        historical = checked_seal(read_root_file(root / RETAINED_DEPLOY,
                                                 gid=gid(), mode=0o440))
        result["historical_compatibility_receipt"] = historical["compatibility_receipt"]
        result["gateway_dependency_digest"] = row["dependency_digest"]
    return result

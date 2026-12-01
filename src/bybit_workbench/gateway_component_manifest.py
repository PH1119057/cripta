"""Root-sealed, independently loaded Gateway component; no privileged actions."""
from __future__ import annotations

import json
import subprocess
import sys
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
    require("include-system-site-packages = false" in (root / ".venv/pyvenv.cfg").read_text(),
            "GATEWAY_VENV_NOT_ISOLATED")
    require(digest(Path("/usr/bin/python3").resolve().read_bytes()) ==
            row.get("python_sha256"), "GATEWAY_PYTHON_ABI")
    return row, digest(raw)


def inspect_gateway(*, source: Path, head: str, cohort: str) -> dict[str, Any]:
    root = Path(__file__).resolve().parents[2]
    require(cohort == GLOBAL, "GATEWAY_GLOBAL_COHORT")
    require(Path(sys.prefix).resolve() == root / ".venv", "GATEWAY_INTERPRETER")
    row, manifest_hash = verify_manifest(root, source)
    deploy = checked_seal(read_root_file(DEPLOY, gid=gid(), mode=0o640))
    require(deploy.get("component_commit") == root.name
            and deploy.get("manifest_sha256") == manifest_hash
            and deploy.get("loaded_path") == str(root), "GATEWAY_DEPLOY_IDENTITY")
    wrapper = read_root_file(OPERATOR, gid=0, mode=0o755)
    require(digest(wrapper) == deploy.get("operator_sha256")
            and wrapper == (root / "operations/infrastructure/"
                                  "gateway_prearm_operator.py").read_bytes(),
            "GATEWAY_OPERATOR_DRIFT")
    python = str(root / ".venv/bin/python")
    dashboard = str(root / DASHBOARD_REL)
    loaded = check_loaded(unit="cripta-dashboard.service", root=root,
                          script=DASHBOARD_REL, cohort=GLOBAL, component=None,
                          pythonpath=str(root / "src") + ":" + str(root),
                          argv_prefix=[python, "-B", dashboard],
                          command_prefix=[python, "-B", dashboard])
    # Systemd's effective command and sandbox are visible without reading
    # the protected unit file. The operator service never runs as root.
    for unit, args in (
        ("cripta-dashboard.service", [python, "-B", dashboard]),
        ("cripta-gateway-prearm@check.service", [python, "-B", str(root / OPERATOR_REL), "check"]),
        ("cripta-gateway-prearm@evidence.service",
         [python, "-B", str(root / OPERATOR_REL), "evidence"]),
    ):
        fields = ("ExecStart", "User", "Group", "WorkingDirectory", "ProtectSystem",
                  "NoNewPrivileges", "ProtectHome", "NeedDaemonReload", "DropInPaths")
        output = subprocess.check_output(["systemctl", "show", "--no-pager",
            *["--property=" + field for field in fields], unit], text=True, timeout=5)
        props = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        require(all(props.get(k) == v for k, v in {
            "User": "cripta", "Group": "cripta", "WorkingDirectory": str(root),
            "ProtectSystem": "strict", "NoNewPrivileges": "yes", "ProtectHome": "yes",
            "NeedDaemonReload": "no", "DropInPaths": ""}.items()),
            "GATEWAY_UNIT_SANDBOX:" + unit)
        require("argv[]=" + " ".join(args) + " ; ignore_errors=no ;"
                in props.get("ExecStart", ""), "GATEWAY_UNIT_COMMAND:" + unit)
    result = observe_delta(source=source, head=head, gateway_root=root,
                           gateway_files=row["source_files"],
                           gateway_manifest_digest=manifest_hash, gateway_commit=root.name)
    result["gateway_loaded"] = loaded
    result["gateway_manifest_sha256"] = manifest_hash
    return result

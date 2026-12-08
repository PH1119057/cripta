#!/usr/bin/python3
"""Unprivileged canonical operator rail; only technical check/evidence."""
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

if len(sys.argv) != 2 or sys.argv[1] not in ("check", "evidence"):
    raise SystemExit("GATEWAY_OPERATOR_EXPECTS_CHECK_OR_EVIDENCE")
state = Path("/var/lib/cripta/release/GATEWAY_COMPONENT_DEPLOY.json")
s = state.lstat()
if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or stat.S_IMODE(s.st_mode) != 0o640:
    raise SystemExit("GATEWAY_OPERATOR_MARKER_METADATA")
row = json.loads(state.read_text())
raw = json.dumps({k: v for k, v in row.items() if k != "seal_sha256"},
                 sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
if (row.get("schema") not in ("CRIPTA_GATEWAY_DEPLOY_V2", "CRIPTA_GATEWAY_DEPENDENCY_DEPLOY_V3")
        or row.get("seal_sha256") != hashlib.sha256(raw).hexdigest()):
    raise SystemExit("GATEWAY_OPERATOR_MARKER_SEAL")
root = Path(row["loaded_path"])
if (root.parent != Path("/srv/cripta/components/gateway/releases")
        or re.fullmatch(r"[0-9a-f]{40}", root.name) is None
        or root.resolve() != root or row.get("component_commit") != root.name):
    raise SystemExit("GATEWAY_OPERATOR_PATH")
manifest = root / "GATEWAY_COMPONENT_MANIFEST.json"
if hashlib.sha256(manifest.read_bytes()).hexdigest() != row.get("manifest_sha256"):
    raise SystemExit("GATEWAY_OPERATOR_MANIFEST_DRIFT")
python = str(root / ".venv/bin/python")
flags = ["-B"]
pythonpath = str(root / "src") + ":" + str(root)
if row["schema"] == "CRIPTA_GATEWAY_DEPENDENCY_DEPLOY_V3":
    value = row.get("dependency_digest")
    if (not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None
            or json.loads(manifest.read_bytes()).get("dependency_digest") != value):
        raise SystemExit("GATEWAY_OPERATOR_DEPENDENCY_IDENTITY")
    bundle = Path("/srv/cripta/components/dependencies") / value
    package = bundle / "DEPENDENCY_MANIFEST.json"
    if (bundle.resolve() != bundle or bundle.stat().st_uid != 0
            or stat.S_IMODE(bundle.stat().st_mode) != 0o555
            or package.is_symlink() or package.stat().st_uid != 0
            or stat.S_IMODE(package.stat().st_mode) != 0o444
            or hashlib.sha256(package.read_bytes()).hexdigest() != value):
        raise SystemExit("GATEWAY_OPERATOR_DEPENDENCY_MANIFEST")
    launcher = bundle / "usr/bin/python"
    files = json.loads(package.read_bytes())["files"]
    if (launcher.resolve() != launcher or launcher.stat().st_uid != 0
            or stat.S_IMODE(launcher.stat().st_mode) != 0o555
            or hashlib.sha256(launcher.read_bytes()).hexdigest()
            != files["usr/bin/python"]["sha256"]):
        raise SystemExit("GATEWAY_OPERATOR_DEPENDENCY_LAUNCHER")
    python = str(launcher)
    flags += ["-S", "-P"]
    pythonpath += ":" + str(bundle / "usr/lib/python3.12/site-packages")
script = str(root / "operations/implementation/control_p90l90_real_v3_prearm.py")
os.chdir(root)
os.execve(python, [python, *flags, script, sys.argv[1]], {
    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
    "PYTHONPATH": pythonpath,
    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
})

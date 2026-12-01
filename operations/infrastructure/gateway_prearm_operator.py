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
if (row.get("schema") != "CRIPTA_GATEWAY_DEPLOY_V2"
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
script = str(root / "operations/implementation/control_p90l90_real_v3_prearm.py")
os.chdir(root)
os.execve(python, [python, "-B", script, sys.argv[1]], {
    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
    "PYTHONPATH": str(root / "src") + ":" + str(root),
    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
})

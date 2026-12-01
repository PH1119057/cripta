#!/usr/bin/python3
"""Unprivileged canonical operator rail; only technical check/evidence."""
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
if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
    raise SystemExit("GATEWAY_OPERATOR_MARKER_METADATA")
row = json.loads(state.read_text())
root = Path(row["loaded_path"])
if (root.parent != Path("/srv/cripta/components/gateway/releases")
        or re.fullmatch(r"[0-9a-f]{40}", root.name) is None
        or root.resolve() != root):
    raise SystemExit("GATEWAY_OPERATOR_PATH")
python = str(root / ".venv/bin/python")
script = str(root / "operations/implementation/control_p90l90_real_v3_prearm.py")
os.chdir(root)
os.execve(python, [python, "-B", script, sys.argv[1]], {
    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
    "PYTHONPATH": str(root / "src") + ":" + str(root),
    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
})

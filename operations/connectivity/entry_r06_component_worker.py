"""Pinned ENTRY_R06 service adapter: attest the modules this worker uses.

No credentials, control commands, policy mutation or alternative trading owner.
The existing Universal Entry main() remains the only account consumer.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

GLOBAL_COHORT = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
MANIFEST = "ENTRY_R06_POLICY_MANIFEST.json"
PREFIX = "ENTRY_R06_LOADED "
POLICY_PREFIX = "src/bybit_workbench/universal_entry/"


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError("ENTRY_R06_LOAD_" + reason)


def ticks() -> int:
    return int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])


def actual_module(root: Path, module: ModuleType, relative: str) -> dict[str, str]:
    path = root / relative
    st = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(st.st_mode)
            and st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o440
            and st.st_nlink == 1, "MODULE_FILE:" + relative)
    require(module.__file__ == str(path)
            and module.__spec__ is not None and module.__spec__.origin == str(path),
            "MODULE_ORIGIN:" + relative)
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def loaded_receipt(root: Path, worker: ModuleType, promotion: ModuleType,
                   compatibility: ModuleType) -> dict[str, Any]:
    require(root.resolve() == root and root.parent ==
            Path("/srv/cripta/components/entry_r06/releases")
            and Path(sys.prefix).resolve() == root / ".venv", "ROOT")
    require(os.environ.get("CRIPTA_RELEASE_COMMIT") == GLOBAL_COHORT
            and worker.LOADED_RELEASE_COMMIT == GLOBAL_COHORT, "COHORT")
    st = root.lstat()
    require(st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o550, "ROOT_METADATA")
    require(worker.sync_r06_financial_disarmed_baseline is promotion.sync_disarmed_baseline
            and worker.promote_next_r06_financial_signal is promotion.promote_next
            and promotion.inspect_r06_checkpoint_writers is
            compatibility.inspect_r06_checkpoint_writers, "ACTUAL_CALL_BINDING")
    pairs = {
        POLICY_PREFIX + "r06_financial_promotion.py": promotion,
        POLICY_PREFIX + "p90l90_real_source_compatibility.py": compatibility,
        "operations/connectivity/universal_entry_consumer.py": worker,
    }
    modules = {relative: actual_module(root, module, relative)
               for relative, module in pairs.items()}
    for function, relative in (
        (worker.sync_r06_financial_disarmed_baseline,
         POLICY_PREFIX + "r06_financial_promotion.py"),
        (worker.promote_next_r06_financial_signal,
         POLICY_PREFIX + "r06_financial_promotion.py"),
        (promotion.inspect_r06_checkpoint_writers,
         POLICY_PREFIX + "p90l90_real_source_compatibility.py"),
        (worker.main, "operations/connectivity/universal_entry_consumer.py"),
    ):
        require(function.__code__.co_filename == modules[relative]["path"],
                "EXECUTABLE_ORIGIN:" + relative)
    raw = (root / MANIFEST).read_bytes()
    manifest = json.loads(raw)
    require(manifest.get("source_commit") == root.name
            and manifest.get("consumer_cohort") == GLOBAL_COHORT
            and all(manifest["source_files"].get(name) == row["sha256"]
                    for name, row in modules.items()), "MANIFEST_MODULE_BYTES")
    # This checks the new complete consumer digest and preserved historical
    # source-registry cohort; it does not register or modify a checkpoint.
    compatibility._registered_r06_cohort_digest(root, GLOBAL_COHORT)
    return {"component_commit": root.name, "cohort": GLOBAL_COHORT,
            "root": str(root), "pid": os.getpid(), "start_ticks": ticks(),
            "manifest_sha256": hashlib.sha256(raw).hexdigest(), "modules": modules}


def main() -> int:
    from operations.connectivity import universal_entry_consumer as worker
    from bybit_workbench.universal_entry import (
        p90l90_real_source_compatibility as compatibility,
        r06_financial_promotion as promotion,
    )

    root = Path(__file__).resolve().parents[2]
    print(PREFIX + json.dumps(loaded_receipt(root, worker, promotion, compatibility),
                              sort_keys=True), flush=True)
    return int(worker.main())


if __name__ == "__main__":
    raise SystemExit(main())

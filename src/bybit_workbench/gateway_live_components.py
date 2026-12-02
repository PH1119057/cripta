"""#865 current installed component/consumer identity, independently of cohort.

No privileged helper, systemd mutation, Exchange operation or DB write.
The accepted component manifests are pinned as immutable evidence for Stage B;
a new component requires a new reviewed compatibility contract, not a relaxed
comparison with the global release commit.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bybit_workbench.component_identity_planner import (
    SHA,
    digest,
    read_root_file,
    require,
)

GLOBAL = "8bd45e9874d6ce811d7261ee152fc2c43729e1b9"
MARKET = "b41a00ebd84d1b9d46a8d35e8766c90600192992"
OBSERVER = "bcfeb2860e88deb38e0fa113ef136901459b8f4a"
EXIT = "e5339f15cce5f24ab0dc7ee8fdfac3afec8c5869"
BASE = Path("/srv/cripta")
RELEASE_STATE = Path("/var/lib/cripta/release")
SUB = "ta-853ac5fcd58185697396d33cd57459fa"
GLOBAL_ROOT = BASE / "runtime/releases" / GLOBAL


@dataclass(frozen=True, slots=True)
class ComponentSpec:
    owner: str
    commit: str
    root: Path
    manifest: str
    manifest_sha256: str
    root_mode: int
    file_mode: int
    unit: str
    entrypoint: str
    cohort: str
    env_path: str
    marker_key: str | None = None


MARKET_ROOT = BASE / "components/market_source/releases" / MARKET
OBSERVER_ROOT = BASE / "components/entry_observer/releases" / OBSERVER
EXIT_ROOT = BASE / "components/exit/releases" / EXIT
SPECS = (
    ComponentSpec("MARKET_SOURCE", MARKET, MARKET_ROOT, "COMPONENT_SOURCE_MANIFEST.json",
        "01aab1b73d688928b9d9f2d6437857629e0e586178a7ee5b19f4750c8deddf47",
        0o550, 0o440, "cripta-native-public-trade-source.service",
        "operations/monitoring/native_public_trade_source.py", MARKET,
        str(MARKET_ROOT / "src") + ":" + str(MARKET_ROOT)),
    ComponentSpec("OBSERVER", OBSERVER, OBSERVER_ROOT, "COMPONENT_MANIFEST.json",
        "77360f8461b8503e1ac0ec1c41e39b971758c1ae90e215aff34175a5fe79c4f7",
        0o550, 0o440, "cripta-universal-entry-observer.service",
        "operations/monitoring/universal_entry_shadow.py", OBSERVER,
        str(OBSERVER_ROOT / "src") + ":" + str(OBSERVER_ROOT), "source_sha256"),
    ComponentSpec("EXIT", EXIT, EXIT_ROOT, "EXIT_COMPONENT_PREPARED.json",
        "8ed8daf1354ecf9ffd9680d1c79ba9ac4f25ecf254edf65ddf33b2c8247ef137",
        0o750, 0o640, "cripta-universal-exit-consumer.service",
        "operations/connectivity/universal_exit_consumer.py", GLOBAL,
        str(EXIT_ROOT / "src") + ":" + str(EXIT_ROOT / "operations/connectivity"),
        "blob_sha256"),
)
UNITS = ("cripta-universal-entry-consumer.service",
         "cripta-universal-entry-consumer@" + SUB + ".service")
FIELDS = ("MainPID", "NRestarts", "ActiveState", "SubState", "ExecStart",
          "WorkingDirectory", "User", "Group", "NeedDaemonReload", "DropInPaths",
          "ExecMainStartTimestampMonotonic")
ENV_KEYS = frozenset({"CRIPTA_RELEASE_COMMIT", "CRIPTA_EXIT_COMPONENT_COMMIT",
                      "CRIPTA_RUNTIME_ROOT", "PYTHONPATH"})


def gid() -> int:
    import importlib
    return int(importlib.import_module("grp").getgrnam("cripta").gr_gid)


def directory(root: Path, mode: int) -> None:
    s = root.lstat()
    require(root.resolve() == root and stat.S_ISDIR(s.st_mode)
            and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (0, gid(), mode),
            "COMPONENT_DIRECTORY_DRIFT:" + str(root))


def file_digest(path: Path, mode: int) -> str:
    return digest(read_root_file(path, gid=gid(), mode=mode))


def tree_digest(root: Path, *, skip: str) -> tuple[str, int]:
    """MarketSource's existing physical tree format, with ownership checks."""
    h = hashlib.sha256()
    count = 0
    for parent, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        files.sort()
        for name in dirs + files:
            p = Path(parent) / name
            rel = p.relative_to(root).as_posix()
            if rel == skip:
                continue
            s = p.lstat()
            mode = stat.S_IMODE(s.st_mode)
            require(s.st_uid == 0 and s.st_gid == gid(), "COMPONENT_OWNER_DRIFT:" + rel)
            if stat.S_ISDIR(s.st_mode):
                require(mode == 0o550, "COMPONENT_DIR_MODE:" + rel)
                kind, detail = "D", ""
            elif stat.S_ISREG(s.st_mode):
                require(mode in (0o440, 0o550), "COMPONENT_FILE_MODE:" + rel)
                kind, detail = "F", digest(p.read_bytes())
            elif stat.S_ISLNK(s.st_mode):
                kind, detail = "L", os.readlink(p)
                require(rel.startswith(".venv/")
                        and (not detail.startswith("/") or detail == "/usr/bin/python3")
                        and (p.resolve().is_relative_to(root) or
                             p.resolve() == Path("/usr/bin/python3").resolve()),
                        "COMPONENT_SYMLINK_DRIFT:" + rel)
            else:
                raise ValueError("COMPONENT_SPECIAL_FILE:" + rel)
            h.update(json.dumps([rel, kind, mode, s.st_size if kind == "F" else 0, detail],
                                separators=(",", ":"), ensure_ascii=True).encode() + b"\n")
            count += 1
    return h.hexdigest(), count


def manifest_files(spec: ComponentSpec) -> tuple[dict[str, Any], dict[str, str]]:
    directory(spec.root, spec.root_mode)
    raw = read_root_file(spec.root / spec.manifest, gid=gid(), mode=spec.file_mode)
    require(digest(raw) == spec.manifest_sha256, "COMPONENT_MANIFEST_DIGEST:" + spec.owner)
    record = json.loads(raw)
    require(record.get("source_commit") == spec.commit, "COMPONENT_MANIFEST_COMMIT:" + spec.owner)
    if spec.owner == "MARKET_SOURCE":
        require(record.get("schema") == "MARKET_SOURCE_COMPONENT_865_RECOVERY_V2"
                and read_root_file(spec.root / "INSTALLED_COMMIT", gid=gid(), mode=0o440)
                == (spec.commit + "\n").encode(), "MARKET_SOURCE_MARKER")
        tree_hash, count = tree_digest(spec.root, skip=spec.manifest)
        require(tree_hash == record.get("content_tree_sha256")
                and count == record.get("content_entry_count"), "MARKET_SOURCE_TREE_DRIFT")
        source = {p.relative_to(spec.root).as_posix(): digest(p.read_bytes())
                  for part in ("src", "operations") for p in (spec.root / part).rglob("*")
                  if p.is_file()}
        require(all(source.get(p) == v for p, v in record["overlay_sha256"].items()),
                "MARKET_SOURCE_OVERLAY_DRIFT")
        return record, source
    assert spec.marker_key is not None
    pinned = record[spec.marker_key]
    require(isinstance(pinned, dict) and spec.entrypoint in pinned,
            "COMPONENT_SOURCE_FILE_SET:" + spec.owner)
    actual = {p.relative_to(spec.root).as_posix()
              for part in ("src", "operations") for p in (spec.root / part).rglob("*")
              if p.is_file()}
    require(actual == set(pinned), "COMPONENT_EXTRA_OR_MISSING_FILE:" + spec.owner)
    for relative, expected in pinned.items():
        require(file_digest(spec.root / relative, spec.file_mode) == expected,
                "COMPONENT_SOURCE_DRIFT:" + relative)
    if spec.owner == "OBSERVER":
        require(record.get("schema") == "ENTRY_OBSERVER_CLOSED_REF_COMPONENT_865_V2"
                and record.get("producer_commit") == MARKET
                and read_root_file(spec.root / "COMPONENT_INSTALLED_COMMIT",
                                   gid=gid(), mode=0o440) == (spec.commit + "\n").encode(),
                "OBSERVER_COMPONENT_MARKER")
    else:
        binding = spec.root.parent / (".unit-binding-" + spec.commit)
        directory(binding, 0o750)
        raw_binding = read_root_file(binding / "UNIT_BINDING_PREPARED.json", gid=gid(), mode=0o640)
        require(digest(raw_binding) ==
                "524782f584a140a22819c83d9d9f2697a26a59e4604b5c4dc67574d429600da0",
                "EXIT_UNIT_BINDING_DIGEST")
        row = json.loads(raw_binding)
        require(row.get("component_source_commit") == spec.commit
                and row.get("source_epoch_compatibility_commit") == spec.cohort
                and row.get("component_root") == str(spec.root)
                and file_digest(binding / "pinned_exit_corrected.service", 0o640)
                == row.get("corrected_unit_sha256"), "EXIT_UNIT_BINDING_IDENTITY")
    return record, pinned


def systemd(unit: str) -> dict[str, str]:
    raw = subprocess.check_output(["systemctl", "show", "--no-pager",
        *["--property=" + f for f in FIELDS], unit], text=True, timeout=5)
    return dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)


def proc_identity(pid: int) -> tuple[list[str], Path, dict[str, str], int]:
    root = Path("/proc") / str(pid)
    cmd = [x.decode() for x in (root / "cmdline").read_bytes().split(b"\0") if x]
    env = {}
    for item in (root / "environ").read_bytes().split(b"\0"):
        key, _, value = item.partition(b"=")
        if key.decode(errors="ignore") in ENV_KEYS:
            env[key.decode()] = value.decode()
    start = int((root / "stat").read_text().rsplit(")", 1)[1].split()[19])
    return cmd, (root / "cwd").resolve(), env, start


def check_loaded(*, unit: str, root: Path, script: str, cohort: str,
                 component: str | None, pythonpath: str, argv_prefix: list[str],
                 command_prefix: list[str]) -> dict[str, object]:
    before = systemd(unit)
    require(before.get("ActiveState") == "active" and before.get("SubState") == "running"
            and before.get("NeedDaemonReload") == "no" and before.get("NRestarts") == "0"
            and before.get("DropInPaths") == "" and before.get("User") == "cripta"
            and before.get("Group") == "cripta", "COMPONENT_SYSTEMD_STATE:" + unit)
    require(before.get("WorkingDirectory") in (str(root), "/srv/cripta/runtime/current")
            and (root == GLOBAL_ROOT or before["WorkingDirectory"] == str(root)),
            "COMPONENT_WORKING_DIRECTORY:" + unit)
    expected_command = "argv[]=" + " ".join(command_prefix) + " ; ignore_errors=no ;"
    require(expected_command in before.get("ExecStart", "")
            and before["ExecStart"].count("argv[]=") == 1, "COMPONENT_EXECSTART:" + unit)
    pid = int(before["MainPID"])
    require(pid > 0, "COMPONENT_PID:" + unit)
    cmd, cwd, env, ticks = proc_identity(pid)
    require(cmd == argv_prefix and cwd == root and env.get("PYTHONPATH") == pythonpath
            and env.get("CRIPTA_RELEASE_COMMIT") == cohort and ticks > 0,
            "COMPONENT_PROCESS_IDENTITY:" + unit)
    if component is not None:
        require(env.get("CRIPTA_EXIT_COMPONENT_COMMIT") == component
                and env.get("CRIPTA_RUNTIME_ROOT") == str(root), "EXIT_COMPONENT_IDENTITY")
    require(systemd(unit) == before and proc_identity(pid)[3] == ticks,
            "COMPONENT_PROCESS_CHANGED:" + unit)
    return {"unit": unit, "pid": pid, "start_ticks": ticks, "nrestarts": 0,
            "cohort": cohort, "root": str(root), "entrypoint": script}


def observe_components(
    *, entry_receipts: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Observe actual root-owned manifests and actual current processes."""
    result: dict[str, dict[str, Any]] = {}
    for spec in SPECS:
        record, files = manifest_files(spec)
        python = str(spec.root / ".venv/bin/python")
        script = str(spec.root / spec.entrypoint)
        argv = [python, "-B", script] if spec.owner == "OBSERVER" else [python, script]
        command = ["/usr/bin/env", "CRIPTA_RELEASE_COMMIT=" + spec.commit, *argv] if (
            spec.owner == "MARKET_SOURCE") else argv
        live = check_loaded(unit=spec.unit, root=spec.root, script=spec.entrypoint,
                            cohort=spec.cohort,
                            component=spec.commit if spec.owner == "EXIT" else None,
                            pythonpath=spec.env_path, argv_prefix=argv, command_prefix=command)
        result[spec.owner] = {**live, "component_commit": spec.commit,
                             "manifest_sha256": spec.manifest_sha256, "source_files": files}
    current = BASE / "runtime/current"
    require(current.resolve() == GLOBAL_ROOT
            and (current / "INSTALLED_COMMIT").read_text().strip() == GLOBAL
            and (RELEASE_STATE / "INSTALLED_COMMIT").read_text().strip() == GLOBAL,
            "GLOBAL_RUNTIME_IDENTITY")
    if entry_receipts is None and (ENTRY_R06_DEPLOY.exists() or ENTRY_R06_DEPLOY.is_symlink()):
        from bybit_workbench.component_identity_planner import canonical
        receipt = json.loads(read_root_file(ENTRY_R06_DEPLOY, gid=gid(), mode=0o640))
        payload = {k: v for k, v in receipt.items() if k != "seal_sha256"}
        require(receipt.get("schema") == "CRIPTA_ENTRY_R06_PAIR_V2"
                and receipt.get("seal_sha256") == digest(canonical(payload)),
                "R06_POLICY_LOADED_RECEIPT_SEAL")
        entry_receipts = receipt.get("consumers")
        require(isinstance(entry_receipts, dict), "R06_POLICY_LOADED_RECEIPTS_MISSING")
    if entry_receipts is None:
        require(not ENTRY_R06_ACTIVE.exists() and not ENTRY_R06_ACTIVE.is_symlink(),
                "R06_POLICY_LINK_WITHOUT_LOADED_RECEIPT")
    else:
        require(set(entry_receipts) == {"MAIN_CONSUMER", "SUB_CONSUMER"},
                "R06_POLICY_LOADED_RECEIPT_SCOPE")
    for owner, unit in zip(("MAIN_CONSUMER", "SUB_CONSUMER"), UNITS, strict=True):
        if entry_receipts is None:
            script = "operations/connectivity/universal_entry_consumer.py"
            prefix = [str(current / ".venv/bin/python"), str(current / script)]
            if owner == "SUB_CONSUMER":
                prefix.append("--sub-account=" + SUB)
            live = check_loaded(unit=unit, root=GLOBAL_ROOT, script=script, cohort=GLOBAL,
                                component=None, pythonpath=str(current / "src") + ":" +
                                str(current / ".venv/lib/python3.12/site-packages"),
                                argv_prefix=prefix, command_prefix=prefix)
            result[owner] = {**live, "component_commit": GLOBAL}
        else:
            script = ENTRY_R06_WORKER
            root = ENTRY_R06_ROOT
            prefix = [str(root / ".venv/bin/python"), "-B", str(root / script)]
            if owner == "SUB_CONSUMER":
                prefix.append("--sub-account=" + SUB)
            live = check_loaded(unit=unit, root=root, script=script, cohort=GLOBAL,
                                component=None, pythonpath=str(root / "src") + ":" + str(root),
                                argv_prefix=prefix, command_prefix=prefix)
            proof = entry_receipts[owner]
            validate_loaded_policy(live, proof, root=root)
            result[owner] = {**live, "component_commit": R06_POLICY_COMMIT,
                             "loaded_policy": proof}
    return result


def check_cohorts(identities: dict[str, dict[str, Any]], *, global_commit: str,
                  observer_status: dict[str, Any], exit_status: dict[str, Any],
                  now: datetime) -> None:
    require(SHA.fullmatch(global_commit) is not None, "GLOBAL_COHORT_FORMAT")
    for owner in ("MAIN_CONSUMER", "SUB_CONSUMER"):
        row = identities.get(owner, {})
        require(row.get("cohort") == global_commit
                and (row.get("component_commit") == global_commit
                     or (row.get("component_commit") == R06_POLICY_COMMIT
                         and row.get("root") == str(ENTRY_R06_ROOT)
                         and isinstance(row.get("loaded_policy"), dict))),
                "CONSUMER_COHORT_MISMATCH:" + owner)
    observer = identities.get("OBSERVER", {})
    exit_owner = identities.get("EXIT", {})
    require(observer.get("component_commit") == OBSERVER
            and observer.get("cohort") == OBSERVER
            and observer_status.get("source_commit") == OBSERVER,
            "OBSERVER_COMPONENT_IDENTITY")
    require(exit_owner.get("component_commit") == EXIT
            and exit_owner.get("cohort") == global_commit
            and exit_status.get("release_commit") == global_commit,
            "EXIT_COMPONENT_AND_COHORT_IDENTITY")
    for label, payload, field, limit in (
        ("OBSERVER", observer_status, "updated_at", 15),
        ("EXIT", exit_status, "observed_at", 5),
    ):
        at = datetime.fromisoformat(str(payload.get(field) or ""))
        require(at.tzinfo is not None
                and 0 <= (now - at.astimezone(UTC)).total_seconds() <= limit,
                "STALE_COMPONENT_STATUS:" + label)


R06_POLICY_COMMIT = "bf5016070468c524246ac132fbc8fc8bafeada58"
R06_POLICY_PATHS = frozenset({
    "src/bybit_workbench/universal_entry/r06_financial_promotion.py",
    "src/bybit_workbench/universal_entry/p90l90_real_source_compatibility.py",
})


def verify_r06_policy_pair(
    *, contract: dict[str, Any], consumers: dict[str, dict[str, Any]] | None,
    entry_commit: str, gateway_commit: str,
    entry_files: dict[str, str], gateway_files: dict[str, str],
    source_files: dict[str, str],
) -> dict[str, Any]:
    """Verify exact policy bytes in two independently observed closures.

    This is only the byte/cohort compatibility predicate. Callers must first
    verify both sealed manifests, loaded paths and the live consumer processes.
    It is not permission to install, arm, or change execution gates.
    """
    require(set(contract) == {"source_commit", "consumer_cohort", "owner",
                              "financial_authority", "files"}
            and contract["source_commit"] == R06_POLICY_COMMIT
            and contract["consumer_cohort"] == GLOBAL
            and contract["owner"] == "ENTRY_R06"
            and contract["financial_authority"] is False,
            "R06_POLICY_CONTRACT_IDENTITY")
    require(entry_commit == R06_POLICY_COMMIT
            and SHA.fullmatch(gateway_commit) is not None,
            "R06_POLICY_COMPONENT_IDENTITY")
    if consumers is not None:
        for owner in ("MAIN_CONSUMER", "SUB_CONSUMER"):
            row = consumers.get(owner, {})
            proof = row.get("loaded_policy", {})
            require(row.get("cohort") == GLOBAL
                    and row.get("component_commit") == R06_POLICY_COMMIT
                    and row.get("root") == str(ENTRY_R06_ROOT)
                    and isinstance(proof, dict)
                    and proof.get("pid") == row.get("pid") and type(row.get("pid")) is int
                    and row["pid"] > 0
                    and proof.get("start_ticks") == row.get("start_ticks")
                    and type(row.get("start_ticks")) is int and row["start_ticks"] > 0
                    and proof.get("component_commit") == R06_POLICY_COMMIT
                    and proof.get("root") == str(ENTRY_R06_ROOT)
                    and proof.get("cohort") == GLOBAL,
                    "R06_POLICY_CONSUMER_IDENTITY:" + owner)
            require(all(proof.get("modules", {}).get(path) ==
                        {"path": str(ENTRY_R06_ROOT / path), "sha256": entry_files.get(path)}
                        for path in R06_POLICY_PATHS),
                    "R06_POLICY_CONSUMER_MODULE_BYTES:" + owner)
    expected = contract["files"]
    require(isinstance(expected, dict) and set(expected) == R06_POLICY_PATHS
            and set(source_files) == R06_POLICY_PATHS, "R06_POLICY_PATH_SET")
    for path in sorted(R06_POLICY_PATHS):
        sha = expected[path]
        require(isinstance(sha, str) and len(sha) == 64
                and all(c in "0123456789abcdef" for c in sha)
                and source_files[path] == sha
                and entry_files.get(path) == sha
                and gateway_files.get(path) == sha, "R06_POLICY_DIGEST:" + path)
    return {"owner": "ENTRY_R06", "source_commit": entry_commit,
            "gateway_commit": gateway_commit, "consumer_cohort": GLOBAL,
            "financial_authority": False, "files": dict(expected)}


ENTRY_R06_ROOT = BASE / "components/entry_r06/releases" / R06_POLICY_COMMIT
ENTRY_R06_MANIFEST = "ENTRY_R06_POLICY_MANIFEST.json"
ENTRY_R06_WORKER = "operations/connectivity/entry_r06_component_worker.py"
ENTRY_R06_LEGACY_SCRIPT = "operations/connectivity/universal_entry_consumer.py"
ENTRY_R06_SOURCE_PATHS = ("src", ENTRY_R06_WORKER, ENTRY_R06_LEGACY_SCRIPT)


def validate_loaded_policy(live: dict[str, Any], proof: dict[str, Any], *, root: Path) -> None:
    """Join a real process's startup evidence to immutable artifact bytes."""
    require(set(proof) == {"component_commit", "cohort", "root", "pid", "start_ticks",
                           "manifest_sha256", "modules"}
            and proof["component_commit"] == root.name and proof["cohort"] == GLOBAL
            and proof["root"] == str(root) and proof["pid"] == live["pid"]
            and proof["start_ticks"] == live["start_ticks"]
            and proof["manifest_sha256"] == file_digest(root / ENTRY_R06_MANIFEST, 0o440),
            "R06_POLICY_LOADED_RECEIPT_IDENTITY")
    paths = R06_POLICY_PATHS | {ENTRY_R06_LEGACY_SCRIPT}
    require(isinstance(proof["modules"], dict) and set(proof["modules"]) == paths,
            "R06_POLICY_LOADED_MODULE_SET")
    for name in sorted(paths):
        require(proof["modules"][name] == {"path": str(root / name),
                "sha256": file_digest(root / name, 0o440)},
                "R06_POLICY_LOADED_MODULE_BYTES:" + name)


def verify_entry_r06_manifest(
    *, root: Path, source: Path, contract: dict[str, Any],
) -> tuple[dict[str, str], str]:
    """Read-only verification of a separately sealed exact-source policy artifact."""
    from bybit_workbench.component_identity_planner import canonical, git_blob, git_read

    require(root == ENTRY_R06_ROOT, "R06_POLICY_ROOT")
    directory(root, 0o550)
    raw = read_root_file(root / ENTRY_R06_MANIFEST, gid=gid(), mode=0o440)
    row = json.loads(raw)
    require(isinstance(row, dict) and set(row) == {
        "schema", "source_commit", "source_tree", "consumer_cohort", "owner",
        "financial_authority", "source_files", "tree_sha256", "tree_entries", "seal_sha256",
    }, "R06_POLICY_MANIFEST_SCHEMA")
    payload = {key: value for key, value in row.items() if key != "seal_sha256"}
    require(row["seal_sha256"] == digest(canonical(payload)), "R06_POLICY_MANIFEST_SEAL")
    require(row["schema"] == "CRIPTA_ENTRY_R06_POLICY_V1"
            and row["source_commit"] == R06_POLICY_COMMIT
            and row["consumer_cohort"] == GLOBAL and row["owner"] == "ENTRY_R06"
            and row["financial_authority"] is False,
            "R06_POLICY_MANIFEST_IDENTITY")
    require(git_read(source, "rev-parse", R06_POLICY_COMMIT + "^{tree}").decode().strip()
            == row["source_tree"], "R06_POLICY_SOURCE_TREE")
    tree, count = tree_digest(root, skip=ENTRY_R06_MANIFEST)
    require((tree, count) == (row["tree_sha256"], row["tree_entries"]),
            "R06_POLICY_TREE_DRIFT")
    listing = git_read(source, "ls-tree", "-r", "-z", R06_POLICY_COMMIT, "--",
                       *ENTRY_R06_SOURCE_PATHS)
    expected: dict[str, str] = {}
    for record in listing.split(b"\0"):
        if not record:
            continue
        metadata, raw_name = record.split(b"\t", 1)
        mode, kind, blob = metadata.decode().split()
        require(mode in ("100644", "100755") and kind == "blob",
                "R06_POLICY_SOURCE_FILE_TYPE")
        expected[raw_name.decode()] = blob
    files = row["source_files"]
    require(isinstance(files, dict) and set(files) == set(expected)
            and (R06_POLICY_PATHS | {ENTRY_R06_WORKER, ENTRY_R06_LEGACY_SCRIPT}).issubset(files),
            "R06_POLICY_SOURCE_CLOSURE")
    actual = {path.relative_to(root).as_posix() for path in root.rglob("*")
              if (path.is_file() or path.is_symlink())
              and ".venv" not in path.relative_to(root).parts}
    require(actual == set(expected) | {ENTRY_R06_MANIFEST}, "R06_POLICY_EXTRA_OR_MISSING_FILE")
    policy = contract["files"]
    require(isinstance(policy, dict) and set(policy) == R06_POLICY_PATHS,
            "R06_POLICY_PATH_SET")
    for name, blob in expected.items():
        path = root / name
        require(path.is_file() and not path.is_symlink(), "R06_POLICY_FILE:" + name)
        content = path.read_bytes()
        require(git_blob(content) == blob and digest(content) == files[name],
                "R06_POLICY_SOURCE_BLOB:" + name)
        if name in policy:
            require(files[name] == policy[name], "R06_POLICY_REVIEWED_DIGEST:" + name)
    return {str(key): str(value) for key, value in files.items()}, digest(raw)


ENTRY_R06_ACTIVE = ENTRY_R06_ROOT.parent.parent / "current"
ENTRY_R06_DEPLOY = RELEASE_STATE / "ENTRY_R06_POLICY_DEPLOY.json"


def build_r06_pair_receipt(
    *, source: Path, gateway_root: Path, gateway_files: dict[str, str],
    gateway_manifest_sha256: str, contract: dict[str, Any],
    consumers: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    """Separate sealed candidate bytes from actually loaded pair evidence."""
    from bybit_workbench.component_identity_planner import DIGEST, git_read

    require(gateway_root.parent == BASE / "components/gateway/releases"
            and gateway_root.resolve() == gateway_root
            and DIGEST.fullmatch(gateway_manifest_sha256) is not None,
            "R06_POLICY_GATEWAY_MANIFEST_IDENTITY")
    entry_files, manifest_hash = verify_entry_r06_manifest(
        root=ENTRY_R06_ROOT, source=source, contract=contract)
    source_files = {path: digest(git_read(source, "show", R06_POLICY_COMMIT + ":" + path))
                    for path in R06_POLICY_PATHS}
    for path in R06_POLICY_PATHS:
        require(digest((gateway_root / path).read_bytes()) == gateway_files.get(path),
                "R06_GATEWAY_POLICY_BYTES:" + path)
    pair = verify_r06_policy_pair(
        contract=contract, consumers=consumers, entry_commit=R06_POLICY_COMMIT,
        gateway_commit=gateway_root.name, entry_files=entry_files,
        gateway_files=gateway_files, source_files=source_files)
    result = {"schema": "CRIPTA_ENTRY_R06_CANDIDATE_V1" if consumers is None
              else "CRIPTA_ENTRY_R06_PAIR_V2", "entry_root": str(ENTRY_R06_ROOT),
              "entry_manifest_sha256": manifest_hash, "gateway_root": str(gateway_root),
              "gateway_manifest_sha256": gateway_manifest_sha256, "compatibility": pair}
    if consumers is not None:
        result["consumers"] = {owner: consumers[owner]["loaded_policy"]
                               for owner in ("MAIN_CONSUMER", "SUB_CONSUMER")}
    return result


def verify_r06_pair_binding(
    *, source: Path, gateway_root: Path, gateway_files: dict[str, str],
    gateway_manifest_sha256: str, contract: dict[str, Any],
    consumers: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Never accept an ENTRY marker or active link from a different Gateway."""
    from bybit_workbench.component_identity_planner import canonical

    raw = read_root_file(ENTRY_R06_DEPLOY, gid=gid(), mode=0o640)
    row = json.loads(raw)
    require(isinstance(row, dict), "R06_POLICY_PAIR_SCHEMA")
    expected = build_r06_pair_receipt(
        source=source, gateway_root=gateway_root, gateway_files=gateway_files,
        gateway_manifest_sha256=gateway_manifest_sha256,
        contract=contract, consumers=consumers)
    require(row == {**expected, "seal_sha256": digest(canonical(expected))},
            "R06_POLICY_PAIR_MISMATCH")
    link = ENTRY_R06_ACTIVE.lstat()
    require(stat.S_ISLNK(link.st_mode) and link.st_uid == 0
            and os.readlink(ENTRY_R06_ACTIVE) == str(ENTRY_R06_ROOT)
            and ENTRY_R06_ACTIVE.resolve() == ENTRY_R06_ROOT,
            "R06_POLICY_ACTIVE_LINK")
    return {**expected, "receipt_sha256": digest(raw)}

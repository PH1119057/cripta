"""Exact reviewed Stage-B ownership of historical source delta.

The reviewed source-only rails are not a runtime exemption: their immutable
Git blobs and non-reachability from the running data/control paths are
rechecked. Unknown executable, SQL, shared ABI and changed review blobs
remain fail closed. No production mutation.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

from bybit_workbench.component_identity_planner import (
    PathObservation,
    canonical,
    digest,
    git_blob,
    git_read,
    is_non_runtime_exact,
    observe_management_closure,
    plan_verified_delta,
    read_root_file,
    require,
)
from bybit_workbench.gateway_live_components import (
    ENTRY_R06_ROOT,
    ENTRY_R06_WORKER,
    EXIT_ROOT,
    GLOBAL,
    GLOBAL_ROOT,
    MARKET_ROOT,
    OBSERVER_ROOT,
    R06_POLICY_COMMIT,
    R06_POLICY_PATHS,
    RELEASE_STATE,
    gid,
    observe_components,
    verify_r06_pair_binding,
)

REVIEW_BASE = "6fc6d6e5e75ce0442a109b5160168f3a689385d1"
CONTRACT = Path(__file__).with_name("gateway_compatibility_865.json")
ROOTS = {"GLOBAL_RUNTIME": GLOBAL_ROOT, "MARKET_SOURCE": MARKET_ROOT,
         "OBSERVER": OBSERVER_ROOT, "EXIT": EXIT_ROOT}
MARKET_DATA = "src/bybit_workbench/market_data/"
INDEX_DEF = (
    "CREATE INDEX ix_account_state_generations_proven_terminal_account_started "
    "ON runtime.account_state_generations USING btree "
    "(trading_account_id, account_connector_id, started_at DESC, generation_id DESC) "
    "WHERE ((identity_status = 'PROVEN'::text) AND "
    "(state = ANY (ARRAY['COMPLETE'::text, 'FAILED'::text])))"
)


def git_delta(source: Path, head: str) -> dict[str, str]:
    git_read(source, "merge-base", "--is-ancestor", GLOBAL, head)

    def tree_blob(tree: str, raw: bytes) -> bytes:
        item = git_read(source, "ls-tree", "-z", tree, "--", raw.decode())
        parts = item.split(b"\t", 1)
        require(len(parts) == 2 and parts[1] == raw + b"\0", "DELTA_TREE_PATH:" + raw.decode())
        mode, kind, blob = parts[0].decode().split()
        require(mode in ("100644", "100755") and kind == "blob",
                "DELTA_TREE_TYPE:" + raw.decode())
        return blob.encode()

    raw_delta = git_read(
        source, "diff", "--no-renames", "--name-status", "-z", GLOBAL, head, "--"
    )
    fields = raw_delta.split(b"\0")
    require(fields[-1] == b"", "DELTA_STATUS_FORMAT")
    fields.pop()
    require(len(fields) % 2 == 0, "DELTA_STATUS_FORMAT")
    result = {}
    for status, raw in zip(fields[::2], fields[1::2], strict=True):
        path = raw.decode()
        require(status in {b"A", b"D", b"M", b"T"} and bool(raw), "DELTA_STATUS:" + path)
        if status == b"D":
            result[path] = tree_blob(GLOBAL, raw).decode()
            require(git_read(source, "ls-tree", "-z", head, "--", path) == b"",
                    "DELTA_DELETION_NOT_ABSENT:" + path)
        else:
            result[path] = tree_blob(head, raw).decode()
    return result


def reachable_mentions(names: set[str], *, gateway_root: Path | None = None) -> set[str]:
    """Conservative named-import and dynamic-path reference inventory.

    All active src trees and application entrypoint directories are searched,
    including string literals used in importlib/subprocess. Release tooling
    is outside those loaded roots; the fixed management unit must be inactive.
    A reference in the candidate Gateway proof module is evidence data, not an
    invocation; the contract JSON is not an executable module.
    """
    if not names:
        return set()
    regex = re.compile(r"\b(?:" + "|".join(re.escape(n) for n in sorted(names)) + r")\b")
    hits = set()
    roots = list(ROOTS.values())
    if gateway_root is not None:
        roots.append(gateway_root)
    for root in roots:
        for sub in ("src", "operations/connectivity", "operations/dashboard",
                    "operations/monitoring", "operations/implementation"):
            for p in (root / sub).rglob("*.py"):
                if root == gateway_root and p.name == Path(__file__).name:
                    continue
                for match in regex.finditer(p.read_text(encoding="utf-8")):
                    hits.add(match.group(0))
    return hits


def literal_runtime_paths(paths: set[str], *, gateway_root: Path | None = None) -> set[str]:
    """Detect literal non-Python path dependencies, including basename use.

    Exclude only literals inside the known classification declarations, not
    actual file operations or other references in those same modules.
    """
    names = {p: (p, Path(p).name) for p in paths if Path(p).suffix in {".md", ".txt"}}
    hits: set[str] = set()
    scanned: set[tuple[str, str]] = set()
    for root in (*ROOTS.values(), *((gateway_root,) if gateway_root else ())):
        for sub in ("src", "operations/connectivity", "operations/dashboard",
                    "operations/monitoring", "operations/implementation"):
            for file in (root / sub).rglob("*.py"):
                raw = file.read_bytes()
                relative = file.relative_to(root).as_posix()
                key = (relative, digest(raw))
                if key in scanned:
                    continue
                scanned.add(key)
                tree = ast.parse(raw)
                classification: set[int] = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign):
                        allowed = {
                            "src/bybit_workbench/component_identity_planner.py":
                                {"NON_RUNTIME_EXACT"},
                            "src/bybit_workbench/source_live_identity.py":
                                {"DOCUMENTARY_EXACT"},
                            "operations/dashboard/app.py": {"non_trading_root_files"},
                        }.get(relative, set())
                        value = node.value
                        if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                                and value.func.id == "frozenset" and len(value.args) == 1
                                and not value.keywords):
                            value = value.args[0]
                        literal_container = isinstance(value, (ast.Set, ast.Tuple, ast.List))
                        if (literal_container and isinstance(value, (ast.Set, ast.Tuple, ast.List))
                                and all(isinstance(v, ast.Constant) and isinstance(v.value, str)
                                        for v in value.elts)
                                and any(isinstance(t, ast.Name) and t.id in allowed
                                        for t in node.targets)):
                            classification.update(id(n) for n in ast.walk(value))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                        continue
                    if id(node) in classification:
                        continue
                    for path, literals in names.items():
                        if any(s in node.value for s in literals):
                            hits.add(path)
    return hits


def verify_abi(contract: dict[str, Any], identities: dict[str, Any], *,
               gateway_root: Path | None) -> str:
    """Exact installed matrix, producer-only reachability and observed ABI receipt."""
    matrix = contract["shared_modules"]
    for name, row in matrix.items():
        for owner, expected in row["sha256"].items():
            path = MARKET_DATA + name
            require(digest((ROOTS[owner] / path).read_bytes()) == expected,
                    "SHARED_MODULE_INCOMPATIBLE:" + owner + ":" + name)
            if owner != "GLOBAL_RUNTIME":
                require(identities[owner]["source_files"].get(path) == expected,
                        "SHARED_MODULE_UNATTESTED:" + owner + ":" + name)
    if gateway_root is not None:
        for name, row in matrix.items():
            require(digest((gateway_root / (MARKET_DATA + name)).read_bytes()) ==
                    row["sha256"]["OBSERVER"], "GATEWAY_SHARED_ABI:" + name)
    # The four producer-only functions have no external consumers. Check
    # exact installed source call sites rather than executing unused old code.
    producer_names = set(contract["producer_only_symbols"])
    rx = re.compile(r"\b(?:" + "|".join(sorted(producer_names)) + r")\b")
    allowed_modules = {"market_publication.py", "public_closed_candle_refs.py",
                       "publication_compact_refs.py", "public_source_second_store.py",
                       "native_public_trade_source.py", "public_market_source_union_capture.py"}
    for root in (*ROOTS.values(), *((gateway_root,) if gateway_root else ())):
        for sub in ("src", "operations/connectivity", "operations/monitoring",
                    "operations/dashboard", "operations/implementation"):
            for p in (root / sub).rglob("*.py"):
                if p.name in allowed_modules or p.name == Path(__file__).name:
                    continue
                require(rx.search(p.read_text(encoding="utf-8")) is None,
                        "PRODUCER_ONLY_REACHABLE:" + str(p))
    receipt = contract["observed_integration"]
    require(receipt["state"] == "PASS" and receipt["reader_versions"] == 4
            and receipt["reader_closed_scopes"] == 10
            and receipt["producer_closed_refs"] == 15
            and receipt["producer_compact_source_seconds"] == {"PUBLIC_TRADE": 5, "TICKER": 5},
            "SHARED_ABI_RECEIPT")
    return digest(canonical({"matrix": matrix, "receipt": receipt}))


def verify_index() -> str:
    import psycopg  # type: ignore[import-not-found]

    with psycopg.connect("dbname=cripta user=cripta",
                         options="-c default_transaction_read_only=on "
                                 "-c statement_timeout=3000 -c lock_timeout=1000") as db:
        require(db.execute("SHOW transaction_read_only").fetchone() == ("on",),
                "MIGRATION_READONLY_ACTOR")
        row = db.execute(
            "SELECT pg_get_indexdef(indexrelid),indisvalid,indisready,indislive "
            "FROM pg_index WHERE indexrelid=to_regclass("
            "'runtime.ix_account_state_generations_proven_terminal_account_started')"
        ).fetchone()
        require(row == (INDEX_DEF, True, True, True), "MIGRATION_INDEX_IDENTITY")
        db.rollback()
    return digest(INDEX_DEF.encode())


def observe_delta(*, source: Path, head: str,
                  gateway_root: Path | None = None,
                  gateway_files: dict[str, str] | None = None,
                  gateway_manifest_digest: str | None = None,
                  gateway_commit: str | None = None) -> dict[str, Any]:
    """Actual observations -> one planner; no flags for ignored runtime paths."""
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    require(contract["review_base"] == REVIEW_BASE, "REVIEW_BASE_DRIFT")
    require(git_read(source, "status", "--porcelain=v1", "--untracked-files=all") == b"",
            "SOURCE_WORKTREE_DIRTY")
    require(git_read(source, "rev-parse", "HEAD").decode().strip() == head,
            "SOURCE_HEAD_DRIFT")
    remote = git_read(source, "ls-remote", "origin", "refs/heads/main").decode().split()
    require(len(remote) == 2 and remote[0] == head, "REMOTE_SOURCE_IDENTITY_DRIFT")
    delta = git_delta(source, head)
    management_commit, management = observe_management_closure(
        source=source, head=head, release_state=RELEASE_STATE)
    identities = observe_components()
    abi = verify_abi(contract, identities, gateway_root=gateway_root)
    observations = {p: o for p, o in management.items() if p in delta}
    reviewed = {}
    declared = contract["source_only"]
    names = {Path(p).stem for p in declared if p.endswith(".py")}
    # Existing application modules must not invoke the inactive release rails.
    hits = reachable_mentions(names, gateway_root=gateway_root)
    for path, row in declared.items():
        if path not in delta or delta[path] != row["blob"]:
            continue
        if Path(path).stem in hits:
            continue
        reviewed_commit = row.get("reviewed_commit", REVIEW_BASE)
        require(reviewed_commit == REVIEW_BASE or (
            path == "operations/infrastructure/component_release_observer_dispatch_expiry_865.py"
            and reviewed_commit == "278953b47024322628a37eaafb311b211f7f3897"),
            "REVIEWED_SOURCE_RAIL_COMMIT:" + path)
        raw = git_read(source, "show", reviewed_commit + ":" + path)
        require(git_blob(raw) == row["blob"], "REVIEWED_SOURCE_BLOB:" + path)
        reviewed[path] = row["blob"]
    for path, owner in contract["component_paths"].items():
        if path not in delta:
            continue
        record = identities[owner]
        raw = git_read(source, "show", head + ":" + path)
        expected = digest(raw)
        require(git_blob(raw) == delta[path] and record["source_files"].get(path) == expected,
                "COMPONENT_SOURCE_DELTA:" + path)
        observations[path] = PathObservation(delta[path], owner, "COMPONENT_OWNED",
            expected, expected, record["manifest_sha256"],
            abi if path.startswith(MARKET_DATA) else None)
    for path, blob in contract["migration_paths"].items():
        if path not in delta or delta[path] != blob:
            continue
        raw = git_read(source, "show", REVIEW_BASE + ":" + path)
        require(git_blob(raw) == blob, "MIGRATION_SOURCE_BLOB")
        index = verify_index()
        observations[path] = PathObservation(blob, "POSTGRESQL_INDEX", "COMPONENT_OWNED",
                                             digest(raw), digest(raw), index)
    if "operations/dashboard/index.html" in delta:
        path = "operations/dashboard/index.html"
        marker = RELEASE_STATE / "DASHBOARD_UI_DEPLOY.json"
        marker_raw = read_root_file(marker, gid=gid(), mode=0o640)
        row = json.loads(marker_raw)
        current = Path("/srv/cripta/dashboard-ui/current")
        raw = git_read(source, "show", head + ":" + path)
        sha = digest(raw)
        ui = (current / "DASHBOARD_UI_COMMIT").read_text().strip()
        require(ui == (RELEASE_STATE / "DASHBOARD_UI_COMMIT").read_text().strip()
                == row["dashboard_ui_commit"] and sha == row["html_live_sha256"]
                == row["html_source_sha256"] == digest((current / "index.html").read_bytes())
                and git_blob(raw) == delta[path], "DASHBOARD_PRESENTATION_ATTESTATION")
        observations[path] = PathObservation(delta[path], "DASHBOARD_PRESENTATION",
            "COMPONENT_OWNED", sha, sha, digest(marker_raw))
    if gateway_root is not None:
        require(gateway_files is not None and gateway_manifest_digest is not None
                and gateway_commit is not None, "GATEWAY_ATTESTATION_MISSING")
        assert gateway_files is not None and gateway_manifest_digest is not None
        entry_paths = R06_POLICY_PATHS | {ENTRY_R06_WORKER}
        if entry_paths & set(delta):
            require(entry_paths.issubset(delta), "R06_POLICY_DELTA_INCOMPLETE")
            assert gateway_manifest_digest is not None
            pair = verify_r06_pair_binding(
                source=source, gateway_root=gateway_root, gateway_files=gateway_files,
                gateway_manifest_sha256=gateway_manifest_digest,
                contract=contract["entry_r06_policy"], consumers=identities)
            for path in sorted(R06_POLICY_PATHS):
                raw = git_read(source, "show", head + ":" + path)
                expected = digest(raw)
                require(git_blob(raw) == delta[path]
                        and pair["compatibility"]["files"][path] == expected,
                        "R06_POLICY_SOURCE_DELTA:" + path)
                observations[path] = PathObservation(
                    delta[path], "ENTRY_R06", "COMPONENT_OWNED", expected, expected,
                    pair["entry_manifest_sha256"], pair["receipt_sha256"])
            worker = contract["entry_worker"]
            raw = git_read(source, "show", head + ":" + ENTRY_R06_WORKER)
            expected = digest(raw)
            require(worker == {"path": ENTRY_R06_WORKER, "sha256": expected}
                    and raw == git_read(source, "show", R06_POLICY_COMMIT + ":" + ENTRY_R06_WORKER)
                    and git_blob(raw) == delta[ENTRY_R06_WORKER]
                    and digest((ENTRY_R06_ROOT / ENTRY_R06_WORKER).read_bytes()) == expected,
                    "R06_POLICY_WORKER_BYTES")
            observations[ENTRY_R06_WORKER] = PathObservation(
                delta[ENTRY_R06_WORKER], "ENTRY_R06", "COMPONENT_OWNED",
                expected, expected, pair["entry_manifest_sha256"], pair["receipt_sha256"])
        for path in contract["gateway_owned_paths"]:
            if path not in delta:
                continue
            raw = git_read(source, "show", head + ":" + path)
            expected = digest(raw)
            require(git_blob(raw) == delta[path] and gateway_files.get(path) == expected,
                    "GATEWAY_SOURCE_DELTA:" + path)
            observations[path] = PathObservation(delta[path], "GATEWAY", "COMPONENT_OWNED",
                expected, expected, gateway_manifest_digest)
    # A documentary/test path mentioned by actual runtime is not exempt.
    nonruntime = {p for p in delta if is_non_runtime_exact(p) or p in reviewed}
    nonruntime_stems = {Path(p).stem for p in nonruntime if p.endswith(".py")}
    runtime_hits = reachable_mentions(nonruntime_stems, gateway_root=gateway_root)
    literal_hits = literal_runtime_paths(nonruntime, gateway_root=gateway_root)
    deps = frozenset(p for p in nonruntime if Path(p).stem in runtime_hits or p in literal_hits)
    rows = plan_verified_delta(delta, observations=observations,
                               runtime_dependencies=deps, reviewed_source_only=reviewed)
    return {"source_head": head, "management_commit": management_commit,
            "global_cohort": GLOBAL, "gateway_commit": gateway_commit,
            "gateway_root": str(gateway_root) if gateway_root else None,
            "component_identities": {k: {a: b for a, b in v.items() if a != "source_files"}
                                     for k, v in identities.items()},
            "abi_sha256": abi, "rows": rows,
            "unknown": tuple(r.path for r in rows if r.ownership == "UNKNOWN")}

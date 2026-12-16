"""Fixed internal PostgreSQL peer for the existing Release Controller.

The reviewed controller loads these exact modules from Git and invokes only
the local postgres OS actor. No external CLI, supplied SQL, DSN, database name,
credentials, paths or executable arguments are accepted by the protocol.
Root owns receipts; the child owns bounded registry transactions under the
NOLOGIN registry writer role. A transport failure is not a rollback receipt.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from typing import Any

from bybit_workbench.component_compatibility_registry import (
    ActiveSelection,
    ComponentRelease,
    ContractRange,
    ContractVersion,
    ProvidedContract,
    RequiredContract,
)
from component_registry_receipts import canonical, parse
from component_registry_writer import (
    RegistryBackend,
    RegistryDatabase,
    RegistryObservation,
    RegistryPlan,
    RegistryWriteBlocked,
    build_plan,
    plan_admission,
    plan_lineage,
)

_MODULES = (
    "bybit_workbench.component_compatibility_registry",
    "component_registry_receipts",
    "component_registry_writer",
    "component_registry_peer",
)
_MAX_REQUEST = 4 * 1024 * 1024
_CODE = re.compile(r"[A-Z0-9_]{1,120}\Z")
_ACTIONS = frozenset({"OBSERVE", "ACTIVE_PLAN", "PREPARE", "VERIFY", "ACTIVATE"})


def _need(ok: bool, code: str) -> None:
    if not ok:
        raise RegistryWriteBlocked("COMPONENT_REGISTRY_PEER_" + code)


def _bounded(raw: bytes) -> dict[str, Any]:
    _need(isinstance(raw, bytes) and 0 < len(raw) <= _MAX_REQUEST, "BOUNDS")
    return parse(raw)


def _generation(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 512
            and not any(ch.isspace() or ord(ch) < 32 for ch in value))


def wire_plan(plan: RegistryPlan) -> dict[str, Any]:
    return {
        "generation_id": plan.generation_id,
        "previous_generation": plan.previous_generation,
        "rollback_of": plan.rollback_of,
        "releases": [list(row[:5]) for row in plan.releases],
        "contracts": [list(row) for row in plan.contracts],
        "installed_at": {row[0]: row[2].isoformat() for row in plan.members},
        "index": parse(plan.index),
        **({"admission": admission} if (admission := plan_admission(plan)) else {}),
        **({"lineage": lineage} if (lineage := plan_lineage(plan)) else {}),
    }


def decode_plan(value: object) -> RegistryPlan:
    """Recompute every derived resolution, manifest and receipt digest."""
    _need(isinstance(value, dict), "PLAN_FORMAT")
    assert isinstance(value, dict)
    keys = {"generation_id", "previous_generation", "rollback_of",
            "releases", "contracts", "installed_at", "index"}
    _need(keys <= set(value) <= keys | {"admission", "lineage"}
          and isinstance(value.get("lineage", {}), dict)
          and isinstance(value.get("admission", {}), dict)
          and all(isinstance(v, dict) for v in value.get("admission", {}).values())
          and _generation(value["generation_id"])
          and all(value[k] is None or _generation(value[k])
                  for k in ("previous_generation", "rollback_of"))
          and isinstance(value["releases"], list) and isinstance(value["contracts"], list)
          and isinstance(value["installed_at"], dict), "PLAN_FORMAT")
    try:
        generation = value["generation_id"]
        releases = []
        for row in value["releases"]:
            _need(isinstance(row, list) and len(row) == 5, "PLAN_RELEASE")
            releases.append(ComponentRelease(*row))
        provided, required = [], []
        for row in value["contracts"]:
            _need(isinstance(row, list) and len(row) == 11, "PLAN_CONTRACT")
            if row[3] == "PROVIDES":
                provided.append(ProvidedContract(
                    row[0], row[1], row[4], ContractVersion.parse(row[5]), row[9],
                ))
            elif row[3] == "REQUIRES":
                required.append(RequiredContract(
                    row[0], row[1], row[2], row[8], row[4],
                    ContractRange(ContractVersion.parse(row[6]),
                                  ContractVersion.parse(row[7])), row[9], row[10],
                ))
            else:
                raise RegistryWriteBlocked("COMPONENT_REGISTRY_PEER_CONTRACT_DIRECTION")
        plan = build_plan(
            generation_id=generation, previous_generation=value["previous_generation"],
            rollback_of=value["rollback_of"],
            # The trusted controller supplies attested candidate identities.
            # The peer independently recomputes the graph, not physical evidence.
            selected=tuple(ActiveSelection(generation, r, generation, r) for r in releases),
            provided=tuple(provided), required=tuple(required),
            installed_at={k: datetime.fromisoformat(v) for k, v in value["installed_at"].items()},
            admission=value.get("admission"), lineage=value.get("lineage"),
        )
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise RegistryWriteBlocked("COMPONENT_REGISTRY_PEER_PLAN_FORMAT") from exc
    _need(canonical(wire_plan(plan)) == canonical(value), "PLAN_DERIVATION_DRIFT")
    return plan


def serve_request(raw: bytes, database: RegistryBackend) -> bytes:
    request = _bounded(raw)
    op = request.get("op")
    _need(type(request.get("schema")) is int and request["schema"] == 1
          and isinstance(op, str) and op in _ACTIONS, "REQUEST_OPERATION")
    if op == "OBSERVE":
        _need(set(request) == {"schema", "op", "generation_id"}
              and _generation(request["generation_id"]), "REQUEST_SCOPE")
        observation = database.observe(request["generation_id"])
        result: Any = {
            "active": parse(observation.active) if observation.active is not None else None,
            "candidate": observation.candidate,
            "activation_evidence": observation.activation_evidence,
        }
    elif op == "ACTIVE_PLAN":
        _need(set(request) == {"schema", "op", "expected_index"}
              and isinstance(request["expected_index"], dict), "REQUEST_SCOPE")
        result = wire_plan(database.active_plan(canonical(request["expected_index"])))
    else:
        _need(set(request) == {"schema", "op", "plan", "previous_index"}, "REQUEST_SCOPE")
        plan = decode_plan(request["plan"])
        previous = request["previous_index"]
        _need(previous is None or isinstance(previous, dict), "PREVIOUS_INDEX")
        before = canonical(previous) if previous is not None else None
        if op == "PREPARE":
            result = database.prepare(plan, before)
        elif op == "VERIFY":
            database.verify_candidate(plan, before)
            result = "VERIFIED"
        else:
            database.activate(plan, before)
            result = "COMMITTED"
    return canonical({"schema": 1, "op": op, "status": "PASS", "result": result})


class RegistryPeer:
    """Root-side typed backend; runner is the fixed reviewed local peer."""

    def __init__(self, runner: Callable[[bytes], bytes]):
        self.runner = runner

    def _call(self, op: str, **fields: Any) -> Any:
        raw = canonical({"schema": 1, "op": op, **fields})
        _need(len(raw) <= _MAX_REQUEST, "REQUEST_BOUNDS")
        reply = _bounded(self.runner(raw))
        if reply.get("status") == "BLOCKED":
            code = reply.get("code")
            _need(set(reply) == {"schema", "status", "code"}
                  and type(reply["schema"]) is int and reply["schema"] == 1
                  and isinstance(code, str) and _CODE.fullmatch(code) is not None,
                  "ERROR_FORMAT")
            raise RegistryWriteBlocked("COMPONENT_REGISTRY_PEER_" + code)
        _need(set(reply) == {"schema", "op", "status", "result"}
              and type(reply["schema"]) is int and reply["schema"] == 1
              and reply["op"] == op and reply["status"] == "PASS", "RESPONSE_IDENTITY")
        return reply["result"]

    def observe(self, generation_id: str) -> RegistryObservation:
        result = self._call("OBSERVE", generation_id=generation_id)
        _need(isinstance(result, dict)
              and set(result) == {"active", "candidate", "activation_evidence"},
              "OBSERVATION_FORMAT")
        active, candidate, evidence = (result[k] for k in
                                       ("active", "candidate", "activation_evidence"))
        _need((active is None or isinstance(active, dict))
              and (candidate is None or isinstance(candidate, list) and len(candidate) == 3)
              and isinstance(evidence, list) and all(isinstance(e, dict) for e in evidence),
              "OBSERVATION_FORMAT")
        return RegistryObservation(canonical(active) if active is not None else None,
                                   tuple(candidate) if candidate is not None else None,
                                   tuple(evidence))

    def active_plan(self, expected: bytes) -> RegistryPlan:
        plan = decode_plan(self._call("ACTIVE_PLAN", expected_index=parse(expected)))
        _need(plan.index == expected, "ACTIVE_PLAN_DRIFT")
        return plan

    def _plan(self, op: str, plan: RegistryPlan, previous: bytes | None) -> Any:
        return self._call(op, plan=wire_plan(plan),
                          previous_index=parse(previous) if previous is not None else None)

    def prepare(self, plan: RegistryPlan, previous: bytes | None) -> str:
        result = self._plan("PREPARE", plan, previous)
        _need(result in ("PREPARED", "ALREADY_PREPARED"), "PREPARE_RESULT")
        return result

    def verify_candidate(self, plan: RegistryPlan, previous: bytes | None) -> None:
        _need(self._plan("VERIFY", plan, previous) == "VERIFIED", "VERIFY_RESULT")

    def activate(self, plan: RegistryPlan, previous: bytes | None) -> None:
        _need(self._plan("ACTIVATE", plan, previous) == "COMMITTED", "ACTIVATE_RESULT")


def serve_local_peer() -> int:
    """Only the fixed local postgres actor, launched by reviewed controller code."""
    import pwd

    try:
        _need(sys.platform == "linux" and os.geteuid() == pwd.getpwnam("postgres").pw_uid,
              "OS_ACTOR")
        import psycopg

        raw = sys.stdin.buffer.read(_MAX_REQUEST + 1)
        _bounded(raw)
        with psycopg.connect(
            host="/var/run/postgresql", port=5432, dbname="cripta", user="postgres",
            connect_timeout=5, passfile="/dev/null", autocommit=True,
            options="-c statement_timeout=20000 -c lock_timeout=3000",
        ) as db:
            identity = db.execute(
                "SELECT current_user,session_user,current_database(),"
                "inet_server_addr() IS NULL,pg_is_in_recovery(),"
                "current_setting('server_version_num')::int,current_setting('data_directory')"
            ).fetchone()
            _need(identity is not None and identity[:5] == (
                "postgres", "postgres", "cripta", True, False,
            ) and 160000 <= identity[5] < 170000
                  and identity[6] == "/var/lib/postgresql/16/main", "DB_IDENTITY")
            result = serve_request(raw, RegistryDatabase(db, expected_database="cripta"))
        sys.stdout.buffer.write(result)
        sys.stdout.buffer.flush()
        return 0
    except RegistryWriteBlocked as exc:
        code = str(exc)
        safe = code if _CODE.fullmatch(code) else "TYPED_BLOCKED"
    except Exception as exc:
        # No SQL text, credentials or connection diagnostics in the transport.
        sqlstate = getattr(exc, "sqlstate", None)
        safe = "DB_SQLSTATE_" + sqlstate if (
            isinstance(sqlstate, str) and re.fullmatch("[A-Z0-9]{5}", sqlstate)
        ) else "DB_OR_TRANSPORT_OUTCOME_UNVERIFIED"
    sys.stdout.buffer.write(canonical({"schema": 1, "status": "BLOCKED", "code": safe}))
    sys.stdout.buffer.flush()
    return 0


def verified_peer_program(sources: tuple[tuple[str, bytes], ...]) -> str:
    """Build the fixed child program only from the controller's verified Git blobs."""
    _need(tuple(name for name, _ in sources) == _MODULES, "MODULE_SCOPE")
    _need(all(isinstance(data, bytes) and 0 < len(data) <= 1024*1024
              for _, data in sources), "MODULE_BOUNDS")
    program = (
        "import sys,types\n"
        "for name,data in " + repr(sources) + ":\n"
        " if name in sys.modules: raise RuntimeError('REGISTRY_IMPORT_DRIFT')\n"
        " m=types.ModuleType(name); m.__file__='<verified-registry:'+name+'>'\n"
        " sys.modules[name]=m; exec(compile(data,m.__file__,'exec'),m.__dict__)\n"
        "raise SystemExit(sys.modules['component_registry_peer'].serve_local_peer())\n"
    )
    _need(len(program.encode("utf-8")) < 120*1024, "PROGRAM_BOUNDS")
    compile(program, "<verified-registry-peer>", "exec")
    return program


def local_runner(sources: tuple[tuple[str, bytes], ...]) -> Callable[[bytes], bytes]:
    """No caller-selected commands. Root service supplies only fixed source closure."""
    _need(sys.platform == "linux" and os.geteuid() == 0, "CONTROLLER_ACTOR")
    program = verified_peer_program(sources)

    def run(raw: bytes) -> bytes:
        _bounded(raw)
        try:
            result = subprocess.run(
                ["/usr/sbin/runuser", "-u", "postgres", "--", "/usr/bin/python3",
                 "-I", "-B", "-c", program],
                input=raw, capture_output=True, cwd="/", timeout=60, check=False,
                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8",
                     "LC_ALL": "C.UTF-8"},
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RegistryWriteBlocked("COMPONENT_REGISTRY_PEER_OUTCOME_UNKNOWN") from exc
        _need(result.returncode == 0 and 0 < len(result.stdout) <= _MAX_REQUEST,
              "OUTCOME_UNKNOWN")
        return result.stdout

    return run

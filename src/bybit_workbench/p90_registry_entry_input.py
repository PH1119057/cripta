"""Entry MAIN/SUB: actual runtime handoff to directed R06 input.

Same financial promotion owner and immutable baseline/ARM/slot/R07 logic.
Refresh authenticated selection at the control-plane heartbeat, then verify
the local selection fence at each R06 use. No legacy fallback, hot-path
registry SQL, credential discovery, or runtime registry mutation.
"""
from __future__ import annotations

import grp
import hashlib
import json
import os
import re
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .component_compatibility_registry import ComponentRelease, ResolutionState
from .component_identity_planner import read_root_file
from .component_registry_runtime import (
    RuntimeReceiptReader,
    RuntimeRegistryBlocked,
    RuntimeSelection,
)
from .gateway_dependency_binding import verify_loaded
from .p90_component_contracts import declared_requirements
from .p90_r06_directed_input import (
    DirectedCheckpointBlocked,
    DirectedCheckpointInput,
    read_directed_checkpoint,
)
from .universal_entry.p90l90_legacy_strategy import MAIN_ID, SUB_ID
from .universal_entry.r06_financial_promotion import R06FinancialPromotionBlocked

_COMPONENT_ROOT = Path("/srv/cripta/components")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_ENTRY = "operations/connectivity/universal_entry_consumer.py"
_CREDENTIAL = "registry-reader-password"
# Versioned candidate unit delivery contract (no secret provisioning).
ENTRY_READER_CREDENTIAL_DELIVERY = "SYSTEMD_ENCRYPTED_ROLE_V1"
_MAX_SELECTION_AGE = 5.0


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeRegistryBlocked("BLOCKED_INPUT_CONTRACT:REGISTRY_" + reason)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def loaded_entry_release(component: str, entrypoint: Path, *, gid: int) -> ComponentRelease:
    """Attest own immutable artifact and loaded sealed dependency, not receipt claims."""
    _need(component in ("ENTRY_MAIN", "ENTRY_SUB"), "ENTRY_SCOPE")
    root = entrypoint.parents[2]
    _need(entrypoint == root / _ENTRY and root.parent ==
          _COMPONENT_ROOT / component.lower() / "releases"
          and _SHA.fullmatch(root.name) is not None, "ENTRY_ROOT")
    for path in (*reversed(root.parents), root):
        info = path.lstat()
        _need(path.resolve() == path and stat.S_ISDIR(info.st_mode)
              and info.st_uid == 0 and not info.st_mode & 0o022, "ENTRY_ROOT_PROTECTION")
    raw = read_root_file(root / "COMPONENT_MANIFEST.json", gid=gid, mode=0o440)
    body = json.loads(raw)
    _need(isinstance(body, dict) and body.get("schema") == 1
          and body.get("component") == component and body.get("source_commit") == root.name
          and body.get("entrypoint") == str(entrypoint), "ENTRY_MANIFEST")
    closure = body.get("dependency_digest")
    _need(isinstance(closure, str) and _DIGEST.fullmatch(closure) is not None,
          "ENTRY_DEPENDENCY")
    _need(read_root_file(root / "INSTALLED_COMMIT", gid=gid, mode=0o440) ==
          (root.name + "\n").encode("ascii")
          and _digest(read_root_file(entrypoint, gid=gid, mode=0o440)) ==
          body.get("source_sha256"), "ENTRY_SOURCE_IDENTITY")
    sources = body.get("local_sources")
    _need(isinstance(sources, dict), "ENTRY_SOURCE_INVENTORY")
    relative = Path(__file__).relative_to(root).as_posix()
    _need(sources.get(relative) == _digest(read_root_file(Path(__file__), gid=gid, mode=0o440)),
          "ENTRY_READER_SOURCE_IDENTITY")
    dependency = _COMPONENT_ROOT / "dependencies" / closure
    site = dependency / "usr/lib/python3.12/site-packages"
    _need(Path.cwd() == root and Path(sys.executable) == dependency / "usr/bin/python"
          and Path(sys.prefix).resolve() == dependency / "usr"
          and Path(sys.base_prefix).resolve() == dependency / "usr"
          and bool(sys.flags.no_site and sys.flags.safe_path and sys.flags.dont_write_bytecode)
          and os.environ.get("PYTHONPATH") == str(root / "src") + ":" + str(site)
          and all(Path(p).is_absolute() and (
              Path(p).is_relative_to(root) or Path(p).is_relative_to(dependency)
          ) for p in sys.path)
          and os.environ.get("CRIPTA_RELEASE_COMMIT") == root.name, "ENTRY_LOADED_IDENTITY")
    # Existing sealed ELF verifier; it reads only our own process mappings.
    verify_loaded(closure, os.getpid())
    artifact = _digest(raw)
    identity = _digest(json.dumps([component, root.name, artifact, closure],
                                  separators=(",", ":")).encode("ascii"))
    return ComponentRelease(component, "artifact-" + identity, root.name, artifact, closure)


def service_password(unit: str, role: str) -> str:
    """Read only the exact systemd-delivered reader credential, never an env secret.

    Actual LoadCredential binding and database authentication must be
    provisioned and admitted by the release controller before deployment.
    """
    allowed = {
        "cripta_registry_entry_main": {"cripta-universal-entry-consumer.service"},
        "cripta_registry_entry_sub": {
            "cripta-universal-entry-consumer@ta-853ac5fcd58185697396d33cd57459fa.service",
        },
        "cripta_registry_gateway": {
            "cripta-dashboard.service", "cripta-gateway-prearm@evidence.service",
        },
    }
    _need(unit in allowed.get(role, set()), "SECRET_ROLE")
    return _read_unit_password(unit)


def preflight_password(component: str, role: str) -> str:
    """Only a fixed controller-owned transient probe may read its own credential.

    This does not broaden service_password or permit an arbitrary unit, role,
    file or caller-provided secret. The exact cgroup is checked by the same
    reader as the actual service.
    """
    expected = {
        "ENTRY_MAIN": ("cripta-entry-registry-preflight-main.service",
                       "cripta_registry_entry_main"),
        "ENTRY_SUB": ("cripta-entry-registry-preflight-sub.service",
                      "cripta_registry_entry_sub"),
    }.get(component)
    _need(expected is not None and expected[1] == role, "SECRET_PREFLIGHT_ROLE")
    assert expected is not None
    return _read_unit_password(expected[0])


def _read_unit_password(unit: str) -> str:
    directory = Path("/run/credentials") / unit
    _need(os.environ.get("CREDENTIALS_DIRECTORY") == str(directory), "SECRET_SCOPE")
    cgroup = Path("/proc/self/cgroup").read_text()
    _need(any(line.rsplit("/", 1)[-1] == unit for line in cgroup.splitlines()), "SECRET_UNIT")
    path = directory / _CREDENTIAL
    _need(path.resolve() == path, "SECRET_PATH")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        _need(stat.S_ISREG(st.st_mode) and st.st_uid in (0, os.geteuid())
              and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o400
              and 32 <= st.st_size <= 1024, "SECRET_METADATA")
        raw = handle.read(1025)
        _need(len(raw) == st.st_size, "SECRET_SIZE")
    return raw.decode("ascii")


class EntryCheckpointReader:
    """One Entry process's online selection; a blocked lane never uses legacy."""

    def __init__(
        self, *, component: str, identity: Callable[[], ComponentRelease],
        reader: RuntimeReceiptReader, password: Callable[[str], str],
    ):
        self.component = component
        self._identity = identity
        self._reader = reader
        self._password = password
        self._release: ComponentRelease | None = None
        self._selection: RuntimeSelection | None = None
        self._verified_at = 0.0
        self.reason = "BLOCKED_INPUT_CONTRACT:REGISTRY_NOT_READY"

    @classmethod
    def production(
        cls, *, account_kind: str, account: str, entrypoint: Path,
    ) -> EntryCheckpointReader:
        _need(account_kind in ("MAIN", "SUB"), "ENTRY_SCOPE")
        component = "ENTRY_" + account_kind
        unit = ("cripta-universal-entry-consumer.service" if account_kind == "MAIN"
                else "cripta-universal-entry-consumer@" + account + ".service")
        gid = grp.getgrnam("cripta").gr_gid
        return cls(component=component,
                   identity=lambda: loaded_entry_release(component, entrypoint, gid=gid),
                   reader=RuntimeReceiptReader.production(reader_gid=gid),
                   password=lambda role: service_password(unit, role))

    def refresh(self) -> bool:
        self._selection = None
        self._verified_at = 0.0
        try:
            if self._release is None:
                self._release = self._identity()
            _need(self._release.component_id == self.component, "ENTRY_SCOPE")
            current = self._reader.read_authenticated_local(
                self._release, approved_password=self._password,
            )
            current.require_online()
            _need(current.release == self._release, "ENTRY_LOADED_IDENTITY")
            for required in declared_requirements(self._release):
                decision = current.resolve(required)
                _need(decision.state == ResolutionState.COMPATIBLE
                      and decision.provider is not None,
                      "ENTRY_INPUT:" + required.requirement_id + ":" + decision.reason)
            directed = DirectedCheckpointInput.from_online_selection(current)
            directed.provider(strategy_id=MAIN_ID if self.component == "ENTRY_MAIN" else SUB_ID,
                              gateway=False)
            self._selection = current
            self._verified_at = time.monotonic()
            self.reason = "READY"
            return True
        except (RuntimeRegistryBlocked, DirectedCheckpointBlocked) as exc:
            self.reason = str(exc)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            # No credential, raw driver diagnostics or arbitrary filesystem text.
            self.reason = "BLOCKED_INPUT_CONTRACT:REGISTRY_ENTRY_IDENTITY_UNVERIFIED"
        return False

    def __call__(
        self, connection: Any, *, bundle: Any, loaded_release_commit: str, lock: bool,
    ) -> tuple[str, int, int, int]:
        try:
            current = self._selection
            _need(current is not None and 0 <= time.monotonic() - self._verified_at
                  <= _MAX_SELECTION_AGE, "ENTRY_SELECTION_STALE")
            assert current is not None
            _need(current.release.source_commit == loaded_release_commit, "ENTRY_COHORT_DRIFT")
            self._reader.assert_current(current)
            directed = DirectedCheckpointInput.from_online_selection(current)
            return read_directed_checkpoint(connection, bundle=bundle, directed=directed, lock=lock)
        except (RuntimeRegistryBlocked, DirectedCheckpointBlocked) as exc:
            self.reason = str(exc)
            self._selection = None
            raise R06FinancialPromotionBlocked(self.reason) from None
        except (OSError, ValueError, KeyError, TypeError):
            self.reason = "BLOCKED_INPUT_CONTRACT:REGISTRY_ENTRY_INPUT_UNVERIFIED"
            self._selection = None
            raise R06FinancialPromotionBlocked(self.reason) from None

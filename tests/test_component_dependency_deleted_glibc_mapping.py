"""Strict original-inode proof for two deleted glibc data mappings."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/infrastructure"))
import component_dependency_closure as dep  # noqa: E402

_LOCALE = "/usr/lib/locale/locale-archive (deleted)"
_GCONV = "/usr/lib/x86_64-linux-gnu/gconv/gconv-modules.cache (deleted)"
_MAGIC = b"\x09\x01\x02\xde"
_GCONV_MAGIC = b"\x24\x03\x01\x20"
_ROOT = Path("/sealed")
_PROC = Path("/proc/123")
_RANGE = "7000-8000"


def _row(path=_LOCALE, perms="r--p", offset="00000000", inode="1521", span=_RANGE):
    return f"{span} {perms} {offset} 08:01 {inode} {path}"


_DEFAULT_MAPPING = _row()


class DeletedGlibcMappingTests(unittest.TestCase):
    def _verify(self, mapping=_DEFAULT_MAPPING, *, magic=_MAGIC, uid=0, gid=0, links=0,
                mode=0o100644, ino=1521, denied=False, actor=0, drift=False,
                link=None, python_present=True, pid_drift=False, external_elf=False):
        loader = f"1000-2000 r-xp 00000000 08:01 101 {_ROOT / dep._LOADER}"
        python = f"3000-4000 r-xp 00000000 08:01 102 {_ROOT / dep._PYTHON}"
        lines = [loader] + ([python] if python_present else [])
        if mapping is not None:
            lines.append(mapping)
        external = Path("/external.so")
        if external_elf:
            lines.append(f"5000-6000 r-xp 00000000 08:01 104 {external}")
        path = mapping.split(maxsplit=5)[5] if mapping is not None else None

        def open_file(name, flags):
            if name == _PROC / "map_files" / _RANGE:
                if denied:
                    raise PermissionError("fixture")
                self.assertFalse(flags & os.O_NOFOLLOW)
                return 3
            self.assertTrue(flags & os.O_NOFOLLOW)
            return {_ROOT / dep._LOADER: 1, _ROOT / dep._PYTHON: 2,
                    external: 4}[name]

        def fdopen(fd, *_args):
            handle = MagicMock()
            handle.__enter__.return_value = handle
            handle.fileno.return_value = fd
            handle.read.return_value = magic if fd == 3 else b"\x7fELF"
            return handle

        def fstat(fd):
            return SimpleNamespace(
                st_mode=mode if fd == 3 else 0o100555, st_uid=uid,
                st_gid=gid, st_nlink=links, st_dev=os.makedev(8, 1),
                st_ino=ino if fd == 3 else 100 + fd,
            )

        def readlink(name):
            if name == _PROC / "exe":
                return str(_ROOT / dep._LOADER)
            self.assertEqual(name, _PROC / "map_files" / _RANGE)
            return path if link is None else link

        with (
            patch.object(dep.os, "geteuid", return_value=actor),
            patch.object(dep.os, "open", side_effect=open_file),
            patch.object(dep.os, "fdopen", side_effect=fdopen),
            patch.object(dep.os, "fstat", side_effect=fstat),
            patch.object(dep.os, "readlink", side_effect=readlink),
            patch.object(dep, "_ticks", side_effect=[9, 10 if pid_drift else 9]),
            patch.object(dep.Path, "resolve", lambda self: self),
            patch.object(dep.Path, "read_text", side_effect=[
                "\n".join(lines), "\n".join(lines[:-1] if drift else lines),
            ]),
        ):
            dep.verify_loaded(_ROOT, 123)

    def test_exact_deleted_data_proof(self):
        self._verify()
        self._verify(_row(_GCONV, "r--s"), magic=_GCONV_MAGIC)

    def test_deleted_mapping_rejects_unproven_identity(self):
        cases = {
            "permission-denied": {"denied": True},
            "wrong-inode": {"ino": 1522},
            "elf-magic": {"magic": b"\x7fELF"},
            "unknown-file": {"mapping": _row("/tmp/arbitrary (deleted)")},
            "exec-mapping": {"mapping": _row(perms="r-xp")},
            "write-mapping": {"mapping": _row(perms="rw-p")},
            "wrong-offset": {"mapping": _row(offset="00001000")},
            "malformed-range": {"mapping": _row(span="../bad")},
            "non-root-actor": {"actor": 107},
            "wrong-owner": {"uid": 107},
            "wrong-group": {"gid": 107},
            "still-linked": {"links": 1},
            "group-writable": {"mode": 0o100664},
            "executable-file": {"mode": 0o100755},
            "wrong-link-target": {"link": "/different (deleted)"},
            "disappeared-mapping": {"drift": True},
            "cross-format": {"magic": _GCONV_MAGIC},
        }
        for name, params in cases.items():
            with (self.subTest(name=name),
                  self.assertRaisesRegex(dep.DependencyClosureBlocked, "DELETED_MAPPING")):
                self._verify(**params)

    def test_existing_elf_and_pid_gates_are_preserved(self):
        self._verify(mapping=None, actor=107)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "LOADED_IDENTITY"):
            self._verify(python_present=False)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "LOADED_IDENTITY"):
            self._verify(pid_drift=True)
        with self.assertRaisesRegex(dep.DependencyClosureBlocked, "EXTERNAL_ELF"):
            self._verify(external_elf=True)


if __name__ == "__main__":
    unittest.main()

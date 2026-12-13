"""Pure controller regression: no real database, service or Unix actor changes."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from operations.infrastructure import component_registry_schema as schema

EXPECTED = "a" * 64
ABSENT = {
    "catalog": {**{k: [] for k in (
        "roles", "memberships", "settings", "default_acl", "relations", "columns",
        "constraints", "indexes", "functions", "triggers", "types", "policies", "rules",
        "effective_schema", "effective_tables", "effective_columns", "effective_functions",
    )}, "schema": None},
    "catalog_sha256": "b" * 64,
    "financial": {"gates": [["mainnet", False]], "permissions": "unchanged", "arms": 0},
}
INSTALLED = {**ABSENT, "catalog_sha256": EXPECTED,
             "catalog": {**ABSENT["catalog"], "schema": ["component_registry"]}}
FORWARD = b"BEGIN;\nSELECT 1;\nCOMMIT;\n"
REVERSE = b"BEGIN;\nSELECT 2;\nCOMMIT;\n"


def request(*, reverse=False, r06=False, preinitial=False):
    if preinitial:
        raw = json.loads(request(reverse=reverse, r06=True))
        raw["operation"] = ("ROLLBACK_R06_PREINITIAL_SCHEMA" if reverse else
                            "INSTALL_R06_PREINITIAL_SCHEMA")
        return schema.canonical(raw)
    return schema.canonical({
        "schema_version": 6,
        "operation": (("ROLLBACK_R06_DIRECTED_SCHEMA" if reverse else
                       "INSTALL_R06_DIRECTED_SCHEMA") if r06 else
                      ("ROLLBACK_COMPONENT_REGISTRY_SCHEMA" if reverse else
                       "INSTALL_COMPONENT_REGISTRY_SCHEMA")),
        "forward_sha256": schema.digest(FORWARD), "reverse_sha256": schema.digest(REVERSE),
        "catalog_sha256": EXPECTED, "rehearsal_commit": "c" * 40,
        "rehearsal_run_id": "20261211T200000Z_0123456789", "rehearsal_sha256": "d" * 64,
    })


class RegistrySchemaControllerTests(unittest.TestCase):
    r06 = False
    preinitial = False
    stem = "component-registry-schema-v1"
    absent = ABSENT
    installed = INSTALLED
    review_name = "_reviewed_bytes"
    snapshot_name = "_snapshot"
    parser = staticmethod(schema.parse)
    program = staticmethod(schema.program)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.state, self.backup, self.lock = root / "state", root / "backup", root / "lock"
        self.state.mkdir()
        self.backup.mkdir()
        self.lock.touch()
        self.raw = request(r06=self.r06, preinitial=self.preinitial)
        self.database = self.absent
        self.neighbors = {"test": {"MainPID": "1", "NRestarts": "0"}}
        self.adapter = Mock()
        self.adapter._ws_actor_identity_diagnostic.return_value = {"result": "POSTGRES_UID_PROVEN"}
        self.write = Mock(side_effect=self._write)
        self.record = Mock(side_effect=self._record)
        self.host = SimpleNamespace(_protected=Mock(), _write=self.write,
                                    _record=self.record, _syncdir=Mock())
        self.sql = Mock(side_effect=self._apply)
        for target, replacement in (
            ("sys.modules", {"component_release_host": self.host}),
        ):
            ctx = patch.dict(target, replacement)
            ctx.start()
            self.addCleanup(ctx.stop)
        for name, replacement in (
            ("os.geteuid", Mock(return_value=0)),
            (self.review_name, Mock(return_value=(FORWARD, REVERSE))),
            (self.snapshot_name, Mock(side_effect=lambda *_: self.database)),
            ("_neighbors", Mock(side_effect=lambda *_: self.neighbors)),
            ("_psql", self.sql),
        ):
            ctx = patch("operations.infrastructure.component_registry_schema." + name, replacement)
            ctx.start()
            self.addCleanup(ctx.stop)

    @staticmethod
    def _write(path, data, *_):
        with path.open("xb") as out:
            out.write(data)

    @staticmethod
    def _record(path, phase, **fields):
        with path.open("ab") as out:
            out.write(schema.canonical({"phase": phase, **fields}) + b"\n")

    def _apply(self, sql, _adapter):
        self.database = self.installed if b"SELECT 1;" in sql else self.absent
        return b""

    def run_schema(self):
        return schema.run(self.raw, reviewed_main="e" * 40,
                          git_bytes=lambda *_: self.raw, source_check=lambda: None,
                          state_root=self.state, backup_root=self.backup,
                          lock_path=self.lock, adapter=self.adapter)

    def phases(self):
        path = self.state / (self.stem + ".jsonl")
        return [json.loads(line)["phase"] for line in path.read_bytes().splitlines()]

    def test_install_and_explicit_rollback(self):
        self.assertEqual(self.run_schema(), "COMPONENT_REGISTRY_SCHEMA_ACCEPTED")
        self.assertEqual(self.run_schema(), "COMPONENT_REGISTRY_SCHEMA_ACCEPTED")
        self.assertEqual(self.sql.call_count, 1)
        self.raw = request(reverse=True, r06=self.r06, preinitial=self.preinitial)
        self.assertEqual(self.run_schema(), "COMPONENT_REGISTRY_SCHEMA_ROLLED_BACK")
        self.assertEqual(self.sql.call_count, 2)
        self.assertEqual(self.phases(), [
            "ADMISSION", "APPLY_INTENT", "APPLIED", "ROLLBACK_INTENT", "ROLLED_BACK",
        ])

    def test_lost_commit_response_never_reapplies(self):
        def lost(sql, adapter):
            self._apply(sql, adapter)
            raise TimeoutError
        self.sql.side_effect = lost
        with self.assertRaisesRegex(RuntimeError, "OUTCOME_UNKNOWN"):
            self.run_schema()
        self.assertEqual(self.run_schema(), "COMPONENT_REGISTRY_SCHEMA_ACCEPTED")
        self.assertEqual(self.sql.call_count, 1)
        self.assertEqual(self.phases()[-1], "APPLIED_RECONCILED")

    def test_uncommitted_response_requires_reviewed_recovery(self):
        self.sql.side_effect = TimeoutError
        with self.assertRaisesRegex(RuntimeError, "OUTCOME_UNKNOWN"):
            self.run_schema()
        with self.assertRaisesRegex(RuntimeError, "APPLY_NOT_COMMITTED"):
            self.run_schema()
        with self.assertRaisesRegex(RuntimeError, "REVIEWED_RECOVERY_REQUIRED"):
            self.run_schema()
        self.assertEqual(self.sql.call_count, 1)

    def test_preservation_drift_does_not_replay(self):
        def drift(sql, adapter):
            self._apply(sql, adapter)
            self.neighbors = {"test": {"MainPID": "2", "NRestarts": "1"}}
        self.sql.side_effect = drift
        with self.assertRaisesRegex(RuntimeError, "OUTCOME_UNKNOWN"):
            self.run_schema()
        with self.assertRaisesRegex(RuntimeError, "OUTCOME_UNKNOWN_PRESERVATION"):
            self.run_schema()
        self.assertEqual(self.sql.call_count, 1)

    def test_tampered_backup_prevents_reverse(self):
        self.run_schema()
        (self.backup / self.stem / "reverse.sql").write_bytes(b"tampered")
        self.raw = request(reverse=True, r06=self.r06, preinitial=self.preinitial)
        with self.assertRaisesRegex(RuntimeError, "BACKUP_SQL_DRIFT"):
            self.run_schema()
        self.assertEqual(self.sql.call_count, 1)

    def test_actor_denial_precedes_backup_and_sql(self):
        self.adapter._ws_actor_identity_diagnostic.return_value = {"result": "UID_MISMATCH"}
        with self.assertRaisesRegex(RuntimeError, "POSTGRES_UID"):
            self.run_schema()
        self.assertFalse(list(self.backup.iterdir()))
        self.sql.assert_not_called()

    def test_unreviewed_source_precedes_backup_and_sql(self):
        with self.assertRaisesRegex(RuntimeError, "REQUEST_DRIFT"):
            schema.run(self.raw, reviewed_main="e" * 40, git_bytes=lambda *_: b"other",
                       source_check=lambda: None, state_root=self.state,
                       backup_root=self.backup, lock_path=self.lock, adapter=self.adapter)
        self.assertFalse(list(self.backup.iterdir()))
        self.sql.assert_not_called()

    def test_unexpected_fields_and_catalog_digest_rejected(self):
        row = json.loads(request(r06=self.r06, preinitial=self.preinitial))
        row["sql"] = "SELECT 1;"
        with self.assertRaisesRegex(RuntimeError, "REQUEST"):
            self.parser(schema.canonical(row))
        with self.assertRaisesRegex(RuntimeError, "CATALOG_DIGEST"):
            self.program(FORWARD, "not-a-digest", reverse=False, production=True)


class R06SchemaControllerTests(RegistrySchemaControllerTests):
    r06 = True
    stem = "r06-directed-schema-v1"
    absent = {
        **ABSENT, "parents": ["checkpoint", "source-session"],
        "catalog": {"relation": None, **{k: [] for k in (
            "columns", "constraints", "indexes", "triggers", "policies", "rules",
            "effective", "inheritance",
        )}},
    }
    installed = {**absent, "catalog_sha256": EXPECTED,
                 "catalog": {**absent["catalog"], "relation": ["r"]}}
    review_name = "_r06_reviewed_bytes"
    snapshot_name = "_r06_snapshot"
    parser = staticmethod(schema._r06_parse)
    program = staticmethod(schema.r06_program)

    def test_parent_drift_prevents_acceptance_and_replay(self):
        def drift(sql, adapter):
            self._apply(sql, adapter)
            self.database = {**self.database, "parents": ["changed", "source-session"]}
        self.sql.side_effect = drift
        with self.assertRaisesRegex(RuntimeError, "OUTCOME_UNKNOWN"):
            self.run_schema()
        with self.assertRaisesRegex(RuntimeError, "OUTCOME_UNKNOWN_PRESERVATION"):
            self.run_schema()
        self.assertEqual(self.sql.call_count, 1)
        self.assertFalse((self.state / "component-registry-schema-v1.jsonl").exists())


class PreinitialSchemaControllerTests(R06SchemaControllerTests):
    preinitial = True
    stem = "r06-preinitial-schema-v1"
    absent = {**R06SchemaControllerTests.absent,
              "directed_audit": {"catalog": "c"*64, "rows": "d"*64}}
    installed = {**R06SchemaControllerTests.installed,
                 "directed_audit": absent["directed_audit"]}
    review_name = "_preinitial_reviewed_bytes"
    snapshot_name = "_preinitial_snapshot"
    program = staticmethod(schema.preinitial_program)

    def test_existing_directed_audit_drift_fenced(self):
        def drift(sql, adapter):
            self._apply(sql, adapter)
            self.database = {**self.database, "directed_audit":
                             {"catalog": "c"*64, "rows": "e"*64}}
        self.sql.side_effect = drift
        with self.assertRaisesRegex(RuntimeError, "OUTCOME_UNKNOWN"):
            self.run_schema()
        with self.assertRaisesRegex(RuntimeError, "OUTCOME_UNKNOWN_PRESERVATION"):
            self.run_schema()
        self.assertEqual(self.sql.call_count, 1)


if __name__ == "__main__":
    unittest.main()



def test_preinitial_registry_fence_is_read_only_and_requires_empty_graph():
    adapter = object()
    with patch.object(schema, "_psql", return_value=b"1\n") as sql:
        schema.verify_preinitial_empty(adapter)
    program_bytes, actor = sql.call_args.args
    assert actor is adapter
    assert program_bytes.startswith(b"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;")
    assert b"COMPONENT_REGISTRY_SCHEMA_NOT_EMPTY" in program_bytes
    for table in schema._TABLES:
        assert ("EXISTS (SELECT 1 FROM component_registry." + table + ")").encode() in program_bytes
    with patch.object(schema, "_psql", return_value=b"0"), unittest.TestCase().assertRaisesRegex(
        RuntimeError, "PREINITIAL_EMPTY_READBACK",
    ):
        schema.verify_preinitial_empty(adapter)

"""Offline metadata projection checks; run with unittest, without DB fixtures."""

import ast
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import unittest


ROOT = Path(__file__).resolve().parents[1]


class VaultStatusMetadata(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("octet_length", 1, lambda value: len(value) if value is not None else None)
        self.db.execute("CREATE TABLE vault_versions(id TEXT,current BOOLEAN,created INTEGER,size INTEGER,data BLOB)")
        self.identities = []

        @contextmanager
        def connection(identity):
            self.identities.append(identity)
            yield self.db

        tree = ast.parse((ROOT / "server/assistant_tools.py").read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "lumen_vault_status")
        function.decorator_list = []
        namespace = {"connection": connection}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "assistant_tools.py", "exec"), namespace)
        self.status = namespace["lumen_vault_status"]

    def read(self):
        rows = self.status({}, {"id": "synthetic-account"}, None)
        self.assertEqual(self.identities, ["synthetic-account"])
        for row in rows:
            self.assertEqual(set(row.keys()), {"id", "current", "created", "size"})
        return rows

    def test_external_version_uses_stored_size_without_inline_data(self):
        self.db.execute("INSERT INTO vault_versions VALUES('external',1,2,12345,NULL)")
        self.assertEqual(self.read()[0]["size"], 12345)

    def test_legacy_inline_version_retains_its_metadata_size(self):
        self.db.execute("INSERT INTO vault_versions VALUES('legacy',1,1,3,?)", (b"old",))
        self.assertEqual(self.read()[0]["size"], 3)

    def test_missing_vault_returns_no_versions(self):
        self.assertEqual(self.read(), [])

    def test_metadata_tool_keeps_private_vault_read_grant(self):
        tree = ast.parse((ROOT / "server/assistant_tools.py").read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "lumen_vault_status")
        declaration = function.decorator_list[0]
        self.assertEqual(ast.literal_eval(declaration.args[0]), 'vault_sync')
        options = {v.arg: ast.literal_eval(v.value) for v in declaration.keywords}
        self.assertTrue(options['private'])
        self.assertFalse(options.get('writes', False))


if __name__ == "__main__":
    unittest.main()

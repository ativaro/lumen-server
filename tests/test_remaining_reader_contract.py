"""Offline boundary test; real document() code, no DB, auth session or file content."""
import ast
from pathlib import Path
import unittest
from uuid import uuid4
from server.data_ownership import DataOwner


class HTTPError(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code
        super().__init__(detail)


class ReaderInvocationContract(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "server" / "reader.py"
        tree = ast.parse(path.read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "document")
        self.user = {"id": uuid4()}
        self.row = {"data_owner": DataOwner(self.user['id']), "mime": "application/pdf"}
        self.lookups, self.checks = [], []

        def file_record(identity, user):
            self.lookups.append((identity, user))
            return self.row

        def access(user, storage, write):
            self.checks.append((user, storage, write))

        self.scope = {"file_record": file_record, "access": access, "HTTPException": HTTPError}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), self.scope)
        self.document = self.scope["document"]

    def test_read_preserves_file_and_account_and_requires_read_access(self):
        self.assertIs(self.document("synthetic-file", self.user), self.row)
        self.assertEqual(self.lookups, [("synthetic-file", self.user)])
        self.assertEqual(self.checks, [(self.user, self.row['data_owner'], False)])

    def test_write_requires_write_access_to_the_same_object(self):
        self.assertIs(self.document("synthetic-file", self.user, True), self.row)
        self.assertEqual(self.checks, [(self.user, self.row['data_owner'], True)])

    def test_revoked_access_propagates_before_mime_or_content_is_returned(self):
        self.row["mime"] = "text/plain"
        denied = HTTPError(403, "synthetic denial")
        def access(*args):
            raise denied
        self.scope["access"] = access
        with self.assertRaises(HTTPError) as result:
            self.document("synthetic-file", self.user)
        self.assertIs(result.exception, denied)

    def test_missing_file_never_falls_back_to_another_object(self):
        missing = HTTPError(404, "synthetic missing")
        def file_record(*args):
            raise missing
        self.scope["file_record"] = file_record
        with self.assertRaises(HTTPError) as result:
            self.document("synthetic-missing", self.user)
        self.assertIs(result.exception, missing)
        self.assertEqual(self.checks, [])

    def test_non_pdf_marks_are_refused_after_access_check(self):
        self.row["mime"] = "text/plain"
        with self.assertRaises(HTTPError) as result:
            self.document("synthetic-file", self.user)
        self.assertEqual(result.exception.status_code, 400)
        self.assertEqual(self.checks, [(self.user, self.row['data_owner'], False)])


if __name__ == "__main__":
    unittest.main()

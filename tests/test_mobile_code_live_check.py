"""The live acceptance must preserve its event binding and bounded polling."""
import importlib.util
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

SPEC = importlib.util.spec_from_file_location("mobile_code_live_check", Path(__file__).resolve().parents[1] / "scripts/check_mobile_code_events_live.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class LiveCheckContract(unittest.TestCase):
    def test_real_upload_uses_the_servers_folder_form_field(self):
        folder = str(uuid4())
        class Fixture:
            def client(self, role): return self
            def request(self, path, body, method, **kwargs):
                assert path == "/api/files" and method == "POST"
                assert (f'name="folder"\r\n\r\n{folder}\r\n').encode() in body
                assert b'name="folder_id"' not in body
                return dict(id=str(uuid4()), folder_id=folder)
        with TemporaryDirectory() as directory:
            acceptance = check.Acceptance(Fixture(), Path(directory)/"result.json")
            self.assertEqual(acceptance.upload(dict(id=folder), "sample.txt", "Real sample")["folder_id"], folder)

    def test_native_fixture_uses_existing_synthetic_session_and_matching_real_sample(self):
        calls = []
        class Fixture:
            def simulator_fixture(self):calls.append("scoped_sessions")
            def guard(self):calls.append("guard")
            def client(self, role):
                self.assert_role(role)
                return self
            def assert_role(self, role):
                if role not in ("simulator_owner", "simulator_mobile"):raise AssertionError(role)
            def request(self, path, body, method, **kwargs):
                if method != "POST":raise AssertionError(method)
                row = dict(id=str(uuid4()), revision=1, version=1)
                if path == "/api/code-library":row.update(body)
                elif path not in ("/api/files", "/api/file-folders"):raise AssertionError(path)
                calls.append((path, row))
                return row
        with TemporaryDirectory() as directory:
            receipt, public = Path(directory)/"private.json", Path(directory)/"public.json"
            check.seed_native(Fixture(), receipt, public)
            result=json.loads(receipt.read_text());binding=json.loads(public.read_text())
            self.assertEqual(binding["entryId"],result["entry"]["id"])
            from server.code_conditions import evaluate
            condition=json.loads(json.loads(result["entry"]["definition"]["flow"])["nodes"][1]["config"])
            self.assertTrue(evaluate(condition,dict(text="Lumen event: native real sample",extension="txt",size=33)))
            self.assertFalse(evaluate(condition,dict(text=binding["nonMatchingText"],extension="txt",size=33)))
            self.assertEqual([c[0] for c in calls if isinstance(c,tuple)], ["/api/file-folders","/api/files","/api/code-library"])

    def test_saved_plan_binds_explicit_folder_real_sample_and_approval_before_write(self):
        folder, sample = dict(id=str(uuid4()), revision=4), dict(id=str(uuid4()), version=2)
        plan = check.file_plan(folder, sample, "Synthetic result")
        from server.code_block_v3 import validate
        self.assertEqual(validate(plan), plan)
        source = json.loads(plan["nodes"][0]["config"])
        self.assertEqual(source["ref"]["id"], sample["id"])
        self.assertEqual(source["ref"]["revision"], 2)
        self.assertEqual(source["trigger"], dict(kind="folder", folder_id=folder["id"], revision=4, event="created", recursive=False))
        self.assertEqual([n["kind"] for n in plan["nodes"]][-2:], ["approval", "save_note"])
        self.assertIn("any", json.loads(plan["nodes"][1]["config"])["all"][1])

    def test_wait_is_bounded_and_preserves_return_value(self):
        with patch.object(check.time, "sleep"), patch.object(check.time, "monotonic", side_effect=[0, 1, 2]):
            with self.assertRaisesRegex(RuntimeError, "Timed out: worker"):
                check.wait_for(lambda: None, bool, label="worker", timeout=1)
        value = {"id": "one", "state": "completed"}
        self.assertIs(check.wait_for(lambda: value, lambda r: r["state"] == "completed", label="run"), value)

    def test_evidence_is_private_and_refuses_symlinks(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "result.json"
            check.private_write(target, {"passed": False})
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            linked = target.with_name("linked.json")
            linked.symlink_to(target)
            with self.assertRaisesRegex(RuntimeError, "symlink"):
                check.private_write(linked, {"passed": True})
            self.assertEqual(json.loads(target.read_text()), {"passed": False})


if __name__ == "__main__":
    unittest.main()

"""No database needed: guard the simulator's boundary to real accounts and profiles."""

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location(
    "simulator", Path(__file__).parents[1] / "scripts/staging_desktop_simulator.py"
)
sim = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sim)


class SimulatorBoundary(unittest.TestCase):
    def test_production_and_unmarked_profiles_are_rejected(self):
        for config in [
            {},
            {"server": sim.ORIGIN},
            {"server": "https://lumen.example.com", "simulator": "lumen-staging-v1"},
            {"server": sim.ORIGIN + "/", "simulator": "lumen-staging-v1"},
        ]:
            with self.assertRaises(ValueError):
                sim.check_profile(config)
        sim.check_profile({"server": sim.ORIGIN, "simulator": "lumen-staging-v1"})

    def test_native_candidate_and_state_overrides_are_honoured(self):
        with patch.dict(os.environ, {'LUMEN_SIMULATOR_NATIVE_DIR':'/test/candidate/files','LUMEN_SIMULATOR_STATE':'/test/state'}):
            candidate = importlib.util.module_from_spec(SPEC)
            SPEC.loader.exec_module(candidate)
        self.assertEqual(candidate.NATIVE, Path('/test/candidate/files'))
        self.assertEqual(candidate.DEFAULT_STATE, Path('/test/state'))

    def test_child_does_not_inherit_host_credentials_or_bus(self):
        with patch.dict(
            os.environ,
            {"DBUS_SESSION_BUS_ADDRESS": "private", "API_KEY": "private", "PYTHONPATH": "/private"},
        ):
            env = sim.environment(Path("/test/A"))
        self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)
        self.assertNotIn("API_KEY", env)
        self.assertNotIn("PYTHONPATH", env)
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "LUMEN_DATA", "LUMEN_TOOLS_DATA"):
            self.assertTrue(env[key].startswith("/test/A"))

    def test_state_permissions_and_symlink_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subject = sim.Simulator(root)
            sim.save(root / "secret.json", {"secret": "test-only"})
            self.assertEqual((root / "secret.json").stat().st_mode & 0o777, 0o600)
            (root / "A").symlink_to(root / "elsewhere")
            with self.assertRaises(ValueError):
                subject.home("A")
            with self.assertRaises(ValueError):
                subject.home("../personal")
            home = subject.home("B")
            (home / "config").symlink_to(root)
            with self.assertRaises(ValueError):
                subject.connection_path("B")
            root.chmod(0o755)
            with self.assertRaises(ValueError):
                sim.Simulator(root)

    def test_session_of_other_account_or_admin_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            subject = sim.Simulator(directory)
            account = dict(
                server=sim.ORIGIN, simulator="lumen-staging-v1", email="desktop-simulator-test@test.invalid"
            )
            sim.save(subject.root / "account.json", account)
            for user in [
                dict(email="personal@test.invalid", admin=False),
                dict(email=account["email"], admin=True),
            ]:
                with (
                    patch.object(subject.api, "call", return_value={"user": user}),
                    self.assertRaises(ValueError),
                ):
                    subject.login()

    def test_profile_and_persisted_account_identity_cannot_be_swapped(self):
        with tempfile.TemporaryDirectory() as directory:
            subject = sim.Simulator(directory)
            account = dict(
                server=sim.ORIGIN,
                simulator="lumen-staging-v1",
                email="desktop-simulator-test@test.invalid",
                user_id="original",
            )
            sim.save(subject.root / "account.json", account)
            sim.save(subject.connection_path("A"), {**account, "email": "someone-else@test.invalid"})
            with self.assertRaises(ValueError):
                subject.config("A")
            user = dict(email=account["email"], admin=False, id="different")
            with (
                patch.object(subject.api, "call", return_value={"user": user}),
                self.assertRaises(ValueError),
            ):
                subject.login()

    def test_no_redirect_or_arbitrary_endpoint(self):
        self.assertIsNone(sim.NoRedirect().redirect_request(None, None, None, None, None, sim.ORIGIN))
        with self.assertRaises(ValueError):
            sim.API().call("https://lumen.example.com/api/devices", {})

    def test_first_setup_accepts_invitation_with_csrf_and_logs_admin_out(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subject = sim.Simulator(root)
            sim.save(root / "bootstrap.json", dict(email="admin@test.invalid", password="test"))
            admin = Mock()
            admin.call.return_value = {"token": "test-invitation"}
            subject.api = Mock(headers={})
            subject.api.login.side_effect = urllib.error.HTTPError(sim.ORIGIN, 401, "", {}, None)
            subject.api.call.return_value = {"csrf": "test-csrf"}
            with (
                patch.object(sim, "API", return_value=admin),
                patch.object(subject, "login"),
                patch.object(subject, "pair"),
                patch.object(subject, "worker"),
            ):
                self.assertTrue(subject.setup(root / "bootstrap.json")["ready"])
            self.assertEqual(subject.api.headers["X-Lumen-CSRF"], "test-csrf")
            self.assertNotIn("invitation", subject.account())
            admin.call.assert_any_call("/api/auth/logout", {})

    def test_lost_registration_response_recovers_without_duplicate_account(self):
        with tempfile.TemporaryDirectory() as directory:
            subject = sim.Simulator(directory)
            sim.save(
                subject.root / "account.json",
                dict(
                    server=sim.ORIGIN,
                    simulator="lumen-staging-v1",
                    email="desktop-simulator-retry@test.invalid",
                    password="test",
                    invitation="already-used",
                ),
            )
            subject.api = Mock(headers={})
            with (
                patch.object(subject, "login"),
                patch.object(subject, "pair"),
                patch.object(subject, "worker"),
            ):
                self.assertTrue(subject.setup(None)["ready"])
            subject.api.call.assert_not_called()
            self.assertNotIn("invitation", subject.account())


if __name__ == "__main__":
    unittest.main()

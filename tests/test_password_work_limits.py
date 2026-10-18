"""Bounded password work without DB connections or concurrent real Argon2 loads."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import HTTPException, Response
from server import identity, auth, security


@contextmanager
def full_password_slots():
    release = threading.Event()
    both = threading.Event()
    mutex = threading.Lock()
    entered = []

    def hash_spy(self, secret, *args, **kwargs):
        with mutex:
            entered.append(secret)
            if len(entered) == 2:
                both.set()
        if secret.startswith("holding-") and not release.wait(5):
            raise TimeoutError("Holding work stalled")
        return "synthetic hash"

    with (
        patch.object(PasswordHasher, "hash", hash_spy),
        patch.object(PasswordHasher, "verify", return_value=True),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        first = pool.submit(identity.passwords.hash, "holding-one")
        second = pool.submit(identity.passwords.hash, "holding-two")
        try:
            if not both.wait(3):
                raise AssertionError("Two workers were not admitted")
            yield entered
        finally:
            release.set()
            first.result(timeout=3)
            second.result(timeout=3)


class PasswordWorkLimitsTest(unittest.TestCase):
    def test_hashing_and_verification_share_one_bounded_budget(self):
        with full_password_slots() as entered:
            for call in (
                lambda: identity.passwords.hash("excess creation"),
                lambda: identity.verify("synthetic hash", "excess verification"),
            ):
                with self.subTest(call=call):
                    with self.assertRaises(HTTPException) as raised:
                        call()
                    self.assertEqual(raised.exception.status_code, 429)
            self.assertCountEqual(entered, ["holding-one", "holding-two"])

    def test_login_dummy_reauth_creation_and_recovery_use_the_same_budget(self):
        user = dict(id=uuid4(), password_hash="synthetic hash", active=True, totp_cipher=None)
        db = Mock()
        db.execute.return_value.fetchone.return_value = user

        @contextmanager
        def connection():
            yield db

        request = SimpleNamespace(client=SimpleNamespace(host="192.0.2.1"))
        with (
            full_password_slots(),
            patch.object(auth, "limit"),
            patch.object(security, "limit"),
            patch.object(auth, "connection", connection),
            patch.object(security, "connection", connection),
        ):
            calls = [
                lambda: identity.create_user(
                    "new@test.invalid", "Synthetic", "synthetic long passphrase", db=db
                ),
                lambda: security.reauth(db, user, "synthetic password"),
                lambda: security.recover(
                    security.Recovery(
                        email="new@test.invalid", code="A" * 24, password="synthetic long passphrase"
                    ),
                    request,
                ),
                lambda: auth.login(
                    auth.Login(email="new@test.invalid", password="wrong"), request, Response()
                ),
            ]
            for index, call in enumerate(calls):
                with self.subTest(path=index):
                    with self.assertRaises(HTTPException) as raised:
                        call()
                    self.assertEqual(raised.exception.status_code, 429)
            db.execute.return_value.fetchone.return_value = None
            with self.assertRaises(HTTPException) as raised:
                auth.login(auth.Login(email="missing@test.invalid", password="wrong"), request, Response())
            self.assertEqual(raised.exception.status_code, 429)

    def test_error_paths_release_capacity_and_hash_parameters_stay_unchanged(self):
        for error in (InvalidHashError("invalid"), VerifyMismatchError("wrong")):
            with patch.object(PasswordHasher, "verify", side_effect=error):
                self.assertFalse(identity.verify("synthetic hash", "wrong"))
        with patch.object(PasswordHasher, "hash", side_effect=RuntimeError("hash failure")):
            with self.assertRaises(RuntimeError):
                identity.passwords.hash("synthetic password")
        with patch.object(PasswordHasher, "verify", side_effect=RuntimeError("verification failure")):
            with self.assertRaises(RuntimeError):
                identity.verify("synthetic hash", "wrong")
        with full_password_slots():
            pass
        plain = PasswordHasher()
        for name in ("memory_cost", "time_cost", "parallelism", "hash_len", "salt_len", "type"):
            self.assertEqual(getattr(identity.passwords, name), getattr(plain, name))

"""Installation keys survive retries and are never replaced for existing data."""
import base64
import copy
import importlib.util
from pathlib import Path
import unittest
from urllib.error import HTTPError


PATH = Path(__file__).resolve().parents[1] / 'lumen-server/files/credentials.py'


class SecretStore:
    def __init__(self, value=None):
        self.value = value

    def __call__(self, method, body=None):
        if method == 'GET':
            if self.value is None:
                raise HTTPError('https://kubernetes.invalid', 404, 'Not Found', {}, None)
            return copy.deepcopy(self.value)
        if self.value is not None:
            raise HTTPError('https://kubernetes.invalid', 409, 'Conflict', {}, None)
        self.value = copy.deepcopy(body)
        return body


class CredentialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('chart_credentials', PATH)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def test_first_install_generates_distinct_private_keys_and_reuses_them(self):
        store = SecretStore()
        first = self.module.ensure_secret(store, 'lumen-secret', 'lumen', initialized=False)
        self.assertEqual(set(first), {'LUMEN_DB_PASSWORD', 'LUMEN_SECRET_KEY', 'LUMEN_SETUP_TOKEN'})
        self.assertEqual(len(set(first.values())), 3)
        self.assertTrue(all(len(value) >= 48 for value in first.values()))
        original = copy.deepcopy(store.value)
        self.assertEqual(self.module.ensure_secret(store, 'lumen-secret', 'lumen', initialized=True), first)
        self.assertEqual(store.value, original)

    def test_existing_installation_without_keys_is_not_reinitialized(self):
        store = SecretStore()
        with self.assertRaisesRegex(RuntimeError, 'existing data'):
            self.module.ensure_secret(store, 'lumen-secret', 'lumen', initialized=True)
        self.assertIsNone(store.value)

    def test_incomplete_existing_secret_is_preserved_and_rejected(self):
        store = SecretStore({'data': {'LUMEN_SECRET_KEY': base64.b64encode(b'keep-me').decode()}})
        original = copy.deepcopy(store.value)
        with self.assertRaisesRegex(RuntimeError, 'incomplete'):
            self.module.ensure_secret(store, 'lumen-secret', 'lumen', initialized=False)
        self.assertEqual(store.value, original)

    def test_concurrent_creator_does_not_replace_winning_keys(self):
        store = SecretStore()

        def racing(method, body=None):
            if method == 'POST':
                other = copy.deepcopy(body)
                other['data'] = {key: base64.b64encode(b'other-installation-key').decode()
                                 for key in body['data']}
                store.value = other
            return store(method, body)

        actual = self.module.ensure_secret(racing, 'lumen-secret', 'lumen', initialized=False)
        self.assertEqual(set(actual.values()), {'other-installation-key'})

    def test_invalid_secret_values_are_rejected_without_replacement(self):
        for value in ('invalid-base64!', base64.b64encode(b'').decode(),
                      base64.b64encode(b'null\x00byte').decode()):
            with self.subTest(value=value):
                store = SecretStore({'data': {key: value for key in self.module.KEYS}})
                original = copy.deepcopy(store.value)
                with self.assertRaisesRegex(RuntimeError, 'invalid'):
                    self.module.ensure_secret(store, 'lumen-secret', 'lumen', initialized=False)
                self.assertEqual(store.value, original)


if __name__ == '__main__':
    unittest.main()

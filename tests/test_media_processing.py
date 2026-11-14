"""Audio model selection uses the existing account engine and bounded media authority."""
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import service_keys as engine
from database import connection
from database import DataOwner
from test_desktop_app_session import paired
from test_desktop_audio import connect
from test_mobile_scopes import paired_mobile
from test_rust_provider_models import runtime as runtime  # noqa: F401


MODELS = [
    {'id': 'synthetic/first', 'name': 'First synthetic model', 'provider': 'synthetic', 'free': False},
    {'id': 'synthetic/second', 'name': 'Second synthetic model', 'provider': 'synthetic', 'free': True},
]
NATIVE = ('fixture/one', 'other/two')  # Catalogue of the synthetic native provider runtime.


def scopes(owner, identity, areas):
    path = '/api/devices/' + identity + '/data-access'
    result = owner.put(path, json={'areas': areas, 'revision': owner.get(path).json()['revision']})
    assert result.status_code == 200, result.text




















def processing_provider(session, provider='fixture'):
    secret = 'synthetic-key-never-public'
    engine.store_provider(session.user['id'], dict(provider=provider, api_key=secret, model=provider + '/one'))
    return secret










def test_processing_is_not_available_to_another_desktop_app(isolated_database, monkeypatch):
    from test_desktop_app_scopes import app_client

    _, user, device, native = paired()
    client = app_client(native, user, device, 'notes')
    assert client.get('/api/media/processing').status_code == 403





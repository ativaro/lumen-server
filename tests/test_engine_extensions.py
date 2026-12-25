"""Inventory uses existing account configuration and never grants a service or sends a prompt."""
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account
from test_remote_mcp import setup, save, isolated as isolated

ROOT = Path(__file__).resolve().parents[1]


def test_native_inventory_keeps_secrets_private_and_does_not_claim_zero_plugins(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_ENGINE_SKILLS', str(ROOT / 'server/skills'))
    # An unavailable engine must report an unknown plugin list, never an empty one.
    monkeypatch.setenv('LUMEN_OPENCODE_BIN', str(tmp_path / 'missing-opencode'))
    owner, user, body = setup(); stored = save(owner, body)
    response = owner.get('/api/engine/extensions'); assert response.status_code == 200, response.text
    result = response.json()
    names = json.loads((ROOT / 'server/native_skills.json').read_text())['normal']
    assert [row['name'] for row in result['skills']] == names
    assert all(row['status'] == 'configured' and row['source'] == 'Lumen' and row['content'] for row in result['skills'])
    assert [row['name'] for row in result['mcp']] == ['Lumen', stored['title']]
    assert result['mcp'][1]['source'] == 'Dienstzugänge' and result['mcp'][1]['content'] == ''
    assert result['plugins'] is None
    assert result['issues'] == ['OpenCode konnte nicht ausgelesen werden. Die Plugin-Liste ist derzeit unbekannt.']
    assert not any(secret in response.text for secret in ('synthetic-url-secret', 'synthetic-mcp-header-secret', 'missing-opencode'))
    # Without the switch a connection serves the apps; Lumen's runs do not get its tools.
    save(owner, dict(body, id=str(uuid4()), title='Apps only', allow_tools=False))
    rows = {row['name']: row['status'] for row in owner.get('/api/engine/extensions').json()['mcp']}
    assert (rows[stored['title']], rows['Apps only']) == ('configured', 'not_granted')
    stranger, _ = account(); assert len(stranger.get('/api/engine/extensions').json()['mcp']) == 1


def test_inventory_requires_a_browser_session_and_has_no_write_route(monkeypatch):
    from test_desktop_app_scopes import app_client, grant_all
    monkeypatch.setenv('LUMEN_ENGINE_SKILLS', str(ROOT / 'server/skills'))
    owner, _ = account(); assert TestClient(app).get('/api/engine/extensions').status_code == 401
    assert owner.post('/api/engine/extensions', json={}).status_code == 405
    _, user, device, native = grant_all()
    denied = app_client(native, user, device, 'notes').get('/api/engine/extensions')
    assert denied.status_code == 403 and denied.json()['detail'] == 'Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.'

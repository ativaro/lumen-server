"""Public, fixed skill texts use stock OpenCode discovery, never account data."""
from hashlib import sha256
from pathlib import Path
from fastapi.testclient import TestClient
from server.app import app


def test_shared_skill_catalogue_is_public_fixed_and_matches_native_bytes():
    client = TestClient(app)
    response = client.get('/api/skills/index.json')
    assert response.status_code == 200
    rows = response.json()['skills']
    assert [row['name'] for row in rows] == ['lumen-service-access']
    for row in rows:
        assert row['files'] == ['SKILL.md']
        response = client.get('/api/skills/' + row['name'] + '/SKILL.md')
        assert response.status_code == 200
        original = Path('server/skills') / row['name'] / 'SKILL.md'
        assert response.content == original.read_bytes()
        assert row['version'] == sha256(response.content).hexdigest()
        assert response.headers['content-type'].startswith('text/markdown')
    assert 'lumen-memory-learning' not in str(rows)


def test_skill_route_cannot_read_unpublished_files_or_write():
    client = TestClient(app)
    for name in ('lumen-memory', 'lumen-memory-learning', 'unknown'):
        assert client.get('/api/skills/' + name + '/SKILL.md').status_code == 404
    assert client.get('/api/skills/%2e%2e%2fengine.py/SKILL.md').status_code == 404
    assert client.post('/api/skills/index.json', headers={'Origin': 'http://testserver'}).status_code == 405

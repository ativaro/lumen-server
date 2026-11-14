"""Native account catalogue keeps the names, schemas and grants of the in-task catalogue."""
import tool_dispatch as assistant_tools
from database import connection
from test_auth import account


def test_native_account_catalogue_matches_python_task_catalogue_and_memory_switch(rust_server):
    client, user = account()
    for enabled in (False, True):
        with connection() as db:
            db.execute("INSERT INTO memory_preferences(user_id,enabled) VALUES(%s,%s) ON CONFLICT(user_id) "
                       "DO UPDATE SET enabled=excluded.enabled", (user['id'], enabled))
        response = client.get('/api/assistant/tools')
        assert response.status_code == 200, response.text
        # Every account entry is a tool a personal run of this account is offered as well.
        from native_worker import running_task
        offered = {row['name'] for row in assistant_tools.catalogue(running_task(user))}
        assert {row['name'] for row in response.json()} <= offered
        assert any(row['name'].startswith('lumen_memory_') for row in response.json()) is enabled
    assert client.head('/api/assistant/tools').status_code == 405
    for path in ('/api/skills/index.json', '/api/skills/lumen-audio/SKILL.md', '/api/tasks/00000000-0000-4000-8000-000000000000/tools'):
        assert client.head(path).status_code == 405, path
    client.post('/api/auth/logout', json={})
    assert client.get('/api/assistant/tools').status_code == 401


def test_native_account_catalogue_stays_closed_to_device_sessions(rust_server):
    from test_desktop_app_session import connect
    from test_mobile_scopes import paired_mobile
    _, _, mobile, _ = paired_mobile()
    response = mobile.get('/api/assistant/tools')
    assert response.status_code == 403 and 'mobile Gerät' in response.json()['detail']
    *_, desktop, _, _ = connect()
    assert desktop.get('/api/assistant/tools').status_code == 403

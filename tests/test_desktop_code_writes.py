"""Code catalogue writes reuse the paired app fence; execution stays closed."""
from contextlib import contextmanager
from uuid import UUID, uuid4

import pytest
from psycopg import sql

from server.db import connection
from test_auth import account
from test_desktop_app_scopes import app_client, grant_all


def tool(title='Lumen Werkzeug'):
    return {'kind': 'tool', 'title': title, 'definition': {'prompt': 'Summarize the selected input'}}


def test_code_app_create_edit_archive_restore_share_normal_server_rows():
    owner, user, device, native = grant_all()
    code = app_client(native, user, device, 'code')
    operation = str(uuid4())
    saved = code.post('/api/code-library', params={'operation_id': operation}, json=tool())
    assert saved.status_code == 200, saved.text
    item = saved.json()
    assert code.post('/api/code-library', params={'operation_id': operation}, json=tool()).json()['id'] == item['id']
    assert owner.get('/api/code-library/' + item['id']).json()['title'] == item['title']
    for archived in (True, False):
        changed = code.put('/api/code-library/' + item['id'], json={**tool('Lumen überarbeitet'),
                           'revision': item['revision'], 'archived': archived})
        assert changed.status_code == 200, changed.text
        item = changed.json()
        assert item['archived'] is archived
    assert code.put('/api/code-library/' + item['id'], json={**tool(), 'revision': 1}).status_code == 409
    other, _ = account()
    foreign = other.post('/api/code-library', json=tool('Lumen fremd')).json()
    assert code.put('/api/code-library/' + foreign['id'], json={**tool(), 'revision': foreign['revision']}).status_code == 404
    assert code.post('/api/tasks', json={'prompt': 'No task grant', 'idempotency_key': str(uuid4())}).status_code == 403
    assert code.post('/api/code-library/' + item['id'] + '/runs', json={
        'revision': item['revision'], 'idempotency_key': str(uuid4()),
    }).status_code == 403
    assert code.post('/api/code-library/creation-plan', json={'goal': 'No implicit job', 'idempotency_key': str(uuid4())}).status_code == 403
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM tasks WHERE actor_id=%s', (user['id'],)).fetchone()


def test_code_clock_and_capability_previews_work_without_task_creation():
    owner, user, device, native = grant_all()
    code = app_client(native, user, device, 'code')
    capabilities = code.get('/api/code-library/capabilities')
    assert capabilities.status_code == 200, capabilities.text
    assert capabilities.json()['version'] == 3
    from server.code_clock import default
    clock = code.post('/api/code-library/clock-preview', json={'clock': {**default(), 'kind': 'daily', 'time': '12:00'}})
    assert clock.status_code == 200, clock.text
    assert clock.json()['writes'] is False
    assert code.get('/api/tasks').status_code == 403


@contextmanager
def write_gate(statement):
    """A real step inside the native write, after its route authorization."""
    with connection() as db:
        db.execute(sql.SQL("""CREATE FUNCTION test_code_write_gate() RETURNS trigger LANGUAGE plpgsql
            SECURITY DEFINER SET search_path=public AS $f$ BEGIN IF NEW.title LIKE 'Lumen %%' THEN {} END IF;
            RETURN NEW; END $f$""").format(statement))
        db.execute('CREATE TRIGGER test_code_write_gate BEFORE INSERT OR UPDATE ON code_library '
                   'FOR EACH ROW EXECUTE FUNCTION test_code_write_gate()')
    try:
        yield
    finally:
        with connection() as db:
            db.execute('DROP TRIGGER test_code_write_gate ON code_library')
            db.execute('DROP FUNCTION test_code_write_gate()')


@pytest.mark.parametrize('operation', ['create', 'edit'])
def test_code_publication_rechecks_session_after_route_authorization(operation):
    owner, user, device, native = grant_all()
    item = owner.post('/api/code-library', json=tool('Synthetic tool')).json()
    code = app_client(native, user, device, 'code')
    expire = sql.SQL("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf={};").format(
        sql.Literal(code.headers['X-Lumen-CSRF']))
    with write_gate(expire):
        response = (code.post('/api/code-library', json=tool('Lumen verweigert')) if operation == 'create'
                    else code.put('/api/code-library/' + item['id'], json={**tool('Lumen verweigert'), 'revision': item['revision']}))
    assert response.status_code == 403, response.text
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM code_library WHERE title='Lumen verweigert'").fetchone()
        assert db.execute('SELECT revision FROM code_library WHERE id=%s', (UUID(item['id']),)).fetchone()['revision'] == item['revision']


def test_code_write_requires_current_csrf_and_its_own_app():
    owner, user, device, native = grant_all()
    for app in ('notes', 'projects', 'compose'):
        client = app_client(native, user, device, app)
        assert client.post('/api/code-library', json=tool()).status_code == 403
    code = app_client(native, user, device, 'code')
    code.headers['X-Lumen-CSRF'] = 'invalid'
    assert code.post('/api/code-library', json=tool()).status_code == 403


def test_code_template_import_uses_the_same_bounded_catalogue_writer():
    owner, user, device, native = grant_all()
    item = owner.post('/api/code-library', json=tool()).json()
    template = owner.get('/api/code-library/' + item['id'] + '/template').json()
    code = app_client(native, user, device, 'code')
    imported = code.post('/api/code-library/import', json=template)
    assert imported.status_code == 200, imported.text
    assert imported.json()['id'] != item['id']
    assert imported.json()['definition'] == item['definition']


def test_code_response_wait_does_not_publish_after_cookie_expiry():
    owner, user, device, native = grant_all()
    code = app_client(native, user, device, 'code')
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '250 milliseconds' WHERE csrf=%s AND user_id=%s",
                   (code.headers['X-Lumen-CSRF'], user['id']))
    with write_gate(sql.SQL('PERFORM pg_sleep(.4);')):
        response = code.post('/api/code-library', json=tool('Lumen abgelaufene Antwort'))
    assert response.status_code == 403, response.text
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM code_library WHERE title='Lumen abgelaufene Antwort'").fetchone()

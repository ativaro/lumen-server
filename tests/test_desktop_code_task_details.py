"""Code details use the real saved-tool proof, never a general task grant."""
import json
from uuid import UUID, uuid4

import pytest

from server.db import connection
from test_auth import account
from test_desktop_app_scopes import app_client
from test_desktop_code_delegation import environment
from test_desktop_code_tool_runs import note, run
from test_desktop_code_tools import tool

PARTS = ('tools', 'events', 'sources', 'history')


def created():
    owner, user, device, native, code, actor = environment(('code', 'tasks', 'memory', 'notes'))
    item = tool(code)
    response = run(code, item)
    assert response.status_code == 200, response.text
    return owner, user, device, native, code, actor, item, response.json()


def test_code_details_show_real_tool_and_source_receipts(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    from server.task_execution import execute
    owner, user, device, native, code, actor, item, task = created()
    source = note(owner)
    answers = iter([{'action':'tool','tool':'lumen_notes_read','arguments':{'id':source['id']}},
                    {'action':'answer','text':'Lumen Ergebnis'}])
    monkeypatch.setattr('server.task_execution.respond', lambda *args: json.dumps(next(answers)))
    execute(UUID(task['id']))
    paths = {part:code.get('/api/tasks/'+task['id']+'/'+part) for part in PARTS}
    for response in paths.values():
        assert response.status_code == 200, response.text
    assert paths['tools'].json()[0]['name'] == 'lumen_notes_read'
    assert any(row['id'] == source['id'] for row in paths['sources'].json()['items'])
    assert paths['events'].json()
    assert code.get('/api/tasks').status_code == 403
    other, _ = account()
    foreign = other.post('/api/tasks', json={'prompt':'Private foreign task','idempotency_key':str(uuid4())}).json()
    generic = owner.post('/api/tasks', json={'prompt':'Unrelated own task','idempotency_key':str(uuid4())}).json()
    for identity in (foreign['id'], generic['id']):
        for part in PARTS:
            response = code.get('/api/tasks/'+identity+'/'+part)
            assert response.status_code in (403,404), response.text


@pytest.mark.parametrize('part', PARTS)
def test_code_detail_rechecks_cookie_after_route_authorization(monkeypatch, part):
    from server import desktop_app_session
    owner, user, device, native, code, actor, item, task = created()
    original = desktop_app_session.authorize
    def expired(request, caller):
        original(request, caller)
        with connection() as db:
            db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (caller['csrf'],))
    monkeypatch.setattr(desktop_app_session, 'authorize', expired)
    response = code.get('/api/tasks/'+task['id']+'/'+part)
    assert response.status_code == 403, response.text


@pytest.mark.parametrize('part', PARTS)
def test_code_details_reject_old_origin_even_in_a_fresh_session(part):
    owner, user, device, native, code, actor, item, task = created()
    path = '/api/devices/'+device['id']+'/data-access'
    old = owner.get(path).json()
    removed = owner.put(path,json={'areas':['code','notes','memory'],'revision':old['revision']}).json()
    restored = owner.put(path,json={'areas':['code','tasks','notes','memory'],'revision':removed['revision']})
    assert restored.status_code == 200, restored.text
    fresh = app_client(native,user,device,'code')
    response = fresh.get('/api/tasks/'+task['id']+'/'+part)
    assert response.status_code == 403, response.text

"""The native memory search shares ranking, revisions and current consent."""
import pytest
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from server.db import connection
from server.memory_retrieval import memories
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from rust_tool_fixture import drive_tools as drive_tools, invoke, running


@pytest.fixture(autouse=True)
def no_optional_model(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_MEMORY_HOME', str(tmp_path / 'absent-model'))


def add(owner, title, body, **extra):
    result = owner.post('/api/documents', json={**dict(kind='memory', title=title, body=body,
                        confirmed=True), **extra})
    result.raise_for_status()
    return result.json()


def test_native_general_search_is_human_only_and_matches_current_visible_rows(rust_server):
    owner,_=account()
    stranger,_=account()
    current=owner.post('/api/documents',json=dict(title='Cobalt human',body='Private draft',ai_allowed=False)).json()
    stranger.post('/api/documents',json=dict(title='Cobalt foreign',body='Foreign')).raise_for_status()
    expected=owner.get('/api/search',params=dict(q='Cobalt')).json()
    result=rust_server.get('/api/search',params=dict(q='Cobalt'),headers=auth(owner))
    assert result.status_code==200,result.text
    assert result.json()==expected and result.json()[0]['id']==current['id']
    assert rust_server.get('/api/search',params=dict(q='x'),headers=auth(owner)).status_code==422
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants
    mobile_owner,_,mobile,device=paired_mobile()
    grants(mobile_owner,device,['tasks','notes','memory_sync','drive'])
    assert rust_server.get('/api/search',params=dict(q='Cobalt'),headers=auth(mobile)).status_code==403
    # The session is denied before the query is validated, as in Python.
    denied=rust_server.get('/api/search',params=dict(q='x'),headers=auth(mobile))
    assert denied.status_code==403 and denied.json()['detail']=='Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.'


def test_native_memory_tool_keeps_visibility_order_and_body(drive_tools):
    owner, user = account()
    stranger, _ = account()
    expected = add(owner, '資料 System', 'Documentation for PostgreSQL')
    add(owner, '資料 hidden', 'Not approved', confirmed=False)
    add(stranger, '資料 foreign', 'Never disclose')
    task = running(owner, user)
    for query in ('資料', 'PostgreSQL', ''):
        with connection(user['id']) as db:
            oracle = jsonable_encoder(memories(db, query, browse=True, destination=task['data_owner']))
        result = invoke(task, 'lumen_memory_list', dict(query=query))
        assert result == oracle
        assert [row['id'] for row in result] == [expected['id']]
    preferences = owner.get('/api/memory/preferences').json()
    owner.put('/api/memory/preferences', json={**preferences, 'enabled': False}).raise_for_status()
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as denied:
        invoke(task, 'lumen_memory_list', {})
    assert denied.value.status_code == 403


def test_native_human_memory_search_category_and_pending_browse(rust_server):
    owner, user = account()
    current = add(owner, 'Current fact', 'Visible marker')
    pending = add(owner, 'Pending fact', 'Pending marker', confirmed=False)
    with connection(user['id']) as db:
        db.execute('UPDATE documents SET memory_meta=%s WHERE id=%s',
                   (Jsonb(dict(kind='decision', scope='global', correction=True)), current['id']))
    for q, category in [('', None), ('marker', None), ('marker', 'correction'), ('marker', 'profile'), ('marker', 'solution')]:
        params = dict(q=q)
        if category:
            params['category'] = category
        actual = rust_server.get('/api/memory/search', params=params, headers=auth(owner))
        oracle = owner.get('/api/memory/search', params=params)
        assert actual.status_code == oracle.status_code == 200, actual.text
        assert actual.json()['items'] == oracle.json()['items']
        assert all(not {'data_owner', 'owner_user_id', 'owner_project_id'} & row.keys()
                   for row in actual.json()['items'])
        assert actual.json()['next_offset'] == oracle.json()['next_offset']
    browse = rust_server.get('/api/memory/search', headers=auth(owner)).json()
    assert {row['id'] for row in browse['items']} == {current['id'], pending['id']}
    assert browse['mode'] == 'browse'


def test_native_memory_search_prefers_corrections_before_dedup(rust_server):
    owner, user = account()
    corrected = add(owner, 'Same', 'Same marker')
    add(owner, 'Same', 'Same marker')
    with connection(user['id']) as db:
        db.execute('UPDATE documents SET memory_meta=%s WHERE id=%s',
                   (Jsonb(dict(kind='fact', correction=True)), corrected['id']))
    actual = rust_server.get('/api/memory/search', params={'q': 'marker'}, headers=auth(owner))
    assert actual.status_code == 200, actual.text
    assert [row['id'] for row in actual.json()['items']] == [corrected['id']]


def test_native_memory_search_page_does_not_disclose_pending_or_foreign(rust_server):
    owner, _ = account()
    stranger, _ = account()
    for index in range(53):
        add(owner, f'Page {index:03}', f'Unique content {index:03} marker')
    add(owner, 'Pending marker', 'Not visible in AI results', confirmed=False)
    add(stranger, 'Foreign marker', 'Foreign secret')
    first = rust_server.get('/api/memory/search', params={'q': 'marker'}, headers=auth(owner)).json()
    assert len(first['items']) == 50 and first['next_offset'] == 50
    second = rust_server.get('/api/memory/search', params={'q': 'marker', 'offset': 50}, headers=auth(owner)).json()
    assert len(second['items']) == 3 and second['next_offset'] is None
    assert len({row['id'] for row in first['items'] + second['items']}) == 53


def test_native_memory_reader_uses_current_revision_and_solution_consent(drive_tools):
    from fastapi import HTTPException
    owner, user = account()
    stranger, _ = account()
    current = add(owner, 'Current', 'Actual source')
    foreign = add(stranger, 'Private', 'Do not disclose')
    solution = add(owner, 'Solution', 'Confirmed recipe', memory_kind='solution')
    task = running(owner, user)
    assert invoke(task, 'lumen_memory_read', {'id': current['id']})['body'] == 'Actual source'
    changed = owner.patch('/api/documents/' + current['id'],
                          json=dict(revision=1, title='Changed', body='New source', confirmed=True))
    changed.raise_for_status()
    assert invoke(task, 'lumen_memory_read', {'id': current['id']})['revision'] == 2
    preferences = owner.get('/api/memory/preferences').json()
    owner.put('/api/memory/preferences', json={**preferences, 'solutions': False}).raise_for_status()
    for identity in (foreign['id'], solution['id']):
        with pytest.raises(HTTPException) as denied:
            invoke(task, 'lumen_memory_read', {'id': identity})
        assert denied.value.status_code == 404
    owner.delete('/api/documents/' + current['id'], params={'revision': 2}).raise_for_status()
    with pytest.raises(HTTPException) as denied:
        invoke(task, 'lumen_memory_read', {'id': current['id']})
    assert denied.value.status_code == 404


def test_native_forget_only_proposes_exact_memory_and_needs_approval(drive_tools):
    from fastapi import HTTPException
    owner, user = account()
    memory = add(owner, 'Remembered', 'Forget only after approval')
    note = owner.post('/api/documents', json=dict(title='Note', body='Keep', ai_allowed=True)).json()
    task = running(owner, user)
    for identity, revision, status in ((memory['id'], 2, 409), (note['id'], 1, 404)):
        with pytest.raises(HTTPException) as refused:
            invoke(task, 'lumen_memory_forget', dict(id=identity, revision=revision))
        assert refused.value.status_code == status
    preview = invoke(task, 'lumen_memory_forget', dict(id=memory['id'], revision=1))
    assert preview['state'] == 'pending' and preview['operation'] == 'forget'
    assert preview['document_id'] == memory['id'] and preview['document_revision'] == 1
    assert owner.get('/api/documents/' + memory['id']).json()['body'] == memory['body']
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='completed',result='Preview prepared' WHERE id=%s", (task['id'],))
    approved = owner.post('/api/proposals/' + preview['id'] + '/approve')
    assert approved.status_code == 200, approved.text
    assert owner.get('/api/documents/' + memory['id']).status_code == 404
    with connection(user['id']) as db:
        row = db.execute('SELECT title,body,memory_meta,deleted FROM documents WHERE id=%s', (memory['id'],)).fetchone()
        assert row == dict(title='', body='', memory_meta={}, deleted=True)


def test_native_remember_requires_exact_preview_and_never_edits_notes(drive_tools):
    from fastapi import HTTPException
    owner, user = account()
    stranger, _ = account()
    prefs = owner.get('/api/memory/preferences').json()
    owner.put('/api/memory/preferences', json={**prefs, 'enabled': True}).raise_for_status()
    note = owner.post('/api/documents', json=dict(title='Note', body='Keep', ai_allowed=True)).json()
    foreign = add(stranger, 'Foreign', 'Private')
    task = running(owner, user)
    for identity in (note['id'], foreign['id']):
        with pytest.raises(HTTPException) as denied:
            invoke(task, 'lumen_memory_propose', dict(id=identity, revision=1, title='Change', body='Blocked'))
        assert denied.value.status_code == 404
    proposal = invoke(task, 'lumen_memory_propose', dict(title='Requested fact', body='Only after approval'))
    assert proposal['state'] == 'pending' and proposal['document_id'] is None
    assert owner.get('/api/documents', params={'kind': 'memory'}).json() == []
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task['id'],))
    saved = owner.post('/api/proposals/' + proposal['id'] + '/approve')
    assert saved.status_code == 200, saved.text
    memory = saved.json()
    corrected = invoke(running(owner, user), 'lumen_memory_propose', dict(
        id=memory['id'], revision=memory['revision'], title='Corrected', body='New preview'))
    assert corrected['document_revision'] == memory['revision']
    assert owner.get('/api/documents/' + memory['id']).json()['body'] == 'Only after approval'

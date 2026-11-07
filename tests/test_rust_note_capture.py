"""Native capture reuses source revisions and one daily identity without side effects."""
from concurrent.futures import ThreadPoolExecutor

from server.db import connection
from test_auth import account
from test_desktop_app_session import connect
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth


def test_native_template_draft_dates_builtins_and_source_copy(rust_server):
    owner, user, _, _, desktop, _, _ = connect()
    route = '/api/note-drafts/template'
    dates = ['2026-10-13T22:05:00+02:00','2026-10-13 22:05','2026-10-13','2026-10-13T22:05Z',
             '2026-10-13_22:05:00Z',1720000000,1720000000000,'1720000000','-1']
    for client in (owner, desktop):
        for builtin in ('project','meeting'):
            for now in dates:
                body = {'title':'  {{date}}\n  Title   ','now':now,'builtin':builtin}
                expected = owner.post(route, json=body)
                actual = rust_server.post(route, headers=auth(client), json=body)
                assert actual.status_code == expected.status_code == 200
                assert actual.json() == expected.json(), (now,builtin)
    text = '---\nunknown: yes\ntags: [plan]\n---\n# Old\n\n{{title}} {{date}} {{time}} {{unknown}} {{{{date}} {{{date}} {{\t title\n}}'
    note = owner.post('/api/documents', json={'title':'Template','body':text,'collection':'Vorlagen'}).json()
    body = {'title':'{{date}}','now':dates[0],'source_id':note['id'],'revision':note['revision']}
    expected = owner.post(route, json=body)
    actual = rust_server.post(route, headers=auth(desktop), json=body)
    assert actual.status_code == expected.status_code == 200
    assert actual.json() == expected.json()
    assert owner.get('/api/documents/'+note['id']).json()['body'] == text
    assert rust_server.post(route, headers=auth(desktop), json={**body,'revision':99}).status_code == 409
    other, _ = account()
    assert rust_server.post(route, headers=auth(other), json=body).status_code == 404
    for changes in ({'builtin':'project'}, {'source_id':None}, {'title':'   '}, {'now':'2026-10-13T23:59:60Z'}, {'now':'not-a-date'}):
        payload = {**body,**changes}
        assert rust_server.post(route, headers=auth(owner), json=payload).status_code == owner.post(route, json=payload).status_code
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM documents WHERE data_owner=%s', (user['data_owner'],)).fetchone()['n'] == 1


def test_native_daily_note_mixed_race_reopens_and_preserves_content(rust_server):
    owner, _, _, _, desktop, _, _ = connect()
    route = '/api/notes/daily'
    def daily(index):
        client = owner if index%2 else desktop
        response = rust_server.post(route, headers=auth(client), json={'day':'2026-10-13'}) if index%3 else owner.post(route, json={'day':'2026-10-13'})
        assert response.status_code == 200, response.text
        return response.json()
    with ThreadPoolExecutor(max_workers=6) as pool:
        values = list(pool.map(daily, range(6)))
    assert len({v['id'] for v in values}) == 1
    note = values[0]
    assert note['note_path'] == 'Journal/2026-10-13.md' and note['tags'] == [] and note['can_write']
    assert rust_server.post(route, headers=auth(desktop), json={'day':'2026-10-13'}).json() == owner.post(route, json={'day':'2026-10-13'}).json()
    owner.patch('/api/documents/'+note['id'], json={'revision':1,'title':'My day','body':'Keep #actual'}).raise_for_status()
    reopened = rust_server.post(route, headers=auth(desktop), json={'day':'2026-10-13'}).json()
    assert reopened['body'] == 'Keep #actual' and reopened['tags'] == ['actual']
    for day in ['2026-02-30','0000-01-01','invalid',1720000000]:
        assert rust_server.post(route, headers=auth(owner), json={'day':day}).status_code == 422
    for day in [0,'0',1720051200,'2026-10-14T00:00:00Z']:
        actual = rust_server.post(route, headers=auth(owner), json={'day':day})
        expected = owner.post(route, json={'day':day})
        assert actual.status_code == expected.status_code == 200
        assert actual.json() == expected.json()


def test_native_capture_mobile_notes_grant_and_csrf(rust_server):
    owner, _, mobile, device = paired_mobile()
    access = '/api/devices/'+device+'/data-access'
    def allow(areas):
        response = owner.put(access, json={'areas':areas,'revision':owner.get(access).json()['revision']})
        response.raise_for_status()
    allow(['notes'])
    for path, body in [('/api/note-drafts/template',{'title':'Test','now':'2026-10-13T22:00:00+02:00','builtin':'meeting'}),('/api/notes/daily',{'day':'2026-10-15'})]:
        assert rust_server.post(path, json=body).status_code == 403
        assert rust_server.post(path, headers=auth(mobile), json=body).status_code == 200
        allow(['drive'])
        assert rust_server.post(path, headers=auth(mobile), json=body).status_code == 403
        allow(['notes'])


def test_native_capture_datetime_boundaries_match_typed_input(rust_server):
    owner, _ = account()
    route = '/api/note-drafts/template'
    values = ['0001-01-01','9999-12-31T23:59:59.999999Z','0000-01-01',
              '2026-11-07t01:02:03.123456789z','2026-01-01T00:00:00+23:59',
              '2026-01-01T00:00:00+24:00','2026-01-01T00:00:59.999999999',
              '2026-01-01T00:00:59,123','2026-1-1',' 2026-01-01','1e3','+1','.5','-.5',
              '1720000019.9999999','-0.0000005','0.0000005',None,True,[],{},
              -62135596800,253402300799999,20000000000,20000000001]
    for now in values:
        payload = {'title':'Time','now':now,'builtin':'meeting'}
        expected = owner.post(route, json=payload)
        actual = rust_server.post(route, headers=auth(owner), json=payload)
        assert actual.status_code == expected.status_code, (now,actual.text,expected.text)
        if expected.status_code == 200:
            assert actual.json() == expected.json(), now

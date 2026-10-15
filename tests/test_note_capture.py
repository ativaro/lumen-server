from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from server.note_capture import render_template
from test_auth import account


def test_template_is_single_pass_and_preserves_properties():
    text = '---\nunknown: yes\ntags: [plan]\n---\n# Old\n\n{{title}} {{date}} {{time}} {{unknown}}'
    result = render_template(text, '{{date}}', datetime.fromisoformat('2026-10-13T22:05:00+02:00'))
    assert result['body'] == '---\nunknown: yes\ntags: [plan]\n---\n# {{date}}\n\n{{date}} 2026-10-13 22:05 {{unknown}}'


def test_daily_reopens_without_overwriting_and_template_rights(isolated_database):
    owner, user = account()
    other, _ = account()
    def daily():
        response = owner.post('/api/notes/daily', json={'day':'2026-10-13'})
        response.raise_for_status(); return response.json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _:daily(), range(2)))
    assert first['id'] == second['id'] and first['note_path'] == 'Journal/2026-10-13.md'
    owner.patch('/api/documents/'+first['id'], json={'title':'My day','body':'Keep this','revision':1}).raise_for_status()
    assert daily()['body'] == 'Keep this'
    assert owner.post('/api/notes/daily', json={'day':'2026-02-30'}).status_code == 422
    template = owner.post('/api/documents', json={'title':'Custom','body':'# Old\n\n{{title}}','collection':'Vorlagen'}).json()
    assert template['id'] in {r['id'] for r in owner.get('/api/note-templates').json()}
    assert template['id'] not in {r['id'] for r in other.get('/api/note-templates').json()}
    payload = {'title':'Copied','now':'2026-10-13T22:05:00+02:00','source_id':template['id'],'revision':1}
    assert other.post('/api/note-drafts/template', json=payload).status_code == 404
    assert owner.post('/api/note-drafts/template', json={**payload,'revision':2}).status_code == 409
    response = owner.post('/api/note-drafts/template', json=payload); response.raise_for_status()
    assert response.json()['body'] == '# Copied\n\nCopied'
    assert owner.get('/api/documents/'+template['id']).json()['body'] == '# Old\n\n{{title}}'


def test_capture_mobile_grants_and_no_template_side_effects(isolated_database):
    from test_mobile_scopes import paired_mobile
    from server.db import connection
    owner, user, mobile, identity = paired_mobile()
    access = '/api/devices/' + identity + '/data-access'
    def allow(areas):
        owner.put(access, json={'areas': areas, 'revision': owner.get(access).json()['revision']}).raise_for_status()
    allow(['notes'])
    response = mobile.get('/api/note-templates'); assert response.status_code == 200, response.text
    draft = {'title':'Test','now':'2026-10-13T22:00:00+02:00','builtin':'project'}
    assert mobile.post('/api/note-drafts/template', json=draft).status_code == 200
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM documents').fetchone()['n'] == 0
    mobile.post('/api/notes/daily', json={'day':'2026-10-13'}).raise_for_status()
    allow(['drive'])
    assert mobile.get('/api/note-templates').status_code == 403
    assert mobile.post('/api/note-drafts/template', json=draft).status_code == 403
    assert mobile.post('/api/notes/daily', json={'day':'2026-10-14'}).status_code == 403

"""Checklist items of a note: one reading for lists and ticking, at the read revision, with the note's rights."""
from uuid import uuid4

from database import connection
from test_account_sync import share
from test_auth import account
from test_desktop_app_session import connect
from test_rust_api import rust_server as rust_server, auth

BODY = '# Tag\n\n- [ ] Einkauf planen\n- [x] Sicherung prüfen\n- [ ] \n\n```\n- [ ] Code\n```\n'


def test_checklist_is_listed_and_ticked_at_the_read_revision(rust_server):
    owner, user, _, _, desktop, _, _ = connect()
    note = owner.post('/api/documents', json={'title': 'Tag', 'body': BODY, 'collection': 'Journal'}).json()
    # Boxes without text and boxes inside code do not count.
    assert note['checklist'] == {'done': 1, 'total': 2, 'open': [{'line': 2, 'text': 'Einkauf planen'}]}
    listed = rust_server.get('/api/documents?kind=note&collection=Journal', headers=auth(owner)).json()
    assert [row['checklist'] for row in listed] == [note['checklist']]
    assert owner.get('/api/documents/'+note['id']).json()['checklist'] == note['checklist']

    route = '/api/notes/'+note['id']+'/checklist'
    ticked = rust_server.post(route, headers=auth(desktop), json={'revision': 1, 'line': 2, 'done': True})
    assert ticked.status_code == 200, ticked.text
    value = ticked.json()
    assert value['revision'] == 2 and value['body'] == BODY.replace('- [ ] Einkauf', '- [x] Einkauf')
    assert value['checklist'] == {'done': 2, 'total': 2, 'open': []} and value['title'] == 'Tag' and value['collection'] == 'Journal'

    # A revision the note has not reached and lines that are no item with text change nothing.
    assert rust_server.post(route, headers=auth(owner), json={'revision': 9, 'line': 3, 'done': False}).status_code == 409
    for line in (0, 4, 7, 99):
        assert rust_server.post(route, headers=auth(owner), json={'revision': 2, 'line': line, 'done': True}).status_code == 409, line
    for body in ({'revision': 2, 'line': 2}, {'revision': '2', 'line': 2, 'done': True}, {'revision': 2, 'line': -1, 'done': True}):
        assert rust_server.post(route, headers=auth(owner), json=body).status_code == 422, body
    assert owner.get('/api/documents/'+note['id']).json()['revision'] == 2

    back = owner.post(route, json={'revision': 2, 'line': 2, 'done': False})
    assert back.status_code == 200 and back.json()['body'] == BODY and back.json()['revision'] == 3
    # A tick from a list two revisions behind lands on its own line; what was changed since stays.
    added = owner.patch('/api/documents/'+note['id'], json={'revision': 3, 'title': 'Tag', 'body': 'Neu\n'+BODY}).json()
    late = rust_server.post(route, headers=auth(owner), json={'revision': 1, 'line': 3, 'done': False})
    assert late.status_code == 200, late.text
    ticked_late = added['body'].replace('- [x] Sicherung', '- [ ] Sicherung')
    assert (late.json()['body'], late.json()['revision']) == (ticked_late, 5)

    # Other accounts do not see the note; a reader of a shared note sees it and cannot tick.
    stranger, _ = account()
    assert rust_server.post(route, headers=auth(stranger), json={'revision': 5, 'line': 3, 'done': True}).status_code == 404
    reader, person = account()
    shared = share(user, person, 'reader')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (shared, note['id']))
    assert rust_server.get('/api/documents/'+note['id'], headers=auth(reader)).json()['checklist']['open'] == late.json()['checklist']['open']
    assert rust_server.post(route, headers=auth(reader), json={'revision': 5, 'line': 3, 'done': True}).status_code == 403
    assert owner.get('/api/documents/'+note['id']).json()['body'] == ticked_late


def test_discussing_a_note_attaches_its_saved_revision_and_needs_ai_access(rust_server):
    """The request of the Notes sheet "Mit Lumen besprechen": an ordinary task with the note as a reference."""
    owner, user, _, _, _, _, _ = connect()

    def ask(row):
        return owner.post('/api/tasks', json={'prompt': 'Kurz zusammenfassen', 'kind': 'assistant', 'idempotency_key': str(uuid4()),
                                               'attachments': [{'id': row['id'], 'kind': 'note', 'revision': row['revision'], 'mode': 'reference'}]})

    note = owner.post('/api/documents', json={'title': 'Tag', 'body': BODY, 'ai_allowed': True}).json()
    # Whatever revision the sheet knew, the note is attached as it stands.
    for known in (2, 1):
        task = ask({**note, 'revision': known})
        assert task.status_code == 200, task.text
        with connection(user['id']) as db:
            refs = db.execute('SELECT attachments FROM tasks WHERE id=%s', (task.json()['id'],)).fetchone()['attachments']
        assert [(ref['id'], ref['revision'], ref['mode']) for ref in refs] == [(note['id'], 1, 'reference')]
    # Nothing is proposed or changed by asking.
    assert owner.get('/api/tasks/'+task.json()['id']+'/proposals').json() == []
    assert owner.get('/api/documents/'+note['id']).json()['revision'] == 1
    # A note without AI access cannot be attached.
    locked = owner.post('/api/documents', json={'title': 'Privat', 'body': 'Nur für mich', 'ai_allowed': False}).json()
    assert locked['ai_allowed'] is False and ask(locked).status_code >= 400

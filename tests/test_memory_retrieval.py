from server.db import connection
from server.memory_retrieval import memories
from test_auth import account


def test_authorized_search_and_current_revisions(isolated_database):
    client, user = account()
    other, stranger = account()
    def add(c, u, title, body, confirmed=True):
        return c.post('/api/documents', json=dict(kind='memory',title=title,body=body,confirmed=confirmed)).json()
    visible = add(client,user,'Datenbank','Atlas verwendet PostgreSQL 17')
    add(client,user,'Nicht bestätigt','Atlas PostgreSQL',False)
    add(other,stranger,'Fremd','Atlas PostgreSQL')
    with connection(user['id']) as db:
        assert [str(r['id']) for r in memories(db,'Atlas PostgreSQL')] == [visible['id']]
        assert memories(db,'') == []
        assert len(memories(db,'',browse=True)) == 1
    change=client.patch('/api/documents/'+visible['id'],json=dict(title='Datenbank',body='Atlas verwendet SQLite',revision=1,confirmed=True))
    assert change.status_code==200,change.text
    with connection(user['id']) as db:
        assert memories(db,'PostgreSQL') == []
        assert memories(db,'SQLite')[0]['revision'] == 2


def test_note_search_uses_shared_ranking_and_rechecks_consent(isolated_database):
    from server import memory_retrieval as retrieval
    client, user = account()
    other, stranger = account()
    def add(owner, person, allowed):
        response = owner.post('/api/documents', json=dict(kind='note',title='Anreise',body='Der Bus fährt zur Station Nord.',ai_allowed=allowed))
        response.raise_for_status(); return response.json()
    visible=add(client,user,True);add(client,user,False);add(other,stranger,True)
    with connection(user['id']) as db:
        assert [str(row['id']) for row in retrieval.notes(db,'Bus Station Nord')]==[visible['id']]
    # Revocation excludes subsequent retrieval.
    client.patch('/api/documents/'+visible['id'],json=dict(title=visible['title'],body=visible['body'],revision=1,ai_allowed=False)).raise_for_status()
    with connection(user['id']) as db:
        assert retrieval.notes(db,'Bus Station Nord')==[]

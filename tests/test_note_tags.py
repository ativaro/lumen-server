from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import note_tags
from server.db import connection
from test_auth import account


@pytest.mark.parametrize(('body', 'expected'), [
    ('---\ntags: [Projekt/Grün, OFFEN]\n---\n#offen #Straße', ['offen', 'projekt/grün', 'strasse']),
    ('# Titel\n`#code` [link](https://x/#fragment) \\#escaped\n~~~\n#fenced\n~~~\n#echt', ['echt']),
    ('---\ntags:\n  - Japan/日本語\n  - privat\n---\n#123 #bad//tag', ['japan/日本語', 'privat']),
    ('---\ntags: [kaputt\n---\n#editierbar', ['editierbar']),
    ('---\ntags: offen, privat\n---\n#offen', ['offen', 'privat']),
])
def test_tag_rules(body, expected):
    assert note_tags.tags(body) == expected


def test_search_terms_and_limit_fail_explicitly(monkeypatch):
    assert note_tags.search_terms('Bericht #Projekt #OFFEN') == ('Bericht', ['projekt', 'offen'])
    assert note_tags.search_terms('text  with spaces') == ('text  with spaces', [])
    with pytest.raises(HTTPException) as error:
        note_tags.search_terms('#bad//tag')
    assert error.value.status_code == 422
    monkeypatch.setattr(note_tags, 'SCAN_LIMIT', 10)
    with pytest.raises(HTTPException) as error:
        note_tags.page(iter([dict(kind='note', body='#a'), dict(kind='note', body='too much text')]), ['a'], 0)
    assert error.value.status_code == 422  # Never return a silently incomplete result.


def test_tags_filter_before_pagination_and_recheck_current_content(isolated_database):
    client, user = account()
    workspace = str(user['workspace_id'])
    ids = [uuid4() for _ in range(105)]
    with connection() as db:
        for index, identity in enumerate(ids):
            db.execute("INSERT INTO documents(id,workspace_id,author_id,kind,title,body,note_path) VALUES(%s,%s,%s,'note',%s,%s,%s)",
                       (identity, workspace, user['id'], f'Bericht {index:03}', '---\ntags: [Projekt/Grün, OFFEN]\n---', f'Archiv/{index}.md'))
        # A newer non-match must not hide older matching notes.
        for _ in range(105):
            db.execute("INSERT INTO documents(id,workspace_id,author_id,kind,title,body,updated) VALUES(%s,%s,%s,'note','Andere','#anderes',now()+interval '1 second')", (uuid4(), workspace, user['id']))
    params = dict(q='Bericht #projekt #OFFEN')
    first = client.get('/api/documents', params=params); first.raise_for_status()
    second = client.get('/api/documents', params={**params, 'offset': 100}); second.raise_for_status()
    assert len(first.json()) == 100 and len(second.json()) == 5
    assert len({row['id'] for row in first.json() + second.json()}) == 105
    assert first.json()[0]['tags'] == ['offen', 'projekt/grün']
    assert client.get('/api/documents', params={**params, 'collection': 'Andere'}).json() == []
    assert client.get('/api/documents', params={**params, 'ai_only': True}).json() == []
    assert len(client.get('/api/documents', params=dict(q='#projekt')).json()) == 100
    with connection() as db:
        db.execute("UPDATE documents SET body='#erledigt' WHERE id=ANY(%s)", (ids,))
    assert client.get('/api/documents', params=params).json() == []
    current = client.get('/api/documents/' + str(ids[0])); current.raise_for_status()
    assert current.json()['tags'] == ['erledigt']
    other, _ = account()
    assert client.get('/api/documents', params={'q':'#erledigt'}).json()
    foreign_list = other.get('/api/documents', params={'q':'#erledigt'})
    assert foreign_list.status_code == 200 and foreign_list.json() == []
    assert other.get('/api/documents/' + str(ids[0])).status_code == 404


def test_crud_returns_current_tags_and_does_not_tag_memories(isolated_database):
    client, user = account()
    created = client.post('/api/documents', json=dict( title='Test', body='#offen')).json()
    assert created['tags'] == ['offen']
    changed = client.patch('/api/documents/' + created['id'], json=dict(revision=1, title='Test', body='#fertig')).json()
    assert changed['tags'] == ['fertig']
    memory = client.post('/api/documents', json=dict( kind='memory', title='Test', body='#offen')).json()
    assert 'tags' not in memory
    result = client.get('/api/documents', params=dict(kind='memory', q='#offen'))
    assert [row['id'] for row in result.json()] == [memory['id']]
    client.delete('/api/documents/' + created['id'], params=dict(revision=changed['revision'])).raise_for_status()
    assert client.get('/api/documents', params=dict(q='#fertig')).json() == []

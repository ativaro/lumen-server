from uuid import uuid4

import pytest
from fastapi import HTTPException

from database import connection
from test_auth import account






def test_tags_filter_before_pagination_and_recheck_current_content(isolated_database):
    client, user = account()
    owner = user['data_owner']
    ids = [uuid4() for _ in range(105)]
    with connection() as db:
        for index, identity in enumerate(ids):
            db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path) VALUES(%s,%s,%s,'note',%s,%s,%s)",
                       (identity, owner, user['id'], f'Bericht {index:03}', '---\ntags: [Projekt/Grün, OFFEN]\n---', f'Archiv/{index}.md'))
        # A newer non-match must not hide older matching notes.
        for _ in range(105):
            db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body,updated) VALUES(%s,%s,%s,'note','Andere','#anderes',now()+interval '1 second')", (uuid4(), owner, user['id']))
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

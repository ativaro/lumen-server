from test_auth import account
from test_account_sync import share
from server.db import connection
from uuid import uuid4
import pytest

pytestmark = pytest.mark.usefixtures('isolated_database')


def test_documents_are_private_and_revision_checked():
    a, user = account()
    b, other = account()
    row = a.post('/api/documents', json=dict(title='Notiz',body='Geheim',kind='note')).json()
    assert row['title'] == 'Notiz'
    assert b.get('/api/documents/' + row['id']).status_code == 404
    assert b.get('/api/documents').json() == []
    assert b.get('/api/documents',params={'workspace':str(uuid4())}).status_code == 410
    route = '/api/documents/' + row['id']
    assert a.patch(route,json=dict(revision=99,title='Falsch',body='')).status_code == 409
    assert a.patch(route,json=dict(revision=1,title='Neu',body='Text')).json()['revision'] == 2


def test_shared_reader_cannot_write():
    a, user = account()
    b, other = account()
    shared = share(user,other)
    identity = uuid4()
    with connection() as db:
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note','Shared','Keep')",(identity,shared,user['id']))
    route = '/api/documents/' + str(identity)
    assert b.get(route).json()['can_write'] is False
    assert b.patch(route,json=dict(revision=1,title='Denied',body='')).status_code == 403
    assert a.get(route).json()['body'] == 'Keep'
    assert b.post('/api/documents',json=dict(title='Private reader note')).status_code == 200
    assert b.post('/api/documents',json=dict(title='No old selector',workspace_id=str(shared.project_id))).status_code == 422

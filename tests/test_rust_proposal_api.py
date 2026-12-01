"""HTTP controls preserve bodyless clients and permission checks."""
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

from test_auth import account
from test_rust_api import rust_server as rust_server, auth


def test_bodyless_approval_and_undo_keep_csrf_and_exact_revision(rust_server):
    owner, _ = account()
    document = owner.post('/api/documents', json=dict(title='Original',body='Keep',ai_allowed=True)).json()
    task = owner.post('/api/tasks', json=dict(kind='assistant',prompt='Test',idempotency_key=str(uuid4()))).json()
    response = rust_server.post('/api/tasks/'+task['id']+'/proposals', headers=auth(owner),
                               json=dict(document_id=document['id'],document_revision=1,title='Edited',body='Changed'))
    assert response.status_code == 200, response.text
    proposal = response.json()
    headers = auth(owner)
    headers.pop('X-Lumen-CSRF',None)
    headers.pop('x-lumen-csrf',None)
    assert rust_server.post('/api/proposals/'+proposal['id']+'/approve', headers=headers).status_code == 403
    approved = rust_server.post('/api/proposals/'+proposal['id']+'/approve', headers=auth(owner))
    assert approved.status_code == 200, approved.text
    undone = rust_server.post('/api/proposals/'+proposal['id']+'/undo', headers=auth(owner))
    assert undone.status_code == 200, undone.text
    assert undone.json()['body'] == 'Keep' and undone.json()['revision'] == 3
    assert rust_server.post('/api/proposals/'+proposal['id']+'/undo', headers=auth(owner)).status_code == 409


def test_repeated_concurrent_approval_is_exactly_once(rust_server):
    owner,_=account()
    task=owner.post('/api/tasks',json=dict(kind='assistant',prompt='Race',idempotency_key=str(uuid4()))).json()
    headers=auth(owner)
    for index in range(10):
        proposed=rust_server.post('/api/tasks/'+task['id']+'/proposals',headers=headers,
                                 json=dict(title='Concurrent '+str(index),body='One saved copy')).json()
        url='/api/proposals/'+proposed['id']+'/approve'
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes=list(pool.map(lambda _:rust_server.post(url,headers=headers).status_code,range(2)))
        assert sorted(codes)==[200,409]
    memories=owner.get('/api/documents',params=dict(kind='memory')).json()
    assert len(memories)==10

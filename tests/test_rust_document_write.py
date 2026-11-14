"""Browser document writes preserve CAS, durable replay, paths, and live authority."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from threading import Barrier
from uuid import uuid4
import pytest

from database import connection
from test_auth import account
from test_account_sync import share
from test_desktop_app_session import connect
from test_rust_api import rust_server as rust_server, auth




def test_native_document_write_validation_and_current_roles(rust_server):
    owner,user,_,_,desktop,_,_=connect()
    member,person=account()
    row=owner.post('/api/documents',json={'title':'Shared','body':'Keep'}).json()
    shared=share(user,person,'reader')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s',(shared,row['id']))
    path='/api/documents/'+row['id']
    body={'revision':1,'title':'Change','body':'Keep'}
    assert rust_server.patch(path,headers=auth(member),json=body).status_code==403
    assert rust_server.delete(path,headers=auth(member),params={'revision':1}).status_code==403
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='editor' WHERE project_id=%s AND user_id=%s",(shared.project_id,person['id']))
    assert rust_server.patch(path,headers=auth(member),json=body).status_code==200
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,person['id']))
    assert rust_server.patch(path,headers=auth(member),json={**body,'revision':2}).status_code==404
    for bad in ({'title':''},{'title':'x'*201},{'title':'x','extra':'bad'},{'title':'x','data_owner':None},{'title':'x','collection':'../bad'},{'title':'x','body':'x'*200001},{'title':'x','body':'\0'},{'title':'x','ai_override':'bad'}):
        assert rust_server.post('/api/documents',headers=auth(owner),json=bad).status_code==422,bad.keys()
    for kind in ('memory','project'):
        assert rust_server.post('/api/documents',headers=auth(desktop),json={'kind':kind,'title':'Denied'}).status_code==403
    assert rust_server.post('/api/documents',headers=auth(owner),json={'kind':'memory','title':'Too large','body':'x'*16001}).status_code==413


def test_native_document_mixed_retry_commits_one_revision(rust_server):
    owner,user=account()
    body={'operation_id':str(uuid4()),'title':'Concurrent','body':'Actual'}
    barrier=Barrier(2)
    def create(native):
        barrier.wait(timeout=5)
        return rust_server.post('/api/documents',headers=auth(owner),json=body) if native else owner.post('/api/documents',json=body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies=list(pool.map(create,[True,False]))
    assert [r.status_code for r in replies]==[200,200]
    assert replies[0].json()==replies[1].json()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE data_owner=%s",(user['data_owner'],)).fetchone()['n']==1






@pytest.mark.parametrize('revision',[1.0,True,'01',' 1 '])
def test_native_document_edit_accepts_existing_integer_inputs(rust_server,revision):
    owner,_=account()
    row=owner.post('/api/documents',json={'title':'Integer'}).json()
    result=rust_server.patch('/api/documents/'+row['id'],headers=auth(owner),json={'revision':revision,'title':'Same contract','body':''})
    assert result.status_code==200,result.text


def test_native_document_move_conflict_rolls_back_receipt_and_content(rust_server):
    owner,user=account()
    first=owner.post('/api/documents',json={'title':'Original','body':'Retained','collection':'A'}).json()
    second=owner.post('/api/documents',json={'title':'Occupied','body':'Other','collection':'B'}).json()
    with connection() as db:
        db.execute('UPDATE documents SET note_path=%s WHERE id=%s',('B/'+first['note_path'].split('/')[-1],second['id']))
    operation=str(uuid4())
    reply=rust_server.patch('/api/documents/'+first['id'],headers=auth(owner),json={'revision':1,'title':'Do not save','body':'Wrong','collection':'B','operation_id':operation})
    assert reply.status_code==409,reply.text
    assert owner.get('/api/documents/'+first['id']).json()==first
    with connection() as db:
        assert not db.execute('SELECT 1 FROM note_receipts WHERE operation_id=%s',(operation,)).fetchone()
        assert db.execute("SELECT count(*) n FROM events WHERE payload->>'id'=%s",(first['id'],)).fetchone()['n']==1


def test_native_document_receipt_quota_does_not_reject_retry(rust_server):
    owner,user=account()
    body={'operation_id':str(uuid4()),'title':'Retriable','body':'Exactly once'}
    first=rust_server.post('/api/documents',headers=auth(owner),json=body)
    assert first.status_code==200
    with connection() as db:
        db.execute("""INSERT INTO note_receipts(user_id,operation_id,fingerprint,document_id)
            SELECT %s,gen_random_uuid(),'synthetic',%s FROM generate_series(1,49999)""",(user['id'],first.json()['id']))
    assert rust_server.post('/api/documents',headers=auth(owner),json=body).json()==first.json()
    assert rust_server.post('/api/documents',headers=auth(owner),json={**body,'operation_id':str(uuid4())}).status_code==507

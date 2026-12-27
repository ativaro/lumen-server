"""Personal Inbox tasks: real RLS/DB/Objects, no mail account or model."""

import hashlib
import json
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from database import connection
from service_keys import cipher
from test_auth import account




@pytest.fixture
def inbox_target(monkeypatch, isolated_database):
    root=Path(tempfile.mkdtemp(prefix='lumen-inbox-test-',dir='/dev/shm'))
    (root/'.lumen-storage').write_text('owned-inbox-fixture')
    monkeypatch.setenv('LUMEN_STORAGE_ROOTS',json.dumps({'inbox-test':{'path':str(root),'marker':'owned-inbox-fixture'}}))
    identity=uuid4().hex
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,budget_bytes,reserve_bytes,reserve_percent) VALUES(%s,'Inbox fixture','filesystem',%s,now(),1048576,0,0)",(identity,cipher().encrypt(b'{"root":"inbox-test"}').decode()))
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('app_data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",(identity,))
    try:yield identity,root
    finally:
        assert root.parent==Path('/dev/shm') and root.name.startswith('lumen-inbox-test-') and not root.is_symlink()
        shutil.rmtree(root)


def draft(**changes):
    return dict(operation_id=str(uuid4()),title='Unterlagen für Freitag',body='Private unknown text '+uuid4().hex,due='2026-10-23',**changes)


def create(client,body):
    response=client.post('/api/inbox/tasks',json=body)
    assert response.status_code==200,response.text
    return response.json()


def test_tasks_body_external_metadata_private_and_restore(inbox_target):
    target,_=inbox_target;client,user=account();body=draft();task=create(client,body);url='/api/inbox/tasks/'+task['id']
    assert task['state']=='ready' and task['revision']==1 and not task['done'] and not task['trashed']
    assert 'body' not in task and 'body_key' not in task and 'owner_id' not in task
    assert client.get(url+'/content').json()=={'body':body['body']}
    assert client.get('/api/inbox/accounts').json()==[]
    with connection() as db:
        row=db.execute('SELECT * FROM inbox_tasks WHERE id=%s',(task['id'],)).fetchone()
        assert row['body_target']==target and row['body_size']==len(body['body'].encode())
        assert body['body'] not in str(row)
        obj=db.execute('SELECT * FROM storage_objects WHERE target_id=%s AND key=%s',(target,row['body_key'])).fetchone()
        assert obj['sha256']==hashlib.sha256(body['body'].encode()).hexdigest()
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==0
    done=client.patch(url,json={'revision':1,'done':True,'trashed':False}).json();assert done['revision']==2 and done['done']
    trashed=client.patch(url,json={'revision':2,'done':True,'trashed':True}).json();assert trashed['trashed']
    assert client.get('/api/inbox/tasks').json()['items']==[]
    assert client.get('/api/inbox/tasks?trash=true').json()['items'][0]['id']==task['id']
    assert create(client,body)==trashed
    assert client.patch(url,json={'revision':2,'done':False,'trashed':False}).status_code==409
    restored=client.patch(url,json={'revision':3,'done':True,'trashed':False}).json()
    assert restored['id']==task['id'] and restored['done'] and not restored['trashed'] and restored['revision']==4
    assert client.get(url+'/content').json()['body']==body['body']
    assert client.post('/api/inbox/tasks',json={**body,'body':'changed'}).status_code==409
    with connection() as db:assert db.execute('SELECT count(*) n FROM storage_objects').fetchone()['n']==1


def test_tasks_owner_auth_validation_and_caps(inbox_target):
    client,user=account();other,_=account();body=draft();task=create(client,body);url='/api/inbox/tasks/'+task['id']
    assert other.get('/api/inbox/tasks').json()['items']==[]
    for path in (url,url+'/content'):assert other.get(path).status_code==404
    assert other.patch(url,json={'revision':1,'done':True,'trashed':False}).status_code==404
    assert create(other,body)['id']!=task['id']
    with connection(user['id']) as db:assert db.execute('SELECT count(*) n FROM inbox_tasks').fetchone()['n']==1
    for changes in ({'title':''},{'title':' '*4},{'title':'x'*301},{'body':'x'*12001},{'body':'\0'},{'due':'2026-02-30'},{'owner_id':str(uuid4())},{'body_target':inbox_target[0]}):
        assert client.post('/api/inbox/tasks',json={**draft(),**changes}).status_code==422,changes
    maximum=create(client,{**draft(),'body':'😀'*12000});assert len(client.get('/api/inbox/tasks/'+maximum['id']+'/content').json()['body'].encode())==48000
    assert client.post('/api/inbox/tasks',json=draft(),headers={'X-Lumen-CSRF':''}).status_code==403


def test_tasks_storage_outage_preserves_metadata_restore_and_no_fallback(inbox_target):
    _,root=inbox_target;client,user=account();body=draft();task=create(client,body);url='/api/inbox/tasks/'+task['id']
    moved=root.with_name(root.name+'-offline');root.rename(moved)
    try:
        assert client.get(url+'/content').status_code==503
        assert client.get(url).json()['id']==task['id']
        assert client.patch(url,json={'revision':1,'done':False,'trashed':True}).status_code==200
        assert client.patch(url,json={'revision':2,'done':False,'trashed':False}).status_code==200
        assert client.post('/api/inbox/tasks',json=draft()).status_code==503
        assert client.get('/api/me').status_code==200
        with connection() as db:
            assert db.execute('SELECT count(*) n FROM inbox_tasks').fetchone()['n']==1
            assert db.execute('SELECT count(*) n FROM storage_objects').fetchone()['n']==1
    finally:moved.rename(root)
    assert client.get(url+'/content').json()['body']==body['body']


def test_tasks_unconfigured_and_full_are_bounded(inbox_target):
    target,_=inbox_target;client,user=account()
    with connection() as db:db.execute("DELETE FROM storage_classes WHERE name='app_data'")
    assert client.post('/api/inbox/tasks',json=draft()).status_code==409
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM inbox_tasks').fetchone()['n']==0
        db.execute("INSERT INTO storage_classes VALUES('app_data',%s)",(target,))
        db.execute('UPDATE storage_targets SET reserve_bytes=9223372036854775807 WHERE id=%s',(target,))
    body=draft();assert client.post('/api/inbox/tasks',json=body).status_code==507
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM inbox_tasks').fetchone()['n']==1
        assert db.execute('SELECT count(*) n FROM storage_objects').fetchone()['n']==0
        db.execute('UPDATE storage_targets SET reserve_bytes=0 WHERE id=%s',(target,))
    assert create(client,body)['state']=='ready'


def test_tasks_row_quota_counts_trash_pending_and_receipts_atomically(inbox_target):
    client,user=account();body=draft();first=create(client,body)
    with connection() as db:
        db.execute('''INSERT INTO inbox_tasks(id,owner_id,operation_id,fingerprint,title,trashed,state,body_target,body_key,body_size,body_sha256)
            SELECT gen_random_uuid(),owner_id,gen_random_uuid(),fingerprint,'Seed',i%%2=0,'pending',body_target,'inbox-seed-'||gen_random_uuid(),0,body_sha256
            FROM inbox_tasks CROSS JOIN generate_series(1,498) AS i WHERE id=%s''',(first['id'],))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda b:client.post('/api/inbox/tasks',json=b),[draft(),draft()]))
    assert sorted(r.status_code for r in results)==[200,507]
    assert create(client,body)['id']==first['id']
    rows=client.get('/api/inbox/tasks').json();assert len(rows['items'])==100 and rows['next']==100
    with connection() as db:assert db.execute('SELECT count(*) n FROM inbox_tasks').fetchone()['n']==500
    changed=client.patch('/api/inbox/tasks/'+first['id'],json={'revision':1,'done':True,'trashed':True}).json()
    assert changed['trashed'] and create(client,body)['trashed']
    assert client.patch('/api/inbox/tasks/'+first['id'],json={'revision':2,'done':True,'trashed':False}).status_code==200


def test_tasks_invalid_object_and_storage_policy_do_not_copy_body(inbox_target):
    target,_=inbox_target;client,user=account();body=draft();task=create(client,body)
    with connection() as db:
        db.execute('UPDATE inbox_tasks SET body_sha256=%s WHERE id=%s',('0'*64,task['id']))
    assert client.get('/api/inbox/tasks/'+task['id']+'/content').status_code==503
    assert client.get('/api/inbox/tasks/'+task['id']).status_code==200
    with connection() as db:
        db.execute('UPDATE storage_targets SET checked_at=NULL WHERE id=%s',(target,))
    assert client.post('/api/inbox/tasks',json=draft()).status_code==409
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM inbox_tasks').fetchone()['n']==1
        assert db.execute('SELECT count(*) n FROM storage_gc').fetchone()['n']==0


def test_tasks_empty_body_is_external_and_replay_after_trash_is_metadata_only(inbox_target):
    _,root=inbox_target;client,user=account();body={**draft(),'body':''};task=create(client,body);url='/api/inbox/tasks/'+task['id']
    assert client.get(url+'/content').json()['body']==''
    trash=client.patch(url,json={'revision':1,'done':False,'trashed':True}).json()
    moved=root.with_name(root.name+'-offline');root.rename(moved)
    try:assert create(client,body)==trash
    finally:moved.rename(root)


def test_edit_task_body_cas_and_replay_preserve_identity(inbox_target):
    owner, user = account()
    payload = dict(operation_id=str(uuid4()), title="Original", body="Original body")
    row = owner.post("/api/inbox/tasks", json=payload).json()
    path = "/api/inbox/tasks/" + row["id"]
    changed = dict(
        operation_id=str(uuid4()), revision=1, title="Edited", body="Edited body", due="2026-11-04"
    )
    result = owner.put(path, json=changed)
    assert result.status_code == 200, result.text
    assert result.json()["id"] == row["id"] and result.json()["revision"] == 2
    assert owner.get(path + "/content").json()["body"] == "Edited body"
    assert owner.put(path, json=changed).json()["revision"] == 2
    assert owner.put(path, json={**changed, "operation_id": str(uuid4())}).status_code == 409
    other, _ = account()
    assert other.put(path, json=changed).status_code == 404


def test_the_text_of_a_task_changes_although_its_mail_is_out_of_reach(inbox_target, monkeypatch, tmp_path):
    from psycopg.types.json import Jsonb
    from test_inbox import setup
    owner, user, cfg = setup(monkeypatch, tmp_path)
    message = uuid4()
    with connection(user["id"]) as db:
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,7,%s,false)",
                   (message, user["id"], cfg["id"], Jsonb({"subject": "Rechnung", "sender": "a@example.test", "labels": []})))
    body = draft(source_id=str(message))
    row = create(owner, body)
    with connection() as db:  # she has taken the mailbox out of Lumen since
        db.execute("UPDATE mail_accounts SET revoked=true WHERE id=%s", (cfg["id"],))
    changed = dict(operation_id=str(uuid4()), revision=row["revision"], title=body["title"], due=body["due"],
                   body="Neuer Text", source_id=str(message))
    saved = owner.put("/api/inbox/tasks/" + row["id"], json=changed)
    assert saved.status_code == 200, saved.text
    assert saved.json()["source_id"] == str(message)
    assert owner.get("/api/inbox/tasks/" + row["id"] + "/content").json() == {"body": "Neuer Text"}
    # A link named anew must still lead to a mail.
    other = owner.put("/api/inbox/tasks/" + row["id"], json={**changed, "operation_id": str(uuid4()),
                                                             "revision": saved.json()["revision"], "source_id": str(uuid4())})
    assert other.status_code == 404, other.text

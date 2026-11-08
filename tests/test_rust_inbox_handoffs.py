"""Real source reads are copied once through canonical Notes, project and task writers."""
from uuid import uuid4

import pytest
from server.db import connection
from test_auth import account
from test_desktop_inbox import connect
from test_rust_api import auth, rust_server as rust_server
from test_rust_mail_body import leaf
from test_rust_mail_folders import mailbox, imap_server as imap_server


def prepared(request,imap_server,monkeypatch,tmp_path):
    body=b'Original private mail. Please discuss the deadline.'
    imap_server['messages']={1:b'Subject: Shared source\r\nFrom: sender@example.test\r\n\r\n'}
    imap_server['body_parts']={'1':body}
    imap_server['bodystructure']=leaf('text/plain',body)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    native=request.getfixturevalue('rust_server')
    source=native.get('/api/inbox/accounts/'+cfg['id']+'/messages/1',headers=auth(owner),params={'validity':7})
    assert source.status_code==200,source.text
    return owner,user,cfg,native,source.json()


@pytest.mark.parametrize('target',['note','project','project_task','conversation'])
def test_native_handoff_keeps_source_models_and_one_receipt(imap_server,request,monkeypatch,tmp_path,target):
    owner,user,_,native,source=prepared(request,imap_server,monkeypatch,tmp_path)
    body=dict(operation_id=str(uuid4()),target=target)
    if target in ('project','project_task'):
        project=owner.post('/api/project-collections',json=dict(id=str(uuid4()),title='Selected project')).json()
        body['project_id']=project['id']
        if target=='project':body['project_revision']=project['revision']
    path='/api/inbox/messages/'+source['reference_id']+'/handoff'
    result=native.post(path,headers=auth(owner),json=body)
    assert result.status_code==200,result.text
    value=result.json()
    assert native.post(path,headers=auth(owner),json=body).json()==value
    assert owner.post(path,json=body).json()==value
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM inbox_handoff_receipts').fetchone()['n']==1
        if target=='note':
            row=db.execute('SELECT * FROM documents WHERE id=%s',(value['id'],)).fetchone()
            assert source['body'] in row['body'] and source['reference_id'] in row['body']
            assert row['ai_override'] is False
        elif target=='project':
            row=db.execute("SELECT w.* FROM project_web_links w JOIN project_collection_links l ON l.resource_id=w.id WHERE l.project_id=%s AND l.kind='url'",(project['id'],)).fetchone()
            assert source['reference_id'] in row['url']
        elif target=='project_task':
            row=db.execute('SELECT * FROM project_items WHERE id=%s',(value['id'],)).fetchone()
            assert row['kind']=='manual' and not row['done'] and row['revision']==1
            assert source['body'] in row['notes'] and source['reference_id'] in row['notes']
        else:
            row=db.execute('SELECT * FROM tasks WHERE id=%s',(value['id'],)).fetchone()
            assert row['kind']=='assistant' and row['state']=='queued' and row['tools_enabled'] is False
            assert source['body'] in row['prompt'] and source['reference_id'] in row['prompt']
    foreign,_=account()
    assert native.post(path,headers=auth(foreign),json=body).status_code==404
    assert native.post(path,headers=auth(owner),json={**body,'target':'project' if target=='note' else 'note','project_id':str(uuid4())}).status_code in (404,409,422)


def test_native_destination_grants_and_withdrawal(imap_server,request,monkeypatch,tmp_path):
    owner,user,_,native,source=prepared(request,imap_server,monkeypatch,tmp_path)
    _,limited=connect(owner,user,['inbox'])
    assert native.get('/api/inbox/destinations',headers=auth(limited)).json()==dict(notes=False,projects=False,tasks=False)
    path='/api/inbox/messages/'+source['reference_id']+'/handoff'
    assert native.post(path,headers=auth(limited),json=dict(operation_id=str(uuid4()),target='note')).status_code==403
    device,full=connect(owner,user,['inbox','notes','projects','tasks'])
    assert native.get('/api/inbox/destinations',headers=auth(full)).json()==dict(notes=True,projects=True,tasks=True)
    owner.post('/api/project-collections',json=dict(id=str(uuid4()),title='Visible')).raise_for_status()
    assert native.get('/api/inbox/projects',headers=auth(full)).json()==owner.get('/api/inbox/projects').json()
    changed=[]
    def revoke(_):
        if changed:return
        changed.append(True)
        with connection() as db:db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],))
    imap_server['on_part']=revoke
    value=native.post(path,headers=auth(full),json=dict(operation_id=str(uuid4()),target='note'))
    assert changed and value.status_code==403,value.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM documents').fetchone()['n']==0
        assert db.execute('SELECT count(*) n FROM inbox_handoff_receipts').fetchone()['n']==0


def test_native_completed_analysis_can_be_copied_only_from_same_mail(imap_server,request,monkeypatch,tmp_path):
    from server import mail_transport
    owner,user,_,native,source=prepared(request,imap_server,monkeypatch,tmp_path)
    monkeypatch.setattr(mail_transport,'inbox',lambda *a,**k:dict(source))
    response=owner.post('/api/inbox/messages/'+source['reference_id']+'/analyses',json=dict(operation_id=str(uuid4()),purpose='summary'))
    assert response.status_code==200,response.text
    analysis=response.json()
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='completed',result='Reviewed private summary' WHERE id=%s",(analysis['task_id'],))
    path='/api/inbox/messages/'+source['reference_id']+'/handoff'
    value=native.post(path,headers=auth(owner),json=dict(operation_id=str(uuid4()),target='note',analysis_id=analysis['id']))
    assert value.status_code==200,value.text
    with connection(user['id']) as db:
        row=db.execute('SELECT body FROM documents WHERE id=%s',(value.json()['id'],)).fetchone()
        assert row['body'].startswith('Reviewed private summary') and source['reference_id'] in row['body']
    assert native.post(path,headers=auth(owner),json=dict(operation_id=str(uuid4()),target='note',analysis_id=str(uuid4()))).status_code==404


def test_native_analysis_copy_rechecks_original_device(imap_server,request,monkeypatch,tmp_path):
    from server import mail_transport
    owner,user,_,native,source=prepared(request,imap_server,monkeypatch,tmp_path)
    monkeypatch.setattr(mail_transport,'inbox',lambda *a,**k:dict(source))
    device,client=connect(owner,user,['inbox','notes'])
    response=client.post('/api/inbox/messages/'+source['reference_id']+'/analyses',json=dict(operation_id=str(uuid4()),purpose='summary'))
    assert response.status_code==200,response.text
    result=response.json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Private analysis' WHERE id=%s",(result['task_id'],))
        db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],))
    body=dict(operation_id=str(uuid4()),target='note',analysis_id=result['id'])
    copied=native.post('/api/inbox/messages/'+source['reference_id']+'/handoff',headers=auth(owner),json=body)
    assert copied.status_code==403,copied.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM documents').fetchone()['n']==0

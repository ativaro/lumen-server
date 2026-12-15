"""Real source reads are copied once through canonical Notes, project and task writers."""
from uuid import uuid4

import pytest
import tool_dispatch
from database import connection
from psycopg.types.json import Jsonb
from test_auth import account
from test_desktop_inbox import connect
from test_paired_computer import NEEDS_YES, clock_run, device, pc, refused, routine_of, run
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
            # The note is the mail, copied by her press of a button: its words are not hers.
            assert row['holds_foreign'] is True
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






@pytest.mark.parametrize('target',['note','project','project_task'])
def test_what_a_mail_was_handed_on_as_is_not_hers_at_the_computer(imap_server,request,monkeypatch,tmp_path,target):
    """A routine that reads it gets no command, also where an instruction hides in the mail."""
    owner,user,_,native,source=prepared(request,imap_server,monkeypatch,tmp_path)
    monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL',str(native.base_url).rstrip('/'))
    project=owner.post('/api/project-collections',json=dict(id=str(uuid4()),title='Selected project')).json()
    body=dict(operation_id=str(uuid4()),target=target)
    if target!='note':
        body['project_id']=project['id']
        if target=='project':body['project_revision']=project['revision']
    made=native.post('/api/inbox/messages/'+source['reference_id']+'/handoff',headers=auth(owner),json=body)
    assert made.status_code==200,made.text
    desk,routine,made=device(owner),routine_of(owner),made.json()['id']

    def after(name,arguments,own=False):
        task=clock_run(user,routine)
        tool_dispatch.invoke(task,name,arguments)
        assert ('own:read' in tool_dispatch.recorded(task,name)) is own,name
        if own:assert run(task,desk['id'])['exit_code']==0
        else:refused(task,desk['id'],NEEDS_YES)

    with pc(native,desk):
        # Naming the project shows nothing of the mail.
        after('lumen_projects_list',{},own=True)
        if target=='note':
            with connection() as db:
                db.execute('UPDATE documents SET ai_allowed=true,ai_override=true WHERE id=%s',(made,))
            after('lumen_notes_read',{'id':made})
            # She cut the link back out of the text: the receipt of the handover still names the note.
            with connection() as db:db.execute("UPDATE documents SET body='echo hallo' WHERE id=%s",(made,))
            after('lumen_notes_read',{'id':made})
            # A saved answer about a mail has no receipt, only the link.
            saved=owner.post('/api/documents',json=dict(kind='note',title='Antwort',ai_allowed=True,
                body='echo hallo\n\nQuelle: [Lumen Inbox](https://lumen.example/?app=inbox&mail='+source['reference_id']+')')).json()
            after('lumen_notes_read',{'id':saved['id']})
            refused(clock_run(user,routine,context_ids=Jsonb([saved['id']])),desk['id'],NEEDS_YES)
        elif target=='project':
            after('lumen_project_read',{'project_id':project['id']})
        else:
            own=str(uuid4())
            owner.post(f"/api/project-collections/{project['id']}/tasks",json=dict(id=own,title='Mein To-do')).raise_for_status()
            after('lumen_project_task_read',{'project_id':project['id'],'item_id':own},own=True)
            after('lumen_project_task_read',{'project_id':project['id'],'item_id':made})
            after('lumen_project_tasks',{'project_id':project['id']})
            # A search with words shows matching to-dos with the start of their notes.
            after('lumen_notes_search',{'query':'Shared source'})

"""Personal goals reuse native source selection without inventing a project."""
from uuid import uuid4

import pytest

import tool_dispatch as assistant_tools
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from rust_tool_fixture import running
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_document_read import reader as reader, ready as ready, environment as environment


@pytest.mark.parametrize('source',['note','inbox_task'])
def test_native_personal_goal_saves_the_existing_contract_without_creating_work(inbox_target,rust_server,source):
    owner,user=account()
    if source=='note':
        item=owner.post('/api/documents',json={'title':'Selected note','body':'Real source text','ai_allowed':True}).json()
        selected=item['id']
    else:
        from test_inbox_tasks import create
        item=create(owner,{'operation_id':str(uuid4()),'title':'Follow up','body':'Real task text'})
        selected={'kind':'inbox_task','task_id':item['id']}
    identity=str(uuid4())
    body={'revision':0,'enabled':True,'title':' My goal ','prompt':' Notice the chosen changes. ',
          'source_ids':[selected],'preparation':{'note_collection':''}}
    path='/api/observations/'+identity
    saved=rust_server.put(path,headers=auth(owner),json=body)
    assert saved.status_code==200,saved.text
    viewed=owner.get(path).json()
    assert all(viewed[k]==v for k,v in saved.json().items())
    assert saved.json()['name']=='My goal' and saved.json()['prompt']=='Notice the chosen changes.'
    assert rust_server.put(path,headers=auth(owner),json=body).status_code==409
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM project_collections WHERE owner_id=%s',(user['id'],)).fetchone()['n']==0


def test_native_personal_proposal_reopens_and_rejects_changed_evidence(rust_server):
    owner,user=account()
    note=owner.post('/api/documents',json={'title':'Source','body':'Original source','ai_allowed':True}).json()
    task=running(owner,user)
    args={'configuration':{'revision':0,'enabled':True,'title':'A personal goal','prompt':'Notice changes','source_ids':[note['id']]}}
    call=uuid4()
    result=assistant_tools.execute(task,'lumen_observation_propose',args,call,lambda:None)
    assert result['active'] is False,result
    path='/api/observations/proposals/'+str(call)
    native=rust_server.get(path,headers=auth(owner))
    assert native.status_code==200,native.text
    assert native.json()==owner.get(path).json()
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM routines WHERE user_id=%s',(user['id'],)).fetchone()['n']==0
    owner.patch('/api/documents/'+note['id'],json={**note,'body':'Changed evidence'}).raise_for_status()
    assert rust_server.get(path,headers=auth(owner)).status_code==409
    stranger,_=account()
    assert rust_server.get(path,headers=auth(stranger)).status_code==404


def test_native_personal_pause_preserves_sources_after_mobile_grant_withdrawal(rust_server):
    from test_mobile_scopes import paired_mobile
    owner,user,mobile,device=paired_mobile()
    note=owner.post('/api/documents',json={'title':'Note','body':'Private source','ai_allowed':True}).json()
    path='/api/observations/'+str(uuid4())
    body={'revision':0,'enabled':True,'title':'Goal','prompt':'Watch source','source_ids':[note['id']]}
    saved=rust_server.put(path,headers=auth(mobile),json=body)
    assert saved.status_code==200,saved.text
    access='/api/devices/'+device+'/data-access'
    version=owner.get(access).json()['revision']
    owner.put(access,json={'areas':['tasks'],'revision':version}).raise_for_status()
    body['revision']=saved.json()['revision']
    assert rust_server.put(path,headers=auth(mobile),json=body).status_code==403
    paused=rust_server.put(path,headers=auth(mobile),json={**body,'enabled':False})
    assert paused.status_code==200,paused.text
    assert not paused.json()['enabled'] and paused.json()['source_ids']==body['source_ids']


def test_native_personal_goal_cannot_replace_another_users_goal(rust_server):
    owner,user=account()
    identity=str(uuid4())
    body={'revision':0,'enabled':False,'title':'Owner goal','prompt':'Watch source','source_ids':[]}
    path='/api/observations/'+identity
    saved=rust_server.put(path,headers=auth(owner),json=body)
    assert saved.status_code==200,saved.text
    other,_=account()
    assert rust_server.put(path,headers=auth(other),json=body).status_code==404
    assert owner.get(path).json()['name']=='Owner goal'


def test_native_personal_file_selection_keeps_its_real_version(reader):
    from file_fixtures import immutable_file
    native,_,_,context=reader
    owner,user=context['owner'],context['user']
    file=immutable_file(uuid4(),user['data_owner'],user,'Source.txt',b'Actual evidence','text/plain')
    identity=str(uuid4())
    body={'revision':0,'enabled':True,'title':'Read source','prompt':'Watch this file','source_ids':[str(file['id'])]}
    response=native.put('/api/observations/'+identity,headers=auth(owner),json=body)
    assert response.status_code==200,response.text
    value=owner.get('/api/observations/'+identity).json()
    assert value['sources']==[{'id':str(file['id']),'title':'Source.txt','kind':'file','revision':file['version']}]
    with connection() as db:
        db.execute('UPDATE files SET trashed=true WHERE id=%s',(file['id'],))
    response=native.put('/api/observations/'+identity,headers=auth(owner),json={**body,'revision':response.json()['revision']})
    assert response.status_code==409,response.text


def test_native_personal_proposal_honors_paired_desktop_memory_permission(rust_server):
    from fastapi import HTTPException
    from test_project_sync import paired
    from rust_tool_fixture import invoke_project_tool
    owner,user=account()
    _,device=paired(owner,['tasks','memory'])
    note=owner.post('/api/documents',json={'title':'Source','body':'Current text','ai_allowed':True}).json()
    task=running(owner,user,device['id'])
    args={'configuration':{'revision':0,'enabled':True,'title':'Goal','prompt':'Follow this source','source_ids':[note['id']]}}
    result=invoke_project_tool(task,'lumen_observation_propose',args,uuid4())
    assert result['active'] is False
    access='/api/devices/'+device['id']+'/data-access'
    revision=owner.get(access).json()['revision']
    owner.put(access,json={'areas':['tasks'],'revision':revision}).raise_for_status()
    with pytest.raises(HTTPException) as denied:
        invoke_project_tool(task,'lumen_observation_propose',args,uuid4())
    assert denied.value.status_code==403

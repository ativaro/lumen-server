"""Use real watch evaluations to check native finding reads and user actions."""
from uuid import UUID, uuid5

import pytest

from database import connection
from native_worker import execute
from test_auth import account
from test_project_watch import setup_watch, due, output, controlled_watch_model
from test_rust_api import rust_server as rust_server, auth
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools

pytestmark = pytest.mark.usefixtures("drive_tools")


def evaluated(monkeypatch):
    owner,user,project,root,note,routine=setup_watch()
    monkeypatch.setattr('native_worker.respond',controlled_watch_model(lambda *args:output(note),attention='A selected source changed.'))
    execute(due(routine)[0]['id'])
    path='/api/projects/'+project+'/suggestions'
    finding=owner.get(path).json()[0]
    return owner,user,project,note,routine,path,finding


@pytest.mark.parametrize('feedback',['done','dismissed','later','open'])
def test_native_findings_and_feedback_keep_notification_state(monkeypatch,rust_server,feedback):
    owner,user,project,note,routine,path,finding=evaluated(monkeypatch)
    result=rust_server.get(path,headers=auth(owner))
    assert result.status_code==200,result.text
    expected=owner.get(path).json()
    assert result.json()==expected,{k:(result.json()[0].get(k),expected[0].get(k)) for k in result.json()[0].keys()|expected[0].keys() if result.json()[0].get(k)!=expected[0].get(k)}
    url=path+'/'+routine['id']
    body={'key':finding['key'],'revision':finding['revision'],'feedback':feedback}
    saved=rust_server.post(url,headers=auth(owner),json=body)
    assert saved.status_code==200,saved.text
    value=saved.json()
    assert value['revision']==finding['revision']+1
    assert value['feedback']==('open' if feedback=='later' else feedback)
    assert bool(value['snoozed_until'])==(feedback=='later')
    assert owner.get(path).json()==rust_server.get(path,headers=auth(owner)).json()
    with connection() as db:
        notice=db.execute('SELECT resolved,snoozed_until FROM notifications WHERE task_id=%s',(finding['task_id'],)).fetchone()
    assert notice['resolved']==(feedback in ('done','dismissed'))
    assert bool(notice['snoozed_until'])==(feedback=='later')
    assert rust_server.post(url,headers=auth(owner),json=body).status_code==409
    other,_=account()
    assert rust_server.get(path,headers=auth(other)).status_code==404
    assert rust_server.post(url,headers=auth(other),json={**body,'revision':value['revision']}).status_code==404
    # Revoke the actual evidence. A cached finding must disappear on the next read.
    owner.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    assert rust_server.get(path,headers=auth(owner)).json()==[]
    assert rust_server.post(url,headers=auth(owner),json={**body,'revision':value['revision']}).status_code==409


def test_native_finding_becomes_one_project_task_and_replays_after_new_evaluation(monkeypatch,rust_server):
    owner,user,project,note,routine,path,finding=evaluated(monkeypatch)
    body={'key':finding['key'],'revision':finding['revision'],'title':'  Follow up  ','notes':'Keep this context.'}
    url=path+'/'+routine['id']+'/task'
    first=rust_server.post(url,headers=auth(owner),json=body)
    assert first.status_code==200,first.text
    value=first.json()
    assert value=={'id':str(uuid5(UUID(routine['id']),'finding:'+finding['key'])),'created':True}
    saved=owner.get('/api/project-collections/'+project+'/tasks/'+value['id']).json()
    assert saved['title']=='Follow up' and saved['notes']==body['notes'] and not saved['done']
    # User edits and a later source revision cannot cause another imported task.
    owner.patch('/api/documents/'+note['id'],json={**note,'body':'A changed date.'}).raise_for_status()
    for client in (rust_server,owner):
        result=client.post(url,headers=auth(owner) if client is rust_server else {},json=body)
        assert result.status_code==200,result.text
        assert result.json()=={'id':value['id'],'created':False}
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.suggestion-task'",(project,)).fetchone()['n']==1
        db.execute('UPDATE project_items SET archived=true WHERE id=%s',(value['id'],))
    assert rust_server.post(url,headers=auth(owner),json=body).status_code==409


def test_native_finding_read_invalidates_changed_project_and_source(monkeypatch,rust_server):
    owner,user,project,note,routine,path,finding=evaluated(monkeypatch)
    with connection() as db:
        db.execute('UPDATE project_items SET revision=revision+1 WHERE id=%s',(project,))
    assert rust_server.get(path,headers=auth(owner)).json()==[]
    result=rust_server.post(path+'/'+routine['id']+'/task',headers=auth(owner),json={
        'key':finding['key'],'revision':finding['revision'],'title':'Do not create'})
    assert result.status_code==409,result.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.suggestion-task'",(project,)).fetchone()['n']==0


def test_native_and_existing_task_import_serialize_one_receipt(monkeypatch,rust_server):
    from concurrent.futures import ThreadPoolExecutor
    owner,user,project,note,routine,path,finding=evaluated(monkeypatch)
    url=path+'/'+routine['id']+'/task'
    body={'key':finding['key'],'revision':finding['revision'],'title':'One imported task','notes':'Original context'}
    def send(index):
        return (rust_server.post(url,headers=auth(owner),json=body) if index%2 else owner.post(url,json=body))
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies=list(pool.map(send,range(4)))
    assert all(r.status_code==200 for r in replies),[(r.status_code,r.text) for r in replies]
    assert len({r.json()['id'] for r in replies})==1
    assert sum(r.json()['created'] for r in replies)==1
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.suggestion-task'",(project,)).fetchone()['n']==1


def test_finding_access_rechecks_project_edit_role(monkeypatch,rust_server):
    owner,user,project,note,routine,path,finding=evaluated(monkeypatch)
    other,person=account()
    with connection() as db:
        db.execute('UPDATE project_collections SET owner_id=%s WHERE id=%s',(person['id'],project))
        db.execute("INSERT INTO project_collection_members(project_id,user_id,role) VALUES(%s,%s,'reader')",(project,user['id']))
    assert rust_server.get(path,headers=auth(owner)).json()==[]
    response=rust_server.post(path+'/'+routine['id'],headers=auth(owner),json={
        'key':finding['key'],'revision':finding['revision'],'feedback':'done'})
    assert response.status_code in (403,404),response.text
    with connection() as db:
        assert db.execute('SELECT feedback FROM routine_findings WHERE routine_id=%s',(routine['id'],)).fetchone()['feedback']=='open'

from server.data_ownership import DataOwner
"""Current device areas also govern inherited project metadata and historical sources."""
from uuid import uuid4
import pytest
from psycopg.types.json import Jsonb
from server.db import connection
from server import project_chat, assistant_tools as tools
import native_worker as task_execution
from test_mobile_scopes import paired_mobile
from test_project_collections import create
from test_project_chat import start,raw


@pytest.fixture(autouse=True)
def scripted_worker(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')


def areas(owner,device,values):
    path='/api/devices/'+device+'/data-access'
    result=owner.put(path,json=dict(areas=values,revision=owner.get(path).json()['revision']))
    assert result.status_code==200,result.text


def finish(identity):
    with connection() as db:db.execute("UPDATE tasks SET state='completed',result='Historical project answer' WHERE id=%s",(identity,))


def test_mobile_tasks_area_does_not_allow_inheriting_desktop_project_without_projects(isolated_database):
    owner,user,mobile,device=paired_mobile();project=create(owner)
    first=start(owner,project).json()['task'];finish(first['id'])
    areas(owner,device,['tasks'])
    with connection() as db:before=db.execute('SELECT count(*) n FROM tasks').fetchone()['n']
    denied=mobile.post('/api/tasks',json=dict(prompt='Use project metadata',parent_id=first['id'],idempotency_key=str(uuid4())))
    assert denied.status_code==403,denied.text
    with connection() as db:assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n']==before
    # The device can still use normal conversations; the browser keeps its own project rights.
    assert mobile.post('/api/tasks',json=dict(prompt='Ordinary conversation',idempotency_key=str(uuid4()))).status_code==200
    browser=owner.post('/api/tasks',json=dict(prompt='Browser follow-up',parent_id=first['id'],idempotency_key=str(uuid4())))
    assert browser.status_code==200,browser.text
    assert browser.json()['project_context']['id']==project['id']


def test_mobile_queued_project_turn_rechecks_projects_before_respond(isolated_database,monkeypatch):
    owner,user,mobile,device=paired_mobile();project=create(owner)
    first=start(owner,project).json()['task'];finish(first['id'])
    areas(owner,device,['tasks','projects'])
    child=mobile.post('/api/tasks',json=dict(prompt='Continue',parent_id=first['id'],idempotency_key=str(uuid4())))
    assert child.status_code==200,child.text
    areas(owner,device,['tasks']);seen=[]
    monkeypatch.setattr(task_execution,'respond',lambda *args:seen.append(args) or '{"action":"answer","text":"Unexpected project metadata"}')
    task_execution.execute(child.json()['id'])
    assert owner.get('/api/tasks/'+child.json()['id']).json()['state']=='failed'
    assert seen==[]
    assert owner.get('/api/tasks/'+first['id']).json()['result']=='Historical project answer'


def test_mobile_project_followup_with_current_grants_remains_usable(isolated_database,monkeypatch):
    owner,user,mobile,device=paired_mobile();project=create(owner)
    note=owner.post('/api/documents',json=dict(title='Project note',body='Authorized source',ai_allowed=True)).json()
    project=owner.post('/api/project-collections/'+project['id']+'/links',json=dict(revision=project['revision'],kind='note',resource_id=note['id'])).json()
    first=start(owner,project,sources=[dict(id=note['id'],kind='note',revision=note['revision'])]).json()['task'];finish(first['id'])
    areas(owner,device,['tasks','projects','notes'])
    child=mobile.post('/api/tasks',json=dict(prompt='Continue with permission',parent_id=first['id'],idempotency_key=str(uuid4())))
    assert child.status_code==200,child.text
    seen=[]
    monkeypatch.setattr(task_execution,'respond',lambda task,context,*args:seen.append(context) or '{"action":"answer","text":"Permitted project follow-up"}')
    task_execution.execute(child.json()['id'])
    saved=owner.get('/api/tasks/'+child.json()['id']).json()
    assert saved['state']=='completed',saved.get('error')
    assert saved['project_context']['id']==project['id']
    assert len(seen)==1 and 'Historical project answer' in seen[0]


@pytest.mark.parametrize('kind',['note','file'])
@pytest.mark.parametrize('receipt',[False,True],ids=['direct-reference','tool-receipt'])
@pytest.mark.parametrize('after_queue',[False,True],ids=['before-queue','after-queue'])
def test_mobile_historical_sources_require_current_source_area(isolated_database,monkeypatch,tmp_path,kind,receipt,after_queue):
    from server.files import immutable_file
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,mobile,device=paired_mobile();project=create(owner)
    if kind=='note':
        source=owner.post('/api/documents',json=dict(title='Project source',body='Source area must remain granted',ai_allowed=True)).json()
        ref=dict(id=source['id'],kind=kind,revision=source['revision'])
    else:
        source=immutable_file(uuid4(),DataOwner(user['id']),user,'Project.txt',b'Source area must remain granted','text/plain')
        ref=dict(id=str(source['id']),kind=kind,revision=source['version'])
    linked=owner.post('/api/project-collections/'+project['id']+'/links',json=dict(revision=project['revision'],kind=kind,resource_id=ref['id']))
    assert linked.status_code==200,linked.text
    response=start(owner,linked.json(),sources=[] if receipt else [ref]);assert response.status_code==200,response.text
    first=response.json()['task']
    if receipt:
        value=tools.invoke(raw(first['id']),'lumen_project_source_read',ref,uuid4())
        with connection() as db:
            db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result,source_revisions) VALUES(%s,%s,%s,%s,'lumen_project_source_read',%s,'completed',%s,%s)",(uuid4(),first['id'],DataOwner(user['id']),user['id'],Jsonb(ref),Jsonb(value),Jsonb(project_chat.receipts(value))))
    finish(first['id']);source_area='notes' if kind=='note' else 'drive'
    areas(owner,device,['tasks','projects',source_area] if after_queue else ['tasks','projects'])
    with connection() as db:before=db.execute('SELECT count(*) n FROM tasks').fetchone()['n']
    child=mobile.post('/api/tasks',json=dict(prompt='Use the earlier analysis',parent_id=first['id'],idempotency_key=str(uuid4())))
    if not after_queue and not receipt:
        assert child.status_code==409,child.text
        with connection() as db:assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n']==before
        assert owner.get('/api/tasks/'+first['id']).json()['result']=='Historical project answer'
        return
    assert child.status_code==200,child.text
    if after_queue:areas(owner,device,['tasks','projects'])
    seen=[]
    monkeypatch.setattr(task_execution,'respond',lambda *args:seen.append(args) or '{"action":"answer","text":"Unexpected source history"}')
    task_execution.execute(child.json()['id'])
    assert owner.get('/api/tasks/'+child.json()['id']).json()['state']=='failed'
    assert seen==[]
    assert owner.get('/api/tasks/'+first['id']).json()['result']=='Historical project answer'

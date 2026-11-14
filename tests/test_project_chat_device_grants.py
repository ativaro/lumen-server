from database import DataOwner
"""Current device areas also govern inherited project metadata and historical sources."""
from uuid import uuid4
import pytest
from psycopg.types.json import Jsonb
from database import connection
import tool_dispatch as tools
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



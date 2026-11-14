"""Native timed reviews keep their existing grant and never fetch source contents."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch as assistant_tools
from database import connection
from test_project_watch import setup_watch
from test_rust_api import rust_server as rust_server
from test_rust_mail_folders import imap_server as imap_server
from rust_tool_fixture import running, invoke_project_tool, drive_tools as drive_tools


@pytest.fixture(autouse=True)
def native_tools(drive_tools):
    yield


def command(project,revision,**values):
    return dict(project_id=project,revision=revision,action='schedule',
        next_review_at=(datetime.now(timezone.utc)+timedelta(hours=3)).isoformat(),**values)


def test_native_timed_review_keeps_preparation_continuity_and_pause_cannot_enable(monkeypatch,rust_server):
    monkeypatch.setenv('LUMEN_AUTOMATIC_MODEL_MAX','32')
    monkeypatch.setenv('LUMEN_AUTOMATIC_MODEL_BUDGET','16')
    owner,user,project,root,note,routine=setup_watch()
    task=running(owner,user)
    args=command(project,routine['revision'])
    saved=assistant_tools.execute(task,'lumen_project_watch_control',args,uuid4(),lambda:None)
    assert saved['state']=='active',saved
    assert saved['budget']['daily_limit']==16 and saved['budget']['max_limit']==32
    assert saved['next_review_at']==args['next_review_at']
    args['revision']=saved['revision']
    again=assistant_tools.execute(task,'lumen_project_watch_control',args,uuid4(),lambda:None)
    assert again['state']=='active',again
    with connection() as db:
        rows=db.execute("SELECT payload FROM events WHERE kind='observation.rescheduled' AND payload->>'id'=%s ORDER BY id",(routine['id'],)).fetchall()
        assert len(rows)==2
        assert {r['payload']['preparation_revision'] for r in rows}=={routine['revision']}
    assert owner.get('/api/projects/'+project+'/watch').json()['routine']['source_ids']==routine['source_ids']
    paused=assistant_tools.execute(task,'lumen_project_watch_control',dict(project_id=project,revision=again['revision'],action='pause'),uuid4(),lambda:None)
    assert paused['state']=='paused' and paused['next_review_at'] is None,paused
    with pytest.raises(HTTPException) as denied:
        invoke_project_tool(task,'lumen_project_watch_control',command(project,paused['revision']),uuid4())
    assert denied.value.status_code==409


def test_native_timed_review_requires_live_sources_but_pause_does_not(rust_server):
    owner,user,project,root,note,routine=setup_watch()
    task=running(owner,user)
    owner.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    with pytest.raises(HTTPException):
        invoke_project_tool(task,'lumen_project_watch_control',command(project,routine['revision']),uuid4())
    with connection() as db:
        assert db.execute('SELECT revision FROM routines WHERE id=%s',(routine['id'],)).fetchone()['revision']==routine['revision']
    paused=invoke_project_tool(task,'lumen_project_watch_control',dict(project_id=project,revision=routine['revision'],action='pause'),uuid4())
    assert paused['state']=='paused'




def test_project_app_can_reschedule_its_own_watch_without_lock_upgrade(rust_server):
    from test_desktop_project_chat import environment
    from test_observation_control_scopes import project_watch
    from test_project_chat import start,raw
    owner,user,device,native,app,project,note=environment()
    routine=project_watch(owner,project['id'],note)
    project=owner.get('/api/project-collections/'+project['id']).json()['project']
    response=start(app,project)
    response.raise_for_status()
    task=raw(response.json()['task']['id'])
    result=invoke_project_tool(task,'lumen_project_watch_control',command(project['id'],routine['revision']),uuid4())
    assert result['state']=='active'
    assert owner.get('/api/projects/'+project['id']+'/watch').json()['routine']['revision']==result['revision']



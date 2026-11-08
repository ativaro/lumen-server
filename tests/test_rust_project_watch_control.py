"""Native timed reviews keep their existing grant and never fetch source contents."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import assistant_tools
from server.db import connection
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


def test_native_review_checks_delegated_mcp_metadata_without_contacting_it(monkeypatch,tmp_path,rust_server):
    from test_remote_mcp import setup, save
    from server import service_access as broker
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'service-key'))
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS','https://192.168.120.30')
    monkeypatch.setattr(broker,'resolve',lambda parsed:'192.168.120.30')
    owner,user,body=setup()
    body['url']='https://192.168.120.30/mcp'
    service=save(owner,body)
    from test_projects import collection,save as edit
    project=collection(owner)['id']
    root=owner.get('/api/projects/'+project).json()['project']
    root=edit(owner,project,root,goal='Watch explicitly delegated source').json()
    service=owner.put('/api/services/mcp/'+service['id']+'/projects',json={'revision':service['revision'],'project_ids':[project],'allow_tools':True}).json()
    # An existing persisted observation: the control must validate, not execute, its source.
    from psycopg.types.json import Jsonb
    routine=uuid4()
    with connection() as db:
        db.execute("INSERT INTO routines(id,user_id,data_owner,project_id,name,kind,prompt,trigger,interval_minutes,cron,timezone,watch_project,enabled,source_ids) VALUES(%s,%s,%s,%s,'Test','assistant','Watch source','document.changed',15,'0 9 * * *','UTC',true,true,%s)",
            (routine,user['id'],user['data_owner'],project,Jsonb([{'kind':'mcp','connection_id':service['id'],'tool':'inspect','arguments':{}}])))
        revision=db.execute('SELECT revision FROM routines WHERE id=%s',(routine,)).fetchone()['revision']
    task=running(owner,user)
    saved=invoke_project_tool(task,'lumen_project_watch_control',command(project,revision),uuid4())
    assert saved['state']=='active'
    import json
    with connection() as db:
        row=db.execute('SELECT config_cipher FROM service_access WHERE id=%s',(service['id'],)).fetchone()
        config=json.loads(broker.service_cipher().decrypt(row['config_cipher'].encode()))
        config['id']=str(uuid4())
        db.execute('UPDATE service_access SET config_cipher=%s WHERE id=%s',
            (broker.service_cipher().encrypt(json.dumps(config).encode()).decode(),service['id']))
    with pytest.raises(HTTPException) as mismatch:
        invoke_project_tool(task,'lumen_project_watch_control',command(project,saved['revision']),uuid4())
    assert mismatch.value.status_code==409
    with connection() as db:
        db.execute('UPDATE service_access SET config_cipher=%s WHERE id=%s',(row['config_cipher'],service['id']))
    owner.delete('/api/services/'+service['id']).raise_for_status()
    with pytest.raises(HTTPException) as denied:
        invoke_project_tool(task,'lumen_project_watch_control',command(project,saved['revision']),uuid4())
    assert denied.value.status_code==404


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


def test_native_review_checks_mail_target_without_reading_mail(monkeypatch,tmp_path,imap_server,rust_server):
    from test_project_watch_inbox import fixture
    owner,user,account,project,messages,calls,routine=fixture(monkeypatch,tmp_path,imap_server,rust_server)
    before=imap_server['logins']
    def forbidden(*args,**kwargs):
        raise AssertionError('A timing change must not read any mail')
    monkeypatch.setattr('server.mail_transport.inbox',forbidden)
    task=running(owner,user)
    saved=invoke_project_tool(task,'lumen_project_watch_control',command(project,routine['revision']),uuid4())
    assert saved['state']=='active'
    assert imap_server['logins']==before
    owner.delete('/api/inbox/targets/'+account['imap_target']).raise_for_status()
    with pytest.raises(HTTPException) as denied:
        invoke_project_tool(task,'lumen_project_watch_control',command(project,saved['revision']),uuid4())
    assert denied.value.status_code==403
    assert imap_server['logins']==before

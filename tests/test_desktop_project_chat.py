"""Projects uses the ordinary project tools, including real worker/follow-up paths."""
import json
from uuid import UUID,uuid4
import pytest
from fastapi import HTTPException
from database import connection
import tool_dispatch as tools
from test_auth import account
from test_desktop_app_scopes import grant_all,app_client
from test_project_chat import start,raw
from test_project_collections import create


@pytest.fixture(autouse=True)
def scripted_worker(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')


def environment(areas=('projects','tasks','notes')):
    owner,user,device,native=grant_all()
    path='/api/devices/'+device['id']+'/data-access'
    response=owner.put(path,json={'areas':list(areas),'revision':owner.get(path).json()['revision']})
    assert response.status_code==200,response.text
    app=app_client(native,user,device,'projects')
    project=create(owner,'Lumen Testprojekt')
    note=owner.post('/api/documents',json={'title':'Projektquelle','body':'Die Projektantwort ist 37.','ai_allowed':True}).json()
    response=owner.post('/api/project-collections/'+project['id']+'/links',json={'kind':'note','resource_id':note['id'],'revision':project['revision']})
    assert response.status_code==200,response.text
    return owner,user,device,native,app,response.json(),note


def test_desktop_project_question_tools_answer_and_followup(monkeypatch):
    from native_worker import execute
    owner,user,device,native,app,project,note=environment()
    response=start(app,project,question='Welche Antwort steht in der Projektquelle?')
    assert response.status_code==200,response.text
    first=response.json()['task']
    steps=iter([{'action':'tool','tool':'lumen_project_read','arguments':{'project_id':project['id']}},
                {'action':'tool','tool':'lumen_project_source_read','arguments':{'id':note['id'],'kind':'note','revision':note['revision']}},
                {'action':'answer','text':'Die Antwort ist 37. [Projektquelle](?app=note&document='+note['id']+')'}])
    seen=[]
    def respond(task,context,*args):
        seen.append(context)
        return json.dumps(next(steps))
    monkeypatch.setattr('native_worker.respond',respond)
    execute(UUID(first['id']))
    completed=app.get('/api/tasks/'+first['id']);assert completed.status_code==200,completed.text
    assert completed.json()['state']=='completed',completed.text
    assert '37' in completed.json()['result'] and len(seen)==3
    assert [r['name'] for r in app.get('/api/tasks/'+first['id']+'/tools').json()]==['lumen_project_read','lumen_project_source_read']
    child=app.post('/api/tasks',json={'parent_id':first['id'],'prompt':'Fasse die bisherige Antwort zusammen.','idempotency_key':str(uuid4())})
    assert child.status_code==200,child.text
    assert child.json()['project_context']['id']==project['id']
    monkeypatch.setattr('native_worker.respond',lambda task,context,*args:json.dumps({'action':'answer','text':'Im Projekt steht 37.'}))
    execute(UUID(child.json()['id']))
    saved=app.get('/api/tasks/'+child.json()['id']).json()
    assert saved['state']=='completed' and saved['result']=='Im Projekt steht 37.',saved
    assert len(app.get('/api/tasks/'+child.json()['id']+'/history').json())==2
    assert app.get('/api/conversations/'+first['conversation_id']).json()['id']==child.json()['id']
    assert len([r for r in owner.get('/api/project-collections/'+project['id']).json()['links'] if r['kind']=='conversation'])==1
    # No global conversation or task list and no unrelated own/foreign task leaks.
    assert app.get('/api/tasks').status_code==403 and app.get('/api/conversations').status_code==403
    generic=owner.post('/api/tasks',json={'prompt':'Unrelated','idempotency_key':str(uuid4())}).json()
    other,_=account();foreign=other.post('/api/tasks',json={'prompt':'Foreign','idempotency_key':str(uuid4())}).json()
    for task in (generic,foreign):
        for part in ('','/history','/tools','/events'):
            assert app.get('/api/tasks/'+task['id']+part).status_code in (403,404)
        assert app.post('/api/tasks',json={'parent_id':task['id'],'prompt':'No widening','idempotency_key':str(uuid4())}).status_code in (403,404)
    with pytest.raises(HTTPException) as denied:
        tools.invoke(raw(first['id']),'lumen_notes_search',{'query':'Everything'},uuid4())
    assert denied.value.status_code in (403,503)  # The finished project turn has no running tool run.


@pytest.mark.parametrize('withdraw,hold,publish',[(False,.25,False),(True,.25,False),(False,1.5,False),(False,.25,True)])
def test_desktop_project_transient_device_lock_rechecks_consent(monkeypatch,withdraw,hold,publish):
    from threading import Event,Thread
    from native_worker import execute
    owner,user,device,native,app,project,note=environment()
    task=start(app,project).json()['task']
    locked,released=Event(),Event()
    def lock_device():
        with connection() as db:
            db.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE',(device['id'],))
            locked.set()
            assert released.wait(3)
            if withdraw:db.execute('UPDATE devices SET revoked=true WHERE id=%s',(device['id'],))
    holder=None
    calls=[]
    def respond(task,context,check,progress):
        nonlocal holder
        calls.append(task['id'])
        holder=Thread(target=lock_device)
        holder.start();assert locked.wait(3)
        # A real app poll can hold this lock during a live check or result publication.
        from threading import Timer
        release=Timer(hold,released.set);release.start()
        if publish:return json.dumps({'action':'answer','text':'Die Antwort ist 37.'})
        try:check()
        finally:released.set();holder.join(3);release.join()
        return json.dumps({'action':'answer','text':'Die Antwort ist 37.'})
    monkeypatch.setattr('native_worker.respond',respond)
    try:execute(UUID(task['id']))
    finally:
        released.set()
        if holder:holder.join(3)
    saved=owner.get('/api/tasks/'+task['id']).json()
    assert len(calls)==1
    assert saved['state']==('cancelled' if withdraw else 'failed' if hold>1 else 'completed'),saved
    if hold>1:assert saved['error']=='Die Lesefreigabe ist gerade beschäftigt. Bitte erneut versuchen.'
    elif not withdraw:assert saved['result']=='Die Antwort ist 37.'


def test_desktop_project_current_cookie_and_original_revision_are_both_required(monkeypatch):
    owner,user,device,native,app,project,note=environment()
    first=start(app,project).json()['task']
    # A new app cookie on the same original device can read the stored conversation.
    fresh=app_client(native,user,device,'projects')
    assert fresh.get('/api/tasks/'+first['id']).status_code==200
    with connection() as db:db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(fresh.headers['X-Lumen-CSRF'],))
    assert fresh.get('/api/tasks/'+first['id']).status_code in (401,403)
    path='/api/devices/'+device['id']+'/data-access'
    changed=owner.put(path,json={'areas':['projects','notes'],'revision':owner.get(path).json()['revision']}).json()
    owner.put(path,json={'areas':['projects','tasks','notes'],'revision':changed['revision']}).raise_for_status()
    fresh=app_client(native,user,device,'projects')
    assert fresh.get('/api/tasks/'+first['id']).status_code==403
    calls=[]
    monkeypatch.setattr('native_worker.respond',lambda *args:calls.append(args) or '{"action":"answer","text":"Forbidden"}')
    from native_worker import execute
    execute(UUID(first['id']))
    assert not calls
    assert owner.get('/api/tasks/'+first['id']).json()['state']=='cancelled'


@pytest.mark.parametrize('kind',['note','source-unlink','project-rights','contract'])
def test_desktop_project_queued_source_and_contract_withdrawal_stops_model(monkeypatch,kind):
    owner,user,device,native,app,project,note=environment()
    first=start(app,project).json()['task']
    _,outsider=account()
    with connection() as db:
        if kind=='note':db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s',(note['id'],))
        elif kind=='source-unlink':db.execute("DELETE FROM project_collection_links WHERE project_id=%s AND kind='note'",(project['id'],))
        elif kind=='project-rights':db.execute('UPDATE project_collections SET owner_id=%s WHERE id=%s',(outsider['id'],project['id']))
        else:db.execute("UPDATE tasks SET prompt='Changed contract' WHERE id=%s",(first['id'],))
    # Source withdrawal may still yield an honest no-source response, but must not read it.
    if kind in ('note','source-unlink'):
        task=raw(first['id'])
        with pytest.raises(HTTPException):tools.invoke(task,'lumen_project_source_read',{'id':note['id'],'kind':'note','revision':note['revision']},uuid4())
        return
    calls=[]
    monkeypatch.setattr('native_worker.respond',lambda *args:calls.append(args) or '{"action":"answer","text":"Forbidden"}')
    from native_worker import execute
    execute(UUID(first['id']))
    assert not calls


def test_desktop_project_does_not_gain_tasks_or_other_app_rights():
    owner,user,device,native,app,project,note=environment(('projects','notes'))
    assert start(app,project).status_code==403
    assert app.post('/api/tasks',json={'prompt':'No generic task','idempotency_key':str(uuid4())}).status_code==403
    assert app.get('/api/documents').status_code==403
    assert app.post('/api/project-collections/'+project['id']+'/questions',json={'request_id':str(uuid4()),'revision':project['revision'],'question':'No generic assistant','project_chat':False}).status_code==403


def test_desktop_project_browser_conversation_can_be_opened_but_not_another_project_tool():
    from rust_tool_fixture import invoke_project_tool
    owner,user,device,native,app,project,note=environment()
    first=start(owner,project).json()['task']
    assert app.get('/api/tasks/'+first['id']).status_code==200
    other=create(owner,'Lumen anderes Projekt')
    with pytest.raises(HTTPException) as denied:
        invoke_project_tool(raw(first['id']),'lumen_project_read',{'project_id':other['id']},uuid4())
    assert denied.value.status_code==403


def test_desktop_project_worker_outlives_ui_cookie_without_borrowing_a_new_grant(monkeypatch):
    owner,user,device,native,app,project,note=environment()
    first=start(app,project).json()['task']
    with connection() as db:db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(app.headers['X-Lumen-CSRF'],))
    monkeypatch.setattr('native_worker.respond',lambda *args:'{"action":"answer","text":"Projektauftrag abgeschlossen."}')
    from native_worker import execute
    execute(UUID(first['id']))
    fresh=app_client(native,user,device,'projects')
    result=fresh.get('/api/tasks/'+first['id'])
    assert result.status_code==200 and result.json()['state']=='completed',result.text

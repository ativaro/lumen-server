from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools
import json

from server.task_execution import execute
from test_inbox import setup
from test_projects import collection, save
from test_project_watch import controlled_watch_model, due
from test_rust_api import rust_server as rust_server, auth
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_mail_body import leaf


def test_desktop_source_picker_delegates_reads_with_current_device_rights(isolated_database,monkeypatch,tmp_path,rust_server):
    import hashlib
    import secrets
    from fastapi.testclient import TestClient
    from server.app import app
    from server.db import connection
    from test_auth import account as new_account
    client,user,account=setup(monkeypatch,tmp_path)
    project=collection(client)['id']
    device=client.post('/api/devices',json={'name':'Project picker test','capabilities':['projects','tasks','inbox','services']}).json()
    native=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    proof=secrets.token_urlsafe(32)
    ticket=native.post('/bridge/apps/session-ticket',json={'app':'projects','challenge':hashlib.sha256(proof.encode()).hexdigest()}).json()
    web=TestClient(app,headers={'Origin':'http://testserver'})
    login=web.post('/api/auth/desktop/exchange',json={'app':'projects','ticket':ticket['ticket'],'verifier':proof,'user_id':str(user['id']),'device_id':device['id']})
    assert login.status_code==200,login.text
    web.headers['X-Lumen-CSRF']=login.json()['csrf']
    path='/api/projects/'+project+'/watch/source-options'
    result=web.get(path+'?kind=accounts');assert result.status_code==200,result.text
    assert result.json()[0]['id']==account['id']
    assert web.get(path+'?kind=calendars').status_code==200
    assert web.get(path+'?kind=tasks').status_code==200
    assert web.get(path+'?kind=services').status_code==200
    assert rust_server.get('/api/projects/'+project+'/watch/mcp/00000000-0000-4000-8000-000000000001/tools',headers=auth(web)).status_code==404
    for kind in ('accounts','calendars','tasks','services'):
        actual=rust_server.get(path,headers=auth(web),params={'kind':kind})
        assert actual.status_code==200,actual.text
        assert actual.json()==web.get(path,params={'kind':kind}).json()
    assert web.get('/api/inbox/accounts').status_code==403
    other,_=new_account();foreign=collection(other)['id']
    assert web.get('/api/projects/'+foreign+'/watch/source-options?kind=accounts').status_code==404
    with connection() as db:db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'inbox') WHERE id=%s",(device['id'],))
    assert web.get(path+'?kind=accounts').status_code==403
    assert web.get(path+'?kind=calendars').status_code==403
    assert web.get(path+'?kind=tasks').status_code==403
    for kind in ('accounts','calendars','tasks'):
        assert rust_server.get(path,headers=auth(web),params={'kind':kind}).status_code==403
    with connection() as db:db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'services') WHERE id=%s",(device['id'],))
    assert web.get(path+'?kind=services').status_code==403
    assert rust_server.get(path,headers=auth(web),params={'kind':'services'}).status_code==403
    assert rust_server.get('/api/projects/'+project+'/watch/mcp/00000000-0000-4000-8000-000000000001/tools',headers=auth(web)).status_code==403


def test_mobile_project_picker_retains_inbox_permissions(isolated_database,rust_server):
    from test_mobile_scopes import paired_mobile
    owner,user,mobile,device=paired_mobile()
    project=collection(owner)['id'];path='/api/projects/'+project+'/watch/source-options'
    assert mobile.get(path+'?kind=accounts').status_code==200
    assert rust_server.get(path,headers=auth(mobile),params={'kind':'accounts'}).status_code==200
    access='/api/devices/'+device+'/data-access';current=owner.get(access).json()
    owner.put(access,json={'areas':['projects','tasks'],'revision':current['revision']}).raise_for_status()
    assert mobile.get(path+'?kind=accounts').status_code==403
    assert mobile.get(path+'?kind=calendars').status_code==403
    for kind in ('accounts','calendars'):
        assert rust_server.get(path,headers=auth(mobile),params={'kind':kind}).status_code==403


def fixture(monkeypatch,tmp_path,imap_server,rust_server):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,account,_=mailbox(imap_server,monkeypatch,tmp_path)
    monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL',str(rust_server.base_url).rstrip('/'))
    project=collection(client)['id']
    root=client.get('/api/projects/'+project).json()['project']
    root=save(client,project,root,goal='Friständerungen rechtzeitig erkennen.').json()
    messages=[dict(uid=1,validity='7',folder='INBOX',subject='Frist',sender='test@example.test',
                   message_id='<one@example.test>',body='Die Frist ist der 20. November.',truncated=False,unread=True)]
    calls=imap_server.setdefault('calls',[])
    def read(folder):
        result={}
        for row in messages:
            if row['folder']!=folder:continue
            body=row['body'].encode()
            header=('Subject: '+row['subject']+'\r\nFrom: '+row['sender']+'\r\nMessage-ID: '+row['message_id']+'\r\n\r\n').encode()
            result[row['uid']]={'header':header,'parts':{'1':body},'structure':leaf('text/plain',body)}
        return result
    imap_server['read_mail']=read
    selection=dict(kind='inbox',account_id=account['id'],folder='INBOX')
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(client),json=dict(revision=0,project_revision=root['revision'],
        enabled=True,source_ids=[selection],quiet_start=0,quiet_end=0))
    assert response.status_code==200,response.text
    return client,user,account,project,messages,calls,response.json()


def test_inbox_change_same_content_and_revocation(isolated_database,monkeypatch,tmp_path,imap_server,rust_server):
    client,user,account,project,messages,calls,routine=fixture(monkeypatch,tmp_path,imap_server,rust_server)
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(lambda *a:json.dumps(dict(summary='Kein Handlungsbedarf',findings=[])), attention='Neue Frist.'))
    task=due(routine)[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    assert len(due(routine))==1
    messages.append(dict(messages[0], folder='Archiv', message_id='<other@test.invalid>', body='Private Änderung im Archiv.'))
    assert len(due(routine)) == 1
    assert all(call['folder'] == 'INBOX' for call in calls)
    messages[0]['unread']=False
    assert len(due(routine))==1
    messages.append(dict(messages[0],uid=2,message_id='<two@example.test>',body='Die Frist wurde auf den 30. November verschoben.'))

    def answer(task,context,check,progress):
        check()
        source=next(s for s in json.loads(context)['sources'] if '30. November' in s.get('body',''))
        return json.dumps(dict(summary='Frist geändert',findings=[dict(key=source['anchor_id']+':deadline',
            title='Frist geändert',detail='Neue Nachricht zur Frist.',next_step='Frist prüfen.',
            evidence=[dict(kind='inbox',id=source['id'],revision=source['revision'],quote='30. November')])]))
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(answer, attention='Neue Frist.'))
    changed=due(routine)[0];execute(changed['id'])
    assert client.get('/api/tasks/'+str(changed['id'])).json()['state']=='completed'
    finding=client.get('/api/projects/'+project+'/suggestions').json()[0]
    assert finding['evidence'][0]['kind']=='inbox'
    client.delete('/api/inbox/accounts/'+account['id']).raise_for_status()
    due(routine)
    assert not client.get('/api/projects/'+project+'/watch').json()['routine']['enabled']
    assert all(row['folder']=='INBOX' for row in calls)


def test_inbox_revoked_while_model_runs_cannot_publish(isolated_database,monkeypatch,tmp_path,imap_server,rust_server):
    client,user,account,project,messages,calls,routine=fixture(monkeypatch,tmp_path,imap_server,rust_server)
    def answer(task,context,check,progress):
        assert '20. November' in context
        client.delete('/api/inbox/accounts/'+account['id']).raise_for_status()
        check()
        raise AssertionError('Revoked account was accepted')
    monkeypatch.setattr('server.task_execution.respond',answer)
    task=due(routine)[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='failed'
    assert client.get('/api/projects/'+project+'/suggestions').json()==[]


def test_mail_calendar_followups_keep_one_task_and_clear_cancelled_finding(isolated_database,monkeypatch,tmp_path,imap_server,rust_server):
    from uuid import uuid4
    from test_calendar_sharing import event_body
    from server.db import connection
    client,user,account,project,messages,calls,routine=fixture(monkeypatch,tmp_path,imap_server,rust_server)
    calendar=client.post('/api/calendar/local',json=dict(id=str(uuid4()),title='Gemeinsamer Vorgang')).json()
    url='/api/calendar/local/'+calendar['id']
    event=client.post(url+'/events',json={**event_body(),'title':'Abstimmung bestätigt'}).json()
    root=client.get('/api/projects/'+project).json()['project']
    routine=rust_server.put('/api/projects/'+project+'/watch',headers=auth(client),json=dict(revision=routine['revision'],project_revision=root['revision'],enabled=True,
        source_ids=routine['source_ids']+[dict(kind='calendar',calendar_id=calendar['id'],start='2026-10-01',end='2026-11-01')],quiet_start=0,quiet_end=0)).json()
    keys=[]
    def answer(task,context,check,progress):
        check();value=json.loads(context)
        mail=next(s for s in value['sources'] if s['kind']=='inbox' and '20. November' in s['body'])
        calendar_source=next(s for s in value['sources'] if s['kind']=='calendar')
        if keys:
            previous=value['previous_feedback'][0]
            assert previous['key']==keys[0] and previous['title']=='Eine Abstimmung vorbereiten'
        else:keys.append(mail['anchor_id']+':coordination')
        return json.dumps(dict(summary='Ein gemeinsamer Vorgang.',findings=[dict(key=keys[0],title='Eine Abstimmung vorbereiten',
            detail='Mail und Kalender betreffen dieselbe Abstimmung.',next_step='Die Abstimmung vorbereiten.',evidence=[
                dict(kind='inbox',id=mail['id'],revision=mail['revision'],quote='20. November'),
                dict(kind='calendar',id=calendar_source['id'],revision=calendar_source['revision'],quote='Abstimmung bestätigt')])]))
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(answer, attention='Eine Auswahl betrifft dieselbe Abstimmung.'))
    execute(due(routine)[0]['id'])
    finding=rust_server.get('/api/projects/'+project+'/suggestions',headers=auth(client)).json()[0]
    path='/api/projects/'+project+'/suggestions/'+str(routine['id'])+'/task'
    def transfer(row):
        response=rust_server.post(path,headers=auth(client),json=dict(key=row['key'],revision=row['revision'],title=row['title'],notes=row['next_step']))
        response.raise_for_status();return response.json()
    first=transfer(finding);assert first['created']
    payload=event_body();payload.update({k:event[k] for k in payload});payload['description']='Am Folgetag erneut bestätigt.'
    event=client.put(url+'/events/'+event['id'],json=payload).json()
    execute(due(routine)[0]['id'])
    current=client.get('/api/projects/'+project+'/suggestions').json()
    assert len(current)==1 and current[0]['key']==finding['key']
    repeated=transfer(current[0]);assert repeated==dict(id=first['id'],created=False)
    # An old mail arriving later does not justify a second project task.
    messages.append(dict(messages[0],uid=2,message_id='<late@example.test>',body='Alte Bestätigung vom Vortag.'))
    execute(due(routine)[0]['id'])
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) n FROM events WHERE project_id=%s AND kind='project.suggestion-task'",(project,)).fetchone()['n']==1
    count = len(due(routine))
    assert len(due(routine)) == count  # Redelivery of the unchanged mailbox is not new work.
    with connection() as db:
        db.execute("UPDATE routines SET next_review_at=now()-interval '1 second' WHERE id=%s", (routine['id'],))
    execute(due(routine)[0]['id'])
    current = client.get('/api/projects/'+project+'/suggestions').json()
    assert len(current) == 1 and transfer(current[0]) == dict(id=first['id'], created=False)
    client.delete(url+'/events/'+event['id']+'?revision='+str(event['revision'])).raise_for_status()
    messages.append(dict(messages[0],uid=3,message_id='<cancelled@example.test>',body='Die Abstimmung wurde abgesagt.'))
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(lambda *args:json.dumps(dict(summary='Abgesagt, keine Vorbereitung nötig.',findings=[])), attention='Eine Auswahl betrifft dieselbe Abstimmung.'))
    execute(due(routine)[0]['id'])
    assert client.get('/api/projects/'+project+'/suggestions').json()==[]


def test_similar_mail_subjects_keep_distinct_source_bound_findings(isolated_database, monkeypatch, tmp_path, imap_server, rust_server):
    client, user, account, project, messages, calls, routine = fixture(monkeypatch,tmp_path,imap_server,rust_server)
    messages.append(dict(messages[0], uid=2, message_id='<independent@example.test>', body='Ein anderer Vertrag: Frist am 30. November.'))
    def answer(task, context, check, progress):
        check()
        sources = [s for s in json.loads(context)['sources'] if s['kind']=='inbox']
        assert len(sources)==2 and len({s['title'] for s in sources})==1
        return json.dumps(dict(summary='Zwei unabhängige Fristen.', findings=[dict(
            key=s['anchor_id']+':'+s['id'], title='Frist prüfen', detail='Eigenständiger Vertrag.', next_step='Vertrag prüfen.',
            evidence=[dict(kind='inbox', id=s['id'], revision=s['revision'], quote=json.loads(s['body'])['body'])]) for s in sources]))
    monkeypatch.setattr('server.task_execution.respond', controlled_watch_model(answer, attention='Zwei eigenständige Fristen.'))
    execute(due(routine)[0]['id'])
    findings = client.get('/api/projects/'+project+'/suggestions').json()
    assert len(findings)==2 and len({row['key'] for row in findings})==2
    assert len({row['evidence'][0]['id'] for row in findings})==2
    messages.reverse()
    jobs = due(routine)
    if len(jobs)>1:execute(jobs[0]['id'])
    refreshed = client.get('/api/projects/'+project+'/suggestions').json()
    assert {row['key'] for row in refreshed} == {row['key'] for row in findings}

import json
from uuid import UUID

from server import mail_transport
from server.worker import execute
from test_inbox import setup
from test_projects import collection, save
from test_project_watch import due


def fixture(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,account=setup(monkeypatch,tmp_path)
    project=collection(client)['id']
    root=client.get('/api/projects/'+project).json()['project']
    root=save(client,project,root,goal='Friständerungen rechtzeitig erkennen.').json()
    messages=[dict(uid=1,validity='7',folder='INBOX',subject='Frist',sender='test@example.test',
                   message_id='<one@example.test>',body='Die Frist ist der 20. November.',truncated=False,unread=True)]
    calls=[]
    def read(target,cfg,before=None,uid=None,validity=None,attachment=None,folder='INBOX',listing=False,**kwargs):
        calls.append(dict(uid=uid,folder=folder))
        if uid is not None:return dict(next(m for m in messages if m['uid']==uid))
        return dict(messages=[{k:v for k,v in m.items() if k not in ('body','truncated')} for m in reversed(messages)],validity='7',before=None)
    monkeypatch.setattr(mail_transport,'inbox',read)
    monkeypatch.setattr(mail_transport,'send',lambda *a,**k: (_ for _ in ()).throw(AssertionError('Unexpected SMTP write')))
    selection=dict(kind='inbox',account_id=account['id'],folder='INBOX')
    response=client.put('/api/projects/'+project+'/watch',json=dict(revision=0,project_revision=root['revision'],
        enabled=True,source_ids=[selection],quiet_start=0,quiet_end=0))
    assert response.status_code==200,response.text
    return client,user,account,project,messages,calls,response.json()


def test_inbox_change_same_content_and_revocation(isolated_database,monkeypatch,tmp_path):
    client,user,account,project,messages,calls,routine=fixture(monkeypatch,tmp_path)
    monkeypatch.setattr('server.worker.respond',lambda *a:json.dumps(dict(summary='Kein Handlungsbedarf',findings=[])))
    task=due(routine)[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    assert len(due(routine))==1
    messages[0]['unread']=False
    assert len(due(routine))==1
    messages.append(dict(messages[0],uid=2,message_id='<two@example.test>',body='Die Frist wurde auf den 30. November verschoben.'))

    def answer(task,context,check,progress):
        check()
        source=next(s for s in json.loads(context)['sources'] if '30. November' in s.get('body',''))
        return json.dumps(dict(summary='Frist geändert',findings=[dict(key=source['anchor_id']+':deadline',
            title='Frist geändert',detail='Neue Nachricht zur Frist.',next_step='Frist prüfen.',
            evidence=[dict(kind='inbox',id=source['id'],revision=source['revision'],quote='30. November')])]))
    monkeypatch.setattr('server.worker.respond',answer)
    changed=due(routine)[0];execute(changed['id'])
    assert client.get('/api/tasks/'+str(changed['id'])).json()['state']=='completed'
    finding=client.get('/api/projects/'+project+'/suggestions').json()[0]
    assert finding['evidence'][0]['kind']=='inbox'
    client.delete('/api/inbox/accounts/'+account['id']).raise_for_status()
    due(routine)
    assert not client.get('/api/projects/'+project+'/watch').json()['routine']['enabled']
    assert all(row['folder']=='INBOX' for row in calls)


def test_inbox_revoked_while_model_runs_cannot_publish(isolated_database,monkeypatch,tmp_path):
    client,user,account,project,messages,calls,routine=fixture(monkeypatch,tmp_path)
    def answer(task,context,check,progress):
        assert '20. November' in context
        client.delete('/api/inbox/accounts/'+account['id']).raise_for_status()
        check()
        raise AssertionError('Revoked account was accepted')
    monkeypatch.setattr('server.worker.respond',answer)
    task=due(routine)[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='failed'
    assert client.get('/api/projects/'+project+'/suggestions').json()==[]

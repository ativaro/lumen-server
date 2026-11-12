import json
from datetime import datetime,timedelta,timezone
from uuid import UUID,uuid4
import pytest
from fastapi import HTTPException
from server.db import connection
from server.code_blocks import parse
from server import assistant_tools
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target
from test_code_runtime_v3 import start,advance
from rust_tool_fixture import drive_tools as drive_tools, receipt
from test_rust_mail_folders import imap_server as imap_server


def test_editable_templates_keep_tools_and_scoped_permissions():
    client,_=account()
    catalog=client.get('/api/inbox/rule-templates').json()
    assert {v['id'] for v in catalog}=={'mail_tasks','meeting_brief'}
    for identity,mode in [('mail_tasks','suggest'),('mail_tasks','tasks'),('meeting_brief','suggest')]:
        response=client.get('/api/inbox/rule-templates',params={'identity':identity,'mode':mode})
        assert response.status_code==200,response.text
        value=response.json();assert parse(value['plan'])==value['plan']
        assert any(n['kind']=='agent' for n in value['plan']['nodes'])
        assert value['policy']==('inbox_tasks' if mode=='tasks' else 'read')
    assert client.get('/api/inbox/rule-templates?identity=meeting_brief&mode=tasks').status_code==422


def test_native_calendar_source_and_rule_use_shared_reader():
    client,user=account();other,_=account()
    calendar=client.post('/api/calendar/local',json={'id':str(uuid4()),'title':'Planning'}).json()
    now=datetime.now(timezone.utc);at=now+timedelta(minutes=45)
    event=client.post('/api/calendar/local/'+calendar['id']+'/events',json={
        'id':str(uuid4()),'title':'Prepare meeting','start':at.isoformat(),'end':(at+timedelta(hours=1)).isoformat(),
        'description':'Review selected documents','location':'Meeting room','attendees':['person@example.test']}).json()
    assert event['title']=='Prepare meeting'
    response=client.get('/api/code-library/event-sources',params={'category':'calendar','unified':True})
    assert response.status_code==200,response.text
    assert calendar['id'] in [str(v['id']) for v in response.json()['items']]
    params={'category':'calendar','calendar_id':calendar['id']}
    response=client.get('/api/code-library/event-sources',params=params);assert response.status_code==200,response.text
    source=response.json()['items'][0]['config'];assert source['trigger']['calendar_id']==calendar['id']
    assert other.get('/api/code-library/event-sources',params=params).status_code==404
    template=client.get('/api/inbox/rule-templates?identity=meeting_brief').json()
    template['plan']['nodes'][0]['config']=json.dumps(source)
    response=client.post('/api/inbox/rules',json={'id':str(uuid4()),'name':template['title'],'plan':template['plan'],'policy':template['policy']})
    assert response.status_code==200,response.text
    item=response.json();assert item['definition']['assistant_policy']=='read'
    assert client.get('/api/inbox/rules/'+item['id']).status_code==200
    assert item['id'] in [v['id'] for v in client.get('/api/inbox/rules').json()['items']]



def test_rule_sources_tool_uses_the_native_picker(drive_tools):
    from rust_tool_fixture import running
    client,user=account()
    calendar=client.post('/api/calendar/local',json={'id':str(uuid4()),'title':'Planning'}).json()
    at=datetime.now(timezone.utc)+timedelta(minutes=45)
    client.post('/api/calendar/local/'+calendar['id']+'/events',json={'id':str(uuid4()),'title':'Prepare meeting',
        'start':at.isoformat(),'end':(at+timedelta(hours=1)).isoformat(),'description':'','location':'','attendees':[]}).raise_for_status()
    task=running(client,user)
    def call(args):
        return assistant_tools.invoke(task,'lumen_inbox_rule_sources',args,receipt(task,'lumen_inbox_rule_sources',args))
    listed=call({'category':'calendar'})
    assert listed['step']=='calendar' and calendar['id'] in [v['id'] for v in listed['items']]
    sample=call({'category':'calendar','calendar_id':calendar['id']})
    picker=client.get('/api/code-library/event-sources',params={'category':'calendar','calendar_id':calendar['id']}).json()
    assert sample==picker and sample['items'][0]['config']['trigger']['calendar_id']==calendar['id']
    assert call({'category':'message'})=={'step':'connection','items':[]}

def test_task_creation_tool_is_the_only_delegated_write(inbox_target, drive_tools):
    client,user=account()
    for mode in ['read','inbox_tasks']:
        plan={'version':3,'nodes':[{'id':uuid4().hex,'kind':'manual','title':'Start','config':'{"kind":"text","text":"Task"}'},{'id':uuid4().hex,'kind':'agent','title':'Plan','config':'Prepare tasks'}]}
        item=client.post('/api/code-library',json={'kind':'automation','title':'Scoped','definition':{'flow':json.dumps(plan),'assistant_policy':mode}}).json()
        url,run,_=start(client,item);run=advance(client,url,run);run=advance(client,url,run)
        with connection(user['id']) as db:task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(UUID(run['value']['steps'][1]['task_id']),)).fetchone()
        arguments={'title':'No write'} if mode=='read' else {'title':'Delegated task','body':'Reviewed source'}
        call=receipt(task,'lumen_inbox_task_create',arguments)
        if mode=='read':
            with pytest.raises(HTTPException):assistant_tools.invoke(task,'lumen_inbox_task_create',{'title':'No write'},call)
            from server.rust_tools import _run
            with pytest.raises(HTTPException) as denied:
                _run('lumen_inbox_task_create',dict(task=str(task['id']),call=str(call),generation=task['generation']))
            assert denied.value.status_code==403
        else:
            value=assistant_tools.invoke(task,'lumen_inbox_task_create',{'title':'Delegated task','body':'Reviewed source'},call)
            assert assistant_tools.invoke(task,'lumen_inbox_task_create',{'title':'Delegated task','body':'Reviewed source'},call)['id']==value['id']
            assert not value['done']
        with pytest.raises(HTTPException):assistant_tools.invoke(task,'lumen_inbox_draft',{},uuid4())
    assert len(client.get('/api/inbox/tasks').json()['items'])==1


@pytest.mark.parametrize('matched',[False,True])
def test_mail_template_skips_noise_or_creates_scoped_task(monkeypatch,tmp_path,inbox_target,matched,imap_server,drive_tools):
    from test_inbox_rule_flows import mailbox
    from test_rust_mail_body import leaf
    client,user,cfg,_,source=mailbox(monkeypatch,tmp_path)
    with connection() as db:
        db.execute('UPDATE mail_targets SET host=%s,port=%s,tls=%s WHERE id=%s', (imap_server['host'],imap_server['port'],imap_server['tls'],cfg['imap_target']))
    content='Bitte prüfen.'.encode()
    imap_server.update(validity=11,messages={10:b'From: Mara <mara@example.test>\r\nTo: alex@example.test\r\nSubject: Offerte\r\n\r\n'},bodystructure=leaf('text/plain',content),body_parts={'1':content})
    value=client.get('/api/inbox/rule-templates?identity=mail_tasks&mode=tasks').json()
    value['plan']['nodes'][0]['config']=json.dumps(source)
    response=client.post('/api/inbox/rules',json={'id':str(uuid4()),'name':value['title'],'plan':value['plan'],'policy':value['policy']})
    assert response.status_code==200,response.text
    item=response.json();url,run,_=start(client,item)
    for _ in range(15):
        run=advance(client,url,run)
        if run['state']=='completed':break
        child=run['value']['steps'][run['cursor']].get('task_id') if run['cursor']<len(run['value']['steps']) else None
        if child:
            with connection(user['id']) as db:task=db.execute('SELECT * FROM tasks WHERE id=%s',(UUID(child),)).fetchone()
            if task['state']!='completed':
                if task['kind']=='assistant':
                    assert matched
                    with connection(user['id']) as db:task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(task['id'],)).fetchone()
                    arguments={'title':'Offerte prüfen','body':'Synthetischer belegter Auftrag'}
                    created=assistant_tools.invoke(task,'lumen_inbox_task_create',arguments,receipt(task,'lumen_inbox_task_create',arguments))
                    result='Aufgabe angelegt: '+created['url']
                else:result=json.dumps({'matched':matched,'text':'Offerte prüfen' if matched else 'Keine Aufgabe'})
                with connection(user['id']) as db:db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s",(result,task['id']))
    assert run['state']=='completed',run['state']
    assert len(client.get('/api/inbox/tasks').json()['items'])==int(matched)


def test_scoped_plan_rejects_direct_write_nodes():
    client,_=account()
    for policy in ['read','inbox_tasks']:
        value={'version':3,'nodes':[{'id':uuid4().hex,'kind':'manual','title':'Start','config':'{"kind":"text","text":"input"}'},{'id':uuid4().hex,'kind':'save_note','title':'Save','config':'A note'}]}
        response=client.post('/api/code-library',json={'kind':'automation','title':'Invalid scope','definition':{'flow':json.dumps(value),'assistant_policy':policy}})
        assert response.status_code==422,response.text


def test_direct_code_tool_listing_keeps_empty_filter_default():
    from server.code_automation_tools import list_entries
    _,user=account()
    assert list_entries(user)['items']==[]

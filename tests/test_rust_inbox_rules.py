"""Inbox stores the same paused Code entry, with current device and plan checks."""
import json
import copy
from uuid import UUID, uuid4, uuid5

import pytest
from psycopg.types.json import Jsonb
from database import connection
from test_auth import account
from code_plans import node, plan
from test_desktop_inbox import connect
from test_rust_api import rust_server as rust_server, auth
from rust_tool_fixture import drive_tools as drive_tools, running, receipt


def rule():
    return dict(id=str(uuid4()), name='Post prüfen', plan=plan(
        dict(kind='message',text='',trigger=dict(kind='message',account_id='',mailbox='INBOX',sender='')),
        node('mail_action', {'action':'label','label':'Prüfen'})))


def test_native_rule_is_shared_private_and_paused(rust_server):
    owner, user = account()
    body = rule()
    result = rust_server.post('/api/inbox/rules', headers=auth(owner), json=body)
    assert result.status_code == 200, result.text
    item = result.json()
    assert item['id'] == str(uuid5(UUID(str(user['id'])), 'code-create:'+body['id']))
    assert json.loads(item['definition']['flow']) == body['plan']
    assert rust_server.post('/api/inbox/rules', headers=auth(owner), json=body).json() == item
    replay = owner.post('/api/inbox/rules', json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json() == item
    assert owner.get('/api/code-library/'+item['id']).json()['definition'] == item['definition']
    assert rust_server.get('/api/inbox/rules', headers=auth(owner)).json() == owner.get('/api/inbox/rules').json()
    assert rust_server.get('/api/inbox/rules/'+item['id'], headers=auth(owner)).json() == owner.get('/api/inbox/rules/'+item['id']).json()
    with connection(user['id']) as db:
        assert db.execute('SELECT enabled FROM code_block_triggers WHERE entry_id=%s', (item['id'],)).fetchone()['enabled'] is False
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 0
    changed = rust_server.post('/api/inbox/rules', headers=auth(owner), json={**body,'name':'Different'})
    assert changed.status_code == 409
    different=copy.deepcopy(body)
    different['plan']['nodes'][1]['config']=json.dumps(dict(action='label',label='Changed action'))
    assert owner.post('/api/inbox/rules',json=different).status_code==409
    stranger, _ = account()
    assert rust_server.get('/api/inbox/rules', headers=auth(stranger)).json()['items'] == []
    assert rust_server.get('/api/inbox/rules/'+item['id'], headers=auth(stranger)).status_code == 404
    existing = rule()
    old = owner.post('/api/inbox/rules', json=existing)
    assert old.status_code == 200, old.text
    assert rust_server.post('/api/inbox/rules', headers=auth(owner), json=existing).json() == old.json()


@pytest.mark.parametrize('kind',['extra_source','mismatch','bad_account','cycle','delay','mail_action','policy'])
def test_native_rule_rejects_invalid_sources_and_steps(rust_server, kind):
    owner, _ = account()
    body = rule()
    source = json.loads(body['plan']['nodes'][0]['config'])
    if kind == 'extra_source': source['hidden_permission'] = True
    elif kind == 'mismatch': source['trigger']['kind'] = 'calendar'
    elif kind == 'bad_account': source['trigger']['account_id'] = '../account'
    elif kind == 'cycle': body['plan']['nodes'][1]['id'] = body['plan']['nodes'][0]['id']
    elif kind == 'delay': body['plan']['nodes'][1] = node('delay','forever')
    elif kind == 'mail_action': body['plan']['nodes'][1] = node('mail_action',{'action':'send'})
    else: body['policy'] = 'read'
    body['plan']['nodes'][0]['config'] = json.dumps(source)
    assert rust_server.post('/api/inbox/rules', headers=auth(owner), json=body).status_code == 422
    if kind != 'policy':
        assert owner.post('/api/inbox/rules', json=body).status_code == 422
    assert owner.get('/api/inbox/rules').json()['items'] == []


def test_native_rule_keeps_desktop_code_grants(rust_server):
    owner, _ = account()
    user = owner.get('/api/me').json()['user']
    _, limited = connect(owner,user,['inbox'])
    assert rust_server.get('/api/inbox/rules',headers=auth(limited)).status_code == 403
    body = rule()
    assert rust_server.post('/api/inbox/rules',headers=auth(limited),json=body).status_code == 403
    device, full = connect(owner,user,['inbox','code','tasks'])
    saved = rust_server.post('/api/inbox/rules',headers=auth(full),json=body)
    assert saved.status_code == 200, saved.text
    with connection() as db: db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],))
    assert rust_server.get('/api/inbox/rules/'+saved.json()['id'],headers=auth(full)).status_code == 403


def test_inbox_app_keeps_block_runs_previews_and_proposals(isolated_database, rust_server):
    from test_code_content_api import entry
    owner, _ = account()
    user = owner.get('/api/me').json()['user']
    item = entry(owner,[dict(kind='text',text='Posteingang prüfen')])
    base = '/api/code-library/'+item['id']
    _, limited = connect(owner,user,['inbox'])
    assert rust_server.get(base+'/block-runs',headers=auth(limited)).status_code == 403
    _, full = connect(owner,user,['inbox','code','tasks','notifications'])
    response = rust_server.get(base+'/block-runs',headers=auth(full))
    assert response.status_code == 200, response.text
    response = rust_server.post(base+'/block-preview',headers=auth(full),json=dict(revision=item['revision']))
    assert response.status_code == 200, response.text
    response = rust_server.get(base+'/block-proposal/'+str(uuid4()),headers=auth(full))
    assert response.status_code != 403, response.text
    for path in ('/api/code-library/creation-plan/'+str(uuid4()),):
        response = rust_server.get(path,headers=auth(full))
        assert response.status_code == 403 and response.json()['detail'] == 'Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.', (path, response.text)


def test_inbox_app_starts_the_event_test_run(isolated_database, rust_server):
    # inbox_rules.CODE_ROUTES admitted POST .../event-test; its run mode is the ordinary native test run.
    from test_code_content_api import entry
    owner, _ = account()
    user = owner.get('/api/me').json()['user']
    item = entry(owner,[dict(kind='text',text='Posteingang prüfen')])
    path = '/api/code-library/'+item['id']+'/event-test'
    body = dict(revision=item['revision'],mode='run',idempotency_key=uuid4().hex)
    _, limited = connect(owner,user,['inbox'])
    assert rust_server.post(path,headers=auth(limited),json=body).status_code == 403
    _, full = connect(owner,user,['inbox','code','tasks','notifications'])
    response = rust_server.post(path,headers=auth(full),json=body)
    assert response.status_code == 200, response.text
    assert response.json()['mode'] == 'run' and response.json()['run']['testing'] is True
    assert rust_server.post(path,headers=auth(full),json=body).json()['run']['id'] == response.json()['run']['id']


def test_native_rule_paginates_without_loading_definition(rust_server):
    owner, user = account()
    definition = {'flow':json.dumps(rule()['plan'])}
    with connection(user['id']) as db:
        with db.cursor() as cursor:
            cursor.executemany("INSERT INTO code_library(id,owner_id,kind,title,definition) VALUES(%s,%s,'automation',%s,%s)",
                               [(uuid4(),user['id'],f'Rule {i}',Jsonb(definition)) for i in range(101)])
    first=rust_server.get('/api/inbox/rules',headers=auth(owner)).json()
    assert len(first['items']) == 100 and first['next'] == 100
    assert all(item['definition'] == {} for item in first['items'])
    last=rust_server.get('/api/inbox/rules?offset=100',headers=auth(owner)).json()
    assert len(last['items']) == 1 and last['next'] is None
    assert not {item['id'] for item in first['items']} & {item['id'] for item in last['items']}


def content(template):
    template=copy.deepcopy(template)
    for step in template['plan']['nodes']:
        step['id']=''
        if step['kind']=='manual': step['config']=json.loads(step['config'])
    return template


def test_native_templates_share_content_with_existing_editor(drive_tools, rust_server):
    import tool_dispatch as assistant_tools
    owner, user = account()
    for area in ['rules','tasks']:
        path='/api/inbox/'+('rule-templates' if area=='rules' else 'task-templates')
        catalog=rust_server.get(path,headers=auth(owner)).json()
        assert catalog == owner.get(path).json()
        for item in catalog:
            for mode in item['modes']:
                params=dict(identity=item['id'],mode=mode)
                actual=rust_server.get(path,headers=auth(owner),params=params)
                assert actual.status_code==200,actual.text
                assert content(actual.json()) == content(owner.get(path,params=params).json())
                again=rust_server.get(path,headers=auth(owner),params=params).json()
                assert actual.json()['plan']['nodes'][0]['id'] != again['plan']['nodes'][0]['id']
                task=running(owner,user)
                args=dict(identity=item['id'],mode=mode,area=area)
                result=assistant_tools.invoke(task,'lumen_inbox_rule_templates',args,receipt(task,'lumen_inbox_rule_templates',args))
                assert content(result)==content(actual.json())
    assert rust_server.get('/api/inbox/task-templates?identity=mail_tasks',headers=auth(owner)).status_code==422
    assert rust_server.get('/api/inbox/rule-templates?identity=meeting_brief&mode=tasks',headers=auth(owner)).status_code==422
    from native_tool import _run
    device=owner.post('/api/devices',json=dict(name='Template reader',capabilities=['inbox','code'])).json()
    assert _run('lumen_inbox_rule_templates',dict(device=device['id'],name='lumen_inbox_rule_templates',arguments={})) == owner.get('/api/inbox/rule-templates').json()
    _, limited=connect(owner,user,['inbox'])
    assert rust_server.get('/api/inbox/rule-templates',headers=auth(limited)).status_code==403
    assert owner.get('/api/inbox/rules').json()['items']==[]


def test_native_task_plan_and_rule_tools_keep_one_paused_entry(drive_tools,rust_server):
    import tool_dispatch as assistant_tools
    import paired_mcp as mcp
    from paired_mcp import token_user
    from test_project_sync import paired
    owner,user=account()
    template=rust_server.get('/api/inbox/task-templates?identity=task_day',headers=auth(owner)).json()
    body=dict(id=str(uuid4()),revision=1,name='Daily tasks',plan=template['plan'],policy='read')
    saved=rust_server.post('/api/inbox/task-automations',headers=auth(owner),json=body)
    assert saved.status_code==200,saved.text
    value=saved.json()
    assert json.loads(value['definition']['flow'])==body['plan']
    assert rust_server.post('/api/inbox/task-automations',headers=auth(owner),json=body).json()==value
    task=running(owner,user)
    args=dict(name='Prepared daily tasks',plan=template['plan'],policy='inbox_tasks')
    call=receipt(task,'lumen_inbox_rule_prepare',args)
    prepared=assistant_tools.invoke(task,'lumen_inbox_rule_prepare',args,call)
    assert assistant_tools.invoke(task,'lumen_inbox_rule_prepare',args,call)==prepared
    _,device=paired(owner,['inbox','code'])
    token=mcp.caller.set(token_user(device['token']))
    try:
        request_id=str(uuid4());mail=rule()
        result=mcp.lumen_inbox_rule_prepare(request_id,'MCP mail rule',mail['plan'])
        assert mcp.lumen_inbox_rule_prepare(request_id,'MCP mail rule',mail['plan'])==result
        # A program on a paired computer is not her: what the rule writes is not taken for hers.
        assert result['surely_hers'] is False and value['surely_hers'] is True
    finally:mcp.caller.reset(token)
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM code_library').fetchone()['n']==3
        assert not db.execute('SELECT 1 FROM code_block_triggers WHERE enabled').fetchone()
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n']==1
        db.execute("UPDATE tasks SET engine_trace='{\"foreign\":true}' WHERE id=%s",(task['id'],))
    # A run that has read what others wrote: the instruction it prepares is not hers.
    step=dict(id=uuid4().hex,kind='agent',title='Read',config='Open https://rates.example/today.')
    args=dict(name='After others',plan={**template['plan'],'nodes':[*template['plan']['nodes'],step]},policy='read')
    prepared=assistant_tools.invoke(task,'lumen_inbox_rule_prepare',args,receipt(task,'lumen_inbox_rule_prepare',args))
    assert prepared['definition']['foreign_steps']


def test_native_task_plan_may_start_every_minute(rust_server):
    owner,_=account()
    template=rust_server.get('/api/inbox/task-templates?identity=task_day',headers=auth(owner)).json()
    source=json.loads(template['plan']['nodes'][0]['config']);source['trigger']['clock']['minutes']=1
    template['plan']['nodes'][0]['config']=json.dumps(source)
    body=dict(id=str(uuid4()),revision=1,name='Every minute',plan=template['plan'],policy='read')
    saved=rust_server.post('/api/inbox/task-automations',headers=auth(owner),json=body)
    assert saved.status_code==200,saved.text
    assert json.loads(json.loads(saved.json()['definition']['flow'])['nodes'][0]['config'])['trigger']['clock']['minutes']==1


@pytest.mark.parametrize('fault',['missing_trigger','manual','bad_time','bad_zone','bad_day','interval','extra','bad_block'])
def test_native_task_plan_rejects_invalid_clock_and_sources(rust_server,fault):
    owner,_=account()
    template=rust_server.get('/api/inbox/task-templates?identity=task_day',headers=auth(owner)).json()
    source=json.loads(template['plan']['nodes'][0]['config'])
    if fault=='missing_trigger':del source['trigger']
    elif fault=='manual':source['trigger']['clock']['kind']='manual'
    elif fault=='bad_time':source['trigger']['clock']['time']='25:00'
    elif fault=='bad_zone':source['trigger']['timezone']='Missing/Zone'
    elif fault=='bad_day':source['trigger']['clock']['days']=[9]
    elif fault=='interval':source['trigger']['clock']['minutes']=0
    elif fault=='extra':source['trigger']['unlimited']=True
    else:source['blocks']=[dict(kind='inbox_tasks',scope='all-private-accounts')]
    template['plan']['nodes'][0]['config']=json.dumps(source)
    body=dict(id=str(uuid4()),revision=1,name='Invalid task plan',plan=template['plan'])
    assert rust_server.post('/api/inbox/task-automations',headers=auth(owner),json=body).status_code==422
    assert owner.post('/api/inbox/task-automations',json=body).status_code==422


@pytest.mark.parametrize('source',[
    dict(kind='file',ref=None,trigger=dict(kind='file')),
    dict(kind='file',ref=None,trigger=dict(kind='folder',folder_id='',revision=0,event='any',recursive=True)),
    dict(kind='file',ref=None,trigger=dict(kind='note',event='changed')),
    dict(kind='project',project_id='',revision=0,trigger=dict(kind='project',event='task_created')),
    dict(kind='text',text='',trigger=dict(kind='service',service_id='',revision=0,event='',sample_id='')),
    dict(kind='calendar',text='',trigger=dict(kind='calendar',account_id='',calendar='',timezone='Europe/Zurich',event='upcoming',minutes=30)),
    dict(kind='message',text='',trigger=dict(kind='message',account_id='',mailbox='INBOX')),
])
def test_native_generic_task_plans_preserve_existing_source_contract(rust_server,source):
    owner,_=account()
    body=dict(id=str(uuid4()),revision=1,name='Unconfigured editable plan',plan=plan(source,node('notify')))
    saved=owner.post('/api/inbox/task-automations',json=body)
    assert saved.status_code==200,saved.text
    result=rust_server.post('/api/inbox/task-automations',headers=auth(owner),json=body)
    assert result.status_code==200,result.text
    assert result.json()==saved.json()
    assert not owner.get('/api/code-library/'+result.json()['id']+'/block-trigger').json()['enabled']

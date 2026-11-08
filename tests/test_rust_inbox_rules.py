"""Inbox stores the same paused Code entry, with current device and plan checks."""
import json
import copy
from uuid import UUID, uuid4, uuid5

import pytest
from psycopg.types.json import Jsonb
from server.db import connection
from test_auth import account
from test_code_block_v3 import node, plan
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
    assert owner.get('/api/code-library/'+item['id']).json()['definition'] == item['definition']
    assert rust_server.get('/api/inbox/rules', headers=auth(owner)).json() == owner.get('/api/inbox/rules').json()
    assert rust_server.get('/api/inbox/rules/'+item['id'], headers=auth(owner)).json() == owner.get('/api/inbox/rules/'+item['id']).json()
    with connection(user['id']) as db:
        assert db.execute('SELECT enabled FROM code_block_triggers WHERE entry_id=%s', (item['id'],)).fetchone()['enabled'] is False
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 0
    changed = rust_server.post('/api/inbox/rules', headers=auth(owner), json={**body,'name':'Different'})
    assert changed.status_code == 409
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
    from server import assistant_tools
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
    from server.rust_tools import _run
    device=owner.post('/api/devices',json=dict(name='Template reader',capabilities=['inbox','code'])).json()
    assert _run('lumen_inbox_rule_templates',dict(device=device['id'],name='lumen_inbox_rule_templates',arguments={})) == owner.get('/api/inbox/rule-templates').json()
    _, limited=connect(owner,user,['inbox'])
    assert rust_server.get('/api/inbox/rule-templates',headers=auth(limited)).status_code==403
    assert owner.get('/api/inbox/rules').json()['items']==[]

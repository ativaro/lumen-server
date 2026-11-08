import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server import assistant_tools as tools, mail_search, mcp
from test_assistant_tools import task_for
from test_auth import account
from test_inbox import setup, SECRET
from rust_tool_fixture import running, receipt


@pytest.fixture(autouse=True)
def isolated(isolated_database):
    yield


def mailbox(monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    def search(target, credentials, options):
        assert options.sender == 'lea@example.test'
        return dict(messages=[dict(uid=7, validity='1', folder='INBOX', subject='Offer',
            sender='Lea <lea@example.test>', to='owner@example.test', message_id='<offer@example.test>')],
            next=None, limited=False)
    monkeypatch.setattr(mail_search, 'search', search)
    task = running(client, user)
    rows = tools.invoke(task, 'lumen_inbox_search', dict(account_id=cfg['id'], filters=dict(sender='lea@example.test')), uuid4())
    return client, user, cfg, task, rows['messages'][0]


def test_normal_tools_search_thread_labels_and_exact_reply(monkeypatch, tmp_path):
    client, user, cfg, task, row = mailbox(monkeypatch, tmp_path)
    reference = row['reference_id']
    thread = tools.invoke(task, 'lumen_inbox_thread', dict(message_id=reference), uuid4())
    assert str(thread['items'][0]['reference_id']) == str(reference)
    assert SECRET not in str(thread)
    original = client.patch('/api/inbox/messages/'+str(reference), json=dict(revision=row['reference_revision'], followup_at='2027-01-15T09:00:00Z', wait_for_reply=True)).json()
    row['reference_revision'] = original['reference_revision']
    args = dict(message_id=reference, changes=dict(revision=row['reference_revision'], labels=['Angebot'], favorite=True))
    changed = tools.invoke(task, 'lumen_inbox_organize', args, receipt(task, 'lumen_inbox_organize', args))
    assert changed['labels'] == ['Angebot']
    assert changed['wait_for_reply'] and changed['followup_at'] == original['followup_at']
    labels = tools.invoke(task, 'lumen_inbox_labels', dict(account_id=cfg['id']), uuid4())
    assert labels['items'] == [dict(name='Angebot', count=1)]
    selected = tools.invoke(task, 'lumen_inbox_organized', dict(view='label', label='Angebot'), uuid4())
    assert str(selected['items'][0]['reference_id']) == str(reference)
    with pytest.raises(HTTPException) as stale:
        args = dict(message_id=reference, changes=dict(revision=row['reference_revision'], labels=[]))
        tools.invoke(task, 'lumen_inbox_organize', args, receipt(task, 'lumen_inbox_organize', args))
    assert stale.value.status_code == 409
    arguments = dict(account_id=cfg['id'], recipients=['lea@example.test'],
        cc=['cc@example.test'], bcc=['bcc@example.test'], source_id=reference, subject='Re: Offer', body='Noch nicht gesendet')
    draft = tools.invoke(task, 'lumen_inbox_draft', arguments, receipt(task, 'lumen_inbox_draft', arguments))
    assert draft['state'] == 'pending' and str(draft['source_id']) == str(reference)
    assert draft['cc'] == ['cc@example.test'] and draft['bcc'] == ['bcc@example.test']
    assert client.get('/api/inbox/drafts/'+str(draft['id'])).json()['body'] == 'Noch nicht gesendet'
    recipients = tools.invoke(task, 'lumen_inbox_recipients', dict(query='lea'), uuid4())
    assert any(row['email'] == 'lea@example.test' for row in recipients)


def test_private_tools_and_mcp_keep_foreign_mail_out(monkeypatch, tmp_path):
    _, user, cfg, task, row = mailbox(monkeypatch, tmp_path)
    _, stranger = account()
    with pytest.raises(HTTPException):
        tools.invoke(task_for(stranger), 'lumen_inbox_thread', dict(message_id=row['reference_id']), uuid4())
    context = mcp.caller.set(user)
    try:
        assert mcp.lumen_inbox_search(cfg['id'], dict(sender='lea@example.test'))['messages']
        assert mcp.lumen_inbox_thread(str(row['reference_id']))['items']
        assert mcp.lumen_inbox_read('accounts')['text']
        assert mcp.lumen_inbox_recipients('lea')
        assert mcp.lumen_inbox_labels()['items'] == []
    finally:
        mcp.caller.reset(context)


def test_rule_tool_is_paused_idempotent_and_preserves_source(monkeypatch, tmp_path):
    client, _, cfg, task, row = mailbox(monkeypatch, tmp_path)
    request = uuid4()
    from test_code_block_v3 import node, plan
    source=dict(kind='message',text='',trigger=dict(kind='message',account_id=cfg['id'],mailbox='INBOX',sample=dict(uid=row['uid'],validity=str(row['validity']))))
    values=dict(name='Angebot',plan=plan(source,node('mail_action',json.dumps(dict(action='label',label='Angebot')))))
    request=receipt(task,'lumen_inbox_rule_prepare',values)
    first=tools.invoke(task,'lumen_inbox_rule_prepare',values,request)
    second=tools.invoke(task,'lumen_inbox_rule_prepare',values,request)
    assert first['id']==second['id']
    assert client.get('/api/inbox/rules').json()['items'][0]['id']==first['id']
    assert not client.get('/api/code-library/'+first['id']+'/block-trigger').json()['enabled']



def test_inbox_tool_schema_and_mobile_grants_are_complete():
    from server.mobile_devices import tool_areas
    for name, spec in tools.TOOLS.items():
        if name.startswith('lumen_inbox_'):
            assert tool_areas(name) == ('inbox',)
            assert spec['private'] and spec['capability'] == 'inbox'
    values = tools.TOOLS['lumen_inbox_read']['model'].model_validate(dict(area='mail', resource=uuid4(), offset=24000))
    assert values.offset == 24000
    with pytest.raises(Exception):
        tools.TOOLS['lumen_inbox_search']['model'].model_validate(dict(account_id=uuid4(), filters={'query':'x\nINJECT'}))


def test_mobile_inbox_discovery_and_invocation_follow_live_grants(monkeypatch, tmp_path):
    from test_mobile_login import phone
    _, user, cfg, task, row = mailbox(monkeypatch, tmp_path)
    mobile = phone()
    login = mobile.post('/api/auth/mobile/password', json=dict(email=user['email'], password='a sufficiently long test phrase'))
    login.raise_for_status()
    profile = mobile.get('/api/me').json()['user']
    task['tool_device_id'] = profile['device_id']
    assert 'lumen_inbox_thread' in {entry['name'] for entry in tools.catalogue(task)}
    assert tools.invoke(task, 'lumen_inbox_thread', dict(message_id=row['reference_id']), uuid4())['items']
    from server.db import connection
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'inbox') WHERE id=%s", (profile['device_id'],))
    assert 'lumen_inbox_thread' not in {entry['name'] for entry in tools.catalogue(task)}
    with pytest.raises(HTTPException) as denied:
        tools.invoke(task, 'lumen_inbox_thread', dict(message_id=row['reference_id']), uuid4())
    assert denied.value.status_code == 403

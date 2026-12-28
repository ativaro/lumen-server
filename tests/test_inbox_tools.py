import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
import tool_dispatch as tools
import paired_mcp as mcp
from database import connection
from test_assistant_tools import task_for
from test_auth import account
from test_inbox import SECRET
from rust_tool_fixture import running, receipt, invoke
from test_rust_mail_folders import imap_server as imap_server, mailbox as account_mailbox
from test_rust_mail_messages import messages


@pytest.fixture(autouse=True)
def isolated(isolated_database):
    yield


def mailbox(imap_server, monkeypatch, tmp_path):
    """A connected synthetic mailbox and the first header the native provider search returns."""
    messages(imap_server, 3)
    client, user, cfg, _ = account_mailbox(imap_server, monkeypatch, tmp_path)
    task = running(client, user)
    rows = invoke(task, 'lumen_inbox_search', dict(account_id=cfg['id'], filters=dict(sender='sender@example.test')))
    assert any(b'FROM "sender@example.test"' in command for command in imap_server['searches'])
    return client, user, cfg, task, rows['messages'][0]


def test_normal_tools_search_thread_labels_and_exact_reply(imap_server, monkeypatch, tmp_path):
    client, user, cfg, task, row = mailbox(imap_server, monkeypatch, tmp_path)
    reference = row['reference_id']
    thread = invoke(task, 'lumen_inbox_thread', dict(message_id=reference))
    assert str(thread['items'][0]['reference_id']) == str(reference)
    assert SECRET not in str(thread)
    original = client.patch('/api/inbox/messages/'+str(reference), json=dict(revision=row['reference_revision'], followup_at='2027-01-15T09:00:00Z', wait_for_reply=True)).json()
    row['reference_revision'] = original['reference_revision']
    # The star is the mailbox's (lumen_inbox_change star); the private organization has no favorite any more.
    with pytest.raises(HTTPException) as gone:
        args = dict(message_id=reference, changes=dict(revision=row['reference_revision'], favorite=True))
        tools.invoke(task, 'lumen_inbox_organize', args, receipt(task, 'lumen_inbox_organize', args))
    assert gone.value.status_code in (400, 422)
    assert 'favorite' not in str(tools.TOOLS['lumen_inbox_organize']['inputSchema'])
    args = dict(message_id=reference, changes=dict(revision=row['reference_revision'], labels=['Angebot']))
    changed = tools.invoke(task, 'lumen_inbox_organize', args, receipt(task, 'lumen_inbox_organize', args))
    # The run has read mail: the change waits for her permission.
    assert changed['done'] is False
    assert client.post(f"/api/acts/{changed['act']}/decision", json=dict(allow=True)).json()['state'] == 'done'
    changed = client.get(f'/api/inbox/messages/{reference}/reference').json()
    assert changed['labels'] == ['Angebot']
    assert changed['wait_for_reply'] and changed['followup_at'] == original['followup_at']
    labels = invoke(task, 'lumen_inbox_labels', dict(account_id=cfg['id']))
    assert labels['items'] == [dict(name='Angebot', count=1)]
    selected = invoke(task, 'lumen_inbox_organized', dict(view='label', label='Angebot'))
    assert str(selected['items'][0]['reference_id']) == str(reference)
    args = dict(message_id=reference, changes=dict(revision=row['reference_revision'], labels=[]))
    with pytest.raises(HTTPException) as stale:
        tools.invoke(task, 'lumen_inbox_organize', args, receipt(task, 'lumen_inbox_organize', args))
    assert (stale.value.status_code, stale.value.detail) == (409, 'Nachricht inzwischen geändert. Bitte neu laden.')
    assert client.get(f'/api/inbox/messages/{reference}/reference').json()['labels'] == ['Angebot']
    arguments = dict(account_id=cfg['id'], recipients=['sender@example.test'],
        cc=['cc@example.test'], bcc=['bcc@example.test'], source_id=reference, subject='Re: Nachricht', body='Noch nicht gesendet')
    draft = tools.invoke(task, 'lumen_inbox_draft', arguments, receipt(task, 'lumen_inbox_draft', arguments))
    assert draft['state'] == 'pending' and str(draft['source_id']) == str(reference)
    assert draft['cc'] == ['cc@example.test'] and draft['bcc'] == ['bcc@example.test']
    assert client.get('/api/inbox/drafts/'+str(draft['id'])).json()['body'] == 'Noch nicht gesendet'
    recipients = invoke(task, 'lumen_inbox_recipients', dict(query='sender'))
    assert any(row['email'] == 'sender@example.test' for row in recipients)


def test_private_tools_and_mcp_keep_foreign_mail_out(imap_server, monkeypatch, tmp_path):
    from paired_mcp import token_user
    client, user, cfg, task, row = mailbox(imap_server, monkeypatch, tmp_path)
    _, stranger = account()
    with pytest.raises(HTTPException):
        invoke(task_for(stranger), 'lumen_inbox_thread', dict(message_id=row['reference_id']))
    device = client.post('/api/devices', json=dict(name='Inbox reader', capabilities=['inbox'])).json()
    context = mcp.caller.set(token_user(device['token']))
    try:
        assert mcp.lumen_inbox_search(cfg['id'], dict(sender='sender@example.test'))['messages']
        favorites = mcp.lumen_inbox_organized('favorites')['items']
        assert favorites and all(item['favorite'] and str(item['account_id']) == cfg['id'] for item in favorites)
        accounts = mcp.lumen_inbox_read('accounts')
        assert cfg['id'] in accounts['text'] and SECRET not in accounts['text']
        assert mcp.lumen_inbox_recipients('sender')
    finally:
        mcp.caller.reset(context)


def test_mail_view_and_attachment_text_come_from_the_selected_message(imap_server, monkeypatch, tmp_path):
    from test_rust_mail_body import leaf
    plain, note = b'Body of the message.', b'Attachment line one\nline two\n'
    imap_server['messages'] = {1: b'From: Sender <sender@example.test>\r\nTo: Reader <reader@example.test>\r\nSubject: With note\r\nDate: Fri, 6 Nov 2026 10:00:00 +0100\r\n\r\n'}
    imap_server['body_parts'] = {'1': plain, '2': note}
    imap_server['bodystructure'] = b'(' + leaf('text/plain', plain) + leaf('text/plain', note, name='note.txt') + b' "MIXED" NIL NIL NIL NIL)'
    client, user, cfg, _ = account_mailbox(imap_server, monkeypatch, tmp_path)
    task = running(client, user)
    row = invoke(task, 'lumen_inbox_search', dict(account_id=cfg['id']))['messages'][0]
    view = invoke(task, 'lumen_inbox_read', dict(area='mail', resource=str(row['reference_id'])))
    mail = json.loads(view['text'])
    assert view['title'] == 'With note' and view['next_offset'] is None
    assert mail['body'] == 'Body of the message.' and mail['attachments'] == [dict(id=0, name='note.txt', size=len(note))]
    assert SECRET not in view['text']
    text = invoke(task, 'lumen_inbox_attachment_read', dict(message_id=str(row['reference_id']), part=0))
    assert text['name'] == 'note.txt' and 'Attachment line one' in text['text']
    with pytest.raises(HTTPException):
        invoke(task, 'lumen_inbox_attachment_read', dict(message_id=str(row['reference_id']), part=7))
    accounts = json.loads(invoke(task, 'lumen_inbox_read', dict(area='accounts'))['text'])
    assert [set(account) for account in accounts] == [{'id', 'title', 'address', 'last_error'}]
    folders = invoke(task, 'lumen_inbox_folders', dict(account_id=cfg['id']))
    assert folders['folders'] and SECRET not in json.dumps(folders)
    assert not {b'STORE', b'APPEND', b'EXPUNGE'} & set(imap_server['verbs'])
    _, stranger = account()
    with pytest.raises(HTTPException):
        invoke(task_for(stranger), 'lumen_inbox_read', dict(area='mail', resource=str(row['reference_id'])))


def test_rule_tool_is_paused_idempotent_and_preserves_source(imap_server, monkeypatch, tmp_path):
    client, _, cfg, task, row = mailbox(imap_server, monkeypatch, tmp_path)
    request = uuid4()
    from code_plans import node, plan
    source=dict(kind='message',text='',trigger=dict(kind='message',account_id=cfg['id'],mailbox='INBOX',sample=dict(uid=row['uid'],validity=str(row['validity']))))
    values=dict(name='Angebot',plan=plan(source,node('mail_action',json.dumps(dict(action='label',label='Angebot')))))
    request=receipt(task,'lumen_inbox_rule_prepare',values)
    first=tools.invoke(task,'lumen_inbox_rule_prepare',values,request)
    second=tools.invoke(task,'lumen_inbox_rule_prepare',values,request)
    assert first['id']==second['id']
    assert client.get('/api/inbox/rules').json()['items'][0]['id']==first['id']
    assert not client.get('/api/code-library/'+first['id']+'/block-trigger').json()['enabled']





def test_mobile_inbox_discovery_and_invocation_follow_live_grants(imap_server, monkeypatch, tmp_path):
    from test_mobile_login import phone
    client, user, cfg, task, row = mailbox(imap_server, monkeypatch, tmp_path)
    mobile = phone()
    login = mobile.post('/api/auth/mobile/password', json=dict(email=user['email'], password='a sufficiently long test phrase'))
    login.raise_for_status()
    profile = mobile.get('/api/me').json()['user']
    with connection() as db:
        task = db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *', (profile['device_id'], task['id'])).fetchone()
    assert 'lumen_inbox_thread' in {entry['name'] for entry in tools.catalogue(task)}
    assert invoke(task, 'lumen_inbox_thread', dict(message_id=row['reference_id']))['items']
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'inbox') WHERE id=%s", (profile['device_id'],))
    # The run that read the thread ends with the grant; a new phone run neither lists nor calls it.
    with pytest.raises(HTTPException):
        tools.catalogue(task)
    fresh = running(client, user)
    with connection() as db:
        fresh = db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *', (profile['device_id'], fresh['id'])).fetchone()
    assert 'lumen_inbox_thread' not in {entry['name'] for entry in tools.catalogue(fresh)}
    # An unlisted tool is refused and ends the run, as every check of its receipt fails.
    with pytest.raises(HTTPException) as denied:
        invoke(fresh, 'lumen_inbox_thread', dict(message_id=row['reference_id']))
    assert denied.value.status_code == 503

"""Cached references obey sync tombstones and remain isolated without reading credentials."""
from uuid import uuid4
import pytest
from fastapi import HTTPException

from psycopg.types.json import Jsonb

from database import connection
from server.inbox_messages import remember_result
from test_auth import account
from test_inbox import setup
from test_rust_api import rust_server as rust_server, auth
from rust_tool_fixture import drive_tools as drive_tools, running, receipt


def seed(request, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch,tmp_path)
    native = request.getfixturevalue('rust_server')
    messages = [dict(uid=n,validity='1',folder='INBOX',subject=f'Mail {n}',sender='sender@example.test',favorite=n==1) for n in (1,2)]
    with connection(user['id']) as db:
        row = db.execute('SELECT * FROM mail_accounts WHERE id=%s',(cfg['id'],)).fetchone()
        remember_result(db,row,user,{'messages':messages})
    return owner,user,cfg,native,messages


def test_native_message_edits_are_exact_private_and_revision_bound(request, monkeypatch, tmp_path):
    owner, _, _, native, rows = seed(request, monkeypatch, tmp_path)
    path = '/api/inbox/messages/' + str(rows[0]['reference_id'])
    body = dict(revision=rows[0]['reference_revision'], labels=[' Finanzen ', 'Français'], favorite=True,
                snoozed_until='2027-01-15T09:00:00+01:00', followup_at='2027-01-16T11:00:00Z', wait_for_reply=True)
    saved = native.patch(path, headers=auth(owner), json=body)
    assert saved.status_code == 200, saved.text
    value = saved.json()
    assert value == owner.get(path + '/reference').json()
    assert value['labels'] == ['Finanzen','Français'] and value['wait_for_reply']
    assert native.patch(path, headers=auth(owner), json=body).status_code == 409
    for fields in ({}, {'labels':['Straße','STRASSE']}, {'favorite':None},
                   {'followup_at':'2027-01-15T09:00:00'}, {'unknown':1}):
        assert native.patch(path, headers=auth(owner), json=dict(revision=value['reference_revision'], **fields)).status_code == 422
    assert native.patch(path, headers={**auth(owner),'X-Lumen-CSRF':'wrong'}, json=body).status_code == 403
    foreign, _ = account()
    assert native.patch(path, headers=auth(foreign), json=body).status_code == 404
    cleared = native.patch(path, headers=auth(owner), json=dict(revision=value['reference_revision'], snoozed_until=None, followup_at=None))
    assert cleared.status_code == 200 and cleared.json()['snoozed_until'] is None and cleared.json()['followup_at'] is None


def test_native_message_edit_tools_share_the_writer(drive_tools, request, monkeypatch, tmp_path):
    from server import assistant_tools
    import paired_mcp as mcp
    from paired_mcp import token_user
    from test_project_sync import paired
    owner, user, _, native, rows = seed(request, monkeypatch, tmp_path)
    identity = str(rows[0]['reference_id'])
    task = running(owner, user)
    args = dict(message_id=identity, changes=dict(revision=rows[0]['reference_revision'], labels=['Agent']))
    value = assistant_tools.invoke(task, 'lumen_inbox_organize', args, receipt(task, 'lumen_inbox_organize', args))
    assert value['labels'] == ['Agent']
    _, device = paired(owner, ['inbox'])
    token = mcp.caller.set(token_user(device['token']))
    try:
        value = mcp.lumen_inbox_organize(identity, dict(revision=value['reference_revision'], labels=['MCP']))
        assert value['labels'] == ['MCP']
        assert native.get('/api/inbox/messages/'+identity+'/reference', headers=auth(owner)).json() == value
        with connection() as db:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
        with pytest.raises(HTTPException):
            mcp.lumen_inbox_organize(identity, dict(revision=value['reference_revision'], labels=[]))
    finally:
        mcp.caller.reset(token)


def test_native_cached_metadata_labels_and_organized_match_current_api(request, monkeypatch, tmp_path):
    owner,user,cfg,native,rows = seed(request,monkeypatch,tmp_path)
    path = '/api/inbox/messages/'+str(rows[0]['reference_id'])
    with connection(user['id']) as db:
        db.execute("UPDATE inbox_message_states SET metadata=metadata||%s,snoozed_until='2026-12-01T10:00:00Z',wait_for_reply=true WHERE id=%s",(Jsonb({'labels':['Important','Private']}),rows[0]['reference_id']))
    assert native.get(path+'/reference',headers=auth(owner)).json() == owner.get(path+'/reference').json()
    for view,label in [('favorites',None),('later',None),('waiting',None),('label','Important')]:
        params = {'view':view, **({'label':label} if label else {})}
        actual = native.get('/api/inbox/organized',headers=auth(owner),params=params)
        assert actual.status_code == 200, actual.text
        assert actual.json() == owner.get('/api/inbox/organized',params=params).json()
    for params in ({},{'account':cfg['id']}):
        assert native.get('/api/inbox/labels',headers=auth(owner),params=params).json() == owner.get('/api/inbox/labels',params=params).json()
    other,_ = account()
    assert native.get(path+'/reference',headers=auth(other)).status_code == 404
    assert native.get('/api/inbox/labels',headers=auth(other)).json()['items'] == []
    assert native.get('/api/inbox/organized',headers=auth(other),params={'view':'favorites'}).json()['items'] == []
    # Metadata needs current authority, but no access to password material.
    with connection(user['id']) as db:
        db.execute("UPDATE mail_accounts SET config_cipher='unreadable' WHERE id=%s",(cfg['id'],))
    assert native.get(path+'/reference',headers=auth(owner)).status_code == 200


def test_native_reference_rejects_uid_reset_deleted_mail_and_removed_folder(request, monkeypatch, tmp_path):
    owner,user,cfg,native,rows = seed(request,monkeypatch,tmp_path)
    path = '/api/inbox/messages/'+str(rows[0]['reference_id'])+'/reference'
    with connection(user['id']) as db:
        db.execute("UPDATE inbox_message_states SET updated='2026-01-01T00:00:00Z' WHERE account_id=%s",(cfg['id'],))
        db.execute("INSERT INTO inbox_sync_state(account_id,user_id,folders,discovered) VALUES(%s,%s,'[{\"id\":\"INBOX\"}]',now())",(cfg['id'],user['id']))
        db.execute("INSERT INTO inbox_sync_folders(account_id,user_id,folder,validity,uids,checked_at) VALUES(%s,%s,'INBOX',2,'{\"1\":true}',now())",(cfg['id'],user['id']))
    assert native.get(path,headers=auth(owner)).status_code == owner.get(path).status_code == 409
    action = {'operation_id':str(uuid4()),'messages':[{'id':str(rows[0]['reference_id']),'revision':1}],'action':'read'}
    assert native.post('/api/inbox/messages/actions',headers=auth(owner),json=action).status_code == 409
    with connection(user['id']) as db:
        db.execute("UPDATE inbox_sync_folders SET validity=1,uids='{}' WHERE account_id=%s",(cfg['id'],))
    assert native.get(path,headers=auth(owner)).status_code == owner.get(path).status_code == 404

    with connection(user['id']) as db:
        db.execute("UPDATE inbox_sync_folders SET uids='{\"1\":true}' WHERE account_id=%s",(cfg['id'],))
    assert native.get(path,headers=auth(owner)).status_code == 200
    with connection(user['id']) as db:
        db.execute("UPDATE inbox_sync_state SET folders='[]' WHERE account_id=%s",(cfg['id'],))
    assert native.get(path,headers=auth(owner)).status_code == owner.get(path).status_code == 404


def test_native_threads_keep_rfc_links_date_order_and_private_bcc(request, monkeypatch, tmp_path):
    owner,user,cfg,native,_ = seed(request,monkeypatch,tmp_path)
    rows=[]
    for n,sent in enumerate(['not a date','Fri, 06 Nov 2026 08:00:00 +0100','2026-11-06T07:15:00Z','2026-11-06T07:16:00','2026-11-06T07:15:00.123456Z'],10):
        rows.append(dict(uid=n,validity='1',folder='INBOX',subject='Same subject',sender='sender@example.test',message_id=f'<thread-{n}@example.test>',references='<thread-10@example.test>',sent=sent))
    unrelated=dict(uid=90,validity='1',folder='INBOX',subject='Same subject',message_id='<unrelated@example.test>')
    with connection(user['id']) as db:
        saved=db.execute('SELECT * FROM mail_accounts WHERE id=%s',(cfg['id'],)).fetchone()
        remember_result(db,saved,user,{'messages':rows+[unrelated]})
    draft=owner.post('/api/inbox/drafts',json={'id':str(uuid4()),'account_id':cfg['id'],'recipients':['to@example.test'],'bcc':['hidden@example.test'],'subject':'Reply','body':'Hidden draft body','source_id':str(rows[0]['reference_id'])})
    assert draft.status_code==200,draft.text
    with connection(user['id']) as db:
        db.execute("UPDATE mail_drafts SET state='accepted' WHERE id=%s",(draft.json()['id'],))
    path='/api/inbox/messages/'+str(rows[0]['reference_id'])+'/thread'
    actual=native.get(path,headers=auth(owner))
    assert actual.status_code==200,actual.text
    assert actual.json()==owner.get(path).json()
    assert len(actual.json()['items'])==6
    assert 'hidden@example.test' not in actual.text and 'Hidden draft body' not in actual.text
    assert 'unrelated@example.test' not in actual.text


def test_native_thread_caps_cycles_and_duplicate_folder_copies(request, monkeypatch, tmp_path):
    owner,user,cfg,native,_=seed(request,monkeypatch,tmp_path)
    rows=[dict(uid=n,validity='1',folder='INBOX',message_id=f'<item-{n}@example.test>',references='<root@example.test>',sent='invalid') for n in range(10,114)]
    rows.append({**rows[0],'folder':'U2VudA'})
    with connection(user['id']) as db:
        saved=db.execute('SELECT * FROM mail_accounts WHERE id=%s',(cfg['id'],)).fetchone()
        remember_result(db,saved,user,{'messages':rows})
    path='/api/inbox/messages/'+str(rows[0]['reference_id'])+'/thread'
    actual=native.get(path,headers=auth(owner))
    assert actual.status_code==200,actual.text
    assert actual.json()==owner.get(path).json()
    assert len(actual.json()['items'])==100 and actual.json()['truncated']

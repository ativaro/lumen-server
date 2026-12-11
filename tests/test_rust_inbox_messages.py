from uuid import uuid5
from psycopg.types.json import Jsonb
"""Cached references obey sync tombstones and remain isolated without reading credentials."""
from uuid import uuid4
import pytest
from fastapi import HTTPException

from psycopg.types.json import Jsonb

from database import connection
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
        for item in messages:
            # The state row a native header read leaves for each message (identity from folder, validity, UID).
            identity=uuid5(row['id'],item['folder']+':'+str(item['validity'])+':'+str(item['uid']))
            db.execute("""INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",(identity,user['id'],row['id'],item['folder'],int(item['validity']),
                item['uid'],Jsonb({'subject':item['subject'],'sender':item['sender']}),item['favorite']))
            # The read answer names each message by this state row.
            item.update(reference_id=identity, reference_revision=1)
    return owner,user,cfg,native,messages


# Restored after the R26 cleanup: these tests exercise the native owner.

def test_native_message_edits_are_exact_private_and_revision_bound(request, monkeypatch, tmp_path):
    owner, _, _, native, rows = seed(request, monkeypatch, tmp_path)
    path = '/api/inbox/messages/' + str(rows[0]['reference_id'])
    body = dict(revision=rows[0]['reference_revision'], labels=[' Finanzen ', 'Français'],
                snoozed_until='2027-01-15T09:00:00+01:00', followup_at='2027-01-16T11:00:00Z', wait_for_reply=True)
    saved = native.patch(path, headers=auth(owner), json=body)
    assert saved.status_code == 200, saved.text
    value = saved.json()
    assert value == owner.get(path + '/reference').json()
    assert value['labels'] == ['Finanzen','Français'] and value['wait_for_reply']
    # The star is the mailbox's (mail_change star), never set by this private organization: it stays what the mailbox said.
    assert value['favorite'] is True
    assert native.patch(path, headers=auth(owner), json=body).status_code == 409
    for fields in ({}, {'labels':['Straße','STRASSE']}, {'favorite':None}, {'favorite':True}, {'favorite':False},
                   {'followup_at':'2027-01-15T09:00:00'}, {'unknown':1}):
        assert native.patch(path, headers=auth(owner), json=dict(revision=value['reference_revision'], **fields)).status_code == 422
    assert native.patch(path, headers={**auth(owner),'X-Lumen-CSRF':'wrong'}, json=body).status_code == 403
    foreign, _ = account()
    assert native.patch(path, headers=auth(foreign), json=body).status_code == 404
    cleared = native.patch(path, headers=auth(owner), json=dict(revision=value['reference_revision'], snoozed_until=None, followup_at=None))
    assert cleared.status_code == 200 and cleared.json()['snoozed_until'] is None and cleared.json()['followup_at'] is None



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

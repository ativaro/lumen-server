"""Real TLS header sync through the private native worker entry point."""
from concurrent.futures import ThreadPoolExecutor
import sys
import pytest

from server.db import connection
from server.inbox_sync import native
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_mail_messages import messages


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def test_native_sync_keeps_cursors_across_processes_and_uid_changes(imap_server, monkeypatch, tmp_path):
    messages(imap_server,250)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    prefs=owner.get('/api/inbox/preferences').json()
    owner.put('/api/inbox/preferences',json={**prefs,'poll_minutes':0}).raise_for_status()
    assert native('enqueue') is False
    path='/api/inbox/accounts/'+cfg['id']+'/sync'
    owner.post(path).raise_for_status()
    for _ in range(9):
        assert native('process',cfg['id']) is True
    status=owner.get(path).json()
    assert status['complete'] and status['folders_total']==status['folders_done']==4
    assert native('process',cfg['id']) is False
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM inbox_message_states WHERE account_id=%s',(cfg['id'],)).fetchone()['n']==1000
        old=db.execute("SELECT id FROM inbox_message_states WHERE account_id=%s AND folder='INBOX' AND uid=250",(cfg['id'],)).fetchone()['id']
    imap_server['messages'].pop(250)
    owner.post(path).raise_for_status()
    native('process',cfg['id'])
    native('process',cfg['id'])
    assert owner.get('/api/inbox/messages/'+str(old)+'/reference').status_code==404
    imap_server['validity']=8
    owner.post(path).raise_for_status()
    native('process',cfg['id'])
    native('process',cfg['id'])
    assert owner.get('/api/inbox/messages/'+str(old)+'/reference').status_code==409
    assert not {b'STORE',b'APPEND',b'EXPUNGE'} & set(imap_server['verbs'])


def test_native_sync_does_not_publish_after_account_revocation(imap_server, monkeypatch, tmp_path):
    messages(imap_server,3)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/sync'
    owner.post(path).raise_for_status()
    native('process',cfg['id'])
    imap_server['blocked']=True
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(native,'process',cfg['id'])
        assert imap_server['ready'].wait(3)
        owner.delete('/api/inbox/accounts/'+cfg['id']).raise_for_status()
        imap_server['release'].set()
        pending.result(timeout=5)
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM inbox_message_states WHERE account_id=%s',(cfg['id'],)).fetchone()['n']==0


def test_native_sync_caps_inventory_before_header_publication(imap_server, monkeypatch, tmp_path):
    imap_server['messages']={n:b'' for n in range(1,100002)}
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/sync'
    owner.post(path).raise_for_status()
    native('process',cfg['id'])
    native('process',cfg['id'])
    status=owner.get(path).json()
    assert not status['complete'] and '100000' in status['error']
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM inbox_message_states WHERE account_id=%s',(cfg['id'],)).fetchone()['n']==0


def test_private_native_child_receives_provider_config_without_unrelated_secrets(monkeypatch, tmp_path):
    from server.rust_tools import _run
    binary=tmp_path/'native-config-check'
    binary.write_text('#!'+sys.executable+'\n'+'''import json, os, sys
json.load(sys.stdin)
if sys.argv[1]=='inbox-sync':
    assert os.environ['LUMEN_INBOX_GOOGLE_CLIENT_ID']=='synthetic-client'
    assert os.environ['LUMEN_INBOX_GOOGLE_CLIENT_SECRET']=='synthetic-provider-secret'
    assert os.environ['SSL_CERT_FILE']=='synthetic-ca-path'
    assert 'UNRELATED_DEBUG_SECRET' not in os.environ
else:
    assert 'LUMEN_INBOX_GOOGLE_CLIENT_SECRET' not in os.environ
print(json.dumps({'result':True}))
''')
    binary.chmod(0o700)
    monkeypatch.setenv('LUMEN_RUST_TOOL_BINARY',str(binary))
    monkeypatch.setenv('LUMEN_INBOX_GOOGLE_CLIENT_ID','synthetic-client')
    monkeypatch.setenv('LUMEN_INBOX_GOOGLE_CLIENT_SECRET','synthetic-provider-secret')
    monkeypatch.setenv('SSL_CERT_FILE','synthetic-ca-path')
    monkeypatch.setenv('UNRELATED_DEBUG_SECRET','must-not-reach-child')
    assert _run('inbox-sync',{},mode='inbox-sync') is True
    assert _run('learning-session',{},mode='learning-session') is True

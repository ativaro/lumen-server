"""Real TLS mutations, exact Inbox receipts and no retry after an uncertain effect."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import base64
import pytest
from server.db import connection
from test_rust_api import rust_server as rust_server,auth
from test_rust_mail_folders import imap_server as imap_server,mailbox
from test_rust_mail_body import mixed


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def selected(server,rust,monkeypatch,tmp_path):
    mixed(server);server['allow_write']=True;server['allow_move']=True
    server['mailboxes']={'INBOX':{1:{'header':server['messages'][1],'structure':server['bodystructure'],'parts':server['body_parts']}}}
    server['read_mail']=lambda folder:server['mailboxes'].get(folder,{})
    owner,user,cfg,_=mailbox(server,monkeypatch,tmp_path)
    response=rust.get('/api/inbox/accounts/'+cfg['id']+'/messages',headers=auth(owner));assert response.status_code==200,response.text
    return owner,user,cfg,response.json()['messages'][0]


@pytest.mark.parametrize('action',['read','unread','star','unstar','move'])
def test_native_mail_action_changes_provider_once_and_reuses_original_receipt(imap_server,rust_server,monkeypatch,tmp_path,action):
    owner,user,cfg,message=selected(imap_server,rust_server,monkeypatch,tmp_path)
    body={'operation_id':str(uuid4()),'action':action,'messages':[{'id':message['reference_id'],'revision':message['reference_revision']}]}
    if action=='move':body['destination']=base64.urlsafe_b64encode(b'Archive').decode()
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies=list(pool.map(lambda _:rust_server.post('/api/inbox/messages/actions',headers=auth(owner),json=body),range(2)))
    assert all(r.status_code==200 for r in replies),[r.text for r in replies]
    accepted=[r.json() for r in replies if r.json()['state']=='accepted']
    assert accepted,[r.json() for r in replies]
    result=accepted[0]
    assert all(r.json()['state'] in ('sending','accepted') for r in replies) and imap_server['changes']==1
    again=owner.post('/api/inbox/messages/actions',json=body);assert again.status_code==200,again.text
    assert again.json()==result
    assert rust_server.get('/api/inbox/message-actions/'+body['operation_id'],headers=auth(owner)).json()==owner.get('/api/inbox/message-actions/'+body['operation_id']).json()==result
    updated=result['results'][0]
    if action=='move':assert updated['uid']==101 and updated['validity']=='8' and updated['folder']==body['destination']
    else:
        flags=imap_server['flags'][('INBOX',1)]
        if action in ('read','unread'):assert (b'\\Seen' in flags)==(action=='read')
        else:assert (b'\\Flagged' in flags)==(action=='star')
    with connection(user['id']) as db:assert db.execute('SELECT count(*) n FROM inbox_mail_operations').fetchone()['n']==1
    invalid={**body,'operation_id':str(uuid4()),'messages':[{'id':message['reference_id'],'revision':message['reference_revision']}]}
    assert rust_server.post('/api/inbox/messages/actions',headers=auth(owner),json=invalid).status_code==409
    assert imap_server['changes']==1


def test_uncertain_mail_effect_is_not_automatically_repeated(imap_server,rust_server,monkeypatch,tmp_path):
    owner,user,cfg,message=selected(imap_server,rust_server,monkeypatch,tmp_path)
    imap_server['disconnect_after_change']=True
    body={'operation_id':str(uuid4()),'action':'unread','messages':[{'id':message['reference_id'],'revision':message['reference_revision']}]}
    response=rust_server.post('/api/inbox/messages/actions',headers=auth(owner),json=body);assert response.status_code==200,response.text
    result=response.json();assert result['state']=='uncertain',result
    assert imap_server['changes']==1 and b'\\Seen' not in imap_server['flags'][('INBOX',1)]
    assert rust_server.post('/api/inbox/messages/actions',headers=auth(owner),json=body).json()==result
    assert imap_server['changes']==1


@pytest.mark.parametrize('failure',['missing_move','invalid_mapping'])
def test_move_requires_confirmed_mapping_and_never_falls_back(imap_server,rust_server,monkeypatch,tmp_path,failure):
    owner,user,cfg,message=selected(imap_server,rust_server,monkeypatch,tmp_path)
    imap_server['allow_move']=failure!='missing_move'
    imap_server['invalid_mapping']=failure=='invalid_mapping'
    body={'operation_id':str(uuid4()),'action':'move','destination':base64.urlsafe_b64encode(b'Archive').decode(),'messages':[{'id':message['reference_id'],'revision':message['reference_revision']}]}
    response=rust_server.post('/api/inbox/messages/actions',headers=auth(owner),json=body);assert response.status_code==200,response.text
    result=response.json();assert result['state']==('rejected' if failure=='missing_move' else 'uncertain'),result
    assert imap_server.get('changes',0)==(0 if failure=='missing_move' else 1)
    assert rust_server.post('/api/inbox/messages/actions',headers=auth(owner),json=body).json()==result
    assert imap_server.get('changes',0)==(0 if failure=='missing_move' else 1)



def test_concurrent_mail_changes_leave_database_capacity(imap_server,rust_server,monkeypatch,tmp_path):
    from test_auth import account
    owner,user,cfg,message=selected(imap_server,rust_server,monkeypatch,tmp_path)
    work=[(owner,message)]
    for _ in range(9):
        client,_=account();body={**cfg,'id':str(uuid4())}
        client.post('/api/inbox/accounts',json=body).raise_for_status()
        response=rust_server.get('/api/inbox/accounts/'+body['id']+'/messages',headers=auth(client));response.raise_for_status()
        work.append((client,response.json()['messages'][0]))
    imap_server['store_delay']=.08
    def change(item):
        client,message=item
        return rust_server.post('/api/inbox/messages/actions',headers=auth(client),json={'operation_id':str(uuid4()),'action':'read','messages':[{'id':message['reference_id'],'revision':message['reference_revision']}]})
    with ThreadPoolExecutor(max_workers=10) as pool:results=list(pool.map(change,work))
    assert all(r.status_code==200 and r.json()['state']=='accepted' for r in results),[(r.status_code,r.text) for r in results]
    assert imap_server['changes']==10

"""Control decisions must recheck the selected original Inbox object."""
from uuid import uuid4

import pytest

from server.db import connection
from test_inbox import setup
from test_inbox_chat import native_mail
from test_rust_mail_folders import imap_server as imap_server
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_remote import calendar_account as calendar_account
from test_calendar import dav_server as dav_server


@pytest.mark.parametrize("imap_server", ["ssl"], indirect=True)
@pytest.mark.parametrize("area", ["contacts", "accounts", "drafts", "mail", "calendar"])
def test_native_inbox_cancel_fences_removed_original(imap_server, rust_server, monkeypatch, tmp_path, area):
    owner, user, account = setup(monkeypatch, tmp_path)
    scope = {"area":area}
    if area == "contacts":
        identity = str(uuid4())
        assert owner.post('/api/inbox/contacts', json={"id":identity,"name":"Selected contact","email":"contact@example.invalid"}).status_code == 200
        sql = 'DELETE FROM inbox_contacts WHERE id=%s'
    elif area == "accounts":
        identity = account['id']
        sql = 'UPDATE mail_accounts SET revoked=true WHERE id=%s'
    elif area == "drafts":
        identity = str(uuid4())
        assert owner.post('/api/inbox/drafts', json={"id":identity,"account_id":account['id'],"recipients":[],"subject":"Original","body":"Draft content"}).status_code == 200
        sql = 'DELETE FROM mail_drafts WHERE id=%s'
    elif area == "mail":
        identity = native_mail(imap_server, owner, account)['reference_id']
        sql = 'DELETE FROM inbox_message_states WHERE id=%s'
    else:
        from test_calendar_sharing import event_body
        cal = owner.post('/api/calendar/local', json={"id":str(uuid4()),"title":"Selected calendar"}).json()
        event = event_body()
        response = owner.post('/api/calendar/local/'+cal['id']+'/events', json=event)
        assert response.status_code == 200, response.text
        identity = event['id']
        scope['calendar'] = cal['id']
        sql = 'DELETE FROM inbox_calendar_events WHERE id=%s'
    response = owner.post('/api/inbox/chat', json={**scope,"resource":identity,"operation_id":str(uuid4()),"prompt":"Explain selected content"})
    assert response.status_code == 200, response.text
    task = response.json()['id']
    with connection() as db:
        db.execute(sql,(identity,))
    denied = rust_server.post('/api/tasks/'+task+'/cancel', headers=auth(owner))
    assert denied.status_code == 404, denied.text
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(task,)).fetchone()['state'] == 'queued'
    # Historical results remain readable/dismissible; they do not grant renewed execution.
    assert rust_server.get('/api/tasks/'+task, headers=auth(owner)).status_code == 200
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Saved result' WHERE id=%s",(task,))
    assert rust_server.post('/api/tasks/'+task+'/dismiss', headers=auth(owner)).status_code == 200


@pytest.mark.parametrize("area", ["contacts", "accounts", "preferences", "mail", "tasks", "rules", "calendar"])
def test_native_inbox_view_without_selected_object_can_be_cancelled(rust_server, area):
    from test_auth import account
    owner, _ = account()
    response = owner.post('/api/inbox/chat', json={"area":area,"operation_id":str(uuid4()),"prompt":"Explain current view"})
    assert response.status_code == 200, response.text
    result = rust_server.post('/api/tasks/'+response.json()['id']+'/cancel', headers=auth(owner))
    assert result.status_code == 200, result.text


@pytest.mark.parametrize("removed",[False,True])
def test_native_inbox_external_event_uses_current_provider(calendar_account,rust_server,removed):
    owner,_,account,peer=calendar_account
    owner.post('/api/calendar/accounts/'+account['id']+'/sync',json={}).raise_for_status()
    calendar=owner.get('/api/calendar/overview').json()[0]['id']
    page=owner.get('/api/calendar/view/'+calendar+'/events',params={'start':'2026-10-01','end':'2026-11-01'})
    page.raise_for_status()
    event=page.json()['items'][0]
    response=owner.post('/api/inbox/chat',json={'area':'calendar','resource':event['id'],'calendar':calendar,'operation_id':str(uuid4()),'prompt':'Explain this event'})
    response.raise_for_status()
    before=len(peer['data']['requests'])
    if removed:
        peer['data']['ics']='BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n'
    result=rust_server.post('/api/tasks/'+response.json()['id']+'/cancel',headers=auth(owner))
    assert result.status_code==(404 if removed else 200),result.text
    assert len(peer['data']['requests'])>before
    assert not peer['writes']


def test_native_inbox_cancelled_local_occurrence_is_not_current(rust_server):
    from test_calendar_series import series,change
    owner,user,path,event=series()
    occurrence='2026-11-03T08:00:00Z'
    response=owner.post('/api/inbox/chat',json={'area':'calendar','resource':event['id'],'calendar':path.split('/')[-2],'occurrence':occurrence,'operation_id':str(uuid4()),'prompt':'Explain selected occurrence'})
    response.raise_for_status()
    result=owner.patch(path+'/'+event['id']+'/occurrence',json={**change(event,{}),'occurrence':occurrence,'action':'cancel','event':None})
    result.raise_for_status()
    denied=rust_server.post('/api/tasks/'+response.json()['id']+'/cancel',headers=auth(owner))
    assert denied.status_code==404,denied.text


@pytest.mark.parametrize('removed',[False,True])
def test_native_inbox_rule_reference_keeps_its_source_kind(rust_server,monkeypatch,tmp_path,removed):
    from test_inbox_rule_flows import mailbox
    from test_code_block_v3 import plan,node
    owner,_,_,_,source=mailbox(monkeypatch,tmp_path)
    entry=owner.post('/api/inbox/rules',json={'id':str(uuid4()),'name':'Selected rule','plan':plan(source,node('notify'))})
    entry.raise_for_status()
    response=owner.post('/api/inbox/chat',json={'area':'rules','resource':entry.json()['id'],'operation_id':str(uuid4()),'prompt':'Explain this rule'})
    response.raise_for_status()
    if removed:
        with connection() as db:
            db.execute('DELETE FROM code_library WHERE id=%s',(entry.json()['id'],))
    result=rust_server.post('/api/tasks/'+response.json()['id']+'/cancel',headers=auth(owner))
    assert result.status_code==(404 if removed else 200),result.text

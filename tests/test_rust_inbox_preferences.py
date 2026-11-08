"""Native Inbox preferences preserve full settings without enabling background work implicitly."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from test_auth import account
from test_desktop_inbox import connect
from test_inbox import setup
from test_rust_api import auth, rust_server as rust_server


def test_native_preferences_defaults_and_complete_payload(request,monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    native=request.getfixturevalue('rust_server')
    path='/api/inbox/preferences'
    original=owner.get(path).json()
    assert native.get(path,headers=auth(owner)).json()==original
    event,calendar=str(uuid4()),str(uuid4())
    payload={**original,'load_images':True,'notify_mail':True,'mail_notice_mode':'relevant',
        'timezone':'Europe/Zurich','poll_minutes':15,'quiet_enabled':False,'default_account':cfg['id'],
        'saved_searches':[dict(name='Offene Angebote',account_id=cfg['id'],filters=dict(query='Angebot',after_date='2026-10-01',status='unread'))],
        'recipient_groups':[dict(name='Team',emails=['one@example.test','two@example.test'])],
        'templates':[dict(name='Rückfrage',body='Hallo 👋\nBitte sende mir die Unterlagen.')],
        'calendar':dict(view='week',visible=[calendar],colors={calendar:'blue'},event_styles={event:dict(color='mint',labels=[' Privat ','privat','Planung'])})}
    saved=native.put(path,headers=auth(owner),json=payload)
    assert saved.status_code==200,saved.text
    value=saved.json()
    assert value==owner.get(path).json()==native.get(path,headers=auth(owner)).json()
    assert value['revision']==1 and value['auto_analyze'] is False
    assert value['calendar']['event_styles'][event]['labels']==['Privat','Planung']
    assert value['saved_searches'][0]['filters']['status']=='unread'
    assert native.put(path,headers=auth(owner),json=payload).status_code==409
    changed=owner.put(path,json={**value,'notify_followup':True})
    assert changed.status_code==200,changed.text
    assert native.get(path,headers=auth(owner)).json()==changed.json()
    _,desktop=connect(owner,user,['inbox'])
    assert native.get(path,headers=auth(desktop)).json()==changed.json()
    foreign,_=account()
    assert native.get(path,headers=auth(foreign)).json()==original


@pytest.mark.parametrize('changes',[
    {'quiet_start':'25:00'}, {'timezone':'Missing/Zone'}, {'poll_minutes':1}, {'revision':-1},
    {'recipient_groups':[dict(name='Team',emails=['one@example.test','ONE@example.test'])]},
    {'templates':[dict(name=' ',body='Body')]},
    {'calendar':{'colors':{str(uuid4()):'red'}}}, {'unknown':True},
])
def test_native_preferences_reject_invalid_values(rust_server,changes):
    owner,_=account()
    baseline=owner.get('/api/inbox/preferences').json()
    body={**baseline,**changes}
    assert rust_server.put('/api/inbox/preferences',headers=auth(owner),json=body).status_code==422
    assert owner.get('/api/inbox/preferences').json()==baseline


def test_native_saved_searches_check_names_cursors_and_account(request,monkeypatch,tmp_path):
    owner,_,cfg=setup(monkeypatch,tmp_path)
    native=request.getfixturevalue('rust_server')
    baseline=owner.get('/api/inbox/preferences').json()
    search=dict(name='Finanzen',account_id=cfg['id'],filters={})
    for searches in ([search,{**search,'name':' finanzen '}],
                     [{**search,'filters':{'cursor':'opaque'}}],
                     [{**search,'filters':{'status':None}}]):
        assert native.put('/api/inbox/preferences',headers=auth(owner),json={**baseline,'saved_searches':searches}).status_code==422
    for body in ({**baseline,'default_account':str(uuid4())},
                 {**baseline,'saved_searches':[{**search,'account_id':str(uuid4())}]}):
        assert native.put('/api/inbox/preferences',headers=auth(owner),json=body).status_code==404
    assert owner.get('/api/inbox/preferences').json()==baseline


def test_native_preferences_serialize_concurrent_edits_and_require_csrf(rust_server):
    owner,_=account()
    baseline=owner.get('/api/inbox/preferences').json()
    body={**baseline,'load_images':True}
    assert rust_server.put('/api/inbox/preferences',headers={**auth(owner),'X-Lumen-CSRF':'wrong'},json=body).status_code==403
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies=list(pool.map(lambda _:rust_server.put('/api/inbox/preferences',headers=auth(owner),json=body),range(2)))
    assert sorted(r.status_code for r in replies)==[200,409]
    assert owner.get('/api/inbox/preferences').json()['revision']==1

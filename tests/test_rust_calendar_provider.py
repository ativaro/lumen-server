"""Native calendar tokens and provider reads against an isolated, verified TLS peer."""
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
import pytest
from server import calendar_provider_api as original
from server.db import connection
from test_auth import account
from test_inbox_oauth import provider as provider,finish_callback
from test_calendar_oauth import begin_calendar
from test_calendar import dav_server as dav_server
from test_rust_access import rust_test_database_url


@pytest.mark.parametrize('name',['google','microsoft'])
def test_native_calendar_provider_contract(provider,dav_server,monkeypatch,tmp_path,name):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'key'))
    owner,user=account();other,_=account()
    flow,browser,params=begin_calendar(owner,provider,name)
    finish_callback(browser,params,name)
    result=owner.post('/api/inbox/oauth/flows/'+flow['id']+'/confirm',json={'title':'Calendar test','store_credentials':True})
    result.raise_for_status();identity=result.json()['id']
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM calendar_accounts WHERE id=%s',(identity,)).fetchone()
        from server.inbox_oauth import decrypt
        initial=decrypt(db.execute('SELECT config_cipher FROM calendar_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher'])
    assert initial['access_token']=='synthetic-access'
    event=({'id':'event-id','etag':'"one"','summary':'Café','iCalUID':'ical','start':{'dateTime':'2026-11-02T09:00:00+01:00'},'end':{'dateTime':'2026-11-02T10:00:00+01:00'},'description':'Complete description','location':'Room'} if name=='google' else
           {'id':'event-id','@odata.etag':'W/"one"','subject':'Café','iCalUId':'ical','start':{'dateTime':'2026-11-02T09:00:00','timeZone':'UTC'},'end':{'dateTime':'2026-11-02T10:00:00','timeZone':'UTC'},'body':{'contentType':'html','content':'<p>Complete <b>description</b></p>'},'location':{'displayName':'Room'},'type':'singleInstance'})
    all_day={**event,'start':{'date':'2026-11-02'} if name=='google' else {'dateTime':'2026-11-02T00:00:00','timeZone':'UTC'},'end':{'date':'2026-11-03'} if name=='google' else {'dateTime':'2026-11-03T00:00:00','timeZone':'UTC'},'isAllDay':True}
    listed=[{'id':'private','summary':'Personal','accessRole':'owner'}] if name=='google' else [{'id':'private','name':'Personal','canEdit':True}]
    prefix='/calendar/v3' if name=='google' else '/v1.0'
    origin='https://{host}:{port}'.format(**dav_server['target'])
    cases=[{'raw':raw,'expected':original.fields({'provider':name},raw)} for raw in [event,all_day]]
    bad={**event,'start':{'dateTime':'2026-11-02T09:00:00','timeZone':'Europe/Zurich'}}
    data=dav_server['data']
    def handler(path,headers):
        assert headers['Authorization']=='Bearer synthetic-access'
        assert headers['Prefer']=='outlook.timezone="UTC"'
        parsed=urlsplit(path);query=parse_qs(parsed.query)
        if 'fault' in query:
            fault=query['fault'][0]
            if fault=='redirect':return 302,{'Location':'https://outside.example.test/'},b''
            if fault=='auth':return 401,{},b'{}'
            if fault=='malformed':return 200,{},b'{'
            if fault=='oversized':return 200,{},b'x'*(4*1024*1024+1)
            key='items' if name=='google' else 'value'
            if fault=='loop':return 200,{},json.dumps({key:[],'nextPageToken' if name=='google' else '@odata.nextLink':'repeat' if name=='google' else origin+path}).encode()
            return 200,{},json.dumps({key:[],'nextPageToken' if name=='google' else '@odata.nextLink':[] if name=='google' else 'https://outside.example.test/fault'}).encode()
        calendars=parsed.path.endswith(('/calendarList','/calendars'))
        page=2 if ('pageToken' in query or '$skiptoken' in query) else 1
        value=listed if calendars else [event] if page==2 else []
        body={'items' if name=='google' else 'value':value}
        if not calendars and page==1:
            if name=='google':body['nextPageToken']='next+/=&'
            else:body['@odata.nextLink']=origin+parsed.path+'?$skiptoken=next'
        return 200,{'Content-Type':'application/json'},json.dumps(body).encode()
    data['get_handler']=handler
    fixture=tmp_path/'calendar-provider.json';fixture.touch(mode=0o600)
    url=rust_test_database_url()
    fixture.write_text(json.dumps({'url':url,'cookie':'lumen_session='+owner.cookies.get('lumen_session'),'other_cookie':'lumen_session='+other.cookies.get('lumen_session'),'account':identity,'provider':name,'base':origin+prefix,'fields':cases,'bad':bad,'collections':[{'path':'private','name':'Personal','writable':True}],'events':[cases[0]['expected']]}))
    try:
        command=['cargo','test','--locked','--manifest-path','rust/Cargo.toml','--lib','calendar_provider_contract','--','--ignored','--test-threads=1']
        ran=subprocess.run(command,env={**os.environ,'CARGO_INCREMENTAL':'0','LUMEN_RUST_TEST_FIXTURE':str(fixture)},cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,timeout=180)
        output=ran.stdout+ran.stderr
        for secret in (url,owner.cookies.get('lumen_session'),other.cookies.get('lumen_session'),'synthetic-access','synthetic-refresh','synthetic-client-secret'):
            assert secret not in output
        assert ran.returncode==0,output
        assert '1 passed' in output and '0 ignored' in output
        assert any('pageToken=next%2B%2F%3D%26' in r[1] or '%24skiptoken=next' in r[1] or '$skiptoken=next' in r[1] for r in data['requests'])
        with connection(user['id']) as db:
            saved=decrypt(db.execute('SELECT config_cipher FROM calendar_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher'])
            assert saved['access_token']=='calendar-refreshed' and saved['refresh_token']=='calendar-rotated'
            assert db.execute('SELECT count(*) n FROM inbox_oauth_tokens').fetchone()['n']==0
        assert str(row['id'])==identity
    finally:
        fixture.unlink(missing_ok=True)

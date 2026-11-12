"""Browser control requires the current owner/context and never accepts model identity.

The native owner reaches a synthetic private runtime; no real browser or external site is used.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from fastapi import HTTPException
from test_auth import account
from test_native_tools import running, rpc
from server import browsers, native_tools
from server.db import connection


class Runtime(ThreadingHTTPServer):
    """Records every private runtime request; `answer(method, path, body)` returns (status, value)."""
    def browser_calls(self):
        return [row for row in self.calls if row[1].startswith('/browsers/')]


@pytest.fixture
def fake_runtime(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            assert self.headers['Authorization'] == 'Bearer ' + 'r' * 40
            raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            body = json.loads(raw) if raw else None
            self.server.calls.append((self.command, self.path, body))
            status, value = self.server.answer(self.command, self.path, body)
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = do_PATCH = do_DELETE = respond
        def log_message(self, *args):
            pass
    server = Runtime(('127.0.0.1', 0), Handler)
    server.calls = []
    server.answer = lambda method, path, body: (200, {'items': [], 'providers': []} if method == 'GET' else {})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_URL', 'http://127.0.0.1:' + str(server.server_port))
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN', 'r' * 40)
    yield server
    server.shutdown()
    server.server_close()


def conversation(client):
    response=client.post('/api/tasks',json={'prompt':'Browser test','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    return response.json()['id']


def test_browser_session_routes_owner_csrf_and_manual_lane(isolated_database,fake_runtime):
    client,user=account();other,_=account();root=conversation(client);session=str(uuid4())
    base='/api/browsers/conversation/'+root
    listing=client.get(base)
    assert listing.status_code==200,listing.text
    assert listing.json()['setup_url']=='/?app=settings&section=code-build'
    assert other.get(base).status_code==404
    response=client.post(base+'/'+session+'/call',json={'id':str(uuid4()),'name':'browser_type','arguments':{'text':'synthetic'}})
    assert response.status_code==200,response.text
    method,path,body=fake_runtime.browser_calls()[-1]
    assert method=='POST' and path.endswith('/'+session+'/call') and body['human'] is True
    assert str(user['id']) in path and root not in path
    before=len(fake_runtime.calls)
    assert client.post(base+'/'+session+'/call',json={'id':str(uuid4()),'name':'browser_type','human':False}).status_code==422
    assert client.get('/api/browsers/unknown/'+root).status_code==422
    assert client.patch(base+'/'+session,json={'revision':1.0,'paused':True}).status_code==422
    assert client.post(base,json={'id':session,'target':'Not-A-Host'}).status_code==422
    client.headers.pop('X-Lumen-CSRF')
    assert client.post(base,json={'id':session,'target':'builder'}).status_code==403
    assert len(fake_runtime.calls)==before


def test_runtime_detail_view_and_outage_are_reported(isolated_database,fake_runtime):
    client,user=account();root=conversation(client);session=str(uuid4())
    base='/api/browsers/conversation/'+root
    def answer(method,path,body):
        if path.endswith('/call'):
            if body['params']['name']=='browser_tabs':return 200,{'content':[{'type':'text','text':'tab'}]}
            return 200,{'content':[{'type':'text','text':'x'},{'type':'image','mimeType':'image/jpeg','data':'YWJj'}]}
        if method=='PATCH':return 409,{'detail':'Diese Sitzung wurde übernommen.'}
        return 200,{}
    fake_runtime.answer=answer
    view=client.get(base+'/'+session+'/view')
    assert view.status_code==200,view.text
    assert view.json()=={'tabs':{'content':[{'type':'text','text':'tab'}]},'image':{'type':'image','mimeType':'image/jpeg','data':'YWJj'}}
    changed=client.patch(base+'/'+session,json={'revision':1,'paused':True})
    assert changed.status_code==409 and changed.json()['detail']=='Diese Sitzung wurde übernommen.'
    assert fake_runtime.browser_calls()[-1][2]=={'revision':1,'paused':True}
    fake_runtime.shutdown();fake_runtime.server_close()
    outage=client.get(base)
    assert outage.status_code==503 and outage.json()['detail']=='Der Browserdienst ist nicht erreichbar. Laufende Aktionen nicht ungeprüft wiederholen.'


def test_revoked_context_closes_just_started_browser(isolated_database,fake_runtime):
    client,user=account();root=conversation(client)
    def answer(method,path,body):
        if method=='POST' and path.startswith('/browsers/'):
            with connection() as db:db.execute('UPDATE tasks SET dismissed=true WHERE id=%s',(root,))
        return 200,{}
    fake_runtime.answer=answer
    response=client.post('/api/browsers/conversation/'+root,json={'id':str(uuid4()),'target':'builder'})
    assert response.status_code==404
    assert [row[0] for row in fake_runtime.browser_calls()]==['POST','DELETE']
    # Closing carries no content and stays possible after the context was archived.
    assert client.delete('/api/browsers/conversation/'+root+'/'+str(uuid4())).status_code==200


def test_desktop_grant_change_during_call_is_reported(isolated_database,fake_runtime):
    client,user=account();root=conversation(client)
    target=client.post('/api/devices',json={'name':'Desktop B','capabilities':['desktop','browser']}).json()
    def answer(method,path,body):
        if path.startswith('/browsers/'):
            with connection() as db:db.execute("UPDATE devices SET capabilities=ARRAY['desktop'] WHERE id=%s",(target['id'],))
        return 200,{'items':[],'providers':[]}
    fake_runtime.answer=answer
    response=client.get('/api/browsers/conversation/'+root)
    assert response.status_code==409 and 'Desktop-Freigabe' in response.json()['detail']
    syncs=[body['grants'] for method,path,body in fake_runtime.calls if path=='/browser-desktops/'+str(user['id'])]
    assert list(syncs[0])==[target['id']] and len(syncs[0][target['id']])==64 and syncs[-1]=={}


def test_model_uses_current_context_and_actions_can_repeat_intentionally(isolated_database,fake_runtime):
    client,user=account();task=running(client,user);session=str(uuid4())
    fake_runtime.answer=lambda method,path,body:(200,{'content':[{'type':'text','text':'done'}]})
    with native_tools.binding(task,lambda:None) as native:
        for identity in range(2,16):
            result=rpc(native,'tools/call',{'name':'lumen_browser_call','arguments':{'session_id':session,'name':'browser_press_key','arguments':{'key':'ArrowDown'}}},identity).json()['result']
            assert not result.get('isError'),result
    calls=fake_runtime.browser_calls()
    assert len(calls)==14
    assert len({row[1] for row in calls})==1
    assert len({row[2]['call_id'] for row in calls})==14
    assert all(not row[2].get('human') for row in calls)


def test_model_cannot_use_background_or_plan_browser():
    from server.code_native_tools import scope
    with pytest.raises(HTTPException):browsers.task_scope({'routine_id':uuid4()})
    with pytest.raises(HTTPException):scope({'_code_project':True,'_code_mode':'plan'},'lumen_browser_call')
    scope({'_code_project':True,'_code_mode':'build'},'lumen_browser_call')


def test_internal_tool_route_requires_its_signed_ticket(isolated_database,fake_runtime,rust_server):
    from server.service_access import service_cipher
    client,user=account();root=conversation(client);stranger,_=account()
    def ticket(**changes):
        value=dict(purpose='browser-tool',actor=str(user['id']),kind='conversation',identity=root,method='GET',suffix='')
        return 'Bearer '+service_cipher().encrypt(json.dumps({**value,**changes}).encode()).decode()
    url='/api/internal/browser-tool'
    assert rust_server.post(url).status_code==403
    for changes in (dict(purpose='code-tool'),dict(method='PATCH'),dict(suffix='/../x'),dict(kind='unknown')):
        assert rust_server.post(url,headers={'Authorization':ticket(**changes)}).status_code==403,changes
    assert rust_server.post(url,headers={'Authorization':ticket(identity=conversation(stranger))}).status_code==404
    assert not fake_runtime.browser_calls()
    listing=rust_server.post(url,headers={'Authorization':ticket()})
    assert listing.status_code==200,listing.text
    assert listing.json()['setup_url']=='/?app=settings&section=code-build'


def test_browser_images_are_mcp_image_parts_not_base64_text():
    result=native_tools.source_content('lumen_browser_call',{'content':[{'type':'image','mimeType':'image/png','data':'YWJj'},{'type':'text','text':'Viewed'}],'panel_url':'/browser'})
    assert [part.type for part in result]==['text','image','text']
    assert 'YWJj' not in result[0].text and result[1].data=='YWJj'


def test_native_browser_route_requires_current_services_grant(isolated_database,fake_runtime):
    from test_mobile_scopes import paired_mobile
    owner,user,native,identity=paired_mobile();root=conversation(owner)
    permission='/api/devices/'+identity+'/permissions'
    assert owner.put(permission,json={'capabilities':['tasks']}).status_code==200
    path='/api/browsers/conversation/'+root
    assert native.get(path).status_code==403
    assert owner.put(permission,json={'capabilities':['tasks','services']}).status_code==200
    assert native.get(path).status_code==200
    assert native.get('/api/browsers/code/'+str(uuid4())).status_code==403
    assert owner.put(permission,json={'capabilities':['tasks']}).status_code==200
    assert native.get(path).status_code==403


def test_desktop_app_sessions_only_open_code_browsers(isolated_database,fake_runtime):
    from test_desktop_app_session import connect
    owner,user,device,native,app,body,result=connect()
    root=conversation(owner)
    denied=app.get('/api/browsers/conversation/'+root)
    assert denied.status_code==403 and denied.json()['detail']=='Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.'
    assert not fake_runtime.browser_calls()


def test_large_browser_inventory_is_not_cut_into_invalid_json(isolated_database,fake_runtime):
    client,user=account();task=running(client,user)
    inventory={'tools':[{'name':'tool-'+str(i),'description':'x'*1000,'inputSchema':{'type':'object'}} for i in range(31)]}
    fake_runtime.answer=lambda method,path,body:(200,inventory)
    with native_tools.binding(task,lambda:None) as native:
        result=rpc(native,'tools/call',{'name':'lumen_browser_tools','arguments':{'session_id':str(uuid4())}},3).json()['result']
    assert len(json.loads(result['content'][0]['text'])['tools'])==31


def test_code_task_uses_its_durable_grant_not_a_cookie_session(isolated_database,fake_runtime,monkeypatch):
    from test_code_followups import prepared
    # The project folder is created by the native runtime route against this synthetic runtime.
    answer=fake_runtime.answer
    fake_runtime.answer=lambda method,path,body:(200,{'head':'a'*40}) if path.endswith('/create') else answer(method,path,body)
    client,user,entry,base=prepared(monkeypatch)
    response=client.post(base+'/turns',json={'entry_revision':1,'prompt':'Browser test','mode':'build','session_id':'ses_test','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    with connection() as db:
        task=db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",(response.json()['id'],)).fetchone()
    principal,kind,identity=browsers.task_scope(task)
    assert kind=='code' and str(identity)==entry['id'] and str(principal['id'])==str(user['id'])
    assert 'csrf' not in principal
    assert browsers.model(task,'list')['items']==[]
    with connection() as db:db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s",(task['id'],))
    with pytest.raises(HTTPException):browsers.task_scope(task)


def test_code_browsers_need_the_callers_own_active_project(isolated_database,fake_runtime):
    client,user=account();stranger,_=account()
    entry=client.post('/api/code-library',json={'kind':'code','title':'Browser code'}).json()
    base='/api/browsers/code/'+entry['id']
    assert client.get(base).status_code==200
    assert str(user['id']) in fake_runtime.browser_calls()[-1][1] and entry['id'] not in fake_runtime.browser_calls()[-1][1]
    assert stranger.get(base).status_code==404
    with connection() as db:db.execute('UPDATE code_library SET archived=true WHERE id=%s',(entry['id'],))
    archived=client.get(base)
    assert archived.status_code==409 and archived.json()['detail']=='Das Code-Projekt ist nicht zur Bearbeitung verfügbar.'

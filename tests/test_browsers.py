"""Browser control requires the current owner/context and never accepts model identity."""
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from test_native_tools import running, rpc
from server import browsers, native_tools
from server.db import connection


def conversation(client):
    response=client.post('/api/tasks',json={'prompt':'Browser test','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    return response.json()['id']


def test_browser_session_routes_owner_csrf_and_manual_lane(isolated_database,monkeypatch):
    client,user=account();other,_=account();root=conversation(client);calls=[];session=str(uuid4())
    def runtime(owner,context,method,suffix='',body=None):
        calls.append((context,method,suffix,body));return {'items':[],'providers':[]}
    monkeypatch.setattr(browsers,'runtime',runtime)
    base='/api/browsers/conversation/'+root
    assert client.get(base).status_code==200
    assert other.get(base).status_code==404
    response=client.post(base+'/'+session+'/call',json={'id':str(uuid4()),'name':'browser_type','arguments':{'text':'synthetic'}})
    assert response.status_code==200 and calls[-1][3]['human'] is True
    before=len(calls)
    assert client.post(base+'/'+session+'/call',json={'id':str(uuid4()),'name':'browser_type','human':False}).status_code==422
    assert client.get('/api/browsers/unknown/'+root).status_code==422
    client.headers.pop('X-Lumen-CSRF')
    assert client.post(base,json={'id':session,'target':'builder'}).status_code==403
    assert len(calls)==before


def test_revoked_context_closes_just_started_browser(isolated_database,monkeypatch):
    client,user=account();root=conversation(client);calls=[]
    def runtime(user,context,method,suffix='',body=None):
        calls.append(method)
        if method=='POST':
            with connection() as db:db.execute('UPDATE tasks SET dismissed=true WHERE id=%s',(root,))
        return {}
    monkeypatch.setattr(browsers,'runtime',runtime)
    response=client.post('/api/browsers/conversation/'+root,json={'id':str(uuid4()),'target':'builder'})
    assert response.status_code==404 and calls==['POST','DELETE']


def test_model_uses_current_context_and_actions_can_repeat_intentionally(isolated_database,monkeypatch):
    client,user=account();task=running(client,user);session=str(uuid4());calls=[]
    def runtime(user,context,method,suffix='',body=None):
        calls.append((context,method,suffix,body));return {'content':[{'type':'text','text':'done'}]}
    monkeypatch.setattr(browsers,'runtime',runtime)
    with native_tools.binding(task,lambda:None) as native:
        for identity in range(2,16):
            result=rpc(native,'tools/call',{'name':'lumen_browser_call','arguments':{'session_id':session,'name':'browser_press_key','arguments':{'key':'ArrowDown'}}},identity).json()['result']
            assert not result.get('isError'),result
    assert len(calls)==14
    assert len({row[0] for row in calls})==1
    assert len({row[3]['call_id'] for row in calls})==14
    assert all(not row[3].get('human') for row in calls)


def test_model_cannot_use_background_or_plan_browser():
    from server.code_native_tools import scope
    with pytest.raises(HTTPException):browsers.task_scope({'routine_id':uuid4()})
    with pytest.raises(HTTPException):scope({'_code_project':True,'_code_mode':'plan'},'lumen_browser_call')
    scope({'_code_project':True,'_code_mode':'build'},'lumen_browser_call')


def test_browser_images_are_mcp_image_parts_not_base64_text():
    result=native_tools.source_content('lumen_browser_call',{'content':[{'type':'image','mimeType':'image/png','data':'YWJj'},{'type':'text','text':'Viewed'}],'panel_url':'/browser'})
    assert [part.type for part in result]==['text','image','text']
    assert 'YWJj' not in result[0].text and result[1].data=='YWJj'


def test_native_browser_route_requires_current_services_grant(isolated_database,monkeypatch):
    from test_mobile_scopes import paired_mobile
    owner,user,native,identity=paired_mobile();root=conversation(owner)
    permission='/api/devices/'+identity+'/permissions'
    assert owner.put(permission,json={'capabilities':['tasks']}).status_code==200
    monkeypatch.setattr(browsers,'runtime',lambda *args: {'items':[],'providers':[]})
    path='/api/browsers/conversation/'+root
    assert native.get(path).status_code==403
    assert owner.put(permission,json={'capabilities':['tasks','services']}).status_code==200
    assert native.get(path).status_code==200
    assert owner.put(permission,json={'capabilities':['tasks']}).status_code==200
    assert native.get(path).status_code==403


def test_large_browser_inventory_is_not_cut_into_invalid_json(isolated_database,monkeypatch):
    client,user=account();task=running(client,user)
    inventory={'tools':[{'name':'tool-'+str(i),'description':'x'*1000,'inputSchema':{'type':'object'}} for i in range(31)]}
    monkeypatch.setattr(browsers,'runtime',lambda *args:inventory)
    with native_tools.binding(task,lambda:None) as native:
        result=rpc(native,'tools/call',{'name':'lumen_browser_tools','arguments':{'session_id':str(uuid4())}},3).json()['result']
    import json
    assert len(json.loads(result['content'][0]['text'])['tools'])==31


def test_code_task_uses_its_durable_grant_not_a_cookie_session(isolated_database,monkeypatch):
    from test_code_followups import prepared
    client,user,entry,base=prepared(monkeypatch)
    response=client.post(base+'/turns',json={'entry_revision':1,'prompt':'Browser test','mode':'build','session_id':'ses_test','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    with connection() as db:
        task=db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",(response.json()['id'],)).fetchone()
    principal,kind,identity,context=browsers.task_scope(task)
    assert kind=='code' and str(identity)==entry['id'] and str(principal['id'])==str(user['id'])
    assert 'csrf' not in principal
    monkeypatch.setattr(browsers,'runtime',lambda *a,**kw:{'items':[],'providers':[]})
    assert browsers.model(task,'list')['items']==[]
    with connection() as db:db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s",(task['id'],))
    with pytest.raises(HTTPException):browsers.task_scope(task)

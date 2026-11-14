"""A paired desktop offers its disposable local browser only while its browser grant is current."""
from uuid import uuid4
from fastapi.testclient import TestClient
from test_auth import account
from test_browsers import fake_runtime as fake_runtime
from gateway_app import app
from server.db import connection


def test_browser_access_uses_paired_desktop_and_revocation(isolated_database,fake_runtime):
    owner,user=account();other,other_user=account()
    target=owner.post('/api/devices',json={'name':'Desktop A','capabilities':['desktop']}).json()
    native=TestClient(app,headers={'Authorization':'Bearer '+target['token']})
    payload={'instance':str(uuid4())}
    assert native.post('/bridge/browser/poll',json=payload).status_code==403
    assert native.post('/bridge/browser/access',json={'enabled':True}).status_code==200
    assert native.post('/bridge/browser/poll',json=payload).status_code==200
    method,path,body=fake_runtime.calls[-1]
    assert path=='/browser-desktops/'+str(user['id'])+'/'+target['id']+'/poll'
    assert body['title']=='Desktop A' and len(body['grant'])==64 and body['instance']==payload['instance']
    grants=[row[2]['grants'] for row in fake_runtime.calls if row[1]=='/browser-desktops/'+str(user['id'])]
    assert grants[-1]=={target['id']:body['grant']}
    assert target['token'] not in str(fake_runtime.calls)
    assert not any(str(other_user['id']) in row[1] for row in fake_runtime.calls)
    reply={'instance':payload['instance'],'id':str(uuid4()),'result':{'content':[{'type':'text','text':'ok'}]}}
    assert native.post('/bridge/browser/reply',json=reply).status_code==200
    assert fake_runtime.calls[-1][2]==reply
    assert native.post('/bridge/browser/reply',json={**reply,'result':{'data':'x'*(4*1024*1024)}}).status_code==413
    assert native.post('/bridge/browser/poll',json={**payload,'extra':1}).status_code==422
    assert native.post('/bridge/browser/access',json={'enabled':False}).status_code==200
    assert fake_runtime.calls[-1]==('POST','/browser-desktops/'+str(user['id']),{'grants':{}})
    assert native.post('/bridge/browser/poll',json=payload).status_code==403


def test_revocation_during_poll_ends_the_connection(isolated_database,fake_runtime):
    owner,user=account()
    target=owner.post('/api/devices',json={'name':'Desktop C','capabilities':['desktop','browser']}).json()
    native=TestClient(app,headers={'Authorization':'Bearer '+target['token']})
    def answer(method,path,body):
        if path.endswith('/poll'):
            with connection() as db:db.execute('UPDATE devices SET revoked=true WHERE id=%s',(target['id'],))
        return 200,{}
    fake_runtime.answer=answer
    assert native.post('/bridge/browser/poll',json={'instance':str(uuid4())}).status_code==403


def test_mobile_cannot_register_as_browser_host(isolated_database,fake_runtime):
    owner,user=account()
    target=owner.post('/api/devices',json={'name':'Fake mobile','capabilities':['desktop','browser']}).json()
    with connection() as db:db.execute("UPDATE devices SET kind='mobile' WHERE id=%s",(target['id'],))
    native=TestClient(app,headers={'Authorization':'Bearer '+target['token']})
    assert native.post('/bridge/browser/access',json={'enabled':True}).status_code==403
    assert native.post('/bridge/browser/poll',json={'instance':str(uuid4())}).status_code==403
    assert not fake_runtime.calls

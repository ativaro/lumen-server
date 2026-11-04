from contextlib import contextmanager
from uuid import uuid4
from fastapi.testclient import TestClient
from test_auth import account
from server.app import app
from server.db import connection
from server import desktop_browser


def test_browser_access_uses_paired_desktop_and_revocation(isolated_database,monkeypatch):
    owner,user=account();other,other_user=account();calls=[]
    target=owner.post('/api/devices',json={'name':'Desktop A','capabilities':['desktop']}).json()
    native=TestClient(app,headers={'Authorization':'Bearer '+target['token']})
    class Response:
        is_success=True
        def raise_for_status(self):pass
        def json(self):return None
    class Runtime:
        def post(self,path,**kwargs):calls.append((path,kwargs['json']));return Response()
    @contextmanager
    def runtime():yield Runtime()
    monkeypatch.setattr(desktop_browser,'client',runtime)
    payload={'instance':str(uuid4())}
    assert native.post('/bridge/browser/poll',json=payload).status_code==403
    assert native.post('/bridge/browser/access',json={'enabled':True}).status_code==200
    assert native.post('/bridge/browser/poll',json=payload).status_code==200
    path,body=calls[-1]
    assert str(user['id']) in path and target['id'] in path
    assert body['title']=='Desktop A' and len(body['grant'])==64
    assert target['token'] not in str(calls)
    assert desktop_browser.grants(other_user['id'])=={}
    assert native.post('/bridge/browser/access',json={'enabled':False}).status_code==200
    assert native.post('/bridge/browser/poll',json=payload).status_code==403
    assert not desktop_browser.grants(user['id'])


def test_mobile_cannot_register_as_browser_host(isolated_database,monkeypatch):
    owner,user=account()
    target=owner.post('/api/devices',json={'name':'Fake mobile','capabilities':['desktop','browser']}).json()
    with connection() as db:db.execute("UPDATE devices SET kind='mobile' WHERE id=%s",(target['id'],))
    native=TestClient(app,headers={'Authorization':'Bearer '+target['token']})
    assert native.post('/bridge/browser/access',json={'enabled':True}).status_code==403
    assert native.post('/bridge/browser/poll',json={'instance':str(uuid4())}).status_code==403

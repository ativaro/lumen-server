"""Real installed Chromium, isolated Desktop profile, API and private runtime HTTP."""
import base64
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from uuid import uuid4
import httpx
import pytest
from fastapi.testclient import TestClient
from http.server import ThreadingHTTPServer
from test_auth import account
from test_browsers import conversation
from server.app import app
from server import browser_runtime, browser_relay, code_runner, desktop_browser, browsers

@pytest.mark.skipif(not os.environ.get('LUMEN_BROWSER_TEST_BASE'),reason='Needs isolated installed browser test runtime')
def test_desktop_browser_full_roundtrip(isolated_database,monkeypatch):
    sys.path.insert(0,str(Path(os.environ['LUMEN_DESKTOP_SOURCE'])))
    import browser_connector as desktop
    monkeypatch.setattr(desktop,'BASE',Path(os.environ['LUMEN_BROWSER_TEST_BASE']))
    monkeypatch.setattr(browser_runtime,'relay',browser_relay.Relay())
    monkeypatch.setattr(browser_runtime.code_ssh,'targets',lambda owner:{})
    manager=browser_runtime.Sessions();manager.watching=True
    private=ThreadingHTTPServer(('127.0.0.1',0),code_runner.Handler)
    private.token='test-browser-private-runtime-token';private.projects=SimpleNamespace(browsers=manager)
    threading.Thread(target=private.serve_forever,daemon=True).start()
    @contextmanager
    def runtime():
        with httpx.Client(base_url='http://127.0.0.1:'+str(private.server_port),headers={'Authorization':'Bearer '+private.token},timeout=70) as http:yield http
    monkeypatch.setattr(desktop_browser,'client',runtime);monkeypatch.setattr(browsers,'client',runtime)
    owner,user=account();root=conversation(owner)
    target=owner.post('/api/devices',json={'name':'Desktop browser test','capabilities':['desktop']}).json()
    native=TestClient(app,headers={'Authorization':'Bearer '+target['token']})
    config={'server':'https://test.invalid','device_id':target['id'],'token':target['token'],'browser_access':True}
    monkeypatch.setattr(desktop.client,'read_config',lambda:config)
    def request(config,path,body=None,**kwargs):
        result=native.post(path,json=body) if body is not None else native.get(path)
        if result.status_code>=400:raise OSError('Connector access ended')
        return result.json()
    monkeypatch.setattr(desktop.client,'request',request)
    assert native.post('/bridge/browser/access',json={'enabled':True}).status_code==200
    connector=desktop.Connector();stopped=threading.Event()
    def loop():
        try:
            while not stopped.is_set():connector.step(config)
        except OSError:pass
        finally:connector.close()
    worker=threading.Thread(target=loop,daemon=True);worker.start()
    base='/api/browsers/conversation/'+root
    end=time.monotonic()+10
    while True:
        response=owner.get(base)
        assert response.status_code==200,response.text
        available=response.json()
        if available['providers']:break
        assert time.monotonic()<end;time.sleep(.02)
    provider=available['providers'][0]
    assert provider['id']=='desktop-'+target['id'].replace('-','')
    identity=str(uuid4())
    start=owner.post(base,json={'id':identity,'target':provider['id']})
    assert start.status_code==200,start.text
    context=start.json()['context']
    result=manager.call(str(user['id']),identity,context,'tools/call',{'name':'browser_navigate','arguments':{'url':'data:text/html,<title>Lumen Desktop</title><button onclick="document.title=\'CLICKED\'">Click</button>'}},call_id=str(uuid4()))
    assert not result.get('isError'),result
    result=manager.call(str(user['id']),identity,context,'tools/call',{'name':'browser_evaluate','arguments':{'function':'() => { document.querySelector("button").click(); return document.title; }'}},call_id=str(uuid4()))
    assert 'CLICKED' in str(result),result
    result=owner.get(base+'/'+identity+'/view')
    assert result.status_code==200,result.text
    assert len(base64.b64decode(result.json()['image']['data']))>1000
    result=owner.patch(base+'/'+identity,json={'revision':1,'paused':True})
    assert result.status_code==200,result.text
    with pytest.raises(ValueError,match='übernommen'):
        manager.call(str(user['id']),identity,context,'tools/call',{'name':'browser_snapshot','arguments':{}})
    assert owner.post(base+'/'+identity+'/call',json={'id':str(uuid4()),'name':'browser_evaluate','arguments':{'function':'() => document.title'}}).status_code==200
    assert native.post('/bridge/browser/access',json={'enabled':False}).status_code==200
    assert owner.get(base).json()['providers']==[]
    with pytest.raises(ValueError):manager.current(str(user['id']),identity,context)
    stopped.set();worker.join(20);assert not worker.is_alive()
    manager.close_all();private.shutdown();private.server_close()

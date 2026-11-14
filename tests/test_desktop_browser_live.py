"""Real installed Chromium, isolated Desktop profile, API and the native project runtime."""
import base64
import os
from pathlib import Path
import sys
import threading
import time
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from test_auth import account
from test_browsers import conversation
from gateway_app import app
from code_runtime_native import runtime

@pytest.mark.skipif(not os.environ.get('LUMEN_BROWSER_TEST_BASE'),reason='Needs isolated installed browser test runtime')
def test_desktop_browser_full_roundtrip(isolated_database,monkeypatch,tmp_path):
    sys.path.insert(0,str(Path(os.environ['LUMEN_DESKTOP_SOURCE'])))
    import browser_connector as desktop
    monkeypatch.setattr(desktop,'BASE',Path(os.environ['LUMEN_BROWSER_TEST_BASE']))
    import socket
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    # The native browser owner reaches this project runtime exactly like the installed one.
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_URL','http://127.0.0.1:'+str(port))
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN','test-browser-private-runtime-token'*2)
    with runtime(tmp_path/'code-projects',port=port,engine=False) as private:
        roundtrip(private.client,desktop,monkeypatch)


def roundtrip(private,desktop,monkeypatch):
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
    result=call(private,str(user['id']),identity,context,{'name':'browser_navigate','arguments':{'url':'data:text/html,<title>Lumen Desktop</title><button onclick="document.title=\'CLICKED\'">Click</button>'}})
    assert not result.get('isError'),result
    result=call(private,str(user['id']),identity,context,{'name':'browser_evaluate','arguments':{'function':'() => { document.querySelector("button").click(); return document.title; }'}})
    assert 'CLICKED' in str(result),result
    result=owner.get(base+'/'+identity+'/view')
    assert result.status_code==200,result.text
    assert len(base64.b64decode(result.json()['image']['data']))>1000
    result=owner.patch(base+'/'+identity,json={'revision':1,'paused':True})
    assert result.status_code==200,result.text
    refused=call(private,str(user['id']),identity,context,{'name':'browser_snapshot','arguments':{}},check=False)
    assert refused.status_code==409 and 'übernommen' in refused.json()['detail']
    assert owner.post(base+'/'+identity+'/call',json={'id':str(uuid4()),'name':'browser_evaluate','arguments':{'function':'() => document.title'}}).status_code==200
    assert native.post('/bridge/browser/access',json={'enabled':False}).status_code==200
    assert owner.get(base).json()['providers']==[]
    assert call(private,str(user['id']),identity,context,{'name':'browser_snapshot','arguments':{}},check=False).status_code==409
    stopped.set();worker.join(20);assert not worker.is_alive()


def call(private,owner,identity,context,params,check=True):
    """A model's browser action, sent to the runtime the way the native task body sends it."""
    response=private.post(f'/browsers/{owner}/{context}/{identity}/call',json={'method':'tools/call','params':params,'call_id':str(uuid4())})
    if not check:return response
    assert response.status_code==200,response.text
    return response.json()

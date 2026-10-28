"""Preview credentials never become account credentials or cross project/session boundaries."""
import json
from http.server import ThreadingHTTPServer
import threading
import time
from uuid import uuid4
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import httpx
import pytest

from server.app import app
from server import code_browser_preview as preview,code_runner
from server.db import connection
from test_auth import account
from test_code_external_execution import ssh_target


@pytest.fixture(autouse=True)
def isolated(isolated_database,monkeypatch):
    monkeypatch.setenv('LUMEN_CODE_PREVIEW_ORIGIN','https://preview.testserver')
    preview.tickets.clear()


def prepare():
    client,user=account()
    entry=client.post('/api/code-library',json=dict(kind='code',title='Synthetic preview')).json()
    response=client.post('/api/code-library/'+entry['id']+'/runtime/preview',json={})
    assert response.status_code==200,response.text
    return client,user,entry,response.json()['url']


def test_preview_uses_one_time_ticket_and_rechecks_session(monkeypatch):
    client,user,entry,url=prepare()
    calls=[];original=httpx.AsyncClient
    async def respond(request):
        calls.append(request)
        return httpx.Response(200,stream=httpx.ByteStream(b'<h1>Private preview</h1>'),headers={'set-cookie':'app=yes; Domain=testserver'})
    monkeypatch.setattr(preview.httpx,'AsyncClient',lambda **kw:original(**{**kw,'transport':httpx.MockTransport(respond)}))
    browser=TestClient(app,base_url='https://'+urlsplit(url).netloc)
    assert browser.get('/').status_code==403
    launched=browser.get(url,follow_redirects=False)
    assert launched.status_code==303 and '__Host-lumen_preview=' in launched.headers['set-cookie']
    assert browser.get(url,follow_redirects=False).status_code==410
    browser.cookies.set('lumen_session','never-forward-this',domain=urlsplit(url).hostname,path='/')
    result=browser.get('/')
    assert result.status_code==200 and 'Private preview' in result.text
    assert 'never-forward-this' not in calls[0].headers.get('cookie','')
    assert '__Host-lumen_preview' not in calls[0].headers.get('cookie','')
    assert 'domain=' not in result.headers['set-cookie'].lower()
    assert 'frame-ancestors' in result.headers['content-security-policy']
    assert browser.get('/@vite/client').status_code==200
    assert calls[-1].url.raw_path.endswith(b'/preview/@vite/client')
    assert browser.post('/api/action',headers={'Origin':'https://testserver'}).status_code==403
    again=client.post('/api/code-library/'+entry['id']+'/runtime/preview',json={}).json()['url']
    another=TestClient(app,base_url='https://'+urlsplit(again).netloc)
    another.cookies.update(browser.cookies)
    assert another.get('/').status_code==403
    now=time.time()
    with monkeypatch.context() as clock:
        clock.setattr(preview.time,'time',lambda:now+1000)
        assert browser.get('/').status_code==403
    client.post('/api/auth/logout').raise_for_status()
    assert browser.get('/').status_code==403


def test_preview_origin_cannot_be_the_account_host(monkeypatch):
    monkeypatch.setenv('LUMEN_CODE_PREVIEW_ORIGIN','https://localhost:19443')
    monkeypatch.setenv('LUMEN_ORIGIN','https://localhost:18443')
    with pytest.raises(Exception):preview.origin()


def test_real_ssh_http_preview_and_static_files(ssh_target):
    repo=ssh_target
    (repo.root/'.ready').write_text('test')
    (repo.working/'index.html').write_text('<h1>Built remotely</h1>')
    projects=code_runner.Projects(repo.root.parents[1])
    server=ThreadingHTTPServer(('127.0.0.1',0),code_runner.Handler)
    server.projects=projects
    server.token='s'*40
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    with httpx.Client(base_url='http://127.0.0.1:'+str(server.server_port),headers={'Authorization':'Bearer '+server.token}) as http:
        base='/projects/'+repo.root.parent.name+'/'+repo.root.name
        assert http.get(base+'/preview/index.html').text=='<h1>Built remotely</h1>'
        job=projects.run(repo,'python3 -m http.server "$PORT" --bind 127.0.0.1')
        try:
            deadline=time.monotonic()+8
            while time.monotonic()<deadline:
                result=http.get(base+'/preview-live/')
                if result.status_code==200:break
                time.sleep(.1)
            assert result.status_code==200,result.text
            assert '<h1>Built remotely</h1>' in result.text
            box=projects.job(repo,job)['process'].box
            assert box['service'].tunnels
        finally:
            projects.stop(projects.job(repo,job)['process'])
            for box in projects.boxes.values():box['service'].terminate()
    server.shutdown();server.server_close();thread.join()

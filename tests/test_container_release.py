import importlib.util
import json
from pathlib import Path
import tarfile
import pytest

spec = importlib.util.spec_from_file_location(
    "container_release", Path(__file__).resolve().parents[1] / "deploy/container_release.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_package_contains_only_fixed_images_launcher_and_public_metadata(tmp_path):
    images = {
        name: "registry.test/lumen/" + name + "@sha256:" + "a" * 64 for name in ("api", "web", "db", "rest", "code_runtime")
    }
    result = m.pack(tmp_path / "out", images, "b" * 40)
    with tarfile.open(result["archive"]) as archive:
        assert set(archive.getnames()) == {
            "lumen-server/" + n
            for n in (
                "compose.yaml",
                "lumen",
                "README.md",
                "LICENSE",
                "THIRD_PARTY_NOTICES.md",
                "release.json",
                "images.env",
            )
        }
        manifest = json.load(archive.extractfile("lumen-server/release.json"))
        assert manifest["images"] == images
        assert archive.getmember("lumen-server/lumen").mode == 0o755
        assert b"--build" not in archive.extractfile("lumen-server/lumen").read()
    with pytest.raises(FileExistsError):
        m.pack(tmp_path / "out", images, "b" * 40)


@pytest.mark.parametrize(
    "value",
    [
        "image:latest",
        "image@sha256:bad",
        "image@sha256:" + "a" * 64 + "\nBAD=x",
        "bad$(id)@sha256:" + "a" * 64,
    ],
)
def test_mutable_or_injected_images_are_rejected_without_output(tmp_path, value):
    images = {name: "registry.test/" + name + "@sha256:" + "a" * 64 for name in ("api", "web", "db", "rest", "code_runtime")}
    images["api"] = value
    with pytest.raises(ValueError):
        m.pack(tmp_path / "out", images, "b" * 40)
    assert not (tmp_path / "out").exists()


def test_native_backend_package_resolves_with_private_shared_scratch(tmp_path,monkeypatch):
    import os
    import subprocess
    from server.container_install import prepare
    monkeypatch.setattr('server.container_install.own',lambda *_:None)
    prepare(tmp_path,origin='https://localhost:18449',bind='127.0.0.1',name='native-package',uid=os.getuid(),gid=os.getgid())
    env={**os.environ,**{'LUMEN_'+kind+'_IMAGE':'registry.test/'+kind.lower()+'@sha256:'+'a'*64 for kind in ('API','WEB','DB','REST','CODE_RUNTIME')}}
    root=Path(__file__).resolve().parents[1]
    raw=subprocess.check_output(['docker','compose','--env-file',str(tmp_path/'.env'),'-f',str(root/'deploy/container/compose.yaml'),'config','--format','json'],env=env,text=True)
    config=json.loads(raw);services=config['services'];native=services['native-backend']
    assert native['image']==services['api']['image']
    assert native['network_mode']=='service:api' and not native.get('ports')
    assert native['read_only'] and native['cap_drop']==['ALL']
    assert native['command']==['/usr/local/bin/lumen-backend','api']
    mounts=[]
    for name in ('native-backend','api','worker'):
        service=services[name]
        assert service['environment']['LUMEN_VAULT_CONNECTOR_URL']=='http://127.0.0.1:8090'
        assert service['environment']['LUMEN_COMPOSE_SCRATCH']=='/compose-scratch'
        mounts.append(next(v for v in service['volumes'] if v['target']=='/compose-scratch')['source'])
    assert len(set(mounts))==1
    volume=config['volumes'][mounts[0]]
    assert volume['driver_opts']['type']=='tmpfs'
    for name in ('worker','web'):
        assert services[name]['depends_on']['native-backend']['condition']=='service_healthy'


@pytest.mark.skipif(not __import__('os').getenv('LUMEN_CADDY_TEST_IMAGE'),reason='Explicit pinned gateway image required')
@pytest.mark.parametrize("group", ["projects", "conversations", "inbox-read", "contacts-tasks", "code-library"])
def test_native_routes_reach_gateway(tmp_path, group):
    import asyncio
    import os
    import re
    import socket
    import subprocess
    import threading
    import time
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from uuid import uuid4
    import httpx
    from scripts.backend_inventory import registered_entries,assign_ownership
    root=Path(__file__).resolve().parents[1]
    entries=assign_ownership(asyncio.run(registered_entries()),json.loads((root/'tasks/backend-ownership.json').read_text()))
    routes=[e['id'].split(':',1) for e in entries if e['kind']=='http' and e['group']==group]
    if group=='inbox-read':
        # inbox-calendar: every retired Python Inbox/Calendar handler goes native. The Inbox chat stays on Python;
        # the gateway already sends OAuth natively, its Python router only remains as the fake-provider test seam.
        assert all(path.startswith(('/api/inbox/chat','/api/inbox/oauth/')) for _,path in routes),routes
        retired={
            'GET':'''/api/calendar/accounts /api/calendar/accounts/{identity}/calendars /api/calendar/accounts/{identity}/events /api/calendar/accounts/{identity}/settings /api/calendar/local /api/calendar/local/{identity}/events /api/calendar/local/{identity}/events/{event_id} /api/calendar/local/{identity}/shares /api/calendar/local/{identity}/trash /api/calendar/overview /api/calendar/proposals /api/calendar/view/{identity}/events /api/calendar/view/{identity}/events/{event_id} /api/inbox/accounts /api/inbox/accounts/{identity}/contacts /api/inbox/accounts/{identity}/folders /api/inbox/accounts/{identity}/messages /api/inbox/accounts/{identity}/messages/{uid} /api/inbox/accounts/{identity}/messages/{uid}/attachments/{part} /api/inbox/accounts/{identity}/search /api/inbox/accounts/{identity}/settings /api/inbox/accounts/{identity}/sync /api/inbox/contacts /api/inbox/contacts/discovered /api/inbox/contacts/{identity:uuid} /api/inbox/destinations /api/inbox/drafts /api/inbox/drafts/{identity} /api/inbox/drafts/{identity}/attachments/{attachment_id} /api/inbox/drive /api/inbox/drive/{file_id}/link /api/inbox/labels /api/inbox/message-actions/{identity} /api/inbox/messages/{identity} /api/inbox/messages/{identity}/analyses /api/inbox/messages/{identity}/compose /api/inbox/messages/{identity}/images/{index} /api/inbox/messages/{identity}/reference /api/inbox/messages/{identity}/thread /api/inbox/oauth/callback/{provider} /api/inbox/oauth/flows/{identity} /api/inbox/oauth/launch/{ticket} /api/inbox/oauth/providers /api/inbox/oauth/ready /api/inbox/oauth/returned /api/inbox/organized /api/inbox/preferences /api/inbox/preferences/calendar /api/inbox/projects /api/inbox/recipients /api/inbox/targets /api/inbox/tasks /api/inbox/tasks/{identity} /api/inbox/tasks/{identity}/content''',
            'POST':'''/api/calendar/accounts /api/calendar/accounts/{identity}/check /api/calendar/accounts/{identity}/sync /api/calendar/availability /api/calendar/invitations/preview /api/calendar/local /api/calendar/local/{identity}/events /api/calendar/local/{identity}/events/{event_id}/invitation /api/calendar/local/{identity}/events/{event_id}/proposals /api/calendar/local/{identity}/events/{event_id}/restore /api/calendar/local/{identity}/events/{event_id}/undo /api/calendar/local/{identity}/invitations /api/calendar/local/{identity}/membership /api/calendar/local/{identity}/proposals /api/calendar/local/{identity}/shares /api/calendar/proposals /api/calendar/proposals/{identity}/approve /api/calendar/proposals/{identity}/decline /api/calendar/search /api/calendar/view/{identity}/proposals /api/inbox/accounts /api/inbox/accounts/{identity}/check /api/inbox/accounts/{identity}/contacts/sync /api/inbox/accounts/{identity}/sync /api/inbox/contacts /api/inbox/contacts/{identity}/restore /api/inbox/drafts /api/inbox/drafts/{identity}/approve /api/inbox/drafts/{identity}/attachments/{attachment_id} /api/inbox/drafts/{identity}/cancel /api/inbox/drafts/{identity}/decline /api/inbox/drafts/{identity}/drive-attachments/{file_id} /api/inbox/drafts/{identity}/restore /api/inbox/drafts/{identity}/source-attachments/{part} /api/inbox/messages/actions /api/inbox/messages/{identity}/analyses /api/inbox/messages/{identity}/attachments/{part}/copy /api/inbox/messages/{identity}/handoff /api/inbox/oauth/flows/{identity}/cancel /api/inbox/oauth/flows/{identity}/confirm /api/inbox/oauth/{provider}/start /api/inbox/targets /api/inbox/tasks''',
            'PUT':'''/api/calendar/local/{identity} /api/calendar/local/{identity}/events/{event_id} /api/calendar/local/{identity}/shares/{grant_id} /api/inbox/contacts/{identity} /api/inbox/drafts/{identity} /api/inbox/preferences /api/inbox/tasks/{identity}''',
            'PATCH':'''/api/calendar/accounts/{identity}/settings /api/calendar/local/{identity}/events/{event_id}/occurrence /api/inbox/accounts/{identity}/settings /api/inbox/messages/{identity} /api/inbox/preferences/calendar /api/inbox/tasks/{identity}''',
            'DELETE':'''/api/calendar/accounts/{identity} /api/calendar/local/{identity}/events/{event_id} /api/calendar/local/{identity}/shares/{grant_id} /api/inbox/accounts/{identity} /api/inbox/accounts/{identity}/contacts /api/inbox/contacts/{identity} /api/inbox/drafts/{identity}/attachments/{attachment_id} /api/inbox/targets/{identity}''',
        }
        routes=[(method,path) for method,paths in retired.items() for path in paths.split()]
        assert len(routes)==118
    elif group=='contacts-tasks':
        assert routes==[]  # inbox-calendar: contacts and Inbox tasks are part of the retired list above.
        routes=[('POST','/api/inbox/tasks/{identity}/automation')]  # Python handler retired in R20.
        # inbox-calendar end
    elif group=='code-library':
        # R20a native owner; later Code stages and the runtime stream stay on Python.
        routes=[('GET','/api/code-library'),('GET','/api/code-library/capabilities'),('GET','/api/code-library/{id}'),
                ('GET','/api/code-library/{id}/template'),('GET','/api/code-library/{id}/versions'),('GET','/api/code-library/{id}/versions/{v}'),
                ('POST','/api/code-library/clock-preview'),('POST','/api/code-library/service-inputs/{id}'),
                ('DELETE','/api/code-library/service-inputs/{id}/events'),('POST','/api/code-library/service-events/{id}'),
                ('POST','/api/code-library/creation-plan'),('GET','/api/code-library/creation-plan/{id}'),('POST','/api/code-library/{id}/tool-test'),
                ('GET','/api/code-library/{id}/tool-usages'),('POST','/api/code-library/{id}/runs'),
                # R20b block runs, previews and drafts.
                ('POST','/api/code-library/block-proposal'),('GET','/api/code-library/block-proposal/{id}'),
                ('POST','/api/code-library/{id}/block-proposal'),('GET','/api/code-library/{id}/block-proposal/{task}'),
                ('POST','/api/code-library/{id}/block-preview'),('GET','/api/code-library/{id}/block-runs'),
                ('POST','/api/code-library/{id}/block-runs'),('POST','/api/code-library/{id}/block-runs/{run}')]
    else:
        if group=='projects':
            # Retired Python registrations no longer appear in the inventory; the gateway still owns them.
            routes += [(m,'/api/project-collections/{project_id}/tasks'+p) for m,p in [('GET',''),('POST',''),('GET','/actions'),
                       ('GET','/{identity}'),('PUT','/{identity}'),('PATCH','/{identity}/archive'),('PUT','/{identity}/reminder'),
                       ('POST','/{identity}/action'),('GET','/{identity}/action'),('GET','/{identity}/action/preview'),('POST','/{identity}/action/advance')]]
        assert len(routes)>=(64 if group=='projects' else 35)
    if group=='inbox-read':
        routes += [('GET','/api/inbox/rules'),('GET','/api/inbox/rules/{id}'),('POST','/api/inbox/rules'),('GET','/api/inbox/rule-templates'),
                   ('GET','/api/inbox/task-templates'),('POST','/api/inbox/task-automations')]  # Python handlers retired in R20.
    if group=='conversations':
        routes += [('POST','/api/devices/{id}/open-artifact'),('POST','/bridge/tasks'),('GET','/bridge/task-receipts/{id}'),('PUT','/api/provider/vision'),('POST','/api/provider/vision/models')]
    servers=[]
    for label in ('native','python'):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200);self.end_headers();self.wfile.write(self.server.marker)
            do_POST=do_PUT=do_PATCH=do_DELETE=do_GET
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.marker=label.encode();servers.append(server)
        threading.Thread(target=server.serve_forever,daemon=True).start()
    with socket.socket() as port:
        port.bind(('127.0.0.1',0));number=port.getsockname()[1]
    cfg=(root/'deploy/Caddyfile').read_text().replace('{$LUMEN_ORIGIN}',f'http://127.0.0.1:{number}').replace(' tls {$LUMEN_TLS:internal}\n','')
    for server,old in zip(servers,('lumen-proxy-api:8090','lumen-proxy-api:8000')):
        cfg=cfg.replace(old,'127.0.0.1:'+str(server.server_port))
    name='lumen-r12-gateway-'+uuid4().hex[:10]
    try:
        with (tmp_path/'gateway.log').open('wb') as log:
            process=subprocess.Popen(['docker','run','--rm','-i','--name',name,'--network','host','--read-only','--tmpfs','/tmp:rw,size=32m','-e','XDG_DATA_HOME=/tmp/caddy','--entrypoint','caddy',os.environ['LUMEN_CADDY_TEST_IMAGE'],'run','--config','/dev/stdin','--adapter','caddyfile'],stdin=subprocess.PIPE,stdout=log,stderr=log)
            process.stdin.write(cfg.encode());process.stdin.close()
            with httpx.Client(base_url=f'http://127.0.0.1:{number}',trust_env=False,timeout=3) as client:
                deadline=time.monotonic()+10
                while True:
                    assert process.poll() is None,'Gateway exited'
                    try:
                        client.get('/api/status');break
                    except httpx.ConnectError:
                        assert time.monotonic()<deadline;time.sleep(.02)
                for method,path in routes:
                    path=re.sub(r'\{[^}]+\}',str(uuid4()),path)
                    assert client.request(method,path).text=='native',(method,path)
                for method,path,expected in [('GET','/api/services/mcp','native'),('POST','/api/services/mcp','python'),('POST','/api/internal/source-proposal','native'),('POST','/api/services/mcp/'+str(uuid4())+'/oauth','native'),('GET','/api/status','python'),('GET','/api/tasks/'+str(uuid4())+'/proposals','native'),('GET','/api/tasks/'+str(uuid4())+'/tools','python'),('POST','/api/inbox/targets','native'),('POST','/api/inbox/chat','python'),('GET','/api/inbox/chat/tools','python'),('GET','/api/inbox/accounts/'+str(uuid4())+'/contacts','native'),('POST','/api/inbox/drafts','native')]:
                    assert client.request(method,path).text==expected,(method,path)
                if group=='code-library':
                    for method,path in [('GET','/api/code-library/event-catalog'),('GET','/api/code-library/event-sources'),
                                        ('POST','/api/code-library/{id}/runtime/turns'),('GET','/api/code-library/{id}/runtime/info'),
                                        ('POST','/api/code-library/{id}/runtime/runs'),('GET','/api/code-library/{id}/runtime/block-runs'),
                                        ('PATCH','/api/code-library/{id}/block-trigger')]:
                        path=re.sub(r'\{[^}]+\}',str(uuid4()),path)
                        assert client.request(method,path).text=='python',(method,path)
    finally:
        subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False,timeout=15)
        for server in servers:server.shutdown();server.server_close()

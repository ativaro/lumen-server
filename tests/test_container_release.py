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
        routes=[(method,path) for method,path in routes if '/chat' not in path and '/analyses' not in path
                and '/source-attachments/' not in path and not path.endswith('/copy')
                and (method,path) not in [('POST','/api/inbox/targets'),('DELETE','/api/inbox/targets/{identity}')]]
        routes += [('GET',path) for path in ['/api/inbox/organized','/api/inbox/labels','/api/inbox/messages/{identity}',
                   '/api/inbox/messages/{identity}/reference','/api/inbox/messages/{identity}/thread','/api/inbox/messages/{identity}/images/{index}']]
        assert len(routes)==29
    elif group=='contacts-tasks':
        routes += [('POST','/api/inbox/tasks/{identity}/automation')]  # Python handler retired in R20.
        assert len(routes)==18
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
                ('POST','/api/code-library/{id}/block-runs'),('POST','/api/code-library/{id}/block-runs/{run}'),
                # code-content: content catalogue and metadata preview, retired note/reader residuals.
                ('GET','/api/code-library/content/catalog'),('POST','/api/code-library/content/preview'),
                ('GET','/api/files/{id}/marks'),('POST','/api/files/{id}/marks'),('DELETE','/api/files/{id}/marks/{m}'),
                ('GET','/api/notes/trash'),('GET','/api/notes/{id}/versions'),('GET','/api/notes/{id}/versions/{r}'),
                ('POST','/api/notes/{id}/restore'),('POST','/bridge/memory-learning'),('GET','/bridge/memory-learning/{id}'),
                # code-content: retired Python note, document index/export and Compose PDF handlers (R10/R11 release paths).
                ('GET','/api/documents'),('POST','/api/documents'),('GET','/api/documents/{id}'),('PATCH','/api/documents/{id}'),
                ('DELETE','/api/documents/{id}'),('GET','/api/documents/{id}/export'),('GET','/api/documents/{id}/connections'),
                ('GET','/api/note-collections'),('POST','/api/note-collections'),('PATCH','/api/note-collections'),('DELETE','/api/note-collections'),
                ('GET','/api/note-templates'),('POST','/api/note-drafts/tags'),('POST','/api/note-drafts/template'),('POST','/api/notes/daily'),
                ('GET','/bridge/notes'),('GET','/bridge/notes/{id}'),('POST','/bridge/notes/{id}'),('GET','/bridge/notes/assets/{c}'),
                ('POST','/bridge/notes/assets/{c}'),('GET','/bridge/note-collections'),('POST','/bridge/note-collections'),
                ('GET','/api/drive/documents/status'),('PUT','/api/drive/documents/settings'),('POST','/api/drive/documents/retry'),
                ('GET','/api/drive/documents/search'),('GET','/api/drive/documents/{id}/content'),('POST','/api/drive/documents/export'),
                ('GET','/api/translate/pdf'),('POST','/api/translate/pdf'),('GET','/api/translate/pdf/{id}'),('GET','/api/translate/pdf/{id}/{part}'),
                ('POST','/api/translate/pdf/{id}/cancel'),
                # code-content: retired Python memory preference, sync, search and source handlers.
                ('GET','/api/memory/preferences'),('PUT','/api/memory/preferences'),('GET','/api/memory/review'),
                ('GET','/api/memory/learning-status'),('POST','/api/memory/permissions'),('GET','/api/memory/search'),
                ('GET','/api/memory/search-status'),('POST','/api/memory/search-setup'),('GET','/bridge/memories'),
                ('GET','/bridge/memories/context'),('POST','/bridge/memories/context/validate'),('GET','/bridge/memories/{id}'),
                ('POST','/bridge/memories/{id}'),('GET','/api/tasks/{id}/sources'),
                # code-content: retired Python knowledge permission, proposal and persona handlers.
                ('GET','/api/knowledge-permissions'),('PUT','/api/knowledge-permissions'),('GET','/bridge/knowledge-context'),
                ('POST','/bridge/knowledge-context/validate'),('GET','/api/tasks/{id}/proposals'),('POST','/api/tasks/{id}/proposals'),
                ('POST','/api/proposals/{id}/approve'),('POST','/api/proposals/{id}/undo'),('DELETE','/api/proposals/{id}'),
                ('GET','/api/persona'),('PUT','/api/persona'),
                # code-content: native account UI preferences and extension inventory.
                ('GET','/api/sync-preferences'),('PUT','/api/sync-preferences'),('GET','/bridge/sync-preferences'),
                ('POST','/bridge/sync-preferences'),('GET','/api/engine/extensions')]
    else:
        if group=='projects':
            # Retired Python registrations no longer appear in the inventory; the gateway still owns them.
            routes += [(m,'/api/project-collections/{project_id}/tasks'+p) for m,p in [('GET',''),('POST',''),('GET','/actions'),
                       ('GET','/{identity}'),('PUT','/{identity}'),('PATCH','/{identity}/archive'),('PUT','/{identity}/reminder'),
                       ('POST','/{identity}/action'),('GET','/{identity}/action'),('GET','/{identity}/action/preview'),('POST','/{identity}/action/advance')]]
            routes += [('POST','/api/project-collections/{project_id}/source-preview')]  # code-content: Python handler retired.
            # code-content: retired Python project, project sync and source handlers.
            routes += [(m,'/api/project-collections'+p) for m,p in [('GET',''),('POST',''),('GET','/resources/search'),('GET','/resources/project-task/{id}'),
                       ('GET','/{id}'),('PUT','/{id}'),('POST','/{id}/links'),('DELETE','/{id}/links'),('GET','/{id}/members'),('PUT','/{id}/members'),
                       ('DELETE','/{id}/members/{m}'),('POST','/{id}/capture'),('GET','/{id}/question-sources'),('POST','/{id}/questions'),
                       ('POST','/{id}/web-links'),('GET','/{id}/conversations/{t}/file-updates'),('POST','/{id}/conversations/{t}/file-updates')]]
            routes += [(m,'/bridge/project-collections'+p) for m,p in [('GET',''),('POST',''),('GET','/resources/search'),('GET','/{id}'),('PUT','/{id}'),
                       ('POST','/{id}/links'),('DELETE','/{id}/links'),('GET','/{id}/question-sources'),('POST','/{id}/questions')]]
            routes += [(m,'/bridge/projects'+p) for m,p in [('GET',''),('GET','/{p}'),('POST','/{p}'),('GET','/{p}/activity'),('POST','/{p}/links'),
                       ('POST','/{p}/items'),('POST','/{p}/items/{i}'),('POST','/{p}/items/{i}/archive'),('POST','/{p}/items/{i}/automation'),
                       ('GET','/{p}/items/{i}/runs'),('POST','/{p}/items/{i}/runs'),('POST','/{p}/tasks/{i}/cancel'),('POST','/{p}/tasks/{i}/rerun')]]
            routes += [(m,'/api/projects/{p}'+p) for m,p in [('GET',''),('POST','/items'),('PUT','/items/{i}'),('PATCH','/items/{i}/archive'),
                       ('PUT','/items/{i}/automation'),('GET','/items/{i}/runs'),('POST','/items/{i}/runs')]]
            routes += [('GET','/api/source-options'),('GET','/api/sources'),('POST','/api/sources'),('DELETE','/api/sources/{i}'),
                       ('GET','/api/sources/{i}/browse'),('GET','/api/sources/{i}/content')]
        if group=='conversations':  # code-content: retired Python conversation residuals.
            routes += [('GET','/api/events'),('GET','/api/events/stream'),('GET','/api/mobile/events/stream'),('GET','/api/provider'),
                       ('POST','/api/provider'),('GET','/api/provider/models'),('POST','/api/provider/models'),('POST','/api/provider/setup'),
                       ('GET','/bridge/models'),('POST','/bridge/context-files/{id}'),('POST','/bridge/context/capability'),
                       ('GET','/api/context/sources'),('GET','/api/context/folders/{id}/sources'),('POST','/api/context/capability'),
                       ('POST','/api/context/preview')]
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
                for method,path,expected in [('GET','/api/services/mcp','native'),('POST','/api/services/mcp','python'),('POST','/api/internal/source-proposal','native'),('POST','/api/services/mcp/'+str(uuid4())+'/oauth','native'),('GET','/api/status','python'),('GET','/api/tasks/'+str(uuid4())+'/proposals','native'),('GET','/api/tasks/'+str(uuid4())+'/tools','python'),('POST','/api/inbox/targets','python'),('GET','/api/inbox/accounts/'+str(uuid4())+'/contacts','native'),('POST','/api/inbox/drafts','native')]:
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

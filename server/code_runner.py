"""Project runtime service. No database, account configuration or service keys are mounted."""
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import re
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import shlex
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from uuid import UUID,uuid4

from fastapi import HTTPException
try:
    from . import code_git, code_ssh
    from .code_transfer import snapshot as project_snapshot
    from .code_repository import Repository
    from .code_containers import Containers
    from .code_workload_client import Process, Relay, request as workload_request
    from .code_runtime_auth import token as runtime_token
except ImportError:
    import code_git, code_ssh
    from code_transfer import snapshot as project_snapshot
    from code_repository import Repository
    from code_containers import Containers
    from code_workload_client import Process, Relay, request as workload_request
    from code_runtime_auth import token as runtime_token


def free_port():
    with socket.socket() as handle:
        handle.bind(('127.0.0.1', 0))
        return handle.getsockname()[1]


class Projects:
    def __init__(self, root):
        self.root = Path(root)
        self.engines = {}
        self.jobs = {}
        self.scopes = {}
        self.allocated_ports = set()
        self.connect_ports=set()
        for saved in self.root.glob('*/*/.connect-ports.json'):
            self.connect_ports.update(json.loads(saved.read_text()))
        self.publications = {}
        self.lock = threading.RLock()
        self.boxes = {}
        self.control = None
        self.git_processes={}
        self.last_output_cleanup=0

    def containers(self):
        if self.control is None:self.control = Containers(self.root)
        return self.control

    def workload(self, repo, *, mode='build'):
        try:
            target, settings = code_ssh.selected(repo)
        except ValueError:
            raise HTTPException(409,'Das gewählte Ausführungsziel ist nicht mehr freigegeben.') from None
        with self.lock:
            key=(str(repo.root),mode)
            box=self.boxes.get(key)
            fingerprint=hashlib.sha256(json.dumps(settings,sort_keys=True).encode()).hexdigest()
            if box and box.get('target','local')==target and box.get('settings')==fingerprint and box['container'].poll() is None:return box
            if box:box['container'].terminate()
            token=secrets.token_urlsafe(32)
            controller_token=secrets.token_urlsafe(32)
            if target != 'local':
                box=code_ssh.serve(repo,self.scope(repo),mode,token,controller_token)
                box['settings']=fingerprint;self.boxes[key]=box
                return box
            environment={'PATH':'/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8',
                'LUMEN_CODE_DIRECTORY':str(repo.working),'LUMEN_CODE_MODE':mode,
                'LUMEN_CODE_LOG_DIRECTORY':str(repo.root/'jobs'/mode),'LUMEN_CODE_LOG_BYTES':os.environ.get('LUMEN_CODE_LOG_BYTES','16777216'),
                'LUMEN_CODE_WORKLOAD_TOKEN':token,'LUMEN_CODE_WORKLOAD_CONTROLLER_TOKEN':controller_token,
                'LUMEN_CODE_CONNECT_PORTS':json.dumps(self.scope(repo)['connect_ports']),
                'LUMEN_CODE_WORKLOAD_POLICY':json.dumps(dict(ports=self.scope(repo)['ports'],connect=self.scope(repo)['connect_ports']))}
            container=self.containers().create(repo.root,
                ['/usr/local/bin/python','/runner/code_workload.py'],environment,mode=mode)
            box=dict(container=container,token=token,controller_token=controller_token,mode=mode,settings=fingerprint)
            deadline=time.monotonic()+30
            while container.poll() is None and time.monotonic()<deadline:
                try:
                    workload_request(box,'GET','/health');self.boxes[key]=box;return box
                except OSError:time.sleep(.1)
            container.terminate()
            raise HTTPException(503,'Der Projektcontainer konnte nicht starten.')

    def address(self, repo):
        return self.workload(repo)['container'].address

    def execution(self, repo, target=None):
        with self.lock:
            allowed=code_ssh.targets(repo.root.parent.name)
            if target is not None:
                if not (repo.root/'.ready').is_file():raise HTTPException(409,'Bitte zuerst einen Projektordner anlegen oder importieren.')
                if target!='local' and target not in allowed:
                    raise HTTPException(403,'Dieses Ausführungsziel ist nicht freigegeben.')
                if any(v['process'].poll() is None for v in self.jobs.get(str(repo.root),{}).values()):
                    raise HTTPException(409,'Bitte laufende Projektprozesse zuerst beenden.')
                if (engine:=self.engines.get(str(repo.root))) and engine.get('busy'):
                    raise HTTPException(409,'Bitte den laufenden Code-Auftrag zuerst beenden.')
                for key,box in self.boxes.items():
                    if key[0]==str(repo.root):
                        listing=workload_request(box,'GET','/jobs')['items']
                        if any(v['exit_code'] is None for v in listing):raise HTTPException(409,'Bitte laufende Projektprozesse zuerst beenden.')
                if engine:self.stop_engine(engine);self.engines.pop(str(repo.root),None)
                for key in list(self.boxes):
                    if key[0]==str(repo.root):self.boxes.pop(key)['container'].terminate()
                temporary=repo.root/('.execution-'+secrets.token_hex(16))
                temporary.write_text(json.dumps(dict(target=target)));temporary.replace(repo.root/'.execution.json')
            path=repo.root/'.execution.json'
            current=json.loads(path.read_text())['target'] if path.exists() else 'local'
            return dict(target=current,available=current=='local' or current in allowed,
                items=[dict(id='local',title='Lumen Server · isolierter Container',kind='local'),
                    *[dict(id=k,title=v['title'],kind='ssh') for k,v in allowed.items()]])

    def scope(self, repo):
        with self.lock:
            if str(repo.root) not in self.scopes:
                port = self.allocate_port()
                self.scopes[str(repo.root)] = dict(preview_port=port, mode=(repo.root/'.mode').read_text() if (repo.root/'.mode').exists() else 'build', ports={'PORT': port},connect_ports=json.loads((repo.root/'.connect-ports.json').read_text()) if (repo.root/'.connect-ports.json').exists() else [])
                saved = repo.root / '.ports.json'
                if saved.exists():
                    self.ports(repo, json.loads(saved.read_text()))
            return self.scopes[str(repo.root)]

    def allocate_port(self):
        with self.lock:
            while (port := free_port()) in self.allocated_ports|self.connect_ports:
                pass
            self.allocated_ports.add(port)
            return port

    def ports(self, repo, names, connect=None):
        if not isinstance(names, list) or any(not isinstance(name, str) or not re.fullmatch(r'PORT|[A-Z][A-Z0-9_]*_PORT', name) for name in names):
            raise HTTPException(422, 'Portnamen wie API_PORT oder DATABASE_PORT verwenden.')
        with self.lock:
            scope=self.scope(repo)
            if connect is not None:
                if not isinstance(connect,list) or any(type(port) is not int or not 1<=port<=65535 for port in connect):
                    raise HTTPException(422,'Ungültige Verbindungsports.')
                if any(port in {8000,8033,8034}|self.allocated_ports for port in connect):
                    raise HTTPException(409,'Dieser Port ist für eine interne Lumen-Verbindung oder ein privates Projekt reserviert.')
                selected=sorted(set(scope['connect_ports'])|set(connect))
                temporary=repo.root/('.connect-'+secrets.token_hex(16))
                temporary.write_text(json.dumps(selected));temporary.replace(repo.root/'.connect-ports.json')
                scope['connect_ports']=selected
                self.connect_ports.update(selected)
                if self.control:self.control.policy(repo.root,selected)
            ports = scope['ports']
            changed = False
            for name in names:
                if name not in ports:
                    ports[name] = self.allocate_port()
                    changed = True
            if changed:
                temporary = repo.root / ('.ports-' + secrets.token_hex(16))
                temporary.write_text(json.dumps(sorted(ports)))
                temporary.replace(repo.root / '.ports.json')
            for key,box in self.boxes.items():
                if key[0]==str(repo.root):
                    workload_request(box,'POST','/policy',dict(ports=ports,connect=scope['connect_ports']),trusted=True)
            return dict(ports)

    def reconcile(self, stop):
        stopped = {str(self.project(actor, identity).root) for actor,identity in stop}
        with self.lock:
            for root in set(self.engines) | set(self.jobs) | set(self.scopes) | {key[0] for key in self.boxes} | set(self.git_processes):
                if root not in stopped:
                    continue
                self.cancel_git(root)
                if engine := self.engines.pop(root, None):
                    self.stop_engine(engine)
                    self.allocated_ports.discard(engine['port'])
                for job in self.jobs.pop(root, {}).values():
                    self.stop(job['process'])
                for key in list(self.boxes):
                    if key[0]==root:self.boxes.pop(key)['container'].terminate()
                if scope := self.scopes.pop(root, None):
                    self.allocated_ports.difference_update(scope['ports'].values())
                if self.control:self.control.cleanup(Path(root))

    def archive(self, repo, path, *, include_git=False):
        if path != '.':
            with repo.parent(path) as (parent, leaf):
                descriptor = os.open(leaf, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                os.close(descriptor)
        if code_ssh.selected(repo)[0]!='local':
            with tempfile.TemporaryFile() as output:
                project_snapshot(repo.working if path=='.' else repo.working/path,output,include_git=include_git)
                output.seek(0)
                while chunk:=output.read(65536):yield chunk
            return
        command = ['tar', '--sort=name', '--format=posix', '--numeric-owner', '--owner=0', '--group=0',
                   '--pax-option=exthdr.name=%d/PaxHeaders/%f,delete=atime,delete=ctime',
                   *([] if include_git else ['--exclude=.git']),
                   '-C', str(repo.working if path == '.' else repo.working / path), '-cf', '-', '.']
        box=self.workload(repo,mode='plan')
        import http.client
        connection=http.client.HTTPConnection(box['container'].address,box.get('port',8034),timeout=30)
        connection.request('POST','/stream',json.dumps(dict(command=shlex.join(command),directory=str(repo.working),
            ports=self.scope(repo)['ports'],connect=[])).encode(),
            {'Authorization':'Bearer '+box['token'],'Content-Type':'application/json'})
        try:
            response=connection.getresponse()
            if response.status!=200:raise HTTPException(409,'Der App-Ordner konnte nicht gelesen werden.')
            identity=response.getheader('X-Lumen-Job')
            while chunk:=response.read1(65536):yield chunk
            status=workload_request(box,'GET','/jobs/'+identity)
            if status['exit_code']!=0:raise HTTPException(409,'Der App-Ordner konnte nicht vollständig geprüft werden.')
        finally:connection.close()

    def publish(self, repo, target, payload):
        with self.lock:
            lock = self.publications.setdefault(str(target.root), threading.Lock())
        with lock:
            receipt = target.root / '.published.json'
            signature = dict(source=repo.root.name, path=payload['path'], sha256=payload['sha256'])
            if receipt.exists():
                if json.loads(receipt.read_text()) != signature:
                    raise HTTPException(409, 'Dieser Speichervorgang wurde bereits anders verwendet.')
                return dict(head=target.head())
            if (target.root / '.ready').exists():
                raise HTTPException(409, 'Dieser App-Speichervorgang wurde nicht bestätigt. Bitte die App erneut prüfen.')
            created = not target.root.exists()
            digest = hashlib.sha256()
            def archive():
                for chunk in self.archive(repo, payload['path']):
                    digest.update(chunk)
                    yield chunk
            try:
                head = target.create(archive=archive())
                if digest.hexdigest() != payload['sha256']:
                    raise HTTPException(409, 'Der App-Ordner wurde seit der Prüfung geändert. Bitte erneut prüfen.')
                receipt.write_text(json.dumps(signature))
                return dict(head=head)
            except BaseException:
                if created and target.root.exists():
                    shutil.rmtree(target.root)
                raise

    def project(self, actor, identity, *, saved_head=None):
        actor, identity = str(UUID(actor)), str(UUID(identity))
        folder = self.root / actor / identity
        if folder.is_symlink() or folder.parent.is_symlink():
            raise HTTPException(409, 'Das Projektverzeichnis wurde ersetzt.')
        if saved_head is not None and not __import__('re').fullmatch('[0-9a-f]{40,64}', saved_head):
            raise HTTPException(422, 'Ungültige gespeicherte Fassung.')
        return Repository(folder, execute=self.execute, stream=self.git_stream, saved_head=saved_head)

    def execute(self,args,cwd,*,env=None):
        return code_git.execute(self,args,cwd,env=env)

    def git_stream(self,args,cwd,*,env=None):
        return code_git.stream(self,args,cwd,env=env)

    def cancel_git(self,root):
        with self.lock:
            for child in list(self.git_processes.get(str(root),())):code_git.stop(child)

    def stop_engine(self, engine):
        engine['process'].terminate()
        for relay in engine.get('relays',[]):relay.close()

    def sessions(self, repo):
        path = repo.root / '.sessions.json'
        return json.loads(path.read_text()) if path.exists() else {}

    def remember(self, repo, engine, *, created=None):
        with self.lock:
            if created is not None:
                engine['session_id'] = created['id']
            identity = engine.get('session_id')
            if identity is None:
                return
            with self.engine_request(engine, 'GET', '/session/'+identity) as response:
                session = json.load(response)
            index = self.sessions(repo)
            index[identity] = dict(info=session, profile=engine['profile'].name)
            temporary = repo.root / ('.sessions-' + secrets.token_hex(16))
            temporary.write_text(json.dumps(index)); temporary.replace(repo.root/'.sessions.json')

    def session(self, repo, identity):
        value = self.sessions(repo).get(identity)
        if value is None:
            raise HTTPException(404, 'OpenCode-Gespräch nicht gefunden.')
        return value

    def start(self, repo, configuration, *, mode='build', broker_port=0, model_port=0, passive=False,
              session_id=None, new_profile=False):
        with self.lock:
            previous = self.engines.get(str(repo.root))
            scope = self.scope(repo)
            if mode is None:mode=scope['mode']
            if mode not in ('plan','build'):raise HTTPException(422,'Unbekannter Projektmodus.')
            name = self.session(repo, session_id)['profile'] if session_id else uuid4().hex if new_profile else 'metadata'
            profile = repo.root / 'profiles' / name
            profile.mkdir(mode=0o700, parents=True, exist_ok=True)
            fingerprint = hashlib.sha256(json.dumps([configuration, mode, scope['ports'],scope['connect_ports']], sort_keys=True).encode()).hexdigest()
            if previous and previous['profile'] == profile and previous['process'].poll() is None and (passive or previous['fingerprint'] == fingerprint):
                return previous
            if previous and previous['process'].poll() is None:
                self.remember(repo, previous)
            if previous:
                self.stop_engine(previous)
                self.allocated_ports.discard(previous['port'])
            port = self.allocate_port()
            scope['mode'] = mode
            temporary=repo.root/('.mode-'+secrets.token_hex(16));temporary.write_text(mode);temporary.replace(repo.root/'.mode')
            preview_port = scope['preview_port']
            password = secrets.token_urlsafe(32)
            configuration = {**configuration, 'permission': {**configuration.get('permission', {}),
                'external_directory': 'deny'}}
            configuration['shell'] = '/runner/code_shell.py'
            configuration['plugin'] = []
            external=self.execution(repo)['target']!='local'
            if external and mode=='plan':configuration['permission']['bash']='deny'
            environment = {'OPENCODE_CONFIG_CONTENT': json.dumps(configuration),
                'OPENCODE_DISABLE_PROJECT_CONFIG': 'true', 'OPENCODE_DISABLE_AUTOUPDATE': 'true',
                'OPENCODE_SERVER_PASSWORD': password, 'PORT': str(preview_port),
                'LUMEN_CODE_DIRECTORY': str(repo.working), 'LUMEN_CODE_MODE': mode,
                'LUMEN_CODE_PORTS': json.dumps(scope['ports']),
                'SHELL': '/runner/code_shell.py',
                'HOME': str(profile), 'TMPDIR': str(profile/'tmp'),
                'LUMEN_CODE_PROFILE': str(profile),
                'XDG_CONFIG_HOME': str(profile / 'config'),
                'XDG_DATA_HOME': str(profile / 'data'),
                'XDG_STATE_HOME': str(profile / 'state'),
                'XDG_CACHE_HOME': str(profile / 'cache')}
            (profile/'tmp').mkdir(mode=0o700, exist_ok=True)
            box=self.workload(repo,mode=mode)
            # A loopback broker remains private in the API/worker network namespace.
            # Only this authenticated task endpoint is relayed onto a project network.
            relays=[]
            if broker_port:
                with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as route:
                    route.connect((box['container'].address,box.get('port',8034)));gateway=route.getsockname()[0]
                relay=Relay((gateway,broker_port),('127.0.0.1',broker_port));relays.append(relay)
                configuration=json.loads(json.dumps(configuration))
                def relocated(url):
                    parsed=urllib.parse.urlsplit(url)
                    return urllib.parse.urlunsplit(parsed._replace(netloc=gateway+':'+str(broker_port))) if parsed.hostname=='127.0.0.1' and parsed.port==broker_port else url
                for provider in configuration.get('provider',{}).values():
                    options=provider.get('options',{})
                    if 'baseURL' in options:options['baseURL']=relocated(options['baseURL'])
                mcp=configuration.get('mcp',{}).get('lumen')
                if mcp:
                    mcp['url']=relocated(mcp['url'])
                    # Preserve the broker's loopback Host check across the private relay.
                    mcp.setdefault('headers',{})['Host']='127.0.0.1:'+str(broker_port)
                environment['OPENCODE_CONFIG_CONTENT']=json.dumps(configuration)
            environment.update(LUMEN_CODE_WORKLOAD_URL='http://'+box['container'].address+':'+str(box.get('port',8034)),
                LUMEN_CODE_WORKLOAD_TOKEN=box['token'],LUMEN_CODE_CONNECT_PORTS=json.dumps(scope['connect_ports']))
            try:
                process=self.containers().create(repo.root,
                    ['/usr/local/bin/python','/runner/code_engine.py',str(repo.root),str(port),
                     str(broker_port) if broker_port else '',str(model_port) if model_port else ''],
                    environment,mode=mode,profile=profile)
            except BaseException:
                for relay in relays:relay.close()
                raise
            value=dict(process=process,port=port,preview_port=preview_port,password=password,
                fingerprint=fingerprint,mode=mode,profile=profile,session_id=session_id,relays=relays)
            self.engines[str(repo.root)] = value
        deadline = time.monotonic() + 60
        while process.poll() is None and time.monotonic() < deadline:
            try:
                self.engine_request(value, 'GET', '/global/health', timeout=1).close()
                return value
            except (OSError, urllib.error.URLError):
                time.sleep(.1)
        if process.poll() is None:
            process.kill()
            process.wait()
        self.stop_engine(value)
        raise HTTPException(503, 'OpenCode konnte in der Projektlaufzeit nicht starten.')

    def engine(self, repo):
        value = self.engines.get(str(repo.root))
        if value is None or value['process'].poll() is not None:
            raise HTTPException(409, 'Bitte das Projekt erneut öffnen.')
        return value

    def engine_request(self, engine, method, path, body=None, headers=None, timeout=None):
        # No caller-selected origin, directory header or upstream authentication reaches OpenCode.
        auth = base64.b64encode(('opencode:' + engine['password']).encode()).decode()
        request = urllib.request.Request('http://' + engine['process'].address + ':' + str(engine['port']) + path,
            data=body, method=method, headers={'Authorization': 'Basic ' + auth,
                'Content-Type': 'application/json', **(headers or {})})
        return urllib.request.urlopen(request, timeout=timeout)

    def run(self, repo, command):
        engine = self.scope(repo)
        if engine['mode'] != 'build':
            raise HTTPException(403, 'Zum Ausführen von Projektbefehlen bitte Bauen wählen.')
        box=self.workload(repo)
        listing=workload_request(box,'GET','/jobs')['items']
        retained={v['id'] for v in listing}
        cached=self.jobs.setdefault(str(repo.root),{})
        for identity in list(cached):
            if identity not in retained:del cached[identity]
        for current in listing:
            if current['command']==command and current['exit_code'] is None:return current['id']
        value=workload_request(box,'POST','/jobs',dict(command=command,directory=str(repo.working)),trusted=True)
        identity=value['id']
        cached[identity]=dict(id=identity,process=Process(box,identity,None),path=repo.root/'jobs'/'build'/(identity+'.log'))
        return identity

    def job(self, repo, identity):
        value = self.jobs.get(str(repo.root), {}).get(identity)
        if not value:
            raise HTTPException(404, 'Projektprozess nicht gefunden.')
        return value

    def stop(self, process):
        if isinstance(process,Process) or process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


class Handler(BaseHTTPRequestHandler):
    rbufsize = 0
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def json(self, status, value):
        raw = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def chunks(self):
        if self.headers.get('Transfer-Encoding', '').lower() == 'chunked':
            while True:
                size = int(self.rfile.readline().split(b';', 1)[0], 16)
                if not size:
                    while self.rfile.readline() not in (b'\r\n', b''):
                        pass
                    return
                while size:
                    chunk = self.rfile.read(min(size, 65536))
                    if not chunk:
                        raise HTTPException(400, 'Die Dateiübertragung wurde unterbrochen.')
                    size -= len(chunk)
                    yield chunk
                if self.rfile.readline(3) != b'\r\n':
                    raise HTTPException(400, 'Ungültige Dateiübertragung.')
        else:
            size = int(self.headers.get('Content-Length', '0'))
            while size:
                chunk = self.rfile.read(min(size, 65536))
                if not chunk:
                    raise HTTPException(400, 'Die Dateiübertragung wurde unterbrochen.')
                size -= len(chunk)
                yield chunk

    def stream(self, source, *, content_type='application/octet-stream', size=None, etag=None):
        self.streaming = True
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        if size is not None:
            self.send_header('Content-Length', str(size))
        else:
            self.send_header('Connection', 'close')
            self.close_connection = True
        if etag:
            self.send_header('ETag', etag)
        self.end_headers()
        while chunk := source.read(65536):
            self.wfile.write(chunk)

    def route(self):
        self.close_connection = True
        if not secrets.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + self.server.token):
            return self.json(403, dict(detail='Projektlaufzeit nicht freigegeben.'))
        url = urllib.parse.urlsplit(self.path)
        parts = url.path.strip('/').split('/')
        if parts == ['reconcile'] and self.command == 'POST':
            self.server.projects.reconcile(json.loads(b''.join(self.chunks()))['stop'])
            return self.json(200, dict(ready=True))
        if parts == ['health']:
            projects=self.server.projects
            if time.monotonic()-projects.last_output_cleanup>3600:
                projects.last_output_cleanup=time.monotonic()
                cutoff=time.time()-int(os.environ.get('LUMEN_CODE_LOG_RETENTION_DAYS','7'))*86400
                for box in list(projects.boxes.values()):
                    if box['container'].poll() is None:workload_request(box,'POST','/retention',dict(cutoff=cutoff),trusted=True)
                for path in projects.root.glob('*/*/jobs/*/*.log'):
                    if path.stat().st_mtime<cutoff and (str(path.parents[2]),path.parent.name) not in projects.boxes:path.unlink(missing_ok=True)
            return self.json(200, dict(ready=True, isolated_projects=True))
        if len(parts) < 4 or parts[0] != 'projects':
            return self.json(404, dict(detail='Projekt nicht gefunden.'))
        repo = self.server.projects.project(parts[1], parts[2], saved_head=self.headers.get('X-Lumen-Code-Head'))
        action = parts[3]
        if action=='execution' and self.command in ('GET','POST'):
            payload=json.loads(b''.join(self.chunks()) or b'{}') if self.command=='POST' else {}
            if set(payload)-{'target'}:raise HTTPException(422,'Ungültiges Ausführungsziel.')
            return self.json(200,self.server.projects.execution(repo,payload.get('target')))
        if action=='cancel-git' and self.command=='POST':
            self.server.projects.cancel_git(repo.root);return self.json(200,dict(cancelled=True))
        query = urllib.parse.parse_qs(url.query)
        if (action=='file' and self.command=='PUT' or action in ('ports','apply') and self.command=='POST') and self.server.projects.scope(repo)['mode']=='plan':
            raise HTTPException(403,'Zum Ändern von Projektdateien oder Verbindungen bitte Bauen wählen.')
        if action == 'export' and self.command == 'GET':
            self.streaming = True
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-tar')
            self.send_header('Content-Disposition', 'attachment; filename="lumen-project.tar"')
            self.send_header('Transfer-Encoding', 'chunked')
            self.send_header('Connection', 'close')
            self.end_headers()
            for chunk in self.server.projects.archive(repo, '.', include_git=True):
                self.wfile.write(format(len(chunk), 'x').encode() + b'\r\n' + chunk + b'\r\n')
                self.wfile.flush()
            self.wfile.write(b'0\r\n\r\n')
            return
        if action == 'ports' and self.command in ('GET', 'POST'):
            payload = json.loads(b''.join(self.chunks())) if self.command=='POST' else {}
            names=payload.get('names',[])
            return self.json(200, dict(ports=self.server.projects.ports(repo,names,payload.get('connect')),connect_ports=self.server.projects.scope(repo)['connect_ports']))
        if action == 'launch' and self.command == 'POST':
            if self.server.projects.execution(repo)['target']!='local':raise HTTPException(409,'Die App-Vorschau ist auf diesem externen Build-Ziel noch nicht eingerichtet.')
            payload = json.loads(b''.join(self.chunks()))
            if payload.get('command'):
                return self.json(200, dict(id=self.server.projects.run(repo, payload['command'])))
            scope = self.server.projects.scope(repo)
            if workload_request(self.server.projects.workload(repo),'GET','/ready?port='+str(scope['preview_port']))['ready']:
                return self.json(200,dict(ready=True))
            if (repo.working / 'index.html').is_file() and not (repo.working / 'package.json').exists():
                return self.json(200, dict(id=self.server.projects.run(repo, 'python -m http.server "$PORT" --bind 0.0.0.0')))
            raise HTTPException(409, 'Bitte zuerst den Entwicklungsserver über Prozesse auf $PORT starten.')
        if action == 'snapshot' and self.command == 'POST':
            payload = json.loads(b''.join(self.chunks()))
            digest, size = hashlib.sha256(), 0
            for chunk in self.server.projects.archive(repo, payload['path']):
                digest.update(chunk)
                size += len(chunk)
            return self.json(200, dict(sha256=digest.hexdigest(), size=size,
                                      ports=list(self.server.projects.scope(repo)['ports']),connect_ports=self.server.projects.scope(repo)['connect_ports']))
        if action == 'publish' and self.command == 'POST':
            payload = json.loads(b''.join(self.chunks()))
            target = self.server.projects.project(parts[1], payload['app_id'])
            return self.json(200, self.server.projects.publish(repo, target, payload))
        if action == 'preview':
            if self.server.projects.execution(repo)['target']!='local':raise HTTPException(409,'Die App-Vorschau ist auf diesem externen Build-Ziel noch nicht eingerichtet.')
            try:
                from .code_preview_runtime import serve
            except ImportError:
                from code_preview_runtime import serve
            return serve(self, repo, url)
        if action == 'import' and self.command == 'POST':
            return self.json(200, dict(head=repo.create(archive=self.chunks())))
        if action == 'file':
            path = query.get('path', [''])[0]
            if self.command == 'PUT':
                digest = repo.write(path, self.chunks(), expected=self.headers.get('If-Match'),
                                    executable={'true': True, 'false': False}.get(self.headers.get('X-Executable')))
                return self.json(200, dict(sha256=digest))
            if self.command == 'GET':
                with repo.source(path) as source:
                    digest = hashlib.file_digest(source, 'sha256').hexdigest()
                    source.seek(0)
                    return self.stream(source, size=os.fstat(source.fileno()).st_size, etag=digest)
        body = b''.join(self.chunks())
        if action == 'create' and self.command == 'POST':
            head = repo.create(json.loads(body or b'{}').get('remote'))
            return self.json(200, dict(head=head))
        if action == 'open' and self.command == 'POST':
            payload = json.loads(body)
            value = self.server.projects.scope(repo) if payload.get('passive') else self.server.projects.start(repo, **payload)
            return self.json(200, dict(head=repo.head(), preview_port=value['preview_port']))
        if action == 'model-info' and self.command == 'POST':
            payload = json.loads(body)
            configuration = {'model': payload['model'], 'provider': {payload['provider']: {
                'options': {'apiKey': 'lumen-metadata-only'}}}}
            value = self.server.projects.start(repo, configuration, mode=payload['mode'])
            with self.server.projects.engine_request(value, 'GET', '/config/providers', timeout=30) as response:
                catalogue = json.load(response)
            provider = next((item for item in catalogue['providers'] if item['id'] == payload['provider']), None)
            model = provider and provider['models'].get(payload['model'].removeprefix(payload['provider'] + '/'))
            if not model:
                raise HTTPException(422, 'Dieses Modell ist für die Anbieteranbindung nicht bekannt.')
            return self.json(200, model['api'])
        if action == 'tree' and self.command == 'GET':
            return self.json(200, dict(items=repo.list(query.get('path', [''])[0])))
        if action == 'status' and self.command == 'GET':
            engine = self.server.projects.engines.get(str(repo.root))
            scope = self.server.projects.scope(repo)
            return self.json(200, dict(head=repo.head(), changes=repo.changes(),
                                      mode=scope['mode'], ports=scope['ports'],connect_ports=scope['connect_ports'], preview_port=scope['preview_port'],execution=self.server.projects.execution(repo)))
        if action in ('diff','patch') and self.command=='GET':
            tree=query.get('tree',[None])[0] or repo.tree()
            if query.get('head',[repo.head()])[0]!=repo.head():raise HTTPException(409,'Die gespeicherte Fassung wurde geändert. Bitte erneut prüfen.')
            if action=='patch':
                stream=repo.diff_stream(tree)
                self.streaming=True;self.send_response(200);self.send_header('Content-Type','text/plain; charset=utf-8')
                self.send_header('Content-Disposition','attachment; filename="lumen-project.patch"')
                self.send_header('Connection','close');self.end_headers()
                try:
                    for chunk in stream:self.wfile.write(chunk);self.wfile.flush()
                finally:stream.close()
                return
            try:offset=int(query.get('offset',['0'])[0])
            except ValueError:raise HTTPException(422,'Ungültige Diff-Position.')
            return self.json(200,dict(**repo.diff(tree,offset=offset),tree=tree,head=repo.head()))
        if action == 'jobs':
            if self.command == 'POST' and len(parts) == 4:
                return self.json(200, dict(id=self.server.projects.run(repo, json.loads(body)['command'])))
            if len(parts) == 4:
                return self.json(200, workload_request(self.server.projects.workload(repo),'GET','/jobs'))
            job = self.server.projects.job(repo, parts[4])
            if self.command == 'DELETE':
                self.server.projects.stop(job['process'])
            if len(parts)==6 and parts[5]=='log' and self.command=='GET':
                with job['path'].open('rb') as source:return self.stream(source)
            offset = int(query.get('offset', ['0'])[0])
            if offset < 0:
                raise HTTPException(422, 'Ungültige Ausgabeposition.')
            value=workload_request(job['process'].box,'GET','/jobs/'+job['process'].identity+'?offset='+str(offset))
            output=base64.b64decode(value['output']).decode(errors='replace')
            if value['skipped']:output='[Ältere Prozessausgabe wurde nach dem Speicherbudget verworfen.]\n'+output
            return self.json(200,{**value,'output':output})
        if action == 'apply' and self.command == 'POST':
            payload = json.loads(body)
            return self.json(200, dict(head=repo.apply(payload['head'], payload['tree'])))
        if action == 'engine':
            path = '/' + '/'.join(parts[4:]) + ('?' + url.query if url.query else '')
            if any(k in query for k in ('directory', 'workspace', 'workspaceID')) or not parts[4:]:
                raise HTTPException(422, 'OpenCode verwendet nur dieses Projektverzeichnis.')
            if parts[4] not in ('session', 'permission', 'question'):
                raise HTTPException(404, 'Diese OpenCode-Funktion gehört nicht zum Projekt.')
            if self.command != 'GET':
                value = json.loads(body or b'{}')
                if parts[4] == 'session' and any(key in value for key in ('permission', 'directory', 'tools', 'system', 'command')):
                    raise HTTPException(422, 'Diese Projekteinstellung wird von Lumen verwaltet.')
                if parts[-1] in ('share', 'init'):
                    raise HTTPException(403, 'Dieses Projekt bleibt privat.')
            projects = self.server.projects
            if parts[4:] == ['session']:
                if self.command == 'GET':
                    active = projects.engines.get(str(repo.root))
                    if active and active['process'].poll() is None:
                        projects.remember(repo, active)
                    sessions = [v['info'] for v in projects.sessions(repo).values()]
                    sessions.sort(key=lambda v:v['time']['updated'], reverse=True)
                    limit = int(query.get('limit', [str(len(sessions))])[0])
                    if limit < 0:raise HTTPException(422,'Ungültige Verlaufsposition.')
                    return self.json(200, sessions[:limit])
                if self.command == 'POST':
                    if set(json.loads(body or b'{}')) - {'title'}:
                        raise HTTPException(422,'Ein neues Gespräch beginnt in einem eigenen privaten Profil.')
                    value = projects.start(repo, {}, mode=None, new_profile=True)
                    with projects.engine_request(value,'POST','/session',body or b'{}') as response:
                        session = json.load(response)
                    projects.remember(repo, value, created=session)
                    return self.json(200,session)
            session = parts[5] if parts[4] == 'session' and len(parts)>5 else query.get('session', [''])[0]
            info = projects.session(repo,session)
            active = projects.engines.get(str(repo.root))
            if parts[4] == 'session' and len(parts)==6 and self.command == 'GET':
                if active and active['profile'].name == info['profile'] and active['process'].poll() is None:
                    projects.remember(repo, active)
                return self.json(200,projects.session(repo,session)['info'])
            if active and active['profile'].name != info['profile'] and active.get('busy'):
                raise HTTPException(409,'OpenCode arbeitet noch in einem anderen Gespräch.')
            value = projects.start(repo, {}, mode=None, passive=True, session_id=session)
            if parts[4] in ('permission','question'):
                with projects.engine_request(value,'GET','/'+parts[4]) as response:
                    pending = json.load(response)
                if self.command == 'GET':return self.json(200,pending)
                if len(parts)!=7 or parts[5] not in {v['id'] for v in pending}:
                    raise HTTPException(404,'Diese Rückfrage gehört nicht zu diesem Gespräch.')
            if parts[4] == 'session' and parts[-1] in ('message','prompt_async') and self.command == 'POST':
                value['busy'] = True
            upstream = self.server.projects.engine_request(value, self.command, path, body or None)
            self.send_response(upstream.status)
            self.send_header('Content-Type', upstream.headers.get('Content-Type', 'application/json'))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            with upstream:
                while chunk := upstream.read1(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            if parts[4] == 'session' and parts[-1] in ('message','abort') and self.command == 'POST':
                value['busy'] = False
                projects.remember(repo,value)
            return
        self.json(404, dict(detail='Projektfunktion nicht gefunden.'))

    def handle_route(self):
        try:
            self.route()
        except HTTPException as error:
            if not getattr(self, 'streaming', False):
                self.json(error.status_code, dict(detail=error.detail))
        except FileNotFoundError:
            if not getattr(self,'streaming',False):self.json(404, dict(detail='Projektdatei noch nicht vorhanden.'))
        except urllib.error.HTTPError as error:
            if not getattr(self,'streaming',False):self.json(error.code, dict(detail='Diese Prozessausgabe wird nicht mehr aufbewahrt.' if error.code==410 else 'Die Projektlaufzeit hat die Anfrage abgewiesen.'))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            if not getattr(self, 'streaming', False):
                self.json(500, dict(detail='Der Projektvorgang wurde nicht abgeschlossen.'))

    do_GET = do_HEAD = do_OPTIONS = do_POST = do_PUT = do_PATCH = do_DELETE = handle_route


def main():
    os.umask(0o077)
    root = Path(os.environ['LUMEN_CODE_ROOT'])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    import fcntl
    controller_lock=os.open(root/'.controller.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    fcntl.flock(controller_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    token = runtime_token()
    if len(token) < 32:
        raise RuntimeError('A private runtime token is required')
    server = ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('LUMEN_CODE_RUNTIME_PORT', '8033'))), Handler)
    server.token, server.projects = token, Projects(root)
    server.projects.containers().cleanup()
    import signal
    def shutdown(*_):
        for processes in list(server.projects.git_processes.values()):
            for child in list(processes):code_git.stop(child)
        for engine in list(server.projects.engines.values()):server.projects.stop_engine(engine)
        for box in list(server.projects.boxes.values()):box['container'].terminate()
        server.projects.containers().cleanup()
        raise SystemExit(0)
    signal.signal(signal.SIGTERM,shutdown)
    server.serve_forever()


if __name__ == '__main__':
    main()

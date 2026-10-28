"""One project's builds and dev servers. Contains no container or Lumen credentials."""
import base64
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import threading
try:
    from .code_job_output import Output
    from . import code_evidence
except ImportError:
    from code_job_output import Output
    import code_evidence


class RecordedProcess:
    def __init__(self, code):self.code=code
    def poll(self):return self.code
    def terminate(self):pass
    def wait(self, timeout=None):return self.code


class FinishedPump:
    def is_alive(self):return False
    def join(self):pass


class Jobs:
    def __init__(self, *, settings, launch):
        self.settings = settings
        self.launch = launch
        self.items = {}
        self.lock = threading.RLock()
        self.policy=json.loads(self.settings['LUMEN_CODE_WORKLOAD_POLICY'])
        self.logs=Path(self.settings['LUMEN_CODE_LOG_DIRECTORY'])
        self.logs.mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in self.logs.glob('*.job.json'):
            identity=path.name.removesuffix('.job.json')
            if len(identity)!=32 or any(c not in '0123456789abcdef' for c in identity) or path.is_symlink():continue
            saved=code_evidence.read(path,limit=1024*1024)
            log=self.logs/(identity+'.log')
            if not saved or not log.is_file() or log.is_symlink() or not isinstance(saved.get('command'),str):continue
            proof_path=self.logs/(identity+'.receipt.json')
            proof=code_evidence.read(proof_path) or {}
            code=proof.get('exit_code') if proof.get('state')=='complete' and type(proof.get('exit_code')) is int else 125
            if code==125 and proof.get('state')!='complete':
                code_evidence.save(proof_path,{**proof,'state':'interrupted'})
            size=log.stat().st_size
            self.items[identity]=dict(command=saved['command'],title=saved.get('title'),process=RecordedProcess(code),path=log,
                stream=False,stored=size,total=size,base=0,metadata=len(json.dumps(saved).encode())+1024,exposed=saved.get('exposed',False),pump=FinishedPump())
        self.output=Output(self.logs,self.settings.get('LUMEN_CODE_LOG_BYTES','16777216'),self.items,self.lock)
        self.output.metadata=sum(item['metadata'] for item in self.items.values())
        self.output.room(0)

    def start(self, command, directory, *, stream=False, exposed=False, title=None):
        root = Path(self.settings['LUMEN_CODE_DIRECTORY']).resolve(strict=True)
        cwd = Path(directory).resolve(strict=True)
        if not cwd.is_relative_to(root):raise ValueError('Foreign command directory')
        if not isinstance(command,str):raise ValueError('Invalid command')
        ports,connect=self.policy['ports'],self.policy['connect']
        identity = secrets.token_hex(16)
        path = self.logs/identity
        env = dict(PATH='/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8',
            LUMEN_CODE_DIRECTORY=str(root), LUMEN_CODE_MODE=self.settings['LUMEN_CODE_MODE'],
            LUMEN_CODE_PORTS=json.dumps(ports), LUMEN_CODE_CONNECT_PORTS=json.dumps(connect), PORT=str(ports['PORT']),LUMEN_CODE_RECEIPT=str(self.logs/(identity+'.receipt.json')))
        record=dict(command=command,exposed=exposed,title=title)
        metadata=len(json.dumps(record).encode())+1024
        self.output.reserve(metadata)
        with self.lock:
            path=path.with_suffix('.log');path.touch(mode=0o600)
            code_evidence.save(self.logs/(identity+'.job.json'),record)
            try:
                process=self.launch(command,cwd,env,stream)
            except BaseException:
                self.output.metadata-=metadata;path.unlink(missing_ok=True);path.with_suffix('.job.json').unlink(missing_ok=True);raise
            self.items[identity]=dict(command=command,title=title,process=process,path=path,stream=stream,
                stored=0,total=0,base=0,metadata=metadata,exposed=exposed)
            pipe=process.stderr if stream else process.stdout
            pump=threading.Thread(target=self.output.pump,args=(identity,pipe),daemon=True)
            self.items[identity]['pump']=pump;pump.start()
        return identity

    def stop(self, identity):
        value = self.items[identity]
        process = value['process']
        if process.poll() is not None:
            value['pump'].join();return
        process.terminate()
        try:process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            process.wait()
        value['pump'].join()


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*_):pass

    def route(self):
        self.close_connection=True
        trusted=secrets.compare_digest(self.headers.get('Authorization',''),'Bearer '+self.server.controller_token)
        if not trusted and not secrets.compare_digest(self.headers.get('Authorization',''), 'Bearer '+self.server.token):
            self.send_error(403);return
        parts = self.path.split('?',1)[0].strip('/').split('/')
        try:
            if parts==['policy'] and self.command=='POST':
                if not trusted:self.send_error(403);return
                self.server.jobs.policy=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                value=dict(ready=True)
            elif parts==['retention'] and self.command=='POST':
                if not trusted:self.send_error(403);return
                payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                self.server.jobs.output.prune(payload['cutoff']);value=dict(ready=True)
            if parts == ['stream'] and self.command=='POST':
                payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                identity=self.server.jobs.start(payload['command'],payload['directory'],stream=True)
                process=self.server.jobs.items[identity]['process']
                self.send_response(200);self.send_header('Content-Type','application/octet-stream');self.send_header('X-Lumen-Job',identity);self.send_header('Transfer-Encoding','chunked');self.end_headers()
                try:
                    while chunk:=process.stdout.read(65536):
                        self.wfile.write(format(len(chunk),'x').encode()+b'\r\n'+chunk+b'\r\n');self.wfile.flush()
                    process.wait();self.wfile.write(b'0\r\n\r\n')
                finally:
                    process.stdout.close();self.server.jobs.stop(identity)
                return
            if parts in (['policy'],['retention']) and trusted:pass
            elif parts==['ready']:
                from urllib.parse import urlsplit,parse_qs
                port=int(parse_qs(urlsplit(self.path).query)['port'][0])
                if port not in self.server.jobs.policy['ports'].values():self.send_error(404);return
                with socket.socket() as probe:
                    probe.settimeout(1);value=dict(ready=probe.connect_ex(('127.0.0.1',port))==0)
            elif parts == ['health']:value = dict(ready=True)
            elif parts==['jobs'] and self.command=='GET':
                with self.server.jobs.lock:
                    value=dict(items=[dict(id=identity,command=v['title'] or v['command'],title=v['title'],exit_code=v['process'].poll(),evidence=code_evidence.read(v['path'].with_suffix('.receipt.json'))) for identity,v in self.server.jobs.items.items() ])
            elif parts == ['jobs'] and self.command == 'POST':
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                identity = self.server.jobs.start(payload['command'],payload['directory'],exposed=trusted,title=payload.get('title') if trusted else None)
                value = dict(id=identity)
            elif len(parts)==2 and parts[0]=='jobs' and parts[1] in self.server.jobs.items:
                identity=parts[1];job=self.server.jobs.items[identity]
                if self.command=='DELETE':self.server.jobs.stop(identity)
                from urllib.parse import parse_qs, urlsplit
                offset=int(parse_qs(urlsplit(self.path).query).get('offset',['0'])[0])
                if offset<0:raise ValueError('Negative offset')
                status_only='status' in parse_qs(urlsplit(self.path).query)
                data,following,more,skipped=(b'',offset,False,0) if status_only else self.server.jobs.output.read(identity,offset)
                code=job['process'].poll()
                if code is not None and job['pump'].is_alive() and not status_only:more=True
                value=dict(id=identity,exit_code=code,evidence=code_evidence.read(job['path'].with_suffix('.receipt.json')),output=base64.b64encode(data).decode(),offset=following,more=more,skipped=skipped)
            else:self.send_error(404);return
            raw=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        except KeyError:self.send_error(410,'Process output is no longer retained')
        except (ValueError,TypeError):self.send_error(422)
        except RuntimeError:self.send_error(503,'Process output capacity is occupied')

    def chunks(self):
        if self.headers.get('Transfer-Encoding','').lower()=='chunked':
            while True:
                size=int(self.rfile.readline().split(b';',1)[0],16)
                if not size:
                    while self.rfile.readline() not in (b'\r\n',b''):pass
                    return
                while size:
                    chunk=self.rfile.read(min(size,65536))
                    if not chunk:raise ValueError('Interrupted upload')
                    size-=len(chunk);yield chunk
                if self.rfile.readline()!=b'\r\n':raise ValueError('Invalid upload')
        else:
            size=int(self.headers.get('Content-Length','0'))
            while size:
                chunk=self.rfile.read(min(size,65536))
                if not chunk:raise ValueError('Interrupted upload')
                size-=len(chunk);yield chunk

    do_GET=do_POST=do_DELETE=do_HEAD=do_PUT=do_PATCH=do_OPTIONS=route

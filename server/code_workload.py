"""One project's builds and dev servers. Contains no container or Lumen credentials."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading


class Jobs:
    def __init__(self):
        self.items = {}
        self.lock = threading.RLock()
        self.policy=json.loads(os.environ['LUMEN_CODE_WORKLOAD_POLICY'])
        self.logs = Path('/tmp/lumen-jobs');self.logs.mkdir(mode=0o700, exist_ok=True)

    def start(self, command, directory, *, stream=False):
        root = Path(os.environ['LUMEN_CODE_DIRECTORY']).resolve(strict=True)
        cwd = Path(directory).resolve(strict=True)
        if not cwd.is_relative_to(root):raise ValueError('Foreign command directory')
        if not isinstance(command,str):raise ValueError('Invalid command')
        ports,connect=self.policy['ports'],self.policy['connect']
        identity = secrets.token_hex(16)
        path = self.logs/identity
        env = dict(PATH='/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8',
            LUMEN_CODE_DIRECTORY=str(root), LUMEN_CODE_MODE=os.environ['LUMEN_CODE_MODE'],
            LUMEN_CODE_PORTS=json.dumps(ports), LUMEN_CODE_CONNECT_PORTS=json.dumps(connect), PORT=str(ports['PORT']))
        with self.lock, path.open('wb', buffering=0) as log:
            process = subprocess.Popen([sys.executable, '/runner/code_job.py', '-c', command],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if stream else log, stderr=log, start_new_session=True)
            self.items[identity] = dict(command=command, process=process, path=None if stream else path)
        return identity

    def stop(self, identity):
        value = self.items[identity]
        process = value['process']
        if process.poll() is not None:return
        process.terminate()
        try:process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            process.wait()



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
            elif len(parts)>=2 and parts[0]=='preview':
                from code_preview_runtime import serve
                from urllib.parse import urlsplit
                return serve(self,None,urlsplit(self.path),local_port=int(parts[1]))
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
            if parts==['policy'] and trusted:pass
            elif parts == ['health']:value = dict(ready=True)
            elif parts == ['jobs'] and self.command == 'POST':
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                identity = self.server.jobs.start(payload['command'],payload['directory'])
                value = dict(id=identity)
            elif len(parts)==2 and parts[0]=='jobs' and parts[1] in self.server.jobs.items:
                identity=parts[1];job=self.server.jobs.items[identity]
                if self.command=='DELETE':self.server.jobs.stop(identity)
                from urllib.parse import parse_qs, urlsplit
                offset=int(parse_qs(urlsplit(self.path).query).get('offset',['0'])[0])
                if offset<0:raise ValueError('Negative offset')
                if job['path'] is None:
                    value=dict(id=identity,exit_code=job['process'].poll(),output='',offset=0,more=False)
                else:
                    with job['path'].open('rb') as log:
                        log.seek(offset);output=log.read(65536)
                        value=dict(id=identity,exit_code=job['process'].poll(),output=base64.b64encode(output).decode(),offset=log.tell(),more=log.tell()<os.fstat(log.fileno()).st_size)
            else:self.send_error(404);return
            raw=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        except (KeyError,ValueError,TypeError):self.send_error(422)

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


if __name__ == '__main__':
    os.umask(0o077)
    server=ThreadingHTTPServer(('0.0.0.0',8034),Handler)
    server.token=os.environ['LUMEN_CODE_WORKLOAD_TOKEN'];server.controller_token=os.environ['LUMEN_CODE_WORKLOAD_CONTROLLER_TOKEN'];server.jobs=Jobs()
    def stop(*_):
        for identity in list(server.jobs.items):server.jobs.stop(identity)
        sys.exit(0)
    signal.signal(signal.SIGTERM,stop)
    server.serve_forever()

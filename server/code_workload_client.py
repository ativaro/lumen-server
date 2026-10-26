"""Controller-side process handles and project-local broker relays."""
import base64
import json
import select
import socket
import socketserver
import subprocess
import threading
import time
import urllib.request
from urllib.error import URLError


def request(box, method, path, value=None, *, trusted=False):
    req=urllib.request.Request('http://'+box['container'].address+':8034'+path,
        method=method,data=json.dumps(value).encode() if value is not None else None,
        headers={'Authorization':'Bearer '+box['controller_token' if trusted else 'token'],'Content-Type':'application/json'})
    with urllib.request.urlopen(req, timeout=30) as response:return json.load(response)


class Process:
    def __init__(self, box, identity, log, *, close_log=False):
        self.box,self.identity,self.log=box,identity,log
        self.close_log=close_log
        self.offset=0;self.code=None;self.more=False;self.lock=threading.Lock()

    def poll(self):
        with self.lock:
            if self.code is not None:return self.code
            value=request(self.box,'GET','/jobs/'+self.identity+'?offset='+str(self.offset))
            self.more=value['more'];self.offset=value['offset'];self.log.write(base64.b64decode(value['output']));self.log.flush()
            if not value['more']:
                self.code=value['exit_code']
                if self.code is not None and self.close_log:self.log.close()
            return self.code

    def terminate(self):
        request(self.box,'DELETE','/jobs/'+self.identity)

    kill=terminate

    def wait(self,timeout=None):
        deadline=time.monotonic()+timeout if timeout is not None else float('inf')
        while (code:=self.poll()) is None:
            if time.monotonic()>deadline:raise subprocess.TimeoutExpired(self.identity,timeout)
            if not self.more:time.sleep(.1)
        return code


class Relay(socketserver.ThreadingTCPServer):
    allow_reuse_address=True
    daemon_threads=True

    def __init__(self,address,target):
        class Handler(socketserver.BaseRequestHandler):
            def handle(handler):
                with socket.create_connection(target) as upstream:
                    sockets=[handler.request,upstream]
                    while True:
                        ready,_,_=select.select(sockets,[],[],1)
                        for source in ready:
                            data=source.recv(65536)
                            if not data:return
                            sockets[1 if source is sockets[0] else 0].sendall(data)
        super().__init__(address,Handler)
        threading.Thread(target=self.serve_forever,daemon=True).start()

    def close(self):
        self.shutdown();self.server_close()

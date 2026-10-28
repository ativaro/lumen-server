"""Process handles for the authenticated external execution broker."""
import base64
import json
import subprocess
import threading
import time
import urllib.request
from urllib.error import HTTPError


def request(box, method, path, value=None, *, trusted=False):
    req=urllib.request.Request('http://'+box['service'].address+':'+str(box['port'])+path,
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
            query='?status=1' if self.log is None else '?offset='+str(self.offset)
            try:value=request(self.box,'GET','/jobs/'+self.identity+query)
            except HTTPError as error:
                if error.code not in (404,410):raise
                error.close();self.code=125;return self.code
            self.more=value['more'];self.offset=value['offset']
            if self.log is not None:
                if value['skipped']:self.log.write(b'[Older process output rotated by the storage budget.]\n')
                self.log.write(base64.b64decode(value['output']));self.log.flush()
            if not value['more']:
                self.code=value['exit_code']
                if self.code is not None and self.close_log and self.log is not None:self.log.close()
            return self.code

    def terminate(self):
        if self.code is not None:return
        try:request(self.box,'DELETE','/jobs/'+self.identity)
        except HTTPError as error:
            if error.code not in (404,410):raise
            error.close();self.code=125

    kill=terminate

    def wait(self,timeout=None):
        deadline=time.monotonic()+timeout if timeout is not None else float('inf')
        while (code:=self.poll()) is None:
            if time.monotonic()>deadline:raise subprocess.TimeoutExpired(self.identity,timeout)
            if not self.more:time.sleep(.1)
        return code

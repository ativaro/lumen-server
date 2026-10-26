#!/usr/local/bin/python
"""OpenCode's shell delegates only to the explicitly configured external target."""
import base64
import json
import os
import signal
import sys
import time
import urllib.request


def request(method,path,value=None):
    req=urllib.request.Request(os.environ['LUMEN_CODE_WORKLOAD_URL']+path,
        data=json.dumps(value).encode() if value is not None else None,method=method,
        headers={'Authorization':'Bearer '+os.environ['LUMEN_CODE_WORKLOAD_TOKEN'],'Content-Type':'application/json'})
    with urllib.request.urlopen(req) as response:return json.load(response)


def main():
    if len(sys.argv)!=3 or sys.argv[1]!='-c':raise ValueError('Expected shell command')
    if not os.environ.get('LUMEN_CODE_WORKLOAD_URL'):
        print('Kein Build- und Testziel eingerichtet. Projektdateien können weiter bearbeitet werden.',file=sys.stderr)
        return 126
    def interrupted(*_):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    value=request('POST','/jobs',dict(command=sys.argv[2],directory=os.getcwd(),
        ports=json.loads(os.environ['LUMEN_CODE_PORTS']),connect=json.loads(os.environ.get('LUMEN_CODE_CONNECT_PORTS','[]'))))
    path='/jobs/'+value['id'];offset=0
    try:
        while True:
            value=request('GET',path+'?offset='+str(offset));offset=value['offset']
            if value['skipped']:sys.stdout.buffer.write(b'[Older process output rotated by the storage budget.]\n')
            sys.stdout.buffer.write(base64.b64decode(value['output']));sys.stdout.buffer.flush()
            if value['exit_code'] is not None and not value['more']:return value['exit_code']
            time.sleep(.1)
    finally:request('DELETE',path)


if __name__=='__main__':
    try:sys.exit(main())
    except KeyboardInterrupt:sys.exit(130)

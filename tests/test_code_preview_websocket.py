"""The private runtime reaches a live preview socket only through the selected target."""
from http.server import ThreadingHTTPServer
import shlex
import sys
import threading
import time

import httpx
import pytest
from websockets.exceptions import WebSocketException

from server import code_runner
from test_code_external_execution import ssh_target  # noqa: F401


def test_preview_socket_over_real_selected_ssh_target(ssh_target, monkeypatch):
    repo = ssh_target
    (repo.root/'.ready').write_text('test')
    (repo.working/'echo.py').write_text('''import os
from websockets.sync.server import serve
def echo(socket):
    for message in socket: socket.send(message)
with serve(echo, '127.0.0.1', int(os.environ['PORT'])) as server: server.serve_forever()
''')
    projects = code_runner.Projects(repo.root.parents[1])
    server = ThreadingHTTPServer(('127.0.0.1', 0), code_runner.Handler)
    server.projects, server.token = projects, 's'*40
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url='http://127.0.0.1:'+str(server.server_port),
                          headers={'Authorization': 'Bearer '+server.token}) as http:
            base = '/projects/'+repo.root.parent.name+'/'+repo.root.name
            assert http.get(base+'/preview-socket').status_code == 409
            job = projects.run(repo, shlex.join([sys.executable, 'echo.py']))
            from websockets.sync.client import connect
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                response = http.get(base+'/preview-socket')
                if response.status_code == 200:
                    try:
                        with connect('ws://127.0.0.1:'+str(response.json()['port']), proxy=None, open_timeout=1) as socket:
                            socket.send('via SSH')
                            assert socket.recv() == 'via SSH'
                            break
                    except (OSError, WebSocketException, TimeoutError): pass
                time.sleep(.1)
            else: pytest.fail('Selected SSH preview did not become ready: '+projects.job(repo, job)['path'].read_text())
            assert http.get(base+'/preview-socket', headers={'Authorization': 'Bearer wrong'}).status_code == 403
            (repo.root/'.execution.json').unlink()
            assert http.get(base+'/preview-socket').status_code == 409
    finally:
        for jobs in projects.jobs.values():
            for job in jobs.values(): projects.stop(job['process'])
        for box in projects.boxes.values(): box['service'].terminate()
        server.shutdown(); server.server_close(); thread.join(timeout=5)

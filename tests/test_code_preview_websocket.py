"""The private runtime reaches a live preview socket only through the selected target."""
import shlex
import socket as net
import sys
import time

import httpx
import pytest
from websockets.exceptions import WebSocketException

from code_runtime_native import runtime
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
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN', 's'*40)
    with net.socket() as probe:
        probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
    with runtime(repo.root.parents[1], port=port) as projects:
        http = projects.client
        if True:
            base = '/projects/'+repo.root.parent.name+'/'+repo.root.name
            assert http.get(base+'/preview-socket').status_code == 409
            job = http.post(base+'/jobs', json={'command': shlex.join([sys.executable, 'echo.py'])}).json()['id']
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
            else: pytest.fail('Selected SSH preview did not become ready: '+http.get(base+'/jobs/'+job).text)
            assert httpx.get(str(http.base_url)+base+'/preview-socket', headers={'Authorization': 'Bearer wrong'}).status_code == 403
            (repo.root/'.execution.json').unlink()
            assert http.get(base+'/preview-socket').status_code == 409

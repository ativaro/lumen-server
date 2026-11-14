"""The private runtime serves static and live previews from the selected execution target."""
import socket
import time

from code_runtime_native import runtime
from test_code_external_execution import ssh_target  # noqa: F401


def test_real_ssh_http_preview_and_static_files(ssh_target, monkeypatch):
    repo=ssh_target
    (repo.root/'.ready').write_text('test')
    (repo.working/'index.html').write_text('<h1>Built remotely</h1>')
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN','s'*40)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    with runtime(repo.root.parents[1],port=port) as projects:
        http=projects.client
        base='/projects/'+repo.root.parent.name+'/'+repo.root.name
        assert http.get(base+'/preview/index.html').text=='<h1>Built remotely</h1>'
        waiting=http.get(base+'/preview-live/')
        assert waiting.status_code==409,waiting.text
        job=http.post(base+'/jobs',json={'command':'python3 -m http.server "$PORT" --bind 127.0.0.1'}).json()['id']
        try:
            deadline=time.monotonic()+8
            while time.monotonic()<deadline:
                result=http.get(base+'/preview-live/')
                if result.status_code==200:break
                time.sleep(.1)
            assert result.status_code==200,result.text
            assert '<h1>Built remotely</h1>' in result.text
            # The private SSH forwarding stays on a local port of the runtime.
            forwarded=http.get(base+'/preview-socket').json()['port']
            with socket.socket() as local:
                assert local.connect_ex(('127.0.0.1',forwarded))==0
        finally:
            assert http.delete(base+'/jobs/'+job).json()['exit_code'] is not None

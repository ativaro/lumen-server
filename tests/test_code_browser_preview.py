"""The private runtime serves static and live previews from the selected execution target."""
from http.server import ThreadingHTTPServer
import threading
import time

import httpx

from server import code_runner
from test_code_external_execution import ssh_target  # noqa: F401


def test_real_ssh_http_preview_and_static_files(ssh_target):
    repo=ssh_target
    (repo.root/'.ready').write_text('test')
    (repo.working/'index.html').write_text('<h1>Built remotely</h1>')
    projects=code_runner.Projects(repo.root.parents[1])
    server=ThreadingHTTPServer(('127.0.0.1',0),code_runner.Handler)
    server.projects=projects
    server.token='s'*40
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    with httpx.Client(base_url='http://127.0.0.1:'+str(server.server_port),headers={'Authorization':'Bearer '+server.token}) as http:
        base='/projects/'+repo.root.parent.name+'/'+repo.root.name
        assert http.get(base+'/preview/index.html').text=='<h1>Built remotely</h1>'
        job=projects.run(repo,'python3 -m http.server "$PORT" --bind 127.0.0.1')
        try:
            deadline=time.monotonic()+8
            while time.monotonic()<deadline:
                result=http.get(base+'/preview-live/')
                if result.status_code==200:break
                time.sleep(.1)
            assert result.status_code==200,result.text
            assert '<h1>Built remotely</h1>' in result.text
            box=projects.job(repo,job)['process'].box
            assert box['service'].tunnels
        finally:
            projects.stop(projects.job(repo,job)['process'])
            for box in projects.boxes.values():box['service'].terminate()
    server.shutdown();server.server_close();thread.join()

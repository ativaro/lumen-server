import json
import threading
import time
from http.server import ThreadingHTTPServer
from uuid import uuid4
from server import code_runner
from server.code_runtime_auth import token
from test_auth import account
from test_code_external_execution import ssh_target


def test_parallel_copies_have_independent_processes_branches_and_conflict_safe_merge(isolated_database,ssh_target,monkeypatch,tmp_path):
    client,user=account();foreign,_=account()
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN','synthetic-parallel-runtime-key-1234567890')
    path=tmp_path/'targets.json';targets=json.loads(path.read_text());targets['builder']['owners']=[str(user['id'])];path.write_text(json.dumps(targets))
    projects=code_runner.Projects(tmp_path/'code')
    server=ThreadingHTTPServer(('127.0.0.1',8033),code_runner.Handler);server.projects,server.token=projects,token()
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    def wait(base,job):
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            value=client.get(base+'/jobs/'+job).json()
            if value['exit_code'] is not None:return value
            time.sleep(.03)
        raise AssertionError('Synthetic command did not complete')
    try:
        entry=client.post('/api/code-library',json={'kind':'code','title':'Parallel source'}).json()
        base='/api/code-library/'+entry['id']+'/runtime'
        assert client.post(base+'/create',json={'entry_revision':1}).status_code==200
        assert client.post(base+'/execution',json={'target':'builder'}).status_code==200
        assert client.put(base+'/file?path=shared.txt',content=b'base').status_code==200
        body=dict(title='Independent correction',branch='lumen/parallel',operation_id=str(uuid4()))
        response=client.post(base+'/fork',json=body)
        assert response.status_code==200,response.text
        child=response.json();other='/api/code-library/'+child['id']+'/runtime'
        assert client.post(base+'/fork',json=body).json()['id']==child['id']
        assert client.get(other+'/parallel').json()['source']['id']==entry['id']
        assert client.get(base+'/parallel').json()['children'][0]['id']==child['id']
        assert foreign.get(other+'/parallel').status_code in (403,404)
        source_job=client.post(base+'/jobs',json={'command':'sleep 0.3; printf original > independent.txt'}).json()['id']
        child_job=client.post(other+'/jobs',json={'command':'sleep 0.2; printf child > shared.txt'}).json()['id']
        assert wait(base,source_job)['exit_code']==0
        assert wait(other,child_job)['exit_code']==0
        assert client.get(base+'/file?path=shared.txt').content==b'base'
        assert client.get(other+'/file?path=shared.txt').content==b'child'
        assert client.get(other+'/file?path=independent.txt').status_code==404
        result=client.post(base+'/merge-fork',json={'other':child['id']})
        assert result.status_code==200,result.text
        assert result.json()['merged']
        assert client.get(base+'/file?path=shared.txt').content==b'child'
        assert client.get(base+'/file?path=independent.txt').content==b'original'
        before=client.get(base+'/file?path=shared.txt')
        assert client.put(base+'/file?path=shared.txt',content=b'local correction',headers={'If-Match':before.headers['etag']}).status_code==200
        before=client.get(other+'/file?path=shared.txt')
        assert client.put(other+'/file?path=shared.txt',content=b'other correction',headers={'If-Match':before.headers['etag']}).status_code==200
        conflict=client.post(base+'/merge-fork',json={'other':child['id']}).json()
        assert not conflict['merged'] and 'shared.txt' in conflict['conflicts']
        assert client.get(base+'/file?path=shared.txt').content==b'local correction'
        assert (projects.project(str(user['id']),child['id']).working/'.git/HEAD').read_text().strip()=='ref: refs/heads/lumen/parallel'
    finally:
        for box in list(projects.boxes.values()):box['service'].terminate()
        server.shutdown();server.server_close();thread.join(timeout=5)

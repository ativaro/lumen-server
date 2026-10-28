import json
import subprocess
import threading
import time
from http.server import ThreadingHTTPServer

from server import code_runner
from server.code_runtime_auth import token
from test_auth import account
from test_code_external_execution import ssh_target


def test_git_api_uses_actual_ssh_and_preserves_authority(isolated_database, ssh_target, monkeypatch, tmp_path):
    client,user=account();foreign,_=account()
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN','synthetic-git-runtime-key-1234567890')
    targets_file=tmp_path/'targets.json'
    targets=json.loads(targets_file.read_text())
    targets['builder']['owners']=[str(user['id'])]
    targets_file.write_text(json.dumps(targets))
    projects=code_runner.Projects(tmp_path/'code')
    server=ThreadingHTTPServer(('127.0.0.1',8033),code_runner.Handler)
    server.projects,server.token=projects,token()
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        entry=client.post('/api/code-library',json={'kind':'code','title':'Git integration'}).json()
        base='/api/code-library/'+entry['id']+'/runtime'
        response=client.post(base+'/create',json={'entry_revision':entry['revision']})
        assert response.status_code==200,response.text
        assert client.post(base+'/execution',json={'target':'builder'}).status_code==200
        assert foreign.post(base+'/git',json={'operation':'inspect'}).status_code in (403,404)
        assert client.post(base+'/git',json={'operation':'reset'}).status_code==422

        def run(body):
            response=client.post(base+'/git',json=body)
            assert response.status_code==200,response.text
            identity=response.json()['id'];deadline=time.monotonic()+15
            while time.monotonic()<deadline:
                result=client.get(base+'/jobs/'+identity).json()
                if result['exit_code'] is not None:
                    assert result['exit_code']==0,result
                    return json.loads(result['output'])
                time.sleep(.05)
            raise AssertionError('Git SSH job did not finish')

        assert run({'operation':'inspect'})=={'available':False}
        result=run({'operation':'branch','branch':'lumen/actual-ssh','expected_head':''})
        assert result['branch']=='lumen/actual-ssh'
        repo=projects.project(str(user['id']),entry['id'])
        assert (repo.working/'.git/HEAD').read_text().strip()=='ref: refs/heads/lumen/actual-ssh'
        assert client.put(base+'/file?path=verified.txt',content=b'reviewed through the API\n').status_code==200
        review=run({'operation':'review'})
        commit=run({'operation':'commit','branch':review['branch'],'expected_head':review['head'],'tree':review['tree'],'message':'Verified API change'})
        remote=tmp_path/'upstream.git'
        subprocess.run(['git','init','--bare',str(remote)],check=True,capture_output=True)
        subprocess.run(['git','-C',str(repo.working),'remote','add','origin',str(remote)],check=True,capture_output=True)
        prepared=run({'operation':'prepare_push'})['push']
        push={'operation':'push','branch':prepared['branch'],'expected_head':prepared['head'],'remote':prepared['remote'],'remote_head':prepared['remote_head']}
        assert run(push)['pushed']
        assert run(push)['already_pushed']
        remote_head=subprocess.check_output(['git','--git-dir='+str(remote),'rev-parse','refs/heads/lumen/actual-ssh'],text=True).strip()
        assert remote_head==commit['head']
        assert subprocess.check_output(['git','--git-dir='+str(remote),'show',remote_head+':verified.txt'])==b'reviewed through the API\n'
        listing=client.get(base+'/jobs').json()['items']
        assert {'Git · Repository prüfen','Git · Arbeitsbranch erstellen','Git · Commit erstellen','Git · Push ausführen'}<={row['title'] for row in listing}
        assert all(row['command']==row['title'] for row in listing)
    finally:
        for box in list(projects.boxes.values()):box['service'].terminate()
        server.shutdown();server.server_close();thread.join(timeout=5)

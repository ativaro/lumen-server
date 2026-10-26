"""Run the trusted controller against sibling containers with Docker RuntimeDefault."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from http.server import ThreadingHTTPServer
import threading
import urllib.request
import urllib.error
from uuid import uuid4
import sys

sys.path.insert(0, '/runner')


@unittest.skipUnless(os.getenv('LUMEN_CODE_RUNTIME_TEST') == '1', 'requires isolated runtime image')
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        from code_runner import Projects, free_port
        self.temporary = tempfile.TemporaryDirectory(dir=os.environ['LUMEN_CODE_ROOT'])
        self.projects = Projects(Path(self.temporary.name))
        self.repo = self.projects.project(str(uuid4()), str(uuid4()))
        self.repo.create()
        self.port = free_port()

    def tearDown(self):
        if self.projects.control and self.projects.control.backend=='kubernetes':
            for engine in self.projects.engines.values():
                process=engine['process'];info=process.control.api('GET',process.control.pods()+'/'+process.name,missing=True)
                for state in (info or {}).get('status',{}).get('containerStatuses',[]):
                    value=state.get('state',{}).get('terminated')
                    if value:print('Engine termination:',value.get('reason'),value.get('exitCode'),flush=True)
        for jobs in self.projects.jobs.values():
            for job in jobs.values():
                self.projects.stop(job['process'])
        for value in self.projects.engines.values():
            value['process'].terminate()
            value['process'].wait(timeout=10)
        for box in self.projects.boxes.values():box['container'].terminate()
        if self.projects.control:self.projects.control.cleanup()
        self.temporary.cleanup()

    def shell(self, command, mode='build'):
        import io
        from types import SimpleNamespace
        from code_workload_client import Process, request
        box=self.projects.workload(self.repo,mode=mode)
        value=request(box,'POST','/jobs',dict(command=command,directory=str(self.repo.working),
            ports={'PORT':self.port},connect=self.projects.scope(self.repo)['connect_ports']))
        output=io.BytesIO();process=Process(box,value['id'],output)
        code=process.wait(timeout=90)
        return SimpleNamespace(returncode=code,stdout=output.getvalue().decode(errors='replace'),stderr='')

    def test_workload_shell_cannot_expand_its_controller_network_policy(self):
        from code_workload_client import request
        box=self.projects.workload(self.repo)
        with self.assertRaises(urllib.error.HTTPError) as denied:
            request(box,'POST','/policy',{'ports':{'PORT':8033},'connect':[8033]})
        self.assertEqual(denied.exception.code,403);denied.exception.close()
        # Extra fields on a shell request cannot change the policy selected by the controller.
        value=request(box,'POST','/jobs',dict(command="python -c 'import os;assert os.environ[\"PORT\"]!=\"8033\"'",
            directory=str(self.repo.working),ports={'PORT':8033},connect=[8033]))
        import io
        from code_workload_client import Process
        output=io.BytesIO()
        self.assertEqual(Process(box,value['id'],output).wait(timeout=10),0,output.getvalue())

    def test_stop_includes_daemonized_children_without_stopping_other_jobs(self):
        import time
        self.repo.write('daemon.py',[b'import os,time\npid=os.fork()\nif pid:os._exit(0)\nos.setsid()\nwhile True:\n open("heartbeat","w").write(str(time.monotonic()))\n time.sleep(.05)\n'],expected=None)
        identity=self.projects.run(self.repo,'python daemon.py')
        separate=self.projects.run(self.repo,'sleep 60')
        job=self.projects.job(self.repo,identity)
        deadline=time.monotonic()+5
        while not (self.repo.working/'heartbeat').exists() and time.monotonic()<deadline:time.sleep(.05)
        self.assertTrue((self.repo.working/'heartbeat').exists())
        self.assertIsNone(job['process'].poll())
        self.projects.stop(job['process'])
        before=(self.repo.working/'heartbeat').read_bytes();time.sleep(.2)
        self.assertEqual((self.repo.working/'heartbeat').read_bytes(),before)
        self.assertIsNone(self.projects.job(self.repo,separate)['process'].poll())

    def test_noisy_output_uses_one_bounded_pvc_spool_and_retains_running_jobs(self):
        import time
        from code_workload_client import request
        previous=os.environ.get('LUMEN_CODE_LOG_BYTES')
        os.environ['LUMEN_CODE_LOG_BYTES']='65536'
        try:
            identity=self.projects.run(self.repo,"python -u -c 'import sys; exec(\"while True: sys.stdout.write(\\\"noise\\\"*2000);sys.stdout.flush()\")'")
            job=self.projects.job(self.repo,identity);box=job['process'].box
            deadline=time.monotonic()+5
            while True:
                value=request(box,'GET','/jobs/'+identity+'?offset=0')
                if value['skipped']>0:break
                if time.monotonic()>deadline:self.fail('Output was not rotated')
                time.sleep(.05)
            self.projects.stop(job['process'])
            files=list((self.repo.root/'jobs'/'build').glob('*.log'))
            self.assertEqual(files,[job['path']])
            self.assertLessEqual(sum(path.stat().st_size for path in files),65536)
            self.assertTrue(job['path'].is_relative_to(self.repo.root))
            with self.assertRaises(urllib.error.HTTPError) as denied:request(box,'POST','/retention',{'cutoff':time.time()+1})
            self.assertEqual(denied.exception.code,403);denied.exception.close()
            request(box,'POST','/retention',{'cutoff':time.time()+1},trusted=True)
            self.assertFalse(job['path'].exists())
        finally:
            if previous is None:os.environ.pop('LUMEN_CODE_LOG_BYTES',None)
            else:os.environ['LUMEN_CODE_LOG_BYTES']=previous

    def test_git_binary_assets_and_apply(self):
        head = self.repo.head()
        self.repo.write('assets/test.bin', [bytes(range(256)) * 4096], expected=None)
        self.assertEqual(self.repo.head(), head)
        self.assertNotEqual(self.repo.apply(head), head)

    def test_full_app_snapshot_is_deterministic_and_independent_from_private_edits(self):
        import hashlib, io, tarfile
        self.repo.write('.gitignore', [b'dist\n'], expected=None)
        self.repo.write('dist/index.html', [b'<script src="/main.js"></script>'], expected=None)
        self.repo.write('dist/main.js', [b'console.log("full app")'], expected=None)
        first = b''.join(self.projects.archive(self.repo, 'dist'))
        second = b''.join(self.projects.archive(self.repo, 'dist'))
        self.assertEqual(hashlib.sha256(first).digest(), hashlib.sha256(second).digest())
        with tarfile.open(fileobj=io.BytesIO(first)) as archive:
            self.assertIn('./main.js', archive.getnames())
        saved = self.projects.project(self.repo.root.parent.name, str(uuid4()))
        saved.create(archive=self.projects.archive(self.repo, 'dist'))
        self.repo.write('dist/main.js', [b'private change'], expected=hashlib.sha256(b'console.log("full app")').hexdigest())
        self.assertEqual(saved.read('main.js'), b'console.log("full app")')

    def test_shell_has_no_engine_profile_or_server_access(self):
        (self.repo.root / 'home').mkdir()
        (self.repo.root / 'home/secret').write_text('private')
        result = self.shell("python - <<'PY'\nimport os,socket\nfrom pathlib import Path\nassert 'OPENCODE_CONFIG_CONTENT' not in os.environ\ntry: Path('../home/secret').read_text()\nexcept (PermissionError,FileNotFoundError): pass\nelse: raise AssertionError('engine profile visible')\ns=socket.socket()\ntry: s.connect(('127.0.0.1',8033))\nexcept (PermissionError,FileNotFoundError): pass\nelse: raise AssertionError('runtime API reachable')\nprint('isolated')\nPY")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('isolated', result.stdout)

    def test_plan_cannot_change_files(self):
        self.repo.write('example.txt', [b'original'], expected=None)
        read = self.shell('cat example.txt', mode='plan')
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(read.stdout, 'original')
        result = self.shell('echo overwritten > example.txt', mode='plan')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.repo.read('example.txt'), b'original')

    def test_real_npm_install_and_test(self):
        self.repo.write('package.json', [json.dumps({'private': True, 'scripts': {
            'test': "node -e \"if (!require('is-number')(42)) process.exit(1)\""}}).encode()], expected=None)
        result = self.shell('npm install --ignore-scripts --no-audit --no-fund is-number@7.0.0 && npm test')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.repo.working / 'package-lock.json').is_file())

    def test_full_stack_services_get_private_ports_and_preview_routes(self):
        import time
        from code_runner import Handler
        ports = self.projects.ports(self.repo, ['API_PORT', 'EVENTS_PORT'])
        self.assertEqual(len(set(ports.values())), 3)
        foreign = self.projects.project(self.repo.root.parent.name, str(uuid4()))
        foreign.create()
        other_port = self.projects.scope(foreign)['preview_port']
        self.assertNotIn(other_port, ports.values())
        self.repo.write('index.html', [b'Complete API fixture'], expected=None)
        self.projects.run(self.repo, 'python -m http.server "$API_PORT" --bind 127.0.0.1')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.projects, server.token = self.projects, 'synthetic-private-service-test-token'
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        url = 'http://127.0.0.1:' + str(server.server_port) + '/projects/' + self.repo.root.parent.name + '/' + self.repo.root.name + '/preview/_lumen/services/API_PORT/index.html'
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    with urllib.request.urlopen(urllib.request.Request(url, headers={'Authorization': 'Bearer ' + server.token}), timeout=2) as response:
                        self.assertEqual(response.read(), b'Complete API fixture')
                    from code_workload_client import request
                    self.assertTrue(request(self.projects.workload(self.repo),'GET','/ready?port='+str(ports['API_PORT']))['ready'])
                    break
                except urllib.error.HTTPError:
                    if time.monotonic() > deadline: raise
                    time.sleep(.1)
            command = '''python - <<'PY'
import socket,urllib.request,os
assert urllib.request.urlopen('http://127.0.0.1:'+os.environ['API_PORT']+'/index.html').read()==b'Complete API fixture'
try: socket.create_connection(('127.0.0.1',FOREIGN_PORT),timeout=1)
except PermissionError: print('separate services, isolated project')
else: raise AssertionError('foreign port reachable')
PY'''.replace('FOREIGN_PORT', str(other_port))
            identity = self.projects.run(self.repo, command)
            job = self.projects.job(self.repo, identity)
            self.assertEqual(job['process'].wait(timeout=15), 0, job['path'].read_text())
            self.assertIn('separate services, isolated project', job['path'].read_text())
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=5)

    def test_native_engine_session_persists(self):
        engine = self.projects.start(self.repo, {'permission': {'*': 'allow'}})
        with self.projects.engine_request(engine, 'POST', '/session', b'{"title":"Runtime test"}', timeout=20) as response:
            session = json.load(response)
        with self.projects.engine_request(engine, 'GET', '/session/' + session['id'], timeout=20) as response:
            self.assertEqual(json.load(response)['title'], 'Runtime test')
        engine['process'].terminate()
        engine['process'].wait()
        restarted = self.projects.start(self.repo, {'permission': {'*': 'allow'}})
        with self.projects.engine_request(restarted, 'GET', '/session/' + session['id'], timeout=20) as response:
            self.assertEqual(json.load(response)['id'], session['id'])

    def test_native_opencode_shell_uses_the_project_boundary(self):
        (self.repo.root / 'home').mkdir(exist_ok=True)
        (self.repo.root / 'home/secret').write_text('engine-private')
        engine = self.projects.start(self.repo, {'permission': {'*': 'allow'}})
        with self.projects.engine_request(engine, 'POST', '/session', b'{}', timeout=20) as response:
            session = json.load(response)
        command = "node -e \"if(process.env.OPENCODE_CONFIG_CONTENT)process.exit(1);try{require('fs').readFileSync('../home/secret');process.exit(2)}catch{};console.log('native-shell-isolated')\""
        payload = json.dumps(dict(agent='build', command=command,
                                  model=dict(providerID='opencode', modelID='mimo-v2.6-flash-free'))).encode()
        with self.projects.engine_request(engine, 'POST', '/session/' + session['id'] + '/shell', payload, timeout=30) as response:
            result = json.load(response)
        outputs = [part['state'].get('output', '') for part in result['parts'] if part['type'] == 'tool']
        self.assertIn('native-shell-isolated', '\n'.join(outputs))

    def test_explicit_outbound_tcp_port_works_without_opening_other_projects(self):
        from http.server import BaseHTTPRequestHandler
        from code_runner import Projects
        class External(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def do_GET(self):
                self.send_response(200);self.end_headers();self.wfile.write(b'external-service')
        server=ThreadingHTTPServer(('127.0.0.1',0),External)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.projects.scope(self.repo)
        try:
            port=server.server_port
            command='curl --silent --fail --max-time 3 http://127.0.0.1:'+str(port)
            self.assertNotEqual(self.shell(command).returncode,0)
            self.projects.ports(self.repo,[],[port])
            box=self.projects.workload(self.repo)
            from code_workload_client import Relay
            with __import__('socket').socket(__import__('socket').AF_INET,__import__('socket').SOCK_DGRAM) as route:
                route.connect((box['container'].address,8034));gateway=route.getsockname()[0]
            relay=Relay((gateway,port),('127.0.0.1',port))
            try:self.assertEqual(self.shell(command.replace('127.0.0.1',gateway)).stdout,'external-service')
            finally:relay.close()
            foreign=self.projects.project(str(uuid4()),str(uuid4()));foreign.create()
            self.assertNotIn(self.projects.scope(foreign)['preview_port'],self.projects.connect_ports)
            with self.assertRaises(Exception):self.projects.ports(self.repo,[],[self.projects.scope(foreign)['preview_port']])
            for protected in (8000,8033):
                with self.assertRaises(Exception):self.projects.ports(self.repo,[],[protected])
            restored=Projects(self.temporary.name)
            try:
                self.assertIn(port,restored.scope(restored.project(self.repo.root.parent.name,self.repo.root.name))['connect_ports'])
                self.assertIn(port,restored.connect_ports)
            finally:pass
        finally:
            server.shutdown();server.server_close();thread.join()

    def test_proc_magic_links_cannot_mutate_other_project_metadata(self):
        other=self.projects.project(str(uuid4()),str(uuid4()));other.create()
        private=other.working/'private.txt';private.write_text('other project data');private.chmod(0o600)
        identity=self.projects.run(other,'sleep 60')
        process=self.projects.jobs[str(other.root)][identity]['process']
        result=self.shell('chmod 777 /proc/'+str(1)+'/root'+str(private))
        self.assertNotEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(private.stat().st_mode&0o777,0o600)

    def test_native_read_cannot_follow_a_working_link_into_engine_private_files(self):
        from http.server import BaseHTTPRequestHandler
        earlier=self.projects.start(self.repo,{},new_profile=True)
        private=earlier['profile']/'canary.txt';private.write_text('synthetic-engine-private-canary')
        (self.repo.working/'link').symlink_to(earlier['profile'],target_is_directory=True)
        requests=[]
        class Provider(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def do_POST(handler):
                value=json.loads(handler.rfile.read(int(handler.headers['Content-Length'])));requests.append(value)
                done=any(m['role']=='tool' for m in value['messages'])
                delta={'content':'Done'} if done else {'tool_calls':[{'index':0,'id':'call_read','type':'function','function':{'name':'read','arguments':json.dumps({'filePath':str(self.repo.working/'link/canary.txt')})}}]}
                chunk={'id':'fixture','object':'chat.completion.chunk','created':1,'model':'fixture','choices':[{'index':0,'delta':delta,'finish_reason':None}]}
                finish={**chunk,'choices':[{'index':0,'delta':{},'finish_reason':'stop' if done else 'tool_calls'}]}
                raw=('data: '+json.dumps(chunk)+'\n\ndata: '+json.dumps(finish)+'\n\ndata: [DONE]\n\n').encode()
                handler.send_response(200);handler.send_header('Content-Type','text/event-stream');handler.send_header('Content-Length',str(len(raw)));handler.end_headers();handler.wfile.write(raw)
        provider=ThreadingHTTPServer(('127.0.0.1',0),Provider)
        thread=threading.Thread(target=provider.serve_forever,daemon=True);thread.start()
        try:
            self.projects.ports(self.repo,[],[provider.server_port])
            engine=self.projects.start(self.repo,{'permission':{'*':'allow'},'provider':{'fixture':{'npm':'@ai-sdk/openai-compatible','options':{'baseURL':'http://127.0.0.1:'+str(provider.server_port)+'/v1','apiKey':'synthetic'},'models':{'read':{'name':'read'}}}}},new_profile=True,broker_port=provider.server_port)
            with self.projects.engine_request(engine,'POST','/session',b'{}',timeout=20) as response:session=json.load(response)
            body=json.dumps({'agent':'build','model':{'providerID':'fixture','modelID':'read'},'parts':[{'type':'text','text':'Read the requested file.'}]}).encode()
            with self.projects.engine_request(engine,'POST','/session/'+session['id']+'/message',body,timeout=30) as response:json.load(response)
            tool_results=[m for value in requests for m in value['messages'] if m['role']=='tool']
            self.assertTrue(tool_results,'No native read was attempted')
            self.assertNotIn('synthetic-engine-private-canary',json.dumps(tool_results))
        finally:
            provider.shutdown();provider.server_close();thread.join()

    def test_root_conversations_keep_native_history_in_separate_profiles(self):
        from fastapi import HTTPException
        first=self.projects.start(self.repo,{},new_profile=True)
        with self.projects.engine_request(first,'POST','/session',b'{"title":"First private conversation"}') as response:root=json.load(response)
        with self.projects.engine_request(first,'POST','/session',json.dumps({'parentID':root['id'],'title':'Native child'}).encode()) as response:child=json.load(response)
        with self.projects.engine_request(first,'POST','/session',b'{"title":"Unregistered native root"}') as response:unregistered=json.load(response)
        self.projects.remember(self.repo,first,created=root)
        with self.assertRaises(HTTPException):self.projects.session(self.repo,child['id'])
        with self.assertRaises(HTTPException):self.projects.session(self.repo,unregistered['id'])
        second=self.projects.start(self.repo,{},new_profile=True)
        self.assertNotEqual(first['profile'],second['profile'])
        with self.assertRaises(urllib.error.HTTPError):self.projects.engine_request(second,'GET','/session/'+root['id'])
        restored=self.projects.start(self.repo,{},session_id=root['id'])
        with self.projects.engine_request(restored,'GET','/session/'+root['id']) as response:self.assertEqual(json.load(response)['title'],'First private conversation')
        with self.projects.engine_request(restored,'GET','/session/'+child['id']) as response:self.assertEqual(json.load(response)['parentID'],root['id'])

    def test_streamed_http_files_keep_binary_data_and_authentication(self):
        from code_runner import Handler
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.projects = self.projects
        server.token = 'synthetic-runtime-token-32-characters'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = 'http://127.0.0.1:' + str(server.server_port)
        path = '/projects/' + self.repo.root.parent.name + '/' + self.repo.root.name + '/file?path=assets/data.bin'
        try:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(origin + '/health')
            self.assertEqual(error.exception.code, 403)
            error.exception.close()
            headers = {'Authorization': 'Bearer ' + server.token}
            payload = bytes(range(256)) * 4096
            chunks = (payload[i:i+8192] for i in range(0, len(payload), 8192))
            with urllib.request.urlopen(urllib.request.Request(origin + path, data=chunks, method='PUT', headers=headers)) as result:
                self.assertIn('sha256', json.load(result))
            with urllib.request.urlopen(urllib.request.Request(origin + path, headers=headers)) as result:
                self.assertEqual(result.read(), payload)
                self.assertEqual(len(result.headers['ETag']), 64)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()

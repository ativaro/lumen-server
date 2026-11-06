"""Native engine isolation and project files inside the fixed runtime service."""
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
        for jobs in self.projects.jobs.values():
            for job in jobs.values():
                self.projects.stop(job['process'])
        for value in self.projects.engines.values():
            value['process'].terminate()
            value['process'].wait(timeout=10)
        for box in self.projects.boxes.values():box['service'].terminate()
        self.temporary.cleanup()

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
            self.assertIn('main.js', archive.getnames())
        saved = self.projects.project(self.repo.root.parent.name, str(uuid4()))
        saved.create(archive=self.projects.archive(self.repo, 'dist'))
        self.repo.write('dist/main.js', [b'private change'], expected=hashlib.sha256(b'console.log("full app")').hexdigest())
        self.assertEqual(saved.read('main.js'), b'console.log("full app")')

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

    def test_native_file_tools_edit_own_copy_and_cannot_read_other_profile(self):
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
                if not done:delta['tool_calls'].append({'index':1,'id':'call_write','type':'function','function':{'name':'write','arguments':json.dumps({'filePath':str(self.repo.working/'index.html'),'content':'<h1>Real native file tool</h1>'})}})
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
            self.assertEqual((self.repo.working/'index.html').read_text(),'<h1>Real native file tool</h1>')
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
        with self.assertRaises(urllib.error.HTTPError) as error:self.projects.engine_request(second,'GET','/session/'+root['id'])
        error.exception.close()
        restored=self.projects.start(self.repo,{},session_id=root['id'])
        with self.projects.engine_request(restored,'GET','/session/'+root['id']) as response:self.assertEqual(json.load(response)['title'],'First private conversation')
        with self.projects.engine_request(restored,'GET','/session/'+child['id']) as response:self.assertEqual(json.load(response)['parentID'],root['id'])

    def test_static_preview_never_executes_a_command_and_is_sandboxed(self):
        from code_runner import Handler
        self.repo.write('index.html',[b'<script src="app.js"></script><h1>Static app</h1>'],expected=None)
        self.repo.write('app.js',[b'document.title="Static app"'],expected=None)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        server.projects=self.projects;server.token='synthetic-private-runtime-token'
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base='http://127.0.0.1:'+str(server.server_port)+'/projects/'+self.repo.root.parent.name+'/'+self.repo.root.name
        headers={'Authorization':'Bearer '+server.token}
        try:
            for path,content_type in (('/preview/','text/html'),('/preview/app.js','javascript')):
                with urllib.request.urlopen(urllib.request.Request(base+path,headers=headers)) as response:
                    self.assertIn(content_type,response.headers['Content-Type'])
                    self.assertIn('sandbox allow-scripts',response.headers['Content-Security-Policy'])
                    self.assertIn("connect-src 'none'",response.headers['Content-Security-Policy'])
                    self.assertTrue(response.read())
            with urllib.request.urlopen(urllib.request.Request(base+'/launch',data=b'{}',headers=headers)) as response:
                self.assertTrue(json.load(response)['ready'])
            self.assertEqual(self.projects.boxes,{})
        finally:
            server.shutdown();server.server_close();thread.join()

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

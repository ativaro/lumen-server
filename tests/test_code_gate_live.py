"""Opt-in real model -> isolated SSH test -> provider PR -> model follow-up."""
import base64
import getpass
import io
import json
import os
from pathlib import Path
import secrets
import shlex
import socket
import subprocess
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
import threading
from uuid import uuid4

import httpx
import pytest

from server import code_pull_requests as pr, engine
from server.code_native_turns import process
from server.db import connection
from test_auth import account
from test_code_native_api import device

pytestmark = pytest.mark.skipif(not os.getenv('LUMEN_CODE_GATE_CIPHER'), reason='Explicit real-provider qualification only')
IMAGE = os.getenv('LUMEN_CODE_GATE_IMAGE', 'git.example.com/lumen/code-runtime@sha256:3469daadfb9523bbf0233a5fd17964f3ed81ba187c80bf485e4076e73c541964')


def checked(command, **kwargs):
    return subprocess.check_output(command, stderr=subprocess.PIPE, **kwargs)


@pytest.mark.parametrize('provider', ['forgejo', 'github'])
def test_model_test_pull_request_followup(isolated_database, tmp_path, monkeypatch, provider):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path / 'api-data'))
    cfg = json.loads(engine.cipher().decrypt(os.environ['LUMEN_CODE_GATE_CIPHER'].encode()))
    assert cfg.get('api_key') and cfg.get('model') and cfg.get('provider')
    client, user = account()
    with connection() as db:
        db.execute('INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s)',
                   (user['id'], engine.cipher().encrypt(json.dumps(cfg).encode()).decode()))
    paired, native = device(client)
    origin = os.environ['LUMEN_GIT_LIVE_FORGEJO_ORIGIN'] if provider == 'forgejo' else 'https://github.com'
    api = origin + '/api/v1' if provider == 'forgejo' else 'https://api.github.com'
    auth = pr.credentials(origin, os.environ['LUMEN_GIT_LIVE_AUTH_REPOSITORY'])
    login = pr.request(api + '/user', auth)['login']
    name = 'lumen-qa-' + uuid4().hex[:12] if provider == 'forgejo' else os.environ['LUMEN_GIT_LIVE_GITHUB_REPOSITORY']
    assert name.startswith('lumen-qa-') and '/' not in name
    endpoint = api + '/repos/' + login + '/' + name
    repo = pr.request(api + '/user/repos', auth, 'POST', dict(name=name, private=True, auto_init=True,
        default_branch='main', description='Temporary synthetic Lumen Code acceptance')) if provider == 'forgejo' else pr.request(endpoint, auth)
    assert repo['private'] and repo['description'] == 'Temporary synthetic Lumen Code acceptance'
    if provider == 'github':
        pr.request(endpoint, auth, 'PATCH', {'archived': False})
    number = None
    container = 'lumen-code-gate-' + uuid4().hex[:8]
    daemon = None
    grant = None
    try:
        keys, remote, home, projects = [tmp_path / name for name in ('keys', 'remote', 'home', 'projects')]
        for directory in (keys, remote, home, projects):
            directory.mkdir(mode=0o700)
        identity, host = keys / 'identity', keys / 'host'
        for path in (identity, host):
            checked(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(path)])
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
        # Each SSH command gets a private filesystem and PID namespace, never this user's home.
        force = tmp_path / 'ssh-command.py'
        force.write_text('import os\nargs=' + repr(['bwrap', '--unshare-all', '--share-net',
            '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib',
            '--symlink', 'usr/lib', '/lib64', '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
            '--ro-bind', '/etc/ssl/certs', '/etc/ssl/certs',
            '--ro-bind', '/etc/ca-certificates', '/etc/ca-certificates',
            '--ro-bind', '/etc/resolv.conf', '/etc/resolv.conf',
            '--ro-bind', '/etc/hosts', '/etc/hosts', '--bind', str(remote), '/build',
            '--ro-bind', str(home), '/home/builder', '--chdir', '/build', '--setenv', 'HOME', '/home/builder',
            '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'LANG', 'C.UTF-8']) +
            '\nos.execv("/usr/bin/bwrap",args+["/bin/sh","-c",os.environ["SSH_ORIGINAL_COMMAND"]])\n')
        server = keys / 'sshd.conf'
        server.write_text(f'Port {port}\nListenAddress 127.0.0.1\nHostKey {host}\nPidFile {keys}/sshd.pid\n'
            f'AuthorizedKeysFile {identity}.pub\nStrictModes no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n'
            f'UsePAM no\nPermitUserRC no\nPermitUserEnvironment no\nDisableForwarding yes\nLogLevel ERROR\nForceCommand /usr/bin/python3 {force}\n')
        known = keys / 'known_hosts'
        known.write_text(f'[127.0.0.1]:{port} ' + host.with_suffix('.pub').read_text())
        config = keys / 'ssh.conf'
        config.write_text(f'Host builder\n HostName 127.0.0.1\n Port {port}\n User {getpass.getuser()}\n'
            f' IdentityFile {identity}\n IdentitiesOnly yes\n UserKnownHostsFile {known}\n')
        target = keys / 'targets.json'
        target.write_text(json.dumps({'builder': {'title': 'Isolated synthetic SSH builder', 'owners': [str(user['id'])],
            'host': 'builder', 'config': str(config), 'root': '/build'}}))
        daemon = subprocess.Popen(['/usr/bin/sshd', '-D', '-e', '-f', str(server)], stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1', port)) == 0: break
            time.sleep(.05)
        hidden = Path.home() / 'Documents'
        checked(['ssh', '-T', '-F', str(config), '-oBatchMode=yes', '-oStrictHostKeyChecking=yes',
                 'builder', 'test ! -e ' + shlex.quote(str(hidden)) + ' && python3 --version'])
        token = secrets.token_urlsafe(40)
        monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN', token)
        (keys / 'passwd').write_text(f'lumen:x:{os.getuid()}:{os.getgid()}:Synthetic runtime:/nonexistent:/bin/sh\n')
        (keys / 'group').write_text(f'lumen:x:{os.getgid()}:\n')
        checked(['docker', 'run', '-d', '--name', container, '--network', 'host', '--read-only',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', str(os.getuid()) + ':' + str(os.getgid()),
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m',
            '--mount', f'type=bind,src={projects},dst=/code-projects',
            '--mount', f'type=bind,src={keys},dst={keys},readonly',
            '--mount', f'type=bind,src={keys / "passwd"},dst=/etc/passwd,readonly',
            '--mount', f'type=bind,src={keys / "group"},dst=/etc/group,readonly',
            '-e', 'LUMEN_CODE_RUNTIME_TOKEN=' + token, '-e', 'LUMEN_CODE_SSH_TARGETS=' + str(target), IMAGE])
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if httpx.get('http://127.0.0.1:8033/health', headers={'Authorization': 'Bearer ' + token}).status_code == 200: break
            except httpx.HTTPError: pass
            time.sleep(.1)
        clone = tmp_path / 'clone'
        checked(['git', 'clone', '--quiet', repo['clone_url'], str(clone)], env=os.environ | {'GIT_TERMINAL_PROMPT': '0'})
        (clone / 'total.py').write_text('def total(values):\n    return 0\n')
        (clone / '.gitignore').write_text('__pycache__/\n')
        tests = 'import unittest\nfrom total import total\n\nclass TotalTest(unittest.TestCase):\n    def test_values(self): self.assertEqual(total([2, 3, -1]), 4)\n    def test_empty(self): self.assertEqual(total([]), 0)\n'
        (clone / 'test_total.py').write_text(tests)
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w') as archive:
            for path in clone.rglob('*'):
                archive.add(path, arcname=path.relative_to(clone), recursive=False)
        entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Live Code gate ' + provider}).json()
        base = '/api/code-library/' + entry['id'] + '/runtime'
        response = native.post('/bridge/code-library/' + entry['id'] + '/runtime/import?revision=1',
            content=stream.getvalue(), headers={'Content-Type': 'application/x-tar'})
        assert response.status_code == 200, response.text
        response = client.post(base + '/execution', json={'target': 'builder'})
        assert response.status_code == 200, response.text
        def git(operation, **payload):
            response = client.post(base + '/git', json=dict(operation=operation, **payload))
            assert response.status_code == 200, response.text
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                row = client.get(base + '/jobs/' + response.json()['id']).json()
                if row['exit_code'] is not None:
                    assert row['exit_code'] == 0, row['output']
                    return json.loads(row['output'])
                time.sleep(.1)
            raise AssertionError('Git action timed out')
        before = git('inspect')
        git('branch', branch='lumen/gate-' + uuid4().hex[:8], base='main', expected_head=before['head'])
        session = client.post(base + '/engine/session', json={'title': 'Actual model development'}).json()['id']
        report = {'provider': provider, 'repository': name, 'real_model': cfg['model'], 'runtime_image': IMAGE, 'turns': [], 'filesystem_isolated': True}
        for iteration in range(2):
            if iteration == 0:
                prompt = 'Fix total.py so total(values) adds all provided numbers. Keep test_total.py unchanged. Run python3 -m unittest -v and report the actual result. Work only in this project. Do not commit or push.'
            else:
                prompt = 'The review in our pull request requests: also accept None as empty input, returning zero. Implement that and add one regression test. Run python3 -m unittest -v. Do not commit or push.'
            response = client.post(base + '/turns', json={'entry_revision': 1, 'prompt': prompt,
                'session_id': session, 'idempotency_key': str(uuid4()), 'mode': 'build', 'model': cfg['model']})
            assert response.status_code == 200, response.text
            with connection() as db:
                task = db.execute("UPDATE tasks SET state='running',lease_until=clock_timestamp()+interval '6 minutes' WHERE id=%s RETURNING *", (response.json()['id'],)).fetchone()
            started = time.monotonic()
            def check():
                if time.monotonic() - started > 300: raise RuntimeError('Live model acceptance timed out')
            if not iteration and os.getenv('LUMEN_CODE_GATE_CONTINUITY'):
                import uvicorn
                from gateway_app import app
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', 0)); web_port = sock.getsockname()[1]
                web = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=web_port, lifespan='off', log_level='error'))
                web_thread = threading.Thread(target=web.run, daemon=True); web_thread.start()
                queued_body = dict(entry_revision=1, prompt='After the current change, verify the actual tests and summarize their result. Do not change files, commit or push.',
                    session_id=session, idempotency_key=str(uuid4()), mode='build', model=cfg['model'])
                headers = {'Host': 'testserver', 'Origin': 'http://testserver', 'Cookie': '; '.join(k+'='+v for k,v in client.cookies.items())}
                try:
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        pending = executor.submit(process, task, check, lambda message: None)
                        deadline = time.monotonic() + 40
                        snapshot_statuses = set()
                        while time.monotonic() < deadline and not pending.done():
                            snapshot = client.get(base + '/engine/session/' + session + '/message')
                            snapshot_statuses.add(snapshot.status_code)
                            history = snapshot.json()
                            if snapshot.is_success and isinstance(history, list) and any(part.get('type') == 'tool' for message in history for part in message.get('parts', [])): break
                            time.sleep(.5)
                        assert not pending.done(), 'The live turn completed before the continuity check'
                        assert client.get('/api/tasks/' + str(task['id'])).json()['state'] == 'running'
                        queued = client.post(base + '/turns', json=queued_body)
                        assert queued.status_code == 200, queued.text
                        assert queued.json()['state'] == 'queued'
                        while not web.started: time.sleep(.02)
                        url = 'http://127.0.0.1:' + str(web_port)
                        with httpx.Client(base_url=url, headers=headers, timeout=15) as browser:
                            with browser.stream('GET', base + '/engine/session/' + session + '/events') as events:
                                assert events.status_code == 200
                        with httpx.Client(base_url=url, headers=headers, timeout=15) as reconnected:
                            current = reconnected.get(base + '/turns'); assert current.status_code == 200
                            assert sum(row['id'] == queued.json()['id'] for row in current.json()['items']) == 1
                        pending.result(timeout=310)
                    assert client.post(base + '/turns', json=queued_body).json()['id'] == queued.json()['id']
                    with connection() as db:
                        followup = db.execute("UPDATE tasks SET state='running',lease_until=clock_timestamp()+interval '6 minutes' WHERE id=%s RETURNING *", (queued.json()['id'],)).fetchone()
                    before = client.get(base + '/diff').json()['tree']
                    process(followup, check, lambda message: None)
                    assert client.get('/api/tasks/' + queued.json()['id']).json()['state'] == 'completed'
                    assert client.get(base + '/diff').json()['tree'] == before
                    report['continuity'] = dict(queued_while_running=True, real_sse_disconnected=True,
                        reconnected=True, no_duplicate_submission=True, followup_completed=True, files_unchanged_by_summary=True,
                        snapshot_start_statuses=sorted(snapshot_statuses))
                    assert snapshot_statuses <= {200, 409, 503}, snapshot_statuses
                finally:
                    web.should_exit = True; web_thread.join(timeout=10)
            else:
                process(task, check, lambda message: None)
            outcome = client.get('/api/tasks/' + str(task['id'])).json()
            assert outcome['state'] == 'completed', outcome.get('error')
            if not iteration: assert client.get(base + '/file?path=test_total.py').text == tests
            else:
                working = projects / str(user['id']) / entry['id'] / 'working'
                assert any('None' in path.read_text() for path in working.glob('test*.py'))
            verify = 'from total import total; assert total([2, 3, -1]) == 4; assert total([]) == 0'
            if iteration: verify += '; assert total(None) == 0'
            response = client.post(base + '/jobs', json={'command': 'python3 -c ' + shlex.quote(verify)})
            assert response.status_code == 200, response.text
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                verification = client.get(base + '/jobs/' + response.json()['id']).json()
                if verification['exit_code'] is not None: break
                time.sleep(.1)
            assert verification['exit_code'] == 0, verification.get('output')
            jobs = client.get(base + '/jobs').json()['items']
            assert all(row['exit_code'] is not None for row in jobs), 'A command is still running before Git authorization'
            passed = []
            for row in jobs:
                if (row.get('title') or '').startswith('Git'): continue
                result = client.get(base + '/jobs/' + row['id']).json()
                if result.get('exit_code') == 0 and 'OK' in result.get('output', '') and 'Ran ' in result['output']:
                    passed.append(result['id'])
            assert len(passed) >= iteration + 1, 'Actual successful test output missing'
            report['turns'].append({'task': str(task['id']), 'seconds': round(time.monotonic()-started, 2), 'test_jobs': passed})
            # The model is stopped. Grant the ordinary credential helper only for explicit human Git actions.
            username, password = base64.b64decode(auth.removeprefix('Basic ')).decode().split(':', 1)
            from urllib.parse import quote
            grant = home / '.git-credentials'
            grant.write_text(origin.replace('https://', 'https://' + quote(username, safe='') + ':' + quote(password, safe='') + '@') + '\n'); grant.chmod(0o600)
            (home / '.gitconfig').write_text('[credential]\n helper = store --file=/home/builder/.git-credentials\n')
            try:
                reviewed = git('review')
                committed = git('commit', expected_head=reviewed['head'], branch=reviewed['branch'], tree=reviewed['tree'], message='Live model change ' + str(iteration+1))
                ready = git('prepare_push')['push']
                git('push', expected_head=ready['head'], branch=ready['branch'], remote=ready['remote'], remote_head=ready['remote_head'])
                result = git('pr_create', provider=provider, base='main', expected_head=committed['head'],
                    title='Live Lumen Code acceptance', body='Synthetic code and real model/tool verification only.')['pull_request']
                assert number is None or number == result['number']
                number = result['number']
                print(json.dumps({'created_pr': result['url'], 'provider': provider, 'iteration': iteration+1}), flush=True)
                if iteration == 0:
                    pr.request(endpoint + '/issues/' + str(number) + '/comments', auth, 'POST',
                        {'body': 'Please also accept None as empty input, returning zero; add a regression test.'})
                    feedback = git('pr_inspect', provider=provider, base='main')['pull_request']
                    assert any('None as empty' in row['body'] for row in feedback['feedback'])
                else:
                    assert git('pr_create', provider=provider, base='main', expected_head=committed['head'],
                        title='Live Lumen Code acceptance', body='Synthetic code and real model/tool verification only.')['pull_request']['number'] == number
            finally:
                grant.unlink(missing_ok=True); (home / '.gitconfig').unlink(missing_ok=True)
        report.update(passed=True, pull_request=number)
        output = Path(os.environ['LUMEN_CODE_GATE_OUTPUT'])
        (output / ('gate-' + provider + '.json')).write_text(json.dumps(report, indent=2)+'\n')
    finally:
        if grant: grant.unlink(missing_ok=True)
        subprocess.run(['docker', 'rm', '-f', container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if daemon:
            daemon.terminate(); daemon.wait(timeout=5)
        if provider == 'forgejo': pr.request(endpoint, auth, 'DELETE')
        else:
            if number: pr.request(endpoint + '/pulls/' + str(number), auth, 'PATCH', {'state':'closed'})
            pr.request(endpoint, auth, 'PATCH', {'archived':True})

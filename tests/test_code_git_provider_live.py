"""Opt-in synthetic repositories. Never runs against a user's existing repository."""
import json
import os
import subprocess
import uuid
import pytest
from server import code_pull_requests as pr
from server.code_git_actions import command
from test_code_external_execution import ssh_target, shell


@pytest.mark.skipif(not os.environ.get('LUMEN_GIT_LIVE_PROVIDER'), reason='Explicit live synthetic Git qualification only')
def test_provider_over_actual_ssh(ssh_target):
    provider = os.environ['LUMEN_GIT_LIVE_PROVIDER']
    assert provider in ('forgejo', 'github')
    origin = 'https://git.example.com' if provider == 'forgejo' else 'https://github.com'
    auth = pr.credentials(origin, 'ativaro/lumen-server')
    api = origin + '/api/v1' if provider == 'forgejo' else 'https://api.github.com'
    user = pr.request(api + '/user', auth)['login']
    existing = os.environ.get('LUMEN_GIT_LIVE_REPOSITORY')
    name = existing or 'lumen-qa-' + uuid.uuid4().hex[:12]
    assert name.startswith('lumen-qa-') and '/' not in name
    repo = pr.request(api + '/repos/' + user + '/' + name, auth) if existing else pr.request(api + '/user/repos', auth, 'POST', dict(name=name, private=True, auto_init=True, default_branch='main', description='Temporary synthetic Lumen Code acceptance'))
    assert repo['private'] and repo.get('description') == 'Temporary synthetic Lumen Code acceptance'
    print(json.dumps(dict(provider=provider, repository=name)), flush=True)
    if existing:
        pr.request(api + '/repos/' + user + '/' + name, auth, 'PATCH', {'archived':False})
        pr.request(api + '/repos/' + user + '/' + name + '/pulls/1', auth, 'PATCH', {'state':'open'})
    try:
        subprocess.run(['git', 'clone', '--quiet', repo['clone_url'], str(ssh_target.working)], check=True, capture_output=True, timeout=40, env=os.environ | {'GIT_TERMINAL_PROMPT':'0'})
        def run(operation, **payload):
            code, output = shell(ssh_target, command(dict(operation=operation, **payload)))
            assert code == 0, output
            return json.loads(output)
        start = run('inspect')
        run('branch', branch='lumen/check', base='origin/lumen/check' if existing else 'main', expected_head=start['head'])
        (ssh_target.working/'sum.py').write_text('def total(a, b):\n    return a + b\n')
        for expected in (1, 2):
            review = run('review')
            committed = run('commit', expected_head=review['head'], branch=review['branch'], tree=review['tree'], message='Synthetic acceptance ' + str(expected))
            prepared = run('prepare_push')['push']
            run('push', expected_head=prepared['head'], branch=prepared['branch'], remote=prepared['remote'], remote_head=prepared['remote_head'])
            result = run('pr_create', provider=provider, base='main', expected_head=committed['head'], title='Synthetic check', body='Only synthetic code. No user data.')['pull_request']
            assert result['created'] == (expected == 1 and not existing)
            assert result['number'] == 1 and result['state'] == 'open'
            if expected == 1:
                pr.request(api + '/repos/' + user + '/' + name + '/issues/1/comments', auth, 'POST', {'body':'Please cover empty input.'})
                (ssh_target.working/'sum.py').write_text('def total(a=0, b=0):\n    return a + b\n')
        final = run('pr_inspect', provider=provider, base='main')['pull_request']
        assert final['head'] == committed['head']
        assert any('empty input' in row['body'] for row in final['feedback'])
        print(json.dumps(dict(provider=provider, repository=name, pull_request=final['number'], commits=2, same_pr=True, ssh=True)))
    finally:
        if provider == 'forgejo':
            pr.request(api + '/repos/' + user + '/' + name, auth, 'DELETE')
        else:
            pr.request(api + '/repos/' + user + '/' + name + '/pulls/1', auth, 'PATCH', {'state':'closed'})
            pr.request(api + '/repos/' + user + '/' + name, auth, 'PATCH', {'archived':True})

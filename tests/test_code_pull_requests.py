import json
import pytest
from server import code_pull_requests as pr
from server.code_git_actions import command


@pytest.fixture
def host(monkeypatch):
    rows, calls = [], []
    head = 'a' * 40
    state = dict(available=True, push_remote='ssh://git@git.example.invalid/team/app.git', credentials_in_url=False,
                 head=head, branch='lumen/fix', dirty=False)
    def request(url, authorization, method='GET', body=None):
        calls.append((url, method, body))
        assert authorization == 'private-auth'
        if method == 'POST':
            row = dict(number=7, html_url='https://git.example.invalid/team/app/pulls/7', state='open', title=body['title'],
                       head=dict(ref='lumen/fix', sha=head, repo={'full_name':'team/app'}), base={'ref':'main'})
            rows.append(row)
            return row
        if '/comments' in url:
            return [dict(user={'login':'reviewer'}, body='Check empty input')]
        if '/reviews' in url:
            return [dict(user={'login':'reviewer'}, body='One correction', state='REQUEST_CHANGES')]
        return rows
    monkeypatch.setattr(pr, 'credentials', lambda *args:'private-auth')
    monkeypatch.setattr(pr, 'request', request)
    payload = dict(operation='pr_create', provider='forgejo', base='main', expected_head=head, title='Fix input', body='Review this change')
    return state, payload, rows, calls, lambda *args:head + '\trefs/heads/lumen/fix'


def test_create_repeat_and_followup_read_same_pull_request(host):
    state, payload, rows, calls, git = host
    result = pr.run(payload, git, state)
    assert result['pull_request']['created'] and result['pull_request']['number'] == 7
    assert len(result['pull_request']['feedback']) == 2
    state['head'] = 'b' * 40
    assert pr.run(payload | {'operation':'pr_inspect'}, git, state)['pull_request']['number'] == 7
    assert pr.run(payload, git, state)['pull_request']['created'] is False
    assert len([c for c in calls if c[1] == 'POST']) == 1
    assert 'private-auth' not in json.dumps(result)


def test_refuse_stale_unpushed_and_wrong_target(host):
    state, payload, rows, calls, git = host
    with pytest.raises(ValueError, match='Commit'):
        pr.run(payload | {'expected_head':'b'*40}, git, state)
    with pytest.raises(ValueError, match='Git-Server'):
        pr.run(payload, lambda *args:'b'*40, state)
    with pytest.raises(ValueError, match='anderen Zielbranch'):
        pr.run(payload | {'base':'lumen/fix'}, git, state)
    assert not any(c[1] == 'POST' for c in calls)


def test_reject_foreign_head_repository_and_cross_origin_url(host):
    state, payload, rows, calls, git = host
    pr.run(payload, git, state)
    rows[0]['html_url'] = 'https://attacker.invalid/team/app/pulls/7'
    with pytest.raises(ValueError, match='Verweis'):
        pr.run(payload, git, state)
    rows[0]['head']['repo']['full_name'] = 'other/app'
    assert pr.run(payload | {'operation':'pr_inspect'}, git, state)['pull_request'] is None


@pytest.mark.parametrize('url', ['https://user:secret@host/team/repo.git', 'http://host/team/repo.git', 'https://host/team/repo.git?token=secret', 'ext::sh', 'https://host/../repo'])
def test_invalid_origins_never_reach_credentials(url):
    with pytest.raises(ValueError):pr.destination(url)


def test_destination_and_self_contained_remote_script():
    assert pr.destination('git@forge.example:team/repo.git') == ('https://forge.example', 'team/repo')
    assert pr.destination('https://forge.example:8443/team/repo.git') == ('https://forge.example:8443', 'team/repo')
    assert 'code_pull_requests' in command(dict(operation='pr_inspect', expected_head='', provider='forgejo', base='main'))


def test_unknown_or_large_lists_do_not_create_duplicate(host, monkeypatch):
    state, payload, rows, calls, git = host
    monkeypatch.setattr(pr, 'request', lambda *args, **kw:[{}]*100)
    with pytest.raises(ValueError, match='Zu viele'):pr.run(payload, git, state)


def test_credential_failures_never_expose_helper_output(monkeypatch):
    class Failure:
        returncode=1
        stdout='password=never-show-this\n'
    monkeypatch.setattr(pr.subprocess, 'run', lambda *a,**kw:Failure())
    with pytest.raises(ValueError) as error:pr.credentials('https://host','team/repo')
    assert 'never-show-this' not in str(error.value)


def test_github_uses_api_host_and_singular_pull_link(host, monkeypatch):
    state, payload, rows, calls, git = host
    state['push_remote']='https://github.com/team/app.git'
    def request(url, authorization, method='GET', body=None):
        assert url.startswith('https://api.github.com/repos/team/app/')
        if method=='POST':
            return dict(number=3, html_url='https://github.com/team/app/pull/3', state='open', title=body['title'], head={'sha':state['head']})
        return []
    monkeypatch.setattr(pr,'request',request)
    assert pr.run(payload|{'provider':'github'},git,state)['pull_request']['url'].endswith('/pull/3')

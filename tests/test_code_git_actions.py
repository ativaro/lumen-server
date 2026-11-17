"""Git actions of `lumen-code-agent git <payload>` in a project folder, and over real SSH."""
import json
import os
import shlex
import subprocess
from pathlib import Path
import pytest
from test_code_external_execution import AGENT, ssh_target, shell


def command(payload):
    """The shell command the runtime sends; the agent on the target names itself in LUMEN_CODE_AGENT."""
    return '"$LUMEN_CODE_AGENT" git ' + shlex.quote(json.dumps(payload))


def environment():
    """No Git configuration of the person running the tests."""
    return {"PATH": os.environ["PATH"], "HOME": os.getcwd(), "GIT_CONFIG_NOSYSTEM": "1", "LUMEN_CODE_AGENT": str(AGENT)}


def run(payload):
    result = subprocess.run([AGENT, "git", json.dumps(payload)], capture_output=True, text=True, env=environment())
    value = json.loads(result.stdout)
    if result.returncode:
        raise ValueError(value["error"])
    return value


def info():
    return run({"operation": "inspect"})


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, env=environment()).stdout.strip()


@pytest.fixture
def working(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path

def commit(text='original'):
    Path('file.txt').write_text(text)
    git('add','--all')
    git('-c','user.name=Test','-c','user.email=test@example.invalid','commit','-m',text)
    return git('rev-parse','HEAD')

def test_new_project_branch_keeps_existing_files(working):
    Path('file.txt').write_text('uncommitted')
    result=run(dict(operation='branch',branch='lumen/first',expected_head=''))
    assert result['branch']=='lumen/first' and result['dirty']
    assert Path('file.txt').read_text()=='uncommitted'
    assert result['head']==''

def test_existing_head_must_match_and_work_is_never_reset(working):
    git('init','--initial-branch=main'); head=commit()
    Path('file.txt').write_text('uncommitted')
    with pytest.raises(ValueError,match='Ausgangsstand'):
        run(dict(operation='branch',branch='lumen/new',expected_head='0'*40))
    result=run(dict(operation='branch',branch='lumen/new',expected_head=head,base='main'))
    assert result['branch']=='lumen/new' and result['dirty']
    assert Path('file.txt').read_text()=='uncommitted'
    assert run(dict(operation='branch',branch='lumen/new',expected_head=head))['head']==head

def test_branch_conflict_and_unsafe_names_preserve_files(working):
    git('init','--initial-branch=main'); first=commit()
    git('switch','-c','alternate'); commit('different')
    git('switch','main'); Path('file.txt').write_text('private draft')
    with pytest.raises(ValueError):
        run(dict(operation='branch',branch='lumen/conflict',base='alternate',expected_head=first))
    with pytest.raises(ValueError):
        run(dict(operation='branch',branch='--orphan',expected_head=first))
    assert info()['branch']=='main' and Path('file.txt').read_text()=='private draft'

def test_report_does_not_reveal_embedded_git_credentials(working):
    git('init','--initial-branch=main')
    git('remote','add','origin','https://user:private-token@git.example.invalid/team/repo.git?key=secret')
    report=info()
    assert report['credentials_in_url'] is True
    assert report['remote']=='https://git.example.invalid/team/repo.git'
    assert 'private-token' not in json.dumps(report) and 'secret' not in json.dumps(report)

def test_no_parent_repository_is_used(working):
    git('init','--initial-branch=main'); child=working/'child';child.mkdir()
    result=subprocess.run(command({'operation':'inspect'}),cwd=child,shell=True,text=True,capture_output=True,env=environment())
    assert result.returncode==0 and json.loads(result.stdout)=={'available':False}

def test_shell_transport_cannot_inject_shell(working):
    result=subprocess.run(command(dict(operation='branch',branch="x; touch INJECTED",expected_head='')),shell=True,capture_output=True,text=True,env=environment())
    assert result.returncode==1 and not (working/'INJECTED').exists()
    assert json.loads(result.stdout)['error'].startswith('Git konnte Vorgang nicht abschließen')
    with pytest.raises(ValueError, match='Unbekannte'):run({'operation':'format'})


def test_project_files_cannot_take_over_the_git_action(working):
    # Nothing in the project folder runs: no hooks, no fsmonitor, no `ext::` transport.
    git('init','--initial-branch=main');commit()
    for name in ('pre-commit','post-index-change','reference-transaction'):
        hook=working/'.git/hooks'/name;hook.write_text('#!/bin/sh\ntouch "$GIT_DIR/../HOOKED"\n');hook.chmod(0o755)
    git('config','core.fsmonitor','touch MONITORED; false')
    Path('file.txt').write_text('changed')
    review=run({'operation':'review'})
    run(dict(operation='commit',branch=review['branch'],expected_head=review['head'],tree=review['tree'],message='Hooks stay off'))
    assert not (working/'HOOKED').exists() and not (working/'MONITORED').exists()


def test_real_ssh_branch_returns_git_metadata_with_project(ssh_target):
    (ssh_target.working/'application.txt').write_text('keep my work')
    code, output=shell(ssh_target,command({'operation':'branch','branch':'lumen/ssh','expected_head':''}))
    assert code==0, output
    report=json.loads(output)
    assert report['branch']=='lumen/ssh' and report['dirty']
    assert (ssh_target.working/'.git/HEAD').read_text().strip()=='ref: refs/heads/lumen/ssh'
    assert (ssh_target.working/'application.txt').read_text()=='keep my work'


def reviewed_commit(message='Verified change'):
    review=run({'operation':'review'})
    request=dict(operation='commit',branch=review['branch'],expected_head=review['head'],tree=review['tree'],message=message)
    return request,run(request)


def test_commit_exact_review_including_binary_and_tracked_ignored_file(working):
    git('init','--initial-branch=main');commit()
    Path('.gitignore').write_text('tracked.txt\n')
    Path('tracked.txt').write_text('old')
    git('add','-f','tracked.txt');git('add','.gitignore')
    git('-c','user.name=Test','-c','user.email=test@example.invalid','commit','-m','Base')
    Path('tracked.txt').write_text('new')
    Path('image.bin').write_bytes(bytes(range(256)))
    review=run({'operation':'review'})
    assert 'tracked.txt' in review['diff'] and 'Binary files' in review['diff']
    request=dict(operation='commit',branch=review['branch'],expected_head=review['head'],tree=review['tree'],message='Binary and text')
    result=run(request)
    assert result['committed'] and not result['dirty']
    assert git('rev-parse','HEAD^{tree}')==review['tree']
    assert git('show','HEAD:tracked.txt')=='new'
    assert run(request)['head']==result['head']
    assert git('rev-list','--count','HEAD')=='3'


def test_changed_review_is_not_committed(working):
    git('init','--initial-branch=main');before=commit()
    Path('file.txt').write_text('reviewed')
    review=run({'operation':'review'})
    Path('file.txt').write_text('unreviewed')
    with pytest.raises(ValueError,match='geprüften Dateien'):
        run(dict(operation='commit',branch='main',expected_head=before,tree=review['tree'],message='Do not commit'))
    assert git('rev-parse','HEAD')==before and Path('file.txt').read_text()=='unreviewed'


def test_initial_commit_and_push_are_repeatable_without_new_changes(working,tmp_path_factory):
    run(dict(operation='branch',branch='lumen/change',expected_head=''))
    Path('first.txt').write_text('first\n\nlast\n')
    request,created=reviewed_commit()
    assert run(request)['already_committed']
    remote=tmp_path_factory.mktemp('remote')/'repo.git'
    subprocess.run(['git','init','--bare',str(remote)],check=True,capture_output=True)
    git('remote','add','origin',str(remote))
    preparation=run({'operation':'prepare_push'})['push']
    push=dict(operation='push',expected_head=preparation['head'],branch=preparation['branch'],remote=preparation['remote'],remote_head=preparation['remote_head'])
    assert run(push)['pushed']
    assert run(push)['already_pushed']
    actual=subprocess.check_output(['git','--git-dir='+str(remote),'rev-parse','refs/heads/lumen/change'],text=True).strip()
    assert actual==created['head']
    assert subprocess.check_output(['git','--git-dir='+str(remote),'show',actual+':first.txt'])==b'first\n\nlast\n'


def test_push_wont_overwrite_a_changed_remote(working,tmp_path_factory):
    git('init','--initial-branch=lumen/change');commit()
    remote=tmp_path_factory.mktemp('remote-race')/'repo.git'
    subprocess.run(['git','init','--bare',str(remote)],check=True,capture_output=True)
    git('remote','add','origin',str(remote))
    prep=run({'operation':'prepare_push'})['push']
    git('push','origin','HEAD:refs/heads/lumen/change')
    other=commit('someone else')
    git('push','origin','HEAD:refs/heads/lumen/change')
    git('reset','--hard','HEAD~1')
    with pytest.raises(ValueError,match='Remote-Branch'):
        run(dict(operation='push',expected_head=prep['head'],branch=prep['branch'],remote=prep['remote'],remote_head=prep['remote_head']))
    assert subprocess.check_output(['git','--git-dir='+str(remote),'rev-parse','refs/heads/lumen/change'],text=True).strip()==other


def test_push_never_rewrites_divergent_history_even_with_current_lease(working,tmp_path_factory):
    git('init','--initial-branch=lumen/change');base=commit()
    remote=tmp_path_factory.mktemp('remote-divergent')/'repo.git'
    subprocess.run(['git','init','--bare',str(remote)],check=True,capture_output=True)
    git('remote','add','origin',str(remote));git('push','origin','HEAD:refs/heads/lumen/change')
    remote_head=commit('remote change');git('push','origin','HEAD:refs/heads/lumen/change')
    git('reset','--hard',base);commit('local change')
    prepared=run({'operation':'prepare_push'})['push']
    with pytest.raises(ValueError,match='andere Änderungen'):
        run(dict(operation='push',expected_head=prepared['head'],branch=prepared['branch'],remote=prepared['remote'],remote_head=prepared['remote_head']))
    assert subprocess.check_output(['git','--git-dir='+str(remote),'rev-parse','refs/heads/lumen/change'],text=True).strip()==remote_head


def test_push_rechecks_changed_destination(working,tmp_path_factory):
    git('init','--initial-branch=lumen/change');commit()
    remotes=[tmp_path_factory.mktemp('destination')/'repo.git' for _ in range(2)]
    for remote in remotes:subprocess.run(['git','init','--bare',str(remote)],check=True,capture_output=True)
    git('remote','add','origin',str(remotes[0]));prepared=run({'operation':'prepare_push'})['push']
    git('remote','set-url','origin',str(remotes[1]))
    with pytest.raises(ValueError,match='Push-Ziel'):
        run(dict(operation='push',expected_head=prepared['head'],branch=prepared['branch'],remote=prepared['remote'],remote_head=prepared['remote_head']))
    result=subprocess.run(['git','--git-dir='+str(remotes[1]),'show-ref'],capture_output=True)
    assert result.returncode==1 and not result.stdout

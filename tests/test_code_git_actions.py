import json
import subprocess
from pathlib import Path
import pytest
from server.code_git_actions import command, git, info, run
from test_code_external_execution import ssh_target, shell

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
    result=subprocess.run(command({'operation':'inspect'}),cwd=child,shell=True,text=True,capture_output=True)
    assert result.returncode==0 and json.loads(result.stdout)=={'available':False}

def test_script_transport_cannot_inject_shell(working):
    result=subprocess.run(command(dict(operation='branch',branch="x; touch INJECTED",expected_head='')),shell=True,capture_output=True,text=True)
    assert result.returncode==1 and not (working/'INJECTED').exists()
    with pytest.raises(ValueError):command({'operation':'inspect','shell':'unexpected'})


def test_real_ssh_branch_returns_git_metadata_with_project(ssh_target):
    (ssh_target.working/'application.txt').write_text('keep my work')
    code, output=shell(ssh_target,command({'operation':'branch','branch':'lumen/ssh','expected_head':''}))
    assert code==0, output
    report=json.loads(output)
    assert report['branch']=='lumen/ssh' and report['dirty']
    assert (ssh_target.working/'.git/HEAD').read_text().strip()=='ref: refs/heads/lumen/ssh'
    assert (ssh_target.working/'application.txt').read_text()=='keep my work'

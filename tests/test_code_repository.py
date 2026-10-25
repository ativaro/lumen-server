import hashlib
import os
import subprocess

import pytest
from fastapi import HTTPException

from server.code_repository import Repository


@pytest.fixture
def repository(tmp_path):
    # Only synthetic Git trees run locally; production must provide the isolated runner.
    def execute(args, cwd, *, adopt=False):
        env = {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG')}
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0')
        return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True).stdout
    return Repository(tmp_path / 'project', execute=execute)


def test_real_project_keeps_large_files_assets_and_template_configuration(repository):
    repo = repository
    repo.create()
    large = b'x' * (1024 * 1024)
    repo.write('src/large.txt', [large], expected=None)
    repo.write('assets/logo.png', [b'\x89PNG\r\n\x1a\n\x00binary'], expected=None)
    repo.write('.env.example', [b'API_URL=https://example.invalid\n'], expected=None)
    repo.write('.gitattributes', [b'*.png binary\n'], expected=None)
    for index in range(260):
        repo.write(f'src/modules/{index}.txt', [b'content\n'], expected=None)
    assert repo.read('src/large.txt') == large
    assert repo.read('assets/logo.png').startswith(b'\x89PNG')
    assert len(repo.list('src/modules')) == 260
    saved = repo.head()
    assert repo.changes()
    repo.apply(saved)
    assert repo.head() != saved
    assert not repo.changes()


def test_candidate_never_changes_saved_head_until_explicit_apply(repository):
    repo = repository
    repo.create()
    initial = repo.head()
    repo.write('main.py', [b'print(1)\n'], expected=None)
    assert repo.head() == initial
    repo.apply(initial)
    previous = repo.head()
    old = hashlib.sha256(repo.read('main.py')).hexdigest()
    repo.write('main.py', [b'print(2)\n'], expected=old)
    with pytest.raises(HTTPException) as error:
        repo.apply(initial)
    assert error.value.status_code == 409
    assert repo.head() == previous
    assert repo.read('main.py') == b'print(2)\n'


def test_stale_or_interrupted_write_preserves_previous_file(repository):
    repo = repository
    repo.create()
    repo.write('main.txt', [b'original'], expected=None)
    with pytest.raises(HTTPException):
        repo.write('main.txt', [b'wrong'], expected='0' * 64)

    def broken():
        yield b'partial'
        raise OSError('synthetic interrupted upload')

    with pytest.raises(OSError):
        repo.write('main.txt', broken(), expected=hashlib.sha256(b'original').hexdigest())
    assert repo.read('main.txt') == b'original'


@pytest.mark.parametrize('path', ['../other.txt', '/etc/passwd', 'src/../../other', 'src//main.py'])
def test_project_path_cannot_escape_its_directory(repository, path):
    repo = repository
    repo.create()
    with pytest.raises(HTTPException):
        repo.write(path, [b'no'], expected=None)


def test_external_symlink_cannot_be_read_or_overwritten(tmp_path, repository):
    repo = repository
    repo.create()
    outside = tmp_path / 'outside.txt'
    outside.write_text('private')
    (repo.working / 'outside').symlink_to(outside)
    with pytest.raises(HTTPException):
        repo.read('outside')
    with pytest.raises(HTTPException):
        repo.write('outside', [b'overwrite'], expected=None)
    assert outside.read_text() == 'private'

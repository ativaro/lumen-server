import hashlib
import os
import subprocess

import pytest
from fastapi import HTTPException

from server.code_repository import Repository


def test_folder_import_keeps_empty_folders_modes_and_links(repository):
    import io, tarfile
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode='w') as archive:
        folder = tarfile.TarInfo('empty'); folder.type = tarfile.DIRTYPE; folder.mode = 0o755
        archive.addfile(folder)
        script = tarfile.TarInfo('start.sh'); script.size = 10; script.mode = 0o755
        archive.addfile(script, io.BytesIO(b'#!/bin/sh\n'))
        link = tarfile.TarInfo('start'); link.type = tarfile.SYMTYPE; link.linkname = 'start.sh'
        archive.addfile(link)
    data = content.getvalue()
    repository.create(archive=(data[n:n+333] for n in range(0, len(data), 333)))
    assert (repository.working / 'empty').is_dir()
    assert (repository.working / 'start.sh').stat().st_mode & 0o111
    assert (repository.working / 'start').readlink().as_posix() == 'start.sh'


def test_folder_import_cannot_extract_through_a_link(repository, tmp_path):
    import io, tarfile
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode='w') as archive:
        link = tarfile.TarInfo('outside'); link.type = tarfile.SYMTYPE; link.linkname = str(tmp_path)
        archive.addfile(link)
        file = tarfile.TarInfo('outside/escape'); file.size = 1
        archive.addfile(file, io.BytesIO(b'x'))
    with pytest.raises(HTTPException):
        repository.create(archive=[content.getvalue()])
    assert not (tmp_path / 'escape').exists()
    assert not (repository.root / '.ready').exists()


@pytest.fixture
def repository(tmp_path):
    # Only synthetic Git trees run locally; production must provide the isolated runner.
    def execute(args, cwd, *, env=None):
        environment = {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG')}
        environment.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0')
        return subprocess.run(args, cwd=cwd, env={**environment, **(env or {})}, check=True, capture_output=True).stdout
    def stream(args,cwd,*,env=None):
        with subprocess.Popen(args,cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env={**os.environ,**(env or {})}) as child:
            try:
                while chunk:=child.stdout.read1(65536):yield chunk
            finally:
                child.stdout.close()
                if child.poll() is None:child.terminate()
                child.wait()
    return Repository(tmp_path / 'project', execute=execute,stream=stream)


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


def test_review_contains_untracked_files_and_rejects_a_changed_tree(repository):
    repo = repository
    repo.create()
    head = repo.head()
    repo.write('new.txt', [b'reviewed\n'], expected=None)
    reviewed = repo.tree()
    assert '+reviewed' in repo.diff(reviewed)['output']
    repo.write('later.txt', [b'not reviewed\n'], expected=None)
    with pytest.raises(HTTPException) as error:
        repo.apply(head, reviewed)
    assert error.value.status_code == 409
    assert repo.head() == head


def test_project_git_history_and_staged_changes_are_not_modified(repository):
    repo = repository
    repo.create()
    repo.execute(['git', 'init', '--initial-branch=my-branch'], repo.working)
    repo.write('.gitmodules', [b'[submodule "lib"]\npath = lib\nurl = https://example.invalid/lib\n'], expected=None)
    repo.write('staged.txt', [b'keep staged\n'], expected=None)
    repo.execute(['git', 'add', 'staged.txt'], repo.working)
    before_index = repo.read('.git/index')
    before_head = repo.read('.git/HEAD')
    repo.apply(repo.head(), repo.tree())
    assert repo.read('.git/index') == before_index
    assert repo.read('.git/HEAD') == before_head


def test_whole_project_has_no_eight_mebibyte_limit(repository):
    repo = repository
    repo.create()
    digest = repo.write('assets/large.bin', (b'x' * 65536 for _ in range(160)), expected=None)
    assert digest == hashlib.sha256(b'x' * (10 * 1024 * 1024)).hexdigest()
    repo.apply(repo.head(), repo.tree())


def test_identical_initialization_retry_does_not_replace_existing_files(repository):
    repo = repository
    initial = repo.create()
    repo.write('keep.txt', [b'my new work'], expected=None)
    assert repo.create() == initial
    assert repo.read('keep.txt') == b'my new work'
    with pytest.raises(HTTPException):
        repo.create('https://example.invalid/different.git')
    assert repo.read('keep.txt') == b'my new work'


def test_database_owned_head_can_fail_without_publishing_a_git_object(repository):
    repo = repository
    initial = repo.create()
    repo.write('reviewed.txt', [b'new source'], expected=None)
    request = Repository(repo.root, execute=repo.execute, stream=repo.stream,saved_head=initial)
    result = request.apply(initial, request.tree())
    assert result != initial
    assert repo.head() == initial
    assert request.head() == initial
    published = Repository(repo.root, execute=repo.execute, stream=repo.stream,saved_head=result)
    assert not published.changes()


def test_linux_filename_with_backslash_is_an_ordinary_project_file(repository):
    repository.create()
    repository.write(r'src/example\name.txt',[b'actual file'],expected=None)
    assert (repository.working/r'src/example\name.txt').read_bytes()==b'actual file'

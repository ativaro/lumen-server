import hashlib
import json
import os
import tempfile
from pathlib import Path
import pytest
from fastapi import HTTPException
from server import code_project_tools as tools


def test_file_edits_are_real_hash_bound_and_bounded(tmp_path):
    (tmp_path/'main.py').write_text('value=1\n')
    with tools.Files(tmp_path, lambda: None) as files:
        old = files.read('main.py')
        files.write('main.py', 'value=2\n', old['sha256'])
        assert (tmp_path/'main.py').read_text() == 'value=2\n'
        with pytest.raises(HTTPException): files.write('main.py', 'stale', old['sha256'])
        files.write('tests/test_value.py', 'assert 2 == 2\n', None)
        assert 'tests/test_value.py' in files.snapshot()
        with pytest.raises(HTTPException): files.write('big.py', 'x'*(512*1024+1), None)
        files.delete('main.py', files.read('main.py')['sha256'])
        assert not (tmp_path/'main.py').exists()


@pytest.mark.parametrize('kind', ['symlink', 'parent_symlink', 'hardlink', 'git_config'])
def test_tampered_checkout_never_opens_external_files(tmp_path, kind):
    root=tmp_path/'project'; root.mkdir(); outside=tmp_path/'outside'; outside.write_text('synthetic private')
    if kind=='symlink': (root/'leak.py').symlink_to(outside)
    elif kind=='parent_symlink': (root/'sub').symlink_to(tmp_path, target_is_directory=True)
    elif kind=='hardlink': os.link(outside, root/'leak.py')
    else:
        (root/'.git').mkdir(); (root/'.git/config').write_text('[core]\nfsmonitor=/synthetic-never-execute\n')
    with tools.Files(root, lambda: None) as files:
        with pytest.raises(HTTPException): files.snapshot()
    assert outside.read_text() == 'synthetic private'


def test_cancelled_or_readonly_scope_cannot_change_files(tmp_path):
    (tmp_path/'main.py').write_text('old')
    active=True
    def check():
        if not active: raise HTTPException(409, 'synthetic cancelled')
    with tools.Files(tmp_path, check) as files:
        active=False
        with pytest.raises(HTTPException): files.write('main.py', 'new', hashlib.sha256(b'old').hexdigest())
    with tools.Files(tmp_path, lambda: None, readonly=True) as files:
        with pytest.raises(HTTPException): files.delete('main.py', hashlib.sha256(b'old').hexdigest())
    assert (tmp_path/'main.py').read_text() == 'old'


def test_workroot_requires_explicit_marker_dedicated_filesystem_and_permissions(monkeypatch):
    with tempfile.TemporaryDirectory(dir=os.environ['LUMEN_TEST_SOURCE_OBJECTS']) as directory:
        root = Path(directory)
        monkeypatch.delenv('LUMEN_CODING_WORK_ROOT', raising=False)
        with pytest.raises(HTTPException):
            with tools.workroot(): pass
        monkeypatch.setenv('LUMEN_CODING_WORK_ROOT', 'fixture')
        monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps({'fixture': {'path': str(root), 'marker':'synthetic', 'coding':True}}))
        (root/'.lumen-storage').write_text('wrong')
        with pytest.raises(HTTPException):
            with tools.workroot(): pass
        (root/'.lumen-storage').write_text('synthetic')
        with tools.workroot() as fd: assert os.fstat(fd).st_dev == root.stat().st_dev
        monkeypatch.setattr(tools,'system_devices',lambda:{root.stat().st_dev})
        # A marker does not override the deployment's system-disk exclusion.
        with pytest.raises(HTTPException):
            with tools.workroot(): pass
        assert sorted(p.name for p in root.iterdir()) == ['.lumen-storage']


@pytest.mark.parametrize('name', ['a'*252+'.py', 'ä'*126+'.py'], ids=['ascii-255','utf8-255'])
def test_seed_and_checkout_keep_valid_maximum_components(tmp_path,name):
    with tools.Files(tmp_path,lambda:None) as files:
        files._seed({name:'value=1\n','tests/test_value.py':'synthetic\n'})
        assert files.read(name)['text']=='value=1\n'
        files.write(name,'value=2\n',files.read(name)['sha256'])
        assert files.snapshot()[name]=='value=2\n'


@pytest.mark.parametrize('operation', ['snapshot', 'read'])
def test_revocation_after_real_tree_read_denies_returned_bytes(tmp_path, monkeypatch, operation):
    content = 'value=1\n'
    (tmp_path / 'main.py').write_text(content)
    active = True

    def check():
        if not active:
            raise HTTPException(403, 'synthetic revoked after read')

    original_tree = tools.tree

    def read_then_revoke(fd):
        nonlocal active
        value = original_tree(fd)
        assert value == {'main.py': content}
        active = False
        return value

    with tools.Files(tmp_path, check) as files:
        monkeypatch.setattr(tools, 'tree', read_then_revoke)
        with pytest.raises(HTTPException) as denied:
            files.snapshot() if operation == 'snapshot' else files.read('main.py')
        assert denied.value.status_code == 403
        assert files.calls == 1
    assert not active and (tmp_path / 'main.py').read_text() == content


def test_read_rechecks_authority_after_actual_dto_hash(tmp_path, monkeypatch):
    from types import SimpleNamespace

    content = 'value=1\n'
    (tmp_path / 'main.py').write_text(content)
    active = True

    def check():
        if not active:
            raise HTTPException(403, 'synthetic revoked during DTO')

    def digest_then_revoke(raw):
        nonlocal active
        assert raw == content.encode()
        value = hashlib.sha256(raw)
        active = False
        return value

    with tools.Files(tmp_path, check) as files:
        monkeypatch.setattr(tools, 'hashlib', SimpleNamespace(sha256=digest_then_revoke))
        with pytest.raises(HTTPException) as denied:
            files.read('main.py')
        assert denied.value.status_code == 403
        assert files.calls == 1
    assert not active and (tmp_path / 'main.py').read_text() == content


def test_post_read_checks_preserve_the_64_call_budget(tmp_path):
    (tmp_path / 'main.py').write_text('value=1\n')
    with tools.Files(tmp_path, lambda: None) as files:
        for _ in range(32):
            assert files.snapshot() == {'main.py': 'value=1\n'}
            assert files.read('main.py')['text'] == 'value=1\n'
        assert files.calls == 64
        with pytest.raises(HTTPException) as denied:
            files.snapshot()
        assert denied.value.status_code == 429
        assert files.calls == 65

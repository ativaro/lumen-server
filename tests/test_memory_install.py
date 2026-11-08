import hashlib
from pathlib import Path
import pytest
from server import memory_install as installer


@pytest.mark.parametrize('separate_stage', [False,True])
def test_setup_publishes_only_verified_authorized_runtime(tmp_path, monkeypatch, separate_stage):
    monkeypatch.setattr(installer, 'supported', lambda: True)
    monkeypatch.setattr(installer, 'FILES', (('model.onnx', 'test', 3),))
    monkeypatch.setattr(installer, 'MODEL_FILES', {'model.onnx': hashlib.sha256(b'abc').hexdigest()})
    calls = []
    def run(command):
        calls.append(command)
        if command[1:3] == ['-m', 'venv']:
            python = Path(command[-1]) / 'bin/python'
            python.parent.mkdir()
            python.touch()
    def download(url, path, digest, size):
        path.write_bytes(b'bad')
    home = tmp_path / 'search'
    staging = tmp_path/'scratch' if separate_stage else None
    if staging:
        staging.mkdir()
    def install(**kwargs):
        return installer.install(home,staging=staging,**kwargs)
    with pytest.raises(ValueError, match='Prüfsumme'):
        install(run=run, download=download, report=lambda _: None)
    assert not (home / 'env').exists() and not list(home.glob('.env-*'))
    def download(url, path, digest, size):
        path.write_bytes(b'abc')
    def check():
        if any('-c' in command for command in calls):
            raise PermissionError('revoked')
    with pytest.raises(PermissionError):
        install(run=run, download=download, report=lambda _: None, check=check)
    assert not (home / 'env').exists() and not list(home.glob('.env-*'))
    install(run=run, download=download, report=lambda _: None)
    assert (home / 'env/bin/python').is_file()
    assert (home / 'LICENSE').is_file()
    count = len([c for c in calls if 'install' in c])
    install(run=run, download=download, report=lambda _: None)
    assert len([c for c in calls if 'install' in c]) == count
    assert all('--require-hashes' in c and '--isolated' in c for c in calls if 'install' in c)
    if staging:
        assert not list(staging.iterdir())


def test_unsupported_setup_does_not_create_files(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, 'supported', lambda: False)
    with pytest.raises(ValueError, match='Textsuche'):
        installer.install(tmp_path/'absent', run=None, download=None, report=None)
    assert not (tmp_path/'absent').exists()


def test_only_current_admin_can_install(isolated_database, monkeypatch, tmp_path):
    from test_auth import account
    from server.db import connection
    client, user = account()
    monkeypatch.setenv('LUMEN_MEMORY_HOME', str(tmp_path/'search'))
    assert client.post('/api/memory/search-setup', json={}).status_code == 403
    called = []
    def install(home, **kwargs):
        kwargs['check']()
        called.append(home)
    monkeypatch.setattr(installer, 'install', install)
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    assert client.post('/api/memory/search-setup', json={}).status_code == 200
    assert called == [tmp_path/'search']
    with connection() as db:
        db.execute('UPDATE users SET admin=false WHERE id=%s', (user['id'],))
    assert client.post('/api/memory/search-setup', json={}).status_code == 403

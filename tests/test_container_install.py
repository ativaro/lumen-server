import json
import os
from pathlib import Path
import pytest
from server.container_install import prepare, read, setup_link

@pytest.fixture(autouse=True)
def ownership(monkeypatch):
    monkeypatch.setattr("server.container_install.own",lambda *_:None)


def test_prepare_preserves_keys_and_existing_data_on_repeated_start(tmp_path):
    state=tmp_path/'instance';state.mkdir()
    options=dict(origin='https://localhost:18449',bind='127.0.0.1',name='lumen-fresh',uid=os.getuid(),gid=os.getgid())
    first=prepare(state,**options)
    secret=(state/'.env').read_bytes()
    assert (state/'.env').stat().st_mode&0o777==0o600
    assert first['origin']==options['origin']
    (state/'app/retained').write_text('keep')
    assert prepare(state,**options)==first
    assert (state/'.env').read_bytes()==secret and (state/'app/retained').read_text()=='keep'
    assert 'LUMEN_SETUP_TOKEN=' in secret.decode()
    assert setup_link(state).startswith(options['origin']+'/#setup=')
    assert read(state)['name']=='lumen-fresh'
    with pytest.raises(ValueError,match='bereits'):
        prepare(state,**{**options,'origin':'https://other.example'})
    assert (state/'.env').read_bytes()==secret


@pytest.mark.parametrize('origin',['http://example.org','https://host/path','https://user:pw@host','https://host/#x','https://host\nBAD=x','https://host?x=1'])
def test_prepare_rejects_unsafe_origin_without_writing(tmp_path,origin):
    with pytest.raises(ValueError):prepare(tmp_path,origin=origin,bind='127.0.0.1',name='lumen',uid=os.getuid(),gid=os.getgid())
    assert not (tmp_path/'.env').exists()


def test_prepare_rejects_foreign_or_linked_state(tmp_path):
    (tmp_path/'foreign').write_text('keep')
    with pytest.raises(ValueError):prepare(tmp_path,origin='https://localhost:18449',bind='127.0.0.1',name='lumen',uid=os.getuid(),gid=os.getgid())
    (tmp_path/'foreign').unlink()
    outside=tmp_path/'outside';outside.mkdir();link=tmp_path/'instance';link.symlink_to(outside,target_is_directory=True)
    with pytest.raises(ValueError):prepare(link,origin='https://localhost:18449',bind='127.0.0.1',name='lumen',uid=os.getuid(),gid=os.getgid())
    assert not (outside/'.env').exists()

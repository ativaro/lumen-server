import pytest
from fastapi import HTTPException
from server import code_project_storage as snapshots


def test_snapshot_roundtrip_is_canonical_and_bounded():
    raw = snapshots.encode({'tests/test_sum.py': 'assert 1+1 == 2\n', 'main.py': 'value=2\n'})
    assert snapshots.decode(raw) == {'main.py': 'value=2\n', 'tests/test_sum.py': 'assert 1+1 == 2\n'}
    assert raw == snapshots.encode(dict(reversed(list(snapshots.decode(raw).items()))))
    with pytest.raises(HTTPException): snapshots.encode({'large.py': 'x' * (snapshots.MAX_FILE + 1)})


@pytest.mark.parametrize('name', ['/etc/passwd', '../escape', 'a/../escape', 'a//b', '.git/config',
                                  'nested/.git/HEAD', '.env', 'key.pem', 'a\\b', 'line\nbreak'])
def test_snapshot_rejects_paths_and_secret_or_git_configuration(name):
    with pytest.raises(HTTPException): snapshots.encode({name: 'synthetic'})


def test_snapshot_rejects_untrusted_shapes_and_excessive_count():
    for value in ([], {'a.py': 7}, {'a.py': '\x00'}, {'a':'file','a/b':'collision'}, {'a.py':'\ud800'}, {str(i)+'.py': '' for i in range(snapshots.MAX_FILES+1)}):
        with pytest.raises(HTTPException): snapshots.encode(value)
    with pytest.raises(HTTPException): snapshots.decode(b'{broken')


@pytest.mark.parametrize('name', ['a'*300+'.py', 'ä'*130+'.py', 'parent/'+'ä'*130+'.py'], ids=['ascii','utf8','nested-utf8'])
def test_snapshot_rejects_overlong_utf8_components(name):
    with pytest.raises(HTTPException) as error: snapshots.encode({name:'synthetic'})
    assert error.value.status_code==422


@pytest.mark.parametrize('name', ['a'*252+'.py', 'ä'*126+'.py'], ids=['ascii-255','utf8-255'])
def test_snapshot_accepts_255_byte_components(name):
    assert len(name.encode())==255
    assert snapshots.decode(snapshots.encode({name:'synthetic'}))=={name:'synthetic'}

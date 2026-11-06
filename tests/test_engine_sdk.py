import json

import pytest

from server import engine, engine_sdk as sdk_module
from test_engine_lifecycle import engines as engines


def test_each_private_profile_uses_locked_manifests_and_read_only_shared_code(engine_sdk, tmp_path):
    profile = tmp_path / 'private/config/opencode'
    profile.mkdir(parents=True)
    (profile / 'node_modules/old-package').mkdir(parents=True)
    outside = tmp_path / 'outside.txt'
    outside.write_text('Preserved outside cache target')
    (profile / 'node_modules/old-package/link').symlink_to(outside)
    (profile / 'session.txt').write_text('Preserved synthetic session')
    engine._prepare_sdk(profile)
    assert (profile / 'node_modules').is_symlink()
    assert (profile / 'node_modules').resolve() == engine_sdk / 'node_modules'
    for name in ('package.json', 'package-lock.json'):
        assert (profile / name).read_bytes() == (engine_sdk / name).read_bytes()
    assert (profile / 'session.txt').read_text() == 'Preserved synthetic session'
    assert outside.read_text() == 'Preserved outside cache target'
    engine._prepare_sdk(profile)
    assert (profile / 'node_modules').resolve() == engine_sdk / 'node_modules'


def test_profile_cache_links_never_modify_external_targets(engine_sdk, tmp_path):
    profile = tmp_path / 'private/config/opencode'
    profile.mkdir(parents=True)
    outside = tmp_path / 'outside'
    outside.mkdir()
    sentinel = outside / 'package.json'
    sentinel.write_text('Unchanged outside data')
    (profile / 'node_modules').symlink_to(outside, target_is_directory=True)
    (profile / 'package.json').symlink_to(sentinel)
    (profile / 'auth.json').write_text('Unchanged synthetic authentication')
    engine._prepare_sdk(profile)
    assert sentinel.read_text() == 'Unchanged outside data'
    assert (profile / 'auth.json').read_text() == 'Unchanged synthetic authentication'
    assert not (profile / 'package.json').is_symlink()
    assert (profile / 'node_modules').resolve() == engine_sdk / 'node_modules'


@pytest.mark.parametrize('linked', ['directory', 'parent'])
def test_external_configuration_directory_link_is_rejected(engine_sdk, tmp_path, linked):
    outside = tmp_path / 'outside'
    outside.mkdir()
    link = tmp_path / 'private'
    link.symlink_to(outside, target_is_directory=True)
    profile = link if linked == 'directory' else link / 'opencode'
    with pytest.raises(RuntimeError, match='unzulässige Verknüpfung'):
        engine._prepare_sdk(profile)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize('broken', ['missing', 'manifest', 'lock', 'version', 'entrypoint'])
def test_missing_or_invalid_sdk_rejects_engine_before_start(engines, engine_sdk, monkeypatch, broken):
    if broken == 'missing':
        monkeypatch.setattr(sdk_module, 'ENGINE_SDK', engine_sdk / 'missing')
    elif broken == 'manifest':
        (engine_sdk / 'package.json').write_text('null')
    elif broken == 'lock':
        (engine_sdk / 'package-lock.json').write_text('{}')
    elif broken == 'version':
        (engine_sdk / 'node_modules/@opencode-ai/plugin/package.json').write_text(json.dumps({'version': 'wrong'}))
    else:
        (engine_sdk / 'node_modules/@opencode-ai/plugin/dist/index.js').unlink()
    with pytest.raises(RuntimeError, match='vorgepackten Engine-Abhängigkeiten'):
        engine.engine('synthetic', candidate={})
    assert not engines.children and not engine._processes and not engine._pending

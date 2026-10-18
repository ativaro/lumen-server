import importlib.util
import os
from pathlib import Path
from unittest.mock import patch
import pytest

spec = importlib.util.spec_from_file_location('vault_qualification', Path(__file__).parents[1] / 'scripts/check_vault_isolated.py')
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


def test_environment_excludes_inherited_credentials_and_targets(tmp_path):
    with patch.dict(os.environ, {'AWS_SECRET_ACCESS_KEY': 'must-not-inherit', 'LUMEN_DATABASE_URL': 'must-not-use'}):
        env = harness.clean_environment(tmp_path)
    assert 'AWS_SECRET_ACCESS_KEY' not in env and 'LUMEN_DATABASE_URL' not in env
    assert env['HOME'] == str(tmp_path / 'home')
    assert env['LUMEN_STORAGE_ROOTS'] == '{}'
    assert env['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] == '1'


def test_secret_marker_guard_is_fail_closed_for_known_test_encodings():
    import base64
    secret = 'synthetic-qualification-canary'
    for value in (secret, base64.b64encode(secret.encode()), secret.encode().hex()):
        with pytest.raises(AssertionError, match='Synthetic secret marker leaked'):
            harness.assert_no_marker(value, secret)
    harness.assert_no_marker(b'{"reference":"entry-id"}', secret)


def test_same_network_namespace_is_rejected_before_test_execution():
    with pytest.raises(AssertionError, match='Host network still visible'):
        harness.isolation_check(str(Path('/proc/self/ns/net').readlink()), str(Path('/proc/self/ns/pid').readlink()))


def test_run_has_enforced_memory_cpu_and_scratch_limits():
    import resource
    import tempfile
    assert tempfile.gettempdir() == os.environ['TMPDIR']
    assert resource.getrlimit(resource.RLIMIT_AS) == (2 * 1024**3,) * 2
    assert resource.getrlimit(resource.RLIMIT_CPU) == (180,) * 2
    assert resource.getrlimit(resource.RLIMIT_FSIZE) == (256 * 1024**2,) * 2
    assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
    stats = os.statvfs('/qualification/run')
    assert stats.f_blocks * stats.f_frsize == 1024**3
    for path in ('/tmp', '/run'):
        stats = os.statvfs(path)
        assert stats.f_blocks * stats.f_frsize == 64 * 1024**2


def test_restore_tools_are_read_only_and_start_inside_resource_budget():
    import subprocess
    if 'LUMEN_RESTORE_NODE' not in os.environ or 'LUMEN_RESTORE_RESTIC' not in os.environ:
        pytest.skip('Explicit restore tools were not mounted')
    for name in ('NODE', 'RESTIC'):
        assert os.statvfs(os.environ['LUMEN_RESTORE_' + name]).f_flag & os.ST_RDONLY
    subprocess.run([os.environ['LUMEN_RESTORE_NODE'], '--max-old-space-size=256',
                    '--disable-wasm-trap-handler', '-e',
                    'if (!globalThis.crypto?.subtle) process.exit(1)'], check=True, timeout=10)
    subprocess.run([os.environ['LUMEN_RESTORE_RESTIC'], 'version'], check=True,
                   timeout=10, capture_output=True)

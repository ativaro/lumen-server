"""Pinned copies retain bounded buffers, integrity, cancellation and disk reserve."""
from collections import namedtuple
import hashlib
import io

import pytest

from server import source_stream


Usage = namedtuple('Usage', 'total used free')


def row(data):
    return dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())


def test_verified_copy_uses_bounded_reads_and_rewinds_a_verified_file(tmp_path):
    class BoundedFile(io.BufferedReader):
        def read(self, size=-1):
            assert 0 < size <= 1024**2
            return super().read(size)

    data = b'file contents\n' * 160000
    original = tmp_path / 'original'
    original.write_bytes(data)
    with BoundedFile(io.FileIO(original, 'r')) as source, (tmp_path / 'pinned').open('w+b') as output:
        source_stream.verified_copy(source, output, row(data), tmp_path)
        assert output.tell() == 0
        assert hashlib.file_digest(output, 'sha256').hexdigest() == row(data)['sha256']
    assert original.read_bytes() == data


@pytest.mark.parametrize('change', ['short', 'long', 'hash'])
def test_verified_copy_rejects_size_or_hash_mismatch(tmp_path, change):
    data = b'original file'
    version = row(data)
    if change == 'short':
        version['size'] += 1
    elif change == 'long':
        version['size'] -= 1
    else:
        version['sha256'] = '0' * 64
    with (tmp_path / 'pinned').open('w+b') as output, pytest.raises(ValueError, match='Version'):
        source_stream.verified_copy(io.BytesIO(data), output, version, tmp_path)


def test_verified_copy_uses_target_disk_reserve_before_reading(tmp_path, monkeypatch):
    calls = []
    total = 100 * 1024**3
    data = b'contents'
    free = total // 100 + len(data) - 1

    def disk_usage(directory):
        assert directory == tmp_path
        calls.append(directory)
        return Usage(total, total - free, free)

    class Unreadable(io.BytesIO):
        def read(self, size=-1):
            pytest.fail('An insufficient disk reserve must fail before reading the source')

    monkeypatch.setattr(source_stream.shutil, 'disk_usage', disk_usage)
    with (tmp_path / 'pinned').open('w+b') as output, pytest.raises(OSError, match='Speicher'):
        source_stream.verified_copy(Unreadable(data), output, row(data), tmp_path)
    assert calls and (tmp_path / 'pinned').stat().st_size == 0


def test_verified_copy_rechecks_free_space_during_a_large_transfer(tmp_path, monkeypatch):
    total = 10 * 1024**3
    reserve = 256 * 1024**2
    calls = []
    data = b'x' * (17 * 1024**2)

    def disk_usage(directory):
        calls.append(directory)
        free = 512 * 1024**2 if len(calls) <= 2 else reserve - 1
        return Usage(total, total - free, free)

    monkeypatch.setattr(source_stream.shutil, 'disk_usage', disk_usage)
    with (tmp_path / 'pinned').open('w+b') as output, pytest.raises(OSError, match='Speicher'):
        source_stream.verified_copy(io.BytesIO(data), output, row(data), tmp_path)
    assert len(calls) >= 3
    assert (tmp_path / 'pinned').stat().st_size < len(data)


def test_verified_copy_honors_cancellation_before_writing_a_chunk(tmp_path):
    data = b'cancel this transfer'

    def cancelled():
        raise RuntimeError('cancelled')

    with (tmp_path / 'pinned').open('w+b') as output, pytest.raises(RuntimeError, match='cancelled'):
        source_stream.verified_copy(io.BytesIO(data), output, row(data), tmp_path, check=cancelled)
    assert (tmp_path / 'pinned').stat().st_size == 0

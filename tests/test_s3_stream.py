"""Bounded adaptive S3 reads keep immutable-object and AEAD checks intact."""
import hashlib
import io
import random

from cryptography.exceptions import InvalidTag
import pytest

from server.storage_crypto import ObjectStream, S3Stream, header

MIB = 1024**2


class Client:
    def __init__(self, content, *, delta=0, fail_get=None, fail_body=False):
        self.content, self.delta = content, delta
        self.fail_get, self.fail_body = fail_get, fail_body
        self.ranges, self.bodies = [], []
        self.closed = False

    def head_object(self, **kwargs):
        assert kwargs == dict(Bucket="fixture", Key="object")
        return dict(ContentLength=len(self.content), ETag='"immutable-version"')

    def get_object(self, **kwargs):
        assert kwargs["Bucket"] == "fixture" and kwargs["Key"] == "object"
        assert kwargs["IfMatch"] == '"immutable-version"'
        start, end = map(int, kwargs["Range"][6:].split("-"))
        assert 0 <= start <= end < len(self.content)
        self.ranges.append((start, end))
        if len(self.ranges) == self.fail_get:
            raise RuntimeError("PreconditionFailed")
        data = self.content[start:end+1]
        data = data[:self.delta] if self.delta < 0 else data + b"x" * self.delta
        if self.fail_body:
            class Body(io.BytesIO):
                def read(self, size=-1):
                    raise OSError("Interrupted response")
            body = Body(data)
        else:
            body = io.BytesIO(data)
        self.bodies.append(body)
        return dict(Body=body)

    def close(self):
        self.closed = True


@pytest.fixture(scope="module")
def content():
    return random.Random(274).randbytes(20 * MIB + 123)


@pytest.mark.parametrize("plain", [b"", b"small immutable object"])
def test_cold_small_and_empty_reads_do_not_prefetch(plain):
    client = Client(plain)
    with S3Stream(client, "fixture", "object") as stream:
        assert stream.read(0) == b"" and client.ranges == []
        assert stream.read(1) + stream.read() == plain
        assert stream.read() == b""
        assert client.ranges == ([(0, len(plain)-1)] if plain else [])
    assert client.closed and all(body.closed for body in client.bodies)


def test_sequential_ranges_grow_to_four_mib_with_one_bounded_cache(content):
    client = Client(content)
    digest = hashlib.sha256()
    with S3Stream(client, "fixture", "object") as stream:
        while block := stream.read(128 * 1024):
            digest.update(block)
            assert len(stream.cached[1]) <= 4 * MIB
        assert digest.digest() == hashlib.sha256(content).digest()
    lengths = [end-start+1 for start, end in client.ranges]
    assert lengths[:3] == [MIB, 2 * MIB, 4 * MIB]
    assert len(client.ranges) == 7 and max(lengths) == 4 * MIB
    assert client.ranges[0][0] == 0 and client.ranges[-1][1] == len(content)-1
    assert all(current[0] == previous[1]+1 for previous, current in zip(client.ranges, client.ranges[1:]))
    assert client.closed and all(body.closed for body in client.bodies)


def test_random_backward_and_forward_seeks_reset_growth_but_keep_cache_hits(content):
    client = Client(content)
    with S3Stream(client, "fixture", "object") as stream:
        assert stream.read(8 * MIB) == content[:8 * MIB]
        assert len(stream.cached[1]) == 4 * MIB
        for position in (17 * MIB + 123, 2 * MIB + 37):
            stream.seek(position)
            assert stream.tell() == position
            assert stream.read(19) == content[position:position+19]
            assert client.ranges[-1][1]-client.ranges[-1][0]+1 == MIB
            before = len(client.ranges)
            stream.seek(-7, 1)
            assert stream.read(11) == content[position+12:position+23]
            assert len(client.ranges) == before
        stream.seek(-16, 2)
        assert stream.read(100) == content[-16:]
        before = len(client.ranges)
        stream.seek(123, 1)
        assert stream.read() == b"" and len(client.ranges) == before
        with pytest.raises(ValueError, match="Invalid seek"):
            stream.seek(-1)
        with pytest.raises(ValueError, match="Invalid seek"):
            stream.seek(0, 3)


def test_seek_to_next_block_is_a_cold_range_not_sequential_read_ahead(content):
    client = Client(content)
    with S3Stream(client, "fixture", "object") as stream:
        assert stream.read(1) == content[:1]
        stream.seek(MIB)
        assert stream.read(1) == content[MIB:MIB+1]
        assert client.ranges == [(0, MIB-1), (MIB, 2*MIB-1)]


def test_readinto_and_internal_seeks_preserve_sequential_growth(content):
    client = Client(content)
    with S3Stream(client, "fixture", "object") as stream:
        buffer = bytearray(128 * 1024)
        total = 0
        digest = hashlib.sha256()
        while True:
            stream.seek(total)  # AEAD seeks to its already-current record position too.
            count = stream.readinto(buffer)
            if not count:
                break
            total += count
            digest.update(buffer[:count])
        assert total == len(content) and digest.digest() == hashlib.sha256(content).digest()
        assert [b-a+1 for a,b in client.ranges[:3]] == [MIB, 2*MIB, 4*MIB]


@pytest.mark.parametrize("delta", [-1, 1])
def test_wrong_body_length_fails_closed_and_closes_response(content, delta):
    client = Client(content, delta=delta)
    with pytest.raises(ValueError, match="Invalid object range"):
        with S3Stream(client, "fixture", "object") as stream:
            stream.read(1)
    assert client.closed and client.bodies[0].closed


def test_etag_failure_on_a_later_range_is_not_retried_without_if_match(content):
    client = Client(content, fail_get=2)
    with pytest.raises(RuntimeError, match="PreconditionFailed"):
        with S3Stream(client, "fixture", "object") as stream:
            stream.read(3 * MIB)
    assert len(client.ranges) == 2 and client.closed
    assert all(body.closed for body in client.bodies)


def test_response_read_error_closes_body_and_client(content):
    client = Client(content, fail_body=True)
    with pytest.raises(OSError, match="Interrupted response"):
        with S3Stream(client, "fixture", "object") as stream:
            stream.read(1)
    assert client.closed and client.bodies[0].closed


def test_real_aead_layer_keeps_sha_seeks_and_authentication(content, monkeypatch):
    monkeypatch.setenv("LUMEN_SECRET_KEY", "synthetic adaptive S3 encryption key " * 2)
    raw = header(len(content))
    with ObjectStream(io.BytesIO(content), raw, b"fixture/object", encrypt=True) as encoder:
        encrypted = encoder.read()
    client = Client(encrypted)
    with S3Stream(client, "fixture", "object") as source:
        with ObjectStream(source, raw, b"fixture/object") as decoded:
            digest = hashlib.sha256()
            while block := decoded.read(128 * 1024):
                digest.update(block)
            assert digest.digest() == hashlib.sha256(content).digest()
            decoded.seek(2*MIB+19)
            assert decoded.read(137) == content[2*MIB+19:2*MIB+156]
    assert client.closed and all(body.closed for body in client.bodies)
    assert [b-a+1 for a,b in client.ranges[:3]] == [MIB, 2*MIB, 4*MIB]
    changed = bytearray(encrypted)
    changed[-1] ^= 1
    with pytest.raises(InvalidTag):
        with S3Stream(Client(changed), "fixture", "object") as source:
            with ObjectStream(source, raw, b"fixture/object") as decoded:
                decoded.read()

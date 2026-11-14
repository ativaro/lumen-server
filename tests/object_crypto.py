"""Seekable AES-GCM records; 64 KiB working chunks, authenticated object/length/order.

The fixed header is persisted with the object catalogue: retries use the identical
salt only after the plaintext hash matches. No plaintext fallback for tracked
objects. A changed header, moved record, truncation or wrong key fails closed.
"""

import io
import os
import struct
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CHUNK = 64 * 1024
HEADER = struct.Struct(">8sQ32s")
MAGIC = b"LUMOBJ01"
MAX_SIZE = 2**63 - 1  # PostgreSQL bigint / format bound; capacity is enforced by the storage budget.


def header(size):
    if not 0 <= size <= MAX_SIZE:
        raise ValueError("Object too large")
    return HEADER.pack(MAGIC, size, os.urandom(32))


def parameters(raw, context):
    magic, size, salt = HEADER.unpack(raw)
    if magic != MAGIC or size > MAX_SIZE:
        raise ValueError("Invalid encrypted object")
    secret = os.environ.get("LUMEN_SECRET_KEY", "")
    if len(secret) < 32:
        raise ValueError("Missing storage key")
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=b"lumen-object-v1\0" + context).derive(
        secret.encode()
    )
    return size, AESGCM(key)


def encoded_size(size):
    return HEADER.size + size + max(1, (size + CHUNK - 1) // CHUNK) * 16


class ObjectStream(io.RawIOBase):
    def __init__(self, source, raw, context, *, encrypt=False):
        self.source, self.raw, self.context, self.encrypt = source, raw, context, encrypt
        self.size, self.aes = parameters(raw, context)
        self.length = encoded_size(self.size) if encrypt else self.size
        self.position = 0
        self.cached = (-1, b"")
        if not encrypt:
            source.seek(0, 2)
            if source.tell() != encoded_size(self.size):
                raise ValueError("Truncated encrypted object")
            source.seek(0)
            if source.read(HEADER.size) != raw:
                raise ValueError("Changed encrypted header")
            self.record(0)  # Verify header binding even for an empty file.

    def record(self, index):
        if self.cached[0] == index:
            return self.cached[1]
        size = min(CHUNK, max(0, self.size - index * CHUNK))
        nonce = index.to_bytes(12, "big")
        aad = self.context + self.raw + nonce
        if self.encrypt:
            self.source.seek(index * CHUNK)
            plain = self.source.read(size)
            if len(plain) != size:
                raise ValueError("Changed source length")
            data = self.aes.encrypt(nonce, plain, aad)
        else:
            self.source.seek(HEADER.size + index * (CHUNK + 16))
            data = self.aes.decrypt(nonce, self.source.read(size + 16), aad)
        self.cached = (index, data)
        return data

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        if whence not in (0, 1, 2):
            raise ValueError("Invalid seek")
        value = offset + (self.position if whence == 1 else self.length if whence == 2 else 0)
        if value < 0:
            raise ValueError("Invalid seek")
        self.position = value
        return value

    def read(self, size=-1):
        end = self.length if size < 0 else min(self.length, self.position + size)
        result = bytearray()
        while self.position < end:
            if self.encrypt and self.position < HEADER.size:
                start = self.position
                data = self.raw
            else:
                offset = self.position - (HEADER.size if self.encrypt else 0)
                unit = CHUNK + (16 if self.encrypt else 0)
                index, start = divmod(offset, unit)
                data = self.record(index)
            count = min(end - self.position, len(data) - start)
            if count <= 0:
                raise ValueError("Invalid encrypted record")
            result.extend(data[start : start + count])
            self.position += count
        return bytes(result)

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)

    def close(self):
        self.cached = (-1, b"")
        self.source.close()
        super().close()


class S3Stream(io.RawIOBase):
    """Seekable S3 ranges; sequential reads grow from 1 MiB to one 4 MiB cache."""

    def __init__(self, client, bucket, key):
        self.client, self.bucket, self.key = client, bucket, key
        meta = client.head_object(Bucket=bucket, Key=key)
        self.size, self.etag = meta["ContentLength"], meta["ETag"]
        if self.size > encoded_size(MAX_SIZE):
            raise ValueError("Object too large")
        self.position = 0
        self.cached = (-1, b"")
        self.window = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        if whence not in (0, 1, 2):
            raise ValueError("Invalid seek")
        value = offset + (self.position if whence == 1 else self.size if whence == 2 else 0)
        if value < 0:
            raise ValueError("Invalid seek")
        if value != self.position:
            self.window = 0
        self.position = value
        return value

    def read(self, size=-1):
        remaining = max(0, self.size - self.position)
        size = remaining if size < 0 else min(size, remaining)
        if not size:
            return b""
        result = bytearray()
        while len(result) < size:
            start, cached = self.cached
            if not start <= self.position < start + len(cached):
                sequential = self.window and self.position == start + len(cached)
                window = min(self.window * 2, 4 * 1024**2) if sequential else 1024**2
                start = self.position if sequential else self.position // (1024**2) * (1024**2)
                count = min(window, self.size - start)
                response = self.client.get_object(
                    Bucket=self.bucket,
                    Key=self.key,
                    Range=f"bytes={start}-{start + count - 1}",
                    IfMatch=self.etag,
                )
                with response["Body"] as body:
                    data = body.read(count + 1)
                if len(data) != count:
                    raise ValueError("Invalid object range")
                self.cached = (start, data)
                self.window = window
            offset = self.position - start
            data = self.cached[1][offset : offset + size - len(result)]
            result.extend(data)
            self.position += len(data)
        return bytes(result)

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)

    def close(self):
        self.cached = (-1, b"")
        self.client.close()
        super().close()

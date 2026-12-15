"""Python's shipped crypto decoder is the independent format oracle for Rust writes."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest

from object_crypto import ObjectStream, header
from database import connection
from object_store import Objects, RawObjects
from test_rust_content import destination as destination
from test_rust_access import rust_test_database_url
from test_rust_queue import queue_binary as queue_binary


def test_rust_encryption_is_byte_compatible_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_SECRET_KEY", "synthetic-storage-key-never-used-outside-test")
    cases = []
    for size in [0, 1, 65535, 65536, 65537, 262177]:
        data = bytes(i % 251 for i in range(size))
        source, output, raw = [tmp_path / f"{size}.{suffix}" for suffix in ["plain", "encoded", "header"]]
        source.write_bytes(data)
        raw.write_bytes(header(size))
        cases.append(dict(source=str(source), output=str(output), header=str(raw),
                          context="local/fixture-" + str(size), sha256=hashlib.sha256(data).hexdigest()))
    fixture = tmp_path / "vectors.json"
    fixture.write_text(json.dumps({"cases": cases}))
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["cargo", "test", "--locked", "--manifest-path", str(root / "rust/Cargo.toml"),
        "--lib", "file_write::tests::python_codec_vectors", "--", "--ignored", "--exact"],
        env={**os.environ, "LUMEN_RUST_TEST_FIXTURE": str(fixture)}, capture_output=True, text=True, timeout=180)
    assert os.environ["LUMEN_SECRET_KEY"] not in result.stdout + result.stderr
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    for case in cases:
        data, raw = Path(case["source"]).read_bytes(), Path(case["header"]).read_bytes()
        expected = ObjectStream(io.BytesIO(data), raw, case["context"].encode(), encrypt=True).read()
        actual = Path(case["output"]).read_bytes()
        assert actual == expected
        with ObjectStream(io.BytesIO(actual), raw, case["context"].encode()) as decoded:
            assert decoded.read() == data


def put(binary, tmp_path, location, source, key, encrypted):
    fixture = tmp_path / "storage-write.json"
    result = tmp_path / "status.txt"
    fixture.touch(mode=0o600, exist_ok=True)
    fixture.write_text(json.dumps(dict(url=rust_test_database_url(), target=location["id"], key=key,
        source=str(source), encrypted=encrypted, result=str(result))))
    try:
        run = subprocess.run([binary, "--exact", "file_write::tests::storage_probe", "--ignored"],
            env={**os.environ, "LUMEN_RUST_TEST_FIXTURE": str(fixture)}, capture_output=True, text=True, timeout=60)
        assert rust_test_database_url() not in run.stdout + run.stderr
        assert run.returncode == 0, run.stdout + run.stderr
        return int(result.read_text())
    finally:
        fixture.unlink(missing_ok=True)


@pytest.mark.parametrize("destination", ["local", "filesystem", "s3"], indirect=True)
@pytest.mark.parametrize("encrypted", [False, True])
@pytest.mark.parametrize("size", [0, 9 * 1024 * 1024 + 17])
def test_rust_writes_read_by_python_with_retry_and_conflict(destination, queue_binary, tmp_path, encrypted, size):
    _, _, location = destination
    key = str(uuid4())
    source = tmp_path / "input.bin"
    data = (bytes(range(251)) * (size // 251 + 1))[:size]
    source.write_bytes(data)
    assert put(queue_binary, tmp_path, location, source, key, encrypted) == 200
    with Objects(location).open(key) as decoded:
        assert decoded.read() == data
    with RawObjects(location).open(key) as encoded:
        first = hashlib.file_digest(encoded, "sha256").hexdigest()
    assert put(queue_binary, tmp_path, location, source, key, encrypted) == 200
    with RawObjects(location).open(key) as encoded:
        assert hashlib.file_digest(encoded, "sha256").hexdigest() == first
    source.write_bytes(b"different")
    assert put(queue_binary, tmp_path, location, source, key, encrypted) == 409
    with Objects(location).open(key) as decoded:
        assert decoded.read() == data
    with connection() as db:
        row = db.execute("SELECT size,sha256,header FROM storage_objects WHERE target_id=%s AND key=%s", (location["id"], key)).fetchone()
        assert row["size"] == size and row["sha256"] == hashlib.sha256(data).hexdigest()
        assert (row["header"] is not None) == encrypted
        assert db.execute("SELECT count(*) AS n FROM pg_stat_activity WHERE application_name='lumen-rust-storage-writer' AND datname=current_database()").fetchone()["n"] == 0


@pytest.mark.parametrize("destination", ["local", "filesystem", "s3"], indirect=True)
def test_raw_existing_object_is_never_overwritten(destination, queue_binary, tmp_path):
    _, _, location = destination
    key = str(uuid4())
    RawObjects(location).put(key, io.BytesIO(b"original"))
    source = tmp_path / "conflict.bin"
    source.write_bytes(b"x" * (9 * 1024 * 1024))
    assert put(queue_binary, tmp_path, location, source, key, False) == 409
    with RawObjects(location).open(key) as current:
        assert current.read() == b"original"


@pytest.mark.parametrize("destination", [pytest.param("s3-in-process", id="s3")], indirect=True)
@pytest.mark.parametrize("failure", ["error-in-200", "lost-success-reply"])
def test_multipart_failure_abort_and_uncertain_reply(destination, queue_binary, tmp_path, monkeypatch, failure):
    from moto.s3.responses import S3Response
    original = S3Response._key_response_post
    completed = []

    def controlled(self, request, body, bucket_name, query, key_name):
        if "uploadId" not in query:
            return original(self, request, body, bucket_name, query, key_name)
        assert request.headers.get("If-None-Match", request.headers.get("if-none-match")) == "*"
        completed.append(key_name)
        if failure == "error-in-200":
            return 200, {}, "<Error><Code>InternalError</Code></Error>"
        original(self, request, body, bucket_name, query, key_name)
        return 503, {}, "<Error><Code>ServiceUnavailable</Code></Error>"

    monkeypatch.setattr(S3Response, "_key_response_post", controlled)
    _, _, location = destination
    key = str(uuid4())
    source = tmp_path / "multipart.bin"
    data = b"m" * (9 * 1024 * 1024)
    source.write_bytes(data)
    assert put(queue_binary, tmp_path, location, source, key, True) == (503 if failure == "error-in-200" else 200)
    assert len(completed) == 1, "Uncertain completion was blindly retried"
    client = RawObjects(location).s3()
    try:
        assert not client.list_multipart_uploads(Bucket=location["config"]["bucket"]).get("Uploads")
    finally:
        client.close()
    if failure == "lost-success-reply":
        with Objects(location).open(key) as decoded:
            assert decoded.read() == data


def test_storage_budget_and_shared_writer_lock(destination, queue_binary, tmp_path):
    _, _, location = destination
    key = str(uuid4())
    source = tmp_path / "budget.bin"
    source.write_bytes(b"d" * 1048576)
    with connection() as db:
        db.execute("UPDATE storage_targets SET budget_bytes=1048576 WHERE id=%s", (location["id"],))
    assert put(queue_binary, tmp_path, location, source, key, True) == 507
    root = Path(os.environ["LUMEN_DATA"]) / "files"
    with connection() as db:
        assert not db.execute("SELECT 1 FROM storage_objects WHERE target_id=%s AND key=%s", (location["id"], key)).fetchone()
        db.execute("UPDATE storage_targets SET budget_bytes=1073741824 WHERE id=%s", (location["id"],))
        db.commit()
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("filesystem:" + str(root.stat().st_dev),))
        # A wait ends before an app gives up (iPhone: 20 s without data): with the answer "busy".
        started = time.monotonic()
        assert put(queue_binary, tmp_path, location, source, key, True) == 503
        assert time.monotonic() - started < 10
        with ThreadPoolExecutor(1) as pool:
            # A second writer waits for the disk instead of being refused.
            waiting = pool.submit(put, queue_binary, tmp_path, location, source, key, True)
            time.sleep(3)
            assert not waiting.done()
            db.commit()
            assert waiting.result() == 200


def test_writer_cannot_follow_symlink_or_escape_root(destination, queue_binary, tmp_path):
    _, _, location = destination
    source = tmp_path / "source"
    source.write_bytes(b"new content")
    key = str(uuid4())
    outside = tmp_path / "outside"
    outside.write_bytes(b"keep")
    root = Path(os.environ["LUMEN_DATA"]) / "files"
    root.mkdir(exist_ok=True, parents=True)
    (root / key).symlink_to(outside)
    assert put(queue_binary, tmp_path, location, source, key, False) == 404
    assert outside.read_bytes() == b"keep"
    assert put(queue_binary, tmp_path, location, source, "../outside", False) == 409
    assert outside.read_bytes() == b"keep"
    assert not list(root.glob(".upload-*"))

import io
import pytest
from server.storage_multipart import put


def test_multipart_is_conditional_seekable_and_aborts_on_failure():
    content = b"0123456789abcdef" * 1024**2

    class Client:
        aborted = False
        fail = False
        parts = []

        def create_multipart_upload(self, **kw):
            return {"UploadId": "temporary"}

        def upload_part(self, **kw):
            source = kw["Body"]
            length = source.seek(0, 2)
            source.seek(0)
            data = bytearray()
            while chunk := source.read(128 * 1024):
                data.extend(chunk)
            assert len(data) == length
            self.parts.append(bytes(data))
            if self.fail:
                raise OSError("interrupted")
            return {"ETag": str(kw["PartNumber"])}

        def complete_multipart_upload(self, **kw):
            assert kw["IfNoneMatch"] == "*"
            assert [p["PartNumber"] for p in kw["MultipartUpload"]["Parts"]] == [1, 2]
            return {"complete": True}

        def abort_multipart_upload(self, **kw):
            self.aborted = True

    client = Client()
    assert put(client, "bucket", "key", io.BytesIO(content)) == {"complete": True}
    assert b"".join(client.parts) == content
    client.fail = True
    with pytest.raises(OSError):
        put(client, "bucket", "key", io.BytesIO(content))
    assert client.aborted

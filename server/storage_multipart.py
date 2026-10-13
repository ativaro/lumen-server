"""Conditional S3 creation, with seekable parts and bounded transport buffers."""

import io
import math


class Part(io.RawIOBase):
    def __init__(self, source, start, length):
        self.source, self.start, self.length, self.position = source, start, length, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        if whence not in (0, 1, 2):
            raise ValueError("Invalid seek")
        position = offset + (self.position if whence == 1 else self.length if whence == 2 else 0)
        if position < 0:
            raise ValueError("Invalid seek")
        self.position = position
        return position

    def read(self, size=-1):
        length = max(0, self.length - self.position)
        self.source.seek(self.start + self.position)
        data = self.source.read(length if size < 0 else min(size, length))
        self.position += len(data)
        return data


def put(client, bucket, key, source):
    source.seek(0, 2)
    size = source.tell()
    source.seek(0)
    if size <= 8 * 1024**2:
        return client.put_object(Bucket=bucket, Key=key, Body=source, IfNoneMatch="*")
    upload = client.create_multipart_upload(Bucket=bucket, Key=key)["UploadId"]
    part_size = max(8 * 1024**2, math.ceil(size / 10000))
    try:
        parts = []
        for number, start in enumerate(range(0, size, part_size), 1):
            with Part(source, start, min(part_size, size - start)) as body:
                response = client.upload_part(
                    Bucket=bucket, Key=key, UploadId=upload, PartNumber=number, Body=body
                )
            parts.append({"PartNumber": number, "ETag": response["ETag"]})
        return client.complete_multipart_upload(
            Bucket=bucket, Key=key, UploadId=upload, MultipartUpload={"Parts": parts}, IfNoneMatch="*"
        )
    except BaseException:
        try:
            client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload)
        except Exception:
            pass
        raise

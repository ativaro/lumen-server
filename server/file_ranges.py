"""Single-range downloads over immutable, seekable storage objects."""

import asyncio
import re
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask


class _Response(StreamingResponse):
    def __init__(self, *args, source, lifetime, **kwargs):
        self.source, self.lifetime = source, lifetime
        super().__init__(*args, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            async with asyncio.timeout(self.lifetime):
                await super().__call__(scope, receive, send)
        except TimeoutError:
            pass
        finally:
            self.source.close()


def response(source, size, checksum, request, *, headers, media_type, validate=None, lifetime=None):
    if validate:
        try:
            validate()
        except BaseException:
            source.close()
            raise
    etag = '"' + checksum + '"'
    headers = dict(headers, **{"ETag": etag, "Accept-Ranges": "bytes"})
    start, end, status = 0, size - 1, 200
    requested = request.headers.get("range") if request else None
    if_range = request.headers.get("if-range") if request else None
    if requested and (not if_range or if_range == etag):
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
        try:
            if not match or not any(match.groups()) or not size:
                raise ValueError()
            first, last = match.groups()
            if first:
                start, end = int(first), min(int(last), size - 1) if last else size - 1
            else:
                if int(last) <= 0:
                    raise ValueError()
                start = max(0, size - int(last))
            if start > end or start >= size:
                raise ValueError()
        except ValueError:
            source.close()
            raise HTTPException(
                416, "Ungültiger Dateibereich.", headers={"Content-Range": f"bytes */{size}"}
            ) from None
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(max(0, end - start + 1))

    def chunks():
        try:
            source.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                data = source.read(min(128 * 1024, remaining))
                if validate:
                    validate()
                if not data:
                    raise OSError("Datei unvollständig.")
                remaining -= len(data)
                yield data
        finally:
            source.close()

    return _Response(
        chunks(),
        source=source,
        lifetime=lifetime,
        status_code=status,
        headers=headers,
        media_type=media_type,
        background=BackgroundTask(source.close),
    )

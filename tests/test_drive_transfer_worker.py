"""Actual desktop ticket/transport code against the server with disposable identities."""

import hashlib
import io
import os
from pathlib import Path
import sys

from test_auth import account
from test_project_sync import paired


def test_ticket_upload_download_resume_and_cleanup(isolated_database, tmp_path, monkeypatch):
    source = Path(os.environ["LUMEN_DESKTOP_SOURCE"])
    monkeypatch.syspath_prepend(str(source))
    sys.path.append(os.environ["LUMEN_NATIVE_SITE"])
    import drive_sync as sync
    import drive_transport as transport
    import lumen_connect
    import lumen_transfers as transfers
    from lumen_store import Store

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "server"))
    owner, user = account()
    client, device = paired(owner, ["drive"])
    config = dict(server="https://test.invalid", token=device["token"])
    monkeypatch.setattr(lumen_connect, "read_config", lambda: config)

    def json_request(config, path, body=None):
        response = client.get(path) if body is None else client.post(path, json=body)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(lumen_connect, "request", json_request)
    calls, lost = [], [True]

    class Response(io.BytesIO):
        def __init__(self, response):
            super().__init__(response.content)
            self.headers, self.status = response.headers, response.status_code

    class Opener:
        def open(self, req, timeout):
            calls.append((req.get_method(), req.full_url, dict(req.header_items())))
            response = client.request(
                req.get_method(),
                req.full_url.replace(config["server"], ""),
                content=req.data,
                headers=dict(req.header_items()),
            )
            response.raise_for_status()
            if req.get_method() == "PUT" and "offset=4194304" in req.full_url and lost[0]:
                lost[0] = False
                raise OSError("connection lost after confirmed server write")
            return Response(response)

    monkeypatch.setattr(transport, "opener", lambda _: Opener())
    store = Store(tmp_path / "desktop")
    file = tmp_path / "large.bin"
    file.write_bytes(b"0123456789abcdef" * (1024**2 * 5))
    workspace = str(user["workspace_id"])
    import pytest

    ticket = transfers.create(
        store,
        "drive-upload",
        [str(file)],
        "lumen-drive://" + workspace,
        drive=dict(scope=sync.scope(config), space=workspace, folder=None, previous={}),
    )
    with pytest.raises(OSError):
        transfers.execute(store, ticket["id"])
    calls.clear()
    transfers.execute(Store(store.directory), ticket["id"])
    writes = [url for method, url, _ in calls if method == "PUT"]
    assert writes and writes[0].endswith("offset=8388608")
    rows = client.get("/bridge/drive/inventory", params={"workspace": workspace}).json()["items"]
    assert len(rows) == 1
    row = rows[0]
    assert row["sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
    target = tmp_path / "downloads"
    target.mkdir()
    address = f"lumen-drive://{workspace}/file/{row['family']}/{row['name']}"
    download = transfers.create(
        store, "drive-download", [address], str(target), drive=dict(scope=sync.scope(config))
    )
    original = transport.download
    fail = [True]

    def interrupt(config, root, row, progress):
        def report(done, total):
            progress(done, total)
            if done >= 2 * 1024**2 and fail[0]:
                fail[0] = False
                raise OSError("download disconnected")

        return original(config, root, row, report)

    monkeypatch.setattr(transport, "download", interrupt)
    with pytest.raises(OSError):
        transfers.execute(store, download["id"])
    assert not (target / file.name).exists()
    calls.clear()
    transfers.execute(Store(store.directory), download["id"])
    ranges = [headers.get("Range") for method, _, headers in calls if method == "GET"]
    assert "bytes=2097152-" in ranges
    assert (target / file.name).read_bytes() == file.read_bytes()
    # Crash after cleanup but before terminal status needs no new transfer.
    completed = transfers.update(store, download["id"], transfer_done=True)
    transfers.cleanup(store, completed)
    transfers.execute(store, download["id"])
    transfers.cleanup(store, completed)
    assert (target / file.name).exists()

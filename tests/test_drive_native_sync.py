import io
import os
import sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from server.app import app
from test_auth import account


def test_native_drive_roundtrip_conflicts_rename_delete_and_missing_mount(
    isolated_database, tmp_path, monkeypatch
):
    source = Path(
        os.environ.get("LUMEN_DESKTOP_SOURCE", Path(__file__).resolve().parents[2] / "lumen-search-qml/files")
    )
    if not (source / "drive_sync.py").exists():
        pytest.skip("Native Drive source required")
    monkeypatch.syspath_prepend(str(source))
    if os.environ.get("LUMEN_NATIVE_SITE"):
        sys.path.append(os.environ["LUMEN_NATIVE_SITE"])
    pytest.importorskip("gi")
    import drive_sync as sync
    import drive_transport
    import lumen_connect

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "objects"))
    monkeypatch.setattr(sync, "HOME", tmp_path / "state")
    owner, user = account()
    device = owner.post("/api/devices", json=dict(name="Drive", capabilities=["drive"])).json()
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    config = dict(server="https://test.invalid", token=device["token"])
    monkeypatch.setattr(lumen_connect, "read_config", lambda: config)

    def request(config, path, body=None):
        r = client.get(path) if body is None else client.post(path, json=body)
        r.raise_for_status()
        return r.json()

    monkeypatch.setattr(lumen_connect, "request", request)

    class Opener:
        def open(self, req, timeout):
            data = req.data
            if data is not None and not isinstance(data, bytes):
                data = b"".join(data)
            r = client.request(
                req.get_method(),
                req.full_url.replace("https://test.invalid", ""),
                content=data,
                headers=dict(req.header_items()),
            )
            r.raise_for_status()
            return io.BytesIO(r.content)

    monkeypatch.setattr(drive_transport, "opener", lambda _: Opener())
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "Docs").mkdir()
    (a / "Docs" / "hello.txt").write_text("Desktop")
    workspace = str(user["workspace_id"])
    root = sync.configure(a, workspace)
    sync.synchronize(root["id"])
    assert sync.read()["roots"][0]["status"] == "Synchronisiert"
    # Separate desktop state, same paired account for this adapter probe.
    monkeypatch.setattr(sync, "HOME", tmp_path / "state-b")
    second = sync.configure(b, workspace)
    sync.synchronize(second["id"])
    assert (b / "Docs" / "hello.txt").read_text() == "Desktop"
    page = client.get("/bridge/drive/inventory", params={"workspace": workspace}).json()
    assert len(page["items"]) == 1
    (b / "Docs" / "hello.txt").write_text("Offline B")
    monkeypatch.setattr(sync, "HOME", tmp_path / "state")
    (a / "Docs" / "hello.txt").write_text("Changed A")
    sync.synchronize(root["id"])
    monkeypatch.setattr(sync, "HOME", tmp_path / "state-b")
    sync.synchronize(second["id"])
    conflicts = sync.read()["roots"][0]["conflicts"]
    assert len(conflicts) == 1
    assert (b / "Docs" / "hello.txt").read_text() == "Offline B"
    sync.choose(second["id"], next(iter(conflicts)), "server")
    sync.synchronize(second["id"])
    assert (b / "Docs" / "hello.txt").read_text() == "Changed A"
    # Local replacement is archived, not silently destroyed.
    assert any(p.read_text() == "Offline B" for p in (b / ".lumen-drive/history").iterdir())
    (b / "Docs").rename(b / "Renamed")
    sync.synchronize(second["id"])
    monkeypatch.setattr(sync, "HOME", tmp_path / "state")
    sync.synchronize(root["id"])
    assert (a / "Renamed" / "hello.txt").read_text() == "Changed A"
    (a / "Renamed" / "hello.txt").unlink()
    (a / "Renamed").rmdir()
    sync.synchronize(root["id"])
    monkeypatch.setattr(sync, "HOME", tmp_path / "state-b")
    sync.synchronize(second["id"])
    assert not (b / "Renamed").exists()
    # Restore a deleted folder and file in the browser, then download again.
    remote_folder = owner.get("/api/drive/inventory", params={"workspace": workspace}).json()["folders"][0]
    assert (
        owner.patch(
            "/api/file-folders/" + remote_folder["id"],
            json=dict(
                name=remote_folder["name"], parent_id=None, revision=remote_folder["revision"], trashed=False
            ),
        ).status_code
        == 200
    )
    old = owner.get("/api/drive/inventory", params={"workspace": workspace}).json()["items"][0]
    assert (
        owner.patch(
            "/api/files/" + old["id"],
            json=dict(name=old["name"], folder_id=old["folder_id"], revision=old["revision"], trashed=False),
        ).status_code
        == 200
    )
    sync.synchronize(second["id"])
    assert (b / "Renamed" / "hello.txt").read_text() == "Changed A"
    # A committed upload with a lost response is recovered even if local bytes changed meanwhile.
    original = Opener.open
    lost = [True]

    def interrupted(self, req, timeout):
        result = original(self, req, timeout)
        if req.full_url.endswith("/upload") and lost[0]:
            lost[0] = False
            raise OSError("Lost response")
        return result

    monkeypatch.setattr(Opener, "open", interrupted)
    (b / "Renamed" / "hello.txt").write_text("Before lost reply")
    with pytest.raises(OSError, match="Lost response"):
        sync.synchronize(second["id"])
    (b / "Renamed" / "hello.txt").write_text("After lost reply")
    sync.synchronize(second["id"])
    files = client.get("/bridge/drive/inventory", params={"workspace": workspace}).json()["items"]
    assert len(files) == 1
    assert client.get("/bridge/drive/files/" + files[0]["id"] + "/content").content == b"After lost reply"
    # Local edits during a download must not be overwritten.
    monkeypatch.setattr(sync, "HOME", tmp_path / "state")
    sync.synchronize(root["id"])
    (b / "Renamed" / "hello.txt").write_text("Next server change")
    monkeypatch.setattr(sync, "HOME", tmp_path / "state-b")
    sync.synchronize(second["id"])
    monkeypatch.setattr(sync, "HOME", tmp_path / "state")
    download = drive_transport.download

    def changed_during_download(*args, **kwargs):
        result = download(*args, **kwargs)
        (a / "Renamed" / "hello.txt").write_text("Concurrent local edit")
        return result

    monkeypatch.setattr(drive_transport, "download", changed_during_download)
    with pytest.raises(ValueError, match="inzwischen"):
        sync.synchronize(root["id"])
    assert (a / "Renamed" / "hello.txt").read_text() == "Concurrent local edit"
    monkeypatch.setattr(drive_transport, "download", download)
    # A symlink added after setup aborts the scope without traversing it.
    (a / "outside").symlink_to(tmp_path / "objects", target_is_directory=True)
    with pytest.raises(ValueError, match="Symbolische"):
        sync.synchronize(root["id"])
    (a / "outside").unlink()
    monkeypatch.setattr(sync, "HOME", tmp_path / "state-b")
    # A selected subfolder relinquishes a file moved outside its scope, preserving local history.
    c = tmp_path / "c"
    c.mkdir()
    monkeypatch.setattr(sync, "HOME", tmp_path / "state-c")
    third = sync.configure(c, workspace, remote_folder["id"])
    sync.synchronize(third["id"])
    assert (c / "hello.txt").read_text() == "Next server change"
    moved = client.get("/bridge/drive/inventory", params={"workspace": workspace}).json()["items"][0]
    assert (
        owner.patch(
            "/api/files/" + moved["id"],
            json=dict(name=moved["name"], folder_id=None, revision=moved["revision"]),
        ).status_code
        == 200
    )
    sync.synchronize(third["id"])
    assert not (c / "hello.txt").exists()
    assert any(p.read_text() == "Next server change" for p in (c / ".lumen-drive/history").iterdir())
    monkeypatch.setattr(sync, "HOME", tmp_path / "state-b")
    # A missing/replaced mount is never interpreted as deleting every remote file.
    b.rename(tmp_path / "disconnected")
    b.mkdir()
    with pytest.raises(ValueError, match="ersetzt"):
        sync.synchronize(second["id"])
    remote = client.get("/bridge/drive/inventory", params={"workspace": workspace}).json()
    assert len(remote["items"]) == 1 and not remote["items"][0]["trashed"]

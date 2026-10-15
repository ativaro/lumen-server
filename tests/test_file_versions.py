from concurrent.futures import ThreadPoolExecutor
from test_auth import account
from server.files import storage


def test_explicit_versions_preserve_bytes_and_reject_stale_replacements(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, user = account()
    b, _ = account()

    def upload(content, replaces=None):
        data = {"workspace": str(user["workspace_id"])}
        if replaces:
            data["replaces"] = replaces
        return a.post("/api/files", data=data, files={"file": ("report.txt", content, "text/plain")})

    first = upload(b"first").json()
    assert upload(b"no permission").status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda text: upload(text, first["id"]), [b"second", b"competing"]))
    assert sorted(r.status_code for r in responses) in ([200, 409], [200, 503])
    # A busy target may reject before CAS; retry still cannot replace a stale head.
    assert upload(b"retry", first["id"]).status_code == 404
    current = next(r.json() for r in responses if r.status_code == 200)
    assert current["version"] == 2 and current["family"] == first["id"]
    assert a.get("/api/files/" + first["id"] + "/content").content == b"first"
    assert len(list(storage().iterdir())) == 2
    assert b.get("/api/files/" + first["id"] + "/versions").status_code == 404
    restored = a.post("/api/files/" + first["id"] + "/restore", params={"replaces": current["id"]}, json={})
    assert restored.status_code == 200 and restored.json()["version"] == 3
    assert a.get("/api/files/" + restored.json()["id"] + "/content").content == b"first"
    assert (
        a.post(
            "/api/files/" + first["id"] + "/restore", params={"replaces": current["id"]}, json={}
        ).status_code
        == 409
    )
    visible = a.get(
        "/api/files", params={"workspace": str(user["workspace_id"]), "name": "report.txt"}
    ).json()
    assert len(visible) == 1 and visible[0]["id"] == restored.json()["id"]
    monkeypatch.setenv("LUMEN_WORKSPACE_QUOTA_BYTES", "1")
    assert upload(b"full", restored.json()["id"]).status_code == 413
    assert len(list(storage().iterdir())) == 3


def test_full_disk_and_cancelled_upload_leave_previous_file_intact(isolated_database, monkeypatch, tmp_path):
    import asyncio
    import errno
    import io
    from unittest.mock import AsyncMock
    from fastapi import UploadFile
    from server.files import accept_upload as save

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, user = account()
    first = a.post(
        "/api/files",
        data={"workspace": str(user["workspace_id"])},
        files={"file": ("saved.txt", b"keep", "text/plain")},
    ).json()
    with monkeypatch.context() as context:

        def full(_):
            raise OSError(errno.ENOSPC, "Full test disk")

        context.setattr("server.files.os.fsync", full)
        failed = a.post(
            "/api/files",
            data={"workspace": str(user["workspace_id"]), "replaces": first["id"]},
            files={"file": ("saved.txt", b"new", "text/plain")},
        )
        assert failed.status_code == 507
    incoming = UploadFile(filename="partial.txt", file=io.BytesIO())
    incoming.read = AsyncMock(side_effect=[b"partial", asyncio.CancelledError()])
    try:
        asyncio.run(save(incoming, user["workspace_id"], None, user))
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("Expected cancellation")
    assert a.get("/api/files/" + first["id"] + "/content").content == b"keep"
    assert len(list(storage().iterdir())) == 1

from uuid import uuid4
from test_auth import account


def test_pdf_marks_are_versioned_and_workspace_authorized(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    workspace = str(user["workspace_id"])
    file = owner.post(
        "/api/files",
        data={"workspace": workspace},
        files={"file": ("read.pdf", b"%PDF-1.7 synthetic fixture", "application/pdf")},
    ).json()
    url = "/api/files/" + file["id"] + "/marks"
    body = {"id": str(uuid4()), "page": 2, "quote": "日本語 — مرحبا", "note": "<script>untrusted</script>"}
    saved = owner.post(url, json=body)
    assert saved.status_code == 200
    assert owner.post(url, json=body).json()["id"] == body["id"]
    assert owner.post(url, json={**body, "note": "changed"}).status_code == 409
    assert other.get(url).status_code == 404
    assert other.post(url, json={**body, "id": str(uuid4())}).status_code == 404
    assert other.delete(url + "/" + body["id"]).status_code == 404
    assert owner.post(url, json={**body, "page": 2001}).status_code == 422
    assert owner.post(url, json={**body, "note": "x" * 4001}).status_code == 422
    newer = owner.post(
        "/api/files",
        data={"workspace": workspace, "replaces": file["id"]},
        files={"file": ("read.pdf", b"%PDF-1.7 new version", "application/pdf")},
    ).json()
    assert owner.get("/api/files/" + newer["id"] + "/marks").json() == []
    assert owner.get(url).json()[0]["quote"] == body["quote"]
    assert owner.delete(url + "/" + body["id"]).status_code == 200
    assert owner.get(url).json() == []


def test_shared_reader_can_read_but_cannot_change_marks(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    reader, user = account()
    workspace = owner.post("/api/workspaces", json={"title": "Reader collaboration"}).json()["id"]
    assert (
        owner.post(
            "/api/workspaces/" + workspace + "/members", json={"email": user["email"], "role": "reader"}
        ).status_code
        == 200
    )
    file = owner.post(
        "/api/files",
        data={"workspace": workspace},
        files={"file": ("read.pdf", b"%PDF-1.7", "application/pdf")},
    ).json()
    url = "/api/files/" + file["id"] + "/marks"
    body = {"id": str(uuid4()), "page": 1, "note": "Visible to workspace"}
    assert owner.post(url, json=body).status_code == 200
    assert reader.get(url).json()[0]["note"] == body["note"]
    assert reader.post(url, json={**body, "id": str(uuid4())}).status_code == 403
    assert reader.delete(url + "/" + body["id"]).status_code == 403


def test_reader_metadata_and_media_preview_keep_workspace_boundaries(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    workspace = str(user["workspace_id"])
    for name, mime, inline in (
        ("note.md", "text/markdown", False),
        ("recording.wav", "audio/wav", True),
        ("page.html", "text/html", False),
        ("picture.svg", "image/svg+xml", False),
    ):
        saved = owner.post(
            "/api/files", data={"workspace": workspace}, files={"file": (name, b"synthetic", mime)}
        ).json()
        path = "/api/files/" + saved["id"]
        assert owner.get(path).json()["workspace_id"] == workspace
        assert other.get(path).status_code == 404
        assert other.get(path + "/content?preview=true").status_code == 404
        result = owner.get(path + "/content?preview=true")
        assert result.status_code == 200
        assert result.headers["content-disposition"].startswith("inline" if inline else "attachment")
        assert "sandbox" in result.headers["content-security-policy"]
        assert result.headers["x-content-type-options"] == "nosniff"

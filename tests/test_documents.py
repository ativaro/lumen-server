from test_auth import account


def test_documents_are_private_and_revision_checked():
    a, user = account()
    b, other = account()
    row = a.post(
        "/api/documents",
        json={"workspace_id": str(user["workspace_id"]), "title": "Notiz", "body": "Geheim", "kind": "note"},
    ).json()
    assert row["title"] == "Notiz"
    assert b.get("/api/documents/" + row["id"]).status_code == 404
    assert b.get("/api/documents", params={"workspace": str(user["workspace_id"])}).status_code == 403
    assert (
        a.patch(
            "/api/documents/" + row["id"], json={"revision": 99, "title": "Falsch", "body": ""}
        ).status_code
        == 409
    )
    assert (
        a.patch("/api/documents/" + row["id"], json={"revision": 1, "title": "Neu", "body": "Text"}).json()[
            "revision"
        ]
        == 2
    )


def test_shared_reader_cannot_write():
    a, user = account()
    b, other = account()
    space = a.post("/api/workspaces", json={"title": "Zusammen"}).json()
    assert (
        a.post(
            "/api/workspaces/" + space["id"] + "/members", json={"email": other["email"], "role": "reader"}
        ).status_code
        == 200
    )
    assert (
        b.post(
            "/api/documents",
            json={"workspace_id": space["id"], "title": "Unerlaubt", "body": "", "kind": "note"},
        ).status_code
        == 403
    )

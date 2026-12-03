"""Immediate restore returns the same checklist as reading that revision from the native API."""
import pytest
from test_desktop_app_session import connect
from test_rust_api import auth, rust_server


@pytest.mark.parametrize("trash", [False, True], ids=["earlier-version", "trash"])
def test_restored_checklist_at_returned_revision(rust_server, trash):
    owner, _, _, _, desktop, _, _ = connect()
    body = "- [ ] Offen\n- [x] Erledigt"
    current = owner.post("/api/documents", json={"title": "Probe", "body": body, "ai_override": False})
    current.raise_for_status()
    identity = current.json()["id"]
    doc = "/api/documents/" + identity
    if trash:
        owner.delete(doc, params={"revision": 1}).raise_for_status()
        request = {"revision": 2}
    else:
        owner.patch(doc, json={"revision": 1, "title": "Anderer Stand", "body": "- [x] Anderer Stand"}).raise_for_status()
        request = {"revision": 2, "version": 1}
    restored = rust_server.post("/api/notes/" + identity + "/restore", headers=auth(desktop), json=request)
    restored.raise_for_status()
    read = rust_server.get(doc, headers=auth(desktop))
    read.raise_for_status()
    row = read.json()
    assert row["id"] == identity and row["revision"] == 3 and row["body"] == body
    assert row["ai_override"] is False
    assert row["checklist"] == {"done": 1, "total": 2, "open": [{"line": 0, "text": "Offen"}]}
    assert restored.json() == row


@pytest.mark.parametrize("body", ["", "- [ ] \n- [x] "], ids=["empty-note", "empty-checkboxes"])
def test_empty_checklist_after_trash_restore(rust_server, body):
    owner, _, _, _, desktop, _, _ = connect()
    created = owner.post("/api/documents", json={"title": "Leere Liste", "body": body})
    created.raise_for_status()
    identity = created.json()["id"]
    doc = "/api/documents/" + identity
    owner.delete(doc, params={"revision": 1}).raise_for_status()

    restored = rust_server.post("/api/notes/" + identity + "/restore", headers=auth(desktop), json={"revision": 2})
    restored.raise_for_status()
    read = rust_server.get(doc, headers=auth(desktop))
    read.raise_for_status()
    assert read.json()["revision"] == 3
    assert read.json()["checklist"] == {"done": 0, "total": 0, "open": []}
    assert restored.json() == read.json()

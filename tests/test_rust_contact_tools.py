"""Contacts use native domain functions through persisted tools and paired MCP."""

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools, running, receipt
import tool_dispatch as assistant_tools
import paired_mcp as mcp
from database import connection
from paired_mcp import token_user
from test_auth import account
from test_inbox_contacts import person

pytestmark = pytest.mark.usefixtures("isolated_database")


def invoke(task, name, arguments, call=None):
    return assistant_tools.invoke(task, name, arguments, call or receipt(task, name, arguments))


def test_native_contact_tools_share_records_and_keep_revision_conflicts(drive_tools):
    assert all(assistant_tools.TOOLS[name]["native"] for name in (
        "lumen_inbox_contacts", "lumen_inbox_contact_save", "lumen_inbox_contact_archive", "lumen_inbox_recipients"
    ))
    owner, user = account()
    other, stranger = account()
    task = running(owner, user)
    body = person()
    call = receipt(task, "lumen_inbox_contact_save", {"contact": body})
    saved = invoke(task, "lumen_inbox_contact_save", {"contact": body}, call)
    assert saved["url"] == "/?app=inbox&contact=" + body["id"]
    assert invoke(task, "lumen_inbox_contact_save", {"contact": body}, call) == saved
    assert owner.get("/api/inbox/contacts/" + saved["id"]).json()["note"] == body["note"]
    # What a run reads of contacts may hold what others wrote: a run that only saves is another run.
    reading = running(owner, user)
    assert invoke(reading, "lumen_inbox_contacts", {"search": "Mara"})["items"][0]["id"] == body["id"]
    assert invoke(reading, "lumen_inbox_recipients", {"query": "Mara"})[0]["email"] == body["email"]
    updated = {k: v for k, v in saved.items() if k != "url"}
    updated["name"] = "Mara Updated"
    assert invoke(task, "lumen_inbox_contact_save", {"contact": updated})["revision"] == 2
    with pytest.raises(HTTPException) as conflict:
        invoke(task, "lumen_inbox_contact_save", {"contact": updated})
    assert conflict.value.status_code == 409
    with pytest.raises(HTTPException) as denied:
        invoke(running(other, stranger), "lumen_inbox_contact_archive", {"contact_id": body["id"], "revision": 2})
    assert denied.value.status_code == 404
    archived = invoke(task, "lumen_inbox_contact_archive", {"contact_id": body["id"], "revision": 2})
    assert archived["trashed"]
    assert invoke(reading, "lumen_inbox_contacts", {"search": "Mara"})["items"] == []
    assert not invoke(task, "lumen_inbox_contact_archive", {"contact_id": body["id"], "revision": 3, "trash": False})["trashed"]


def test_native_contact_mcp_uses_only_inbox_grant(drive_tools):
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Contact fixture", "capabilities": ["inbox"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        body = {**person(), "note": "🌿" * 12000}
        # Nobody watches this access: saving and archiving a contact are refused; the web route saves it.
        mcp.unwatched(mcp.lumen_inbox_contact_save, body)
        saved = owner.post("/api/inbox/contacts", json=body).json()
        assert saved["note"] == body["note"]
        assert mcp.lumen_inbox_contacts(search="Mara")["items"][0]["id"] == saved["id"]
        assert mcp.lumen_inbox_recipients("Mara")[0]["email"] == saved["email"]
        assert mcp.lumen_inbox_contacts(search="x" * 250)["items"] == []
        mcp.unwatched(mcp.lumen_inbox_contact_archive, saved["id"], saved["revision"])
        assert not owner.get("/api/inbox/contacts/" + saved["id"]).json()["trashed"]
        owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []}).raise_for_status()
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_inbox_contact_save(person())
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


def test_contact_tool_returns_large_complete_page(drive_tools):
    import json

    owner, user = account()
    body = {**person(), "note": "🌿" * 12000}
    assert owner.post("/api/inbox/contacts", json=body).status_code == 200
    with connection(user["id"]) as db:
        db.execute("INSERT INTO inbox_contacts(id,owner_id,payload) SELECT gen_random_uuid(),owner_id,payload FROM inbox_contacts CROSS JOIN generate_series(1,24) WHERE id=%s", (body["id"],))
    rows = invoke(running(owner, user), "lumen_inbox_contacts", {})
    assert len(rows["items"]) == 25 and rows["next"] is None
    assert all(row["note"] == body["note"] for row in rows["items"])
    assert len(json.dumps(rows, ensure_ascii=False).encode()) > 1024 * 1024


def test_contact_tool_returns_the_maximum_complete_page(drive_tools, record_testsuite_property):
    import time

    owner, user = account()
    body = {**person(), "note": "\x01" * 12000}
    assert owner.post("/api/inbox/contacts", json=body).status_code == 200
    with connection(user["id"]) as db:
        db.execute("INSERT INTO inbox_contacts(id,owner_id,payload) SELECT gen_random_uuid(),owner_id,payload FROM inbox_contacts CROSS JOIN generate_series(1,200) WHERE id=%s", (body["id"],))
    task = running(owner, user)
    started = time.monotonic()
    first = invoke(task, "lumen_inbox_contacts", {})
    record_testsuite_property("maximum_contact_page_seconds", time.monotonic() - started)
    assert len(first["items"]) == 200 and first["next"]
    assert all(row["note"] == body["note"] for row in first["items"])
    last = invoke(task, "lumen_inbox_contacts", {"after": first["next"]})
    assert len(last["items"]) == 1 and last["next"] is None


def test_native_contacts_reject_shared_audience_and_cancelled_task(drive_tools):
    from native_tool import _run
    from test_project_collections import shared_project

    owner, user = account()
    _, stranger = account()
    shared = shared_project(user, stranger)
    task = running(owner, user, destination=shared["data_owner"])
    call = receipt(task, "lumen_inbox_contacts", {})
    with pytest.raises(HTTPException) as failure:
        _run("lumen_inbox_contacts", {"task": str(task["id"]), "call": str(call), "generation": task["generation"]})
    assert failure.value.status_code == 403

    task = running(owner, user)
    body = person()
    call = receipt(task, "lumen_inbox_contact_save", {"contact": body})
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
    with pytest.raises(HTTPException) as failure:
        _run("lumen_inbox_contact_save", {"task": str(task["id"]), "call": str(call), "generation": task["generation"]})
    assert failure.value.status_code == 409
    assert owner.get("/api/inbox/contacts").json()["items"] == []

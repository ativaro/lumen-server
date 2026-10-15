from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from server.db import connection
from server.devices import token_user
from server.mcp import caller, lumen_household_entries, lumen_household_save, lumen_server_submit


def test_household_scope_revision_dates_files_and_mcp(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, stranger = account()
    workspace = str(user["workspace_id"])
    row = dict(
        id=str(uuid4()), title="合同 · Contract", reference="C-42", due="2026-12-31"
    )
    url = "/api/household/" + row["id"]
    saved = owner.put(url, json=row).json()
    assert saved["revision"] == 1
    assert owner.put(url, json=row).json()["revision"] == 1
    assert owner.put(url, json={**row, "title": "Stale"}).status_code == 409
    assert owner.put(url, json={**row, "due": 0}).status_code == 422
    assert other.get("/api/household").json() == []
    assert other.put(url, json={**row, "revision": saved["revision"]}).status_code == 404
    foreign_file = other.post(
        "/api/files",
        data={"workspace": str(stranger["workspace_id"])},
        files={"file": ("private.txt", b"Private")},
    ).json()
    assert owner.put(url, json={**saved, "file_ids": [foreign_file["id"]]}).status_code == 403
    updated = owner.put(url, json={**saved, "notes": "Changed", "archived": True}).json()
    assert updated["revision"] == 2
    assert owner.get("/api/household").json() == []
    assert (
        owner.get("/api/household", params={"archived": True}).json()[0]["notes"]
        == "Changed"
    )
    device = owner.post("/api/devices", json={"name": "Household test", "capabilities": ["tasks"]}).json()
    context = caller.set(token_user(device["token"]))
    try:
        with pytest.raises(HTTPException):
            lumen_household_entries()
        with pytest.raises(HTTPException):
            lumen_household_save({**saved, "notes": "No right"})
        with pytest.raises(HTTPException):
            lumen_server_submit("Check deadlines", "denied-deadlines", kind="household_check")
        assert (
            owner.put(
                "/api/devices/" + device["id"] + "/permissions",
                json={"capabilities": ["artifacts", "household"]},
            ).status_code
            == 200
        )
        assert lumen_household_entries(True)[0]["id"] == row["id"]
        assert lumen_household_save({**updated, "archived": False})["revision"] == 3
        owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
        with pytest.raises(HTTPException):
            lumen_household_entries()
    finally:
        caller.reset(context)


def test_household_reader_and_stable_deadline_notifications(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    reader, person = account()
    space = str(user["workspace_id"])
    # Historical sharing survives removal of the product workspace management API.
    with connection() as db:
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')", (space, person['id']))
    due = (datetime.now(timezone.utc) + timedelta(days=5)).date().isoformat()
    body = dict(id=str(uuid4()), title="Internet contract", due=due, remind_days=30)
    saved = owner.put("/api/household/" + body["id"], json=body).json()
    assert reader.get("/api/household").json()[0]["id"] == body["id"]
    assert reader.put("/api/household/" + body["id"], json={**saved, "archived": True}).status_code == 403
    routine = owner.post(
        "/api/routines",
        json={
            "name": "Deadline fixture",
            "kind": "household_check",
            "quiet_start": 0,
            "quiet_end": 0,
        },
    ).json()
    assert not routine["enabled"]
    owner.patch("/api/routines/" + routine["id"], json={"revision": routine["revision"], "enabled": True})
    from server.worker import execute
    from server.routines import tick

    identities = set()
    for turn in range(2):
        with connection() as db:
            db.execute(
                "UPDATE routines SET next_run=now()-(%s * interval '1 hour') WHERE id=%s",
                (turn + 1, routine["id"]),
            )
        tick()
        with connection() as db:
            task = db.execute(
                "SELECT * FROM tasks WHERE routine_id=%s ORDER BY created DESC LIMIT 1", (routine["id"],)
            ).fetchone()
        assert task["id"] not in identities
        identities.add(task["id"])
        execute(str(task["id"]), task["generation"])
    with connection() as db:
        assert (
            db.execute("SELECT count(*) n FROM notifications WHERE workspace_id=%s", (space,)).fetchone()["n"]
            == 1
        )
        assert (
            db.execute("SELECT result FROM tasks WHERE id=%s", (task["id"],))
            .fetchone()["result"]
            .startswith(due)
        )
    from server.household import deadlines
    from server.findings import record

    with connection(user["id"]) as db:
        # Calendar boundary is the routine's zone, independent of the worker's local clock.
        before = deadlines(
            task,
            datetime.combine(date.fromisoformat(due), time.min, ZoneInfo("Europe/Zurich"))
            - timedelta(seconds=1),
        )
        assert not record(
            db,
            task,
            before,
            datetime.combine(date.fromisoformat(due), time.min, ZoneInfo("Europe/Zurich"))
            - timedelta(seconds=1),
        )
        assert record(
            db, task, before, datetime.combine(date.fromisoformat(due), time.min, ZoneInfo("Europe/Zurich"))
        )
    owner.put("/api/household/" + body["id"], json={**saved, "archived": True})
    assert deadlines(task).findings == []


pytestmark = pytest.mark.usefixtures("isolated_database")


def test_shared_task_filters_household_and_linked_files_before_paging():
    from server.household import list_entries, deadlines
    owner, user = account()
    _, reader = account()
    shared, shared_file, private_file = uuid4(), uuid4(), uuid4()
    first, second, private_entry = uuid4(), uuid4(), uuid4()
    with connection() as db:
        db.execute("INSERT INTO workspaces(id,title,owner_id) VALUES(%s,'Legacy shared',%s)", (shared,user['id']))
        db.execute("INSERT INTO memberships VALUES(%s,%s,'manager'),(%s,%s,'reader')", (shared,user['id'],shared,reader['id']))
        for identity, storage, title in [(shared_file,shared,'Visible.txt'),(private_file,user['workspace_id'],'Hidden.txt')]:
            db.execute("INSERT INTO files(id,family,workspace_id,author_id,name,mime,size,sha256) VALUES(%s,%s,%s,%s,%s,'text/plain',0,%s)", (identity,identity,storage,user['id'],title,'0'*64))
        for identity, storage, title in [(private_entry,user['workspace_id'],'A private'),(first,shared,'B shared'),(second,shared,'C shared')]:
            db.execute("INSERT INTO household(id,workspace_id,kind,title,due,file_ids) VALUES(%s,%s,'contract',%s,'2026-10-13',%s)", (identity,storage,title,[shared_file,private_file]))
    account_rows = owner.get('/api/household').json()
    assert len(account_rows) == 3
    visible = list_entries(user, destination=shared)
    assert [row['title'] for row in visible] == ['B shared','C shared']
    assert [item['name'] for item in visible[0]['linked_files']] == ['Visible.txt']
    assert visible[0]['file_ids'] == [str(shared_file)]
    assert list_entries(user, offset=1, destination=shared)[0]['id'] == second
    evaluation = deadlines({'actor_id':user['id'],'workspace_id':shared}, now=datetime(2026,10,13,tzinfo=timezone.utc))
    assert {finding.title for finding in evaluation.findings} == {'B shared','C shared'}

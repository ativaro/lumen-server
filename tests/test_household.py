from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from database import connection
from database import DataOwner
from test_account_sync import share
from paired_mcp import token_user
from paired_mcp import caller, lumen_household_entries, lumen_household_save, unwatched


def test_household_scope_revision_dates_files_and_mcp(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, stranger = account()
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
        assert (
            owner.put(
                "/api/devices/" + device["id"] + "/permissions",
                json={"capabilities": ["artifacts", "household"]},
            ).status_code
            == 200
        )
        assert lumen_household_entries(True)[0]["id"] == row["id"]
        # Nobody watches this access: saving an entry is refused with the way out, and it stays as it was.
        unwatched(lumen_household_save, {**updated, "archived": False})
        assert owner.get("/api/household", params={"archived": True}).json()[0]["revision"] == 2
        owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
        with pytest.raises(HTTPException):
            lumen_household_entries()
    finally:
        caller.reset(context)




pytestmark = pytest.mark.usefixtures("isolated_database")



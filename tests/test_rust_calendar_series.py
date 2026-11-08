"""Run the established series/undo contracts through the real native HTTP owner."""
from rust_tool_fixture import drive_tools as drive_tools
import httpx
import pytest
from starlette.testclient import TestClient
from uuid import uuid4

import test_calendar_series as cases
from test_rust_api import rust_server as rust_server
from test_rust_api import auth


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


@pytest.fixture
def native_calendar(rust_server, monkeypatch):
    original = TestClient.request

    def request(client, method, url, **kwargs):
        if str(url).startswith(("/api/calendar/", "/api/inbox/preferences/calendar")):
            headers = httpx.Headers(client.headers)
            cookie = client.cookies.get("lumen_session")
            if cookie:
                headers["Cookie"] = "lumen_session=" + cookie
            headers.update(kwargs.get("headers") or {})
            allowed = {key: value for key, value in kwargs.items() if key in ("json", "params", "data", "content", "files")}
            return rust_server.request(method, url, headers=headers, **allowed)
        return original(client, method, url, **kwargs)

    monkeypatch.setattr(TestClient, "request", request)


@pytest.mark.parametrize("scenario", [name for name in vars(cases) if name.startswith("test_")])
def test_existing_series_contract(scenario, native_calendar, drive_tools):
    getattr(cases, scenario)()


def test_native_and_existing_series_receipts_are_interchangeable(rust_server):
    import hashlib
    from server.calendar_series import SeriesEdit
    from server.db import connection

    owner, _, path, event = cases.series()
    url = path + "/" + event["id"] + "/occurrence"
    body = cases.change(event, {"start": "2026-10-27T08:00:00Z", "end": "2026-10-27T09:00:00Z"})
    saved = rust_server.patch(url, headers=auth(owner), json=body)
    assert saved.status_code == 200, saved.text
    with connection() as db:
        payload = db.execute("SELECT payload FROM inbox_calendar_events WHERE id=%s", (event["id"],)).fetchone()["payload"]
    expected = hashlib.sha256(SeriesEdit.model_validate(body).model_dump_json().encode()).hexdigest()
    assert payload["_change"]["request_hash"] == expected
    replay = owner.patch(url, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json() == saved.json()
    following = {**body, "operation_id": str(uuid4()), "revision": 2, "action": "cancel", "event": None}
    written = owner.patch(url, json=following)
    assert written.status_code == 200, written.text
    replay = rust_server.patch(url, headers=auth(owner), json=following)
    assert replay.status_code == 200, replay.text
    assert replay.json() == written.json()

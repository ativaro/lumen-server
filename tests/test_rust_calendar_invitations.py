"""Native iTIP handling preserves explicit identities, revisions and original bytes."""

from uuid import uuid4

import pytest
import httpx
from starlette.testclient import TestClient
import test_calendar_invitations as cases
from test_inbox_tasks import inbox_target as inbox_target
from rust_tool_fixture import drive_tools as drive_tools

from test_auth import account
from test_rust_api import auth, rust_server as rust_server


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


@pytest.fixture
def native_invitations(inbox_target, drive_tools, request, monkeypatch):
    original = TestClient.request

    def dispatch(client, method, url, **kwargs):
        if str(url).startswith(("/api/calendar/", "/api/inbox/drafts")):
            headers = httpx.Headers(client.headers)
            if cookie := client.cookies.get("lumen_session"):
                headers["Cookie"] = "lumen_session=" + cookie
            headers.update(kwargs.get("headers") or {})
            values = {k: v for k, v in kwargs.items() if k in ("json", "params", "data", "content", "files")}
            return request.getfixturevalue("rust_server").request(method, url, headers=headers, **values)
        return original(client, method, url, **kwargs)

    monkeypatch.setattr(TestClient, "request", dispatch)


def test_existing_invitation_draft_contract(native_invitations, inbox_target, monkeypatch, tmp_path):
    cases.test_invitation_prepares_private_reviewable_draft_and_preserves_uid(
        inbox_target, monkeypatch, tmp_path, None
    )


def test_existing_import_and_response_contract(native_invitations, inbox_target, monkeypatch, tmp_path):
    cases.test_import_preview_reply_and_update_require_explicit_revision(inbox_target, monkeypatch, tmp_path)


def test_existing_reply_scope_and_timezone_contract(native_invitations, inbox_target, monkeypatch, tmp_path):
    cases.test_reply_import_is_explicit_scoped_and_idempotent(inbox_target, monkeypatch, tmp_path)


def test_native_export_retains_cancelled_and_moved_occurrences(native_invitations, monkeypatch, tmp_path):
    from icalendar import Calendar
    from test_inbox import setup
    from test_calendar_series import change

    owner, _, account = setup(monkeypatch, tmp_path)
    path = cases.calendar(owner)
    event = dict(
        id=str(uuid4()),
        title="Weekly appointments",
        start="2026-10-20T09:00:00+02:00",
        end="2026-10-20T10:00:00+02:00",
        repeat="weekly",
        timezone="Europe/Zurich",
        recurrence={"count": 4},
        attendees=["guest@example.test"],
    )
    assert owner.post(path + "/events", json=event).status_code == 200
    url = path + "/events/" + event["id"]
    cancelled = owner.patch(
        url + "/occurrence", json={**change(event, {}), "action": "cancel", "event": None}
    )
    assert cancelled.status_code == 200, cancelled.text
    moved = owner.patch(
        url + "/occurrence",
        json={
            **change(
                event,
                {"start": "2026-11-04T09:00:00+01:00", "end": "2026-11-04T10:00:00+01:00"},
            ),
            "revision": 2,
            "occurrence": "2026-11-03T08:00:00Z",
        },
    )
    assert moved.status_code == 200, moved.text
    request = {"id": str(uuid4()), "account_id": account["id"], "revision": 3}
    response = owner.post(url + "/invitation", json=request)
    assert response.status_code == 200, response.text
    draft = response.json()
    raw = owner.get(
        "/api/inbox/drafts/" + draft["id"] + "/attachments/" + draft["attachments"][0]["id"]
    ).content
    parsed = Calendar.from_ical(raw)
    events = parsed.walk("VEVENT")
    assert len(events) == 2 and parsed.walk("VTIMEZONE")
    base = next(v for v in events if "RECURRENCE-ID" not in v)
    moved = next(v for v in events if "RECURRENCE-ID" in v)
    assert base["DTSTART"].params["TZID"] == "Europe/Zurich"
    assert base["RRULE"]["COUNT"] == [4]
    assert base["EXDATE"].dts[0].dt.isoformat() == "2026-10-27T08:00:00+00:00"
    assert moved.decoded("RECURRENCE-ID").isoformat() == "2026-11-03T08:00:00+00:00"
    assert moved.decoded("DTSTART").isoformat() == "2026-11-04T08:00:00+00:00"
    assert str(base["UID"]) == str(moved["UID"])
    assert owner.post(url + "/invitation", json=request).json() == draft


def test_native_competing_imports_cannot_duplicate_uid(rust_server):
    from concurrent.futures import ThreadPoolExecutor

    owner, _ = account()
    headers = auth(owner)
    calendar = rust_server.post(
        "/api/calendar/local", headers=headers, json={"id": str(uuid4()), "title": "Import race"}
    ).json()["id"]
    path = "/api/calendar/local/" + calendar + "/invitations"
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(
            workers.map(
                lambda _: rust_server.post(
                    path, headers=headers, json={"id": str(uuid4()), "ics": document()}
                ),
                range(2),
            )
        )
    assert sorted(v.status_code for v in results) == [200, 409]


def document(**changes):
    values = dict(
        method="REQUEST", uid="import@example.test", sequence=3, title="Imported event", recurrence=""
    )
    values.update(changes)
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:{method}\r\nBEGIN:VEVENT\r\n"
        "UID:{uid}\r\nSEQUENCE:{sequence}\r\nDTSTAMP:20261030T080000Z\r\n"
        "DTSTART:20261102T100000Z\r\nDTEND:20261102T110000Z\r\n"
        "SUMMARY:{title}\r\nORGANIZER:mailto:organizer@example.test\r\n"
        "ATTENDEE:mailto:guest@example.test\r\n{recurrence}"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).format(**values)


def test_native_import_preview_changes_cancel_and_original_guard(rust_server):
    owner, _ = account()
    headers = auth(owner)
    identity = str(uuid4())
    calendar = rust_server.post(
        "/api/calendar/local", headers=headers, json={"id": str(uuid4()), "title": "Import tests"}
    ).json()["id"]
    path = "/api/calendar/local/" + calendar + "/invitations"
    raw = document()
    preview = rust_server.post("/api/calendar/invitations/preview", headers=headers, json={"ics": raw})
    assert preview.status_code == 200, preview.text
    assert preview.json()["uid"] == "import@example.test"
    first = rust_server.post(path, headers=headers, json={"id": identity, "ics": raw})
    assert first.status_code == 200, first.text
    assert first.json()["revision"] == 1
    assert rust_server.post(path, headers=headers, json={"id": identity, "ics": raw}).json() == first.json()
    from server.db import connection

    with connection() as db:
        db.execute(
            "UPDATE inbox_calendar_events SET created='2026-10-30T08:00:00.12Z' WHERE id=%s",
            (identity,),
        )
    changed = document(sequence=4, title="New title")
    assert rust_server.post(path, headers=headers, json={"id": identity, "ics": changed}).status_code == 409
    updated = rust_server.post(path, headers=headers, json={"id": identity, "ics": changed, "revision": 1})
    assert updated.status_code == 200 and updated.json()["title"] == "New title", updated.text
    assert updated.json()["created"] == "2026-10-30T08:00:00.120000+00:00"
    assert rust_server.post(path, headers=headers, json={"id": identity, "ics": changed}).json() == updated.json()
    cancel = document(method="CANCEL", sequence=5)
    assert (
        rust_server.post(path, headers=headers, json={"id": identity, "ics": cancel, "revision": 2}).json()[
            "trashed"
        ]
        is True
    )
    assert rust_server.post(path, headers=headers, json={"id": str(uuid4()), "ics": raw}).status_code == 409
    other, _ = account()
    assert (
        rust_server.post(path, headers=auth(other), json={"id": str(uuid4()), "ics": raw}).status_code == 404
    )


@pytest.mark.parametrize(
    "raw",
    [
        document(recurrence="RRULE:FREQ=SECONDLY\r\n"),
        document(recurrence="EXDATE:20261102T100000Z\r\n"),
        document(uid=""),
        document(sequence=-1),
        document().replace("END:VCALENDAR", "END:VCALENDAR\r\n" + document()),
        "BEGIN:VCALENDAR\r\n" * 14,
    ],
)
def test_native_import_rejects_lossy_or_unbounded_document(rust_server, raw):
    owner, _ = account()
    response = rust_server.post("/api/calendar/invitations/preview", headers=auth(owner), json={"ics": raw})
    assert response.status_code == 422, response.text

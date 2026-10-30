from uuid import uuid4
from urllib.parse import urlsplit
import pytest

from server import calendar_dav as dav, calendar_provider_api as providers
from test_auth import account
from test_inbox import setup
from test_inbox_oauth import provider as provider, finish_callback
from test_calendar_oauth import begin_calendar


def test_one_calendar_view_keeps_caldav_roles_refs_and_revocation(monkeypatch, tmp_path, isolated_database):
    client, user, _ = setup(monkeypatch, tmp_path)
    target = client.post(
        "/api/inbox/targets", json=dict(host=uuid4().hex + ".test", port=443, protocol="caldav")
    ).json()
    identity = str(uuid4())
    assert (
        client.post(
            "/api/calendar/accounts",
            json=dict(
                id=identity,
                title="External source",
                target_id=target["id"],
                path="/dav",
                username="synthetic",
                password="synthetic",
                store_credentials=True,
            ),
        ).status_code
        == 200
    )
    monkeypatch.setattr(
        dav,
        "collections",
        lambda *args: [
            dict(path="/dav/write", name="Writable", writable=True),
            dict(path="/dav/read", name="Read only", writable=False),
        ],
    )
    monkeypatch.setattr(
        dav,
        "events",
        lambda *args: [
            dict(
                path="/dav/write/a.ics",
                title="External appointment",
                start="2026-11-02T10:00:00+01:00",
                end="2026-11-02T11:00:00+01:00",
                description="Retained provider description",
                location="",
                etag='"one"',
                recurring=False,
                invited=False,
                busy=False,
            )
        ],
    )
    assert client.post("/api/calendar/accounts/" + identity + "/sync", json={}).json()["calendars"] == 2
    overview = client.get("/api/calendar/overview").json()
    source = next(row for row in overview if row["title"] == "Writable")
    readonly = next(row for row in overview if row["title"] == "Read only")
    assert source["source"] == "caldav" and source["role"] == "editor" and readonly["role"] == "reader"
    path = "/api/calendar/view/" + source["id"]
    result = client.get(path + "/events?start=2026-11-02&end=2026-11-03")
    assert result.status_code == 200, result.text
    event = result.json()["items"][0]
    assert event["external"]["path"] == "/dav/write/a.ics" and not event["can_invite"]
    assert client.get(path + "/events/" + event["id"]).json()["id"] == event["id"]
    from test_desktop_inbox import connect
    _,native=connect(client,user)
    assert native.get('/api/calendar/overview').status_code==200
    assert native.get(path+'/events?start=2026-11-02&end=2026-11-03').status_code==200
    assert native.post('/api/calendar/accounts/'+identity+'/sync',json={},headers={'X-Lumen-CSRF':''}).status_code==403
    query = dict(calendars=[source["id"]], start="2026-11-02", end="2026-11-03", timezone="Europe/Zurich")
    assert client.post("/api/calendar/search", json={**query, "query": "appointment"}).json()["total"] == 1
    assert (
        client.post("/api/calendar/availability", json=query).json()["free"][0]["start"]
        == "2026-11-02T09:00:00+01:00"
    )
    stranger, _ = account()
    assert stranger.get(path + "/events?start=2026-11-02&end=2026-11-03").status_code == 404
    assert (
        client.post(
            "/api/calendar/view/" + readonly["id"] + "/proposals",
            json=dict(
                id=str(uuid4()), title="Denied", start="2026-11-02T10:00:00Z", end="2026-11-02T11:00:00Z"
            ),
        ).status_code
        == 403
    )
    assert client.delete("/api/calendar/accounts/" + identity).status_code == 200
    assert client.get("/api/calendar/overview").json() == []
    assert client.get(path + "/events/" + event["id"]).status_code == 404


@pytest.mark.parametrize("name", ["google", "microsoft"])
def test_provider_reads_and_conditional_changes_keep_unmodified_content(provider, monkeypatch, name):
    client, user = account()
    if name == "microsoft":
        provider["token_changes"] = {"scope": "openid email profile Calendars.ReadWrite"}
    flow, b, p = begin_calendar(client, provider, name)
    finish_callback(b, p, name)
    account_value = client.post(
        "/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
        json=dict(title="Provider calendar", store_credentials=True),
    ).json()
    writes = []
    raw = (
        dict(
            id="event-id",
            etag='"one"',
            summary="Original",
            start={"dateTime": "2026-11-02T09:00:00Z"},
            end={"dateTime": "2026-11-02T10:00:00Z"},
            description="Complete description",
            location="Room",
        )
        if name == "google"
        else dict(
            id="event-id",
            **{"@odata.etag": 'W/"one"'},
            subject="Original",
            start={"dateTime": "2026-11-02T09:00:00", "timeZone": "UTC"},
            end={"dateTime": "2026-11-02T10:00:00", "timeZone": "UTC"},
            body={"contentType": "html", "content": "<p>Complete <b>description</b></p>"},
            bodyPreview="Shortened",
            location={"displayName": "Room"},
            type="singleInstance",
        )
    )

    def request(account, cfg, method, path, body=None, headers=None):
        if method != "GET":
            writes.append((method, path, body, headers))
            return 412, {}, {}
        if urlsplit(path).path in ("/users/me/calendarList", "/me/calendars"):
            value = (
                [dict(id="private", summary="Personal", accessRole="owner")]
                if name == "google"
                else [dict(id="private", name="Personal", canEdit=True)]
            )
        elif urlsplit(path).path.endswith("/event-id"):
            return 200, {}, raw
        else:
            value = [raw]
        return 200, {}, {"items" if name == "google" else "value": value}

    monkeypatch.setattr(providers, "request", request)
    identity = account_value["id"]
    assert client.post("/api/calendar/accounts/" + identity + "/sync", json={}).status_code == 200
    calendar = client.get("/api/calendar/overview").json()[0]
    response = client.get("/api/calendar/view/" + calendar["id"] + "/events?start=2026-11-02&end=2026-11-03")
    assert response.status_code == 200, response.text
    event = response.json()["items"][0]
    assert "Complete" in event["description"] and "Shortened" not in event["description"]
    assert not event["external"]["readonly"]
    change = dict(
        id=str(uuid4()),
        title="Changed title",
        start=event["start"],
        end=event["end"],
        description=event["description"],
        location=event["location"],
        path="event-id",
        etag=event["external"]["etag"],
    )
    proposed = client.post("/api/calendar/view/" + calendar["id"] + "/proposals", json=change)
    assert proposed.status_code == 200, proposed.text
    assert writes == []
    approved = client.post("/api/calendar/proposals/" + proposed.json()["id"] + "/approve", json={})
    assert approved.json()["state"] == "conflict"
    assert writes[0][0] == "PATCH" and writes[0][3]["If-Match"] == event["external"]["etag"]
    assert "body" not in writes[0][2] and "description" not in writes[0][2] and "start" not in writes[0][2]
    if name == "google":
        assert "sendUpdates=none" in writes[0][1]


def test_provider_pagination_never_follows_another_host(monkeypatch):
    monkeypatch.setattr(
        providers,
        "request",
        lambda *args: (
            200,
            {},
            {"value": [], "@odata.nextLink": "https://attacker.example/v1.0/me/calendars?token=secret"},
        ),
    )
    with pytest.raises(ValueError, match="destination"):
        providers.collections({"provider": "microsoft"}, {})

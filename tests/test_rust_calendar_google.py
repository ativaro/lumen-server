"""Google Calendar over the person's own connection to Google's calendar MCP service (`rust/src/calendar_google.rs`).
A local TLS peer stands in for the service and answers its tools; no provider, account or model."""
import json
import socket
import time
from uuid import uuid4

import pytest

import native_worker
import service_keys
from database import connection
from rust_tool_fixture import drive_tools as drive_tools, receipt, running
from test_auth import account
import tool_dispatch
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_oauth import CALLBACK, ends
from test_rust_mcp_watch import OAuthFixture, peer as peer
from test_rust_service_client import connected
from test_taskexec import submit

ALEX, TEAM = "alex@example.test", "team@group.example.test"
WEEK = dict(start="2026-12-28", end="2027-01-04", timezone="Europe/Zurich")


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield

MODERN = pytest.mark.parametrize("peer", ["modern"], indirect=True)


class Google:
    """The tools of Google's calendar service, as its published descriptions give them, one event on a page."""

    def __init__(self, peer):
        self.calls, self.fail, self.drop, self.refuse, self.slow = [], None, None, None, None
        self.roles = {ALEX: "owner", TEAM: "reader"}
        self.tools = ["list_calendars", "list_events", "get_event", "create_event", "update_event"]
        self.events = {
            ALEX: [
                dict(id="dentist", status="confirmed", summary="Zahnarzt", description="Kontrolle", location="Praxis",
                     start=dict(dateTime="2026-12-28T09:00:00+01:00"), end=dict(dateTime="2026-12-28T10:00:00+01:00"),
                     updated="2026-12-20T10:00:00.000Z", availability="AVAILABILITY_BUSY"),
                dict(id="holiday", status="confirmed", summary="Ferien", start=dict(date="2026-12-29"),
                     end=dict(date="2027-01-02"), updated="2026-12-20T10:00:00.000Z",
                     availability="AVAILABILITY_FREE"),
                dict(id="gone", status="cancelled"),
            ],
            TEAM: [],
        }
        peer["question"] = self

    def __call__(self, handler, value):
        if value["method"] == "tools/list":
            result = dict(tools=[dict(name=name, inputSchema=dict(type="object")) for name in self.tools])
        elif value["method"] == "tools/call":
            name, arguments = value["params"]["name"], value["params"]["arguments"]
            self.calls.append((name, arguments))
            if self.fail:
                handler.reply(self.fail, {})
                return True
            if name == self.slow:
                time.sleep(40)  # longer than a write gets
            if name == self.drop:
                handler.close_connection = True
                handler.connection.shutdown(socket.SHUT_RDWR)
                return True
            if name == self.refuse:
                result = dict(content=[dict(type="text", text="Refused")], isError=True)
            else:
                result = dict(content=[], structuredContent=getattr(self, name)(**arguments))
        else:
            return False
        handler.reply(200, dict(jsonrpc="2.0", id=value["id"], result=result))
        return True

    def list_calendars(self, pageSize, pageToken=None):
        assert 0 < pageSize <= 250
        return dict(calendars=[dict(id=ALEX, summary="Alex"), dict(id=TEAM, summary="Team")])

    def list_events(self, calendarId, pageToken=None, **arguments):
        assert set(arguments) <= {"pageSize", "startTime", "endTime", "timeZone", "eventType", "eventTypeFilter", "fullText", "orderBy"}
        assert 0 < arguments["pageSize"] <= 250
        at, rows = int(pageToken or 0), self.events[calendarId]
        page = dict(accessRole=self.roles[calendarId], events=rows[at:at + 1])
        if at + 1 < len(rows):
            page["nextPageToken"] = str(at + 1)
        return page

    def get_event(self, calendarId, eventId):
        return next(event for event in self.events[calendarId] if event["id"] == eventId)

    def written(self, event, arguments):
        for key in ("summary", "description", "location"):
            if key in arguments:
                event[key] = arguments[key]
        for key, name in (("startTime", "start"), ("endTime", "end")):
            if key in arguments:
                event[name] = dict(date=arguments[key][:10]) if arguments["allDay"] else dict(dateTime=arguments[key])
        event["updated"] = str(uuid4())
        return event

    def create_event(self, calendarId, **arguments):
        self.events[calendarId].append(self.written(dict(id="made-" + str(len(self.calls)), status="confirmed"), arguments))
        return self.events[calendarId][-1]

    def update_event(self, calendarId, eventId, **arguments):
        return self.written(self.get_event(calendarId, eventId), arguments)

    def named(self, name):
        return [arguments for called, arguments in self.calls if called == name]

    def periods(self):
        """The reads of a period, without the single looks for her rights."""
        return [arguments for arguments in self.named("list_events") if "startTime" in arguments]


def rows(sql, *args):
    with connection() as db:
        return db.execute(sql, args).fetchall()


def run(sql, *args):
    with connection() as db:
        db.execute(sql, args)


def link(rust_server, owner, service, identity=None):
    body = dict(id=identity or str(uuid4()), service_id=service["id"], title="Google")
    return rust_server.post("/api/calendar/accounts/connection", headers=auth(owner), json=body)


def first_list(rust_server, owner, identity):
    until = time.monotonic() + 5
    while True:
        accounts = rust_server.get("/api/calendar/accounts", headers=auth(owner)).json()
        check = next(a for a in accounts if a["id"] == identity).get("read_check") or {}
        if check.get("state") == "ok":
            return check
        assert time.monotonic() < until, check
        time.sleep(.05)


def synced(rust_server, owner, service):
    """A connected account whose calendars are read, and its calendars by name."""
    saved = link(rust_server, owner, service)
    assert saved.status_code == 200, saved.text
    identity = saved.json()["id"]
    first_list(rust_server, owner, identity)
    overview = rust_server.get("/api/calendar/overview", headers=auth(owner)).json()
    return identity, {row["title"]: row["id"] for row in overview if row.get("account_id") == identity}


def view(rust_server, owner, calendar, **extra):
    return rust_server.get("/api/calendar/view/" + calendar + "/events", headers=auth(owner), params=WEEK | extra)


@MODERN
def test_a_connection_becomes_a_calendar_only_with_the_tools_it_needs(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer, allow_tools=True)
    for tools, missing in ((["list_calendars"], "Werkzeuge zum Lesen"),
                           (["list_calendars", "list_events", "get_event"], "Anlegen und Ändern")):
        google.tools = tools
        refused = link(rust_server, owner, service)
        assert refused.status_code == 409 and missing in refused.json()["detail"], refused.text
    assert rows("SELECT 1 FROM calendar_accounts") == []
    google.tools = ["list_calendars", "list_events", "get_event", "create_event", "update_event"]
    stranger, _ = account()
    assert link(rust_server, stranger, service).status_code == 404
    identity = str(uuid4())
    saved = link(rust_server, owner, service, identity)
    assert saved.status_code == 200, saved.text
    assert saved.json()["provider"] == "google" and saved.json()["service_id"] == service["id"]
    first_list(rust_server, owner, identity)
    again = link(rust_server, owner, service, identity).json()
    assert again["checked_at"] and again == saved.json() | {"checked_at": again["checked_at"]}
    twice = link(rust_server, owner, service)
    assert twice.status_code == 409 and "bereits" in twice.json()["detail"], twice.text
    assert rows("SELECT 1 FROM calendar_oauth_tokens") == []
    # A second Google account is a second connection.
    second = str(uuid4())
    owner.post("/api/services/mcp", json=dict(id=second, title="Zweites", url=peer["origin"] + "/mcp/second",
                                              headers=dict(Authorization="Bearer synthetic-mcp-secret"),
                                              allow_tools=True)).raise_for_status()
    linked = link(rust_server, owner, dict(id=second))
    assert linked.status_code == 200
    first_list(rust_server, owner, linked.json()["id"])
    assert len(owner.get("/api/calendar/accounts").json()) == 2
    assert len(google.named("list_calendars")) == 2 and not google.periods()
    assert all(call["pageSize"] == 1 for call in google.named("list_events"))


@MODERN
def test_a_run_gets_no_raw_tools_of_a_connection_that_carries_a_calendar_and_it_is_no_house(peer, rust_server,
                                                                                            monkeypatch):
    """Its `create_event` would invite guests past her and her yes."""
    Google(peer)
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, _, service = connected(peer)
    offered = []

    def script(task, context, check, progress):
        offered.append(len(task["_native"].get("remote_mcp") or {}))
        return "Fertig"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(submit(owner, tools=True))
    assert [house["id"] for house in owner.get("/api/acts/levels").json()["houses"]] == [service["id"]]
    assert link(rust_server, owner, service).status_code == 200
    native_worker.execute(submit(owner, tools=True))
    assert offered == [1, 0]
    assert owner.get("/api/acts/levels").json()["houses"] == []


@MODERN
def test_events_are_read_shown_and_searched_over_the_connection(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    _, calendars = synced(rust_server, owner, service)
    assert set(calendars) == {"Alex", "Team"}
    loaded = view(rust_server, owner, calendars["Alex"])
    assert loaded.status_code == 200, loaded.text
    dentist, holiday = loaded.json()["items"]
    assert (dentist["title"], dentist["start"], dentist["end"]) == (
        "Zahnarzt", "2026-12-28T09:00:00+01:00", "2026-12-28T10:00:00+01:00")
    assert (dentist["description"], dentist["location"], dentist["busy"]) == ("Kontrolle", "Praxis", True)
    assert (holiday["start"], holiday["end"], holiday["busy"]) == ("2026-12-29", "2027-01-02", False)
    assert dentist["external"]["readonly"] is False
    asked = google.periods()
    assert asked[0] == dict(calendarId=ALEX, startTime="2026-12-28T00:00:00", endTime="2027-01-04T00:00:00",
                            timeZone="UTC", pageSize=250, eventType=asked[0]["eventType"])
    assert "BIRTHDAY" in asked[0]["eventType"] and [a.get("pageToken") for a in asked] == [None, "1", "2"]
    # Google counts every call: what was just read is not read again, even for a reader who asks for it anew.
    assert view(rust_server, owner, calendars["Alex"], fresh="true").json()["cached"] is True
    found = rust_server.post("/api/calendar/search", headers=auth(owner),
                             json=WEEK | dict(calendars=[calendars["Alex"]], query="zahn"))
    assert found.status_code == 200, found.text
    assert [item["title"] for item in found.json()["items"]] == ["Zahnarzt"]
    assert len(google.periods()) == len(asked)


@MODERN
def test_partial_calendar_keeps_the_warning_but_never_proves_an_event_absent(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    account, calendars = synced(rust_server, owner, service)
    google.events[ALEX][1:1] = [dict(id="broken", start=dict(date="bad")), dict(summary="No id")]
    for cached in (False, True):
        shown = view(rust_server, owner, calendars["Alex"])
        assert shown.status_code == 200, shown.text
        assert [row["title"] for row in shown.json()["items"]] == ["Zahnarzt", "Ferien"]
        assert shown.json()["skipped"] == 2 and shown.json()["cached"] is cached
    search = rust_server.post("/api/calendar/search", headers=auth(owner),
                              json=WEEK | dict(calendars=[calendars["Alex"]], query="zahn"))
    assert search.status_code == 502
    # The account read used to check for duplicates still needs every event.
    strict = rust_server.get("/api/calendar/accounts/" + account + "/events", headers=auth(owner),
                             params=dict(calendar=ALEX, start=WEEK["start"], end=WEEK["end"]))
    assert strict.status_code == 502
    assert not google.named("create_event")


@MODERN
def test_nothing_is_asked_that_nobody_looks_at(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    identity, calendars = synced(rust_server, owner, service)
    view(rust_server, owner, calendars["Alex"]).raise_for_status()
    asked = len(google.calls)
    age = "UPDATE calendar_external_ranges SET refreshed_at=now()-interval '{}',refresh_after=now()-interval '1 second',requested_at=now()-interval '{}'"
    # Looked at, but read less than five minutes ago; and old, but nobody has looked for a while.
    for refreshed, requested in (("2 minutes", "0 minutes"), ("1 hour", "10 minutes")):
        run(age.format(refreshed, requested))
        assert native_worker.calendar_sync(identity) is False
    run("UPDATE calendar_accounts SET checked_at=now()-interval '23 hours'")
    assert native_worker.calendar_sync(identity) is False and len(google.calls) == asked
    run(age.format("6 minutes", "0 minutes"))
    assert native_worker.calendar_sync(identity) is True
    assert google.calls[-1][0] == "list_events"
    run("UPDATE calendar_accounts SET checked_at=now()-interval '25 hours'")
    listed = len(google.named("list_calendars"))
    assert native_worker.calendar_sync(identity) is True
    assert len(google.named("list_calendars")) == listed + 1


@MODERN
def test_an_ended_sign_in_is_told_once_and_an_outage_is_waited_out(peer, rust_server):
    google = Google(peer)
    owner, user, service = connected(peer, headers={}, oauth=True)
    store = OAuthFixture(service["id"], user, service["revision"])
    store.write(dict(client=dict(client_id="synthetic-client", token_endpoint_auth_method="none",
                                 redirect_uris=[CALLBACK]),
                     metadata=dict(token_endpoint=peer["origin"] + "/token")))
    valid = store.read() | dict(tokens=dict(access_token="synthetic-mcp-secret", token_type="Bearer",
                                            refresh_token="synthetic-refresh"), expires_at=time.time() + 3600)
    store.write(valid)
    identity, _ = synced(rust_server, owner, service)
    due = lambda: run("UPDATE calendar_accounts SET checked_at=now()-interval '2 days'")
    listed = lambda: rust_server.get("/api/calendar/accounts", headers=auth(owner)).json()[0]
    notices = lambda: rows("SELECT title,resolved FROM notifications WHERE source_key LIKE 'account-sign-in:%%'")

    google.fail = 503
    due()
    assert native_worker.calendar_sync(identity) is True
    assert listed()["connection_error"] and "sign_in_ended" not in listed() and notices() == []
    check = listed()["read_check"]
    assert check["state"] == "failed" and check["since"] and check["reason"]
    google.fail = None
    assert native_worker.calendar_sync(identity) is False, "an outage is waited out"

    # Neither an outage of the sign-in service nor one refusal that is not about her sign-in ends it: both heal by themselves.
    store.write(valid | dict(expires_at=time.time() - 1))
    sync = lambda: rust_server.post("/api/calendar/accounts/" + identity + "/sync", headers=auth(owner))
    for answer, later in ((500, {}), True), ((400, dict(error="invalid_client")), False):
        peer["refresh_answer"] = answer
        assert sync().status_code >= 400
        check = listed()["read_check"]
        assert check["state"] == "failed" and check["later"] is later, check
        assert "sign_in_ended" not in listed() and notices() == []
        del peer["refresh_answer"]
        sync().raise_for_status()
        assert listed()["read_check"]["state"] == "ok"
        store.write(valid | dict(expires_at=time.time() - 1))

    peer["reject_refresh"] = True
    run("UPDATE calendar_accounts SET checked_at=now()-interval '2 days',connection_error=''")
    run("DELETE FROM account_sign_ins")
    assert native_worker.calendar_sync(identity) is True
    [notice] = notices()
    assert notice["title"] == "Dein Google-Kalender braucht eine neue Anmeldung"
    assert listed()["sign_in_ended"] is True
    refreshes, asked = peer["refreshes"], len(google.calls)
    due()
    assert native_worker.calendar_sync(identity) is False
    assert (peer["refreshes"], len(google.calls), len(notices())) == (refreshes, asked, 1)

    # She signs the connection in again: the calendar is read again at once.
    peer["reject_refresh"] = False
    store.write(valid)
    path = "/api/services/mcp/" + service["id"] + "/oauth"
    rust_server.post(path, headers=auth(owner)).raise_for_status()
    ends(rust_server, owner, service["id"], "ready")
    assert "sign_in_ended" not in listed() and notices()[0]["resolved"] is True
    assert first_list(rust_server, owner, identity)["count"] == 2
    assert native_worker.calendar_sync(identity) is False, "the sign-in already refreshed the list"
    assert listed()["connection_error"] == ""


def proposal(rust_server, owner, calendar, **body):
    body = dict(id=str(uuid4()), title="Zahnarzt", description="Kontrolle", location="Praxis",
                start="2026-12-28T09:00:00+01:00", end="2026-12-28T10:00:00+01:00") | body
    return rust_server.post("/api/calendar/view/" + calendar + "/proposals", headers=auth(owner), json=body)


def approved(rust_server, owner, proposed):
    assert proposed.status_code == 200, proposed.text
    path = "/api/calendar/proposals/" + proposed.json()["id"] + "/approve"
    done = rust_server.post(path, headers=auth(owner))
    assert done.status_code == 200, done.text
    return done.json()["state"]


def dentist(rust_server, owner, calendar):
    """What a change of the stored event names: its path and the version she saw."""
    items = view(rust_server, owner, calendar).json()["items"]
    found = next(item for item in items if item["external"]["path"] == "dentist")
    return dict(path="dentist", etag=found["external"]["etag"])


@MODERN
def test_events_are_created_and_changed_after_her_approval(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    _, calendars = synced(rust_server, owner, service)
    alex = calendars["Alex"]
    seen = dentist(rust_server, owner, alex)
    meal = proposal(rust_server, owner, alex, title="Essen", description="", location="Beiz",
                    start="2026-12-30T12:00:00+01:00", end="2026-12-30T13:00:00+01:00")
    assert google.named("create_event") == []
    assert approved(rust_server, owner, meal) == "accepted"
    assert google.named("create_event") == [dict(
        calendarId=ALEX, notificationLevel="NONE", summary="Essen", description="", location="Beiz",
        startTime="2026-12-30T12:00:00+01:00", endTime="2026-12-30T13:00:00+01:00", allDay=False)]
    # What was written is shown, although the period was read a moment ago.
    assert "Essen" in [item["title"] for item in view(rust_server, owner, alex).json()["items"]]
    day = proposal(rust_server, owner, alex, title="Frei", start="2027-01-03", end="2027-01-04")
    assert approved(rust_server, owner, day) == "accepted"
    assert [google.named("create_event")[1][key] for key in ("startTime", "endTime", "allDay")] == [
        "2027-01-03T00:00:00", "2027-01-04T00:00:00", True]
    # Only the start moves: both ends go along, and nothing that stays.
    later = proposal(rust_server, owner, alex, start="2026-12-28T09:30:00+01:00", **seen)
    assert later.status_code == 200 and later.json()["before"]["start"] == "2026-12-28T09:00:00+01:00", later.text
    assert approved(rust_server, owner, later) == "accepted"
    assert google.named("update_event") == [dict(
        calendarId=ALEX, eventId="dentist", notificationLevel="NONE",
        startTime="2026-12-28T09:30:00+01:00", endTime="2026-12-28T10:00:00+01:00", allDay=False)]
    # The version she saw then is not the event any more.
    assert proposal(rust_server, owner, alex, title="Alt", **seen).status_code == 409
    renamed = proposal(rust_server, owner, alex, title="Kontrolle", start="2026-12-28T09:30:00+01:00",
                       **dentist(rust_server, owner, alex))
    assert approved(rust_server, owner, renamed) == "accepted"
    assert google.named("update_event")[1] == dict(
        calendarId=ALEX, eventId="dentist", notificationLevel="NONE", summary="Kontrolle")


@MODERN
def test_a_service_that_does_not_answer_before_the_write_has_changed_nothing(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    _, calendars = synced(rust_server, owner, service)
    alex = calendars["Alex"]
    changed = proposal(rust_server, owner, alex, title="Neu", **dentist(rust_server, owner, alex))
    google.slow = "get_event"
    assert approved(rust_server, owner, changed) == "conflict" and google.named("update_event") == []


@MODERN
def test_a_change_never_overwrites_and_is_never_sent_twice(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    _, calendars = synced(rust_server, owner, service)
    alex = calendars["Alex"]
    assert proposal(rust_server, owner, calendars["Team"]).status_code == 403
    changed = proposal(rust_server, owner, alex, title="Neu", **dentist(rust_server, owner, alex))
    google.events[ALEX][0]["updated"] = "2026-12-24T12:00:00.000Z"
    assert approved(rust_server, owner, changed) == "conflict" and google.named("update_event") == []

    def pending(title):
        run("UPDATE calendar_external_ranges SET refreshed_at=now()-interval '1 day'")
        return proposal(rust_server, owner, alex, title=title, **dentist(rust_server, owner, alex))

    google.refuse = "update_event"
    assert approved(rust_server, owner, pending("Abgelehnt")) == "conflict"
    google.refuse, google.drop = None, "update_event"
    lost = pending("Verloren")
    calls = len(google.named("update_event"))
    assert approved(rust_server, owner, lost) == "uncertain"
    assert len(google.named("update_event")) == calls + 1
    path = "/api/calendar/proposals/" + lost.json()["id"] + "/approve"
    assert rust_server.post(path, headers=auth(owner)).status_code == 409
    assert len(google.named("update_event")) == calls + 1
    # Guests would get no word of a change: an event with guests is left to the calendar itself.
    google.drop = None
    google.events[ALEX][0]["attendees"] = [dict(email="sam@example.test")]
    assert pending("Mit Gast").status_code == 409


def test_a_calendar_of_the_former_sign_in_stays_and_asks_for_a_connection(rust_server):
    owner, user = account()
    identity = str(uuid4())
    config = dict(id=identity, user_id=str(user["id"]), data_owner=str(user["id"]), target_id=None, path="",
                  provider="google", subject="former")
    cipher = service_keys.service_cipher().encrypt(json.dumps(config).encode()).decode()
    run("""INSERT INTO calendar_accounts(id,user_id,data_owner,title,target_id,path,config_cipher,provider,oauth_subject,address)
        VALUES(%s,%s,ROW(%s,NULL)::lumen_data_owner,'Alt',NULL,'',%s,'google','former','alex@example.test')""",
        identity, user["id"], user["id"], cipher)
    run("INSERT INTO calendar_oauth_tokens(account_id,user_id,config_cipher) VALUES(%s,%s,'kept')",
        identity, user["id"])
    before = rows("SELECT * FROM calendar_accounts")
    assert native_worker.calendar_sync(identity) is False
    for _ in range(3):
        native_worker.housekeeping()
    [notice] = rows("SELECT title,body,origin FROM notifications WHERE source_key='account-sign-in:google-moved'")
    assert notice["title"] == "Google wird jetzt anders verbunden" and "Alt" in notice["body"]
    assert notice["origin"] == dict(kind="inbox_account", id=identity, item_ref="calendar")
    read = rust_server.get("/api/calendar/accounts/" + identity + "/calendars", headers=auth(owner))
    assert read.status_code == 424 and read.json()["detail"].startswith("Google wird"), read.text
    [listed] = rust_server.get("/api/calendar/accounts", headers=auth(owner)).json()
    assert listed["sign_in_ended"] is True and "service_id" not in listed
    # Nothing stored changes, so the version before finds the calendar as it left it.
    assert rows("SELECT * FROM calendar_accounts") == before and rows("SELECT 1 FROM account_sign_ins") == []
    assert rows("SELECT config_cipher FROM calendar_oauth_tokens") == [dict(config_cipher="kept")]
    # The sign-in itself is gone, and she can remove what it left.
    started = rust_server.post("/api/inbox/oauth/google/start", headers=auth(owner), json=dict(purpose="calendar"))
    assert started.status_code == 422, started.text
    owner.delete("/api/calendar/accounts/" + identity).raise_for_status()


@MODERN
def test_lumens_calendar_tools_see_and_write_in_a_calendar_over_a_connection(peer, rust_server, drive_tools):
    google = Google(peer)
    owner, user, service = connected(peer)
    identity, calendars = synced(rust_server, owner, service)
    task, alex = running(owner, user), calendars["Alex"]

    def invoke(name, arguments):
        return tool_dispatch.invoke(task, name, arguments, receipt(task, name, arguments))

    assert alex in [row["id"] for row in invoke("lumen_inbox_calendars", {})]
    week = dict(start=WEEK["start"], end=WEEK["end"])
    listed = invoke("lumen_inbox_calendar_events", dict(calendar_id=alex, **week))
    assert "Zahnarzt" in [row["title"] for row in listed["items"]]
    found = invoke("lumen_inbox_calendar_search", dict(filters=dict(calendars=[alex], query="Zahnarzt", **week)))
    assert found["total"] == 1
    remote = rust_server.get("/api/calendar/accounts/" + identity + "/events", headers=auth(owner),
                             params=dict(calendar=ALEX, **week))
    assert remote.status_code == 200 and "Zahnarzt" in remote.text, remote.text
    # The run has read event text, so its change waits on a card, and Google hears nothing of it before her yes.
    asked = len(google.calls)
    held = invoke("lumen_calendar_propose", dict(
        account_id=identity, calendar=ALEX, title="Anruf", start="2026-12-31T09:00:00+01:00",
        end="2026-12-31T09:30:00+01:00"))
    assert held["done"] is False and len(google.calls) == asked, held
    [step] = owner.get("/api/acts").json()
    assert step["names"]["appointment"]["calendar"] == "Alex", step
    done = owner.post("/api/acts/" + step["id"] + "/decision", json=dict(allow=True))
    assert done.json()["state"] == "done" and len(google.named("create_event")) == 1, done.text


@MODERN
def test_a_change_over_lumens_tool_sends_only_what_it_names(peer, rust_server, drive_tools):
    google = Google(peer)
    owner, user, service = connected(peer)
    identity, calendars = synced(rust_server, owner, service)
    task = running(owner, user)
    arguments = dict(account_id=identity, calendar=ALEX, title="Nachkontrolle", start="2026-12-28T09:00:00+01:00",
                     end="2026-12-28T10:00:00+01:00", **dentist(rust_server, owner, calendars["Alex"]))
    written = tool_dispatch.invoke(task, "lumen_calendar_propose", arguments,
                                   receipt(task, "lumen_calendar_propose", arguments))
    assert written["state"] == "accepted", written
    assert google.named("update_event") == [dict(
        calendarId=ALEX, eventId="dentist", notificationLevel="NONE", summary="Nachkontrolle")]


@MODERN
def test_calendar_connection_reads_the_list_without_waiting_for_the_app(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    saved = link(rust_server, owner, service)
    assert saved.status_code == 200
    check = first_list(rust_server, owner, saved.json()["id"])
    assert check["count"] == 2 and "Alex" not in str(check)
    assert len(google.named("list_calendars")) == 1 and not google.periods()


@MODERN
def test_a_later_refusal_or_outage_of_google_shows_in_the_account(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    identity, _ = synced(rust_server, owner, service)
    path = "/api/calendar/accounts/" + identity

    def listed():
        rows = rust_server.get("/api/calendar/accounts", headers=auth(owner)).json()
        return next(a for a in rows if a["id"] == identity)["read_check"]

    # The app reads 401 and 403 as something about itself, so the provider's answer is never passed on as one.
    for google.fail, status, later in ((401, 502, False), (403, 502, False), (500, 500, True), (429, 429, True)):
        refused = rust_server.post(path + "/sync", headers=auth(owner))
        assert refused.status_code == status, refused.text
        check = listed()
        assert check["state"] == "failed" and check["later"] is later, check
        assert (check["reason"] == "Der Dienst antwortet gerade nicht.") is later, check
        google.fail = None
        rust_server.post(path + "/sync", headers=auth(owner)).raise_for_status()
        assert listed()["state"] == "ok", listed()

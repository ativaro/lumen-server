"""An appointment in a connected calendar exists once, also after its answer got lost and the request is tried again
(`rust/src/calendar_proposals.rs`, `taskexec_resume::tried`). Three stand-in calendars hold what is written to
them and are counted: CalDAV, Google over its connection, Microsoft. The model is scripted."""
import html
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest
from fastapi import HTTPException

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from test_auth import account
from test_calendar import dav_server as dav_server  # noqa: F401
from test_inbox_oauth import provider as provider  # noqa: F401
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_rust_calendar_google import ALEX, Google, synced
from test_rust_calendar_remote import calendar_account as calendar_account  # noqa: F401
from test_rust_inbox_oauth import prepare_flow
from test_rust_mcp_watch import peer as peer  # noqa: F401
from test_rust_service_client import connected
from test_rust_task_rerun import GONE, ended, redo, stored
from test_taskexec import submit
from test_taskexec_tools import call

pytestmark = pytest.mark.parametrize("peer", ["modern"], indirect=True)

CONNECTED = "lumen_calendar_propose"
APPOINTMENT = dict(title="Elternabend", start="2026-10-29T19:00:00+01:00", end="2026-10-29T21:00:00+01:00",
                   location="Aula")
SIGN_IN = "Kalenderzugriff beim Anbieter prüfen oder die Kalenderanmeldung erneuern."
ADDED = "Der Termin steht im verbundenen Kalender. Lumen kann das nicht zurücknehmen."
ALREADY = "Diesen Termin gibt es im verbundenen Kalender schon. Lumen hat keinen zweiten eingetragen."
OTHER = ("Diesen Termin gibt es im verbundenen Kalender schon, mit anderer Beschreibung. Die neue Beschreibung wurde "
         "nicht übernommen und nichts geändert. Dafür den vorhandenen Termin ändern.")
MOVED = ("Der Kalender kennt diesen Termin schon, zeigt ihn zu dieser Zeit aber nicht. Er wurde inzwischen geändert, oder "
         "der Kalender braucht noch einen Moment. Lumen hat keinen zweiten eingetragen.")
UNSEEN = ("Der Kalender hat das angenommen, zeigt den Termin zu dieser Zeit aber nicht. Vielleicht gab es ihn schon und er "
          "wurde inzwischen geändert, oder der Kalender braucht noch einen Moment. Bitte vor einem neuen Versuch im "
          "Kalender nachsehen.")


class Stored(Google):
    """Google's tools with one write that goes wrong on the way (`fault`, as `dav_server`'s calendar)."""

    fault = None

    def __call__(self, handler, value):
        if self.fault and value["method"] == "tools/call" and value["params"]["name"] == "create_event":
            fault, self.fault = self.fault, None
            arguments = value["params"]["arguments"]
            self.calls.append(("create_event", arguments))
            if fault != "lost":
                self.create_event(**arguments)
            if fault == "broke":
                handler.reply(502, {})
            else:
                handler.close_connection = True
                handler.connection.shutdown(socket.SHUT_RDWR)
            return True
        return super().__call__(handler, value)


class Graph:
    """Microsoft's calendar as far as Lumen uses it. A `transactionId` it holds makes no second event and gets that one
    back: our reading of Graph's documentation, never tried against Graph. `fault` as above; `status` and `read_status`
    refuse a write or a read with that code, `blind` every look at the events after so many writes (the list of calendars
    stays readable, as with an event Lumen cannot read). With `html` a text body comes back as HTML, as Graph gives it,
    and the subject with a space of its own. With `taken` it refuses every name it ever held with that code; with `late`
    it shows no event yet."""

    PREFIX = "/graph.microsoft.com/v1.0/me/calendars"

    def __init__(self):
        self.events, self.requests, self.fault, self.status, self.read_status = {}, [], None, None, None
        self.blind, self.html, self.late, self.taken, self.named = None, False, False, None, set()
        graph = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, value=None):
                body = json.dumps(value or {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def handle_one(self):
                assert self.headers["Authorization"] == "Bearer synthetic-access"
                path = urlsplit(self.path).path
                assert path.startswith(graph.PREFIX), path
                parts = [unquote(part) for part in path[len(graph.PREFIX):].split("/") if part]
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                graph.requests.append((self.command, parts, body, self.headers.get("If-Match")))
                if self.command == "GET":
                    if graph.read_status:
                        return self.reply(graph.read_status)
                    if parts and graph.blind is not None and len(graph.writes()) > graph.blind:
                        return self.reply(503)
                    if not parts:
                        return self.reply(200, dict(value=[dict(id="work", name="Work", canEdit=True)]))
                    if parts[1] == "calendarView":
                        held = [] if graph.late else graph.events.values()
                        return self.reply(200, dict(value=[graph.shown(event) for event in held]))
                    return self.reply(200, graph.events[parts[2]])
                if graph.status:
                    return self.reply(graph.status)
                if graph.taken and body and body.get("transactionId") in graph.named:
                    return self.reply(graph.taken)
                fault, graph.fault = graph.fault, None
                made = None
                if fault != "lost":
                    made = graph.write(self.command, parts, body, self.headers.get("If-Match"))
                if fault in ("lost", "swallowed"):
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if fault == "broke" or made is None:
                    return self.reply(500 if fault == "broke" else 412)
                self.reply(201 if self.command == "POST" else 200, made)

            do_GET = do_POST = do_PATCH = do_DELETE = handle_one

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def shown(self, event):
        if not self.html:
            return event
        text = html.escape(event["body"]["content"]).replace("\n", "<br>\r\n")
        return dict(event, subject=event["subject"] + " ",
                    body=dict(contentType="html", content=f"<html><body><div>{text}</div></body></html>"))

    def write(self, method, parts, body, match):
        if method == "POST":
            for event in self.events.values():
                if event["transactionId"] == body["transactionId"]:
                    return event
            identity = f"made-{len(self.named) + 1}"
            self.named.add(body["transactionId"])
            self.events[identity] = dict(body, id=identity, type="singleInstance", attendees=[],
                                         **{"@odata.etag": 'W/"1"'})
            return self.events[identity]
        event = self.events[parts[2]]
        if method == "DELETE":
            return self.events.pop(parts[2])
        if match != event["@odata.etag"]:
            return None
        event.update(body, **{"@odata.etag": 'W/"2"'})
        return event

    def writes(self):
        return [request for request in self.requests if request[0] != "GET"]


def dav(request):
    owner, user, saved, peer = request.getfixturevalue("calendar_account")
    peer["data"]["kept"] = {}

    def move():
        [(path, ics)] = peer["data"]["kept"].items()
        assert "T180000Z" in ics and "T200000Z" in ics, ics
        peer["data"]["kept"][path] = ics.replace("T180000Z", "T150000Z").replace("T200000Z", "T170000Z")

    def point():
        peer["data"]["kept"]["/cal/point.ics"] = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:point\r\nDTSTART:20261029T080000Z\r\n"
            "SUMMARY:Erinnerung\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")

    return SimpleNamespace(
        owner=owner, user=user, account=saved["id"], calendar="/cal/", move=move, point=point,
        remove=lambda: peer["data"]["kept"].clear(), blind=lambda on: peer["data"].__setitem__("blind", on),
        taken=lambda status: peer["data"].__setitem__("taken", status),
        refuse=lambda status: peer["data"].__setitem__("refuse", status),
        late=lambda on: peer["data"].__setitem__("late", on),
        fault=lambda kind: peer["data"].__setitem__("fault", kind),
        count=lambda: sum("SUMMARY:Elternabend" in ics for ics in peer["data"]["kept"].values()))


def google(request):
    mcp = request.getfixturevalue("peer")
    service = Stored(mcp)
    owner, user, connection_ = connected(mcp, allow_tools=True)
    saved, _ = synced(request.getfixturevalue("rust_server"), owner, connection_)

    def move():
        event = service.events[ALEX][-1]
        event.update(start=dict(dateTime="2026-10-29T16:00:00+01:00"), end=dict(dateTime="2026-10-29T18:00:00+01:00"),
                     updated=str(uuid4()))

    def point():
        moment = dict(dateTime="2026-10-29T09:00:00+01:00")
        service.events[ALEX].append(dict(id="point", status="confirmed", summary="Erinnerung", start=moment, end=moment,
                                         updated="2026-10-20T10:00:00.000Z", availability="AVAILABILITY_BUSY"))

    return SimpleNamespace(
        owner=owner, user=user, account=saved, calendar=ALEX, move=move, point=point,
        blind=lambda on: setattr(service, "refuse", "list_events" if on else None),
        fault=lambda kind: setattr(service, "fault", kind),
        count=lambda: sum(event.get("summary") == "Elternabend" for event in service.events[ALEX]))


def microsoft(request):
    sign_in = request.getfixturevalue("provider")
    native = request.getfixturevalue("rust_server")
    owner, user = account()
    path = prepare_flow(owner, native, sign_in, "microsoft", purpose="calendar")
    saved = native.post(path + "/confirm", headers=auth(owner), json=dict(title="Work", store_credentials=True))
    assert saved.status_code == 200, saved.text
    graph = Graph()
    request.addfinalizer(graph.server.shutdown)
    # The sign-in is done; from here on the same seam leads to the calendar.
    request.getfixturevalue("monkeypatch").setenv("LUMEN_TEST_OAUTH_PROVIDER", graph.origin)
    def move():
        [event] = graph.events.values()
        event.update(start=dict(dateTime="2026-10-29T15:00:00", timeZone="UTC"),
                     end=dict(dateTime="2026-10-29T17:00:00", timeZone="UTC"))

    def point():
        moment = dict(dateTime="2026-10-29T08:00:00", timeZone="UTC")
        graph.events["point"] = {
            "id": "point", "subject": "Erinnerung", "body": dict(contentType="text", content=""), "attendees": [],
            "location": dict(displayName=""), "start": moment, "end": moment, "type": "singleInstance",
            "transactionId": "point", "@odata.etag": 'W/"1"'}

    return SimpleNamespace(
        owner=owner, user=user, account=saved.json()["id"], calendar="work", graph=graph, move=move, point=point,
        remove=graph.events.clear, blind=lambda on: setattr(graph, "blind", -1 if on else None),
        taken=lambda status: setattr(graph, "taken", status), refuse=lambda status: setattr(graph, "status", status),
        late=lambda on: setattr(graph, "late", on),
        fault=lambda kind: setattr(graph, "fault", kind),
        count=lambda: sum(event.get("subject") == "Elternabend" for event in graph.events.values()))


CALENDARS = dict(dav=dav, google=google, microsoft=microsoft)


@pytest.fixture(params=list(CALENDARS))
def stand(request, isolated_database, peer):
    built = CALENDARS[request.param](request)
    built.kind = request.param
    return built


@pytest.fixture
def work(request, isolated_database, peer):
    return microsoft(request)


def appointment(stand, **fields):
    return dict(account_id=stand.account, calendar=stand.calendar, **APPOINTMENT) | fields


def write(stand, native, number=2):
    result = call(native, CONNECTED, appointment(stand), number)
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def blind(stand, native):
    write(stand, native, 5)


def looks(stand, native):
    """A model that reads the calendar first: Lumen's view of it, after the background reading has been by."""
    stand.owner.post(f"/api/calendar/accounts/{stand.account}/sync").raise_for_status()
    calendars = [row["id"] for row in stand.owner.get("/api/calendar/overview").json()
                 if row.get("account_id") == stand.account]
    found = False
    for number, calendar in enumerate(calendars):
        window = dict(calendar_id=calendar, start="2026-10-28", end="2026-10-31")
        seen = call(native, "lumen_inbox_calendar_events", window, 20 + number)
        assert not seen.get("isError"), seen
        found = found or "Elternabend" in seen["content"][0]["text"]
    if not found:
        write(stand, native, 5)


def run(monkeypatch, stand, identity, turn, ending="completed"):
    """One run of the queued task with `turn` as the model, which then ends as `ending` says."""
    seen = []

    def respond(task, context, check, progress):
        try:
            turn(task.get("_native"))
            seen.append(None)
        except BaseException as error:
            seen.append(error)
            raise
        if ending == "cancelled":
            stand.owner.post(f"/api/tasks/{identity}/cancel").raise_for_status()
        elif ending != "completed":
            raise RuntimeError(GONE)
        return "Fertig."

    monkeypatch.setattr(native_worker, "respond", respond)
    native_worker.execute(identity)
    assert seen == [None], (seen, stored(identity)["error"])
    if ending == "interrupted":
        ended(identity, ending)
    assert stored(identity)["state"] == ending, stored(identity)["state"]


def asked(stand):
    return submit(stand.owner, "Trag den Elternabend ein", tools=True)


def tried_again(monkeypatch, rust_server, stand, first, way):
    if way == "retry":
        return redo(rust_server, stand.owner, first)
    # Her yes to a card of a completed run goes on in the conversation by itself; that turn writes blindly too.
    with connection() as db:
        turns = db.execute("SELECT id,state FROM tasks WHERE conversation_id=(SELECT conversation_id FROM tasks"
                           " WHERE id=%s) ORDER BY created,id", (first,)).fetchall()
    for turn in turns:
        if turn["state"] == "queued":
            run(monkeypatch, stand, str(turn["id"]), lambda native: blind(stand, native))
    return submit(stand.owner, "Mach weiter", tools=True, parent_id=str(turns[-1]["id"]))


def allow(stand):
    """She allows every card that waits, so that a held second write cannot hide behind a count of one."""
    for row in stand.owner.get("/api/acts").json():
        if row["state"] == "proposed":
            reply = stand.owner.post(f"/api/acts/{row['id']}/decision", json=dict(allow=True))
            assert reply.status_code == 200, reply.text


def one(stand, *case):
    allow(stand)
    count = stand.count()
    assert count == 1, "ZAHL " + " ".join([stand.kind, *case, str(count)])


def second_run(monkeypatch, rust_server, stand, first, way, model):
    second = tried_again(monkeypatch, rust_server, stand, first, way)
    run(monkeypatch, stand, second, lambda native: model(stand, native))
    one(stand, way, model.__name__)


MODELS = pytest.mark.parametrize("model", [looks, blind], ids=["looks", "blind"])
WAYS = pytest.mark.parametrize("way", ["retry", "follow-up"])


@MODELS
@WAYS
@pytest.mark.parametrize("ending", ["failed", "interrupted", "cancelled"])
def test_a_swallowed_answer_leaves_one_appointment(stand, rust_server, monkeypatch, ending, way, model):
    first = asked(stand)
    stand.fault("swallowed")
    run(monkeypatch, stand, first, lambda native: write(stand, native), ending)
    assert stand.count() == 1
    second_run(monkeypatch, rust_server, stand, first, way, model)


@WAYS
@pytest.mark.parametrize("fault,ending", [("broke", "failed"), ("swallowed", "completed")])
def test_a_server_error_after_the_write_and_a_run_that_completed(stand, rust_server, monkeypatch, fault, ending, way):
    first = asked(stand)
    stand.fault(fault)
    run(monkeypatch, stand, first, lambda native: write(stand, native), ending)
    assert stand.count() == 1
    second_run(monkeypatch, rust_server, stand, first, way, blind)


@MODELS
@WAYS
def test_a_write_that_never_arrived_is_made_by_the_next_try(stand, rust_server, monkeypatch, way, model):
    first = asked(stand)
    stand.fault("lost")
    run(monkeypatch, stand, first, lambda native: write(stand, native), "failed")
    assert stand.count() == 0
    second_run(monkeypatch, rust_server, stand, first, way, model)


@WAYS
@pytest.mark.parametrize("answered", ["while it runs", "after it completed", "not yet"])
def test_on_a_card_it_exists_once_too(stand, rust_server, monkeypatch, way, answered):
    first = asked(stand)
    with connection() as db:
        db.execute("UPDATE tasks SET watched=false WHERE id=%s", (first,))
    stand.fault("swallowed")

    def held(native):
        assert write(stand, native)["done"] is False
        if answered == "while it runs":
            allow(stand)

    run(monkeypatch, stand, first, held, "failed" if answered == "while it runs" else "completed")
    if answered == "after it completed":
        allow(stand)
    assert stand.count() == (0 if answered == "not yet" else 1)
    second = tried_again(monkeypatch, rust_server, stand, first, way)
    run(monkeypatch, stand, second, lambda native: blind(stand, native))
    one(stand, way, "card", answered)


def test_a_call_cut_off_on_its_way_counts_as_unclear(stand, rust_server, monkeypatch):
    first = asked(stand)
    stand.fault("swallowed")
    run(monkeypatch, stand, first, lambda native: write(stand, native), "failed")
    # As a worker that ended with the server: the receipt was never closed.
    with connection() as db:
        db.execute("UPDATE assistant_tool_calls SET state='started',result=%s WHERE task_id=%s AND name=%s",
                   (json.dumps(dict(stands=False, left=True)), first, CONNECTED))
        db.execute("UPDATE tasks SET state='interrupted' WHERE id=%s", (first,))
    second_run(monkeypatch, rust_server, stand, first, "retry", blind)


def put(stand, task, **fields):
    return tool_dispatch.invoke(task, CONNECTED, appointment(stand, **fields))


def retry_of(stand, task):
    return running_task(stand.user, rerun_of=task["id"])


def after(stand, task, **fields):
    return running_task(stand.user, parent_id=task["id"], conversation_id=task["conversation_id"], **fields)


def test_a_second_one_wanted_after_a_success_is_made(stand):
    first = running_task(stand.user)
    assert put(stand, first)["state"] == "accepted"
    assert put(stand, retry_of(stand, first))["state"] == "accepted"
    assert stand.count() == 2


def test_once_a_retry_succeeded_the_next_one_is_a_new_one(stand):
    first = running_task(stand.user)
    stand.fault("swallowed")
    assert put(stand, first)["state"] == "uncertain"
    second = retry_of(stand, first)
    assert put(stand, second)["state"] == "accepted" and stand.count() == 1
    assert put(stand, after(stand, second))["state"] == "accepted" and stand.count() == 2


def test_further_tries_keep_the_name_of_the_first_unclear_one(stand):
    first = running_task(stand.user)
    stand.fault("lost")
    assert put(stand, first)["state"] == "uncertain" and stand.count() == 0
    second = retry_of(stand, first)
    stand.fault("swallowed")
    assert put(stand, second)["state"] == "uncertain" and stand.count() == 1
    assert put(stand, retry_of(stand, second))["state"] == "accepted"
    one(stand, "third", "blind")


def test_a_second_try_at_the_same_run_knows_what_the_first_try_did(stand):
    first = running_task(stand.user)
    stand.fault("swallowed")
    assert put(stand, retry_of(stand, first))["state"] == "uncertain"
    assert put(stand, retry_of(stand, first))["state"] == "accepted"
    one(stand, "sibling", "blind")


@pytest.mark.parametrize("fault,held", [("lost", 1), ("swallowed", 2)])
def test_a_wanted_second_one_that_went_unclear_is_there_twice(stand, fault, held):
    first = running_task(stand.user)
    assert put(stand, first)["state"] == "accepted"
    second = after(stand, first)
    stand.fault(fault)
    assert put(stand, second)["state"] == "uncertain" and stand.count() == held
    assert put(stand, retry_of(stand, second))["state"] == "accepted"
    assert stand.count() == 2


def test_an_all_day_appointment_exists_once_too(stand):
    days = dict(start="2026-10-29", end="2026-10-30")
    first = running_task(stand.user)
    stand.fault("swallowed")
    assert put(stand, first, **days)["state"] == "uncertain"
    assert put(stand, retry_of(stand, first), **days)["state"] == "accepted"
    one(stand, "all-day", "blind")


# What makes it the same appointment, and what Lumen says where it adds none.


def lost_answer(stand, **fields):
    """A first task whose appointment arrived and whose answer did not."""
    first = running_task(stand.user)
    stand.fault("swallowed")
    assert put(stand, first, **fields)["state"] == "uncertain" and stand.count() == 1
    return first


def card(stand, task, meanwhile=lambda: None, **fields):
    """The same call of a run nobody watches, which she then allows."""
    assert put(stand, task, **fields)["done"] is False
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
    [row] = [row for row in stand.owner.get("/api/acts").json() if row["state"] == "proposed"]
    meanwhile()
    reply = stand.owner.post(f"/api/acts/{row['id']}/decision", json=dict(allow=True))
    assert reply.status_code == 200, reply.text
    [row] = [one for one in stand.owner.get("/api/acts").json() if one["id"] == row["id"]]
    return row


def test_another_place_is_another_appointment(stand):
    first = lost_answer(stand, location="Halle A")
    assert put(stand, first, location="Halle B")["state"] == "accepted"
    assert stand.count() == 2


@pytest.mark.parametrize("asked_by", ["call", "card"])
def test_a_follow_up_that_asks_for_another_room_gets_it(stand, asked_by):
    first = lost_answer(stand)
    if asked_by == "call":
        assert put(stand, after(stand, first), location="Raum B")["note"] == ADDED
    else:
        row = card(stand, after(stand, first, watched=False), location="Raum B")
        assert (row["state"], row["error"]) == ("done", ""), row
    assert stand.count() == 2


@pytest.mark.parametrize("asked_by", ["call", "card"])
def test_another_description_is_not_reported_as_taken_over(stand, asked_by):
    first = lost_answer(stand, description="Bitte Kuchen mitbringen")
    other = dict(description="Bitte Stühle mitbringen")
    if asked_by == "call":
        again = after(stand, first)
        for _ in range(2):  # Said again, and nothing doubles.
            with pytest.raises(HTTPException) as refused:
                put(stand, again, **other)
            assert OTHER in refused.value.detail, refused.value.detail
    else:
        row = card(stand, after(stand, first, watched=False), **other)
        assert row["state"] == "failed" and OTHER in row["error"], row
    assert stand.count() == 1
    # Naming none asks for nothing that would be missing.
    assert put(stand, retry_of(stand, first))["note"] == ALREADY and stand.count() == 1


def test_what_a_calendar_hands_back_is_still_the_same_appointment(stand):
    """Commas, semicolons, backslashes and line breaks come back as they went, or as HTML from Microsoft."""
    if stand.kind == "microsoft":
        stand.graph.html = True
    told = dict(location="Aula, Haus 2; EG", description="Bitte mitbringen:\n- Kuchen, Saft;\n- Stühle \\ Tische <2>")
    first = lost_answer(stand, **told)
    assert put(stand, retry_of(stand, first), **told)["note"] == ALREADY
    assert stand.count() == 1


@pytest.mark.parametrize("place,held", [("Turnhalle", 2), ("Aula", 1)], ids=["elsewhere", "alike"])
def test_a_strangers_appointment_is_not_taken_for_hers_by_its_name(stand, place, held):
    assert put(stand, running_task(stand.user), location=place)["state"] == "accepted"  # Another request's.
    first = running_task(stand.user)
    stand.fault("lost")
    assert put(stand, first)["state"] == "uncertain"
    answer = put(stand, retry_of(stand, first))
    # One alike in all she named may be the same; Lumen says that it is there, not who added it.
    assert answer["note"] == (ADDED if held == 2 else ALREADY) and stand.count() == held


@pytest.mark.parametrize("asked_by", ["call", "card"])
def test_one_she_moved_since_is_not_added_again_unasked(stand, asked_by):
    first = lost_answer(stand)
    stand.move()
    second = after(stand, first, watched=asked_by == "call")
    if asked_by == "call":
        said = put(stand, second)["note"]
    else:
        row = card(stand, second)
        assert row["state"] == "done", row
        said = row["error"]
    if stand.kind == "google":
        # Google takes no name from the caller, so nothing says that it is the moved one.
        assert MOVED not in said and stand.count() == 2
        return
    # Microsoft answers alike whether it added one or had it, so there Lumen does not claim which.
    assert (MOVED if stand.kind == "dav" else UNSEEN) in said and stand.count() == 1, (said, stand.count())
    # Asked for once more, it is a new one. Her yes may have started a turn of its own: the next one follows that.
    with connection() as db:
        latest = db.execute("SELECT * FROM tasks WHERE conversation_id=%s ORDER BY created DESC,id DESC LIMIT 1",
                            (first["conversation_id"],)).fetchone()
    assert put(stand, after(stand, latest))["note"] == ADDED and stand.count() == 2


@pytest.mark.parametrize("stand", ["dav", "microsoft"], indirect=True)
@pytest.mark.parametrize("fault,note", [("swallowed", ALREADY), ("lost", ADDED)])
def test_a_repeated_try_for_another_one_says_what_stands(stand, fault, note):
    """One was added and she moved it; the next one asked for goes unclear. What counts is what stands there now, not
    how many Lumen has added."""
    first = running_task(stand.user)
    assert put(stand, first)["note"] == ADDED
    stand.move()
    second = after(stand, first)
    stand.fault(fault)
    assert put(stand, second)["state"] == "uncertain"
    assert put(stand, retry_of(stand, second))["note"] == note and stand.count() == 2


@pytest.mark.parametrize("stand", ["dav", "microsoft"], indirect=True)
@pytest.mark.parametrize("status", [400, 403, 409, 412])
@pytest.mark.parametrize("since", ["remove", "move"])
def test_a_name_the_calendar_refuses_for_good_is_given_up(stand, status, since):
    """She deleted or moved the appointment whose answer got lost, and the server refuses its name with a code of its
    own. One try says that nothing was added; asked for once more, it is a new one."""
    first = lost_answer(stand)
    getattr(stand, since)()
    stand.taken(status)
    held = stand.count()
    second = retry_of(stand, first)
    said = put(stand, second)
    assert said["state"] == "unchanged" and stand.count() == held, said
    assert said["note"] == MOVED if status == 412 else "Nichts wurde geändert." in said["note"], said
    assert put(stand, retry_of(stand, second))["note"] == ADDED and stand.count() == held + 1


@pytest.mark.parametrize("stand", ["dav", "microsoft"], indirect=True)
@pytest.mark.parametrize("status", [400, 412])
def test_a_refused_name_does_not_prove_that_nothing_stands(stand, status):
    """The calendar refuses the name of an appointment it holds and does not show yet. The next try looks again."""
    first = lost_answer(stand)
    stand.taken(status)
    stand.late(True)
    second = retry_of(stand, first)
    assert put(stand, second)["state"] == "unchanged"
    stand.late(False)
    assert put(stand, retry_of(stand, second))["note"] == ALREADY and stand.count() == 1


@pytest.mark.parametrize("stand", ["dav", "microsoft"], indirect=True)
def test_a_card_allowed_after_a_newer_refused_try_adds_no_second(stand):
    """The calendar shows the appointment late. While a card waits, a newer try ends with nothing added."""
    first = lost_answer(stand)
    stand.late(True)
    newer = []
    row = card(stand, after(stand, first, watched=False),
               lambda: newer.append(put(stand, retry_of(stand, first))["state"]))
    assert newer == ["unchanged"] and stand.count() == 1, (newer, row["error"], stand.count())


@pytest.mark.parametrize("stand", ["dav", "microsoft"], indirect=True)
def test_a_card_waits_for_the_look_where_a_newer_try_may_have_added_it(stand):
    """Nothing arrived, and a card waits with the name of that try. A newer one is refused and uses the name up, the next
    adds the appointment under a name of its own: now only a look keeps the card from adding a second."""
    first = running_task(stand.user)
    stand.fault("lost")
    assert put(stand, first)["state"] == "uncertain"

    def meanwhile():
        stand.refuse(429)
        second = retry_of(stand, first)
        assert put(stand, second)["state"] == "unchanged" and stand.count() == 0
        stand.refuse(None)
        assert put(stand, retry_of(stand, second))["state"] == "accepted" and stand.count() == 1
        stand.blind(True)

    row = card(stand, after(stand, first, watched=False), meanwhile)
    assert stand.count() == 1 and row["state"] == "failed", (stand.count(), row["state"], row["error"])


@pytest.mark.parametrize("stand", ["dav", "microsoft"], indirect=True)
def test_a_refused_try_does_not_count_as_added(stand):
    """Nothing arrived, then the calendar was busy, then one arrived without an answer: the fourth try finds that one."""
    first = running_task(stand.user)
    stand.fault("lost")
    assert put(stand, first)["state"] == "uncertain"
    stand.refuse(429)
    second = retry_of(stand, first)
    assert put(stand, second)["state"] == "unchanged" and stand.count() == 0
    stand.refuse(None)
    stand.fault("swallowed")
    third = retry_of(stand, second)
    assert put(stand, third)["state"] == "uncertain" and stand.count() == 1
    stand.taken(400)
    assert put(stand, retry_of(stand, third))["note"] == ALREADY and stand.count() == 1


def test_microsoft_that_shows_a_new_one_late_gets_no_second(work):
    """Nothing arrived, the second try adds it, and the look after that does not show it yet."""
    first = running_task(work.user)
    work.fault("lost")
    assert put(work, first)["state"] == "uncertain"
    work.late(True)
    second = retry_of(work, first)
    assert put(work, second)["note"] == UNSEEN and work.count() == 1
    work.late(False)
    assert put(work, retry_of(work, second))["note"] == ALREADY and work.count() == 1


def test_a_retry_that_differs_in_spaces_alone_is_the_same_appointment(stand):
    first = lost_answer(stand, location="Aula, Haus 2")
    again = put(stand, retry_of(stand, first), location="Aula,  Haus 2")
    assert again["note"] == ALREADY and stand.count() == 1


@pytest.mark.parametrize("fault", ["lost", "swallowed"])
def test_a_calendar_that_cannot_be_read_does_not_block_the_next_try(stand, fault):
    """The look before the repeated write fails. The name keeps a second one away; Google takes none, so there Lumen
    writes only once it can look."""
    first = running_task(stand.user)
    stand.fault(fault)
    assert put(stand, first)["state"] == "uncertain"
    held = stand.count()
    stand.blind(True)
    second = retry_of(stand, first)
    if stand.kind == "google":
        with pytest.raises(HTTPException):
            put(stand, second)
        assert stand.count() == held
    else:
        state = put(stand, second)["state"]
        assert stand.count() == 1
        if stand.kind == "dav" and fault == "lost":
            # A free path that took it says all there is to know.
            assert state == "accepted"
            return
        assert state == "uncertain"
    stand.blind(False)
    assert put(stand, retry_of(stand, second))["state"] == "accepted" and stand.count() == 1


def test_an_appointment_without_a_duration_hides_none_and_blocks_no_try(stand):
    first = running_task(stand.user)
    stand.fault("lost")
    assert put(stand, first)["state"] == "uncertain"
    stand.point()
    assert put(stand, retry_of(stand, first))["note"] == ADDED and stand.count() == 1
    assert {"Erinnerung", "Elternabend"} <= {event["title"] for event in read(stand)}


# Microsoft's calendar.


@pytest.mark.parametrize("status,said", [(400, "Nichts wurde geändert."), (401, SIGN_IN), (403, SIGN_IN)])
def test_microsoft_a_refused_retry_is_not_unclear_where_nothing_can_be_read(work, status, said):
    first = running_task(work.user)
    work.graph.fault = "lost"
    assert put(work, first)["state"] == "uncertain"
    work.graph.status, work.graph.blind = status, -1
    with pytest.raises(HTTPException) as refused:
        put(work, retry_of(work, first))
    assert said in refused.value.detail and work.count() == 0, refused.value.detail


def test_microsoft_is_unclear_where_the_look_after_a_repeated_write_fails(work):
    first = running_task(work.user)
    work.graph.fault = "lost"
    assert put(work, first)["state"] == "uncertain"
    work.graph.blind = len(work.graph.writes())
    second = retry_of(work, first)
    assert put(work, second)["state"] == "uncertain" and work.count() == 1
    work.graph.blind = None
    assert put(work, retry_of(work, second))["note"] == ALREADY and work.count() == 1


def read(stand):
    reply = stand.owner.get(f"/api/calendar/accounts/{stand.account}/events",
                            params=dict(calendar=stand.calendar, start="2026-10-01", end="2026-11-01"))
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_microsoft_unreadable_event_does_not_hide_others_or_allow_a_retry(work):
    first = lost_answer(work)
    work.graph.events["broken"] = dict(id="broken", start=dict(dateTime="unknown"))
    work.owner.post(f"/api/calendar/accounts/{work.account}/sync").raise_for_status()
    [calendar] = [row["id"] for row in work.owner.get("/api/calendar/overview").json()
                  if row.get("account_id") == work.account]
    shown = work.owner.get(f"/api/calendar/view/{calendar}/events",
                            params=dict(start="2026-10-01", end="2026-11-01", timezone="UTC"))
    assert shown.status_code == 200, shown.text
    assert [row["title"] for row in shown.json()["items"]] == ["Elternabend"]
    assert shown.json()["skipped"] == 1
    with pytest.raises(HTTPException) as refused:
        put(work, retry_of(work, first))
    assert "keine gültige" in refused.value.detail
    assert len(work.graph.writes()) == 1


def test_microsoft_create_and_change(work):
    graph = work.graph
    task = running_task(work.user)
    assert put(work, task, description="Raum 3")["state"] == "accepted"
    [(method, parts, body, match)] = graph.writes()
    assert (method, parts, match) == ("POST", ["work", "events"], None)
    assert body["start"] == dict(dateTime="2026-10-29T18:00:00", timeZone="UTC") and body["transactionId"]
    assert body["subject"] == "Elternabend" and body["location"] == dict(displayName="Aula")
    [event] = read(work)
    change = dict(account_id=work.account, calendar="work", path=event["path"], etag=event["etag"],
                  title="Elternrat", start=event["start"], end=event["end"])
    # Only what changes goes out, over the version read.
    assert tool_dispatch.invoke(task, CONNECTED, change)["state"] == "accepted"
    method, parts, body, match = graph.writes()[-1]
    assert (method, parts, body, match) == ("PATCH", ["work", "events", "made-1"], {"subject": "Elternrat"}, 'W/"1"')
    assert [event["subject"] for event in graph.events.values()] == ["Elternrat"]
    assert read(work)[0]["description"] == "Raum 3"


def test_microsoft_events_are_neither_cancelled_nor_taken_back_from_lumen(work):
    """A connected calendar has no cancel and no way back, so nothing of either reaches Microsoft."""
    graph = work.graph
    task = running_task(work.user, watched=False)
    assert put(work, task)["done"] is False
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
    allow(work)
    [card] = work.owner.get("/api/acts").json()
    assert (card["state"], card["can_undo"], card["step"]["back"]) == ("done", False, False), card
    assert work.owner.post(f"/api/acts/{card['id']}/undo", json={}).status_code == 409
    work.owner.post(f"/api/calendar/accounts/{work.account}/sync").raise_for_status()
    [calendar] = [row["id"] for row in work.owner.get("/api/calendar/overview").json()
                  if row.get("account_id") == work.account]
    cancel = dict(calendar_id=calendar, change=dict(event=dict(id=str(uuid4()), revision=1), cancel=True))
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(running_task(work.user), "lumen_inbox_calendar_edit", cancel)
    assert "nur im ursprünglichen Kalender" in refused.value.detail, refused.value.detail
    assert [request[0] for request in graph.writes()] == ["POST"] and len(graph.events) == 1


@pytest.mark.parametrize("status,said", [
    (401, SIGN_IN), (403, SIGN_IN), (409, "Nichts wurde geändert."), (412, "Nichts wurde geändert."),
    (429, "Nichts wurde geändert."), (500, "unklar"), (503, "unklar")],
    ids=["401", "403", "409", "412", "429", "500", "503"])
def test_microsoft_refusals_say_what_happened(work, status, said):
    work.graph.status = status
    watched = running_task(work.user)
    if said == "unklar":
        answer = put(work, watched)
        assert (answer["state"], answer["uncertain"]) == ("uncertain", True) and said in answer["note"], answer
    else:
        with pytest.raises(HTTPException) as refused:
            put(work, watched)
        assert said in refused.value.detail, refused.value.detail
    task = running_task(work.user, watched=False)
    assert put(work, task, title="Sprechstunde")["done"] is False
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
    [card] = [row for row in work.owner.get("/api/acts").json() if row["state"] == "proposed"]
    work.owner.post(f"/api/acts/{card['id']}/decision", json=dict(allow=True))
    [card] = [row for row in work.owner.get("/api/acts").json() if row["id"] == card["id"]]
    if said == "unklar":
        assert card["state"] == "uncertain", card
    else:
        assert card["state"] == "failed" and said in card["error"], card
    assert len(work.graph.writes()) == 2 and work.graph.events == {}


def test_microsoft_sign_in_refused_at_the_read_before_the_write(work):
    work.graph.read_status = 401
    with pytest.raises(HTTPException) as refused:
        put(work, running_task(work.user))
    assert SIGN_IN in refused.value.detail and work.graph.writes() == [], refused.value.detail

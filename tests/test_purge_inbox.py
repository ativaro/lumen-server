"""Deleting for good in the calendar and the Inbox (`rust/src/purge`): contacts, tasks, drafts, events and cancelled
times of a series. What was shown goes, nothing else, and nothing brings it back."""
import json
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import connection
from test_auth import account
from test_calendar_sharing import event_body
from test_chat import group
from test_chat_meeting_answers import answer, people as people, planned
from test_chat_meeting_dates import one, soon, standing
from test_chat_meetings import livekit as livekit
from test_inbox import setup
from test_inbox_tasks import create, draft as task_body, inbox_target as inbox_target


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def shown(client, kind, **target):
    return ok(client.post("/api/trash/" + kind, json=target or dict(all=True)))


def confirmed(review, **scope):
    return dict(ids=[item["id"] for item in review["items"]], confirmation=review["confirmation"], **scope)


def purge(client, kind, **scope):
    review = shown(client, kind, all=True, **scope)
    return ok(client.post("/api/trash/" + kind, json=confirmed(review, **scope)))


def mentions(*words):
    """Every text and jsonb column of the database that still says one of these."""
    found = set()
    with connection() as db:
        columns = db.execute(
            """SELECT c.table_name t, c.column_name col FROM information_schema.columns c
               JOIN information_schema.tables t USING(table_schema,table_name)
               WHERE c.table_schema='public' AND t.table_type='BASE TABLE'
                 AND c.data_type IN ('text','jsonb','json','character varying','ARRAY')""").fetchall()
        for column in columns:
            for word in words:
                if db.execute(f'SELECT 1 FROM "{column["t"]}" WHERE "{column["col"]}"::text ILIKE %s LIMIT 1',
                              (f"%{word}%",)).fetchone():
                    found.add(f'{column["t"]}.{column["col"]}')
    return found


def word():
    return "w" + uuid4().hex


def notice(user, origin, title):
    with connection() as db:
        return db.execute(
            """INSERT INTO notifications(user_id,data_owner,title,body,origin,push_pending)
               VALUES(%s,ROW(%s,NULL),%s,%s,%s,true) RETURNING id""",
            (user["id"], user["id"], title, title, Jsonb(origin))).fetchone()["id"]


def blanked(identity):
    with connection() as db:
        row = db.execute("SELECT title,body,resolved,push_pending FROM notifications WHERE id=%s", (identity,)).fetchone()
    return (row["title"], row["body"], row["resolved"], row["push_pending"]) == ("—", "", True, False)


# Contacts


def person(name, **fields):
    return dict(id=str(uuid4()), name=name, favorite=False, **fields)


def binned_contact(client, name, **fields):
    contact = ok(client.post("/api/inbox/contacts", json=person(name, **fields)))
    return ok(client.delete(f"/api/inbox/contacts/{contact['id']}?revision={contact['revision']}"))


def test_contacts_go_as_shown_and_only_their_own():
    owner, _ = account()
    stranger, _ = account()
    secret, note = word(), word()
    email = "gone@example.test"
    one = binned_contact(owner, secret, email=email, note=note)
    theirs = binned_contact(stranger, "theirs")
    preferences = ok(owner.get("/api/inbox/preferences"))
    ok(owner.put("/api/inbox/preferences", json={**preferences, "recipient_groups": [dict(name="Team", emails=[email])]}))
    review = shown(owner, "contacts")
    assert review["items"] == [dict(id=one["id"], name=secret)] and review["stays"] == []
    for client, body in [(stranger, confirmed(review)), (owner, dict(ids=[theirs["id"]]))]:
        assert client.post("/api/trash/contacts", json=body).status_code == 409
    late = binned_contact(owner, "late")
    assert ok(owner.post("/api/trash/contacts", json=confirmed(review))) == dict(deleted=1)
    assert [c["id"] for c in ok(owner.get("/api/inbox/contacts?trash=true"))["items"]] == [late["id"]]
    assert [c["id"] for c in ok(stranger.get("/api/inbox/contacts?trash=true"))["items"]] == [theirs["id"]]
    # The group keeps the address; nothing else says the name or the note.
    assert ok(owner.get("/api/inbox/preferences"))["recipient_groups"][0]["emails"] == [email]
    assert mentions(secret, note) == set()
    # A late edit and a restore find nothing.
    assert owner.put("/api/inbox/contacts/" + one["id"], json={**one, "trashed": False}).status_code == 404
    assert owner.post(f"/api/inbox/contacts/{one['id']}/restore", json=dict(revision=2)).status_code == 404


@pytest.mark.parametrize("again", [False, True])
def test_a_contact_taken_back_since_it_was_shown_stays(again):
    owner, _ = account()
    one = binned_contact(owner, "one")
    review = shown(owner, "contacts")
    back = ok(owner.post(f"/api/inbox/contacts/{one['id']}/restore", json=dict(revision=one["revision"])))
    if again:
        ok(owner.delete(f"/api/inbox/contacts/{one['id']}?revision={back['revision']}"))
    assert owner.post("/api/trash/contacts", json=confirmed(review)).status_code == 409
    assert ok(owner.get("/api/inbox/contacts/" + one["id"]))["name"] == "one"


# Tasks


def binned_task(client, **fields):
    body = {**task_body(), **fields}
    task = create(client, body)
    url = "/api/inbox/tasks/" + task["id"]
    edited = ok(client.put(url, json={**body, "operation_id": str(uuid4()), "revision": 1, "body": body["body"] + " more"}))
    return ok(client.patch(url, json=dict(revision=edited["revision"], done=False, trashed=True))), body


def test_a_task_goes_with_its_texts_edits_and_notices(inbox_target):
    owner, user = account()
    stranger, _ = account()
    title = word()
    task, body = binned_task(owner, title=title)
    told = notice(user, dict(kind="inbox_task", id=task["id"]), title)
    first = "inbox-" + task["id"].replace("-", "")
    with connection() as db:
        # A later text Lumen wrote stands in another object; the first one stays stored until the task goes.
        db.execute("UPDATE inbox_tasks SET body_key='inbox-edit-later' WHERE id=%s", (task["id"],))
        # As after a step of Lumen's that kept the way back (`swap` with `keep`): the first object was never marked.
        db.execute("DELETE FROM storage_gc WHERE key=%s", (first,))
        keys = {row["k"] for row in db.execute(
            "SELECT body_key k FROM inbox_tasks UNION SELECT object_key FROM inbox_task_edits").fetchall()}
    review = shown(owner, "tasks")
    assert review["items"] == [dict(id=task["id"], name=title)]
    assert stranger.post("/api/trash/tasks", json=confirmed(review)).status_code == 409
    late, _ = binned_task(owner, title="late")
    assert ok(owner.post("/api/trash/tasks", json=confirmed(review))) == dict(deleted=1)
    assert [t["id"] for t in ok(owner.get("/api/inbox/tasks?trash=true"))["items"]] == [late["id"]]
    assert blanked(told) and mentions(title) == set()
    with connection() as db:
        queued = {row["key"] for row in db.execute("SELECT key FROM storage_gc").fetchall()}
        assert keys | {first} <= queued, (keys, queued)
        assert db.execute("SELECT count(*) n FROM inbox_task_edits WHERE task_id=%s", (task["id"],)).fetchone()["n"] == 0
    # A retried edit and a late tick find nothing.
    url = "/api/inbox/tasks/" + task["id"]
    assert owner.put(url, json={**body, "operation_id": str(uuid4()), "revision": 2}).status_code == 404
    assert owner.patch(url, json=dict(revision=3, done=True, trashed=False)).status_code == 404


def test_a_task_restored_since_it_was_shown_stays(inbox_target):
    owner, _ = account()
    task, _ = binned_task(owner, title="kept")
    review = shown(owner, "tasks")
    ok(owner.patch("/api/inbox/tasks/" + task["id"], json=dict(revision=task["revision"], done=False, trashed=False)))
    assert owner.post("/api/trash/tasks", json=confirmed(review)).status_code == 409
    assert [t["title"] for t in ok(owner.get("/api/inbox/tasks"))["items"]] == ["kept"]


# Drafts


def binned_draft(owner, cfg, attach=None, **fields):
    body = dict(id=str(uuid4()), account_id=cfg["id"], recipients=["to@example.test"], subject="Draft", body="Text")
    body.update(fields)
    draft = ok(owner.post("/api/inbox/drafts", json=body))
    path = "/api/inbox/drafts/" + body["id"]
    if attach:
        draft = ok(owner.post(f"{path}/attachments/{uuid4()}",
                              params=dict(revision=draft["revision"], name=attach, size=7), content=b"Content"))
    ok(owner.post(path + "/decline", json=dict(revision=draft["revision"])))
    return body, path


def test_a_draft_is_emptied_with_its_files_and_nothing_brings_it_back(inbox_target, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    stranger, _ = account()
    subject, text, name, address = word(), word(), word() + ".txt", word() + "@example.test"
    body, path = binned_draft(owner, cfg, attach=name, subject=subject, body=text, recipients=[address])
    waiting, waiting_path = binned_draft(owner, cfg, subject="queued")
    ok(owner.post(waiting_path + "/restore", json=dict(revision=2)))
    ok(owner.post(waiting_path + "/approve", json=dict(revision=3)))
    told = notice(user, dict(kind="mail_draft", id=body["id"]), subject)
    with connection() as db:
        key = db.execute("SELECT object_key k FROM inbox_draft_attachments").fetchone()["k"]
    review = shown(owner, "drafts")
    assert review["items"] == [dict(id=body["id"], name=subject)]
    assert stranger.post("/api/trash/drafts", json=confirmed(review)).status_code == 409
    # Queued, sent and open drafts are in no bin.
    assert owner.post("/api/trash/drafts", json=dict(ids=[waiting["id"]])).status_code == 409
    assert ok(owner.post("/api/trash/drafts", json=confirmed(review))) == dict(deleted=1)
    assert blanked(told) and mentions(subject, text, name, address) == set()
    with connection() as db:
        assert db.execute("SELECT 1 FROM storage_gc WHERE key=%s", (key,)).fetchone()
        assert db.execute("SELECT count(*) n FROM inbox_draft_attachments").fetchone()["n"] == 0
        assert db.execute("SELECT state FROM mail_drafts WHERE id=%s", (waiting["id"],)).fetchone()["state"] == "queued"
    assert [d["id"] for d in ok(owner.get("/api/inbox/drafts"))] == [waiting["id"]]
    assert owner.get(path).status_code == 404
    # The offline queue of a browser sends it again, as new or as a change; a restore finds nothing.
    assert owner.post("/api/inbox/drafts", json=body).status_code == 409
    assert owner.put(path, json={**body, "revision": 3}).status_code == 404
    assert owner.post(path + "/restore", json=dict(revision=3)).status_code == 404
    assert owner.post("/api/trash/drafts", json=dict(all=True)).status_code == 409
    assert mentions(subject, text, name, address) == set()


def test_a_draft_restored_since_it_was_shown_stays(inbox_target, monkeypatch, tmp_path):
    owner, _, cfg = setup(monkeypatch, tmp_path)
    _, path = binned_draft(owner, cfg, subject="kept")
    review = shown(owner, "drafts")
    ok(owner.post(path + "/restore", json=dict(revision=2)))
    assert owner.post("/api/trash/drafts", json=confirmed(review)).status_code == 409
    assert ok(owner.get(path))["subject"] == "kept"


# Calendar


def calendar(client):
    identity = ok(client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Verein")))["id"]
    return identity, "/api/calendar/local/" + identity


def binned_event(client, base, **fields):
    body = {**event_body(), **fields}
    ok(client.post(base + "/events", json=body))
    ok(client.delete(f"{base}/events/{body['id']}?revision=1"))
    return body


def bin_of(client, base):
    return ok(client.get(base + "/trash"))["items"]


def events(client, base):
    return ok(client.get(base + "/events?start=2026-10-01&end=2026-12-01"))["items"]


def test_an_event_keeps_its_row_without_content(inbox_target):
    owner, user = account()
    stranger, _ = account()
    identity, base = calendar(owner)
    title, text, place, guest = word(), word(), word(), word() + "@example.test"
    body = binned_event(owner, base, title=title, description=text, location=place, attendees=[guest])
    path = f"{base}/events/{body['id']}"
    told = notice(user, dict(kind="calendar_event", id=identity, item_id=body["id"], occurrence=body["start"]), title)
    assert owner.post("/api/trash/calendar", json=dict(all=True)).status_code == 422
    review = shown(owner, "calendar", all=True, calendar=identity)
    assert review["items"] == [dict(id=body["id"], name=title + " · 29.10.2026")]
    assert stranger.post("/api/trash/calendar", json=confirmed(review, calendar=identity)).status_code == 404
    late = binned_event(owner, base, title="late")
    assert ok(owner.post("/api/trash/calendar", json=confirmed(review, calendar=identity))) == dict(deleted=1)
    assert [row["id"] for row in bin_of(owner, base)] == [late["id"]]
    assert blanked(told) and mentions(title, text, place, guest) == set()
    assert owner.post(path + "/restore", json=dict(revision=2)).status_code == 409
    assert owner.put(path, json={**body, "revision": 2}).status_code == 404
    assert owner.post(base + "/events", json=body).status_code == 409
    assert owner.delete(path + "?revision=2").status_code == 409
    assert mentions(title, text, place, guest) == set() and events(owner, base) == []


def test_an_event_restored_since_it_was_shown_stays():
    owner, _ = account()
    identity, base = calendar(owner)
    body = binned_event(owner, base, title="kept")
    review = shown(owner, "calendar", all=True, calendar=identity)
    ok(owner.post(f"{base}/events/{body['id']}/restore", json=dict(revision=2)))
    assert owner.post("/api/trash/calendar", json=confirmed(review, calendar=identity)).status_code == 409
    assert events(owner, base)[0]["title"] == "kept"


def test_only_the_owner_of_a_calendar_deletes_for_good():
    owner, _ = account()
    editor, who_edits = account()
    reader, who_reads = account()
    identity, base = calendar(owner)
    for client, user, role in [(editor, who_edits, "editor"), (reader, who_reads, "reader")]:
        revision = ok(owner.get("/api/calendar/local"))[0]["revision"]
        grant = ok(owner.post(base + "/shares", json=dict(email=user["email"], role=role, revision=revision)))
        ok(client.post(base + "/membership", json=dict(grant_id=grant["id"], action="accept")))
    body = binned_event(owner, base, title="shared")
    review = shown(owner, "calendar", all=True, calendar=identity)
    seen = shown(editor, "calendar", all=True, calendar=identity)
    assert seen["items"] == [] and seen["confirmation"] is None
    assert "nur endgültig löschen" in seen["stays"][0]["reason"]
    for client in (editor, reader):
        assert client.post("/api/trash/calendar", json=confirmed(review, calendar=identity)).status_code in (403, 409)
    assert [row["id"] for row in bin_of(owner, base)] == [body["id"]]


def series(client, base, **fields):
    body = dict(id=str(uuid4()), title="Weekly", start="2026-10-20T09:00:00+02:00", end="2026-10-20T10:00:00+02:00",
                repeat="weekly", timezone="Europe/Zurich", recurrence=dict(count=4), **fields)
    ok(client.post(base + "/events", json=body))
    return body


SECOND = "2026-10-27T08:00:00Z"


def step(client, base, body, revision, action, **fields):
    return client.patch(f"{base}/events/{body['id']}/occurrence",
                        json={"operation_id": str(uuid4()), "revision": revision, "scope": "one", "action": action,
                              "occurrence": SECOND, **fields})


def cancelled_once(client, base, title, text):
    body = series(client, base)
    ok(step(client, base, body, 1, "save", event={**body, "repeat": "none", "recurrence": {}, "title": title,
                                                  "description": text, "start": SECOND, "end": "2026-10-27T09:00:00Z"}))
    ok(step(client, base, body, 2, "cancel"))
    return body


def test_a_cancelled_time_stays_cancelled_and_loses_its_content():
    owner, user = account()
    identity, base = calendar(owner)
    title, text = word(), word()
    body = cancelled_once(owner, base, title, text)
    told = notice(user, dict(kind="calendar_event", id=identity, item_id=body["id"],
                             occurrence="2026-10-27T08:00:00+00:00"), title)
    review = shown(owner, "calendar", all=True, calendar=identity)
    key = review["items"][0]["id"]
    assert key == body["id"] + "/2026-10-27T08:00:00+00:00" and title in review["items"][0]["name"]
    assert ok(owner.post("/api/trash/calendar", json=confirmed(review, calendar=identity))) == dict(deleted=1)
    assert bin_of(owner, base) == [] and blanked(told) and mentions(title, text) == set()
    assert [e["title"] for e in events(owner, base)] == ["Weekly"] * 3
    for action in ("restore", "reset", "cancel"):
        assert step(owner, base, body, 3, action).status_code == 409, action
    assert step(owner, base, body, 3, "save", event={**body, "repeat": "none", "recurrence": {}}).status_code == 409
    assert [e["title"] for e in events(owner, base)] == ["Weekly"] * 3
    # The previous version restores by taking the exception away: the database refuses.
    with connection() as db:
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute("UPDATE inbox_calendar_events SET payload=payload #- %s WHERE id=%s",
                       (["_exceptions", "2026-10-27T08:00:00+00:00"], body["id"]))
    # A change of the whole series keeps it cancelled.
    ok(owner.put(f"{base}/events/{body['id']}", json={**body, "title": "Renamed", "revision": 3}))
    assert [e["title"] for e in events(owner, base)] == ["Renamed"] * 3
    # So do a change of another time and the series going to the bin and back.
    other = next(e for e in events(owner, base))
    ok(step(owner, base, body, 4, "save", occurrence=other["occurrence_key"],
            event={**body, "title": "Moved", "start": other["start"], "end": other["end"],
                   "repeat": "none", "recurrence": {}}))
    ok(owner.delete(f"{base}/events/{body['id']}?revision=5"))
    ok(owner.post(f"{base}/events/{body['id']}/restore", json=dict(revision=6)))
    assert sorted(e["title"] for e in events(owner, base)) == ["Moved", "Renamed", "Renamed"]


def test_a_time_restored_and_cancelled_again_is_not_deleted():
    owner, _ = account()
    identity, base = calendar(owner)
    body = cancelled_once(owner, base, "kept", "text")
    review = shown(owner, "calendar", all=True, calendar=identity)
    ok(step(owner, base, body, 3, "restore"))
    ok(step(owner, base, body, 4, "cancel"))
    assert owner.post("/api/trash/calendar", json=confirmed(review, calendar=identity)).status_code == 409
    assert "kept" in bin_of(owner, base)[0]["title"]


@pytest.mark.parametrize("occurrence", ["2026-10-20T07:00:00Z", SECOND])
def test_nothing_of_a_split_off_series_is_left_where_it_came_from(occurrence):
    """`following` keeps a way back with the later times in the series they came from; from the first time on that
    series stays, closed and in no list, with all of it."""
    owner, _ = account()
    identity, base = calendar(owner)
    title = word()
    body = series(owner, base)
    rest = str(uuid4())
    start = occurrence.replace("T07", "T07").replace("Z", "+00:00")
    ok(owner.patch(f"{base}/events/{body['id']}/occurrence", json=dict(
        operation_id=str(uuid4()), revision=1, scope="following", action="save", occurrence=occurrence,
        event={**body, "id": rest, "title": title, "start": start,
               "end": start.replace("T07", "T08").replace("T08:00:00+", "T09:00:00+"), "recurrence": dict(count=2)})))
    if occurrence.startswith("2026-10-20"):
        # The closed row holds what the series was.
        with connection() as db:
            db.execute("UPDATE inbox_calendar_events SET payload=payload||%s WHERE id=%s",
                       (Jsonb(dict(description=title)), body["id"]))
    revision = next(e for e in events(owner, base) if e["id"] == rest)["revision"]
    ok(owner.delete(f"{base}/events/{rest}?revision={revision}"))
    purge(owner, "calendar", calendar=identity)
    assert mentions(title) == set()


def test_a_cancelled_invitation_cannot_be_prepared_from_a_purged_event(inbox_target, monkeypatch, tmp_path):
    owner, _, cfg = setup(monkeypatch, tmp_path)
    identity, base = calendar(owner)
    body = binned_event(owner, base, title="gone")
    purge(owner, "calendar", calendar=identity)
    refused = owner.post(f"{base}/events/{body['id']}/invitation",
                         json=dict(id=str(uuid4()), account_id=cfg["id"], revision=2, method="CANCEL"))
    assert refused.status_code == 409, refused.text


def test_the_receipts_of_runs_and_acts_lose_the_content(inbox_target):
    owner, user = account()
    title = word()
    chat = native_worker.running_task(user, watched=False)
    task, _ = binned_task(owner, title=title)
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result)
                      SELECT %s,id,data_owner,actor_id,'lumen_inbox_task_create',%s,'completed',%s
                      FROM tasks WHERE id=%s""",
                   (str(uuid4()), Jsonb(dict(title=title)), Jsonb(dict(id=task["id"], title=title)), chat["id"]))
    purge(owner, "tasks")
    assert mentions(title) == set()


# Meetings of a chat


def test_coming_after_the_termin_was_deleted_for_good_makes_a_new_one(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = planned(anna, chat, title="Gartenfest", starts=soon(hours=3).isoformat())
    row = one(meeting, ben)
    ok(ben.client.delete(f"/api/calendar/local/{row['calendar_id']}/events/{row['id']}",
                         params=dict(revision=row["revision"])))
    purge(ben.client, "calendar", calendar=str(row["calendar_id"]))
    ok(answer(ben, meeting, True))
    mine = one(meeting, ben)
    assert mine["id"] != row["id"] and mine["payload"]["title"] == "Gartenfest"
    # Not coming takes that one out again.
    ok(answer(ben, meeting, False))
    assert standing(meeting, ben) == []


def test_what_runs_read_and_listed_of_an_inbox_thing_goes_with_it(inbox_target):
    owner, user = account()
    title = word()
    body = {**task_body(), "title": title}
    task = create(owner, body)
    contact = ok(owner.post("/api/inbox/contacts", json=person(title)))
    chat = native_worker.running_task(user, tools_enabled=True)
    tool_dispatch.invoke(chat, "lumen_inbox_read", dict(area="tasks", resource=task["id"]))
    tool_dispatch.invoke(chat, "lumen_inbox_read", dict(area="tasks"))
    tool_dispatch.invoke(chat, "lumen_inbox_tasks", dict())
    tool_dispatch.invoke(chat, "lumen_inbox_contacts", dict())
    assert "assistant_tool_calls.result" in mentions(title)
    ok(owner.patch("/api/inbox/tasks/" + task["id"], json=dict(revision=1, done=False, trashed=True)))
    ok(owner.delete(f"/api/inbox/contacts/{contact['id']}?revision={contact['revision']}"))
    purge(owner, "tasks")
    purge(owner, "contacts")
    assert mentions(title) == set()


def test_what_runs_read_of_an_appointment_goes_with_it():
    owner, user = account()
    identity, base = calendar(owner)
    title = word()
    body = {**event_body(), "title": title}
    ok(owner.post(base + "/events", json=body))
    chat = native_worker.running_task(user, tools_enabled=True)
    tool_dispatch.invoke(chat, "lumen_inbox_read", dict(area="calendar", calendar=identity, resource=body["id"]))
    tool_dispatch.invoke(chat, "lumen_inbox_calendar_events",
                         dict(calendar_id=identity, start="2026-10-01", end="2026-12-01"))
    revision = next(e for e in events(owner, base) if e["id"] == body["id"])["revision"]
    ok(owner.delete(f"{base}/events/{body['id']}?revision={revision}"))
    assert "assistant_tool_calls.result" in mentions(title)
    purge(owner, "calendar", calendar=identity)
    assert mentions(title) == set()


def test_what_a_run_was_told_of_recipients_goes_with_the_contact():
    owner, user = account()
    title = word()
    made = ok(owner.post("/api/inbox/contacts", json=person(title, email=title + "@example.test")))
    task = native_worker.running_task(user, tools_enabled=True)
    found = tool_dispatch.invoke(task, "lumen_inbox_recipients", dict(query=title))
    print("FOUND", found)
    assert title in json.dumps(found)
    assert "assistant_tool_calls.result" in mentions(title)
    ok(owner.delete(f"/api/inbox/contacts/{made['id']}?revision={made['revision']}"))
    ok(owner.post("/api/trash/contacts", json=confirmed(shown(owner, "contacts"))))
    with connection() as db:
        kept = db.execute("SELECT arguments,result FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)).fetchall()
    assert mentions(title) == set(), (found, made["id"], kept)

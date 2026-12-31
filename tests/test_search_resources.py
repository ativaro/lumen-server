"""Common app search: private rows, existing grants, paging, agent receipts and measured HTTP reads.

All providers and people below are synthetic. No mail/calendar provider is contacted by the search.
"""
import json
import time
from datetime import datetime
from statistics import median
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from database import connection
from rust_tool_fixture import drive_tools, running
from test_account_sync import share
from test_auth import account
from test_chat import ok, person
from test_chat_links import email, event, inbox_task, mail, project, project_task
from test_inbox_tasks import inbox_target
from test_rust_project_search import search as agent_search
from test_project_sync import paired
from test_search import entry, search


def group(who, app, **asked):
    return search(who, app=app, **asked)["groups"][0]


def ids(rows):
    return {row["id"] for row in rows}


def make(who, kind, title):
    if kind == "mail":
        return mail(who, title)
    if kind == "event":
        return event(who, title)
    if kind == "project":
        return project(who, title)
    if kind == "inbox_task":
        return inbox_task(who, title)
    if kind == "project_task":
        parent = project(who, "Projekt")
        return dict(project_task(who, parent, title), project_id=parent["id"])
    # An ordinary visible task, as stored by a task producer. Its read path is /api/tasks/{id}.
    result = ok(who.client.post("/api/tasks", json=dict(prompt=title, idempotency_key=str(uuid4()))))
    with connection() as db:
        db.execute("UPDATE tasks SET kind='analysis',state='completed',title=%s WHERE id=%s", (title, result["id"]))
    return result


@pytest.mark.parametrize("kind,app", [("mail", "mail"), ("event", "event"), ("project", "project"),
                                     ("inbox_task", "task"), ("project_task", "task"), ("task", "task")])
def test_each_area_returns_only_the_persons_own_hits_and_exact_route_ids(inbox_target, kind, app):
    anna, ben = person("Anna"), person("Ben")
    mine, theirs = make(anna, kind, "Suchprobe Anna"), make(ben, kind, "Suchprobe Ben")
    for who, own, other in ((anna, mine, theirs), (ben, theirs, mine)):
        rows = group(who, app, q="Suchprobe")["hits"]
        assert ids(rows) == {own["id"]}
        row = rows[0]
        assert row["kind"] == kind and other["id"] not in json.dumps(rows)
        assert {"id", "title", "text", "updated"} <= row.keys()
        if kind == "event":
            assert row["calendar_id"] == own["calendar_id"]
            assert row["start"] == "2026-12-15T18:00:00+01:00"
        elif kind == "project_task":
            assert row["project_id"] == own["project_id"]
        elif kind == "mail":
            assert row["uid"] == 1 and row["validity"] == "1" and row["folder"] == "INBOX"
        elif kind == "inbox_task":
            assert ok(who.client.get("/api/inbox/tasks/" + row["id"]))["id"] == row["id"]
            assert who.client.get("/api/inbox/tasks/" + other["id"]).status_code == 404
        elif kind == "task":
            assert ok(who.client.get("/api/tasks/" + row["id"]))["id"] == row["id"]
            assert who.client.get("/api/tasks/" + other["id"]).status_code == 404


def test_calendar_invitation_acceptance_and_revocation_are_the_existing_read_rights(inbox_target):
    anna, ben = person("Anna"), person("Ben")
    meeting = event(anna, "Grenzprobe Termin")
    url = "/api/calendar/local/" + meeting["calendar_id"]
    grant = ok(anna.client.post(url + "/shares", json=dict(email=email(ben), role="reader", revision=1)))
    assert not group(ben, "event", q="Grenzprobe")["hits"], "an invitation grants no read"
    ok(ben.client.post(url + "/membership", json=dict(grant_id=grant["id"], action="accept")))
    assert ids(group(ben, "event", q="Grenzprobe")["hits"]) == {meeting["id"]}
    current = ok(anna.client.get(url + "/shares"))[0]
    ok(anna.client.delete(url + "/shares/" + grant["id"], params=dict(revision=current["revision"])))
    assert not group(ben, "event", q="Grenzprobe")["hits"]


def test_shared_project_and_its_tasks_vanish_when_membership_is_removed(inbox_target):
    anna, ben = person("Anna"), person("Ben")
    parent = project(anna, "Grenzprobe Garten")
    child = project_task(anna, parent, "Grenzprobe Zaun")
    assert not group(ben, "project", q="Grenzprobe")["hits"]
    assert not group(ben, "task", q="Grenzprobe")["hits"]
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (parent["id"], ben.id))
    assert ids(group(ben, "project", q="Grenzprobe")["hits"]) == {parent["id"]}
    assert ids(group(ben, "task", q="Grenzprobe")["hits"]) == {child["id"]}
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s", (parent["id"],))
    assert not group(ben, "project", q="Grenzprobe")["hits"]
    assert not group(ben, "task", q="Grenzprobe")["hits"]


def test_words_in_stored_text_literal_signs_time_and_removed_entries(inbox_target):
    anna = person("Anna")
    parent = project(anna, "Suchprobe")
    child = project_task(anna, parent, "Zaun")
    meeting = event(anna, "Besprechung")
    message = mail(anna, "Rechnung")
    todo = inbox_task(anna, "0% Noch offen")
    with connection() as db:
        db.execute("UPDATE project_collections SET notes=%s WHERE id=%s", ("Kranich 100% a_b", parent["id"]))
        db.execute("UPDATE project_items SET notes=%s WHERE id=%s", ("Kranich 100% a_b", child["id"]))
        db.execute("UPDATE inbox_calendar_events SET payload=payload||%s WHERE id=%s", (Jsonb(dict(location="Kranich 100% a_b")), meeting["id"]))
        db.execute("UPDATE inbox_message_states SET metadata=metadata||%s WHERE id=%s", (Jsonb(dict(sender="Kranich 100% a_b")), message["id"]))
    for app, identity in (("project", parent["id"]), ("task", child["id"]), ("event", meeting["id"]), ("mail", message["id"])):
        assert ids(group(anna, app, q="a_b KRANICH 0%")["hits"]) == {identity}
        assert not group(anna, app, q="axb")["hits"]
        assert not group(anna, app, q="Kranich", to="2000-01-01T00:00:00Z")["hits"]
        assert not group(anna, app, q="Kranich", **{"from": "2099-01-01T00:00:00Z"})["hits"]
        assert ids(group(anna, app, q="Kranich", **{"from": "2000-01-01T00:00:00Z"})["hits"]) == {identity}
    with connection() as db:
        db.execute("UPDATE project_collections SET archived=true WHERE id=%s", (parent["id"],))
        db.execute("UPDATE inbox_calendar_events SET payload=payload||'{\"_trashed\":true}' WHERE id=%s", (meeting["id"],))
        db.execute("UPDATE mail_accounts SET revoked=true WHERE id=(SELECT account_id FROM inbox_message_states WHERE id=%s)", (message["id"],))
    ok(anna.client.patch("/api/inbox/tasks/" + todo["id"], json=dict(revision=1, done=False, trashed=True)))
    for app in ("project", "task", "event", "mail"):
        assert not group(anna, app, q="0%")["hits"]


@pytest.mark.parametrize("app", ["mail", "event", "project", "task"])
def test_new_groups_page_without_duplicates_or_missing_hits(inbox_target, app):
    anna = person("Anna")
    # More than one single-app page; task pages mix all three existing sources.
    expected = set()
    for n in range(24):
        kind = app if app != "task" else ("inbox_task", "project_task", "task")[n % 3]
        expected.add(make(anna, kind, f"Seitenprobe {n:02}")["id"])
    first = next(g for g in search(anna, q="Seitenprobe")["groups"] if g["app"] == app)
    assert len(first["hits"]) == 5 and first["next"] == 5
    seen = [row["id"] for row in first["hits"]]
    while first["next"] is not None:
        first = group(anna, app, q="Seitenprobe", before=first["next"])
        seen.extend(row["id"] for row in first["hits"])
    assert len(seen) == len(set(seen)) == 24 and set(seen) == expected
    assert anna.client.get("/api/search", params=dict(app=app, before=-1)).status_code == 422


def test_agent_uses_the_same_search_with_device_and_destination_rights(inbox_target, drive_tools):
    owner, user = account()
    other, second = account()
    anna, ben = SimpleNamespace(client=owner, id=str(user["id"])), SimpleNamespace(client=other, id=str(second["id"]))
    kinds = ("mail", "event", "project", "project_task", "inbox_task", "task")
    mine = {make(anna, kind, "Agentenprobe")["id"] for kind in kinds}
    theirs = {make(ben, kind, "Agentenprobe")["id"] for kind in kinds}
    query = "Agentenprobe Kranich"
    assert ids(agent_search(running(owner, user), query)) == mine
    assert ids(agent_search(running(other, second), query)) == theirs
    browser = search(anna, q="Agentenprobe")
    assert {row["id"] for g in browser["groups"] for row in g["hits"]} == mine
    assert agent_search(running(owner, user, destination=share(user, second)), query) == []
    for rights, allowed in ((["memory", "tasks"], {"task"}), (["memory", "tasks", "projects"], {"project", "project_task", "task"}),
                            (["memory", "tasks", "inbox"], {"mail", "event", "inbox_task", "task"})):
        _, device = paired(owner, rights)
        found = agent_search(running(owner, user, device=device["id"]), query)
        assert {row["kind"] for row in found} == allowed
        assert ids(found) <= mine
    assert agent_search(running(owner, user), query, offset=1) == []


@pytest.mark.parametrize("kind", ["project", "project_task", "mail", "event", "inbox_task", "task"])
def test_agent_ranks_partial_words_and_related_forms_before_limiting(inbox_target, drive_tools, kind):
    owner, user = account()
    who = SimpleNamespace(client=owner, id=str(user["id"]))
    best = make(who, kind, "Gartenhaus Dachfenster")
    # The strongest hit is older than an entire result page of weaker matches.
    weaker = {make(who, kind, "Gartenhaus")["id"] for _ in range(55)}
    task = running(owner, user)
    found = agent_search(task, "Gartenhaus Dachfenster Kranich")
    assert found and found[0]["id"] == best["id"]
    assert len(found) == 10 and ids(found[1:]) <= weaker
    assert ids(agent_search(task, "Dachfenstern abgleichen")) == {best["id"]}
    assert not agent_search(task, "Seidenpapier")
    # The browser retains its literal all-words filter.
    assert not any(g["hits"] for g in search(who, q="Gartenhaus Dachfenster Kranich")["groups"])


def test_agent_orders_project_tasks_by_relevance_and_searches_beyond_the_excerpt(inbox_target, drive_tools):
    owner, user = account()
    who = SimpleNamespace(client=owner, id=str(user["id"]))
    parent = project(who, "Gartenhaus")
    child = project_task(who, parent, "Gartenhaus Dachfenster")
    # The original search covered 20000 note characters in addition to the project name.
    notes = ("Weiter. " * 2500)[:20000 - len("Regenrinne")] + "Regenrinne"
    with connection() as db:
        db.execute("UPDATE project_items SET notes=%s WHERE id=%s", (notes, child["id"]))
    task = running(owner, user)
    found = agent_search(task, "Gartenhaus Dachfenster Kranich")
    assert [row["id"] for row in found] == [child["id"], parent["id"]]
    (found,) = agent_search(task, "Regenrinnen prüfen")
    assert found["id"] == child["id"] and len(found["notes"]) == 200


@pytest.mark.parametrize("stamp", ["2026-12-01T12:34:56", "2026-12-01T12:34:56.1", "2026-12-01T12:34:56.123400"])
def test_project_source_lookup_preserves_six_fractional_digits(inbox_target, stamp):
    who = person("Anna")
    note = ok(who.client.post("/api/documents", json=dict(title="Zeitprobe", body="")))
    with connection() as db:
        db.execute("UPDATE documents SET updated=%s::timestamptz WHERE id=%s", (stamp + "+00:00", note["id"]))
    result = ok(who.client.get("/api/project-collections/resources/search", params=dict(kind="note", query="Zeitprobe")))
    (found,) = result["items"]
    assert found["updated"] == datetime.fromisoformat(stamp + "+00:00").isoformat(timespec="microseconds")


def test_task_search_uses_the_task_readers_source_rights_and_hides_background_jobs(inbox_target, drive_tools):
    owner, user = account()
    who = SimpleNamespace(client=owner, id=str(user["id"]))
    visible = make(who, "task", "Grenzaufgabe sichtbar")
    hidden = [make(who, "task", "Grenzaufgabe verborgen") for _ in range(3)]
    with connection() as db:
        db.execute("UPDATE tasks SET kind='memory_learning' WHERE id=%s", (hidden[0]["id"],))
        db.execute("UPDATE tasks SET kind='photo_process',photo_background=true,tools_enabled=false WHERE id=%s", (hidden[1]["id"],))
        # A stored Inbox context on a non-Inbox task is not readable by the ordinary task reader either.
        db.execute("UPDATE tasks SET attachments=%s WHERE id=%s", (Jsonb([dict(kind="inbox", scope=dict(area="tasks"), title="Synthetic context")]), hidden[2]["id"]))
    assert owner.get("/api/tasks/" + hidden[2]["id"]).status_code == 403
    assert ids(group(who, "task", q="Grenzaufgabe")["hits"]) == {visible["id"]}
    assert ids(agent_search(running(owner, user), "Grenzaufgabe prüfen")) == {visible["id"]}


@pytest.mark.parametrize("kind", ["mail", "event", "inbox_task"])
def test_real_agent_receipt_keeps_resource_hits_out_of_note_sources_and_inbox_foreign(monkeypatch, inbox_target, kind):
    import native_worker
    from test_taskexec import submit, note
    from test_taskexec_tools import call, receipts, run, value
    client, user = account()
    who = SimpleNamespace(client=client, id=str(user["id"]))
    resource = make(who, kind, "Belegprobe")
    memo = note(client, "Belegprobe", "Notiz", ai_allowed=True)
    found = []

    def respond(task, context, check, progress):
        found.extend(value(call(task["_native"], "lumen_notes_search", dict(query="Belegprobe"), 2)))
        check()
        return "Synthetic search answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    _, task = run(identity)
    assert task["state"] == "completed", task["error"]
    assert ids(found) == {resource["id"], memo["id"]}
    (receipt,) = receipts(identity)
    assert receipt["state"] == "completed" and receipt["sources"] == [memo["id"]]
    assert receipt["source_revisions"] == {memo["id"]: 1}, "Inbox content must not receive own:read"


def test_common_search_latency_with_12000_synthetic_rows(inbox_target, drive_tools, capsys):
    owner, user = account()
    anna, ben = SimpleNamespace(client=owner, id=str(user["id"])), person("Ben")
    # 2 people x 4 new areas x 1500 rows. Bodies of mail and Inbox tasks stay in their existing stores.
    for who in (anna, ben):
        message = mail(who, "Messprobe Start")
        meeting = event(who, "Messprobe Start")
        parent = project(who, "Messprobe Projekt Start")
        project_task(who, parent, "Messprobe Aufgabe Start")
        with connection() as db:
            db.execute("INSERT INTO project_collections(id,owner_id,title,notes) SELECT gen_random_uuid(),%s,'Messprobe Projekt '||n,'Kranich '||n FROM generate_series(1,1499) n", (who.id,))
            db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata) SELECT gen_random_uuid(),m.owner_id,m.account_id,m.folder,m.validity,n+1,jsonb_build_object('subject','Messprobe Mail '||n,'sender','kranich@example.test') FROM inbox_message_states m CROSS JOIN generate_series(1,1499) n WHERE m.id=%s", (message["id"],))
            db.execute("INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at) SELECT gen_random_uuid(),e.calendar_id,e.creator_id,e.payload||jsonb_build_object('title','Messprobe Termin '||n,'description','Kranich'),e.starts_at,e.ends_at FROM inbox_calendar_events e CROSS JOIN generate_series(1,1499) n WHERE e.id=%s", (meeting["id"],))
            db.execute("INSERT INTO project_items(id,project_id,parent_id,kind,title,notes) SELECT gen_random_uuid(),p.id,p.id,'manual','Messprobe Aufgabe '||n,'Kranich' FROM project_collections p CROSS JOIN generate_series(1,1499) n WHERE p.id=%s", (parent["id"],))
    with connection() as db:
        db.execute("ANALYZE")
    elapsed = []
    for n in range(25):
        start = time.perf_counter()
        result = search(anna, q="Messprobe" if n % 2 else "Kranich")
        elapsed.append((time.perf_counter() - start) * 1000)
        assert len(result["groups"]) == 8
        assert all(len(g["hits"]) == 5 for g in result["groups"] if g["app"] in ("mail", "event", "project", "task"))
    with capsys.disabled():
        print("\nSEARCH_TIMING " + json.dumps(dict(rows=12000, people=2, requests=25,
              first_ms=round(elapsed[0], 2), median_ms=round(median(elapsed), 2),
              p95_ms=round(sorted(elapsed)[23], 2), max_ms=round(max(elapsed), 2))))
    task = running(owner, user)
    elapsed = []
    for _ in range(25):
        start = time.perf_counter()
        found = agent_search(task, "Messprobe Kranich abgleichen")
        elapsed.append((time.perf_counter() - start) * 1000)
        assert len(found) == 20
        assert {row["kind"] for row in found} <= {"project", "project_task", "mail", "event"}
    with capsys.disabled():
        print("\nAGENT_SEARCH_TIMING " + json.dumps(dict(rows=12000, people=2, requests=25,
              first_ms=round(elapsed[0], 2), median_ms=round(median(elapsed), 2),
              p95_ms=round(sorted(elapsed)[23], 2), max_ms=round(max(elapsed), 2))))


def test_task_search_checks_bound_audio_sources_even_in_a_mixed_page(drive_tools, isolated_database):
    import native_worker

    owner, user = account()
    note = ok(owner.post("/api/documents", json=dict(kind="note", title="Quelle", body="Inhalt", ai_allowed=True)))
    device = ok(owner.post("/api/devices", json=dict(name="Audio", capabilities=["media", "tasks"])))
    runs = []
    for context in ([], [note["id"]]):
        audio = native_worker.running_task(user, device=device["id"], kind="speech", state="completed",
                                           tools_enabled=False, title="Sprechprobe", context_ids=Jsonb(context),
                                           request_hash="a" * 64)
        with connection() as db:
            db.execute("""INSERT INTO audio_desktop_tasks(task_id,user_id,device_id,permissions_revision,contract_hash)
                          SELECT t.id,t.actor_id,d.id,d.permissions_revision,lumen_audio_contract(t)
                          FROM tasks t JOIN devices d ON d.id=t.tool_device_id WHERE t.id=%s""", (audio["id"],))
        runs.append(str(audio["id"]))
    searcher = running(owner, user)
    assert ids(agent_search(searcher, "Sprechprobe")) == set(runs)
    with connection() as db:
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (note["id"],))
    assert owner.get("/api/tasks/" + runs[1]).status_code == 403
    assert ids(agent_search(searcher, "Sprechprobe")) == {runs[0]}


def test_agent_search_ends_in_time_among_thousands_of_tasks_it_may_not_all_read(monkeypatch, drive_tools):
    # The gate proves every row of a page once more alone; the time of the page itself is what counts here.
    monkeypatch.delenv("LUMEN_TEST_TASK_PAGE", raising=False)
    owner, user = account()
    who = SimpleNamespace(client=owner, id=str(user["id"]))
    wanted, closed = make(who, "task", "Massenprobe Kranich"), make(who, "task", "Massenprobe Kranich")
    searcher = running(owner, user)
    with connection() as db:
        db.execute("UPDATE tasks SET kind='compose_pdf' WHERE id=%s", (closed["id"],))
        # Every read of tasks weighs the rights of all her projects anew, so many projects make each extra round dear.
        db.execute("INSERT INTO project_collections(id,owner_id,title) SELECT gen_random_uuid(),%s,'Projekt '||n FROM generate_series(1,225) n", (who.id,))
        # Every twelfth one is a PDF job of Compose. No run may read those, and each once cost a round of its own.
        columns = ",".join(row["name"] for row in db.execute("""SELECT quote_ident(attname) AS name FROM pg_attribute
            WHERE attrelid='tasks'::regclass AND attnum>0 AND NOT attisdropped AND attgenerated='' ORDER BY attnum"""))
        db.execute(f"""INSERT INTO tasks({columns}) SELECT {columns} FROM (SELECT (jsonb_populate_record(t,jsonb_build_object(
                           'id',n.id,'conversation_id',n.id,'idempotency_key',n.id,'title','Anderes '||n.n,
                           'kind',CASE WHEN n.n%%12=0 THEN 'compose_pdf' ELSE 'analysis' END,'updated',t.updated-n.n*interval '1 minute'))).*
                       FROM tasks t,(SELECT n,gen_random_uuid() id FROM generate_series(1,4000) n) n WHERE t.id=%s) copies""", (wanted["id"],))
        db.execute("ANALYZE")
    start = time.perf_counter()
    found = agent_search(searcher, "Massenprobe Kranich")
    took = time.perf_counter() - start
    assert isinstance(found, list), f"{took:.1f} s: {found}"
    assert wanted["id"] in ids(found) and closed["id"] not in ids(found)
    assert took < 10, f"{took:.1f} s: a tool call ends after 20 s"

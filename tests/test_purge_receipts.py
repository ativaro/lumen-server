"""Deleting for good also takes the words out of what runs kept of the thing (`rust/src/purge/receipts.rs`)."""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import connection
from photo_fixtures import shared_library
from purge_search import leftovers
from test_auth import account
from test_bookmarks import page, saved
from test_chat import group, ok, texts
from test_chat_lumen import asks, person, turns
from test_run_continuity import folder, keep
from test_taskexec_tools import call, value

WORDS = ("zebraaddress", "zebraname", "zebrasentence")


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def test_no_receipt_and_no_step_keeps_a_bookmark_deleted_for_good():
    owner, user = account()
    task = native_worker.running_task(user, tools_enabled=True)
    made = tool_dispatch.invoke(task, "lumen_bookmarks_save", dict(tiles=[
        dict(url="https://zebraaddress.example", name="zebraname", note="zebrasentence"),
        dict(url="https://stays.example", name="stays")]))
    gone, kept = [tile["id"] for tile in made["tiles"]]
    saved(owner, dict(id=gone, trashed=True))
    tool_dispatch.invoke(task, "lumen_bookmarks_read", dict(trashed=True))
    with connection() as db:
        act = uuid4()
        db.execute(
            """INSERT INTO acts(id,user_id,task_id,kind,area,title,step,undo,asked,state)
               VALUES(%s,%s,%s,'tool','tasks','zebraname',%s,'{}',true,'proposed')""",
            (act, user["id"], task["id"], Jsonb(dict(kind="tool", tool="lumen_bookmarks_save",
                                                     arguments=dict(tiles=[dict(id=gone, note="zebrasentence")])))))
        # Another step of the same run waits too; its notices are not the bookmark's.
        other = uuid4()
        db.execute("""INSERT INTO acts(id,user_id,task_id,kind,area,title,step,undo,asked,state)
                      VALUES(%s,%s,%s,'tool','mail','Other step','{}','{}',true,'proposed')""", (other, user["id"], task["id"]))
        for key, title in ((f"act:{act}", "zebraname"), (f"act:{other}", "Other step"),
                           (f"acts:{task['id']}:decision", "2 waiting"), (f"task-approval:{task['id']}", "Waits")):
            db.execute("""INSERT INTO notifications(user_id,data_owner,task_id,source_key,kind,title,body)
                          VALUES(%s,ROW(%s,NULL),%s,%s,'decision',%s,'body')""", (user["id"], user["id"], task["id"], key, title))
    assert {"assistant_tool_calls.arguments", "assistant_tool_calls.result", "acts.step"} <= leftovers(*WORDS)
    review = owner.post("/api/trash/bookmarks", json=dict(all=True)).json()
    result = owner.post("/api/trash/bookmarks", json=dict(ids=[gone], confirmation=review["confirmation"]))
    assert result.status_code == 200, result.text
    assert leftovers(*WORDS) == set()
    # What lives on keeps its words, and the step that waited cannot be taken any more.
    assert "assistant_tool_calls.result" in leftovers("stays.example")
    assert [tile["id"] for tile in page(owner)["tiles"]] == [kept]
    with connection() as db:
        assert db.execute("SELECT expires<=now() e FROM acts WHERE id=%s", (act,)).fetchone()["e"]
        notices = {row["title"]: row["resolved"] for row in db.execute("SELECT title,resolved FROM notifications WHERE task_id=%s", (task["id"],))}
        assert notices == {"—": True, "Other step": False, "2 waiting": False, "Waits": False}


def note_with_receipts(client, user, title):
    """A note, what a run read of it and a waiting step about it."""
    made = client.post("/api/documents", json=dict(title=title, body=title + " words", ai_allowed=True)).json()
    task = native_worker.running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_notes_read", dict(id=made["id"]))
    return made, task


def binned_and_purged(client, kind, **scope):
    review = client.post("/api/trash/" + kind, json=dict(all=True, **scope)).json()
    result = client.post("/api/trash/" + kind, json=dict(ids=[i["id"] for i in review["items"]],
                                                         confirmation=review["confirmation"], **scope))
    assert result.status_code == 200, result.text


def test_an_id_another_person_chose_touches_nothing_of_hers():
    anna, anna_user = account()
    ben, ben_user = account()
    note, task = note_with_receipts(anna, anna_user, "zebraaddress")
    with connection() as db:
        db.execute("""INSERT INTO notifications(user_id,data_owner,title,body,origin)
                      VALUES(%s,ROW(%s,NULL),'zebraaddress','b',%s)""",
                   (anna_user["id"], anna_user["id"], Jsonb(dict(kind="note", id=note["id"]))))
    # Ben stores a contact of his own under her note's id and deletes it for good.
    made = ben.post("/api/inbox/contacts", json=dict(id=note["id"], name="Ben contact"))
    assert made.status_code == 200, made.text
    trashed = ben.delete(f"/api/inbox/contacts/{note['id']}", params=dict(revision=made.json()["revision"]))
    assert trashed.status_code == 200, trashed.text
    binned_and_purged(ben, "contacts")
    assert {"assistant_tool_calls.result", "notifications.title"} <= leftovers("zebraaddress")


@pytest.mark.parametrize("other_question,confirmation", [
    (False, dict(title="zebraaddress", outcome=dict(expired="no answer arrived"))), (False, {}),
    (True, dict(title="zebraaddress"))])
def test_a_run_goes_on_once_the_clock_closed_the_question_about_a_deleted_thing(other_question, confirmation):
    owner, user = account()
    note, task = note_with_receipts(owner, user, "zebraaddress")
    waiting, about_other = uuid4(), uuid4()
    with connection() as db:
        db.execute("""UPDATE assistant_tool_calls SET state='completed',result=NULL,confirmation=%s,decision_state='pending',
                      decision_generation=1,decision_expires=now()+interval '1 day' WHERE task_id=%s""",
                   (Jsonb(confirmation), task["id"]))
        db.execute("UPDATE tasks SET state='waiting_approval',generation=1,lease_until=NULL WHERE id=%s", (task["id"],))
        db.execute("""INSERT INTO notifications(user_id,data_owner,title,body,origin,source_key)
                      VALUES(%s,ROW(%s,NULL),'May this be read?','the question','{}','task-approval:'||%s::text)""",
                   (user["id"], user["id"], task["id"]))
        if other_question:
            # Only where something came from: the note goes, the question stays.
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,actor_id,data_owner,name,arguments,sources,state,
                                                           decision_state,decision_generation,decision_expires,confirmation)
                          SELECT %s,task_id,actor_id,data_owner,'lumen_inbox_task_create','{"title":"Stays"}',%s,'started',
                                 'pending',1,now()+interval '1 day','{}'
                          FROM assistant_tool_calls WHERE task_id=%s""",
                       (about_other, Jsonb([dict(kind="note", id=note["id"], title="zebraaddress")]), task["id"]))
        db.execute("""INSERT INTO acts(id,user_id,task_id,kind,area,title,step,undo,names,asked,state,expires)
                      VALUES(%s,%s,%s,'tool','tasks','Task from a note',%s,'{}',%s,true,'proposed',now()+interval '1 day')""",
                   (waiting, user["id"], task["id"],
                    Jsonb(dict(tool="lumen_inbox_task_create", arguments=dict(title="Stays", source_id=note["id"]))),
                    Jsonb({note["id"]: "zebraaddress"})))
    assert owner.delete("/api/documents/" + note["id"], params=dict(revision=1)).status_code == 200
    binned_and_purged(owner, "notes")
    assert leftovers("zebraaddress") == set()
    # Before the clock has come by, her yes is refused and nothing runs.
    with connection() as db:
        asked = db.execute("SELECT id FROM assistant_tool_calls WHERE task_id=%s AND id<>%s",
                           (task["id"], about_other)).fetchone()["id"]
    assert owner.post(f"/api/tasks/{task['id']}/approvals/tool/{asked}", json=dict(allow=True)).status_code != 200
    with connection() as db:
        assert db.execute("SELECT state FROM assistant_tool_calls WHERE id=%s", (asked,)).fetchone()["state"] == "completed"
    call = """SELECT decision_state,decision_expires<=now() e,confirmation->>'title' title,
                     confirmation->'outcome'->>'expired' heard
              FROM assistant_tool_calls WHERE task_id=%s AND id<>%s"""
    notice = "SELECT body,resolved FROM notifications WHERE source_key='task-approval:'||%s::text"
    with connection() as db:
        row = db.execute(call, (task["id"], about_other)).fetchone()
        assert (row["decision_state"], row["e"]) == ("pending", True)
        assert row["heard"].startswith("the question was closed") and row["title"] == "Gelöschter Eintrag"
        told = db.execute(notice, (task["id"],)).fetchone()
        # The notice speaks for every question of the run.
        assert told["resolved"] is not other_question and "the question" not in told["body"]
        act = db.execute("SELECT title,expires>now() open FROM acts WHERE id=%s", (waiting,)).fetchone()
        assert (act["title"], act["open"]) == ("Task from a note", True)
    native_worker.step("requests")
    with connection() as db:
        assert db.execute(call, (task["id"], about_other)).fetchone()["decision_state"] == "expired"
        state = db.execute("SELECT state,generation FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert (state["state"], state["generation"]) == (("waiting_approval", 1) if other_question else ("queued", 2))


def test_a_run_that_still_writes_as_its_thing_is_deleted_goes_on_and_hears_it(monkeypatch, tmp_path):
    """The clock comes by while the run that asked is still writing. It leaves the question for the run to wait on, so
    that the next tick closes it and wakes the run."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben = person("Anna"), person("Ben")
    chat = group(anna, ben)
    note = anna.client.post("/api/documents", json=dict(title="zebraaddress", body="words", ai_allowed=True)).json()
    ok(asks(anna, chat, "@Lumen sag allen, dass es um acht losgeht"))
    identity = turns(anna)[-1]["id"]
    prompts = []

    def model(turn, *_):
        prompts.append(turn["prompt"])
        if len(prompts) > 1:
            return "Weiter."
        assert value(call(turn["_native"], "lumen_chat_write", dict(chat=chat, text="Um acht geht es los."), 2))["sent"] is False
        with connection() as db:
            # The question names the note.
            db.execute("UPDATE assistant_tool_calls SET arguments=arguments||jsonb_build_object('document_id',%s::text) "
                       "WHERE task_id=%s", (note["id"], identity))
        assert anna.client.delete("/api/documents/" + note["id"], params=dict(revision=1)).status_code == 200
        binned_and_purged(anna.client, "notes")
        native_worker.step("requests")
        return "Vorbereitet."

    monkeypatch.setattr(native_worker, "respond", model)
    native_worker.execute(identity)
    with connection() as db:
        # Nothing is asked of her any more, so nothing is said to her.
        assert db.execute("SELECT title FROM notifications WHERE source_key='task-approval:'||%s::text",
                          (identity,)).fetchall() == []
    native_worker.step("requests")
    native_worker.step("subtasks")
    with connection() as db:
        asked = db.execute("SELECT decision_state FROM assistant_tool_calls WHERE task_id=%s", (identity,)).fetchone()
    task = turns(anna)[-1]
    assert (task["state"], task["generation"], asked["decision_state"]) == ("queued", 2, "expired")
    keep(folder(tmp_path, anna.account, identity))
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    native_worker.execute(identity, generation=2)
    assert "the question was closed: what it was about has been deleted for good" in prompts[1], prompts
    assert turns(anna)[-1]["state"] == "completed"
    assert "Um acht geht es los." not in texts(ben, chat)


def test_what_a_member_read_of_a_shared_note_goes_with_it():
    owner, _ = account()
    member, who = account()
    project = shared_library(owner, who, role="reader")
    made = owner.post("/api/documents", json=dict(title="zebraaddress", body="zebraname", ai_allowed=True)).json()
    with connection() as db:
        db.execute("UPDATE documents SET data_owner=%s,ai_allowed=true WHERE id=%s", (project, made["id"]))
    task = native_worker.running_task(who, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_notes_read", dict(id=made["id"]))
    assert "assistant_tool_calls.result" in leftovers("zebraaddress")
    assert owner.delete("/api/documents/" + made["id"], params=dict(revision=1)).status_code == 200
    binned_and_purged(owner, "notes")
    assert leftovers("zebraaddress", "zebraname") == set()


def test_what_the_news_listed_of_a_step_goes_with_its_note():
    owner, user = account()
    made = owner.post("/api/documents", json=dict(title="words", body="words", ai_allowed=True)).json()
    with connection() as db:
        db.execute("""INSERT INTO acts(id,user_id,kind,area,title,step,names,asked,state,decided)
                      VALUES(%s,%s,'tool','notes','Changed zebraaddress',%s,%s,false,'done',now())""",
                   (uuid4(), user["id"], Jsonb(dict(tool="lumen_notes_propose_edit", arguments=dict(id=made["id"]))),
                    Jsonb({made["id"]: "zebraaddress"})))
        db.execute("""INSERT INTO acts(id,user_id,kind,area,title,step,names,asked,state,decided)
                      VALUES(%s,%s,'tool','tasks','Lives on',%s,'{}',false,'done',now())""",
                   (uuid4(), user["id"], Jsonb(dict(tool="lumen_inbox_task_create",
                                                    arguments=dict(title="Lives on", source_id=made["id"])))))
    task = native_worker.running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_news_since", dict(area="done"))
    assert "assistant_tool_calls.result" in leftovers("zebraaddress")
    assert owner.delete("/api/documents/" + made["id"], params=dict(revision=1)).status_code == 200
    binned_and_purged(owner, "notes")
    assert leftovers("zebraaddress") == set()
    # A step that only took the note as its source keeps its words in the list.
    assert "assistant_tool_calls.result" in leftovers("Lives on")


def test_what_the_news_listed_of_a_note_goes_with_it():
    owner, user = account()
    made = owner.post("/api/documents", json=dict(title="zebraaddress", body="words", ai_allowed=True)).json()
    task = native_worker.running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_news_since", dict(area="notes"))
    assert "assistant_tool_calls.result" in leftovers("zebraaddress")
    assert owner.delete("/api/documents/" + made["id"], params=dict(revision=1)).status_code == 200
    binned_and_purged(owner, "notes")
    assert leftovers("zebraaddress") == set()

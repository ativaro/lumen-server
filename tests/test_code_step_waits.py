"""A step of an automation that holds a change for her is not over: the automation waits, her answer continues the run of
that step (`wake::allowed`), and the automation goes on with the answer that followed."""
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import json
import pytest
from fastapi import HTTPException

import native_worker
import tool_dispatch
from accounts import no_quiet
from automation_policy_oracle import LEAST, RUN
from code_clock import tick
from code_plans import node, plan
from database import connection
from native_worker import running_task
from test_auth import account
from test_chat_lumen import claimed
from test_code_management import payload
from test_code_runtime_v3 import advance, entry, start
from test_code_triggers_v3 import due, enable
from test_held_changes import decide, ended, held_note, steps, undo
from test_project_checklist import edit, task as project_task
from test_projects import collection
from test_rust_api import auth
from test_rust_mail_change import ARCHIVE, archive_exists, revision, writable
from test_rust_mail_folders import imap_server as imap_server  # noqa: F401
from test_run_continuity import connected, folder, keep
from test_rust_mcp_questions import ORDER, Run
from test_rust_mcp_watch import peer as peer  # noqa: F401
from test_rust_routine_news import filled, reference
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_rust_mail_body import leaf
from test_woken_after_allowed import model, turns

pytestmark = pytest.mark.usefixtures("isolated_database")


def automation(source=None, *actions, client=None, user=None):
    if client is None:
        client, user = account()
        no_quiet(client)
    value = plan(source or {"kind": "text", "text": "Garten"},
                 *(actions or (node("agent", "Lege ein Projekt an."), node("save_note", "Ergebnis"))))
    url, run, _ = start(client, entry(client, value))
    return SimpleNamespace(client=client, id=str(user["id"]), user=user, url=url, run=run["id"])


def run(who):
    return next(row for row in who.client.get(who.url).json() if row["id"] == who.run)


def step(who, index=1):
    return run(who)["value"]["steps"][index]


def ticks(times=4):
    for _ in range(times):
        tick()


def task(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def act_state(card):
    with connection() as db:
        return db.execute("SELECT state FROM acts WHERE id=%s", (card["id"],)).fetchone()["state"]


def results(who):
    with connection() as db:
        return [row["body"] for row in db.execute(
            "SELECT body FROM documents WHERE kind='note' AND title='Ergebnis' AND NOT deleted AND data_owner::text LIKE %s",
            (f"%{who.id}%",))]


def failure(who):
    """Why the step failed, as stored: what she is shown of a run whose source changed holds no steps."""
    with connection() as db:
        row = db.execute("SELECT state,value->'steps'->1->>'error' AS error FROM code_block_runs WHERE id=%s", (who.run,)).fetchone()
    assert row["state"] == "failed", row
    return row["error"]


def held(who, name="lumen_project_create", twice=None, **arguments):
    """The agent step runs until it holds a change and ends its answer."""
    for _ in range(4):
        if step(who)["task_id"]:
            break
        tick()
    own = claimed(step(who)["task_id"])
    assert tool_dispatch.invoke(own, name, arguments or {"title": "Garten"})["done"] is False
    if twice:
        assert tool_dispatch.invoke(own, name, twice)["done"] is False
    ended(own)
    card, *_ = steps(who, own)
    return own, card


def waiting(who):
    now = run(who)
    assert (now["state"], now["cursor"], now["value"]["steps"][1]["state"]) == ("running", 1, "waiting_approval"), now
    assert results(who) == []


def test_it_waits_for_her_and_goes_on_with_the_answer_that_followed_her_yes(rust_server, monkeypatch, tmp_path):
    asked = model(monkeypatch, tmp_path, "Angelegt: Garten.")
    who = automation()
    own, card = held(who)
    ticks()
    waiting(who)
    # The list of her automations says so too.
    item = who.url.rsplit("/", 2)[1]
    assert who.client.get("/api/code-library/" + item).json()["block_state"] == "waiting_approval"
    assert decide(who, card)["state"] == "done"
    ticks()
    _, woken = turns(own)
    ticks()
    assert run(who)["cursor"] == 1 and step(who)["state"] == "running" and results(who) == []
    # Why the model keeps it waiting is said of the turn that works now, not of the one she answered.
    note = {"state": "waiting", "until": "2099-01-01T10:00:00Z", "quote": "Overloaded"}
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}')||%s::jsonb WHERE id=%s",
                   (json.dumps({"provider": note}), woken["id"]))
    assert run(who)["step_task"]["engine_trace"]["provider"] == note
    native_worker.execute(str(woken["id"]))
    [prompt] = asked
    assert "lumen_project_create" in prompt and "result of this step" in prompt, prompt
    ticks()
    now = run(who)
    assert now["state"] == "completed", now
    assert now["value"]["steps"][1]["output"] == "Angelegt: Garten."
    # Once: the next block got the later answer and nothing was told twice.
    assert results(who) == ["Angelegt: Garten."] and len(turns(own)) == 2


def test_her_no_is_an_answer_and_it_goes_on(rust_server, monkeypatch, tmp_path):
    asked = model(monkeypatch, tmp_path, "Gut, nichts angelegt.")
    who = automation()
    own, card = held(who)
    ticks()
    assert decide(who, card, allow=False)["state"] == "declined"
    ticks()
    _, woken = turns(own)
    native_worker.execute(str(woken["id"]))
    assert "declined" in asked[0]
    ticks()
    assert run(who)["state"] == "completed" and results(who) == ["Gut, nichts angelegt."]


def test_running_out_of_time_is_an_answer_and_it_goes_on(rust_server, monkeypatch, tmp_path):
    summary = "Der Garten hat zwei Beete. Das Projekt wurde nicht angelegt."
    asked = model(monkeypatch, tmp_path, summary)
    who = automation(None, node("agent", "Fasse zusammen und lege ein Projekt an."), node("save_note", "Ergebnis"))
    own, card = held(who)
    ticks()
    waiting(who)
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s", (card["id"],))
    ticks(2)
    _, woken = turns(own)
    assert "in time" in woken["prompt"] and "not done" in woken["prompt"], woken["prompt"]
    native_worker.execute(str(woken["id"]))
    assert "Give the whole result" in asked[0] and "Change nothing now" not in asked[0]
    ticks()
    assert run(who)["state"] == "completed" and results(who) == [summary]


def test_it_neither_slips_past_her_answer_nor_past_a_step_being_made(rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Erledigt.")
    who = automation()
    own, card = held(who)
    ticks()
    with connection() as db:
        db.execute("UPDATE acts SET state='executing' WHERE id=%s", (card["id"],))
    ticks()
    assert run(who)["cursor"] == 1 and results(who) == []
    # Settled, but the wake after her answer never ran (the program ended in between): the flow makes it itself, once.
    with connection() as db:
        db.execute("UPDATE acts SET state='done',decided=now() WHERE id=%s", (card["id"],))
    ticks()
    ticks()
    _, woken = turns(own)
    assert run(who)["cursor"] == 1
    native_worker.execute(str(woken["id"]))
    ticks()
    assert run(who)["state"] == "completed" and results(who) == ["Erledigt."] and len(turns(own)) == 2


def test_the_turn_after_her_yes_may_hold_again_and_it_waits_again(rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Alles erledigt.")
    who = automation()
    own, card = held(who)
    decide(who, card)
    ticks()
    _, woken = turns(own)
    again = claimed(woken["id"])
    assert tool_dispatch.invoke(again, "lumen_project_create", {"title": "Beet"})["done"] is False
    ended(again)
    ticks()
    waiting(who)
    second, = steps(who, again)
    decide(who, second)
    ticks()
    third = turns(own)[-1]
    native_worker.execute(str(third["id"]))
    ticks()
    assert run(who)["state"] == "completed" and results(who) == ["Alles erledigt."] and len(turns(own)) == 3


def test_stopping_the_automation_ends_the_waiting_too(rust_server):
    who = automation()
    own, card = held(who)
    ticks()
    now = run(who)
    who.client.post(f"{who.url}/{who.run}", json={"revision": now["revision"], "action": "cancel"}).raise_for_status()
    assert run(who)["state"] == "cancelled" and act_state(card) == "declined"
    assert who.client.post(f"/api/acts/{card['id']}/decision", json={"allow": True}).status_code == 409
    ticks(2)
    assert len(turns(own)) == 1
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE kind='decision' AND NOT resolved").fetchone()["n"] == 0

    # And a turn that goes on after her yes is stopped with it.
    other = automation(client=who.client, user=who.user)
    first, card = held(other)
    decide(other, card)
    ticks()
    _, woken = turns(first)
    now = run(other)
    other.client.post(f"{other.url}/{other.run}", json={"revision": now["revision"], "action": "cancel"}).raise_for_status()
    assert task(woken["id"])["state"] == "cancelled"


@pytest.mark.parametrize("looked", [0, 4], ids=["before the clock looked", "waiting"])
def test_a_pause_keeps_what_waits_for_her_and_it_goes_on_afterwards(looked, rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Angelegt.")
    who = automation()
    own, card = held(who)
    ticks(looked)

    def say(action):
        who.client.post(f"{who.url}/{who.run}", json={"revision": run(who)["revision"], "action": action}).raise_for_status()

    say("pause")
    assert run(who)["state"] == "paused" and act_state(card) == "proposed"
    decide(who, card)
    ticks(2)
    assert len(turns(own)) == 1, "nothing goes on while it is paused"
    say("resume")
    ticks(2)
    _, woken = turns(own)
    native_worker.execute(str(woken["id"]))
    ticks()
    assert run(who)["state"] == "completed" and results(who) == ["Angelegt."]


def test_what_she_takes_back_before_it_goes_on_is_an_answer_too(rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Zurueckgenommen.")
    who = automation()
    own, card = held(who, "lumen_notes_create", title="Angebot", body="bis Freitag")
    ticks()
    assert decide(who, card)["state"] == "done"
    who.client.post(f"/api/acts/{card['id']}/undo", json={}).raise_for_status()
    ticks()
    _, woken = turns(own)
    assert "took it back" in task(woken["id"])["prompt"]
    native_worker.execute(str(woken["id"]))
    ticks()
    assert run(who)["state"] == "completed" and results(who) == ["Zurueckgenommen."]
    assert len(turns(own)) == 2 and act_state(card) == "undone"


def test_a_later_block_writes_into_the_project_the_step_changed(rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Eingetragen.")
    client, user = account()
    no_quiet(client)
    project = collection(client)
    note = node("project_note", {"project_id": project["id"], "revision": project["revision"]})
    who = automation(None, node("agent", "Benenne das Projekt um."), note, client=client, user=user)
    own, card = held(who, "lumen_project_update", project_id=project["id"], revision=project["revision"],
                     title="Haus und Hof")
    ticks()
    assert decide(who, card)["state"] == "done"
    ticks()
    _, woken = turns(own)
    native_worker.execute(str(woken["id"]))
    ticks()
    assert run(who)["state"] == "completed", run(who)


def test_waiting_automations_do_not_count_toward_the_ten_open_ones(rust_server):
    who = automation()
    item = who.url.rsplit("/", 2)[1]
    revision = who.client.get("/api/code-library/" + item).json()["revision"]

    def one_more(number):
        return who.client.post(who.url, json={"revision": revision, "testing": False, "idempotency_key": f"k{number}"})

    for number in range(9):
        assert one_more(number).status_code == 200
    refused = one_more(9)
    assert refused.status_code == 409, refused.text
    with connection() as db:
        db.execute("""UPDATE code_block_runs SET value=jsonb_set(value,'{steps,1,state}','"waiting_approval"'),cursor=1""")
    assert one_more(9).status_code == 200


def test_the_turn_that_goes_on_may_no_more_than_the_step_itself(rust_server, monkeypatch, tmp_path):
    who = automation()
    own, card = held(who)
    ticks()
    decide(who, card)
    ticks()
    _, woken = turns(own)
    # A wake of hers adds new files without asking; this one belongs to an automation, which does not.
    later = claimed(str(woken["id"]))
    assert tool_dispatch.invoke(later, "lumen_drive_create_folder", {"name": "Ablage"})["done"] is False


def test_a_change_of_its_own_source_does_not_end_the_automation(rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Eingetragen.")
    client, user = account()
    no_quiet(client)
    project = collection(client)
    who = automation({"kind": "project", "project_id": project["id"], "revision": project["revision"]},
                     client=client, user=user)
    own, card = held(who, "lumen_project_task_create",
                     twice=dict(project_id=project["id"], title="Zaun streichen"),
                     project_id=project["id"], title="Beet giessen")
    ticks()
    waiting(who)
    first, second = steps(who, own)
    assert decide(who, first)["state"] == "done"
    ticks()
    assert len(turns(own)) == 1 and decide(who, second)["state"] == "done"
    ticks()
    _, woken = turns(own)
    native_worker.execute(str(woken["id"]))
    assert task(woken["id"])["state"] == "completed", (task(woken["id"])["state"], task(woken["id"])["error"], task(woken["id"])["result"])
    ticks()
    now = run(who)
    assert now["state"] == "completed", "|".join(step["error"] for step in now["value"]["steps"])
    assert results(who) == ["Eingetragen."]


def mailbox_of_mail_two(imap_server, monkeypatch, tmp_path):
    owner, user, cfg, _ = filled(imap_server, monkeypatch, tmp_path)
    # The fake mailbox answers the reading of a whole mail too.
    imap_server.update(bodystructure=leaf("text/plain", b"Bitte pruefen."), body_parts={"1": b"Bitte pruefen."})
    writable(imap_server)
    # A moved mail is read where it was moved to.
    for stored in imap_server["mailboxes"]["INBOX"].values():
        stored.update(structure=leaf("text/plain", b"Bitte pruefen."), parts={"1": b"Bitte pruefen."})
    imap_server["read_mail"] = lambda folder: imap_server["mailboxes"].get(folder, {})
    archive_exists(user, cfg)
    no_quiet(owner)
    mail = reference(user, cfg, 2)
    with connection(user["id"]) as db:
        validity = db.execute("SELECT validity FROM inbox_message_states WHERE id=%s", (mail,)).fetchone()["validity"]
    trigger = dict(kind="message", account_id=cfg["id"], mailbox="INBOX", sender="", sample=dict(uid=2, validity=str(validity)))
    return owner, user, mail, dict(kind="message", text="", trigger=trigger)


def change(action, user, mail):
    return dict(message_id=mail, revision=revision(user, mail), action=action,
                **({"folder": ARCHIVE} if action == "move" else {}))


@pytest.mark.parametrize("looked", [0, 4])
@pytest.mark.parametrize("action", ["read", "move"])
def test_a_change_of_the_mail_that_started_it_does_not_end_the_automation(action, looked, imap_server, rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Erledigt.")
    owner, user, mail, source = mailbox_of_mail_two(imap_server, monkeypatch, tmp_path)
    who = automation(source, client=owner, user=user)
    own, card = held(who, "lumen_inbox_change", **change(action, user, mail))
    # She may allow it before the automation has looked again.
    ticks(looked)
    assert decide(who, card)["state"] == "done"
    ticks()
    _, woken = turns(own)
    native_worker.execute(str(woken["id"]))
    assert task(woken["id"])["state"] == "completed", task(woken["id"])["error"]
    ticks()
    now = run(who)
    assert now["state"] == "completed", "|".join(step["error"] for step in now["value"]["steps"])
    assert results(who) == ["Erledigt."]


def test_her_yes_to_something_else_does_not_cover_a_mail_that_moved(imap_server, rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Erledigt.")
    owner, user, mail, source = mailbox_of_mail_two(imap_server, monkeypatch, tmp_path)
    who = automation(source, client=owner, user=user)
    own, card = held(who, "lumen_notes_create", title="Angebot", body="bis Freitag")
    ticks()
    with connection() as db:
        db.execute("UPDATE inbox_message_states SET folder='Archive',revision=revision+1 WHERE id=%s", (mail,))
    decide(who, card)
    ticks()
    assert "geändert" in failure(who) and results(who) == []


def test_the_button_of_a_to_do_goes_on_after_the_step_moved_its_mail(imap_server, rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Verschoben.")
    owner, user, mail, source = mailbox_of_mail_two(imap_server, monkeypatch, tmp_path)
    project = collection(owner)["id"]
    item = project_task(owner, project)
    saved = entry(owner, plan(source, node("agent", "Lege die Mail ab."), node("save_note", "Ergebnis")))
    item = edit(owner, project, item, code_entry_id=saved["id"], code_revision=saved["revision"]).json()
    path = f"/api/project-collections/{project}/tasks/{item['id']}/action"
    started = rust_server.post(path, headers=auth(owner), json={"revision": item["revision"], "request_id": str(uuid4())})
    assert started.status_code == 200, started.text
    flow = started.json()["run"]

    def press():
        nonlocal flow
        response = rust_server.post(path + "/advance", headers=auth(owner), json={"revision": flow["revision"], "action": "next"})
        assert response.status_code == 200, response.text
        flow = response.json()["run"]
        return flow

    press()
    assert press()["value"]["steps"][1]["task_id"], flow
    own = claimed(flow["value"]["steps"][1]["task_id"])
    assert tool_dispatch.invoke(own, "lumen_inbox_change", change("move", user, mail))["done"] is False
    ended(own)
    who = SimpleNamespace(client=owner, id=str(user["id"]))
    card, = steps(who, own)
    assert decide(who, card)["state"] == "done"
    press()
    _, woken = turns(own)
    native_worker.execute(str(woken["id"]))
    assert task(woken["id"])["state"] == "completed", (task(woken["id"])["state"], task(woken["id"])["error"], task(woken["id"])["result"])
    for _ in range(3):
        if press()["state"] != "running":
            break
    with connection() as db:
        stored = db.execute("SELECT value->'steps' AS steps FROM code_block_runs WHERE id=%s", (flow["id"],)).fetchone()
    assert flow["state"] == "completed" and results(who) == ["Verschoben."], [step["error"] for step in stored["steps"]]


def switched_on(client, value):
    """A saved automation with its start switched on, the way she does it: tried once, then enabled."""
    item = entry(client, value)
    url, trial, _ = start(client, item, True)
    for _ in range(20):
        trial = advance(client, url, trial)
        if trial["state"] == "completed":
            break
        current = trial["value"]["steps"][trial["cursor"]]
        if current.get("task_id"):
            native_worker.execute(current["task_id"])
    assert trial["state"] == "completed", trial
    enable(client, item).raise_for_status()
    return item, url


def project_started(monkeypatch, tmp_path):
    """An automation a change of a project starts; she has changed the project, and its run stands at the agent step."""
    asked = model(monkeypatch, tmp_path, "Eingetragen.")
    client, user = account()
    no_quiet(client)
    project = collection(client)
    source = {"kind": "project", "project_id": project["id"], "revision": project["revision"], "trigger": {"kind": "project"}}
    item, url = switched_on(client, plan(source, node("agent", "Pflege das Projekt.")))

    def change_it(notes):
        current = client.get("/api/project-collections/" + project["id"]).json()["project"]
        client.put("/api/project-collections/" + project["id"], json=dict(
            revision=current["revision"], title=current["title"], notes=notes, archived=False)).raise_for_status()

    def live():
        return sorted((row for row in client.get(url).json() if not row["testing"]), key=lambda row: row["created"])

    def look():
        now = datetime.now(timezone.utc)
        due(item, now)
        tick(now)

    change_it("Erster Stand")
    look()
    [first] = live()
    who = SimpleNamespace(client=client, id=str(user["id"]), user=user, url=url, run=first["id"])
    return SimpleNamespace(who=who, project=project, change=change_it, live=live, look=look, asked=asked)


def answered(own):
    ticks()
    woken = turns(own)[-1]
    assert woken["id"] != own["id"]
    native_worker.execute(str(woken["id"]))
    ticks()


def followed_up(at):
    """The change someone else made has started a run of its own."""
    for _ in range(3):
        at.look()
    assert len(at.live()) == 2, (run(at.who), at.who.client.get("/api/code-library/" + at.who.url.rsplit("/", 2)[1] + "/block-trigger").json())


@pytest.mark.parametrize("order", ["theirs first", "hers first"])
def test_a_change_of_the_project_by_someone_else_is_not_taken_for_its_own(order, rust_server, monkeypatch, tmp_path):
    at = project_started(monkeypatch, tmp_path)
    own, card = held(at.who, "lumen_project_task_create", project_id=at.project["id"], title="Beet giessen")
    ticks()
    if order == "theirs first":
        at.change("Von jemand anderem")
        assert decide(at.who, card)["state"] == "done"
    else:
        assert decide(at.who, card)["state"] == "done"
        ticks()
        at.change("Von jemand anderem")
    answered(own)
    assert run(at.who)["state"] == "completed", run(at.who)
    followed_up(at)


def test_her_yes_to_something_else_does_not_swallow_a_change_of_the_project(rust_server, monkeypatch, tmp_path):
    at = project_started(monkeypatch, tmp_path)
    own, card = held(at.who, "lumen_notes_create", title="Angebot", body="bis Freitag")
    ticks()
    at.change("Von jemand anderem")
    assert decide(at.who, card)["state"] == "done"
    ticks()
    # Visible, as after her no: the run does not end as if it had seen the new notes.
    assert "geändert" in failure(at.who)
    at.who.client.post(f"{at.who.url}/{at.who.run}", json={"revision": run(at.who)["revision"], "action": "cancel"}).raise_for_status()
    followed_up(at)


def test_its_own_change_of_the_project_starts_nothing_again(rust_server, monkeypatch, tmp_path):
    at = project_started(monkeypatch, tmp_path)
    own, card = held(at.who, "lumen_project_task_create", project_id=at.project["id"], title="Beet giessen")
    ticks()
    assert decide(at.who, card)["state"] == "done"
    answered(own)
    assert run(at.who)["state"] == "completed", run(at.who)
    for _ in range(3):
        at.look()
    assert len(at.live()) == 1


@pytest.mark.parametrize("order", ["stopped, then allowed", "allowed, then stopped"])
def test_stopping_a_question_of_hers_in_the_step_does_not_lose_her_answer(order, rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Angelegt: Garten.")
    who = automation()
    own, card = held(who)
    ticks()
    # She opens the card's conversation and asks there, then stops that answer.
    later = running_task(who.user, conversation_id=own["conversation_id"], parent_id=own["id"], tools_enabled=True)
    stop = lambda: who.client.post(f"/api/tasks/{later['id']}/cancel").raise_for_status()
    if order == "stopped, then allowed":
        stop()
        assert decide(who, card)["state"] == "done"
    else:
        assert decide(who, card)["state"] == "done"
        ticks()
        stop()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE origin='lumen' AND ended IS NULL")
    ticks()
    woken = turns(own)[-1]
    assert woken["id"] not in (own["id"], later["id"]), run(who)
    native_worker.execute(str(woken["id"]))
    ticks()
    assert run(who)["state"] == "completed" and results(who) == ["Angelegt: Garten."], run(who)


def test_the_conversation_of_a_waiting_step_is_not_deleted_under_it(rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Angelegt.")
    who = automation()
    own, card = held(who)
    ticks()
    path = f"/api/conversations/{own['conversation_id']}"

    def refused():
        response = who.client.delete(path)
        assert response.status_code == 409, response.text

    def say(action):
        who.client.post(f"{who.url}/{who.run}", json={"revision": run(who)["revision"], "action": action}).raise_for_status()

    refused()
    say("pause")
    refused()
    say("resume")
    decide(who, card)
    answered(own)
    assert run(who)["state"] == "completed", run(who)
    who.client.delete(path).raise_for_status()


def test_an_answer_that_cannot_reach_the_step_is_not_replaced_by_the_one_before_it(rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Angelegt.")
    who = automation()
    own, card = held(who)
    ticks()
    # Put away by another road: nothing can go on in this conversation.
    with connection() as db:
        db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (own["id"],))
    assert decide(who, card)["state"] == "done"
    ticks()
    assert run(who)["state"] == "failed" and results(who) == [], run(who)


def saved(who, **changes):
    """Her entry saved as an editor saves it, all it holds with the changes: the entry before and after."""
    path = "/api/code-library/" + who.url.rsplit("/", 2)[1]
    before = who.client.get(path).json()
    body = payload(before, favorite=before["favorite"], archived=before["archived"]) | changes
    answer = who.client.put(path, json=body)
    assert answer.status_code == 200, answer.text
    return before, answer.json()


def saved_again(who):
    """Saved with a changed flow."""
    definition = who.client.get("/api/code-library/" + who.url.rsplit("/", 2)[1]).json()["definition"]
    flow = json.loads(definition["flow"])
    flow["nodes"][-1]["title"] = "Neu gespeichert"
    saved(who, definition={**definition, "flow": json.dumps(flow)})


def test_only_a_change_of_the_flow_ends_what_waits_for_her(rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Angelegt.")
    who = automation()
    own, card = held(who)
    ticks()
    # A star is no new version.
    before, after = saved(who, favorite=True)
    assert after["favorite"] and (after["revision"], after["updated"]) == (before["revision"], before["updated"]), after
    waiting(who)
    # A name, a description and a project are one, of the same flow; so is that flow written anew.
    before, after = saved(who, title="Anders", description="Neu", project_id=collection(who.client)["id"])
    assert after["revision"] == before["revision"] + 1 and run(who)["entry_revision"] == after["revision"]
    flow = json.dumps(json.loads(after["definition"]["flow"]), indent=1)
    assert flow != after["definition"]["flow"]
    before, after = saved(who, definition={**after["definition"], "flow": flow})
    assert run(who)["entry_revision"] == after["revision"]
    waiting(who)
    assert act_state(card) == "proposed"
    decide(who, card)
    ticks()
    _, woken = turns(own)
    native_worker.execute(str(woken["id"]))
    ticks()
    assert run(who)["state"] == "completed" and results(who) == ["Angelegt."], run(who)


@pytest.mark.parametrize("freed", ["raised", "a day passed", "paused", "stopped"])
def test_a_budget_that_holds_the_step_after_her_yes_says_until_when(freed, rust_server, monkeypatch, tmp_path):
    model(monkeypatch, tmp_path, "Angelegt.")
    who = automation()
    own, card = held(who)
    ticks()
    # A routine of hers ran today and used what the budget allows.
    routine = who.client.post("/api/routines", json={"name": "Täglich", "kind": "assistant", "prompt": "Fasse zusammen"}).json()
    spent = running_task(who.user, routine_id=routine["id"], routine_revision=routine["revision"], state="completed")["id"]
    who.client.put("/api/automation-budget", json={"revision": 0, "limit": LEAST}).raise_for_status()
    assert decide(who, card)["state"] == "done"
    ticks()
    resumes = who.client.get("/api/automation-budget").json()["resumes_at"]
    now = run(who)
    assert (now["state"], now["value"]["steps"][1]["state"], now["value"].get("model_wait_until")) == ("running", "running", resumes), now
    assert len(turns(own)) == 1
    if freed == "paused":
        # A run she paused waits for no budget.
        who.client.post(f"{who.url}/{who.run}", json={"revision": now["revision"], "action": "pause"}).raise_for_status()
        assert run(who)["state"] == "paused" and "model_wait_until" not in run(who)["value"], run(who)
        return
    if freed == "stopped":
        who.client.post(f"/api/tasks/{own['id']}/cancel").raise_for_status()
        ticks()
        assert run(who)["state"] == "failed" and "model_wait_until" not in run(who)["value"], run(who)
        return
    if freed == "raised":
        who.client.put("/api/automation-budget", json={"revision": 1, "limit": 96 * RUN}).raise_for_status()
    else:
        with connection() as db:
            db.execute("UPDATE tasks SET created=now()-interval '25 hours' WHERE id=%s", (spent,))
            db.execute("UPDATE routines SET next_run=now() WHERE origin='lumen' AND ended IS NULL")
    ticks()
    _, woken = turns(own)
    assert woken["state"] == "queued" and "model_wait_until" not in run(who)["value"], "it works now, nothing holds it"
    native_worker.execute(str(woken["id"]))
    ticks()
    assert run(who)["state"] == "completed" and results(who) == ["Angelegt."], run(who)


@pytest.mark.parametrize("looked", [0, 4])
def test_saving_the_automation_ends_what_waits_for_her(looked, rust_server):
    who = automation()
    own, card = held(who)
    ticks(looked)
    saved_again(who)
    assert run(who)["state"] == "cancelled" and act_state(card) == "declined", (run(who)["state"], act_state(card))
    assert who.client.post(f"/api/acts/{card['id']}/decision", json={"allow": True}).status_code == 409


def test_saving_the_automation_still_pauses_at_an_approval_block(rust_server):
    who = automation(None, node("approval"), node("save_note", "Ergebnis"))
    ticks()
    assert run(who)["state"] == "waiting_approval", run(who)
    saved_again(who)
    assert run(who)["state"] == "paused", run(who)


def test_a_change_at_a_service_holds_the_step_like_any_other_card(peer, rust_server, monkeypatch, tmp_path):
    """Nobody watches a step of an automation: its change at a connected service waits on a card, the automation with it."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    no_quiet(client)
    connected(monkeypatch, peer, rust_server, client)
    who = automation(client=client, user=user)
    for _ in range(4):
        if step(who)["task_id"]:
            break
        tick()
    identity = step(who)["task_id"]
    keep(folder(tmp_path, user, identity))
    service = Run.__new__(Run)
    service.owner, service.peer, service.monkeypatch, service.identity = client, peer, monkeypatch, identity
    assert "Karte" in service.turn()["sent"].text
    ticks()
    waiting(who)
    [card] = service.cards("")
    assert service.reply(card, True).status_code == 200 and not peer.get("writes")
    ticks()
    assert run(who)["state"] == "running" and results(who) == []
    service.turn(service.stored()["generation"])
    ticks()
    assert run(who)["state"] == "completed", run(who)
    assert peer["writes"] == [ORDER] and results(who) == ["Ich habe gefragt."]


@pytest.mark.parametrize("state", ["paused", "failed", "cancelled"])
@pytest.mark.parametrize("expire", [False, True])
def test_only_the_automation_may_continue_its_card(rust_server, state, expire):
    from test_woken_after_allowed import lapse, wakes

    who = automation()
    own, card = held(who)
    ticks()
    waiting(who)
    if state == "paused":
        who.client.post(f"{who.url}/{who.run}", json=dict(revision=run(who)["revision"], action="pause")).raise_for_status()
    else:
        # Even a card still open when its automation ended must not become a personal run.
        with connection() as db:
            db.execute("UPDATE code_block_runs SET state=%s WHERE id=%s", (state, who.run))
    if expire:
        lapse(own)
    else:
        decide(who, card)
    native_worker.routine_tick()
    assert len(turns(own)) == 1 and not wakes(own)
    if state == "paused":
        who.client.post(f"{who.url}/{who.run}", json=dict(revision=run(who)["revision"], action="resume")).raise_for_status()
        ticks(2)
        _, answer = turns(own)
        assert "Finish now" not in answer["prompt"]
        assert ("not allowed in time" if expire else "saved automation") in answer["prompt"]


def test_another_expired_card_still_returns_the_complete_automation_result(rust_server, monkeypatch, tmp_path):
    from test_woken_after_allowed import lapse

    summary = "Der Garten hat zwei Beete. Das Projekt wurde nicht angelegt."
    asked = model(monkeypatch, tmp_path, summary)
    who = automation(None, node("agent", "Fasse zusammen und lege ein Projekt an."), node("save_note", "Ergebnis"))
    first, _ = held(who)
    lapse(first)
    ticks(2)
    _, next_turn = turns(first)
    again = claimed(next_turn["id"])
    assert tool_dispatch.invoke(again, "lumen_notes_create", dict(title="Beete", body="x"))["done"] is False
    ended(again)
    lapse(again)
    ticks(2)
    _, _, last = turns(first)
    native_worker.execute(str(last["id"]))
    assert "Give the whole result" in asked[0] and "not allowed in time" in asked[0]
    ticks()
    assert run(who)["state"] == "completed" and results(who) == [summary]


def test_her_own_card_in_the_step_conversation_continues_only_her_question(rust_server, monkeypatch, tmp_path):
    asked = model(monkeypatch, tmp_path, "Eigene Antwort.")
    who = automation()
    own, card = held(who)
    ticks()
    waiting(who)
    later = running_task(who.user, conversation_id=own["conversation_id"], parent_id=own["id"],
                         tools_enabled=True, watched=False, asked=True)
    assert tool_dispatch.invoke(later, "lumen_notes_create", dict(title="Privat", body="x"))["done"] is False
    ended(later)
    personal, = steps(who, later)
    assert decide(who, personal)["state"] == "done"
    _, _, reply = turns(own)
    assert reply["parent_id"] == later["id"] and "Finish now" in reply["prompt"]
    native_worker.execute(str(reply["id"]))
    assert "whole result" not in asked[0]
    ticks()
    waiting(who)
    model(monkeypatch, tmp_path, "Ergebnis der Automation.")
    assert decide(who, card)["state"] == "done"
    ticks()
    result = turns(own)[-1]
    assert "Give the whole result" in result["prompt"]
    native_worker.execute(str(result["id"]))
    ticks()
    assert results(who) == ["Ergebnis der Automation."]


def test_a_later_turn_cannot_withdraw_what_the_automation_waits_for(rust_server):
    who = automation()
    own, card = held(who)
    ticks()

    def later(run):
        return running_task(who.user, tools_enabled=True, conversation_id=own["conversation_id"], parent_id=run["id"])

    # She asks for it differently, in the conversation of the step.
    follow = later(own)
    with pytest.raises(HTTPException) as refusal:
        undo(follow, card["id"])
    assert refusal.value.status_code == 409 and "Automation" in refusal.value.detail, refusal.value.detail
    assert act_state(card) == "proposed"
    ticks()
    waiting(who)
    # A card of her own question there is not one the automation waits for.
    tool_dispatch.invoke(follow, "lumen_files_search", {})
    mine = held_note(follow, "Eigenes")
    ended(follow)
    assert undo(later(follow), mine)["state"] == "declined" and act_state(card) == "proposed"

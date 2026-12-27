"""Routine runs of the native task body: an ordinary turn on the one run path.

A routine is a text and a start. Its run has the person's rights like any run and no spectator
(`tasks.watched`); the answer of the turn is the result of the run. Whether the person is told is
the model's decision, with the tool every run has (`lumen_notification_send`); the server keeps no
list of what was found and compares no answers. What an earlier run answered is read with
`lumen_routine_history`.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

import native_worker
from database import connection
from test_auth import account
from test_devices_routines import tick
from test_projects import collection, create
from test_taskexec_tools import call, value
from accounts import no_quiet, quiet_time


def due(client, body):
    no_quiet(client)
    created = client.post("/api/routines", json=dict(**body))
    assert created.status_code == 200, created.text
    routine = created.json()
    client.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": routine["revision"]}).raise_for_status()
    return routine["id"]


def run(routine, later=0):
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()+make_interval(mins => %s) WHERE id=%s", (later - 1, routine))
    tick(datetime.now(timezone.utc) + timedelta(minutes=later))
    with connection() as db:
        task = db.execute("SELECT id,generation FROM tasks WHERE routine_id=%s AND state='queued'", (routine,)).fetchone()
    assert task, "The clock did not queue a run"
    assert native_worker.step(f"execute:{task['id']}:{task['generation']}") == {"ran": "native"}
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (task["id"],)).fetchone()


def notices(user):
    with connection() as db:
        return db.execute("SELECT title,body,kind,proactive,task_id FROM notifications WHERE user_id=%s ORDER BY id",
                          (user["id"],)).fetchall()


def tell(native, title="Vertrag kündigen"):
    """What a model does to tell the person something: the tool every run has."""
    return value(call(native, "lumen_notification_send", dict(kind="result", title=title, body="Bis Monatsende"), 7))


def test_a_routine_run_is_an_ordinary_turn_and_its_answer_is_its_result(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = []

    def respond(task, context, check, *_):
        check()
        seen.append(dict(prompt=task["prompt"], system=task["_system"], schema=task.get("_structured_schema"), tools="_native" in task))
        return "Nichts Neues."

    monkeypatch.setattr(native_worker, "respond", respond)
    routine = due(client, dict(name="Review", kind="assistant", prompt="Prüfe die Fristen."))
    done = run(routine)
    # The text of the routine and the tools of her rights; no format of findings, no text of a kind of run.
    ((one,),) = [seen]
    assert one["prompt"].startswith("Prüfe die Fristen.") and one["tools"] and one["schema"] is None
    assert "proactive check" not in one["system"] and "findings" not in one["system"].lower()
    # The answer is the result. The server tells the person nothing, keeps nothing about it and compares nothing.
    assert done["state"] == "completed" and done["result"] == "Nichts Neues." and not done["dismissed"] and not done["watched"]
    assert notices(user) == []


@pytest.mark.parametrize("push", [None, False, True], ids=["no choice", "switch off", "switch on"])
@pytest.mark.parametrize("quiet", [False, True], ids=["by day", "in the quiet time"])
def test_a_routine_run_tells_the_person_itself_and_her_setting_and_quiet_time_hold(monkeypatch, isolated_database, rust_server, quiet, push):
    client, user = account()

    ways = []

    def script(task, context, check, progress):
        told = tell(task["_native"])
        assert told["title"] == "Vertrag kündigen"
        ways.append((told["delivery_mode"], told["push_mode"], told["push_pending"]))
        return "Gemeldet: Vertrag kündigen."

    monkeypatch.setattr(native_worker, "run", script)
    routine = due(client, dict(name="Review", kind="assistant", prompt="Prüfe die Fristen."))
    if quiet:
        hour = datetime.now(timezone.utc).hour
        quiet_time(user, hour, (hour + 2) % 24, "UTC")
    if push is not None:
        # Her choice as she makes it: the switch "also to the phone" for what Lumen tells her unasked.
        client.put("/api/notifications/preferences", json=dict(revision=client.get("/api/notifications/preferences").json()["revision"], proactive_push=push)).raise_for_status()
    done = run(routine)
    assert done["state"] == "completed"
    (notice,) = notices(user)
    assert notice["task_id"] == done["id"] and notice["proactive"] is True and notice["title"] == "Vertrag kündigen"
    with connection() as db:
        stored = db.execute("SELECT visible_after>now() AS later,push_pending,push_mode,push_after,visible_after FROM notifications WHERE user_id=%s", (user["id"],)).fetchone()
    assert stored["later"] is quiet
    # The delivery the sender acts on: a push only when the switch is on, and then not before her quiet time ends.
    assert stored["push_pending"] is bool(push)
    # The tool says what the stored notice says, and both say what happens: the switch is no rule of her own for the kind, but it is the one that holds.
    way = "immediate" if push else "inbox"
    assert stored["push_mode"] == way and ways == [(way, way, bool(push))]
    if push:
        assert stored["push_after"] >= stored["visible_after"]
        assert (stored["push_after"] > datetime.now(timezone.utc)) is quiet


def test_a_recurring_run_sees_what_the_run_before_answered_and_the_model_decides_not_to_repeat_it(monkeypatch, isolated_database, rust_server):
    client, user = account()
    history = []

    def script(task, context, check, progress):
        native = task["_native"]
        # The rules every run nobody watches is given say it once, for all of them: no text of a kind of run.
        assert "lumen_routine_history" in context and "do not tell the person again" in context
        earlier = value(call(native, "lumen_routine_history", {}, 5))["runs"]
        history.append([(row["state"], row["result"]) for row in earlier])
        if any("Vertrag kündigen" in row["result"] for row in earlier):
            return "Nichts Neues: Vertrag kündigen ist schon gemeldet."
        tell(native)
        return "Gemeldet: Vertrag kündigen."

    monkeypatch.setattr(native_worker, "run", script)
    routine = due(client, dict(name="Review", kind="assistant", prompt="Prüfe die Fristen."))
    first = run(routine)
    second = run(routine, later=20)
    third = run(routine, later=40)
    # The first run sees only itself, still without an answer; each later one the answers before it, newest first.
    assert history[0] == [("running", "")]
    assert history[1] == [("running", ""), ("completed", "Gemeldet: Vertrag kündigen.")]
    assert history[2][1:] == [("completed", second["result"]), ("completed", first["result"])]
    assert [row["state"] for row in (first, second, third)] == ["completed"] * 3
    assert second["result"].startswith("Nichts Neues") and not second["dismissed"]
    # One notice, from the run that had something to say; the other two said nothing and sent nothing.
    (notice,) = notices(user)
    assert notice["task_id"] == first["id"]


def test_a_repeating_job_about_a_project_is_a_routine_with_a_text_that_tells_only_on_change(monkeypatch, isolated_database, rust_server):
    """What a project entry once did on its own timer is a routine: a text, a start, the tools of her rights."""
    client, user = account()
    space = collection(client)["id"]
    initiative = create(client, space, space, "Umbau")
    create(client, space, initiative["id"], "Angebote vergleichen", "manual")

    def script(task, context, check, progress):
        native = task["_native"]
        found = value(call(native, "lumen_project_tasks", {"project_id": space}, 4))["items"]
        now = "Offen: " + ", ".join(sorted(row["title"] for row in found if not row["done"]))
        earlier = [row["result"] for row in value(call(native, "lumen_routine_history", {}, 5))["runs"] if row["state"] == "completed"]
        if not earlier or earlier[0] != now:
            tell(native, now)
        return now

    monkeypatch.setattr(native_worker, "run", script)
    routine = due(client, dict(name="Umbau", kind="assistant", prompt="Lies das Projekt Umbau und melde dich nur bei Änderungen."))
    first = run(routine)
    second = run(routine, later=20)
    create(client, space, initiative["id"], "Material bestellen", "manual")
    third = run(routine, later=40)
    assert [row["state"] for row in (first, second, third)] == ["completed"] * 3
    assert [(row["title"], row["task_id"]) for row in notices(user)] == [
        ("Offen: Angebote vergleichen", first["id"]),
        ("Offen: Angebote vergleichen, Material bestellen", third["id"]),
    ]


def test_every_run_with_tools_is_told_the_moment_in_the_persons_zone_the_same_way(monkeypatch, isolated_database, rust_server):
    """The clock reaches a conversation and a run nobody watches by one line, no text of a kind of run."""
    import re
    from test_taskexec import submit

    client, user = account()
    quiet_time(user, 0, 0, "Europe/Berlin")
    contexts = {}

    def respond(task, context, check, *_):
        check()
        contexts[str(task["id"])] = context
        return "Antwort."

    monkeypatch.setattr(native_worker, "respond", respond)
    chat = submit(client, tools=True)
    assert native_worker.step(f"execute:{chat}:1") == {"ran": "native"}
    done = run(due(client, dict(name="Review", kind="assistant", prompt="Prüfe die Fristen.")))
    line = r"Now: (Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) \d{4}-\d{2}-\d{2} \d{2}:\d{2} \+0[12]:00 \(Europe/Berlin\)\."
    found = [re.findall(line, contexts[str(task)]) for task in (chat, done["id"])]
    assert all(len(one) == 1 for one in found), contexts
    # The same line in both: the run nobody watches has the rules of the steps in addition, not another clock.
    assert "Steps in a run nobody watches" in contexts[str(done["id"])] and "Steps in a run nobody watches" not in contexts[chat]


def test_an_old_notice_of_a_routine_still_opens_its_run(isolated_database, rust_server):
    """Notices of the former finding format (key `routine:<id>`, a run's task, no origin) stay readable and open that run."""
    client, user = account()
    routine = due(client, dict(name="Review", kind="assistant", prompt="Prüfe die Fristen."))
    old = native_worker.running_task(user)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL,routine_id=%s,result='Ein offener Punkt.' WHERE id=%s", (routine, old["id"]))
        identity = db.execute("INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,task_id,proactive) "
                              "VALUES(%s,%s,'Vertrag kündigen','Vertrag kündigen\nBis Monatsende','suggestion',%s,%s,true) RETURNING id",
                              (user["id"], user["data_owner"], "routine:" + routine, old["id"])).fetchone()["id"]
    shown = client.get(f"/api/notifications/{identity}")
    assert shown.status_code == 200, shown.text
    assert shown.json()["task_id"] == str(old["id"]) and shown.json()["title"] == "Vertrag kündigen"
    opened = client.get("/api/tasks/" + str(old["id"]))
    assert opened.status_code == 200 and opened.json()["result"] == "Ein offener Punkt."


def test_an_audio_studio_script_is_an_ordinary_run_with_the_order_of_its_button(monkeypatch, isolated_database, rust_server):
    from uuid import uuid4

    seen = []

    def respond(task, context, check, progress):
        check()
        seen.append((task["prompt"], "_native" in task))
        return "Synthetic radio script"

    monkeypatch.setattr(native_worker, "respond", respond)
    client, user = account()
    queued = client.post("/api/media/script", json=dict(mode="radio", text="Selected words", minutes=7,
                                                        idempotency_key=str(uuid4())))
    assert queued.status_code == 200, queued.text
    identity = queued.json()["id"]
    assert native_worker.step(f"execute:{identity}:1") == {"ran": "native"}
    with connection() as db:
        task = db.execute("SELECT state,result,kind,tools_enabled,engine_trace FROM tasks WHERE id=%s", (identity,)).fetchone()
    assert (task["state"], task["result"], task["kind"], task["tools_enabled"]) == ("completed", "Synthetic radio script", "assistant", True)
    # Of its text nothing is the person's own word here (she added no instruction), and the handed-in text is content.
    assert {key: task["engine_trace"][key] for key in ("audio", "words", "foreign")} == dict(audio="radio", words="", foreign=True)
    ((prompt, tools),) = seen
    assert "Selected words" in prompt and "ungefähr 7 Minuten" in prompt and tools
    # It is a conversation of hers and a job of the Audio Studio at once.
    assert [row["id"] for row in client.get("/api/conversations").json()["items"]] == [identity]
    assert [row["id"] for row in client.get("/api/media/tasks").json()] == [identity]
    # A repeat runs the same text and stays a job of the Audio Studio.
    again = client.post(f"/api/tasks/{identity}/rerun",
                        json=dict(revision=client.get("/api/tasks/" + identity).json()["revision"], request_id=str(uuid4())))
    assert again.status_code == 200, again.text
    assert again.json()["engine_trace"]["audio"] == "radio" and again.json()["engine_trace"]["foreign"] is True

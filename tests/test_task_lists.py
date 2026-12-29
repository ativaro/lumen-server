"""The standard lists of tasks and conversations leave out a run that Lumen began on its own when nothing came of it.

One read condition (`task_read::listed!`) for every list, whatever kind of run it is: Lumen began it on its own
(`tasks.asked` is false: a clock, an event, a wake, a routine), it is finished, it did not reach the person (no notice
of its own) and nothing waits on her. What the person began herself, or a program in her name, is always listed,
whether she watched it or not. `dismissed` is not used for it: that is the person's own removal of a conversation. A
list that can show everything still does.
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from accounts import no_quiet
from code_fixtures import case as case, credential
from database import connection
from gateway_app import app
from native_worker import routine_tick as tick
from rust_tool_fixture import invoke, running
from test_auth import account
from test_mcp_native_tasks import client as mcp, pair, rpc
from test_rust_api import auth, rust_server as rust_server
from test_taskexec_routine import due

EVERYWHERE = {"tasks", "all", "conversations", "model"}
ONLY_ALL = {"all"}


def stored(user, name, ago, state="completed", **columns):
    """A finished task of the account. A column that is not named keeps its default (`asked` is true)."""
    identity = uuid4()
    values = dict(id=identity, conversation_id=identity, data_owner=user["data_owner"], actor_id=user["id"], prompt=name,
                  title=name, idempotency_key=str(identity), request_hash="test", state=state, result="Antwort") | columns
    with connection() as db:
        db.execute("INSERT INTO tasks(" + ",".join(values) + ",created) VALUES(" + ",".join(["%s"] * len(values))
                   + ",now()-%s::interval)", [*values.values(), ago])
    return str(identity)


def shown(client, rust_server, this, ids):
    """For every name in `ids`: the lists it shows in. `tasks` and `conversations` are the standard lists of the
    application, `all` is the task list that shows everything and `model` the list of the model's own tool."""
    def listed(path):
        response = rust_server.get(path, headers=auth(client))
        assert response.status_code == 200, response.text
        return {row["id"] for row in response.json()}

    pages, path = set(), "/api/conversations"
    while path:
        page = rust_server.get(path, headers=auth(client)).json()
        pages |= {row["id"] for row in page["items"]}
        path = page["next"] and "/api/conversations?before=" + page["next"]
    found = {"tasks": listed("/api/tasks?limit=100"), "all": listed("/api/tasks?limit=100&include_dismissed=true"),
             "conversations": pages, "model": {row["id"] for row in invoke(this, "lumen_tasks_list", {})}}
    return {name: {key for key, seen in found.items() if identity in seen} for name, identity in ids.items()}


def finish(identity):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Nichts Neues',lease_until=NULL WHERE id=%s", (identity,))


def routine_run(client):
    """A routine and its run, started by its clock and finished without a word."""
    routine = due(client, dict(name="Prüfung", kind="assistant", prompt="Prüfe."))
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine,))
    assert tick(datetime.now(timezone.utc)) == 1
    with connection() as db:
        run = db.execute("SELECT id,asked,watched FROM tasks WHERE routine_id=%s", (routine,)).fetchone()
    assert (run["asked"], run["watched"]) == (False, False)
    finish(run["id"])
    return routine, str(run["id"])


def test_a_run_lumen_began_on_its_own_and_nothing_came_of_is_left_out_of_the_standard_lists(rust_server):
    client, user = account()
    this = running(client, user)
    ids = {
        # (f) An old row, written before the column existed: it keeps the default (the person asked) and stays listed.
        "old": stored(user, "old", "3 days"),
        "chat": stored(user, "chat", "2 days", watched=True),
        # A program's conversation, started in her name, was never watched: still hers.
        "program": stored(user, "program", "1 day", watched=False),
        "silent": stored(user, "silent", "3 hours", asked=False),
        # It reached her (a notice of its own) ...
        "told": stored(user, "told", "5 hours", asked=False),
        # ... or something waits on her.
        "waits": stored(user, "waits", "4 hours", asked=False),
        # Not finished well: the person should see that it failed.
        "failed": stored(user, "failed", "2 hours", state="failed", asked=False),
    }
    with connection() as db:
        db.execute("INSERT INTO notifications(user_id,data_owner,title,task_id) VALUES(%s,%s,'Gemeldet',%s)", (user["id"], user["data_owner"], ids["told"]))
        db.execute("""INSERT INTO acts(id,user_id,task_id,kind,area,title,step,asked,state) VALUES(gen_random_uuid(),%s,%s,'note','notes','Notiz','{}'::jsonb,true,'proposed')""",
                   (user["id"], ids["waits"]))
    lists = shown(client, rust_server, this, ids)
    assert {name for name, where in lists.items() if where == EVERYWHERE} == set(ids) - {"silent"}
    # What can show everything, shows everything; the run is whole, readable by its id, and `dismissed` is not set.
    assert lists["silent"] == ONLY_ALL
    one = rust_server.get("/api/tasks/" + ids["silent"], headers=auth(client))
    assert one.status_code == 200 and one.json()["dismissed"] is False and one.json()["asked"] is False


def test_what_the_person_began_herself_is_listed_however_she_began_it_and_whether_she_watched(isolated_database, rust_server):
    client, user = account()
    this = running(client, user)
    ids = {}
    # In the browser (watched).
    made = client.post("/api/tasks", json=dict(prompt="Im Browser", idempotency_key=str(uuid4()))).json()
    ids["browser"] = made["id"]
    # (a) Over the bridge of her desktop application without her key: nobody watches, and it is hers.
    paired = client.post("/api/devices", json={"name": "Synthetic desktop"}).json()
    bridge = TestClient(app, headers={"Authorization": "Bearer " + paired["token"]})
    ids["bridge"] = bridge.post("/bridge/tasks", json=dict(prompt="Ohne Schlüssel", idempotency_key=str(uuid4()))).json()["id"]
    # (b) A program of hers (MCP, the command line) over the device token.
    program = client.post("/api/devices", json={"name": "MCP", "capabilities": ["tasks", "desktop", "artifacts"]}).json()
    with mcp(program) as native:
        ids["program"] = rpc(native, "lumen_server_submit", dict(prompt="Vom Programm", idempotency_key=str(uuid4())))["id"]
    for identity in ids.values():
        finish(identity)
    with connection() as db:
        rows = {name: db.execute("SELECT asked,watched FROM tasks WHERE id=%s", (identity,)).fetchone() for name, identity in ids.items()}
    assert rows["browser"] == dict(asked=True, watched=True)
    assert rows["bridge"] == dict(asked=True, watched=False) and rows["program"] == dict(asked=True, watched=False)
    assert {name: where for name, where in shown(client, rust_server, this, ids).items()} == {name: EVERYWHERE for name in ids}


def test_a_routine_run_and_a_woken_run_that_ended_quietly_are_left_out_but_not_gone(case, rust_server):
    client, user = case[:2]
    this = running(client, user)
    ids = {}
    # (c) A routine's run, finished without a word.
    routine, ids["routine"] = routine_run(client)
    # A routine's run that the person pressed „Jetzt ausführen“ for on her phone is Lumen's own start as well.
    phone, _, _ = credential(case, "mobile", ["code", "tasks"])
    manual = rust_server.post(f"/api/routines/{routine}/runs", headers=auth(phone),
                              json=dict(revision=client.get("/api/routines").json()[0]["revision"], idempotency_key=str(uuid4())))
    assert manual.status_code == 200, manual.text
    ids["manual"] = manual.json()["id"]
    finish(ids["manual"])
    # A woken run: a new turn in the conversation in which Lumen set the wake.
    no_quiet(client)
    turn = running(client, user)
    made = invoke(turn, "lumen_wake", {"action": "set", "titel": "Pakete prüfen", "auftrag": "Prüfe, ob die Pakete angekommen sind.", "at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()})
    finish(turn["id"])
    assert tick(datetime.now(timezone.utc) + timedelta(minutes=11)) == 1
    with connection() as db:
        woken = db.execute("SELECT id,asked,watched FROM tasks WHERE routine_id=%s", (made["id"],)).fetchone()
    assert (woken["asked"], woken["watched"]) == (False, False)
    ids["woken"] = str(woken["id"])
    finish(woken["id"])
    lists = shown(client, rust_server, this, ids)
    assert lists == {name: ONLY_ALL for name in ids}
    # The routine's page still shows its runs with their answers.
    history = rust_server.get(f"/api/routines/{routine}/history", headers=auth(client))
    assert history.status_code == 200 and {run["id"] for run in history.json()} == {ids["routine"], ids["manual"]}
    # (d) The run told her: it is listed. (e) A step waits on her: it is listed.
    _, told = routine_run(client)
    _, waits = routine_run(client)
    with connection() as db:
        db.execute("INSERT INTO notifications(user_id,data_owner,title,task_id) VALUES(%s,%s,'Gemeldet',%s)", (user["id"], user["data_owner"], told))
        db.execute("""INSERT INTO acts(id,user_id,task_id,kind,area,title,step,asked,state) VALUES(gen_random_uuid(),%s,%s,'note','notes','Notiz','{}'::jsonb,true,'proposed')""",
                   (user["id"], waits))
    assert shown(client, rust_server, this, dict(told=told, waits=waits)) == dict(told=EVERYWHERE, waits=EVERYWHERE)


def test_a_subtask_is_a_step_of_its_run_and_listed_only_where_it_needs_the_person(rust_server):
    """A subtask (`tasks.delegated_by`) is shown in the run that handed it work. It is not a list entry of its own once it
    ended, unless it reached her (a notice of its own); one that is still open or waits on her is listed."""
    client, user = account()
    this = running(client, user)
    main = stored(user, "main", "1 day", state="waiting_approval")
    part = lambda name, ago, **columns: stored(user, name, ago, delegated_by=main, delegated_generation=1, asked=False, **columns)  # noqa: E731
    ids = {
        "main": main,
        "done": part("done", "5 hours"),
        "stopped": part("stopped", "4 hours", state="cancelled"),
        "failed": part("failed", "3 hours", state="failed"),
        "told": part("told", "2 hours", state="failed"),
        "interrupted": part("interrupted", "2 hours", state="interrupted"),
        "open": part("open", "1 hour", state="running"),
        "waits": part("waits", "1 hour", state="waiting_approval"),
    }
    with connection() as db:
        db.execute("INSERT INTO notifications(user_id,data_owner,title,task_id) VALUES(%s,%s,'Gemeldet',%s)", (user["id"], user["data_owner"], ids["told"]))
    lists = shown(client, rust_server, this, ids)
    assert {name for name, where in lists.items() if where == EVERYWHERE} == {"main", "told", "open", "waits"}
    assert all(lists[name] == ONLY_ALL for name in ("done", "stopped", "failed", "interrupted"))
    # The run carries its subtasks as steps: title, state and id, in the order they were handed over.
    row = rust_server.get("/api/tasks/" + main, headers=auth(client)).json()
    assert [(item["id"], item["state"]) for item in row["parts"]] == [(ids[name], state) for name, state in (
        ("done", "completed"), ("stopped", "cancelled"), ("failed", "failed"), ("told", "failed"), ("interrupted", "interrupted"), ("open", "running"), ("waits", "waiting_approval"))]
    one = rust_server.get("/api/tasks/" + ids["done"], headers=auth(client)).json()
    assert one["delegated_by"] == main and one["parts"] == [] and one["asked"] is False
    # What the run waits for is said in every row, the list, the conversations and the history too, so that no place shows
    # „Wartet auf Freigabe“ for it: a Yes waits for the person, a subtask for nobody. The apps that show the state read this value.
    # A subtask of this generation, whatever state it is in, makes the run wait for its resumption (the clock continues it
    # within seconds): from the next generation on, a Yes is a Yes again.
    resuming = stored(user, "resuming", "1 day", state="waiting_approval")
    stored(user, "ended", "5 hours", delegated_by=resuming, delegated_generation=1, asked=False, state="completed")
    finished = stored(user, "finished", "1 day", state="waiting_approval", generation=2)
    stored(user, "ended", "5 hours", delegated_by=finished, delegated_generation=1, asked=False, state="completed")
    asking = stored(user, "asking", "1 day", state="waiting_approval")
    expected = [True, True, False, False]
    names = (main, resuming, finished, asking)
    rows = {row["id"]: row for row in rust_server.get("/api/tasks?limit=100", headers=auth(client)).json()}
    assert [rows[identity].get("waits_for_part") for identity in names] == expected
    assert [rust_server.get("/api/tasks/" + identity, headers=auth(client)).json()["waits_for_part"] for identity in names] == expected
    conversations, path = {}, "/api/conversations"
    while path:
        page = rust_server.get(path, headers=auth(client)).json()
        conversations |= {row["id"]: row for row in page["items"]}
        path = page["next"] and "/api/conversations?before=" + page["next"]
    assert [conversations[identity]["waits_for_part"] for identity in names] == expected
    for identity, waits in zip(names, expected):
        history = rust_server.get("/api/tasks/" + identity + "/history", headers=auth(client)).json()
        assert [row["waits_for_part"] for row in history if row["id"] == identity] == [waits]


def test_a_routine_whose_run_waits_for_work_does_not_say_it_waits_for_her(rust_server):
    """The routine's list, its runs and what it received say `waits_for_part` like every row of a task: a run that only
    waits for a transcription or a subtask waits for no permission of hers."""
    client, _ = account()
    routine, run = routine_run(client)
    with connection() as db:
        db.execute("INSERT INTO routine_events(routine_id,event,outcome,task_id) VALUES(%s,'klingel','started',%s)", (routine, run))

    def said():
        def get(path):
            return rust_server.get("/api/routines" + path, headers=auth(client)).json()

        last = next(row for row in get("") if row["id"] == str(routine))["last_run"]
        return (last.get("waits_for_part"), get(f"/{routine}/history")[0].get("waits_for_part"),
                get(f"/{routine}/events")[0].get("task_waits_for_part"))

    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval',engine_trace=jsonb_build_object('awaits',jsonb_build_object('generation',generation)) WHERE id=%s", (run,))
    assert said() == (True, True, True)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace='{}' WHERE id=%s", (run,))
    assert said() == (False, False, False)


def test_a_step_of_a_run_and_a_paired_computer_say_why_a_run_waits(rust_server):
    """Where a run is only named (as a step of the run that handed it work, in the connection window of a computer), its
    row says what it waits for as its own row does: a subtask, or the model provider with its words."""
    client, user = account()
    provider = dict(state="waiting", until="2026-12-25T12:00:00Z", quote="Overloaded")
    main = stored(user, "main", "1 day", state="waiting_approval")
    held = stored(user, "held", "1 hour", state="queued", delegated_by=main, delegated_generation=1, asked=False,
                  engine_trace=Jsonb(dict(provider=provider, answer="x")))
    part, = rust_server.get("/api/tasks/" + main, headers=auth(client)).json()["parts"]
    assert (part["id"], part["state"], part["engine_trace"]) == (held, "queued", dict(provider=provider))
    device = client.post("/api/devices", json=dict(name="PC", capabilities=["tasks"])).json()
    answer = rust_server.get("/bridge/connection", headers=dict(Authorization="Bearer " + device["token"]))
    rows = {row["id"]: row for row in answer.json()["tasks"]}
    assert rows[main]["waits_for_part"] is True and "engine_trace" not in rows[main]
    assert rows[held]["waits_for_part"] is False and rows[held]["engine_trace"] == dict(provider=provider)


def test_runs_of_a_code_project_in_the_trash_are_not_fetched_by_either_list(isolated_database, rust_server):
    """The database refuses such a run (`lumen_code_native_contract` asks for a project that is not archived) and logs
    „code turn contract changed“ each time. The two lists therefore do not ask about it at all."""
    from test_remote_mcp_contexts import code_task

    client, user = account()
    entry = client.post("/api/code-library", json={"kind": "code", "title": "Probe"}).json()
    turn = str(code_task(client, user, entry)["id"])
    paths = ["/api/tasks?limit=100", "/api/tasks?limit=100&include_dismissed=true", "/api/conversations"]

    def seen(path):
        response = rust_server.get(path, headers=auth(client))
        assert response.status_code == 200, response.text
        rows = response.json()
        return turn in [row["id"] for row in (rows["items"] if isinstance(rows, dict) else rows)]

    assert [seen(path) for path in paths] == [True] * 3
    with connection() as db:
        # Count how often the database is asked about a run of a project in the trash; a sequence survives a rollback.
        db.execute("CREATE SEQUENCE trash_checks")
        db.execute("ALTER FUNCTION lumen_lock_code_native_turn(uuid,boolean) RENAME TO lumen_kept_turn_check")
        db.execute("""CREATE FUNCTION lumen_lock_code_native_turn(identity uuid, executing boolean DEFAULT true)
            RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=public AS $$ BEGIN
            PERFORM nextval('trash_checks') FROM code_native_turns n JOIN code_library e ON e.id=n.entry_id
                WHERE n.task_id=identity AND e.archived;
            RETURN lumen_kept_turn_check(identity, executing); END $$""")
        db.execute("GRANT EXECUTE ON FUNCTION lumen_lock_code_native_turn(uuid,boolean) TO lumen_app")
        db.execute("UPDATE code_library SET archived=true WHERE id=%s", (entry["id"],))
    assert [seen(path) for path in paths] == [False] * 3
    with connection() as db:
        assert db.execute("SELECT is_called FROM trash_checks").fetchone()["is_called"] is False
        db.execute("UPDATE code_library SET archived=false WHERE id=%s", (entry["id"],))
    assert [seen(path) for path in paths] == [True] * 3


def test_parts_have_their_own_source_record_even_before_an_answer(rust_server):
    client, user = account()
    main = stored(user, "main", "1 day", state="waiting_approval")
    for state in ("failed", "cancelled", "running"):
        stored(user, "Gleicher Titel", "1 hour", state=state, delegated_by=main, delegated_generation=1, asked=False)
    parts = rust_server.get("/api/tasks/"+main, headers=auth(client)).json()["parts"]
    assert len({part["id"] for part in parts}) == 3
    for part in parts:
        detail = rust_server.get("/api/tasks/"+part["id"], headers=auth(client)).json()
        assert part["quellen"] == detail["quellen"]
        assert part["quellen"]["auswahl"] == "geerbt" and not part["quellen"]["verwendet"]
        assert part["quellen"]["stand"] == ("offen" if part["state"] == "running" else "unvollständig")

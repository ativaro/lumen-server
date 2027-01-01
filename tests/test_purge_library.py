"""Deleting the trash of Code & Automation and of the Inbox rules for good (`rust/src/purge/library.rs`)."""
import json
from uuid import uuid4

import pytest

import native_worker
import tool_dispatch
from database import connection
from purge_search import leftovers
from test_auth import account
from test_desktop_seat import app_session, bearer, pair
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_project_checklist import edit, task
from test_projects import collection
from test_rust_code_runtime_service import TOKEN, folder, project, runtime  # noqa: F401

URL = "/api/trash/"


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def rule_flow():
    return json.dumps({"version": 3, "nodes": [{"config": json.dumps({"trigger": {"kind": "message"}})}]})


def entry(owner, title, kind="tool", **definition):
    identity = str(uuid4())
    with connection(owner.get("/api/me").json()["user"]["id"]) as db:
        db.execute("INSERT INTO code_library(id,owner_id,kind,title,description,definition) VALUES(%s,lumen_uid(),%s,%s,%s,%s)",
                   (identity, kind, title, "About " + title, json.dumps(definition or {"prompt": "Work on " + title})))
    return identity


def bin_(identity, archived=True):
    with connection() as db:
        db.execute("UPDATE code_library SET archived=%s,revision=revision+1,updated=clock_timestamp() WHERE id=%s",
                   (archived, identity))


def shown(client, kind="library", **target):
    result = client.post(URL + kind, json=target or dict(all=True))
    assert result.status_code == 200, result.text
    return result.json()


def confirmed(review):
    return dict(ids=[item["id"] for item in review["items"]], confirmation=review["confirmation"])


def count(sql, *values):
    with connection() as db:
        return db.execute(sql, values).fetchone()["n"]


def test_the_row_stays_empty_and_everything_of_the_entry_goes():
    owner, user = account()
    title = "Ledger-" + uuid4().hex
    routine = owner.post("/api/routines", json=dict(
        name=title, trigger="schedule", cron="30 2 * * *", timezone="Europe/Zurich", prompt="Do " + title))
    assert routine.status_code == 200, routine.text
    identity = entry(owner, title, "automation", routine_id=routine.json()["id"], prompt="Do " + title,
                     assistant_policy="read")
    project_id = collection(owner)["id"]
    item = task(owner, project_id)
    tool = owner.get("/api/code-library/" + identity).json()
    linked = edit(owner, project_id, item, code_entry_id=identity, code_revision=tool["revision"])
    assert linked.status_code == 200, linked.text
    step = native_worker.running_task(user, state="completed")
    run = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO code_block_runs(id,owner_id,entry_id,entry_revision,idempotency_key,testing,value,state) VALUES(%s,%s,%s,1,'purge-test',false,%s,'paused')",
                   (run, user["id"], identity, json.dumps(
                       {"plan": {"title": title}, "steps": [{"task_id": str(step["id"]), "result": title}]})))
        db.execute("INSERT INTO code_block_triggers(entry_id,owner_id,entry_revision,enabled,observed) VALUES(%s,%s,1,true,%s)",
                   (identity, user["id"], json.dumps({"seen": title})))
        db.execute("""INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,origin) VALUES(%s,%s,%s,%s,'decision',%s,%s)""",
                   (user["id"], user["data_owner"], title, title, "t:" + run, json.dumps({"kind": "code_run", "id": run})))
    bin_(identity)
    review = shown(owner)
    assert review["items"] == [dict(id=identity, name=title)] and review["stays"] == []
    assert owner.post(URL + "library", json=confirmed(review)).json() == dict(deleted=1)
    with connection() as db:
        row = db.execute("SELECT title,description,definition,archived,purged IS NOT NULL gone FROM code_library WHERE id=%s",
                         (identity,)).fetchone()
        kept = db.execute("SELECT state,value FROM code_block_runs WHERE id=%s", (run,)).fetchone()
    assert (row["title"], row["description"], row["definition"], row["archived"], row["gone"]) == (
        "—", "", {"assistant_policy": "read"}, True, True)
    assert (kept["state"], kept["value"]) == ("cancelled", {"steps": [{"task_id": str(step["id"])}]})
    assert count("SELECT count(*) n FROM code_library_versions WHERE entry_id=%s", identity) == 0
    assert count("SELECT count(*) n FROM code_block_triggers WHERE entry_id=%s", identity) == 0
    assert count("SELECT count(*) n FROM routines WHERE id=%s", routine.json()["id"]) == 0
    assert leftovers(title) == set()
    # The project task that pointed to it stays and can still be edited.
    tasks = "/api/project-collections/" + project_id + "/tasks"
    shown_task = owner.get(tasks + "/" + item["id"])
    assert shown_task.status_code == 200, shown_task.text
    edited = edit(owner, project_id, shown_task.json(), done=True)
    assert edited.status_code == 200, edited.text
    # Nothing brings it back, and no list or link still shows it.
    assert owner.get("/api/code-library/" + identity).status_code == 404
    assert owner.get("/api/code-library?archived=true").json()["items"] == []
    late = owner.put("/api/code-library/" + identity, json=dict(
        kind="automation", title=title, description="", definition={"prompt": "Do " + title}, project_id=None,
        revision=tool["revision"] + 1, favorite=False, archived=False))
    assert late.status_code in (404, 409), late.text
    assert leftovers(title) == set()
    assert owner.post(URL + "library", json=confirmed(review)).status_code == 409


def test_emptying_the_rules_leaves_the_other_automations_in_the_trash():
    owner, _ = account()
    rule = entry(owner, "rule", "automation", flow=rule_flow())
    other = entry(owner, "other", "automation", prompt="x")
    tool = entry(owner, "tool")
    for identity in (rule, other, tool):
        bin_(identity)
    assert owner.post(URL + "rules", json=dict(ids=[tool])).status_code == 409
    review = shown(owner, "rules")
    assert [i["id"] for i in review["items"]] == [rule]
    assert owner.post(URL + "rules", json=confirmed(review)).status_code == 200
    assert sorted(i["id"] for i in owner.get("/api/code-library?archived=true").json()["items"]) == sorted([other, tool])
    assert owner.get("/api/inbox/rules?archived=true").json()["items"] == []


def test_only_her_own_only_what_was_shown_and_nothing_that_is_running():
    owner, user = account()
    stranger, _ = account()
    one, two, live = entry(owner, "one"), entry(owner, "two"), entry(owner, "live")
    bin_(one), bin_(two)
    review = shown(owner)
    assert stranger.post(URL + "library", json=confirmed(review)).status_code == 409
    assert stranger.post(URL + "library", json=dict(all=True)).status_code == 409
    assert owner.post(URL + "library", json=dict(ids=[live])).status_code == 409
    late = entry(owner, "late")
    bin_(late)
    bin_(two, False)
    assert owner.post(URL + "library", json=confirmed(review)).status_code == 409
    bin_(two)
    assert owner.post(URL + "library", json=confirmed(review)).status_code == 409
    running = native_worker.running_task(user, idempotency_key=f"tool-test:{one}:1")
    waiting = shown(owner, ids=[one, two])
    assert [s["id"] for s in waiting["stays"]] == [one] and "Auftrag" in waiting["stays"][0]["reason"]
    assert owner.post(URL + "library", json=confirmed(waiting)).status_code == 200
    assert sorted(i["id"] for i in owner.get("/api/code-library?archived=true").json()["items"]) == sorted([one, late])
    assert owner.get("/api/code-library/" + live).status_code == 200
    assert running


def test_the_worker_drops_the_project_folder_of_a_deleted_entry(runtime):  # noqa: F811
    owner, user = account()
    _, head = project(runtime)
    # The head of any freshly created project stands in for the saved one.
    gone, kept = entry(owner, "Source", "code"), entry(owner, "Kept", "code")
    for each in (gone, kept):
        assert runtime.post(f"/projects/{user['id']}/{each}/create").status_code == 200
        with connection() as db:
            db.execute("INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)", (each, user["id"], head))
        bin_(each)
    assert owner.post(URL + "library", json=confirmed(shown(owner, ids=[gone]))).status_code == 200
    folders = runtime.root / str(user["id"])
    assert (folders / gone).is_dir()
    native_worker.step("reconcile", {"LUMEN_CODE_RUNTIME_TOKEN": TOKEN,
                                     "LUMEN_CODE_RUNTIME_URL": f"http://127.0.0.1:{runtime.base_url.port}"})
    assert not (folders / gone).exists() and (folders / kept).is_dir()
    assert count("SELECT count(*) n FROM code_native_projects WHERE entry_id=%s", gone) == 0
    assert count("SELECT count(*) n FROM code_native_projects WHERE entry_id=%s", kept) == 1


def test_the_rules_of_an_inbox_window_can_be_emptied(rust_server):
    owner, user = account()
    rule = entry(owner, "rule", "automation", flow=rule_flow())
    bin_(rule)
    desktop = pair(owner)
    window, _ = app_session(bearer(desktop["seat_token"]), user, desktop, app="inbox")
    assert window.get("/api/inbox/rules?archived=true").status_code == 200
    review = window.post(URL + "rules", json=dict(all=True))
    assert review.status_code == 200, review.text
    assert window.post(URL + "rules", json=confirmed(review.json())).status_code == 200


def test_work_under_way_in_the_routines_conversation_keeps_the_entry_and_a_waiting_wake_ends():
    owner, user = account()
    routines = [owner.post("/api/routines", json=dict(
        name=name, trigger="schedule", cron="30 2 * * *", timezone="Europe/Zurich", prompt="x")).json()["id"]
        for name in ("bound", "wake")]
    identity = entry(owner, "bound", "automation", routine_id=routines[0])
    run = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO code_block_runs(id,owner_id,entry_id,entry_revision,idempotency_key,testing,value,state) VALUES(%s,%s,%s,1,'purge-test',false,'{\"steps\":[]}','completed')",
                   (run, user["id"], identity))
    step = native_worker.running_task(user, state="completed", idempotency_key=f"block:{run}:one")
    root = native_worker.running_task(user, state="completed", routine_id=routines[0])
    follow = native_worker.running_task(user, conversation_id=root["conversation_id"])
    with connection() as db:
        db.execute("UPDATE routines SET origin='lumen',wake_conversation=%s WHERE id=%s",
                   (step["conversation_id"], routines[1]))
    bin_(identity)
    waiting = shown(owner)
    assert [s["id"] for s in waiting["stays"]] == [identity] and waiting["items"] == []
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (follow["id"],))
    assert owner.post(URL + "library", json=confirmed(shown(owner))).status_code == 200
    assert count("SELECT count(*) n FROM routines WHERE id=%s", routines[0]) == 0
    assert count("SELECT count(*) n FROM routines WHERE id=%s AND ended IS NULL", routines[1]) == 0


def test_receipts_of_runs_lose_the_title():
    owner, user = account()
    title = "Receipted-" + uuid4().hex
    identity = entry(owner, title, kind="automation")
    task = native_worker.running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_code_list", dict(query=title))
    tool_dispatch.invoke(task, "lumen_code_read", dict(entry_id=identity))
    assert "assistant_tool_calls.result" in leftovers(title)
    bin_(identity)
    assert owner.post(URL + "library", json=confirmed(shown(owner))).status_code == 200
    assert leftovers(title) == set()

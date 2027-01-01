"""Deleting project tasks and projects for good (`rust/src/purge`, migration 565). It cannot be undone."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from database import connection
from code_plans import node as plan_node, plan
from test_auth import account
from test_code_blocks import make
from test_project_checklist import edit, task
from test_projects import collection

TASKS = "/api/trash/project-tasks"


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def traces(*needles):
    """Every text-bearing column of the database that still holds one of these words."""
    found = []
    with connection() as db:
        columns = db.execute(
            """SELECT table_name t, column_name c FROM information_schema.columns
               JOIN information_schema.tables USING(table_schema,table_name)
               WHERE table_schema='public' AND table_type='BASE TABLE'
                 AND data_type IN ('text','jsonb','json','ARRAY','character varying')""").fetchall()
        for column in columns:
            for needle in needles:
                if db.execute(f'SELECT 1 FROM "{column["t"]}" WHERE "{column["c"]}"::text LIKE %s LIMIT 1',
                              (f"%{needle}%",)).fetchone():
                    found.append(column["t"] + "." + column["c"])
    return sorted(set(found))


def word():
    return "w" + uuid4().hex


def tasks_of(client, project, trashed=True):
    result = client.get(f"/api/project-collections/{project}/tasks?trashed={str(trashed).lower()}")
    assert result.status_code == 200, result.text
    return {item["id"]: item for item in result.json()["items"]}


def shift(client, project, item, archived=True):
    result = client.patch(f"/api/project-collections/{project}/tasks/{item['id']}/archive",
                          json=dict(revision=item["revision"], archived=archived))
    assert result.status_code == 200, result.text
    return result.json()


def review(client, url, **target):
    result = client.post(url, json=target)
    assert result.status_code == 200, result.text
    return result.json()


def confirmed(shown, **scope):
    return dict(scope, ids=[item["id"] for item in shown["items"]], confirmation=shown["confirmation"])


def team(owner, project):
    people = {}
    for role in ("manager", "editor", "reader"):
        client, person = account()
        with connection() as db:
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,%s)", (project, person["id"], role))
        people[role] = client, person
    return people


def test_tasks_deleted_for_good_leave_no_trace_and_do_not_return():
    owner, user = account()
    project = collection(owner)["id"]
    people = team(owner, project)
    reader = people["reader"][0]
    title, notes = word(), word()
    item = task(owner, project, title)
    item = edit(owner, project, item, notes=notes).json()
    due = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    base = f"/api/project-collections/{project}/tasks"
    assert reader.put(f"{base}/{item['id']}/reminder",
                      json=dict(revision=item["revision"], due=due, phone=False)).status_code == 200
    other = task(owner, project, "depends")
    item = shift(owner, project, item)
    shown = review(owner, TASKS, project=project, all=True)
    assert [i["name"] for i in shown["items"]] == [title] and shown["stays"] == []
    late = shift(owner, project, other)
    manager = people["manager"][0]
    result = manager.post(TASKS, json=confirmed(review(manager, TASKS, project=project, ids=[item["id"]]), project=project))
    assert result.status_code == 200 and result.json() == dict(deleted=1), result.text
    assert list(tasks_of(owner, project)) == [late["id"]] and tasks_of(owner, project, False) == {}
    assert traces(title, notes) == []
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM project_task_reminders").fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM project_collection_links WHERE resource_id=%s",
                          (item["id"],)).fetchone()["n"] == 0
    # Again, an older screen restoring or saving it, and an offline retry of its creation.
    assert owner.post(TASKS, json=confirmed(shown, project=project)).status_code == 409
    assert owner.patch(f"{base}/{item['id']}/archive",
                       json=dict(revision=item["revision"] + 1, archived=False)).status_code == 404
    assert edit(owner, project, item, title=title).status_code == 404
    assert owner.post(base, json=dict(id=item["id"], title=title)).status_code == 409
    assert traces(title, notes) == []


def test_only_a_manager_deletes_tasks_and_only_of_this_project():
    owner, _ = account()
    stranger, _ = account()
    project, elsewhere = collection(owner)["id"], collection(stranger)["id"]
    people = team(owner, project)
    mine = shift(owner, project, task(owner, project, "mine"))
    theirs = shift(stranger, elsewhere, task(stranger, elsewhere, "theirs"))
    good = confirmed(review(owner, TASKS, project=project, all=True), project=project)
    for role in ("editor", "reader"):
        client = people[role][0]
        shown = review(client, TASKS, project=project, all=True)
        assert shown["items"] == [] and shown["confirmation"] is None, shown
        assert [s["reason"] for s in shown["stays"]] == ["„mine“ kann nur endgültig löschen, wem es gehört."]
        assert client.post(TASKS, json=good).status_code == 409
    assert stranger.post(TASKS, json=good).status_code == 404
    assert owner.post(TASKS, json=dict(project=project, ids=[theirs["id"]])).status_code == 409
    assert owner.post(TASKS, json=dict(all=True)).status_code == 422
    assert list(tasks_of(owner, project)) == [mine["id"]] and list(tasks_of(stranger, elsewhere)) == [theirs["id"]]


@pytest.mark.parametrize("change", ["restored", "restored and trashed again"])
def test_a_changed_or_restored_task_is_not_deleted(change):
    owner, _ = account()
    project = collection(owner)["id"]
    item = shift(owner, project, task(owner, project))
    good = confirmed(review(owner, TASKS, project=project, all=True), project=project)
    item = shift(owner, project, item, False)
    if change != "restored":
        shift(owner, project, item)
    assert owner.post(TASKS, json=good).status_code == 409
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM project_items WHERE purged IS NOT NULL").fetchone()["n"] == 0


def test_a_task_with_a_running_action_stays_and_a_finished_run_forgets_its_text():
    owner, user = account()
    project = collection(owner)["id"]
    title = word()
    item = shift(owner, project, task(owner, project, title))
    run = str(uuid4())
    with connection() as db:
        entry = db.execute("INSERT INTO code_library(id,owner_id,kind,title,definition) VALUES(gen_random_uuid(),%s,'tool','Tool','{}') RETURNING id",
                           (user["id"],)).fetchone()["id"]
        db.execute("""INSERT INTO code_block_runs(id,owner_id,entry_id,entry_revision,revision,idempotency_key,testing,state,cursor,value,created,updated)
                      VALUES(%s,%s,%s,1,1,'one',false,'paused',0,jsonb_build_object('text',%s::text),now(),now())""",
                   (run, user["id"], entry, title + "\n\n"))
        db.execute("INSERT INTO project_task_actions VALUES(%s,%s,%s,%s,'flow',%s)", (item["id"], project, user["id"], entry, run))
    shown = review(owner, TASKS, project=project, all=True)
    assert shown["items"] == [] and shown["stays"][0]["reason"] == f"Für „{title}“ läuft noch ein Auftrag. Er bleibt im Papierkorb."
    with connection() as db:
        db.execute("UPDATE code_block_runs SET state='completed' WHERE id=%s", (run,))
    result = owner.post(TASKS, json=confirmed(review(owner, TASKS, project=project, all=True), project=project))
    assert result.status_code == 200, result.text
    assert traces(title) == []


def test_the_receipts_of_runs_forget_a_deleted_task():
    owner, user = account()
    project = collection(owner)["id"]
    title = word()
    item = shift(owner, project, task(owner, project, title))
    with connection() as db:
        db.execute("SET session_replication_role=replica")
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,actor_id,data_owner,name,arguments,result)
                      VALUES(gen_random_uuid(),gen_random_uuid(),%s,ROW(%s,NULL),'lumen_project_tasks','{}',
                             jsonb_build_object('id',%s::text,'title',%s::text))""",
                   (user["id"], user["id"], item["id"], title))
    result = owner.post(TASKS, json=confirmed(review(owner, TASKS, project=project, all=True), project=project))
    assert result.status_code == 200, result.text
    assert traces(title) == []


PROJECTS = "/api/trash/projects"
NOT_HERS = "„{}“ kann nur endgültig löschen, wem es gehört."
RUNNING = "Für „{}“ läuft noch ein Auftrag. Er bleibt im Papierkorb."
CONTENT = "„{}“ enthält noch eigene Inhalte. Lösche sie zuerst, auch in den Papierkörben."


def put(db, table, **values):
    """A row without what it refers to; the columns the database needs are filled in."""
    columns = db.execute(
        """SELECT a.attname name, format_type(a.atttypid,NULL) kind FROM pg_attribute a
           LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
           WHERE a.attrelid=%s::regclass AND a.attnum>0 AND NOT a.attisdropped AND a.attnotnull
             AND d.oid IS NULL AND a.attgenerated=''""", (table,)).fetchall()
    filler = {"uuid": "gen_random_uuid()", "text": "'x'", "integer": "1", "bigint": "1", "jsonb": "'{}'",
              "boolean": "false", "bytea": "''", "timestamp with time zone": "now()"}
    names, slots, args = [], [], []
    for column in columns:
        if column["name"] not in values:
            names.append(column["name"]); slots.append(filler[column["kind"]])
    for name, value in values.items():
        names.append(name)
        if name == "data_owner":
            slots.append("ROW(%s,%s)::lumen_data_owner"); args.extend(value)
        else:
            slots.append("%s"); args.append(value)
    db.execute("SET session_replication_role=replica")
    db.execute(f"INSERT INTO {table}({','.join(names)}) VALUES({','.join(slots)})", args)
    db.execute("SET session_replication_role=origin")


def binned_project(client, title=None, notes="", project=None):
    project = project or collection(client, title or word())
    result = client.put("/api/project-collections/" + project["id"],
                        json=dict(revision=revision(client, project["id"]), title=title or project["title"],
                                  notes=notes, archived=True))
    assert result.status_code == 200, result.text
    return result.json()


def revision(client, project):
    return client.get("/api/project-collections/" + project).json()["project"]["revision"]


def listed(client):
    return [p["id"] for p in client.get("/api/project-collections").json()["items"]]


def reasons(shown):
    return [s["reason"] for s in shown["stays"]]


def test_a_project_deleted_for_good_leaves_no_trace_and_takes_nothing_new():
    owner, user = account()
    member, person = account()
    title, notes, todo, linked = word(), word(), word(), word()
    project = collection(owner, title)
    key = project["id"]
    target = (user["id"], key)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (key, person["id"]))
    item = task(owner, key, todo)
    due = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert member.put(f"/api/project-collections/{key}/tasks/{item['id']}/reminder",
                      json=dict(revision=item["revision"], due=due, phone=False)).status_code == 200
    added = owner.post(f"/api/project-collections/{key}/web-links",
                       json=dict(id=str(uuid4()), title=linked, url=f"https://{linked}.example", revision=revision(owner, key)))
    assert added.status_code == 200, added.text
    chat, routine, entry = str(uuid4()), str(uuid4()), str(uuid4())
    with connection() as db:
        db.autocommit = True
        put(db, "tasks", id=chat, data_owner=target, actor_id=user["id"], kind="assistant", state="completed",
            conversation_id=chat, target="server")
        put(db, "project_chat_contexts", task_id=chat, project_id=key,
            metadata=json.dumps(dict(title=title, notes=notes, web_links=[dict(title=linked)])), sources="[]")
        put(db, "routines", id=routine, data_owner=target, user_id=user["id"], enabled=True, kind="assistant", origin="person", trigger="manual", chain="[]", pending="[]", consumed="[]", check_command="")
        put(db, "chat_links", chat_id=str(uuid4()), how="group", kind="project", resource_id=key, added_by=user["id"])
        db.execute("INSERT INTO code_library(id,owner_id,kind,title,definition,project_id) VALUES(%s,%s,'tool','Tool','{}',%s)",
                   (entry, user["id"], key))
    theirs_url, used_url, shared_id, used_id = word(), word(), str(uuid4()), str(uuid4())
    for client, link, name in ((member, shared_id, theirs_url), (owner, used_id, used_url)):
        assert client.post(f"/api/project-collections/{key}/web-links", json=dict(
            id=link, title=name, url=f"https://{name}.example", revision=revision(owner, key))).status_code == 200
    with connection() as db:
        db.execute("UPDATE code_library SET definition=%s WHERE id=%s", (json.dumps(dict(source=used_id)), entry))
    binned_project(owner, title, notes, project)
    # The member sees it in the bin and cannot delete it.
    theirs = review(member, PROJECTS, all=True)
    assert theirs["items"] == [] and reasons(theirs) == [NOT_HERS.format(title)]
    shown = review(owner, PROJECTS, all=True)
    assert [i["name"] for i in shown["items"]] == [title] and shown["stays"] == [], shown
    # The dialog's member count is answered for a binned project.
    members = owner.get(f"/api/project-collections/{key}/members").json()
    assert [r["id"] for r in members["items"] if r["id"] != members["owner_id"]] == [str(person["id"])], members
    late = binned_project(owner)
    assert member.post(PROJECTS, json=confirmed(shown)).status_code == 409
    result = owner.post(PROJECTS, json=confirmed(shown))
    assert result.status_code == 200 and result.json() == dict(deleted=1), result.text
    assert listed(owner) == [late["id"]] and listed(member) == []
    assert traces(title, notes, todo, linked) == []
    # A member's own link and a link the code library uses stay; only the project lets go of them.
    with connection() as db:
        kept = db.execute("SELECT id::text i FROM project_web_links WHERE id=ANY(%s::uuid[])", ([shared_id, used_id],))
        assert {r["i"] for r in kept.fetchall()} == {shared_id, used_id}
    # A retry of the creation makes nothing anew.
    again = owner.post("/api/project-collections", json=dict(id=key, title=title, notes=notes))
    assert again.status_code != 200 and key not in listed(owner), again.text
    assert traces(title, notes) == []
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM project_collection_members WHERE project_id=%s", (key,)).fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM chat_links WHERE resource_id=%s", (key,)).fetchone()["n"] == 0
        assert db.execute("SELECT enabled FROM routines WHERE id=%s", (routine,)).fetchone()["enabled"] is False
        assert db.execute("SELECT project_id FROM code_library WHERE id=%s", (entry,)).fetchone()["project_id"] is None
        # Her conversation stays.
        assert db.execute("SELECT count(*) n FROM tasks WHERE id=%s", (chat,)).fetchone()["n"] == 1
    assert owner.get("/api/tasks/" + chat).status_code == 200
    # An older screen, an offline retry and a late save bring nothing back.
    for client in (owner, member):
        assert client.get("/api/project-collections/" + key).status_code == 404
    assert owner.put("/api/project-collections/" + key, json=dict(revision=9, title=title, notes="", archived=False)).status_code == 404
    assert owner.post("/api/project-collections", json=dict(id=key, title=title)).status_code == 409
    assert owner.post(f"/api/project-collections/{key}/tasks", json=dict(id=str(uuid4()), title=todo)).status_code == 404
    assert owner.post(PROJECTS, json=confirmed(shown)).status_code == 409
    for sql in ("INSERT INTO file_folders(id,data_owner,name) VALUES(gen_random_uuid(),ROW(%s,%s),'late')",
                "INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(gen_random_uuid(),ROW(%s,%s),lumen_uid(),'note','late','')"):
        with connection(str(user["id"])) as db, pytest.raises(psycopg.errors.CheckViolation):
            db.execute(sql, target)
    assert traces(title, notes, todo, linked) == []


OWN = {
    "a note": ("documents", dict(kind="note"), "UPDATE documents SET deleted=true,title='—',body='',purged=now()"),
    "a memory": ("documents", dict(kind="memory"), "UPDATE documents SET deleted=true"),
    "a file in the trash": ("files", dict(purpose="user", trashed=True), "DELETE FROM files"),
    "a folder": ("file_folders", {}, "DELETE FROM file_folders"),
    "a mail account": ("mail_accounts", {}, "UPDATE mail_accounts SET revoked=true"),
    "a calendar account": ("calendar_accounts", {}, "UPDATE calendar_accounts SET revoked=true"),
    "a photo library": ("photo_libraries", dict(enabled=True), "UPDATE photo_libraries SET enabled=false"),
}


@pytest.mark.parametrize("content", OWN)
def test_a_project_with_own_content_stays_until_it_is_gone(content):
    table, values, removal = OWN[content]
    owner, user = account()
    project = binned_project(owner)
    extra = {"mail_accounts": dict(user_id=user["id"], imap_target=str(uuid4()), smtp_target=str(uuid4())),
             "calendar_accounts": dict(user_id=user["id"], provider="google"),
             "photo_libraries": dict(folder_id=str(uuid4()))}.get(table, {})
    with connection() as db:
        db.autocommit = True
        put(db, table, data_owner=(user["id"], project["id"]), **values, **extra)
    shown = review(owner, PROJECTS, all=True)
    assert shown["items"] == [] and reasons(shown) == [CONTENT.format(project["title"])]
    with connection() as db:
        db.execute(removal)
    assert [i["id"] for i in review(owner, PROJECTS, all=True)["items"]] == [project["id"]]


def test_a_project_with_unfinished_work_stays():
    owner, user = account()
    project = binned_project(owner)
    chat = str(uuid4())
    with connection() as db:
        db.autocommit = True
        put(db, "tasks", id=chat, data_owner=(user["id"], project["id"]), actor_id=user["id"], kind="assistant",
            state="waiting_approval", conversation_id=chat, target="server")
    assert reasons(review(owner, PROJECTS, all=True)) == [RUNNING.format(project["title"])]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (chat,))
    assert reasons(review(owner, PROJECTS, all=True)) == []


@pytest.mark.parametrize("change", ["restored", "restored and trashed again", "renamed", "a new member"])
def test_a_changed_or_restored_project_is_not_deleted(change):
    owner, _ = account()
    stranger, _ = account()
    _, person = account()
    project = binned_project(owner)
    shown = review(owner, PROJECTS, all=True)
    assert stranger.post(PROJECTS, json=confirmed(shown)).status_code == 409
    assert stranger.post(PROJECTS, json=dict(ids=[project["id"]])).status_code == 409
    if change == "a new member":
        with connection() as db:
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project["id"], person["id"]))
    else:
        keep = change == "renamed"
        saved = owner.put("/api/project-collections/" + project["id"], json=dict(
            revision=revision(owner, project["id"]), title="new" if keep else project["title"], notes="", archived=keep))
        assert saved.status_code == 200, saved.text
        if change == "restored and trashed again":
            binned_project(owner, project=saved.json())
    assert owner.post(PROJECTS, json=confirmed(shown)).status_code == 409
    assert owner.get("/api/project-collections/" + project["id"]).status_code == 200


# What deleting a project does with every table that can refer to one. A new table fails this test until somebody
# has decided about it in `rust/src/purge/projects.rs`.
def test_the_receipts_of_runs_forget_a_deleted_project():
    owner, user = account()
    title = word()
    project = binned_project(owner, title)
    with connection() as db:
        db.execute("SET session_replication_role=replica")
        db.execute("""INSERT INTO acts(id,user_id,kind,area,title,step,asked,state)
                      VALUES(gen_random_uuid(),%s,'project_update','tasks',%s,
                             jsonb_build_object('project_id',%s::text,'title',%s::text),false,'done')""",
                   (user["id"], title, project["id"], title))
    result = owner.post(PROJECTS, json=confirmed(review(owner, PROJECTS, all=True)))
    assert result.status_code == 200, result.text
    assert traces(title) == []


REFERENCES = {
    "blocks the deletion while the project has such a row": [
        "calendar_accounts", "documents", "file_folders", "files", "mail_accounts", "photo_libraries"],
    "removed, emptied or detached by the deletion": [
        "chat_links", "code_library", "note_collections", "notifications", "project_chat_contexts",
        "project_collection_links", "project_collection_members", "project_folder_exclusions", "project_items",
        "project_task_actions", "project_task_reminders", "project_web_links", "routines", "tasks",
        # What runs and steps kept of the project and its tasks: purge/receipts.rs, by their ids.
        "acts", "assistant_tool_calls"],
    "only exists beside content that blocks": [
        "drive_uploads", "file_favorites", "photo_album_items", "photo_albums", "photo_analysis", "photo_faces",
        "photo_import_items", "photo_imports", "photo_labels", "photo_locks", "photo_people", "photo_variants", "photos"],
    "history and results she keeps as the project's owner": [
        "calendar_proposals", "events", "handoffs", "household", "knowledge_permissions",
        "mail_drafts", "memory_forgotten", "proposals", "reader_marks", "service_access", "service_calls", "sources"],
    "a project of Lumen Code, not a project collection": ["code_native_turns"],
}


def test_every_table_that_can_refer_to_a_project_is_decided():
    with connection() as db:
        found = {row["t"] for row in db.execute(
            """SELECT c.relname t FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
               WHERE k.contype='f' AND k.confrelid IN ('project_collections'::regclass,'project_items'::regclass)
               UNION SELECT c.relname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
               WHERE c.relkind IN ('r','p') AND c.relnamespace='public'::regnamespace AND a.attnum>0 AND NOT a.attisdropped
                 AND (a.attname LIKE '%%project\\_id' OR a.atttypid='lumen_data_owner'::regtype)
               UNION SELECT c.relname FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
               WHERE k.contype='c' AND c.relnamespace='public'::regnamespace
                 AND pg_get_constraintdef(k.oid) ~ '''project(_task)?'''""").fetchall()}
    decided = {table for tables in REFERENCES.values() for table in tables}
    assert found - decided == set() and decided - found == set()


def test_the_dialog_counts_what_goes_with_a_project_and_a_new_entry_voids_the_answer():
    owner, user = account()
    project = collection(owner)
    for name in ("one", "two"):
        task(owner, project["id"], name)
    binned_project(owner, project=project)
    shown = review(owner, PROJECTS, all=True)
    assert shown["goes"] == 2, shown
    with connection() as db:
        put(db, "project_items", id=str(uuid4()), project_id=project["id"], parent_id=project["id"], title="late", kind="manual")
    assert owner.post(PROJECTS, json=confirmed(shown)).status_code == 409
    shown = review(owner, PROJECTS, all=True)
    assert shown["goes"] == 3
    assert owner.post(PROJECTS, json=confirmed(shown)).status_code == 200


def test_a_real_flow_run_keeps_no_word_of_a_deleted_task_and_an_older_running_one_holds_it():
    owner, user = account()
    project = collection(owner)["id"]
    title, notes = word(), word()
    item = task(owner, project, title)
    flow = make(owner, [("manual", ""), ("notify", ""), ("ai", "Shorten"), ("approval", "")])
    item = edit(owner, project, item, notes=notes, code_entry_id=flow["id"], code_revision=flow["revision"]).json()
    path = f"/api/project-collections/{project}/tasks/{item['id']}/action"

    def start():
        response = owner.post(path, json=dict(revision=item["revision"], request_id=str(uuid4())))
        assert response.status_code == 200, response.text
        return response.json()["run"]

    def advance(run, action="next"):
        response = owner.post(f"/api/code-library/{flow['id']}/block-runs/{run['id']}",
                              json=dict(revision=run["revision"], action=action))
        assert response.status_code == 200, response.text
        return response.json()

    older = start()
    for _ in range(3):
        older = advance(older)
    with connection(user["id"]) as db:
        child = older["value"]["steps"][2]["task_id"]
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (f"{title} {notes}", child))
    older = advance(advance(older))
    assert older["state"] == "waiting_approval", older
    newer = advance(start(), "cancel")
    item = shift(owner, project, owner.get(path.removesuffix("/action")).json())
    stays = review(owner, TASKS, project=project, all=True)["stays"]
    assert [s["reason"] for s in stays] == [f"Für „{title}“ läuft noch ein Auftrag. Er bleibt im Papierkorb."], stays
    advance(older, "cancel")
    result = owner.post(TASKS, json=confirmed(review(owner, TASKS, project=project, all=True), project=project))
    assert result.status_code == 200, result.text
    assert traces(title, notes) == []
    with connection() as db:
        value = db.execute("SELECT value FROM code_block_runs WHERE id=%s", (older["id"],)).fetchone()["value"]
        assert len(value["steps"]) == 4 and value["plan"]["nodes"]


def test_a_typed_flow_run_of_a_deleted_task_is_blanked_and_still_opens():
    owner, user = account()
    project = collection(owner)["id"]
    title, notes = word(), word()
    item = task(owner, project, title)
    nodes = [plan_node("save_note", "Ergebnis"), plan_node("notify")]
    flow = owner.post("/api/code-library", json={"kind": "automation", "title": "Typed", "definition": {
        "flow": json.dumps(plan({"kind": "text", "text": "Alpha"}, *nodes))}}).json()
    item = edit(owner, project, item, notes=notes, code_entry_id=flow["id"], code_revision=flow["revision"]).json()
    path = f"/api/project-collections/{project}/tasks/{item['id']}/action"
    response = owner.post(path, json=dict(revision=item["revision"], request_id=str(uuid4())))
    assert response.status_code == 200, response.text
    run, url = response.json()["run"], f"/api/code-library/{flow['id']}/block-runs/"
    while run["state"] == "running":
        response = owner.post(url + run["id"], json=dict(revision=run["revision"], action="next"))
        assert response.status_code == 200, response.text
        run = response.json()
    assert run["state"] == "completed" and run["value"]["context"], run
    # A typed run is given no words of the task; what one read on its way goes all the same.
    value = run["value"]
    value["context"]["text"] = title
    value["steps"][0].update(output=notes, error=title, context={"text": notes})
    with connection() as db:
        db.execute("UPDATE code_block_runs SET value=%s WHERE id=%s", (Jsonb(value), run["id"]))
    item = shift(owner, project, owner.get(path.removesuffix("/action")).json())
    result = owner.post(TASKS, json=confirmed(review(owner, TASKS, project=project, all=True), project=project))
    assert result.status_code == 200, result.text
    response = owner.get(url.removesuffix("/"))
    assert response.status_code == 200 and run["id"] in response.text, response.text
    assert title not in response.text and notes not in response.text

"""A run nobody watches adds a checkbox Aufgabe to a project (`project_task`) and sets a project's title and notes
(`project_update`) as steps of `lumen_act`: at the level of the area Aufgaben, with a receipt and Zurücknehmen, like every
other step. A conversation the person watches has the tools themselves. Mail is not involved: no mailbox is read."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

import native_worker
from database import connection
from rust_tool_fixture import invoke
from test_auth import account
from test_projects import collection
from test_rust_mail_change import act, levels, project_revision, silent
from test_rust_mail_folders import imap_server as imap_server  # noqa: F401  (fixture used by the clock tests)
from test_rust_routine_scheduler import clock as clock, probe as probe  # noqa: F401  (fixtures)
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)


def make(run, kind, **fields):
    title = dict(project_task="Aufgabe ins Projekt Haus", project_update="Projekt Haus ergänzen")[kind]
    return invoke(run, "lumen_act", dict(title=title, why=["Termin am Donnerstag"], step=dict(kind=kind, **fields)))


def items(project):
    with connection() as db:
        return db.execute("SELECT id,kind,title,archived FROM project_items WHERE project_id=%s AND kind='manual' ORDER BY created", (project,)).fetchall()


def stored(project):
    with connection() as db:
        return db.execute("SELECT title,notes,archived,revision FROM project_collections WHERE id=%s", (project,)).fetchone()


def test_a_checkbox_in_a_project_is_a_step_with_a_way_back(clock):
    owner, user = account()
    run = silent(owner, clock)
    project = collection(owner, "Haus")["id"]
    with pytest.raises(HTTPException) as refused:
        invoke(run, "lumen_project_task_create", dict(project_id=project, title="Dach prüfen"))
    assert refused.value.status_code == 403
    # „mit Ja ändern“ (the start): the exact step waits, nothing is added.
    proposed = make(run, "project_task", project_id=project, title="Dach prüfen")
    assert proposed["state"] == "proposed" and items(project) == []
    done = owner.post("/api/acts/" + proposed["act"] + "/decision", json=dict(allow=True))
    assert done.status_code == 200 and done.json()["state"] == "done", done.text
    [task] = items(project)
    assert task["title"] == "Dach prüfen" and not task["archived"] and str(task["id"]) == proposed["act"]
    # Zurücknehmen archives it; a task someone changed since stays.
    assert owner.post("/api/acts/" + proposed["act"] + "/undo").json()["state"] == "undone"
    assert items(project)[0]["archived"] is True
    second = make(run, "project_task", project_id=project, title="Gutter reinigen")
    assert owner.post("/api/acts/" + second["act"] + "/decision", json=dict(allow=True)).json()["state"] == "done"
    with connection() as db:
        db.execute("UPDATE project_items SET revision=revision+1 WHERE id=%s", (second["act"],))
    kept = owner.post("/api/acts/" + second["act"] + "/undo")
    assert kept.status_code == 409 and "Inzwischen geändert" in kept.text, kept.text
    assert act(second["act"])["state"] == "done" and [row["archived"] for row in items(project)] == [True, False]
    # „nein“, an empty title and a stranger's project add nothing.
    no = make(run, "project_task", project_id=project, title="Nein")
    assert owner.post("/api/acts/" + no["act"] + "/decision", json=dict(allow=False)).json()["state"] == "declined"
    with pytest.raises(HTTPException) as empty:
        make(run, "project_task", project_id=project, title=" ")
    assert empty.value.status_code in (400, 422)
    other, _ = account()
    foreign = collection(other, "Fremd")["id"]
    stranger = make(run, "project_task", project_id=foreign, title="Eingeschmuggelt")
    assert owner.post("/api/acts/" + stranger["act"] + "/decision", json=dict(allow=True)).json()["state"] == "failed"
    assert items(foreign) == [] and len(items(project)) == 2


def test_a_project_is_set_in_full_as_a_step_and_zuruecknehmen_restores_what_stood_there(clock):
    owner, user = account()
    run = silent(owner, clock)
    project = collection(owner, "Haus")["id"]
    revision = project_revision(project)
    before = stored(project)
    with pytest.raises(HTTPException) as refused:
        invoke(run, "lumen_project_update", dict(project_id=project, revision=revision, title="Haus 2"))
    assert refused.value.status_code == 403
    step = dict(project_id=project, revision=revision, title="Haus 2", notes="Dach im Frühjahr prüfen.")
    proposed = make(run, "project_update", **step)
    assert proposed["state"] == "proposed" and stored(project) == before
    done = owner.post("/api/acts/" + proposed["act"] + "/decision", json=dict(allow=True))
    assert done.status_code == 200 and done.json()["state"] == "done", done.text
    assert dict(title="Haus 2", notes="Dach im Frühjahr prüfen.", archived=False) == {key: stored(project)[key] for key in ("title", "notes", "archived")}
    assert owner.post("/api/acts/" + proposed["act"] + "/undo").json()["state"] == "undone"
    assert {key: stored(project)[key] for key in ("title", "notes", "archived")} == {key: before[key] for key in ("title", "notes", "archived")}
    # A revision the model read long ago: the yes fails the step, the project is as it was.
    stale = make(run, "project_update", **{**step, "title": "Veraltet"})
    failed = owner.post("/api/acts/" + stale["act"] + "/decision", json=dict(allow=True))
    assert failed.json()["state"] == "failed" and stored(project)["title"] == before["title"], failed.text
    # Changed by someone since: Zurücknehmen would override that, so it stays.
    fresh = make(run, "project_update", **{**step, "revision": project_revision(project), "title": "Haus 3"})
    assert owner.post("/api/acts/" + fresh["act"] + "/decision", json=dict(allow=True)).json()["state"] == "done"
    with connection() as db:
        db.execute("UPDATE project_collections SET notes='Von Hand geändert',revision=revision+1 WHERE id=%s", (project,))
    kept = owner.post("/api/acts/" + fresh["act"] + "/undo")
    assert kept.status_code == 409 and "Inzwischen geändert" in kept.text, kept.text
    assert stored(project)["title"] == "Haus 3" and stored(project)["notes"] == "Von Hand geändert"


def test_the_levels_of_the_area_decide_and_a_members_question_takes_no_step_in_the_owners_projects(clock):
    owner, user = account()
    run = silent(owner, clock)
    project = collection(owner, "Haus")["id"]
    levels(owner, tasks="read")
    with pytest.raises(HTTPException) as reads:
        make(run, "project_task", project_id=project, title="Nur lesen")
    assert reads.value.status_code == 403 and items(project) == []
    # „ohne Rückfrage“, a run that has read nothing foreign: it is done now, and the person can take it back.
    levels(owner, tasks="unasked")
    now = make(run, "project_task", project_id=project, title="Sofort")
    assert now["state"] == "done" and now["asked"] is False and [row["title"] for row in items(project)] == ["Sofort"]
    updated = make(run, "project_update", project_id=project, revision=project_revision(project), title="Haus", notes="Sofort gesetzt.")
    assert updated["state"] == "done" and stored(project)["notes"] == "Sofort gesetzt."
    # A member's question in the owner's Bestand reads and changes none of the owner's projects, through a step either, as through the tools.
    member = native_worker.running_task(user, initiator_id=uuid4(), watched=False)
    for kind, fields in (("project_task", dict(title="Fremd")), ("project_update", dict(revision=project_revision(project), title="Fremd"))):
        with pytest.raises(HTTPException) as bound:
            make(member, kind, project_id=project, **fields)
        assert bound.value.status_code == 403 and "Mitglied" in str(bound.value.detail), kind
    with pytest.raises(HTTPException) as linked:
        invoke(member, "lumen_act", dict(title="Link", why=[], step=dict(kind="project_link", project_id=project, revision=project_revision(project), resource_kind="url", resource_id=str(uuid4()))))
    assert linked.value.status_code == 403 and "Mitglied" in str(linked.value.detail)
    assert [row["title"] for row in items(project)] == ["Sofort"] and stored(project)["title"] == "Haus"

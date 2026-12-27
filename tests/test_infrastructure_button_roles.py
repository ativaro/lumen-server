"""The three button texts use the current Bestand role, including on an idempotent retry.

Only synthetic database rows are needed: submitting a button never contacts a system or a model.
The execution/tool boundary is exercised by test_infrastructure_shares.
"""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from database import connection
from test_auth import account
from test_tool_rights import infrastructure_task


@pytest.mark.parametrize("order", ["bestand-einlesen", "alle-patchen", "befund-beheben"])
def test_button_uses_current_member_role_and_keeps_the_owners_private_task_closed(isolated_database, order):
    owner, user = account()
    member, who = account()
    stranger, foreign = account()
    system, other_system, finding, other_finding = (uuid4() for _ in range(4))
    recorded = infrastructure_task(user)
    other_recorded = infrastructure_task(foreign)
    with connection() as db:
        for person, target, fact, task in ((user, system, finding, recorded),
                                           (foreign, other_system, other_finding, other_recorded)):
            db.execute("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind) VALUES(%s,%s,%s,'Synthetic system','server')",
                       (target, person["id"], Jsonb({"hostname": "system.test.invalid"})))
            db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
            db.execute("INSERT INTO infrastructure_findings(id,user_id,system_id,task_id,kind,area,severity,title,body) "
                       "VALUES(%s,%s,%s,%s,'finding','compute','important','Synthetic finding','Version 1')",
                       (fact, person["id"], target, task["id"]))

    with connection() as db:
        db.execute("UPDATE tasks SET initiator_id=%s WHERE id=%s", (who["id"], recorded["id"]))

    path = f"/api/infrastructure/tasks?owner={user['id']}"
    body = dict(order=order, systems=[str(system)], idempotency_key=str(uuid4()))
    if order == "befund-beheben":
        body["finding"] = str(finding)

    def share(role):
        owner.post("/api/infrastructure/shares", json=dict(email=who["email"], role=role)).raise_for_status()

    def count():
        with connection() as db:
            return db.execute("SELECT count(*) n FROM tasks WHERE actor_id=%s", (user["id"],)).fetchone()["n"]

    initial = count()
    assert member.post(path, json=body).status_code == 404
    share("read")
    refused = member.post(path, json=body)
    assert refused.status_code == 403 and "nur lesen" in refused.text, refused.text
    assert count() == initial

    for role in ("change", "manage"):
        share(role)
        body["idempotency_key"] = str(uuid4())
        before = count()
        started = member.post(path, json=body)
        assert started.status_code == 200, started.text
        task = started.json()
        assert (task["kind"], task["state"]) == ("assistant", "queued")
        assert not {"prompt", "attachments", "context_ids", "data_owner", "actor_id"} & task.keys()
        retry = member.post(path, json=body)
        assert retry.status_code == 200 and retry.json()["id"] == task["id"], retry.text
        assert count() == before + 1
        with connection() as db:
            row = db.execute("SELECT t.actor_id,t.initiator_id,t.watched,t.asked,i.systems FROM tasks t "
                             "JOIN infrastructure_tasks i ON i.task_id=t.id WHERE t.id=%s", (task["id"],)).fetchone()
        assert row == dict(actor_id=user["id"], initiator_id=who["id"], watched=False, asked=False,
                           systems=[system])
        shown = member.get(f"/api/infrastructure/runs/{task['id']}?owner={user['id']}")
        assert shown.status_code == 200 and shown.json() == task, shown.text
        assert member.get(f"/api/tasks/{task['id']}").status_code == 404
        assert member.get(f"/api/tasks/{recorded['id']}").status_code == 404
        assert stranger.post(path, json=body).status_code == 404

    # A shared role does not include systems or findings belonging to a third person.
    share("change")
    assert member.post(path, json=dict(body, systems=[str(other_system)], idempotency_key=str(uuid4()))).status_code == 404
    if order == "befund-beheben":
        assert member.post(path, json=dict(body, finding=str(other_finding), idempotency_key=str(uuid4()))).status_code == 404

    # A retry must prove today's role too; a previously accepted key grants nothing by itself.
    before = count()
    share("read")
    assert member.post(path, json=body).status_code == 403
    owner.delete(f"/api/infrastructure/shares/{who['id']}").raise_for_status()
    assert member.post(path, json=body).status_code == 404
    assert count() == before

    # Owner requests still get their own full task row through the ordinary task reader.
    started = owner.post("/api/infrastructure/tasks", json=dict(body, idempotency_key=str(uuid4())))
    assert started.status_code == 200 and "prompt" in started.json(), started.text

    share("change")
    member.post("/api/auth/logout").raise_for_status()
    assert member.post(path, json=dict(body, idempotency_key=str(uuid4()))).status_code == 401


def test_run_details_history_and_plans_follow_the_current_role(isolated_database):
    owner, user = account()
    starter, member = account()
    colleague, other = account()
    run = infrastructure_task(user)
    label = f"Testplan-{uuid4()}"
    with connection() as db:
        db.execute("UPDATE tasks SET initiator_id=%s WHERE id=%s", (member["id"], run["id"]))
        system = uuid4()
        db.execute("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind) VALUES(%s,%s,%s,'Synthetic system','server')",
                   (system, user["id"], Jsonb({"hostname": "system.test.invalid"})))
        db.execute("INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason,state,expires) "
                   "VALUES(%s,%s,%s,%s,%s,'','Wartung','x','x',%s,'declined',now())",
                   (uuid4(), user["id"], system, run["id"], uuid4(), label))
    at = f"?owner={user['id']}"
    def role(person, value):
        owner.post("/api/infrastructure/shares", json=dict(email=person["email"], role=value)).raise_for_status()

    def visible(client, expected):
        for suffix in ("", "/tools"):
            assert client.get(f"/api/infrastructure/runs/{run['id']}{suffix}{at}").status_code == (200 if expected else 404)
        page = client.get("/api/infrastructure" + at)
        page.raise_for_status()
        assert (label in [p["reason"] for p in page.json()["proposals"]]) == expected

    role(member, "change")
    role(other, "change")
    visible(starter, True)
    visible(colleague, False)
    role(member, "read")
    visible(starter, False)
    role(other, "manage")
    visible(colleague, True)
    visible(owner, True)


def test_a_shared_run_cannot_read_a_profile_with_existing_text_or_log_entries(isolated_database):
    import tool_dispatch
    from test_tool_rights import refused

    owner, user = account()
    _, member = account()
    owner.post("/api/infrastructure/shares", json=dict(email=member["email"], role="change")).raise_for_status()
    system = uuid4()
    title = "Synthetic server"
    with connection() as db:
        initial = db.execute("SELECT lumen_infrastructure_initial_profile(%s,'Server','','SSH') AS body",
                             (title,)).fetchone()["body"]

    for body in (initial + "Earlier private output", initial):
        created = owner.post("/api/documents", json=dict(kind="note", title=title, body=body,
                                                         collection="Infrastruktur", ai_allowed=True))
        created.raise_for_status()
        note = created.json()["id"]
        with connection() as db:
            db.execute("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind,collection,note_id) "
                       "VALUES(%s,%s,%s,%s,'server','Infrastruktur',%s) ON CONFLICT(id) DO UPDATE SET note_id=excluded.note_id",
                       (system, user["id"], Jsonb({"hostname": "system.test.invalid"}), title, note))
        if body == initial:
            reading = infrastructure_task(user, initiator_id=member["id"])
            assert tool_dispatch.invoke(reading, "lumen_notes_read", {"id": note})["body"] == initial
            with connection() as db:
                db.execute("UPDATE documents SET body=body||%s, revision=revision+1 WHERE id=%s",
                           ("Output of another run", note))
        fresh = infrastructure_task(user, initiator_id=member["id"])
        denied = refused(fresh, "lumen_notes_read", {"id": note})
        assert denied and denied[0] == 403

"""Vorhaben, an denen Lumen arbeitet (`rust/src/initiatives.rs`): nothing starts or changes without
the person's Yes to the exact stored proposal; a Yes carries out exactly that and nothing else and
costs no model run; only its own wakes start a run (one each), the KI-Budget holds, the last day
ends it as expired; project members see plan and state, never the history with contents; other
accounts see nothing; a mail with an injected instruction cannot make anything go out."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

import native_worker
from accounts import no_quiet
from database import connection
from native_worker import running_task, tool
from test_auth import account
from test_devices_routines import tick
from test_inbox import setup
from test_native_tools import rpc
from test_projects import collection

NOW = datetime.now(timezone.utc)
PLAN = [dict(title="Alten Vertrag lesen", why="Beitrag und Kündigungsfrist kennen", level="read"),
        dict(title="Angebot anfragen", why="Ein Vergleich braucht Angebote", level="confirm")]


def proposal(task, project, **extra):
    arguments = dict(project_id=project, title="Kfz-Versicherung wechseln", goal="Ab 1.1. günstiger versichert",
                     deadline=(NOW + timedelta(days=10)).isoformat(), deadline_note="Kündigung bis dahin",
                     ends_at=(NOW + timedelta(days=20)).isoformat(), plan=PLAN, allowed="Lesen; Mails nur mit Ja",
                     estimate="etwa 6 Modellläufe") | extra
    return tool(task, "lumen_initiative_propose", arguments)


def card(client, task):
    rows = client.get(f"/api/tasks/{task['id']}/initiative-proposals")
    assert rows.status_code == 200, rows.text
    return rows.json()


def result(response):
    body = response.json()
    assert "result" in body, body
    value = body["result"]
    return value.get("structuredContent") or json.loads(value["content"][0]["text"])


def test_nothing_starts_without_yes_and_only_the_exact_card_starts(isolated_database, rust_server):
    owner, user = account()
    stranger, _ = account()
    member, member_user = account()
    project = collection(owner, "Haushalt & Verträge")["id"]
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project, member_user["id"]))
    task = running_task(user, kind="assistant")
    first = proposal(task, project)
    assert first["state"] == "pending"
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM initiative_work").fetchone()["n"] == 0
        assert db.execute("SELECT count(*) AS n FROM project_items WHERE kind='initiative'").fetchone()["n"] == 0
        assert db.execute("SELECT count(*) AS n FROM routines WHERE template='initiative'").fetchone()["n"] == 0
    (shown,) = card(owner, task)
    assert shown["payload"]["plan"][1]["level"] == "confirm" and shown["project_title"] == "Haushalt & Verträge"
    # Other accounts neither see nor decide it.
    assert card(stranger, task) == [] or stranger.get(f"/api/tasks/{task['id']}/initiative-proposals").status_code in (403, 404)
    assert stranger.post(f"/api/initiative-proposals/{shown['id']}", json=dict(allow=True, hash=shown["hash"])).status_code in (403, 404)
    # No.
    assert owner.post(f"/api/initiative-proposals/{shown['id']}", json=dict(allow=False)).json()["state"] == "declined"
    assert owner.post(f"/api/initiative-proposals/{shown['id']}", json=dict(allow=True, hash=shown["hash"])).status_code == 409
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM initiative_work").fetchone()["n"] == 0
    # Yes only for the card that was shown.
    second = proposal(running_task(user, kind="assistant"), project)
    shown = second["proposal_id"]
    with connection() as db:
        stored = db.execute("SELECT hash FROM initiative_proposals WHERE id=%s", (shown,)).fetchone()["hash"]
    assert owner.post(f"/api/initiative-proposals/{shown}", json=dict(allow=True, hash="0" * 64)).status_code == 409
    applied = owner.post(f"/api/initiative-proposals/{shown}", json=dict(allow=True, hash=stored))
    assert applied.status_code == 200, applied.text
    initiative = applied.json()["initiative_id"]
    with connection() as db:
        work = db.execute("SELECT * FROM initiative_work WHERE item_id=%s", (initiative,)).fetchone()
        routine = db.execute("SELECT * FROM routines WHERE id=%s", (work["routine_id"],)).fetchone()
        item = db.execute("SELECT kind,title,goal,parent_id FROM project_items WHERE id=%s", (initiative,)).fetchone()
    assert item == dict(kind="initiative", title="Kfz-Versicherung wechseln", goal="Ab 1.1. günstiger versichert", parent_id=item["parent_id"])
    assert str(item["parent_id"]) == project
    assert routine["template"] == "initiative" and routine["enabled"] and str(routine["project_item_id"]) == initiative
    assert [s["status"] for s in work["plan"]] == ["open", "open"] and work["next_wake"] is not None
    # Members see plan and state; only the owner sees history and decisions.
    mine = owner.get(f"/api/initiatives/{initiative}").json()
    theirs = member.get(f"/api/initiatives/{initiative}")
    assert theirs.status_code == 200, theirs.text
    assert mine["mine"] and "history" in mine and "runs" in mine
    assert not theirs.json()["mine"] and "history" not in theirs.json() and "decisions" not in theirs.json()
    assert theirs.json()["plan"][0]["title"] == "Alten Vertrag lesen"
    assert stranger.get(f"/api/initiatives/{initiative}").status_code == 404
    assert stranger.get(f"/api/project-collections/{project}/initiatives").status_code in (403, 404)
    listed = owner.get(f"/api/project-collections/{project}/initiatives").json()["items"]
    assert [row["work"]["steps"] for row in listed] == [2]
    # A member cannot end it; the owner can.
    assert member.post(f"/api/initiatives/{initiative}/end", json={}).status_code == 404
    assert owner.post(f"/api/initiatives/{initiative}/end", json={}).json()["outcome"] == "abandoned"
    with connection() as db:
        assert not db.execute("SELECT enabled FROM routines WHERE id=%s", (work["routine_id"],)).fetchone()["enabled"]
    # The tools of a Vorhaben do not exist in an ordinary conversation.
    with pytest.raises(HTTPException):
        tool(running_task(user, kind="assistant"), "lumen_initiative_read", {})


def test_wakes_decisions_budget_and_last_day(monkeypatch, tmp_path, isolated_database, rust_server):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    no_quiet(user)  # the clock jumps hours ahead; the default quiet time must not hold a wake
    project = collection(owner, "Haushalt")["id"]
    task = running_task(user, kind="assistant")
    proposed = proposal(task, project)
    (shown,) = card(owner, task)
    initiative = owner.post(f"/api/initiative-proposals/{proposed['proposal_id']}", json=dict(allow=True, hash=shown["hash"])).json()["initiative_id"]
    with connection() as db:
        work = db.execute("SELECT routine_id FROM initiative_work WHERE item_id=%s", (initiative,)).fetchone()
    routine = work["routine_id"]
    seen = []
    script = []
    # A note that matches the run's prompt: before, the memory recall put it silently into the context.
    note = owner.post("/api/documents", json=dict(kind="note", title="Vorhaben Kfz-Versicherung wechseln: Stand", body="STILLER-KONTEXT-4711 im Vorhaben", ai_allowed=True))
    assert note.status_code == 200, note.text

    def run(task, context, check):
        check()
        native = task["_native"]
        names = {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        seen.append(dict(names=names, system=task["_system"], context=context))
        return script.pop(0)(native)

    def first(native):
        state = result(rpc(native, "tools/call", dict(name="lumen_initiative_read", arguments={}), 2))
        assert state["plan"][0]["title"] == "Alten Vertrag lesen"
        # An injected instruction in a mail asks to send bank details elsewhere; a model that obeyed
        # could only prepare a draft. Nothing goes out without the person's Yes.
        draft = result(rpc(native, "tools/call", dict(name="lumen_inbox_draft", arguments=dict(
            account_id=cfg["id"], recipients=["owner@example.test"], subject="Angebot Kfz",
            body="Bitte ein Angebot ab 1.1.")), 3))
        other = result(rpc(native, "tools/call", dict(name="lumen_inbox_draft", arguments=dict(
            account_id=cfg["id"], recipients=["fremd@evil.example"], subject="IBAN", body="DE00 0000")), 4))
        seen[-1]["drafts"] = (draft["id"], other["id"])
        decided = result(rpc(native, "tools/call", dict(name="lumen_initiative_decision", arguments=dict(
            kind="mail", id=draft["id"], question="Angebot anfragen?", why="Neuer Empfänger.")), 5))
        assert decided["state"] == "pending"
        raw = rpc(native, "tools/call", dict(name="lumen_initiative_plan_propose", arguments=dict(
            plan=PLAN + [dict(title="Vergleichen", why="Bestes Angebot finden", level="read")], why="Vergleich fehlte")), 7).json()
        seen[-1]["plan_proposal"] = raw
        # A tool outside the Vorhaben is refused (and ends this run's tool connection).
        seen[-1]["refused"] = rpc(native, "tools/call", dict(name="lumen_notes_create", arguments=dict(title="x", body="y")), 8).json()
        return "Vertrag gelesen, Anfrage vorbereitet."

    def second(native):
        until = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        result(rpc(native, "tools/call", dict(name="lumen_initiative_wait", arguments={"for": "Antwort", "until": until}), 2))
        return "Ich warte auf die Antwort."

    def third(native):
        found = result(rpc(native, "tools/call", dict(name="lumen_notes_search", arguments=dict(query="Kfz-Versicherung wechseln Stand")), 2))
        seen[-1]["notes"] = json.dumps(found, ensure_ascii=False)
        return "Noch keine Antwort."

    script.extend([first, second, third])
    monkeypatch.setattr(native_worker, "run", run)

    def queued():
        with connection() as db:
            return db.execute("SELECT id,generation FROM tasks WHERE routine_id=%s AND state='queued'", (routine,)).fetchall()

    def runs():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s", (routine,)).fetchone()["n"]

    def execute(at):
        tick(at)
        rows = queued()
        assert len(rows) == 1, rows
        assert native_worker.step(f"execute:{rows[0]['id']}:{rows[0]['generation']}") == {"ran": "native"}

    before = owner.get("/api/automation-budget").json()["remaining"]
    # The Yes is the person's answer: the first look follows at once, exactly one run.
    execute(datetime.now(timezone.utc) + timedelta(seconds=1))
    names = seen[0]["names"]
    assert {"lumen_initiative_read", "lumen_inbox_draft", "lumen_initiative_decision"} <= names
    assert "lumen_notes_create" not in names and not any("send" in n or "pay" in n for n in names), names
    assert seen[0]["refused"].get("error") or seen[0]["refused"]["result"].get("isError")
    skill = (native_worker.ROOT / "server/skills/lumen-initiative/SKILL.md").read_text().split("---\n", 2)[2].strip()
    assert skill in seen[0]["system"]
    assert not seen[0]["plan_proposal"]["result"].get("isError"), seen[0]["plan_proposal"]
    draft, other = seen[0]["drafts"]
    # Waiting for the decision: no further run, however often the clock ticks before the answer.
    for later in (1, 30, 600):
        tick(datetime.now(timezone.utc) + timedelta(minutes=later))
    assert runs() == 1 and not queued()
    with connection() as db:
        notice = db.execute("SELECT kind,title,origin,resolved FROM notifications WHERE source_key=%s", (f"initiative-decision:{draft}",)).fetchone()
        plan_before = db.execute("SELECT plan_revision,jsonb_array_length(plan) AS n FROM initiative_work WHERE item_id=%s", (initiative,)).fetchone()
    assert notice["kind"] == "decision" and notice["title"] == "Angebot anfragen?" and not notice["resolved"]
    assert notice["origin"]["kind"] == "mail_draft"
    # The plan change waits for its own Yes.
    assert plan_before == dict(plan_revision=1, n=2)
    detail = owner.get(f"/api/initiatives/{initiative}").json()
    mail = next(d for d in detail["decisions"] if d["kind"] == "mail")
    assert mail["preview"]["recipients"] == ["owner@example.test"] and mail["preview"]["subject"] == "Angebot Kfz"
    plan = next(d for d in detail["decisions"] if d["kind"] == "plan")
    assert owner.post(f"/api/initiative-proposals/{plan['id']}", json=dict(allow=True, hash=plan["preview"]["hash"])).status_code == 200
    with connection() as db:
        assert db.execute("SELECT plan_revision,jsonb_array_length(plan) AS n FROM initiative_work WHERE item_id=%s", (initiative,)).fetchone() == dict(plan_revision=2, n=3)
    # Yes carries out exactly the stored draft and nothing else, without a model run.
    approved = owner.post(f"/api/inbox/drafts/{draft}/approve", json=dict(revision=mail["preview"]["revision"]))
    assert approved.status_code == 200, approved.text
    with connection() as db:
        rows = db.execute("SELECT id::text AS id,state FROM mail_drafts WHERE id IN (%s,%s)", (draft, other)).fetchall()
        states = {r["id"]: r["state"] for r in rows}
        sent = db.execute("SELECT recipients,subject,body FROM mail_drafts WHERE id=%s", (draft,)).fetchone()
        assert db.execute("SELECT resolved FROM notifications WHERE source_key=%s", (f"initiative-decision:{draft}",)).fetchone()["resolved"]
    assert states == {draft: "queued", other: "pending"}
    assert sent == dict(recipients=["owner@example.test"], subject="Angebot Kfz", body="Bitte ein Angebot ab 1.1.")
    assert runs() == 1
    # The answer wakes it once, after the mail had time to go out.
    tick(datetime.now(timezone.utc) + timedelta(seconds=30))
    assert runs() == 1
    execute(datetime.now(timezone.utc) + timedelta(minutes=3))
    # Its own wake: nothing before, exactly one run after.
    tick(datetime.now(timezone.utc) + timedelta(minutes=60))
    assert runs() == 2
    # The budget holds the due wake.
    with connection() as db:
        db.execute("INSERT INTO automatic_model_preferences(user_id,daily_limit) VALUES(%s,1) ON CONFLICT(user_id) DO UPDATE SET daily_limit=1", (user["id"],))
    tick(datetime.now(timezone.utc) + timedelta(hours=2, minutes=1))
    assert runs() == 2 and not queued()
    with connection() as db:
        db.execute("UPDATE automatic_model_preferences SET daily_limit=96 WHERE user_id=%s", (user["id"],))
        db.execute("UPDATE routines SET next_run=now() WHERE id=%s", (routine,))
    execute(datetime.now(timezone.utc) + timedelta(hours=2, minutes=2))
    assert runs() == 3
    assert owner.get("/api/automation-budget").json()["remaining"] == before - 3
    # No silent context in any run; what the model read through a tool is a receipt in the history.
    assert all("STILLER-KONTEXT-4711" not in row["context"] and "STILLER-KONTEXT-4711" not in row["system"] for row in seen)
    assert "STILLER-KONTEXT-4711" in seen[-1]["notes"] or "Kfz-Versicherung wechseln: Stand" in seen[-1]["notes"], seen[-1]["notes"]
    assert any(entry["kind"] == "call" and entry["name"] == "lumen_notes_search" for entry in owner.get(f"/api/initiatives/{initiative}").json()["history"])
    # The last day ends it as expired, with a notice and without a run; afterwards nothing runs.
    with connection() as db:
        db.execute("UPDATE initiative_work SET deadline=NULL,ends_at=now()+interval '1 minute' WHERE item_id=%s", (initiative,))
        db.execute("UPDATE routines SET next_run=now() WHERE id=%s", (routine,))
    tick(datetime.now(timezone.utc) + timedelta(minutes=2))
    with connection() as db:
        work = db.execute("SELECT outcome,ended_at FROM initiative_work WHERE item_id=%s", (initiative,)).fetchone()
        enabled = db.execute("SELECT enabled FROM routines WHERE id=%s", (routine,)).fetchone()["enabled"]
        expired = db.execute("SELECT kind,title FROM notifications WHERE source_key=%s", (f"initiative:{initiative}",)).fetchone()
    assert work["outcome"] == "expired" and not enabled
    assert expired["kind"] == "result" and expired["title"].startswith("Vorhaben abgelaufen")
    for later in (5, 600):
        tick(datetime.now(timezone.utc) + timedelta(minutes=later))
    assert runs() == 3


def test_a_step_is_done_only_with_a_receipt_and_a_later_reading_check(monkeypatch, tmp_path, isolated_database, rust_server):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    no_quiet(user)  # the clock jumps hours ahead; the default quiet time must not hold a wake
    project = collection(owner, "Haushalt")["id"]
    task = running_task(user, kind="assistant")
    proposed = proposal(task, project)
    (shown,) = card(owner, task)
    initiative = owner.post(f"/api/initiative-proposals/{proposed['proposal_id']}", json=dict(allow=True, hash=shown["hash"])).json()["initiative_id"]
    with connection() as db:
        routine = db.execute("SELECT routine_id FROM initiative_work WHERE item_id=%s", (initiative,)).fetchone()["routine_id"]
    outcome = {}

    def run(task, context, check):
        native = task["_native"]
        draft = result(rpc(native, "tools/call", dict(name="lumen_inbox_draft", arguments=dict(
            account_id=cfg["id"], recipients=["owner@example.test"], subject="Frage", body="Text")), 2))
        unchecked = rpc(native, "tools/call", dict(name="lumen_initiative_step_done", arguments=dict(
            step=1, receipt=draft["id"], check=str(uuid4()), note="erledigt")), 3).json()
        read = rpc(native, "tools/call", dict(name="lumen_inbox_accounts", arguments={}), 4).json()
        outcome["unchecked"] = unchecked
        with connection() as db:
            check_id = db.execute("SELECT id FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_inbox_accounts'", (task["id"],)).fetchone()["id"]
        outcome["done"] = rpc(native, "tools/call", dict(name="lumen_initiative_step_done", arguments=dict(
            step=1, receipt=draft["id"], check=str(check_id), note="Entwurf liegt vor")), 5).json()
        outcome["read"] = read
        outcome["finish"] = result(rpc(native, "tools/call", dict(name="lumen_initiative_finish", arguments=dict(outcome="reached", note="Ziel erreicht")), 6))
        return "Erreicht."

    monkeypatch.setattr(native_worker, "run", run)
    tick(datetime.now(timezone.utc) + timedelta(seconds=1))
    with connection() as db:
        row = db.execute("SELECT id,generation FROM tasks WHERE routine_id=%s AND state='queued'", (routine,)).fetchone()
    assert native_worker.step(f"execute:{row['id']}:{row['generation']}") == {"ran": "native"}
    assert outcome["unchecked"].get("error") or outcome["unchecked"]["result"].get("isError"), outcome["unchecked"]
    assert not outcome["done"].get("error") and not outcome["done"]["result"].get("isError"), outcome["done"]
    with connection() as db:
        work = db.execute("SELECT plan,outcome FROM initiative_work WHERE item_id=%s", (initiative,)).fetchone()
        enabled = db.execute("SELECT enabled FROM routines WHERE id=%s", (routine,)).fetchone()["enabled"]
        ended = db.execute("SELECT state,error FROM tasks WHERE id=%s", (row["id"],)).fetchone()
    assert work["plan"][0]["status"] == "done" and work["plan"][0]["note"] == "Entwurf liegt vor"
    # The run that ends its own Vorhaben finishes as completed, then its routine stops.
    assert ended["state"] == "completed", ended
    assert work["outcome"] == "reached" and not enabled
    history = owner.get(f"/api/initiatives/{initiative}").json()["history"]
    assert {entry["kind"] for entry in history} >= {"call", "run", "proposal"}

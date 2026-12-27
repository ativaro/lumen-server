"""`lumen_news_since` (`rust/src/news.rs`): per area, what its source holds for the caller only,
from a correct moment (24 hours ago unless asked otherwise), in the zone of Lumen Notification;
what got done, what waits for a decision and what comes tomorrow. Read-only, own data only."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4, uuid5

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from accounts import quiet_time
from database import connection
from native_worker import running_task, tool
from test_account_sync import share
from test_auth import account
from test_inbox import setup
from test_project_checklist import edit, task as project_task
from test_projects import collection

TODAY = datetime.now(timezone.utc).date()


def news(task, **arguments):
    return tool(task, "lumen_news_since", {"timezone": "UTC", **arguments})


def mail(db, user, account_id, uid, subject, created, verdict=None):
    """A message state as the mail watcher leaves it, and the stored verdict of the mail check."""
    identity = uuid5(account_id, f"INBOX:1:{uid}")
    db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,created) VALUES(%s,%s,%s,'INBOX',1,%s,%s,%s)",
               (identity, user["id"], account_id, uid, Jsonb({"subject": subject, "sender": f"{uid}@example.test"}), created))
    if verdict is not None:
        check = running_task(user)
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (json.dumps(verdict), check["id"]))
        db.execute("INSERT INTO inbox_mail_analyses(id,owner_id,message_id,task_id,purpose,automatic) VALUES(%s,%s,%s,%s,'summary',true)",
                   (uuid4(), user["id"], identity, check["id"]))


def system(db, user, name):
    """A system of the Infrastruktur app as its owner entered it, with no host behind it."""
    identity = uuid4()
    db.execute("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind) VALUES(%s,%s,%s,%s,'server')", (identity, user["id"], Jsonb({"hostname": name}), name))
    return identity


def infra_run(db, user, system_id, state="completed", result="", error="", assessed=True, systems=(), **fields):
    """A finished run of the Infrastruktur app on one system, or on the several its request names."""
    run = running_task(user, **fields)
    db.execute("UPDATE tasks SET state=%s,result=%s,error=%s WHERE id=%s", (state, result, error, run["id"]))
    db.execute("INSERT INTO infrastructure_tasks(task_id,user_id,system_id,systems) VALUES(%s,%s,%s,%s)", (run["id"], user["id"], system_id, list(systems)))
    if assessed:
        db.execute("INSERT INTO infrastructure_assessed(task_id,user_id,system_id) VALUES(%s,%s,%s)", (run["id"], user["id"], system_id))
    return run["id"]


def metric(db, user, system_id, name, value, read="number", before=None, breach=None):
    """A Messwert with its latest value as the server keeps it, and a value read 30 hours ago."""
    identity, now = uuid4(), datetime.now(timezone.utc)
    db.execute("INSERT INTO infrastructure_metrics(id,user_id,system_id,name,command,pick,last,breach) VALUES(%s,%s,%s,%s,'cat /srv/wert',%s,%s,%s)",
               (identity, user["id"], system_id, name, Jsonb({"read": read}), Jsonb({"value": value, "at": now.isoformat()}), breach and Jsonb(breach)))
    if before is not None:
        db.execute("INSERT INTO infrastructure_samples(metric_id,user_id,span,at,value,low,high) VALUES(%s,%s,'raw',%s,%s,%s,%s)",
                   (identity, user["id"], now - timedelta(hours=30), before, before, before))


def plan(db, user, system_id, guide, expires, state="pending", started=None, kind="changes"):
    """A plan of Lumen for one system, as the app stores it."""
    run = running_task(user)
    db.execute("INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason,state,expires,started,steps) "
               "VALUES(%s,%s,%s,%s,%s,'',%s,'systemctl restart smbd','systemctl restart smbd','Der Dienst antwortet nicht.',%s,%s,%s,%s)",
               (uuid4(), user["id"], system_id, run["id"], uuid4(), guide, state, expires, started, Jsonb([{"kind": kind}])))


def act(db, user, title, state, asked):
    db.execute("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state,decided) VALUES(%s,%s,'note','notes',%s,%s,%s,%s,%s,now())",
               (uuid4(), user["id"], title, Jsonb(["Mail von 11:31"]), Jsonb({"title": title}), asked, state))


def notice(db, user, title, kind, resolved=False):
    db.execute("INSERT INTO notifications(user_id,data_owner,title,kind,resolved) VALUES(%s,%s,%s,%s,%s)",
               (user["id"], user["data_owner"], title, kind, resolved))


def test_each_area_holds_what_its_source_holds_for_the_caller_only(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    stranger_client, stranger = account()
    now = datetime.now(timezone.utc)
    with connection() as db:
        account_id = db.execute("SELECT id FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()["id"]
        mail(db, user, account_id, 1, "Zählertausch am Donnerstag", now, dict(notify=True, title="Hausverwaltung fragt nach Termin", summary="Bitte bis Mittwoch bestätigen."))
        mail(db, user, account_id, 2, "Newsletter November", now, dict(notify=False, title="", summary=""))
        mail(db, user, account_id, 3, "Ungeprüft", now)
        mail(db, user, account_id, 4, "Alt", now - timedelta(days=3), dict(notify=True, title="Alt", summary="Alt"))
    calendar = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Privat")).json()["id"]
    day = TODAY.isoformat()
    for title, start, end in (("Abstimmung", "09:00", "10:00"), ("Zahnarzt", "09:30", "10:30"), ("Einkauf", "14:00", "15:00")):
        event = dict(id=str(uuid4()), title=title, start=f"{day}T{start}:00Z", end=f"{day}T{end}:00Z")
        assert owner.post(f"/api/calendar/local/{calendar}/events", json=event).status_code == 200
    tomorrow = (TODAY + timedelta(days=1)).isoformat()
    owner.post(f"/api/calendar/local/{calendar}/events", json=dict(id=str(uuid4()), title="Morgen", start=f"{tomorrow}T09:00:00Z", end=f"{tomorrow}T10:00:00Z")).raise_for_status()
    foreign = stranger_client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Fremd")).json()["id"]
    stranger_client.post(f"/api/calendar/local/{foreign}/events", json=dict(id=str(uuid4()), title="Fremder Termin", start=f"{day}T09:00:00Z", end=f"{day}T10:00:00Z")).raise_for_status()
    project = collection(owner, "Umzug")["id"]
    due = project_task(owner, project, "Kfz-Versicherung vergleichen")
    edit(owner, project, due, due=day).raise_for_status()
    project_task(owner, project, "Ohne Frist")
    theirs = collection(stranger_client, "Fremdes Projekt")["id"]
    edit(stranger_client, theirs, project_task(stranger_client, theirs, "Fremde Aufgabe"), due=day).raise_for_status()
    owner.post("/api/documents", json=dict(kind="note", title="Einkauf", body="Milch", ai_allowed=True)).raise_for_status()
    owner.post("/api/documents", json=dict(kind="note", title="Geheim", body="nicht für Lumen", ai_allowed=False)).raise_for_status()
    stranger_client.post("/api/documents", json=dict(kind="note", title="Fremde Notiz", body="x", ai_allowed=True)).raise_for_status()
    with connection() as db:
        system(db, user, "nas-01")
        for person, title in ((user, "Speicher wird knapp"), (stranger, "Fremder Befund")):
            check = running_task(person)
            db.execute("INSERT INTO infrastructure_findings(id,user_id,task_id,kind,area,severity,title,body) VALUES(%s,%s,%s,'finding','storage','important',%s,'Noch 5 %% frei')",
                       (uuid4(), person["id"], check["id"], title))
        check = running_task(user)
        db.execute("INSERT INTO infrastructure_findings(id,user_id,task_id,kind,area,severity,title,body) VALUES(%s,%s,%s,'finding','storage','info','Geprüft und in Ordnung','')",
                   (uuid4(), user["id"], check["id"]))
        failed = running_task(user, title="Eigener Auftrag")
        db.execute("UPDATE tasks SET state='failed',error='Das Modell war nicht erreichbar.' WHERE id=%s", (failed["id"],))
        other = running_task(stranger, title="Fremder Auftrag")
        db.execute("UPDATE tasks SET state='failed',error='Fremder Grund' WHERE id=%s", (other["id"],))

    with connection() as db:
        # Mails of a removed account are not news.
        removed = db.execute("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target,revoked) "
                             "SELECT %s,user_id,data_owner,'Entfernt','alt@example.test','',imap_target,smtp_target,true FROM mail_accounts WHERE id=%s RETURNING id",
                             (uuid4(), account_id)).fetchone()["id"]
        mail(db, user, removed, 9, "Aus entferntem Konto", now, dict(notify=True, title="Entfernt", summary="Entfernt"))
    task = running_task(user)
    overview = news(task)
    assert overview["timezone"] == "UTC" and overview["today"] == day
    areas = overview["areas"]
    assert areas["mail"] == {"count": 3, "needs_reaction": 1}
    assert areas["calendar"] == {"count": 3, "overlaps": 1}
    assert areas["tasks"]["count"] == 1 and areas["notes"]["count"] == 1 and areas["infrastructure"]["count"] == 1
    assert areas["runs"]["count"] == 1 and areas["projects"]["count"] == 1

    mails = news(task, area="mail")["mail"]["items"]
    assert [row["subject"] for row in mails][0] == "Zählertausch am Donnerstag"
    assert mails[0]["needs_reaction"] is True and mails[0]["check_summary"] == "Bitte bis Mittwoch bestätigen."
    verdicts = {row["subject"]: row["needs_reaction"] for row in mails}
    assert verdicts == {"Zählertausch am Donnerstag": True, "Newsletter November": False, "Ungeprüft": None}
    days = news(task, area="calendar")["calendar"]
    assert [row["title"] for row in days["items"]] == ["Abstimmung", "Zahnarzt", "Einkauf"]
    (overlap,) = days["overlaps"]
    assert (overlap["first"], overlap["second"]) == ("Abstimmung", "Zahnarzt")
    assert datetime.fromisoformat(overlap["from"].replace("Z", "+00:00")) == datetime.fromisoformat(f"{day}T09:30:00+00:00")
    assert [row["title"] for row in news(task, area="tasks")["tasks"]["items"]] == ["Kfz-Versicherung vergleichen"]
    assert [row["title"] for row in news(task, area="notes")["notes"]["items"]] == ["Einkauf"]
    (finding,) = news(task, area="infrastructure")["infrastructure"]["items"]
    assert finding["title"] == "Speicher wird knapp" and finding["grade"] == "Wichtig"
    (run,) = news(task, area="runs")["runs"]["items"]
    assert run["title"] == "Eigener Auftrag" and run["error"] == "Das Modell war nicht erreichbar."
    text = json.dumps([news(task, area=name) for name in areas])
    for foreign_text in ("Fremd", "Geheim", "\"Alt\"", "\"Morgen\"", "entferntem"):
        assert foreign_text not in text, foreign_text
    with pytest.raises(HTTPException):
        news(task, area="contacts")


def test_infrastructure_says_what_ran_what_waits_and_what_comes_to_its_owner_only(isolated_database):
    client, user = account()
    stranger_client, stranger = account()
    task = running_task(user)
    # Without a system the news has nothing of the Infrastruktur app.
    assert "infrastructure" not in news(task)["areas"]
    now = datetime.now(timezone.utc)
    reports = {prefix: owner.post("/api/documents", json=dict(kind="note", title=prefix + "Abschlussbericht: Platte voll", body="Bericht", ai_allowed=True)).json()["id"]
               for owner, prefix in ((client, ""), (stranger_client, "fremd-"))}
    with connection() as db:
        for person, prefix in ((user, ""), (stranger, "fremd-")):
            nas, fw = system(db, person, prefix + "nas-01"), system(db, person, prefix + "fw-01")
            # Störfälle: one open, one closed since the moment with its report in Notes, one closed long before.
            report = infra_run(db, person, nas, assessed=False, idempotency_key=f"infrastructure-incident-report:{uuid4()}")
            for title, closed, note in ((prefix + "Mailserver nimmt keine Mails an", None, None), (prefix + "Platte voll", now - timedelta(hours=1), reports[prefix]),
                                        (prefix + "Alter Störfall", now - timedelta(hours=30), None)):
                incident = uuid4()
                db.execute("INSERT INTO infrastructure_incidents(id,user_id,title,state,systems,urgency,opened,closed,note_id,report_task) VALUES(%s,%s,%s,%s,%s,'important',%s,%s,%s,%s)",
                           (incident, person["id"], title, "closed" if closed else "open", [nas], now - timedelta(hours=40), closed, note, note and report))
                db.execute("INSERT INTO infrastructure_incident_entries(incident_id,user_id,at,kind,text) VALUES(%s,%s,%s,'incident','Lumen eröffnet den Störfall.'),(%s,%s,%s,'reads',%s)",
                           (incident, person["id"], now - timedelta(hours=3), incident, person["id"], now - timedelta(hours=2), prefix + "Lumen liest die Warteschlange."))
            infra_run(db, person, nas, assessed=False, result=prefix + "Ereignis gelesen.", idempotency_key=f"infrastructure-event:{nas}:{uuid4()}")
            single = infra_run(db, person, nas, result=prefix + "Alles gelesen.", title=prefix + "Prüfung nas-01")
            infra_run(db, person, None, assessed=False, result=prefix + "fw-01 antwortete nicht.", systems=[nas, fw], idempotency_key=f"infrastructure-schedule:{uuid4()}")
            breach = dict(since=(now - timedelta(hours=2)).isoformat(), value=93.0, threshold=90.0, above=True, urgency="important", task=None)
            metric(db, person, nas, prefix + "Belegt", 93.0, breach=breach)
            metric(db, person, fw, prefix + "Regeln", 87.0, before=86.0)
            metric(db, person, nas, prefix + "Freigabe aktiv", 0.0, read="present", before=1.0)
            metric(db, person, nas, prefix + "Unverändert", 5.0, before=5.0)
            metric(db, person, nas, prefix + "Zertifikat", 12.0, read="until")
            metric(db, person, nas, prefix + "Zertifikat Wurzel", 400.0, read="until")
            metric(db, person, nas, prefix + "Sicherung", 30.0, read="since")
            db.execute("INSERT INTO infrastructure_objects(id,user_id,system_id,area,kind,name,due) VALUES(%s,%s,%s,'security','Lizenz',%s,%s)",
                       (uuid4(), person["id"], nas, prefix + "Wartungsvertrag", TODAY + timedelta(days=10)))
            plan(db, person, nas, prefix + "Dienst neu starten", now + timedelta(minutes=10))
            plan(db, person, fw, prefix + "Regel entfernen", now - timedelta(minutes=5))
            # The plan Lumen carried out on nas-01 explains the change of its state there.
            plan(db, person, nas, prefix + "Freigabe schließen", now - timedelta(hours=1), state="completed", started=now - timedelta(hours=2))
            # A plan that only read on fw-01 explains nothing there.
            plan(db, person, fw, prefix + "Protokoll ansehen", now - timedelta(hours=1), state="completed", started=now - timedelta(hours=2), kind="reads")
            # What the last check of nas-01 found; it holds until the next one.
            db.execute("INSERT INTO infrastructure_findings(id,user_id,system_id,task_id,kind,area,severity,title,body,created) VALUES(%s,%s,%s,%s,'finding','storage','important',%s,'Noch 7 %% frei',clock_timestamp())",
                       (uuid4(), person["id"], nas, single, prefix + "Speicher wird knapp"))
    overview = news(task)["areas"]["infrastructure"]
    infra = news(task, area="infrastructure")["infrastructure"]
    incidents = {row["title"]: row for row in infra["incidents"]["items"]}
    assert set(incidents) == {"Mailserver nimmt keine Mails an", "Platte voll"} and infra["incidents"]["items"][0]["state"] == "open"
    opened, closed = incidents["Mailserver nimmt keine Mails an"], incidents["Platte voll"]
    assert (opened["urgency"], opened["systems"], opened["latest"]["text"], opened["report"]) == ("Wichtig", ["nas-01"], "Lumen liest die Warteschlange.", None)
    assert (closed["state"], closed["report"], closed["report_run"]) == ("closed", "Abschlussbericht: Platte voll", "completed")
    runs = {row["started_by"]: row for row in infra["runs"]["items"]}
    assert set(runs) == {"person", "event", "report", "schedule"}
    assert (runs["person"]["system"], runs["person"]["state"], runs["person"]["result"]) == ("nas-01", "completed", "Alles gelesen.")
    assert runs["event"]["result"] == "Ereignis gelesen."
    # A run over several systems names them.
    assert (runs["schedule"]["system"], sorted(runs["schedule"]["systems"]), runs["schedule"]["result"]) == (None, ["fw-01", "nas-01"], "fw-01 antwortete nicht.")
    assert "rounds" not in infra
    (beyond,) = infra["breaches"]["items"]
    assert (beyond["metric"], beyond["system"], beyond["value"], beyond["threshold"], beyond["urgency"], beyond["holds"]) == ("Belegt", "nas-01", 93.0, 90.0, "Wichtig", True)
    plans = {row["plan"]: row for row in infra["plans"]["items"]}
    assert plans["Dienst neu starten"]["waits_for_yes"] is True and plans["Dienst neu starten"]["state"] == "pending"
    assert plans["Regel entfernen"]["state"] == "expired" and not plans["Regel entfernen"]["waits_for_yes"]
    assert plans["Freigabe schließen"]["state"] == "completed" and infra["plans"]["items"][0]["plan"] == "Dienst neu starten"
    changed = {row["metric"]: (row["system"], row["before"], row["now"], row["lumen_changed"]) for row in infra["changed"]["items"]}
    assert changed == {"Regeln": ("fw-01", 86.0, 87.0, False), "Freigabe aktiv": ("nas-01", 1.0, 0.0, True)}
    coming = {row.get("metric") or row.get("name"): row for row in infra["coming"]["items"]}
    assert set(coming) == {"Zertifikat", "Sicherung", "Wartungsvertrag"}
    assert (coming["Zertifikat"]["kind"], coming["Zertifikat"]["days_left"]) == ("ends", 12.0)
    assert (coming["Sicherung"]["kind"], coming["Sicherung"]["hours"]) == ("age", 30.0)
    assert (coming["Wartungsvertrag"]["kind"], coming["Wartungsvertrag"]["due"]) == ("due", (TODAY + timedelta(days=10)).isoformat())
    (finding,) = infra["items"]
    assert finding["title"] == "Speicher wird knapp" and finding["grade"] == "Wichtig"
    assert infra["total"] == overview["count"] == 1 + 2 + 4 + 1 + 4 + 2 + 3
    assert "fremd" not in json.dumps(infra).lower()


def test_done_decisions_and_tomorrow_hold_what_the_caller_has_only(isolated_database):
    client, user = account()
    stranger_client, stranger = account()
    tomorrow = (TODAY + timedelta(days=1)).isoformat()
    for owner, prefix in ((client, ""), (stranger_client, "Fremd ")):
        project = collection(owner, prefix + "Umzug")["id"]
        done = project_task(owner, project, prefix + "Kartons bestellt")
        edit(owner, project, done, done=True).raise_for_status()
        due = project_task(owner, project, prefix + "Schlüssel abholen")
        edit(owner, project, due, due=tomorrow).raise_for_status()
        late = project_task(owner, project, prefix + "Nachsendeauftrag")
        edit(owner, project, late, due=TODAY.isoformat()).raise_for_status()
        calendar = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title=prefix + "Privat")).json()["id"]
        for title, day in ((prefix + "Zahnarzt", tomorrow), (prefix + "Heute", TODAY.isoformat())):
            event = dict(id=str(uuid4()), title=title, start=f"{day}T09:30:00Z", end=f"{day}T10:30:00Z")
            assert owner.post(f"/api/calendar/local/{calendar}/events", json=event).status_code == 200
    with connection() as db:
        for person, prefix in ((user, ""), (stranger, "Fremd ")):
            act(db, person, prefix + "Notiz Zählertausch angelegt", "done", False)
            act(db, person, prefix + "Erinnerung Steuer angelegt", "done", True)
            act(db, person, prefix + "Label Rechnung gesetzt", "undone", False)
            act(db, person, prefix + "Vorschlag offen", "proposed", True)
            notice(db, person, prefix + "Termin eintragen?", "decision")
            notice(db, person, prefix + "Welche Adresse?", "question")
            notice(db, person, prefix + "Schon entschieden", "decision", resolved=True)
            notice(db, person, prefix + "Nur ein Ergebnis", "result")
    task = running_task(user)
    overview = news(task)
    assert overview["areas"]["done"] == {"count": 4} and overview["areas"]["decisions"] == {"count": 2}
    done = news(task, area="done")["done"]["items"]
    lumen = {row["title"]: (row["asked"], row["taken_back"]) for row in done if row["kind"] == "lumen"}
    assert lumen == {"Notiz Zählertausch angelegt": (False, False), "Erinnerung Steuer angelegt": (True, False), "Label Rechnung gesetzt": (False, True)}
    assert [row["title"] for row in done if row["kind"] == "task"] == ["Kartons bestellt"]
    waiting = news(task, area="decisions")["decisions"]["items"]
    assert [(row["kind"], row["title"]) for row in waiting] == [("decision", "Termin eintragen?"), ("question", "Welche Adresse?")]
    later = news(task, area="calendar", day="tomorrow")
    assert later["day"] == tomorrow and [row["title"] for row in later["calendar"]["items"]] == ["Zahnarzt"]
    assert [row["title"] for row in news(task, area="calendar")["calendar"]["items"]] == ["Heute"]
    open_ = {row["title"]: (row["due"], row["overdue"]) for row in news(task, area="tasks", day="tomorrow")["tasks"]["items"]}
    assert open_ == {"Nachsendeauftrag": (TODAY.isoformat(), False), "Schlüssel abholen": (tomorrow, False)}
    assert [row["title"] for row in news(task, area="tasks")["tasks"]["items"]] == ["Nachsendeauftrag"]
    text = json.dumps([news(task, area=name, day="tomorrow") for name in overview["areas"]])
    assert "Fremd" not in text
    with pytest.raises(HTTPException):
        news(task, area="calendar", day="yesterday")


def test_moment_defaults_to_24_hours_and_the_zone_to_the_one_of_lumen_notification(isolated_database):
    client, user = account()
    task = running_task(user)
    empty = news(task)
    assert all(entry["count"] == 0 for entry in empty["areas"].values()), empty
    since = datetime.fromisoformat(empty["since"].replace("Z", "+00:00"))
    assert timedelta(hours=23, minutes=59) < datetime.now(timezone.utc) - since < timedelta(hours=24, minutes=1)
    moment = (datetime.now(timezone.utc) - timedelta(hours=5)).replace(microsecond=0)
    assert datetime.fromisoformat(news(task, since=moment.isoformat())["since"].replace("Z", "+00:00")) == moment
    quiet_time(user, 22, 7, "Europe/Zurich")
    assert tool(running_task(user), "lumen_news_since", {})["timezone"] == "Europe/Zurich"
    for wrong in ((datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), (datetime.now(timezone.utc) - timedelta(days=32)).isoformat()):
        with pytest.raises(HTTPException):
            news(task, since=wrong)


def test_a_shared_conversation_reads_no_news(isolated_database):
    _, user = account()
    _, member = account()
    shared = running_task(user, data_owner=share(user, member, "editor"))
    with pytest.raises(HTTPException):
        news(shared)

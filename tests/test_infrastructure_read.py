"""`lumen_infrastructure_read`: an overview a run sees whole, and every system and proposal whole on request.

The records are written straight into the tables: what is read is at stake here, not how it came to be there.
"""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import connection
from test_auth import account

READ = "lumen_infrastructure_read"
# What the model sees of one result at once (`tool_dispatch::RESULT_LIMIT`), in characters of compact JSON.
SEEN_AT_ONCE = 16_000
ASPECTS = ("stability", "performance", "security")


def steps(number):
    output = 'Zeile "eins"\nZeile zwei ' * 30
    return [dict(kind="reads" if step != 2 else "changes", command=f"systemctl status dienst-{number}", hash="", line=f"systemctl status dienst-{number}",
                 guide="Wartung", state="waiting", detail="", output=output[:600], role="", free=False, source="") for step in range(5)]


def bestand(user, task, systems, proposals, waiting, notes=0):
    """`systems` systems, every fifth in a bad state, and `proposals` proposals of them, the first `waiting` open and
    the others done. What belongs to no system stands beside them."""
    ids, made = [uuid4() for _ in range(systems)], []
    with connection() as db:
        for number, system in enumerate(ids):
            db.execute("""INSERT INTO infrastructure_systems(id,user_id,name,kind,ssh,collection,level,groups,created)
                VALUES(%s,%s,%s,'server',%s,'Infrastruktur','confirm',%s,now()-make_interval(mins=>%s))""",
                       (system, user["id"], f"anwendungsserver-{number:02}.werk.example", Jsonb(dict(access=f"infra-{number}", hostname=f"host-{number}", port=22, user="lesen", fingerprint="SHA256:x")),
                        ["web"] if number % 2 else [], systems - number))
            grade = "important" if number % 5 == 4 else "ok"
            for aspect in ASPECTS:
                db.execute("""INSERT INTO infrastructure_states(id,user_id,system_id,task_id,aspect,grade,summary) VALUES(%s,%s,%s,%s,%s,%s,%s)""",
                           (uuid4(), user["id"], system, task["id"], aspect, grade if aspect == "security" else "ok", "Gelesen und beurteilt."))
            db.execute("""INSERT INTO infrastructure_findings(id,user_id,system_id,task_id,kind,area,severity,title,body,aspect)
                VALUES(%s,%s,%s,%s,'finding','compute',%s,%s,%s,'security')""",
                       (uuid4(), user["id"], system, task["id"], "important" if grade == "important" else "notice", f"Befund an {number}", "Der Text des Befunds. " * 20))
        for number in range(proposals):
            proposal, system = uuid4(), ids[number % systems]
            state = "pending" if number < waiting else ("completed", "failed", "declined")[number % 3]
            db.execute("""INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason,state,steps,created,expires)
                VALUES(%s,%s,%s,%s,%s,'','Wartung','x','x',%s,%s,%s,now()-make_interval(mins=>%s),now()+interval '1 day')""",
                       (proposal, user["id"], system, task["id"], uuid4(), f'Dienst "{number}" neu starten,\nweil er nach dem Update nicht mehr antwortet und die Anmeldung steht. ' * 3,
                        state, Jsonb(steps(number)), number))
            made.append((proposal, system, state))
        db.execute("INSERT INTO infrastructure_findings(id,user_id,task_id,kind,area,severity,title,body) VALUES(%s,%s,%s,'fact','network','info','Ohne System','Ein Satz.')",
                   (uuid4(), user["id"], task["id"]))
        db.execute("INSERT INTO infrastructure_wishes(id,user_id,via,quote,what,asked) VALUES(%s,%s,'conversation','Bitte Drucker prüfen.','Drucker prüfen',now())",
                   (uuid4(), user["id"]))
        db.execute("INSERT INTO infrastructure_thresholds(id,user_id,group_name,metric,above,value,urgency,state) VALUES(%s,%s,'web','Platte',true,90,'important','set')",
                   (uuid4(), user["id"]))
        db.execute("INSERT INTO infrastructure_incidents(id,user_id,title,systems,urgency) VALUES(%s,%s,'Platte voll',%s,'urgent')",
                   (uuid4(), user["id"], ids[:1]))
        db.execute("""INSERT INTO infrastructure_incidents(id,user_id,title,state,systems,urgency,closed)
            VALUES(%s,%s,'Lange her','closed',%s,'notice',now())""", (uuid4(), user["id"], ids[:1]))
    return ids, made


def shown(task, **arguments):
    """What the model reads of a call: the whole answer, or its beginning and where to read on."""
    return tool_dispatch.execute(task, READ, arguments)


def whole(task, **arguments):
    return tool_dispatch.invoke(task, READ, arguments)


def size(value):
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False))


def lean(value, system=None):
    """What a run that asked for one system reads of a row of the page: nothing empty, and not that system's id on it."""
    if isinstance(value, dict):
        fields = {key: lean(held) for key, held in value.items() if key != "system_id" or held != str(system)}
        return {key: held for key, held in fields.items() if held is not None and held not in ("", [], {})}
    return [lean(held) for held in value] if isinstance(value, list) else value


def refused(task, **arguments):
    with pytest.raises(HTTPException) as error:
        whole(task, **arguments)
    return error.value.status_code, error.value.detail


def reading(user):
    return native_worker.running_task(user)


@pytest.mark.parametrize("waiting", [100, 10])
def test_the_overview_is_seen_at_once_with_every_system_and_what_waits_first(isolated_database, waiting):
    client, user = account()
    task = reading(user)
    # Pressed before anything waits: the emergency stop lets what is open expire.
    assert client.post("/api/infrastructure/stop", json={"stopped": True}).status_code == 200
    ids, made = bestand(user, task, 50, 100, waiting)
    with connection() as db:
        db.execute("UPDATE infrastructure_incidents SET systems=%s WHERE title='Platte voll'", (ids[:5],))
        # What else the page lists as needing the person, each beside one that does not.
        for dismissed in (None, "2026-12-01"):
            notice = uuid4()
            db.execute("""INSERT INTO infrastructure_advisories(id,user_id,url,source,read,title,body,severity,affects,dismissed)
                VALUES(%s,%s,%s,'Hersteller',now(),'Lücke','Ein Satz.','important','vor 2',%s)""", (notice, user["id"], f"https://hersteller.example/{notice}", dismissed))
            db.execute("INSERT INTO infrastructure_advisory_systems(id,advisory_id,system_id,user_id,task_id,version) VALUES(%s,%s,%s,%s,%s,'1')",
                       (uuid4(), notice, ids[0], user["id"], task["id"]))
        for group, state in (("web", "proposed"), ("db", "confirmed")):
            db.execute("""INSERT INTO infrastructure_desired(id,user_id,group_name,name,points,state,confirmed)
                VALUES(%s,%s,%s,'Soll','[{"point":"Zeit"}]',%s,CASE WHEN %s='confirmed' THEN now() END)""", (uuid4(), user["id"], group, state, state))
        db.execute("INSERT INTO infrastructure_thresholds(id,user_id,group_name,metric,above,value,urgency,state) VALUES(%s,%s,'web','Last',true,90,'important','proposed')",
                   (uuid4(), user["id"]))
        for number, days in enumerate((-3, 30, 90)):
            db.execute("UPDATE infrastructure_findings SET due=current_date+%s WHERE title=%s", (days, f"Befund an {number}"))
        # A certificate with ten days left, one with a hundred, and a plain number.
        for name, read, value in (("Zertifikat", "until", 10), ("Zertifikat 2", "until", 100), ("Platte", "number", 5)):
            db.execute("INSERT INTO infrastructure_metrics(id,user_id,system_id,name,command,pick,last) VALUES(%s,%s,%s,%s,'cat /srv/wert',%s,%s)",
                       (uuid4(), user["id"], ids[0], name, Jsonb(dict(read=read)), Jsonb(dict(at="2026-12-25T10:00:00Z", value=value))))
        db.execute("UPDATE infrastructure_metrics SET last=last||jsonb_build_object('at',now())")
    # One task for two systems, not approved yet.
    sections = "".join(f"\n## anwendungsserver-{number:02}.werk.example\n- ändert: `systemctl restart web`\n" for number in (0, 1))
    assert client.post("/api/documents", json=dict(kind="note", title="Web neu starten", body="Startet den Webdienst neu.\n" + sections,
                                                   collection="Infrastruktur", ai_allowed=True)).status_code == 200

    seen = shown(task)
    assert "truncated" not in seen, seen["size"]
    assert size(seen) <= SEEN_AT_ONCE and seen["stopped"] is True and seen["access"] == "read_only"
    # Every system has its line, the bad ones first.
    assert {row["id"] for row in seen["systems"]} == {str(system) for system in ids}
    first = seen["systems"][0]
    assert first == dict(id=first["id"], name=first["name"], kind="server", level="confirm", stability="ok", performance="ok", security="important", findings=1)
    assert [row["security"] for row in seen["systems"]] == ["important"] * 10 + ["ok"] * 40
    # „die Webserver“ are those of the group: each line names its groups.
    assert sum(row.get("groups") == ["web"] for row in seen["systems"]) == 25
    # Open proposals before done ones, one line each; where the list is cut, the count says how many there are.
    states = [row["state"] for row in seen["proposals"]]
    assert states == sorted(states, key=lambda state: state != "pending") and states[:10] == ["pending"] * 10
    assert all(set(row) == {"id", "title", "system_id", "state", "at"} and len(row["title"]) <= 81 for row in seen["proposals"])
    assert seen["total"]["proposals"] == 100 and seen["open"]["proposals"] == waiting and len(seen["proposals"]) < 100
    assert seen["total"]["systems"] == 50 and seen["total"]["incidents"] == 2 and seen["open"]["incidents"] == 1
    assert seen["incidents"][0]["title"] == "Platte voll" and seen["total"]["findings"] == 51 and seen["total"]["wishes"] == 1
    assert seen["open"] == dict(proposals=waiting, incidents=1, wishes=1, breaches=0, findings=50, advisories=1, desired=1, thresholds=1, standing=0, tasks=1, deadlines=3)
    assert [row["tasks"] for row in seen["systems"] if "tasks" in row] == [1, 1]
    # A Störfall names three of its systems and says how many there are.
    assert seen["incidents"][0]["systems"] == [str(system) for system in ids[:3]] and seen["incidents"][0]["systems_total"] == 5
    assert "list" in seen["more"] and "system" in seen["more"] and "proposal" in seen["more"]
    assert "findings" not in seen and "notes" not in json.dumps(seen)


def test_every_system_and_proposal_is_read_whole_and_every_section_stays_reachable(isolated_database):
    client, user = account()
    task = reading(user)
    ids, made = bestand(user, task, 50, 100, 30)
    note = client.post("/api/documents", json=dict(kind="note", title="Zustand prüfen", collection="Infrastruktur", ai_allowed=True,
                                                   body="Zweck: Zustand.\n\n## anwendungsserver-00.werk.example\n\n- liest: `uname -s`\n"))
    assert note.status_code == 200, note.text
    page = client.get("/api/infrastructure").json()
    rows = {row["id"]: row for row in page["systems"]}
    assert rows[str(ids[0])]["notes"][0]["commands"], rows[str(ids[0])]["notes"]

    for system in ids:
        answer = whole(task, system=str(system))
        # The system as the page shows it: notes, commands, standard, states, access. Beside it the section it asks for alone.
        row = lean(rows[str(system)], system)
        assert whole(task, system=str(system), list="systems") == dict(access="read_only", stopped=False, systems=[row])
        for note in row.get("notes", []):
            assert note.pop("hash") and note.pop("updated") and note.pop("title") == note["name"]
        assert answer["systems"] == [row] and "more" not in answer
        for key in ("findings", "wishes", "deadlines"):
            own = [lean(row, system) for row in page[key] if row["system_id"] == str(system)]
            assert own == whole(task, system=str(system), list=key)[key], key
            # A Wunsch stands there without its words, which may quote a mail: those come with the list.
            short = [{"id": row["id"], "state": row["state"], "via": row["via"], "sender": row["checked"]["sender"],
                      **({"message_id": row["message_id"]} if "message_id" in row else {})} for row in own] if key == "wishes" else own
            assert answer.get(key, []) == short, key
        # Its proposals in short, also those older than the latest forty of all systems.
        assert {row["id"] for row in answer["proposals"]} == {str(proposal) for proposal, own, _ in made if own == system}
        assert not any("steps" in row for row in answer["proposals"])
        # A Schwelle of a group holds for the systems in it, a Störfall for the systems it names.
        assert [row["metric"] for row in answer.get("thresholds", [])] == (["Platte"] if rows[str(system)]["groups"] else [])
        assert [row["title"] for row in answer.get("incidents", [])] == (["Platte voll", "Lange her"] if system == ids[0] else [])

    listed = {row["id"]: row for row in page["proposals"]}
    for number, (proposal, system, state) in enumerate(made):
        row = whole(task, proposal=str(proposal))["proposal"]
        assert (row["id"], row["system_id"], row["state"], len(row["steps"])) == (str(proposal), str(system), state, 5), number
        assert row["reason"].startswith(f'Dienst "{number}"') and row["steps"][0]["output"]
        if str(proposal) in listed:
            assert row == listed[str(proposal)]

    # A whole section, also what belongs to no system.
    for section in ("findings", "incidents", "events", "desired", "advisories", "wishes", "standing", "thresholds",
                    "deadlines", "inventory", "wake_groups"):
        assert whole(task, list=section)[section] == page[section], section
    assert {row["id"] for row in whole(task, list="systems")["systems"]} == set(rows)
    assert {row["id"] for row in whole(task, list="proposals")["proposals"]} == {str(proposal) for proposal, _, _ in made}
    assert "metrics" in whole(task, list="metrics")
    assert any(row["title"] == "Ohne System" for row in whole(task, list="findings")["findings"])
    # What is asked for comes alone, without the overview around it.
    assert set(whole(task, metrics=str(ids[0]))) == {"access", "stopped", "metrics"}
    assert set(whole(task, search="nichts")) == {"access", "stopped", "parts"}


def test_foreign_and_unknown_ids_read_alike_and_a_shared_bestand_is_read_the_same_way(isolated_database):
    owner, user = account()
    ids, made = bestand(user, reading(user), 2, 3, 3)
    other, person = account()
    task = reading(person)
    proposal, system = str(made[0][0]), str(made[0][1])

    assert refused(task, system=system) == refused(task, system=str(uuid4())) and refused(task, system=system)[0] == 404
    assert refused(task, proposal=proposal) == refused(task, proposal=str(uuid4())) and refused(task, proposal=proposal)[0] == 404
    for wrong in (dict(list="users"), dict(system="x"), dict(proposal=1)):
        assert refused(task, **wrong)[0] in (400, 409, 422), wrong
    overview = whole(task)
    assert overview["systems"] == overview["proposals"] == [] and overview["total"]["proposals"] == 0

    # A shared Bestand, by one who may change there: overview, system, proposal and section as the owner reads them.
    assert owner.post("/api/infrastructure/shares", json=dict(email=person["email"], role="manage")).status_code == 200
    mine = reading(user)
    theirs = dict(bestand=str(user["id"]))
    for asked in (dict(), dict(system=system), dict(proposal=proposal), dict(list="findings")):
        answer = whole(task, **theirs, **asked)
        assert answer.pop("bestand") == dict(owner=str(user["id"]), role="manage")
        assert answer == whole(mine, **asked), asked
    assert refused(task, **theirs, system=str(uuid4()))[0] == 404
    # Without naming the Bestand the ids of it stay unknown.
    assert refused(task, system=system)[0] == 404 and refused(task, proposal=proposal)[0] == 404


def test_a_system_with_much_to_say_is_seen_at_once_and_each_of_its_lists_stays_whole(isolated_database):
    client, user = account()
    task = reading(user)
    (one, other), made = bestand(user, task, 2, 80, 12)
    with connection() as db:
        for number in range(40):
            db.execute("""INSERT INTO infrastructure_findings(id,user_id,system_id,task_id,kind,area,severity,title,body,aspect)
                VALUES(%s,%s,%s,%s,'finding','compute',%s,%s,%s,'security')""",
                       (uuid4(), user["id"], one, task["id"], "important" if number % 10 == 9 else "info", f"Einzeln {number}", "Ein langer Text. " * 25))
    for name, line in (("Zustand prüfen", "- liest: `uname -s`"), ("Dienst neu starten", "- ändert: `systemctl restart web`")):
        note = client.post("/api/documents", json=dict(kind="note", title=name, collection="Infrastruktur", ai_allowed=True,
                                                       body=f"Zweck: {name}.\n\n## anwendungsserver-00.werk.example\n\n{line}\n"))
        assert note.status_code == 200, note.text
    page = client.get("/api/infrastructure").json()

    seen = shown(task, system=str(one))
    assert "truncated" not in seen and size(seen) <= SEEN_AT_ONCE, seen.get("size")
    # Of everything how many there are, and first what presses.
    assert (seen["total"]["findings"], seen["total"]["proposals"]) == (41, 40) and "list" in seen["more"]
    assert [row["severity"] for row in seen["findings"]][:6] == ["important"] * 4 + ["notice", "info"]
    assert [row["state"] for row in seen["proposals"]][:6] == ["pending"] * 6 and "text" not in seen["findings"][0]
    # The guides by name; what a draft would run stands in its note.
    assert {(row["name"], row["state"]) for row in seen["systems"][0]["notes"]} == {("Zustand prüfen", "draft"), ("Dienst neu starten", "draft")}
    assert not any("commands" in row for row in seen["systems"][0]["notes"]) and seen["systems"][0]["states"]
    # One of its lists comes whole, and only what is its own.
    findings = whole(task, system=str(one), list="findings")
    assert set(findings) == {"access", "stopped", "findings"} and len(findings["findings"]) == 41
    assert findings["findings"] == [lean(row, one) for row in page["findings"] if row["system_id"] == str(one)]
    notes = whole(task, system=str(one), list="systems")["systems"][0]["notes"]
    assert all(row["commands"] for row in notes)
    assert whole(task, system=str(other), list="wishes")["wishes"] == []


def test_long_guides_and_a_long_soll_push_out_nothing_that_waits(isolated_database):
    """What waits, what is broken and what cannot be read stays in sight, however much else there is to say."""
    client, user = account()
    task = reading(user)
    (one, other), _ = bestand(user, task, 2, 40, 12)
    for number in range(12):
        lines = "".join(f"- liest: `systemctl status dienst-{number}-{line}`\n" for line in range(20))
        note = client.post("/api/documents", json=dict(kind="note", title=f"Dienste {number}", collection="Infrastruktur", ai_allowed=True,
                                                       body=f"Zweck: Dienste lesen.\n\n## anwendungsserver-00.werk.example\n\n{lines}"))
        assert note.status_code == 200, note.text
    [system] = [row for row in client.get("/api/infrastructure").json()["systems"] if row["id"] == str(one)]
    for guide in system["notes"]:
        allowed = client.post("/api/infrastructure/guides", json=dict(system_id=str(one), note_id=guide["id"], hash=guide["hash"]))
        assert allowed.status_code == 200, allowed.text
    done = reading(user)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (done["id"],))
        for number in range(90):
            db.execute("""INSERT INTO infrastructure_desired_results(id,user_id,system_id,task_id,desired,point,holds,reading)
                VALUES(%s,%s,%s,%s,'Grundschutz',%s,%s,%s)""", (uuid4(), user["id"], one, done["id"], f"Punkt {number:02}",
                                                               "no" if number == 70 else "yes", "gelesen und in Ordnung " * 4))
        for name, last in (("Last", dict(value=1)), ("Platte", dict(value=12, error="Verbindung abgelehnt", misses=1))):
            db.execute("INSERT INTO infrastructure_metrics(id,user_id,system_id,name,command,pick,last) VALUES(%s,%s,%s,%s,'cat /srv/wert','{}',%s)",
                       (uuid4(), user["id"], one, name, Jsonb(dict(last, at="2026-12-25T10:00:00Z"))))
        for title, dismissed in (("Abgehakt", "2026-12-01"), ("Offen", None)):
            advisory = uuid4()
            db.execute("""INSERT INTO infrastructure_advisories(id,user_id,url,source,read,title,body,severity,affects,dismissed)
                VALUES(%s,%s,%s,'Hersteller',now(),%s,'Text','important','1.0',%s)""", (advisory, user["id"], f"https://vendor.example/{title}", title, dismissed))
            db.execute("INSERT INTO infrastructure_advisory_systems(id,advisory_id,system_id,user_id,task_id,version) VALUES(%s,%s,%s,%s,%s,'1.0')",
                       (uuid4(), advisory, one, user["id"], done["id"]))

    seen = shown(task, system=str(one))
    assert "truncated" not in seen and size(seen) <= SEEN_AT_ONCE, seen.get("size")
    assert [row["state"] for row in seen["proposals"]] == ["pending"] * 5 and seen["incidents"][0]["title"] == "Platte voll"
    assert (seen["pressing"]["proposals"], seen["pressing"]["incidents"], seen["total"]["proposals"]) == (6, 1, 20)
    assert (seen["desired_results"][0]["point"], seen["desired_results"][0]["holds"], seen["pressing"]["desired_results"]) == ("Punkt 70", "no", 1)
    assert (seen["metrics"][0]["name"], seen["metrics"][0]["error"]) == ("Platte", "Verbindung abgelehnt")
    assert [(row["title"], "dismissed" in row) for row in seen["advisories"]] == [("Offen", False), ("Abgehakt", True)]
    # Every guide by name, the first ones with their lines; whole on request, as the Soll with what was read.
    guides = seen["systems"][0]["notes"]
    assert len(guides) == 12 and "commands" in guides[0] and "commands" not in guides[-1] and "lumen_notes_read" in seen["more"]
    assert all(len(row["commands"]) == 20 for row in whole(task, system=str(one), list="systems")["systems"][0]["notes"])
    soll = whole(task, system=str(one), list="desired")
    assert set(soll) == {"access", "stopped", "desired", "desired_results"}
    assert len(soll["desired_results"]) == 90 and all(row["reading"] for row in soll["desired_results"])


def test_list_and_system_name_every_proposal_also_those_the_page_no_longer_shows(isolated_database):
    client, user = account()
    task = reading(user)
    ids, made = bestand(user, task, 1, 60, 5)
    every = {str(proposal) for proposal, _, _ in made}
    assert len(client.get("/api/infrastructure").json()["proposals"]) == 40  # the latest forty, the waiting ones among them
    assert {row["id"] for row in whole(task, list="proposals")["proposals"]} == every
    assert {row["id"] for row in whole(task, system=str(ids[0]), list="proposals")["proposals"]} == every
    assert whole(task)["total"]["proposals"] == 60


def test_who_may_change_in_a_shared_bestand_reads_only_what_her_own_runs_recorded(isolated_database):
    owner, user = account()
    ids, made = bestand(user, reading(user), 2, 4, 2)
    member, person = account()
    assert owner.post("/api/infrastructure/shares", json=dict(email=person["email"], role="change")).status_code == 200
    # A run in the owner's Bestand that she began, and what it proposed.
    began, hers = native_worker.running_task(user, initiator_id=person["id"]), uuid4()
    with connection() as db:
        db.execute("""INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason,state,steps,expires)
            VALUES(%s,%s,%s,%s,%s,'','Wartung','x','x','Von ihr.','pending',%s,now()+interval '1 day')""",
                   (hers, user["id"], ids[0], began["id"], uuid4(), Jsonb(steps(0))))
    page = member.get(f"/api/infrastructure?owner={user['id']}").json()
    assert [row["id"] for row in page["proposals"]] == [str(hers)]

    task, theirs = reading(person), dict(bestand=str(user["id"]))
    overview = whole(task, **theirs)
    assert (overview["total"]["proposals"], overview["open"]["proposals"]) == (1, 1)
    for answer in (overview, whole(task, **theirs, list="proposals"), whole(task, **theirs, system=str(ids[0]))):
        assert [row["id"] for row in answer["proposals"]] == [str(hers)]
    assert whole(task, **theirs, proposal=str(hers))["proposal"]["reason"] == "Von ihr."
    assert refused(task, **theirs, proposal=str(made[0][0])) == refused(task, **theirs, proposal=str(uuid4()))


def test_every_system_keeps_its_line_before_any_keeps_its_group_and_place(isolated_database):
    client, user = account()
    task = reading(user)
    ids, made = bestand(user, task, 50, 100, 30)
    with connection() as db:
        db.execute("UPDATE infrastructure_systems SET location='Rechenzentrum Nord, Raum 2',groups=ARRAY['web','produktion'] WHERE user_id=%s",
                   (user["id"],))
        for number in range(8):
            db.execute("INSERT INTO infrastructure_incidents(id,user_id,title,systems,urgency) VALUES(%s,%s,%s,%s,'important')",
                       (uuid4(), user["id"], f"Der Dienst {number} antwortet seit heute Nacht nicht mehr", ids[:2]))
    seen = shown(task)
    assert "truncated" not in seen and size(seen) <= SEEN_AT_ONCE
    assert {row["id"] for row in seen["systems"]} == {str(system) for system in ids}
    assert not any("groups" in row or "location" in row for row in seen["systems"]) and "groups" in seen["more"]
    for row in whole(task, list="systems")["systems"]:
        assert (row["groups"], row["location"]) == (["web", "produktion"], "Rechenzentrum Nord, Raum 2")


def test_the_overview_says_the_numbers_of_the_page_also_where_its_lists_end(isolated_database):
    """More Störfälle and deadlines than a list holds are all counted; a day is the person's day; what the page
    names once is counted once."""
    client, user = account()
    task = reading(user)
    ids, _ = bestand(user, task, 2, 0, 0)
    # A zone whose day is not the day of UTC at this hour.
    zone = "Pacific/Kiritimati" if datetime.now(timezone.utc).hour >= 10 else "Pacific/Pago_Pago"
    today = datetime.now(ZoneInfo(zone)).date()
    series, incident = str(uuid4()), uuid4()
    with connection() as db:
        db.execute("""INSERT INTO notification_preferences(user_id,delivery) VALUES(%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET delivery=excluded.delivery""", (user["id"], Jsonb(dict(timezone=zone))))
        for number in range(55):
            db.execute("INSERT INTO infrastructure_incidents(id,user_id,title,systems,urgency) VALUES(%s,%s,'Offen',%s,'notice')",
                       (incident if not number else uuid4(), user["id"], ids[:1]))
        for number, days in enumerate([1] * 44 + [60, 61]):
            db.execute("""INSERT INTO infrastructure_objects(id,user_id,system_id,task_id,area,kind,name,due)
                VALUES(%s,%s,%s,%s,'compute','Vertrag',%s,%s)""", (uuid4(), user["id"], ids[0], task["id"], f"Vertrag {number}", today + timedelta(days=days)))
        # One plan for both systems, and a Messwert whose breach its Störfall already names.
        for system in ids:
            db.execute("""INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason,steps,series,expires)
                VALUES(%s,%s,%s,%s,%s,'','Wartung','x','x','Neu starten',%s,%s,now()+interval '1 day')""",
                       (uuid4(), user["id"], system, task["id"], uuid4(), Jsonb(steps(0)), series))
        for name, inside in (("Platte", True), ("Last", False)):
            db.execute("INSERT INTO infrastructure_metrics(id,user_id,system_id,name,command,pick,breach) VALUES(%s,%s,%s,%s,'cat /srv/wert','{}',%s)",
                       (uuid4(), user["id"], ids[0], name, Jsonb(dict(urgency="urgent", value=99, **(dict(incident=str(incident)) if inside else {})))))
    seen = whole(task)
    assert (seen["total"]["incidents"], seen["open"]["incidents"]) == (57, 56), (seen["total"], seen["open"])
    assert seen["total"]["deadlines"] == 46 and seen["open"]["deadlines"] == 45, (seen["total"], seen["open"])
    assert seen["open"]["proposals"] == 1 and seen["total"]["proposals"] == 2 and seen["open"]["breaches"] == 1, seen["open"]

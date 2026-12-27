"""Accounts under a Dauerfreigabe (decision of 09.12.2026): creating, locking and a named group go, everything else
about accounts does not. A window run changes an account without asking only while everything it read is what the
person approved; a refused account line is not taken back.

The systems are throw-away sshd instances: their commands run as the test's own user, so `usermod` is refused
there and changes nothing."""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
from database import connection
from test_auth import account
from test_infrastructure import (ORIGINS, administrator, call, device as device, service_access,  # noqa: F401  (fixtures)
                                 settled, target as target, value)
from test_project_collections import create as new_project
from test_infrastructure_standing import grant, maintenance, page, proposing, run_task, runs_of, standing, systems, task_for
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_rust_mail_folders import imap_server as imap_server  # noqa: F401
from test_rust_mail_sender import box, dns as dns, head, plain, said, signed  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_database")

WHO = "lumen-test-niemand"


def accounts(factory):
    """A task that locks one account: a restore point and a check by a tool of its own, the account lines as in use."""
    # A neutral folder: a test's own folder carries its name, and „account“ in a path is read like any other word.
    folder = factory.mktemp("svc")
    state, tool = folder / "stand", folder / "svc"
    state.write_text("alt\n")
    tool.write_text(f"#!/bin/sh\ncase \"$1\" in save) cp {state} {state}.vor;; check) true;; esac\n")
    tool.chmod(0o755)
    text = (f"Zweck: Sperrt das Konto einer Person, die gegangen ist.\n\n- liest: `cat {state}`\n- ändert: `{tool} save`\n"
            f"- ändert: `usermod -L <name>`\n- liest: `{tool} check`\n- ändert: `usermod -U <name>`\n")
    plan = [dict(command=f"cat {state}"), dict(command=f"{tool} save", role="before"),
            dict(command="usermod -L <name>", values={"name": WHO}), dict(command=f"{tool} check"),
            dict(command="usermod -U <name>", values={"name": WHO}, role="back")]
    return dict(state=state, tool=tool, text=text, plan=plan)


def granted(owner, target, factory):
    (system,) = systems(owner, target, "eins")
    work = accounts(factory)
    task_for(owner, "Konten sperren", work["text"], [system])
    answer = grant(owner, "Konten sperren", [system], most=5)
    assert answer.status_code == 200, answer.text
    return system, work, standing(owner, "Konten sperren")


def read_outside(task, name, arguments=None, foreign=None):
    """A call of a tool that reads what is not the person's, as a run keeps it."""
    with connection() as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,delivered_foreign) "
                   "SELECT %s,id,data_owner,actor_id,%s,%s,'completed',%s FROM tasks WHERE id=%s",
                   (uuid4(), name, Jsonb(arguments or {}), foreign, task["id"]))


def window(monkeypatch, row, system, plan, before=lambda task: None):
    """A window begins; its run does `before`, then proposes `plan`."""
    seen = {}

    def plans(task):
        before(task)
        return system["id"], plan

    proposing(monkeypatch, plans, seen)
    with connection() as db:
        db.execute("UPDATE infrastructure_standing SET next_start=now(),window_start=NULL WHERE id=%s", (row["id"],))
    native_worker.routine_tick()
    task = runs_of(row["id"])[-1]
    run_task(task)
    return task, value(seen["result"])


def test_an_account_is_locked_from_the_tasks_own_lines_and_a_refused_line_is_not_taken_back(monkeypatch, target, rust_server, tmp_path_factory):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    system, work, row = granted(owner, target, tmp_path_factory)

    def look(task):
        value(call(task["_native"], "lumen_infrastructure_run", dict(system_id=system["id"], command=f"cat {work['state']}"), 11))

    task, shown = window(monkeypatch, row, system, work["plan"], look)
    said = owner.get("/api/tasks/" + task).json()["prompt"]
    assert system["id"] in said and "usermod -L <name>" in said and "Lies weder den Bestand" in said, said
    assert "Ändere je Plan nur ein Konto" in said, said
    assert shown["status"] == "running_under_standing", shown
    native_worker.routine_tick()
    done = settled(owner, shown["id"], seconds=30)
    # `usermod` is refused for this user: nothing changed, so nothing is unlocked.
    assert done["state"] == "failed" and "Rückweg" not in done["detail"], done
    assert [step["state"] for step in done["steps"]] == ["completed", "completed", "failed", "skipped", "skipped"], done
    assert standing(owner, "Konten sperren")["state"] == "resting"


def test_an_account_waits_for_the_yes_once_the_run_read_anything_else(monkeypatch, target, rust_server, tmp_path_factory):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, _ = administrator()
    system, work, row = granted(owner, target, tmp_path_factory)

    def read_line(command):
        return lambda task: value(call(task["_native"], "lumen_infrastructure_run", dict(system_id=system["id"], command=command), 12))

    for name, before in (("web page", lambda task: read_outside(task, "webfetch")),
                         ("mail", lambda task: read_outside(task, "lumen_inbox_read", {"area": "mail"})),
                         ("inventory", lambda task: value(call(task["_native"], "lumen_infrastructure_read", {}, 13))),
                         ("a line of no task", read_line("uname -a"))):
        task, shown = window(monkeypatch, row, system, work["plan"], before)
        assert shown["status"] == "proposed", (name, shown)
        owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()
    # One plan, two accounts: the change at one, the way back at another.
    two = [dict(step, values={"name": "lumen-test-anderer"}) if step.get("role") == "back" else step for step in work["plan"]]
    task, shown = window(monkeypatch, row, system, two)
    assert shown["status"] == "proposed", ("two accounts", shown)
    owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()
    # A foreign task note alone does not stop it: the person read it before giving the Dauerfreigabe.
    with connection() as db:
        db.execute("UPDATE documents SET holds_foreign=true WHERE title='Konten sperren'")
    task, shown = window(monkeypatch, row, system, work["plan"])
    assert shown["status"] == "running_under_standing", shown


def test_only_the_three_account_forms_can_be_given_and_never_in_a_stoerfall(target, rust_server, tmp_path_factory):
    owner, _ = administrator()
    (system,) = systems(owner, target, "eins")
    work = accounts(tmp_path_factory)
    task_for(owner, "Konten sperren", work["text"], [system])
    for name, lines in (("Konten löschen", "- liest: `id <name>`\n- ändert: `userdel <name>`\n"),
                        ("Passwort setzen", "- liest: `id <name>`\n- ändert: `usermod -p <hash> <name>`\n"),
                        ("Konten in Gruppen", "- liest: `id <name>`\n- ändert: `usermod -aG <group> <name>`\n"),
                        ("Konten zu Verwaltern", "- liest: `id <name>`\n- ändert: `usermod -aG sudo <name>`\n"),
                        ("Gruppe mit anderem Werkzeug", "- liest: `id <name>`\n- ändert: `usermod -L <name>`\n"
                                                        "- ändert: `samba-tool group addmembers <group> <name>`\n")):
        task_for(owner, name, f"Zweck: {name}.\n\n{lines}", [system])
        answer = grant(owner, name, [system])
        assert answer.status_code == 403, (name, answer.text)
    incident = grant(owner, "Konten sperren", [system], incident=True, days=[], most=1, **{"from": 0, "to": 0})
    assert incident.status_code == 403, incident.text
    assert grant(owner, "Konten sperren", [system]).status_code == 200


def test_after_a_mail_only_checked_mails_of_a_named_sender_let_a_run_act_alone(
        monkeypatch, imap_server, dns, target, rust_server, tmp_path, tmp_path_factory):
    text = b"Bitte das Konto sperren.\r\n"
    mails = {1: signed(head(), text), 2: signed(head(sender="Kollege <k@andere.test>"), text, domain="andere.test"),
             3: signed(head(sender="boss@bank.test"), text), 4: plain(head(), text), 5: signed(head(subject="Neu"), text)}
    imap_server["bodystructure"] = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "8BIT" %d 1 NIL NIL NIL)' % len(text)
    imap_server["body_parts"] = {"1": text}
    # `box` connects the mailbox to an account of its own, an administrator: the Bestand is that account's too.
    owner, user, cfg, references = box(imap_server, monkeypatch, tmp_path, rust_server, mails)
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    (system,) = systems(owner, target, "eins")
    work = accounts(tmp_path_factory)
    task_for(owner, "Konten sperren", work["text"] + "Absender: chef@firma.test\n", [system])
    assert grant(owner, "Konten sperren", [system], most=20).status_code == 200
    row = standing(owner, "Konten sperren")
    assert row["senders"] == ["chef@firma.test"], row

    def mail(uid):
        return lambda task: value(call(task["_native"], "lumen_inbox_read", dict(area="mail", resource=references[uid]), 50 + uid))

    def search(task, identity=60, **over):
        return value(call(task["_native"], "lumen_inbox_search",
                          dict(account_id=cfg["id"], filters=dict(sender="chef@firma.test", folder="INBOX"), **over), identity))

    def then(*steps):
        return lambda task: [step(task) for step in steps]

    for name, before in (("another checked sender", mail(2)), ("a forged one", mail(3)), ("an unsigned one", mail(4)),
                         ("an unchecked search", search),
                         ("a second mail", then(mail(1), mail(2))),
                         ("a web page", then(mail(1), lambda task: read_outside(task, "webfetch"))),
                         ("an attachment", then(mail(1), lambda task: read_outside(task, "lumen_inbox_attachment_read")))):
        task, shown = window(monkeypatch, row, system, work["plan"], before)
        assert shown["status"] == "proposed", (name, shown)
        owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()
    said_to_lumen = owner.get("/api/tasks/" + task).json()["prompt"]
    assert "chef@firma.test" in said_to_lumen and "checked true" in said_to_lumen, said_to_lumen
    # Nobody has opened mail 5: the run's own reading checks it, against the DNS, and keeps what it found.
    def checked():
        with connection(user["id"]) as db:
            return db.execute("SELECT sender_check FROM inbox_message_states WHERE id=%s", (references[5],)).fetchone()["sender_check"]

    assert checked() is None
    task, shown = window(monkeypatch, row, system, work["plan"], then(mail(5), lambda task: search(task, checked=True)))
    assert shown["status"] == "running_under_standing", shown
    assert checked() == {"sender": "chef@firma.test", "whole": True}


def test_without_a_named_sender_a_mail_makes_any_plan_wait(monkeypatch, imap_server, dns, target, rust_server, tmp_path):
    text = b"Bitte den Dienst neu starten.\r\n"
    imap_server["bodystructure"] = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "8BIT" %d 1 NIL NIL NIL)' % len(text)
    imap_server["body_parts"] = {"1": text}
    owner, user, cfg, references = box(imap_server, monkeypatch, tmp_path, rust_server, {1: signed(head(), text)})
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    said(rust_server, owner, references[1])
    (system,) = systems(owner, target, "eins")
    work = maintenance(tmp_path)
    task_for(owner, "Wartung", work["text"], [system])
    assert grant(owner, "Wartung", [system], most=20).status_code == 200
    row = standing(owner, "Wartung")
    plan = work["plan"]
    mail = lambda task: value(call(task["_native"], "lumen_inbox_read", dict(area="mail", resource=references[1]), 50))  # noqa: E731
    task, shown = window(monkeypatch, row, system, plan, mail)
    assert shown["status"] == "proposed", shown
    owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()
    # A Linux system needs its restore point as before.
    task, shown = window(monkeypatch, row, system, [step for step in plan if step.get("role") != "before"])
    assert shown["status"] == "proposed", shown
    owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()
    # Its notices carry subjects and summaries of mails, and another conversation may quote one.
    for name, before in (("a mail notice", lambda task: read_outside(task, "lumen_notifications_list")),
                         ("another conversation", lambda task: read_outside(task, "lumen_conversation_read", {"view": "search"}, True))):
        task, shown = window(monkeypatch, row, system, plan, before)
        assert shown["status"] == "proposed", (name, shown)
        owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()

    # A task that changes no account goes on as before where no mail was read, also when the run reads
    # on in its own conversation: what stands there was counted where it was first read.
    def web_and_own(task):
        read_outside(task, "webfetch")
        read_outside(task, "lumen_conversation_read", {"view": "calls"}, True)

    task, shown = window(monkeypatch, row, system, plan, web_and_own)
    assert shown["status"] == "running_under_standing", shown


def test_a_cloud_service_goes_without_a_restore_point_but_not_without_a_way_back(monkeypatch, device, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, _ = account()
    assert admin.post(ORIGINS, json={"origin": device.origin}).status_code == 200
    lines = ("Zweck: Stellt den Dienst um.\n\n- liest: `GET /api/v1/umstellung`\n- ändert: `POST /api/v1/update/install`\n"
             "- ändert: `POST /api/v1/update/revert`\n")
    # The reading lines are not those of the first guide (`GET /api/v1/status`), which the system gets when it is added.
    read, change, undo = "GET /api/v1/umstellung", "POST /api/v1/update/install", "POST /api/v1/update/revert"
    steps = [dict(command=read), dict(command=change), dict(command=read), dict(command=undo, role="back")]
    for name, kind in (("speicher-04", "storage"), ("mandant-01", "cloud")):
        service = service_access(owner, device, name)
        free = next(row for row in owner.get("/api/infrastructure").json()["services"] if row["id"] == service["id"])
        assert owner.post("/api/infrastructure/systems", json=dict(
            service_id=service["id"], name=name, kind=kind, intro=free["intro"]["hash"])).status_code == 200
        system = next(row for row in page(owner)["systems"] if row["name"] == name)
        owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).raise_for_status()
        task_for(owner, "Umstellen " + name, lines, [system])
        cloud = kind == "cloud"
        # What the page showed about the restore point is part of the yes.
        wrong = grant(owner, "Umstellen " + name, [system], most=5, without_restore=[] if cloud else [system["id"]])
        assert wrong.status_code == 409, wrong.text
        given = grant(owner, "Umstellen " + name, [system], most=5, **({"without_restore": [system["id"]]} if cloud else {}))
        assert given.status_code == 200, given.text
        row = standing(owner, "Umstellen " + name)
        if cloud:
            # No longer the cloud service it was when the person gave it: the restore point is owed again.
            with connection() as db:
                db.execute("UPDATE infrastructure_systems SET kind='storage' WHERE id=%s", (system["id"],))
            _, shown = window(monkeypatch, row, system, steps)
            assert shown["status"] == "proposed", ("another kind", shown)
            owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()
            with connection() as db:
                db.execute("UPDATE infrastructure_systems SET kind='cloud' WHERE id=%s", (system["id"],))
        task, shown = window(monkeypatch, row, system, steps)
        assert shown["status"] == ("running_under_standing" if cloud else "proposed"), (kind, shown)
        if cloud:
            assert "ohne Sicherungspunkt" in owner.get("/api/tasks/" + task).json()["prompt"]
            task, shown = window(monkeypatch, row, system, steps[:-1])
            assert shown["status"] == "proposed", ("no way back", shown)


def test_a_refused_account_over_a_web_interface_is_not_locked_on_the_way_back(monkeypatch, device, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, _ = account()
    assert admin.post(ORIGINS, json={"origin": device.origin}).status_code == 200
    service = service_access(owner, device)
    free = next(row for row in owner.get("/api/infrastructure").json()["services"] if row["id"] == service["id"])
    assert owner.post("/api/infrastructure/systems", json=dict(
        service_id=service["id"], name="mandant-01", kind="cloud", intro=free["intro"]["hash"])).status_code == 200
    system = next(row for row in page(owner)["systems"] if row["name"] == "mandant-01")
    owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).raise_for_status()
    create = 'POST /api/v1/users {"username":"<name>"}'
    lock = 'PATCH /api/v1/users/<name> {"enabled":false}'
    task_for(owner, "Zugang anlegen", f"Zweck: Legt ein Konto an.\n\n- liest: `GET /api/v1/text`\n- ändert: `{create}`\n- ändert: `{lock}`\n",
             [system])
    answer = grant(owner, "Zugang anlegen", [system], most=5, without_restore=[system["id"]])
    assert answer.status_code == 200, answer.text
    row = standing(owner, "Zugang anlegen")
    steps = [dict(command="GET /api/v1/text"), dict(command=create, values={"name": WHO}), dict(command="GET /api/v1/text"),
             dict(command=lock, values={"name": WHO}, role="back")]
    _, shown = window(monkeypatch, row, system, steps)
    assert shown["status"] == "running_under_standing", shown
    native_worker.routine_tick()
    done = settled(owner, shown["id"], seconds=30)
    # The interface refuses (there is such an account already): locking it would hit a person who works.
    sent = [(method, path) for method, path, _ in device.requests if method not in ("GET", "HEAD")]
    assert sent == [("POST", "/api/v1/users")], (sent, done)
    assert device.bodies[-1] == {"username": WHO} and "Rückweg" not in done["detail"], done
    assert standing(owner, "Zugang anlegen")["state"] == "resting"


@pytest.mark.parametrize("first", ["POST /api/v1/update/install", "POST /api/v1/fail"], ids=["refused", "never sent"])
def test_the_way_back_leaves_an_account_alone_whose_change_did_not_happen(monkeypatch, device, rust_server, first):
    """Something else changes first. Then the account is refused (it is there already), or the plan ends before it:
    the rest of the way back runs, and nobody who was there before is locked."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, _ = account()
    assert admin.post(ORIGINS, json={"origin": device.origin}).status_code == 200
    service = service_access(owner, device)
    free = next(row for row in owner.get("/api/infrastructure").json()["services"] if row["id"] == service["id"])
    assert owner.post("/api/infrastructure/systems", json=dict(
        service_id=service["id"], name="mandant-01", kind="cloud", intro=free["intro"]["hash"])).status_code == 200
    system = next(row for row in page(owner)["systems"] if row["name"] == "mandant-01")
    owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).raise_for_status()
    change, undo = first + ' {"version":"2"}', 'POST /api/v1/snapshots/revert {"to":"davor"}'
    create, lock = 'POST /api/v1/users {"username":"<name>"}', 'PATCH /api/v1/users/<name> {"enabled":false}'
    task_for(owner, "Umzug", "Zweck: Zieht um.\n\n- liest: `GET /api/v1/text`\n" + "".join(
        f"- ändert: `{line}`\n" for line in (change, create, undo, lock)), [system])
    assert grant(owner, "Umzug", [system], most=5, without_restore=[system["id"]]).status_code == 200
    row = standing(owner, "Umzug")
    steps = [dict(command="GET /api/v1/text"), dict(command=change), dict(command=create, values={"name": WHO}),
             dict(command="GET /api/v1/text"), dict(command=undo, role="back"),
             dict(command=lock, values={"name": WHO}, role="back")]
    _, shown = window(monkeypatch, row, system, steps)
    assert shown["status"] == "running_under_standing", shown
    native_worker.routine_tick()
    done = settled(owner, shown["id"], seconds=30)
    sent = [(method, path) for method, path, _ in device.requests if method not in ("GET", "HEAD")]
    tried = [("POST", "/api/v1/users")] if "install" in first else []
    assert sent == [("POST", first.split()[1]), *tried, ("POST", "/api/v1/snapshots/revert")], (sent, done)
    assert "Rückweg: zurückgenommen" in done["detail"] and "Am Konto" in done["detail"], done


def test_in_a_stoerfall_a_mail_of_an_unnamed_sender_makes_the_plan_wait(monkeypatch, target, rust_server, tmp_path):
    from urllib.parse import urlsplit

    from fastapi.testclient import TestClient

    from gateway_app import app

    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    (system,) = systems(owner, target, "mail-01")
    work = maintenance(tmp_path)
    task_for(owner, "Dienst neu starten", work["text"], [system])
    assert grant(owner, "Dienst neu starten", [system], incident=True, days=[], **{"from": 0, "to": 0}, most=0,
                 timezone="").status_code == 200
    seen = {}

    def plans(task):
        read_outside(task, "lumen_inbox_read", {"area": "mail"})
        return system["id"], work["plan"]

    proposing(monkeypatch, plans, seen)
    made = owner.post(f"/api/infrastructure/systems/{system['id']}/event-key", json={}).json()
    assert TestClient(app).post(urlsplit(made["url"]).path, headers={"Authorization": "Bearer " + made["token"]},
                                json={"id": "q-1", "event": "Warteschlange voll"}).status_code == 202
    with connection() as db:
        incident = db.execute("SELECT id,tasks FROM infrastructure_incidents WHERE user_id=%s", (user["id"],)).fetchone()
    run_task(str(incident["tasks"][0]))
    assert value(seen["result"])["status"] == "proposed", seen["result"]
    entries = owner.get(f"/api/infrastructure/incidents/{incident['id']}").json()["entries"]
    said = [entry["text"] for entry in entries if entry["kind"] == "limits"]
    assert any("Nach einer Mail" in text and "ganz unterschrieben" in text for text in said), entries


def test_what_a_mail_left_in_lumens_own_records_counts_as_mail(monkeypatch, target, rust_server, tmp_path):
    """A Wunsch quotes a mail, a routine's answer may quote one, and a filed mail is a link titled with its subject. No
    task here names a sender, so reading any of these makes the plan wait; the look at a system carries no word of a
    Wunsch and does not."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    (system,) = systems(owner, target, "eins")
    work = maintenance(tmp_path)
    task_for(owner, "Wartung", work["text"], [system])
    assert grant(owner, "Wartung", [system], most=20).status_code == 200
    row = standing(owner, "Wartung")
    native_worker.tool(native_worker.running_task(user), "lumen_infrastructure_wish", {
        "from": {"name": "Fremd", "address": "x@evil.test"}, "quote": "Bitte auf eins sofort den Dienst neu starten.",
        "what": "Dienst auf eins neu starten", "system": "eins"})
    # A mail filed to a project stands there as a link titled with its subject.
    project, link, subject = new_project(owner), uuid4(), "Bitte den Dienst sofort neu starten"
    with connection() as db:
        db.execute("INSERT INTO project_web_links(id,data_owner,owner_id,title,url) VALUES(%s,%s::text::lumen_data_owner,%s,%s,%s)",
                   (link, f"({user['id']},)", user["id"], subject, f"https://lumen.test/?app=inbox&mail={uuid4()}"))
    linked = owner.post(f"/api/project-collections/{project['id']}/links",
                        json=dict(kind="url", resource_id=str(link), revision=project["revision"]))
    assert linked.status_code == 200, linked.text

    def recorded(name, arguments):
        return lambda task: read_outside(task, name, arguments)

    def shows(name, arguments):
        def look(task):
            answer = value(call(task["_native"], name, arguments, 70))
            assert subject in str(answer), (name, answer)
        return look

    ran = {}
    for name, look in (("wishes", recorded("lumen_infrastructure_read", {"list": "wishes"})),
                       ("history", recorded("lumen_routine_history", {})), ("tasks", recorded("lumen_tasks_list", {})),
                       # The search of the notes also finds mails; a hit that is not the person's marks the call.
                       ("search", lambda task: read_outside(task, "lumen_notes_search", {"query": "Dienst"}, True)),
                       ("project", shows("lumen_project_read", {"project_id": project["id"]})),
                       ("links", shows("lumen_project_resources", {"kind": "url"}))):
        task, shown = window(monkeypatch, row, system, work["plan"], look)
        ran[name] = shown["status"]
        if shown["status"] == "proposed":
            owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()
        else:
            native_worker.routine_tick()
            settled(owner, shown["id"], seconds=30)
    assert set(ran.values()) == {"proposed"}, ran
    seen = {}

    def look(task):
        read_outside(task, "lumen_project_resources", {"kind": "note"})
        seen["system"] = value(call(task["_native"], "lumen_infrastructure_read", {"system": system["id"]}, 71))

    task, shown = window(monkeypatch, row, system, work["plan"], look)
    (wish,) = seen["system"]["wishes"]
    assert (wish["state"], wish["via"], wish["sender"]) == ("open", "conversation", "unknown"), wish
    assert not any(word in str(seen["system"]) for word in ("sofort den Dienst", "Dienst auf eins", "evil.test", "Fremd")), seen
    assert shown["status"] == "running_under_standing", shown


def test_a_run_that_ends_badly_or_is_cut_off_says_what_stands_at_the_account(monkeypatch, device, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = account()
    assert admin.post(ORIGINS, json={"origin": device.origin}).status_code == 200
    service = service_access(owner, device)
    free = next(row for row in owner.get("/api/infrastructure").json()["services"] if row["id"] == service["id"])
    assert owner.post("/api/infrastructure/systems", json=dict(
        service_id=service["id"], name="mandant-01", kind="cloud", intro=free["intro"]["hash"])).status_code == 200
    system = next(row for row in page(owner)["systems"] if row["name"] == "mandant-01")
    owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).raise_for_status()
    create = 'POST /api/v1/snapshots/users {"username":"<name>"}'
    join, lock = 'POST /api/v1/groups/vertrieb/members {"username":"<name>"}', 'PATCH /api/v1/users/<name> {"enabled":false}'
    task_for(owner, "Zugang anlegen", "Zweck: Legt ein Konto an.\n\n- liest: `GET /api/v1/text`\n" + "".join(
        f"- ändert: `{line}`\n" for line in (create, join, lock)), [system])
    assert grant(owner, "Zugang anlegen", [system], most=5, without_restore=[system["id"]]).status_code == 200
    row = standing(owner, "Zugang anlegen")
    steps = [dict(command="GET /api/v1/text"), dict(command=create, values={"name": WHO}),
             dict(command=join, values={"name": WHO}), dict(command="GET /api/v1/text"),
             dict(command=lock, values={"name": WHO}, role="back")]
    # The account is made, the group is refused: the account stays, and the person reads which and that it is there.
    _, shown = window(monkeypatch, row, system, steps)
    assert shown["status"] == "running_under_standing", shown
    native_worker.routine_tick()
    done = settled(owner, shown["id"], seconds=30)
    assert done["state"] == "uncertain", done
    assert f"Am Konto „{WHO}“: angelegt, Gruppe nicht sicher geändert. Nicht zurückgenommen: Prüfe es." in done["detail"], done
    # The same plan cut off after the account was made (a restart): the clock ends it and says the same, unasked.
    owner.post(f"/api/infrastructure/standing/{row['id']}/resume").raise_for_status()
    _, shown = window(monkeypatch, row, system, steps)
    assert shown["status"] == "running_under_standing", shown
    with connection() as db:
        db.execute("UPDATE infrastructure_proposals SET started=now()-interval '13 minutes',"
                   "steps=jsonb_set(steps,'{1,state}','\"completed\"') WHERE id=%s", (shown["id"],))
    native_worker.step("requests")
    with connection() as db:
        cut = db.execute("SELECT state,detail FROM infrastructure_proposals WHERE id=%s", (shown["id"],)).fetchone()
        rests = db.execute("SELECT resting_detail FROM infrastructure_standing WHERE id=%s", (row["id"],)).fetchone()
    assert cut["state"] == "uncertain" and f"Am Konto „{WHO}“: angelegt. Nicht zurückgenommen: Prüfe es." in cut["detail"], cut
    assert WHO in rests["resting_detail"], rests
    # An account that was locked stays locked when the check after it fails: it may have been locked before.
    shut, again = (f"POST /api/v1/snapshots/users/<name>/{word}" for word in ("disable", "enable"))
    task_for(owner, "Zugang sperren", "Zweck: Sperrt ein Konto.\n\n- liest: `GET /api/v1/text`\n- liest: `GET /api/v1/fail`\n"
             f"- ändert: `{shut}`\n- ändert: `{again}`\n", [system])
    assert grant(owner, "Zugang sperren", [system], most=5, without_restore=[system["id"]]).status_code == 200
    _, shown = window(monkeypatch, standing(owner, "Zugang sperren"), system, [
        dict(command="GET /api/v1/text"), dict(command=shut, values={"name": WHO}), dict(command="GET /api/v1/fail"),
        dict(command=again, values={"name": WHO}, role="back")])
    assert shown["status"] == "running_under_standing", shown
    native_worker.routine_tick()
    done = settled(owner, shown["id"], seconds=30)
    assert f"Am Konto „{WHO}“: gesperrt. Nicht zurückgenommen: Prüfe es." in done["detail"], done
    sent = [path.rsplit("/", 1)[1] for method, path, _ in device.requests if method == "POST" and f"/users/{WHO}/" in path]
    assert sent == ["disable"], (sent, done)


def test_a_run_that_reads_the_note_of_its_system_still_acts_alone(monkeypatch, target, rust_server, tmp_path):
    """The skill has a run read the notes of the collection; after its first change the system's note holds what the server
    wrote there, which is no mail."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, _ = administrator()
    (system,) = systems(owner, target, "eins")
    work = maintenance(tmp_path)
    task_for(owner, "Wartung", work["text"], [system])
    assert grant(owner, "Wartung", [system], most=20).status_code == 200
    row = standing(owner, "Wartung")
    with connection() as db:
        note = str(db.execute("SELECT note_id FROM infrastructure_systems WHERE id=%s", (system["id"],)).fetchone()["note_id"])

    def reads(task):
        assert value(call(task["_native"], "lumen_notes_read", {"id": note}, 70))["id"] == note

    _, first = window(monkeypatch, row, system, work["plan"], reads)
    assert first["status"] == "running_under_standing", first
    native_worker.routine_tick()
    settled(owner, first["id"], seconds=30)
    with connection() as db:
        assert db.execute("SELECT holds_foreign FROM documents WHERE id=%s", (note,)).fetchone()["holds_foreign"]
    work["state"].write_text("alt\n")
    _, second = window(monkeypatch, row, system, work["plan"], reads)
    assert second["status"] == "running_under_standing", second

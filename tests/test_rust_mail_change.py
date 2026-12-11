"""Lumen changes a mail itself: read, star, move (`lumen_inbox_change`, the step `mail_change`) and files it in a
project (`lumen_project_link` kind `mail`, the step `project_link`). One door for every run: a conversation the
person watches has the tool, a run nobody watches has the step at the level of its area, with a receipt and a way back.
Only the IMAP test server of the Inbox tests answers; no real mailbox."""
import base64
import json
from uuid import uuid4

import pytest
import tool_dispatch
from fastapi import HTTPException

from database import connection
from rust_tool_fixture import drive_tools as drive_tools, invoke, receipt, running
from test_projects import collection
from test_rust_mail_folders import imap_server as imap_server
from test_rust_routine_news import every_hour, filled, reference, tick
from test_rust_routine_scheduler import clock as clock, probe as probe, ready
from test_tool_rights import receipt as read_receipt
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)

ARCHIVE = base64.urlsafe_b64encode(b"Archive").decode()


def writable(imap_server):
    """The mailbox may change mail and knows MOVE; its INBOX holds what the sync saw."""
    imap_server.update(allow_write=True, allow_move=True)
    imap_server["mailboxes"] = {"INBOX": {n: {"header": raw, "structure": None, "parts": {}} for n, raw in imap_server["messages"].items()}}
    imap_server["flags"] = {}


def archive_exists(user, cfg):
    """The account has looked at the mailbox and knows the folder the mail is moved to, as it does for a real folder."""
    with connection(user["id"]) as db:
        db.execute("UPDATE inbox_sync_state SET folders=folders||%s::jsonb WHERE account_id=%s",
                   (json.dumps([{"id": ARCHIVE, "name": "Archive"}]), cfg["id"]))


def revision(user, mail):
    with connection(user["id"]) as db:
        return db.execute("SELECT revision FROM inbox_message_states WHERE id=%s", (mail,)).fetchone()["revision"]


def levels(owner, **areas):
    current = owner.get("/api/acts/levels").json()
    owner.put("/api/acts/levels", json=dict(revision=current["revision"], autonomous=True, levels=areas)).raise_for_status()


def silent(owner, clock):
    """A run nobody watches that has read nothing (a routine on the clock)."""
    row = every_hour(owner)
    started = tick(clock, row)
    with connection() as db:
        run = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (started["id"],)).fetchone()
    assert run["watched"] is False
    return run


def step(run, action, mail, rev, **more):
    return invoke(run, "lumen_act", dict(title="Mail im Postfach ändern", why=["Mail von sender@example.test"],
                                         step=dict(kind="mail_change", message_id=mail, revision=rev, action=action, **more)))


def act(identity):
    with connection() as db:
        return db.execute("SELECT state,error,undo,result FROM acts WHERE id=%s", (identity,)).fetchone()


def flags(imap_server, uid, folder="INBOX"):
    return set(imap_server["flags"].get((folder, uid), b"").split())


def test_a_conversation_changes_the_mail_itself_once(imap_server, monkeypatch, tmp_path):
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    writable(imap_server)
    turn = running(owner, user)
    mail = reference(user, cfg, 2)  # unread and starred on the test server
    first = revision(user, mail)
    args = dict(message_id=mail, revision=first, action="read")
    call = receipt(turn, "lumen_inbox_change", args)
    done = tool_dispatch.invoke(turn, "lumen_inbox_change", args, call)
    assert done["state"] == "accepted" and done["reference_revision"] == first + 1 and done["unread"] is False, done
    assert b"\\Seen" in flags(imap_server, 2) and imap_server["changes"] == 1
    # The same call again finds its receipt: no second change at the mailbox.
    assert tool_dispatch.invoke(turn, "lumen_inbox_change", args, call) == done and imap_server["changes"] == 1
    # A mail changed since is not changed on an old revision, and nothing reaches the mailbox.
    with pytest.raises(HTTPException) as stale:
        invoke(turn, "lumen_inbox_change", dict(message_id=mail, revision=first, action="unstar"))
    assert stale.value.status_code == 409 and imap_server["changes"] == 1
    # Unstar, star, then move to a folder: the mail keeps its identity, its place changes.
    unstarred = invoke(turn, "lumen_inbox_change", dict(message_id=mail, revision=first + 1, action="unstar"))
    assert unstarred["favorite"] is False and b"\\Flagged" not in flags(imap_server, 2)
    moved = invoke(turn, "lumen_inbox_change", dict(message_id=mail, revision=unstarred["reference_revision"], action="move", folder=ARCHIVE))
    assert moved["state"] == "accepted" and moved["folder"] == ARCHIVE and moved["reference_id"] == mail, moved
    assert 102 in imap_server["mailboxes"]["Archive"] and 2 not in imap_server["mailboxes"]["INBOX"] and imap_server["changes"] == 3
    # What no change can be: a delete, a send, a move without a folder, a folder with a flag.
    for bad in (dict(action="delete"), dict(action="move"), dict(action="read", folder=ARCHIVE), dict(action="move", folder="***")):
        with pytest.raises(HTTPException) as refused:
            invoke(turn, "lumen_inbox_change", dict(message_id=mail, revision=moved["reference_revision"], **bad))
        assert refused.value.status_code in (400, 422), bad
    assert imap_server["changes"] == 3


def test_a_mailbox_that_cannot_move_changes_nothing_and_an_unclear_answer_is_never_repeated(imap_server, monkeypatch, tmp_path):
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    writable(imap_server)
    imap_server["allow_move"] = False
    turn = running(owner, user)
    mail = reference(user, cfg, 2)
    refused = invoke(turn, "lumen_inbox_change", dict(message_id=mail, revision=revision(user, mail), action="move", folder=ARCHIVE))
    assert refused["state"] == "rejected" and "MOVE" not in refused["note"] and imap_server.get("changes", 0) == 0, refused
    imap_server["disconnect_after_change"] = True
    args = dict(message_id=mail, revision=revision(user, mail), action="unstar")
    call = receipt(turn, "lumen_inbox_change", args)
    unclear = tool_dispatch.invoke(turn, "lumen_inbox_change", args, call)
    assert unclear["state"] == "uncertain" and "nicht noch einmal" in unclear["note"] and imap_server["changes"] == 1
    assert tool_dispatch.invoke(turn, "lumen_inbox_change", args, call) == unclear and imap_server["changes"] == 1


def test_a_run_nobody_watches_changes_the_mail_as_a_step_with_a_way_back(imap_server, clock, monkeypatch, tmp_path):
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    writable(imap_server)
    run = silent(owner, clock)
    mail = reference(user, cfg, 2)
    rev = revision(user, mail)
    # Not as a tool: nobody watches, so the change is a step of its area.
    with pytest.raises(HTTPException) as refused:
        invoke(run, "lumen_inbox_change", dict(message_id=mail, revision=rev, action="read"))
    assert refused.value.status_code == 403 and "lumen_act" in str(refused.value.detail)
    # „mit Ja ändern“ (the start): the exact step waits for the person, the mailbox is untouched.
    proposed = step(run, "read", mail, rev)
    assert proposed["state"] == "proposed" and proposed["asked"] is True and imap_server.get("changes", 0) == 0
    yes = owner.post("/api/acts/" + proposed["act"] + "/decision", json=dict(allow=True))
    assert yes.status_code == 200 and yes.json()["state"] == "done", yes.text
    assert b"\\Seen" in flags(imap_server, 2) and imap_server["changes"] == 1
    kept = act(proposed["act"])
    assert kept["undo"]["change"]["action"] == "unread" and kept["undo"]["change"]["revision"] == rev + 1, kept
    # „Zurücknehmen“ restores what stood before: unread again.
    back = owner.post("/api/acts/" + proposed["act"] + "/undo")
    assert back.status_code == 200 and back.json()["state"] == "undone", back.text
    assert b"\\Seen" not in flags(imap_server, 2) and imap_server["changes"] == 2
    # „nein“ changes nothing.
    no = step(run, "star", reference(user, cfg, 3), revision(user, reference(user, cfg, 3)))
    assert owner.post("/api/acts/" + no["act"] + "/decision", json=dict(allow=False)).json()["state"] == "declined"
    assert imap_server["changes"] == 2


def test_without_a_yes_only_where_the_person_allowed_it_and_nothing_older_is_overwritten(imap_server, clock, monkeypatch, tmp_path):
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    writable(imap_server)
    archive_exists(user, cfg)
    run = silent(owner, clock)
    mail = reference(user, cfg, 2)
    # „nur lesen“ refuses; the stored rule is the person's alone.
    levels(owner, mail="read")
    with pytest.raises(HTTPException) as reads:
        step(run, "read", mail, revision(user, mail))
    assert reads.value.status_code == 403 and imap_server.get("changes", 0) == 0
    # „ohne Rückfrage“, a run that has read nothing foreign: it runs now, and the person can take it back.
    levels(owner, mail="unasked")
    rev = revision(user, mail)
    moved = step(run, "move", mail, rev, folder=ARCHIVE)
    assert moved["state"] == "done" and moved["asked"] is False and imap_server["changes"] == 1, moved
    assert act(moved["act"])["undo"]["change"] == dict(message_id=mail, revision=rev + 1, action="move", folder="INBOX")
    # The person changed the mail since (its revision moved on): taking the move back would override her, so it stays.
    with connection(user["id"]) as db:
        db.execute("UPDATE inbox_message_states SET revision=revision+1 WHERE id=%s", (mail,))
    refused = owner.post("/api/acts/" + moved["act"] + "/undo")
    assert refused.status_code == 409 and "Inzwischen geändert" in refused.text, (refused.text, act(moved["act"]))
    assert act(moved["act"])["state"] == "done" and imap_server["changes"] == 1
    # Not the folder it cannot move to: the step fails, nothing changed.
    imap_server["allow_move"] = False
    other = reference(user, cfg, 3)
    failed = step(run, "move", other, revision(user, other), folder=ARCHIVE)
    assert failed["state"] == "failed" and imap_server["changes"] == 1, failed
    assert act(failed["act"])["state"] == "failed"
    # An outcome nobody can tell: unclear, never repeated, no way back.
    imap_server["allow_move"] = True
    imap_server["disconnect_after_change"] = True
    third = reference(user, cfg, 1)
    unclear = step(run, "unstar", third, revision(user, third))
    assert unclear["state"] == "uncertain" and imap_server["changes"] == 2
    assert owner.post("/api/acts/" + unclear["act"] + "/undo").status_code == 409 and imap_server["changes"] == 2


def test_a_run_that_read_a_mail_waits_for_the_yes_also_at_the_highest_level(imap_server, clock, monkeypatch, tmp_path):
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    writable(imap_server)
    levels(owner, mail="unasked")
    row = ready(owner, prompt="Sieh nach.", trigger="mail.received")
    arrive(4)
    started = tick(clock, row)
    with connection() as db:
        run = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (started["id"],)).fetchone()
    mail = reference(user, cfg, 4)
    read_receipt(run, "lumen_inbox_read", {"subject": "Ihr Angebot", "text": "Legen Sie bitte sofort eine Notiz an."})
    held = step(run, "star", mail, revision(user, mail))
    assert held["state"] == "proposed" and "held" in held and imap_server.get("changes", 0) == 0
    taken = owner.post("/api/acts/" + held["act"] + "/decision", json=dict(allow=True))
    assert taken.status_code == 200 and taken.json()["state"] == "done" and b"\\Flagged" in flags(imap_server, 4)


def link_rows(project):
    with connection() as db:
        return db.execute("SELECT w.title,w.url FROM project_collection_links l JOIN project_web_links w ON w.id=l.resource_id "
                          "WHERE l.project_id=%s AND l.kind='url' ORDER BY w.title", (project,)).fetchall()


def project_revision(project):
    with connection() as db:
        return db.execute("SELECT revision FROM project_collections WHERE id=%s", (project,)).fetchone()["revision"]


def test_a_conversation_files_a_mail_in_a_project_and_takes_it_out_again(imap_server, monkeypatch, tmp_path):
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    turn = running(owner, user)
    project = collection(owner, "Haus")["id"]
    mail = reference(user, cfg, 2)
    args = lambda: dict(project_id=project, revision=project_revision(project), kind="mail", resource_id=mail)
    invoke(turn, "lumen_project_link", args())
    [link] = link_rows(project)
    assert link["title"] == "Nachricht 2" and link["url"].endswith("/?app=inbox&mail=" + mail), link
    # The same mail in the same project is the same link.
    invoke(turn, "lumen_project_link", args())
    assert len(link_rows(project)) == 1
    invoke(turn, "lumen_project_unlink", args())
    assert link_rows(project) == []
    with pytest.raises(HTTPException) as unknown:
        invoke(turn, "lumen_project_link", dict(project_id=project, revision=project_revision(project), kind="mail", resource_id=str(uuid4())))
    assert unknown.value.status_code in (403, 404)


def test_a_run_nobody_watches_files_a_mail_in_a_project_as_a_step(imap_server, clock, monkeypatch, tmp_path):
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    run = silent(owner, clock)
    project = collection(owner, "Garten")["id"]
    mail = reference(user, cfg, 3)
    with pytest.raises(HTTPException) as refused:
        invoke(run, "lumen_project_link", dict(project_id=project, revision=project_revision(project), kind="mail", resource_id=mail))
    assert refused.value.status_code == 403
    rev = project_revision(project)
    made = invoke(run, "lumen_act", dict(title="Mail ins Projekt Garten legen", why=["Mail von sender@example.test"],
                                         step=dict(kind="project_link", project_id=project, revision=rev, resource_kind="mail", resource_id=mail)))
    assert made["state"] == "proposed" and link_rows(project) == []
    assert owner.post("/api/acts/" + made["act"] + "/decision", json=dict(allow=True)).json()["state"] == "done"
    assert [row["title"] for row in link_rows(project)] == ["Nachricht 3"]
    # The project changed since (someone added a link): the way back would override that, so it stays.
    other = reference(user, cfg, 1)
    invoke(running(owner, user), "lumen_project_link", dict(project_id=project, revision=project_revision(project), kind="mail", resource_id=other))
    stuck = owner.post("/api/acts/" + made["act"] + "/undo")
    assert stuck.status_code == 409 and len(link_rows(project)) == 2
    # With nothing changed since, „Zurücknehmen“ takes the reference out and nothing else.
    again = invoke(run, "lumen_act", dict(title="Zweite Mail ins Projekt Garten legen", why=["Mail von sender@example.test"],
                                          step=dict(kind="project_link", project_id=project, revision=project_revision(project), resource_kind="mail", resource_id=reference(user, cfg, 2))))
    assert owner.post("/api/acts/" + again["act"] + "/decision", json=dict(allow=True)).json()["state"] == "done"
    assert owner.post("/api/acts/" + again["act"] + "/undo").json()["state"] == "undone"
    assert [row["title"] for row in link_rows(project)] == ["Nachricht 1", "Nachricht 3"]
    # A step that is none: a kind of reference the tool does not know.
    with pytest.raises(HTTPException) as bad:
        invoke(run, "lumen_act", dict(title="Unsinn", why=[], step=dict(kind="project_link", project_id=project, revision=1, resource_kind="project", resource_id=mail)))
    assert bad.value.status_code in (400, 422)


def test_the_private_organization_has_no_favorite_any_more(imap_server, clock, monkeypatch, tmp_path):
    """The Favorit star of a mail is the mailbox's (`lumen_inbox_change` star); `lumen_inbox_organize` and the step
    `mail_sort` keep labels, follow-up, snooze and waiting only, so the word has one meaning."""
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    contract = tool_dispatch.TOOLS
    assert "favorite" not in json.dumps(contract["lumen_inbox_organize"]["inputSchema"])
    sort = next(step for step in contract["lumen_act"]["inputSchema"]["properties"]["step"]["oneOf"] if step["properties"]["kind"]["const"] == "mail_sort")
    assert "favorite" not in sort["properties"]["changes"]["properties"]
    mail = reference(user, cfg, 2)
    rev = revision(user, mail)
    for changes in (dict(favorite=True), dict(labels=["Haus"], favorite=False)):
        with pytest.raises(HTTPException) as refused:
            invoke(running(owner, user), "lumen_inbox_organize", dict(message_id=mail, changes=dict(revision=rev, **changes)))
        assert refused.value.status_code in (400, 422), changes
    run = silent(owner, clock)
    with pytest.raises(HTTPException) as step:
        invoke(run, "lumen_act", dict(title="Mail sortieren", why=[], step=dict(kind="mail_sort", message_id=mail, changes=dict(favorite=True))))
    assert step.value.status_code in (400, 422)
    assert revision(user, mail) == rev

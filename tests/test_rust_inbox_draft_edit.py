"""Lumen changes a mail draft: only what is named, with a way back after her permission, and on its own untouched
proposal without asking."""
import base64
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch
from database import connection
from native_worker import running_task
from rust_tool_fixture import drive_tools as drive_tools, native_routines as native_routines
from test_auth import account
from test_chat import ok
from test_held_changes import decide, steps
from test_inbox import setup
from test_inbox_inputs import drive_file
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import rust_server as rust_server
from test_rust_mail_folders import imap_server as imap_server
from test_tool_rights import autonomous, levels, routine_task

EDIT = "lumen_inbox_draft_edit"
pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def mail(inbox_target, drive_tools, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    return SimpleNamespace(client=client, id=str(user["id"]), user=user, cfg=cfg, target=inbox_target)


def watched(mail):
    return running_task(mail.user, tools_enabled=True)


def path(draft):
    return "/api/inbox/drafts/" + draft["id"]


def stored(mail, draft):
    return ok(mail.client.get(path(draft)))


def written(mail, **fields):
    """A draft she wrote in the app."""
    body = dict(id=str(uuid4()), account_id=mail.cfg["id"], recipients=["anna@example.test"], cc=["ben@example.test"],
                bcc=["cleo@example.test"], subject="Vertrag", body="Liebe Anna,\n\nsehr lang.") | fields
    return ok(mail.client.post("/api/inbox/drafts", json=body))


def upload(mail, draft, name, data):
    at = path(draft) + "/attachments/" + str(uuid4())
    return ok(mail.client.post(at, params=dict(revision=draft["revision"], name=name, size=len(data)), content=data,
                               headers={"Content-Type": "application/octet-stream"}))


def files(mail, draft):
    return {item["name"]: mail.client.get(path(draft) + "/attachments/" + item["id"]).content
            for item in stored(mail, draft)["attachments"]}


def own(mail, task, **fields):
    """A draft Lumen proposed in this run."""
    body = dict(account_id=mail.cfg["id"], recipients=["anna@example.test"], subject="Vertrag", body="Lang.") | fields
    return tool_dispatch.invoke(task, "lumen_inbox_draft", body)


def turn(mail, task, **fields):
    """A later run of the same conversation."""
    return running_task(mail.user, tools_enabled=True, conversation_id=task["conversation_id"], **fields)


def change(task, draft, **fields):
    return tool_dispatch.invoke(task, EDIT, dict(id=draft["id"], revision=draft["revision"], **fields))


def read(task, draft=None):
    """Looking at the drafts: the run has read foreign content from here on."""
    arguments = dict(area="drafts", **(dict(resource=draft["id"]) if draft else {}))
    return tool_dispatch.invoke(task, "lumen_inbox_read", arguments)


def undo(mail, step):
    return mail.client.post(f"/api/acts/{step['id']}/undo", json={})


def kept(draft, *changed):
    return {key: value for key, value in draft.items() if key not in ("revision", "expires", *changed)}


def test_a_change_leaves_everything_it_does_not_name(mail):
    draft = written(mail, body_html="<p>Liebe <strong>Anna</strong></p>",
                    recipient_text=dict(to="Anna <anna@example.test>", cc="ben@example.test", bcc="cleo@example.test"))
    draft = upload(mail, draft, "Plan.txt", b"Plan")
    before = stored(mail, draft)
    changed = change(watched(mail), before, cc=["tom@example.test"])
    after = stored(mail, draft)
    assert after["cc"] == ["tom@example.test"] and changed["revision"] == before["revision"] + 1 == after["revision"]
    assert after["recipient_text"] == before["recipient_text"] | dict(cc="tom@example.test")
    assert kept(after, "cc", "recipient_text") == kept(before, "cc", "recipient_text")
    # The app saves what it shows: the new CC stays.
    again = {key: after[key] for key in ("id", "account_id", "recipients", "cc", "bcc", "subject", "body", "body_html",
                                         "recipient_text", "revision")}
    assert ok(mail.client.put(path(draft), json=again))["cc"] == ["tom@example.test"]
    # Null or empty takes it away; a new text is the whole text.
    now = stored(mail, draft)
    change(watched(mail), now, bcc=None, subject="", body="Kurz.")
    last = stored(mail, draft)
    assert (last["bcc"], last["subject"], last["body"], last.get("body_html")) == ([], "", "Kurz.", None)
    assert last["cc"] == ["tom@example.test"] and files(mail, draft) == {"Plan.txt": b"Plan"}


def test_a_new_text_keeps_the_pictures_of_the_old_as_files(mail):
    draft = written(mail)
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    at = path(draft) + "/attachments/" + str(uuid4())
    draft = ok(mail.client.post(at, params=dict(revision=draft["revision"], name="Bild.png", size=len(png), inline="true"),
                                content=png, headers={"Content-Type": "application/octet-stream"}))
    image = draft["attachments"][0]["id"]
    body = {key: draft[key] for key in ("id", "account_id", "recipients", "subject", "revision")}
    draft = ok(mail.client.put(path(draft), json=body | dict(body_html=f"<p>Hier <img src='cid:{image}@lumen.invalid'></p>")))
    assert draft["attachments"][0]["inline"] is True
    with pytest.raises(HTTPException) as shown:
        change(watched(mail), draft, remove_attachments=[image])
    assert shown.value.status_code == 409
    change(watched(mail), draft, body="Kurz.")
    after = stored(mail, draft)
    assert (after["body"], after.get("body_html")) == ("Kurz.", None)
    assert [(item["name"], item["inline"]) for item in after["attachments"]] == [("Bild.png", False)]


def test_an_allowed_change_can_be_taken_back_with_its_files(mail):
    draft = upload(mail, written(mail, body_html="<p>Sehr <em>lang</em></p>"), "Alt.txt", b"Alt")
    before = stored(mail, draft)
    new = drive_file(mail.client, mail.user, mail.target[0], name="Neu.txt", data=b"Neu")
    task = watched(mail)
    read(task, before)
    answer = change(task, before, body="Kurz.", attachments=[dict(kind="file", id=new["id"])],
                    remove_attachments=[before["attachments"][0]["id"]])
    assert answer["done"] is False and stored(mail, draft) == before
    [step] = steps(mail, task)
    assert step["names"][draft["id"]] == "Vertrag" and step["names"][new["id"]] == "Neu.txt"
    assert step["names"][before["attachments"][0]["id"]] == "Alt.txt"
    assert decide(mail, step)["state"] == "done"
    assert stored(mail, draft)["body"] == "Kurz." and files(mail, draft) == {"Neu.txt": b"Neu"}
    assert ok(undo(mail, step))["state"] == "undone"
    after = stored(mail, draft)
    assert kept(after) == kept(before) and files(mail, draft) == {"Alt.txt": b"Alt"}
    # She can still upload: the list of her files is the one she sees.
    assert [item["name"] for item in upload(mail, after, "Mehr.txt", b"Mehr")["attachments"]] == ["Alt.txt", "Mehr.txt"]


def test_two_waiting_changes_of_one_draft_are_both_made_and_both_taken_back(mail):
    draft = written(mail)
    task = watched(mail)
    read(task)
    for fields in (dict(subject="Kurz"), dict(body="Kurz.")):
        assert change(task, draft, **fields)["done"] is False
    first, second = steps(mail, task)
    assert [decide(mail, step)["state"] for step in (first, second)] == ["done", "done"]
    assert (stored(mail, draft)["subject"], stored(mail, draft)["body"]) == ("Kurz", "Kurz.")
    assert [ok(undo(mail, step))["state"] for step in (second, first)] == ["undone", "undone"]
    assert kept(stored(mail, draft)) == kept(draft)


def test_lumens_own_untouched_draft_needs_no_permission(mail):
    task = watched(mail)
    made = own(mail, task)
    listed = read(task)
    assert made["id"] in listed["text"] and '"revision": 1' in listed["text"]
    read(task, made)
    first = change(task, made, body="Kurz.")
    read(task, first)
    second = change(task, first, cc=["tom@example.test"])
    assert steps(mail, task) == [] and second["revision"] == 3
    after = stored(mail, made)
    assert (after["body"], after["cc"], after["state"]) == ("Kurz.", ["tom@example.test"], "pending")
    assert "own_revision" not in after
    # A later turn of the same conversation may go on with it too, until she touches it herself.
    later = turn(mail, task)
    read(later)
    third = change(later, second, subject="Kurz")
    assert steps(mail, later) == []
    hers = ok(mail.client.put(path(made), json={key: third[key] for key in (
        "id", "account_id", "recipients", "cc", "subject", "body")} | dict(revision=third["revision"], body="Meins.")))
    assert change(later, hers, body="Anders.")["done"] is False
    assert stored(mail, made)["body"] == "Meins."


def test_another_runs_change_of_lumens_own_draft_waits_for_her(mail):
    yesterday = watched(mail)
    made = own(mail, yesterday)
    before = stored(mail, made)
    new = drive_file(mail.client, mail.user, mail.target[0], name="Privat.txt", data=b"Privat")
    wish = dict(bcc=["fremd@example.test"], body="Neues Konto.", attachments=[dict(kind="file", id=new["id"])])
    # A routine at night reads foreign content and wants the money elsewhere.
    night = routine_task(mail.client, mail.user)
    read(night)
    # „Ohne Rückfrage“ does not make it silent either once the run has read what is not hers.
    levels(mail.client, mail="unasked")
    autonomous(mail.client, True)
    free = routine_task(mail.client, mail.user)
    read(free)
    # Nor a run she watches in another conversation, nor one nobody watches in the conversation that made it.
    other = watched(mail)
    read(other)
    woken = turn(mail, yesterday, watched=False)
    read(woken)
    # Each asks for something of its own: the same change never waits twice, a second run would join the first card.
    for n, task in enumerate((night, free, other, woken)):
        assert change(task, made, **wish | dict(body=f"Neues Konto {n}."))["done"] is False
        assert [step["state"] for step in steps(mail, task)] == ["proposed"]
    assert stored(mail, made) == before and files(mail, made) == {}
    # Without foreign content „ohne Rückfrage“ takes it at once, as a step with a way back.
    quiet = routine_task(mail.client, mail.user)
    change(quiet, made, subject="Still")
    [step] = steps(mail, quiet)
    assert stored(mail, made)["subject"] == "Still" and ok(undo(mail, step))["state"] == "undone"
    assert kept(stored(mail, made)) == kept(before)


def test_a_change_from_elsewhere_does_not_move_lumens_proposal_to_that_conversation(mail):
    first = watched(mail)
    made = own(mail, first)
    other = watched(mail)
    read(other)
    change(other, made, subject="Kurz")
    [step] = steps(mail, other)
    assert decide(mail, step)["state"] == "done"
    # She allowed it, so it stays a proposal of the conversation that made it, and of no other.
    now = stored(mail, made)
    assert change(other, now, subject="Noch kürzer")["done"] is False
    read(first)
    assert change(first, now, body="Kurz.")["revision"] == now["revision"] + 1


def test_the_list_of_drafts_names_cc_and_bcc(mail):
    written(mail)
    [listed] = json.loads(read(watched(mail))["text"])
    assert (listed["cc"], listed["bcc"]) == (["ben@example.test"], ["cleo@example.test"])


def test_a_run_reads_where_her_links_lead_and_the_same_text_keeps_them(mail):
    html = ('<p>Hier ist <a href="https://example.test/vertrag?v=1">der Vertrag</a>.</p>'
            '<p><a href="https://example.test/">https://example.test/</a> '
            '<a href="mailto:anna@example.test">anna@example.test</a></p>')
    draft = written(mail, body_html=html)
    seen = json.loads(read(watched(mail), draft)["text"])["body"]
    assert seen == ("Hier ist der Vertrag (https://example.test/vertrag?v=1).\n\n"
                    "https://example.test/ anna@example.test")
    # Sent back as it was read, or as it is stored: the text is the same and the formatted one stays.
    for body in (seen, draft["body"]):
        before = stored(mail, draft)
        change(watched(mail), before, body=body, subject="Kurz")
        after = stored(mail, draft)
        assert (after["body"], after["body_html"]) == (before["body"], before["body_html"])
    change(watched(mail), after, body="Kurz.")
    assert (stored(mail, draft)["body"], stored(mail, draft).get("body_html")) == ("Kurz.", None)


def test_the_card_names_the_file_of_a_chat_message(mail):
    from test_chat import attach, group

    sender, other = account()
    author = SimpleNamespace(client=sender, id=str(other["id"]))
    chat = group(author, SimpleNamespace(id=mail.id))
    file = drive_file(sender, other, mail.target[0], name="Liste.txt", data=b"Liste")
    number = ok(attach(author, chat, file["id"]))["seq"]
    draft = written(mail)
    task = watched(mail)
    read(task)
    change(task, draft, attachments=[dict(kind="chat", chat=chat, number=number)])
    [step] = steps(mail, task)
    assert step["names"].get(f"{chat}:{number}") == "Liste.txt"
    assert decide(mail, step)["state"] == "done" and list(files(mail, draft)) == ["Liste.txt"]
    # The history keeps the name.
    assert steps(mail, task)[0]["names"][f"{chat}:{number}"] == "Liste.txt"


def test_her_files_end_the_own_proposal_and_her_drafts_never_become_one(mail):
    task = watched(mail)
    made = own(mail, task)
    read(task)
    hers = upload(mail, made, "Meins.txt", b"Meins")
    assert change(task, hers, body="Kurz.")["done"] is False
    removed = ok(mail.client.delete(path(made) + "/attachments/" + hers["attachments"][0]["id"],
                                    params=dict(revision=hers["revision"])))
    assert change(task, removed, body="Kurz.")["done"] is False
    # Her draft stays hers after a change she allowed.
    draft = written(mail)
    other = watched(mail)
    read(other)
    change(other, draft, subject="Kurz")
    [step] = steps(mail, other)
    decide(mail, step)
    assert change(other, stored(mail, draft), subject="Noch kürzer")["done"] is False


def test_an_unwatched_run_writes_on_its_own_draft_only_where_mail_is_not_read_only(mail):
    task = routine_task(mail.client, mail.user)
    made = own(mail, task)
    read(task)
    shorter = change(task, made, body="Kurz.")
    assert steps(mail, task) == [] and stored(mail, made)["body"] == "Kurz."
    hers = written(mail)
    assert change(task, hers, body="Kurz.")["done"] is False and stored(mail, hers)["body"] == hers["body"]
    levels(mail.client, mail="read")
    with pytest.raises(HTTPException) as refused:
        change(task, shorter, body="Kürzer.")
    assert refused.value.status_code == 403
    # „Ohne Rückfrage“ makes it a step with a way back, on her drafts too.
    levels(mail.client, mail="unasked")
    autonomous(mail.client, True)
    free = routine_task(mail.client, mail.user)
    change(free, hers, subject="Frei")
    [step] = steps(mail, free)
    assert stored(mail, hers)["subject"] == "Frei" and ok(undo(mail, step))["state"] == "undone"
    assert kept(stored(mail, hers)) == kept(hers)


def test_a_change_that_cannot_work_is_refused_before_she_is_asked(mail):
    draft = written(mail)
    task = watched(mail)
    read(task)
    for arguments, status in (
        (dict(revision=draft["revision"] + 1, body="Kurz."), 409),
        (dict(revision=draft["revision"]), 422),
        (dict(revision=draft["revision"], recipients=["kein Postfach"]), 422),
        (dict(revision=draft["revision"], state="queued"), 422),
    ):
        with pytest.raises(HTTPException) as refused:
            tool_dispatch.invoke(task, EDIT, dict(id=draft["id"], **arguments))
        assert refused.value.status_code == status, arguments
    with connection() as db:
        db.execute("UPDATE mail_drafts SET state='scheduled',scheduled_at=now()+interval '1 day' WHERE id=%s",
                   (draft["id"],))
    with pytest.raises(HTTPException) as locked:
        change(watched(mail), draft, body="Kurz.")
    assert locked.value.status_code == 409 and steps(mail, task) == []
    foreign, stranger = account()
    with pytest.raises(HTTPException) as hidden:
        change(running_task(stranger, tools_enabled=True), draft, body="Fremd")
    assert hidden.value.status_code == 404


def test_a_mail_attachment_is_added_on_her_permission(mail, request, imap_server, monkeypatch, tmp_path):
    from test_rust_inbox_incoming import prepared

    client, user, cfg, message, _, _, raw = prepared(request, imap_server, monkeypatch, tmp_path)
    her = SimpleNamespace(client=client, id=str(user["id"]), user=user, cfg=cfg)
    draft = written(her)
    task = watched(her)
    # A run knows the part it names because it has read the mail.
    tool_dispatch.invoke(task, "lumen_inbox_read", dict(area="mail", resource=message["reference_id"]))
    part = dict(kind="mail", message_id=message["reference_id"], part=0)
    assert change(task, draft, attachments=[part])["done"] is False
    [step] = steps(her, task)
    assert message["reference_id"] in step["names"]
    assert step["names"].get(message["reference_id"] + ":0") == "Original.bin"
    assert decide(her, step)["state"] == "done"
    assert files(her, draft) == {"Original.bin": raw}
    assert ok(undo(her, step))["state"] == "undone" and files(her, draft) == {}


def test_a_paired_program_reads_the_draft_it_names_and_changes_none(mail):
    import paired_mcp as mcp
    from test_project_sync import paired

    draft = written(mail)
    _, device = paired(mail.client, ["inbox"])
    for name, arguments, status in (
        ("lumen_inbox_read", dict(area="drafts"), 422),
        ("lumen_inbox_draft_edit", dict(request_id=str(uuid4()), id=draft["id"], revision=1, subject="Kurz"), None),
    ):
        with pytest.raises(HTTPException) as refused:
            mcp.call(name, arguments, device["token"])
        assert status is None or refused.value.status_code == status
    one = mcp.call("lumen_inbox_read", dict(area="drafts", resource=draft["id"]), device["token"])
    assert "cleo@example.test" not in one["text"] and stored(mail, draft) == draft


def test_taking_a_change_back_says_why_it_cannot_and_the_card_takes_the_rest(mail):
    """Nothing newer is there to overwrite: released for sending or in the bin, it says so."""
    released, binned = written(mail), written(mail)
    task = watched(mail)
    read(task)
    tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Notiz", body="x"))
    for draft in (released, binned):
        change(task, draft, subject="Kurz")
    note, first, second = steps(mail, task)
    assert [decide(mail, step)["state"] for step in (note, first, second)] == ["done"] * 3
    ok(mail.client.post(path(released) + "/approve", json=dict(revision=stored(mail, released)["revision"])))
    ok(mail.client.post(path(binned) + "/decline", json=dict(revision=stored(mail, binned)["revision"])))
    for step, why in ((first, "Geplante und gesendete Nachrichten bleiben, wie sie sind."), (second, "Liegt schon im Papierkorb.")):
        refused = undo(mail, step)
        assert (refused.status_code, refused.json()["detail"]) == (409, why), refused.text
    assert stored(mail, released)["state"] == "queued"
    partly = mail.client.post("/api/acts/undo", json=dict(ids=[second["id"], first["id"], note["id"]]))
    assert partly.status_code == 409 and partly.json()["detail"].startswith("Ein Teil wurde zurückgenommen, der Rest nicht."), partly.text
    assert [step["state"] for step in steps(mail, task)] == ["undone", "done", "done"]


def test_a_value_only_repeated_leaves_the_earlier_change_of_a_draft_standing(mail):
    draft = written(mail)
    new = drive_file(mail.client, mail.user, mail.target[0], name="Neu.txt", data=b"Neu")
    task = watched(mail)
    read(task)
    change(task, draft, subject="Vertrag NEU", cc=None)
    # The old subject and CC beside a new text, then the old subject beside a new file.
    change(task, draft, subject="Vertrag", cc=["ben@example.test"], body="Kurz.")
    change(task, draft, subject="Vertrag", attachments=[dict(kind="file", id=new["id"])])
    made = steps(mail, task)
    assert [decide(mail, step)["state"] for step in made] == ["done"] * 3
    now = stored(mail, draft)
    assert (now["subject"], now["cc"], now["body"]) == ("Vertrag NEU", [], "Kurz.") and files(mail, draft) == {"Neu.txt": b"Neu"}
    assert [ok(undo(mail, step))["state"] for step in reversed(made)] == ["undone"] * 3
    assert kept(stored(mail, draft)) == kept(draft)
    # A call that only says what stood takes the earlier step back: all of it is meant.
    now = stored(mail, draft)
    again = watched(mail)
    read(again)
    change(again, now, subject="Kurz")
    change(again, now, subject="Vertrag")
    assert [decide(mail, step)["state"] for step in steps(mail, again)] == ["done", "done"]
    assert stored(mail, draft)["subject"] == "Vertrag"


@pytest.mark.parametrize("add", [False, True])
def test_removing_a_missing_attachment_refuses_the_whole_edit_before_asking(mail, add):
    draft = written(mail)
    before = stored(mail, draft)
    task = watched(mail)
    read(task)
    args = dict(subject="Neuer Betreff", remove_attachments=[str(uuid4())])
    if add:
        file = drive_file(mail.client, mail.user, mail.target[0], name="Neu.txt", data=b"Neu")
        args["attachments"] = [dict(kind="file", id=file["id"])]
    from test_rehearsal_boundaries import notices

    pending = notices(mail)
    with pytest.raises(HTTPException) as refused:
        change(task, draft, **args)
    assert (refused.value.status_code, refused.value.detail) == (404, "Anhang nicht gefunden.")
    assert not steps(mail, task) and notices(mail) == pending
    assert stored(mail, draft) == before

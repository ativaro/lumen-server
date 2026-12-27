"""Real native draft calls retain identity, source fences and current Inbox authority."""
import contextlib
import os
from pathlib import Path
import signal
import threading
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch as assistant_tools
import paired_mcp as mcp
import native_tool as rust_tools

from database import connection
from paired_mcp import token_user
from test_auth import account
from test_inbox import setup
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_mail_folders import imap_server as imap_server
from test_project_sync import paired
from test_rust_api import rust_server as rust_server
from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools, running, receipt
from test_run_continuity import session, step


@pytest.fixture(autouse=True)
def isolated(isolated_database):
    yield


def test_native_draft_replays_and_keeps_edits_private(drive_tools, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    task = running(client, user)
    args = dict(account_id=cfg['id'], recipients=['lea@example.test'], subject='Für Lea', body='Grüße 👋')
    call = receipt(task, 'lumen_inbox_draft', args)
    first = rust_tools.execute(task, 'lumen_inbox_draft', args, call)
    again = rust_tools.execute(task, 'lumen_inbox_draft', args, call)
    assert first['created'] and not again['created'] and first['id'] == again['id'] == str(call)
    assert first['state'] == 'pending' and first['scheduled_at'] is None
    foreign, _ = account()
    assert foreign.get('/api/inbox/drafts/' + first['id']).status_code == 404
    with pytest.raises(HTTPException) as mismatch:
        assistant_tools.invoke(task, 'lumen_inbox_draft', {**args, 'body':'Changed receipt'}, call)
    assert mismatch.value.status_code == 409
    client.put('/api/inbox/drafts/' + first['id'], json={**args,'id':first['id'],'revision':1,'body':'User edit'}).raise_for_status()
    with pytest.raises(HTTPException) as changed:
        rust_tools.execute(task, 'lumen_inbox_draft', args, call)
    assert changed.value.status_code == 409
    assert client.get('/api/inbox/drafts/' + first['id']).json()['body'] == 'User edit'


def sign(user, cfg, signature):
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_accounts SET preferences=jsonb_set(preferences,'{signature}',to_jsonb(%s::text)) WHERE id=%s",
                   (signature, cfg["id"]))


def test_a_new_draft_carries_the_accounts_signature_once(drive_tools, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    task = running(client, user)

    def made(body):
        return assistant_tools.invoke(task, "lumen_inbox_draft", draft_args(cfg) | dict(body=body))["body"]

    # A short signature: the name in the text is not the signature.
    sign(user, cfg, "Tom")
    assert made("Hallo Tom,\nbis bald.") == "Hallo Tom,\nbis bald.\n\nTom"
    assert made("Bis bald.\n\nTom") == "Bis bald.\n\nTom"
    assert made("") == "\n\nTom"
    sign(user, cfg, "Viele Grüsse\nTom")
    typed = "Bis bald.\r\n\r\nViele Grüsse \r\nTom\r\n"
    assert made(typed) == typed
    # What she writes in the app keeps what she wrote.
    own = draft_args(cfg) | dict(id=str(uuid4()), body="Nur so.")
    assert client.post("/api/inbox/drafts", json=own).json()["body"] == "Nur so."
    # The same call again is the same draft, for a run and for a paired program; a full text stays as it is.
    args = draft_args(cfg)
    key = receipt(task, "lumen_inbox_draft", args)
    first = rust_tools.execute(task, "lumen_inbox_draft", args, key)
    assert first["body"] == "Anbei.\n\nViele Grüsse\nTom"
    assert not rust_tools.execute(task, "lumen_inbox_draft", args, key)["created"]
    _, device = paired(client, ["inbox"])
    context = mcp.caller.set(token_user(device["token"]))
    try:
        identity, full = str(uuid4()), "x" * 60000
        assert mcp.lumen_inbox_draft(cfg["id"], identity, ["lea@example.test"], "Voll", full)["body"] == full
        short = mcp.lumen_inbox_draft(cfg["id"], str(uuid4()), ["lea@example.test"], "Kurz", "Gern.")
        assert short["body"] == "Gern.\n\nViele Grüsse\nTom"
    finally:
        mcp.caller.reset(context)


def test_paired_mcp_inbox_only_unicode_and_revoke(drive_tools, monkeypatch, tmp_path):
    owner, _, cfg = setup(monkeypatch, tmp_path)
    _, device = paired(owner, ['inbox'])
    context = mcp.caller.set(token_user(device['token']))
    identity = str(uuid4())
    try:
        body = '🙂' * 60000
        first = mcp.lumen_inbox_draft(cfg['id'], identity, ['lea@example.test'], 'Large draft', body)
        assert first['created'] and first['body'] == body
        assert not mcp.lumen_inbox_draft(cfg['id'], identity, ['lea@example.test'], 'Large draft', body)['created']
        assert first['state'] == 'pending'
        with connection() as db:
            db.execute('UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s', (device['id'],))
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_inbox_draft(cfg['id'], str(uuid4()), ['lea@example.test'], 'Denied', 'No')
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(context)


def draft_args(cfg, **changes):
    return dict(account_id=cfg["id"], recipients=["lea@example.test"], subject="Vertrag", body="Anbei.", **changes)


def test_project_file_and_selected_conversation_file_reach_review(inbox_target, monkeypatch, tmp_path):
    from test_project_file_links import change_link, source_page
    from test_inbox_inputs import drive_file

    owner, user, cfg = setup(monkeypatch, tmp_path)
    project = owner.post("/api/project-collections", json={"id": str(uuid4()), "title": "Nord"}).json()
    raw = b"Contract for Nord"
    contract = drive_file(owner, user, inbox_target[0], name="Vertrag.pdf", data=raw)
    change_link(owner, project, contract["id"])
    project_file, = [row for row in source_page(owner, project)["items"] if row["eligible"] and row["kind"] == "file"]
    second = drive_file(owner, user, inbox_target[0], name="Plan.txt", data=b"Plan")
    task = running(owner, user, attachments=[dict(kind="file", id=second["id"], mode="reference", revision=second["version"])])
    args = draft_args(cfg, attachments=[dict(kind="file", id=project_file["id"]), dict(kind="conversation", id=second["id"])])
    key = receipt(task, "lumen_inbox_draft", args)
    run = lambda: rust_tools.execute(task, "lumen_inbox_draft", args, key)
    with monkeypatch.context() as unavailable:
        unavailable.setenv("LUMEN_COMPOSE_SCRATCH", str(tmp_path / "missing"))
        with pytest.raises(HTTPException) as failure:
            run()
        assert failure.value.status_code == 503
    assert owner.get(f"/api/inbox/drafts/{key}").status_code == 404
    value = run()
    assert value["created"] and value["state"] == "pending" and value["revision"] == 1
    assert not run()["created"]
    path = "/api/inbox/drafts/" + value["id"]
    items = owner.get(path).json()["attachments"]
    assert [(a["name"], a["size"]) for a in items] == [("Vertrag.pdf", len(raw)), ("Plan.txt", 4)]
    for item, expected in zip(items, [raw, b"Plan"]):
        assert owner.get(path + "/attachments/" + item["id"]).content == expected
    removed = owner.delete(path + "/attachments/" + items[0]["id"], params={"revision": 1})
    removed.raise_for_status()
    assert [a["name"] for a in removed.json()["attachments"]] == ["Plan.txt"]
    with pytest.raises(HTTPException) as stale:
        run()
    assert stale.value.status_code == 409


def test_a_paired_computer_attaches_a_drive_file_only_with_the_drive_right(inbox_target, monkeypatch, tmp_path):
    from test_inbox_inputs import drive_file

    owner, user, cfg = setup(monkeypatch, tmp_path)
    other, foreign = account()
    hidden = drive_file(other, foreign, inbox_target[0], data=b"Hidden")
    source = drive_file(owner, user, inbox_target[0], data=b"Visible")

    def create(rights, *files):
        _, device = paired(owner, rights)
        return mcp.call("lumen_inbox_draft", dict(request_id=str(uuid4()), attachments=[
            dict(kind="file", id=file["id"]) for file in files], **draft_args(cfg)), device["token"])

    for rights, files, status in ((["inbox"], (source,), 403), (["inbox", "drive"], (source, hidden), 404)):
        with pytest.raises(HTTPException) as denied:
            create(rights, *files)
        assert denied.value.status_code == status
        assert owner.get("/api/inbox/drafts").json() == []
    [item] = create(["inbox", "drive"], source)["attachments"]
    assert item["size"] == len(b"Visible")


def test_append_checks_revision_foreign_file_and_atomicity(inbox_target, monkeypatch, tmp_path):
    from test_inbox_inputs import drive_file

    owner, user, cfg = setup(monkeypatch, tmp_path)
    other, alien = account()
    hidden = drive_file(other, alien, inbox_target[0], data=b"Hidden")
    source = drive_file(owner, user, inbox_target[0], data=b"Visible")
    draft = owner.post("/api/inbox/drafts", json=dict(id=str(uuid4()), **draft_args(cfg))).json()
    path = "/api/inbox/drafts/" + draft["id"]
    selected = dict(kind="file", id=source["id"])
    args = dict(id=draft["id"], revision=draft["revision"], attachments=[selected])
    task = running(owner, user)
    with pytest.raises(HTTPException) as denied:
        assistant_tools.invoke(task, "lumen_inbox_draft_edit", args | dict(attachments=[selected, dict(kind="file", id=hidden["id"])]))
    assert denied.value.status_code == 404 and owner.get(path).json() == draft
    # A paired computer changes nothing that exists: nobody watches its call.
    _, device = paired(owner, ["inbox", "drive"])
    with pytest.raises(HTTPException):
        mcp.call("lumen_inbox_draft_edit", dict(request_id=str(uuid4()), **args), device["token"])
    assert owner.get(path).json() == draft
    key = receipt(task, "lumen_inbox_draft_edit", args)
    result = rust_tools.execute(task, "lumen_inbox_draft_edit", args, key)
    assert result["revision"] == draft["revision"] + 1 and result["state"] == "pending"
    assert all(result[key] == draft[key] for key in ("id", "account_id", "recipients", "subject", "body"))
    assert rust_tools.execute(task, "lumen_inbox_draft_edit", args, key)["revision"] == result["revision"]
    with pytest.raises(HTTPException) as stale:
        assistant_tools.invoke(task, "lumen_inbox_draft_edit", args)
    assert stale.value.status_code == 409


def test_chat_attachment_uses_the_readers_membership(inbox_target, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from test_chat import group, attach, ok
    from test_inbox_inputs import drive_file

    owner, user, cfg = setup(monkeypatch, tmp_path)
    sender, other = account()
    author = SimpleNamespace(client=sender, id=str(other["id"]))
    chat = group(author, SimpleNamespace(id=str(user["id"])))
    file = drive_file(sender, other, inbox_target[0], name="Liste.txt", data=b"Liste")
    number = ok(attach(author, chat, file["id"]))["seq"]
    task = running(owner, user)
    args = draft_args(cfg, attachments=[dict(kind="chat", chat=chat, number=number)])
    call = receipt(task, "lumen_inbox_draft", args)
    value = rust_tools.execute(task, "lumen_inbox_draft", args, call)
    path = "/api/inbox/drafts/" + value["id"] + "/attachments/" + value["attachments"][0]["id"]
    assert owner.get(path).content == b"Liste"
    ok(sender.delete(f"/api/chats/{chat}/members/{user['id']}"))
    fresh = receipt(task, "lumen_inbox_draft", args)
    with pytest.raises(HTTPException):
        rust_tools.execute(task, "lumen_inbox_draft", args, fresh)
    assert owner.get("/api/inbox/drafts/" + str(fresh)).status_code == 404


def test_received_part_in_reply_is_copied_once(inbox_target, imap_server, request, monkeypatch, tmp_path):
    from test_rust_inbox_incoming import prepared

    owner, user, cfg, message, _, _, raw = prepared(request, imap_server, monkeypatch, tmp_path)
    task = running(owner, user)
    ref = message["reference_id"]
    args = draft_args(cfg, source_id=ref, attachments=[dict(kind="mail", message_id=ref, part=0)])
    key = receipt(task, "lumen_inbox_draft", args)
    value = rust_tools.execute(task, "lumen_inbox_draft", args, key)
    assert value["source_id"] == ref and value["state"] == "pending"
    item, = value["attachments"]
    assert item["name"] == "Original.bin" and item["size"] == len(raw)
    assert owner.get(f"/api/inbox/drafts/{key}/attachments/{item['id']}").content == raw
    reads = len(imap_server["parts_read"])
    assert not rust_tools.execute(task, "lumen_inbox_draft", args, key)["created"]
    assert len(imap_server["parts_read"]) == reads
    assert not set(imap_server["verbs"]) & {b"STORE", b"APPEND", b"EXPUNGE"}


def helpers(mode):
    """The isolated helpers of `mode` that a dispatcher of this test started: children of its own children."""
    def parent(pid):
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[1])

    found = []
    for proc in Path("/proc").iterdir():
        if proc.name.isdigit():
            with contextlib.suppress(OSError):
                if mode.encode() in (proc / "cmdline").read_bytes().split(b"\0") and parent(parent(int(proc.name))) == os.getpid():
                    found.append(int(proc.name))
    return found


# A transfer fetches in the worker's own process: only a restart can cut it off there.
@pytest.mark.parametrize("name,way", [("lumen_inbox_draft", "restart"), ("lumen_inbox_draft", "helper"),
                                      ("lumen_files_transfer", "restart")])
def test_a_call_cut_off_while_a_mail_attachment_is_fetched_placed_nothing_and_can_be_made_again(
        name, way, inbox_target, imap_server, request, monkeypatch, tmp_path):
    from test_rust_inbox_incoming import prepared

    owner, user, cfg, message, _, _, raw = prepared(request, imap_server, monkeypatch, tmp_path)
    task = running(owner, user)
    ref = message["reference_id"]
    if name == "lumen_inbox_draft":
        args = draft_args(cfg, source_id=ref, attachments=[dict(kind="mail", message_id=ref, part=0)])
        placed = "SELECT count(*) AS n FROM mail_drafts"
    else:
        args = {"from": {"place": "mail", "id": ref, "part": 0}, "to": {"place": "drive"}}
        placed = "SELECT count(*) AS n FROM files"

    def count():
        with connection() as db:
            return db.execute(placed).fetchone()["n"]

    before, reached, release, answers = count(), threading.Event(), threading.Event(), []

    def stall(_):
        if not reached.is_set():
            reached.set()
            release.wait(60)

    def ask():
        with contextlib.suppress(HTTPException):
            answers.append(assistant_tools.call(task, name, args, "rpc-1"))

    imap_server["on_part"] = stall
    asking = threading.Thread(target=ask)
    asking.start()
    try:
        assert reached.wait(60), answers
        if way == "restart":
            (part,) = assistant_tools._dispatch(task, "resume", messages=session(step("lumen_" + name, "running", **args)))
            told = part["state"].get("output") or part["state"]["error"]
            assert "Not carried out" in told, told
        else:
            found = helpers("inbox-draft")
            assert len(found) == 1, found
            os.kill(found[0], signal.SIGKILL)
            asking.join(60)
            assert answers[0]["isError"] and "Ausgeführt" not in answers[0]["content"][0]["text"], answers
    finally:
        release.set()
        asking.join(90)
    assert count() == before
    again = assistant_tools.call(task, name, args, "rpc-2")
    assert not again.get("isError"), again
    assert count() == before + 1


def test_dispatcher_copies_shared_file_only_with_current_access(inbox_target, monkeypatch, tmp_path):
    from test_drive_sharing import endpoint, grant
    from test_inbox_inputs import drive_file

    owner, user, cfg = setup(monkeypatch, tmp_path)
    sharer, author = account()
    file = drive_file(sharer, author, inbox_target[0], name="Beilage.txt", data=b"Geteilt")
    share = grant(sharer, file, user)
    task = running(owner, user)
    args = draft_args(cfg, attachments=[dict(kind="file", id=file["id"])])
    value = assistant_tools.invoke(task, "lumen_inbox_draft", args)
    item, = value["attachments"]
    path = f"/api/inbox/drafts/{value['id']}/attachments/{item['id']}"
    assert value["state"] == "pending" and owner.get(path).content == b"Geteilt"
    fresh = uuid4()
    with pytest.raises(HTTPException):
        assistant_tools.invoke(task, "lumen_inbox_draft", draft_args(cfg, attachments=[
            dict(kind="file", id=file["id"]), dict(kind="conversation", id=file["id"])
        ]), fresh)
    assert owner.get(f"/api/inbox/drafts/{fresh}").status_code == 404
    sharer.delete(endpoint("file", file["id"]) + "/" + share["id"], params={"revision": 1}).raise_for_status()
    with pytest.raises(HTTPException):
        assistant_tools.invoke(task, "lumen_inbox_draft", args)
    assert owner.get(path).content == b"Geteilt"

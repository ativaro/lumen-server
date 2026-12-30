"""Lumen forwards a mail as the app's „Weiterleiten“ does: a draft with the original, its files and the signature."""
import base64
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

import native_tool as rust_tools
from database import connection
from rust_tool_fixture import drive_tools as drive_tools, native_routines as native_routines, invoke, receipt, running
from test_auth import account
from test_due_work import held
from test_inbox import SECRET, allowed_target
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server
from test_rust_mail_body import leaf
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_mail_google import due, gmail as gmail, box as box, modern, release, work
from test_rust_mcp_watch import peer as peer

DRAFT = "lumen_inbox_draft"
FILE = b"%PDF synthetic photo of the heating" * 40
pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def mail(inbox_target, drive_tools, imap_server, monkeypatch, tmp_path, request):
    """A mail with a text and one file in her mailbox, and its private reference."""
    plain = base64.b64encode("Die Heizung ist ausgefallen.\r\n".encode())
    imap_server["messages"] = {1: b"From: Mieter <mieter@example.test>\r\nTo: owner@example.test\r\n"
                                  b"Subject: Heizung\r\nDate: Fri, 6 Nov 2026 10:00:00 +0100\r\n\r\n"}
    imap_server["body_parts"] = {"1": plain, "2": FILE}
    imap_server["bodystructure"] = (b"(" + leaf("text/plain", plain, "BASE64")
                                    + leaf("application/pdf", FILE, name="Foto.pdf") + b' "MIXED" NIL NIL NIL NIL)')
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_accounts SET preferences=jsonb_set(preferences,'{signature}',to_jsonb(%s::text)) WHERE id=%s",
                   ("Gruss\nAnna", cfg["id"]))
    native = request.getfixturevalue("rust_server")
    found = native.get(f"/api/inbox/accounts/{cfg['id']}/messages/1", headers=auth(owner), params={"validity": 7})
    assert found.status_code == 200, found.text
    return SimpleNamespace(client=owner, user=user, cfg=cfg, native=native, ref=found.json()["reference_id"],
                           server=imap_server)


def app_forward(mail):
    reply = mail.native.get(f"/api/inbox/messages/{mail.ref}/compose", headers=auth(mail.client),
                            params={"mode": "forward"})
    assert reply.status_code == 200, reply.text
    return reply.json()


def stored(mail, draft):
    return mail.client.get("/api/inbox/drafts/" + draft["id"]).json()


def test_a_forward_is_the_apps_draft_with_text_files_and_signature(mail):
    intent = app_forward(mail)
    task = running(mail.client, mail.user)
    arguments = dict(forward=mail.ref, recipients=["verwaltung@example.test"])
    key = receipt(task, DRAFT, arguments)
    made = rust_tools.execute(task, DRAFT, arguments, key)
    assert made["created"] and made["forward"] and made["source_id"] == mail.ref and made["state"] == "pending", made
    assert made["account_id"] == mail.cfg["id"] and made["recipients"] == ["verwaltung@example.test"], made
    assert made["subject"] == intent["subject"] == "Fwd: Heizung" and made["body"] == intent["body"] == "\n\nGruss\nAnna"
    # The original is in the draft and not in the answer: it is the mail again.
    assert "forwarded" not in made and "note" not in made
    draft = stored(mail, made)
    assert draft["forwarded"] == intent["forwarded"] and "Heizung ist ausgefallen" in draft["forwarded"]["body"]
    item, = draft["attachments"]
    assert item["name"] == "Foto.pdf"
    assert mail.client.get(f"/api/inbox/drafts/{made['id']}/attachments/{item['id']}").content == FILE
    assert not set(mail.server["verbs"]) & {b"STORE", b"APPEND", b"EXPUNGE"}
    # The same call again asks the mailbox nothing; after her edit it is refused like any repeated draft.
    asked = len(mail.server["verbs"])
    again = rust_tools.execute(task, DRAFT, arguments, key)
    assert again["id"] == made["id"] and not again["created"] and len(mail.server["verbs"]) == asked
    body = {k: draft[k] for k in ("id", "account_id", "subject", "source_id", "forward", "revision")}
    mail.client.put("/api/inbox/drafts/" + made["id"], json=body | dict(body="Ihres", recipients=[])).raise_for_status()
    with pytest.raises(HTTPException) as changed:
        rust_tools.execute(task, DRAFT, arguments, key)
    assert changed.value.status_code == 409 and stored(mail, made)["body"] == "Ihres"


def test_her_words_stand_above_the_original_and_a_forward_needs_no_more_than_a_reference(mail):
    task = running(mail.client, mail.user)
    part = dict(kind="mail", message_id=mail.ref, part=0)
    made = invoke(task, DRAFT, dict(forward=mail.ref, recipients=["verwaltung@example.test"], subject="Bitte prüfen",
                                    body="Zur Info.", cc=["ben@example.test"], attachments=[part]))
    assert (made["subject"], made["body"], made["cc"]) == ("Bitte prüfen", "Zur Info.\n\nGruss\nAnna",
                                                          ["ben@example.test"])
    assert [item["name"] for item in made["attachments"]] == ["Foto.pdf"]
    # Without a mail to forward, a new draft still names account, subject and text.
    with pytest.raises(HTTPException) as short:
        invoke(task, DRAFT, dict(recipients=["verwaltung@example.test"]))
    assert short.value.status_code == 422 and "account_id" in short.value.detail, short.value.detail
    other, stranger = account()
    with pytest.raises(HTTPException) as hidden:
        invoke(running(other, stranger), DRAFT, dict(forward=mail.ref, recipients=["x@example.test"]))
    assert hidden.value.status_code == 404


def test_a_forward_waits_for_a_busy_mailbox_longer_than_a_short_tool_does(mail):
    task = running(mail.client, mail.user)
    arguments = dict(forward=mail.ref, recipients=["verwaltung@example.test"])
    key = receipt(task, DRAFT, arguments)
    with ThreadPoolExecutor() as pool:
        with held("mail", mail.cfg["id"]):  # as long as a sync round may have it
            made = pool.submit(rust_tools.execute, task, DRAFT, arguments, key)
            time.sleep(13)
        assert made.result()["created"]


@modern
@pytest.mark.parametrize("status", [400, 403])
def test_only_the_person_sees_why_the_mailbox_refused_a_forward(box, gmail, status):
    from test_rust_mcp_watch import LIMIT, UNAVAILABLE
    gmail.add("a", "t1", 1)
    reference = box.list()["messages"][0]["reference_id"]
    gmail.limited, gmail.words = status, dict(error=dict(message=LIMIT))
    page = box.get(f"/api/inbox/messages/{reference}/compose", mode="forward")
    assert page.json()["detail"] == "Der Dienst hat abgelehnt: " + LIMIT, page.text
    with pytest.raises(HTTPException) as told:
        invoke(running(box.owner, box.user), DRAFT, dict(forward=reference, recipients=["kim@example.test"]))
    assert told.value.detail == UNAVAILABLE


@modern
def test_google_takes_the_files_of_its_own_mail_along_itself(box, gmail):
    gmail.add("a", "t1", 1, plaintextBody="Old text.",
              attachments=[dict(id="x", filename="plan.pdf", mimeType="application/pdf", partId="1")])
    reference = box.list()["messages"][0]["reference_id"]
    task = running(box.owner, box.user)
    made = invoke(task, DRAFT, dict(forward=reference, recipients=["kim@example.test"], body="See below."))
    assert made["attachments"] == [] and made["subject"] == "Fwd: Subject a" and "Gmail" in made["note"], made
    gmail.calls.clear()
    due(release(box, made))
    work()
    assert gmail.calls[-1] == ("forward", dict(to=["kim@example.test"], messageId="a", forwardText="See below.")), gmail.calls
    # From another mailbox of hers Gmail is not the sender: the answer says the files stay behind.
    targets = {protocol: allowed_target(dict(host=uuid4().hex + ".mail.test", port=port, protocol=protocol)).json()["id"]
               for protocol, port in [("imap", 993), ("smtp", 465)]}
    cfg = dict(id=str(uuid4()), title="Other", address="other@example.test", username="other", password=SECRET,
               imap_target=targets["imap"], smtp_target=targets["smtp"], store_credentials=True)
    box.owner.post("/api/inbox/accounts", json=cfg).raise_for_status()
    elsewhere = invoke(task, DRAFT, dict(forward=reference, recipients=["kim@example.test"], account_id=cfg["id"]))
    assert elsewhere["account_id"] == cfg["id"] and "nicht mit" in elsewhere["note"], elsewhere

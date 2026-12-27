"""Actual native SMTP delivery, parsed independently by Python's email parser."""

import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from email import policy
from email.parser import BytesParser
from io import BytesIO

from PIL import Image
import pytest
import native_worker
from database import connection
from test_auth import account
from test_inbox import SECRET
from test_inbox_oauth import APP_REFUSED, provider as provider, begin, finish_callback
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server
from test_rust_smtp import smtp_server as smtp_server, imap_server as imap_server, configure
from test_desktop_inbox import connect
from test_desktop_seat import seat


def dispatch(user, draft):
    """One native `lumen.inbox.process` run; 409 when this approved revision is not due."""
    with connection(user["id"]) as db:
        due = db.execute(
            """SELECT 1 FROM mail_drafts WHERE id=%s AND revision=%s AND approved_revision=%s
            AND state IN ('queued','scheduled') AND scheduled_at<=now()""",
            (draft["id"], draft["revision"], draft["revision"]),
        ).fetchone()
    if not due:
        return {"status": 409}
    result = subprocess.run([str(native_worker.binary()), "worker", "--once", "inbox"],
                            env=native_worker.environment(), text=True, capture_output=True, timeout=60)
    assert SECRET not in result.stdout + result.stderr
    assert result.returncode == 0, result.stderr
    with connection(user["id"]) as db:
        row = db.execute("SELECT state,revision,detail FROM mail_drafts WHERE id=%s", (draft["id"],)).fetchone()
    return {"result": dict(row)}


def prepare(imap_server, smtp_server, request, monkeypatch, tmp_path):
    smtp_server["delivery"] = True
    owner, user, cfg, _ = configure(imap_server, smtp_server, monkeypatch, tmp_path)
    native = request.getfixturevalue("rust_server")
    body = {
        "id": str(uuid4()),
        "account_id": cfg["id"],
        "recipients": ["to@example.test"],
        "cc": ["cc@example.test"],
        "bcc": ["blind@example.test"],
        "subject": "Grüsse aus 日本語",
        "body": "Hello\n.\nEnd",
    }
    created = native.post("/api/inbox/drafts", headers=auth(owner), json=body)
    created.raise_for_status()
    return owner, user, body, created.json(), native


def approve(owner, user, value, native):
    result = native.post(
        "/api/inbox/drafts/" + value["id"] + "/approve",
        headers=auth(owner),
        json={"revision": value["revision"]},
    )
    result.raise_for_status()
    value = result.json()
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (value["id"],)
        )
    return value


# `local`: files of the apps may stay local (docs/storage.md), a mail with attachments needs no extra storage.
@pytest.mark.parametrize("regular,local", [(False, False), (True, False), (True, True)])
def test_native_mime_delivery_preserves_headers_inline_and_binary(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path, regular, local
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    if local:
        with connection() as db:
            db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
            db.execute("UPDATE storage_classes SET target_id='local-data' WHERE name='app_data'")
    binary = bytes(range(256)) * 1000
    name = "Grüsse " + ("日本語" * 30) + ".bin"
    image = BytesIO()
    Image.new("RGB", (2, 3), "green").save(image, format="PNG")
    image = image.getvalue()
    cid = str(uuid4())
    parts = [(cid, "Inline.png", image, True)]
    if regular:
        parts.insert(0, (str(uuid4()), name, binary, False))
    for identity, filename, data, inline in parts:
        result = owner.post(
            "/api/inbox/drafts/" + value["id"] + "/attachments/" + identity,
            params={"name": filename, "revision": value["revision"], "size": len(data), "inline": inline},
            content=data,
        )
        result.raise_for_status()
        value = result.json()
    changed = native.put(
        "/api/inbox/drafts/" + value["id"],
        headers=auth(owner),
        json={
            **body,
            "revision": value["revision"],
            "body_html": f'<p>Hello<br>.<br>End</p><img src="cid:{cid}@lumen.invalid">',
        },
    )
    changed.raise_for_status()
    value = approve(owner, user, changed.json(), native)
    result = dispatch(user, value)
    assert result["result"]["state"] == "accepted", result
    raw = smtp_server["messages"][0]
    parsed = BytesParser(policy=policy.default).parsebytes(raw)
    assert str(parsed["Subject"]) == body["subject"] and parsed["Bcc"] is None
    assert {v.split(b"<")[1].split(b">")[0] for v in smtp_server["recipients"]} == {
        b"to@example.test",
        b"cc@example.test",
        b"blind@example.test",
    }
    assert str(parsed["Message-ID"]) == "<" + value["id"] + "@lumen.invalid>"
    assert "Hello" in parsed.get_body(preferencelist=("plain",)).get_content()
    assert "cid:" + cid + "@lumen.invalid" in parsed.get_body(preferencelist=("html",)).get_content()
    files = [p for p in parsed.walk() if p.get_content_disposition() in ("attachment", "inline")]
    assert {p.get_filename(): p.get_payload(decode=True) for p in files} == {
        filename: data for _, filename, data, _ in parts
    }
    assert int(smtp_server["senders"][0].split(b"SIZE=")[1]) == len(raw)
    assert dispatch(user, value)["status"] == 409 and len(smtp_server["messages"]) == 1


UNCLEAR = "Versand unklar. Im Postfach prüfen; kein automatischer erneuter Versand."
# Refusals of the database, at the moment the accepted send is written down.
NOT_WRITTEN = {
    "not_written": "CREATE TRIGGER refuse_accepted BEFORE UPDATE ON mail_drafts FOR EACH ROW "
    "WHEN (NEW.state='accepted') EXECUTE FUNCTION refuse_accepted()",
    "not_committed": "CREATE CONSTRAINT TRIGGER refuse_accepted AFTER UPDATE ON mail_drafts DEFERRABLE INITIALLY "
    "DEFERRED FOR EACH ROW WHEN (NEW.state='accepted') EXECUTE FUNCTION refuse_accepted()",
}


@pytest.mark.parametrize(
    "failure,reason",
    [
        # From the closing dot on, and no clear answer or no record of it: the provider may have the mail.
        ("lost_reply", None),
        ("garbled_reply", None),
        ("not_written", None),
        ("not_committed", None),
        # Everything before the dot, and a refusal in answer to it: nothing was sent, with the reason.
        ("login", "Der Mailanbieter hat die Anmeldung abgelehnt."),
        ("reject_sender", "Der Mailanbieter hat den Absender abgelehnt."),
        ("reject_recipient", "Mindestens ein Empfänger wurde abgelehnt."),
        ("size", "Die Nachricht überschreitet das Größenlimit des Mailanbieters. Anhänge verkleinern oder als Link "
                 "teilen und erneut prüfen."),
        ("refuse_data", "Der Mailanbieter hat die Übertragung abgelehnt."),
        ("attachment", "Ein Anhang konnte nicht vollständig gelesen werden."),
        ("cut_body", "Die SMTP-Verbindung ist gescheitert."),
        ("refused_message", "Der Mailanbieter hat die Nachricht abgelehnt."),
    ],
)
def test_native_smtp_failure_says_whether_the_mail_left_and_never_repeats(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path, failure, reason
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    if failure in ("attachment", "cut_body"):
        # For the cut: far more than the two sockets hold, so that the body cannot be written out.
        data = b"data" if failure == "attachment" else b"x" * (16 * 1024 * 1024)
        with connection() as db:  # the test's store is a small one
            db.execute("UPDATE storage_targets SET budget_bytes=%s WHERE kind='filesystem'", (100_000_000,))
        added = owner.post(
            "/api/inbox/drafts/" + value["id"] + "/attachments/" + str(uuid4()),
            params={"name": "a.bin", "revision": value["revision"], "size": len(data), "inline": False},
            content=data,
        )
        added.raise_for_status()
        value = added.json()
    value = approve(owner, user, value, native)
    if failure == "attachment":
        with connection() as db:
            db.execute("UPDATE inbox_draft_attachments SET sha256=repeat('0',64) WHERE draft_id=%s", (value["id"],))
    knobs = {
        "lost_reply": ("lost_reply", True),
        "garbled_reply": ("dot_reply", b"what\r\n"),
        "login": ("reject", True),
        "reject_sender": ("reject_sender", True),
        "reject_recipient": ("reject_recipient", True),
        "size": ("size", 100),
        "refuse_data": ("refuse_data", True),
        "refused_message": ("dot_reply", b"554 not this one\r\n"),
    }
    if failure in knobs:
        smtp_server[knobs[failure][0]] = knobs[failure][1]
    if failure == "cut_body":
        smtp_server["cut_body"], smtp_server["size"] = True, 100_000_000
    if failure in NOT_WRITTEN:
        with connection() as db:
            db.execute("CREATE FUNCTION refuse_accepted() RETURNS trigger LANGUAGE plpgsql AS "
                       "$$ BEGIN RAISE EXCEPTION 'not now'; END $$")
            db.execute(NOT_WRITTEN[failure])
    try:
        result = dispatch(user, value)
    finally:
        if failure in NOT_WRITTEN:
            with connection() as db:
                db.execute("DROP FUNCTION refuse_accepted CASCADE")
    state, detail = result["result"]["state"], result["result"]["detail"]
    assert (state, detail) == (
        ("uncertain", UNCLEAR) if reason is None else ("pending", reason + " Es wurde nichts versendet.")
    ), result
    # Only where the closing dot went out did the server get a whole message.
    count = len(smtp_server.get("messages", []))
    assert count == (reason is None or failure == "refused_message")
    assert dispatch(user, value)["status"] == 409 and len(smtp_server.get("messages", [])) == count
    if failure == "reject_recipient":
        # A new try starts without the reason of the last one: taken back in time, the draft says nothing of it.
        assert approve(owner, user, {"id": value["id"], **result["result"]}, native)["detail"] == ""


def test_a_hanging_outbox_holds_up_nobody_elses_mail(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    other, stranger = account()
    with connection() as db:
        targets = db.execute("SELECT imap_target,smtp_target FROM mail_accounts WHERE id=%s",
                             (body["account_id"],)).fetchone()
    second = dict(id=str(uuid4()), title="Second", address="owner@example.test", username="synthetic-user",
                  password=SECRET, store_credentials=True,
                  imap_target=str(targets["imap_target"]), smtp_target=str(targets["smtp_target"]))
    other.post("/api/inbox/accounts", json=second).raise_for_status()
    smtp_server["hold_mail"] = True
    first = approve(owner, user, value, native)
    runner = threading.Thread(target=native_worker.step, args=("inbox",))
    runner.start()
    try:
        assert smtp_server["waiting"].wait(30)
        created = native.post("/api/inbox/drafts", headers=auth(other),
                              json=body | {"id": str(uuid4()), "account_id": second["id"]})
        created.raise_for_status()
        theirs = approve(other, stranger, created.json(), native)
        deadline = time.monotonic() + 12
        while stored(stranger, theirs)["state"] != "accepted" and time.monotonic() < deadline:
            time.sleep(0.1)
        assert stored(stranger, theirs)["state"] == "accepted" and stored(user, first)["state"] == "sending"
    finally:
        smtp_server["release"].set()
        runner.join(60)
    assert stored(user, first)["state"] == "accepted" and len(smtp_server["messages"]) == 2


UNREACHABLE = "Die SMTP-Verbindung ist gescheitert."
UNCONFIRMED = "Der Anbieter bestätigt die Anmeldung gerade nicht."
WAITS = (" Es wurde noch nichts versendet. Lumen versucht es später noch einmal, höchstens bis eine Stunde "
         "nach dem Versandzeitpunkt.")
GIVEN_UP = ("Die Mail ließ sich nicht innerhalb einer Stunde nach dem Versandzeitpunkt übergeben, darum versucht "
            "Lumen es nicht mehr von selbst. Es wurde nichts versendet.")


def stored(user, value):
    with connection(user["id"]) as db:
        return db.execute("SELECT state,revision,approved_revision,scheduled_at,detail FROM mail_drafts WHERE id=%s",
                          (value["id"],)).fetchone()


def pass_time(user, value, minutes):
    """As if this much time had gone by: her time and the last try move back together."""
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=scheduled_at-%s*interval '1 minute',"
                   "started=started-%s*interval '1 minute' WHERE id=%s", (minutes, minutes, value["id"]))


def notices(user):
    with connection() as db:
        return db.execute("SELECT title,body FROM notifications WHERE user_id=%s AND source_key LIKE 'inbox-send:%%'",
                          (user["id"],)).fetchall()


@pytest.mark.parametrize("outage,later", [("down", False), ("down", True), ("busy_login", False),
                                          ("wrong_certificate", False)])
def test_an_outage_before_the_handover_is_waited_out_and_the_mail_goes_once(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path, outage, later
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    if later:  # „Später senden“: the other state a released mail waits in
        when = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        result = native.post("/api/inbox/drafts/" + value["id"] + "/approve", headers=auth(owner),
                             json={"revision": value["revision"], "send_at": when})
        result.raise_for_status()
        value = result.json()
        with connection(user["id"]) as db:
            db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (value["id"],))
    else:
        value = approve(owner, user, value, native)
    released = stored(user, value)
    smtp_server[outage] = True
    dispatch(user, value)
    waiting = stored(user, value)
    # Released as before: the same state, revision and time, and she reads why it has not gone yet.
    assert waiting == {**released, "detail": UNREACHABLE + WAITS}
    assert waiting["state"] == ("scheduled" if later else "queued") and waiting["approved_revision"] == value["revision"]
    assert not notices(user) and not smtp_server.get("senders")
    # The pause holds: the worker comes by and nothing asks the server.
    tries = smtp_server["connections"]
    native_worker.step("inbox")
    assert smtp_server["connections"] == tries == 1
    # It grows: two minutes late, the next try is two minutes away.
    pass_time(user, value, 2)
    native_worker.step("inbox")
    assert smtp_server["connections"] == 2
    pass_time(user, value, 1)
    native_worker.step("inbox")
    assert smtp_server["connections"] == 2
    smtp_server[outage] = False
    pass_time(user, value, 2)
    # Each of these runs is a new worker process: what waits outlives a restart.
    native_worker.step("inbox")
    native_worker.step("inbox")
    sent = stored(user, value)
    assert (sent["state"], sent["detail"]) == ("accepted", "") and len(smtp_server["messages"]) == 1
    assert smtp_server["connections"] == 3 and not notices(user)


@pytest.mark.usefixtures("isolated_database")
def test_the_clock_queues_no_send_while_a_mail_waits(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    value = approve(owner, user, value, native)
    smtp_server["down"] = True
    dispatch(user, value)
    with connection() as db:
        native_worker.apply_schema(db)
    native_worker.housekeeping()
    assert native_worker.drain("inbox") == 0
    smtp_server["down"] = False
    pass_time(user, value, 2)
    native_worker.housekeeping()
    assert native_worker.drain("inbox") == 1
    assert stored(user, value)["state"] == "accepted" and len(smtp_server["messages"]) == 1


def test_after_an_hour_the_mail_comes_back_and_is_never_sent_late(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    value = approve(owner, user, value, native)
    smtp_server["down"] = True
    dispatch(user, value)
    pass_time(user, value, 54)
    native_worker.step("inbox")
    assert stored(user, value)["state"] == "queued" and not notices(user)
    pass_time(user, value, 2)  # the last try, five minutes before the hour ends
    native_worker.step("inbox")
    back = stored(user, value)
    assert (back["state"], back["detail"]) == ("pending", UNREACHABLE + " " + GIVEN_UP)
    assert back["approved_revision"] is None and back["scheduled_at"] is None
    assert back["revision"] == value["revision"] + 1
    [notice] = notices(user)
    assert notice["title"] == "Mailversand bitte prüfen" and notice["body"].startswith(back["detail"])
    smtp_server["down"] = False
    native_worker.step("inbox")
    assert not smtp_server.get("messages") and smtp_server["connections"] == 3

    # The worker was away for hours: one that waited is not sent any more, and nothing even asks the server.
    value = approve(owner, user, {"id": value["id"], "revision": back["revision"]}, native)
    assert stored(user, value)["detail"] == ""
    smtp_server["down"] = True
    dispatch(user, value)
    smtp_server["down"] = False
    pass_time(user, value, 180)
    tries = smtp_server["connections"]
    native_worker.step("inbox")
    back = stored(user, value)
    assert (back["state"], back["detail"]) == ("pending", GIVEN_UP), back
    assert smtp_server["connections"] == tries and not smtp_server.get("messages") and len(notices(user)) == 2
    # One that never had to wait goes out however late the worker comes, as before.
    value = approve(owner, user, {"id": value["id"], "revision": back["revision"]}, native)
    pass_time(user, value, 180)
    native_worker.step("inbox")
    assert stored(user, value)["state"] == "accepted" and len(smtp_server["messages"]) == 1


def test_she_takes_back_or_changes_a_waiting_mail_and_a_worker_that_died_repeats_nothing(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    path = "/api/inbox/drafts/" + value["id"]
    value = approve(owner, user, value, native)
    smtp_server["down"] = True
    dispatch(user, value)
    # With the revision she had before the try: nothing happened to her draft.
    cancelled = native.post(path + "/cancel", headers=auth(owner), json={"revision": value["revision"]})
    assert cancelled.status_code == 200, cancelled.text
    assert (cancelled.json()["state"], cancelled.json()["detail"]) == ("pending", "")
    smtp_server["down"] = False
    pass_time(user, value, 10)
    native_worker.step("inbox")
    assert not smtp_server.get("messages") and smtp_server["connections"] == 1
    changed = native.put(path, headers=auth(owner),
                         json={**body, "subject": "Changed", "revision": cancelled.json()["revision"]})
    changed.raise_for_status()
    value = approve(owner, user, changed.json(), native)
    native_worker.step("inbox")
    [raw] = smtp_server["messages"]
    assert str(BytesParser(policy=policy.default).parsebytes(raw)["Subject"]) == "Changed"

    # Killed in the middle of a try: how far it got is not known, so it is never taken up again.
    second = {**body, "id": str(uuid4())}
    created = native.post("/api/inbox/drafts", headers=auth(owner), json=second)
    created.raise_for_status()
    value = approve(owner, user, created.json(), native)
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET state='sending',started=now()-interval '10 minutes',revision=revision+1 "
                   "WHERE id=%s", (value["id"],))
    tries = smtp_server["connections"]
    native_worker.step("inbox")
    native.get("/api/inbox/drafts", headers=auth(owner)).raise_for_status()
    assert stored(user, value)["state"] == "uncertain"
    native_worker.step("inbox")
    assert smtp_server["connections"] == tries and len(smtp_server["messages"]) == 1


@pytest.mark.parametrize("status,error,said", [
    (503, "temporarily_unavailable", UNCONFIRMED),
    # A secret Microsoft turns down is named, and the mail waits for the administration to enter another one.
    (401, "invalid_client", APP_REFUSED),
])
def test_a_provider_that_does_not_renew_for_now_keeps_the_mail_released(provider, request, status, error, said):
    """The send ends at the renewal, before any connection: no mail server is reached. A token does come later only in
    real life, the server of a provider sign-in being the provider's own."""
    owner, user = account()
    provider["token_changes"] = {"expires_in": 60}
    flow, browser, params = begin(owner, provider)
    finish_callback(browser, params)
    confirmed = owner.post("/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
                           json=dict(title="Synthetic", store_credentials=True))
    confirmed.raise_for_status()
    native = request.getfixturevalue("rust_server")
    body = {"id": str(uuid4()), "account_id": confirmed.json()["id"], "recipients": ["to@example.test"],
            "subject": "Synthetic", "body": "Hello"}
    created = native.post("/api/inbox/drafts", headers=auth(owner), json=body)
    created.raise_for_status()
    value = approve(owner, user, created.json(), native)
    provider["refused"] = (status, {"error": error})
    dispatch(user, value)
    waiting = stored(user, value)
    assert (waiting["state"], waiting["revision"], waiting["approved_revision"], waiting["detail"]) == (
        "queued", value["revision"], value["revision"], said + WAITS), waiting
    asked = len(provider["calls"])
    native_worker.step("inbox")
    assert len(provider["calls"]) == asked
    pass_time(user, value, 2)
    native_worker.step("inbox")
    assert len(provider["calls"]) == asked + 1 and stored(user, value)["state"] == "queued"
    # The provider's own no ends the wait at once.
    provider["refused"] = (400, {"error": "invalid_grant"})
    pass_time(user, value, 5)
    native_worker.step("inbox")
    back = stored(user, value)
    assert back["state"] == "pending" and back["detail"].startswith("Die Anmeldung wurde beendet"), back
    assert back["detail"].endswith("Es wurde nichts versendet.")


def test_a_token_that_cannot_be_renewed_means_nothing_was_sent(provider, request):
    """No mail server is reached: the send ends at the renewal, before any connection."""
    owner, user = account()
    provider["token_changes"] = {"expires_in": 60}
    flow, browser, params = begin(owner, provider)
    finish_callback(browser, params)
    confirmed = owner.post("/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
                           json=dict(title="Synthetic", store_credentials=True))
    confirmed.raise_for_status()
    native = request.getfixturevalue("rust_server")
    body = {"id": str(uuid4()), "account_id": confirmed.json()["id"], "recipients": ["to@example.test"],
            "subject": "Synthetic", "body": "Hello"}
    created = native.post("/api/inbox/drafts", headers=auth(owner), json=body)
    created.raise_for_status()
    value = approve(owner, user, created.json(), native)
    provider["token_changes"] = {"token_type": "revoked"}
    result = dispatch(user, value)
    assert (result["result"]["state"], result["result"]["detail"]) == (
        "pending",
        "Anbieterzugang abgelaufen oder widerrufen. Konto erneut verbinden. Es wurde nichts versendet.",
    ), result


@pytest.mark.parametrize("change", ["device", "account", "early"])
def test_native_dispatch_rechecks_approval_before_smtp(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path, change
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    device, desktop = connect(owner, user, ["inbox"])
    seat(device["id"])
    result = native.post(
        "/api/inbox/drafts/" + value["id"] + "/approve",
        headers=auth(desktop),
        json={"revision": value["revision"]},
    )
    result.raise_for_status()
    value = result.json()
    if change != "early":
        with connection(user["id"]) as db:
            db.execute(
                "UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (value["id"],)
            )
    if change == "device":
        owner.put(
            "/api/devices/" + device["id"] + "/permissions", json={"capabilities": []}
        ).raise_for_status()
    if change == "account":
        with connection(user["id"]) as db:
            db.execute("UPDATE mail_accounts SET revision=revision+1 WHERE id=%s", (body["account_id"],))
    outcome = dispatch(user, value)
    if change == "early":
        assert outcome["status"] == 409
    else:
        assert (
            outcome["result"]["state"] == "pending" and outcome["result"]["revision"] == value["revision"] + 1
        ), outcome
        assert dispatch(user, value)["status"] == 409
    assert not smtp_server.get("messages") and not smtp_server["logins"]


@pytest.mark.parametrize("login", [None, "another-user"])
def test_a_new_password_keeps_the_approval_and_another_login_does_not(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path, login
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    value = approve(owner, user, value, native)
    # The stand-in knows one password; entering it anew is a new sign-in all the same.
    change = {"title": "Kept", "password": SECRET, **({"username": login} if login else {}),
              "revision": native.get("/api/inbox/accounts", headers=auth(owner)).json()[0]["revision"]}
    native.patch("/api/inbox/accounts/" + body["account_id"] + "/settings",
                 headers=auth(owner), json=change).raise_for_status()
    result = dispatch(user, value)["result"]
    assert result["state"] == ("pending" if login else "accepted"), result
    assert len(smtp_server.get("messages", [])) == (0 if login else 1)


def test_existing_background_job_uses_native_delivery_once(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    value = approve(owner, user, value, native)
    native_worker.step("inbox")
    native_worker.step("inbox")
    assert len(smtp_server["messages"]) == 1
    with connection(user["id"]) as db:
        row = db.execute("SELECT state,revision FROM mail_drafts WHERE id=%s", (value["id"],)).fetchone()
    assert row["state"] == "accepted" and row["revision"] == value["revision"] + 1



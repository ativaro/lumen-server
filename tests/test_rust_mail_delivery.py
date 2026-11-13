"""Actual native SMTP delivery, parsed independently by Python's email parser."""

import subprocess
from uuid import uuid4
from email import policy
from email.parser import BytesParser
from io import BytesIO

from PIL import Image
import pytest
import native_worker
from server.db import connection
from test_inbox import SECRET
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server
from test_rust_smtp import smtp_server as smtp_server, imap_server as imap_server, configure
from test_desktop_inbox import connect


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


@pytest.mark.parametrize("regular", [False, True])
def test_native_mime_delivery_preserves_headers_inline_and_binary(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path, regular
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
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


@pytest.mark.parametrize("failure", ["lost_reply", "reject_recipient", "size"])
def test_native_smtp_failure_does_not_repeat_send(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path, failure
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    smtp_server[failure] = 100 if failure == "size" else True
    value = approve(owner, user, value, native)
    result = dispatch(user, value)
    assert result["result"]["state"] == ("uncertain" if failure == "lost_reply" else "pending"), result
    count = len(smtp_server.get("messages", []))
    assert count == (1 if failure == "lost_reply" else 0)
    assert dispatch(user, value)["status"] == 409 and len(smtp_server.get("messages", [])) == count


@pytest.mark.parametrize("change", ["device", "account", "early"])
def test_native_dispatch_rechecks_approval_before_smtp(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path, change
):
    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    device, desktop = connect(owner, user, ["inbox"])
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


def test_native_forwarded_mime_keeps_original_layout_and_comment(
    inbox_target, smtp_server, imap_server, request, monkeypatch, tmp_path
):
    from psycopg.types.json import Jsonb
    from server.mail_forward import snapshot

    owner, user, body, value, native = prepare(imap_server, smtp_server, request, monkeypatch, tmp_path)
    original = snapshot(
        {
            "subject": "Angebot",
            "sender": "Sender <sender@example.test>",
            "to": "to@example.test",
            "sent": "2026-11-08",
            "body": "Originaltext",
            "body_html": '<table><tr><td><strong>Originaltext</strong><img src="https://example.test/a.png"></td></tr></table>',
        }
    )
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_drafts SET body=%s,details=details||%s WHERE id=%s",
            ("Mein Kommentar", Jsonb({"forwarded": original}), value["id"]),
        )
    value = approve(owner, user, value, native)
    assert dispatch(user, value)["result"]["state"] == "accepted"
    parsed = BytesParser(policy=policy.default).parsebytes(smtp_server["messages"][0])
    plain = parsed.get_body(preferencelist=("plain",)).get_content()
    html = parsed.get_body(preferencelist=("html",)).get_content()
    assert "Mein Kommentar" in plain and "Originaltext" in plain and "Weitergeleitete Nachricht" in plain
    assert "<table>" in html and "https://example.test/a.png" in html and "<blockquote>" in html

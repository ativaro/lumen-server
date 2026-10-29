from email.message import EmailMessage
from email.policy import SMTP
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import pytest
from server import inbox, mail_transport, inbox_processing
from server.db import connection
from server.devices import token_user
from server.mcp import caller, lumen_inbox_accounts, lumen_inbox_draft, lumen_inbox_folders
from test_auth import account

SECRET = "synthetic-mail-secret-719"


def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    owner, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    monkeypatch.setattr(inbox, "resolve", lambda _: "192.0.2.1")
    target_ids = {}
    for protocol, port in [("imap", 993), ("smtp", 465)]:
        response = owner.post(
            "/api/inbox/targets", json=dict(host=uuid4().hex + ".mail.test", port=port, protocol=protocol)
        )
        assert response.status_code == 200, response.text
        target_ids[protocol] = response.json()["id"]
    cfg = dict(
        id=str(uuid4()),
        title="Synthetic inbox",
        address="owner@example.test",
        username="synthetic-user",
        password=SECRET,
        imap_target=target_ids["imap"],
        smtp_target=target_ids["smtp"],
        store_credentials=True,
    )
    created = owner.post("/api/inbox/accounts", json=cfg)
    assert created.status_code == 200, created.text
    assert SECRET not in created.text and "synthetic-user" not in created.text
    return owner, user, cfg


def test_private_accounts_revoke_device_scope_and_no_secret_echo(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    other, _ = account()
    assert (
        other.post("/api/inbox/targets", json=dict(host="mail.test", port=993, protocol="imap")).status_code
        == 403
    )
    assert other.get("/api/inbox/accounts").json() == []
    assert owner.post("/api/inbox/accounts", json={**cfg, "store_credentials": False}).status_code == 422
    assert owner.post("/api/inbox/accounts", json={**cfg, "password": SECRET + "\n"}).status_code == 422
    assert SECRET not in owner.post("/api/inbox/accounts", json={**cfg, "password": SECRET + "\n"}).text
    assert owner.post("/api/inbox/accounts", json=cfg).status_code == 200
    assert owner.post("/api/inbox/accounts", json={**cfg, "password": "changed"}).status_code == 409
    with connection() as db:
        row = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        assert SECRET not in row["config_cipher"] and inbox.credentials(row)["password"] == SECRET
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *args: (
            {"folders": [{"id": "INBOX", "name": "INBOX"}]}
            if args[-1]
            else {"messages": [], "validity": "7", "before": None}
        ),
    )
    assert owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages").status_code == 200
    assert other.get("/api/inbox/accounts/" + cfg["id"] + "/messages").status_code == 404
    device = owner.post("/api/devices", json={"name": "Inbox-only", "capabilities": ["inbox"]}).json()
    marker = caller.set(token_user(device["token"]))
    try:
        assert lumen_inbox_accounts()[0]["id"] == cfg["id"]
        assert lumen_inbox_folders(cfg["id"])["folders"][0]["id"] == "INBOX"
        proposal = lumen_inbox_draft(cfg["id"], str(uuid4()), ["reader@example.test"], "Subject", "Text")
        assert proposal["state"] == "pending"
        owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
        with pytest.raises(Exception) as denied:
            lumen_inbox_accounts()
        assert denied.value.status_code == 403
        with pytest.raises(Exception) as denied:
            lumen_inbox_folders(cfg["id"])
        assert denied.value.status_code == 403
    finally:
        caller.reset(marker)
    owner.delete("/api/inbox/targets/" + cfg["imap_target"])
    assert owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages").status_code == 403
    owner.delete("/api/inbox/accounts/" + cfg["id"])
    assert owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages").status_code == 404
    with connection() as db:
        assert (
            db.execute("SELECT config_cipher FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()[
                "config_cipher"
            ]
            == ""
        )


def test_exact_draft_single_approval_uncertain_no_replay(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    other, _ = account()
    sent = []
    monkeypatch.setattr(mail_transport, "send", lambda *args: sent.append(args))
    body = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["reader@example.test"],
        subject="Exact subject",
        body="Exact body",
    )
    response = owner.post("/api/inbox/drafts", json=body)
    assert response.status_code == 200 and response.json()["state"] == "pending" and not sent
    assert owner.post("/api/inbox/drafts", json=body).status_code == 200
    assert owner.post("/api/inbox/drafts", json={**body, "body": "Altered"}).status_code == 409
    assert (
        owner.post(
            "/api/inbox/drafts", json={**body, "subject": "Bad\r\nBcc: other@example.test"}
        ).status_code
        == 422
    )
    assert (
        owner.post("/api/inbox/drafts", json={**body, "recipients": ["bad\r\n@example.test"]}).status_code
        == 422
    )
    path = "/api/inbox/drafts/" + body["id"] + "/approve"
    assert other.post(path, json={"revision": 1}).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: owner.post(path, json={"revision": 1}).status_code, range(2)))
    assert sorted(statuses) == [200, 409] and not sent
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (body["id"],))
    inbox_processing.process()
    assert len(sent) == 1
    assert sent[0][2]["body"] == "Exact body"
    assert owner.post(path, json={"revision": 1}).status_code == 409 and len(sent) == 1

    def fail(*args):
        raise OSError("remote echo " + SECRET)

    monkeypatch.setattr(mail_transport, "send", fail)
    second = owner.post("/api/inbox/drafts", json={**body, "id": str(uuid4())}).json()
    result = owner.post("/api/inbox/drafts/" + second["id"] + "/approve", json={"revision": 1})
    assert result.json()["state"] == "queued" and SECRET not in result.text
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (second["id"],))
    inbox_processing.process()
    latest = owner.get("/api/inbox/drafts").json()
    assert next(row for row in latest if row["id"] == second["id"])["state"] == "uncertain"
    assert (
        owner.post("/api/inbox/drafts/" + second["id"] + "/approve", json={"revision": 1}).status_code == 409
    )
    pending = owner.post("/api/inbox/drafts", json={**body, "id": str(uuid4())}).json()
    with connection() as db:
        db.execute(
            "UPDATE mail_drafts SET state='sending',started=now()-interval '5 minutes' WHERE id=%s",
            (pending["id"],),
        )
    rows = owner.get("/api/inbox/drafts").json()
    assert next(r for r in rows if r["id"] == pending["id"])["state"] == "uncertain"


def test_mime_is_text_and_bounds():
    raw = b"Subject: =?utf-8?b?R3LDvMOfZQ==?=\r\nFrom: a@example.test\r\n\r\n"
    assert mail_transport.parsed_message(raw)["subject"] == "Grüße"
    parser = mail_transport.MailText()
    parser.feed('<p>Hello</p><img src="https://tracker.test/a"><script>attack()</script>')
    assert "".join(parser.parts).strip() == "Hello"
    assert parser.images == [{"src": "https://tracker.test/a", "alt": ""}]
    with pytest.raises(ValueError):
        mail_transport.parsed_message(b"x" * (mail_transport.MAX_MAIL + 1))


def test_attachments_stay_private_downloads_and_recheck_revocation(monkeypatch, tmp_path):
    owner, _, cfg = setup(monkeypatch, tmp_path)
    other, _ = account()
    mail = EmailMessage()
    mail.set_content("Visible text")
    data = b"<script>no execution</script>\x00binary"
    mail.add_attachment(data, maintype="text", subtype="html", filename="../../日本語.html")

    def read(target, config, before, uid, validity, attachment, folder, listing):
        assert uid == 42 and validity == 7 and attachment == 0
        return {"name": "../../日本語.html", "section": "2", "encoding": "binary", "size": len(data)}

    monkeypatch.setattr(mail_transport, "stream_attachment", lambda *a: (part for part in [data]))
    monkeypatch.setattr(mail_transport, "inbox", read)
    path = "/api/inbox/accounts/" + cfg["id"] + "/messages/42/attachments/0?validity=7"
    response = owner.get(path)
    assert response.status_code == 200 and response.content == data
    assert response.headers["content-type"] == "application/octet-stream"
    assert (
        "attachment;" in response.headers["content-disposition"]
        and ".." not in response.headers["content-disposition"]
    )
    assert (
        response.headers["cache-control"] == "no-store"
        and response.headers["x-content-type-options"] == "nosniff"
    )
    assert other.get(path).status_code == 404
    owner.delete("/api/inbox/targets/" + cfg["imap_target"])
    assert owner.get(path).status_code == 403


def test_mail_folder_names_are_opaque_bounded_and_quoted():
    from types import SimpleNamespace
    import base64

    names = mail_transport.mailbox_folders(
        SimpleNamespace(
            list=lambda: (
                "OK",
                [
                    b'(\\HasNoChildren) "/" INBOX',
                    b'(\\Noselect) "/" "Container"',
                    b'(\\HasNoChildren) "/" "Projekte &- Arbeit"',
                    b'() NIL "&ZeVnLIqe-"',
                    (b'() "/" {7}', b"Archive"),
                    b'() "/" "A\\"B"',
                ],
            )
        )
    )
    assert [row["name"] for row in names["folders"]] == [
        "INBOX",
        "Projekte & Arbeit",
        "日本語",
        "Archive",
        'A"B',
    ]
    assert mail_transport.folder_name(names["folders"][-1]["id"]) == b'"A\\"B"'
    for invalid in ("!!!", "x" * 1500, base64.urlsafe_b64encode(b"INBOX\r\nDELETE x").decode()):
        with pytest.raises(Exception) as error:
            mail_transport.folder_name(invalid)
        assert error.value.status_code == 400


@pytest.mark.parametrize("oauth_login", [False, True])
def test_verified_tls_imap_uid_and_smtp_for_ssl_and_starttls(monkeypatch, tmp_path, oauth_login):
    from datetime import datetime, timedelta, timezone
    import socketserver
    import ssl
    import threading
    import base64
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mail.test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("mail.test")]), False)
        .sign(key, hashes.SHA256())
    )
    certfile = tmp_path / "mail.crt"
    keyfile = tmp_path / "mail.key"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile, keyfile)
    monkeypatch.setenv("SSL_CERT_FILE", str(certfile))
    monkeypatch.setattr(mail_transport, "resolve", lambda _: "127.0.0.1")
    mail = EmailMessage()
    mail["Subject"] = "Real TLS"
    mail["From"] = "sender@example.test"
    mail.set_content("Bounded body")
    attachment_data = b"\x00Synthetic attachment\xff"
    mail.add_attachment(attachment_data, maintype="application", subtype="octet-stream", filename="proof.bin")
    payload = mail.as_bytes(policy=SMTP)
    received = []
    commands = []

    class Handler(socketserver.StreamRequestHandler):
        def setup(self):
            if self.server.tls == "ssl":
                self.request = ctx.wrap_socket(self.request, server_side=True)
            super().setup()

        def out(self, value):
            self.wfile.write(value)
            self.wfile.flush()

        def handle(self):
            protocol = self.server.protocol
            self.out(b"* OK synthetic IMAP\r\n" if protocol == "imap" else b"220 mail.test synthetic\r\n")
            while line := self.rfile.readline(10000):
                if protocol == "imap":
                    tag, command = line.split(b" ", 1)
                    command = command.strip()
                    commands.append(command.split(b" ", 1)[0])
                    if command == b"CAPABILITY":
                        self.out(b"* CAPABILITY IMAP4rev1 STARTTLS\r\n")
                    elif command.startswith(b"LIST"):
                        self.out(b'* LIST (\\HasNoChildren) "/" "INBOX"\r\n* LIST () "/" "Archive"\r\n')
                    elif command.startswith(b"EXAMINE"):
                        self.out(b"* 1 EXISTS\r\n* OK [UIDVALIDITY 7] Valid\r\n")
                    elif command.startswith(b"UID SEARCH"):
                        self.out(b"* SEARCH 42\r\n")
                    elif command.startswith(b"UID FETCH"):
                        import re

                        if b"BODYSTRUCTURE" in command:
                            data = payload.split(b"\r\n\r\n")[0] + b"\r\n\r\n"
                            shape = (
                                b'(("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "7BIT" 14 1)("APPLICATION" "OCTET-STREAM" NIL NIL NIL "BASE64" '
                                + str(len(base64.encodebytes(attachment_data))).encode()
                                + b' NIL ("ATTACHMENT" ("FILENAME" "proof.bin"))) "MIXED")'
                            )
                            field = (
                                b"FLAGS () BODYSTRUCTURE "
                                + shape
                                + b" BODY[HEADER.FIELDS (SUBJECT FROM TO DATE)]"
                            )
                        elif b"BODY.PEEK[" in command and b"HEADER.FIELDS" not in command:
                            part = re.search(rb"BODY.PEEK\[(\d+)\]<([0-9]+)\.([0-9]+)>", command)
                            raw = (
                                b"Bounded body\r\n"
                                if part[1] == b"1"
                                else base64.encodebytes(attachment_data)
                            )
                            offset, amount = int(part[2]), int(part[3])
                            data = raw[offset : offset + amount]
                            field = b"BODY[" + part[1] + b"]<" + part[2] + b">"
                        else:
                            data = payload.split(b"\r\n\r\n")[0] + b"\r\n\r\n"
                            field = b"BODY[HEADER.FIELDS (SUBJECT FROM TO DATE)]"
                        self.out(
                            b"* 1 FETCH (UID 42 "
                            + field
                            + b" {"
                            + str(len(data)).encode()
                            + b"}\r\n"
                            + data
                            + b")\r\n"
                        )
                    elif command.startswith(b"AUTHENTICATE XOAUTH2"):
                        assert isinstance(self.request, ssl.SSLSocket)
                        self.out(b"+ \r\n")
                        proof=base64.b64decode(self.rfile.readline(10000).strip())
                        assert proof==b"user=synthetic-user\x01auth=Bearer synthetic-oauth-access\x01\x01"
                    elif command.startswith(b"LOGIN"):
                        assert isinstance(self.request, ssl.SSLSocket)
                        assert SECRET.encode() in command
                    elif command.upper() == b"STARTTLS":
                        self.out(tag + b" OK Begin TLS\r\n")
                        self.rfile.close()
                        self.request = ctx.wrap_socket(self.request, server_side=True)
                        self.rfile = self.request.makefile("rb")
                        self.wfile = self.request.makefile("wb")
                        continue
                    self.out(tag + b" OK done\r\n")
                else:
                    command = line.strip()
                    if command.upper().startswith(b"EHLO"):
                        self.out(b"250-mail.test\r\n250-STARTTLS\r\n250 AUTH PLAIN\r\n")
                    elif command.upper() == b"STARTTLS":
                        self.out(b"220 Begin TLS\r\n")
                        self.rfile.close()
                        self.request = ctx.wrap_socket(self.request, server_side=True)
                        self.rfile = self.request.makefile("rb")
                        self.wfile = self.request.makefile("wb")
                    elif command.startswith(b"AUTH XOAUTH2"):
                        assert isinstance(self.request, ssl.SSLSocket)
                        proof=base64.b64decode(command.split()[-1])
                        assert proof==b"user=synthetic-user\x01auth=Bearer synthetic-oauth-access\x01\x01"
                        self.out(b"235 authenticated\r\n")
                    elif command.startswith(b"AUTH PLAIN"):
                        assert isinstance(self.request, ssl.SSLSocket)
                        assert base64.b64decode(command.split()[-1]).endswith(SECRET.encode())
                        self.out(b"235 authenticated\r\n")
                    elif command.upper() == b"DATA":
                        self.out(b"354 send\r\n")
                        data = b""
                        while (part := self.rfile.readline(10000)) != b".\r\n":
                            if not part:
                                break
                            data += part
                        received.append(data)
                        self.out(b"250 accepted\r\n")
                    else:
                        self.out(b"250 accepted\r\n")

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

        def handle_error(self, *args):
            pass  # Expected rejected TLS handshake in hostname test.

    cfg = dict(username="synthetic-user", password=SECRET)
    if oauth_login:
        from server import inbox_oauth
        monkeypatch.setattr(inbox_oauth,"access_token",lambda *args:"synthetic-oauth-access")
        cfg.update(id=str(uuid4()),user_id=str(uuid4()),auth_provider="google")
    for protocol in ("imap", "smtp"):
        for tls in ("ssl", "starttls"):
            server = Server(("127.0.0.1", 0), Handler)
            server.protocol = protocol
            server.tls = tls
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            target = dict(host="mail.test", port=server.server_address[1], protocol=protocol, tls=tls)
            try:
                if protocol == "imap":
                    folders = mail_transport.inbox(target, cfg, listing=True)
                    archive = folders["folders"][1]
                    assert archive["name"] == "Archive"
                    assert (
                        mail_transport.inbox(target, cfg, folder=archive["id"])["messages"][0]["folder"]
                        == archive["id"]
                    )
                    result = mail_transport.inbox(target, cfg)
                    assert result["messages"][0]["uid"] == 42 and result["validity"] == "7"
                    message = mail_transport.inbox(target, cfg, uid=42, validity=7)
                    assert message["body"] == "Bounded body\r\n"
                    downloaded = mail_transport.inbox(target, cfg, uid=42, validity=7, attachment=0)
                    assert downloaded["name"] == "proof.bin"
                    assert (
                        b"".join(
                            mail_transport.stream_attachment(
                                target, cfg, 42, 7, "INBOX", downloaded, lambda: None
                            )
                        )
                        == attachment_data
                    )
                    with pytest.raises(Exception) as changed:
                        mail_transport.inbox(target, cfg, uid=42, validity=8)
                    assert changed.value.status_code == 409
                    assert b"EXAMINE" in commands and b"SELECT" not in commands and b"STORE" not in commands
                else:
                    mail_transport.send(
                        target,
                        cfg,
                        dict(
                            id=uuid4(),
                            recipients=["reader@example.test"],
                            subject="TLS approval",
                            body="Reviewed body",
                        ),
                        "owner@example.test",
                    )
                    assert b"Reviewed body" in received[-1]
                with pytest.raises(ssl.SSLCertVerificationError):
                    with mail_transport.mail_client(
                        {**target, "host": "wrong.test"}, cfg["username"], SECRET
                    ):
                        pass
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
    assert len(received) == 2


pytestmark = pytest.mark.usefixtures("isolated_database")

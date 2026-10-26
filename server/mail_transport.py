"""Bounded IMAP/SMTP over verified, DNS-pinned TLS. Never logs protocol traffic."""

from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from email.message import EmailMessage
from email.utils import formatdate, formataddr
from html.parser import HTMLParser
import imaplib
import base64
import re
import smtplib
import socket
import ssl
import threading
from types import SimpleNamespace
from fastapi import HTTPException
from .service_access import resolve

MAX_MAIL = 2 * 1024**2
DEADLINE = 30


class BoundedIMAP(imaplib.IMAP4):
    def __init__(self, target, sock):
        self.prepared_socket = sock
        self.remaining = 4 * MAX_MAIL
        super().__init__(target["host"], target["port"], timeout=10)

    def _create_socket(self, timeout):
        return self.prepared_socket

    def read(self, size):
        if size < 0 or size > self.remaining:
            raise ValueError("IMAP response limit")
        self.remaining -= size
        return super().read(size)

    def readline(self):
        line = super().readline()
        self.remaining -= len(line)
        if self.remaining < 0:
            raise ValueError("IMAP response limit")
        return line


@contextmanager
def mail_client(target, username, password):
    host, port = target["host"], target["port"]
    ip = resolve(SimpleNamespace(hostname=host, port=port))
    sock = socket.create_connection((ip, port), timeout=10)
    client = None
    expired = threading.Event()

    def stop():
        expired.set()
        active = getattr(client, "sock", None) or sock
        try:
            active.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    timer = threading.Timer(DEADLINE, stop)
    timer.daemon = True
    timer.start()
    try:
        context = ssl.create_default_context()
        if target["tls"] == "ssl":
            sock = context.wrap_socket(sock, server_hostname=host)
        if target["protocol"] == "imap":
            client = BoundedIMAP(target, sock)
            if target["tls"] == "starttls":
                client.starttls(context)
            client.login(username, password)
        else:
            client = smtplib.SMTP(timeout=10)
            client._host = host
            client._get_socket = lambda *_: sock
            code, _ = client.connect(host, port)
            if code != 220:
                raise ValueError("SMTP greeting rejected")
            client.ehlo()
            if target["tls"] == "starttls":
                client.starttls(context=context)
                client.ehlo()
            client.login(username, password)
        yield client
        if expired.is_set():
            raise TimeoutError("Mail request deadline")
    finally:
        timer.cancel()
        try:
            if client:
                if target["protocol"] == "imap":
                    client.shutdown()
                else:
                    client.close()
        except OSError:
            pass  # A failed TLS handshake may already have closed the underlying descriptor.
        finally:
            sock.close()


class MailText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in ("br", "p", "div", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def parsed_message(raw, body=False, attachment=None):
    if len(raw) > MAX_MAIL:
        raise ValueError("Message limit")
    message = BytesParser(policy=policy.default).parsebytes(raw)
    attachments = [
        part
        for part in message.walk()
        if not part.is_multipart() and (part.get_filename() or part.get_content_disposition() == "attachment")
    ]
    if attachment is not None:
        if not 0 <= attachment < len(attachments):
            raise HTTPException(404, "Dieser Anhang ist nicht mehr vorhanden.")
        part = attachments[attachment]
        return {
            "data": part.get_payload(decode=True) or b"",
            "name": str(part.get_filename() or "attachment")[:200],
        }
    result = {
        key: str(message.get(header, ""))[:1000]
        for key, header in (("subject", "Subject"), ("sender", "From"), ("sent", "Date"), ("to", "To"), ("cc", "Cc"), ("reply_to", "Reply-To"),
                            ("message_id", "Message-ID"), ("in_reply_to", "In-Reply-To"), ("references", "References"))
    }
    if body:
        part = message.get_body(preferencelist=("plain", "html"))
        value = str(part.get_content()) if part else ""
        if part and part.get_content_type() == "text/html":
            parser = MailText()
            parser.feed(value)
            value = "".join(parser.parts)
        result["body"] = value[:120000]
        result["truncated"] = len(value) > 120000
        result["attachments"] = [
            {
                "id": index,
                "name": str(part.get_filename() or "attachment")[:200],
                "size": len(part.get_payload(decode=True) or b""),
            }
            for index, part in enumerate(attachments)
        ]
    return result


def folder_name(identity):
    try:
        if not isinstance(identity, str) or not 1 <= len(identity) <= 1400:
            raise ValueError()
        raw = (
            b"INBOX"
            if identity == "INBOX"
            else base64.b64decode(identity + "=" * (-len(identity) % 4), altchars=b"-_", validate=True)
        )
        if not 1 <= len(raw) <= 1024 or any(c < 32 or c == 127 for c in raw):
            raise ValueError()
        return b'"' + raw.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
    except (ValueError, TypeError):
        raise HTTPException(400, "Ungültige Ordnerkennung.") from None


def mailbox_folders(client):
    status, rows = client.list()
    if status != "OK":
        raise ValueError("Mailbox list failed")
    result = []
    for row in rows or []:
        prefix = row[0] if isinstance(row, tuple) else row
        if not isinstance(prefix, bytes):
            continue
        match = re.fullmatch(rb'\(([^)]*)\) (?:NIL|"(?:[^"\\]|\\.)*") (.*)', prefix)
        if not match or b"\\noselect" in match[1].lower().split():
            continue
        raw = row[1] if isinstance(row, tuple) else match[2]
        if not isinstance(row, tuple) and raw.startswith(b'"') and raw.endswith(b'"'):
            raw = re.sub(rb"\\(.)", rb"\1", raw[1:-1])
        identity = "INBOX" if raw.upper() == b"INBOX" else base64.urlsafe_b64encode(raw).decode().rstrip("=")
        folder_name(identity)
        # IMAP modified UTF-7 display; keep the original bytes as the opaque ID.
        name = raw.decode("utf-8", errors="replace")

        def decode(match):
            value = match[1]
            if not value:
                return "&"
            try:
                return base64.b64decode(
                    value.replace(",", "/") + "=" * (-len(value) % 4), validate=True
                ).decode("utf-16-be")
            except (ValueError, UnicodeError):
                return match[0]

        name = re.sub(r"&([A-Za-z0-9+,]*)-", decode, name)
        result.append({"id": identity, "name": name})
        if len(result) == 200:
            return {"folders": result, "truncated": True}
    return {"folders": result, "truncated": False}


def inbox(target, cfg, before=None, uid=None, validity=None, attachment=None, folder="INBOX", listing=False, search=""):
    selected_folder = folder_name(folder)
    with mail_client(target, cfg["username"], cfg["password"]) as client:
        if listing:
            return mailbox_folders(client)
        status, _ = client.select(selected_folder, readonly=True)
        if status != "OK":
            raise ValueError("Mailbox unavailable")
        values = client.response("UIDVALIDITY")[1]
        version = values[0].decode() if values and values[0] else ""
        if not re.fullmatch(r"[0-9]{1,10}", version) or not 1 <= int(version) <= 4294967295:
            raise ValueError("No stable mailbox identity")
        if validity is not None and version != str(validity):
            raise HTTPException(409, "Das Postfach wurde erneuert. Bitte die Liste neu laden.")
        if uid is None:
            criteria = ["ALL" if before is None else "UID 1:" + str(before - 1)]
            if search:
                if any(ord(c) < 32 for c in search):
                    raise HTTPException(400, "Ungültiger Suchtext.")
                quoted = b'"' + search.encode("utf-8").replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
                status, values = client.uid("search", "CHARSET", "UTF-8", *criteria, "TEXT", quoted)
            else:
                status, values = client.uid("search", None, *criteria)
            if status != "OK":
                raise ValueError("Mailbox search failed")
            ids = [int(v) for v in (values[0] or b"").split()]
            if any(v < 1 or v > 4294967295 for v in ids):
                raise ValueError("Invalid message identity")
            ids = sorted(set(v for v in ids if before is None or v < before), reverse=True)
            selected = ids[:30]
        else:
            selected, ids = [uid], [uid]
        messages = []
        for identity in selected:
            section = (
                f"(UID FLAGS RFC822.SIZE BODY.PEEK[]<0.{MAX_MAIL + 1}>)"
                if uid
                else "(UID FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO CC REPLY-TO DATE MESSAGE-ID IN-REPLY-TO REFERENCES)]<0.12000>)"
            )
            status, response = client.uid("fetch", str(identity), section)
            literals = [v for v in response if isinstance(v, tuple)]
            if status != "OK" or not literals:
                if uid:
                    raise HTTPException(404, "Diese Nachricht ist nicht mehr vorhanden.")
                continue
            _, raw = literals[0]
            # IMAP may put UID/SIZE after the literal, independent of requested attribute order.
            meta = b" ".join(
                v[0] if isinstance(v, tuple) else v for v in response if isinstance(v, (tuple, bytes))
            )
            found = re.search(rb"\bUID (\d+)", meta, re.I)
            if not found or int(found[1]) != identity:
                raise ValueError("Mismatched message identity")
            if uid:
                size = re.search(rb"\bRFC822.SIZE (\d+)", meta, re.I)
                if not size or int(size[1]) > MAX_MAIL or len(raw) != int(size[1]):
                    raise HTTPException(413, "Diese Nachricht ist zu groß. Bitte im Mailprogramm öffnen.")
            messages.append(
                {
                    "uid": identity,
                    "validity": version,
                    "folder": folder,
                    **({"unread": b"\\Seen" not in imaplib.ParseFlags(meta), "favorite": b"\\Flagged" in imaplib.ParseFlags(meta)} if re.search(rb"\bFLAGS\s*\(", meta, re.I) else {}),
                    **parsed_message(raw, body=uid is not None, attachment=attachment),
                }
            )
        return (
            messages[0]
            if uid
            else {
                "messages": messages,
                "validity": version,
                "before": selected[-1] if len(ids) > 30 else None,
            }
        )


def send(target, cfg, draft, address):
    message = EmailMessage()
    message["From"] = formataddr((draft.get("sender_name", ""), address))
    message["To"] = ", ".join(draft["recipients"])
    message["Subject"] = draft["subject"]
    if draft.get("cc"):
        message["Cc"] = ", ".join(draft["cc"])
    for key, header in (("in_reply_to", "In-Reply-To"), ("references", "References")):
        if draft.get(key):
            message[header] = draft[key]
    message["Date"] = formatdate(localtime=False, usegmt=True)
    message["Message-ID"] = "<" + str(draft["id"]) + "@lumen.invalid>"
    message.set_content(draft["body"])
    with mail_client(target, cfg["username"], cfg["password"]) as client:
        # Validate every recipient before DATA: never partly send a multi-recipient draft.
        code, _ = client.mail(address)
        if code != 250:
            raise ValueError("Sender refused")
        for recipient in dict.fromkeys(draft["recipients"] + draft.get("cc", []) + draft.get("bcc", [])):
            code, _ = client.rcpt(recipient)
            if code not in (250, 251):
                raise ValueError("Recipient refused")
        code, _ = client.data(message.as_bytes(policy=policy.SMTP))
        if code != 250:
            raise ValueError("Message not accepted")


def uid_set(value, maximum=200):
    """Expand a bounded server UID set, never a wildcard or unbounded range."""
    result = []
    for part in value.split(b","):
        ends = part.split(b":")
        if not 1 <= len(ends) <= 2 or any(not end.isdigit() for end in ends):
            raise ValueError("Invalid UID mapping")
        start, end = int(ends[0]), int(ends[-1])
        if not 1 <= start <= end <= 4294967295 or end - start + 1 > maximum - len(result):
            raise ValueError("UID mapping limit")
        result.extend(range(start, end + 1))
    if len(set(result)) != len(result):
        raise ValueError("Duplicate UID mapping")
    return result


def change(target, cfg, folder, validity, uids, action, destination=None):
    selected = sorted(set(uids))
    if not selected or len(selected) > 200 or any(type(uid) is not int or not 1 <= uid <= 4294967295 for uid in selected):
        raise HTTPException(400, "Ungültige Nachrichtenauswahl.")
    if action not in ("read", "unread", "star", "unstar", "move"):
        raise HTTPException(400, "Unbekannte Nachrichtenaktion.")
    source = folder_name(folder)
    target_folder = folder_name(destination) if action == "move" else None
    if action == "move" and destination == folder:
        raise HTTPException(400, "Quell- und Zielordner sind gleich.")
    sequence = ",".join(map(str, selected))
    with mail_client(target, cfg["username"], cfg["password"]) as client:
        status, _ = client.select(source, readonly=False)
        if status != "OK":
            raise ValueError("Mailbox unavailable")
        versions = client.response("UIDVALIDITY")[1]
        version = versions[0].decode() if versions and versions[0] else ""
        if version != str(validity):
            raise HTTPException(409, "Das Postfach wurde erneuert. Bitte die Liste neu laden.")
        capabilities = {v.upper() for v in client.capabilities}
        if action == "move" and not {b"MOVE", b"UIDPLUS"} <= capabilities:
            raise HTTPException(409, "Dieser Mailserver bietet kein Verschieben mit bestätigter Nachrichtenzuordnung. Bitte im Mailprogramm verschieben.")
        status, found = client.uid("search", None, "UID", sequence)
        if status != "OK" or not found or sorted(int(v) for v in found[0].split()) != selected:
            raise HTTPException(409, "Die Auswahl wurde im Postfach geändert. Bitte neu laden.")
        if action == "move":
            status, _ = client.uid("MOVE", sequence, target_folder)
            if status != "OK":
                raise ValueError("Move refused")
            mappings = client.response("COPYUID")[1]
            if not mappings or not isinstance(mappings[0], bytes):
                raise ValueError("Missing stable move mapping")
            parts = mappings[0].split()
            if len(parts) != 3 or not parts[0].isdigit() or not 1 <= int(parts[0]) <= 4294967295:
                raise ValueError("Invalid move mapping")
            before, after = uid_set(parts[1]), uid_set(parts[2])
            if sorted(before) != selected or len(after) != len(before):
                raise ValueError("Mismatched move mapping")
            return dict(folder=destination, validity=int(parts[0]), uids=dict(zip(before, after)))
        flag = r"(\Seen)" if action in ("read", "unread") else r"(\Flagged)"
        command = "+FLAGS.SILENT" if action in ("read", "star") else "-FLAGS.SILENT"
        status, _ = client.uid("store", sequence, command, flag)
        if status != "OK":
            raise ValueError("Flag change refused")
        return dict(folder=folder, validity=int(validity), uids={uid: uid for uid in selected})


def verify_smtp(target, cfg):
    with mail_client(target, cfg["username"], cfg["password"]) as client:
        code, _ = client.noop()
        if code != 250:
            raise ValueError("SMTP check refused")


def arrivals(target, cfg, after, validity=None, limit=30):
    """Read oldest new headers first so bounded worker batches never skip arrivals."""
    with mail_client(target, cfg["username"], cfg["password"]) as client:
        if client.select(folder_name("INBOX"), readonly=True)[0] != "OK":
            raise ValueError("Mailbox unavailable")
        versions = client.response("UIDVALIDITY")[1]
        version = versions[0].decode() if versions and versions[0] else ""
        if not version.isdigit() or not 1 <= int(version) <= 4294967295:
            raise ValueError("No stable mailbox identity")
        if validity is not None and int(version) != int(validity):
            raise HTTPException(409, "Das Postfach wurde erneuert. Regeln bitte erneut aktivieren.")
        status, values = client.uid("search", None, "UID", str(after + 1) + ":*")
        if status != "OK":
            raise ValueError("Mailbox search failed")
        ids = sorted({int(v) for v in (values[0] or b"").split() if int(v) > after})
        if any(not 1 <= v <= 4294967295 for v in ids):
            raise ValueError("Invalid message identity")
        messages = []
        for uid in ids[:limit]:
            status, response = client.uid("fetch", str(uid), "(UID FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO CC REPLY-TO DATE MESSAGE-ID IN-REPLY-TO REFERENCES)]<0.12000>)")
            literals = [v for v in response if isinstance(v, tuple)]
            if status != "OK" or not literals:
                continue
            meta = b" ".join(v[0] if isinstance(v, tuple) else v for v in response if isinstance(v, (tuple, bytes)))
            found = re.search(rb"\bUID (\d+)", meta, re.I)
            if not found or int(found[1]) != uid:
                raise ValueError("Mismatched message identity")
            messages.append(dict(uid=uid, validity=version, folder="INBOX",
                                 unread=b"\\Seen" not in imaplib.ParseFlags(meta),
                                 favorite=b"\\Flagged" in imaplib.ParseFlags(meta),
                                 **parsed_message(literals[0][1])))
        return dict(messages=messages, validity=version, through=ids[min(len(ids), limit)-1] if ids else after,
                    has_more=len(ids) > limit)

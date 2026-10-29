"""Selective MIME reads: the body is bounded, attachments stream in fixed chunks."""

import base64
import codecs
import quopri
import re
from email.message import EmailMessage
from email.header import decode_header

from fastapi import HTTPException
from imapclient.response_parser import parse_fetch_response

CHUNK = 256 * 1024
TEXT_LIMIT = 512 * 1024


def fetch(client, uid, section):
    status, values = client.uid("fetch", str(uid), section)
    if status != "OK":
        raise HTTPException(502, "Der Mailserver hat den Inhalt nicht geliefert.")
    result = parse_fetch_response(values)
    if uid not in result:
        raise HTTPException(404, "Diese Nachricht ist nicht mehr vorhanden.")
    return result[uid]


def part_name(node, disposition):
    message = EmailMessage()
    message["Content-Type"] = "application/octet-stream"
    for params, header in (
        (node[2], "Content-Type"),
        (disposition[1] if disposition and len(disposition) > 1 else None, "Content-Disposition"),
    ):
        if params is None:
            continue
        if not isinstance(params, tuple) or len(params) % 2:
            raise ValueError("Invalid MIME parameters")
        if header not in message:
            message[header] = "attachment"
        for key, value in zip(params[::2], params[1::2]):
            if not isinstance(key, bytes) or not isinstance(value, bytes):
                continue
            message.set_param(key.decode("ascii"), value.decode("utf-8", "replace"), header=header)
    value = message.get_filename() or ""
    return "".join(
        v.decode(charset or "utf-8", "replace") if isinstance(v, bytes) else v
        for v, charset in decode_header(value)
    )[:200]


def parts(structure):
    found = []

    def walk(node, path, depth):
        if depth > 30 or len(found) >= 1000:
            raise HTTPException(422, "Die MIME-Struktur dieser Mail ist zu komplex.")
        if node.is_multipart:
            for index, child in enumerate(node[0], 1):
                walk(child, (path + "." if path else "") + str(index), depth + 1)
            return
        if (
            len(node) < 7
            or not isinstance(node[0], bytes)
            or not isinstance(node[1], bytes)
            or type(node[6]) is not int
            or node[6] < 0
        ):
            raise ValueError("Invalid MIME part")
        mime = (node[0] + b"/" + node[1]).lower().decode("ascii")
        position = 9 if node[0].lower() == b"text" else 11 if mime == "message/rfc822" else 8
        disposition = node[position] if len(node) > position else None
        if disposition is not None and not isinstance(disposition, tuple):
            raise ValueError("Invalid MIME disposition")
        name = part_name(node, disposition)
        params = dict(zip((node[2] or ())[::2], (node[2] or ())[1::2]))
        found.append(
            dict(
                section=path or "1",
                mime=mime,
                name=name,
                attachment=bool(name) or bool(disposition and disposition[0].lower() == b"attachment"),
                encoding=node[5].lower().decode("ascii"),
                size=node[6],
                charset=(params.get(b"CHARSET") or params.get(b"charset") or b"utf-8").decode(
                    "ascii", "replace"
                ),
            )
        )

    walk(structure, "", 0)
    return found


def raw_part(client, uid, section, offset, amount):
    result = fetch(client, uid, "(UID BODY.PEEK[" + section + "]<" + str(offset) + "." + str(amount) + ">)")
    key = b"BODY[" + section.encode("ascii") + b"]"
    values = [value for field, value in result.items() if field == key or field.startswith(key + b"<")]
    if len(values) != 1 or not isinstance(values[0], bytes) or len(values[0]) > amount:
        raise ValueError("Invalid MIME section response")
    return values[0]


def raw_body_parts(client, uid, requested):
    limits = {part["section"]: min(part["size"], TEXT_LIMIT) for part in requested}
    query = "(UID " + " ".join(f"BODY.PEEK[{section}]<0.{amount}>" for section, amount in limits.items()) + ")"
    result = fetch(client, uid, query)
    bodies = {}
    for section, amount in limits.items():
        key = b"BODY[" + section.encode("ascii") + b"]"
        values = [value for field, value in result.items() if field == key or field.startswith(key + b"<")]
        if len(values) != 1 or not isinstance(values[0], bytes) or len(values[0]) > amount:
            raise ValueError("Invalid MIME section response")
        bodies[section] = values[0]
    return bodies


def decode(raw, encoding, final=True):
    if encoding == "base64":
        raw = re.sub(rb"\s", b"", raw)
        if not final:
            raw = raw[: len(raw) // 4 * 4]
        return base64.b64decode(raw, validate=True)
    if encoding == "quoted-printable":
        return quopri.decodestring(raw)
    if encoding not in ("7bit", "8bit", "binary"):
        raise ValueError("Unsupported MIME encoding")
    return raw


def read(client, uid, attachment=None):
    from .mail_transport import parsed_message, MailText

    result = fetch(
        client,
        uid,
        "(UID FLAGS BODYSTRUCTURE BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO CC REPLY-TO DATE MESSAGE-ID IN-REPLY-TO REFERENCES)]<0.12000>)",
    )
    structure = parts(result[b"BODYSTRUCTURE"])
    attachments = [p for p in structure if p["attachment"]]
    if attachment is not None:
        if not 0 <= attachment < len(attachments):
            raise HTTPException(404, "Dieser Anhang ist nicht mehr vorhanden.")
        return attachments[attachment]
    headers = next((v for k, v in result.items() if k.startswith(b"BODY[HEADER")), b"")
    message = parsed_message(headers)
    candidates = [p for p in structure if not p["attachment"] and p["mime"] in ("text/plain", "text/html")]
    plain = next((p for p in candidates if p["mime"] == "text/plain"), None)
    html = next((p for p in candidates if p["mime"] == "text/html"), None)
    text, body_html, truncated, images = "", "", False, []
    requested = [p for p in (plain, html) if p and p["size"]]
    bodies = raw_body_parts(client, uid, requested) if len(requested) > 1 else None
    for candidate in requested:
        raw = bodies[candidate["section"]] if bodies is not None else raw_part(client, uid, candidate["section"], 0, min(candidate["size"], TEXT_LIMIT))
        cut = len(raw) < candidate["size"]
        decoded = decode(raw, candidate["encoding"], final=not cut)
        try:
            codecs.lookup(candidate["charset"])
            charset = candidate["charset"]
        except LookupError:
            charset = "utf-8"
        content = decoded.decode(charset, "replace")
        truncated |= cut or len(content) > 120000
        if candidate["mime"] == "text/html":
            body_html = content[:120000]
            parser = MailText()
            parser.feed(body_html)
            images = parser.images
            if not text.strip():
                text = "".join(parser.parts)
        else:
            text = content
    return dict(
        message,
        body=text[:120000],
        body_html=body_html,
        truncated=truncated or len(text) > 120000,
        external_images=images,
        unread=b"\\Seen" not in result.get(b"FLAGS", ()),
        favorite=b"\\Flagged" in result.get(b"FLAGS", ()),
        attachments=[
            dict(id=i, name=p["name"] or "attachment", size=p["size"]) for i, p in enumerate(attachments)
        ],
    )


def stream(client, uid, spec):
    offset, carry = 0, b""
    while offset < spec["size"]:
        # The per-socket idle timeout still applies; total size does not occupy RAM.
        if hasattr(client, "remaining"):
            client.remaining = CHUNK + 65536
        raw = raw_part(client, uid, spec["section"], offset, min(CHUNK, spec["size"] - offset))
        if not raw:
            raise ValueError("Attachment ended early")
        offset += len(raw)
        raw = carry + raw
        if spec["encoding"] == "base64":
            raw = re.sub(rb"\s", b"", raw)
            boundary = len(raw) // 4 * 4
        elif spec["encoding"] == "quoted-printable" and offset < spec["size"]:
            boundary = raw.rfind(b"\n") + 1
            if not boundary and len(raw) > 2 * CHUNK:
                raise ValueError("Malformed quoted printable line")
        else:
            boundary = len(raw)
        carry, ready = raw[boundary:], raw[:boundary]
        if ready:
            yield decode(ready, spec["encoding"])
    if carry:
        yield decode(carry, spec["encoding"])

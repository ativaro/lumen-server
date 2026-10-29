"""SMTP MIME is produced in bounded chunks, including encrypted draft files."""

import base64
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate

from . import storage

CHUNK = 57 * 1024


def attachment_headers(name):
    part = EmailMessage()
    part["Content-Type"] = "application/octet-stream"
    part["Content-Transfer-Encoding"] = "base64"
    part.add_header("Content-Disposition", "attachment", filename=name)
    return part.as_bytes(policy=policy.SMTP)


def encoded_size(size):
    remainder = size % 57
    return size // 57 * 78 + ((remainder + 2) // 3 * 4 + 2 if remainder else 0)


def prepare(draft, address):
    message = EmailMessage()
    message["From"] = formataddr((draft.get("sender_name", ""), address))
    message["To"] = ", ".join(draft["recipients"])
    if draft.get("cc"):
        message["Cc"] = ", ".join(draft["cc"])
    message["Subject"] = draft["subject"]
    message["Date"] = formatdate(localtime=False, usegmt=True)
    message["Message-ID"] = "<" + str(draft["id"]) + "@lumen.invalid>"
    for key, header in (("in_reply_to", "In-Reply-To"), ("references", "References")):
        if draft.get(key):
            message[header] = draft[key]
    message.set_content(draft["body"], cte="quoted-printable")
    if draft.get('body_html'):
        message.add_alternative(draft['body_html'], subtype='html', cte='quoted-printable')
    files = draft.get("_attachments", [])
    if not files:
        raw = message.as_bytes(policy=policy.SMTP)
        return len(raw), iter([raw])
    message.make_mixed()
    raw = message.as_bytes(policy=policy.SMTP)
    boundary = message.get_boundary().encode("ascii")
    ending = b"--" + boundary + b"--\r\n"
    if not raw.endswith(ending):
        raise ValueError("Invalid MIME boundary")
    prefix = raw[: -len(ending)]
    heads = [b"--" + boundary + b"\r\n" + attachment_headers(row["name"]) for row in files]
    size = (
        len(prefix)
        + len(ending)
        + sum(len(head) + encoded_size(row["size"]) for head, row in zip(heads, files))
    )

    def chunks():
        yield prefix
        for head, row in zip(heads, files):
            yield head
            with (
                storage.storage_errors(),
                storage.Objects(storage.target(row["target_id"])).open(row["object_key"]) as stream,
            ):
                carry = b""
                while block := stream.read(CHUNK):
                    data = carry + block
                    length = len(data) // 57 * 57
                    carry = data[length:]
                    if length:
                        encoded = base64.b64encode(data[:length])
                        yield b"".join(encoded[i : i + 76] + b"\r\n" for i in range(0, len(encoded), 76))
                if carry:
                    yield base64.b64encode(carry) + b"\r\n"
        yield ending

    return size, chunks()

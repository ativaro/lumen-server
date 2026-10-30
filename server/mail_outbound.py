"""SMTP MIME is produced in bounded chunks, including encrypted draft files."""

import base64
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate

from . import storage

CHUNK = 57 * 1024


def attachment_headers(name,inline_type=None,identity=None,content_type=None):
    part = EmailMessage()
    part["Content-Type"] = inline_type or content_type or "application/octet-stream"
    part["Content-Transfer-Encoding"] = "base64"
    part.add_header("Content-Disposition", "inline" if inline_type else "attachment", filename=name)
    if inline_type:
        part["Content-ID"]="<"+str(identity)+"@lumen.invalid>"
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
    from .mail_forward import content
    body,html=content(draft['body'],draft.get('body_html'),draft.get('forwarded'))
    message.set_content(body, cte="quoted-printable")
    if html:
        message.add_alternative(html, subtype='html', cte='quoted-printable')
    files = draft.get("_attachments", [])
    if not files:
        raw = message.as_bytes(policy=policy.SMTP)
        return len(raw), iter([raw])
    inline=[row for row in files if row.get('inline_type')]
    regular=[row for row in files if not row.get('inline_type')]
    if inline:
        related=message.get_payload()[-1] if message.is_multipart() else message
        related.make_related()
    if regular:
        message.make_mixed()
    raw=message.as_bytes(policy=policy.SMTP)
    outer=message.get_boundary().encode('ascii')
    ending=b'--'+outer+b'--\r\n'
    if not raw.endswith(ending):
        raise ValueError('Invalid MIME boundary')
    inner=next(part for part in message.walk() if part.get_content_type()=='multipart/related').get_boundary().encode('ascii') if inline else outer
    split=raw.rfind(b'--'+inner+b'--\r\n') if inline else len(raw)-len(ending)
    prefix=raw[:split]
    middle=raw[split:-len(ending)]
    ordered=inline+regular
    heads=[b'--'+(inner if row.get('inline_type') else outer)+b'\r\n'+attachment_headers(row['name'],row.get('inline_type'),row.get('id'),row.get('content_type')) for row in ordered]
    size=len(prefix)+len(middle)+len(ending)+sum(len(head)+encoded_size(row['size']) for head,row in zip(heads,ordered))

    def chunks():
        yield prefix
        for index,(head,row) in enumerate(zip(heads,ordered)):
            if inline and regular and index==len(inline):
                yield middle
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
        if not regular:
            yield middle
        yield ending

    return size, chunks()

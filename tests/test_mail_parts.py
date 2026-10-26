import base64
import hashlib
import re

import pytest
from server import mail_parts


class Mailbox:
    def __init__(self, data=b"Content\n", attachment_size=1024**3):
        self.data, self.attachment_size = data, attachment_size
        self.calls = []

    def uid(self, command, identity, query):
        assert command == "fetch" and identity == "42"
        self.calls.append(query)
        if "BODYSTRUCTURE" in query:
            structure = (
                b'(("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "7BIT" '
                + str(len(self.data)).encode()
                + b' 1)("APPLICATION" "OCTET-STREAM" NIL NIL NIL "BASE64" '
                + str(self.attachment_size).encode()
                + b' NIL ("ATTACHMENT" ("FILENAME" "large.bin"))) "MIXED")'
            )
            header = b"Subject: Large mail\r\nFrom: sender@example.test\r\n\r\n"
            return "OK", [
                (
                    b"1 (UID 42 FLAGS (\\Seen) BODYSTRUCTURE "
                    + structure
                    + b" BODY[HEADER] {"
                    + str(len(header)).encode()
                    + b"}",
                    header,
                ),
                b")",
            ]
        part = re.search(r"BODY.PEEK\[(\d+)\]<(\d+)\.(\d+)>", query)
        assert part[1] == "1", "Reading a body must never fetch its large attachment"
        offset, amount = int(part[2]), int(part[3])
        value = self.data[offset : offset + amount]
        return "OK", [
            (b"1 (UID 42 BODY[1]<" + str(offset).encode() + b"> {" + str(len(value)).encode() + b"}", value),
            b")",
        ]


def test_gigabyte_attachment_does_not_block_body_or_load_attachment():
    client = Mailbox()
    result = mail_parts.read(client, 42)
    assert result["body"] == "Content\n" and not result["unread"]
    assert result["attachments"][0]["size"] == 1024**3
    assert len(client.calls) == 2 and all("BODY.PEEK[]" not in q for q in client.calls)
    assert mail_parts.read(client, 42, attachment=0)["section"] == "2"
    with pytest.raises(Exception) as missing:
        mail_parts.read(client, 42, attachment=1)
    assert missing.value.status_code == 404


def test_very_long_body_is_incremental_and_explicitly_truncated():
    client = Mailbox(b"x" * (2 * mail_parts.TEXT_LIMIT))
    result = mail_parts.read(client, 42)
    assert result["truncated"] and len(result["body"]) == 120000
    assert "<0." + str(mail_parts.TEXT_LIMIT) + ">" in client.calls[-1]


@pytest.mark.parametrize("encoding", ["base64", "quoted-printable", "binary"])
def test_attachment_chunk_boundaries_preserve_exact_bytes(monkeypatch, encoding):
    import quopri

    original = (b"Some binary data=\x00.\r\n" * 50000) + b"tail="
    encoded = (
        base64.encodebytes(original)
        if encoding == "base64"
        else quopri.encodestring(original)
        if encoding == "quoted-printable"
        else original
    )
    calls = []

    def part(client, uid, section, offset, amount):
        calls.append(amount)
        return encoded[offset : offset + amount]

    monkeypatch.setattr(mail_parts, "raw_part", part)
    digest = hashlib.sha256()
    for chunk in mail_parts.stream(object(), 42, dict(section="2", encoding=encoding, size=len(encoded))):
        assert len(chunk) <= mail_parts.CHUNK * 2
        digest.update(chunk)
    assert digest.digest() == hashlib.sha256(original).digest()
    assert max(calls) <= mail_parts.CHUNK and len(calls) > 1

"""Filled PDF forms through the shipped reader, both file tools and the ordinary index queue."""
from io import BytesIO
from base64 import b64encode
from uuid import uuid4

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject
import pytest

import native_worker
from database import connection
from document_fixtures import pdf
from file_fixtures import immutable_file
from rust_tool_fixture import drive_tools, running  # noqa: F401
from test_auth import account
from test_pdf_workshop import pdf_object
from test_rust_document_jobs import queue_schema
from test_rust_document_tool import invoke
from test_rust_mail_body import leaf
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_text_languages import preparation, sections

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def application():
    """Two printed names, a radio group and a comb shared with a page that has no printed text."""
    writer = PdfWriter()
    first = writer.add_blank_page(400, 400)
    second = writer.add_blank_page(400, 400)
    content = DecodedStreamObject()
    content.set_data(b"BT /F 12 Tf 10 355 Td (Name:) Tj 0 -40 Td (Name:) Tj "
                     b"30 -40 Td (Post) Tj 140 0 Td (Mail) Tj ET")
    font = writer._add_object(pdf_object(dict(Type="Font", Subtype="Type1", BaseFont="Helvetica")))
    first.update(pdf_object(dict(Contents=writer._add_object(content.flate_encode()), Resources=dict(Font=dict(F=font)))))

    def widget(x, y, **data):
        return writer._add_object(pdf_object(dict(Type="Annot", Subtype="Widget", Rect=data.pop("Rect", [x, y, x+95, y+20]), **data)))

    name = widget(70, 350, FT="Tx", T=b"f1_07", V=b"\xfe\xff" + "Müller".encode("utf-16-be"))
    other = widget(70, 310, FT="Tx", T=b"f1_08", V=b"Sommerfeld")
    group = writer._add_object(pdf_object(dict(FT="Btn", Ff=1 << 15, T=b"f2", V="Mail", Opt=[b"Post", b"Mail"])))
    post = widget(15, 270, Parent=group, AS="Off", Rect=[15, 270, 30, 285])
    mail = widget(155, 270, Parent=group, AS="Mail", Rect=[155, 270, 170, 285])
    group.get_object().update(pdf_object(dict(Kids=[post, mail])))
    code = writer._add_object(pdf_object(dict(FT="Tx", Ff=1 << 24, T=b"f3", TU=b"Code", MaxLen=6,
                                               V=b"\xfe\xff" + "Małgos".encode("utf-16-be"))))
    a, b = widget(60, 210, Parent=code), widget(60, 350, Parent=code)
    code.get_object().update(pdf_object(dict(Kids=[a, b])))
    secret = widget(60, 120, FT="Tx", Ff=8192, T=b"Password", V=b"NeverIndexed")
    first.update(pdf_object(dict(Annots=[other, mail, a, name, secret, post])))
    second.update(pdf_object(dict(Annots=[b])))
    writer._root_object.update(pdf_object(dict(AcroForm=dict(Fields=[name, other, group, code, secret]))))
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_filled_pdf_is_read_and_found_by_the_same_value():
    owner, user = account()
    row = immutable_file(uuid4(), user["data_owner"], user, "Application.pdf", application(), "application/pdf")
    task = running(owner, user)
    args = {"id": str(row["id"])}
    read = invoke(task, "lumen_files_read", args)
    assert_form(read["text"])
    assert "NeverIndexed" not in read["text"] and "fields" not in read["coverage"]
    assert read["coverage"]["pages_without_text"] == read["coverage"]["pages_unreadable"] == []
    assert [b["method"] for b in read["blocks"]] == ["text", "text"]
    assert native_worker.document_prepare(row["id"]) == {"prepared": True}
    assert invoke(task, "lumen_files_read", args)["text"] == read["text"]
    assert [hit["id"] for hit in invoke(task, "lumen_files_search", {"query": "Sommerfeld"})] == [args["id"]]
    assert not invoke(task, "lumen_files_search", {"query": "NeverIndexed"})
    assert not invoke(running(*account()), "lumen_files_search", {"query": "Sommerfeld"})


def assert_form(text):
    printed, first, second = text.split("Form fields (names come from the PDF and may not appear on the page)\n")
    assert printed.rstrip() == "Page 1\nName:\nName:\nPost Mail"
    assert [line for line in first.splitlines() if line] == [
        "[f1_08: Sommerfeld]", "[f2 (Mail): [x]]", "[Code: Małgos]", "[f1_07: Müller]", "[f2 (Post): [ ]]", "Page 2",
    ]
    assert second.strip() == "[Code: Małgos]"


def test_long_entries_do_not_push_later_pages_out_of_the_index():
    owner, user = account()
    writer = PdfWriter()
    font = writer._add_object(pdf_object(dict(Type="Font", Subtype="Type1", BaseFont="Helvetica")))
    for number in range(1, 11):
        page = writer.add_blank_page(595, 842)
        content = DecodedStreamObject()
        content.set_data(f"BT /F 9 Tf 20 815 Td (ExpenseClaim{number:02}) Tj ET".encode())
        answer = writer._add_object(pdf_object(dict(
            Subtype="Widget", FT="Tx", T=b"Details", Rect=[20, 740, 560, 800], V=b"A" * 8000)))
        page.update(pdf_object(dict(Contents=writer._add_object(content), Resources=dict(Font=dict(F=font)),
                                    Annots=[answer])))
    out = BytesIO()
    writer.write(out)
    row = immutable_file(uuid4(), user["data_owner"], user, "Expenses.pdf", out.getvalue(), "application/pdf")
    offset = 0
    while True:
        native_worker.document_prepare(row["id"], offset)
        state = preparation(row)
        if state["state"] != "partial":
            break
        assert state["next_offset"] > offset
        offset = state["next_offset"]
    text = "".join(sections(row))
    pages = [n for n in range(1, 11) if f"ExpenseClaim{n:02}" in text]
    assert (state["state"], pages) == ("complete", list(range(1, 11)))
    found = invoke(running(owner, user), "lumen_files_search", {"query": "ExpenseClaim09"})
    assert [hit["id"] for hit in found] == [str(row["id"])]


def test_pdf_attachment_uses_the_same_page_reader(imap_server, monkeypatch, tmp_path):
    content, form = b"Attached", b64encode(application())
    imap_server["messages"] = {1: b"From: Sender <sender@example.test>\r\nTo: Reader <reader@example.test>\r\n"
                              b"Subject: Form\r\nDate: Fri, 6 Nov 2026 10:00:00 +0100\r\n\r\n"}
    imap_server["body_parts"] = {"1": content, "2": form}
    imap_server["bodystructure"] = (b"(" + leaf("text/plain", content)
                                    + leaf("application/pdf", form, "BASE64", name="form.pdf")
                                    + b' "MIXED" NIL NIL NIL NIL)')
    client, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    task = running(client, user)
    row = invoke(task, "lumen_inbox_search", dict(account_id=cfg["id"]))["messages"][0]
    read = invoke(task, "lumen_inbox_attachment_read", dict(message_id=str(row["reference_id"]), part=0))
    assert_form(read["text"])
    assert "NeverIndexed" not in read["text"]


@pytest.mark.parametrize("state", ["failed", "partial"])
def test_form_hidden_by_an_earlier_failure_or_bookmark_restarts_at_the_first_page(state):
    _, user = account()
    queue_schema()
    row = immutable_file(uuid4(), user["data_owner"], user, "Unfinished.pdf", application(), "application/pdf")
    assert native_worker.document_prepare(row["id"]) == {"prepared": True}
    with connection() as db:
        db.execute("UPDATE document_preparations SET resume=resume-'parts', state=%s, next_offset=%s, error_code=%s "
                   "WHERE file_id=%s", (state, 60000 if state == "partial" else 0,
                                         "no_content" if state == "failed" else None, row["id"]))
        if state == "failed":
            db.execute("DELETE FROM document_sections WHERE file_id=%s", (row["id"],))
    assert native_worker.document_enqueue() == 1
    assert native_worker.drain("document-previews") == 1
    assert preparation(row)["state"] == "complete"
    assert_form(sections(row)[0])
    assert native_worker.document_enqueue() == 0

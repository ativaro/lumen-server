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
from native_tool import reader_launcher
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


def test_busy_reader_does_not_consume_an_old_pdf_check():
    from test_document_places import taken

    _, user = account()
    queue_schema()
    row = immutable_file(uuid4(), user["data_owner"], user, "Old.pdf", application(), "application/pdf")
    assert native_worker.document_prepare(row["id"]) == {"prepared": True}
    with connection() as db:
        db.execute("UPDATE document_preparations SET resume=resume-'forms' WHERE file_id=%s", (row["id"],))
    previous = preparation(row)
    with connection() as busy:
        taken(busy)
        for _ in range(3):
            assert native_worker.document_enqueue() == 1
            assert native_worker.drain("document-previews") == 1
            assert preparation(row)["resume"] == previous["resume"]
    for state in ("found", "current"):
        assert native_worker.document_enqueue() == 1
        assert native_worker.drain("document-previews") == 1
        assert preparation(row)["resume"]["forms"] == state
    assert_form(sections(row)[0])
    assert native_worker.document_enqueue() == 0


def test_a_half_read_pdf_does_not_wait_behind_the_checks_of_old_ones():
    _, user = account()
    queue_schema()
    old, half = [immutable_file(uuid4(), user["data_owner"], user, name + ".pdf", application(), "application/pdf")
                 for name in ("Old", "Half")]
    for row in [old, half]:
        assert native_worker.document_prepare(row["id"]) == {"prepared": True}
    with connection() as db:
        db.execute("UPDATE document_preparations SET resume=resume-'forms' WHERE file_id IN (%s,%s)",
                   (old["id"], half["id"]))
        db.execute("UPDATE document_preparations SET state='partial',next_offset=60000 WHERE file_id=%s", (half["id"],))
    assert native_worker.document_enqueue() == 2
    with connection() as db:
        jobs = db.execute("SELECT args->>'file_id' AS file,priority FROM procrastinate_jobs "
                          "WHERE status='todo' AND task_name='lumen.document.prepare'").fetchall()
    assert {job["file"]: job["priority"] for job in jobs} == {str(half["id"]): 0, str(old["id"]): -2}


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


@pytest.mark.parametrize("fault", ["missing", "different", "unavailable", "recovers"])
def test_failed_form_check_stops_fetching_and_keeps_the_index(fault, monkeypatch):
    """Count actual requests and payloads across ticks and three simulated waiting periods."""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from service_keys import cipher

    _, user = account()
    queue_schema()
    data = application()
    row = immutable_file(uuid4(), user["data_owner"], user, "Old.pdf", data, "application/pdf")
    assert native_worker.document_prepare(row["id"]) == {"prepared": True}
    original = sections(row)
    attempts, fetched = [], []

    class Store(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_HEAD(self):
            attempts.append(self.path)
            # A denied store request becomes a temporary storage error in Lumen.
            self.send_response({"missing": 404, "unavailable": 403, "different": 200,
                                "recovers": 403 if len(attempts) == 1 else 200}[fault])
            self.send_header("Content-Length", str(len(data)))
            self.send_header("ETag", '"fixture"')
            self.send_header("Last-Modified", "Thu, 01 Jan 2026 00:00:00 GMT")
            self.end_headers()

        def do_GET(self):
            self.send_response(206)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Range", f"bytes 0-{len(data)-1}/{len(data)}")
            self.send_header("ETag", '"fixture"')
            self.end_headers()
            self.wfile.write(b"!" + data[1:] if fault == "different" else data)
            fetched.append(len(data))

    with ThreadingHTTPServer(("127.0.0.1", 0), Store) as store:
        thread = Thread(target=store.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{store.server_port}"
        monkeypatch.setenv("LUMEN_STORAGE_S3_ORIGINS", url)
        config = dict(endpoint=url, region="us-east-1", bucket="synthetic", access_key="fixture", secret_key="fixture")
        try:
            with connection() as db:
                db.execute("UPDATE storage_targets SET kind='s3',config_cipher=%s WHERE id=%s",
                           (cipher().encrypt(json.dumps(config).encode()).decode(), row["storage_target"]))
                db.execute("UPDATE document_preparations SET resume=resume-'forms' WHERE file_id=%s", (row["id"],))
            ticks = []
            for tick in range(10):
                if tick in (3, 6, 9):
                    with connection() as db:
                        db.execute("UPDATE document_preparations SET updated=now()-interval '11 minutes' WHERE file_id=%s",
                                   (row["id"],))
                if native_worker.document_enqueue():
                    ticks.append(tick)
                    assert native_worker.drain("document-previews") == 1
        finally:
            store.shutdown()
            thread.join()
    expected = {"unavailable": [0, 3, 6], "recovers": [0, 3, 4]}.get(fault, [0])
    copies = {"different": 1, "recovers": 2}.get(fault, 0)
    assert (ticks, len(attempts), sum(fetched)) == (expected, len(expected), copies * len(data))
    resume = preparation(row)["resume"]
    assert resume["forms"] == "current" and "late" not in resume
    assert preparation(row)["state"] == "complete" and sections(row) == original


def test_old_pdfs_get_one_structure_check_and_only_the_form_is_read_again(tmp_path, monkeypatch):
    _, user = account()
    queue_schema()
    form, scan, fresh = [
        immutable_file(uuid4(), user["data_owner"], user, name + ".pdf", data, "application/pdf")
        for name, data in [("Form", application()), ("Scan", pdf("old scan")), ("New", application())]
    ]
    for row in [form, scan, fresh]:
        assert native_worker.document_prepare(row["id"]) == {"prepared": True}
    with connection() as db:
        db.execute("UPDATE document_preparations SET resume=resume-'forms' WHERE file_id IN (%s,%s)",
                   (form["id"], scan["id"]))
        db.execute("UPDATE document_sections SET payload=jsonb_set(payload,'{text}','\"old words\"') WHERE file_id=%s",
                   (form["id"],))
        db.execute("UPDATE document_sections SET payload=jsonb_set(payload,'{blocks,0,method}','\"ocr\"') WHERE file_id=%s",
                   (scan["id"],))
    previous, unchanged = preparation(scan), sections(scan)
    log = tmp_path / "starts"
    monkeypatch.setenv("LUMEN_READER_SANDBOX", str(reader_launcher(
        tmp_path / "count.py", before="import json\n"
        f'open({str(log)!r},"a").write(json.loads(sys.argv[-1])["argv"][2]+"\\n")')))
    assert native_worker.document_enqueue() == 2
    assert native_worker.drain("document-previews") == 2
    assert log.read_text().split() == ["pdf-forms", "pdf-forms"]
    assert native_worker.document_enqueue() == 1
    assert preparation(form)["resume"]["again"] is True and sections(form) == ["old words"]
    assert native_worker.drain("document-previews") == 1
    assert "Sommerfeld" in sections(form)[0] and "old words" not in sections(form)[0]
    assert "again" not in preparation(form)["resume"]
    assert sections(scan) == unchanged
    for key in ("updated", "bytes", "state", "next_offset"):
        assert preparation(scan)[key] == previous[key]
    assert native_worker.document_enqueue() == 0
    assert log.read_text().split() == ["pdf-forms", "pdf-forms", "pdf"]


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
        db.execute("UPDATE document_preparations SET resume=resume-'forms', state=%s, next_offset=%s, error_code=%s "
                   "WHERE file_id=%s", (state, 60000 if state == "partial" else 0,
                                         "no_content" if state == "failed" else None, row["id"]))
        if state == "failed":
            db.execute("DELETE FROM document_sections WHERE file_id=%s", (row["id"],))
    for _ in range(2):
        assert native_worker.document_enqueue() == 1
        assert native_worker.drain("document-previews") == 1
    assert preparation(row)["state"] == "complete"
    assert_form(sections(row)[0])
    assert native_worker.document_enqueue() == 0

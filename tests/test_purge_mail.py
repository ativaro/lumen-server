"""Deleting for good at the mail provider (`rust/src/purge/mail.rs`): the person's own act on exactly the shown mails of
the server's own trash folder. There is no way back. Only the synthetic IMAP and Gmail peers answer."""
import base64
import json
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mail_body import leaf
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_mail_google import box as box, gmail as gmail, peer as peer  # noqa: F401  (fixtures)
import native_worker
import tool_dispatch
from test_desktop_seat import pair
from test_mobile_login import phone, start
from test_project_sync import paired

ROOT = Path(__file__).resolve().parents[1]
URL = "/api/trash/mail"
TRASH = base64.urlsafe_b64encode(b"Trash").decode().rstrip("=")
BIN_LINE = b'* LIST (\\HasNoChildren \\Trash) "/" "Trash"\r\n'


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


@pytest.fixture
def bin_(imap_server, rust_server, monkeypatch, tmp_path):
    """A mailbox whose server names its trash folder and knows UIDPLUS, with three mails in it."""
    return Bin(imap_server, rust_server, monkeypatch, tmp_path)


class Bin:
    def __init__(self, server, native, monkeypatch, tmp_path):
        self.server, self.native = server, native
        server.update(allow_write=True, uidplus=True, flags={}, messages={},
                      folder_lines=[b'* LIST () "/" "INBOX"\r\n', BIN_LINE])
        self.put(1, 2, 3)
        self.owner, self.user, cfg, _ = mailbox(server, monkeypatch, tmp_path)
        self.id = cfg["id"]
        self.assign(TRASH)

    def put(self, *uids):
        for uid in uids:
            self.server["messages"][uid] = (f"Subject: Geheim {uid}\r\nFrom: s@example.test\r\n"
                                            f"Message-ID: <{uid}@example.test>\r\n\r\n").encode()

    def assign(self, folder):
        with connection() as db:
            db.execute("UPDATE mail_accounts SET preferences=preferences||%s::jsonb WHERE id=%s",
                       (json.dumps(dict(trash_folder=folder)), self.id))

    def post(self, headers=None, owner=None, **body):
        return self.native.post(URL, headers=headers or auth(owner or self.owner), json=dict(account=self.id) | body)

    def ask(self, **body):
        result = self.post(**body)
        assert result.status_code == 200, result.text
        return result.json()

    def send(self, shown, portion=0, **change):
        return self.post(folder=shown["folder"], validity=shown["validity"], **shown["portions"][portion] | change)

    def seen(self):
        """What the app keeps after it listed the folder."""
        result = self.native.get(f"/api/inbox/accounts/{self.id}/messages", headers=auth(self.owner),
                                 params=dict(folder=TRASH))
        assert result.status_code == 200, result.text
        return {row["uid"]: row["reference_id"] for row in result.json()["messages"]}

    def left(self):
        return sorted(self.server["messages"])

    def marked(self):
        return sorted(uid for (_, uid), flags in self.server["flags"].items()
                      if b"\\Deleted" in flags.split() and uid in self.server["messages"])

    def changed(self):
        return [c for c in self.server.get("commands", []) if c.startswith((b"UID STORE", b"UID EXPUNGE"))]


def kept(user, table="inbox_message_states"):
    with connection(user["id"]) as db:
        return db.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table))).fetchall()


def everywhere(text):
    with connection() as db:
        columns = db.execute("SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='public'"
                             " AND data_type IN ('text','jsonb','json','character varying')").fetchall()
        return [(c["table_name"], c["column_name"]) for c in columns if db.execute(
            sql.SQL("SELECT 1 FROM {} WHERE {}::text LIKE %s LIMIT 1").format(
                sql.Identifier(c["table_name"]), sql.Identifier(c["column_name"])), (f"%{text}%",)).fetchone()]


def test_exactly_the_shown_mails_go_and_nothing_else(bin_):
    refs = bin_.seen()
    shown = bin_.ask()
    assert shown["total"] == 3 and shown["names"] == ["Geheim 3", "Geheim 2", "Geheim 1"]
    assert [p["uids"] for p in shown["portions"]] == [[1, 2, 3]] and not bin_.changed()
    # Arrived since the question, and another program marked it: a plain EXPUNGE would take it.
    bin_.put(4)
    bin_.server["flags"][("Trash", 4)] = b"\\Deleted"
    result = bin_.send(shown)
    assert result.status_code == 200, result.text
    assert result.json() | dict(forgotten=None) == dict(deleted=3, left=0, marked=False, kept=False, forgotten=None)
    assert sorted(result.json()["forgotten"]) == sorted(refs.values())
    assert bin_.left() == [4] and bin_.marked() == [4]
    assert bin_.changed() == [b"UID STORE 1,2,3 +FLAGS.SILENT (\\Deleted)", b"UID EXPUNGE 1,2,3"]
    assert not {b"EXPUNGE", b"CLOSE"} & set(bin_.server["verbs"])
    assert not kept(bin_.user) and not everywhere("Geheim")
    assert bin_.send(shown).status_code == 409 and len(bin_.changed()) == 2


def test_a_large_bin_goes_in_signed_portions_and_single_mails_by_themselves(bin_):
    bin_.put(*range(4, 251))
    shown = bin_.ask()
    assert shown["total"] == 250 and len(shown["names"]) == 20
    assert [len(p["uids"]) for p in shown["portions"]] == [200, 50]
    assert bin_.send(shown, 1).json()["deleted"] == 50 and bin_.left() == list(range(1, 201))
    refs = bin_.seen()
    one = bin_.ask(ids=[refs[200]])
    assert one["total"] == 1 and one["names"] == ["Geheim 200"]
    assert bin_.send(one).json()["deleted"] == 1 and bin_.left() == list(range(1, 200))
    assert bin_.post(ids=[str(uuid4())]).status_code == 409


def test_a_mail_something_was_made_from_keeps_only_a_bare_reference(bin_):
    refs = bin_.seen()
    task = str(uuid4())
    with connection(bin_.user["id"]) as db:
        db.execute("UPDATE inbox_message_states SET favorite=true WHERE id=%s", (refs[1],))
        db.execute("INSERT INTO inbox_handoff_receipts(owner_id,operation_id,message_id,fingerprint,result)"
                   " VALUES(%s,%s,%s,'x',%s)", (bin_.user["id"], task, refs[1], json.dumps(dict(note=task))))
        db.execute("INSERT INTO inbox_mail_operations(id,owner_id,request_hash,state,results) VALUES(%s,%s,'x',"
                   "'accepted',%s)", (str(uuid4()), bin_.user["id"],
                                      json.dumps([dict(reference_id=refs[2], subject="Geheim 2")])))
    assert bin_.send(bin_.ask()).json()["deleted"] == 3
    rows = kept(bin_.user)
    assert [(str(r["id"]), r["metadata"], r["favorite"]) for r in rows] == [(refs[1], {}, False)]
    assert len(kept(bin_.user, "inbox_handoff_receipts")) == 1
    assert not everywhere("Geheim")
    assert bin_.native.get("/api/inbox/messages/" + refs[1] + "/reference", headers=auth(bin_.owner)).status_code != 200


@pytest.mark.parametrize("case", ["no uidplus", "no bin", "two bins", "only named Trash", "another folder assigned"])
def test_where_it_cannot_be_done_safely_nothing_is_changed(bin_, case):
    plain = b'* LIST () "/" "Trash"\r\n'
    if case == "no uidplus":
        bin_.server["uidplus"] = False
        sentence = "Der Mailserver kann nicht genau diese Mails löschen."
    elif case == "another folder assigned":
        bin_.assign("INBOX")
        sentence = "Unter Konten ist ein anderer Ordner"
    else:
        bin_.server["folder_lines"] = {"no bin": [b'* LIST () "/" "INBOX"\r\n'], "only named Trash": [plain],
                                       "two bins": [BIN_LINE, b'* LIST (\\Trash) "/" "Deleted"\r\n']}[case]
        sentence = "Der Mailserver sagt nicht eindeutig"
    result = bin_.post()
    assert result.status_code == 409 and result.json()["detail"].startswith(sentence), result.text
    assert not bin_.changed() and bin_.left() == [1, 2, 3]


def test_a_renewed_mailbox_a_refused_command_and_a_forged_portion_delete_nothing(bin_):
    shown = bin_.ask()
    bin_.server["validity"] = 9
    assert bin_.send(shown).status_code == 409
    del bin_.server["validity"]
    assert bin_.send(shown, uids=[1]).status_code == 409
    assert bin_.send(dict(shown, folder="INBOX")).status_code == 409
    assert bin_.send(shown, confirmation="x" * 43).status_code == 409
    bin_.server["refuse"] = {b"SEARCH"}
    assert bin_.send(shown).status_code == 502
    assert not bin_.changed() and bin_.left() == [1, 2, 3]


@pytest.mark.parametrize("command", [b"STORE", b"EXPUNGE"])
def test_a_refusal_leaves_no_mark_but_anothers(bin_, command):
    bin_.server["flags"][("Trash", 2)] = b"\\Deleted"
    shown = bin_.ask()
    bin_.server["refuse"] = {command}
    result = bin_.send(shown).json()
    assert result["deleted"] == 0 and result["left"] == 3, result
    # With STORE refused the mark cannot be taken off either, and none was set.
    assert result["marked"] is (command == b"STORE"), result
    assert bin_.left() == [1, 2, 3] and bin_.marked() == [2]


def test_a_broken_connection_is_reported_as_it_is_and_never_repeated(bin_):
    bin_.seen()
    shown = bin_.ask()
    bin_.server["drop_expunge"] = 2
    result = bin_.send(shown).json()
    assert (result["deleted"], result["left"], result["marked"]) == (2, 1, False), result
    assert bin_.left() == [3] and not bin_.marked() and len(kept(bin_.user)) == 1
    assert sum(c.startswith(b"UID EXPUNGE") for c in bin_.changed()) == 1


def test_an_unknown_outcome_is_called_unknown(bin_):
    bin_.seen()
    shown = bin_.ask()
    bin_.server["drop_expunge"] = 0
    bin_.server["down_after_drop"] = True
    result = bin_.send(shown).json()
    assert result == dict(unknown=True, deleted=0, left=3), result
    assert len(kept(bin_.user)) == 3


def test_only_her_own_mailbox_in_her_own_request(bin_):
    shown = bin_.ask()
    stranger, _ = account()
    assert bin_.post(owner=stranger).status_code == 404
    assert bin_.post(owner=stranger, folder=shown["folder"], validity=shown["validity"],
                     **shown["portions"][0]).status_code == 404
    headers = auth(bin_.owner) | {"X-Lumen-CSRF": ""}
    assert bin_.post(headers=headers).status_code == 403
    assert bin_.post(headers=headers, folder=shown["folder"], validity=shown["validity"],
                     **shown["portions"][0]).status_code == 403
    assert not bin_.changed() and bin_.left() == [1, 2, 3]


def test_gmail_over_its_service_hears_that_google_does_not_allow_it(box):
    result = box.post(URL, account=box.id)
    assert result.status_code == 409, result.text
    assert result.json()["detail"] == "Gmail erlaubt Lumen kein endgültiges Löschen. Leere den Papierkorb in Gmail."


def test_only_the_persons_click_expunges():
    sources = {p.relative_to(ROOT / "rust/src").as_posix(): p.read_text() for p in (ROOT / "rust/src").rglob("*.rs")}
    assert [name for name, text in sources.items() if "UID EXPUNGE {" in text] == ["mail_transport.rs"]
    assert [name for name, text in sources.items() if "mail_transport::expunge(" in text] == ["purge/mail.rs"]
    # The clock finishes what a deletion noted (`due`); it expunges nothing.
    assert sorted(name for name, text in sources.items() if "purge::mail::" in text) == ["api.rs", "service_calls.rs"]
    assert sources["service_calls.rs"].count("purge::") == sources["service_calls.rs"].count("purge::mail::due(db)") == 1
    assert not any('"EXPUNGE' in text or '"CLOSE' in text for text in sources.values())


def test_a_mail_the_server_keeps_despite_its_ok_loses_our_mark(bin_):
    bin_.seen()
    shown = bin_.ask()
    bin_.server["stubborn"] = 2
    result = bin_.send(shown).json()
    assert (result["deleted"], result["left"], result["marked"]) == (2, 1, False), result
    assert bin_.left() == [2] and not bin_.marked() and len(kept(bin_.user)) == 1


def test_old_rows_notices_and_analyses_of_a_deleted_mail_go_too(bin_):
    refs = bin_.seen()
    old, copy, task = str(uuid4()), str(uuid4()), str(uuid4())
    with connection() as db:
        who = bin_.user["id"]
        db.execute("INSERT INTO inbox_sync_state(account_id,user_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                   (bin_.id, who))
        # Mail 1 was listed in the inbox before another program threw it away; mail 2 still has a copy there.
        db.execute("INSERT INTO inbox_sync_folders(account_id,user_id,folder,validity,uids,checked_at)"
                   " VALUES(%s,%s,'INBOX',7,'{\"82\":true}',now())", (bin_.id, who))
        for identity, uid, message in [(old, 81, "<1@example.test>"), (copy, 82, "<2@example.test>")]:
            db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,updated)"
                       " VALUES(%s,%s,%s,'INBOX',7,%s,%s,now()-interval '1 hour')",
                       (identity, who, bin_.id, uid, json.dumps(dict(subject=f"Kopie {uid}", message_id=message))))
        db.execute("INSERT INTO notifications(user_id,data_owner,title,body,origin) SELECT %s,data_owner,"
                   "'Zeit zum Nachfassen','Geheim 1',%s FROM mail_accounts WHERE id=%s",
                   (who, json.dumps(dict(kind="inbox_message", id=refs[1])), bin_.id))
    chat = native_worker.running_task(bin_.user, tools_enabled=True)
    with connection() as db:
        db.execute("UPDATE tasks SET prompt='Geheim 3',result='Geheim 3' WHERE id=%s", (chat["id"],))
        db.execute("INSERT INTO inbox_mail_analyses(id,owner_id,message_id,task_id,purpose) VALUES(%s,%s,%s,%s,"
                   "'summary')", (task, bin_.user["id"], refs[3], chat["id"]))
    assert bin_.send(bin_.ask()).json()["deleted"] == 3
    with connection() as db:
        rows = {str(r["id"]) for r in db.execute("SELECT id FROM inbox_message_states WHERE folder='INBOX'")}
    assert rows == {copy} and not everywhere("Geheim") and not everywhere("Kopie 81")


def test_the_mail_check_brings_nothing_back(bin_, monkeypatch):
    bin_.seen()
    assert bin_.send(bin_.ask()).json()["deleted"] == 3
    bin_.owner.post(f"/api/inbox/accounts/{bin_.id}/sync").raise_for_status()
    for _ in range(4):
        native_worker.mail_sync(bin_.id)
    assert not kept(bin_.user) and not everywhere("Geheim")


def test_the_phone_with_the_inbox_may_and_no_program_may(bin_):
    ticket, body = start(bin_.owner)
    mobile = phone()
    assert mobile.post('/api/auth/mobile/claim', json=body).status_code == 200
    assert bin_.owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).status_code == 200
    mobile.headers['X-Lumen-CSRF'] = mobile.post('/api/auth/mobile/exchange', json=body).json()['csrf']
    rights = "/api/devices/" + ticket['id'] + "/data-access"

    def grant(*areas):
        bin_.owner.put(rights, json=dict(areas=list(areas),
                                         revision=bin_.owner.get(rights).json()["revision"])).raise_for_status()

    desktop = pair(bin_.owner)
    helper, _ = paired(bin_.owner, ["inbox"])
    for headers in [dict(helper.headers), {"Authorization": "Bearer " + desktop["token"]},
                    {"Authorization": "Bearer " + desktop["seat_token"]}]:
        assert bin_.native.post(URL, json=dict(account=bin_.id), headers=headers).status_code in (401, 403)
    grant("notes")
    assert mobile.post(URL, json=dict(account=bin_.id)).status_code == 403
    grant("inbox")
    assert mobile.post(URL, json=dict(account=bin_.id)).status_code == 200
    assert not bin_.changed() and bin_.left() == [1, 2, 3]


def receipts_of_a_run(bin_, refs):
    """What a run keeps after it looked at the bin and read one mail, in the forms the tools store."""
    body, note = b"Geheim body", b"Geheim attachment line\n"
    bin_.server["body_parts"] = {"1": body, "2": note}
    bin_.server["bodystructure"] = (b"(" + leaf("text/plain", body) + leaf("text/plain", note, name="note.txt")
                                    + b' "MIXED" NIL NIL NIL NIL)')
    task = native_worker.running_task(bin_.user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_inbox_search", dict(account_id=bin_.id, filters=dict(folder=TRASH)))
    tool_dispatch.invoke(task, "lumen_inbox_read", dict(area="mail", resource=refs[1]))
    tool_dispatch.invoke(task, "lumen_inbox_attachment_read", dict(message_id=refs[1], part=0))
    return task


def calls():
    with connection() as db:
        return db.execute("SELECT name,arguments::text||result::text AS text FROM assistant_tool_calls ORDER BY name").fetchall()


def clock():
    with connection() as db:
        db.execute("UPDATE mail_purge_due SET created=created-interval '3 minutes'")
    native_worker.step("requests")


def noted():
    with connection() as db:
        return db.execute("SELECT count(*) n FROM mail_purge_due").fetchone()["n"]


def test_no_receipt_keeps_a_mail(bin_):
    refs = bin_.seen()
    receipts_of_a_run(bin_, refs)
    assert len(calls()) == 3 and all("Geheim" in row["text"] for row in calls())
    result = bin_.send(bin_.ask())
    assert result.status_code == 200 and result.json()["kept"] is False, result.text
    assert not everywhere("Geheim") and not noted()


def test_receipts_that_could_not_be_emptied_are_emptied_later(bin_):
    refs = bin_.seen()
    receipts_of_a_run(bin_, refs)
    with connection() as db:
        db.execute("CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RAISE EXCEPTION ''no''; END'")
        db.execute("CREATE TRIGGER refuse BEFORE UPDATE ON assistant_tool_calls FOR EACH ROW EXECUTE FUNCTION refuse()")
    result = bin_.send(bin_.ask())
    assert result.status_code == 200 and result.json()["deleted"] == 3, result.text
    # Everything else of the mails is gone at once; only the receipts wait.
    assert not kept(bin_.user) and {table for table, _ in everywhere("Geheim")} == {"assistant_tool_calls"}
    assert noted() == 1
    assert any("Geheim" in row["text"] for row in calls())
    with connection() as db:
        db.execute("DROP TRIGGER refuse ON assistant_tool_calls")
    clock()
    assert not everywhere("Geheim") and not noted()


def test_a_mail_restored_on_the_phone_keeps_everything(bin_):
    refs = bin_.seen()
    receipts_of_a_run(bin_, refs)
    shown = bin_.ask()
    bin_.server["messages"].clear()
    assert bin_.send(shown).status_code == 409
    assert len(kept(bin_.user)) == 3 and all("Geheim" in row["text"] for row in calls()) and not noted()


def test_a_lost_answer_is_made_up_once_the_folder_was_listed_again(bin_):
    refs = bin_.seen()
    receipts_of_a_run(bin_, refs)
    shown = bin_.ask()
    bin_.server["drop_expunge"] = 0
    bin_.server["down_after_drop"] = True
    assert bin_.send(shown).json()["unknown"] is True
    clock()
    assert len(kept(bin_.user)) == 3 and noted() == 1
    # The mail check lists the folder: two are gone, one is still there.
    with connection() as db:
        db.execute("INSERT INTO inbox_sync_state(account_id,user_id) VALUES(%s,%s) ON CONFLICT DO NOTHING", (bin_.id, bin_.user["id"]))
        db.execute("DELETE FROM inbox_sync_folders WHERE account_id=%s", (bin_.id,))
        db.execute("""INSERT INTO inbox_sync_folders(account_id,user_id,folder,validity,uids,checked_at)
                      SELECT account_id,%s,folder,validity,'{"3":{}}',now() FROM mail_purge_due""", (bin_.user["id"],))
    clock()
    assert [row["uid"] for row in kept(bin_.user)] == [3] and not noted()
    assert not everywhere("Geheim 1")


def lost_answer(bin_):
    """A deletion whose answer never came, its note old enough for the clock."""
    refs = bin_.seen()
    receipts_of_a_run(bin_, refs)
    shown = bin_.ask()
    bin_.server["drop_expunge"] = 0
    bin_.server["down_after_drop"] = True
    assert bin_.send(shown).json()["unknown"] is True
    return refs


def listed(bin_, folder, uids, renumbered=0):
    with connection() as db:
        db.execute("INSERT INTO inbox_sync_state(account_id,user_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                   (bin_.id, bin_.user["id"]))
        db.execute("DELETE FROM inbox_sync_folders WHERE account_id=%s AND folder=%s", (bin_.id, folder))
        db.execute("""INSERT INTO inbox_sync_folders(account_id,user_id,folder,validity,uids,checked_at)
                      SELECT account_id,%s,%s,validity+%s,%s,now() FROM mail_purge_due""",
                   (bin_.user["id"], folder, renumbered, Jsonb({str(uid): {} for uid in uids})))


def test_a_mail_brought_back_after_a_lost_answer_is_not_counted_as_deleted(bin_):
    lost_answer(bin_)
    with connection() as db:
        db.execute("""INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite)
                      SELECT gen_random_uuid(),owner_id,account_id,'INBOX',validity,41,metadata,false
                      FROM inbox_message_states WHERE uid=1""")
    listed(bin_, TRASH, [3])
    listed(bin_, "INBOX", [41])
    clock()
    assert sorted(row["uid"] for row in kept(bin_.user)) == [1, 3, 41] and not noted()


def test_a_renumbered_bin_counts_nothing_as_deleted(bin_):
    lost_answer(bin_)
    listed(bin_, TRASH, [7], renumbered=1)
    clock()
    assert len(kept(bin_.user)) == 3 and not noted()


def test_every_folder_is_listed_again_before_a_missing_mail_counts(bin_):
    lost_answer(bin_)
    listed(bin_, TRASH, [3])
    with connection() as db:
        db.execute("UPDATE inbox_sync_state SET folders=%s WHERE account_id=%s",
                   (Jsonb([dict(id=TRASH), dict(id="INBOX")]), bin_.id))
    clock()
    assert len(kept(bin_.user)) == 3 and noted() == 1


def test_a_folder_that_never_can_be_listed_keeps_no_deleted_words_for_ever(bin_):
    lost_answer(bin_)
    with connection() as db:
        db.execute("UPDATE mail_purge_due SET created=now()-interval '25 hours'")
    listed(bin_, TRASH, [3])
    with connection() as db:
        db.execute("UPDATE inbox_sync_state SET folders=%s WHERE account_id=%s",
                   (Jsonb([dict(id=TRASH), dict(id="Huge")]), bin_.id))
    clock()
    assert [row["uid"] for row in kept(bin_.user)] == [3] and not noted() and not everywhere("Geheim 1")


def test_removing_the_account_works_off_what_was_noted(bin_):
    lost_answer(bin_)
    assert bin_.owner.delete(f"/api/inbox/accounts/{bin_.id}").status_code == 200
    clock()
    assert not noted() and not everywhere("Geheim body")


def test_notes_that_keep_failing_hold_up_no_later_one(bin_):
    lost_answer(bin_)
    with connection() as db:
        db.execute("""INSERT INTO mail_purge_due(user_id,account_id,folder,validity,uids,created)
                      SELECT user_id,account_id,folder,-1,uids,created-interval '1 hour'
                      FROM mail_purge_due,generate_series(1,20)""")
        db.execute("UPDATE inbox_sync_state SET folders='[]' WHERE account_id=%s", (bin_.id,))
        db.execute("UPDATE mail_purge_due SET gone=true")
    clock()
    assert noted() == 21
    clock()
    assert noted() == 20

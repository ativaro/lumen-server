"""`lumen_files_transfer` (`rust/src/file_transfer.rs`): a file from one of the person's places to another, byte for
byte, by the rights of each place. Lumen's computer is the real `lumen-backend code-runtime`; the paired desktop is
a stand-in that answers `take` and `put` through that same runtime, using `lumen-computer-files`.
The Desktop path resolution and switch are covered in its native service tests."""
import base64
import hashlib
import os
from uuid import UUID

import pytest
from fastapi import HTTPException

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from rust_tool_fixture import drive_tools as drive_tools
from test_auth import account
from test_own_computer import computer as computer  # noqa: F401  (fixture)
from test_drive_sharing import grant
from test_paired_computer import (NEEDS_YES, after_mail, asking, clock_run, decide, device, echo, parked, pc, person,
                                  refused, resumed, routine_of, run, woken_by)
from test_rust_api import auth
from test_rust_mail_body import leaf
from test_rust_mail_folders import imap_server as imap_server, mailbox as account_mailbox  # noqa: F401
from test_taskexec import submit
from test_taskexec_tools import call, receipts, value
from test_vault_remote_unlock import mobile

PIECE = 512 * 1024  # `computer_files::PIECE`
TOOL = "lumen_files_transfer"


@pytest.fixture(autouse=True)
def isolated(isolated_database):
    yield


@pytest.fixture
def server(monkeypatch, rust_server):
    """The API process, where a call that names her own computer runs. Ask for `computer` before it."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    return rust_server


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def upload(client, name, blob, mime="application/octet-stream", **fields):
    response = client.post("/api/files", files={"file": (name, blob, mime)}, data=fields)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def download(client, file):
    response = client.get(f"/api/files/{file}/content")
    assert response.status_code == 200, response.text
    return response.content


def move(task, source, target):
    return tool_dispatch.invoke(task, TOOL, {"from": source, "to": target})


def kept_back(task, source, target, *words):
    with pytest.raises(HTTPException) as refusal:
        move(task, source, target)
    assert all(word in refusal.value.detail for word in words), refusal.value.detail
    return refusal.value.status_code


def drive(file):
    return {"place": "drive", "id": str(file)}


def here(path):
    """Lumen's computer on the Server."""
    return {"place": "computer", "path": path}


def there(machine, path):
    """Her own computer."""
    return {"place": "computer", "computer": machine["id"], "path": path}


def into_drive(**fields):
    return {"place": "drive", **fields}


def stand_in(computer, folder):
    """What the stand-in desktop answers: `take` and `put` of the real computer, in a folder of its own."""
    def answer(host, request):
        body = dict(request)
        operation = body.pop("op")
        if operation not in ("take", "put"):
            return echo(host, request)
        body.update(owner=folder[0], conversation=folder[1])
        reply = computer.client.post("/" + operation, json=body)
        return reply.json() if reply.status_code == 200 else {"error": reply.json()["detail"]}
    return answer


def box(computer, user, task):
    return computer.folder((str(user["id"]), str(task["conversation_id"]))) / "box"


def test_drive_and_lumens_computer_exchange_a_file_byte_for_byte(computer):
    client, user = account()
    task = running_task(user)
    blob = os.urandom(2 * PIECE + 123)  # three pieces
    original = upload(client, "daten.bin", blob)
    folder = box(computer, user, task)
    moved = move(task, drive(original), here("eingang/"))
    assert moved == {"place": "computer", "path": str(folder / "eingang/daten.bin"), "size": len(blob),
                     "sha256": digest(blob)}
    assert (folder / "eingang/daten.bin").read_bytes() == blob
    # The command line works with it, and what it makes goes to Drive, where Lumen reads it.
    desk = (str(user["id"]), str(task["conversation_id"]))
    out = computer.run(desk, "sha256sum eingang/daten.bin | cut -c1-64; printf 'Monat;Euro\\nMai;12\\n' > tabelle.csv")
    assert out["output"].strip() == digest(blob), out
    saved = move(task, here("tabelle.csv"), into_drive())
    assert saved["name"] == "tabelle.csv" and download(client, saved["file_id"]) == b"Monat;Euro\nMai;12\n"
    assert "Mai;12" in tool_dispatch.invoke(task, "lumen_files_read", {"id": saved["file_id"]})["text"]
    # A picture it drew there comes back with the reference that shows it; a table has none.
    computer.run(desk, "printf 'gezeichnet' > diagramm.png")
    drawn = move(task, here("diagramm.png"), into_drive())
    assert drawn["picture"] == (f"![](/api/files/{drawn['file_id']}/content?preview=true)"
                                f"[diagramm.png](/?app=reader&file={drawn['file_id']})")
    assert "picture" not in saved
    # Once more: the same bytes there are the same answer. Other bytes are never replaced.
    assert move(task, drive(original), here("eingang/daten.bin"))["sha256"] == digest(blob)
    computer.run(desk, "printf hers > eigene.bin")
    kept_back(task, drive(original), here("eigene.bin"), "gibt es schon", "Nichts wird ersetzt")
    assert (folder / "eigene.bin").read_bytes() == b"hers"
    assert not [p.name for p in folder.rglob(".lumen-*.part")]
    # Nothing outside the folder of this conversation, neither by name nor through a link a command left.
    computer.run(desk, "ln -s /etc raus; ln -s /etc/hostname name")
    for path in ("/etc/hostname", "../jobs/x", "raus/hostname", "name"):
        kept_back(task, here(path), into_drive())
    kept_back(task, drive(original), here("raus/neu.bin"))
    kept_back(task, drive(original), here("../neu.bin"))
    # Within Drive there are the tools of Drive.
    kept_back(task, drive(original), into_drive(), "lumen_drive_copy")


def mail_with(imap_server, monkeypatch, tmp_path, invoice):
    """A mailbox with one mail that carries `invoice`; the person, and the attachment as a source."""
    plain, encoded = b"Rechnung anbei.", base64.encodebytes(invoice).replace(b"\n", b"\r\n")
    imap_server["messages"] = {1: b"From: Sender <sender@example.test>\r\nTo: Reader <reader@example.test>\r\n"
                                  b"Subject: Rechnung\r\nDate: Fri, 6 Nov 2026 10:00:00 +0100\r\n\r\n"}
    imap_server["body_parts"] = {"1": plain, "2": encoded}
    imap_server["bodystructure"] = (b"(" + leaf("text/plain", plain)
                                    + leaf("application/pdf", encoded, "BASE64", name="rechnung.pdf")
                                    + b' "MIXED" NIL NIL NIL NIL)')
    client, user, cfg, _ = account_mailbox(imap_server, monkeypatch, tmp_path)
    row = tool_dispatch.invoke(running_task(user), "lumen_inbox_search", {"account_id": cfg["id"]})["messages"][0]
    return client, user, {"place": "mail", "id": str(row["reference_id"]), "part": 0}


def test_a_mail_attachment_lands_in_the_tax_folder_and_on_the_computer_unchanged(computer, imap_server, monkeypatch,
                                                                                 tmp_path):
    invoice = b"%PDF-1.7\n" + os.urandom(PIECE + 4096)
    client, user, mail = mail_with(imap_server, monkeypatch, tmp_path, invoice)
    task = running_task(user)
    folder = tool_dispatch.invoke(task, "lumen_drive_create_folder", {"name": "Steuer"})["id"]
    saved = move(task, mail, into_drive(folder_id=folder))
    assert (saved["name"], saved["folder_id"], saved["sha256"]) == ("rechnung.pdf", folder, digest(invoice))
    assert download(client, saved["file_id"]) == invoice
    listed = client.get(f"/api/files/{saved['file_id']}").json()
    assert (listed["folder_id"], listed["mime"]) == (folder, "application/pdf")
    move(task, mail, here("rechnung.pdf"))
    assert (box(computer, user, task) / "rechnung.pdf").read_bytes() == invoice
    assert not {b"STORE", b"APPEND", b"EXPUNGE"} & set(imap_server["verbs"])  # the mailbox stays as it was
    # Somebody else's mail is not a source.
    _, stranger = account()
    kept_back(running_task(stranger), mail, into_drive())


def stored(client):
    return sorted((f["name"], str(f["folder_id"]), f["id"]) for f in client.get("/api/files").json())


def turned_away(task, name, arguments, *statuses):
    with pytest.raises(HTTPException) as refusal:
        tool_dispatch.invoke(task, name, arguments)
    assert refusal.value.status_code in (statuses or (403,)), (name, refusal.value.detail)
    return refusal.value.detail


def set_files_level(client, level):
    revision = client.get("/api/acts/levels").json()["revision"]
    client.put("/api/acts/levels", json={"revision": revision, "levels": {"files": level}}).raise_for_status()


def test_her_routine_adds_to_her_drive_without_a_yes_and_replaces_nothing(vault_storage, computer, server, imap_server,
                                                                          monkeypatch, tmp_path):
    with connection() as db:  # a copy in Drive wants a checked storage beside the local one
        db.execute("INSERT INTO storage_classes VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
                   (vault_storage,))
    invoice = b"%PDF-1.7\n" + os.urandom(4096)
    owner, user, mail = mail_with(imap_server, monkeypatch, tmp_path, invoice)
    routine = routine_of(owner)
    folder = owner.post("/api/file-folders", json={"name": "Steuer"}).json()["id"]
    own = upload(owner, "liste.txt", b"meine Liste\n", "text/plain")
    top = upload(owner, "rechnung.pdf", b"eine andere\n", "application/pdf")  # taken at the top, not in the folder
    # "Invoices from the mail into the tax folder": it has read a foreign mail, nobody watches, no yes.
    task = after_mail(user, routine)
    assert {TOOL, "lumen_drive_copy", "lumen_drive_create_folder", "lumen_drive_pdf_export"} <= {
        entry["name"] for entry in tool_dispatch.catalogue(task)}
    saved = move(task, mail, into_drive(folder_id=folder))
    assert download(owner, saved["file_id"]) == invoice and saved["folder_id"] == folder
    year = tool_dispatch.invoke(task, "lumen_drive_create_folder", {"name": "2026", "parent_id": folder})
    copied = tool_dispatch.invoke(task, "lumen_drive_copy",
                                  {"id": own, "revision": 1, "name": "kopie.txt", "folder_id": year["id"]})
    assert download(owner, copied["id"]) == b"meine Liste\n"
    # Nothing is replaced: a taken name is refused and what lies there stays. Changing what is there stays hers.
    before = stored(owner)
    assert kept_back(clock_run(user, routine), mail, into_drive(folder_id=folder), "existiert bereits") == 409
    assert "existiert bereits" in turned_away(clock_run(user, routine), "lumen_drive_copy",
                                              {"id": own, "revision": 1, "name": "rechnung.pdf", "folder_id": folder}, 409)
    turned_away(clock_run(user, routine), "lumen_drive_create_folder", {"name": "2026", "parent_id": folder}, 409)
    waiting = tool_dispatch.invoke(clock_run(user, routine), "lumen_trash", {"action": "trash", "items": [{"kind": "file", "id": own, "revision": 1}]})
    assert waiting["done"] is False and "setting for this area" in waiting["status"]
    assert stored(owner) == before and download(owner, saved["file_id"]) == invoice
    assert download(owner, top) == b"eine andere\n"
    # A wake of hers is such a run as well.
    woken = woken_by(running_task(user, tools_enabled=True))
    assert move(woken, mail, into_drive(name="vom Wecken.pdf"))["sha256"] == digest(invoice)
    # Her "nur lesen" for Dateien holds.
    set_files_level(owner, "read")
    before = stored(owner)
    assert kept_back(clock_run(user, routine), mail, into_drive(name="gesperrt.pdf"), "nur lesen") == 403
    assert "nur lesen" in turned_away(clock_run(user, routine), "lumen_drive_create_folder", {"name": "gesperrt"})
    assert stored(owner) == before


def test_nobody_but_her_own_routines_and_wakes_adds_to_drive_and_only_to_hers(computer, server, imap_server,
                                                                              monkeypatch, tmp_path):
    invoice = b"%PDF-1.7\n" + os.urandom(4096)
    owner, user, mail = mail_with(imap_server, monkeypatch, tmp_path, invoice)
    routine = routine_of(owner)
    folder = owner.post("/api/file-folders", json={"name": "Steuer"}).json()["id"]
    own = upload(owner, "liste.txt", b"meine Liste\n", "text/plain")
    assert move(clock_run(user, routine), mail, into_drive())["sha256"] == digest(invoice)  # hers may
    # A subtask, a member's question, a turn a program began in her name (a step of a Code automation is one).
    _, other = account()
    parent = clock_run(user, routine)
    before = stored(owner)
    for task in (running_task(user, watched=False, asked=False, delegated_by=parent["id"], delegated_generation=1),
                 running_task(user, initiator_id=other["id"]), running_task(user, watched=False)):
        turned_away(task, TOOL, {"from": mail, "to": into_drive(name="neu.pdf")})
    # The tools that add are refused to a subtask and to a member's question; a program's turn has them like every run nobody
    # watches, at the level of the area: they wait for her yes (`acts::hold`), nothing is made.
    for task in (running_task(user, watched=False, asked=False, delegated_by=parent["id"], delegated_generation=1),
                 running_task(user, initiator_id=other["id"])):
        turned_away(task, "lumen_drive_create_folder", {"name": "neu"})
        turned_away(task, "lumen_drive_copy", {"id": own, "revision": 1, "name": "neu.txt"})
    program = running_task(user, watched=False)
    for name, arguments in (("lumen_drive_create_folder", {"name": "neu"}), ("lumen_drive_copy", {"id": own, "revision": 1, "name": "neu.txt"})):
        assert tool_dispatch.invoke(program, name, arguments)["done"] is False, name
    assert stored(owner) == before
    # Somebody else's account: neither her mail nor her folder nor her file.
    stranger, them = account()
    theirs = clock_run(them, routine_of(stranger))
    assert kept_back(theirs, mail, into_drive()) in (403, 404)
    turned_away(theirs, "lumen_drive_create_folder", {"name": "fremd", "parent_id": folder}, 403, 404)
    turned_away(theirs, "lumen_drive_copy", {"id": own, "revision": 1, "name": "fremd.txt"}, 403, 404)
    assert stored(owner) == before and not stranger.get("/api/files").json()
    # A folder somebody else lets her write into is not her Drive: only watched, as before.
    shared = stranger.post("/api/file-folders", json={"name": "Gemeinsam"}).json()
    grant(stranger, shared, user, "folder", "editor")
    inside = {"name": "neu", "parent_id": shared["id"]}
    assert "eigenen Drive" in turned_away(clock_run(user, routine), "lumen_drive_create_folder", inside)
    kept_back(clock_run(user, routine), mail, into_drive(folder_id=shared["id"]), "Ordner nicht gefunden")
    turned_away(clock_run(user, routine), "lumen_drive_copy",
                {"id": own, "revision": 1, "name": "neu.txt", "folder_id": shared["id"]}, 404)
    assert tool_dispatch.invoke(running_task(user), "lumen_drive_create_folder", inside)["name"] == "neu"


def test_a_file_comes_from_her_computer_to_drive_and_goes_there(computer, server):
    owner, user, desk = person()
    task = running_task(user, UUID(desk["id"]))
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=capabilities||'{drive}' WHERE id=%s", (desk["id"],))
    # Asked from the phone: "Schick mir den Vertrag von meinem PC".
    phone = mobile(user)
    asked = running_task(user, UUID(phone.get("/api/me").json()["user"]["device_id"]))
    pc_folder = (str(user["id"]), str(UUID(int=1)))
    home = computer.folder(pc_folder) / "box"
    contract = b"%PDF-1.7\n" + os.urandom(PIECE + 99)
    computer.run(pc_folder, "mkdir Dokumente")
    (home / "Dokumente/Vertrag.pdf").write_bytes(contract)
    with pc(server, desk, answer=stand_in(computer, pc_folder)) as host:
        saved = move(asked, there(desk, "Dokumente/Vertrag.pdf"), into_drive())
        assert (saved["name"], saved["sha256"], saved["size"]) == ("Vertrag.pdf", digest(contract), len(contract))
        assert phone.get(f"/api/files/{saved['file_id']}/content").content == contract
        assert [r["computer"]["op"] for r in host.requests] == ["take", "take"]
        # And the other way, into a folder of it: the name stays.
        back = move(task, drive(saved["file_id"]), there(desk, "Eingang/"))
        assert back["path"] == str(home / "Eingang/Vertrag.pdf") and (home / "Eingang/Vertrag.pdf").read_bytes() == contract
        assert [r["computer"]["op"] for r in host.requests][2:] == ["put", "put"]
        sent = host.requests[2]["computer"]
        assert set(sent) == {"op", "conversation", "job", "path", "name", "offset", "data", "size", "sha256"}
        assert sent["conversation"] == str(task["conversation_id"]) and len(sent["job"]) == 32
        # Her computer's own refusal is the tool's refusal.
        kept_back(task, there(desk, "gibtsnicht.pdf"), into_drive(), "gibt es dort nicht")
    # A Lumen Desktop from before knows neither operation.
    old = {"error": "Der Rechner versteht diese Anfrage nicht. Nichts wurde ausgeführt."}
    with pc(server, desk, answer=lambda host, request: old):
        kept_back(task, there(desk, "Dokumente/Vertrag.pdf"), into_drive(), "aktualisieren")
        kept_back(task, drive(saved["file_id"]), there(desk, "Neu/"), "aktualisieren")
    with pc(server, desk, switched_on=False) as host:
        assert kept_back(task, there(desk, "Dokumente/Vertrag.pdf"), into_drive(), "nicht verfügbar") == 503
        assert host.requests == []


def test_each_end_keeps_its_rights(computer, server):
    owner, user, desk = person()
    routine = routine_of(owner)
    blob = b"nur Text\n"
    original = upload(owner, "liste.txt", blob, "text/plain")
    mail = {"place": "mail", "id": "00000000-0000-0000-0000-000000000001", "part": 0}
    # A device without Drive or mail in its grants moves nothing of them.
    plain = running_task(user, UUID(device(owner, "Ohne")["id"]))
    for source, target in ((drive(original), here("a.txt")), (here("a.txt"), into_drive()), (mail, here("a.pdf"))):
        assert kept_back(plain, source, target) == 403
    # Her routine reads a place and writes on Lumen's computer; what it puts into Drive is the next test.
    assert move(clock_run(user, routine), drive(original), here("a.txt"))["sha256"] == digest(blob)
    assert TOOL in {entry["name"] for entry in tool_dispatch.catalogue(clock_run(user, routine))}
    # A subtask and a member of a shared place have it as little as the computer.
    part = running_task(user, watched=False, delegated_by=running_task(user)["id"], delegated_generation=1)
    assert TOOL not in {entry["name"] for entry in tool_dispatch.catalogue(part)}
    # A file of somebody else.
    _, other = account()
    kept_back(running_task(other), drive(original), here("fremd.txt"))


def test_one_yes_covers_command_and_transfer_and_where_a_file_came_from_stays(computer, server):
    owner, user, desk = person()
    routine = routine_of(owner)
    pc_folder = (str(user["id"]), str(UUID(int=2)))
    computer.run(pc_folder, "printf 'vom Rechner' > Brief.txt")
    report = upload(owner, "Bericht.txt", b"Bericht\n", "text/plain")
    with pc(server, desk, answer=stand_in(computer, pc_folder)) as host:
        task = after_mail(user, routine)
        kept_back(task, drive(report), there(desk, ""), NEEDS_YES)
        assert host.requests == []
        parked(task)
        row, = asking(server, owner, task)
        assert row["body"] == "Von Drive\nNach Rechner: Home-Ordner", row
        assert (row["title"], row["lines"], row["together"]) == (
            "Dateiübertragung auf deinem Rechner erlauben?", [dict(label="Rechner", text="Rechner")], False), row
        assert decide(server, auth(owner), task, row["id"], True).status_code == 200
        task = resumed(task)
        assert move(task, drive(report), there(desk, ""))["sha256"] == digest(b"Bericht\n")
        # The one yes covers the commands of this run there as well.
        assert run(task, desk["id"], "ls")["exit_code"] == 0
        # What came from her own computer is no more foreign in Drive than there (decision 58); what came off
        # Lumen's computer, which has the network, is not surely hers.
        watched = running_task(user)
        brought = move(watched, there(desk, "Brief.txt"), into_drive())
        assert download(owner, brought["file_id"]) == b"vom Rechner"
        computer.run((str(user["id"]), str(watched["conversation_id"])), "printf netz > Netz.txt")
        move(watched, here("Netz.txt"), into_drive())
        own = clock_run(user, routine)
        tool_dispatch.invoke(own, "lumen_files_search", {"query": "Brief"})
        assert tool_dispatch.recorded(own, "lumen_files_search")["own:read"] is True
        assert run(own, desk["id"], "ls")["exit_code"] == 0
        seen = clock_run(user, routine)
        tool_dispatch.invoke(seen, "lumen_files_search", {"query": "Netz"})
        assert "own:read" not in tool_dispatch.recorded(seen, "lumen_files_search")
        refused(seen, desk["id"], NEEDS_YES)


def test_a_whole_run_with_a_scripted_model_brings_a_file_over_and_back(computer, monkeypatch, rust_server):
    client, user = account()
    blob = b"3\n4\n5\n"
    original = upload(client, "zahlen.txt", blob, "text/plain")
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        moved = value(call(native, TOOL, {"from": drive(original), "to": here("zahlen.txt")}, 2))
        adding = "python3 -c 'print(sum(map(int, open(\"zahlen.txt\"))))' | tee summe.txt"
        seen["sum"] = value(call(native, "lumen_computer_run", {"command": adding}, 3))["output"]
        seen["saved"] = value(call(native, TOOL, {"from": here("summe.txt"), "to": into_drive(name="Summe.txt")}, 4))
        # A retried request is the recorded answer, not a second file.
        assert value(call(native, TOOL, {"from": here("summe.txt"), "to": into_drive(name="Summe.txt")}, 4)) == seen["saved"]
        seen["moved"] = moved
        check()
        return "Die Summe liegt in Drive."

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, "Rechne die Zahlen zusammen und lege das Ergebnis ab.", tools=True)
    assert native_worker.step(f"execute:{identity}:1") == {"ran": "native"}
    with connection() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
    assert task["state"] == "completed", task["error"]
    assert seen["moved"]["sha256"] == digest(blob) and seen["sum"] == "12\n", seen
    assert download(client, seen["saved"]["file_id"]) == b"12\n"
    assert [(r["name"], r["state"]) for r in receipts(identity)] == [
        (TOOL, "completed"), ("lumen_computer_run", "completed"), (TOOL, "completed")]
    assert [f["name"] for f in client.get("/api/files").json()].count("Summe.txt") == 1


UPDATE = "lumen_drive_update"
BEFORE, AFTER = b"Monat;Euro\nMai;12\n", b"Monat;Euro\nMai;15\n"


def update(task, file, path, content, revision=1):
    """What lies at `path` on Lumen's computer, saved as the new version of the Drive file read as `file`."""
    return tool_dispatch.invoke(task, UPDATE, {"id": str(file), "revision": revision, "path": path,
                                               "sha256": digest(content), "changes": "Mai steht auf 15."})


def steps(client, task):
    return [row for row in reversed(client.get("/api/acts").json()) if row["task_id"] == str(task["id"])]


def answered(client, step, allow=True):
    response = client.post(f"/api/acts/{step['id']}/decision", json={"allow": allow})
    assert response.status_code == 200, response.text
    return response.json()


def versions(client, file):
    """(version, id) of every version, the current one first."""
    rows = sorted(client.get(f"/api/files/{file}/versions").json(), key=lambda row: -row["version"])
    assert [row["current"] for row in rows] == [True] + [False] * (len(rows) - 1), rows
    return [(row["version"], row["id"]) for row in rows]


def edited(computer, client, user, task, folder=None):
    """„Ändere die Zahl in meiner Tabelle“: she has a table, the run brought it over and changed the number there."""
    fields = {"folder": folder} if folder else {}
    original = upload(client, "tabelle.csv", BEFORE, "text/csv", **fields)
    move(task, drive(original), here("tabelle.csv"))
    computer.run((str(user["id"]), str(task["conversation_id"])), "sed -i s/12/15/ tabelle.csv")
    return original


@pytest.fixture
def traffic(computer, monkeypatch):
    from test_own_computer import Between

    proxy = Between(computer, None, monkeypatch)
    try:
        yield proxy.requests
    finally:
        proxy.server.shutdown()
        proxy.server.server_close()


def test_an_edited_file_becomes_the_new_version_of_the_same_file(computer, traffic):
    client, user = account()
    task = running_task(user)
    folder = client.post("/api/file-folders", json={"name": "Haushalt"}).json()["id"]
    original = edited(computer, client, user, task, folder)
    # What the run brought to its computer counts as foreign content: the change waits for her, nothing is changed yet.
    traffic.clear()
    held = update(task, original, "tabelle.csv", AFTER)
    assert traffic == ["/take"]  # Original hash check only. The rehearsal doesn't read it again.
    assert held["done"] is False and "Not done yet" in held["status"], held
    assert versions(client, original) == [(1, original)]
    step, = steps(client, task)
    assert (step["state"], step["area"], step["label"], step["names"], step["step"]["back"]) == (
        "proposed", "files", "Neue Fassung speichern", {original: "tabelle.csv"}, "version")
    assert answered(client, step)["state"] == "done"
    assert traffic == ["/take", "/take"]  # Recheck the bytes on her yes.
    (number, new), _ = versions(client, original)
    assert number == 2 and download(client, new) == AFTER and download(client, original) == BEFORE
    # The same file in the same place, not a second one beside it.
    assert stored(client) == [("tabelle.csv", folder, new)]
    # „Zurücknehmen“ makes the version from before the file again, as „Als neue Fassung“ does in the app.
    back = client.post(f"/api/acts/{step['id']}/undo", json={})
    assert back.status_code == 200 and back.json()["state"] == "undone", back.text
    (number, restored), *_ = versions(client, original)
    assert number == 3 and download(client, restored) == BEFORE and stored(client) == [("tabelle.csv", folder, restored)]


def test_a_new_version_is_only_made_of_the_file_and_the_bytes_that_were_meant(computer):
    client, user = account()
    task = running_task(user)
    original = edited(computer, client, user, task)
    desk = (str(user["id"]), str(task["conversation_id"]))

    def refused_at_once(*arguments, revision=1, words, status=409):
        with pytest.raises(HTTPException) as refusal:
            update(*arguments, revision=revision)
        assert refusal.value.status_code == status and words in refusal.value.detail, refusal.value.detail
        assert steps(client, arguments[0]) == []  # nothing she would be asked for could work

    refused_at_once(task, original, "tabelle.csv", b"anderes", words="sha256")
    refused_at_once(task, original, "gibtsnicht.csv", AFTER, words="gibt es dort nicht")
    refused_at_once(task, original, "tabelle.csv", AFTER, revision=2, words="seit dem Lesen")
    # A device without Drive in its grants, and somebody else's account.
    plain = running_task(user, UUID(device(client, "Ohne")["id"]))
    with pytest.raises(HTTPException) as refusal:
        update(plain, original, "tabelle.csv", AFTER)
    assert refusal.value.status_code == 403 and steps(client, plain) == [], refusal.value.detail
    _, other = account()
    with pytest.raises(HTTPException) as refusal:
        update(running_task(other), original, "tabelle.csv", AFTER)
    assert refusal.value.status_code in (403, 404)
    assert versions(client, original) == [(1, original)]
    # Between her card and her yes the bytes on the computer change: her yes was to the ones named.
    assert update(task, original, "tabelle.csv", AFTER)["done"] is False
    step, = steps(client, task)
    computer.run(desk, "printf 'Mai;99\\n' > tabelle.csv")
    failed = answered(client, step)
    assert failed["state"] == "failed" and "seit dem Vorschlag geändert" in failed["error"], failed
    assert "sha256" not in failed["error"] and "lumen_" not in failed["error"], failed
    assert versions(client, original) == [(1, original)]
    computer.run(desk, "printf 'Monat;Euro\\nMai;15\\n' > tabelle.csv")
    # Between her card and her yes she uploads a newer version herself: the step fails and hers stays.
    assert update(task, original, "tabelle.csv", AFTER)["done"] is False
    step = [row for row in steps(client, task) if row["state"] == "proposed"][0]
    newer = upload(client, "tabelle.csv", b"von mir\n", "text/csv", replaces=original)
    failed = answered(client, step)
    assert failed["state"] == "failed" and "seit dem Lesen" in failed["error"] and "lumen_" not in failed["error"], failed
    assert versions(client, original) == [(2, newer), (1, original)]
    refused_at_once(running_task(user), original, "tabelle.csv", AFTER, words="seit dem Lesen")


def test_taking_a_new_version_back_never_overwrites_a_newer_one(computer):
    client, user = account()
    task = running_task(user)
    original = edited(computer, client, user, task)
    update(task, original, "tabelle.csv", AFTER)
    step, = steps(client, task)
    answered(client, step)
    (_, new), _ = versions(client, original)
    newer = upload(client, "tabelle.csv", b"von mir\n", "text/csv", replaces=new)
    refused = client.post(f"/api/acts/{step['id']}/undo", json={})
    assert refused.status_code == 409 and "Inzwischen geändert" in refused.json()["detail"], refused.text
    assert versions(client, original)[0] == (3, newer) and download(client, newer) == b"von mir\n"


def waiting(client, task):
    return [row for row in steps(client, task) if row["state"] == "proposed"]


def test_two_new_versions_of_one_file_on_one_card_both_take_and_both_come_back(computer):
    client, user = account()
    task = running_task(user)
    original = edited(computer, client, user, task)
    computer.run((str(user["id"]), str(task["conversation_id"])), "sed s/15/16/ tabelle.csv > neu.csv")
    later = AFTER.replace(b"15", b"16")
    assert update(task, original, "tabelle.csv", AFTER)["done"] is False
    assert update(task, original, "neu.csv", later)["done"] is False
    first, second = waiting(client, task)
    for step in (first, second):
        done = answered(client, step)
        assert done["state"] == "done", done
    (number, head), *_ = versions(client, original)
    assert number == 3 and download(client, head) == later and stored(client)[0][2] == head
    # Newest first, as she takes them back: each makes the version from before it the file again.
    for step, bytes_again in ((second, AFTER), (first, BEFORE)):
        back = client.post(f"/api/acts/{step['id']}/undo", json={})
        assert back.status_code == 200 and back.json()["state"] == "undone", back.text
        assert download(client, versions(client, original)[0][1]) == bytes_again


def test_a_new_version_then_a_new_name_on_one_card(computer):
    client, user = account()
    task = running_task(user)
    original = edited(computer, client, user, task)
    assert update(task, original, "tabelle.csv", AFTER)["done"] is False
    rename = {"kind": "file", "id": str(original), "revision": 1, "action": "rename", "name": "tabelle-2026.csv"}
    assert tool_dispatch.invoke(task, "lumen_drive_edit", rename)["done"] is False
    for step in waiting(client, task):
        done = answered(client, step)
        assert done["state"] == "done", done
    (number, head), *_ = versions(client, original)
    assert number == 2 and download(client, head) == AFTER
    assert [(name, file) for name, _, file in stored(client)] == [("tabelle-2026.csv", head)]
    # The new name stays with the file when the version is taken back.
    step = steps(client, task)[0]
    back = client.post(f"/api/acts/{step['id']}/undo", json={})
    assert back.status_code == 200 and back.json()["state"] == "undone", back.text
    head = versions(client, original)[0][1]
    assert download(client, head) == BEFORE and [(name, file) for name, _, file in stored(client)] == [("tabelle-2026.csv", head)]


def test_a_new_version_then_into_the_bin_on_one_card(computer):
    client, user = account()
    task = running_task(user)
    original = edited(computer, client, user, task)
    assert update(task, original, "tabelle.csv", AFTER)["done"] is False
    binned = {"action": "trash", "items": [{"kind": "file", "id": str(original), "revision": 1}]}
    assert tool_dispatch.invoke(task, "lumen_trash", binned)["done"] is False
    for step in waiting(client, task):
        done = answered(client, step)
        assert done["state"] == "done", done
    assert stored(client) == []
    first, second = steps(client, task)
    for step in (second, first):
        back = client.post(f"/api/acts/{step['id']}/undo", json={})
        assert back.status_code == 200 and back.json()["state"] == "undone", back.text
    assert download(client, stored(client)[0][2]) == BEFORE


def test_the_same_path_twice_says_in_her_words_why_the_first_was_not_saved(computer):
    client, user = account()
    task = running_task(user)
    original = edited(computer, client, user, task)
    later = AFTER.replace(b"15", b"16")
    assert update(task, original, "tabelle.csv", AFTER)["done"] is False
    computer.run((str(user["id"]), str(task["conversation_id"])), "sed -i s/15/16/ tabelle.csv")
    assert update(task, original, "tabelle.csv", later)["done"] is False
    first, second = waiting(client, task)
    failed = answered(client, first)
    assert failed["state"] == "failed" and "sha256" not in failed["error"], failed
    assert answered(client, second)["state"] == "done"
    assert download(client, versions(client, original)[0][1]) == later


def test_a_new_version_is_taken_back_from_a_window_of_lumen_desktop(computer):
    from test_chat_devices import desktop_of, rights
    from test_desktop_app_scopes import app_client
    from test_desktop_seat import seat

    client, user, paired_as, native, _ = desktop_of("Anna", ["chat", "tasks", "drive"])
    window = app_client(native, user, paired_as, "chat")
    seat(paired_as["id"])
    task = running_task(user)
    original = edited(computer, client, user, task)
    update(task, original, "tabelle.csv", AFTER)
    step, = steps(client, task)
    assert answered(window, step)["state"] == "done"
    (_, new), _ = versions(client, original)
    # The window takes the step back; „Als neue Fassung“ in Drive stays the browser's and the Photos window's.
    assert window.post(f"/api/files/{original}/restore?replaces={new}", json={}).status_code == 403

    def opened(*areas):
        """A window after the device's rights were set: setting them ends the windows open before."""
        rights(client, paired_as["id"], list(areas))
        window = app_client(native, user, paired_as, "chat")
        seat(paired_as["id"])
        return window

    # Without the Drive right the step has no way back from there, as for every change of a file.
    assert opened("chat", "tasks").post(f"/api/acts/{step['id']}/undo", json={}).status_code == 409
    assert download(client, versions(client, original)[0][1]) == AFTER
    back = opened("chat", "tasks", "drive").post(f"/api/acts/{step['id']}/undo", json={})
    assert back.status_code == 200 and back.json()["state"] == "undone", back.text
    assert download(client, versions(client, original)[0][1]) == BEFORE


def test_without_a_watcher_a_new_version_follows_the_level_and_never_counts_as_hers(computer, server):
    owner, user, _ = person()
    routine = routine_of(owner)
    original = upload(owner, "Stand.txt", b"alt\n", "text/plain")

    def made(content):
        """A routine of hers that wrote `content` on its computer without reading anything of others."""
        task = clock_run(user, routine)
        computer.run((str(user["id"]), str(task["conversation_id"])), f"printf '{content}\\n' > stand.txt")
        return task

    # „mit Erlaubnis ändern“ holds it.
    task = made("neu")
    head = versions(owner, original)[0][1]
    assert update(task, head, "stand.txt", b"neu\n")["done"] is False and versions(owner, original) == [(1, original)]
    # „ohne Rückfrage“ with the switch makes it at once, with the way back.
    levels = owner.get("/api/acts/levels").json()
    owner.put("/api/acts/levels", json={"revision": levels["revision"], "autonomous": True,
                                        "levels": {"files": "unasked"}}).raise_for_status()
    task = made("neuer")
    done = update(task, head, "stand.txt", b"neuer\n")
    assert done["done"] is True and done["state"] == "done", done
    (number, new), _ = versions(owner, original)
    assert number == 2 and download(owner, new) == b"neuer\n"
    step, = steps(owner, task)
    assert step["asked"] is False and step["can_undo"] is True

    def hers():
        seen = clock_run(user, routine)
        tool_dispatch.invoke(seen, "lumen_files_search", {"query": "Stand"})
        return "own:read" in tool_dispatch.recorded(seen, "lumen_files_search")

    # It came off Lumen's computer, which has the network: not surely hers, also not after „Als neue Fassung“.
    assert not hers()
    assert owner.post(f"/api/files/{original}/restore?replaces={new}", json={}).status_code == 200
    assert hers()  # her first version again
    head = versions(owner, original)[0][1]
    assert owner.post(f"/api/files/{new}/restore?replaces={head}", json={}).status_code == 200
    assert not hers()
    # What she uploads herself over it is hers.
    upload(owner, "Stand.txt", b"meins\n", "text/plain", replaces=versions(owner, original)[0][1])
    assert hers()
    # „nur lesen“ holds.
    set_files_level(owner, "read")
    task = made("gesperrt")
    with pytest.raises(HTTPException) as refusal:
        update(task, versions(owner, original)[0][1], "stand.txt", b"gesperrt\n")
    assert refusal.value.status_code == 403 and "nur lesen" in refusal.value.detail, refusal.value.detail


def test_taking_a_new_version_back_says_why_it_cannot(computer, monkeypatch):
    monkeypatch.setenv("LUMEN_USER_QUOTA_BYTES", str(10 << 30))
    client, user = account()
    owner, who = account()
    shared = upload(owner, "tabelle.csv", BEFORE, "text/csv")
    share = grant(owner, {"id": shared, "revision": 1}, user, role="editor")
    task = running_task(user)
    move(task, drive(shared), here("tabelle.csv"))
    computer.run((str(user["id"]), str(task["conversation_id"])), "sed -i s/12/15/ tabelle.csv")
    assert update(task, shared, "tabelle.csv", AFTER)["done"] is False
    step, = steps(client, task)
    assert answered(client, step)["state"] == "done"
    (_, new), _ = versions(client, shared)

    def why():
        refused = client.post(f"/api/acts/{step['id']}/undo", json={})
        assert refused.status_code == 409, refused.text
        return refused.json()["detail"]

    # Her storage is not the owner's: the owner's is full.
    with connection() as db:
        full = db.execute("SELECT id,size FROM files WHERE id=%s", (new,)).fetchone()
        db.execute("UPDATE files SET size=%s WHERE id=%s", (10 * 1024**3, full["id"]))
    assert why() == "Speicherlimit erreicht."
    with connection() as db:
        db.execute("UPDATE files SET size=%s WHERE id=%s", (full["size"], full["id"]))
    # In the bin.
    def binned(trashed):
        current = owner.get(f"/api/files/{new}").json()
        assert owner.patch(f"/api/files/{new}", json=dict(name=current["name"], folder_id=current["folder_id"],
                                                          revision=current["revision"], trashed=trashed)).status_code == 200

    binned(True)
    assert why() == "Bitte zuerst die Datei aus dem Papierkorb wiederherstellen."
    binned(False)
    # Her permission to edit is gone, then her permission to see it.
    from test_drive_sharing import endpoint
    lowered = owner.post(endpoint("file", new), json=dict(email=user["email"], revision=owner.get(f"/api/files/{new}").json()["revision"],
                                                          role="reader", share_id=share["id"]))
    assert lowered.status_code == 200, lowered.text
    assert why() == "Dieser Inhalt ist nicht zum Bearbeiten freigegeben."
    seen = owner.get(endpoint("file", new)).json()
    member, = seen["members"]
    removed = owner.delete(endpoint("file", new) + "/" + member["id"], params={"revision": seen["revision"]})
    assert removed.status_code == 200, (removed.text, share, member)
    assert why() == "Datei nicht gefunden."
    assert download(owner, new) == AFTER and steps(client, task)[0]["state"] == "done"


def test_a_folder_that_waits_for_her_yes_is_said_so_and_the_woken_run_puts_the_file_in(imap_server, monkeypatch, tmp_path):
    from accounts import no_quiet
    from test_paired_computer import receipt
    client, user, mail = mail_with(imap_server, monkeypatch, tmp_path, b"%PDF-1.4 Rechnung")
    no_quiet(client)
    first = running_task(user, tools_enabled=True)
    receipt(first, "lumen_inbox_read", {"area": "mail"})
    folder = tool_dispatch.invoke(first, "lumen_drive_create_folder", dict(name="Steuer"))["act"]
    move_in = {"from": mail, "to": dict(place="drive", folder_id=folder)}
    with pytest.raises(HTTPException) as refusal:
        tool_dispatch.invoke(first, TOOL, move_in)
    assert refusal.value.status_code == 409 and "wartet noch" in refusal.value.detail, refusal.value.detail
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Gern.',lease_until=now() WHERE id=%s", (first["id"],))
    assert client.post(f"/api/acts/{folder}/decision", json=dict(allow=True)).json()["state"] == "done"
    # The turn her yes woke, as the worker takes it.
    with connection() as db:
        woken = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes' WHERE conversation_id=%s AND id<>%s RETURNING *",
                           (first["conversation_id"], first["id"])).fetchone()
    saved = tool_dispatch.invoke(woken, TOOL, move_in)
    assert saved["folder_id"] == folder, saved

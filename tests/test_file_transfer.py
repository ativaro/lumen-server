"""`lumen_files_transfer` (`rust/src/file_transfer.rs`): a file from one of the person's places to another, byte for
byte, by the rights of each place. Lumen's computer is the real `lumen-backend code-runtime`; the paired desktop is
a stand-in that answers `take` and `put` through that same runtime, so both speak `rust/src/computer_files.rs`.
Lumen Desktop itself does not know the two operations yet; its side is not covered here."""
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
from test_paired_computer import (NEEDS_YES, after_mail, asking, clock_run, decide, device, echo, parked, pc, person,
                                  refused, resumed, routine_of, run)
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
    # Once more: the same bytes there are the same answer. Other bytes are never replaced.
    assert move(task, drive(original), here("eingang/daten.bin"))["sha256"] == digest(blob)
    computer.run(desk, "printf hers > eigene.bin")
    kept_back(task, drive(original), here("eigene.bin"), "gibt es schon", "Nichts wird ersetzt")
    assert (folder / "eigene.bin").read_bytes() == b"hers"
    assert not [p.name for p in folder.rglob(".lumen-*")]
    # Nothing outside the folder of this conversation, neither by name nor through a link a command left.
    computer.run(desk, "ln -s /etc raus; ln -s /etc/hostname name")
    for path in ("/etc/hostname", "../jobs/x", "raus/hostname", "name"):
        kept_back(task, here(path), into_drive())
    kept_back(task, drive(original), here("raus/neu.bin"))
    kept_back(task, drive(original), here("../neu.bin"))
    # Within Drive there are the tools of Drive.
    kept_back(task, drive(original), into_drive(), "lumen_drive_copy")


def test_a_mail_attachment_lands_in_the_tax_folder_and_on_the_computer_unchanged(computer, imap_server, monkeypatch,
                                                                                 tmp_path):
    invoice = b"%PDF-1.7\n" + os.urandom(PIECE + 4096)
    plain, encoded = b"Rechnung anbei.", base64.encodebytes(invoice).replace(b"\n", b"\r\n")
    imap_server["messages"] = {1: b"From: Sender <sender@example.test>\r\nTo: Reader <reader@example.test>\r\n"
                                  b"Subject: Rechnung\r\nDate: Fri, 6 Nov 2026 10:00:00 +0100\r\n\r\n"}
    imap_server["body_parts"] = {"1": plain, "2": encoded}
    imap_server["bodystructure"] = (b"(" + leaf("text/plain", plain)
                                    + leaf("application/pdf", encoded, "BASE64", name="rechnung.pdf")
                                    + b' "MIXED" NIL NIL NIL NIL)')
    client, user, cfg, _ = account_mailbox(imap_server, monkeypatch, tmp_path)
    task = running_task(user)
    row = tool_dispatch.invoke(task, "lumen_inbox_search", {"account_id": cfg["id"]})["messages"][0]
    mail = {"place": "mail", "id": str(row["reference_id"]), "part": 0}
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
    # Nobody watches: reading a place and writing on Lumen's computer go, changing Drive does not (as with a copy).
    unwatched = clock_run(user, routine)
    assert move(unwatched, drive(original), here("a.txt"))["sha256"] == digest(blob)
    before = len(owner.get("/api/files").json())
    assert kept_back(unwatched, here("a.txt"), into_drive()) == 403
    assert len(owner.get("/api/files").json()) == before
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
        assert row["title"].startswith("Datei von oder zu „Rechner“ übertragen")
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
        tool_dispatch.invoke(own, "lumen_drive_search", {"query": "Brief"})
        assert tool_dispatch.recorded(own, "lumen_drive_search")["own:read"] is True
        assert run(own, desk["id"], "ls")["exit_code"] == 0
        seen = clock_run(user, routine)
        tool_dispatch.invoke(seen, "lumen_drive_search", {"query": "Netz"})
        assert "own:read" not in tool_dispatch.recorded(seen, "lumen_drive_search")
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

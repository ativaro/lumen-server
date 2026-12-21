"""What a person's write does is hers, not the connection's: it ends when her page closes, reloads or goes to sleep.

Each way of the server used to need its own `telemetry::owned_request`; `telemetry::owned_writes` makes that the rule of every
request that changes something. Two ways that had no such shell (restoring a note from the trash, restoring a calendar entry), and
the long poll of an outpost, which waits for its caller alone and must still go with it (`/bridge/programs/poll` is routed the same way)."""
import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from database import connection
from service_keys import ticket
from test_auth import account
from test_calendar_series import series
from test_desktop_programs import BRAVE, computer, connect, offered, service_receipts
from test_native_tools import running
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_undo_without_page import asleep, column, goes_on, slow_write
from test_woken_after_allowed import leaves_when, until


def test_restoring_a_note_goes_on_when_the_page_leaves_in_the_middle(isolated_database, rust_server):
    owner, _ = account()
    note = owner.post("/api/documents", json=dict(title="Gone", body="Back", collection="Journal")).json()
    assert owner.delete(f"/api/documents/{note['id']}", params=dict(revision=1)).status_code == 200
    slow_write("documents", "OLD.deleted AND NOT NEW.deleted")
    goes_on(rust_server, owner, f"/api/notes/{note['id']}/restore", dict(revision=2), lambda: column("documents", "deleted", note["id"]), True, False)


def test_restoring_a_calendar_entry_goes_on_when_the_page_leaves_in_the_middle(isolated_database, rust_server):
    client, _, path, body = series()
    url = f"{path}/{body['id']}"
    assert client.delete(f"{url}?revision=1").status_code == 200
    slow_write("inbox_calendar_events", "OLD.payload->>'_trashed' = 'true' AND NEW.payload->>'_trashed' IS NULL")
    goes_on(rust_server, client, f"{url}/restore", dict(revision=2), lambda: column("inbox_calendar_events", "payload->>'_trashed'", body["id"]), "true", None)


def poll(rust_server, path, headers, body):
    """An outpost's or a desktop's long poll over a raw socket: the request goes out, the answer is not waited for."""
    address = urlsplit(str(rust_server.base_url))
    lines = {"Host": address.netloc, "Content-Type": "application/json", "Content-Length": str(len(body)), **headers}
    wire = f"POST {path} HTTP/1.1\r\n" + "".join(f"{key}: {value}\r\n" for key, value in lines.items()) + "\r\n"
    page = socket.create_connection((address.hostname, address.port), timeout=5)
    page.sendall(wire.encode() + body)
    return page


def test_a_poll_that_its_caller_has_left_does_not_go_on_waiting(isolated_database, rust_server):
    """A poll hands out what it finds to its caller and to nobody else: with no caller it must not hold the outpost's place (a
    second poll would be refused) nor take a job. It waits for others, so it goes with its connection like a read."""
    owner, _ = account()
    made = owner.post("/api/infrastructure/outposts", json={"name": "Werk Nord"}).json()
    path = f"/api/infrastructure-outposts/{made['id']}/next"
    headers = {"Authorization": "Bearer " + made["token"]}
    hello = b'{"public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOv6dq1F0Cd0rVb2b8Gm9fQe1u2Z9mBDpWdQe3xJx3sZ lumen-outpost", "version": "0.1.0"}'

    def polling():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM infrastructure_outposts WHERE id=%s AND seen IS NOT NULL", (made["id"],)).fetchone()["n"] > 0

    first = poll(rust_server, path, headers, hello)
    assert until(polling), "the poll never began"
    first.close()
    time.sleep(1)
    # Taken in by the server (it waits for a job) and not refused as a second poll of the same outpost.
    try:
        answer = httpx.post(f"{rust_server.base_url}{path}", headers={**headers, "Content-Type": "application/json"}, content=hello, timeout=3)
    except httpx.ReadTimeout:
        return
    raise AssertionError(f"the second poll was answered at once: {answer.status_code} {answer.text}")


def asking(rust_server, device, programs=BRAVE):
    """The paired desktop's long poll over a raw socket (it says which programs it offers, and waits for a request)."""
    body = json.dumps({"programs": programs}).encode()
    return poll(rust_server, "/bridge/programs/poll", {"Authorization": "Bearer " + device["token"]}, body)


def call_through(rust_server, task, saved, arguments=None):
    """A run's tool call to a program on her computer (`/api/internal/remote-mcp/`), sent over a raw socket."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "click", "arguments": arguments or {}}}).encode()
    headers = {"Authorization": "Bearer " + ticket(task, saved, "remote-mcp"), "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    return poll(rust_server, "/api/internal/remote-mcp/" + saved["id"], headers, body)


def test_a_command_for_her_computer_that_its_run_gave_up_is_not_handed_out(isolated_database, rust_server):
    """A request for her computer waits in the mailbox until the desktop takes it. When the run that put it there has gone
    (its connection closed while the request stands), nothing takes it later: the desktop that asks next is told nothing."""
    owner, user, device = computer()
    first = asking(rust_server, device)
    assert until(lambda: any(row["device"] == device["id"] for row in offered(rust_server, owner))), "the desktop never appeared"
    first.close()
    saved = connect(rust_server, owner, device)
    task = running(owner, user)
    call = call_through(rust_server, task, saved)
    assert until(lambda: service_receipts(task)), "the call never began"
    time.sleep(.5)
    call.close()
    time.sleep(1)
    next_question = asking(rust_server, device)
    next_question.settimeout(3)
    try:
        handed = next_question.recv(65536)
    except TimeoutError:
        return
    finally:
        next_question.close()
    raise AssertionError("a command its run had given up was handed to her computer: " + handed.decode(errors="replace"))


def test_a_question_of_the_desktop_that_its_connection_has_left_takes_no_request(isolated_database, rust_server):
    """The long poll of the desktop hands out each request once, to its caller alone: one that has gone must not take it."""
    owner, user, device = computer()
    first = asking(rust_server, device)
    assert until(lambda: any(row["device"] == device["id"] for row in offered(rust_server, owner))), "the desktop never appeared"
    first.close()
    saved = connect(rust_server, owner, device)
    task = running(owner, user)
    abandoned = asking(rust_server, device)
    time.sleep(.5)
    abandoned.close()
    time.sleep(1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(lambda: httpx.post(f"{rust_server.base_url}/api/internal/remote-mcp/{saved['id']}", timeout=20,
                                                 headers={"Authorization": "Bearer " + ticket(task, saved, "remote-mcp"), "Content-Type": "application/json"},
                                                 json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "click", "arguments": {}}}))
        question = asking(rust_server, device)
        question.settimeout(8)
        handed = b""
        while b"\r\n\r\n" not in handed or not handed.rstrip().endswith(b"}"):
            handed += question.recv(65536)
        question.close()
        request = json.loads(handed.split(b"\r\n\r\n", 1)[1].decode())["request"]
        assert request, handed
        answered = httpx.post(f"{rust_server.base_url}/bridge/programs/reply", headers={"Authorization": "Bearer " + device["token"]}, timeout=10,
                              json={"id": request["id"], "message": {"jsonrpc": "2.0", "id": request["message"]["id"], "result": {"content": []}}})
        assert answered.status_code == 200, answered.text
        assert waiting.result(timeout=15).status_code == 200


def completed(tmp_path, method, ending):
    """The `request.completed` lines of the server's log for one way (method and the end of its route)."""
    lines = (tmp_path / "rust.log").read_text().splitlines()
    found = [json.loads(line) for line in lines if '"request.completed"' in line]
    return [line for line in found if line["method"] == method and line["route"].endswith(ending)]


def test_a_write_that_ends_after_its_page_has_gone_is_in_the_log_once(isolated_database, rust_server, tmp_path):
    """The line is written where the work ends, not where the page waits: the page of this write is gone while the database is
    at work, and the line comes when the write is made, with its status and the time the work took."""
    owner, _ = account()
    note = owner.post("/api/documents", json=dict(title="Gone", body="Back", collection="Journal")).json()
    assert owner.delete(f"/api/documents/{note['id']}", params=dict(revision=1)).status_code == 200
    slow_write("documents", "OLD.deleted AND NOT NEW.deleted")
    leaves_when(rust_server, owner, f"/api/notes/{note['id']}/restore", asleep, json.dumps(dict(revision=2)).encode())
    assert until(lambda: column("documents", "deleted", note["id"]) is False), "her click was lost"
    assert until(lambda: completed(tmp_path, "POST", "/restore")), "the write ended and the log does not say so"
    time.sleep(1)
    (line,) = completed(tmp_path, "POST", "/restore")
    assert line["status"] == 200 and len(line["request_id"]) == 32, line
    assert line["duration_ms"] > 2500, f"the line does not tell how long the work took: {line}"


def test_a_request_whose_page_stays_is_in_the_log_once_a_write_and_a_read(isolated_database, rust_server, tmp_path):
    owner, _ = account()
    note = owner.post("/api/documents", json=dict(title="Gone", body="Back", collection="Journal")).json()
    assert owner.delete(f"/api/documents/{note['id']}", params=dict(revision=1)).status_code == 200
    write = rust_server.post(f"/api/notes/{note['id']}/restore", json=dict(revision=2), headers=auth(owner))
    read = rust_server.get("/api/me", headers=auth(owner))
    assert write.status_code == read.status_code == 200
    time.sleep(1)
    lines = [json.loads(line) for line in (tmp_path / "rust.log").read_text().splitlines() if '"request.completed"' in line]
    for answer, method in ((write, "POST"), (read, "GET")):
        mine = [line for line in lines if line["request_id"] == answer.headers["x-request-id"]]
        assert [(line["method"], line["status"]) for line in mine] == [(method, 200)], mine

"""A paired computer answers one waiting, authorized read; all fixture names are synthetic."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from database import connection
from fastapi import HTTPException
from native_worker import running_task, tool
from test_auth import account
from test_maintenance_approval import target
from test_rust_api import rust_server as rust_server


def inventory(api, bearer, **fields):
    api.post("/bridge/inventory", headers=bearer, json={
        "connector":"test", "os":"test", "lumen":"test", "architecture":"test",
        "supported":[], **fields,
    }).raise_for_status()


def test_watched_folder_roundtrip_and_revocation(rust_server):
    api=rust_server
    ui,person=account()
    pc,bearer=target(ui)
    other,_=account()
    other_pc,other_bearer=target(other)
    api.get("/bridge/me",headers=bearer).raise_for_status()
    task=running_task(person)
    def ask(**params):
        return tool(task,"lumen_desktop_list_folder",{"id":pc["id"],**params})
    assert ask()["state"]=="unsupported"
    inventory(api,bearer,folder_listing=True)
    key=uuid4().hex
    for params in ({"grant":"invalid"},{"grant":key,"relative":".."},{"id":other_pc["id"]}):
        with pytest.raises(HTTPException):
            ask(**params)
    with pytest.raises(HTTPException):
        tool(running_task(person,watched=False),"lumen_desktop_list_folder",{"id":pc["id"]})
    cases=[({}, {"folders":{key:"Unterlagen"}}),
           ({"grant":key,"relative":"2025"}, {"entries":[{"name":"fixture-only","type":"file"}],"truncated":False}),
           ({},{"folders":{}})]
    for args,answer in cases:
        # Also exercise the normal long poll when the task is queued after it starts.
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending=pool.submit(api.get,"/bridge/actions?wait=1",headers=bearer)
            started=time.monotonic()
            reading=pool.submit(ask,**args)
            action,=pending.result(timeout=15).raise_for_status().json()
            route="/bridge/actions/"+action["id"]
            try:
                assert api.get(route,headers=other_bearer).status_code in (403,404)
                preview=api.get(route,headers=bearer).raise_for_status().json()
                assert preview["run_request"]["grant"]==args.get("grant")
                api.post(route,headers=bearer,json={"state":"claimed","revision":1}).raise_for_status()
                bad={"folders":{"x":"/a/b"}} if "folders" in answer else {"entries":[{"type":"file","name":"/a/b"}],"truncated":False}
                assert api.post(route,headers=bearer,json={"state":"completed","revision":2,"result":bad}).status_code==422
                completed={"state":"completed","revision":2,"result":answer}
                api.post(route,headers=bearer,json=completed).raise_for_status()
                assert reading.result(timeout=12)==answer
                assert api.post(route,headers=bearer,json=completed).status_code in (403,404)
            finally:
                with connection() as db:
                    db.execute("DELETE FROM desktop_actions WHERE id=%s AND app='computer'",(action["id"],))
            print(f"live directory roundtrip {time.monotonic()-started:.3f}s")
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM desktop_actions WHERE device_id=%s AND app='computer'",(pc["id"],)).fetchone()["n"]==0
        receipts=db.execute("SELECT result FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_desktop_list_folder' AND state='completed'",(task["id"],)).fetchall()
        assert receipts and all(row["result"].get("state")=="read_again" for row in receipts)
        inv=db.execute("SELECT inventory FROM devices WHERE id=%s",(pc["id"],)).fetchone()["inventory"]
        assert inv["folder_listing"] and "Unterlagen" not in str(inv)


@pytest.mark.parametrize("ended", ["expired", "worker_gone", "unwatched"])
def test_late_device_answer_is_refused(rust_server, ended):
    api=rust_server
    browser,person=account()
    pc,bearer=target(browser)
    api.get("/bridge/me",headers=bearer).raise_for_status()
    inventory(api,bearer,folder_listing=True)
    task=running_task(person)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading=pool.submit(tool,task,"lumen_desktop_list_folder",{"id":pc["id"]})
        result=api.get("/bridge/actions?wait=1",headers=bearer).raise_for_status().json()
        action,=result
        route="/bridge/actions/"+action["id"]
        try:
            api.post(route,headers=bearer,json={"state":"claimed","revision":1}).raise_for_status()
            with connection() as db:
                if ended=="expired":
                    db.execute("UPDATE desktop_actions SET expires=now()-interval '1 second' WHERE id=%s",(action["id"],))
                elif ended=="worker_gone":
                    db.execute("UPDATE desktop_actions SET run_backend_start='2000-01-01' WHERE id=%s",(action["id"],))
                else:
                    db.execute("UPDATE tasks SET watched=false WHERE id=%s",(task["id"],))
            response=api.post(route,headers=bearer,json={"state":"completed","revision":2,"result":{"folders":{uuid4().hex:"retired"}}})
            assert response.status_code in (403,404,410),response.text
            try:
                value=reading.result(timeout=10)
                assert value=={"state":"unavailable"}
            except HTTPException:
                assert ended=="unwatched"
        finally:
            with connection() as db:
                db.execute("DELETE FROM desktop_actions WHERE id=%s AND app='computer'",(action["id"],))


# What a computer reads of a file is the answer of this one call: it reaches the model, and no stored record keeps it.
SECRET = "SYNTHETIC-FILE-CONTENT-730458"


def serve(api, bearer, answer, expect=200):
    """The computer takes the one waiting request and answers it. Returns the request it was sent."""
    action, = api.get("/bridge/actions?wait=1", headers=bearer).raise_for_status().json()
    route = "/bridge/actions/" + action["id"]
    request = api.get(route, headers=bearer).raise_for_status().json()["run_request"]
    api.post(route, headers=bearer, json={"state": "claimed", "revision": 1}).raise_for_status()
    done = api.post(route, headers=bearer, json={"state": "completed", "revision": 2, "result": answer})
    assert done.status_code == expect, done.text
    return request


def read(api, task, pc, bearer, answer, **params):
    """One read of a file: the call, the request the computer got, and what the run was told."""
    args = {"id": pc["id"], "grant": uuid4().hex, "relative": "unterlagen/zahl.txt", "offset": 0, **params}
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(tool, task, "lumen_desktop_list_folder", args)
        request = serve(api, bearer, answer)
        return args, request, reading.result(timeout=12)


def test_a_watched_run_reads_a_file_below_a_grant_and_the_content_stays_nowhere(rust_server):
    api = rust_server
    ui, person = account()
    pc, bearer = target(ui)
    api.get("/bridge/me", headers=bearer).raise_for_status()
    inventory(api, bearer, folder_listing=True)
    task = running_task(person)
    # The whole file, in one section; then a middle section with the offset of the next one.
    whole = {"text": SECRET + "\n", "next_offset": None, "incomplete": False}
    args, request, told = read(api, task, pc, bearer, whole)
    assert request == {"operation": "read", "grant": args["grant"], "relative": "unterlagen/zahl.txt", "offset": 0, "limit": 15500}
    assert told == whole
    middle = {"text": "äö😀\n", "next_offset": 12 + 4, "incomplete": True}
    args, request, told = read(api, task, pc, bearer, middle, offset=12)
    assert request["offset"] == 12 and told == middle
    # The largest answer the call allows (15,500 bytes as compact JSON) goes through whole.
    fills = {"text": "a" * 15451, "next_offset": None, "incomplete": False}
    assert len(json.dumps(fills, separators=(",", ":"))) == 15500
    assert read(api, task, pc, bearer, fills)[2] == fills
    # Every reason a file stays unread reaches the run as it is.
    for reason in ("too_large", "not_text", "unsupported", "password", "reader_missing", "unreadable", "timeout"):
        assert read(api, task, pc, bearer, {"unread": reason})[2] == {"unread": reason}
    # A computer that cannot or may not read says so with `failed`: the run is told it is unavailable, not left waiting.
    with ThreadPoolExecutor(max_workers=1) as pool:
        asking = pool.submit(tool, task, "lumen_desktop_list_folder", {"id": pc["id"], "grant": uuid4().hex, "relative": "a.txt", "offset": 0})
        action, = api.get("/bridge/actions?wait=1", headers=bearer).raise_for_status().json()
        route = "/bridge/actions/" + action["id"]
        api.post(route, headers=bearer, json={"state": "claimed", "revision": 1}).raise_for_status()
        api.post(route, headers=bearer, json={"state": "failed", "revision": 2}).raise_for_status()
        assert asking.result(timeout=12) == {"state": "unavailable"}
    # The names of a folder still come as before, with the same call and no offset.
    with ThreadPoolExecutor(max_workers=1) as pool:
        listing = {"entries": [{"name": "zahl.txt", "type": "file"}], "truncated": False}
        asking = pool.submit(tool, task, "lumen_desktop_list_folder", {"id": pc["id"], "grant": uuid4().hex, "relative": "unterlagen"})
        assert "offset" not in serve(api, bearer, listing)
        assert asking.result(timeout=12) == listing
    # A U+0000 in a text (a receipt cannot hold it) is told as U+FFFD, and the call lives.
    assert read(api, task, pc, bearer, {"text": "a\u0000b", "next_offset": None, "incomplete": False})[2]["text"] == "a�b"
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM desktop_actions WHERE device_id=%s AND app='computer'", (pc["id"],)).fetchone()["n"] == 0
        receipts = db.execute("SELECT arguments, result FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_desktop_list_folder'", (task["id"],)).fetchall()
        assert len(receipts) == 13 and all(row["result"]["state"] == "read_again" for row in receipts)
        # Not what the run read, in any stored row of this account's tasks and receipts.
        for table in ("assistant_tool_calls", "tasks", "desktop_actions"):
            assert db.execute(f"SELECT count(*) n FROM {table} t WHERE t::text LIKE %s", ("%" + SECRET + "%",)).fetchone()["n"] == 0


@pytest.mark.parametrize("answer", [
    {"text": "x", "next_offset": None},
    {"text": "x", "next_offset": None, "incomplete": False, "extra": 1},
    {"text": 1, "next_offset": None, "incomplete": False},
    {"text": "x", "next_offset": -1, "incomplete": False},
    {"text": "x", "next_offset": "1", "incomplete": False},
    {"text": "x", "next_offset": None, "incomplete": "no"},
    {"text": "xy", "next_offset": 5, "incomplete": False},
    {"text": "", "next_offset": 1, "incomplete": False},
    {"unread": "invented"},
    {"unread": "timeout", "text": "x"},
    {"unread": 3},
    {"entries": [], "truncated": False},
    {"text": "ä" * 8000, "next_offset": None, "incomplete": False},
    {"text": "\n" * 8000, "next_offset": None, "incomplete": False},
    {"text": "a" * 15460, "next_offset": None, "incomplete": False},
], ids=["no-incomplete", "extra-key", "text-not-text", "negative-offset", "text-offset", "incomplete-not-bool", "offset-not-after-text",
        "empty-with-next", "unknown-reason", "reason-and-text", "reason-not-text", "listing-form", "over-the-limit-in-bytes", "over-the-limit-escaped", "over-15500"])
def test_a_read_answer_of_the_wrong_form_is_refused_and_the_call_goes_on(rust_server, answer):
    api = rust_server
    ui, person = account()
    pc, bearer = target(ui)
    api.get("/bridge/me", headers=bearer).raise_for_status()
    inventory(api, bearer, folder_listing=True)
    task = running_task(person)
    good = {"text": "ok", "next_offset": None, "incomplete": False}
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(tool, task, "lumen_desktop_list_folder",
                              {"id": pc["id"], "grant": uuid4().hex, "relative": "a.txt", "offset": 0})
        action, = api.get("/bridge/actions?wait=1", headers=bearer).raise_for_status().json()
        route = "/bridge/actions/" + action["id"]
        api.post(route, headers=bearer, json={"state": "claimed", "revision": 1}).raise_for_status()
        assert api.post(route, headers=bearer, json={"state": "completed", "revision": 2, "result": answer}).status_code == 422
        api.post(route, headers=bearer, json={"state": "completed", "revision": 2, "result": good}).raise_for_status()
        assert reading.result(timeout=12) == good


def test_a_listing_takes_no_read_answer(rust_server):
    api = rust_server
    ui, person = account()
    pc, bearer = target(ui)
    api.get("/bridge/me", headers=bearer).raise_for_status()
    inventory(api, bearer, folder_listing=True)
    task = running_task(person)
    with ThreadPoolExecutor(max_workers=1) as pool:
        asking = pool.submit(tool, task, "lumen_desktop_list_folder", {"id": pc["id"], "grant": uuid4().hex, "relative": "a"})
        action, = api.get("/bridge/actions?wait=1", headers=bearer).raise_for_status().json()
        route = "/bridge/actions/" + action["id"]
        api.post(route, headers=bearer, json={"state": "claimed", "revision": 1}).raise_for_status()
        for form in ({"text": "x", "next_offset": None, "incomplete": False}, {"unread": "timeout"}):
            assert api.post(route, headers=bearer, json={"state": "completed", "revision": 2, "result": form}).status_code == 422
        listing = {"entries": [], "truncated": False}
        api.post(route, headers=bearer, json={"state": "completed", "revision": 2, "result": listing}).raise_for_status()
        assert asking.result(timeout=12) == listing


def test_a_read_needs_a_file_below_a_grant_and_the_rights_of_the_name_list(rust_server):
    from test_account_assistant_context import legacy_content
    from test_rust_subtask import part_of
    from test_tool_rights import refused

    api = rust_server
    ui, person = account()
    _, reader = account()
    shared, _ = legacy_content(person, reader)
    other, _ = account()
    other_pc, other_bearer = target(other)
    pc, bearer = target(ui)
    api.get("/bridge/me", headers=bearer).raise_for_status()
    inventory(api, bearer, folder_listing=True)
    private = running_task(person)
    key = uuid4().hex
    read_args = {"id": pc["id"], "grant": key, "relative": "a.txt", "offset": 0}
    # Not a read: no grant, no file, a malformed or foreign target, an offset that is no whole number.
    for params in ({"id": pc["id"], "offset": 0}, {"id": pc["id"], "grant": key, "offset": 0}, {"id": pc["id"], "grant": key, "relative": "", "offset": 0},
                   {**read_args, "offset": -1}, {**read_args, "offset": 1.5}, {**read_args, "offset": "0"}, {**read_args, "relative": "../a.txt"},
                   {**read_args, "relative": "/a.txt"}, {**read_args, "grant": "invalid"}, {**read_args, "id": other_pc["id"]}):
        with pytest.raises(HTTPException):
            tool(private, "lumen_desktop_list_folder", params)
    # The rights are those of the name list: only a run the person watches in her own conversation.
    for task in (part_of(person, private), running_task(person, watched=False),
                 running_task(person, data_owner=shared), running_task(person, data_owner=shared, initiator_id=reader["id"])):
        rejection = refused(task, "lumen_desktop_list_folder", read_args)
        assert rejection and (rejection[0] == 403 or rejection == (503, "Die Werkzeugverbindung ist beendet.")), rejection
    # A program with the computer's own token has no run: nothing is queued and nothing is read.
    device = {**bearer, "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
    asked = api.post("/mcp/", headers=device, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "lumen_server_read", "arguments": {"name": "lumen_desktop_list_folder", "arguments": read_args}}})
    assert asked.status_code in (200, 403, 404), asked.text
    for headers in (bearer, other_bearer):
        assert api.get("/bridge/actions", headers=headers).raise_for_status().json() == []
    # A computer without the capability is told so, as for the names.
    with connection() as db:
        db.execute("UPDATE devices SET inventory=inventory-'folder_listing' WHERE id=%s", (pc["id"],))
    assert tool(private, "lumen_desktop_list_folder", read_args)["state"] == "unsupported"


@pytest.mark.parametrize("args", [{}, {"grant": uuid4().hex, "relative": "a.txt", "offset": 0}], ids=["names", "read"])
def test_a_computer_that_is_online_and_silent_does_not_end_the_run(rust_server, args):
    """A request the run waits for ends before the tool call does (180 s, rust/src/tool_host.rs), so a computer that is
    online and never answers leaves the run an answer instead of ending it."""
    api = rust_server
    ui, person = account()
    pc, bearer = target(ui)
    api.get("/bridge/me", headers=bearer).raise_for_status()
    inventory(api, bearer, folder_listing=True)
    task = running_task(person)
    with ThreadPoolExecutor(max_workers=1) as pool:
        asking = pool.submit(tool, task, "lumen_desktop_list_folder", {"id": pc["id"], **args})
        action, = api.get("/bridge/actions?wait=1", headers=bearer).raise_for_status().json()
        with connection() as db:
            open_for = db.execute("SELECT extract(epoch FROM expires-created)::float AS seconds FROM desktop_actions WHERE id=%s",
                                  (action["id"],)).fetchone()["seconds"]
            # What is left of its time when the computer never answers: none.
            db.execute("UPDATE desktop_actions SET expires=now()+interval '1 second' WHERE id=%s", (action["id"],))
        assert 0 < open_for and open_for + 30 < 180, open_for  # the 30 s a call may wait for its place
        started = time.monotonic()
        assert asking.result(timeout=12) == {"state": "unavailable"}
        assert time.monotonic() - started < 10
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "running"
        assert db.execute("SELECT count(*) n FROM desktop_actions WHERE device_id=%s AND app='computer'", (pc["id"],)).fetchone()["n"] == 0
    # The run goes on: the same call is answered when the computer answers.
    listing = {"folders": {}}
    with ThreadPoolExecutor(max_workers=1) as pool:
        again = pool.submit(tool, task, "lumen_desktop_list_folder", {"id": pc["id"]})
        serve(api, bearer, listing)
        assert again.result(timeout=12) == listing

"""A personal desktop command goes through the normal tool, approval and paired device routes."""
from concurrent.futures import ThreadPoolExecutor
from time import sleep
from uuid import uuid4

import pytest
from database import connection
from fastapi import HTTPException
from native_worker import running_task, tool
from test_auth import account
from test_computer_folder_grants import inventory
from test_maintenance_approval import propose, target, waiting, url
from test_rust_api import auth, rust_server as rust_server


def answer_preview(api, bearer, command):
    request, = api.get("/bridge/actions?wait=1", headers=bearer).raise_for_status().json()
    action = "/bridge/actions/" + request["id"]
    request = api.get(action, headers=bearer).raise_for_status().json()
    assert request["run_request"]["selection"]["action"]["command"] == command
    api.post(action, headers=bearer, json={"state":"claimed","revision":1}).raise_for_status()
    snapshot = {"directory": "/synthetic/confirmed", "fingerprint": "c"*64, "files":[]}
    api.post(action, headers=bearer, json={"state":"completed","revision":2,"result":snapshot}).raise_for_status()
    return snapshot


def resumed(task):
    """The worker takes the run up again after the person's answer."""
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes' WHERE id=%s RETURNING *",
                          (task["id"],)).fetchone()


def read(task, request):
    """Everything a run is told about this request, whether the call ran or was refused."""
    try:
        return str(tool(task, "lumen_desktop_result", {"id": request}))
    except HTTPException as error:
        return str(error.detail)


def answered(api, browser, user, pc, bearer, output, command="cat zahl.txt"):
    """One command of a conversation, allowed by its person and answered by her computer."""
    task = running_task(user)
    proposed = preview(api, browser, task, pc, bearer, command)
    card, = api.get(f"/api/tasks/{task['id']}/tool-approvals?view=effects", headers=auth(browser)).raise_for_status().json()["pending"]
    api.post(url(task, proposed), headers=auth(browser),
             json={"allow": True, "fingerprint": card["fingerprint"]}).raise_for_status()
    action, = api.get("/bridge/actions", headers=bearer).raise_for_status().json()
    route = "/bridge/actions/" + action["id"]
    api.post(route, headers=bearer, json={"state": "claimed", "revision": 1}).raise_for_status()
    api.post(route, headers=bearer, json={"state": "completed", "revision": 2, "result": output}).raise_for_status()
    return resumed(task), card["id"]


def preview(api, browser, task, pc, bearer, command):
    api.get("/bridge/me", headers=bearer).raise_for_status()
    inventory(api, bearer, folder_listing=True, computer_effects=True)
    args = {"id": pc["id"], "grant": uuid4().hex, "command": command}
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(tool, task, "lumen_desktop_command", args)
        snapshot = answer_preview(api, bearer, command)
        proposed = attempt.result(timeout=12)
    assert proposed["state"] == "waiting_approval" and snapshot["directory"] not in str(proposed)
    waiting(task)
    return proposed


def test_effect_requires_fresh_personal_confirmation_and_its_output_stays_with_the_person_and_her_run(rust_server):
    api = rust_server
    browser, user = account()
    other, reader = account()
    pc, bearer = target(browser)
    task = running_task(user)
    result = preview(api, browser, task, pc, bearer, "wc -l")
    path = f"/api/tasks/{task['id']}/tool-approvals"
    private = path + "?view=effects"
    assert api.get(path, headers=auth(browser)).raise_for_status().json() == []
    card, = api.get(private, headers=auth(browser)).raise_for_status().json()["pending"]
    assert card["id"] == result["request_id"] and card["snapshot"]["directory"] == "/synthetic/confirmed"
    assert card["selection"]["action"]["command"] == "wc -l"
    assert api.get(f"/bridge/tasks/{task['id']}/approvals?view=effects", headers=bearer).status_code in (401,403)
    assert api.get(private, headers=auth(other)).status_code in (403,404)
    # A program that holds the device token alone cannot say yes, even with the right fingerprint.
    assert api.post(url(task,result,"/bridge"), headers=bearer,
                    json={"allow": True, "fingerprint": card["fingerprint"]}).status_code in (401,403)
    for decision in ({"allow": True}, {"allow": True, "fingerprint": "f"*64}):
        assert api.post(url(task,result), headers=auth(browser), json=decision).status_code == 409
    yes = {"allow":True, "fingerprint":card["fingerprint"]}
    response = api.post(url(task,result), headers=auth(browser), json=yes)
    assert response.status_code == 200 and response.json()["state"] == "queued", response.text
    assert api.post(url(task,result), headers=auth(browser), json=yes).status_code == 409
    action, = api.get("/bridge/actions", headers=bearer).raise_for_status().json()
    route = "/bridge/actions/" + action["id"]
    api.post(route, headers=bearer, json={"state":"claimed","revision":1}).raise_for_status()
    assert api.get(route, headers=bearer).raise_for_status().json()["effect"]["approval"] == card["id"]
    history, = api.get(private, headers=auth(browser)).raise_for_status().json()["history"]
    assert history["state"] == "claimed" and history["device_name"] and history["time"]
    output = {"state":"completed","stdout":"SYNTHETIC-PERSON-OUT\0","stderr":"SYNTHETIC-PERSON-ERR","truncated":True}
    done = api.post(route, headers=bearer, json={"state":"completed","revision":2,"result":output})
    assert done.status_code == 200 and "SYNTHETIC-PERSON" not in done.text, done.text
    replay = api.post(route, headers=bearer, json={"state":"completed","revision":2,"result":output})
    assert replay.raise_for_status().json()["replayed"] and "SYNTHETIC-PERSON" not in replay.text
    conflicting = dict(output, stdout="DIFFERENT-PRIVATE-REPLY")
    assert api.post(route, headers=bearer, json={"state":"completed","revision":2,"result":conflicting}).status_code == 409
    view = api.get(private, headers=auth(browser)).raise_for_status().json()
    assert view["pending"] == [] and view["history"][0]["state"] == "completed"
    assert view["outputs"] == [{"id":card["id"],"result":output}]
    assert api.get(private, headers=auth(other)).status_code in (403,404)
    with connection() as db:
        assert db.execute("SELECT result FROM desktop_actions WHERE id=%s",(action["id"],)).fetchone()["result"] is None
        receipt = db.execute("SELECT result FROM assistant_tool_calls WHERE id=%s",(card["id"],)).fetchone()
        assert "SYNTHETIC-PERSON" not in str(receipt)
    # The run of the person who allowed it gets what the command wrote. A stored receipt holds no U+0000.
    told = {"device_id": pc["id"], "state": "completed", "stdout": "SYNTHETIC-PERSON-OUT\ufffd",
            "stderr": "SYNTHETIC-PERSON-ERR", "truncated": True}
    assert tool(resumed(task), "lumen_desktop_result", {"id": card["id"]})["actions"] == [told]
    # Nobody else: not her other conversations, not another account, not a program that holds the device token.
    for stranger in (running_task(user), running_task(reader)):
        assert "SYNTHETIC-PERSON" not in read(stranger, card["id"])
    device = {**bearer, "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
    asked = api.post("/mcp/", headers=device, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "lumen_server_read", "arguments": {"name": "lumen_desktop_result", "arguments": {"id": card["id"]}}}})
    assert asked.status_code in (200, 403, 404) and "SYNTHETIC-PERSON" not in asked.text, asked.text
    # An existing result cannot become public when its conversation becomes readable to a project member.
    from test_account_assistant_context import legacy_content
    shared, _ = legacy_content(user, reader)
    with connection() as db:
        db.execute("UPDATE tasks SET data_owner=%s WHERE id=%s", (shared, task["id"]))
    ordinary = api.get(f"/api/tasks/{task['id']}", headers=auth(other)).raise_for_status()
    assert ordinary.json()["can_write"] is False and "SYNTHETIC-PERSON" not in ordinary.text
    visible = api.get(private, headers=auth(other))
    if visible.status_code == 200:
        assert visible.json() == {"pending": [], "history": [], "outputs": []}
    else:
        assert visible.status_code in (403,404)
    assert "SYNTHETIC-PERSON" not in read(resumed(task), card["id"])
    with connection() as db:
        db.execute("DELETE FROM tasks WHERE id=%s",(task["id"],))
        assert db.execute("SELECT * FROM desktop_effects WHERE call_id=%s",(card["id"],)).fetchone() is None


@pytest.mark.parametrize("change", [
    "UPDATE devices SET revoked=true WHERE id=%(pc)s",
    "UPDATE devices SET inventory=inventory-'computer_effects' WHERE id=%(pc)s",
    "UPDATE desktop_effects SET decided_by=%(other)s WHERE call_id=%(call)s",
    "UPDATE tasks SET watched=false WHERE id=%(task)s",
], ids=["computer-revoked", "computer-without-commands", "someone-elses-yes", "nobody-watches"])
def test_the_run_reads_the_output_only_while_the_rights_of_the_yes_hold(rust_server, change):
    api = rust_server
    browser, user = account()
    _, other = account()
    pc, bearer = target(browser)
    task, request = answered(api, browser, user, pc, bearer,
                             {"state": "failed", "stdout": "SYNTHETIC-OUT", "stderr": "SYNTHETIC-ERR", "truncated": False})
    assert "SYNTHETIC-OUT" in read(task, request) and "SYNTHETIC-ERR" in read(task, request)
    with connection() as db:
        db.execute(change, {"pc": pc["id"], "other": other["id"], "call": request, "task": task["id"]})
    told = tool(task, "lumen_desktop_result", {"id": request})
    assert told["actions"] == [{"device_id": pc["id"], "state": "failed"}], told


def test_a_long_output_reaches_the_run_as_cut_with_the_way_to_read_on(rust_server):
    api = rust_server
    browser, user = account()
    pc, bearer = target(browser)
    lines = "Zeile\n" * 2600
    task, request = answered(api, browser, user, pc, bearer,
                             {"state": "completed", "stdout": lines, "stderr": "", "truncated": True})
    told = tool(task, "lumen_desktop_result", {"id": request})
    assert told["truncated"] is True and "Zeile" in told["text"] and told["call"], str(told)[:400]
    rest, offset = told["text"], told["offset"]
    while offset is not None:
        part = tool(task, "lumen_conversation_read", {"view": "call", "id": told["call"], "offset": offset})
        rest, offset = rest + part["text"], part["next_offset"]
    # The whole result is kept, and its end says that the computer already cut the output.
    assert rest.count("Zeile") == 2600 and '"truncated":true}]' in rest, rest[-300:]


@pytest.mark.parametrize("end", ["answered", "never-taken", "lost", "given-up"])
def test_the_run_waits_while_the_computer_is_at_work_on_its_command(rust_server, end):
    """The person's yes starts the run again at once. Its status call then waits for the computer, whose request
    queue alone ends that wait: the answer, giving up, or the time the action already has."""
    api = rust_server
    browser, user = account()
    pc, bearer = target(browser)
    task = running_task(user)
    proposed = preview(api, browser, task, pc, bearer, "sleep 20")
    private = f"/api/tasks/{task['id']}/tool-approvals?view=effects"

    def person():
        row, = api.get(private, headers=auth(browser)).raise_for_status().json()["history"]
        return row["state"]

    card, = api.get(private, headers=auth(browser)).raise_for_status().json()["pending"]
    api.post(url(task, proposed), headers=auth(browser),
             json={"allow": True, "fingerprint": card["fingerprint"]}).raise_for_status()
    assert person() == "pending"
    run = resumed(task)

    def waits(call):
        sleep(1.5)
        assert not call.done(), call.result()

    def lose():
        with connection() as db:
            db.execute("UPDATE desktop_actions SET expires=now()-interval '1 second' WHERE effect_call=%s",
                       (proposed["request_id"],))

    with ThreadPoolExecutor(max_workers=1) as pool:
        asked = pool.submit(tool, run, "lumen_desktop_result", {"id": proposed["request_id"]})
        waits(asked)
        if end != "never-taken":
            action, = api.get("/bridge/actions", headers=bearer).raise_for_status().json()
            route = "/bridge/actions/" + action["id"]
            api.post(route, headers=bearer, json={"state": "claimed", "revision": 1}).raise_for_status()
            assert person() == "claimed"
            waits(asked)
        if end == "answered":
            api.post(route, headers=bearer, json={"state": "completed", "revision": 2, "result": {
                "state": "completed", "stdout": "SYNTHETIC-LATE", "stderr": "", "truncated": False}}).raise_for_status()
        elif end == "given-up":
            api.post(route, headers=bearer, json={"state": "failed", "revision": 2}).raise_for_status()
        else:
            lose()
        model, = asked.result(timeout=10)["actions"]
    # The model is told the same as the person.
    assert model["state"] == person() == {"answered": "completed", "never-taken": "expired",
                                          "lost": "unknown", "given-up": "unknown"}[end], model
    assert model.get("stdout") == ("SYNTHETIC-LATE" if end == "answered" else None)


def test_a_stopped_run_stops_waiting_for_its_computer(rust_server):
    api = rust_server
    browser, user = account()
    pc, bearer = target(browser)
    task = running_task(user)
    proposed = preview(api, browser, task, pc, bearer, "sleep 20")
    card, = api.get(f"/api/tasks/{task['id']}/tool-approvals?view=effects", headers=auth(browser)).raise_for_status().json()["pending"]
    api.post(url(task, proposed), headers=auth(browser),
             json={"allow": True, "fingerprint": card["fingerprint"]}).raise_for_status()
    with ThreadPoolExecutor(max_workers=1) as pool:
        asked = pool.submit(read, resumed(task), proposed["request_id"])
        sleep(1.5)
        assert not asked.done()
        api.post(f"/api/tasks/{task['id']}/cancel", headers=auth(browser), json={}).raise_for_status()
        # Long before the 90 seconds of the action are over.
        assert "'actions'" not in asked.result(timeout=10)


def test_a_phone_reads_a_waiting_command_from_the_run_it_taps_and_decides_it(rust_server):
    from test_mobile_scopes import paired_mobile

    api = rust_server
    owner, user, mobile, _ = paired_mobile()
    pc, bearer = target(owner)
    task = running_task(user)
    proposed = preview(api, owner, task, pc, bearer, "wc -l")
    rows = mobile.get("/api/tasks?include_dismissed=true&limit=100").raise_for_status().json()
    row = next(row for row in rows if row["id"] == str(task["id"]))
    # The list of a phone names the run and its date; everything else comes from the run itself.
    assert row["created"] and "prompt" not in row and "has_computer_effects" not in row
    run = mobile.get(f"/api/tasks/{task['id']}").raise_for_status().json()
    assert (run["state"], run["has_computer_effects"], run["can_write"]) == ("waiting_approval", True, True)
    card, = mobile.get(f"/api/tasks/{task['id']}/tool-approvals?view=effects").raise_for_status().json()["pending"]
    reply = mobile.post(url(task, proposed), json={"allow": True, "fingerprint": card["fingerprint"]})
    assert reply.status_code == 200 and reply.json()["state"] == "queued", reply.text
    action, = api.get("/bridge/actions", headers=bearer).raise_for_status().json()
    assert action["app"] == "computer_effect"


@pytest.mark.parametrize("kind", ["command", "maintenance"])
def test_one_yes_in_the_browser_and_at_the_target_computer_at_once(rust_server, kind):
    """The target computer locks its own row and then takes the request it answers. A yes in the browser that held
    the request while it waited for that row deadlocked with it: one of the two ended in 503."""
    from time import monotonic
    from test_native_conversations import _receipt_waiter
    from test_rust_task_approvals import KEYS

    api = rust_server
    browser, user = account()
    pc, bearer = target(browser)
    seat = {"Authorization": "Bearer " + KEYS[bearer["Authorization"].split(" ", 1)[1]]}
    task = running_task(user)
    if kind == "command":
        proposed = preview(api, browser, task, pc, bearer, "wc -l")
        view = api.get(f"/api/tasks/{task['id']}/tool-approvals?view=effects", headers=auth(browser))
        card, = view.raise_for_status().json()["pending"]
        answer = {"allow": True, "fingerprint": card["fingerprint"]}
    else:
        api.get("/bridge/me", headers=bearer).raise_for_status()
        proposed = propose(task, pc)
        waiting(task)
        answer = {"allow": True}

    def blocked():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock'").fetchone()["n"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as holder:
            pid = holder.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
            holder.execute("SELECT id FROM assistant_tool_calls WHERE id=%s FOR UPDATE", (proposed["request_id"],))
            here = pool.submit(api.post, url(task, proposed), headers=auth(browser), json=answer)
            assert _receipt_waiter(pid, here), "the browser's yes did not wait for the request"
            there = pool.submit(api.post, url(task, proposed, "/bridge"), headers=seat, json=answer)
            end = monotonic() + 30
            while blocked() < 2 and not there.done() and monotonic() < end:
                sleep(0.02)
            assert blocked() >= 2, "the computer's yes did not wait"
        replies = [here.result(timeout=20), there.result(timeout=20)]
    assert sorted(reply.status_code for reply in replies) == [200, 409], [reply.text for reply in replies]
    with connection() as db:
        stored = db.execute("SELECT decision_state FROM assistant_tool_calls WHERE id=%s", (proposed["request_id"],)).fetchone()
    assert stored["decision_state"] == "queued"


@pytest.mark.parametrize("kind", ["command", "maintenance"])
def test_a_yes_takes_the_desktop_before_the_task_as_the_desktop_itself_does(rust_server, kind):
    """A paired desktop locks its own row for each request and then reads her tasks. A yes that held the task while
    it waited for that desktop deadlocked with it (Staging, 04.12.2026: SQLSTATE 40P01, the person saw a 503)."""
    from test_native_conversations import _receipt_waiter

    api = rust_server
    browser, user = account()
    pc, bearer = target(browser)
    task = running_task(user)
    if kind == "command":
        proposed = preview(api, browser, task, pc, bearer, "wc -l")
        view = api.get(f"/api/tasks/{task['id']}/tool-approvals?view=effects", headers=auth(browser))
        card, = view.raise_for_status().json()["pending"]
        answer = {"allow": True, "fingerprint": card["fingerprint"]}
    else:
        api.get("/bridge/me", headers=bearer).raise_for_status()
        proposed = propose(task, pc)
        waiting(task)
        answer = {"allow": True}
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as desktop:
            pid = desktop.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
            desktop.execute("SELECT id FROM devices WHERE id=%s FOR UPDATE", (pc["id"],))
            yes = pool.submit(api.post, url(task, proposed), headers=auth(browser), json=answer)
            assert _receipt_waiter(pid, yes), "the yes did not wait for the desktop"
            desktop.execute("SET LOCAL lock_timeout='4s'")
            desktop.execute("SELECT id FROM tasks WHERE id=%s FOR SHARE", (task["id"],))
        reply = yes.result(timeout=10)
    assert reply.status_code == 200 and reply.json()["state"] == "queued", reply.text


def test_unwatched_run_cannot_prepare_a_command(rust_server):
    browser, user = account()
    pc, bearer = target(browser)
    inventory(rust_server, bearer, folder_listing=True, computer_effects=True)
    with pytest.raises(HTTPException):
        tool(running_task(user,watched=False), "lumen_desktop_command",
             {"id":pc["id"],"grant":uuid4().hex,"command":"echo synthetic"})
    assert rust_server.get("/bridge/actions",headers=bearer).raise_for_status().json() == []


@pytest.mark.parametrize("command", ["w" * 16_001, "echo \x00", "   "], ids=["too-long", "nul", "blank"])
def test_a_command_the_card_cannot_show_whole_never_reaches_the_computer(rust_server, command):
    browser, user = account()
    pc, bearer = target(browser)
    inventory(rust_server, bearer, folder_listing=True, computer_effects=True)
    with pytest.raises(HTTPException):
        tool(running_task(user), "lumen_desktop_command", {"id": pc["id"], "grant": uuid4().hex, "command": command})
    assert rust_server.get("/bridge/actions", headers=bearer).raise_for_status().json() == []


def test_personal_computer_tools_require_the_watched_private_root(rust_server):
    from test_account_assistant_context import legacy_content
    from test_rust_subtask import part_of
    from test_tool_rights import names, refused

    browser, user = account()
    _, reader = account()
    shared, _ = legacy_content(user, reader)
    pc, bearer = target(browser)
    inventory(rust_server, bearer, folder_listing=True, computer_effects=True)
    private = running_task(user)
    commands = {"lumen_desktop_command": {"command": "wc -l"}}
    assert "lumen_desktop_open_pdf" not in names(private)
    assert set(commands) <= names(private)
    for task in (part_of(user, private), running_task(user, watched=False),
                 running_task(user, data_owner=shared), running_task(user, data_owner=shared, initiator_id=reader["id"])):
        assert set(commands).isdisjoint(names(task))
        for name, args in commands.items():
            rejection = refused(task, name, {"id": pc["id"], "grant": uuid4().hex, **args})
            assert rejection and (rejection[0] == 403 or rejection == (503, "Die Werkzeugverbindung ist beendet.")), (name, rejection)
    assert rust_server.get("/bridge/actions", headers=bearer).raise_for_status().json() == []


@pytest.mark.parametrize("scenario", ["expired", "declined", "offline"])
def test_decision_without_an_available_target_does_not_queue_a_command(rust_server, scenario):
    browser, user = account()
    pc, bearer = target(browser)
    task = running_task(user)
    proposed = preview(rust_server, browser, task, pc, bearer, "wc -l")
    private = f"/api/tasks/{task['id']}/tool-approvals?view=effects"
    card, = rust_server.get(private, headers=auth(browser)).raise_for_status().json()["pending"]
    with connection() as db:
        if scenario == "expired":
            db.execute("UPDATE assistant_tool_calls SET decision_expires=now()-interval '1 second' WHERE id=%s",
                       (card["id"],))
        if scenario == "offline":
            db.execute("UPDATE devices SET last_seen=now()-interval '5 minutes' WHERE id=%s", (pc["id"],))
    decision = {"allow": scenario != "declined", "fingerprint": card["fingerprint"]}
    reply = rust_server.post(url(task, proposed), json=decision, headers=auth(browser))
    if scenario == "expired":
        from native_worker import step
        assert reply.status_code == 409
        step("requests")
        with connection() as db:
            row = db.execute("SELECT decision_state FROM assistant_tool_calls WHERE id=%s", (card["id"],)).fetchone()
            assert row["decision_state"] == "expired"
    else:
        assert reply.raise_for_status().json()["state"] == ("declined" if scenario == "declined" else "unreachable")
    assert rust_server.get(private, headers=auth(browser)).raise_for_status().json()["pending"] == []
    assert rust_server.get("/bridge/actions", headers=bearer).raise_for_status().json() == []


def test_new_wording_requires_the_current_history_and_the_right_computer(rust_server):
    api = rust_server
    browser, user = account()
    pc, bearer = target(browser)
    _, other_device = target(browser)
    task = running_task(user)
    url_view = f"/api/tasks/{task['id']}/tool-approvals?view=effects"

    def view():
        return api.get(url_view, headers=auth(browser)).raise_for_status().json()

    def confirm(proposed, fingerprint):
        return api.post(url(task, proposed), headers=auth(browser),
                        json={"allow": True, "fingerprint": fingerprint})

    first = preview(api, browser, task, pc, bearer, "wc -l")
    first_id = first["request_id"]
    assert confirm(first, view()["pending"][0]["fingerprint"]).raise_for_status().json()["state"] == "queued"
    action, = api.get("/bridge/actions", headers=bearer).raise_for_status().json()
    route = "/bridge/actions/" + action["id"]
    assert api.get(route, headers=other_device).status_code in (403, 404)
    api.post(route, headers=bearer, json={"state": "claimed", "revision": 1}).raise_for_status()
    # A resumed worker has the same task and issues a different proposal while the old device reply is in flight.
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes' WHERE id=%s RETURNING *", (task["id"],)).fetchone()
    second = preview(api, browser, task, pc, bearer, "head -n 1")
    initial = view()
    assert [(row["id"], row["state"]) for row in initial["history"]] == [(first_id, "claimed")]
    stale = initial["pending"][0]["fingerprint"]
    private = {"state": "completed", "stdout": "scope-only-test", "stderr": "", "truncated": False}
    ack = {"state": "completed", "revision": 2, "result": private}
    assert api.post(route, headers=other_device, json=ack).status_code in (403, 404)
    api.post(route, headers=bearer, json=ack).raise_for_status()
    assert confirm(second, stale).status_code == 409
    updated = view()
    assert updated["history"][0]["state"] == "completed" and len(updated["pending"]) == 1
    assert updated["pending"][0]["fingerprint"] != stale
    assert confirm(second, updated["pending"][0]["fingerprint"]).raise_for_status().json()["state"] == "queued"


def test_the_resumed_run_reads_the_output_and_nothing_hands_it_on_by_itself(monkeypatch, rust_server):
    import native_worker
    from threading import Event
    from test_taskexec import submit
    from test_taskexec_tools import call, value

    api = rust_server
    browser, _ = account()
    pc, bearer = target(browser)
    inventory(api, bearer, folder_listing=True, computer_effects=True)
    first = submit(browser, 'Test the confirmed command', tools=True)
    marker = 'synthetic-private-' + uuid4().hex
    args = {'id': pc['id'], 'grant': uuid4().hex, 'command': 'wc -l'}
    started = Event()
    observed = []
    request = {}

    def respond(task, context, check, progress):
        content = [task['prompt'], task.get('_system'), context]
        native = task['_native']
        if not observed:
            started.set()
            request.update(value(call(native, 'lumen_desktop_command', args, 1)))
        else:
            if str(task['id']) == first:
                result = value(call(native, 'lumen_desktop_result', {'id': request['request_id']}, 2))
                assert result['actions'] == [{'device_id': pc['id'], 'state': 'completed', 'stdout': marker,
                                              'stderr': marker, 'truncated': False}]
            content.append(value(call(native, 'lumen_conversation_read', {}, 3)))
        observed.append(content)
        return 'Synthetic status'

    monkeypatch.setattr(native_worker, 'respond', respond)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(native_worker.execute, first)
        assert started.wait(10)
        answer_preview(api, bearer, args['command'])
        worker.result(timeout=20)
    view = f'/api/tasks/{first}/tool-approvals?view=effects'
    assert browser.get('/api/tasks/' + first).json()['state'] == 'waiting_approval'
    card, = api.get(view, headers=auth(browser)).raise_for_status().json()['pending']
    reply = api.post(url({'id': first}, request), headers=auth(browser),
                     json={'allow': True, 'fingerprint': card['fingerprint']})
    assert reply.raise_for_status().json()['state'] == 'queued'
    action, = api.get('/bridge/actions', headers=bearer).raise_for_status().json()
    path = '/bridge/actions/' + action['id']
    api.post(path, headers=bearer, json={'state':'claimed','revision':1}).raise_for_status()
    api.post(path, headers=bearer, json={'state':'completed','revision':2,
             'result':{'state':'completed','stdout':marker,'stderr':marker,'truncated':False}}).raise_for_status()
    assert marker in api.get(view, headers=auth(browser)).raise_for_status().text
    generation = browser.get('/api/tasks/' + first).raise_for_status().json()['generation']
    native_worker.execute(first, generation=generation)
    assert browser.get('/api/tasks/' + first).json()['state'] == 'completed'
    second = submit(browser, 'What is the status?', tools=True, parent_id=first)
    native_worker.execute(second)
    assert browser.get('/api/tasks/' + second).json()['state'] == 'completed'
    # The follow-up's conversation names the earlier turn that has the command, so its card stays with it.
    turns = browser.get(f'/api/tasks/{second}/history').raise_for_status().json()
    assert [(turn['id'], turn['has_computer_effects']) for turn in turns] == [(first, True), (second, False)]
    assert marker not in repr(turns)
    # What the model was told without asking: prompts, continuation notice and conversation, never the output.
    assert len(observed) == 3 and marker not in repr(observed)
    with connection() as db:
        notices = db.execute("SELECT title,body FROM notifications WHERE task_id IN (%s,%s)", (first,second)).fetchall()
        assert notices and marker not in repr(notices)

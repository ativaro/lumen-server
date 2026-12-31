"""Checks are reads in a job of the ordinary queue. The model is always a stand-in."""

import json
import time
from uuid import uuid4

import pytest
import native_worker
from accounts import no_quiet, quiet_time
from database import connection
from test_projects import collection, create, save
from test_rust_routine_look import (
    clock as clock,
    computer as computer,
    drive_tools as drive_tools,
    due,
    finish,
    invoke,
    looks as looks,
    notices,
    person,
    running,
    runs,
    rust_server as rust_server,
    stored,
    soon,
)

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")
CLAIM = "Der Monatsordner ist da."
NOT_ALLOWED = "Lumens Rechner darf für diese Routine nicht benutzt werden."
PARTIAL = "Nicht alles konnte gelesen werden."
CUT = "Die Ausgabe ist unvollständig."


def rule(client, command, claim=CLAIM):
    response = client.post(
        "/api/routines",
        json=dict(
            name="Coverage",
            kind="assistant",
            trigger="interval",
            interval_minutes=15,
            prompt="Ergänze, was fehlt.",
            check_command=command,
            check_claim=claim,
        ),
    )
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["check_command"] == command and row["check_claim"] == claim and "check_rule" not in row
    client.patch("/api/routines/" + row["id"], json={"enabled": True, "revision": row["revision"]}).raise_for_status()
    due(row)
    row = stored(row["id"])
    assert row["check_command"] == "" and row["check_rule"] == {"command": command, "claim": claim}
    return row


def work():
    native_worker.dispatch()
    return native_worker.drain("default")


def check(looks, row):
    looks()
    assert stored(row["id"])["check_pending"]
    assert work() >= 1
    after = stored(row["id"])
    assert after["check_pending"] is None, after["check_pending"]
    return after["check_last"]


def script(body):
    return (
        """python3 - <<'INNER'
import json, subprocess
def read(name, **args):
    return json.loads(subprocess.check_output(['lumen-tool', name, json.dumps(args)]))
"""
        + body
        + "\nINNER"
    )


def file(client, name, data):
    reply = client.post("/api/files", files={"file": (name, data, "text/plain")})
    reply.raise_for_status()
    return reply.json()


@pytest.mark.parametrize("case", ["invoices", "notes", "folder", "project"])
def test_a_claim_before_and_after_the_real_turn(looks, monkeypatch, case):
    client, user = person()
    claim, missing = {
        "folder": (CLAIM, "April"),
        "notes": ("Der Wochenbericht für Woche 17 liegt vor.", "Week 17"),
        "invoices": ("Jede Rechnung steht in der Tabelle.", "R17"),
        "project": ("Jede Projektaufgabe hat einen Termin.", "R17"),
    }[case]
    if case == "folder":
        body = "if not any(f['name']=='April' for f in read('lumen_drive_folders')): print('April')"

        def close():
            client.post("/api/file-folders", json={"name": "April"}).raise_for_status()
    elif case == "notes":
        body = "if 'Week 17' not in str(read('lumen_notes_search',query='')): print('Week 17')"

        def close():
            client.post(
                "/api/documents", json={"title": "Week 17", "body": "Report", "ai_allowed": True}
            ).raise_for_status()
    elif case == "invoices":
        file(client, "R17.txt", b"Invoice")
        body = """files=read('lumen_files_search', query='')
table=next((f for f in files if f['name']=='Invoices.csv'),None)
rows=read('lumen_files_read',id=table['id']) if table else {}
for f in files:
    if f['name'].startswith('R17') and 'R17,' not in str(rows): print('R17')"""

        def close():
            file(client, "Invoices.csv", b"R17,100\n")
    else:
        project = collection(client)["id"]
        item = create(client, project, project, "R17", "manual")
        body = f"""for t in read('lumen_project_tasks',project_id='{project}')['items']:
    if not t['due']: print(t['title'])"""

        def close():
            save(client, project, item, due="2031-04-17").raise_for_status()

    row = rule(client, script(body), claim)
    before = check(looks, row)
    assert before["missing"] == missing + "\n" and before["found"]
    (run,) = runs(row)
    assert run["engine_trace"]["foreign"] and claim in run["prompt"] and missing in run["prompt"]

    def answer(*args):
        close()
        return "Erledigt."

    monkeypatch.setattr(native_worker, "respond", answer)
    native_worker.execute(run["id"], run["generation"])
    assert runs(row)[0]["state"] == "completed", runs(row)[0]["error"]
    after = check(looks, row)
    assert after["outcome"] == "nothing" and after["found"]
    history = client.get(f"/api/routines/{row['id']}/history").json()[0]
    assert missing in history["result"] and "nichts fehlt" in history["result"]
    # The sentence is what should be true, never Lumen's word that it is.
    assert "Soll gelten: " + claim in history["result"]
    assert "nichts fehlt" in client.get(f"/api/tasks/{run['id']}").json()["result"]
    assert not notices(user)
    due(row)
    assert check(looks, row)["outcome"] == "nothing" and len(runs(row)) == 1


@pytest.mark.parametrize(
    "cmd",
    [
        'lumen-tool lumen_drive_create_folder \'{"name":"denied"}\'',
        """lumen-tool lumen_files_search '{"kind":"images","query":"mountains"}'""",
        "lumen-tool m_other '{}'",
        "lumen-tool lumen_web_search '{}'",
        "lumen-tool lumen_files_describe '{}'",
        'lumen-tool lumen_notes_search \'{"query":"test"}\'',
        "lumen-tool lumen_inbox_read '{}'",
        # Asks her calendar server: a check reaches no network.
        "lumen-tool lumen_news_since '{}'",
        # These never reach the server: `lumen-tool` itself refuses them, or never gets to make the call.
        """lumen-tool lumen_files_search '{"query": "R "17""}'""",
        "lumen-tool lumen_files_search '[1]'",
        "lumen-tool",
        """python3 -c 'print(chr(123) + chr(34) + "query" + chr(34) + ":" + chr(34) + "x" * 70000 + chr(34) + chr(125))' | lumen-tool lumen_files_search""",
        "sleep 3 | timeout 1 lumen-tool lumen_drive_folders",
    ],
)
def test_failed_read_must_not_mean_nothing_is_missing(looks, cmd):
    client, user = person()
    row = rule(client, cmd + " >/dev/null 2>&1 || true")
    assert check(looks, row)["outcome"] == "failed"
    assert not runs(row) and len(notices(user)) == 1


def test_no_network_kept_state_or_positive_claim_on_first_empty_read(looks):
    client, _ = person()
    row = rule(
        client,
        """python3 -c 'import socket; socket.socket()' 2>/dev/null && echo network
test ! -e ~/.lumen-keep/x || echo kept
touch ~/.lumen-keep/x""",
    )
    for _ in range(2):
        last = check(looks, row)
        assert last["outcome"] == "nothing" and not last["found"] and not runs(row)
        due(row)


def test_same_missing_output_suppresses_only_the_next_automatic_work(looks, monkeypatch):
    client, _ = person()
    row = rule(client, "echo R17")
    check(looks, row)
    (run,) = runs(row)
    monkeypatch.setattr(native_worker, "respond", lambda *args: "Erledigt.")
    native_worker.execute(run["id"], run["generation"])
    assert check(looks, row)["missing"] == "R17\n"
    due(row)
    assert check(looks, row)["missing"] == "R17\n" and len(runs(row)) == 1
    client.post(
        f"/api/routines/{row['id']}/runs", json={"revision": row["revision"], "idempotency_key": str(uuid4())}
    ).raise_for_status()
    work()
    assert len(runs(row)) == 2
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed' WHERE routine_id=%s AND state='queued'", (row["id"],))
    due(row)
    check(looks, row)
    assert len(runs(row)) == 3


def test_wake_keeps_its_one_chance_after_failed_read(looks):
    client, user = person()
    task = running(client, user)
    row = invoke(
        task,
        "lumen_wake",
        {
            "action": "set",
            "titel": "Check",
            "auftrag": "Look.",
            "at": soon(),
            "check_command": "exit 3",
            "check_claim": CLAIM,
        },
    )
    finish(task)
    due(row)
    assert check(looks, row)["outcome"] == "failed"
    assert "gescheitert" in runs(row)[0]["prompt"]


@pytest.mark.parametrize("change", ["pause", "edit", "permission"])
def test_no_public_result_when_permission_changes_during_the_command(looks, change):
    from concurrent.futures import ThreadPoolExecutor

    client, user = person()
    row = rule(client, "lumen-tool lumen_drive_folders '{}'; sleep 2; echo hidden")
    looks()
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(work)
        for _ in range(120):
            if (stored(row["id"])["check_pending"] or {}).get("read"):
                break
            time.sleep(0.05)
        else:
            pytest.fail("no tool read")
        with connection() as db:
            if change == "permission":
                db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
            else:
                change_sql = "enabled=false" if change == "pause" else "prompt='edited'"
                db.execute("UPDATE routines SET revision=revision+1," + change_sql + " WHERE id=%s", (row["id"],))
        worker.result()
    assert not runs(row) and stored(row["id"])["check_last"] is None


@pytest.mark.parametrize("when", ["before", "after"])
def test_lost_command_or_expired_read_never_means_all_done(looks, monkeypatch, when):
    client, user = person()
    row = rule(client, "echo R17")
    if when == "after":
        check(looks, row)
        (turn,) = runs(row)
        monkeypatch.setattr(native_worker, "respond", lambda *args: "Erledigt.")
        native_worker.execute(turn["id"], turn["generation"])
    looks()
    with connection() as db:
        db.execute(
            """UPDATE routines SET check_pending=check_pending||jsonb_build_object(
        'sent',now()-interval '11 minutes','read',true) WHERE id=%s""",
            (row["id"],),
        )
    work()
    assert stored(row["id"])["check_last"]["outcome"] == "failed"
    assert len(runs(row)) == (when == "after")
    assert len(notices(user)) == (when == "before")


def test_a_check_with_a_service_offline_never_reports_success(looks, computer):
    client, user = person()
    row = rule(client, "true")
    computer.stop()
    looks()
    with connection() as db:
        db.execute(
            "UPDATE routines SET check_pending=check_pending||jsonb_build_object('since', now()-interval '11 minutes') WHERE id=%s",
            (row["id"],),
        )
    work()
    assert stored(row["id"])["check_last"]["outcome"] == "failed" and not runs(row)


def test_edit_and_prepare_keep_the_rule_as_one_value(looks):
    client, user = person()
    task = running(client, user)
    args = dict(
        name="Folder check",
        prompt="Add folder",
        trigger="interval",
        interval_minutes=15,
        check_command="echo R17",
        check_claim=CLAIM,
    )
    made = invoke(task, "lumen_routine_prepare", args)
    row = stored(made["id"])
    assert row["check_rule"]["claim"] == CLAIM and not row["enabled"]
    invoke(task, "lumen_routine_edit", dict(id=made["id"], revision=row["revision"], check_claim="April is here"))
    changed = stored(made["id"])
    assert changed["check_rule"] == dict(claim="April is here", command="echo R17")
    invoke(
        task, "lumen_routine_edit", dict(id=made["id"], revision=changed["revision"], check_command="", check_claim="")
    )
    assert stored(made["id"])["check_rule"] is None


def test_a_claim_cannot_stand_alone(looks):
    client, _ = person()
    body = dict(
        name="Coverage", kind="assistant", prompt="Look", trigger="interval", interval_minutes=15, check_claim=CLAIM
    )
    bad = client.post("/api/routines", json=body)
    assert bad.status_code == 422 and "Befehl" in bad.text


def test_an_unwatched_run_after_a_tool_read_is_offline(looks):
    from test_own_computer import offline

    client, _ = person()
    row = rule(client, "lumen-tool lumen_drive_folders '{}' >/dev/null && echo R17")
    check(looks, row)
    (run,) = runs(row)
    with connection() as db:
        active = db.execute(
            """UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes'
            WHERE id=%s RETURNING *""",
            (run["id"],),
        ).fetchone()
    assert offline(active)


@pytest.mark.parametrize("when", ["before", "after"])
def test_another_worker_picks_up_the_same_running_command(looks, computer, monkeypatch, when):
    client, user = person()
    row = rule(client, "sleep 1; echo R17")
    if when == "after":
        check(looks, row)
        (turn,) = runs(row)
        monkeypatch.setattr(native_worker, "respond", lambda *args: "Erledigt.")
        native_worker.execute(turn["id"], turn["generation"])
    looks()
    # Simulate an interruption after submission. A second "run" with the same ID is refused.
    with connection() as db:
        pending = db.execute(
            """UPDATE routines SET check_pending=check_pending||jsonb_build_object('sent',now())
            WHERE id=%s RETURNING check_pending""",
            (row["id"],),
        ).fetchone()["check_pending"]
    key = pending["id"]
    desk = (str(user["id"]), str(row["id"]))
    computer.ask(
        "run",
        desk,
        task=key,
        root=key,
        own=desk[1],
        command=row["check_rule"]["command"],
        wait=0,
        job=key.replace("-", ""),
        network=False,
        transient=True,
        sweep=True,
        project=None,
    )
    work()
    assert stored(row["id"])["check_last"]["missing"] == "R17\n"
    (run,) = runs(row)
    assert (run["state"] == "completed") == (when == "after")


def test_a_hanging_command_is_stopped_when_the_lease_is_spent(looks, computer):
    client, user = person()
    row = rule(client, "sleep 3600")
    looks()
    with connection() as db:
        pending = db.execute(
            """UPDATE routines SET check_pending=check_pending||jsonb_build_object(
            'sent',now()-interval '599 seconds') WHERE id=%s RETURNING check_pending""",
            (row["id"],),
        ).fetchone()["check_pending"]
    key = pending["id"]
    job = key.replace("-", "")
    desk = (str(user["id"]), str(row["id"]))
    computer.ask(
        "run",
        desk,
        task=key,
        root=key,
        own=desk[1],
        command="sleep 3600",
        wait=0,
        job=job,
        network=False,
        transient=True,
        project=None,
    )
    work()
    assert not runs(row) and "zehn Minuten" in stored(row["id"])["check_last"]["reason"]
    assert not computer.ask("status", desk, id=job, wait=0)["running"]


def test_a_phone_may_only_read_the_result_in_its_own_areas(looks, monkeypatch):
    from test_mobile_context_picker import grants
    from test_mobile_scopes import paired_mobile

    owner, _, mobile, phone = paired_mobile()
    grants(owner, phone, ["tasks", "drive"])
    row = rule(owner, "lumen-tool lumen_drive_folders '{}' >/dev/null && printf R%s 17")
    check(looks, row)
    (run,) = runs(row)
    monkeypatch.setattr(native_worker, "respond", lambda *args: "Erledigt.")
    native_worker.execute(run["id"], run["generation"])
    check(looks, row)
    path = "/api/tasks/" + str(run["id"])
    assert "R17" in mobile.get(path).json()["result"]
    grants(owner, phone, ["tasks"])
    for url in (path, "/api/routines", "/api/routines/" + str(row["id"]) + "/history"):
        answer = mobile.get(url)
        assert answer.status_code in (200, 403, 404)
        assert "R17" not in answer.text
    # Saving an unchanged command must not return the old observation to a device that lost access.
    saved = mobile.put(
        "/api/routines/" + str(row["id"]),
        json=dict(
            revision=row["revision"],
            name=row["name"],
            kind="assistant",
            prompt=row["prompt"],
            trigger="interval",
            interval_minutes=15,
            check_command=row["check_rule"]["command"],
            check_claim=CLAIM,
        ),
    )
    assert saved.status_code in (200, 403)
    assert "R17" not in saved.text


@pytest.mark.parametrize("change", ["unpair", "revoke", "project"])
def test_device_and_destination_are_rechecked_before_publishing(looks, change):
    from concurrent.futures import ThreadPoolExecutor
    from test_mobile_context_picker import grants
    from test_mobile_scopes import paired_mobile

    owner, user, _, phone = paired_mobile()
    no_quiet(owner)
    grants(owner, phone, ["tasks", "drive"])
    _, reader = person()
    project = collection(owner)["id"]
    task = running(owner, user, device=phone)
    row = invoke(
        task,
        "lumen_wake",
        {
            "action": "set",
            "titel": "Check",
            "auftrag": "Look.",
            "every": {"minutes": 60},
            "check_command": "lumen-tool lumen_drive_folders '{}' >/dev/null && sleep 2 && echo hidden",
            "check_claim": CLAIM,
        },
    )
    finish(task)
    due(row)
    looks()
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(work)
        for _ in range(160):
            if (stored(row["id"])["check_pending"] or {}).get("tools"):
                break
            if worker.done():
                worker.result()
                pytest.fail("did not read the granted folder")
            time.sleep(0.05)
        else:
            pytest.fail("no read")
        with connection() as db:
            if change == "project":
                db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project, reader["id"]))
                db.execute(
                    "UPDATE routines SET data_owner=ROW(user_id,%s::uuid)::lumen_data_owner WHERE id=%s",
                    (project, row["id"]),
                )
            elif change == "unpair":
                db.execute("UPDATE devices SET revoked=true WHERE id=%s", (phone,))
            else:
                grants(owner, phone, ["tasks"])
        worker.result()
    # Nothing of what was read goes anywhere, and she is told once that it cannot look.
    last = stored(row["id"])["check_last"]
    assert not runs(row) and stored(row["id"])["check_pending"] is None
    assert last["outcome"] == "failed" and last["reason"] == NOT_ALLOWED and "missing" not in last
    (told,) = notices(user)
    assert NOT_ALLOWED in told["body"] and "hidden" not in told["body"]


def complete(row, monkeypatch):
    run = runs(row)[-1]
    monkeypatch.setattr(native_worker, "respond", lambda *args: "Erledigt.")
    native_worker.execute(run["id"], run["generation"])
    assert runs(row)[-1]["state"] == "completed"
    return run


def test_no_restart_for_the_same_bytes_but_a_space_is_a_change(looks, monkeypatch):
    client, _ = person()
    row = rule(client, script("print('R17 ' if read('lumen_drive_folders') else 'R17')"))
    check(looks, row)
    complete(row, monkeypatch)
    assert check(looks, row)["open"] == "R17\n"
    client.post("/api/file-folders", json={"name": "April"}).raise_for_status()
    due(row)
    assert check(looks, row)["missing"] == "R17 \n"
    assert len(runs(row)) == 2


def test_post_failure_is_silent_and_visible_in_the_result(looks, monkeypatch):
    client, user = person()
    row = rule(client, script("if read('lumen_drive_folders'): raise SystemExit(3)\nprint('R17')"))
    check(looks, row)
    client.post("/api/file-folders", json={"name": "April"}).raise_for_status()
    run = complete(row, monkeypatch)
    assert check(looks, row)["outcome"] == "failed"
    result = client.get(f"/api/tasks/{run['id']}").json()["result"]
    assert "konnte nicht nachsehen" in result and "Fehler 3" in result
    assert len(runs(row)) == 1 and not notices(user)


def test_an_elapsed_tick_does_not_repeat_a_pending_read(looks):
    client, _ = person()
    row = rule(client, "echo R17")
    looks()
    first = stored(row["id"])["check_pending"]
    due(row)
    looks()
    assert first and stored(row["id"])["check_pending"] == first
    native_worker.dispatch()
    native_worker.dispatch()
    assert native_worker.drain("default") == 1
    assert len(runs(row)) == 1


def test_an_ended_wake_with_an_open_gap_stays_visible_under_waiting(looks, monkeypatch):
    client, user = person()
    task = running(client, user)
    row = invoke(
        task,
        "lumen_wake",
        {
            "action": "set",
            "titel": "Check",
            "auftrag": "Look.",
            "at": soon(),
            "check_command": "echo R17",
            "check_claim": CLAIM,
        },
    )
    finish(task)
    due(row)
    check(looks, row)
    complete(row, monkeypatch)
    assert check(looks, row)["open"] == "R17\n"
    assert not any(r["id"] == str(row["id"]) for r in client.get("/api/routines").json())
    waiting = [r for r in client.get("/api/routines?waiting=true").json() if r["id"] == str(row["id"])]
    assert len(waiting) == 1 and waiting[0]["check_last"]["open"] == "R17\n" and waiting[0]["ended"]


def test_a_manual_start_despite_empty_output_still_checks_afterwards(looks, monkeypatch):
    client, _ = person()
    row = rule(client, "true")
    assert check(looks, row)["outcome"] == "nothing"
    client.post(
        f"/api/routines/{row['id']}/runs",
        json={"revision": row["revision"], "idempotency_key": str(uuid4()), "anyway": True},
    ).raise_for_status()
    run = complete(row, monkeypatch)
    assert check(looks, row)["outcome"] == "nothing"
    assert "Danach: nichts fehlt" in client.get(f"/api/tasks/{run['id']}").json()["result"]


def test_a_check_cannot_publish_into_a_chat_read_by_others(looks):
    from test_chat_lumen import asked, group, person as member
    from accounts import no_quiet

    owner, reader = member("Alex"), member("Sam")
    no_quiet(owner.client)
    chat = group(owner, reader)
    question = asked(owner, chat, "@Lumen Wann?")
    finish(question)
    task = running(owner.client, owner.account)
    row = invoke(
        task,
        "lumen_wake",
        {
            "action": "set",
            "titel": "Check",
            "auftrag": "Look.",
            "every": {"minutes": 60},
            "check_command": "lumen-tool lumen_drive_folders '{}'; echo hidden",
            "check_claim": CLAIM,
        },
    )
    finish(task)
    with connection() as db:
        db.execute("UPDATE routines SET wake_conversation=%s WHERE id=%s", (question["id"], row["id"]))
    due(row)
    looks()
    work()
    last = stored(row["id"])["check_last"]
    assert not runs(row) and not stored(row["id"])["check_pending"]
    assert last["reason"] == NOT_ALLOWED and "missing" not in last
    assert "hidden" not in str(notices(owner.account)) and len(notices(owner.account)) == 1


def test_photo_lookup_and_other_local_model_calls_are_declared():
    from pathlib import Path

    specs = json.loads((Path(__file__).parents[1] / "server/tool_contract.json").read_text())["tools"]
    for name in (
        "lumen_files_search",
        "lumen_notes_search",
        "lumen_memory_list",
        "lumen_files_describe",
        "lumen_project_source_describe",
    ):
        assert specs[name].get("uses_model"), name


def test_a_wake_for_the_next_time_keeps_its_chance_when_a_right_is_lost(looks, monkeypatch):
    from test_mobile_context_picker import grants
    from test_mobile_scopes import paired_mobile

    owner, user, _, phone = paired_mobile()
    no_quiet(owner)
    grants(owner, phone, ["tasks", "drive"])
    task = running(owner, user, device=phone)
    row = invoke(
        task,
        "lumen_wake",
        {
            "action": "set",
            "titel": "Check",
            "auftrag": "Look.",
            "at": soon(),
            "check_command": "echo hidden",
            "check_claim": CLAIM,
        },
    )
    finish(task)
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (phone,))
    due(row)
    assert check(looks, row)["reason"] == NOT_ALLOWED
    (run,) = runs(row)
    assert NOT_ALLOWED in run["prompt"] and "hidden" not in run["prompt"]
    complete(row, monkeypatch)
    # After the work nothing starts and nothing is sent: it is only written down.
    assert check(looks, row)["reason"] == NOT_ALLOWED and len(runs(row)) == 1 and not notices(user)


def test_output_beside_a_failed_read_says_that_not_everything_was_read(looks, monkeypatch):
    client, _ = person()
    row = rule(client, """lumen-tool lumen_notes_read '{"id":"00000000-0000-0000-0000-000000000000"}' >/dev/null 2>&1; echo A""")
    last = check(looks, row)
    assert last["missing"] == "A\n" and last.get("partial") == PARTIAL
    (run,) = runs(row)
    assert PARTIAL in run["prompt"]
    complete(row, monkeypatch)
    assert check(looks, row)["partial"] == PARTIAL
    assert PARTIAL in client.get(f"/api/tasks/{run['id']}").json()["result"]
    due(row)
    assert check(looks, row)["missing"] == "A\n" and len(runs(row)) == 1


def test_a_long_backlog_starts_and_its_hidden_start_counts_for_the_same_gap(looks, monkeypatch):
    client, _ = person()
    # Only the end is shown. The start shrinks once the folder is there; the end stays byte for byte.
    row = rule(client, script("for n in range(1 if read('lumen_drive_folders') else 0, 3000): print('Zeile', n)"))
    last = check(looks, row)
    assert last["outcome"] == "news" and last["partial"] == CUT
    assert CUT in runs(row)[0]["prompt"] and "Zeile 2999" in runs(row)[0]["prompt"]
    complete(row, monkeypatch)
    after = check(looks, row)
    assert after["partial"] == CUT
    due(row)
    assert check(looks, row)["missing"] == after["missing"] and len(runs(row)) == 1
    client.post("/api/file-folders", json={"name": "April"}).raise_for_status()
    due(row)
    assert check(looks, row)["missing"] == after["missing"] and len(runs(row)) == 2


def test_blank_output_means_nothing_is_missing(looks):
    client, _ = person()
    row = rule(client, 'echo "$NOTHING"')
    assert check(looks, row)["outcome"] == "nothing" and not runs(row)


@pytest.mark.parametrize("when", ["before", "after"])
def test_run_now_during_a_check_says_so_instead_of_doing_nothing(looks, monkeypatch, when):
    client, _ = person()
    row = rule(client, "echo R17")
    if when == "after":
        check(looks, row)
        complete(row, monkeypatch)
    looks()
    asked = {"revision": row["revision"], "idempotency_key": str(uuid4())}
    answer = client.post(f"/api/routines/{row['id']}/runs", json=asked)
    assert answer.status_code == 409 and "sieht gerade nach" in answer.text, answer.text
    work()
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed' WHERE routine_id=%s AND state='queued'", (row["id"],))
    # Once it is over, a click looks, the same click again says the same, and it starts its run.
    asked["idempotency_key"] = str(uuid4())
    for _ in range(2):
        answer = client.post(f"/api/routines/{row['id']}/runs", json=asked)
        assert answer.status_code == 200 and answer.json() == {"looking": True}, answer.text
    work()
    with connection() as db:
        started = db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s AND manual_run", (row["id"],)).fetchone()
    assert started["n"] == 1, (started, stored(row["id"])["check_last"], stored(row["id"])["check_pending"])


def test_a_check_with_a_claim_asks_for_no_leave_to_use_the_internet():
    from test_rust_routine_look import offline, said

    client, user = person()
    task = offline(client, user)
    call = {"action": "set", "titel": "Page", "auftrag": "Look.", "every": {"minutes": 60}, "check_command": "echo R17", "check_claim": CLAIM}
    wake = said(task, call, 1)
    assert "id" in wake, wake
    assert stored(wake["id"])["check_rule"]["command"] == "echo R17"
    # Without the sentence the same command would have the internet: that is asked.
    bare = {"action": "change", "id": wake["id"], "check_claim": ""}
    assert "allow exactly this command" in json.dumps(said(task, bare, 2))
    assert stored(wake["id"])["check_rule"] and not stored(wake["id"])["check_command"]


def test_the_result_names_the_time_in_her_zone(looks, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    client, user = person()
    quiet_time(user, zone="Asia/Tokyo")
    row = rule(client, "echo R17")
    check(looks, row)
    run = complete(row, monkeypatch)
    at = datetime.fromisoformat(check(looks, row)["at"]).astimezone(ZoneInfo("Asia/Tokyo"))
    assert at.strftime("%d.%m.%Y %H:%M JST") in client.get(f"/api/tasks/{run['id']}").json()["result"]


def test_every_place_that_takes_a_claim_says_to_read_every_page():
    from pathlib import Path

    specs = json.loads((Path(__file__).parents[1] / "server/tool_contract.json").read_text())["tools"]
    for name in ("lumen_routine_prepare", "lumen_routine_edit", "lumen_wake"):
        assert "every page (raise offset until one is empty)" in specs[name]["inputSchema"]["properties"]["check_claim"]["description"], name

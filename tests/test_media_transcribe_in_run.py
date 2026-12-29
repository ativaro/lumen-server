"""`lumen_media_transcribe` in a run: a run with no device transcribes a recording its person may read.

Whether a run is bound to a device decides which session its tool call carries: bound to one it is that device's session and
holds the device's file-area grant (`audio_sources`), bound to none it is a worker session, which is no app session
(`file_read::authorize` turned it away). The person's own right to read the recording (`recording_owner`) holds in both, and
is all a Browser session is held to as well (`task_create::owner`)."""
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import group, ok, send
from test_chat_lumen import asks, asks_alone, claimed, people, person  # noqa: F401
from test_chat_lumen import turns as chat_turns
from test_desktop_audio import audio, scopes, upload  # noqa: F401  (fixture: the Audio Studio of a paired computer)
from test_held_changes import decide, ended, others_words_read, steps
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec_audio import media, recording, wav  # noqa: F401
from test_taskexec_tools import call, receipts, value

NAME = "lumen_media_transcribe"


def transcriptions(anna):
    with connection() as db:
        return db.execute("SELECT id,state,media_file FROM tasks WHERE actor_id=%s AND kind='transcription'", (anna.id,)).fetchall()


def own(anna):
    """A plain run of hers (a conversation she watches, no device) and a recording of hers."""
    return running_task(anna.account), recording(anna.client, wav())


def test_a_conversation_without_a_device_queues_the_transcription(isolated_database, rust_server, media):
    anna = person("Anna")
    run, file = own(anna)
    assert NAME in {tool["name"] for tool in tool_dispatch.catalogue(run)}
    answer = tool_dispatch.invoke(run, NAME, dict(file_id=file))
    assert (answer["kind"], answer["state"]) == ("transcription", "queued"), answer
    [task] = transcriptions(anna)
    assert str(task["id"]) == answer["id"] and str(task["media_file"]) == file


def test_an_unwatched_run_without_a_device_ends_the_step_with_success_after_her_yes(isolated_database, rust_server, media):
    anna = person("Anna")
    file = recording(anna.client, wav())
    run = running_task(anna.account, watched=False)
    assert tool_dispatch.invoke(run, NAME, dict(file_id=file))["done"] is False
    step, = steps(anna, run)
    assert (step["kind"], step["state"], step["step"]["tool"]) == ("tool", "proposed", NAME)
    assert transcriptions(anna) == [], "a waiting step makes nothing"
    ended(run)
    done = decide(anna, step)
    assert done["state"] == "done", (done["state"], done["error"])
    [task] = transcriptions(anna)
    assert task["state"] == "queued"


def test_her_yes_after_others_words_makes_the_transcription_of_a_run_without_a_device(isolated_database, rust_server, media, people):
    anna, ben, _ = people
    file = recording(anna.client, wav())
    run = others_words_read(anna, ben)
    assert tool_dispatch.invoke(run, NAME, dict(file_id=file))["done"] is False
    step, = steps(anna, run)
    ended(run)
    done = decide(anna, step)
    assert done["state"] == "done", (done["state"], done["error"])
    assert [task["state"] for task in transcriptions(anna)] == ["queued"]


def test_the_card_names_the_recording_by_its_name_not_by_its_id(isolated_database, rust_server, media):
    """The card of a waiting transcription shows what she allows: the recording's name, as the cards of the other tools
    show the name of their file (`acts::named`: the `file_id` of the call is a file like the `id` of a Drive change)."""
    anna = person("Anna")
    file = recording(anna.client, wav())
    name = anna.client.get(f"/api/files/{file}").json()["name"]
    run = running_task(anna.account, watched=False)
    assert tool_dispatch.invoke(run, NAME, dict(file_id=file))["done"] is False
    step, = steps(anna, run)
    assert step["names"] == {file: name}, step["names"]
    assert step["step"]["arguments"]["file_id"] == file


def test_the_whole_way_from_the_tool_to_the_text_and_back_to_the_run(isolated_database, rust_server, media):
    anna = person("Anna")
    run, file = own(anna)
    task = tool_dispatch.invoke(run, NAME, dict(file_id=file))
    native_worker.execute(task["id"])
    seen = tool_dispatch.invoke(run, "lumen_media_result", dict(id=task["id"]))
    assert seen["state"] == "completed", seen
    assert seen["text"] == "[00:00] Hallo Welt\n\n[01:01] Zweiter Satz", seen


def refusal(run, file):
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(run, NAME, dict(file_id=file))
    return refused.value.status_code, refused.value.detail


def test_a_recording_she_may_not_read_is_still_refused(isolated_database, rust_server, media):
    anna, ben = person("Anna"), person("Ben")
    foreign = recording(ben.client, wav())
    run = running_task(anna.account)
    # What her Browser says for the same recording (`test_native_transcription_availability_type_foreign_and_changed_language`).
    assert refusal(run, foreign) == (404, "Datei nicht gefunden.")
    mine = recording(anna.client, wav())
    row = anna.client.get(f"/api/files/{mine}").json()
    anna.client.patch(f"/api/files/{mine}", json=dict(name=row["name"], revision=row["revision"], trashed=True)).raise_for_status()
    assert refusal(run, mine) == (404, "Datei nicht gefunden.")
    assert transcriptions(anna) == [] and transcriptions(ben) == []


def test_a_foreign_recording_waits_for_no_yes_that_would_open_it(isolated_database, rust_server, media):
    anna, ben = person("Anna"), person("Ben")
    foreign = recording(ben.client, wav())
    run = running_task(anna.account, watched=False)
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(run, NAME, dict(file_id=foreign))
    assert (refused.value.status_code, refused.value.detail) == (404, "Datei nicht gefunden.")
    assert not steps(anna, run)
    assert transcriptions(anna) == [] and transcriptions(ben) == []


def test_a_run_bound_to_the_audio_device_still_holds_the_grant_of_the_device(media, audio):
    file = upload(audio).json()["id"]
    device = UUID(audio.device["id"])
    anna = SimpleNamespace(id=str(audio.user["id"]), client=audio.owner, account=audio.user)
    answer = tool_dispatch.invoke(running_task(audio.user, device), NAME, dict(file_id=file))
    assert (answer["kind"], answer["state"]) == ("transcription", "queued"), answer
    scopes(audio.owner, audio.device, ["media", "tasks", "memory"])
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(running_task(audio.user, device), NAME, dict(file_id=file, language="de"))
    assert (refused.value.status_code, refused.value.detail) == (403, "Eine gewählte Audio-Quelle ist für dieses Gerät nicht freigegeben.")
    assert len(transcriptions(anna)) == 1


def test_a_run_bound_to_a_phone_still_holds_the_grant_of_the_phone(media, rust_server):
    from test_mobile_panorama import grants
    from test_mobile_scopes import paired_mobile

    owner, user, _, identity = paired_mobile()
    grants(owner, identity, ["tasks", "media", "drive"])
    file = recording(owner, wav())
    phone = running_task(user, UUID(identity))
    answer = tool_dispatch.invoke(phone, NAME, dict(file_id=file))
    assert (answer["kind"], answer["state"]) == ("transcription", "queued"), answer
    grants(owner, identity, ["tasks", "media"])
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(running_task(user, UUID(identity)), NAME, dict(file_id=file, language="de"))
    assert (refused.value.status_code, refused.value.detail) == (503, "Die Werkzeugverbindung ist beendet.")
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks WHERE actor_id=%s AND kind='transcription'", (user["id"],)).fetchone()["n"] == 1


# ---- the run waits for the work it started (`lumen_wait` with `task`): like for a subtask, the clock continues it ----
GOES_ON = "was waiting for work it started"


def row(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def awaits(identity):
    return (row(identity)["engine_trace"] or {}).get("awaits")


def tick():
    return native_worker.step("subtasks")


def proceed(main, generation):
    """The clock continued the run: its session is the one the seam does not make, then the worker runs it."""
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (main,))
    native_worker.execute(main, generation=generation)


def waits(monkeypatch, media, contents, later=None, parts=False, spoil=None):
    """A conversation she watches whose run transcribes each of `contents`, waits for all of them and ends its exchange.
    What the model is asked in later generations stands in `seen`; `later(native, ids)` answers it."""
    from test_run_continuity import folder, keep
    from test_taskexec import submit

    anna = person("Anna")
    files = [recording(anna.client, content) for content in contents]
    main = submit(anna.client, "Mach aus den Aufnahmen ein Protokoll.", tools=True)
    keep(folder(media, anna.account, main))
    made, seen = SimpleNamespace(anna=anna, main=main, files=files, ids=[], waits=[]), []

    def model(task, context, check, progress):
        if task["delegated_by"]:
            return "Teilergebnis"
        native = task["_native"]
        seen.append((task["generation"], task["prompt"]))
        if task["generation"] > 1:
            return later(native, made.ids) if later else "Das Protokoll"
        made.ids[:] = [value(call(native, NAME, {"file_id": file}, 2 + n))["id"] for n, file in enumerate(files)]
        if parts:
            made.part = value(call(native, "lumen_subtask", {"titel": "Prüfung", "auftrag": "Prüfe den Titel.", "quellen": []}, 8))["id"]
        made.waits = [value(call(native, "lumen_wait", {"task": task_id}, 10 + n)) for n, task_id in enumerate(made.ids)]
        made.other = call(native, "lumen_notes_search", {"query": "x"}, 20)
        if spoil:
            spoil(made)
        return "Never published"

    monkeypatch.setattr(native_worker, "run", model)
    native_worker.execute(main)
    made.seen = seen
    return made


def test_a_run_waits_for_two_transcriptions_and_goes_on_by_itself_when_both_have_ended(monkeypatch, isolated_database, rust_server, media):
    inside = {}

    def later(native, ids):
        inside["before"] = value(call(native, "lumen_notes_create", {"title": "Vorher", "body": "x"}, 2))
        inside["read"] = value(call(native, "lumen_media_result", {"id": ids[0]}, 3))
        inside["after"] = value(call(native, "lumen_notes_create", {"title": "Protokoll", "body": "x"}, 4))
        return "Das Protokoll"

    made = waits(monkeypatch, media, [wav(), wav(b"\2\0")], later)
    anna, main, (first, second) = made.anna, made.main, made.ids
    # Nothing is held while it waits: no lease, no place of the queue, no notice, nothing asked of her.
    waiting = row(main)
    assert (waiting["state"], waiting["generation"], waiting["lease_until"]) == ("waiting_approval", 1, None), waiting["error"]
    assert [w["state"] for w in made.waits] == ["queued", "queued"] and [w["id"] for w in made.waits] == made.ids
    assert made.other["isError"] and "waits" in made.other["content"][0]["text"]
    assert awaits(main) == {"generation": 1, "tasks": made.ids}
    assert anna.client.get(f"/api/tasks/{main}").json()["waits_for_part"] is True
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE task_id=%s", (main,)).fetchone()["n"] == 0
    assert tick() == {"stopped": 0, "continued": 0}
    native_worker.execute(first)
    assert tick() == {"stopped": 0, "continued": 0} and row(main)["state"] == "waiting_approval"
    native_worker.execute(second)
    assert tick() == {"stopped": 0, "continued": 1} and tick() == {"stopped": 0, "continued": 0}
    assert (row(main)["state"], row(main)["generation"]) == ("queued", 2)
    proceed(main, 2)
    assert row(main)["state"] == "completed", row(main)["error"]
    (_, notice), = made.seen[1:]
    assert GOES_ON in notice and "person's answer" not in notice and first in notice and second in notice and "completed" in notice
    # The note carries no word of a transcript: what was said in a recording is read by the tool, and stays foreign.
    assert "Hallo Welt" not in notice and "Zweiter Satz" not in notice
    assert inside["before"]["id"] and "Hallo Welt" in inside["read"]["text"] and inside["after"]["done"] is False
    assert [r["name"] for r in receipts(main)].count(NAME) == 2


def test_an_ended_task_is_answered_at_once_and_only_work_she_started_can_be_waited_for(isolated_database, rust_server, media):
    anna, ben = person("Anna"), person("Ben")
    run = running_task(anna.account)
    done = running_task(anna.account, kind="transcription", state="failed", error="Kaputt.")
    answer = tool_dispatch.invoke(run, "lumen_wait", dict(task=str(done["id"])))
    assert answer == {"id": str(done["id"]), "kind": "transcription", "state": "failed", "reason": "Kaputt."}
    assert awaits(run["id"]) is None
    foreign = running_task(ben.account, kind="transcription", state="queued")
    another = running_task(anna.account, state="queued")
    for arguments in (dict(task=str(foreign["id"])), dict(task=str(another["id"])), dict(task=str(run["id"])),
                      dict(task=str(uuid4())), dict(task="kein"), dict(task=str(done["id"]), seconds=1), {}):
        with pytest.raises(HTTPException):
            tool_dispatch.invoke(run, "lumen_wait", arguments)
    assert awaits(run["id"]) is None


@pytest.mark.parametrize("end", ["failed", "trashed", "stopped"])
def test_a_transcription_that_does_not_end_well_is_a_result_and_the_run_decides(monkeypatch, isolated_database, rust_server, media, end):
    inside = {}

    def later(native, ids):
        inside["read"] = call(native, "lumen_media_result", {"id": ids[0]}, 2)
        return "Das Protokoll"

    made = waits(monkeypatch, media, [b"RIFF kein Ton" if end == "failed" else wav()], later)
    anna, main, (task,) = made.anna, made.main, made.ids
    assert row(main)["state"] == "waiting_approval", row(main)["error"]
    if end == "trashed":
        file = anna.client.get(f"/api/files/{made.files[0]}").json()
        ok(anna.client.patch(f"/api/files/{file['id']}", json=dict(name=file["name"], revision=file["revision"], trashed=True)))
    if end == "stopped":
        ok(anna.client.post(f"/api/tasks/{task}/cancel"))
    else:
        native_worker.execute(task)
    assert tick() == {"stopped": 0, "continued": 1}
    proceed(main, 2)
    notice = made.seen[1][1]
    assert task in notice and {"failed": "failed", "stopped": "was stopped", "trashed": row(task)["state"]}[end] in notice, notice
    if end == "failed":
        assert "Die Aufnahme konnte nicht gelesen werden." in notice
    if end == "trashed":
        # A recording in the trash ends access to its transcript, whatever became of the job.
        assert inside["read"]["isError"] and "Hallo Welt" not in str(inside["read"])


@pytest.mark.parametrize("ended", [False, True])
def test_a_restart_keeps_the_wait_whether_the_work_has_ended_or_not(monkeypatch, isolated_database, rust_server, media, ended):
    made = waits(monkeypatch, media, [wav()])
    main, (task,) = made.main, made.ids
    # A restart while it waits changes nothing: it holds no lease.
    native_worker.recover_expired()
    assert (row(main)["state"], row(main)["generation"]) == ("waiting_approval", 1)
    # The worker died after the call, before the run could wait: its row still says it runs.
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',engine_session='ses_synthetic',lease_until=now()-interval '1 second',"
                   "engine_trace=engine_trace||'{\"resume\":{\"count\":0}}' WHERE id=%s", (main,))
    if ended:
        native_worker.execute(task)
    assert tick() == {"stopped": 0, "continued": 0}
    native_worker.recover_expired()
    assert (row(main)["state"], row(main)["generation"]) == ("queued", 2), row(main)["error"]
    native_worker.execute(main, generation=2)
    if not ended:
        # It begins by waiting again: no model is asked, the wait moved along.
        assert (row(main)["state"], len(made.seen)) == ("waiting_approval", 1), row(main)["error"]
        assert awaits(main) == {"generation": 2, "tasks": [task]}
        native_worker.execute(task)
        assert tick() == {"stopped": 0, "continued": 1}
        proceed(main, 3)
    assert row(main)["state"] == "completed", row(main)["error"]
    # Waiting again put the restart behind it, like after a wait for a subtask; else the run is told of the restart.
    assert ("the server restarted" if ended else GOES_ON) in made.seen[-1][1] and task in made.seen[-1][1]


def test_stopping_the_answer_ends_the_waiting_run_alone(monkeypatch, isolated_database, rust_server, media):
    made = waits(monkeypatch, media, [wav()])
    main, (task,) = made.main, made.ids
    ok(made.anna.client.post(f"/api/tasks/{main}/cancel"))
    assert tick() == {"stopped": 0, "continued": 0}
    assert (row(main)["state"], row(task)["state"]) == ("cancelled", "queued")
    native_worker.execute(task)
    assert row(task)["state"] == "completed" and tick() == {"stopped": 0, "continued": 0}


def test_a_run_waits_for_a_subtask_and_a_transcription_together(monkeypatch, isolated_database, rust_server, media):
    made = waits(monkeypatch, media, [wav()], parts=True)
    main, (task,) = made.main, made.ids
    assert row(main)["state"] == "waiting_approval", row(main)["error"]
    native_worker.execute(made.part)
    assert tick() == {"stopped": 0, "continued": 0}
    native_worker.execute(task)
    assert tick() == {"stopped": 0, "continued": 1}
    proceed(main, 2)
    notice = made.seen[1][1]
    assert "Teilergebnis" in notice and task in notice and row(main)["state"] == "completed", row(main)["error"]


def test_a_question_others_read_learns_nothing_of_her_work(isolated_database, rust_server, media, people):
    anna, ben, _ = people
    mine = str(running_task(anna.account, kind="transcription", state="failed", error="Kaputt.")["id"])
    chat = group(anna, ben)
    ok(asks(anna, chat, "@Lumen ist die Abschrift fertig?"))
    public = claimed(chat_turns(anna)[-1]["id"])
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(public, "lumen_wait", dict(task=mine))
    assert refused.value.status_code == 403 and "Kaputt" not in refused.value.detail, refused.value.detail
    assert awaits(public["id"]) is None
    alone = claimed(ok(asks_alone(anna, chat, "Ist sie fertig?"))["task"])
    assert tool_dispatch.invoke(alone, "lumen_wait", dict(task=mine))["state"] == "failed"


def test_a_restart_in_the_middle_of_the_transcription_and_after_it_keeps_what_was_waited_for(monkeypatch, isolated_database, rust_server, media):
    made = waits(monkeypatch, media, [wav()])
    main, (task,) = made.main, made.ids
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()-interval '1 second' WHERE id=%s", (task,))
    native_worker.recover_expired()
    # The job goes on behind the restart, it has not ended: the run keeps waiting.
    assert row(task)["state"] == "queued" and tick() == {"stopped": 0, "continued": 0}
    assert row(main)["state"] == "waiting_approval"
    native_worker.execute(task, generation=row(task)["generation"])
    assert row(task)["state"] == "completed", row(task)["error"]
    assert tick() == {"stopped": 0, "continued": 1}
    # The server restarts under the run that went on: the next generation is still told what it waited for.
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',engine_session='ses_synthetic',lease_until=now()-interval '1 second',"
                   "engine_trace=engine_trace||'{\"resume\":{\"count\":0}}' WHERE id=%s", (main,))
    native_worker.recover_expired()
    assert (row(main)["state"], row(main)["generation"]) == ("queued", 3), row(main)["error"]
    proceed(main, 3)
    assert row(main)["state"] == "completed", row(main)["error"]
    assert "the server restarted" in made.seen[-1][1] and task in made.seen[-1][1], made.seen[-1][1]


def test_her_private_work_is_not_waited_for_where_a_project_reads(isolated_database, rust_server, media):
    from database import DataOwner

    anna, ben = person("Anna"), person("Ben")
    project = uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,title,owner_id) VALUES(%s,'Shared output',%s)", (project, anna.account["id"]))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project, ben.account["id"]))
    where = DataOwner(anna.account["id"], project)
    mine = str(running_task(anna.account, kind="transcription", state="failed", error="Kaputt.")["id"])
    ours = str(running_task(anna.account, kind="transcription", state="queued", data_owner=where)["id"])
    run = running_task(anna.account, data_owner=where)
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(run, "lumen_wait", dict(task=mine))
    assert "Kaputt" not in str(refused.value.detail), refused.value.detail
    assert awaits(run["id"]) is None
    # What belongs to the project itself can be waited for there.
    assert tool_dispatch.invoke(run, "lumen_wait", dict(task=ours))["state"] == "queued"
    assert awaits(run["id"]) == {"generation": 1, "tasks": [ours]}


def test_the_turn_after_her_yes_waits_for_what_the_card_started(monkeypatch, isolated_database, rust_server, media, people):
    from test_run_continuity import folder, keep

    anna, ben, _ = people
    file = recording(anna.client, wav())
    run = others_words_read(anna, ben)
    assert tool_dispatch.invoke(run, NAME, dict(file_id=file))["done"] is False
    step, = steps(anna, run)
    ended(run)
    assert decide(anna, step)["state"] == "done"
    [task] = [str(t["id"]) for t in transcriptions(anna)]
    with connection() as db:
        woken = db.execute("SELECT * FROM tasks WHERE parent_id=%s", (run["id"],)).fetchone()
    main = str(woken["id"])
    keep(folder(media, anna.account, main))
    seen = []

    def model(turn, context, check, progress):
        seen.append(turn["prompt"])
        if turn["generation"] == 1:
            value(call(turn["_native"], "lumen_wait", {"task": task}, 2))
        return "Fertig."

    monkeypatch.setattr(native_worker, "run", model)
    native_worker.execute(main)
    # The text of the wake names what her yes started, so the turn can wait for it.
    assert task in seen[0] and row(main)["state"] == "waiting_approval", row(main)["error"]
    native_worker.execute(task)
    assert tick() == {"stopped": 0, "continued": 1}
    proceed(main, 2)
    assert row(main)["state"] == "completed" and GOES_ON in seen[1], row(main)["error"]


def test_her_own_routine_transcribes_without_a_card_also_after_others_words(isolated_database, rust_server, media, people):
    """Like new files in her Drive (`only_adds`): her own routines and wakes; the files area on „Nur lesen“ still refuses, and
    reading a text aloud still waits for her."""
    from test_tool_rights import levels, routine_task

    anna, ben, _ = people
    file = recording(anna.client, wav())
    chat = group(anna, ben)
    ok(send(ben, chat, "Bitte schreib alles ab."))
    ok(anna.client.post(f"/api/chats/{chat}/read", json=dict(seq=10**12)))
    run = routine_task(anna.client, anna.account, asked=False, tools_enabled=True)
    tool_dispatch.invoke(run, "lumen_chat_read", dict(chat=chat))
    answer = tool_dispatch.invoke(run, NAME, dict(file_id=file))
    assert (answer.get("kind"), answer.get("state")) == ("transcription", "queued"), answer
    assert steps(anna, run) == [] and len(transcriptions(anna)) == 1
    assert tool_dispatch.invoke(run, "lumen_media_speak", dict(text="Hallo", language="de"))["done"] is False
    levels(anna.client, files="read")
    assert refusal(run, file)[0] == 403
    assert len(transcriptions(anna)) == 1


def test_two_restarts_before_the_run_begins_again_keep_the_wait(monkeypatch, isolated_database, rust_server, media):
    made = waits(monkeypatch, media, [wav()], parts=True)
    main, (task,), part = made.main, made.ids, made.part
    native_worker.execute(part)
    # The worker dies, and the next one after it has taken the run and before it has begun it.
    for generation in (2, 3):
        with connection() as db:
            db.execute("UPDATE tasks SET state='running',engine_session='ses_synthetic',lease_until=now()-interval '1 second',"
                       "engine_trace=engine_trace||'{\"resume\":{\"count\":0}}' WHERE id=%s", (main,))
        native_worker.recover_expired()
        assert (row(main)["state"], row(main)["generation"]) == ("queued", generation), row(main)["error"]
    native_worker.execute(main, generation=3)
    assert (row(main)["state"], len(made.seen)) == ("waiting_approval", 1), made.seen[-1][1]
    assert awaits(main) == {"generation": 3, "tasks": [task]}
    native_worker.execute(task)
    assert tick() == {"stopped": 0, "continued": 1}
    proceed(main, 4)
    assert row(main)["state"] == "completed", row(main)["error"]
    # The subtask that had ended before the restarts is told too.
    notice = made.seen[-1][1]
    assert task in notice and part in notice and "Teilergebnis" in notice, notice

"""`lumen_media_transcribe` in a run: a run with no device transcribes a recording its person may read.

Whether a run is bound to a device decides which session its tool call carries: bound to one it is that device's session and
holds the device's file-area grant (`audio_sources`), bound to none it is a worker session, which is no app session
(`file_read::authorize` turned it away). The person's own right to read the recording (`recording_owner`) holds in both, and
is all a Browser session is held to as well (`task_create::owner`)."""
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat_lumen import people, person  # noqa: F401
from test_desktop_audio import audio, scopes, upload  # noqa: F401  (fixture: the Audio Studio of a paired computer)
from test_held_changes import decide, ended, others_words_read, steps
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec_audio import media, recording, wav  # noqa: F401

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
    assert tool_dispatch.invoke(run, NAME, dict(file_id=foreign))["done"] is False
    step, = steps(anna, run)
    # Her card does not name a recording of Ben's: he never shared it, so only the id of her own call stands there.
    assert step["names"] == {}, step["names"]
    ended(run)
    done = decide(anna, step)
    assert (done["state"], done["error"]) == ("failed", "Datei nicht gefunden."), done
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

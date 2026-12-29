"""Her yes to a held change makes the change itself, once: the tool of the step runs as it would have run at once
(`rust/src/acts_tool.rs`). One recipe per tool the contract holds after others' words: the call, and what shows that the
tool did its work. Nothing is made while the step waits; after the yes the state differs, and a second yes makes nothing
more."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

import notification_fixtures as notifications
import tool_dispatch
from database import connection
from code_plans import node, plan
from native_worker import running_task
from test_chat_devices import phone_of, rights
from test_chat_lumen import people  # noqa: F401
from test_code_folder_triggers import folder, source, upload
from test_code_runtime_v3 import entry
from test_code_triggers_v3 import enable, test_saved
from test_held_changes import decide, ended, others_words_read, steps, stored_file
from test_project_checklist import task
from test_rust_task_audio import configured  # noqa: F401
from test_projects import collection


def allowed_once(anna, ben, name, arguments, seen):
    """The call waits after others' words and changes nothing; her yes makes the change once."""
    run = others_words_read(anna, ben)
    before = seen()
    held = tool_dispatch.invoke(run, name, arguments)
    assert held["done"] is False and "Not done yet" in held["status"], held
    step, = steps(anna, run)
    assert (step["kind"], step["state"], step["step"]["tool"]) == ("tool", "proposed", name)
    assert seen() == before, "a waiting step changes nothing"
    ended(run)
    done = decide(anna, step)
    assert done["state"] == "done", (done["state"], done["error"], done["result"])
    after = seen()
    assert after != before, f"{name}: her yes changed nothing"
    # Once: the same yes again is refused, and nothing is made twice.
    assert anna.client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True)).status_code == 409
    assert seen() == after
    return after


def count(sql, *values):
    with connection() as db:
        return db.execute(sql, values).fetchone()["n"]


def project_task(anna):
    project = collection(anna.client, "Haus")["id"]
    return project, task(anna.client, project)


def item_of(anna, project, item):
    return anna.client.get(f"/api/project-collections/{project}/tasks/{item['id']}").json()


def update(anna):
    project, item = project_task(anna)
    return dict(project_id=project, item_id=item["id"], revision=item["revision"], changes=dict(done=True)), lambda: item_of(anna, project, item)["done"]


def remind(anna):
    project, item = project_task(anna)
    due = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    return dict(project_id=project, item_id=item["id"], revision=item["revision"], due=due), lambda: item_of(anna, project, item)["reminder"] is not None


def archive(anna):
    project, item = project_task(anna)
    return dict(project_id=project, item_id=item["id"], revision=item["revision"], archived=True), lambda: item_of(anna, project, item)["archived"]


def action(anna):
    from test_project_checklist import edit

    project, item = project_task(anna)
    code = anna.client.post("/api/code-library", json=dict(kind="tool", title="Linked tool", definition=dict(prompt="Use the linked task."))).json()
    item = edit(anna.client, project, item, notes="Context", code_entry_id=code["id"], code_revision=code["revision"]).json()
    return (dict(project_id=project, item_id=item["id"], revision=item["revision"]),
            lambda: count("SELECT count(*) n FROM tasks WHERE actor_id=%s", anna.id))


def contact_archive(anna):
    made = anna.client.post("/api/inbox/contacts", json=dict(
        id=str(uuid4()), name="Mara Beispiel", email="mara@example.test", organization="", phone="", note="", favorite=False)).json()
    return (dict(contact_id=made["id"], revision=made["revision"]),
            lambda: count("SELECT count(*) n FROM inbox_contacts WHERE id=%s AND (payload->>'trashed')::boolean", made["id"]))


def notification_state(anna):
    with connection() as db:
        identity = notifications.publish(db, anna.id, anna.account["data_owner"], "Lies mich")
        revision = db.execute("SELECT state_revision FROM notifications WHERE id=%s", (identity,)).fetchone()["state_revision"]
    return (dict(identity=identity, revision=revision, read=True),
            lambda: count("SELECT count(*) n FROM notifications WHERE id=%s AND read", identity))


def automation(anna):
    target = folder(anna.client, "Beobachtet")
    sample = upload(anna.client, target)
    return entry(anna.client, plan(source(target, sample), node("save_note", "Aus dem Ordner")))


def code_start(anna):
    item = automation(anna)
    return (dict(entry_id=item["id"], revision=item["revision"], testing=True),
            lambda: count("SELECT count(*) n FROM code_block_runs WHERE entry_id=%s", item["id"]))


def code_activation(anna):
    item = automation(anna)
    test_saved(anna.client, item)
    base = f"/api/code-library/{item['id']}/block-trigger"
    row = anna.client.get(base).json()
    return (dict(entry_id=item["id"], revision=item["revision"], trigger_revision=row["revision"], enabled=True),
            lambda: anna.client.get(base).json()["enabled"])


def code_control(anna):
    item = automation(anna)
    runs = f"/api/code-library/{item['id']}/block-runs"
    run = anna.client.post(runs, json=dict(revision=item["revision"], testing=True, idempotency_key=uuid4().hex)).json()
    assert run["state"] == "running", run
    return (dict(entry_id=item["id"], run_id=run["id"], revision=run["revision"], action="pause"),
            lambda: next(row["state"] for row in anna.client.get(runs).json() if row["id"] == run["id"]))


def household(anna):
    identity = str(uuid4())
    entry = anna.client.put(f"/api/household/{identity}", json=dict(id=identity, title="Haftpflicht")).json()
    return (dict(entry=dict(id=identity, revision=entry["revision"], due="2027-03-31")),
            lambda: anna.client.get("/api/household").json()[0]["due"])


RECIPES = dict(
    lumen_household_save=household, lumen_project_task_update=update, lumen_project_task_remind=remind, lumen_project_task_archive=archive,
    lumen_project_task_action=action, lumen_inbox_contact_archive=contact_archive, lumen_notification_state=notification_state,
    lumen_code_start=code_start, lumen_code_activation=code_activation, lumen_code_control=code_control)


@pytest.mark.parametrize("name", sorted(RECIPES))
def test_her_yes_makes_the_change_of_the_tool_once(people, name):
    anna, ben, _ = people
    arguments, seen = RECIPES[name](anna)
    allowed_once(anna, ben, name, arguments, seen)


def test_a_run_of_her_phone_steers_an_automation_only_with_code(people):
    """The app asks her phone for Code as well as tasks before it stops a run of an automation: so does a run from there."""
    _, anna, identity = phone_of("Anna")
    arguments, seen = code_control(anna)
    rights(anna.client, identity, ["tasks"])
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(running_task(anna.account, identity), "lumen_code_control", arguments)
    assert (refused.value.status_code, refused.value.detail) == (403, "Code ist für dieses Gerät nicht freigegeben.")
    assert seen() == "running"
    rights(anna.client, identity, ["code", "tasks"])
    tool_dispatch.invoke(running_task(anna.account, identity), "lumen_code_control", arguments)
    assert seen() == "paused"


def speak(anna):
    return (dict(text="Guten Morgen", language="de"),
            lambda: count("SELECT count(*) n FROM tasks WHERE actor_id=%s AND kind='speech'", anna.account["id"]))


def test_her_yes_queues_the_speech_of_the_tool_once(people, configured):
    anna, ben, _ = people
    arguments, seen = speak(anna)
    allowed_once(anna, ben, "lumen_media_speak", arguments, seen)


def recording_of(person):
    from test_speech import wav

    return person.client.post("/api/media/recordings", params=dict(name="aufnahme.wav", request_id=str(uuid4())),
                              content=wav(), headers={"content-type": "audio/wav"}).json()["id"]


def test_her_yes_queues_the_transcription_of_her_recording_once(people, configured):
    anna, ben, _ = people
    allowed_once(anna, ben, "lumen_media_transcribe", dict(file_id=recording_of(anna)),
                 lambda: count("SELECT count(*) n FROM tasks WHERE actor_id=%s AND kind='transcription'", anna.account["id"]))


def test_a_foreign_recording_is_refused_before_asking_in_the_tools_own_words(people, configured):
    anna, ben, _ = people
    arguments = dict(file_id=recording_of(ben))
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(running_task(anna.account, tools_enabled=True), "lumen_media_transcribe", arguments)
    assert (refused.value.status_code, refused.value.detail) == (404, "Datei nicht gefunden.")
    run = others_words_read(anna, ben)
    def counts():
        return (count("SELECT count(*) n FROM notifications WHERE user_id=%s", anna.id),
                count("SELECT count(*) n FROM tasks WHERE actor_id=%s AND kind='transcription'", anna.id))

    before = counts()
    with pytest.raises(HTTPException) as held:
        tool_dispatch.invoke(run, "lumen_media_transcribe", arguments)
    assert (held.value.status_code, held.value.detail) == (404, refused.value.detail)
    assert not steps(anna, run) and counts() == before


def test_the_notice_of_a_held_change_names_the_tool_as_the_person_reads_it_in_any_state_and_language(people):
    """The bell (and what the app shows of the push) says the tool as the card does, its `label`, never `lumen_...`, whether the
    change waits, was made, was declined, was refused by the tool or was taken back, in German and on a phone in English."""
    anna, ben, _ = people
    file = stored_file(anna.account, "Alt.txt")
    run = others_words_read(anna, ben)
    for name, arguments in (
        ("lumen_drive_create_folder", dict(name="Wartet")),
        ("lumen_drive_create_folder", dict(name="Gemacht")),
        ("lumen_drive_create_folder", dict(name="Nein")),
        ("lumen_drive_edit", dict(id=str(file["id"]), revision=file["revision"], action="rename", name="neu.txt")),
        ("lumen_notes_create", dict(title="Zurück", body="x")),
    ):
        assert tool_dispatch.invoke(run, name, arguments)["done"] is False
    waits, made, declined, refused, note = steps(anna, run)
    ended(run)
    anna.client.patch(f"/api/files/{file['id']}", json=dict(revision=file["revision"], name="Eigen.txt", folder_id=None, trashed=False)).raise_for_status()
    assert decide(anna, made)["state"] == "done" and decide(anna, declined, False)["state"] == "declined"
    assert decide(anna, refused)["state"] == "failed" and decide(anna, note)["state"] == "done"
    assert anna.client.post(f"/api/acts/{note['id']}/undo", json={}).json()["state"] == "undone"
    with connection() as db:
        rows = db.execute("SELECT title,body,kind,origin::text o,source_key FROM notifications WHERE user_id=%s AND source_key LIKE 'act:%%'", (anna.id,)).fetchall()
    assert sorted(row["kind"] for row in rows) == ["decision", "problem", "result", "result", "result"], rows
    for row in rows:
        assert "lumen_" not in f"{row['title']} {row['body']} {row['o']}", row
    contract = json.loads((Path(__file__).resolve().parents[1] / "server/tool_contract.json").read_text(encoding="utf-8"))["tools"]
    english = json.loads((Path(__file__).resolve().parents[1] / "web/src/en.json").read_text(encoding="utf-8"))
    said = {row["source_key"]: row["title"] for row in rows}
    for step in (waits, made, declined, refused, note):
        label = contract[step["step"]["tool"]]["label"]
        assert said[f"act:{step['id']}"] == (f"Zurückgenommen: {label}" if step is note else label), (step["step"]["tool"], said)
    # The phone reads the same notices in English, the tool as the card says it there.
    phone = {"User-Agent": "LumenMobile/53 CFNetwork/1600 Darwin/25.0", "Accept-Language": "en-GB,en;q=0.9"}
    listed = anna.client.get("/api/notifications", headers=phone).json()["items"]
    titles = {f"act:{item['origin']['id']}": item["title"] for item in listed if item["origin"].get("kind") == "act"}
    assert set(titles) == set(said), titles
    for step in (waits, made, declined, refused, note):
        label = english[contract[step["step"]["tool"]]["label"]]
        assert titles[f"act:{step['id']}"] == (f"Taken back: {label}" if step is note else label), (step["step"]["tool"], titles)


def test_every_tool_a_run_can_hold_has_the_name_its_card_shows():
    """`held_area` of `rust/src/acts.rs` by its contract row: a held tool reaches the person on a card, which names it as she
    reads it (the `label` of its contract row, which the server says with the card), never as `lumen_...`. The tools of a
    device (`device_only`) are no tool of a run: they are never held and have no card."""
    root = Path(__file__).resolve().parents[1]
    tools = json.loads((root / "server/tool_contract.json").read_text(encoding="utf-8"))["tools"]
    areas = {"mail", "calendar", "tasks", "notes", "files", "household"}

    def held(spec):
        area = (spec.get("area") or spec.get("capability")) if spec.get("holds_after_foreign") is True else (
            spec.get("area") if spec.get("effect") == "changes" and spec.get("needs") is None else None)
        return area in areas and not spec.get("device_only")

    named = {name for name, spec in tools.items() if str(spec.get("label", "")).strip() and "lumen_" not in spec["label"]}
    holding = {name for name, spec in tools.items() if held(spec)}
    assert len(holding) >= 28, holding
    assert holding - named == set(), holding - named

"""Exercise the local part of a tool via the normal dispatcher with synthetic data."""
import ctypes
import os
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat_lumen import people  # noqa: F401
from test_inbox_tasks import inbox_target  # noqa: F401
from test_held_changes import decide, ended, others_words_read, steps

pytestmark = pytest.mark.usefixtures("isolated_database")


@contextmanager
def untouched_files(*roots):
    """Watch the fixture trees for opens, reads and modifications, even transient files."""
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    assert fd >= 0
    try:
        # Walk before watching so the test does not count its own directory reads.
        directories = [directory for root in roots for directory, _, _ in os.walk(root)]
        assert directories and all(root.is_dir() for root in roots)
        for directory in directories:
            assert libc.inotify_add_watch(fd, os.fsencode(directory), 0xFFF) >= 0
        yield
        with pytest.raises(BlockingIOError):
            os.read(fd, 65536)
    finally:
        os.close(fd)


def notices(who):
    with connection() as db:
        return db.execute("SELECT id FROM notifications WHERE user_id=%s ORDER BY id", (who.id,)).fetchall()


def refusal(who, run, name, args, status):
    """A direct call and the first step of a card give the model the same refusal."""
    with pytest.raises(HTTPException) as direct:
        tool_dispatch.invoke(running_task(who.account, tools_enabled=True), name, args)
    assert direct.value.status_code == status, direct.value.detail
    before = notices(who)
    with pytest.raises(HTTPException) as held:
        tool_dispatch.invoke(run, name, args)
    assert (held.value.status_code, held.value.detail) == (status, direct.value.detail)
    assert steps(who, run) == [] and notices(who) == before


def propose(who, run, name, args):
    held = tool_dispatch.invoke(run, name, args)
    step, = steps(who, run)
    assert step["id"] == held["act"] and step["state"] == "proposed"
    assert tool_dispatch.invoke(run, name, args)["act"] == held["act"]
    assert len(steps(who, run)) == 1
    ended(run)
    return step


@pytest.mark.parametrize("name,args,status", [
    ("lumen_notes_create", dict(title="Vorrat", body="Apfel", collection="Ordner/../Rest"), 422),
    ("lumen_bookmarks_save", dict(tiles=[dict(id=str(uuid4()), name="Weg")]), 404),
])
def test_invalid_note_or_bookmark_never_asks(people, name, args, status):
    anna, ben, _ = people
    refusal(anna, others_words_read(anna, ben), name, args, status)


def test_stale_mail_never_asks(people, monkeypatch, tmp_path):
    from test_step_rehearsal import example

    anna, ben, _ = people
    who, mail = example("lumen_inbox_organize", anna, ben, monkeypatch, tmp_path)
    args = dict(message_id=mail["message_id"], revision=mail["changes"]["revision"] + 1, action="read")
    refusal(who, others_words_read(who, ben), "lumen_inbox_change", args, 409)


def test_missing_task_never_asks(people):
    anna, ben, _ = people
    args = dict(id=str(uuid4()), revision=1, title="Erledigen")
    refusal(anna, others_words_read(anna, ben), "lumen_inbox_task_create", args, 404)


def test_new_task_touches_storage_only_after_permission(inbox_target, people):
    from test_step_rehearsal import observe, writes

    anna, ben, _ = people
    run = others_words_read(anna, ben)
    observe("inbox_tasks")
    with untouched_files(inbox_target[1]):
        step = propose(anna, run, "lumen_inbox_task_create", dict(title="Besuch", body="Montag"))
    assert writes() == (1, 0)
    assert decide(anna, step)["state"] == "done"
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM inbox_tasks WHERE state='ready' AND title='Besuch'").fetchone()["n"] == 1


def test_missing_pdf_never_asks(people):
    anna, ben, _ = people
    plan = dict(name="Abgabe.pdf", sources=[dict(id=str(uuid4()), revision=1)], pages=[dict(source=0, page=1)])
    refusal(anna, others_words_read(anna, ben), "lumen_drive_pdf_export", dict(plan=plan), 404)


def test_taken_copy_name_never_asks(people):
    from test_held_changes import stored_file

    anna, ben, _ = people
    file = stored_file(anna.account, "Brief.txt")
    args = dict(id=str(file["id"]), revision=file["revision"], name="Brief.txt")
    refusal(anna, others_words_read(anna, ben), "lumen_drive_copy", args, 409)


def test_stale_copy_never_asks(people):
    from test_held_changes import stored_file

    anna, ben, _ = people
    file = stored_file(anna.account, "Brief.txt")
    args = dict(id=str(file["id"]), revision=file["revision"] + 1, name="Kopie.txt")
    refusal(anna, others_words_read(anna, ben), "lumen_drive_copy", args, 409)


@pytest.mark.parametrize("tool,field", [
    ("lumen_code_start", "revision"),
    ("lumen_code_control", "revision"),
    ("lumen_code_activation", "trigger_revision"),
])
def test_stale_automation_changes_never_ask(people, tool, field):
    from test_held_after_yes import RECIPES

    anna, ben, _ = people
    args, seen = RECIPES[tool](anna)
    before = seen()
    args[field] += 1
    refusal(anna, others_words_read(anna, ben), tool, args, 409)
    assert seen() == before


@pytest.mark.parametrize("case", ["untested", "open", "running", "eleventh", "project"])
def test_refused_automation_never_asks(people, case):
    from test_held_after_yes import automation, test_saved

    anna, ben, _ = people
    item = automation(anna)
    base = f"/api/code-library/{item['id']}"
    start = dict(revision=item["revision"], testing=True)
    if case == "open":
        test_saved(anna.client, item)
    if case != "untested":
        for _ in range(10 if case in ("eleventh", "project") else 1):
            run = anna.client.post(base + "/block-runs", json=dict(start, idempotency_key=uuid4().hex)).json()
            assert run["state"] == "running", run
    if case == "running":
        tool = "lumen_code_control"
        args = dict(entry_id=item["id"], run_id=run["id"], revision=run["revision"], action="resume")
    elif case == "project":
        from test_held_after_yes import project_task
        from test_project_checklist import edit

        project, task = project_task(anna)
        linked = edit(anna.client, project, task, code_entry_id=item["id"], code_revision=item["revision"]).json()
        tool = "lumen_project_task_action"
        args = dict(project_id=project, item_id=linked["id"], revision=linked["revision"])
    elif case == "eleventh":
        tool = "lumen_code_start"
        args = dict(start, entry_id=item["id"])
    else:
        tool = "lumen_code_activation"
        trigger = anna.client.get(base + "/block-trigger").json()
        args = dict(entry_id=item["id"], revision=item["revision"], trigger_revision=trigger["revision"], enabled=True)
    refusal(anna, others_words_read(anna, ben), tool, args, 409)


def test_missing_automation_never_asks(people):
    anna, ben, _ = people
    args = dict(entry_id=str(uuid4()), revision=1, testing=True)
    refusal(anna, others_words_read(anna, ben), "lumen_code_start", args, 404)


def test_stale_project_action_never_asks(people):
    from test_held_after_yes import action

    anna, ben, _ = people
    args, _ = action(anna)
    args["revision"] += 1
    refusal(anna, others_words_read(anna, ben), "lumen_project_task_action", args, 409)


def test_an_absent_draft_is_checked_again_when_an_earlier_step_is_pending(people):
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    args = dict(id=str(uuid4()), revision=1, subject="Später")
    refusal(anna, run, "lumen_inbox_draft_edit", args, 404)
    tool_dispatch.invoke(run, "lumen_notes_create", dict(title="Vorgang", body="Lesen"))
    assert tool_dispatch.invoke(run, "lumen_inbox_draft_edit", args)["done"] is False
    first, later = steps(anna, run)
    ended(run)
    assert decide(anna, first)["state"] == "done"
    result = decide(anna, later)
    assert (result["state"], result["error"]) == ("failed", "Entwurf nicht gefunden.")


def test_undo_never_asks_to_overwrite_a_newer_note(people):
    from test_handles import made_note

    anna, ben, _ = people
    _, earlier = made_note(anna.client, anna.account)
    note, = anna.client.get("/api/documents", params=dict(kind="note")).json()
    anna.client.patch("/api/documents/" + note["id"], json=dict(
        revision=note["revision"], title="Neuer", body="Eigen")).raise_for_status()
    refusal(anna, others_words_read(anna, ben), "lumen_code_control", dict(step=str(earlier), action="undo"), 409)

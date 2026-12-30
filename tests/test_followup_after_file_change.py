"""A conversation goes on when a file it read only changed: Lumen changed it with her yes, or she saved a new version.

S14, run 12 on the test server (2026-12-30): Lumen read a file in Drive, held its change to it, she allowed it, the file was
saved as asked – and the turn her yes woke failed with „Eine Quelle … gelöscht, geändert oder Lumen entzogen“, because the
version it had read was no longer the current one. A note that only changed ends nothing either (`test_followup_after_take_back`).
What is in the bin or no longer shown to her still ends it."""
import pytest

import native_worker
import tool_dispatch
from native_worker import running_task
from test_auth import account  # noqa: F401
from test_chat_lumen import person
from test_file_transfer import upload
from test_followup_after_take_back import GONE, asks, state, turns
from test_held_changes import decide, ended, steps
from test_rust_api import rust_server as rust_server  # noqa: F401

BEFORE, AFTER = b"Treffpunkt: Nord\n", b"Treffpunkt: Sued\n"


def read_file(anna):
    """A turn that read her file in its second version."""
    old = upload(anna.client, "treff.txt", BEFORE, "text/plain")
    new = upload(anna.client, "treff.txt", AFTER, "text/plain", replaces=old, revision=1)
    run = running_task(anna.account, tools_enabled=True)
    assert "Sued" in str(tool_dispatch.invoke(run, "lumen_files_read", {"id": new}))
    return run, old, new


def binned(client, name="treff.txt"):
    row, = [row for row in client.get("/api/files").json() if row["name"] == name]
    client.patch(f"/api/files/{row['id']}", json=dict(name=name, revision=row["revision"], trashed=True)).raise_for_status()


def test_the_turn_her_yes_to_a_file_change_wakes_goes_on(isolated_database, rust_server, monkeypatch):
    anna = person("Anna")
    run, old, new = read_file(anna)
    assert tool_dispatch.invoke(run, "lumen_drive_update", dict(id=new, revision=1, version=old))["done"] is False
    step, = steps(anna, run)
    ended(run)
    assert decide(anna, step)["state"] == "done"
    woken, = [row for row in turns(run) if row["id"] != run["id"]]
    monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: check() or "Ist geändert.")
    native_worker.execute(str(woken["id"]))
    after = state(woken["id"])
    assert after["state"] == "completed", after


def test_her_next_question_after_she_saved_a_new_version_goes_on(isolated_database, rust_server, monkeypatch):
    anna = person("Anna")
    run, _, new = read_file(anna)
    upload(anna.client, "treff.txt", b"Treffpunkt: West\n", "text/plain", replaces=new, revision=1)
    ended(run)
    task, asked = asks(anna, run["id"], monkeypatch)
    assert task["state"] == "completed" and len(asked) == 1, task


@pytest.mark.parametrize("changed", [False, True], ids=["as read", "after a newer version"])
def test_a_file_she_puts_in_the_bin_still_ends_it(changed, isolated_database, rust_server, monkeypatch):
    anna = person("Anna")
    run, _, new = read_file(anna)
    if changed:
        upload(anna.client, "treff.txt", b"Treffpunkt: West\n", "text/plain", replaces=new, revision=1)
    ended(run)
    binned(anna.client)
    task, asked = asks(anna, run["id"], monkeypatch)
    assert (task["state"], task["error"], asked) == ("failed", GONE, []), task

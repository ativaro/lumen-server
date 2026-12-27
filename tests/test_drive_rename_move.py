"""Renaming and moving files and folders in the Drive, with what the card says and who may allow it.

These go through the debug entry `tool-dispatch`, which a packaged program does not have: the release chain runs
`test_rust_tools.py` against the finished image, so they stay out of that file."""

import pytest
from fastapi import HTTPException

import tool_dispatch
from database import connection
from native_worker import running_task
from test_account_sync import share
from test_auth import account
from test_chat import ok
from test_chat_lumen import people  # noqa: F401
from test_drive_sharing import create, grant
from test_held_changes import decide, ended, others_words_read, steps


def made(client, name, parent=None):
    return ok(client.post("/api/file-folders", json={"name": name, "parent_id": parent}))


def folder_row(identity):
    with connection() as db:
        return db.execute("SELECT name,parent_id::text parent,trashed,revision FROM file_folders WHERE id=%s", (identity,)).fetchone()


def folder_edit(task, folder, action, revision=None, **change):
    return tool_dispatch.invoke(task, "lumen_drive_edit", dict(kind="folder", id=folder["id"], action=action,
                                                              revision=revision or folder["revision"], **change))


def no(task, folder, action, **change):
    with pytest.raises(HTTPException) as error:
        folder_edit(task, folder, action, **change)
    return error.value.status_code, error.value.detail


def test_lumen_renames_and_moves_a_folder_and_it_stays_where_it_was(isolated_database):
    client, user = account()
    other, _ = account()
    papers, money = made(client, "Unterlagen"), made(client, "Finanzen")
    taxes = made(client, "Steuern", papers["id"])
    inner = made(client, "2025", taxes["id"])
    task = running_task(user, tools_enabled=True)
    [seen] = [row for row in tool_dispatch.invoke(task, "lumen_drive_folders", {}) if row["id"] == taxes["id"]]
    renamed = folder_edit(task, seen, "rename", name="Steuern 2026")
    assert (renamed["name"], renamed["parent_id"], renamed["revision"]) == ("Steuern 2026", papers["id"], seen["revision"] + 1)
    assert "data_owner" not in renamed, renamed
    moved = folder_edit(task, renamed, "move", folder_id=money["id"])
    assert (moved["name"], moved["parent_id"]) == ("Steuern 2026", money["id"]), moved
    # The run goes on after it changed what it had listed.
    assert tool_dispatch.invoke(task, "lumen_drive_folders", {})
    for target in (taxes, inner):
        assert no(task, moved, "move", folder_id=target["id"]) == (409, "Ordner dürfen keinen Kreis bilden.")
    foreign = made(other, "Fremd")
    assert no(task, foreign, "rename", name="Meins")[0] == 404 and folder_row(foreign["id"])["name"] == "Fremd"
    assert no(task, moved, "move", folder_id=foreign["id"])[0] == 409
    assert folder_row(taxes["id"])["parent"] == money["id"]
    # A folder in the bin is renamed there; renaming it does not take it out.
    with connection() as db:
        db.execute("UPDATE file_folders SET trashed=true WHERE id=%s", (inner["id"],))
    folder_edit(task, inner, "rename", name="2024")
    assert folder_row(inner["id"])["trashed"] and folder_row(inner["id"])["name"] == "2024"


@pytest.mark.parametrize("held", ["share", "project"])
@pytest.mark.parametrize("role", ["reader", "editor"])
def test_a_folder_of_somebody_else_is_changed_only_as_on_her_click(people, held, role):
    """A folder she was given and a folder of a shared project: same refusal or same change as the click in Drive."""
    anna, ben, _ = people

    def given(name):
        row = made(anna.client, name)
        if held == "share":
            grant(anna.client, row, ben.account, "folder", role=role)
        else:
            owner = share(anna.account, ben.account, role)
            with connection() as db:
                db.execute("UPDATE file_folders SET data_owner=%s WHERE id=%s", (owner, row["id"]))
        return row

    clicked, tooled = given("klick"), given("werkzeug")
    click = ben.client.patch(f"/api/file-folders/{clicked['id']}",
                             json={"name": "klick neu", "parent_id": None, "revision": clicked["revision"]})
    task = running_task(ben.account, tools_enabled=True)
    if click.status_code != 200:
        assert no(task, tooled, "rename", name="werkzeug neu")[0] == click.status_code, click.text
    else:
        folder_edit(task, tooled, "rename", name="werkzeug neu")
    assert (folder_row(tooled["id"])["name"] == "werkzeug neu") == (folder_row(clicked["id"])["name"] == "klick neu") == (role == "editor")


def test_after_others_words_a_card_names_the_folder_and_where_it_goes(people):
    anna, ben, _ = people
    taxes, money = made(anna.client, "Steuern 2026"), made(anna.client, "Finanzen")
    task = others_words_read(anna, ben)
    held = folder_edit(task, taxes, "move", folder_id=money["id"])
    assert held["done"] is False and folder_row(taxes["id"])["parent"] is None, held
    [card] = steps(anna, task)
    assert card["names"] == {taxes["id"]: "Steuern 2026", money["id"]: "Finanzen"}, card
    assert card["area"] == "files" and card["label"] == "Datei oder Ordner ändern", card
    ended(task)
    assert decide(anna, card)["state"] == "done" and folder_row(taxes["id"])["parent"] == money["id"]


def test_a_photo_folder_stays_closed_to_a_phone_without_photos_as_on_her_click(monkeypatch, tmp_path, isolated_database):
    from code_fixtures import credential
    from database import DataOwner
    from test_photos import upload

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    photo = upload(owner, DataOwner(user["id"]), "Private.png")
    with connection() as db:
        folder = db.execute("SELECT d.id::text id,d.name,d.revision FROM files f JOIN file_folders d ON d.id=f.folder_id "
                            "WHERE f.id=%s", (photo["id"],)).fetchone()
    mobile, profile, _ = credential((owner, user), "mobile", ["tasks", "drive", "artifacts"])
    click = mobile.patch(f"/api/file-folders/{folder['id']}",
                         json={"name": "Umbenannt", "parent_id": None, "revision": folder["revision"]})
    assert click.status_code == 403, click.text
    task = running_task(user, profile["device_id"], tools_enabled=True)
    assert no(task, folder, "rename", name="Umbenannt") == (403, click.json()["detail"])
    assert folder_row(folder["id"])["name"] == folder["name"]


def file_row(identity):
    with connection() as db:
        return db.execute("SELECT name,folder_id::text folder FROM files WHERE id=%s", (str(identity),)).fetchone()


def file_edit(task, file, action, **change):
    return tool_dispatch.invoke(task, "lumen_drive_edit", dict(id=str(file["id"]), revision=file["revision"], action=action, **change))


def test_a_rename_and_a_move_on_one_card_are_both_taken(people):
    anna, ben, _ = people
    money, taxes = made(anna.client, "Finanzen"), made(anna.client, "Steuern")
    letter = create(anna.account, "Brief.txt")
    task = others_words_read(anna, ben)
    # Two calls on what the run saw: the second names the old name again, as a model does.
    folder_edit(task, taxes, "rename", name="Steuern 2026")
    folder_edit(task, taxes, "move", folder_id=money["id"], name="Steuern")
    file_edit(task, letter, "move", folder_id=money["id"])
    file_edit(task, letter, "rename", name="Brief 2.txt", folder_id=None)
    ended(task)
    cards = steps(anna, task)
    assert [decide(anna, card)["state"] for card in cards] == ["done"] * 4, steps(anna, task)
    assert (folder_row(taxes["id"])["name"], folder_row(taxes["id"])["parent"]) == ("Steuern 2026", money["id"])
    assert (file_row(letter["id"])["name"], file_row(letter["id"])["folder"]) == ("Brief 2.txt", money["id"])
    # A rename and a move have no way back, and no card offers one.
    assert not any(card["can_undo"] for card in steps(anna, task))


@pytest.mark.parametrize("action", ["rename", "move"])
def test_one_call_renames_and_moves(isolated_database, action):
    client, user = account()
    money, taxes = made(client, "Finanzen"), made(client, "Steuern")
    letter = create(user, "Brief.txt")
    task = running_task(user, tools_enabled=True)
    folder_edit(task, taxes, action, name="Steuern 2026", folder_id=money["id"])
    file_edit(task, letter, action, name="Brief 2.txt", folder_id=money["id"])
    assert (folder_row(taxes["id"])["name"], folder_row(taxes["id"])["parent"]) == ("Steuern 2026", money["id"])
    assert (file_row(letter["id"])["name"], file_row(letter["id"])["folder"]) == ("Brief 2.txt", money["id"])


def test_a_rename_with_an_empty_folder_field_stays_where_it_was(isolated_database):
    client, user = account()
    money = made(client, "Finanzen")
    taxes = made(client, "Steuern", money["id"])
    task = running_task(user, tools_enabled=True)
    renamed = folder_edit(task, taxes, "rename", name="Steuern 2026", folder_id=None)
    assert renamed["parent_id"] == money["id"], renamed
    # To the root it goes with a move.
    assert folder_edit(task, renamed, "move", folder_id=None)["parent_id"] is None

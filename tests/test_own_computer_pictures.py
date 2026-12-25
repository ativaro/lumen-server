"""`lumen_files_read` with `path`: a picture on Lumen's computer (`rust/src/document_tool.rs`), shown like one in
Drive by the same reader and with the rights of the computer itself."""
import base64
import io
import json
from uuid import uuid4

from fastapi import HTTPException
import pytest
from PIL import Image

import native_worker
import tool_dispatch
from code_plans import node, plan
from database import connection
from rust_tool_fixture import drive_tools as drive_tools
from test_auth import account
from test_code_runtime_v3 import advance, start as start_flow
from test_own_computer import ONLINE, chat, computer as computer, read, routine, use


def picture(kind, size=(40, 20)):
    held = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(held, kind)
    return held.getvalue()


def write(task, name, data):
    made = use(task, f"echo {base64.b64encode(data).decode()} | base64 -d > {name}")
    assert made["exit_code"] == 0, made


def look(task, path, **arguments):
    return tool_dispatch.invoke(task, "lumen_files_read", dict(path=path, **arguments))


def refused(task, arguments, *statuses):
    with pytest.raises(HTTPException) as no:
        tool_dispatch.invoke(task, "lumen_files_read", arguments)
    assert no.value.status_code in statuses, (arguments, no.value.status_code, no.value.detail)
    return no.value.detail


def test_a_picture_on_the_computer_is_looked_at_like_one_in_drive(computer, isolated_database):
    client, user = account()
    task = chat(user)
    write(task, "chart.png", picture("PNG"))
    seen = look(task, "chart.png")
    assert seen["_image"]["mime_type"] == "image/jpeg", seen
    assert base64.b64decode(seen["_image"]["data"]).startswith(b"\xff\xd8")
    assert seen["blocks"] == [{"location": {"page": 1}, "method": "image", "width": 40, "height": 20}]
    # The model gets the picture itself, and what it reads there is not marked as hers.
    answer = tool_dispatch.call(task, "lumen_files_read", {"path": "chart.png"}, 1)
    assert [part["type"] for part in answer["content"]] == ["text", "image"], answer
    assert "own:read" not in tool_dispatch.recorded(task, "lumen_files_read")
    # Also a JPEG in the folder that stays, in a routine and for a subtask of the conversation.
    write(task, "~/.lumen-keep/kept.jpg", picture("JPEG"))
    assert look(routine(client, user), "~/.lumen-keep/kept.jpg")["_image"]["mime_type"] == "image/jpeg"
    part = native_worker.running_task(user, delegated_by=task["id"], delegated_generation=task["generation"],
                                      watched=False, tools_enabled=True)
    assert look(part, "chart.png")["_image"]
    # A large picture is made small for the model, as one from Drive is.
    write(task, "large.png", picture("PNG", (3000, 1500)))
    assert look(task, "large.png")["blocks"][0]["width"] == 1600


def test_only_a_png_or_jpg_is_shown_and_only_as_a_picture(computer, isolated_database):
    _, user = account()
    task = chat(user)
    write(task, "chart.png", picture("PNG"))
    write(task, "scan.png", b"%PDF-1.7\n%synthetic\n")
    write(task, "note.jpg", b"plain text")
    assert use(task, "ln -s chart.png link.png; ln -s /etc/passwd out.png")["exit_code"] == 0
    for path in ("scan.png", "note.jpg"):
        assert "PNG" in refused(task, {"path": path}, 422)
    for path in ("link.png", "out.png", "missing.png", "/etc/passwd", "../jobs"):
        refused(task, {"path": path}, 404, 409)
    for more in ({"page": 2}, {"offset": 5}, {"revision": 1}, {"id": str(uuid4())}):
        refused(task, {"path": "chart.png", **more}, 422)
    refused(task, {}, 422)
    # page=1 means the picture, as in Drive.
    assert look(task, "chart.png", page=1)["_image"]


def test_a_path_reaches_no_further_than_the_computer_itself(computer, isolated_database):
    client, user = account()
    first = chat(user)
    write(first, "chart.png", picture("PNG"))
    write(first, "~/.lumen-keep/kept.png", picture("PNG"))
    # Another conversation has its own folder, another person her own one that stays.
    refused(chat(user), {"path": "chart.png"}, 404, 409)
    _, stranger = account()
    refused(chat(stranger), {"path": "~/.lumen-keep/kept.png"}, 404, 409)
    refused(chat(stranger), {"path": str(computer.folder((str(user["id"]), str(first["conversation_id"]))) / "box/chart.png")}, 404, 409)
    # A step saved as „only read" reads files and has no computer: nor does a path reach it.
    flow = plan({"kind": "text", "text": "Pruefen"}, node("agent", "Pruefe das Bild."))
    saved = client.post("/api/code-library", json={"kind": "automation", "title": "Probe",
                        "definition": {"assistant_policy": "read", "flow": json.dumps(flow)}})
    saved.raise_for_status()
    url, run, _ = start_flow(client, saved.json(), False)
    run = advance(client, url, advance(client, url, run))
    with connection() as db:
        reading = db.execute("""UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes'
                                WHERE id=%s RETURNING *""", (run["value"]["steps"][run["cursor"]]["task_id"],)).fetchone()
    names = {tool["name"] for tool in tool_dispatch.catalogue(reading)}
    assert "lumen_files_read" in names and "lumen_computer_status" not in names, names
    assert "Lumen-Inhalte" in refused(reading, {"path": "~/.lumen-keep/kept.png"}, 403)


def test_a_shared_project_is_no_way_to_the_computer_or_its_pictures(computer, isolated_database):
    from test_project_chat import setup, start

    client, owner, project, _ = setup()
    write(chat(owner), "~/.lumen-keep/kept.png", picture("PNG"))
    _, member = account()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project["id"], member["id"]))
    # A conversation about the project has no computer, so no path reaches it either, for the owner too.
    task = start(client, project).json()["task"]
    with connection() as db:
        about = db.execute("""UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes'
                              WHERE id=%s RETURNING *""", (task["id"],)).fetchone()
    # A run that a member started with the owner's rights (a button in a shared Bestand) has none of it.
    started = chat(owner)
    with connection() as db:
        db.execute("UPDATE tasks SET initiator_id=%s WHERE id=%s", (member["id"], started["id"]))
    for run in (about, started):
        names = {tool["name"] for tool in tool_dispatch.catalogue(run)}
        assert not {"lumen_computer_run", "lumen_computer_status", "lumen_files_read"} & names, names
        refused(run, {"path": "~/.lumen-keep/kept.png"}, 403, 503)


def test_without_a_task_there_is_no_picture_from_the_computer(isolated_database):
    import paired_mcp

    client, _ = account()
    device = client.post("/api/devices", json={"name": "Reader", "capabilities": ["tasks", "artifacts"]}).json()
    token = paired_mcp.caller.set(paired_mcp.token_user(device["token"]))
    try:
        with pytest.raises(HTTPException) as no:
            paired_mcp.lumen_server_read("lumen_files_read", {"path": "chart.png"})
        assert no.value.status_code == 403 and "Auftrag" in no.value.detail, no.value.detail
    finally:
        paired_mcp.caller.reset(token)


def test_looking_at_a_picture_on_the_computer_counts_like_the_output_of_a_command(computer, isolated_database):
    # `lumen_files_read` shows the person's content (`reads_private`), but with a path only what Lumen made on its own
    # computer: a run nobody watches keeps its network then, and loses it as ever once it has read something of hers.
    client, user = account()
    run = routine(client, user)
    write(run, "chart.png", picture("PNG"))
    assert use(run, ONLINE)["output"] == "network\n"
    look(run, "chart.png")
    assert use(run, ONLINE)["output"] == "network\n"
    read(run, "lumen_notes_read")
    assert "PermissionError" in use(run, ONLINE)["output"]

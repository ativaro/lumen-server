"""Drive discovery can lead to bounded document reads without attachment UI workarounds."""

from rust_tool_fixture import document_invoke, persist_document_task, document_barrier as document_barrier
from server.data_ownership import DataOwner

import json
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from server import assistant_tools as tools
from server.db import connection
from server.engine import cipher
from server.files import immutable_file
from test_auth import account
from rust_tool_fixture import drive_tools as drive_tools, running as drive_task, invoke as drive_invoke
from test_assistant_tools import task_for
from test_native_tools import running, rpc
from test_project_sync import paired


@pytest.fixture(autouse=True)
def drive_storage(isolated_database, monkeypatch, tmp_path):
    root = tmp_path / "drive"
    root.mkdir()
    (root / ".lumen-storage").write_text("synthetic-drive")
    monkeypatch.setenv(
        "LUMEN_STORAGE_ROOTS", json.dumps({"synthetic-drive": dict(path=str(root), marker="synthetic-drive")})
    )
    with connection() as db:
        db.execute(
            "INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES('synthetic-drive','Synthetic Drive','filesystem',%s,now(),0,0)",
            (cipher().encrypt(b'{"root":"synthetic-drive"}').decode(),),
        )
        db.execute(
            "INSERT INTO storage_classes VALUES('data','synthetic-drive'),('app_data','synthetic-drive') ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id"
        )
    return root


def pdf():
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=100)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 15 60 Td (Synthetic Drive evidence 37) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def stored(user, name="Generic evidence.pdf", data=None, *, owner=None, **kwargs):
    return immutable_file(
        uuid4(),
        owner or DataOwner(user['id']),
        user,
        name,
        pdf() if data is None else data,
        mime="application/pdf" if data is None else "text/plain",
        **kwargs,
    )


def test_found_pdf_is_readable_without_attaching_it(drive_tools):
    client, user = account()
    file = stored(user)
    task = drive_task(client, user)
    found = drive_invoke(task, "lumen_drive_search", {"query": "evidence"})
    assert [row["id"] for row in found] == [str(file["id"])]
    result = document_invoke(task, "lumen_files_read", {"id": str(file["id"])}, uuid4())
    assert "Page 1" in result["text"] and "Synthetic Drive evidence 37" in result["text"]
    assert result["evidence"]["file_id"] == str(file["id"])
    assert result["evidence"]["version"] == file["version"] and result["evidence"]["sha256"] == file["sha256"]
    assert result["open_url"] == found[0]["open_url"]
    assert task["attachments"] == [], "Reading must not forge a user attachment"


@pytest.mark.parametrize("revocation", ["drive", "artifacts", "file"])
def test_desktop_mcp_and_server_tools_read_same_pdf_and_recheck_access(revocation):
    from server import mcp
    from server.devices import token_user

    client, user = account()
    other, foreign = account()
    file, hidden = stored(user), stored(foreign)
    capabilities = ["tasks", "artifacts", "drive"]
    device = client.post("/api/devices", json={"name": "Parity fixture", "capabilities": capabilities}).json()
    task = dict(task_for(user), tool_device_id=device["id"])
    args = {"id": str(file["id"])}
    token = mcp.caller.set(token_user(device["token"]))
    try:
        assert "lumen_files_read" in {row["name"] for row in mcp.lumen_server_tools()}
        expected = document_invoke(task, "lumen_files_read", args, uuid4())
        assert mcp.lumen_server_read("lumen_files_read", args)["result"] == expected
        assert "Synthetic Drive evidence 37" in expected["text"]
        with pytest.raises(HTTPException):
            mcp.lumen_server_read("lumen_files_read", {"id": str(hidden["id"])})
        if revocation == "file":
            client.patch("/api/files/" + str(file["id"]), json=dict(name=file["name"], revision=file["revision"], trashed=True)).raise_for_status()
        else:
            client.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": [c for c in capabilities if c != revocation]}).raise_for_status()
        for read in (lambda: document_invoke(task, "lumen_files_read", args, uuid4()),
                     lambda: mcp.lumen_server_read("lumen_files_read", args)):
            with pytest.raises(HTTPException):
                read()
    finally:
        mcp.caller.reset(token)


def test_large_text_continuation_keeps_version_and_checks_current_access():
    _, user = account()
    text = 'First source section\n' + 'é🦊 details\n' * 9000 + 'LAST_SOURCE_LINE'
    file = stored(user, name='Long source.txt', data=text.encode())
    task = task_for(user)
    first = document_invoke(task, 'lumen_files_read', {'id':str(file['id'])}, uuid4())
    assert first['truncated'] and first['next_offset'] == len(first['text'])
    assert first['revision'] == file['version'] and 'LAST_SOURCE_LINE' not in first['text']
    args = dict(id=str(file['id']), offset=first['next_offset'], revision=first['revision'])
    second = document_invoke(task, 'lumen_files_read', args, uuid4())
    assert first['text'] + second['text'] == text and second['next_offset'] is None
    assert second['evidence']['offset'] == args['offset']
    with pytest.raises(HTTPException) as error:
        document_invoke(task, 'lumen_files_read', {k:v for k,v in args.items() if k!='revision'}, uuid4())
    assert error.value.status_code == 422
    with connection() as db:
        db.execute('UPDATE files SET version=version+1 WHERE id=%s', (file['id'],))
    with pytest.raises(HTTPException) as error:
        document_invoke(task, 'lumen_files_read', args, uuid4())
    assert error.value.status_code == 409
    with connection() as db:
        db.execute("UPDATE files SET purpose='context' WHERE id=%s", (file['id'],))
    with pytest.raises(HTTPException):
        document_invoke(task, 'lumen_files_read', args, uuid4())


@pytest.mark.parametrize("blocked", ["foreign", "internal", "trashed", "old"])
def test_discovered_or_guessed_ids_do_not_bypass_current_drive_access(blocked):
    _, user = account()
    _, foreign = account()
    file = stored(
        foreign if blocked == "foreign" else user, purpose="context" if blocked == "internal" else "user"
    )
    if blocked in ("trashed", "old"):
        with connection() as db:
            db.execute(
                "UPDATE files SET "
                + ("trashed=true" if blocked == "trashed" else "current=false")
                + " WHERE id=%s",
                (file["id"],),
            )
    with pytest.raises(HTTPException):
        document_invoke(task_for(user), "lumen_files_read", {"id": str(file["id"])}, uuid4())


def test_private_drive_read_cannot_expand_the_conversation_audience():
    from test_account_assistant_context import legacy_content

    _, user = account()
    _, reader = account()
    shared, _ = legacy_content(user, reader)
    file = stored(user)
    task = task_for(user)
    task["data_owner"] = shared
    with connection() as db:
        # The native tool judges the stored task: the conversation really lives in the shared destination.
        db.execute("UPDATE tasks SET data_owner=%s WHERE id=%s", (shared, task["id"]))
    with pytest.raises(HTTPException) as error:
        document_invoke(task, "lumen_files_read", {"id": str(file["id"])}, uuid4())
    assert error.value.status_code == 403


def test_explicit_attachment_keeps_selected_history_and_copy_semantics():
    _, user = account()
    file = stored(user, name="Explicit.txt", data=b"Original explicitly selected text")
    task = task_for(user)
    with connection() as db:
        db.execute("UPDATE files SET current=false WHERE id=%s", (file["id"],))
    task["attachments"] = [dict(id=str(file["id"]), kind="file", revision=file["version"], mode="reference")]
    assert (
        document_invoke(task, "lumen_files_read", {"id": str(file["id"])}, uuid4())["text"]
        == "Original explicitly selected text"
    )
    task["attachments"] = [
        dict(
            id=str(file["id"]),
            kind="file",
            revision=1,
            mode="copy",
            title="Explicit copy",
            text="User-confirmed snapshot",
        )
    ]
    assert document_invoke(task, "lumen_files_read", {"id": str(file["id"])}, uuid4()) == dict(
        title="Explicit copy", text="User-confirmed snapshot"
    )


def test_desktop_artifacts_grant_alone_cannot_read_unattached_drive_file():
    client, user = account()
    _, device = paired(client, ["artifacts", "tasks"])
    file = stored(user)
    task = task_for(user)
    task["tool_device_id"] = device["id"]
    with pytest.raises(HTTPException) as error:
        document_invoke(task, "lumen_files_read", {"id": str(file["id"])}, uuid4())
    assert error.value.status_code == 403


def test_desktop_explicit_attachment_keeps_artifacts_grant_without_drive():
    client, user = account()
    _, device = paired(client, ["artifacts", "tasks"])
    file = stored(user)
    task = running(client, user)
    task["tool_device_id"] = device["id"]
    task["attachments"] = [dict(id=str(file["id"]), kind="file", revision=file["version"], mode="reference")]
    persist_document_task(task)
    result = tools.execute(task, "lumen_files_read", {"id": str(file["id"])}, uuid4(), lambda: None)
    assert "Synthetic Drive evidence 37" in result.get("text", "")
    assert tools.history(task)[0]["state"] == "completed"
    with connection(user["id"]) as db:
        tools.validate_reads(db, task, [task["id"]])


@pytest.mark.parametrize("reuse", ["history", "validate_reads"])
def test_desktop_drive_grant_revocation_blocks_cached_current_file_results(reuse):
    client, user = account()
    _, device = paired(client, ["artifacts", "drive", "tasks"])
    file = stored(user)
    task = running(client, user)
    task["tool_device_id"] = device["id"]
    persist_document_task(task)
    result = tools.execute(task, "lumen_files_read", {"id": str(file["id"])}, uuid4(), lambda: None)
    assert "Synthetic Drive evidence 37" in result.get("text", "")
    assert tools.history(task)[0]["state"] == "completed"
    with connection(user["id"]) as db:
        tools.validate_reads(db, task, [task["id"]])
    response = client.put(
        f"/api/devices/{device['id']}/permissions", json={"capabilities": ["artifacts", "tasks"]}
    )
    assert response.status_code == 200, response.text
    with pytest.raises(HTTPException) as error:
        if reuse == "history":
            tools.history(task)
        else:
            with connection(user["id"]) as db:
                tools.validate_reads(db, task, [task["id"]])
    assert error.value.status_code == 403


@pytest.mark.parametrize("change", ["trashed", "replaced", "internal", "revoked"])
def test_tool_history_rechecks_current_drive_permission_before_reuse(change):
    client, user = account()
    if change == "revoked":
        from test_account_assistant_context import legacy_content

        _, owner = account()
        shared, _ = legacy_content(owner, user)
        file = stored(owner,owner=shared)
    else:
        file = stored(user)
    task = running(client, user)
    persist_document_task(task)
    result = tools.execute(task, "lumen_files_read", {"id": str(file["id"])}, uuid4(), lambda: None)
    assert "Synthetic Drive evidence 37" in result.get("text", "")
    assert tools.history(task)[0]["state"] == "completed"
    with connection() as db:
        if change == "revoked":
            db.execute("DELETE FROM project_collection_members WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s", (shared, user["id"]))
        else:
            db.execute(
                "UPDATE files SET "
                + {"trashed": "trashed=true", "replaced": "current=false", "internal": "purpose='context'"}[
                    change
                ]
                + " WHERE id=%s",
                (file["id"],),
            )
    with pytest.raises(HTTPException):
        tools.history(task)


def test_native_mcp_exposes_and_executes_the_same_pdf_reader():
    from server import native_tools

    client, user = account()
    file = stored(user)
    task = running(client, user)
    with native_tools.binding(task, lambda: None) as native:
        names = {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        assert "lumen_files_read" in names
        result = rpc(
            native, "tools/call", dict(name="lumen_files_read", arguments={"id": str(file["id"])}), 2
        ).json()["result"]
        assert not result.get("isError"), result
        assert "Synthetic Drive evidence 37" in json.loads(result["content"][0]["text"])["text"]


def test_full_bounded_text_result_is_not_silently_cut_to_the_metadata_budget():
    client, user = account()
    text = "Synthetic text line.\n" * 1000 + "Last line evidence"
    file = stored(user, name="Long.txt", data=text.encode())
    task = running(client, user)
    persist_document_task(task)
    result = tools.execute(task, "lumen_files_read", {"id": str(file["id"])}, uuid4(), lambda: None)
    assert result["text"] == text and not result.get("truncated")


def changed_during_read(task, file, barrier, change):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep
    started, release = barrier
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(document_invoke, task, "lumen_files_read", {"id": str(file["id"])})
        try:
            deadline = monotonic()+8
            while not started.exists():
                assert monotonic()<deadline and not future.done()
                sleep(.01)
            change()
        finally:
            release.write_text("release")
        return future.result(timeout=10)


def test_access_change_during_extraction_withholds_the_result(document_barrier):
    _, user = account()
    file = stored(user)
    def changed():
        with connection() as db:
            db.execute("UPDATE files SET purpose='context' WHERE id=%s", (file["id"],))
    with pytest.raises(HTTPException):
        changed_during_read(task_for(user), file, document_barrier, changed)


def test_desktop_drive_revocation_during_extraction_withholds_the_result(document_barrier):
    client, user = account()
    _, device = paired(client, ["artifacts", "drive", "tasks"])
    file = stored(user)
    task = task_for(user)
    task["tool_device_id"] = device["id"]
    def changed():
        response = client.put(f"/api/devices/{device['id']}/permissions", json={"capabilities": ["artifacts", "tasks"]})
        assert response.status_code == 200, response.text
    with pytest.raises(HTTPException) as error:
        changed_during_read(task, file, document_barrier, changed)
    assert error.value.status_code == 403


def test_missing_optional_store_fails_without_local_fallback(drive_storage):
    _, user = account()
    file = stored(user)
    (drive_storage / ".lumen-storage").unlink()
    with pytest.raises(HTTPException) as error:
        document_invoke(task_for(user), "lumen_files_read", {"id": str(file["id"])}, uuid4())
    assert error.value.status_code == 503


def test_project_chat_cannot_expand_to_global_drive_reader():
    _, user = account()
    file = stored(user)
    task = task_for(user)
    task["_project_chat"] = {"project_id": str(uuid4())}
    with pytest.raises(HTTPException) as error:
        document_invoke(task, "lumen_files_read", {"id": str(file["id"])}, uuid4())
    assert error.value.status_code == 403 and "Projektkontext" in error.value.detail

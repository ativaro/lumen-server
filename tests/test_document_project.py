"""Real project source and MCP boundaries, including cached reads and page pixels."""

from uuid import uuid4
from io import BytesIO
import json

import pytest
from fastapi import HTTPException

from server import assistant_tools as tools, native_tools, resource_text
from server.db import connection
from server.files import immutable_file
from test_auth import account
from test_native_tools import rpc
from test_project_collections import create
from test_project_chat import start, raw
from test_resource_text import pdf


def test_page_pixels_are_delivered_as_a_real_mcp_image():
    result = resource_text.read_portion(BytesIO(pdf()), "pdf", page=1)
    blocks = native_tools.source_content("lumen_project_source_read", result)
    assert [block.type for block in blocks] == ["text", "image"]
    assert blocks[1].model_dump(by_alias=True)["mimeType"] == "image/jpeg"
    assert "_image" not in json.loads(blocks[0].text)
    assert result["blocks"][0]["location"] == {"page": 1}
    with pytest.raises(HTTPException):
        resource_text.read_portion(BytesIO(pdf()), "pdf", page=2)


def test_long_note_and_conversation_sources_are_paginated_without_changing_copy_budget(isolated_database):
    from server.context import ContextRef, read, prepare

    client, user = account()
    body = "Start\n" + "x" * 130000 + "\nLast note line"
    note = client.post("/api/documents", json=dict(title="Long source", body=body, ai_allowed=True)).json()
    ref = dict(id=note["id"], kind="note", revision=note["revision"], mode="reference")
    with connection(user["id"]) as db:
        assert read(db, ref, metadata_only=True)["text"] == ""
        chunks = [read(db, ref, offset=offset)["text"] for offset in (0, 60000, 120000)]
        assert "".join(chunks) == body
        with pytest.raises(HTTPException):
            prepare(db, [ContextRef(**{**ref, "mode": "copy"})])
    response = client.post("/api/tasks", json=dict(prompt="Earlier question", idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text
    with connection() as db:
        source = db.execute(
            "UPDATE tasks SET state='completed',result=%s WHERE id=%s RETURNING *",
            (body, response.json()["id"]),
        ).fetchone()
    turn = dict(id=source["id"], kind="conversation", revision=source["context_revision"], mode="reference")
    with connection(user["id"]) as db:
        assert read(db, turn, metadata_only=True)["text"] == ""
        chunks = [read(db, turn, offset=offset) for offset in (0, 60000, 120000)]
        assert "".join(chunk["text"] for chunk in chunks).endswith("Last note line")
        assert len({chunk["evidence"]["sha256"] for chunk in chunks}) == 1


def test_five_pdfs_and_note_are_read_inside_project_with_native_page_images(
    isolated_database, monkeypatch, tmp_path
):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    project = create(client, "Synthetic document project")
    files = []
    root = "/api/project-collections/" + project["id"]
    for index in range(5):
        file = immutable_file(
            uuid4(),
            user["data_owner"],
            user,
            f"Certificate-{index}.pdf",
            pdf(f"Certificate {index} amount CHF {100 + index}.50"),
            "application/pdf",
        )
        files.append(file)
        linked = client.post(
            root + "/links", json=dict(revision=project["revision"], kind="file", resource_id=str(file["id"]))
        )
        assert linked.status_code == 200, linked.text
        project = linked.json()
    note = client.post(
        "/api/documents", json=dict(title="Supplement", body="Synthetic project supplement.", ai_allowed=True)
    ).json()
    linked = client.post(
        root + "/links", json=dict(revision=project["revision"], kind="note", resource_id=note["id"])
    )
    assert linked.status_code == 200, linked.text
    project = linked.json()
    response = start(client, project, "Summarize every source with citations.")
    assert response.status_code == 200, response.text
    task = raw(response.json()["task"]["id"])
    inventory = tools.invoke(task, "lumen_project_read", dict(project_id=project["id"]), uuid4())
    assert len(inventory["sources"]) == 6
    for source in inventory["sources"]:
        args = {key: source[key] for key in ("id", "kind", "revision")}
        result = tools.invoke(task, "lumen_project_source_read", args, uuid4())
        assert result["next_offset"] is None if source["kind"] == "file" else "supplement" in result["text"]
        if source["kind"] == "file":
            assert "Certificate" in result["text"] and result["coverage"]["pages"] == 1
            assert result["blocks"][0]["location"] == dict(page=1)
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '120 seconds' WHERE id=%s RETURNING *",
            (task["id"],),
        ).fetchone()
    first = next(source for source in inventory["sources"] if source["kind"] == "file")
    args = {key: first[key] for key in ("id", "kind", "revision")}
    with native_tools.binding(task, lambda: None) as native:
        # More than twelve read calls must not cut off a complete multi-source summary.
        for identity in range(1, 14):
            result = rpc(
                native, "tools/call", dict(name="lumen_project_source_read", arguments=args), identity
            ).json()["result"]
            assert not result.get("isError"), result
        image = rpc(
            native, "tools/call", dict(name="lumen_project_source_read", arguments={**args, "page": 1}), 14
        ).json()["result"]
        assert not image.get("isError") and any(block["type"] == "image" for block in image["content"])
    monkeypatch.setattr(
        resource_text, "read_portion", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("cache miss"))
    )
    assert "Certificate" in tools.invoke(task, "lumen_project_source_read", args, uuid4())["text"]
    with connection() as db:
        db.execute(
            "DELETE FROM project_collection_links WHERE project_id=%s AND kind='file' AND resource_id=%s",
            (project["id"], first["id"]),
        )
    with pytest.raises(HTTPException):
        tools.invoke(task, "lumen_project_source_read", args, uuid4())
    stranger, _ = account()
    denied = stranger.post("/api/context/preview", json={**args, "mode": "reference"})
    assert denied.status_code in (403, 404)

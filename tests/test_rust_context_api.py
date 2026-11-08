"""Context picker/preview blackbox parity and concrete source grants."""

from uuid import uuid4
from pathlib import Path
import sys

import pytest

from server.db import connection
from server.data_ownership import DataOwner
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from test_mobile_scopes import paired_mobile
from test_mobile_context_picker import grants, file, note


@pytest.fixture(autouse=True)
def reader_paths(monkeypatch, tmp_path):
    python = str(Path(sys.prefix) / "bin/python")
    worker = tmp_path / "reader.py"
    original = Path(__file__).parents[1] / "server/resource_portion_worker.py"
    worker.write_text("import runpy\nrunpy.run_path(" + repr(str(original)) + ", run_name='__main__')\n")
    monkeypatch.setattr(sys, "executable", python)
    monkeypatch.setenv("LUMEN_READER_PYTHON", python)
    monkeypatch.setenv("LUMEN_READER_WORKER", str(worker))
    return worker


def request(client, owner, ref, operation="preview", **params):
    return client.post("/api/context/" + operation, headers=auth(owner), json=ref, params=params)


@pytest.mark.parametrize("kind", ["note", "file", "conversation"])
def test_native_preview_capability_revisions_and_ownership(rust_server, kind):
    owner, user = account()
    stranger, _ = account()
    if kind == "note":
        ref = note(owner)
    elif kind == "file":
        ref = file(owner)
    else:
        task = owner.post(
            "/api/tasks", json=dict(prompt="Original question", idempotency_key=str(uuid4()))
        ).json()
        with connection(user["id"]) as db:
            row = db.execute(
                "UPDATE tasks SET state='completed',result='Original answer' WHERE id=%s RETURNING context_revision",
                (task["id"],),
            ).fetchone()
        ref = dict(id=task["id"], kind="conversation", revision=row["context_revision"], mode="reference")
    for operation in ("preview", "capability"):
        expected = owner.post("/api/context/" + operation, json=ref)
        actual = request(rust_server, owner, ref, operation)
        assert actual.status_code == expected.status_code == 200, actual.text
        assert actual.json() == expected.json()
        assert request(rust_server, stranger, ref, operation).status_code == 404
        assert (
            request(rust_server, owner, {**ref, "revision": ref["revision"] + 1}, operation).status_code
            == 409
        )
    if kind == "note":
        with connection(user["id"]) as db:
            db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (ref["id"],))
        assert request(rust_server, owner, ref).status_code == 403


def test_native_context_preview_pages_large_note_without_copying_it(rust_server):
    owner, _ = account()
    text = "A" * 60000 + "B" * 20000
    item = owner.post("/api/documents", json=dict(title="Long context", body=text, ai_allowed=True)).json()
    ref = dict(id=item["id"], kind="note", revision=item["revision"], mode="copy")
    first = request(rust_server, owner, ref).json()
    second = request(rust_server, owner, ref, offset=first["next_offset"]).json()
    assert first["text"] + second["text"] == text and second["next_offset"] is None
    huge = request(rust_server, owner, ref, offset=10**10)
    assert huge.status_code == 200 and huge.json()["text"] == ""


def test_native_picker_pages_and_searches_metadata_only(rust_server):
    owner, user = account()
    for index in range(103):
        owner.post(
            "/api/documents", json=dict(title=f"Page {index:03}", body="Private body", ai_allowed=True)
        ).raise_for_status()
    first = rust_server.get("/api/context/sources", headers=auth(owner)).json()
    second = rust_server.get(
        "/api/context/sources", headers=auth(owner), params={"offset": first["next_offset"]}
    ).json()
    assert len(first["items"]) == 100 and len(second["items"]) == 3 and second["next_offset"] is None
    assert len({r["id"] for r in first["items"] + second["items"]}) == 103
    assert "Private body" not in str(first)
    query = rust_server.get(
        "/api/context/sources", headers=auth(owner), params={"query": "Page 001", "kind": "note"}
    )
    assert query.status_code == 200 and [r["title"] for r in query.json()["items"]] == ["Page 001"]
    assert (
        rust_server.get("/api/context/sources", headers=auth(owner), params={"query": "%"}).json()["items"]
        == []
    )


def test_native_mobile_picker_uses_independent_notes_drive_and_photo_grants(rust_server):
    from test_photos import configure

    owner, user, mobile, device = paired_mobile()
    document, ordinary, photo = note(owner), file(owner), file(owner, "Photo.txt")
    folder = configure(owner, DataOwner(user["id"]))
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (folder, photo["id"]))
    for areas, visible in [
        (["tasks"], set()),
        (["tasks", "notes", "drive"], {document["id"], ordinary["id"]}),
        (["tasks", "photos"], {photo["id"]}),
    ]:
        grants(owner, device, areas)
        response = rust_server.get("/api/context/sources", headers=auth(mobile))
        assert response.status_code == 200, response.text
        assert {r["id"] for r in response.json()["items"]} == visible
        for ref in (document, ordinary, photo):
            result = request(rust_server, mobile, ref)
            assert result.status_code == (200 if ref["id"] in visible else 403), result.text
    grants(owner, device, ["notes", "drive", "photos"])
    assert rust_server.get("/api/context/sources", headers=auth(mobile)).status_code == 403


def test_native_code_picker_and_preview_keep_original_device_authority(rust_server):
    from test_desktop_code_delegation import environment

    owner, user, device, native, code, actor = environment(
        ("code", "tasks", "memory", "notes", "drive", "artifacts")
    )
    ref = note(owner)
    response = request(rust_server, code, ref)
    assert response.status_code == 200 and response.json()["text"] == "Note content", response.text
    listing = rust_server.get("/api/context/sources", headers=auth(code))
    assert listing.status_code == 200 and ref["id"] in {r["id"] for r in listing.json()["items"]}
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert request(rust_server, code, ref).status_code == 401


def test_native_folder_sources_keep_revision_recursion_and_owner(rust_server):
    owner, user = account()
    other, _ = account()
    parent, child = uuid4(), uuid4()
    source = file(owner)
    with connection() as db:
        db.execute(
            "INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,'Selected')",
            (parent, DataOwner(user["id"])),
        )
        db.execute(
            "INSERT INTO file_folders(id,data_owner,name,parent_id) VALUES(%s,%s,'Child',%s)",
            (child, DataOwner(user["id"]), parent),
        )
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (child, source["id"]))
        revision = db.execute("SELECT revision FROM file_folders WHERE id=%s", (parent,)).fetchone()[
            "revision"
        ]
    path = f"/api/context/folders/{parent}/sources"
    reply = rust_server.get(path, headers=auth(owner), params={"revision": revision})
    assert reply.status_code == 200, reply.text
    assert [row["id"] for row in reply.json()["items"]] == [source["id"]]
    assert "text" not in reply.json()["items"][0]
    assert rust_server.get(path, headers=auth(other), params={"revision": revision}).status_code == 404
    assert rust_server.get(path, headers=auth(owner), params={"revision": revision + 1}).status_code == 409


def test_native_mobile_artifacts_require_their_own_area(rust_server):
    owner, user, mobile, device = paired_mobile()
    source = file(owner, "Result.txt")
    task = owner.post("/api/tasks", json=dict(prompt="Synthetic result", idempotency_key=str(uuid4()))).json()
    with connection() as db:
        db.execute("UPDATE files SET purpose='task_result' WHERE id=%s", (source["id"],))
        db.execute(
            "UPDATE tasks SET state='completed',result='Selected source',artifact_id=%s WHERE id=%s",
            (source["id"], task["id"]),
        )
    grants(owner, device, ["tasks", "drive"])
    assert request(rust_server, mobile, source, "capability").status_code == 403
    grants(owner, device, ["tasks", "artifacts"])
    reply = request(rust_server, mobile, source)
    assert reply.status_code == 200 and reply.json()["text"] == "Selected source", reply.text


def test_native_source_revoke_during_decode_has_no_result(rust_server, reader_paths):
    import time
    from concurrent.futures import ThreadPoolExecutor

    owner, user, mobile, device = paired_mobile()
    source = file(owner, "Slow.txt")
    grants(owner, device, ["tasks", "drive"])
    marker = reader_paths.with_name("started")
    reader_paths.write_text(
        "from pathlib import Path\nimport time\nPath("
        + repr(str(marker))
        + ").touch()\ntime.sleep(.8)\n"
        + reader_paths.read_text()
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(request, rust_server, mobile, source)
        deadline = time.monotonic() + 3
        while not marker.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        grants(owner, device, ["tasks"])
        reply = future.result(timeout=3)
    assert reply.status_code == 403 and "Selected source" not in reply.text


@pytest.mark.parametrize(
    "module_name,case",
    [
        (
            "test_mobile_context_picker",
            "test_picker_and_explicit_reads_use_notes_drive_and_photos_grants_without_code",
        ),
        ("test_mobile_context_picker", "test_artifacts_are_not_granted_by_tasks_or_drive"),
        (
            "test_mobile_context_picker",
            "test_picker_rejects_old_revisions_ai_denied_notes_and_foreign_conversations",
        ),
        (
            "test_desktop_code_sources",
            "test_note_picker_capability_preview_and_real_tool_execution_share_one_reference",
        ),
        (
            "test_desktop_code_sources",
            "test_missing_source_grant_hides_names_and_rejects_guessed_ids_before_preview",
        ),
        ("test_desktop_code_sources", "test_foreign_account_sources_never_expose_property_metadata"),
        ("test_desktop_code_sources", "test_note_consent_and_revision_remain_live_after_selection"),
        (
            "test_desktop_code_sources",
            "test_revoked_and_regranted_picker_device_does_not_revive_selected_tool",
        ),
        (
            "test_desktop_code_sources",
            "test_drive_and_photos_names_need_their_own_grants_in_addition_to_artifacts",
        ),
        (
            "test_desktop_code_sources",
            "test_selected_file_is_read_by_tool_and_automation_and_revocation_blocks_the_worker",
        ),
    ],
)
def test_existing_context_user_flow_uses_native_endpoints(module_name, case, monkeypatch, tmp_path, request, isolated_database):
    import importlib
    import inspect
    from fastapi.testclient import TestClient

    original = TestClient.request
    native = None
    routed = []

    def route(self, method, url, **kwargs):
        nonlocal native
        if not str(url).startswith("/api/context/"):
            return original(self, method, url, **kwargs)
        # The scenario configures its own object directory before its first context request.
        if native is None:
            native = request.getfixturevalue("rust_server")
        headers = dict(self.headers)
        if self.cookies.get("lumen_session"):
            headers["Cookie"] = "lumen_session=" + self.cookies.get("lumen_session")
        headers.update(kwargs.get("headers") or {})
        values = {
            key: kwargs[key] for key in ("json", "params", "content", "data") if kwargs.get(key) is not None
        }
        routed.append(str(url))
        return native.request(method, str(url), headers=headers, **values)

    monkeypatch.setattr(TestClient, "request", route)
    function = getattr(importlib.import_module(module_name), case)
    values = {"monkeypatch": monkeypatch, "tmp_path": tmp_path}
    function(**{name: values[name] for name in inspect.signature(function).parameters})
    assert routed

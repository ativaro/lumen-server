"""Real receipt storage and scoped decryption; remote IO remains synthetic."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from server import remote_mcp, remote_mcp_receipts as receipts
from server.db import connection
from test_native_tools import running
from test_remote_mcp import isolated as isolated, setup, save, HEADER, URL
from test_vault_mcp_transport import Harness, content


def prepared():
    client, user, body = setup()
    save(client, body)
    task = running(client, user)
    ref = remote_mcp.configuration(task)["refs"][0]
    return client, user, task, ref


def call(identity=7, name="documents.create"):
    return dict(jsonrpc="2.0", id=identity, method="tools/call",
                params=dict(name=name, arguments={"private_argument": "argument-not-in-receipt"}))


def stored(task):
    with connection(task["actor_id"]) as db:
        return db.execute("SELECT * FROM assistant_tool_calls WHERE task_id=%s ORDER BY created", (task["id"],)).fetchall()


def test_committed_before_io_encrypted_result_scoped_read_and_no_duplicate():
    client, _, task, ref = prepared()
    tracker = receipts.start(task, ref, call())
    before = stored(task)[0]
    assert before["state"] == "started" and not receipts.public(before)["uncertain"]
    assert before["arguments"] == {} and before["result"] is None
    with pytest.raises(HTTPException, match="409"):
        receipts.start(task, ref, call())
    tracker.accept(dict(jsonrpc="2.0", id=7, result={"content": [{"type": "text", "text": "Created object 932"}],
                     "structuredContent": {"data": {"id": "932", "title": "Private receipt title"},
                                           "headers": {"Authorization": HEADER}, "access_token": "unrelated-token"}}))
    row = stored(task)[0]
    assert row["state"] == "completed" and row["finished"]
    assert "Created object 932" not in json.dumps(row["result"]) and "Private receipt title" not in json.dumps(row["result"])
    assert HEADER not in json.dumps(row["result"]) and URL not in json.dumps(row["result"])
    assert "content_cipher" not in receipts.public_receipt(row)
    assert receipts.public(row)["name"].endswith("_documents.create")
    with connection(task["actor_id"]) as db:
        value = receipts.result(db, task, row)
    assert value["content"]["structuredContent"] == {"data": {"id": "932", "title": "Private receipt title"}}
    assert value["untrusted_source"] is True
    with pytest.raises(HTTPException):
        receipts.start(task, ref, call())
    client.delete("/api/services/" + ref["id"]).raise_for_status()
    with connection(task["actor_id"]) as db, pytest.raises(HTTPException):
        receipts.result(db, task, row)


@pytest.mark.parametrize("loss", ["generation", "user", "device"])
def test_decryption_rechecks_current_generation_identity_and_device(loss):
    client, user, task, ref = prepared()
    tracker = receipts.start(task, ref, call())
    tracker.accept(dict(jsonrpc="2.0", id=7, result={"content": [{"type": "text", "text": "private"}]}))
    row = stored(task)[0]
    with connection() as db:
        if loss == "generation":
            db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
        elif loss == "user":
            task = {**task, "actor_id": uuid4()}
        else:
            device = client.post("/api/devices", json=dict(name="Receipt fixture", capabilities=["tasks", "services"])).json()
            db.execute("UPDATE tasks SET tool_device_id=%s WHERE id=%s", (device["id"], task["id"]))
            task = {**task, "tool_device_id": device["id"]}
            db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    with connection(user["id"]) as db, pytest.raises(HTTPException):
        receipts.result(db, task, row)


def test_uncertain_call_is_durable_and_blocks_new_rpc_id_and_new_generation():
    _, _, task, ref = prepared()
    tracker = receipts.start(task, ref, call())
    tracker.accept(dict(jsonrpc="2.0", id=8, result={"content": []}))
    tracker.finish()
    row = stored(task)[0]
    assert row["state"] == "failed" and row["result"] == {"status": "uncertain", "uncertain": True}
    with pytest.raises(HTTPException):
        receipts.start(task, ref, call(identity=9))
    with connection() as db:
        task = db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s RETURNING *", (task["id"],)).fetchone()
    with pytest.raises(HTTPException):
        receipts.start(task, ref, call(identity=10))


def test_request_fingerprint_canonicalizes_arguments_and_allows_inspection():
    _, _, task, ref = prepared()
    first = call()
    first["params"]["arguments"] = {"folder": "private-folder", "record": {"b": 2, "a": 1}}
    receipts.start(task, ref, first).finish()
    reordered = call(identity=8)
    reordered["params"]["arguments"] = {"record": {"a": 1, "b": 2}, "folder": "private-folder"}
    with pytest.raises(HTTPException):
        receipts.start(task, ref, reordered)
    inspect = receipts.start(task, ref, call(identity=9, name="documents.status"))
    inspect.accept(dict(jsonrpc="2.0", id=9, result={"content": []}))
    assert stored(task)[1]["result"]["status"] == "success"
    assert "private-folder" not in str(stored(task))


def test_rpc_id_cannot_be_reused_but_string_and_integer_ids_are_distinct():
    _, _, task, ref = prepared()
    tracker = receipts.start(task, ref, call())
    tracker.accept(dict(jsonrpc="2.0", id=7, result={"content": []}))
    with pytest.raises(HTTPException):
        receipts.start(task, ref, call(name="documents.status"))
    other = receipts.start(task, ref, call(identity="7", name="documents.status"))
    other.accept(dict(jsonrpc="2.0", id="7", result={"content": []}))
    assert stored(task)[1]["state"] == "completed"


@pytest.mark.parametrize("body", [{"content": ["not-a-content-block"]},
                                 {"content": [{"type": "text", "text": 4}]},
                                 {"content": [], "isError": "false"}, {"structuredContent": "invalid"}])
def test_malformed_matching_result_never_proves_success(body):
    _, _, task, ref = prepared()
    tracker = receipts.start(task, ref, call())
    tracker.accept(dict(jsonrpc="2.0", id=7, result=body))
    tracker.finish()
    assert stored(task)[0]["result"] == {"status": "uncertain", "uncertain": True}


def test_bounded_text_retains_explicit_truncation_and_excludes_media():
    _, _, task, ref = prepared()
    tracker = receipts.start(task, ref, call())
    tracker.accept(dict(jsonrpc="2.0", id=7, result={"content": [
        {"type": "text", "text": "ä" * 100000}, {"type": "image", "data": "binary-not-saved", "mimeType": "image/png"},
        {"type": "resource", "resource": {"uri": "file:///record", "blob": "blob-not-saved"}},
        {"type": "resource_link", "uri": "data:image/png;base64,not-saved", "name": "Image"}]}))
    row = stored(task)[0]
    assert row["result"]["truncated"] and row["result"]["omitted"] == 3
    with connection(task["actor_id"]) as db:
        value = receipts.result(db, task, row)
    assert len(json.dumps(value["content"], ensure_ascii=False).encode()) <= receipts.CONTENT_LIMIT
    assert "not-saved" not in str(value)


def test_conversation_tool_reads_result_without_creating_plaintext_second_copy():
    from server import assistant_tools
    _, _, task, ref = prepared()
    tracker = receipts.start(task, ref, call())
    tracker.accept(dict(jsonrpc="2.0", id=7, result={"content": [{"type": "text", "text": "Unique private object ref 932"}]}))
    remote_row = stored(task)[0]
    value = assistant_tools.execute(task, "lumen_conversation_read", dict(view="call", id=str(remote_row["id"])), uuid4(), lambda: None)
    assert "Unique private object ref 932" in value["text"]
    rows = stored(task)
    assert len(rows) == 2
    assert all("Unique private object ref 932" not in json.dumps(row["result"]) for row in rows)
    with connection(task["actor_id"]) as db:
        db.execute("UPDATE service_access SET revoked=true WHERE id=%s", (ref["id"],))
    with connection(task["actor_id"]) as db, pytest.raises(HTTPException):
        assistant_tools.validate_reads(db, task, [task["id"]])


@pytest.mark.parametrize("mode", ["json", "sse", "sse_truncated", "sse_secret", "rpc_error", "rpc_rejected",
                                 "tool_error", "wrong_id", "disconnect", "secret", "accepted", "http_error", "duplicate"])
def test_transport_tracks_actual_json_and_sse_outcome_without_replay(monkeypatch, mode):
    _, _, task, ref = prepared()
    h = Harness(monkeypatch)
    body = dict(jsonrpc="2.0", id=7, result={"content": [{"type": "text", "text": "Object 932"}]})
    if mode == "rpc_error":
        body = dict(jsonrpc="2.0", id=7, error={"code": -32000, "message": "private-error-text"})
    elif mode == "rpc_rejected":
        body = dict(jsonrpc="2.0", id=7, error={"code": -32602, "message": "private-error-text"})
    elif mode == "tool_error":
        body["result"]["isError"] = True
    elif mode == "wrong_id":
        body["id"] = 8
    elif mode in ("secret", "sse_secret"):
        body["result"]["content"][0]["text"] = "server-only"
    def upstream(request):
        assert stored(task)[0]["state"] == "started"
        assert request.headers["authorization"] == "Bearer server-only"
        if mode == "disconnect":
            raise httpx.ReadError("private-transport-error")
        if mode in ("accepted", "http_error"):
            return h.response(chunks=[], status=202 if mode == "accepted" else 500)
        if mode == "duplicate":
            return h.response(chunks=[b'{"jsonrpc":"2.0","id":7,"id":8,"result":{"content":[]}}'])
        if mode.startswith("sse"):
            raw = b"data: " + json.dumps(body).encode() + b"\r\n\r\n"
            if mode == "sse_truncated":
                raw = raw[:-3]
            return h.response(media="text/event-stream", chunks=[raw[:10], raw[10:]])
        return h.response(body)
    h.handler = upstream
    async def run():
        response = await h.relay(request=h.request(body=json.dumps(call()).encode()),
                                 receipt=lambda payload: receipts.start(task, ref, payload))
        return await content(response)
    value = asyncio.run(run())
    row = stored(task)[0]
    expected = "error" if mode in ("rpc_error", "rpc_rejected", "tool_error") else "success" if mode in ("json", "sse") else "uncertain"
    assert row["result"]["status"] == expected
    assert "private-transport-error" not in str(row) and "private-error-text" not in str(row)
    assert b"server-only" not in value
    if expected == "uncertain" or mode in ("rpc_error", "tool_error"):
        assert row["result"]["uncertain"]
        asyncio.run(run())
        assert len(h.calls) == 1

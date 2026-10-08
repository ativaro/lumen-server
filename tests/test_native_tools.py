"""Real MCP HTTP boundary and existing application approvals; no model mock claimed as inference."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from test_auth import account
from server import assistant_tools, native_tools
from server.db import connection


def running(client, user):
    result = client.post(
        "/api/tasks",
        json=dict(workspace_id=str(user["workspace_id"]), prompt="Memory test", idempotency_key=str(uuid4())),
    ).json()
    with connection() as db:
        return db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
            (result["id"],),
        ).fetchone()


def rpc(native, method, params=None, identity=1, token=None):
    return httpx.post(
        native["url"],
        headers={
            "Authorization": "Bearer " + (native["token"] if token is None else token),
            "Accept": "application/json, text/event-stream",
        },
        json=dict(
            jsonrpc="2.0", id=identity, method=method, **({"params": params} if params is not None else {})
        ),
    )


def memory(client, user, body="Prefer the bus", confirmed=True):
    result = client.post(
        "/api/documents",
        json=dict(
            workspace_id=str(user["workspace_id"]),
            kind="memory",
            title="Travel preference",
            body=body,
            confirmed=confirmed,
        ),
    )
    result.raise_for_status()
    return result.json()


def test_native_binding_retries_scope_approval_and_new_read(isolated_database):
    client, user = account()
    other, stranger = account()
    old = memory(client, user)
    foreign = memory(other, stranger, "Foreign memory")
    memory(client, user, "Unconfirmed memory", False)
    task = running(client, user)
    with native_tools.binding(task, lambda: None) as native:
        task["workspace_id"] = stranger["workspace_id"]  # Binding owns an immutable task snapshot.
        assert rpc(native, "tools/list", token="wrong").status_code == 401
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        assert {r["name"] for r in listing} == native_tools.NAMES
        result = rpc(
            native, "tools/call", dict(name="lumen_memory_list", arguments={"query": "Travel"}), 2
        ).json()["result"]
        rows = json.loads(result["content"][0]["text"])
        assert [r["id"] for r in rows] == [old["id"]]
        injected = rpc(
            native,
            "tools/call",
            dict(name="lumen_memory_list", arguments={"workspace_id": str(stranger["workspace_id"])}),
            20,
        ).json()["result"]
        assert injected["isError"]
        args = dict(id=old["id"], revision=old["revision"], title=old["title"], body="Prefer the train")
        response = rpc(native, "tools/call", dict(name="lumen_memory_propose", arguments=args), 3).json()[
            "result"
        ]
        assert not response.get("isError")
        repeated = rpc(native, "tools/call", dict(name="lumen_memory_propose", arguments=args), 3).json()[
            "result"
        ]
        assert json.loads(response["content"][0]["text"]) == json.loads(repeated["content"][0]["text"])
        previews = client.get(f"/api/tasks/{task['id']}/proposals").json()
        assert len(previews) == 1
        assert client.get("/api/documents/" + old["id"]).json()["body"] == "Prefer the bus"
    with pytest.raises(httpx.ConnectError):
        rpc(native, "tools/list")
    proposal = previews[0]
    assert proposal["before"]["kind"] == "memory"
    assert other.post(f"/api/proposals/{proposal['id']}/approve").status_code == 404
    applied = client.post(f"/api/proposals/{proposal['id']}/approve").json()
    assert applied["id"] == old["id"] and applied["revision"] == old["revision"] + 1
    assert applied["source_task"] == str(task["id"])
    fresh = running(client, user)
    with native_tools.binding(fresh, lambda: None) as another:
        assert rpc(another, "tools/list", token=native["token"]).status_code == 401
        rows = json.loads(
            rpc(another, "tools/call", dict(name="lumen_memory_list", arguments={"query": "Travel"})).json()[
                "result"
            ]["content"][0]["text"]
        )
        assert len(rows) == 1 and rows[0]["body"] == "Prefer the train"
        denied = rpc(
            another,
            "tools/call",
            dict(name="lumen_memory_propose", arguments={**args, "id": foreign["id"]}),
            2,
        ).json()["result"]
        assert denied["isError"]


def test_memory_stale_revision_unconfirmed_and_duplicate_write(isolated_database):
    client, user = account()
    old = memory(client, user)
    task = running(client, user)
    args = dict(id=old["id"], revision=old["revision"], title=old["title"], body="Train")
    preview = assistant_tools.invoke(task, "lumen_memory_propose", args, uuid4())
    newer = assistant_tools.invoke(task, "lumen_memory_propose", args, uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda p: client.post(f"/api/proposals/{p['id']}/approve").status_code, (preview, newer))
        )
    assert sorted(results) == [200, 409]
    with pytest.raises(HTTPException) as stale:
        assistant_tools.invoke(task, "lumen_memory_propose", args, uuid4())
    assert stale.value.status_code == 409
    hidden = memory(client, user, confirmed=False)
    with pytest.raises(HTTPException):
        assistant_tools.invoke(task, "lumen_memory_propose", {**args, "id": hidden["id"]}, uuid4())
    with native_tools.binding(task, lambda: None) as native:
        request = dict(name="lumen_memory_propose", arguments=dict(title="Other", body="Keep once"))
        assert not rpc(native, "tools/call", request, 1).json()["result"].get("isError")
        assert rpc(native, "tools/call", request, 2).json()["result"]["isError"]
        with pytest.raises(RuntimeError):
            native["check"]()


def test_uncertain_write_stops_connection_and_later_binding(isolated_database, monkeypatch):
    client, user = account()
    prefs = client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences", json=dict(prefs, enabled=True)).raise_for_status()
    task = running(client, user)
    invoke = assistant_tools.invoke

    def lost_ack(*args):
        invoke(*args)
        raise OSError("Simulated lost commit acknowledgment")

    monkeypatch.setattr(assistant_tools, "invoke", lost_ack)
    request = dict(name="lumen_memory_propose", arguments=dict(title="Once", body="One durable preview"))
    with native_tools.binding(task, lambda: None) as native:
        assert rpc(native, "tools/call", request, 1).json()["result"]["isError"]
        with pytest.raises(RuntimeError):
            native["check"]()
        request["arguments"]["body"] = "Changed retry must not write"
        assert rpc(native, "tools/call", request, 2).json()["result"]["isError"]
    monkeypatch.setattr(assistant_tools, "invoke", invoke)
    with native_tools.binding(task, lambda: None) as fresh:
        assert rpc(fresh, "tools/call", request, 1).json()["result"]["isError"]
    assert len(client.get(f"/api/tasks/{task['id']}/proposals").json()) == 1


def test_native_failed_start_removes_process_and_profile(monkeypatch, tmp_path):
    from server import engine

    task = dict(actor_id=uuid4(), workspace_id=uuid4())
    binary = tmp_path / "engine"
    binary.touch()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(binary))
    monkeypatch.setattr(engine, "load_config", lambda _: {})

    class Failed:
        def poll(self):
            return 126

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 126

    monkeypatch.setattr(engine.subprocess, "Popen", lambda *args, **kwargs: Failed())
    with pytest.raises(RuntimeError, match="Engine-Isolation"):
        native_tools.run(task, "", lambda: None, None)
    assert not engine._processes
    assert not list(tmp_path.glob("engines/*/*/native/*"))


@pytest.mark.parametrize("change", ["cancel", "generation", "role", "device", "source"])
def test_native_revocation_stops_before_write(isolated_database, change):
    client, user = account()
    task = running(client, user)
    old = memory(client, user)
    device = client.post(
        "/api/devices", json=dict(name="Native test", capabilities=["tasks", "memory"])
    ).json()
    task["tool_device_id"] = device["id"]

    def check():
        from server.service_tasks import guard

        with connection(user["id"]) as db:
            guard(db, task["id"], {"id": user["id"]}, task["generation"], ("running",))
            assistant_tools.validate_reads(db, task, [str(task["id"])])

    with native_tools.binding(task, check) as native:
        assert (
            not rpc(native, "tools/call", dict(name="lumen_memory_list", arguments={}), 1)
            .json()["result"]
            .get("isError")
        )
        with connection() as db:
            if change == "cancel":
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
            elif change == "generation":
                db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
            elif change == "role":
                db.execute("UPDATE memberships SET role='reader' WHERE user_id=%s", (user["id"],))
            elif change == "device":
                db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
            else:
                db.execute("UPDATE documents SET confirmed=false WHERE id=%s", (old["id"],))
        response = rpc(
            native,
            "tools/call",
            dict(name="lumen_memory_propose", arguments=dict(title="Blocked", body="Must not write")),
            2,
        ).json()["result"]
        assert response["isError"]
    with connection() as db:
        assert (
            db.execute("SELECT count(*) n FROM proposals WHERE task_id=%s", (task["id"],)).fetchone()["n"]
            == 0
        )


def test_native_read_and_forget_require_current_revision_and_user_preview(isolated_database):
    client, user = account()
    old = memory(client, user)
    task = running(client, user)
    with native_tools.binding(task, lambda: None) as native:
        read = rpc(
            native, "tools/call", dict(name="lumen_memory_read", arguments=dict(id=old["id"])), 101
        ).json()["result"]
        assert json.loads(read["content"][0]["text"])["revision"] == old["revision"]
        response = rpc(
            native,
            "tools/call",
            dict(name="lumen_memory_forget", arguments=dict(id=old["id"], revision=old["revision"])),
            102,
        ).json()["result"]
        proposal = json.loads(response["content"][0]["text"])
        assert proposal["operation"] == "forget" and proposal["state"] == "pending"
        assert client.get("/api/documents/" + old["id"]).status_code == 200
    saved = client.post("/api/proposals/" + proposal["id"] + "/approve", json={})
    assert saved.status_code == 200, saved.text
    assert saved.json()["deleted"] and saved.json()["body"] == ""
    assert client.get("/api/documents/" + old["id"]).status_code == 404
    assert client.post("/api/proposals/" + proposal["id"] + "/approve", json={}).status_code == 409


def test_tool_history_rejects_replaced_revisions_and_disabled_memory(isolated_database):
    client,user=account();old=memory(client,user);task=running(client,user)
    assistant_tools.execute(task,'lumen_memory_read',dict(id=old['id']),uuid4(),lambda:None)
    assert len(assistant_tools.history(task))==1
    client.patch('/api/documents/'+old['id'],json=dict(title=old['title'],body='New decision',revision=old['revision'],confirmed=True)).raise_for_status()
    with pytest.raises(HTTPException):assistant_tools.history(task)
    with connection(user['id']) as db:
        with pytest.raises(HTTPException):assistant_tools.validate_reads(db,task,[str(task['id'])])
    fresh=running(client,user)
    assistant_tools.execute(fresh,'lumen_memory_read',dict(id=old['id']),uuid4(),lambda:None)
    prefs=client.get('/api/memory/preferences').json()
    client.put('/api/memory/preferences',json=dict(prefs,enabled=False)).raise_for_status()
    with pytest.raises(HTTPException):assistant_tools.history(fresh)

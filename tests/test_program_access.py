"""The MCP credential of a paired desktop. All requests use the isolated Rust test server."""
import re
from pathlib import Path
from uuid import uuid4

from database import connection
from test_auth import account
from test_desktop_seat import pair
from test_rust_mcp_paired import call, post, value


ISSUE = "/api/auth/desktop/program-access"
SOURCE = Path(__file__).resolve().parents[1] / "rust/src"


def authorization(key):
    return {"Authorization": "Bearer " + key}


def catalogue(native, key):
    return post(native, {"token": key}, {"jsonrpc": "2.0", "method": "tools/list", "id": 1})


def test_issue_rotate_and_revoke_without_changing_the_device(isolated_database, rust_server):
    owner, _ = account()
    desktop = pair(owner)
    personal = authorization(desktop["seat_token"])
    device = authorization(desktop["token"])
    own = {"token": rust_server.post(ISSUE, headers=personal).json()["program_token"]}
    listed = catalogue(rust_server, own["token"])
    names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert "lumen_server_submit" in names and not names.intersection({"lumen_server_cancel", "lumen_server_complete"})
    assert value(call(rust_server, own, "lumen_server_status"))["device_id"] == desktop["device_id"]
    for headers in (device, authorization(own["token"]), authorization(desktop["backup_token"])):
        for verb in (rust_server.post, rust_server.delete):
            assert verb(ISSUE, headers=headers).status_code in (401, 403)
    updated = rust_server.post(ISSUE, headers=personal)
    assert updated.status_code == 200 and updated.headers["cache-control"] == "no-store"
    live = {"token": updated.json()["program_token"]}
    assert live != own
    for key in (desktop["token"], live["token"]):
        assert value(call(rust_server, {"token": key}, "lumen_server_status"))["device_id"] == desktop["device_id"]
    assert catalogue(rust_server, own["token"]).status_code == 401
    assert rust_server.delete(ISSUE, headers=personal).status_code == 200
    assert catalogue(rust_server, live["token"]).status_code == 401
    assert rust_server.get("/bridge/me", headers=device).status_code == 200


def test_program_submits_and_reads_but_cannot_stop_or_finish_any_task(isolated_database, rust_server):
    owner, _ = account()
    desktop = pair(owner)
    key = rust_server.post(ISSUE, headers=authorization(desktop["seat_token"])).json()["program_token"]
    program = {"token": key}
    handed = {"prompt": "Synthetic programme", "idempotency_key": str(uuid4())}
    task = value(call(rust_server, program, "lumen_server_submit", handed))
    assert value(call(rust_server, program, "lumen_server_submit", handed))["id"] == task["id"]
    assert value(call(rust_server, program, "lumen_server_task", {"task_id": task["id"]}))["prompt"] == handed["prompt"]
    other_device = pair(account()[0])
    other_key = rust_server.post(ISSUE, headers=authorization(other_device["seat_token"])).json()["program_token"]
    assert call(rust_server, {"token": other_key}, "lumen_server_task", {"task_id": task["id"]})["isError"]
    for tool, extra in (("lumen_server_cancel", {}), ("lumen_server_complete", {"revision": 1, "generation": 1, "result": "done"})):
        assert call(rust_server, program, tool, {"task_id": task["id"], **extra})["isError"]
    with connection() as db:
        row = db.execute("SELECT watched,state FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert row["watched"] is False and row["state"] == "queued"
    cancelled = owner.post("/api/tasks/" + task["id"] + "/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"


def test_revocation_is_bound_to_one_of_the_accounts_devices(isolated_database, rust_server):
    owner, _ = account()
    first = pair(owner, program=True)
    second = pair(owner, program=True)
    assert first["device_id"] != second["device_id"]
    assert rust_server.delete(ISSUE, headers=authorization(first["seat_token"])).status_code == 200
    second_key = {"token": second["program_token"]}
    assert value(call(rust_server, second_key, "lumen_server_status"))["device_id"] == second["device_id"]
    assert rust_server.get("/bridge/me", headers=authorization(first["token"])).status_code == 200


def test_mobile_session_cannot_issue_a_desktop_program_key(isolated_database):
    from test_mobile_scopes import paired_mobile
    _, _, mobile, device_id = paired_mobile()
    assert mobile.post(ISSUE).status_code in (401, 403)
    with connection() as db:
        mobile_device = db.execute("SELECT kind,program_hash FROM devices WHERE id=%s", (device_id,)).fetchone()
        assert mobile_device == {"kind": "mobile", "program_hash": None}


def test_reconnect_invalidates_previous_device_and_program(isolated_database, rust_server):
    owner, _ = account()
    first = pair(owner, program=True)
    assert first["program_token"] != first["token"]
    second = pair(owner, program=True, target=first["device_id"])
    assert second["device_id"] == first["device_id"]
    assert rust_server.get("/bridge/me", headers=authorization(first["token"])).status_code == 401
    for key in (first["program_token"], first["token"]):
        assert catalogue(rust_server, key).status_code == 401
    assert rust_server.post(ISSUE, headers=authorization(first["seat_token"])).status_code == 401
    assert value(call(rust_server, {"token": second["program_token"]}, "lumen_server_status"))["device_id"] == first["device_id"]
    assert rust_server.get("/bridge/me", headers=authorization(second["token"])).status_code == 200
    assert owner.delete("/api/devices/" + second["device_id"]).status_code == 200
    assert catalogue(rust_server, second["program_token"]).status_code == 401
    assert rust_server.post(ISSUE, headers=authorization(second["seat_token"])).status_code == 401


def test_program_can_only_request_actions_at_the_desktop(isolated_database, rust_server):
    owner, _ = account()
    desktop = pair(owner, program=True)
    key = {"token": desktop["program_token"]}
    file_id = owner.post("/api/files", files={"file": ("synthetic.txt", b"example", "text/plain")}).json()["id"]
    for name, args in (("lumen_server_open_artifact", {"file_id": file_id}),
                       ("lumen_desktop_open_app", {"app": "system"}),
                       ("lumen_desktop_system_status", {})):
        row = value(call(rust_server, key, name, args))
        assert row["state"] == "pending" and row["device_id"] == desktop["device_id"]
        status = value(call(rust_server, key, "lumen_desktop_request_status", {"request_id": row["id"]}))
        assert status["state"] == "pending"
    assert value(call(rust_server, key, "lumen_server_sync"))["user_id"]


def bridge_registrations():
    # Read each declaration, including chained methods and the runtime router's prefix loop.
    # Fail closed if another router is merged, a path expression changes or a new method is unfamiliar.
    api = (SOURCE / "api.rs").read_text().split("pub fn router(", 1)[1].split("async fn program_boundary(", 1)[0]
    runtime = (SOURCE / "code_runtime.rs").read_text().split("pub(crate) fn router()", 1)[1].split("///", 1)[0]
    assert re.findall(r"\.merge\(([^\n]+)", api) == ["crate::code_runtime::router())"]
    assert 'for prefix in ["/api", "/bridge"]' in runtime
    template = re.search(r'let path = .*?format!\("([^"]+)"\)', runtime).group(1)
    endpoints = set()
    for text in (api, runtime):
        assert '.nest(' not in text and '.route_service(' not in text
        for declaration in text.split(".route(")[1:]:
            match = re.match(r'\s*(?:"([^"]+)"|&path\("([^"]+)"\))\s*,', declaration)
            assert match, declaration[:80]
            literal, tail = match.groups()
            path = literal or template.format(prefix="/bridge", tail=tail)
            if not path.startswith("/bridge/"):
                continue
            methods = re.findall(r'\b(get|post|put|delete|patch|head|options|trace|connect|any|on)\s*\(\s*([\w:]+)', declaration[match.end():])
            assert methods and all(method not in ("any", "on") for method, _ in methods), path
            endpoints.update((method.upper(), path) for method, handler in methods if not handler.endswith("not_allowed"))
    return sorted(endpoints)


def test_program_is_refused_before_every_bridge_handler(isolated_database, rust_server):
    owner, _ = account()
    desktop = pair(owner)
    key = rust_server.post(ISSUE, headers=authorization(desktop["seat_token"])).json()["program_token"]
    routes = bridge_registrations()
    ident = str(uuid4())
    heads = {("HEAD", path) for method, path in routes if method == "GET"}
    for method, template in sorted(set(routes) | heads):
        path = re.sub(r'\{[^}]+\}', ident, template)
        response = rust_server.request(method, path, headers=authorization(key))
        assert response.status_code == 403 and not response.content, (method, template, response.status_code)
    # The preview is middleware, before axum route dispatch.
    preview = rust_server.get(f"/bridge/code-library/{ident}/preview/", headers=authorization(key))
    assert preview.status_code == 403 and not preview.content
    assert rust_server.get("/bridge/me", headers=authorization(desktop["token"])).status_code == 200
    print(f"program boundary: {len(routes)} registered methods on {len({path for _, path in routes})} bridge paths; {len(heads)} HEAD and preview also checked")

"""A conversation keeps its delegated tools when continued from an authorized phone."""

from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import assistant_tools, remote_mcp, service_access
from server.db import connection
from test_auth import account
from test_mobile_login import phone
from test_native_tools import running
from test_remote_mcp import HEADER, URL, save


@pytest.fixture(autouse=True)
def isolated(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", "https://remote.test")
    monkeypatch.setattr(service_access, "resolve", lambda _: "192.168.120.30")


def setup():
    owner, user = account()
    save(owner, dict(id=str(uuid4()), title="Lumen fixture", url=URL,
                     headers={"Authorization": HEADER}, allow_tools=True))
    parent = running(owner, user)
    mobile = phone()
    login = mobile.post("/api/auth/mobile/password", json=dict(
        email=user["email"], password="a sufficiently long test phrase"))
    login.raise_for_status()
    mobile.headers["X-Lumen-CSRF"] = login.json()["csrf"]
    profile = mobile.get("/api/me").json()["user"]
    return owner, user, parent, mobile, profile


def followup(client, parent):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Synthetic counter increased.' WHERE id=%s", (parent["id"],))
    response = client.post("/api/tasks", json=dict(prompt="Kannst du das nochmal?",
                         parent_id=str(parent["id"]), idempotency_key=str(uuid4())))
    response.raise_for_status()
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
                          (response.json()["id"],)).fetchone()
    assert task["conversation_id"] == parent["conversation_id"]
    return task


def test_browser_to_mobile_followup_keeps_mcp_and_opt_out_blocks_next_turn():
    owner, user, parent, mobile, profile = setup()
    expected = remote_mcp.configuration(parent)
    assert expected["entries"]
    reply = followup(mobile, parent)
    assert str(reply["tool_device_id"]) == profile["device_id"]
    assert remote_mcp.configuration(reply) == expected
    names = {item["name"] for item in assistant_tools.catalogue(reply)}
    assert {"lumen_vault_mcp_propose", "lumen_vault_mcp_status", "lumen_wait"} <= names
    remote_mcp.check(reply, expected["refs"])
    path = "/api/devices/" + profile["device_id"] + "/data-access"
    rights = owner.get(path).json()
    removed = owner.put(
        path, json=dict(areas=[a for a in rights["areas"] if a != "services"], revision=rights["revision"])
    )
    removed.raise_for_status()
    with pytest.raises(HTTPException):
        remote_mcp.check(reply, expected["refs"])
    denied = followup(mobile, reply)
    assert remote_mcp.configuration(denied) == dict(entries={}, refs=[], ports=[])
    names = {item["name"] for item in assistant_tools.catalogue(denied)}
    assert "lumen_vault_mcp_status" not in names and "lumen_vault_entries" in names
    owner.put(path, json=dict(areas=rights["areas"], revision=removed.json()["revision"])).raise_for_status()
    resumed = followup(mobile, denied)
    assert remote_mcp.configuration(resumed) == expected
    latest = owner.get(path).json()
    owner.put(
        path,
        json=dict(
            areas=[a for a in latest["areas"] if a not in ("vault_sync", "device_control")],
            revision=latest["revision"],
        ),
    ).raise_for_status()
    names = {item["name"] for item in assistant_tools.catalogue(resumed)}
    assert not names & {"lumen_vault_mcp_propose", "lumen_vault_mcp_status"}
    assert remote_mcp.configuration(resumed) == expected
    # The scope permits using explicitly delegated tools, never device or connection administration.
    assert mobile.get("/api/devices").status_code == 403
    assert mobile.post("/api/services/mcp", json={}).status_code == 403


def test_existing_mobile_can_enable_services_without_reenabling_other_opt_outs():
    owner, _, parent, mobile, profile = setup()
    path = "/api/devices/" + profile["device_id"] + "/data-access"
    rights = owner.get(path).json()
    kept = [a for a in rights["areas"] if a not in ("services", "drive", "photos")]
    old = owner.put(path, json=dict(areas=kept, revision=rights["revision"])).json()
    reply = followup(mobile, parent)
    assert not remote_mcp.configuration(reply)["entries"]
    response = owner.put(path, json=dict(areas=kept + ["services"], revision=old["revision"]))
    response.raise_for_status()
    assert set(response.json()["areas"]) == set(kept) | {"services"}
    assert remote_mcp.configuration(followup(mobile, reply))["entries"]


@pytest.mark.parametrize("withdraw", ["logout", "expire", "revoke"])
def test_mobile_mcp_rechecks_session_and_device_after_start(withdraw):
    owner, _, parent, mobile, profile = setup()
    reply = followup(mobile, parent)
    config = remote_mcp.configuration(reply)
    assert config["refs"]
    if withdraw == "logout":
        mobile.post("/api/auth/logout", json={}).raise_for_status()
    elif withdraw == "revoke":
        owner.delete("/api/auth/mobile/sessions/" + profile["device_id"]).raise_for_status()
    else:
        with connection() as db:
            db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (profile["device_id"],))
    with pytest.raises(HTTPException):
        remote_mcp.check(reply, config["refs"])
    assert not remote_mcp.configuration(reply)["entries"]

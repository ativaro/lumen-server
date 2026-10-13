"""Verify MCP and encrypted backup/restore with the synthetic device from check_stack.py."""

import asyncio
import json
import os
import ssl
import subprocess
import uuid
from pathlib import Path
import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]
config = json.loads((ROOT / ".runtime/stack-device.json").read_text())
context = ssl.create_default_context(cafile=config["ca_file"])


async def mcp_check():
    async with httpx2.AsyncClient(
        verify=context, headers={"Authorization": "Bearer " + config["token"]}
    ) as client:
        async with streamable_http_client(config["server"] + "/mcp/", http_client=client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.list_tools()
                assert "lumen_server_submit" in [t.name for t in result.tools]
                status = await session.call_tool("lumen_server_status", {})
                assert not status.is_error
                assert config["device_id"] in str(status)
                result = await session.call_tool(
                    "lumen_server_submit",
                    {"prompt": "MCP Test", "kind": "summary", "idempotency_key": str(uuid.uuid4())},
                )
                assert not result.is_error, result
    print("PASS: real MCP SDK initialization, tool discovery, identity and durable task submission.")


def backup_check():
    folder = ROOT / ".runtime/restore-test"
    source = folder / "source"
    target = folder / "restored"
    source.mkdir(parents=True, exist_ok=True)
    content = os.urandom(512)
    (source / "synthetic-vault.kdbx").write_bytes(content)
    env = os.environ.copy()
    env.update(
        RESTIC_REPOSITORY="rest:" + config["server"] + "/backup/" + config["device_id"] + "/",
        RESTIC_PASSWORD="synthetic-backup-key-only",
        RESTIC_REST_USERNAME=config["device_id"],
        RESTIC_REST_PASSWORD=config["backup_token"],
    )

    def restic(*args):
        result = subprocess.run(
            [str(ROOT / ".runtime/restic"), "--option", "rest.connections=1", "--cacert", config["ca_file"], *args],
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise AssertionError(result.stderr[-1500:])
        return result.stdout

    try:
        restic("snapshots")
    except AssertionError:
        restic("init")
    restic("backup", str(source))
    restic("check", "--read-data")
    restic("restore", "latest", "--target", str(target))
    restored = list(target.rglob("synthetic-vault.kdbx"))
    assert len(restored) == 1 and restored[0].read_bytes() == content
    auth = (config["device_id"], config["backup_token"])
    with httpx.Client(verify=context, auth=auth) as c:
        url = config["server"] + "/backup/" + config["device_id"] + "/"
        assert c.delete(url + "snapshots/" + "a" * 64).status_code == 403
        assert c.get(url.replace(config["device_id"], str(uuid.uuid4())) + "config").status_code in (401, 403)
        assert c.post(url + "config", content=b"overwrite").status_code == 403
        assert (
            c.get(
                config["server"] + "/bridge/me", headers={"Authorization": "Bearer " + config["backup_token"]}
            ).status_code
            == 401
        )
    print(
        "PASS: encrypted backup, full check, byte-identical restore, overwrite/delete protection and separate backup scope."
    )


if __name__ == "__main__":
    asyncio.run(mcp_check())
    backup_check()

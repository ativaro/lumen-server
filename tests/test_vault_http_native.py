"""The native MCP transport proposes plans but cannot release credentials."""

from server import native_tools, vault_catalogue
from test_native_tools import running, rpc
from test_vault_http import login, plan
import pytest

pytestmark = pytest.mark.usefixtures("vault_storage")


def test_native_mcp_generic_login_plan(monkeypatch):
    client, user, _, entry = login(monkeypatch)
    task = running(client, user)
    monkeypatch.setattr(
        vault_catalogue.service_access,
        "https_request",
        lambda *a, **k: pytest.fail("MCP cannot dispatch or approve credentials"),
    )
    with native_tools.binding(task, lambda: None) as native:
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        item = next(t for t in listing if t["name"] == "lumen_vault_http_request")
        assert item["inputSchema"]["properties"]["requests"]["items"]["properties"]["expect"]
        result = rpc(
            native,
            "tools/call",
            dict(
                name="lumen_vault_http_request",
                arguments=dict(
                    scope="personal", entry_id=entry["id"], requests=plan(), reason="Synthetic native proof"
                ),
            ),
            2,
        ).json()["result"]
        assert not result.get("isError"), result
        import json

        value = json.loads(result["content"][0]["text"])
        assert value["state"] == "pending" and value["action"]["kind"] == "http"
        assert len(value["action"]["requests"]) == 3

"""The public web tools run in the native tool executor (`rust/src/web_tools.rs`).

Transport, redirects, paging, search and weather parsing are covered by the Rust unit tests with a
scripted transport. This file proves the dispatch of a task-bound call without any network: unsafe
or malformed input is refused before a request can leave.
"""
from uuid import uuid4

import pytest
import tool_dispatch as assistant_tools
from database import connection
from test_auth import account
from test_native_tools import running


UNSAFE = ("Die öffentliche HTTPS-Seite konnte nicht sicher gelesen werden. Interne Adressen, "
          "Anmeldedaten und andere Ports sind nicht erlaubt.")


@pytest.mark.parametrize("name,arguments,detail", [
    ("lumen_web_read", dict(url="https://127.0.0.1/metadata"), UNSAFE),
    ("lumen_web_read", dict(url="http://example.test/plain"), UNSAFE),
    ("lumen_web_read", dict(url="https://user:secret@example.test/"), UNSAFE),
    ("lumen_weather_places", dict(query="   "), "Bitte einen Ort angeben."),
])
def test_task_bound_public_tools_refuse_before_any_request(isolated_database, name, arguments, detail):
    client, user = account()
    task = running(client, user)
    call = uuid4()
    # The model reads the refused call as its result.
    reply = assistant_tools._dispatch(task, "execute", name=name, arguments=arguments, call=str(call))
    assert set(reply) == {"refused", "result"} and reply["result"] == {"error": detail}
    with connection() as db:
        receipt = db.execute("SELECT state,error FROM assistant_tool_calls WHERE id=%s", (call,)).fetchone()
    assert receipt == dict(state="failed", error=detail)


def test_public_tools_are_native_and_take_no_identity_or_header(isolated_database):
    for name in ("lumen_web_search", "lumen_web_read", "lumen_weather_places", "lumen_weather_forecast"):
        spec = assistant_tools.TOOLS[name]
        assert spec["native"] and not spec["writes"] and not spec["private"]
        assert spec["inputSchema"]["additionalProperties"] is False
        assert not {"headers", "actor_id", "task", "cookie"} & set(spec["inputSchema"]["properties"])

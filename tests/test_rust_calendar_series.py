"""Run the established series/undo contracts through the real native HTTP owner."""
from rust_tool_fixture import drive_tools as drive_tools
import httpx
import pytest
from starlette.testclient import TestClient

import test_calendar_series as cases
from test_rust_api import rust_server as rust_server


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


@pytest.fixture
def native_calendar(rust_server, monkeypatch):
    original = TestClient.request

    def request(client, method, url, **kwargs):
        if str(url).startswith(("/api/calendar/", "/api/inbox/preferences/calendar")):
            headers = httpx.Headers(client.headers)
            cookie = client.cookies.get("lumen_session")
            if cookie:
                headers["Cookie"] = "lumen_session=" + cookie
            headers.update(kwargs.get("headers") or {})
            allowed = {key: value for key, value in kwargs.items() if key in ("json", "params", "data", "content", "files")}
            return rust_server.request(method, url, headers=headers, **allowed)
        return original(client, method, url, **kwargs)

    monkeypatch.setattr(TestClient, "request", request)


@pytest.mark.parametrize("scenario", [name for name in vars(cases) if name.startswith("test_")])
def test_existing_series_contract(scenario, native_calendar, drive_tools):
    getattr(cases, scenario)()

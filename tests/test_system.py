import pytest
from fastapi.testclient import TestClient
from server.app import app
from server.system import system_status
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_host_metrics_require_login_and_handle_missing_proc(monkeypatch):
    client, _ = account()
    assert TestClient(app).get("/api/system").status_code == 401
    row = client.get("/api/system").json()
    assert row["scope"] == "host"
    assert 0 <= row["cpu_busy"] <= row["cpu_total"]
    assert 0 < row["memory_used"] <= row["memory_total"]

    def unavailable(*args, **kwargs):
        raise FileNotFoundError()

    # The remaining agent tool reader fails closed the same way as the native route.
    monkeypatch.setattr("server.system.Path.read_text", unavailable)
    assert system_status(None) == {"scope": "host", "unavailable": True}

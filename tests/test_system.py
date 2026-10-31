from fastapi.testclient import TestClient
from server.app import app
from test_auth import account


def test_host_metrics_require_login_and_handle_missing_proc(monkeypatch):
    client, _ = account()
    assert TestClient(app).get("/api/system").status_code == 401
    row = client.get("/api/system").json()
    assert row["scope"] == "host"
    assert 0 <= row["cpu_busy"] <= row["cpu_total"]
    assert 0 < row["memory_used"] <= row["memory_total"]

    def unavailable(*args, **kwargs):
        raise FileNotFoundError()

    monkeypatch.setattr("server.system.Path.read_text", unavailable)
    assert client.get("/api/system").json() == {"scope": "host", "unavailable": True}

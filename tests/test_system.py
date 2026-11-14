import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_host_metrics_require_login():
    client, _ = account()
    assert TestClient(app).get("/api/system").status_code == 401
    row = client.get("/api/system").json()
    assert row["scope"] == "host"
    assert 0 <= row["cpu_busy"] <= row["cpu_total"]
    assert 0 < row["memory_used"] <= row["memory_total"]

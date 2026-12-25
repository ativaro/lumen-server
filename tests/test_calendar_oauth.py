from urllib.parse import parse_qs, urlsplit
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
from test_auth import account
from test_inbox_oauth import provider as provider, finish_callback


def begin_calendar(client, state, name="microsoft", identity=None):
    result = client.post(
        "/api/inbox/oauth/" + name + "/start", json=dict(purpose="calendar", calendar_id=identity)
    )
    assert result.status_code == 200, result.text
    browser = TestClient(app)
    launched = browser.get(result.json()["launch_url"], follow_redirects=False)
    assert launched.status_code == 303, launched.text
    params = parse_qs(urlsplit(launched.headers["location"]).query)
    state["nonce"] = params["nonce"][0]
    return result.json(), browser, params




def test_mail_scope_cannot_satisfy_calendar_consent(provider):
    client, _ = account()
    flow, browser, params = begin_calendar(client, provider)
    provider["token_changes"] = {"scope": "openid email https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send"}
    finish_callback(browser, params, "microsoft")
    assert client.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "failed"
    assert client.get("/api/calendar/accounts").json() == []

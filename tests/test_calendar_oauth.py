from urllib.parse import parse_qs, urlsplit
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from server.db import connection
from test_auth import account
from test_inbox_oauth import provider as provider, finish_callback


def begin_calendar(client, state, name="google", identity=None):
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


@pytest.mark.parametrize("name", ["google", "microsoft"])
def test_calendar_consent_is_separate_from_mail_and_reconnect_is_scoped(provider, name):
    client, user = account()
    flow, browser, params = begin_calendar(client, provider, name)
    scope = params["scope"][0]
    assert "calendar.events" in scope if name == "google" else "Calendars.ReadWrite" in scope
    assert "mail.google.com" not in scope and "IMAP.AccessAsUser" not in scope
    assert finish_callback(browser, params, name).status_code == 303
    path = "/api/inbox/oauth/flows/" + flow["id"]
    result = client.post(path + "/confirm", json=dict(title="Calendar only", store_credentials=True))
    assert result.status_code == 200, result.text
    value = result.json()
    assert value["provider"] == name and value["address"] == "alex@example.test"
    assert client.get("/api/inbox/accounts").json() == []
    assert (
        client.post(path + "/confirm", json=dict(title="Again", store_credentials=True)).json()["id"]
        == value["id"]
    )
    stranger, _ = account()
    assert stranger.get("/api/calendar/accounts/" + value["id"] + "/settings").status_code == 404
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM calendar_accounts WHERE id=%s", (value["id"],)).fetchone()
        assert "synthetic-refresh" not in row["config_cipher"]
        from server import inbox_oauth as oauth
        token=db.execute('SELECT config_cipher FROM calendar_oauth_tokens WHERE account_id=%s',(row['id'],)).fetchone()
        cfg=oauth.decrypt(token['config_cipher'])
        assert cfg['purpose']=='calendar' and cfg['provider']==name
        cfg['expires_at']=0
        db.execute('UPDATE calendar_oauth_tokens SET config_cipher=%s WHERE account_id=%s',(oauth.encrypt(cfg),row['id']))
    from server.calendar_oauth import access_token
    assert access_token(row,user)=='synthetic-refreshed-access'
    again, b, p = begin_calendar(client, provider, name, value["id"])
    finish_callback(b, p, name)
    updated = client.post(
        "/api/inbox/oauth/flows/" + again["id"] + "/confirm",
        json=dict(title="Reconnected", store_credentials=True),
    )
    assert updated.status_code == 200 and updated.json()["revision"] == 2, updated.text
    assert client.delete("/api/calendar/accounts/" + value["id"]).status_code == 200


def test_mail_scope_cannot_satisfy_calendar_consent(provider):
    client, _ = account()
    flow, browser, params = begin_calendar(client, provider)
    provider["token_changes"] = {"scope": "openid email https://mail.google.com/"}
    finish_callback(browser, params)
    assert client.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "failed"
    assert client.get("/api/calendar/accounts").json() == []

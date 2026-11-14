from urllib.parse import parse_qs, urlsplit
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
from test_auth import account
from test_inbox_oauth import provider as provider, begin, finish_callback

CONTACT_SCOPE = "openid email https://www.googleapis.com/auth/contacts.readonly"


def connected(state):
    owner, user = account()
    flow, browser, params = begin(owner, state)
    finish_callback(browser, params)
    mail = owner.post(
        "/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
        json=dict(title="QA Google", store_credentials=True),
    ).json()
    with connection(user["id"]) as db:
        original = db.execute(
            "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)
        ).fetchone()["config_cipher"]
    result = owner.post("/api/inbox/oauth/google/start", json=dict(account_id=mail["id"], purpose="contacts"))
    assert result.status_code == 200, result.text
    flow = result.json()
    browser = TestClient(app)
    launch = browser.get(flow["launch_url"], follow_redirects=False)
    params = parse_qs(urlsplit(launch.headers["location"]).query)
    assert params["scope"] == [CONTACT_SCOPE] and "mail.google.com" not in params["scope"][0]
    state["nonce"] = params["nonce"][0]
    state["token_changes"] = {"scope": CONTACT_SCOPE}
    finish_callback(browser, params)
    confirm = owner.post(
        "/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
        json=dict(title="QA Google", store_credentials=True),
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["revision"] == mail["revision"]
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)
            ).fetchone()["config_cipher"]
            == original
        )
    return owner, user, mail, original


def person(identity, email, name="QA Person"):
    return dict(
        resourceName="people/" + identity, names=[dict(displayName=name)], emailAddresses=[dict(value=email)]
    )




def test_incomplete_contact_consent_cannot_change_mail_or_existing_contact_access(provider):
    owner, user, mail, original = connected(provider)
    before = owner.get("/api/inbox/accounts/" + mail["id"] + "/contacts").json()
    flow = owner.post(
        "/api/inbox/oauth/google/start", json=dict(account_id=mail["id"], purpose="contacts")
    ).json()
    browser = TestClient(app)
    launch = browser.get(flow["launch_url"], follow_redirects=False)
    params = parse_qs(urlsplit(launch.headers["location"]).query)
    provider["nonce"] = params["nonce"][0]
    provider["token_changes"] = {"scope": "openid email"}
    result = finish_callback(browser, params)
    assert "Kontaktzugriff fehlt" in result.text
    assert owner.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "failed"
    assert owner.get("/api/inbox/accounts/" + mail["id"] + "/contacts").json() == before
    assert (
        owner.post(
            "/api/inbox/oauth/microsoft/start", json=dict(account_id=mail["id"], purpose="contacts")
        ).status_code
        == 422
    )
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)
            ).fetchone()["config_cipher"]
            == original
        )


def test_discovered_mail_correspondents_use_current_private_headers_without_creating_contacts(
    monkeypatch, tmp_path, isolated_database
):
    from test_inbox import setup
    from server.inbox_messages import remember_result

    owner, user, cfg = setup(monkeypatch, tmp_path)
    with connection(user["id"]) as db:
        mail = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        remember_result(
            db,
            mail,
            user,
            dict(messages=[dict(uid=1, validity="1", folder="INBOX", sender="Lea <lea@example.test>")]),
        )
    found = owner.get("/api/inbox/contacts/discovered?query=lea").json()["items"]
    assert (
        found[0]["email"] == "lea@example.test" and found[0]["reference_id"] and found[0]["source"] == "mail"
    )
    assert owner.get("/api/inbox/contacts").json()["items"] == []

from server import mail_transport
from test_auth import account
from test_inbox import setup, SECRET


def test_account_settings_are_private_revisioned_and_never_reveal_password(monkeypatch, tmp_path):
    owner, _, config = setup(monkeypatch, tmp_path)
    other, _ = account()
    url = "/api/inbox/accounts/" + config["id"] + "/settings"
    result = owner.get(url)
    assert result.status_code == 200, result.text
    assert SECRET not in result.text
    assert result.json()["username"] == config["username"]
    assert other.get(url).status_code == 404
    payload = dict(
        revision=result.json()["revision"],
        title="Privat",
        preferences=dict(sender_name="Alex", signature="Liebe Grüsse\nAlex", archive_folder=None),
    )
    saved = owner.patch(url, json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["preferences"]["signature"] == "Liebe Grüsse\nAlex"
    assert SECRET not in saved.text and "synthetic-user" not in saved.text
    assert owner.patch(url, json=payload).status_code == 409
    # Changing a delegated destination/login must not silently reuse its saved secret.
    changed = owner.patch(url, json={**payload, "revision": saved.json()["revision"], "username": "another"})
    assert changed.status_code == 422
    assert SECRET not in changed.text


def test_account_connection_check_does_not_send_mail(monkeypatch, tmp_path):
    owner, _, config = setup(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(mail_transport, "inbox", lambda *a, **kw: dict(folders=[], truncated=False))
    monkeypatch.setattr(mail_transport, "verify_smtp", lambda *a: calls.append("verify"))
    monkeypatch.setattr(
        mail_transport, "send", lambda *a: (_ for _ in ()).throw(AssertionError("must not send"))
    )
    result = owner.post("/api/inbox/accounts/" + config["id"] + "/check", json={})
    assert result.status_code == 200 and result.json()["imap"] and result.json()["smtp"]
    assert calls == ["verify"]

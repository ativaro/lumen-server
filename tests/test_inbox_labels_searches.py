from uuid import uuid4
from server import mail_transport, inbox_processing
from server.db import connection
from test_auth import account
from test_inbox import setup


def test_personal_labels_survive_provider_refresh_and_enforce_private_cas(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    other, _ = account()
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *a, **kw: dict(
            messages=[dict(uid=7, validity="1", folder="INBOX", subject="Offer", sender="lea@example.test")],
            validity="1",
            before=None,
        ),
    )
    row = owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages").json()["messages"][0]
    path = "/api/inbox/messages/" + row["reference_id"]
    changed = owner.patch(path, json=dict(revision=row["reference_revision"], labels=["Finanzen", "Offen"]))
    assert changed.status_code == 200, changed.text
    assert owner.patch(path, json=dict(revision=row["reference_revision"], labels=[])).status_code == 409
    assert (
        other.patch(path, json=dict(revision=changed.json()["reference_revision"], labels=[])).status_code
        == 404
    )
    fresh = owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages").json()["messages"][0]
    assert fresh["labels"] == ["Finanzen", "Offen"]
    assert owner.get("/api/inbox/labels?account=" + cfg["id"]).json()["items"] == [
        dict(name="Finanzen", count=1),
        dict(name="Offen", count=1),
    ]
    assert other.get("/api/inbox/labels").json()["items"] == []
    assert (
        owner.get("/api/inbox/organized?view=label&label=Finanzen").json()["items"][0]["reference_id"]
        == row["reference_id"]
    )
    assert other.get("/api/inbox/organized?view=label&label=Finanzen").json()["items"] == []
    for invalid in (None, ["a", "A"], ["bad\nname"], ["a" * 101], ["a"] * 21):
        assert (
            owner.patch(path, json=dict(revision=fresh["reference_revision"], labels=invalid)).status_code
            == 422
        )
    seed=dict(id=str(uuid4()),name='From this mail',account_id=cfg['id'],field='sender',value='lea@example.test',action='important',enabled=False,source_id=row['reference_id'])
    rule=owner.post('/api/inbox/rules',json=seed)
    assert rule.status_code==200 and rule.json()['source_id']==row['reference_id']
    assert other.post('/api/inbox/rules',json={**seed,'id':str(uuid4())}).status_code==404
    removed = owner.patch(path, json=dict(revision=fresh["reference_revision"], labels=[]))
    assert removed.status_code == 200 and owner.get("/api/inbox/labels").json()["items"] == []


def test_saved_searches_are_private_typed_and_keep_opaque_page_cursors_out(monkeypatch, tmp_path):
    owner, _, cfg = setup(monkeypatch, tmp_path)
    other, _ = account()
    prefs = owner.get("/api/inbox/preferences").json()
    search = dict(
        name="Offene Angebote",
        account_id=cfg["id"],
        filters=dict(query="Angebot", sender="lea@example.test", status="unread", after_date="2026-10-01"),
    )
    saved = owner.put("/api/inbox/preferences", json={**prefs, "saved_searches": [search]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["saved_searches"][0]["filters"]["after_date"] == "2026-10-01"
    assert other.get("/api/inbox/preferences").json()["saved_searches"] == []
    assert (
        owner.put(
            "/api/inbox/preferences", json={**saved.json(), "saved_searches": [search, search]}
        ).status_code
        == 422
    )
    assert (
        owner.put(
            "/api/inbox/preferences",
            json={**saved.json(), "saved_searches": [{**search, "filters": dict(cursor="opaque-old-page")}]},
        ).status_code
        == 422
    )
    assert (
        owner.put(
            "/api/inbox/preferences",
            json={**saved.json(), "saved_searches": [{**search, "account_id": str(uuid4())}]},
        ).status_code
        == 404
    )
    assert owner.put("/api/inbox/preferences", json={**prefs, "saved_searches": []}).status_code == 409


def test_label_rule_applies_to_future_arrivals_without_a_provider_write(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(mail_transport, "inbox", lambda *args: dict(messages=[], validity="7", before=None))
    body = dict(
        id=str(uuid4()),
        name="Invoice labels",
        account_id=cfg["id"],
        field="subject",
        value="Invoice",
        action="label",
        label="Finanzen",
    )
    created = owner.post("/api/inbox/rules", json=body)
    assert created.status_code == 200, created.text
    monkeypatch.setattr(
        mail_transport,
        "arrivals",
        lambda *args: dict(
            messages=[
                dict(uid=2, validity="7", folder="INBOX", subject="Invoice", sender="lea@example.test")
            ],
            validity="7",
            through=2,
            has_more=False,
        ),
    )
    calls = []
    monkeypatch.setattr(mail_transport, "change", lambda *args: calls.append(args))
    inbox_processing.account_tick(cfg["id"], user)
    assert not calls
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT metadata FROM inbox_message_states WHERE account_id=%s", (cfg["id"],)
        ).fetchone()
        assert row["metadata"]["labels"] == ["Finanzen"]
    assert owner.post("/api/inbox/rules", json={**body, "id": str(uuid4()), "label": None}).status_code == 422

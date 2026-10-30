from uuid import uuid4
from server.db import connection
from test_auth import account


def test_contacts_are_private_versioned_and_searchable():
    owner, user = account()
    other, person = account()
    body = dict(
        id=str(uuid4()),
        name="Lea Muster",
        email="lea@example.invalid",
        organization="Fotobuch",
        phone="",
        note="Auswahl besprechen",
        favorite=True,
    )
    result = owner.post("/api/inbox/contacts", json=body)
    assert result.status_code == 200, result.text
    assert other.get("/api/inbox/contacts").json()["items"] == []
    assert owner.get("/api/inbox/contacts?search=fotobuch").json()["items"][0]["id"] == body["id"]
    assert other.put("/api/inbox/contacts/" + body["id"], json={**body, "revision": 1}).status_code == 404
    assert (
        owner.put(
            "/api/inbox/contacts/" + body["id"], json={**body, "name": "Lea", "revision": 1}
        ).status_code
        == 200
    )
    assert owner.put("/api/inbox/contacts/" + body["id"], json={**body, "revision": 1}).status_code == 409
    assert owner.delete("/api/inbox/contacts/" + body["id"] + "?revision=2").status_code == 200
    with connection(person["id"]) as db:
        assert db.execute("SELECT * FROM inbox_contacts").fetchall() == []


def test_preferences_do_not_enable_background_actions_implicitly():
    owner, _ = account()
    other, _ = account()
    prefs = owner.get("/api/inbox/preferences")
    assert prefs.status_code == 200, prefs.text
    original = prefs.json()
    assert original["auto_analyze"] is False and original["notify_mail"] is False
    changed = owner.put("/api/inbox/preferences", json={**original, "notify_mail": True})
    assert changed.status_code == 200, changed.text
    assert changed.json()["notify_mail"] is True
    assert other.get("/api/inbox/preferences").json()["notify_mail"] is False
    assert owner.put("/api/inbox/preferences", json=original).status_code == 409
    assert (
        owner.put("/api/inbox/preferences", json={**changed.json(), "quiet_start": "99:99"}).status_code
        == 422
    )


def test_mail_reference_survives_refresh_and_remains_private(monkeypatch, tmp_path):
    from server import inbox, mail_transport

    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "service-key"))
    owner, user = account()
    other, _ = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    monkeypatch.setattr(inbox, "resolve", lambda _: "192.0.2.1")
    targets = []
    for protocol, port in (("imap", 993), ("smtp", 465)):
        target = owner.post(
            "/api/inbox/targets",
            json=dict(host=uuid4().hex + ".invalid", port=port, protocol=protocol, tls="ssl"),
        )
        assert target.status_code == 200, target.text
        targets.append(target.json()["id"])
    config = dict(
        id=str(uuid4()),
        title="Private test",
        address="alex@example.invalid",
        username="alex",
        password="test-password",
        store_credentials=True,
        imap_target=targets[0],
        smtp_target=targets[1],
    )
    assert owner.post("/api/inbox/accounts", json=config).status_code == 200
    item = dict(
        uid=1,
        validity="10",
        folder="INBOX",
        subject="Angebot",
        sender="Mara",
        sent="",
        to="Alex",
        body="Privat",
    )

    def transport(*args, **kwargs):
        return dict(messages=[dict(item)], validity="10", before=None)

    monkeypatch.setattr(mail_transport, "inbox", transport)
    result = owner.get("/api/inbox/accounts/" + config["id"] + "/messages").json()["messages"][0]
    ref = result["reference_id"]
    assert (
        owner.patch(
            "/api/inbox/messages/" + ref, json=dict(revision=result["reference_revision"], favorite=True)
        ).status_code
        == 200
    )
    refreshed = owner.get("/api/inbox/accounts/" + config["id"] + "/messages").json()["messages"][0]
    assert refreshed["reference_id"] == ref and refreshed["favorite"] is True
    assert owner.get("/api/inbox/organized?view=favorites").json()["items"][0]["reference_id"] == ref
    assert other.get("/api/inbox/organized?view=favorites").json()["items"] == []
    assert other.patch("/api/inbox/messages/" + ref, json=dict(revision=1, favorite=False)).status_code == 404
    assert other.get("/api/inbox/messages/" + ref).status_code == 404
    assert owner.patch("/api/inbox/messages/" + ref, json=dict(revision=1, favorite=False)).status_code == 409


def test_external_images_use_the_existing_public_dns_transport_and_current_account(monkeypatch, tmp_path):
    from server import mail_transport, service_access, web_reader
    from test_inbox import setup

    owner, user, cfg = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *a: dict(
            uid=88,
            validity="1",
            folder="INBOX",
            subject="Images",
            sender="Sender",
            to="Owner",
            sent="",
            body="Text",
            external_images=[{"src": "https://images.example.test/a.png", "alt": "Picture"}],
        ),
    )
    source = owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages/88?validity=1").json()
    calls = []

    def request(parsed, method, path, body, headers, **kw):
        assert kw["resolve_address"] is web_reader.public_address
        assert "Authorization" not in headers and "Cookie" not in headers and method == "GET"
        calls.append(path)
        return 200, {"content-type": "image/png"}, b"synthetic image"

    monkeypatch.setattr(service_access, "https_request", request)
    path = "/api/inbox/messages/" + source["reference_id"] + "/images/0"
    response = owner.get(path)
    assert response.status_code == 200 and response.content == b"synthetic image" and calls == ["/a.png"]
    redirects = []
    def redirected(parsed, method, path, body, headers, **kw):
        assert kw["allow_redirects"] and kw["resolve_address"] is web_reader.public_address
        assert "Authorization" not in headers and "Cookie" not in headers
        redirects.append(parsed.hostname)
        return (302, {"location": "https://cdn.example.test/picture.avif"}, b"") if len(redirects) == 1 else (200, {"content-type": "image/avif"}, b"bounded raster")
    monkeypatch.setattr(service_access, "https_request", redirected)
    response = owner.get(path)
    assert response.status_code == 200 and redirects == ["images.example.test", "cdn.example.test"]
    assert response.headers["content-type"] == "image/avif"
    unsafe_calls = []
    def unsafe_redirect(*args, **kw):
        unsafe_calls.append(1)
        return 302, {"location": "http://127.0.0.1/private"}, b""
    monkeypatch.setattr(service_access, "https_request", unsafe_redirect)
    assert owner.get(path).status_code == 502 and len(unsafe_calls) == 1
    foreign, _ = account()
    assert foreign.get(path).status_code == 404
    owner.delete("/api/inbox/accounts/" + cfg["id"])
    assert owner.get(path).status_code == 404 and len(calls) == 1


def test_templates_are_private_revisioned_bounded_and_do_not_enable_ai():
    owner,_=account()
    other,_=account()
    old=owner.get('/api/inbox/preferences').json()
    template=dict(name='Rückfrage',body='Hallo,\n\nbitte sende mir die Unterlagen.\n\nDanke!')
    changed=owner.put('/api/inbox/preferences',json={**old,'templates':[template]})
    assert changed.status_code==200 and changed.json()['templates']==[template]
    assert changed.json()['auto_analyze'] is False
    assert other.get('/api/inbox/preferences').json()['templates']==[]
    assert owner.put('/api/inbox/preferences',json={**old,'templates':[]}).status_code==409
    for invalid in ([template]*31,[dict(name='',body='text')],[dict(name='ok',body='bad\0')]):
        assert owner.put('/api/inbox/preferences',json={**changed.json(),'templates':invalid}).status_code==422


def test_recipient_groups_validate_and_do_not_leak_private_addresses():
    owner,_=account()
    other,_=account()
    old=owner.get('/api/inbox/preferences').json()
    group=dict(name='Projektteam',emails=['lea@example.test','bob@example.test'])
    changed=owner.put('/api/inbox/preferences',json={**old,'recipient_groups':[group]})
    assert changed.status_code==200,changed.text
    rows=owner.get('/api/inbox/recipients?query=Projekt').json()
    assert rows==[dict(name='Projektteam',email='',emails=group['emails'],source='group')]
    assert other.get('/api/inbox/recipients?query=Projekt').json()==[]
    for invalid in ([dict(name='Team',emails=['bad'])],[dict(name='Team',emails=['a@example.test','A@example.test'])],[group]*31):
        assert owner.put('/api/inbox/preferences',json={**changed.json(),'recipient_groups':invalid}).status_code==422


def test_suggestions_rank_frequent_accepted_recipients_without_exposing_them_to_others(monkeypatch,tmp_path):
    from test_inbox import setup
    owner,user,cfg=setup(monkeypatch,tmp_path)
    other,_=account()
    for addresses in (['alice@example.test'],['bob@example.test'],['bob@example.test']):
        identity=str(uuid4())
        assert owner.post('/api/inbox/drafts',json=dict(id=identity,account_id=cfg['id'],recipients=addresses,subject='QA',body='Synthetic')).status_code==200
        with connection(user['id']) as db:
            db.execute("UPDATE mail_drafts SET state='accepted' WHERE id=%s",(identity,))
    rows=owner.get('/api/inbox/recipients').json()
    assert [row['email'] for row in rows]==['bob@example.test','alice@example.test']
    assert other.get('/api/inbox/recipients').json()==[]


def test_reading_preferences_are_opt_in_and_revision_protected():
    owner,_=account()
    other,_=account()
    original=owner.get('/api/inbox/preferences').json()
    assert not original['shortcuts'] and not original['auto_next']
    response=owner.put('/api/inbox/preferences',json={**original,'shortcuts':True,'auto_next':True})
    assert response.status_code==200 and response.json()['shortcuts']
    assert other.get('/api/inbox/preferences').json()['auto_next'] is False
    assert owner.put('/api/inbox/preferences',json=original).status_code==409


def test_settings_edit_keeps_groups_templates_and_calendar_preferences():
    owner,_=account()
    original=owner.get('/api/inbox/preferences').json()
    payload={**original,'templates':[{'name':'Danke','body':'Vielen Dank.\n\nViele Grüße'}],
             'recipient_groups':[{'name':'Team','emails':['team@example.test']}],
             'calendar':{'view':'week','visible':None,'colors':{}}}
    baseline=owner.put('/api/inbox/preferences',json=payload).json()
    edited=owner.put('/api/inbox/preferences',json={**baseline,'quiet_enabled':False,'poll_minutes':0,'auto_next':True})
    assert edited.status_code==200,edited.text
    for field in ('templates','recipient_groups','calendar'):
        assert edited.json()[field]==baseline[field]
    assert not edited.json()['auto_analyze'] and not edited.json()['notify_mail']
    assert owner.put('/api/inbox/preferences',json=baseline).status_code==409

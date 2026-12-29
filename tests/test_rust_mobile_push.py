"""Native mobile push registration, without real APNs keys, accounts or devices."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest
from rust_tool_fixture import drive_tools as drive_tools
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from database import connection
from service_keys import cipher
from database import digest
from test_auth import account
from test_vault_remote_unlock import mobile, encoded, private_key as private_key
from test_rust_api import auth, rust_server as rust_server
from test_rust_access import rust_test_database_url

PATH = "/api/mobile/push"
TOKEN = "abcdef01" * 8
VOIP = "fedcba98" * 8


@pytest.fixture(autouse=True)
def no_real_apns(monkeypatch):
    for suffix in ("KEY_FILE", "KEY_ID", "TEAM_ID", "TOPIC", "ENVIRONMENT"):
        monkeypatch.delenv("LUMEN_APNS_" + suffix, raising=False)


@pytest.fixture
def push_settings(monkeypatch, tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "apns.p8"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    path.chmod(0o600)
    for suffix, value in {
        "KEY_FILE": str(path),
        "KEY_ID": "A123456789",
        "TEAM_ID": "B123456789",
        "TOPIC": "li.example.Lumen",
        "ENVIRONMENT": "sandbox",
    }.items():
        monkeypatch.setenv("LUMEN_APNS_" + suffix, value)
    return path


@pytest.fixture
def push_api(isolated_database, request, push_settings):
    # The registration test never grants a live sender lease, even with synthetic provider settings.
    with connection() as guard:
        guard.execute("SELECT pg_advisory_lock(hashtextextended('lumen-vault-use-push',0))")
        api = request.getfixturevalue("rust_server")
        try:
            yield api, push_settings
        finally:
            api.rust_stop()


@pytest.fixture
def native_push_routes(push_api, monkeypatch):
    """Keep existing phone scenarios on the real native HTTP endpoint."""
    native, _ = push_api
    original = TestClient.request

    def route(self, method, url, **kwargs):
        if str(url) != PATH:
            return original(self, method, url, **kwargs)
        headers = auth(self)
        headers.update(kwargs.pop("headers", None) or {})
        options = {
            key: kwargs[key]
            for key in ("params", "content", "data", "files", "json")
            if kwargs.get(key) is not None
        }
        return native.request(method, str(url), headers=headers, **options)

    monkeypatch.setattr(TestClient, "request", route)
    return native


def test_absent_provider_and_web_session_cannot_enable_push(rust_server):
    owner, user = account()
    phone = mobile(user)
    assert rust_server.get(PATH, headers=auth(phone)).json() == {
        "available": False,
        "enabled": False,
        "revision": 0,
        "voip": True,
    }
    assert rust_server.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 409
    assert rust_server.get(PATH, headers=auth(owner)).status_code == 403
    assert rust_server.delete(PATH, headers=auth(phone)).json() == {
        "available": False,
        "enabled": False,
        "revision": 1,
    }


def test_registration_remembers_the_address_of_each_phone(push_api):
    api, _ = push_api
    _, user = account()
    first, second = mobile(user), mobile(user)
    alias = 'https://phone.invalid'
    with connection() as db:
        db.execute("INSERT INTO server_addresses(address) VALUES (%s)", (alias,))
    for phone, address in [(first, alias), (second, 'http://testserver')]:
        result = api.put(PATH, headers={**auth(phone), "Origin": address}, json={"token": TOKEN if address == alias else "12345678" * 8, "revision": 0})
        assert result.status_code == 200
    with connection() as db:
        rows = db.execute("SELECT server_address FROM mobile_push_tokens WHERE user_id=%s", (user['id'],)).fetchall()
        assert sorted(row['server_address'] for row in rows) == ['http://testserver', alias]


def test_registration_keeps_existing_cipher_and_session_contract(push_api):
    api, _ = push_api
    _, user = account()
    phone = mobile(user)
    response = api.put(PATH, headers=auth(phone), json={"token": TOKEN.upper(), "revision": 0})
    assert response.status_code == 200, response.text
    assert response.json() == {"available": True, "enabled": True, "revision": 1}
    assert TOKEN not in response.text
    with connection() as db:
        value = db.execute(
            "SELECT token_cipher FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)
        ).fetchone()["token_cipher"]
    assert TOKEN not in value and cipher().decrypt(value.encode()).decode() == TOKEN
    second = mobile(user)
    assert api.get(PATH, headers=auth(second)).json()["enabled"] is False
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 409
    assert api.delete(PATH, headers=auth(phone)).json() == {
        "available": True,
        "enabled": False,
        "revision": 2,
    }
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 1}).status_code == 409
    assert api.delete(PATH, headers=auth(phone)).json()["revision"] == 3


def test_a_phone_registers_its_voip_token_beside_the_push_token(push_api):
    api, _ = push_api
    _, user = account()
    phone = mobile(user)

    def stored():
        with connection() as db:
            return db.execute(
                "SELECT token_cipher,voip_cipher FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)
            ).fetchone()

    def put(revision, **more):
        response = api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": revision, **more})
        assert response.status_code == 200, response.text
        assert VOIP not in response.text

    put(0, voip_token=VOIP.upper())
    value = stored()["voip_cipher"]
    assert VOIP not in value and cipher().decrypt(value.encode()).decode() == VOIP
    # The app as it was sends none: the phone gets hints as before.
    put(1)
    assert stored()["voip_cipher"] is None
    put(2, voip_token=VOIP)
    assert api.delete(PATH, headers=auth(phone)).status_code == 200
    assert stored() == {"token_cipher": None, "voip_cipher": None}


@pytest.mark.parametrize("case", ["call", "call_without_chat"])
def test_a_ringing_meeting_reaches_a_phone_as_a_call(push_api, case):
    api, _ = push_api
    _, user = account()
    _, caller = account()
    phone = mobile(user)
    chat, meeting = uuid4(), uuid4()
    with connection() as db:
        db.execute("UPDATE users SET name='Mira' WHERE id=%s", (caller["id"],))
        right = "array_append(array_remove(capabilities,'chat'),'chat')" if case == "call" else "array_remove(capabilities,'chat')"
        db.execute("UPDATE devices SET capabilities=" + right + " WHERE user_id=%s", (user["id"],))
    body = {"token": TOKEN, "revision": 0, "voip_token": VOIP}
    with connection() as db:
        db.execute("INSERT INTO server_addresses(address) VALUES ('https://phone.invalid')")
    assert api.put(PATH, headers={**auth(phone), "Origin": "https://phone.invalid"}, json=body).status_code == 200
    with connection() as db:
        device = db.execute(
            "SELECT device_id FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)
        ).fetchone()["device_id"]
        db.execute(
            "INSERT INTO chats(id,kind,name,icon,created_by) VALUES(%s,'group','Umzug Büro','house',%s)",
            (chat, caller["id"]),
        )
        for member in (caller["id"], user["id"]):
            db.execute("INSERT INTO chat_members(chat_id,user_id) VALUES(%s,%s)", (chat, member))
        db.execute(
            "INSERT INTO chat_meetings(id,chat_id,created_by) VALUES(%s,%s,%s)", (meeting, chat, caller["id"])
        )
        # A meeting rings for 45 s; minutes here, because run_native may have to compile first.
        notice = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after,push_mode,proactive,origin) VALUES(%s,%s,'Private subject','Private message','message',true,now()-interval '1 second','immediate',false,jsonb_build_object('kind','chat','id',%s::text,'meeting',%s::text,'ring',to_char(now() AT TIME ZONE 'UTC'+interval '10 minutes','YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'))) RETURNING id",
            (user["id"], user["data_owner"], str(chat), str(meeting)),
        ).fetchone()["id"]
    run_native(
        "database_delivery_contract",
        user=user["id"], device=device, notice=notice, case=case, meeting=meeting, voip=VOIP, badge=1,
    )


@pytest.mark.parametrize(
    "body",
    [
        {"token": "x", "revision": 0},
        {"token": "a" * 63, "revision": 0},
        {"token": "a" * 65, "revision": 0},
        {"token": "a" * 202, "revision": 0},
        {"token": TOKEN, "revision": True},
        {"token": TOKEN, "revision": "0"},
        {"token": TOKEN, "revision": -1},
        {"token": TOKEN, "revision": 0.5},
        {"token": TOKEN, "revision": None},
        {"token": TOKEN, "revision": 2**64},
        {"token": TOKEN, "revision": 0, "environment": "production"},
        {"token": TOKEN, "revision": 0, "voip_token": "x"},
        {"token": TOKEN, "revision": 0, "voip_token": "g" * 64},
    ],
)
def test_invalid_registration_never_writes_a_token(push_api, body):
    api, _ = push_api
    _, user = account()
    phone = mobile(user)
    assert api.put(PATH, headers=auth(phone), json=body).status_code == 422
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM mobile_push_tokens").fetchone()["n"] == 0


def test_key_permissions_are_checked_again_on_each_request(push_api):
    api, path = push_api
    _, user = account()
    phone = mobile(user)
    assert api.get(PATH, headers=auth(phone)).json()["available"]
    path.chmod(0o644)
    assert api.get(PATH, headers=auth(phone)).json()["available"] is False
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 409
    path.chmod(0o600)
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 200


@pytest.mark.parametrize("case", ["invalid", "large", "curve", "directory", "fifo", "missing", "symlink"])
def test_native_provider_rechecks_protected_key_shape(push_api, case):
    api, path = push_api
    _, user = account()
    phone = mobile(user)
    if case == "invalid":
        path.write_bytes(b"not a private key")
    elif case == "large":
        path.write_bytes(b"x" * 16385)
    elif case == "curve":
        path.write_bytes(
            ec.generate_private_key(ec.SECP384R1()).private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
    elif case == "symlink":
        target = path.with_name("protected.p8")
        target.write_bytes(path.read_bytes())
        target.chmod(0o600)
        path.unlink()
        path.symlink_to(target)
    else:
        path.unlink()
        if case == "directory":
            path.mkdir(mode=0o700)
        elif case == "fifo":
            os.mkfifo(path, 0o600)
    assert api.get(PATH, headers=auth(phone)).json()["available"] is (case == "symlink")
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == (
        200 if case == "symlink" else 409
    )


@pytest.mark.parametrize(
    "suffix,value",
    [
        ("TEAM_ID", "short"),
        ("KEY_ID", "A12345678\n"),
        ("TOPIC", "x"),
        ("ENVIRONMENT", "staging"),
        ("KEY_FILE", "relative.p8"),
    ],
)
def test_invalid_native_provider_settings_never_enable_delivery(
    isolated_database, push_settings, request, monkeypatch, suffix, value
):
    monkeypatch.setenv("LUMEN_APNS_" + suffix, value)
    api = request.getfixturevalue("rust_server")
    _, user = account()
    phone = mobile(user)
    assert api.get(PATH, headers=auth(phone)).json()["available"] is False
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 409


def test_existing_bigint_revision_is_preserved_without_data_changes(push_api):
    api, _ = push_api
    _, user = account()
    phone = mobile(user)
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 200
    revision = 2**32
    with connection() as db:
        db.execute("UPDATE mobile_push_tokens SET revision=%s WHERE user_id=%s", (revision, user["id"]))
    assert api.get(PATH, headers=auth(phone)).json()["revision"] == revision
    assert (
        api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": revision}).json()["revision"]
        == revision + 1
    )
    assert api.delete(PATH, headers=auth(phone)).json()["revision"] == revision + 2


def test_concurrent_registration_keeps_one_revision_and_secret(push_api):
    api, _ = push_api
    _, user = account()
    phone = mobile(user)
    headers = auth(phone)
    tokens = [TOKEN, "12345678" * 8]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda value: api.put(PATH, headers=headers, json={"token": value, "revision": 0}), tokens
            )
        )
    assert sorted(response.status_code for response in responses) == [200, 409]
    accepted = tokens[next(i for i, response in enumerate(responses) if response.status_code == 200)]
    with connection() as db:
        row = db.execute(
            "SELECT revision,token_cipher FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)
        ).fetchone()
    assert row["revision"] == 1
    assert cipher().decrypt(row["token_cipher"].encode()).decode() == accepted


@pytest.mark.parametrize("revoke", ["notifications", "device", "user", "session", "mobile_grant"])
def test_registration_rechecks_revocation_and_preserves_existing_cipher(push_api, revoke):
    api, _ = push_api
    _, user = account()
    phone = mobile(user)
    headers = auth(phone)
    assert api.put(PATH, headers=headers, json={"token": TOKEN, "revision": 0}).status_code == 200
    with connection() as db:
        stored = db.execute("SELECT * FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)).fetchone()
        if revoke == "notifications":
            db.execute(
                "UPDATE devices SET capabilities=array_remove(capabilities,'notifications') WHERE id=%s",
                (stored["device_id"],),
            )
        elif revoke == "device":
            db.execute("UPDATE devices SET revoked=true WHERE id=%s", (stored["device_id"],))
        elif revoke == "user":
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        elif revoke == "session":
            db.execute(
                "UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s",
                (digest(phone.cookies["lumen_session"]),),
            )
        else:
            db.execute(
                "UPDATE sessions SET mobile_id=NULL WHERE token_hash=%s",
                (digest(phone.cookies["lumen_session"]),),
            )
    assert api.put(PATH, headers=headers, json={"token": "12345678" * 8, "revision": 1}).status_code in (
        401,
        403,
    )
    assert api.delete(PATH, headers=headers).status_code in (401, 403)
    with connection() as db:
        assert (
            db.execute("SELECT * FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)).fetchone()
            == stored
        )


def test_another_phone_cannot_change_existing_registration(push_api):
    api, _ = push_api
    _, user = account()
    first, second = mobile(user), mobile(user)
    assert api.put(PATH, headers=auth(first), json={"token": TOKEN, "revision": 0}).status_code == 200
    assert api.delete(PATH, headers=auth(second)).status_code == 200
    assert api.get(PATH, headers=auth(first)).json() == {"available": True, "enabled": True, "revision": 1, "voip": True}
    _, outsider = account()
    assert api.get(PATH, headers=auth(mobile(outsider))).json()["revision"] == 0


@pytest.mark.parametrize("header", ["Origin", "X-Lumen-CSRF"])
def test_push_writes_require_same_origin_and_csrf(push_api, header):
    api, _ = push_api
    _, user = account()
    headers = auth(mobile(user))
    headers[header] = "invalid"
    assert api.put(PATH, headers=headers, json={"token": TOKEN, "revision": 0}).status_code == 403
    assert api.delete(PATH, headers=headers).status_code == 403
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM mobile_push_tokens").fetchone()["n"] == 0


@pytest.mark.parametrize(
    "case",
    [
        "accepted",
        "digest",
        "invalid",
        "deferred",
        "read",
        "archived",
        "quiet",
        "expired",
        "revoked",
        "capability",
        "session",
        "default",
        "new_revision",
        "disconnect_race",
        "old_reminder",
        "future_reminder",
        "digest_new_revision",
        "cancelled",
    ],
)
def test_native_sender_with_real_database_and_local_http2(push_api, case):
    api, _ = push_api
    owner, user = account()
    phone = mobile(user)
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 200
    with connection() as db:
        device = db.execute(
            "SELECT device_id FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)
        ).fetchone()["device_id"]
        notice = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after,push_mode,proactive) VALUES(%s,%s,'Private subject','Private message','result',true,now()-interval '1 second',%s,%s) RETURNING id",
            (
                user["id"],
                user["data_owner"],
                "digest" if case.startswith("digest") else "immediate",
                case == "default",
            ),
        ).fetchone()["id"]
        if case in ("read", "archived"):
            db.execute("UPDATE notifications SET " + case + "=true WHERE id=%s", (notice,))
        elif case == "quiet":
            db.execute("UPDATE notifications SET push_after=now()+interval '1 hour' WHERE id=%s", (notice,))
        elif case == "expired":
            db.execute("UPDATE notifications SET push_after=now()-interval '25 hours' WHERE id=%s", (notice,))
        elif case == "revoked":
            db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device,))
        elif case == "capability":
            db.execute(
                "UPDATE devices SET capabilities=array_remove(capabilities,'notifications') WHERE id=%s",
                (device,),
            )
        elif case == "session":
            db.execute(
                "UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s",
                (digest(phone.cookies["lumen_session"]),),
            )
        elif case in ("old_reminder", "future_reminder"):
            db.execute(
                "UPDATE notifications SET kind='reminder',created=now()-interval '3 days',visible_after=now()-interval '3 days',push_after=now()+%s::interval WHERE id=%s",
                ("-1 second" if case == "old_reminder" else "3 days", notice),
            )
        elif case.startswith("digest"):
            db.execute(
                "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after,push_mode) SELECT user_id,data_owner,'Private second subject','Private second message',kind,true,push_after,push_mode FROM notifications WHERE id=%s",
                (notice,),
            )
    # The number on the icon is the one the app counts for the same person; only the sent cases look at it.
    badge = api.get("/api/notifications/count", headers=auth(owner)).json()["unread"]
    run_native("database_delivery_contract", user=user["id"], device=device, notice=notice, case=case, badge=badge)


def test_native_hint_number_is_the_count_of_the_app_for_every_phone(push_api):
    api, _ = push_api
    owner, user = account()
    phones = [mobile(user), mobile(user)]
    for phone, token in zip(phones, (TOKEN, "12345678" * 8)):
        assert api.put(PATH, headers=auth(phone), json={"token": token, "revision": 0}).status_code == 200
    ids = []
    with connection() as db:
        device = db.execute("SELECT device_id FROM mobile_push_tokens WHERE user_id=%s LIMIT 1", (user["id"],)).fetchone()["device_id"]
        for pending in (True, False, False, False, False, False, False):
            ids.append(db.execute(
                "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after,push_mode) VALUES(%s,%s,'Private subject','Private message','result',%s,now()-interval '1 second','immediate') RETURNING id",
                (user["id"], user["data_owner"], pending),
            ).fetchone()["id"])
        # The last one is not yet shown: it does not count.
        db.execute("UPDATE notifications SET visible_after=now()+interval '1 hour' WHERE id=%s", (ids[6],))

    def unread():
        return api.get("/api/notifications/count", headers=auth(owner)).json()["unread"]

    def change(notice, revision, **fields):
        reply = api.post(f"/api/notifications/{notice}", headers=auth(owner), json={"revision": revision, **fields})
        assert reply.status_code == 200, reply.text
        return reply.json()["state_revision"]

    assert unread() == 6  # the pushed one and five more
    # What a person does with them in the app: reads one, closes one, settles one, puts one off, closes one and brings it back.
    revision = 1
    change(ids[1], revision, read=True)
    change(ids[2], revision, archived=True)
    change(ids[3], revision, resolved=True)
    change(ids[4], revision, snoozed_until=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    change(ids[5], change(ids[5], revision, archived=True), archived=False)
    assert unread() == 2  # the pushed one and the one that came back
    run_native("database_delivery_contract", user=user["id"], device=device, notice=ids[0], case="badge", badge=unread())


GROUP = "Umzug Büro"
FIXED = "Lumen: Neue Mitteilungen warten auf dich."


@pytest.mark.parametrize(
    "case",
    [
        "group", "mention", "direct", "meeting_group", "meeting_direct", "meeting_set", "meeting_english", "english",
        "renamed", "left", "deleted", "digest", "long_name", "odd_name", "no_chat_right",
        "begun_group", "begun_direct", "begun_english", "begun_alone", "begun_late", "declined",
    ],
)
def test_native_the_hint_names_the_chat_or_the_person_but_never_the_words(push_api, case):
    """Apple is given who wrote (a direct chat) or where (a group), who calls (a meeting), with whom or where a meeting
    has begun: never what was written, nor the title of a meeting.
    A message of a chat she is in also gets the category under which the app offers the field "Antworten", with the
    chat to send into; a meeting, a digest, a chat she left and a phone without the right "chat" get neither."""
    api, _ = push_api
    owner, user = account()
    _, other = account()
    phone = mobile(user)
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 200
    chat, meeting, message, word = uuid4(), uuid4(), uuid4(), "Quokka-4711"
    direct = case in ("direct", "meeting_direct", "long_name", "odd_name", "begun_direct")
    person = {"long_name": "Mira " + "Langname " * 12, "odd_name": 'Mira „Ö“ 🙂\n"\\<b>'}.get(case, "Mira")
    short = " ".join(person.split())
    if len(short) > 60:
        short = short[:59].rstrip() + "…"
    where = {"renamed": "Neuer Name"}.get(case, GROUP)
    expected = {
        "direct": f"Lumen: Neue Nachricht von {short}",
        "long_name": f"Lumen: Neue Nachricht von {short}",
        "odd_name": f"Lumen: Neue Nachricht von {short}",
        # A meeting names who calls, in a group as in a direct chat.
        "meeting_group": "Lumen: Mira hat eine Besprechung gestartet",
        "meeting_direct": "Lumen: Mira hat eine Besprechung gestartet",
        "meeting_set": "Lumen: Mira hat eine Besprechung angesetzt",
        "meeting_english": "Lumen: Mira has started a meeting",
        # Begun: the group, or between two the other person, also where she set it herself.
        "begun_group": f"Lumen: Besprechung in „{GROUP}“ hat begonnen",
        "begun_direct": "Lumen: Deine Besprechung mit Mira hat begonnen",
        "begun_english": f"Lumen: The meeting in “{GROUP}” has started",
        # Also where nobody else is in the group (any more): who set it is told herself.
        "begun_alone": f"Lumen: Besprechung in „{GROUP}“ hat begonnen",
        # Quiet held it back past the meeting's Termin: „hat begonnen“ is no news any more.
        "begun_late": FIXED,
        # That somebody is not coming names nobody on the lock screen.
        "declined": FIXED,
        "english": f"Lumen: New message in “{GROUP}”",
        "left": FIXED,
        "deleted": FIXED,
        "digest": FIXED,
    }.get(case, f"Lumen: Neue Nachricht in „{where}“")
    begun = case.startswith("begun")
    meant = case.startswith("meeting") or begun or case == "declined"
    origin = {"kind": "chat", "id": str(chat)}
    if meant:
        origin["meeting"] = str(meeting)
        if begun:
            origin["begun"] = True
        elif case == "declined":
            origin["declined"] = str(other["id"])
        elif case != "meeting_set":
            origin["ring"] = "2999-01-01T00:00:00Z"
    else:
        origin.update(item_ref="1", item_id=str(message))
    with connection() as db:
        device = db.execute("SELECT device_id FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)).fetchone()["device_id"]
        db.execute("UPDATE users SET name=%s WHERE id=%s", (person, other["id"]))
        if case in ("english", "meeting_english", "begun_english"):
            db.execute("INSERT INTO sync_preferences(user_id,profile) VALUES(%s,'{\"language\":\"en\"}')", (user["id"],))
        pair = "-".join(sorted([str(user["id"]), str(other["id"])]))
        db.execute(
            "INSERT INTO chats(id,kind,name,icon,created_by,pair) VALUES(%s,%s,%s,%s,%s,%s)",
            (chat, "direct" if direct else "group", "" if direct else GROUP, "" if direct else "house", other["id"], pair if direct else None),
        )
        for member in (other["id"], user["id"]):
            if member == user["id"] or case != "begun_alone":
                db.execute("INSERT INTO chat_members(chat_id,user_id) VALUES(%s,%s)", (chat, member))
        db.execute(
            "INSERT INTO chat_messages(id,chat_id,sender_id,body) VALUES(%s,%s,%s,%s)",
            (message, chat, other["id"], f"Private words {word} about the move"),
        )
        if meant:
            # One set for a time (`starts`) is "angesetzt", one that began at once "gestartet".
            db.execute(
                "INSERT INTO chat_meetings(id,chat_id,created_by,title,starts) VALUES(%s,%s,%s,%s,"
                "CASE WHEN %s THEN now()+interval '1 day' WHEN %s THEN now()-%s::interval END)",
                (meeting, chat, user["id"] if case == "begun_direct" else other["id"],
                 f"Private title {word}" if begun else "", case in ("meeting_set", "declined"), begun,
                 "3 hours" if case == "begun_late" else "0"),
            )
        key = f"meeting:{meeting}" if meant else f"chat:{chat}" + (":mention" if case == "mention" else "")
        notice = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,origin,push_pending,push_after,push_mode) VALUES(%s,%s,'Private subject','Private message','message',%s,%s::jsonb,true,now()-interval '1 second',%s) RETURNING id",
            (user["id"], user["data_owner"], key, json.dumps(origin), "digest" if case == "digest" else "immediate"),
        ).fetchone()["id"]
        if case == "renamed":
            db.execute("UPDATE chats SET name=%s WHERE id=%s", (where, chat))
        if case == "no_chat_right":
            db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'chat') WHERE id=%s", (device,))
        if case == "left":
            db.execute("DELETE FROM chat_members WHERE chat_id=%s AND user_id=%s", (chat, user["id"]))
        if case == "deleted":
            db.execute("DELETE FROM chats WHERE id=%s", (chat,))
    badge = api.get("/api/notifications/count", headers=auth(owner)).json()["unread"]
    run_native(
        "database_delivery_contract",
        user=user["id"], device=device, notice=notice, case="digest" if case == "digest" else "accepted",
        badge=badge, alert=expected, absent=word,
        reply=str(chat) if case in ("group", "mention", "direct", "english", "renamed", "long_name", "odd_name") else "",
    )


def test_an_answer_from_the_hint_is_stored_once_and_keeps_unseen_messages_unread(push_api):
    """A reply from a hint uses the phone's rights and its own key. Only reading the chat clears the badge."""
    api, _ = push_api
    owner, user = account()
    _, other = account()
    phone = mobile(user)
    chat, key = uuid4(), uuid4()
    with connection() as db:
        db.execute("INSERT INTO chats(id,kind,name,icon,created_by) VALUES(%s,'group','Umzug Büro','house',%s)", (chat, other["id"]))
        for member in (other["id"], user["id"]):
            db.execute("INSERT INTO chat_members(chat_id,user_id) VALUES(%s,%s)", (chat, member))
        db.execute("INSERT INTO chat_messages(chat_id,sender_id,body) VALUES(%s,%s,'Kommst du?')", (chat, other["id"]))
        db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,origin) VALUES(%s,%s,'Neu','','message',%s,%s::jsonb)",
            (user["id"], user["data_owner"], f"chat:{chat}", json.dumps({"kind": "chat", "id": str(chat)})),
        )

    def unread():
        return api.get("/api/notifications/count", headers=auth(owner)).json()["unread"]

    def answer():
        return api.post(f"/api/chats/{chat}/messages", headers=auth(phone), json={"text": "Ja, bis gleich", "key": str(key)})

    def read_mark():
        with connection() as db:
            return db.execute("SELECT read FROM chat_members WHERE chat_id=%s AND user_id=%s", (chat, user["id"])).fetchone()["read"]

    assert unread() == 1
    before = read_mark()
    first, again = answer(), answer()
    assert first.status_code == 200, first.text
    assert again.status_code == 200 and again.json() == first.json()
    with connection() as db:
        sent = db.execute("SELECT body,reply_to FROM chat_messages WHERE chat_id=%s AND sender_id=%s", (chat, user["id"])).fetchall()
    assert [(row["body"], row["reply_to"]) for row in sent] == [("Ja, bis gleich", None)]
    assert read_mark() == before and unread() == 1

    seq = first.json()["seq"]
    assert api.post(f"/api/chats/{chat}/read", headers=auth(phone), json={"seq": seq}).status_code == 200
    assert read_mark() == seq
    assert unread() == 0

    key = uuid4()
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'chat') WHERE user_id=%s AND kind='mobile'", (user["id"],))
    assert answer().status_code == 403
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_append(capabilities,'chat') WHERE user_id=%s AND kind='mobile'", (user["id"],))
        db.execute("DELETE FROM chat_members WHERE chat_id=%s AND user_id=%s", (chat, user["id"]))
    assert answer().status_code == 404


def run_native(name, **values):
    root = Path(__file__).resolve().parents[1]
    if os.getenv("LUMEN_TEST_INSTALLED_PHOTOS") == "1":
        binary = Path(os.environ["LUMEN_TEST_PUSH_BINARY"])
        assert binary.is_absolute() and binary.is_file()
        command = [str(binary), "push_background::tests::" + name]
    else:
        command = ["cargo", "test", "--locked", "--quiet", "--manifest-path", str(root / "rust/Cargo.toml"),
                   "--lib", "push_background::tests::" + name, "--"]
    result = subprocess.run(
        [*command, "--ignored", "--exact", "--nocapture"],
        env={
            **os.environ,
            "LUMEN_DATABASE_URL": rust_test_database_url(),
            **{"LUMEN_TEST_PUSH_" + key.upper(): str(value) for key, value in values.items()},
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    return result.stdout


def test_native_pending_cursor_reaches_later_notifications_without_success(push_api):
    _, user = account()
    with connection() as db:
        db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after) SELECT %s,%s,'Pending','Pending','result',true,now()-interval '1 second' FROM generate_series(1,21)",
            (user["id"], user["data_owner"]),
        )
    run_native("pending_cursor_contract")


def quiet_until(db, user, ends):
    """An allowed quiet time of this person that lets no chat through and ends so far from now."""
    db.execute("INSERT INTO acts(id,user_id,kind,area,title,step,asked,state,decided) VALUES(gen_random_uuid(),%s,'quiet','tasks','Ruhe',"
               "jsonb_build_object('kind','quiet','until',now()+%s::interval,'except','[]'::jsonb),true,'done',now())", (user["id"], ends))


@pytest.mark.parametrize("ends", ["1 day", "-1 second"])
def test_native_a_quiet_time_drops_no_waiting_notice(push_api, ends):
    _, user = account()
    with connection() as db:
        db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after) SELECT %s,%s,'Held','Held','result',true,now()-interval '3 days' FROM generate_series(1,21)",
            (user["id"], user["data_owner"]),
        )
        quiet_until(db, user, ends)
    run_native("pending_cursor_contract")


@pytest.mark.parametrize("ends,sent", [(None, 0), ("1 day", 0), ("-1 second", 1), ("-25 hours", 0)])
def test_native_the_day_of_a_held_notice_starts_where_its_quiet_time_ends(push_api, ends, sent):
    _, user = account()
    with connection() as db:
        notice = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after,visible_after) VALUES(%s,%s,'Held','Held','result',true,now()-interval '3 days',now()-interval '3 days') RETURNING id",
            (user["id"], user["data_owner"]),
        ).fetchone()["id"]
        if ends:
            quiet_until(db, user, ends)
    assert f"LUMEN_TEST_PUSH_PENDING={sent}" in run_native("pending_notification_contract", user=user["id"], notice=notice)


@pytest.mark.parametrize(
    "kind,case",
    [
        (kind, case)
        for kind in ("use", "unlock", "both")
        for case in (
            "valid",
            "expired",
            "version",
            "capability",
            "revoked",
            "revision",
            "session",
            "optout",
            "declined",
            "inactive",
        )
    ]
    + [("use", case) for case in ("hidden", "origin", "kind")],
)
def test_native_vault_hints_are_bounded_and_recheck_authority(
    isolated_database, vault_storage, drive_tools, push_api, private_key, monkeypatch, kind, case
):
    from test_rust_vault_use import setup, token_request

    api, _ = push_api
    owner, user, version, entry = setup(monkeypatch)
    if kind in ("use", "both"):
        identity = token_request(owner, user, entry)["id"]
    else:
        identity = uuid4()
    if kind in ("unlock", "both"):
        # No token exists until after the legacy creation call; it cannot send a real hint.
        response = owner.post(
            "/api/vault/unlock-requests",
            json={
                "id": str(identity),
                "version_id": version["version_id"],
                "public_key": encoded(private_key.public_key()),
            },
        )
        assert response.status_code == 200, response.text
    phone = mobile(user)
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 200
    if case == "optout":
        assert api.delete(PATH, headers=auth(phone)).status_code == 200
    elif case in ("hidden", "origin", "kind"):
        entries = (
            []
            if case == "hidden"
            else [{**entry, case: "note" if case == "kind" else "https://changed.invalid"}]
        )
        assert (
            owner.put("/api/vault/assistant/catalogue", json={**version, "entries": entries}).status_code
            == 200
        )
    with connection() as db:
        if case == "expired":
            tables = (
                ["vault_use_requests", "vault_unlock_requests"]
                if kind == "both"
                else ["vault_use_requests" if kind == "use" else "vault_unlock_requests"]
            )
            for table in tables:
                db.execute(
                    "UPDATE " + table + " SET expires=now()-interval '1 second' WHERE id=%s", (identity,)
                )
        elif case == "version":
            db.execute("UPDATE vault_versions SET current=false WHERE user_id=%s", (user["id"],))
        elif case == "capability":
            db.execute(
                "UPDATE devices SET capabilities=array_remove(capabilities,'vault_sync') WHERE user_id=%s",
                (user["id"],),
            )
        elif case == "revoked":
            db.execute("UPDATE devices SET revoked=true WHERE user_id=%s", (user["id"],))
        elif case == "revision":
            db.execute(
                "UPDATE devices SET permissions_revision=permissions_revision+1 WHERE user_id=%s",
                (user["id"],),
            )
        elif case == "session":
            db.execute(
                "UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s",
                (digest(phone.cookies["lumen_session"]),),
            )
        elif case == "inactive":
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        elif case == "declined":
            tables = (
                ["vault_use_requests", "vault_unlock_requests"]
                if kind == "both"
                else ["vault_use_requests" if kind == "use" else "vault_unlock_requests"]
            )
            for table in tables:
                db.execute("UPDATE " + table + " SET state='declined' WHERE id=%s", (identity,))
    run_native("vault_hint_contract", user=user["id"], identity=identity, kind=kind, case=case)


def test_native_sender_leader_and_shutdown_use_existing_lock(isolated_database, push_settings):
    run_native("leader_contract")


@pytest.mark.parametrize("revoked", [False, True])
def test_native_shared_vault_hint_remains_with_request_owner(isolated_database, vault_storage, drive_tools, push_api, monkeypatch, revoked):
    from test_rust_vault_use import setup, tool

    api, _ = push_api
    owner, owner_user, _, entry = setup(monkeypatch)
    reader, user = account()
    _, other = account()
    for account_user, token_value in ((owner_user, "aa" * 32), (user, TOKEN), (other, "bb" * 32)):
        assert (
            api.put(
                PATH, headers=auth(mobile(account_user)), json={"token": token_value, "revision": 0}
            ).status_code
            == 200
        )
    shared = owner.post("/api/vault/shared", json={"title": "Synthetic shared"}).json()
    route = "/api/vault/shared/" + shared["id"]
    version = str(uuid4())
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"shared"
    owner.post(route + "/versions/" + version + "?epoch=1", content=blob).raise_for_status()
    owner.post(route + "/members", json={"email": user["email"], "role": "reader"}).raise_for_status()
    scope = "shared/" + shared["id"]
    reader.put(
        "/api/vault/assistant/catalogue", json={"scope": scope, "version_id": version, "entries": [entry]}
    ).raise_for_status()
    row = tool(reader, user, "lumen_vault_request",
               dict(scope=scope, entry_id=entry["id"], method="GET", path="/status", reason="Read status"))
    if revoked:
        owner.post(
            route
            + "/versions/"
            + str(uuid4())
            + "?epoch=1&expected="
            + version
            + "&revoke="
            + str(user["id"]),
            content=blob + b"new",
        ).raise_for_status()
    run_native(
        "vault_hint_contract",
        user=user["id"],
        identity=row["id"],
        kind="use",
        case="membership" if revoked else "valid",
    )

"""The desktop application's conversation: the person's own key (`devices.seat_hash`).

A paired desktop holds a device token that every program on the computer may hold as well (an MCP client, the
local engine). A task sent with it is a paired device without a person and unwatched. When the person pairs or
re-pairs in her browser, the desktop can ask for one more key; only its conversation sends it, and a task created
with it is the person's own and watched (`task_create::mark`). The key gives the rights of the device, and no
more; two routes take it: the one that creates a task, and the ticket of an app session, which then counts as the
person's own (a session issued with the device token alone stays valid, its tasks are not watched).
"""
import hashlib
import json
import re
import secrets
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from database import connection
from gateway_app import app
from test_auth import account
from test_desktop_app_session import EXCHANGE, ISSUE, RENEW, web
from test_project_chat import start
from test_project_collections import create

RUST = Path(__file__).resolve().parents[1] / "rust/src"


def pair(owner, *, seat=True, target=None):
    """The pairing as the person starts it in her browser and the desktop confirms it with the code."""
    body = {"name": "Synthetic desktop", **({"target_device_id": target} if target else {})}
    started = owner.post("/api/device-pairings", json=body)
    assert started.status_code == 200, started.text
    ask = {"id": started.json()["id"], "code": started.json()["code"], **({"seat": seat} if seat is not None else {})}
    done = TestClient(app).post("/bridge/pairings/approve", json=ask)
    assert done.status_code == 200, done.text
    return done.json()


def keyed_device(owner, name="Synthetic desktop", capabilities=None):
    """A desktop connected in the browser with its own key (migration 263), for tests of what the person's yes needs.
    The answer of the confirmation, plus `id` as `/api/devices` names it."""
    body = {"name": name, **({"capabilities": capabilities} if capabilities is not None else {})}
    started = owner.post("/api/device-pairings", json=body)
    assert started.status_code == 200, started.text
    done = TestClient(app).post("/bridge/pairings/approve", json={"id": started.json()["id"], "code": started.json()["code"], "seat": True})
    assert done.status_code == 200, done.text
    return {**done.json(), "id": done.json()["device_id"]}


def bearer(value):
    return TestClient(app, headers={"Authorization": "Bearer " + value})


def seat(device):
    """The app sessions of this desktop as if its windows had been issued with her own key (migration 264): a shortcut
    for tests of a device that was exported (`POST /api/devices`) and has no key to issue them with."""
    with connection() as db:
        db.execute("UPDATE desktop_app_logins SET seated=true WHERE device_id=%s", (device,))


def send(native, **extra):
    return native.post("/bridge/tasks", json=dict(prompt="Hallo", idempotency_key=str(uuid4()), **extra))


def task(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def stored(device):
    with connection() as db:
        return db.execute("SELECT token_hash,seat_hash,revoked FROM devices WHERE id=%s", (device,)).fetchone()


def test_a_task_over_the_key_is_watched_and_one_over_the_device_token_is_not(isolated_database, rust_server):
    owner, user = account()
    desktop = pair(owner)
    assert desktop["seat_token"] and desktop["seat_token"] != desktop["token"]
    over_key = send(bearer(desktop["seat_token"]))
    assert over_key.status_code == 200, over_key.text
    row = task(over_key.json()["id"])
    assert row["watched"] is True and row["initiator_id"] == user["id"] and row["actor_id"] == user["id"]
    over_token = send(bearer(desktop["token"]))
    assert over_token.status_code == 200, over_token.text
    row = task(over_token.json()["id"])
    assert row["watched"] is False and row["initiator_id"] is None
    # The same rights either way: the key never names a device or an owner of its own.
    assert task(over_key.json()["id"])["tool_device_id"] == task(over_token.json()["id"])["tool_device_id"]


def test_the_client_cannot_set_the_property_itself(isolated_database, rust_server):
    owner, _ = account()
    desktop = pair(owner)
    for credential in (desktop["token"], desktop["seat_token"]):
        for field in ({"watched": True}, {"initiator_id": str(uuid4())}, {"seat": True}, {"seated": True}):
            refused = send(bearer(credential), **field)
            assert refused.status_code in (400, 422), (field, refused.status_code, refused.text)
    # What the device token sends stays unwatched however it is dressed.
    dressed = bearer(desktop["token"])
    dressed.headers.update({"X-Lumen-Seat": "on", "Origin": "http://testserver", "X-Lumen-CSRF": "x"})
    assert task(send(dressed).json()["id"])["watched"] is False


def test_the_key_is_taken_by_the_task_route_and_the_ticket_and_by_no_other(isolated_database, rust_server):
    owner, _ = account()
    desktop = pair(owner)
    key, token = bearer(desktop["seat_token"]), bearer(desktop["token"])
    made = send(token).json()["id"]
    probes = [
        ("get", "/bridge/me", None),
        ("get", f"/bridge/tasks/{made}", None),
        ("get", f"/bridge/tasks/{made}/history", None),
        ("post", f"/bridge/tasks/{made}/cancel", {}),
        ("get", f"/bridge/tasks/{made}/approvals", None),
        ("get", f"/bridge/code-library/{uuid4()}/runtime/targets", None),
        ("post", f"/bridge/code-library/{uuid4()}/runtime/import", {}),
        ("get", "/bridge/conversations", None),
        ("get", "/bridge/sync", None),
        ("get", "/bridge/models", None),
        ("post", "/bridge/apps/session-renew", {"app": "notes", "session_hash": "0" * 64}),
        ("post", "/bridge/disconnect", {}),
        ("post", "/mcp/", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
    ]
    for method, path, body in probes:
        answer = getattr(key, method)(path, **({"json": body} if body is not None else {}))
        assert answer.status_code == 401, (path, answer.status_code, answer.text)
    # The ticket of an app session takes it (below), the renewal does not: a session is never upgraded.
    # The device token still reaches the probes: they fail because of the key, not the request.
    assert token.get("/bridge/me").status_code == 200
    assert token.get(f"/bridge/tasks/{made}").status_code == 200
    # Nothing a device token holds makes a key.
    assert "seat_token" not in token.get("/bridge/me").text and "seat" not in token.get("/bridge/me").json()
    assert "seat" not in owner.get("/api/devices").text


def test_the_device_token_alone_cannot_obtain_or_renew_the_key(isolated_database, rust_server):
    owner, user = account()
    desktop = pair(owner)
    token = bearer(desktop["token"])
    before = stored(desktop["device_id"])["seat_hash"]
    assert before and before == hashlib.sha256(desktop["seat_token"].encode()).hexdigest()
    # Every route a device token reaches that issues, renews or pairs something: none answers with a key.
    verifier = secrets.token_urlsafe(32)
    granted = token.post("/bridge/apps/session-ticket", json={"challenge": hashlib.sha256(verifier.encode()).hexdigest(), "app": "notes"})
    assert granted.status_code == 200, granted.text
    assert set(granted.json()) == {"ticket", "expires"}
    window = TestClient(app, headers={"Origin": "http://testserver"})
    exchanged = window.post("/api/auth/desktop/exchange", json={
        "ticket": granted.json()["ticket"], "verifier": verifier, "user_id": str(user["id"]), "device_id": desktop["device_id"], "app": "notes"})
    assert exchanged.status_code == 200, exchanged.text
    assert "seat" not in exchanged.text
    renewed = token.post("/bridge/apps/session-renew", json={"app": "notes", "session_hash": hashlib.sha256(window.cookies.get("lumen_session").encode()).hexdigest()})
    assert renewed.status_code == 200 and "seat" not in renewed.text
    # Pairing needs the code of a pairing the person started in her browser: a device token starts none and confirms none.
    assert token.post("/api/device-pairings", json={"name": "x", "target_device_id": desktop["device_id"]}).status_code in (401, 403)
    for path in ("/bridge/pairings/approve", "/bridge/pairings/preview"):
        assert token.post(path, json={"id": str(uuid4()), "code": secrets.token_urlsafe(32), "seat": True}).status_code == 410
    assert stored(desktop["device_id"])["seat_hash"] == before
    # The one place that writes the key is the confirmation of a pairing.
    writing = r"(?is)(UPDATE\s+devices\s+SET\s[^\"]*?\bseat_hash\s*=|INSERT\s+INTO\s+devices\s*\([^)]*seat_hash)"
    writers = {path.name for path in RUST.rglob("*.rs") if re.search(writing, path.read_text().split("#[cfg(test)]\nmod tests")[0])}
    assert writers == {"auth_pairing.rs"}
    migrations = (RUST.parent.parent / "server/migrations")
    assert [path.name for path in migrations.glob("*.sql") if re.search(r"(?i)ADD\s+COLUMN\s+seat_hash\b", path.read_text())] == ["263_desktop_seat.sql"]


def test_a_revoked_device_loses_the_key_with_it(isolated_database, rust_server):
    owner, _ = account()
    desktop = pair(owner)
    key = bearer(desktop["seat_token"])
    assert send(key).status_code == 200
    assert owner.delete("/api/devices/" + desktop["device_id"]).status_code == 200
    assert send(key).status_code == 401
    assert send(bearer(desktop["token"])).status_code == 401
    assert stored(desktop["device_id"])["revoked"] is True


def test_a_new_pairing_replaces_the_key_and_the_old_one_stays_invalid(isolated_database, rust_server):
    owner, user = account()
    first = pair(owner)
    again = pair(owner, target=first["device_id"])
    assert again["device_id"] == first["device_id"] and again["seat_token"] != first["seat_token"]
    assert send(bearer(first["seat_token"])).status_code == 401
    assert send(bearer(first["token"])).status_code == 401
    fresh = send(bearer(again["seat_token"]))
    assert fresh.status_code == 200 and task(fresh.json()["id"])["watched"] is True
    # A re-pairing that does not ask for a key (an older application) clears it: the old key never comes back to life.
    older = pair(owner, target=first["device_id"], seat=None)
    assert "seat_token" not in older and stored(first["device_id"])["seat_hash"] is None
    assert send(bearer(again["seat_token"])).status_code == 401
    over_token = send(bearer(older["token"]))
    assert over_token.status_code == 200 and task(over_token.json()["id"])["watched"] is False


def test_an_application_without_the_key_works_as_before_and_is_not_watched(isolated_database, rust_server):
    owner, _ = account()
    asked = owner.post("/api/device-pairings", json={"name": "Synthetic desktop"}).json()
    offered = TestClient(app).post("/bridge/pairings/preview", json={"id": asked["id"], "code": asked["code"]})
    assert offered.status_code == 200 and "seat_v1" in offered.json()["pairing_features"] and "capabilities_v1" in offered.json()["pairing_features"]
    older = pair(owner, seat=None)
    assert "seat_token" not in older and stored(older["device_id"])["seat_hash"] is None
    sent = send(bearer(older["token"]))
    assert sent.status_code == 200 and task(sent.json()["id"])["watched"] is False
    # A direct pairing in the browser (the exported key of `pair --file`) carries no key either.
    direct = owner.post("/api/devices", json={"name": "Exported"}).json()
    assert "seat_token" not in direct and stored(direct["id"])["seat_hash"] is None
    # A pairing that asks for the key in some other form is refused, not guessed.
    started = owner.post("/api/device-pairings", json={"name": "Synthetic desktop"}).json()
    refused = TestClient(app).post("/bridge/pairings/approve", json={"id": started["id"], "code": started["code"], "seat": "yes"})
    assert refused.status_code in (400, 422)


def test_the_key_gives_the_rights_of_the_device_and_no_more(isolated_database, rust_server):
    owner, _ = account()
    started = owner.post("/api/device-pairings", json={"name": "Synthetic desktop", "capabilities": ["notes"]}).json()
    desktop = TestClient(app).post("/bridge/pairings/approve", json={"id": started["id"], "code": started["code"], "seat": True}).json()
    # No `tasks` area on this device: neither the token nor the key may create a task.
    assert send(bearer(desktop["token"])).status_code == 403
    assert send(bearer(desktop["seat_token"])).status_code == 403


def app_session(native, user, device, app="projects"):
    """An app session of the desktop as its window gets one: a ticket over `native`'s bearer, then the exchange."""
    verifier = secrets.token_urlsafe(32)
    ticket = native.post(ISSUE, json={"app": app, "challenge": hashlib.sha256(verifier.encode()).hexdigest()})
    assert ticket.status_code == 200, ticket.text
    assert set(ticket.json()) == {"ticket", "expires"}
    window = web()
    made = window.post(EXCHANGE, json={"ticket": ticket.json()["ticket"], "verifier": verifier, "user_id": str(user["id"]),
                                       "device_id": device["device_id"], "app": app})
    assert made.status_code == 200, made.text
    assert "seat" not in made.text
    window.headers["X-Lumen-CSRF"] = made.json()["csrf"]
    return window, hashlib.sha256(window.cookies.get("lumen_session").encode()).hexdigest()


def asked(owner, window, project):
    """A question in a project conversation over an app session: the person starts it in the desktop's window.
    A question changes the project, so each one is asked of its current revision."""
    current = owner.get("/api/project-collections/" + project["id"]).json()["project"]
    made = start(window, current, question="Welche Quellen gibt es?")
    assert made.status_code == 200, made.text
    return task(made.json()["task"]["id"])


def test_an_app_session_issued_with_the_key_is_the_persons_and_one_with_the_device_token_alone_is_not(isolated_database, rust_server):
    owner, user = account()
    desktop = pair(owner)
    project = create(owner, "Projekt")
    # A device holds one session per app: each is used before the next replaces it.
    with_key, _ = app_session(bearer(desktop["seat_token"]), user, desktop)
    mine = asked(owner, with_key, project)
    assert mine["watched"] is True and mine["initiator_id"] == user["id"]
    me = with_key.get("/api/me").json()["user"]
    assert me["desktop_app"] == "projects" and me["device_id"] == desktop["device_id"] and me["capabilities"] == ["projects"]
    with_token, _ = app_session(bearer(desktop["token"]), user, desktop)
    theirs = asked(owner, with_token, project)
    assert theirs["watched"] is False and theirs["initiator_id"] is None
    # The session issued with the device token works as before: same profile, same reads.
    me = with_token.get("/api/me").json()["user"]
    assert me["desktop_app"] == "projects" and me["device_id"] == desktop["device_id"] and me["capabilities"] == ["projects"]
    assert with_token.get("/api/tasks/" + str(theirs["id"])).status_code == 200
    # A session the person's browser holds is hers however it began.
    typed = owner.post("/api/tasks", json=dict(prompt="Hallo", idempotency_key=str(uuid4()))).json()
    assert task(typed["id"])["watched"] is True


def test_a_renewal_never_upgrades_a_session_and_does_not_take_the_key(isolated_database, rust_server):
    owner, user = account()
    desktop = pair(owner)
    project = create(owner, "Projekt")
    token, key = bearer(desktop["token"]), bearer(desktop["seat_token"])
    plain, plain_hash = app_session(token, user, desktop)
    seated, seated_hash = app_session(key, user, desktop, "code")
    for app, digest in (("projects", plain_hash), ("code", seated_hash)):
        renewed = token.post(RENEW, json={"app": app, "session_hash": digest})
        assert renewed.status_code == 200, renewed.text
    # The key is no proof for a renewal.
    assert key.post(RENEW, json={"app": "projects", "session_hash": plain_hash}).status_code == 401
    assert key.post(RENEW, json={"app": "code", "session_hash": seated_hash}).status_code == 401
    # Renewed, the plain session is still not hers, and a session of hers stays hers.
    assert asked(owner, plain, project)["watched"] is False
    with connection() as db:
        rows = {row["app"]: row["seated"] for row in db.execute("SELECT app,seated FROM desktop_app_logins WHERE device_id=%s AND session_hash IS NOT NULL", (desktop["device_id"],)).fetchall()}
    assert rows == {"projects": False, "code": True}
    again, _ = app_session(key, user, desktop)
    assert asked(owner, again, project)["watched"] is True
    assert token.post(RENEW, json={"app": "projects", "session_hash": hashlib.sha256(again.cookies.get("lumen_session").encode()).hexdigest()}).status_code == 200
    assert asked(owner, again, project)["watched"] is True


def test_an_app_session_of_a_revoked_device_is_dead_with_or_without_the_key(isolated_database, rust_server):
    owner, user = account()
    desktop = pair(owner)
    project = create(owner, "Projekt")
    with_key, _ = app_session(bearer(desktop["seat_token"]), user, desktop)
    assert asked(owner, with_key, project)["watched"] is True
    assert owner.delete("/api/devices/" + desktop["device_id"]).status_code == 200
    current = owner.get("/api/project-collections/" + project["id"]).json()["project"]
    assert start(with_key, current).status_code in (401, 403)
    assert bearer(desktop["seat_token"]).post(ISSUE, json={"app": "projects", "challenge": "0" * 64}).status_code == 401
    # A new pairing replaces the key: a session of the old one does not live on.
    again = pair(owner, target=desktop["device_id"])
    assert start(with_key, current).status_code in (401, 403)
    assert asked(owner, app_session(bearer(again["seat_token"]), user, again)[0], project)["watched"] is True


def test_the_mark_of_a_session_is_written_where_the_ticket_is_issued_and_nowhere_else(isolated_database):
    writing = r"(?is)(INSERT\s+INTO\s+desktop_app_logins\s*\([^)]*seated|UPDATE\s+desktop_app_logins\s+SET\s[^\"]*?\bseated\s*=)"
    found = {path.name: len(re.findall(writing, path.read_text().split("#[cfg(test)]\nmod tests")[0])) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in found.items() if count} == {"auth_desktop.rs": 1}
    migrations = RUST.parent.parent / "server/migrations"
    assert sorted(path.name for path in migrations.glob("*.sql") if re.search(r"(?is)desktop_app_logins[^;]*\bseated\b", path.read_text())) == ["264_desktop_app_seat.sql"]


UNKNOWN = "Dieser Zugangsschlüssel ist dem Server nicht bekannt."


def test_a_secret_no_device_has_gets_the_one_answer_the_service_takes_for_an_unknown_key(isolated_database, rust_server):
    """The desktop's service falls back to the device token only on this answer, never on any 401
    (review 01.12.2026, Fund 1): a refusal for a revoked device or a failure stays what it is."""
    owner, user = account()
    first = pair(owner)
    second = pair(owner, target=first["device_id"])
    ticket = {"app": "projects", "challenge": hashlib.sha256(b"proof").hexdigest()}
    # A made-up secret, the key and the token a new pairing replaced: unknown, on both routes that take the key.
    for secret in ("x" * 64, first["seat_token"], first["token"]):
        answered = send(bearer(secret))
        assert answered.status_code == 401 and answered.json()["detail"] == UNKNOWN, (secret[:4], answered.text)
        issued = bearer(secret).post(ISSUE, json=ticket)
        assert issued.status_code == 401 and issued.json()["detail"] == UNKNOWN, issued.text
    # Every route that takes the device token alone keeps its generic text, even for the same secret.
    for path in ("/bridge/me", "/bridge/sync"):
        generic = bearer("x" * 64).get(path)
        assert generic.status_code == 401 and generic.json()["detail"] != UNKNOWN, path
    # The live key and token are known, and so are those of a revoked device (a different refusal).
    assert send(bearer(second["seat_token"])).status_code == 200
    assert owner.delete("/api/devices/" + second["device_id"]).status_code == 200
    for secret in (second["seat_token"], second["token"]):
        revoked = send(bearer(secret))
        assert revoked.status_code == 401 and revoked.json()["detail"] != UNKNOWN, revoked.text
        assert bearer(secret).post(ISSUE, json=ticket).json()["detail"] != UNKNOWN


DECISION = "Eine Bestätigung gilt nur mit dem Schlüssel der Person."


def test_a_decision_over_a_device_session_needs_the_persons_key(isolated_database, rust_server):
    """Review 01.12.2026, Fund 4: a program with the device token alone must not say yes for her."""
    owner, user = account()
    desktop = pair(owner)
    token, key = bearer(desktop["token"]), bearer(desktop["seat_token"])
    made = send(token).json()["id"]
    for path in (f"/bridge/tasks/{made}/approvals/proposal/{uuid4()}", f"/bridge/tasks/{made}/approvals/call/{uuid4()}"):
        for allow in (True, False):
            denied = token.post(path, json={"allow": allow})
            assert denied.status_code == 403 and DECISION in denied.json()["detail"], (path, denied.text)
            assert "neu verbinden" in denied.json()["detail"] and "Verbindung wiederherstellen" in denied.json()["detail"]
            # Past the check of the key the request goes on to its own business: no such proposal or call.
            reached = key.post(path, json={"allow": allow})
            assert reached.status_code in (404, 409) and DECISION not in reached.text, (path, reached.status_code, reached.text)
    # The key changes nothing about what the device may do: without the `approvals` right neither credential decides.
    started = owner.post("/api/device-pairings", json={"name": "Ohne Freigabe", "capabilities": ["tasks", "services"]}).json()
    plain = TestClient(app).post("/bridge/pairings/approve", json={"id": started["id"], "code": started["code"], "seat": True}).json()
    for secret in (plain["token"], plain["seat_token"]):
        refused = bearer(secret).post(f"/bridge/tasks/{made}/approvals/proposal/{uuid4()}", json={"allow": True})
        assert refused.status_code == 403 and DECISION not in refused.text, refused.text
    # Listing what waits is reading, and takes the device token alone.
    assert token.get(f"/bridge/tasks/{made}/approvals").status_code == 200


def test_a_follow_up_with_the_device_token_is_not_watched_even_after_a_watched_task(isolated_database, rust_server):
    """The mark is a property of the request, never inherited from the conversation (the report's test 4)."""
    owner, user = account()
    desktop = pair(owner)
    token, key = bearer(desktop["token"]), bearer(desktop["seat_token"])
    first = send(key).json()["id"]
    assert task(first)["watched"] is True
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='x',lease_until=NULL WHERE id=%s", (first,))
    second = send(token, parent_id=first)
    assert second.status_code == 200, second.text
    assert task(second.json()["id"])["watched"] is False and task(second.json()["id"])["initiator_id"] is None
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='y',lease_until=NULL WHERE id=%s", (second.json()["id"],))
    third = send(key, parent_id=second.json()["id"])
    assert third.status_code == 200 and task(third.json()["id"])["watched"] is True
    # There is no rerun over a device: the person's browser reruns, as the person.
    assert token.post(f"/bridge/tasks/{first}/rerun", json={}).status_code in (404, 405)


def listed(owner, device):
    return next(row for row in owner.get("/api/devices").json() if row["id"] == device)


def test_the_device_list_says_whether_the_desktop_holds_the_key(isolated_database, rust_server):
    owner, _ = account()
    with_key = pair(owner)
    without = pair(owner, seat=None)
    exported = owner.post("/api/devices", json={"name": "Exportiert"}).json()
    assert listed(owner, with_key["device_id"])["conversation_key"] is True
    assert listed(owner, without["device_id"])["conversation_key"] is False
    assert listed(owner, exported["id"])["conversation_key"] is False
    # Only whether, never the key or its hash.
    assert "seat" not in json.dumps({k: v for k, v in listed(owner, with_key["device_id"]).items() if k != "conversation_key"})
    # A new pairing that does not ask for it takes it away, and the list says so.
    pair(owner, target=with_key["device_id"], seat=None)
    assert listed(owner, with_key["device_id"])["conversation_key"] is False


def test_a_pairing_is_confirmed_once_and_an_expired_one_changes_nothing(isolated_database, rust_server):
    owner, _ = account()
    first = pair(owner)
    # Confirmed twice (a lost answer, a replay): the second is gone and the key of the first stays.
    started = owner.post("/api/device-pairings", json={"name": "Wieder", "target_device_id": first["device_id"]}).json()
    ask = {"id": started["id"], "code": started["code"], "seat": True}
    done = TestClient(app).post("/bridge/pairings/approve", json=ask)
    assert done.status_code == 200 and done.json()["seat_token"] != first["seat_token"]
    again = TestClient(app).post("/bridge/pairings/approve", json=ask)
    assert again.status_code == 410, again.text
    assert stored(first["device_id"])["seat_hash"] == hashlib.sha256(done.json()["seat_token"].encode()).hexdigest()
    # Expired before it was confirmed: gone, and neither token nor key of the live pairing changes.
    live = done.json()
    pending = owner.post("/api/device-pairings", json={"name": "Abgelaufen", "target_device_id": first["device_id"]}).json()
    with connection() as db:
        db.execute("UPDATE device_pairings SET expires=now()-interval '1 minute' WHERE id=%s", (pending["id"],))
    late = TestClient(app).post("/bridge/pairings/approve", json={"id": pending["id"], "code": pending["code"], "seat": True})
    assert late.status_code == 410, late.text
    assert stored(first["device_id"])["seat_hash"] == hashlib.sha256(live["seat_token"].encode()).hexdigest()
    assert send(bearer(live["seat_token"])).status_code == 200 and send(bearer(live["token"])).status_code == 200
    # A wrong code for a live request is the same refusal, and the request stays open for the right one.
    open_one = owner.post("/api/device-pairings", json={"name": "Offen"}).json()
    wrong = TestClient(app).post("/bridge/pairings/approve", json={"id": open_one["id"], "code": "x" * 43, "seat": True})
    assert wrong.status_code == 410
    right = TestClient(app).post("/bridge/pairings/approve", json={"id": open_one["id"], "code": open_one["code"], "seat": True})
    assert right.status_code == 200 and right.json()["seat_token"]


def test_a_ticket_issued_before_a_new_pairing_is_no_session_after_it(isolated_database, rust_server):
    """The window the review named: a ticket marked by a key must not outlive the pairing that replaced the key."""
    owner, user = account()
    first = pair(owner)
    verifier = secrets.token_urlsafe(32)
    ticket = bearer(first["seat_token"]).post(ISSUE, json={"app": "projects", "challenge": hashlib.sha256(verifier.encode()).hexdigest()})
    assert ticket.status_code == 200
    with connection() as db:
        assert db.execute("SELECT seated FROM desktop_app_logins WHERE device_id=%s", (first["device_id"],)).fetchone()["seated"] is True
    pair(owner, target=first["device_id"])
    spent = web().post(EXCHANGE, json={"ticket": ticket.json()["ticket"], "verifier": verifier, "user_id": str(user["id"]),
                                       "device_id": first["device_id"], "app": "projects"})
    assert spent.status_code == 403, spent.text
    # And the old key can no more ask for one.
    assert bearer(first["seat_token"]).post(ISSUE, json={"app": "projects", "challenge": "0" * 64}).status_code == 401


def test_sessions_and_tickets_of_before_the_migration_read_as_issued_without_the_key(isolated_database, rust_server):
    with connection() as db:
        column = db.execute("SELECT is_nullable,column_default FROM information_schema.columns WHERE table_name='desktop_app_logins' AND column_name='seated'").fetchone()
        assert column["is_nullable"] == "NO" and column["column_default"] == "false"
        tasks = db.execute("SELECT is_nullable,column_default FROM information_schema.columns WHERE table_name='tasks' AND column_name='device_key_missing'").fetchone()
        assert tasks["is_nullable"] == "NO" and tasks["column_default"] == "false"
    owner, user = account()
    desktop = pair(owner, seat=None)
    project = create(owner, "Projekt")
    window, _ = app_session(bearer(desktop["token"]), user, desktop)
    with connection() as db:
        # The row as a session of before 264 is read: written without the column, which then holds its default.
        db.execute("UPDATE desktop_app_logins SET seated=DEFAULT WHERE device_id=%s", (desktop["device_id"],))
    assert window.get("/api/me").status_code == 200
    assert asked(owner, window, project)["watched"] is False

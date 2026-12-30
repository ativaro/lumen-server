"""Web Push (`rust/src/web_push.rs`, migration 436): a browser she switched on gets her Mitteilungen.

No real push service: the debug build sends to a stand-in on localhost (LUMEN_TEST_WEB_PUSH) with the headers and the
body it would have sent. This file is the browser in it: it decrypts the body (RFC 8291) and checks the server's proof
(RFC 8292) on its own.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from push_browser import Browser, b64, point, unb64
import native_worker
from accounts import new_session, no_quiet
from database import connection
from rust_tool_fixture import drive_tools as drive_tools, native_routines as native_routines  # noqa: F401  (fixtures)
from test_answer_notice import WAITS, api as api, asking, choose, decide_plan, enrolled, goes_on, going_out  # noqa: F401
from test_answer_notice import held_and_allowed, holds, notices, others_chat, planning as planning, pushed  # noqa: F401
from test_auth import account
from test_infrastructure import target as target  # noqa: F401  (fixture: a throw-away sshd)
from test_rust_api import auth, rust_server as rust_server
from test_rust_mobile_push import TOKEN, no_real_apns as no_real_apns, push_api as push_api  # noqa: F401
from test_rust_mobile_push import push_settings as push_settings, run_native  # noqa: F401
from test_rust_subtask import settle
from test_taskexec import run, submit
from test_taskexec_tools import call, value
from test_vault_remote_unlock import mobile

PATH = "/api/web-push"


class PushService:
    """What a browser maker's push service would be asked."""

    def __init__(self):
        self.status = 201
        # Per path: the answers before `status` again, and the paths whose POST gets none until `release`.
        self.once = {}
        self.hang = set()
        self.released = threading.Event()
        self.requests = []
        self.connections = []
        self.arrived = threading.Condition()
        service = self

        class Handler(BaseHTTPRequestHandler):
            # As a push service does: one connection takes the next message too.
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                body = self.rfile.read(int(self.headers["content-length"]))
                with service.arrived:
                    service.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                    service.connections.append((self.path, self.client_address[1]))
                    queued = service.once.get(self.path)
                    status = queued.pop(0) if queued else service.status
                    service.arrived.notify_all()
                if self.path in service.hang:
                    service.released.wait(60)
                try:
                    self.send_response(status)
                    self.send_header("content-length", "0")
                    self.end_headers()
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.block_on_close = False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def of(self, browser):
        with self.arrived:
            return [request for request in self.requests if request[0] == browser.path]

    def wait(self, browser, count, timeout=60):
        """Until this browser got so many; the time only guards a hang."""
        with self.arrived:
            assert self.arrived.wait_for(lambda: len(self.of(browser)) >= count, timeout=timeout), len(self.requests)
        return self.of(browser)


def proof(request, audience, subject="http://testserver"):
    """RFC 8292: the server signed for this push service with the key it names. Returns that key."""
    header = request[1]["authorization"]
    assert header.startswith("vapid t=")
    token, key = header[len("vapid t="):].split(", k=")
    signed, signature = token.rsplit(".", 1)
    raw = unb64(signature)
    assert len(raw) == 64
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(key)).verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
        signed.encode(), ec.ECDSA(hashes.SHA256()))
    head, claims = (json.loads(unb64(part)) for part in signed.split("."))
    assert head == {"typ": "JWT", "alg": "ES256"}
    assert claims["aud"] == audience and claims["sub"] == subject
    assert time.time() < claims["exp"] <= time.time() + 86400
    return key


@pytest.fixture
def push_service(monkeypatch):
    service = PushService()
    monkeypatch.setenv("LUMEN_TEST_WEB_PUSH", service.url)
    yield service
    service.released.set()
    service.server.shutdown()
    service.server.server_close()


@pytest.fixture
def server(push_service, isolated_database, request):
    """The API with the stand-in, on its own database: the only pending notices are the test's."""
    return request.getfixturevalue("rust_server"), push_service


def another_session(user):
    with connection() as db:
        token, csrf = new_session(db, user["id"])
    return {"Cookie": "lumen_session=" + token, "Origin": "http://testserver", "X-Lumen-CSRF": csrf}


def switch_on(api, headers, browser, **more):
    return api.put(PATH, headers=headers, json=browser.registration(**more))


def enabled(api, headers):
    reply = api.get(PATH, headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()["enabled"]


def rows(user):
    with connection() as db:
        return db.execute("SELECT session_hash,subscription_cipher FROM web_push_subscriptions WHERE user_id=%s",
                          (user["id"],)).fetchall()


def test_only_a_signed_in_browser_reaches_web_push(server):
    api, service = server
    owner, user = account()
    phone = mobile(user)
    assert api.get(PATH).status_code == 401
    body = Browser().registration()
    for method in ("GET", "PUT", "DELETE"):
        reply = api.request(method, PATH, headers=auth(phone), json={"GET": None, "PUT": body, "DELETE": {}}[method])
        assert reply.status_code == 403, (method, reply.text)
    unproven = {k: v for k, v in auth(owner).items() if k != "X-Lumen-CSRF"}
    assert api.put(PATH, headers=unproven, json=body).status_code == 403
    assert api.put(PATH, headers={**auth(owner), "Origin": "https://fremd.invalid"}, json=body).status_code == 403
    first = api.get(PATH, headers=auth(owner)).json()
    assert first["enabled"] is False and len(unb64(first["key"])) == 65 and unb64(first["key"])[0] == 4
    assert api.get(PATH, headers=auth(owner)).json()["key"] == first["key"], "one key pair for the server"
    assert service.requests == [] and rows(user) == []


def test_switching_on_sends_one_real_message_and_then_keeps_the_browser(server):
    api, service = server
    owner, user = account()
    browser = Browser()
    public = api.get(PATH, headers=auth(owner)).json()["key"]
    reply = switch_on(api, auth(owner), browser)
    assert reply.status_code == 200 and reply.json() == {"enabled": True}, reply.text
    [request] = service.of(browser)
    assert (request[1]["ttl"], request[1]["urgency"]) == ("60", "high")
    # The name a message is replaced under is not readable.
    assert len(request[1]["topic"]) == 32 and request[1]["topic"] != "lumen-on"
    assert proof(request, "https://fcm.googleapis.com") == public
    assert browser.read(request) == {"title": "Lumen: Mitteilungen sind eingeschaltet", "tag": "lumen-on",
                                     "url": "/?app=settings&section=notifications", "always": True}
    assert enabled(api, auth(owner))
    [row] = rows(user)
    for secret in (browser.endpoint, browser.registration()["auth"], "fcm.googleapis.com"):
        assert secret not in row["subscription_cipher"], "the subscription is stored encrypted"


@pytest.mark.parametrize("status", [403, 404, 410, 429, 503])
def test_a_browser_whose_push_service_takes_nothing_is_not_kept(server, status):
    api, service = server
    owner, user = account()
    service.status = status
    reply = switch_on(api, auth(owner), Browser())
    assert reply.status_code == 502 and "Push-Dienst" in reply.json()["detail"], reply.text
    assert rows(user) == [] and not enabled(api, auth(owner))


def test_a_private_or_plain_address_is_refused_and_never_called(server):
    api, service = server
    owner, user = account()
    for address in ("http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://10.1.2.3/x",
                    "https://169.254.169.254/x", "https://[::1]/x", "https://2130706433/x",
                    "https://name@push.example.net/x", "https://push.example.net:8443/x", "file:///etc/hosts"):
        reply = api.put(PATH, headers=auth(owner), json={**Browser().registration(), "endpoint": address})
        assert reply.status_code == 400, (address, reply.text)
    for change in ({"p256dh": b64(b"\x04" * 40)}, {"auth": b64(b"short")}, {"endpoint": "https://a.invalid/" + "x" * 2100}):
        assert api.put(PATH, headers=auth(owner), json={**Browser().registration(), **change}).status_code == 400
    assert api.put(PATH, headers=auth(owner), json={**Browser().registration(), "extra": 1}).status_code == 422
    assert service.requests == [] and rows(user) == []


def test_one_browser_belongs_to_one_person_and_a_page_load_never_switches_on(server):
    api, service = server
    anna, anna_user = account()
    ben, ben_user = account()
    browser = Browser()
    # Loading a page switches nothing on.
    assert switch_on(api, auth(anna), browser, renew=True).json() == {"enabled": False}
    assert service.requests == [] and rows(anna_user) == []

    assert switch_on(api, auth(anna), browser).status_code == 200
    # Her session ends after seven days: after signing in again, loading the page keeps what she switched on.
    again = another_session(anna_user)
    assert not enabled(api, again)
    assert switch_on(api, again, browser, renew=True).json() == {"enabled": True}
    assert enabled(api, again) and not enabled(api, auth(anna)) and len(rows(anna_user)) == 1
    assert len(service.of(browser)) == 1, "renewing sends nothing"

    # Someone else signs in on this browser: nothing of Anna's goes there from then on.
    assert switch_on(api, auth(ben), browser, renew=True).json() == {"enabled": False}
    assert rows(anna_user) == [] and rows(ben_user) == []
    assert switch_on(api, again, browser).status_code == 200
    assert switch_on(api, auth(ben), browser).status_code == 200
    assert rows(anna_user) == [] and len(rows(ben_user)) == 1
    # The browser made a new address for the same session: the old one goes.
    fresh = Browser()
    assert switch_on(api, auth(ben), fresh, renew=True).json() == {"enabled": True}
    assert len(rows(ben_user)) == 1


def test_off_in_this_browser_or_in_all(server):
    api, _ = server
    owner, user = account()
    other, other_user = account()
    second, third = another_session(user), another_session(user)
    browsers = [Browser(), Browser("updates.push.services.mozilla.com", "/wpush/v2/"), Browser()]
    for headers, browser in zip((auth(owner), second, third), browsers):
        assert switch_on(api, headers, browser).status_code == 200
    assert switch_on(api, auth(other), Browser()).status_code == 200

    def off(headers, **body):
        reply = api.request("DELETE", PATH, headers=headers, json=body)
        assert reply.status_code == 200 and reply.json() == {"enabled": False}, reply.text

    off(auth(owner))
    assert len(rows(user)) == 2 and not enabled(api, auth(owner)) and enabled(api, second)
    # A browser she signed in to again names its address.
    off(auth(owner), endpoint=browsers[1].endpoint)
    assert len(rows(user)) == 1 and enabled(api, third)
    off(auth(other), endpoint=browsers[2].endpoint)
    assert len(rows(user)) == 1, "another person's address is not hers to switch off"
    assert switch_on(api, auth(other), Browser()).status_code == 200
    # A browser with nothing switched on learns that another one is: there „In allen Browsern ausschalten“ shows.
    fourth = another_session(user)
    said = api.get(PATH, headers=fourth).json()
    assert (said["enabled"], said["any"]) == (False, True), said
    off(fourth, all=True)
    assert rows(user) == [] and api.get(PATH, headers=fourth).json()["any"] is False
    assert api.get(PATH, headers=auth(other)).json()["any"] is True, "only her own"


def test_logout_and_a_blocked_account_end_the_subscription(server):
    api, _ = server
    owner, user = account()
    admin, admin_user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (admin_user["id"],))
    assert switch_on(api, auth(owner), Browser()).status_code == 200
    assert api.post("/api/auth/logout", headers=auth(owner), json={}).status_code == 200
    assert rows(user) == []
    assert switch_on(api, another_session(user), Browser()).status_code == 200
    reply = api.post(f"/api/people/{user['id']}/disable", headers=auth(admin), json={})
    assert reply.status_code == 200, reply.text
    assert rows(user) == []


def notice(chat_of):
    with connection() as db:
        return db.execute("SELECT id,push_pending FROM notifications WHERE origin->>'id'=%s AND user_id=%s",
                          chat_of).fetchone()


def until(holds, what):
    """A state of the server, not a time; the bound only guards a hang."""
    deadline = time.monotonic() + 60
    while not holds():
        assert time.monotonic() < deadline, what
        time.sleep(.05)


def chat_with(api, sender, person):
    reply = api.post("/api/chats", headers=auth(sender), json={"person": str(person["id"])})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


def write(api, sender, chat, text):
    reply = api.post(f"/api/chats/{chat}/messages", headers=auth(sender),
                     json={"text": text, "reply_to": None, "key": str(uuid4())})
    assert reply.status_code == 200, reply.text


def test_without_apns_a_chat_message_reaches_the_browser_with_the_name_and_never_the_words(server):
    api, service = server
    anna, anna_user = account()
    ben, ben_user = account()
    with connection() as db:
        db.execute("UPDATE users SET name='Anna' WHERE id=%s", (anna_user["id"],))
    no_quiet(ben)
    browser, apple = Browser(), Browser("web.push.apple.com", "/")
    assert switch_on(api, auth(ben), browser).status_code == 200
    assert switch_on(api, another_session(ben_user), apple).status_code == 200
    chat = chat_with(api, anna, ben_user)
    write(api, anna, chat, "Geheimer Wortlaut")
    first = service.wait(browser, 2)[1]
    message = browser.read(first)
    assert message["title"] == "Lumen: Neue Nachricht von Anna"
    assert message["tag"] == f"lumen-chat-{chat}" and message["ring"] is False and message["always"] is False
    assert message["url"].startswith(f"/?app=chat&chat={chat}&message=")
    assert not message["url"].endswith("=new"), "nothing unread before it: at the message"
    assert "Wortlaut" not in json.dumps(message)
    identity = notice((chat, ben_user["id"]))["id"]
    assert len(first[1]["topic"]) == 32 and first[1]["topic"] != f"lumen-notification-{identity}"
    assert 0 < int(first[1]["ttl"]) <= 86400 and first[1]["urgency"] == "high"
    proof(first, "https://fcm.googleapis.com")
    assert apple.read(service.wait(apple, 2)[1])["always"] is True, "Safari shows every message"
    until(lambda: not notice((chat, ben_user["id"]))["push_pending"], "the notice stays open")

    write(api, anna, chat, "Noch eine")
    second = browser.read(service.wait(browser, 3)[2])
    assert second["tag"] == f"lumen-chat-{chat}"
    # The first is still unread: the tap opens the chat at „Neu ab hier“.
    assert second["url"] == f"/?app=chat&chat={chat}&message=new"


def test_a_gone_browser_is_deleted_a_busy_one_is_kept_and_a_signed_out_one_gets_nothing(server):
    api, service = server
    anna, _ = account()
    ben, ben_user = account()
    cleo, cleo_user = account()
    no_quiet(ben)
    no_quiet(cleo)
    gone, barrier = Browser(), Browser()
    assert switch_on(api, auth(ben), gone).status_code == 200
    chat = chat_with(api, anna, ben_user)
    service.status = 410
    write(api, anna, chat, "Eins")
    service.wait(gone, 2)
    until(lambda: rows(ben_user) == [], "a gone subscription stays")
    assert notice((chat, ben_user["id"]))["push_pending"], "nothing took it"

    service.status = 201
    busy = Browser()
    assert switch_on(api, auth(ben), busy).status_code == 200
    service.status = 429
    write(api, anna, chat, "Zwei")
    service.wait(busy, 2)
    until(lambda: len(rows(ben_user)) == 1, "a busy push service costs nothing")
    assert notice((chat, ben_user["id"]))["push_pending"]

    service.status = 201
    assert api.post("/api/auth/logout", headers=auth(ben), json={}).status_code == 200
    assert switch_on(api, auth(cleo), barrier).status_code == 200
    before = len(service.of(busy))
    other = chat_with(api, anna, ben_user)
    write(api, anna, other, "Drei")
    write(api, anna, chat_with(api, anna, cleo_user), "Schranke")
    # Cleo's later message is out: the sender has passed Ben's.
    service.wait(barrier, 2)
    assert len(service.of(busy)) == before


@pytest.mark.parametrize("case", ["both", "browser_fails", "phone_busy", "browser_alone_fails"])
def test_phones_and_browsers_get_one_notice_once(push_service, push_api, case):
    """The sender's own pass (`push_background::tests::browsers_contract`) with a stand-in for Apple and for the
    browser's push service: what failed for one never rings the other again."""
    api, _ = push_api
    owner, user = account()
    if case != "browser_alone_fails":
        phone = mobile(user)
        assert api.put("/api/mobile/push", headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 200
    browser = Browser()
    assert switch_on(api, auth(owner), browser).status_code == 200
    with connection() as db:
        identity = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after,push_mode) "
            "VALUES(%s,%s,'Private subject','Private message','result',true,now()-interval '1 second','immediate') "
            "RETURNING id", (user["id"], user["data_owner"])).fetchone()["id"]
    push_service.status = 500 if case in ("browser_fails", "browser_alone_fails") else 201
    run_native("browsers_contract", user=user["id"], notice=identity, case=case)
    # One message of switching on, then one for the notice, however often the sender passed it.
    [_, sent] = push_service.of(browser)
    assert browser.read(sent)["title"] == "Lumen: Neue Mitteilungen warten auf dich."
    assert browser.read(sent)["url"] == "/?app=notifications"
    assert "Private" not in json.dumps(browser.read(sent))


IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/18.1 Mobile/15E148 Safari/604.1")
MAC = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
       "Version/18.1 Safari/605.1.15")


@pytest.mark.parametrize("app", ["connected", "deleted", "none"])
def test_an_iphone_whose_app_is_connected_is_not_told_twice(push_service, push_api, app):
    """Lumen on the Home Screen of an iPhone takes Web Push as well. Apple's push host says nothing about the device
    (Safari on a Mac has it too): the iPhone is known by what it said it is when it was switched on."""
    api, _ = push_api
    owner, user = account()
    if app != "none":
        phone = mobile(user)
        assert api.put("/api/mobile/push", headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 200
    iphone, mac = Browser("web.push.apple.com", "/"), Browser("web.push.apple.com", "/")
    assert switch_on(api, {**auth(owner), "User-Agent": IPHONE}, iphone).status_code == 200
    assert switch_on(api, {**another_session(user), "User-Agent": MAC}, mac).status_code == 200
    with connection() as db:
        identity = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,push_pending,push_after,push_mode) "
            "VALUES(%s,%s,'Subject','Message','result',true,now()-interval '1 second','immediate') RETURNING id",
            (user["id"], user["data_owner"])).fetchone()["id"]
    case = {"connected": "both", "deleted": "app_deleted", "none": "no_app"}[app]
    run_native("browsers_contract", user=user["id"], notice=identity, case=case)
    # One message of switching on, and one for the notice where no app takes it.
    assert len(push_service.of(mac)) == 2
    assert len(push_service.of(iphone)) == (1 if app == "connected" else 2)


QUESTION = "Wann fährt der letzte Zug?"
ASKS = "Lumen hat eine Frage an dich."


def due(notice):
    with connection() as db:
        db.execute("UPDATE notifications SET push_after=now() WHERE id=%s", (notice["id"],))


def with_both(api, owner, user):
    """A phone that can receive hints and a browser with Mitteilungen switched on, both of this person."""
    phone, _ = enrolled(api, user)
    no_quiet(owner)
    browser = Browser()
    assert switch_on(api, auth(owner), browser).status_code == 200
    return phone, browser


def arrived(push_service, browser):
    """The titles of the messages after the one of switching on."""
    return [browser.read(request)["title"] for request in push_service.of(browser)[1:]]


@pytest.mark.parametrize("case", ["phone_asked", "browser_asked", "chosen"])
def test_an_answer_goes_to_the_kind_of_device_that_asked(push_service, push_api, monkeypatch, case):
    api, _ = push_api
    monkeypatch.setattr(native_worker, "respond", lambda *_: "Um 23:12 Uhr.")
    owner, user = account()
    phone, browser = with_both(api, owner, user)
    if case == "chosen":
        choose(owner, result="immediate")
    identity = submit(phone if case == "phone_asked" else owner, QUESTION)
    assert run(identity)["state"] == "completed"
    (notice,) = notices(user)
    assert notice["source_key"] == "task-result:" + identity and pushed(notice) == ("immediate", True, False)
    due(notice)
    run_native("browsers_contract", user=user["id"], notice=notice["id"], case=case)
    assert arrived(push_service, browser) == ([] if case == "phone_asked" else ["Lumen: Neue Mitteilungen warten auf dich."])


@pytest.mark.parametrize("asked_on", ["phone", "browser"])
def test_what_waits_for_her_is_asked_as_a_question_where_she_asked(push_service, push_api, monkeypatch, tmp_path, asked_on):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    api, _ = push_api
    anna, chat = others_chat()
    owner, user = anna.client, anna.account
    phone, browser = with_both(api, owner, user)
    monkeypatch.setattr(native_worker, "respond", holds(chat, 2))
    identity = submit(phone if asked_on == "phone" else owner, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    # Said once, with the answer: the steps themselves stay in Lumen.
    (notice,) = going_out(user)
    assert (notice["source_key"], notice["body"]) == ("task-approval:" + identity, WAITS)
    due(notice)
    run_native("browsers_contract", user=user["id"], notice=notice["id"], case=asked_on + "_asked", alert=ASKS)
    assert arrived(push_service, browser) == ([] if asked_on == "phone" else [ASKS])


def test_a_run_a_restart_interrupted_says_that_what_it_prepared_still_waits(push_service, push_api, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    api, _ = push_api
    anna, chat = others_chat()
    owner, user = anna.client, anna.account
    phone, browser = with_both(api, owner, user)
    monkeypatch.setattr(native_worker, "respond", holds(chat, 2))
    identity = submit(phone, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    with connection() as db:
        # As a restart finds it: still running, with no further start left, and nothing said yet.
        db.execute("DELETE FROM notifications WHERE user_id=%s", (user["id"],))
        db.execute("""UPDATE tasks SET state='running',lease_until=now()-interval '1 second',
                      engine_trace=jsonb_set(coalesce(engine_trace,'{}'),'{resume}','{"count":3}') WHERE id=%s""", (identity,))
    native_worker.recover_expired()
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (identity,)).fetchone()["state"] == "interrupted"
    (notice,) = going_out(user)
    assert (notice["source_key"], notice["title"]) == ("task-approval:" + identity, WAITS), notice


@pytest.mark.parametrize("seen", ["conversation", "page of the run", "chat"])
def test_a_visible_window_has_seen_the_answer_to_a_question_from_the_browser(push_service, push_api, monkeypatch, seen):
    from test_answer_notice import joined

    api, _ = push_api
    monkeypatch.setattr(native_worker, "respond", lambda *_: "Um 23:12 Uhr.")
    owner, user = account()
    phone, browser = with_both(api, owner, user)
    chat = joined(user)
    asked = api.post(f"/api/chats/{chat}/lumen", headers=auth(owner), json={"key": str(uuid4()), "prompt": QUESTION})
    assert asked.status_code == 200, asked.text
    identity = asked.json()["task"]
    with connection() as db:
        conversation = db.execute("SELECT conversation_id FROM tasks WHERE id=%s", (identity,)).fetchone()["conversation_id"]
    path = {"conversation": f"/api/conversations/{conversation}", "page of the run": f"/api/tasks/{identity}",
            "chat": f"/api/chats/{chat}"}[seen]

    def look(headers):
        reply = api.get(path, headers=headers)
        assert reply.status_code == 200, reply.text

    assert run(identity)["state"] == "completed"
    # A page in the background fetches too, and her phone is not the device that asked.
    look(auth(owner))
    look({**auth(phone), "X-Lumen-Visible": "1"})
    (notice,) = notices(user)
    assert pushed(notice) == ("immediate", True, False)
    look({**auth(owner), "X-Lumen-Visible": "1"})
    if seen == "chat":
        # A visible chat also fetches other chats, closed panels and runs outside the viewport.
        assert pushed(notices(user)[0]) == ("immediate", True, False)
        for room, state in ((joined(user, "Anderer Chat"), "completed"), (chat, "waiting_approval"), (chat, "completed")):
            assert pushed(notices(user)[0]) == ("immediate", True, False)
            reply = api.post(f"/api/chats/{room}/read", headers={**auth(owner), "X-Lumen-Visible": "1"},
                             json={"shown": {"task": identity, "state": state}})
            assert reply.status_code == 200, reply.text
    assert pushed(notices(user)[0]) == ("immediate", False, True)


@pytest.mark.parametrize("case", ["switch_on", "switch_off", "chosen_for_results"])
def test_the_report_about_what_she_allowed_reaches_the_browser_that_asked(push_service, push_api, monkeypatch, tmp_path, case):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    from test_chat_lumen import person
    from test_held_changes import others_words_read

    api, _ = push_api
    anna, ben = person("Anna"), person("Ben")
    owner, user = anna.client, anna.account
    phone, browser = with_both(api, owner, user)
    prompts = []
    monkeypatch.setattr(native_worker, "respond", lambda task: prompts.append(task["prompt"]) or "Die Notiz ist angelegt.")
    if case == "switch_on":
        turn_on(owner)
    if case == "chosen_for_results":
        choose(owner, result="immediate")
    turn = others_words_read(anna, ben)
    with connection() as db:
        # As `task_create::mark` leaves a question typed in a browser with Mitteilungen switched on.
        turn = db.execute("UPDATE tasks SET asked=true,watched=true,initiator_id=%s,tool_device_id=NULL,"
                          "engine_trace=coalesce(engine_trace,'{}')||'{\"asked_browser\":true}' WHERE id=%s RETURNING *",
                          (user["id"], turn["id"])).fetchone()
    woken = held_and_allowed(api, owner, phone, turn, "Ablage")
    # It gave the turn no device and no right: only the hint knows that the question came from a browser.
    assert woken["engine_trace"]["asked_browser"] is True and "asked_on" not in woken["engine_trace"]
    assert woken["tool_device_id"] is None and not woken["asked"]
    native_worker.execute(str(woken["id"]))
    assert settle(woken["id"])["state"] == "completed", settle(woken["id"])["error"]
    (prompt,) = prompts
    assert "erreicht sie" in prompt, prompt
    (notice,) = [row for row in notices(user) if row["source_key"].startswith("task-")]
    assert notice["source_key"] == f"task-result:{woken['id']}" and pushed(notice) == ("immediate", True, False)
    reply = api.get(f"/api/conversations/{woken['conversation_id']}", headers={**auth(owner), "X-Lumen-Visible": "1"})
    assert reply.status_code == 200, reply.text
    # With her switch, or her own delivery for results, the report is owed to her phone as well: a window that shows it
    # does not take it from there.
    to_phone = case != "switch_off"
    assert pushed(notices(user)[-1])[1:] == ((True, False) if to_phone else (False, True))
    if to_phone:
        all_due(user)
        # The report reaches her phone beside the browser. What she allowed herself is read, so it says nothing.
        assert [alert for _, alert in sender(user)] == ["Lumen: Neue Mitteilungen warten auf dich."]
    if case == "switch_on":
        # So does what Lumen reports itself in the run that goes on after her Erlaubnis.
        with connection() as db:
            db.execute("INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,task_id,push_pending,push_after,push_mode) "
                       "VALUES(%s,%s,'Private subject','Private message','message',%s,%s,true,now(),'immediate')",
                       (user["id"], user["data_owner"], f"task-message:{woken['id']}", woken["id"]))
        assert [alert for _, alert in sender(user)] == ["Lumen: Neue Mitteilungen warten auf dich."]


@pytest.mark.parametrize("language,accept,decline,later", [
    ("de", "Annehmen", "Ablehnen", "Später"), ("en", "Accept", "Decline", "Later"),
])
def test_a_ringing_call_offers_two_buttons_and_every_message_names_its_notice(server, language, accept, decline, later):
    api, service = server
    owner, user = account()
    caller, other = account()
    direct = chat_with(api, caller, user)
    group = api.post("/api/chats", headers=auth(caller),
                     json=dict(name="Gartenhaus", icon="house", people=[str(user["id"])])).json()["id"]
    browser = Browser()
    owner.put("/api/sync-preferences", json={"revision": 0, "enabled": False,
                                             "profile": {"language": language}}).raise_for_status()
    assert switch_on(api, auth(owner), browser).status_code == 200

    def told(chat, ring, title="Private subject"):
        before = len(service.of(browser))
        meeting = uuid4()
        with connection() as db:
            db.execute("INSERT INTO chat_meetings(id,chat_id,created_by) VALUES(%s,%s,%s)", (meeting, chat, other["id"]))
            identity = db.execute(
                "INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,origin,push_pending,push_after,push_mode) "
                "VALUES(%s,%s,%s,'Private message','message',%s,"
                "jsonb_build_object('kind','chat','id',%s::text,'meeting',%s::text)"
                "||CASE WHEN %s THEN jsonb_build_object('ring',to_char((now()+interval '2 minutes') AT TIME ZONE 'UTC',"
                "'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')) ELSE '{}'::jsonb END,true,now(),'immediate') RETURNING id",
                (user["id"], user["data_owner"], title, f"meeting:{meeting}", chat, str(meeting), ring)).fetchone()["id"]
            db.execute("SELECT pg_notify('lumen_push','')")
        request = service.wait(browser, before + 1)[before]
        message = browser.read(request)
        assert message["id"] == identity and message["ring"] is ring
        if ring:
            # The push service drops it when the ringing is over: no „ruft an“ arrives after the call.
            assert 100 < int(request[1]["ttl"]) <= 120, request[1]["ttl"]
        return message

    yes = {"action": "accept", "title": accept}
    assert told(group, True)["actions"] == [yes, {"action": "later", "title": later}]
    call = told(direct, True)
    assert call["actions"] == [yes, {"action": "decline", "title": decline}]
    assert call["title"] == ("Lumen: Test ruft an" if language == "de" else "Lumen: Test is calling")
    assert "actions" not in told(group, False)
    # What the browser leaves once such a call rang out (`public/sw.js`), worded as the kept entry is.
    assert told(direct, True, "Test ruft an")["missed"] == (
        "Lumen: Verpasster Anruf von Test" if language == "de" else "Lumen: Missed call from Test")
    assert "missed" not in told(group, True, "Besprechung in „Gartenhaus“ gestartet")


def plain(browser, request):
    """The decrypted record of one message, without its delimiter."""
    body = request[2]
    sender, sealed = body[21:86], body[86:]
    shared = browser.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender))
    info = b"WebPush: info\0" + point(browser.key.public_key()) + sender
    input_key = HKDF(hashes.SHA256(), 32, browser.secret, info).derive(shared)
    key = HKDF(hashes.SHA256(), 16, body[:16], b"Content-Encoding: aes128gcm\0").derive(input_key)
    nonce = HKDF(hashes.SHA256(), 12, body[:16], b"Content-Encoding: nonce\0").derive(input_key)
    return AESGCM(key).decrypt(nonce, sealed, None)[:-1]


def pending(user, count=1, seconds=1, mode="immediate", origin="{}", kind="result"):
    """Notices of this person as the sender finds them."""
    with connection() as db:
        return [row["id"] for row in db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,body,kind,origin,push_pending,push_after,push_mode) "
            "SELECT %s,%s,'x','x',%s,%s,true,date_trunc('second',now())-make_interval(secs=>%s),%s "
            "FROM generate_series(1,%s) RETURNING id",
            (user["id"], user["data_owner"], kind, origin, seconds, mode, count)).fetchall()]


def test_notification_after_adopting_a_new_ip(server):
    from test_server_address_admin import IP, administrator, post

    api, service = server
    admin, user = administrator()
    assert post(api, admin, "add", "http://192.0.2.11").status_code == 200
    assert post(api, admin, "main", IP, IP).status_code == 200
    browser = Browser()
    headers = {**auth(admin), "Origin": IP, "Host": urlsplit(IP).netloc}
    assert switch_on(api, headers, browser).status_code == 200
    pending(user)
    sent = service.wait(browser, 2)[1]
    proof(sent, "https://fcm.googleapis.com", subject=IP)
    assert urljoin(IP, browser.read(sent)["url"]) == IP + "/?app=notifications"


def still_pending(user):
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM notifications WHERE user_id=%s AND push_pending",
                          (user["id"],)).fetchone()["n"]


def sender(user, **values):
    """The sender's own loop step (`push_background::tests::poll_contract`): what Apple got, and after how long."""
    out = run_native("poll_contract", user=user["id"], **values)
    return [(float(after), json.loads(body)["aps"]["alert"])
            for after, body in (line.split(" ", 2)[1:] for line in out.splitlines() if line.startswith("APNS "))]


def with_hanging_browsers(api, service, people=3, each=3):
    """People whose browsers' push service takes the message and then says nothing."""
    writer, writer_user = account()
    chats = []
    for _ in range(people):
        client, user = account()
        no_quiet(client)
        browsers = [Browser() for _ in range(each)]
        for at, browser in enumerate(browsers):
            headers = auth(client) if at == 0 else another_session(user)
            assert switch_on(api, headers, browser).status_code == 200
        chats.append((browsers, chat_with(api, writer, user)))
    service.hang = {browser.path for browsers, _ in chats for browser in browsers}
    return writer, chats


def test_switching_on_asks_outside_without_holding_a_writing_slot(server):
    api, service = server
    anna, anna_user = account()
    cara, cara_user = account()
    first, second = Browser(), Browser()
    service.hang = {first.path, second.path}
    switching = [threading.Thread(target=switch_on, args=(api, headers, browser))
                 for headers, browser in ((auth(anna), first), (another_session(anna_user), second))]
    for thread in switching:
        thread.start()
    service.wait(first, 1)
    service.wait(second, 1)
    saved = api.post("/api/documents", headers=auth(cara), json={"kind": "note", "title": "Zettel", "body": "x"})
    off = api.request("DELETE", PATH, headers=auth(cara), json={"all": True, "endpoint": None})
    service.released.set()
    for thread in switching:
        thread.join(30)
    assert saved.status_code == 200, saved.text
    assert off.status_code == 200, off.text


def test_a_hanging_push_service_holds_up_no_other_browser(server):
    api, service = server
    target, target_user = account()
    no_quiet(target)
    elsewhere, same_service = Browser("updates.push.services.mozilla.com"), Browser()
    assert switch_on(api, auth(target), elsewhere).status_code == 200
    assert switch_on(api, another_session(target_user), same_service).status_code == 200
    writer, chats = with_hanging_browsers(api, service)
    chat = chat_with(api, writer, target_user)
    for _, other in chats:
        write(api, writer, other, "an die anderen")
    start = time.monotonic()
    write(api, writer, chat, "ans Ziel")
    service.wait(elsewhere, 2, 150)
    service.wait(same_service, 2, 150)
    took = time.monotonic() - start
    print(f"behind 3 people x 3 hanging browsers: {took:.1f} s")
    assert took < 4, took


def test_a_hanging_push_service_holds_up_no_phone(push_service, push_api):
    api, _ = push_api
    writer, chats = with_hanging_browsers(api, push_service)
    phone_person, user = account()
    enrolled(api, user)
    chat = chat_with(api, writer, user)
    for _, other in chats:
        write(api, writer, other, "an die anderen")
    write(api, writer, chat, "ans iPhone")
    with connection() as db:
        db.execute("UPDATE notifications SET push_after=now() WHERE push_pending")
    [(after, _)] = sender(user)
    print(f"iPhone behind 3 people x 3 hanging browsers: {after:.1f} s")
    assert after < 3, after


def test_one_connection_to_a_push_service_takes_the_next_message_too(server):
    api, service = server
    owner, user = account()
    no_quiet(owner)
    browser = Browser()
    assert switch_on(api, auth(owner), browser).status_code == 200
    writer, writer_user = account()
    chat = chat_with(api, writer, user)
    for number in (2, 3, 4):
        write(api, writer, chat, f"Nummer {number}")
        service.wait(browser, number)
        with connection() as db:
            db.execute("UPDATE notifications SET read=true,push_pending=false WHERE user_id=%s", (user["id"],))
    # The message of switching on has a connection of its own; the sender keeps one for the service.
    used = [port for path, port in service.connections if path == browser.path][1:]
    assert len(set(used)) == 1, used


def test_a_digest_is_told_once_while_it_is_on_its_way(push_service, push_api):
    api, _ = push_api
    owner, user = account()
    enrolled(api, user)
    browser = Browser()
    assert switch_on(api, auth(owner), browser).status_code == 200
    pending(user, count=3, mode="digest")
    got = sender(user, passes=3)
    assert len(got) == 1, got
    assert len(push_service.of(browser)) == 2 and still_pending(user) == 0


def test_nobody_waits_behind_notices_that_reach_nobody(server):
    api, service = server
    target, target_user = account()
    no_quiet(target)
    _, nobody = account()
    browser = Browser()
    assert switch_on(api, auth(target), browser).status_code == 200
    writer, writer_user = account()
    chat = chat_with(api, writer, target_user)
    pending(nobody, count=100, seconds=60)
    start = time.monotonic()
    write(api, writer, chat, "hinter hundert")
    service.wait(browser, 2, 150)
    took = time.monotonic() - start
    print(f"behind 100 notices for nobody: {took:.1f} s")
    assert took < 12, took
    # They stay for her who has no device yet.
    assert still_pending(nobody) == 100


def test_the_push_service_sees_no_number_and_no_length(server):
    api, service = server
    owner, user = account()
    no_quiet(owner)
    one, two = Browser(), Browser("updates.push.services.mozilla.com")
    assert switch_on(api, auth(owner), one).status_code == 200
    assert switch_on(api, another_session(user), two).status_code == 200
    writer, writer_user = account()
    write(api, writer, chat_with(api, writer, user), "Hallo")
    with connection() as db:
        identity = str(db.execute("SELECT id FROM notifications WHERE user_id=%s", (user["id"],)).fetchone()["id"])
    topics = []
    for browser in (one, two):
        probe, notice = service.wait(browser, 2)
        topics.append(notice[1]["topic"])
        assert len(notice[1]["topic"]) <= 32 and "lumen" not in notice[1]["topic"]
        assert not notice[1]["topic"].endswith(identity)
        for message in (probe, notice):
            record = plain(browser, message)
            assert len(record) % 1024 == 1023 and json.loads(record)["title"], len(record)
    # Her two browsers cannot be told apart from two people's by it.
    assert topics[0] != topics[1]


def turn_on(client):
    """„Zusätzlich auf deine Geräte“."""
    saved = client.get("/api/notifications/preferences").json()
    client.put("/api/notifications/preferences",
               json={"revision": saved["revision"], "proactive_push": True}).raise_for_status()


def all_due(user):
    with connection() as db:
        db.execute("UPDATE notifications SET push_after=now() WHERE user_id=%s AND push_pending", (user["id"],))


@pytest.mark.parametrize("switch", [True, False], ids=["switch_on", "switch_off"])
@pytest.mark.parametrize("where", ["asking_browser", "another_browser"])
def test_a_waiting_step_reaches_the_phone_as_before_and_the_browser_she_asked_in(
        push_service, push_api, monkeypatch, tmp_path, switch, where):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    api, _ = push_api
    anna, chat = others_chat()
    owner, user = anna.client, anna.account
    enrolled(api, user)
    no_quiet(owner)
    if switch:
        turn_on(owner)
    browser = Browser()
    headers = auth(owner) if where == "asking_browser" else another_session(user)
    assert switch_on(api, headers, browser).status_code == 200
    monkeypatch.setattr(native_worker, "respond", holds(chat, 1))
    identity = submit(owner, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    all_due(user)
    phone = [alert for _, alert in sender(user, passes=2)]
    # Asked where nothing is switched on: only her switch for unasked hints tells anything, as before.
    assert phone == ([ASKS] if switch else []), phone
    assert arrived(push_service, browser) == ([ASKS] if switch or where == "asking_browser" else [])


@pytest.mark.parametrize("asked_on", ["browser", "phone"])
def test_the_same_question_rings_once_with_her_own_delivery_for_decisions(
        push_service, push_api, monkeypatch, tmp_path, asked_on):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    api, _ = push_api
    anna, chat = others_chat()
    owner, user = anna.client, anna.account
    phone, browser = with_both(api, owner, user)
    turn_on(owner)
    choose(owner, decision="immediate")
    monkeypatch.setattr(native_worker, "respond", holds(chat, 2))
    identity = submit(phone if asked_on == "phone" else owner, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    all_due(user)
    # Once on a device: where she asked, and after a question from the browser her phone hears it as her switch says.
    assert [alert for _, alert in sender(user, passes=2)] == [ASKS]
    assert arrived(push_service, browser) == ([ASKS] if asked_on == "browser" else [])


def test_a_plan_proposed_to_a_question_from_the_browser_rings_there_and_on_her_phone(push_service, planning, monkeypatch, tmp_path):
    """And a held step beside it is said again once the plan is decided and the run has ended."""
    owner, user = planning.owner, planning.user
    _, chat = others_chat(SimpleNamespace(client=owner, id=str(user["id"]), account=user))
    browser = Browser()
    assert owner.put(PATH, headers=auth(owner), json=browser.registration()).status_code == 200
    turn_on(owner)

    def both(task):
        planning.propose(task, "eins")
        value(call(task["_native"], "lumen_chat_read", {"chat": chat}, 2))
        assert value(call(task["_native"], "lumen_notes_create", {"title": "Ablage", "body": "x"}, 3))["done"] is False

    identity, _ = asking(planning, monkeypatch, tmp_path, both, asker=owner)
    all_due(user)
    assert [alert for _, alert in sender(user, passes=2)] == [ASKS]
    assert arrived(push_service, browser) == [ASKS]
    decide_plan(owner, identity)
    goes_on(identity, 2)
    all_due(user)
    assert [alert for _, alert in sender(user, passes=2)] == [ASKS]
    assert arrived(push_service, browser) == [ASKS, ASKS]


def test_a_window_that_shows_what_waits_does_not_take_it_from_her_phone(push_service, push_api, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    api, _ = push_api
    anna, chat = others_chat()
    owner, user = anna.client, anna.account
    with_both(api, owner, user)
    turn_on(owner)
    monkeypatch.setattr(native_worker, "respond", holds(chat, 1))
    identity = submit(owner, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    done = settle(identity)
    assert done["state"] == "completed", done["error"]
    def look():
        reply = api.get(f"/api/conversations/{done['conversation_id']}",
                        headers={**auth(owner), "X-Lumen-Visible": "1"})
        assert reply.status_code == 200, reply.text
        (waits,) = [row for row in notices(user) if row["source_key"] == "task-approval:" + identity]
        return waits["read"]

    assert not look(), "her phone is still owed it"
    all_due(user)
    assert [alert for _, alert in sender(user, passes=2)] == [ASKS]
    assert look(), "her phone has had it, so what she sees counts as read"


@pytest.mark.parametrize("has", ["another_browser", "her_phone_only", "a_device_that_hears_nothing", "no_device"])
def test_the_report_goes_where_the_question_went(push_service, push_api, monkeypatch, tmp_path, has):
    """Asked where nothing can be told: her switch sends the question to her other devices, and what became of what
    she allowed there reaches them too."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    from test_chat_lumen import person
    from test_held_changes import others_words_read

    api, _ = push_api
    anna, ben = person("Anna"), person("Ben")
    owner, user = anna.client, anna.account
    phone, device = enrolled(api, user)
    no_quiet(owner)
    turn_on(owner)
    browser = None
    if has in ("another_browser", "a_device_that_hears_nothing"):
        browser = Browser()
        assert switch_on(api, another_session(user), browser).status_code == 200
    prompts = []
    monkeypatch.setattr(native_worker, "respond", lambda task: prompts.append(task["prompt"]) or "Die Notiz ist angelegt.")
    turn = others_words_read(anna, ben)
    with connection() as db:
        # Typed in a browser with nothing switched on, or on a device that hears nothing (as a desktop's turn).
        turn = db.execute("UPDATE tasks SET asked=true,watched=true,initiator_id=%s,tool_device_id=%s WHERE id=%s RETURNING *",
                          (user["id"], device if has == "a_device_that_hears_nothing" else None, turn["id"])).fetchone()
    if has in ("a_device_that_hears_nothing", "no_device"):
        with connection() as db:
            db.execute("DELETE FROM mobile_push_tokens WHERE user_id=%s", (user["id"],))
    woken = held_and_allowed(api, owner, phone, turn, "Ablage")
    native_worker.execute(str(woken["id"]))
    assert settle(woken["id"])["state"] == "completed", settle(woken["id"])["error"]
    (prompt,) = prompts
    if has == "no_device":
        assert "sonst bleibt dieser Lauf still" in prompt, prompt
        return
    assert "erreicht sie" in prompt, prompt
    all_due(user)
    report = "Lumen: Neue Mitteilungen warten auf dich."
    told = [alert for _, alert in sender(user, passes=2)]
    assert told == ([] if has == "a_device_that_hears_nothing" else [report]), told
    if browser:
        assert arrived(push_service, browser) == [report]


@pytest.mark.parametrize("first", ["paused_before", "refused_while_ringing", "refused_to_the_end"])
def test_a_ringing_call_is_not_lost_to_a_pause(push_service, push_api, first):
    api, _ = push_api
    owner, user = account()
    enrolled(api, user)
    browser = Browser()
    assert switch_on(api, auth(owner), browser).status_code == 200
    over = first == "refused_to_the_end"
    push_service.once[browser.path] = [429] * (20 if over else 1)
    ids = pending(user) if first == "paused_before" else []
    with connection() as db:
        ring = db.execute("SELECT to_char((now()+make_interval(secs=>%s)) AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') AS t",
                          (12 if over else 40,)).fetchone()["t"]
    ids += pending(user, origin=json.dumps({"ring": ring}), kind="message")
    started = time.monotonic()
    got = sender(user, notices=",".join(map(str, ids)))
    if over:
        # It asks again while it rings, and gives up when the ringing ends.
        assert time.monotonic() - started < 30 and 2 <= len(push_service.of(browser)) - 1 <= 4, len(push_service.of(browser))
        return
    # Her phone had each at once.
    assert len(got) == len(ids) and got[-1][0] < 3, got
    messages = [browser.read(request) for request in push_service.of(browser)[1:]]
    assert [message["ring"] for message in messages] == ([False, True] if first == "paused_before" else [True, True])

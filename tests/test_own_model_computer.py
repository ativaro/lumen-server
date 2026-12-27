"""A model on the person's own computer, reached through Lumen Desktop (`desktop://<device>` as its address): the
desktop asks as for her programs (`/bridge/programs/poll`, with `model`), takes one model request at a time and posts
the answer in parts (`/bridge/programs/reply`), with her own key of the desktop. A run reaches it by the server's inner
way `/api/internal/own-model/`. The desktop here is a stand-in that speaks these two routes; what Lumen Desktop does with
a request it covers in its own tree. The model server is the stand-in of `test_own_model`; no model, no key."""
import base64
import itertools
import json
import os
import re
import signal
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import InvalidToken

import native_worker
from database import connection
from document_fixtures import pdf
from file_fixtures import immutable_file
from rust_tool_fixture import drive_tools as drive_tools  # noqa: F401
from service_keys import service_cipher
from test_auth import account
from test_desktop_seat import keyed_device
from test_own_model import ENGINE, MODEL, server as server  # noqa: F401
from test_provider_wait import code_project, due, project_runtime, row, work  # noqa: F401
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_rust_provider import allow
from test_taskexec import submit

engine = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")

# Each says what she can do.
AWAY = ("Dein Rechner ist gerade nicht erreichbar. Ist er an, sieh in Lumen Desktop unter „Befehle auf diesem Rechner“ "
        "nach dem Haken für das KI-Modell.")
UNPAIRED = "Dieser Rechner ist nicht mehr verbunden. Wähle unter „KI und Modelle“ neu."
NO_MODEL = "Auf deinem Rechner antwortet kein KI-Modell. Starte dort dein KI-Programm."
BROKEN = "Die Verbindung zum KI-Modell auf deinem Rechner ist abgebrochen."
LOCKED = "Das KI-Programm auf deinem Rechner verlangt einen Schlüssel. Schalte dort die Schlüsselpflicht ab."
UNEXPECTED = "Diese Antwort wird nicht mehr erwartet."
#: what the desktop does with each call the server names; it decides the address and the paths itself
CALLS = {"chat": ("POST", "/v1/chat/completions"), "models": ("GET", "/v1/models"),
         "lmstudio": ("GET", "/api/v1/models"), "ollama": ("GET", "/api/ps")}


def b64(data):
    return base64.b64encode(data).decode()


@pytest.fixture
def chat(server, isolated_database, rust_server):
    # The API process asks its own inner way as a run does (the check of a connection), so it needs its own address.
    rust_server.rust_env["LUMEN_VAULT_CONNECTOR_URL"] = str(rust_server.base_url).rstrip("/")
    rust_server.rust_restart()
    client, user = account()
    return SimpleNamespace(client=client, user=user, server=server, api=rust_server,
                           desk=keyed_device(client, "Mein Rechner"))


def http(chat, key, timeout=40):
    return httpx.Client(base_url=str(chat.api.base_url), headers={"Authorization": "Bearer " + key} if key else {},
                        timeout=timeout)


def computers(chat):
    return chat.client.get("/api/provider", headers=auth(chat.client)).json()["computers"]


def until(check, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(.05)
    return None


# The two routes of the desktop, one question and one part at a time.

def poll(chat, model=True, key=None, timeout=40):
    body = {"programs": []} if model is None else {"programs": [], "model": model}
    with http(chat, key or chat.desk["seat_token"], timeout) as desk:
        return desk.post("/bridge/programs/poll", json=body)


def say(chat, job, message, key=None):
    with http(chat, key or chat.desk["seat_token"]) as desk:
        return desk.post("/bridge/programs/reply", json={"id": job["id"], "message": message})


def parts(chat, job, *messages):
    """Each message accepted, with the next number."""
    for message in messages:
        answer = say(chat, job, message)
        assert answer.status_code == 200 and answer.json() == {}, (message, answer.text)


def ticket(chat, device=None, user=None, purpose="own-model"):
    value = {"purpose": purpose, "user_id": str(user or chat.user["id"]), "device_id": str(device or chat.desk["id"])}
    return service_cipher().encrypt(json.dumps(value).encode()).decode()


def ask(chat, pool, path="v1/chat/completions", body=b'{"messages":[]}', method="POST", key=None):
    """A run's request by the inner way; the future resolves when the answer's headers are there."""
    client = http(chat, key or ticket(chat), timeout=60)
    request = client.build_request(method, "/api/internal/own-model/" + path, content=body if method == "POST" else None)
    return pool.submit(client.send, request, stream=True), client


@contextmanager
def exchange(chat, **request):
    """One request under way: the desktop's question was open and took it."""
    with ThreadPoolExecutor(3) as pool:
        question = pool.submit(poll, chat)
        assert until(lambda: any(one["reachable"] for one in computers(chat))), "the desktop's question never arrived"
        answer, client = ask(chat, pool, **request)
        try:
            taken = question.result(30)
            assert taken.status_code == 200, taken.text
            job = taken.json()["request"]
            assert job, "the open question was not given the request"
            yield job, answer
        finally:
            client.close()


def message(response):
    response.read()
    return response.json()["error"]["message"]


def refused(chat, **request):
    with ThreadPoolExecutor(1) as pool:
        answer, client = ask(chat, pool, **request)
        with closing(client):
            response = answer.result(40)
            return response.status_code, message(response), response.headers.get("retry-after")


def off(chat):
    """The one question that takes the offer back. It stays open like any other, so nobody waits for it."""
    threading.Thread(target=lambda: poll(chat, False), daemon=True).start()
    assert until(lambda: not any(one["reachable"] for one in computers(chat)))


class Pc:
    """A desktop as its service works: asks again and again, and answers each model request from the model server on
    this computer."""

    def __init__(self, chat):
        self.chat, self.offering, self.stop = chat, True, threading.Event()
        self.taken, self.codes = [], []
        # `hold`: a conversation's answer begins and then only says that the computer is still there.
        self.hold, self.held = False, threading.Event()
        threading.Thread(target=self.ask, daemon=True).start()

    def ask(self):
        while not self.stop.is_set():
            try:
                answer = poll(self.chat, self.offering)
            except httpx.HTTPError:
                time.sleep(.1)
                continue
            if self.stop.is_set() or answer.status_code != 200:
                time.sleep(.2)
                continue
            if job := answer.json()["request"]:
                self.taken.append(job)
                threading.Thread(target=self.answer, args=(job,), daemon=True).start()

    def answer(self, job):
        number = itertools.count()

        def post(**fields):
            code = say(self.chat, job, {"n": next(number), **fields}).status_code
            self.codes.append(code)
            return code == 200

        if not post():
            return
        if self.hold and job["model"]["call"] == "chat":
            if post(status=200, type="text/event-stream", data=b64(b": warten\n\n")):
                self.held.set()
                while not self.stop.wait(.5) and post():
                    pass
            return
        method, path = CALLS[job["model"]["call"]]
        content = base64.b64decode(job["model"].get("body", "")) or None
        with httpx.Client(timeout=60) as model:
            said = model.request(method, self.chat.server.origin + path, content=content,
                                 headers={"content-type": "application/json"} if content else {})
        pieces = [said.content[i:i + 65536] for i in range(0, len(said.content), 65536)] or [b""]
        for index, piece in enumerate(pieces):
            head = {} if index else {"status": said.status_code, "type": said.headers.get("content-type", "")}
            end = {"end": True} if index == len(pieces) - 1 else {}
            if not post(data=b64(piece), **head, **end):
                return


@contextmanager
def pc(chat):
    host = Pc(chat)
    try:
        assert until(lambda: any(one["reachable"] for one in computers(chat)))
        yield host
    finally:
        host.stop.set()


# The line itself.

def test_an_answer_comes_through_in_parts(chat):
    body = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": "Grüße"}]}).encode()
    with exchange(chat, body=body) as (job, answer):
        assert re.fullmatch("[0-9a-f]{32}", job["id"]) and set(job) == {"id", "model"}
        assert job["model"] == {"call": "chat", "body": b64(body)}
        parts(chat, job, {"n": 0}, {"n": 1})
        time.sleep(.3)
        assert not answer.done(), "a sign of life says nothing further down"
        parts(chat, job, {"n": 2, "status": 200, "type": "text/event-stream", "data": b64(b"data: eins\n\n")})
        response = answer.result(10)
        assert response.status_code == 200 and response.headers["content-type"] == "text/event-stream"
        stream = response.iter_raw()
        assert next(stream) == b"data: eins\n\n", "what has arrived is there before the answer ends"
        parts(chat, job, {"n": 3, "data": b64(b"data: zwei\n\n")}, {"n": 4, "data": b64(b"data: [DONE]\n\n"), "end": True})
        assert b"".join(stream) == b"data: zwei\n\ndata: [DONE]\n\n"
        late = say(chat, job, {"n": 5})
        assert late.status_code == 409 and late.json()["detail"] == UNEXPECTED


@pytest.mark.parametrize("path,call", [("v1/models", "models"), ("api/v1/models", "lmstudio"), ("api/ps", "ollama")])
def test_the_other_three_ways_carry_no_body(chat, path, call):
    with exchange(chat, path=path, method="GET") as (job, answer):
        assert job["model"] == {"call": call}
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "type": "application/json", "data": b64(b'{"models":[]}'),
                                    "end": True})
        response = answer.result(10)
        response.read()
        assert (response.status_code, response.json()) == (200, {"models": []})


def test_only_her_key_offers_takes_and_answers(chat):
    token = chat.desk["token"]
    # The device token, which every program on the computer may hold: it may not offer, take or answer.
    for model in (True, False):
        refusal = poll(chat, model, key=token)
        assert refusal.status_code == 403, refusal.text
    with ThreadPoolExecutor(3) as pool:
        offered = pool.submit(poll, chat)
        assert until(lambda: any(one["reachable"] for one in computers(chat)))
        first, client = ask(chat, pool)
        job = offered.result(10).json()["request"]
        assert job
        second, other = ask(chat, pool)
        # Questions with the token alone, or with the key and without `model`, are handed no model request.
        for key, model in ((token, None), (chat.desk["seat_token"], None)):
            with pytest.raises(httpx.ReadTimeout):
                poll(chat, model, key=key, timeout=2)
        assert say(chat, job, {"n": 0}, key=token).status_code == 403
        assert say(chat, job, {"n": 0}, key="x" * 40).status_code == 401
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"{}"), "end": True})
        assert first.result(10).status_code == 200
        job = poll(chat).json()["request"]
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"{}"), "end": True})
        assert second.result(10).status_code == 200
        client.close()
        other.close()
    # A field the server does not know is still refused, as an older server refuses `model`.
    with http(chat, chat.desk["seat_token"]) as desk:
        assert desk.post("/bridge/programs/poll", json={"programs": [], "modell": True}).status_code == 422


def test_only_the_four_ways_and_a_pass_for_her_own_computer(chat):
    for path, method in (("v1/chat/completions", "GET"), ("v1/models", "POST"), ("api/pull", "POST"),
                         ("api/delete", "POST"), ("v1/embeddings", "POST")):
        with ThreadPoolExecutor(1) as pool:
            answer, client = ask(chat, pool, path=path, method=method)
            with closing(client):
                assert answer.result(10).status_code == 404, (method, path)
    for key in ("not a pass", ticket(chat, purpose="remote-mcp")):
        code, said, _ = refused(chat, key=key)
        assert code == 403 and said, "never 401: the check of a connection would read a wrong key"
    stranger, other = account()
    foreign = keyed_device(stranger, "Fremd")
    assert refused(chat, key=ticket(chat, device=foreign["id"])) == (503, UNPAIRED, "120")


def test_a_computer_that_does_not_offer_is_not_asked(chat):
    off(chat)
    started = time.monotonic()
    assert refused(chat) == (503, AWAY, "120")
    assert time.monotonic() - started < 5
    assert computers(chat) == []


def test_switched_off_in_the_middle_of_an_answer(chat):
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"data: eins\n\n")})
        response = answer.result(10)
        stream = response.iter_raw()
        assert next(stream) == b"data: eins\n\n"
        off(chat)
        with pytest.raises(httpx.RemoteProtocolError):
            list(stream)
        assert say(chat, job, {"n": 2}).status_code == 409


def test_a_part_that_says_off_takes_the_offer_back(chat):
    """The desktop's next question, which says `model: false`, may be 25 s away: the part says it already."""
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "error": "off"})
        response = answer.result(10)
        assert (response.status_code, message(response)) == (503, AWAY)
    assert computers(chat) == []
    assert refused(chat) == (503, AWAY, "120")


def test_a_desktop_that_falls_silent(chat):
    """Fifteen seconds without a word: before the answer began it is not there, after that the answer breaks off."""
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0})
        started = time.monotonic()
        response = answer.result(30)
        assert (response.status_code, message(response), response.headers["retry-after"]) == (503, AWAY, "120")
        assert 13 < time.monotonic() - started < 22
        assert say(chat, job, {"n": 1}).status_code == 409
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"data: eins\n\n")})
        response = answer.result(10)
        started = time.monotonic()
        with pytest.raises(httpx.RemoteProtocolError):
            list(response.iter_raw())
        assert 13 < time.monotonic() - started < 22


@pytest.mark.parametrize("sent,status,said", [
    ({"error": "unreachable"}, 503, NO_MODEL), ({"error": "off"}, 503, AWAY), ({"error": "broken"}, 502, BROKEN),
    ({"status": 401, "data": b64(b"{}"), "end": True}, 502, LOCKED),
    ({"status": 403, "data": b64(b"{}"), "end": True}, 502, LOCKED),
    ({"status": 302, "data": "", "end": True}, 502, BROKEN)],
    ids=["unreachable", "off", "broken", "401", "403", "redirect"])
def test_what_stands_in_the_way_is_said_as_a_provider_says_it(chat, sent, status, said):
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, **sent})
        response = answer.result(10)
        assert (response.status_code, message(response)) == (status, said)
        assert response.headers.get("retry-after") == ("120" if status == 503 else None)


def test_the_model_servers_own_answer_passes(chat):
    with exchange(chat) as (job, answer):
        said = json.dumps({"error": {"message": "model 'x' not found"}}).encode()
        parts(chat, job, {"n": 0}, {"n": 1, "status": 429, "type": "application/json", "retry_after": 7,
                                    "data": b64(said), "end": True})
        response = answer.result(10)
        response.read()
        assert (response.status_code, response.content, response.headers["retry-after"]) == (429, said, "7")


@pytest.mark.parametrize("bad,code", [
    ({"n": 5}, 409), ({"n": 1, "extra": 1}, 422), ({"n": 1, "data": "eA=="}, 422), ({"n": 1, "end": True}, 422),
    ({"n": 1, "status": 99}, 422), ({"n": 1, "status": 200, "data": "not base64"}, 422),
    ({"n": 1, "status": 200, "data": b64(bytes(512 * 1024 + 1))}, 422), ({"n": 1, "error": "other"}, 422),
    ({"n": 1, "error": "large"}, 422),
    ({"n": 1, "error": "off", "status": 200}, 422), ({"n": 1, "retry_after": 1}, 422),
    ({"n": 1, "status": 200, "type": "x" * 201}, 422), ({}, 422)],
    ids=["number", "unknown", "data-first", "end-first", "status", "base64", "too-large", "error", "large",
         "error-not-alone",
         "retry-without-status", "long-type", "no-number"])
def test_a_part_that_is_not_as_agreed_ends_the_exchange(chat, bad, code):
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0})
        assert say(chat, job, bad).status_code == code
        assert say(chat, job, {"n": 1}).status_code == 409, "the exchange is over"
        assert answer.result(10).status_code == 503


def test_a_status_comes_once(chat):
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200})
        assert say(chat, job, {"n": 2, "status": 200}).status_code == 422
        with pytest.raises(httpx.RemoteProtocolError):
            list(answer.result(10).iter_raw())


def test_the_largest_part_and_a_large_request_get_through(chat):
    """A model request may hold pictures: 5 MiB here, up to 16 MiB as everywhere."""
    body = json.dumps({"messages": [{"role": "user", "content": "x" * (5 * 1024 * 1024)}]}).encode()
    with exchange(chat, body=body) as (job, answer):
        assert base64.b64decode(job["model"]["body"]) == body
        piece = bytes(range(256)) * 2048
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(piece), "end": True})
        response = answer.result(20)
        response.read()
        assert response.content == piece


def test_two_requests_at_once_each_with_its_own_answer(chat):
    with exchange(chat, body=b'{"n":1}') as (first, one), ThreadPoolExecutor(1) as pool:
        two, client = ask(chat, pool, body=b'{"n":2}')
        second = poll(chat).json()["request"]
        assert first["id"] != second["id"]
        for job, word in ((second, b"zwei"), (first, b"eins")):
            parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(word), "end": True})
        for answer, word in ((one, b"eins"), (two, b"zwei")):
            response = answer.result(10)
            response.read()
            assert response.content == word
        client.close()


def test_a_request_goes_to_the_computer_it_names(chat):
    second = keyed_device(chat.client, "Zweiter")
    with ThreadPoolExecutor(3) as pool:
        other = pool.submit(poll, chat, True, second["seat_token"], 3)
        named = pool.submit(poll, chat)
        assert until(lambda: sum(one["reachable"] for one in computers(chat)) == 2)
        assert [one["name"] for one in computers(chat)] == ["Mein Rechner", "Zweiter"]
        answer, client = ask(chat, pool)
        with closing(client):
            job = named.result(10).json()["request"]
            parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"{}"), "end": True})
            assert answer.result(10).status_code == 200
        with pytest.raises(httpx.ReadTimeout):
            other.result()


def test_a_computer_revoked_in_the_middle_of_an_answer(chat):
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"data: eins\n\n")})
        response = answer.result(10)
        assert chat.client.delete(f"/api/devices/{chat.desk['id']}", headers=auth(chat.client)).status_code == 200
        revoked, number = time.monotonic(), itertools.count(2)
        while say(chat, job, {"n": next(number)}).status_code == 200:
            assert time.monotonic() - revoked < 7, "still accepted"
            time.sleep(.25)
        with pytest.raises(httpx.RemoteProtocolError):
            list(response.iter_raw())
    assert refused(chat) == (503, UNPAIRED, "120")


@contextmanager
def held(chat):
    """The desktop's device row held by someone else, as a large upload of that desktop holds it while it publishes."""
    with connection() as db:
        db.execute("SELECT id FROM devices WHERE id=%s FOR UPDATE", (chat.desk["id"],))
        try:
            yield
        finally:
            db.rollback()


def seen(chat):
    with connection() as db:
        return db.execute("SELECT last_seen FROM devices WHERE id=%s", (chat.desk["id"],)).fetchone()["last_seen"]


def test_a_held_device_row_does_not_break_off_an_answer(chat):
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"data: eins\n\n")})
        response = answer.result(10)
        time.sleep(6)  # past the five seconds a looked-up key passes: the next part asks the database again
        with held(chat):
            parts(chat, job, {"n": 2, "data": b64(b"data: zwei\n\n"), "end": True})
        assert response.read() == b"data: eins\n\ndata: zwei\n\n"


def test_a_held_device_row_does_not_stop_the_handing_out(chat):
    """The desktop's question is open already when the row is taken: it is given the request all the same."""
    with ThreadPoolExecutor(3) as pool:
        question = pool.submit(poll, chat)
        assert until(lambda: any(one["reachable"] for one in computers(chat)))
        with held(chat):
            answer, client = ask(chat, pool)
            with closing(client):
                taken = question.result(30)
                assert taken.status_code == 200, taken.text
                parts(chat, taken.json()["request"], {"n": 0}, {"n": 1, "status": 200, "data": b64(b"{}"), "end": True})
                assert answer.result(10).status_code == 200


def test_a_held_device_row_does_not_refuse_a_question(chat):
    """A question that begins while the row is held, with a command running: taken, without waiting for the row. Once
    the row is free the question says again that the desktop is there."""
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"{}"), "end": True})
        assert answer.result(10).status_code == 200
    with ThreadPoolExecutor(1) as pool:
        answer, client = ask(chat, pool)
        time.sleep(.5)  # queued: the computer offers, and no question of it is open
        with closing(client), held(chat), http(chat, chat.desk["seat_token"]) as desk:
            started = time.monotonic()
            taken = desk.post("/bridge/programs/poll",
                              json={"programs": [], "model": True, "computer": {"running": [str(uuid4())]}})
            assert taken.status_code == 200, taken.text
            assert time.monotonic() - started < 1.5, "the question waited for the row"
            parts(chat, taken.json()["request"], {"n": 0}, {"n": 1, "status": 200, "data": b64(b"{}"), "end": True})
            assert answer.result(10).status_code == 200
    with connection() as db:
        db.execute("UPDATE devices SET last_seen=NULL WHERE id=%s", (chat.desk["id"],))
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"{}"), "end": True})
        assert seen(chat) is not None


def test_a_run_that_gives_up_stops_the_computer(chat):
    with exchange(chat) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"data: eins\n\n")})
        answer.result(10).close()
        number = itertools.count(2)
        assert until(lambda: say(chat, job, {"n": next(number)}).status_code == 409, 6), "still accepted"


def test_a_request_given_up_before_it_was_taken_is_never_handed_out(chat):
    """Just after a start the server waits for the desktop's first question; a run that has gone meanwhile leaves
    nothing for that question to take."""
    body = b'{"messages":[]}'
    head = (f"POST /api/internal/own-model/v1/chat/completions HTTP/1.1\r\nHost: testserver\r\n"
            f"Authorization: Bearer {ticket(chat)}\r\nContent-Length: {len(body)}\r\n\r\n").encode()
    with socket.create_connection((chat.api.base_url.host, chat.api.base_url.port), timeout=10) as run:
        run.sendall(head + body)
        time.sleep(1)
    time.sleep(.5)
    with pytest.raises(httpx.ReadTimeout):
        poll(chat, timeout=3)


def test_a_restart_of_the_api_in_the_middle_of_an_answer(chat):
    """Only the mailbox is gone: the old parts are refused, the pass still counts and a new request gets through."""
    pass_ = ticket(chat)
    with exchange(chat, key=pass_) as (job, answer):
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"data: eins\n\n")})
        response = answer.result(10)
        # Asked to end (as an update does): what is under way does not hold the server back.
        started = time.monotonic()
        chat.api.rust_restart(signal.SIGTERM)
        assert time.monotonic() - started < 12
        with pytest.raises(httpx.HTTPError):
            list(response.iter_raw())
    assert say(chat, job, {"n": 2}).status_code == 409
    with ThreadPoolExecutor(1) as pool:
        again, client = ask(chat, pool, key=pass_)
        time.sleep(1)
        job = poll(chat).json()["request"]
        parts(chat, job, {"n": 0}, {"n": 1, "status": 200, "data": b64(b"{}"), "end": True})
        assert again.result(10).status_code == 200
        client.close()


def statements(response):
    return int(re.search(r'sql;desc="(\d+)"', response.headers["server-timing"]).group(1))


def test_what_a_running_answer_costs_the_server(chat, capsys):
    """Seventy people: a part of an answer asks the database once every five seconds and holds no connection."""
    with exchange(chat) as (job, answer), http(chat, chat.desk["seat_token"]) as desk:
        def part(n, **fields):
            started = time.monotonic()
            said = desk.post("/bridge/programs/reply", json={"id": job["id"], "message": {"n": n, **fields}})
            assert said.status_code == 200, said.text
            return statements(said), time.monotonic() - started

        part(0)
        part(1, status=200, data=b64(b"x"))
        response = answer.result(10)
        counted, took, started = [], [], time.monotonic()
        for n in itertools.count(2):
            sql, seconds = part(n, data=b64(b"data: " + b"x" * 200))
            counted.append(sql)
            took.append(seconds)
            if time.monotonic() - started > 12:
                break
            time.sleep(.25)
        part(n + 1, end=True)
        response.read()
    looked = [value for value in counted if value]
    with capsys.disabled():
        print(f"\n{len(counted)} parts in {time.monotonic() - started:.0f} s: {sum(counted)} statements, "
              f"{len(looked)} lookups of {max(looked, default=0)} statements, "
              f"{sum(took) / len(took) * 1000:.1f} ms per part")
    assert len(looked) <= 3 and len(counted) > 35


# Saved as her connection and used by runs, with the real engine.

def address(chat):
    return f"desktop://{chat.desk['id']}"


def body(chat, **changed):
    return {"provider": "local", "base_url": address(chat), "api_key": "", "model": MODEL, **changed}


def setup(chat, **changed):
    answer = chat.client.post("/api/provider/setup", headers=auth(chat.client), json=body(chat, **changed))
    assert answer.status_code == 200, answer.text
    return answer.json()


def stored(chat):
    import service_keys
    return service_keys.load_config(chat.user["id"])


def write_note(value):
    names = [tool["function"]["name"] for tool in value.get("tools") or []]
    if not names or any(m["role"] == "tool" for m in value["messages"]):
        return "Fertig."
    arguments = {"title": "Vom PC", "body": "Test"}
    found = next((name for name in names if name.endswith("_lumen_notes_create")), None)
    if found is None:
        found = next(name for name in names if name.endswith("lumen_tool_call"))
        arguments = {"name": "lumen_notes_create", "arguments": arguments}
    return found, arguments


def noted():
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM documents WHERE title='Vom PC'").fetchone()["n"]


def test_the_computer_is_offered_beside_a_saved_address(chat):
    assert computers(chat) == []
    with pc(chat):
        assert computers(chat) == [{"device": chat.desk["id"], "name": "Mein Rechner", "reachable": True}]
        # Saved without a check: the key field is emptied, the address needs no approval of the administration.
        answer = chat.client.post("/api/provider", headers=auth(chat.client), json=body(chat, api_key="nur ein Test"))
        assert answer.status_code == 200, answer.text
        assert (stored(chat)["base_url"], stored(chat)["api_key"]) == (address(chat), "")
        off(chat)
    shown = chat.client.get("/api/provider", headers=auth(chat.client)).json()
    assert shown["address_approved"] is True
    assert shown["computers"] == [{"device": chat.desk["id"], "name": "Mein Rechner", "reachable": False}]


def test_only_her_own_paired_computer_can_be_saved(chat):
    stranger, _ = account()
    foreign = keyed_device(stranger, "Fremd")
    gone = keyed_device(chat.client, "Weg")
    assert chat.client.delete(f"/api/devices/{gone['id']}", headers=auth(chat.client)).status_code == 200
    for device in (foreign["id"], gone["id"], "00000000-0000-0000-0000-000000000000"):
        answer = chat.client.post("/api/provider", headers=auth(chat.client),
                                  json=body(chat, base_url=f"desktop://{device}"))
        assert (answer.status_code, answer.json()["detail"]) == (400, UNPAIRED), (device, answer.text)
    for written in (f"desktop://{chat.desk['id'].upper()}", f"desktop://{chat.desk['id']}/v1", "desktop://rechner"):
        assert chat.client.post("/api/provider", headers=auth(chat.client),
                                json=body(chat, base_url=written)).status_code == 400, written
    # Removed after it was saved: the page says so instead of showing a connection that works.
    assert chat.client.post("/api/provider", headers=auth(chat.client), json=body(chat)).status_code == 200
    assert chat.client.delete(f"/api/devices/{chat.desk['id']}", headers=auth(chat.client)).status_code == 200
    shown = chat.client.get("/api/provider", headers=auth(chat.client)).json()
    assert shown["address_approved"] is False and shown["computers"] == []


def test_a_replacement_on_a_computer_no_longer_paired_does_not_look_set_up(chat):
    import service_keys
    service_keys.store_provider(chat.user["id"], dict(fallback=dict(
        provider="local", model="local/ersatz", base_url=address(chat), api_key="")))
    shown = chat.client.get("/api/provider", headers=auth(chat.client)).json()["fallback"]
    assert shown["model"] == "local/ersatz" and shown["address_approved"] is True
    assert chat.client.delete(f"/api/devices/{chat.desk['id']}", headers=auth(chat.client)).status_code == 200
    assert chat.client.get("/api/provider", headers=auth(chat.client)).json()["fallback"]["address_approved"] is False


@engine
def test_a_check_of_a_computer_that_does_not_offer_says_so_at_once(chat):
    off(chat)
    started = time.monotonic()
    for path in ("/api/provider/setup", "/api/provider/models"):
        answer = chat.client.post(path, headers=auth(chat.client), json=body(chat))
        assert answer.json()["detail"] == AWAY, (path, answer.status_code, answer.text)
    answer = chat.client.put("/api/provider/fallback", headers=auth(chat.client), json=body(chat))
    assert answer.json()["detail"] == AWAY, (answer.status_code, answer.text)
    assert time.monotonic() - started < 15


@engine
def test_set_up_and_a_run_with_a_tool_through_the_computer(chat):
    with pc(chat) as host:
        listed = chat.client.post("/api/provider/models", headers=auth(chat.client), json=body(chat, model=""))
        assert [m["id"] for m in listed.json()] == [f"local/{MODEL}"], listed.text
        setup(chat)
        assert (stored(chat)["base_url"], stored(chat)["api_key"]) == (address(chat), "")
        assert stored(chat)["model_info"] == {"id": f"local/{MODEL}", "program": "llamacpp", "window": 32768,
                                              "tools": True, "limit": {"context": 32768}}
        chat.server.script, chat.server.requests[:] = write_note, []
        before = len(host.taken)
        task = submit(chat.client, "Leg eine Notiz an", tools=True)
        work()
        assert row(task)["state"] == "completed", (row(task)["error"], row(task)["engine_trace"], host.codes)
        assert noted() == 1
        # Every request of the run came over the line.
        assert len(chat.server.requests) >= 2 and len(host.taken) - before >= len(chat.server.requests)
        assert set(host.codes) == {200}


@engine
def test_the_computer_away_the_replacement_takes_over_and_without_one_the_run_waits(chat):
    spare = chat.server.origin + "/v1"
    allow(chat.user, chat.server.origin)
    with pc(chat) as host:
        setup(chat)
        answer = chat.client.put("/api/provider/fallback", headers=auth(chat.client),
                                 json=body(chat, base_url=spare, model=MODEL))
        assert answer.status_code == 200, answer.text
        host.stop.set()
    # Asleep: its open question takes the request and says nothing.
    chat.server.requests.clear()
    task = submit(chat.client, "Was ist heute?", tools=True)
    work()
    assert row(task)["state"] == "queued" and row(task)["engine_trace"]["fallback"]["active"], (
        row(task)["state"], row(task)["error"], row(task)["engine_trace"])
    work()
    assert row(task)["state"] == "completed", (row(task)["error"], row(task)["engine_trace"])
    assert chat.server.requests, "the replacement answered"

    # Without a replacement the run waits, says why, and goes on when the computer is back.
    assert chat.client.put("/api/provider/fallback", headers=auth(chat.client), json={"model": "", "provider": "local"}
                           ).status_code == 200
    off(chat)
    task = submit(chat.client, "Und morgen?", tools=True)
    work()
    waiting = row(task)
    assert waiting["state"] == "queued", (waiting["state"], waiting["error"], waiting["engine_trace"])
    note = waiting["engine_trace"]["provider"]
    # Lumen's own sentence, marked as such and never put in the provider's mouth.
    assert (note["lumen"], note["quote"]) == (AWAY, None), note
    with pc(chat):
        due(task)
        work()
        assert row(task)["state"] == "completed", (row(task)["error"], row(task)["engine_trace"])


def passes(data):
    """The passes of the inner way among these bytes; the server's key says what each token is."""
    found = []
    for token in re.findall(rb"gAAAAA[A-Za-z0-9_-]{40,}={0,2}", data):
        try:
            value = json.loads(service_cipher().decrypt(token))
        except (InvalidToken, ValueError):
            continue
        if isinstance(value, dict) and value.get("purpose") == "own-model":
            found.append(token)
    return found


@engine
def test_the_pass_is_written_nowhere(chat, tmp_path, capfd, monkeypatch):
    # The worker's own log is printed as well.
    monkeypatch.setenv("LUMEN_TEST_TRACE", "1")
    assert passes(("Bearer " + ticket(chat)).encode()), "the search itself"
    with pc(chat) as host:
        setup(chat)
        task = submit(chat.client, "Was ist heute?", tools=True)
        work()
        assert row(task)["state"] == "completed", row(task)["error"]
        host.hold = True
        given_up = submit(chat.client, "Und jetzt?", tools=True)
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(work)
            assert host.held.wait(60), (row(given_up)["state"], row(given_up)["error"])
            assert chat.client.post(f"/api/tasks/{given_up}/cancel", json={}).status_code == 200
            running.result(60)
    off(chat)
    waiting = submit(chat.client, "Und morgen?", tools=True)
    work()
    assert row(waiting)["state"] == "queued", row(waiting)["error"]
    logged = capfd.readouterr()
    logs = logged.out + logged.err + (tmp_path / "rust.log").read_text()
    assert "WORKERTRACE" in logs and "lumen-backend ready" in logs
    assert not passes(logs.encode())
    for file in Path(os.environ["LUMEN_DATA"]).rglob("*"):
        assert not file.is_file() or not passes(file.read_bytes()), file
    with connection() as db:
        for table in db.execute("SELECT format('%I.%I', schemaname, tablename) AS name FROM pg_tables "
                                "WHERE schemaname NOT IN ('pg_catalog','information_schema')").fetchall():
            for kept in db.execute(f"SELECT x::text AS kept FROM {table['name']} x").fetchall():
                assert not passes(kept["kept"].encode()), table["name"]


@engine
def test_a_run_given_up_in_the_middle_of_an_answer_stops_the_computer(chat):
    with pc(chat) as host:
        setup(chat)
        host.hold = True
        task = submit(chat.client, "Was ist heute?", tools=True)
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(work)
            assert host.held.wait(60), (row(task)["state"], row(task)["error"])
            assert chat.client.post(f"/api/tasks/{task}/cancel", json={}).status_code == 200
            assert until(lambda: 409 in host.codes, 20), "the computer goes on answering"
            running.result(60)
        assert row(task)["state"] == "cancelled", row(task)["state"]


@engine
def test_the_replacement_and_the_image_model_on_the_computer(chat):
    with pc(chat):
        setup(chat)
        answer = chat.client.put("/api/provider/fallback", headers=auth(chat.client), json=body(chat, api_key="x"))
        assert answer.status_code == 200, answer.text
        assert answer.json()["own_model"] == {"window": 32768, "needed": 24000, "program": "llamacpp", "tools": True}
        assert (stored(chat)["fallback"]["base_url"], stored(chat)["fallback"]["api_key"]) == (address(chat), "")
        chat.server.script = lambda value: '{"left":"red","right":"blue"}'
        answer = chat.client.put("/api/provider/vision", headers=auth(chat.client),
                                 json=body(chat, base_url="", use_main=True))
        assert answer.status_code == 200, answer.text
        assert (stored(chat)["vision"]["base_url"], stored(chat)["vision"]["api_key"]) == (address(chat), "")


@engine
def test_a_code_conversation_through_the_computer(chat, project_runtime):  # noqa: F811
    with pc(chat) as host:
        setup(chat)
        coding = code_project(project_runtime, chat.client, chat.user, chat.server)
        chat.server.requests.clear()
        before = len(host.taken)
        turn = coding.turn("Sag nur OK.")
        work()
        assert row(turn)["state"] == "completed", (row(turn)["error"], row(turn)["engine_trace"], host.codes)
        assert chat.server.requests and len(host.taken) > before
        assert native_worker.step("outbox")["dispatched"] == 0


# The image model beside the main one: a look that gets no answer ends as the tool's answer, never the run.

def with_image_model(chat, **changed):
    """A provider converses, another connection looks at pictures."""
    allow(chat.user, chat.server.origin)
    setup(chat, base_url=chat.server.origin + "/v1")
    chat.server.script = lambda value: '{"left":"red","right":"blue"}'
    answer = chat.client.put("/api/provider/vision", headers=auth(chat.client), json=body(chat, **changed))
    assert answer.status_code == 200, answer.text


def look(chat, monkeypatch, slow=0, seconds=15):
    """A run that looks at a PDF page, with `seconds` for a tool call: what the main model was told."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(chat.api.base_url).rstrip("/"))
    monkeypatch.setenv("LUMEN_TEST_TOOL_CALL", str(seconds))
    file = immutable_file(uuid4(), chat.user["data_owner"], chat.user, "View.pdf", pdf())
    arguments = {"id": str(file["id"]), "revision": 1, "question": "Was steht da?"}

    def script(value):
        if "image_url" in json.dumps(value["messages"]):
            time.sleep(slow)
            return "Rot und blau."
        if any(m["role"] == "tool" for m in value["messages"]):
            return "Fertig."
        names = [tool["function"]["name"] for tool in value.get("tools") or []]
        if not names:
            return "Titel"
        found = next((name for name in names if name.endswith("_lumen_files_describe")), None)
        if found:
            return found, arguments
        loader = next(name for name in names if name.endswith("lumen_tool_call"))
        return loader, {"name": "lumen_files_describe", "arguments": arguments}

    chat.server.script, chat.server.requests[:] = script, []
    task = submit(chat.client, "Schau dir die Datei View.pdf an", tools=True)
    work()
    assert row(task)["state"] == "completed", (row(task)["state"], row(task)["error"], row(task)["engine_trace"])
    told = [m["content"] for value in chat.server.requests for m in value["messages"] if m["role"] == "tool"]
    assert told
    return json.dumps(told[-1], ensure_ascii=False)


@engine
@pytest.mark.parametrize("slow,said", [(3, "Rot und blau."), (40, "zu lange gedauert")])
def test_a_slow_image_model_answers_or_the_tool_says_it_took_too_long(chat, monkeypatch, drive_tools, slow, said):
    with_image_model(chat, base_url=chat.server.origin + "/v1")
    assert said in look(chat, monkeypatch, slow)


@engine
# 15: the next attempt does not fit into the call any more; 170: the engine's own attempts end first (about 90 s).
@pytest.mark.parametrize("seconds", [15, 170])
def test_what_keeps_the_image_model_from_answering_is_the_tool_s_answer(chat, monkeypatch, drive_tools, seconds):
    chat.server.before = ["sicht"]
    with_image_model(chat, base_url=chat.server.origin + "/v1", model="sicht")
    chat.server.refusing = {"sicht": 503}
    assert "sicht does not support chat" in look(chat, monkeypatch, seconds=seconds)


@engine
def test_the_image_model_on_a_computer_that_is_off(chat, monkeypatch, drive_tools):
    with pc(chat):
        with_image_model(chat)
    off(chat)
    # A question of the desktop may still be open and take the request without a word, as a computer that fell asleep
    # does: that is noticed after 15 seconds.
    assert AWAY in look(chat, monkeypatch, seconds=30)


@engine
def test_the_image_model_on_a_computer_no_longer_paired(chat, monkeypatch, drive_tools):
    with pc(chat):
        with_image_model(chat)
    assert chat.client.delete(f"/api/devices/{chat.desk['id']}", headers=auth(chat.client)).status_code == 200
    assert UNPAIRED in look(chat, monkeypatch)


@engine
def test_a_run_without_tools_says_that_the_computer_is_away(chat):
    """Translating takes no tools: the task says why it waits like any run."""
    with pc(chat):
        setup(chat)
    off(chat)
    answer = chat.client.post("/api/translate", headers=auth(chat.client), json={
        "mode": "correct", "text": "Grüezi", "language": "Deutsch", "style": "", "idempotency_key": str(uuid4())})
    assert answer.status_code == 200, answer.text
    task = answer.json()["id"]
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(work)
        note = until(lambda: (row(task)["engine_trace"] or {}).get("provider") or row(task)["state"] not in (
            "queued", "running"), 90)
        assert chat.client.post(f"/api/tasks/{task}/cancel", json={}).status_code == 200
        running.result(120)
    assert isinstance(note, dict) and (note["state"], note.get("lumen"), note["quote"]) == ("waiting", AWAY, None), (
        note, row(task)["state"], row(task)["error"])


@engine
def test_a_run_without_tools_told_to_wait_very_long_is_not_ended_as_over_a_limit(chat):
    """The provider's own failure (503) with a wait longer than a run may stand still: it is shown, and only a limit
    of the account ends a run for it."""
    allow(chat.user, chat.server.origin)
    setup(chat, base_url=chat.server.origin + "/v1")
    chat.server.refusing, chat.server.retry = {MODEL: 503}, "3600"
    answer = chat.client.post("/api/translate", headers=auth(chat.client), json={
        "mode": "correct", "text": "Grüezi", "language": "Deutsch", "style": "", "idempotency_key": str(uuid4())})
    assert answer.status_code == 200, answer.text
    task = answer.json()["id"]
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(work)
        until(lambda: (row(task)["engine_trace"] or {}).get("provider") or row(task)["state"] not in (
            "queued", "running"), 90)
        time.sleep(3)  # the engine is asked for its wait several times
        current = row(task)
        chat.client.post(f"/api/tasks/{task}/cancel", json={})
        running.result(120)
    note = (current["engine_trace"] or {}).get("provider")
    assert current["state"] == "running" and note and note["state"] == "waiting", (current["state"], current["error"], note)
    assert datetime.fromisoformat(note["until"]) - datetime.now(timezone.utc) > timedelta(minutes=30), note


@engine
def test_a_wait_that_is_over_no_longer_stands_as_one(chat):
    """The next attempt runs and has not said a word yet: neither the old reason nor the passed time stands."""
    allow(chat.user, chat.server.origin)
    setup(chat, base_url=chat.server.origin + "/v1")
    release = threading.Event()
    chat.server.refusing, chat.server.retry = {MODEL: 503}, "5"
    chat.server.script = lambda value: "Grüezi." if release.wait(90) else None
    answer = chat.client.post("/api/translate", headers=auth(chat.client), json={
        "mode": "correct", "text": "Grüezi", "language": "Deutsch", "style": "", "idempotency_key": str(uuid4())})
    assert answer.status_code == 200, answer.text
    task = answer.json()["id"]
    note = lambda: (row(task)["engine_trace"] or {}).get("provider")
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(work)
        try:
            assert until(lambda: (note() or {}).get("quote"), 90), (note(), row(task)["state"], row(task)["error"])
            chat.server.refusing = {}
            # The next attempt takes the request and sends not one byte.
            assert until(lambda: note() == {"state": "waiting"}, 40), note()
        finally:
            release.set()
            running.result(120)
    assert row(task)["state"] == "completed" and not note(), (row(task)["state"], row(task)["error"], note())

"""Live talking: her connection `live` beside the conversation's own, and POST /api/live, which opens the voice
provider's session for her browser (rust/src/live.rs). The provider is a local stand-in; no real provider or key."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import service_keys
from database import connection
from test_auth import account
from test_desktop_app_scopes import app_client
from test_desktop_app_session import paired as desktop_paired
from test_mobile_scopes import paired_mobile
from test_project_chat import setup, start
from test_project_sync import paired
from test_rust_api import auth, rust_server as rust_server

KEY = "synthetic-live-key"
MAIN_KEY = "synthetic-main-key"
OFFER = "v=0\r\no=- synthetic-offer\r\n"
ANSWER = "v=0\r\no=- synthetic-answer\r\n"
NOT_SET_UP = "Live reden ist noch nicht eingerichtet. Richte es unter Einstellungen → KI und Modelle ein."
NO_CONSENT = "Erlaube zuerst unter Einstellungen → KI und Modelle, dass Ton und Antworten an den Anbieter der Stimme gehen."
UNSUPPORTED = "Live reden geht bisher nur mit OpenAI oder mit einer eigenen Adresse, die wie OpenAI antwortet."
NO_KEY = "Bitte einen API-Schlüssel für Live reden eintragen."
SHARED = "Live reden geht nur in deinen eigenen Gesprächen, die niemand sonst liest."
NO_ANSWER = "Der Anbieter der Stimme antwortet nicht. Bitte versuche es gleich noch einmal."
NOT_OPENED = ("Der Anbieter hat die Sprachverbindung nicht geöffnet. Prüfe Modell und Zugang unter Einstellungen → KI "
              "und Modelle oder versuche es später erneut.")
NOT_APPROVED = "Diese Anbieteradresse ist nicht von der Serververwaltung freigegeben."
AUTH = "Der Anbieter hat die Anmeldung abgelehnt. Bitte prüfe den Zugang unter Einstellungen → KI und Modelle."
QUOTA = "Das Kontingent beim Anbieter ist ausgeschöpft. Bitte prüfe dein Guthaben."
MODEL = ("Das gewählte Modell ist nicht verfügbar. Prüfe die Adresse oder wähle unter Einstellungen → KI und Modelle "
         "ein anderes Modell.")


@pytest.fixture
def provider(monkeypatch):
    state = SimpleNamespace(calls=[], status=201, reply={
        "session": {"id": "live_sess_synthetic"}, "transport": {"type": "webrtc", "sdp": ANSWER}})

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            state.calls.append(SimpleNamespace(
                path=self.path, authorization=self.headers["authorization"], body=json.loads(body)))
            data = json.dumps(state.reply).encode()
            self.send_response(state.status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.origin = f"http://127.0.0.1:{server.server_port}"
    # Debug builds only: the stand-in answers in place of a built-in provider address.
    monkeypatch.setenv("LUMEN_TEST_PROVIDER_ADDRESS", state.origin + "/v1")
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def chat(provider, isolated_database, rust_server):
    client, user = account()
    return SimpleNamespace(client=client, user=user, provider=provider, server=rust_server)


def api(chat, method, path, body=None, headers=None):
    return chat.server.request(method, path, json=body, headers=headers or auth(chat.client))


def save(chat, **changed):
    body = {"provider": "openai", "api_key": KEY, "model": "gpt-live-1.2", **changed}
    return api(chat, "PUT", "/api/provider/live", body)


def shown(chat):
    return api(chat, "GET", "/api/provider").json()["live"]


def allow(chat, agree=True):
    live = shown(chat)
    return api(chat, "PUT", "/api/live/consent",
               {"agree": agree, "provider": live["provider"], "base_url": live["base_url"]})


def ready(chat, **changed):
    assert save(chat, **changed).status_code == 200
    assert allow(chat).status_code == 200


def talk(chat, parent=None, **changed):
    return api(chat, "POST", "/api/live", {"sdp": OFFER, **({"parent_id": parent} if parent else {}), **changed})


def turn(chat, prompt, result, parent=None, state="completed"):
    body = dict(kind="assistant", prompt=prompt, idempotency_key=str(uuid4()))
    response = api(chat, "POST", "/api/tasks", {**body, **({"parent_id": parent} if parent else {})})
    assert response.status_code == 200, response.text
    identity = response.json()["id"]
    with connection() as db:
        db.execute("UPDATE tasks SET state=%s,result=%s WHERE id=%s", (state, result, identity))
    return identity


def heard(call):
    return [(item["role"], item["content"][0]["type"], item["content"][0]["text"])
            for item in call.body["session"].get("input", [])]


def keys(value):
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in keys(item)}
    return set()


def count_tasks():
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM tasks").fetchone()["n"]


def approve(chat, origin):
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,purpose,approved_by) VALUES(%s,'provider',%s)"
                   " ON CONFLICT DO NOTHING", (origin, chat.user["id"]))


def test_the_live_connection_stands_beside_and_its_key_is_in_no_answer(chat):
    service_keys.store_provider(chat.user["id"], dict(provider="openai", model="openai/main", api_key=MAIN_KEY,
                                                      base_url=""))
    reply = save(chat)
    assert reply.status_code == 200, reply.text
    expected = dict(provider="openai", base_url="", address_approved=True, model="openai/gpt-live-1.2", has_key=True,
                    configured=True, consent=False)
    assert reply.json() == expected and shown(chat) == expected
    assert KEY not in reply.text and KEY not in api(chat, "GET", "/api/provider").text
    stored = service_keys.load_config(chat.user["id"])
    assert stored["live"] == dict(provider="openai", api_key=KEY, model="openai/gpt-live-1.2", base_url="")
    assert stored["model"] == "openai/main" and stored["api_key"] == MAIN_KEY
    with connection() as db:
        raw = db.execute("SELECT config_cipher FROM providers WHERE user_id=%s", (chat.user["id"],)).fetchone()
        assert KEY not in raw["config_cipher"] and "gpt-live" not in raw["config_cipher"]
    other, _ = account()
    assert not api(chat, "GET", "/api/provider", headers=auth(other)).json()["live"]["configured"]
    # Saving the conversation's connection keeps it.
    main = dict(provider="anthropic", model="two", api_key="synthetic-second-key")
    assert api(chat, "POST", "/api/provider", main).status_code == 200
    assert service_keys.load_config(chat.user["id"])["live"] == stored["live"]
    # The same provider keeps its key; an empty model removes the connection.
    assert save(chat, api_key="", model="gpt-live-1.1").status_code == 200
    assert service_keys.load_config(chat.user["id"])["live"]["api_key"] == KEY
    assert save(chat, model="").json()["configured"] is False
    assert "live" not in service_keys.load_config(chat.user["id"])


def test_the_key_of_the_conversation_only_where_she_asks_for_it(chat):
    service_keys.store_provider(chat.user["id"], dict(provider="openai", model="openai/main", api_key=MAIN_KEY,
                                                      base_url=""))
    assert save(chat, api_key="").status_code == 400
    assert save(chat, api_key="", use_main=True).status_code == 200
    assert service_keys.load_config(chat.user["id"])["live"]["api_key"] == MAIN_KEY
    service_keys.store_provider(chat.user["id"], dict(provider="anthropic", model="anthropic/main",
                                                      api_key=MAIN_KEY, base_url=""))
    before = service_keys.load_config(chat.user["id"])
    refused = save(chat, api_key="", use_main=True)
    assert (refused.status_code, refused.json()["detail"]) == (400, UNSUPPORTED)
    assert service_keys.load_config(chat.user["id"]) == before


@pytest.mark.parametrize("changed,sentence", [
    (dict(provider="custom", base_url="https://unapproved.test/v1"), NOT_APPROVED),
    (dict(provider="google"), UNSUPPORTED),
    (dict(api_key=""), NO_KEY),
], ids=["foreign-address", "other-provider", "no-key"])
def test_a_live_connection_that_cannot_talk_is_not_saved(chat, changed, sentence):
    refused = save(chat, **changed)
    assert (refused.status_code, refused.json()["detail"]) == (400, sentence), refused.text
    assert service_keys.load_config(chat.user["id"]) == {}


def test_nothing_is_opened_before_she_allows_it_and_she_takes_it_back(chat):
    nothing = talk(chat)
    assert (nothing.status_code, nothing.json()["detail"]) == (409, NOT_SET_UP)
    assert save(chat).status_code == 200
    refused = talk(chat)
    assert (refused.status_code, refused.json()["detail"]) == (409, NO_CONSENT) and not chat.provider.calls
    # What she allows is the recipient the page showed her.
    stale = api(chat, "PUT", "/api/live/consent", dict(agree=True, provider="custom", base_url="https://a.test"))
    assert stale.status_code == 409 and not shown(chat)["consent"]
    assert allow(chat).json()["consent"] is True
    assert talk(chat).status_code == 200 and len(chat.provider.calls) == 1
    # Another model of the same provider keeps it, and so does the conversation's connection.
    assert save(chat, api_key="", model="gpt-live-1.1").json()["consent"] is True
    main = dict(provider="anthropic", model="two", api_key="synthetic-second-key")
    assert api(chat, "POST", "/api/provider", main).status_code == 200
    assert shown(chat)["consent"] is True
    assert allow(chat, agree=False).json()["consent"] is False
    refused = talk(chat)
    assert (refused.status_code, refused.json()["detail"]) == (409, NO_CONSENT) and len(chat.provider.calls) == 1
    # Another address is another recipient: it asks anew.
    assert allow(chat).status_code == 200
    approve(chat, chat.provider.origin)
    moved = save(chat, provider="custom", base_url=chat.provider.origin + "/own")
    assert moved.status_code == 200 and moved.json()["consent"] is False, moved.text


def test_the_session_hears_her_conversation_and_gets_no_tool(chat, tmp_path):
    first = turn(chat, "Was steht morgen an?", "Um zehn der Zahnarzt.")
    with connection() as db:
        said = [dict(key="a", text="Nur den Vormittag bitte", read=True), dict(key="b", text="ungelesen")]
        db.execute("UPDATE tasks SET said=%s WHERE id=%s", (Jsonb(said), first))
    second = turn(chat, "Und übermorgen?", "Nichts.", first)
    turn(chat, "Geheim aus einem anderen Gespräch", "Auch geheim.")
    ready(chat)
    tasks = count_tasks()
    reply = talk(chat, second)
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"sdp": ANSWER}
    assert count_tasks() == tasks, "the session starts no run"
    [call] = chat.provider.calls
    assert call.path == "/v1/live/sessions" and call.authorization == "Bearer " + KEY
    assert call.body["transport"] == {"type": "webrtc", "sdp": OFFER}
    session = call.body["session"]
    assert set(session) == {"model", "instructions", "delegation", "store", "wake_policy", "idle_timeout_s", "input"}
    assert session["model"] == "gpt-live-1.2" and session["delegation"] == {"type": "client"}
    assert session["store"] is False and session["wake_policy"] == {"type": "speech"}
    assert 5 <= session["idle_timeout_s"] <= 60
    assert not keys(call.body) & {"tools", "tool_choice", "responses", "functions", "triggers"}
    assert heard(call) == [
        ("user", "input_text", "Was steht morgen an?"),
        ("user", "input_text", "Nur den Vormittag bitte"),
        ("assistant", "output_text", "Um zehn der Zahnarzt."),
        ("user", "input_text", "Und übermorgen?"),
        ("assistant", "output_text", "Nichts."),
    ]
    assert "Geheim" not in json.dumps(call.body, ensure_ascii=False)
    # A new conversation brings nothing along.
    assert talk(chat).status_code == 200
    assert heard(chat.provider.calls[-1]) == []
    log = (tmp_path / "rust.log").read_text()
    for private in (KEY, "synthetic-offer", "synthetic-answer", "Zahnarzt", "live_sess_synthetic"):
        assert private not in log


def test_text_lumen_put_together_is_not_her_word(chat):
    first = turn(chat, "Von Lumen geschrieben", "Erledigt.")
    with connection() as db:
        db.execute("UPDATE tasks SET asked=false WHERE id=%s", (first,))
    ready(chat)
    assert talk(chat, first).status_code == 200
    assert heard(chat.provider.calls[-1]) == [("assistant", "output_text", "Erledigt.")]


def test_the_history_stays_within_what_the_provider_takes(chat):
    parent = None
    for number in range(6):
        parent = turn(chat, f"Frage {number}", f"Antwort {number} " + "ä" * 6000, parent)
    ready(chat)
    assert talk(chat, parent).status_code == 200
    items = heard(chat.provider.calls[-1])
    texts = [text for _, _, text in items]
    # Each token is at least one byte, so this many bytes never exceed the provider's 8192 tokens.
    assert sum(len(text.encode()) for text in texts) <= 8192 and len(items) <= 128
    assert "Frage 5" in texts and texts[-1].startswith("Antwort 5 ") and texts[-1].endswith("…")
    assert "Frage 0" not in texts


def test_what_a_connected_service_answered_stays_out(chat):
    first = turn(chat, "Frag den Dienst", "Antwort aus dem Dienst")
    receipt = {"_remote_mcp": dict(id=str(uuid4()), revision=1, origin="https://mcp.test", generation=1, tool="read",
                                   request_hash="0" * 64)}
    with connection() as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,"
                   "source_revisions) SELECT %s,id,data_owner,actor_id,'mcp_read','{}','completed',%s FROM tasks"
                   " WHERE id=%s", (uuid4(), Jsonb(receipt), first))
    ready(chat)
    assert talk(chat, first).status_code == 200
    assert heard(chat.provider.calls[-1]) == [("user", "input_text", "Frag den Dienst")]


def test_a_conversation_whose_source_is_gone_does_not_go_to_the_voice(chat):
    note = api(chat, "POST", "/api/documents", dict(kind="note", title="Arzt", body="Dr. Quellmann", ai_override=True,
                                                    operation_id=str(uuid4()))).json()
    first = turn(chat, "Wer ist mein Zahnarzt?", "Dr. Quellmann", state="running")
    with connection() as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,"
                   "sources,source_revisions) SELECT %s,id,data_owner,actor_id,'lumen_notes_read','{}','completed',%s,%s FROM tasks"
                   " WHERE id=%s", (uuid4(), Jsonb([note["id"]]), Jsonb({note["id"]: note["revision"]}), first))
    ready(chat)
    assert talk(chat, first).status_code == 200  # also while the run works
    assert "Quellmann" in str(heard(chat.provider.calls[-1]))
    gone = api(chat, "DELETE", f"/api/documents/{note['id']}?revision={note['revision']}")
    assert gone.status_code == 200, gone.text
    reply = talk(chat, first)
    assert reply.status_code == 409 and "Beginne ein neues Gespräch." in reply.json()["detail"], reply.text
    assert len(chat.provider.calls) == 1


def test_only_her_own_conversation_that_nobody_else_reads(chat):
    other, _ = account()
    foreign = api(chat, "POST", "/api/tasks", dict(kind="assistant", prompt="Fremd", idempotency_key=str(uuid4())),
                  headers=auth(other)).json()["id"]
    ready(chat)
    for unknown in (foreign, str(uuid4())):
        reply = talk(chat, unknown)
        assert reply.status_code == 404, reply.text
    assert not chat.provider.calls
    client, user, project, _ = setup()
    chat.client, chat.user = client, user
    task = start(client, project).json()["task"]["id"]
    ready(chat)
    reply = talk(chat, task)
    assert (reply.status_code, reply.json()["detail"]) == (403, SHARED), reply.text
    assert not chat.provider.calls


def test_the_full_row_says_whether_a_chat_reads_along(chat):
    # The page offers no button where POST /api/live would refuse: it reads this from the row of the open turn.
    first = turn(chat, "Was steht an?", "Nichts.")
    second = turn(chat, "Und morgen?", "Auch nichts.", parent=first)

    def read_by_chat():
        row = api(chat, "GET", f"/api/tasks/{second}")
        assert row.status_code == 200, row.text
        return row.json()["read_by_chat"]

    with connection() as db:
        user = db.execute("SELECT actor_id FROM tasks WHERE id=%s", (first,)).fetchone()["actor_id"]
        db.execute("INSERT INTO chat_runs(task_id,chat_id,user_id) VALUES(%s,%s,%s)", (second, uuid4(), user))
    assert read_by_chat() is False  # her own window beside a chat: nobody else reads it
    with connection() as db:
        db.execute("INSERT INTO chat_runs(task_id,chat_id,user_id,message_id) VALUES(%s,%s,%s,%s)",
                   (first, uuid4(), user, uuid4()))
    assert read_by_chat() is True
    ready(chat)
    reply = talk(chat, second)
    assert (reply.status_code, reply.json()["detail"]) == (403, SHARED), reply.text


def test_only_her_signed_in_browser_opens_a_session(chat):
    owner, _, mobile, _ = paired_mobile()
    chat.client = owner
    ready(chat)
    _, device = paired(owner, ["tasks"])
    # A program on her desktop: its window for the chat holds what the device holds, and is no browser of hers either.
    her, desktop_user, desktop, native = desktop_paired()
    rights = "/api/devices/" + desktop["id"] + "/data-access"
    granted = her.put(rights, json=dict(areas=["chat", "notes", "tasks"], revision=her.get(rights).json()["revision"]))
    assert granted.status_code == 200, granted.text
    windows = [app_client(native, desktop_user, desktop, name) for name in ("chat", "notes")]
    without = {key: value for key, value in auth(owner).items() if key != "X-Lumen-CSRF"}
    for headers, status in (({"Authorization": "Bearer " + device["token"]}, 403), (auth(mobile), 403),
                            (without, 403), ({"Origin": "http://testserver"}, 401),
                            *((auth(window), 403) for window in windows)):
        for method, path, body in (("POST", "/api/live", dict(sdp=OFFER)),
                                   ("PUT", "/api/provider/live", dict(provider="openai", model="")),
                                   ("PUT", "/api/live/consent", dict(agree=False))):
            reply = api(chat, method, path, body, headers=headers)
            assert reply.status_code == status, (path, headers.keys(), reply.text)
    assert not chat.provider.calls and shown(chat)["consent"] is True


@pytest.mark.parametrize("body", [{}, dict(sdp=""), dict(sdp=OFFER, tools=[]), dict(sdp=OFFER, instructions="x"),
                                  dict(sdp="v=0" + "a" * 70_000)],
                         ids=["empty", "no-offer", "tools", "instructions", "too-large"])
def test_the_browser_sends_only_its_offer(chat, body):
    ready(chat)
    reply = api(chat, "POST", "/api/live", body)
    assert reply.status_code in (413, 422), reply.text
    assert not chat.provider.calls


@pytest.mark.parametrize("status,reply,sentence", [
    (401, {"error": {"message": "Incorrect API key provided: upstream-words", "code": "invalid_api_key"}}, AUTH),
    (429, {"error": {"message": "upstream-words", "type": "insufficient_quota"}}, QUOTA),
    (429, {"error": {"message": "upstream-words", "code": "credit_balance_exhausted"}}, QUOTA),
    (429, {"error": {"message": "upstream-words", "code": "slow_down"}}, None),
    (404, {"error": {"message": "upstream-words", "code": "model_not_found"}}, MODEL),
    (400, {"error": {"message": "upstream-words", "code": "invalid_model"}}, MODEL),
    (500, {"error": {"message": "upstream-words"}}, NOT_OPENED),
    (201, {"session": {"id": "without an answer"}, "error": "upstream-words"}, NOT_OPENED),
], ids=["wrong-key", "no-balance", "spend-limit", "busy", "no-model", "bad-model", "down", "no-answer-sdp"])
def test_a_refusal_of_the_provider_is_said_in_one_sentence(chat, tmp_path, status, reply, sentence):
    ready(chat)
    chat.provider.status, chat.provider.reply = status, reply
    refused = talk(chat)
    assert refused.status_code == 502, refused.text
    detail = refused.json()["detail"]
    if sentence:
        assert detail == sentence
    else:
        assert detail.startswith("Der Modellanbieter nimmt gerade keine Anfragen dieses Kontos an")
    assert "upstream-words" not in refused.text and len(chat.provider.calls) == 1, "asked once, never again"
    log = (tmp_path / "rust.log").read_text()
    assert "upstream-words" not in log and KEY not in log


def test_an_address_nobody_answers_and_one_withdrawn_since(chat):
    approve(chat, "http://127.0.0.1:9")
    ready(chat, provider="custom", base_url="http://127.0.0.1:9/v1")
    gone = talk(chat)
    assert (gone.status_code, gone.json()["detail"]) == (502, NO_ANSWER), gone.text
    approve(chat, chat.provider.origin)
    ready(chat, provider="custom", base_url=chat.provider.origin + "/own")
    assert talk(chat).status_code == 200
    assert chat.provider.calls[-1].path == "/own/live/sessions"
    with connection() as db:
        db.execute("DELETE FROM service_origins WHERE purpose='provider'")
    refused = talk(chat)
    assert (refused.status_code, refused.json()["detail"]) == (400, NOT_APPROVED) and len(chat.provider.calls) == 1

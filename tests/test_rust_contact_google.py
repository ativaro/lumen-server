"""Suggestions from Google's contacts over the person's own connection to Google's people MCP service
(`rust/src/inbox_recipients.rs`). A local TLS peer stands in for the service and answers its tool; no provider,
account or model."""
import time
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from database import connection
from rust_tool_fixture import drive_tools as drive_tools, invoke, running
from test_auth import account
from test_inbox import setup
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_oauth import CALLBACK, ends
from test_rust_mcp_watch import OAuthFixture, peer as peer
from test_rust_service_client import connected


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


MODERN = pytest.mark.parametrize("peer", ["modern"], indirect=True)


class Google:
    """`search_contacts` of Google's people service as its published description gives it."""

    def __init__(self, peer):
        self.calls, self.listed, self.fail = [], 0, None
        self.tools = ["search_contacts", "search_directory_people", "get_user_profile"]
        self.results = [dict(name="Alex Muster", email="alex.muster@example.test"),
                        dict(name="Alex Muster", email="ALEX.MUSTER@example.test"),
                        dict(name="Ohne Adresse", email=""),
                        # Google matched this one by something that is in neither name nor address.
                        dict(name="Sandra Beispiel", email="sb@firma.example.test")]
        peer["question"] = self

    def __call__(self, handler, value):
        if value["method"] == "tools/list":
            self.listed += 1
            result = dict(tools=[dict(name=name, inputSchema=dict(type="object")) for name in self.tools])
        elif value["method"] == "tools/call":
            name, args = value["params"]["name"], value["params"]["arguments"]
            assert name == "search_contacts" and set(args) == {"query", "maxResults"}
            assert isinstance(args["query"], str) and 0 < args["maxResults"] <= 30
            self.calls.append((name, args))
            if self.fail:
                handler.reply(self.fail, {})
                return True
            result = dict(content=[], structuredContent=dict(results=self.results))
        else:
            return False
        handler.reply(200, dict(jsonrpc="2.0", id=value["id"], result=result))
        return True


def rows(sql, *args):
    with connection() as db:
        return db.execute(sql, args).fetchall()


def run(sql, *args):
    with connection() as db:
        db.execute(sql, args)


def choose(rust_server, owner, service, **changes):
    now = rust_server.get("/api/inbox/preferences", headers=auth(owner))
    assert now.status_code == 200, now.text
    body = now.json() | dict(contact_service_id=service and service["id"]) | changes
    return rust_server.put("/api/inbox/preferences", headers=auth(owner), json=body)


def first_page(rust_server, owner, service):
    path = "/api/inbox/read-checks/contacts/" + service["id"]
    until = time.monotonic() + 5
    while True:
        check = rust_server.get(path, headers=auth(owner)).json()
        if check and check.get("state") == "ok":
            return check
        assert time.monotonic() < until, check
        time.sleep(.05)


def asked(rust_server, owner, query):
    return rust_server.get("/api/inbox/recipients/connected", headers=auth(owner), params=dict(query=query))


@MODERN
def test_the_chosen_connection_suggests_from_three_characters(peer, rust_server, drive_tools):
    google = Google(peer)
    owner, user, service = connected(peer)
    assert asked(rust_server, owner, "alex").json() == dict(items=[]), "nothing is chosen yet"

    google.tools = ["get_user_profile"]
    refused = choose(rust_server, owner, service)
    assert refused.status_code == 422 and "search_contacts" in refused.json()["detail"], refused.text
    assert rows("SELECT 1 FROM inbox_preferences WHERE contact_service_id IS NOT NULL") == []
    google.tools = ["search_contacts"]
    stranger, _ = account()
    assert choose(rust_server, stranger, service).status_code == 424
    saved = choose(rust_server, owner, service)
    assert saved.status_code == 200 and saved.json()["contact_service_id"] == service["id"], saved.text
    first_page(rust_server, owner, service)
    assert google.calls == [("search_contacts", dict(query="", maxResults=10))]
    google.calls.clear()
    listed = google.listed
    assert choose(rust_server, owner, service, shortcuts=True).status_code == 200
    assert google.listed == listed, "an unrelated change asks Google nothing"
    assert "contact_service_id" not in rows("SELECT payload FROM inbox_preferences")[0]["payload"]

    assert asked(rust_server, owner, " al ").json() == dict(items=[]) and google.calls == []
    assert asked(rust_server, stranger, "alex").json() == dict(items=[])
    found = asked(rust_server, owner, "ale")
    assert found.status_code == 200, found.text
    assert found.json()["items"] == [
        dict(name="Alex Muster", email="alex.muster@example.test", source="google"),
        dict(name="Sandra Beispiel", email="sb@firma.example.test", source="google")]
    assert google.calls == [("search_contacts", dict(query="ale", maxResults=10))]
    # What shows at once stays local: it asks nobody.
    local = rust_server.get("/api/inbox/recipients", headers=auth(owner), params=dict(query="alex"))
    assert local.json() == [] and len(google.calls) == 1
    # Nothing of the contacts is kept.
    assert rows("SELECT 1 FROM inbox_provider_contacts") == [] == rows("SELECT 1 FROM inbox_contacts")

    # The model's tool finds the same people, and asks only from three characters.
    task = running(owner, user)
    assert [row["email"] for row in invoke(task, "lumen_inbox_recipients", dict(query="ale"))] == [
        "alex.muster@example.test", "sb@firma.example.test"]
    assert invoke(task, "lumen_inbox_recipients", dict(query="al")) == [] and len(google.calls) == 2

    assert choose(rust_server, owner, None).status_code == 200
    assert asked(rust_server, owner, "alex").json() == dict(items=[]) and len(google.calls) == 2
    # A connection she removed is not asked and complains about nothing.
    assert choose(rust_server, owner, service).status_code == 200
    first_page(rust_server, owner, service)
    assert rust_server.delete("/api/services/" + service["id"], headers=auth(owner)).status_code == 200
    gone = asked(rust_server, owner, "alex")
    assert gone.status_code == 200 and gone.json() == dict(items=[]) and len(google.calls) == 3, gone.text


@MODERN
def test_an_ended_sign_in_is_told_once_and_an_outage_is_not(peer, rust_server):
    google = Google(peer)
    owner, user, service = connected(peer, headers={}, oauth=True)
    store = OAuthFixture(service["id"], user, service["revision"])
    store.write(dict(client=dict(client_id="synthetic-client", token_endpoint_auth_method="none",
                                 redirect_uris=[CALLBACK]),
                     metadata=dict(token_endpoint=peer["origin"] + "/token")))
    valid = store.read() | dict(tokens=dict(access_token="synthetic-mcp-secret", token_type="Bearer",
                                            refresh_token="synthetic-refresh"), expires_at=time.time() + 3600)
    store.write(valid)
    assert choose(rust_server, owner, service).status_code == 200
    first_page(rust_server, owner, service)
    notices = lambda: rows("SELECT title,origin,resolved FROM notifications WHERE source_key LIKE 'account-sign-in:%%'")

    google.fail, calls = 503, len(google.calls)
    outage = asked(rust_server, owner, "alex")
    # No `retry-after`: the web client would send the same counted search again, up to three times.
    assert outage.status_code == 503 and "retry-after" not in outage.headers and notices() == []
    assert len(google.calls) == calls + 1
    path = "/api/inbox/read-checks/contacts/" + service["id"]
    broken = rust_server.get(path, headers=auth(owner)).json()
    assert broken["state"] == "failed" and broken["since"] and broken["reason"]
    google.fail = None
    assert asked(rust_server, owner, "alex").json()["items"]
    assert rust_server.get(path, headers=auth(owner)).json() == {"state": "ok"}
    # A server that stopped in the middle of a check leaves it running; the next search ends it.
    run("""UPDATE inbox_preferences SET read_check='{"state":"checking","started":"2026-01-01T00:00:00Z"}'""")
    assert asked(rust_server, owner, "alex").json()["items"]
    assert rust_server.get(path, headers=auth(owner)).json() == {"state": "ok"}

    store.write(valid | dict(expires_at=time.time() - 1))
    peer["reject_refresh"] = True
    ended = dict(items=[], sign_in=service["id"])
    assert asked(rust_server, owner, "alex").json() == ended
    [notice] = notices()
    assert notice["title"] == "Deine Google-Kontakte brauchen eine neue Anmeldung"
    assert notice["origin"] == dict(kind="inbox_account", id=service["id"], item_ref="contacts")
    before = peer["refreshes"], len(google.calls)
    assert asked(rust_server, owner, "alex").json() == ended
    assert (peer["refreshes"], len(google.calls), len(notices())) == (*before, 1)

    # She signs the connection in again: the next text is asked for, and the notice is done with.
    peer["reject_refresh"] = False
    store.write(valid)
    rust_server.post("/api/services/mcp/" + service["id"] + "/oauth", headers=auth(owner)).raise_for_status()
    ends(rust_server, owner, service["id"], "ready")
    assert notices()[0]["resolved"] is True
    assert asked(rust_server, owner, "alex").json()["items"]


def test_the_old_fetch_is_gone_and_what_it_stored_stays(monkeypatch, tmp_path, rust_server):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    scan, contact = uuid4(), uuid4()
    run("INSERT INTO inbox_contact_sources(account_id,user_id,config_cipher,complete_id) VALUES(%s,%s,'kept',%s)",
        cfg["id"], user["id"], scan)
    run("INSERT INTO inbox_provider_contacts(id,account_id,user_id,scan_id,payload) VALUES(%s,%s,%s,%s,%s)",
        contact, cfg["id"], user["id"], scan, Jsonb(dict(name="Alter Abzug", email="abzug@example.test")))
    kept = rows("SELECT * FROM inbox_provider_contacts"), rows("SELECT * FROM inbox_contact_sources")
    found = lambda: (rust_server.get("/api/inbox/recipients", headers=auth(owner), params=dict(query="abzug")).json(),
                     rust_server.get("/api/inbox/contacts/discovered", headers=auth(owner)).json())
    assert "Alter Abzug" not in str(found())
    path = "/api/inbox/accounts/" + cfg["id"] + "/contacts"
    for response in (rust_server.get(path, headers=auth(owner)), rust_server.delete(path, headers=auth(owner)),
                     rust_server.post(path + "/sync", headers=auth(owner))):
        assert response.status_code == 404, response.text
    refused = rust_server.post("/api/inbox/oauth/google/start", headers=auth(owner),
                               json=dict(account_id=cfg["id"], purpose="contacts"))
    assert refused.status_code == 422, refused.text
    assert (rows("SELECT * FROM inbox_provider_contacts"), rows("SELECT * FROM inbox_contact_sources")) == kept
    # A paired address book of another provider still comes from its snapshot.
    run("""UPDATE mail_accounts SET preferences=preferences||'{"bridge":{"provider":"proton"}}' WHERE id=%s""", cfg["id"])
    assert str(found()).count("Alter Abzug") == 2


@MODERN
def test_new_contact_connection_reads_one_page_without_saving_people(peer, rust_server):
    google = Google(peer)
    owner, _, service = connected(peer)
    assert choose(rust_server, owner, service).status_code == 200
    check = first_page(rust_server, owner, service)
    assert google.calls == [("search_contacts", dict(query="", maxResults=10))]
    assert check == {"state": "ok"}
    assert rows("SELECT 1 FROM inbox_provider_contacts") == [] == rows("SELECT 1 FROM inbox_contacts")

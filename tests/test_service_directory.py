"""The directory of known services (server/service_directory.json) and what the server says about each entry."""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

import native_worker
import service_keys
from database import connection
from test_auth import account
from test_infrastructure import open_session, remote
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_oauth import wait
from test_rust_mcp_watch import peer as peer
from test_run_continuity import settle

pytestmark = [pytest.mark.usefixtures("isolated_database"), pytest.mark.parametrize("peer", ["modern"], indirect=True)]
DIRECTORY = json.loads((Path(__file__).parents[1] / "server" / "service_directory.json").read_text())


def origin(url):
    parts = urlsplit(url)
    return parts.scheme + "://" + parts.netloc


def complete_step(step):
    assert set(step) <= {"text", "link", "label", "copy", "values", "secret"} and step["text"].strip(), step
    assert bool(step.get("link")) == bool(step.get("label")) and step.get("link", "https://x").startswith("https://")
    assert step.get("copy") in (None, "redirect"), step
    assert step.get("secret") in (None, True)
    for item in step.get("values", []):
        assert set(item) == {"label", "value"} and all(item.values())


def at(entry, typed):
    """The entry's address for what a person typed: `{}` stands for the service's own address."""
    return entry["url"].replace("{}", typed)


def test_every_entry_of_the_directory_is_complete(peer):
    guides, entries = DIRECTORY["guides"], DIRECTORY["entries"]
    assert entries and len({entry["id"] for entry in entries}) == len(entries)
    assert len({entry["title"] for entry in entries}) == len(entries)
    assert len({entry["url"] for entry in entries}) == len(entries)
    assert {entry.get("guide") for entry in entries} - {None} == set(guides)
    for entry in entries:
        assert set(entry) <= {"id", "title", "about", "app", "connect", "url", "scopes", "targets", "guide",
                              "before", "https", "address", "key", "apis"}, entry
        assert entry["title"].strip() and entry["about"].strip(), entry
        # Under the person's own address the entry asks for it; otherwise the address is fixed.
        if "address" in entry:
            assert entry["url"].startswith("{}/") and entry["url"].count("{}") == 1, entry
            assert set(entry["address"]) == {"text", "example"} and all(entry["address"].values()), entry
        else:
            assert entry["url"].startswith("https://") and urlsplit(entry["url"]).netloc and "{}" not in entry["url"], entry
        # A key goes into one header of the connection, where header values live; it replaces the sign-in.
        if "key" in entry:
            assert set(entry["key"]) == {"text", "header", "prefix"} and entry["key"]["text"] and entry["key"]["header"], entry
            assert not {"scopes", "guide", "app"} & set(entry), entry
        assert not (entry.get("app") and ("address" in entry or "key" in entry)), entry
        # A service that asks for no rights has no `scopes` at all: an empty list would not be found again.
        if entry.get("guide") == "google":
            assert len(entry["apis"]) == 2 and entry["apis"][0].endswith(" API")
            assert entry["apis"][1] == urlsplit(entry["url"]).hostname
        if "scopes" in entry:
            assert entry["scopes"] and all(scope and scope == scope.strip() for scope in entry["scopes"]), entry
        assert entry.get("app") in (None, "mail", "calendar", "contacts"), entry
        assert bool(entry.get("app")) == bool(entry.get("connect", "").strip()), entry
        for target in entry.get("targets", []):
            assert target == origin(target) and target.startswith("https://") and target != origin(entry["url"]), entry
        if "before" in entry:
            complete_step(entry["before"])
        # A link that creates the app at the provider asks there for the very rights the entry asks for.
        for step in guides.get(entry.get("guide"), {}).get("steps", []):
            manifest = parse_qs(urlsplit(step.get("link", "")).query).get("manifest_json")
            if manifest:
                assert json.loads(manifest[0])["oauth_config"]["scopes"]["user"] == entry["scopes"], entry
    for guide in guides.values():
        assert guide["steps"]
        for step in guide["steps"]:
            complete_step(step)
        # The service has to be told where to send the person back.
        assert any(step.get("copy") == "redirect" for step in guide["steps"])
        assert set(guide) <= {"https", "targets", "steps", "token_auth", "notice"}
        if "notice" in guide:
            assert guide["notice"].strip()
        assert guide.get("token_auth") in (None, "client_secret_post")
        assert all(target == origin(target) and target.startswith("https://") for target in guide.get("targets", []))


def test_the_directory_names_missing_targets_and_the_unfinished_connection(peer, rust_server):
    owner, user = account()
    read = lambda client=owner: rust_server.get("/api/services/directory", headers=auth(client))
    first = read().json()
    assert first["redirect"] == "http://testserver/api/services/mcp/oauth/callback" and first["may_allow"] is False
    entries = {entry["id"]: entry for entry in first["entries"]}
    assert list(entries) == [entry["id"] for entry in DIRECTORY["entries"]]
    mail = entries["google-mail"]
    google = DIRECTORY["guides"]["google"]
    assert "sieben Tagen" in mail["notice"] and "IP-Adresse" in mail["notice"]
    assert "External" in mail["notice"] and "Gemini" in mail["notice"]
    for raw in DIRECTORY["entries"]:
        assert entries[raw["id"]].get("notice") == DIRECTORY["guides"].get(raw.get("guide"), {}).get("notice")
        said, guide = entries[raw["id"]], DIRECTORY["guides"].get(raw.get("guide"), {})
        assert said["https"] is bool(raw.get("https") or guide.get("https")), raw["id"]
        assert said.get("before") == raw.get("before") and said["steps"] == guide.get("steps"), raw["id"]
        assert said.get("token_auth") == guide.get("token_auth"), raw["id"]
        assert said.get("address") == raw.get("address") and said.get("key") == raw.get("key"), raw["id"]
    assert mail["steps"] == google["steps"] and mail["https"] is True and "guide" not in mail
    wanted = [origin(mail["url"]), *google["targets"]]
    assert mail["missing"] == wanted and mail["unfinished"] is None

    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
        for target in google["targets"]:
            db.execute("INSERT INTO service_origins(origin,purpose,approved_by) VALUES(%s,'service',%s)", (target, user["id"]))
    second = read().json()
    assert second["may_allow"] is True
    assert {entry["id"]: entry["missing"] for entry in second["entries"]}["google-mail"] == [origin(mail["url"])]

    # An interrupted setup is found again, so it does not leave a second connection behind. The row is
    # moved to the service's address here: no test resolves or reaches it.
    saved = owner.post("/api/services/mcp", json=dict(id=str(uuid4()), revision=0, title=mail["title"],
        url=peer["origin"] + "/mcp", oauth=True, headers={}, scopes=mail["scopes"], allow_tools=False))
    assert saved.status_code == 200, saved.text

    def store(**change):
        with connection(user["id"]) as db:
            row = db.execute("SELECT * FROM service_access WHERE id=%s", (saved.json()["id"],)).fetchone()
            cfg = {**service_keys.service_config(row), **change}
            db.execute("UPDATE service_access SET config_cipher=%s,origin=%s WHERE id=%s",
                       (service_keys.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), cfg["origin"], row["id"]))

    store(url=mail["url"], origin=origin(mail["url"]))
    found = {entry["id"]: entry["unfinished"] for entry in read().json()["entries"]}
    assert found == {entry["id"]: saved.json()["id"] if entry["id"] == "google-mail" else None
                     for entry in DIRECTORY["entries"]}
    # A connection to the same address with more rights, such as one set up by hand, is not taken over.
    for other_rights in (dict(allow_tools=True), dict(scopes=None), dict(scopes=[*mail["scopes"], "openid"])):
        store(**other_rights)
        assert read().json()["entries"][0]["unfinished"] is None, other_rights
        store(allow_tools=False, scopes=mail["scopes"])
    assert read().json()["entries"][0]["unfinished"] == saved.json()["id"]
    other, _ = account()
    assert [entry["unfinished"] for entry in read(other).json()["entries"]] == [None] * len(entries)
    # What the guide posts is stored as it stands, a bare address and the order of the rights too: the server
    # finds a connection again by comparing both with the entry.
    for raw in (raw for raw in DIRECTORY["entries"] if "key" not in raw):
        identity, path = str(uuid4()), urlsplit(at(raw, "https://own.test")).path
        rights = {"scopes": raw["scopes"]} if "scopes" in raw else {}
        kept = owner.post("/api/services/mcp", json=dict(id=identity, revision=0, title=raw["title"],
            url=peer["origin"] + path, oauth=True, headers={}, allow_tools=not raw.get("app"), **rights))
        assert kept.status_code == 200, kept.text
        with connection(user["id"]) as db:
            cfg = service_keys.service_config(db.execute("SELECT * FROM service_access WHERE id=%s", (identity,)).fetchone())
        assert cfg["url"] == peer["origin"] + path and cfg["scopes"] == raw.get("scopes"), raw["id"]
        owner.delete("/api/services/" + identity).raise_for_status()
    # A signed-in connection is finished: it is chosen in the app, not set up again, and the list says so.
    connected = lambda: {entry["id"] for entry in read().json()["entries"] if entry["connected"]}
    assert connected() == set()
    store(oauth_data={"tokens": {"access_token": "synthetic-token"}})
    last = read()
    assert [entry["unfinished"] for entry in last.json()["entries"]] == [None] * len(entries)
    assert "synthetic-token" not in last.text
    assert connected() == {"google-mail"}
    assert not any(entry["connected"] for entry in read(other).json()["entries"])
    store(enabled=False)
    assert connected() == set()

    # An entry without an app is for tasks: its connection has the all-tools switch, and only then counts.
    plain = next(entry for entry in DIRECTORY["entries"]
                 if not {"app", "scopes", "address", "key"} & set(entry))
    second = owner.post("/api/services/mcp", json=dict(id=str(uuid4()), revision=0, title=plain["title"],
        url=peer["origin"] + "/mcp", oauth=True, headers={}, allow_tools=True))
    assert second.status_code == 200, second.text
    saved = second
    store(url=plain["url"], origin=origin(plain["url"]))
    unfinished = lambda: {entry["id"]: entry["unfinished"] for entry in read().json()["entries"]}[plain["id"]]
    assert unfinished() == second.json()["id"]
    store(allow_tools=False)
    assert unfinished() is None
    store(oauth_data={"tokens": {"access_token": "synthetic-token"}})
    assert connected() == set()
    store(allow_tools=True)
    assert connected() == {plain["id"]} and unfinished() is None


@pytest.mark.parametrize("identity, switch", [("google-drive", True), ("notion", True), ("notion", False), ("gitlab-own", True)])
def test_an_entry_without_an_app_is_a_connection_for_tasks(monkeypatch, peer, rust_server, identity, switch):
    """The guide's own request for an entry without `app`: signed in, a task calls the service's tools. With the
    switch off, as an app's connection is saved, no task gets them."""
    entry = next(entry for entry in DIRECTORY["entries"] if entry["id"] == identity)
    assert not entry.get("app")
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    peer["oauth"] = True
    owner, _ = account()
    service = str(uuid4())
    # The guide sends the entry only where it asked for something.
    asked_for = "address" in entry
    url = at(entry, peer["origin"]) if asked_for else peer["origin"] + "/mcp"
    peer["resource"] = url
    body = dict(id=service, revision=0, title=entry["title"], url=url, oauth=True, headers={},
                allow_tools=switch, **({"scopes": entry["scopes"]} if "scopes" in entry else {}),
                **({"entry": entry["id"]} if asked_for else {}))
    saved = owner.post("/api/services/mcp", json=body)
    assert saved.status_code == 200, saved.text
    path = "/api/services/mcp/" + service + "/oauth"
    assert rust_server.post(path, headers=auth(owner)).status_code == 200
    asked = parse_qs(urlsplit(wait(rust_server, owner, service, "waiting")["url"]).query)
    peer["challenge"] = asked["code_challenge"][0]
    answered = rust_server.get("/api/services/mcp/oauth/callback", headers=auth(owner),
                               params=dict(code="synthetic-code", state=asked["state"][0], iss=peer["origin"]))
    assert answered.status_code == 200, answered.text
    wait(rust_server, owner, service, "ready")
    if asked_for:
        assert said(rust_server, owner, identity)["connected"] is True
    seen = use(monkeypatch, owner)
    assert seen["servers"] == int(switch)
    assert peer["methods"].count("tools/call") == int(switch)
    if switch:
        assert not seen["called"].get("isError"), seen["called"]


def said(rust_server, owner, identity):
    reply = rust_server.get("/api/services/directory", headers=auth(owner))
    reply.raise_for_status()
    return next(entry for entry in reply.json()["entries"] if entry["id"] == identity)


def use(monkeypatch, owner):
    """A task of the person that reads with the tool of every service it is given."""
    seen = {}

    def script(task, context, check, progress=None):
        servers = list((task["_native"].get("remote_mcp") or {}).values())
        seen["servers"] = len(servers)
        for server in servers:
            session = open_session(server)
            remote(server, "tools/list", identity=3, session=session).raise_for_status()
            called = remote(server, "tools/call", dict(name="read_state", arguments={"limit": 2}), 4, session)
            seen["called"] = called.json()["result"]
        return "Gelesen."

    monkeypatch.setattr(native_worker, "run", script)
    task = owner.post("/api/tasks", json=dict(prompt="Lies den Stand beim Dienst", idempotency_key=str(uuid4())))
    assert task.status_code == 200, task.text
    native_worker.execute(task.json()["id"])
    assert settle(task.json()["id"])["state"] == "completed"
    return seen


def test_a_service_under_its_own_address_with_a_key(monkeypatch, peer, rust_server):
    """The guide's own requests: saved without the tools switch, asked, then switched on. A wrong key leaves it
    unfinished and no task gets its tools; a mistyped address is corrected over the same connection."""
    entry = next(entry for entry in DIRECTORY["entries"] if entry["id"] == "home-assistant")
    assert "address" in entry and "key" in entry
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    peer["oauth"] = True  # the peer answers 401 to any other key
    owner, _ = account()
    first = said(rust_server, owner, entry["id"])
    assert first["missing"] == [] and first["saved"] is None and first["connected"] is False
    # A person who is no administrator reads the allowed targets: the guide compares the typed address with them.
    assert rust_server.get("/api/services/origins", headers=auth(owner)).status_code == 200

    service = str(uuid4())
    check = "/api/services/mcp/" + service + "/check"

    def save(revision, **body):
        reply = owner.post("/api/services/mcp", json=dict(id=service, revision=revision, title=entry["title"], **body))
        assert reply.status_code == 200, reply.text
        return reply.json()

    def keyed(url, value):
        headers = {entry["key"]["header"]: entry["key"]["prefix"] + value}
        return dict(url=url, headers=headers, oauth=False, allow_tools=False, entry=entry["id"])

    mistyped, url = at(entry, peer["origin"] + "/mistyped"), at(entry, peer["origin"])
    save(0, **keyed(mistyped, "synthetic-wrong-key"))
    refused = owner.post(check, json={})
    assert refused.status_code >= 400 and "synthetic-wrong-key" not in refused.text, refused.text
    state = said(rust_server, owner, entry["id"])
    assert state["unfinished"] == service and state["connected"] is False
    assert state["saved"] == dict(id=service, revision=1, origin=peer["origin"])
    assert use(monkeypatch, owner)["servers"] == 0

    save(1, **keyed(url, "synthetic-mcp-secret"))
    assert said(rust_server, owner, entry["id"])["saved"] == dict(id=service, revision=2, origin=peer["origin"])
    assert owner.post(check, json={}).json() == {"tools": 3}
    # Switching the tools on keeps address, key and the entry it came from.
    finished = save(2, allow_tools=True)
    assert finished["allow_tools"] is True and finished["has_headers"] is True
    state = said(rust_server, owner, entry["id"])
    assert state["connected"] is True and state["unfinished"] is None and state["saved"] is None
    seen = use(monkeypatch, owner)
    assert seen["servers"] == 1 and not seen["called"].get("isError"), seen
    # A key typed anew in the ordinary form keeps the connection known to the directory.
    save(3, headers=keyed(url, "synthetic-mcp-secret")["headers"], allow_tools=True)
    assert said(rust_server, owner, entry["id"])["connected"] is True
    other, _ = account()
    assert said(rust_server, other, entry["id"])["connected"] is False
    assert owner.post("/api/services/mcp/" + str(uuid4()) + "/check", json={}).status_code == 404
    assert other.post(check, json={}).status_code == 404

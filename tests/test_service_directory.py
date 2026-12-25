"""The directory of known services (server/service_directory.json) and what the server says about each entry."""
import json
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

import service_keys
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_watch import peer as peer

pytestmark = [pytest.mark.usefixtures("isolated_database"), pytest.mark.parametrize("peer", ["modern"], indirect=True)]
DIRECTORY = json.loads((Path(__file__).parents[1] / "server" / "service_directory.json").read_text())


def origin(url):
    parts = urlsplit(url)
    return parts.scheme + "://" + parts.netloc


def test_every_entry_of_the_directory_is_complete(peer):
    guides, entries = DIRECTORY["guides"], DIRECTORY["entries"]
    assert entries and len({entry["id"] for entry in entries}) == len(entries)
    assert {entry.get("guide") for entry in entries} - {None} == set(guides)
    for entry in entries:
        assert set(entry) <= {"id", "title", "about", "app", "connect", "url", "scopes", "targets", "guide"}, entry
        assert entry["title"].strip() and entry["about"].strip(), entry
        assert entry["url"].startswith("https://") and urlsplit(entry["url"]).netloc, entry
        assert entry["scopes"] and all(scope and scope == scope.strip() for scope in entry["scopes"]), entry
        assert entry.get("app") in (None, "mail", "calendar", "contacts"), entry
        assert bool(entry.get("app")) == bool(entry.get("connect", "").strip()), entry
        for target in entry.get("targets", []):
            assert target == origin(target) and target.startswith("https://"), entry
    for guide in guides.values():
        assert guide["steps"] and all(step["text"].strip() for step in guide["steps"])
        for step in guide["steps"]:
            assert set(step) <= {"text", "link", "label", "copy"}
            assert bool(step.get("link")) == bool(step.get("label")) and step.get("link", "https://x").startswith("https://")
            assert step.get("copy") in (None, "redirect")
        # The service has to be told where to send the person back.
        assert any(step.get("copy") == "redirect" for step in guide["steps"])
        assert guide["targets"] and all(target == origin(target) for target in guide["targets"])


def test_the_directory_names_missing_targets_and_the_unfinished_connection(peer, rust_server):
    owner, user = account()
    read = lambda client=owner: rust_server.get("/api/services/directory", headers=auth(client))
    first = read().json()
    assert first["redirect"] == "http://testserver/api/services/mcp/oauth/callback" and first["may_allow"] is False
    entries = {entry["id"]: entry for entry in first["entries"]}
    assert list(entries) == [entry["id"] for entry in DIRECTORY["entries"]]
    mail = entries["google-mail"]
    google = DIRECTORY["guides"]["google"]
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
    assert found == {"google-mail": saved.json()["id"], "google-calendar": None, "google-contacts": None}
    # A connection to the same address with more rights, such as one set up by hand, is not taken over.
    for other_rights in (dict(allow_tools=True), dict(scopes=None), dict(scopes=[*mail["scopes"], "openid"])):
        store(**other_rights)
        assert read().json()["entries"][0]["unfinished"] is None, other_rights
        store(allow_tools=False, scopes=mail["scopes"])
    assert read().json()["entries"][0]["unfinished"] == saved.json()["id"]
    other, _ = account()
    assert [entry["unfinished"] for entry in read(other).json()["entries"]] == [None] * len(entries)
    # A signed-in connection is finished: it is chosen in the app, not set up again.
    store(oauth_data={"tokens": {"access_token": "synthetic-token"}})
    last = read()
    assert [entry["unfinished"] for entry in last.json()["entries"]] == [None] * len(entries)
    assert "synthetic-token" not in last.text

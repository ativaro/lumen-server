"""Who is writing right now (`rust/src/chat_typing.rs`): a signal goes to the views that have the chat open and is
stored nowhere. Everything here goes to one running server, because the views live in its process."""
import time

import pytest

from database import connection
from test_chat import CHATS, group, ok, person
from test_rust_api import rust_server as rust_server, auth


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def signal(server, who, chat):
    return server.post(f"{CHATS}/{chat}/typing", headers=auth(who.client), json={})


def watch(server, who, chat):
    return server.stream("GET", f"{CHATS}/{chat}/typing", headers=auth(who.client))


def frame(lines, within=40):
    """The next frame that says something (the keepalive comments say nothing, and a stream that stays quiet fails)."""
    end = time.monotonic() + within
    block = []
    for line in lines:
        assert time.monotonic() < end, "nothing came"
        if line:
            block.append(line)
        elif block and not all(row.startswith(":") for row in block):
            return "\n".join(block)
        else:
            block = []
    raise AssertionError("the stream ended")


def events():
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM events").fetchone()["n"]


def test_a_member_hears_who_writes_in_that_chat_and_only_there(rust_server, people):
    anna, ben, cleo = people
    garden = group(anna, ben)
    kitchen = group(cleo, ben, name="Küche")
    before = events()
    with watch(rust_server, ben, garden) as bens, watch(rust_server, anna, garden) as annas:
        assert bens.status_code == annas.status_code == 200, bens.read()
        assert bens.headers["content-type"].startswith("text/event-stream")
        assert bens.headers["cache-control"] == "no-store" and bens.headers["x-accel-buffering"] == "no"
        bens_lines, annas_lines = bens.iter_lines(), annas.iter_lines()
        # Cleo writes in the other chat, Ben is in it too: his view of the garden hears nothing of it.
        assert signal(rust_server, cleo, kitchen).status_code == 200
        assert signal(rust_server, anna, garden).status_code == 200
        assert signal(rust_server, ben, garden).status_code == 200
        assert frame(bens_lines) == f"data: {anna.id}"
        # Nobody is told that they write themselves: Anna's first news is Ben.
        assert frame(annas_lines) == f"data: {ben.id}"
        # Again, as the page does every few seconds while one writes.
        assert signal(rust_server, anna, garden).status_code == 200
        assert frame(bens_lines) == f"data: {anna.id}"
    assert events() == before, "a signal leaves no event, and nothing else is stored for it"
    # With nobody looking, a signal goes nowhere and leaves nothing.
    assert signal(rust_server, anna, garden).status_code == 200


def test_whoever_is_not_in_the_chat_can_neither_write_nor_watch(rust_server, people):
    anna, ben, cleo = people
    garden = group(anna, ben)
    for response in (signal(rust_server, cleo, garden), rust_server.get(f"{CHATS}/{garden}/typing", headers=auth(cleo.client))):
        assert response.status_code == 404, response.text
    assert rust_server.get(f"{CHATS}/{garden}/typing").status_code == 401
    assert rust_server.post(f"{CHATS}/{garden}/typing", json={}).status_code == 403  # no session, no token
    assert rust_server.post(f"{CHATS}/{garden}/typing", headers=auth(anna.client), json={"text": "mehr"}).status_code in (400, 422)


def test_someone_who_is_removed_hears_no_more(rust_server, people):
    anna, ben, _ = people
    garden = group(anna, ben)
    with watch(rust_server, ben, garden) as bens:
        assert bens.status_code == 200
        lines = bens.iter_lines()
        assert signal(rust_server, anna, garden).status_code == 200
        assert frame(lines) == f"data: {anna.id}"
        ok(anna.client.delete(f"{CHATS}/{garden}/members/{ben.id}"))
        assert signal(rust_server, ben, garden).status_code == 404
        began = time.monotonic()
        # The view asks again within seconds and says so; nothing is sent to him in between.
        assert frame(lines) == "event: revoked\ndata: {}"
        assert time.monotonic() - began < 15
        assert list(lines) == []

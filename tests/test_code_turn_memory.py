"""The memory of a Code turn with the real engine in the real project runtime: it stands in the engine's
instruction, not in a message, so the history of the project holds no copy of it."""
import json
from pathlib import Path

import pytest

from test_memory_in_every_run import GONE, change, delete, memory
from test_provider_wait import (ENGINE, TEXT, chat, coding, project_runtime, row, stand_in, work)  # noqa: F401
from test_rust_api import rust_server as rust_server  # noqa: F401

pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")
MARK = "ERINNERUNGSMARKE"


def held_in(request):
    """The roles of the messages of one model request that carry the entry."""
    return [message["role"] for message in request["messages"] if MARK in json.dumps(message)]


def test_the_memory_of_a_code_turn_is_no_part_of_its_history(coding):
    stand_in, client = coding.stand_in, coding.client
    entry = memory(client, "Neue Datei", f"Eine neue Datei lege ich immer an. {MARK} " + "Merke dir das gut. " * 60)
    first = coding.turn()
    work()
    assert row(first)["state"] == "completed", row(first)["error"]
    roles = held_in(stand_in.runs()[0])
    assert roles == ["system"], roles
    change(client, entry, title="Neue Datei", body=f"Eine neue Datei lege ich nie an. {MARK}-NEU")
    second = coding.turn()
    work()
    assert row(second)["state"] == "completed", row(second)["error"]
    request = stand_in.runs()[-1]
    roles = held_in(request)
    text = json.dumps(request["messages"])
    # Once, in the instruction of this turn: the engine keeps no copy of the earlier turn's words in the history.
    assert roles == ["system"] and f"{MARK}-NEU" in text and "Merke dir das gut." not in text, (roles, text[:2000])
    # Nor is the second turn's instruction kept: changed once more, only the newest words are sent.
    change(client, {**entry, "revision": entry["revision"] + 1}, title="Neue Datei",
           body=f"Eine neue Datei lege ich morgens an. {MARK}-DREI")
    again = coding.turn()
    work()
    assert row(again)["state"] == "completed", row(again)["error"]
    text = json.dumps(stand_in.runs()[-1]["messages"])
    assert f"{MARK}-DREI" in text and f"{MARK}-NEU" not in text, held_in(stand_in.runs()[-1])
    said = coding.said()
    delete(client, {**entry, "revision": entry["revision"] + 2})
    third = coding.turn("Und du?")
    work()
    assert (row(third)["state"], row(third)["error"]) == ("failed", GONE)
    # The conversation stays readable, with nothing of the refused turn but what was asked.
    assert coding.said()[:len(said)] == said and said[-1] == ("assistant", TEXT)

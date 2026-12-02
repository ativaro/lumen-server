"""Teilaufträge (Zielbild, Punkt 6): `lumen_subtask` legt einen gewöhnlichen Auftrag an, der Hauptlauf wartet darauf wie
auf ein Ja und bekommt nur den Antworttext zurück.

Der Teil hat kein eigenes Lauf-Wesen: eine Zeile in `tasks` (`delegated_by`), eigener Zusammenhang, dieselbe Grenzregel. Was ein
Teil nicht darf, steht als Eigenschaft im Vertrag (`parent_only`); die Leitplanken (Abfluss, Rechte, Beleg) gelten für Hauptlauf
und Teil als eine Familie."""
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

import native_worker
import tool_dispatch
from database import connection
from rust_tool_fixture import drive_tools as drive_tools, invoke, native_routines as native_routines, running
from test_auth import account
from test_rust_api import rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")

CONTRACT = json.loads((Path(__file__).resolve().parents[1] / "server/tool_contract.json").read_text())["tools"]
# Was nur der Lauf mit dem Auftrag der Person darf: Gedächtnis schreiben, die Person erreichen, selbst Arbeit anstoßen.
PARENT_ONLY = {"lumen_memory_forget", "lumen_memory_propose", "lumen_notification_remind", "lumen_notification_send",
               "lumen_notification_state", "lumen_project_task_remind", "lumen_wake"}


def names(task):
    return {tool["name"] for tool in tool_dispatch.catalogue(task)}


def part_of(user, main, **fields):
    """A stored running subtask of `main`: its own conversation, the generation its main waits in."""
    return native_worker.running_task(user, delegated_by=main["id"], delegated_generation=main["generation"],
                                      watched=main["watched"], tools_enabled=True, **fields)


def test_every_tool_says_whether_a_subtask_may_use_it():
    assert all(isinstance(spec["parent_only"], bool) for spec in CONTRACT.values())
    assert {name for name, spec in CONTRACT.items() if spec["parent_only"]} - {"lumen_subtask"} == PARENT_ONLY


def test_a_subtask_is_not_offered_and_refused_what_only_the_run_with_the_request_may_use():
    client, user = account()
    # The memory tools exist only where the person switched memory on.
    settings = client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences", json=dict(settings, enabled=True)).raise_for_status()
    main = running(client, user)
    part = part_of(user, main)
    assert PARENT_ONLY <= names(main)
    # Everything else is the same catalogue: the rights of the person, not the kind of run.
    assert names(main) - PARENT_ONLY == names(part)
    assert "lumen_notes_search" in names(part)
    for name in sorted(PARENT_ONLY):
        with pytest.raises(HTTPException) as refused:
            tool_dispatch.execute(part, name, {})
        assert refused.value.status_code == 403 and "Teilauftrag" in refused.value.detail, name
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM assistant_tool_calls WHERE task_id=%s AND state='completed'", (part["id"],)).fetchone()["n"] == 0

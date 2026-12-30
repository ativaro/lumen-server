"""An identical change must not go out again on automatic carry-over."""
import pytest

import tool_dispatch
from database import connection
from test_auth import account
from rust_tool_fixture import drive_tools as drive_tools
from test_inbox_tasks import inbox_target as inbox_target
from test_own_computer import computer as computer
from test_run_continuity import connected, folder, keep, modern, peer as peer
from test_rust_mcp_questions import Run
from test_rust_api import rust_server as rust_server
from test_rust_routine_news import end, every_hour, tick
from test_rust_routine_open import allow, arrive, propose, working
from test_rust_routine_scheduler import clock as clock
from test_rust_subtask import ORDER, part_of
from test_rust_wake import rerun
from test_taskexec_tools import receipts


def test_an_allowed_change_is_not_proposed_again(clock, inbox_target):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    first = working(tick(clock, row))
    offer = propose(first)
    allow(owner, offer)
    end(first, "failed")
    # The held step can also have left a turn to report her answer in the old conversation.
    assert clock() == 1
    arrive(user)
    second = working(tick(clock, row))
    reply = tool_dispatch.call(second, "lumen_inbox_task_create", {"title": "Zähler ablesen"}, 1)
    assert reply["isError"] and "already_written" in reply["content"][0]["text"], reply
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM inbox_tasks").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) AS n FROM acts WHERE state='proposed'").fetchone()["n"] == 0


@modern
@pytest.mark.parametrize("unclear,manual,part", [(True, False, False), (True, True, True), (False, False, True)])
def test_a_remote_write_is_not_sent_twice(peer, clock, monkeypatch, tmp_path, rust_server, unclear, manual, part):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    connect = connected(monkeypatch, peer, rust_server, owner)
    row = every_hour(owner, only_new=True)
    owner.put("/api/services/mcp/" + connect.service["id"] + "/routines",
              json=dict(revision=connect.service["revision"], ids=[str(row["id"])], allow_tools=True)).raise_for_status()
    change = {"value": 1}
    arrive(user)
    first = tick(clock, row)
    keep(folder(tmp_path, user, first["id"]))
    run = Run.__new__(Run)
    run.owner, run.peer, run.monkeypatch, run.identity = owner, peer, monkeypatch, str(first["id"])
    assert "Karte" in run.turn(arguments=change)["sent"].text
    card, = run.cards("")
    assert run.reply(card, True).status_code == 200
    sent = run.turn(run.stored()["generation"], arguments=change, fail=RuntimeError("Lost"))["sent"]
    assert peer.get("writes"), (sent.status_code, sent.text, run.stored()["state"], run.stored()["error"])
    assert peer["writes"] == [change] and run.stored()["state"] == "failed"
    receipt = receipts(first["id"])[-1]
    child = part_of(user, first) if part else first
    with connection() as db:
        db.execute("""UPDATE assistant_tool_calls SET task_id=%s,
                      result=jsonb_set(result,'{uncertain}',to_jsonb(%s::bool)) WHERE id=%s""",
                   (child["id"], unclear, receipt["id"]))
    if part:
        end(child)
    if manual:
        second = rerun(owner, first["id"]).json()["id"]
    else:
        arrive(user)
        second = tick(clock, row)["id"]
    run.identity = str(second)
    again = run.turn(arguments=change, then={"value": 2})
    assert peer["writes"] == [change]
    assert "Karte" not in again["sent"].text, again["sent"].text
    assert again["sent"].status_code == 409 and "Karte" in again["then"].text, again["then"].text


def test_her_explicit_retry_can_propose_a_known_change_again(clock, inbox_target):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    first = working(tick(clock, row))
    allow(owner, propose(first))
    end(first, "failed")
    again = rerun(owner, first["id"])
    assert again.status_code == 200, again.text
    second = working(again.json())
    assert second["engine_trace"]["arrived"] == first["engine_trace"]["arrived"]
    assert propose(second)["act"]


def test_a_command_and_a_part_of_an_earlier_try_hold_nothing_back(computer, clock):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    first = working(tick(clock, row))
    calls = [("lumen_computer_run", {"command": "ls /nowhere", "wait": 10}), ("lumen_subtask", ORDER)]
    for name, arguments in calls:
        tool_dispatch.invoke(first, name, arguments)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL WHERE delegated_by=%s", (first["id"],))
    end(first, "failed")
    arrive(user)
    second = working(tick(clock, row))
    for number, (name, arguments) in enumerate(calls, 1):
        reply = tool_dispatch.call(second, name, arguments, number)
        assert "already_written" not in reply["content"][0]["text"] and not reply["isError"], reply

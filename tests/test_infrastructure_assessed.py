"""„Vollständig beurteilt“ is a report any run can make: from then on the older findings of the system no longer hold,
"Zuletzt geprüft" comes from it, and the owner is told what the run found. No kind of run is involved."""
import pytest
from fastapi import HTTPException
from uuid import uuid4

import native_worker
from accounts import no_quiet
from database import connection
from test_auth import account
from test_automation_policy import ready
from test_infrastructure import a_system, call, judged, order, run, value
from test_taskexec import submit

pytestmark = pytest.mark.usefixtures("isolated_database")

STATES = ("stability", "performance", "security")


def states(system, aspects=STATES, grade="ok"):
    return [dict(kind="state", system_id=system, aspect=aspect, grade=grade, summary="Gelesen.") for aspect in aspects]


def finding(system, title, severity="notice"):
    return dict(kind="finding", area="compute", aspect="stability", severity=severity, title=title, text="",
                **({"system_id": system} if system else {}))


def assessed(system):
    return dict(kind="assessed", system_id=system)


def record(task, *items):
    return native_worker.tool(task, "lumen_infrastructure_record", {"items": list(items)})


def ended(task, state="completed"):
    with connection() as db:
        db.execute("UPDATE tasks SET state=%s,lease_until=NULL WHERE id=%s", (state, task["id"]))


def page(client):
    return client.get("/api/infrastructure").json()


def titles(client):
    return sorted(row["title"] for row in page(client)["findings"])


def marks():
    with connection() as db:
        return sorted(str(row["system_id"]) for row in db.execute("SELECT system_id FROM infrastructure_assessed"))


def test_a_system_counts_as_assessed_only_with_its_three_states_of_this_run():
    client, user = account()
    system, other = a_system(user, "eins"), a_system(user, "zwei")
    task = native_worker.running_task(user)
    with pytest.raises(HTTPException) as refused:
        record(task, *states(system, STATES[:2]), assessed(system))
    assert "drei Zustände" in refused.value.detail
    with connection() as db:  # a refused call records nothing
        assert db.execute("SELECT count(*) AS n FROM infrastructure_states").fetchone()["n"] == 0
    record(native_worker.running_task(user), *states(system))  # the states of another run do not count
    with pytest.raises(HTTPException):
        record(task, assessed(system))
    for wrong in (dict(kind="assessed"), {**assessed(system), "title": "x"}, {**assessed(system), "aspect": "security"},
                  {**assessed(system), "grade": "ok"}, assessed(str(uuid4()))):
        with pytest.raises(HTTPException):
            record(task, *states(system), wrong)
    assert marks() == []
    # Wherever it stands in the call, it is judged after the states; twice is once.
    answer = record(task, assessed(system), *states(system))
    assert answer["recorded"] == 4 and answer["ids"] == [None] * 4 and "hint" not in answer
    record(task, assessed(system))
    assert marks() == [system]
    # Three states without the report: a reminder, no report.
    assert "assessed" in record(task, *states(other))["hint"]
    assert "hint" not in record(task, finding(other, "x")) and marks() == [system]
    # Nothing could be read of a system: it is not to be reported, so nothing reminds of it.
    assert "hint" not in record(native_worker.running_task(user), *states(other, grade="unknown"))


def test_a_run_hides_its_findings_of_a_system_from_its_report_until_it_completes():
    client, user = account()
    a, b = a_system(user, "eins"), a_system(user, "zwei")
    earlier = native_worker.running_task(user)
    record(earlier, finding(a, "Alt A"), finding(b, "Alt B"))
    ended(earlier)
    now = native_worker.running_task(user)
    record(now, finding(a, "Neu A"))
    assert titles(client) == ["Alt A", "Alt B", "Neu A"]
    record(now, finding(b, "Neu B"), finding(None, "Neu netzweit"), *states(a), assessed(a))
    # What it says about a system it has not reported yet shows, also while it waits for a yes.
    assert titles(client) == ["Alt A", "Alt B", "Neu B"]
    ended(now, "waiting_approval")
    assert titles(client) == ["Alt A", "Alt B", "Neu B"]
    ended(now)
    assert titles(client) == ["Alt B", "Neu A", "Neu B", "Neu netzweit"]
    # Aborted after its report: nothing of it shows, nothing from before is gone.
    broken = native_worker.running_task(user)
    record(broken, finding(a, "Abgebrochen"), *states(a), assessed(a))
    ended(broken, "failed")
    assert titles(client) == ["Alt B", "Neu A", "Neu B", "Neu netzweit"]
    # Aborted before any report: its half answer does not stand next to what holds.
    for state in ("failed", "cancelled", "interrupted"):
        early = native_worker.running_task(user)
        # A fact it read in is no Befund and stays.
        record(early, finding(a, "Vor dem Abbruch"), finding(None, "Vor dem Abbruch netzweit"),
               dict(kind="fact", system_id=a, area="compute", severity="info", title=f"Gelesen {state}", text=""))
        ended(early, state)
    assert titles(client) == ["Alt B", "Gelesen cancelled", "Gelesen failed", "Gelesen interrupted", "Neu A", "Neu B", "Neu netzweit"]


def test_a_check_of_everything_supersedes_what_belongs_to_no_system_even_if_a_system_cannot_be_judged(monkeypatch):
    client, user = account()
    a, b = a_system(user, "eins"), a_system(user, "zwei")
    earlier = native_worker.running_task(user)
    record(earlier, finding(None, "Alt netzweit"), finding(b, "Alt B"))
    ended(earlier)
    plan = []

    def respond(task, context, check, progress):
        value(call(task["_native"], "lumen_infrastructure_record", {"items": judged(a) + [finding(None, plan[-1])]}, 100))
        check()
        return "Geprüft."

    monkeypatch.setattr(native_worker, "respond", respond)

    def checked(systems, title):
        plan.append(title)
        started = order(client, "system-pruefen", systems)
        assert started.status_code == 200, started.text
        step, task = run(started.json()["id"])
        assert task["state"] == "completed", task["error"]

    # Asked for one system of two: what belongs to no system stays.
    checked([a], "Nur eins")
    assert titles(client) == ["Alt B", "Alt netzweit", "Nur eins"]
    # Asked for all, one could not be judged: what belongs to no system is replaced, its own findings stay.
    checked([a, b], "Alle")
    assert titles(client) == ["Alle", "Alt B"] and marks().count("None") == 0, "the stock does not count as assessed"
    # A system entered later brings nothing back.
    a_system(user, "drei")
    assert titles(client) == ["Alle", "Alt B"]


def test_of_two_runs_the_one_that_started_later_supersedes():
    """What the earlier one records after the later one started stays until the next report."""
    client, user = account()
    system = a_system(user)
    first = native_worker.running_task(user)
    record(first, finding(system, "Früh vom ersten"))
    second = native_worker.running_task(user)
    record(second, finding(system, "Vom zweiten"), *states(system), assessed(system))
    ended(second)
    assert titles(client) == ["Vom zweiten"]
    record(first, finding(system, "Spät vom ersten"), *states(system), assessed(system))
    ended(first)
    assert titles(client) == ["Spät vom ersten", "Vom zweiten"]


def test_a_routine_that_assesses_sets_zuletzt_geprueft_supersedes_and_notifies(monkeypatch):
    client, user = account()
    no_quiet(client)
    a, b = a_system(user, "eins"), a_system(user, "zwei")
    earlier = native_worker.running_task(user)
    record(earlier, finding(a, "Alt A"), finding(b, "Alt B"), finding(None, "Alt netzweit"))
    ended(earlier)
    plan = []

    def respond(task, context, check, progress):
        for number, items in enumerate(plan):
            result = call(task["_native"], "lumen_infrastructure_record", {"items": items}, 40 + number)
            assert not result.get("isError"), result
        check()
        return "Geprüft."

    monkeypatch.setattr(native_worker, "respond", respond)

    def routine():
        made = ready(client, "Nachtprüfung " + str(uuid4()), prompt="Prüfe den Zustand.")
        assert native_worker.routine_tick() == 1
        with connection() as db:
            identity = str(db.execute("SELECT id FROM tasks WHERE routine_id=%s", (made["id"],)).fetchone()["id"])
        step, task = run(identity)
        assert task["state"] == "completed", task["error"]
        return identity

    # States and findings without the report: everything stays, nothing was checked.
    plan[:] = [[*states(a), finding(a, "Ohne Meldung", "important")]]
    routine()
    assert titles(client) == ["Alt A", "Alt B", "Alt netzweit", "Ohne Meldung"]
    assert page(client)["checked"] is None and page(client)["last_run"] is None and "last_check" not in page(client)
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE source_key LIKE 'infrastructure-findings:%%'").fetchone()["n"] == 0
    plan[:] = [[*states(a), finding(a, "Kritisch", "important"), assessed(a)]]
    identity = routine()
    assert titles(client) == ["Alt B", "Alt netzweit", "Kritisch"]
    shown = page(client)
    assert shown["checked"] and shown["last_run"] is None
    with connection() as db:
        notice = db.execute("SELECT source_key,body,task_id FROM notifications WHERE source_key LIKE 'infrastructure-findings:%%'").fetchall()
        assert [(row["source_key"], str(row["task_id"])) for row in notice] == [("infrastructure-findings:" + a, identity)]
        assert "1 Befund „Wichtig“" in notice[0]["body"]
    # Not all systems: what belongs to no system stays. All of them: it goes too.
    plan[:] = [[*states(a), assessed(a)], [*states(b), assessed(b)]]
    identity = submit(client, "Prüfe alle Systeme.", tools=True)
    step, task = run(identity)
    assert task["state"] == "completed", task["error"]
    assert titles(client) == [] and marks().count("None") == 1
    with connection() as db:  # the completed run cleans up what it superseded
        assert db.execute("SELECT count(*) AS n FROM infrastructure_findings").fetchone()["n"] == 0
        assert db.execute("SELECT resolved FROM notifications WHERE source_key=%s", ("infrastructure-findings:" + a,)).fetchone()["resolved"] is True


def test_last_run_is_the_newest_run_the_person_started_in_the_app():
    client, user = account()
    system = a_system(user)
    started = order(client, "system-pruefen", [system])
    assert started.status_code == 200, started.text
    identity = started.json()["id"]
    assert page(client)["last_run"]["task_id"] == identity and page(client)["checked"] is None
    # An automatic run of the app is not one of hers.
    automatic = native_worker.running_task(user, idempotency_key="infrastructure-schedule:" + str(uuid4()))
    with connection() as db:
        db.execute("INSERT INTO infrastructure_tasks(task_id,user_id) VALUES(%s,%s)", (automatic["id"], user["id"]))
    assert page(client)["last_run"]["task_id"] == identity


def test_a_check_of_more_than_200_systems_is_one_run(monkeypatch):
    """The stock has no size at which „Jetzt prüfen“ stops: only the length of the request's text bounds it."""
    client, user = account()
    systems = [a_system(user, f"s{number:03}") for number in range(201)]

    def respond(task, context, check, progress):
        for start in range(0, len(systems), 15):  # four entries per system, sixty per call
            items = [item for system in systems[start:start + 15] for item in judged(system)]
            value(call(task["_native"], "lumen_infrastructure_record", {"items": items}, 100 + start))
        check()
        return "Geprüft."

    monkeypatch.setattr(native_worker, "respond", respond)
    started = order(client, "system-pruefen", systems)
    assert started.status_code == 200, started.text
    step, task = run(started.json()["id"])
    assert task["state"] == "completed", task["error"]
    # A report per system and, the whole stock covered, the one for the findings of no system.
    assert len(marks()) == 202 and marks().count("None") == 1 and page(client)["checked"]
    long_names = [a_system(user, f"{number:03}" + "n" * 77) for number in range(260)]
    # Their names alone are longer than 20,000 characters: one order, like every other one of that length.
    assert order(client, "system-pruefen", long_names).status_code == 200

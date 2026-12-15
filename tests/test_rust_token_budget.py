"""Das KI-Budget zählt die verbrauchte Textmenge (Token) der automatischen Läufe der letzten 24 Stunden, nicht ihre Starts.

Eine Regel an einer Stelle (`automation_policy::budget`): Ein unfertiger Lauf hält zurück, was ein Lauf höchstens verbrauchen darf
(`RUN`), ein fertiger zählt, was er verbrauchte, mindestens `LEAST`. Routine, Mail-Auslöser, Chat-Wache, Teilauftrag, Wecken,
Infrastruktur und Code-Schritt fragen dieselbe Stelle; ihre Fälle stehen bei ihren Tests, hier die Zählung selbst."""
from datetime import datetime, timedelta

import pytest

from accounts import no_quiet
from automation_policy_oracle import DEFAULT_LIMIT, LEAST, MAX_LIMIT, RUN, budget_status, seed_run, spend
from database import connection
from native_worker import routine_tick as tick
from rust_tool_fixture import drive_tools as drive_tools, native_routines as native_routines
from test_auth import account
from test_automation_policy import first_run, ready
from test_rust_api import rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")
PATH = "/api/automation-budget"
MILLION = 1_000_000


def status(client):
    return client.get(PATH).json()


def put(client, limit, revision):
    return client.put(PATH, json=dict(limit=limit, revision=revision))


def next_run(routine):
    with connection() as db:
        return db.execute("SELECT next_run FROM routines WHERE id=%s", (routine["id"],)).fetchone()["next_run"]


def test_the_default_is_what_the_old_count_allowed_at_most_and_the_person_sees_what_is_used(rust_server):
    client, user = account()
    # 96 runs a day of at most one run's size each: the same ceiling of text as before, counted in the unit it is spent in.
    assert RUN == 5 * MILLION and DEFAULT_LIMIT == 96 * RUN == 480 * MILLION and MAX_LIMIT == 512 * RUN
    assert status(client) == dict(limit=DEFAULT_LIMIT, used=0, remaining=DEFAULT_LIMIT, resumes_at=None, max_limit=MAX_LIMIT, revision=0)
    template = first_run(client)
    with connection() as db:
        spend(db, template, 3 * MILLION)
        seed_run(db, template, 2 * MILLION)
        seed_run(db, template, 1 * MILLION)
    counted = status(client)
    assert (counted["used"], counted["remaining"], counted["resumes_at"]) == (6 * MILLION, DEFAULT_LIMIT - 6 * MILLION, None)
    with connection() as db:
        assert budget_status(db, user["id"]) == counted


def test_the_tokens_of_several_runs_add_up_and_a_run_that_is_begun_holds_what_a_run_may_still_use(rust_server):
    client, user = account()
    no_quiet(client)
    put(client, 10 * MILLION, 0).raise_for_status()
    template = first_run(client)
    with connection() as db:
        spend(db, template, 3 * MILLION)
        seed_run(db, template, 3 * MILLION)
        seed_run(db, template, 3 * MILLION)
    assert (status(client)["used"], status(client)["remaining"]) == (9 * MILLION, 1 * MILLION)
    # Under the budget a due routine starts, ...
    under = ready(client, "Unter dem Budget")
    assert tick() == 1
    # ... and the run it began holds what a run may still use, so that nothing more starts beside it before it has used anything.
    assert (status(client)["used"], status(client)["remaining"]) == (9 * MILLION + LEAST, 0)
    over = ready(client, "Über dem Budget")
    assert tick() == 0
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s", (over["id"],)).fetchone()["n"] == 0
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s", (under["id"],)).fetchone()["n"] == 1


def test_at_the_limit_nothing_starts_one_token_below_it_something_does(rust_server):
    client, user = account()
    no_quiet(client)
    put(client, 6 * MILLION, 0).raise_for_status()
    template = first_run(client)
    with connection() as db:
        spend(db, template, 6 * MILLION)
    assert status(client)["remaining"] == 0 and status(client)["resumes_at"]
    waiting = ready(client, "An der Grenze")
    assert tick() == 0
    # Held until the budget returns: the start moves to the moment the run that fills it leaves the 24 hours.
    assert next_run(waiting) > datetime.now(next_run(waiting).tzinfo) + timedelta(hours=22)
    with connection() as db:
        spend(db, template, 6 * MILLION - 1)
        db.execute("UPDATE routines SET next_run=now() WHERE id=%s", (waiting["id"],))
    assert (status(client)["remaining"], status(client)["resumes_at"]) == (1, None)
    assert tick() == 1


def test_more_budget_lets_what_waited_for_it_start_at_once(rust_server):
    client, user = account()
    no_quiet(client)
    put(client, 10 * MILLION, 0).raise_for_status()
    template = first_run(client)
    with connection() as db:
        spend(db, template, 10 * MILLION)
    waiting = ready(client, "Wartet")
    assert tick() == 0 and next_run(waiting) > datetime.now(next_run(waiting).tzinfo) + timedelta(hours=20)
    put(client, 20 * MILLION, 1).raise_for_status()
    assert next_run(waiting) <= datetime.now(next_run(waiting).tzinfo)
    assert tick() == 1


def test_the_budget_returns_when_enough_old_runs_have_left_the_last_24_hours(rust_server):
    client, user = account()
    put(client, 10 * MILLION, 0).raise_for_status()
    # Newest first: 7, 4 and 1 million. The two newest fill the budget (11 >= 10); once the second leaves, 7 million are left.
    template = first_run(client)
    with connection() as db:
        seed_run(db, template, 7 * MILLION, hours=1)
        second = seed_run(db, template, 4 * MILLION, hours=5)
        spend(db, template, 1 * MILLION)
        db.execute("UPDATE tasks SET created=now()-interval '9 hours' WHERE id=%s", (template,))
        created = db.execute("SELECT created FROM tasks WHERE id=%s", (second,)).fetchone()["created"]
    now = status(client)
    assert (now["used"], now["remaining"]) == (12 * MILLION, 0)
    assert abs(datetime.fromisoformat(now["resumes_at"]) - (created + timedelta(days=1))) < timedelta(seconds=2)
    with connection() as db:
        db.execute("UPDATE tasks SET created=now()-interval '25 hours' WHERE id=%s", (second,))
    assert (status(client)["used"], status(client)["remaining"], status(client)["resumes_at"]) == (8 * MILLION, 2 * MILLION, None)


def test_a_run_costs_at_least_one_step_and_an_unfinished_one_holds_what_a_run_may_still_use(rust_server):
    client, user = account()
    template = first_run(client)
    # A run that reported no counters (or ended at once) is not free: it counts the least a run costs.
    assert (status(client)["used"], status(client)["remaining"]) == (LEAST, DEFAULT_LIMIT - LEAST)
    with connection() as db:
        waiting = seed_run(db, template, None, state="queued", hours=0)
    assert (status(client)["used"], status(client)["remaining"]) == (2 * LEAST, DEFAULT_LIMIT - LEAST - RUN)
    with connection() as db:
        spend(db, waiting, 2 * MILLION)
    assert (status(client)["used"], status(client)["remaining"]) == (LEAST + 2 * MILLION, DEFAULT_LIMIT - LEAST - RUN)
    with connection() as db:
        spend(db, waiting, 7 * MILLION)
    assert (status(client)["used"], status(client)["remaining"]) == (LEAST + 7 * MILLION, DEFAULT_LIMIT - LEAST - 7 * MILLION)
    with connection() as db:
        spend(db, waiting, 2 * MILLION, state="completed")
    assert (status(client)["used"], status(client)["remaining"]) == (LEAST + 2 * MILLION, DEFAULT_LIMIT - LEAST - 2 * MILLION)


def test_the_learning_pass_of_a_run_counts_and_manual_runs_and_old_ones_do_not(rust_server):
    client, user = account()
    template = first_run(client)
    with connection() as db:
        spend(db, template, 1 * MILLION)
        seed_run(db, template, 1 * MILLION, learned=500_000)
        seed_run(db, template, 40 * MILLION, manual=True)
        seed_run(db, template, 40 * MILLION, hours=30)
    assert status(client)["used"] == 2 * MILLION + 500_000


def test_the_person_sets_the_budget_in_tokens_within_the_limit_of_the_server_and_edits_do_not_overwrite_each_other(rust_server):
    client, user = account()
    other, _ = account()
    assert put(client, 20 * MILLION, 0).status_code == 200
    assert (status(client)["limit"], status(client)["revision"]) == (20 * MILLION, 1)
    assert (status(other)["limit"], status(other)["revision"]) == (DEFAULT_LIMIT, 0)
    assert put(client, 30 * MILLION, 0).status_code == 409
    assert put(client, MAX_LIMIT + 1, 1).status_code == 422
    for body in (dict(limit=0, revision=1), dict(limit=True, revision=1), dict(limit=1.5, revision=1), dict(limit=MILLION, revision=1, extra=1),
                 dict(daily_limit=10, revision=1)):
        assert client.put(PATH, json=body).status_code == 422, body
    assert put(client, MAX_LIMIT, 1).status_code == 200 and status(client)["limit"] == MAX_LIMIT

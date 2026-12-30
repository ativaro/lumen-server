"""Processed events go after 14 days, in portions (`rust/src/worker/clock.rs`, `forget_events`): what no routine has
before it any more, of the kinds that only say that something happened. What a routine has not seen yet stays, so does
every kind that is read later, and nothing outside the table `events` is ever touched."""
import native_worker
from database import connection
from test_chat import group
from test_chat_lumen import person
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_chat_watch import watching, write
from test_rust_routine_scheduler import clock as clock, ready

# Read later: the history of a file and of a run, the device sync, the trail of a project.
READ_LATER = ("file.created", "folder.created", "task.changed", "document.changed", "project.capture")


def add(who, kind, number=1, days=15):
    with connection() as db:
        rows = db.execute(
            "INSERT INTO events(data_owner,kind,payload,created) SELECT ROW(%s::uuid,NULL)::lumen_data_owner,%s,"
            "jsonb_build_object('id',gen_random_uuid()),now()-make_interval(days=>%s) FROM generate_series(1,%s) RETURNING id",
            (who.id, kind, days, number)).fetchall()
    return sorted(r["id"] for r in rows)


def there(ids):
    with connection() as db:
        return sorted(r["id"] for r in db.execute("SELECT id FROM events WHERE id=ANY(%s)", (list(ids),)).fetchall())


def of(kind):
    with connection() as db:
        return [r["id"] for r in db.execute("SELECT id FROM events WHERE kind=%s ORDER BY id", (kind,)).fetchall()]


def everything_else():
    """How many rows each other table of the app holds."""
    with connection() as db:
        names = [r["tablename"] for r in db.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename NOT IN ('events','commit_hints','service_health') "
            "AND tablename NOT LIKE 'procrastinate%' ORDER BY 1").fetchall()]
        return {name: db.execute(f'SELECT count(*) AS n FROM "{name}"').fetchone()["n"] for name in names}


def forget():
    """One whole sweep, portion by portion: how many went with each. Nothing but events may change."""
    native_worker.step("events:9000000000000000")  # what a first worker step sets up is there before the count
    before = everything_else()
    after, went = 0, []
    while True:
        done = native_worker.step(f"events:{after}")
        went.append(done["deleted"])
        after = done["next"]
        if not after:
            break
    assert everything_else() == before
    return went


def test_only_processed_events_older_than_14_days_go(clock):
    anna, ben = person("Anna"), person("Ben")
    chat = group(anna, ben)
    watching(anna, chat)
    ready(anna.client, prompt="Sieh nach.", trigger="mail.received")
    # „Nur wenn es Neues gibt“ waits for the calendar too, however long its Takt is.
    ready(anna.client, prompt="Sieh nach.", trigger="interval", interval_minutes=60, only_new=True)
    write(ben, chat, "Eins")
    write(ben, chat, "Zwei")
    unseen = [*of("chat.message"), *add(anna, "mail.received", 3), *add(anna, "calendar.changed")]
    later = [i for kind in READ_LATER for i in add(anna, kind)]
    with connection() as db:
        db.execute("UPDATE events SET created=now()-interval '15 days'")
    nobody_waits = [*of("chat.changed"), *add(ben, "mail.received", 2), *add(anna, "notification.changed")]
    young = [*add(anna, "chat.changed", days=13), *add(ben, "chat.changed", days=13)]
    assert len(unseen) == 6 and len(nobody_waits) > 3
    forget()
    assert there(nobody_waits) == []
    assert there(unseen) == sorted(unseen), "what a routine has not seen is never deleted"
    assert there(later) == sorted(later) and there(young) == sorted(young)
    # The three routines run: what a run has not finished may still go to the next one and stays.
    assert clock() == 3
    forget()
    assert there(unseen) == sorted(unseen)
    # They are done: now it goes, and what is read later still stays.
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE routine_id IS NOT NULL")
    forget()
    assert there(unseen) == []
    assert there(later) == sorted(later) and there(young) == sorted(young)


def test_a_large_stock_goes_in_small_portions_and_the_newest_of_an_account_stays(clock):
    anna = person("Anna")
    old = add(anna, "chat.changed", 4500)
    went = forget()
    assert len(went) >= 3 and max(went) <= 2000 and sum(went) >= 4499
    # An account that was quiet for longer keeps its newest event: no device's place is then ahead of the server.
    assert there(old) == old[-1:]


def test_what_a_failed_run_left_open_stays_until_it_is_done(clock):
    from test_rust_routine_news import end, tick
    anna = person("Anna")
    row = ready(anna.client, trigger="mail.received", prompt="Sieh nach.")
    ids = add(anna, "mail.received", 3)
    end(tick(clock, row), "failed")
    add(anna, "file.created")
    forget()
    assert there(ids) == ids
    add(anna, "mail.received")  # the next occasion of a start on mail is new mail
    run = tick(clock, row)
    assert run["rerun_of"] and '"weitere"' not in run["prompt"] and run["prompt"].count('"art":"mail.received"') == 4
    end(run)
    forget()
    assert there(ids) == []


def test_nothing_is_called_open_once_the_sweep_has_taken_it(clock):
    from test_rust_routine_news import end, tick
    anna = person("Anna")
    row = ready(anna.client, trigger="mail.received", prompt="Sieh nach.")
    for _ in range(3):
        add(anna, "mail.received")
        last = tick(clock, row)
        end(last, "failed")
    add(anna, "mail.received")
    end(tick(clock, row))  # the fourth start leaves the three tries behind
    add(anna, "file.created")  # the newest event of an account always stays

    def lines():
        runs = anna.client.get(f"/api/routines/{row['id']}/history").json()
        return next(run["arrivals"] for run in runs if run["id"] == str(last["id"]))

    assert lines()[-1] == "Die neuen Sachen bleiben offen."
    forget()
    assert lines() == []

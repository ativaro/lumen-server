"""Migration 433: what made a finding hold was the kind of the run, now it is the report "completely assessed". The runs
that were checks get their reports from their rows, and the migration stops if anything would hold differently than before."""
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

import database
from accounts import create_user
from database import connection

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
SQL = next(MIGRATIONS.glob("433_*.sql")).read_text()

# What holds, as the server asked before and after (infrastructure.rs `holding!`), over findings and advisory entries.
ENTRIES = "(SELECT id,user_id,system_id,task_id,created FROM infrastructure_findings UNION ALL SELECT id,user_id,system_id,task_id,created FROM infrastructure_advisory_systems) f"
BEFORE = f"""SELECT f.id FROM {ENTRIES} WHERE f.created>=coalesce((SELECT max(t.created) FROM infrastructure_tasks i JOIN tasks t ON t.id=i.task_id
 WHERE i.user_id=f.user_id AND i.kind='check' AND t.state='completed' AND (i.system_id IS NULL AND cardinality(i.systems)=0 OR i.system_id=f.system_id OR f.system_id=ANY(i.systems))),'-infinity')
 AND NOT EXISTS(SELECT 1 FROM infrastructure_tasks i JOIN tasks t ON t.id=i.task_id WHERE i.task_id=f.task_id AND i.kind='check' AND t.state<>'completed') ORDER BY f.id"""
AFTER = f"""SELECT f.id FROM {ENTRIES} WHERE f.created>=coalesce((SELECT max(t.created) FROM infrastructure_assessed a JOIN tasks t ON t.id=a.task_id
 WHERE a.user_id=f.user_id AND t.state='completed' AND (a.system_id IS NULL OR a.system_id=f.system_id)),'-infinity')
 AND NOT EXISTS(SELECT 1 FROM infrastructure_assessed a JOIN tasks t ON t.id=a.task_id WHERE a.task_id=f.task_id AND t.state<>'completed') ORDER BY f.id"""


@pytest.fixture
def before_433(monkeypatch, request):
    """The schema as it stood before migration 433, from the migrations themselves."""

    def schema():
        with connection() as db:
            db.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name >= "433":
                    break
                db.execute(path.read_text())
                db.execute("INSERT INTO schema_migrations VALUES(%s)", (path.name,))

    with monkeypatch.context() as setup:
        setup.setattr(database, "migrate", schema)
        request.getfixturevalue("isolated_database")


def account_row(db):
    return create_user(f"a-{uuid4().hex}@test.invalid", "A", "a sufficiently long test phrase", db=db)


def a_task(db, user, state, hours_ago):
    identity = uuid4()
    db.execute("INSERT INTO tasks(id,actor_id,data_owner,title,prompt,idempotency_key,request_hash,conversation_id,state,created) "
               "VALUES(%s,%s,%s,'Lauf','Lauf',%s,'synthetic',%s,%s,now()-make_interval(hours=>%s))",
               (identity, user["id"], user["data_owner"], str(uuid4()), identity, state, hours_ago))
    return identity


def a_system(db, user, name):
    identity = uuid4()
    db.execute("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind,collection) VALUES(%s,%s,%s,%s,'server','Infrastruktur')",
               (identity, user["id"], Jsonb({"hostname": "system.test.invalid"}), name))
    return identity


def a_run(db, user, kind, state="completed", hours_ago=2, system=None, systems=()):
    task = a_task(db, user, state, hours_ago)
    db.execute("INSERT INTO infrastructure_tasks(task_id,user_id,kind,system_id,systems) VALUES(%s,%s,%s,%s,%s)",
               (task, user["id"], kind, system, list(systems)))
    return task


def a_finding(db, user, task, system, hours_ago):
    db.execute("INSERT INTO infrastructure_findings(id,user_id,system_id,task_id,kind,area,severity,title,body,created) "
               "VALUES(%s,%s,%s,%s,'finding','compute','notice','Befund','',now()-make_interval(hours=>%s))",
               (uuid4(), user["id"], system, task, hours_ago))


def an_advisory_entry(db, user, task, system, hours_ago):
    advisory = uuid4()
    db.execute("INSERT INTO infrastructure_advisories(id,user_id,url,source,read,title,body,severity,affects) "
               "VALUES(%s,%s,%s,'Hersteller',now(),'Meldung','','notice','1.0')", (advisory, user["id"], f"https://example.invalid/{advisory}"))
    db.execute("INSERT INTO infrastructure_advisory_systems(id,advisory_id,system_id,user_id,task_id,version,created) "
               "VALUES(%s,%s,%s,%s,%s,'1.0',now()-make_interval(hours=>%s))", (uuid4(), advisory, system, user["id"], task, hours_ago))


def stock(db):
    """One account with every shape a run of the old app could have; returns the runs by what they are."""
    user = account_row(db)
    one, two, three = (a_system(db, user, name) for name in ("eins", "zwei", "drei"))
    gone = uuid4()
    runs = dict(single=a_run(db, user, "check", hours_ago=20, system=one),
                group=a_run(db, user, "check", hours_ago=10, systems=[one, two]),
                everything=a_run(db, user, "check", hours_ago=30),
                failed=a_run(db, user, "check", state="failed", hours_ago=5, system=one),
                running=a_run(db, user, "check", state="running", hours_ago=4, system=two),
                removed=a_run(db, user, "check", hours_ago=3, system=gone),
                question=a_run(db, user, "ask", hours_ago=1, system=three))
    for task in runs.values():
        for system in (one, two, three, None):
            for hours_ago in (40, 25, 15, 8, 2):
                a_finding(db, user, task, system, hours_ago)
        an_advisory_entry(db, user, task, one, 15)
        an_advisory_entry(db, user, task, three, 2)
    expected = dict(single={one}, group={one, two}, everything={None}, failed={one}, running={two}, removed={gone}, question=set())
    return user, runs, expected


def ids(db, query):
    return [row["id"] for row in db.execute(query).fetchall()]


def rows(db):
    return db.execute("SELECT * FROM infrastructure_tasks ORDER BY task_id").fetchall()


def untouched(db):
    """What the migration may not rewrite: the runs' other columns, and every finding and Herstellermeldung entry."""
    return ([{name: value for name, value in row.items() if name != "kind"} for row in rows(db)],
            db.execute("SELECT * FROM infrastructure_findings ORDER BY id").fetchall(),
            db.execute("SELECT * FROM infrastructure_advisory_systems ORDER BY id").fetchall())


def test_the_reports_come_from_the_checks_and_nothing_holds_differently(before_433):
    with connection() as db:
        accounts = [stock(db), stock(db)]
        held, kept = ids(db, BEFORE), untouched(db)
    with connection() as db:
        db.execute(SQL)
    with connection() as db:
        marked = {}
        for row in db.execute("SELECT task_id,system_id,user_id FROM infrastructure_assessed").fetchall():
            marked.setdefault((row["user_id"], row["task_id"]), set()).add(row["system_id"])
        for user, runs, expected in accounts:
            assert {name: marked.pop((user["id"], task), set()) for name, task in runs.items()} == expected
        assert not marked
        assert held and ids(db, AFTER) == held
        assert untouched(db) == kept and "kind" not in rows(db)[0]
        # A run names as many systems as the stock holds: the column's bound of 200 is gone.
        owner = accounts[0][0]
        db.execute("INSERT INTO infrastructure_tasks(task_id,user_id,systems) VALUES(%s,%s,%s)",
                   (a_task(db, owner, "completed", 1), owner["id"], [uuid4() for _ in range(201)]))
        # Own rows only, and the application may not change them.
        assert db.execute("SELECT relrowsecurity FROM pg_class WHERE relname='infrastructure_assessed'").fetchone()["relrowsecurity"] is True
        assert {row["privilege_type"] for row in db.execute(
            "SELECT privilege_type FROM information_schema.role_table_grants WHERE table_name='infrastructure_assessed' AND grantee='lumen_app'")} == {"SELECT", "INSERT"}


def test_an_empty_database_runs_through(before_433):
    with connection() as db:
        db.execute(SQL)
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM infrastructure_assessed").fetchone()["n"] == 0


def test_many_rows_run_through_quickly(before_433):
    with connection() as db:
        user = account_row(db)
        systems = [a_system(db, user, f"s{n}") for n in range(20)]
        for number in range(400):
            task = a_run(db, user, "check" if number % 3 else "ask", hours_ago=number % 90 + 1, system=systems[number % 20])
            for system in systems[:5]:
                a_finding(db, user, task, system, number % 90)
    with connection() as db:
        db.execute("SET statement_timeout='60s'")
        db.execute(SQL)
        assert db.execute("SELECT count(*) AS n FROM infrastructure_assessed").fetchone()["n"] == 266


@pytest.mark.parametrize("wrong", [
    ("SELECT i.system_id AS id WHERE i.system_id IS NOT NULL", "SELECT i.system_id AS id WHERE false"),
    ("WHERE i.kind='check';", "WHERE i.kind='check' AND i.task_id IS NULL;"),
])
def test_a_difference_stops_the_migration_which_changes_nothing(before_433, wrong):
    """A report missing in what was filled in: something would hold differently, so nothing is changed."""
    falsified = SQL.replace(*wrong)
    assert falsified != SQL
    with connection() as db:
        stock(db)
        kept, held = rows(db), ids(db, BEFORE)
    with connection() as db:
        with pytest.raises(psycopg.errors.RaiseException) as stopped:
            db.execute(falsified)
    assert "Nichts wurde geändert" in str(stopped.value)
    with connection() as db:
        assert db.execute("SELECT to_regclass('infrastructure_assessed') AS t").fetchone()["t"] is None
        assert rows(db) == kept and ids(db, BEFORE) == held

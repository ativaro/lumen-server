"""Lumen handelt (`rust/src/acts.rs`): levels per area, stored per person and set only by the
person; a stored step waits as a decision and leaves its receipt; a yes takes exactly the stored
step; „Zurücknehmen“ restores the old state while nothing changed it since. What a run nobody
watches may do with them: test_tool_rights.py."""
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4, uuid5

import pytest
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import connection
from accounts import no_quiet
from test_auth import account
from test_inbox import setup
from test_projects import collection
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_tool_rights import autonomous, levels, make, notes, routine_task, step_of
from test_vault_remote_unlock import mobile

AREAS = ["mail", "calendar", "tasks", "notes", "files", "household"]


def call(title, body="x"):
    """The step of a held `lumen_notes_create`, as `acts::tool_step` stores it."""
    return dict(kind="tool", tool="lumen_notes_create", arguments=dict(title=title, body=body), back="note")


def stored_step(user, kind, area, step, title="Schritt", state="proposed", asked=True):
    """A step as Lumen's own run leaves it: its row is the receipt."""
    identity = uuid4()
    with connection() as db:
        db.execute("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                   (identity, user["id"], kind, area, title, Jsonb(["Mail von 11:31"]), Jsonb(step), asked, state))
    return identity


def notice(user, identity):
    with connection() as db:
        return db.execute("SELECT kind,title,body,origin,read,resolved FROM notifications WHERE user_id=%s AND source_key=%s",
                          (user["id"], f"act:{identity}")).fetchone()


def test_levels_start_at_confirm_and_only_the_person_sets_them():
    client, user = account()
    levels = client.get("/api/acts/levels").json()
    assert {row["area"]: row["level"] for row in levels["levels"]} == dict.fromkeys(AREAS, "confirm")
    assert {row["area"]: row["highest"] for row in levels["levels"]}["calendar"] == "confirm"
    assert levels["revision"] == 0 and levels["autonomous"] is False and levels["house_service"] is None
    saved = client.put("/api/acts/levels", json=dict(revision=0, levels=dict(notes="unasked", mail="read")))
    assert saved.status_code == 200, saved.text
    assert {row["area"]: row["level"] for row in saved.json()["levels"]} == dict.fromkeys(AREAS, "confirm") | dict(notes="unasked", mail="read")
    assert saved.json()["revision"] == 1
    # A stale revision, the calendar without asking, an unknown area or level change nothing.
    for body in (dict(revision=0, levels=dict(tasks="read")), dict(revision=1, levels=dict(calendar="unasked")),
                 dict(revision=1, levels=dict(payments="unasked")), dict(revision=1, levels=dict(tasks="always")),
                 dict(revision=1, levels=dict(household="unasked")),  # nothing in the house can be taken back: at most „mit Erlaubnis ändern“
                 dict(revision=1, levels=dict(tasks="read"), extra=True)):
        assert client.put("/api/acts/levels", json=body).status_code in (409, 422), body
    assert client.put("/api/acts/levels", json=dict(revision=1, house_service=str(uuid4()))).status_code == 404
    other, _ = account()
    assert {row["level"] for row in other.get("/api/acts/levels").json()["levels"]} == {"confirm"}
    with connection() as db:
        assert db.execute("SELECT notes,mail,revision FROM action_levels WHERE user_id=%s", (user["id"],)).fetchone() == dict(notes="unasked", mail="read", revision=1)
    # The one switch of acting on its own is the person's too; leaving it out keeps it.
    on = client.put("/api/acts/levels", json=dict(revision=1, autonomous=True))
    assert on.status_code == 200 and on.json()["autonomous"] is True and on.json()["revision"] == 2, on.text
    assert client.put("/api/acts/levels", json=dict(revision=2, autonomous="yes")).status_code == 422
    kept = client.put("/api/acts/levels", json=dict(revision=2, levels=dict(notes="read")))
    assert kept.json()["autonomous"] is True and kept.json()["revision"] == 3
    assert client.put("/api/acts/levels", json=dict(revision=3, autonomous=False)).json()["autonomous"] is False


def test_the_steps_come_in_pages_with_no_ceiling_and_an_old_step_that_waits_is_always_there():
    client, user = account()
    waiting = stored_step(user, "tool", "notes", call("Alt"), "Alt")
    with connection() as db:
        db.execute("UPDATE acts SET created=now()-interval '3 days' WHERE id=%s", (waiting,))
    made = [stored_step(user, "tool", "notes", call(f"N{index}"), f"Notiz {index}", state="declined") for index in range(75)]
    with connection() as db:
        for index, identity in enumerate(made):
            db.execute("UPDATE acts SET created=now()-interval '1 day'+%s*interval '1 minute' WHERE id=%s", (index, identity))

    def listed(query=""):
        answer = client.get("/api/acts" + query)
        assert answer.status_code == 200, answer.text
        return [row["id"] for row in answer.json()]

    # The first page as it was: the newest fifty, and what waits for her yes besides, however old.
    first = listed()
    assert first[:50] == [str(identity) for identity in reversed(made[25:])] and first[50:] == [str(waiting)]
    # More on request, up to everything there is: nothing cuts the history.
    assert len(listed("?limit=60")) == 61 and listed("?limit=60")[:60] == [str(identity) for identity in reversed(made[15:])]
    assert listed("?limit=75") == [str(identity) for identity in reversed(made)] + [str(waiting)]
    assert listed("?limit=5000") == listed("?limit=76")
    assert len(listed("?limit=1")) == 2
    assert client.get("/api/acts?limit=many").status_code == 400


def test_the_app_reads_the_title_and_the_reasons_of_a_step_in_the_language_of_the_device():
    client, user = account()
    identity = uuid4()
    with connection() as db:
        db.execute("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state) VALUES(%s,%s,'tool','notes','Änderung von Lumen',%s,%s,true,'declined')",
                   (identity, user["id"], Jsonb(["Alle Mitteilungen warten bis dahin.", "Mail von 11:31"]), Jsonb(call("Haus", "Alle Mitteilungen warten bis dahin."))))
    phone = {"User-Agent": "LumenMobile/53 CFNetwork/1600 Darwin/25.0", "Accept-Language": "en-GB,en;q=0.9"}
    german, english = client.get("/api/acts").json(), client.get("/api/acts", headers=phone).json()
    assert (german[0]["title"], german[0]["why"][0]) == ("Änderung von Lumen", "Alle Mitteilungen warten bis dahin.")
    assert (english[0]["title"], english[0]["why"]) == ("Change by Lumen", ["All notices wait until then.", "Mail von 11:31"])
    # The words inside the step are hers or the model's: they stay.
    assert english[0]["step"] == german[0]["step"]
    assert client.get("/api/acts", headers=phone | {"Accept-Language": "de-CH"}).json() == german


def test_the_history_names_what_a_step_pointed_at_as_it_was_called_then():
    client, user = account()
    project = collection(client, "Haus")
    where = dict(project_id=project["id"], title="Dach prüfen")
    waiting = held(client, user, "lumen_project_task_create", where)
    before = stored_step(user, "tool", "tasks", dict(kind="tool", tool="lumen_project_task_create", arguments=where, back="project_task"), "Änderung von Lumen", state="done")

    def names(step):
        return next(row for row in client.get("/api/acts").json() if row["id"] == str(step))["names"]

    def rename(title):
        # A task laid into the project moved its revision too: rename from what the list says.
        now = next(row for row in client.get("/api/project-collections").json()["items"] if row["id"] == project["id"])
        renamed = client.put(f"/api/project-collections/{project['id']}", json=dict(revision=now["revision"], title=title, notes="", archived=False))
        assert renamed.status_code == 200, renamed.text

    assert names(waiting) == names(before) == {project["id"]: "Haus"}
    # While the step waits the card says what the project is called now.
    rename("Haus am See")
    assert names(waiting) == {project["id"]: "Haus am See"}
    decided = client.post(f"/api/acts/{waiting}/decision", json=dict(allow=True))
    assert decided.status_code == 200 and decided.json()["state"] == "done" and "names" not in decided.json(), decided.text
    # After her yes the history keeps the name of then; a step of before this has none stored and shows today's.
    rename("Neubau")
    assert names(waiting) == {project["id"]: "Haus am See"}
    assert names(before) == {project["id"]: "Neubau"}


def waits_for_provider(run):
    """The run gave up its place: the model provider takes no request for now (`taskexec_later::postpone`)."""
    with connection() as db:
        db.execute("UPDATE tasks SET state='queued',generation=generation+1,lease_until=NULL WHERE id=%s", (run["id"],))


def held(client, user, name, arguments):
    """A change of a run nobody watches at the level „mit Erlaubnis ändern“ (the start): its call waits as it was made, and the
    receipt is the row the person decides on."""
    told = tool_dispatch.invoke(routine_task(client, user), name, arguments)
    assert told["done"] is False and told["act"], told
    return told["act"]


def test_a_yes_takes_exactly_the_stored_call_and_zuruecknehmen_restores_the_old_state():
    client, user = account()
    note = held(client, user, "lumen_notes_create", dict(title="Zählertausch", body="Donnerstag 10 Uhr"))
    with connection() as db:
        row = db.execute("SELECT kind,area,title,step,asked FROM acts WHERE id=%s", (note,)).fetchone()
    assert (row["kind"], row["area"], row["asked"]) == ("tool", "notes", True)
    assert row["step"] == dict(kind="tool", tool="lumen_notes_create", arguments=dict(title="Zählertausch", body="Donnerstag 10 Uhr"), back="note")
    assert notice(user, note)["resolved"] is False
    assert notes(user, "Zählertausch") == 0
    taken = client.post(f"/api/acts/{note}/decision", json=dict(allow=True))
    assert taken.status_code == 200, taken.text
    assert taken.json()["state"] == "done" and "undo" not in taken.json()
    document = taken.json()["result"]["id"]
    with connection() as db:
        row = db.execute("SELECT title,body,deleted FROM documents WHERE id=%s", (document,)).fetchone()
    assert row["title"] == "Zählertausch" and row["body"] == "Donnerstag 10 Uhr" and not row["deleted"]
    told = notice(user, note)
    assert told["kind"] == "result" and told["body"] == "Mit deiner Erlaubnis erledigt." and told["origin"]["kind"] == "act"
    assert told["read"] and told["resolved"]
    assert client.post(f"/api/acts/{note}/decision", json=dict(allow=True)).status_code == 409
    back = client.post(f"/api/acts/{note}/undo")
    assert back.status_code == 200, back.text
    assert back.json()["state"] == "undone"
    with connection() as db:
        assert db.execute("SELECT deleted FROM documents WHERE id=%s", (document,)).fetchone()["deleted"]
    assert notice(user, note)["title"] == "Zurückgenommen: Notiz anlegen"
    assert client.post(f"/api/acts/{note}/undo").status_code == 409

    due = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    reminder = held(client, user, "lumen_notification_remind", dict(title="Unterlagen ans Steuerbüro", due=due))
    done = client.post(f"/api/acts/{reminder}/decision", json=dict(allow=True)).json()
    assert done["state"] == "done", done
    with connection() as db:
        kept = db.execute("SELECT kind,archived FROM notifications WHERE title=%s AND user_id=%s AND kind='reminder'", ("Unterlagen ans Steuerbüro", user["id"])).fetchone()
    assert kept == dict(kind="reminder", archived=False)
    assert client.post(f"/api/acts/{reminder}/undo").json()["state"] == "undone"
    with connection() as db:
        assert db.execute("SELECT archived FROM notifications WHERE title=%s AND user_id=%s AND kind='reminder'", ("Unterlagen ans Steuerbüro", user["id"])).fetchone()["archived"]

    # Someone else's step is not there; a foreign session finds nothing.
    stranger, _ = account()
    assert stranger.post(f"/api/acts/{reminder}/undo").status_code == 404
    assert [row["id"] for row in client.get("/api/acts").json()] == [str(reminder), str(note)]
    assert stranger.get("/api/acts").json() == []


def test_no_changes_nothing_and_a_changed_target_keeps_the_newer_state(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    declined = held(owner, user, "lumen_notes_create", dict(title="Nie", body="x"))
    assert owner.post(f"/api/acts/{declined}/decision", json=dict(allow=False)).json()["state"] == "declined"
    assert notes(user, "Nie") == 0
    assert notice(user, declined)["body"] == "Abgelehnt. Lumen hat nichts geändert."
    expired = held(owner, user, "lumen_notes_create", dict(title="Abgelaufen", body="x"))
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s", (expired,))
    assert owner.post(f"/api/acts/{expired}/decision", json=dict(allow=True)).status_code == 409

    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        message = uuid5(row["id"], "INBOX:1:7")
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,7,%s,false)",
                   (message, user["id"], row["id"], Jsonb({"subject": "Zählertausch", "sender": "verwaltung@example.test", "labels": ["Haus"]})))

    def sort(**changes):
        revision = owner.get(f"/api/inbox/messages/{message}/reference").json()["reference_revision"]
        return held(owner, user, "lumen_inbox_organize", dict(message_id=str(message), changes=dict(revision=revision, **changes)))

    one = sort(labels=["Haus", "Hausverwaltung"], wait_for_reply=True)
    assert owner.post(f"/api/acts/{one}/decision", json=dict(allow=True)).json()["state"] == "done"
    sorted_mail = owner.get(f"/api/inbox/messages/{message}/reference").json()
    assert sorted_mail["labels"] == ["Haus", "Hausverwaltung"] and sorted_mail["wait_for_reply"] is True
    assert owner.post(f"/api/acts/{one}/undo").json()["state"] == "undone"
    restored = owner.get(f"/api/inbox/messages/{message}/reference").json()
    assert restored["labels"] == ["Haus"] and restored["wait_for_reply"] is False

    again = sort(labels=["Haus", "Später"])
    assert owner.post(f"/api/acts/{again}/decision", json=dict(allow=True)).json()["state"] == "done"
    current = owner.get(f"/api/inbox/messages/{message}/reference").json()
    # The person changes the mail afterwards: taking the step back would overwrite that.
    owner.patch(f"/api/inbox/messages/{message}", json=dict(revision=current["reference_revision"], wait_for_reply=True)).raise_for_status()
    refused = owner.post(f"/api/acts/{again}/undo")
    assert refused.status_code == 409 and "Inzwischen geändert" in refused.json()["detail"]
    kept = owner.get(f"/api/inbox/messages/{message}/reference").json()
    assert kept["labels"] == ["Haus", "Später"] and kept["wait_for_reply"] is True
    with connection() as db:
        assert db.execute("SELECT state FROM acts WHERE id=%s", (again,)).fetchone()["state"] == "done"


# The house: a synthetic remote MCP service on a non-loopback address, with the tools a Home
# Assistant connection offers in kind – a reading one, changing ones and one its service marks as
# destructive. No real house, account or provider is involved.


@pytest.fixture
def house(monkeypatch, tmp_path):
    from test_rust_vault_use import lan_address

    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "service-key"))
    from service_keys import service_cipher

    service_cipher()
    # `hold`: an event the house waits for before it answers a call; `asked` tells that it is waiting.
    state = dict(temperature=21, light="off", requests=0, calls=[], fail=False, hold=None, asked=threading.Event())
    tools = [
        dict(name="GetLiveContext", description="Current states", inputSchema=dict(type="object", properties={}, additionalProperties=False),
             annotations=dict(readOnlyHint=True)),
        dict(name="HassClimateSetTemperature", inputSchema=dict(type="object", properties=dict(name=dict(type="string"), temperature=dict(type="number")),
             required=["name", "temperature"], additionalProperties=False), annotations=dict(readOnlyHint=False)),
        dict(name="HassTurnOn", inputSchema=dict(type="object", properties=dict(name=dict(type="string")), required=["name"]), annotations=dict(readOnlyHint=False)),
        dict(name="HassTurnOff", inputSchema=dict(type="object", properties=dict(name=dict(type="string")), required=["name"]), annotations=dict(readOnlyHint=False)),
        dict(name="HassRemoveAll", inputSchema=dict(type="object"), annotations=dict(readOnlyHint=False, destructiveHint=True)),
    ]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_POST(self):
            state["requests"] += 1
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.headers.get("Authorization") == "Bearer synthetic-house"
            method, result = value["method"], {}
            if method == "server/discover":
                result = {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}}, "resultType": "complete"}
            elif method == "tools/list":
                result = {"tools": tools}
            elif method == "tools/call":
                name, arguments = value["params"]["name"], value["params"]["arguments"]
                state["calls"].append((name, arguments))
                if state["hold"]:
                    state["asked"].set()
                    state["hold"].wait(10)
                if state.get("refuse"):
                    status, words = state["refuse"]
                    payload = json.dumps({"jsonrpc": "2.0", "id": value["id"], "error": {"code": -32602, "message": words}}).encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if state["fail"] and name != "GetLiveContext":
                    self.connection.close()
                    return
                if name == "HassClimateSetTemperature":
                    state["temperature"] = arguments["temperature"]
                elif name in ("HassTurnOn", "HassTurnOff"):
                    state["light"] = "on" if name == "HassTurnOn" else "off"
                result = {"content": [{"type": "text", "text": json.dumps(dict(bad=state["temperature"], licht=state["light"]))}]}
            payload = json.dumps({"jsonrpc": "2.0", "id": value.get("id"), "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_DELETE(self):
            state["requests"] += 1
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer((lan_address(), 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True)
    thread.start()
    state["origin"] = f"http://{server.server_address[0]}:{server.server_port}"
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", state["origin"])
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def connected_house(house):
    client, user = account()
    service = client.post("/api/services/mcp", json=dict(id=str(uuid4()), revision=0, title="Home Assistant", url=house["origin"] + "/mcp",
                                                         headers={"Authorization": "Bearer synthetic-house"}, allow_tools=True, allow_plaintext=True))
    assert service.status_code == 200, service.text
    levels = client.get("/api/acts/levels").json()
    assert [row["title"] for row in levels["houses"]] == ["Home Assistant"]
    chosen = client.put("/api/acts/levels", json=dict(revision=levels["revision"], house_service=service.json()["id"]))
    assert chosen.status_code == 200, chosen.text
    # „keine“ in the selection sends null and clears the house; leaving it out keeps it.
    cleared = client.put("/api/acts/levels", json=dict(revision=chosen.json()["revision"], house_service=None))
    assert cleared.status_code == 200 and cleared.json()["house_service"] is None, cleared.text
    kept = client.put("/api/acts/levels", json=dict(revision=cleared.json()["revision"], house_service=service.json()["id"]))
    kept = client.put("/api/acts/levels", json=dict(revision=kept.json()["revision"], levels=dict(notes="confirm")))
    assert kept.status_code == 200 and kept.json()["house_service"] == service.json()["id"], kept.text
    return client, user, service.json()


def test_the_house_has_a_level_like_every_area_and_asks_for_her_yes_at_most(house):
    client, user, service = connected_house(house)
    current = client.get("/api/acts/levels").json()
    assert [row["area"] for row in current["levels"]] == AREAS and current["house_service"] == service["id"]
    assert {row["area"]: (row["level"], row["highest"]) for row in current["levels"]}["household"] == ("confirm", "confirm")
    read = client.put("/api/acts/levels", json=dict(revision=current["revision"], levels=dict(household="read")))
    assert read.status_code == 200 and {row["area"]: row["level"] for row in read.json()["levels"]}["household"] == "read", read.text
    assert client.put("/api/acts/levels", json=dict(revision=read.json()["revision"], levels=dict(household="unasked"))).status_code == 422
    # Nothing of the house is stored as a step of its own, and the choice is still the person's.
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM acts WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0
    assert client.get("/api/acts/levels").json()["house_service"] == service["id"]


def test_a_removed_house_is_no_house_while_its_choice_stays(monkeypatch, house):
    client, user, service = connected_house(house)
    assert client.delete(f"/api/services/{service['id']}").status_code == 200

    # The page shows no house; the stored choice is not rewritten.
    assert client.get("/api/acts/levels").json()["house_service"] is None
    with connection() as db:
        assert str(db.execute("SELECT house_service FROM action_levels WHERE user_id=%s", (user["id"],)).fetchone()["house_service"]) == service["id"]


def levels(client, **values):
    current = client.get("/api/acts/levels").json()
    client.put("/api/acts/levels", json=dict(revision=current["revision"], levels=values)).raise_for_status()


# One quiet time instead of four (migration 229): taken over once, then the old fields are gone.
@pytest.fixture
def before_one_quiet_time(monkeypatch, request):
    import database
    from pathlib import Path

    def schema():
        with connection() as db:
            db.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
            for path in sorted((Path(__file__).parents[1] / "server/migrations").glob("*.sql")):
                if path.name >= "229":
                    break
                db.execute(path.read_text())
                db.execute("INSERT INTO schema_migrations VALUES(%s)", (path.name,))
    with monkeypatch.context() as setup:
        setup.setattr(database, "migrate", schema)
        request.getfixturevalue("isolated_database")


def migrated():
    import os
    import subprocess
    from database import database_url

    result = subprocess.run([str(native_worker.binary()), "migrate"], capture_output=True, text=True, timeout=600,
                            env={**os.environ, "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"])})
    assert result.returncode == 0, result.stderr[-2000:]
    return result


def test_the_quiet_times_are_taken_over_once_and_the_old_fields_are_gone(before_one_quiet_time):
    from accounts import create_user

    people = {name: create_user(f"{name}-{uuid4().hex}@test.invalid", name, "a sufficiently long test phrase") for name in "ABCDE"}

    def routine(person, start, end, enabled=True, zone="Europe/Zurich"):
        db.execute("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,quiet_start,quiet_end,enabled) "
                   "VALUES(%s,%s,%s,'R','assistant','','interval',60,'0 9 * * *',%s,%s,%s,%s)",
                   (uuid4(), person["id"], person["data_owner"], zone, start, end, enabled))

    def inbox(person, start, end, enabled=True, zone="Europe/Berlin"):
        db.execute("INSERT INTO inbox_preferences(owner_id,payload) VALUES(%s,%s)",
                   (person["id"], Jsonb(dict(quiet_start=start, quiet_end=end, quiet_enabled=enabled, timezone=zone, poll_minutes=5))))

    with connection() as db:
        # A saved its own notification quiet time: it stays, whatever else is stored.
        db.execute("INSERT INTO notification_preferences(user_id,delivery) VALUES(%s,%s)",
                   (people["A"]["id"], Jsonb(dict(quiet_from=23, quiet_until=6, timezone="Europe/Vienna"))))
        inbox(people["A"], "21:30", "06:15")
        routine(people["A"], 20, 8)
        # B: an Inbox quiet time of its own, widened to full hours, in the Inbox zone.
        inbox(people["B"], "21:30", "06:15")
        routine(people["B"], 1, 4)
        # C: the Inbox default counts for nothing; the most frequent routine quiet time wins.
        inbox(people["C"], "22:00", "07:00")
        for start, end in ((20, 6), (20, 6), (23, 5), (22, 7), (22, 7), (22, 7), (0, 0)):
            routine(people["C"], start, end)
        routine(people["C"], 3, 4, enabled=False)
        # D: the Inbox quiet time is off and the routines are off: nothing is taken over.
        inbox(people["D"], "20:00", "09:00", enabled=False)
        routine(people["D"], 1, 2, enabled=False)
        # E: a tie between two routine quiet times: the longer one.
        routine(people["E"], 21, 6, zone="UTC")
        routine(people["E"], 23, 5, zone="UTC")
    migrated()
    with connection() as db:
        delivery = {name: (db.execute("SELECT delivery FROM notification_preferences WHERE user_id=%s", (person["id"],)).fetchone() or {}).get("delivery")
                    for name, person in people.items()}
        assert db.execute("SELECT count(*) n FROM information_schema.columns WHERE table_name='routines' AND column_name LIKE 'quiet%%'").fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM inbox_preferences WHERE payload ?| ARRAY['quiet_start','quiet_end','quiet_enabled','timezone']").fetchone()["n"] == 0
        assert db.execute("SELECT payload FROM inbox_preferences WHERE owner_id=%s", (people["B"]["id"],)).fetchone()["payload"] == dict(poll_minutes=5)
    assert delivery["A"] == dict(quiet_from=23, quiet_until=6, timezone="Europe/Vienna")
    assert delivery["B"] == dict(quiet_from=21, quiet_until=7, timezone="Europe/Berlin")
    assert delivery["C"] == dict(quiet_from=20, quiet_until=6, timezone="Europe/Zurich")
    assert delivery["D"] is None
    assert delivery["E"] == dict(quiet_from=21, quiet_until=6, timezone="UTC")

    # B sets the one quiet time to none; a second migrate takes nothing over again.
    with connection() as db:
        db.execute("UPDATE notification_preferences SET delivery=delivery||'{\"quiet_from\":0,\"quiet_until\":0}' WHERE user_id=%s", (people["B"]["id"],))
        applied = db.execute("SELECT count(*) n FROM schema_migrations").fetchone()["n"]
    migrated()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM schema_migrations").fetchone()["n"] == applied
        assert db.execute("SELECT delivery FROM notification_preferences WHERE user_id=%s", (people["B"]["id"],)).fetchone()["delivery"] == dict(quiet_from=0, quiet_until=0, timezone="Europe/Berlin")


def test_a_step_still_waiting_stays_in_the_list_however_many_newer_ones_there_are():
    """The list holds the fifty newest steps; a step that still waits for her yes is in it besides, so that it can be seen and decided."""
    client, user = account()
    call = lambda title: dict(kind="tool", tool="lumen_notes_create", arguments=dict(title=title, body="x"), back="note")
    waiting = stored_step(user, "tool", "notes", call("Alt"), "Änderung von Lumen")
    expired = stored_step(user, "tool", "notes", call("Lange her"), "Änderung von Lumen")
    with connection() as db:
        db.execute("UPDATE acts SET created=now()-interval '3 days' WHERE id=%s", (waiting,))
        db.execute("UPDATE acts SET created=now()-interval '9 days',expires=now()-interval '2 days' WHERE id=%s", (expired,))
        with db.cursor() as cursor:
            cursor.executemany("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state,created) VALUES(%s,%s,'tool','notes','Neu','[]',%s,true,'done',now()-make_interval(mins=>%s))",
                               [(uuid4(), user["id"], Jsonb(call("Neu")), n) for n in range(60)])
    listed = client.get("/api/acts").json()
    ids = [row["id"] for row in listed]
    assert len(ids) == 51 and ids[-1] == str(waiting) and str(expired) not in ids, (len(ids), ids[-1])
    assert listed[-1]["can_decide"] is True and all(not row["can_decide"] for row in listed[:-1])
    assert client.post(f"/api/acts/{waiting}/decision", json=dict(allow=False)).json()["state"] == "declined"
    assert str(waiting) not in [row["id"] for row in client.get("/api/acts").json()]


# The kinds of step the former collective tool made. Rows of them may still stand in `acts` (a step waits seven days at most);
# they are not made any more and run no more.
GONE = (("note", "notes"), ("reminder", "tasks"), ("task", "tasks"), ("mail_sort", "mail"), ("mail_change", "mail"), ("project_link", "tasks"),
        ("project_task", "tasks"), ("project_update", "tasks"), ("file", "files"), ("household", "household"))


def test_a_stored_step_of_a_kind_that_is_gone_breaks_nothing_and_no_other_step():
    client, user = account()
    run = routine_task(client, user)
    waiting = {kind: stored_step(user, kind, area, dict(kind=kind, title="Alt", body="x", revision=1)) for kind, area in GONE}
    done = stored_step(user, "note", "notes", dict(kind="note", title="Fertig", body="x"), "Alt fertig", state="done", asked=False)
    with connection() as db:
        db.execute("UPDATE acts SET task_id=%s WHERE id=ANY(%s)", (run["id"], list(waiting.values())))
        db.execute("UPDATE acts SET undo=%s,result=%s WHERE id=%s", (Jsonb(dict(note=str(uuid4()))), Jsonb(dict(note=str(uuid4()))), done))
    # A step of today waits beside them.
    today = held(client, user, "lumen_notes_create", dict(title="Heute", body="x"))
    # The list answers, shows every one and offers a decision only where one can be taken.
    listed = client.get("/api/acts")
    assert listed.status_code == 200, listed.text
    rows = {row["id"]: row for row in listed.json()}
    assert set(rows) == {str(identity) for identity in [*waiting.values(), done, today]}
    assert [row["can_decide"] for row in rows.values() if row["id"] != str(today)] == [False] * (len(GONE) + 1)
    assert rows[str(today)]["can_decide"] is True and all(row["can_undo"] is False for row in rows.values())
    # The run answers too, and what waits for her is counted.
    assert client.get(f"/api/tasks/{run['id']}").status_code == 200
    # Her yes to one of them is turned away without a change; the other steps stay as they are.
    for kind, identity in waiting.items():
        turned = client.post(f"/api/acts/{identity}/decision", json=dict(allow=True))
        assert turned.status_code == 409 and "nicht mehr ausführen" in turned.json()["detail"], (kind, turned.text)
    assert client.post(f"/api/acts/{done}/undo").status_code == 409
    with connection() as db:
        assert {row["state"] for row in db.execute("SELECT state FROM acts WHERE id=ANY(%s)", (list(waiting.values()),)).fetchall()} == {"proposed"}
    assert notes(user, "Alt") == 0
    # The step of today is decided as before, and a declined old one goes.
    taken = client.post(f"/api/acts/{today}/decision", json=dict(allow=True))
    assert taken.status_code == 200 and taken.json()["state"] == "done" and notes(user, "Heute") == 1
    declined = client.post(f"/api/acts/{waiting['note']}/decision", json=dict(allow=False))
    assert declined.status_code == 200 and declined.json()["state"] == "declined"


def test_the_clock_closes_a_backlog_of_old_notices_in_portions_and_leaves_what_still_waits():
    """One pass closes at most a thousand: a large first pass after an update stays inside the database's time."""
    client, user = account()
    waiting = held(client, user, "lumen_notes_create", dict(title="Wartet", body="x"))
    # What the tests before left to close is closed first: the portions below are these.
    native_worker.step("requests")
    with connection() as db:
        db.execute("""WITH made AS (INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state,expires)
                          SELECT gen_random_uuid(),user_id,kind,area,title,why,step,asked,'proposed',now()-interval '1 day'
                          FROM acts, generate_series(1,1200) WHERE id=%(act)s RETURNING id)
                      INSERT INTO notifications(user_id,data_owner,title,kind,source_key)
                      SELECT n.user_id,n.data_owner,n.title,'decision','act:'||made.id
                      FROM made JOIN notifications n ON n.source_key='act:'||%(act)s""", dict(act=waiting))

    def unresolved():
        with connection() as db:
            return db.execute("SELECT count(*) n FROM notifications WHERE user_id=%s AND kind='decision' AND NOT resolved AND starts_with(source_key,'act:')", (user["id"],)).fetchone()["n"]

    native_worker.step("requests")
    assert unresolved() == 201
    native_worker.step("requests")
    assert unresolved() == 1 and notice(user, waiting)["resolved"] is False


def test_a_step_that_ran_out_is_expired_in_the_tool_history_too():
    client, user = account()
    note = held(client, user, "lumen_notes_create", dict(title="Lange her", body="x"))
    with connection() as db:
        task = db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s RETURNING task_id", (note,)).fetchone()["task_id"]
        # A card that asked without a step of its own (a message to a chat) ran out the same way.
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,confirmation,decision_state,decision_generation,decision_expires)
                      SELECT gen_random_uuid(),task_id,data_owner,actor_id,'lumen_chat_send','{}','completed','{}','expired',1,now()
                      FROM assistant_tool_calls WHERE id=%s""", (note,))
        # A call that asked ends failed on its receipt; its question ran out, before or after the server marked it.
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,error,confirmation,decision_state,decision_generation,decision_expires)
                      SELECT gen_random_uuid(),task_id,data_owner,actor_id,'lumen_chat_send','{}','failed','Warte auf dein Erlauben.','{}',v.said,1,now()-interval '1 minute'
                      FROM assistant_tool_calls, (VALUES ('pending'),('expired')) v(said) WHERE id=%s""", (note,))
    rows = client.get(f"/api/tasks/{task}/tools").json()
    # Nothing was done: it never arrives as completed, also where a phone knows nothing of `step`.
    assert [(row["state"], row["step"], row["error"]) for row in rows] == [("expired", "expired", None)] * 4, rows


def step_state(identity):
    with connection() as db:
        return db.execute("SELECT state FROM acts WHERE id=%s", (identity,)).fetchone()["state"]


def test_a_yes_that_cannot_take_the_lock_of_the_step_leaves_it_waiting():
    """The step never ran, so it must not say it is being made: the clock would call it unclear."""
    client, user = account()
    note = held(client, user, "lumen_notes_create", dict(title="Gesperrt", body="x"))
    with connection() as holder:
        holder.execute("SELECT pg_advisory_lock(hashtextextended('act:'||%s,0))", (str(note),))
        assert client.post(f"/api/acts/{note}/decision", json=dict(allow=True)).status_code != 200
        assert step_state(note) == "proposed"
        holder.execute("SELECT pg_advisory_unlock_all()")
    assert client.post(f"/api/acts/{note}/decision", json=dict(allow=True)).json()["state"] == "done"


def test_a_step_is_stored_as_being_made_or_taken_back_only_under_its_lock(isolated_database):
    client, user = account()
    note = held(client, user, "lumen_notes_create", dict(title="Erst erlaubt", body="x"))
    with connection() as db:
        db.execute("""CREATE FUNCTION unlocked_step() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
                          IF pg_try_advisory_xact_lock(hashtextextended('act:'||NEW.id,0)) THEN RAISE 'stored without its lock'; END IF;
                          RETURN NEW; END $$""")
        db.execute("CREATE TRIGGER unlocked BEFORE INSERT OR UPDATE OF state ON acts FOR EACH ROW WHEN (NEW.state IN ('executing','undoing')) EXECUTE FUNCTION unlocked_step()")
    # Her yes, her way back, and a change made at once because she allowed the area „ohne Rückfrage“.
    assert client.post(f"/api/acts/{note}/decision", json=dict(allow=True)).json()["state"] == "done"
    assert client.post(f"/api/acts/{note}/undo").json()["state"] == "undone"
    levels(client, notes="unasked")
    autonomous(client, True)
    made = tool_dispatch.invoke(routine_task(client, user), "lumen_notes_create", dict(title="Sofort", body="x"))
    assert notes(user, "Sofort") == 1, made


def test_the_same_change_asked_again_after_the_first_ran_out_waits_anew():
    client, user = account()
    task = routine_task(client, user)
    change = lambda: tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Nochmal", body="x"))["act"]  # noqa: E731
    first = change()
    assert change() == first
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s", (first,))
    again = change()
    assert again != first and step_state(again) == "proposed"


def test_her_yes_while_a_run_waits_for_the_provider_makes_each_step_once(monkeypatch, tmp_path, rust_server):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    with connection(user["id"]) as db:
        message = uuid5(db.execute("SELECT id FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()["id"], "INBOX:1:7")
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,7,%s,false)",
                   (message, user["id"], cfg["id"], Jsonb({"subject": "Zählertausch", "sender": "verwaltung@example.test", "labels": []})))
    # Begun by a program in her name: a new folder is held like every other change.
    run = routine_task(owner, user, asked=True)
    revision = owner.get(f"/api/inbox/messages/{message}/reference").json()["reference_revision"]
    held_steps = [tool_dispatch.invoke(run, name, arguments)["act"] for name, arguments in (
        ("lumen_notes_create", dict(title="Beim Warten", body="x")),
        ("lumen_inbox_organize", dict(message_id=str(message), changes=dict(revision=revision, labels=["Haus"]))),
        ("lumen_drive_create_folder", dict(name="Belege")))]
    waits_for_provider(run)
    for act in held_steps:
        done = owner.post(f"/api/acts/{act}/decision", json=dict(allow=True))
        assert done.status_code == 200 and done.json()["state"] == "done", done.text
        assert owner.post(f"/api/acts/{act}/decision", json=dict(allow=True)).status_code == 409
    assert notes(user, "Beim Warten") == 1
    assert owner.get(f"/api/inbox/messages/{message}/reference").json()["labels"] == ["Haus"]
    with connection(user["id"]) as db:
        assert [r["name"] for r in db.execute("SELECT name FROM file_folders")] == ["Belege"]


def steps_of(task, state="done", count=1):
    """`count` steps of one run, as it left them."""
    with connection() as db:
        with db.cursor() as cursor:
            cursor.executemany("INSERT INTO acts(id,user_id,task_id,kind,area,title,why,step,asked,state) VALUES(%s,%s,%s,'tool','notes','Änderung von Lumen','[]',%s,true,%s)",
                               [(uuid4(), task["actor_id"], task["id"], Jsonb(call(f"S{n}")), state) for n in range(count)])


def test_the_card_and_the_chat_read_every_step_of_their_runs_however_many():
    """The card and the lines in a chat ask for the steps of their runs: none of them falls off a page of the newest."""
    client, user = account()
    first, second, other = (routine_task(client, user) for _ in range(3))
    steps_of(first, count=60)
    steps_of(second, "proposed", 2)
    steps_of(other, count=55)

    def of(query):
        answer = client.get("/api/acts?tasks=" + query)
        assert answer.status_code == 200, answer.text
        return [row["task_id"] for row in answer.json()]

    assert of(str(first["id"])) == [str(first["id"])] * 60
    assert sorted(of(f"{first['id']},{second['id']}")) == sorted([str(first["id"])] * 60 + [str(second["id"])] * 2)
    stranger, _ = account()
    assert stranger.get(f"/api/acts?tasks={first['id']}").json() == []
    assert client.get("/api/acts?tasks=nonsense").status_code in (400, 422)


def ended(task, state):
    with connection() as db:
        db.execute("UPDATE tasks SET state=%s,lease_until=NULL WHERE id=%s", (state, task["id"]))


@pytest.mark.parametrize("state", ["failed", "interrupted"])
def test_her_yes_still_makes_what_a_run_prepared_that_ended_without_her_stopping_it(state):
    """A limit, a stall, the provider or a restart ends a run: what it prepared she can still allow."""
    client, user = account()
    task = routine_task(client, user)
    act = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Vorbereitet", body="x"))["act"]
    ended(task, state)
    assert step_of(client, act)["can_decide"] is True
    assert [row["step"] for row in client.get(f"/api/tasks/{task['id']}/tools").json()] == ["proposed"]
    taken = client.post(f"/api/acts/{act}/decision", json=dict(allow=True))
    assert taken.status_code == 200 and taken.json()["state"] == "done", taken.text
    assert notes(user, "Vorbereitet") == 1


def test_her_own_stop_ends_what_the_run_prepared():
    client, user = account()
    task = routine_task(client, user)
    act = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Gestoppt", body="x"))["act"]
    assert client.post(f"/api/tasks/{task['id']}/cancel", json={}).status_code == 200
    row = step_of(client, act)
    assert (row["state"], row["can_decide"], row["expired"]) == ("declined", False, False), row
    assert client.post(f"/api/acts/{act}/decision", json=dict(allow=True)).status_code == 409
    assert notes(user, "Gestoppt") == 0 and notice(user, act)["resolved"] is True


def test_what_a_run_prepared_that_ended_as_cancelled_is_never_offered():
    """A run also ends as cancelled where a right it needed was taken away: her yes could not make its steps."""
    client, user = account()
    task = routine_task(client, user)
    act = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Entzogen", body="x"))["act"]
    ended(task, "cancelled")
    assert step_of(client, act)["can_decide"] is False
    assert client.post(f"/api/acts/{act}/decision", json=dict(allow=True)).status_code == 409
    native_worker.step("requests")
    assert step_state(act) == "declined" and notice(user, act)["resolved"] is True


def rings(user):
    """The Mitteilungen about steps that go (or went) to her devices, and the titles of those of a whole run."""
    with connection() as db:
        rows = db.execute("SELECT source_key,title,push_pending,push_mode,read,resolved,push_after>now()+interval '30 seconds' AS later FROM notifications WHERE user_id=%s AND starts_with(source_key,'act') ORDER BY created,id", (user["id"],)).fetchall()
    return [row for row in rows if row["push_pending"] and not row["read"] and not row["resolved"]], {row["source_key"]: row for row in rows}


def heard_on_devices():
    client, user = account()
    no_quiet(client)
    client.put("/api/notifications/preferences", json=dict(revision=client.get("/api/notifications/preferences").json()["revision"], proactive_push=True)).raise_for_status()
    return client, user


def test_a_run_that_changes_without_asking_rings_for_its_first_step_and_once_for_all():
    client, user = heard_on_devices()
    levels(client, notes="unasked")
    autonomous(client, True)
    task = routine_task(client, user)
    for n in range(6):
        make(task, f"Viele {n}")
    ringing, all_of_them = rings(user)
    assert len(all_of_them) == 7, sorted(all_of_them)
    assert len(ringing) == 2, ringing
    total = all_of_them[f"acts:{task['id']}:result"]
    assert total["title"] == "6 Änderungen ohne Rückfrage erledigt" and total["push_pending"] and total["later"], total


def test_a_run_that_holds_changes_rings_for_its_first_step_and_once_for_all():
    client, user = heard_on_devices()
    task = routine_task(client, user)
    held_steps = [tool_dispatch.invoke(task, "lumen_notes_create", dict(title=f"Wartet {n}", body="x"))["act"] for n in range(5)]
    ringing, all_of_them = rings(user)
    total = f"acts:{task['id']}:decision"
    # One card, one Mitteilung: the count speaks for the steps, and one ring.
    assert [row["source_key"] for row in ringing] == [total] and open_notices(user) == [total], (ringing, open_notices(user))
    assert all_of_them[total]["title"] == "5 Änderungen warten auf deine Erlaubnis" and all_of_them[total]["later"], all_of_them[total]
    # Her phone knows the card of a run by the origin `act`, a page finds it at the run.
    (there,), (here,) = ([row for row in who.get("/api/notifications/feed?view=open").json()["items"] if row["kind"] == "decision"] for who in (mobile(user), client))
    assert (there["origin"]["kind"], here["origin"]["kind"]) == ("act", "task") and there["task_id"] == str(task["id"]), (there, here)
    client.post(f"/api/acts/{held_steps[0]}/decision", json=dict(allow=False)).raise_for_status()
    assert rings(user)[1][total]["title"] == "4 Änderungen warten auf deine Erlaubnis"
    answered = client.post("/api/acts/decision", json=dict(ids=held_steps[1:], allow=True))
    assert answered.status_code == 200, answered.text
    ringing, all_of_them = rings(user)
    assert ringing == [] and all_of_them[total]["resolved"], ringing


def open_notices(user):
    """The keys of the Mitteilungen that are open under Heute."""
    with connection() as db:
        return [row["source_key"] for row in db.execute("SELECT source_key FROM notifications WHERE user_id=%s AND NOT resolved AND NOT archived ORDER BY created,id", (user["id"],))]


def sent(user):
    """The push job has handed everything out."""
    with connection() as db:
        db.execute("UPDATE notifications SET push_pending=false WHERE user_id=%s", (user["id"],))


@pytest.mark.parametrize("first_sent", [False, True], ids=["before the first went out", "after the first went out"])
def test_a_card_of_two_steps_has_one_open_mitteilung_and_rings_once(first_sent):
    client, user = heard_on_devices()
    task = routine_task(client, user)
    first = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Erste", body="x"))["act"]
    total = f"acts:{task['id']}:decision"
    assert open_notices(user) == [f"act:{first}"] and len(rings(user)[0]) == 1
    if first_sent:
        sent(user)
    second = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Zweite", body="x"))["act"]
    assert open_notices(user) == [total]
    assert [row["source_key"] for row in rings(user)[0]] == ([] if first_sent else [total])
    assert client.get("/api/notifications/count").json()["unread"] == 1
    # What waits is still named step by step to a run that asks.
    news = tool_dispatch.invoke(native_worker.running_task(user, tools_enabled=True), "lumen_news_since", dict(timezone="UTC", area="decisions"))
    assert [item["title"] for item in news["decisions"]["items"]].count("Notiz anlegen") == 2, news["decisions"]["items"]
    # Her one tap answers both: nothing is left unread or about to ring.
    answered = client.post("/api/acts/decision", json=dict(ids=[first, second], allow=True))
    assert answered.status_code == 200, answered.text
    assert client.get("/api/notifications/count").json()["unread"] == 0 and rings(user)[0] == []
    assert total not in open_notices(user)


def test_the_next_card_of_a_run_rings_once_again():
    client, user = heard_on_devices()
    task = routine_task(client, user)
    first = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Erste", body="x"))["act"]
    sent(user)
    assert client.post(f"/api/acts/{first}/decision", json=dict(allow=True)).status_code == 200
    tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Später", body="x"))
    total = f"acts:{task['id']}:decision"
    assert open_notices(user) == [total] and [row["source_key"] for row in rings(user)[0]] == [total], (open_notices(user), rings(user)[0])


@pytest.mark.parametrize("state", ["completed", "waiting_approval"])
def test_a_count_that_went_out_while_the_run_still_worked_is_said_once_more_with_the_last_number(state):
    """The count goes out a minute after the last step. A run that pauses longer and then adds more says the number
    again when it stops working, once."""
    client, user = heard_on_devices()
    levels(client, notes="unasked")
    autonomous(client, True)
    task = routine_task(client, user)
    total = f"acts:{task['id']}:result"

    for n in range(3):
        make(task, f"Vorher {n}")
    sent(user)
    for n in range(5):
        make(task, f"Nachher {n}")
    native_worker.step("requests")
    assert rings(user)[0] == [], rings(user)[0]
    ended(task, state)
    native_worker.step("requests")
    ringing, all_of_them = rings(user)
    # The first step's own Mitteilung is not counted: seven after it, and the first.
    assert [row["source_key"] for row in ringing] == [total] and all_of_them[total]["title"] == "8 Änderungen ohne Rückfrage erledigt", ringing
    sent(user)
    native_worker.step("requests")
    assert rings(user)[0] == []


def test_who_keeps_these_mitteilungen_in_lumen_gets_none_for_a_whole_run_either():
    client, user = heard_on_devices()
    value = client.get("/api/notifications/delivery").json()
    client.put("/api/notifications/delivery", json=value | dict(modes=dict(decision="inbox"))).raise_for_status()
    task = routine_task(client, user)
    for n in range(3):
        tool_dispatch.invoke(task, "lumen_notes_create", dict(title=f"Still {n}", body="x"))
    ringing, all_of_them = rings(user)
    assert ringing == [] and f"acts:{task['id']}:decision" in all_of_them, ringing

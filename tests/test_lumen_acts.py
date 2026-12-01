"""Lumen handelt (`rust/src/acts.rs`): levels per area, stored per person and set only by the
person; a stored step waits as a decision and leaves its receipt; a yes takes exactly the stored
step; „Zurücknehmen“ restores the old state while nothing changed it since. No run takes steps at
present."""
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4, uuid5

import pytest
from psycopg.types.json import Jsonb

import native_worker
from database import connection
from test_auth import account
from test_inbox import setup

AREAS = ["household", "mail", "calendar", "tasks", "notes", "files"]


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
    assert levels["revision"] == 0 and "switch" not in levels and levels["house_service"] is None
    saved = client.put("/api/acts/levels", json=dict(revision=0, levels=dict(notes="unasked", mail="read")))
    assert saved.status_code == 200, saved.text
    assert {row["area"]: row["level"] for row in saved.json()["levels"]} == dict.fromkeys(AREAS, "confirm") | dict(notes="unasked", mail="read")
    assert saved.json()["revision"] == 1
    # A stale revision, the calendar without asking, an unknown area or level change nothing.
    for body in (dict(revision=0, levels=dict(tasks="read")), dict(revision=1, levels=dict(calendar="unasked")),
                 dict(revision=1, levels=dict(payments="unasked")), dict(revision=1, levels=dict(tasks="always")),
                 dict(revision=1, levels=dict(tasks="read"), extra=True)):
        assert client.put("/api/acts/levels", json=body).status_code in (409, 422), body
    assert client.put("/api/acts/levels", json=dict(revision=1, house_service=str(uuid4()))).status_code == 404
    other, _ = account()
    assert {row["level"] for row in other.get("/api/acts/levels").json()["levels"]} == {"confirm"}
    with connection() as db:
        assert db.execute("SELECT notes,mail,revision FROM action_levels WHERE user_id=%s", (user["id"],)).fetchone() == dict(notes="unasked", mail="read", revision=1)


def test_a_yes_takes_exactly_the_stored_step_and_zuruecknehmen_restores_the_old_state():
    client, user = account()
    note = stored_step(user, "note", "notes", dict(kind="note", title="Zählertausch", body="Donnerstag 10 Uhr"), "Notiz „Zählertausch“ anlegen")
    assert notice(user, note) is None
    taken = client.post(f"/api/acts/{note}/decision", json=dict(allow=True))
    assert taken.status_code == 200, taken.text
    assert taken.json()["state"] == "done" and "undo" not in taken.json()
    document = taken.json()["result"]["note"]
    with connection() as db:
        row = db.execute("SELECT title,body,note_path,deleted FROM documents WHERE id=%s", (document,)).fetchone()
    assert row["title"] == "Zählertausch" and row["body"] == "Donnerstag 10 Uhr" and not row["deleted"]
    assert "Von Lumen" in (row["note_path"] or "")
    told = notice(user, note)
    assert told["kind"] == "result" and told["body"] == "Mit deinem Ja erledigt." and told["origin"]["kind"] == "act"
    assert told["read"] and told["resolved"]
    assert client.post(f"/api/acts/{note}/decision", json=dict(allow=True)).status_code == 409
    back = client.post(f"/api/acts/{note}/undo")
    assert back.status_code == 200, back.text
    assert back.json()["state"] == "undone"
    with connection() as db:
        assert db.execute("SELECT deleted FROM documents WHERE id=%s", (document,)).fetchone()["deleted"]
    assert notice(user, note)["title"] == "Zurückgenommen: Notiz „Zählertausch“ anlegen"
    assert client.post(f"/api/acts/{note}/undo").status_code == 409

    due = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    reminder = stored_step(user, "reminder", "tasks", dict(kind="reminder", title="Unterlagen ans Steuerbüro", due=due), "Erinnerung anlegen")
    done = client.post(f"/api/acts/{reminder}/decision", json=dict(allow=True)).json()
    with connection() as db:
        kept = db.execute("SELECT kind,archived FROM notifications WHERE id=%s", (done["result"]["reminder"],)).fetchone()
    assert kept == dict(kind="reminder", archived=False)
    assert client.post(f"/api/acts/{reminder}/undo").json()["state"] == "undone"
    with connection() as db:
        assert db.execute("SELECT archived FROM notifications WHERE id=%s", (done["result"]["reminder"],)).fetchone()["archived"]

    # Someone else's step is not there; a foreign session finds nothing.
    stranger, _ = account()
    assert stranger.post(f"/api/acts/{reminder}/undo").status_code == 404
    assert [row["id"] for row in client.get("/api/acts").json()] == [str(reminder), str(note)]
    assert stranger.get("/api/acts").json() == []


def test_no_changes_nothing_and_a_changed_target_keeps_the_newer_state(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    declined = stored_step(user, "note", "notes", dict(kind="note", title="Nie", body="x"))
    assert owner.post(f"/api/acts/{declined}/decision", json=dict(allow=False)).json()["state"] == "declined"
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='Nie' AND author_id=%s", (user["id"],)).fetchone()["n"] == 0
    assert notice(user, declined)["body"] == "Abgelehnt. Lumen hat nichts geändert."
    expired = stored_step(user, "note", "notes", dict(kind="note", title="Abgelaufen", body="x"))
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s", (expired,))
    assert owner.post(f"/api/acts/{expired}/decision", json=dict(allow=True)).status_code == 409

    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        message = uuid5(row["id"], "INBOX:1:7")
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,7,%s,false)",
                   (message, user["id"], row["id"], Jsonb({"subject": "Zählertausch", "sender": "verwaltung@example.test", "labels": ["Haus"]})))
    sort = stored_step(user, "mail_sort", "mail", dict(kind="mail_sort", message_id=str(message), changes=dict(labels=["Haus", "Hausverwaltung"], favorite=True)))
    assert owner.post(f"/api/acts/{sort}/decision", json=dict(allow=True)).json()["state"] == "done"
    sorted_mail = owner.get(f"/api/inbox/messages/{message}/reference").json()
    assert sorted_mail["labels"] == ["Haus", "Hausverwaltung"] and sorted_mail["favorite"] is True
    assert owner.post(f"/api/acts/{sort}/undo").json()["state"] == "undone"
    restored = owner.get(f"/api/inbox/messages/{message}/reference").json()
    assert restored["labels"] == ["Haus"] and restored["favorite"] is False

    again = stored_step(user, "mail_sort", "mail", dict(kind="mail_sort", message_id=str(message), changes=dict(labels=["Haus", "Später"])))
    assert owner.post(f"/api/acts/{again}/decision", json=dict(allow=True)).json()["state"] == "done"
    current = owner.get(f"/api/inbox/messages/{message}/reference").json()
    # The person changes the mail afterwards: taking the step back would overwrite that.
    owner.patch(f"/api/inbox/messages/{message}", json=dict(revision=current["reference_revision"], favorite=True)).raise_for_status()
    refused = owner.post(f"/api/acts/{again}/undo")
    assert refused.status_code == 409 and "Inzwischen geändert" in refused.json()["detail"]
    kept = owner.get(f"/api/inbox/messages/{message}/reference").json()
    assert kept["labels"] == ["Haus", "Später"] and kept["favorite"] is True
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
    state = dict(temperature=21, light="off", calls=[], fail=False, hold=None, asked=threading.Event())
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


def house_step(user, service, tool, arguments, undo, title="Heizung im Bad auf Frostschutz gestellt"):
    return stored_step(user, "household", "household", dict(kind="household", tool=tool, arguments=arguments, undo=undo,
                                                            undo_title="Heizung im Bad wieder auf 21 °C", service=service["id"], revision=service["revision"]), title)


def test_a_house_step_runs_with_yes_and_its_own_call_takes_it_back(house):
    client, user, service = connected_house(house)
    step = house_step(user, service, "HassClimateSetTemperature", dict(name="Bad", temperature=7),
                      dict(tool="HassClimateSetTemperature", arguments=dict(name="Bad", temperature=21)))
    taken = client.post(f"/api/acts/{step}/decision", json=dict(allow=True))
    assert taken.status_code == 200, taken.text
    assert taken.json()["state"] == "done" and house["temperature"] == 7
    back = client.post(f"/api/acts/{step}/undo")
    assert back.status_code == 200, back.text
    assert back.json()["state"] == "undone" and house["temperature"] == 21
    assert [name for name, _ in house["calls"]] == ["HassClimateSetTemperature", "HassClimateSetTemperature"]
    assert "synthetic-house" not in json.dumps(client.get("/api/acts").json())

    # A tool its service marks as destructive is never a step, not even with a yes.
    destructive = house_step(user, service, "HassRemoveAll", {}, dict(tool="HassTurnOn", arguments=dict(name="Bad")), "Alles entfernen")
    refused = client.post(f"/api/acts/{destructive}/decision", json=dict(allow=True))
    assert refused.json()["state"] == "failed" and "zerstörend" in refused.json()["error"]
    assert [name for name, _ in house["calls"]].count("HassRemoveAll") == 0

    # An answer that breaks off after the call left: unclear, and never sent again.
    house["fail"] = True
    unclear = house_step(user, service, "HassTurnOn", dict(name="Flur"), dict(tool="HassTurnOff", arguments=dict(name="Flur")), "Licht im Flur an")
    assert client.post(f"/api/acts/{unclear}/decision", json=dict(allow=True)).json()["state"] == "uncertain"
    assert client.post(f"/api/acts/{unclear}/undo").status_code == 409
    assert [name for name, _ in house["calls"]].count("HassTurnOn") == 1
    with connection() as db:
        assert db.execute("SELECT kind FROM notifications WHERE source_key=%s", (f"act:{unclear}",)).fetchone()["kind"] == "problem"

    # Another house chosen meanwhile: the stored step reaches nothing.
    house["fail"] = False
    stale = house_step(user, dict(service, revision=service["revision"] + 1), "HassTurnOn", dict(name="Bad"), dict(tool="HassTurnOff", arguments=dict(name="Bad")))
    assert client.post(f"/api/acts/{stale}/decision", json=dict(allow=True)).json()["state"] == "failed"
    assert [name for name, _ in house["calls"]].count("HassTurnOn") == 1



def test_a_removed_house_is_no_house_while_its_choice_stays(monkeypatch, house):
    client, user, service = connected_house(house)
    levels(client, household="unasked")
    waiting = house_step(user, service, "HassTurnOn", dict(name="Flur"), dict(tool="HassTurnOff", arguments=dict(name="Flur")), "Licht im Flur an")
    assert client.delete(f"/api/services/{service['id']}").status_code == 200

    # The page shows no house; the stored choice is not rewritten.
    assert client.get("/api/acts/levels").json()["house_service"] is None
    with connection() as db:
        assert str(db.execute("SELECT house_service FROM action_levels WHERE user_id=%s", (user["id"],)).fetchone()["house_service"]) == service["id"]
    # A step that waited reaches nothing, and a run is offered no house and takes no house step.
    refused = client.post(f"/api/acts/{waiting}/decision", json=dict(allow=True)).json()
    assert refused["state"] == "failed" and "keine Verbindung als Haus" in refused["error"], refused


def levels(client, **values):
    current = client.get("/api/acts/levels").json()
    client.put("/api/acts/levels", json=dict(revision=current["revision"], levels=values)).raise_for_status()


def test_no_run_takes_a_step_and_no_run_reads_the_house_for_one(isolated_database, rust_server):
    client, user = account()
    levels(client, notes="unasked")
    plain = native_worker.running_task(user)
    for name, arguments in (("lumen_act", dict(title="Notiz angelegt", step=dict(kind="note", title="Chat", body="x"))),
                            ("lumen_house_read", dict(tool="GetLiveContext"))):
        try:
            native_worker.tool(plain, name, arguments)
            raise AssertionError("A run takes no step")
        except Exception as error:
            assert "in keinem Lauf" in str(getattr(error, "detail", error)), (name, error)
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM acts WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0
    # What the person set stays as set.
    assert client.get("/api/acts/levels").json()["levels"] != []


def test_a_run_is_offered_no_step_and_its_listener_refuses_one_whatever_the_levels_say(monkeypatch, isolated_database, rust_server):
    """The listener of a run with tools: neither `lumen_act` nor `lumen_house_read` is in its catalogue, and a call of either is
    refused, even with every area on „ohne Rückfrage“. While `acts::acting()` is false no run acts of itself. Whoever lets it
    answer true must bring the cap for „ohne Rückfrage“ back first, and replaces this test."""
    from test_native_tools import rpc
    from test_taskexec import submit
    from test_taskexec_tools import STOPPED, call, run
    client, user = account()
    levels(client, notes="unasked", tasks="unasked", files="unasked", household="unasked")
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["names"] = {tool["name"] for tool in rpc(native, "tools/list").json()["result"]["tools"]}
        seen["act"] = call(native, "lumen_act", dict(title="Notiz angelegt", step=dict(kind="note", title="Chat", body="x")), 2)
        seen["house"] = call(native, "lumen_house_read", dict(tool="GetLiveContext"), 3)
        return "Done"

    monkeypatch.setattr(native_worker, "respond", respond)
    run(submit(client, tools=True))
    assert seen["names"] and not {"lumen_act", "lumen_house_read"} & seen["names"]
    for name in ("act", "house"):
        assert seen[name]["isError"] and seen[name]["content"][0]["text"] == STOPPED, (name, seen[name])
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM acts WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0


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

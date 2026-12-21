"""Infrastructure app, Mehrere Admins in einem Bestand (block 2g): a person shares their systems with further active accounts, each with
one role. Only „mit Erlaubnis ändern“ and „verwalten“ give a yes, the server checks it; every yes, approval and allowance carries the name of the
person who gave it; nobody reads a credential, whoever manages replaces it; a Bestand nobody shared with someone does not exist for them;
the Mitteilungen reach the people who get them and name everyone they reached.

The systems are the throw-away sshd and TLS device of tests/test_infrastructure.py."""
import json
from uuid import uuid4

import pytest

import native_worker
from database import connection
from test_auth import account
from test_infrastructure import (ORIGINS, SECRET, administrator, call, device as device, enter_api, enter_ssh, guide,  # noqa: F401
                                 order, propose_in_task, refusal, run, sectioned, settled, shown_plan, start, target as target, value)
from test_native_tools import offered
from test_rust_api import rust_server as rust_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_database")
SHARES = "/api/infrastructure/shares"


def named(name):
    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET name=%s WHERE id=%s", (name, user["id"]))
    return client, user


def notices(user):
    with connection() as db:
        return db.execute("SELECT source_key,kind,body,origin,resolved,task_id FROM notifications WHERE user_id=%s AND source_key LIKE 'infrastructure-%%' ORDER BY id",
                          (user["id"],)).fetchall()


def test_only_a_role_that_may_change_says_yes_and_the_verlauf_names_the_person(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    _, saved = enter_ssh(owner, target)
    assert saved.status_code == 200, saved.text
    system = owner.get("/api/infrastructure").json()["systems"][0]
    place = tmp_path / "changed"
    place.mkdir()
    owner.post("/api/documents", json=dict(kind="note", title="Wartung", collection=system["collection"], ai_allowed=True, body=sectioned(
        f"Zweck: Wartung.\n\n- liest: `uname -s`\n- ändert: `touch {place}/<name>`\n", system["name"]))).raise_for_status()
    note = guide(owner.get("/api/infrastructure").json(), "Wartung")
    owner.post("/api/infrastructure/guides", json=dict(system_id=system["id"], note_id=note["id"], hash=note["hash"])).raise_for_status()
    assert owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).status_code == 200
    reader, reading = named("Ali Demir")
    changer, changing = named("Bo Bauer")
    stranger, strange = named("Fremd")
    at = f"?owner={user['id']}"

    # Before anything is shared, the Bestand does not exist for anyone else, whatever they ask.
    assert reader.get("/api/infrastructure" + at).status_code == 404
    assert stranger.post(SHARES + at, json=dict(email=strange["email"], role="manage")).status_code == 404
    # The owner shares it with the address of an active account; an unknown address or the owner themself is refused.
    assert owner.post(SHARES, json=dict(email="nobody@test.invalid", role="read")).status_code == 404
    assert owner.post(SHARES, json=dict(email=user["email"], role="read")).status_code == 409
    assert owner.post(SHARES, json=dict(email=reading["email"], role="owner")).status_code == 422
    assert owner.post(SHARES, json=dict(email=reading["email"], role="read", notify=True)).status_code == 200
    assert owner.post(SHARES, json=dict(email=changing["email"], role="change", notify=True)).status_code == 200

    page = reader.get("/api/infrastructure" + at).json()
    assert (page["bestand"]["own"], page["bestand"]["role"], page["bestand"]["owner"]["name"]) == (False, "read", "Ada Owner")
    assert [row["name"] for row in page["systems"]] == [system["name"]] and page["connections"] == page["services"] == []
    assert {row["name"]: row["role"] for row in page["bestand"]["people"]} == {"Ali Demir": "read", "Bo Bauer": "change"}
    # The reader's own Bestand stays theirs, and names what is shared with them; a stranger still sees nothing.
    own = reader.get("/api/infrastructure").json()
    assert own["systems"] == [] and own["bestand"]["shared"] == [{"owner_id": str(user["id"]), "role": "read", "name": "Ada Owner"}]
    assert stranger.get("/api/infrastructure" + at).status_code == 404 and stranger.get("/api/infrastructure").json()["bestand"]["shared"] == []

    # Lumen proposes in a run of the owner's Bestand. The plan that waits for a yes reaches who may say it, naming everyone it reached;
    # who may only read gets no such notice.
    touch = f"touch {place}/<name>"
    seen = propose_in_task(monkeypatch, changer, system, [(touch, {"name": "von-bo"}), (touch, {"name": "von-ali"})], at=at)
    first, second = (value(result)["id"] for result in seen["results"][:2])
    (copy, _) = [row for row in notices(changing) if row["kind"] == "decision"]
    assert copy["source_key"] == f"infrastructure-shared:{user['id']}:infrastructure-proposal:{first}" and copy["task_id"] is None
    assert (copy["origin"]["kind"], copy["origin"]["id"], copy["origin"]["owner"], copy["origin"]["shared_initiator"]) == ("infrastructure", first, str(user["id"]), str(changing["id"]))
    assert copy["body"].endswith("Informiert: Ada Owner und Bo Bauer.")
    assert [row["body"] for row in notices(user) if row["kind"] == "decision"][0].endswith("Informiert: Ada Owner und Bo Bauer.")
    assert not [row for row in notices(reading) if row["kind"] == "decision"]

    # The starter can follow it through the app. Reading the inventory confers no run access.
    with connection() as db:
        task = str(db.execute("SELECT task_id FROM infrastructure_proposals WHERE id=%s", (first,)).fetchone()["task_id"])
    followed = reader.get(f"/api/infrastructure/runs/{task}{at}")
    assert followed.status_code == 404
    assert changer.get(f"/api/infrastructure/runs/{task}{at}").json()["id"] == task
    assert reader.get(f"/api/infrastructure/runs/{task}/tools{at}").status_code == 404
    assert reader.get(f"/api/tasks/{task}").status_code == 404 and stranger.get(f"/api/infrastructure/runs/{task}{at}").status_code == 404

    # „lesen“: no yes and no no, refused by the server; without naming the Bestand the plan is not even found.
    plan = shown_plan(owner, first)
    assert first not in [row["id"] for row in reader.get("/api/infrastructure" + at).json()["proposals"]]
    refused = reader.post(f"/api/infrastructure/proposals/{first}/approve{at}", json={"plan": plan})
    assert refused.status_code == 403 and "nur lesen" in refused.text, refused.text
    assert reader.post(f"/api/infrastructure/proposals/{first}/decline{at}").status_code == 403
    assert reader.post(f"/api/infrastructure/proposals/{first}/approve", json={"plan": plan}).status_code == 404
    assert stranger.post(f"/api/infrastructure/proposals/{first}/approve{at}", json={"plan": plan}).status_code == 404
    assert not list(place.iterdir())

    # „mit Erlaubnis ändern“: the yes runs; the proposal, the change log and the yes in the database name Bo, not the owner.
    answer = changer.post(f"/api/infrastructure/proposals/{first}/approve{at}", json={"plan": plan})
    assert answer.status_code == 200, answer.text
    done = settled(owner, first)
    assert (done["state"], done["decided_name"]) == ("completed", "Bo Bauer") and [path.name for path in place.iterdir()] == ["von-bo"]
    with connection() as db:
        assert db.execute("SELECT decided_by FROM infrastructure_proposals WHERE id=%s", (first,)).fetchone()["decided_by"] == changing["id"]
    log = next(row for row in owner.get("/api/infrastructure").json()["systems"][0]["notes"] if row["kind"] == "profile")
    assert "Erlaubt: Bo Bauer (im Browser)" in owner.get("/api/documents/" + log["id"]).json()["body"]
    # Settled for the owner, settled for the copies.
    assert all(row["resolved"] for row in notices(changing) if row["source_key"].endswith(first))
    assert changer.post(f"/api/infrastructure/proposals/{second}/decline{at}").json()["state"] == "declined"
    assert next(row for row in owner.get("/api/infrastructure").json()["proposals"] if row["id"] == second)["decided_name"] == "Bo Bauer"

    # The Not-Aus: whoever may read switches it on, only who may change switches it off again; the page names who did.
    assert reader.post("/api/infrastructure/stop" + at, json={"stopped": True}).status_code == 200
    assert owner.get("/api/infrastructure").json()["stopped_name"] == "Ali Demir"
    assert reader.post("/api/infrastructure/stop" + at, json={"stopped": False}).status_code == 403
    assert changer.post("/api/infrastructure/stop" + at, json={"stopped": False}).json() == {"stopped": False}

    # „mit Erlaubnis ändern“ manages nothing: no approval, no level, no sharing.
    assert changer.post("/api/infrastructure/guides" + at, json=dict(system_id=system["id"], note_id=note["id"], hash=note["hash"])).status_code == 403
    assert changer.post(f"/api/infrastructure/systems/{system['id']}/level{at}", json={"level": "read"}).status_code == 403
    assert changer.post(SHARES + at, json=dict(email=strange["email"], role="manage")).status_code == 403
    # „verwalten“: an approval made by Bo is Bo's, and Bo shares on; nobody but the owner enters or removes systems' entries of hers.
    assert owner.post(SHARES, json=dict(email=changing["email"], role="manage", notify=True)).status_code == 200
    again = changer.post("/api/infrastructure/guides" + at, json=dict(system_id=system["id"], note_id=note["id"], hash=note["hash"]))
    assert again.status_code == 200, again.text
    assert guide(owner.get("/api/infrastructure").json(), "Wartung")["approved_name"] == "Bo Bauer"
    with connection() as db:
        assert db.execute("SELECT approved_by FROM infrastructure_guides WHERE id=%s", (again.json()["id"],)).fetchone()["approved_by"] == changing["id"]
    assert changer.post(SHARES + at, json=dict(email=strange["email"], role="read")).status_code == 200
    assert stranger.get("/api/infrastructure" + at).json()["bestand"]["role"] == "read"

    # Taken out again: from the next request on, the Bestand is gone for them; someone may also leave by themselves.
    assert owner.delete(f"{SHARES}/{reading['id']}").status_code == 200
    assert reader.get("/api/infrastructure" + at).status_code == 404
    assert stranger.delete(f"{SHARES}/{strange['id']}{at}").status_code == 200
    assert stranger.get("/api/infrastructure" + at).status_code == 404
    # A deactivated owner takes the Bestand with them.
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    assert changer.get("/api/infrastructure" + at).status_code == 404


def test_nobody_reads_a_credential_and_who_manages_replaces_it(monkeypatch, device, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    assert admin.post(ORIGINS, json={"origin": device.origin}).status_code == 200
    reads = [dict(id="keyed", title="Status", method="GET", path="/api/v1/keyed")]
    keyed = dict(id=str(uuid4()), title="Mit Kopfzeile", origin=device.origin, token_secret=SECRET, always_on=True, auth="api_key",
                 header="X-API-KEY", operations=reads)
    assert owner.post("/api/services", json=keyed).status_code == 200
    assert enter_api(owner, keyed, "mit-kopfzeile")[1].status_code == 200
    system = owner.get("/api/infrastructure").json()["systems"][0]
    manager, managing = named("Bo Bauer")
    changer, changing = named("Cem Can")
    assert owner.post(SHARES, json=dict(email=managing["email"], role="manage")).status_code == 200
    assert owner.post(SHARES, json=dict(email=changing["email"], role="change")).status_code == 200
    at = f"?owner={user['id']}"

    def keyed_status():
        seen = {}

        def respond(task, context, check, progress):
            seen["read"] = value(call(task["_native"], "lumen_infrastructure_run", dict(system_id=system["id"], command="GET /api/v1/keyed"), 20))
            check()
            return "Gelesen."

        monkeypatch.setattr(native_worker, "respond", respond)
        step, task = run(start(owner, "ask", prompt="Lies den Stand.").json()["id"])
        assert task["state"] == "completed", task["error"]
        return seen["read"]["http_status"]

    assert keyed_status() == 200
    # The page of a shared Bestand carries no credential, for anyone; nor do the owner's own service accesses.
    for client in (owner, manager, changer):
        text = client.get("/api/infrastructure" + at).text
        assert SECRET not in text and "token_secret" not in text and "PRIVATE KEY" not in text
    # Replacing the key: only who manages, never shown back, and the system's service access takes it at once.
    fresh = "synthetic-replaced-secret-0815"
    assert changer.post(f"/api/infrastructure/systems/{system['id']}/secret{at}", json={"token_secret": fresh}).status_code == 403
    assert manager.post(f"/api/infrastructure/systems/{system['id']}/secret{at}", json={"token_secret": "kurz"}).status_code == 400
    replaced = manager.post(f"/api/infrastructure/systems/{system['id']}/secret{at}", json={"token_secret": fresh})
    assert replaced.status_code == 200 and replaced.json() == {"ok": True} and fresh not in replaced.text
    with connection() as db:
        stored = db.execute("SELECT config_cipher,revision FROM service_access WHERE id=%s", (keyed["id"],)).fetchone()
    assert fresh not in stored["config_cipher"] and stored["revision"] == 2
    assert fresh not in owner.get("/api/services").text and fresh not in manager.get("/api/infrastructure" + at).text
    # The device takes only its own key: the replaced one is now refused, so the replacement is the one in use.
    assert keyed_status() == 401
    # Over a web interface the key is the only credential here; an SSH system has no key to replace this way.
    assert manager.post(f"/api/infrastructure/systems/{uuid4()}/secret{at}", json={"token_secret": fresh}).status_code == 404
    # The manager's own Bestand has no such system either: without naming the Bestand nothing is found.
    assert manager.post(f"/api/infrastructure/systems/{system['id']}/secret", json={"token_secret": fresh}).status_code == 404
    assert json.dumps(notices(managing)).count(fresh) == 0


def test_who_manages_a_bestand_brings_only_their_own_rights():
    # An administrator shares her Bestand; the manager is none. The administrator's exception for SSH targets stays hers.
    admin, owning = administrator()
    manager, managing = named("Bo Bauer")
    assert admin.post(SHARES, json=dict(email=managing["email"], role="manage")).status_code == 200
    at = f"?owner={owning['id']}"
    refused = manager.post("/api/infrastructure/accesses" + at, json=dict(hostname="10.255.255.1", port=22, user="lumen"))
    assert refused.status_code == 403 and "nicht freigegeben" in refused.text, refused.text
    page = manager.get("/api/infrastructure" + at).json()
    assert page["admin"] is False and page["ranges"] == [] and page["bestand"]["role"] == "manage"
    # Entering and removing systems stays with the person the Bestand belongs to.
    assert manager.post("/api/infrastructure/systems" + at, json=dict(service_id=str(uuid4()), name="x", kind="server", location="")).status_code == 403


def test_a_yes_reaches_a_system_by_the_right_of_the_person_the_bestand_belongs_to(monkeypatch, target, rust_server, tmp_path):
    # An administrator entered her system by her own right; no target is approved for everyone. Bo, no administrator, says yes
    # with „mit Erlaubnis ändern“ and the plan runs there, as her own runs do. (Found on Staging: the yes was refused as „Ziel nicht freigegeben“.)
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    _, saved = enter_ssh(owner, target)
    assert saved.status_code == 200, saved.text
    system = owner.get("/api/infrastructure").json()["systems"][0]
    owner.post("/api/documents", json=dict(kind="note", title="Wartung", collection=system["collection"], ai_allowed=True, body=sectioned(
        f"Zweck: Wartung.\n\n- liest: `uname -s`\n- ändert: `touch {tmp_path}/<name>`\n", system["name"]))).raise_for_status()
    note = guide(owner.get("/api/infrastructure").json(), "Wartung")
    owner.post("/api/infrastructure/guides", json=dict(system_id=system["id"], note_id=note["id"], hash=note["hash"])).raise_for_status()
    assert owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).status_code == 200
    changer, changing = named("Bo Bauer")
    assert owner.post(SHARES, json=dict(email=changing["email"], role="change")).status_code == 200
    at = f"?owner={user['id']}"
    seen = propose_in_task(monkeypatch, changer, system, [(f"touch {tmp_path}/<name>", {"name": "von-bo"})], at=at)
    first = value(seen["results"][0])["id"]
    answer = changer.post(f"/api/infrastructure/proposals/{first}/approve{at}", json={"plan": shown_plan(owner, first)})
    assert answer.status_code == 200, answer.text
    done = settled(owner, first)
    assert (done["state"], done["decided_name"]) == ("completed", "Bo Bauer") and (tmp_path / "von-bo").exists(), done


def test_a_dauerfreigabe_is_given_by_who_manages_and_soll_meldung_and_wunsch_by_who_may_change(monkeypatch, target, rust_server, tmp_path):
    from test_infrastructure_standing import STANDING, content, maintenance, now_window, standing, systems, task_for
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    (eins,) = systems(owner, target, "eins")
    task_for(owner, "Wartung", maintenance(tmp_path)["text"], [eins])
    reader, reading = named("Ali Demir")
    changer, changing = named("Bo Bauer")
    manager, managing = named("Mo Meier")
    for person, role in ((reading, "read"), (changing, "change"), (managing, "manage")):
        assert owner.post(SHARES, json=dict(email=person["email"], role=role)).status_code == 200
    at = f"?owner={user['id']}"

    # A Dauerfreigabe is a yes in advance for many runs: only who manages gives it, and it carries their name.
    body = dict(guide="Wartung", content=content(owner, "Wartung", [eins]), read=True, valid_days=90, most=1, **now_window())
    assert [client.post(STANDING + at, json=body).status_code for client in (reader, changer)] == [403, 403]
    assert manager.post(STANDING, json=body).status_code == 409           # without the Bestand named: their own, where it is not
    made = manager.post(STANDING + at, json=body)
    assert made.status_code == 200, made.text
    held = standing(owner, "Wartung")
    assert (held["id"], held["granted_name"]) == (made.json()["id"], "Mo Meier")
    with connection() as db:
        assert db.execute("SELECT granted_by FROM infrastructure_standing WHERE id=%s", (held["id"],)).fetchone()["granted_by"] == managing["id"]
    # A yes in advance does not outlive the role: when Mo no longer manages, Mo's Dauerfreigabe rests and what Mo allowed
    # „Ohne Rückfrage“ is withdrawn; who manages takes the Dauerfreigabe up again and vouches for it from then on.
    with connection() as db:
        db.execute("INSERT INTO infrastructure_allowances(id,user_id,system_id,note_id,hash,guide,line,granted_name,granted_by) "
                   "VALUES(%s,%s,%s,%s,'h','Wartung','true','Mo Meier',%s)", (str(uuid4()), user["id"], eins["id"], str(uuid4()), managing["id"]))
    assert owner.post(SHARES, json=dict(email=managing["email"], role="change")).status_code == 200
    rested = standing(owner, "Wartung")
    assert rested["state"] == "resting" and "verwaltet den Bestand nicht mehr" in rested["resting_detail"]
    assert owner.get("/api/infrastructure").json()["systems"][0]["without_asking"] == []
    assert manager.post(f"{STANDING}/{held['id']}/resume{at}").status_code == 403
    assert owner.post(SHARES, json=dict(email=managing["email"], role="manage")).status_code == 200
    assert standing(owner, "Wartung")["state"] == "resting"
    assert owner.post(f"{STANDING}/{held['id']}/resume").status_code == 200
    with connection() as db:
        assert db.execute("SELECT granted_by FROM infrastructure_standing WHERE id=%s", (held["id"],)).fetchone()["granted_by"] == user["id"]
    # Taken back the same way; the page names who did.
    assert [client.delete(f"{STANDING}/{held['id']}{at}").status_code for client in (reader, changer)] == [403, 403]
    assert changer.post(f"{STANDING}/{held['id']}/resume{at}").status_code == 403
    assert manager.delete(f"{STANDING}/{held['id']}{at}").status_code == 200
    gone = next(row for row in owner.get("/api/infrastructure").json()["standing"] if row["id"] == held["id"])
    assert (gone["state"], gone["revoked_name"]) == ("revoked", "Mo Meier")

    # „Weckt dich“ is a setting of the Bestand: who manages sets it, and it wakes the person the Bestand belongs to.
    wake = f"/api/infrastructure/systems/{eins['id']}/wake{at}"
    assert [client.post(wake, json={"wake": True}).status_code for client in (reader, changer, manager)] == [403, 403, 200]
    assert owner.get("/api/infrastructure").json()["systems"][0]["wake"] is True

    # The changer can see their own proposed Soll. A Wunsch quotes the owner's mail and names its sender.
    from test_tool_rights import infrastructure_task
    proposal = infrastructure_task(user, initiator_id=changing["id"])
    soll, meldung, wunsch = (str(uuid4()) for _ in range(3))
    with connection() as db:
        db.execute("INSERT INTO infrastructure_desired(id,user_id,task_id,kind,name,points,state) VALUES(%s,%s,%s,'server','Linux-Server',%s,'proposed')",
                   (soll, user["id"], proposal["id"], json.dumps(["Anmeldung nur mit Schlüssel"])))
        db.execute("INSERT INTO infrastructure_advisories(id,user_id,url,source,read,title,body,severity,affects) "
                   "VALUES(%s,%s,'https://vendor.example/a1','Hersteller',now(),'Lücke in 1.0','Text','important','1.0')", (meldung, user["id"]))
        db.execute("INSERT INTO infrastructure_wishes(id,user_id,via,quote,what,asked) VALUES(%s,%s,'conversation','Bitte neu starten','Neustart',now())",
                   (wunsch, user["id"]))
    seen = reader.get("/api/infrastructure" + at).json()
    assert seen["desired"] == seen["wishes"] == [] and "Bitte neu starten" not in json.dumps(seen)
    changed = changer.get("/api/infrastructure" + at).json()
    assert (changed["desired"][0]["id"], changed["wishes"][0]["id"]) == (soll, wunsch)
    confirm = dict(name="Linux-Server", points=["Anmeldung nur mit Schlüssel"])
    decisions = ((f"/api/infrastructure/desired/{soll}", confirm), (f"/api/infrastructure/advisories/{meldung}/dismiss", None),
                 (f"/api/infrastructure/wishes/{wunsch}/decline", None))
    for path, sent in decisions:
        assert reader.post(path + at, json=sent).status_code == 403, path
        assert changer.post(path, json=sent).status_code == 404, path      # their own Bestand has none
        assert changer.post(path + at, json=sent).status_code == 200, path
    assert reader.delete(f"/api/infrastructure/desired/{soll}{at}").status_code == 403
    shown = owner.get("/api/infrastructure").json()
    assert (shown["desired"][0]["state"], shown["wishes"][0]["state"]) == ("confirmed", "declined")
    with connection() as db:
        assert db.execute("SELECT dismissed FROM infrastructure_advisories WHERE id=%s", (meldung,)).fetchone()["dismissed"]


def test_who_may_change_starts_the_buttons_and_asks_and_their_run_has_nothing_private_of_the_owners(monkeypatch, target, rust_server):
    """The run of someone who looks after a Bestand is the owner's, begun by that person: it works at the Bestand, finds and opens no
    other conversation of the owner and teaches the owner nothing."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    owner.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    assert enter_ssh(owner, target)[1].status_code == 200
    system = owner.get("/api/infrastructure").json()["systems"][0]
    changer, changing = named("Bo Bauer")
    reader, reading = named("Ali Demir")
    for person, role in ((changing, "change"), (reading, "read")):
        assert owner.post(SHARES, json=dict(email=person["email"], role=role)).status_code == 200
    at = f"?owner={user['id']}"
    settings = owner.get("/api/memory/preferences").json()
    owner.put("/api/memory/preferences", json=dict(settings, enabled=True, learn=True)).raise_for_status()
    with connection() as db:
        native_worker.apply_schema(db)

    def taught(task):
        with connection() as db:
            return db.execute("SELECT count(*) n FROM procrastinate_jobs WHERE task_name='lumen.memory.learn' AND args->>'task_id'=%s", (str(task["id"]),)).fetchone()["n"]

    def finished(answer, respond):
        assert answer.status_code == 200, answer.text
        monkeypatch.setattr(native_worker, "respond", respond)
        _, task = run(answer.json()["id"])
        assert task["state"] == "completed", task["error"]
        return task

    def record(task, context, check, progress):
        value(call(task["_native"], "lumen_infrastructure_record", dict(kind="finding", area="compute", aspect="security", severity="important",
                                                                       title="Veraltete Fassung", text="Fassung 1.0.", system_id=system["id"]), 1))
        check()
        return "Der Code der Tür ist Zitronenfalter."

    private = finished(start(owner, "ask", prompt="Merke dir Zitronenfalter."), record)
    assert taught(private) == 0
    finding, = owner.get("/api/infrastructure").json()["findings"]

    def asking(client, **fields):
        return client.post("/api/infrastructure/tasks" + at, json=dict(kind="ask", idempotency_key=str(uuid4()), **fields))

    def pressed(client):
        return [order(client, "bestand-einlesen", [system["id"]], at), order(client, "alle-patchen", [system["id"]], at),
                order(client, "befund-beheben", [system["id"]], at, finding=finding["id"])]

    assert [answer.status_code for answer in (*pressed(reader), asking(reader, prompt="Wie steht es?"))] == [403] * 4

    def quiet(task, context, check, progress):
        check()
        return "Gelesen."

    buttons = pressed(changer)
    assert buttons[-1].status_code == 404  # the finding came from the owner’s private run
    for answer in buttons[:-1]:
        assert answer.status_code == 200, answer.text
        assert (answer.json()["kind"], answer.json()["state"]) == ("assistant", "queued") and "prompt" not in answer.json()
        task = finished(answer, quiet)
        assert (task["actor_id"], task["initiator_id"], task["watched"]) == (user["id"], changing["id"], False)

    seen = {}

    def look(task, context, check, progress):
        native = task["_native"]
        seen["names"] = offered(native)
        seen["system"] = task["_system"]
        read = lambda number, **arguments: call(native, "lumen_conversation_read", arguments, number)  # noqa: E731
        seen["search"] = refusal(read(20, view="search", query="Zitronenfalter"))
        seen["other"] = refusal(read(21, view="turns", conversation=str(private["conversation_id"])))
        value(read(22, view="turns"))
        check()
        return "Alles läuft."

    asked = finished(asking(changer, prompt="Wie steht es?"), look)
    assert "durchsucht und öffnet keine anderen Gespräche" in seen["search"] and "durchsucht und öffnet keine anderen Gespräche" in seen["other"]
    assert {"lumen_infrastructure_read", "lumen_notes_create", "lumen_notes_read", "lumen_notes_propose_edit"} <= seen["names"]
    assert not seen["names"] & {"lumen_inbox_search", "lumen_notes_search", "lumen_memory_list"}
    assert "lumen_memory_propose" not in seen["names"]
    assert "save lasting facts, preferences and decisions" not in seen["system"]
    assert asked["engine_trace"]["foreign"] is True and asked["engine_trace"]["words"] == ""
    assert (asked["initiator_id"], asked["watched"], taught(asked)) == (changing["id"], True, 0)
    followed = changer.get(f"/api/infrastructure/runs/{asked['id']}{at}")
    assert (followed.json()["state"], followed.json()["result"]) == ("completed", "Alles läuft."), followed.text
    # A further question continues their own conversation, never one of the owner's.
    again = finished(asking(changer, prompt="Und warum?", parent_id=str(asked["id"])), quiet)
    assert (again["conversation_id"], taught(again)) == (asked["conversation_id"], 0)
    assert asking(changer, prompt="Und dort?", parent_id=str(private["id"])).status_code == 404


def test_who_may_change_has_a_task_drafted_in_the_owners_account_and_nothing_but_a_person_releases_it(monkeypatch, target, rust_server):
    """09.12.2026: a Mitbetreuerin with „mit Erlaubnis ändern“ or „verwalten“ may have a task drafted. The run is the owner's, so is the note: it is made in
    the owner's account, in the collection of the app, and the run reads and writes nowhere else of the owner's. A draft holds nothing; no tool
    releases it, and „mit Erlaubnis ändern“ has no release in the app either."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    assert enter_ssh(owner, target)[1].status_code == 200
    system = owner.get("/api/infrastructure").json()["systems"][0]
    changer, changing = named("Bo Bauer")
    reader, reading = named("Ali Demir")
    stranger, _ = named("Fremd")
    assert owner.post(SHARES, json=dict(email=changing["email"], role="change")).status_code == 200
    assert owner.post(SHARES, json=dict(email=reading["email"], role="read")).status_code == 200
    at = f"?owner={user['id']}"
    private = owner.post("/api/documents", json=dict(kind="note", title="Privat", body="Zitronenfalter", ai_allowed=True)).json()
    profile = next(row for row in owner.get("/api/infrastructure").json()["systems"][0]["notes"] if row["kind"] == "profile")
    steckbrief = owner.get("/api/documents/" + profile["id"]).json()

    def asking(client, name, systems=None):
        return client.post("/api/infrastructure/tasks" + at, json=dict(kind="draft", prompt=name, systems=systems or [system["id"]], idempotency_key=str(uuid4())))

    def drafting(name, seen, edit):
        def respond(task, context, check, progress):
            native = task["_native"]
            seen["names"] = offered(native)
            lines = f"Zweck: {name}.\n\n- liest: `uname -s`\n- ändert: `touch /tmp/{name}`\n"
            seen["created"] = value(call(native, "lumen_notes_create", dict(title=name, body=sectioned(lines, system["name"]), collection=system["collection"]), 20))
            seen["elsewhere"] = refusal(call(native, "lumen_notes_create", dict(title="X", body="Y", collection="Privat"), 21))
            seen["read_draft"] = value(call(native, "lumen_notes_read", {"id": seen["created"]["id"]}, 22))
            seen["read_private"] = refusal(call(native, "lumen_notes_read", {"id": private["id"]}, 23))
            if edit:
                seen["edit"] = value(call(native, "lumen_notes_propose_edit", dict(id=profile["id"], revision=steckbrief["revision"], title=steckbrief["title"],
                                                                                  body=steckbrief["body"] + f"\nGesehen von {name}.", reason="Synthetic reason."), 24))
                seen["edit_private"] = refusal(call(native, "lumen_notes_propose_edit", dict(id=private["id"], revision=private["revision"], title="Privat", body="x", reason="r"), 25))
            check()
            return "Entworfen."
        return respond

    def drafted(name, edit=False):
        """The draft run of Bo, who looks after the Bestand, to its end; what the run saw and tried."""
        answer = asking(changer, name)
        assert answer.status_code == 200, answer.text
        seen = {}
        monkeypatch.setattr(native_worker, "respond", drafting(name, seen, edit))
        _, task = run(answer.json()["id"])
        assert task["state"] == "completed", task["error"]
        assert [str(task[key]) for key in ("actor_id", "initiator_id")] == [str(user["id"]), str(changing["id"])]
        return seen, task

    # Without a role there is no Bestand, with „lesen“ no run of any kind.
    assert asking(stranger, "Fremd").status_code == 404 and asking(reader, "Lesen").status_code == 403

    # „mit Erlaubnis ändern“: the draft is made, in the owner's account and her collection, and the run reaches nothing else of hers.
    seen, task = drafted("Wartung", edit=True)
    assert {"lumen_notes_create", "lumen_notes_read", "lumen_notes_propose_edit"} <= seen["names"]
    assert not seen["names"] & {"lumen_notes_search", "lumen_inbox_search", "lumen_memory_list", "lumen_memory_propose"}
    assert seen["created"]["created"] is True and "Sammlung eines eingetragenen Systems" in seen["elsewhere"]
    assert seen["read_draft"]["title"] == "Wartung" and "liest Notizen nur in der Sammlung" in seen["read_private"]
    assert "Sammlung eines eingetragenen Systems" in seen["edit_private"]
    page = owner.get("/api/infrastructure").json()
    draft = guide(page, "Wartung")
    assert (draft["id"], draft["state"], draft["drafted"]) == (seen["created"]["id"], "draft", True)
    assert owner.get("/api/documents/" + draft["id"]).status_code == 200 and changer.get("/api/documents/" + draft["id"]).status_code in (403, 404)
    with connection() as db:
        edits = db.execute("SELECT author_id,document_id FROM proposals WHERE task_id=%s", (task["id"],)).fetchall()
    assert [(str(row["author_id"]), str(row["document_id"])) for row in edits] == [(str(user["id"]), profile["id"])] and seen["edit"]
    # Nothing was released by the run, and the Mitbetreuerin has no release in the app: only a person who manages, or the owner, gives it.
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM infrastructure_guides WHERE note_id=%s", (draft["id"],)).fetchone()["n"] == 0
    release = lambda client, at_: client.post("/api/infrastructure/guides" + at_, json=dict(system_id=system["id"], note_id=draft["id"], hash=draft["hash"]))  # noqa: E731
    assert [release(client, at).status_code for client in (reader, changer)] == [403, 403] and release(stranger, at).status_code == 404
    assert release(owner, "").status_code == 200
    assert guide(owner.get("/api/infrastructure").json(), "Wartung")["state"] == "approved"

    # „verwalten“ drafts the same way.
    assert owner.post(SHARES, json=dict(email=changing["email"], role="manage")).status_code == 200
    seen, task = drafted("Aufraeumen")
    assert seen["created"]["created"] is True and guide(owner.get("/api/infrastructure").json(), "Aufraeumen")["state"] == "draft"

    # The run of the owner herself reads as in any run: her own note outside the collection too.
    mine = {}

    def own(task, context, check, progress):
        mine["read"] = value(call(task["_native"], "lumen_notes_read", {"id": private["id"]}, 20))
        check()
        return "Gelesen."

    monkeypatch.setattr(native_worker, "respond", own)
    started = owner.post("/api/infrastructure/tasks", json=dict(kind="ask", prompt="Lies.", idempotency_key=str(uuid4())))
    assert started.status_code == 200, started.text
    _, task = run(started.json()["id"])
    assert task["state"] == "completed" and mine["read"]["body"] == "Zitronenfalter", task["error"]

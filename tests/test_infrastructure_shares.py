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
from test_infrastructure import (ORIGINS, SECRET, administrator, call, device as device, enter_api, enter_ssh, follow_up, guide,  # noqa: F401
                                 connect, order, peer as peer, propose_in_task, refusal, run, sectioned, settled, shown_plan,
                                 target as target, value)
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
        step, task = run(follow_up(owner, "Lies den Stand.").json()["id"])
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
    # Who owns the system learns who replaced its access, once per replacement; her own and a refused one tell nothing.
    told = lambda: [row for row in notices(user) if row["source_key"].startswith("infrastructure-key:")]
    (notice,) = told()
    assert (notice["kind"], notice["body"]) == ("result", "Bo Bauer hat den Zugang von „mit-kopfzeile“ ersetzt.")
    assert notice["origin"] == {"kind": "infrastructure", "id": system["id"]} and not notice["resolved"]
    assert manager.post(f"/api/infrastructure/systems/{system['id']}/secret{at}", json={"token_secret": fresh}).status_code == 200
    assert len(told()) == 2
    for mine in ("", at):
        assert owner.post(f"/api/infrastructure/systems/{system['id']}/secret{mine}", json={"token_secret": fresh}).status_code == 200
    assert len(told()) == 2 and [row for row in notices(managing) if row["source_key"].startswith("infrastructure-key:")] == []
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

    private = finished(order(owner, "system-pruefen", [system["id"]]), record)
    assert taught(private) == 0
    finding, = owner.get("/api/infrastructure").json()["findings"]

    def pressed(client):
        return [order(client, "bestand-einlesen", [system["id"]], at), order(client, "alle-patchen", [system["id"]], at),
                order(client, "befund-beheben", [system["id"]], at, finding=finding["id"])]

    assert [answer.status_code for answer in pressed(reader)] == [403] * 3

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

    asked = finished(order(changer, "system-pruefen", [system["id"]], at), look)
    assert "durchsucht und öffnet keine anderen Gespräche" in seen["search"] and "durchsucht und öffnet keine anderen Gespräche" in seen["other"]
    assert {"lumen_infrastructure_read", "lumen_notes_create", "lumen_notes_read", "lumen_notes_propose_edit"} <= seen["names"]
    assert not seen["names"] & {"lumen_inbox_search", "lumen_notes_search", "lumen_memory_list"}
    assert "lumen_memory_propose" not in seen["names"]
    assert "save lasting facts, preferences and decisions" not in seen["system"]
    assert asked["engine_trace"]["words"] == ""
    assert (asked["initiator_id"], asked["watched"], taught(asked)) == (changing["id"], False, 0)
    followed = changer.get(f"/api/infrastructure/runs/{asked['id']}{at}")
    assert (followed.json()["state"], followed.json()["result"]) == ("completed", "Alles läuft."), followed.text
    # A question typed on that run is no turn of hers: the conversation is the owner's.
    follow = changer.post("/api/tasks", json=dict(prompt="Und warum?", parent_id=str(asked["id"]), idempotency_key=str(uuid4())))
    assert follow.status_code == 404, follow.text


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
        return order(client, "aufgabe-entwerfen", systems or [system["id"]], at, prompt=name)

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
    # Her typed name stays outside content for the owner; a ready-made task has nothing of hers in it.
    typed, ready = asking(changer, "Sicherung"), order(changer, "entwerfen-morning", [system["id"]], at)
    assert typed.status_code == ready.status_code == 200, (typed.text, ready.text)
    with connection() as db:
        said = [db.execute("SELECT engine_trace FROM tasks WHERE id=%s", (answer.json()["id"],)).fetchone()["engine_trace"] for answer in (typed, ready)]
    assert (said[0]["foreign"], said[0]["words"]) == (True, "")
    assert ("foreign" not in said[1], said[1]["words"]) == (True, "")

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
    started = follow_up(owner, "Lies.")
    assert started.status_code == 200, started.text
    _, task = run(started.json()["id"])
    assert task["state"] == "completed" and mine["read"]["body"] == "Zitronenfalter", task["error"]


def test_the_owner_learns_who_replaced_the_ssh_access_of_her_system(target):
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    _, saved = enter_ssh(owner, target)
    assert saved.status_code == 200, saved.text
    system = owner.get("/api/infrastructure").json()["systems"][0]
    manager, managing = named("Bo Bauer")
    assert owner.post(SHARES, json=dict(email=managing["email"], role="manage")).status_code == 200
    access = f"/api/infrastructure/systems/{system['id']}/access"
    address = dict(step="address", hostname=target.host, port=target.port, user=target.user)

    def replace(client, at):
        made = client.post(access + at, json=address).json()
        return client.post(access + at, json=dict(step="confirm", access=made["pending"], fingerprint=made["fingerprint"]))

    told = lambda who: [row["body"] for row in notices(who) if row["source_key"].startswith("infrastructure-key:")]
    taken = replace(manager, f"?owner={user['id']}")
    assert taken.status_code == 200, taken.text
    assert told(user) == [f"Bo Bauer hat den Zugang von „{system['name']}“ ersetzt."]
    # Her own new access tells nothing, and nobody else is told.
    assert replace(owner, "").status_code == 200
    assert len(told(user)) == 1 and told(managing) == []


def test_a_question_about_a_shared_bestand_reads_it_with_bestand_and_only_reads(monkeypatch, target, rust_server):
    """A question is the person's own ordinary task. `lumen_infrastructure_read` with `bestand` reads the Bestand someone
    shares with her, as their page shows it to her role; every other tool stays in her own, and after the reading, also a
    failed one, the run is in her own again."""
    from test_content_origin import foreign_after

    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    assert enter_ssh(owner, target)[1].status_code == 200
    system = owner.get("/api/infrastructure").json()["systems"][0]
    manager, managing = named("Bo Bauer")
    changer, changing = named("Cem Can")
    reader, reading = named("Ali Demir")
    stranger, _ = named("Fremd")
    for person, role in ((managing, "manage"), (changing, "change"), (reading, "read")):
        assert owner.post(SHARES, json=dict(email=person["email"], role=role)).status_code == 200
    at = f"?owner={user['id']}"

    def finding(client, title, at=""):
        """A check of the app's button that records one finding of this title."""
        def respond(task, context, check, progress):
            value(call(task["_native"], "lumen_infrastructure_record", dict(kind="finding", area="compute", aspect="stability", severity="notice",
                                                                              title=title, text="Synthetic.", system_id=system["id"]), 20))
            check()
            return "Notiert."

        monkeypatch.setattr(native_worker, "respond", respond)
        answer = order(client, "system-pruefen", [system["id"]], at)
        assert answer.status_code == 200, answer.text
        assert run(answer.json()["id"])[1]["state"] == "completed"

    finding(owner, "Vom Eigentümer")
    finding(changer, "Von Cem", at)

    def asked(client, calls, watched=True):
        """A question typed outside any app conversation, the tool calls Lumen makes for it, and how it ended."""
        made = client.post("/api/tasks", json=dict(prompt="Wie steht es?", idempotency_key=str(uuid4())))
        assert made.status_code == 200, made.text
        identity = made.json()["id"]
        if not watched:
            # As a routine or a subtask runs: nobody watches.
            with connection() as db:
                db.execute("UPDATE tasks SET watched=false WHERE id=%s", (identity,))
        seen = {}

        def respond(task, context, check, progress):
            native = task["_native"]
            seen["names"] = offered(native)
            seen["results"] = [call(native, name, arguments, 30 + number) for number, (name, arguments) in enumerate(calls)]
            check()
            return "Gelesen."

        monkeypatch.setattr(native_worker, "respond", respond)
        task = run(identity)[1]
        assert task["state"] == "completed", task["error"]
        return seen, task

    def state_of_owner():
        page = owner.get("/api/infrastructure").json()
        return [(key, page[key]) for key in ("systems", "findings", "proposals", "plans", "desired", "metrics", "thresholds", "objects", "incidents")]

    # An open Störfall of the owner's, so that a refusal below is about hers and not about one that does not exist.
    with connection() as db:
        incident = db.execute("INSERT INTO infrastructure_incidents(id,user_id,title,systems,urgency) VALUES(%s,%s,'Platte voll',%s,'important') RETURNING id",
                              (uuid4(), user["id"], [system["id"]])).fetchone()["id"]
    before = state_of_owner()
    shared = {"bestand": str(user["id"])}
    touch = dict(system_id=system["id"], command="uname -s")
    note = next(row for row in system["notes"] if row["kind"] == "profile")
    # „verwalten“: everything the page shows, though she has no system of her own. Every other tool stays in her own
    # account, also between and after the readings, and also after a reading that failed.
    calls = [("lumen_infrastructure_read", dict(shared, system=system["id"])), ("lumen_infrastructure_read", {}),
             ("lumen_infrastructure_read", dict(shared, metrics=str(uuid4()))), ("lumen_infrastructure_read", {}),
             ("lumen_notes_read", {"id": note["id"]}), ("lumen_infrastructure_run", touch),
             ("lumen_infrastructure_record", dict(kind="fact", area="compute", title="Fremd", text="x", system_id=system["id"])),
             ("lumen_infrastructure_propose", dict(system_id=system["id"], command="uname -s", reason="x")),
             ("lumen_notes_create", dict(title="Eigene", body="x")),
             ("lumen_infrastructure_inventory", dict(system_id=system["id"], items=[dict(name="Fremd", kind="VM", area="compute")])),
             ("lumen_infrastructure_measure", dict(metrics=[dict(systems=[system["id"]], name="Fremd", unit="%", command="uname -s")])),
             ("lumen_infrastructure_plan", dict(system_id=system["id"], area="compute", title="Fremd", summary="x", duration="1 Minute", risk="low",
                                                rollback="x", steps=[dict(kind="reads", title="x")])),
             ("lumen_notes_propose_edit", dict(id=note["id"], revision=1, title=note["title"], body="Fremd")),
             ("lumen_infrastructure_desired", dict(kind="server", name="Fremd", points=["x"])),
             ("lumen_infrastructure_incident", dict(incident=str(incident), entries=[dict(kind="reads", text="x")]))]
    seen, task = asked(manager, calls)
    # Her own tools are hers to use in her own question, and the web.
    assert {"lumen_infrastructure_read", "lumen_notes_search", "lumen_notes_create", "lumen_web_read"} <= seen["names"]
    # Nothing of hers is missing from the offer: what the owner is offered without a system of hers being asked about,
    # she is offered too.
    owners, _ = asked(owner, [])
    assert {name for name in owners["names"] - seen["names"] if not name.startswith("lumen_infrastructure_")} == set()
    # Every change aimed at the owner's systems is refused, her Störfall is not even found. A Soll lands in her own
    # Bestand (the owner's is compared below).
    for result in seen["results"][9:13]:
        refusal(result)
    assert "nicht gefunden" in refusal(seen["results"][14])
    theirs = value(seen["results"][0])
    page = manager.get("/api/infrastructure" + at).json()
    assert [row["name"] for row in theirs["systems"]] == [system["name"]] == [row["name"] for row in page["systems"]]
    assert theirs["systems"][0]["notes"] == page["systems"][0]["notes"]
    assert sorted(row["title"] for row in theirs["findings"]) == ["Vom Eigentümer", "Von Cem"]
    assert value(seen["results"][1])["systems"] == value(seen["results"][3])["systems"] == []
    for result in seen["results"][2], *seen["results"][4:8]:
        refusal(result)
    # What she read is outside content: her own note waits for „erlauben“, a step of her own account.
    held = value(seen["results"][8])
    assert held["done"] is False
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='Eigene'").fetchone()["n"] == 0
        assert db.execute("SELECT user_id,state FROM acts WHERE id=%s", (held["act"],)).fetchone() == dict(user_id=managing["id"], state="proposed")
        assert str(task["actor_id"]) == str(task["initiator_id"]) == str(managing["id"])
        receipts = db.execute("SELECT DISTINCT actor_id FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)).fetchall()
    assert [row["actor_id"] for row in receipts] == [managing["id"]] and foreign_after(task)
    assert state_of_owner() == before

    # „mit Erlaubnis ändern“: only what her own runs recorded, and nothing to do there either.
    seen, _ = asked(changer, calls)
    assert [row["title"] for row in value(seen["results"][0])["findings"]] == ["Von Cem"]
    assert value(seen["results"][1])["systems"] == value(seen["results"][3])["systems"] == []
    for result in seen["results"][2], *seen["results"][4:8], *seen["results"][9:13], seen["results"][14]:
        refusal(result)
    assert value(seen["results"][8])["done"] is False and state_of_owner() == before

    # „lesen“: nothing of theirs, in no tool.
    seen, _ = asked(reader, calls)
    for result in seen["results"][0], seen["results"][2], *seen["results"][4:8], *seen["results"][9:13], seen["results"][14]:
        refusal(result)
    assert state_of_owner() == before

    # Nobody else and no other run: „lesen“, no share, unwatched, the owner naming herself.
    for client, watched in ((reader, True), (stranger, True), (manager, False), (owner, True)):
        seen, _ = asked(client, [("lumen_infrastructure_read", shared), ("lumen_infrastructure_read", {})], watched)
        assert system["name"] not in refusal(seen["results"][0])
    # Nor a paired computer, which has no task.
    import paired_mcp as mcp
    from fastapi import HTTPException

    device = manager.post("/api/devices", json={"name": "Agent", "capabilities": ["tasks", "services"]}).json()
    token = mcp.caller.set(mcp.token_user(device["token"]))
    try:
        assert mcp.lumen_server_read("lumen_infrastructure_read")["result"]["systems"] == []
        with pytest.raises(HTTPException):
            mcp.lumen_server_read("lumen_infrastructure_read", shared)
    finally:
        mcp.caller.reset(token)
    # A share taken back: from the next call on.
    assert owner.delete(f"{SHARES}/{managing['id']}").status_code == 200
    seen, _ = asked(manager, [("lumen_infrastructure_read", shared)])
    refusal(seen["results"][0])


def test_the_verlauf_of_a_bestand_holds_its_calls_from_any_conversation_of_its_owner(monkeypatch, target, rust_server):
    """A command the owner's question ran stands in her Verlauf although the conversation is no conversation of the app.
    Nobody she shares with sees her other conversations there, and a reading of a shared Bestand is no entry of the reader's."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    assert enter_ssh(owner, target)[1].status_code == 200
    page = owner.get("/api/infrastructure").json()
    system = page["systems"][0]
    command = next(row["command"] for row in page["intro"]["commands"] if row["kind"] == "reads" and "<" not in row["command"])
    manager, managing = named("Bo Bauer")
    assert owner.post(SHARES, json=dict(email=managing["email"], role="manage")).status_code == 200

    def asked(client, name, arguments):
        made = client.post("/api/tasks", json=dict(prompt="Lies nach.", idempotency_key=str(uuid4())))
        assert made.status_code == 200, made.text

        def respond(task, context, check, progress):
            value(call(task["_native"], name, arguments, 40))
            check()
            return "Gelesen."

        monkeypatch.setattr(native_worker, "respond", respond)
        task = run(made.json()["id"])[1]
        assert task["state"] == "completed", task["error"]

    asked(owner, "lumen_infrastructure_run", dict(system_id=system["id"], command=command))
    log = lambda client, at="": client.get("/api/infrastructure" + at).json()["log"]
    assert [(row["name"], row["command"]) for row in log(owner)] == [("lumen_infrastructure_run", command)]
    assert log(manager, f"?owner={user['id']}") == []
    asked(manager, "lumen_infrastructure_read", {"bestand": str(user["id"])})
    assert log(manager) == []
    # Her own question keeps what it records and shows her plans, as a run of the app does.
    asked(owner, "lumen_infrastructure_record", dict(kind="fact", area="compute", title="Aus dem Gespräch", text="x", system_id=system["id"]))
    asked(owner, "lumen_infrastructure_plan", dict(system_id=system["id"], area="compute", title="Plan aus dem Gespräch", summary="x",
                                                   duration="1 Minute", risk="low", rollback="x", steps=[dict(kind="reads", title="x")]))
    shown = owner.get("/api/infrastructure").json()
    assert [row["title"] for row in shown["findings"]] == ["Aus dem Gespräch"] and [row["title"] for row in shown["plans"]] == ["Plan aus dem Gespräch"]


def test_the_stored_reading_of_a_shared_bestand_opens_only_while_it_may_be_read(monkeypatch, target, rust_server):
    """What a question read with `bestand` is judged again, as the reading itself, every time it is opened later, also at
    one remove. The turn after her „erlauben“ goes on as before, and what Lumen answered stays."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    assert enter_ssh(owner, target)[1].status_code == 200
    manager, managing = named("Bo Bauer")
    shared = {"bestand": str(user["id"])}

    def role(name):
        assert owner.post(SHARES, json=dict(email=managing["email"], role=name)).status_code == 200

    def question(prompt, parent=None):
        made = manager.post("/api/tasks", json=dict(prompt=prompt, idempotency_key=str(uuid4()), **({"parent_id": parent} if parent else {})))
        assert made.status_code == 200, made.text
        return made.json()["id"]

    def ran(identity, act=lambda native: None):
        """The queued run `identity` to its end; `act` makes its tool calls."""
        def respond(task, context, check, progress):
            act(task["_native"])
            check()
            return "Im Bestand steht ein System."

        monkeypatch.setattr(native_worker, "respond", respond)
        return run(identity)[1]

    def receipt(task, name):
        with connection() as db:
            return str(db.execute("SELECT id FROM assistant_tool_calls WHERE task_id=%s AND name=%s", (task["id"], name)).fetchone()["id"])

    def open_(native, task, call_id):
        return call(native, "lumen_conversation_read", dict(view="call", conversation=str(task["conversation_id"]), id=call_id), 7)

    def opens(task, call_id, watched=True):
        """Whether another question of hers gets that receipt of `task`'s conversation; with it the question's run."""
        identity, got = question("Was stand da?"), {}
        if not watched:
            with connection() as db:
                db.execute("UPDATE tasks SET watched=false WHERE id=%s", (identity,))
        later = ran(identity, lambda native: got.update(result=open_(native, task, call_id)))
        assert later["state"] == "completed", later["error"]
        return not got["result"].get("isError"), later

    def read_bestand(native):
        value(call(native, "lumen_infrastructure_read", shared, 1))

    role("manage")
    held, woke = {}, {}

    def read_and_note(native):
        read_bestand(native)
        held.update(value(call(native, "lumen_notes_create", dict(title="Merkzettel", body="x"), 2)))

    first = ran(question("Wie steht es?"), read_and_note)
    assert first["state"] == "completed", first["error"]
    reading = receipt(first, "lumen_infrastructure_read")

    # Her „erlauben“ wakes the conversation with a turn nobody watches: it goes on and opens what it read.
    allowed = manager.post(f"/api/acts/{held['act']}/decision", json={"allow": True})
    assert allowed.status_code == 200 and allowed.json()["state"] == "done", allowed.text
    with connection() as db:
        woken = db.execute("SELECT id,watched FROM tasks WHERE parent_id=%s", (first["id"],)).fetchone()
    assert woken["watched"] is False
    last = ran(woken["id"], lambda native: woke.update(result=open_(native, first, reading)))
    assert last["state"] == "completed", last["error"]
    value(woke["result"])

    # Another run of hers: only one she watches, as for the reading itself. What it opened is judged the same when
    # its own receipt is opened.
    assert not opens(first, reading, watched=False)[0]
    got, second = opens(first, reading)
    assert got
    chained = receipt(second, "lumen_conversation_read")
    assert opens(second, chained)[0]

    # „verwalten“ showed more than „ändern“ does: what was read as manager stays closed to the lower role.
    role("change")
    assert not opens(first, reading)[0] and not opens(second, chained)[0]
    lesser = ran(question("Und jetzt?"), read_bestand)
    assert lesser["state"] == "completed", lesser["error"]
    read_as_changer = receipt(lesser, "lumen_infrastructure_read")
    assert opens(lesser, read_as_changer)[0]
    role("manage")
    assert opens(lesser, read_as_changer)[0] and opens(first, reading)[0]
    # A follow-up that reads nothing itself.
    plain = ran(question("Und die Uhrzeit?", parent=str(last["id"])))

    for end in (lambda: role("read"), lambda: owner.delete(f"{SHARES}/{managing['id']}").raise_for_status()):
        end()
        assert not opens(first, reading)[0]
        assert not opens(second, chained)[0]
        assert not opens(lesser, read_as_changer)[0]

    # What Lumen answered stays hers to see; the conversation that read the Bestand does not go on.
    assert manager.get(f"/api/tasks/{first['id']}").json()["result"] == "Im Bestand steht ein System."
    after = ran(question("Und heute?", parent=str(plain["id"])))
    assert after["state"] == "failed" and after["error"].startswith("Eine Quelle, die Lumen in diesem Gespräch gelesen hat"), after["error"]

    # A later turn of that conversation rests on the reading and closes with it; a run that meets it goes on.
    def read_and_find(native):
        talk = str(plain["conversation_id"])
        assert call(native, "lumen_conversation_read", dict(view="turn", conversation=talk, id=str(plain["id"])), 8).get("isError")
        found = value(call(native, "lumen_conversation_read", dict(view="search", query="Uhrzeit"), 9))["items"]
        assert str(plain["id"]) not in [item.get("id") for item in found], found

    later = ran(question("Was habe ich gefragt?"), read_and_find)
    assert later["state"] == "completed", later["error"]


def test_her_runs_reach_her_other_connections_and_a_co_managers_only_the_bestand(monkeypatch, target, peer, rust_server):
    """A run of the app is offered what every run of its person is: the owner's her connections, a co-manager's none but
    the entered systems."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    changer, changing = named("Bo Bauer")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    assert enter_ssh(owner, target)[1].status_code == 200
    system = owner.get("/api/infrastructure").json()["systems"][0]["id"]
    outside = "m_" + connect(owner, peer["origin"], "Not a system")["id"].replace("-", "")[:12]
    assert owner.post(SHARES, json=dict(email=changing["email"], role="change")).status_code == 200

    def reached(identity):
        seen = {}

        def respond(task, context, check, progress):
            seen["connections"] = set(task["_native"]["remote_mcp"])
            check()
            return "Gelesen."

        monkeypatch.setattr(native_worker, "respond", respond)
        task = run(identity)[1]
        assert task["state"] == "completed", task["error"]
        return seen["connections"]

    assert reached(order(owner, "system-pruefen", [system]).json()["id"]) == {outside}
    assert reached(order(changer, "system-pruefen", [system], f"?owner={user['id']}").json()["id"]) == set()


def test_a_run_the_app_begins_in_a_looked_after_bestand_gets_nothing_personal(monkeypatch, target, peer, rust_server, tmp_path):
    """A Dauerfreigabe's run starts by itself. While nobody looks after the Bestand it has what is the owner's; as soon as
    someone may manage it, and so reads these runs, it has nothing personal of hers, whoever wrote or gave what. It still plans and runs under its
    Dauerfreigabe. What she presses or asks herself stays hers."""
    from test_infrastructure_standing import STANDING, begin, content, maintenance, now_window, systems, task_for
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = named("Ada Owner")
    member, who = named("Ali Demir")
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    settings = owner.get("/api/memory/preferences").json()
    owner.put("/api/memory/preferences", json=dict(settings, enabled=True)).raise_for_status()
    (eins,) = systems(owner, target, "eins")
    work = maintenance(tmp_path)
    task_for(owner, "Wartung", work["text"], [eins])
    outside = "m_" + connect(owner, peer["origin"], "Not a system")["id"].replace("-", "")[:12]
    body = dict(guide="Wartung", content=content(owner, "Wartung", [eins]), read=True, valid_days=90, most=1, **now_window())
    mine = owner.post(STANDING, json=body)
    assert mine.status_code == 200, mine.text
    personal = {"lumen_memory_list", "lumen_inbox_search", "lumen_notes_search", "lumen_drive_search", "lumen_tasks_list", "lumen_subtask"}

    def reached(identity, plan=False, part=False):
        seen = {}

        def respond(task, context, check, progress):
            native = task["_native"]
            if part:
                from test_rust_subtask import names, part_of
                seen["part"] = names(part_of(user, task)) & personal
            seen["tools"] = offered(native) & personal
            seen["connections"] = set(native["remote_mcp"])
            if not part and not seen["tools"]:
                seen["refused"] = [call(native, "lumen_tool_call", dict(name=name, arguments=args), number) for number, (name, args) in
                                   enumerate((("lumen_memory_list", {}), ("lumen_project_read", {"project_id": str(uuid4())})), 2)]
            if plan:
                seen["plan"] = value(call(native, "lumen_infrastructure_propose",
                                          dict(system_id=eins["id"], reason="Wartung im Fenster.", steps=work["plan"]), 1))
            check()
            return "Gelesen."

        monkeypatch.setattr(native_worker, "respond", respond)
        task = run(identity)[1]
        assert task["state"] == "completed", task["error"]
        # Nobody need have started it: the refusal says where the run works, not who began it.
        for answer in seen.get("refused", []):
            text = refusal(answer)
            assert "gemeinsam betreuten Bestand" in text and "Mitglied" not in text, text
        if plan:
            assert seen["plan"]["status"] == "running_under_standing", seen["plan"]
            native_worker.routine_tick()
            assert settled(owner, seen["plan"]["id"])["state"] == "completed"
        return seen["part"] if part else (seen["tools"], seen["connections"])

    hers = (personal, {outside})
    assert reached(begin(mine.json()["id"])) == hers
    # Who may only read or allow sees none of these runs: nothing of hers is taken from them.
    for role in ("read", "change"):
        assert owner.post(SHARES, json=dict(email=who["email"], role=role)).status_code == 200
        assert reached(begin(mine.json()["id"])) == hers, role
    assert owner.post(SHARES, json=dict(email=who["email"], role="manage")).status_code == 200
    started = begin(mine.json()["id"])
    assert reached(started, plan=True) == (set(), set())
    with connection() as db:
        revision = db.execute("SELECT revision FROM tasks WHERE id=%s", (started,)).fetchone()["revision"]
    again = owner.post(f"/api/tasks/{started}/rerun", json=dict(revision=revision, request_id=str(uuid4())))
    assert again.status_code == 200, again.text
    assert reached(again.json()["id"]) == (set(), set())
    # A part of such a run is judged by its run; a part of her own run has what is hers.
    assert reached(begin(mine.json()["id"]), part=True) == set()
    assert reached(order(owner, "system-pruefen", [eins["id"]]).json()["id"], part=True)
    assert reached(order(owner, "system-pruefen", [eins["id"]]).json()["id"]) == hers
    assert reached(follow_up(owner, "Und jetzt?", parent_id=started).json()["id"]) == hers

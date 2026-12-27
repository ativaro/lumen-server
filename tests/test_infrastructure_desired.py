"""Infrastructure app, block 2f: a Soll Lumen proposes and the owner confirms is compared in every check, a point that does
not hold becomes a finding, and a reading that changed while no plan of Lumen ran is a change that did not come from Lumen;
a Herstellermeldung fits only a system at which this conversation read the version, and preparing its update is one run
whose plans each need their own yes.

The systems are throw-away sshd instances of tests/test_infrastructure.py; the model is scripted."""
import json
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
from database import connection
from test_auth import account
from test_infrastructure import (administrator, account_as, call, enter_ssh, examine, guide, judged, order, refusal, run, sectioned, start,
                                 target as target, value)  # noqa: F401  (fixture)
from test_infrastructure_metrics import reader_system
from test_infrastructure_read import lean
from test_native_tools import refused as outflow
from test_rust_api import rust_server as rust_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_database")


def checked(monkeypatch, owner, system, act):
    """A check of one system whose scripted model does `act(task)`; what it returns is kept."""
    seen = {}

    def respond(task, context, check, progress):
        seen.update(act(task), context=context)
        value(call(task["_native"], "lumen_infrastructure_record", {"items": judged(system["id"])}, 990))
        check()
        return "Geprüft."

    monkeypatch.setattr(native_worker, "respond", respond)
    step, task = run(examine(owner, system["id"]).json()["id"])
    assert task["state"] == "completed", task["error"]
    return seen


def point(system, n, severity, reading, name="Linux-Server"):
    return dict(kind="finding", aspect="security", area="compute", severity=severity, title=f"Punkt {n}", text="Gelesen.",
                system_id=system["id"], desired=dict(name=name, point=n, reading=reading))


def compared(owner):
    return {row["title"]: row for row in owner.get("/api/infrastructure").json()["findings"] if row.get("desired")}


def test_a_soll_is_confirmed_by_the_owner_and_every_check_tells_a_deviation_and_a_change_not_by_lumen(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    stranger, _ = account()
    account_as(target, tmp_path)
    system = reader_system(owner, target)
    config, clock = tmp_path / "sshd", tmp_path / "zeit"
    config.write_text("PasswordAuthentication no\n")
    clock.write_text("Abweichung 40 s\n")

    # Lumen proposes a Soll for the kind of system; before the owner confirms it, nothing is compared with it.
    def propose(task):
        native = task["_native"]
        return dict(proposed=value(call(native, "lumen_infrastructure_desired", dict(
                        kind="server", name="Server", points=["Anmeldung nur mit Schlüssel", "Uhrzeit stimmt"], reason="Härtung nach der Doku des Herstellers."), 30)),
                    group=refusal(call(native, "lumen_infrastructure_desired", dict(group="Webserver", name="Web", points=["SSH nur intern"]), 31)),
                    twice=refusal(call(native, "lumen_infrastructure_desired", dict(kind="server", name="Server", points=["Uhrzeit stimmt", "uhrzeit stimmt"]), 32)),
                    early=refusal(call(native, "lumen_infrastructure_record", point(system, 1, "ok", "PasswordAuthentication no", "Server"), 33)))

    seen = checked(monkeypatch, owner, system, propose)
    assert seen["proposed"]["proposed"] is True and "Gruppe nicht gefunden" in seen["group"] and seen["twice"]
    assert "kein bestätigtes Soll" in seen["early"]
    (soll,) = owner.get("/api/infrastructure").json()["desired"]
    assert (soll["state"], soll["kind"], soll["systems"], soll["confirmed"]) == ("proposed", "server", [system["id"]], None)
    # Only the owner, in the browser, confirms it; a stranger neither sees it nor confirms it.
    assert stranger.get("/api/infrastructure").json()["desired"] == []
    assert stranger.post(f"/api/infrastructure/desired/{soll['id']}", json=dict(name="X", points=["y"])).status_code == 404
    assert owner.post(f"/api/infrastructure/desired/{soll['id']}", json=dict(name="Linux-Server", points=["a", "A"])).status_code == 422
    confirmed = owner.post(f"/api/infrastructure/desired/{soll['id']}", json=dict(
        name="Linux-Server", points=["Anmeldung nur mit Schlüssel", "Uhrzeit stimmt", "Sicherung läuft täglich"]))
    assert confirmed.status_code == 200, confirmed.text
    (soll,) = owner.get("/api/infrastructure").json()["desired"]
    assert (soll["state"], soll["name"], len(soll["points"])) == ("confirmed", "Linux-Server", 3) and soll["confirmed"]

    def compare(config_reading, config_severity, clock_reading, clock_severity, n, backup="Kein Zugriff auf den Zeitplan"):
        def act(task):
            native = task["_native"]
            value(call(native, "lumen_infrastructure_run", dict(system_id=system["id"], command=f"cat {config}"), n))
            return dict(desired=value(call(native, "lumen_infrastructure_read", dict(system=system["id"]), n + 2))["desired"],
                        recorded=value(call(native, "lumen_infrastructure_record", {"items": [
                point(system, 1, config_severity, config_reading), point(system, 2, clock_severity, clock_reading),
                point(system, 3, "unknown", backup)]}, n + 1)))
        return checked(monkeypatch, owner, system, act)

    # The first check that compares: the run reads the Soll with its points, a point that does not hold is a finding.
    seen = compare("PasswordAuthentication no", "ok", "Abweichung 40 s", "important", 40)
    assert "Sicherung läuft täglich" not in seen["context"]
    assert seen["desired"] == [lean(soll, system["id"])]
    found = compared(owner)
    assert found["Punkt 1"]["desired"]["holds"] == "yes" and found["Punkt 2"]["desired"]["holds"] == "no"
    assert found["Punkt 2"]["severity"] == "important" and found["Punkt 2"]["desired"]["changed_by"] is None

    def ran(line, kind, reason):
        """A plan of Lumen at the system, started now."""
        with connection() as db:
            db.execute("""INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason,state,steps,started,finished)
                SELECT %s,%s,%s,id,%s,repeat('a',64),'',%s,%s,%s,'completed',%s,now(),now() FROM tasks WHERE id=(SELECT task_id FROM infrastructure_tasks WHERE %s=ANY(systems::text[]) ORDER BY task_id LIMIT 1)""",
                       (uuid4(), user["id"], system["id"], uuid4(), line, line, reason, Jsonb([{"kind": kind, "line": line}]), system["id"]))

    # Someone else changes the system: no plan of Lumen changed there (one that only read ran). The deviation says so, and a
    # point that holds again but reads differently is a finding of the server's own.
    ran("cat x", "reads", "Nachsehen.")
    config.write_text("PasswordAuthentication yes\n")
    compare("PasswordAuthentication yes", "important", "Abweichung 0 s", "ok", 50, backup="sicherung.timer aktiv")
    found = compared(owner)
    deviation, change = found["Punkt 1"], found["Geändert, nicht von Lumen: Uhrzeit stimmt"]
    assert (deviation["desired"]["holds"], deviation["desired"]["changed_by"], deviation["desired"]["before"]) == ("no", "other", "PasswordAuthentication no")
    assert deviation["desired"]["before_at"] and deviation["severity"] == "important"
    assert (change["severity"], change["desired"]["holds"], change["desired"]["changed_by"]) == ("notice", "yes", "other")
    assert "Vorher: „Abweichung 40 s“. Jetzt: „Abweichung 0 s“." in change["text"] and "stimmt weiterhin" in change["text"]
    # Lumen could not judge the point, but what it read changed: that is seen too.
    unjudged = found["Geändert, nicht von Lumen: Sicherung läuft täglich"]
    assert (unjudged["severity"], unjudged["desired"]["holds"], unjudged["desired"]["changed_by"]) == ("notice", "unknown", "other")
    assert "ist nach Lumens Urteil unbekannt" in unjudged["text"]
    assert "Punkt 2" not in found or found["Punkt 2"]["desired"]["holds"] == "yes"

    # A plan of Lumen ran at the system since: a changed reading is then Lumen's, and nothing of the server's own follows.
    ran("touch x", "changes", "Zurück auf das Soll.")
    config.write_text("PasswordAuthentication no\n")
    compare("PasswordAuthentication no", "ok", "Abweichung 0 s", "ok", 60, backup="sicherung.timer aktiv")
    found = compared(owner)
    assert found["Punkt 1"]["desired"]["changed_by"] == "lumen" and not any(title.startswith("Geändert") for title in found)
    page = owner.get("/api/infrastructure").json()
    ist = {row["point"]: row for row in page["desired_results"]}
    assert ist["Anmeldung nur mit Schlüssel"]["reading"] == "PasswordAuthentication no" and ist["Sicherung läuft täglich"]["holds"] == "unknown"
    assert stranger.get("/api/infrastructure").json()["desired_results"] == []

    # A Soll no longer holds when the owner removes it; what earlier checks read stays.
    assert stranger.delete(f"/api/infrastructure/desired/{soll['id']}").status_code == 404
    assert owner.delete(f"/api/infrastructure/desired/{soll['id']}").status_code == 200
    page = owner.get("/api/infrastructure").json()
    assert page["desired"] == [] and page["desired_results"]


def test_a_herstellermeldung_fits_only_a_system_whose_version_was_read_and_its_update_needs_a_yes(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    stranger, _ = account()
    systems = []
    for name, shown in (("fw-01", "OPNsense 24.7 (amd64)\n"), ("fw-02", "OPNsense 24.7.3 (amd64)\n")):
        _, saved = enter_ssh(owner, target, name=name)
        assert saved.status_code == 200, saved.text
        version = tmp_path / name
        version.write_text(shown)
        page = owner.get("/api/infrastructure").json()
        index = next(n for n, row in enumerate(page["systems"]) if row["name"] == name)
        system = page["systems"][index]
        owner.post("/api/documents", json=dict(kind="note", title=f"Version {name}", collection=system["collection"], ai_allowed=True, body=sectioned(
            f"Zweck: Version lesen.\n\n- liest: `cat {version}`\n", name))).raise_for_status()
        note = guide(owner.get("/api/infrastructure").json(), f"Version {name}", index)
        owner.post("/api/infrastructure/guides", json=dict(system_id=system["id"], note_id=note["id"], hash=note["hash"])).raise_for_status()
        assert owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).status_code == 200
        systems.append((system, version))
    (one, _), (two, _) = systems
    page_url = "https://vendor.example/security/24-7"

    def act(task):
        native = task["_native"]
        with connection() as db:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,finished)
                SELECT %s,id,data_owner,actor_id,'lumen_web_read',%s,'completed',now() FROM tasks WHERE id=%s""",
                       (uuid4(), json.dumps({"url": page_url}), task["id"]))
        for n, (system, version) in enumerate(systems):
            value(call(native, "lumen_infrastructure_run", dict(system_id=system["id"], command=f"cat {version}"), 40 + n))

        def notice(system, version, n, url=page_url):
            return call(native, "lumen_infrastructure_record", dict(
                kind="advisory", system_id=system["id"], title="Sicherheitslücke in der Firewall-Software 24.7", text="Von außen ausnutzbar.",
                severity="important", advisory=dict(version=version, affects="24.7 bis 24.7.2", fixed="24.7.3"),
                sources=[dict(title="Sicherheitsmeldung", url=url)]), n)
        fits = value(notice(one, "24.7", 50))
        return dict(fits=fits, newer=refusal(notice(two, "24.7", 51)), unread=refusal(notice(one, "24.8", 52)),
                    unsourced=refusal(notice(one, "24.7", 53, "https://vendor.example/other")))

    seen = checked(monkeypatch, owner, one, act)
    # fw-02 runs 24.7.3: the version 24.7 was not read there, so the notice does not fit it.
    assert "nicht gelesen" in seen["newer"] and "nicht gelesen" in seen["unread"] and "lumen_web_read" in seen["unsourced"]
    (advisory,) = owner.get("/api/infrastructure").json()["advisories"]
    assert advisory["id"] == seen["fits"]["ids"][0] and advisory["fixed"] == "24.7.3" and advisory["read"] and advisory["dismissed"] is None
    assert [(row["system_id"], row["version"]) for row in advisory["systems"]] == [(one["id"], "24.7")]
    # Private like the rest of the app.
    assert stranger.get("/api/infrastructure").json()["advisories"] == []
    assert stranger.post(f"/api/infrastructure/advisories/{advisory['id']}/dismiss", json={}).status_code == 404

    # Preparing the update is a button that is only a text (`order`): the notice stands in it by its identifier, the run reads
    # what it says itself (`lumen_infrastructure_read`), and the systems are those the page names. Nothing runs; each plan
    # the run proposes waits for its own yes.
    prepared = order(owner, "meldung-aktualisieren", [one["id"]], finding=advisory["id"])
    assert prepared.status_code == 200, prepared.text
    prompt = prepared.json()["prompt"]
    assert advisory["id"] in prompt and "„fw-01“" in prompt, prompt
    assert "Behoben ab" not in prompt and "Sicherheitslücke" not in prompt and "vendor.example" not in prompt, prompt
    with connection() as db:
        row = db.execute("SELECT systems,standing_id FROM infrastructure_tasks WHERE task_id=%s", (prepared.json()["id"],)).fetchone()
        assert db.execute("SELECT count(*) FROM infrastructure_proposals WHERE user_id=%s", (user["id"],)).fetchone()["count"] == 0
    assert ([str(system) for system in row["systems"]], row["standing_id"]) == ([one["id"]], None)
    # The kind of request is gone; the notice must fit the system named (fw-02 runs 24.7.3), belong to the caller and be named.
    assert start(owner, "advisory", advisory=advisory["id"]).status_code == 422
    assert order(owner, "meldung-aktualisieren", [one["id"]]).status_code == 422
    assert order(owner, "meldung-aktualisieren", [two["id"]], finding=advisory["id"]).status_code == 404
    assert order(owner, "meldung-aktualisieren", [one["id"]], finding=str(uuid4())).status_code == 404
    # A stranger has no system of her own yet: nothing starts for her.
    assert order(stranger, "meldung-aktualisieren", [one["id"]], finding=advisory["id"]).status_code == 409
    # Its run may read the page the notice stems from, which an earlier run read; the text of the button names no other address.
    monkeypatch.setenv("LUMEN_TEST_WEB", "1")
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '5 minutes' WHERE id=%s RETURNING *",
                          (prepared.json()["id"],)).fetchone()
    assert outflow(task, "lumen_web_read", {"url": page_url}) == ""
    assert "Leitplanke Abfluss" in outflow(task, "lumen_web_read", {"url": "https://vendor.example/other?d=geheim"})
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL WHERE id=%s", (task["id"],))

    # The run reads the notice with the tool it already has: its words, what it affects, what fixes it and the version read.
    again = order(owner, "meldung-aktualisieren", [one["id"]], finding=advisory["id"])
    assert again.status_code == 200, again.text
    read_by = {}

    def reads(task, context, check, progress):
        read_by["advisories"] = value(call(task["_native"], "lumen_infrastructure_read", dict(system=one["id"]), 60))["advisories"]
        check()
        return "Aktualisierung vorbereitet."

    monkeypatch.setattr(native_worker, "respond", reads)
    _, finished = run(again.json()["id"])
    assert finished["state"] == "completed", finished["error"]
    read = [row for row in read_by["advisories"] if row["id"] == advisory["id"]]
    assert [(row["text"], row["affects"], row["fixed"], row["url"]) for row in read] == [("Von außen ausnutzbar.", "24.7 bis 24.7.2", "24.7.3", page_url)]
    assert [(row["system_id"], row["version"]) for row in read[0]["systems"]] == [(one["id"], "24.7")]

    # „Betrifft mich nicht“ sets it aside; it stays so.
    assert owner.post(f"/api/infrastructure/advisories/{advisory['id']}/dismiss", json={}).status_code == 200
    (advisory,) = owner.get("/api/infrastructure").json()["advisories"]
    assert advisory["dismissed"]
    assert order(owner, "meldung-aktualisieren", [one["id"]], finding=advisory["id"]).status_code == 404
    # Like a finding, a notice holds until the next completed check of its system.
    checked(monkeypatch, owner, one, lambda task: {})
    assert owner.get("/api/infrastructure").json()["advisories"] == []

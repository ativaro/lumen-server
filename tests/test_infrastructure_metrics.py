"""Infrastructure app, Messwerte: lines the server reads on its own, their condensed history, Schwellen per system and group,
and a breach that tells the owner once and has Lumen propose a plan that waits for the yes.

The systems are throw-away sshd instances of tests/test_infrastructure.py; the clock is the API's own routine tick."""
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

import native_worker
from database import connection
from test_auth import account
from test_infrastructure import (account_as, administrator, call, enter_ssh, examine, guide, refusal, run, sectioned,
                                 target as target, value)  # noqa: F401  (fixture)
from test_rust_api import rust_server as rust_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_database")


def measured(client, name, until, seconds=30):
    """Tick the clock until the Messwert `name` satisfies `until`."""
    deadline = time.monotonic() + seconds
    while True:
        native_worker.routine_tick()
        rows = [row for row in client.get("/api/infrastructure").json()["metrics"] if row["name"] == name]
        if rows and all(until(row) for row in rows):
            return rows
        assert time.monotonic() < deadline, rows
        time.sleep(0.3)


def due_now():
    with connection() as db:
        db.execute("UPDATE infrastructure_metrics SET next_run=now()")


def notices(user):
    with connection() as db:
        return db.execute("SELECT source_key,title,body,kind,attention,resolved,read,push_pending,push_mode,updated,task_id,origin FROM notifications "
                          "WHERE user_id=%s ORDER BY id", (user["id"],)).fetchall()


def reader_system(owner, target, name="lesen-01"):
    """A system whose only access is a Lesezugang; `account_as` must have set up the answers of the account."""
    access = owner.post("/api/infrastructure/accesses", json=dict(hostname=target.host, port=target.port, user=target.user)).json()
    with target.keys.open("a") as keys:
        keys.write(access["public_key"] + "\n")
    saved = owner.post("/api/infrastructure/systems", json=dict(ssh=dict(access=access["id"], fingerprint=access["fingerprint"]),
                                                                reader=True, name=name, kind="server"))
    assert saved.status_code == 200, saved.text
    return next(row for row in owner.get("/api/infrastructure").json()["systems"] if row["name"] == name)


def in_run(monkeypatch, owner, system, act):
    seen = {}

    def respond(task, context, check, progress):
        seen.update(act(task["_native"]))
        check()
        return "Eingerichtet."

    monkeypatch.setattr(native_worker, "respond", respond)
    step, task = run(examine(owner, system["id"]).json()["id"])
    assert task["state"] == "completed", task["error"]
    return seen


def test_a_messwert_is_read_by_the_server_kept_condensed_and_private(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    account_as(target, tmp_path)
    system = reader_system(owner, target)
    disk = tmp_path / "df"
    disk.write_text("Use%\n 86%\n")
    certificate = tmp_path / "cert"
    end = (datetime.now(timezone.utc) + timedelta(days=20)).strftime("%b %d %H:%M:%S %Y GMT")
    certificate.write_text(f"notAfter={end}\n")
    metric = dict(systems=[system["id"]], name="Platte belegt", unit="%", command=f"cat {disk}")

    def act(native):
        return dict(
            set=value(call(native, "lumen_infrastructure_measure", dict(
                metrics=[metric, dict(systems=[system["id"]], name="Zertifikat", unit="Tage", command=f"cat {certificate}",
                                      pick=dict(after="notAfter=", read="until"), every=60)],
                thresholds=[dict(system_id=system["id"], metric="Platte belegt", above=True, value=90, urgency="important",
                                 reason="Wächst 1 % je Woche; der Hersteller rät zu 10 % Reserve.")]), 30)),
            # A state needs the text it looks for; the bounds of a Messwert hold.
            present=refusal(call(native, "lumen_infrastructure_measure", dict(metrics=[{**metric, "pick": {"read": "present"}}]), 31)),
            often=refusal(call(native, "lumen_infrastructure_measure", dict(metrics=[{**metric, "every": 1}]), 32)),
            nobody=refusal(call(native, "lumen_infrastructure_measure", dict(metrics=[{**metric, "systems": [str(uuid4())]}]), 33)))

    seen = in_run(monkeypatch, owner, system, act)
    assert [row["name"] for row in seen["set"]["measured"]] == ["Platte belegt", "Zertifikat"] and seen["set"]["thresholds_proposed"] == 1
    assert seen["set"]["measured"][0]["read"] == "Lesezugang" and seen["present"] and seen["often"] and "nicht gefunden" in seen["nobody"]
    page = owner.get("/api/infrastructure").json()
    (proposed,) = page["thresholds"]
    assert (proposed["state"], proposed["value"], proposed["urgency"]) == ("proposed", 90, "important")
    # A proposed Schwelle does not hold.
    row = next(row for row in page["metrics"] if row["name"] == "Platte belegt")
    assert row["threshold"] is None and row["proposed"]["reason"].startswith("Wächst")

    rows = measured(owner, "Platte belegt", lambda row: (row["last"] or {}).get("value") == 86)
    cert = measured(owner, "Zertifikat", lambda row: (row["last"] or {}).get("value") is not None)[0]
    assert 19.5 <= cert["last"]["value"] <= 20.5
    # Read freely, as a line of the run would be: it stands in the log of no run, and nothing changed.
    disk.write_text("kaputt\n")
    due_now()
    rows = measured(owner, "Platte belegt", lambda row: "keinen Wert" in (row["last"] or {}).get("error", ""))
    assert rows[0]["last"]["value"] == 86 and rows[0]["last"]["misses"] == 1   # the last value stays shown
    # A date comes nearer whether it is read or not: two days after the last reading it is two days less.
    certificate.write_text("kaputt\n")
    with connection() as db:
        db.execute("UPDATE infrastructure_metrics SET next_run=now(),last=jsonb_set(last,'{at}',to_jsonb(%s::text)) WHERE name='Zertifikat'",
                   ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),))
    cert = measured(owner, "Zertifikat", lambda row: "keinen Wert" in (row["last"] or {}).get("error", ""))[0]
    assert 17.5 <= cert["last"]["value"] <= 18.5

    # History: single values for 48 hours, then hours for 30 days, then days for 400; older ones go.
    metric_id = rows[0]["id"]
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    with connection() as db:
        for at, number in [(now - timedelta(hours=72, minutes=10), 40), (now - timedelta(hours=72, minutes=40), 60),
                           (now - timedelta(days=45, minutes=10), 10), (now - timedelta(days=45, minutes=40), 30),
                           (now - timedelta(days=500), 1)]:
            span = "raw" if at > now - timedelta(days=30) else "hour" if at > now - timedelta(days=400) else "day"
            db.execute("INSERT INTO infrastructure_samples(metric_id,user_id,span,at,value,low,high) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                       (metric_id, user["id"], span, at, number, number, number))
    disk.write_text("Use%\n 87%\n")
    due_now()
    measured(owner, "Platte belegt", lambda row: (row["last"] or {}).get("value") == 87)
    with connection() as db:
        kept = db.execute("SELECT span,count(*) AS rows,min(value) AS mean,min(low) AS low,max(high) AS high,sum(count) AS n FROM infrastructure_samples "
                          "WHERE metric_id=%s GROUP BY span ORDER BY span", (metric_id,)).fetchall()
    kept = {row["span"]: (row["rows"], row["mean"], row["low"], row["high"], row["n"]) for row in kept}
    assert kept["raw"][0] == 2                                   # 86 and 87, fresh
    assert kept["hour"] == (1, 50, 40, 60, 2)                    # 40 and 60 three days ago: one hour, mean 50
    assert kept["day"] == (1, 20, 10, 30, 2)                     # 10 and 30 45 days ago: one day; 500 days ago: gone
    history = owner.get(f"/api/infrastructure/systems/{system['id']}/metrics").json()
    disk_row = next(row for row in history["metrics"] if row["name"] == "Platte belegt")
    assert [point[1] for point in disk_row["hours"]][-1] == 86.5 and len(disk_row["hours"]) == 2

    # Private: another account sees none of it and can change none of it.
    stranger, _ = account()
    assert stranger.get("/api/infrastructure").json()["metrics"] == []
    assert stranger.get(f"/api/infrastructure/systems/{system['id']}/metrics").json()["metrics"] == []
    assert stranger.delete(f"/api/infrastructure/metrics/{metric_id}").status_code == 404
    assert stranger.delete(f"/api/infrastructure/thresholds/{proposed['id']}").status_code == 404
    assert stranger.post("/api/infrastructure/thresholds", json=dict(system_id=system["id"], metric="Platte belegt", above=True, value=1,
                                                                     urgency="urgent")).status_code == 404
    with connection() as db:
        secured = db.execute("SELECT relname,relrowsecurity FROM pg_class WHERE relname IN ('infrastructure_metrics','infrastructure_samples',"
                             "'infrastructure_thresholds') ORDER BY relname").fetchall()
    assert [(row["relname"], row["relrowsecurity"]) for row in secured] == [
        ("infrastructure_metrics", True), ("infrastructure_samples", True), ("infrastructure_thresholds", True)]
    # The owner stops it: its history goes with it.
    assert owner.delete(f"/api/infrastructure/metrics/{metric_id}").status_code == 200
    with connection() as db:
        assert db.execute("SELECT count(*) FROM infrastructure_samples WHERE metric_id=%s", (metric_id,)).fetchone()["count"] == 0


def test_a_schwelle_crossed_tells_the_owner_once_and_lumen_proposes_a_plan(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    _, saved = enter_ssh(owner, target, name="web-01")
    assert saved.status_code == 200, saved.text
    system = owner.get("/api/infrastructure").json()["systems"][0]
    disk, marker = tmp_path / "df", tmp_path / "aufgeraeumt"
    disk.write_text("Use%\n 70%\n")
    owner.post("/api/documents", json=dict(kind="note", title="Wartung", collection=system["collection"], ai_allowed=True, body=sectioned(
        f"Zweck: Wartung.\n\n- liest: `cat {disk}`\n- ändert: `touch {marker}`\n", system["name"]))).raise_for_status()
    note = guide(owner.get("/api/infrastructure").json(), "Wartung")
    owner.post("/api/infrastructure/guides", json=dict(system_id=system["id"], note_id=note["id"], hash=note["hash"])).raise_for_status()
    assert owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).status_code == 200
    # A second system, where the cause of what is noticed at the first may lie.
    _, saved = enter_ssh(owner, target, name="db-01")
    assert saved.status_code == 200, saved.text
    other = next(row for row in owner.get("/api/infrastructure").json()["systems"] if row["name"] == "db-01")
    assert owner.post(f"/api/infrastructure/systems/{other['id']}/level", json={"level": "confirm"}).status_code == 200

    def act(native):
        return dict(
            # Without a Lesezugang only a reading line of an approved task can be a Messwert.
            unlisted=refusal(call(native, "lumen_infrastructure_measure", dict(metrics=[dict(
                systems=[system["id"]], name="Platte belegt", unit="%", command="df -P /")]), 30)),
            changing=refusal(call(native, "lumen_infrastructure_measure", dict(metrics=[dict(
                systems=[system["id"]], name="Platte belegt", unit="%", command=f"touch {marker}")]), 31)),
            set=value(call(native, "lumen_infrastructure_measure", dict(metrics=[dict(
                systems=[system["id"]], name="Platte belegt", unit="%", command=f"cat {disk}")]), 32)))

    seen = in_run(monkeypatch, owner, system, act)
    assert "keiner freigegebenen Aufgabe" in seen["unlisted"] and "ändernd" in seen["changing"] and seen["set"]["measured"][0]["read"] == "Wartung"
    # Only the owner sets a Schwelle, in the browser.
    limit = dict(system_id=system["id"], metric="Platte belegt", above=True, value=90, urgency="important")
    assert owner.post("/api/infrastructure/thresholds", json={**limit, "urgency": "sofort"}).status_code == 422
    assert owner.post("/api/infrastructure/thresholds", json={**limit, "group": "Webserver"}).status_code == 422
    assert owner.post("/api/infrastructure/thresholds", json=limit).status_code == 200
    measured(owner, "Platte belegt", lambda row: (row["last"] or {}).get("value") == 70)
    assert not [n for n in notices(user) if n["source_key"].startswith("infrastructure-metric:")]

    # Beyond the Schwelle: one notice with value, Schwelle, course and urgency, and one run of Lumen for this system.
    disk.write_text("Use%\n 93%\n")
    due_now()
    (row,) = measured(owner, "Platte belegt", lambda row: row["breach"] is not None)
    mine = [notice for notice in notices(user) if notice["source_key"] == "infrastructure-metric:" + row["id"]]
    (notice,) = mine
    assert notice["origin"] == {"kind": "infrastructure", "id": system["id"], "item_ref": "metric:" + row["id"]}
    assert notice["title"] == "Infrastruktur: „Platte belegt“ an „web-01“ über der Schwelle"
    assert "steht bei 93 % und liegt über der Schwelle 90 %" in notice["body"] and "Verlauf: in 24 Stunden 70 bis 93 %" in notice["body"]
    assert "Dringlichkeit: Wichtig." in notice["body"] and (notice["kind"], notice["attention"], notice["push_mode"]) == ("problem", True, "immediate")
    task = owner.get("/api/tasks/" + row["breach"]["task"]).json()
    from test_infrastructure import trace
    assert trace(task)["foreign"] is True
    assert "Lumen hat es selbst bemerkt" in task["prompt"] and "„web-01“" in task["prompt"]
    with connection() as db:
        noted = db.execute("SELECT system_id FROM infrastructure_tasks WHERE task_id=%s", (task["id"],)).fetchone()
    assert str(noted["system_id"]) == system["id"]

    # Lumen reads, records a finding and proposes a plan for it; the notice names the plan instead of a second notice.
    def breach(task_, context, check, progress):
        native = task_["_native"]
        found = value(call(native, "lumen_infrastructure_record", dict(kind="finding", area="storage", aspect="performance", severity="important",
                                                                         title="Platte fast voll", text="93 % belegt.", system_id=system["id"]), 40))
        seen["proposed"] = value(call(native, "lumen_infrastructure_propose", dict(
            system_id=system["id"], command=f"touch {marker}", reason="Aufräumen.", finding=found["ids"][0]), 41))
        # The alarm names „web-01“, yet the run reads another system, records the cause there and proposes there.
        value(call(native, "lumen_infrastructure_run", dict(system_id=other["id"], command="uname -a"), 42))
        cause = value(call(native, "lumen_infrastructure_record", dict(kind="finding", area="services", aspect="stability", severity="important",
                                                                         title="Schreibt ohne Ende", text="Ein Lauf auf db-01 füllt web-01.", system_id=other["id"]), 43))
        seen["elsewhere"] = value(call(native, "lumen_infrastructure_propose", dict(
            system_id=other["id"], reason="Dort liegt die Ursache.", risk="low", rollback=f"rm {marker}-db", finding=cause["ids"][0],
            steps=[dict(command=f"touch {marker}-db", kind="changes"), dict(command="uname -a", kind="reads")]), 44))
        check()
        return "Vorgeschlagen."

    monkeypatch.setattr(native_worker, "respond", breach)
    assert run(task["id"])[1]["state"] == "waiting_approval"
    assert seen["proposed"]["status"] == "proposed" and not marker.exists()
    assert seen["elsewhere"]["status"] == "proposed" and "an keinem anderen" not in task["prompt"]
    infra = [notice for notice in notices(user) if notice["source_key"].startswith("infrastructure-")]
    assert [notice["source_key"] for notice in infra] == ["infrastructure-metric:" + row["id"]]
    assert "Lumen schlägt einen Plan vor: „Wartung“" in infra[0]["body"] and "Beheben" in infra[0]["body"]
    # The notice of „web-01“ says which system each plan changes; no other notice says it.
    assert "„Wartung“ für web-01." in infra[0]["body"] and "„Plan von Lumen“ für db-01." in infra[0]["body"], infra[0]["body"]
    assert owner.get("/api/infrastructure").json()["proposals"][0]["state"] == "pending"

    # While it holds nothing more is said and no other run starts.
    before = infra[0]
    disk.write_text("Use%\n 95%\n")
    due_now()
    measured(owner, "Platte belegt", lambda row: row["last"]["value"] == 95)
    (again,) = [notice for notice in notices(user) if notice["source_key"] == before["source_key"]]
    assert (again["updated"], again["body"]) == (before["updated"], before["body"])
    with connection() as db:
        assert db.execute("SELECT count(*) FROM infrastructure_tasks WHERE system_id=%s", (system["id"],)).fetchone()["count"] == 1

    # Back within: settled only after it stayed there a while.
    disk.write_text("Use%\n 60%\n")
    due_now()
    measured(owner, "Platte belegt", lambda row: row["last"]["value"] == 60)
    assert not [n for n in notices(user) if n["source_key"] == before["source_key"]][0]["resolved"]
    with connection() as db:
        db.execute("UPDATE infrastructure_metrics SET breach=jsonb_set(breach,'{under}',to_jsonb(%s::text)) WHERE id=%s",
                   ((datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat(), row["id"]))
    due_now()
    measured(owner, "Platte belegt", lambda row: row["breach"] is None)
    settled = [n for n in notices(user) if n["source_key"] == before["source_key"]][0]
    assert settled["resolved"] and "wieder bei 60 %" in settled["body"]

    # Beyond it again soon after: noted, but it neither reaches the owner nor starts another run.
    disk.write_text("Use%\n 92%\n")
    due_now()
    measured(owner, "Platte belegt", lambda row: row["breach"] is not None)
    reopened = [n for n in notices(user) if n["source_key"] == before["source_key"]][0]
    assert not reopened["resolved"] and not reopened["push_pending"] and "vor Kurzem" in reopened["body"]
    with connection() as db:
        assert db.execute("SELECT count(*) FROM infrastructure_tasks WHERE system_id=%s", (system["id"],)).fetchone()["count"] == 1
    # The system goes: its Messwerte and their notice with it.
    assert owner.delete(f"/api/infrastructure/systems/{system['id']}").status_code == 200
    assert all(n["resolved"] for n in notices(user) if n["source_key"] == before["source_key"])


def test_a_schwelle_of_a_group_holds_for_each_of_its_systems(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    account_as(target, tmp_path)
    one, two, alone = (reader_system(owner, target, name) for name in ("web-01", "web-02", "db-01"))
    for system in (one, two):
        assert owner.post(f"/api/infrastructure/systems/{system['id']}/general",
                          json=dict(location="", kind="server", groups=["Webserver"])).status_code == 200
    load = tmp_path / "load"
    load.write_text("load average: 0.52, 1.07, 2.30\n")

    def act(native):
        return dict(
            set=value(call(native, "lumen_infrastructure_measure", dict(
                metrics=[dict(group="webserver", name="Last", command=f"cat {load}", pick=dict(after="average:", number=3))],
                thresholds=[dict(group="Webserver", metric="Last", above=True, value=2, urgency="urgent", reason="Vier Kerne.")]), 30)),
            unknown=refusal(call(native, "lumen_infrastructure_measure", dict(
                metrics=[dict(group="Datenbank", name="Last", command=f"cat {load}")]), 31)))

    seen = in_run(monkeypatch, owner, one, act)
    # One line for the whole group, whatever its case: each of its systems has the Messwert, no other system.
    assert sorted(row["system"] for row in seen["set"]["measured"]) == ["web-01", "web-02"] and "Gruppe nicht gefunden" in seen["unknown"]
    page = owner.get("/api/infrastructure").json()
    assert {row["system_id"] for row in page["metrics"]} == {one["id"], two["id"]} and alone["id"] not in {row["system_id"] for row in page["metrics"]}
    # Lumen's proposal for the group shows at each of its systems; the owner takes it over for the group.
    assert all(row["proposed"]["group"] == "Webserver" for row in page["metrics"])
    assert owner.post("/api/infrastructure/thresholds", json=dict(group="Webserver", metric="Last", above=True, value=2, urgency="urgent")).status_code == 200
    assert owner.post("/api/infrastructure/thresholds", json=dict(group="Datenbank", metric="Last", above=True, value=2, urgency="urgent")).status_code == 404
    # A Schwelle of the system itself comes before the group's.
    assert owner.post("/api/infrastructure/thresholds", json=dict(system_id=two["id"], metric="Last", above=True, value=4, urgency="notice")).status_code == 200
    page = owner.get("/api/infrastructure").json()
    held = {row["system_id"]: row["threshold"] for row in page["metrics"]}
    assert (held[one["id"]]["group"], held[one["id"]]["value"], held[two["id"]]["group"], held[two["id"]]["value"]) == ("Webserver", 2, None, 4)
    assert all(row["proposed"] is None for row in page["metrics"])   # taken over: no proposal left

    rows = measured(owner, "Last", lambda row: (row["last"] or {}).get("value") == 2.3)
    breached = {row["system_id"]: row["breach"] is not None for row in rows}
    assert breached == {one["id"]: True, two["id"]: False}
    (notice,) = [n for n in notices(user) if n["source_key"].startswith("infrastructure-metric:")]
    assert "„web-01“" in notice["title"] and "Dringlichkeit: Dringend." in notice["body"] and notice["push_mode"] == "immediate"


def test_a_messwert_set_again_keeps_what_the_call_does_not_name(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, _ = administrator()
    account_as(target, tmp_path)
    system = reader_system(owner, target)
    disk = tmp_path / "df"
    disk.write_text("Use%\n 86%\n")
    metric = dict(systems=[system["id"]], name="Platte belegt", command=f"cat {disk}")
    kept = []

    def stands():
        with connection() as db:
            return db.execute("SELECT name,unit,every,pick->>'after' AS after FROM infrastructure_metrics ORDER BY name").fetchall()

    def act(native):
        for identity, given in enumerate((dict(unit="%", every=60, pick=dict(after="Use%")), {}, dict(unit="")), 30):
            value(call(native, "lumen_infrastructure_measure", dict(metrics=[metric | given]), identity))
            kept.append(stands())
        value(call(native, "lumen_infrastructure_measure", dict(metrics=[metric | dict(name="Zweite")]), 33))
        kept.append(stands())
        return {}

    in_run(monkeypatch, owner, system, act)
    full = dict(name="Platte belegt", unit="%", every=60, after="Use%")
    assert kept[:3] == [[full], [full], [full | dict(unit="")]]
    # A new Messwert without them starts with no unit, every five minutes and the first number.
    assert kept[3][1] == dict(name="Zweite", unit="", every=5, after="")

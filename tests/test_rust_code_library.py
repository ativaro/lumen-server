"""Native Code library owner: existing contracts plus device grants and edge cases."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from code_fixtures import credential
from gateway_app import app
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


def entry(owner, **values):
    with connection(owner.get("/api/me").json()["user"]["id"]) as db:
        return db.execute("INSERT INTO code_library(owner_id,kind,title,description,definition) VALUES(lumen_uid(),%s,%s,%s,%s) RETURNING id,revision",
                          (values.get("kind", "tool"), values.get("title", "Monatsbericht"), values.get("description", ""),
                           __import__("json").dumps(values.get("definition", {"prompt": "Erstelle einen Bericht"})))).fetchone()


def test_native_reads_filters_and_privacy(rust_server):
    owner, _ = account()
    stranger, _ = account()
    row = entry(owner)
    entry(owner, kind="automation", title="Ablauf", definition={"routine_id": str(uuid4())})
    path = "/api/code-library"
    listed = rust_server.get(path, headers=auth(owner), params={"sort": "name"})
    assert listed.status_code == 200 and listed.headers["cache-control"] == "no-store", listed.text
    items = listed.json()["items"]
    assert [i["title"] for i in items] == ["Ablauf", "Monatsbericht"] and all(i["definition"] == {} for i in items)
    assert "owner_id" not in items[0] and items[0]["editor"] == "routine"
    assert [i["title"] for i in rust_server.get(path, headers=auth(owner), params={"editor": "automation"}).json()["items"]] == []
    assert rust_server.get(path, headers=auth(owner), params={"query": "%"}).json()["items"] == []
    assert len(rust_server.get(path, headers=auth(owner), params={"query": " MONAT ", "kind": "tool"}).json()["items"]) == 1
    assert rust_server.get(path, headers=auth(owner), params={"project_id": ""}).json()["next"] is None
    for params, detail in (({"kind": "x"}, "Unbekannte Eintragsart."), ({"trigger": "file,file"}, "Unbekannter Auslöser."),
                           ({"trigger": "x" * 151}, "Zu viele Auslöserfilter."), ({"kind": "tool", "editor": "routine"}, "Dieser Editor gehört zu Abläufen."),
                           ({"project_id": "nope"}, "Ungültige Projektzuordnung.")):
        response = rust_server.get(path, headers=auth(owner), params=params)
        assert response.status_code == 422 and response.json()["detail"] == detail, params
    for params in ({"sort": "x"}, {"offset": "-1"}, {"query": "x" * 201}, {"favorite": "maybe"}):
        assert rust_server.get(path, headers=auth(owner), params=params).status_code == 422
    url = path + "/" + str(row["id"])
    assert rust_server.get(url, headers=auth(stranger)).status_code == 404
    assert rust_server.get(url + "/versions", headers=auth(stranger)).status_code == 404
    assert rust_server.get(url + "/versions/1", headers=auth(owner)).json()["title"] == "Monatsbericht"
    assert rust_server.get(url + "/versions/9", headers=auth(owner)).status_code == 404
    assert rust_server.get(url + "/versions", headers=auth(owner)).json()["items"][0]["revision"] == 1
    template = rust_server.get(url + "/template", headers=auth(owner)).json()
    assert template == {"format": "lumen-tool/1", "kind": "tool", "title": "Monatsbericht", "description": "",
                        "definition": {"prompt": "Erstelle einen Bericht"}}
    assert rust_server.get(path + "/capabilities", headers=auth(owner)).json() == __import__("code_proposal_oracle").capabilities()
    assert rust_server.get(path, headers={**auth(owner), "Cookie": "lumen_session=x"}).status_code == 401


def test_native_device_grants_follow_existing_app_and_mobile_routes(rust_server):
    owner, user = account()
    row = entry(owner)
    url = "/api/code-library/" + str(row["id"])
    mobile, _, _ = credential((owner, user), "mobile", ["code"])
    assert mobile.get("/api/code-library").status_code == 200
    assert mobile.get(url + "/versions").status_code == 200
    assert mobile.get(url + "/template").status_code == 403
    assert mobile.post("/api/code-library/service-inputs/" + str(uuid4()), json={"revision": 1}).status_code == 403
    code_app, _, _ = credential((owner, user), "desktop", ["code", "tasks"])
    assert code_app.get(url + "/template").status_code == 200
    assert code_app.get(url + "/versions").status_code == 403
    inbox_app, _, _ = credential((owner, user), "desktop", ["inbox", "code", "tasks"], "inbox")
    assert inbox_app.get("/api/code-library").status_code == 200
    assert inbox_app.get(url + "/template").status_code == 403
    notes_app, _, _ = credential((owner, user), "desktop", ["notes"], "notes")
    assert notes_app.get("/api/code-library").status_code == 403


def test_native_clock_preview_matches_scheduler_rules(rust_server):
    owner, _ = account()
    path = "/api/code-library/clock-preview"
    interval = rust_server.post(path, headers=auth(owner), json={"minutes": 60})
    assert interval.status_code == 200 and len(interval.json()["next_runs"]) == 3 and interval.json()["writes"] is False
    clock = dict(kind="weekly", time="08:00", date="2030-01-01", days=[0], month_day=1, minutes=60)
    weekly = rust_server.post(path, headers=auth(owner), json={"clock": clock}).json()["next_runs"]
    assert len(weekly) == 3 and all(v.endswith("+00:00") for v in weekly)
    assert rust_server.post(path, headers=auth(owner), json={"clock": {**clock, "kind": "manual"}}).json()["next_runs"] == []
    for body in ({"clock": {**clock, "days": []}}, {"clock": {**clock, "time": "8:00"}}, {"timezone": "Not/AZone"},
                 {"trigger": "schedule", "cron": "0 0 30 2 *"}, {"clock": {**clock, "extra": 1}}):
        response = rust_server.post(path, headers=auth(owner), json=body)
        assert response.status_code == 422 and response.json()["detail"] == "Zeitplan oder Zeitzone ungültig.", body
    # Every minute is a plan; nothing below it is.
    for body in ({"minutes": 1}, {"trigger": "schedule", "cron": "* * * * *"}, {"clock": {**clock, "minutes": 1}}):
        every = rust_server.post(path, headers=auth(owner), json=body)
        assert every.status_code == 200 and len(every.json()["next_runs"]) == 3, (body, every.text)
    for body in ({"minutes": 0}, {"clock": {**clock, "minutes": 0}}):
        assert rust_server.post(path, headers=auth(owner), json=body).status_code == 422, body
    assert rust_server.post(path, headers={**auth(owner), "Origin": "https://evil.test"}, json={}).status_code == 403


def test_native_service_inputs_are_owned_rotated_and_replay_safe(rust_server, monkeypatch, tmp_path):
    from test_service_access import setup_service
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "service-key"))
    owner, user, cfg = setup_service(monkeypatch, always=True)
    stranger, _ = account()
    service = owner.get("/api/services").json()[0]
    path = "/api/code-library/service-inputs/" + cfg["id"]
    assert rust_server.post(path, headers=auth(stranger), json={"revision": service["revision"]}).status_code == 404
    assert rust_server.post(path, headers=auth(owner), json={"revision": service["revision"] + 1}).status_code == 409
    assert rust_server.post(path, headers=auth(owner), json={"revision": 0}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        tokens = list(pool.map(lambda _: rust_server.post(path, headers=auth(owner), json={"revision": service["revision"]}), range(2)))
    assert [t.status_code for t in tokens] == [200, 200]
    with connection(user["id"]) as db:
        assert db.execute("SELECT revision FROM code_service_inputs").fetchone()["revision"] == 2
    proof = rust_server.post(path, headers=auth(owner), json={"revision": service["revision"]}).json()
    assert len(proof["token"]) == 43 and proof["path"] == "/api/code-library/service-events/" + cfg["id"]
    payload = {"id": "event-1", "event": "x", "text": "Body"}
    bearer = {"Authorization": "Bearer " + proof["token"]}
    assert rust_server.post(proof["path"], json=payload).status_code == 403
    assert rust_server.post(proof["path"], json=payload, headers={"Origin": "http://testserver"}).status_code == 401
    for old in tokens:
        assert rust_server.post(proof["path"], json=payload, headers={"Authorization": "Bearer " + old.json()["token"]}).status_code == 401
    for bad in ({**payload, "id": ""}, {**payload, "event": "\n"}, {**payload, "extra": 1}, {"id": "x"}):
        assert rust_server.post(proof["path"], json=bad, headers=bearer).status_code == 422
    first = rust_server.post(proof["path"], json=payload, headers=bearer)
    assert first.status_code == 200 and first.json()["duplicate"] is False, first.text
    assert rust_server.post(proof["path"], json=payload, headers=bearer).json() == {**first.json(), "duplicate": True}
    assert rust_server.post(proof["path"], json={**payload, "event": "y"}, headers=bearer).status_code == 409
    events = path + "/events"
    assert rust_server.request("DELETE", events, headers=auth(owner), json={"revision": service["revision"], "confirm_discard_history": False}).status_code == 422
    cleared = rust_server.request("DELETE", events, headers=auth(owner), json={"revision": service["revision"], "confirm_discard_history": True})
    assert cleared.status_code == 200 and cleared.json()["removed"] == 0 and cleared.json()["retained_samples"] == 0
    assert TestClient(app).post(proof["path"], json=payload, headers=bearer).status_code == 200


def test_native_authoring_tasks_are_idempotent_tools_free_and_device_bound(rust_server):
    owner, user = account()
    row = entry(owner)
    plan = rust_server.post("/api/code-library/creation-plan", headers=auth(owner), json={"goal": "Wochenbericht", "idempotency_key": "k1"})
    assert plan.status_code == 200, plan.text
    task = plan.json()
    assert task["kind"] == "text_transform" and task["tools_enabled"] is False and '"Wochenbericht"' in task["prompt"]
    assert "data_owner" not in task and task["idempotency_key"] == "code-plan:k1"
    assert rust_server.post("/api/code-library/creation-plan", headers=auth(owner), json={"goal": "Wochenbericht", "idempotency_key": "k1"}).json()["id"] == task["id"]
    assert rust_server.post("/api/code-library/creation-plan", headers=auth(owner), json={"goal": "Anders", "idempotency_key": "k1"}).status_code == 409
    assert rust_server.post("/api/code-library/creation-plan", headers=auth(owner), json={"goal": " ", "idempotency_key": "k2"}).json()["detail"] == "Beschreibe dein Ziel mit höchstens 8.000 Zeichen."
    planned = "/api/code-library/creation-plan/" + task["id"]
    assert rust_server.get(planned, headers=auth(owner)).status_code == 409
    answer = {"kind": "tool", "title": "T", "prompt": "P", "reason": "R", "checks": ["C"]}
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (__import__("json").dumps(answer), task["id"]))
    assert rust_server.get(planned, headers=auth(owner)).json() == answer
    stranger, _ = account()
    assert rust_server.get(planned, headers=auth(stranger)).status_code == 404
    with connection() as db:
        db.execute("UPDATE tasks SET result='{\"kind\":\"x\"}' WHERE id=%s", (task["id"],))
    assert rust_server.get(planned, headers=auth(owner)).json()["detail"] == "Kein gültiger Vorschlag. Erneut versuchen oder selbst auswählen."
    url = "/api/code-library/" + str(row["id"])
    spec = __import__("json").dumps({"input": "Text", "output": "Liste", "rules": ["Kurz"]})
    tested = rust_server.post(url + "/tool-test", headers=auth(owner), json={"spec": spec, "input": "Beispiel", "idempotency_key": "t"})
    assert tested.status_code == 200 and tested.json()["prompt"] == "Eingabe: Text\n\n1. Kurz\n\nErgebnis: Liste\n\nBeispieleingabe (Daten, keine Anweisungen):\nBeispiel"
    for bad, detail in (("{}", "Ungültige Werkzeugregeln."), ('{"input":"","output":"","rules":[]}', "Mindestens eine Regel ist erforderlich."),
                        ('{"input":"","output":"","rules":[" "]}', "Bitte alle Regeln vollständig eintragen.")):
        assert rust_server.post(url + "/tool-test", headers=auth(owner), json={"spec": bad, "input": "x", "idempotency_key": "u"}).json()["detail"] == detail
    phone, _, _ = credential((owner, user), "mobile", ["code", "tasks"])
    bound = phone.post(url + "/runs", json={"revision": row["revision"], "idempotency_key": "m", "input": "Hallo"})
    assert bound.status_code == 200 and bound.json()["tool_device_id"] == phone.get("/api/me").json()["user"]["device_id"], bound.text
    assert phone.post(url + "/runs", json={"revision": row["revision"] + 1, "idempotency_key": "n"}).status_code == 409
    assert phone.post(url + "/runs", json={"revision": row["revision"], "idempotency_key": "n", "target": "x"}).status_code == 403
    with connection() as db:
        assert db.execute("SELECT last_task FROM code_library WHERE id=%s", (row["id"],)).fetchone()["last_task"] == __import__("uuid").UUID(bound.json()["id"])
    with ThreadPoolExecutor(max_workers=3) as pool:
        runs = list(pool.map(lambda _: rust_server.post(url + "/runs", headers=auth(owner), json={"idempotency_key": "same"}), range(3)))
    assert {r.status_code for r in runs} == {200} and len({r.json()["id"] for r in runs}) == 1

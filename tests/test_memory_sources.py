import json
from uuid import uuid4
import pytest
from test_auth import account
from database import connection


from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_parts_show_only_delivered_and_visible_documents(rust_server):
    from test_task_lists import stored
    from test_taskexec import note
    from psycopg.types.json import Jsonb
    client, user = account()
    a, b = [note(client, title, "Body never shown", ai_allowed=True) for title in ("Sichtbar", "Versteckt")]
    main = stored(user, "root", "1 day")
    part = stored(user, "one", "1 hour", delegated_by=main, delegated_generation=1)
    for doc, state in ((a, "completed"), (b, "failed")):
        with connection() as db:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,source_revisions,finished)
                       SELECT %s,id,data_owner,actor_id,'lumen_notes_read','{}',%s,%s,%s,now() FROM tasks WHERE id=%s""",
                       (uuid4(), Jsonb(doc), state, Jsonb({doc["id"]:doc["revision"]}), part))

    def display():
        return rust_server.get("/api/tasks/"+main, headers=auth(client)).json()["parts"][0]["quellen"]

    q = display()
    assert [item["title"] for item in q["verwendet"]] == ["Sichtbar"]
    assert "Body never shown" not in json.dumps(q)
    client.patch("/api/documents/"+a["id"], json=dict(revision=a["revision"],title="Entzogen",body="Text",ai_allowed=False)).raise_for_status()
    assert display()["verwendet"] == []


def test_source_selection_proof_is_private_on_both_readers(rust_server):
    from test_rust_subtask import source_run, invoke, ORDER
    from psycopg.types.json import Jsonb
    client, user, root, (a, b) = source_run()
    part = invoke(root, "lumen_subtask", dict(ORDER,quellen=[a]))["id"]
    paired = client.post("/api/devices", json={"name":"Synthetic","capabilities":["tasks","desktop","artifacts"]}).json()
    paths = [("/api/tasks/",auth(client)),("/bridge/tasks/",{"Authorization":"Bearer "+paired["token"]})]

    def read(path, headers, identity):
        response = rust_server.get(path+str(identity), headers=headers)
        assert response.status_code == 200, response.text
        row = response.json()
        assert "source_start" not in json.dumps(row)
        return row
    proof = dict(task=part, generation=1,session="ses_first", confirmed=False,
                 selection=[dict(a,mode="copy")],items=[dict(a,delivery="text")])
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_first', engine_trace=%s WHERE id=%s",(Jsonb(dict(source_start=proof)),part))
    for path, headers in paths:
        q = read(path,headers,root["id"])["parts"][0]["quellen"]
        assert q == read(path,headers,part)["quellen"]
        assert not q["verwendet"] and a["id"] not in json.dumps(q)
        if path.startswith("/api"):
            assert q["auswahl"][0]["title"] == "Angebot"
        else:
            assert q["auswahl"] is None
    with connection() as db:
        db.execute("""UPDATE tasks SET engine_trace=jsonb_set(engine_trace,'{source_start,confirmed}','true') WHERE id=%s""",(part,))
    assert read(*paths[0],part)["quellen"]["verwendet"][0]["nachweis"] == "start"
    assert not read(*paths[1],part)["quellen"]["verwendet"]
    client.patch("/api/documents/"+a["id"],json=dict(revision=1,title="Anderer Titel",body="Neu",ai_allowed=True)).raise_for_status()
    q = read(*paths[0],part)["quellen"]
    assert q["verwendet"][0]["changed"] and "Anderer Titel" not in json.dumps(q)
    client.patch("/api/documents/"+a["id"],json=dict(revision=2,title="Privat",body="Neu",ai_allowed=False)).raise_for_status()
    q = read(*paths[0],root["id"])["parts"][0]["quellen"]
    assert q["auswahl"] is None and q["verwendet"] == []


def test_source_selection_unavailable_sources_are_not_counted_or_named(rust_server):
    from test_task_lists import stored
    from test_taskexec import note
    from psycopg.types.json import Jsonb

    client, user = account()
    doc = note(client, "Auswahl", "Text", ai_allowed=True)
    root = stored(user, "main", "1 day")
    part = stored(user, "one", "1 hour", delegated_by=root, delegated_generation=1,
                  context_sources=Jsonb([dict(id=doc["id"],revision=1)]))
    client.patch("/api/documents/"+doc["id"],json=dict(revision=1,title="Entzogen",body="Neu",ai_allowed=False)).raise_for_status()
    for suffix in ("", "/sources", "/tools", "/events", "/history"):
        response = rust_server.get("/api/tasks/"+part+suffix,headers=auth(client))
        assert response.status_code == 200
        assert "Entzogen" not in response.text and doc["id"] not in response.text
        if suffix == "/sources":
            assert response.json() == dict(items=[],unavailable=0)


def test_source_selection_file_and_search_receipts_are_not_guesses(rust_server):
    from test_task_lists import stored
    from test_drive_content_tools import stored as file_for
    from psycopg.types.json import Jsonb

    client, user = account()
    file = file_for(user, name="Beleg.txt", data=b"Never return these bytes")
    root = stored(user, "main", "1 day")
    part = stored(user, "one", "1 hour", delegated_by=root, delegated_generation=1)
    evidence = dict(file_id=str(file["id"]),version=file["version"])
    with connection() as db:
        for name,result in (("lumen_files_read",dict(evidence=evidence,text="Privat")),
                            ("lumen_web_search",[]),("lumen_house_read",dict(uncertain=True)),
                            ("lumen_code_run",dict(evidence=dict(evidence,version=42),text="Kein Dateibeleg")),
                            ("lumen_files_read",dict(evidence=dict(evidence,version=20),text=""))):
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished)
                          SELECT %s,id,data_owner,actor_id,%s,'{}',%s,'completed',now() FROM tasks WHERE id=%s""",
                       (uuid4(),name,Jsonb(result),part))
    def report():
        return rust_server.get("/api/tasks/"+root,headers=auth(client)).json()["parts"][0]["quellen"]["verwendet"]
    items = sorted(report(), key=lambda entry: entry["kind"])
    assert [(item["kind"],item["nachweis"]) for item in items] == [("file","werkzeug"),("web","aktion")]
    assert items[0]["title"]=="Beleg.txt" and "Privat" not in json.dumps(items)
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s",(file["id"],))
    assert [item["kind"] for item in report()] == ["web"]

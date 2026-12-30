"""One search across the gallery and the assistant, with synthetic image features."""
import concurrent.futures
import struct
import threading
import time
from uuid import uuid4

import pytest
from fastapi import HTTPException
from database import connection
from photo_fixtures import private_owner, shared_library
from photo_search_fixtures import photo_search
from rust_tool_fixture import drive_tools as drive_tools, running, invoke
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_photos import upload
from test_photo_locked import config, envelope

pytestmark = pytest.mark.usefixtures("isolated_database")
MODEL = "siglip2-b16-224-v1-mu1"
QUERY = [1.] + [0.] * 767
TOOL = "lumen_files_search"


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    return account()


def picture(library, name, score=None, words=None, person=None, caption=None, place=None, owner=None, model=MODEL):
    client, user = library
    item = upload(client, owner or private_owner(user), name + ".png")
    identity = item["id"]
    vector = None if score is None else struct.pack("<b767xf", score, 1.)
    with connection() as db:
        db.execute("""INSERT INTO photo_analysis(file_id,data_owner,model,categories,vector,vector_model,words)
                       SELECT id,data_owner,'test','[]',%s,%s,%s FROM files WHERE id=%s""",
                   (vector, model if vector else None, words, identity))
        if caption:
            db.execute("INSERT INTO photo_labels(family,data_owner,caption) SELECT family,data_owner,%s FROM files WHERE id=%s",
                       (caption, identity))
        if person:
            who = uuid4()
            db.execute("INSERT INTO photo_people(id,data_owner,name) VALUES(%s,%s,%s)", (who,user["data_owner"],person))
            db.execute("""INSERT INTO photo_faces(id,data_owner,file_id,person_id,box,embedding)
                          VALUES(%s,%s,%s,%s,%s,%s)""",
                       (uuid4(),user["data_owner"],identity,who,[.1,.1,.3,.3],[0.]*128))
        if place:
            from psycopg.types.json import Jsonb
            db.execute("""INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,processor_version,metadata)
                          SELECT id,data_owner,id,id,10,10,1,%s FROM files WHERE id=%s""",
                       (Jsonb(dict(latitude=place[0], longitude=place[1])), identity))
    return identity


def album(user, title, photo):
    with connection() as db:
        identity = uuid4()
        db.execute("INSERT INTO photo_albums(id,data_owner,title) VALUES(%s,%s,%s)", (identity,user["data_owner"],title))
        db.execute("""INSERT INTO photo_album_items(album_id,data_owner,family,source_id)
                      SELECT %s,data_owner,family,id FROM files WHERE id=%s""", (identity,photo))
    return identity


def page(client, q, **params):
    result = client.get("/api/photos", params={"q":q, "sense":True, **params})
    assert result.status_code == 200, result.text
    return result.json()


def hits(result):
    return [(r["id"], r["match"]) for r in result["items"]]


def test_words_across_sources_and_the_same_tool(library, tmp_path, drive_tools):
    client, user = library
    found = picture(library, "Felsen", 34, "Zauberwald", "Anna Berg", "Wasserfall", (52.5219, 13.4132))
    album(user, "Sommerreise", found)
    task = running(client, user)
    with photo_search(tmp_path) as requests:
        for word in ["Felsen", "Zauberwald", "Anna", "Wasserfall", "Berlin", "Sommerreise",
                     "Wasserfall Berlin Anna Felsen Sommerreise Zauberwald"]:
            first = page(client, word)
            assert hits(first) == [(found, "words")] and first["next_cursor"] == found
            rows = invoke(task, TOOL, {"query":word})
            assert [(r["id"], r["match"]) for r in rows] == [(found,"words")]
            assert rows[0]["total"] == 1
        assert not requests
        assert invoke(task, TOOL, {"query":"DE"}) == []
        assert invoke(task, TOOL, {"query":"Anna", "kind":"docs"}) == []
        assert not requests
        client.get("/api/photos?warm=true").raise_for_status()
        # Warming is detached. The API may already have answered before the socket is read.
        deadline = time.monotonic()+2
        while not requests and time.monotonic()<deadline:
            time.sleep(.01)
        assert [r["op"] for r in requests] == ["warm"]


def test_pages_startup_missing_cursor_and_exact_order(library, tmp_path):
    client, _ = library
    q = "Anna Geburtstag"
    anna = picture(library, "A", person="Anna Berg")
    high = picture(library, "B", 100, "Geburtstag")
    low = picture(library, "C", -100, "")
    picture(library, "D", 120, model="old")
    exact = picture(library, "Geburtstag", -120, "Anna")
    with photo_search(tmp_path, state="starting"):
        first = page(client, q, limit=2)
        assert hits(first) == [(exact, "words")] and first["next_cursor"] == exact
        waiting = page(client,q,after=exact,limit=2)
        assert waiting["items"] == [] and waiting["sense"]["state"] == "starting"
        assert waiting["next_cursor"] == exact
        assert page(client,"other")["sense"]["state"] == "starting"
    with photo_search(tmp_path, {q: QUERY}):
        second = page(client,q,after=exact,limit=2)
        assert hits(second) == [(anna,"part"),(high,"sense")]
        assert second["next_cursor"] == high
        assert hits(page(client,q,after=high,limit=2)) == [(low,"sense")]
        assert page(client,q,after=low)["next_cursor"] is None
        assert hits(page(client,q,after=str(uuid4()),limit=2)) == hits(second)
        assert {k:second["sense"][k] for k in ("state","searched","of","read")} == dict(state="partial",searched=3,of=5,read=3)
        assert "sense" not in page(client,q,trash=True)
        assert "sense" not in page(client,q,before=high)
    old = page(client,"",limit=2)
    assert "match" not in old["items"][0] and "sense" not in old
    assert len(page(client,"",limit=2,after=old["next_cursor"])["items"]) == 2


def test_missing_vectors_and_model_still_find_whole_names(library,tmp_path):
    client, user = library
    anna = picture(library,"A",person="Anna von der Heide")
    b = picture(library,"Geburtstag",words="von der")
    album(user, "Urlaub am Meer", b)
    assert hits(page(client,"Anna Geburtstag")) == [(anna,"part")]
    with photo_search(tmp_path,state="model_missing"):
        for q, target in [("Anna Geburtstag",anna),("Urlaub am Meer Reise",b)]:
            result = page(client,q)
            assert hits(result) == [(target,"part")]
            assert result["sense"]["reason"] == "model_missing"
            assert (result["sense"]["searched"],result["sense"]["of"]) == (0,2)
    with photo_search(tmp_path,state="failed"):
        assert page(client,"nicht da")["sense"]["reason"] == "failed"


@pytest.mark.parametrize("size",[50,100])
def test_partial_common_words_and_isolated_ocr_words_do_not_override_similarity(library,tmp_path,size):
    client, user = library
    low = picture(library,"Scan",1,"Waschmaschine Bohrmaschine am von der", "Anna von der Heide", place=(50.11,8.68))
    album(user, "Urlaub am Meer", low)
    high = picture(library,"Strand",100,"im von der" + (" am" if size==100 else ""))
    with connection() as db:
        db.execute("""WITH made AS (
            INSERT INTO files(id,family,data_owner,folder_id,author_id,name,mime,size,sha256)
            SELECT gen_random_uuid(),gen_random_uuid(),data_owner,folder_id,author_id,'img'||n,'image/png',1,'0'
            FROM files CROSS JOIN generate_series(3,%s) n WHERE id=%s RETURNING id,data_owner)
            INSERT INTO photo_analysis(file_id,data_owner,model,categories,words)
            SELECT id,data_owner,'test','[]','im von der' FROM made""", (size,high))
    questions = ["Hund am Strand","im Schnee","Typenschild von der Waschmaschine","Kassenzettel Bohrmaschine"]
    with photo_search(tmp_path,dict.fromkeys(questions,QUERY)):
        for q in questions:
            result = page(client,q)
            assert hits(result) == [(high,"sense"),(low,"sense")]
            assert result["sense"]["read"] == size


def test_permissions_and_group_album(library,tmp_path,drive_tools):
    client, user = library
    guest, other = account()
    shared = shared_library(client, other)
    common = picture(library,"Gemeinsam",33,owner=shared)
    album(user,"Geheimtitel",common)
    private = picture(library,"Privat",110)
    project = picture(library,"Projekt",100,owner=shared_library(client))
    foreign = picture((guest,other),"Fremd",120)
    binned = picture(library,"Papierkorb",99)
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s",(binned,))
    client.post('/api/photos/locked',json=config()).raise_for_status()
    client.put('/api/photos/locked/assets/'+str(uuid4()),content=envelope(),headers={'Content-Type':'application/octet-stream'}).raise_for_status()
    task = running(client,user,destination=shared)
    with photo_search(tmp_path, {"Motiv":QUERY}):
        assert invoke(task,TOOL,{"query":"Geheimtitel"}) == []
        found = invoke(task,TOOL,{"query":"Motiv","kind":"images"})
        assert [(r["id"],r["match"]) for r in found] == [(common,"sense")]
        assert found[0]["total"] == 0 and found[0]["sense"]["of"] == 1
        assert [r[0] for r in hits(page(client,"Motiv"))] == [private, project, common]
        assert [r[0] for r in hits(page(guest,"Motiv"))] == [foreign, common]


def test_phone_never_searches_personal_album_titles(tmp_path,monkeypatch):
    monkeypatch.setenv("LUMEN_DATA",str(tmp_path))
    client,user,mobile,_=paired_mobile()
    identity=picture((client,user),"Sky")
    album_id=album(user,"Geheimtitel",identity)
    assert hits(page(client,"Geheimtitel")) == [(identity,"words")]
    assert not page(mobile,"Geheimtitel")["items"]
    assert [r["id"] for r in page(mobile,"",album=album_id)["items"]] == [identity]


def test_tool_counts_literals_then_shows_meaning_and_reports_starting(library,tmp_path,drive_tools):
    client,user=library
    literal = picture(library,"Wolke",1)
    other = picture(library,"Luft",124)
    task = running(client,user)
    with photo_search(tmp_path,{"Wolke":QUERY,"Regen":"starting"}):
        rows=invoke(task,TOOL,dict(query="Wolke",kind="images"))
        assert [(r["id"],r["match"]) for r in rows]==[(literal,"words"),(other,"sense")]
        assert rows[0]["total"]==1 and rows[0]["sense"]["state"]=="ready"
        assert invoke(task,TOOL,dict(query="Wolke",offset=5001))==[]
        with connection() as db:
            db.execute("""INSERT INTO files(id,family,data_owner,folder_id,author_id,name,mime,size,sha256)
                          SELECT gen_random_uuid(),gen_random_uuid(),data_owner,folder_id,author_id,
                                 'Panorama-'||n||'.png','image/png',1,'0'
                          FROM files CROSS JOIN generate_series(1,5003) n WHERE id=%s""", (literal,))
        tail = invoke(task, TOOL, dict(query="Panorama", offset=5001))
        assert len(tail) == 2 and tail[0]["total"] == 5003 and "total" not in tail[1]
        assert all(row["match"] == "words" and "sense" not in row for row in tail)
        empty = invoke(task,TOOL,dict(query="Regen",kind="images"))
        assert empty["items"] == [] and empty["sense"] == dict(state="starting",searched=2,of=5005,read=0,reason=None)


def test_waiting_for_search_does_not_hold_the_run_lock(library,tmp_path,drive_tools):
    client,user=library
    task=running(client,user)
    entered, release=threading.Event(),threading.Event()
    class Slow(dict):
        def get(self,*args):
            entered.set()
            release.wait(10)
            return QUERY
    with photo_search(tmp_path, Slow(q=QUERY)), concurrent.futures.ThreadPoolExecutor(2) as pool:
        pending=pool.submit(invoke,task,TOOL,{"query":"q","kind":"images"})
        try:
            assert entered.wait(3)
            stopped=pool.submit(client.post,f"/api/tasks/{task['id']}/cancel",json={})
            stopped.result(timeout=3).raise_for_status()
        finally:
            release.set()
        with pytest.raises(HTTPException):
            pending.result(timeout=5)


def test_file_search_contract_counts_only_literal_or_filtered_rows():
    import json
    from pathlib import Path

    contract = json.loads(Path("server/tool_contract.json").read_text())["tools"][TOOL]
    props = contract["inputSchema"]["properties"]
    offset = props["offset"]
    assert offset == {"default": 0, "minimum": 0, "title": "Offset", "type": "integer"}
    assert props["kind"]["enum"] == ["images", "docs"]
    assert props["query"]["maxLength"] == 200
    assert "total counts literal or filtered" in contract["description"]
    assert "words inside" in contract["description"] and "not proof" in contract["description"]


def test_default_search_never_requests_an_embedding_or_includes_derived_matches(library, tmp_path):
    client, user = library
    row = picture(library, "Wiese", 70, words="Zaun", person="Anna")
    album(user, "Monat", row)
    older = picture(library, "Wiese B", 22)
    with connection() as db:
        db.execute("UPDATE files SET taken='2023-07-20' WHERE id=%s", (row,))
        db.execute("UPDATE files SET taken='2022-07-20' WHERE id=%s", (older,))
    words = ["Zaun", "Anna", "Monat", "Meer"]
    with photo_search(tmp_path, dict.fromkeys(words, QUERY)) as requests:
        for word in words:
            assert not client.get("/api/photos", params={"q": word}).json()["items"]
        first = client.get("/api/photos", params={"q": "Wiese", "limit": 1}).json()
        assert first["next_cursor"] == row
        last = client.get("/api/photos", params={"q": "Wiese", "after": row}).json()
        assert [photo["id"] for photo in last["items"]] == [older]
        assert last["next_cursor"] is None
        assert requests == []
        assert hits(page(client, "Zaun")) == [(row, "words")]


def test_literal_search_continues_after_last_hit_went_to_trash(library, tmp_path):
    client, _ = library
    last = picture(library, "Reise A", 42)
    top = picture(library, "Reise B", 17)
    with photo_search(tmp_path, {"Reise": QUERY}) as requests:
        first = page(client,"Reise",limit=1)
        assert first["next_cursor"] == top
        with connection() as db:
            db.execute("UPDATE files SET trashed=true WHERE id=%s", (top,))
        assert hits(page(client,"Reise",after=top,limit=1)) == [(last,"words")]
        assert not requests


@pytest.mark.parametrize("prepared, state", [(False,"partial"), (True,"ready")])
def test_tool_returns_coverage_even_without_a_photo_hit(library, tmp_path, drive_tools, prepared, state):
    client, user = library
    picture(library,"Wiese",10 if prepared else None, words="")
    task = running(client,user)
    with photo_search(tmp_path, {"Meer": QUERY}):
        empty = invoke(task, TOOL, dict(query="Meer",kind="images",offset=int(prepared)))
        assert empty == {"items": [], "total":0, "sense":dict(state=state, searched=int(prepared), of=1, read=1, reason=None)}

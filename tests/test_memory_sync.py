from uuid import uuid4
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account


def paired(owner, capabilities):
    device = owner.post(
        "/api/devices", json=dict(name="Synthetic memory client", capabilities=capabilities)
    ).json()
    return TestClient(app, headers={"Authorization": "Bearer " + device["token"]}), device


def test_replication_has_own_permission_and_never_inherits_ai_consent(isolated_database):
    owner, user = account()
    other, _ = account()
    first, device = paired(owner, ["memory_sync"])
    second, _ = paired(owner, ["memory_sync"])
    legacy, _ = paired(owner, ["memory"])
    foreign, _ = paired(other, ["memory_sync"])
    identity = str(uuid4())
    path = "/bridge/memories/" + identity
    change = dict(
        operation_id=str(uuid4()),
        revision=0,
        title="Language",
        body="日本語で答えてください。",
        metadata=dict(kind="preference", evidence="日本語で答えてください。"),
    )
    assert legacy.get("/bridge/memories").status_code == 403
    assert legacy.post(path, json=change).status_code == 403
    assert "memory_sync_v1" in first.get("/bridge/me").json()["sync_features"]
    saved = first.post(path, json=change)
    assert saved.status_code == 200, saved.text
    assert saved.json()["applied"] and not saved.json()["memory"]["confirmed"]
    assert legacy.get("/bridge/sync").json()["memories"] == []
    page = second.get("/bridge/memories").json()
    assert page["user_id"] == str(user["id"]) and page['protocol'] == 2
    assert 'workspace_id' not in page
    assert [r["id"] for r in page["items"]] == [identity]
    assert second.get("/bridge/memories", params={"after": page["cursor"]}).json()["items"] == []
    assert first.get("/bridge/memories", params={"after": page["cursor"] + 10000}).status_code == 409
    assert foreign.get(path).status_code == 404
    assert foreign.post(path, json=change).status_code == 409
    assert first.post(path, json={**change, "confirmed": True}).status_code == 422
    approved = owner.patch(
        "/api/documents/" + identity,
        json=dict(revision=1, title=change["title"], body=change["body"], confirmed=True),
    )
    assert approved.status_code == 200
    edited = first.post(
        path, json={**change, "operation_id": str(uuid4()), "revision": 2, "body": "短く答えてください。"}
    )
    assert edited.status_code == 200 and not edited.json()["memory"]["confirmed"]
    assert second.get(path).json()["revision"] == 3
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []}).raise_for_status()
    assert first.get(path).status_code == 403


def test_retry_conflicts_and_tombstones_preserve_current_revision(isolated_database):
    owner, _ = account()
    first, _ = paired(owner, ["memory_sync"])
    second, _ = paired(owner, ["memory_sync"])
    identity = str(uuid4())
    path = "/bridge/memories/" + identity
    original = dict(operation_id=str(uuid4()), revision=0, title="Database", body="PostgreSQL")
    first.post(path, json=original).raise_for_status()
    retry = first.post(path, json=original).json()
    assert retry["applied"] and retry["replayed"] and retry["revision"] == 1
    assert first.post(path, json={**original, "body": "different intent"}).status_code == 409
    edit = {**original, "operation_id": str(uuid4()), "revision": 1, "body": "SQLite"}
    first.post(path, json=edit).raise_for_status()
    stale = {**original, "operation_id": str(uuid4()), "revision": 1, "body": "MariaDB"}
    conflict = second.post(path, json=stale).json()
    assert not conflict["applied"] and conflict["memory"]["body"] == "SQLite"
    deletion = {**original, "operation_id": str(uuid4()), "revision": 2, "deleted": True}
    deleted = first.post(path, json=deletion).json()
    assert deleted["applied"] and deleted["memory"]["deleted"] and not deleted["memory"]["body"]
    restored = second.post(path, json={**original, "operation_id": str(uuid4()), "revision": 3}).json()
    assert not restored["applied"] and restored["memory"]["deleted"]
    old_retry = first.post(path, json=original).json()
    assert old_retry["revision"] == 1 and old_retry["memory"]["deleted"]
    assert second.get("/bridge/memories").json()["items"][0]["deleted"]


def test_cursor_pagination_does_not_skip_changed_entries(isolated_database):
    from file_fixtures import event
    from database import connection

    owner, user = account()
    native, _ = paired(owner, ["memory_sync"])
    with connection(user["id"]) as db:
        for index in range(102):
            identity = uuid4()
            db.execute(
                "INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'memory',%s,'synthetic')",
                (identity, user["data_owner"], user["id"], str(index)),
            )
            event(
                db,
                user["data_owner"],
                "document.changed",
                dict(id=str(identity), kind="memory", revision=1),
            )
    first = native.get("/bridge/memories").json()
    assert len(first["items"]) == 100 and first["more"]
    second = native.get("/bridge/memories", params={"after": first["cursor"]}).json()
    assert len(second["items"]) == 2 and not second["more"]
    assert len({r["id"] for r in first["items"] + second["items"]}) == 102


def test_categories_survive_replication_and_filter_before_pagination(isolated_database):
    owner, user = account()
    native, _ = paired(owner, ['memory_sync'])
    assert 'memory_categories_v1' in native.get('/bridge/me').json()['sync_features']
    ids = {}
    for kind in ('fact','preference','decision','solution'):
        identity=str(uuid4());ids[kind]=identity
        response=native.post('/bridge/memories/'+identity,json=dict(operation_id=str(uuid4()),revision=0,
            title=kind,body='Synthetic category example',metadata={'kind':kind,'correction':kind=='fact'}))
        assert response.status_code==200
    for category, expected in [('fact',[ids['fact']]),('solution',[ids['solution']]),('profile',[ids[k] for k in ('fact','preference','decision')]),('correction',[ids['fact']])]:
        response=owner.get('/api/documents',params={'kind':'memory','memory_category':category})
        assert response.status_code==200,response.text
        assert {r['id'] for r in response.json()}==set(expected)
    row=owner.get('/api/documents/'+ids['fact']).json()
    changed=owner.patch('/api/documents/'+row['id'],json=dict(revision=row['revision'],title=row['title'],body=row['body'],memory_kind='decision')).json()
    assert changed['memory_meta']['kind']=='decision'
    assert native.get('/bridge/memories/'+row['id']).json()['memory_meta']['kind']=='decision'
    assert owner.get('/api/documents',params={'kind':'memory','memory_category':'invalid'}).status_code==422


def test_newest_memory_event_lookup_uses_the_partial_index(isolated_database):
    """The device sync asks for the newest memory event under row security, where payload->>'kind' is not
    leakproof: without the partial index events_memory (migration 266) PostgreSQL checks the policies of every
    newer event first, seconds on Prod, while the sync holds the device row."""
    import json
    from pathlib import Path
    from database import connection
    query = "SELECT COALESCE(max(id),0) FROM events WHERE data_owner=%s::text::lumen_data_owner AND payload->>'kind'='memory'"
    # It is the statement the sync runs (sync, sync_complete), not a lookalike.
    assert query.replace("%s", "$1") in (Path(__file__).parents[1] / "rust/src/devices_bridge.rs").read_text()
    owner, user = account()
    with connection() as db:
        # A few memory events below many other events: the backward walk over events_pkey has to pass them all.
        db.execute("INSERT INTO events(data_owner,kind,payload) SELECT %s,'document.changed',jsonb_build_object('id',n::text,'kind','memory','revision',1) FROM generate_series(1,3) n", (user['data_owner'],))
        db.execute("INSERT INTO events(data_owner,kind,payload) SELECT %s,'document.changed',jsonb_build_object('id',n::text,'kind','note','revision',1) FROM generate_series(1,3000) n", (user['data_owner'],))
        db.execute("ANALYZE events")
        newest = db.execute("SELECT max(id) n FROM events WHERE payload->>'kind'='memory'").fetchone()['n']
    with connection(user['id']) as db:
        assert db.execute("SELECT current_user u").fetchone()['u'] == 'lumen_app'
        plan = json.dumps(db.execute("EXPLAIN (FORMAT JSON) " + query, (f"({user['id']},)",)).fetchone()['QUERY PLAN'])
        assert '"Index Name": "events_memory"' in plan, plan
        assert db.execute(query, (f"({user['id']},)",)).fetchone()['coalesce'] == newest

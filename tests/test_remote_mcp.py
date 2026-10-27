"""Personal remote connections; all transport resolution is synthetic in these tests."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import service_access as broker
from server.db import connection
from server.data_ownership import DataOwner
from test_auth import account
from test_native_tools import running

URL = "https://remote.test/private-secret-path?key=synthetic-url-secret"
HEADER = "Bearer synthetic-mcp-header-secret"


@pytest.fixture(autouse=True)
def isolated(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", "https://remote.test,http://plain.test:8123")
    monkeypatch.setattr(broker, "resolve", lambda parsed: "192.168.120.30")


def setup(**extra):
    owner, user = account()
    body = dict(id=str(uuid4()), title="Lumen synthetic remote", url=URL,
                headers={"Authorization": HEADER}, allow_tools=True, **extra)
    return owner, user, body


def save(owner, body):
    response = owner.post("/api/services/mcp", json=body)
    assert response.status_code == 200, response.text
    assert "private-secret-path" not in response.text and "synthetic-url-secret" not in response.text
    assert HEADER not in response.text
    return response.json()


def project_task(client, project):
    from test_project_chat import start

    response = start(client, project)
    assert response.status_code == 200, response.text
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s RETURNING *",
                          (response.json()['task']['id'],)).fetchone()


def test_project_mcp_requires_explicit_project_grant_and_rechecks_revocation():
    from server import remote_mcp
    from test_project_collections import create

    owner, user, body = setup()
    saved = save(owner, body)
    selected, other = create(owner, 'Selected'), create(owner, 'Other')
    task, outside = project_task(owner, selected), project_task(owner, other)
    assert not remote_mcp.configuration(task)['entries']
    path = '/api/services/mcp/' + saved['id'] + '/projects'
    granted = owner.put(path, json=dict(revision=saved['revision'], project_ids=[selected['id']], allow_tools=True))
    assert granted.status_code == 200, granted.text
    assert granted.json()['project_ids'] == [selected['id']]
    cfg = remote_mcp.configuration(task)
    assert cfg['entries'] and not remote_mcp.configuration(outside)['entries']
    assert remote_mcp.configuration(running(owner, user))['entries'], 'Personal access stays personal'
    owner.put(path, json=dict(revision=granted.json()['revision'], project_ids=[])).raise_for_status()
    assert not remote_mcp.configuration(task)['entries']
    with pytest.raises(HTTPException):
        remote_mcp.check(task, cfg['refs'])


@pytest.mark.parametrize('blocked', ['no_consent', 'foreign', 'reader', 'archived', 'stale', 'duplicates'])
def test_project_delegation_never_infers_authority(blocked):
    from test_project_collections import create

    owner, user, body = setup()
    saved = save(owner, body)
    stranger, person = account()
    project = create(stranger if blocked == 'foreign' else owner)
    if blocked == 'reader':
        with connection() as db:
            db.execute('UPDATE project_collections SET owner_id=%s WHERE id=%s', (person['id'], project['id']))
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], user['id']))
    if blocked == 'archived':
        owner.put('/api/project-collections/' + project['id'], json=dict(revision=project['revision'], title=project['title'], archived=True)).raise_for_status()
    request = dict(revision=saved['revision'] + (blocked == 'stale'), project_ids=[project['id']], allow_tools=blocked != 'no_consent')
    if blocked == 'duplicates':
        request['project_ids'] *= 2
    response = owner.put('/api/services/mcp/' + saved['id'] + '/projects', json=request)
    assert response.status_code in (400, 403, 404, 409, 422), response.text
    assert owner.get('/api/services/mcp').json()[0]['revision'] == saved['revision']


@pytest.mark.parametrize('loss', ['archive', 'membership', 'device'])
def test_project_mcp_rechecks_live_project_and_device_rights(loss):
    from server import remote_mcp
    from test_project_collections import create

    owner,user,body=setup()
    saved=save(owner,body)
    selected=create(owner)
    path='/api/services/mcp/'+saved['id']+'/projects'
    owner.put(path,json=dict(revision=saved['revision'],project_ids=[selected['id']],allow_tools=True)).raise_for_status()
    task=project_task(owner,selected)
    if loss=='device':
        device=owner.post('/api/devices',json=dict(name='Project service fixture',capabilities=['tasks','services','projects'])).json()
        task['tool_device_id']=device['id']
        with connection() as db:db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s',(device['id'],task['id']))
    cfg=remote_mcp.configuration(task)
    assert cfg['entries']
    if loss=='archive':
        current=owner.get('/api/project-collections/'+selected['id']).json()['project']
        owner.put('/api/project-collections/'+selected['id'],json=dict(revision=current['revision'],title=current['title'],archived=True)).raise_for_status()
    elif loss=='membership':
        _,other=account()
        with connection() as db:db.execute('UPDATE project_collections SET owner_id=%s WHERE id=%s',(other['id'],selected['id']))
    else:
        owner.put('/api/devices/'+device['id']+'/permissions',json=dict(capabilities=['tasks','services'])).raise_for_status()
    assert not remote_mcp.configuration(task)['entries']
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg['refs'])


def test_project_grants_are_owner_only_and_preserved_by_ordinary_connection_edits():
    from test_project_collections import create

    owner,_,body=setup();saved=save(owner,body);selected=create(owner)
    path='/api/services/mcp/'+saved['id']+'/projects'
    updated=owner.put(path,json=dict(revision=saved['revision'],project_ids=[selected['id']],allow_tools=True)).json()
    saved=save(owner,dict(id=body['id'],revision=updated['revision'],title='Renamed',allow_tools=True))
    assert saved['project_ids']==[selected['id']]
    stranger,_=account();foreign=create(stranger)
    denied=stranger.put(path,json=dict(revision=saved['revision'],project_ids=[foreign['id']],allow_tools=True))
    assert denied.status_code==404


def test_metadata_cipher_edit_revision_revoke_and_fixed_operation_separation():
    from server import remote_mcp
    owner, user, body = setup()
    saved = save(owner, body)
    assert saved["revision"] == 1 and saved["enabled"] and saved["has_headers"]
    assert saved["origin"] == "https://remote.test" and saved["allow_tools"] is True
    assert owner.get("/api/services").json() == []
    other, _ = account()
    assert other.get("/api/services/mcp").json() == []
    assert other.post("/api/services/mcp", json={**body, "revision": 1}).status_code == 409
    assert other.post("/api/services/mcp", json={**body, "revision": 0}).status_code == 409
    assert owner.post("/api/services", json=dict(id=body["id"], revision=1,title="Wrong kind",origin="https://remote.test",
                      token_secret="synthetic-legacy-token",operations=[dict(id="status",title="Status",path="/status")])).status_code == 409
    task = running(owner, user)
    config = remote_mcp.configuration(task)
    alias = "m_" + body["id"].replace("-", "")[:12]
    assert config == dict(entries={alias:dict(type="remote",url=URL,headers={"Authorization":HEADER},enabled=True,oauth=False)},
                          refs=[dict(id=body["id"],revision=1,origin="https://remote.test")],ports=[443])
    with connection() as db:
        row = db.execute("SELECT origin,config_cipher FROM service_access WHERE id=%s", (body["id"],)).fetchone()
        assert row["origin"] == "https://remote.test" and URL not in row["config_cipher"] and HEADER not in row["config_cipher"]
    remote_mcp.check(task, config["refs"])
    edit = dict(id=body["id"],revision=1,title="Lumen renamed",allow_tools=True,enabled=True)
    assert save(owner, edit)["revision"] == 2
    assert owner.post("/api/services/mcp",json=edit).status_code == 409
    with pytest.raises(HTTPException):remote_mcp.check(task,config["refs"])
    current = remote_mcp.configuration(task)
    assert current["entries"][alias]["url"] == URL and current["entries"][alias]["headers"]["Authorization"] == HEADER
    assert owner.delete("/api/services/"+body["id"]).status_code == 200
    with pytest.raises(HTTPException):remote_mcp.check(task,current["refs"])
    assert remote_mcp.configuration(task) == dict(entries={},refs=[],ports=[])


@pytest.mark.parametrize("change", [dict(allow_tools=False),dict(allow_tools=1),dict(type="local",command=["sh"]),
    dict(url="https://u:p@remote.test/private"),dict(url="https://remote.test/private#fragment"),
    dict(headers={"Host":"other.test"}),dict(headers={"Authorization":"Bearer secret\r\nInjected: yes"}),
    dict(headers={"Authorization":HEADER,"authorization":HEADER}),dict(url="http://plain.test:8123/private")])
def test_invalid_or_implicit_grants_never_create_connection(change):
    owner, _, body = setup()
    response = owner.post("/api/services/mcp",json={**body,**change})
    assert response.status_code in (400,422) and HEADER not in response.text and "private-secret-path" not in response.text
    assert owner.get("/api/services/mcp").json() == []


def test_http_requires_plaintext_consent_and_current_approved_origin(monkeypatch):
    from server import remote_mcp
    owner, user, body = setup()
    body.update(url="http://plain.test:8123/private?secret=synthetic",allow_plaintext=True)
    save(owner,body);task=running(owner,user);cfg=remote_mcp.configuration(task)
    assert cfg["ports"] == [8123]
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", "https://remote.test")
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg["refs"])


def test_endpoint_change_never_inherits_other_origin_headers_and_header_clear_is_explicit():
    owner,user,body=setup();saved=save(owner,body)
    # A separately authorized origin still needs deliberately supplied credentials.
    import os
    os.environ["LUMEN_SERVICE_ORIGINS"] += ",https://other.test"
    change=dict(id=body["id"],revision=saved["revision"],title="Lumen changed",allow_tools=True,url="https://other.test/mcp")
    assert owner.post("/api/services/mcp",json=change).status_code==400
    save(owner,{**change,"headers":{}})
    from server import remote_mcp
    cfg=remote_mcp.configuration(running(owner,user))
    assert next(iter(cfg["entries"].values()))["headers"]=={}


def test_alias_collision_and_current_address_and_ref_validation(monkeypatch):
    from server import remote_mcp
    owner,user,body=setup();save(owner,body);task=running(owner,user);cfg=remote_mcp.configuration(task)
    collision={**body,"id":body["id"][:14]+str(uuid4())[14:]}
    assert owner.post("/api/services/mcp",json=collision).status_code==409
    for refs in (None, {}, [{**cfg["refs"][0],"revision":True}],cfg["refs"]*2,[{**cfg["refs"][0],"url":URL}]):
        with pytest.raises(HTTPException):remote_mcp.check(task,refs)
    def unsafe(parsed):raise ValueError("Synthetic rebound address")
    monkeypatch.setattr(broker,"resolve",unsafe)
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg["refs"])


@pytest.mark.parametrize('destination', ['project','foreign_user'])
def test_current_task_lease_actor_and_personal_audience_are_enforced(destination):
    from server import remote_mcp
    owner,user,body=setup();save(owner,body);task=running(owner,user);cfg=remote_mcp.configuration(task)
    other,stranger=account()
    with connection() as db:
        if destination == 'project':
            project=uuid4()
            db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Synthetic project')", (project,user['id']))
            db.execute("INSERT INTO project_collection_members(project_id,user_id,role) VALUES(%s,%s,'reader')", (project,stranger['id']))
            task['data_owner']=DataOwner(user['id'],project)
        else:
            task['data_owner']=stranger['data_owner']
        db.execute('UPDATE tasks SET data_owner=%s WHERE id=%s', (task['data_owner'],task['id']))
    if destination == 'foreign_user':
        with pytest.raises(HTTPException) as error:remote_mcp.configuration(task)
        assert error.value.status_code == 409
    else:
        assert remote_mcp.configuration(task)==dict(entries={},refs=[],ports=[])
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg["refs"])
    with connection() as db:
        task['data_owner']=user['data_owner']
        db.execute("UPDATE tasks SET data_owner=%s,lease_until=now()-interval '1 second' WHERE id=%s",(task['data_owner'],task['id']))
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg["refs"])


def test_forbidden_address_revision_disabled_and_empty_default(monkeypatch):
    from server import remote_mcp
    owner,user,body=setup();task=running(owner,user)
    assert remote_mcp.configuration(task)==dict(entries={},refs=[],ports=[])
    def unsafe(parsed):raise ValueError("Synthetic unsafe address")
    monkeypatch.setattr(broker,"resolve",unsafe)
    assert owner.post("/api/services/mcp",json=body).status_code==400
    monkeypatch.setattr(broker,"resolve",lambda parsed:"192.168.120.30")
    save(owner,body);cfg=remote_mcp.configuration(task)
    save(owner,dict(id=body["id"],revision=1,title=body["title"],enabled=False,allow_tools=True))
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg["refs"])
    assert remote_mcp.configuration(task)==dict(entries={},refs=[],ports=[])


def test_learning_project_nonpersonal_and_device_capability_never_inherit_remote_authority():
    from server import remote_mcp
    owner,user,body=setup();save(owner,body);task=running(owner,user);cfg=remote_mcp.configuration(task)
    for extra in (dict(_memory_learning=True),dict(_native={"learning":True}),dict(project_run=True),
                  dict(_code_project=True),dict(_project_chat={"id":str(uuid4())})):
        restricted={**task,**extra};assert remote_mcp.configuration(restricted)==dict(entries={},refs=[],ports=[])
        with pytest.raises(HTTPException):remote_mcp.check(restricted,cfg["refs"])
    device=owner.post("/api/devices",json=dict(name="Lumen synthetic",capabilities=["tasks"])).json()
    with connection() as db:db.execute("UPDATE tasks SET tool_device_id=%s WHERE id=%s",(device["id"],task["id"]))
    task["tool_device_id"]=device["id"]
    assert remote_mcp.configuration(task)==dict(entries={},refs=[],ports=[])
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg["refs"])
    owner.put("/api/devices/"+device["id"]+"/permissions",json=dict(capabilities=["tasks","services"]))
    assert remote_mcp.configuration(task)["entries"]
    owner.delete("/api/devices/"+device["id"])
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg["refs"])

"""Personal remote connections; all transport resolution is synthetic in these tests."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import service_access as broker  # MANUAL
from database import connection
from database import DataOwner
from test_auth import account
from test_native_tools import running

# IP-literal origins: the native owner resolves them without a synthetic DNS hook.
ORIGIN, PLAIN, OTHER = "https://192.168.120.30", "http://192.168.120.31:8123", "https://192.168.120.32"
URL = ORIGIN + "/private-secret-path?key=synthetic-url-secret"
HEADER = "Bearer synthetic-mcp-header-secret"


@pytest.fixture(autouse=True)
def isolated(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", ",".join((ORIGIN, PLAIN, OTHER, "https://127.0.0.1")))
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




@pytest.mark.parametrize("change", [dict(allow_tools=False),dict(allow_tools=1),dict(type="local",command=["sh"]),
    dict(url="https://u:p@192.168.120.30/private"),dict(url=ORIGIN + "/private#fragment"),
    dict(headers={"Host":"other.test"}),dict(headers={"Authorization":"Bearer secret\r\nInjected: yes"}),
    dict(headers={"Authorization":HEADER,"authorization":HEADER}),dict(url=PLAIN + "/private")])
def test_invalid_or_implicit_grants_never_create_connection(change):
    owner, _, body = setup()
    response = owner.post("/api/services/mcp",json={**body,**change})
    assert response.status_code in (400,422) and HEADER not in response.text and "private-secret-path" not in response.text
    assert owner.get("/api/services/mcp").json() == []













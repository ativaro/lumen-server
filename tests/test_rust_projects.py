"""Native project lists retain the existing paging and independent membership boundary."""
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_project_sync import paired
from test_desktop_app_scopes import grant_all, app_client
from test_rust_api import rust_server as rust_server, auth


def seed(user, count=1):
    with connection() as db:
        return [str(db.execute("INSERT INTO project_collections(id,owner_id,title,notes,created,updated) VALUES(%s,%s,%s,%s,now()+%s*interval '1 second',now()+%s*interval '1 second') RETURNING id", (uuid4(),user['id'],f'Projekt {i:03d}',f'Literal_% {i}',i,i)).fetchone()['id']) for i in range(count)]


def test_project_lists_page_and_filter_like_existing_clients(rust_server):
    owner,user=account()
    projects=seed(user,105)
    native,device=paired(owner,['projects'])
    for path,client,headers in [('/api/project-collections',owner,auth(owner)),('/bridge/project-collections',native,dict(Authorization=native.headers['Authorization'])),('/bridge/projects',native,dict(Authorization=native.headers['Authorization']))]:
        for params in ({},{'offset':50},{'offset':100},{'query':'Literal_% 10'},{'offset':5000},{'offset':'1.0'},{'offset':' 01 '},{'offset':'1_0'}):
            expected=client.get(path,params=params)
            result=rust_server.get(path,params=params,headers=headers)
            assert result.status_code==expected.status_code==200
            assert result.json()==expected.json()
        for params in ({'offset':-1},{'offset':5001},{'offset':'1__0'},{'offset':'1.01'}):
            assert rust_server.get(path,params=params,headers=headers).status_code==422
    reader,person=account()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members(project_id,user_id,role) VALUES(%s,%s,'reader')",(projects[0],person['id']))
    visible=rust_server.get('/api/project-collections',headers=auth(reader)).json()
    assert len(visible['items'])==1 and visible['items'][0]['role']=='reader'
    assert visible['items'][0]['id']==projects[0] and 'notes' not in visible['items'][0]
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(projects[0],person['id']))
    assert rust_server.get('/api/project-collections',headers=auth(reader)).json()['items']==[]
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s",(device['id'],))
    assert rust_server.get('/bridge/project-collections',headers={'Authorization':native.headers['Authorization']}).status_code==401


def test_project_list_requires_its_current_desktop_scope(rust_server):
    owner,user,device,native=grant_all()
    seed(user)
    projects=app_client(native,user,device,'projects')
    notes=app_client(native,user,device,'notes')
    assert rust_server.get('/api/project-collections',headers=auth(projects)).json()==projects.get('/api/project-collections').json()
    assert rust_server.get('/api/project-collections',headers=auth(notes)).status_code==403
    access='/api/devices/'+device['id']+'/data-access'
    current=owner.get(access).json()
    owner.put(access,json={'areas':['notes'],'revision':current['revision']}).raise_for_status()
    assert rust_server.get('/api/project-collections',headers=auth(projects)).status_code==403

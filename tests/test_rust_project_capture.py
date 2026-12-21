"""A capture is one atomic, replay-safe project change with unchanged original files."""
from uuid import uuid4

from database import connection
from database import DataOwner
from file_fixtures import immutable_file
from test_desktop_project_chat import environment
from test_desktop_project_capture import body
from test_rust_api import rust_server as rust_server, auth


def test_capture_interoperates_with_existing_receipt_and_keeps_one_change(rust_server):
    owner,user,device,native,app,project,note=environment(('projects','drive'))
    original=immutable_file(uuid4(),DataOwner(user['id']),user,'Original.txt',b'Never rewrite original','text/plain')
    request=body(project)
    request['files']=[{'id':str(original['id']),'kind':'file','revision':original['version']}]
    path='/api/project-collections/'+project['id']+'/capture'
    with connection() as db:
        before=db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.changed'",(project['id'],)).fetchone()['n']
    result=rust_server.post(path,headers=auth(app),json=request)
    assert result.status_code==200,result.text
    assert request['text'] in result.json()['project']['notes']
    repeated=app.post(path,json=request)
    assert repeated.status_code==200 and repeated.json()==result.json(),repeated.text
    repeated=rust_server.post(path,headers=auth(app),json=request)
    assert repeated.json()==result.json()
    bad=rust_server.post(path,headers=auth(app),json={**request,'text':'changed'})
    assert bad.status_code==409,bad.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.capture'",(project['id'],)).fetchone()['n']==1
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.changed'",(project['id'],)).fetchone()['n']==before+1
        assert db.execute('SELECT sha256 FROM files WHERE id=%s',(original['id'],)).fetchone()['sha256']==original['sha256']
    assert owner.get('/api/files/'+str(original['id'])+'/content').content==b'Never rewrite original'


def test_captured_material_makes_the_project_foreign_also_from_her_browser(rust_server):
    owner,user,device,native,app,project,note=environment(('projects',))
    with connection() as db:
        assert db.execute('SELECT holds_foreign FROM project_collections WHERE id=%s',(project['id'],)).fetchone()['holds_foreign'] is False
    response=owner.post('/api/project-collections/'+project['id']+'/capture',json=body(project))
    assert response.status_code==200,response.text
    with connection() as db:
        assert db.execute('SELECT holds_foreign FROM project_collections WHERE id=%s',(project['id'],)).fetchone()['holds_foreign'] is True


def test_capture_rejection_is_atomic_and_uses_current_grants(rust_server):
    owner,user,device,native,app,project,note=environment(('projects','drive'))
    original=immutable_file(uuid4(),DataOwner(user['id']),user,'Exact.txt',b'Pinned','text/plain')
    path='/api/project-collections/'+project['id']+'/capture'
    request=body(project)
    request['files']=[{'id':str(original['id']),'kind':'file','revision':original['version']}]
    for changed,status in (({'text':'x'*12000},413),({'files':[{**request['files'][0],'revision':original['version']+1}]},409),({'source_url':'https://example.org'},422)):
        response=rust_server.post(path,headers=auth(app),json={**request,**changed})
        assert response.status_code==status,response.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM project_collection_links WHERE project_id=%s AND kind='file'",(project['id'],)).fetchone()['n']==0
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.capture'",(project['id'],)).fetchone()['n']==0
    grants='/api/devices/'+device['id']+'/data-access'
    owner.put(grants,json={'areas':['projects'],'revision':owner.get(grants).json()['revision']}).raise_for_status()
    denied=rust_server.post(path,headers=auth(app),json=request)
    assert denied.status_code==403,denied.text
    assert owner.get('/api/project-collections/'+project['id']).json()['project']['notes']==project['notes']

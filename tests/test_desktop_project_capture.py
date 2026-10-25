"""Explicit native material capture is idempotent, current and account bound."""
from uuid import uuid4
from server.db import connection
from server.data_ownership import DataOwner
from test_auth import account
from test_desktop_project_chat import environment


def body(project):
    return dict(operation_id=str(uuid4()),revision=project['revision'],title='Übernommene Auswahl',text='test\n\n\n\ntest1',source_url='lumen://object/'+'a'*32)


def test_capture_keeps_whitespace_provenance_and_has_one_write_on_replay():
    owner,user,device,native,app,project,note=environment(('projects',))
    path='/api/project-collections/'+project['id']+'/capture';request=body(project)
    first=app.post(path,json=request);assert first.status_code==200,first.text
    assert request['text'] in first.json()['project']['notes'] and request['source_url'] in first.json()['project']['notes']
    replay=app.post(path,json=request);assert replay.status_code==200,replay.text
    assert replay.json()==first.json()
    assert app.post(path,json={**request,'text':'different'}).status_code==409
    assert app.post(path,json={**request,'operation_id':str(uuid4())}).status_code==409
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s AND kind='project.capture'",(project['id'],)).fetchone()['n']==1
    other,_=account();assert other.post(path,json=request).status_code==404


def test_capture_rejects_revoked_grants_and_non_drive_reference_without_writes():
    owner,user,device,native,app,project,note=environment(('projects',))
    path='/api/project-collections/'+project['id']+'/capture';request=body(project)
    assert app.post(path,json={**request,'files':[dict(id=note['id'],kind='note',revision=note['revision'])]}).status_code==422
    assert app.post(path,json={**request,'files':[dict(id=str(uuid4()),kind='file',revision=1)]}).status_code==403
    assert app.get('/api/project-collections/'+project['id']).json()['project']['notes']==project['notes']
    grants='/api/devices/'+device['id']+'/data-access';owner.put(grants,json={'areas':[],'revision':owner.get(grants).json()['revision']})
    assert app.post(path,json=request).status_code==403


def test_capture_links_the_exact_drive_version_without_copying_file_content():
    from server.files import immutable_file
    owner,user,device,native,app,project,note=environment(('projects','drive'))
    source=immutable_file(uuid4(),DataOwner(user['id']),user,'Lumen Original.txt',b'Original file stays untouched','text/plain')
    request=body(project);request['files']=[dict(kind='file',id=str(source['id']),revision=source['version'])]
    response=app.post('/api/project-collections/'+project['id']+'/capture',json=request)
    assert response.status_code==200,response.text
    detail=app.get('/api/project-collections/'+project['id']).json()
    assert len([ref for ref in detail['links'] if ref['kind']=='file' and ref['resource_id']==str(source['id'])])==1
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM files').fetchone()['n']==1
        assert db.execute('SELECT sha256 FROM files WHERE id=%s',(source['id'],)).fetchone()['sha256']==source['sha256']

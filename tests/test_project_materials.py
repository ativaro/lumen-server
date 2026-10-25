from server.data_ownership import DataOwner
"""New materials preserve original permissions and old native sync writes."""
from uuid import uuid4

from server.db import connection
from server.files import immutable_file
from test_project_collections import account,create
from test_project_sync import paired


def test_url_is_uuid_metadata_only_and_legacy_replace_preserves_new_links(isolated_database,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();reader,person=account();project=create(owner)
    root='/api/project-collections/'+project['id']
    # No fetch path exists: even an unreachable host is a stored reference.
    body=dict(id=str(uuid4()),revision=1,title='Reference',url='https://unreachable.test.invalid/private')
    result=owner.post(root+'/web-links',json=body)
    assert result.status_code==200,result.text
    assert owner.post(root+'/web-links',json=body).json()['revision']==2
    for url in ('file:///etc/passwd','javascript:alert(1)','https://name:secret@example.test/','https://example.test/\nX'):
        assert owner.post(root+'/web-links',json={**body,'id':str(uuid4()),'revision':2,'url':url}).status_code==422
    folder=owner.post('/api/file-folders',json={'name':'Linked folder'}).json()
    assert 'id' in folder,folder
    result=owner.post(root+'/links',json=dict(revision=2,kind='folder',resource_id=folder['id']))
    assert result.status_code==200,result.text
    desktop,_=paired(owner,['projects','notes'])
    path='/bridge/projects/'+project['id']
    snapshot=desktop.get(path).json()
    assert snapshot['links']==[] and snapshot['collection_revision']==3
    assert desktop.post(path+'/links',json=dict(revision=1,links=[])).json()['revision']==3
    note=owner.post('/api/documents',json={'title':'Native note','body':'Preserve links'}).json()
    refs=[dict(kind='note',resource_id=note['id'])]
    assert desktop.post(path+'/links',json=dict(revision=2,links=refs)).status_code==409
    linked=desktop.post(path+'/links',json=dict(revision=3,links=refs))
    assert linked.status_code==200,linked.text
    assert linked.json()['links']==refs
    assert desktop.post(path+'/links',json=dict(revision=4,links=[])).status_code==200
    assert {link['kind'] for link in owner.get(root).json()['links']}=={'folder','url'}
    assert desktop.post(path+'/links',json=dict(revision=5,links=[dict(kind='url',resource_id=body['id'])])).status_code==422
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],person['id']))
    assert all(not row['available'] and row['resource'] is None for row in reader.get(root).json()['links'])
    assert owner.get(root+'/question-sources').json()['items']==[]


def test_linked_drive_folder_resolves_current_explicit_file_versions_without_expanding_rights(isolated_database,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();reader,person=account();project=create(owner)
    folder=owner.post('/api/file-folders',json={'name':'Project sources'}).json()
    child=owner.post('/api/file-folders',json={'name':'Nested','parent_id':folder['id']}).json()
    first=immutable_file(uuid4(),DataOwner(user['id']),user,'One.txt',b'First source','text/plain')
    with connection() as db:db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(child['id'],first['id']))
    root='/api/project-collections/'+project['id']
    assert owner.post(root+'/links',json=dict(revision=1,kind='folder',resource_id=folder['id'])).status_code==200
    preview='/api/context/folders/'+folder['id']+'/sources?revision=1'
    listing=owner.get(preview)
    assert listing.status_code==200,listing.text
    assert listing.json()['items'][0]['id']==str(first['id'])
    assert 'text' not in listing.json()['items'][0]
    assert owner.get(preview.replace('revision=1','revision=2')).status_code==409
    assert reader.get(preview).status_code==404
    selected=owner.get(root+'/question-sources').json()
    assert selected['items'][0]['id']==str(first['id']) and selected['items'][0]['eligible']
    body=dict(request_id=str(uuid4()),revision=selected['project']['revision'],question='Use the selected file',sources=[dict(id=str(first['id']),kind='file',revision=first['version'])])
    second=immutable_file(uuid4(),DataOwner(user['id']),user,'Two.txt',b'New file not silently attached','text/plain')
    with connection() as db:db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder['id'],second['id']))
    result=owner.post(root+'/questions',json=body)
    assert result.status_code==200,result.text
    assert [ref['id'] for ref in result.json()['task']['attachments']]==[str(first['id'])]
    assert len(owner.get(root+'/question-sources').json()['items'])==2
    with connection() as db:db.execute('UPDATE files SET folder_id=NULL WHERE id=%s',(first['id'],))
    body['request_id']=str(uuid4());body['revision']=owner.get(root).json()['project']['revision']
    assert owner.post(root+'/questions',json=body).status_code==409

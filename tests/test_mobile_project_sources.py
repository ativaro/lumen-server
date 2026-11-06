"""Project membership never replaces mobile source-area grants."""
import pytest
from test_mobile_scopes import paired_mobile
from test_mobile_context_picker import file, note, grants
from test_project_collections import create
from test_photos import configure
from server.db import connection
from server.data_ownership import DataOwner

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_project_material_and_picker_hide_ungranted_photo_and_note_names(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,mobile,device=paired_mobile()
    project=create(owner)
    ordinary=file(owner,'Ordinary.txt')
    photo=file(owner,'Photo-private-name.txt')
    note_ref=note(owner)
    folder=configure(owner,DataOwner(user['id']))
    with connection() as db:db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder,photo['id']))
    revision=project['revision']
    for kind,identity in [('file',ordinary['id']),('file',photo['id']),('folder',folder),('note',note_ref['id'])]:
        result=owner.post(f"/api/project-collections/{project['id']}/links",json=dict(revision=revision,kind=kind,resource_id=identity))
        assert result.status_code==200,result.text
        revision=result.json()['revision']
    grants(owner,device,['projects','drive'])
    response=mobile.get(f"/api/project-collections/{project['id']}")
    assert response.status_code==200,response.text
    rows={row['resource_id']:row for row in response.json()['links']}
    assert rows[ordinary['id']]['available']
    for hidden in (photo['id'],folder,note_ref['id']):
        assert not rows[hidden]['available'] and rows[hidden]['resource'] is None
    assert 'Photo-private-name.txt' not in response.text and 'Selected note' not in response.text
    listed=mobile.get('/api/project-collections/resources/search',params={'kind':'file'})
    assert listed.status_code==200,listed.text
    assert {row['id'] for row in listed.json()['items']}=={ordinary['id']}
    folders=mobile.get('/api/project-collections/resources/search',params={'kind':'folder'})
    assert folder not in {row['id'] for row in folders.json()['items']}
    assert 'Photo-private-name.txt' not in mobile.get('/api/projects/'+project['id']).text
    denied=mobile.post(f"/api/project-collections/{project['id']}/links",json=dict(revision=revision,kind='file',resource_id=photo['id']))
    assert denied.status_code==403,denied.text
    grants(owner,device,['projects','photos'])
    listed=mobile.get('/api/project-collections/resources/search',params={'kind':'file'})
    assert listed.status_code==200,listed.text
    assert {row['id'] for row in listed.json()['items']}=={photo['id']}
    response=mobile.get(f"/api/project-collections/{project['id']}")
    rows={row['resource_id']:row for row in response.json()['links']}
    assert rows[photo['id']]['available'] and rows[folder]['available']
    assert not rows[ordinary['id']]['available']
    assert mobile.get('/api/project-collections/resources/search',params={'kind':'note'}).status_code==403


def test_project_catalog_checks_current_area_after_metadata_lookup(monkeypatch,tmp_path):
    from server import project_collections
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,mobile,device=paired_mobile()
    project=create(owner)
    source=file(owner,'Area-changes.txt')
    folder=configure(owner,DataOwner(user['id']))
    response=owner.post(f"/api/project-collections/{project['id']}/links",json=dict(revision=1,kind='file',resource_id=source['id']))
    assert response.status_code==200,response.text
    grants(owner,device,['projects','drive'])
    original=project_collections.grant
    calls=0
    def moved(user,kind,**kwargs):
        nonlocal calls
        result=original(user,kind,**kwargs)
        if kind=='file':
            calls+=1
            if calls==1:
                with connection() as writer:writer.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder,source['id']))
        return result
    monkeypatch.setattr(project_collections,'grant',moved)
    response=mobile.get(f"/api/project-collections/{project['id']}")
    assert response.status_code==200,response.text
    assert response.json()['links'][0]['resource'] is None
    assert 'Area-changes.txt' not in response.text

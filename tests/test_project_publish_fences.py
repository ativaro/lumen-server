"""Project publishers must honor the shared transaction fence before changing data."""
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server.db import connection
from test_auth import account
from test_project_collections import create
from test_projects import create as item


def snapshot(project,user):
    with connection() as db:
        result={}
        for table in ['project_collections','project_items','project_collection_links','project_collection_members','events']:
            column='id' if table=='project_collections' else 'project_id'
            result[table]=db.execute('SELECT to_jsonb(t) AS row FROM '+table+' t WHERE '+column+'=%s ORDER BY to_jsonb(t)::text',(project['id'],)).fetchall()
        result['web_links']=db.execute('SELECT to_jsonb(t) AS row FROM project_web_links t WHERE owner_id=%s ORDER BY id',(user['id'],)).fetchall()
        result['collections']=db.execute('SELECT id FROM project_collections WHERE owner_id=%s ORDER BY id',(user['id'],)).fetchall()
        result['tasks']=db.execute('SELECT id FROM tasks WHERE actor_id=%s ORDER BY id',(user['id'],)).fetchall()
    return result


@pytest.mark.parametrize('operation',['create','create_replay','edit','link','unlink','web_link','web_link_replay','member_set','member_remove','item_create','item_edit','item_archive'])
def test_project_mutation_or_replay_cannot_publish_after_shared_fence_denies(isolated_database,monkeypatch,operation):
    from server import mobile_devices
    owner,user=account();other,person=account();project=create(owner)
    note=owner.post('/api/documents',json=dict(title='Source',body='Original remains',ai_allowed=True)).json()
    initiative=item(owner,project['id'],project['id'],'Plan')
    root='/api/project-collections/'+project['id'];planning='/api/projects/'+project['id']+'/items'
    link=dict(kind='note',resource_id=note['id'])
    web=dict(id=str(uuid4()),title='Web source',url='https://source.test.invalid/reference')
    if operation=='unlink':owner.post(root+'/links',json=dict(link,revision=project['revision'])).raise_for_status()
    if operation=='member_remove':owner.put(root+'/members',json=dict(email=person['email'],role='reader',revision=project['revision'])).raise_for_status()
    if operation=='web_link_replay':owner.post(root+'/web-links',json=dict(web,revision=project['revision'])).raise_for_status()
    project=owner.get(root).json()['project'];revision=project['revision']
    requests={
      'create':('POST','/api/project-collections',dict(id=str(uuid4()),title='Denied project')),
      'create_replay':('POST','/api/project-collections',dict(id=project['id'],title=project['title'],notes=project['notes'])),
      'edit':('PUT',root,dict(revision=revision,title='Denied edit',notes='Changed',archived=False)),
      'link':('POST',root+'/links',dict(link,revision=revision)),
      'unlink':('DELETE',root+'/links',dict(link,revision=revision)),
      'web_link':('POST',root+'/web-links',dict(web,revision=revision)),
      'web_link_replay':('POST',root+'/web-links',dict(web,revision=revision-1)),
      'member_set':('PUT',root+'/members',dict(revision=revision,email=person['email'],role='reader')),
      'member_remove':('DELETE',root+'/members/'+str(person['id'])+'?revision='+str(revision),None),
      'item_create':('POST',planning,dict(id=str(uuid4()),parent_id=project['id'],kind='initiative',title='Denied plan')),
      'item_edit':('PUT',planning+'/'+initiative['id'],dict(revision=initiative['revision'],title='Denied plan edit')),
      'item_archive':('PATCH',planning+'/'+initiative['id']+'/archive',dict(revision=initiative['revision'],archived=True)),
    }
    before=snapshot(project,user);seen=[]
    def denied(db,actor,area):
        seen.append((actor['id'],area))
        raise HTTPException(403,'Synthetic revoked publication')
    monkeypatch.setattr(mobile_devices,'lock',denied)
    method,path,body=requests[operation]
    response=owner.request(method,path,json=body)
    assert response.status_code==403,response.text
    assert seen==[(user['id'],'projects')]
    assert snapshot(project,user)==before

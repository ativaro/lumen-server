from rust_tool_fixture import invoke_project_read, drive_tools as drive_tools
from uuid import uuid4

import pytest

from server import assistant_tools
from server.data_ownership import DataOwner
from server.db import connection
from server.files import immutable_file
from test_project_chat import setup, start, raw
from test_auth import account


def add_file(client, user, project, name):
    row = immutable_file(uuid4(), DataOwner(user['id']), user, name, b'Offer total: 900.')
    path = '/api/project-collections/'+project['id']
    revision = client.get(path).json()['project']['revision']
    response = client.post(path+'/links', json=dict(revision=revision,kind='file',resource_id=str(row['id'])))
    response.raise_for_status()
    return dict(kind='file',id=str(row['id']),revision=row['version'])


def finish(task):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Initial answer' WHERE id=%s",(task['id'],))


def follow(client,task,prompt,refs=()):
    return client.post('/api/tasks',json=dict(prompt=prompt,parent_id=task['id'],
        attachments=[dict(ref,mode='reference') for ref in refs],idempotency_key=str(uuid4())))


def updates(project,task):
    return '/api/project-collections/'+project['id']+'/conversations/'+task['id']+'/file-updates'


@pytest.mark.parametrize('selected',[True,False])
def test_new_file_is_offered_once_and_only_read_on_request(isolated_database,tmp_path,monkeypatch,selected):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,note=setup()
    old=add_file(client,user,project,'Already present.txt')
    project=client.get('/api/project-collections/'+project['id']).json()['project']
    task=start(client,project,sources=[dict(kind='note',id=note['id'],revision=1)] if selected else None).json()['task']
    finish(task)
    first=add_file(client,user,project,'Updated offer.txt')
    second=add_file(client,user,project,'Later offer.txt')
    path=updates(project,task)
    offered=client.get(path);assert offered.status_code==200,offered.text
    assert {f['id'] for f in offered.json()['files']}=={first['id'],second['id']}
    stranger,_=account()
    assert stranger.get(path).status_code in (403,404)
    assert client.post(path,json=dict(action='later',files=[second])).status_code==200
    assert any(f['deferred'] for f in client.get(path).json()['files'] if f['id']==second['id'])
    child=follow(client,task,'Vergleiche jetzt alle Angebote.').json()
    worker=raw(child['id'])
    inventory=invoke_project_read(worker,dict(project_id=project['id']),uuid4())['sources']
    assert any(s['id']==first['id'] and s['request_only'] for s in inventory) is (not selected)
    assert any(s['id']==old['id'] for s in inventory) is (not selected)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as denied:
        assistant_tools.invoke(worker,'lumen_project_source_read',first,uuid4())
    assert denied.value.status_code==(403 if selected else 409)
    if selected:
        # For an explicitly limited selection the owner, not the model, expands the boundary.
        finish(child)
        child=follow(client,child,'Vergleiche jetzt alle Angebote.',[first]).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s",(child['id'],))
    worker=raw(child['id'])
    assert '900' in assistant_tools.execute(worker,'lumen_project_source_read',
        dict(first,user_request='Vergleiche jetzt alle Angebote.'),uuid4(),lambda:None)['text']
    finish(child);path=updates(project,child)
    assert [f['id'] for f in client.get(path).json()['files']]==[second['id']]
    assert client.post(path,json=dict(action='skip',files=[second])).json()['files']==[]
    assert follow(client,child,'Read skipped', [second]).status_code==403
    next_task=follow(client,child,'Noch etwas?').json()
    rows=invoke_project_read(raw(next_task['id']),dict(project_id=project['id']),uuid4())['sources']
    assert not any(s['id']==second['id'] for s in rows)
    assert client.get(updates(project,next_task)).json()['files']==[]


def test_including_new_files_uses_normal_followup_and_checks_live_source(isolated_database,tmp_path,monkeypatch):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,note=setup()
    first=start(client,project,sources=[dict(kind='note',id=note['id'],revision=1)]).json()['task']
    finish(first)
    chosen=add_file(client,user,project,'Offer.txt')
    removed=add_file(client,user,project,'Removed.txt')
    with connection() as db:
        db.execute('UPDATE files SET trashed=true WHERE id=%s',(removed['id'],))
    assert follow(client,first,'Read both',[chosen,removed]).status_code==403
    response=follow(client,first,'Read selected',[chosen])
    assert response.status_code==200,response.text
    task=response.json();worker=raw(task['id'])
    assert task['conversation_id']==first['conversation_id']
    assert client.get(updates(project,task)).json()['files']==[]
    assert '900' in assistant_tools.invoke(worker,'lumen_project_source_read',chosen,uuid4())['text']
    with connection() as db:
        db.execute('DELETE FROM project_collection_links WHERE resource_id=%s',(chosen['id'],))
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        assistant_tools.invoke(worker,'lumen_project_source_read',chosen,uuid4())


def test_linked_folder_and_replaced_file_get_distinct_offers(isolated_database,tmp_path,monkeypatch):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,note=setup()
    folder=client.post('/api/file-folders',json=dict(name='Project material')).json()
    child=client.post('/api/file-folders',json=dict(name='Offers',parent_id=folder['id'])).json()
    base='/api/project-collections/'+project['id']
    client.post(base+'/links',json=dict(revision=project['revision'],kind='folder',resource_id=folder['id'])).raise_for_status()
    task=start(client,client.get(base).json()['project']).json()['task'];finish(task)
    path=updates(project,task)
    original=client.post('/api/files',files={'file':('Offer.txt',b'First','text/plain')},data={'folder':child['id']}).json()
    ref={'id':original['id'],'revision':original['version']}
    assert client.post(path,json=dict(action='skip',files=[ref])).json()['files']==[]
    new=client.post('/api/files',files={'file':('Offer.txt',b'Second','text/plain')},
        data={'replaces':original['id'],'expected_revision':original['revision']}).json()
    result=client.get(path).json()['files']
    assert [(f['id'],f['revision']) for f in result]==[(new['id'],new['version'])]
    assert client.post(path,json=dict(action='skip',files=[ref])).status_code==409
    client.request('DELETE',base+'/links',json={'revision':client.get(base).json()['project']['revision'],'kind':'folder','resource_id':folder['id']}).raise_for_status()
    # The exact link removal is asserted; no stale title may be returned.
    assert client.get(path).json()['files']==[]


def test_device_cannot_see_ungranted_file_names(isolated_database,tmp_path,monkeypatch):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants
    from test_photos import configure
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,mobile,device=paired_mobile()
    from test_project_collections import create
    project=create(owner);first=start(owner,project).json()['task'];finish(first)
    normal=add_file(owner,user,project,'Drive offer.txt')
    photo=add_file(owner,user,project,'Personal photo.txt')
    folder=configure(owner,DataOwner(user['id']))
    with connection() as db:db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder,photo['id']))
    path=updates(project,first)
    grants(owner,device,['tasks','projects','drive'])
    answer=mobile.get(path);assert answer.status_code==200,answer.text
    assert {f['id'] for f in answer.json()['files']}=={normal['id']}
    assert mobile.post(path,json=dict(action='skip',files=[photo])).status_code==409
    grants(owner,device,['tasks','projects','photos'])
    assert {f['id'] for f in mobile.get(path).json()['files']}=={photo['id']}
    grants(owner,device,['tasks'])
    assert mobile.get(path).status_code==403


def test_paired_projects_window_can_decide_without_general_task_access(isolated_database,tmp_path,monkeypatch):
    from test_desktop_project_chat import environment
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,device,native,app,project,note=environment(('projects','tasks','drive','notes'))
    first=start(app,project).json()['task'];finish(first)
    chosen=add_file(owner,user,project,'Device offer.txt')
    answer=app.get(updates(project,first));assert answer.status_code==200,answer.text
    assert [f['id'] for f in answer.json()['files']]==[chosen['id']]
    reply=follow(app,first,'Bitte damit vergleichen',[chosen])
    assert reply.status_code==200,reply.text
    assert reply.json()['project_context']['id']==project['id']


def test_inventory_and_metadata_only_result_do_not_mark_file_read(isolated_database,tmp_path,monkeypatch):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,note=setup()
    first=start(client,project).json()['task'];finish(first)
    media=add_file(client,user,project,'Archive.bin')
    child=follow(client,first,'Prüfe auch das neue Archiv.').json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s",(child['id'],))
    worker=raw(child['id'])
    inventory=assistant_tools.execute(worker,'lumen_project_read',dict(project_id=project['id']),uuid4(),lambda:None)
    assert any(f['id']==media['id'] for f in inventory['sources'])
    assert client.get(updates(project,child)).json()['files'][0]['id']==media['id']
    result=assistant_tools.execute(worker,'lumen_project_source_read',
        dict(media,user_request='Prüfe auch das neue Archiv.'),uuid4(),lambda:None)
    assert result['content_status']=='metadata_only'
    assert client.get(updates(project,child)).json()['files'][0]['id']==media['id']


def test_previous_selected_chat_offers_existing_files_in_a_newly_linked_folder(isolated_database,tmp_path,monkeypatch):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,note=setup()
    folder=client.post('/api/file-folders',json=dict(name='Earlier files')).json()
    file=client.post('/api/files',files={'file':('Prior.txt',b'Earlier','text/plain')},data={'folder':folder['id']}).json()
    first=start(client,project,sources=[dict(kind='note',id=note['id'],revision=1)]).json()['task']
    finish(first)
    with connection() as db:db.execute('UPDATE project_chat_contexts SET initial_files=NULL WHERE task_id=%s',(first['id'],))
    base='/api/project-collections/'+project['id']
    client.post(base+'/links',json=dict(revision=client.get(base).json()['project']['revision'],kind='folder',resource_id=folder['id'])).raise_for_status()
    assert [f['id'] for f in client.get(updates(project,first)).json()['files']]==[file['id']]


def test_accepting_file_version_replaces_only_its_old_selected_version(isolated_database, tmp_path, monkeypatch):
    from test_project_watch_files import upload
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,note=setup()
    origin=upload(client,b'Old offer.')
    base='/api/project-collections/'+project['id']
    project=client.post(base+'/links',json=dict(revision=project['revision'],kind='file',resource_id=origin['id'])).json()
    refs=[dict(id=origin['id'],kind='file',revision=origin['version']),dict(id=note['id'],kind='note',revision=1)]
    task=start(client,project,sources=refs).json()['task'];finish(task)
    newer=upload(client,b'Updated offer.',origin)
    assert [f['id'] for f in client.get(updates(project,task)).json()['files']]==[newer['id']]
    followup=follow(client,task,'Nutze die aktuelle Offerte.',[dict(kind='file',id=newer['id'],revision=newer['version'])])
    assert followup.status_code==200,followup.text
    rows=invoke_project_read(raw(followup.json()['id']),dict(project_id=project['id']),uuid4())['sources']
    assert {f['id'] for f in rows}=={newer['id'],note['id']}


@pytest.fixture(autouse=True)
def native_project_reader(drive_tools):
    return drive_tools

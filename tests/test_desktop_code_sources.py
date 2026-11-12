"""On-demand source selection retains the paired Code device and concrete rights."""
from uuid import UUID,uuid4
import json

import pytest
from server.db import connection
from test_desktop_code_delegation import environment,revoke_and_regrant
from test_desktop_code_tool_runs import tool,run,note
from test_auth import account


def ref(item,kind='note'):
    return dict(id=item['id'],kind=kind,revision=item.get('version',item.get('revision')),mode='reference')


def items(code):
    response=code.get('/api/context/sources')
    assert response.status_code==200,response.text
    return response.json()['items']


def read_with_worker(monkeypatch, name, identity):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    contexts = []
    decisions = iter([{'action': 'tool', 'tool': name, 'arguments': {'id': identity}},
                      {'action': 'answer', 'text': 'Selected source read'}])
    def respond(task, context, *args):
        contexts.append(context)
        return json.dumps(next(decisions))
    monkeypatch.setattr('server.task_execution.respond', respond)
    return contexts


def test_note_picker_capability_preview_and_real_tool_execution_share_one_reference(monkeypatch):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment(('code','tasks','memory','notes'))
    source=note(owner);entry=tool(code);chosen=ref(source)
    listed=items(code);assert any(row['id']==source['id'] and row['title']==source['title'] for row in listed)
    cap=code.post('/api/context/capability',json=chosen)
    assert cap.status_code==200 and cap.json()['supported'] and cap.json()['revision']==source['revision'],cap.text
    preview=code.post('/api/context/preview',json=chosen)
    assert preview.status_code==200 and 'LUMEN-TOOL-572' in preview.json()['text'],preview.text
    response=run(code,entry,attachments=[chosen]);assert response.status_code==200,response.text
    contexts=read_with_worker(monkeypatch, 'lumen_notes_read', source['id'])
    execute(UUID(response.json()['id']))
    result=code.get('/api/tasks/'+response.json()['id'])
    assert result.status_code==200 and result.json()['state']=='completed',result.text
    assert len(contexts)==2 and source['id'] in contexts[0]
    assert 'LUMEN-TOOL-572' in contexts[1]
    with connection(user['id']) as db:
        assert db.execute('SELECT name,state FROM assistant_tool_calls WHERE task_id=%s', (response.json()['id'],)).fetchall()==[{'name':'lumen_notes_read','state':'completed'}]


def test_missing_source_grant_hides_names_and_rejects_guessed_ids_before_preview():
    owner,user,device,native,code,actor=environment()
    source=note(owner);chosen=ref(source)
    assert all(row['id']!=source['id'] and row['title']!=source['title'] for row in items(code))
    for path in ('capability','preview'):
        response=code.post('/api/context/'+path,json=chosen)
        assert response.status_code==403 and source['title'] not in response.text,response.text


def test_foreign_account_sources_never_expose_property_metadata():
    owner,user,device,native,code,actor=environment(('code','tasks','memory','notes','artifacts','drive'))
    foreign,other=account();source=note(foreign);chosen=ref(source)
    assert all(row['id']!=source['id'] for row in items(code))
    for path in ('capability','preview'):
        response=code.post('/api/context/'+path,json=chosen)
        assert response.status_code==404 and source['title'] not in response.text,response.text


def test_note_consent_and_revision_remain_live_after_selection(monkeypatch):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment(('code','tasks','memory','notes'))
    source=note(owner);chosen=ref(source);assert code.post('/api/context/preview',json=chosen).status_code==200
    response=run(code,tool(code),attachments=[chosen]);assert response.status_code==200,response.text
    with connection(user['id']) as db:db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s',(source['id'],))
    assert all(row['id']!=source['id'] for row in items(code))
    assert code.post('/api/context/preview',json=chosen).status_code==403
    monkeypatch.setattr('server.engine.respond',lambda *args:pytest.fail('No model after selected source consent is withdrawn'))
    execute(UUID(response.json()['id']))
    with connection(user['id']) as db:
        result=db.execute('SELECT state,result FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()
        assert result['state']!='completed' and not result['result']


def test_revoked_and_regranted_picker_device_does_not_revive_selected_tool(monkeypatch):
    from server.task_execution import execute
    from test_desktop_app_scopes import app_client
    owner,user,device,native,code,actor=environment(('code','tasks','memory','notes'))
    source=note(owner);chosen=ref(source);assert code.post('/api/context/preview',json=chosen).status_code==200
    response=run(code,tool(code),attachments=[chosen]);assert response.status_code==200,response.text
    revoke_and_regrant(owner,device)
    assert code.get('/api/context/sources').status_code==403
    monkeypatch.setattr('server.engine.respond',lambda *args:pytest.fail('No model after original picker authority changed'))
    execute(UUID(response.json()['id']))
    with connection(user['id']) as db:
        result=db.execute('SELECT state,result FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()
        assert result['state']=='cancelled' and not result['result']


def configure_files(owner,user,monkeypatch,tmp_path):
    root=tmp_path/'store';root.mkdir();(root/'.lumen-storage').write_text('code-sources')
    monkeypatch.setenv('LUMEN_STORAGE_ROOTS',json.dumps({'code-sources':{'path':str(root),'marker':'code-sources'}}))
    with connection() as db:db.execute('UPDATE users SET admin=true WHERE id=%s',(user['id'],))
    response=owner.post('/api/storage/targets',json={'name':'Lumen test sources','kind':'filesystem','root':'code-sources'})
    assert response.status_code==200,response.text
    for category in ('data','app_data'):
        saved=owner.put('/api/storage/classes/'+category,json={'target_id':response.json()['id']})
        assert saved.status_code==200,saved.text


def upload(owner,name,body,folder=None):
    response=owner.post('/api/files',data={'folder':folder} if folder else {},files={'file':(name,body,'text/plain')})
    assert response.status_code==200,response.text
    return response.json()


@pytest.mark.usefixtures('isolated_database')
def test_drive_and_photos_names_need_their_own_grants_in_addition_to_artifacts(monkeypatch,tmp_path):
    from test_desktop_app_scopes import app_client
    owner,user,device,native,code,actor=environment(('code','tasks','artifacts','drive'))
    configure_files(owner,user,monkeypatch,tmp_path)
    drive=upload(owner,'Lumen normal.txt',b'LUMEN-DRIVE-923')
    folder=owner.post('/api/file-folders',json={'name':'Lumen Photos'}).json()
    response=owner.put('/api/photos/settings',json={'enabled':True,'folder_id':folder['id']})
    assert response.status_code==200,response.text
    photo=upload(owner,'Lumen private photo text.txt',b'LUMEN-PHOTO-661',folder['id'])
    foreign,_=account();foreign_file=upload(foreign,'Lumen foreign.txt',b'LUMEN-FOREIGN-441')
    listed=items(code);assert any(row['id']==drive['id'] for row in listed)
    assert all(row['id']!=foreign_file['id'] for row in listed)
    for endpoint in ('capability','preview'):
        response=code.post('/api/context/'+endpoint,json=ref(foreign_file,'file'))
        assert response.status_code==404 and foreign_file['name'] not in response.text,response.text
    assert all(row['id']!=photo['id'] and row['title']!=photo['name'] for row in listed)
    for endpoint in ('capability','preview'):
        assert code.post('/api/context/'+endpoint,json=ref(drive,'file')).status_code==200
        denied=code.post('/api/context/'+endpoint,json=ref(photo,'file'))
        assert denied.status_code==403 and photo['name'] not in denied.text,denied.text
    path='/api/devices/'+device['id']+'/data-access';before=owner.get(path).json()
    owner.put(path,json={'areas':['code','tasks','artifacts','photos'],'revision':before['revision']}).raise_for_status()
    fresh=app_client(native,user,device,'code');listed=items(fresh)
    assert any(row['id']==photo['id'] for row in listed) and all(row['id']!=drive['id'] for row in listed)
    assert fresh.post('/api/context/preview',json=ref(photo,'file')).json()['text']=='LUMEN-PHOTO-661'
    assert fresh.post('/api/context/preview',json=ref(drive,'file')).status_code==403


@pytest.mark.usefixtures('isolated_database')
def test_selected_file_is_read_by_tool_and_automation_and_revocation_blocks_the_worker(monkeypatch,tmp_path):
    from server.task_execution import execute
    from test_desktop_code_http import create,run_to_completion
    from test_code_block_v3 import node,plan
    owner,user,device,native,code,actor=environment(('code','tasks','artifacts','drive','notes'))
    configure_files(owner,user,monkeypatch,tmp_path)
    file=upload(owner,'Lumen selected.txt',b'LUMEN-SOURCE-739');chosen=ref(file,'file')
    assert code.post('/api/context/capability',json=chosen).status_code==200
    automation=create(code,plan({'kind':'file','ref':chosen},node('save_note','Lumen file result')))
    assert run_to_completion(code,automation,testing=False)['state']=='completed'
    with connection(user['id']) as db:
        assert db.execute("SELECT body FROM documents WHERE title='Lumen file result'").fetchone()['body']=='LUMEN-SOURCE-739'
    response=run(code,tool(code),attachments=[chosen]);assert response.status_code==200,response.text
    contexts=read_with_worker(monkeypatch, 'lumen_files_read', file['id'])
    execute(UUID(response.json()['id']))
    assert len(contexts)==2 and file['id'] in contexts[0]
    assert 'LUMEN-SOURCE-739' in contexts[1]
    with connection(user['id']) as db:
        assert db.execute('SELECT name,state FROM assistant_tool_calls WHERE task_id=%s', (response.json()['id'],)).fetchall()==[{'name':'lumen_files_read','state':'completed'}]
    blocked=run(code,tool(code),attachments=[chosen]);assert blocked.status_code==200,blocked.text
    path='/api/devices/'+device['id']+'/data-access';before=owner.get(path).json()
    owner.put(path,json={'areas':['code','tasks','artifacts','notes'],'revision':before['revision']}).raise_for_status()
    monkeypatch.setattr('server.task_execution.respond',lambda *args:pytest.fail('No model after Drive grant was removed'))
    execute(UUID(blocked.json()['id']))
    with connection(user['id']) as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(blocked.json()['id'],)).fetchone()['state']=='cancelled'

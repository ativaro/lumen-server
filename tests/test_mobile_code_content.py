"""Native selections feed real flows; a displayed approval remains a write boundary."""
from server.data_ownership import DataOwner
import json
from uuid import uuid4

from server.db import connection
from test_code_project_runs import case
from test_code_project_readers import credential
from test_code_content_api import project_tasks
from test_code_block_v3 import node, plan
from test_code_runtime_v3 import entry, start, advance


def test_mobile_content_preview_and_approval_use_same_current_sources(case):
    pid,tasks=project_tasks(case[0])
    phone,user,_=credential(case,'mobile',['code','tasks','projects','notes'])
    blocks=[dict(kind='tasks',project_id=pid,scope='selected',ids=[tasks[0]['id']])]
    catalog=phone.get('/api/code-library/content/catalog',params=dict(kind='tasks',project_id=pid))
    assert catalog.status_code==200,catalog.text
    assert tasks[0]['id'] in {item['id'] for item in catalog.json()['items']}
    preview=phone.post('/api/code-library/content/preview',json=dict(blocks=blocks))
    assert preview.status_code==200,preview.text
    assert preview.json()['groups'][0]['items'][0]['title']==tasks[0]['title']
    item=entry(phone,plan(dict(kind='text',blocks=blocks),node('approval'),node('save_note','Mobile geprüft')))
    url,run,_=start(phone,item)
    run=advance(phone,url,run);run=advance(phone,url,run)
    assert run['state']=='waiting_approval'
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Mobile geprüft'").fetchone()
    stale=phone.post(url+'/'+run['id'],json=dict(revision=run['revision']-1,action='approve'))
    assert stale.status_code==409,stale.text
    run=advance(phone,url,run,'approve');run=advance(phone,url,run)
    assert run['state']=='completed'
    with connection(user['id']) as db:
        saved=db.execute("SELECT body FROM documents WHERE title='Mobile geprüft'").fetchone()
        assert tasks[0]['title'] in saved['body'] and tasks[1]['title'] not in saved['body']


def test_photos_only_context_can_be_sent_and_reclassified_source_cannot(isolated_database,monkeypatch,tmp_path):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants,file
    from test_photos import configure
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,phone,device=paired_mobile()
    photo=file(owner,'Library text.txt');folder=configure(owner,DataOwner(user['id']))
    with connection() as db:db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder,photo['id']))
    grants(owner,device,['tasks','photos'])
    body=dict(prompt='Lies die ausdrücklich ausgewählte Quelle',attachments=[photo],idempotency_key=str(uuid4()))
    response=phone.post('/api/tasks',json=body)
    assert response.status_code==200,response.text
    # Moving the selected source out of Photos makes the same grant insufficient.
    with connection() as db:db.execute('UPDATE files SET folder_id=NULL WHERE id=%s',(photo['id'],))
    response=phone.post('/api/tasks',json={**body,'idempotency_key':str(uuid4())})
    assert response.status_code==403,response.text

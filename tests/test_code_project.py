from uuid import uuid4
import pytest
from test_auth import account
from server.db import connection
pytestmark=pytest.mark.usefixtures('isolated_database')


def test_project_draft_and_historical_conversation_survive_disabled_coding():
    a,user=account();b,_=account();entry=a.post('/api/code-library',json=dict(kind='code',title='Code',definition={'prompt':'Ändere das Beispiel.'})).json();url='/api/code-library/'+entry['id']
    body={k:entry[k] for k in ('kind','title','description','definition','project_id','revision')};body['definition']['draft_prompt']='Private nächste Änderung';saved=a.put(url,json=body);assert saved.status_code==200;entry=saved.json()
    assert b.get(url).status_code==404
    request=dict(input='Erster Auftrag',revision=entry['revision'],idempotency_key=uuid4().hex)
    assert a.post(url+'/runs',json=request).status_code==503
    assert a.get(url).json()['definition']['draft_prompt']=='Private nächste Änderung'
    assert b.post(url+'/runs',json=request).status_code==404
    # Historical discussions remain real conversations; they are not coding execution.
    task=a.post('/api/tasks',json=dict(prompt='Historical Code conversation',idempotency_key=uuid4().hex)).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Erstes Ergebnis' WHERE id=%s",(task['id'],))
        db.execute('UPDATE code_library SET last_task=%s WHERE id=%s',(task['id'],entry['id']))
    assert a.get(url).json()['last_task']==task['id']
    follow=dict(parent_id=task['id'],prompt='Zweite Besprechung',idempotency_key=uuid4().hex)
    r=a.post('/api/tasks',json=follow);assert r.status_code==200,r.text;next=r.json();assert next['parent_id']==task['id'] and next['conversation_id']==task['conversation_id']
    assert a.post('/api/tasks',json=follow).json()['id']==next['id']
    assert a.post('/api/tasks',json={**follow,'idempotency_key':uuid4().hex}).status_code==409
    assert b.post('/api/tasks',json=follow).status_code==404


def test_legacy_code_caller_does_not_clear_a_new_editors_saved_draft():
    a,_=account()
    entry=a.post('/api/code-library',json=dict(kind='code',title='Code',definition={'prompt':'Prüfe den Code.','draft_prompt':'Noch nicht gesendeter Entwurf'})).json()
    url='/api/code-library/'+entry['id']
    r=a.post(url+'/runs',json=dict(input='Auftrag aus einem älteren Fenster',idempotency_key=uuid4().hex))
    assert r.status_code==503,r.text
    assert a.get(url).json()['definition']['draft_prompt']=='Noch nicht gesendeter Entwurf'

"""Expired Code turns; restarting the project runtime itself is covered in test_rust_code_runtime_service.py."""
from uuid import uuid4
from server.db import connection
from test_code_followups import prepared


def test_expired_turn_blocks_queued_followups_until_explicit_continuation(isolated_database,code_runtime,monkeypatch):
    from native_worker import recover_expired
    from server import photo_jobs
    monkeypatch.setattr(photo_jobs,'cleanup_finished',lambda db:None)
    client,user,entry,base=prepared(monkeypatch)
    body=dict(entry_revision=1,prompt='A deliberate change',mode='build',session_id='ses_test')
    first=client.post(base+'/turns',json=body|{'idempotency_key':str(uuid4())}).json()['id']
    second=client.post(base+'/turns',json=body|{'prompt':'Queued correction','idempotency_key':str(uuid4())}).json()['id']
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()-interval '1 minute' WHERE id=%s",(first,))
        recover_expired(db)
        states={str(row['id']):row['state'] for row in db.execute('SELECT id,state FROM tasks WHERE id=ANY(%s)',([first,second],))}
    assert states=={first:'interrupted',second:'interrupted'}
    response=client.post(base+'/turns',json=body|{'prompt':'Inspect the state, then continue','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text

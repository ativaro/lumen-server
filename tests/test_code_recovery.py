import io
from urllib.error import HTTPError
from uuid import uuid4
from server import code_evidence, code_workload_client
from server.code_runner import Projects
from server.db import connection
from test_code_external_execution import ssh_target
from test_code_followups import prepared


def test_completed_process_reopens_without_executing_again(ssh_target):
    projects=Projects(ssh_target.root.parents[1])
    (ssh_target.root/'.ready').write_text('fixture')
    identity=projects.run(ssh_target,'printf once >> count',title='One deliberate write')
    box=projects.job(ssh_target,identity)['process'].box
    assert code_workload_client.Process(box,identity,io.BytesIO()).wait(timeout=20)==0
    box['service'].terminate()
    recovered=Projects(ssh_target.root.parents[1])
    second=recovered.workload(ssh_target)
    try:
        rows=code_workload_client.request(second,'GET','/jobs')['items']
        assert rows[0]['id']==identity and rows[0]['exit_code']==0
        assert rows[0]['title']=='One deliberate write'
        assert code_workload_client.Process(second,identity,io.BytesIO()).wait(timeout=2)==0
        assert (ssh_target.working/'count').read_text()=='once'
    finally:second['service'].terminate()


def test_missing_final_receipt_is_interrupted_not_success(ssh_target):
    projects=Projects(ssh_target.root.parents[1]);(ssh_target.root/'.ready').write_text('fixture')
    identity=projects.run(ssh_target,'printf once >> count')
    box=projects.job(ssh_target,identity)['process'].box
    assert code_workload_client.Process(box,identity,io.BytesIO()).wait(timeout=20)==0
    box['service'].terminate()
    receipt=ssh_target.root/'jobs'/'build'/(identity+'.receipt.json')
    code_evidence.save(receipt,{'state':'running','target':'builder'})
    recovered=Projects(ssh_target.root.parents[1]);second=recovered.workload(ssh_target)
    try:
        row=code_workload_client.request(second,'GET','/jobs')['items'][0]
        assert row['exit_code']==125 and row['evidence']['state']=='interrupted'
        assert (ssh_target.working/'count').read_text()=='once'
    finally:second['service'].terminate()


def test_missing_process_cannot_be_success(monkeypatch):
    def gone(*args,**kwargs):raise HTTPError('http://test',410,'gone',{},None)
    monkeypatch.setattr(code_workload_client,'request',gone)
    assert code_workload_client.Process({},'missing',None).poll()==125


def test_expired_turn_blocks_queued_followups_until_explicit_continuation(isolated_database,monkeypatch):
    from server.worker import recover_expired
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

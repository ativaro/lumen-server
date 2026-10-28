import io
from server import code_evidence
from server.code_runner import Projects
from server.code_workload_client import Process, request
from test_code_external_execution import ssh_target


def test_real_execution_receipts_match_input_and_detect_changes(ssh_target):
    projects=Projects(ssh_target.root.parents[1])
    (ssh_target.root/'.ready').write_text('fixture')
    (ssh_target.working/'input.txt').write_text('verified input')
    before=code_evidence.current(ssh_target.working)
    try:
        for command, expected in [('test -f input.txt',0),('exit 7',7),('printf changed > input.txt',0)]:
            identity=projects.run(ssh_target,command)
            process=projects.job(ssh_target,identity)['process']
            assert Process(process.box,identity,io.BytesIO()).wait(timeout=20)==expected
            evidence=request(process.box,'GET','/jobs/'+identity)['evidence']
            assert evidence['input']==before
            assert evidence['target']=='builder' and evidence['state']=='complete'
            assert evidence['exit_code']==expected
        assert code_evidence.current(ssh_target.working)!=before
        assert evidence['output']==code_evidence.current(ssh_target.working)
    finally:
        for box in projects.boxes.values():box['service'].terminate()


def test_native_shell_jobs_are_visible_with_evidence(ssh_target):
    projects=Projects(ssh_target.root.parents[1])
    box=projects.workload(ssh_target)
    try:
        identity=request(box,'POST','/jobs',{'command':'printf native','directory':str(ssh_target.working)})['id']
        assert Process(box,identity,io.BytesIO()).wait(timeout=20)==0
        rows=request(box,'GET','/jobs')['items']
        assert rows[0]['id']==identity and rows[0]['evidence']['exit_code']==0
        assert projects.job(ssh_target,identity)['id']==identity
    finally:box['service'].terminate()

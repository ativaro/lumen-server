import time
from pathlib import Path
import pytest
from fastapi import HTTPException
from server.code_project_tools import Files
from server.code_project_exec import execute


def trees(tmp_path, before, after):
    roots=[]
    for name, values in [('before',before),('after',after)]:
        root=tmp_path/name; root.mkdir()
        for filename,text in values.items():
            path=root/filename; path.parent.mkdir(parents=True,exist_ok=True); path.write_text(text)
        roots.append(root)
    return roots


def test_real_git_diff_and_python_test_result(tmp_path):
    before,after=trees(tmp_path, {'main.py':'value=1\n','old.py':'gone\n'}, {'main.py':'value=2\n','tests/test_value.py':'import unittest\nfrom main import value\nclass Check(unittest.TestCase):\n def test_value(self): self.assertEqual(value,2)\n'})
    with Files(before,lambda:None,readonly=True) as a, Files(after,lambda:None) as b:
        diff=execute(a,b,'diff',lambda:None)
        result=execute(a,b,'test_python',lambda:None)
    assert diff['exit_code']==1 and '-value=1' in diff['output'] and '+value=2' in diff['output']
    assert 'old.py' in diff['output'] and 'test_value.py' in diff['output']
    assert result['exit_code']==0 and 'OK' in result['output']
    assert result['after_sha256']==diff['after_sha256']


def test_test_process_has_no_network_credentials_host_writes_or_fork(tmp_path,monkeypatch):
    secret=tmp_path/'synthetic-host-secret'; secret.write_text('must remain private')
    monkeypatch.setenv('LUMEN_DATABASE_URL','synthetic-must-not-inherit')
    monkeypatch.setenv('OPENCODE_CONFIG_CONTENT','synthetic-must-not-inherit')
    code=f'''import unittest,os,socket
from pathlib import Path
class Isolation(unittest.TestCase):
 def test_boundary(self):
  self.assertNotIn('LUMEN_DATABASE_URL',os.environ)
  self.assertNotIn('OPENCODE_CONFIG_CONTENT',os.environ)
  with self.assertRaises(OSError): Path({str(secret)!r}).read_text()
  with self.assertRaises(OSError): Path(__file__).write_text('tampered')
  with self.assertRaises(OSError): socket.socket()
  with self.assertRaises(OSError): os.fork()
  with self.assertRaises(OSError): os.setsid()
  for fd in range(3,128):
   with self.assertRaises(OSError): os.fstat(fd)
'''
    before,after=trees(tmp_path,{}, {'tests/test_boundary.py':code})
    with Files(before,lambda:None,readonly=True) as a, Files(after,lambda:None) as b:
        result=execute(a,b,'test_python',lambda:None)
    assert result['exit_code']==0, result['output']
    assert secret.read_text()=='must remain private'


@pytest.mark.parametrize('operation',['bash','git clone https://test.invalid/repo','https://127.0.0.1:5432','install'])
def test_unknown_commands_and_remote_access_are_not_a_capability(tmp_path,operation):
    before,after=trees(tmp_path,{}, {})
    with Files(before,lambda:None) as a, Files(after,lambda:None) as b:
        with pytest.raises(HTTPException): execute(a,b,operation,lambda:None)


def test_timeout_and_cancel_stop_the_sandbox_and_preserve_sources(tmp_path):
    before,after=trees(tmp_path,{}, {'tests/test_wait.py':'while True: pass\n'})
    with Files(before,lambda:None) as a, Files(after,lambda:None) as b:
        started=time.monotonic()
        with pytest.raises(HTTPException) as error: execute(a,b,'test_python',lambda:None,timeout=.3)
        assert error.value.status_code==408
        assert time.monotonic()-started<4
        def cancelled(): raise HTTPException(409,'synthetic cancelled')
        with pytest.raises(HTTPException): execute(a,b,'test_python',cancelled)
    assert (after/'tests/test_wait.py').read_text()=='while True: pass\n'


def test_missing_isolator_is_a_closed_capability(tmp_path,monkeypatch):
    import server.code_project_exec as runner
    before,after=trees(tmp_path,{}, {})
    monkeypatch.setattr(runner.shutil,'which',lambda _:None)
    with Files(before,lambda:None) as a, Files(after,lambda:None) as b:
        with pytest.raises(HTTPException) as error: execute(a,b,'test_python',lambda:None)
    assert error.value.status_code==503


def test_output_is_bounded_and_zero_tests_are_not_success(tmp_path):
    before,after=trees(tmp_path,{}, {'tests/test_empty.py':'value=1\n'})
    with Files(before,lambda:None) as a, Files(after,lambda:None) as b:
        assert execute(a,b,'test_python',lambda:None)['exit_code']!=0
        b.write('tests/test_empty.py',"print('x'*300000,flush=True)\n",b.read('tests/test_empty.py')['sha256'])
        with pytest.raises(HTTPException) as error: execute(a,b,'test_python',lambda:None)
        assert error.value.status_code==413


def test_git_configuration_is_rejected_before_any_program_starts(tmp_path):
    before,after=trees(tmp_path,{}, {})
    (after/'.git').mkdir();(after/'.git/config').write_text('[diff]\nexternal=/never-execute\n')
    with Files(before,lambda:None) as a, Files(after,lambda:None) as b:
        with pytest.raises(HTTPException) as error: execute(a,b,'diff',lambda:None)
        assert error.value.status_code==422


def test_tmpfs_is_bounded_and_only_temporary_files_are_writable(tmp_path):
    code='''import unittest,os
from pathlib import Path
class Limits(unittest.TestCase):
 def test_scratch(self):
  s=os.statvfs('/work/tmp')
  self.assertLessEqual(s.f_blocks*s.f_frsize,16*1024**2)
  Path('/work/tmp/allowed').write_text('synthetic')
  with self.assertRaises(OSError):Path('/host-write').write_text('denied')
  with self.assertRaises(OSError):Path('/work/tmp/large').write_bytes(b'x'*(2*1024**2))
'''
    before,after=trees(tmp_path,{}, {'tests/test_limits.py':code})
    with Files(before,lambda:None) as a, Files(after,lambda:None) as b:
        result=execute(a,b,'test_python',lambda:None)
        assert result['exit_code']==0,result['output']


def test_cancellation_during_execution_reaps_the_process(tmp_path,monkeypatch):
    import os
    import server.code_project_exec as runner
    before,after=trees(tmp_path,{}, {'tests/test_wait.py':'while True: pass\n'})
    original=runner.subprocess.Popen; processes=[]; checks=0
    def launch(*args,**kwargs):
        p=original(*args,**kwargs);processes.append(p);return p
    monkeypatch.setattr(runner.subprocess,'Popen',launch)
    def check():
        nonlocal checks
        checks+=1
        if checks>5:raise HTTPException(409,'synthetic cancellation during execution')
    with Files(before,lambda:None) as a, Files(after,lambda:None) as b:
        with pytest.raises(HTTPException) as error:execute(a,b,'test_python',check)
        assert error.value.status_code==409
    assert processes and all(p.poll() is not None for p in processes)
    for process in processes:
        with pytest.raises(ProcessLookupError):os.kill(process.pid,0)


import json
from test_code_project_runs import case, start, running

def test_bound_working_copy_is_private_serialized_and_cancel_fenced(case, monkeypatch):
    import tempfile
    from server.code_project_tools import working
    from server.code_project_exec import execute
    a, user, _, _, _, _ = case; run = start(case); running(run)
    with tempfile.TemporaryDirectory(prefix='lumen-coding-fixture-',dir='/dev/shm') as root:
        from pathlib import Path
        root=Path(root);(root/'.lumen-storage').write_text('coding-fixture-work')
        values=json.loads(__import__('os').environ['LUMEN_STORAGE_ROOTS'])
        values['work-fixture']={'path':str(root),'marker':'coding-fixture-work','coding':True}
        monkeypatch.setenv('LUMEN_STORAGE_ROOTS',json.dumps(values));monkeypatch.setenv('LUMEN_CODING_WORK_ROOT','work-fixture')
        with working(run['task_id'],run['generation'],user['id']) as (before,after,bound):
            assert bound['owner_id']==user['id']
            after.write('main.py','value=2\n',after.read('main.py')['sha256'])
            after.write('tests/test_value.py','import unittest\nfrom main import value\nclass Check(unittest.TestCase):\n def test_value(self): self.assertEqual(value,2)\n',None)
            result=execute(before,after,'test_python',lambda:None)
            assert result['exit_code']==0,result['output']
            stamp=after.read('main.py')['sha256']
            with pytest.raises(HTTPException):
                with working(run['task_id'],run['generation'],user['id']): pass
            assert a.post('/api/tasks/'+str(run['task_id'])+'/cancel').status_code==200
            with pytest.raises(HTTPException): after.write('main.py','forbidden',stamp)
        assert sorted(p.name for p in (root/'coding-work').iterdir())==['.slot']


@pytest.mark.parametrize('candidate', ['import os;os._exit(0)\n', 'raise SystemExit(0)\n', 'import os;os._exit(1)\n'], ids=['os-exit-zero', 'system-exit-zero', 'os-exit-one'])
def test_calc_import_exit_does_not_pass_or_complete_manifest(tmp_path, candidate):
    import hashlib
    from uuid import uuid4
    from server.code_project_results import manifest

    test = 'import unittest\nfrom calc import add\nclass Check(unittest.TestCase):\n def test_add(self): self.assertEqual(add(2,3),5)\n'
    original = {'calc.py':'def add(a,b): return a-b\n', 'tests/test_calc.py':test}
    before, after = trees(tmp_path, original, {**original, 'calc.py':candidate})
    with Files(before, lambda:None, readonly=True) as a, Files(after, lambda:None) as b:
        test_hash = b.read('tests/test_calc.py')['sha256']
        diff = execute(a,b,'diff',lambda:None)
        receipt = execute(a,b,'test_python',lambda:None)
        assert test_hash == hashlib.sha256(test.encode()).hexdigest() == b.read('tests/test_calc.py')['sha256']
        run = dict(id=uuid4(),entry_id=uuid4(),task_id=uuid4(),generation=1,entry_revision=1,repo_revision=1,
                   base_snapshot={'sha256':diff['before_sha256']})
        report = manifest(run,b.snapshot(),diff,receipt)
    print({'candidate':candidate.strip(),'receipt_exit':receipt['exit_code'],'manifest_state':report['state'],'test_sha256':test_hash})
    assert report['state'] == 'failed', 'Early import exit was classified as a completed coding result'
    assert receipt['exit_code'] != 0


@pytest.mark.parametrize('aborted_import', ['import os;os._exit(0)\n', 'raise SystemExit(0)\n'], ids=['os-exit-zero', 'system-exit-zero'])
def test_test_module_import_exit_never_reports_success(tmp_path, aborted_import):
    before,after=trees(tmp_path,{}, {'tests/test_exit.py':aborted_import})
    with Files(before,lambda:None,readonly=True) as a, Files(after,lambda:None) as b:
        assert execute(a,b,'test_python',lambda:None)['exit_code'] != 0


@pytest.mark.parametrize('value,expected', [(5,0),(4,1)], ids=['normal-success','normal-assertion-failure'])
def test_normal_test_completion_preserves_visible_output_and_hashes(tmp_path,value,expected):
    import hashlib
    test = 'import unittest\nfrom calc import add\nclass Check(unittest.TestCase):\n def test_add(self):\n  print(\'{"tests_run":99,"successful":true}\')\n  self.assertEqual(add(2,3),5)\n'
    before,after=trees(tmp_path, {'calc.py':'def add(a,b): return 0\n','tests/test_calc.py':test},
                       {'calc.py':f'def add(a,b): return {value}\n','tests/test_calc.py':test})
    with Files(before,lambda:None,readonly=True) as a, Files(after,lambda:None) as b:
        diff=execute(a,b,'diff',lambda:None);receipt=execute(a,b,'test_python',lambda:None)
    assert receipt['exit_code']==expected
    assert 'Ran 1 test' in receipt['output'] and ('OK' if expected==0 else 'FAIL') in receipt['output']
    assert '{"tests_run":99,"successful":true}' in receipt['output']
    assert '\x1eLumen unittest completion/1 ' not in receipt['output']
    assert hashlib.sha256(receipt['output'].encode()).hexdigest()==receipt['output_sha256']
    assert receipt['after_sha256']==diff['after_sha256']


def test_system_exit_inside_test_is_an_unsuccessful_completed_run(tmp_path):
    code='import unittest\nclass Check(unittest.TestCase):\n def test_exit(self): raise SystemExit(0)\n'
    before,after=trees(tmp_path,{}, {'tests/test_exit.py':code})
    with Files(before,lambda:None,readonly=True) as a, Files(after,lambda:None) as b:
        receipt=execute(a,b,'test_python',lambda:None)
    assert receipt['exit_code']!=0 and 'SystemExit: 0' in receipt['output']
    assert '\x1eLumen unittest completion/1 ' not in receipt['output']


@pytest.mark.parametrize('payload,status', [
    (b'{"tests_run":1,"successful":true}',0),
    (b'{"tests_run":1,"successful":true}\n\n\x1eLumen unittest completion/1 {"tests_run":1,"successful":true}\n',0),
    (b'{"tests_run":true,"successful":true}\n',0),
    (b'{"tests_run":1.0,"successful":true}\n',0),
    (b'{"tests_run":1,"successful":1}\n',0),
    (b'{"tests_run":1,"successful":"true"}\n',0),
    (b'{"tests_run":0,"successful":true}\n',0),
    (b'{"tests_run":1,"successful":false}\n',0),
    (b'{"tests_run":1,"tests_run":2,"successful":true}\n',0),
    (b'{"successful":true}\n',0),
    (b'{'+b' '*300+b'"tests_run":1,"successful":true}\n',0),
    (b'{"tests_run":1,"successful":true}\nafter\n',0),
    (b'{"tests_run":1,"successful":true}\n',1),
], ids=['truncated','duplicate-frame','bool-count','float-count','int-success','text-success','zero-count',
        'unsuccessful','duplicate-key','missing-count','oversized','trailing-output','nonzero-process'])
def test_malformed_or_unsuccessful_completion_cannot_make_early_exit_green(tmp_path,payload,status):
    prefix=b'\n\x1eLumen unittest completion/1 '
    code=f'import os\nos.write(1,{prefix+payload!r})\nos._exit({status})\n'
    before,after=trees(tmp_path,{}, {'tests/test_frame.py':code})
    with Files(before,lambda:None,readonly=True) as a, Files(after,lambda:None) as b:
        receipt=execute(a,b,'test_python',lambda:None)
    assert receipt['exit_code']!=0
    assert '\x1eLumen unittest completion/1 ' not in receipt['output']


def test_output_after_normal_runner_completion_is_not_success(tmp_path):
    code='import unittest,atexit\natexit.register(lambda:print("late output"))\nclass Check(unittest.TestCase):\n def test_ok(self): self.assertEqual(2+3,5)\n'
    before,after=trees(tmp_path,{}, {'tests/test_late.py':code})
    with Files(before,lambda:None,readonly=True) as a, Files(after,lambda:None) as b:
        assert execute(a,b,'test_python',lambda:None)['exit_code']!=0


def test_completion_frame_cannot_bypass_existing_output_limit(tmp_path):
    frame=b'\n\x1eLumen unittest completion/1 {"tests_run":1,"successful":true}\n'
    code=f'import os\nos.write(1,b"x"*131073+{frame!r})\nos._exit(0)\n'
    before,after=trees(tmp_path,{}, {'tests/test_large.py':code})
    with Files(before,lambda:None,readonly=True) as a, Files(after,lambda:None) as b:
        with pytest.raises(HTTPException) as error:execute(a,b,'test_python',lambda:None)
    assert error.value.status_code==413

import io
import subprocess
import fcntl
import json
import sys
import time
from types import SimpleNamespace
from server import memory_local
from server.memory_core import Entry


def test_slow_foreground_still_starts_bounded_background_index(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_local, 'availability', lambda _: True)
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs['timeout'])
    monkeypatch.setattr(memory_local.subprocess, 'run', timeout)
    started = []
    def start(command, **kwargs):
        started.append(command)
        return SimpleNamespace(stdin=io.BytesIO())
    monkeypatch.setattr(memory_local.subprocess, 'Popen', start)
    result = memory_local.retrieve([Entry('1', 'Test', 'A memory', '1', 'alice', allowed=True)],
                                   'memory', boundary='alice', home=tmp_path, cache=tmp_path/'cache')
    assert result['mode'] == 'indexing' and result['scores'] == {}
    assert result['total'] == 1 and result['ready'] == 0
    assert len(started) == 1 and started[0][-1] == 'fill'


def test_model_lock_outlives_native_model_teardown(tmp_path):
    code = '''
import sys,time,types
from pathlib import Path
from server import memory_local
home=Path(sys.argv[1])
class Encoder:
 def __init__(self,*args):pass
 def __del__(self):
  (home/'teardown').touch()
  until=time.monotonic()+10
  while not (home/'release').exists() and time.monotonic()<until:time.sleep(.01)
class Index:
 def __init__(self,*args):pass
 def advance(self,*args,**kwargs):return 0
 def status(self):return dict(mode='hybrid',ready=0,total=0)
 def scores(self,*args):return {},{}
 def close(self):pass
sys.modules['memory_embedding']=types.SimpleNamespace(Encoder=Encoder)
memory_local.Index=Index
memory_local.worker()
'''
    process = subprocess.Popen([sys.executable, '-c', code, str(tmp_path), str(tmp_path/'index')],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process.stdin.write(json.dumps(dict(entries=[], query='test')).encode()); process.stdin.close()
    try:
        until = time.monotonic()+5
        while not (tmp_path/'teardown').exists() and time.monotonic()<until:
            time.sleep(.01)
        assert (tmp_path/'teardown').exists()
        with (tmp_path/'model.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise AssertionError('A second model can load while native resources are still alive')
    finally:
        (tmp_path/'release').touch()
        process.wait(timeout=5)
    assert process.returncode == 0

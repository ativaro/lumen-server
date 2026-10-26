"""Real kernel checks in a child: never restrict the test runner."""

import os
from pathlib import Path
import subprocess
import sys


def test_code_engine_pipes_do_not_grant_metadata_or_other_process_access(tmp_path):
    own=tmp_path/'own';own.mkdir()
    foreign=tmp_path/'foreign';foreign.write_text('private');foreign.chmod(0o600)
    script='''
import os,socket,sys
from pathlib import Path
from server.sandbox import restrict
own,foreign,parent=sys.argv[1:]
restrict(own,sys.executable,19284,native_pipes=True)
a,b=socket.socketpair();a.send(b'ok');assert b.recv(2)==b'ok';a.close();b.close()
for action in (lambda:Path(foreign).read_text(),lambda:os.chmod(foreign,0o777),
               lambda:Path('/proc',parent,'environ').read_text(),lambda:os.kill(int(parent),0),
               lambda:socket.socketpair(type=socket.SOCK_DGRAM)):
 try:action()
 except PermissionError:pass
 else:raise AssertionError('Isolation bypass')
'''
    result=subprocess.run([sys.executable,'-c',script,str(own),str(foreign),str(os.getpid())],
        cwd=Path(__file__).parents[1],capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stderr
    assert foreign.stat().st_mode&0o777==0o600


def test_engine_process_cannot_read_other_context_or_use_its_ports(tmp_path):
    own = tmp_path / "own"
    own.mkdir()
    foreign = tmp_path / "foreign"
    foreign.write_text("foreign secret")
    (own / "escape").symlink_to(foreign)
    script = """
import os, socket, sys, ctypes, platform
libc=ctypes.CDLL(None, use_errno=True)
from pathlib import Path
from server.sandbox import restrict
own, foreign, parent = sys.argv[1:]
restrict(own, sys.executable, 19283)
Path(own, 'cache').write_text('own cache')
assert Path(own, 'cache').read_text() == 'own cache'
def denied(operation):
    try: operation()
    except PermissionError: return
    raise AssertionError('Sandbox escape')
denied(lambda: Path(foreign).read_text())
denied(lambda: Path(own, 'escape').read_text())
denied(lambda: Path('/proc', parent, 'environ').read_text())
denied(lambda: os.chmod(foreign, 0o777))
denied(lambda: os.kill(int(parent), 0))
denied(lambda: socket.socket(socket.AF_UNIX))
denied(lambda: socket.socketpair())
number=41 if platform.machine()=='x86_64' else 198
assert libc.syscall(number,ctypes.c_uint64((1<<32)|1),1,0)==-1 and ctypes.get_errno()==1
denied(lambda: socket.create_connection(('127.0.0.1', 18443), timeout=1))
denied(lambda: socket.create_connection(('127.0.0.1', 5432), timeout=1))
s = socket.socket(); s.bind(('127.0.0.1', 19283)); s.close()
print('kernel isolation passed')
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(own), str(foreign), str(os.getpid())],
        cwd=Path(__file__).parents[1],
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "kernel isolation passed" in result.stdout


def test_offline_speech_scope_has_no_network_and_read_only_model(tmp_path):
    import subprocess
    import sys

    root = tmp_path / "own"
    root.mkdir()
    model = tmp_path / "model.bin"
    model.write_text("public test model")
    script = """
import socket,sys
from pathlib import Path
from server.sandbox import restrict
root,model=sys.argv[1:]
restrict(root,sys.executable,0,read_only=(model,),network=False)
assert Path(model).read_text()=='public test model'
try:Path(model).write_text('changed')
except PermissionError:pass
else:raise AssertionError('Model was writable')
for family in (socket.AF_INET,socket.AF_INET6,socket.AF_UNIX):
 try:socket.socket(family)
 except PermissionError:pass
 else:raise AssertionError('Network allowed')
print('offline boundary passed')
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(root), str(model)], capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr
    assert model.read_text() == "public test model"


def test_native_scope_can_only_connect_to_its_assigned_tool_port(tmp_path):
    import socket

    with socket.socket() as own, socket.socket() as foreign:
        own.bind(("127.0.0.1", 0))
        foreign.bind(("127.0.0.1", 0))
        own.listen()
        foreign.listen()
        script = """
import socket, sys
from server.sandbox import restrict
root, own, foreign = sys.argv[1:]
restrict(root, sys.executable, 19283, tool_port=int(own))
socket.create_connection(('127.0.0.1', int(own)), timeout=1).close()
try: socket.create_connection(('127.0.0.1', int(foreign)), timeout=1)
except PermissionError: pass
else: raise AssertionError('Another task tool port was reachable')
"""
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                str(tmp_path),
                str(own.getsockname()[1]),
                str(foreign.getsockname()[1]),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr


def test_native_subprocess_pairs_cannot_reach_foreign_unix_sockets(tmp_path):
    import socket
    from uuid import uuid4

    own = tmp_path / "own"
    own.mkdir()
    path = str(tmp_path / "foreign.sock")
    abstract = "lumen-native-" + uuid4().hex
    with (
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as foreign,
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as hidden,
    ):
        foreign.bind(path)
        hidden.bind("\0" + abstract)
        script = r"""
import os,socket,sys
from server.sandbox import restrict
root,path,abstract=sys.argv[1:]
restrict(root,sys.executable,19283,tool_port=19284)
def denied(fn):
 try: fn()
 except PermissionError: return
 raise AssertionError('Foreign socket was reachable')
a,b=socket.socketpair()
a.send(b'child pipe'); assert b.recv(10)==b'child pipe'
a.close();b.close()
denied(lambda: socket.socket(socket.AF_UNIX))
denied(lambda: socket.socketpair(socket.AF_INET))
def probe():
 for target in (path,'\0'+abstract):
  denied(lambda: socket.socketpair(type=socket.SOCK_DGRAM))
  denied(lambda: socket.socketpair(type=socket.SOCK_SEQPACKET))
probe()
pid=os.fork()
if pid==0:
 probe();os._exit(0)
assert os.waitpid(pid,0)[1]==0
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(own), path, abstract],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr

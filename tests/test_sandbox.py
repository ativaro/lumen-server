"""Real kernel checks in a child: never restrict the test runner."""

import os
from pathlib import Path
import subprocess
import sys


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

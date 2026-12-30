"""Real kernel checks of `lumen-backend isolate`, each in a child: never restrict the test runner.

Every boundary scenario runs twice, behind the Rust launcher and behind `server/sandbox.py`, and must
end the same way. The Python side leaves with the last Python helper that imports the sandbox."""
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys

import pytest

from native_worker import binary

ROOT = Path(__file__).resolve().parents[1]
# The isolated program may read /usr only; a virtual environment's interpreter lives elsewhere.
PYTHON = next(p for p in (os.path.realpath(sys.executable), "/usr/local/bin/python3", "/usr/bin/python3")
              if p.startswith("/usr/") and os.path.exists(p))
HELPERS = '''
import ctypes, os, platform, socket, sys
from pathlib import Path
libc = ctypes.CDLL(None, use_errno=True)
def denied(operation):
    try: operation()
    except PermissionError: return
    raise AssertionError('Isolation bypass: ' + operation.__code__.co_consts[-1].__repr__())
def number(x86, arm): return x86 if platform.machine() == 'x86_64' else arm
'''


def run(implementation, scope, body, *arguments, root, extra=None, timeout=20):
    """The scenario `body` behind one of the two launchers; `scope` uses the names of `restrict`."""
    script = HELPERS + body
    if implementation == "python":
        prelude = ("import sys;sys.path.insert(0,%r);from server.sandbox import restrict;"
                   "restrict(%r,sys.executable,%r,**%r)\n" % (str(ROOT), str(root), scope.get("port", 0),
                                                              {k: v for k, v in scope.items() if k != "port"}))
        command = [PYTHON, "-c", prelude + script, *map(str, arguments)]
    else:
        spec = dict(root=str(root), binary=PYTHON, argv=[PYTHON, "-I", "-c", script, *map(str, arguments)],
                    scope={"network": True, **scope}, **(extra or {}))
        command = [str(binary()), "isolate", json.dumps(spec)]
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


def passed(result):
    assert result.returncode == 0, result.stderr[-2000:]


BOTH = pytest.mark.parametrize("implementation", ["rust", "python"])


@BOTH
def test_engine_scope_reads_only_its_context_and_reaches_only_its_ports(implementation, tmp_path):
    own = tmp_path / "own"; own.mkdir()
    foreign = tmp_path / "foreign"; foreign.write_text("foreign secret"); foreign.chmod(0o600)
    (own / "escape").symlink_to(foreign)
    passed(run(implementation, dict(port=19283), '''
own, foreign, parent = sys.argv[1:]
Path(own, 'cache').write_text('own cache')
assert Path(own, 'cache').read_text() == 'own cache'
denied(lambda: Path(foreign).read_text())
denied(lambda: Path(own, 'escape').read_text())
denied(lambda: Path('/etc/passwd').read_text())
denied(lambda: Path(foreign).with_name('created').write_text('outside'))
denied(lambda: Path('/proc', parent, 'environ').read_text())
denied(lambda: os.kill(int(parent), 0))
denied(lambda: socket.socket(socket.AF_UNIX))
denied(lambda: socket.socketpair())
# The kernel reads the socket domain as an int: the high half must not hide AF_UNIX.
assert libc.syscall(number(41, 198), ctypes.c_uint64((1 << 32) | 1), 1, 0) == -1 and ctypes.get_errno() == 1
denied(lambda: socket.create_connection(('127.0.0.1', 18443), timeout=1))
denied(lambda: socket.create_connection(('127.0.0.1', 5432), timeout=1))
s = socket.socket(); s.bind(('127.0.0.1', 19283)); s.close()
s = socket.socket()
denied(lambda: s.bind(('127.0.0.1', 19299)))
''', own, foreign, os.getpid(), root=own))
    assert foreign.read_text() == "foreign secret" and not (tmp_path / "created").exists()


@BOTH
def test_metadata_and_foreign_process_calls_are_denied_even_inside_the_own_folder(implementation, tmp_path):
    own = tmp_path / "own"; own.mkdir()
    passed(run(implementation, dict(port=19283), '''
own = sys.argv[1]
mine = Path(own, 'mine'); mine.write_text('x')
before = mine.stat()
denied(lambda: os.chmod(mine, 0o777))
denied(lambda: os.chown(mine, os.getuid(), os.getgid()))
denied(lambda: os.utime(mine, (1, 1)))
denied(lambda: os.setxattr(mine, 'user.lumen', b'1'))
handle = os.open(mine, os.O_RDWR)
denied(lambda: os.fchmod(handle, 0o777))
after = mine.stat()
assert (before.st_mode, before.st_mtime_ns) == (after.st_mode, after.st_mtime_ns)
# ptrace, pidfd_getfd, process_vm_readv, SysV IPC, io_uring: EPERM by number, whatever the arguments.
for call in (number(101, 117), 438, number(310, 270), number(29, 194), number(68, 186), number(64, 190), 425):
    assert libc.syscall(call, 0, 0, 0, 0) == -1 and ctypes.get_errno() == 1, call
''', own, root=own))


def test_newer_calls_by_path_are_closed_like_the_older_ones(tmp_path):
    """setxattrat, removexattrat (Linux 6.13) and file_setattr (6.17) change a file by its path, which Landlock does
    not see. Only the Rust launcher knows them."""
    own = tmp_path / "own"; own.mkdir()
    passed(run("rust", dict(port=19283), '''
mine = Path(sys.argv[1], 'mine'); mine.write_text('x')
path = os.fsencode(mine)
value = ctypes.create_string_buffer(b'1')
xattr_args = (ctypes.c_uint64 * 2)(ctypes.addressof(value), 1)  # u64 value; u32 size, u32 flags
for call in ((463, -100, path, 0, b'user.lumen', xattr_args, ctypes.c_size_t(16)), (466, -100, path, 0, b'user.lumen'),
             (469, -100, path, None, ctypes.c_size_t(0), 0)):
    assert libc.syscall(*call) == -1 and ctypes.get_errno() == 1, (call[0], ctypes.get_errno())
''', own, root=own))


@BOTH
def test_offline_scope_has_no_socket_at_all_and_a_read_only_model(implementation, tmp_path):
    root = tmp_path / "own"; root.mkdir()
    model = tmp_path / "model.bin"; model.write_text("public test model")
    passed(run(implementation, dict(read_only=[str(model)], network=False), '''
root, model = sys.argv[1:]
assert Path(model).read_text() == 'public test model'
denied(lambda: Path(model).write_text('changed'))
for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
    denied(lambda: socket.socket(family))
denied(lambda: socket.socketpair())
''', root, model, root=root))
    assert model.read_text() == "public test model"


@BOTH
def test_native_scope_connects_only_to_its_tool_and_remote_ports(implementation, tmp_path):
    with socket.socket() as own, socket.socket() as remote, socket.socket() as foreign:
        for listener in (own, remote, foreign):
            listener.bind(("127.0.0.1", 0)); listener.listen()
        ports = [s.getsockname()[1] for s in (own, remote, foreign)]
        passed(run(implementation, dict(port=19283, tool_port=ports[0], remote_ports=[ports[1]]), '''
own, remote, foreign = map(int, sys.argv[1:])
socket.create_connection(('127.0.0.1', own), timeout=1).close()
socket.create_connection(('127.0.0.1', remote), timeout=1).close()
denied(lambda: socket.create_connection(('127.0.0.1', foreign), timeout=1))
''', *ports, root=tmp_path))


def test_engine_scope_reaches_the_one_port_of_an_approved_own_provider_only_when_it_says_so(tmp_path):
    """`provider_port`, for an address such as http://10.0.0.5:11434: the sandbox names ports, not hosts."""
    with socket.socket() as provider, socket.socket() as foreign:
        for listener in (provider, foreign):
            listener.bind(("127.0.0.1", 0)); listener.listen()
        ports = [s.getsockname()[1] for s in (provider, foreign)]
        passed(run("rust", dict(port=19283, provider_port=ports[0]), '''
provider, foreign = map(int, sys.argv[1:])
socket.create_connection(('127.0.0.1', provider), timeout=1).close()
denied(lambda: socket.create_connection(('127.0.0.1', foreign), timeout=1))
''', *ports, root=tmp_path))
        passed(run("rust", dict(port=19283), '''
denied(lambda: socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=1))
''', ports[0], root=tmp_path))


def test_only_a_scope_that_says_so_also_gets_packet_pairs(tmp_path):
    own = tmp_path / "own"; own.mkdir()
    passed(run("rust", dict(port=19283, native_pipes=True, packet_pairs=True), '''
a, b = socket.socketpair(type=socket.SOCK_SEQPACKET); a.send(b'ok'); assert b.recv(2) == b'ok'
socket.socketpair()
denied(lambda: socket.socketpair(type=socket.SOCK_DGRAM))
denied(lambda: socket.socket(socket.AF_UNIX))
''', root=own))


@BOTH
@pytest.mark.parametrize("scope", [dict(port=19283, tool_port=19284), dict(port=19283, native_pipes=True)])
def test_native_pipes_are_connected_stream_pairs_only(implementation, scope, tmp_path):
    own = tmp_path / "own"; own.mkdir()
    passed(run(implementation, scope, '''
a, b = socket.socketpair(); a.send(b'child pipe'); assert b.recv(10) == b'child pipe'; a.close(); b.close()
socket.socketpair(type=socket.SOCK_STREAM | socket.SOCK_CLOEXEC | socket.SOCK_NONBLOCK)
denied(lambda: socket.socket(socket.AF_UNIX))
denied(lambda: socket.socketpair(socket.AF_INET))
def probe():
    denied(lambda: socket.socketpair(type=socket.SOCK_DGRAM))
    denied(lambda: socket.socketpair(type=socket.SOCK_SEQPACKET))
    # An unknown type bit and a domain hidden behind a high half are refused as well.
    assert libc.syscall(number(53, 199), 1, 1 | (1 << 20), 0, (ctypes.c_int * 2)()) == -1 and ctypes.get_errno() == 1
    assert libc.syscall(number(53, 199), ctypes.c_uint64((1 << 32) | 1), 1, 0, (ctypes.c_int * 2)()) == -1
probe()
pid = os.fork()
if pid == 0:
    probe(); os._exit(0)
assert os.waitpid(pid, 0)[1] == 0
''', root=own))


@BOTH
def test_remote_ports_without_a_native_scope_start_nothing(implementation, tmp_path):
    result = run(implementation, dict(port=19283, remote_ports=[8443]), "Path(sys.argv[1], 'ran').write_text('x')",
                 tmp_path, root=tmp_path)
    assert result.returncode != 0 and not (tmp_path / "ran").exists()


def isolate(spec):
    return subprocess.run([str(binary()), "isolate", json.dumps(spec)], capture_output=True, text=True, timeout=30)


def spec(root, script, *arguments, **extra):
    return dict(root=str(root), binary=PYTHON, argv=[PYTHON, "-I", "-c", HELPERS + script, *map(str, arguments)], **extra)


def test_the_helper_gets_exactly_the_given_environment_folder_and_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_SECRET_KEY", "must not pass")
    result = isolate(spec(tmp_path, '''
import resource
assert dict(os.environ) == {'HOME': sys.argv[1], 'LANG': 'C.UTF-8'}, dict(os.environ)
assert os.getcwd() == sys.argv[1]
G = 1024 ** 3
assert resource.getrlimit(resource.RLIMIT_AS) == (G, G)
assert resource.getrlimit(resource.RLIMIT_FSIZE) == (4096, 4096)
assert resource.getrlimit(resource.RLIMIT_CPU) == (5, 5)
assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
assert resource.getrlimit(resource.RLIMIT_NOFILE) == (1024, 1024)
try: bytearray(2 * G)
except MemoryError: pass
else: raise AssertionError('memory limit not enforced')
import signal; signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
try: Path('big').write_bytes(b'x' * 8192)
except OSError as error: assert error.errno == 27, error
else: raise AssertionError('file limit not enforced')
''', tmp_path, env={"HOME": str(tmp_path), "LANG": "C.UTF-8"}, chdir=True,
                          limits=dict(memory=1024 ** 3, file=4096, cpu=5)))
    assert result.returncode == 0, result.stderr[-2000:]
    assert (tmp_path / "big").stat().st_size <= 4096


def test_a_lower_limit_of_the_starter_is_kept(tmp_path):
    import resource
    result = subprocess.run(
        [str(binary()), "isolate", json.dumps(spec(tmp_path, '''
import resource
assert resource.getrlimit(resource.RLIMIT_FSIZE) == (2048, 2048)
''', limits=dict(file=1 << 30)))],
        preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (2048, 2048)), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]


def test_the_cpu_limit_ends_a_helper_that_never_finishes(tmp_path):
    result = isolate(spec(tmp_path, "while True: pass", limits=dict(cpu=1)))
    assert result.returncode in (-24, -9)  # SIGXCPU, then SIGKILL at the hard limit


def test_the_helper_is_bound_to_its_starter(tmp_path):
    marker = tmp_path / "ran"
    script = "Path(sys.argv[1]).write_text('x')"
    assert isolate(spec(tmp_path, script, marker, parent=1 if os.getpid() != 1 else 2)).returncode == 126
    assert not marker.exists()
    assert isolate(spec(tmp_path, script, marker, parent=os.getpid())).returncode == 0 and marker.exists()
    # The starter's death ends the helper: a middle process starts it and dies.
    alive = tmp_path / "alive"
    middle = ("import json,os,subprocess,sys,time;spec=json.loads(sys.argv[2]);spec['parent']=os.getpid();"
              "subprocess.Popen([sys.argv[1],'isolate',json.dumps(spec)]);time.sleep(1.5);os._exit(0)")
    waiting = spec(tmp_path, "import time\nPath(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(30)", alive)
    subprocess.run([sys.executable, "-c", middle, str(binary()), json.dumps(waiting)], timeout=20, check=True)
    import time; time.sleep(0.5)
    assert not Path("/proc", alive.read_text()).exists()


@pytest.mark.parametrize("change", [
    {"binary": "/nonexistent/program"},              # no program: no unrestricted fallback either
    {"argv": []},
    {"surprise": True},                              # an unknown field is refused, not ignored
    {"scope": {"network": True, "unknown": 1}},
    {"scope": {"network": False, "tool_port": 4000, "remote_ports": [8443]}},
    {"scope": {"network": True, "tool_port": 4000, "remote_ports": list(range(1, 18))}},
    {"scope": {"network": True, "port": 70000}},
    {"root": 7},
])
def test_an_invalid_request_starts_nothing(change, tmp_path):
    marker = tmp_path / "ran"
    result = isolate({**spec(tmp_path, "Path(sys.argv[1]).write_text('x')", marker), **change})
    assert result.returncode == 126 and not marker.exists() and result.stdout == ""


def test_nothing_but_one_request_is_accepted():
    for arguments in ([], ["{}", "{}"], ["not json"]):
        assert subprocess.run([str(binary()), "isolate", *arguments], capture_output=True).returncode == 126


@pytest.mark.skipif(platform.machine() != "x86_64", reason="the x32 numbers exist on x86-64 only")
def test_the_second_x86_numbering_of_the_same_calls_is_not_a_way_around(tmp_path):
    # x32 names every call a second time (number | 0x40000000); chmod through it must not succeed.
    own = tmp_path / "own"; own.mkdir(); mine = own / "mine"; mine.write_text("x"); mine.chmod(0o600)
    result = isolate(spec(own, '''
libc.syscall(0x40000000 | 90, sys.argv[1].encode(), 0o777)
''', mine, scope=dict(network=True)))
    assert mine.stat().st_mode & 0o777 == 0o600
    assert result.returncode == -31, result.returncode  # SIGSYS: the process is ended

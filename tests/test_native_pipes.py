"""Real kernel probes: subprocess pipes must never become outside UNIX clients."""
import socket
import selectors
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest


@pytest.fixture
def pipe_root():
    # AF_UNIX paths must fit the kernel limit even when pytest's data volume has a long path.
    with TemporaryDirectory(prefix='lumen-pipes-', dir='/tmp') as directory:
        yield Path(directory)


@pytest.mark.parametrize("abi", [6, 7, 0])
def test_native_stream_pipes_are_not_retargetable(pipe_root, abi):
    own = pipe_root / "own"
    own.mkdir()
    path, abstract = str(pipe_root / "outside.sock"), "\0lumen-" + uuid4().hex
    with socket.socket(socket.AF_UNIX) as outside, socket.socket(socket.AF_UNIX) as hidden:
        outside.bind(path)
        hidden.bind(abstract)
        outside.listen()
        hidden.listen()
        script = r'''
import ctypes as C, errno, os, platform, socket, sys
from server import sandbox
root,path,abstract,abi=sys.argv[1:];abi=int(abi)
if abi:
 real=sandbox.C.CDLL
 class Libc:
  def __init__(self): self.lib=real(None,use_errno=True)
  def __getattr__(self,key): return getattr(self.lib,key)
  def syscall(self,number,*args):
   if number==444 and args==(0,0,1): return min(abi,self.lib.syscall(number,*args))
   return self.lib.syscall(number,*args)
 sandbox.C.CDLL=lambda name,**kw: Libc() if name is None else real(name,**kw)
sandbox.restrict(root,sys.executable,19283,tool_port=19284)
def denied(fn):
 try: fn()
 except OSError as e:
  assert e.errno in (errno.EPERM,errno.EACCES,errno.EISCONN,errno.EINVAL,errno.EOPNOTSUPP),e
  return
 raise AssertionError('Forbidden socket operation succeeded')
def probe():
 denied(lambda:socket.socket(socket.AF_UNIX))
 denied(lambda:socket.socketpair(socket.AF_INET))
 libc=C.CDLL(None,use_errno=True);pair_call=53 if platform.machine()=='x86_64' else 199
 fds=(C.c_int*2)()
 for family,kind in (((1<<32)|socket.AF_UNIX,socket.SOCK_STREAM),
                     (socket.AF_UNIX,(1<<32)|socket.SOCK_DGRAM),
                     (socket.AF_UNIX,(1<<31)|socket.SOCK_STREAM)):
  assert libc.syscall(pair_call,C.c_uint64(family),C.c_uint64(kind),0,fds)==-1
  assert C.get_errno()==errno.EPERM
 for flags in (0,socket.SOCK_CLOEXEC,socket.SOCK_NONBLOCK,socket.SOCK_CLOEXEC|socket.SOCK_NONBLOCK):
  for kind in range(16):
   if kind!=socket.SOCK_STREAM: denied(lambda:socket.socketpair(type=kind|flags))
  for state in ('open','peer_closed','shutdown'):
   a,b=socket.socketpair(type=socket.SOCK_STREAM|flags)
   a.send(b'pipe');assert b.recv(4)==b'pipe'
   def outside():
    for target in (path,'\0'+abstract):
     denied(lambda:a.connect(target))
     denied(lambda:a.sendto(b'no',target))
     denied(lambda:a.sendmsg([b'no'],[],0,target))
   outside()
   # AF_UNSPEC cannot disconnect a UNIX stream pair (unlike a datagram pair).
   addr=C.c_ushort(socket.AF_UNSPEC)
   assert libc.connect(a.fileno(),C.byref(addr),C.sizeof(addr))==-1
   if state=='shutdown':a.shutdown(socket.SHUT_RDWR)
   if state!='open':b.close()
   bound=root+'/bound-'+str(os.getpid())+'-'+str(flags)
   a.bind(bound)
   try:a.listen()
   except OSError as error:assert error.errno==errno.EINVAL
   # Linux 6.18 may return 0 without changing state; test capability, not errno.
   assert a.getsockopt(socket.SOL_SOCKET,socket.SO_ACCEPTCONN)==0
   a.setblocking(False);denied(lambda:a.accept());outside()
   print(bound,flush=True);assert sys.stdin.readline()=='checked\n'
   a.close();b.close();os.unlink(bound)

probe()
pid=os.fork()
if pid==0:
 probe();os._exit(0)
assert os.waitpid(pid,0)[1]==0
'''
        with subprocess.Popen(
            [sys.executable, "-c", script, str(own), path, abstract[1:], str(abi)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                with selectors.DefaultSelector() as ready:
                    ready.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        assert ready.select(timeout=20), "Pipe probe timed out"
                        line = process.stdout.readline()
                        if not line:
                            break
                        bound = line.strip()
                        assert bound.startswith(str(own) + "/bound-")
                        with socket.socket(socket.AF_UNIX) as outsider:
                            outsider.settimeout(2)
                            with pytest.raises(ConnectionRefusedError):
                                outsider.connect(bound)
                        process.stdin.write("checked\n")
                        process.stdin.flush()
                assert process.wait(timeout=5) == 0, process.stderr.read()
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        for listener in (outside, hidden):
            listener.setblocking(False)
            with pytest.raises(BlockingIOError):
                listener.accept()

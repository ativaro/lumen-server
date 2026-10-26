"""Cancellable controller-authored Git; stream diffs instead of retaining them in RAM."""
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import shutil
import sys
import subprocess
from fastapi import HTTPException


@contextmanager
def process(projects,args,cwd,env=None):
    cwd=Path(cwd);root=cwd if cwd.parent.parent==projects.root else cwd.parent
    environment={'PATH':'/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8','HOME':'/nonexistent',
        'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0',**(env or {})}
    command=[sys.executable,str(Path(__file__).with_name('code_git_exec.py')),os.environ.get('LUMEN_CODE_GIT_MEMORY_BYTES','134217728'),shutil.which(args[0]),'-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false',
        '-c','protocol.allow=never','-c','protocol.https.allow=always',*args[1:]]
    child=subprocess.Popen(command,cwd=cwd,env=environment,stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
    with projects.lock:projects.git_processes.setdefault(str(root),set()).add(child)
    try:yield child
    finally:
        try:
            try:child.stdout.close()
            finally:stop(child)
        finally:
            with projects.lock:
                active=projects.git_processes[str(root)];active.discard(child)
                if not active:del projects.git_processes[str(root)]


def stop(child):
    if child.poll() is None:
        try:os.killpg(child.pid,signal.SIGTERM)
        except ProcessLookupError:pass
        try:child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            child.wait()


def stream(projects,args,cwd,*,env=None):
    with process(projects,args,cwd,env) as child:
        while chunk:=child.stdout.read1(65536):yield chunk
        if child.wait()!=0:raise HTTPException(409,'Der Git-Vorgang wurde abgebrochen oder nicht abgeschlossen.')


def execute(projects,args,cwd,*,env=None):
    # These commands return only object IDs/status. Project-controlled diffs use stream().
    with process(projects,args,cwd,env) as child:
        output=child.stdout.read(65537)
        if len(output)>65536:raise HTTPException(409,'Unerwartete Git-Statusantwort. Bitte den Git-Vorgang prüfen.')
        if child.wait()!=0:raise HTTPException(409,'Der Git-Vorgang wurde abgebrochen oder nicht abgeschlossen.')
        return output

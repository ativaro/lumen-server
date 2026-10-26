#!/usr/local/bin/python
"""Project command inside a regular workload container; never inherits credentials."""
import os
import ctypes
import signal
import subprocess
import time
import json
import re
from pathlib import Path
import sys

from sandbox import restrict


def main():
    working = Path(os.environ['LUMEN_CODE_DIRECTORY']).resolve(strict=True)
    current = Path.cwd().resolve(strict=True)
    if not current.is_relative_to(working):
        raise RuntimeError('The command must run inside this project')
    home, temporary = working.parent / 'shell-home', working.parent / 'shell-tmp'
    mode = os.environ['LUMEN_CODE_MODE']
    connect_ports=json.loads(os.environ.get('LUMEN_CODE_CONNECT_PORTS','[]'))
    port = int(os.environ['PORT'])
    ports = json.loads(os.environ.get('LUMEN_CODE_PORTS', '{}')) or {'PORT': port}
    if not isinstance(ports, dict) or any(not re.fullmatch(r'PORT|[A-Z][A-Z0-9_]*_PORT', key) or type(value) is not int for key,value in ports.items()):
        raise ValueError('Ungültige Projektports.')
    environment = dict(PATH='/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8',
                       HOME=str(home), TMPDIR=str(temporary), PORT=str(port),
                       PWD=str(current), TERM=os.environ.get('TERM', 'xterm-256color'),
                       GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_TERMINAL_PROMPT='0')
    environment.update({key: str(value) for key,value in ports.items()})
    environment['LUMEN_CODE_PORTS'] = json.dumps(ports)
    restrict(home, '/bin/bash', port, read_only=(working,) if mode == 'plan' else (),
             project_paths=(temporary,) + ((working,) if mode == 'build' else ()),
             project_ports=tuple(ports.values()), project_connect_ports=connect_ports, project_metadata=True)
    # Keep daemonized descendants attached to this job, so Stop includes setsid/double-fork.
    if ctypes.CDLL(None,use_errno=True).prctl(36,1,0,0,0)!=0:
        raise RuntimeError('Cannot supervise project descendants')
    def interrupted(*_):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGINT,interrupted)
    children=Path('/proc/self/task')/str(os.getpid())/'children'
    code=0
    try:
        process=subprocess.Popen(['/bin/bash','--noprofile','--norc',*sys.argv[1:]],env=environment)
        code=process.wait()
        while True:
            _,status=os.waitpid(-1,0)
            code=code or os.waitstatus_to_exitcode(status)
    except ChildProcessError:return code
    except KeyboardInterrupt:
        while True:
            for identity in children.read_text().split():
                try:os.kill(int(identity),signal.SIGKILL)
                except ProcessLookupError:pass
            try:
                while os.waitpid(-1,os.WNOHANG)[0]:pass
            except ChildProcessError:return 130
            time.sleep(.01)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print('Der Projektbefehl konnte nicht sicher gestartet werden: ' + str(error), file=sys.stderr)
        sys.exit(126)

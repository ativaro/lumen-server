#!/usr/local/bin/python
"""Shell boundary inside the project's mount namespace; never inherits credentials."""
import os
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
    os.execve('/bin/bash', ['/bin/bash', '--noprofile', '--norc', *sys.argv[1:]], environment)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Der Projektbefehl konnte nicht sicher gestartet werden: ' + str(error), file=sys.stderr)
        sys.exit(126)

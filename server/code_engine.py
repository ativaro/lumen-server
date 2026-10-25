"""Apply the project boundary before starting the unmodified OpenCode engine."""
import os
import json
from pathlib import Path
import sys

from sandbox import restrict

if __name__ == '__main__':
    try:
        root, port, broker_port, *model_ports = sys.argv[1:]
        restrict(os.environ['LUMEN_CODE_PROFILE'], '/usr/local/bin/opencode', int(port), read_only=('/runner',),
                 project_paths=(Path(root)/'working', Path(root)/'shell-home', Path(root)/'shell-tmp'),
                 tool_port=int(broker_port) if broker_port else None,
                 remote_ports=[int(value) for value in model_ports if value],
                 project_ports=tuple(json.loads(os.environ.get('LUMEN_CODE_PORTS', '{}')).values()) or (int(os.environ['PORT']),), project_connect_ports=json.loads(os.environ.get('LUMEN_CODE_CONNECT_PORTS','[]')), project_metadata=True)
        os.execve('/usr/local/bin/opencode', ['opencode', 'serve', '--hostname', '127.0.0.1',
                                           '--port', port], os.environ)
    except Exception:
        sys.exit(126)

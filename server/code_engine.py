"""Apply the project boundary before starting the unmodified OpenCode engine."""
import os
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

from sandbox import restrict

if __name__ == '__main__':
    try:
        root, port, broker_port, *model_ports = sys.argv[1:]
        restrict(os.environ['LUMEN_CODE_PROFILE'], '/usr/local/bin/opencode', int(port), read_only=('/runner',Path(root)/'working'),
                 project_paths=(Path(root)/'working',) if os.environ['LUMEN_CODE_MODE']=='build' else (),
                 tool_port=urlsplit(os.environ['LUMEN_CODE_WORKLOAD_URL']).port,
                 remote_ports=[int(value) for value in [broker_port,*model_ports] if value],
                 project_ports=tuple(json.loads(os.environ.get('LUMEN_CODE_PORTS', '{}')).values()) or (int(os.environ['PORT']),), project_connect_ports=json.loads(os.environ.get('LUMEN_CODE_CONNECT_PORTS','[]')), project_metadata=True)
        os.execve('/usr/local/bin/opencode', ['opencode', 'serve', '--hostname', '0.0.0.0',
                                           '--port', port], os.environ)
    except Exception:
        sys.exit(126)

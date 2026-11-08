"""Private native engine host. Model credentials travel only through its stdin."""
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import time
from urllib.parse import urlsplit


def launch(user, config, native, *, vision=False):
    binary = Path(os.getenv('LUMEN_RUST_TOOL_BINARY', '/usr/local/bin/lumen-backend'))
    if not binary.is_absolute() or not binary.is_file():
        raise RuntimeError('Die native KI-Engine ist nicht verfügbar.')
    descriptor = ({key: native[key] for key in ('url', 'token', 'port', 'remote_mcp', 'remote_ports', 'learning') if key in native}
                  if native else None)
    payload = json.dumps(dict(parent=os.getpid(), user=str(user), config=config,
                              runtime=dict(native=descriptor, vision=vision))).encode() + b'\n'
    if len(payload) > 2 * 1024 * 1024:
        raise RuntimeError('Die Engine-Konfiguration ist zu groß.')
    env = {key: os.environ[key] for key in ('LUMEN_OPENCODE_BIN', 'LUMEN_ENGINE_SDK') if key in os.environ}
    env.update(PATH=os.getenv('PATH', '/usr/local/bin:/usr/bin:/bin'),
               LUMEN_DATA=str(Path(os.getenv('LUMEN_DATA', '.runtime/data')).resolve()),
               LUMEN_ENGINE_PYTHON=sys.executable,
               LUMEN_ENGINE_SANDBOX=str(Path(__file__).with_name('sandbox.py')),
               LUMEN_ENGINE_SKILLS=str(Path(__file__).with_name('skills')))
    try:
        return subprocess.Popen([str(binary), 'engine-start'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, start_new_session=True, bufsize=0), payload
    except OSError:
        raise RuntimeError('Die native KI-Engine konnte nicht starten.') from None


def ready(process, payload, check):
    check()
    if process.poll() is not None:
        raise RuntimeError('Die native KI-Engine konnte nicht starten.')
    try:
        process.stdin.write(payload)
        process.stdin.flush()
    except OSError:
        raise RuntimeError('Die native KI-Engine wurde beim Start beendet.') from None
    end = time.monotonic() + 20
    buffer = bytearray()
    with selectors.DefaultSelector() as reader:
        reader.register(process.stdout, selectors.EVENT_READ)
        while True:
            check()
            if time.monotonic() >= end:
                raise RuntimeError('Die KI-Engine antwortet nicht rechtzeitig.')
            if not reader.select(.1):
                if process.poll() is not None:
                    raise RuntimeError('Die KI-Engine konnte nicht starten.')
                continue
            chunk = os.read(process.stdout.fileno(), 8192)
            if not chunk:
                raise RuntimeError('Die KI-Engine konnte nicht starten.')
            buffer.extend(chunk)
            if len(buffer) > 65536:
                raise RuntimeError('Ungültige Antwort der nativen KI-Engine.')
            if b'\n' not in buffer:
                continue
            line, _, extra = buffer.partition(b'\n')
            try:
                value = json.loads(line)
                if not isinstance(value, dict) or len(value) != 1 or extra:
                    raise ValueError()
                if 'error' in value:
                    detail = value['error']['detail']
                    if not isinstance(detail, str) or len(detail) > 1000:
                        raise ValueError()
                    raise RuntimeError(detail)
                data = value['ready']
                url, password = data['url'], data['password']
                parsed = urlsplit(url)
                if (set(data) != {'url', 'password'} or parsed.scheme != 'http'
                        or parsed.hostname != '127.0.0.1' or not parsed.port
                        or parsed.username or parsed.password or parsed.path not in ('', '/')
                        or parsed.query or parsed.fragment or not isinstance(password, str)
                        or not 1 <= len(password) <= 256 or not password.isascii()
                        or any(ord(c) < 33 for c in password)):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                raise RuntimeError('Ungültige Antwort der nativen KI-Engine.') from None
            check()
            if process.poll() is not None:
                raise RuntimeError('Die KI-Engine wurde während des Starts beendet.')
            return url, password

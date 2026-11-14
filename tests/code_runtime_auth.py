"""A separate internal runtime capability, never the server's master key."""
import hashlib
import hmac
import os
from pathlib import Path


def path():
    return Path(os.getenv('LUMEN_CODE_RUNTIME_TOKEN_FILE',
        str(Path(os.getenv('LUMEN_DATA', '.runtime/data')) / 'code-runtime' / 'token')))


def token():
    if value := os.getenv('LUMEN_CODE_RUNTIME_TOKEN'):
        return value
    try:return path().read_text().strip()
    except FileNotFoundError:return ''


def prepare():
    root=Path(os.getenv('LUMEN_DATA', '.runtime/data'))
    root.mkdir(parents=True,exist_ok=True)
    (root/'code-projects').mkdir(mode=0o700,exist_ok=True)
    if os.getenv('LUMEN_CODE_RUNTIME_TOKEN'):return
    path().parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    value=hmac.new(os.environ['LUMEN_SECRET_KEY'].encode(),b'lumen-code-runtime/v1',hashlib.sha256).hexdigest()
    temporary=path().with_suffix('.new')
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as output:output.write(value)
    temporary.replace(path())

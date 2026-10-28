"""Content receipts for actual SSH executions, independent of model claims."""
import hashlib
import json
import os
from pathlib import Path


def fingerprint(manifest):
    source={name:value for name,value in manifest.items() if name!='.git' and not name.startswith(('.git/','.lumen-results/'))}
    return hashlib.sha256(json.dumps(source,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def save(path, value):
    if not path:return
    path=Path(path)
    temporary=path.with_suffix('.tmp')
    with temporary.open('w') as target:
        os.chmod(temporary,0o600)
        json.dump(value,target)
    temporary.replace(path)


def read(path, limit=16384):
    try:
        if Path(path).stat().st_size>limit:return None
        value=json.loads(Path(path).read_text())
        return value if isinstance(value,dict) else None
    except (OSError,ValueError):return None


def current(root):
    try:
        from .code_transfer import snapshot
    except ImportError:
        from code_transfer import snapshot
    with open(os.devnull,'wb') as output:
        return fingerprint(snapshot(root,output,metadata_only=True))

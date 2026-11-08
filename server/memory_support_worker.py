"""Fixed local encoder support; no database, account or provider credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from memory_install import install, supported
from memory_local import availability, MODEL_BYTES, RAM_MIB
from model_download import download


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ('status', 'install'):
        raise ValueError('Invalid encoder operation')
    operation, target = sys.argv[1], Path(sys.argv[2])
    if not target.is_absolute():
        raise ValueError('Invalid encoder directory')
    if operation == 'install':
        def run(command):
            subprocess.run(command, check=True, timeout=600, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env=dict(os.environ, OPENBLAS_NUM_THREADS='1', TOKENIZERS_PARALLELISM='false'))
        install(target, run=run, report=lambda _: None, staging=os.environ['TMPDIR'],
                download=lambda url,path,digest,size: download(path,url,size,digest,lambda: None,staging=os.environ['TMPDIR']))
    return dict(ready=availability(target), supported=supported(), ram_mib=RAM_MIB, model_bytes=MODEL_BYTES)


if __name__ == '__main__':
    try:
        result = main()
    except ValueError as error:
        result = dict(status=409, detail=str(error)[:240])
    except (OSError, subprocess.SubprocessError):
        result = dict(status=502, detail='Die Suchumgebung konnte nicht eingerichtet werden. Textsuche bleibt verfügbar.')
    print(json.dumps(result), flush=True)

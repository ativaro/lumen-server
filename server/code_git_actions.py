"""Git actions execute on the selected SSH target, never on the API host."""
import json
import os
import re
from pathlib import Path
import shlex
import subprocess
import sys
from urllib.parse import urlsplit, urlunsplit


def command(payload):
    if (set(payload)-{'operation','branch','base','expected_head'} or payload.get('operation') not in ('inspect','branch')
            or any(not isinstance(payload.get(k,''),str) or len(payload.get(k,''))>200 for k in ('branch','base'))
            or not isinstance(payload.get('expected_head',''),str)
            or not re.fullmatch(r'([0-9a-f]{40}|[0-9a-f]{64})?',payload.get('expected_head',''))):
        raise ValueError('Ungültige Git-Aktion.')
    return shlex.join(['python3', '-c', Path(__file__).read_text(), json.dumps(payload)])


def git(*args, optional=False):
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                             '-c', 'protocol.ext.allow=never', *args],
                            env={**os.environ, 'GIT_TERMINAL_PROMPT':'0'}, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode and not optional:
        raise ValueError('Git konnte den Vorgang nicht abschließen. Prüfe Branch und offene Änderungen.')
    return result.stdout.strip() if result.returncode == 0 else ''


def info():
    if not Path('.git').exists():
        return {'available':False}
    if not Path('.git').is_dir() or Path('.git').is_symlink():
        raise ValueError('Die Git-Verknüpfung zeigt nicht auf diese Projektkopie. Klone das Repository in dieses Projekt.')
    origin = git('config', '--get', 'remote.origin.url', optional=True)
    hidden = False
    if '://' in origin:
        url = urlsplit(origin)
        hidden = bool(url.username or url.password or url.query or url.fragment)
        origin = urlunsplit((url.scheme, url.hostname or '', url.path, '', '')) if hidden else origin
    return dict(available=True, remote=origin, credentials_in_url=hidden,
                head=git('rev-parse', '--verify', 'HEAD', optional=True),
                branch=git('symbolic-ref', '--quiet', '--short', 'HEAD', optional=True),
                default_branch=git('symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD', optional=True),
                branches=git('for-each-ref','--format=%(refname:short)','refs/heads','refs/remotes/origin').splitlines(),
                dirty=bool(git('status','--porcelain','--untracked-files=normal')))


def run(payload):
    operation = payload['operation']
    if operation == 'inspect':
        return info()
    if operation != 'branch':
        raise ValueError('Unbekannte Git-Aktion.')
    name, base = payload['branch'], payload.get('base','')
    git('check-ref-format','--branch',name)
    before = info()
    if before.get('head','') != payload['expected_head']:
        raise ValueError('Der Git-Ausgangsstand wurde geändert. Bitte erneut prüfen.')
    if not before['available']:
        git('init','--initial-branch='+name)
    elif before['branch'] == name:
        return before
    elif not before['head']:
        if base:
            raise ValueError('Dieses Repository hat noch keinen Ausgangscommit.')
        git('symbolic-ref','HEAD','refs/heads/'+name)
    else:
        # switch never discards uncommitted work or overwrites an existing branch.
        if base:
            git('check-ref-format','--branch',base)
        git('switch','--no-guess','-c',name,base or before['head'])
    return info()


if __name__ == '__main__':
    try:
        print(json.dumps(run(json.loads(sys.argv[1]))))
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({'error':str(error)}))
        sys.exit(1)

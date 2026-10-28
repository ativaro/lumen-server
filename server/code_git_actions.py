"""Git actions execute on the selected SSH target, never on the API host."""
import json
import os
import re
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit, urlunsplit


def command(payload):
    if (set(payload)-{'operation','branch','base','expected_head','tree','message','remote','remote_head','provider','title','body'} or payload.get('operation') not in ('inspect','branch','review','commit','remote','prepare_push','push','pr_inspect','pr_create')
            or any(not isinstance(payload.get(k,''),str) or len(payload.get(k,''))>200 for k in ('branch','base'))
            or not isinstance(payload.get('expected_head',''),str)
            or not re.fullmatch(r'([0-9a-f]{40}|[0-9a-f]{64})?',payload.get('expected_head',''))):
        raise ValueError('Ungültige Git-Aktion.')
    for field,limit in (('message',4000),('remote',2048),('provider',16),('title',300),('body',30000)):
        if not isinstance(payload.get(field,''),str) or len(payload.get(field,''))>limit or '\0' in payload.get(field,''):
            raise ValueError('Ungültige Git-Aktion.')
    for field in ('tree','remote_head'):
        if not isinstance(payload.get(field,''),str) or not re.fullmatch(r'([0-9a-f]{40}|[0-9a-f]{64})?',payload.get(field,'')):
            raise ValueError('Ungültige Git-Aktion.')
    source = Path(__file__).read_text()
    if payload['operation'].startswith('pr_'):
        module = Path(__file__).with_name('code_pull_requests.py').read_text()
        source = 'import sys, types\nm=types.ModuleType("code_pull_requests")\nexec('+repr(module)+',m.__dict__)\nsys.modules["code_pull_requests"]=m\n' + source
    return shlex.join(['python3', '-I', '-c', source, json.dumps(payload)])


def git(*args, optional=False, index=None, raw=False):
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                             '-c', 'protocol.ext.allow=never', *args],
                            env={**os.environ, 'GIT_TERMINAL_PROMPT':'0', **({'GIT_INDEX_FILE':index} if index else {})}, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode and not optional:
        operation=next((v for v in args if v in ('read-tree','write-tree','add','diff','commit-tree','update-ref','push','fetch','merge-base','switch','init')),'Vorgang')
        raise ValueError('Git konnte '+operation+' nicht abschließen. Prüfe Branch und offene Änderungen.')
    return (result.stdout if raw else result.stdout.strip()) if result.returncode == 0 else ''


def visible_remote(origin):
    hidden=False
    if '://' in origin:
        url=urlsplit(origin)
        hidden=bool(url.password or url.query or url.fragment or url.scheme in ('http','https') and url.username)
        if hidden:
            host=url.hostname or ''
            if ':' in host:host='['+host+']'
            if url.port:host+=':'+str(url.port)
            origin=urlunsplit((url.scheme,host,url.path,'',''))
    return origin,hidden


def info():
    if not Path('.git').exists():
        return {'available':False}
    if not Path('.git').is_dir() or Path('.git').is_symlink():
        raise ValueError('Die Git-Verknüpfung zeigt nicht auf diese Projektkopie. Klone das Repository in dieses Projekt.')
    origin,hidden=visible_remote(git('config', '--get', 'remote.origin.url', optional=True))
    addresses=[visible_remote(v) for v in git('remote','get-url','--push','--all','origin',optional=True).splitlines()]
    return dict(available=True, remote=origin, push_remote=addresses[0][0] if len(addresses)==1 else '',
                credentials_in_url=hidden or any(v[1] for v in addresses),
                head=git('rev-parse', '--verify', 'HEAD', optional=True),
                branch=git('symbolic-ref', '--quiet', '--short', 'HEAD', optional=True),
                default_branch=git('symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD', optional=True),
                branches=git('for-each-ref','--format=%(refname:short)','refs/heads','refs/remotes/origin').splitlines(),
                dirty=bool(git('status','--porcelain','--untracked-files=normal')))


def run(payload):
    operation = payload['operation']
    if operation.startswith('pr_'):
        if __package__:
            from . import code_pull_requests
        else:
            import code_pull_requests
        return code_pull_requests.run(payload, git, info())
    if operation == 'inspect':
        return info()
    if operation in ('review','commit'):
        before=info()
        if not before['available'] or not before['branch']:
            raise ValueError('Bitte zuerst einen Arbeitsbranch anlegen.')
        with tempfile.TemporaryDirectory(prefix='lumen-index-',dir='.git') as temporary:
            index=str(Path(temporary).resolve()/'index')
            git('read-tree',*([before['head']] if before['head'] else ['--empty']),index=index)
            git('add','--all',index=index)
            tree=git('write-tree',index=index)
            if operation=='review':
                diff=git('diff','--cached','--no-ext-diff','--no-textconv','--no-renames',index=index,raw=True)
                return {**before,'tree':tree,'diff':diff[:65536],'diff_truncated':len(diff)>65536,
                        'author_name':git('config','user.name',optional=True) or 'Lumen',
                        'author_email':git('config','user.email',optional=True) or 'code@lumen.invalid'}
            message=payload.get('message','')
            if not isinstance(message,str) or not message.strip() or len(message)>4000 or '\0' in message:
                raise ValueError('Bitte eine gültige Commit-Nachricht angeben.')
            if tree!=payload.get('tree') or before['branch']!=payload.get('branch'):
                raise ValueError('Die geprüften Dateien oder der Arbeitsbranch wurden geändert. Bitte erneut prüfen.')
            if before['head']!=payload.get('expected_head'):
                parents=git('show','-s','--format=%P',before['head'])
                if parents==payload.get('expected_head','') and git('show','-s','--format=%B',before['head'])==message.strip() and git('rev-parse','HEAD^{tree}')==tree:
                    git('read-tree',before['head'])
                    return {**before,'committed':True,'already_committed':True}
                raise ValueError('Der Repository-Commit wurde geändert. Bitte erneut prüfen.')
            if before['head'] and git('rev-parse','HEAD^{tree}')==tree:
                return {**before,'committed':True,'already_committed':True}
            name=git('config','user.name',optional=True) or 'Lumen'
            email=git('config','user.email',optional=True) or 'code@lumen.invalid'
            commit=git('-c','user.name='+name,'-c','user.email='+email,'commit-tree',tree,
                       *(['-p',before['head']] if before['head'] else []),'-m',message)
            git('update-ref','refs/heads/'+before['branch'],commit,before['head'] or '0'*len(commit))
            git('read-tree',commit)
        return {**info(),'committed':True,'already_committed':False}
    if operation=='remote':
        before=info()
        remote=payload.get('remote','')
        if not before['available'] or before['head']!=payload.get('expected_head'):
            raise ValueError('Der Git-Ausgangsstand wurde geändert. Bitte erneut prüfen.')
        if not remote or remote.startswith('-') or any(c.isspace() for c in remote):
            raise ValueError('Bitte eine gültige Git-Adresse angeben.')
        parsed=urlsplit(remote) if '://' in remote else None
        if parsed and (parsed.scheme not in ('https','ssh') or not parsed.hostname or parsed.password or parsed.query or parsed.fragment or parsed.scheme=='https' and parsed.username):
            raise ValueError('Bitte eine HTTPS- oder SSH-Git-Adresse ohne eingebettetes Secret angeben.')
        if not parsed and (':' not in remote or remote.startswith(('/','.'))):
            raise ValueError('Bitte eine HTTPS- oder SSH-Git-Adresse angeben.')
        if git('remote','get-url','origin',optional=True):
            git('config','--unset-all','remote.origin.pushurl',optional=True)
            git('config','--add','remote.origin.pushurl',remote)
        else:
            git('remote','add','origin',remote)
        return info()
    if operation in ('prepare_push','push'):
        before=info()
        if not before.get('head') or not before.get('branch') or before['dirty']:
            raise ValueError('Bitte Änderungen zuerst prüfen und committen.')
        addresses=git('remote','get-url','--push','--all','origin').splitlines()
        if len(addresses)!=1 or before['credentials_in_url']:
            raise ValueError('Bitte genau ein Push-Ziel ohne eingebettete Zugangsdaten konfigurieren.')
        remote=addresses[0]
        parsed=urlsplit(remote) if '://' in remote else None
        if parsed and (parsed.password or parsed.query or parsed.fragment or parsed.scheme in ('http','https') and parsed.username):
            raise ValueError('Bitte einen Git-Zugang ohne Zugangsdaten in der Adresse verwenden.')
        ref='refs/heads/'+before['branch']
        listing=git('ls-remote','--heads','--',remote,ref)
        remote_head=listing.split()[0] if listing else ''
        if operation=='prepare_push':
            return {**before,'push':dict(remote=remote,branch=before['branch'],head=before['head'],remote_head=remote_head)}
        if before['head']!=payload.get('expected_head') or before['branch']!=payload.get('branch') or remote!=payload.get('remote'):
            raise ValueError('Commit, Branch oder Push-Ziel wurden geändert. Bitte erneut prüfen.')
        if remote_head==before['head']:
            return {**before,'pushed':True,'already_pushed':True}
        if remote_head!=payload.get('remote_head'):
            raise ValueError('Der Remote-Branch wurde geändert. Bitte erneut prüfen.')
        if remote_head:
            git('fetch','--no-tags','--recurse-submodules=no','--',remote,ref)
            try:git('merge-base','--is-ancestor',remote_head,before['head'])
            except ValueError:
                raise ValueError('Der Remote-Branch enthält andere Änderungen. Löse den Konflikt vor dem Push.') from None
        # Ancestry above forbids overwriting history; the lease also closes the read/push race.
        git('-c','remote.origin.mirror=false','push','--porcelain','--no-follow-tags','--recurse-submodules=no',
            '--force-with-lease='+ref+':'+remote_head,'--',remote,before['head']+':'+ref)
        return {**info(),'pushed':True,'already_pushed':False}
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

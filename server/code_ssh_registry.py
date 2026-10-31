"""Operator-managed SSH targets. Private keys exist only encrypted or in anonymous RAM files."""
import fcntl
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import threading
from uuid import UUID, uuid4
from cryptography.fernet import Fernet
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
try:
    from .code_runtime_auth import token
except ImportError:
    from code_runtime_auth import token

_lock = threading.RLock()
_handles = {}
_checks = threading.BoundedSemaphore(2)
_fields = ('id','title','owner','hostname','port','user','root','host_key','fingerprint','public_key','enabled','revision')


def directory():
    root = Path(os.environ['LUMEN_CODE_ROOT']) / '.ssh-targets'
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError('Das geschützte SSH-Verzeichnis ist nicht verfügbar.')
    return root


def cipher():
    value = token()
    if len(value) < 32:
        raise ValueError('Der interne Schlüsselschutz ist nicht verfügbar.')
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b'lumen-code-ssh/v1\0' + value.encode()).digest()))


def read(identity):
    if not re.fullmatch('build-[a-f0-9]{24}', identity):
        raise ValueError('Ungültige Buildrechner-Kennung.')
    fd = os.open(directory() / (identity + '.json'), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode) or os.fstat(source.fileno()).st_size>65536:raise ValueError('Ungültige Zielkonfiguration.')
        return json.load(source)


def save(value):
    path = directory() / (value['id'] + '.json')
    temporary = path.with_suffix('.' + uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump(value, output)
            output.flush(); os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def public(value):
    return {**{key: value[key] for key in _fields},'browser':value.get('browser')}


def listing():
    with _lock:
        return [public(read(p.stem)) for p in sorted(directory().glob('build-*.json'))]


def create(value):
    if set(value) != {'title','owner','hostname','port','user','root','host_key'}:
        raise ValueError('Bitte alle Angaben zum Buildrechner ausfüllen.')
    owner = str(UUID(value['owner']))
    if not isinstance(value['title'], str) or not 1 <= len(value['title']) <= 100 or any(ord(c)<32 for c in value['title']):
        raise ValueError('Ungültiger Anzeigename.')
    if not isinstance(value['hostname'], str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.:-]{0,252}', value['hostname']):
        raise ValueError('Bitte einen Hostnamen oder eine IP-Adresse ohne URL angeben.')
    if not isinstance(value['user'], str) or not re.fullmatch(r'[a-z_][a-z0-9_.-]{0,63}', value['user']):
        raise ValueError('Ungültiger SSH-Benutzer.')
    if type(value['port']) is not int or not 1 <= value['port'] <= 65535:
        raise ValueError('Ungültiger SSH-Port.')
    if not isinstance(value['root'], str) or len(value['root'])>1024 or not PurePosixPath(value['root']).is_absolute() or '..' in PurePosixPath(value['root']).parts or any(ord(c)<32 for c in value['root']):
        raise ValueError('Bitte einen absoluten privaten Buildordner angeben.')
    try:
        host = serialization.load_ssh_public_key(value['host_key'].strip().encode())
        if getattr(host, 'key_size', 4096) < 256 or type(host).__name__.lower().find('rsa') >= 0 and host.key_size < 3072:
            raise ValueError()
        host_key = host.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
        if not host_key.startswith(('ssh-ed25519 ', 'ecdsa-sha2-', 'ssh-rsa ')):raise ValueError()
    except (ValueError, TypeError, AttributeError, UnsupportedAlgorithm):
        raise ValueError('Bitte einen gültigen, unabhängig geprüften SSH-Hostschlüssel angeben.') from None
    private = Ed25519PrivateKey.generate()
    identity = 'build-' + uuid4().hex[:24]
    result = {**value, 'id':identity, 'owner':owner, 'host_key':host_key, 'enabled':False, 'revision':1,
        'fingerprint':'SHA256:' + base64.b64encode(hashlib.sha256(base64.b64decode(host_key.split()[1])).digest()).decode().rstrip('='),
        'public_key':private.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode() + ' lumen-' + identity,
        'secret':cipher().encrypt(private.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.OpenSSH,serialization.NoEncryption())).decode()}
    with _lock:
        if len(listing()) >= 100:
            raise ValueError('Maximal 100 verwaltete Buildrechner.')
        save(result)
    return public(result)


def _memory_file(data):
    fd = os.memfd_create('lumen-code-ssh', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        os.write(fd, data); os.fchmod(fd, 0o400)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_GROW|fcntl.F_SEAL_SEAL)
        return fd, f'/proc/{os.getpid()}/fd/{fd}'
    except BaseException:
        os.close(fd); raise


def target(value):
    with _lock:
        key = (value['id'],value['revision'])
        if key not in _handles:
            fds=[]
            try:
                fd,private = _memory_file(cipher().decrypt(value['secret'].encode())); fds.append(fd)
                fd,known = _memory_file((value['id']+' '+value['host_key']+'\n').encode()); fds.append(fd)
                config = f"Host {value['id']}\n HostName {value['hostname']}\n Port {value['port']}\n User {value['user']}\n IdentityFile {private}\n IdentitiesOnly yes\n HostKeyAlias {value['id']}\n UserKnownHostsFile {known}\n GlobalKnownHostsFile /dev/null\n UpdateHostKeys no\n"
                fd,path = _memory_file(config.encode()); fds.append(fd)
                _handles[key] = (fds,dict(title=value['title'],owners=[value['owner']],host=value['id'],config=path,
                                        root=value['root'],browser=value.get('browser')))
            except BaseException:
                for fd in fds:os.close(fd)
                raise
        return _handles[key][1]


def targets(owner):
    with _lock:
        result={}
        for p in directory().glob('build-*.json'):
            value=read(p.stem)
            if value['enabled'] and value['owner']==str(owner):
                result[value['id']]=target(value)
        return result


def check(identity,revision,activate=False):
    try:
        from .code_ssh import probe_target
    except ImportError:
        from code_ssh import probe_target
    with _lock:
        value=read(identity)
        if value['revision']!=revision:raise ValueError('Der Buildrechner wurde inzwischen geändert.')
        if activate and value['enabled']:raise ValueError('Der Buildrechner ist bereits freigegeben.')
        settings=target(value)
    if not _checks.acquire(blocking=False):raise ValueError('Es laufen bereits zwei SSH-Prüfungen. Bitte kurz warten.')
    try:report=probe_target(settings,identity)
    finally:_checks.release()
    with _lock:
        if read(identity)['revision']!=revision:raise ValueError('Der Buildrechner wurde während der Prüfung geändert.')
        if activate:
            if not report['ready']:raise ValueError('Der Buildrechner ist noch nicht bereit.')
            value.update(enabled=True,revision=revision+1);save(value)
    return dict(report=report,target=public(value))


def remove(identity,revision):
    with _lock:
        value=read(identity)
        if value['revision']!=revision:raise ValueError('Der Buildrechner wurde inzwischen geändert.')
        (directory()/(identity+'.json')).unlink()
        for key in list(_handles):
            if key[0]==identity:
                for fd in _handles.pop(key)[0]:os.close(fd)
    return value['owner']


def browser(identity,revision,program):
    try:
        from .code_ssh import validate_program
    except ImportError:
        from code_ssh import validate_program
    if program is not None:validate_program(program)
    with _lock:
        value=read(identity)
        if value['revision']!=revision:raise ValueError('Der Browserrechner wurde inzwischen geändert.')
        value.update(browser=program,revision=revision+1)
        save(value)
        for key in list(_handles):
            if key[0]==identity:
                for fd in _handles.pop(key)[0]:os.close(fd)
        return public(value)

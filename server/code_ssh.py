"""Controller-only SSH execution. Project processes never receive SSH credentials."""

import hashlib
import base64
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

try:
    from . import code_evidence
    from .code_transfer import MAX_BYTES, snapshot, unpack, receive, delta_manifest
except ImportError:
    import code_evidence
    from code_transfer import MAX_BYTES, snapshot, unpack, receive, delta_manifest


def validate_program(command):
    if (not isinstance(command,dict) or set(command) != {'title','command'}
            or not isinstance(command['title'],str) or not 1 <= len(command['title']) <= 100
            or not isinstance(command['command'],list) or not 1 <= len(command['command']) <= 32
            or any(not isinstance(arg,str) or not arg or '\0' in arg or len(arg)>4096 for arg in command['command'])):
        raise ValueError('Invalid SSH MCP command')


def targets(owner):
    try:
        from .code_ssh_registry import targets as managed
    except ImportError:
        from code_ssh_registry import targets as managed
    result = managed(owner) if os.environ.get('LUMEN_CODE_ROOT') else {}
    path = os.environ.get("LUMEN_CODE_SSH_TARGETS")
    if not path:
        return result
    values = json.loads(Path(path).read_text())
    for identity, value in values.items():
        if not re.fullmatch("[a-z][a-z0-9-]{0,39}", identity):
            raise ValueError("Invalid SSH target name")
        if str(owner) not in value["owners"]:
            continue
        if len(value["owners"]) != 1:
            raise ValueError("Use a separate SSH build account for each owner")
        if (
            not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", value["host"])
            or not Path(value["root"]).is_absolute()
            or not Path(value["config"]).is_absolute()
            or not isinstance(value["title"], str)
            or not 1 <= len(value["title"]) <= 100
        ):
            raise ValueError("Invalid SSH target configuration")
        for name, command in value.get('mcp', {}).items():
            if not re.fullmatch('[a-z][a-z0-9-]{0,39}', name):raise ValueError('Invalid SSH MCP name')
            validate_program(command)
        if value.get('browser'):validate_program(value['browser'])
        result[identity] = value
    return result


def selected(repo):
    path = repo.root / ".execution.json"
    identity = json.loads(path.read_text())["target"] if path.exists() else ""
    if identity in ("", "local"):
        return "", None
    value = targets(repo.root.parent.name).get(identity)
    if value is None:
        raise ValueError("SSH target is no longer available for this account")
    return identity, value


def arguments(target):
    return ['-T', '-F', target['config'], '-oBatchMode=yes', '-oStrictHostKeyChecking=yes',
            '-oForwardAgent=no', '-oClearAllForwardings=yes', '-oPermitLocalCommand=no',
            '-oConnectTimeout=15', '-oServerAliveInterval=10', '-oServerAliveCountMax=3', '--', target['host']]


def probe(owner, identity):
    """Readiness only: no project code, file writes or credential output."""
    target = targets(owner).get(identity)
    if target is None:
        raise ValueError('Dieses SSH-Ziel ist für dein Konto nicht freigegeben.')
    result = probe_target(target, identity)
    if targets(owner).get(identity) != target:
        raise ValueError('Die Freigabe des SSH-Ziels wurde während der Prüfung geändert.')
    return result


def probe_target(target, identity):
    script = '''import json,os,shutil,stat,sys
from pathlib import Path
p=Path(sys.argv[1])
try:
 s=p.stat()
 checks=dict(python=sys.version_info>=(3,11),shell=Path('/bin/sh').is_file(),directory=p.is_dir() and not p.is_symlink(),owner=s.st_uid==os.getuid() and os.getuid()!=0,private=stat.S_IMODE(s.st_mode)&0o077==0,writable=os.access(p,os.W_OK))
 free=shutil.disk_usage(p).free
except OSError:
 checks=dict(python=sys.version_info>=(3,11),shell=Path('/bin/sh').is_file(),directory=False,owner=False,private=False,writable=False)
 free=0
print(json.dumps(dict(checks=checks,free_bytes=free,tools=[n for n in ('python3','git','node','npm','pnpm','cargo','go','java','dotnet') if shutil.which(n)])))
'''
    command = 'python3 -c ' + shlex.quote(script) + ' ' + shlex.quote(target['root'])
    output = bytearray()
    with subprocess.Popen(['ssh', *arguments(target), command], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          env={'PATH': os.defpath, 'HOME': '/nonexistent', 'LC_ALL': 'C'}) as child:
        try:
            deadline = time.monotonic() + 20
            with selectors.DefaultSelector() as poll:
                poll.register(child.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ValueError('Die SSH-Prüfung hat zu lange gedauert. Prüfe die Verbindung.')
                    if not poll.select(remaining):
                        continue
                    part = os.read(child.stdout.fileno(), 4096)
                    if not part:
                        break
                    output.extend(part)
                    if len(output) > 16384:
                        raise ValueError('Das SSH-Ziel hat keine gültige Prüfantwort gesendet.')
                try:
                    code = child.wait(timeout=max(.1, deadline-time.monotonic()))
                except subprocess.TimeoutExpired:
                    raise ValueError('Die SSH-Prüfung hat zu lange gedauert. Prüfe die Verbindung.') from None
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    if code:
        message = output.decode('utf-8', errors='replace')
        if 'Host key verification failed' in message or 'REMOTE HOST IDENTIFICATION HAS CHANGED' in message:
            raise ValueError('Der SSH-Hostschlüssel fehlt oder stimmt nicht überein. Lass ihn unabhängig prüfen.')
        if 'Permission denied' in message:
            raise ValueError('Der SSH-Zugang wurde abgelehnt. Prüfe das freigegebene Konto und seinen Schlüssel.')
        raise ValueError('Die Verbindung oder Python-Prüfung ist fehlgeschlagen. Prüfe das SSH-Ziel und Python 3.11.')
    try:
        result = json.loads(output)
        expected = {'python', 'shell', 'directory', 'owner', 'private', 'writable'}
        if set(result['checks']) != expected or any(type(v) is not bool for v in result['checks'].values()):
            raise ValueError()
        if type(result['free_bytes']) is not int or result['free_bytes'] < 0:
            raise ValueError()
        if not isinstance(result['tools'], list) or any(v not in ('python3','git','node','npm','pnpm','cargo','go','java','dotnet') for v in result['tools']):
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError('Das SSH-Ziel hat keine gültige Prüfantwort gesendet.') from None
    return dict(target=identity, ready=all(result['checks'].values()), **result)


def serve(repo, scope, mode, token, controller_token):
    try:
        from .code_workload import Handler, Jobs
    except ImportError:
        from code_workload import Handler, Jobs

    identity, target = selected(repo)
    settings = dict(
        LUMEN_CODE_DIRECTORY=str(repo.working),
        LUMEN_CODE_MODE=mode,
        LUMEN_CODE_LOG_DIRECTORY=str(repo.root / "jobs" / mode),
        LUMEN_CODE_LOG_BYTES=os.environ.get("LUMEN_CODE_LOG_BYTES", "16777216"),
        LUMEN_CODE_WORKLOAD_POLICY=json.dumps(dict(ports=scope["ports"], connect=scope["connect_ports"])),
    )

    def launch(command, cwd, environment, stream):
        if mode != "build":
            raise ValueError("External commands require build mode")
        if stream:
            raise ValueError("External streaming archive commands are not supported")
        env = {
            **environment,
            "LUMEN_CODE_SSH_TARGET": identity,
        }
        for name in ('LUMEN_CODE_ROOT','LUMEN_CODE_RUNTIME_TOKEN','LUMEN_CODE_RUNTIME_TOKEN_FILE','LUMEN_CODE_SSH_TARGETS'):
            if name in os.environ:env[name]=os.environ[name]
        return subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "-c", command],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.token, server.controller_token = token, controller_token
    server.jobs = Jobs(settings=settings, launch=launch)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    class Service:
        address = server.server_address[0]
        def __init__(self):
            self.stopped = False
            self.tunnels = {}
            self.tunnel_lock = threading.Lock()

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            if self.stopped:
                return
            self.stopped = True
            for process,_ in self.tunnels.values():
                process.terminate()
                try:process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill();process.wait()
            for job in list(server.jobs.items):
                server.jobs.stop(job)
            server.shutdown()
            server.server_close()

        def preview(self, port):
            if self.stopped or port not in server.jobs.policy['ports'].values():
                raise ValueError('Preview port is no longer granted')
            if not any(job['process'].poll() is None for job in server.jobs.items.values()):
                raise ValueError('Start the application server before opening its preview')
            with self.tunnel_lock:
                process,local=self.tunnels.get(port,(None,None))
                if process is None or process.poll() is not None:
                    with socket.socket() as available:
                        available.bind(('127.0.0.1',0));local=available.getsockname()[1]
                    options=[item for item in arguments(target)[:-2] if item!='-oClearAllForwardings=yes']
                    process=subprocess.Popen(['ssh',*options,'-N','-oExitOnForwardFailure=yes',
                        '-L',f'127.0.0.1:{local}:127.0.0.1:{port}','--',target['host']],
                        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                        env=dict(PATH='/usr/bin:/bin',HOME='/nonexistent',LANG='C.UTF-8'))
                    self.tunnels[port]=(process,local)
                    deadline=time.monotonic()+5
                    while time.monotonic()<deadline and process.poll() is None:
                        with socket.socket() as probe:
                            if probe.connect_ex(('127.0.0.1',local))==0:return local
                        time.sleep(.05)
                    raise ValueError('Private SSH preview forwarding failed')
            return local

    service = Service()

    def revoke():
        while not service.stopped:
            threading.Event().wait(1)
            try:
                current = selected(repo)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                current = None
            if current != (identity, target):
                service.terminate()
                return

    threading.Thread(target=revoke, daemon=True).start()
    return dict(
        service=service,
        port=server.server_address[1],
        token=token,
        controller_token=controller_token,
        mode=mode,
        target=identity,
        preview=service.preview,
    )


def read(source, size):
    output = bytearray()
    while len(output) < size:
        chunk = source.read(min(65536, size - len(output)))
        if not chunk:
            raise EOFError("SSH transfer interrupted")
        output.extend(chunk)
    return bytes(output)


def command():
    root = Path(os.environ["LUMEN_CODE_DIRECTORY"])
    # This path is controller-authored; the engine cannot select a credential or host.
    target = targets(root.parents[1].name).get(os.environ["LUMEN_CODE_SSH_TARGET"])
    if target is None:
        raise ValueError("SSH target no longer available")
    modules = {
        name: Path(__file__).with_name(name + ".py").read_text()
        for name in ("code_transfer", "code_ssh_agent")
    }
    bootstrap = (
        "import sys,types,base64,json; modules=json.loads(base64.b64decode('"
        + base64.b64encode(json.dumps(modules).encode()).decode()
        + "')); m=types.ModuleType('code_transfer');sys.modules['code_transfer']=m;exec(modules['code_transfer'],m.__dict__);exec(compile(modules['code_ssh_agent'],'<lumen-ssh-agent>','exec'),{'__name__':'__main__'})"
    )
    import shlex

    args = ['ssh', *arguments(target), shlex.join(["python3", "-u", "-c", bootstrap])]
    header = dict(
        root=target["root"],
        cache=hashlib.sha256((str(root.resolve())+json.dumps(target,sort_keys=True)).encode()).hexdigest(),
        command=sys.argv[2],
        directory=Path.cwd().relative_to(root).as_posix(),
        ports=json.loads(os.environ["LUMEN_CODE_PORTS"]),
    )
    if header["directory"] == ".":
        header["directory"] = ""
    with tempfile.TemporaryFile(dir=root.parent) as archive:
        receipt_path=os.environ.get('LUMEN_CODE_RECEIPT')
        receipt=dict(target=os.environ['LUMEN_CODE_SSH_TARGET'],state='connecting',started=time.time())
        code_evidence.save(receipt_path,receipt)
        process = subprocess.Popen(
            args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            env=dict(PATH='/usr/local/bin:/usr/bin:/bin',HOME='/nonexistent',LANG='C.UTF-8'))
        cancelled = threading.Event()

        def cancel(*_):
            if not cancelled.is_set():
                cancelled.set()
                try:
                    process.stdin.write(b"!")
                    process.stdin.flush()
                except (OSError, ValueError):
                    pass

        signal.signal(signal.SIGTERM, cancel)
        signal.signal(signal.SIGINT, cancel)
        try:
            raw = json.dumps(header).encode()
            process.stdin.write(struct.pack('!I',len(raw))+raw);process.stdin.flush()
            if read(process.stdout,1)!=b'B':raise ValueError('Missing SSH cache manifest')
            size=struct.unpack('!I',read(process.stdout,4))[0]
            if size>16*1024*1024:raise ValueError('SSH cache manifest too large')
            previous=json.loads(read(process.stdout,size))
            before=snapshot(root,archive,changed_from=previous)
            archive.flush()
            receipt.update(state='running',input=code_evidence.fingerprint(before),uploaded_bytes=os.fstat(archive.fileno()).st_size)
            code_evidence.save(receipt_path,receipt)
            archive.seek(0)
            manifest=json.dumps(before).encode()
            if len(manifest)>16*1024*1024:raise ValueError('Input manifest too large')
            process.stdin.write(struct.pack('!I',len(manifest))+manifest+struct.pack('!Q',os.fstat(archive.fileno()).st_size))
            while chunk := archive.read(65536):
                process.stdin.write(chunk)
            process.stdin.flush()
            metadata, count = None, 0
            with tempfile.TemporaryFile(dir=root.parent) as result:
                while True:
                    kind = read(process.stdout, 1)
                    size = struct.unpack("!I", read(process.stdout, 4))[0]
                    if size > 16 * 1024 * 1024:
                        raise ValueError("Invalid SSH response")
                    data = read(process.stdout, size)
                    if kind == b"O":
                        sys.stdout.buffer.write(data)
                        sys.stdout.buffer.flush()
                    elif kind == b"M":
                        if metadata is not None:
                            raise ValueError("Duplicate SSH result")
                        metadata = json.loads(data)
                    elif kind == b"A":
                        count += size
                        if count > MAX_BYTES + 64 * 1024 * 1024:
                            raise ValueError("SSH result budget exceeded")
                        result.write(data)
                    elif kind == b"F":
                        raise RuntimeError(data.decode())
                    elif kind == b"E":
                        break
                    else:
                        raise ValueError("Unknown SSH response")
                if metadata is None:
                    raise ValueError("Missing SSH result")
                if (
                    not isinstance(metadata, dict)
                    or set(metadata) != {"exit_code", "manifest", "cache_reused"}
                    or type(metadata["exit_code"]) is not int
                    or not -255 <= metadata["exit_code"] <= 255
                    or not isinstance(metadata["manifest"], dict)
                ):
                    raise ValueError("Invalid SSH result metadata")
                process.stdin.close()
                if process.wait(timeout=10) != 0:
                    raise ValueError("SSH command failed")
                result.seek(0)
                with tempfile.TemporaryDirectory(dir=root.parent, prefix=".ssh-result-") as directory:
                    unpack(result, directory)
                    with tempfile.TemporaryFile(dir=root.parent) as check:
                        transferred = snapshot(directory, check, metadata_only=True)
                    after=metadata["manifest"]
                    if delta_manifest(before,after) != transferred:
                        raise ValueError("SSH result digest mismatch")
                    conflicts = receive(root, directory, before, after, uuid.uuid4().hex)
                    receipt.update(output=code_evidence.fingerprint(after),conflicts=conflicts,downloaded_bytes=count,cache_reused=metadata["cache_reused"])
                    if conflicts:
                        receipt.update(state='conflict',exit_code=124,finished=time.time());code_evidence.save(receipt_path,receipt)
                        print(
                            "\n[Lumen: local changes preserved; conflicting outputs are in .lumen-results: "
                            + ", ".join(conflicts)
                            + "]",
                            flush=True,
                        )
                        return 124
                code = metadata["exit_code"]
                code=130 if cancelled.is_set() else code if code >= 0 else 128-code
                receipt.update(state='complete',exit_code=code,finished=time.time());code_evidence.save(receipt_path,receipt)
                return code
        finally:
            if receipt['state'] in ('connecting','running'):
                receipt.update(state='interrupted',finished=time.time());code_evidence.save(receipt_path,receipt)
            cancel()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            if not process.stdin.closed:
                process.stdin.close()
            process.stdout.close()


if __name__ == "__main__":
    try:
        sys.exit(command())
    except Exception:
        print(
            "[Lumen: SSH execution or verified result transfer failed. No local build was started.]",
            flush=True,
        )
        sys.exit(125)

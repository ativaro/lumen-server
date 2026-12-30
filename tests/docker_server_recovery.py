"""Run both recovery paths with pytest --noconftest tests/docker_server_recovery.py.

Only disposable packages on internal networks. Set RECOVERY_PACKAGE_TAG, RECOVERY_QA_IMAGE,
RECOVERY_DB_IMAGE (digest), RECOVERY_UPDATER and RECOVERY_BACKEND (local executables), RECOVERY_SEAWEED_IMAGE
(use moto for the local test server) and RECOVERY_ENGINE_ARCHIVE (pinned local archive).
The device scenario also needs RECOVERY_SFTP, RECOVERY_RCLONE and RECOVERY_OLD_UPDATER (local binaries); it runs over SMB
too when RECOVERY_SMB_IMAGE names the image of tests/samba.
The Python image must match the test venv. The Linux debug executable uses the host loader.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sysconfig
import time
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def docker(*args, data="", check=True):
    result = subprocess.run(
        ["docker", *map(str, args)],
        text=True,
        input=data,
        capture_output=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("LUMEN_")},
    )
    if check and result.returncode:
        raise RuntimeError(f"Docker {args[0]} failed ({result.returncode})")
    return result


def run(*args, **kwargs):
    return docker("run", "--rm", "--pull=never", "-i", *args, **kwargs).stdout.strip()


def package(tag, db, *, key=None, schema=1):
    registry = "ghcr.io/ativaro"
    roles = dict(
        api="server-api",
        web="server-web",
        code_runtime="code-runtime",
        rest="rest-server",
        updater="server-updater",
    )
    images = {
        name: docker(
            "image", "inspect", "--format", "{{index .RepoDigests 0}}", f"{registry}/lumen-{role}:{tag}"
        ).stdout.strip()
        for name, role in roles.items()
    }
    images["db"] = db
    assert all("@sha256:" in image for image in images.values())
    key = key or Ed25519PrivateKey.generate()
    raw = json.dumps(
        dict(
            format=2,
            sequence=schema,
            revision=tag.ljust(40, "0"),
            version=f"fixture-{schema}",
            expires=int(time.time()) + 3600,
            schema=schema,
            notes="",
            images=images,
        )
    ).encode()

    def encode(value):
        return base64.b64encode(value).decode()

    return (
        images,
        dict(registry=registry, public_key=encode(key.public_key().public_bytes_raw())),
        dict(payload=encode(raw), signature=encode(key.sign(raw))),
    )


class Installation:
    def __init__(self, path, name, bundle):
        self.path, self.name = path, name
        self.images, self.config, self.release = bundle

    def compose(self, *args, **kwargs):
        return docker(
            "compose",
            "--project-name",
            self.name,
            "--project-directory",
            self.path,
            "--env-file",
            self.path / ".env",
            "--env-file",
            self.path / "images.env",
            "-f",
            self.path / "compose.yaml",
            "-f",
            self.path / "compose.override.yaml",
            *args,
            **kwargs,
        ).stdout.strip()

    def sql(self, text):
        return self.compose(
            "exec",
            "-T",
            "db",
            "psql",
            "-XqAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "lumen",
            "-d",
            "lumen",
            data=text,
        )

    def prepare(self, origin="http://127.0.0.1:18443"):
        self.path.mkdir(mode=0o700)
        used = docker(
            "network",
            "inspect",
            "--format",
            "{{range .IPAM.Config}}{{println .Subnet}}{{end}}",
            *docker("network", "ls", "-q").stdout.split(),
        ).stdout
        mount = ["--network=none", "--read-only", "--user", "0:0", "-v", f"{self.path}:/install"]
        api = self.images["api"]
        run(
            *mount,
            "-e",
            "LUMEN_USED_NETWORKS=" + used,
            "--entrypoint",
            "/usr/local/bin/lumen-backend",
            api,
            "container-install",
            "prepare",
            "--host-dir",
            self.path,
            "--origin",
            origin,
            "--bind",
            "127.0.0.1",
            "--name",
            self.name,
            "--email",
            "",
            "--uid",
            os.getuid(),
            "--gid",
            os.getgid(),
        )
        (self.path / "compose.yaml").write_text(
            run("--network=none", "--entrypoint", "/bin/cat", api, "/app/compose.yaml") + "\n"
        )
        (self.path / "compose.override.yaml").write_text(
            "networks: {outside: {internal: true}}\nservices:\n  web:\n    ports: !reset []\n"
        )
        (self.path / "images.env").write_text(
            "".join(f"LUMEN_{r.upper()}_IMAGE={v}\n" for r, v in self.images.items())
        )
        (self.path / "updater").mkdir(mode=0o700)
        (self.path / "updater/config.json").write_text(json.dumps(self.config))
        (self.path / "installed-release.json").write_text(json.dumps(self.release))
        run(*mount, "--entrypoint", "/usr/bin/touch", api, "/install/updater-api/operation.lock")
        self.up()

    def up(self):
        self.compose(
            "up",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "120",
            "-d",
            "db",
            "rest",
            "api",
            "web",
            "code-runtime",
            "worker",
        )

    def remove(self):
        if not self.path.exists():
            return
        if (self.path / "images.env").exists():
            self.compose("--profile", "meet", "down", "--volumes", "--remove-orphans", "--timeout", "5")
        run(
            "--network=none",
            "--user",
            "0:0",
            "-v",
            f"{self.path}:/install",
            "--entrypoint",
            "/bin/sh",
            self.images["api"],
            "-c",
            "rm -rf /install/* /install/.[!.]*",
        )
        self.path.rmdir()

    def service_args(self, net, *, online=False):
        mounts = []
        if os.environ.get("RECOVERY_RCLONE"):
            mounts.extend(["-v", os.environ["RECOVERY_RCLONE"] + ":/usr/local/bin/rclone:ro"])
        for lib in ("libgcc_s.so.1", "libc.so.6", "libm.so.6", "ld-linux-x86-64.so.2"):
            dest = "lib64" if lib.startswith("ld-") else "lib"
            mounts.extend(["-v", f"/usr/lib/{lib}:/{dest}/{lib}:ro"])
        return (
            "run",
            "--pull=never",
            "--rm",
            "-d" if online else "-i",
            "--name",
            # A killed --rm container can still own its name while Docker removes it.
            self.name + ("-updater-" + uuid4().hex[:10] if online else "-service"),
            "--log-driver=none",
            "--network",
            net,
            "--user",
            "0:0",
            "--tmpfs",
            "/tmp",
            "-e",
            "LD_LIBRARY_PATH=/lib",
            *mounts,
            "-v",
            "/var/run/docker.sock:/var/run/docker.sock",
            "-v",
            f"{self.path}:{self.path}",
            "-v",
            os.environ["RECOVERY_UPDATER"] + ":/probe:ro",
            "-v",
            f"{self.path}/updater-api:/run/lumen-updater",
            "--entrypoint",
            "/probe",
            self.images["updater"],
            "serve" if online else "server-backup",
            self.path,
        )

    @contextmanager
    def online(self, network):
        sock = self.path / "updater-api/control.sock"
        previous = sock.stat().st_mtime_ns if sock.is_socket() else None
        service = docker(*self.service_args(network, online=True)).stdout.strip()
        try:
            for _ in range(360):
                if sock.is_socket() and sock.stat().st_mtime_ns != previous:
                    yield service
                    return
                time.sleep(0.5)
            raise AssertionError("Updater did not start")
        finally:
            docker("stop", "--time", "5", service, check=False)

    def service(self, net, *, rejected=False, interrupted=False, **request):
        result = docker(
            *self.service_args(net),
            data=json.dumps(request),
            check=False,
        )
        if interrupted:
            assert result.returncode == 137 and not result.stdout
            return
        if rejected:
            assert result.returncode != 0 and not result.stdout and "Lumen Updater:" in result.stderr
            return
        if result.returncode:
            raise RuntimeError("The backup service failed during " + request["action"])
        return json.loads(result.stdout)

    def interrupt(self, network, sheet, identity):
        # Kill the one-shot service after the irreversible boundary, while the
        # first tree is being restored. Never use a timer to guess that phase.
        with ThreadPoolExecutor(max_workers=1) as pool:
            op = pool.submit(
                self.service, network, action="restore", sheet=sheet, id=identity, interrupted=True
            )
            self.kill_when_writing(self.name + "-service", op.done)
            op.result()

    def kill_when_writing(self, service, done):
        marker = self.path / "updater-api/maintenance"
        deadline = time.monotonic() + 180
        while not done() and time.monotonic() < deadline:
            if marker.exists() and self.compose(
                "exec", "-T", "db", "psql", "-XqAt", "-U", "lumen", "-d", "postgres",
                "-c", "SELECT count(*) FROM pg_database WHERE datname='lumen'",
            ) == "0":
                docker("kill", service)
                assert marker.exists() and (self.path / "updater/server-restore.json").exists()
                return
            time.sleep(0.1)
        raise AssertionError("Did not interrupt recovery during the write")

    def kill_during_browser_restore(self, network, python, sheet, identity):
        original = self.secret("LUMEN_SECRET_KEY")
        marker = self.path / "updater-api/setup-restore"
        with self.online(network) as service:
            self.api(python, token=self.secret("LUMEN_SETUP_TOKEN"), restore=sheet, id=identity)
            assert marker.read_text() == "running"
            self.kill_when_writing(service, lambda: marker.read_text() != "running")
        # Startup must reopen the empty package without credentials or another POST.
        with self.online(network):
            assert "unterbrochen" in marker.read_text()
            assert not (self.path / "updater-api/maintenance").exists()
            assert self.sql("SELECT count(*) FROM users") == "0"
            assert self.secret("LUMEN_SECRET_KEY") == original
            self.check_files(saved=False)

    def api(self, python, **data):
        return run(
            "--network",
            "container:" + self.compose("ps", "-q", "api"),
            "--log-driver=none",
            *python,
            "-c",
            CLIENT,
            data=json.dumps(data),
        )

    def secret(self, key):
        return json.loads((self.path / ".lumen-install.json").read_text())["secrets"][key]


class BrowserInstallation(Installation):
    cluster = False
    cluster_key = r' $host # \n " ' * 4

    def prepare_with_files(self):
        self.prepare()
        self.certificate = self.domain_certificate("")
        # Give the public package the pinned archive locally, never over the
        # internet. It performs the actual digest check and extraction.
        archive = os.environ["RECOVERY_ENGINE_ARCHIVE"]
        mount = ["--network=none", "--user", "0:0", "-v", f"{self.path}:/install"]
        run(*mount, "-v", f"{archive}:/archive:ro", "--entrypoint", "/bin/sh", self.images["api"], "-ec", """
            cd /install
            mkdir -p app/code-runtime/engine caddy-data/caddy/certificates/acme.example.test/site.example.test
            echo local > app/unrelated
            echo fixture > caddy-data/caddy/certificates/acme.example.test/site.example.test/site.example.test.crt
            cp /archive app/code-runtime/engine/opencode-linux-x64-baseline.tar.gz
            chown -R 10001:10001 app/code-runtime/engine
        """)
        self.compose("stop", "worker", "code-runtime", "api")
        # The worker and code runtime share the API network.
        self.up()
        for _ in range(90):
            if self.compose("exec", "-T", "api", "sh", "-c", "test -s /data/code-runtime/engine/used && echo ready", check=False) == "ready":
                return
            time.sleep(1)
        raise AssertionError("The public package did not load OpenCode")

    def domain_certificate(self, prefix):
        # A real certificate for our test domain from the package's local CA.
        # Public ACME cannot run in an isolated network.
        path = "caddy/certificates/local/site.example.test/site.example.test.crt"
        return run(
            "--network=none", "--user", "0:0", "-v", f"{self.path}:/install:ro",
            "--entrypoint", "/bin/sh", self.images["api"], "-ec",
            'test -s "$1" && sha256sum "$1"', "verify", f"/install/caddy-data/{prefix}{path}",
        ).split()[0]

    def check_files(self, saved):
        before = ".before-restore/" if saved else ""
        assert self.domain_certificate(before) == self.certificate
        version = json.loads((Path(__file__).parents[1] / "deploy/engine/upstream.json").read_text())["version"]
        run("--network=none", "--user", "0:0", "-v", f"{self.path}:/install:ro",
            "--entrypoint", "/bin/sh", self.images["api"], "-ec", """
            cd /install
            test "$(cat app/${1}unrelated)" = local
            test -s app/${1}code-runtime/engine/used
            test -s app/${1}code-runtime/engine/"$2"/opencode
            test "$(cat caddy-data/${1}caddy/certificates/acme.example.test/site.example.test/site.example.test.crt)" = fixture
        """, "verify", before, version)

    def up(self):
        override = self.path / "compose.override.yaml"
        if "lumen-backend" not in override.read_text():
            override.write_text(override.read_text().replace(
                "    ports:",
                "    environment: {LUMEN_WEB_ADDRESS: 'https://site.example.test:18443', "
                "LUMEN_WEB_TLS: 'tls internal'}\n    ports:",
            ))
            with override.open("a") as out:
                for name in ("api", "worker"):
                    # Suppress provisioning the unrelated bundled meeting service.
                    out.write(f"  {name}:\n")
                    env = dict(LUMEN_LIVEKIT_URL="wss://meet.invalid") if name == "api" else {}
                    if self.cluster:
                        env.update(LUMEN_SECRET_KEY=self.cluster_key.replace("$", "$$"))
                    out.write(f"    environment: {json.dumps(env)}\n")
                    out.write(f"    volumes:\n      - {os.environ['RECOVERY_BACKEND']}:/usr/local/bin/lumen-backend:ro\n")
        super().up()


def vault(path, install):
    for args in [["db-create", "-p", path], ["add", path, "Sample Entry"], ["show", path, "Sample Entry"]]:
        subprocess.run(
            ["keepassxc-cli", *args],
            input=b"synthetic passphrase\nsynthetic passphrase\n",
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
    data = path.read_bytes()
    path.unlink()
    digest = hashlib.sha256(data).hexdigest()
    # Use a supported inline version to keep the test on the package disks.
    install.sql(f"""INSERT INTO vault_versions(id,user_id,current,sha256,data,size)
       SELECT gen_random_uuid(),id,true,'{digest}',decode('{data.hex()}','hex'),{len(data)} FROM users;""")
    return digest


CLIENT = """
import hashlib, httpx, json, sys
data=json.load(sys.stdin)
url='http://127.0.0.1:18443'
c=httpx.Client(base_url='http://127.0.0.1:8090',headers={'Origin':url,'Host':'127.0.0.1:18443'})
credentials=dict(email='owner@k1.invalid',password='Synthetic phrase for test installation only')
def backup(path, body=None):
    r=c.get(path,timeout=125) if body is None else c.post(path,json=body,timeout=125)
    assert 'no-store' in r.headers.get('cache-control','')
    return r.raise_for_status().json()
if 'restore' in data:
    path='/api/auth/restore'
    args=dict(token=data['token'],sheet=data['restore'])
    stands=backup(path,dict(action='list',**args))
    if data['restore']['format']==1:
        (stand,)=stands
    else:
        stand=next(item for item in stands if item['id']==data['id'])
    assert stand['compatible'] and stand['version']=='fixture-506' and stand['time'] and stand['size']>0
    assert stand['id']==data['id'] and isinstance(stand['missing'],int)
    missing=backup(path,dict(action='details',id=stand['id'],**args))
    assert len(missing)==stand['missing']
    assert backup(path,dict(action='restore',id=stand['id'],**args))['accepted']
    sys.exit(0)
if 'token' in data:
    auth=c.post('/api/auth/setup',json=dict(**credentials,token=data['token'],name='Synthetic'))
else:
    auth=c.post('/api/auth/login',json=credentials)
c.headers['X-Lumen-CSRF']=auth.raise_for_status().json()['csrf']
who=c.get('/api/me').raise_for_status().json()
person=who['user']
assert person['email']==credentials['email'] and person['admin']
if 'device' in data:
    path='/api/server-backup'
    target=data['device']
    if target.get('kind')=='sftp':
        pin=backup(path,dict(action='host_key',address=target['address'],port=target['port']))
        target.update(pin)
    if 'full' in data:
        result=c.post(path,json=dict(action='check',target=target),timeout=125)
        assert result.status_code==409 and 'Platz' in result.text
        sys.exit(0)
    assert backup(path,dict(action='check',target=target))['checked']
    policy=dict(enabled=False,hour=3,zone='UTC',retain_days=30,warn_hours=36)
    status=backup(path,dict(action='add',name=data['name'],target=target,policy=policy))
    item=next(t for t in status['targets'] if t['name']==data['name'])
    sheet=backup(path,dict(action='sheet',id=item['id']))
    if 'kind' in target:
        assert target['secret'] not in json.dumps([sheet,status])
        assert 'secret' not in sheet['target']
    print(json.dumps(sheet))
    sys.exit(0)
if 'target' in data:
    import time
    path='/api/server-backup'
    target=data['target']
    assert backup(path,dict(action='check',target=target))['checked']
    policy=dict(enabled=False,hour=3,zone='UTC',retain_days=30,warn_hours=36)
    (item,)=backup(path,dict(action='add',name='Sample',target=target,policy=policy))['targets']
    assert 'secret' not in json.dumps(item) and 'cipher' not in json.dumps(item)
    sheet=backup(path,dict(action='sheet',id=item['id']))
    assert sheet['target']['secret']==target['secret']
    backup(path,dict(action='run',id=item['id'],revision=item['revision']))
    for _ in range(240):
        (status,)=backup(path)['targets']
        if not status['running']:
            assert status["last"] and status["last_probe"] and not status["failed"] and not status["probe_failed"]
            break
        time.sleep(1)
    else:
        raise AssertionError('Timed out waiting for the backup')
    review=backup(path,dict(action='inspect',sheet=sheet))
    assert review['count']==1 and review['oldest']==status['last']
    (changed,)=backup(path,dict(action='credentials',id=item['id'],revision=status['revision'],
        access='replacement',secret='replacement'))['targets']
    assert all(changed[k]==status[k] for k in ('policy','last','last_probe','next'))
    assert not changed['confirmed']
    sheet=backup(path,dict(action='sheet',id=item['id']))
    assert sheet['target']['access']=='replacement'
    print(json.dumps(sheet))
    sys.exit(0)
if 'token' in data:
    if who.get('installation_pending'):
        v=c.get('/api/installation').raise_for_status().json()
        for step in (1,2,2):
            v=c.put('/api/installation',json=dict(step=step,revision=v['revision'],complete=v['step']==2)).raise_for_status().json()
    sys.exit(0)
body=bytes(range(256))*999
root='/api/vault/personal/versions'
if 'locations' in data:
    def put(name):
        return c.post('/api/files',files={'file':(name,body+name.encode(),'application/octet-stream')}).raise_for_status().json()['id']
    sealed=put('sealed')
    remote=c.post('/api/storage/targets',json=dict(name='Bucket',kind='s3',endpoint='http://s3:8333',bucket='files',
                  access_key='unused',secret_key='unused')).raise_for_status().json()
    c.put('/api/storage/classes/data',json=dict(target_id=remote['id'])).raise_for_status()
    print(json.dumps([sealed,put('remote')]))
    sys.exit(0)
if 'proof' not in data:
    note=c.post('/api/documents',json=dict(title='Recovery proof',body='Test note')).raise_for_status().json()['id']
    file=c.post('/api/files',files={'file':('file.bin',body,'application/octet-stream')}).raise_for_status().json()['id']
    version=c.get(root).raise_for_status().json()[0]['id']
    print(json.dumps([note,file,version,person['id']]))
else:
    note,file,version,owner=json.loads(data['proof'])
    assert owner==person['id']
    if 'turn' in data:
        assert c.get('/api/conversations/'+data['turn']).raise_for_status().json()['prompt']=='Synthetic'
    for item,name in zip(data.get('extra',[]), ('sealed','remote')):
        assert c.get('/api/files/'+item+'/content').raise_for_status().content==body+name.encode()
    assert c.get('/api/files/'+file+'/content').raise_for_status().content==body
    assert c.get('/api/documents/'+note).raise_for_status().json()['body']=='Test note'
vault=c.get(root+'/'+version+'/content').raise_for_status().content
assert hashlib.sha256(vault).hexdigest()==data['digest']
if 'turn' in data:
    print(vault.hex())
"""

SEED = """
BEGIN;
INSERT INTO invitations SELECT 'temporary',id,now()+interval '1 hour',false FROM users;
INSERT INTO recovery_codes SELECT id,'temporary',now()+interval '1 hour' FROM users;
INSERT INTO recovery_codes SELECT id,'permanent',NULL FROM users;
INSERT INTO device_pairings(id,user_id,name,code_hash) SELECT gen_random_uuid(),id,'fresh','temporary' FROM users;
INSERT INTO devices(id,user_id,name,token_hash,revoked)
SELECT gen_random_uuid(),id,d,d||id,true FROM users CROSS JOIN unnest(ARRAY['lost','rescue']) d;
INSERT INTO backup_recovery(id,user_id,source_device,target_device,token_hash,token_cipher,expires)
SELECT gen_random_uuid(),a.user_id,a.id,b.id,'temporary','temporary',now()+interval '1 hour'
FROM devices a JOIN devices b ON b.user_id=a.user_id AND a.name='lost' AND b.name='rescue';
INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES
(gen_random_uuid(),'mail.invalid',993,'imap','ssl'),(gen_random_uuid(),'mail.invalid',465,'smtp','ssl');
INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target)
SELECT gen_random_uuid(),id,ROW(id,NULL)::lumen_data_owner,'Test','owner@k1.invalid','',
(SELECT id FROM mail_targets WHERE protocol='imap'), (SELECT id FROM mail_targets WHERE protocol='smtp') FROM users;
INSERT INTO mail_drafts(id,user_id,data_owner,account_id,recipients,subject,body,state,scheduled_at,approved_revision)
SELECT gen_random_uuid(),user_id,data_owner,id,'["test@k1.invalid"]',s,'Test',s,now()-interval '1 hour',1
FROM mail_accounts CROSS JOIN unnest(ARRAY['queued','scheduled','sending']) s;
INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,enabled,next_run)
SELECT gen_random_uuid(),id,ROW(id,NULL)::lumen_data_owner,'Test','assistant','Test','interval',60,'0 9 * * *','UTC',true,now()-interval '1 hour' FROM users;
INSERT INTO procrastinate_jobs(queue_name,task_name,args,status)
VALUES ('default','synthetic','{}','todo'),('default','synthetic','{}','doing');
INSERT INTO tasks(id,conversation_id,data_owner,actor_id,title,prompt,kind,state,idempotency_key,request_hash)
SELECT t,t,ROW(id,NULL)::lumen_data_owner,id,'Fixture','Synthetic','assistant',s,t::text,'fixture'
FROM users CROSS JOIN (SELECT s,gen_random_uuid() t FROM unnest(ARRAY['queued','running','waiting_device','waiting_approval']) s) w;
INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,
 confirmation,decision_state,decision_generation,decision_expires)
SELECT gen_random_uuid(),id,data_owner,actor_id,'test','{}','completed',
 '{"effect":{"line":"Done"}}','queued',0,now() FROM tasks WHERE state='running';
INSERT INTO outbox(task_id,queued) SELECT id,false FROM tasks;
INSERT INTO notifications(user_id,title,data_owner,push_pending) SELECT id,'Held',ROW(id,NULL)::lumen_data_owner,true FROM users;
INSERT INTO device_schedules(id,user_id,name,request,interval_minutes,next_run,enabled)
SELECT gen_random_uuid(),id,'Test','{}',60,now()-interval '1 hour',true FROM users;
COMMIT;
"""


def check_pending_inbox(install):
    # Exercise the same SQL on the restored package, including the independent
    # routine check reader introduced after package schema 470. Roll back the fixture.
    root = Path(__file__).resolve().parents[1]
    stop = (root / "updater/src/sql/stop-delivery.sql").read_text()
    setup = """
ALTER TABLE routines ADD COLUMN IF NOT EXISTS check_pending jsonb;
INSERT INTO inbox_account_processing(account_id,owner_id,validity,latest_uid,monitored_at)
SELECT id,user_id,9,99,now() FROM mail_accounts ON CONFLICT(account_id) DO UPDATE SET latest_uid=99,validity=9,monitored_at=now();
WITH message AS (
  INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid)
  SELECT gen_random_uuid(),user_id,id,'INBOX',9,99 FROM mail_accounts RETURNING id,owner_id
)
INSERT INTO inbox_mail_analyses(id,owner_id,message_id,task_id,purpose,automatic)
SELECT gen_random_uuid(),owner_id,id,(SELECT id FROM tasks LIMIT 1),'summary',true FROM message;
UPDATE routines SET check_pending='{"fixture":true}';
SELECT count(*) FROM inbox_mail_analyses WHERE automatic AND NOT notified;
SELECT count(*) FROM inbox_account_processing WHERE latest_uid IS NOT NULL;
"""
    check = """
SELECT count(*) FROM inbox_mail_analyses WHERE automatic AND NOT notified;
SELECT count(*) FROM inbox_account_processing WHERE latest_uid IS NOT NULL;
SELECT count(*) FROM routines WHERE check_pending IS NOT NULL;
ROLLBACK;
"""
    assert install.sql(
        "BEGIN;" + setup + stop.split("BEGIN;", 1)[1].rsplit("COMMIT;", 1)[0] + check
    ).splitlines() == ["1", "1", "0", "0", "0"]


def night(tmp, source, network, target, key):
    """Only kubectl is a stand-in. Forward the real streams to the two package containers."""
    sheet = source.service(network, action="init", target=target)

    def api(*args, data=""):
        return source.compose("exec", "-T", "api", *args, data=data)

    cipher = json.loads(api("lumen-backend", "update-probe", "server-backup",
                            data=json.dumps(dict(sheet=sheet, zone="UTC", hour=3, now=int(time.time())))))["cipher"]
    api("sh", "-ec", "mkdir -p /data/server-updates; cat > /data/server-updates/night",
        data=json.dumps(dict(release=source.release, id=sheet["repository"], night="night:today",
                             histories={}, locations=True, cipher=cipher)))
    (tmp / "namespace").write_text("test")
    (tmp / "update-source.json").write_text(json.dumps(dict(channel="", registry=source.config["registry"])))
    (tmp / "release.pub").write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    spec = dict(nodeName="here", containers=[dict(name=k, image=v) for k, v in source.images.items()])
    pod = dict(spec=spec, status=dict(conditions=[dict(type="Ready", status="True")]))
    sets = [dict(metadata=dict(name="test-"+part), spec=dict(template=dict(spec=spec))) for part in ("app", "db")]
    shim = tmp / "kubectl"
    shim.write_text(f"""#!/bin/sh
set -e
case "$1:$3" in
get:statefulset/test-app) echo '{{"spec":{{"replicas":1}}}}';;
get:pod/test-*-0) echo '{json.dumps(pod)}';;
get:statefulsets,deployments) echo '{json.dumps(dict(items=sets))}';;
exec:-i) case "$6" in
 api) id={source.compose("ps", "-q", "api")};;
 postgres) id={source.compose("ps", "-q", "db")};;
 *) exit 1;; esac
 shift 7; exec docker exec -i "$id" "$@";;
*) exit 1;; esac
""")
    shim.chmod(0o755)
    tools = docker("create", "--network=none", "--pull=never", source.images["updater"]).stdout.strip()
    try:
        for tool in ("restic", "docker"):
            docker("cp", tools + ":/usr/local/bin/" + tool, tmp)
    finally:
        docker("rm", tools)
    root = "/var/lib/lumen-updater"
    (tmp / "audio").mkdir()
    (tmp / "audio/sample").write_bytes(b"audio")
    group = run("--network=none", "-v", "/var/run/docker.sock:/socket:ro", "--entrypoint", "stat",
                os.environ["RECOVERY_QA_IMAGE"], "-c", "%g", "/socket")
    run("--network", network, "--log-driver=none", "--user", "10001:10001", "--group-add", group,
        "--tmpfs", f"{root}:uid=10001,gid=10001,mode=0700", "-e", "LUMEN_UPDATER_NAME=test",
        "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", f"{tmp}/namespace:/var/run/secrets/kubernetes.io/serviceaccount/namespace:ro",
        "-v", f"{tmp}:/etc/lumen-updater:ro", "-v", f"{source.path}/app:{root}/app",
        "-v", f"{source.path}/keys/key:{root}/keys/key:ro", "--tmpfs", f"{root}/backups:uid=10001,gid=10001,mode=0700",
        "-v", f"{tmp}/audio:{root}/app/audio:ro", "-v", os.environ["RECOVERY_UPDATER"]+":/probe:ro",
        "-v", f"{shim}:/usr/local/bin/kubectl:ro", "-v", f"{tmp}/docker:/usr/local/bin/docker:ro",
        "-v", f"{tmp}/restic:/usr/local/bin/restic:ro", "--entrypoint", "sh", os.environ["RECOVERY_QA_IMAGE"],
        "-ec", f"umask 077; echo device > {root}/backups/sample; exec /probe night")
    return sheet


@pytest.mark.parametrize("cluster", [False, True], ids=["docker", "night"])
def test_restore_package_from_sheet(tmp_path, cluster):
    python = [
        "-v",
        sysconfig.get_path("purelib") + ":/libraries:ro",
        "-e",
        "PYTHONPATH=/libraries",
        "--entrypoint",
        "python3",
        os.environ["RECOVERY_QA_IMAGE"],
    ]
    network = "recovery-" + uuid4().hex[:12]
    key = Ed25519PrivateKey.generate()
    images = os.environ["RECOVERY_PACKAGE_TAG"], os.environ["RECOVERY_DB_IMAGE"]
    bundle = package(*images, key=key, schema=506)
    newer = package(*images, key=key, schema=509)
    first = BrowserInstallation(tmp_path / "first", network + "-first", bundle)
    second = BrowserInstallation(tmp_path / "second", network + "-second", newer)
    docker("network", "create", "--internal", network)
    try:
        image = os.environ["RECOVERY_SEAWEED_IMAGE"]
        args = (
            [*python, "-m", "moto.server", "-H", "0.0.0.0", "-p", "8333"]
            if image == "moto"
            else [image, "server", "-s3", "-ip=s3", "-ip.bind=0.0.0.0", "-dir=/data"]
        )
        docker(
            "run",
            "--pull=never",
            "--rm",
            "-d",
            "--network",
            network,
            "--network-alias",
            "s3",
            "--name",
            network,
            *args,
        )
        run(
            "--network",
            network,
            *python,
            "-c",
            """import boto3
s3=boto3.client('s3',endpoint_url='http://s3:8333',aws_access_key_id='unused',
             aws_secret_access_key='unused',region_name='us-east-1')
for bucket in ('recovery','files'): s3.create_bucket(Bucket=bucket)""",
        )
        first.cluster = cluster
        first.prepare()
        first.api(python, token=first.secret("LUMEN_SETUP_TOKEN"))
        digest = vault(tmp_path / "sample.kdbx", first)
        proof = first.api(python, digest=digest)
        first.compose("stop", "worker")
        first.sql(SEED)
        turn = first.sql("SELECT conversation_id FROM tasks WHERE state='running'")
        # Restore the old local budget and keep the earlier column-migration check as well.
        first.sql("""
            ALTER TABLE infrastructure_wishes DROP COLUMN origin_unknown;
            UPDATE storage_targets SET budget_bytes=107374182400 WHERE kind='local';
            DELETE FROM schema_migrations WHERE version IN ('497_wish_origin.sql','509_storage_budget_optional.sql');
        """)
        assert first.sql("SELECT max(version) FROM schema_migrations") < "509_"
        expected = hashlib.sha256((first.cluster_key if cluster else first.secret("LUMEN_SECRET_KEY")).encode()).digest()
        # The API checks access from the package. It only sees our internal S3.
        docker("network", "connect", network, first.compose("ps", "-q", "api"))
        target = dict(
            endpoint="http://s3:8333",
            bucket="recovery",
            prefix="testing",
            region="us-east-1",
            access="unused",
            secret="unused",
        )
        # Docker leaves the objects in their bucket. The cluster night copies them onto the new server.
        first.sql("UPDATE storage_targets SET encryption_enabled=true WHERE kind='local'")
        extra = json.loads(first.api(python, locations=True))
        assert len(extra) == 2
        assert first.sql("""SELECT f.name,t.kind,o.header IS NOT NULL FROM files f JOIN storage_objects o
            ON o.key=f.id::text JOIN storage_targets t ON t.id=o.target_id ORDER BY f.name""").splitlines() == [
                "file.bin|local|f", "remote|s3|f", "sealed|local|t"]
        if cluster:
            settings = tmp_path / "settings"
            settings.mkdir()
            sheet = night(settings, first, network, target, key)
        else:
            with first.online(network):
                sheet = json.loads(first.api(python, target=target))
        (only,) = first.service(network, action="list", sheet=sheet)
        first.service(network, action="restore", sheet=sheet, id=only["id"], rejected=True)
        first.remove()
        second.prepare_with_files()
        def meeting_key():
            return second.compose("exec", "-T", "api", "sha256sum", "/service-keys/meetings/key")

        if cluster:
            fresh = meeting_key()
            chosen = only
        else:
            original = second.secret("LUMEN_SECRET_KEY")
            second.service(network, action="restore", sheet=sheet, id="0" * 64, rejected=True)
            (chosen,) = second.service(network, action="list", sheet=sheet)
            second.interrupt(network, sheet, chosen["id"])
            assert second.service(network, action="cancel")["cancelled"]
            second.check_files(saved=False)
            assert second.secret("LUMEN_SECRET_KEY") == original
            assert second.sql("SELECT count(*) FROM users;") == "0"
            assert not (second.path / "updater-api/maintenance").exists()
            second.interrupt(network, sheet, chosen["id"])
            second.service(network, action="restore", sheet=sheet, id="0" * 64, rejected=True)
            result = second.service(network, action="restore", sheet=sheet, id=chosen["id"])
            assert result["restored"]
            second.check_files(saved=True)
            second.api(python, digest=digest, proof=proof)
            # Preserve the recovery/resume check above. Start empty once more
            # and close the HTTP client as soon as the service acknowledges.
            second.remove()
            second.prepare_with_files()
            second.kill_during_browser_restore(network, python, sheet, chosen["id"])
        with second.online(network):
            second.api(python, token=second.secret("LUMEN_SETUP_TOKEN"), restore=sheet, id=chosen["id"])
            marker = second.path / "updater-api/setup-restore"
            for _ in range(600):
                if marker.read_text() != "running":
                    break
                time.sleep(1)
            assert marker.read_text() == ""
        run(
            "--network=none",
            "--read-only",
            "--user",
            "0:0",
            "-v",
            f"{second.path}:/install",
            "-v", os.environ["RECOVERY_BACKEND"] + ":/usr/local/bin/lumen-backend:ro",
            "--entrypoint",
            "/usr/local/bin/lumen-backend",
            second.images["api"],
            "container-install",
            "check",
            "--host-dir",
            second.path,
        )
        second.check_files(saved=True)
        assert hashlib.sha256(second.secret("LUMEN_SECRET_KEY").encode()).digest() == expected
        assert second.sql("""SELECT count(*) FROM schema_migrations WHERE version='497_wish_origin.sql';
            SELECT count(*) FROM information_schema.columns
            WHERE table_name='infrastructure_wishes' AND column_name='origin_unknown';""").splitlines() == ["1", "1"]
        assert second.sql("""SELECT count(*) FROM invitations WHERE NOT used;
            SELECT count(*) FROM device_pairings WHERE state='pending';
            SELECT count(*) FROM recovery_codes WHERE expires IS NOT NULL;
            SELECT count(*) FROM recovery_codes WHERE code_hash='permanent';
            SELECT bool_and(revoked) FROM backup_recovery;""").splitlines() == ["0","0","0","1","t"]
        assert second.sql("SELECT count(*) FROM schema_migrations WHERE version='509_storage_budget_optional.sql'") == "1"
        assert second.sql("SELECT budget_bytes FROM storage_targets WHERE kind='local'") == "9007198180999168"
        check_pending_inbox(second)
        if cluster:
            assert fresh == meeting_key()
            assert second.sql("SELECT config_cipher LIKE 'held:%' FROM storage_targets WHERE kind='s3'") == "t"
            restored = tmp_path / "restored.kdbx"
            restored.write_bytes(bytes.fromhex(second.api(python, digest=digest, proof=proof, turn=turn)))
            subprocess.run(["keepassxc-cli", "show", restored, "Sample Entry"], input=b"synthetic passphrase\n",
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            assert second.compose("exec", "-T", "api", "cat", "/data/audio/sample") == "audio"
            assert run("--network=none", "-v", f"{second.path}/backups:/data:ro", "--entrypoint", "sh",
                       "--user", "0:0", second.images["api"], "-ec", 'cat /data/sample; stat -c "%u %g %a" /data/sample'
                       ).splitlines() == ["device", "10001 10001 600"]
            for role in ("api", "worker"):
                digest_line = second.compose("exec", "-T", role, "sh", "-c", 'printf %s "$LUMEN_SECRET_KEY" | sha256sum')
                assert digest_line.split()[0] == expected.hex()
        else:
            assert second.sql("SELECT config_cipher LIKE 'held:%' FROM storage_targets WHERE kind='s3'") == "f"
            docker("network", "connect", network, second.compose("ps", "-q", "api"))
        for restart in range(3):
            if restart:
                second.compose("stop", "--timeout", "10")
                second.up()
            second.api(python, digest=digest, proof=proof, extra=extra)
            assert second.sql("""SELECT subject,state,scheduled_at IS NULL,approved_revision IS NULL FROM mail_drafts ORDER BY subject;
                SELECT state,decision_state FROM assistant_tool_calls WHERE confirmation ? 'effect';
                SELECT enabled FROM routines;
                SELECT status FROM procrastinate_jobs WHERE task_name='synthetic' ORDER BY id;
                SELECT state,count(*) FROM tasks GROUP BY state ORDER BY state;
                SELECT push_pending FROM notifications WHERE title='Held';
                SELECT enabled FROM device_schedules;
                SELECT count(*) FROM outbox;""").splitlines() == [
                "queued|pending|t|t",
                "scheduled|pending|t|t",
                "sending|uncertain|t|t",
                "completed|queued",
                "f",
                "failed",
                "failed",
                "failed|3",
                "interrupted|1",
                "f",
                "f",
                "0",
            ]
    finally:
        first.remove()
        second.remove()
        docker("rm", "-f", network, check=False)
        docker("network", "rm", network)


@pytest.mark.parametrize("kind", ["sftp", *(["smb"] if os.environ.get("RECOVERY_SMB_IMAGE") else [])])
def test_device_night_and_downgrade(tmp_path, monkeypatch, kind):
    """The same package on two empty disks. All peers live on one internal network."""
    python = ["-v", sysconfig.get_path("purelib") + ":/libraries:ro", "-e", "PYTHONPATH=/libraries",
              "--entrypoint", "python3", os.environ["RECOVERY_QA_IMAGE"]]
    network = "recovery-" + uuid4().hex[:12]
    bundle = package(os.environ["RECOVERY_PACKAGE_TAG"], os.environ["RECOVERY_DB_IMAGE"], schema=506)
    first = BrowserInstallation(tmp_path / "first", network + "-first", bundle)
    second = BrowserInstallation(tmp_path / "second", network + "-second", bundle)
    password = " fixture-" + uuid4().hex + " "
    device = dict(kind=kind, address="store", access="fixture", secret=password)
    device |= dict(port=2022, prefix="/") if kind == "sftp" else dict(port=445, prefix="", share="backup")
    s3 = dict(endpoint="http://s3:8333", region="us-east-1", bucket="recovery", prefix="testing",
              access="unused", secret="unused")
    store = network + "-store"
    monkeypatch.setenv("RCLONE_PASS", password)
    monkeypatch.setenv("SMB_PASSWORD", password)
    server = ["-e", "RCLONE_USER=fixture", "-e", "RCLONE_PASS", "-e", "HOME=/tmp", "--user", "0:0",
              "-v", os.environ["RECOVERY_SFTP"] + ":/fixture:ro", "--entrypoint", "/fixture",
              os.environ["RECOVERY_QA_IMAGE"], "serve", "sftp", "/store", "--addr", ":2022"]
    if kind == "smb":
        server = ["-e", "SMB_PASSWORD", os.environ["RECOVERY_SMB_IMAGE"]]
    docker("network", "create", "--internal", network)
    try:
        docker("run", "-d", "--pull=never", "--network", network, "--name", store, "--network-alias", "store", *server)
        docker("exec", store, "mkdir", "-p", "/store")
        config = tmp_path / "store.json"
        config.write_text(json.dumps({"identities":[{"name":"fixture","credentials":[{"accessKey":"unused",
            "secretKey":"unused"}],"actions":["Admin","Read","Write","List","Tagging"]}]}))
        docker("run", "-d", "--pull=never", "--network", network, "--name", network, "--network-alias", "s3",
               "-v", f"{config}:/etc/s3.json:ro", os.environ["RECOVERY_SEAWEED_IMAGE"], "server", "-s3",
               "-s3.config=/etc/s3.json", "-ip=s3", "-ip.bind=0.0.0.0", "-dir=/data",
               "-volume.max=200", "-master.volumeSizeLimitMB=64")
        first.prepare()
        first.api(python, token=first.secret("LUMEN_SETUP_TOKEN"))
        digest = vault(tmp_path / "sample.kdbx", first)
        proof = first.api(python, digest=digest)
        first.compose("stop", "worker")
        docker("network", "connect", network, first.compose("ps", "-q", "api"))
        run("--network", network, *python, "-c", """import boto3
boto3.client('s3',endpoint_url='http://s3:8333',aws_access_key_id='unused',
             aws_secret_access_key='unused',region_name='us-east-1').create_bucket(Bucket='recovery')""")
        docker("run", "-d", "--pull=never", "--network", network, "--name", store+"-full", "--network-alias", "full",
               "--tmpfs", "/store:size=4096,mode=0777", *server)
        docker("exec", store+"-full", "dd", "if=/dev/zero", "of=/store/occupied", "bs=4096", "count=1")
        with first.online(network):
            first.api(python, device=dict(device, address="full"), full=True)
            sheet = json.loads(first.api(python, device=device, name="Device"))
            cloud = json.loads(first.api(python, device=s3, name="Bucket"))
        sheet["target"]["secret"] = password
        # Only move the synthetic clock. Make both schedules due, without pausing either on downgrade.
        def state(filename, **change):
            return json.loads(run("--network=none", "--user", "0:0", "-v", f"{first.path}/updater/server-backup:/state",
                *python, "-c", """import json,sys
path='/state/'+sys.argv[1]
row=json.load(open(path))
delta=json.load(sys.stdin)
if delta:
    row.update(delta)
    row['policy']['enabled']=True
    json.dump(row,open(path,'w'))
print(json.dumps(row))""", filename, data=json.dumps(change)))

        disk = sheet["repository"] + "." + kind
        other = cloud["repository"] + ".json"
        now = int(time.time())
        before = state(disk, next=now-86400)
        state(other, next=now)
        with monkeypatch.context() as previous:
            previous.setenv("RECOVERY_UPDATER", os.environ["RECOVERY_OLD_UPDATER"])
            assert first.service(network, action="due")["attempts"] == 1
        assert state(disk) == before and state(other)["last"] and not state(other)["failed"]
        assert first.service(network, action="due")["attempts"] == 1
        assert state(disk)["last"] and not state(disk)["failed"]
        (original,) = first.service(network, action="list", sheet=sheet)
        # A device that is off fails the night. It comes again.
        docker("kill", store)
        state(disk, next=now)
        first.service(network, action="due")
        failed = state(disk)
        assert failed["failed"] and failed["retry"] > now and password not in json.dumps(failed)
        docker("start", store)
        # One that is gone for a moment while data reaches it: restic repeats, and the same night is saved. Large enough
        # that the store goes away in the middle of one upload and not between two calls of restic.
        first.compose("exec", "-T", "api", "dd", "if=/dev/urandom", "of=/data/fixture", "bs=1M", "count=256")
        state(disk, next=now, retry=0)
        def volume():
            return int(docker("exec", store, "du", "-sk", "/store").stdout.split()[0])
        start = volume()
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(first.service, network, action="due")
            while not job.done() and volume() < start + 32 * 1024:
                time.sleep(0.1)
            assert not job.done()
            assert password not in docker("top", first.name+"-service", "-eo", "pid,args").stdout
            docker("kill", store)
            time.sleep(3)
            docker("start", store)
            assert job.result(timeout=600)["attempts"] == 1
        assert not state(disk)["failed"]
        stands = first.service(network, action="list", sheet=sheet)
        assert len(stands) == 2 and original in stands
        assert password not in docker("logs", store).stderr
        first.remove()
        second.prepare_with_files()
        chosen = next(item for item in stands if item != original)
        with second.online(network):
            second.api(python, token=second.secret("LUMEN_SETUP_TOKEN"), restore=sheet, id=chosen["id"])
            marker = second.path / "updater-api/setup-restore"
            for _ in range(600):
                if marker.read_text() != "running":
                    break
                time.sleep(1)
            assert marker.read_text() == ""
        second.api(python, digest=digest, proof=proof)
        assert second.compose("exec", "-T", "api", "stat", "-c", "%s", "/data/fixture") == str(256 * 1024**2)
    finally:
        first.remove()
        second.remove()
        docker("rm", "-f", network, store, store+"-full", check=False)
        docker("network", "rm", network)

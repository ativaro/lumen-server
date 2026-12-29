"""Opt-in checks with disposable packages and synthetic accounts only."""

import os
import time
from uuid import uuid4

import json
import sysconfig
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from docker_server_recovery import Installation, docker, package, run


def test_folder_hold_survives_one_reader_and_dies_with_the_last(tmp_path):
    path = tmp_path / "app"
    path.mkdir()
    readers = ["hold-" + uuid4().hex[:12] for _ in range(2)]
    image = os.environ["RECOVERY_QA_IMAGE"]
    args = ["run", "--rm", "--network=none", "--user", "0:0", "--pull=never", "--entrypoint", "python3"]

    def available():
        return docker(
            *args,
            "-v",
            f"{path}:/data",
            image,
            "-c",
            """
import os, fcntl, sys
try: fcntl.flock(os.open('/data', os.O_RDONLY), fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError: sys.exit(42)
""",
            check=False,
        ).returncode

    assert available() == 0
    try:
        for name in readers:
            docker(
                *args,
                "-d",
                "--name",
                name,
                "-v",
                f"{tmp_path}:/package:ro",
                image,
                "-c",
                """
import os, fcntl, time
fd=os.open('/package/app',os.O_RDONLY)
fcntl.flock(fd,fcntl.LOCK_SH)
print('ready',flush=True)
time.sleep(90)
""",
            )
            for _ in range(100):
                if docker("logs", name).stdout.strip() == "ready":
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("Reader did not lock")
        for name in readers:
            assert available() == 42
            docker("kill", name)
        assert available() == 0
    finally:
        for name in readers:
            docker("kill", name, check=False)


class Updated(Installation):
    def up(self):
        # Keep the package images and add just the two newly built programs.
        with (self.path / "compose.override.yaml").open("a") as override:
            for service in ("api", "worker"):
                override.write(
                    f"  {service}:\n    volumes:\n      - {os.environ['RECOVERY_BACKEND']}:/usr/local/bin/lumen-backend:ro\n"
                )
        super().up()


@contextmanager
def running(tmp_path, install=Installation):
    python = [
        "-v",
        sysconfig.get_path("purelib") + ":/libraries:ro",
        "-e",
        "PYTHONPATH=/libraries",
        "--entrypoint",
        "python3",
        os.environ["RECOVERY_QA_IMAGE"],
    ]
    network = "night-" + uuid4().hex[:12]
    bundle = package(os.environ["RECOVERY_PACKAGE_TAG"], os.environ["RECOVERY_DB_IMAGE"])
    first = install(tmp_path / "first", network + "-first", bundle)
    docker("network", "create", "--internal", network)
    try:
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
            *python,
            "-m",
            "moto.server",
            "-H",
            "0.0.0.0",
            "-p",
            "8333",
        )
        run(
            "--network",
            network,
            *python,
            "-c",
            """import boto3
boto3.client('s3',endpoint_url='http://s3:8333',aws_access_key_id='unused',
             aws_secret_access_key='unused',region_name='us-east-1').create_bucket(Bucket='recovery')""",
        )
        first.prepare()
        first.api(python, token=first.secret("LUMEN_SETUP_TOKEN"))
        yield first, network, python
    finally:
        first.remove()
        docker("rm", "-f", network, check=False)
        docker("network", "rm", network)


def initialize(first, network):
    return first.service(
        network,
        action="init",
        target=dict(
            endpoint="http://s3:8333",
            bucket="recovery",
            prefix="live",
            region="us-east-1",
            access="unused",
            secret="unused",
        ),
    )


WORK = """
import asyncio, httpx, json, time
from collections import Counter
results=[]
async def work(i, client):
    headers={'Origin':'http://127.0.0.1:18443','Host':'127.0.0.1:18443',
             'Cookie':'lumen_session=synthetic-'+str(i),'X-Lumen-CSRF':'synthetic'}
    for n in range(12):
        for verb,path,args in [('GET','/api/me',{}),('POST','/api/documents',{'json':{'title':'Live','body':str(n)}})]:
            start=time.perf_counter()
            try:
                resp=await client.request(verb,path,headers=headers,**args)
                code=resp.status_code
                if path=='/api/me' and code==200:
                    assert resp.json()['user']['email']==f'test{i}@k1.invalid'
            except httpx.HTTPError:
                code=0
            results.append((code,1000*(time.perf_counter()-start)))
        await asyncio.sleep(.35)
async def main():
    async with httpx.AsyncClient(base_url='http://127.0.0.1:8090',timeout=15) as client:
        start=time.time()
        await asyncio.gather(*(work(i,client) for i in range(70)))
        times=sorted(x[1] for x in results)
        print(json.dumps(dict(start=start,end=time.time(),requests=len(times),
             status=Counter(x[0] for x in results), p50=round(times[len(times)//2],1),
             p95=round(times[int(len(times)*.95)],1),p99=round(times[int(len(times)*.99)],1))))
asyncio.run(main())
"""


def test_live_backup(tmp_path):
    with running(tmp_path, Updated) as (first, network, python):
        sheet = initialize(first, network)
        first.sql("""
UPDATE storage_targets SET encryption_enabled=true WHERE kind='local';
INSERT INTO server_addresses(address,main) VALUES ('https://old.invalid',true);
INSERT INTO users(id,email,name,password_hash)
SELECT gen_random_uuid(),'test'||i||'@k1.invalid','Test '||i,(SELECT password_hash FROM users WHERE admin) FROM generate_series(0,69) i;
INSERT INTO sessions(token_hash,user_id,csrf,expires)
SELECT encode(sha256(convert_to('synthetic-'||i,'UTF8')),'hex'),id,'synthetic',now()+interval '1 hour'
FROM generate_series(0,69) i JOIN users ON email='test'||i||'@k1.invalid';
""")
        api = ["--network", "container:" + first.compose("ps", "-q", "api"), *python, "-c"]
        run(
            *api,
            """import httpx
c=httpx.Client(base_url='http://127.0.0.1:8090',headers={'Origin':'http://127.0.0.1:18443',
    'Host':'127.0.0.1:18443','Cookie':'lumen_session=synthetic-0','X-Lumen-CSRF':'synthetic'})
for name in ('kept.bin','missing.bin'):
    c.post('/api/files',files={'file':(name,bytes(range(256))*999,'application/octet-stream')}).raise_for_status()
""",
        )
        file_id = first.sql(
            "SELECT f.id FROM files f JOIN storage_objects o ON o.key=f.id::text WHERE name='kept.bin' AND o.header IS NOT NULL;"
        )
        assert file_id
        # Inert binary stand-in. Keep it waiting, without ever decoding media.
        recording = str(uuid4())
        first.compose(
            "exec",
            "-T",
            "api",
            "/bin/sh",
            "-c",
            """
dir=/data/meeting-recordings/$1
mkdir -p "$dir" && printf '{"over":true}' > "$dir/meta.json" && printf synthetic > "$dir/$1"
""",
            "make",
            recording,
        )
        first.sql("UPDATE files SET storage_key='missing-local-object' WHERE name='missing.bin';")

        def measure(label):
            stats = json.loads(run(*api, WORK))
            print(label, stats, flush=True)
            assert stats["requests"] == 1680 and all(200 <= int(c) < 300 for c in stats["status"])
            return stats

        measure("baseline")
        initial = os.statvfs(first.path)
        with ThreadPoolExecutor(max_workers=1) as pool:
            start = time.time()

            def saving():
                return first.service(network, action="save", sheet=sheet), time.time()

            job = pool.submit(saving)
            time.sleep(1)
            busy = measure("backup")
            saved, end = job.result()
            assert start < busy["start"] < busy["end"] < end
        final = os.statvfs(first.path)
        print(
            "backup_seconds",
            round(time.time() - start, 1),
            "free_bytes_before_after",
            initial.f_bavail * initial.f_frsize,
            final.f_bavail * final.f_frsize,
            flush=True,
        )
        (only,) = first.service(network, action="list", sheet=sheet)
        assert only["id"] == saved["id"]
        assert only["missing"] == 1
        (gap,) = saved["missing"]
        assert "missing.bin" in gap
        assert not (first.path / "updater-api/maintenance").exists()
        # Losing a required service key is not a gap. The old commit must
        # remain the only selectable one even when the new attempt fails.
        run(
            "--network=none",
            "--user",
            "0:0",
            "-v",
            f"{first.path}:/package",
            "--entrypoint",
            "/bin/mv",
            first.images["api"],
            "/package/keys/key",
            "/package/held-key",
        )
        first.service(network, action="save", sheet=sheet, rejected=True)
        assert first.service(network, action="list", sheet=sheet) == [only]
        bundle = (first.images, first.config, first.release)
        first.remove()
        second = Updated(tmp_path / "different", network + "-new", bundle)
        try:
            second.prepare(origin="http://127.0.0.1:18444")
            restored = second.service(network, action="restore", sheet=sheet, id=only["id"])
            assert restored["restored"]
            assert second.sql("SELECT count(*) FROM sessions WHERE device_id IS NULL") == "0"
            assert (
                second.sql(
                    "SELECT count(*) FROM notifications n JOIN users u ON n.user_id=u.id WHERE u.admin AND n.source_key='server-restored:devices' AND n.attention AND NOT n.push_pending"
                )
                == "1"
            )
            # The stored main address came back with the snapshot, so the person is asked about it too.
            assert second.sql("SELECT count(*) FROM notifications WHERE source_key='server-restored:address'") == "1"
            folder = "/data/meeting-recordings/" + recording
            assert second.compose("exec", "-T", "api", "cat", folder + "/" + recording) == "synthetic"
            assert json.loads(second.compose("exec", "-T", "api", "cat", folder + "/meta.json"))["recovered"]
            run(
                "--network",
                "container:" + second.compose("ps", "-q", "api"),
                *python,
                "-c",
                """import httpx,sys
c=httpx.Client(base_url='http://127.0.0.1:8090',headers={'Origin':'http://127.0.0.1:18444',
    'Host':'127.0.0.1:18444','Cookie':'lumen_session=synthetic-0'})
assert c.get('/api/me').status_code==401
del c.headers['Cookie']
c.post('/api/auth/login',json=dict(email='test0@k1.invalid',password='Synthetic phrase for test installation only')).raise_for_status()
response=c.get('/api/files/'+sys.stdin.read()+'/content').raise_for_status()
assert response.content == bytes(range(256))*999
""",
                data=file_id,
            )
        finally:
            second.remove()


# One request of the page, signed in as the owner; without a body it reads the status.
PAGE = """
import httpx, json, sys
url='http://127.0.0.1:18443'
c=httpx.Client(base_url='http://127.0.0.1:8090',headers={'Origin':url,'Host':'127.0.0.1:18443'},timeout=125)
auth=c.post('/api/auth/login',json=dict(email='owner@k1.invalid',password='Synthetic phrase for test installation only'))
c.headers['X-Lumen-CSRF']=auth.raise_for_status().json()['csrf']
body=json.load(sys.stdin)
r=c.post('/api/server-backup',json=body) if body else c.get('/api/server-backup')
print(json.dumps(r.raise_for_status().json()))
"""


def test_night_and_probe_with_a_broken_second_target(tmp_path):
    with running(tmp_path, Updated) as (first, network, python):
        # The access trial of the page runs inside the API container.
        api = first.compose("ps", "-q", "api")
        docker("network", "connect", network, api)

        def page(**body):
            return json.loads(
                run("--network", "container:" + api, "--log-driver=none", *python, "-c", PAGE, data=json.dumps(body))
            )

        def enable(sheet):
            # A night cannot be waited for. A paused target was set due when it was connected.
            run(
                "--network=none",
                "--user",
                "0:0",
                "-v",
                f"{first.path}:/package",
                "--entrypoint",
                "/bin/sh",
                first.images["api"],
                "-c",
                'sed -i \'s/"enabled":false/"enabled":true/\' "/package/updater/server-backup/$1.json"',
                "enable",
                sheet["repository"],
            )

        paused = dict(enabled=False, hour=3, zone="Europe/Zurich", retain_days=30, warn_hours=36)
        sheets = {}
        with first.online(network):
            for name in ("first", "second"):
                target = dict(endpoint="http://s3:8333", bucket="recovery", prefix=name, region="us-east-1", access="unused", secret="unused")
                targets = page(action="add", name=name, target=target, policy=paused)["targets"]
            for item in targets:
                sheets[item["name"]] = page(action="sheet", id=item["id"])
        good, bad = sheets["first"], sheets["second"]
        for sheet in (good, bad):
            enable(sheet)
        run(
            "--network",
            network,
            *python,
            "-c",
            """import boto3,sys
boto3.client('s3',endpoint_url='http://s3:8333',aws_access_key_id='unused',
             aws_secret_access_key='unused',region_name='us-east-1').put_object(
             Bucket='recovery',Key=sys.stdin.read()+'/config',Body=b'broken')""",
            data=bad["target"]["prefix"],
        )

        def status(sheet):
            return json.loads(
                (first.path / "updater-api" / ("backup-" + sheet["repository"] + ".json")).read_text()
            )

        # A killed service left a probe and a neighbouring unrelated database.
        previous = "lumen_probe_" + uuid4().hex
        first.sql(f"CREATE DATABASE {previous}; CREATE DATABASE lumen_probe_unrelated;")
        run(
            "--network=none",
            "--user",
            "0:0",
            "-v",
            f"{first.path}:/package",
            "--entrypoint",
            "/bin/sh",
            first.images["api"],
            "-c",
            'printf "%s" "$1" > "/package/updater/server-backup/$2.probe"',
            "mark",
            previous,
            good["repository"],
        )
        assert first.service(network, action="due") == {"attempts": 2}
        assert status(good)["phase"] == "idle", status(good)
        assert status(bad)["failed"]
        assert not status(good)["probe_failed"], status(good)
        assert (
            first.sql("SELECT datname FROM pg_database WHERE datname LIKE 'lumen_probe_%';")
            == "lumen_probe_unrelated"
        )
        assert first.service(network, action="due") == {"attempts": 0}
        # Re-open the same night as if publication survived but its cursor did not: connected again from the sheet.
        with first.online(network):
            (old,) = [item for item in page()["targets"] if item["id"] == good["repository"]]
            page(action="remove", id=good["repository"], revision=old["revision"])
            review = page(action="inspect", sheet=good)
            assert (review["count"], review["damaged"]) == (1, 0), review
            page(action="reconnect", sheet=good, name="first", policy=paused, review=review)
        enable(good)
        assert first.service(network, action="due") == {"attempts": 1}
        (only,) = first.service(network, action="list", sheet=good)
        assert only["missing"] == 0


class Meeting(Updated):
    def up(self):
        # No port of the meeting service is published on the test machine.
        with (self.path / "compose.override.yaml").open("a") as override:
            override.write("  lumen-meet:\n    ports: !reset []\n")
        super().up()

    def meeting_service(self):
        return docker(
            "ps",
            "-q",
            "--filter",
            f"label=com.docker.compose.project={self.name}",
            "--filter",
            "label=com.docker.compose.service=lumen-meet",
            "--filter",
            "status=running",
        ).stdout.strip()

    def wait_for_meetings(self):
        for _ in range(180):
            if self.meeting_service() and (self.path / "updater-api/meetings.json").exists():
                return
            time.sleep(1)
        raise AssertionError("The meeting service did not start")


# What LiveKit says to an entry that this server's API signed just now.
JOIN = """
import httpx, sys, time
url='http://127.0.0.1:18443'
c=httpx.Client(base_url='http://127.0.0.1:8090',headers={'Origin':url,'Host':'127.0.0.1:18443'})
auth=c.post('/api/auth/login',json=dict(email='owner@k1.invalid',password='Synthetic phrase for test installation only'))
c.headers['X-Lumen-CSRF']=auth.raise_for_status().json()['csrf']
chat=c.post('/api/chats',json=dict(name='Team',icon='house',people=[sys.stdin.read()])).raise_for_status().json()['id']
meeting=c.post(f'/api/chats/{chat}/meetings',json=dict(title='Proof')).raise_for_status().json()['id']
token=c.post(f'/api/meetings/{meeting}/join').raise_for_status().json()['token']
for _ in range(120):
    try:
        print(httpx.get('http://lumen-meet:7880/rtc/validate',params=dict(access_token=token),timeout=5).status_code)
        break
    except httpx.HTTPError:
        time.sleep(1)
"""


def test_meetings_work_after_a_restore(tmp_path):
    with running(tmp_path, Updated) as (first, network, python):
        sheet = initialize(first, network)
        other = first.sql("""INSERT INTO users(id,email,name,password_hash)
            SELECT gen_random_uuid(),'other@k1.invalid','Other',password_hash FROM users RETURNING id;""").split()[0]
        saved = first.service(network, action="save", sheet=sheet)
        bundle = (first.images, first.config, first.release)
        first.remove()
        second = Meeting(tmp_path / "meet", network + "-meet", bundle)
        try:
            second.prepare()
            # The bundled service runs with this installation's own key before anything comes back.
            with second.online(network):
                second.wait_for_meetings()
            fresh = second.meeting_service()
            assert second.service(network, action="restore", sheet=sheet, id=saved["id"])["restored"]
            with second.online(network):
                second.wait_for_meetings()
                answer = run(
                    "--network",
                    "container:" + second.compose("ps", "-q", "api"),
                    "--log-driver=none",
                    *python,
                    "-c",
                    JOIN,
                    data=other,
                )
                assert answer == "200", answer
                assert second.meeting_service() != fresh
        finally:
            second.remove()


def test_delivery_across_two_restarts(tmp_path):
    from recovery_delivery import Delivery, browser, deliveries, engine, received, seed, trigger, wait

    (tmp_path / "receiver").mkdir()
    with running(tmp_path, Delivery) as (first, network, python), engine(first, python) as recipient:
        sheet = initialize(first, network)
        seed(first)
        saved = first.service(network, action="save", sheet=sheet)
        with browser(first, python) as before:
            first.compose("start", "worker")
            trigger(first)
            expected = ["Calendar -5", "Held", "Mail -5", "Mail -5"]
            wait(lambda: deliveries(first, before) == expected and received(recipient) == ["Delivery"])
            assert deliveries(first, before) == expected
        first.remove()
        second = Delivery(
            tmp_path / "new", network + "-restored", (first.images, first.config, first.release)
        )
        try:
            second.prepare()
            assert second.service(network, action="restore", sheet=sheet, id=saved["id"])["restored"]
            total = []
            for restart in range(3):
                if restart:
                    second.compose("stop", "--timeout", "10")
                    if restart == 1:
                        second.advance()
                    second.up()
                    assert 1790 < float(second.sql("SELECT extract(epoch FROM now())")) - time.time() < 1810
                # A fresh sign-in is required after recovery. Never rely on the lost
                # browser to prove silence. A new control push drains every pass.
                with browser(second, python) as after:
                    trigger(second)
                    check = second.sql("""INSERT INTO notifications(user_id,title,data_owner,push_pending,push_after,push_mode)
                      SELECT id,'Control',ROW(id,NULL)::lumen_data_owner,true,now(),'immediate' FROM users RETURNING id""")
                    wait(lambda: check in received(after))
                    if restart == 1:
                        wait(lambda: len(deliveries(second, after)) >= 3)
                    total.extend(deliveries(second, after))
                    assert total == (["Calendar 15", "Mail 15", "Mail 15"] if restart else [])
                    assert received(recipient) == ["Delivery"]
                    assert second.sql("SELECT count(*) FROM tasks WHERE routine_id IS NOT NULL") == "0"
                    second.sql("DELETE FROM web_push_subscriptions")
        finally:
            second.remove()

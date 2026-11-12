"""Opt-in real HTTP baseline; run with the existing isolated run-local.py operator."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time
from uuid import uuid4

import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

IMAGE = "git.example.com/lumen/server-api@sha256:8869c71cad9ae94b27b77d2b2d7fce690fa1e5051a7518afb8e1ad10a625df39"
ROOT = Path(__file__).resolve().parents[1]


def percentiles(values):
    values = sorted(values)
    return {
        key: values[math.ceil(len(values) * p) - 1] for key, p in [("p50", 0.5), ("p95", 0.95), ("p99", 0.99)]
    } | {"n": len(values), "min": values[0], "max": values[-1]}


def test_percentile_contract():
    assert percentiles(range(1, 1001)) == {
        "n": 1000,
        "min": 1,
        "max": 1000,
        "p50": 500,
        "p95": 950,
        "p99": 990,
    }


@pytest.mark.skipif(
    not os.getenv("LUMEN_BACKEND_BASELINE_OUTPUT"), reason="Explicit isolated performance qualification only"
)
@pytest.mark.parametrize("phase", ("api", "warm", "background", "memory", "fault", "write", "reader", "gallery"))
def test_real_http_backend_baseline(phase):
    from server.db import connection, migrate, close_pool
    from accounts import create_user
    from server.data_ownership import DataOwner
    from server.files import immutable_file
    from test_photos import png

    output = Path(os.environ["LUMEN_BACKEND_BASELINE_OUTPUT"]).resolve()
    assert not output.exists()
    rust_image = os.environ.get("LUMEN_BACKEND_RUST_IMAGE")
    if rust_image:
        import re

        assert re.fullmatch(r"git\.example.com/lumen/server-rust@sha256:[a-f0-9]{64}", rust_image)
    assert phase not in ("fault", "write", "reader", "gallery") or rust_image, "This probe qualifies the Rust image"
    dsn = os.environ["LUMEN_DATABASE_URL"]
    db_settings = conninfo_to_dict(dsn)
    assert db_settings["host"] == "127.0.0.1" and db_settings["port"] == "18672"
    assert db_settings["dbname"].startswith("lumen_acceptance_test_")
    data = Path(os.environ["LUMEN_DATA"]).resolve()
    data.mkdir(parents=True, exist_ok=True)
    name = "lumen-r02-" + uuid4().hex[:12]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    report = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "image": IMAGE,
        "rust_image": rust_image,
        "source": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "source_sha256": {
            str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (ROOT / "server").rglob("*.py")
        },
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "phase": phase,
        "database": db_settings["dbname"],
        "profiles": [],
        "cold_starts": [],
        "cleanup": {},
        "limits": [
            "Isolated loopback profile, never compare its absolute latency with HTTPS Staging.",
            "API 2 CPU/2 GiB, worker 2 CPU/6 GiB, PostgreSQL limits recorded by operator.",
            "2 identities for memory/fault/write/reader, otherwise 50 identities; 112 metadata rows each, only seed text and PNG bytes exist.",
            "Cold API process/pool; DB and OS page cache stay warm. No machine reboot.",
            "RSS sampled every 100 ms; process high-water includes startup, cgroup CPU covers all API work.",
            "Read-only source overlay on installed runtime image; not a publishable release image.",
            "Rust uses its pinned image without code overlay; only app and pool-acquisition timing are available, total SQL time is unmeasured.",
        ],
    }

    def save():
        output.write_text(json.dumps(report, indent=2) + "\n")

    envfile = data / "api.env"
    clients, containers = [], set()

    def runtime_env(role, rust=False):
        values = {key: os.environ[key] for key in ("LUMEN_SECRET_KEY", "LUMEN_SETUP_TOKEN")}
        values.update(
            LUMEN_DATABASE_URL=make_conninfo(dsn, application_name="r02-" + role),
            LUMEN_DATA=str(data),
            LUMEN_ORIGIN=origin,
            LUMEN_COOKIE_SECURE="false",
            LUMEN_MEMORY_HOME="/opt/lumen-memory",
            LUMEN_PHOTO_PREVIEWS="true",
            LUMEN_NATIVE_MEMORY_TOOLS="false",
        )
        if rust:
            from test_rust_access import rust_test_database_url

            values["LUMEN_DATABASE_URL"] = rust_test_database_url() + "?application_name=r02-api"
            values["LUMEN_RUST_LISTEN"] = f"127.0.0.1:{port}"
            if phase == "write":
                values["TMPDIR"] = str(data)
                values["LUMEN_DRIVE_STAGE_RESERVE_BYTES"] = "0"
                values["LUMEN_DRIVE_STAGE_RESERVE_PERCENT"] = "0"
            if phase == "reader":
                values["LUMEN_COMPOSE_SCRATCH"] = "/reader-scratch"
        assert all("\n" not in str(v) for v in values.values())
        envfile.write_text("\n".join(k + "=" + str(v) for k, v in values.items()) + "\n")
        envfile.chmod(0o600)

    def start(role, rust=False, source_overlay=True):
        assert not rust or (role == "api" and rust_image)
        runtime_env(role, rust)
        target = name + "-" + role
        command = [
            "docker",
            "run",
            "-d",
            "--name",
            target,
            "--label",
            "org.lumen.gc.disposable=true",
            "--network",
            "host",
            "--read-only",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--cpus",
            "2",
            "--memory",
            ("512m" if rust and phase in ("write", "reader", "gallery") else "2g") if role == "api" else "6g",
            "--memory-swap",
            ("512m" if rust and phase in ("write", "reader", "gallery") else "2g") if role == "api" else "6g",
            "--pids-limit",
            "256",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--tmpfs",
            "/tmp:rw,size=128m",
            "--env-file",
            str(envfile),
            "-v",
            str(data) + ":" + str(data),
        ]
        if source_overlay and not rust:
            command += ["-v", str(ROOT / "server") + ":/app/server:ro"]
        if rust and phase == "reader":
            command += ["--tmpfs", "/reader-scratch:rw,size=768m,mode=1777"]
        command += [rust_image, "api"] if rust else (
            ["--entrypoint", "python", IMAGE, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1",
             "--port", str(port), "--no-access-log"]
            if role == "api"
            # worker: the native worker owns the queues and starts its Python body bridge.
            else ["--entrypoint", "/usr/local/bin/lumen-backend", IMAGE, "worker"]
        )
        containers.add(target)
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL, timeout=30)
        return target

    def stop(target):
        if target not in containers:
            return
        subprocess.run(
            ["docker", "stop", "--time", "20", target], check=True, stdout=subprocess.DEVNULL, timeout=25
        )
        logs = subprocess.check_output(["docker", "logs", target], stderr=subprocess.STDOUT)
        with output.with_suffix(".runtime.log").open("ab") as f:
            f.write(logs)
        state = json.loads(subprocess.check_output(["docker", "inspect", target], text=True))[0]["State"]
        subprocess.run(["docker", "rm", target], check=True, stdout=subprocess.DEVNULL)
        containers.remove(target)
        report.setdefault("runtime_exits", []).append(
            {
                "role": target.rsplit("-", 1)[-1],
                "exit_code": state["ExitCode"],
                "oom_killed": state["OOMKilled"],
            }
        )
        assert not state["OOMKilled"], "Runtime exceeded its memory budget"

    def ready(client, path="/api/status"):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                r = client.get(path)
                r.raise_for_status()
                return r
            except httpx.ConnectError:
                time.sleep(0.05)
        raise AssertionError("API startup exceeded 30 seconds")

    def timing(r):
        fields = dict(part.strip().split(";dur=") for part in r.headers["server-timing"].split(","))
        required = {"app", "db_pool"} if rust_image else {"app", "db", "db_pool", "db_connect"}
        assert required <= fields.keys()
        return {key + "_ms": float(value) for key, value in fields.items()}

    def read(client, owned):
        before = time.perf_counter()
        r = client.get("/api/drive/browse", params={"scope": "recent"})
        elapsed = (time.perf_counter() - before) * 1000
        assert r.status_code == 200, r.status_code
        body = r.json()
        assert len(body["items"]) == 100 and body["next_offset"] == 100
        assert {x["id"] for x in body["items"]} <= owned
        assert all(x["can_write"] for x in body["items"])
        assert not {"data_owner", "sha256", "storage_target"} & body["items"][0].keys()
        return {"ms": elapsed, "status": r.status_code, "request_id": r.headers["x-request-id"], **timing(r)}

    @contextmanager
    def resources(target):
        pid = json.loads(subprocess.check_output(["docker", "inspect", target], text=True))[0]["State"]["Pid"]
        group = Path("/sys/fs/cgroup") / next(
            x.split("::")[1].lstrip("/")
            for x in Path(f"/proc/{pid}/cgroup").read_text().splitlines()
            if x.startswith("0::")
        )

        def sample():
            proc = dict(
                line.split(":", 1)
                for line in Path(f"/proc/{pid}/status").read_text().splitlines()
                if ":" in line
            )
            cpu = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
            return {
                "at": time.monotonic(),
                "rss_bytes": int(proc["VmRSS"].split()[0]) * 1024,
                "lifetime_peak_rss_bytes": int(proc["VmHWM"].split()[0]) * 1024,
                "cpu_usec": int(cpu["usage_usec"]),
                "throttled_usec": int(cpu.get("throttled_usec", 0)),
                "cgroup_memory_bytes": int((group / "memory.current").read_text()),
                "cgroup_peak_memory_bytes": int((group / "memory.peak").read_text()),
            }

        captured = {"before": sample(), "samples": []}
        done = threading.Event()
        failures = []

        def observe():
            try:
                with psycopg.connect(
                    make_conninfo(dsn, application_name="r02-observer"), autocommit=True
                ) as db:
                    while not done.wait(0.1):
                        row = sample()
                        counts = db.execute(
                            "SELECT application_name,count(*) FROM pg_stat_activity WHERE datname=%s AND application_name IN ('r02-api','r02-worker') GROUP BY application_name",
                            (db_settings["dbname"],),
                        ).fetchall()
                        row["connections"] = dict(counts)
                        captured["samples"].append(row)
            except Exception as error:
                failures.append(type(error).__name__)

        observer = threading.Thread(target=observe)
        observer.start()
        try:
            yield captured
        finally:
            done.set()
            observer.join(timeout=10)
            assert not observer.is_alive() and not failures, failures
            captured["after"] = sample()

    try:
        migrate()
        with connection() as db:
            db.execute(
                "INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING"
            )
        users, owners, seeds = [], [], []
        password = secrets.token_urlsafe(24)
        for index in range(2 if phase in ("memory", "fault", "write", "reader", "gallery") else 50):
            user = create_user(f"r02-{index}@test.invalid", f"Synthetic {index}", password)
            owner = DataOwner(user["id"])
            seed = immutable_file(uuid4(), owner, user, "Seed.txt", b"Synthetic fixture", mime="text/plain")
            immutable_file(uuid4(), owner, user, "Preview.png", png(480, 320), mime="image/png")
            with connection() as db:
                db.execute(
                    """INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,storage_target)
                    SELECT gen_random_uuid(),gen_random_uuid(),data_owner,author_id,'Synthetic '||n||'.txt',
                    mime,size,sha256,storage_target FROM files CROSS JOIN generate_series(1,110) AS n WHERE id=%s""",
                    (seed["id"],),
                )
                owned = {
                    str(row["id"])
                    for row in db.execute("SELECT id FROM files WHERE data_owner=%s", (owner,)).fetchall()
                }
            assert len(owned) == 112
            seeds.append(str(seed["id"]))
            users.append(user)
            owners.append(owned)
        with connection() as db:
            db.execute("ANALYZE files")
        api = start("api")
        with httpx.Client(base_url=origin, timeout=35, trust_env=False) as probe:
            ready(probe)
        for user in users:
            client = httpx.Client(base_url=origin, headers={"Origin": origin}, timeout=35, trust_env=False)
            clients.append(client)
            r = client.post("/api/auth/login", json={"email": user["email"], "password": password})
            assert r.status_code == 200
            client.headers["X-Lumen-CSRF"] = r.json()["csrf"]
            assert client.get("/api/me").json()["user"]["id"] == str(user["id"])
        if phase == "reader":
            device = clients[0].post("/api/devices", json={"name": "Image decoder test", "capabilities": ["drive"]})
            device.raise_for_status()
            reader_headers = {"Authorization": "Bearer " + device.json()["token"]}
        own_content = clients[1].get("/api/files/" + seeds[1] + "/content")
        assert own_content.status_code == 200 and own_content.content == b"Synthetic fixture"
        assert clients[0].get("/api/files/" + seeds[1] + "/content").status_code == 404
        report["accounts"] = [str(u["id"]) for u in users]
        report["cross_account_content_status"] = 404
        save()
        # Restart removes Argon2 login peaks; Rust consumes the same Python-issued sessions.
        stop(api)
        api = start("api", rust=bool(rust_image))
        ready(clients[0], "/readyz" if rust_image else "/api/status")
        assert clients[0].get("/api/files/" + seeds[1] + "/content").status_code == 404
        assert clients[1].get("/api/files/" + seeds[1] + "/content").content == b"Synthetic fixture"
        for client, owned in zip(clients, owners):
            read(client, owned)

        def profile(concurrency, worker=None):
            barrier = threading.Barrier(concurrency)
            if worker:
                deadline = time.monotonic() + 60
                while True:
                    with connection() as db:
                        running = db.execute("SELECT count(*) FROM tasks WHERE kind='photo_process' AND state='running'").fetchone()['count']
                    if running:
                        break
                    assert time.monotonic() < deadline, 'Photo processing must run during the burst'
                    time.sleep(.05)

            def lane(index):
                barrier.wait(timeout=10)
                return [read(clients[index], owners[index]) for _ in range(1000 // concurrency)]

            with ExitStack() as stack:
                measured = stack.enter_context(resources(api))
                worker_measured = stack.enter_context(resources(worker)) if worker else None
                started = time.perf_counter()
                with ThreadPoolExecutor(max_workers=concurrency) as pool:
                    samples = [sample for rows in pool.map(lane, range(concurrency)) for sample in rows]
                seconds = time.perf_counter() - started
            assert len(samples) == 1000 and len({s["request_id"] for s in samples}) == 1000
            result = {
                "active_users": concurrency,
                "background": bool(worker),
                "seconds": seconds,
                "samples": samples,
                "latency": {
                    key: percentiles([s[key] for s in samples])
                    for key in ("ms", "app_ms", "db_ms", "db_pool_ms", "db_connect_ms")
                    if key in samples[0]
                },
                "resources": measured,
            }
            if worker:
                result["worker_resources"] = worker_measured
                result['photo_jobs_running_before'] = running
                assert worker_measured['after']['cpu_usec'] - worker_measured['before']['cpu_usec'] > 10000, 'No measured background CPU overlap'
                with connection() as db:
                    jobs = db.execute(
                        "SELECT state,count(*) FROM tasks WHERE kind='photo_process' GROUP BY state"
                    ).fetchall()
                result["photo_jobs"] = jobs
                assert not any(j["state"] == "failed" for j in jobs), jobs
            report["profiles"].append(result)
            save()
            print(f"Isolated HTTP: {concurrency} users, background={bool(worker)}, 1000 requests", flush=True)

        if phase in ("api", "warm"):
            for concurrency in (1, 10, 50):
                profile(concurrency)
        if phase == "gallery":
            from test_auth import account
            from test_photo_batches import parts, two
            from test_rust_api import auth
            owner, user = account()
            first, second, jpeg = two(owner, user)
            ids = [first["id"], second["id"]]
            headers = {"Cookie": auth(owner)["Cookie"]}
            url = "/api/photos/thumbnails"
            params = [("ids", i) for i in ids]
            with resources(api) as measured:
                catalogue = clients[0].get("/api/photos", headers=headers)
                catalogue.raise_for_status()
                assert catalogue.json()["processor_ready"] and {p["id"] for p in catalogue.json()["items"]} == set(ids)
                assert all(p["ready"] for p in catalogue.json()["items"])
                response = clients[0].get(url, params=params, headers=headers)
                response.raise_for_status()
                assert parts(response.headers["content-type"], response.content) == dict.fromkeys(ids, jpeg)
                preview = clients[0].get("/api/photos/"+ids[0]+"/preview", headers=headers)
                assert preview.content == jpeg and preview.status_code == 200
                assert clients[0].get("/api/photos/"+ids[0]+"/preview", headers=headers|{"If-None-Match":preview.headers["etag"]}).status_code == 304
                assert clients[1].get(url, params=params).status_code == 404
            paths = ["/usr/local/bin/lumen-backend", "/usr/local/bin/lumen-media"]
            sums = subprocess.check_output(["docker","exec",api,"sha256sum",*paths],text=True)
            report["gallery_contract"] = {"hashes":{line.split()[1]:line.split()[0] for line in sums.splitlines()},
                                          "batch":len(ids),"variant_sha256":hashlib.sha256(jpeg).hexdigest(),"resources":measured}
            save()
        if phase == "reader":
            from test_reader_office import documents
            from test_resource_text import pdf
            from test_rust_document_read import image_bytes

            # Qualify the packaged decoders, never overlay the host Python environment.
            packaged = ("__init__.py", "resource_portion_worker.py", "document_reader.py", "office_text.py",
                        "sandbox.py", "photo_decode.py", "photo_formats.py", "photo_exec.py")
            sums = subprocess.check_output(["docker", "exec", api, "sha256sum",
                                           *["/app/server/" + f for f in packaged]], text=True)
            assert {line.split()[0] for line in sums.splitlines()} == {
                hashlib.sha256((ROOT / "server" / f).read_bytes()).hexdigest() for f in packaged}
            raw = image_bytes()
            cases = documents() | {"txt": "Grüezi 漢字".encode(), "pdf": pdf(), "png": raw}
            # Exercise the HEIF/JXL subprocess libraries and Pillow's AVIF codec in the image.
            for extension in ("heic", "jxl", "avif"):
                encoder = '''import sys, subprocess
from pathlib import Path
from PIL import Image
source=Path('/tmp/reader-fixture.png'); source.write_bytes(sys.stdin.buffer.read())
target=Path('/tmp/reader-fixture.'+sys.argv[1])
if sys.argv[1]=='heic':
 subprocess.run(['/usr/bin/convert','-limit','thread','2',str(source),'heic:'+str(target)],check=True,stderr=subprocess.DEVNULL)
elif sys.argv[1]=='jxl':
 subprocess.run(['/usr/bin/cjxl',str(source),str(target),'--num_threads=2'],check=True,stderr=subprocess.DEVNULL)
else:
 Image.open(source).save(target,format='AVIF')
sys.stdout.buffer.write(target.read_bytes()); source.unlink(); target.unlink()
'''
                cases[extension] = subprocess.run(["docker", "exec", "-i", api, "python", "-I", "-c", encoder, extension],
                                                  input=raw, capture_output=True, check=True, timeout=30).stdout
            results = []
            with resources(api) as measured:
                for extension, raw in cases.items():
                    start = time.perf_counter()
                    response = clients[0].post("/bridge/drive/documents/read", params={"format": extension},
                                               headers=reader_headers, content=raw)
                    assert response.status_code == 200, (extension, response.text)
                    result = response.json()
                    expected = "CHF 123.45" if extension in ("pdf", "png", "heic", "jxl", "avif") else "Grüezi 漢字" if extension == "txt" else "Alpine Reader"
                    assert expected in result["text"], (extension, result)
                    assert result["blocks"] and result["next_offset"] is None
                    results.append({"format": extension, "seconds": time.perf_counter() - start, "sha256": hashlib.sha256(raw).hexdigest()})
                with ThreadPoolExecutor(max_workers=2) as pool:
                    replies = list(pool.map(lambda _: clients[0].post("/bridge/drive/documents/read?format=png", headers=reader_headers, content=cases["png"]), range(2)))
                assert all(r.status_code == 200 and "123.45" in r.json()["text"] for r in replies)
                for payload, code in ((pdf(password="test-only"), "password_required"), (b"broken", "parse_failed")):
                    response = clients[0].post("/bridge/drive/documents/read?format=pdf", headers=reader_headers, content=payload)
                    assert response.status_code == 422 and response.headers["x-lumen-document-error"] == code
            assert subprocess.check_output(["docker", "exec", api, "ls", "-A", "/reader-scratch"]) == b""
            assert clients[1].post("/bridge/drive/documents/read?format=txt", content=b"denied").status_code == 401
            with connection() as db:
                db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device.json()["id"],))
            assert clients[0].post("/bridge/drive/documents/read?format=txt", headers=reader_headers, content=b"denied").status_code in (401, 403)
            report["reader_contract"] = {"formats": results, "resources": measured, "parallel_decoders": 2,
                                         "scratch_empty": True, "packaged_sources_match": True, "revocation_rejected": True}
            save()
        if phase == "write":
            assert rust_image
            client = clients[0]
            payload = b"immutable image publication\n" * 10000
            checksum = hashlib.sha256(payload).hexdigest()
            with resources(api) as measured:
                started = time.perf_counter()
                first = client.post("/api/files", files={"file": ("Image.txt", payload, "text/plain")})
                first.raise_for_status()
                created = first.json()
                assert created["sha256"] == checksum
                folder = client.post("/api/file-folders", json={"name": "Image folder"})
                folder.raise_for_status()
                changed = client.patch("/api/files/" + created["id"], json={"name": "Renamed.txt", "folder_id": folder.json()["id"], "revision": 1})
                changed.raise_for_status()
                assert client.get("/api/files/" + created["id"] + "/content").content == payload
                assert clients[1].get("/api/files/" + created["id"]).status_code == 404
                transfer_body = {"name": "Resumed.txt", "size": len(payload), "sha256": checksum, "mime": "text/plain"}
                transfer = client.post("/api/drive/uploads/" + str(uuid4()), json=transfer_body)
                transfer.raise_for_status()
                transfer = transfer.json()
                transfer_path = "/api/drive/uploads/" + transfer["id"]
                split = len(payload) // 2
                part = client.put(transfer_path, params={"offset": 0}, content=payload[:split])
                part.raise_for_status()
                assert part.json()["offset"] == split
                elapsed = time.perf_counter() - started
            subprocess.run(["docker", "kill", "--signal", "KILL", api], check=True, stdout=subprocess.DEVNULL)
            stop(api)
            api = start("api", rust=True)
            ready(client, "/readyz")
            assert client.get(transfer_path).json()["offset"] == split
            client.put(transfer_path, params={"offset": split}, content=payload[split:]).raise_for_status()
            finished = client.post(transfer_path + "/finish")
            finished.raise_for_status()
            saved = finished.json()
            assert saved["id"] == transfer["id"] and saved["sha256"] == checksum
            assert client.post(transfer_path + "/finish").json() == saved
            # Actual previous Python runtime reads the native writes and resumes the same receipt.
            stop(api)
            api = start("api", source_overlay=False)
            ready(client)
            assert client.get("/api/files/" + created["id"]).json() == changed.json()
            assert client.get("/api/files/" + created["id"] + "/content").content == payload
            assert client.get("/api/files/" + saved["id"] + "/content").content == payload
            assert client.post(transfer_path + "/finish").json() == saved
            assert clients[1].get("/api/files/" + saved["id"]).status_code == 404
            stop(api)
            api = start("api", rust=True)
            ready(client, "/readyz")
            assert client.get("/api/files/" + saved["id"] + "/content").content == payload
            report["write_contract"] = {"bytes": len(payload), "sha256": checksum, "initial_write_seconds": elapsed,
                "resources": measured, "actual_sigkill_resume": True, "exact_retry": True,
                "previous_python_runtime_readback": True, "rollback_without_source_overlay": True,
                "native_reinstalled_readback": True, "cross_account_denied": True,
                "memory_limit_bytes": 512 * 1024**2, "readonly_rootfs": True, "temporary_data_on_mounted_volume": True}
        if phase == "fault":
            from psycopg import sql

            with psycopg.connect(make_conninfo(dsn, dbname="postgres"), autocommit=True) as control:
                database = sql.Identifier(db_settings["dbname"])
                try:
                    control.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(database))
                    control.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND application_name='r02-api'", (db_settings["dbname"],))
                    failures = []
                    for path in ("/readyz", "/api/drive/browse"):
                        started = time.perf_counter()
                        response = clients[0].get(path)
                        elapsed = time.perf_counter() - started
                        assert response.status_code == 503 and elapsed < 3
                        assert db_settings["password"] not in response.text
                        failures.append({"route": path, "status": response.status_code, "seconds": elapsed})
                finally:
                    control.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(database))
            deadline = time.monotonic() + 10
            while clients[0].get("/readyz").status_code != 204:
                assert time.monotonic() < deadline
                time.sleep(0.1)
            for client, owned in zip(clients, owners):
                read(client, owned)
            assert clients[0].get("/api/files/" + seeds[1] + "/content").status_code == 404
            assert clients[1].get("/api/files/" + seeds[1] + "/content").content == b"Synthetic fixture"
            report["database_outage"] = {"failures": failures, "recovered_without_restart": True, "isolation_after_recovery": True}
        if phase in ("background", "memory"):
            if rust_image:
                stop(api)
                api = start("api")
                ready(clients[0])
            job_count = 1 if phase == "memory" else 50
            # Seed libraries through the real UI API, then use the unchanged production worker.
            for client, user in zip(clients[:job_count], users[:job_count]):
                folder = client.post("/api/file-folders", json={"id": str(uuid4()), "name": "Photos"}).json()[
                    "id"
                ]
                with connection(user["id"]) as db:
                    db.execute("UPDATE files SET folder_id=%s WHERE mime='image/png'", (folder,))
                r = client.put(
                    "/api/photos/settings",
                    json={"enabled": True, "auto_analysis": False, "folder_id": folder},
                )
                assert r.status_code == 200
            if rust_image:
                stop(api)
                api = start("api", rust=True)
                ready(clients[0], "/readyz")
            worker = start("worker")
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                with connection() as db:
                    active = db.execute(
                        "SELECT count(*) FROM tasks WHERE kind='photo_process' AND state IN ('queued','running')"
                    ).fetchone()["count"]
                if active:
                    break
                time.sleep(0.2)
            assert active > 0
            for concurrency in () if phase == "memory" else (10, 50):
                with connection() as db:
                    active = db.execute(
                        "SELECT count(*) FROM tasks WHERE kind='photo_process' AND state IN ('queued','running')"
                    ).fetchone()["count"]
                assert active > 0, "Background load must still be active"
                profile(concurrency, worker)
            with resources(worker) as measured:
                deadline = time.monotonic() + 240
                while True:
                    with connection() as db:
                        jobs = db.execute(
                            "SELECT state,count(*) FROM tasks WHERE kind='photo_process' GROUP BY state"
                        ).fetchall()
                    assert not any(j["state"] == "failed" for j in jobs), jobs
                    if sum(j["count"] for j in jobs if j["state"] == "completed") == job_count:
                        break
                    assert time.monotonic() < deadline, jobs
                    time.sleep(0.2)
            report["worker_drain_resources"] = measured
            if phase == "memory":
                report["single_job_memory"] = {
                    "jobs": job_count,
                    "fresh_worker_cgroup_peak_bytes": measured["after"]["cgroup_peak_memory_bytes"],
                    "worker_peak_rss_bytes": measured["after"]["lifetime_peak_rss_bytes"],
                    "worker_cgroup_cpu_usec": measured["after"]["cpu_usec"],
                    "scope": "Kernel lifetime peak of a fresh worker cgroup with exactly one photo job, including worker startup, child processes and charged file cache. Conservative complete job budget, not decoder-only RSS.",
                }
            report["completed_photo_jobs"] = jobs
            with connection() as db:
                previews = db.execute("SELECT count(*) FROM photos").fetchone()["count"]
            assert previews == job_count
            report["published_photos"] = previews
            with connection(users[0]["id"]) as db:
                picture = str(db.execute("SELECT id FROM files WHERE mime='image/png'").fetchone()["id"])
            if rust_image:
                stop(api)
                api = start("api")
                ready(clients[0])
            preview = clients[0].get("/api/photos/" + picture + "/thumbnail")
            assert preview.status_code == 200 and preview.content[:4] == b"RIFF"
            assert preview.content[8:12] == b"WEBP"
            assert clients[1].get("/api/photos/" + picture + "/thumbnail").status_code == 404
            report["thumbnail_content_and_isolation"] = True
            stop(worker)
        if phase == "api":
            for cycle in range(100):
                stop(api)
                begun = time.perf_counter()
                api = start("api", rust=bool(rust_image))
                with httpx.Client(
                    base_url=origin, cookies=clients[0].cookies, timeout=35, trust_env=False
                ) as cold:
                    # First accepted HTTP request is the measured authenticated list request.
                    deadline = time.monotonic() + 30
                    while True:
                        try:
                            sample = read(cold, owners[0])
                            break
                        except httpx.ConnectError:
                            assert time.monotonic() < deadline
                            time.sleep(0.05)
                sample["process_start_to_list_ms"] = (time.perf_counter() - begun) * 1000
                report["cold_starts"].append(sample)
                if cycle % 10 == 9:
                    save()
                    print(f"Cold API processes: {cycle + 1}/100", flush=True)
            report["cold_summary"] = {
                key: percentiles([s[key] for s in report["cold_starts"]])
                for key in ("ms", "process_start_to_list_ms", "db_pool_ms")
                if key in report["cold_starts"][0]
            }
        report["passed"] = True
    except BaseException as error:
        report["passed"] = False
        report["failure_type"] = type(error).__name__
        raise
    finally:
        for client in clients:
            client.close()
        for target in list(containers):
            stop(target)
        envfile.unlink(missing_ok=True)
        close_pool()
        report["cleanup"] = {"containers_removed": not containers, "env_file_removed": not envfile.exists()}
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        save()

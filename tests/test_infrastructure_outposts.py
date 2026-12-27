"""Infrastructure app, Außenposten (block 2g): the real program `lumen-outpost` (rust/outpost, built here like the Rust API) connects
from inside to the server, through a TLS relay in front of the test's Rust API, with the token the app showed once. A system at the outpost
is read and changed with the same lines and limits as directly: reading with an approved task, changing only as a step of a plan with a
yes. The outpost itself refuses a changing line whose plan does not fit its hash, keeps nothing but its own keys, and stops when revoked.

The system is the throw-away sshd of tests/test_infrastructure.py on this machine's own address."""
import json
import os
import socket
import ssl
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest

import native_worker
from database import connection
from test_auth import account
from test_infrastructure import (call, follow_up, guide, propose_in_task, run, sectioned, settled, shown_plan, target as target,  # noqa: F401
                                 value)
from test_rust_api import rust_server as rust_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_database")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def outpost_program():
    subprocess.run(["cargo", "build", "--locked", "--quiet", "--manifest-path", str(ROOT / "rust/outpost/Cargo.toml")], check=True, timeout=600)
    return Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "rust/outpost/target")) / "debug/lumen-outpost"


@pytest.fixture
def relay(rust_server, tmp_path):
    """HTTPS in front of the Rust API, as the outpost only speaks HTTPS: a throw-away authority and a byte relay."""
    import ipaddress
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.now(timezone.utc)
    key, leaf_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic outpost relay CA")])
    lasting = lambda builder: builder.not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))  # noqa: E731
    authority = (lasting(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()))
                 .add_extension(x509.BasicConstraints(ca=True, path_length=0), True).sign(key, hashes.SHA256()))
    leaf = (lasting(x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])).issuer_name(name)
                    .public_key(leaf_key.public_key()).serial_number(x509.random_serial_number()))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False).sign(key, hashes.SHA256()))
    ca, cert, private = (tmp_path / name for name in ("relay-ca.pem", "relay-cert.pem", "relay-key.pem"))
    ca.write_bytes(authority.public_bytes(serialization.Encoding.PEM))
    cert.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, private)
    backend = rust_server.base_url
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    port = listener.getsockname()[1]

    def pipe(source, sink):
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        finally:
            for side in (source, sink):
                try:
                    side.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def serve():
        while True:
            try:
                plain, _ = listener.accept()
            except OSError:
                return
            try:
                tls = context.wrap_socket(plain, server_side=True)
            except (OSError, ssl.SSLError):
                plain.close()
                continue
            inner = socket.create_connection((backend.host, backend.port))
            threading.Thread(target=pipe, args=(tls, inner), daemon=True).start()
            threading.Thread(target=pipe, args=(inner, tls), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    yield type("Relay", (), {"url": f"https://127.0.0.1:{port}", "ca": ca})
    listener.close()


def folder_for(tmp_path, made, url):
    folder = tmp_path / ("outpost-" + uuid.uuid4().hex[:6])
    folder.mkdir(mode=0o700)
    (folder / "outpost.json").write_text(json.dumps({"server": url, "id": made["id"]}))
    (folder / "token").write_text(made["token"])
    for name in ("outpost.json", "token"):
        (folder / name).chmod(0o600)
    return folder


def launch(program, folder, relay, log):
    env = {"PATH": os.environ["PATH"], "SSL_CERT_FILE": str(relay.ca), "HOME": str(folder)}
    return subprocess.Popen([str(program), str(folder)], env=env, stdout=log, stderr=log)


def outposts(client):
    return client.get("/api/infrastructure").json()["outposts"]


def test_an_outpost_reaches_a_system_only_as_the_server_and_its_own_check_allow(monkeypatch, target, rust_server, relay, outpost_program, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = account()
    made = owner.post("/api/infrastructure/outposts", json={"name": "Werk Nord"})
    assert made.status_code == 200 and made.headers["cache-control"] == "no-store", made.text
    made = made.json()
    assert made["token"] not in owner.get("/api/infrastructure").text
    assert outposts(owner)[0]["public_key"] == "" and outposts(owner)[0]["connected"] is False

    # Only with its own key: a wrong token is refused and the program stops.
    wrong = folder_for(tmp_path, {**made, "token": "x" * 43}, relay.url)
    with (tmp_path / "wrong.log").open("w+") as log:
        refused = launch(outpost_program, wrong, relay, log)
        assert refused.wait(timeout=60) == 3

    folder = folder_for(tmp_path, made, relay.url)
    log = (tmp_path / "outpost.log").open("w+")
    program = launch(outpost_program, folder, relay, log)
    try:
        deadline = time.monotonic() + 60
        while not (row := outposts(owner)[0])["public_key"]:
            assert program.poll() is None and time.monotonic() < deadline, (tmp_path / "outpost.log").read_text()
            time.sleep(0.3)
        assert row["connected"] and row["public_key"].startswith("ssh-ed25519 ")

        # Entering a system at it: the host key the outpost read there, the outpost's key at the account, the first task.
        shown = owner.post(f"/api/infrastructure/outposts/{made['id']}/scan", json={"hostname": target.host, "port": target.port})
        assert shown.status_code == 200, shown.text
        with target.keys.open("a") as keys:
            keys.write(row["public_key"] + "\n")
        intro = owner.get("/api/infrastructure").json()["intro"]
        saved = owner.post("/api/infrastructure/systems", json=dict(outpost=dict(id=made["id"], hostname=target.host, port=target.port, user=target.user,
                                                                               host_key=shown.json()["host_key"]), intro=intro["hash"], name="werk-01", kind="server", location="Werk Nord"))
        assert saved.status_code == 200, saved.text
        system = owner.get("/api/infrastructure").json()["systems"][0]
        assert system["outpost_id"] == made["id"] and system["ssh"]["fingerprint"] == shown.json()["fingerprint"] and "access" not in system["ssh"]

        # Reading: a line of an approved task, sent by the outpost.
        place = tmp_path / "changed"
        place.mkdir()
        owner.post("/api/documents", json=dict(kind="note", title="Wartung", collection=system["collection"], ai_allowed=True, body=sectioned(
            f"Zweck: Wartung.\n\n- liest: `uname -s`\n- ändert: `touch {place}/<name>`\n", system["name"]))).raise_for_status()
        note = guide(owner.get("/api/infrastructure").json(), "Wartung")
        owner.post("/api/infrastructure/guides", json=dict(system_id=system["id"], note_id=note["id"], hash=note["hash"])).raise_for_status()
        seen = {}

        def respond(task, context, check, progress):
            seen["read"] = call(task["_native"], "lumen_infrastructure_run", dict(system_id=system["id"], command="uname -s"), 20)
            check()
            return "Gelesen."

        monkeypatch.setattr(native_worker, "respond", respond)
        step, task = run(follow_up(owner, "Lies den Stand.").json()["id"])
        assert task["state"] == "completed", task["error"]
        assert value(seen["read"])["exit_code"] == 0 and "Linux" in value(seen["read"])["output"], seen

        # Changing: only as a plan with a yes, and the outpost gets that plan with the line.
        assert owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).status_code == 200
        touch = f"touch {place}/<name>"
        proposed = propose_in_task(monkeypatch, owner, system, [(touch, {"name": "vom-werk"})])
        first = value(proposed["results"][0])["id"]
        assert not list(place.iterdir())
        answer = owner.post(f"/api/infrastructure/proposals/{first}/approve", json={"plan": shown_plan(owner, first)})
        assert answer.status_code == 200, answer.text
        done = settled(owner, first, seconds=60)
        assert done["state"] == "completed" and [path.name for path in place.iterdir()] == ["vom-werk"], done

        # A text for the command goes with the plan, through the outpost to the command's input, wherever its step stands.
        conf, text = tmp_path / "app.conf", "port = 1\n# Grüße\n" + '"\\\n' * 1359   # near 4 KiB, much to escape

        def respond_fed(task, context, check, progress):
            native = task["_native"]
            value(call(native, "lumen_infrastructure_run", dict(system_id=system["id"], command="uname -s"), 30))
            seen["fed"] = value(call(native, "lumen_infrastructure_propose", dict(
                system_id=system["id"], reason="Synthetic reason.", risk="low", rollback="Die Datei entfernen.",
                steps=[dict(command=f"touch {conf}", kind="changes"), dict(command=f"tee -a {conf}", kind="changes", input=text),
                       dict(command=f"tee -a {conf}", kind="changes", input="ende = 1\n"), dict(command=f"test -s {conf}", kind="reads")]), 31))
            check()
            return "Vorgeschlagen."

        monkeypatch.setattr(native_worker, "respond", respond_fed)
        run(follow_up(owner, "Schreib die Datei.").json()["id"])
        fed = seen["fed"]["id"]
        assert owner.post(f"/api/infrastructure/proposals/{fed}/approve", json={"plan": shown_plan(owner, fed)}).status_code == 200
        done = settled(owner, fed, seconds=60)
        assert done["state"] == "completed" and conf.read_bytes() == (text + "ende = 1\n").encode(), done

        # A changing line without the plan its yes names: the outpost itself sends nothing.
        def job(kind, line, plan):
            identity = str(uuid.uuid4())
            body = dict(id=identity, system=system["id"], host=target.host, port=target.port, user=target.user, host_key=system["ssh"]["host_key"],
                        line=line, kind=kind, plan=plan, seconds=30, whole=kind == "changes")
            with connection() as db:
                db.execute("INSERT INTO infrastructure_outpost_jobs(id,outpost_id,user_id,job) VALUES(%s,%s,%s,%s)",
                           (identity, made["id"], user["id"], json.dumps(body)))
            deadline = time.monotonic() + 30
            while True:
                with connection() as db:
                    row = db.execute("SELECT state,answer FROM infrastructure_outpost_jobs WHERE id=%s", (identity,)).fetchone()
                if row["state"] == "done":
                    return row["answer"]
                assert time.monotonic() < deadline, row
                time.sleep(0.2)

        forged = job("changes", f"touch {place}/gefaelscht", dict(steps=[dict(kind="changes", line=f"touch {place}/gefaelscht")], hash="0" * 64))
        bare = job("changes", f"touch {place}/ohne-plan", None)
        assert (forged["failure"], forged["sent"], bare["failure"], bare["sent"]) == ("refused", False, "refused", False)
        assert [path.name for path in place.iterdir()] == ["vom-werk"]

        # Nothing kept but its own keys; no job, no output, no pinned host key file stays behind.
        assert sorted(path.name for path in folder.iterdir()) == ["id_ed25519", "id_ed25519.pub", "outpost.json", "token"]

        # Revoked: refused at once, the program stops, and nothing reaches the system any more.
        assert owner.delete(f"/api/infrastructure/outposts/{made['id']}").json() == {"ok": True}
        assert program.wait(timeout=60) == 3
        assert outposts(owner)[0]["revoked"]
        seen.clear()
        monkeypatch.setattr(native_worker, "respond", respond)
        step, task = run(follow_up(owner, "Lies den Stand.").json()["id"])
        assert "widerrufen" in seen["read"]["content"][0]["text"], seen
    finally:
        if program.poll() is None:
            program.kill()
        log.close()


def test_outposts_belong_to_their_bestand_and_take_no_token_twice(rust_server):
    owner, user = account()
    stranger, _ = account()
    made = owner.post("/api/infrastructure/outposts", json={"name": "Werk Nord"}).json()
    assert owner.post("/api/infrastructure/outposts", json={"name": "Werk Nord"}).status_code == 409
    assert stranger.delete(f"/api/infrastructure/outposts/{made['id']}").status_code == 404
    assert stranger.get("/api/infrastructure").json()["outposts"] == []
    with connection() as db:
        stored = db.execute("SELECT token_hash FROM infrastructure_outposts WHERE id=%s", (made["id"],)).fetchone()["token_hash"]
    assert made["token"] not in stored
    # The poll needs the token as bearer and nothing else; a revoked outpost is refused like a wrong token.
    import httpx
    url = f"{rust_server.base_url}/api/infrastructure-outposts/{made['id']}/next"
    hello = {"public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOv6dq1F0Cd0rVb2b8Gm9fQe1u2Z9mBDpWdQe3xJx3sZ lumen-outpost", "version": "0.1.0"}
    assert httpx.post(url, json=hello, timeout=40).status_code == 401
    assert httpx.post(url, json=hello, headers={"Authorization": "Bearer " + "x" * 43}, timeout=40).status_code == 401
    assert httpx.post(url, json=hello, headers={"Authorization": "Bearer " + made["token"]}, timeout=40).status_code == 204
    other = {**hello, "public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb lumen-outpost"}
    assert httpx.post(url, json=other, headers={"Authorization": "Bearer " + made["token"]}, timeout=40).status_code == 403
    assert owner.delete(f"/api/infrastructure/outposts/{made['id']}").status_code == 200
    assert httpx.post(url, json=hello, headers={"Authorization": "Bearer " + made["token"]}, timeout=40).status_code == 401
    assert owner.delete(f"/api/infrastructure/outposts/{made['id']}").status_code == 404

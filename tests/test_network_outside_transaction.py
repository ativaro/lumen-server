"""A foreign server that answers nothing keeps only the requests that asked it waiting: no database connection is held
while Lumen waits for it, and what was checked before the wait is checked again before anything is written."""
import hashlib
import ipaddress
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from database import connection
from test_infrastructure import ORIGINS, SECRET, account, administrator, local_address
from test_rust_content import destination as destination
from test_rust_mail_folders import imap_server as imap_server


def service(owner, origin):
    assert owner.post(ORIGINS, json={"origin": origin}).status_code == 200
    body = dict(id=str(uuid4()), title="Gerät", origin=origin, token_secret=SECRET, always_on=True,
                operations=[dict(id="status", title="Status", method="GET", path="/api/v1/status")])
    made = owner.post("/api/services", json=body)
    assert made.status_code == 200, made.text
    return body["id"]


def enter(owner, service_id, name, pin):
    return owner.post("/api/infrastructure/systems", json=dict(
        service_id=service_id, name=name, kind="storage", location="", intro="", pin=pin))


def test_thirty_requests_waiting_for_a_silent_system_hold_nobody_else_up(rust_server, tmp_path):
    owner, _ = administrator()
    other, _ = account()
    with socket.socket() as silent, ThreadPoolExecutor(30) as pool:
        silent.bind((local_address(), 0))
        silent.listen(128)
        entry = service(owner, "https://%s:%d" % silent.getsockname())
        waiting = [pool.submit(enter, owner, entry, f"stumm-{i}", "SHA256:" + "0" * 64) for i in range(30)]
        time.sleep(3)
        due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        for ask in (lambda: other.get("/api/automation-budget"),
                    lambda: other.post("/api/notifications/reminders",
                                       json=dict(title="Dazwischen", due=due, idempotency_key=str(uuid4())))):
            began = time.monotonic()
            answer = ask()
            took = time.monotonic() - began
            assert answer.status_code == 200 and took < 2, (answer.status_code, took, answer.text)
        assert {request.result().status_code for request in waiting} == {409}
    assert "lumen-backend held:" not in (tmp_path / "rust.log").read_text()


def test_an_approval_withdrawn_while_the_system_answers_enters_nothing(rust_server, tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    host, now = local_address(), datetime.now(timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "spaet")])
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
                   .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]), False)
                   .sign(key, hashes.SHA256()))
    (tmp_path / "own.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "own.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "own.pem", tmp_path / "own.key")
    pin = "SHA256:" + hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).hexdigest()
    owner, _ = administrator()
    asked, answer = threading.Event(), threading.Event()
    with socket.socket() as late, ThreadPoolExecutor(2) as pool:
        late.bind((host, 0))
        late.listen(8)
        late.settimeout(20)

        def show():
            connection, _ = late.accept()
            asked.set()
            answer.wait(8)
            with context.wrap_socket(connection, server_side=True) as shown:
                shown.settimeout(5)
                try:
                    shown.recv(1)
                except OSError:
                    pass

        origin = "https://%s:%d" % late.getsockname()
        entry = service(owner, origin)
        pool.submit(show)
        entering = pool.submit(enter, owner, entry, "spaet", pin)
        assert asked.wait(20)
        assert owner.request("DELETE", ORIGINS, json={"origin": origin}, timeout=5).status_code == 200
        answer.set()
        refused = entering.result(timeout=30)
    assert (refused.status_code, refused.json()["detail"]) == (403, "Dieses Dienstziel ist nicht mehr freigegeben."), refused.text
    assert owner.get("/api/infrastructure").json()["systems"] == []
    assert "lumen-backend held:" not in (tmp_path / "rust.log").read_text()


HEAD = "a" * 40


def held_free(tmp_path):
    assert "lumen-backend held:" not in (tmp_path / "rust.log").read_text()


def project(client, title):
    entry = client.post("/api/code-library", json={"kind": "code", "title": title}).json()
    return entry, "/api/code-library/" + entry["id"] + "/runtime"


def archive(client, entry):
    body = {key: entry[key] for key in ("kind", "title", "description", "definition", "project_id", "revision")}
    began = time.monotonic()
    answer = client.put("/api/code-library/" + entry["id"], json={**body, "archived": True})
    assert answer.status_code == 200 and time.monotonic() - began < 2, answer.text


def answered(other):
    began = time.monotonic()
    answer = other.get("/api/automation-budget")
    assert answer.status_code == 200 and time.monotonic() - began < 2, (answer.status_code, answer.text)


def waiting_runtime(code_runtime, wanted):
    """A project runtime that keeps its answer to `wanted` paths until `answer` is set."""
    asked, answer = threading.Semaphore(0), threading.Event()

    def reply(method, path, body):
        if path.startswith(wanted):
            asked.release()
            answer.wait(20)
        return 200, {"head": HEAD, "id": path.rsplit("/", 1)[-1]}

    code_runtime.reply = reply
    return asked, answer


@pytest.mark.usefixtures("isolated_database")
def test_thirty_projects_waiting_for_their_git_server_hold_nobody_else_up(code_runtime, rust_server, tmp_path):
    owner, user = account()
    other, _ = account()
    projects = [project(owner, f"Klon {i}") for i in range(30)]
    asked, answer = waiting_runtime(code_runtime, "create")
    body = {"entry_revision": 1, "remote": "https://silent.invalid/repository.git"}
    with ThreadPoolExecutor(30) as pool:
        waiting = [pool.submit(owner.post, base + "/create", json=body) for _, base in projects]
        try:
            for _ in range(30):
                assert asked.acquire(timeout=10)
            answered(other)
            archive(owner, projects[0][0])
        finally:
            answer.set()
        statuses = [request.result().status_code for request in waiting]
    assert statuses == [409] + [200] * 29
    with connection(user["id"]) as db:
        saved = {str(row["entry_id"]) for row in db.execute("SELECT entry_id FROM code_native_projects").fetchall()}
    assert saved == {entry["id"] for entry, _ in projects[1:]}
    held_free(tmp_path)


@pytest.mark.usefixtures("isolated_database")
def test_thirty_turns_waiting_for_the_project_runtime_hold_nobody_else_up(code_runtime, rust_server, tmp_path):
    from test_code_followups import connect

    owner, user = account()
    other, _ = account()
    entry, base = project(owner, "Stumm")
    code_runtime.reply = lambda method, path, body: (200, {"head": HEAD})
    assert owner.post(base + "/create", json={"entry_revision": 1}).status_code == 200
    connect(owner.get("/api/me").json()["user"], model="synthetic/test", provider="synthetic",
            api_key="synthetic-only-key")
    asked, answer = waiting_runtime(code_runtime, "engine/session/")
    with ThreadPoolExecutor(30) as pool:
        waiting = [pool.submit(owner.post, base + "/turns", json=dict(
            entry_revision=1, prompt="Build", mode="build", session_id="ses_native",
            idempotency_key=str(uuid4()))) for _ in range(30)]
        try:
            for _ in range(30):
                assert asked.acquire(timeout=10)
            answered(other)
            archive(owner, entry)
        finally:
            answer.set()
        statuses = {request.result().status_code for request in waiting}
    assert statuses == {409}
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM tasks").fetchone()["n"] == 0
    held_free(tmp_path)


@pytest.mark.usefixtures("isolated_database")
@pytest.mark.parametrize("imap_server", ["ssl"], indirect=True)
def test_a_silent_mailbox_holds_nothing_while_a_trigger_is_enabled_and_its_run_is_shown(
        imap_server, rust_server, monkeypatch, tmp_path):
    from code_plans import node, plan
    from test_code_triggers_v3 import enable, test_saved
    from test_rust_mail_body import mixed
    from test_rust_mail_folders import mailbox

    mixed(imap_server)
    owner, _, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    source = dict(kind="message", text="", trigger=dict(
        kind="message", account_id=cfg["id"], mailbox="INBOX", sender="", sample=dict(uid=1, validity="7")))
    rule = owner.post("/api/inbox/rules", json=dict(id=str(uuid4()), name="Silent source",
                                                    plan=plan(source, node("notify")))).json()
    test_saved(owner, rule)

    def while_silent(call):
        imap_server["ready"].clear()
        imap_server["release"].clear()
        imap_server["blocked"] = True
        with ThreadPoolExecutor(1) as pool:
            asking = pool.submit(call)
            try:
                assert imap_server["ready"].wait(3), "the mailbox was not asked"
            finally:
                imap_server["blocked"] = False
                imap_server["release"].set()
            return asking.result()

    enabled = while_silent(lambda: enable(owner, rule))
    assert enabled.status_code == 200 and enabled.json()["enabled"], enabled.text
    shown = while_silent(lambda: owner.get(f"/api/code-library/{rule['id']}/block-runs"))
    assert shown.status_code == 200, shown.text
    assert [run["value"].get("redacted") for run in shown.json()] == [None]
    held_free(tmp_path)


@pytest.mark.parametrize("destination", [pytest.param("s3-in-process", id="s3")], indirect=True)
def test_context_files_waiting_for_the_file_store_take_no_write_place(destination, request, monkeypatch):
    from moto.s3.responses import S3Response
    from test_auth import account as person
    from test_project_sync import paired

    owner, _, target = destination
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (target["id"],))
    people = [owner] + [person()[0] for _ in range(7)]
    devices = [paired(client, ["tasks", "artifacts"]) for client in people]
    writer, _ = person()
    arrived, release = threading.Semaphore(0), threading.Event()
    released = threading.Event()
    released.set()
    gate = {"put": released, "get": released}

    def pausing(kind, original):
        def pause(self, *args, **kwargs):
            value = original(self, *args, **kwargs)
            if not gate[kind].is_set():
                arrived.release()
                assert gate[kind].wait(20)
            return value
        return pause

    for kind in ("put", "get"):
        name = f"_key_response_{kind}"
        monkeypatch.setattr(S3Response, name, pausing(kind, getattr(S3Response, name)))
    rust = request.getfixturevalue("rust_server")
    body = dict(name="Auswahl.md", text="Eine Zeile\n")
    paths = ["/bridge/context-files/" + str(uuid4()) for _ in devices]

    def send(number):
        headers = dict(devices[number][0].headers)
        return rust.post(paths[number], headers=headers, json=body, timeout=30)

    with ThreadPoolExecutor(8) as pool:
        gate["put"] = release
        sending = [pool.submit(send, number) for number in range(8)]
        try:
            # One write at a time reaches a bucket; the seven others wait for their turn in the database.
            assert arrived.acquire(timeout=10), "the file store was not asked"
            with connection() as db:
                queued, until = "SELECT count(*) AS n FROM pg_locks WHERE locktype='advisory' AND NOT granted AND database=(SELECT oid FROM pg_database WHERE datname=current_database())", time.monotonic() + 4
                while db.execute(queued).fetchone()["n"] < 7:
                    assert time.monotonic() < until, "the other writes did not queue"
                    time.sleep(0.05)
            began = time.monotonic()
            made = writer.post("/api/documents", json=dict(kind="note", title="Frei", body="Text"), timeout=12)
            assert made.status_code == 200 and time.monotonic() - began < 2, (made.status_code, made.text)
        finally:
            release.set()
        first = [request.result() for request in sending]
    assert [answer.status_code for answer in first] == [200] * 8, [answer.text for answer in first]

    # Sent again, the stored bytes are read with nothing held: the device can be taken back meanwhile.
    gate["get"] = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        again = pool.submit(send, 0)
        try:
            assert arrived.acquire(timeout=10), "the file store was not asked"
            with connection() as db:
                db.execute("SET LOCAL lock_timeout='300ms'")
                db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (devices[0][1]["id"],))
        finally:
            gate["get"].set()
        assert again.result().status_code == 403, again.result().text
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{tasks,artifacts}' WHERE id=%s", (devices[0][1]["id"],))
    assert send(0).json() == first[0].json()

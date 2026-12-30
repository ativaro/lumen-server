"""The API waits for a database that does not answer yet, says meanwhile that it is not ready, and ends when told to."""
from contextlib import contextmanager, suppress
import os
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

import httpx

import native_worker
from test_rust_access import rust_test_database_url
from test_rust_api import rust_server as rust_server


def free_port():
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        return reserved.getsockname()[1]


def pump(source, sink):
    with suppress(OSError):
        while data := source.recv(65536):
            sink.sendall(data)
    for end in (source, sink):
        with suppress(OSError):
            end.shutdown(socket.SHUT_RDWR)


def relay(port, host, target):
    """A database that appears now: from here on what comes to `port` reaches the real one."""
    server = socket.create_server(("127.0.0.1", port))

    def serve():
        with suppress(OSError):
            while True:
                near = server.accept()[0]
                far = socket.create_connection((host, target))
                for ends in ((near, far), (far, near)):
                    threading.Thread(target=pump, args=ends, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return server


@contextmanager
def api(tmp_path, database_port):
    """An API whose database is at a port where nobody listens yet, and a client that asks it."""
    real = urlsplit(rust_test_database_url())
    port = free_port()
    url = f"{real.scheme}://{real.netloc.rsplit('@', 1)[0]}@127.0.0.1:{database_port}{real.path}"
    env = {**os.environ, "LUMEN_DATABASE_URL": url, "LUMEN_RUST_LISTEN": f"127.0.0.1:{port}",
           "LUMEN_ORIGIN": "http://testserver", "LUMEN_DATA": str(tmp_path / "data")}
    with (tmp_path / "api.log").open("w") as log, httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as client:
        process = subprocess.Popen([str(native_worker.binary()), "api"], env=env, stdout=log, stderr=log, cwd=tmp_path)
        try:
            yield process, client, real
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def answers(process, client, status):
    until = time.monotonic() + 30
    while True:
        assert process.poll() is None, "the API ended instead of waiting"
        with suppress(httpx.HTTPError):
            if client.get("/readyz").status_code == status:
                return
        assert time.monotonic() < until, f"/readyz never answered {status}"
        time.sleep(0.1)


def test_the_api_waits_for_its_database_and_says_that_it_is_not_ready(isolated_database, rust_server, tmp_path):
    database_port = free_port()
    with api(tmp_path, database_port) as (process, client, real):
        answers(process, client, 503)
        time.sleep(3)  # longer than the two seconds after which it used to give up
        answers(process, client, 503)
        database = relay(database_port, real.hostname, real.port)
        try:
            answers(process, client, 204)
            process.terminate()
            assert process.wait(timeout=20) == 0
        finally:
            database.close()


def test_an_api_that_still_waits_ends_when_it_is_told_to(isolated_database, rust_server, tmp_path):
    with api(tmp_path, free_port()) as (process, client, _):
        answers(process, client, 503)
        process.terminate()
        assert process.wait(timeout=5) == 0


def test_no_request_is_lost_when_the_api_takes_over(isolated_database, rust_server, tmp_path):
    """Until its database is there the API only says that it is not ready. Whoever asks in the moment it takes over gets
    one of the two answers, and after the first "ready" nobody is told otherwise."""
    database_port = free_port()
    with api(tmp_path, database_port) as (process, client, real):
        answers(process, client, 503)
        said, over = [], threading.Event()

        def ask():
            while not over.is_set():
                began = time.monotonic()
                try:
                    with httpx.Client(base_url=client.base_url, timeout=20) as own:
                        answer = own.get("/readyz").status_code
                except httpx.HTTPError as error:
                    answer = repr(error)
                said.append((began, time.monotonic(), answer))

        people = [threading.Thread(target=ask) for _ in range(12)]
        for person in people:
            person.start()
        database = relay(database_port, real.hostname, real.port)
        try:
            answers(process, client, 204)
            time.sleep(1)
        finally:
            over.set()
            for person in people:
                person.join()
            database.close()
        ready = min(ended for _, ended, answer in said if answer == 204)
        assert {answer for _, _, answer in said} == {503, 204}
        assert {answer for began, _, answer in said if began > ready} == {204}

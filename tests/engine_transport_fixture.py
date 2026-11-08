"""Run existing payload-policy cases through real native HTTP, backed by their synthetic peers."""

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import select
import socket
from threading import Event, Thread

import pytest

from server import engine, engine_transport


@pytest.fixture(autouse=True)
def engine_wire(monkeypatch):
    native_response = engine_transport.response

    def exchange(url, password, session, payload, check, **options):
        if url != "http://engine":
            return native_response(url, password, session, payload, check, **options)
        completed = []
        failures = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            async def structured(self, content):
                async with engine.httpx.AsyncClient(base_url=url, auth=("opencode", password)) as client:
                    pending = asyncio.create_task(client.request(self.command, self.path, content=content))
                    try:
                        while not pending.done():
                            await asyncio.wait({pending}, timeout=0.02)
                            if (
                                select.select([self.connection], [], [], 0)[0]
                                and self.connection.recv(1, socket.MSG_PEEK) == b""
                            ):
                                pending.cancel()
                                return None
                        return pending.result()
                    finally:
                        if not pending.done():
                            pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)

            def handle_request(self):
                done = Event()
                completed.append(done)
                try:
                    if self.path == "/event":
                        self.send_response(404)
                        self.end_headers()
                        return
                    content = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                    if self.command == "POST" and self.path.endswith("/message"):
                        response = asyncio.run(self.structured(content))
                        if response is None:
                            return
                    else:
                        with engine.httpx.Client(base_url=url, auth=("opencode", password)) as client:
                            response = client.request(self.command, self.path, content=content)
                    body = response.content
                    self.send_response(response.status_code)
                    self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as error:
                    failures.append(error)
                    self.send_response(500)
                    self.end_headers()
                finally:
                    done.set()

            do_GET = do_POST = handle_request

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            return native_response(
                "http://127.0.0.1:" + str(server.server_port), password, session, payload, check, **options
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)
            assert all(done.wait(2) for done in completed)
            if failures:
                raise failures[0]

    monkeypatch.setattr(engine_transport, "response", exchange)

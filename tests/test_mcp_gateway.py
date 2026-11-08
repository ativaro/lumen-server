"""Real native loopback relay drops upstream sockets when its consumer disappears."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import select
import socket
from threading import Event, Thread
from uuid import uuid4

import httpx
import pytest

from server.native_tool_host import start


@pytest.mark.parametrize("when", ["headers", "stream"])
def test_cancellation_closes_native_upstream(when):
    began, disconnected, release = Event(), Event(), Event()
    observed = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            observed.append(dict(self.headers))
            self.rfile.read(int(self.headers["Content-Length"]))
            if when == "stream":
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"data: {}\n\n")
                self.wfile.flush()
            began.set()
            while not release.wait(0.02):
                if (
                    select.select([self.connection], [], [], 0)[0]
                    and self.connection.recv(1, socket.MSG_PEEK) == b""
                ):
                    disconnected.set()
                    break

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    identity = str(uuid4())
    token = "synthetic-private-capability-0123456789"
    config = dict(
        token=token,
        remotes={
            identity: dict(url=f"http://127.0.0.1:{server.server_port}/mcp", token="private-upstream-ticket")
        },
        stdio=[],
        provider=None,
    )
    try:
        with start(config, lambda operation, data: True) as (port, _):
            headers = {
                "Authorization": "Bearer " + token,
                "cookie": "private-browser-cookie",
                "accept": "application/json, text/event-stream",
            }
            if when == "headers":
                with pytest.raises(httpx.ReadTimeout):
                    httpx.post(
                        f"http://127.0.0.1:{port}/remote/{identity}", headers=headers, json={}, timeout=0.15
                    )
            else:
                with httpx.stream(
                    "POST", f"http://127.0.0.1:{port}/remote/{identity}", headers=headers, json={}, timeout=2
                ) as reply:
                    assert reply.status_code == 200
                    assert next(reply.iter_bytes()).startswith(b"data:")
            assert began.wait(1) and disconnected.wait(2)
        assert len(observed) == 1 and observed[0]["authorization"] == "Bearer private-upstream-ticket"
        assert "cookie" not in {k.lower() for k in observed[0]}
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(2)

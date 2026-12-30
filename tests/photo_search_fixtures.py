"""A local worker substitute for tests of callers of photo_vector::warm and embed."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import socketserver
import struct
import threading


@contextmanager
def photo_search(data, vectors=None, *, state="ready"):
    """Serve under the test's LUMEN_DATA. Map query texts to 768 floats or an error state.

    The yielded list records requests. Use state='starting', 'failed' or
    'model_missing' for a worker-wide response, including warm requests.
    """
    requests = []
    root = Path(data) / "photo-search"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "query.sock"

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            size, = struct.unpack("!I", self.rfile.read(4))
            request = json.loads(self.rfile.read(size))
            requests.append(request)
            answer = {"state": state}
            if request["op"] == "embed" and state == "ready":
                value = (vectors or {}).get(request["text"], "failed")
                if isinstance(value, str):
                    answer["state"] = value
                else:
                    answer["vector"] = value
            raw = json.dumps(answer).encode()
            try:
                self.wfile.write(struct.pack("!I", len(raw)) + raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # Own the worker lock for the full lifetime of this socket, including cleanup.
    with (root / "model.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fd = os.open(root, os.O_DIRECTORY)
        try:
            server = socketserver.UnixStreamServer(f"/proc/self/fd/{fd}/query.sock", Handler)
        finally:
            os.close(fd)
        with server:
            path.chmod(0o600)
            thread = threading.Thread(target=server.serve_forever, args=(0.05,))
            thread.start()
            try:
                yield requests
            finally:
                server.shutdown()
                thread.join()
                path.unlink()

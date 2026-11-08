"""Fixed native HTTP/SSE operation; the worker retains its live domain checks."""

import json
import os
from pathlib import Path
import selectors
import subprocess
import time


class NativeResponseError(RuntimeError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def response(url, password, session, payload, check, *, native=False, seconds=180, progress=None, trace=None):
    binary = Path(os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend"))
    if not binary.is_absolute():
        raise RuntimeError("Der native Engine-Pfad muss absolut sein.")
    check()
    data = json.dumps(
        dict(
            parent=os.getpid(),
            url=url,
            password=password,
            session=session,
            payload=payload,
            native=native,
            milliseconds=max(1, min(180000, int(seconds * 1000))),
        )
    ).encode()
    if len(data) > 2 * 1024 * 1024:
        raise RuntimeError("Der Gesprächskontext ist zu groß.")
    with subprocess.Popen(
        [str(binary), "engine-response"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={},
        start_new_session=True,
        bufsize=0,
    ) as child:
        result = None
        buffer = bytearray()
        began = time.monotonic()
        try:
            child.stdin.write(data)
            child.stdin.close()
            with selectors.DefaultSelector() as ready:
                ready.register(child.stdout, selectors.EVENT_READ)
                while True:
                    check()
                    if time.monotonic() - began > seconds + 5:
                        raise RuntimeError("Zeitlimit für die Modellantwort erreicht.")
                    if not ready.select(0.1):
                        continue
                    chunk = os.read(child.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    buffer.extend(chunk)
                    while b"\n" in buffer:
                        line, _, rest = buffer.partition(b"\n")
                        buffer = bytearray(rest)
                        if len(line) > 2 * 1024 * 1024 or result is not None:
                            raise RuntimeError("Ungültige native Engine-Antwort.")
                        value = json.loads(line)
                        if not isinstance(value, dict) or len(value) != 1:
                            raise RuntimeError("Ungültige native Engine-Antwort.")
                        check()
                        if set(value) == {"text"} and isinstance(value["text"], str):
                            if progress:
                                progress(value["text"])
                        elif set(value) == {"messages"} and isinstance(value["messages"], list):
                            if trace:
                                trace(value["messages"])
                        elif set(value) == {"result"} and isinstance(value["result"], dict):
                            result = value["result"]
                        elif set(value) == {"error"} and isinstance(value["error"], dict):
                            detail = value["error"].get("detail")
                            status = value["error"].get("status")
                            if not isinstance(detail, str) or len(detail) > 500 or type(status) is not int:
                                raise RuntimeError("Ungültige native Engine-Antwort.")
                            raise NativeResponseError(status, detail)
                        else:
                            raise RuntimeError("Ungültige native Engine-Antwort.")
                    if len(buffer) > 2 * 1024 * 1024:
                        raise RuntimeError("Ungültige native Engine-Antwort.")
            if buffer or child.wait(timeout=5) != 0 or result is None:
                raise RuntimeError("Die native Engine-Antwort wurde unterbrochen.")
            check()
            return result
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)

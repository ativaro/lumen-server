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


def response(url, password, payload, check, *, native=False, title="Lumen", learning=False,
             ephemeral=False, remote=(), capture_usage=False, phase=None, on_session=None,
             usage=None, seconds=180, progress=None, trace=None):
    binary = Path(os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend"))
    if not binary.is_absolute():
        raise RuntimeError("Der native Engine-Pfad muss absolut sein.")
    check()
    data = json.dumps(
        dict(
            parent=os.getpid(),
            url=url,
            password=password,
            setup=dict(title=title, native=native, learning=learning, ephemeral=ephemeral,
                       remote=list(remote), usage=capture_usage),
            payload=payload,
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
            child.stdin.write(data + b"\n")
            child.stdin.flush()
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
                        elif set(value) == {"phase"} and value["phase"] in {
                            "mcp_ready", "skills_ready", "session_ready", "model_submitted"
                        }:
                            if phase:
                                phase(value["phase"])
                        elif set(value) == {"session"} and valid_session(value["session"]):
                            if on_session:
                                on_session(value["session"])
                            check()
                            child.stdin.write(b"continue\n")
                            child.stdin.flush()
                        elif set(value) == {"usage"} and valid_usage(value["usage"]):
                            if usage:
                                usage(value["usage"]["session"], value["usage"]["tokens"])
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
            child.stdin.close()
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


def valid_session(value):
    return (isinstance(value, str) and 0 < len(value.encode()) <= 512
            and value not in {".", ".."} and not any(ord(c) < 32 or ord(c) == 127 or c in "/\\" for c in value))


def valid_usage(value):
    if not isinstance(value, dict) or set(value) != {"session", "tokens"} or not valid_session(value["session"]):
        return False
    counts = value["tokens"]
    return counts is None or (isinstance(counts, dict)
        and set(counts) == {"input", "output", "reasoning", "cache_read", "cache_write"}
        and all(type(v) is int and 0 <= v < 2**53 for v in counts.values()))

"""The packaged gateway for the tests that run it: Caddy of the pinned image (`LUMEN_CADDY_TEST_IMAGE`) on a free port of the host."""
import os
import socket
import subprocess
import time
from pathlib import Path

TAKEN = "address already in use"
SERVING = "serving initial configuration"


def start(name, config_for, log, docker_args=(), attempts=5, wait=15):
    """Run Caddy as the container `name` with `config_for(port)` and return the port once Caddy serves (`log` is its open log file).

    Caddy listens on every address of the host, so the probe asks for the port on every address too (a probe on 127.0.0.1 alone
    hands out ports that connections of the tests, e.g. to Postgres at 172.17.0.1, still hold in TIME-WAIT). And a free port is
    free only until the probe lets go of it, while docker needs a second or more to start the container: a test of another
    process can take it in between, and Caddy then ends with "address already in use". That is not a gateway that fails, so it
    starts again on another port. Any other end is an error that carries the log."""
    for attempt in range(1, attempts + 1):
        with socket.socket() as probe:
            probe.bind(("", 0))
            port = probe.getsockname()[1]
        log.seek(0)
        log.truncate()
        process = subprocess.Popen(
            ["docker", "run", "--rm", "-i", "--name", name, "--network", "host", "--read-only", "--tmpfs", "/tmp:rw,size=32m",
             *docker_args, "-e", "XDG_DATA_HOME=/tmp/caddy", "--entrypoint", "caddy", os.environ["LUMEN_CADDY_TEST_IMAGE"],
             "run", "--config", "/dev/stdin", "--adapter", "caddyfile"], stdin=subprocess.PIPE, stdout=log, stderr=log)
        process.stdin.write(config_for(port).encode())
        process.stdin.close()
        end = time.monotonic() + wait
        said = ""
        while process.poll() is None and SERVING not in said and time.monotonic() < end:
            time.sleep(0.05)
            said = Path(log.name).read_text(errors="replace")
        if SERVING in said:
            return port
        said = Path(log.name).read_text(errors="replace")
        if process.poll() is None:
            raise AssertionError(f"Gateway does not serve after {wait} s: {said[-1500:]}")
        assert TAKEN in said and attempt < attempts, f"Gateway exited ({process.returncode}): {said[-1500:]}"

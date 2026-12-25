"""Start the native project runtime for a test, the way the release starts its container."""
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import time
from types import SimpleNamespace
from uuid import UUID

import httpx


@contextmanager
def runtime(root, *, port=None, engine=True, env=None):
    """`lumen-backend code-runtime` over `root`; the runtime capability comes from the test's environment.

    Without `port` it takes a free one, as test processes run side by side; a test that goes through the API then
    names `client.base_url` in LUMEN_CODE_RUNTIME_URL."""
    if port is None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
    token = os.environ["LUMEN_CODE_RUNTIME_TOKEN"]
    settings = dict(PATH=os.environ["PATH"], LUMEN_CODE_ROOT=str(root), LUMEN_CODE_RUNTIME_TOKEN=token,
                    LUMEN_CODE_RUNTIME_PORT=str(port))
    for name in ("LUMEN_CODE_SSH_TARGETS", "LUMEN_CODE_AGENT_DIR", "LUMEN_CODE_LOG_BYTES", "LUMEN_CODE_LOG_RETENTION_DAYS",
                 "LUMEN_CODE_GIT_MEMORY_BYTES"):
        if name in os.environ:
            settings[name] = os.environ[name]
    if not engine:
        # A stand-in that receives the engine's isolation request; the kernel boundary has its own tests.
        settings["LUMEN_CODE_ENGINE"] = str(Path(__file__).with_name("fake_code_engine.py"))
    settings.update(env or {})
    process = subprocess.Popen([os.environ["LUMEN_RUST_TOOL_BINARY"], "code-runtime"], env=settings)
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer " + token}, timeout=40)
    deadline = time.monotonic() + 10
    try:
        while True:
            try:
                if client.get("/health").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert process.poll() is None, "project runtime did not start"
            assert time.monotonic() < deadline, "project runtime did not answer"
            time.sleep(0.05)

        def project(actor, identity):
            folder = Path(root) / str(UUID(str(actor))) / str(UUID(str(identity)))
            return SimpleNamespace(root=folder, working=folder / "working", saved=folder / "saved")

        yield SimpleNamespace(client=client, root=Path(root), project=project, process=process)
    finally:
        client.close()
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def container(image, token, **env):
    """The project runtime image the way the pod runs it: read-only, no capabilities, its own token.

    The host network stands in for the pod network; yields an HTTP client with the container's name.
    """
    import socket as net
    from uuid import uuid4
    with net.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    name = "lumen-runtime-test-" + uuid4().hex[:12]
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "host", "--read-only",
                    "--tmpfs", "/tmp:rw,exec,mode=1777,size=512m",
                    # Module-scoped API tests retain multiple private engine profiles until teardown.
                    "--tmpfs", "/code-projects:rw,exec,uid=10001,gid=10001,mode=0700,size=2g",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "-e", "LUMEN_CODE_RUNTIME_TOKEN=" + token, "-e", f"LUMEN_CODE_RUNTIME_PORT={port}",
                    *(word for name, value in env.items() for word in ("-e", f"{name}={value}")), image],
                   check=True, capture_output=True)
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer " + token}, timeout=60)
    client.container = name
    deadline = time.monotonic() + 30
    try:
        while True:
            try:
                if client.get("/health").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert time.monotonic() < deadline, subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr
            time.sleep(0.2)
        yield client
    finally:
        client.close()
        subprocess.run(["docker", "stop", "-t", "15", name], capture_output=True)

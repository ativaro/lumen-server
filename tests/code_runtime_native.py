"""Start the native project runtime for a test, the way the release starts its container."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import UUID

import httpx


@contextmanager
def runtime(root, *, port=8033, engine=True, env=None):
    """`lumen-backend code-runtime` over `root`; the runtime capability comes from the test's environment."""
    token = os.environ["LUMEN_CODE_RUNTIME_TOKEN"]
    settings = dict(PATH=os.environ["PATH"], LUMEN_CODE_ROOT=str(root), LUMEN_CODE_RUNTIME_TOKEN=token,
                    LUMEN_CODE_RUNTIME_PORT=str(port), LUMEN_CODE_PYTHON=sys.executable)
    for name in ("LUMEN_CODE_SSH_TARGETS", "LUMEN_CODE_LOG_BYTES", "LUMEN_CODE_LOG_RETENTION_DAYS",
                 "LUMEN_CODE_GIT_MEMORY_BYTES"):
        if name in os.environ:
            settings[name] = os.environ[name]
    if not engine:
        # A stand-in with the engine's start arguments; the launcher's kernel sandbox has its own tests.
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

"""Two real pinned engines, synthetic sessions, no provider request or user data."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import os
import tempfile
import httpx
from server.engine import engine, _processes

with tempfile.TemporaryDirectory(prefix="lumen-engine-proof-") as directory:
    os.environ["LUMEN_DATA"] = directory
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            engines = list(pool.map(lambda _: engine(uuid4(), uuid4(), candidate={}), range(2)))
        (a, pa), (b, pb) = engines
        with httpx.Client(timeout=15) as client:
            response = client.post(
                a + "/session", auth=("opencode", pa), json={"title": "Synthetic isolation marker"}
            )
            response.raise_for_status()
            identity = response.json()["id"]
            assert client.get(b + "/session/" + identity, auth=("opencode", pb)).status_code == 404
            assert client.get(a + "/session/" + identity, auth=("opencode", pb)).status_code == 401
            assert client.get(a + "/config/providers", auth=("opencode", pa)).is_success
        print("PASS: two real isolated engine contexts; foreign session and password rejected.")
    finally:
        for process, _, _, _ in _processes.values():
            process.terminate()
            process.wait(timeout=10)
        _processes.clear()

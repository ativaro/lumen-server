"""Opt-in real inference/stream/abort check. Only disposable engine context and synthetic prompts.

The endpoint must be HTTPS on port 443 (current sandbox boundary). An optional
public test CA is confined to the disposable Python/engine process, never installed
in the host trust store. No user provider configuration is read.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from uuid import uuid4
import httpx
from server.engine import engine, setup_models, probe_model, _processes


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--ca", type=Path)
    args = parser.parse_args()
    from urllib.parse import urlsplit

    parsed = urlsplit(args.origin)
    assert parsed.scheme == "https" and parsed.port in (None, 443)
    assert not parsed.username and not parsed.password and not parsed.path
    binary = args.binary.resolve()
    # x86-64 executable from the pinned 1.18.34 upstream archive; fail on another build.
    assert (
        hashlib.file_digest(binary.open("rb"), "sha256").hexdigest()
        == "9ca0b9953d49997601655e54f846a3efa464f237e47c6f1b04716d0f2e64c4c2"
    )
    user, workspace = uuid4(), uuid4()
    with tempfile.TemporaryDirectory(prefix="lumen-real-engine-") as directory:
        root = Path(directory) / "engines" / str(user) / str(workspace) / "setup"
        root.mkdir(parents=True, mode=0o700)
        shutil.copy2(binary, root / "engine-real")
        extra = ""
        if args.ca:
            shutil.copy2(args.ca, root / "ca.pem")
            os.environ["SSL_CERT_FILE"] = str(root / "ca.pem")
            extra = "export NODE_EXTRA_CA_CERTS=" + shlex.quote(str(root / "ca.pem")) + "\n"
        wrapper = root / "engine"
        wrapper.write_text(
            "#!/bin/sh\n" + extra + "exec " + shlex.quote(str(root / "engine-real")) + ' "$@"\n'
        )
        wrapper.chmod(0o700)
        empty_path = root / "path"
        empty_path.mkdir()
        # Match the shipped container: no optional Git installation/project discovery subprocess.
        os.environ.update(
            LUMEN_DATA=directory,
            LUMEN_PROVIDER_ORIGINS=args.origin,
            LUMEN_OPENCODE_BIN=str(wrapper),
            PATH=str(empty_path),
        )
        cfg = dict(
            provider="qualification",
            model="qualification/" + args.model,
            base_url=args.origin + "/v1",
            api_key="",
        )
        try:
            rows, _ = setup_models(cfg, user, workspace)
            assert cfg["model"] in [row["id"] for row in rows]
            probe_model(cfg, user, workspace)
            print("PASS: pinned engine, model catalogue and real test response.", flush=True)
            url, password = engine(user, workspace, candidate=cfg)
            with httpx.Client(base_url=url, auth=("opencode", password), timeout=15) as client:
                response = client.post(
                    "/session",
                    json={
                        "title": "Synthetic stream and cancellation",
                        "permission": [{"permission": "*", "pattern": "*", "action": "deny"}],
                    },
                )
                response.raise_for_status()
                session = response.json()["id"]
                ready = threading.Event()

                def first_delta():
                    with httpx.Client(base_url=url, auth=("opencode", password), timeout=20) as events:
                        with events.stream("GET", "/event") as stream:
                            stream.raise_for_status()
                            ready.set()
                            for line in stream.iter_lines():
                                if not line.startswith("data:"):
                                    continue
                                event = json.loads(line[5:])
                                props = event.get("properties", {})
                                if (
                                    event.get("type") == "message.part.delta"
                                    and props.get("sessionID") == session
                                ):
                                    return props.get("delta", "")
                    raise AssertionError("No text delta received")

                with ThreadPoolExecutor(max_workers=1) as pool:
                    streamed = pool.submit(first_delta)
                    assert ready.wait(10)
                    response = client.post(
                        "/session/" + session + "/prompt_async",
                        json={
                            "model": {"providerID": "qualification", "modelID": args.model},
                            "parts": [
                                {
                                    "type": "text",
                                    "text": "Write 500 numbered lines describing different colors. Do not use tools. Start with line 1.",
                                }
                            ],
                        },
                    )
                    response.raise_for_status()
                    assert streamed.result(timeout=30)
                    response = client.post("/session/" + session + "/abort")
                    response.raise_for_status()
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    messages = client.get("/session/" + session + "/message").json()
                    replies = [m for m in messages if m.get("info", {}).get("role") == "assistant"]
                    if replies and replies[-1]["info"].get("error", {}).get("name") == "MessageAbortedError":
                        break
                    time.sleep(0.1)
                else:
                    raise AssertionError("Real generation did not confirm cancellation")
                first = json.dumps(client.get("/session/" + session + "/message").json(), sort_keys=True)
                time.sleep(2)
                assert (
                    json.dumps(client.get("/session/" + session + "/message").json(), sort_keys=True) == first
                )
                client.delete("/session/" + session).raise_for_status()
                print("PASS: real streamed text, confirmed abort and no later output.", flush=True)
        finally:
            for process, *_ in _processes.values():
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            _processes.clear()


if __name__ == "__main__":
    run()

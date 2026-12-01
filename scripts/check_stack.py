"""Integration check against a NEW local Compose stack. Synthetic accounts/data only."""

import json
import os
import secrets
import ssl
import time
import uuid
from pathlib import Path
import httpx
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
BASE = os.getenv("LUMEN_TEST_ORIGIN", "https://localhost:18443")
CA = ROOT / ".runtime/server-ca.crt"
ENV = dotenv_values(ROOT / ".env")


def run():
    client = httpx.Client(
        base_url=BASE, verify=ssl.create_default_context(cafile=str(CA)), headers={"Origin": BASE}, timeout=30
    )
    assert not client.get("/api/status").json()["ready"], "Run only against a new local test installation."
    email = "stack-" + uuid.uuid4().hex + "@test.invalid"
    password = secrets.token_urlsafe(30)
    r = client.post(
        "/api/auth/setup",
        json={"token": ENV["LUMEN_SETUP_TOKEN"], "name": "Stack Test", "email": email, "password": password},
    )
    assert r.status_code == 200, r.status_code
    client.headers["X-Lumen-CSRF"] = r.json()["csrf"]
    d = client.post("/api/devices", json={"name": "Synthetic backup test"}).json()
    config = {
        "server": BASE,
        "device_id": d["id"],
        "token": d["token"],
        "backup_token": d["backup_token"],
        "ca_file": str(CA),
    }
    path = ROOT / ".runtime/stack-device.json"
    path.write_text(json.dumps(config))
    path.chmod(0o600)
    note = client.post(
        "/api/documents",
        json={
            "title": "Synthetischer Prüfbericht",
            "body": "Nur Testdaten: Keine persönlichen Dateien.",
        },
    ).json()
    assert "id" in note, note
    payload = {
        "prompt": "Dauerhafte Ausführung prüfen",
        "idempotency_key": "stack-" + uuid.uuid4().hex,
    }
    task = client.post("/api/tasks", json=payload).json()
    assert "id" in task, task
    assert client.post("/api/tasks", json=payload).json()["id"] == task["id"]
    for _ in range(40):
        status = client.get("/api/tasks/" + task["id"]).json()
        if status["state"] in ("completed", "failed"):
            break
        time.sleep(1)
    # A fresh stack has no model: the worker settles the task, it does not answer it.
    assert status["state"] in ("completed", "failed"), status
    print("PASS: HTTPS, setup, personal account, durable worker and deduplicated submission.")
    return client, config


if __name__ == "__main__":
    run()

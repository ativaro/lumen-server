"""Deployed HTTPS/MCP/queue/artifact check using a disposable account only."""

import asyncio
from datetime import date
import json
import os
from pathlib import Path
import ssl
import subprocess
import time
import tempfile
import sys
from uuid import uuid4
import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://localhost:18443"
CA = ssl.create_default_context(cafile=str(ROOT / ".runtime/server-ca.crt"))


def container(code):
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "api", "python", "-c", code],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout


def run():
    fixture = json.loads(
        container("""
import json,secrets
from uuid import uuid4
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
from server.db import connection
u=create_user('workflow-'+uuid4().hex+'@test.invalid','Workflow check',secrets.token_urlsafe(32))
with connection() as db: token,csrf=new_session(db,u['id'])
print(json.dumps(dict(user=str(u['id']),workspace=str(u['workspace_id']),token=token,csrf=csrf)))
""")
    )
    user = fixture["user"]
    try:
        with httpx.Client(
            base_url=BASE,
            verify=CA,
            headers={"Origin": BASE, "X-Lumen-CSRF": fixture["csrf"]},
            cookies={"lumen_session": fixture["token"]},
            timeout=30,
        ) as client:
            if sample := os.getenv("LUMEN_CHECK_SPEECH_SAMPLE"):
                # Explicit qualification also opts in to the fixed public model download.
                container(
                    f"from server.db import connection\nwith connection() as db: db.execute('UPDATE users SET admin=true WHERE id=%s', ({user!r},))"
                )
                setup = client.post("/api/speech/setup", json={}, timeout=650)
                setup.raise_for_status()
                assert setup.json()["ready"]
                dictated = client.post(
                    "/api/speech/dictate",
                    params={"workspace": fixture["workspace"]},
                    content=Path(sample).read_bytes(),
                    headers={"Content-Type": "audio/wav"},
                    timeout=140,
                )
                dictated.raise_for_status()
                assert "country" in dictated.json()["text"].lower() and "[00:" not in dictated.json()["text"]
                assert client.get("/api/files", params={"workspace": fixture["workspace"]}).json() == []
                print("PASS: deployed ephemeral dictation, no recording or task retained.")
                upload = client.post(
                    "/api/files",
                    data={"workspace": fixture["workspace"]},
                    files={"file": ("public-speech-fixture.wav", Path(sample).read_bytes(), "audio/wav")},
                )
                upload.raise_for_status()
                recording = upload.json()
                speech = client.post(
                    "/api/media/transcribe",
                    json={
                        "workspace_id": fixture["workspace"],
                        "file_id": recording["id"],
                        "language": "en",
                        "idempotency_key": str(uuid4()),
                    },
                )
                speech.raise_for_status()
                for _ in range(180):
                    spoken = client.get("/api/tasks/" + speech.json()["id"]).json()
                    if spoken["state"] in ("completed", "failed", "interrupted"):
                        break
                    time.sleep(0.5)
                assert spoken["state"] == "completed", spoken.get("error")
                assert "country" in spoken["result"].lower()
                assert client.get("/api/files/" + spoken["artifact_id"] + "/content").text == spoken["result"]
                print("PASS: deployed CPU recognition, explicit model setup, queue and timestamped artifact.")
            if os.getenv("LUMEN_CHECK_VOICE") == "1":
                container(
                    f"from server.db import connection\nwith connection() as db: db.execute('UPDATE users SET admin=true WHERE id=%s', ({user!r},))"
                )
                voice_setup = client.post("/api/voice/setup", json={}, timeout=1300)
                voice_setup.raise_for_status()
                assert voice_setup.json()["ready"]
                voice_key = str(uuid4())
                voice_job = client.post(
                    "/api/media/speak",
                    json={
                        "workspace_id": fixture["workspace"],
                        "text": "Guten Morgen. Deine Sicherung wurde erfolgreich abgeschlossen.",
                        "language": "de",
                        "idempotency_key": voice_key,
                    },
                )
                voice_job.raise_for_status()
                for _ in range(240):
                    spoken = client.get("/api/tasks/" + voice_job.json()["id"]).json()
                    if spoken["state"] in ("completed", "failed", "interrupted"):
                        break
                    time.sleep(0.5)
                assert spoken["state"] == "completed", spoken.get("error")
                audio = client.get("/api/files/" + spoken["artifact_id"] + "/content")
                audio.raise_for_status()
                import io
                import wave

                with wave.open(io.BytesIO(audio.content)) as wav:
                    assert wav.getframerate() == 24000 and wav.getnframes() > 24000
                print(
                    "PASS: deployed native local TTS, administrator model setup, real worker and WAV artifact."
                )
            paired = client.post("/api/devices", json={"name": "Synthetic MCP client"}).json()
            payload = dict(
                workspace_id=fixture["workspace"],
                prompt="Synthetic persistent report",
                kind="summary",
                idempotency_key=str(uuid4()),
            )
            created = client.post("/api/tasks", json=payload)
            created.raise_for_status()
            identity = created.json()["id"]
            for _ in range(40):
                task = client.get("/api/tasks/" + identity).json()
                if task["state"] in ("completed", "failed", "interrupted"):
                    break
                time.sleep(0.5)
            assert task["state"] == "completed", task["state"]
            artifact = client.get("/api/files/" + task["artifact_id"] + "/content")
            assert artifact.is_success and artifact.content.decode() == task["result"]
            opened = client.post(
                "/api/devices/" + paired["id"] + "/open-artifact", json={"file_id": task["artifact_id"]}
            )
            opened.raise_for_status()
            sys.path.insert(0, str(ROOT / "desktop"))
            import lumen_connect as native
            from unittest.mock import patch

            with tempfile.TemporaryDirectory() as directory, patch.object(native, "ROOT", Path(directory)):
                config = {
                    "server": BASE,
                    "token": paired["token"],
                    "ca_file": str(ROOT / ".runtime/server-ca.crt"),
                }
                action = native.request(config, "/bridge/actions/" + opened.json()["id"])
                received = native.receive_artifact(config, action)
                assert Path(received["path"]).read_bytes() == artifact.content
                native.request(
                    config,
                    "/bridge/actions/" + action["id"],
                    {"state": "completed", "revision": received["revision"]},
                )
            changed = client.post(
                "/api/tasks/" + identity + "/proposals",
                json={"title": "Synthetic preference", "body": "Only synthetic memory."},
            )
            changed.raise_for_status()
            change = changed.json()
            assert client.post("/api/proposals/" + change["id"] + "/approve", json={}).status_code == 200
            with tempfile.TemporaryDirectory() as directory, patch.object(native, "ROOT", Path(directory)):
                receipt = native.synchronize(config)
                assert receipt["memories"] == 1
                connection = native.request(config, "/bridge/connection")
                assert connection["memory"]["memory_synced_count"] == 1
                assert connection["memory"]["memory_synced_at"]
            with client.stream(
                "GET", "/api/events/stream", params={"workspace": fixture["workspace"]}
            ) as stream:
                assert stream.status_code == 200
                assert any(line.startswith("id: ") for line in stream.iter_lines())

            reader_file = client.post(
                "/api/files",
                data={"workspace": fixture["workspace"]},
                files={
                    "file": (
                        "reader-fixture.pdf",
                        (ROOT / "tests/fixtures/reader.pdf").read_bytes(),
                        "application/pdf",
                    )
                },
            )
            reader_file.raise_for_status()
            mark = client.post(
                "/api/files/" + reader_file.json()["id"] + "/marks",
                json={
                    "id": str(uuid4()),
                    "page": 1,
                    "quote": "Hello Lumen PDF",
                    "note": "Synthetic reader check",
                },
            )
            mark.raise_for_status()

            async def mcp_check():
                async with httpx2.AsyncClient(
                    verify=CA, headers={"Authorization": "Bearer " + paired["token"]}
                ) as transport:
                    async with streamable_http_client(BASE + "/mcp/", http_client=transport) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            names = [t.name for t in (await session.list_tools()).tools]
                            excerpts = await session.call_tool(
                                "lumen_reader_marks", {"file_id": reader_file.json()["id"]}
                            )
                            assert not excerpts.is_error
                            assert "Synthetic reader check" in str(excerpts)
                            assert "lumen_server_cancel" in names and "lumen_server_routine_preview" in names
                            result = await session.call_tool("lumen_server_task", {"task_id": identity})
                            assert not result.is_error
                            result = await session.call_tool("lumen_server_cancel", {"task_id": identity})
                            assert not result.is_error
                            result = await session.call_tool(
                                "lumen_server_routine_preview", {"name": "Read-only preview"}
                            )
                            assert not result.is_error
                            created = await session.call_tool(
                                "lumen_server_routine_create", {"name": "Synthetic MCP routine"}
                            )
                            assert not created.is_error

                            def payload(result):
                                return result.structured_content or json.loads(
                                    next(part.text for part in result.content if part.type == "text")
                                )

                            if os.getenv("LUMEN_CHECK_VOICE") == "1":
                                spoken_replay = await session.call_tool(
                                    "lumen_speak",
                                    {
                                        "request_id": voice_key,
                                        "text": "Guten Morgen. Deine Sicherung wurde erfolgreich abgeschlossen.",
                                        "language": "de",
                                    },
                                )
                                assert (
                                    not spoken_replay.is_error
                                    and payload(spoken_replay)["id"] == voice_job.json()["id"]
                                )
                                print(
                                    "PASS: real pinned MCP client reuses the completed speech task without duplicate audio."
                                )
                            denied = await session.call_tool("lumen_household_entries", {})
                            assert denied.is_error, "Household must be separately granted"
                            client.put(
                                "/api/devices/" + paired["id"] + "/permissions",
                                json={
                                    "capabilities": [
                                        "backup",
                                        "tasks",
                                        "artifacts",
                                        "memory",
                                        "notifications",
                                        "desktop",
                                        "household",
                                    ]
                                },
                            ).raise_for_status()
                            household_id = str(uuid4())
                            household = await session.call_tool(
                                "lumen_household_save",
                                {
                                    "entry": {
                                        "id": household_id,
                                        "title": "Synthetic household contract",
                                        "due": date.today().isoformat(),
                                        "file_ids": [reader_file.json()["id"]],
                                    }
                                },
                            )
                            assert not household.is_error and payload(household)["revision"] == 1
                            household_list = await session.call_tool("lumen_household_entries", {})
                            assert not household_list.is_error and household_id in str(household_list)
                            deadline_job = await session.call_tool(
                                "lumen_server_submit",
                                {
                                    "prompt": "Synthetic household deadline check",
                                    "kind": "household_check",
                                    "idempotency_key": str(uuid4()),
                                },
                            )
                            assert not deadline_job.is_error
                            for _ in range(40):
                                deadline_result = client.get(
                                    "/api/tasks/" + payload(deadline_job)["id"]
                                ).json()
                                if deadline_result["state"] in (
                                    "completed",
                                    "failed",
                                    "cancelled",
                                    "interrupted",
                                ):
                                    break
                                await asyncio.sleep(0.25)
                            assert deadline_result["state"] == "completed", deadline_result.get("error")
                            assert "Synthetic household contract" in deadline_result["result"]
                            print(
                                "PASS: deployed household MCP opt-in, saved contract/receipt and real queued deadline check."
                            )
                            project = await session.call_tool("lumen_server_project", {})
                            assert not project.is_error and any(
                                t["id"] == identity for t in payload(project)["tasks"]
                            )
                            translation = await session.call_tool(
                                "lumen_server_translate",
                                {
                                    "text": "Synthetic text",
                                    "mode": "correct",
                                    "idempotency_key": str(uuid4()),
                                },
                            )
                            assert (
                                not translation.is_error and payload(translation)["kind"] == "text_transform"
                            )
                            stopped = await session.call_tool(
                                "lumen_server_cancel", {"task_id": payload(translation)["id"]}
                            )
                            assert not stopped.is_error
                            routine = payload(created)
                            assert routine["enabled"] is False
                            edited = await session.call_tool(
                                "lumen_server_routine_edit",
                                {
                                    "routine_id": routine["id"],
                                    "revision": routine["revision"],
                                    "name": "Edited synthetic routine",
                                },
                            )
                            assert (
                                not edited.is_error and payload(edited)["revision"] == routine["revision"] + 1
                            )
                            history = await session.call_tool(
                                "lumen_server_routine_history", {"routine_id": routine["id"]}
                            )
                            assert not history.is_error and payload(history)["runs"] == []

            asyncio.run(mcp_check())
            print(
                "PASS: deployed HTTPS, real queue worker, artifact bytes, approved memory, SSE, native artifact transfer and pinned MCP client."
            )
    finally:
        # Exact synthetic owner only. Remove generated blobs after collecting their IDs.
        container(f"""
from uuid import UUID
from server.db import connection
from server.files import storage
u=UUID({user!r})
with connection() as db:
 assert db.execute("SELECT 1 FROM users WHERE id=%s AND email LIKE 'workflow-%%@test.invalid'",(u,)).fetchone()
 files=db.execute('SELECT id FROM files WHERE author_id=%s',(u,)).fetchall()
 db.execute('DELETE FROM desktop_actions WHERE user_id=%s',(u,))
 db.execute('DELETE FROM proposals WHERE author_id=%s',(u,))
 db.execute('DELETE FROM notifications WHERE user_id=%s',(u,))
 db.execute('DELETE FROM outbox WHERE task_id IN(SELECT id FROM tasks WHERE actor_id=%s)',(u,))
 db.execute('DELETE FROM documents WHERE author_id=%s',(u,))
 db.execute('DELETE FROM tasks WHERE actor_id=%s',(u,))
 db.execute('DELETE FROM household WHERE workspace_id IN(SELECT id FROM workspaces WHERE owner_id=%s)',(u,))
 db.execute('DELETE FROM files WHERE author_id=%s',(u,))
 db.execute('DELETE FROM events WHERE workspace_id IN(SELECT id FROM workspaces WHERE owner_id=%s)',(u,))
 db.execute('DELETE FROM routines WHERE user_id=%s',(u,))
 db.execute('DELETE FROM devices WHERE user_id=%s',(u,))
 db.execute('DELETE FROM memberships WHERE user_id=%s',(u,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%s',(u,))
 db.execute('DELETE FROM sessions WHERE user_id=%s',(u,))
 db.execute('DELETE FROM users WHERE id=%s',(u,))
for row in files:(storage()/str(row['id'])).unlink(missing_ok=True)
""")


if __name__ == "__main__":
    run()

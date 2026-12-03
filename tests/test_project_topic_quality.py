"""Optional real-model content check with synthetic notes and the native publisher.

Point LUMEN_QA_OPENCODE_URL at a private loopback OpenCode test server and select
a model with LUMEN_QA_OPENCODE_MODEL. The model chooses its own Lumen tool calls.
LUMEN_QA_VOICE_DIR selects real pinned speech weights and llama-tts for the podcast.
"""

import json
import os
from pathlib import Path
from urllib.parse import urlparse

import httpx
from uuid import UUID

import pytest

from native_worker import execute
from test_auth import account
from test_project_collections import create
from test_project_outputs import start
from test_rust_api import auth
from test_taskexec_audio import media as media


CASES = [
    (
        "report",
        "Stadtarchiv",
        "Die Randnotiz ist mit grüner Tinte geschrieben. Die Urheberschaft bleibt ungeklärt.",
        ("tinte", "ungeklärt"),
    ),
    (
        "report",
        "Leistungstest",
        "Im Test sank die Ladezeit von 840 ms auf 210 ms. Beide Messungen nutzten denselben Datensatz.",
        ("840", "210"),
    ),
    (
        "scenario",
        "Theaterprobe",
        "Die Regie bevorzugt eine stille Eröffnung. Für den zweiten Akt ist der Schluss noch offen. Es gibt keine Zeitmessung.",
        ("zeit",),
    ),
    (
        "podcast",
        "Feldtagebuch",
        "An der Nordwand nisten Mauersegler. Nach dem Rückbau wurden ihre Nistplätze im Innenhof ersetzt. Eine spätere Belegung ist noch ungeklärt.",
        ("mauersegler", "innenhof"),
    ),
    (
        "mindmap",
        "Papierwerkstatt",
        "Bei der Papierherstellung werden Fasern im Wasser verteilt. Das Sieb hält die Fasern zurück. Die Presse entfernt überschüssiges Wasser.",
        ("fasern", "wasser"),
    ),
    (
        "comparison",
        "Stadtgarten",
        "Im ersten Wegeplan ist das Nordtor während der Bauzeit offen.",
        ("nordtor", "offen", "geschlossen"),
    ),
    (
        "research",
        "Beispieldomains",
        "Für die Dokumentation sollen öffentliche Beispieldomains geprüft werden.",
        ("example",),
    ),
]


@pytest.mark.skipif(
    not (os.getenv("LUMEN_QA_OPENCODE_MODEL") and os.getenv("LUMEN_QA_OPENCODE_URL")),
    reason="opt-in real model",
)
@pytest.mark.parametrize("fmt,title,body,markers", CASES, ids=[c[1] for c in CASES])
def test_source_drives_output(fmt, title, body, markers, rust_server, media, monkeypatch, tmp_path):
    owner, _ = account()
    project = create(owner, title)
    note = owner.post("/api/documents", json={"title": title, "body": body, "ai_allowed": True}).json()
    project = owner.post(
        "/api/project-collections/" + project["id"] + "/links",
        json={"revision": project["revision"], "kind": "note", "resource_id": note["id"]},
    ).json()
    sources = [{"kind": "note", "id": note["id"], "revision": note["revision"]}]
    question = "Werte die freigegebenen Projektquellen auf Deutsch aus."
    if fmt == "comparison":
        change = owner.post(
            "/api/documents",
            json={
                "title": "Nachtrag zum Wegeplan",
                "body": "Laut Nachtrag bleibt das Nordtor während der Bauzeit geschlossen. Das Südtor bleibt zugänglich.",
                "ai_allowed": True,
            },
        ).json()
        project = owner.post(
            "/api/project-collections/" + project["id"] + "/links",
            json={"revision": project["revision"], "kind": "note", "resource_id": change["id"]},
        ).json()
        sources.append({"kind": "note", "id": change["id"], "revision": change["revision"]})
        question = "Vergleiche beide Planstände. Was gilt für den Zugang während der Bauzeit?"
    if fmt == "research":
        question = "Wofür sind example.org und example.com laut IANA vorgesehen?"
    short = fmt == "podcast" and bool(os.getenv("LUMEN_QA_VOICE_DIR"))
    task = start(
        rust_server,
        owner,
        project,
        note,
        fmt,
        length="short" if short else "standard",
        question=question,
        sources=sources,
    )
    if fmt == "podcast" and (engine_dir := os.getenv("LUMEN_QA_VOICE_DIR")):
        voice_dir = Path(engine_dir)
        monkeypatch.delenv("LUMEN_TEST_MEDIA_MODELS")
        monkeypatch.setenv("LUMEN_TTS_BIN", str(voice_dir / "llama-tts"))
        for model in voice_dir.glob("*.gguf"):
            target = media / "voice-models" / model.name
            target.unlink(missing_ok=True)
            os.link(model, target)
    base = os.environ["LUMEN_QA_OPENCODE_URL"]
    assert urlparse(base).hostname in {"localhost", "127.0.0.1", "::1"}
    provider, model = os.environ["LUMEN_QA_OPENCODE_MODEL"].split("/", 1)

    def respond(run, context, *args):
        # This opt-in test owns its loopback engine. Give the engine only the
        # listener for this synthetic task and disconnect it when the session ends.
        native = run["_native"]
        assert urlparse(native["url"]).hostname in {"127.0.0.1", "::1"}
        current = api.get("/mcp").raise_for_status().json()
        assert "lumen" not in current, "The isolated test directory already has a Lumen connection"
        registration = api.post("/mcp", json={"name": "lumen", "config": {
            "type": "remote", "url": native["url"], "enabled": True, "oauth": False,
            "headers": {"Authorization": "Bearer " + native["token"]},
        }})
        registration.raise_for_status()
        path = None
        try:
            session = api.post("/session", json={"title": "Lumen QA " + title})
            session.raise_for_status()
            path = "/session/" + session.json()["id"]
            response = api.post(path + "/message", json={
                "model": {"providerID": provider, "modelID": model},
                "system": run["_system"],
                "parts": [{"type":"text","text":run["prompt"] + "\n\n" + context}],
            })
            response.raise_for_status()
            message = response.json()
            assert not message["info"].get("error")
            return "\n".join(p["text"] for p in message["parts"] if p.get("type") == "text")
        finally:
            if path:
                api.delete(path).raise_for_status()
            api.post("/mcp/lumen/disconnect").raise_for_status()

    auth_pair = (
        ("opencode", os.environ["OPENCODE_SERVER_PASSWORD"])
        if os.getenv("OPENCODE_SERVER_PASSWORD")
        else None
    )
    with httpx.Client(base_url=base, timeout=140, trust_env=False, auth=auth_pair, params={"directory": str(tmp_path)}) as api:
        monkeypatch.setattr("native_worker.respond", respond)
        execute(UUID(task["id"]))
    status = rust_server.get("/api/tasks/" + task["id"], headers=auth(owner)).json()
    assert status["state"] == "completed", status.get("error")
    result = rust_server.get(
        f"/api/project-collections/{project['id']}/outputs/{task['id']}", headers=auth(owner)
    ).json()["document"]
    content = result["content"]
    rendered = json.dumps(content, ensure_ascii=False).lower()
    assert all(marker in rendered for marker in markers), rendered
    if fmt == "report":
        assert all(f["quote"] and f["quote"] in body for f in content["facts"])
    if fmt == "comparison":
        used = {i for r in content["rows"] for i in r["sources"]}
        assert {result["citations"][i - 1]["id"] for i in used} == {s["id"] for s in sources}
    if fmt == "research":
        used = {i for r in content["sections"] for i in r["sources"]}
        assert any(result["citations"][i - 1]["kind"] == "web" for i in used)
    if fmt == "scenario":
        assert content["parameters"] == [] and content["terms"] == []
    if fmt == "podcast":
        assert (
            len(content["sections"]) >= (2 if short else 4)
            and len({s["heading"] for s in content["sections"]}) == 2
        )
    if fmt == "mindmap":
        assert any(n["parent"] for n in content["nodes"])
    if directory := os.getenv("LUMEN_QA_OUTPUT_DIR"):
        if fmt == "podcast" and os.getenv("LUMEN_QA_VOICE_DIR"):
            wav = rust_server.get(
                f"/api/project-collections/{project['id']}/outputs/{task['id']}/content?preview=true",
                headers=auth(owner),
            )
            assert wav.headers["content-type"] == "audio/wav" and len(wav.content) > 48000
            (Path(directory) / (title + ".wav")).write_bytes(wav.content)
        (Path(directory) / (title + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2))

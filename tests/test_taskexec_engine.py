"""Payload contract of the native engine orchestration (`rust/src/taskexec_engine.rs`).

The Rust unit tests build the same payloads from `tests/fixtures/taskexec/payloads.json` and
compare them with the values captured here from the Python body. While `server/engine.py` still
serves `lumen.execute`, this file proves the capture is current; `LUMEN_TASKEXEC_CAPTURE=1`
rewrites the captured files after an intended contract change.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import UUID

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "server/engine_contract.json"
PAYLOADS = ROOT / "tests/fixtures/taskexec/payloads.json"
ACTIVITY = ROOT / "tests/fixtures/taskexec/activity.json"
MESSAGES = [
    {"info": {"role": "user", "id": "u"}, "parts": [{"type": "tool", "id": "x", "tool": "skill", "state": {"status": "completed"}}]},
    {"info": {"role": "assistant", "id": "msg_\u00e4", "tokens": {"input": 3, "output": 1}}, "parts": [
        {"type": "text", "text": "private"},
        {"type": "tool", "id": "p1", "tool": "skill", "state": {"status": "completed", "input": {"name": "lumen-notes"}}},
        {"type": "tool", "callID": "c2", "tool": "m_0123456789ab_search.items", "state": {"status": "running"}},
        {"type": "tool", "id": "p3", "tool": "lumen_notes_read", "state": {"status": "completed"}},
        {"type": "tool", "id": "p4", "tool": "m_0123456789AB_upper", "state": {"status": "error"}},
        {"type": "tool", "id": "p1", "tool": "skill", "state": {"status": "unknown"}}]},
    {"info": {"role": "assistant"}, "parts": [{"type": "tool", "tool": "skill", "state": {"status": "pending"}}]},
]
NOW = datetime(2026, 11, 13, 9, 30, 15, 250000, tzinfo=timezone.utc)
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
STYLE = {"preset": "companion", "name": "  Miél​ ", "user_name": "Åsa 東", "address": "sie", "humor": "none"}
CASES = [
    dict(name="plain", task=dict(prompt="Fasse zusammen."), context="Quelle A"),
    dict(name="persona", task=dict(prompt="Hallo", persona_choice="kate"), context="", profile=STYLE),
    dict(name="stored-style", task=dict(prompt="Hallo", model="other/model-x"), context="K", profile=STYLE),
    dict(name="native", task=dict(prompt="Suche die Datei."), context="Kontext", native=dict(learning=False, remote_mcp={})),
    dict(name="native-remote-routine", task=dict(prompt="Prüfe.", routine_id="r"), context="",
         native=dict(learning=False, remote_mcp={"m_0123456789ab": {}})),
    dict(name="learning", task=dict(prompt="Load the skill.", _memory_learning=True), context="",
         native=dict(learning=True, remote_mcp={}), profile=STYLE),
    dict(name="service", task=dict(prompt="Sende es.", _service_protocol="Protocol v1\nOperations: none"), context="Verlauf"),
    dict(name="service-watch", task=dict(prompt="Beobachte.", _service_protocol="P", _service_schema=SCHEMA,
                                         watch_snapshot={"id": 1}, routine_id="r"), context="{}"),
    dict(name="structured", task=dict(prompt="Extrahiere.", _structured_schema=SCHEMA, routine_id="r"), context="Text"),
    dict(name="routine", task=dict(prompt="Prüfe Fristen.", routine_id="r"), context="Quelle"),
    dict(name="watch", task=dict(prompt="Beobachte.", routine_id="r", watch_snapshot={"id": 1}), context="{}"),
    dict(name="project-run", task=dict(prompt="Arbeite.", routine_id="r", project_run=True), context=""),
]


def contract():
    from server import findings, memory_agent, project_watch, service_tasks
    return dict(
        decision_schema=service_tasks.Decision.model_json_schema(),
        findings_schema=findings.Evaluation.model_json_schema(),
        watch_schema=project_watch.Evaluation.model_json_schema(),
        watch_instruction=project_watch.instruction(),
        watch_instruction_preparing=project_watch.instruction(preparing=True),
        watch_review_schema=project_watch.ChangeReview.model_json_schema(),
        learning_prompt=memory_agent.PROMPT,
        learning_tools=memory_agent.TOOLS,
    )


def payload(monkeypatch, case):
    from server import engine, engine_transport, findings
    sent = []

    class Rows:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class Db:
        def execute(self, *_):
            return Rows({"profile": case["profile"]} if "profile" in case else None)

    @contextmanager
    def connection(*_):
        yield Db()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    def response(url, password, body, check, **options):
        sent.append(json.loads(json.dumps(body)))
        return {"info": {"role": "assistant", "structured": {}}, "parts": [{"type": "text", "text": "ok"}]}

    monkeypatch.setattr(engine, "connection", connection)
    monkeypatch.setattr(engine, "load_config", lambda user: {"provider": "fixture", "model": "fixture/one", "api_key": "k"})
    monkeypatch.setattr(engine, "engine", lambda user, **_: ("http://engine", "secret"))
    monkeypatch.setattr(engine_transport, "response", response)
    monkeypatch.setattr(findings, "datetime", Clock)
    task = dict(id=UUID(int=1), actor_id=UUID(int=2), title="Fixture", **case["task"])
    if case.get("native"):
        task["_native"] = dict(case["native"], id="fixture")
    engine._respond(task, case["context"], lambda: None, None, lambda phase: None)
    return sent[0]


def test_engine_contract_file_is_the_python_contract():
    value = contract()
    if os.getenv("LUMEN_TASKEXEC_CAPTURE") == "1":
        CONTRACT.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n")
    assert json.loads(CONTRACT.read_text()) == value


def test_captured_payloads_are_the_python_payloads(monkeypatch):
    rows = []
    for case in CASES:
        with monkeypatch.context() as patch:
            rows.append(dict(case, now=NOW.isoformat(), payload=payload(patch, case)))
    if os.getenv("LUMEN_TASKEXEC_CAPTURE") == "1":
        PAYLOADS.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n")
    assert json.loads(PAYLOADS.read_text()) == rows


def test_captured_activity_is_the_python_projection():
    from server import engine
    value = dict(messages=MESSAGES, activity=engine.native_activity(MESSAGES))
    if os.getenv("LUMEN_TASKEXEC_CAPTURE") == "1":
        ACTIVITY.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n")
    assert json.loads(ACTIVITY.read_text()) == value and len(value["activity"]) == 3


@pytest.mark.parametrize("name", ["plain", "native", "learning", "service", "routine", "watch"])
def test_capture_covers_each_run_shape(name):
    assert name in {row["name"] for row in json.loads(PAYLOADS.read_text())}

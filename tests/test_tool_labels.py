"""One word for a tool, from one place: `label` in `server/tool_contract.json` (German; the English is in
`web/src/en.json` like every text of the program). The server says it with the steps of a run, the held changes and the
engine's messages; the web, the iPhone and the desktop show it and keep no table of their own."""
import json
import re
from pathlib import Path
from uuid import uuid4

from database import connection
from psycopg.types.json import Jsonb
from test_auth import account
from test_taskexec_tools import call, value

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "server/tool_contract.json").read_text(encoding="utf-8"))["tools"]
ENGLISH = json.loads((ROOT / "web/src/en.json").read_text(encoding="utf-8"))
PHONE = {"User-Agent": "LumenMobile/53 CFNetwork/1600 Darwin/25.0", "Accept-Language": "en-GB,en;q=0.9"}


def test_every_tool_has_a_label_in_both_languages_and_no_two_share_one():
    assert len(CONTRACT) > 100
    seen = {}
    for name, spec in CONTRACT.items():
        label = spec.get("label")
        assert isinstance(label, str) and label.strip() and "lumen_" not in label, name
        assert label not in seen, f"{name} and {seen.get(label)} are both called {label}"
        seen[label] = name
        assert ENGLISH.get(label, label) != label, f"{name}: no English text for {label}"
        assert "„" not in ENGLISH[label], name


def test_nothing_the_web_shows_keeps_a_table_of_tool_names():
    """The web shows what the server says a tool is called (`label`): no source of the web names more than the few tools whose
    fields it explains (`acts.tsx`)."""
    for path in sorted((ROOT / "web/src").glob("*.ts*")):
        text = path.read_text(encoding="utf-8")
        named = {name for name in CONTRACT if re.search(rf'\b{name}\b', text)}
        assert len(named) <= 8, f"{path.name} names {len(named)} tools: a table of names is back"
        assert "toolNamed" not in text and "toolLabel" not in text, path.name
    for source in ("tool-activity.tsx", "code-chat.tsx"):
        assert "lumen_" not in (ROOT / "web/src" / source).read_text(encoding="utf-8"), source


def test_the_steps_of_a_run_say_what_the_person_calls_each_tool(monkeypatch, tmp_path):
    import native_worker as task_execution

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    task = client.post("/api/tasks", json=dict(prompt="Welche Projekte habe ich?", idempotency_key=str(uuid4()))).json()

    def respond(t, context, check, *args):
        value(call(t["_native"], "lumen_projects_list", {}, 2))
        value(call(t["_native"], "lumen_notes_search", {}, 3))
        return "Fertig."

    monkeypatch.setattr(task_execution, "respond", respond)
    task_execution.execute(task["id"])
    rows = client.get(f"/api/tasks/{task['id']}/tools").json()
    assert {row["name"]: row["label"] for row in rows} == {
        "lumen_projects_list": "Projekte suchen",  # one of the 53 that had no name on the web page
        "lumen_notes_search": "Notizen und Projekte suchen"}
    # The app reads it in the language of the device; the web says it in its own with the same text.
    english = client.get(f"/api/tasks/{task['id']}/tools", headers=PHONE).json()
    assert {row["label"] for row in english} == {"Search projects", "Search notes and projects"}
    assert all("lumen_" not in json.dumps(row.get("label")) for row in rows + english)


def test_a_held_change_says_what_the_person_calls_its_tool_and_the_stored_step_stays():
    client, user = account()
    held = uuid4()
    step = dict(kind="tool", tool="lumen_notes_create", arguments=dict(title="Haus", body="x"), back="note")
    with connection() as db:
        db.execute("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state) VALUES(%s,%s,'tool','notes','Änderung von Lumen',%s,%s,true,'declined')",
                   (held, user["id"], Jsonb([]), Jsonb(step)))
    german = {row["id"]: row for row in client.get("/api/acts").json()}
    assert german[str(held)]["label"] == "Notiz anlegen"
    assert german[str(held)]["title"] == "Änderung von Lumen" and german[str(held)]["step"] == step
    english = {row["id"]: row for row in client.get("/api/acts", headers=PHONE).json()}
    assert english[str(held)]["label"] == "Create note"
    # A step stored for a tool this program no longer has says no name: the card keeps the title it was stored with.
    gone = uuid4()
    with connection() as db:
        db.execute("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state) VALUES(%s,%s,'tool','notes','Änderung von Lumen',%s,%s,true,'declined')",
                   (gone, user["id"], Jsonb([]), Jsonb(dict(kind="tool", tool="lumen_gone_since", arguments={}))))
    rows = {row["id"]: row for row in client.get("/api/acts").json()}
    assert "label" not in rows[str(gone)] and rows[str(gone)]["title"] == "Änderung von Lumen"
    # Said in her bell too: a step of such a tool, decided now, keeps the title it was stored with there as well.
    waiting = uuid4()
    with connection() as db:
        db.execute("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state) VALUES(%s,%s,'tool','notes','Änderung von Lumen',%s,%s,true,'proposed')",
                   (waiting, user["id"], Jsonb([]), Jsonb(dict(kind="tool", tool="lumen_gone_since", arguments={}))))
    assert client.post(f"/api/acts/{waiting}/decision", json=dict(allow=False)).status_code == 200
    with connection() as db:
        told = db.execute("SELECT title FROM notifications WHERE user_id=%s AND source_key=%s", (user["id"], f"act:{waiting}")).fetchone()
    assert told["title"] == "Änderung von Lumen"

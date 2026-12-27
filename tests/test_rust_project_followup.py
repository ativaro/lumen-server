"""Project followups retain the bounded source inventory through native admission."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from database import connection
from test_desktop_project_chat import environment
from test_project_chat import setup, start, raw
from test_project_chat_file_updates import add_file, finish, updates
from test_rust_api import auth, rust_server as rust_server


def follow(native, client, parent, **changes):
    return native.post(
        "/api/tasks",
        headers=auth(client),
        json={
            "prompt": "Continue the project.",
            "parent_id": parent["id"],
            "idempotency_key": str(uuid4()),
            **changes,
        },
    )


@pytest.mark.parametrize("desktop", [False, True])
def test_native_project_followup_replays_and_retains_source_boundary(rust_server, desktop):
    if desktop:
        owner, user, device, native, client, project, note = environment()
    else:
        client, user, project, note = setup()
    parent = start(client, project, sources=[{"id": note["id"], "kind": "note", "revision": 1}]).json()[
        "task"
    ]
    finish(parent)
    key = str(uuid4())
    first = follow(rust_server, client, parent, idempotency_key=key)
    assert first.status_code == 200, first.text
    child = first.json()
    assert child["project_context"]["id"] == project["id"]
    assert child["conversation_id"] == parent["conversation_id"]
    assert follow(rust_server, client, parent, idempotency_key=key).json()["id"] == child["id"]
    with connection() as db:
        scope = db.execute("SELECT * FROM project_chat_contexts WHERE task_id=%s", (child["id"],)).fetchone()
        assert scope["selected"] and [s["id"] for s in scope["sources"]] == [note["id"]]
    assert follow(rust_server, client, parent).status_code == 409


@pytest.mark.parametrize("selected", [False, True])
def test_native_followup_new_file_needs_explicit_choice(rust_server, selected):
    client, user, project, note = setup()
    parent = start(
        client, project, sources=[{"id": note["id"], "kind": "note", "revision": 1}] if selected else None
    ).json()["task"]
    finish(parent)
    added = add_file(client, user, project, "New source.txt")
    answer = follow(rust_server, client, parent)
    assert answer.status_code == 200, answer.text
    child = answer.json()
    with connection() as db:
        sources = db.execute(
            "SELECT sources FROM project_chat_contexts WHERE task_id=%s", (child["id"],)
        ).fetchone()["sources"]
        found = [s for s in sources if s["id"] == added["id"]]
        assert (not found) if selected else found[0]["request_only"]
    finish(child)
    accepted = follow(rust_server, client, child, attachments=[{**added, "mode": "reference"}])
    assert accepted.status_code == 200, accepted.text
    with connection() as db:
        sources = db.execute(
            "SELECT sources FROM project_chat_contexts WHERE task_id=%s", (accepted.json()["id"],)
        ).fetchone()["sources"]
        assert any(s["id"] == added["id"] and not s.get("request_only") for s in sources)
    finish(accepted.json())
    assert rust_server.get(updates(project, accepted.json()), headers=auth(client)).json() == {"files": []}


@pytest.mark.parametrize("attached", [False, True])
def test_native_project_followup_takes_a_changed_note_as_it_stands(rust_server, attached):
    client, user, project, note = setup()
    chosen = {"id": note["id"], "kind": "note", "revision": 1}
    parent = start(client, project, sources=[chosen]).json()["task"]
    finish(parent)
    with connection() as db:
        db.execute("UPDATE documents SET revision=revision+1 WHERE id=%s", (note["id"],))
    child = follow(rust_server, client, parent, attachments=[{**chosen, "mode": "reference"}] if attached else [])
    assert child.status_code == 200, child.text
    assert [row["revision"] for row in child.json()["attachments"]] == [2] * attached
    with connection() as db:
        scope = db.execute("SELECT * FROM project_chat_contexts WHERE task_id=%s", (child.json()["id"],)).fetchone()
    assert scope["selected"] and [(s["id"], s["revision"]) for s in scope["sources"]] == [(note["id"], 2)]


@pytest.mark.parametrize("change", ["copy", "outside", "revoked", "skip"])
def test_native_project_followup_rejects_scope_expansion(rust_server, change):
    client, user, project, note = setup()
    parent = start(client, project, sources=[{"id": note["id"], "kind": "note", "revision": 1}]).json()[
        "task"
    ]
    finish(parent)
    refs = []
    if change == "outside":
        other = client.post(
            "/api/documents", json={"title": "Outside", "body": "private", "ai_allowed": True}
        ).json()
        refs = [{"id": other["id"], "kind": "note", "revision": 1, "mode": "reference"}]
    elif change == "copy":
        refs = [{"id": note["id"], "kind": "note", "revision": 1, "mode": "copy"}]
    elif change == "skip":
        added = add_file(client, user, project, "Skip.txt")
        client.post(updates(project, parent), json={"files": [added], "action": "skip"}).raise_for_status()
        refs = [{**added, "mode": "reference"}]
    else:
        with connection() as db:
            db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (note["id"],))
    response = follow(rust_server, client, parent, attachments=refs)
    assert response.status_code in (403, 409), response.text
    with connection() as db:
        assert not db.execute("SELECT 1 FROM tasks WHERE parent_id=%s", (parent["id"],)).fetchone()


def test_native_project_followup_competing_writers(rust_server):
    client, user, project, note = setup()
    parent = start(client, project).json()["task"]
    finish(parent)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda _: follow(rust_server, client, parent), range(2)))
    assert sorted(r.status_code for r in answers) == [200, 409], [(r.status_code, r.text) for r in answers]
    assert (
        str(raw(next(r.json()["id"] for r in answers if r.status_code == 200))["parent_id"]) == parent["id"]
    )


def test_native_project_followup_mobile_requires_current_project_grant(rust_server):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants
    from test_project_collections import create

    owner, user, mobile, device = paired_mobile()
    project = create(owner)
    parent = start(owner, project).json()["task"]
    finish(parent)
    grants(owner, device, ["tasks"])
    assert follow(rust_server, mobile, parent).status_code == 403
    grants(owner, device, ["tasks", "projects"])
    result = follow(rust_server, mobile, parent)
    assert result.status_code == 200, result.text


def test_native_project_rerun_keeps_selected_sources(rust_server):
    from test_rust_task_rerun import restart

    client, user, project, note = setup()
    parent = start(client, project, sources=[{"id": note["id"], "kind": "note", "revision": 1}]).json()[
        "task"
    ]
    finish(parent)
    parent = client.get("/api/tasks/" + parent["id"]).json()
    answer = restart(rust_server, client, parent)
    assert answer.status_code == 200, answer.text
    child = answer.json()
    assert child["project_context"]["id"] == project["id"]
    with connection() as db:
        scope = db.execute("SELECT * FROM project_chat_contexts WHERE task_id=%s", (child["id"],)).fetchone()
        assert scope["selected"] and [s["id"] for s in scope["sources"]] == [note["id"]]


def test_native_project_followup_can_select_current_file_version(rust_server):
    client, user, project, note = setup()
    old = add_file(client, user, project, "Version.txt")
    project = client.get("/api/project-collections/" + project["id"]).json()["project"]
    parent = start(client, project, sources=[old]).json()["task"]
    finish(parent)
    original = client.get("/api/files/" + old["id"]).json()
    latest = client.post(
        "/api/files",
        files={"file": ("Version.txt", b"New version", "text/plain")},
        data={"replaces": old["id"], "expected_revision": original["revision"]},
    )
    assert latest.status_code == 200, latest.text
    new = latest.json()
    child = follow(
        rust_server,
        client,
        parent,
        attachments=[{"kind": "file", "id": new["id"], "revision": new["version"]}],
    )
    assert child.status_code == 200, child.text
    with connection() as db:
        sources = db.execute(
            "SELECT sources FROM project_chat_contexts WHERE task_id=%s", (child.json()["id"],)
        ).fetchone()["sources"]
        assert any(s["id"] == new["id"] for s in sources)
        assert not any(s["id"] == old["id"] for s in sources)

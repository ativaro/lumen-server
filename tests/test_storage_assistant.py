import json

import pytest
from server import storage_assistant as assistant
from server.db import connection
from test_auth import account


@pytest.fixture
def setup(monkeypatch, tmp_path, isolated_database):
    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    root = tmp_path / "nas"
    root.mkdir()
    (root / ".lumen-storage").write_text("test-volume")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv(
        "LUMEN_STORAGE_ROOTS",
        json.dumps({"nas": {"path": str(root), "marker": "test-volume", "title": "Family NAS"}}),
    )
    monkeypatch.setenv("LUMEN_STORAGE_S3_ORIGINS", "https://s3.example.invalid")
    monkeypatch.setattr(assistant.engine, "load_config", lambda _: {"model": "test/model"})
    return client, user, root


def test_real_tools_and_private_continuation(setup, monkeypatch):
    client, user, root = setup
    steps = iter(
        [
            {"action": "catalogue"},
            {"action": "inspect_root", "root": "nas"},
            {"action": "answer", "text": "Ist Family NAS dein Gerät?"},
            {
                "action": "answer",
                "text": "Hier ist der Vorschlag.",
                "proposal": {"kind": "filesystem", "name": "Mein NAS", "root": "nas", "purposes": ["data"]},
            },
        ]
    )
    contexts = []

    def respond(task, context, guard):
        guard()
        assert task["_ephemeral"]
        assert str(task["actor_id"]) == str(user["id"])
        contexts.append(json.loads(context))
        return json.dumps(next(steps))

    monkeypatch.setattr(assistant.engine, "respond", respond)
    before = sorted(p.name for p in root.iterdir())
    r = client.post("/api/storage/assistant/turn", json={"message": "Mein NAS suchen"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert [c["name"] for c in data["checks"]] == ["catalogue", "inspect_root"]
    assert data["checks"][1]["result"]["available"]
    assert not data["checks"][1]["result"]["dedicated"]
    assert str(root) not in r.text and "test-volume" not in r.text
    assert sorted(p.name for p in root.iterdir()) == before
    second = client.post(
        "/api/storage/assistant/turn", json={"message": "Ja, für Dateien", "token": data["token"]}
    )
    assert second.status_code == 200, second.text
    assert second.json()["proposal"]["root"] == "nas"
    assert any(h.get("text") == "Ist Family NAS dein Gerät?" for h in contexts[-1]["history"])
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks").fetchone()["n"] == 0
        assert (
            db.execute("SELECT count(*) n FROM storage_targets WHERE kind='filesystem'").fetchone()["n"] == 0
        )
    other, other_user = account()
    assert other.post("/api/storage/assistant/turn", json={"message": "Hi"}).status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (other_user["id"],))
    assert (
        other.post("/api/storage/assistant/turn", json={"message": "Hi", "token": data["token"]}).status_code
        == 400
    )
    assert (
        client.post("/api/storage/assistant/turn", json={"message": "Hi", "token": "forged"}).status_code
        == 400
    )


def test_unavailable_or_system_volume_cannot_be_proposed(setup, monkeypatch):
    client, _, root = setup
    calls = []

    def respond(task, context, guard):
        calls.append(json.loads(context))
        if len(calls) == 1:
            return json.dumps(
                {
                    "action": "answer",
                    "text": "Ready",
                    "proposal": {"kind": "filesystem", "name": "NAS", "root": "nas", "purposes": ["backup"]},
                }
            )
        return json.dumps({"action": "answer", "text": "Für Backups brauchst du ein separates Volume."})

    monkeypatch.setattr(assistant.engine, "respond", respond)
    r = client.post("/api/storage/assistant/turn", json={"message": "Backups"})
    assert r.status_code == 200 and r.json()["proposal"] is None
    assert calls[-1]["history"][-1]["name"] == "validate_proposal"
    (root / ".lumen-storage").unlink()
    assert assistant.inspect_root("nas")["available"] is False
    assert not (root / ".lumen-storage").exists()
    with pytest.raises(Exception):
        assistant.validate_proposal(assistant.Proposal(kind="filesystem", name="NAS", root="nas"))


def test_symlinks_and_unknown_roots_fail_closed(setup):
    _, _, root = setup
    marker = root / ".lumen-storage"
    marker.unlink()
    alternate = root / "other"
    alternate.write_text("test-volume")
    marker.symlink_to(alternate)
    assert assistant.inspect_root("nas")["available"] is False
    with pytest.raises(Exception):
        assistant.inspect_root("../../etc")
    with pytest.raises(ValueError):
        assistant.validate_proposal(assistant.Proposal(kind="s3", name="S3", endpoint="http://unapproved"))


def test_revocation_provider_failure_and_input_boundaries(setup, monkeypatch):
    client, user, _ = setup

    def respond(task, context, guard):
        with connection() as db:
            db.execute("UPDATE users SET admin=false WHERE id=%s", (user["id"],))
        return json.dumps({"action": "answer", "text": "Should not arrive"})

    monkeypatch.setattr(assistant.engine, "respond", respond)
    assert client.post("/api/storage/assistant/turn", json={"message": "Hi"}).status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    monkeypatch.setattr(assistant.engine, "load_config", lambda _: {})
    assert client.post("/api/storage/assistant/turn", json={"message": "Hi"}).status_code == 409
    assert client.post("/api/storage/assistant/turn", json={"message": " "}).status_code == 400
    assert (
        client.post(
            "/api/storage/assistant/turn", json={"message": "Hi", "access_key": "must-not-enter"}
        ).status_code
        == 422
    )
    monkeypatch.setattr(assistant.engine, "load_config", lambda _: {"model": "test/model"})

    def broken(*a):
        raise RuntimeError("secret-provider-error")

    monkeypatch.setattr(assistant.engine, "respond", broken)
    r = client.post("/api/storage/assistant/turn", json={"message": "Hi"})
    assert r.status_code == 502 and "secret-provider-error" not in r.text

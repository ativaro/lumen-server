"""The conversation of the desktop application sends a model, source references and a parent with the key.

Review 01.12.2026, Fund 1: the model of a task is checked in transactions of its own that open the request's
headers again; with the person's own key they must be admitted as well, or the task silently went out with the
device token and was not watched.
"""
from uuid import uuid4

from database import connection
from test_desktop_seat import bearer, pair, send, task
from test_rust_provider_models import configured, runtime as runtime  # noqa: F401  (fixture: a synthetic engine)


def finished(identity):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Antwort',lease_until=NULL WHERE id=%s", (identity,))


def test_a_task_with_model_attachments_and_parent_over_the_key_is_watched(runtime):
    owner, user = configured()
    desktop = pair(owner)
    key, token = bearer(desktop["seat_token"]), bearer(desktop["token"])
    note = owner.post("/api/documents", json=dict(kind="note", title="Quelle", body="Text", ai_allowed=True)).json()
    source = dict(id=note["id"], kind="note", revision=note["revision"], mode="reference")
    first = send(key, model="other/two", attachments=[source])
    assert first.status_code == 200, first.text
    row = task(first.json()["id"])
    assert row["watched"] is True and row["initiator_id"] == user["id"] and row["model"] == "other/two"
    assert row["attachments"], "the source reference is kept"
    finished(row["id"])
    follow = send(key, parent_id=str(row["id"]), model="other/two", attachments=[source])
    assert follow.status_code == 200, follow.text
    followed = task(follow.json()["id"])
    assert followed["watched"] is True and str(followed["parent_id"]) == str(row["id"])
    # The same request with the device token only is the same task, and nobody watches it.
    plain = send(token, model="other/two", attachments=[source])
    assert plain.status_code == 200, plain.text
    assert task(plain.json()["id"])["watched"] is False
    # A large selection as the desktop sends it: a context file posted with the device token, then referenced.
    # (The review feared `Reopen::Session(headers)` for large attachments; a device only sends references, which
    # are read without reopening, and a copy is refused before any reading.)
    context = token.post(f"/bridge/context-files/{uuid4()}", json=dict(name="Auswahl.md", text="Zeile\n" * 9000))
    assert context.status_code == 200, context.text
    large = dict(id=context.json()["id"], kind="file", revision=context.json()["version"], mode="reference")
    over_key = send(key, model="other/two", attachments=[source, large])
    assert over_key.status_code == 200, over_key.text
    assert task(over_key.json()["id"])["watched"] is True
    # A model the catalogue does not hold is refused as before, with either credential, and nothing is created.
    for credential in (key, token):
        missing = send(credential, model="fixture/missing")
        assert missing.status_code == 400, missing.text
    # Source references that need no re-reading of a document: a copy never goes over a device.
    copy = send(key, model="other/two", attachments=[dict(source, mode="copy")])
    assert copy.status_code == 403, copy.text

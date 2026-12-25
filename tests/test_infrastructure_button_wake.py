"""A conversation a button of the Infrastructure app began is one she asked for: it goes on after her permission."""
import native_worker
from database import connection
from test_auth import account
from test_infrastructure import a_system, call, examine, run, value
from test_rust_api import rust_server as rust_server  # noqa: F401


def test_once_she_allows_the_step_a_button_held_the_conversation_goes_on(monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = account()
    pressed = examine(owner, a_system(user)).json()["id"]

    def respond(task, context, check, progress):
        native = task["_native"]
        value(call(native, "lumen_infrastructure_read", {}, 1))
        assert value(call(native, "lumen_drive_create_folder", dict(name="Danach"), 2))["done"] is False
        check()
        return "Wartet auf deine Erlaubnis."

    monkeypatch.setattr(native_worker, "respond", respond)
    assert run(pressed)[1]["state"] == "completed"
    step, = [row for row in owner.get("/api/acts").json() if row["task_id"] == pressed]
    done = owner.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True))
    assert done.status_code == 200 and done.json()["state"] == "done", done.text
    with connection() as db:
        woken = db.execute("SELECT id,engine_trace FROM tasks WHERE conversation_id=%s AND id<>%s", (pressed, pressed)).fetchall()
    assert len(woken) == 1 and woken[0]["engine_trace"]["woken"] is True, woken
    monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: "Der Ordner ist angelegt.")
    assert run(str(woken[0]["id"]))[1]["state"] == "completed"
